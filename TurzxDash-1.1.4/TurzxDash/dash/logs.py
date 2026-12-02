"""File logging with rotation + crash capture, so problems are diagnosable from a normal (windowless) run."""
from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import app_data_dir

_logger = logging.getLogger("turzxdash")


def log_dir() -> Path:
    path = app_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def setup_logging() -> Path:
    path = log_dir() / "turzxdash.log"
    if not _logger.handlers:
        handler = RotatingFileHandler(path, maxBytes=512_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        _logger.addHandler(handler)
        _logger.setLevel(logging.INFO)

        def hook(exc_type, exc, tb):
            _logger.error("Uncaught exception", exc_info=(exc_type, exc, tb))

        def thread_hook(args):
            _logger.error("Uncaught exception in thread %s", getattr(args.thread, "name", "?"),
                          exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

        sys.excepthook = hook
        threading.excepthook = thread_hook
    return path


def info(message: str) -> None:
    _logger.info(message)


def error(message: str) -> None:
    _logger.error(message)
