"""Decide when something is wrong, and send one email per problem.

Two separate steps, so a failed email is never lost:
  1. The rules compare saved results and open or close a problem.
  2. send_pending() emails every problem that nobody has been told about yet.

Run `python -m monitor.alerts --test` to send yourself a test email.
"""

import argparse
import fcntl
import logging
import smtplib
import ssl
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from statistics import median

from monitor import storage
from monitor.config import (LAB_METRICS, Config, ConfigError, Secrets, Site,
                            VitalsSettings, load_secrets)
from monitor.logging_setup import setup_logging
from monitor.storage import Problem
from monitor.vitals import rate

logger = logging.getLogger("monitor.alerts")

RATINGS = ("Good", "Needs improvement", "Poor")  # best to worst
KIND_NAMES = {
    "uptime": "Site is down",
    "lab_lcp_ms": "LCP got worse (lab)",
    "lab_cls": "CLS got worse (lab)",
    "lab_tbt_ms": "TBT got worse (lab)",
    "field_inp_ms": "INP rating dropped (real users)",
}
TINY = 1e-9  # stops 0.12 - 0.10 from counting as slightly less than 0.02


# --- step 1: the rules --------------------------------------------------------

def check_uptime(conn, site: Site, config: Config) -> None:
    """Open a problem after enough failures in a row. One good check closes it."""
    needed = config.uptime.failures_before_alert
    # "unknown" says nothing about the site, so those checks are skipped.
    results = [r for r in storage.recent_uptime(conn, site.name, needed, known_only=True)
               if r.url == site.url]
    if not results:
        return
    if results[0].status == "up":
        if storage.close_problem(conn, site.name, "uptime", results[0].checked_at):
            logger.info("%s: is up again", site.name)
    elif len(results) == needed and all(r.status == "down" for r in results):
        details = (f"{site.url} failed {needed} checks in a row. "
                   f"Latest reason: {results[0].error}.")
        if storage.open_problem(conn, site.name, "uptime", details, results[-1].checked_at):
            logger.warning("%s: new problem. %s", site.name, details)


def rating_dropped(value: float, normal: float, limits) -> bool:
    return RATINGS.index(rate(value, limits)) > RATINGS.index(rate(normal, limits))


def lab_got_worse(metric: str, value: float, normal: float, settings: VitalsSettings) -> bool:
    """A lower rating OR a big enough percentage rise, but never for a tiny change."""
    change = value - normal
    if change <= 0 or change < settings.alerts.min_change[metric] - TINY:
        return False
    big_rise = change >= normal * settings.alerts.worse_by_percent / 100 - TINY
    return big_rise or rating_dropped(value, normal, settings.ratings[metric])


def _show(metric: str, value: float) -> str:
    return f"{value:.3f}" if metric == "cls" else f"{value:.0f} ms"


def _check_vital(conn, site: Site, settings: VitalsSettings, kind: str, metric: str,
                 history: list, is_worse) -> None:
    """Compare the newest checks with the median of the ones just before them.

    history is newest first. The newest checks are left out of the median, so a
    bad result cannot make itself look normal.
    """
    in_a_row = settings.alerts.checks_in_a_row
    needed = in_a_row + settings.alerts.baseline_checks
    history = [r for r in history if getattr(r, kind) is not None][:needed]
    if len(history) < needed:
        return  # we do not know what is normal yet
    newest = history[:in_a_row]
    normal = median(getattr(r, kind) for r in history[in_a_row:])
    worse = [is_worse(getattr(r, kind), normal) for r in newest]

    if all(worse):
        value, limits = getattr(newest[0], kind), settings.ratings[metric]
        details = (f"{site.url} ({settings.strategy}): now {_show(metric, value)} "
                   f"({rate(value, limits)}), normally {_show(metric, normal)} "
                   f"({rate(normal, limits)}). Bad for {in_a_row} checks in a row.")
        if storage.open_problem(conn, site.name, kind, details, newest[-1].checked_at):
            logger.warning("%s: %s. %s", site.name, KIND_NAMES[kind], details)
    elif not any(worse):
        # Needing the same number of good checks stops one lucky run closing it.
        if storage.close_problem(conn, site.name, kind, newest[0].checked_at):
            logger.info("%s: '%s' is over", site.name, KIND_NAMES[kind])


def check_vitals(conn, site: Site, config: Config) -> None:
    settings = config.vitals
    # Fetch extra rows, because failed checks have no values and are skipped.
    limit = 3 * (settings.alerts.checks_in_a_row + settings.alerts.baseline_checks)
    history = [r for r in storage.recent_vitals(conn, site.name, settings.strategy, limit)
               if r.url == site.url]

    for metric in LAB_METRICS:
        _check_vital(conn, site, settings, f"lab_{metric}", metric, history,
                     lambda value, normal, m=metric: lab_got_worse(m, value, normal, settings))

    # Real-user INP: only a lower rating counts. Data for one page is never
    # compared with data for the whole website.
    with_inp = [r for r in history if r.field_inp_ms is not None]
    same_scope = [r for r in with_inp if r.field_scope == with_inp[0].field_scope]
    _check_vital(conn, site, settings, "field_inp_ms", "inp_ms", same_scope,
                 lambda value, normal: rating_dropped(value, normal, settings.ratings["inp_ms"]))


# --- step 2: the email --------------------------------------------------------

def build_email(problem: Problem) -> tuple[str, str]:
    """The subject and the text for one problem."""
    title = KIND_NAMES.get(problem.kind, problem.kind)
    since = problem.opened_at.astimezone().strftime("%d %b %Y, %H:%M %Z")
    lines = [title, "", f"Site: {problem.site}", f"Since: {since}", problem.details, ""]
    if problem.closed_at:
        ended = problem.closed_at.astimezone().strftime("%d %b %Y, %H:%M %Z")
        lines.append(f"This is already over. It ended {ended}.")
    else:
        lines.append("You will not get another email about this problem while it lasts.")
    return f"[Uptime monitor] {problem.site}: {title}", "\n".join(lines)


def email_is_set_up(secrets: Secrets) -> bool:
    return bool(secrets.smtp_user and secrets.smtp_password and secrets.alert_to)


def send_email(secrets: Secrets, subject: str, body: str) -> None:
    message = EmailMessage()
    message["Subject"] = " ".join(subject.split())  # a subject must be one line
    message["From"] = secrets.smtp_user
    message["To"] = secrets.alert_to
    message.set_content(body)

    context = ssl.create_default_context()
    if secrets.smtp_port == 465:  # this port is encrypted from the start
        server = smtplib.SMTP_SSL(secrets.smtp_host, secrets.smtp_port, timeout=30,
                                  context=context)
    else:
        server = smtplib.SMTP(secrets.smtp_host, secrets.smtp_port, timeout=30)
    with server:
        if secrets.smtp_port != 465:
            server.starttls(context=context)  # encrypt before sending the password
        server.login(secrets.smtp_user, secrets.smtp_password)
        server.send_message(message)


def send_pending(conn, secrets: Secrets, lock_path: Path | None = None) -> int:
    """Email each new problem once. Returns how many emails were sent."""
    lock_path = lock_path or storage.DB_PATH.with_name("email.lock")
    with open(lock_path, "w") as lock:
        try:
            # The uptime and vitals scripts may run together. Only one may send.
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        waiting = storage.problems_to_email(conn)
        if waiting and not email_is_set_up(secrets):
            logger.warning("%d alert(s) not emailed: fill in SMTP_USER, SMTP_PASSWORD "
                           "and ALERT_TO in .env", len(waiting))
            return 0
        sent = 0
        for problem in waiting:
            try:
                send_email(secrets, *build_email(problem))
            except (smtplib.SMTPException, OSError, ValueError) as error:
                logger.error("Email failed, will try again next time: %s", error)
                break
            storage.mark_notified(conn, problem.id, datetime.now(timezone.utc))
            logger.info("%s: alert emailed (%s)", problem.site, problem.kind)
            sent += 1
        return sent


def main() -> int:
    parser = argparse.ArgumentParser(description="Email alerts")
    parser.add_argument("--test", action="store_true", required=True,
                        help="send one test email to ALERT_TO")
    parser.parse_args()
    setup_logging("alerts")
    try:
        secrets = load_secrets()
        if not email_is_set_up(secrets):
            raise ConfigError("fill in SMTP_USER, SMTP_PASSWORD and ALERT_TO in .env")
        send_email(secrets, "[Uptime monitor] Test email", "Your alert emails work.")
    except (ConfigError, smtplib.SMTPException, OSError, ValueError) as error:
        logger.error("Test email failed: %s", error)
        return 1
    logger.info("Test email sent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
