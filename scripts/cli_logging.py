from __future__ import annotations

import functools
import logging
import os
import shutil
import sys
import textwrap

from structlog import PrintLoggerFactory, configure, make_filtering_bound_logger
from structlog.dev import ConsoleRenderer
from structlog.processors import JSONRenderer, TimeStamper, add_log_level


def configure_logging(level: str) -> None:
    interactive = sys.stderr.isatty()
    colors = interactive and 'NO_COLOR' not in os.environ
    renderer: functools.partial[str] | JSONRenderer
    if interactive:
        timestamper = TimeStamper(fmt='%H:%M:%S', utc=False)
        renderer = functools.partial(
            render_live_console, renderer=ConsoleRenderer(colors=colors), colors=colors,
        )
    else:
        timestamper = TimeStamper(fmt='iso')
        renderer = JSONRenderer(ensure_ascii=False)
    configure(
        processors=[add_log_level, timestamper, renderer],
        wrapper_class=make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=PrintLoggerFactory(file=sys.stderr),
    )


def render_live_console(
    logger: object,
    method_name: str,
    event: dict[str, object],
    *,
    renderer: ConsoleRenderer,
    colors: bool,
) -> str:
    if event.get('event') != 'IVR' or not isinstance(text := event.get('text'), str):
        return renderer(logger, method_name, event)

    heading_event = {key: value for key, value in event.items() if key != 'text'}
    heading = renderer(logger, method_name, heading_event).rstrip()
    indent = ' ' * 9 + '│ '
    width = max(len(indent) + 1, shutil.get_terminal_size().columns - 1)
    transcript = textwrap.fill(text, width, initial_indent=indent, subsequent_indent=indent)
    if colors:
        transcript = f'\033[36m{transcript}\033[0m'
    return f'{heading}\n{transcript}'
