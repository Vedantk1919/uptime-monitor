"""Save results in SQLite and read them back.

Three tables:
  uptime_checks  one row per uptime check
  vitals_checks  one row per PageSpeed check, with lab and real-user values apart
  problems       one row per problem, so each is emailed once and not repeated

Times are stored in UTC, so they stay correct if the computer's timezone changes.

Run `python -m monitor.storage` to see how many rows are saved.
"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from monitor.config import PROJECT_DIR

DB_PATH = PROJECT_DIR / "data" / "monitor.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS uptime_checks (
    id          INTEGER PRIMARY KEY,
    site        TEXT NOT NULL,
    url         TEXT NOT NULL,
    checked_at  TEXT NOT NULL,
    -- unknown: our own internet was down, so we cannot blame the site
    status      TEXT NOT NULL CHECK (status IN ('up', 'down', 'unknown')),
    http_status INTEGER,
    response_ms REAL,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS uptime_by_site ON uptime_checks (site, checked_at);

CREATE TABLE IF NOT EXISTS vitals_checks (
    id           INTEGER PRIMARY KEY,
    site         TEXT NOT NULL,
    url          TEXT NOT NULL,
    checked_at   TEXT NOT NULL,
    strategy     TEXT NOT NULL CHECK (strategy IN ('mobile', 'desktop')),
    -- lab: one simulated page load, reacts at once
    lab_lcp_ms   REAL,
    lab_cls      REAL,
    lab_tbt_ms   REAL,
    -- field: real Chrome users over the last 28 days, reacts slowly
    field_lcp_ms REAL,
    field_cls    REAL,
    field_inp_ms REAL,
    -- page: data for this exact page. origin: for the whole website
    field_scope  TEXT CHECK (field_scope IN ('page', 'origin')),
    error        TEXT
);
CREATE INDEX IF NOT EXISTS vitals_by_site ON vitals_checks (site, strategy, checked_at);

CREATE TABLE IF NOT EXISTS problems (
    id          INTEGER PRIMARY KEY,
    site        TEXT NOT NULL,
    kind        TEXT NOT NULL,   -- 'uptime' or a vital, such as 'lab_lcp_ms'
    details     TEXT NOT NULL,
    opened_at   TEXT NOT NULL,
    closed_at   TEXT,            -- empty while the problem is still going on
    notified_at TEXT             -- empty until the email has been sent
);
-- The database itself refuses a second open problem of the same kind.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_problem
    ON problems (site, kind) WHERE closed_at IS NULL;
"""


@dataclass(frozen=True)
class UptimeResult:
    site: str
    url: str
    checked_at: datetime
    status: str
    http_status: int | None = None
    response_ms: float | None = None
    error: str | None = None


@dataclass(frozen=True)
class VitalsResult:
    site: str
    url: str
    checked_at: datetime
    strategy: str
    lab_lcp_ms: float | None = None
    lab_cls: float | None = None
    lab_tbt_ms: float | None = None
    field_lcp_ms: float | None = None
    field_cls: float | None = None
    field_inp_ms: float | None = None
    field_scope: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class Problem:
    id: int
    site: str
    kind: str
    details: str
    opened_at: datetime
    closed_at: datetime | None
    notified_at: datetime | None


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    """Open the database, creating the file and tables the first time."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)  # wait if another script is writing
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")  # the dashboard can read during a write
    conn.executescript(SCHEMA)
    return conn


# --- times -------------------------------------------------------------------

def to_text(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("times must include a timezone")
    # Always the same length, so sorting the text also sorts the times.
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _from_row(kind, row: sqlite3.Row):
    """Turn a database row into one of the classes above."""
    values = {name: row[name] for name in kind.__dataclass_fields__}
    for name, value in values.items():
        if name.endswith("_at") and value is not None:
            values[name] = datetime.fromisoformat(value)
    return kind(**values)


# --- results -----------------------------------------------------------------

def _insert(conn, table: str, result) -> None:
    values = {name: getattr(result, name) for name in result.__dataclass_fields__}
    values["checked_at"] = to_text(result.checked_at)
    columns = ", ".join(values)
    slots = ", ".join(f":{name}" for name in values)
    with conn:  # saves on success, undoes on error
        conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({slots})", values)


def save_uptime(conn, result: UptimeResult) -> None:
    _insert(conn, "uptime_checks", result)


def save_vitals(conn, result: VitalsResult) -> None:
    _insert(conn, "vitals_checks", result)


def recent_uptime(conn, site: str, limit: int, known_only: bool = False) -> list[UptimeResult]:
    """The latest checks of a site, newest first. known_only skips "unknown" ones."""
    only = "AND status != 'unknown' " if known_only else ""
    rows = conn.execute(
        f"SELECT * FROM uptime_checks WHERE site = ? {only}"
        "ORDER BY checked_at DESC, id DESC LIMIT ?", (site, limit))
    return [_from_row(UptimeResult, row) for row in rows]


def recent_vitals(conn, site: str, strategy: str, limit: int) -> list[VitalsResult]:
    """The latest checks of a site, newest first. Mobile and desktop never mix."""
    rows = conn.execute(
        "SELECT * FROM vitals_checks WHERE site = ? AND strategy = ? "
        "ORDER BY checked_at DESC, id DESC LIMIT ?", (site, strategy, limit))
    return [_from_row(VitalsResult, row) for row in rows]


# --- problems ----------------------------------------------------------------

def open_problem(conn, site: str, kind: str, details: str, now: datetime) -> bool:
    """Record a problem. Returns False if the same one is already open."""
    with conn:
        cursor = conn.execute(
            "INSERT INTO problems (site, kind, details, opened_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (site, kind) WHERE closed_at IS NULL DO NOTHING",
            (site, kind, details, to_text(now)))
    return cursor.rowcount == 1


def close_problem(conn, site: str, kind: str, now: datetime) -> bool:
    """Mark a problem as over. Returns False if none was open."""
    with conn:
        cursor = conn.execute(
            "UPDATE problems SET closed_at = ? "
            "WHERE site = ? AND kind = ? AND closed_at IS NULL",
            (to_text(now), site, kind))
    return cursor.rowcount == 1


def open_problems(conn) -> list[Problem]:
    """Problems going on now, oldest first."""
    rows = conn.execute(
        "SELECT * FROM problems WHERE closed_at IS NULL ORDER BY opened_at, id")
    return [_from_row(Problem, row) for row in rows]


def problems_to_email(conn) -> list[Problem]:
    """Problems nobody has been told about yet, oldest first.

    This includes ones that ended before the email could be sent.
    """
    rows = conn.execute(
        "SELECT * FROM problems WHERE notified_at IS NULL ORDER BY opened_at, id")
    return [_from_row(Problem, row) for row in rows]


def mark_notified(conn, problem_id: int, now: datetime) -> None:
    with conn:
        conn.execute("UPDATE problems SET notified_at = ? WHERE id = ?",
                     (to_text(now), problem_id))


def main() -> None:
    with closing(connect()) as conn:
        print(f"Database: {DB_PATH}")
        for table in ("uptime_checks", "vitals_checks", "problems"):
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"  {table}: {count} rows")


if __name__ == "__main__":
    main()
