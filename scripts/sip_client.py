"""Работа с консольным SIP-клиентом pjsua."""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
import re

from structlog import get_logger

from probe_models import CallAttempt, CallOutcome


REGISTRATION = re.compile(rb"registration (success|failed), status=(\d{3})")
CALL_STATE = re.compile(
    rb"Call \d+ (?:state changed to CONFIRMED|is DISCONNECTED \[reason=(?P<sip_code>\d{3}))"
)
RINGING_OR_CALL_STATE = re.compile(
    rb"|".join((rb"(?P<ringing>Call \d+ state changed to EARLY \(180\b)", CALL_STATE.pattern))
)
SIP_AUTH_HEADER = re.compile(rb'^\s*(?:Proxy-)?Authorization\s*:', re.IGNORECASE)


def log_client_line(line: bytes) -> None:
    if SIP_AUTH_HEADER.match(line):
        return
    message = line.decode(errors='replace').strip()
    if message:
        get_logger().debug('pjsua output', message=message)


async def wait_for_log(
    stream: asyncio.StreamReader, pattern: re.Pattern[bytes], timeout: float, *, sip_debug: bool,
) -> re.Match[bytes]:
    async with asyncio.timeout(timeout):
        while line := await stream.readline():
            if sip_debug:
                log_client_line(line)
            if match := pattern.search(line):
                return match
    raise EOFError


async def stop_client(
    process: asyncio.subprocess.Process, stdin: asyncio.StreamWriter, *, sip_debug: bool,
) -> None:
    # Даже при тайм-ауте даём клиенту отправить CANCEL или BYE.
    if process.returncode is None:
        stdin.write(b"shutdown\n")
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=5)
        if sip_debug:
            for line in output.splitlines():
                log_client_line(line)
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
    *,
    sip_debug: bool,
) -> CallAttempt:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    call = await wait_for_log(stdout, RINGING_OR_CALL_STATE, timeout, sip_debug=sip_debug)
    ringing = call["ringing"] is not None
    if ringing and record_seconds is None:
        stdin.write(b"call hangup_all\n")
        await stdin.drain()
        with contextlib.suppress(TimeoutError, EOFError):
            final = await wait_for_log(stdout, CALL_STATE, 2, sip_debug=sip_debug)
            if final["sip_code"] is None:
                return CallAttempt(
                    outcome=CallOutcome.ANSWERED_BEFORE_CANCEL, sip_code=200, dial_success=True
                )
        return CallAttempt(outcome=CallOutcome.RINGING, sip_code=180, dial_success=True)

    if ringing:
        if live:
            get_logger().info("Ringing", sip_code=180)
        try:
            call = await wait_for_log(
                stdout, CALL_STATE, deadline - loop.time(), sip_debug=sip_debug,
            )
        except TimeoutError:
            return CallAttempt(outcome=CallOutcome.CALL_TIMEOUT, dial_success=True)
        except EOFError:
            return CallAttempt(outcome=CallOutcome.CALL_CLIENT_EXITED, dial_success=True)

    if call["sip_code"] is not None:
        return CallAttempt(
            outcome=CallOutcome.CALL_FAILED, sip_code=int(call["sip_code"]), dial_success=ringing
        )

    if record_seconds is None:
        return CallAttempt(
            outcome=CallOutcome.ANSWERED_BEFORE_CANCEL, sip_code=200, dial_success=True
        )

    if live:
        get_logger().info("Call answered, listening to IVR", max_seconds=record_seconds)
    with contextlib.suppress(TimeoutError, EOFError):
        await wait_for_log(
            stdout, re.compile(rb"Call \d+ is DISCONNECTED"), record_seconds + 5,
            sip_debug=sip_debug,
        )
    return CallAttempt(outcome=CallOutcome.ANSWERED, dial_success=True)


async def call_via_pjsua(
    executable: str,
    config: pathlib.Path,
    destination: str,
    timeout: int,
    *,
    record_seconds: int,
    recording: pathlib.Path | None = None,
    live: bool = False,
    sip_debug: bool = False,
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
        f'--app-log-level={4 if sip_debug else 3}',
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
        registration = await wait_for_log(stdout, REGISTRATION, timeout, sip_debug=sip_debug)
        if registration[1] == b"failed":
            return CallAttempt(
                outcome=CallOutcome.REGISTRATION_FAILED, sip_code=int(registration[2])
            )

        if live:
            get_logger().info("SIP registered, dialing")
        stage = "call"
        stdin.write(f"call new {destination}\n".encode())
        await stdin.drain()
        return await wait_for_call_result(
            stdin, stdout, timeout,
            record_seconds=record_seconds if recording is not None else None,
            live=live,
            sip_debug=sip_debug,
        )
    except TimeoutError:
        return CallAttempt(outcome=CallOutcome(f"{stage}_timeout"))
    except (EOFError, BrokenPipeError, ConnectionResetError):
        return CallAttempt(outcome=CallOutcome(f"{stage}_client_exited"))
    finally:
        await stop_client(process, stdin, sip_debug=sip_debug)
        if sip_debug:
            get_logger().debug('pjsua exited', stage=stage, returncode=process.returncode)
