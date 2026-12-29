from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from monitor import history, storage
from monitor.storage import UptimeResult, VitalsResult

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def conn(tmp_path):
    connection = storage.connect(tmp_path / "test.db")
    yield connection
    connection.close()


def save(conn, minutes, status="up", ms=100.0):
    storage.save_uptime(conn, UptimeResult("A", "https://a.example",
                                           NOW + timedelta(minutes=minutes), status,
                                           response_ms=ms))


def test_uptime_percent_leaves_out_unknown(conn):
    for minutes, status in enumerate(["up", "up", "up", "down", "unknown"]):
        save(conn, minutes, status)
    assert history.uptime_percent(history.uptime(conn, "A", NOW)) == 75
    save(conn, 100, "unknown")
    only_unknown = history.uptime(conn, "A", NOW + timedelta(minutes=50))
    assert history.uptime_percent(only_unknown) is None


def test_only_the_chosen_period_is_read(conn):
    save(conn, -10)
    save(conn, 10)
    assert len(history.uptime(conn, "A", NOW)) == 1


def test_slots_show_the_worst_status_and_ignore_failed_response_times(conn):
    save(conn, 0, "up", 100)
    save(conn, 5, "down", 9000)
    save(conn, 10, "up", 200)
    slots = history.in_buckets(history.uptime(conn, "A", NOW), 30)
    assert slots["status"].tolist() == ["down"]
    assert slots["response_ms"].tolist() == [150]


def test_time_without_checks_is_an_empty_slot(conn):
    save(conn, 0)
    save(conn, 120)
    slots = history.in_buckets(history.uptime(conn, "A", NOW), 60)
    assert len(slots) == 3
    assert pd.isna(slots["response_ms"][1]) and pd.isna(slots["status"][1])


def test_times_are_shown_in_this_computers_timezone(conn):
    save(conn, 0)
    shown = history.uptime(conn, "A", NOW)["checked_at"][0]
    assert shown == pd.Timestamp(NOW.astimezone().replace(tzinfo=None))


def test_long_gaps_break_the_line_and_short_ones_do_not(conn):
    for hours in (0, 6, 30):
        storage.save_vitals(conn, VitalsResult("A", "https://a.example",
                                               NOW + timedelta(hours=hours), "mobile",
                                               lab_lcp_ms=1000))
    frame = history.vitals(conn, "A", "mobile", NOW)
    broken = history.break_at_gaps(frame, timedelta(hours=13))
    assert broken["lab_lcp_ms"].isna().tolist() == [False, False, True, False]
    assert len(history.break_at_gaps(frame, timedelta(days=9))) == 3


def test_an_empty_database_is_fine(conn):
    assert history.sites(conn) == []
    assert history.latest_check(conn) is None
    assert history.problems(conn, "A").empty
    empty = history.uptime(conn, "A", NOW)
    assert history.uptime_percent(empty) is None
    assert history.in_buckets(empty, 60).empty
    assert history.vitals(conn, "A", "mobile", NOW).empty
