import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from monitor import storage
from monitor.storage import UptimeResult, VitalsResult

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
URL = "https://example.com"


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "data" / "test.db"  # the folder does not exist yet


@pytest.fixture
def conn(db_path):
    connection = storage.connect(db_path)
    yield connection
    connection.close()


def uptime(minutes=0, site="Example", status="up", **extra):
    return UptimeResult(site, URL, NOW + timedelta(minutes=minutes), status, **extra)


def test_uptime_result_is_still_there_after_reopening(conn, db_path):
    saved = uptime(status="down", http_status=500, response_ms=81.5, error="HTTP 500")
    storage.save_uptime(conn, saved)
    conn.close()
    again = storage.connect(db_path)
    assert storage.recent_uptime(again, "Example", 10) == [saved]
    again.close()


def test_recent_uptime_is_newest_first_limited_and_per_site(conn):
    for minutes in (5, 0, 10):  # saved out of order on purpose
        storage.save_uptime(conn, uptime(minutes))
    storage.save_uptime(conn, uptime(20, site="Other"))
    times = [r.checked_at for r in storage.recent_uptime(conn, "Example", 2)]
    assert times == [NOW + timedelta(minutes=10), NOW + timedelta(minutes=5)]


def test_checks_in_the_same_second_keep_their_order(conn):
    storage.save_uptime(conn, uptime(status="up"))
    storage.save_uptime(conn, uptime(status="down"))
    assert [r.status for r in storage.recent_uptime(conn, "Example", 2)] == ["down", "up"]


def test_lab_and_real_user_values_are_kept_apart(conn):
    saved = VitalsResult("Example", URL, NOW, "mobile", lab_lcp_ms=3100, lab_cls=0.0,
                         lab_tbt_ms=250, field_lcp_ms=2100, field_cls=0.05,
                         field_inp_ms=180, field_scope="origin")
    storage.save_vitals(conn, saved)
    assert storage.recent_vitals(conn, "Example", "mobile", 1) == [saved]


def test_missing_inp_stays_missing_and_is_not_zero(conn):
    storage.save_vitals(conn, VitalsResult("Example", URL, NOW, "mobile", lab_cls=0.0))
    row = storage.recent_vitals(conn, "Example", "mobile", 1)[0]
    assert row.field_inp_ms is None
    assert row.lab_cls == 0.0


def test_mobile_and_desktop_do_not_mix(conn):
    storage.save_vitals(conn, VitalsResult("Example", URL, NOW, "mobile"))
    storage.save_vitals(conn, VitalsResult("Example", URL, NOW, "desktop"))
    assert len(storage.recent_vitals(conn, "Example", "mobile", 10)) == 1


def test_times_from_another_timezone_are_the_same_moment(conn):
    india = timezone(timedelta(hours=5, minutes=30))
    storage.save_uptime(conn, UptimeResult("Example", URL, NOW.astimezone(india), "up"))
    stored = conn.execute("SELECT checked_at FROM uptime_checks").fetchone()[0]
    assert stored == "2026-01-15T12:00:00+00:00"
    assert storage.recent_uptime(conn, "Example", 1)[0].checked_at == NOW


def test_bad_values_are_refused(conn):
    with pytest.raises(ValueError, match="timezone"):
        storage.save_uptime(conn, UptimeResult("Example", URL, datetime(2026, 1, 1), "up"))
    with pytest.raises(sqlite3.IntegrityError):
        storage.save_uptime(conn, uptime(status="maybe"))
    assert storage.recent_uptime(conn, "Example", 1) == []


def test_same_problem_is_recorded_only_once_while_open(conn):
    assert storage.open_problem(conn, "Example", "uptime", "timeout", NOW)
    assert not storage.open_problem(conn, "Example", "uptime", "timeout", NOW)
    assert storage.open_problem(conn, "Example", "lab_lcp_ms", "slow", NOW)
    assert storage.open_problem(conn, "Other", "uptime", "timeout", NOW)
    assert len(storage.open_problems(conn)) == 3


def test_problem_can_happen_again_after_it_ends(conn):
    storage.open_problem(conn, "Example", "uptime", "timeout", NOW)
    assert storage.close_problem(conn, "Example", "uptime", NOW)
    assert not storage.close_problem(conn, "Example", "uptime", NOW)
    assert storage.open_problems(conn) == []
    assert storage.open_problem(conn, "Example", "uptime", "timeout", NOW)


def test_problem_waits_for_email_until_marked_even_if_it_ended(conn):
    storage.open_problem(conn, "Example", "uptime", "timeout", NOW)
    storage.close_problem(conn, "Example", "uptime", NOW + timedelta(minutes=5))
    [waiting] = storage.problems_to_email(conn)
    assert waiting.closed_at == NOW + timedelta(minutes=5)
    storage.mark_notified(conn, waiting.id, NOW)
    assert storage.problems_to_email(conn) == []


def test_dashboard_can_read_while_a_check_is_writing(conn, db_path):
    storage.save_uptime(conn, uptime())
    conn.execute("BEGIN IMMEDIATE")  # a write that has not finished
    reader = storage.connect(db_path)
    assert len(storage.recent_uptime(reader, "Example", 10)) == 1
    reader.close()
    conn.rollback()
