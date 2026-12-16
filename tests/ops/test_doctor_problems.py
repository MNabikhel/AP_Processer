"""The doctor's line about what went wrong while AP Coder worked with nobody watching (the problems log,
``core/problems.py``): PASS with nothing shown, WARN with the count, the oldest's date and the kinds' short names,
never FAIL, and nothing in it but those (the report is pasted into a support chat)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from ap_coder.core import problems
from ap_coder.core.problems import KINDS, went_wrong
from ap_coder.core.store import Store
from ap_coder.ops import cli, doctor, offline

AREA = "background problems"
NOTHING = "nothing went wrong in the background"


@pytest.fixture(autouse=True)
def fresh_memory():
    """This process's memory of the problems log (what it wrote, and when) left as each test found it."""
    problems._MARKS.clear()
    yield
    problems._MARKS.clear()


def _store(tmp_path) -> Store:
    (tmp_path / "data").mkdir(exist_ok=True)
    return Store(tmp_path / "data" / "ap_coder.db")


def _went_wrong(store: Store, *kinds: str) -> None:
    """Each of ``kinds`` open, as often in a row as it takes to be shown."""
    for kind in kinds:
        store.note_problem(kind, times=KINDS[kind].after)


def _doctor(tmp_path, capsys) -> tuple[int, str, dict]:
    """``doctor`` and ``doctor --json`` on the test's database: the exit code (the same for both), the text's line
    of AREA and the JSON's check of it, which say the same."""
    args = ["--env-file", str(tmp_path / "none.env"), "--db", str(tmp_path / "data" / "ap_coder.db"), "doctor"]
    code = cli.main(args)
    text = capsys.readouterr().out
    assert cli.main([*args, "--json"]) == code
    check = next(c for c in json.loads(capsys.readouterr().out)["checks"] if c["area"] == AREA)
    line = next(line for line in text.splitlines() if line.startswith(f"[{check['status']}] {AREA} "))
    assert line.endswith(f"  {check['detail']}")
    return code, line, check


def _since(store: Store) -> str:
    return problems.summary(store)["since"][:16].replace("T", " ")


def test_the_doctor_says_nothing_went_wrong_or_what_did_and_its_exit_code_is_as_before(tmp_path, capsys):
    store = _store(tmp_path)
    before, _line, check = _doctor(tmp_path, capsys)
    assert check == {"area": AREA, "status": "PASS", "detail": NOTHING}
    _went_wrong(store, "share_stopped", "backup")
    code, line, check = _doctor(tmp_path, capsys)
    assert check["status"] == "WARN" and code == before == 0  # a warning never fails the doctor
    assert check["detail"] == (f"2 open since {_since(store)}: the daily backup, the shared AP Coder. The Problems "
                               "card on To review says what to do.")  # fmt: skip


def test_one_open_is_said_in_the_singular_and_the_page_by_its_name_in_the_menu(store):
    _went_wrong(store, "watch")
    line = next(c for c in doctor.store_checks(store, server=False) if c.area == AREA)
    assert line.status == doctor.WARN
    assert (
        line.detail
        == f"1 open since {_since(store)}: the folder check. The Problems card on To review says what to do."
    )


def test_the_shared_servers_exit_code_is_said_in_the_line_and_no_other_kinds_number(store):
    """The exit code of the shared laptop's server that stopped by itself is kept for the doctor (not the card's
    sentence): said after its name. Another kind's number (files, emails, vouchers) is not."""
    store.note_problem("share_stopped", n=-9)
    store.note_problem("emails_locked", times=KINDS["emails_locked"].after, n=4)
    line = next(c for c in doctor.store_checks(store, server=False) if c.area == AREA)
    assert line.detail == (f"2 open since {_since(store)}: saved emails in the watched folder, the shared AP Coder "
                           "(exit code -9). The Problems card on To review says what to do.")  # fmt: skip


def test_the_line_holds_no_exception_text_path_or_address(store):
    secret = r"C:\Users\jsmith\Northwind Ltd 22.pdf at http://10.0.0.8:8080 password=hunter2"
    for _ in range(KINDS["watch"].after):
        try:
            raise OSError(secret)
        except OSError:
            went_wrong(store, "watch", n=987654)
            problems._MARKS.clear()  # (each failure written at once, as it was in another minute)
    line = next(c for c in doctor.store_checks(store, server=False) if c.area == AREA)
    assert line.status == doctor.WARN
    for part in ("jsmith", "Northwind", "10.0.0.8", "hunter2", "C:", str(store.path.parent), "987654"):
        assert part not in line.detail, part


def test_a_time_it_cannot_read_is_left_out_never_said(store):
    """The line says when the oldest began only as a date and time it read, as /readyz does: a row written by hand
    or by another build is never copied into the report."""
    _went_wrong(store, "backup")
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute(r"UPDATE problems SET first_at = 'C:\Users\jsmith\x'")
    line = next(c for c in doctor.store_checks(store, server=False) if c.area == AREA)
    assert (line.status, line.detail) == (
        doctor.WARN,
        "1 open: the daily backup. The Problems card on To review says what to do.",
    )


def test_what_no_longer_applies_or_has_not_failed_often_enough_is_not_in_the_line(store):
    """The doctor reads what the Problems card shows (``problems.shown``)."""
    store.note_problem("watch_files", times=KINDS["watch_files"].after - 1)  # (shown from its third in a row)
    store.note_problem("share_stopped")
    with closing(sqlite3.connect(store.path)) as conn, conn:  # (it stopped 8 days ago: not shown after 7)
        conn.execute("UPDATE problems SET last_utc_at = last_utc_at - ? WHERE kind = 'share_stopped'", (8 * 86400,))
    line = next(c for c in doctor.store_checks(store, server=False) if c.area == AREA)
    assert (line.status, line.detail) == (doctor.PASS, NOTHING)


@pytest.mark.parametrize("server", [False, True])
def test_with_every_kind_open_the_line_is_a_warning_in_this_set_ups_words(store, monkeypatch, server):
    if server:
        monkeypatch.setenv(offline.SERVER_ENV, "1")
    _went_wrong(store, *KINDS)
    line = next(c for c in doctor.store_checks(store, server=server) if c.area == AREA)
    shown = problems.summary(store)
    assert line.status == doctor.WARN and line.detail.startswith(f"{shown['count']} open since ")
    assert all(KINDS[kind].short in line.detail for kind in shown["kinds"])
    for word in ("pilot tester", "Admin", "failed", "could not"):  # (it names no one to ask)
        assert word not in line.detail, word


def test_the_line_is_not_in_the_launchers_start_window(tmp_path):
    """Only ``doctor`` and Help → Report a problem say it (``store_checks``), never every start (``setup_checks``)."""
    from ap_coder.core.config import Settings

    store = _store(tmp_path)
    _went_wrong(store, "backup")
    args = cli.build_parser().parse_args(["--db", str(store.path), "doctor"])  # (as the launcher asks)
    assert AREA not in {c.area for c in cli.setup_checks(args, Settings.from_env(), llm_checks=False)}


def test_the_doctor_counts_as_the_process_that_ran_the_work(store):
    """The doctor never ran the JD Edwards or finance hub work: what says whether their kinds still apply
    (``problems.applies_while``, given by those modules) is loaded before it counts."""
    import os
    import subprocess
    import sys

    from ap_coder.erp import jde_ais  # noqa: F401 - (as the process that runs that work has them)
    from ap_coder.erp.hub import run  # noqa: F401
    from ap_coder.ops.health import CONDITIONS

    _went_wrong(store, *KINDS)
    code = (f"import json, sys\nfrom ap_coder.core.store import Store\nfrom ap_coder.ops import doctor\n"
            f"checks = doctor.store_checks(Store({str(store.path)!r}), server=False)\n"
            f"line = next(c for c in checks if c.area == {AREA!r})\n"
            f"print(json.dumps([line.detail, all(m in sys.modules for m in {CONDITIONS!r})]))")  # fmt: skip
    env = {**os.environ, "AP_PRIVATE_DIR": str(store.path.parent)}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr
    detail, loaded = json.loads(done.stdout.splitlines()[-1])
    assert loaded and detail == next(c for c in doctor.store_checks(store, server=False) if c.area == AREA).detail


def test_the_doctor_in_a_new_process_says_only_what_applies(store):
    """``python -m ap_coder doctor`` in a new process: a JD Edwards or finance hub entry is in its line only while
    that work is switched on (``problems.applies_while``, given by that work's modules)."""
    from tests.web.test_problems_card import CONDITIONED, in_a_fresh_process

    look = """
def look():
    import contextlib, io
    from ap_coder.ops import cli

    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        cli.main(["--env-file", os.path.join(data, "none.env"), "--db", path, "doctor", "--json"])
    return next(c for c in json.loads(said.getvalue())["checks"] if c["area"] == "background problems")["detail"]
"""
    off, on = in_a_fresh_process(store, look, server=False)
    shorts = [KINDS[kind].short for kind in CONDITIONED]
    assert off.startswith("1 open since ") and "the daily backup" in off and not [s for s in shorts if s in off]
    assert on.startswith("5 open since ") and all(s in on for s in shorts)
