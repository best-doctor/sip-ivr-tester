from __future__ import annotations

import importlib
import io
import json
import pathlib
import sys
import urllib.error

import pytest
from structlog import get_logger, reset_defaults


@pytest.mark.parametrize(
    ('interactive', 'expected'),
    [
        (
            True,
            '\n         │ welcome to northstar help\n         │ desk press one for billing\n',
        ),
        (False, 'welcome to northstar help desk press one for billing'),
    ],
    ids=['terminal', 'redirected-stderr'],
)
def test__configure_logging__ivr_transcript(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interactive: bool,
    expected: str,
) -> None:
    """
    Arrange: задаём ширину терминала, отключаем цвета и настраиваем stderr.
    Act: записываем распознанную реплику через общий логгер.
    Assert: проверяем перенос реплики в терминале и однострочную запись при перенаправлении.
    """
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[2] / 'scripts'))
    monkeypatch.setattr(sys.stderr, 'isatty', lambda: interactive)
    monkeypatch.setenv('COLUMNS', '40')
    monkeypatch.setenv('NO_COLOR', '1')
    cli_logging = importlib.import_module('cli_logging')
    cli_logging.configure_logging('INFO')

    try:
        get_logger().info('IVR', text='welcome to northstar help desk press one for billing')
    finally:
        reset_defaults()

    output = capsys.readouterr()
    assert output.out == ''
    if interactive:
        assert '[info' in output.err and 'IVR' in output.err
        assert output.err.endswith(expected)
    else:
        line, = output.err.splitlines()
        event = json.loads(line)
        assert event['event'] == 'IVR'
        assert event['level'] == 'info'
        assert event['text'] == expected
        assert event['timestamp'].endswith('Z')


def test__log_metrics_push_error__http_response(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    Arrange: настраиваем JSONL и создаём HTTP-ошибку с многострочным ответом.
    Act: записываем ошибку отправки метрик в лог.
    Assert: проверяем статус, текст ошибки и тело ответа в одной JSON-строке stderr.
    """
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[2] / 'scripts'))
    monkeypatch.setattr(sys.stderr, 'isatty', lambda: False)
    cli_logging = importlib.import_module('cli_logging')
    sip_probe = importlib.import_module('sip_probe')
    cli_logging.configure_logging('INFO')
    error = urllib.error.HTTPError(
        'https://pushgateway.example.org', 400, 'Bad Request', None,
        io.BytesIO(b'inconsistent metric\ncheck labels'),
    )

    try:
        sip_probe.log_metrics_push_error(error)
    finally:
        reset_defaults()

    output = capsys.readouterr()
    assert output.out == ''
    line, = output.err.splitlines()
    event = json.loads(line)
    assert event['event'] == 'Metrics push failed'
    assert event['level'] == 'error'
    assert event['error_type'] == 'HTTPError'
    assert event['error'] == 'HTTP Error 400: Bad Request'
    assert event['http_status'] == 400
    assert event['response_body'] == 'inconsistent metric\ncheck labels'
