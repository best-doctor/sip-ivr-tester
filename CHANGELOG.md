# Changelog

## 0.2.2

- Add `--sip-debug` to show pjsua diagnostics and its exit status.

## 0.2.1

- Write non-interactive logs as JSONL.
- Include the exception message and HTTP response details when pushing metrics fails.

## 0.2.0

- Load the pjsua config from `CALL_TESTER_SIP_CONFIG` with `--destination`.

## 0.1.0

Initial release.

- Probe SIP reachability with ordered fallback routes.
- Watch live IVR transcripts and optionally keep WAV recordings.
- Check for speech or an expected phrase with local English and Russian Vosk models.
- Push call reachability, IVR text check, and freshness metrics through Prometheus Pushgateway.
- Run with Python 3.14 or Docker. The base container includes `pjsua`, with a separate speech-enabled image.
