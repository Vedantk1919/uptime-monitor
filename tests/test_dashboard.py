"""Runs the real dashboard page without a browser."""

import pytest
from streamlit.testing.v1 import AppTest

from monitor import sample_data, storage
from monitor.config import PROJECT_DIR


@pytest.fixture(scope="module")
def sample_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("sample") / "sample.db"
    sample_data.create(path)
    return path


@pytest.fixture
def page(sample_db, tmp_path, monkeypatch):
    monkeypatch.setattr(sample_data, "SAMPLE_DB_PATH", sample_db)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "none.db")
    return AppTest.from_file(str(PROJECT_DIR / "dashboard.py"), default_timeout=30)


def headings(page):
    return [h.value for h in page.subheader]


def text(page):
    return " ".join(m.value for m in page.markdown)


def test_site_with_inp(page):
    page.run()
    page.selectbox[1].set_value("Sample shop").run()
    assert not page.exception
    assert "INP: reaction to clicks (real users)" in headings(page)
    assert "INP (real users)" in text(page)
    assert "TBT (lab metric)" in headings(page)
    assert "LCP got worse (lab)" in page.error[0].value
    assert not any("nan" in c.value for c in page.caption)


def test_site_without_inp_shows_tbt_labelled_as_lab(page):
    page.run()
    page.selectbox[1].set_value("Sample blog").run()
    assert not page.exception
    assert "TBT (lab metric), as INP is unavailable" in headings(page)
    assert "TBT (lab metric, INP unavailable)" in text(page)
    assert not any(h.startswith("INP") for h in headings(page))


@pytest.mark.parametrize("period", ["Last 24 hours", "Last 7 days", "Last 30 days"])
def test_every_site_and_period_opens(page, period):
    page.run()
    for site in ("Sample shop", "Sample blog", "Sample office app"):
        page.selectbox[1].set_value(site)
        page.selectbox[2].set_value(period).run()
        assert not page.exception


def test_without_real_results_it_says_what_to_run(page):
    page.run()
    page.selectbox[0].set_value("My sites").run()
    assert not page.exception
    assert "monitor.uptime" in page.info[0].value


def test_sample_data_has_each_story_and_sends_nothing(sample_db):
    conn = storage.connect(sample_db)
    kinds = {(r["site"], r["kind"], r["closed_at"] is None)
             for r in conn.execute("SELECT * FROM problems")}
    assert kinds == {("Sample shop", "lab_lcp_ms", True), ("Sample blog", "uptime", False),
                     ("Sample office app", "uptime", True)}
    assert storage.problems_to_email(conn) == []
    conn.close()
