from __future__ import annotations

import importlib
import pathlib

import pytest


@pytest.mark.parametrize(
    ('transcript', 'phrase', 'outcome'),
    [
        ('Добрый день, вас приветствует «Ёлка».', 'ВАС ПРИВЕТСТВУЕТ елка!', 'answered'),
        ('Ваш номер очереди — тридцать.', 'три', 'text_mismatch'),
        ('', None, 'text_missing'),
        ('Добрый день', None, 'answered'),
    ],
)
def test__check_ivr_text__match_and_dial_status(
    monkeypatch: pytest.MonkeyPatch, transcript: str, phrase: str | None, outcome: str
) -> None:
    """
    Arrange: создаём успешный дозвон с записью и подставляем результат распознавания.
    Act: проверяем наличие речи или ожидаемой фразы.
    Assert: проверяем результат IVR и сохранение успешного статуса дозвона.
    """
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[2] / 'scripts'))
    probe = importlib.import_module('sip_probe')
    attempt = probe.CallAttempt('answered', dial_success=True, recording=pathlib.Path('call.wav'))
    monkeypatch.setattr(probe, 'transcribe_wav', lambda *_: transcript)
    expected_text = probe.normalize_phrase(phrase) if phrase is not None else None

    result = probe.check_ivr_text(attempt, object(), expected_text)

    assert result.outcome == outcome
    assert result.dial_success is True
    assert result.recording == attempt.recording
