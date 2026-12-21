"""The JD Edwards sync at the company's size against the stand-in AIS server (D-181): 30,000 suppliers and 600,000
vouchers (730 days at 25,000 invoices a month, one supplier with 20,000 of them). The first sync, the next night's
(only what changed, and the last weeks' vouchers), a whole read interrupted and resumed, and the week's whole read:
each timed, how long a tiny write elsewhere waited for the sync's write lock and each of the sync's transactions
measured, and the register compared with the stand-in's vouchers after each (the voided ones gone).

``python -m tests.erp.test_jde_sync_volume --suppliers 30000 --vouchers 600000`` prints the numbers; the test runs it
at that size (slow: a few minutes).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import itertools
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from ap_coder.coding.vendors import norm_invoice_number
from ap_coder.core.memory import vendor_key
from ap_coder.core.store import Store
from ap_coder.erp import jde_ais, jde_sync
from tests.fake_ais import PASSWORD, FakeAis, Generated

LONG_AGO = "2020-01-01"
BIG = 20_000  # the vouchers of the biggest supplier (the first supplier's)
_clock = time.perf_counter  # what Holds times with


def _suppliers(count: int) -> Generated:
    def make(i: int) -> dict[str, Any]:
        return {"an8": str(1_000_000 + i), "name": f"Supplier {i:05d} Ltd.", "tax_id": f"{100_000_000 + i}RT0001",
                "tax_id_2": "", "terms_code": "N30", "terms": "Net 30", "hold_code": "", "bank_transit": "",
                "bank_last4": "", "province": "ON", "currency": "CAD", "_changed": LONG_AGO}  # fmt: skip

    return Generated(count, make, lambda i: str(1_000_000 + i))


def _vouchers(count: int, suppliers: int, today: dt.date) -> Generated:
    def make(i: int) -> dict[str, Any]:
        who = 0 if i < BIG else 1 + i % (suppliers - 1)
        return {"key": f"00001-PV-{i:08d}-001", "document": str(i), "doc_type": "PV", "company": "00001",
                "an8": str(1_000_000 + who), "supplier_name": f"Supplier {who:05d} Ltd.",
                "invoice_number": f"INV-{i:07d}", "invoice_date": (today - dt.timedelta(days=i % 700)).isoformat(),
                "gross": 100.25 + i % 997, "open_amount": 0.0, "pay_status": "P", "batch": "1",
                "_changed": LONG_AGO}  # fmt: skip

    return Generated(count, make, lambda i: f"00001-PV-{i:08d}-001")


def _bills(rows: Any) -> set[tuple[str, str, float]]:
    return {(vendor_key(r["supplier_name"]), norm_invoice_number(r["invoice_number"]), round(float(r["gross"]), 2))
            for r in rows}  # fmt: skip


def _register(path: Path) -> set[tuple[str, str, float]]:
    # Closed here (N-254): "with sqlite3.connect()" only commits, leaving the connection for the garbage collector to
    # close later, on whichever thread it runs on, while the sync and the Prober work on the same database.
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return {(r[0], r[1], r[2]) for r in conn.execute("SELECT vendor_key, number_key, total FROM erp_invoices")}


class Prober:
    """A tiny write every 20 ms from another connection (an approval's): how long each waited for the write lock (its
    own commit not counted), the longest the sync held it."""

    def __init__(self, path: Path) -> None:
        self.path, self.waits = path, [0.0]
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> Prober:
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stopping.set()
        self.thread.join()

    def _run(self) -> None:
        conn = sqlite3.connect(self.path, timeout=120, isolation_level=None)
        while not self.stopping.is_set():
            began = time.perf_counter()
            conn.execute("BEGIN IMMEDIATE")
            self.waits.append(time.perf_counter() - began)
            conn.execute("INSERT INTO settings (key, value) VALUES ('probe', '1') ON CONFLICT(key) DO UPDATE SET "
                         "value = CAST(value AS INTEGER) + 1")  # fmt: skip
            conn.execute("COMMIT")
            time.sleep(0.02)
        conn.close()

    @property
    def longest(self) -> float:
        return max(self.waits)

    @property
    def p99(self) -> float:
        return sorted(self.waits)[int(len(self.waits) * 0.99)]


class Hold(NamedTuple):
    """One of the sync's transactions: how long it held the write lock, where it began, and what made it that long."""

    seconds: float
    where: str
    app: float  # of the seconds, those between its calls to the database: the app's own code (or a wait in it)
    rows: int  # the rows it wrote
    steps: int  # the steps SQLite took in it, in thousands (a table read from the top takes more as it grows)


class Holds:
    """Every transaction the sync held the write lock in, how long and where it began: from its BEGIN to when the
    call that commits or rolls it back returns (a slow commit in it; and the write-ahead log checkpoint SQLite may run
    at the end of a commit, the lock let go by then: a little more, never less), on the connections this thread opens
    to the database (not the Prober's); one never ended, to the end."""

    def __init__(self, path: Path) -> None:
        self.path, self.thread = str(path), threading.current_thread()
        self.connect = sqlite3.connect
        self.holds: list[Hold] = []
        self.open: list[_Timed] = []

    def __enter__(self) -> Holds:
        sqlite3.connect = self._connect  # type: ignore[assignment]
        return self

    def __exit__(self, *exc: Any) -> None:
        sqlite3.connect = self.connect  # type: ignore[assignment]
        for conn in self.open:  # (a connection left open in a transaction)
            conn.ended()

    @property
    def longest(self) -> float:
        return max((hold.seconds for hold in self.holds), default=0.0)

    def p99(self, of: str) -> Any:
        return sorted(getattr(hold, of) for hold in self.holds)[int(len(self.holds) * 0.99)] if self.holds else 0

    @property
    def most_rows(self) -> int:
        return max((hold.rows for hold in self.holds), default=0)

    @property
    def longest_at(self) -> str:
        return max(self.holds).where if self.holds else ""

    def _connect(self, database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if threading.current_thread() is not self.thread or str(database) != self.path:
            return self.connect(database, *args, **kwargs)
        conn = self.connect(database, *args, factory=_Timed, **kwargs)
        conn.holds = self
        self.open.append(conn)

        def traced(sql: str) -> None:
            if conn.began is None and sql.lstrip()[:5].upper() == "BEGIN":
                conn.began, conn.where = _clock(), _where()
                conn.inside, conn.steps, conn.written = 0.0, 0, conn.total_changes

        def stepped() -> int:
            conn.steps += 1
            return 0

        conn.set_trace_callback(traced)
        conn.set_progress_handler(stepped, 1_000)
        return conn


def _where() -> str:
    """The app's code that began a transaction (its file, line and function), past the store's."""
    frame = sys._getframe(2)
    while frame is not None:
        parts = Path(frame.f_code.co_filename).parts
        if "ap_coder" in parts and "store" not in parts:
            return f"{parts[-1]}:{frame.f_lineno} {frame.f_code.co_name}"
        frame = frame.f_back
    return "?"


class _Timed(sqlite3.Connection):
    """A connection of the sync's whose transactions ``Holds`` times: each ends when the call that ended it returns."""

    holds: Holds
    began: float | None = None
    where = ""
    inside = 0.0  # the seconds of the transaction in SQLite's calls (its work and the disk's)
    steps = written = 0

    def ended(self) -> None:
        if self.began is not None:
            took = _clock() - self.began
            rows = self.changes() - self.written
            self.holds.holds.append(Hold(took, self.where, max(took - self.inside, 0.0), rows, self.steps))
            self.began = None

    def changes(self) -> int:
        try:
            return self.total_changes
        except sqlite3.ProgrammingError:  # closed in a transaction: rolled back
            return self.written

    def _then(self, call: Any, *args: Any, **kwargs: Any) -> Any:
        called = _clock()
        try:
            return call(*args, **kwargs)
        finally:
            if self.began is not None:
                self.inside += _clock() - max(called, self.began)
            if self.began is not None and not self.in_transaction:
                self.ended()

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        return self._then(super().execute, *args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> Any:
        return self._then(super().executemany, *args, **kwargs)

    def executescript(self, *args: Any, **kwargs: Any) -> Any:
        return self._then(super().executescript, *args, **kwargs)

    def commit(self) -> None:
        self._then(super().commit)

    def rollback(self) -> None:
        self._then(super().rollback)

    def __exit__(self, *exc: Any) -> Any:
        return self._then(super().__exit__, *exc)

    def close(self) -> None:
        try:
            super().close()
        finally:
            self.ended()  # (closed in a transaction: rolled back)


def _timed(store: Store, label: str, out: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    with Prober(store.path) as probe, Holds(store.path) as holds:
        began = time.perf_counter()
        report = jde_sync.sync(store, **kwargs)
        took = time.perf_counter() - began
    reads = {p: r.get("read", 0) for p, r in report["parts"].items()}
    out[label] = {"seconds": round(took, 1), "longest_write_wait": round(probe.longest, 3),
                  "p99_write_wait": round(probe.p99, 3), "p99_hold": round(holds.p99("seconds"), 3),
                  "longest_hold": round(holds.longest, 3), "longest_hold_at": holds.longest_at,
                  "p99_app": round(holds.p99("app"), 3), "p99_steps": holds.p99("steps"),
                  "most_rows": holds.most_rows, "transactions": len(holds.holds), "read": reads,
                  "ok": report["ok"], "errors": report["errors"]}  # fmt: skip
    return report


# The sync's own transactions kept short (B-3170, B-3712): the app's own time in nearly every one well under a second
# (its p99 0.01 s here: a wait or slow code in each page's write breaks it), and the work it gives SQLite counted, the
# rows written and SQLite's own steps: a page of vouchers takes 79,000 with 600,000 kept as with 40,000 (the p99 is at
# most 307,000, a page of suppliers beside the 30,000 kept). How long the disk took over that work is the machine's:
# 1.08 s at the p99 on a hosted Windows one on 17 December 2026 (B-4350). So the p99 of the whole transaction is held
# to 3 s, not to 1: a wait inside a call to the database in every page (a function SQLite calls, rows made as they are
# written) is neither the app's own time nor steps, and nothing else would see it. The longest whole transaction is
# held to 10 s all the same: one may stall (3.7 s once, a hosted Windows machine), and a read written in one
# transaction took 50 s at this size (D-181; its pages' size: B-1918's test). Another writer's wait (the Prober's) is
# printed, not held to a limit: SQLite's busy handler, trying again after 1, 2, 5, 10 ms... then every 100 ms, misses
# the moments between the sync's short transactions, so the wait follows its schedule and the machine's speed, not how
# long the sync holds the lock.
LIMITS = {"p99_app": 1.0, "p99_hold": 3.0, "longest_hold": 10.0, "most_rows": 10_000, "p99_steps": 1_000}


def _too_long(numbers: dict[str, Any]) -> list[str]:
    """What of a sync's holds (``_timed``'s numbers) is past its limit: nothing when its writes are kept short."""
    where = numbers["longest_hold_at"]
    return [f"{name} {numbers[name]}, over {limit} (the longest at {where})"
            for name, limit in LIMITS.items() if numbers[name] >= limit]  # fmt: skip


def volume(folder: Path, suppliers: int = 30_000, vouchers: int = 600_000) -> dict[str, Any]:
    """The four syncs at this size; what each took and read, and whether the register held the stand-in's vouchers."""
    import os

    os.environ[jde_ais.PASSWORD_ENV] = PASSWORD
    jde_ais.RETRY_PAUSE = 0
    today = dt.date.today()
    out: dict[str, Any] = {"suppliers": suppliers, "vouchers": vouchers}
    store = Store(folder / "ap_coder.db")
    with FakeAis() as ais:
        ais.data["suppliers"] = _suppliers(suppliers)
        ais.data["vouchers"] = made = _vouchers(vouchers, suppliers, today)
        store.set_setting(jde_ais.SETTING_KEY, ais.settings(timeout=60).to_json())
        report = _timed(store, "first", out)
        assert report["ok"], report["errors"]
        assert len(store.master_vendor_ids()) == suppliers
        expected = _bills(made)
        out["first"]["register_right"] = _register(store.path) == expected

        # The next night: 50 suppliers changed, 1,000 vouchers entered, 30 of this month's voided and 20 older ones.
        night = jde_sync._now() + dt.timedelta(days=1)
        jde_sync._now = lambda: night  # type: ignore[assignment]
        changed = (today + dt.timedelta(days=1)).isoformat()
        for i in range(0, 50 * 7, 7):
            ais.data["suppliers"].change(i, changed, hold_code="Y")
        for n in range(vouchers, vouchers + 1_000):
            ais.data["vouchers"].add(changed, key=f"00001-PV-{n:08d}-001", document=str(n), invoice_number=f"NEW-{n}",
                                     invoice_date=changed)  # fmt: skip
        recent = [i for i in range(BIG, vouchers) if i % 700 < 20][:30]
        older = [i for i in range(BIG, vouchers) if i % 700 > 400][:20]
        old_bills = _bills(made.row(i) for i in older)
        made.gone |= set(recent) | set(older)
        report = _timed(store, "next_night", out)
        assert report["ok"], report["errors"]
        out["next_night"]["register_right"] = _register(store.path) == _bills(made) | old_bills  # older: weekly
        out["next_night"]["removed"] = report["parts"]["vouchers"]["removed"]

        # The week's whole read, stopped by AIS down half way through the vouchers (page 600 of 1,200), then resumed.
        half = vouchers // 1_000
        ais.script("vouchers", *([None] * half), 503, 503, 503)
        report = _timed(store, "full_interrupted", out, full=True)
        assert set(report["errors"]) == {"vouchers"}, report["errors"]
        asked = len(ais.orchestration_calls("vouchers"))
        report = _timed(store, "full_resumed", out)
        assert report["ok"] and report["parts"]["vouchers"]["resumed"], report
        out["full_resumed"]["voucher_pages"] = len(ais.orchestration_calls("vouchers")) - asked
        out["full_resumed"]["voucher_pages_before"] = half
        out["full_resumed"]["register_right"] = _register(store.path) == _bills(made)
        out["full_resumed"]["removed"] = report["parts"]["vouchers"]["removed"]
    return out


@pytest.fixture
def folder():
    made = Path(tempfile.mkdtemp(prefix="jde-volume-"))
    yield made
    shutil.rmtree(made, ignore_errors=True)


def test_a_hold_lasts_to_the_end_of_its_commit(folder):
    """A commit that waits (here for a reader of a database without the write-ahead log to finish) holds the lock all
    that time: the hold is from the BEGIN to when the commit returns, not to when its COMMIT starts (B-3708)."""
    path = folder / "held.db"
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE t (v)")
        conn.commit()
    reader = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM t").fetchall()  # its shared lock: the commit below waits for it to go
    with Holds(path) as holds:
        conn = sqlite3.connect(path, timeout=10)
        conn.execute("INSERT INTO t VALUES (1)")
        ends = threading.Timer(0.4, reader.execute, ["COMMIT"])
        ends.start()
        conn.commit()
        ends.join()
        conn.close()
    reader.close()
    assert len(holds.holds) == 1 and holds.holds[0][0] >= 0.35, holds.holds


def _small_sync(folder: Path, monkeypatch: Any, slow: Any, disk: float = 0.0, late: Any = None) -> dict[str, Any]:
    """``_timed``'s numbers of one first sync of 200 suppliers and 3,000 vouchers, 10 vouchers a transaction (over 300
    of them: their p99 is not their longest), each write of a page taking ``slow(part)`` seconds more, and
    each commit ``disk``, by the clock Holds reads (no real wait: the test stays quick; ``late``: its seconds more)."""
    monkeypatch.setenv(jde_ais.PASSWORD_ENV, PASSWORD)
    monkeypatch.setattr(jde_ais, "RETRY_PAUSE", 0)
    monkeypatch.setattr(jde_sync, "VOUCHERS_A_WRITE", 10)
    late = late or [0.0]
    monkeypatch.setattr(sys.modules[__name__], "_clock", lambda: time.perf_counter() + late[0])
    for part, write in list(jde_sync.WRITE.items()):

        def slower(*args: Any, write: Any = write, part: str = part) -> Any:
            done = write(*args)
            late[0] += slow(part)  # in the page's transaction, its rows written
            return done

        monkeypatch.setitem(jde_sync.WRITE, part, slower)

    def commit(self: _Timed) -> None:
        def committed() -> None:
            sqlite3.Connection.commit(self)
            late[0] += disk if self.began is not None else 0.0

        self._then(committed)

    monkeypatch.setattr(_Timed, "commit", commit)
    store, out = Store(folder / "ap_coder.db"), {}
    with FakeAis() as ais:
        ais.data["suppliers"] = _suppliers(200)
        ais.data["vouchers"] = _vouchers(3_000, 200, dt.date.today())
        store.set_setting(jde_ais.SETTING_KEY, ais.settings(timeout=60).to_json())
        report = _timed(store, "first", out)
    assert report["ok"], report["errors"]
    return out["first"]


def test_slow_writes_on_every_page_break_the_p99_hold_limit(folder, monkeypatch):
    """B-3170's slow write (B-3712): 3.5 s more in every page's write is past the p99's limits (the longest's not)."""
    found = _small_sync(folder, monkeypatch, lambda part: 3.5)
    assert [b.split()[0] for b in _too_long(found)] == ["p99_app", "p99_hold"], found


def test_a_wait_inside_the_databases_call_on_every_page_breaks_the_p99_hold_limit(folder, monkeypatch):
    """Rows that wait as they are written (3.5 s, by the clock Holds reads) are inside SQLite's call: not the app's own
    time, no step more and no row to speak of, so the whole transaction's p99 is what shows them (B-4350)."""
    write, late = jde_sync.WRITE["vouchers"], [0.0]

    def waits(store: Store, *args: Any) -> Any:
        def rows() -> Any:
            late[0] += 3.5
            yield ("waited", "1")

        done = write(store, *args)
        with store._conn() as conn:
            conn.executemany("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", rows())
        return done

    monkeypatch.setitem(jde_sync.WRITE, "vouchers", waits)
    found = _small_sync(folder, monkeypatch, lambda part: 0.0, late=late)
    assert [b.split()[0] for b in _too_long(found)] == ["p99_hold"], found


def test_a_slow_disk_breaks_no_hold_limit(folder, monkeypatch):
    """B-4350: every commit 1.5 s late, as a slow disk makes them (a hosted Windows machine's transactions took 1.08 s
    at the p99 on 17 December 2026, over the limit of a second then): not the sync's doing, so within the limits."""
    found = _small_sync(folder, monkeypatch, lambda part: 0.0, disk=1.5)
    assert found["p99_hold"] >= 1.5 and not _too_long(found), found


def test_a_table_read_whole_in_every_page_breaks_the_step_limit(folder, monkeypatch):
    """A page's write that reads a table of 600,000 rows from the top, however quick the machine is at it."""
    pages = [0]
    write = jde_sync.WRITE["vouchers"]

    def whole(store: Store, *args: Any) -> Any:
        done = write(store, *args)
        pages[0] += 1
        if pages[0] <= 10:  # (of some 300: enough for the p99, the test stays quick)
            with store._conn() as conn:
                conn.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 600000) "
                             "SELECT COUNT(*) FROM n").fetchone()  # fmt: skip
        return done

    monkeypatch.setitem(jde_sync.WRITE, "vouchers", whole)
    found = _small_sync(folder, monkeypatch, lambda part: 0.0)
    assert [b.split()[0] for b in _too_long(found)] == ["p99_steps"], found


def test_one_stall_breaks_no_hold_limit(folder, monkeypatch):
    """One transaction 3.7 s long (a hosted machine stalled once), every other short: within both limits."""
    stalls = [3.7]
    found = _small_sync(folder, monkeypatch, lambda part: stalls.pop() if part == "vouchers" and stalls else 0.0)
    assert found["longest_hold"] >= 3.7 and not _too_long(found), found


def test_a_read_written_in_one_transaction_breaks_the_longest_hold_limit(folder, monkeypatch):
    """The vouchers' pages written as one transaction (tens of seconds at the company's size: here 300 writes of 0.05
    s) are past the longest's limit, and its place is said."""
    sync_part = jde_sync._sync_part

    def whole(store: Store, client: Any, part: str, *args: Any, **kwargs: Any) -> Any:
        if part != "vouchers":
            return sync_part(store, client, part, *args, **kwargs)
        with store.transaction():
            return sync_part(store, client, part, *args, **kwargs)

    monkeypatch.setattr(jde_sync, "_sync_part", whole)
    found = _small_sync(folder, monkeypatch, lambda part: 0.05 if part == "vouchers" else 0.0)
    assert any(b.startswith("longest_hold") and "_vouchers" in b for b in _too_long(found)), found


def test_another_writers_wait_beside_short_transactions_is_sqlites_retry_schedule(folder):
    """Why the Prober's waits are printed, not held to a limit (B-3712): beside transactions of a few milliseconds
    that follow each other closely, another writer waits up to all the time they go on, each wait one of the busy
    handler's running totals (1, 2, 5, 10, 15, 20, 25, 25, 25, 50, 50, then 100 ms each; Windows sleeps coarser)."""
    path = folder / "busy.db"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    holds = []
    with Prober(path) as probe:
        until = time.perf_counter() + 1.0
        while time.perf_counter() < until:
            began = time.perf_counter()
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO settings VALUES ('sync', '1') ON CONFLICT(key) DO UPDATE SET value = value + 1")
            time.sleep(0.005)  # (a write of a few milliseconds, the moment between two far shorter)
            conn.execute("COMMIT")
            holds.append(time.perf_counter() - began)
    conn.close()
    assert probe.longest >= 0.5 and probe.longest > 5 * max(holds), (probe.waits, max(holds))
    if sys.platform != "win32":
        totals = [s / 1000 for s in itertools.accumulate([1, 2, 5, 10, 15, 20, 25, 25, 25, 50, 50] + [100] * 20)]
        for wait in (w for w in probe.waits if w > 0.02):
            assert any(0 <= wait - t < 0.05 for t in totals), (wait, probe.waits)


def test_the_sync_at_the_companys_size(folder, monkeypatch):
    monkeypatch.setattr(jde_sync, "_now", jde_sync._now)  # (put back after the harness moves to the next night)
    monkeypatch.setattr(jde_ais, "RETRY_PAUSE", jde_ais.RETRY_PAUSE)
    found = volume(folder)
    print(found)
    for run in ("first", "next_night", "full_resumed"):
        assert found[run]["register_right"], (run, found)
    for run in ("first", "next_night", "full_interrupted", "full_resumed"):
        assert not _too_long(found[run]), (run, _too_long(found[run]), found)
    night = found["next_night"]
    assert night["read"]["suppliers"] == 50 and night["removed"] == 30
    assert night["read"]["vouchers"] < 40_000  # 1,000 new and the last 31 days' (~26,500), not 600,000
    assert found["full_resumed"]["removed"] == 20 and found["full_resumed"]["voucher_pages"] < 700


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--suppliers", type=int, default=30_000)
    p.add_argument("--vouchers", type=int, default=600_000)
    a = p.parse_args()
    where = Path(tempfile.mkdtemp(prefix="jde-volume-"))
    try:
        for key, value in volume(where, a.suppliers, a.vouchers).items():
            print(f"{key}: {value}")
    finally:
        shutil.rmtree(where, ignore_errors=True)
