"""``python -m ap_coder backup now|list|check|restore`` (D-143): IT's way to the backups, also on a new computer."""

from __future__ import annotations

import json
import os
import shutil
import socket

from ap_coder.core.store import SCHEMA_VERSION, Store
from ap_coder.ops import cli


def _data(tmp_path, ground_truth, share=None):
    data = tmp_path / "data"
    (data / "invoices").mkdir(parents=True)
    pdf = data / "invoices" / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4 a")
    store = Store(data / "ap_coder.db")
    store.add_invoice(pdf, ground_truth, {})
    if share is not None:
        share.mkdir()
        store.set_setting("backup_copy_dir", str(share))
    return store, data


def test_now_and_list_say_what_each_backup_holds(tmp_path, ground_truth, capsys):
    share = tmp_path / "share"
    store, _ = _data(tmp_path, ground_truth, share)
    assert cli.main(["--db", str(store.path), "backup", "now"]) == 0
    out = capsys.readouterr().out
    (made,) = store.list_backups()
    assert made.name in out and "1 invoice" in out and "copied to" in out
    assert cli.main(["--db", str(store.path), "backup", "list"]) == 0
    out = capsys.readouterr().out
    assert made.name in out and "1 invoice, 1 file" in out and "complete" in out
    assert cli.main(["--db", str(store.path), "backup", "list", "--from", str(share)]) == 0
    assert made.name in capsys.readouterr().out


def test_restore_from_the_second_folder_onto_a_new_computer(tmp_path, ground_truth, capsys):
    share = tmp_path / "share"
    store, data = _data(tmp_path, ground_truth, share)
    made = store.backup_now()
    shutil.rmtree(data)  # the old computer is gone
    new = tmp_path / "new" / "ap_coder.db"
    code = cli.main(["--db", str(new), "backup", "restore", made.name, "--from", str(share), "--yes"])
    assert code == 0, capsys.readouterr()
    assert (tmp_path / "new" / "invoices" / "a.pdf").read_bytes() == b"%PDF-1.4 a"
    assert len(Store(new).list_invoices()) == 1
    assert "Restored" in capsys.readouterr().out


def test_restore_asks_first_and_refuses_while_ap_coder_runs(tmp_path, ground_truth, capsys, monkeypatch):
    store, data = _data(tmp_path, ground_truth)
    made = store.backup_now("manual")
    monkeypatch.setattr("builtins.input", lambda prompt="": "no")
    assert cli.main(["--db", str(store.path), "backup", "restore", made.name]) == 1
    assert "Nothing was changed" in capsys.readouterr().out
    with socket.create_server(("127.0.0.1", 0)) as dashboard:
        (data / ".ap_coder_server.json").write_text(
            json.dumps({"pid": os.getpid(), "port": dashboard.getsockname()[1]}), encoding="utf-8"
        )
        assert cli.main(["--db", str(store.path), "backup", "restore", made.name, "--yes"]) == 1
    assert "AP Coder is running" in capsys.readouterr().err
    assert cli.main(["--db", str(store.path), "backup", "restore", "../ap_coder.db", "--yes"]) == 1
    assert "No backup" in capsys.readouterr().err


def test_a_server_file_left_by_an_ap_coder_that_was_killed_does_not_refuse_the_restore(tmp_path, ground_truth, capsys):
    """After a kill or a power cut, or in a folder copied from another computer, the server file names a process
    number another program has now: the restore said "AP Coder is running" for good. Running is that process alive
    and its port answering; and the refusal names the file to delete when AP Coder is in fact not running."""
    store, data = _data(tmp_path, ground_truth)
    made = store.backup_now("manual")
    store.set_setting("policy_notes", "since the backup")
    restore = ["--db", str(store.path), "backup", "restore", made.name, "--yes"]
    with socket.create_server(("127.0.0.1", 0)) as another:
        port = another.getsockname()[1]
        left = {"pid": os.getppid(), "port": port, "started": "2026-01-05T09:00:00"}  # (a program that is no AP Coder)
        (data / ".ap_coder_server.json").write_text(json.dumps(left), encoding="utf-8")
        assert cli.main(restore) == 1  # something answers on its port: taken for running
        err = capsys.readouterr().err
        assert "AP Coder is running" in err and "Nothing was changed" in err
        assert "not running" in err and str(data / ".ap_coder_server.json") in err
        assert store.get_setting("policy_notes") == "since the backup"
    assert cli.main(restore) == 0  # nothing listens on its port
    assert "Restored" in capsys.readouterr().out and Store(store.path).get_setting("policy_notes") == ""


def test_a_server_that_has_just_started_is_running_before_its_port_opens(tmp_path, ground_truth, capsys):
    """The company server writes its file, then works its reports out for a few minutes before it opens its port."""
    import datetime as dt

    store, data = _data(tmp_path, ground_truth)
    made = store.backup_now("manual")
    with socket.create_server(("127.0.0.1", 0)) as closed:
        port = closed.getsockname()[1]
    started = (dt.datetime.now() - dt.timedelta(seconds=60)).isoformat(timespec="seconds")
    (data / ".ap_coder_server.json").write_text(
        json.dumps({"pid": os.getppid(), "port": port, "started": started}), encoding="utf-8"
    )
    assert cli.main(["--db", str(store.path), "backup", "restore", made.name, "--yes"]) == 1
    assert "AP Coder is running" in capsys.readouterr().err


def test_restore_over_a_database_that_cannot_be_opened_keeps_it_aside_and_goes_on(tmp_path, ground_truth, capsys):
    """The case a restore is for: over a damaged database (a bad disk block) it ended in a traceback
    (sqlite3.DatabaseError: database disk image is malformed)."""
    store, data = _data(tmp_path, ground_truth)
    store.set_setting("policy_notes", "as backed up")
    made = store.backup_now("manual")
    db = store.path
    del store
    for extra in ("-wal", "-shm"):
        db.with_name(db.name + extra).unlink(missing_ok=True)
    with open(db, "r+b") as f:
        f.seek(4096 * 3)
        f.write(os.urandom(4096 * 30))
    damaged = db.read_bytes()
    assert cli.main(["--db", str(db), "backup", "restore", made.name, "--yes"]) == 0
    out = capsys.readouterr().out
    (aside,) = (data / "backups").glob("damaged-*")
    assert (aside / db.name).read_bytes() == damaged and str(aside) in out and "could not be opened" in out
    after = Store(db)
    assert after.get_setting("policy_notes") == "as backed up" and sum(after.status_counts().values()) == 1


def test_the_guides_new_server_steps_restore_while_the_service_is_stopped():
    """B-2112: docs/SERVER.md's "A new server" said to install the service, then restore. ``service install`` starts
    the service, and the console's restore refuses while AP Coder runs ("stop it first"): the step failed as written."""
    from tests.conftest import ROOT

    guide = (ROOT / "docs" / "SERVER.md").read_text(encoding="utf-8")
    steps = guide.split("- **A new server**", 1)[1].split("\n- **", 1)[0]
    assert "--no-start" in steps and "`service stop` first" in steps
    assert steps.index("--no-start") < steps.index("backup restore <name>") < steps.index("`service start`")


def test_restore_on_a_new_server_says_the_backups_accounts_come_back(tmp_path, ground_truth, capsys, monkeypatch):
    """B-2113: on a server with no account yet (a new server, restored before its first Admin) the restore said "The
    user accounts ... stay as they are now", where the backup's accounts are what comes back."""
    share = tmp_path / "share"
    store, _data_folder = _data(tmp_path, ground_truth, share)
    store.add_user("jsmith", "correct horse battery staple 42", role="admin")
    name = store.backup_now().name
    new = tmp_path / "new"
    new.mkdir()
    monkeypatch.setenv("AP_SERVER_MODE", "1")
    restore = ["--db", str(new / "ap_coder.db"), "backup", "restore", name, "--from", str(share), "--yes"]
    assert cli.main(restore) == 0
    out = capsys.readouterr().out
    assert "no user account yet" in out and "the backup's accounts" in out and "stay as they are now" not in out
    assert [u["username"] for u in Store(new / "ap_coder.db").list_users()] == ["jsmith"]
    assert cli.main(restore) == 0  # again, the accounts there now: kept
    assert "stay as they are now" in capsys.readouterr().out


def test_restore_at_a_console_without_server_mode_keeps_a_teams_accounts(tmp_path, ground_truth, capsys, monkeypatch):
    """A team's data folder (started with ``serve --server``, so its sign-in setting says team) restored from a console
    whose environment has no AP_SERVER_MODE and no server.json beside it: the backup's accounts came back, one turned
    off since on again (D-101)."""
    monkeypatch.delenv("AP_SERVER_MODE", raising=False)
    store, _data_folder = _data(tmp_path, ground_truth)
    store.set_setting("sign_in", "team")
    store.add_user("boss", "correct horse battery staple 42", role="admin")
    gone = store.add_user("ann", "correct horse battery staple 42")
    name = store.backup_now().name
    store.deactivate_user(gone)
    assert cli.main(["--db", str(store.path), "backup", "restore", name, "--yes"]) == 0
    assert not store.user(gone)["active"] and store.get_setting("sign_in") == "team"


def test_check_reads_every_file_and_says_what_is_missing_or_damaged(tmp_path, ground_truth, capsys):
    store, data = _data(tmp_path, ground_truth)
    made = store.backup_now("manual")
    assert cli.main(["--db", str(store.path), "backup", "check", made.name]) == 0
    assert "complete" in capsys.readouterr().out
    (kept,) = (store.backup_dir() / "files").glob("*/*")
    kept.write_bytes(b"%PDF-1.4 b")  # the same size, another content
    assert cli.main(["--db", str(store.path), "backup", "check"]) == 1
    assert "damaged: invoices/a.pdf" in capsys.readouterr().out


def test_help_names_a_backup_as_the_list_shows_it(tmp_path, ground_truth, capsys):
    """B-1577: ``backup --help`` gave a backup's name as ap_coder-<date>-<time>.db; a manual backup's name ends
    -manual.db, one before an update -before-update-…: the name to give is the one ``backup list`` shows."""
    store, _ = _data(tmp_path, ground_truth)
    made = store.backup_now("manual")
    try:
        cli.main(["backup", "--help"])
    except SystemExit:
        pass
    out = " ".join(capsys.readouterr().out.split())
    assert "as backup list shows it" in out
    assert "<date>-<time>.db" not in out and made.name.endswith("-manual.db")


def test_restore_on_a_laptop_with_sign_in_keeps_its_admin(tmp_path, ground_truth):
    """D-243: the laptop's own Admin and its sign-in survive a restore at the console, as a server's accounts do."""
    store, _data_dir = _data(tmp_path, ground_truth)
    made = store.backup_now()
    store.set_setting("sign_in", "laptop")
    store.add_first_admin("correct horse battery", "Pat Lee")
    assert cli.main(["--db", str(store.path), "backup", "restore", made.name, "--yes"]) == 0
    assert Store(store.path).get_setting("sign_in") == "laptop" and Store(store.path).user_count() == 1


def test_restore_onto_a_database_a_newer_ap_coder_made_says_so_in_one_line_not_a_traceback(
    tmp_path, ground_truth, capsys
):
    store, _data_dir = _data(tmp_path, ground_truth)
    made = store.backup_now("manual")
    store.set_setting("schema_version", str(SCHEMA_VERSION + 5))
    assert cli.main(["--db", str(store.path), "backup", "restore", made.name, "--yes"]) == 1
    assert "made by a newer AP Coder" in capsys.readouterr().err
    assert cli.main(["--db", str(store.path), "backup", "now"]) == 1
    assert "Start the newer AP Coder instead" in capsys.readouterr().err


def test_restore_is_refused_while_a_load_of_jd_edwards_files_runs(tmp_path, ground_truth, capsys):
    """``backup restore`` while a load of JD Edwards' files holds the lock of one load at a time (D-399): refused in
    the lock's words, who and since when, nothing changed; a backup made during that load says so once restored
    (B-3432)."""
    import threading

    from ap_coder.core import import_lock

    store, _data_folder = _data(tmp_path, ground_truth)
    made = store.backup_now()
    taken, done = threading.Event(), threading.Event()

    def load() -> None:
        with import_lock.held(store.path, "Jane Doe (jde import)"):
            taken.set()
            done.wait(20)

    thread = threading.Thread(target=load)
    thread.start()
    assert taken.wait(20)
    try:
        during = store.backup_now("manual")
        code = cli.main(["--db", str(store.path), "backup", "restore", made.name, "--yes"])
        err = capsys.readouterr().err
        assert code == 1 and "Not restored: Jane Doe (jde import) has been loading JD Edwards' files since" in err
    finally:
        done.set()
        thread.join(20)
    assert cli.main(["--db", str(store.path), "backup", "restore", during.name, "--yes"]) == 0
    assert "was made while Jane Doe (jde import) was loading JD Edwards' files" in capsys.readouterr().out


def _damage(db) -> bytes:
    """The database file damaged as a bad disk block does (its log files gone): its bytes as they are now."""
    for extra in ("-wal", "-shm"):
        db.with_name(db.name + extra).unlink(missing_ok=True)
    with open(db, "r+b") as f:
        f.seek(4096 * 3)
        f.write(os.urandom(4096 * 30))
    return db.read_bytes()


def _piped(db, *argv: str, read: bool) -> tuple[int, str, str]:
    """``python -m ap_coder --db DB ARGV`` with its output read by a program that stops after the first line (``| head
    -1``; ``read`` False: that reads nothing, gone before the command writes): (its exit code, that line, its standard
    error). Its standard error goes to a file, read once it ends: a pipe read after its output would leave a child that
    said more than a Windows pipe holds (4,096 bytes) there first waiting on it for ever (B-3505)."""
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(root)}
    with (
        tempfile.TemporaryFile() as said,
        subprocess.Popen(
            [sys.executable, "-m", "ap_coder", "--db", str(db), *argv],
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=said,
        ) as running,
    ):
        first = running.stdout.readline().decode() if read else ""
        running.stdout.close()  # (the reader gone)
        code = running.wait(timeout=120)
        said.seek(0)
        errors = said.read().decode()
    return code, first, errors


def test_a_restore_whose_reader_is_gone_puts_the_backup_back_whole(tmp_path, ground_truth):
    """B-3475: with its output piped to a program that stopped reading (``| head -1``, ``| more`` quit early), a
    line the restore said raised BrokenPipeError: said in the middle of the restore, after a damaged database was moved
    aside and before the backup was put back, it ended in 'Not restored' with no database but an empty one. A gone
    reader now stops only what is said: the restore goes on to its end, its exit code its own, with no traceback."""
    for read in (True, False):
        store, data = _data(tmp_path / str(read), ground_truth)
        store.set_setting("policy_notes", "as backed up")
        made = store.backup_now("manual")
        db = store.path
        del store
        damaged = _damage(db)
        code, first, errors = _piped(db, "backup", "restore", made.name, "--yes", read=read)
        assert code == 0 and errors == "", (read, code, errors)
        assert first.startswith("Restoring ") if read else first == ""
        (aside,) = (data / "backups").glob("damaged-*")
        assert (aside / db.name).read_bytes() == damaged
        after = Store(db)
        assert after.get_setting("policy_notes") == "as backed up" and sum(after.status_counts().values()) == 1


def test_a_restore_whose_window_is_closed_ends_and_is_run_again(tmp_path, ground_truth):
    """B-3524: a restore whose terminal window is closed (SIGHUP) ends there, as a kill does, whatever B-3475 said: here
    after the database was put back and before the files. The state before it was backed up first, its marker is left
    for the next start to say it did not finish, and the same restore run again ends as a clean one."""
    import signal
    import subprocess
    import sys
    from pathlib import Path

    import pytest

    from ap_coder.core.store.backups import clear_left_restore, restore_marker

    if not hasattr(signal, "SIGHUP"):
        pytest.skip(
            "Windows has no SIGHUP: closing a console window there sends CTRL_CLOSE_EVENT, which ends the "
            "process within 5 seconds (Microsoft's HandlerRoutine), and a test cannot close one"
        )
    store, data = _data(tmp_path, ground_truth)
    store.set_setting("policy_notes", "as backed up")
    made = store.backup_now("manual")
    store.set_setting("policy_notes", "changed since")
    (data / "invoices" / "b.pdf").write_bytes(b"%PDF-1.4 b")
    db = store.path
    del store
    root = Path(__file__).resolve().parents[2]
    code = (  # (SIGHUP as a terminal's command has it, whatever this run inherited: nohup ignores it, B-3540)
        "import os, signal, sys\n"
        "signal.signal(signal.SIGHUP, signal.SIG_DFL)\n"
        "from ap_coder.core.store import backup_files\n"
        "from ap_coder.ops import cli\n"
        "backup_files.restore_files = lambda *a, **k: os.kill(os.getpid(), signal.SIGHUP)\n"
        "sys.exit(cli.main(sys.argv[1:]))\n"
    )
    done = subprocess.run([sys.executable, "-c", code, "--db", str(db), "backup", "restore", made.name, "--yes"],
                          cwd=root, env={**os.environ, "PYTHONPATH": str(root)}, capture_output=True, text=True,
                          timeout=120)  # fmt: skip
    assert done.returncode == -signal.SIGHUP and "Traceback" not in done.stderr, (done.returncode, done.stderr)
    assert Store(db).get_setting("policy_notes") == "as backed up"  # (the database put back; the files not yet)
    assert (data / "invoices" / "b.pdf").exists() and restore_marker(db).exists()
    assert list((data / "backups").glob("*before-restore*"))
    assert "did not finish" in clear_left_restore(db) and not restore_marker(db).exists()
    assert cli.main(["--db", str(db), "backup", "restore", made.name, "--yes"]) == 0
    assert not (data / "invoices" / "b.pdf").exists() and (data / "invoices" / "a.pdf").exists()
    assert Store(db).get_setting("policy_notes") == "as backed up"
