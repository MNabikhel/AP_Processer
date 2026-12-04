"""Each test starts from the environment the run started with, whatever the test before it left (tests/conftest.py)."""

import os

LEFT = "AP_TEST_LEFT_BEHIND"


def test_a_variable_set_by_hand_or_by_a_settings_file_is_left_behind():
    """Settings.from_env(path) writes a .env file's variables into os.environ: a test's AP_REVIEWER stayed for the
    tests after it, which then saw a name given (B-1410)."""
    os.environ[LEFT] = "1"


def test_the_next_test_starts_without_it():
    assert LEFT not in os.environ


def test_a_dashboard_ends_while_the_backup_it_made_as_it_started_is_still_being_made(store, monkeypatch):
    """A dashboard a test opens (its start: TestClient's ``with``, ``tests/browser.py`` ``served``) makes its own
    backup as it starts, on a thread that outlives the test (``web/app.py`` ``DailyBackup``). Here it copies its files
    only once the test has seen it still under way after the dashboard ended: released after a second instead, it was
    over before the look on a busy machine, whose start and stop took longer (B-3569)."""
    import threading
    from dataclasses import replace

    from fastapi.testclient import TestClient

    from ap_coder.core.config import Settings
    from ap_coder.core.store import backup_files
    from ap_coder.web.app import create_app

    done, real = threading.Event(), backup_files.snapshot

    def slow(backup, data):
        assert done.wait(20)
        return real(backup, data)

    monkeypatch.setattr(backup_files, "snapshot", slow)
    s = Settings()
    app = create_app(replace(s, llm=replace(s.llm, provider="off")), store, start_reader=False)
    try:
        with TestClient(app, base_url="http://localhost") as opened:
            assert opened.get("/healthz").status_code == 200
        assert app.state.daily_backup.thread.is_alive()  # the test ends with it under way
    finally:
        done.set()  # (``no_backup_left_running`` then waits for it to end)


def test_the_next_test_backs_up_at_once(store):
    """B-3155: the backup left under way held the one lock of the whole process (``backup_files.exclusive``): the
    next test's own backup or restore was refused (Busy), now and then on CI."""
    assert store.backup_now().exists()
