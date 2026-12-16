"""The folder watcher in the problems log (``ops/cli.py`` ``_new_reads``, ``_check``, ``_watch``): files and saved
emails it could not open, check after check, and a check that stopped, recorded with their number and nothing else,
cleared by the next check that went without them; what it prints and its exit codes are as they were."""

from __future__ import annotations

import itertools
import os
import re
import shutil
import sqlite3
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path

import pytest

from ap_coder.core import problems
from ap_coder.core.problems import WRITE_EVERY, shown
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.intake import imports, mailbox
from ap_coder.ops import cli
from tests.conftest import SAMPLE_STEM, SAMPLES

LONG_AGO = 1_700_000_000  # a file copied in long ago: settled


@pytest.fixture
def watched(tmp_path, monkeypatch):
    """A data folder whose GL accounts are imported (watch reads only then, B-1212), its watched folder, and the
    problems log's clock a minute on at each call (every check is written, none held back for the minute)."""
    load_sample_setup(Store(tmp_path / "a.db"))
    folder = tmp_path / "in"
    folder.mkdir()
    ticks = itertools.count(1000.0, WRITE_EVERY + 1)
    monkeypatch.setattr(problems, "_clock", lambda: next(ticks))
    return tmp_path, folder


def _watch(tmp_path: Path, *extra: str) -> int:
    return cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(tmp_path / "a.db"), "watch",
                     str(tmp_path / "in"), "--cache-dir", "", "--once", *extra])  # fmt: skip


def _open(tmp_path: Path) -> dict[str, dict]:
    return {row["kind"]: row for row in Store(tmp_path / "a.db").open_problems()}


def _locked(monkeypatch, *names: str) -> None:
    """``read_file`` cannot open these files (open in another program, a cloud placeholder not downloaded)."""
    real = imports.read_file

    def read_file(path):
        if Path(path).name in names:
            raise PermissionError(13, "The process cannot access the file", str(path))
        return real(path)

    monkeypatch.setattr(imports, "read_file", read_file)


def _email(folder: Path, name: str) -> Path:
    m = EmailMessage()
    m["Subject"], m["From"] = f"Invoice {name}", "billing@vendor.example"
    m.set_content("Please find our invoice attached.")
    path = folder / f"{name}.eml"
    path.write_bytes(m.as_bytes())
    os.utime(path, (LONG_AGO, LONG_AGO))
    return path


def test_a_file_the_watch_cannot_open_is_recorded_shown_from_the_third_check_and_cleared_by_a_check_without(
    watched, monkeypatch
):
    tmp_path, folder = watched
    pdf = Path(shutil.copy(SAMPLES / f"{SAMPLE_STEM}.pdf", folder / "locked.pdf"))
    os.utime(pdf, (LONG_AGO, LONG_AGO))
    _locked(monkeypatch, "locked.pdf")
    store = Store(tmp_path / "a.db")
    for check in (1, 2):
        assert _watch(tmp_path) == 0
        assert _open(tmp_path)["watch_files"]["times"] == check and _open(tmp_path)["watch_files"]["n"] == 1
        assert shown(store) == []  # (a file open for a moment is not a problem)
    assert _watch(tmp_path) == 0
    (item,) = shown(store)
    assert item["kind"] == "watch_files" and item["title"].startswith("1 file in the folder AP Coder watches")
    pdf.unlink()  # closed, read or taken away: the next check goes without it
    assert _watch(tmp_path) == 0
    assert "watch_files" not in _open(tmp_path) and shown(store) == []


def test_each_file_the_watch_cannot_open_is_counted(watched, monkeypatch):
    tmp_path, folder = watched
    for name in ("first.pdf", "second.pdf"):
        os.utime(shutil.copy(SAMPLES / f"{SAMPLE_STEM}.pdf", folder / name), (LONG_AGO, LONG_AGO))
    _locked(monkeypatch, "first.pdf", "second.pdf")
    assert _watch(tmp_path) == 0
    assert _open(tmp_path)["watch_files"]["n"] == 2


def test_two_saved_emails_that_stay_locked_are_recorded_and_a_check_with_none_clears_them(watched, monkeypatch):
    tmp_path, folder = watched
    first, second = _email(folder, "INV-1"), _email(folder, "INV-2")

    def unpack(path, folder=None, now=None):
        raise PermissionError(13, "The process cannot access the file", str(path))  # open in Outlook

    monkeypatch.setattr(mailbox, "unpack", unpack)
    assert _watch(tmp_path) == 0
    assert _open(tmp_path)["emails_locked"]["n"] == 2 and _open(tmp_path)["emails_locked"]["times"] == 1
    assert sorted(p.name for p in folder.glob("*.eml")) == ["INV-1.eml", "INV-2.eml"]  # left where they were
    first.unlink()
    second.unlink()
    assert _watch(tmp_path) == 0
    assert "emails_locked" not in _open(tmp_path)


def test_a_check_that_stopped_is_recorded_its_line_and_exit_code_as_without_the_record_and_a_check_clears_it(
    watched, monkeypatch, capsys
):
    tmp_path, _folder = watched

    def stopped(folder, now=None, locked=None):
        raise PermissionError("chart_of_accounts.csv is open in Excel")

    monkeypatch.setattr(cli, "unpack_folder", stopped)
    runs = {}
    for recorded in (False, True):  # without the problems log (as before), then with it
        with monkeypatch.context() as m:
            if not recorded:
                m.setattr(cli, "went_wrong", lambda *a, **k: None)
                m.setattr(cli, "works_again", lambda *a, **k: None)
            code = _watch(tmp_path)
        runs[recorded] = code, re.sub(r"\d\d:\d\d:\d\d", "HH:MM:SS", capsys.readouterr().err)
    assert runs[True] == runs[False] and runs[True][0] == 1
    assert "this check stopped: PermissionError: chart_of_accounts.csv is open in Excel (run it again)" in runs[True][1]
    assert _open(tmp_path)["watch"]["times"] == 1
    assert _watch(tmp_path) == 1 and _open(tmp_path)["watch"]["times"] == 2
    assert [i["kind"] for i in shown(Store(tmp_path / "a.db"))] == ["watch"]  # from the second in a row
    monkeypatch.undo()
    monkeypatch.setattr(problems, "_clock", itertools.count(10_000.0, WRITE_EVERY + 1).__next__)
    assert _watch(tmp_path) == 0  # the check finished
    assert "watch" not in _open(tmp_path)


def test_a_watch_that_keeps_running_records_each_check_that_stopped_and_still_goes_on(watched, monkeypatch, capsys):
    tmp_path, _folder = watched
    checks = []

    def stopped(folder, now=None, locked=None):
        checks.append(1)
        raise PermissionError("chart_of_accounts.csv is open in Excel")

    def sleep(seconds):
        if len(checks) >= 2:
            raise KeyboardInterrupt  # Ctrl+C after the second check

    monkeypatch.setattr(cli, "unpack_folder", stopped)
    monkeypatch.setattr(cli.time, "sleep", sleep)
    args = ["--env-file", str(tmp_path / "none.env"), "--db", str(tmp_path / "a.db"), "watch", str(tmp_path / "in"),
            "--cache-dir", ""]  # fmt: skip
    assert cli.main(args) == 0
    assert capsys.readouterr().err.count("this check stopped: PermissionError") == 2
    assert _open(tmp_path)["watch"]["times"] == 2


def test_what_is_recorded_holds_no_file_or_email_name_only_the_kind_its_times_and_a_number(watched, monkeypatch):
    tmp_path, folder = watched
    pdf = Path(shutil.copy(SAMPLES / f"{SAMPLE_STEM}.pdf", folder / "Northwind October.pdf"))
    os.utime(pdf, (LONG_AGO, LONG_AGO))
    _locked(monkeypatch, pdf.name)
    _email(folder, "Remittance for Northwind")

    def unpack(path, folder=None, now=None):
        raise PermissionError(13, "The process cannot access the file", str(path))

    monkeypatch.setattr(mailbox, "unpack", unpack)
    assert _watch(tmp_path) == 0
    rows = Store(tmp_path / "a.db").open_problems()
    assert sorted(r["kind"] for r in rows) == ["emails_locked", "watch_files"]
    for row in rows:
        assert set(row) == {"kind", "first_at", "last_at", "last_utc_at", "times", "n"}
        assert all(not isinstance(v, str) or "Northwind" not in v for v in row.values())
        assert isinstance(row["n"], int) and isinstance(row["times"], int)


def test_the_watchs_entries_are_not_shown_two_days_after_their_last_failure(watched, monkeypatch):
    """A watch no longer run (its scheduled task removed, pointed at another folder) leaves nothing on the card for
    good: its entries go once their last failure is two days old."""
    tmp_path, folder = watched
    pdf = Path(shutil.copy(SAMPLES / f"{SAMPLE_STEM}.pdf", folder / "locked.pdf"))
    os.utime(pdf, (LONG_AGO, LONG_AGO))
    _locked(monkeypatch, "locked.pdf")
    _email(folder, "INV-1")
    monkeypatch.setattr(mailbox, "unpack", lambda path, folder=None, now=None: _raise(PermissionError(13, "")))
    for _ in range(3):
        assert _watch(tmp_path) == 0
    store = Store(tmp_path / "a.db")
    assert sorted(i["kind"] for i in shown(store)) == ["emails_locked", "watch_files"]
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("UPDATE problems SET last_utc_at = last_utc_at - 2 * 86400 - 60")
    assert shown(store) == []


def _raise(exc: BaseException):
    raise exc
