from __future__ import annotations

import logging
import os
import sys

from structlog import PrintLoggerFactory, configure, make_filtering_bound_logger
from structlog.dev import ConsoleRenderer
from structlog.processors import TimeStamper, add_log_level


def configure_logging(level: str) -> None:
    configure(
        processors=[
            add_log_level,
            TimeStamper(fmt='%H:%M:%S', utc=False),
            ConsoleRenderer(colors=sys.stderr.isatty() and 'NO_COLOR' not in os.environ),
        ],
        wrapper_class=make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=PrintLoggerFactory(file=sys.stderr),
    )
