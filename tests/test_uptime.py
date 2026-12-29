"""These tests use small real servers on this computer, never the internet."""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NameResolutionError

import demo_site
from monitor import storage, uptime
from monitor.config import Site


class FakeSite(BaseHTTPRequestHandler):
    """/200 answers 200, /500 answers 500, /moved redirects, /slow is slow."""

    def do_GET(self):
        if self.path == "/slow":
            time.sleep(1)
        code = {"/moved": 302, "/loop": 302, "/slow": 200}.get(self.path)
        self.send_response(code or int(self.path[1:]))
        if code == 302:
            self.send_header("Location", "/200" if self.path == "/moved" else "/loop")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def start(server):
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def stop(server):
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def fake():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSite)
    yield start(server)
    stop(server)


@pytest.fixture
def conn(tmp_path):
    connection = storage.connect(tmp_path / "test.db")
    yield connection
    connection.close()


def fail_with(monkeypatch, error):
    def broken(*args, **kwargs):
        raise error
    monkeypatch.setattr(uptime.requests, "get", broken)


PUBLIC = Site("Public", "https://example.com")


@pytest.mark.parametrize("path", ["/200", "/204", "/moved"])
def test_a_good_answer_is_up(fake, path):
    result = uptime.check_site(Site("A", fake + path), timeout=5)
    assert result.status == "up"
    assert result.error is None
    assert result.response_ms > 0


@pytest.mark.parametrize("code", [404, 500, 503])
def test_an_error_page_is_down(fake, code):
    result = uptime.check_site(Site("A", f"{fake}/{code}"), timeout=5)
    assert (result.status, result.http_status, result.error) == ("down", code, f"HTTP {code}")


def test_a_slow_site_is_down(fake):
    result = uptime.check_site(Site("A", fake + "/slow"), timeout=0.2)
    assert (result.status, result.error) == ("down", "no answer within 0.2 seconds")
    assert result.response_ms is None


def test_endless_redirects_are_down(fake):
    result = uptime.check_site(Site("A", fake + "/loop"), timeout=5)
    assert (result.status, result.error) == ("down", "too many redirects")


@pytest.mark.parametrize("error, message", [
    (requests.exceptions.SSLError("bad"), "security certificate problem"),
    (requests.ConnectTimeout("slow"), "no answer within 5 seconds"),
    (requests.ConnectionError(MaxRetryError(None, "/", NameResolutionError(
        "example.com", None, OSError("unknown")))), "could not find the server (DNS)"),
    (requests.ConnectionError("reset"), "could not connect"),
    (requests.ConnectionError(), "could not connect"),
])
def test_errors_are_explained_simply(monkeypatch, error, message):
    fail_with(monkeypatch, error)
    result = uptime.check_site(PUBLIC, timeout=5, online=lambda: True)
    assert (result.status, result.error) == ("down", message)


def test_our_own_internet_being_down_is_unknown_not_down(monkeypatch):
    fail_with(monkeypatch, requests.ConnectionError("no network"))
    assert uptime.check_site(PUBLIC, 5, online=lambda: False).status == "unknown"


def test_a_local_site_is_down_even_without_internet(monkeypatch):
    fail_with(monkeypatch, requests.ConnectionError("refused"))
    local = Site("Local", "http://localhost:8050")
    assert uptime.check_site(local, 5, online=lambda: False).status == "down"


def test_an_error_page_is_down_without_asking_about_the_internet(fake):
    def not_expected():
        raise AssertionError("an answer arrived, so the internet works")
    assert uptime.check_site(Site("A", fake + "/500"), 5, online=not_expected).status == "down"


def test_internet_works_needs_only_one_server(monkeypatch):
    tried = []

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): return False

    def second_one_works(address, timeout):
        tried.append(address)
        if len(tried) == 1:
            raise OSError
        return Connection()

    monkeypatch.setattr(uptime.socket, "create_connection", second_one_works)
    assert uptime.internet_works()

    def none_work(address, timeout):
        raise OSError
    monkeypatch.setattr(uptime.socket, "create_connection", none_work)
    assert not uptime.internet_works()


def fake_config(*sites):
    return SimpleNamespace(sites_for=lambda check: list(sites),
                           uptime=SimpleNamespace(timeout_seconds=5))


def test_results_are_saved_and_one_crash_does_not_stop_the_rest(fake, conn, monkeypatch):
    real_check = uptime.check_site

    def crash_on_a(site, *args):
        if site.name == "A":
            raise RuntimeError("surprise")
        return real_check(site, *args)

    monkeypatch.setattr(uptime, "check_site", crash_on_a)
    uptime.run_checks(fake_config(Site("A", fake + "/200"), Site("B", fake + "/500")), conn)
    assert storage.recent_uptime(conn, "A", 5) == []
    assert storage.recent_uptime(conn, "B", 5)[0].status == "down"


def test_demo_site_is_up_until_stopped_and_can_start_again(conn):
    server = demo_site.make_server(port=0)
    url = start(server)
    config = fake_config(Site("Demo", url))
    assert uptime.run_checks(config, conn)[0].status == "up"
    stop(server)
    assert uptime.run_checks(config, conn)[0].status == "down"
    server = demo_site.make_server(int(url.rsplit(":", 1)[1]))
    start(server)
    assert uptime.run_checks(config, conn)[0].status == "up"
    stop(server)
