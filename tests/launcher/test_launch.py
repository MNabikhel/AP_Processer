"""The one-button launcher (scripts/launch.py, behind APProcessor.bat / APProcessor.command): it sets up only
what is missing, says what is ready, and never starts a second copy of a dashboard that is already running."""

from __future__ import annotations

import functools
import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.scripts import load_script

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def launch(tmp_path, monkeypatch):
    module = load_script("launch", "ap_script_launch")
    venv = tmp_path / ".venv"
    venv.mkdir()
    monkeypatch.setattr(module, "VENV", venv)
    monkeypatch.setattr(module, "VENV_PY", venv / "bin" / "python")
    monkeypatch.setattr(module, "STATE", venv / "ap_coder_launcher.json")
    monkeypatch.setattr(module, "WINDOWS", False)
    return module


# --- Packages: only what is missing -----------------------------------------------------------------------------


WHEELHOUSE = ["--no-index", "--find-links", "wheelhouse"]


def _fake_pip(launch, monkeypatch, missing: list[str], self_problem: str = "", fails: set[str] = frozenset(),
              source: list[str] | None = WHEELHOUSE):  # fmt: skip
    """pip that "installs" what it is asked for (except ``fails``) from ``source`` (the bundle's wheelhouse by
    default); records each call."""
    monkeypatch.setattr(launch, "pip_source", lambda: source)
    calls: list[list[str]] = []
    left = {"missing": list(missing), "self": self_problem}

    def pip_install(args):
        calls.append(list(args))
        if any(a in fails for a in args) or (args[-1].startswith(".[") and "ocr" in args[-1] and fails):
            return False
        if "-e" in args:  # the folder with its packages (without the OCR add-on when that fails)
            left["self"] = ""
            left["missing"] = [r for r in left["missing"] if fails and launch.is_ocr(r)]
        else:
            left["missing"] = [r for r in left["missing"] if r not in args]
        return True

    monkeypatch.setattr(launch, "pip_install", pip_install)
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (list(left["missing"]), left["self"]))
    return calls


def test_nothing_is_installed_when_everything_is_in_place(launch, monkeypatch):
    calls = _fake_pip(launch, monkeypatch, [])
    level, text, installed = launch.ensure_packages({})
    assert (level, installed, calls) == ("ok", False, []) and text.endswith(" needed, all in place: nothing to install")


def test_only_the_missing_package_is_installed(launch, monkeypatch):
    calls = _fake_pip(launch, monkeypatch, ["openpyxl>=3.1"])
    level, text, installed = launch.ensure_packages({})
    assert calls == [["openpyxl>=3.1"]]  # not the whole list, not ap_coder again
    assert level == "ok" and installed and "installed what was missing" in text


UPGRADING = {"--upgrade", "-U", "--force-reinstall", "--ignore-installed", "-I", "--upgrade-strategy"}


def test_a_package_already_at_the_version_needed_is_never_upgraded(launch, monkeypatch, capsys):
    """D-231: what pyproject.toml asks for is checked against what is installed; only a package missing, or below its
    minimum, is given to pip, and pip is never told to upgrade (or reinstall) anything: one already good enough, here
    or among those a missing one needs, stays as it is. Said as "2 of 4 missing", then "4 needed, all in place"."""
    installed = {"openpyxl": "3.0.10", "pandas": "2.2.0", "jinja2": "3.1.4"}  # openpyxl below 3.1; dotenv missing
    wanted = ["openpyxl>=3.1", "pandas>=2.1", "jinja2>=3.1,<4", "python-dotenv>=1.0"]
    monkeypatch.setattr(launch.check_deps, "requirements", lambda extras=(): list(wanted))
    monkeypatch.setattr(launch, "index_problem", lambda: "")  # (the package site answers)
    self_problem = {"text": ""}
    monkeypatch.setattr(launch.check_deps, "self_problem", lambda: self_problem["text"])

    def version(name):
        if name not in installed:
            raise launch.importlib.metadata.PackageNotFoundError(name)
        return installed[name]

    monkeypatch.setattr(launch.importlib.metadata, "version", version)
    monkeypatch.setattr(launch, "pip_source", lambda: [])  # GitHub's ZIP: from PyPI
    monkeypatch.setattr(launch, "refresh_registration", lambda: None)
    commands: list[list[str]] = []

    class Pip:
        def __init__(self, cmd, **kwargs):
            commands.append(list(cmd))
            asked = [a for a in cmd[cmd.index("install") + 1 :] if not a.startswith(("-", "."))]
            if "-e" in cmd:  # (AP Coder itself: pip installs what it needs that is not there)
                asked = [r for r in wanted if launch.check_deps.requirement_name(r) not in installed]
            installed.update({launch.check_deps.requirement_name(a): "9.0" for a in asked})
            self_problem["text"] = ""
            self.stdout = iter(["Successfully installed openpyxl-9.0 python-dotenv-9.0\n"])

        def wait(self):
            return 0

    monkeypatch.setattr(launch.subprocess, "Popen", Pip)
    level, text, done = launch.ensure_packages({})
    assert len(commands) == 1 and commands[0][-2:] == ["openpyxl>=3.1", "python-dotenv>=1.0"]
    assert not UPGRADING & set(commands[0]) and not any("pandas" in a or "jinja2" in a for a in commands[0])
    said = capsys.readouterr().out
    assert "Packages: 2 of 4 missing or too old: installing those (openpyxl, python-dotenv)" in said
    assert (level, done, installed["pandas"], installed["jinja2"]) == ("ok", True, "2.2.0", "3.1.4")
    commands.clear()
    assert launch.ensure_packages({}) == ("ok", "Packages: 4 needed, all in place: nothing to install", False)
    assert commands == []
    installed.pop("python-dotenv")  # a first setup: AP Coder itself too, with the packages it needs
    self_problem["text"] = "Missing: ap_coder (pip install -e .)"
    launch.ensure_packages({})
    assert commands[0][-2:] == ["-e", ".[ocr]"] and not UPGRADING & set(commands[0])
    assert "Packages: 1 of 4 missing: installing those, with the packages they need in turn" in capsys.readouterr().out


def test_first_install_is_the_editable_folder_with_the_ocr_add_on(launch, monkeypatch):
    calls = _fake_pip(launch, monkeypatch, ["fastapi>=0.115,<1", "rapidocr>=3.4,<3.5"], "Missing: ap_coder")
    launch.ensure_packages({})
    assert calls == [["-e", ".[ocr]"]]


def test_a_moved_folder_is_registered_without_downloading(launch, monkeypatch):
    calls = _fake_pip(launch, monkeypatch, [], "ap_coder is installed from C:/old, not from this folder")
    launch.ensure_packages({})
    assert calls == [["--no-deps", "-e", "."]]


def test_ocr_add_on_failing_is_not_retried_on_every_start(launch, monkeypatch):
    state: dict = {}
    calls = _fake_pip(launch, monkeypatch, ["rapidocr>=3.4,<3.5"], fails={"rapidocr>=3.4,<3.5"})
    level, text, installed = launch.ensure_packages(state)
    assert level == "warn" and "OCR" in text and state["ocr_failed"] == launch.fingerprint()
    assert len(calls) == 1
    level, text, installed = launch.ensure_packages(state)  # the next start
    assert len(calls) == 1 and not installed and level == "warn"


def test_a_failed_install_stops_with_what_to_do(launch, monkeypatch):
    # (no bundle's manifest: run in an offline bundle's folder, the test read that bundle's and failed there)
    monkeypatch.setattr(launch, "bundle_pythons", lambda here_only=True: [])
    _fake_pip(launch, monkeypatch, ["fastapi>=0.115,<1"], fails={"fastapi>=0.115,<1"})
    with pytest.raises(launch.SetupError) as exc:
        launch.ensure_packages({})
    assert "wheelhouse folder has no fastapi for Python" in exc.value.hint and "3.12" in exc.value.hint
    monkeypatch.setattr(launch, "index_problem", lambda: "")  # (the package site answers)
    _fake_pip(launch, monkeypatch, ["fastapi>=0.115,<1"], fails={"fastapi>=0.115,<1"}, source=[])  # opted in: PyPI
    with pytest.raises(launch.SetupError) as exc:
        launch.ensure_packages({})
    assert "files.pythonhosted.org" in exc.value.hint and "offline bundle" not in exc.value.hint  # (B-2376)


def test_packages_come_only_from_the_wheelhouse_unless_the_internet_is_allowed(launch, tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    (tmp_path / "bundle_manifest.json").write_text("{}", encoding="utf-8")  # an offline bundle...
    assert launch.pip_source() is None  # ...without its wheelhouse: nowhere to install from, never the internet
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    assert launch.pip_source() == []  # a developer's opt-in: PyPI
    (tmp_path / "wheelhouse").mkdir()
    assert launch.pip_source() == ["--no-index", "--find-links", str(tmp_path / "wheelhouse")]
    monkeypatch.delenv("AP_ALLOW_INTERNET")
    assert launch.pip_source() == ["--no-index", "--find-links", str(tmp_path / "wheelhouse")]


def test_the_code_alone_downloads_its_packages_like_closedesk(launch, tmp_path, monkeypatch):
    """GitHub's ZIP (no manifest, wheelhouse or models): the setup installs from PyPI, as CloseDesk does, unless
    AP_ALLOW_INTERNET=0 forbids it; an offline bundle never does."""
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(launch.fetch_models, "BUNDLE_MODELS", tmp_path / "models")
    monkeypatch.delenv("AP_ALLOW_INTERNET", raising=False)
    assert launch.plain_download() and launch.pip_source() == []
    for value in ("0", "false", "No", "off"):
        monkeypatch.setenv("AP_ALLOW_INTERNET", value)
        assert not launch.plain_download() and launch.pip_source() is None
    monkeypatch.delenv("AP_ALLOW_INTERNET")
    (tmp_path / "models").mkdir()  # the bundle's OCR models: an offline bundle (missing its wheelhouse)
    assert not launch.plain_download() and launch.pip_source() is None
    (tmp_path / "models").rmdir()
    (tmp_path / "bundle_manifest.json").write_text("{}", encoding="utf-8")
    assert not launch.plain_download() and launch.pip_source() is None


def test_the_opt_in_for_a_download_step_is_never_left_for_the_dashboard(launch, monkeypatch):
    monkeypatch.delenv("AP_ALLOW_INTERNET", raising=False)
    with launch.setup_downloads():
        assert launch.internet_allowed()
    assert "AP_ALLOW_INTERNET" not in launch.os.environ and "AP_ALLOW_INTERNET" not in launch.child_env()
    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    with launch.setup_downloads():
        pass
    assert launch.os.environ["AP_ALLOW_INTERNET"] == "0"


def _record_pip(launch, monkeypatch) -> list[list[str]]:
    """The real pip_install, with pip itself replaced: every command line it would run."""
    commands: list[list[str]] = []

    class Proc:
        def __init__(self, cmd, **kwargs):
            commands.append(list(cmd))
            self.stdout = iter(())

        def wait(self):
            return 1  # nothing installed

    monkeypatch.setattr(launch.subprocess, "Popen", Proc)
    return commands


def test_offline_pip_never_runs_without_no_index(launch, tmp_path, monkeypatch, capsys):
    """The offline default: pip runs only against the bundle's wheelhouse (``--no-index``), never PyPI."""
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    (tmp_path / "bundle_manifest.json").write_text("{}", encoding="utf-8")
    commands = _record_pip(launch, monkeypatch)
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["fastapi>=0.115,<1", "rapidocr>=3.4,<3.5"], "x"))
    with pytest.raises(launch.SetupError) as exc:  # no wheelhouse: nothing run, and it says what is missing
        launch.ensure_packages({})
    assert commands == [] and "fastapi" in str(exc.value) and "offline bundle" in str(exc.value)
    assert not launch.pip_install(["openpyxl"]) and commands == []
    (tmp_path / "wheelhouse").mkdir()
    with pytest.raises(launch.SetupError):
        launch.ensure_packages({})
    assert commands and all("--no-index" in cmd for cmd in commands)
    assert "no internet needed" in capsys.readouterr().out


def test_offline_without_wheelhouse_still_starts_when_the_core_is_there(launch, tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    (tmp_path / "bundle_manifest.json").write_text("{}", encoding="utf-8")
    commands = _record_pip(launch, monkeypatch)
    ocr = [r for r in launch.check_deps.requirements(extras=("ocr",)) if launch.is_ocr(r)]
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (ocr, "Missing: ap_coder (pip install -e .)"))
    level, text, installed = launch.ensure_packages({})
    assert (level, installed, commands) == ("warn", False, [])
    assert "missing rapidocr" in text and "offline bundle" in text and "scanned invoices can't be read" in text
    monkeypatch.setattr(launch, "missing_packages", lambda extras: ([], "Missing: ap_coder (pip install -e .)"))
    level, text, _ = launch.ensure_packages({})
    assert (
        level == "ok"
        and text.endswith(" needed, all in place: nothing to install")
        and "(" not in text
        and commands == []
    )


# --- .venv: made once, remade only when broken ---------------------------------------------------------------


def test_venv_is_made_once_and_remade_only_when_broken(launch, tmp_path, monkeypatch):
    works = {"value": False}
    made: list[list[str]] = []

    def run(cmd, **kwargs):
        made.append(cmd)
        works["value"] = True
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(launch, "venv_works", lambda: works["value"])
    monkeypatch.setattr(launch.subprocess, "run", run)
    launch.VENV.rmdir()
    assert launch.ensure_venv("python") == "created" and len(made) == 1
    assert launch.ensure_venv("python") == "reused" and len(made) == 1  # an update does not remake it
    works["value"] = False
    launch.VENV.mkdir()
    assert launch.ensure_venv("python") == "recreated" and len(made) == 2


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_a_python_without_venv_support_is_said_as_that_on_linux(launch, monkeypatch, platform):
    """Debian and Ubuntu ship their Python without what ``python -m venv`` needs (ensurepip) unless the
    python3.X-venv package is installed: reinstalling Python from python.org is not the fix there."""
    ran: list[list[str]] = []

    def run(cmd, **kwargs):
        ran.append(cmd)
        return SimpleNamespace(returncode=1, stdout="", stderr="")  # neither venv nor ensurepip works

    monkeypatch.setattr(launch.subprocess, "run", run)
    monkeypatch.setattr(launch.sys, "platform", platform)
    monkeypatch.setattr(launch, "venv_works", lambda: False)
    launch.VENV.rmdir()
    with pytest.raises(launch.SetupError) as failed:
        launch.ensure_venv("python3")
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    if platform == "linux":
        assert f"python{version}-venv" in failed.value.hint and "apt" in failed.value.hint
        assert ["python3", "-m", "ensurepip", "--version"] in ran
    else:
        assert "python.org" in failed.value.hint and "-venv" not in failed.value.hint


def test_a_venv_whose_python_does_not_start_is_broken(launch):
    assert not launch.venv_works()  # no python in it at all
    launch.VENV_PY = Path(sys.executable)
    assert launch.venv_works()


# --- Already running ------------------------------------------------------------------------------------------


@pytest.fixture
def web(tmp_path):
    """A local web server on a free port, serving ``tmp_path/site``."""
    site = tmp_path / "site"
    site.mkdir()

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    handler = functools.partial(Quiet, directory=str(site))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield site, server.server_address[1]
    server.shutdown()
    server.server_close()


def test_a_running_ap_coder_is_found_and_another_server_is_not(launch, web, monkeypatch):
    """This folder's own AP Coder (its version, answering /healthz) is found; anything else on the port is not."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")  # never through a proxy
    site, port = web
    assert launch.running_dashboard(["--port", str(port)], {}) is None  # something else answers on that port
    version = launch.identity()["version"]
    health = {"ok": True, "app": "ap-coder", "version": version, "folder": str(launch.ROOT), "pid": 1, "port": port}
    (site / "healthz").write_text(json.dumps(health), encoding="utf-8")
    assert launch.running_dashboard(["--port", str(port)], {}) == port
    assert launch.running_dashboard([], {"port": port}) == port  # the port the last start used
    (site / "healthz").write_text(json.dumps({**health, "folder": "/another/folder"}), encoding="utf-8")
    assert launch.running_dashboard([], {"port": port}) is None  # another install's: not this one to open
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    assert launch.running_dashboard(["--port", str(closed)], {}) is None


def test_another_accounts_running_ap_coder_is_named_never_opened(launch, web, monkeypatch, capsys):
    """B-168: with two Windows accounts on one AP Coder folder and data folder, the second person's double-click opened
    the first person's dashboard (it approves under their name). It says whose AP Coder is open and starts nothing."""
    site, port = web
    health = {"ok": True, "app": "ap-coder", "version": launch.identity()["version"], "folder": str(launch.ROOT),
              "pid": 1, "port": port, "user": "someone-else"}  # fmt: skip
    (site / "healthz").write_text(json.dumps(health), encoding="utf-8")
    monkeypatch.setattr(launch, "candidate_ports", lambda rest, state: [port])
    opened: list[str] = []
    monkeypatch.setattr(launch, "open_browser", opened.append)
    monkeypatch.setattr(launch, "ensure_packages", lambda state: pytest.fail("set up under another person's AP Coder"))
    assert launch.running_dashboard([], {}) is None
    assert launch.run(launch.parse([])[0], []) == 1
    monkeypatch.setattr(launch, "take_lock", lambda: False)  # (their start holds the folder's lock)
    assert launch.wait_for_other([], timeout=60, every=0) == 1
    out = capsys.readouterr().out
    assert opened == [] and out.count("open in someone-else's account on this computer") == 2
    assert "Ask someone-else to close" in out and "waiting for it" not in out


def test_second_start_while_running_only_opens_the_browser(launch, monkeypatch):
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: ("open", 8501))
    opened: list[str] = []
    monkeypatch.setattr(launch, "open_browser", opened.append)
    monkeypatch.setattr(launch, "ensure_packages", lambda state: pytest.fail("set up again"))
    monkeypatch.setattr(launch, "start_dashboard", lambda rest, state: pytest.fail("a second copy started"))
    assert launch.run(launch.parse([])[0], []) == 0
    assert opened == ["http://127.0.0.1:8501"]


# --- The team's server: never a second AP Coder, without sign-in, on its data (D-211) ---------------------------------


@pytest.fixture
def double_click(launch, tmp_path, monkeypatch):
    """A double-click on a laptop whose data folder is ``tmp_path/data``: what it opened in the browser, and whether
    it went on to set up and start AP Coder (``went_on``: the arguments it would have started with)."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    monkeypatch.setenv("AP_SERVER_MODE", "0")
    monkeypatch.delenv(launch.LOCK_HELD_ENV, raising=False)
    monkeypatch.setattr(launch, "LOCK", tmp_path / ".ap_coder_launch.lock")
    monkeypatch.setattr(launch, "_held", [])
    monkeypatch.setattr(launch, "in_venv", lambda: True)
    monkeypatch.setattr(launch.upgrade, "newer_install", lambda root: None)
    opened: list[str] = []
    went_on: list[list[str]] = []
    monkeypatch.setattr(launch, "open_browser", opened.append)
    monkeypatch.setattr(launch, "run", lambda args, rest: went_on.append(rest) or 0)
    yield SimpleNamespace(launch=launch, data=data, db=data / "ap_coder.db", opened=opened, went_on=went_on)
    launch.release_lock()


def test_a_plain_laptop_data_folder_starts_as_before(double_click):
    from ap_coder.core.store import Store

    d = double_click
    assert d.launch.main([]) == 0 and d.went_on == [[]]  # the first start: no database yet
    Store(d.db)
    assert d.launch.main(["--port", "8502"]) == 0 and d.went_on == [[], ["--port", "8502"]]
    assert d.opened == []


@pytest.mark.parametrize("https", [True, False])
def test_a_double_click_beside_the_teams_server_opens_it_and_starts_nothing(double_click, capsys, https):
    """B-2119: the launcher asked for a running AP Coder over HTTP only, so beside the team's server (HTTPS, here with
    a self-signed certificate) the old shortcut started a second AP Coder in laptop mode, with no sign-in, on the same
    database. It opens the team's address instead; the option for laptop mode again changes nothing while it runs."""
    from ap_coder.ops import safety
    from tests.ops.test_safety import team_server_stand_in

    d = double_click
    httpd, port = team_server_stand_in(d.data, https=https)
    try:
        address = safety.team_server(d.data, d.db).address
        assert address.startswith("https://" if https else "http://") and address.endswith(f":{port}")
        assert d.launch.main([]) == 0
        assert d.launch.main(["--without-sign-in"]) == 0
    finally:
        httpd.shutdown()
        httpd.server_close()
    out = capsys.readouterr().out
    assert d.went_on == [] and d.opened == [address, address]
    assert out.count(f"AP Coder is serving your team from this computer (sign in at {address})") == 2
    assert "it was not started a second time" in out and not d.launch._held  # (no set-up lock taken either)


def test_a_double_click_never_opens_a_stopped_team_servers_data_without_sign_in(double_click, capsys, monkeypatch):
    """B-2119: with the server stopped for the night nothing answers, and the double-click must still not open the
    team's data with no sign-in: told by the sign-in accounts in its database (or its server.json), not by the port."""
    from ap_coder.core.store import Store
    from ap_coder.ops import service

    d = double_click
    monkeypatch.setattr(service, "installed", lambda s: True)  # the server's service, stopped (a shared laptop: below)
    Store(d.db).add_user("jsmith", "correct horse battery staple 42", role="admin")
    assert d.launch.main([]) == 1 and d.went_on == [] and d.opened == []
    out = capsys.readouterr().out
    assert "set up to serve your team" in out and "it was not started without sign-in" in out
    assert "1 sign-in account" in out and "--without-sign-in" in out
    assert sorted(p.name for p in d.data.glob("ap_coder.db*")) == ["ap_coder.db"]  # (only read; nothing left beside it)
    d.db.unlink()
    service.write_config(d.data, port=8501, certfile="tls/apcoder.pem", keyfile="tls/apcoder.key.pem")
    assert d.launch.main([]) == 1 and d.went_on == [] and d.opened == []  # before its first account: server.json
    assert "server.json" in capsys.readouterr().out


def _shared_laptop(d, monkeypatch):
    """``d``'s data folder as ``share`` leaves it (its Admin, its server.json; no service installed, stopped)."""
    from ap_coder.core.store import Store
    from ap_coder.ops import service

    monkeypatch.setattr(service, "installed", lambda s: False)
    Store(d.db).add_user("jsmith", "correct horse battery staple 42", role="admin")
    service.write_config(d.data, port=8501, certfile="tls/apcoder.pem", keyfile="tls/apcoder.key.pem")


def _share_stand_in(launch, monkeypatch, said: str, code: int = 0) -> list[list[str]]:
    """``share`` replaced by a Python that prints ``said`` (the last part with no line end, as a question is) and
    ends with ``code``: the commands started."""
    started: list[list[str]] = []
    real_popen = subprocess.Popen
    script = f"import sys\nsys.stdout.write({said!r})\nsys.exit({code})"

    def popen(cmd, **kwargs):
        if "ap_coder" not in cmd:  # (what else asks for a process, e.g. this checkout's build)
            return real_popen(cmd, **kwargs)
        started.append(list(cmd))
        return real_popen([sys.executable, "-c", script], **kwargs)

    monkeypatch.setattr(launch.subprocess, "Popen", popen)
    return started


def test_on_a_laptop_shared_with_share_a_double_click_sets_up_then_starts_share(double_click, capsys, monkeypatch):
    """B-2353, then D-246: an update unzipped on a laptop shared with ``share`` was refused before anything was set
    up. The double-click sets this folder up (it starts nothing itself), then runs ``share`` in its own window: its
    lines shown and logged, the browser opened once it answers: at the team's address colleagues open (the one the
    certificate names), else at the address its "AP Coder is running at" line gives."""
    d = double_click
    _shared_laptop(d, monkeypatch)
    set_up: list[bool] = []
    monkeypatch.setattr(d.launch, "run", lambda args, rest: set_up.append(args.no_start) or 0)
    started = _share_stand_in(d.launch, monkeypatch, "The firewall: Windows has no rule named “AP Coder” yet.\r\n"
                              "AP Coder is running at https://127.0.0.1:8501\nYour name: ")  # fmt: skip
    assert d.launch.main([]) == 0 and set_up == [True]
    assert started == [[sys.executable, "-u", "-m", "ap_coder", "share"]]
    assert d.opened == ["https://127.0.0.1:8501"]  # (no team's address worked out here: the line's)
    out = capsys.readouterr().out
    assert "starting it with python -m ap_coder share" in out and "it was not started without sign-in" not in out
    assert "The firewall: Windows has no rule named “AP Coder” yet." in out and out.rstrip().endswith("Your name:")
    logged = d.launch.log_path().read_text(encoding="utf-8")
    assert "The firewall: Windows has no rule named “AP Coder” yet.\n" in logged and "Your name: " in logged
    assert "AP Coder is running at https://127.0.0.1:8501\n" in logged
    monkeypatch.setattr(d.launch, "shared_here", lambda: "https://ap-laptop:8501")
    assert d.launch.main([]) == 0 and d.opened == ["https://127.0.0.1:8501", "https://ap-laptop:8501"]


def test_the_shared_laptops_address_is_the_one_colleagues_open(double_click, monkeypatch):
    """What the double-click opens once ``share`` serves: the team's address, by this computer's name, as ``share``
    prints it for colleagues and a later double-click opens it; nothing while no server-mode AP Coder answers."""
    from ap_coder.ops import safety, service
    from tests.ops.test_safety import team_server_stand_in

    d = double_click
    _shared_laptop(d, monkeypatch)
    httpd, port = team_server_stand_in(d.data, server_mode=False)
    try:
        service.write_config(d.data, port=port)
        assert d.launch.shared_here() == ""  # (a laptop-mode AP Coder: not the team's)
    finally:
        httpd.shutdown()
        httpd.server_close()
    httpd, port = team_server_stand_in(d.data)
    try:
        service.write_config(d.data, port=port)
        found = d.launch.shared_here()
        assert found == f"https://{socket.gethostname()}:{port}" == safety.team_server(d.data, d.db).address
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert d.launch.shared_here() == ""  # stopped


def test_when_share_refuses_the_double_clicks_window_stays_open_on_why(double_click, capsys, monkeypatch):
    d = double_click
    _shared_laptop(d, monkeypatch)
    _share_stand_in(d.launch, monkeypatch, "The certificate: this computer has no openssl.\nAP Coder was not "
                    "started. Do the step above, then run this again.\n", code=1)  # fmt: skip
    assert d.launch.main([]) == 1 and d.opened == []  # (APProcessor.bat and .command pause on a code that is not 0)
    out = capsys.readouterr().out
    assert "this computer has no openssl" in out and "AP Coder was not shared (code 1)" in out
    assert "double-click AP Coder again" in out


def test_a_shared_laptop_whose_database_cant_be_read_is_set_up_and_starts_nothing(double_click, capsys, monkeypatch):
    """Its database gone beside the sign-in codes' key: ``share`` would begin a new one with a new Admin, so the
    double-click says what to do, as before, and starts nothing."""
    from ap_coder.ops import service

    d = double_click
    monkeypatch.setattr(service, "installed", lambda s: False)
    (d.data / "authenticator.key").write_bytes(b"k" * 32)
    started = _share_stand_in(d.launch, monkeypatch, "")
    assert d.launch.main([]) == 0 and d.went_on == [[]] and d.opened == [] and started == []
    out = capsys.readouterr().out
    assert "AP Coder is set up" in out and "can't read this computer's database" in out


def test_a_second_double_click_while_the_first_starts_share_opens_it(double_click, monkeypatch, capsys):
    """The first window holds the lock while it sets up and starts ``share`` (HTTPS, which the wait for a laptop's
    dashboard never sees): the second waits, then opens it once it answers."""
    d = double_click
    _shared_laptop(d, monkeypatch)
    asked: list[bool] = []
    real_wait_for_other = d.launch.wait_for_other
    monkeypatch.setattr(d.launch, "wait_for_other", lambda argv, shared=False: asked.append(shared) or 0)
    other = _other_start_holds_the_lock(d.launch)
    try:
        assert d.launch.main([]) == 0 and asked == [True] and d.went_on == []
        answers = iter(["", "https://ap-laptop:8501"])
        monkeypatch.setattr(d.launch, "shared_here", lambda: next(answers))
        for name in ("running_dashboard", "other_users_dashboard", "open_elsewhere"):
            monkeypatch.setattr(d.launch, name, lambda argv, state: None)
        monkeypatch.setattr(d.launch, "stop_older", lambda argv: None)
        assert real_wait_for_other([], every=0, shared=True) == 0
    finally:
        other.close()
    assert d.opened == ["https://ap-laptop:8501"]
    assert "opening https://ap-laptop:8501" in capsys.readouterr().out


def test_laptop_mode_again_on_a_team_servers_data_is_asked_for_by_name(double_click, monkeypatch, capsys):
    from ap_coder.core.store import Store

    d = double_click
    Store(d.db).add_user("jsmith", "correct horse battery staple 42", role="admin")
    assert d.launch.main(["--without-sign-in"]) == 0 and d.went_on == [["--without-sign-in"]]
    assert "--without-sign-in" in d.launch.server_command(8501, ["--without-sign-in"])  # (serve is told, and warns)
    # A set-up that starts nothing (the server's own, and server-update's) is never refused.
    assert d.launch.main(["--no-start", "--yes"]) == 0 and len(d.went_on) == 2
    # The last guard, for a start that comes another way (the installer's "Start AP Coder now?"). No service is
    # installed here: asked of Windows by a schtasks process, which the stand-in below would take for a dashboard.
    monkeypatch.setattr("ap_coder.ops.service.installed", lambda *a, **k: False)
    monkeypatch.setattr(d.launch.subprocess, "Popen", lambda *a, **k: pytest.fail("a dashboard started"))
    assert d.launch.start_dashboard([], {}) == 1
    assert "it was not started without sign-in" in capsys.readouterr().out


def test_the_servers_own_launcher_is_not_refused_on_its_stopped_data(double_click, monkeypatch):
    """In server mode (``AP_SERVER_MODE=1`` for the machine) a start is the server's own: with sign-in."""
    from ap_coder.ops import service

    d = double_click
    monkeypatch.setenv("AP_SERVER_MODE", "1")
    service.write_config(d.data, port=8501, insecure_http=True)
    assert d.launch.main([]) == 0 and d.went_on == [[]]


@pytest.fixture
def lock(launch, tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "LOCK", tmp_path / ".ap_coder_launch.lock")
    monkeypatch.setattr(launch, "_held", [])
    monkeypatch.setattr(launch, "real_stop_older", launch.stop_older, raising=False)
    monkeypatch.setattr(launch, "stop_older", lambda argv: None)  # (never a real server on this computer)
    yield launch
    launch.release_lock()


def _other_start_holds_the_lock(launch):
    """The lock taken as another start would take it (a second open file: the same as another process)."""
    assert launch.take_lock()
    return launch._held.pop()


def test_one_start_at_a_time(lock):
    launch = lock
    other = _other_start_holds_the_lock(launch)
    assert not launch.take_lock()  # a second double-click during the first setup does not set up again
    other.close()  # the first start ended
    assert launch.take_lock() and launch.take_lock()  # (taken once; asking again in the same start is fine)


def test_a_second_start_waits_for_the_first_ones_dashboard(lock, monkeypatch, capsys):
    launch = lock
    other = _other_start_holds_the_lock(launch)
    answers = iter([None, None, 8597])  # the first start is still installing, then its dashboard is up
    monkeypatch.setattr(launch, "running_dashboard", lambda argv, state: next(answers))
    opened: list[str] = []
    monkeypatch.setattr(launch, "open_browser", opened.append)
    assert launch.wait_for_other(["--port", "8597"], every=0) == 0
    assert opened == ["http://127.0.0.1:8597"]
    out = capsys.readouterr().out
    assert "being set up or started in another window" in out and "already running" in out
    # The first start ended without a dashboard (e.g. --no-start): this one takes over the setup.
    monkeypatch.setattr(launch, "running_dashboard", lambda argv, state: None)
    other.close()
    assert launch.wait_for_other([], every=0) is None and launch._held


def test_an_older_version_running_from_this_folder_is_taken_over_not_waited_for(lock, monkeypatch, capsys):
    """Unzipped over the folder of an AP Coder still running (0.1's dashboard): its start holds this folder's lock
    and its dashboard is never this version's, so the new start said "being set up in another window: waiting"
    for half an hour. The older one is stopped (its start then ends and frees the lock) and this one carries on."""
    launch = lock
    other = _other_start_holds_the_lock(launch)  # the old version's start, serving its dashboard
    old = launch.running.Server(8501, legacy=True)
    stops: list[int] = []

    def take_over(root, version, ports, data, say, build="", here_only=False):
        stops.append(1)
        other.close()  # stopped: the old start ends
        return "clear", None

    monkeypatch.setattr(launch.running, "find", lambda ports, data: [] if stops else [old])
    monkeypatch.setattr(launch.running, "take_over", take_over)
    monkeypatch.setattr(launch, "running_dashboard", lambda argv, state: None)
    monkeypatch.setattr(launch, "stop_older", launch.real_stop_older)
    assert launch.wait_for_other([], timeout=1, every=0) is None and launch._held and stops == [1]
    assert "has not opened the dashboard yet" not in capsys.readouterr().out


def test_a_start_beside_the_demos_dashboard_stops_at_once_naming_it(lock, tmp_path, monkeypatch, capsys):
    """B-2508: scripts/demo.bat starts AP Coder from this folder with a data folder of its own (APCoder-demo), and
    its start holds this folder's lock while its dashboard runs. A double-click for the person's own data found that
    dashboard serving another data folder (never opened, B-2350) but waited for the lock half an hour, saying "being
    set up or started in another window". It stops at once, naming that data folder and port: close that window. (The
    lock file says the data folder its holder serves: only that one stops this start.)"""
    launch = lock
    mine, demo = tmp_path / "APCoder", tmp_path / "APCoder-demo"
    monkeypatch.setattr(launch.paths, "private_dir", lambda: demo)
    demos_start = _other_start_holds_the_lock(launch)
    monkeypatch.setattr(launch.paths, "private_dir", lambda: mine)
    ident = launch.identity()
    server = launch.running.Server(8501, ident["version"], str(launch.ROOT), 4242, build=ident["code"],
                                   user=launch.running.this_user(), data=str(demo))  # fmt: skip
    monkeypatch.setattr(launch.running, "find", lambda ports, data: [server])
    monkeypatch.setattr(launch, "stop_older", launch.real_stop_older)
    monkeypatch.setattr(launch, "open_browser", lambda url: pytest.fail("opened the demo's dashboard"))
    started = time.monotonic()
    assert launch.wait_for_other([], timeout=5, every=0.1) == 1
    out = capsys.readouterr().out
    demos_start.close()
    assert time.monotonic() - started < 2 and "being set up or started in another window" not in out, out
    assert f"{demo} (port 8501)" in out and "Close that AP Coder window" in out, out


def test_a_second_start_beside_a_made_up_company_waits_for_the_first_ones_dashboard(lock, tmp_path, monkeypatch):
    """The guide's made-up company runs by `python -m ap_coder serve` (docs/PROTOTYPE.md): no launch lock, so the
    person's own AP Coder starts beside it (B-2350). A second double-click while the first one's dashboard starts
    (that start holds the lock, for the person's own data) found the made-up company and stopped at once, "Close that
    AP Coder window" (B-2508 took any AP Coder on another data folder for the lock's holder). It waits, and opens the
    person's own dashboard."""
    launch = lock
    mine, company = tmp_path / "APCoder", tmp_path / "try"
    monkeypatch.setattr(launch.paths, "private_dir", lambda: mine)
    ident = launch.identity()
    first_start = _other_start_holds_the_lock(launch)  # the first double-click: starting its dashboard
    other, own = (launch.running.Server(port, ident["version"], str(launch.ROOT), pid, build=ident["code"],
                                        user=launch.running.this_user(), data=str(data))
                  for port, pid, data in ((8501, 4242, company), (8502, 4243, mine)))  # fmt: skip
    finds: list[int] = []

    def find(ports, data):  # the person's own dashboard is up after a few looks
        finds.append(1)
        return [other, own] if len(finds) > 3 else [other]

    monkeypatch.setattr(launch.running, "find", find)
    opened: list[int] = []
    monkeypatch.setattr(launch, "open_running", lambda port: opened.append(port) or 0)
    assert launch.wait_for_other([], timeout=3, every=0.01) == 0 and opened == [8502]
    first_start.close()


def test_main_waits_instead_of_setting_up_twice(lock, monkeypatch):
    launch = lock
    other = _other_start_holds_the_lock(launch)
    monkeypatch.setattr(launch, "wait_for_other", lambda argv, shared=False: 0)
    monkeypatch.setattr(launch, "bootstrap", lambda argv: pytest.fail("a second .venv setup started"))
    monkeypatch.setattr(launch, "run", lambda args, rest: pytest.fail("a second setup started"))
    assert launch.main([]) == 0
    other.close()


def test_the_installer_refuses_while_ap_coder_is_running(lock, monkeypatch, capsys):
    """APProcessor --installer while AP Coder runs (its start holds the lock) says to close it first and fails: it does
    not open the browser and report success with the installer's steps skipped, nor reinstall under the running app."""
    import install

    launch = lock
    other = _other_start_holds_the_lock(launch)
    monkeypatch.delenv(launch.LOCK_HELD_ENV, raising=False)
    monkeypatch.setattr(launch, "running_dashboard", lambda rest, state: 8501)
    monkeypatch.setattr(launch, "open_browser", lambda url: pytest.fail("opened the running dashboard"))
    monkeypatch.setattr(launch, "in_venv", lambda: True)
    monkeypatch.setattr(install, "main", lambda argv, venv=None: pytest.fail("installed under the running app"))
    assert launch.main(["--installer", "--yes"]) != 0
    assert "close AP Coder first" in capsys.readouterr().out
    other.close()


def test_ports(launch, monkeypatch):
    # this computer's own rules for binding: on Windows SO_REUSEADDR would let a port in use be bound again (the
    # fixture's WINDOWS=False made the Windows runner test the Mac/Linux path), so the Windows path is the one tested
    monkeypatch.setattr(launch, "WINDOWS", os.name == "nt")
    assert launch.requested_port(["--port", "8597"]) == 8597
    assert launch.requested_port(["--port=8502"]) == 8502
    assert launch.requested_port(["--address", "0.0.0.0"]) is None
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        taken = s.getsockname()[1]
        found = launch.free_port(taken)
        assert found != taken, f"listening({taken}) said {launch.running.listening(taken)}"


def test_a_free_port_is_found_when_the_next_fifty_are_refused(launch, monkeypatch):
    """Windows reserves blocks of ports (Hyper-V, WSL): when none of the 50 after the one asked for can be bound,
    the port asked for (in use) was given back; now one the system says is free. The block is below every system's
    own range of ports to give out (Linux from 32768, Windows and macOS from 49152): one in 40000-40049 was the
    system's answer about once in 500 runs on Linux, though never refused there (B-1415)."""
    import socket as real

    refused = set(range(20000, 20050))

    class Probe(real.socket):
        def bind(self, address):
            if address[1] in refused:
                raise OSError(10013, "forbidden by its access permissions")
            return super().bind(address)

    monkeypatch.setattr(real, "socket", Probe)
    port = launch.free_port(20000)
    assert port not in refused and port > 0


# --- Readiness and the self-check ------------------------------------------------------------------------------


def _quiet_setup(launch, monkeypatch, installed=False):
    monkeypatch.setattr(launch.running, "take_over", lambda *a, **k: ("clear", None))
    monkeypatch.setattr(launch, "ensure_packages", lambda state: ("ok", "Packages: all 13 in place", installed))
    monkeypatch.setattr(launch, "ensure_data_folder", lambda: launch.VENV.parent / "data")
    monkeypatch.setattr(launch, "ensure_models", lambda first, state: None)
    started: list[list[str]] = []
    monkeypatch.setattr(launch, "start_dashboard", lambda rest, state: started.append(rest) or 0)
    checks: list[int] = []
    monkeypatch.setattr(launch, "self_check", lambda: checks.append(1) or (True, "Self-check OK: 10 of 10"))
    return started, checks


def test_first_start_runs_the_self_check_later_starts_do_not(launch, monkeypatch, capsys):
    started, checks = _quiet_setup(launch, monkeypatch)
    args, rest = launch.parse(["--venv=created", "--port", "8597"])
    assert launch.run(args, rest) == 0
    out = capsys.readouterr().out
    assert checks == [1] and started == [["--port", "8597"]]
    assert "AP Coder readiness:" in out and "Self-check OK: 10 of 10" in out and "Packages: all 13" in out
    assert "LM Studio isn't running" in out and "Data folder" in out

    args, rest = launch.parse([])
    assert launch.run(args, rest) == 0
    out = capsys.readouterr().out
    assert checks == [1]  # not again
    assert "reusing .venv" not in out and "Self-check OK at setup" in out  # a later start: quiet

    args, rest = launch.parse(["--check", "--no-start"])
    launch.run(args, rest)
    assert checks == [1, 1] and len(started) == 2


def test_a_failed_self_check_is_said_plainly_and_ap_coder_still_starts(launch, monkeypatch, capsys):
    started, _ = _quiet_setup(launch, monkeypatch)
    monkeypatch.setattr(launch, "self_check", lambda: (False, "Self-check FAILED: FAIL acme.pdf"))
    args, rest = launch.parse(["--venv=created"])
    assert launch.run(args, rest) == 0
    out = capsys.readouterr().out
    assert "Self-check FAILED: FAIL acme.pdf" in out and "AP Coder still starts" in out and started


def test_self_check_reads_pilot_checks_verdict(launch, monkeypatch):
    out = "OK   a.pdf\n\n10 of 10 sample invoices read right on this computer.\nOK   read as a scan\n"
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=out, stderr=""))
    ok, text = launch.self_check()
    assert ok and text.startswith("Self-check OK: 10 of 10 sample invoices read right")
    bad = "FAIL a.pdf\n       grand_total: 1\n\n9 of 10 sample invoices read right.\n"
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=bad, stderr=""))
    ok, text = launch.self_check()
    assert not ok and text == "Self-check FAILED: FAIL a.pdf"
    skipped = "OK   a.pdf\n\n10 of 10 sample invoices read right.\nSKIP read as a scan with local OCR: not installed\n"
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=skipped,
                                                                                 stderr=""))  # fmt: skip
    ok, text = launch.self_check()
    assert ok and "no scan tried (no OCR)" in text and "a scan with local OCR" not in text


def test_pilot_check_passes_without_the_ocr_add_on_and_says_the_scan_was_not_tried(monkeypatch, capsys):
    """Without the OCR add-on (it can't be installed on every computer), the self-check failed on the scan sample:
    the launcher already warns that OCR isn't installed, and a failed self-check keeps an older AP Coder's folder
    on disk for ever. The samples are still checked; the scan is reported as not tried."""
    from ap_coder.capture import layout

    spec = importlib.util.spec_from_file_location("ap_script_pilot_check", ROOT / "scripts" / "pilot_check.py")
    pilot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pilot)
    monkeypatch.setattr(layout, "ocr_available", lambda: False)
    monkeypatch.setattr(pilot, "check", lambda pdf, pipe: [])
    assert pilot.main() == 0
    out = capsys.readouterr().out
    assert "SKIP read as a scan with local OCR" in out and "FAIL" not in out
    monkeypatch.setattr(pilot, "check", lambda pdf, pipe: ["grand_total: 1"])
    assert pilot.main() == 1  # a sample read wrong still fails


def _lm_studio(local_llm, monkeypatch, **fields):
    status = local_llm.ModelStatus(base_url="http://127.0.0.1:1234/v1", **fields)
    monkeypatch.setattr(local_llm, "check_server", lambda llm, **k: status)
    return status


GEMMA = "lmstudio-community/gemma-4-12B-it-QAT-GGUF"


def test_lm_studio_is_only_reported(launch, monkeypatch):
    from ap_coder.ai import local_llm

    _lm_studio(local_llm, monkeypatch)  # nothing answers
    assert launch.lm_studio_line()[1].startswith("LM Studio isn't running")
    _lm_studio(local_llm, monkeypatch, reachable=True, lm_studio=True)
    assert launch.lm_studio_line()[0] == "warn" and "no chat model is loaded" in launch.lm_studio_line()[1]
    _lm_studio(local_llm, monkeypatch, reachable=True, lm_studio=True, model=GEMMA, vision=True,
               loaded=[GEMMA, "ath-maas_ovisocr2", "text-embedding-qwen3-embedding-0.6b"])  # fmt: skip
    assert launch.lm_studio_line() == ("ok", f"Chat model: {GEMMA} loaded in LM Studio (can see pages)")
    _lm_studio(local_llm, monkeypatch, reachable=True, lm_studio=True, model=GEMMA, loaded=[GEMMA, "qwen3.5-9b"])
    assert launch.lm_studio_line()[1].endswith(
        "; also loaded: qwen3.5-9b (keep one chat model loaded: unload the one you don't want)"
    )
    _lm_studio(local_llm, monkeypatch, reachable=True, lm_studio=True, model=GEMMA)  # downloaded, not loaded
    level, text = launch.lm_studio_line()
    assert level == "info" and "downloaded but not loaded" in text
    monkeypatch.setattr(local_llm, "check_server", lambda llm, **k: 1 / 0)
    assert launch.lm_studio_line() == ("info", "Chat model: not checked (optional)")


def test_the_double_click_asks_the_loaded_chat_model_once_per_model(launch, monkeypatch):
    """What doctor --online asked, asked by the start itself: only of a loaded model, then remembered."""
    from ap_coder.ai import local_llm

    asked: list[int] = []
    answers = [("ok", "Chat model test passed: accounts from the chart in 2s: line 1 -> 6100, line 2 -> 6200")]
    monkeypatch.setattr(launch, "_ask_chat_model", lambda: asked.append(1) or answers[0])
    state: dict = {}
    _lm_studio(local_llm, monkeypatch, reachable=True, lm_studio=True, model=GEMMA)  # not loaded: never asked
    assert launch.chat_test_line(state) is None and asked == []
    _lm_studio(local_llm, monkeypatch, reachable=True, lm_studio=True, model=GEMMA, loaded=[GEMMA])
    assert launch.chat_test_line(state) == answers[0] and len(asked) == 1 and state["chat_test"]["ok"]
    level, text = launch.chat_test_line(state)  # the next start: remembered, not asked again
    assert level == "ok" and text.startswith("Chat model test passed (") and len(asked) == 1
    assert launch.chat_test_line(state, force=True) == answers[0] and len(asked) == 2  # --check asks again
    _lm_studio(local_llm, monkeypatch, reachable=True, lm_studio=True, model="qwen3.5-9b", loaded=["qwen3.5-9b"])
    launch.chat_test_line(state)  # another model loaded: asked again
    assert len(asked) == 3
    answers[0] = ("warn", "Chat model test: the model answered in 3s but gave no account from the chart")
    state["chat_test"]["key"] = "changed"
    launch.chat_test_line(state)
    launch.chat_test_line(state)  # a failed test is asked again on every start
    assert len(asked) == 5 and not state["chat_test"]["ok"]


def test_the_chat_model_test_never_holds_up_the_start(launch, monkeypatch):
    import threading

    from ap_coder.ops import doctor

    release = threading.Event()
    monkeypatch.setattr(doctor, "_local_dry_run", lambda settings, reference: release.wait(5) and None)
    monkeypatch.setattr(launch, "CHAT_TEST_TIMEOUT", 0.2)
    level, text = launch._ask_chat_model()
    release.set()
    assert level == "warn" and "no answer within 0 s" in text and "starts anyway" in text
    monkeypatch.setattr(doctor, "_local_dry_run", lambda settings, reference: ("local dry run", "PASS", "fine"))
    monkeypatch.setattr(launch, "CHAT_TEST_TIMEOUT", 30.0)
    assert launch._ask_chat_model() == ("ok", "Chat model test passed: fine")
    monkeypatch.setattr(doctor, "_local_dry_run", lambda settings, reference: 1 / 0)
    level, text = launch._ask_chat_model()
    assert level == "warn" and "ZeroDivisionError" in text


def test_a_start_asks_lm_studio_once_for_the_chat_model(launch, monkeypatch):
    """The chat line, its test and the setup checks share one question to LM Studio (the page reader asks its own)."""
    from ap_coder.ai import local_llm
    from ap_coder.ops import doctor

    asked: list[int] = []
    status = local_llm.ModelStatus(base_url="http://127.0.0.1:1234/v1", reachable=True, lm_studio=True, model=GEMMA,
                                   loaded=[GEMMA], vision=True)  # fmt: skip
    monkeypatch.setattr(local_llm, "check_server", lambda llm, **k: asked.append(1) or status)
    monkeypatch.setattr(launch, "page_reader_line", lambda: ("info", "Page reader: -"))
    monkeypatch.setattr(launch, "_ask_chat_model", lambda: ("ok", "Chat model test passed: fine"))
    lines = launch.readiness(("ok", "Packages: all in place"), {}, force=False)
    texts = [t for _, t in lines]
    assert len(asked) == 1, f"LM Studio asked {len(asked)} times"
    assert any(t.startswith(f"Chat model: {GEMMA} loaded") for t in texts) and "Chat model test passed: fine" in texts
    assert any(t.startswith("Setup checks: all ") for t in texts)
    areas = [c.area for c in doctor.run_checks(launch_settings(), lambda: 1 / 0, llm_checks=False)]
    assert "local model" not in areas and "page reader" not in areas
    areas = [c.area for c in doctor.run_checks(launch_settings(), lambda: 1 / 0)]  # the doctor itself: both kept
    assert "local model" in areas and "page reader" in areas


def launch_settings():
    from ap_coder.core.config import Settings

    return Settings()


def test_the_start_says_no_gl_accounts_were_imported_yet(launch, monkeypatch):
    """B-169: on a new data folder the GL accounts are the bundled sample's, and the summary said "Setup checks: all 9
    passed (GL accounts, ...)" as if the setup were done."""
    monkeypatch.delenv("AP_REFERENCE_DIR", raising=False)
    lines = launch.setup_check_lines()
    assert ("info", launch.NO_GL_YET) in lines
    assert launch.NO_GL_YET.endswith("none imported yet (import yours in GL accounts & tax, or use the sample ones)")
    # L7: the sample's GL accounts and cost centers are not counted as passed checks of this setup
    setup = next(text for _level, text in lines if text.startswith("Setup checks: all "))
    assert "GL accounts" not in setup and "sample" not in setup
    monkeypatch.setenv("AP_REFERENCE_DIR", str(ROOT / "data"))  # a reference folder of its own: nothing to say
    assert not any("none imported yet" in text for _level, text in launch.setup_check_lines())


def test_the_start_runs_the_doctors_setup_checks(launch, monkeypatch):
    """GL accounts, tax mapping and settings: one line when all is well, each problem in the doctor's words."""
    from ap_coder.ops import cli, doctor

    monkeypatch.setenv("AP_REFERENCE_DIR", str(ROOT / "data"))  # GL accounts of its own, not the bundled sample
    lines = launch.setup_check_lines()
    assert len(lines) == 1 and lines[0][0] == "ok" and lines[0][1].startswith("Setup checks: all ")
    real = cli.run_checks  # (run as the doctor runs them: ``cli.setup_checks``)

    def with_problems(*args, **kwargs):
        return [*real(*args, **kwargs), doctor.Check("tax PST", doctor.WARN, "no GL account mapped yet"),
                doctor.Check("GL accounts", doctor.FAIL, "none imported"),
                doctor.Check("local model", doctor.WARN, "said by the chat model's own line"),
                doctor.Check("OCR", doctor.WARN, "said by the OCR line"),
                doctor.Check("package numpy", doctor.FAIL, "said by the packages line")]  # fmt: skip

    monkeypatch.setattr(cli, "run_checks", with_problems)
    assert launch.setup_check_lines() == [("warn", "tax PST: no GL account mapped yet"),
                                          ("fail", "GL accounts: none imported")]  # fmt: skip
    monkeypatch.setattr(cli, "run_checks", lambda *a, **k: 1 / 0)
    assert launch.setup_check_lines()[0][1].startswith("Setup checks: not run (ZeroDivisionError")


def test_the_start_summary_says_of_the_taxes_what_the_doctor_says(launch, tmp_path, monkeypatch, capsys):
    """B-3616: the start window's summary warned "tax GST: recoverable but no GL account mapped yet (invoices with it
    will error)", and the same of the HST, on a new laptop folder with JD Edwards' chart loaded, where `python -m
    ap_coder doctor` passes them: JD Edwards posts them itself from the voucher's pay item. The summary ran the
    doctor's checks without the taxes JD Edwards posts."""
    from dataclasses import replace

    from ap_coder.bench import jde_exports
    from ap_coder.erp import jde_settings
    from ap_coder.ops import chart_cmd, cli
    from ap_coder.web.core import first_run

    data = tmp_path / "data"
    data.mkdir()
    db = data / "ap_coder.db"
    store = first_run(db, server=False)  # a new laptop folder: set up for JD Edwards keying
    jde_exports.write_all(tmp_path / "jde")
    chart_cmd.import_files(store, tmp_path / "jde" / jde_exports.CHART_FILE, tmp_path / "jde" / jde_exports.UNITS_FILE)
    none = tmp_path / "none.env"
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    monkeypatch.delenv("AP_DB_PATH", raising=False)
    monkeypatch.delenv("AP_REFERENCE_DIR", raising=False)
    monkeypatch.setenv("AP_ENV_FILE", str(none))

    def doctors_tax_problems():
        cli.main(["--env-file", str(none), "doctor"])
        found = [re.match(r"\[(\w+)\] (tax \w+)\s+(.*)", line) for line in capsys.readouterr().out.splitlines()]
        return [("fail" if m[1] == "FAIL" else "warn", f"{m[2]}: {m[3]}") for m in found if m and m[1] != "PASS"]

    def summarys_taxes():
        return [(level, text) for level, text in launch.setup_check_lines() if text.startswith("tax ")]

    summary = summarys_taxes()
    assert not any("will error" in text for _level, text in summary), summary
    assert summary == doctors_tax_problems() == []
    store.set_setting(jde_settings.SHOW_SETTING, "0")  # JD Edwards not in use: an account of ours is asked
    summary = summarys_taxes()
    assert [text.split(":")[0] for _level, text in summary] == ["tax GST", "tax HST"]
    assert summary == doctors_tax_problems()
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    settings = jde_settings.load(store)  # the tax coded to G/L lines: JD Edwards posts none of it itself
    jde_settings.save(store, replace(settings, amount_mode=jde_settings.AMOUNT_GL))
    summary = summarys_taxes()
    assert [text.split(":")[0] for _level, text in summary] == ["tax GST", "tax HST"]
    assert summary == doctors_tax_problems()


def test_the_start_summary_tells_the_folders_own_tax_setup_before_gl_accounts_are_imported(
    launch, tmp_path, monkeypatch, capsys
):
    """B-3606 told the doctor's tax lines from the data folder's own Tax setup until GL accounts are imported, not the
    bundled sample's, and left the start window's summary on the sample's: on a new laptop folder with JD Edwards
    hidden the doctor warned of the GST and HST with no GL account while the summary said "all 7 passed (tax
    mapping, ...)". The summary runs the doctor's own checks (B-3616), so it tells that Tax setup too (B-3617)."""
    from ap_coder.erp import jde_settings
    from ap_coder.ops import cli
    from ap_coder.web.core import first_run

    data = tmp_path / "data"
    data.mkdir()
    store = first_run(data / "ap_coder.db", server=False)  # a new laptop folder, nothing imported
    none = tmp_path / "none.env"
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    monkeypatch.delenv("AP_DB_PATH", raising=False)
    monkeypatch.delenv("AP_REFERENCE_DIR", raising=False)
    monkeypatch.setenv("AP_ENV_FILE", str(none))

    def doctors_tax_problems():
        cli.main(["--env-file", str(none), "doctor"])
        found = [re.match(r"\[(\w+)\] (tax \w+)\s+(.*)", line) for line in capsys.readouterr().out.splitlines()]
        return [("fail" if m[1] == "FAIL" else "warn", f"{m[2]}: {m[3]}") for m in found if m and m[1] != "PASS"]

    def summarys_taxes():
        return [(level, text) for level, text in launch.setup_check_lines() if text.startswith("tax ")]

    assert summarys_taxes() == doctors_tax_problems() == []  # JD Edwards posts the GST and HST itself
    store.set_setting(jde_settings.SHOW_SETTING, "0")  # JD Edwards not in use: the folder's Tax setup has no account
    summary = summarys_taxes()
    assert [text.split(":")[0] for _level, text in summary] == ["tax GST", "tax HST"]
    assert summary == doctors_tax_problems()


def test_marks_fall_back_to_ascii(launch, monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp1252"))
    assert not launch.fancy_marks() and launch.mark("ok") == "[OK]"
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
    assert launch.fancy_marks() and launch.mark("ok") == "✓"
    monkeypatch.setattr(launch, "WINDOWS", True)  # the classic Windows console's fonts lack ✓
    monkeypatch.delenv("WT_SESSION", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    assert launch.mark("ok") == "[OK]"


@pytest.fixture
def no_models(launch, tmp_path, monkeypatch):
    """RapidOCR 3 installed with an empty models folder; every download attempt recorded (and refused)."""
    import fetch_models  # scripts/ is on sys.path: the launcher imports it the same way

    from ap_coder.ops import offline

    empty = tmp_path / "rapidocr_models"
    empty.mkdir()
    monkeypatch.setattr(offline, "ppocrv5_installed", lambda: True)
    # The table finder's model missing too, with its engine installed (CI's test jobs have no onnxruntime).
    monkeypatch.setattr(offline, "onnxruntime_installed", lambda: True)
    monkeypatch.setattr(offline, "table_finder_path", lambda: None)
    monkeypatch.setattr(offline, "table_finder_dirs", lambda: [tmp_path / "code_models", tmp_path / "data_models"])
    monkeypatch.setattr(offline, "model_dir", lambda: empty)
    monkeypatch.setattr(fetch_models, "BUNDLE_MODELS", tmp_path / "models")  # no bundle models/ folder
    downloads: list[str] = []

    def urlopen(url, timeout=None):
        downloads.append(url)
        raise OSError("network blocked")

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(fetch_models, "sleep", lambda seconds: None)  # (a failed download is tried again at once)
    return fetch_models, downloads


def test_offline_models_are_never_downloaded_and_a_failure_is_said_once(launch, no_models, monkeypatch, capsys):
    fetch_models, downloads = no_models
    monkeypatch.setattr(launch, "plain_download", lambda: False)  # an offline bundle without its models folder
    ran: list[bool] = []
    real_setup = fetch_models.setup
    monkeypatch.setattr(fetch_models, "setup", lambda **k: ran.append(k["online"]) or real_setup(**k))
    state: dict = {}
    for _ in range(3):  # three starts
        launch.ensure_models(first=False, state=state)
    out = capsys.readouterr().out
    assert downloads == [] and ran == []  # offline, and no bundle models folder: nothing tried at all
    assert out.count("never downloads them") == 1 and state["models_failed"]

    fetch_models.BUNDLE_MODELS.mkdir()  # the full bundle unzipped: tried again, once, from its folder only
    for _ in range(2):
        launch.ensure_models(first=False, state=state)
    out = capsys.readouterr().out
    assert downloads == [] and ran == [False] and "Copying the OCR models from the offline bundle" in out
    assert out.count("Not tried again") == 1


@pytest.mark.parametrize("site", ["lib/python3.12/site-packages", "Lib/site-packages"])
def test_an_update_copies_the_older_installs_ocr_models_instead_of_downloading_them(
    launch, no_models, monkeypatch, capsys, tmp_path, site
):
    """Each update is a new folder with a new .venv (D-247): the OCR models of the AP Coder it updates are copied,
    each checked as a download is (``fetch_models.intact``), not downloaded again. When one is not right there, they
    are downloaded, as before."""
    fetch_models, downloads = no_models
    from ap_coder.core import paths
    from ap_coder.ops import offline

    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP
    monkeypatch.setattr(offline, "table_finder_path", lambda: tmp_path / "finder.onnx")  # (in the data folder)
    monkeypatch.setattr(fetch_models, "intact", lambda path, model: path.is_file() and path.read_bytes() == b"ok")
    older = tmp_path / "AP_Processer-main"
    models = older / ".venv" / site / "rapidocr" / "models"
    models.mkdir(parents=True)
    for model in offline.ocr_files():
        (models / model.name).write_bytes(b"ok")
    monkeypatch.setenv(launch.releases.UPDATE_FROM_ENV, str(older))
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    assert downloads == [] and "Copying the OCR models from the older AP Coder" in out
    assert "copied from the older AP Coder" in out and "Downloading" not in out and "models_failed" not in state
    assert all(fetch_models.intact(offline.model_dir() / m.name, m) for m in offline.ocr_files())

    for model in offline.ocr_files():  # never taken from an older install whose models are not all right
        (offline.model_dir() / model.name).unlink()
    (models / offline.ocr_files()[0].name).write_bytes(b"damaged")
    monkeypatch.delenv(launch.releases.UPDATE_FROM_ENV)
    paths.write_user_settings(installs=[{"folder": str(older), "version": "0.3.0"}])  # (on record: found too)
    launch.ensure_models(first=True, state={})
    assert downloads and "Copying the OCR models from the older AP Coder" not in capsys.readouterr().out


def test_models_are_downloaded_only_with_the_opt_in(launch, no_models, monkeypatch, capsys):
    fetch_models, downloads = no_models
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    state: dict = {}
    launch.ensure_models(first=False, state=state)
    # PP-OCRv4's 3 models (inside RapidOCR's package, but this folder is empty), PP-OCRv5's 2 and the table finder,
    # each from its site and then its mirror (D-205)
    assert len(downloads) == 6 * 2 * 3 and "Downloading the OCR models" in capsys.readouterr().out


def test_a_failed_model_download_is_tried_again_and_said_plainly(launch, no_models, monkeypatch, capsys):
    """M1: 2 of 4 first setups from GitHub's ZIP lost the connection ("Connection reset by peer"): the window showed
    urllib's raw error, "Run this again" (run what?), said the models come from the offline bundle (there is none), and
    did not try again before the next day. Each download is tried 3 times; a failure is said in plain words and tried
    again at the next start (up to 3 starts a day)."""
    fetch_models, downloads = no_models
    monkeypatch.delenv("AP_ALLOW_INTERNET", raising=False)
    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP
    waited: list[float] = []
    monkeypatch.setattr(fetch_models, "sleep", waited.append)

    def reset(url, timeout=None):
        downloads.append(url)
        raise fetch_models.urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer"))

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", reset)
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    # each file 3 times, from its site and then its mirror (D-205; the table finder's: github.com, B-2077)
    assert len(downloads) == 12 * 3 and waited == list(fetch_models.RETRY_WAITS) * 12
    assert any("yolov8n_layout" in url for url in downloads)  # the table finder's model too
    assert "URLError" not in out and "Errno" not in out and "Run this again" not in out
    for where in ("www.modelscope.cn", "its mirror, huggingface.co"):
        assert f"Couldn't get ch_PP-OCRv5_mobile_det.onnx from {where}: the connection dropped, tried 3 times." in out
    assert "Couldn't get yolov8n_layout_general6.onnx from its mirror, github.com: the connection dropped" in out
    assert ("Couldn't download the OCR models from www.modelscope.cn or its mirrors, huggingface.co and github.com "
            "(the connection dropped). AP Coder will try again next time it starts; scans are still read with one "
            "engine meanwhile.") in out  # fmt: skip
    assert "URLError" in launch.log_path().read_text(encoding="utf-8")  # the details: in the log, for IT
    assert "AP_ALLOW_INTERNET" not in launch.os.environ  # set for the download only
    assert "offline bundle" not in launch.one_engine(True) and "tries again" in launch.one_engine(True)

    downloads.clear()
    launch.ensure_models(first=False, state=state)  # the next start: tried again (once each, more briefly)
    out = capsys.readouterr().out
    assert len(downloads) == 12 and "Downloading the OCR models again" in out
    launch.ensure_models(first=False, state=state)  # the third start today: the next try is tomorrow
    assert "AP Coder will try again tomorrow" in capsys.readouterr().out
    downloads.clear()
    launch.ensure_models(first=False, state=state)
    assert downloads == []  # not a fourth time today
    state["models_tries"]["day"] = "2000-01-01"  # a later day
    launch.ensure_models(first=False, state=state)
    assert len(downloads) == 12

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", lambda url, timeout=None: io.BytesIO(b"model"))
    monkeypatch.setattr(fetch_models, "intact", lambda path, model: path.is_file() and path.stat().st_size > 0)
    launch.ensure_models(first=False, state=state)  # the connection works again
    out = capsys.readouterr().out
    assert "OCR models ready: 5 downloaded, and the table finder's." in out and "models_failed" not in state


def test_a_site_that_never_answers_is_asked_once_and_said_once(launch, no_models, monkeypatch, capsys):
    """B-554: on a network that drops www.modelscope.cn silently, every model waited out every try: about 10 minutes
    of a first setup, 2 of every later start. The site is given up on after its first file, and said once; so is each
    mirror (D-205: the OCR models', then the table finder's, B-2077)."""
    fetch_models, downloads = no_models
    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP

    def silent(url, timeout=None):
        downloads.append((url, timeout))
        raise TimeoutError("timed out")

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", silent)
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    hosts = [url.split("/")[2] for url, _t in downloads]
    # one file, 3 tries at each (the table finder: its mirror only, www.modelscope.cn not reached)
    assert hosts == ["www.modelscope.cn"] * 3 + ["huggingface.co"] * 3 + ["github.com"] * 3
    assert {t for _u, t in downloads} == {fetch_models.FIRST_TIMEOUT}
    assert out.count("Downloading ") == 4  # ("Downloading the OCR models", and the first file only, from each)
    assert ("AP Coder couldn't reach www.modelscope.cn or its mirrors, huggingface.co and github.com (a firewall may "
            "block them): ask IT to allow them." in out) and out.count("couldn't reach") == 1  # fmt: skip
    downloads.clear()
    launch.ensure_models(first=False, state=state)  # a later start: one try at each, briefly
    assert [t for _u, t in downloads] == [fetch_models.LATER_TIMEOUT] * 3 and len({u for u, _t in downloads}) == 3


def test_model_sites_a_company_network_blocks_are_named_for_it_and_scans_still_read_with_one_engine(
    launch, no_models, monkeypatch, capsys
):
    """B-2375: set up from GitHub's ZIP on a company network that blocks the model sites, the window said "ask IT, or
    use the offline bundle": a bundle the pilot tester never had. It names the sites for IT to allow, says scans are
    read with one OCR engine meanwhile, and the start goes on (the readiness summary says one engine again)."""
    fetch_models, downloads = no_models
    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP

    def blocked(url, timeout=None):
        downloads.append(url)
        raise TimeoutError("timed out")

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", blocked)
    state: dict = {}
    launch.ensure_models(first=True, state=state)  # (never stops the start)
    said = [line for line in capsys.readouterr().out.splitlines() if "couldn't reach" in line]
    assert said == [
        "AP Coder couldn't reach www.modelscope.cn or its mirrors, huggingface.co and github.com (a firewall may "
        "block them): ask IT to allow them. AP Coder will try again next time it starts; scans are still read with "
        "one engine meanwhile."
    ]
    assert state["models_failed"] and launch.one_engine(True) == (
        "one engine for now: the PP-OCRv5 models couldn't be downloaded yet; AP Coder tries again when it starts"
    )


def test_models_already_in_place_are_kept_and_only_a_missing_one_is_downloaded(launch, no_models, monkeypatch, capsys):
    """D-231: the OCR models each start checks (their SHA-256 at a first setup) are never downloaded again; one that
    is missing, or damaged, is the only one asked for."""
    from ap_coder.ops import offline

    fetch_models, downloads = no_models
    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP
    monkeypatch.setattr(offline, "table_finder_path", lambda: Path("in place"))
    files = {"det.onnx": b"detector", "rec.onnx": b"recogniser"}
    models = tuple(
        offline.ModelFile(name, f"https://www.modelscope.cn/{name}", hashlib.sha256(data).hexdigest())
        for name, data in files.items()
    )
    monkeypatch.setattr(offline, "ocr_files", lambda: models)
    folder = offline.model_dir()
    (folder / "det.onnx").write_bytes(files["det.onnx"])
    (folder / "rec.onnx").write_bytes(b"half a file")

    def urlopen(url, timeout=None):
        downloads.append(url)
        return io.BytesIO(files[url.rsplit("/", 1)[-1]])

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", urlopen)
    launch.ensure_models(first=True, state={})
    assert downloads == ["https://www.modelscope.cn/rec.onnx"] and (folder / "rec.onnx").read_bytes() == b"recogniser"
    assert "OCR models ready: 1 downloaded; 1 already in place." in capsys.readouterr().out
    launch.ensure_models(first=True, state={})
    assert downloads == ["https://www.modelscope.cn/rec.onnx"] and capsys.readouterr().out == ""


@pytest.fixture
def model_sites(monkeypatch):
    """A model's site and its mirror on this computer (``http://127.0.0.1:<port>`` and ``http://localhost:<port>``):
    ``served`` maps each path to its file; a path under /cut/ says the whole file's length, sends half and hangs up; one
    under /slow/ sends it at about 12 KB/s (5 s for 60 KB) until the other end hangs up."""
    served: dict[str, bytes] = {}
    asked: list[str] = []

    class Sites(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's name
            asked.append(self.headers["Host"].rsplit(":", 1)[0] + self.path)
            body = served.get(self.path)
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.close_connection = True
            if not self.path.startswith("/slow/"):
                self.wfile.write(body[: len(body) // 2] if self.path.startswith("/cut/") else body)
                return
            for at in range(0, len(body), 600):
                try:
                    self.wfile.write(body[at : at + 600])
                    self.wfile.flush()
                except OSError:  # (given up on)
                    return
                time.sleep(0.05)

        def log_message(self, *args):
            pass

    for name in ("http_proxy", "HTTP_PROXY"):  # never through a proxy
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")  # (the launcher's or the bundle builder's opt-in)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Sites)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield server.server_address[1], served, asked
    server.shutdown()
    server.server_close()


def _fetch_rec(launch, port: int, data: bytes, folder: Path, said: list[str], site: str = "/cut/",
               mirror: str | None = "/mirror/", name: str = "rec.onnx"):  # fmt: skip
    """``name`` (pinned: ``data``'s SHA-256) from ``site`` on 127.0.0.1, its mirror ``mirror`` (None: none) on
    localhost; each download tried 3 times when its connection fails (no waits)."""
    from ap_coder.ops import offline

    sha = hashlib.sha256(data).hexdigest()
    model = offline.ModelFile(name, f"http://127.0.0.1:{port}{site}{name}", sha,
                              f"http://localhost:{port}{mirror}{name}" if mirror else None)  # fmt: skip
    return launch.fetch_models.fetch(folder, models=(model,), say=said.append, log=lambda _: None, waits=(0.0, 0.0))


def test_a_model_its_site_cuts_off_comes_from_its_mirror_checked_against_its_sha256(launch, model_sites, tmp_path):
    """B-2072: from 8 Nov 2026 www.modelscope.cn sent the OCR models at about 20 KB/s and cut them off: the 16.6 MB
    PP-OCRv5 model failed its SHA-256 and every first setup and bundle build stopped, with no other source. A model its
    site fails to give comes from its mirror, the same way, and is kept only if its SHA-256 is the one pinned."""
    port, served, asked = model_sites
    data = b"PP-OCRv5 rec" * 5000
    served["/cut/rec.onnx"] = served["/mirror/rec.onnx"] = data
    said: list[str] = []
    result = _fetch_rec(launch, port, data, tmp_path / "models", said)
    assert result.ok and result.downloaded == ["rec.onnx"] and (tmp_path / "models" / "rec.onnx").read_bytes() == data
    assert asked == ["127.0.0.1/cut/rec.onnx", "localhost/mirror/rec.onnx"]
    assert "  Couldn't get rec.onnx from 127.0.0.1: the file that came was damaged." in said
    assert "Downloading rec.onnx from its mirror, localhost ..." in said
    assert "  Got rec.onnx from its mirror, localhost, checked against its SHA-256." in said
    assert not list((tmp_path / "models").glob("*.part"))


def test_a_mirror_that_gives_another_file_is_refused_and_the_model_is_missing(launch, model_sites, tmp_path):
    port, served, asked = model_sites
    data = b"PP-OCRv5 rec" * 5000
    served["/cut/rec.onnx"] = data
    served["/mirror/rec.onnx"] = b"another file" * 5000
    said: list[str] = []
    result = _fetch_rec(launch, port, data, tmp_path / "models", said)
    assert result.failed == ["rec.onnx"] and not result.downloaded and not list((tmp_path / "models").iterdir())
    assert "  Couldn't get rec.onnx from its mirror, localhost: the file that came was damaged." in said
    assert result.failed_hosts == ["127.0.0.1", "localhost"]


@pytest.mark.parametrize("mirror", ["/mirror/", "/slow/"])
def test_a_model_its_site_sends_far_too_slowly_comes_from_its_mirror(launch, model_sites, tmp_path, monkeypatch,
                                                                     mirror):  # fmt: skip
    """B-2072: CI's installer job ran out of time while www.modelscope.cn trickled the PP-OCRv5 models (4 minutes for
    the 4.7 MB one, 10 more for the next before the job was cancelled), the mirror never asked. A file that, after its
    first 30 s, would take more than 3 minutes in all at its rate is given up on at once and its mirror tried (here
    after 0.2 s, more than 0.5 s in all: the trickle takes 1 s). The mirror, the last source left, is waited out as
    before: a slow one still brings the file."""
    monkeypatch.setattr(launch.fetch_models, "SLOW_AFTER", 0.2)
    monkeypatch.setattr(launch.fetch_models, "SLOW_LIMIT", 0.5)
    port, served, asked = model_sites
    data = b"PP-OCRv5 rec" * 1000
    served["/slow/rec.onnx"] = served["/mirror/rec.onnx"] = data
    said: list[str] = []
    result = _fetch_rec(launch, port, data, tmp_path / "models", said, site="/slow/", mirror=mirror)
    assert result.ok and result.downloaded == ["rec.onnx"] and (tmp_path / "models" / "rec.onnx").read_bytes() == data
    assert asked == ["127.0.0.1/slow/rec.onnx", f"localhost{mirror}rec.onnx"]  # (not tried again there)
    assert "  Couldn't get rec.onnx from 127.0.0.1: the download was far too slow." in said
    assert "  Got rec.onnx from its mirror, localhost, checked against its SHA-256." in said
    assert not result.unreachable and not list((tmp_path / "models").glob("*.part"))  # (it answered: asked next time)


def test_the_table_finder_its_site_fails_comes_from_its_mirror_checked_against_its_sha256(launch, tmp_path,
                                                                                          monkeypatch):  # fmt: skip
    """B-2077: on 9 Nov 2026 www.modelscope.cn didn't answer for the table finder (WinError 10060, 3 tries) and CI's
    bundle build stopped ("Could not get every OCR model"): it had no other source. It comes from its mirror, the model
    author's own release on github.com, the same way, kept only if its pinned SHA-256 matches."""
    from ap_coder.ops import offline

    fetch_models = launch.fetch_models
    finder = offline.table_finder_file()
    release = "https://github.com/RapidAI/RapidLayout/releases/download/v0.0.0/yolov8n_layout_general6.onnx"
    assert finder.mirror == offline.TABLE_FINDER_MIRROR == release
    assert finder.sha256 == "927b6edcb268e896e6a170f7d78980591b408e04b3908f54d58eb69efd018c95"  # (the same file)
    data = b"table finder" * 1000  # (a small stand-in, pinned by its own SHA-256)
    model = offline.ModelFile(finder.name, finder.url, hashlib.sha256(data).hexdigest(), finder.mirror)
    asked: list[str] = []

    def urlopen(url, timeout=None):
        asked.append(url)
        if url == finder.mirror:
            return io.BytesIO(data)
        raise TimeoutError("timed out")

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(fetch_models, "sleep", lambda seconds: None)
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    said: list[str] = []
    folder = tmp_path / "models"
    result = fetch_models.fetch(folder, models=(model,), say=said.append, log=lambda _: None)
    assert result.ok and result.downloaded == [finder.name] and (folder / finder.name).read_bytes() == data
    assert asked == [finder.url] * 3 + [finder.mirror]
    assert "  Got yolov8n_layout_general6.onnx from its mirror, github.com, checked against its SHA-256." in said
    served = {finder.mirror: b"another file"}  # a mirror that gives another file: refused
    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", lambda url, timeout=None: io.BytesIO(served[url]))
    (folder / finder.name).unlink()
    result = fetch_models.fetch(folder, models=(model,), say=said.append, log=lambda _: None,
                                skip_hosts={"www.modelscope.cn"})  # fmt: skip
    assert result.failed == [finder.name] and not list(folder.iterdir())


@pytest.mark.parametrize("mirror", ["answers", "unreachable"])
def test_the_launchers_table_finder_comes_from_its_mirror_when_its_site_never_answers(
    launch, no_models, tmp_path, monkeypatch, capsys, mirror
):
    """B-2077: CI's first start of the pilot launcher on Windows, the OCR models in place, waited out the table finder
    at www.modelscope.cn ("the connection timed out"), said it couldn't reach www.modelscope.cn, and its next start set
    the models up again. The table finder comes from its mirror on github.com and the next start sets nothing up; when
    neither answers, both are named."""
    fetch_models, downloads = no_models
    from ap_coder.ops import offline

    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP
    monkeypatch.setattr(fetch_models, "intact", lambda path, model: path.is_file() and path.stat().st_size > 0)
    pinned = tuple(replace(m, sha256=hashlib.sha256(b"model").hexdigest()) for m in offline.ocr_files())
    monkeypatch.setattr(offline, "ocr_files", lambda: pinned)  # (in place and intact: each start checks the SHA-256)
    for model in offline.ocr_files():  # (in place)
        (offline.model_dir() / model.name).write_bytes(b"model")
    finder = tmp_path / "data_models" / offline.TABLE_FINDER_NAME
    monkeypatch.setattr(offline, "table_finder_path", lambda: finder if finder.is_file() else None)

    def urlopen(url, timeout=None):
        downloads.append(url)
        if mirror == "answers" and url == offline.TABLE_FINDER_MIRROR:
            return io.BytesIO(b"table finder")
        raise TimeoutError("timed out")

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", urlopen)
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    hosts = [url.split("/")[2] for url in downloads]
    assert hosts == ["www.modelscope.cn"] * 3 + ["github.com"] * (1 if mirror == "answers" else 3)
    if mirror == "unreachable":
        assert ("AP Coder couldn't reach www.modelscope.cn or its mirror, github.com (a firewall may block them): ask "
                "IT to allow them. AP Coder will try again next time it starts; line items are still "
                "read without it meanwhile.") in out  # fmt: skip
        return
    assert "  Got yolov8n_layout_general6.onnx from its mirror, github.com, checked against its SHA-256." in out
    assert "OCR models ready: the table finder's downloaded" in out and "couldn't reach" not in out
    assert finder.read_bytes() == b"table finder" and "models_failed" not in state
    downloads.clear()
    launch.ensure_models(first=False, state=state)  # the next start: nothing set up again
    assert downloads == [] and capsys.readouterr().out == ""


def test_a_model_with_no_mirror_is_waited_out_however_slow(launch, model_sites, tmp_path, monkeypatch):
    """A model with no mirror (one RapidOCR lists with another SHA-256 than those pinned, a newer one): its site, the
    only source, is waited out as before; far too slow only ever means "try elsewhere"."""
    monkeypatch.setattr(launch.fetch_models, "SLOW_AFTER", 0.2)
    monkeypatch.setattr(launch.fetch_models, "SLOW_LIMIT", 0.5)
    port, served, asked = model_sites
    data = b"table finder" * 1000
    served["/slow/finder.onnx"] = data
    said: list[str] = []
    result = _fetch_rec(launch, port, data, tmp_path / "models", said, site="/slow/", mirror=None, name="finder.onnx")
    assert result.ok and result.downloaded == ["finder.onnx"]
    assert (tmp_path / "models" / "finder.onnx").read_bytes() == data
    assert asked == ["127.0.0.1/slow/finder.onnx"] and not any("too slow" in line for line in said)


def test_a_trickle_moves_each_ocr_model_to_its_mirror_and_the_last_source_is_waited_out(launch, no_models, monkeypatch,
                                                                                        capsys):  # fmt: skip
    """The launcher's setup, every host trickling: each model is given up on at www.modelscope.cn and waited out at
    its mirror, the table finder's too (github.com, B-2077). All come, slowly."""
    fetch_models, downloads = no_models
    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP
    monkeypatch.setattr(fetch_models, "SLOW_AFTER", 0.0)
    monkeypatch.setattr(fetch_models, "SLOW_LIMIT", 0.001)
    monkeypatch.setattr(fetch_models, "intact", lambda path, model: path.is_file() and path.stat().st_size > 0)

    class Trickle(io.BytesIO):
        """A download of 50 bytes (as said) that comes 10 bytes at a time."""

        headers = {"Content-Length": "50"}

        def read1(self, size=-1):
            time.sleep(0.01)
            return super().read1(10)

    def urlopen(url, timeout=None):
        downloads.append(url)
        return Trickle(b"x" * 50)

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", urlopen)
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    hosts = [url.split("/")[2] for url in downloads]
    # (the last: the table finder, from its mirror, B-2077)
    assert hosts == ["www.modelscope.cn", "huggingface.co"] * 5 + ["www.modelscope.cn", "github.com"]
    assert out.count("from www.modelscope.cn: the download was far too slow.") == 6 and out.count("too slow") == 6
    assert "  Got yolov8n_layout_general6.onnx from its mirror, github.com, checked against its SHA-256." in out
    assert "OCR models ready: 5 downloaded, and the table finder's." in out and "models_failed" not in state


@pytest.mark.parametrize("site", ["the wrong file", "no answer"])
def test_a_site_that_gives_the_wrong_file_or_never_answers_is_followed_by_the_mirror(launch, site, tmp_path,
                                                                                      monkeypatch):  # fmt: skip
    """The mirror is tried the same way (its tries, the SHA-256); a site that never answered is asked for nothing more
    in this run (B-554), the next model going to the mirror at once."""
    from ap_coder.ops import offline

    fetch_models = launch.fetch_models
    files = {"det.onnx": b"detector", "rec.onnx": b"recogniser"}
    models = tuple(offline.ModelFile(n, f"https://models.invalid/{n}", hashlib.sha256(d).hexdigest(),
                                     f"https://mirror.invalid/{n}") for n, d in files.items())  # fmt: skip
    asked: list[str] = []

    def urlopen(url, timeout=None):
        asked.append(url)
        if url.startswith("https://mirror.invalid/"):
            return io.BytesIO(files[url.rsplit("/", 1)[-1]])
        if site == "no answer":
            raise TimeoutError("timed out")
        return io.BytesIO(b"another file")

    monkeypatch.setattr(fetch_models.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(fetch_models, "sleep", lambda seconds: None)
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    said: list[str] = []
    result = fetch_models.fetch(tmp_path, models=models, say=said.append, log=lambda _: None)
    assert result.ok and result.downloaded == ["det.onnx", "rec.onnx"]
    assert all((tmp_path / n).read_bytes() == d for n, d in files.items())
    if site == "no answer":
        assert asked == ["https://models.invalid/det.onnx"] * 3 + [f"https://mirror.invalid/{n}" for n in files]
        assert result.unreachable == ["models.invalid"]
        assert "  Couldn't get det.onnx from models.invalid: the connection timed out, tried 3 times." in said
    else:
        assert asked == [f"https://{host}.invalid/{n}" for n in files for host in ("models", "mirror")]
        assert "  Couldn't get det.onnx from models.invalid: the file that came was damaged." in said
    assert "  Got rec.onnx from its mirror, mirror.invalid, checked against its SHA-256." in said


def test_the_model_count_says_where_each_came_from(launch):
    """L7: "OCR models ready: 1 already there, 2 downloaded" on a brand-new computer: the one already there is the
    angle classifier that comes inside RapidOCR's package."""
    import fetch_models

    result = fetch_models.Result(kept=["ch_ppocr_mobile_v2.0_cls_infer.onnx"],
                                 downloaded=["ch_PP-OCRv5_mobile_det.onnx", "ch_PP-OCRv5_rec_mobile_infer.onnx",
                                             "yolov8n_layout_general6.onnx"])  # fmt: skip
    came = launch.fetch_models.came_with_package("ch_ppocr_mobile_v2.0_cls_infer.onnx")
    said = launch.models_said(result)
    assert said.startswith("2 downloaded, and the table finder's; ")
    assert said.endswith("1 came with the OCR package" if came else "1 already in place")
    assert launch.models_said(fetch_models.Result(copied=["a.onnx", "b.onnx"])) == "2 copied from the offline bundle"


def test_plain_reasons_for_a_failed_download():
    import fetch_models

    error = fetch_models.urllib.error
    assert fetch_models.plain_reason(error.URLError(ConnectionResetError(104, "reset"))) == "the connection dropped"
    assert fetch_models.plain_reason(error.URLError("[Errno 104] Connection reset by peer")) == "the connection dropped"
    assert fetch_models.plain_reason(TimeoutError("timed out")) == "the connection timed out"
    assert "couldn't find the download site" in fetch_models.plain_reason(
        error.URLError("[Errno -3] Temporary failure in name resolution")
    )
    refused = error.HTTPError("u", 404, "Not Found", {}, None)
    assert fetch_models.plain_reason(refused) == "the download site answered 404"
    assert not fetch_models._retry(error.HTTPError("u", 404, "Not Found", {}, None))  # a refusal: not tried again
    assert fetch_models._retry(error.HTTPError("u", 503, "Busy", {}, None)) and fetch_models._retry(OSError("x"))
    # The sites named in plain words, the mirrors last (D-205), each on its own saying whose it is (B-2077).
    both = fetch_models.sites(["huggingface.co", "www.modelscope.cn", "huggingface.co"])
    assert both == "www.modelscope.cn or its mirror, huggingface.co"
    assert fetch_models.sites(["huggingface.co"]) == "the OCR models' mirror, huggingface.co"
    assert fetch_models.sites(["www.modelscope.cn", "github.com"]) == "www.modelscope.cn or its mirror, github.com"
    assert fetch_models.sites(["github.com"]) == "the table finder's mirror, github.com"
    every = fetch_models.sites(["www.modelscope.cn", "huggingface.co", "github.com"])
    assert every == "www.modelscope.cn or its mirrors, huggingface.co and github.com"
    assert fetch_models.sites(["huggingface.co", "github.com"]) == "the models' mirrors, huggingface.co and github.com"


def test_the_table_finder_is_downloaded_into_the_data_folder(no_models, tmp_path, monkeypatch, capsys):
    """Never into the code's models/ folder: that would make GitHub's ZIP look like an offline bundle."""
    fetch_models, downloads = no_models
    from ap_coder.ops import offline

    monkeypatch.setattr(offline, "table_finder_path", lambda: None)
    monkeypatch.setattr(
        offline, "table_finder_dirs", lambda: [tmp_path / "code" / "models", tmp_path / "data" / "models"]
    )
    got: list = []
    monkeypatch.setattr(fetch_models, "fetch", lambda folder, source, online, models: got.append(folder) or
                        SimpleNamespace(ok=True))  # fmt: skip
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    assert fetch_models.table_finder(SimpleNamespace(table_finder=True, offline=False, check=False))
    assert got == [tmp_path / "data" / "models"] and "downloaded into" in capsys.readouterr().out


def test_shortcut_is_made_once(launch, tmp_path, monkeypatch):
    from ap_coder.core import paths

    desk = tmp_path / "Desktop"
    desk.mkdir()
    made: list[Path] = []
    monkeypatch.setattr(launch, "WINDOWS", True)
    monkeypatch.setattr(launch, "desktop", lambda: desk)
    monkeypatch.setattr(launch, "write_shortcut", lambda folder: made.append(folder) or True)
    assert launch.ensure_shortcut().startswith("Desktop shortcut")
    assert launch.ensure_shortcut() == "" and made == [desk]  # never a second one, even if deleted
    paths.write_user_settings(desktop_shortcut=None)
    (desk / "AP Coder.lnk").write_text("an older installer's", encoding="utf-8")
    assert launch.ensure_shortcut() == "" and made == [desk]  # one already there: kept


FIXED_PLACES = ("/opt/homebrew/bin/python3.12", "/usr/local/bin/python3.12", "/Library/Frameworks/Python.framework")


@pytest.mark.skipif(sys.platform == "win32", reason="runs the bash launcher")
def test_mac_launcher_explains_a_missing_python(tmp_path):
    """No suitable Python: one plain line on what to do, and it stops (AP_NO_PAUSE: no waiting)."""
    if any(Path(p).exists() for p in FIXED_PLACES):
        pytest.skip("this computer has a Python where the launcher always looks")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("dirname", "uname"):
        real = subprocess.run(["bash", "-c", f"command -v {tool}"], capture_output=True, text=True).stdout.strip()
        (bindir / tool).symlink_to(real)
    code = tmp_path / "code"
    code.mkdir()
    (code / "APProcessor.command").write_bytes((ROOT / "APProcessor.command").read_bytes())
    (code / "scripts").mkdir()
    (code / "scripts" / "launch.py").write_text("", encoding="utf-8")
    out = subprocess.run(["/bin/bash", str(code / "APProcessor.command")], capture_output=True, text=True,
                         env={"PATH": str(bindir), "AP_NO_PAUSE": "1"}, timeout=60)  # fmt: skip
    assert out.returncode == 1
    assert "needs Python 3.11 or newer (3.12 is best), and it is not installed" in out.stdout
    assert "What to do:" in out.stdout


# --- 8. The first setup from GitHub's ZIP says what it downloads, from where, and how to avoid it (D-94) -----------


def _says_the_downloads(out: str, where: str) -> None:
    assert where in out and "offline bundle" in out and "AP_ALLOW_INTERNET=0" in out
    assert "your invoices" in out.lower()


def test_the_first_setup_says_which_packages_it_downloads_from_where(launch, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(launch.fetch_models, "BUNDLE_MODELS", tmp_path / "models")
    monkeypatch.delenv("AP_ALLOW_INTERNET", raising=False)
    monkeypatch.setattr(launch, "index_problem", lambda: "")  # (the package site answers)
    commands = _record_pip(launch, monkeypatch)
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["fastapi>=0.115,<1"], "x"))
    with pytest.raises(launch.SetupError):
        launch.ensure_packages({})
    assert commands  # pip was run, after the notice
    _says_the_downloads(capsys.readouterr().out, "pypi.org")


def test_a_moved_folder_with_every_package_starts_when_the_package_site_cant_be_reached(launch, tmp_path, monkeypatch):
    """B-2381: set up from GitHub's ZIP, then the folder renamed or moved (off OneDrive, as its own note advises):
    every package is still in .venv, only this folder is to be registered there again. On the company network that
    blocks pypi.org the start stopped with "can't reach the package site... Nothing was installed", though nothing
    was to download and AP Coder runs from its own folder. It starts; the folder is registered at a later start.
    With a package missing it still stops, before pip is run (B-2376)."""
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(launch.fetch_models, "BUNDLE_MODELS", tmp_path / "models")
    monkeypatch.delenv("AP_ALLOW_INTERNET", raising=False)
    monkeypatch.setattr(launch, "index_problem", lambda: "no answer")
    commands = _record_pip(launch, monkeypatch)
    monkeypatch.setattr(launch, "missing_packages", lambda extras: ([], "registered for another folder"))
    level, words, installed = launch.ensure_packages({})
    assert (level, installed, commands) == ("ok", False, []) and "in place" in words
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["fastapi>=0.115,<1"], "x"))
    with pytest.raises(launch.SetupError, match="package site"):
        launch.ensure_packages({})
    assert commands == []


def test_the_network_map_lists_the_check_of_the_package_site_with_its_gate(launch):
    """B-3589: the first setup from GitHub's ZIP asks pypi.org's index (``index_problem``, D-231) before pip
    downloads, but docs/HOW_IT_RUNS.md's table of every place AP Coder touches the network had no row for it."""
    table = (ROOT / "docs" / "HOW_IT_RUNS.md").read_text(encoding="utf-8").split("## 10. ", 1)[1].split("\n## ", 1)[0]
    rows = [row for row in table.splitlines() if "`scripts/launch.py:index_problem`" in row]
    assert len(rows) == 1 and f"`{launch.PACKAGE_INDEX}`" in rows[0] and f"{launch.INDEX_TIMEOUT:g} seconds" in rows[0]
    assert "the code alone" in rows[0] and "AP_ALLOW_INTERNET=0" in rows[0] and "offline bundle" in rows[0]


def test_the_first_setup_says_which_models_it_downloads_from_where(launch, no_models, monkeypatch, capsys):
    fetch_models, downloads = no_models
    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP
    launch.ensure_models(first=True, state={})
    out = capsys.readouterr().out
    _says_the_downloads(out, "www.modelscope.cn (RapidAI's OCR models), or their mirrors huggingface.co and github.com "
                             "if that fails")  # fmt: skip
    assert out.index("huggingface.co and github.com") < out.index("Downloading the OCR models")


def test_the_page_reader_line_says_why_it_cant_be_used(launch, monkeypatch):
    """B-1536: every reason OvisOCR2 couldn't be used (not downloaded, failed to load, another server) read "OvisOCR2
    isn't running in LM Studio", so the pilot tester found LM Studio running and was stuck; the doctor said why."""
    from ap_coder.ai import page_reader

    note = "OvisOCR2 isn't in LM Studio: copy its two files into LM Studio's models folder (Settings → Reading)."
    status = page_reader.ReaderStatus(reachable=True, lm_studio=True, model="", document_reader=False,
                                      state="missing", note=note)  # fmt: skip
    monkeypatch.setattr(page_reader, "reader_status", lambda *a, **k: status)
    level, line = launch.page_reader_line()
    assert level == "warn" and note in line and "isn't running" not in line


@pytest.mark.parametrize("argv, here_only", [(["--no-start", "--yes"], True), ([], False)])
def test_a_set_up_that_starts_nothing_makes_way_only_for_its_own_folder(launch, monkeypatch, argv, here_only):
    """B-1944: server-update sets the new folder up with its launcher (``--no-start``) while the old version serves:
    making way for the new .venv refused the service's AP Coder (another account's) or would have stopped it. Only a
    start that starts the dashboard makes way for an AP Coder of another folder."""
    asked = []

    def take_over(root, version, ports, data, say, build="", here_only=False):
        asked.append(here_only)
        return "clear", None

    monkeypatch.setattr(launch.running, "take_over", take_over)
    assert launch.make_way_for_venv(argv) is None and asked == [here_only]


# --- A company network: the package site is asked first, through this computer's proxy (D-231) ------------------


class _Answer:
    """urlopen's answer, from the page at ``url`` (where a redirect ended)."""

    def __init__(self, url):
        self.url = url

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def company_network(launch, tmp_path, monkeypatch):
    """GitHub's ZIP on a network whose answer is ``site["answer"]`` (an exception: none), with this computer's own
    proxy setting ``site["proxy"]`` (Windows' Internet Options, as urllib reads them) and no HTTPS_PROXY. Every address
    asked, every ``python -m venv`` and every second phase started are recorded."""
    import urllib.request

    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(launch.fetch_models, "BUNDLE_MODELS", tmp_path / "models")
    for name in ("HTTPS_PROXY", "https_proxy", "AP_ALLOW_INTERNET"):
        monkeypatch.delenv(name, raising=False)
    site = {"answer": TimeoutError("timed out"), "proxy": "", "asked": [], "venv": [], "phase_2": []}

    def urlopen(request, timeout=None):
        site["asked"].append((getattr(request, "full_url", request), timeout))
        if isinstance(site["answer"], Exception):
            raise site["answer"]
        return site["answer"]

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": site["proxy"]} if site["proxy"] else {})
    monkeypatch.setattr(launch, "venv_works", lambda: bool(site["venv"]))

    def run(cmd, **kwargs):
        site["venv"].append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(launch.subprocess, "run", run)
    monkeypatch.setattr(launch.subprocess, "call", lambda cmd, **kwargs: site["phase_2"].append(cmd) or 0)
    return site


def test_a_package_site_that_does_not_answer_stops_the_first_setup_before_its_venv_is_made(
    launch, company_network, capsys
):
    """B-2376: from GitHub's ZIP on a company network that blocks pypi.org, the first setup made .venv, then pip tried
    for minutes and stopped with "behind a company proxy: set HTTPS_PROXY" and "needs the offline bundle". The package
    site is asked first, briefly: nothing is made, and the window says what to do in plain words."""
    assert launch.bootstrap([]) == 1
    assert company_network["venv"] == [] and company_network["phase_2"] == []  # no .venv, no second phase
    assert [timeout for _url, timeout in company_network["asked"]] == [launch.INDEX_TIMEOUT]
    assert launch.INDEX_TIMEOUT <= 10
    out = capsys.readouterr().out
    assert ("can't reach the package site, pypi.org, from this network (the connection timed out). Nothing was "
            "installed.") in out  # fmt: skip
    assert ("Connect this laptop once to another network (a phone's hotspot, or at home) for this one setup: it "
            f"downloads {launch.FIRST_SETUP}. Or ask IT to allow pypi.org and files.pythonhosted.org (the packages) "
            "and www.modelscope.cn (or its mirrors, huggingface.co and github.com: the OCR models). Then double-click "
            "APProcessor.command again.") in out  # fmt: skip
    assert "offline bundle" not in out and "HTTPS_PROXY" not in out  # (no wheelhouse here: none is named)
    assert re.fullmatch(r"about \d+ MB, about \d+ minutes", launch.FIRST_SETUP)


def test_a_package_site_that_answers_goes_on_to_make_the_venv(launch, company_network):
    company_network["answer"] = _Answer("https://pypi.org/simple/pip/")
    assert launch.bootstrap([]) == 0
    assert len(company_network["venv"]) == 1 and len(company_network["phase_2"]) == 1
    company_network["answer"] = _Answer("https://wifi.example/login")  # a network that asks to sign in first
    company_network["venv"].clear()
    assert launch.bootstrap([]) == 1 and company_network["venv"] == []


def test_the_network_map_says_how_often_and_when_the_package_site_is_asked(launch, company_network, monkeypatch):
    """B-3594: the map's row for the check of the package site said "one HEAD" on a first setup, though each of the
    two phases asks it (before .venv is made, then again before pip installs), and left out a folder that is moved or
    renamed: every package in .venv, nothing to download, and the second phase asks all the same, at each start until
    the folder is registered (B-2381)."""
    company_network["answer"] = _Answer(launch.PACKAGE_INDEX)
    assert launch.bootstrap([]) == 0  # the first phase of a first setup: asked before .venv is made
    _record_pip(launch, monkeypatch)
    monkeypatch.setattr(launch, "refresh_registration", lambda: None)
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["fastapi>=0.115,<1"], "not installed"))
    with pytest.raises(launch.SetupError):  # (its second phase: pip, a stand-in here, installs nothing)
        launch.ensure_packages({})
    first_setup = len(company_network["asked"])
    company_network["asked"].clear()
    monkeypatch.setattr(launch, "missing_packages", lambda extras: ([], "registered for another folder"))
    with pytest.raises(launch.SetupError):  # a moved folder's start (registering it fails here: pip is a stand-in)
        launch.ensure_packages({})
    assert (first_setup, len(company_network["asked"])) == (2, 1)
    table = (ROOT / "docs" / "HOW_IT_RUNS.md").read_text(encoding="utf-8").split("## 10. ", 1)[1].split("\n## ", 1)[0]
    row = next(row for row in table.splitlines() if "`scripts/launch.py:index_problem`" in row)
    assert "one HEAD" not in row and "twice on a first setup" in row and "moved or renamed" in row


def test_the_network_map_says_an_offline_bundle_that_does_not_fit_asks_the_package_site_once(
    launch, company_network, monkeypatch, tmp_path
):
    """The map's row said each phase about to install from PyPI asks the package site, "so twice on a first setup",
    and counted in an offline bundle whose wheelhouse doesn't fit this computer (AP_ALLOW_INTERNET=1): its first phase
    asks before .venv is made, its second goes to PyPI without asking (B-3627)."""
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    (tmp_path / "bundle_manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "wheelhouse").mkdir()
    (tmp_path / "wheelhouse" / "fastapi-0.115.0-py3-none-any.whl").write_text("", encoding="utf-8")
    monkeypatch.setattr(launch, "wheelhouse_misfit", lambda: "This offline bundle was built for another computer")
    company_network["answer"] = _Answer(launch.PACKAGE_INDEX)
    assert launch.bootstrap([]) == 0 and len(company_network["asked"]) == 1  # the first phase: asked
    company_network["asked"].clear()
    _record_pip(launch, monkeypatch)
    monkeypatch.setattr(launch, "refresh_registration", lambda: None)
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["fastapi>=0.115,<1"], "not installed"))
    with pytest.raises(launch.SetupError):  # (the second phase: pip, a stand-in here, installs nothing)
        launch.ensure_packages({})
    assert company_network["asked"] == []  # the second phase: not asked
    table = (ROOT / "docs" / "HOW_IT_RUNS.md").read_text(encoding="utf-8").split("## 10. ", 1)[1].split("\n## ", 1)[0]
    row = next(row for row in table.splitlines() if "`scripts/launch.py:index_problem`" in row)
    assert "wheelhouse doesn't fit this computer, only before `.venv` is made" in row


def test_the_computers_proxy_is_given_to_pip_and_said_without_its_password(launch, company_network, monkeypatch,
                                                                           capsys):  # fmt: skip
    """pip is told this computer's proxy (Windows' setting, read from the registry by urllib) unless HTTPS_PROXY names
    one; the window says the proxy's address only, never a user name or password in it."""
    commands = _record_pip(launch, monkeypatch)
    company_network["proxy"] = "http://jo:s3cret@proxy.corp.example:8080"
    launch.pip_install(["openpyxl>=3.1"])
    launch.pip_install(["pandas>=2.1"])
    assert len(commands) == 2 and all(cmd[cmd.index("--proxy") + 1] == company_network["proxy"] for cmd in commands)
    out = capsys.readouterr().out
    assert out.count("Using this computer's proxy, proxy.corp.example:8080, for the downloads.") == 1
    assert "s3cret" not in out and "jo:" not in out
    monkeypatch.setattr(launch, "missing_packages", lambda extras: (["fastapi>=0.115,<1"], ""))
    with pytest.raises(launch.SetupError) as blocked:
        launch.ensure_packages({})  # (the site does not answer, through the proxy either)
    assert "from this network, through this computer's proxy proxy.corp.example:8080 (" in str(blocked.value)
    assert "s3cret" not in str(blocked.value)
    commands.clear()
    monkeypatch.setenv("HTTPS_PROXY", "http://other.example:3128")  # pip reads it itself
    launch.pip_install(["openpyxl>=3.1"])
    assert "--proxy" not in commands[0]
    commands.clear()
    monkeypatch.delenv("HTTPS_PROXY")
    monkeypatch.setattr(launch, "pip_source", lambda: WHEELHOUSE)  # the offline bundle: no proxy, no internet
    launch.pip_install(["openpyxl>=3.1"])
    assert "--proxy" not in commands[0]


def test_a_venv_set_up_before_is_not_given_to_pip_when_the_package_site_does_not_answer(launch, company_network,
                                                                                         monkeypatch):  # fmt: skip
    """The second phase asks too, when pip would download AP Coder's core packages: a .venv left from an earlier try
    is not handed to pip for minutes of retries. The OCR add-on alone is still tried (never a reason to stop)."""
    calls = _fake_pip(launch, monkeypatch, ["fastapi>=0.115,<1"], "Missing: ap_coder (pip install -e .)", source=[])
    with pytest.raises(launch.SetupError) as blocked:
        launch.ensure_packages({})
    assert calls == [] and "Nothing was installed" in str(blocked.value)
    calls = _fake_pip(launch, monkeypatch, ["rapidocr>=3.4,<3.5"], source=[])
    asked = len(company_network["asked"])
    launch.ensure_packages({})
    assert calls == [["rapidocr>=3.4,<3.5"]] and len(company_network["asked"]) == asked


def test_the_ocr_models_are_downloaded_through_the_computers_proxy(launch, monkeypatch, tmp_path):
    """D-231: the model downloads (urllib) go through the proxy this computer's settings name, as urllib reads them
    (Windows: the registry), with no HTTPS_PROXY set: nothing to pass on, but pinned."""
    import urllib.request

    asked: list[str] = []

    class Proxy(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's name
            asked.append(self.path)  # (a proxy is asked for the whole address)
            self.send_response(200)
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"model")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        for name in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
        monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": f"http://127.0.0.1:{server.server_port}"})
        monkeypatch.setattr(urllib.request, "_opener", None)  # (urlopen builds its opener again, reading them)
        launch.fetch_models.download("http://models.invalid/det.onnx", tmp_path / "det.onnx", waits=())
    finally:
        server.shutdown()
        server.server_close()
    assert asked == ["http://models.invalid/det.onnx"] and (tmp_path / "det.onnx").read_bytes() == b"model"


def test_the_lock_file_says_no_holder_once_its_start_has_let_go(lock, tmp_path, monkeypatch):
    """B-2508: the lock file kept the last holder's data folder after it let go, so a later start whose holder wrote
    none (an older AP Coder, or the moment before its line) read the earlier one's and could stop as if beside it."""
    monkeypatch.setenv("AP_PRIVATE_DIR", str(tmp_path / "demo"))
    assert lock.take_lock()
    assert lock.lock_holders_data().endswith("demo")
    lock.release_lock()
    assert lock.lock_holders_data() == ""


def test_the_readiness_summary_warns_when_scans_are_read_with_one_ocr_engine(launch, no_models, monkeypatch):
    """The OCR line was a green tick when scans were read by one engine, and it took PP-OCRv5's files by their
    presence while capture checks their SHA-256 (a damaged file: "OCR for scanned invoices", read with one). It is a
    warning now, checked as capture does; with both engines intact it is the same tick and words as before (B-3730)."""
    from ap_coder.ops import offline

    files = {"v4_det.onnx": b"made-up v4", "cls.onnx": b"made-up cls", "v5_det.onnx": b"made-up v5"}
    pinned = {name: offline.ModelFile(name, f"https://models.invalid/{name}", hashlib.sha256(data).hexdigest())
              for name, data in files.items()}  # fmt: skip
    monkeypatch.setattr(offline, "ppocrv4_files", lambda: (pinned["v4_det.onnx"], pinned["cls.onnx"]))
    monkeypatch.setattr(offline, "ppocrv5_files", lambda: (pinned["v5_det.onnx"], pinned["cls.onnx"]))
    monkeypatch.setattr(offline, "ocr_files", lambda: tuple(pinned.values()))
    monkeypatch.setattr(launch, "chat_status", lambda: SimpleNamespace(reachable=False, active=False, server="-"))
    monkeypatch.setattr(launch, "setup_check_lines", lambda: [])
    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP
    folder = offline.model_dir()
    for name, data in files.items():
        (folder / name).write_bytes(data)

    def ocr_line() -> tuple[str, str]:
        (line,) = [line for line in launch.readiness(("ok", "Packages: -")) if line[1].startswith("OCR")]
        return line

    assert ocr_line() == ("ok", "OCR for scanned invoices")
    (folder / "v5_det.onnx").write_bytes(b"damaged")
    assert ocr_line() == ("warn", f"OCR for scanned invoices ({launch.one_engine(True)})")
    (folder / "v5_det.onnx").unlink()
    assert ocr_line() == ("warn", f"OCR for scanned invoices ({launch.one_engine(True)})")


@pytest.fixture
def copy_in(no_models, monkeypatch, tmp_path):
    """Two made-up OCR model files, each with its pinned SHA-256, and the data folder's models folder IT copies them
    into by hand."""
    from ap_coder.ops import offline

    files = {"v5_det.onnx": b"made-up v5 det", "v5_rec.onnx": b"made-up v5 rec"}
    pinned = tuple(offline.ModelFile(name, f"https://www.modelscope.cn/{name}", hashlib.sha256(data).hexdigest())
                   for name, data in files.items())  # fmt: skip
    monkeypatch.setattr(offline, "ocr_files", lambda: pinned)
    folder = tmp_path / "data_models"  # (no_models: the data folder's models folder)
    folder.mkdir()
    return no_models, folder, files


def test_ocr_model_files_copied_into_the_data_folders_models_folder_are_put_in_place_at_the_next_start(
    launch, copy_in, monkeypatch, capsys
):
    """On a copy that cannot download (AP_ALLOW_INTERNET=0 here), the second OCR engine had no repair but the offline
    bundle. Its files copied by hand into the data folder's models folder are put in place at the next start, each only
    if its SHA-256 is the pinned one; none is downloaded. A file copied there makes a failed try run again (D-432)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: False)
    state: dict = {}
    launch.ensure_models(first=True, state=state)  # nothing copied in yet: said once, with the repair
    out = capsys.readouterr().out
    assert "never downloads them" in out and offline.ppocrv5_repair() in out and state["models_failed"]
    launch.ensure_models(first=False, state=state)
    assert capsys.readouterr().out == ""  # (not tried again: nothing changed)

    (folder / "v5_det.onnx").write_bytes(files["v5_det.onnx"])
    (folder / "v5_rec.onnx").write_bytes(b"damaged")
    launch.ensure_models(first=False, state=state)  # a file copied in: tried again
    target = offline.model_dir()
    assert (target / "v5_det.onnx").read_bytes() == files["v5_det.onnx"] and not (target / "v5_rec.onnx").exists()
    assert "models_failed" in state and "OCR models ready" not in capsys.readouterr().out

    (folder / "v5_rec.onnx").write_bytes(files["v5_rec.onnx"])  # the right file this time
    launch.ensure_models(first=False, state=state)
    out = capsys.readouterr().out
    assert (target / "v5_rec.onnx").read_bytes() == files["v5_rec.onnx"] and "models_failed" not in state
    assert f"OCR models ready: 1 copied from {folder}; 1 already in place." in out
    assert downloads == []


def test_a_copy_from_the_code_alone_on_a_blocked_network_takes_the_copied_in_files_without_downloading(
    launch, copy_in, monkeypatch, capsys, tmp_path
):
    """From GitHub's ZIP on a network that blocks the model sites (the table finder's model in place): the OCR model
    files IT copied into the data folder's models folder are put in place and nothing is asked of the sites (D-432)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setattr(launch, "plain_download", lambda: True)
    monkeypatch.setattr(offline, "table_finder_path", lambda: tmp_path / "data_models" / "finder.onnx")
    for name, data in files.items():
        (folder / name).write_bytes(data)
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    assert downloads == [] and "Downloading" not in out and "models_failed" not in state
    assert f"OCR models ready: 2 copied from {folder}." in out


def test_a_damaged_ocr_model_file_is_repaired_at_a_later_start_as_the_words_say(launch, copy_in, monkeypatch, capsys):
    """A damaged PP-OCRv5 file in place (the right name, the wrong bytes) is one engine for capture, and the launcher's
    readiness line, Settings → Reading and the doctor say what repairs it: the files copied into the data folder's
    models folder, the bundle unzipped again, or a download at the next start. On a later start the launcher only
    looked whether the files were there, so none of these ever replaced it. Each file is checked by its SHA-256 at
    every start now, as capture checks it (B-3738)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: False)
    target = offline.model_dir()
    (target / "v5_det.onnx").write_bytes(b"damaged")
    (target / "v5_rec.onnx").write_bytes(files["v5_rec.onnx"])
    state: dict = {}
    launch.ensure_models(first=False, state=state)  # nothing copied in: said once, with the repair
    out = capsys.readouterr().out
    assert offline.ppocrv5_repair() in out and state["models_failed"]
    assert (target / "v5_det.onnx").read_bytes() == b"damaged"

    for name, data in files.items():
        (folder / name).write_bytes(data)
    launch.ensure_models(first=False, state=state)
    out = capsys.readouterr().out
    assert (target / "v5_det.onnx").read_bytes() == files["v5_det.onnx"] and "models_failed" not in state
    assert f"OCR models ready: 1 copied from {folder}; 1 already in place." in out
    assert downloads == []


def test_a_damaged_ocr_model_file_is_put_back_from_the_bundles_models_folder_at_a_later_start(
    launch, no_models, monkeypatch, tmp_path, capsys
):
    """On a copy from the offline bundle, a damaged PP-OCRv5 file is put back from the bundle's models folder at the
    next start, as the words for it say (unzip the bundle again, then start AP Coder), with nothing downloaded
    (B-3738)."""
    fetch_models, downloads = no_models
    from ap_coder.ops import offline

    data = b"made-up v5 det"
    model = offline.ModelFile("v5_det.onnx", "https://www.modelscope.cn/v5_det.onnx", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(offline, "ocr_files", lambda: (model,))
    bundle = tmp_path / "models"
    bundle.mkdir()
    (bundle / model.name).write_bytes(data)
    target = offline.model_dir()
    (target / model.name).write_bytes(b"damaged")
    state: dict = {}
    launch.ensure_models(first=False, state=state)
    assert (target / model.name).read_bytes() == data and "models_failed" not in state
    assert "OCR models ready" in capsys.readouterr().out and downloads == []


@pytest.fixture
def held(monkeypatch):
    """The OCR model files another program holds without read sharing (on Windows: a copy still writing it): opening
    one to check its SHA-256 raises, as Windows does. Add a path to hold it, remove it to let go."""
    from ap_coder.ops import offline

    paths: set[Path] = set()
    real = offline.sha256

    def sha256(path):
        if Path(path) in paths:
            raise PermissionError(13, "The process cannot access the file because it is being used by another "
                                  "process", str(path))  # fmt: skip
        return real(path)

    monkeypatch.setattr(offline, "sha256", sha256)
    return paths


def _ocr_line(launch, monkeypatch) -> tuple[str, str]:
    monkeypatch.setattr(launch, "chat_status", lambda: SimpleNamespace(reachable=False, active=False, server="-"))
    monkeypatch.setattr(launch, "setup_check_lines", lambda: [])
    (line,) = [line for line in launch.readiness(("ok", "Packages: -")) if line[1].startswith("OCR")]
    return line


@pytest.mark.parametrize("first", [False, True], ids=["later start", "first start"])
def test_an_ocr_model_file_that_cannot_be_read_never_stops_the_start(launch, copy_in, held, monkeypatch, capsys, first):
    """A PP-OCRv5 file in place that another program holds (or a copy still writes) raised PermissionError where its
    SHA-256 is checked, now at every start (B-3738): the start stopped on "an unexpected error". It counts as not
    there: the start goes on, said and warned as for a missing engine, and the file is left where it is (B-3741)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: False)
    monkeypatch.setattr(offline, "ppocrv4_files", lambda: ())
    monkeypatch.setattr(offline, "ppocrv5_files", offline.ocr_files)
    target = offline.model_dir()
    for name, data in files.items():
        (target / name).write_bytes(data)
    held.add(target / "v5_rec.onnx")
    state: dict = {}
    launch.ensure_models(first=first, state=state)
    out = capsys.readouterr().out
    assert offline.ppocrv5_repair() in out and state["models_failed"]
    assert _ocr_line(launch, monkeypatch) == ("warn", f"OCR for scanned invoices ({launch.one_engine(True)})")
    assert (target / "v5_rec.onnx").read_bytes() == files["v5_rec.onnx"] and downloads == []
    held.clear()  # let go: the next start finds both engines
    launch.ensure_models(first=False, state=state)
    assert "models_failed" not in state and capsys.readouterr().out == ""
    assert _ocr_line(launch, monkeypatch) == ("ok", "OCR for scanned invoices")


def test_an_ocr_model_file_still_being_copied_in_is_passed_over_and_taken_at_the_next_start(
    launch, copy_in, held, monkeypatch, capsys
):
    """A file in the data folder's models folder still being copied in (held, on Windows) stopped the start where it
    was checked (D-432). It is passed over, said, and not taken as a try that failed: the next start takes it, even
    with nothing changed in that folder (B-3741)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: False)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    held.add(folder / "v5_rec.onnx")
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    target = offline.model_dir()
    assert (target / "v5_det.onnx").read_bytes() == files["v5_det.onnx"]
    assert sorted(p.name for p in target.iterdir()) == ["v5_det.onnx"]  # (nothing under its name, no .part left)
    assert f"v5_rec.onnx in {folder} could not be read yet: it is taken at the next start." in out
    assert "models_failed" not in state
    held.clear()
    launch.ensure_models(first=False, state=state)
    out = capsys.readouterr().out
    assert (target / "v5_rec.onnx").read_bytes() == files["v5_rec.onnx"] and "models_failed" not in state
    assert f"OCR models ready: 1 copied from {folder}; 1 already in place." in out and downloads == []


def test_a_copy_in_cut_off_half_way_leaves_no_damaged_file_under_the_models_name(launch, copy_in, monkeypatch, capsys):
    """A copy from the data folder's models folder that fails half-way (the source let go of, a full disk) leaves
    nothing under the model's own name, nor its part: the start goes on, and the next one copies it again (B-3741)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: False)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    real = fetch_models.shutil.copyfile

    def cut_off(src, dst):
        Path(dst).write_bytes(Path(src).read_bytes()[:5])
        raise PermissionError(13, "The process cannot access the file", str(src))

    monkeypatch.setattr(fetch_models.shutil, "copyfile", cut_off)
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    target = offline.model_dir()
    assert list(target.iterdir()) == [] and "Couldn't get v5_det.onnx" in capsys.readouterr().out
    monkeypatch.setattr(fetch_models.shutil, "copyfile", real)
    launch.ensure_models(first=False, state=state)
    assert sorted(p.name for p in target.iterdir()) == ["v5_det.onnx", "v5_rec.onnx"] and downloads == []


@pytest.mark.parametrize("fault", ["disk full", "destination", "source"])
def test_a_copy_in_that_fails_says_why_in_true_words_at_each_start(launch, copy_in, monkeypatch, capsys, fault):
    """Offline, a copy from the data folder's models folder that failed said "Copying the OCR models from ... (once)."
    and "the download didn't finish" at every start: nothing is downloaded, and a full disk or a folder that cannot be
    written to was never named. It says the copy didn't finish, why where the error tells it, and that it is tried
    again at the next start, which it still is (B-3741)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: False)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    target = offline.model_dir()

    def failing(src, dst):
        if fault == "disk full":
            raise OSError(28, "No space left on device")
        if fault == "destination":
            raise PermissionError(13, "Permission denied", str(dst))
        raise PermissionError(13, "The process cannot access the file", str(src))

    monkeypatch.setattr(fetch_models.shutil, "copyfile", failing)
    cause = {"disk full": "the disk is full", "destination": f"the folder {target} cannot be written to",
             "source": "the file could not be read"}[fault]  # fmt: skip
    state: dict = {}
    for start in range(3):
        launch.ensure_models(first=start == 0, state=state)
        out = capsys.readouterr().out
        assert f"Copying the OCR models from {folder}.\n" in out and "(once)" not in out, start
        for name in files:
            said = f"  Couldn't get {name}: the copy didn't finish because {cause}; it is tried again at the next start"
            assert said + ".\n" in out, (start, out)
        assert "download" not in out and "models_failed" not in state
    assert list(target.iterdir()) == [] and downloads == []


@pytest.mark.parametrize("held", ["the model file", "its part"])
def test_a_copy_in_stopped_by_a_file_another_program_holds_never_says_the_folder_cannot_be_written(
    launch, copy_in, monkeypatch, capsys, held
):
    """A copy from the data folder's models folder refused on one file of the models folder (the damaged model file
    it replaces, or a ".part" left by an earlier try, held by an antivirus or a sync tool, or read-only) said "the
    folder ... cannot be written to", which sends a person to the folder's rights: the folder can be written. It says
    a file in the folder is in use by another program or read-only; a full disk or a folder that cannot be written to
    is said as before, with no parentheses inside the parentheses of the closing line (B-3766)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: False)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    target = offline.model_dir()
    model = target / "v5_rec.onnx"
    model.write_bytes(b"damaged")
    refused = model if held == "the model file" else target / "v5_rec.onnx.part"
    refused.write_bytes(b"damaged")
    real_copy, real_replace = fetch_models.shutil.copyfile, fetch_models.os.replace

    def copy(src, dst):
        if Path(dst) == refused:
            raise PermissionError(13, "The process cannot access the file", str(dst))
        return real_copy(src, dst)

    def replace(src, dst):
        if Path(dst) == refused:
            raise PermissionError(13, "Access is denied", str(src), None, str(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(fetch_models.shutil, "copyfile", copy)
    monkeypatch.setattr(fetch_models.os, "replace", replace)
    launch.ensure_models(first=False, state={})
    out = capsys.readouterr().out
    assert (
        f"  Couldn't get v5_rec.onnx: the copy didn't finish because a file in the folder {target} is in use by "
        "another program or read-only; it is tried again at the next start.\n"
    ) in out, out
    assert "cannot be written" not in out and (target / "v5_det.onnx").read_bytes() == files["v5_det.onnx"]
    full = fetch_models.copy_reason(OSError(28, "No space left on device"), folder, target)
    assert full == "the copy didn't finish because the disk is full"


@pytest.mark.parametrize("downloads_allowed", [False, True])
def test_a_copy_in_refused_where_its_files_cannot_even_be_looked_at_never_stops_the_start(
    launch, copy_in, monkeypatch, capsys, tmp_path, downloads_allowed
):
    """A copy from the data folder's models folder refused on a file of a models folder whose files cannot even be
    looked at (no right to search it, or a path the system refuses): telling a file in use from a folder that cannot
    be written to asked whether that file is there, which raised on Python 3.11 to 3.13, and the start stopped on "an
    unexpected error" (Python 3.14 answers "not there" instead). A look that fails is taken as not there on every
    Python: a folder whose files cannot be looked at cannot be written to either, and that is said; the start goes on,
    offline and with downloads allowed (B-3770). ``Path.exists`` is what the code calls, so it stands in for the
    refused look (``os.stat`` is not reached by it on every Python)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: downloads_allowed)
    monkeypatch.setattr(offline, "table_finder_path", lambda: tmp_path / "finder.onnx")  # (in place: nothing to get)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    target = offline.model_dir()
    real_exists = Path.exists

    def refused(src, dst):
        raise PermissionError(13, "Permission denied", str(dst))

    def exists(self, *args, **kwargs):
        if self.parent == target:
            raise PermissionError(13, "Permission denied", str(self))
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(fetch_models.shutil, "copyfile", refused)
    monkeypatch.setattr(Path, "exists", exists)
    state: dict = {}
    for start in range(2):
        launch.ensure_models(first=start == 0, state=state)
        out = capsys.readouterr().out
        for name in files:
            said = f"  Couldn't get {name}: the copy didn't finish because the folder {target} cannot be written to"
            assert said in out, (start, out)
        assert "in use by another program" not in out
    assert list(target.iterdir()) == [] and downloads == []


@pytest.mark.parametrize("allowed_by", ["the code alone", "the opt-in"])
def test_with_downloads_allowed_a_failed_copy_in_leaves_when_it_is_tried_again_to_the_closing_line(
    launch, copy_in, monkeypatch, capsys, tmp_path, allowed_by
):
    """With downloads allowed, a copy from the data folder's models folder cut off (a full disk) said each file is
    "tried again at the next start", true only offline: there the try counts, 3 starts a day, so the day's third start
    said it beside "AP Coder will try again tomorrow", and the fourth tried nothing. Each file's line now says no time;
    the closing line, which counts the day's tries, says when (B-3771)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setattr(launch, "plain_download", lambda: allowed_by == "the code alone")
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1" if allowed_by == "the opt-in" else "0")
    monkeypatch.setattr(offline, "table_finder_path", lambda: tmp_path / "finder.onnx")  # (in place: nothing to get)
    for name, data in files.items():
        (folder / name).write_bytes(data)

    def disk_full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(fetch_models.shutil, "copyfile", disk_full)
    state: dict = {}
    for when in ("next time it starts", "next time it starts", "tomorrow"):
        launch.ensure_models(first=not state, state=state)
        out = capsys.readouterr().out
        for name in files:
            assert f"  Couldn't get {name}: the copy didn't finish because the disk is full.\n" in out, (when, out)
        assert "next start" not in out and f"AP Coder will try again {when};" in out, (when, out)
    launch.ensure_models(first=False, state=state)
    assert capsys.readouterr().out == "" and downloads == [] and list(offline.model_dir().iterdir()) == []


@pytest.mark.parametrize("sites", ["answer", "fail"])
@pytest.mark.parametrize("allowed_by", ["the code alone", "the opt-in"])
def test_with_downloads_allowed_a_copied_in_file_not_readable_yet_is_downloaded_with_no_promise_of_the_next_start(
    launch, copy_in, held, monkeypatch, capsys, tmp_path, allowed_by, sites
):
    """With downloads allowed, a file in the data folder's models folder that could not be read yet (held by another
    program) was said as "it is taken at the next start", but that same start downloads it, and on the day's third
    failed try the closing line says "tomorrow". Its line now says only that it could not be read yet; the download,
    its lines and the closing line are unchanged (B-3774, the rule of B-3771 for B-3741's line)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setattr(launch, "plain_download", lambda: allowed_by == "the code alone")
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1" if allowed_by == "the opt-in" else "0")
    monkeypatch.setattr(offline, "table_finder_path", lambda: tmp_path / "finder.onnx")  # (in place: nothing to get)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    held.add(folder / "v5_rec.onnx")

    def download(url, dest, waits=None, timeout=None, elsewhere=False):
        downloads.append(url)
        if sites == "fail":
            raise OSError("network blocked")
        Path(dest).write_bytes(files[url.rsplit("/", 1)[-1]])

    monkeypatch.setattr(fetch_models, "download", download)
    target = offline.model_dir()
    state: dict = {}
    for when in ("next time it starts", "next time it starts", "tomorrow"):
        monkeypatch.setattr(fetch_models, "_told", set())  # (each start is its own run)
        launch.ensure_models(first=not state, state=state)
        out = capsys.readouterr().out
        assert f"  v5_rec.onnx in {folder} could not be read yet.\n" in out and "next start" not in out, out
        assert "Downloading v5_rec.onnx ..." in out, out
        if sites == "answer":
            assert "OCR models ready: 1 downloaded; 1 already in place." in out, out
            assert (target / "v5_rec.onnx").read_bytes() == files["v5_rec.onnx"] and state == {}
            break
        assert f"AP Coder will try again {when};" in out, (when, out)
    assert downloads == ["https://www.modelscope.cn/v5_rec.onnx"] * (1 if sites == "answer" else 3)


def test_offline_a_copied_in_file_not_readable_yet_is_still_said_as_taken_at_the_next_start(
    launch, copy_in, held, monkeypatch, capsys
):
    """Offline the copy from the data folder's models folder does take a file that could not be read yet at the next
    start (B-3741): its line still says so, at each start it is held, and nothing is downloaded (B-3774)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    monkeypatch.setattr(launch, "plain_download", lambda: False)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    held.add(folder / "v5_rec.onnx")
    state: dict = {}
    for _start in range(2):
        monkeypatch.setattr(fetch_models, "_told", set())  # (each start is its own run)
        launch.ensure_models(first=not state, state=state)
        out = capsys.readouterr().out
        said = f"  v5_rec.onnx in {folder} could not be read yet: it is taken at the next start.\n"
        assert out == f"Copying the OCR models from {folder}.\n{said}"
        assert "models_failed" not in state
    held.clear()
    launch.ensure_models(first=False, state=state)
    assert f"OCR models ready: 1 copied from {folder}; 1 already in place." in capsys.readouterr().out
    assert (offline.model_dir() / "v5_rec.onnx").read_bytes() == files["v5_rec.onnx"] and downloads == []


def test_a_part_file_another_program_holds_never_stops_the_start_nor_counts_as_the_model(
    launch, copy_in, monkeypatch, capsys, tmp_path
):
    """A download's ".part" file that could not be removed after a failed try (held by an antivirus or a sync tool, on
    Windows) stopped the start on "an unexpected error" where it was cleaned up. It is left where it is: the start goes
    on with the same warning as any other failed try, the ".part" never counts as the model even holding its whole
    file, and the next try overwrites it."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP: downloads allowed
    monkeypatch.setattr(offline, "table_finder_path", lambda: tmp_path / "data_models" / "finder.onnx")
    monkeypatch.setattr(offline, "ppocrv4_files", lambda: ())
    monkeypatch.setattr(offline, "ppocrv5_files", offline.ocr_files)
    target = offline.model_dir()
    part = target / "v5_det.onnx.part"
    part.write_bytes(files["v5_det.onnx"])  # (left by an earlier try: the whole file, under the part's name)
    held = {part}
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if self in held:
            raise PermissionError(13, "The process cannot access the file because it is being used by another "
                                  "process", str(self))  # fmt: skip
        return real_unlink(self, missing_ok=missing_ok)

    serving: list[bool] = []

    def download(url, dest, waits=None, timeout=None, elsewhere=False):
        downloads.append(url)
        if Path(dest) in held:
            raise PermissionError(13, "The process cannot access the file", str(dest))
        if not serving:
            raise OSError("network blocked")
        Path(dest).write_bytes(files[url.rsplit("/", 1)[-1]])

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(fetch_models, "download", download)
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    assert "Couldn't download the OCR models" in out and "will try again next time it starts" in out
    assert state["models_failed"] and part.read_bytes() == files["v5_det.onnx"]
    assert not (target / "v5_det.onnx").exists()
    assert _ocr_line(launch, monkeypatch) == ("warn", f"OCR for scanned invoices ({launch.one_engine(True)})")

    held.clear()  # let go; the sites answer
    serving.append(True)
    launch.ensure_models(first=False, state=state)
    assert "OCR models ready: 2 downloaded." in capsys.readouterr().out and "models_failed" not in state
    assert sorted(p.name for p in target.iterdir()) == ["v5_det.onnx", "v5_rec.onnx"]
    assert _ocr_line(launch, monkeypatch) == ("ok", "OCR for scanned invoices")


def test_a_models_folder_that_cannot_be_made_never_stops_the_start(launch, copy_in, monkeypatch, capsys, tmp_path):
    """The folder a model file is fetched into is made first; one that could not be made (a data folder that cannot
    be written to, or a file where the folder should be) stopped the start on "an unexpected error". The try fails,
    said with why, and the start goes on; nothing is downloaded for that folder."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP: the table finder is due
    for name, data in files.items():
        (offline.model_dir() / name).write_bytes(data)  # (the OCR models in place)
    blocked = tmp_path / "data_folder_file"
    blocked.write_bytes(b"a file where the data folder should be")
    monkeypatch.setattr(offline, "table_finder_dirs", lambda: [tmp_path / "code_models", blocked / "models"])
    state: dict = {}
    launch.ensure_models(first=True, state=state)
    out = capsys.readouterr().out
    assert (
        f"Couldn't download the table finder's model (the folder {blocked / 'models'} cannot be written to). AP "
        "Coder will try again next time it starts; line items are still read without it meanwhile."
    ) in out
    assert state["models_failed"] and downloads == []


def test_how_it_runs_says_a_model_file_held_in_place_is_fetched_again_as_the_launcher_does(
    launch, no_models, held, monkeypatch, capsys, tmp_path
):
    """docs/HOW_IT_RUNS.md said a model file another program holds counts as missing and never stops the start, not
    that with downloads allowed the launcher fetches it again: from its site, then its mirror, on 3 starts a day at
    most (Windows refuses to replace a held file), each start going on."""
    fetch_models, downloads = no_models
    from ap_coder.ops import offline

    data = b"made-up v5 det"
    model = offline.ModelFile("v5_det.onnx", "https://www.modelscope.cn/v5_det.onnx",
                              hashlib.sha256(data).hexdigest(), "https://huggingface.co/v5_det.onnx")  # fmt: skip
    monkeypatch.setattr(offline, "ocr_files", lambda: (model,))
    monkeypatch.setattr(launch, "plain_download", lambda: True)  # GitHub's ZIP: downloads allowed
    monkeypatch.setattr(offline, "table_finder_path", lambda: tmp_path / "finder.onnx")
    target = offline.model_dir() / model.name
    target.write_bytes(data)
    held.add(target)

    def download(url, dest, waits=None, timeout=None, elsewhere=False):
        downloads.append(url.split("/")[2])
        Path(dest).write_bytes(data)

    real_replace = fetch_models.os.replace

    def replace_held(src, dst):
        if Path(dst) in held:
            raise PermissionError(13, "Access is denied", str(src), None, str(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(fetch_models, "download", download)
    monkeypatch.setattr(fetch_models.os, "replace", replace_held)
    state: dict = {}
    for start in range(4):
        launch.ensure_models(first=start == 0, state=state)
        assert target.read_bytes() == data and state["models_failed"]
    assert downloads == ["www.modelscope.cn", "huggingface.co"] * 3 and "Couldn't download" in capsys.readouterr().out
    section = (ROOT / "docs" / "HOW_IT_RUNS.md").read_text(encoding="utf-8").split("## 7. ", 1)[1].split("\n## ")[0]
    said = " ".join(section.split())
    assert ("With downloads allowed, a model file in place but held by another program at a start counts as not "
            "there, so the launcher fetches it again (twice a start at most: from its site, then its mirror; on 3 "
            "starts a day at most) and goes on either way") in said  # fmt: skip


def test_the_readiness_summary_says_the_ocr_line_once_with_its_mark_and_logs_nothing(
    launch, copy_in, monkeypatch, caplog
):
    """With the second engine's files missing, the readiness summary asked `ppocrv5_ready`, which logs its repair: the
    launcher sets up no logging, so Python printed it on stderr, a second time with no mark and not in launch.log. The
    summary checks the same files by the same SHA-256 check and logs nothing (B-3742; B-3730's mark the only change)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    monkeypatch.setattr(offline, "_warned", set())
    monkeypatch.setattr(offline, "ppocrv4_files", lambda: ())
    monkeypatch.setattr(offline, "ppocrv5_files", offline.ocr_files)
    (offline.model_dir() / "v5_det.onnx").write_bytes(files["v5_det.onnx"])
    with caplog.at_level("DEBUG"):
        line = _ocr_line(launch, monkeypatch)
    assert line == ("warn", f"OCR for scanned invoices ({launch.one_engine(True)})")
    assert [r for r in caplog.records if r.name.startswith("ap_coder") and r.levelname == "WARNING"] == []
    (offline.model_dir() / "v5_rec.onnx").write_bytes(files["v5_rec.onnx"])
    assert _ocr_line(launch, monkeypatch) == ("ok", "OCR for scanned invoices")


@pytest.mark.parametrize("online", [False, True], ids=["offline", "downloads allowed"])
def test_a_copied_in_ocr_model_file_that_is_not_the_right_one_is_named(launch, copy_in, monkeypatch, capsys, tmp_path,
                                                                        online):  # fmt: skip
    """A file in the data folder's models folder with the right name and the wrong bytes was passed over without a
    word, and the window said again to copy the files there. It is named, with its folder and to copy it again (before
    any download of it), and still never put in place (B-3745)."""
    (fetch_models, downloads), folder, files = copy_in
    from ap_coder.ops import offline

    if online:
        monkeypatch.setattr(launch, "plain_download", lambda: True)
        monkeypatch.setattr(offline, "table_finder_path", lambda: tmp_path / "data_models" / "finder.onnx")
    else:
        monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
        monkeypatch.setattr(launch, "plain_download", lambda: False)
    (folder / "v5_det.onnx").write_bytes(files["v5_det.onnx"])
    (folder / "v5_rec.onnx").write_bytes(b"not the model")
    launch.ensure_models(first=True, state={})
    out = capsys.readouterr().out
    said = f"v5_rec.onnx in {folder} is not the right file (its SHA-256 differs from the one it should have): copy it"
    assert out.count(said) == 1 and "v5_det.onnx in" not in out
    assert not (offline.model_dir() / "v5_rec.onnx").exists()
    assert (offline.model_dir() / "v5_det.onnx").read_bytes() == files["v5_det.onnx"]
    if online:
        assert out.index(said) < out.index("Downloading v5_rec.onnx") and downloads
