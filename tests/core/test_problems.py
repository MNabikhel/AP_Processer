"""The problems log (``core/problems.py``): what went wrong while AP Coder worked with nobody watching, recorded from a
loop's ``except`` with nothing but a known kind and a whole number, never raising, never waiting more than a moment,
written at most once a minute a kind, cleared when it works again, and shown only while it still applies."""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from ap_coder.core import problems
from ap_coder.core.problems import KINDS, QUIET_SECONDS, WRITE_EVERY, shown, summary, went_wrong, works_again
from ap_coder.core.store import SCHEMA_VERSION, Store

OLD = sorted((Path(__file__).parents[1] / "fixtures" / "old_schemas").glob("*.sql"))
ELEVEN = {"jde_sync", "jde_queue", "jde_background", "watch_files", "watch", "emails_locked", "backup", "finance_hub",
          "queue_recheck", "import_queue", "share_stopped"}  # fmt: skip
# Seconds a call may take to give up on another writer's lock. SQLite is asked to wait BRIEF_WAIT_MS (0.2 s): about
# 0.2 s on Linux and a Mac, longer on Windows: about 0.45 s on CI with the journal one file (where SQLite on Windows
# tries the lock taken on the way to reading up to three times). A wait of the connection's own is over it: sqlite3's
# default 5 s, a Store's 30 s.
GIVES_UP_WITHIN = 4.7


@pytest.fixture(autouse=True)
def fresh_memory():
    """Each test is of the helper alone: it starts with this process's memory of the problems log empty and no
    conditions (``applies_while``: those the app's modules give are restored afterwards)."""
    conditions = dict(problems._APPLIES)
    problems._MARKS.clear()
    problems._APPLIES.clear()
    yield
    problems._MARKS.clear()
    problems._APPLIES.clear()
    problems._APPLIES.update(conditions)


@pytest.fixture
def clock(monkeypatch):
    """The throttle's clock, moved on by hand: ``clock[0] += 61``."""
    now = [1000.0]
    monkeypatch.setattr(problems, "_clock", lambda: now[0])
    return now


def _rows(store: Store) -> dict[str, dict]:
    with closing(sqlite3.connect(store.path)) as conn:
        conn.row_factory = sqlite3.Row
        return {r["kind"]: dict(r) for r in conn.execute("SELECT * FROM problems")}


def _older(store: Store, kind: str, seconds: float) -> None:
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("UPDATE problems SET last_utc_at = last_utc_at - ? WHERE kind = ?", (seconds, kind))


def _counting(monkeypatch, *names: str) -> dict[str, int]:
    """How often each Store method of ``names`` is called."""
    calls = dict.fromkeys(names, 0)
    for name in names:
        real = getattr(Store, name)

        def counted(self, *a, _name=name, _real=real, **k):
            calls[_name] += 1
            return _real(self, *a, **k)

        monkeypatch.setattr(Store, name, counted)
    return calls


# --- What it can be given: a known kind and a whole number, nothing else ---------------------------------------------


def test_neither_function_can_be_given_a_text_and_the_table_has_no_column_for_one(store):
    assert list(inspect.signature(went_wrong).parameters) == ["store", "kind", "n"]
    assert list(inspect.signature(works_again).parameters) == ["store", "kind"]
    with closing(sqlite3.connect(store.path)) as conn:
        columns = {r[1]: r[2] for r in conn.execute("PRAGMA table_info(problems)")}
    assert columns == {"kind": "TEXT", "first_at": "TEXT", "last_at": "TEXT", "last_utc_at": "REAL", "times": "INTEGER",
                       "n": "INTEGER", "cleared_at": "TEXT"}  # fmt: skip


@pytest.mark.parametrize("kind", ["not_a_kind", "Backup", "C:\\Users\\ap\\Acme 4411.pdf", OSError("x: /tmp/a"),
                                  ["backup"], None, 3])  # fmt: skip
def test_an_unknown_kind_writes_nothing_and_raises_nothing(store, kind):
    went_wrong(store, kind)
    works_again(store, kind)
    assert _rows(store) == {}


def test_a_text_that_only_says_it_is_a_kind_is_not_one(store):
    """Only a kind itself is written: a text of another class that compares equal to one is refused, not its text
    written in the kind's place."""

    class Posing(str):
        def __eq__(self, other):
            return True

        def __hash__(self):
            return hash("backup")

    went_wrong(store, Posing("C:\\Users\\ap\\Acme 4411.pdf"), 2)
    works_again(store, Posing("backup"))
    assert _rows(store) == {}


class _Conforming(int):
    """A whole number that hands SQLite a text of its own in its place."""

    def __conform__(self, protocol):
        return "C:\\Users\\ap\\Acme 4411.pdf"


@pytest.mark.parametrize(("n", "kept"), [(7, 7), (0, 0), (-15, -15), (3221225786, 3221225786), (3.0, 3), (2.5, 0),
                                         ("3", 0), ("C:\\a.pdf", 0), (True, 0), (None, 0), (2**80, 0),
                                         (_Conforming(2), 2)])  # fmt: skip
def test_n_is_kept_only_as_a_whole_number(store, n, kept):
    went_wrong(store, "jde_queue", n)
    assert _rows(store)["jde_queue"]["n"] == kept
    with closing(sqlite3.connect(store.path)) as conn:
        assert conn.execute("SELECT typeof(n) FROM problems").fetchone() == ("integer",)


def test_there_are_eleven_kinds_each_a_lowercase_code_with_its_words():
    assert set(KINDS) == ELEVEN
    for kind, words in KINDS.items():
        assert re.fullmatch(r"[a-z][a-z_]*", kind)
        assert words.title.strip() and words.todo.strip() and words.short.strip() and words.after >= 1
    assert [k for k, w in KINDS.items() if w.shared] == ["import_queue"]
    assert (KINDS["watch_files"].after, KINDS["watch"].after, KINDS["emails_locked"].after) == (3, 2, 3)
    assert KINDS["queue_recheck"].after == KINDS["import_queue"].after == 12
    assert KINDS["jde_background"].title == ("AP Coder's background work with JD Edwards stopped before it finished.")
    assert KINDS["share_stopped"].title == ("The shared AP Coder stopped by itself: colleagues could not sign in until "
                                           "it was started again.")  # fmt: skip


def test_the_examples_of_what_stops_a_read_are_ones_that_can():
    """The import queue's reader takes the GL accounts from the database (``Store.reference_data``), never from a
    file: its entry names no GL accounts file to close. A ``watch`` check reads one only when its command names it
    (``--coa``), so its example says so."""
    assert "GL accounts" not in KINDS["import_queue"].todo and "{process} says why." in KINDS["import_queue"].todo
    assert "A file its command names (the GL accounts given with --coa" in KINDS["watch"].todo


def test_the_words_name_no_role_and_no_check_code():
    from tests.meta.test_role_words import NAMED
    from tests.ops.test_help import codes_raised_in

    for words in KINDS.values():
        for text in (words.title, words.todo, words.short):
            assert not NAMED.search(text) and ("tell" not in text or "tell the pilot tester" in text), text
            assert "{" not in text.replace("{n ", "").replace("{exports}", "").replace("{process}", ""), text
    assert codes_raised_in(inspect.getsource(problems)) == set()


# --- Written at most once a minute a kind ----------------------------------------------------------------------------


def test_a_kind_is_written_at_once_then_once_a_minute_with_the_failures_between_counted(store, clock, monkeypatch):
    calls = _counting(monkeypatch, "note_problem")
    for _ in range(20):  # twenty failures in ten seconds
        went_wrong(store, "queue_recheck")
        clock[0] += 0.5
    assert calls["note_problem"] == 1 and _rows(store)["queue_recheck"]["times"] == 1
    clock[0] += WRITE_EVERY
    went_wrong(store, "queue_recheck")
    assert calls["note_problem"] == 2 and _rows(store)["queue_recheck"]["times"] == 21


def test_the_first_failure_after_it_worked_again_is_written_at_once(store, clock):
    went_wrong(store, "backup")
    works_again(store, "backup")
    assert _rows(store)["backup"]["cleared_at"]
    clock[0] += 5
    went_wrong(store, "backup", 2)
    row = _rows(store)["backup"]
    assert (row["cleared_at"], row["times"], row["n"]) == ("", 1, 2)


def test_a_failure_after_it_worked_again_is_written_at_once_though_one_before_was_never_written(store, clock):
    """A look finds nothing open; a failure whose write gives up (another writer holds the database); a success
    within a minute of that look, which reads nothing; then a new failure: written at once, as its first (times 1),
    not held behind the failure before the success nor counted with it."""
    works_again(store, "watch_files")  # a check with every file opened: a look, nothing open
    clock[0] += 5
    other = sqlite3.connect(store.path, isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        went_wrong(store, "watch_files", 1)  # its write gives up: held in memory
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert "watch_files" not in _rows(store)
    clock[0] += 5
    works_again(store, "watch_files")  # the next check opens every file
    clock[0] += 5
    went_wrong(store, "watch_files", 1)
    assert _rows(store)["watch_files"]["times"] == 1


def test_a_kind_written_just_after_a_look_found_nothing_is_cleared_at_its_next_success(store, clock):
    works_again(store, "finance_hub")  # a look: nothing open
    clock[0] += 5
    went_wrong(store, "finance_hub")
    clock[0] += 5
    works_again(store, "finance_hub")  # within a minute of the look, but this process wrote it
    assert _rows(store)["finance_hub"]["cleared_at"]


def test_a_write_that_failed_is_carried_by_the_next_one(store, clock, monkeypatch):
    real = Store.note_problem
    monkeypatch.setattr(Store, "note_problem", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("busy")))
    went_wrong(store, "watch")
    monkeypatch.setattr(Store, "note_problem", real)
    clock[0] += WRITE_EVERY + 1
    went_wrong(store, "watch")
    assert _rows(store)["watch"]["times"] == 2


# --- Cleared when it works again ------------------------------------------------------------------------------------


def test_works_again_clears_another_stores_entry_and_with_none_open_reads_once_a_minute(tmp_path, clock, monkeypatch):
    path = tmp_path / "private" / "ap_coder.db"
    went_wrong(Store(path), "finance_hub")
    problems._MARKS.clear()  # another process: none of this one's memory
    works_again(Store(path), "finance_hub")
    assert _rows(Store(path))["finance_hub"]["cleared_at"]
    calls = _counting(monkeypatch, "problem_open", "clear_problem", "note_problem")
    clock[0] += WRITE_EVERY + 1
    store = Store(path)
    for _ in range(30):
        works_again(store, "finance_hub")
        clock[0] += 1
    assert calls == {"problem_open": 1, "clear_problem": 0, "note_problem": 0}
    clock[0] += WRITE_EVERY
    works_again(store, "finance_hub")
    assert calls["problem_open"] == 2


def test_the_kind_several_processes_write_is_cleared_only_after_a_quiet_time(store, clock):
    assert KINDS["import_queue"].shared and QUIET_SECONDS == 120
    went_wrong(store, "import_queue")
    works_again(store, "import_queue")  # another process may still be failing: it writes once a minute
    assert _rows(store)["import_queue"]["cleared_at"] == ""
    _older(store, "import_queue", QUIET_SECONDS + 1)
    clock[0] += WRITE_EVERY + 1
    works_again(store, "import_queue")
    assert _rows(store)["import_queue"]["cleared_at"]


def test_the_kind_several_processes_write_is_written_once_a_minute_while_it_keeps_failing_and_working(
    store, clock, monkeypatch
):
    """A success that clears nothing (another process may still be failing) leaves the throttle as it was: a loop that
    fails and works by turns writes once a minute, not at every failure, and no failure is lost."""
    calls = _counting(monkeypatch, "note_problem")
    for _ in range(12):  # two minutes of a failure, then a success, every 5 s
        went_wrong(store, "import_queue")
        clock[0] += 5
        works_again(store, "import_queue")
        clock[0] += 5
    assert calls["note_problem"] == 2
    clock[0] += WRITE_EVERY + 1
    went_wrong(store, "import_queue")
    assert _rows(store)["import_queue"]["times"] == 13
    _older(store, "import_queue", QUIET_SECONDS + 1)
    clock[0] += WRITE_EVERY + 1
    works_again(store, "import_queue")  # cleared: the next failure is written at once, the row started over
    went_wrong(store, "import_queue")
    assert _rows(store)["import_queue"]["times"] == 1 and calls["note_problem"] == 4


def test_the_failures_one_process_counted_are_dropped_once_another_cleared_the_kind(store, clock):
    """Two capture processes: one fails import_queue for a minute, the other clears it after the quiet time, the first
    then works again. Its failures counted meanwhile are not carried into the next one, hours later: that one starts
    the row over at 1, not shown until it fails ``after`` times in a row again."""
    one = {}
    problems._MARKS.clear()
    for _ in range(12):
        went_wrong(store, "import_queue")
        clock[0] += 5
    one.update(problems._MARKS)
    problems._MARKS.clear()
    _older(store, "import_queue", QUIET_SECONDS + 1)
    works_again(store, "import_queue")  # the other process
    assert _rows(store)["import_queue"]["cleared_at"]
    problems._MARKS.clear()
    problems._MARKS.update(one)
    for _ in range(100):  # the first process works for about eight minutes
        clock[0] += 5
        works_again(store, "import_queue")
    clock[0] += 3 * 3600
    went_wrong(store, "import_queue")
    assert _rows(store)["import_queue"]["times"] == 1 and shown(store) == []


# --- Never raises, never waits, never logs above DEBUG ----------------------------------------------------------------


def test_nothing_is_recorded_or_cleared_while_a_restore_is_under_way(store, monkeypatch):
    went_wrong(store, "backup")
    monkeypatch.setattr(Store, "restoring", lambda self: True)
    calls = _counting(monkeypatch, "note_problem", "clear_problem", "problem_open")
    went_wrong(store, "watch")
    works_again(store, "backup")
    assert calls == {"note_problem": 0, "clear_problem": 0, "problem_open": 0}


def test_a_database_another_writer_holds_is_given_up_within_a_moment(store):
    went_wrong(store, "watch")
    problems._MARKS.clear()
    held = sqlite3.connect(store.path, timeout=0)
    held.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        went_wrong(store, "backup")
        assert time.monotonic() - started < GIVES_UP_WITHIN
        started = time.monotonic()
        works_again(store, "watch")
        assert time.monotonic() - started < GIVES_UP_WITHIN
    finally:
        held.rollback()
        held.close()
    assert set(_rows(store)) == {"watch"} and _rows(store)["watch"]["cleared_at"] == ""


def test_a_failure_inside_a_callers_write_is_not_recorded_and_holds_nothing_up(store):
    class Undo(Exception):
        pass

    with pytest.raises(Undo), store.transaction():
        store.set_setting("anything", "1")
        started = time.monotonic()
        went_wrong(store, "backup")
        assert time.monotonic() - started < GIVES_UP_WITHIN
        raise Undo
    assert _rows(store) == {}


def test_a_path_is_written_to_only_when_it_is_a_database_file_there(tmp_path):
    missing = tmp_path / "nowhere" / "ap_coder.db"
    went_wrong(missing, "share_stopped", 1)
    works_again(str(missing), "share_stopped")
    assert not missing.parent.exists()
    (tmp_path / "folder.db").mkdir()
    went_wrong(tmp_path / "folder.db", "share_stopped", 1)
    (tmp_path / "text.db").write_text("not a database", encoding="utf-8")
    went_wrong(tmp_path / "text.db", "share_stopped", 1)
    assert (tmp_path / "text.db").read_text(encoding="utf-8") == "not a database"
    store = Store(tmp_path / "private" / "ap_coder.db")
    went_wrong(str(store.path), "share_stopped", 3221225786)
    assert _rows(store)["share_stopped"]["n"] == 3221225786
    works_again(store.path, "share_stopped")
    assert _rows(store)["share_stopped"]["cleared_at"]


def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))


def test_a_path_that_is_no_database_of_this_version_is_left_as_it_is(tmp_path):
    """The path form makes no database in an empty file, brings no older one up to date (nor backs it up for that),
    and writes nothing into a newer one: it opens no Store."""
    empty = tmp_path / "empty" / "ap_coder.db"
    empty.parent.mkdir()
    empty.write_bytes(b"")
    older = tmp_path / "older" / "ap_coder.db"
    older.parent.mkdir()
    with closing(sqlite3.connect(older)) as conn:
        conn.executescript(OLD[0].read_text(encoding="utf-8"))
    newer = Store(tmp_path / "newer" / "ap_coder.db")
    newer.set_setting("schema_version", str(SCHEMA_VERSION + 1))
    before = {path: (path.read_bytes(), _files(path.parent)) for path in (empty, older)}
    for path in (empty, older, newer.path):
        went_wrong(path, "share_stopped", 1)
        works_again(path, "share_stopped")
    assert {path: (path.read_bytes(), _files(path.parent)) for path in (empty, older)} == before
    assert _rows(newer) == {}


def test_a_path_another_writer_holds_is_given_up_within_a_moment(tmp_path, monkeypatch):
    """A database whose write-ahead log can't be used (its journal one file again), held by another writer: the
    path form gives up as the Store form does, never waiting a Store's 30 s for the lock. SQLite's own connect is used
    here: the tests' (``conftest``) sets a PRAGMA that, with the journal one file, would wait for the lock as well."""
    from tests.conftest import _sqlite_connect

    store = Store(tmp_path / "private" / "ap_coder.db")
    monkeypatch.setattr(sqlite3, "connect", _sqlite_connect)
    with closing(sqlite3.connect(store.path)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
    held = sqlite3.connect(store.path, timeout=0)
    held.execute("BEGIN EXCLUSIVE")
    try:
        started = time.monotonic()
        went_wrong(store.path, "share_stopped", 1)
        assert time.monotonic() - started < GIVES_UP_WITHIN
        started = time.monotonic()
        works_again(store.path, "backup")
        assert time.monotonic() - started < GIVES_UP_WITHIN
    finally:
        held.rollback()
        held.close()


def test_a_path_is_not_written_to_while_this_process_restores_a_backup_into_it(tmp_path):
    from ap_coder.core.store._base import _RESTORING, _RESTORING_LOCK

    store = Store(tmp_path / "private" / "ap_coder.db")
    key = str(store.path.resolve())
    with _RESTORING_LOCK:
        _RESTORING.add(key)  # (as Store.restore_backup marks it)
    try:
        went_wrong(store.path, "share_stopped", 1)
    finally:
        with _RESTORING_LOCK:
            _RESTORING.discard(key)
    assert _rows(store) == {}


def test_a_path_is_not_written_to_while_another_process_restores_a_backup_into_it(tmp_path, clock):
    store = Store(tmp_path / "private" / "ap_coder.db")
    marker = store.path.with_name(store.path.name + ".restoring")
    marker.write_text(json.dumps({"pid": os.getppid(), "started": "", "backup": "x.db"}), encoding="utf-8")
    went_wrong(store.path, "share_stopped", 1)
    assert _rows(store) == {}
    marker.unlink()
    clock[0] += WRITE_EVERY + 1
    went_wrong(store.path, "share_stopped", 1)
    assert set(_rows(store)) == {"share_stopped"}


def test_whatever_fails_inside_nothing_is_logged_above_debug_and_no_text_of_it(store, monkeypatch, caplog):
    secret = "C:\\Users\\ap\\Acme Supplies 4411.pdf"

    def failing(*a, **k):
        raise RuntimeError(secret)

    for name in ("note_problem", "clear_problem", "problem_open", "open_problems", "restoring"):
        monkeypatch.setattr(Store, name, failing)
    caplog.set_level(logging.DEBUG)
    went_wrong(store, "backup")
    works_again(store, "backup")
    assert shown(store) == [] and summary(store) == {"count": 0, "since": "", "kinds": []}
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert not [r for r in caplog.records if secret in r.getMessage() or r.exc_info]


# --- What is shown --------------------------------------------------------------------------------------------------


def test_an_entry_is_shown_once_it_failed_its_kinds_times_in_a_row_with_its_number_in_words(store, clock):
    for _ in range(2):
        went_wrong(store, "watch_files", 1)
        clock[0] += WRITE_EVERY + 1
    assert shown(store) == []  # two checks: a file still syncing, say
    went_wrong(store, "watch_files", 1)
    (item,) = shown(store)
    assert item["title"] == "1 file in the folder AP Coder watches could not be opened, check after check."
    assert set(item) == {"kind", "title", "todo", "short", "n", "times", "first_at", "last_at"}
    clock[0] += WRITE_EVERY + 1
    went_wrong(store, "watch_files", 3)
    assert shown(store)[0]["title"].startswith("3 files in the folder") and shown(store)[0]["times"] == 4


def test_the_page_names_are_the_set_ups_own_when_given(store):
    store.note_problem("jde_queue", times=KINDS["jde_queue"].after, n=2)
    (item,) = shown(store)
    assert item["title"].startswith("2 vouchers waiting for JD Edwards")
    assert "On Exports, open the batch" in item["todo"]
    assert "On Vouchers out, open" in shown(store, pages={"exports": "Vouchers out"})[0]["todo"]


def test_the_vouchers_entry_is_true_of_every_voucher_the_queue_skips_and_shown_from_the_second_run(store, clock):
    """The queue skips a voucher whose supplier is on hold in JD Edwards, whose G/L period closed, whose batch could
    not be made, or that changed meanwhile (``jde_post.retry_queue``): the words hold for each. A skip gone at the
    next run (a period closed, a change) is never shown."""
    went_wrong(store, "jde_queue", 1)
    assert shown(store) == []
    clock[0] += WRITE_EVERY + 1
    went_wrong(store, "jde_queue", 2)
    (item,) = shown(store)
    assert item["title"] == "2 vouchers waiting for JD Edwards could not be sent."
    for why in ("supplier on hold in JD Edwards", "G/L period closed", "batch that could not be made",
                "changed meanwhile", "Dry run through the API"):  # fmt: skip
        assert why in item["todo"], why


def test_nothing_is_shown_when_the_table_cannot_be_read(store):
    went_wrong(store, "backup")
    with closing(sqlite3.connect(store.path)) as conn:
        conn.execute("DROP TABLE problems")
    assert shown(store) == [] and summary(store)["count"] == 0


def test_an_entry_that_cannot_be_put_into_words_is_left_out_and_nothing_raises(store):
    for kind in ("backup", "jde_sync", "finance_hub"):
        went_wrong(store, kind)
    with closing(sqlite3.connect(store.path)) as conn, conn:  # (by hand, or by another build)
        conn.execute("UPDATE problems SET n = 'x' WHERE kind = 'backup'")
        conn.execute("UPDATE problems SET times = 'many' WHERE kind = 'jde_sync'")
    assert [i["kind"] for i in shown(store)] == ["finance_hub"]
    assert summary(store)["kinds"] == ["finance_hub"]


def test_the_summary_counts_what_is_shown_and_says_since_when(store, monkeypatch):
    from ap_coder.core.store import problems as part

    for kind, at in (("finance_hub", "2026-12-09T02:14:00"), ("backup", "2026-12-09T05:00:00")):
        monkeypatch.setattr(part, "_now", lambda at=at: at)
        went_wrong(store, kind)
    went_wrong(store, "watch")  # not shown yet: once is a busy moment
    assert summary(store) == {"count": 2, "since": "2026-12-09T02:14:00", "kinds": ["backup", "finance_hub"]}
    assert [i["short"] for i in shown(store)] == ["the finance hub feed", "the daily backup"]


# --- Shown only while it still applies (one rule each) ---------------------------------------------------------------


@pytest.mark.parametrize("kind", ["jde_sync", "jde_queue", "jde_background", "finance_hub"])
def test_a_kind_whose_work_was_switched_off_is_not_shown(store, kind):
    """The JD Edwards steps and the finance hub's schedule: each module that owns the setting gives its kind the
    condition (``applies_while``), so core reads no layer above it."""
    problems.applies_while(kind, lambda s: s.get_setting("still on") == "yes")
    store.note_problem(kind, times=KINDS[kind].after)
    assert shown(store) == []
    store.set_setting("still on", "yes")
    assert [i["kind"] for i in shown(store)] == [kind] and summary(store)["count"] == 1


def test_a_condition_that_fails_shows_the_entry_and_one_for_no_kind_is_refused(store):
    problems.applies_while("backup", lambda s: 1 / 0)
    went_wrong(store, "backup")
    assert [i["kind"] for i in shown(store)] == ["backup"]
    with pytest.raises(ValueError):
        problems.applies_while("not_a_kind", lambda s: True)


@pytest.mark.parametrize(("kind", "days"), [("share_stopped", 7), ("watch_files", 2), ("watch", 2),
                                            ("emails_locked", 2)])  # fmt: skip
def test_a_kind_nothing_runs_any_more_is_not_shown_once_its_last_failure_is_old(store, kind, days, clock):
    for _ in range(KINDS[kind].after):
        went_wrong(store, kind, 1)
        clock[0] += WRITE_EVERY + 1
    _older(store, kind, days * 86400 - 3600)
    assert [i["kind"] for i in shown(store)] == [kind]
    _older(store, kind, 2 * 3600)
    assert shown(store) == []
