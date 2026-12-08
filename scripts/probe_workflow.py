"""Выполнение контрольного звонка и проверка IVR."""

from __future__ import annotations

import asyncio
import collections.abc
import pathlib
import re
import tempfile
import typing
import uuid
import wave

from structlog import get_logger

from probe_models import CallAttempt, CallOutcome, ProbeOptions, ProbeResult, RouteReport
from sip_client import call_via_pjsua
from transcribe import transcribe_wav

if typing.TYPE_CHECKING:
    from vosk import Model

SUCCESSFUL_OUTCOMES = frozenset({
    CallOutcome.ANSWERED, CallOutcome.ANSWERED_BEFORE_CANCEL, CallOutcome.RINGING,
})


def has_audio(recording: pathlib.Path) -> bool:
    try:
        with wave.open(str(recording), "rb") as audio:
            return bool(audio.readframes(1))
    except (FileNotFoundError, EOFError, wave.Error):
        return False


async def record_call(
    options: ProbeOptions,
    executable: str,
    index: int,
    config: pathlib.Path,
    destination: str,
    model: Model | None,
    *,
    save_recording: bool,
) -> CallAttempt:
    working_dir = options.record_dir if save_recording else None
    with tempfile.TemporaryDirectory(dir=working_dir) as temporary_dir:
        recording = pathlib.Path(temporary_dir) / "call.wav"
        transcription = None
        live_task = None
        finished = asyncio.Event()
        if options.live and model is not None:
            # Потоковый распознаватель нужен только в режиме --live.
            from live_ivr import show_live_transcript

            live_task = asyncio.create_task(show_live_transcript(recording, model, finished))
        try:
            attempt = await call_via_pjsua(
                executable, config, destination, options.timeout,
                record_seconds=options.record_seconds, recording=recording, live=options.live,
                sip_debug=options.sip_debug,
            )
        finally:
            if live_task is not None:
                finished.set()
                try:
                    transcription = await live_task
                except (OSError, ValueError) as error:
                    get_logger().warning("Live transcript unavailable", error=str(error))
        if attempt.outcome != CallOutcome.ANSWERED:
            return attempt
        if not has_audio(recording):
            return attempt.model_copy(update={"outcome": CallOutcome.RECORDING_FAILED})
        attempt = attempt.model_copy(
            update={"recording": recording, "transcription": transcription}
        )
        if model is not None and (options.require_text or options.expect_text is not None):
            attempt = check_ivr_text(attempt, model, options.expect_text)
        if not save_recording:
            return attempt.model_copy(update={"recording": None})
        saved_recording = options.record_dir / f"route-{index}-{uuid.uuid4().hex}.wav"
        recording.chmod(0o600)
        recording.rename(saved_recording)
        return attempt.model_copy(update={"recording": saved_recording})


def normalize_phrase(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold().replace("ё", "е")))


def check_ivr_text(attempt: CallAttempt, model: Model, expected_text: str | None) -> CallAttempt:
    if attempt.recording is None:
        return attempt
    try:
        transcript = attempt.transcription
        if transcript is None:
            transcript = transcribe_wav(attempt.recording, model)
        text = normalize_phrase(transcript)
    except (OSError, EOFError, ValueError, wave.Error):
        return attempt.model_copy(update={"outcome": CallOutcome.TRANSCRIPTION_FAILED})
    if not text:
        return attempt.model_copy(update={"outcome": CallOutcome.TEXT_MISSING})
    if expected_text is not None and f" {expected_text} " not in f" {text} ":
        return attempt.model_copy(update={"outcome": CallOutcome.TEXT_MISMATCH})
    return attempt


async def run_probe(
    options: ProbeOptions,
    executable: str,
    model: Model | None,
    on_attempt: collections.abc.Callable[[RouteReport, bool], None],
) -> ProbeResult:
    """Проверить маршруты по порядку и передать результат каждой попытки."""
    check_text = options.require_text or options.expect_text is not None
    if (options.live or check_text) and model is None:
        raise ValueError("Speech recognition requires a loaded model.")

    logger = get_logger()
    dial_success = False
    record_audio = options.record or options.live or check_text
    save_recording = options.record or (check_text and not options.live)
    if save_recording:
        options.record_dir.mkdir(parents=True, exist_ok=True)
    for index, (config, destination) in enumerate(options.routes, start=1):
        logger.info("Checking SIP route", route=index, save_wav=save_recording)
        if record_audio:
            attempt = await record_call(
                options, executable, index, config, destination, model,
                save_recording=save_recording,
            )
        else:
            attempt = await call_via_pjsua(
                executable, config, destination, options.timeout,
                record_seconds=options.record_seconds,
                sip_debug=options.sip_debug,
            )
        dial_success = dial_success or attempt.dial_success
        succeeded = attempt.outcome in SUCCESSFUL_OUTCOMES
        on_attempt(
            RouteReport(
                route=index, outcome=attempt.outcome, sip_code=attempt.sip_code,
                recording=attempt.recording,
            ),
            succeeded,
        )
        if succeeded:
            return ProbeResult(
                exit_code=0, dial_success=dial_success, ivr_success=True if check_text else None,
            )
    return ProbeResult(
        exit_code=1, dial_success=dial_success, ivr_success=False if check_text else None,
    )
