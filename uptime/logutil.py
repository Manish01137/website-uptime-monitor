"""Logging setup: the same messages go to the console and to logs/monitor.log."""

import logging
from logging.handlers import RotatingFileHandler

from . import config


def setup_logging(verbose: bool = False) -> None:
    config.LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.handlers.clear()

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    # Rotate at 2 MB, keep 3 old files, so the log never fills the disk.
    file_handler = RotatingFileHandler(config.LOG_FILE, maxBytes=2_000_000,
                                       backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
