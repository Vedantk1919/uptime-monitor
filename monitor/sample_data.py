"""Create data/sample.db: two weeks of made-up results for trying the dashboard.

It never touches your real results in data/monitor.db, and sends no email.

Run `python -m monitor.sample_data`. Running it again starts afresh.
"""

import random
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from monitor import alerts, storage
from monitor.config import PROJECT_DIR, Config, Site, load_config
from monitor.storage import UptimeResult, VitalsResult

SAMPLE_DB_PATH = PROJECT_DIR / "data" / "sample.db"
DAYS = 14

SHOP = Site("Sample shop", "https://shop.example")            # has INP, LCP gets worse
BLOG = Site("Sample blog", "https://blog.example")            # no INP, had an outage
OFFICE = Site("Sample office app", "https://office.example",  # uptime only, down now
              ("uptime",))
SITES = (SHOP, BLOG, OFFICE)


def _between(ago: timedelta, start_hours: float, end_hours: float) -> bool:
    return timedelta(hours=end_hours) < ago <= timedelta(hours=start_hours)


def _uptime(rng, site: Site, when: datetime, ago: timedelta) -> UptimeResult:
    def result(status, *rest):
        return UptimeResult(site.name, site.url, when, status, *rest)

    if _between(ago, 120, 119.5):  # our own internet was down for 30 minutes
        return result("unknown", None, None, "our own internet connection is down")
    if site is BLOG and _between(ago, 60, 57):  # a 3-hour outage
        return result("down", 503, round(rng.uniform(40, 90), 1), "HTTP 503")
    if site is OFFICE and ago < timedelta(minutes=40):  # still going on
        return result("down", None, None, "could not connect")
    if rng.random() < 0.0005:  # a single failure, which must not send an alert
        return result("down", None, None, "no answer within 10 seconds")

    usual = {SHOP: 240, BLOG: 130, OFFICE: 70}[site]
    busy = 1.3 if 9 <= when.astimezone().hour < 18 else 1.0  # slower in office hours
    return result("up", 200, round(usual * busy * rng.lognormvariate(0, 0.18), 1))


def _vitals(rng, site: Site, when: datetime, ago: timedelta, strategy: str) -> VitalsResult:
    if site is BLOG and _between(ago, 200, 194):  # one check that Google could not do
        return VitalsResult(site.name, site.url, when, strategy,
                            error="no answer from Google within 120 seconds")
    age = ago / timedelta(days=DAYS)  # 1 at the start, 0 now
    noise = rng.gauss(1, 0.04)
    if site is BLOG:  # too few visitors for real-user data
        return VitalsResult(site.name, site.url, when, strategy,
                            lab_lcp_ms=round(1700 * noise), lab_cls=round(0.03 * noise, 4),
                            lab_tbt_ms=round(150 * noise))
    slow = ago < timedelta(hours=20)  # a recent change made the page slower
    return VitalsResult(
        site.name, site.url, when, strategy,
        lab_lcp_ms=round((3300 if slow else 2300) * noise),
        lab_cls=round(0.05 * noise, 4),
        lab_tbt_ms=round(170 * noise),
        # Real-user values cover 28 days, so they have barely moved yet.
        field_lcp_ms=round(1900 + 60 * (1 - age)),
        field_cls=0.04,
        field_inp_ms=round(165 + 12 * (1 - age)),
        field_scope="origin",
    )


def create(path: Path = SAMPLE_DB_PATH, now: datetime | None = None,
           config: Config | None = None) -> None:
    now = now or datetime.now(timezone.utc).replace(second=0, microsecond=0)
    config = config or load_config()
    rng = random.Random(7)  # the same numbers every time
    path = Path(path)
    for leftover in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        leftover.unlink(missing_ok=True)

    with closing(storage.connect(path)) as conn:
        # Much faster, and safe here because this file can always be made again.
        conn.execute("PRAGMA synchronous = OFF")
        for step in range(DAYS * 24 * 12, -1, -1):  # every 5 minutes, oldest first
            ago = timedelta(minutes=5 * step)
            when = now - ago
            if _between(ago, 150, 143):  # the computer was off, so nothing was saved
                continue
            for site in SITES:
                storage.save_uptime(conn, _uptime(rng, site, when, ago))
                alerts.check_uptime(conn, site, config)
                if step % 72 == 0 and "vitals" in site.checks:  # every 6 hours
                    storage.save_vitals(
                        conn, _vitals(rng, site, when, ago, config.vitals.strategy))
                    alerts.check_vitals(conn, site, config)
            for problem in storage.problems_to_email(conn):
                storage.mark_notified(conn, problem.id, when)  # pretend it was emailed


if __name__ == "__main__":
    create()
    print(f"Sample data is ready: {SAMPLE_DB_PATH}")
