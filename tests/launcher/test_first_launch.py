"""Sweep 4, first launch: what a pilot tester meets on a fresh laptop in the first hour (the black window, a page
that fails, a second copy started by mistake, the Quick start, reporting a problem, the next step on the welcome and
Import pages, and the dashboard's words)."""

from __future__ import annotations

import html
import io
import json
import logging
import re
import sys
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ap_coder.core.config import Settings
from ap_coder.core.store import Store
from ap_coder.ops import cli
from ap_coder.web.app import create_app
from tests.conftest import ROOT
from tests.scripts import load_script

# --- B-240: the AP Coder window fills with technical lines once a scan is read -----------------------------------


def test_the_window_shows_warnings_only_even_after_the_ocr_engine_turns_the_root_logger_to_info():
    """Importing rapidocr (the OCR engine) sets the root logger to INFO: from then on the black window printed
    "2026-10-20 03:31:57,765 INFO ap_coder.ai.pipeline: local model could not suggest accounts ..." for every
    invoice, and "AI reviewer: invoice 1 postponed" every minute."""
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    root.handlers = []
    try:
        shown = io.StringIO()
        cli.configure_logging(verbose=False, stream=shown)
        root.setLevel(logging.INFO)  # what `import rapidocr` does
        logging.getLogger("ap_coder.ai.pipeline").info("local model could not suggest accounts")
        logging.getLogger("ap_coder.ai.page_worker").warning("page reader: invoice 3 could not be read")
        assert "could not suggest" not in shown.getvalue()
        assert "invoice 3 could not be read" in shown.getvalue()  # a real problem is still said

        root.handlers = []
        verbose = io.StringIO()
        cli.configure_logging(verbose=True, stream=verbose)  # -v: everything, as before
        logging.getLogger("ap_coder.ai.pipeline").info("local model could not suggest accounts")
        assert "could not suggest" in verbose.getvalue()
    finally:
        root.handlers, level = saved
        root.setLevel(level)


# --- B-241: a page that fails shows a bare "Internal Server Error" ------------------------------------------------


def _app_that_fails(tmp_path):
    s = Settings()
    app = create_app(replace(s, llm=replace(s.llm, provider="off")), Store(tmp_path / "private" / "ap_coder.db"))

    @app.get("/boom")
    def boom():
        raise RuntimeError("database is locked")

    @app.post("/boom")
    def boom_post():
        raise RuntimeError("database is locked")

    return TestClient(app, base_url="http://localhost", raise_server_exceptions=False)


def test_a_page_that_fails_says_what_to_do_in_the_dashboard_with_the_details_folded_away(tmp_path, caplog):
    """An error no page expected answered with the bare text "Internal Server Error": no menu, no way back, no word
    on what to do."""
    from ap_coder.web.errors import error_log_path

    client = _app_that_fails(tmp_path)
    with caplog.at_level(logging.ERROR):
        page = client.get("/boom", headers={"accept": "text/html"})
    assert page.status_code == 500 and page.headers["content-type"].startswith("text/html")
    text = page.text
    assert "Something went wrong" in text and "What to do" in text
    assert 'href="/review"' in text and 'class="nav' in text  # the menu is there: the tester can carry on
    assert "Report a problem" in text
    assert "<details" in text and "RuntimeError: database is locked" in text  # for IT, folded away
    assert "Traceback" not in text
    window = [r.getMessage() for r in caplog.records]
    assert any("A page failed (GET /boom): RuntimeError: database is locked" in m for m in window)  # one line
    assert "Traceback" in error_log_path().read_text(encoding="utf-8")  # the full details, for IT
    assert str(error_log_path()) in text

    answer = client.post("/boom", headers={"X-AP-Coder": "1", "accept": "application/json"})
    assert answer.status_code == 500
    assert answer.json()["ok"] is False and "try again" in answer.json()["error"].lower()


def test_a_page_that_fails_still_answers_when_the_page_frame_itself_fails(tmp_path, monkeypatch):
    """The error page is drawn with the menu, which reads the database: when that is what failed, a plain page."""
    from ap_coder.web import core

    client = _app_that_fails(tmp_path)
    monkeypatch.setattr(core, "rail", lambda store: (_ for _ in ()).throw(RuntimeError("disk I/O error")))
    page = client.get("/boom", headers={"accept": "text/html"})
    assert page.status_code == 500 and "Something went wrong" in page.text and "href='/review'" in page.text
    assert "What to do:" in page.text and "Report a problem" in page.text


# --- The launcher (scripts/launch.py) ---------------------------------------------------------------------------


@pytest.fixture
def launch(tmp_path, monkeypatch):
    """scripts/launch.py, as an offline bundle's copy in its own folder (as tests/launcher/test_launch_update.py loads
    it)."""
    module = load_script("launch", "ap_script_launch_sweep4")
    here = tmp_path / "AP Coder 0.2"
    (here / "ap_coder").mkdir(parents=True)
    (here / "scripts").mkdir()
    (here / "pyproject.toml").write_text('[project]\nname = "ap-coder"\nversion = "0.2.0"\n', encoding="utf-8")
    (here / "bundle_manifest.json").write_text(
        json.dumps({"version": "0.2.0", "built": "2026-10-11T09:00:00"}), encoding="utf-8"
    )
    venv = here / ".venv"
    venv.mkdir()
    monkeypatch.setattr(module, "ROOT", here)
    monkeypatch.setattr(module, "VENV", venv)
    monkeypatch.setattr(module, "VENV_PY", venv / "bin" / "python")
    monkeypatch.setattr(module, "STATE", venv / "ap_coder_launcher.json")
    monkeypatch.setattr(module, "WINDOWS", False)
    monkeypatch.setattr(module, "MAC", False)
    return module


# --- B-242: a second copy that can't set itself up stops the AP Coder that works --------------------------------


def test_a_copy_that_cannot_set_itself_up_leaves_the_running_ap_coder_alone(launch, monkeypatch, capsys):
    """A second folder (GitHub's ZIP, or a bundle unzipped without its wheelhouse) double-clicked while AP Coder ran:
    it stopped the running AP Coder ("stopping it, so this version takes over"), then said "Missing packages" and
    stopped too, leaving the tester with no AP Coder at all."""
    core = ["fastapi>=0.110", "pandas>=2.0"]
    monkeypatch.setattr(launch, "pip_source", lambda: None)  # no wheelhouse, and the internet is not allowed
    monkeypatch.setattr(launch.check_deps, "requirements", lambda extras=(): list(core))
    monkeypatch.setattr(launch.check_deps, "problem", lambda requirement: "not installed")
    stopped: list[int] = []
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: stopped.append(1) or ("clear", None))
    monkeypatch.setattr(launch.running, "find", lambda ports, data: ["the AP Coder on port 8501"])
    assert launch.run(*launch.parse([])) == 1
    out = capsys.readouterr().out
    assert not stopped, "the running AP Coder was stopped by a copy that could not start"
    assert "Missing packages: fastapi, pandas" in out and "What to do:" in out
    assert "The AP Coder already open was left running" in out

    monkeypatch.setattr(launch.running, "find", lambda ports, data: [])  # nothing open: nothing said about one
    assert launch.run(*launch.parse([])) == 1 and "left running" not in capsys.readouterr().out


def test_a_copy_that_can_set_itself_up_still_takes_over(launch, monkeypatch):
    monkeypatch.setattr(launch, "pip_source", lambda: ["--no-index", "--find-links", "wheelhouse"])
    monkeypatch.setattr(launch.check_deps, "problem", lambda requirement: "not installed")
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: ("blocked", 8501))  # (stops the start here)
    assert launch.cannot_set_up() is None
    assert launch.run(*launch.parse([])) == 1  # it went on to take over


# --- What the launcher's window says, read by someone who is not a developer -------------------------------------


def _readiness(launch, monkeypatch, reachable: bool):
    status = SimpleNamespace(reachable=reachable, active=False, server="LM Studio")
    monkeypatch.setattr(launch, "chat_status", lambda: status)
    monkeypatch.setattr(launch, "page_reader_line", lambda: ("warn", "Page reader: OvisOCR2 isn't running"))
    monkeypatch.setattr(launch, "setup_check_lines", lambda: [("ok", "Setup checks: -")])
    return launch.readiness(("ok", "Packages: all 15 in place"), None)


def test_the_readiness_summary_has_no_developer_words_and_one_lm_studio_line_with_what_to_do(launch, monkeypatch):
    """It said "Python 3.12.3 (.venv)", then "· LM Studio: not running (optional …)" right above "! Page reader:
    OvisOCR2 isn't running in LM Studio …": optional or not, two lines on one thing, and neither said how to start
    it."""
    lines = _readiness(launch, monkeypatch, reachable=False)
    texts = [t for _, t in lines]
    assert texts[0] == f"Python {sys.version.split()[0]}" and not any(".venv" in t for t in texts)
    studio = [(level, t) for level, t in lines if "LM Studio" in t]
    assert len(studio) == 1, studio
    level, text = studio[0]
    assert level == "warn" and "isn't running" in text and "Developer tab → Start server" in text
    assert "optional" not in text

    texts = [t for _, t in _readiness(launch, monkeypatch, reachable=True)]  # LM Studio runs: the reader's own line
    assert "Page reader: OvisOCR2 isn't running" in texts


def test_the_demos_window_says_only_what_matters_to_a_demo(launch, monkeypatch, capsys):
    """D-446: demo.bat's window warned that LM Studio isn't running and that no GL accounts were imported: the demo asks
    no model and brings its own accounts. Those lines stay in an ordinary start's window, and the release check's."""
    asked: list[int] = []
    status = SimpleNamespace(reachable=False, active=False, server="LM Studio")
    monkeypatch.setattr(launch, "chat_status", lambda: asked.append(1) or status)
    monkeypatch.delenv("AP_REFERENCE_DIR", raising=False)
    monkeypatch.delenv("AP_DEMO_MODELS", raising=False)
    monkeypatch.setenv("AP_DEMO", "1")
    lines = [*launch.readiness(("ok", "Packages: all 15 in place"), {}), ("warn", "Scans: one engine"),
             ("ok", "Self-check OK: 10 of 10 sample invoices read right")]  # fmt: skip
    launch.print_summary(lines)
    said = capsys.readouterr().out
    assert not asked and not any(word in said for word in ("LM Studio", "OvisOCR2", "GL accounts", "JD Edwards"))
    assert "Packages" not in said and "Scans: one engine" in said and "Self-check OK" in said
    assert "Packages: all 15 in place" in launch.log_path().read_text(encoding="utf-8")  # kept for IT

    monkeypatch.setenv("AP_DEMO_MODELS", "1")
    assert any("LM Studio" in text for _level, text in launch.readiness(("ok", "Packages"), None))
    monkeypatch.delenv("AP_DEMO")
    ordinary = launch.readiness(("ok", "Packages"), None)
    assert any("LM Studio" in text for _level, text in ordinary) and ("info", launch.NO_GL_YET) in ordinary


def test_the_demos_first_start_says_what_happens_how_long_and_what_to_do(launch, monkeypatch, capsys):
    """D-446: said once, by the process that opened the window; not again once it is set up."""
    monkeypatch.setenv("AP_DEMO", "1")
    monkeypatch.setattr(launch, "team_server_instead", lambda rest, set_up=False: None)
    monkeypatch.setattr(launch, "installed_already", lambda args, rest: None)
    monkeypatch.setattr(launch, "offer_update", lambda args, argv: None)
    monkeypatch.setattr(launch, "bootstrap", lambda argv: 0)
    monkeypatch.setattr(launch, "LOCK", launch.ROOT / ".lock")
    monkeypatch.setattr(launch, "pip_source", lambda: [])
    monkeypatch.setenv(launch.LOCK_HELD_ENV, "")  # (put back after the test: main sets it)
    try:
        assert launch.main([]) == 0
        said = capsys.readouterr().out
        assert "about 230 MB" in said and "2 to 10 minutes" in said
        assert "Leave this window open" in said and "scripts/demo.command again" in said
        assert launch.main([]) == 0  # (LOCK_HELD_ENV is this process's own: still the window's)
        monkeypatch.setenv(launch.LOCK_HELD_ENV, "1")  # the second phase
        capsys.readouterr()
        assert launch.main([]) == 0 and "First start" not in capsys.readouterr().out
        launch.save_state({"setup_done": True})
        monkeypatch.setenv(launch.LOCK_HELD_ENV, "")
        assert launch.main([]) == 0 and "First start" not in capsys.readouterr().out
    finally:
        launch.release_lock()


@pytest.mark.parametrize("windows, name", [(True, "scripts\\my_invoices.bat"), (False, "scripts/my_invoices.command")])
def test_ones_own_invoices_are_started_again_from_their_own_file(launch, monkeypatch, windows, name):
    """B-4451: started by scripts/my_invoices, every message named the demo's file, which opens the made-up invoices."""
    monkeypatch.setattr(launch, "WINDOWS", windows)
    monkeypatch.setenv("AP_DEMO", "1")
    monkeypatch.setenv("AP_MY_INVOICES", "1")
    assert launch.launcher_name() == name and name in launch.network_advice()


@pytest.mark.parametrize("windows, name", [(True, "scripts\\demo.bat"), (False, "scripts/demo.command")])
def test_a_demo_that_stops_names_the_demos_own_file_to_start_again(launch, monkeypatch, capsys, windows, name):
    """B-4321: the demo's messages said "double-click APProcessor.bat again", which opens the person's own AP Coder on
    their own data, not the demo."""
    monkeypatch.setattr(launch, "WINDOWS", windows)
    monkeypatch.setenv("AP_DEMO", "1")
    hints = [launch.network_advice(), launch.file_in_use_error().hint, launch.path_too_long_error().hint]
    assert all(name in hint and "APProcessor" not in hint for hint in hints), hints
    launch.failed(launch.disk_full_error())
    assert f"and double-click {name} again" in capsys.readouterr().out
    launch.failed(launch.SetupError("An Intel Python.", launch.ROSETTA_HINT.format(root="here")))
    launch.unexpected(RuntimeError("made up"))
    said = capsys.readouterr().out
    assert said.count(f"double-click {name} again") == 2 and "APProcessor" not in said and "start AP Coder" not in said
    monkeypatch.delenv("AP_DEMO")
    launch.unexpected(RuntimeError("made up"))
    assert "What to do: start AP Coder again." in capsys.readouterr().out
    hints = [launch.network_advice(), launch.file_in_use_error().hint, launch.path_too_long_error().hint]
    assert all("APProcessor" in hint and name not in hint for hint in hints), hints


def test_a_disk_too_full_for_the_venv_is_said_as_that(launch, monkeypatch):
    """B-4323: with no room for .venv the start said "Reinstall Python 3.12"."""
    monkeypatch.setattr(launch, "venv_works", lambda: False)
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
    monkeypatch.setattr(launch.shutil, "disk_usage", lambda folder: SimpleNamespace(free=2_000_000))
    with pytest.raises(launch.SetupError, match="the disk is full") as stopped:
        launch.ensure_venv()
    assert "Free up space" in stopped.value.hint and "Python 3.12" not in stopped.value.hint
    monkeypatch.setattr(launch.shutil, "disk_usage", lambda folder: SimpleNamespace(free=2_000_000_000))
    with pytest.raises(launch.SetupError, match="Could not create the .venv folder"):
        launch.ensure_venv()


def test_a_later_start_names_no_command_line_option(launch, monkeypatch, capsys):
    """It said "Self-check OK at setup (2026-10-20 03:29); --check runs it again": an option only a command line
    can give."""
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: ("clear", None))
    monkeypatch.setattr(launch, "cannot_set_up", lambda: None)
    monkeypatch.setattr(launch, "ensure_packages", lambda state: ("ok", "Packages: all 15 in place", False))
    monkeypatch.setattr(launch, "ensure_data_folder", lambda: launch.VENV.parent / "data")
    monkeypatch.setattr(launch, "ensure_models", lambda first, state: None)
    monkeypatch.setattr(launch, "ensure_shortcut", lambda: "")
    monkeypatch.setattr(launch, "readiness", lambda packages, state, force=False: [packages])
    monkeypatch.setattr(launch, "start_dashboard", lambda rest, state: 0)
    monkeypatch.setattr(launch, "self_check", lambda: (True, "Self-check OK: 10 of 10"))
    assert launch.run(*launch.parse(["--venv=created"])) == 0
    capsys.readouterr()
    assert launch.run(*launch.parse([])) == 0
    out = capsys.readouterr().out
    assert "Self-check OK at setup" in out and "--check" not in out and "reusing .venv" not in out


def test_a_failed_self_check_keeps_its_details_in_the_log_instead_of_asking_for_a_command(launch, monkeypatch,
                                                                                           capsys):  # fmt: skip
    """It said "For the details run  python scripts/pilot_check.py  in scripts\\terminal.bat, and send its output to
    whoever set up the pilot": a command line for the tester, though the self-check had just printed those details."""
    from ap_coder.core import paths

    bad = "FAIL a.pdf\n       grand_total: 1 (expected 2)\n\n9 of 10 sample invoices read right.\n"
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=bad, stderr=""))
    assert launch.self_check() == (False, "Self-check FAILED: FAIL a.pdf")
    logged = (paths.user_settings_path().parent / "logs" / "launch.log").read_text(encoding="utf-8")
    assert "grand_total: 1 (expected 2)" in logged  # the whole output, for IT

    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: ("clear", None))
    monkeypatch.setattr(launch, "cannot_set_up", lambda: None)
    monkeypatch.setattr(launch, "ensure_packages", lambda state: ("ok", "Packages: all 15 in place", False))
    monkeypatch.setattr(launch, "ensure_data_folder", lambda: launch.VENV.parent / "data")
    monkeypatch.setattr(launch, "ensure_models", lambda first, state: None)
    monkeypatch.setattr(launch, "ensure_shortcut", lambda: "")
    monkeypatch.setattr(launch, "readiness", lambda packages, state, force=False: [packages])
    monkeypatch.setattr(launch, "start_dashboard", lambda rest, state: 0)
    capsys.readouterr()
    assert launch.run(*launch.parse(["--venv=created"])) == 0
    out = capsys.readouterr().out
    assert "AP Coder still starts" in out and "python " not in out and "terminal.bat" not in out
    assert "Report a problem" in out and "launch.log" in out


def test_installing_shows_progress_in_plain_words_and_keeps_pips_lines_in_the_log(launch, monkeypatch, capsys):
    """The first start printed pip's own lines, one per package: "Looking in links: …", "Processing ./wheelhouse/
    pandas-3.0.6-cp312-…whl" and a "Successfully installed …" line of sixty names."""
    from ap_coder.core import paths

    (launch.ROOT / "wheelhouse").mkdir()
    (launch.ROOT / "wheelhouse" / "openpyxl-3.1.5-py2.py3-none-any.whl").write_bytes(b"")
    lines = ["Looking in links: wheelhouse\n",
             "Processing ./wheelhouse/pandas-3.0.6-cp312-cp312-manylinux_2_28_x86_64.whl\n",
             "Collecting openpyxl>=3.1\n",
             "Installing collected packages: et-xmlfile, openpyxl, pandas\n",
             "Successfully installed et-xmlfile-2.0.0 openpyxl-3.1.5 pandas-3.0.6\n",
             "WARNING: The script f2py is installed in '/x/.venv/bin' which is not on PATH.\n",
             "ERROR: Could not find a version that satisfies the requirement nope\n"]  # fmt: skip

    class Pip:
        def __init__(self, *args, **kwargs):
            self.stdout = iter(lines)

        def wait(self):
            return 0

    monkeypatch.setattr(launch.subprocess, "Popen", Pip)
    assert launch.pip_install(["pandas"])
    out = capsys.readouterr().out
    assert "Processing" not in out and "Looking in links" not in out and "Collecting" not in out
    assert "et-xmlfile" not in out and "Installed 3 packages." in out
    assert "ERROR: Could not find a version" in out  # what went wrong is still said
    logged = (paths.user_settings_path().parent / "logs" / "launch.log").read_text(encoding="utf-8")
    assert "Processing ./wheelhouse/pandas" in logged and "Successfully installed et-xmlfile" in logged


def test_a_dashboard_that_stops_on_its_own_says_so_and_what_to_do(launch, monkeypatch, capsys):
    """B-244: when the dashboard stopped on its own (it crashed, or something ended it), the window said nothing, then
    APProcessor.bat printed "AP Coder stopped. The message above says what to do." with no message above."""
    monkeypatch.setattr(launch, "server_command", lambda port, rest: [sys.executable, "-c", "raise SystemExit(3)"])
    monkeypatch.setattr(launch.running, "health", lambda port, timeout=1.0: None)
    monkeypatch.setattr(launch, "open_browser", lambda url: pytest.fail("opened"))  # a server that stopped: no page
    assert launch.start_dashboard(["--port", "8597"], {}) == 3
    out = capsys.readouterr().out
    assert "AP Coder stopped on its own" in out and "What to do:" in out
    assert "double-click" in out and "Report a problem" in out and "launch.log" in out


def test_the_server_window_does_not_repeat_the_address_with_ctrl_c(launch, monkeypatch, capsys):
    """Under the launcher the window said "Starting AP Coder: … close it to stop.", then "Dashboard: http://127.0.0.1:
    8501  (Ctrl+C here to stop)", then "AP Coder is running at http://127.0.0.1:8501"."""
    output = [
        "Dashboard: http://127.0.0.1:8501  (Ctrl+C here to stop)\n",
        "AP Coder is running at http://127.0.0.1:8501\n",
    ]

    class Server:
        def __init__(self, *args, **kwargs):
            self.stdout = iter(output)
            self.returncode = 0
            self._polls = 0

        def poll(self):
            self._polls += 1
            return None if self._polls < 3 else 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(launch.subprocess, "Popen", Server)
    monkeypatch.setattr(launch, "free_port", lambda: 8501)
    monkeypatch.setattr(launch, "open_browser", lambda url: None)
    monkeypatch.setattr(launch.running, "health", lambda port, timeout=1.0: False)
    launch.start_dashboard([], {})
    out = capsys.readouterr().out
    assert "Ctrl+C" not in out and "AP Coder is running at http://127.0.0.1:8501" in out


# --- The dashboard -------------------------------------------------------------------------------------------------


def _client(store):
    s = Settings()
    app = create_app(replace(s, llm=replace(s.llm, provider="off")), store, start_reader=False)
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def fresh(tmp_path):
    """A new laptop: nothing imported, nothing processed."""
    return Store(tmp_path / "private" / "ap_coder.db")


# --- Reporting a problem, without a command line ---------------------------------------------------------------


def test_report_a_problem_gives_both_reports_to_copy_without_a_command_line(demo_db, tmp_path, monkeypatch):
    """Help (and the guides) asked the tester to open scripts\\terminal.bat and type `python -m ap_coder doctor` and
    `python -m ap_coder share-report`: the reports a problem report needs were behind a command line."""
    import shutil

    target = tmp_path / "private" / "ap_coder.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(demo_db, target)
    client = _client(Store(target))
    text = client.get("/help/report").text
    assert "Report a problem" in text and "Describe it in words" in text
    assert 'data-url="/help/report/setup"' in text  # the setup report comes after the page (B-520)
    assert "AP Coder doctor report" in client.get("/help/report/setup").text  # as `doctor` writes it
    assert "AP Coder run summary (redacted)" in text  # the share report, as `share-report` writes it
    assert "data-copy-from" in text and "python -m" not in text and "terminal.bat" not in text
    assert "dashboard-errors.log" in text and "launch.log" in text  # where the details of a failure are
    assert "-> " not in text.split("AP Coder run summary")[1].split("</textarea>")[0]  # no GL codes unless asked
    help_page = client.get("/help").text
    assert 'href="/help/report"' in help_page


def test_report_a_problem_on_a_new_laptop_says_there_is_nothing_to_summarise_yet(fresh):
    client = _client(fresh)
    text = client.get("/help/report").text
    assert "No invoices processed yet" in text
    assert "AP Coder doctor report" in client.get("/help/report/setup").text


# --- The Quick start: one printable page, in the docs and in the dashboard -----------------------------------------

QUICK_START = ROOT / "docs" / "QUICK_START.md"


def _dashboard_words(*clients) -> str:
    """Every word the dashboard shows: the pages of the first hour as drawn, and its templates and page modules (a
    button shown only after an action), HTML entities read. Not the Quick start page itself."""
    web = ROOT / "ap_coder" / "web"
    files = [*web.glob("templates/*.html"), *web.glob("pages/*.py"), *web.glob("*.py"), *web.glob("static/js/*.js")]
    texts = [f.read_text(encoding="utf-8") for f in files if f.name != "help_quick_start.html"]
    for client in clients:
        for url in ("/review", "/process", "/accounts", "/settings/review", "/settings/reading", "/exports", "/help"):
            texts.append(client.get(url).text)
        # The Quick start page's own buttons (its Print): the buttons only, not the guide's text naming them.
        texts += re.findall(r"<button\b.*?</button>", client.get("/help/quick-start").text, re.S)
    return re.sub(r"\s+", " ", html.unescape("\n".join(texts)))


def test_the_quick_start_names_only_buttons_and_pages_the_dashboard_has(fresh, demo_db):
    """Bold in the Quick start is the name of a page or a button, word for word (B-203: a guide named a button the
    app doesn't have). "N" stands for a number the button shows."""
    text = QUICK_START.read_text(encoding="utf-8")
    named = [re.sub(r"\s+", " ", n) for n in re.findall(r"\*\*(.+?)\*\*", text, re.S)]
    assert len(named) > 20
    words = _dashboard_words(_client(fresh), _client(Store(demo_db)))
    missing = [n for n in named if not all(part in words for part in re.split(r"\s+N\b\s*", n) if part)]
    assert missing == []


def test_the_quick_start_is_one_short_page_in_plain_words():
    text = QUICK_START.read_text(encoding="utf-8")
    assert len(re.findall(r"(?m)^[0-6]\. ", text)) == 7  # step 0: start LM Studio (B-505)
    for jargon in ("python", "venv", "pip ", "AP_", ".env", "terminal.bat", "manager"):
        assert jargon not in text, jargon


def test_the_quick_start_is_a_printable_page_under_help(fresh):
    client = _client(fresh)
    page = client.get("/help/quick-start")
    assert page.status_code == 200
    text = html.unescape(page.text)
    assert "<h2>The first steps</h2>" in text
    assert "<ol" in page.text and "Save tax setup" in text and "Report a problem" in text
    assert "data-print" in page.text  # the Print button
    css = client.get("/static/app.css").text
    assert "@media print" in css and ".rail" in css.split("@media print", 1)[1]  # printed without the menu
    assert 'href="/help/quick-start"' in client.get("/help").text
    assert 'href="/help/quick-start"' in client.get("/review").text  # the welcome page


# --- The first hour: the next step is always one obvious button ---------------------------------------------------


def _title(page: str) -> str:
    return re.search(r'<h1 class="apc-title">(.*?)</h1>', page, re.S).group(1)


def _next_step(page: str) -> str:
    """The "Next step" card of a page ("" when there is none)."""
    found = re.search(r'<section class="card next-step".*?</section>', page, re.S)
    return found.group(0) if found else ""


def test_the_welcome_page_leads_through_name_gl_accounts_and_first_invoices_one_button_at_a_time(fresh, monkeypatch):
    """The welcome page listed seven steps with three buttons of equal weight under them ("GL accounts & tax",
    "Import invoices", "Your name"), greeted "Good morning, root" (the computer login) and said "Optional: start LM
    Studio's server" under a row saying OvisOCR2 must run: nothing said which to do first."""
    from ap_coder.core import paths
    from ap_coder.core.store import load_sample_setup
    from ap_coder.web import core

    monkeypatch.delenv("AP_REVIEWER", raising=False)
    monkeypatch.setattr(core, "login", lambda: "jsmith")
    client = _client(fresh)
    assert "Start LM Studio" in _next_step(client.get("/review").text)  # step 0 first (B-529), then:
    from ap_coder.web.pages import process

    monkeypatch.setattr(process, "lm_studio_step", lambda store, settings: ("ok", process.LM_STUDIO, "ready"))

    page = client.get("/review").text
    card = _next_step(page)
    assert "Add your name" in card and 'class="btn primary" href="/settings/review"' in card
    assert "jsmith" not in _title(page)  # no "Good morning, jsmith" before a name is given
    assert "Optional: start LM Studio" not in page
    for href in ("/accounts", "/accounts?tab=tax", "/settings/review", "/process"):  # (LM Studio: done, above)
        assert f'href="{href}"' in page.split("Getting started", 1)[1], href  # each step to do opens its page

    paths.write_user_settings(reviewer="Pat Tester")
    page = client.get("/review").text
    card = _next_step(page)
    assert "Import your GL accounts" in card and 'href="/accounts"' in card
    assert 'action="/review/sample-gl"' in card and "Use the sample GL accounts" in card  # or look around first
    assert "Pat" in _title(page)

    load_sample_setup(fresh)
    card = _next_step(client.get("/review").text)
    assert "Add your first invoices" in card and 'class="btn primary" href="/process"' in card


def test_import_invoices_shows_the_next_step_until_it_is_its_own(fresh, monkeypatch):
    """Import invoices showed a disabled "Process uploaded invoices" and "Finish the setup first (GL accounts)": the
    name, asked first on the welcome page, was a link at the foot of the Setup card."""
    from ap_coder.core import paths
    from ap_coder.core.store import load_sample_setup

    monkeypatch.delenv("AP_REVIEWER", raising=False)
    client = _client(fresh)
    from ap_coder.web.pages import process

    monkeypatch.setattr(process, "lm_studio_step", lambda store, settings: ("ok", process.LM_STUDIO, "ready"))
    assert "Add your name" in _next_step(client.get("/process").text)

    paths.write_user_settings(reviewer="Pat Tester")
    load_sample_setup(fresh)
    page = client.get("/process").text
    assert _next_step(page) == ""  # the next step is this page's own: choose files
    assert "Start here" in page and "demo invoices" not in page.lower()  # (offered in Settings only: D-221)


def test_the_review_queue_asks_for_a_name_while_approvals_carry_the_computer_login(demo_db, tmp_path, monkeypatch):
    """With invoices in the queue and no name given, nothing said that approvals were recorded under "root"."""
    import shutil

    from ap_coder.core import paths
    from ap_coder.web import core

    monkeypatch.delenv("AP_REVIEWER", raising=False)
    monkeypatch.setattr(core, "login", lambda: "jsmith")
    target = tmp_path / "private" / "ap_coder.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(demo_db, target)
    client = _client(Store(target))
    page = client.get("/review").text
    assert "Approvals are recorded under jsmith" in page and 'href="/settings/review"' in page
    paths.write_user_settings(reviewer="Pat Tester")
    assert "Approvals are recorded under" not in client.get("/review").text


# --- The dashboard's words: no file names of the code, settings files or commands for the tester -------------------


def _visible(page: str) -> str:
    """The words a person reads: no tags, scripts or styles."""
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    return html.unescape(re.sub(r"<[^>]+>", " ", page))


def test_help_and_settings_send_the_tester_to_pages_not_to_files_of_the_code(fresh, monkeypatch):
    """Help said "Settings file: .env in the data folder"; Settings → About "see docs/GETTING_STARTED.md in the code
    folder"; Settings → Review "(docs/PILOT.md, "What is sent over the network")". (As the tester's two kinds of
    install, GitHub's ZIP and the offline bundle: About's Updating paragraph names a guide of the code folder only to
    the readers who have one, a git checkout's developer and the server's IT, B-3602.)"""
    from ap_coder.web.pages import settings as settings_page

    client = _client(fresh)
    for kind in ("zip", "bundle"):
        monkeypatch.setattr(settings_page, "install_kind", lambda folder=None, kind=kind: kind)
        for url in ("/help", "/settings/about", "/settings/review", "/review", "/process", "/accounts"):
            page = re.sub(r'<details[^>]*id="whats-new".*?</details>', "", client.get(url).text, flags=re.S)  # (notes)
            text = _visible(page)
            for jargon in ("docs/", ".env in", "python -m", "terminal.bat", "AP_REVIEWER"):
                assert jargon not in text, (kind, url, jargon)
    about = client.get("/settings/about").text
    assert 'href="/help/quick-start"' in about and 'href="/help/report"' in about
    assert "Logs" in _visible(client.get("/help").text)  # where IT finds the details


def test_help_names_the_pages_by_the_names_the_menu_gives_them():
    """B-243: Help's answer on emails said they wait "under Emails that need a person on Process invoices": the page
    is called Import invoices (renamed; the answer kept the old name, as B-203's guide did)."""
    from ap_coder.ops.help import FAQ
    from ap_coder.web.pages import PAGES

    titles = {p.title for p in PAGES}
    assert "Add invoices" in titles and "Process invoices" not in titles  # (Import invoices before D3)
    for question, answer in FAQ:
        for old in ("Process invoices", "Load sample setup"):  # former names of a page and a button
            assert old not in answer, (question, old)
