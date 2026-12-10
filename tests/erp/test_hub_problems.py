"""The finance hub feed in the problems log (``core/problems.py``, kind ``finance_hub``): a run that failed is
recorded (``_record``: the schedule, ``hub export``, Run now; ``HubSchedule._run``'s own ``except``), an ok one
clears it, a dry run records nothing, and it is shown only while the feed runs on a schedule. The hub's last run, its
event and its due time are as they were with the problems log switched off, which is what the code did before it
was there: the problems log only records."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing

import pytest

from ap_coder.core import problems
from ap_coder.core.store import Store
from ap_coder.erp.hub import run
from ap_coder.erp.hub.landing import CSV, MemoryDestination
from ap_coder.erp.hub.run import HubConfig, export


@pytest.fixture(autouse=True)
def fresh_memory():
    """Each test starts with this process's memory of the problems log empty."""
    problems._MARKS.clear()
    yield
    problems._MARKS.clear()


def _store(tmp_path, name: str = "data") -> Store:
    return Store(tmp_path / name / "ap_coder.db")


def _open(store: Store) -> set[str]:
    with closing(sqlite3.connect(store.path)) as conn:
        return {r[0] for r in conn.execute("SELECT kind FROM problems WHERE cleared_at = ''")}


def _switched_off(monkeypatch) -> None:
    """The problems log switched off: the code as it was before it records anything."""
    monkeypatch.setattr(problems, "went_wrong", lambda *a, **k: None)
    monkeypatch.setattr(problems, "works_again", lambda *a, **k: None)


def _unreachable(tmp_path) -> HubConfig:
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    return HubConfig(enabled=True, format=CSV, every_hours=4, folder=str(blocker / "share"))


def _scheduled(store: Store, every: int = 4) -> None:
    run.save_config(store, HubConfig(enabled=True, format=CSV, every_hours=every, folder="unused"), actor="Jane")


def _runs(tmp_path, name: str) -> tuple[Store, list]:
    """A failed run, an ok one, then a failed one again: what the hub kept of each (its last run, its events, whether
    a run is due), its times left out."""
    store = _store(tmp_path, name)
    _scheduled(store)
    kept = []
    for result in (export(store, _unreachable(tmp_path), actor="Jane"),
                   export(store, HubConfig(enabled=True, format=CSV), destination=MemoryDestination()),
                   export(store, _unreachable(tmp_path))):  # fmt: skip
        last = {k: v for k, v in run.last_run(store).items() if k not in ("at", "seconds")}
        events = [{k: v for k, v in e["detail"].items() if k not in ("started_at", "seconds")}
                  for e in store.events(actions=["hub_export"])]  # fmt: skip
        kept.append((result.ok, last, events, run.due(HubConfig.load(store), run.last_run(store))))
    return store, kept


def test_a_failed_run_is_recorded_an_ok_one_clears_it_and_the_hub_keeps_what_it_did_before(tmp_path, monkeypatch):
    with monkeypatch.context() as off:
        _switched_off(off)
        old_store, before = _runs(tmp_path, "before")
    seen = []
    real = problems.went_wrong, problems.works_again
    monkeypatch.setattr(problems, "went_wrong", lambda *a: (seen.append(_open(a[0])), real[0](*a)))
    monkeypatch.setattr(problems, "works_again", lambda *a: (seen.append(_open(a[0])), real[1](*a)))
    store, after = _runs(tmp_path, "after")
    assert after == before and [ok for ok, *_ in after] == [False, True, False]
    assert seen == [set(), {"finance_hub"}, set()] and _open(store) == {"finance_hub"} and _open(old_store) == set()
    assert [i["title"] for i in problems.shown(store)] == ["The finance hub feed did not run."]


def test_a_dry_run_records_nothing_whether_it_fails_or_not(tmp_path):
    store = _store(tmp_path)
    _scheduled(store)
    with run._run_lock(store.path.parent / run.STATE_DIR):  # (another run under way: this dry run fails)
        assert not export(store, HubConfig(enabled=True, format=CSV), dry_run=True).ok
    assert export(store, HubConfig(enabled=True, format=CSV), dry_run=True, destination=MemoryDestination()).ok
    assert _open(store) == set() and run.last_run(store) is None


def test_a_scheduled_look_that_raises_is_recorded_and_the_last_run_is_unchanged(tmp_path, monkeypatch, caplog):
    def broken(cls, store):
        raise sqlite3.OperationalError("database is locked")

    caplog.set_level(logging.INFO)
    said = {}
    for name in ("before", "after"):
        store = _store(tmp_path, name)
        _scheduled(store)
        with monkeypatch.context() as patched:
            if name == "before":
                _switched_off(patched)
            patched.setattr(HubConfig, "load", classmethod(broken))
            caplog.clear()
            schedule = run.HubSchedule(store)
            last = schedule.last
            schedule._run()
            assert schedule.last == last and schedule.thread is None
        said[name] = [(r.name, r.levelno, r.getMessage()) for r in caplog.records if r.levelno >= logging.INFO]
        assert run.last_run(store) is None and store.events(actions=["hub_export"]) == []
        assert _open(store) == ({"finance_hub"} if name == "after" else set())
    assert said["after"] == said["before"] == [("ap_coder.erp.hub.run", logging.WARNING,
                                                "the finance hub run was not made")]  # fmt: skip


def test_another_run_under_way_is_a_false_alarm_that_the_run_under_way_clears(tmp_path):
    """A run refused because another is under way fails with the same HubError as any other refusal, and
    its result has only the error's words to tell it apart: it is recorded, and the run under way clears it as it
    ends ok."""
    store = _store(tmp_path)
    _scheduled(store)
    folder = store.path.parent / run.STATE_DIR
    with pytest.raises(run.HubError) as twice, run._run_lock(folder), run._run_lock(folder):
        pass
    assert type(twice.value) is run.HubError  # (no class of its own)
    with run._run_lock(folder):
        refused = export(store, HubConfig(enabled=True, format=CSV), destination=MemoryDestination())
    assert not refused.ok and _open(store) == {"finance_hub"}
    assert export(store, HubConfig(enabled=True, format=CSV), destination=MemoryDestination()).ok
    assert _open(store) == set()


@pytest.mark.parametrize(("enabled", "every", "shown"), [("on", "4", True), ("on", "24", True), ("off", "4", False),
                                                         ("on", "0", False), ("", "", False), ("on", "", True),
                                                         ("on", "7", True), ("on", "x", True)])  # fmt: skip
def test_it_is_shown_only_while_the_feed_runs_on_a_schedule(tmp_path, enabled, every, shown):
    """On with every_hours above 0, as the schedule reads them (an hours setting it does not know is its
    default, 24); off, or only by hand, it is not shown (nothing would clear it)."""
    store = _store(tmp_path)
    problems.went_wrong(store, "finance_hub")
    store.set_setting(run.KEYS["enabled"], enabled)
    store.set_setting(run.KEYS["every_hours"], every)
    config = HubConfig.load(store)
    assert (config.enabled and config.every_hours > 0) is shown
    assert [i["kind"] for i in problems.shown(store)] == (["finance_hub"] if shown else [])
    assert problems.summary(store)["count"] == int(shown)
