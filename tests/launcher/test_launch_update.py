"""The one-button launcher when an older AP Coder is installed (scripts/launch.py): the newest version takes over
seamlessly. Its shortcut opens the newest, an older one still running is stopped (never opened), an update is said
and checked, the older install is cleaned up once the new one passed its self-check, a package folder that doesn't
fit this computer is said plainly, and the server is started with ``python -m ap_coder serve``."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

from ap_coder.core import paths
from ap_coder.core.store import SCHEMA_VERSION
from tests.scripts import load_script

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def launch(tmp_path, monkeypatch):
    module = load_script("launch", "ap_script_launch_update")
    here = tmp_path / "AP Coder 0.2"
    (here / "ap_coder").mkdir(parents=True)
    (here / "scripts").mkdir()
    (here / "scripts" / "launch.py").write_text("", encoding="utf-8")
    (here / "pyproject.toml").write_text('[project]\nname = "ap-coder"\nversion = "0.2.0"\n', encoding="utf-8")
    (here / "bundle_manifest.json").write_text(
        json.dumps({"version": "0.2.0", "built": "2026-10-11T09:00:00"}), encoding="utf-8"
    )
    (here / "ap_coder" / "BUILD").write_text(
        "b2b2b2b 2026-10-11T08:00:00+00:00\n", encoding="utf-8"
    )  # the offline bundle's stamp
    (here / "APProcessor.bat").write_text("", encoding="utf-8")
    (here / "APProcessor.command").write_text("", encoding="utf-8")
    venv = here / ".venv"
    venv.mkdir()
    monkeypatch.setattr(module, "ROOT", here)
    monkeypatch.setattr(module, "VENV", venv)
    monkeypatch.setattr(module, "VENV_PY", venv / "bin" / "python")
    monkeypatch.setattr(module, "STATE", venv / "ap_coder_launcher.json")
    monkeypatch.setattr(module, "WINDOWS", False)
    monkeypatch.setattr(module, "MAC", False)
    return module


# --- The shortcut always opens the current install --------------------------------------------------------------


def _windows_desktop(launch, monkeypatch, tmp_path, ok=True):
    desk = tmp_path / "Desktop"
    desk.mkdir(exist_ok=True)
    written: list[str] = []
    monkeypatch.setattr(launch, "WINDOWS", True)
    monkeypatch.setattr(launch, "desktop", lambda: desk)

    def write_shortcut(folder):
        written.append(str(launch.ROOT))
        if ok:
            (folder / "AP Coder.lnk").write_text(str(launch.ROOT / "APProcessor.bat"), encoding="utf-8")
        return ok

    monkeypatch.setattr(launch, "write_shortcut", write_shortcut)
    return desk, written


def test_the_shortcut_is_moved_to_the_newer_install(launch, monkeypatch, tmp_path):
    """An older install made the shortcut: it kept opening that older folder after an update."""
    desk, written = _windows_desktop(launch, monkeypatch, tmp_path)
    old = tmp_path / "AP Coder 0.1"
    (desk / "AP Coder.lnk").write_text(str(old / "APProcessor.bat"), encoding="utf-8")  # made by the older install
    paths.write_user_settings(desktop_shortcut=True, shortcut_target=str(old / "APProcessor.bat"))
    assert "now opens" in launch.ensure_shortcut() and written == [str(launch.ROOT)]
    assert paths.read_user_settings()["shortcut_target"] == str(launch.ROOT / "APProcessor.bat")
    assert launch.ensure_shortcut() == "" and len(written) == 1  # in place: nothing more to do


def test_an_ap_coder_0_1_shortcut_is_repointed_too(launch, monkeypatch, tmp_path):
    """AP Coder 0.1 recorded only ``desktop_shortcut: true``, not where the shortcut points."""
    desk, written = _windows_desktop(launch, monkeypatch, tmp_path)
    (desk / "AP Coder.lnk").write_text("C:/AP Coder 0.1/APProcessor.bat", encoding="utf-8")
    paths.write_user_settings(desktop_shortcut=True)
    assert launch.ensure_shortcut() and written == [str(launch.ROOT)]


def test_a_shortcut_that_could_not_be_made_is_tried_again(launch, monkeypatch, tmp_path):
    desk, written = _windows_desktop(launch, monkeypatch, tmp_path, ok=False)
    assert launch.ensure_shortcut().startswith("Could not put a shortcut") and len(written) == 1
    assert launch.ensure_shortcut().startswith("Could not put a shortcut") and len(written) == 2  # retried
    desk, written = _windows_desktop(launch, monkeypatch, tmp_path, ok=True)
    assert launch.ensure_shortcut().startswith("Desktop shortcut") and len(written) == 1


def test_a_shortcut_the_person_deleted_or_declined_is_not_put_back(launch, monkeypatch, tmp_path):
    desk, written = _windows_desktop(launch, monkeypatch, tmp_path)
    launch.ensure_shortcut()
    (desk / "AP Coder.lnk").unlink()  # deleted by the person
    assert launch.ensure_shortcut() == "" and len(written) == 1
    paths.write_user_settings(desktop_shortcut=False, shortcut_target=None)  # --installer --no-shortcut
    assert launch.ensure_shortcut() == "" and len(written) == 1


def test_a_mac_gets_one_launcher_on_its_desktop_that_opens_the_current_install(launch, monkeypatch, tmp_path):
    desk = tmp_path / "Desktop"
    desk.mkdir()
    monkeypatch.setattr(launch, "MAC", True)
    monkeypatch.setattr(launch, "desktop", lambda: desk)
    assert launch.ensure_shortcut().startswith("Desktop shortcut")
    made = desk / "AP Coder.command"
    text = made.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/bash") and f"exec '{launch.ROOT / 'APProcessor.command'}'" in text
    assert os.name == "nt" or made.stat().st_mode & 0o111  # executable on the Mac (Windows has no such bit)
    newer = tmp_path / "AP Coder 0.3"
    monkeypatch.setattr(launch, "ROOT", newer)
    assert "now opens" in launch.ensure_shortcut() and str(newer / "APProcessor.command") in made.read_text(
        encoding="utf-8"
    )


def test_a_file_of_the_persons_own_on_the_mac_desktop_is_never_replaced(launch, monkeypatch, tmp_path):
    desk = tmp_path / "Desktop"
    desk.mkdir()
    (desk / "AP Coder.command").write_text("#!/bin/bash\necho mine\n", encoding="utf-8")
    monkeypatch.setattr(launch, "MAC", True)
    monkeypatch.setattr(launch, "desktop", lambda: desk)
    assert "AP Coder.command" in launch.ensure_shortcut()  # says where to start AP Coder instead
    assert (desk / "AP Coder.command").read_text(encoding="utf-8") == "#!/bin/bash\necho mine\n"


# --- A start while an AP Coder already runs ---------------------------------------------------------------------


def _quiet_setup(launch, monkeypatch, installed=False, self_check_ok=True):
    """Everything but the step under test stands still; returns (servers started, self-checks run, clean-ups)."""
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: ("clear", None))
    monkeypatch.setattr(launch, "ensure_packages", lambda state: ("ok", "Packages: all 13 in place", installed))
    monkeypatch.setattr(launch, "ensure_models", lambda first, state: None)
    monkeypatch.setattr(launch, "backup_before_update", lambda taking_over=False: None)  # (test_releases.py's own)
    monkeypatch.setattr(launch, "ensure_shortcut", lambda: "")
    monkeypatch.setattr(launch, "lm_studio_line", lambda status=None: ("info", "LM Studio: not running"))
    monkeypatch.setattr(launch, "page_reader_line", lambda: ("info", "Page reader: -"))
    monkeypatch.setattr(launch, "chat_test_line", lambda state, force=False, status=None: None)
    monkeypatch.setattr(launch, "setup_check_lines", lambda: [("ok", "Setup checks: -")])
    started: list[list[str]] = []
    monkeypatch.setattr(launch, "start_dashboard", lambda rest, state: started.append(rest) or 0)
    checks: list[int] = []
    result = (True, "Self-check OK: 10 of 10") if self_check_ok else (False, "Self-check FAILED: FAIL a.pdf")
    monkeypatch.setattr(launch, "self_check", lambda: checks.append(1) or result)
    cleaned: list[list[Path]] = []
    monkeypatch.setattr(launch.upgrade, "clean_up", lambda root, data, old, say: cleaned.append(old) or 12_000_000)
    return started, checks, cleaned


def test_an_older_dashboard_still_running_is_stopped_not_opened(launch, monkeypatch, capsys):
    """It was opened as if it were this version: the person saw the old version while this one was half set up."""
    started, _, _ = _quiet_setup(launch, monkeypatch)
    from_port = []
    monkeypatch.setattr(launch.running, "take_over", lambda root, version, ports, data, say, build="", here_only=False:
                        from_port.append(ports) or ("clear", None))  # fmt: skip
    monkeypatch.setattr(launch, "open_browser", lambda url: pytest.fail("opened the old dashboard"))
    args, rest = launch.parse(["--port", "8597"])
    assert launch.run(args, rest) == 0 and started
    assert 8597 in from_port[0] and 8501 in from_port[0]


def test_an_older_dashboard_on_the_next_free_port_is_looked_for_too(launch):
    """AP Coder 0.1 started its dashboard on the first free port from 8501 (a second double-click of start.bat started
    a second one on 8502) and recorded none of them: only 8501 was looked at, so one could keep running on the data
    beside the new version."""
    assert set(range(8501, 8511)) <= set(launch.candidate_ports([], {}))
    assert launch.candidate_ports(["--port", "8597"], {"port": 8600})[:2] == [8597, 8600]


def test_the_same_version_running_is_only_opened(launch, monkeypatch):
    _quiet_setup(launch, monkeypatch)
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: ("open", 8597))
    monkeypatch.setattr(launch, "ensure_packages", lambda state: pytest.fail("set up again"))
    opened: list[str] = []
    monkeypatch.setattr(launch, "open_browser", opened.append)
    assert launch.run(*launch.parse([])) == 0 and opened == ["http://127.0.0.1:8597"]


def test_an_older_version_that_cannot_be_stopped_stops_this_start(launch, monkeypatch, capsys):
    started, _, _ = _quiet_setup(launch, monkeypatch)
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: ("blocked", 8501))
    assert launch.run(*launch.parse([])) == 1 and not started
    assert "Close the old AP Coder window, then start again" in capsys.readouterr().out


# --- An update is said, checked, and cleaned up after --------------------------------------------------------------


def test_an_update_in_the_same_folder_is_said_and_checked(launch, monkeypatch, capsys):
    """The fingerprint was stored but never compared: an update skipped the self-check."""
    started, checks, _ = _quiet_setup(launch, monkeypatch)
    launch.save_state({"setup_done": True, "fingerprint": "0ld", "version": "0.1.0", "build": "2026-09-01T10:00:00",
                       "self_check": {"ok": True, "at": "2026-09-01 10:05"}})  # fmt: skip
    assert launch.run(*launch.parse([])) == 0
    out = capsys.readouterr().out
    assert "Updated AP Coder from 0.1.0 (2026-09-01) to 0.2.0 (build b2b2b2b, 2026-10-11)" in out and checks == [1]
    state = launch.load_state()
    assert state["version"] == "0.2.0" and state["fingerprint"] == launch.fingerprint()
    assert launch.run(*launch.parse([])) == 0 and checks == [1]  # the next start: nothing new


def test_an_update_unzipped_over_an_ap_coder_from_before_the_launcher_is_said(launch, monkeypatch, capsys):
    """An AP Coder from before scripts/launch.py (install.bat, or by hand) kept no launcher state: only its .venv says
    which version it was. Unzipped over it, the update was never said."""
    _quiet_setup(launch, monkeypatch)
    monkeypatch.setattr(launch, "registered_version", lambda: "0.1.0")
    assert launch.run(*launch.parse(["--venv=reused"])) == 0
    assert "Updated AP Coder from 0.1.0 to 0.2.0 (build b2b2b2b, 2026-10-11)" in capsys.readouterr().out
    monkeypatch.setattr(launch, "registered_version", lambda: "0.2.0")  # registered again: the next start
    assert launch.run(*launch.parse(["--venv=reused"])) == 0 and "Updated" not in capsys.readouterr().out


def test_an_update_from_another_folder_takes_over_and_cleans_up_after_its_self_check(launch, monkeypatch, tmp_path,
                                                                                      capsys):  # fmt: skip
    started, checks, cleaned = _quiet_setup(launch, monkeypatch)
    old = tmp_path / "AP Coder 0.1"
    (old / "ap_coder").mkdir(parents=True)
    (old / "scripts").mkdir()
    (old / "scripts" / "launch.py").write_text("", encoding="utf-8")
    (old / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    paths.record_install(paths.install_identity(old))
    args, rest = launch.parse(["--venv=created"])
    assert launch.run(args, rest) == 0
    out = capsys.readouterr().out
    assert "Updated AP Coder from 0.1.0 to 0.2.0 (build b2b2b2b, 2026-10-11)" in out and checks == [1]
    assert paths.current_install()["folder"] == str(launch.ROOT)
    assert cleaned == [[old]] and "Cleaned up the older AP Coder: 12 MB freed" in out
    assert (launch.ROOT / ".ap_coder_install.json").exists()


def test_the_older_install_is_kept_while_the_self_check_fails(launch, monkeypatch, tmp_path, capsys):
    _, _, cleaned = _quiet_setup(launch, monkeypatch, self_check_ok=False)
    old = tmp_path / "AP Coder 0.1"
    (old / "ap_coder").mkdir(parents=True)
    (old / "scripts").mkdir()
    (old / "scripts" / "launch.py").write_text("", encoding="utf-8")
    (old / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    paths.record_install(paths.install_identity(old))
    assert launch.run(*launch.parse(["--venv=created"])) == 0
    assert cleaned == [] and f"kept in {old} until the self-check passes" in capsys.readouterr().out


def test_on_the_company_server_the_previous_version_is_kept_for_going_back(launch, monkeypatch, tmp_path, capsys):
    """Server mode (D-100): ``server-update`` sets up the new folder with this launcher, and ``server-update --back``
    needs the previous folder whole (its .venv too): the launcher keeps it, even after a passed self-check."""
    _, _, cleaned = _quiet_setup(launch, monkeypatch)
    monkeypatch.setenv("AP_SERVER_MODE", "1")
    old = tmp_path / "AP Coder 0.1"
    (old / "ap_coder").mkdir(parents=True)
    (old / "scripts").mkdir()
    (old / "scripts" / "launch.py").write_text("", encoding="utf-8")
    (old / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    paths.record_install(paths.install_identity(old))
    assert launch.run(*launch.parse(["--venv=created"])) == 0
    assert cleaned == [] and f"The previous AP Coder is kept in {old}" in capsys.readouterr().out


def test_an_ap_coder_0_1_folder_whose_data_moved_out_is_still_cleaned_up(launch, monkeypatch, tmp_path, capsys):
    """AP Coder 0.1 kept no record of itself: it was found only from its data folder (``<folder>/private``). The
    start moved that data out first, so the older folder (and its 1 GB .venv) was never cleaned up: not on this
    start, nor on a later one after a failed self-check."""
    monkeypatch.delenv("AP_PRIVATE_DIR")
    home = tmp_path / "APCoder"
    monkeypatch.setattr(launch, "ensure_data_folder",
                        lambda: launch.upgrade.settle_data_folder(launch.ROOT, launch.say, default=home))  # fmt: skip
    old = tmp_path / "AP Coder 0.1"
    (old / "ap_coder").mkdir(parents=True)
    (old / "scripts").mkdir()
    (old / "scripts" / "launch.py").write_text("", encoding="utf-8")
    (old / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    (old / "private").mkdir()
    (old / "private" / "ap_coder.db").write_text("the data", encoding="utf-8")
    paths.write_user_settings(data_dir=str(old / "private"))  # all AP Coder 0.1 recorded
    _, _, cleaned = _quiet_setup(launch, monkeypatch, self_check_ok=False)
    assert launch.run(*launch.parse(["--venv=created"])) == 0
    assert (home / "ap_coder.db").read_text(encoding="utf-8") == "the data" and cleaned == []
    assert f"kept in {old} until the self-check passes" in capsys.readouterr().out
    _, _, cleaned = _quiet_setup(launch, monkeypatch)
    assert launch.run(*launch.parse(["--check"])) == 0 and cleaned == [[old]]


def test_an_older_ap_coder_run_by_hand_and_stopped_by_this_start_brings_its_data(launch, monkeypatch, tmp_path, capsys):
    """AP Coder before the launcher, run by hand (``python -m ap_coder dashboard``): its data in its own private/,
    nothing recorded. Its dashboard was stopped by this start, yet the new version started on an empty database and
    left the older folder, data and .venv as they were (found by updating over PR #1's main for real)."""
    monkeypatch.delenv("AP_PRIVATE_DIR")
    home = tmp_path / "APCoder"
    monkeypatch.setattr(launch, "ensure_data_folder",
                        lambda: launch.upgrade.settle_data_folder(launch.ROOT, launch.say, default=home))  # fmt: skip
    old = tmp_path / "AP_Processer-main"
    (old / "ap_coder").mkdir(parents=True)
    (old / "start.sh").write_text("", encoding="utf-8")
    (old / "pyproject.toml").write_text('[project]\nname = "ap-coder"\nversion = "0.1.0"\n', encoding="utf-8")
    (old / "private").mkdir()
    (old / "private" / "ap_coder.db").write_text("the data", encoding="utf-8")
    _, _, cleaned = _quiet_setup(launch, monkeypatch, self_check_ok=False)
    monkeypatch.setattr(launch.running, "stopped", [str(old)])  # its dashboard, stopped by this start
    assert launch.run(*launch.parse(["--venv=created"])) == 0
    out = capsys.readouterr().out
    assert (home / "ap_coder.db").read_text(
        encoding="utf-8"
    ) == "the data"  # before the dashboard starts, self-check or not
    assert "Updated AP Coder from 0.1.0" in out and cleaned == []
    _, _, cleaned = _quiet_setup(launch, monkeypatch)
    assert launch.run(*launch.parse(["--check"])) == 0 and cleaned == [[old]]


def test_an_older_ap_coder_closed_before_the_update_next_to_this_one_is_taken_over(launch, monkeypatch, tmp_path,
                                                                                   capsys):  # fmt: skip
    """Not running, not on record, no desktop shortcut (a Mac, Linux): the older folder next to this one kept its data
    (run by hand: in its private/) and its .venv, and could be started by mistake on the updated data."""
    monkeypatch.delenv("AP_PRIVATE_DIR")
    home = tmp_path / "APCoder"
    monkeypatch.setattr(launch, "ensure_data_folder",
                        lambda: launch.upgrade.settle_data_folder(launch.ROOT, launch.say, default=home))  # fmt: skip
    old = tmp_path / "APProcessor"
    (old / "ap_coder").mkdir(parents=True)
    (old / "APProcessor.command").write_text("", encoding="utf-8")
    (old / "pyproject.toml").write_text('[project]\nname = "ap-coder"\nversion = "0.1.0"\n', encoding="utf-8")
    (old / "private").mkdir()
    (old / "private" / "ap_coder.db").write_text("the data", encoding="utf-8")
    _, _, cleaned = _quiet_setup(launch, monkeypatch)
    assert launch.run(*launch.parse(["--venv=created"])) == 0
    assert (home / "ap_coder.db").read_text(encoding="utf-8") == "the data" and cleaned == [[old]]
    assert "Updated AP Coder from 0.1.0" in capsys.readouterr().out


def test_data_that_could_not_all_be_moved_stops_the_start_plainly(launch, monkeypatch, capsys):
    started, _, _ = _quiet_setup(launch, monkeypatch)

    def stuck():
        raise launch.upgrade.DataMoveError(
            "Your data could not all be moved from A to B (in use: A/ap_coder.db).",
            "Close the program that has that file open, then start AP Coder again.",
        )

    monkeypatch.setattr(launch, "ensure_data_folder", stuck)
    assert launch.run(*launch.parse([])) == 1 and not started
    out = capsys.readouterr().out
    assert "could not all be moved" in out and "What to do: Close the program" in out


def test_a_database_made_by_a_newer_ap_coder_stops_the_start_plainly(launch, monkeypatch, tmp_path, capsys):
    started, _, _ = _quiet_setup(launch, monkeypatch)
    import sqlite3

    data = tmp_path / "private"  # AP_PRIVATE_DIR (tests/conftest.py)
    data.mkdir()
    conn = sqlite3.connect(data / "ap_coder.db")
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO settings VALUES ('schema_version', ?)", (str(SCHEMA_VERSION + 1),))
    conn.commit()
    conn.close()
    assert launch.run(*launch.parse([])) == 1 and not started
    out = capsys.readouterr().out
    assert "made by a newer AP Coder" in out and "nothing was changed" in out


def test_settings_no_longer_used_are_commented_out_and_a_code_folder_env_moves(launch, monkeypatch, tmp_path, capsys):
    _quiet_setup(launch, monkeypatch)
    data = tmp_path / "private"
    data.mkdir()
    (data / ".env").write_text("AP_REVIEWER=Ann\nAP_PAGE_READER=on\nAP_LLM_PROVIDER=local\n", encoding="utf-8")
    (launch.ROOT / ".env").write_text("AP_REVIEWER=Old\n", encoding="utf-8")
    assert launch.run(*launch.parse([])) == 0
    text = (data / ".env").read_text(encoding="utf-8")
    assert "# no longer used (AP Coder 0.2): AP_PAGE_READER=on" in text and "\nAP_REVIEWER=Ann\n" in "\n" + text
    assert "# no longer used (AP Coder 0.2): AP_LLM_PROVIDER=local" in text
    assert not (launch.ROOT / ".env").exists() and list((data / "backups").glob("from-*/.env"))
    assert "no longer used" in capsys.readouterr().out


def test_a_settings_file_that_cannot_be_changed_never_stops_the_start(launch, monkeypatch, tmp_path, capsys):
    """A read-only (or open) .env with settings no longer used stopped every start with a traceback."""
    started, _, _ = _quiet_setup(launch, monkeypatch)
    data = tmp_path / "private"
    data.mkdir()
    (data / ".env").write_text("AP_PAGE_READER=on\n", encoding="utf-8")
    (launch.ROOT / ".env").write_text("AP_REVIEWER=Old\n", encoding="utf-8")

    def refused(*args, **kwargs):
        raise PermissionError(13, "Access is denied", str(data / ".env"))

    monkeypatch.setattr(launch.envfile, "retire", refused)
    monkeypatch.setattr(launch.upgrade.shutil, "move", refused)
    assert launch.run(*launch.parse([])) == 0 and started
    out = capsys.readouterr().out
    assert "can't be changed" in out and "Traceback" not in out


def test_leftovers_of_an_older_version_unzipped_over_are_removed(launch, monkeypatch, capsys):
    _quiet_setup(launch, monkeypatch)
    stamp = paths.file_sha256(launch.ROOT / "ap_coder" / "BUILD")  # (the list is this code's own, B-2380)
    manifest = {
        "version": "0.2.0",
        "built": "2026-10-11T09:00:00",
        "files": {"ap_coder/x.py": "0" * 64, "ap_coder/BUILD": stamp, "scripts/launch.py": "0" * 64},
    }
    (launch.ROOT / "bundle_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (launch.ROOT / "ap_coder" / "x.py").write_text("", encoding="utf-8")
    (launch.ROOT / "ap_coder" / "retired.py").write_text("", encoding="utf-8")
    assert launch.run(*launch.parse([])) == 0
    assert not (launch.ROOT / "ap_coder" / "retired.py").exists() and (launch.ROOT / "ap_coder" / "x.py").exists()
    assert "1 file the older version left" in capsys.readouterr().out


# --- An older folder started by mistake ---------------------------------------------------------------------------


def _install(folder: Path, version: str, current: bool = True) -> Path:
    """Another AP Coder ``version`` in ``folder``, recorded as installed (the current one by default)."""
    (folder / "ap_coder").mkdir(parents=True)
    (folder / "scripts").mkdir()
    (folder / "scripts" / "launch.py").write_text("", encoding="utf-8")
    (folder / "pyproject.toml").write_text(f'[project]\nname = "ap-coder"\nversion = "{version}"\n', encoding="utf-8")
    paths.record_install(paths.install_identity(folder), current=current)
    return folder


def _first_phase(launch, monkeypatch) -> dict:
    """The double-click's first phase, up to where it would set up (``bootstrap``) or take over (``take_over``)."""
    reached: dict = {"bootstrap": [], "take_over": [], "asked": []}
    monkeypatch.setattr(launch, "take_lock", lambda: True)
    monkeypatch.setattr(launch, "in_venv", lambda: False)
    monkeypatch.setattr(launch, "bootstrap", lambda argv: reached["bootstrap"].append(argv) or 0)
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: reached["take_over"].append(a) or ("clear", None))
    monkeypatch.setattr(launch.running, "find", lambda ports, data: [])
    monkeypatch.setattr(launch, "keep_open", lambda: None)
    monkeypatch.delenv("AP_NO_PAUSE", raising=False)
    monkeypatch.setattr(launch.sys, "stdin", SimpleNamespace(isatty=lambda: True))  # someone at the window
    return reached


def _answers(launch, monkeypatch, reached: dict, answer: str) -> None:
    def ask(question):
        reached["asked"].append(question)
        return answer

    monkeypatch.setattr(launch, "input", ask, raising=False)


def test_an_older_folder_started_by_mistake_sets_up_and_starts_nothing(launch, monkeypatch, tmp_path, capsys):
    """D-231: a ZIP or bundle older than the AP Coder installed (unzipped again, an old folder double-clicked) sets up
    nothing and starts nothing: it says which one is installed, and where, to use its shortcut."""
    newest = _install(tmp_path / "AP Coder 0.3", "0.3.0")
    reached = _first_phase(launch, monkeypatch)
    assert launch.main(["--port", "8502"]) == 0
    assert reached == {"bootstrap": [], "take_over": [], "asked": []}
    out = capsys.readouterr().out
    assert f"AP Coder 0.3.0 is installed in {newest}: use its shortcut. Nothing was set up or started here." in out
    # This older folder (an older bundle unzipped again by mistake) is on record: the newest cleans it up.
    assert paths.current_install()["folder"] == str(newest)
    assert any(paths.same_folder(e["folder"], launch.ROOT) for e in paths.installs())


def test_an_older_folder_started_by_mistake_opens_the_newest_when_it_runs(launch, monkeypatch, tmp_path, capsys):
    newest = _install(tmp_path / "AP Coder 0.3", "0.3.0")
    _first_phase(launch, monkeypatch)
    server = SimpleNamespace(port=8503, folder=str(newest))
    monkeypatch.setattr(launch.running, "find", lambda ports, data: [server])
    monkeypatch.setattr(launch.running, "judge", lambda srv, root, version, build="", data=None: "newer")
    opened: list[str] = []
    monkeypatch.setattr(launch, "open_browser", opened.append)
    assert launch.main([]) == 0 and opened == ["http://127.0.0.1:8503"]
    out = capsys.readouterr().out
    assert f"AP Coder 0.3.0 is installed in {newest}: use its shortcut." in out and "Nothing new was started" in out


def test_a_database_a_newer_ap_coder_made_stops_before_anything_is_set_up(launch, monkeypatch, tmp_path, capsys):
    """B-2377: a ZIP older than the data folder's database (the newer AP Coder's folder deleted, or never recorded)
    made .venv and downloaded its packages, a few hundred MB, before saying it does not open that database. It is
    asked first, with sqlite alone (no packages yet), and nothing is set up."""
    import sqlite3

    reached = _first_phase(launch, monkeypatch)
    store = launch.ROOT / "ap_coder" / "core" / "store"
    store.mkdir(parents=True)
    (store / "_base.py").write_text(f"SCHEMA_VERSION = {SCHEMA_VERSION}  # this folder's code\n", encoding="utf-8")
    data = tmp_path / "private"  # AP_PRIVATE_DIR (tests/conftest.py)
    data.mkdir()
    conn = sqlite3.connect(data / "ap_coder.db")
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO settings VALUES ('schema_version', ?)", (str(SCHEMA_VERSION + 1),))
    conn.commit()
    conn.close()
    assert launch.main([]) == 1 and reached["bootstrap"] == []
    out = capsys.readouterr().out
    assert f"was made by a newer AP Coder (database version {SCHEMA_VERSION + 1}; AP Coder 0.2.0 knows" in out
    assert "nothing was changed" in out and not (data / "ap_coder.db-wal").exists()


def test_a_database_on_a_network_path_has_its_version_read(launch, monkeypatch, tmp_path):
    """B-2377's early read of the database's version, on a data folder on a Windows network path or a mapped drive
    (``resolve`` makes it ``\\\\server\\share``): ``file://fileserver/...`` is refused by SQLite ("invalid uri
    authority"), so a newer AP Coder's database read as no version and was not stopped early. It is named as
    ``peek.read_only_uri`` names it (B-2569, B-3808): the launcher's own words, no package needed."""
    import sqlite3

    from ap_coder.core.store import peek

    unc = PureWindowsPath(r"\\fileserver\home$\pat\APCoder\ap_coder.db")
    database = SimpleNamespace(is_file=lambda: True, name="ap_coder.db", resolve=lambda: unc,
                               with_name=lambda name: tmp_path / name)  # fmt: skip
    opened = []

    def connect(target, *args, **kwargs):
        opened.append(str(target))
        raise sqlite3.OperationalError("not there")

    monkeypatch.setattr(launch.sqlite3, "connect", connect)
    assert launch.recorded_schema(database) is None
    assert opened == [peek.read_only_uri(unc, "mode=ro&immutable=1")]


def test_a_database_whose_path_cannot_be_resolved_reads_as_no_version(launch, tmp_path):
    """A network path that goes away while the launcher looks (``resolve`` raises): the early version read answers no
    version, as it did before its address was made for a network path (B-3808, B-3811), rather than stopping the
    launcher."""

    def gone():
        raise OSError(64, "The specified network name is no longer available")

    database = SimpleNamespace(is_file=lambda: True, name="ap_coder.db", resolve=gone,
                               with_name=lambda name: tmp_path / name)  # fmt: skip
    assert launch.recorded_schema(database) is None


@pytest.mark.parametrize("path", [
    PurePosixPath("/srv/AP Coder/a#b ?c %20 100% Montréal/ap_coder.db"),  # as before (B-3808), on Windows too (B-3883)
    PureWindowsPath(r"C:\Users\pat\AP Coder\Québec #2\ap_coder.db"),
    PureWindowsPath(r"\\fileserver\home$\pat\APCoder\ap_coder.db"),  # a mapped drive resolves to one
    PureWindowsPath(r"\\10.0.0.5\partagé\Fournisseurs (2026)\ap_coder.db"),
    PureWindowsPath(r"\\localhost\c$\APCoder\ap_coder.db"),
    PureWindowsPath(r"\\?\UNC\fileserver\share\ap_coder.db"),
    PureWindowsPath(r"\\?\C:\APCoder\ap_coder.db"),
])  # fmt: skip
@pytest.mark.parametrize("wal", [False, True])
def test_the_launchers_address_is_the_one_peek_makes(launch, monkeypatch, tmp_path, path, wal):
    """The launcher's own copy of ``peek.read_only_uri`` (it runs before the packages are there, B-3808) names every
    database as that function does, local or on a network path, with or without a ``-wal`` file beside it: a change to
    one is made to the other."""
    import sqlite3

    from ap_coder.core.store import peek

    if wal:
        (tmp_path / "ap_coder.db-wal").write_bytes(b"")
    database = SimpleNamespace(is_file=lambda: True, name="ap_coder.db", resolve=lambda: path,
                               with_name=lambda name: tmp_path / name)  # fmt: skip
    opened = []

    def connect(target, *args, **kwargs):
        opened.append(str(target))
        raise sqlite3.OperationalError("not there")

    monkeypatch.setattr(launch.sqlite3, "connect", connect)
    assert launch.recorded_schema(database) is None
    assert opened == [peek.read_only_uri(path, "mode=ro" if wal else "mode=ro&immutable=1")]


# --- A newer AP Coder than the one installed: asked first (D-231) ---------------------------------------------------


def test_a_newer_ap_coder_asks_before_it_takes_over_and_no_changes_nothing(launch, monkeypatch, tmp_path, capsys):
    """D-231: double-clicked in a new folder, a newer AP Coder asks before it takes over from the one installed (which
    it would stop, record as replaced, point the shortcut away from and clean up). No: nothing changes, the older one
    and its shortcut stay as they are."""
    older = _install(tmp_path / "AP Coder 0.1", "0.1.0")
    settings = paths.user_settings_path().read_bytes()
    reached = _first_phase(launch, monkeypatch)
    _answers(launch, monkeypatch, reached, "n")
    assert launch.main([]) == 0
    assert reached["asked"] == [
        f"AP Coder 0.1.0 is installed in {older}. Update it to 0.2.0 (build b2b2b2b, 2026-10-11)? Your invoices and "
        "settings are kept (a backup is made first). [Y/n] "
    ]
    assert reached["bootstrap"] == [] and reached["take_over"] == []
    assert paths.user_settings_path().read_bytes() == settings and paths.current_install()["folder"] == str(older)
    assert (f"Nothing was changed: AP Coder 0.1.0 in {older} stays as it is, and its shortcut still opens it."
            in capsys.readouterr().out)  # fmt: skip


@pytest.mark.parametrize("answer", ["", "y", "Yes"])
def test_a_newer_ap_coder_goes_on_when_the_update_is_wanted(launch, monkeypatch, tmp_path, answer):
    _install(tmp_path / "AP Coder 0.1", "0.1.0")
    reached = _first_phase(launch, monkeypatch)
    _answers(launch, monkeypatch, reached, answer)
    assert launch.main(["--port", "8502"]) == 0
    assert len(reached["asked"]) == 1 and reached["bootstrap"] == [["--port", "8502"]]


@pytest.mark.parametrize("how", ["--yes", "AP_NO_PAUSE", "no terminal", "demo"])
def test_a_newer_ap_coder_takes_over_without_asking_when_nobody_is_asked(launch, monkeypatch, tmp_path, how):
    """--yes, AP_NO_PAUSE=1 or nobody at the window (CI, the installer's own flags): as before, no question. A demo
    (scripts/demo.bat) never takes the install over (B-1510): nothing to ask."""
    _install(tmp_path / "AP Coder 0.1", "0.1.0")
    reached = _first_phase(launch, monkeypatch)
    _answers(launch, monkeypatch, reached, "n")
    if how == "AP_NO_PAUSE":
        monkeypatch.setenv("AP_NO_PAUSE", "1")
    elif how == "no terminal":
        monkeypatch.setattr(launch.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    elif how == "demo":
        monkeypatch.setenv("AP_DEMO", "1")
    assert launch.main(["--yes"] if how == "--yes" else []) == 0
    assert reached["asked"] == [] and len(reached["bootstrap"]) == 1


def test_the_same_build_installed_elsewhere_or_this_folder_itself_is_not_asked_about(launch, monkeypatch, tmp_path):
    reached = _first_phase(launch, monkeypatch)
    _answers(launch, monkeypatch, reached, "n")
    paths.record_install(launch.identity())  # this very folder is the current install: an update unzipped over it
    assert launch.main([]) == 0 and reached["asked"] == [] and len(reached["bootstrap"]) == 1
    copy = tmp_path / "copy"  # a copy of this build in another folder
    shutil.copytree(launch.ROOT, copy, ignore=shutil.ignore_patterns(".venv"))
    paths.record_install(paths.install_identity(copy))
    assert launch.main([]) == 0 and reached["asked"] == [] and len(reached["bootstrap"]) == 2


# --- The server -----------------------------------------------------------------------------------------------------


def test_the_server_is_started_with_serve_and_opened_once_it_is_up(launch, monkeypatch, capsys):
    cmd = launch.server_command(8597, ["--address", "0.0.0.0"])
    assert cmd[1:] == ["-m", "ap_coder", "serve", "--port", "8597", "--no-browser", "--address", "0.0.0.0"]
    script = "import time; print('starting', flush=True); print('AP Coder is running at http://127.0.0.1:8597', " \
             "flush=True); time.sleep(0.5); print('bye', flush=True)"  # fmt: skip
    monkeypatch.setattr(launch, "server_command", lambda port, rest: [sys.executable, "-c", script])
    monkeypatch.setattr(launch.running, "health", lambda port, timeout=1.0: None)
    opened: list[str] = []
    monkeypatch.setattr(launch, "open_browser", opened.append)
    assert launch.start_dashboard(["--port", "8597"], {}) == 0
    assert opened == ["http://127.0.0.1:8597"]
    out = capsys.readouterr().out
    assert out.index("AP Coder is running at") < out.index("bye")  # its output is shown as it comes


def test_a_server_that_answers_its_health_check_is_opened_without_the_line(launch, monkeypatch):
    script = "import time; time.sleep(1.5)"
    monkeypatch.setattr(launch, "server_command", lambda port, rest: [sys.executable, "-c", script])
    monkeypatch.setattr(launch.running, "health", lambda port, timeout=1.0: {"app": "ap-coder"})
    opened: list[str] = []
    monkeypatch.setattr(launch, "open_browser", opened.append)
    assert launch.start_dashboard(["--port", "8597"], {}) == 0 and opened == ["http://127.0.0.1:8597"]


# --- A wheelhouse that doesn't fit this computer ----------------------------------------------------------------


def _wheelhouse(launch, *names: str) -> None:
    folder = launch.ROOT / "wheelhouse"
    folder.mkdir(exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"")


WINDOWS_ONLY = ("numpy-2.3.0-cp311-cp311-win_amd64.whl", "numpy-2.3.0-cp312-cp312-win_amd64.whl",
                "pandas-2.3.0-cp311-cp311-win_amd64.whl", "pandas-2.3.0-cp312-cp312-win_amd64.whl",
                "openpyxl-3.1.5-py2.py3-none-any.whl")  # fmt: skip


def _computer(launch, monkeypatch, system: str, version: tuple[int, int], tags: list[str]):
    monkeypatch.setattr(launch, "this_computer", lambda: system)
    monkeypatch.setattr(launch.sys, "version_info", (*version, 0, "final", 0))
    monkeypatch.setattr(launch, "here_tags", lambda: set(tags))


def test_a_windows_wheelhouse_on_a_mac_is_said_in_one_plain_message(launch, monkeypatch):
    """The tester: a Mac with Python 3.14 and the bundle of an older Windows build. pip failed with an unclear error."""
    _wheelhouse(launch, *WINDOWS_ONLY)
    _computer(launch, monkeypatch, "mac", (3, 14), ["cp314-cp314-macosx_14_0_arm64", "py3-none-any"])
    assert launch.wheelhouse_misfit() == (
        "This package folder (wheelhouse) was built for Windows, Python 3.11/3.12; this computer is a Mac with "
        "Python 3.14. Use the bundle built for Macs (build it with --mac)"
    )
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["pandas>=2.1"], "Missing: ap_coder"))
    monkeypatch.setattr(launch, "pip_install", lambda args: pytest.fail("pip ran"))
    with pytest.raises(launch.SetupError) as exc:
        launch.ensure_packages({})
    assert "built for Windows, Python 3.11/3.12" in str(exc.value) and "nothing was installed" in str(exc.value)


def test_a_wheelhouse_for_another_python_says_which_to_install(launch, monkeypatch):
    _wheelhouse(launch, *WINDOWS_ONLY)
    _computer(launch, monkeypatch, "windows", (3, 14), ["cp314-cp314-win_amd64", "py3-none-any"])
    message = launch.wheelhouse_misfit()
    assert "built for Windows, Python 3.11/3.12; this computer has Python 3.14" in message
    assert "install Python 3.12" in message and "--python 3.14" in message
    # The tester's case: what to do agrees with it (it said to unzip "the bundle built for this computer", which this
    # one is: only its Python differs).
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["pandas>=2.1"], "Missing: ap_coder"))
    with pytest.raises(launch.SetupError) as exc:
        launch.ensure_packages({})
    assert "Install Python 3.12" in exc.value.hint and "bundle built for this computer" not in exc.value.hint


def test_a_32_bit_python_on_64_bit_windows_is_told_to_install_the_64_bit_one(launch, monkeypatch):
    """B-1538: a 32-bit Python on a 64-bit laptop (python.org's plain "Windows installer" was 32-bit for years) was
    told "this computer (win_amd64, Python 3.12) can't use it. Use a bundle built for it (--platform win_amd64)":
    the bundle it had. No bundle can be built for it (OCR has no 32-bit Windows packages): the 64-bit Python can."""
    _wheelhouse(launch, *WINDOWS_ONLY)
    _computer(launch, monkeypatch, "windows", (3, 12), ["cp312-cp312-win32", "py3-none-any"])
    message = launch.wheelhouse_misfit()
    assert "32-bit" in message and "64-bit" in message and "install Python 3.12" in message
    assert "--platform" not in message


def test_a_wheelhouse_that_fits_says_nothing(launch, monkeypatch):
    _wheelhouse(launch, *WINDOWS_ONLY)
    _computer(launch, monkeypatch, "windows", (3, 12), ["cp312-cp312-win_amd64", "py3-none-any"])
    assert launch.wheelhouse_misfit() == "" and launch.pip_source()[0] == "--no-index"
    (launch.ROOT / "wheelhouse").rename(launch.ROOT / "elsewhere")
    _wheelhouse(launch, "openpyxl-3.1.5-py2.py3-none-any.whl")  # nothing binary to judge by
    assert launch.wheelhouse_misfit() == ""


def test_with_the_internet_allowed_a_misfit_wheelhouse_falls_back_to_pypi(launch, monkeypatch, capsys):
    _wheelhouse(launch, *WINDOWS_ONLY)
    _computer(launch, monkeypatch, "mac", (3, 14), ["cp314-cp314-macosx_14_0_arm64", "py3-none-any"])
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    assert launch.pip_source() == []
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["pandas>=2.1"], ""))
    calls: list[list[str]] = []
    monkeypatch.setattr(launch, "pip_install", lambda args: calls.append(args) or True)
    with pytest.raises(launch.SetupError):  # (pip "installed" nothing: still missing)
        launch.ensure_packages({})
    assert calls and "Installing from the internet (PyPI) instead" in capsys.readouterr().out


def test_a_wheelhouse_copied_into_the_wheelhouse_folder_is_used_and_judged(launch, monkeypatch):
    """An older bundle's wheelhouse copied over the folder lands in wheelhouse/wheelhouse: it was not looked at, so
    pip found nothing and the start listed every package as missing instead of saying what the wheels fit."""
    nested = launch.ROOT / "wheelhouse" / "wheelhouse"
    nested.mkdir(parents=True)
    for name in WINDOWS_ONLY:
        (nested / name).write_bytes(b"")
    _computer(launch, monkeypatch, "windows", (3, 14), ["cp314-cp314-win_amd64", "py3-none-any"])
    assert "built for Windows, Python 3.11/3.12; this computer has Python 3.14" in launch.wheelhouse_misfit()
    assert launch.pip_source() == ["--no-index", "--find-links", str(nested)]
    _computer(launch, monkeypatch, "windows", (3, 12), ["cp312-cp312-win_amd64", "py3-none-any"])
    assert launch.wheelhouse_misfit() == ""


def _wheels_in(folder: Path, names=WINDOWS_ONLY) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"")
    return folder


@pytest.mark.parametrize("where", [".wheelhouse", "wheelhouse (1)", "Wheelhouse-old", "APProcessor/wheelhouse",
                                   ".wheelhouse/wheelhouse"])  # fmt: skip
def test_a_wheelhouse_under_a_near_miss_name_is_found_and_judged(launch, monkeypatch, where, capsys):
    """The tester had the older bundle's wheels in ".wheelhouse": not seen at all, so the start said "Missing
    packages: ..." (no wheelhouse here) instead of what the wheels were built for. One folder of wheels under a
    near-miss name (or one level deeper, after a double unzip) is used, and said once."""
    found = _wheels_in(launch.ROOT / where)
    _computer(launch, monkeypatch, "windows", (3, 14), ["cp314-cp314-win_amd64", "py3-none-any"])
    assert launch.wheelhouse_dir() == found and launch.pip_source() == ["--no-index", "--find-links", str(found)]
    assert "built for Windows, Python 3.11/3.12; this computer has Python 3.14" in launch.wheelhouse_misfit()
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["pandas>=2.1"], "Missing: ap_coder"))
    monkeypatch.setattr(launch, "pip_install", lambda args: pytest.fail("pip ran"))
    with pytest.raises(launch.SetupError) as exc:
        launch.ensure_packages({})
    assert "built for Windows" in str(exc.value) and "Missing packages" not in str(exc.value)
    assert f"Using the package folder {Path(where)}" in capsys.readouterr().out


def test_several_near_miss_wheelhouses_are_named_not_guessed(launch, monkeypatch):
    _wheels_in(launch.ROOT / ".wheelhouse")
    _wheels_in(launch.ROOT / "wheelhouse (1)")
    (launch.ROOT / "wheelhouse").mkdir()  # empty: the bundle's own was deleted
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["pandas>=2.1"], ""))
    monkeypatch.setattr(launch, "pip_install", lambda args: pytest.fail("pip ran"))
    with pytest.raises(launch.SetupError) as exc:
        launch.ensure_packages({})
    assert ".wheelhouse" in str(exc.value) and "wheelhouse (1)" in str(exc.value)
    assert "rename it to wheelhouse" in exc.value.hint
    _wheels_in(launch.ROOT / "wheelhouse")  # the bundle's own is there: it is the one used, nothing to ask
    assert launch.wheelhouse_dir() == launch.ROOT / "wheelhouse"


def test_a_wheelhouse_that_does_not_fit_is_said_once_not_twice(launch, monkeypatch, capsys):
    """The first phase said what the manifest claims ("built for Python 3.12"), then the second what the wheels say
    ("built for Windows, Python 3.11/3.12"): two different messages. The wheels are judged once, in the second."""
    _wheelhouse(launch, *WINDOWS_ONLY)
    manifest = {"version": "0.2.0", "built": "2026-10-11T09:00:00", "targets": ["this computer (linux-x86_64, "
                                                                                 "Python 3.12)"]}  # fmt: skip
    (launch.ROOT / "bundle_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(launch, "sys", SimpleNamespace(version_info=(3, 14, 0), version="3.14.0 (main)",
                                                       executable="/usr/bin/python3.14", platform="linux"))  # fmt: skip
    monkeypatch.setattr(launch.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(launch, "ensure_venv", lambda python="", rebuild=False: "created")
    monkeypatch.setattr(launch, "find_python", lambda versions: None)  # only Python 3.14 on this computer
    monkeypatch.setattr(launch.subprocess, "call", lambda cmd: 1)
    assert launch.bootstrap([]) == 1
    assert "Note: this offline bundle" not in capsys.readouterr().out
    (launch.ROOT / "wheelhouse").rename(launch.ROOT / "elsewhere")  # no wheels to judge by: the manifest's word
    assert launch.bootstrap([]) == 1
    assert "Note: this offline bundle has packages for Python 3.12, not for Python 3.14" in capsys.readouterr().out


def test_a_full_disk_is_said_plainly_not_as_missing_packages(launch, monkeypatch, tmp_path):
    """pip stopped on a full disk (the new .venv is made while the older one still takes its 1 GB): the start said
    the wheelhouse "has no openai, pandas, ... for Python 3.12" and to install Python 3.12, which it was."""
    _wheelhouse(launch, "openpyxl-3.1.5-py2.py3-none-any.whl")
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["pandas>=2.1", "openai>=1.68"], ""))
    lines = ["Processing ./wheelhouse/pandas-3.0.6-cp312-cp312-manylinux_2_28_x86_64.whl\n",
             "ERROR: Could not install packages due to an OSError: [Errno 28] No space left on device\n"]  # fmt: skip

    class Pip:
        def __init__(self, *args, **kwargs):
            self.stdout = iter(lines)

        def wait(self):
            return 1

    monkeypatch.setattr(launch.subprocess, "Popen", Pip)
    old = tmp_path / "AP Coder 0.1"
    (old / ".venv" / "lib").mkdir(parents=True)
    (old / ".venv" / "lib" / "big.bin").write_bytes(b"v" * 3_000_000)
    paths.record_install({"folder": str(old), "version": "0.1.0"}, current=False)
    with pytest.raises(launch.SetupError) as exc:
        launch.ensure_packages({})
    assert "disk is full" in str(exc.value) and "has no" not in exc.value.hint
    assert f"{old / '.venv'} (3 MB)" in exc.value.hint


# --- A .venv on a Python the bundle has no packages for ----------------------------------------------------------


def _venv_made_with(launch, version: str) -> None:
    (launch.VENV / "pyvenv.cfg").write_text(f"home = /usr/bin\nversion = {version}.1\n", encoding="utf-8")
    launch.VENV_PY.parent.mkdir(parents=True, exist_ok=True)
    launch.VENV_PY.write_text("", encoding="utf-8")


def test_a_venv_on_a_python_without_packages_is_rebuilt_with_one_that_has_them(launch, monkeypatch, capsys):
    _venv_made_with(launch, "3.14")
    monkeypatch.setattr(launch, "fitting_pythons", lambda: ["3.11", "3.12"])
    monkeypatch.setattr(launch, "venv_fits_probe", lambda: False)  # .venv's own answer: it can't be set up
    monkeypatch.setattr(launch, "sys", SimpleNamespace(version_info=(3, 12, 4), version="3.12.4 (main)",
                                                       executable="/usr/bin/python3.12", platform="linux"))  # fmt: skip
    made: list = []
    monkeypatch.setattr(launch, "ensure_venv", lambda python="", rebuild=False: made.append(rebuild) or "recreated")
    monkeypatch.setattr(launch.subprocess, "call", lambda cmd: 0)
    assert launch.bootstrap([]) == 0 and made == [True]
    assert "made with Python 3.14" in capsys.readouterr().out


def test_a_python_without_packages_hands_over_to_one_that_has_them(launch, monkeypatch, capsys):
    monkeypatch.setattr(launch, "fitting_pythons", lambda: ["3.12"])
    monkeypatch.setattr(launch, "sys", SimpleNamespace(version_info=(3, 14, 0), version="3.14.0 (main)",
                                                       executable="/usr/bin/python3.14", platform="linux"))  # fmt: skip
    monkeypatch.setattr(launch, "find_python", lambda versions: ("/usr/bin/python3.12", "3.12"))
    monkeypatch.setattr(launch, "ensure_venv", lambda python="", rebuild=False: pytest.fail("made .venv with 3.14"))
    calls: list = []
    monkeypatch.setattr(launch.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    assert launch.bootstrap(["--port", "8502"]) == 0
    assert calls[0][0] == "/usr/bin/python3.12" and calls[0][-2:] == ["--port", "8502"]
    assert "using Python 3.12" in capsys.readouterr().out


def test_the_double_clicks_quick_check_keeps_a_venv_that_works(launch, monkeypatch):
    _venv_made_with(launch, "3.14")
    monkeypatch.setattr(launch, "fitting_pythons", lambda: ["3.12"])
    monkeypatch.setattr(launch.sys, "version_info", (3, 14, 0, "final", 0))
    monkeypatch.setattr(launch, "find_python", lambda versions: ("/usr/bin/python3.12", "3.12"))
    monkeypatch.setattr(launch, "missing_packages", lambda extras: ([], ""))
    assert launch.venv_fits()  # everything is in place: kept, whatever its Python
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["pandas>=2.1"], ""))
    assert not launch.venv_fits()  # it can't be set up, and a Python that can is installed
    monkeypatch.setattr(launch, "find_python", lambda versions: None)
    assert launch.venv_fits()  # no better Python here: kept (the setup says what to do)
    monkeypatch.setattr(launch.sys, "version_info", (3, 12, 0, "final", 0))
    monkeypatch.setattr(launch, "find_python", lambda versions: pytest.fail("looked for another Python"))
    assert launch.venv_fits()


def test_the_double_click_asks_the_venv_before_using_it():
    bat = (ROOT / "APProcessor.bat").read_text(encoding="ascii")
    assert '".venv\\Scripts\\python.exe" scripts\\launch.py --venv-ok' in bat
    command = (ROOT / "APProcessor.command").read_text(encoding="utf-8")
    assert ".venv/bin/python scripts/launch.py --venv-ok" in command


def test_an_install_set_up_by_install_bat_is_checked_before_the_older_one_is_cleaned_up(launch, monkeypatch, tmp_path):
    """The installer (install.bat in older versions, --installer now) records the setup but runs no self-check: the
    clean-up waits for one, run on the next start."""
    _, checks, cleaned = _quiet_setup(launch, monkeypatch)
    old = tmp_path / "AP Coder 0.1"
    (old / "ap_coder").mkdir(parents=True)
    (old / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    paths.record_install({"folder": str(old), "version": "0.1.0"}, current=False)
    ident = launch.identity()
    launch.save_state({"setup_done": True, "fingerprint": ident["fingerprint"], "version": "0.2.0",
                       "build": ident["build"]})  # fmt: skip
    assert launch.run(*launch.parse([])) == 0 and checks == [1] and cleaned == [[old]]


def test_a_desktop_and_shortcut_with_accents_are_read_right_on_windows(launch, monkeypatch):
    """A desktop in "C:\\Users\\José\\OneDrive - Société\\Bureau" came back mangled from PowerShell (the console's
    code page, read as ANSI): the shortcut was never made, and an AP Coder 0.1 shortcut's folder never found."""
    from tests.launcher.test_running import fake_windows_powershell

    monkeypatch.setattr(launch, "WINDOWS", True)
    desk = "C:\\Users\\José\\OneDrive - Société\\Bureau"
    monkeypatch.setattr(launch.subprocess, "run", fake_windows_powershell(desk))
    assert str(launch.desktop()) == desk
    target = "/Users/José/Données/AP Coder 0.1/APProcessor.bat"  # (a path this test's computer can take apart)
    monkeypatch.setattr(launch.subprocess, "run", fake_windows_powershell(target))
    paths.write_user_settings(desktop_shortcut=True)
    monkeypatch.setattr(launch, "desktop", lambda: launch.ROOT)
    (launch.ROOT / "AP Coder.lnk").write_text("", encoding="utf-8")
    assert Path(launch.old_shortcut_folder()) == Path("/Users/José/Données/AP Coder 0.1")  # "\\" on Windows


POWERSHELL_QUOTES = "'\u2018\u2019\u201a\u201b"  # what PowerShell's tokenizer takes as a single quote


def powershell_strings(script: str) -> list[str]:
    """PowerShell's own reading of single-quoted strings: each starts and ends at any POWERSHELL_QUOTES character, two
    in a row being one inside. Returns the strings read."""
    found, i = [], 0
    while i < len(script):
        if script[i] not in POWERSHELL_QUOTES:
            i += 1
            continue
        j, text = i + 1, ""
        while True:
            if j >= len(script):
                return [*found, text + " <UNTERMINATED>"]
            if script[j] in POWERSHELL_QUOTES:
                if j + 1 < len(script) and script[j + 1] in POWERSHELL_QUOTES:
                    text, j = text + script[j], j + 2  # two in a row: one inside
                    continue
                break
            text, j = text + script[j], j + 1
        found.append(text)
        i = j + 1
    return found


def test_the_shortcut_command_keeps_a_folder_with_a_typographic_apostrophe(launch, monkeypatch):
    """B-2507: write_shortcut put each path in a PowerShell single-quoted string doubling only the ASCII apostrophe.
    PowerShell also ends such a string at a typographic one (U+2018, U+2019, U+201A, U+201B), so a folder such as
    "C:\\Users\\Zoë\\OneDrive - O’Neil & Fils\\Desktop" (Word/Outlook-style, common in company and OneDrive names)
    broke the command: no desktop shortcut, "tried again next time" at every start. Each of them is doubled."""
    root = PureWindowsPath(r"C:\Users\Zoë\OneDrive - O’Neil & Fils\AP Coder ‘0.2’")
    desk = PureWindowsPath(r"C:\Users\Zoë\OneDrive - O’Neil & Fils\Desktop")
    monkeypatch.setattr(launch, "ROOT", root)
    sent = []
    monkeypatch.setattr(launch.subprocess, "run", lambda cmd, **kw: sent.append(cmd) or SimpleNamespace(returncode=0))
    launch.write_shortcut(desk)
    strings = powershell_strings(sent[0][-1])
    assert [str(desk / "AP Coder.lnk"), str(root / "APProcessor.bat"), str(root)] == strings[:3], strings


# --- A data folder an earlier AP Coder made: set up the department's way before the server starts (D-232) ----------


def _older_folder(demo_db, own_invoice: bool) -> Path:
    from ap_coder.core.store import Store
    from tests.webclient import add_clean

    db = paths.default_db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(demo_db, db)
    if own_invoice:
        add_clean(Store(db), invoice_number="REAL-0001")
    return db


def test_an_older_folder_with_only_the_demo_invoices_is_set_up_at_the_start_and_said(launch, monkeypatch, capsys,
                                                                                     demo_db):  # fmt: skip
    """The pilot tester double-clicked GitHub's ZIP on a laptop whose data folder held an earlier AP Coder's demo
    invoices: every page, the demo in the queue, no JD Edwards. Now set up as a new folder before the server starts,
    in one line, with no question (CI too: nobody at the window)."""
    from ap_coder.core.store import Store
    from ap_coder.web import core

    started, _, _ = _quiet_setup(launch, monkeypatch)
    db = _older_folder(demo_db, own_invoice=False)
    assert launch.run(*launch.parse([])) == 0 and started == [[]]
    out = capsys.readouterr().out
    assert "Set up for JD Edwards keying: the short menu, the keying sheet; the demo invoices removed." in out
    store = Store(db)
    assert store.demo_count() == 0 and core.simple_screens(store) and store.get_setting("export_format") == "jde_keying"


@pytest.mark.parametrize("how", ["yes", "no", "--yes", "AP_NO_PAUSE", "no terminal", "server", "demo"])
def test_an_older_folder_with_invoices_of_its_own_is_asked_once_in_the_window(launch, monkeypatch, capsys, demo_db,
                                                                              how):  # fmt: skip
    """Its own invoices there: asked as the update question is, Enter for yes. --yes, AP_NO_PAUSE=1 or nobody at the
    window: not asked, the queue's card asks, as before; the company server's folder and a demo's are left alone."""
    from ap_coder.core.store import Store
    from ap_coder.web import core

    db = _older_folder(demo_db, own_invoice=True)
    asked: list[str] = []
    monkeypatch.setattr(launch, "input", lambda question: asked.append(question) or ("n" if how == "no" else ""),
                        raising=False)  # fmt: skip
    monkeypatch.delenv("AP_NO_PAUSE", raising=False)
    monkeypatch.setattr(launch.sys, "stdin", SimpleNamespace(isatty=lambda: how != "no terminal"))
    if how == "AP_NO_PAUSE":
        monkeypatch.setenv("AP_NO_PAUSE", "1")
    elif how == "server":
        monkeypatch.setenv("AP_SERVER_MODE", "1")
    elif how == "demo":
        monkeypatch.setenv("AP_DEMO", "1")
    args = launch.parse(["--yes"] if how == "--yes" else [])[0]
    launch.older_folder_setup(args)
    out = capsys.readouterr().out
    assert asked == ([core.ASK_SIMPLE] if how in ("yes", "no") else [])
    store = Store(db)
    assert core.simple_screens(store) == (how == "yes") and ("Set up for JD Edwards keying" in out) == (how == "yes")
    assert store.get_setting(core.PILOT_SETUP) == {"yes": "done", "no": "declined"}.get(how, "")
    assert len(store.list_invoices()) == 1 + store.demo_count() and store.demo_count()  # every invoice kept
    launch.older_folder_setup(args)  # the next start: asked once at most
    assert len(asked) == (1 if how in ("yes", "no") else 0)


def test_a_set_up_of_the_older_folder_that_fails_is_said_in_the_window_and_the_start_goes_on(
    launch, monkeypatch, capsys, demo_db
):
    """The set-up failed (a full disk, the database busy) and only the log knew: the window said nothing, AP Coder
    opened with every page and no JD Edwards, as if nothing had been tried. One line says it could not be done, that
    it is tried again, and where the log is; the server still starts."""
    from ap_coder.web import core

    started, _, _ = _quiet_setup(launch, monkeypatch)
    _older_folder(demo_db, own_invoice=False)

    def fails(db, ask=None):
        raise OSError("disk full")

    monkeypatch.setattr(core, "older_folder_start", fails)
    assert launch.run(*launch.parse([])) == 0 and started == [[]]
    out = capsys.readouterr().out
    assert "The set-up for JD Edwards keying could not be done, so AP Coder starts as it was." in out
    assert "tried again at the next start" in out and f"The details are in {launch.log_path()}." in out
    assert "disk full" in launch.log_path().read_text(encoding="utf-8")


# --- The data folder on record is not there any more ----------------------------------------------------------------


def test_a_data_folder_on_record_that_is_gone_is_said_when_a_new_one_is_made(launch, monkeypatch, tmp_path, capsys):
    """The data folder moved, renamed or on a drive not plugged in: the launcher made a new, empty one in its place
    without a word, and AP Coder opened as new, the invoices seemingly lost. It still makes it (renaming the folder is
    the way to a clean start), and says which folder and how to get the invoices back. Never on a first install."""
    monkeypatch.delenv("AP_PRIVATE_DIR")
    home = tmp_path / "APCoder"
    said: list[str] = []
    assert launch.upgrade.settle_data_folder(launch.ROOT, said.append, default=home) == home  # a first install
    assert said == [] and paths.read_user_settings()["data_dir"] == str(home)
    home.mkdir()  # (which the launcher does at once)
    assert launch.ensure_data_folder() == home and capsys.readouterr().out == ""  # there: nothing to say
    home.rename(tmp_path / "APCoder-old")
    assert launch.ensure_data_folder() == home and (home / "invoices").is_dir()
    out = capsys.readouterr().out
    assert f"The data folder {home} is not there any more, so a new, empty one is made." in out
    assert "moved or renamed" in out and "close AP Coder" in out and "your invoices are back" in out
    assert out.count("\n") == 1
    assert launch.ensure_data_folder() == home and capsys.readouterr().out == ""  # said once
