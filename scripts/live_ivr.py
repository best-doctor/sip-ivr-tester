from __future__ import annotations

import asyncio
import json
import logging
import os
import pathlib
import shutil
import struct
import sys

from structlog import get_logger
from vosk import KaldiRecognizer, Model

PCM_HEADER = struct.Struct('<4sI4s4sIHHIIHH4sI')


async def show_live_transcript(
    recording: pathlib.Path, model: Model, finished: asyncio.Event
) -> str:
    while not recording.exists() or recording.stat().st_size < PCM_HEADER.size:
        if finished.is_set():
            return ''
        await asyncio.sleep(0.1)

    segments = []
    partial = ''
    logger = get_logger()
    interactive = sys.stderr.isatty() and logger.is_enabled_for(logging.INFO)
    with recording.open('rb') as audio:
        # pjsua заполняет длины RIFF и data только при закрытии записи.
        riff, _, wav, fmt, fmt_size, codec, channels, rate, _, _, bits, data, _ = (
            PCM_HEADER.unpack(audio.read(PCM_HEADER.size))
        )
        if (riff, wav, fmt, fmt_size, codec, channels, bits, data) != (
            b'RIFF', b'WAVE', b'fmt ', 16, 1, 1, 16, b'data',
        ):
            raise ValueError('Expected a mono 16-bit PCM stream from pjsua.')
        recognizer = KaldiRecognizer(model, rate)
        try:
            while True:
                frames = audio.read(3200)
                if not frames:
                    if finished.is_set():
                        break
                    await asyncio.sleep(0.1)
                    continue
                if recognizer.AcceptWaveform(frames):
                    text = json.loads(recognizer.Result())['text']
                    if partial:
                        sys.stderr.write('\r\033[2K')
                        partial = ''
                    if text:
                        segments.append(text)
                        logger.info('IVR', text=text)
                elif interactive:
                    text = json.loads(recognizer.PartialResult())['partial']
                    if text != partial:
                        width = max(1, shutil.get_terminal_size().columns - 8)
                        color = '\033[36m' if 'NO_COLOR' not in os.environ else ''
                        reset = '\033[0m' if color else ''
                        line = f'{color}IVR › {text[-width:]}{reset}' if text else ''
                        sys.stderr.write(f'\r\033[2K{line}')
                        sys.stderr.flush()
                        partial = text
        finally:
            if partial:
                sys.stderr.write('\r\033[2K')
                sys.stderr.flush()

    text = json.loads(recognizer.FinalResult())['text']
    if text:
        segments.append(text)
        logger.info('IVR', text=text)
    return ' '.join(segments)
