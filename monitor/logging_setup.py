"""Send log messages to the screen and to a file in logs/."""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from monitor.config import PROJECT_DIR

LOG_DIR = PROJECT_DIR / "logs"


def setup_logging(name: str, log_dir: Path = LOG_DIR) -> logging.Logger:
    """Log to logs/<name>.log. Each script has its own file.

    A file is renamed at 1 MB and the last 3 old ones are kept, so logs
    cannot fill the disk.
    """
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("monitor")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for old in list(logger.handlers):  # calling this twice must not double the lines
        logger.removeHandler(old)
        old.close()

    layout = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers = [RotatingFileHandler(log_dir / f"{name}.log", maxBytes=1_000_000,
                                    backupCount=3, encoding="utf-8")]
    if sys.stderr.isatty():  # cron has no screen, so there the file is enough
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(layout)
        logger.addHandler(handler)
    return logger
