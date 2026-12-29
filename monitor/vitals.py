"""Measure Core Web Vitals with Google's PageSpeed Insights API, and save them.

One answer from Google holds two kinds of data, which we never mix:
  lab    one simulated page load, done just now
  field  what real Chrome users had over the last 28 days, if there are enough

INP needs real users clicking, so it exists only as field data. Without it we
show TBT instead, which is a lab metric.

Run `python -m monitor.vitals` to measure every site once.
"""

import logging
import sys
import time
from contextlib import closing
from datetime import datetime, timezone

import requests

from monitor import storage
from monitor.config import (Config, ConfigError, RatingLimits, Site, VitalsSettings,
                            load_config, load_secrets)
from monitor.logging_setup import setup_logging
from monitor.storage import VitalsResult

logger = logging.getLogger("monitor.vitals")

API_URL = "https://pagespeedonline.googleapis.com/pagespeedonline/v5/runPagespeed"
RETRY_WAIT_SECONDS = 10

# Google's name for each audit -> our column, and the decimals we keep.
LAB_AUDITS = {
    "largest-contentful-paint": ("lab_lcp_ms", 0),
    "cumulative-layout-shift": ("lab_cls", 4),
    "total-blocking-time": ("lab_tbt_ms", 0),
}
# Google sends field CLS as a whole number: 5 means 0.05.
FIELD_METRICS = {
    "LARGEST_CONTENTFUL_PAINT_MS": ("field_lcp_ms", 1),
    "CUMULATIVE_LAYOUT_SHIFT_SCORE": ("field_cls", 100),
    "INTERACTION_TO_NEXT_PAINT": ("field_inp_ms", 1),
}


class PageSpeedError(Exception):
    """Google could not give us a result. The message says why."""


# --- ratings -----------------------------------------------------------------

def rate(value: float, limits: RatingLimits) -> str:
    if value <= limits.good:
        return "Good"
    if value <= limits.poor:
        return "Needs improvement"
    return "Poor"


def responsiveness(result: VitalsResult) -> tuple[str, str, float | None]:
    """Which responsiveness metric to show: (rating name, label, value).

    INP if Google has it, otherwise TBT, clearly labelled as a lab metric.
    """
    if result.field_inp_ms is not None:
        return "inp_ms", "INP (real users)", result.field_inp_ms
    return "tbt_ms", "TBT (lab metric, INP unavailable)", result.lab_tbt_ms


# --- reading Google's answer -------------------------------------------------

def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_lab(data: dict) -> dict:
    audits = (data.get("lighthouseResult") or {}).get("audits") or {}
    values = {}
    for audit, (column, decimals) in LAB_AUDITS.items():
        value = (audits.get(audit) or {}).get("numericValue")
        if _is_number(value):
            values[column] = round(value, decimals)
    return values


def parse_field(data: dict) -> dict:
    """Real-user values for this page, or for the whole website if it has none.

    All values come from the same place, so a page's LCP is never shown next to
    the whole website's INP.
    """
    page = data.get("loadingExperience") or {}
    origin = data.get("originLoadingExperience") or {}
    sources = (
        (page, "origin" if page.get("origin_fallback") else "page"),
        (origin, "origin"),
    )
    for source, scope in sources:
        metrics = source.get("metrics") or {}
        values = {}
        for name, (column, divide_by) in FIELD_METRICS.items():
            value = (metrics.get(name) or {}).get("percentile")
            if _is_number(value):
                values[column] = value / divide_by
        if values:
            return {**values, "field_scope": scope}
    return {}


def _lab_problem(data: dict, lab: dict) -> str | None:
    """Why the lab test gave no values, or only some."""
    if len(lab) == len(LAB_AUDITS):
        return None
    problem = (data.get("lighthouseResult") or {}).get("runtimeError") or {}
    reason = problem.get("message") or problem.get("code") or "some lab values are missing"
    return f"lab test failed: {reason}"


# --- asking Google -----------------------------------------------------------

def _google_message(response: requests.Response) -> str:
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = "no details given"
    return f"HTTP {response.status_code}: {message}"


def fetch(url: str, settings: VitalsSettings, api_key: str) -> dict:
    """Ask Google to test a page. Tries once more if Google has a passing fault."""
    for attempt in (1, 2):
        try:
            response = requests.get(
                API_URL,
                params={"url": url, "strategy": settings.strategy.upper(),
                        "category": "PERFORMANCE"},
                # In a header, so the key can never show up in a logged URL.
                headers={"X-Goog-Api-Key": api_key},
                timeout=settings.timeout_seconds,
            )
        except requests.Timeout:
            problem = f"no answer from Google within {settings.timeout_seconds:g} seconds"
        except requests.RequestException as error:
            problem = f"could not reach Google ({type(error).__name__})"
        else:
            if response.ok:
                try:
                    data = response.json()
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    return data
                problem = "Google's answer could not be read"
            else:
                problem = _google_message(response)
                if response.status_code < 500:  # a bad key or limit: retrying won't help
                    raise PageSpeedError(problem)
        if attempt == 1:
            logger.info("%s: %s. Trying once more.", url, problem)
            time.sleep(RETRY_WAIT_SECONDS)
    raise PageSpeedError(problem)


def check_site(site: Site, settings: VitalsSettings, api_key: str) -> VitalsResult:
    checked_at = datetime.now(timezone.utc)
    try:
        data = fetch(site.url, settings, api_key)
    except PageSpeedError as error:
        return VitalsResult(site.name, site.url, checked_at, settings.strategy,
                            error=str(error))
    lab = parse_lab(data)
    return VitalsResult(site.name, site.url, checked_at, settings.strategy,
                        **lab, **parse_field(data), error=_lab_problem(data, lab))


# --- the log line for each site ----------------------------------------------

def _show(metric: str, value: float | None, settings: VitalsSettings) -> str:
    if value is None:
        return "no data"
    text = f"{value:.2f}" if metric == "cls" else f"{value:.0f} ms"
    return f"{text} ({rate(value, settings.ratings[metric])})"


def describe(result: VitalsResult, settings: VitalsSettings) -> str:
    lab = (f"lab: LCP {_show('lcp_ms', result.lab_lcp_ms, settings)}, "
           f"CLS {_show('cls', result.lab_cls, settings)}, "
           f"TBT {_show('tbt_ms', result.lab_tbt_ms, settings)}")
    if result.field_scope is None:
        field = "real users: no data"
    else:
        scope = "this page" if result.field_scope == "page" else "whole website"
        field = (f"real users, {scope}: LCP {_show('lcp_ms', result.field_lcp_ms, settings)}, "
                 f"CLS {_show('cls', result.field_cls, settings)}")
    metric, label, value = responsiveness(result)
    return f"{lab} | {field} | {label} {_show(metric, value, settings)}"


def run_checks(config: Config, conn, api_key: str) -> list[VitalsResult]:
    """Measure every enabled site and save each result."""
    results = []
    for site in config.sites_for("vitals"):
        try:
            result = check_site(site, config.vitals, api_key)
            storage.save_vitals(conn, result)
        except Exception:  # a surprise with one site must not stop the others
            logger.exception("%s: the check itself failed", site.name)
            continue
        results.append(result)
        if result.error:
            logger.warning("%s: %s", site.name, result.error)
        if result.field_scope or result.lab_lcp_ms is not None:
            logger.info("%s: %s", site.name, describe(result, config.vitals))
    return results


def main() -> int:
    from monitor import alerts  # here, because alerts itself uses rate() from this file

    setup_logging("vitals")
    try:
        config = load_config()
        secrets = load_secrets()
        api_key = secrets.pagespeed_api_key
        if not api_key:
            raise ConfigError("PAGESPEED_API_KEY is empty in .env")
    except ConfigError as error:
        logger.error("Problem in config: %s", error)
        return 1
    with closing(storage.connect()) as conn:
        run_checks(config, conn, api_key)
        for site in config.sites_for("vitals"):
            alerts.check_vitals(conn, site, config)
        alerts.send_pending(conn, secrets)
    return 0


if __name__ == "__main__":
    sys.exit(main())
