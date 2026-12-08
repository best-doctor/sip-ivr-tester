from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import wave

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "sip_probe.py"
DESTINATION = "sip:+79990000000@sip.example.org"


@pytest.fixture()
def fake_pjsua(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = tmp_path / "pjsua"
    client.write_text(f"#!{sys.executable}\n" """import pathlib
import sys
import wave

config_path = pathlib.Path(sys.argv[1].split('=', 1)[1])
config = config_path.stem
if config_path.read_bytes() == b'--username=fixture-user\\n--password=fixture-password\\n':
    if config_path.stat().st_mode & 0o777 != 0o600:
        sys.exit(6)
    config = 'ringing'
record = '--auto-rec' in sys.argv
recording = next((arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--rec-file=')), None)
duration = int(next(arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--duration=')))
if record != bool(recording) or (not record and duration != 1):
    sys.exit(2)
if config == 'invalid-registrar':
    print('Error: invalid SIP URL in registrar argument', file=sys.stderr)
    sys.exit(0)
if config == 'forbidden':
    print('SIP registration failed, status=403 (Forbidden)', flush=True)
else:
    print('registration success, status=200 (OK)', flush=True)
    if not input().startswith('call new sip:'):
        sys.exit(3)
    if config in ('answered', 'no-audio'):
        print('Call 0 state changed to CONFIRMED', flush=True)
        print('Call 0 is DISCONNECTED [reason=200 (OK)]', flush=True)
    elif config in ('ringing', 'race'):
        print('Call 0 state changed to EARLY (183 Session Progress)', flush=True)
        print('Call 0 state changed to EARLY (180 Ringing)', flush=True)
        if not record:
            if input() != 'call hangup_all':
                sys.exit(5)
            if config_path.stem == config:
                config_path.with_suffix('.cancelled').touch()
            if config == 'race':
                print('Call 0 state changed to CONFIRMED', flush=True)
            print('Call 0 is DISCONNECTED [reason=487 (Request Terminated)]', flush=True)
    else:
        print('Call 0 is DISCONNECTED [reason=486 (Busy Here)]', flush=True)
if input() != 'shutdown':
    sys.exit(4)
if config == 'answered' and record:
    with wave.open(recording, 'wb') as audio:
        audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        audio.writeframes(bytes([1, 0]) * (8000 * duration))
""")
    client.chmod(0o700)
    monkeypatch.setenv("PATH", f'{tmp_path}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.delenv("CALL_TESTER_RECORD_SECONDS", raising=False)


@pytest.mark.usefixtures("fake_pjsua")
@pytest.mark.parametrize(
    ("record", "first", "second", "expected", "exit_code"),
    [
        (True, "answered", "busy", [("answered", None)], 0),
        (True, "busy", "answered", [("call_failed", 486), ("answered", None)], 0),
        (True, "forbidden", "busy", [("registration_failed", 403), ("call_failed", 486)], 1),
        (True, "ringing", "answered", [("call_timeout", None), ("answered", None)], 0),
        (True, "no-audio", "answered", [("recording_failed", None), ("answered", None)], 0),
        (False, "ringing", "busy", [("ringing", 180)], 0),
        (False, "busy", "ringing", [("call_failed", 486), ("ringing", 180)], 0),
        (False, "answered", "busy", [("answered_before_cancel", 200)], 0),
        (False, "race", "busy", [("answered_before_cancel", 200)], 0),
    ],
)
def test__sip_probe__ordered_routes(
    tmp_path: pathlib.Path,
    record: bool,
    first: str,
    second: str,
    expected: list[tuple[str, int | None]],
    exit_code: int,
) -> None:
    """
    Arrange: подставляем консольный клиент и два маршрута с заданными ответами.
    Act: запускаем утилиту через её обычную команду.
    Assert: проверяем порядок попыток, исходы, SIP-коды и код выхода.
    """
    first_config = tmp_path / f"{first}.conf"
    second_config = tmp_path / f"{second}.conf"
    first_config.touch()
    second_config.touch()
    record_dir = tmp_path / "recordings"

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            *(["--record"] if record else []),
            "--timeout",
            "5",
            "--record-dir",
            str(record_dir),
            "--route",
            str(first_config),
            DESTINATION,
            "--route",
            str(second_config),
            DESTINATION,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == exit_code, result.stderr
    outcomes = [json.loads(line) for line in result.stdout.splitlines()]
    recordings = [item.pop("recording") for item in outcomes if "recording" in item]
    assert outcomes == [
        {"route": index, "outcome": outcome, "sip_code": code}
        for index, (outcome, code) in enumerate(expected, start=1)
    ]
    if record:
        assert sorted(record_dir.iterdir()) == sorted(map(pathlib.Path, recordings))
    else:
        assert not record_dir.exists()
        attempted_configs = (first_config, second_config)[: len(outcomes)]
        assert sorted(tmp_path.glob("*.cancelled")) == sorted(
            config.with_suffix(".cancelled")
            for config in attempted_configs
            if config.stem in {"ringing", "race"}
        )
    assert len(recordings) == int(record and exit_code == 0)
    for recording in recordings:
        with wave.open(recording, "rb") as audio:
            assert audio.getnframes() == 10 * audio.getframerate()


@pytest.mark.usefixtures('fake_pjsua')
@pytest.mark.parametrize('sip_debug', [False, True])
def test__sip_probe__logs_startup_error_only_in_sip_debug_mode(
    tmp_path: pathlib.Path, sip_debug: bool,
) -> None:
    """
    Arrange: SIP-клиент пишет ошибку настройки в stderr и завершается с кодом 0.
    Act: запускаем проверку с флагом отладки и без него.
    Assert: диагностические события появляются только с флагом, а JSON-результат одинаков.
    """
    config = tmp_path / 'invalid-registrar.conf'
    config.touch()

    result = subprocess.run(
        [
            sys.executable, str(SCRIPT), '--route', str(config), DESTINATION,
            *(['--sip-debug'] if sip_debug else []),
        ],
        capture_output=True, text=True, timeout=10, check=False,
    )

    assert result.returncode == 1
    assert json.loads(result.stdout)['outcome'] == 'registration_client_exited'
    events = {event['event']: event for event in map(json.loads, result.stderr.splitlines())}
    assert ('pjsua output' in events) == sip_debug
    assert ('pjsua exited' in events) == sip_debug
    if sip_debug:
        assert events['pjsua output']['message'] == 'Error: invalid SIP URL in registrar argument'
        assert events['pjsua exited']['stage'] == 'registration'
        assert events['pjsua exited']['returncode'] == 0


@pytest.mark.usefixtures("fake_pjsua")
@pytest.mark.parametrize("flags", [(), ("--require-text",), ("--record", "--json")])
def test__sip_probe__live_recording_and_output(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...],
) -> None:
    """
    Arrange: подставляем ответившую АТС и локальное распознавание приветствия.
    Act: запускаем live с заданной длительностью и параметрами вывода.
    Assert: проверяем итоговый лог, условия вывода JSON и сохранения WAV.
    """
    (tmp_path / "vosk.py").write_text('''
def SetLogLevel(level):
    pass

class Model:
    def __init__(self, **kwargs):
        pass

class KaldiRecognizer:
    def __init__(self, model, rate):
        pass

    def AcceptWaveform(self, frames):
        return False

    def FinalResult(self):
        return '{"text": "добрый день"}'
''')
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("CALL_TESTER_RECORD_SECONDS", "15")
    config = tmp_path / "answered.conf"
    config.touch()
    record_dir = tmp_path / "recordings"

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--live", "--record-seconds", "25",
         "--record-dir", str(record_dir), "--route", str(config), DESTINATION, *flags],
        capture_output=True, text=True, timeout=15, check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "добрый день" in result.stderr
    assert "Check passed" in result.stderr
    events = [json.loads(line) for line in result.stderr.splitlines()]
    assert any(event.get("max_seconds") == 25 for event in events)
    if "--record" in flags:
        recording = pathlib.Path(json.loads(result.stdout)["recording"])
        assert str(recording) in result.stderr
        assert list(record_dir.iterdir()) == [recording]
        with wave.open(str(recording), "rb") as audio:
            assert audio.getnframes() == 25 * audio.getframerate()
    else:
        assert result.stdout == ""
        assert not record_dir.exists()


@pytest.mark.usefixtures('fake_pjsua')
def test__sip_probe__config_from_environment(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Arrange: передаём тестовый SIP-конфиг с переносами строк через переменную окружения.
    Act: запускаем пробу с --destination и подставным pjsua.
    Assert: проверяем успешный дозвон, отсутствие пароля в выводе и удаление файла.
    """
    temp_dir = tmp_path / 'configs'
    temp_dir.mkdir()
    monkeypatch.setenv('TMPDIR', str(temp_dir))
    monkeypatch.setenv(
        'CALL_TESTER_SIP_CONFIG', '--username=fixture-user\n--password=fixture-password\n',
    )

    result = subprocess.run(
        [sys.executable, str(SCRIPT), '--destination', DESTINATION],
        capture_output=True, text=True, timeout=10, check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'route': 1, 'outcome': 'ringing', 'sip_code': 180}
    assert 'fixture-password' not in result.stdout + result.stderr
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize(
    ('sip_config', 'message'),
    [
        (None, '--destination requires CALL_TESTER_SIP_CONFIG.'),
        (' \n', 'CALL_TESTER_SIP_CONFIG must contain a pjsua configuration.'),
    ],
    ids=['missing-config', 'blank-config'],
)
def test__sip_probe__config_from_environment_missing(
    monkeypatch: pytest.MonkeyPatch, sip_config: str | None, message: str,
) -> None:
    """
    Arrange: оставляем SIP-конфиг пустым или убираем переменную окружения.
    Act: запускаем CLI с --destination.
    Assert: проверяем сообщение об ошибке и код завершения.
    """
    if sip_config is None:
        monkeypatch.delenv('CALL_TESTER_SIP_CONFIG', raising=False)
    else:
        monkeypatch.setenv('CALL_TESTER_SIP_CONFIG', sip_config)

    result = subprocess.run(
        [sys.executable, str(SCRIPT), '--destination', DESTINATION],
        capture_output=True, text=True, timeout=10, check=False,
    )

    assert result.returncode == 2
    assert message in result.stderr
    assert result.stdout == ''
