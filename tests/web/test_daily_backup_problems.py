"""The daily backup in the problems log (``core/problems.py``, kind ``backup``): one that was not made is recorded
(``DailyBackup._run``), and any backup that is made clears it, one made by hand too (the page's Back up now, the
command line's ``backup now``). What the backup does, logs and keeps is as it was with the problems log switched off,
which is what the code did before it was there: the problems log only records."""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from ap_coder.core import problems
from ap_coder.core.store import Store, backups
from ap_coder.web.app import DailyBackup


@pytest.fixture(autouse=True)
def fresh_memory():
    """Each test starts with this process's memory of the problems log empty."""
    problems._MARKS.clear()
    yield
    problems._MARKS.clear()


def _rows(store: Store) -> dict[str, dict]:
    with closing(sqlite3.connect(store.path)) as conn:
        conn.row_factory = sqlite3.Row
        return {r["kind"]: dict(r) for r in conn.execute("SELECT * FROM problems")}


def _open(store: Store) -> set[str]:
    return {kind for kind, row in _rows(store).items() if not row["cleared_at"]}


def _switched_off(monkeypatch) -> None:
    """The problems log switched off: the code as it was before it records anything."""
    monkeypatch.setattr(problems, "went_wrong", lambda *a, **k: None)
    monkeypatch.setattr(problems, "works_again", lambda *a, **k: None)


def _said(caplog) -> list[tuple[str, int, str]]:
    return [(r.name, r.levelno, r.getMessage()) for r in caplog.records if r.levelno >= logging.INFO]


def _no_room(monkeypatch) -> None:
    """A backup refused before it starts (the disk full), as ``_backup_now`` says it: backup_status set, OSError."""
    monkeypatch.setattr(backups, "_room_refusal", lambda database, folder: "not enough free space for a backup")


def _failing_run(tmp_path, name, caplog, fail) -> tuple[DailyBackup, Store, list]:
    store = Store(tmp_path / name / "ap.db")
    fail(store)
    backup = DailyBackup(store)
    last = backup.last
    caplog.clear()
    backup._run()
    assert backup.last == last
    return backup, store, _said(caplog)


def _raises(monkeypatch):
    def fail(store: Store) -> None:
        def broken(**kwargs):
            raise RuntimeError("the backups folder went away")

        monkeypatch.setattr(store, "auto_backup", broken)

    return fail


def test_a_daily_backup_that_raises_is_recorded_and_the_loop_is_as_before(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    with monkeypatch.context() as off:
        _switched_off(off)
        before, old_store, said_before = _failing_run(tmp_path, "before", caplog, _raises(monkeypatch))
    after, store, said_after = _failing_run(tmp_path, "after", caplog, _raises(monkeypatch))
    assert _open(old_store) == set() and _open(store) == {"backup"}
    assert said_after == said_before == [("ap_coder.web.app", logging.WARNING, "the daily backup was not made")]
    assert (after.outcome, after.thread, after.at, after.next_at) == (before.outcome, before.thread, before.at,
                                                                      before.next_at)  # fmt: skip
    assert [i["title"] for i in problems.shown(store)] == ["The daily backup was not made."]


def test_a_daily_backup_with_no_room_is_recorded_and_the_next_one_made_clears_it(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    with monkeypatch.context() as off:
        _switched_off(off)
        _no_room(off)
        _, old_store, said_before = _failing_run(tmp_path, "before", caplog, lambda store: None)
    with monkeypatch.context() as full:
        _no_room(full)
        _, store, said_after = _failing_run(tmp_path, "after", caplog, lambda store: None)
    assert said_after == said_before and store.get_setting("backup_status").startswith("failed")
    assert old_store.get_setting("backup_status").startswith("failed")
    assert _open(store) == {"backup"} and store.list_backups() == []
    DailyBackup(store)._run()  # room again: the day's backup is made
    assert len(store.list_backups()) == 1 and store.get_setting("backup_status") == ""
    assert _open(store) == set() and problems.shown(store) == []


def test_a_backup_made_by_hand_clears_it_on_the_page_and_on_the_command_line(tmp_path, monkeypatch):
    """The backup's own advice is "press Back up now": that clears it, as the command line's backup does, though
    neither is the day's."""
    from ap_coder.ops import backup_cmd

    store = Store(tmp_path / "ap.db")
    for by_hand in ("page", "command line"):
        with monkeypatch.context() as full:
            _no_room(full)
            DailyBackup(store)._run()
        assert _open(store) == {"backup"}, by_hand
        problems._MARKS.clear()  # (made in another process: the server's background one made the daily)
        if by_hand == "page":
            backup = DailyBackup(store)
            backup.now("manual", actor="Jane").join(30)
            assert isinstance(backup.outcome, Path)
        else:
            assert backup_cmd.main(argparse.Namespace(db=str(store.path), source=None, action="now")) == 0
        assert _open(store) == set() and problems.shown(store) == [], by_hand


def test_a_backup_that_is_not_due_changes_nothing_in_the_problems_log(tmp_path, monkeypatch):
    store = Store(tmp_path / "ap.db")
    DailyBackup(store)._run()  # the day's backup
    problems.went_wrong(store, "finance_hub")  # (another kind's entry, left as it is)
    problems._MARKS.clear()
    before = _rows(store)
    with monkeypatch.context() as watched:
        calls = []
        watched.setattr(problems, "went_wrong", lambda *a, **k: calls.append(a))
        watched.setattr(problems, "works_again", lambda *a, **k: calls.append(a))
        DailyBackup(store)._run()
    assert len(store.list_backups()) == 1 and calls == [] and _rows(store) == before


def test_a_daily_backup_made_whose_old_ones_could_not_be_deleted_is_not_recorded(tmp_path, monkeypatch, caplog):
    """The day's backup made, then an old one that could not be deleted (on Windows, open in another program): the
    loop logs it as before, but the problems log does not say "The daily backup was not made" (one was, and Settings
    shows no failure): an entry already open stays cleared by the backup made."""
    caplog.set_level(logging.INFO)

    def held(dailies, keep=None, data=None):
        raise PermissionError(13, "The process cannot access the file")

    store = Store(tmp_path / "ap.db")
    problems.went_wrong(store, "backup")  # (an earlier day's, not made)
    problems._MARKS.clear()
    monkeypatch.setattr(backups.backup_files, "drop_old", held)
    caplog.clear()
    DailyBackup(store)._run()
    assert len(store.list_backups()) == 1 and store.get_setting("backup_status") == ""
    assert _said(caplog) == [("ap_coder.web.app", logging.WARNING, "the daily backup was not made")]
    assert _open(store) == set() and problems.shown(store) == []


def test_a_backups_folder_that_cannot_be_used_is_recorded_and_back_up_now_says_why(tmp_path, monkeypatch):
    """A backup that fails before it starts (its lock can't be made: the backups folder a file, or read-only) leaves
    Settings' "The last backup failed" unsaid: the entry sends a person to Back up now, which makes one or says why it
    can't."""
    store = Store(tmp_path / "ap.db")

    def no_lock(folder):
        raise FileExistsError(17, "File exists")

    monkeypatch.setattr(backups.backup_files, "exclusive", no_lock)
    DailyBackup(store)._run()
    assert _open(store) == {"backup"} and store.get_setting("backup_status") == ""
    [shown] = problems.shown(store)
    assert "press Back up now: it makes one, or says why it can't" in shown["todo"]
    assert "says why;" not in shown["todo"]
    pressed = DailyBackup(store)
    pressed.now("manual", actor="Jane").join(30)
    assert isinstance(pressed.outcome, OSError)


def test_a_daily_backup_named_in_the_future_does_not_hide_one_not_made(tmp_path, monkeypatch, caplog):
    """A whole daily backup named ahead of the clock (made while it was ahead: ``_auto_backup`` keeps it, the newest by
    name, and never lets it stop the daily backups) is not one made by this run: a run that then makes none is still
    recorded, whatever the time in any backup's name."""
    caplog.set_level(logging.INFO)
    store = Store(tmp_path / "ap.db")
    made = store.backup_now()
    ahead = made.with_name("ap_coder-20991231-235959.db")
    backups.backup_files.list_path(made).rename(backups.backup_files.list_path(ahead))
    made.rename(ahead)
    later = (dt.datetime.now() + dt.timedelta(days=365)).timestamp()  # (its file time ahead too)
    os.utime(ahead, (later, later))
    _no_room(monkeypatch)
    caplog.clear()
    DailyBackup(store)._run()
    assert store.list_backups() == [ahead] and store.get_setting("backup_status").startswith("failed")
    assert _said(caplog) == [("ap_coder.web.app", logging.WARNING, "the daily backup was not made")]
    assert _open(store) == {"backup"}
    assert [i["title"] for i in problems.shown(store)] == ["The daily backup was not made."]


def test_a_list_of_backups_that_cannot_be_had_never_stops_the_daily_backup(tmp_path, monkeypatch, caplog):
    """The look at the backups before the run is the problems log's own: whatever it raises, the daily backup is still
    tried, nothing reaches the thread it runs on, and a run that then fails is recorded (not hidden)."""
    caplog.set_level(logging.INFO)
    store = Store(tmp_path / "ap.db")

    def broken() -> list[Path]:
        raise RuntimeError("the backups folder could not be listed")

    tried = []
    monkeypatch.setattr(store, "list_backups", broken)
    monkeypatch.setattr(
        store, "auto_backup", lambda **kwargs: tried.append(kwargs) or (_ for _ in ()).throw(OSError("no"))
    )
    DailyBackup(store)._run()
    assert len(tried) == 1
    assert _said(caplog) == [("ap_coder.web.app", logging.WARNING, "the daily backup was not made")]
    assert _open(store) == {"backup"}


def test_a_daily_backup_made_with_as_many_whole_ones_after_as_before_is_not_recorded(tmp_path, monkeypatch, caplog):
    """Told by name, not by count: 15 whole dailies (yesterday's clean-up left the oldest, held open on Windows), the
    day's made, then of the two oldest to go the newer is deleted and the held one is not. 15 whole ones before and
    after, but one of them is new: the backup was made, so nothing is recorded."""
    caplog.set_level(logging.INFO)
    store = Store(tmp_path / "ap.db")
    made = store.backup_now()
    today = dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    old = []
    for n in range(1, 16):
        day = today - dt.timedelta(days=n)
        copy = made.with_name(f"ap_coder-{day:%Y%m%d-%H%M%S}.db")
        copy.write_bytes(made.read_bytes())
        backups.backup_files.list_path(copy).write_bytes(backups.backup_files.list_path(made).read_bytes())
        os.utime(copy, (day.timestamp(), day.timestamp()))
        old.append(copy)
    backups.backup_files.list_path(made).unlink()
    made.unlink()
    held, unlink = old[-1], Path.unlink

    def in_use(path, missing_ok=False):
        if path == held:
            raise PermissionError(13, "The process cannot access the file")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", in_use)
    caplog.clear()
    DailyBackup(store)._run()
    whole = [b for b in store.list_backups() if backups.backup_files.list_path(b).is_file()]
    assert len(whole) == 15 and held in whole and old[-2] not in whole and set(whole) - set(old)
    assert store.get_setting("backup_status") == ""
    assert _said(caplog) == [("ap_coder.web.app", logging.WARNING, "the daily backup was not made")]
    assert _open(store) == set() and problems.shown(store) == []


def test_a_daily_backup_left_half_made_is_recorded_as_not_made(tmp_path, monkeypatch, caplog):
    """The database copied, its files not kept (the disk full), and the half-made copy not deleted (on Windows, held
    by an antivirus): a daily backup's name with no list of files beside it, which holds the database only, not the
    invoice files, so it is not the day's backup. The run made no whole backup, so it is recorded."""
    caplog.set_level(logging.INFO)
    store = Store(tmp_path / "ap.db")
    unlink = Path.unlink

    def no_room(backup, data, **kwargs):
        raise OSError(28, "No space left on device")

    def in_use(path, missing_ok=False):
        if path.parent == store.backup_dir() and path.suffix == ".db":
            raise PermissionError(13, "The process cannot access the file")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(backups.backup_files, "snapshot", no_room)
    monkeypatch.setattr(Path, "unlink", in_use)
    caplog.clear()
    DailyBackup(store)._run()
    [half] = store.list_backups()
    assert backups.DAILY.fullmatch(half.stem) and not backups.backup_files.list_path(half).exists()
    assert store.get_setting("backup_status").startswith("failed")
    assert _said(caplog) == [("ap_coder.web.app", logging.WARNING, "the daily backup was not made")]
    assert _open(store) == {"backup"}
    assert [i["title"] for i in problems.shown(store)] == ["The daily backup was not made."]
