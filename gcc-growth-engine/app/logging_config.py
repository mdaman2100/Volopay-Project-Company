"""Structured logging setup with UTC timestamps and stage context."""

from __future__ import annotations

import logging
import sys
import time


class StageContextFilter(logging.Filter):
    """Ensure every log record includes a stage attribute."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "stage"):
            record.stage = "app"
        return True


class UtcFormatter(logging.Formatter):
    """Formatter emitting UTC ISO-like timestamps."""

    converter = time.gmtime

    def __init__(self) -> None:
        super().__init__(
            fmt="%(asctime)sZ | %(levelname)-8s | stage=%(stage)s | %(name)s | %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )


def configure_logging(level: str = "INFO") -> None:
    """Configure root application logging safely without exposing secrets."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(numeric_level)
    handler.setFormatter(UtcFormatter())
    handler.addFilter(StageContextFilter())

    root_logger.handlers.clear()
    root_logger.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    """Return a module logger."""
    return logging.getLogger(name)
