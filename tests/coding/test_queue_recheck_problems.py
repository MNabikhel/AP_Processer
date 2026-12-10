"""The queue's re-check in the problems log (``core/problems.py``, kind ``queue_recheck``): a look that raises is
recorded (``QueueRecheck._run``), written at most once a minute, shown only after about a minute of them (the twelfth
in a row), and a look that ends without one clears it. What the loop logs and how often it looks are as they were with
the problems log switched off, which is what the code did before it was there: the problems log only records."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing

import pytest

from ap_coder.coding import bulk
from ap_coder.core import problems
from ap_coder.core.config import Settings
from ap_coder.core.store import Store

EVERY = 5.0  # (the loop's own look, every 5 s: the tests move the problems log's clock on by as much)


@pytest.fixture(autouse=True)
def fresh_memory():
    """Each test starts with this process's memory of the problems log empty, and its clock the test's own."""
    problems._MARKS.clear()
    yield
    problems._MARKS.clear()


def _open(store: Store) -> dict[str, int]:
    with closing(sqlite3.connect(store.path)) as conn:
        return dict(conn.execute("SELECT kind, times FROM problems WHERE cleared_at = ''").fetchall())


def _looks(monkeypatch, store: Store, outcomes: list[bool], clock: list[float]) -> list[float]:
    """``QueueRecheck._run`` for as many looks as ``outcomes`` (each look's re-check raising or not), the problems
    log's clock moved on EVERY seconds a look; the loop's own wait is none. Returns the time of each write."""
    work = bulk.QueueRecheck(lambda: Settings(), lambda: store, every=0)
    left = list(outcomes)
    written = []
    real_note = Store.note_problem

    def note(self, *a, **k):
        written.append(clock[0])
        return real_note(self, *a, **k)

    def recheck(store, settings, stopping):
        clock[0] += EVERY
        fails = left.pop(0)
        if not left:
            work.stop()
        if fails:
            raise RuntimeError("a settings change the re-check could not apply")

    monkeypatch.setattr(Store, "note_problem", note)
    monkeypatch.setattr(bulk, "recheck_queue", recheck)
    monkeypatch.setattr(store, "stale_checks", lambda stamp: True)
    monkeypatch.setattr(store, "list_accounts", lambda kind: [{"code": "6000"}])
    work._run()
    return written


def test_a_recheck_that_keeps_raising_is_written_once_a_minute_shown_from_the_twelfth_and_cleared(
    store, monkeypatch
):  # fmt: skip
    clock = [0.0]
    monkeypatch.setattr(problems, "_clock", lambda: clock[0])
    written = _looks(monkeypatch, store, [True] * 11, clock)
    assert written == [5.0] and _open(store) == {"queue_recheck": 1} and problems.shown(store) == []
    written = _looks(monkeypatch, store, [True] * 14, clock)  # (25 in a row, two minutes of them)
    assert written == [65.0, 125.0] and _open(store) == {"queue_recheck": 25}
    assert [i["kind"] for i in problems.shown(store)] == ["queue_recheck"]
    _looks(monkeypatch, store, [False], clock)
    assert _open(store) == {} and problems.shown(store) == []
    _looks(monkeypatch, store, [True], clock)  # (a new one after it cleared: written at once, counted from one)
    assert _open(store) == {"queue_recheck": 1}


def test_what_the_loop_logs_and_how_often_it_looks_are_as_before(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    seen = {}
    for name in ("before", "after"):
        store = Store(tmp_path / name / "ap.db")
        with monkeypatch.context() as patched:
            if name == "before":
                patched.setattr(problems, "went_wrong", lambda *a, **k: None)
                patched.setattr(problems, "works_again", lambda *a, **k: None)
            caplog.clear()
            clock = [0.0]
            patched.setattr(problems, "_clock", lambda clock=clock: clock[0])
            _looks(patched, store, [True, True, False, True], clock)
            seen[name] = ([(r.name, r.levelno, r.getMessage()) for r in caplog.records if r.levelno >= logging.INFO],
                          clock[0])  # fmt: skip
    assert seen["after"] == seen["before"] and seen["before"][1] == 4 * EVERY
    assert [m for _, _, m in seen["before"][0]] == ["the queue's re-check failed"] * 3


def test_a_store_that_cannot_be_had_is_logged_as_before_and_records_nothing(store, monkeypatch, caplog):
    looks = []
    work = bulk.QueueRecheck(lambda: Settings(), lambda: store, every=0)

    def factory():
        looks.append(1)
        if len(looks) == 3:
            work.stop()
        raise sqlite3.OperationalError("unable to open database file")

    work.store_factory = factory
    work._run()
    assert len(looks) == 3 and _open(store) == {}
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == [
        "the queue's re-check failed"
    ] * 3
