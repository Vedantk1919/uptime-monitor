"""These tests use a fake mail server, so no real email is ever sent."""

import fcntl
import smtplib
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from monitor import alerts, storage
from monitor.config import CONFIG_PATH, Secrets, Site, load_config
from monitor.storage import UptimeResult, VitalsResult

CONFIG = load_config(CONFIG_PATH)
SITE = Site("Example", "https://example.com")
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
SECRETS = Secrets("key", "mail.example", 587, "me@example.com", "app-password",
                  "you@example.com")


@pytest.fixture
def conn(tmp_path):
    connection = storage.connect(tmp_path / "test.db")
    yield connection
    connection.close()


@pytest.fixture
def mail(monkeypatch, tmp_path):
    """A fake mail server. Set mail.broken to an error to make sending fail."""
    class Mail:
        broken = None
        sent = []
        steps = []

    Mail.sent, Mail.steps = [], []

    class FakeSMTP:
        def __init__(self, host, port, timeout, context=None):
            if Mail.broken:
                raise Mail.broken
            Mail.steps.append("connect")

        def __enter__(self): return self
        def __exit__(self, *args): return False
        def starttls(self, context): Mail.steps.append("encrypt")
        def login(self, user, password): Mail.steps.append("login")
        def send_message(self, message): Mail.sent.append(message)

    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(alerts.smtplib, "SMTP_SSL", FakeSMTP)
    return Mail


class Checks:
    """Saves one check after another, then runs the alert rules, like cron does."""

    def __init__(self, conn, tmp_path):
        self.conn, self.lock, self.count = conn, tmp_path / "lock", 0

    def _time(self):
        self.count += 1
        return START + timedelta(hours=self.count)

    def uptime(self, *statuses, site=SITE):
        for status in statuses:
            storage.save_uptime(self.conn, UptimeResult(
                site.name, site.url, self._time(), status, error="could not connect"))
            alerts.check_uptime(self.conn, site, CONFIG)
            self.send()

    def vitals(self, column, *values, scope="page", site=SITE):
        for value in values:
            storage.save_vitals(self.conn, VitalsResult(
                site.name, site.url, self._time(), "mobile", field_scope=scope,
                **{column: value}))
            alerts.check_vitals(self.conn, site, CONFIG)
            self.send()

    def send(self, secrets=SECRETS):
        return alerts.send_pending(self.conn, secrets, self.lock)


@pytest.fixture
def checks(conn, tmp_path, mail):
    return Checks(conn, tmp_path)


# --- downtime ---

def test_third_failure_sends_one_email_and_later_ones_send_none(checks, mail):
    checks.uptime("up", "down", "down")
    assert mail.sent == []
    checks.uptime("down")
    assert len(mail.sent) == 1
    assert mail.sent[0]["Subject"] == "[Uptime monitor] Example: Site is down"
    assert "could not connect" in mail.sent[0].get_content()
    checks.uptime("down", "down", "down")
    assert len(mail.sent) == 1


def test_failures_must_be_in_a_row(checks, mail):
    checks.uptime("down", "down", "up", "down", "down")
    assert mail.sent == []


def test_a_second_outage_sends_a_second_email(checks, mail, conn):
    checks.uptime("down", "down", "down", "up")
    assert storage.open_problems(conn) == []
    checks.uptime("down", "down", "down")
    assert len(mail.sent) == 2


def test_unknown_checks_neither_count_nor_break_the_row(checks, mail):
    checks.uptime("unknown", "unknown", "unknown", "down", "unknown", "down")
    assert mail.sent == []
    checks.uptime("down")
    assert len(mail.sent) == 1


def test_each_site_is_counted_alone(checks, mail):
    other = Site("Other", "https://other.example")
    checks.uptime("down", "down")
    checks.uptime("down", "down", site=other)
    assert mail.sent == []


# --- vitals: lab ---

def test_lab_lcp_needs_two_bad_checks_in_a_row(checks, mail):
    checks.vitals("lab_lcp_ms", *[2000] * 7, 3000)
    assert mail.sent == []
    checks.vitals("lab_lcp_ms", 3000)
    assert len(mail.sent) == 1
    assert "now 3000 ms (Needs improvement), normally 2000 ms (Good)" in mail.sent[0].get_content()
    checks.vitals("lab_lcp_ms", 3000, 3100)
    assert len(mail.sent) == 1


def test_one_bad_run_between_good_ones_is_ignored(checks, mail):
    checks.vitals("lab_lcp_ms", *[2000] * 7, 3000, 2000, 3000, 2000)
    assert mail.sent == []


def test_no_vitals_alert_before_normal_is_known(checks, mail):
    checks.vitals("lab_lcp_ms", *[2000] * 6, 9000, 9000)
    assert mail.sent == []


@pytest.mark.parametrize("metric, normal, value, worse", [
    ("lcp_ms", 1000, 1200, True),    # exactly 20% worse, still Good
    ("lcp_ms", 1500, 1750, False),   # 17% worse, same rating
    ("lcp_ms", 2400, 2650, True),    # only 10% worse, but the rating dropped
    ("lcp_ms", 2450, 2550, False),   # rating dropped, but the change is tiny
    ("lcp_ms", 2000, 1000, False),   # better
    ("cls", 0.01, 0.02, False),      # 100% worse, but tiny
    ("cls", 0.095, 0.105, False),    # rating dropped, but tiny
    ("cls", 0.10, 0.12, True),       # exactly the smallest change that counts
    ("cls", 0.0, 0.0, False),
    ("tbt_ms", 0, 40, False),
    ("tbt_ms", 0, 50, True),
])
def test_when_a_lab_value_counts_as_worse(metric, normal, value, worse):
    assert alerts.lab_got_worse(metric, value, normal, CONFIG.vitals) is worse


def test_failed_checks_without_values_are_skipped(checks, mail):
    checks.vitals("lab_lcp_ms", *[2000] * 7, 3000, None, 3000)
    assert len(mail.sent) == 1


def test_a_vital_can_alert_again_after_recovering(checks, mail, conn):
    checks.vitals("lab_lcp_ms", *[2000] * 7, 3000, 3000, 2000)
    assert len(storage.open_problems(conn)) == 1  # one good check is not enough
    checks.vitals("lab_lcp_ms", 2000)
    assert storage.open_problems(conn) == []
    checks.vitals("lab_lcp_ms", 2000, 2000, 2000, 3000, 3000)
    assert len(mail.sent) == 2


def test_a_lasting_change_becomes_the_new_normal_without_more_emails(checks, mail, conn):
    checks.vitals("lab_lcp_ms", *[2000] * 7, *[3000] * 20)
    assert len(mail.sent) == 1
    assert storage.open_problems(conn) == []
    checks.vitals("lab_lcp_ms", 5000, 5000)  # getting even worse is a new problem
    assert len(mail.sent) == 2


def test_a_new_url_does_not_use_the_old_history(checks, mail):
    checks.vitals("lab_lcp_ms", *[2000] * 7)
    checks.vitals("lab_lcp_ms", 9000, 9000, site=Site("Example", "https://new.example"))
    assert mail.sent == []


# --- vitals: real users ---

def test_inp_alerts_only_when_its_rating_drops(checks, mail):
    checks.vitals("field_inp_ms", *[100] * 7, 190, 190)  # 90% worse, still Good
    assert mail.sent == []


def test_inp_rating_drop_sends_one_email(checks, mail):
    checks.vitals("field_inp_ms", *[190] * 7, 210, 210, 210)
    assert len(mail.sent) == 1
    assert "INP rating dropped (real users)" in mail.sent[0]["Subject"]


def test_real_user_lcp_and_cls_never_alert(checks, mail):
    checks.vitals("field_lcp_ms", *[2000] * 7, 9000, 9000)
    checks.vitals("field_cls", *[0.0] * 7, 0.9, 0.9)
    assert mail.sent == []


def test_page_inp_is_not_compared_with_whole_website_inp(checks, mail):
    checks.vitals("field_inp_ms", *[100] * 7, scope="page")
    checks.vitals("field_inp_ms", 300, 300, scope="origin")
    assert mail.sent == []


# --- sending ---

def test_a_failed_email_is_sent_later(checks, mail, conn):
    mail.broken = smtplib.SMTPServerDisconnected("no server")
    checks.uptime("down", "down", "down")
    assert mail.sent == [] and len(storage.problems_to_email(conn)) == 1
    mail.broken = None
    checks.uptime("up")
    assert len(mail.sent) == 1
    assert "already over" in mail.sent[0].get_content()


def test_without_email_settings_the_alert_waits(checks, conn, mail):
    storage.open_problem(conn, "Example", "uptime", "down", START)
    assert checks.send(replace(SECRETS, smtp_password="")) == 0
    assert len(storage.problems_to_email(conn)) == 1
    assert checks.send() == 1


def test_two_scripts_cannot_send_the_same_alert_together(checks, conn, mail):
    storage.open_problem(conn, "Example", "uptime", "down", START)
    with open(checks.lock, "w") as other_script:
        fcntl.flock(other_script, fcntl.LOCK_EX)
        assert checks.send() == 0
    assert checks.send() == 1


def test_connection_is_encrypted_before_login(mail):
    alerts.send_email(SECRETS, "Subject", "Text")
    assert mail.steps == ["connect", "encrypt", "login"]
    mail.steps.clear()
    alerts.send_email(replace(SECRETS, smtp_port=465), "Two\nlines", "Text")
    assert mail.steps == ["connect", "login"]
    assert mail.sent[-1]["Subject"] == "Two lines"
