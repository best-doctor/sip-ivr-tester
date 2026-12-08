from __future__ import annotations

import enum
import pathlib
import typing

from pydantic import BaseModel


class CallOutcome(enum.StrEnum):
    ANSWERED = 'answered'
    ANSWERED_BEFORE_CANCEL = 'answered_before_cancel'
    RINGING = 'ringing'
    CALL_TIMEOUT = 'call_timeout'
    CALL_CLIENT_EXITED = 'call_client_exited'
    CALL_FAILED = 'call_failed'
    REGISTRATION_FAILED = 'registration_failed'
    REGISTRATION_TIMEOUT = 'registration_timeout'
    REGISTRATION_CLIENT_EXITED = 'registration_client_exited'
    RECORDING_FAILED = 'recording_failed'
    TRANSCRIPTION_FAILED = 'transcription_failed'
    TEXT_MISSING = 'text_missing'
    TEXT_MISMATCH = 'text_mismatch'


class ProbeOptions(BaseModel, frozen=True):
    routes: tuple[tuple[pathlib.Path, str], ...]
    timeout: int
    record_seconds: int
    record_dir: pathlib.Path
    record: bool
    live: bool
    sip_debug: bool = False
    require_text: bool
    expect_text: str | None


class CallAttempt(BaseModel, frozen=True):
    outcome: CallOutcome
    sip_code: int | None = None
    dial_success: bool = False
    recording: pathlib.Path | None = None
    transcription: str | None = None


class RouteReport(BaseModel, frozen=True):
    route: int
    outcome: CallOutcome
    sip_code: int | None
    recording: pathlib.Path | None = None


class ProbeResult(BaseModel, frozen=True):
    exit_code: typing.Literal[0, 1]
    dial_success: bool
    ivr_success: bool | None
