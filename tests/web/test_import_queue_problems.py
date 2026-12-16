"""The import queue in the problems log (``core/problems.py``, kind ``import_queue``): a read that raises is recorded,
in the laptop's import job (``pages/process.py`` ``_read_here``) and in each capture process of the server
(``server.py`` ``_capture_loop``); a read that ends clean clears it once none failed for two minutes, so a healthy
process never clears a failing one's entry. What each logs, how often it tries again and the Add invoices card's note
are as they were with the problems log switched off, which is what the code did before it was there: the problems log
only records."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
from contextlib import closing

import pytest

from ap_coder.core import problems
from ap_coder.core.problems import QUIET_SECONDS, WRITE_EVERY
from ap_coder.core.store import Store
from ap_coder.web import server
from ap_coder.web.pages import process

GL_OPEN = "the GL accounts file is open in another program"


@pytest.fixture(autouse=True)
def fresh_memory():
    """Each test starts with this process's memory of the problems log empty."""
    problems._MARKS.clear()
    yield
    problems._MARKS.clear()


@pytest.fixture(autouse=True)
def later(monkeypatch):
    """The look the import job leaves for later as it ends (``_clear_later``): kept here, never run by itself once
    the test is over."""
    made = []
    real = getattr(process, "_clear_later", None)
    monkeypatch.setattr(process, "_clear_later", lambda store: made.append(real(store)), raising=False)
    yield made
    for timer in made:
        if timer is not None:
            timer.cancel()


def _open(store: Store) -> dict[str, int]:
    with closing(sqlite3.connect(store.path)) as conn:
        return dict(conn.execute("SELECT kind, times FROM problems WHERE cleared_at = ''").fetchall())


def _older(store: Store, seconds: float) -> None:
    """The time passing for the entry's quiet time (the database's clock, as ``clear_problem`` reads it)."""
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("UPDATE problems SET last_utc_at = last_utc_at - ?", (seconds,))


def _switched_off(monkeypatch) -> None:
    """The problems log switched off: the code as it was before it records anything."""
    monkeypatch.setattr(problems, "went_wrong", lambda *a, **k: None)
    monkeypatch.setattr(problems, "works_again", lambda *a, **k: None)


def _said(caplog) -> list[tuple[str, int, str]]:
    return [(r.name, r.levelno, r.getMessage()) for r in caplog.records if r.levelno >= logging.INFO]


class Reads:
    """A reader whose ``read_all`` raises or reads nothing, by turns given (True: raises); the last one stops the
    loop. ``waits``: each wait the loop made, and for how long."""

    def __init__(self, outcomes: list[bool], stop: threading.Event, before=None) -> None:
        self.outcomes, self.stop, self.before, self.paused = list(outcomes), stop, before, ""

    def read_all(self, stop: threading.Event) -> int:
        fails = self.outcomes.pop(0)
        if self.before:
            self.before()
        if not self.outcomes:
            self.stop.set()
        if fails:
            raise OSError(GL_OPEN)
        return 0


class Waits(threading.Event):
    """An event whose waits are counted and return at once (set or not, as the loop asked)."""

    def __init__(self) -> None:
        super().__init__()
        self.waits: list[float] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        return self.is_set()


def _import_job(store: Store, monkeypatch, outcomes: list[bool], before=None) -> list[float]:
    stop = Waits()
    monkeypatch.setattr(process, "Reader", lambda *a, **k: Reads(outcomes, stop, before))
    process._read_here(store, None, stop)(None)
    return stop.waits


def test_the_import_job_records_a_read_that_raises_and_one_ending_clean_two_minutes_on_clears_it(store, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(problems, "_clock", lambda: clock[0])
    _import_job(store, monkeypatch, [True, True, False])
    assert _open(store) == {"import_queue": 1}  # (a clean read straight after: another process may still fail)
    clock[0] += WRITE_EVERY + 1

    def two_minutes_on() -> None:
        _older(store, QUIET_SECONDS + 1)

    _import_job(store, monkeypatch, [False], before=two_minutes_on)
    assert _open(store) == {}


def test_the_import_job_that_ends_with_the_queue_read_clears_its_entry_with_no_other_import(store, monkeypatch, later):
    """The GL accounts file open in another program for over a minute, then closed: the job reads the files and ends,
    the queue empty. Its clean read is too soon to clear a kind several processes write, and nothing on a laptop reads
    the queue again until the next import: "Invoices waiting to be read could not be read" stayed on the cards with
    none waiting. One look once no failure could still be on its way clears it."""
    clock = [0.0]
    monkeypatch.setattr(problems, "_clock", lambda: clock[0])

    def five_seconds_on() -> None:
        clock[0] += process.LOOK_AGAIN_SECONDS

    _import_job(store, monkeypatch, [True] * 14 + [False], before=five_seconds_on)
    assert [i["kind"] for i in problems.shown(store)] == ["import_queue"]  # (over a minute of them)
    quiet = QUIET_SECONDS + WRITE_EVERY + 1  # (the last failure written up to a minute before the clean read)
    for timer in later:
        assert timer.interval == quiet and timer.daemon
    clock[0] += quiet
    _older(store, quiet)
    for timer in later:
        timer.cancel()
        timer.function(*timer.args, **timer.kwargs)
    assert problems.shown(store) == [] and _open(store) == {}
    later.clear()
    _import_job(store, monkeypatch, [False, False])  # (a job that never failed leaves nothing for later)
    assert later == []


def test_the_import_job_logs_and_waits_as_before(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    seen = {}
    for name in ("before", "after"):
        store = Store(tmp_path / name / "ap.db")
        with monkeypatch.context() as patched:
            if name == "before":
                _switched_off(patched)
            caplog.clear()
            waits = _import_job(store, patched, [True, True, True])
        seen[name] = (_said(caplog), waits)
    assert seen["after"] == seen["before"]
    assert seen["before"][1] == [process.LOOK_AGAIN_SECONDS] * 3  # (said once while the reason is the same)
    assert [m for _, _, m in seen["before"][0]] == ["the import queue could not be read just now"]


def test_the_add_invoices_cards_note_is_as_before(tmp_path, monkeypatch):
    """The file in line, its read stopped by the GL accounts open in another program: "It could not be read just
    now: ..." is said on the card as before (the real reader: it puts the file back in line with why)."""
    from ap_coder.intake.imports import Reader

    notes = {}
    for name in ("before", "after"):
        store = Store(tmp_path / name / "ap.db")
        pdf = tmp_path / name / "a.pdf"
        pdf.write_bytes(b"%PDF-1.4 not really")
        store.queue_imports([(str(pdf), pdf.stat().st_size, pdf.stat().st_mtime_ns,
                              hashlib.sha256(pdf.read_bytes()).hexdigest())], source="upload")  # fmt: skip
        stop = Waits()
        tries = []

        def pipeline(self, tries=tries, stop=stop):
            tries.append(1)
            if len(tries) == 3:
                stop.set()
            raise OSError(GL_OPEN)

        with monkeypatch.context() as patched:
            if name == "before":
                _switched_off(patched)
            patched.setattr(Reader, "pipeline", pipeline)
            process._read_here(store, None, stop)(None)
        notes[name] = process.import_status(store)["note"]
        assert len(tries) == 3 and _open(store) == ({"import_queue": 1} if name == "after" else {})
    assert notes["after"] == notes["before"] and f"It could not be read just now: {GL_OPEN}." in notes["before"]


def _capture(store: Store, outcomes: list[bool]) -> list[float]:
    halt = Waits()
    server._capture_loop(store, Reads(outcomes, halt), halt)
    return halt.waits


def test_the_capture_loop_logs_and_waits_as_before_and_records(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    seen = {}
    for name in ("before", "after"):
        store = Store(tmp_path / name / "ap.db")
        with monkeypatch.context() as patched:
            if name == "before":
                _switched_off(patched)
            caplog.clear()
            waits = _capture(store, [True, False, True])
        seen[name] = (_said(caplog), waits, _open(store))
    assert seen["after"][:2] == seen["before"][:2] and seen["before"][1] == [5.0, server.CAPTURE_IDLE_SECONDS, 5.0]
    assert [m for _, _, m in seen["before"][0]] == ["the import queue could not be read just now"] * 2
    assert seen["before"][2] == {} and seen["after"][2] == {"import_queue": 1}


def test_two_capture_processes_one_failing_one_reading_keep_the_entry_open_until_both_read(store, monkeypatch):
    """Each process keeps its own memory (``_MARKS``): one fails every 5 seconds, the other reads clean every 5
    seconds. The entry stays open for as long as one fails, and is cleared by the healthy one once none failed for
    QUIET_SECONDS."""
    clock = [0.0]
    monkeypatch.setattr(problems, "_clock", lambda: clock[0])
    memory = {"failing": {}, "reading": {}}

    def step(who: str, fails: bool) -> None:
        monkeypatch.setattr(problems, "_MARKS", memory[who])
        _capture(store, [fails])

    for _ in range(int(5 * WRITE_EVERY / 5)):  # five minutes
        step("failing", True)
        step("reading", False)
        clock[0] += 5
        _older(store, 5)
        assert "import_queue" in _open(store)
    step("reading", False)
    assert "import_queue" in _open(store)  # (its last failure a minute ago)
    for _ in range(0, QUIET_SECONDS + int(WRITE_EVERY), 5):  # the failing one reads clean again
        clock[0] += 5
        _older(store, 5)
        step("reading", False)
    assert _open(store) == {}


def test_a_look_left_for_later_is_stopped_as_any_test_ends(tmp_path, later):
    """Every test that drives the laptop's import job to its end after a failed read (B-1764's in
    tests/web/test_web_process.py too) leaves its 181 s look: tests/conftest.py stops each as the test ends
    (``stop_later_looks``), else it would open that test's database in whichever test runs then."""
    from tests.conftest import stop_later_looks

    process._clear_later(Store(tmp_path / "ap.db"))
    [timer] = later
    assert timer.name == "ap-coder-clear-later" and timer.is_alive()
    assert stop_later_looks() == 1
    timer.join(5)
    assert not timer.is_alive() and stop_later_looks() == 0
