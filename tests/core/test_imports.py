"""The import queue in the database (``core/store/imports.py``, schema 26, D-168): taken by one reader at a time, a
stopped reader's file read again once then failed, leases on the database's clock, fair between people, never a file
twice, an older database upgraded after its backup."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from ap_coder.core.store import SCHEMA_VERSION, Store
from ap_coder.core.store.folder import read_file
from ap_coder.core.store.imports import IMPORT_KEEP_DAYS, IMPORT_TRIES, STOPPED_TWICE

ROOT = Path(__file__).resolve().parents[2]


def _files(folder: Path, n: int, tag: str = "") -> list[tuple]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for k in range(n):
        path = folder / f"{tag}f{k}.pdf"
        path.write_bytes(f"%PDF-1.4 {tag}{k}".encode())
        out.append(read_file(path))
    return out


# A child's SQLite error ends with SQLite's own name for it, which "database is locked" alone does not tell: plain
# SQLITE_BUSY, SQLITE_BUSY_RECOVERY, SQLITE_BUSY_SNAPSHOT... (the flake on CI's Windows 3.12)
NAMED = """
import sqlite3, sys


def _named(kind, exc, trace, said=sys.excepthook):
    if isinstance(exc, sqlite3.Error):
        exc.add_note(f"{exc.sqlite_errorname}: {exc}")
    said(kind, exc, trace)


sys.excepthook = _named
"""


def _python(code: str, *args: str) -> subprocess.Popen:
    """A child Python running ``code``; its stderr is kept, so a child that failed says why (``_error``), not empty
    output to parse."""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    return subprocess.Popen(
        [sys.executable, "-c", NAMED + code, *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )


def _error(stderr: str) -> str:
    """A failed child's stderr, its last line (the error) first: the line pytest's summary of the failure shows."""
    return (stderr.strip().splitlines() or [""])[-1] + "\n" + stderr


# Each reader times its calls on the clock all four share (seconds since the test started them, argv[3]) and says,
# at its end whatever the end, which took longest: when one fails with "database is locked", the others' say whether
# one of them held the write lock all that time (a call as long as the wait) or took turns meanwhile (many short ones).
CLAIM_ALL = """
import json, sys, time
from ap_coder.core.store import Store

calls = []  # (what, began at, took)


def timed(what, call, *args):
    began = time.time()
    try:
        return call(*args)
    finally:
        calls.append((what, round(began - float(sys.argv[3]), 2), round(time.time() - began, 2)))


try:
    store, taken = timed("Store()", Store, sys.argv[1]), []
    while True:
        row = timed("claim", store.claim_import, sys.argv[2], 60)
        if row is None:
            break
        taken.append(row["id"])
        timed("finish", store.finish_import, row["id"], sys.argv[2], "done")
finally:
    ended = max((began + took for _, began, took in calls), default=0)
    slowest = sorted(calls, key=lambda call: -call[2])[:3]
    print(f"{sys.argv[2]}: {len(calls)} calls, the last ended at {ended:.2f} s; the slowest (call, began at s, "
          f"took s): {slowest}", file=sys.stderr, flush=True)
print(json.dumps(taken))
"""


def _readers_said(readers: list[subprocess.Popen], ran: list[tuple[str, str]], db: Path) -> str:
    """What the readers said, once one failed: each one's end and its slowest calls, then whether the write lock is
    free now that all have ended (taken still: a lock no process holds, as Windows can leave one for a while) and the
    database's files (its write-ahead log and shared memory, there or not), then the first failed one's whole stderr."""
    lines = []
    for p, (_, err) in zip(readers, ran, strict=True):
        said = [line for line in err.splitlines() if line.startswith("reader-")]
        lines.append(f"exit {p.returncode}: {said[-1] if said else '(no timing)'}; {_error(err).splitlines()[0]}")
    conn = sqlite3.connect(db, timeout=1)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.rollback()
        lines.append("the write lock, now that they have ended: free")
    except sqlite3.OperationalError as exc:
        lines.append(f"the write lock, now that they have ended: still taken ({exc.sqlite_errorname})")
    finally:
        conn.close()
    lines.append(f"its files: {sorted((f.name, f.stat().st_size) for f in db.parent.glob(db.name + '*'))}")
    first = next(err for p, (_, err) in zip(readers, ran, strict=True) if p.returncode != 0)
    return "\n".join(lines) + "\n" + first


def test_two_processes_never_take_the_same_queued_file(tmp_path):
    """Four processes empty the queue at once: every file is taken, each by one of them (BEGIN IMMEDIATE from the
    choice to the mark)."""
    store = Store(tmp_path / "ap.db")
    store.queue_imports(_files(tmp_path / "in", 60), source="upload", person=True)
    began = str(time.time())
    readers = [_python(CLAIM_ALL, str(store.path), f"reader-{n}", began) for n in range(4)]
    ran = [p.communicate(timeout=120) for p in readers]  # (each to its end: none left running when one failed)
    assert all(p.returncode == 0 for p in readers), _readers_said(readers, ran, store.path)
    taken = [json.loads(out) for out, _ in ran]
    ids = [i for t in taken for i in t]
    assert sorted(ids) == sorted(set(ids)) and len(ids) == 60
    assert store.imports_open() == {"waiting": 0, "reading": 0}


HOLD = """
import sys, time
from ap_coder.core.store import Store
row = Store(sys.argv[1]).claim_import(sys.argv[2], float(sys.argv[3]))
print(row["id"], flush=True)
time.sleep(600)  # reading a file that never ends: killed here
"""


def test_a_reader_killed_mid_file_has_it_read_again_once_then_failed_with_a_reason(tmp_path):
    """A capture process killed while it reads a file (no heartbeat any more): once its lease runs out, the file is
    taken again; killed again, the file is failed with the reason, as an invoice Retry reads again, and its batch
    is recorded in the audit trail. Nothing else waits on it meanwhile. The lease is the test's to end: a lease of
    1 s ran out before the test took the other file when a killed child took a second to go (B-3055)."""
    store = Store(tmp_path / "ap.db")
    files = _files(tmp_path / "in", 2)
    store.queue_imports(files, source="folder", person=True)
    for attempt in range(1, IMPORT_TRIES + 1):
        reader = _python(HOLD, str(store.path), f"capture-{attempt}", "600")
        line = reader.stdout.readline()
        assert line, _error(reader.communicate(timeout=30)[1])  # (it ended before it took a file: why)
        file_id = int(line)
        reader.kill()
        reader.wait(30)
        row = store.claim_import("other", 60)  # the other file, while the killed one's lease runs
        assert row is None or row["id"] != file_id
        if row is not None:
            store.finish_import(row["id"], "other", "done")
        with store._conn() as conn:  # its lease, the 600 s it asked for, ran out, on the database's clock
            left = conn.execute("SELECT (lease_until - julianday('now')) * 86400 FROM import_files WHERE id = ?",
                                (file_id,)).fetchone()[0]  # fmt: skip
            conn.execute("UPDATE import_files SET lease_until = julianday('now') - 1 / 1440.0 WHERE id = ?", (file_id,))
        assert 500 < left < 601, left
        if attempt < IMPORT_TRIES:
            again = store.claim_import("next", 60)
            assert again["id"] == file_id and again["tries"] == attempt + 1
            store.release_imports("next")  # (a stop: its try not counted) - the next round's process takes it
            with store._conn() as conn:
                assert conn.execute("SELECT tries FROM import_files WHERE id = ?", (file_id,)).fetchone()[0] == attempt
    assert store.claim_import("last", 60) is None  # failed: not taken a third time
    run = store.import_run()
    assert run["counts"] == {"done": 1, "failed": 1}
    assert run["errors"] == [f"f0.pdf: {STOPPED_TWICE.format(name='f0.pdf')}"]  # the first in line: the one taken
    failed = store.find_by_hash(Path(files[0][0]), include_failed=True)
    assert failed["status"] == "failed" and "Retry reads it again" in store.get_invoice(failed["id"])["error"]
    recorded = [e for e in store.events(actions=["import_run"])]
    assert len(recorded) == 1 and recorded[0]["detail"]["failed"] == 1 and recorded[0]["detail"]["ok"] == 1


def test_leases_are_compared_on_the_databases_clock(tmp_path, monkeypatch):
    """Two processes, two clocks: a lease's end is a time of the database's own clock, compared there. A process
    whose clock is a day ahead (or behind) takes nothing still held, and a lease that ran out is taken whatever its
    clock says."""
    from ap_coder.core.store import imports

    store = Store(tmp_path / "ap.db")
    store.queue_imports(_files(tmp_path / "in", 1), source="upload")
    held = store.claim_import("a", 60)
    for days in (1, -1):
        later = dt.datetime.now() + dt.timedelta(days=days)
        monkeypatch.setattr(imports.time, "time", lambda later=later: later.timestamp())
        monkeypatch.setattr(imports, "_now", lambda later=later: later.isoformat(timespec="seconds"))
        assert store.claim_import("b", 60) is None  # still a's
    with store._conn() as conn:  # a minute on, on the database's clock
        conn.execute("UPDATE import_files SET lease_until = julianday('now') - 1 / 1440.0 WHERE id = ?", (held["id"],))
    assert store.claim_import("b", 60)["id"] == held["id"]


def test_a_person_waiting_goes_first_and_people_take_turns(tmp_path):
    """A scheduled watch's files wait for a person's; between people, the one served least recently goes next: a
    colleague's big batch doesn't hold up three files."""
    store = Store(tmp_path / "ap.db")
    store.queue_imports(_files(tmp_path / "w", 2, "watch"), source="watch")  # nobody waits for these
    store.queue_imports(_files(tmp_path / "a", 5, "ann"), source="upload", uploader="ann", person=True)
    store.queue_imports(_files(tmp_path / "b", 2, "bob"), source="upload", uploader="bob", person=True)
    order = []
    while (row := store.claim_import("r", 60)) is not None:
        order.append(row["name"][:3])
        store.finish_import(row["id"], "r", "done")
    assert order == ["ann", "bob", "ann", "bob", "ann", "ann", "ann", "wat", "wat"]


def test_a_file_is_put_in_line_once_and_never_read_twice(tmp_path):
    """The same content twice in one batch is one file; in two batches (two uploads at once) the second waits while
    the first is read, then is skipped as already in AP Coder; one stored meanwhile by another pick-up is skipped as
    it is taken; ``force`` (``process --force``) reads it all the same."""
    store = Store(tmp_path / "ap.db")
    (one,) = _files(tmp_path / "in", 1)
    copy = tmp_path / "in" / "copy.pdf"
    copy.write_bytes(Path(one[0]).read_bytes())
    first = store.queue_imports([one, read_file(copy)], source="upload", uploader="ann", person=True)
    assert first["queued"] == 1 and first["skipped"] == ["copy.pdf"]
    second = store.queue_imports([one], source="upload", uploader="bob", person=True)
    assert second["queued"] == 1 and second["ahead"] == 1
    taken = store.claim_import("a", 60)
    assert store.claim_import("b", 60) is None  # the same content is being read: it waits
    invoice = store.add_invoice(one[0], {"vendor_name": "A", "invoice_number": "1", "grand_total": 1}, {"issues": []},
                                sha256=one[3])  # fmt: skip
    store.finish_import(taken["id"], "a", "done", invoice_id=invoice)
    assert store.claim_import("b", 60) is None  # stored: skipped, not read
    run = store.import_run()
    assert run["counts"] == {"done": 1, "skipped": 1} and run["skipped"] == ["f0.pdf"]
    forced = store.queue_imports([one], source="process", force=True)
    assert forced["queued"] == 1 and store.claim_import("c", 60)["batch"] == forced["batch"]


def test_an_older_database_gets_the_import_queue_after_its_backup(tmp_path):
    """Schema 26 on a database of schema 25: backed up first (``before-update-from-schema-25``), then the queue's
    tables and indexes made; the update can be undone with the backup."""
    db = tmp_path / "private" / "ap_coder.db"
    Store(db)
    with sqlite3.connect(db) as conn:  # as AP Coder of schema 25 left it
        for table in ("import_files", "import_batches", "import_turns"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("UPDATE settings SET value = '25' WHERE key = 'schema_version'")
    store = Store(db)
    backups = list((db.parent / "backups").glob("*before-update-from-schema-25*.db"))
    assert backups and SCHEMA_VERSION >= 26 and store.get_setting("schema_version") == str(SCHEMA_VERSION)
    with sqlite3.connect(backups[0]) as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'import_files'").fetchone()
    with store._conn() as conn:
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"import_files_status", "import_files_batch", "import_batches_run"} <= indexes
    store.queue_imports(_files(tmp_path / "in", 1), source="upload")
    assert store.imports_open()["waiting"] == 1


def test_the_import_page_counts_files_in_line_as_seen(tmp_path):
    """A file in line isn't listed as new on the import page (the button would put it in line again)."""
    store = Store(tmp_path / "ap.db")
    (one,) = _files(tmp_path / "in", 1)
    listed = [(one[0], one[1], one[2])]
    assert store.unseen_files(listed) == {one[0]}
    stamp = store.files_stamp()
    store.queue_imports([one], source="folder")
    assert store.unseen_files(listed) == set() and store.files_stamp() != stamp


def test_a_whole_folders_listing_is_found_new_at_once_as_file_by_file(tmp_path, monkeypatch):
    """``unseen_files`` of a folder's whole listing (``folder=``) reads what the pick-up read there at once (300,000
    files: 0.6 s, against 0.8 s looked up one by one, D-176), with the same files new: one never read, one changed
    since it was read, one whose content no invoice has; not one an invoice was made from (a failed one too), one in
    line, nor one trusted (its size and time not known), whatever its size now. A folder whose files the pick-up
    read are far more than those listed now (files removed since) is looked up file by file again."""
    from ap_coder.core.store import folder as folder_part

    store = Store(tmp_path / "ap.db")
    files = _files(tmp_path / "in", 8)
    store.note_files(files[:2] + files[3:6] + files[7:] + _files(tmp_path / "in2", 2))  # (in2: a name alike)
    for f in (files[0], files[1], files[4]):
        store.add_invoice(f[0], {"vendor_name": "A", "invoice_number": f[0], "grand_total": 1}, {"issues": []})
    store.add_invoice(files[7][0], None, None, error="could not be read")
    store.queue_imports([files[5]], source="watch")
    with store._conn() as conn:  # an older database's file of an invoice, as an upgrade notes it
        conn.execute("UPDATE seen_files SET size = NULL, mtime_ns = NULL WHERE path = ?", (files[4][0],))
    Path(files[1][0]).write_bytes(b"%PDF-1.4 written over")
    Path(files[4][0]).write_bytes(b"%PDF-1.4 written over too")
    listed = [(place, os.stat(place).st_size, os.stat(place).st_mtime_ns) for place, *_ in files]
    expected = {files[1][0], files[2][0], files[3][0], files[6][0]}
    assert store.unseen_files(listed) == expected  # one by one
    monkeypatch.setattr(folder_part, "_AT_ONCE_FROM", 1)
    folder = str((tmp_path / "in").resolve())
    with store._conn() as conn:
        assert folder_part._known_in(conn, folder, len(listed)) is not None  # (read at once)
    assert store.unseen_files(listed, folder) == expected
    store.note_files(_files(tmp_path / "in", 20, "removed since"))
    with store._conn() as conn:
        assert folder_part._known_in(conn, folder, len(listed)) is None  # (one by one)
    assert store.unseen_files(listed, folder) == expected


def test_finished_files_go_after_ninety_days_but_the_latest_runs(tmp_path):
    """The queue keeps what it read for IMPORT_KEEP_DAYS, 90 days, for View uploads (D-426; a week before; a year of
    imports is 300,000 rows): the latest run stays, whatever its age, for the Process page."""
    assert IMPORT_KEEP_DAYS == 90
    store = Store(tmp_path / "ap.db")
    for tag in ("a", "c"):
        store.queue_imports(_files(tmp_path / tag, 2, tag), source="upload")
        while (row := store.claim_import("r", 60)) is not None:
            store.finish_import(row["id"], "r", "done")
    old = (dt.datetime.now() - dt.timedelta(days=IMPORT_KEEP_DAYS + 1)).isoformat(timespec="seconds")
    kept = (dt.datetime.now() - dt.timedelta(days=IMPORT_KEEP_DAYS - 1)).isoformat(timespec="seconds")
    with store._conn() as conn:
        conn.execute("UPDATE import_batches SET finished_at = ? WHERE id = 1", (old,))
        conn.execute("UPDATE import_batches SET finished_at = ? WHERE id = 2", (kept,))
    store.queue_imports(_files(tmp_path / "b", 1, "b"), source="upload")  # a new run: the one over 90 days goes
    with store._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM import_files").fetchone()[0] == 3
        assert [r[0] for r in conn.execute("SELECT id FROM import_batches ORDER BY id")] == [2, 3]


def test_the_batches_page_lists_newest_first_with_their_files_and_pages_by_batch(tmp_path):
    """View uploads (D-426): the batches newest first, a page at a time before a batch's number, each with its files
    counted and listed; a batch with nothing in it (a pick-up that found no new file) is not listed."""
    store = Store(tmp_path / "ap.db")
    for k in range(60):
        files = _files(tmp_path / f"in{k}", 1, f"scan-{k:03d}-")
        store.queue_imports(files + files if k == 7 else files, source="upload", actor="Robin Tester")
        row = store.claim_import("r", 60)
        store.finish_import(row["id"], "r", "failed" if k == 3 else "done", error="made-up error" if k == 3 else "")
    store.queue_imports([], source="folder", actor="Robin Tester")  # (nothing in it)
    page = store.import_batches_page(None, 50)
    assert [b["id"] for b in page] == list(range(60, 10, -1))
    assert page[0]["counts"] == {"done": 1} and page[0]["actor"] == "Robin Tester"
    assert [f["name"] for f in page[0]["files"]] == ["scan-059-f0.pdf"]
    rest = store.import_batches_page(page[-1]["id"], 50)
    assert [b["id"] for b in rest] == list(range(10, 0, -1))
    failed = next(b for b in rest if b["id"] == 4)
    assert failed["counts"] == {"failed": 1} and failed["files"][0]["error"] == "made-up error"
    assert json.loads(next(b for b in rest if b["id"] == 8)["skipped"]) == ["scan-007-f0.pdf"]
    assert "path" not in failed["files"][0]  # (never the place on the server)


def test_an_idle_reader_takes_no_write_lock(tmp_path):
    """Each capture process looks at the queue every second: with nothing to take, the look waits on no writer and
    takes no write lock (another connection holding one, it answers at once)."""
    store = Store(tmp_path / "ap.db")
    store.queue_imports(_files(tmp_path / "in", 1), source="upload")
    row = store.claim_import("busy", 60)  # being read, its lease running: nothing for another reader
    other = sqlite3.connect(store.path, timeout=0)
    other.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        assert store.claim_import("idle", 60) is None and time.monotonic() - started < 1
    finally:
        other.rollback()
        other.close()
    assert store.finish_import(row["id"], "busy", "done")


def _expire(store: Store) -> None:
    with store._conn() as conn:  # its reader stopped: the lease ran out on the database's clock
        conn.execute("UPDATE import_files SET lease_until = julianday('now') - 1 / 1440.0 WHERE status = 'reading'")


def test_a_file_whose_invoice_was_stored_before_its_reader_stopped_is_done_not_failed(tmp_path):
    """The reader of a file's last try stores its invoice, then stops before it says the file is done (killed, the
    computer restarted): once its lease runs out the file is done with that invoice. It was failed as stopped twice,
    a failed invoice added beside the good one (B-1769). A file whose content another stored meanwhile is skipped."""
    from ap_coder.core.store.imports import IMPORT_CLAIM

    store = Store(tmp_path / "ap.db")
    one, two = _files(tmp_path / "in", 2)
    store.queue_imports([one, two], source="upload", person=True)
    for _ in range(IMPORT_TRIES - 1):  # its earlier tries stopped before anything was stored
        assert all(store.claim_import("before", 60) for _ in range(2))
        _expire(store)
    taken = {row["name"]: row for row in (store.claim_import("last", 60) for _ in range(2))}
    assert {row["tries"] for row in taken.values()} == {IMPORT_TRIES}
    claim = IMPORT_CLAIM.set((taken["f0.pdf"]["id"], "last"))
    try:
        good = store.add_invoice(one[0], {"vendor_name": "Acme", "invoice_number": "1", "grand_total": 10},
                                 {"requires_review": True, "issues": []}, sha256=one[3])  # fmt: skip
    finally:
        IMPORT_CLAIM.reset(claim)
    other = store.add_invoice(two[0], {"vendor_name": "Beta", "invoice_number": "2", "grand_total": 5},
                              {"issues": []}, sha256=two[3])  # (its content, stored by another meanwhile)  # fmt: skip
    _expire(store)  # the reader stopped before it said either was done
    assert store.claim_import("next", 60) is None
    with store._conn() as conn:
        invoices = [tuple(r) for r in conn.execute("SELECT id, status FROM invoices ORDER BY id")]
        files = {r["name"]: (r["status"], r["invoice_id"]) for r in conn.execute("SELECT * FROM import_files")}
    assert invoices == [(good, "review"), (other, "review")]  # no failed invoice beside them
    assert files == {"f0.pdf": ("done", good), "f1.pdf": ("skipped", other)}
    run = store.import_run()
    assert run["counts"] == {"done": 1, "skipped": 1} and run["errors"] == []
    assert run["lines"] == [{"text": "Acme: needs attention", "tone": "warn", "icon": "flag"}]
