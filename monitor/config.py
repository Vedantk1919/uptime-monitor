"""Read config.yaml and .env, and explain clearly when something is wrong.

Run `python -m monitor.config` to check config.yaml after editing it.
"""

import ipaddress
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values

PROJECT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_DIR / "config.yaml"
ENV_PATH = PROJECT_DIR / ".env"

CHECKS = ("uptime", "vitals")
RATED_METRICS = ("lcp_ms", "cls", "inp_ms", "tbt_ms")
LAB_METRICS = ("lcp_ms", "cls", "tbt_ms")


class ConfigError(Exception):
    """A setting is missing or wrong. The message says which one."""


@dataclass(frozen=True)
class Site:
    name: str
    url: str
    checks: tuple[str, ...] = CHECKS
    enabled: bool = True

    @property
    def is_local(self) -> bool:
        return _is_local(self.url)


@dataclass(frozen=True)
class UptimeSettings:
    timeout_seconds: float
    failures_before_alert: int


@dataclass(frozen=True)
class RatingLimits:
    good: float
    poor: float


@dataclass(frozen=True)
class VitalsAlertSettings:
    checks_in_a_row: int
    baseline_checks: int
    worse_by_percent: float
    min_change: dict[str, float]


@dataclass(frozen=True)
class VitalsSettings:
    strategy: str
    timeout_seconds: float
    ratings: dict[str, RatingLimits]
    alerts: VitalsAlertSettings


@dataclass(frozen=True)
class Config:
    sites: tuple[Site, ...]
    uptime: UptimeSettings
    vitals: VitalsSettings

    def sites_for(self, check: str) -> list[Site]:
        """The enabled sites that want this kind of check."""
        return [s for s in self.sites if s.enabled and check in s.checks]


@dataclass(frozen=True)
class Secrets:
    # repr=False keeps these out of logs and error messages.
    pagespeed_api_key: str = field(repr=False)
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str = field(repr=False)
    alert_to: str


# --- small helpers that check one value each -------------------------------

def _section(value, where: str, required: tuple, optional: tuple = ()) -> dict:
    """Check that value is a group of settings with exactly the expected names."""
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected a group of settings")
    missing = [k for k in required if k not in value]
    if missing:
        raise ConfigError(f"{where}: missing {', '.join(missing)}")
    unknown = [str(k) for k in value if k not in required + optional]
    if unknown:
        raise ConfigError(
            f"{where}: unknown setting {', '.join(unknown)} "
            f"(allowed: {', '.join(required + optional)})"
        )
    return value


def _number(value, where: str, allow_zero: bool = False) -> float:
    # In Python True counts as a number, so rule it out by hand.
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not ok or not (0 <= value < float("inf")) or (value == 0 and not allow_zero):
        kind = "zero or more" if allow_zero else "above zero"
        raise ConfigError(f"{where}: must be a number {kind}, not {value!r}")
    return value


def _count(value, where: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ConfigError(f"{where}: must be a whole number, 1 or more, not {value!r}")
    return value


def _is_local(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False  # a normal domain name


# --- the parts of config.yaml ----------------------------------------------

def _parse_site(raw, number: int) -> Site:
    where = f"sites, item {number}"
    _section(raw, where, ("name", "url"), ("checks", "enabled"))

    name = raw["name"]
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"{where}: name must be text")
    name = name.strip()
    where = f"site '{name}'"

    url = raw["url"]
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        valid = parts and parts.scheme in ("http", "https") and parts.hostname
        if valid:
            parts.port  # raises ValueError if the port is not a real one
    except ValueError:
        valid = False
    if not valid or any(c.isspace() for c in url):
        raise ConfigError(f"{where}: url must look like https://example.com, not {url!r}")

    checks = raw.get("checks", list(CHECKS))
    if not isinstance(checks, list) or not checks or any(c not in CHECKS for c in checks):
        raise ConfigError(f"{where}: checks must be a list with uptime, vitals or both")

    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError(f"{where}: enabled must be true or false")

    if "vitals" in checks and _is_local(url):
        raise ConfigError(
            f"{where}: Google cannot reach a local address, so use checks: [uptime]"
        )
    return Site(name, url, tuple(checks), enabled)


def _parse_sites(raw) -> tuple[Site, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("sites: add at least one site")
    sites = tuple(_parse_site(item, n) for n, item in enumerate(raw, start=1))
    seen = set()
    for site in sites:
        if site.name.lower() in seen:
            raise ConfigError(f"site '{site.name}': this name is used twice")
        seen.add(site.name.lower())
    return sites


def _parse_uptime(raw) -> UptimeSettings:
    _section(raw, "uptime", ("timeout_seconds", "failures_before_alert"))
    return UptimeSettings(
        _number(raw["timeout_seconds"], "uptime.timeout_seconds"),
        _count(raw["failures_before_alert"], "uptime.failures_before_alert"),
    )


def _parse_vitals(raw) -> VitalsSettings:
    _section(raw, "vitals", ("strategy", "timeout_seconds", "ratings", "alerts"))
    if raw["strategy"] not in ("mobile", "desktop"):
        raise ConfigError("vitals.strategy: must be mobile or desktop")

    _section(raw["ratings"], "vitals.ratings", RATED_METRICS)
    ratings = {}
    for metric in RATED_METRICS:
        where = f"vitals.ratings.{metric}"
        limits = _section(raw["ratings"][metric], where, ("good", "poor"))
        good = _number(limits["good"], f"{where}.good")
        poor = _number(limits["poor"], f"{where}.poor")
        if good >= poor:
            raise ConfigError(f"{where}: good must be smaller than poor")
        ratings[metric] = RatingLimits(good, poor)

    where = "vitals.alerts"
    alerts = _section(raw["alerts"], where,
                      ("checks_in_a_row", "baseline_checks", "worse_by_percent", "min_change"))
    changes = _section(alerts["min_change"], f"{where}.min_change", LAB_METRICS)
    return VitalsSettings(
        strategy=raw["strategy"],
        timeout_seconds=_number(raw["timeout_seconds"], "vitals.timeout_seconds"),
        ratings=ratings,
        alerts=VitalsAlertSettings(
            checks_in_a_row=_count(alerts["checks_in_a_row"], f"{where}.checks_in_a_row"),
            baseline_checks=_count(alerts["baseline_checks"], f"{where}.baseline_checks"),
            worse_by_percent=_number(alerts["worse_by_percent"], f"{where}.worse_by_percent"),
            min_change={
                m: _number(changes[m], f"{where}.min_change.{m}", allow_zero=True)
                for m in LAB_METRICS
            },
        ),
    )


# --- what the rest of the project uses --------------------------------------

def load_config(path: Path = CONFIG_PATH) -> Config:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"{path} not found") from None
    except yaml.YAMLError as error:
        raise ConfigError(f"{path} is not valid YAML: {error}") from None
    _section(raw, "config.yaml", ("sites", "uptime", "vitals"))
    return Config(
        _parse_sites(raw["sites"]),
        _parse_uptime(raw["uptime"]),
        _parse_vitals(raw["vitals"]),
    )


def load_secrets(path: Path = ENV_PATH) -> Secrets:
    """Read .env. Empty values are allowed: each part checks for what it needs."""
    # A real environment variable wins over the same name in .env.
    values = {**dotenv_values(path), **os.environ}

    def get(name: str, default: str = "") -> str:
        return (values.get(name) or default).strip()

    port = get("SMTP_PORT", "587")
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ConfigError(".env: SMTP_PORT must be a port number such as 587")
    return Secrets(
        pagespeed_api_key=get("PAGESPEED_API_KEY"),
        smtp_host=get("SMTP_HOST", "smtp.gmail.com"),
        smtp_port=int(port),
        smtp_user=get("SMTP_USER"),
        # Google shows App Passwords with spaces, which are not part of them.
        smtp_password=get("SMTP_PASSWORD").replace(" ", ""),
        alert_to=get("ALERT_TO"),
    )


def main() -> int:
    try:
        config = load_config()
    except ConfigError as error:
        print(f"Problem in config: {error}", file=sys.stderr)
        return 1
    print(f"config.yaml is fine. {len(config.sites)} sites:")
    for site in config.sites:
        paused = "" if site.enabled else "  (paused)"
        print(f"  {site.name}: {site.url}  [{', '.join(site.checks)}]{paused}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
