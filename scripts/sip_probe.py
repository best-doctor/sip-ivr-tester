"""Контрольный звонок через SIP-учётки провайдеров."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import http.client
import json
import pathlib
import re
import shutil
import tempfile
import urllib.error

from structlog import get_logger

from cli_logging import configure_logging
from probe_models import ProbeOptions, RouteReport
from probe_workflow import normalize_phrase, run_probe
from settings import load_settings
from transcribe import MODEL_NAMES, load_speech_model

DESTINATION = re.compile(r"sips?:\+?[0-9]{1,20}@[A-Za-z0-9.-]+(?::[0-9]+)?(?:;transport=\w+)?")


def report_attempt(report: RouteReport, succeeded: bool, *, emit_json: bool) -> None:
    result = report.model_dump(
        mode="json", exclude={"recording"} if report.recording is None else None,
    )
    if emit_json:
        print(json.dumps(result), flush=True)
    log_fields = {key: value for key, value in result.items() if value is not None}
    logger = get_logger().bind(**log_fields)
    if succeeded:
        logger.info("Check passed")
    else:
        logger.warning("Check failed")


def log_metrics_push_error(error: OSError) -> None:
    fields: dict[str, object] = {'error_type': type(error).__name__, 'error': str(error)}
    if isinstance(error, urllib.error.HTTPError):
        fields['http_status'] = error.code
        with contextlib.suppress(OSError, http.client.HTTPException), error:
            fields['response_body'] = error.read(2048).decode(errors='replace')
    get_logger().error('Metrics push failed', **fields)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check SIP reachability and IVR prompts.")
    config_source = parser.add_mutually_exclusive_group(required=True)
    config_source.add_argument(
        '--route', nargs=2, action='append', metavar=('CONF', 'URI'),
        help='pjsua config file and destination SIP URI. Repeat for fallback routes.',
    )
    config_source.add_argument(
        '--destination', metavar='URI',
        help='Destination SIP URI when the config comes from CALL_TESTER_SIP_CONFIG.',
    )
    parser.add_argument(
        "--record", action="store_true", help="Wait for an answer and save the audio as a WAV file."
    )
    text_check = parser.add_mutually_exclusive_group()
    text_check.add_argument("--require-text", action="store_true", help="Require recognized speech.")
    text_check.add_argument("--expect-text", help="Require this phrase in the recognized speech.")
    parser.add_argument(
        "--live", action="store_true", help="Show call progress and the IVR transcript in your terminal."
    )
    parser.add_argument(
        '--sip-debug', action='store_true', help='Log pjsua output and exit status to stderr.',
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit JSON results in live mode as well."
    )
    parser.add_argument("--language", choices=MODEL_NAMES, help="Recognition language (default: ru).")
    parser.add_argument(
        "--record-dir",
        type=pathlib.Path,
        help="Directory for saved WAV recordings.",
    )
    parser.add_argument(
        "--timeout", type=int, help="Timeout per SIP stage in seconds (default: 30)."
    )
    parser.add_argument(
        "--record-seconds", type=int, help="Recording limit after answer in seconds (default: 10)."
    )
    parser.add_argument("--pushgateway-url", help="Push probe metrics to this Pushgateway URL.")
    args = parser.parse_args()
    settings = load_settings(
        parser,
        timeout=args.timeout,
        record_seconds=args.record_seconds,
        record_dir=args.record_dir,
        language=args.language,
        pushgateway_url=args.pushgateway_url,
    )
    sip_config = None
    if args.destination is not None:
        if not DESTINATION.fullmatch(args.destination):
            parser.error('Provide a SIP URI with a public phone number for --destination.')
        if settings.sip_config is None:
            parser.error('--destination requires CALL_TESTER_SIP_CONFIG.')
        sip_config = settings.sip_config.get_secret_value()
        if not sip_config.strip():
            parser.error('CALL_TESTER_SIP_CONFIG must contain a pjsua configuration.')

    routes = tuple((pathlib.Path(config), destination) for config, destination in (args.route or ()))
    for config, destination in routes:
        if not config.is_file():
            parser.error(f"SIP configuration file not found: {config}")
        if not DESTINATION.fullmatch(destination):
            parser.error("Provide a SIP URI with a public phone number for each route.")
    if (executable := shutil.which("pjsua")) is None:
        parser.error("pjsua was not found on PATH.")
    expect_text = args.expect_text
    if expect_text is not None:
        expect_text = normalize_phrase(expect_text)
        if not expect_text:
            parser.error("--expect-text requires a nonempty phrase.")
    configure_logging('DEBUG' if args.sip_debug else settings.log_level)
    logger = get_logger()
    model = None
    if args.live or args.require_text or expect_text is not None:
        try:
            model = load_speech_model(settings.language)
        except ModuleNotFoundError:
            parser.exit(2, "Install speech recognition with pdm install -G stt.\n")
        except (OSError, ValueError, RuntimeError) as error:
            logger.error("Speech model could not load", error=str(error))
            return 2
    try:
        with contextlib.ExitStack() as cleanup:
            if sip_config is not None:
                config_file = cleanup.enter_context(
                    tempfile.NamedTemporaryFile(
                        mode='w', encoding='utf-8', newline='', suffix='.conf',
                        delete_on_close=False,
                    ),
                )
                config_file.write(sip_config)
                config_file.close()
                routes = ((pathlib.Path(config_file.name), args.destination),)
            options = ProbeOptions(
                routes=routes,
                timeout=settings.timeout,
                record_seconds=settings.record_seconds,
                record_dir=settings.record_dir,
                record=args.record,
                live=args.live,
                sip_debug=args.sip_debug,
                require_text=args.require_text,
                expect_text=expect_text,
            )
            on_attempt = functools.partial(report_attempt, emit_json=not options.live or args.json)
            result = asyncio.run(run_probe(options, executable, model, on_attempt))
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
            parser.exit(2, "Install metrics support with pdm install -G metrics.\n")
        except OSError as error:
            log_metrics_push_error(error)
            return 2
        logger.info("Metrics pushed", check=settings.metrics_check)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
