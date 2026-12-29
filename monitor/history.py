"""Prepare saved results for the dashboard's charts. Nothing here writes data."""

from datetime import datetime, timedelta

import pandas as pd

from monitor import storage

WORST_FIRST = ("down", "unknown", "up")


def sites(conn) -> list[str]:
    rows = conn.execute("SELECT site FROM uptime_checks UNION SELECT site FROM vitals_checks")
    return sorted(row[0] for row in rows)


def latest_check(conn) -> datetime | None:
    text = conn.execute(
        "SELECT MAX(checked_at) FROM (SELECT checked_at FROM uptime_checks "
        "UNION ALL SELECT checked_at FROM vitals_checks)").fetchone()[0]
    return datetime.fromisoformat(text) if text else None


def _read(conn, table: str, columns: str, where: str, params: tuple) -> pd.DataFrame:
    rows = conn.execute(f"SELECT {columns} FROM {table} WHERE {where} "
                        "ORDER BY checked_at, id", params).fetchall()
    names = [name.strip() for name in columns.split(",")]
    frame = pd.DataFrame([tuple(row) for row in rows], columns=names)
    frame["checked_at"] = local_time(frame["checked_at"])
    return frame


def local_time(column: pd.Series) -> pd.Series:
    """Saved UTC text -> this computer's own time."""
    times = [None if pd.isna(text)
             else datetime.fromisoformat(text).astimezone().replace(tzinfo=None)
             for text in column]
    return pd.Series(times, index=column.index, dtype="datetime64[ns]")


def uptime(conn, site: str, since: datetime) -> pd.DataFrame:
    return _read(conn, "uptime_checks", "checked_at, status, http_status, response_ms, error",
                 "site = ? AND checked_at >= ?", (site, storage.to_text(since)))


def vitals(conn, site: str, strategy: str, since: datetime) -> pd.DataFrame:
    frame = _read(conn, "vitals_checks",
                  "checked_at, lab_lcp_ms, lab_cls, lab_tbt_ms, field_lcp_ms, field_cls, "
                  "field_inp_ms, field_scope, error",
                  "site = ? AND strategy = ? AND checked_at >= ?",
                  (site, strategy, storage.to_text(since)))
    numbers = [c for c in frame if c.startswith(("lab_", "field_")) and c != "field_scope"]
    frame[numbers] = frame[numbers].astype(float)
    return frame


def uptime_percent(checks: pd.DataFrame) -> float | None:
    """The share of checks that were up. "Unknown" checks are left out."""
    known = checks[checks["status"] != "unknown"]
    return None if known.empty else 100 * (known["status"] == "up").mean()


def in_buckets(checks: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """One row per time slot: the typical response time and the worst status.

    Slots with no checks stay in the result, empty, so charts show a gap there.
    """
    if checks.empty:
        return pd.DataFrame(columns=["start", "end", "response_ms", "status"])
    slot = checks["checked_at"].dt.floor(f"{minutes}min")
    working = checks["response_ms"].astype(float).where(checks["status"] == "up")
    grouped = pd.DataFrame({
        "response_ms": working.groupby(slot).median(),
        "status": checks["status"].groupby(slot).agg(
            lambda s: next(w for w in WORST_FIRST if w in set(s))),
    })
    every_slot = pd.date_range(slot.min(), slot.max(), freq=f"{minutes}min", name="start")
    grouped = grouped.reindex(every_slot).reset_index()
    grouped["end"] = grouped["start"] + timedelta(minutes=minutes)
    return grouped


def break_at_gaps(frame: pd.DataFrame, longest: timedelta) -> pd.DataFrame:
    """Add an empty row in long gaps, so a chart does not draw a line across them."""
    before = frame["checked_at"].shift()
    gaps = frame["checked_at"] - before > longest
    if not gaps.any():
        return frame
    middle = before[gaps] + (frame["checked_at"][gaps] - before[gaps]) / 2
    empty = pd.DataFrame({"checked_at": middle}).reindex(columns=frame.columns)
    empty = empty.astype(frame.dtypes.to_dict())
    return pd.concat([frame, empty]).sort_values("checked_at", ignore_index=True)


def problems(conn, site: str) -> pd.DataFrame:
    """Every problem of a site, newest first."""
    rows = conn.execute("SELECT kind, details, opened_at, closed_at, notified_at "
                        "FROM problems WHERE site = ? ORDER BY opened_at DESC, id DESC",
                        (site,)).fetchall()
    frame = pd.DataFrame([tuple(row) for row in rows],
                         columns=["kind", "details", "opened_at", "closed_at", "notified_at"])
    for column in ("opened_at", "closed_at", "notified_at"):
        frame[column] = local_time(frame[column])
    return frame
