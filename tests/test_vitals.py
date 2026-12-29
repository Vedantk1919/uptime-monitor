"""These tests use saved answers, so they never call Google."""

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from monitor import storage, vitals
from monitor.config import CONFIG_PATH, RatingLimits, Site, load_config

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = load_config(CONFIG_PATH).vitals
SITE = Site("Example", "https://example.com")


def saved(name):
    return json.loads((FIXTURES / name).read_text())


def answer(body, status=200):
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


@pytest.fixture
def google(monkeypatch):
    """Replace Google with a list of answers. Returns the calls that were made."""
    calls = []
    monkeypatch.setattr(vitals.time, "sleep", lambda seconds: None)

    def use(*answers):
        waiting = list(answers)

        def fake_get(url, **kwargs):
            calls.append({"url": url, **kwargs})
            reply = waiting.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        monkeypatch.setattr(vitals.requests, "get", fake_get)
        return calls
    return use


def check(google, *answers):
    google(*answers)
    return vitals.check_site(SITE, SETTINGS, "secret-key")


def test_lab_and_real_user_values_are_both_read(google):
    result = check(google, answer(saved("psi_with_inp.json")))
    assert (result.lab_lcp_ms, result.lab_cls, result.lab_tbt_ms) == (3120, 0.1235, 311)
    assert (result.field_lcp_ms, result.field_cls, result.field_inp_ms) == (2100, 0.05, 240)
    assert result.field_scope == "page"
    assert result.error is None


def test_inp_is_shown_when_available(google):
    result = check(google, answer(saved("psi_with_inp.json")))
    assert vitals.responsiveness(result) == ("inp_ms", "INP (real users)", 240)


def test_without_inp_tbt_is_shown_and_labelled_as_lab(google):
    result = check(google, answer(saved("psi_without_inp.json")))
    assert result.field_inp_ms is None
    assert result.lab_cls == 0
    metric, label, value = vitals.responsiveness(result)
    assert (metric, value) == ("tbt_ms", 90)
    assert "lab metric" in label
    assert "TBT (lab metric, INP unavailable) 90 ms (Good)" in vitals.describe(result, SETTINGS)


def test_whole_website_data_is_marked_as_origin():
    data = saved("psi_with_inp.json")
    data["loadingExperience"]["origin_fallback"] = True
    assert vitals.parse_field(data)["field_scope"] == "origin"
    del data["loadingExperience"]
    assert vitals.parse_field(data) == {"field_lcp_ms": 9999, "field_inp_ms": 999,
                                        "field_scope": "origin"}


def test_page_data_is_not_completed_with_whole_website_inp():
    data = saved("psi_with_inp.json")
    del data["loadingExperience"]["metrics"]["INTERACTION_TO_NEXT_PAINT"]
    values = vitals.parse_field(data)
    assert values["field_scope"] == "page"
    assert "field_inp_ms" not in values


def test_failed_lab_test_still_keeps_real_user_data(google):
    data = saved("psi_with_inp.json")
    data["lighthouseResult"] = {"audits": {}, "runtimeError": {"code": "NO_FCP",
                                                               "message": "Nothing was drawn"}}
    result = check(google, answer(data))
    assert result.lab_lcp_ms is None
    assert result.field_inp_ms == 240
    assert result.error == "lab test failed: Nothing was drawn"


def test_an_empty_answer_gives_no_values_and_an_error(google):
    result = check(google, answer({}))
    assert result.lab_lcp_ms is None and result.field_scope is None
    assert "lab values are missing" in result.error


def test_a_passing_fault_is_tried_once_more(google):
    calls = google(answer({}, 500), answer(saved("psi_with_inp.json")))
    result = vitals.check_site(SITE, SETTINGS, "secret-key")
    assert result.error is None
    assert len(calls) == 2


@pytest.mark.parametrize("fault, message", [
    (requests.ReadTimeout("slow"), "no answer from Google within 120 seconds"),
    (requests.ConnectionError("no network"), "could not reach Google"),
    (answer(b"<html>", 503), "HTTP 503: no details given"),
    (answer(b"not json"), "could not be read"),
])
def test_two_faults_in_a_row_are_saved_as_an_error(google, fault, message):
    result = check(google, fault, fault)
    assert message in result.error
    assert result.lab_lcp_ms is None


def test_a_bad_key_is_not_retried(google):
    calls = google(answer({"error": {"message": "API key not valid."}}, 400))
    result = vitals.check_site(SITE, SETTINGS, "secret-key")
    assert result.error == "HTTP 400: API key not valid."
    assert len(calls) == 1


def test_the_key_is_sent_in_a_header_and_never_logged(google, caplog):
    calls = google(requests.ConnectionError("x"), requests.ConnectionError("x"))
    with caplog.at_level(logging.DEBUG):
        result = vitals.check_site(SITE, SETTINGS, "secret-key")
    assert calls[0]["headers"]["X-Goog-Api-Key"] == "secret-key"
    assert "secret-key" not in str(calls[0]["params"]) + calls[0]["url"]
    assert "secret-key" not in caplog.text + result.error
    assert calls[0]["params"]["strategy"] == "MOBILE"


@pytest.mark.parametrize("value, rating", [
    (0, "Good"), (2500, "Good"), (2501, "Needs improvement"),
    (4000, "Needs improvement"), (4001, "Poor"),
])
def test_rating_limits(value, rating):
    assert vitals.rate(value, RatingLimits(2500, 4000)) == rating


def test_results_are_saved_and_one_crash_does_not_stop_the_rest(google, monkeypatch, tmp_path):
    google(answer(saved("psi_with_inp.json")))
    real_check = vitals.check_site

    def crash_on_a(site, *args):
        if site.name == "A":
            raise RuntimeError("surprise")
        return real_check(site, *args)

    monkeypatch.setattr(vitals, "check_site", crash_on_a)
    sites = [Site("A", "https://a.example"), Site("B", "https://b.example")]
    config = SimpleNamespace(sites_for=lambda check: sites, vitals=SETTINGS)
    conn = storage.connect(tmp_path / "test.db")
    vitals.run_checks(config, conn, "secret-key")
    assert storage.recent_vitals(conn, "A", "mobile", 5) == []
    assert storage.recent_vitals(conn, "B", "mobile", 5)[0].field_inp_ms == 240
    conn.close()
