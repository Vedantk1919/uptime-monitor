import logging

import pytest

from monitor.logging_setup import setup_logging


@pytest.fixture(autouse=True)
def reset_logger():
    yield
    logger = logging.getLogger("monitor")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.propagate = True


def test_messages_from_any_module_reach_the_file_once(tmp_path):
    setup_logging("uptime", tmp_path / "logs")
    setup_logging("uptime", tmp_path / "logs")  # a second call must not repeat lines
    logging.getLogger("monitor.uptime").warning("site is down")
    text = (tmp_path / "logs" / "uptime.log").read_text()
    assert text.count("site is down") == 1
    assert "WARNING" in text
