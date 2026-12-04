# Changelog

## 0.1.0

Initial release.

- Probe SIP reachability with ordered fallback routes.
- Watch live IVR transcripts and optionally keep WAV recordings.
- Check for speech or an expected phrase with local English and Russian Vosk models.
- Push call reachability, IVR text check, and freshness metrics through Prometheus Pushgateway.
- Run with Python 3.14 or Docker. The base container includes `pjsua`, with a separate speech-enabled image.
