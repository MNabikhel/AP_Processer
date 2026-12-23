"""AP Coder servers already running on this computer: which version, from which folder, and stopping an older one.

Never two versions on one database: before a start sets anything up, the launcher (scripts/launch.py) looks for an
AP Coder that is already running. The same folder and version is simply opened in the browser (a second double-click);
an older version, or one from another folder, is stopped first; a newer one is opened, never stopped (this older
version would downgrade nothing, it just steps aside).

How a running AP Coder is found:

* AP Coder 0.2 and later (``python -m ap_coder serve``) write ``<data folder>/.ap_coder_server.json`` (pid, port,
  folder, version, token, user, started) and answer ``GET /healthz`` with ``{"ok", "app": "ap-coder", "version",
  "folder", "pid", "port", "user", "data"}`` ("user": the computer account, to this computer only; another account's
  is never opened nor stopped; "data": the data folder it serves, to this computer only: one serving another data
  folder, such as the guide's made-up company, is never opened for this one); ``POST /shutdown`` with the header
  ``X-AP-Coder-Token`` (the token from that file) stops one.
* AP Coder 0.1 (the Streamlit dashboard) only serves its font, ``/app/static/InterVariable.woff2``: it is stopped
  through its process, found as the owner of its port whose command line runs ``streamlit run`` on AP Coder's
  dashboard.
* ``python -m ap_coder watch`` and ``read-pages`` leave ``<data folder>/.ap_coder_worker-<pid>.json`` (pid, command,
  folder, version, build, started) while they run: an older one (or this folder's of another build, or of no build
  said: from before B-3825) is stopped through its process (as Ctrl+C, then ended), before the update deletes the
  .venv it runs from.

A server-mode AP Coder (HTTPS, sign-in: the team's) is none of these: it is never stopped nor joined from here. The
launcher asks for it first (``launch.team_server_instead``, ``ap_coder/ops/safety.py:team_server``, D-211).

When none of that works (another user's process, no permission), the person is asked to close the old window, and
the start waits for it (up to a minute). Standard library only: it runs before any package is installed. Never
through a proxy: every request goes to 127.0.0.1.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ap_coder.core import paths  # noqa: E402
from ap_coder.core.paths import read_user_settings, same_folder, version_key, write_user_settings  # noqa: E402
from ap_coder.ops.offline import listening as offline_listening  # noqa: E402  (standard library only)

SERVER_FILE = ".ap_coder_server.json"  # in the data folder, written by `python -m ap_coder serve`
WORKER_NOTES = ".ap_coder_worker-*.json"  # in the data folder, one per running `watch` / `read-pages`
TOKEN_HEADER = "X-AP-Coder-Token"
APP = "ap-coder"
LEGACY_SIGNATURE = "/app/static/InterVariable.woff2"  # a file only AP Coder 0.1's Streamlit dashboard serves
WINDOWS = os.name == "nt"
STOP_WAIT = 20.0  # seconds a server is given to stop after it was asked to
PATIENCE = 60.0  # seconds the person is given to close an old window that could not be stopped
stopped: list[str] = []  # the folders of the older AP Coders this start stopped (to clean up after the update)


@dataclass
class Server:
    port: int
    version: str = ""
    folder: str = ""
    pid: int | None = None
    token: str = ""
    legacy: bool = False  # AP Coder 0.1's Streamlit dashboard: no /healthz, stopped through its process
    user: str = ""  # the computer account running it ("": not said, by an older AP Coder)
    build: str = ""  # the commit of the code it runs ("": not said, by AP Coder 0.2)
    data: str = ""  # the data folder it serves ("": not said, by an older AP Coder)

    def name(self) -> str:
        version = "0.1 (the Streamlit dashboard)" if self.legacy else (self.version or "of an unknown version")
        build = f" (build {self.build})" if self.build else ""
        where = f" from {self.folder}" if self.folder else ""
        return f"AP Coder {version}{build}{where}"


# --- Finding one ------------------------------------------------------------------------------------------------


def listening(port: int) -> bool:
    """Something accepts connections on ``port`` here (``ap_coder/ops/offline.py:listening``: 0.3 s at most)."""
    return offline_listening(port)


def _open(request: urllib.request.Request | str, timeout: float):
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)


def health(port: int, timeout: float = 3.0) -> dict | None:
    """What an AP Coder 0.2 server on ``port`` says about itself (``/healthz``), or None (nothing, or not ours)."""
    if not listening(port):
        return None
    try:
        with _open(f"http://127.0.0.1:{port}/healthz", timeout) as response:
            found = json.loads(response.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) and found.get("app") == APP else None


def legacy_dashboard(port: int, timeout: float = 3.0) -> bool:
    """AP Coder 0.1's Streamlit dashboard answers on ``port``."""
    if not listening(port):
        return False
    try:
        with _open(f"http://127.0.0.1:{port}{LEGACY_SIGNATURE}", timeout) as response:
            return response.status == 200
    except OSError:
        return False


def server_record(data: Path | None) -> dict:
    """``<data folder>/.ap_coder_server.json``, written by the running server ({} when there is none)."""
    if data is None:
        return {}
    try:
        found = json.loads((data / SERVER_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _port(value: object) -> int | None:
    try:
        port = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return port if 0 < port < 65536 else None


def find(ports: list[int], data: Path | None) -> list[Server]:
    """Every AP Coder running on one of ``ports`` (or on the port its server file names), newest kind first."""
    record = server_record(data)
    candidates = list(dict.fromkeys(p for p in [_port(record.get("port")), *ports] if p))
    if len(candidates) > 1:  # all at once: a closed port takes up to 0.3 s to tell on Windows
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(len(candidates), 16)) as pool:
            candidates = [p for p, up in zip(candidates, pool.map(listening, candidates), strict=True) if up]
    found = []
    for port in candidates:
        info = health(port)
        if info is not None:
            pid = _port(info.get("pid")) if str(info.get("pid", "")).isdigit() else None
            own = _port(record.get("port")) == port  # (the server file: another account's may be unreadable)
            token = str(record.get("token") or "") if own else ""
            user = str(info.get("user") or (record.get("user") if own else "") or "")
            found.append(Server(port, str(info.get("version") or ""), str(info.get("folder") or ""), pid, token,
                                user=user, build=str(info.get("build") or ""),
                                data=str(info.get("data") or "")))  # fmt: skip
        elif legacy_dashboard(port):
            pid = port_owner(port)
            folder = folder_in_command(command_line(pid)) if pid else ""
            found.append(Server(port, folder=folder, pid=pid, legacy=True))
    return found


def demo_start() -> bool:
    """Started by scripts/demo.bat (AP_DEMO=1): a demo, perhaps unzipped into a folder of its own, beside the pilot
    tester's own AP Coder. It never stops or cleans up another install, nor moves the desktop shortcut (B-1510)."""
    return os.environ.get("AP_DEMO", "").strip() == "1"


def this_user() -> str:
    """The computer account this start runs as ("" when it can't be told)."""
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - no login name available
        return ""


def judge(server: Server | Worker, root: Path, version: str, build: str = "", data: Path | None = None) -> str:
    """``same`` (this folder and version: open it), ``newer`` (open it, never stop it), ``older`` (stop it: an
    older version, the same one from another folder, or this folder's from before its code changed: another build,
    a newer ZIP of the same version unzipped over it), ``other`` (another computer account's, e.g. a second
    Windows user sharing this folder: never opened, it would act under their name, nor stopped under them) or
    ``elsewhere`` (one that would be opened, but it serves another data folder than ``data``, e.g. the guide's
    made-up company left running: left serving it, and this one starts beside it, B-2350)."""
    user, me = getattr(server, "user", ""), this_user()
    if user and me and user.casefold() != me.casefold():  # (Windows account names ignore case)
        return "other"
    if server.legacy:
        return "older"
    serves = getattr(server, "data", "")
    elsewhere = bool(serves and data is not None and not same_folder(serves, data))
    if version_key(server.version) > version_key(version):
        return "elsewhere" if elsewhere else "newer"
    if same_folder(server.folder, root) and server.version == version:
        theirs = getattr(server, "build", "")
        if build and theirs and theirs != build:
            return "older"
        return "elsewhere" if elsewhere else "same"
    return "older"


def owner(port: int) -> str:
    """The computer account running the AP Coder on ``port`` ("" when it doesn't say)."""
    return str((health(port) or {}).get("user") or "")


# --- watch and read-pages ---------------------------------------------------------------------------------------


@dataclass
class Worker:
    """``python -m ap_coder watch`` or ``read-pages``, found by the note it leaves in the data folder while it runs."""

    pid: int
    command: str = ""
    version: str = ""
    folder: str = ""
    note: Path | None = None
    legacy: bool = False  # (judged like a server)
    build: str = ""  # the commit of the code it runs, as a dashboard's ("": not said)
    unsaid: bool = False  # its note has no build at all: written by an AP Coder from before B-3825

    def name(self) -> str:
        build = f" (build {self.build})" if self.build else ""
        where = f" from {self.folder}" if self.folder else ""
        return (f"AP Coder {self.version or 'of an unknown version'}{build}{where} (python -m ap_coder {self.command}, "
                f"process {self.pid})")  # fmt: skip


def is_worker_process(cmd: str) -> bool:
    """The command line of ``python -m ap_coder watch`` / ``read-pages`` (or the ``ap-coder`` script's)."""
    text = cmd.replace("\\", "/").lower()
    return bool(re.search(r"(-m\s+ap_coder|ap-coder(\.exe)?[\"']?)\s+(watch|read-pages)\b", text))


def worker_running(pid: int) -> bool:
    return pid != os.getpid() and is_worker_process(command_line(pid))


def workers(data: Path | None) -> list[Worker]:
    """The ``watch`` and ``read-pages`` commands running on the data folder ``data``, from the notes they leave there
    (``<data>/.ap_coder_worker-<pid>.json``: pid, command, folder, version, build;
    ``ap_coder/ops/cli.py:running_note``). A note whose process is gone (ended by force, or the computer restarted)
    is removed."""
    if data is None:
        return []
    found = []
    for note in sorted(data.glob(WORKER_NOTES)):
        try:
            record = json.loads(note.read_text(encoding="utf-8"))
            pid = int(record["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            record, pid = {}, None
        if pid is None or not worker_running(pid):
            try:
                note.unlink()
            except OSError:
                pass
            continue
        found.append(Worker(pid, str(record.get("command") or ""), str(record.get("version") or ""),
                            str(record.get("folder") or ""), note, build=str(record.get("build") or ""),
                            unsaid="build" not in record))  # fmt: skip
    return found


def may_be_same_build(worker: Worker, root: Path, build: str) -> bool:
    """``worker``'s build and ``build`` (``root``'s, as this start tells it) may be one build told two ways, though the
    words differ. In a git checkout: git's short commit, longer as the repository grows; or the hash of the code,
    where git did not answer the watch (its scheduled task's account) or this start, which then can't tell."""
    if worker.build.startswith(build) or build.startswith(worker.build):
        return True
    return (root / ".git").exists() and paths._code_hash(root) in (worker.build, build)


def ended(pid: int, timeout: float, every: float = 0.2) -> bool:
    """Process ``pid`` (a watch or read-pages) is gone within ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    while worker_running(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(every)
    return True


def stop_worker(worker: Worker, wait: float = STOP_WAIT) -> bool:
    """Stop ``worker``: as Ctrl+C first (the invoice being read goes back in line), then ended. True when it is gone."""
    gone = False
    if not WINDOWS:
        try:
            os.kill(worker.pid, signal.SIGINT)
        except OSError:
            pass
        gone = ended(worker.pid, min(wait, 5.0))
    if not gone:
        terminate(worker.pid)
        gone = ended(worker.pid, wait)
    if gone and worker.note is not None:  # (one ended by force could not remove its note itself)
        try:
            worker.note.unlink()
        except OSError:
            pass
    return gone


# --- Stopping one -----------------------------------------------------------------------------------------------


def ask_to_stop(server: Server, timeout: float = 5.0) -> bool:
    """``POST /shutdown`` with the server's token (from its server file). True when it said yes."""
    if not server.token:
        return False
    headers = {TOKEN_HEADER: server.token, "Content-Type": "application/json"}
    request = urllib.request.Request(f"http://127.0.0.1:{server.port}/shutdown", b"{}", headers, method="POST")
    try:
        with _open(request, timeout) as response:
            return 200 <= response.status < 300
    except OSError:
        return False


def gone(port: int, timeout: float, every: float = 0.5) -> bool:
    """``port`` stops answering within ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    while listening(port):
        if time.monotonic() >= deadline:
            return False
        time.sleep(every)
    return True


def _run(cmd: list[str], timeout: float = 20) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout if out.returncode == 0 else ""


def powershell(script: str, timeout: float = 20) -> str:
    """What a Windows PowerShell ``script`` prints ("" when it fails), read as UTF-8: by default it writes in the
    console's code page and Python reads the ANSI one, so a folder named "Données" came back as "Donn‚es"."""
    utf8 = "try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch {}; "
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", utf8 + script], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=timeout)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip().lstrip("﻿") if out.returncode == 0 else ""


def _linux_port_owner(port: int) -> int | None:
    """The process listening on ``port``, from /proc (Linux): the socket's inode, then the process holding it."""
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(table).read_text(encoding="ascii").splitlines()[1:]
        except OSError:
            continue
        for row in lines:
            fields = row.split()
            if len(fields) > 9 and fields[3] == "0A" and int(fields[1].rsplit(":", 1)[1], 16) == port:
                inodes.add(fields[9])
    if not inodes:
        return None
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            for fd in (proc / "fd").iterdir():
                link = os.readlink(fd)
                if link.startswith("socket:[") and link[8:-1] in inodes:
                    return int(proc.name)
        except OSError:
            continue
    return None


def port_owner(port: int) -> int | None:
    """The process id listening on ``port`` on this computer, or None when it can't be told."""
    if WINDOWS:
        script = (f"(Get-NetTCPConnection -State Listen -LocalPort {port} -ErrorAction SilentlyContinue | "
                  "Select-Object -First 1).OwningProcess")  # fmt: skip
        found = powershell(script)
        return int(found) if found.isdigit() else None
    if sys.platform.startswith("linux"):
        return _linux_port_owner(port)
    found = _run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"]).split()
    return int(found[0]) if found and found[0].isdigit() else None


def command_line(pid: int) -> str:
    """The command line of process ``pid`` ("" when it can't be read)."""
    if WINDOWS:
        script = f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}").CommandLine'
        return powershell(script)
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return _run(["ps", "-o", "command=", "-p", str(pid)]).strip()


def is_ap_coder_process(cmd: str, legacy: bool) -> bool:
    """The command line of an AP Coder server: ``streamlit run ...ap_coder...dashboard.py`` (0.1), or
    ``-m ap_coder serve`` / ``-m ap_coder dashboard`` (0.2). Nothing else is ever stopped."""
    text = cmd.replace("\\", "/").lower()
    if legacy:
        return bool(re.search(r"streamlit(\.exe|\.py)?[\"']?\s+run\b", text)) and "ap_coder" in text
    return bool(re.search(r"-m\s+ap_coder\s+(serve|dashboard)\b", text))


def folder_in_command(cmd: str) -> str:
    """The AP Coder folder an AP Coder 0.1 dashboard runs from: ``...streamlit run <folder>/ap_coder/dashboard.py``."""
    found = re.search(r"\brun\s+[\"']?(.+?)[\\/]ap_coder[\\/]dashboard\.py", cmd)
    return found.group(1) if found else ""


def terminate(pid: int) -> None:
    """Ask process ``pid`` to end (SIGTERM; on Windows, the process and the ones it started)."""
    if WINDOWS:
        _run(["taskkill", "/PID", str(pid), "/T", "/F"])
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


def stop(server: Server, wait: float = STOP_WAIT) -> bool:
    """Stop ``server``: asked through ``/shutdown`` when its token is known, else its process (found by its port and
    checked to be AP Coder's) is ended. True when its port is free."""
    if ask_to_stop(server) and gone(server.port, wait):
        return True
    pid = port_owner(server.port) or server.pid
    if pid and pid != os.getpid() and is_ap_coder_process(command_line(pid), server.legacy):
        terminate(pid)
        return gone(server.port, wait)
    return not listening(server.port)


TAKEN_OVER = "taken_over"  # in the settings file: which dashboard a newer AP Coder stopped, and when
TAKEOVER_FRESH = 600.0  # seconds that note is believed by the window whose dashboard it stopped


def note_takeover(port: int, root: Path) -> None:
    """Say, in the settings file, that the dashboard on ``port`` is being stopped by the AP Coder in ``root``: the
    window that ran it then says a newer one took over, instead of just ending (or saying it stopped on its own)."""
    try:
        write_user_settings(**{TAKEN_OVER: {"port": port, "by": str(root), "at": time.time()}})
    except OSError:
        pass  # only for that window's last line


def clear_takeover() -> None:
    """A start's own dashboard is about to start: an earlier note is no longer about any window."""
    if TAKEN_OVER in read_user_settings():
        try:
            write_user_settings(**{TAKEN_OVER: None})
        except OSError:
            pass


def taken_over(port: int) -> bool:
    """The dashboard on ``port`` (this window's) was stopped by another AP Coder folder or version a moment ago."""
    note = read_user_settings().get(TAKEN_OVER)
    if not isinstance(note, dict) or note.get("port") != port:
        return False
    try:
        fresh = 0 <= time.time() - float(note.get("at") or 0) <= TAKEOVER_FRESH
    except (TypeError, ValueError):
        return False
    return fresh


def take_over(root: Path, version: str, ports: list[int], data: Path | None,
              say: Callable[[str], None] = print, patience: float = PATIENCE,
              build: str = "", here_only: bool = False) -> tuple[str, int | None]:  # fmt: skip
    """Make way for AP Coder ``version`` from ``root``. Returns what to do:

    * ``("open", port)``: this same folder and version is running: open it (nothing to set up);
    * ``("newer", port)``: a newer version is running: open it (this older one never takes over from it);
    * ``("clear", None)``: nothing (left) running: set up and start;
    * ``("other", port)``: another computer account's AP Coder runs on this data: stop, and say whose
      (:func:`owner`);
    * ``("blocked", port)``: an older one is still running after ``patience`` seconds: stop (port None: an older
      watch or read-pages).

    ``here_only``: a set-up that starts nothing (``--no-start``) looks only at what runs from ``root`` (its files may
    be in use); an AP Coder of another folder or account is left serving: server-update sets up the new version's
    folder while the old one still serves (D-188, B-1944)."""
    for server in find(ports, data):
        if here_only and not same_folder(server.folder, root):
            continue
        verdict = judge(server, root, version, build, data)
        if verdict == "older" and demo_start() and server.data and not (
                same_folder(server.folder, root) or same_folder(server.data, data)):  # fmt: skip
            verdict = "elsewhere"  # a demo on its own data: the person's own AP Coder keeps running (B-4322)
        if verdict == "other":
            return "other", server.port
        if verdict == "elsewhere":
            say(f"{server.name()} is open on another data folder, {server.data} (port {server.port}): it is left as "
                "it is, and this AP Coder starts on the next free port.")  # fmt: skip
            continue
        if verdict in ("same", "newer"):
            return ("open" if verdict == "same" else "newer"), server.port
        say(f"{server.name()} is still running (port {server.port}): stopping it, so this version takes over.")
        note_takeover(server.port, root)
        if stop(server):
            say("  Stopped it.")
            stopped.append(server.folder)
            continue
        say("  Close the old AP Coder window, then start again. (Waiting up to a minute for it to close...)")
        if not gone(server.port, patience, every=1.0):
            return "blocked", server.port
        say("  It closed.")
    for worker in workers(data):  # an older watch / read-pages on the same data: stopped too (a newer one is left)
        if here_only and not same_folder(worker.folder, root):
            continue
        verdict = judge(worker, root, version, build)  # (this folder's of another build too, as a server's)
        if (
            verdict == "older"
            and worker.build
            and judge(worker, root, version) == "same"
            and may_be_same_build(worker, root, build)
        ):
            verdict = "same"  # (by its version and folder: a watch of the code there now is never stopped)
        if verdict == "same" and build and worker.unsaid:  # code from before B-3825: this folder's has changed since
            verdict = "older"
        if verdict != "older":
            continue
        say(f"{worker.name()} is still running: stopping it, so this version takes over.")
        if stop_worker(worker):
            say("  Stopped it.")
            stopped.append(worker.folder)
            continue
        say("  Close the window it runs in (or end its task in Task Scheduler), then start again. (Waiting up to a "
            "minute for it to close...)")  # fmt: skip
        if not ended(worker.pid, patience, every=1.0):
            return "blocked", None
        say("  It closed.")
    return "clear", None
