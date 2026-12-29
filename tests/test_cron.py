"""These tests replace the crontab command, so your real crontab is never touched."""

from types import SimpleNamespace

import pytest

from monitor import cron


@pytest.fixture
def crontab(monkeypatch, tmp_path):
    state = SimpleNamespace(text="", saved=None, read_error=None)

    def fake_run(command, input=None, **kwargs):
        if command == ["crontab", "-l"]:
            if state.read_error:
                return SimpleNamespace(returncode=1, stdout="", stderr=state.read_error)
            return SimpleNamespace(returncode=0, stdout=state.text, stderr="")
        assert command == ["crontab", "-"]
        state.text = state.saved = input
    monkeypatch.setattr(cron.subprocess, "run", fake_run)
    monkeypatch.setattr(cron, "PROJECT_DIR", tmp_path)
    return state


def answer(monkeypatch, text):
    monkeypatch.setattr("builtins.input", lambda prompt: text)


def test_showing_the_lines_changes_nothing(crontab, capsys):
    assert cron.main([]) == 0
    shown = capsys.readouterr().out
    assert "*/5 * * * *" in shown and "17 */6 * * *" in shown
    assert crontab.saved is None


def test_anything_but_yes_changes_nothing(crontab, monkeypatch):
    answer(monkeypatch, "y")
    assert cron.main(["--install"]) == 1
    assert crontab.saved is None


def test_install_twice_then_remove_keeps_other_jobs(crontab, monkeypatch):
    mine = "MAILTO=me\n0 1 * * * /home/me/backup.sh\n"
    crontab.text = mine
    answer(monkeypatch, "yes")
    cron.main(["--install"])
    once = crontab.text
    cron.main(["--install"])
    assert crontab.text == once
    assert once.startswith(mine) and once.count("monitor.uptime") == 1
    cron.main(["--remove"])
    assert crontab.text == mine


def test_no_crontab_yet_is_fine_but_other_errors_stop(crontab, monkeypatch):
    answer(monkeypatch, "yes")
    crontab.read_error = "permission denied"
    assert cron.main(["--install"]) == 1
    assert crontab.saved is None
    crontab.read_error = "no crontab for me"
    assert cron.main(["--install"]) == 0


def test_a_damaged_block_stops_instead_of_deleting_lines(crontab, monkeypatch):
    crontab.text = f"{cron.BEGIN}\n0 1 * * * /home/me/backup.sh\n"
    answer(monkeypatch, "yes")
    assert cron.main(["--install"]) == 1
    assert crontab.saved is None


def test_unusual_folder_names_are_safe():
    line = cron.our_lines("/home/me/my 100% project", "/usr/bin/python3")[1]
    assert r"cd '/home/me/my 100\% project' &&" in line
