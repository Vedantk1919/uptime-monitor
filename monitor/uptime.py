"""Check whether each site is up, and save the result.

Run `python -m monitor.uptime` to check every site once.
"""

import logging
import socket
import sys
import time
from contextlib import closing
from datetime import datetime, timezone

import requests
from urllib3.exceptions import NameResolutionError

from monitor import alerts, storage
from monitor.config import Config, ConfigError, Site, load_config, load_secrets
from monitor.logging_setup import setup_logging
from monitor.storage import UptimeResult

logger = logging.getLogger("monitor.uptime")

HEADERS = {"User-Agent": "uptime-monitor/1.0"}

# Two well-known servers. If we can reach neither, the fault is our own internet.
INTERNET_TEST_HOSTS = (("www.google.com", 443), ("one.one.one.one", 443))


def internet_works() -> bool:
    for address in INTERNET_TEST_HOSTS:
        try:
            with socket.create_connection(address, timeout=5):
                return True
        except OSError:
            continue
    return False


def _explain(error: requests.RequestException, timeout: float) -> str:
    """Turn a long technical error into a short sentence."""
    if isinstance(error, requests.exceptions.SSLError):
        return "security certificate problem"
    if isinstance(error, requests.Timeout):
        return f"no answer within {timeout:g} seconds"
    if isinstance(error, requests.TooManyRedirects):
        return "too many redirects"
    if isinstance(error, requests.ConnectionError):
        cause = getattr(error.args[0], "reason", None) if error.args else None
        if isinstance(cause, NameResolutionError):
            return "could not find the server (DNS)"
        return "could not connect"
    return f"request failed ({type(error).__name__})"


def check_site(site: Site, timeout: float, online=internet_works) -> UptimeResult:
    """Request the page once. Any answer below HTTP 400 counts as up."""
    checked_at = datetime.now(timezone.utc)
    start = time.perf_counter()
    try:
        # stream=True: we need the answer, not the whole page.
        with requests.get(site.url, headers=HEADERS, timeout=timeout, stream=True) as response:
            code = response.status_code
        response_ms = round((time.perf_counter() - start) * 1000, 1)
    except requests.RequestException as error:
        reason = _explain(error, timeout)
        # A local site does not need the internet, so it never gets this excuse.
        if not site.is_local and not online():
            return UptimeResult(site.name, site.url, checked_at, "unknown",
                                error="our own internet connection is down")
        return UptimeResult(site.name, site.url, checked_at, "down", error=reason)

    if code >= 400:
        return UptimeResult(site.name, site.url, checked_at, "down", code, response_ms,
                            f"HTTP {code}")
    return UptimeResult(site.name, site.url, checked_at, "up", code, response_ms)


def run_checks(config: Config, conn, online=internet_works) -> list[UptimeResult]:
    """Check every enabled site and save each result."""
    results = []
    for site in config.sites_for("uptime"):
        try:
            result = check_site(site, config.uptime.timeout_seconds, online)
            storage.save_uptime(conn, result)
        except Exception:  # a surprise with one site must not stop the others
            logger.exception("%s: the check itself failed", site.name)
            continue
        results.append(result)
        if result.status == "up":
            logger.info("%s: up, HTTP %s in %.0f ms", site.name, result.http_status,
                        result.response_ms)
        else:
            logger.warning("%s: %s, %s", site.name, result.status, result.error)
    return results


def main() -> int:
    setup_logging("uptime")
    try:
        config = load_config()
        secrets = load_secrets()
    except ConfigError as error:
        logger.error("Problem in config: %s", error)
        return 1
    with closing(storage.connect()) as conn:
        run_checks(config, conn)
        for site in config.sites_for("uptime"):
            alerts.check_uptime(conn, site, config)
        alerts.send_pending(conn, secrets)
    return 0


if __name__ == "__main__":
    sys.exit(main())
