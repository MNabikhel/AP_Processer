"""An AP Coder already running when a start begins (scripts/running.py): the same version is opened, a newer one is
never stopped, and an older one (AP Coder 0.2's server, or 0.1's Streamlit dashboard) is stopped first, so two
versions never run on one database."""

from __future__ import annotations

import contextlib
import http.server
import json
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from tests.scripts import load_script

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def running():
    module = load_script("running", "ap_script_running")
    return module


@pytest.fixture
def server(tmp_path):
    """A stand-in for ``python -m ap_coder serve``: /healthz says who it is, /shutdown (with the right token) stops it,
    and it writes its server file into the data folder ``tmp_path / "data"``."""
    data = tmp_path / "data"
    data.mkdir()
    state = {"shutdowns": [], "version": "0.2.0", "folder": str(tmp_path / "B")}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            if self.path != "/healthz":
                self.send_error(404)
                return
            body = json.dumps({"ok": True, "app": "ap-coder", "version": state["version"], "folder": state["folder"],
                               "pid": 4242, "port": port, **state.get("health", {})}).encode()  # fmt: skip
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            ok = self.path == "/shutdown" and self.headers.get("X-AP-Coder-Token") == "secret"
            state["shutdowns"].append(ok)
            self.send_response(200 if ok else 403)
            self.end_headers()
            if ok:  # as the real server: it stops and closes its port
                threading.Thread(target=lambda: (httpd.shutdown(), httpd.server_close()), daemon=True).start()

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    record = {"pid": 4242, "port": port, "token": "secret", "folder": state["folder"], "version": "0.2.0"}
    (data / ".ap_coder_server.json").write_text(json.dumps(record), encoding="utf-8")
    yield state, port, data
    httpd.shutdown()
    httpd.server_close()


def test_the_same_folder_and_version_is_opened(running, server, tmp_path):
    state, port, data = server
    verdict = running.take_over(tmp_path / "B", "0.2.0", [], data, say=lambda m: None)
    assert verdict == ("open", port) and state["shutdowns"] == []


def test_a_newer_version_is_opened_never_stopped(running, server, tmp_path):
    state, port, data = server
    state["version"] = "0.3.0"
    assert running.take_over(tmp_path / "A", "0.2.0", [], data, say=lambda m: None) == ("newer", port)
    assert state["shutdowns"] == []


@pytest.mark.parametrize("ours", ["0.2.1", "0.2.0"])
def test_an_older_version_or_another_folder_is_stopped_with_its_token(running, server, tmp_path, ours):
    state, port, data = server
    said: list[str] = []
    folder = tmp_path / ("B" if ours != "0.2.0" else "C")  # a newer version here, or the same one in another folder
    assert running.take_over(folder, ours, [], data, say=said.append) == ("clear", None)
    assert state["shutdowns"] == [True] and not running.listening(port)
    assert "stopping it" in said[0] and "Stopped it" in said[1]


def test_a_server_that_cannot_be_stopped_waits_for_the_person(running, server, tmp_path, monkeypatch):
    state, port, data = server
    monkeypatch.setattr(running, "stop", lambda server, wait=0: False)
    said: list[str] = []
    assert running.take_over(tmp_path / "C", "0.3.0", [], data, say=said.append, patience=0.5) == ("blocked", port)
    assert any("Close the old AP Coder window, then start again" in s for s in said)


@pytest.mark.parametrize("ours", ["0.2.0", "0.2.1", "0.1.9"])
def test_another_accounts_ap_coder_is_never_opened_nor_stopped(running, server, tmp_path, ours):
    """B-168: two Windows accounts share one AP Coder folder and data folder: the second person's double-click opened
    the first person's dashboard (approving under their name), or stopped it under them for an update."""
    import getpass

    state, port, data = server
    state["health"] = {"user": "someone-else"}
    assert running.take_over(tmp_path / "B", ours, [], data, say=lambda m: None) == ("other", port)
    assert state["shutdowns"] == [] and running.listening(port)
    assert running.find([], data)[0].user == "someone-else"
    state["health"] = {"user": getpass.getuser().upper()}  # this person's own (Windows names ignore case)
    assert running.take_over(tmp_path / "B", "0.2.0", [], data, say=lambda m: None) == ("open", port)


@pytest.mark.parametrize("theirs", ["0.2.0", "0.3.0"])
def test_an_ap_coder_open_on_another_data_folder_is_never_opened_for_this_one(running, server, tmp_path, theirs):
    """B-2350: the guide's made-up company (AP_PRIVATE_DIR=...\\try), left running from the same folder and version,
    was "opened" by the double-click of the tester's own data: the folder and version were compared, never the data.
    It is left serving its own data, said, and this start goes on (on the next free port)."""
    state, port, data = server
    state["version"], state["health"] = theirs, {"data": str(tmp_path / "try")}
    said: list[str] = []
    assert running.take_over(tmp_path / "B", "0.2.0", [port], data, say=said.append) == ("clear", None)
    assert state["shutdowns"] == [] and running.listening(port)
    assert len(said) == 1 and str(tmp_path / "try") in said[0] and f"port {port}" in said[0]
    state["health"] = {"data": str(data)}  # its own data: opened, as before
    assert running.take_over(tmp_path / "B", "0.2.0", [], data, say=said.append)[1] == port


def test_a_demo_leaves_the_persons_own_ap_coder_running(running, server, tmp_path, monkeypatch):
    """B-4322: the demo unzipped into a folder of its own stopped the person's own AP Coder, open on their own data from
    its own folder, though its run sheet says it is never touched. One on the demo's own data is still stopped: never
    two on one database; and an ordinary start still takes over."""
    state, port, data = server
    state["health"] = {"data": str(tmp_path / "their own data")}
    monkeypatch.setenv("AP_DEMO", "1")
    said: list[str] = []
    assert running.take_over(tmp_path / "demo", "0.2.1", [port], data, say=said.append) == ("clear", None)
    assert state["shutdowns"] == [] and running.listening(port)
    assert len(said) == 1 and "left as it is" in said[0]
    state["health"] = {"data": str(data)}
    assert running.take_over(tmp_path / "demo", "0.2.1", [port], data, say=said.append) == ("clear", None)
    assert state["shutdowns"] == [True] and not running.listening(port)


def test_an_ordinary_start_still_takes_over_from_one_on_other_data(running, server, tmp_path, monkeypatch):
    state, port, data = server
    state["health"] = {"data": str(tmp_path / "other data")}
    monkeypatch.delenv("AP_DEMO", raising=False)
    assert running.take_over(tmp_path / "new", "0.2.1", [port], data, say=lambda m: None) == ("clear", None)
    assert state["shutdowns"] == [True]


def test_nothing_running_is_clear(running, tmp_path):
    assert running.take_over(tmp_path, "0.2.0", [9], tmp_path, say=lambda m: None) == ("clear", None)


FAKE_STREAMLIT = textwrap.dedent(
    """
    import http.server, sys
    class H(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.send_response(200 if self.path == "/app/static/InterVariable.woff2" else 404)
            self.end_headers()
    s = http.server.HTTPServer(("127.0.0.1", 0), H)
    print(s.server_address[1], flush=True)
    s.serve_forever()
    """
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="finds the port's owner through /proc")
def test_an_ap_coder_0_1_dashboard_is_found_by_its_port_and_stopped(running, tmp_path):
    """The Streamlit-era dashboard has no /healthz and no token: its process is found by its port, checked to be
    ``streamlit run ...ap_coder/dashboard.py``, and ended."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "streamlit").write_text(FAKE_STREAMLIT, encoding="utf-8")
    old = tmp_path / "AP Coder 0.1"
    proc = subprocess.Popen([sys.executable, str(bindir / "streamlit"), "run", str(old / "ap_coder" / "dashboard.py")],
                            stdout=subprocess.PIPE, text=True)  # fmt: skip
    try:
        port = int(proc.stdout.readline())
        found = running.find([port], None)
        assert [s.legacy for s in found] == [True]
        said: list[str] = []
        assert running.take_over(tmp_path / "B", "0.2.0", [port], None, say=said.append) == ("clear", None)
        proc.wait(timeout=10)
        assert "0.1 (the Streamlit dashboard)" in said[0] and str(old) in said[0]
    finally:
        proc.kill()


FAKE_WATCH = "import sys, time\nprint('watching', flush=True)\nwhile True:\n    time.sleep(0.1)\n"


def _fake_worker(tmp_path, command: str) -> subprocess.Popen:
    """A process whose command line is ``python -m ap_coder <command>`` (a stand-in package, so nothing is read)."""
    fake = tmp_path / f"fake-{command}"
    (fake / "ap_coder").mkdir(parents=True)
    (fake / "ap_coder" / "__init__.py").write_text("", encoding="utf-8")
    (fake / "ap_coder" / "__main__.py").write_text(FAKE_WATCH, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "ap_coder", command, "--every", "60"], cwd=fake,
                            stdout=subprocess.PIPE, text=True)  # fmt: skip
    assert proc.stdout.readline().strip() == "watching"
    return proc


def _worker_note(data: Path, proc: subprocess.Popen, command: str, folder: Path, version: str) -> None:
    note = {"pid": proc.pid, "command": command, "folder": str(folder), "version": version, "started": "x"}
    (data / f".ap_coder_worker-{proc.pid}.json").write_text(json.dumps(note), encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="reads the process's command line through /proc or ps")
def test_an_older_versions_watch_is_stopped_before_the_update(running, tmp_path):
    """B-167: an update stopped the older version's server, but its ``python -m ap_coder watch`` kept running on the
    same database; once the clean-up deleted its .venv, it marked every new invoice failed (ModuleNotFoundError),
    and the new version never read them again. An older watch or read-pages is stopped like an older server; this
    version's own is left running."""
    data = tmp_path / "data"
    data.mkdir()
    old = _fake_worker(tmp_path, "watch")
    same = _fake_worker(tmp_path, "read-pages")
    try:
        _worker_note(data, old, "watch", tmp_path / "AP Coder 0.2.0", "0.2.0")
        _worker_note(data, same, "read-pages", tmp_path / "AP Coder 0.2.1", "0.2.1")
        said: list[str] = []
        assert running.take_over(tmp_path / "AP Coder 0.2.1", "0.2.1", [], data, say=said.append) == ("clear", None)
        assert old.wait(timeout=10) is not None and same.poll() is None
        assert "AP Coder 0.2.0" in said[0] and "watch" in said[0] and "Stopped it" in said[1]
        assert str(tmp_path / "AP Coder 0.2.0") in running.stopped  # (its folder is cleaned up after the update)
        assert not (data / f".ap_coder_worker-{old.pid}.json").exists()
    finally:
        for proc in (old, same):
            proc.kill()
            proc.wait()


def test_a_worker_note_whose_process_is_gone_is_passed_over(running, tmp_path):
    (tmp_path / ".ap_coder_worker-1.json").write_text("{not json", encoding="utf-8")
    gone = {"pid": 2**22 + 12345, "command": "watch", "folder": "x", "version": "0.1.0"}
    (tmp_path / f".ap_coder_worker-{gone['pid']}.json").write_text(json.dumps(gone), encoding="utf-8")
    assert running.take_over(tmp_path, "0.2.0", [], tmp_path, say=lambda m: None) == ("clear", None)
    assert running.workers(tmp_path) == []


def _folder(path: Path, build: str = "") -> Path:
    """An AP Coder folder of this version; ``build``: its build stamp (a GitHub ZIP or a bundle), "" for none."""
    from ap_coder import __version__

    (path / "ap_coder").mkdir(parents=True)
    (path / "scripts").mkdir()
    (path / "pyproject.toml").write_text(f'[project]\nname = "ap-coder"\nversion = "{__version__}"\n', "utf-8")
    if build:
        (path / "ap_coder" / "BUILD").write_text(f"{build} 2026-11-10T10:00:00+00:00\n", encoding="utf-8")
    return path


@contextlib.contextmanager
def _real_note(monkeypatch, data: Path, proc: subprocess.Popen, command: str, folder: Path):
    """The note the real ``watch`` / ``read-pages`` of ``folder`` leaves in ``data`` (cli.running_note) for ``proc``."""
    from ap_coder.ops import cli

    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    with monkeypatch.context() as m:
        m.setattr(cli, "PROJECT_DIR", folder)
        m.setattr(cli.os, "getpid", lambda: proc.pid)
        note = cli.running_note(command)
        note.__enter__()
    try:
        yield
    finally:
        note.__exit__(None, None, None)


@pytest.mark.skipif(sys.platform == "win32", reason="reads the process's command line through /proc or ps")
def test_an_older_builds_read_pages_from_this_folder_is_stopped_when_a_newer_build_is_unzipped_over_it(
    running, tmp_path, monkeypatch
):
    """B-3825: a newer build of the same version unzipped over the folder (every release is 0.3.0 for now): the older
    build's read-pages kept running on the data, as the update was about to change its code underneath it, though an
    older build's dashboard of this folder is stopped (B-542). The worker's note says its build, and it is judged by
    it."""
    from ap_coder.core import paths

    data = tmp_path / "data"
    data.mkdir()
    folder = _folder(tmp_path / "AP Coder", build="a1a1a1a")
    proc = _fake_worker(tmp_path, "read-pages")
    try:
        with _real_note(monkeypatch, data, proc, "read-pages", folder):
            (folder / "ap_coder" / "BUILD").write_text("b2b2b2b 2026-11-20T11:00:00+00:00\n", encoding="utf-8")
            ident = paths.install_identity(folder)
            said: list[str] = []
            verdict = running.take_over(folder, ident["version"], [], data, say=said.append, build=ident["code"])
            assert verdict == ("clear", None)
            assert said and "(build a1a1a1a)" in said[0] and "read-pages" in said[0] and "Stopped it" in said[1]
            assert proc.wait(timeout=10) is not None
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="reads the process's command line through /proc or ps")
def test_this_builds_own_worker_is_left_running(running, tmp_path, monkeypatch):
    """This folder's own watch is never stopped by a start of the same build, however the build is told (here a folder
    with neither a build stamp nor git: a hash of its code)."""
    from ap_coder.core import paths

    data = tmp_path / "data"
    data.mkdir()
    folder = _folder(tmp_path / "AP Coder")
    own = _fake_worker(tmp_path, "watch")
    try:
        with _real_note(monkeypatch, data, own, "watch", folder):
            ident = paths.install_identity(folder)
            assert ident["code"]
            said: list[str] = []
            verdict = running.take_over(folder, ident["version"], [], data, say=said.append, build=ident["code"])
            assert verdict == ("clear", None) and said == []
            assert own.poll() is None
    finally:
        own.kill()
        own.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="reads the process's command line through /proc or ps")
def test_a_read_pages_from_before_workers_said_their_build_is_stopped_by_the_first_newer_build(running, tmp_path):
    """B-3853: every release is 0.3.0 for now, so the first build unzipped over the folder after B-3825 found the
    read-pages of the build before it judged as the same AP Coder: its note says no build at all (an AP Coder from
    before B-3825), and was left running on the data. A note without a build, from this folder and version, is
    older code than any start that knows its build; a start that doesn't (the installer) judges it as before."""
    from ap_coder import __version__

    data = tmp_path / "data"
    data.mkdir()
    folder = _folder(tmp_path / "AP Coder", build="b2b2b2b")
    before = _fake_worker(tmp_path, "read-pages")
    try:
        _worker_note(data, before, "read-pages", folder, __version__)  # (as running_note wrote it before B-3825)
        said: list[str] = []
        assert running.take_over(folder, __version__, [], data, say=said.append) == ("clear", None)
        assert said == [] and before.poll() is None  # (no build to judge by: left, as before)
        verdict = running.take_over(folder, __version__, [], data, say=said.append, build="b2b2b2b")
        assert verdict == ("clear", None)
        assert said and "read-pages" in said[0] and "Stopped it" in said[1]
        assert before.wait(timeout=10) is not None
        assert not list(data.glob(".ap_coder_worker-*"))
    finally:
        before.kill()
        before.wait()


def _git(folder: Path, *args: str) -> None:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(folder), *who, *args], check=True, capture_output=True)


@pytest.mark.parametrize("told", ["longer", "shorter", "watch without git", "start without git", "changed"])
def test_a_watch_of_the_code_in_a_checkout_is_not_stopped_when_its_build_is_told_another_way(
    running, tmp_path, monkeypatch, told
):
    """B-3868: in a git checkout one build can be told two ways: git's short commit grows as the repository does, and a
    watch scheduled where git does not answer says the hash of its code instead. Its watch of the code there now was
    stopped as another build's; it is left running, as before workers said their build. One whose code changed since
    is still stopped."""
    from ap_coder.core import paths

    folder = _folder(tmp_path / "AP Coder")
    (folder / "ap_coder" / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(folder, "init", "-q")
    _git(folder, "add", ".")
    _git(folder, "commit", "-q", "-m", "one")
    asked = paths._git_build

    def build(length: str, git: bool = True) -> str:
        _git(folder, "config", "core.abbrev", length)
        with monkeypatch.context() as m:
            m.setattr(paths, "_git_build", asked if git else lambda folder: ("", ""))
            return paths.install_identity(folder)["code"]

    theirs = build("12" if told == "shorter" else "7", git=told != "watch without git")
    if told == "changed":
        (folder / "ap_coder" / "a.py").write_text("x = 2\n", encoding="utf-8")
        _git(folder, "commit", "-q", "-a", "-m", "two")
    ours = build("12" if told == "longer" else "7", git=told != "start without git")
    assert theirs and ours and theirs != ours
    version = paths.install_identity(folder)["version"]
    watch = running.Worker(4242, "watch", version, str(folder), build=theirs)
    ended: list[int] = []
    monkeypatch.setattr(running, "workers", lambda data: [watch])
    monkeypatch.setattr(running, "stop_worker", lambda worker: ended.append(worker.pid) or True)
    said: list[str] = []
    assert running.take_over(folder, version, [], tmp_path, say=said.append, build=ours) == ("clear", None)
    assert ended == ([4242] if told == "changed" else []) and bool(said) == (told == "changed")


def test_only_ap_coder_processes_are_ever_ended(running):
    assert running.is_ap_coder_process("python -m streamlit run C:\\AP Coder\\ap_coder\\dashboard.py", legacy=True)
    assert running.is_ap_coder_process('"C:\\x\\streamlit.exe" run "C:\\AP\\ap_coder\\dashboard.py"', legacy=True)
    assert not running.is_ap_coder_process("python -m streamlit run other_app.py", legacy=True)
    assert not running.is_ap_coder_process("python -m http.server 8501", legacy=True)
    assert running.is_ap_coder_process("C:\\AP\\.venv\\Scripts\\python.exe -m ap_coder serve --port 8501", legacy=False)
    assert not running.is_ap_coder_process("python -m ap_coder doctor", legacy=False)
    folder = running.folder_in_command("python -m streamlit run C:\\AP Coder 0.1\\ap_coder\\dashboard.py --x 1")
    assert folder == "C:\\AP Coder 0.1"


def test_the_listener_of_a_port_is_found(running):
    if not sys.platform.startswith("linux"):
        pytest.skip("through /proc")
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        deadline = time.monotonic() + 5
        owner = None
        while owner is None and time.monotonic() < deadline:
            owner = running.port_owner(port)
        import os

        assert owner == os.getpid()


def fake_windows_powershell(answer: str):
    """subprocess.run as Windows runs ``powershell -Command``: its output is in the console's code page (850) unless
    the script sets UTF-8, and Python reads it in the ANSI one (cp1252) unless told otherwise."""

    def run(cmd, capture_output=False, text=None, encoding=None, errors=None, timeout=None, **kwargs):
        script = cmd[-1]
        raw = answer.encode("utf-8" if "OutputEncoding" in script and "UTF8" in script else "cp850")
        out = raw.decode(encoding or "cp1252", errors="replace") if (text or encoding) else raw
        return subprocess.CompletedProcess(cmd, 0, out + "\r\n", "")

    return run


def test_a_command_line_with_accents_is_read_right_on_windows(running, monkeypatch):
    """A folder named "Données" came back as "Donn‚es": the old dashboard's folder wasn't found to be cleaned up."""
    monkeypatch.setattr(running, "WINDOWS", True)
    line = 'python -m streamlit run "C:\\Users\\José\\Données\\AP Coder 0.1\\ap_coder\\dashboard.py"'
    monkeypatch.setattr(running.subprocess, "run", fake_windows_powershell(line))
    assert running.command_line(1234) == line
    assert running.folder_in_command(running.command_line(1234)) == "C:\\Users\\José\\Données\\AP Coder 0.1"


@pytest.mark.parametrize("theirs", ["another account's", "an older version's"])
def test_a_set_up_that_starts_nothing_leaves_an_ap_coder_of_another_folder_serving(running, server, tmp_path, theirs):
    """B-1944: server-update sets the new version's folder up (its launcher, ``--no-start``) while the old one still
    serves (D-188), but the launcher made way for itself as a start does: the service's AP Coder, under its own
    account, refused the set-up ("AP Coder is open in ...'s account"); under the same account, an older one would
    have been stopped. A set-up that starts nothing looks only at what runs from its own folder."""
    state, port, data = server
    if theirs == "another account's":
        state["health"] = {"user": "the-service-account"}
    assert running.take_over(tmp_path / "new", "0.3.0", [], data, say=lambda m: None, here_only=True) == ("clear", None)
    assert state["shutdowns"] == [] and running.listening(port)
    # what runs from its own folder is dealt with as before (its files may be in use)
    assert running.take_over(tmp_path / "B", "0.2.0", [], data, say=lambda m: None, here_only=True)[0] == (
        "other" if theirs == "another account's" else "open"
    )
