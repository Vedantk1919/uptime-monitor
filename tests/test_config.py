import copy

import pytest
import yaml

from monitor.config import (CONFIG_PATH, PROJECT_DIR, ConfigError, load_config,
                            load_secrets)

SECRET_NAMES = ("PAGESPEED_API_KEY", "SMTP_HOST", "SMTP_PORT", "SMTP_USER",
                "SMTP_PASSWORD", "ALERT_TO")

VALID = {
    "sites": [{"name": "Example", "url": "https://example.com"}],
    "uptime": {"timeout_seconds": 10, "failures_before_alert": 3},
    "vitals": {
        "strategy": "mobile",
        "timeout_seconds": 120,
        "ratings": {
            "lcp_ms": {"good": 2500, "poor": 4000},
            "cls": {"good": 0.1, "poor": 0.25},
            "inp_ms": {"good": 200, "poor": 500},
            "tbt_ms": {"good": 200, "poor": 600},
        },
        "alerts": {
            "checks_in_a_row": 2, "baseline_checks": 7, "worse_by_percent": 20,
            "min_change": {"lcp_ms": 200, "cls": 0.02, "tbt_ms": 50},
        },
    },
}


@pytest.fixture
def raw():
    return copy.deepcopy(VALID)


@pytest.fixture
def load(tmp_path):
    def _load(data):
        path = tmp_path / "config.yaml"
        path.write_text(data if isinstance(data, str) else yaml.safe_dump(data))
        return load_config(path)
    return _load


@pytest.fixture
def clean_env(monkeypatch):
    for name in SECRET_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_shipped_config_is_valid():
    config = load_config(CONFIG_PATH)
    assert config.uptime.failures_before_alert == 3
    # A local site must never be sent to PageSpeed.
    assert not any(site.is_local for site in config.sites_for("vitals"))


def test_site_gets_both_checks_and_is_enabled_by_default(raw, load):
    site = load(raw).sites[0]
    assert site.checks == ("uptime", "vitals")
    assert site.enabled


def test_sites_for_skips_paused_sites_and_other_checks(raw, load):
    raw["sites"] += [
        {"name": "Paused", "url": "https://a.example", "enabled": False},
        {"name": "Local", "url": "http://localhost:8050", "checks": ["uptime"]},
    ]
    config = load(raw)
    assert [s.name for s in config.sites_for("uptime")] == ["Example", "Local"]
    assert [s.name for s in config.sites_for("vitals")] == ["Example"]


@pytest.mark.parametrize("url", ["example.com", "ftp://example.com", "https://", "",
                                 None, "https://exa mple.com", "http://localhost:abc",
                                 "http://[bad"])
def test_bad_url_is_rejected(raw, load, url):
    raw["sites"][0]["url"] = url
    with pytest.raises(ConfigError, match="site 'Example': url"):
        load(raw)


@pytest.mark.parametrize("url", ["http://localhost:8050", "http://127.0.0.1",
                                 "http://192.168.1.5", "http://[::1]:80"])
def test_vitals_on_a_local_site_is_rejected(raw, load, url):
    raw["sites"][0]["url"] = url
    with pytest.raises(ConfigError, match="Google cannot reach"):
        load(raw)


def test_duplicate_names_are_rejected(raw, load):
    raw["sites"].append({"name": "example", "url": "https://b.example"})
    with pytest.raises(ConfigError, match="used twice"):
        load(raw)


@pytest.mark.parametrize("change, message", [
    (lambda c: c.pop("uptime"), "missing uptime"),
    (lambda c: c.update(sites=[]), "at least one site"),
    (lambda c: c["sites"][0].update(cheks=["uptime"]), "unknown setting cheks"),
    (lambda c: c["sites"][0].update(checks=["ping"]), "checks must be"),
    (lambda c: c["sites"][0].update(enabled="no"), "enabled must be"),
    (lambda c: c["uptime"].update(timeout_seconds=0), "above zero"),
    (lambda c: c["uptime"].update(timeout_seconds=True), "above zero"),
    (lambda c: c["uptime"].update(failures_before_alert=2.5), "whole number"),
    (lambda c: c["vitals"].update(strategy="tablet"), "mobile or desktop"),
    (lambda c: c["vitals"]["ratings"]["cls"].update(good=0.3), "good must be smaller"),
    (lambda c: c["vitals"]["alerts"]["min_change"].pop("cls"), "missing cls"),
])
def test_mistakes_give_a_clear_error(raw, load, change, message):
    change(raw)
    with pytest.raises(ConfigError, match=message):
        load(raw)


def test_broken_or_missing_file_gives_a_clear_error(load, tmp_path):
    with pytest.raises(ConfigError, match="not valid YAML"):
        load("sites: [")
    with pytest.raises(ConfigError, match="expected a group"):
        load("")
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml")


def test_secrets_are_read_but_never_printed(clean_env, tmp_path):
    env = tmp_path / ".env"
    env.write_text("PAGESPEED_API_KEY=key123\nSMTP_PASSWORD=abcd efgh ijkl mnop\n")
    secrets = load_secrets(env)
    assert secrets.pagespeed_api_key == "key123"
    assert secrets.smtp_password == "abcdefghijklmnop"
    assert "key123" not in repr(secrets)
    assert "abcdefghijklmnop" not in repr(secrets)


def test_missing_env_file_gives_empty_secrets(clean_env, tmp_path):
    secrets = load_secrets(tmp_path / "nope")
    assert secrets.smtp_password == ""
    assert secrets.smtp_port == 587


def test_bad_smtp_port_is_rejected(clean_env, tmp_path):
    env = tmp_path / ".env"
    env.write_text("SMTP_PORT=mail\n")
    with pytest.raises(ConfigError, match="SMTP_PORT"):
        load_secrets(env)


def test_env_example_lists_every_secret_and_holds_no_real_ones(clean_env):
    example = PROJECT_DIR / ".env.example"
    assert all(f"{name}=" in example.read_text() for name in SECRET_NAMES)
    secrets = load_secrets(example)
    assert secrets.pagespeed_api_key == secrets.smtp_password == ""
