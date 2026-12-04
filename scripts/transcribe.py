from __future__ import annotations

import argparse
import json
import os
import pathlib
import types
import typing
import wave

from structlog import get_logger

from cli_logging import configure_logging
from settings import load_settings

if typing.TYPE_CHECKING:
    from vosk import Model

MODEL_NAMES = types.MappingProxyType({
    'ru': 'vosk-model-small-ru-0.22',
    'en': 'vosk-model-small-en-us-0.15',
})


def load_speech_model(language: str) -> Model:
    # Vosk устанавливается только для команд, которые распознают речь.
    from vosk import Model, SetLogLevel

    SetLogLevel(-1)
    model_name = MODEL_NAMES[language]
    local_model = pathlib.Path(__file__).resolve().parents[1] / 'models' / model_name
    try:
        if not os.environ.get('VOSK_MODEL_PATH') and local_model.is_dir():
            return Model(model_path=str(local_model))
        return Model(model_name=model_name)
    except Exception as error:
        # Vosk поднимает базовый Exception при ошибке создания модели.
        raise RuntimeError(f'Could not load model {model_name}: {error}') from error


def transcribe_wav(audio_path: pathlib.Path, model: Model) -> str:
    # При обычном дозвоне Vosk может отсутствовать.
    from vosk import KaldiRecognizer

    with wave.open(str(audio_path), 'rb') as audio:
        if audio.getnchannels() != 1 or audio.getsampwidth() != 2 or audio.getcomptype() != 'NONE':
            raise ValueError('Expected a mono 16-bit PCM WAV file.')

        recognizer = KaldiRecognizer(model, audio.getframerate())
        segments = []
        while frames := audio.readframes(4000):
            if recognizer.AcceptWaveform(frames):
                segments.append(json.loads(recognizer.Result())['text'])
        segments.append(json.loads(recognizer.FinalResult())['text'])

    return ' '.join(filter(None, segments))


def main() -> None:
    parser = argparse.ArgumentParser(description='Transcribe a WAV file locally with Vosk.')
    parser.add_argument('audio', type=pathlib.Path, help='Path to a WAV file.')
    parser.add_argument('--language', choices=MODEL_NAMES, help='Recognition language (default: ru).')
    args = parser.parse_args()
    settings = load_settings(parser, language=args.language)
    configure_logging(settings.log_level)
    logger = get_logger()

    logger.info('Transcribing recording', language=settings.language)
    try:
        text = transcribe_wav(args.audio, load_speech_model(settings.language))
    except ModuleNotFoundError as error:
        parser.exit(1, f'Missing dependency {error.name}. Run pdm install -G stt.\n')
    except (OSError, EOFError, ValueError, RuntimeError, wave.Error) as error:
        parser.exit(1, f'Transcription failed: {error}\n')
    print(text)
    if text:
        logger.info('Transcription completed')
    else:
        logger.warning('No speech recognized')


if __name__ == '__main__':
    main()
