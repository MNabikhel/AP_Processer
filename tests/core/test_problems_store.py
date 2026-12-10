"""The problems log's table (``core/store/problems.py``): one row a kind, repeats grouped on it, cleared and started
over, written on a connection of its own that waits for another writer for a moment at most, and never part of a
backup or brought back by a restore."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path, PureWindowsPath

import pytest

from ap_coder.core.store import SCHEMA_VERSION, Store

OLD = sorted((Path(__file__).parents[1] / "fixtures" / "old_schemas").glob("*.sql"))
# Seconds a call may take to give up on another writer's lock. SQLite is asked to wait BRIEF_WAIT_MS (0.2 s): about
# 0.2 s on Linux and a Mac, longer on Windows (about 0.45 s on CI with the journal one file). A wait of the
# connection's own is over it: sqlite3's default 5 s, a Store's 30 s.
GIVES_UP_WITHIN = 4.7


class Undo(Exception):
    """Raised to roll the caller's transaction back."""


def _rows(store: Store) -> list[dict]:
    with closing(sqlite3.connect(store.path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM problems ORDER BY kind")]


def _older(store: Store, kind: str, seconds: float) -> None:
    """The kind's last failure moved ``seconds`` back on the database's clock (UTC)."""
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("UPDATE problems SET last_utc_at = last_utc_at - ? WHERE kind = ?", (seconds, kind))


def _write_lock_held(store: Store) -> sqlite3.Connection:
    conn = sqlite3.connect(store.path, timeout=0)
    conn.execute("BEGIN IMMEDIATE")
    return conn


@pytest.mark.parametrize("snapshot", [OLD[0], OLD[-1]], ids=[OLD[0].stem, OLD[-1].stem])
def test_a_new_database_and_an_older_one_brought_up_to_date_have_an_empty_problems_table(tmp_path, store, snapshot):
    assert SCHEMA_VERSION == 32  # (the table came later in 32: no version of its own)
    assert _rows(store) == []
    old = tmp_path / "old" / "ap_coder.db"
    old.parent.mkdir()
    with closing(sqlite3.connect(old)) as conn:
        conn.executescript(snapshot.read_text(encoding="utf-8"))
    upgraded = Store(old)
    assert upgraded.get_setting("schema_version") == "32" and _rows(upgraded) == []


def test_a_repeat_is_added_to_its_kinds_row(store, monkeypatch):
    from ap_coder.core.store import problems

    monkeypatch.setattr(problems, "_now", lambda: "2026-12-09T02:14:00")
    store.note_problem("backup", 1, 0)
    monkeypatch.setattr(problems, "_now", lambda: "2026-12-09T03:14:00")
    store.note_problem("backup", 4, 7)
    (row,) = _rows(store)
    assert row["first_at"] == "2026-12-09T02:14:00" and row["last_at"] == "2026-12-09T03:14:00"
    assert (row["times"], row["n"], row["cleared_at"]) == (5, 7, "")
    assert abs(row["last_utc_at"] - time.time()) < 60  # seconds since 1970 on the database's clock (UTC)


def test_a_failure_after_a_clear_starts_the_row_over(store, monkeypatch):
    from ap_coder.core.store import problems

    monkeypatch.setattr(problems, "_now", lambda: "2026-12-09T02:14:00")
    store.note_problem("watch", 3, 2)
    assert store.problem_open("watch") and store.clear_problem("watch")
    assert not store.problem_open("watch") and _rows(store)[0]["cleared_at"] == "2026-12-09T02:14:00"
    monkeypatch.setattr(problems, "_now", lambda: "2026-12-10T08:00:00")
    store.note_problem("watch", 1, 0)
    (row,) = _rows(store)
    assert (row["first_at"], row["last_at"], row["times"], row["n"], row["cleared_at"]) == (
        "2026-12-10T08:00:00", "2026-12-10T08:00:00", 1, 0, "")  # fmt: skip


def test_a_quiet_clear_leaves_open_a_row_that_failed_lately_and_clears_one_quiet_long_enough(store):
    store.note_problem("import_queue", 1, 0)
    assert not store.clear_problem("import_queue", quiet_seconds=120) and store.problem_open("import_queue")
    _older(store, "import_queue", 119)
    assert not store.clear_problem("import_queue", quiet_seconds=120)
    _older(store, "import_queue", 2)
    assert store.clear_problem("import_queue", quiet_seconds=120) and not store.problem_open("import_queue")


def test_the_quiet_rule_compares_the_database_clock_in_utc_not_the_local_time(store, monkeypatch):
    """The autumn clock change: the local time written an hour ahead of the clock now does not keep it open, nor
    does one an hour behind clear it."""
    from ap_coder.core.store import problems

    monkeypatch.setattr(problems, "_now", lambda: "2000-01-01T00:00:00")  # local time long ago
    store.note_problem("import_queue", 1, 0)
    assert not store.clear_problem("import_queue", quiet_seconds=120)  # last failed a moment ago, in UTC


def test_a_clear_with_nothing_open_writes_nothing_and_takes_no_lock(store, monkeypatch):
    """The wait for another writer is made 10 s long here: a call that waited for the lock is then told from one that
    did not by seconds, never by a busy machine's delays."""
    from ap_coder.core.store import problems

    assert store.clear_problem("backup") is False and _rows(store) == []
    store.note_problem("backup", 1, 0)
    assert store.clear_problem("backup")
    before = _rows(store)
    monkeypatch.setattr(problems, "BRIEF_WAIT_MS", 10_000)
    held = _write_lock_held(store)
    try:
        started = time.monotonic()
        assert store.clear_problem("backup") is False and store.clear_problem("jde_sync") is False
        assert time.monotonic() - started < 5  # no wait for the lock (two calls: each that waited would take 10 s)
    finally:
        held.rollback()
        held.close()
    assert _rows(store) == before


def test_open_problems_are_the_rows_not_cleared_oldest_first(store, monkeypatch):
    from ap_coder.core.store import problems

    for kind, day in (("watch", "09T05"), ("backup", "09T02"), ("jde_sync", "08T23")):
        at = f"2026-12-{day}:00:00"
        monkeypatch.setattr(problems, "_now", lambda at=at: at)
        store.note_problem(kind, 2, 1)
    store.clear_problem("watch")
    assert [(p["kind"], p["times"], p["n"]) for p in store.open_problems()] == [("jde_sync", 2, 1), ("backup", 2, 1)]


def test_the_write_waits_for_another_writer_a_moment_at_most(store):
    held = _write_lock_held(store)
    try:
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            store.note_problem("backup", 1, 0)
        assert time.monotonic() - started < GIVES_UP_WITHIN
    finally:
        held.rollback()
        held.close()
    assert _rows(store) == []


def test_a_problem_noted_in_a_transaction_that_has_written_nothing_is_kept_when_it_rolls_back(store):
    with pytest.raises(Undo), store.transaction():
        store.get_setting("anything")  # read: no write lock taken yet
        store.note_problem("backup", 1, 0)
        raise Undo
    assert [r["kind"] for r in _rows(store)] == ["backup"]


def test_a_problem_noted_after_the_callers_transaction_wrote_is_given_up_within_a_moment(store):
    with pytest.raises(Undo), store.transaction():
        store.set_setting("anything", "1")  # the write lock is this transaction's now
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            store.note_problem("backup", 1, 0)
        assert time.monotonic() - started < GIVES_UP_WITHIN
        raise Undo
    assert _rows(store) == [] and store.get_setting("anything") == ""


def test_no_backup_holds_problems_and_a_restore_brings_none_back(store):
    store.note_problem("backup", 3, 0)
    backup = store.backup_now("manual")
    with closing(sqlite3.connect(backup)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM problems").fetchone()[0] == 0
    with closing(sqlite3.connect(backup)) as conn, conn:  # a backup made by a build that kept them
        conn.execute("INSERT INTO problems (kind, first_at, last_at) VALUES ('watch', '2026-01-01', '2026-01-01')")
    store.restore_from(backup)
    assert _rows(store) == []


def test_a_restore_of_a_backup_from_before_the_table_has_it_while_it_is_restored_and_after(tmp_path, store):
    older = tmp_path / "older.db"
    with closing(sqlite3.connect(store.path)) as source, closing(sqlite3.connect(older)) as target:
        source.backup(target)
        target.execute("DROP TABLE problems")
        target.commit()
    Store._own_triggers(older, "older.db")  # the restore's copy, the database for minutes before it is migrated
    with closing(sqlite3.connect(older)) as copy:
        assert copy.execute("SELECT COUNT(*) FROM problems").fetchone()[0] == 0
    with closing(sqlite3.connect(older)) as conn, conn:
        conn.execute("DROP TABLE problems")
    store.restore_from(older)
    assert _rows(store) == []


def test_a_database_on_a_network_path_is_opened_without_an_authority_sqlite_refuses(monkeypatch):
    """A data folder on a Windows network path, or a mapped drive (``resolve`` makes it ``\\\\server\\share``): named
    ``file://fileserver/...``, SQLite refuses it ("invalid uri authority", B-2569) and nothing is ever recorded there.
    The path goes in the URI's path, its authority empty, as ``peek.read_only_uri`` does."""
    from types import SimpleNamespace

    from ap_coder.core.store.problems import ProblemsMixin

    class OnAShare(ProblemsMixin):
        path = SimpleNamespace(resolve=lambda: PureWindowsPath(r"\\fileserver\ap\APCoder\ap_coder.db"))

    opened = []

    def connect(name, **how):
        opened.append((name, how))
        return sqlite3.Connection(":memory:")

    monkeypatch.setattr(sqlite3, "connect", connect)
    OnAShare()._on_its_own().close()
    assert opened == [("file:////fileserver/ap/APCoder/ap_coder.db?mode=rw", {"uri": True, "timeout": 0.2})]
