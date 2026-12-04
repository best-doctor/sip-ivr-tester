"""Контрольный звонок через SIP-учётки провайдеров."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import json
import pathlib
import re
import shutil
import tempfile
import typing
import uuid
import wave

from structlog import get_logger

from cli_logging import configure_logging
from settings import load_settings
from transcribe import MODEL_NAMES, load_speech_model, transcribe_wav

if typing.TYPE_CHECKING:
    from vosk import Model

DESTINATION = re.compile(r"sips?:\+?[0-9]{1,20}@[A-Za-z0-9.-]+(?::[0-9]+)?(?:;transport=\w+)?")
REGISTRATION = re.compile(rb"registration (success|failed), status=(\d{3})")
CALL_STATE = re.compile(
    rb"Call \d+ (?:state changed to CONFIRMED|is DISCONNECTED \[reason=(?P<sip_code>\d{3}))"
)
RINGING_OR_CALL_STATE = re.compile(
    rb"|".join((rb"(?P<ringing>Call \d+ state changed to EARLY \(180\b)", CALL_STATE.pattern))
)


@dataclasses.dataclass(frozen=True)
class CallAttempt:
    outcome: str
    sip_code: int | None = None
    dial_success: bool = False
    recording: pathlib.Path | None = None
    transcription: str | None = None


@dataclasses.dataclass(frozen=True)
class ProbeResult:
    exit_code: int
    dial_success: bool
    ivr_success: bool | None


async def wait_for_log(
    stream: asyncio.StreamReader, pattern: re.Pattern[bytes], timeout: float
) -> re.Match[bytes]:
    async with asyncio.timeout(timeout):
        while line := await stream.readline():
            if match := pattern.search(line):
                return match
    raise EOFError


async def stop_client(process: asyncio.subprocess.Process, stdin: asyncio.StreamWriter) -> None:
    # Даже при тайм-ауте даём клиенту отправить CANCEL или BYE.
    if process.returncode is None:
        stdin.write(b"shutdown\n")
    try:
        await asyncio.wait_for(process.communicate(), timeout=5)
    except TimeoutError:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await process.wait()


async def wait_for_call_result(
    stdin: asyncio.StreamWriter,
    stdout: asyncio.StreamReader,
    timeout: int,
    record_seconds: int | None,
    live: bool,
) -> CallAttempt:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    call = await wait_for_log(stdout, RINGING_OR_CALL_STATE, timeout)
    ringing = call["ringing"] is not None
    if ringing and record_seconds is None:
        stdin.write(b"call hangup_all\n")
        await stdin.drain()
        with contextlib.suppress(TimeoutError, EOFError):
            final = await wait_for_log(stdout, CALL_STATE, 2)
            if final["sip_code"] is None:
                return CallAttempt("answered_before_cancel", 200, dial_success=True)
        return CallAttempt("ringing", 180, dial_success=True)

    if ringing:
        if live:
            get_logger().info("Ringing", sip_code=180)
        try:
            call = await wait_for_log(stdout, CALL_STATE, deadline - loop.time())
        except TimeoutError:
            return CallAttempt("call_timeout", dial_success=True)
        except EOFError:
            return CallAttempt("call_client_exited", dial_success=True)

    if call["sip_code"] is not None:
        return CallAttempt("call_failed", int(call["sip_code"]), dial_success=ringing)

    if record_seconds is None:
        return CallAttempt("answered_before_cancel", 200, dial_success=True)

    if live:
        get_logger().info("Call answered, listening to IVR", max_seconds=record_seconds)
    with contextlib.suppress(TimeoutError, EOFError):
        await wait_for_log(stdout, re.compile(rb"Call \d+ is DISCONNECTED"), record_seconds + 5)
    return CallAttempt("answered", dial_success=True)


async def probe(
    executable: str,
    config: pathlib.Path,
    destination: str,
    timeout: int,
    *,
    record_seconds: int,
    recording: pathlib.Path | None = None,
    live: bool = False,
) -> CallAttempt:
    record_options = (
        ("--auto-rec", f"--rec-file={recording}", f"--duration={record_seconds}")
        if recording is not None
        else ("--duration=1",)
    )
    process = await asyncio.create_subprocess_exec(
        executable,
        f"--config-file={config}",
        "--use-cli",
        "--cli-telnet-port=0",
        "--stdout-no-buf",
        "--app-log-level=3",
        "--local-port=0",
        "--null-audio",
        "--max-calls=1",
        "--accept-redirect=0",
        *record_options,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdin, stdout = process.stdin, process.stdout
    if stdin is None or stdout is None:
        raise RuntimeError("pjsua pipes are unavailable")

    stage = "registration"
    try:
        registration = await wait_for_log(stdout, REGISTRATION, timeout)
        if registration[1] == b"failed":
            return CallAttempt("registration_failed", int(registration[2]))

        if live:
            get_logger().info("SIP registered, dialing")
        stage = "call"
        stdin.write(f"call new {destination}\n".encode())
        await stdin.drain()
        return await wait_for_call_result(
            stdin, stdout, timeout,
            record_seconds=record_seconds if recording is not None else None,
            live=live,
        )
    except TimeoutError:
        return CallAttempt(f"{stage}_timeout")
    except (EOFError, BrokenPipeError, ConnectionResetError):
        return CallAttempt(f"{stage}_client_exited")
    finally:
        await stop_client(process, stdin)


def has_audio(recording: pathlib.Path) -> bool:
    try:
        with wave.open(str(recording), "rb") as audio:
            return bool(audio.readframes(1))
    except (FileNotFoundError, EOFError, wave.Error):
        return False


async def record_call(
    args: argparse.Namespace,
    executable: str,
    index: int,
    config: pathlib.Path,
    destination: str,
    model: Model | None,
    *,
    save_recording: bool,
) -> CallAttempt:
    working_dir = args.record_dir if save_recording else None
    with tempfile.TemporaryDirectory(dir=working_dir) as temporary_dir:
        recording = pathlib.Path(temporary_dir) / "call.wav"
        transcription = None
        live_task = None
        finished = asyncio.Event()
        if args.live and model is not None:
            # Потоковый распознаватель нужен только в режиме --live.
            from live_ivr import show_live_transcript

            live_task = asyncio.create_task(show_live_transcript(recording, model, finished))
        try:
            attempt = await probe(
                executable, config, destination, args.timeout,
                record_seconds=args.record_seconds, recording=recording, live=args.live,
            )
        finally:
            if live_task is not None:
                finished.set()
                try:
                    transcription = await live_task
                except (OSError, ValueError) as error:
                    get_logger().warning("Live transcript unavailable", error=str(error))
        if attempt.outcome != "answered":
            return attempt
        if not has_audio(recording):
            return dataclasses.replace(attempt, outcome="recording_failed")
        attempt = dataclasses.replace(attempt, recording=recording, transcription=transcription)
        if model is not None and (args.require_text or args.expect_text is not None):
            attempt = check_ivr_text(attempt, model, args.expect_text)
        if not save_recording:
            return dataclasses.replace(attempt, recording=None)
        saved_recording = args.record_dir / f"route-{index}-{uuid.uuid4().hex}.wav"
        recording.chmod(0o600)
        recording.rename(saved_recording)
        return dataclasses.replace(attempt, recording=saved_recording)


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
        return dataclasses.replace(attempt, outcome="transcription_failed")
    if not text:
        return dataclasses.replace(attempt, outcome="text_missing")
    if expected_text is not None and f" {expected_text} " not in f" {text} ":
        return dataclasses.replace(attempt, outcome="text_mismatch")
    return attempt


async def run(args: argparse.Namespace, executable: str, model: Model | None) -> ProbeResult:
    logger = get_logger()
    dial_success = False
    check_text = args.require_text or args.expect_text is not None
    record_audio = args.record or args.live or check_text
    save_recording = args.record or (check_text and not args.live)
    if save_recording:
        args.record_dir.mkdir(parents=True, exist_ok=True)
    for index, (config, destination) in enumerate(args.route, start=1):
        logger.info("Checking SIP route", route=index, save_wav=save_recording)
        if record_audio:
            attempt = await record_call(
                args, executable, index, pathlib.Path(config), destination, model,
                save_recording=save_recording,
            )
        else:
            attempt = await probe(
                executable, pathlib.Path(config), destination, args.timeout,
                record_seconds=args.record_seconds,
            )
        dial_success = dial_success or attempt.dial_success
        result = {"route": index, "outcome": attempt.outcome, "sip_code": attempt.sip_code}
        if attempt.recording is not None:
            result["recording"] = str(attempt.recording)
        if not args.live or args.json:
            print(json.dumps(result), flush=True)
        log_fields = {key: value for key, value in result.items() if value is not None}
        attempt_logger = logger.bind(**log_fields)
        if attempt.outcome in {"ringing", "answered_before_cancel", "answered"}:
            attempt_logger.info("Check passed")
            return ProbeResult(0, dial_success, True if check_text else None)
        attempt_logger.warning("Check failed")
    return ProbeResult(1, dial_success, False if check_text else None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--route", nargs=2, action="append", required=True, metavar=("CONF", "URI")
    )
    parser.add_argument(
        "--record", action="store_true", help="Дождаться ответа и сохранить запись в WAV."
    )
    text_check = parser.add_mutually_exclusive_group()
    text_check.add_argument("--require-text", action="store_true", help="Проверить наличие речи.")
    text_check.add_argument("--expect-text", help="Проверить наличие фразы в распознанной речи.")
    parser.add_argument(
        "--live", action="store_true", help="Показать этапы звонка и текст IVR в терминале."
    )
    parser.add_argument(
        "--json", action="store_true", help="Вывести результаты JSON и в live-режиме."
    )
    parser.add_argument("--language", choices=MODEL_NAMES, help="Язык речи (по умолчанию ru).")
    parser.add_argument(
        "--record-dir",
        type=pathlib.Path,
        help="Каталог для WAV-записей в режиме --record.",
    )
    parser.add_argument(
        "--timeout", type=int, help="Тайм-аут каждого этапа в секундах (по умолчанию 30)."
    )
    parser.add_argument(
        "--record-seconds", type=int, help="Лимит записи после ответа в секундах (по умолчанию 10)."
    )
    parser.add_argument("--pushgateway-url", help="Отправить результат проверки в Pushgateway.")
    args = parser.parse_args()
    settings = load_settings(
        parser,
        timeout=args.timeout,
        record_seconds=args.record_seconds,
        record_dir=args.record_dir,
        language=args.language,
        pushgateway_url=args.pushgateway_url,
    )
    args.timeout = settings.timeout
    args.record_seconds = settings.record_seconds
    args.record_dir = settings.record_dir
    for config, destination in args.route:
        if not pathlib.Path(config).is_file():
            parser.error(f"Файл конфигурации не найден: {config}")
        if not DESTINATION.fullmatch(destination):
            parser.error("Укажите SIP URI с публичным номером для каждого маршрута")
    if (executable := shutil.which("pjsua")) is None:
        parser.error("Команда pjsua не найдена в PATH")
    if args.expect_text is not None:
        args.expect_text = normalize_phrase(args.expect_text)
        if not args.expect_text:
            parser.error("Укажите непустую фразу для --expect-text.")
    configure_logging(settings.log_level)
    logger = get_logger()
    model = None
    if args.live or args.require_text or args.expect_text is not None:
        try:
            model = load_speech_model(settings.language)
        except ModuleNotFoundError:
            parser.exit(2, "Для распознавания речи выполните pdm install -G stt.\n")
        except (OSError, ValueError, RuntimeError) as error:
            logger.error("Speech model could not load", error=str(error))
            return 2
    try:
        result = asyncio.run(run(args, executable, model))
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        logger.error("Call check could not run", error=exc.strerror)
        return 2

    if settings.pushgateway_url is not None:
        try:
            # Клиент Prometheus устанавливается только для отправки метрик.
            from probe_metrics import push_probe_result

            push_probe_result(
                settings, str(settings.pushgateway_url), result.dial_success, result.ivr_success
            )
        except ModuleNotFoundError as error:
            if error.name != "prometheus_client":
                raise
            parser.exit(2, "Для отправки метрик выполните pdm install -G metrics.\n")
        except OSError as error:
            logger.error("Metrics push failed", error=type(error).__name__)
            return 2
        logger.info("Metrics pushed", check=settings.metrics_check)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
