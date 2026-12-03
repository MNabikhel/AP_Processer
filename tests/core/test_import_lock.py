"""One load of JD Edwards' files at a time (``core/import_lock``, D-399): the command line, a card and Load all on
the JD Edwards files page, each refused plainly while another holds the lock, waiting only when told to; the lock
released however its holder ends; reading and approving never wait for it."""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import ap_coder
from ap_coder.bench import jde_company
from ap_coder.bench import jde_exports as made
from ap_coder.coding import po as po_mod
from ap_coder.core import import_lock
from ap_coder.core.store import Store
from ap_coder.ops import cli, jde_dates, journal_cmd
from tests.webclient import PAGE, client_for

ROOT = Path(ap_coder.__file__).resolve().parent.parent
# A child process running the command line whose load, once it holds the lock, waits for a file before it goes on:
# argv: the file it writes once it holds the lock, the file it waits for, then the command's own arguments.
HOLDER = """
import sys, time, pathlib
from ap_coder.coding import po as po_mod
from ap_coder.core import import_lock
from ap_coder.ops import cli, jde_dates, journal_cmd
held, go = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
note = import_lock._note
def noted(handle, who, *doing):
    said = note(handle, who, *doing)
    held.write_text("held")
    while not go.exists():
        time.sleep(0.05)
    return said
import_lock._note = noted
sys.exit(cli.main(sys.argv[3:]))
"""
# Settings that count or time the loads themselves (a load's stamp, its number), not what was loaded.
COUNTERS = ("('changes/", "('masters_version'", "('rule_use_since'", "('register_search_step'")
SKIPPED_TABLES = {"events", "ephemeral", "leases", "sqlite_sequence", "learned_whole"}  # (times and stamps)


@pytest.fixture(scope="module")
def truth():
    return jde_company.build(1, "small", 2024)


@pytest.fixture
def pull(tmp_path, truth):
    folder = tmp_path / "pull"
    made.pull_csvs(folder, truth, part_rows=60)
    return folder


def _env() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(ROOT), "AP_ALLOW_INTERNET": "0"}


class _Child:
    """A command started in a process of its own, what it prints and its errors written to files in the test's folder,
    never to a pipe: a pipe nobody reads while the child runs holds 4,096 bytes on Windows (65,536 on Linux), and a
    child that prints more waits on it for ever (B-3496)."""

    def __init__(self, tmp_path: Path, argv: list[str], name: str) -> None:
        self.out, self.err = tmp_path / f"{name}.out", tmp_path / f"{name}.err"
        with open(self.out, "wb") as out, open(self.err, "wb") as err:
            self.proc = subprocess.Popen(argv, cwd=str(tmp_path), env=_env(), stdout=out, stderr=err)

    def printed(self) -> str:
        return self.out.read_text(encoding="utf-8", errors="replace")

    def said(self) -> str:
        return self.printed() + self.err.read_text(encoding="utf-8", errors="replace")

    def ended(self, timeout: float) -> int:
        """Its exit code once it ends; when it has not ended within ``timeout`` seconds, killed (it may hold the lock,
        and on Windows the test's folder) and the test failed with what it printed."""
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.stop()
            pytest.fail(f"{self.proc.args} had not ended after {timeout} seconds; it printed:\n{self.said()}")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=60)


def _holding(tmp_path: Path, *argv: str) -> tuple[_Child, Path]:
    """The command ``argv`` started in a process of its own, returned once its load holds the lock (with the file
    that lets it go on)."""
    script, held, go = tmp_path / "holder.py", tmp_path / "held.flag", tmp_path / "go.flag"
    script.write_text(HOLDER, encoding="utf-8")
    child = _Child(tmp_path, [sys.executable, str(script), str(held), str(go), *argv], "holder")
    deadline = time.monotonic() + 120
    while not held.exists():
        if child.proc.poll() is not None or time.monotonic() >= deadline:
            child.stop()
            pytest.fail(f"the holder never took the lock; it printed:\n{child.said()}")
        time.sleep(0.05)
    return child, go


def _cli(*argv: str, db: Path) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--db", str(db), *argv])
    return code, out.getvalue() + err.getvalue()


def _dump(db: Path) -> dict[str, list[tuple]]:
    """Every table's rows, sorted, without the columns that say when (each load's own moment)."""
    conn = sqlite3.connect(db)
    try:
        out = {}
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
            if table in SKIPPED_TABLES:
                continue
            columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            kept = [c for c in columns if not re.search(r"(^|_)(at|on|when|time|seen|updated|loaded|imported)$", c)
                    and c not in {"id", "file_id", "loaded_by"}]  # fmt: skip
            if kept:  # (a change's stamp, "changes/...": a new one each write)
                rows = map(repr, conn.execute(f"SELECT {', '.join(kept)} FROM {table}"))
                out[table] = sorted(
                    re.sub(r"\b[0-9a-f]{20,}\b", "<mark>", row) for row in rows if not row.startswith(COUNTERS)
                )  # (and a write's mark: random)
        return out
    finally:
        conn.close()


def _terms_csv(pull: Path) -> tuple[str, bytes]:
    path = next(p for p in sorted(pull.iterdir()) if p.name.upper().startswith("F0014"))
    return path.name, path.read_bytes()


def _card_load(client, name: str, data: bytes):
    answer = client.post("/jde-files/terms/upload-table", files={"file": (name, data)}, headers=PAGE)
    assert answer.status_code == 200, answer.text
    token = re.search(r"terms=([^&#]+)", answer.json()["redirect"]).group(1)
    return client.post("/jde-files/terms/load-table", data={"token": token}, headers=PAGE)


def test_a_command_started_while_another_loads_is_refused_saying_who_and_since_and_changes_nothing(tmp_path, pull):
    db = tmp_path / "Données AP" / "ap coder.db"  # (a path with a space and an accent)
    Store(db)
    before = _dump(db)
    proc, go = _holding(tmp_path, "--db", str(db), "jde", "import", str(pull))
    try:
        code, said = _cli("jde", "import", str(pull), "--json", db=db)
        assert code == import_lock.EXIT
        shown = json.loads(said)
        assert shown["ok"] is False and shown["tables"] == {}
        assert re.fullmatch(r"The console \(jde import\) has been loading JD Edwards' files since \d\d:\d\d\. Try "
                            r"again when it has finished\.", shown["busy"]), shown  # fmt: skip
        code, said = _cli("jde", "import", str(pull), db=db)
        assert code == import_lock.EXIT and "has been loading JD Edwards' files since" in said
        assert "Traceback" not in said
        code, said = _cli("chart", "import", "--chart", str(next(pull.glob("F0901*"))), db=db)
        assert code == import_lock.EXIT and "Try again when it has finished." in said
        # (a dry run takes no lock: it counts as it always did)
        code, said = _cli("jde", "import", str(pull), "--dry-run", db=db)
        assert code == 0 and "would be loaded" in said
        assert _dump(db) == before  # (the holder has not written yet; nothing of the refused ones either)
    finally:
        go.write_text("go", encoding="utf-8")
        assert proc.ended(300) == 0, proc.said()
    # the refused one loaded afterwards: the store as one load after the other
    assert _cli("jde", "import", str(pull), db=db)[0] == 0
    twice = tmp_path / "twice.db"
    assert _cli("jde", "import", str(pull), db=twice)[0] == 0
    assert _cli("jde", "import", str(pull), db=twice)[0] == 0
    assert _dump(db) == _dump(twice)


def test_a_card_on_the_page_while_the_command_loads_is_told_plainly_and_loads_nothing(tmp_path, pull):
    db = tmp_path / "private" / "ap_coder.db"
    store = Store(db)
    client = client_for(store)
    name, data = _terms_csv(pull)
    proc, go = _holding(tmp_path, "--db", str(db), "jde", "import", str(pull), "--only", "suppliers")
    try:
        answer = _card_load(client, name, data)
        assert answer.status_code == 409, answer.text
        assert answer.json() == {"ok": False, "error": answer.json()["error"]}
        assert re.fullmatch(r"The console \(jde import\) has been loading JD Edwards' files since \d\d:\d\d\. Try "
                            r"again when it has finished\.", answer.json()["error"])  # fmt: skip
        assert store.jde_terms_table() == {}
    finally:
        go.write_text("go", encoding="utf-8")
        assert proc.ended(300) == 0, proc.said()
    assert _card_load(client, name, data).status_code == 200  # (the same file again, once the command is done)
    assert store.jde_terms_table()


def test_a_card_while_load_all_runs_in_the_same_web_worker_is_refused_and_the_holder_carries_on(tmp_path, pull):
    db = tmp_path / "private" / "ap_coder.db"
    store = Store(db)
    client = client_for(store)
    name, data = _terms_csv(pull)
    holding, done = threading.Event(), threading.Event()

    def load_all() -> None:  # (another request's thread of this worker, holding the lock as Load all does)
        with import_lock.held(db, "Pat Lee"):
            holding.set()
            done.wait(60)

    thread = threading.Thread(target=load_all)
    thread.start()
    assert holding.wait(10)
    try:
        answer = _card_load(client, name, data)
        assert answer.status_code == 409
        assert answer.json()["error"].startswith("Pat Lee has been loading JD Edwards' files since ")
        assert store.jde_terms_table() == {}
    finally:
        done.set()
        thread.join()
    assert _card_load(client, name, data).status_code == 200 and store.jde_terms_table()


def _held_elsewhere(db: Path, who: str):
    """The lock on ``db`` held by another thread (another request of this worker, or Load all) until the event is
    set."""
    holding, done = threading.Event(), threading.Event()

    def other() -> None:
        with import_lock.held(db, who):
            holding.set()
            done.wait(60)

    thread = threading.Thread(target=other)
    thread.start()
    assert holding.wait(10)
    return thread, done


def test_the_suppliers_card_while_another_load_runs_loads_neither_list_nor_its_rules(tmp_path, truth):
    """B-3409: the vendor information list went past the lock, and the rules typed on the card were saved."""
    db = tmp_path / "private" / "ap_coder.db"
    store = Store(db)
    client = client_for(store)
    tokens = {}
    for name, data in ((made.VENDOR_INFO_FILE, made.vendor_info_xlsx(truth)),
                       (made.SUPPLIERS_FILE, made.suppliers_xlsx(truth))):  # fmt: skip
        answer = client.post("/jde-files/suppliers/upload", files={"file": (name, data)}, headers=PAGE)
        tokens[name] = re.search(r"suppliers=([^&#]+)", answer.json()["redirect"]).group(1)
        assert client.get(f"/jde-files?suppliers={tokens[name]}").status_code == 200  # (its summary, as shown)
    never = store.never_search_types()
    thread, done = _held_elsewhere(db, "Pat Lee")
    try:
        answer = client.post("/jde-files/suppliers/load", data={"token": tokens[made.VENDOR_INFO_FILE]}, headers=PAGE)
        assert answer.status_code == 409, answer.text
        assert answer.json()["error"].startswith("Pat Lee has been loading JD Edwards' files since ")
        typed = {"token": tokens[made.SUPPLIERS_FILE], "rules": "1", "never_types": "ZR"}
        answer = client.post("/jde-files/suppliers/load", data=typed, headers=PAGE)
        assert answer.status_code == 409, answer.text
        assert store.vendor_info_count() == 0 and store.master_vendors() == []
        assert store.never_search_types() == never  # (the rules typed on its form: not saved either)
    finally:
        done.set()
        thread.join()
    answer = client.post("/jde-files/suppliers/load", data={"token": tokens[made.VENDOR_INFO_FILE]}, headers=PAGE)
    assert answer.status_code == 200 and store.vendor_info_count() > 0


def test_a_command_refused_for_the_lock_leaves_the_order_of_dates_as_it_was(tmp_path, pull):
    """B-3410: a command refused for the lock had already saved its --dates as the person's choice."""
    db = tmp_path / "ap_coder.db"
    store = Store(db)
    before = (store.get_setting(jde_dates.CHOICE), store.get_setting(jde_dates.CHOICE_BY))
    thread, done = _held_elsewhere(db, "Pat Lee")
    try:
        code, said = _cli("jde", "import", str(pull), "--dates", "day-first", db=db)
        assert code == import_lock.EXIT, said
        assert (store.get_setting(jde_dates.CHOICE), store.get_setting(jde_dates.CHOICE_BY)) == before
    finally:
        done.set()
        thread.join()
    code, said = _cli("jde", "import", str(pull), "--dates", "month-first", db=db)
    assert code == 0, said
    assert store.get_setting(jde_dates.CHOICE_BY) == "command"  # (the choice kept once it loads)


def test_load_all_while_the_command_loads_is_refused(tmp_path, truth, pull):
    db = tmp_path / "private" / "ap_coder.db"
    store = Store(db)
    client = client_for(store)
    answer = client.post("/jde-files/workbook/upload", files={"file": (made.MASTER_FILE,
                                                                       made.master_workbook_xlsx(truth))},
                         headers=PAGE)  # fmt: skip
    token = re.search(r"workbook=([^&#]+)", answer.json()["redirect"]).group(1)
    proc, go = _holding(tmp_path, "--db", str(db), "jde", "import", str(pull), "--only", "suppliers")
    try:
        answer = client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)
        assert answer.status_code == 409 and "has been loading JD Edwards' files since" in answer.json()["error"]
        assert store.master_vendor_count() == 0 and store.erp_register_count() == 0
    finally:
        go.write_text("go", encoding="utf-8")
        assert proc.ended(300) == 0, proc.said()
    answer = client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)
    assert answer.status_code == 200 and store.erp_register_count() > 0


def test_two_commands_started_together_load_once_and_the_other_is_refused_or_loads_after(tmp_path, pull):
    db = tmp_path / "ap_coder.db"
    Store(db)
    argv = [sys.executable, "-m", "ap_coder", "--db", str(db), "jde", "import", str(pull), "--json"]
    children = [_Child(tmp_path, argv, f"load{n}") for n in (1, 2)]
    try:
        codes = sorted(child.ended(600) for child in children)
    finally:
        for child in children:  # (the other one too, when one has not ended)
            child.stop()
    outs = [json.loads(child.printed()) for child in children]
    assert codes in ([0, 0], [0, import_lock.EXIT]), [child.said() for child in children]
    assert all("Traceback" not in json.dumps(out) for out in outs)
    once = tmp_path / "once.db"
    assert _cli("jde", "import", str(pull), db=once)[0] == 0
    assert _dump(db) == _dump(once)  # (the same pull loaded once or twice keeps the same rows)


def test_the_lock_of_a_load_killed_part_way_is_free_at_once(tmp_path, pull):
    db = tmp_path / "Données AP" / "ap coder.db"
    Store(db)
    proc, _go = _holding(tmp_path, "--db", str(db), "jde", "import", str(pull))
    assert import_lock.holder(db)[0] == "the console (jde import)"
    proc.stop()
    started = time.monotonic()
    with import_lock.held(db, "the next one"):
        assert import_lock.holder(db)[0] == "the next one"
    assert time.monotonic() - started < 1
    assert import_lock.lock_path(db).exists()  # (the file stays: another program may have it open)
    assert _cli("jde", "import", str(pull), db=db)[0] == 0


def test_told_to_wait_a_command_loads_once_the_other_has_finished(tmp_path, pull, monkeypatch):
    monkeypatch.setattr(import_lock, "POLL_SECONDS", 0.05)
    db = tmp_path / "ap_coder.db"
    Store(db)
    holding, done = threading.Event(), threading.Event()

    def other() -> None:
        with import_lock.held(db, "the scheduled task"):
            holding.set()
            done.wait(1.0)

    thread = threading.Thread(target=other)
    thread.start()
    assert holding.wait(10)
    code, said = _cli("jde", "import", str(pull), "--wait", "1", "--only", "suppliers", db=db)
    thread.join()
    assert code == 0, said
    assert Store(db).master_vendor_count() > 0


def test_the_thread_holding_the_lock_takes_it_again_and_lets_it_go_once_at_the_end(tmp_path):
    db = tmp_path / "ap_coder.db"
    with import_lock.held(db, "Load all"), import_lock.held(db, "a sheet's loader"):
        assert import_lock.holder(db)[0] == "Load all"
    with import_lock.held(db, "next"):  # (let go: taken again at once)
        pass


def test_reading_and_approving_never_wait_for_the_lock(tmp_path):
    db = tmp_path / "private" / "ap_coder.db"
    store = Store(db)
    client = client_for(store)
    with import_lock.held(db, "the console (jde import)"):
        started = time.monotonic()
        assert client.get("/").status_code == 200
        assert client.get("/jde-files").status_code == 200
        store.set_setting("probe", "1")  # (a write of its own: no load lock)
        assert time.monotonic() - started < 10


def test_a_form_whose_write_waited_past_the_busy_timeout_is_told_plainly_that_nothing_was_saved():
    from starlette.requests import Request

    from ap_coder.web import errors

    request = Request({"type": "http", "method": "POST", "path": "/review/7/approve", "headers": [],
                       "query_string": b""})  # fmt: skip
    answer = errors.response(request, sqlite3.OperationalError("database is locked"))
    said = json.loads(answer.body)
    assert answer.status_code == 503 and said == {"ok": False, "error": errors.LOCKED}
    assert "Try again in a minute" in said["error"] and "OperationalError" not in said["error"]


class _Locking:
    """msvcrt (Windows) or fcntl's flock stood in: each call with the lock file's position, failing once the file is
    closed, as the operating system's call does (and every call failing with the error ``failing``)."""

    LK_UNLCK, LK_NBLCK = 0, 2
    LOCK_EX, LOCK_NB, LOCK_UN = 2, 4, 8

    def __init__(self, failing: int = 0) -> None:
        self.calls: list[tuple[int, int]] = []
        self.failing = failing

    def locking(self, fd: int, mode: int, nbytes: int) -> None:
        os.fstat(fd)  # (OSError once the file is closed)
        if self.failing:
            raise OSError(self.failing, os.strerror(self.failing))
        self.calls.append((mode, os.lseek(fd, 0, os.SEEK_CUR)))

    def flock(self, fd: int, operation: int) -> None:
        os.fstat(fd)
        if self.failing:
            raise OSError(self.failing, os.strerror(self.failing))
        self.calls.append((operation, 0))


def _path_taken(monkeypatch, windows: bool, stood_in: _Locking) -> None:
    """The lock's path of Windows (msvcrt's locking) or of other systems (fcntl's flock) taken on any system, its
    module stood in, so that neither needs the real one (there is no fcntl on Windows: B-3498)."""
    monkeypatch.setattr(import_lock, "_WINDOWS", windows)
    monkeypatch.setitem(sys.modules, "msvcrt" if windows else "fcntl", stood_in)


def test_letting_go_of_the_lock_on_windows_unlocks_its_byte_before_the_file_is_closed(tmp_path, monkeypatch):
    """B-3424: the lock was let go by closing its file, which Windows releases when it gets to it."""
    stood_in = _Locking()
    monkeypatch.setitem(sys.modules, "msvcrt", stood_in)
    monkeypatch.setattr(import_lock, "_WINDOWS", True)
    lock, unlock = (_Locking.LK_NBLCK, 0), (_Locking.LK_UNLCK, 0)
    with import_lock.held(tmp_path / "ap_coder.db", "Ann"):
        assert stood_in.calls == [lock, lock]  # (the lock file's, then its note's own file's: B-3436)
    assert stood_in.calls == [lock, lock, unlock, unlock]  # (the first byte of each, the files still open)


def test_letting_go_of_the_lock_elsewhere_unlocks_it_before_the_file_is_closed(tmp_path, monkeypatch):
    stood_in = _Locking()
    _path_taken(monkeypatch, False, stood_in)
    with import_lock.held(tmp_path / "ap_coder.db", "Ann"):
        pass
    lock, unlock = (_Locking.LOCK_EX | _Locking.LOCK_NB, 0), (_Locking.LOCK_UN, 0)
    assert stood_in.calls == [lock, lock, unlock, unlock]  # (the lock file's and its note's own file's, B-3436)
    monkeypatch.undo()
    with import_lock.held(tmp_path / "ap_coder.db", "Bea"):  # (the real lock: free again at once)
        assert import_lock.holder(tmp_path / "ap_coder.db")[0] == "Bea"


def test_a_holders_note_says_whether_it_loads_or_restores_and_an_older_builds_note_reads_as_a_load(
        tmp_path, monkeypatch):  # fmt: skip
    """The lock's holder says what it is doing: a restore is told as a backup being restored, a load as before; a note
    an older build wrote (no word of what it does), or one with a word this build does not know, reads as a load
    (B-3452). The note is written through the holder's own handle, as any build writes it: on Windows another handle
    can't write the locked first byte, even in the same process (B-3454)."""
    db = tmp_path / "ap_coder.db"
    older = {"who": "Ann", "since": time.time(), "pid": 1}
    restoring, loading = "Ann has been restoring a backup since ", "Ann has been loading JD Edwards' files since "
    for doing, note, said in ((import_lock.RESTORE, None, restoring), ("", None, loading),
                              (import_lock.RESTORE, older, loading),
                              (import_lock.RESTORE, {**older, "doing": "a newer word"}, loading)):  # fmt: skip
        taken, done = threading.Event(), threading.Event()

        def written(handle, who, doing="", note=note, real=import_lock._note):  # (an older or a newer build's words)
            said = real(handle, who, doing)  # (its note's file locked, as by a holder that wrote it: B-3436)
            handle.truncate(0)
            handle.write(b"\n" + json.dumps(note).encode("utf-8") + b"\n")
            handle.flush()
            return said

        def hold(doing=doing, taken=taken, done=done) -> None:
            with import_lock.held(db, "Ann", doing=doing):
                taken.set()
                done.wait(20)

        with monkeypatch.context() as patched:
            if note is not None:
                patched.setattr(import_lock, "_note", written)
            holder = threading.Thread(target=hold)
            holder.start()
            assert taken.wait(20)
        try:
            with pytest.raises(import_lock.Busy) as refused, import_lock.held(db, "Bea"):
                pass
        finally:
            done.set()
            holder.join(20)
        assert str(refused.value).startswith(said) and refused.value.who == "Ann", (doing, note, str(refused.value))
        assert str(refused.value).endswith(". Try again when it has finished.")


def _write_refused(monkeypatch, read_too: bool = False) -> list[str]:
    """The lock file's open for writing refused, as for a read-only file or another account's (and for reading too
    with ``read_too``); the modes it was opened in."""
    modes: list[str] = []

    def opened(path, mode="r", *args, **kwargs):
        modes.append(mode)
        if mode != "rb" or read_too:
            raise PermissionError(13, "Permission denied", str(path))
        return open(path, mode, *args, **kwargs)

    monkeypatch.setattr(import_lock, "open", opened, raising=False)
    return modes


def test_a_lock_file_that_cannot_be_written_still_holds_the_lock_and_the_next_load_is_told_someone_loads(
        tmp_path, monkeypatch):  # fmt: skip
    """B-3426: a lock file that could not be opened for writing turned the lock off for good, saying nothing."""
    db = tmp_path / "ap_coder.db"
    import_lock.lock_path(db).write_bytes(b"")
    modes = _write_refused(monkeypatch)
    refused: list[str] = []
    with import_lock.held(db, "Ann"):
        assert modes == ["a+b", "rb"] and import_lock.holder(db) == ("", 0.0)  # (no note of who: not written)
        assert import_lock._try(import_lock.lock_path(db))[-1] is False  # (another open of it: refused)

        def other() -> None:
            try:
                with import_lock.held(db, "Bea"):
                    refused.append("loaded")
            except import_lock.Busy as exc:
                refused.append(str(exc))

        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
    assert refused == ["Someone has been loading JD Edwards' files since a moment ago. Try again when it has "
                       "finished."]  # fmt: skip
    with import_lock.held(db, "Cy"):  # (let go: taken again at once)
        pass


def test_a_lock_file_that_cannot_be_written_on_windows_is_locked_and_unlocked_through_its_read_handle(
        tmp_path, monkeypatch):  # fmt: skip
    stood_in = _Locking()
    monkeypatch.setitem(sys.modules, "msvcrt", stood_in)
    monkeypatch.setattr(import_lock, "_WINDOWS", True)
    db = tmp_path / "ap_coder.db"
    import_lock.lock_path(db).write_bytes(b"\n{}\n")
    modes = _write_refused(monkeypatch)
    with import_lock.held(db, "Ann"):
        assert modes == ["a+b", "rb"] and stood_in.calls == [(_Locking.LK_NBLCK, 0)]
    assert stood_in.calls == [(_Locking.LK_NBLCK, 0), (_Locking.LK_UNLCK, 0)]
    assert import_lock.lock_path(db).read_bytes() == b"\n{}\n"  # (never written)


def test_a_lock_file_that_cannot_be_opened_at_all_refuses_the_load_naming_the_file(tmp_path, monkeypatch):
    db = tmp_path / "ap_coder.db"
    _write_refused(monkeypatch, read_too=True)
    ran = []
    with pytest.raises(import_lock.Busy) as refused:
        with import_lock.held(db, "Ann"):
            ran.append(1)
    assert not ran and str(import_lock.lock_path(db)) in str(refused.value)
    assert "Nothing was loaded" in str(refused.value) and "has been loading" not in str(refused.value)


@pytest.mark.parametrize("windows", [False, True], ids=["flock", "msvcrt"])
@pytest.mark.parametrize("code", [errno.ENOLCK, errno.EOPNOTSUPP])
def test_a_load_runs_without_the_lock_only_when_the_file_system_says_it_has_no_locks(tmp_path, monkeypatch, code,
                                                                                      windows):  # fmt: skip
    """The rule is the same on both paths; Microsoft's _locking names no such error (EACCES, EBADF, EDEADLOCK,
    EINVAL only), so on Windows a folder with no locks is refused naming the file, as below."""
    _path_taken(monkeypatch, windows, _Locking(failing=code))
    ran = []
    with import_lock.held(tmp_path / "ap_coder.db", "Ann"):
        ran.append(1)
    assert ran == [1]


@pytest.mark.parametrize(("windows", "code"), [(False, errno.EIO), (False, errno.EBADF), (True, errno.EBADF),
                                               (True, errno.EINVAL), (True, errno.EIO)])  # fmt: skip
def test_a_locking_call_failing_for_another_reason_refuses_the_load(tmp_path, monkeypatch, windows, code):
    """On Windows, EBADF and EINVAL are the errors Microsoft's _locking gives besides a lock held (EACCES,
    EDEADLOCK)."""
    _path_taken(monkeypatch, windows, _Locking(failing=code))
    db, ran = tmp_path / "ap_coder.db", []
    with pytest.raises(import_lock.Unlocked, match="Nothing was loaded") as refused:
        with import_lock.held(db, "Ann"):
            ran.append(1)
    assert not ran and str(import_lock.lock_path(db)) in str(refused.value)


def _token(answer, name: str) -> str:
    assert answer.status_code == 200, answer.text
    return re.search(rf"{name}=([^&#]+)", answer.json()["redirect"]).group(1)


def test_the_purchase_orders_and_vendors_pages_loads_while_another_load_runs_are_refused_and_load_nothing(tmp_path):
    """B-3427: the Purchase orders and Vendors pages' loads took no lock of one load at a time."""
    db = tmp_path / "private" / "ap_coder.db"
    store = Store(db)
    client = client_for(store)
    orders = b"PO Number,Supplier,Item,Qty,Price\nZB-4417,Made-up Supply,Cable trays,4,61.25\n"
    po_token = _token(client.post("/purchase-orders/upload", files={"file": ("pos.csv", orders)}, headers=PAGE),
                      "file")  # fmt: skip
    po_form = {"file": po_token, "col_po_number": "PO Number", "col_vendor_name": "Supplier",
               "col_description": "Item", "col_quantity": "Qty", "col_unit_price": "Price"}  # fmt: skip
    vendors = b"Vendor Name,Vendor ID\nMade-up Supply,10023\n"
    vendor_token = _token(client.post("/vendors/master/upload", files={"file": ("vendors.csv", vendors)},
                                      headers=PAGE), "file")  # fmt: skip
    vendor_form = {"file": vendor_token, "col_vendor_name": "Vendor Name", "col_erp_id": "Vendor ID",
                   "hold_codes": "Q"}  # fmt: skip
    codes = store.hold_codes()
    thread, done = _held_elsewhere(db, "Pat Lee")
    try:
        for path, form in (("/purchase-orders/import", po_form), ("/vendors/master/import", vendor_form)):
            answer = client.post(path, data=form, headers=PAGE)
            assert answer.status_code == 409, answer.text
            assert answer.json()["error"].startswith("Pat Lee has been loading JD Edwards' files since ")
        assert store.purchase_order(po_mod.po_key("ZB-4417")) is None and store.master_vendors() == []
        assert store.hold_codes() == codes  # (the rules typed on the Vendors form: not saved either)
    finally:
        done.set()
        thread.join()
    assert client.post("/purchase-orders/import", data=po_form, headers=PAGE).status_code == 200
    assert client.post("/vendors/master/import", data=vendor_form, headers=PAGE).status_code == 200
    assert store.purchase_order(po_mod.po_key("ZB-4417")) is not None and store.master_vendor_count() == 1


def test_forgetting_the_orders_of_dates_or_the_past_coding_while_a_load_runs_is_refused_and_forgets_nothing(
        tmp_path):  # fmt: skip
    """B-3427: the JD Edwards files page's Dates save (which forgets the orders earlier loads showed) and the past
    coding's forget wrote what a running load reads."""
    db = tmp_path / "private" / "ap_coder.db"
    store = Store(db)
    client = client_for(store)
    kept = '{"vouchers": {"invoice_date": "day first"}}'
    store.set_setting(jde_dates.KEPT, kept)
    thread, done = _held_elsewhere(db, "Pat Lee")
    try:
        answer = client.post("/jde-files/dates", data={"order": jde_dates.MONTH}, headers=PAGE)
        assert answer.status_code == 409 and answer.json()["error"].startswith("Pat Lee has been loading")
        assert store.get_setting(jde_dates.KEPT) == kept and not store.get_setting(jde_dates.CHOICE)
        for path in ("/jde-files/journal/forget", "/learning/journal/forget"):
            answer = client.post(path, data={"file_id": "all"}, headers=PAGE)
            assert answer.status_code == 409 and answer.json()["error"].startswith("Pat Lee has been loading")
        with pytest.raises(import_lock.Busy):
            journal_cmd.forget(store, "all", actor="the console (journal)")
    finally:
        done.set()
        thread.join()
    assert client.post("/jde-files/dates", data={"order": jde_dates.MONTH}, headers=PAGE).status_code == 200
    assert store.get_setting(jde_dates.KEPT) == "{}"
    assert journal_cmd.forget(store, "all")[0]


def test_a_note_left_by_a_killed_load_is_never_told_for_a_holder_that_could_not_write_its_own(tmp_path, monkeypatch):
    """B-3436: a lock file that can't be written keeps the note last written in it, so a load refused while a
    holder that could not write its own note held the lock was told the name of a load long gone."""
    db = tmp_path / "ap_coder.db"
    gone = {"who": "Old Hand", "since": time.time() - 86400, "pid": 1}  # (a load killed yesterday: its note stays)
    import_lock.lock_path(db).write_bytes(b"\n" + json.dumps(gone).encode() + b"\n")
    _write_refused(monkeypatch)
    refused: list[str] = []
    with import_lock.held(db, "Ann"):
        thread = threading.Thread(target=lambda: refused.append(_refusal(db, "Bea")))
        thread.start()
        thread.join()
        assert import_lock.holder(db) == ("", 0.0)
    assert refused == ["Someone has been loading JD Edwards' files since a moment ago. Try again when it has "
                       "finished."]  # fmt: skip


def test_a_restore_is_told_as_one_by_its_own_note_and_as_someone_restoring_when_it_could_not_write_it(
        tmp_path, monkeypatch):  # fmt: skip
    """A restore holding the lock is told as a backup being restored: by name when it wrote its note (B-3452); when
    it could not (the lock file read-only), as "Someone", never by the note a load killed earlier left in the file
    (B-3436), nor as a load (B-3455)."""
    db = tmp_path / "ap_coder.db"
    with import_lock.held(db, "Ann", doing=import_lock.RESTORE):
        assert import_lock.holding(db)[::2] == ("Ann", import_lock.RESTORE)
        refused: list[str] = []
        thread = threading.Thread(target=lambda: refused.append(_refusal(db, "Bea")))
        thread.start()
        thread.join()
    assert refused[0].startswith("Ann has been restoring a backup since "), refused
    gone = {"who": "Old Hand", "since": time.time() - 86400, "pid": 1}  # (a load killed yesterday: its note stays)
    import_lock.lock_path(db).write_bytes(b"\n" + json.dumps(gone).encode() + b"\n")
    _write_refused(monkeypatch)
    with import_lock.held(db, "Ann", doing=import_lock.RESTORE):
        assert import_lock.holding(db) == ("", 0.0, "")
        refused = []
        thread = threading.Thread(target=lambda: refused.append(_refusal(db, "Bea")))
        thread.start()
        thread.join()
    assert refused == ["Someone has been restoring a backup since a moment ago. Try again when it has finished."]


def test_a_server_update_holding_the_lock_is_told_as_switching_versions_and_a_backup_made_then_says_so(tmp_path):
    """The server update holds the lock while it backs up, updates and switches the database: a load refused then was
    told the update "has been restoring a backup", which it is not doing, and a backup made by another program then
    said the update was loading JD Edwards' files. Both now say it is switching AP Coder to another version (B-3481)."""
    from ap_coder.core.store import backups

    db = tmp_path / "ap_coder.db"
    with import_lock.held(db, "the server update", doing=import_lock.UPDATE):
        assert import_lock.holding(db)[::2] == ("the server update", import_lock.UPDATE)
        refused: list[str] = []
        thread = threading.Thread(target=lambda: refused.append(_refusal(db, "Bea")))
        thread.start()
        thread.join()
        running: list[dict | None] = []
        thread = threading.Thread(target=lambda: running.append(backups._load_running(db)))
        thread.start()
        thread.join()
    assert refused[0].startswith("The server update has been switching AP Coder to another version since "), refused
    assert running[0]["who"] == "the server update (switching AP Coder to another version)", running


def _refusal(db: Path, who: str) -> str:
    try:
        with import_lock.held(db, who):
            return "loaded"
    except import_lock.Busy as exc:
        return str(exc)


def test_the_note_of_a_holder_that_wrote_it_is_told_in_full_and_forgotten_once_it_lets_go(tmp_path):
    db = tmp_path / "a folder with spaces é" / "ap_coder.db"
    with import_lock.held(db, "Zoë Tremblay"):
        assert import_lock.holder(db)[0] == "Zoë Tremblay"
        thread = threading.Thread(target=lambda: said.append(_refusal(db, "Bea")))
        said: list[str] = []
        thread.start()
        thread.join()
        assert said[0].startswith("Zoë Tremblay has been loading JD Edwards' files since ")
    assert import_lock.holder(db) == ("", 0.0)
    with import_lock.held(db, "Bea"):  # (let go: taken again at once)
        pass


def _in_use(monkeypatch, times: int | None) -> list[str]:
    """The lock file held open for a moment by another program (an antivirus, an indexer) that shares it with no
    one: every open of it fails ``times`` rounds (``None``: always), then opens as before. The modes tried."""
    tried: list[str] = []

    def opened(path, mode="r", *args, **kwargs):
        tried.append(mode)
        if str(path).endswith(import_lock.SUFFIX) and (times is None or tried.count("a+b") <= times):
            raise PermissionError(13, "The process cannot access the file because it is being used by another "
                                      "process", str(path))  # fmt: skip
        return open(path, mode, *args, **kwargs)

    monkeypatch.setattr(import_lock, "open", opened, raising=False)
    monkeypatch.setattr(import_lock, "OPEN_POLL", 0.01)
    return tried


@pytest.mark.parametrize("times", [1, 2])
def test_a_lock_file_in_use_by_another_program_for_a_moment_is_opened_again_and_the_load_goes_ahead(
        tmp_path, monkeypatch, times):  # fmt: skip
    db = tmp_path / "ap_coder.db"
    tried = _in_use(monkeypatch, times)
    with import_lock.held(db, "Ann"):
        assert import_lock.holder(db)[0] == "Ann"
    assert tried[: 2 * times + 1] == ["a+b", "rb"] * times + ["a+b"]


def test_a_lock_file_that_stays_in_use_or_cannot_be_opened_refuses_after_about_two_seconds_saying_both(
        tmp_path, monkeypatch):  # fmt: skip
    db = tmp_path / "ap_coder.db"
    tried = _in_use(monkeypatch, None)
    ran, started = [], time.monotonic()
    with pytest.raises(import_lock.Unlocked) as refused:
        with import_lock.held(db, "Ann"):
            ran.append(1)
    took = time.monotonic() - started
    said = str(refused.value)
    assert not ran and 1.5 <= took < 6 and tried.count("a+b") > 2
    assert str(import_lock.lock_path(db)) in said and "Nothing was loaded" in said
    assert "another program may have it open" in said and "may not be allowed" in said


def test_a_folder_in_the_lock_files_place_refuses_the_load_in_the_same_words(tmp_path, monkeypatch):
    monkeypatch.setattr(import_lock, "OPEN_SECONDS", 0.2)
    db = tmp_path / "ap_coder.db"
    import_lock.lock_path(db).mkdir()
    with pytest.raises(import_lock.Unlocked, match="another program may have it open"):
        with import_lock.held(db, "Ann"):
            pass


def test_on_windows_a_lock_file_in_use_for_a_moment_is_opened_again_then_locked_and_let_go_in_order(
        tmp_path, monkeypatch):  # fmt: skip
    stood_in = _Locking()
    monkeypatch.setitem(sys.modules, "msvcrt", stood_in)
    monkeypatch.setattr(import_lock, "_WINDOWS", True)
    tried = _in_use(monkeypatch, 1)
    db = tmp_path / "ap_coder.db"
    lock, noted = (_Locking.LK_NBLCK, 0), (_Locking.LK_UNLCK, 0)
    with import_lock.held(db, "Ann"):
        assert tried[:3] == ["a+b", "rb", "a+b"]
        assert stood_in.calls == [lock, lock]  # (the lock file's first byte, then the note's own file's)
    assert stood_in.calls == [lock, lock, noted, noted]  # (the note's file let go first, then the lock's)


def _other_load_refused(db: Path) -> bool:
    """Whether a load started in another thread now is refused for the lock."""
    said: list[str] = []
    thread = threading.Thread(target=lambda: said.append(_refusal(db, "Bea")))
    thread.start()
    thread.join()
    return said[0] != "loaded"


def test_the_plain_voucher_register_gl_accounts_and_past_coding_uploads_and_their_clears_hold_the_lock(
        tmp_path, monkeypatch):  # fmt: skip
    """B-3438: Exports' plain voucher-register upload and its clear, the GL accounts and cost centers upload, and
    Learning's past-coding import and its forget wrote what a JD Edwards load fills or reads, taking no lock."""
    db = tmp_path / "private" / "ap_coder.db"
    store = Store(db)
    client = client_for(store)
    register = b"Supplier,Doc No,Doc Date,Amount\nMade-up Supply,ZP-118,2026-03-09,412.37\n"
    reg_token = _token(client.post("/exports/register/upload", files={"file": ("erp.csv", register)}, headers=PAGE),
                       "register")  # fmt: skip
    reg_form = {"file": reg_token, "col_vendor_name": "Supplier", "col_invoice_number": "Doc No",
                "col_invoice_date": "Doc Date", "col_total": "Amount"}  # fmt: skip
    gl = b"GL Code,Account Name\n6415,Shop supplies\n"
    gl_token = _token(client.post("/accounts/gl_accounts/upload", files={"file": ("gl.csv", gl)}, headers=PAGE),
                      "file")  # fmt: skip
    gl_form = {"file": gl_token, "col_code": "GL Code", "col_description": "Account Name"}
    past = b"Supplier,Memo,GL Account\nMade-up Supply,Cable trays,6415\n"
    past_token = _token(client.post("/learning/history/upload", files={"file": ("past.csv", past)}, headers=PAGE),
                        "history")  # fmt: skip
    past_form = {"token": past_token, "col_vendor_name": "Supplier", "col_description": "Memo",
                 "col_gl_code": "GL Account"}  # fmt: skip
    thread, done = _held_elsewhere(db, "Pat Lee")
    try:
        for path, form in (("/exports/register/import", reg_form), ("/accounts/gl_accounts/import", gl_form),
                           ("/learning/history/teach", past_form)):  # fmt: skip
            answer = client.post(path, data=form, headers=PAGE)
            assert answer.status_code == 409, (path, answer.text)
            assert answer.json()["error"].startswith("Pat Lee has been loading JD Edwards' files since "), path
        assert store.erp_register_count() == 0 and store.list_accounts("gl_accounts") == []
        assert store.history_count() == 0
    finally:
        done.set()
        thread.join()
    refused_meanwhile: list[bool] = []
    for name in ("import_erp_register", "import_accounts", "import_history", "clear_erp_register", "forget_history"):
        original = getattr(Store, name)

        def watched(self, *args, _original=original, **kwargs):
            refused_meanwhile.append(_other_load_refused(db))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(Store, name, watched)
    for path, form in (("/exports/register/import", reg_form), ("/accounts/gl_accounts/import", gl_form),
                       ("/learning/history/teach", past_form)):  # fmt: skip
        assert client.post(path, data=form, headers=PAGE).status_code == 200, path
    assert store.erp_register_count() == 1 and store.history_count() == 1
    assert [a["code"] for a in store.list_accounts("gl_accounts")] == ["6415"]
    thread, done = _held_elsewhere(db, "Pat Lee")
    try:
        for path in ("/exports/register/clear", "/learning/history/forget"):
            answer = client.post(path, headers=PAGE)
            assert answer.status_code == 409 and answer.json()["error"].startswith("Pat Lee has been loading"), path
        assert store.erp_register_count() == 1 and store.history_count() == 1  # (a refused clear clears nothing)
    finally:
        done.set()
        thread.join()
    for path in ("/exports/register/clear", "/learning/history/forget"):
        assert client.post(path, headers=PAGE).status_code == 200, path
    assert store.erp_register_count() == 0 and store.history_count() == 0
    assert refused_meanwhile == [True] * 5  # (a load started while each wrote: refused)
