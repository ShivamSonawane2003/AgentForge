import logging
import sys
from datetime import datetime
from pathlib import Path

_LOGGER_CONFIGURED = False
_CONFIGURED_LOGGERS = set()


def setup_logging(name, group=None, use_date_folder=True):
    global _LOGGER_CONFIGURED

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)

    if not _LOGGER_CONFIGURED:
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
        )

        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(logging.DEBUG)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

        _LOGGER_CONFIGURED = True

    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    logger.propagate = True

    log_key = group or name or "monorepo"
    if log_key not in _CONFIGURED_LOGGERS:
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
        )

        log_dir = Path(__file__).resolve().parents[1] / "logs"
        if use_date_folder:
            log_dir = log_dir / datetime.utcnow().strftime("%Y-%m-%d")
        log_dir.mkdir(parents=True, exist_ok=True)

        file_handler = logging.FileHandler(log_dir / f"{log_key}.log")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        _CONFIGURED_LOGGERS.add(log_key)

    return logger

