# sip-ivr-tester

**Know your phone menu works before your callers find out it’s down.**

Place real SIP calls, read live transcripts of your phone menus, and alert on broken routes or missing prompts. Run a one-off check from your terminal or schedule the same command with Docker and Prometheus.

![Demo terminal showing a successful SIP call and a live transcript of the fictional Northstar Support menu](docs/live-terminal.png)

- **Check reachability** with a ring-only probe and optional fallback routes.
- **Verify your IVR** by detecting speech or matching an expected phrase. Vosk transcribes locally in English or Russian.
- **Monitor continuously** with separate Prometheus metrics for call reachability and IVR text checks.

## Quick start

You need Python 3.14, PDM, `pjsua` on your `PATH`, and a SIP account permitted to make outbound calls. The [Docker image](#docker) includes `pjsua`.

```sh
make install
umask 077
cp config/provider.example.conf config/provider.conf
```

Fill in your SIP credentials in `config/provider.conf` and keep the file private. Replace the example SIP URI with the number you want to check in your provider’s dialing format.

```sh
pdm run probe --route config/provider.conf 'sip:+12025550123@sip.example.org'
```

Each `--route` takes a `pjsua` config file followed by a destination URI. Repeat it to try alternate routes in order. The probe stops at the first successful check.

```sh
pdm run probe \
  --route /etc/voip-probe/provider-a.conf 'sip:+12025550123@sip-a.example.org' \
  --route /etc/voip-probe/provider-b.conf 'sip:+12025550123@sip-b.example.org'
```

By default the probe cancels as soon as it receives SIP `180 Ringing`. The result is `ringing`, or `answered_before_cancel` if the remote side answers first. Both count as a successful reachability check. Your provider may bill a call that answers.

### Load SIP configuration from the environment

Set `CALL_TESTER_SIP_CONFIG` to the complete multiline `pjsua` configuration. With this source, pass the SIP URI using `--destination`. The CLI writes a private temporary file for `pjsua` and removes it when the probe ends.

```sh
docker run --rm -e CALL_TESTER_SIP_CONFIG ghcr.io/best-doctor/sip-ivr-tester:v0.2.2 \
  scripts/sip_probe.py --destination 'sip:+12025550123@sip.example.org'
```

Use `--route CONF URI` for configuration files and ordered fallback routes.

## Watch and verify an IVR

```sh
pdm install -G stt
pdm run probe --live --language en --record-seconds 45 \
  --route config/provider.conf 'sip:+12025550123@sip.example.org'
```

`--live` displays the SIP stages and updates the transcript while the call is in progress. Vosk reads audio from a temporary WAV file as `pjsua` writes it. To keep the recording, add `--record`. To also emit a JSON result, add `--json`. The screenshot above uses a fictional IVR menu.

Add `--sip-debug` to see `pjsua` diagnostics and its exit status on stderr. The flag works with `--live` and with a ring-only probe. SIP logs can contain phone numbers and account details, so review them before sharing.

| Flag | Check |
| --- | --- |
| `--require-text` | Require at least one recognized word. |
| `--expect-text "welcome to northstar support"` | Require the expected phrase. Matching ignores case, punctuation, and the difference between `е` and `ё`. |

Both flags capture audio. The result is `text_missing` when nothing is recognized or `text_mismatch` when the expected phrase is absent. Outside live mode, the recording is kept for review. If another route is configured, the probe tries it after a failed text check.

Use `--record` to save the greeting without running speech recognition. Recording starts after the call answers and stops at the `--record-seconds` limit (10 seconds by default) or when the remote side hangs up. WAV files are saved in `recordings/` by default. Override the directory with `--record-dir` and find the final path in the `recording` result field. A recording with no audio data returns `recording_failed`.

You can also transcribe an existing mono 16-bit PCM WAV file.

```sh
pdm run transcribe --language en recordings/call.wav
```

The default language is Russian (`ru`). Vosk downloads the corresponding Small model on first use and then transcribes locally. To preload models, put the unpacked directories in `models/` or point `VOSK_MODEL_PATH` to their parent directory.

## Configuration and output

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `CALL_TESTER_TIMEOUT` | `30` | SIP stage timeout in seconds. |
| `CALL_TESTER_RECORD_SECONDS` | `10` | Maximum recording time after answer, in seconds. |
| `CALL_TESTER_RECORD_DIR` | `recordings` | Recording directory. |
| `CALL_TESTER_LANGUAGE` | `ru` | Speech recognition language, `ru` or `en`. |
| `CALL_TESTER_LOG_LEVEL` | `INFO` | Minimum log level. |

CLI arguments override environment settings. Logs go to stderr as JSONL when redirected, with color in interactive terminals. Pushgateway errors include the exception message and, for HTTP errors, the status and up to 2 KiB of the response body. Set `NO_COLOR` to disable color. `probe` writes a JSON result per attempted route to stdout. Live mode emits JSON only with `--json`. `transcribe` writes plain text to stdout.

## Docker

```sh
docker build -t sip-ivr-tester .
docker run --rm sip-ivr-tester
```

The base image includes `pjsua` and the Prometheus client. To build with optional speech recognition, pass `WITH_STT=1`.

```sh
docker build --build-arg WITH_STT=1 -t sip-ivr-tester-stt .
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$PWD/recordings:/recordings:ro" \
  -v "$PWD/models:/models:ro" -e VOSK_MODEL_PATH=/models \
  sip-ivr-tester-stt scripts/transcribe.py /recordings/call.wav
```

Unpack Vosk Small models into `models/` when using this bind mount. The image workflow publishes `ghcr.io/best-doctor/sip-ivr-tester` on GitHub Container Registry. Pin the base image with `v0.2.2` or the speech-enabled image with `v0.2.2-stt`. The rolling tags are `latest` and `latest-stt`.

## Scheduled checks and alerts

![A scheduler runs the SIP probe. The result goes to Pushgateway. Prometheus scrapes the metrics and routes alerts through Alertmanager.](docs/alerting-flow.svg)

Schedule the same `probe` command with your SIP config and destination. Use the speech-enabled image with `--require-text` or `--expect-text` when you want to verify the IVR greeting. Install the `metrics` extra (`pdm install -G metrics`) when running outside Docker.

```sh
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$PWD/config/provider.conf:/run/sip.conf:ro" \
  -e CALL_TESTER_PUSHGATEWAY_URL -e CALL_TESTER_METRICS_CHECK \
  sip-ivr-tester scripts/sip_probe.py --route /run/sip.conf 'sip:+12025550123@sip.example.org'
```

| Environment variable | Purpose |
| --- | --- |
| `CALL_TESTER_PUSHGATEWAY_URL` | Pushgateway URL. You can also pass `--pushgateway-url`. |
| `CALL_TESTER_METRICS_CHECK` | Stable name such as `ivr-main`. Use a distinct name for each check. |
| `CALL_TESTER_PUSHGATEWAY_USERNAME`, `CALL_TESTER_PUSHGATEWAY_PASSWORD` | Optional HTTP Basic Authentication credentials. Supply both together. |

The probe pushes metrics even when a completed check fails. It exits with `0` on success, `1` if all routes fail the check, or `2` on a setup, runtime, or metrics delivery error.

Configure the Prometheus scrape job with `honor_labels: true`. Replace `ivr-main` in these expressions with your check name.

**Call reachability failed**

```promql
call_tester_dial_success{job="call-tester", check="ivr-main"} == 0
```

**The number is reachable, but the IVR text check failed**

```promql
call_tester_ivr_success{job="call-tester", check="ivr-main"} == 0
and on (job, check) call_tester_dial_success{job="call-tester", check="ivr-main"} == 1
```

**The scheduled probe stopped reporting**

```promql
(time() - call_tester_probe_last_completed_timestamp_seconds{job="call-tester", check="ivr-main"} > 180)
or absent(call_tester_probe_last_completed_timestamp_seconds{job="call-tester", check="ivr-main"})
```

`call_tester_ivr_success` is emitted only when a text check is requested. The final example allows three minutes between results for a probe scheduled once per minute. Adjust this threshold to your schedule and use `for` to allow for an initial grace period.

## Development

```sh
make check
```

`make test` runs the tests with a simulated SIP client and needs no SIP credentials. `make check` also verifies `pdm.lock`. To run a real check through Make, pass arguments with `ARGS`.

```sh
make probe ARGS="--route config/provider.conf 'sip:+12025550123@sip.example.org'"
```

Release notes are available in the [changelog](CHANGELOG.md).

## License

This project is licensed under the [MIT License](LICENSE). The Docker image includes `pjsua` from [PJSIP](https://github.com/pjsip/pjproject), distributed under GNU GPL version 2 or later. The corresponding source archive is available in the image at `/usr/share/sip-ivr-tester/pjproject-source.tar.gz`.
