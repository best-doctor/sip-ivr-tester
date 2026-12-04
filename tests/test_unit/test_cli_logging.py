from __future__ import annotations

import importlib
import pathlib
import sys

import pytest
from structlog import get_logger, reset_defaults


@pytest.mark.parametrize(
    ('interactive', 'expected'),
    [
        (
            True,
            '\n         │ welcome to northstar help\n         │ desk press one for billing\n',
        ),
        (False, "text='welcome to northstar help desk press one for billing'\n"),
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
    assert '[info' in output.err and 'IVR' in output.err
    assert output.err.endswith(expected)
