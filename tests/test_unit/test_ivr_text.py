from __future__ import annotations

import asyncio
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
    probe = importlib.import_module('probe_workflow')
    models = importlib.import_module('probe_models')
    attempt = models.CallAttempt(
        outcome=models.CallOutcome.ANSWERED, dial_success=True, recording=pathlib.Path('call.wav'),
    )
    monkeypatch.setattr(probe, 'transcribe_wav', lambda *_: transcript)
    expected_text = probe.normalize_phrase(phrase) if phrase is not None else None

    result = probe.check_ivr_text(attempt, object(), expected_text)

    assert result.outcome is models.CallOutcome(outcome)
    assert result.dial_success is True
    assert result.recording == attempt.recording
    assert attempt.outcome is models.CallOutcome.ANSWERED


@pytest.mark.parametrize(
    ('live', 'require_text', 'expect_text'),
    [(True, False, None), (False, True, None), (False, False, 'приветствие')],
    ids=['live', 'require-text', 'expect-text'],
)
def test__run_probe__rejects_missing_speech_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    live: bool,
    require_text: bool,
    expect_text: str | None,
) -> None:
    """
    Arrange: включаем распознавание речи и передаём параметры без модели.
    Act: запускаем проверку маршрутов через workflow.
    Assert: получаем ошибку до звонка, отчёта о попытке и создания каталога записи.
    """
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[2] / 'scripts'))
    probe = importlib.import_module('probe_workflow')
    models = importlib.import_module('probe_models')
    options = models.ProbeOptions(
        routes=((tmp_path / 'provider.conf', 'sip:+12025550123@sip.example.org'),),
        timeout=5,
        record_seconds=10,
        record_dir=tmp_path / 'recordings',
        record=True,
        live=live,
        require_text=require_text,
        expect_text=expect_text,
    )
    monkeypatch.setattr(probe, 'call_via_pjsua', lambda *_, **__: pytest.fail('Начался SIP-вызов.'))

    with pytest.raises(ValueError, match='Speech recognition requires a loaded model'):
        asyncio.run(
            probe.run_probe(options, 'pjsua', None, lambda *_: pytest.fail('Получен отчёт о попытке.'))
        )

    assert not options.record_dir.exists()
