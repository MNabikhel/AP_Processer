"""The problems log's JD Edwards kinds (ap_coder/erp/jde_sync.py, core/problems.py): the nightly sync that did not
finish (``jde_sync``), the vouchers the queue could not send (``jde_queue``) and the background loop that stopped
(``jde_background``), recorded where they go wrong and cleared where the same work goes right, each shown only while
its step of the API is on (``jde_ais``'s ``applies_while``). Everything else is as before: each "as before" runs the
same look twice, once with the problems log doing nothing (the code as it was without it), and compares."""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import types

import pytest

from ap_coder.core import import_lock, problems
from ap_coder.core.store import Store
from ap_coder.erp import jde_ais, jde_post, jde_sync
from tests.erp.test_jde import ON, QC
from tests.erp.test_jde_post import batch_of
from tests.fake_ais import PASSWORD, FakeAis

NIGHT = dt.datetime(2026, 10, 25, 3, 0)
# The problems log doing nothing: the JD Edwards work as it was before it recorded anything.
NOTHING = types.SimpleNamespace(went_wrong=lambda *args, **kwargs: None, works_again=lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(jde_ais, "RETRY_PAUSE", 0)
    monkeypatch.setenv(jde_ais.PASSWORD_ENV, PASSWORD)
    jde_sync.forget_cache()
    yield
    jde_sync.forget_cache()


@pytest.fixture
def clock(monkeypatch):
    """The sync's clock, moved by the test: [now]."""
    now = [NIGHT]
    monkeypatch.setattr(jde_sync, "_now", lambda: now[0])
    return now


@pytest.fixture
def ais():
    with FakeAis() as fake:
        yield fake


def connect(store: Store, fake: FakeAis, **changes) -> None:
    store.set_setting(jde_ais.SETTING_KEY, fake.settings(**changes).to_json())


def new_store(folder) -> Store:
    folder.mkdir(parents=True, exist_ok=True)
    return Store(folder / "ap_coder.db")


def recorded(store: Store) -> dict[str, tuple[int, int]]:
    """What the problems log holds open: {kind: (times, n)} (shown or not)."""
    return {p["kind"]: (p["times"], p["n"]) for p in store.open_problems()}


def said(caplog) -> list[tuple[str, str, str]]:
    """What the JD Edwards work wrote in the log: (level, line, the exception's class)."""
    return [(r.levelname, r.getMessage(), r.exc_info[0].__name__ if r.exc_info else "")
            for r in caplog.records if r.name.startswith("ap_coder.erp")]  # fmt: skip


def masked(found, store: Store):
    """``found`` with the store's folder (in a lock file's name, say) said as <folder>: one look's on two stores."""
    folder = json.dumps(str(store.path.parent))[1:-1]
    return json.loads(json.dumps(found, default=str).replace(folder, "<folder>"))


def twice(tmp_path, monkeypatch, caplog, ais, look, **steps) -> tuple[dict, dict, Store]:
    """``look(store)`` on a store of its own with the problems log doing nothing, then on another with it as built:
    (what each did, the second store). What it did: its answer, the sync's saved state, whether the nightly sync is
    still due, the log, the events and the calls to JD Edwards."""
    out = []
    for name in ("before", "after"):
        with monkeypatch.context() as m:
            if name == "before":
                m.setattr(jde_sync, "problems", NOTHING, raising=False)
            store = new_store(tmp_path / name)
            connect(store, ais, **steps)
            calls = len(ais.calls)
            caplog.clear()
            with caplog.at_level(logging.DEBUG):
                answer = look(store)
            out.append(masked({"answer": answer, "state": jde_sync.state(store), "due": jde_sync.due(store, NIGHT),
                               "said": said(caplog), "calls": ais.calls[calls:],
                               "events": [(e["action"], e["actor"], e["detail"]) for e in store.events()]},
                              store))  # fmt: skip
    return out[0], out[1], store


# --- The nightly sync -------------------------------------------------------------------------------------------------


def test_a_nightly_sync_that_could_not_connect_is_recorded_and_everything_else_is_as_before(
        tmp_path, monkeypatch, caplog, ais, clock):  # fmt: skip
    """The client can't be made (AIS refused the user, here): the sync's state, ``due()``, the log line and what is
    sent are as before; only the problems log has the nightly sync, with no word of the error."""

    def refused(store, **kwargs):
        raise jde_ais.AisError(jde_ais.AUTH, f"AIS refused the JDE user {jde_ais.load(store).username}")

    monkeypatch.setattr(jde_ais, "client", refused)
    before, after, store = twice(tmp_path, monkeypatch, caplog, ais, lambda s: jde_sync.tick(s, NIGHT))
    assert after == before and before["due"] and before["calls"] == []
    assert [line for _, line, _ in before["said"]] == [f"the nightly JD Edwards sync did not run: AIS refused the "
                                                       f"JDE user {jde_ais.load(store).username}"]  # fmt: skip
    assert recorded(store) == {"jde_sync": (1, 0)}
    assert [i["kind"] for i in problems.shown(store)] == ["jde_sync"]


def test_a_nightly_sync_whose_lock_file_cannot_be_opened_is_recorded_as_before_otherwise(
        tmp_path, monkeypatch, caplog, ais, clock):  # fmt: skip
    def refused(path):
        raise import_lock.Unlocked(path, PermissionError(13, "Permission denied"))

    monkeypatch.setattr(import_lock, "_try", refused)
    before, after, store = twice(tmp_path, monkeypatch, caplog, ais, lambda s: jde_sync.tick(s, NIGHT))
    assert after == before and before["answer"][0].startswith("sync not run: ") and before["due"]
    assert recorded(store) == {"jde_sync": (1, 0)}


def test_a_nightly_sync_another_load_holds_off_is_not_recorded_and_is_as_before(tmp_path, monkeypatch, caplog, ais,
                                                                                clock):  # fmt: skip
    """Another load of JD Edwards' files under way is normal: the sync waits for the next look, nothing recorded."""

    def tick_while_another_loads(store: Store) -> list[str]:
        holding, done, ran = threading.Event(), threading.Event(), []

        def other() -> None:
            with import_lock.held(store.path, "Pat Lee"):
                holding.set()
                done.wait(60)

        thread = threading.Thread(target=other)
        thread.start()
        try:
            assert holding.wait(10)
            ran = jde_sync.tick(store, NIGHT)
        finally:
            done.set()
            thread.join()
        return ran

    before, after, store = twice(tmp_path, monkeypatch, caplog, ais, tick_while_another_loads)

    def untimed(found: dict) -> dict:  # (the other load's own "since when")
        return {**found, "said": [(level, line.split(" since ")[0], exc) for level, line, exc in found["said"]]}

    assert untimed(after) == untimed(before) and before["said"]
    assert before["answer"] == ["sync not run: another load of JD Edwards' files is under way"]
    assert recorded(store) == {}


def test_a_sync_that_did_not_finish_is_recorded_and_the_next_that_did_clears_it_nightly_or_sync_now(
        tmp_path, monkeypatch, caplog, ais, clock):  # fmt: skip
    def busy_for_the_accounts(store: Store) -> list[str]:  # (the sync saves a report that is not ok)
        ais.script("gl_accounts", 503, 503, 503)
        return jde_sync.tick(store, NIGHT)

    before, after, store = twice(tmp_path, monkeypatch, caplog, ais, busy_for_the_accounts)
    assert after == before and before["answer"] == ["sync failed"] and not before["state"]["report"]["ok"]
    assert recorded(store) == {"jde_sync": (1, 0)}
    clock[0] = NIGHT + dt.timedelta(hours=1)  # the next look the nightly sync is due at
    assert jde_sync.tick(store, clock[0]) == ["synced"]
    assert recorded(store) == {} and problems.shown(store) == []
    ais.script("gl_accounts", 503, 503, 503)
    assert not jde_sync.sync(store, actor="jane")["ok"]  # as Settings' Sync now runs it
    assert recorded(store) == {"jde_sync": (1, 0)}
    assert jde_sync.sync(store, actor="jane")["ok"]
    assert recorded(store) == {}


def test_a_sync_of_some_parts_that_went_well_leaves_the_nightly_syncs_entry(tmp_path, ais, clock):
    """``jde sync --only suppliers`` that went well says nothing of the parts it did not read: the entry of the
    nightly sync whose accounts failed stays until a whole sync goes well."""
    store = new_store(tmp_path)
    connect(store, ais)
    ais.script("gl_accounts", 503, 503, 503)
    assert jde_sync.tick(store, NIGHT) == ["sync failed"] and recorded(store) == {"jde_sync": (1, 0)}
    assert jde_sync.sync(store, parts=("suppliers",), actor="jane")["ok"]
    assert recorded(store) == {"jde_sync": (1, 0)}
    assert jde_sync.sync(store, actor="jane")["ok"]
    assert recorded(store) == {}


def test_a_sync_that_finds_another_under_way_records_nothing_and_saves_nothing_as_before(
        tmp_path, monkeypatch, caplog, ais, clock):  # fmt: skip
    def while_another_syncs(store: Store) -> dict:
        assert store.take_lease(jde_sync.LEASE, "another computer", jde_sync.LEASE_SECONDS)
        return jde_sync.sync(store, actor="jane")

    before, after, store = twice(tmp_path, monkeypatch, caplog, ais, while_another_syncs)
    assert after == before and before["state"] == {} and not before["answer"]["ok"]
    assert recorded(store) == {}


# --- The voucher queue ------------------------------------------------------------------------------------------------


def queued_two(folder, ais) -> tuple[Store, int]:
    """Two vouchers in the queue, due now (JD Edwards was busy when they were sent); the nightly sync off."""
    folder.mkdir(parents=True, exist_ok=True)
    store, batch = batch_of(folder, ais, ON, QC)
    connect(store, ais, step1=False)
    jde_post.dry_run(store, batch)
    ais.script("voucher_create", 503, 503, 503)
    assert jde_post.post(store, batch)["queued"] == 2
    with store._conn() as conn:
        conn.execute("UPDATE jde_postings SET next_try = '2000-01-01T00:00:00'")
    return store, batch


def unbuildable(monkeypatch) -> None:
    """Their batch can't be made (``payloads`` refuses it): the queue skips each of its vouchers."""

    def refused(store, batch):
        raise ValueError("the batch's file was changed")

    monkeypatch.setattr(jde_post, "payloads", refused)


def test_vouchers_the_queue_skipped_are_recorded_with_their_number_their_rows_as_before_and_a_run_sending_them_clears(
        tmp_path, monkeypatch, caplog, ais):  # fmt: skip
    looks = []
    for name in ("before", "after"):
        with monkeypatch.context() as m:
            if name == "before":
                m.setattr(jde_sync, "problems", NOTHING, raising=False)
            store, batch = queued_two(tmp_path / name, ais)
            rows = jde_post.postings(store, batch)
            unbuildable(m)
            calls = len(ais.calls)
            caplog.clear()
            done = jde_sync.tick(store)
            looks.append((done, said(caplog), ais.calls[calls:]))
            assert jde_post.postings(store, batch) == rows  # every posting row as it was
    assert looks[1] == looks[0] and looks[0][0] == ["queue: 0 posted"] and looks[0][2] == []
    assert recorded(store) == {"jde_queue": (1, 2)}
    assert problems.shown(store) == []  # (shown from the second run in a row that skipped any)
    assert jde_sync.tick(store) == ["queue: 2 posted"]  # the batch made again: both sent, none skipped
    assert recorded(store) == {}


def test_vouchers_of_a_supplier_on_hold_are_shown_from_the_second_run_and_exports_says_why(
        tmp_path, monkeypatch, ais):  # fmt: skip
    """A supplier JD Edwards holds: the queue skips its vouchers at each run until the hold is lifted. The entry is
    shown from the second run that skipped them, and the message beside each voucher on Exports says why (the
    entry's words send a person there)."""
    clock = [1000.0]
    monkeypatch.setattr(problems, "_clock", lambda: clock[0])
    store, batch = queued_two(tmp_path, ais)
    with store._conn() as conn:  # (the nightly supplier sync: 4001 has hold code H in JD Edwards now)
        conn.execute("UPDATE vendors SET erp_hold = 'H' WHERE erp_id = '4001' AND in_master = 1")
    for run in (1, 2):
        assert jde_sync.tick(store) == ["queue: 0 posted"]
        assert recorded(store) == {"jde_queue": (run, 2)}
        with store._conn() as conn:  # (due again: the next look, five minutes later)
            conn.execute("UPDATE jde_postings SET next_try = '2000-01-01T00:00:00'")
        clock[0] += 300
        if run == 1:
            assert problems.shown(store) == []
    (item,) = problems.shown(store)
    assert item["title"] == "2 vouchers waiting for JD Edwards could not be sent."
    assert "supplier on hold in JD Edwards" in item["todo"]
    assert all("on hold in JD Edwards" in r["error"] for r in jde_post.status_rows(store, batch))
    with store._conn() as conn:
        conn.execute("UPDATE vendors SET erp_hold = '' WHERE erp_id = '4001'")
    assert jde_sync.tick(store) == ["queue: 2 posted"] and recorded(store) == {}


def test_a_queue_run_that_could_not_reach_jd_edwards_leaves_the_vouchers_entry(tmp_path, monkeypatch, ais):
    """Vouchers of a supplier on hold, shown; then a run that can't reach JD Edwards sends none and never looks at the
    hold: the entry stays as it was (nothing skipped, nothing sent). Once JD Edwards answers and the hold is lifted, a
    run sending them clears it."""
    clock = [1000.0]
    monkeypatch.setattr(problems, "_clock", lambda: clock[0])
    store, batch = queued_two(tmp_path, ais)
    with store._conn() as conn:
        conn.execute("UPDATE vendors SET erp_hold = 'H' WHERE erp_id = '4001' AND in_master = 1")

    def due_again() -> None:
        with store._conn() as conn:
            conn.execute("UPDATE jde_postings SET next_try = '2000-01-01T00:00:00'")
        clock[0] += 300

    for _run in (1, 2):
        jde_sync.tick(store)
        due_again()
    assert [p["kind"] for p in problems.shown(store)] == ["jde_queue"]
    with monkeypatch.context() as m:
        m.setattr(jde_post, "_client", lambda store: (None, "JD Edwards could not be reached"))
        assert jde_sync.tick(store) == ["queue: 0 posted"]
    assert len(jde_post.waiting(store)) == 2 and recorded(store) == {"jde_queue": (2, 2)}
    assert [p["kind"] for p in problems.shown(store)] == ["jde_queue"]
    due_again()
    with store._conn() as conn:
        conn.execute("UPDATE vendors SET erp_hold = '' WHERE erp_id = '4001'")
    assert jde_sync.tick(store) == ["queue: 2 posted"] and recorded(store) == {}


def test_the_vouchers_entry_stays_while_they_wait_and_goes_at_a_look_with_nothing_waiting(tmp_path, monkeypatch, ais):
    store, batch = queued_two(tmp_path, ais)
    with monkeypatch.context() as m:
        unbuildable(m)
        jde_sync.tick(store)
    assert recorded(store) == {"jde_queue": (1, 2)}
    with store._conn() as conn:  # not due again yet: the look sends nothing, and they still wait
        conn.execute("UPDATE jde_postings SET next_try = '2999-01-01T00:00:00'")
    assert jde_sync.tick(store) == [] and recorded(store) == {"jde_queue": (1, 2)}
    assert jde_post.retry_queue(store)["posted"] == 2  # sent by a person (Exports' Try again now)
    assert jde_post.waiting(store) == [] and recorded(store) == {"jde_queue": (1, 2)}
    assert jde_sync.tick(store) == [] and recorded(store) == {}  # the next look: nothing waiting


# --- The background loop ----------------------------------------------------------------------------------------------


def one_look(store: Store, tick) -> None:
    """``Background._run`` for one look, ``tick`` its work, on this thread."""

    def once() -> Store:
        loop.stopping.set()  # (the look under way is the last)
        return store

    loop = jde_sync.Background(once, every=0)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(jde_sync, "tick", lambda store, now=None: tick(store))
        loop._run()


def broken(store):
    raise RuntimeError("the database disk image is malformed")


def test_the_background_loop_that_stopped_is_recorded_logged_as_before_and_cleared_by_the_next_look_that_returns(
        tmp_path, monkeypatch, caplog, ais):  # fmt: skip
    before, after, store = twice(tmp_path, monkeypatch, caplog, ais, lambda s: one_look(s, broken))
    assert after == before
    assert before["said"] == [["WARNING", "the JD Edwards background work failed", "RuntimeError"]]
    assert recorded(store) == {"jde_background": (1, 0)}
    one_look(store, lambda s: ["queue: 0 posted"])
    assert recorded(store) == {}


def test_the_background_loop_records_nothing_while_a_backup_is_being_restored(tmp_path, monkeypatch, ais):
    store = new_store(tmp_path)
    connect(store, ais)
    monkeypatch.setattr(Store, "restoring", lambda self: True)
    one_look(store, broken)  # (not even run: the loop waits for the restore)
    assert recorded(store) == {}


def test_a_look_that_could_not_even_get_its_store_is_logged_as_before_and_the_loop_goes_on(tmp_path, caplog):
    """No store to record it in: the log says so, as it always did, and nothing else is raised (the loop's next look
    comes as before)."""
    looks = []

    def no_store():
        looks.append(1)
        if len(looks) == 2:
            loop.stopping.set()
        raise RuntimeError("unable to open database file")

    loop = jde_sync.Background(no_store, every=0)
    with caplog.at_level(logging.WARNING):
        loop._run()
    assert (
        len(looks) == 2 and said(caplog) == [("WARNING", "the JD Edwards background work failed", "RuntimeError")] * 2
    )


# --- Shown only while its step is on ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("step1", "step2", "kinds"), [
    (True, True, ["jde_background", "jde_queue", "jde_sync"]),
    (True, False, ["jde_background", "jde_sync"]),
    (False, True, ["jde_background", "jde_queue"]),
    (False, False, []),
])  # fmt: skip
def test_each_jde_kind_is_shown_only_while_its_step_of_the_api_is_on(tmp_path, ais, step1, step2, kinds):
    """``jde_sync`` while step 1 (reading) is on, ``jde_queue`` while step 2 (vouchers) is, ``jde_background`` while
    either is: read from the saved setting, as Settings → JD Edwards E1 → API connection saves it."""
    store = new_store(tmp_path)
    for kind in ("jde_sync", "jde_queue", "jde_background"):
        store.note_problem(kind, times=problems.KINDS[kind].after, n=1)
    connect(store, ais, step1=step1, step2=step2)
    assert sorted(i["kind"] for i in problems.shown(store)) == kinds
    assert problems.summary(store)["kinds"] == kinds
    connect(store, ais)  # switched on again: shown again, nothing was cleared
    assert {i["kind"] for i in problems.shown(store)} == {"jde_sync", "jde_queue", "jde_background"}


# --- Nothing clears what did not really run ---------------------------------------------------------------------------


def test_an_entry_stays_at_a_look_or_a_sync_that_did_not_really_run(tmp_path, monkeypatch, ais, clock):
    """Each entry is cleared only by the same work done: not by a look before the sync hour, with the vouchers' step
    off, while another load holds the lock, nor by a sync refused or cut short by another sync."""
    store = new_store(tmp_path / "open")
    connect(store, ais, step2=False)
    for kind in ("jde_sync", "jde_queue"):
        problems.went_wrong(store, kind, 1)
    assert jde_sync.tick(store, NIGHT.replace(hour=1)) == []  # (before the sync hour; step 2 off)
    holding, done = threading.Event(), threading.Event()

    def other() -> None:  # (another load of JD Edwards' files, on a thread of its own as it would be)
        with import_lock.held(store.path, "Pat Lee"):
            holding.set()
            done.wait(60)

    thread = threading.Thread(target=other)
    thread.start()
    try:
        assert holding.wait(10)
        assert jde_sync.tick(store, NIGHT) == ["sync not run: another load of JD Edwards' files is under way"]
    finally:
        done.set()
        thread.join()
    assert store.take_lease(jde_sync.LEASE, "another computer", jde_sync.LEASE_SECONDS)
    assert not jde_sync.sync(store, actor="jane")["ok"]  # (refused: another sync under way)
    assert recorded(store) == {"jde_sync": (1, 1), "jde_queue": (1, 1)}

    def taken_over(*args, **kwargs):
        raise jde_sync._LeaseLost("another sync took over")

    lost = new_store(tmp_path / "lost")
    connect(lost, ais)
    monkeypatch.setattr(jde_sync, "_sync_part", taken_over)
    assert not jde_sync.sync(lost, actor="jane")["ok"]  # (the sync that took over says how it went)
    assert recorded(lost) == {}
