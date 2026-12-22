"""AP Coder's one-button setup and start: what APProcessor.bat (Windows) and APProcessor.command (Mac) run.

The double-click finds a Python 3.11 or newer (3.12 first, then the other versions the offline bundle has
packages for) and runs this file with it. It then:

1. sets up and starts nothing when this folder holds an older AP Coder than the current install (an old folder or
   ZIP started by mistake: it says to use the newer one's shortcut; the data is never opened by older code), and
   asks before taking over from an older current install in another folder ("Update it to ...? [Y/n]", D-231);
   then, from GitHub's ZIP or a checkout, asks GitHub for a newer tested release and, said with what is new, takes it
   only on a yes or with ``--yes`` ("Update now? [Y/n]": unzipped beside this folder, whose own launcher then
   takes over; ``offer_update``, ``scripts/releases.py``, D-247);
2. reuses ``.venv`` (it creates it only the first time, and again only when it is broken, or made with a Python
   the offline bundle has no packages for while one it has is installed); from PyPI, only once the package site
   answers (through this computer's proxy), so a blocked network leaves no half-made .venv;
3. looks for an AP Coder already running: the same folder and version is only opened in the browser; an older
   version, or one from another folder, is stopped first (``scripts/running.py``): never two on one database. Before
   anything else, a data folder that serves a team with sign-in (server mode) is never started here in laptop mode:
   its address is opened instead, or, its server stopped, the start says so (``team_server_instead``, D-211), but
   for a laptop shared with ``share``: set up, then shared (step 9);
4. says "Updated AP Coder from X to Y" when this folder's version changed, and removes the files an older
   version unzipped here left behind (the bundle's manifest lists its own);
5. installs only the packages that are missing or too old (``scripts/check_deps.py``), from the offline
   bundle's ``wheelhouse/`` folder (``pip --no-index``: never from the internet), after checking that the
   wheelhouse was built for this kind of computer and Python (one plain message when it was not);
6. settles the data folder outside the code (data an older version kept in its code folder moves there),
   comments out settings that are no longer used, refuses a database made by a newer AP Coder, and copies
   the OCR models from the bundle's ``models/`` folder, only when they are not there yet;
7. records this folder as the current install and points the desktop shortcut at it (Windows: "AP Coder";
   Mac: an "AP Coder.command" launcher), rewritten whenever the current install changes;
8. prints a short readiness summary with the self-check (``scripts/pilot_check.py``) the first time and after
   every update; once it passed, the older installs' ``.venv``, models and folders are cleaned up;
9. sets a data folder an earlier AP Coder made up the department's way, once (the short menu, JD Edwards keying;
   the demo invoices removed from a folder that holds no others; asked first when it holds invoices of its own,
   D-232), then starts the server (``python -m ap_coder serve``) and opens it in the browser once it is up. On a
   laptop shared with ``share`` (its server stopped, no service installed) it runs ``python -m ap_coder share``
   instead, in the same window: share's own checks, then the server with sign-in, opened the same way (D-246).

Offline: this is an enterprise build. AP Coder itself (the dashboard and everything it runs) never connects to
the internet. Its setup gets the packages and OCR models from one of two places:

* the offline bundle (``wheelhouse/`` and ``models/`` next to this folder, ``bundle_manifest.json``): only from
  there, never the internet. A package that is not in the wheelhouse is said plainly to be missing; AP Coder still
  starts when its core packages are there.
* the code alone (GitHub's ZIP or a git checkout: no manifest, no wheelhouse): like CloseDesk, the setup downloads
  them once (packages from PyPI, the OCR models and the table finder from www.modelscope.cn or, when it fails, their
  mirrors, huggingface.co and github.com; APProcessor.bat offers Python 3.12 with winget), for its own steps only
  (:func:`plain_download`). It also asks GitHub's releases once a start for a newer tested AP Coder (one GET, 5 s at
  most; the ZIP only when the person says yes; ``--no-update`` or ``AP_UPDATE_CHECK=0`` switch it off).
  ``AP_ALLOW_INTERNET=0`` forbids both.

``AP_ALLOW_INTERNET=1`` (developers, the bundle builder) also allows PyPI next to a wheelhouse built for another
computer, and ``install.py``'s git update.

It never installs Python itself (APProcessor.bat offers winget's from GitHub's ZIP or with the opt-in) and never
installs LM Studio: it only says whether a model is loaded. Safe to run again at any time, and from two windows at
once: an exclusive lock file (``.ap_coder_launch.lock``) is held while one sets up and runs AP Coder, and a
second double-click waits for its dashboard and opens it in the browser.

Everything a start says (pip's lines and the dashboard's output too) is also written to ``~/.ap_coder/logs/
launch.log`` (kept once as ``launch.previous.log`` past 1 MB), for IT after the window is closed. A step that fails
says what to do; an error no step expected is said in one line, its traceback in that log.

``--installer`` runs the installer's extra steps instead (``scripts/install.py``: data folder and Azure
questions, self-test): ``APProcessor.bat --installer`` / ``./APProcessor.command --installer``. Other options:
``--check`` (run the self-check again), ``--no-start``, ``--yes``, ``--no-update``, ``--update`` (D-247). Anything else
(e.g. ``--port 8502``) goes to the dashboard.

Standard library only until the packages are installed: the first run starts with no packages at all.
"""

from __future__ import annotations

import argparse
import errno
import importlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
for _folder in (ROOT, SCRIPTS):  # ap_coder/ops/offline.py is standard-library only, usable before installing
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

import check_deps  # noqa: E402  (standard library plus pip's packaging)
import fetch_models  # noqa: E402  (standard library only)
import releases  # noqa: E402  (standard library only)
import running  # noqa: E402  (standard library only)
import upgrade  # noqa: E402  (standard library only)
from running import demo_start  # noqa: E402

from ap_coder.core import envfile, paths  # noqa: E402  (standard library only)
from ap_coder.ops.offline import INTERNET_ENV, browser_wanted, internet_allowed, server_mode  # noqa: E402

WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
# The installer's steps and questions: the one launcher with --installer (typed in a command prompt or Terminal).
INSTALLER = "APProcessor.bat --installer" if WINDOWS else "./APProcessor.command --installer"
# Where AP Coder's own commands are typed: scripts\terminal.bat (a command prompt with .venv first on PATH), or
# Terminal in AP Coder's folder with .venv's Python.
IN_TERMINAL = "in scripts\\terminal.bat" if WINDOWS else "in Terminal, in AP Coder's folder, with .venv/bin/python"
VENV = ROOT / ".venv"
VENV_PY = VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")
STATE = VENV / "ap_coder_launcher.json"  # what this .venv has been through (gone with it when it is recreated)
LOCK = ROOT / ".ap_coder_launch.lock"  # held while one start sets up and runs AP Coder (not in .venv: remade)
LOCK_HELD_ENV = "AP_LAUNCH_LOCK_HELD"  # set for the second phase, whose parent holds the lock
WAIT_FOR_OTHER = 1800  # seconds a second double-click waits for the first one's dashboard (a first setup)
MINIMUM = (3, 11)  # the oldest Python AP Coder runs on; any newer one is used (no upper bound)
DEFAULT_PORT = 8501
SHORTCUT = "AP Coder.lnk"  # on the Windows desktop
MAC_LAUNCHER = "AP Coder.command"  # on a Mac's desktop: a two-line script that opens the current install
LAUNCHER_MARK = "# AP Coder: opens the current version"  # the first comment line of that script (ours to rewrite)
READY = "AP Coder is running at"  # what `python -m ap_coder serve` prints once it answers
SERVER_SAYS_AGAIN = ("Dashboard: ",)  # the server's first line: the launcher already said where, and how to stop it
SELF_CHECK_TIMEOUT = 600
QUIET_PIP_LINES = (  # pip's progress lines: in the log, not in the window
    "Requirement already satisfied",
    "Looking in links",
    "Looking in indexes",
    "Processing ",
    "Collecting ",
    "Obtaining ",
    "Downloading ",
    "Installing collected packages",
    "Attempting uninstall",
    "Found existing installation",
    "Uninstalling ",
    "Successfully uninstalled",
    "Successfully built",
    "WARNING: The script",
    "Consider adding this directory to PATH",
    "Using cached",
    "Checking if build backend",
    "Getting requirements",
    "Preparing ",
    "Installing build dependencies",
    "Building wheels",
    "Created wheel",
    "Stored in",
    " ",
)
OCR_PACKAGES = {"rapidocr", "onnxruntime", "pillow-heif"}  # scans and photos


class SetupError(Exception):
    """A step that stops the start: ``hint`` is the one line on what to do."""

    def __init__(self, message: str, hint: str) -> None:
        super().__init__(message)
        self.hint = hint


# --- Console ----------------------------------------------------------------------------------------------------


def fancy_marks() -> bool:
    """✓ only where it shows: a UTF-8 console that is not the classic Windows console (its fonts lack it)."""
    encoding = (getattr(sys.stdout, "encoding", None) or "").lower().replace("-", "")
    if encoding not in ("utf8", "utf8sig"):
        return False
    if WINDOWS:
        return bool(os.environ.get("WT_SESSION")) or os.environ.get("TERM_PROGRAM") == "vscode"
    return True


MARKS = {
    True: {"ok": "✓", "warn": "!", "info": "·", "fail": "✗"},
    False: {"ok": "[OK]", "warn": "[!!]", "info": "[--]", "fail": "[FAIL]"},
}


def mark(level: str) -> str:
    return MARKS[fancy_marks()][level]


_said = {"at": time.monotonic()}  # when the window last said something (the heartbeat speaks up after a silence)


def say(message: str = "") -> None:
    print(message, flush=True)
    log(message)
    _said["at"] = time.monotonic()


# --- The log: what each start said, for IT after the window is closed ---------------------------------------------

LOG_NAME = "launch.log"
LOG_LIMIT = 1_000_000  # bytes: a longer log is kept once as launch.previous.log when a start begins
_log: dict[str, Any] = {"path": None, "handle": None}
_STARTS_HERE = not os.environ.get(LOCK_HELD_ENV)  # the first process of a start (not .venv's phase, nor the installer)


def log_path() -> Path:
    """``~/.ap_coder/logs/launch.log``: beside the record of installs, so it is there before the data folder is settled
    and survives an update (the code folder is replaced, the .venv remade)."""
    return paths.user_settings_path().parent / "logs" / LOG_NAME


def _open_log(path: Path) -> Any:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if _STARTS_HERE and path.is_file() and path.stat().st_size > LOG_LIMIT:
            try:  # (never under a phase of this start that writes to it; Windows refuses while another start does)
                os.replace(path, path.with_name("launch.previous.log"))
            except OSError:
                pass
        gap = "\n" if path.is_file() and path.stat().st_size else ""  # a blank line between starts
        handle = open(path, "a", encoding="utf-8", errors="replace")  # open for the whole start
        options = " ".join(getattr(sys, "argv", [])[1:])
        python = f"{str(getattr(sys, 'version', '?')).split()[0]} ({getattr(sys, 'executable', '?')})"
        handle.write(f"{gap}=== {time.strftime('%Y-%m-%d %H:%M:%S')} launch.py {options} | Python {python} | pid "
                     f"{os.getpid()} | {ROOT} ===\n")  # fmt: skip
        return handle
    except OSError:
        return None


def log(text: str) -> bool:
    """Add ``text`` to the log; True when it was written. Never a reason to stop: a log that can't be written is
    skipped (the console still shows everything)."""
    path = log_path()
    if _log["path"] != path:
        close_log()
        _log.update(path=path, handle=_open_log(path))
    handle = _log["handle"]
    if handle is None:
        return False
    try:
        handle.write(text if text.endswith("\n") else text + "\n")
        handle.flush()
    except (OSError, ValueError):
        return False
    return True


def detail(message: str) -> None:
    """What a setup's window says for IT: in the live demo only the log keeps it (D-446)."""
    if not (demo_start() and log(message)):
        say(message)


def close_log() -> None:
    handle = _log["handle"]
    _log.update(path=None, handle=None)
    if handle is not None:
        try:
            handle.close()
        except OSError:
            pass


def line(level: str, message: str) -> None:
    say(f"  {mark(level)} {message}")


def child_env() -> dict[str, str]:
    """The environment of the Python processes whose output the launcher reads (pip, the self-check, the server): they
    write UTF-8. Without it a Windows Python writing to a pipe uses the ANSI code page and stops with
    UnicodeEncodeError on "Łukasz"; read back with ``encoding="utf-8"``."""
    return {**os.environ, "PYTHONIOENCODING": "utf-8"}


def setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace", line_buffering=True)


def own_invoices() -> bool:
    """Started by scripts/my_invoices: the demo's way of starting, on a person's own invoices (D-452)."""
    return os.environ.get("AP_MY_INVOICES", "").strip() == "1"


def launcher_name() -> str:
    """The file a person double-clicks to start again: the demo's own in a demo (the other opens their own data)."""
    if demo_start():
        name = "my_invoices" if own_invoices() else "demo"
        return f"scripts\\{name}.bat" if WINDOWS else f"scripts/{name}.command"
    return "APProcessor.bat" if WINDOWS else "APProcessor.command"


# --- State ------------------------------------------------------------------------------------------------------


def load_state() -> dict:
    """What this .venv has been through ({} when the file is missing or damaged: everything is checked again)."""
    try:
        found = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def save_state(state: dict) -> None:
    try:
        STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except OSError:
        pass  # only a record: the next start checks again


def fingerprint() -> str:
    return identity()["fingerprint"]


def identity() -> dict:
    """This folder's AP Coder: version, build (the offline bundle's build time) and fingerprint."""
    return paths.install_identity(ROOT)


# --- Phase 1: the virtual environment (any Python) ------------------------------------------------------------


def in_venv() -> bool:
    try:
        return Path(sys.prefix).resolve() == VENV.resolve()
    except OSError:
        return False


def supported(version: tuple[int, ...]) -> bool:
    """3.11 or newer: APProcessor.bat / .command accept any of them (3.12 first)."""
    return tuple(version[:2]) >= MINIMUM


def venv_works() -> bool:
    """``.venv``'s Python starts and has pip: anything less is a broken environment."""
    if not VENV_PY.exists():
        return False
    try:
        probe = subprocess.run([str(VENV_PY), "-c", "import encodings, pip"], capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


VENV_NEEDS = 30_000_000  # bytes: a new .venv with pip, before any package


def ensure_venv(python: str = sys.executable, rebuild: bool = False) -> str:
    """``reused``, ``created`` or ``recreated`` (only when the existing one is broken, or ``rebuild``: made with a
    Python the offline bundle has no packages for)."""
    if venv_works() and not rebuild:
        return "reused"
    status = "recreated" if VENV.exists() else "created"
    if status == "recreated":
        if not rebuild:
            say("The .venv folder is broken (its Python does not start): making a new one.")
        shutil.rmtree(VENV, ignore_errors=True)
        if VENV.exists():
            raise SetupError(
                "Could not remove the .venv folder to make it again.",
                "Close every AP Coder window, delete the .venv folder, then start AP Coder again.",
            )
    say("Making AP Coder's own Python environment (the .venv folder; under a minute)...")
    result = subprocess.run([python, "-m", "venv", str(VENV)])
    if result.returncode != 0 or not venv_works():
        if shutil.disk_usage(ROOT).free < VENV_NEEDS:
            raise disk_full_error("Making the .venv folder")
        hint = "Reinstall Python 3.12 from https://www.python.org/downloads/, then start AP Coder again."
        if sys.platform.startswith("linux") and not ensurepip_works(python):
            # Debian, Ubuntu: the distribution's Python makes a .venv only with its separate python3.X-venv package.
            version = f"{sys.version_info[0]}.{sys.version_info[1]}"
            hint = (f"This Linux's Python {version} can't make one without its venv package: ask IT to install it "
                    f"(Debian, Ubuntu: sudo apt install python{version}-venv), then start AP Coder again.")  # fmt: skip
        raise SetupError("Could not create the .venv folder (AP Coder's own Python environment).", hint)
    return status


def ensurepip_works(python: str) -> bool:
    """``python`` has what ``-m venv`` needs to put pip in a .venv (Debian and Ubuntu leave it out of their Python)."""
    try:
        probe = subprocess.run([python, "-m", "ensurepip", "--version"], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def venv_version() -> str:
    """The Python version .venv was made with ("3.14"), from its pyvenv.cfg ("" when unknown)."""
    try:
        text = (VENV / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    found = re.search(r"(?m)^\s*version(?:_info)?\s*=\s*(\d+)\.(\d+)", text)
    return f"{found.group(1)}.{found.group(2)}" if found else ""


def python_candidates(version: str) -> list[list[str]]:
    """Where a Python ``version`` ("3.12") may be on this computer, as commands to run (never Apple's stand-in)."""
    if WINDOWS:
        short = version.replace(".", "")
        local, program = os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", "")
        return [["py", f"-{version}"], [f"{local}\\Programs\\Python\\Python{short}\\python.exe"],
                [f"{program}\\Python{short}\\python.exe"]]  # fmt: skip
    found = [shutil.which(f"python{version}") or ""]
    found += [f"{d}/python{version}" for d in ("/opt/homebrew/bin", "/usr/local/bin")]
    found.append(f"/Library/Frameworks/Python.framework/Versions/{version}/bin/python{version}")
    return [[c] for c in dict.fromkeys(found) if c]


def python_found(command: list[str], version: str) -> str:
    """The executable of ``command`` when it starts and is Python ``version`` ("" otherwise)."""
    if len(command) == 1 and not (command[0].startswith("py") or Path(command[0]).is_file()):
        return ""
    env = {**child_env(), "PYTHON_MANAGER_AUTOMATIC_INSTALL": "false"}  # py never downloads a missing version
    try:
        ask = "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.executable)"
        out = subprocess.run([*command, "-c", ask], capture_output=True, encoding="utf-8", errors="replace",
                             timeout=30, env=env, stdin=subprocess.DEVNULL)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = out.stdout.split()
    if out.returncode != 0 or len(lines) < 2 or lines[0] != version:
        return ""
    executable = " ".join(lines[1:])
    try:
        inside = Path(executable).resolve().is_relative_to(VENV.resolve())
    except (OSError, ValueError):
        inside = False
    return "" if inside else executable


def find_python(versions: list[str]) -> tuple[str, str] | None:
    """A Python installed on this computer in one of ``versions`` (3.12 first): (its executable, its version)."""
    for version in sorted(versions, key=lambda v: v != "3.12"):  # 3.12 first, then in the order given
        for command in python_candidates(version):
            executable = python_found(command, version)
            if executable:
                return executable, version
    return None


def fitting_pythons() -> list[str]:
    """The Python versions the offline bundle's wheelhouse has every core package for, on this kind of computer
    (from its wheels; from the manifest when there are none to judge by). [] when unknown."""
    wheels = _core_wheels()
    if not wheels:
        return bundle_pythons()
    system, arch = _computer_kind(wheel_platform())
    per_package = []
    for tags in wheels.values():
        versions: set[str] = set()
        for interpreter, abi, plat in tags:
            kind = _computer_kind(plat)
            if plat != "any" and not (kind[0] == system and (kind[1] == arch or "universal2" in (kind[1], arch))):
                continue
            found = re.fullmatch(r"cp3(\d+)", interpreter)
            if found and abi == "abi3":  # one wheel for this and every later Python
                versions |= {f"3.{n}" for n in range(int(found.group(1)), 30)}
            elif found:
                versions.add(f"3.{found.group(1)}")
        per_package.append(versions)
    return sorted(set.intersection(*per_package), key=paths.version_key) if per_package else []


def venv_fits() -> bool:
    """The double-click's quick check, run with .venv's Python (``--venv-ok``): use .venv as it is? Yes, unless its
    Python has no packages in the offline bundle, AP Coder's packages are not all in place yet, and a Python the
    bundle has packages for is installed (then .venv is made again with that one); never when its Python is older than
    AP Coder runs on (a 3.10 .venv from AP Coder 0.1: .venv is made again with a newer Python)."""
    if not supported(sys.version_info):
        return False
    here = f"{sys.version_info[0]}.{sys.version_info[1]}"
    fitting = fitting_pythons()
    if not fitting or here in fitting:
        return True
    missing, _ = missing_packages(("ocr",))
    if not [r for r in missing if not is_ocr(r)]:
        return True
    return find_python(fitting) is None


def venv_fits_probe() -> bool:
    """:func:`venv_fits`, asked of .venv's own Python."""
    try:
        probe = subprocess.run([str(VENV_PY), str(Path(__file__).resolve()), "--venv-ok"], capture_output=True,
                               timeout=120)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


_ARCH = re.compile(r"(amd64|x86_64|arm64|aarch64|universal2|win32|i686)$")
_SAME_ARCH = {"amd64": "x86_64", "aarch64": "arm64"}


def _computer_kind(platform_tag: str) -> tuple[str, str]:
    """("windows" / "mac" / "linux", processor) of a wheel platform ("win_amd64", "macosx_14_0_arm64",
    "manylinux2014_x86_64") or a sysconfig one ("win-amd64", "linux-x86_64"). The macOS version is not compared."""
    tag = re.sub(r"[-.]", "_", platform_tag.strip().lower())
    system = "windows" if tag.startswith("win") else "mac" if tag.startswith("macosx") else "linux" * ("linux" in tag)
    found = _ARCH.search(tag)
    arch = found.group(1) if found else ""
    return system, _SAME_ARCH.get(arch, "x86" if arch == "win32" else arch)


def _for_this_computer(target: str) -> bool:
    """A manifest target ("win_amd64, Python 3.12", "this computer (linux-x86_64, Python 3.12)") has packages for
    this kind of computer (the same system and processor; a universal2 Mac build counts for either Mac)."""
    tag = target.split(", Python ")[0].removeprefix("this computer (").strip()
    (system, arch), (here_system, here_arch) = _computer_kind(tag), _computer_kind(wheel_platform())
    return bool(system) and system == here_system and (arch == here_arch or "universal2" in (arch, here_arch))


def bundle_pythons(here_only: bool = True) -> list[str]:
    """The Python versions the offline bundle's wheelhouse was built for ("3.11", "3.12", ...; [] when unknown), on
    this kind of computer (``here_only``; a Windows-only bundle has none for a Mac) or on any."""
    try:
        targets = json.loads((ROOT / "bundle_manifest.json").read_text(encoding="utf-8")).get("targets", [])
    except (OSError, ValueError, AttributeError):
        return []
    found = {t.rsplit("Python ", 1)[-1].strip(")").strip() for t in targets
             if isinstance(t, str) and "Python " in t and (not here_only or _for_this_computer(t))}  # fmt: skip
    return sorted(found, key=paths.version_key)


def wheel_platform() -> str:
    """This computer as ``build_offline_bundle.py --platform`` names it (``win_amd64``, ``macosx_14_0_arm64``)."""
    machine = platform.machine().lower()
    if WINDOWS:
        return {"arm64": "win_arm64", "x86": "win32", "i386": "win32", "i686": "win32"}.get(machine, "win_amd64")
    arm = machine in ("arm64", "aarch64")
    if sys.platform == "darwin":
        release = [int(n) for n in (platform.mac_ver()[0] or "11.0").split(".")[:2] if n.isdigit()] or [11]
        major, minor = release[0], (release[1] if len(release) > 1 else 0)
        return f"macosx_{f'{major}_0' if major >= 11 else f'10_{minor}'}_{'arm64' if arm else 'x86_64'}"
    return f"manylinux2014_{'aarch64' if arm else 'x86_64'}"


def listed(versions: list[str]) -> str:
    """``3.11``, ``3.11 and 3.12``, ``3.11, 3.12 and 3.13``."""
    return versions[0] if len(versions) == 1 else f"{', '.join(versions[:-1])} and {versions[-1]}"


def bundle_advice(version: str, venv_made: bool = False) -> str:
    """What to do when the offline bundle has no packages for Python ``version`` ("3.14") on this computer.
    ``venv_made``: .venv exists with that Python, and the double-click keeps using it until it is deleted."""
    built_for = bundle_pythons()
    build = f"python scripts/build_offline_bundle.py --python {version} --platform {wheel_platform()}"
    if not built_for and bundle_pythons(here_only=False):
        return (f"This offline bundle has no packages for this kind of computer ({wheel_platform()}): IT can build "
                f"one for it ({build}).")  # fmt: skip
    best = "3.12" if "3.12" in built_for or not built_for else built_for[-1]
    made = f"This offline bundle was built for Python {listed(built_for)}. " if built_for else ""
    venv = f" and delete the .venv folder in {ROOT}" if venv_made else ""
    return f"{made}IT can build a bundle for this Python ({build}), or install Python {best} on this computer{venv}."


def bootstrap(argv: list[str]) -> int:
    """Run with a Python found on this computer: make ``.venv``, then carry on inside it. When the offline bundle has
    no packages for this Python but has them for another one installed here, that one is used instead; a .venv made
    with a Python the bundle has no packages for (and not set up yet) is made again."""
    version = sys.version_info[:2]
    shown = f"{version[0]}.{version[1]}"
    fitting = fitting_pythons()
    if fitting and shown not in fitting and (not VENV_PY.exists() or not venv_fits_probe()):
        better = find_python(fitting)
        if better:
            say(f"Python {shown} has no packages in this offline bundle: using Python {better[1]} ({better[0]}).")
            try:  # (this process holds the lock: LOCK_HELD_ENV says so to the one it starts)
                return subprocess.call([better[0], str(Path(__file__).resolve()), *argv])
            except KeyboardInterrupt:
                return 0
    made_with = venv_version()
    too_old = bool(VENV_PY.exists() and made_with and not supported(paths.version_key(made_with))
                   and supported(version))  # fmt: skip
    rebuild = too_old or bool(VENV_PY.exists() and fitting and made_with and made_with not in fitting and shown in
                              fitting and not venv_fits_probe())  # fmt: skip
    if too_old:
        say(f".venv was made with Python {made_with}, older than AP Coder needs (3.11 or newer): making it again with "
            f"Python {shown}.")  # fmt: skip
    elif rebuild:
        say(f".venv was made with Python {made_with}, which this offline bundle has no packages for: making it "
            f"again with Python {shown}.")  # fmt: skip
    if not supported(version) and not VENV_PY.exists():
        say(f"Note: Python {shown} is older than AP Coder needs (3.11 or newer; 3.12 is best).")
    built_for = bundle_pythons()
    # (with wheels to judge by, the second phase says what they fit, once, before installing anything)
    if bundle_pythons(here_only=False) and shown not in built_for and not VENV_PY.exists() and not _core_wheels():
        has = (f"packages for Python {listed(built_for)}, not for Python {shown} (the Python found on this computer)"
               if built_for else "no packages for this kind of computer")  # fmt: skip
        say(f"Note: this offline bundle has {has}, so the setup may stop. {bundle_advice(shown)}")
    if not VENV_PY.exists():
        detail("First run: setting up AP Coder. This takes a few minutes; later starts take seconds.")
    detail(f"Python {sys.version.split()[0]} found on this computer: {sys.executable}")
    if (rebuild or not VENV_PY.exists()) and pip_source() == []:  # from PyPI: is it reached? (before .venv, B-2376)
        blocked = unreachable_index()
        if blocked is not None:
            return failed(blocked)
    if rebuild:  # an old window may still run from that .venv (Windows can't delete it then): stopped first (B-556)
        code = make_way_for_venv(argv)
        if code is not None:
            return code
    try:
        status = ensure_venv(rebuild=True) if rebuild else ensure_venv()
    except SetupError as exc:
        return failed(exc)
    try:  # (this process holds the lock for both phases: main() says so to the second one, LOCK_HELD_ENV)
        return subprocess.call([str(VENV_PY), str(Path(__file__).resolve()), *argv, f"--venv={status}"])
    except KeyboardInterrupt:
        return 0


def make_way_for_venv(argv: list[str]) -> int | None:
    """Before .venv is made again: an older AP Coder still running (perhaps from that .venv) is stopped, as the second
    phase would stop it. Returns an exit code when this start must stop, else None."""
    ident = identity()
    args, rest = parse(argv)  # (--no-start: an AP Coder of another folder is left serving, B-1944)
    verdict, port = running.take_over(ROOT, ident["version"], candidate_ports(rest, load_state()), paths.private_dir(),
                                      say, build=ident["code"], here_only=args.no_start)  # fmt: skip
    if verdict == "other":
        return failed(someone_elses(port))
    if verdict == "blocked":
        return failed(older_still_running(port))
    if verdict in ("open", "newer"):
        return open_running(port)
    return None


def start_again(hint: str) -> str:
    """``hint``, naming in a demo the demo's own file: the other one opens the person's own AP Coder (B-4321)."""
    if not demo_start():
        return hint
    for said in ("start AP Coder again", "open APProcessor.command again"):
        hint = hint.replace(said, f"double-click {launcher_name()} again")
    return hint


def failed(exc: SetupError) -> int:
    say()
    line("fail", str(exc))
    say(f"  What to do: {start_again(exc.hint)}")
    if log(""):
        say(f"  (Everything this start said is also in {log_path()}.)")
    return 1


def unexpected(exc: BaseException) -> int:
    """An error no step expected: one plain line, and the details (the traceback) in the log for IT, instead of a
    traceback under "The message above says what to do". Without a log the traceback is shown after all."""
    import traceback

    details = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    logged = log(details)
    say()
    line("fail", f"AP Coder stopped on an unexpected error ({type(exc).__name__}: {exc}).")
    if logged:
        say(f"  What to do: {start_again('start AP Coder again')}. If it happens again, send IT the log {log_path()} "
            "(it has the details).")  # fmt: skip
    else:
        sys.stderr.write(details)
        say(f"  What to do: {start_again('start AP Coder again')}. If it happens again, send IT the message above.")
    return 1


# --- Phase 2: packages, data, checks (inside .venv) -------------------------------------------------------------


def internet_forbidden() -> bool:
    """``AP_ALLOW_INTERNET=0`` (or false / no / off): the setup never downloads, even from the code alone."""
    return (os.environ.get(INTERNET_ENV) or "").strip().lower() in ("0", "false", "no", "off")


# Said before the first setup from GitHub's ZIP downloads anything (D-94): what, from where, and how to avoid it.
DOWNLOAD_NOTICE = (
    "First-time setup: this folder is AP Coder's code from GitHub's ZIP, without the offline bundle, so it downloads "
    "{what} from {where}, once, to set itself up. Nothing about your invoices is sent, and AP Coder itself (the "
    "dashboard) never goes online. To download nothing, use the offline bundle instead (unzip it and double-click "
    "its APProcessor), or set AP_ALLOW_INTERNET=0 (the setup then stops at what is missing)."
)
# The same in the live demo's window, on one line of its own words (D-446).
DEMO_DOWNLOAD_NOTICE = (
    "Downloading {what} from {where}, once. Nothing about your invoices is sent, and the demo itself never goes "
    "online. (AP_ALLOW_INTERNET=0 forbids this download.)"
)
PACKAGE_SITE = "pypi.org (files.pythonhosted.org)"
MODEL_SITE = "www.modelscope.cn (RapidAI's OCR models), or their mirrors huggingface.co and github.com if that fails"


def say_downloads(what: str, where: str) -> None:
    """The notice before a download of the first setup (``DOWNLOAD_NOTICE``); a developer's opt-in gets one line."""
    if internet_allowed():
        say(f"Downloading {what} from {where}: {INTERNET_ENV}=1 allows it.")
    else:
        say((DEMO_DOWNLOAD_NOTICE if demo_start() else DOWNLOAD_NOTICE).format(what=what, where=where))


def plain_download() -> bool:
    """This folder is the code alone: GitHub's ZIP or a git checkout, with no offline bundle's manifest, wheelhouse or
    models folder. Its setup downloads the packages and OCR models once, as CloseDesk does (unless
    ``AP_ALLOW_INTERNET=0``); the dashboard it then starts stays offline. A bundle missing its wheelhouse is not one."""
    if internet_forbidden() or (ROOT / "bundle_manifest.json").exists() or fetch_models.BUNDLE_MODELS.is_dir():
        return False
    return not wheelhouse_dir().is_dir()


def setup_online() -> bool:
    """The setup may download: with the opt-in (AP_ALLOW_INTERNET=1), or from the code alone (plain_download)."""
    return internet_allowed() or plain_download()


class setup_downloads:  # noqa: N801 - used as ``with setup_downloads():``
    """The opt-in for one setup step that asks :func:`internet_allowed` itself (fetch_models), set only while it runs:
    never in the environment of the dashboard started afterwards."""

    def __enter__(self) -> None:
        self.before = os.environ.get(INTERNET_ENV)
        os.environ[INTERNET_ENV] = "1"

    def __exit__(self, *exc: object) -> None:
        if self.before is None:
            os.environ.pop(INTERNET_ENV, None)
        else:
            os.environ[INTERNET_ENV] = self.before


def pip_source() -> list[str] | None:
    """Where pip may install from: the offline bundle's wheelhouse/ folder, with ``--no-index`` (never the
    internet). Without one: PyPI ([]) when the setup may download (:func:`setup_online`: the code alone, or the
    opt-in), else None (nowhere). A wheelhouse built for another kind of computer or Python is passed over for PyPI
    only with the opt-in."""
    wheelhouse = wheelhouse_dir()
    if wheelhouse.is_dir() and not (internet_allowed() and wheelhouse_misfit()):
        return ["--no-index", "--find-links", str(wheelhouse)]
    return [] if setup_online() else None


# Asked before pip downloads from PyPI (D-231): a small page of its index, briefly. A company network that blocks it
# is said in plain words before anything is made, instead of pip retrying for minutes after .venv was made.
PACKAGE_INDEX = "https://pypi.org/simple/pip/"
INDEX_TIMEOUT = 10.0  # seconds
# What a first setup from GitHub's ZIP downloads (11 Nov 2026, Windows, Python 3.14: the packages 181 MB, the OCR
# models and the table finder 47 MB), and about how long it takes on a phone's hotspot, installing included.
FIRST_SETUP = "about 230 MB, about 10 minutes"
MODEL_HOSTS = "www.modelscope.cn (or its mirrors, huggingface.co and github.com: the OCR models)"


def system_proxy() -> str:
    """The proxy this computer's own settings name for HTTPS (Windows: Internet Options, which urllib reads from the
    registry; a Mac: its network settings), "" when there is none or HTTPS_PROXY is set (pip reads that one itself).
    urllib uses it on its own (the check of the package site, the OCR models' downloads); pip is given it (D-231)."""
    if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"):
        return ""
    return urllib.request.getproxies().get("https", "")


def shown_proxy(proxy: str) -> str:
    """The proxy as the window says it: its address only, never a user name or password written in it."""
    parts = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    return f"{parts.hostname}:{parts.port}" if parts.port else str(parts.hostname or "the proxy")


def index_problem() -> str:
    """ "" when the package site (pypi.org) answers within INDEX_TIMEOUT seconds, through this computer's proxy when
    it has one; else why not, in a few plain words (the error itself goes to the log)."""
    try:
        request = urllib.request.Request(PACKAGE_INDEX, method="HEAD")
        with urllib.request.urlopen(request, timeout=INDEX_TIMEOUT) as answer:  # noqa: S310 - https, a fixed address
            if urllib.parse.urlsplit(answer.geturl()).hostname == "pypi.org":
                return ""
            log(f"(The package site: {PACKAGE_INDEX} ended at {answer.geturl()})")
            return "another page answered instead: a network that asks to sign in first?"
    except Exception as exc:  # noqa: BLE001 - said plainly, the details in the log
        log(f"(The package site, {PACKAGE_INDEX}: {type(exc).__name__}: {exc})")
        if isinstance(exc, urllib.error.HTTPError) and exc.code == 407:
            return "the company proxy asks for a sign-in"
        if "tunnel connection failed" in str(exc).lower():
            return "the company proxy refused it"
        return fetch_models.plain_reason(exc)


def unreachable_index() -> SetupError | None:
    """Before pip downloads from PyPI: None when the package site answers; else what to do, said before anything is
    installed (in the first phase, before .venv is made: none is left half set up)."""
    why = index_problem()
    if not why:
        return None
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or system_proxy()
    through = f", through this computer's proxy {shown_proxy(proxy)}" if proxy else ""
    return SetupError(f"The setup can't reach the package site, pypi.org, from this network{through} ({why}). "
                      "Nothing was installed.", network_advice())  # fmt: skip


def network_advice() -> str:
    """What to do on a network that blocks the downloads of a first setup from GitHub's ZIP (no bundle named: there
    is none here)."""
    return (f"Connect this laptop once to another network (a phone's hotspot, or at home) for this one setup: it "
            f"downloads {FIRST_SETUP}. Or ask IT to allow pypi.org and files.pythonhosted.org (the packages) and "
            f"{MODEL_HOSTS}. Then double-click {launcher_name()} again.")  # fmt: skip


# The packages with compiled code AP Coder can't run without: their wheels say which computers and Pythons the
# wheelhouse was built for (the pure-Python ones fit anywhere).
CORE_BINARY = ("numpy", "pandas", "pyarrow", "pymupdf", "pillow", "pydantic-core")
SYSTEM_NAMES = {"windows": "Windows", "mac": "Macs", "linux": "Linux"}
THIS_KIND = {"windows": "a Windows computer", "mac": "a Mac", "linux": "a Linux computer"}


def _holding_wheels(folder: Path) -> Path | None:
    """``folder`` when it holds wheels; else the one folder in it that does (a wheelhouse copied over another as a
    whole lands in wheelhouse/wheelhouse); else None."""
    try:
        if not folder.is_dir():
            return None
        if any(folder.glob("*.whl")):
            return folder
        inner = [d for d in folder.iterdir() if d.is_dir() and any(d.glob("*.whl"))]
    except OSError:
        return None
    return inner[0] if len(inner) == 1 else None


NEAR_MISS = re.compile(r"[._\s-]*wheel[\s_-]?house\b.*", re.IGNORECASE)  # .wheelhouse, wheelhouse (1), Wheelhouse-old


def wheelhouse_candidates() -> list[Path]:
    """Folders of wheels under a near-miss name, when wheelhouse/ itself has none: ``.wheelhouse``, ``wheelhouse
    (1)``, ``Wheelhouse-old``..., and a bundle unzipped into this folder (``<bundle>/wheelhouse``)."""
    try:
        children = [d for d in ROOT.iterdir() if d.is_dir() and d.name not in (".venv", "wheelhouse", "__pycache__")]
    except OSError:
        return []
    found = [_holding_wheels(d) for d in children if NEAR_MISS.fullmatch(d.name)]
    found += [_holding_wheels(d / "wheelhouse") for d in children if not NEAR_MISS.fullmatch(d.name)]
    return list(dict.fromkeys(f for f in found if f is not None))


def wheelhouse_dir() -> Path:
    """The offline bundle's wheelhouse/ folder (or the one folder of wheels in it); when it holds none, the one folder
    of wheels under a near-miss name (:func:`wheelhouse_candidates`; several: none is guessed)."""
    own = _holding_wheels(ROOT / "wheelhouse")
    if own is not None:
        return own
    found = wheelhouse_candidates()
    return found[0] if len(found) == 1 else ROOT / "wheelhouse"


def _core_wheels(folder: Path | None = None) -> dict[str, list[tuple[str, str, str]]]:
    """The (interpreter, abi, platform) tags of the core compiled packages' wheels in the wheelhouse, by package."""
    folder = folder or wheelhouse_dir()
    found: dict[str, list[tuple[str, str, str]]] = {}
    try:
        files = [f.name for f in folder.iterdir() if f.name.endswith(".whl")]
    except OSError:
        return {}
    for name in files:
        parts = name[:-4].split("-")
        package = re.sub(r"[-_.]+", "-", parts[0]).lower()
        if len(parts) < 5 or package not in CORE_BINARY:
            continue
        found.setdefault(package, []).extend(
            (i, a, p) for i in parts[-3].split(".") for a in parts[-2].split(".") for p in parts[-1].split(".")
        )
    return found


def here_tags() -> set[str]:
    """The wheel tags this Python accepts ("cp312-cp312-win_amd64", ...), as pip judges them."""
    try:
        from packaging.tags import sys_tags
    except ImportError:  # pip carries its own copy
        from pip._vendor.packaging.tags import sys_tags
    return {str(tag) for tag in sys_tags()}


def arches(tags) -> set[str]:
    """The processors (``x86_64``, ``arm64``, ``x86``) the wheel tags ``(interpreter, abi, platform)`` are for."""
    return {_computer_kind(p)[1] for _i, _a, p in tags}


def this_computer() -> str:
    return "windows" if WINDOWS else "mac" if sys.platform == "darwin" else "linux"


def _cpython(interpreter: str, abi: str) -> str:
    """ "3.12" for a wheel made for CPython 3.12 only ("" for one made for several, abi3)."""
    found = re.fullmatch(r"cp3(\d+)", interpreter)
    return f"3.{found.group(1)}" if found and abi != "abi3" else ""


def wheelhouse_misfit() -> str:
    """ "" when the wheelhouse fits this computer and Python (or can't be judged), else one plain sentence on what
    it was built for, what this computer is, and what to do."""
    wheels = _core_wheels()
    here = here_tags()
    if not wheels or all(any(f"{i}-{a}-{p}" in here for i, a, p in tags) for tags in wheels.values()):
        return ""
    tags = [tag for found in wheels.values() for tag in found]
    systems = [s for s in SYSTEM_NAMES if s in {_computer_kind(p)[0] for _i, _a, p in tags}]
    pythons = sorted({v for i, a, _p in tags if (v := _cpython(i, a))}, key=paths.version_key)
    built = " and ".join(SYSTEM_NAMES[s] for s in systems) or "another kind of computer"
    built += f", Python {'/'.join(pythons)}" if pythons else ""
    system, version = this_computer(), f"{sys.version_info[0]}.{sys.version_info[1]}"
    start = f"This package folder (wheelhouse) was built for {built}"
    if system not in systems:
        other = f"Use a bundle built for this computer (build it with --platform {wheel_platform()})"
        advice = {"mac": "Use the bundle built for Macs (build it with --mac)",
                  "windows": "Use the bundle built for Windows (the default build)"}.get(system, other)  # fmt: skip
        return f"{start}; this computer is {THIS_KIND[system]} with Python {version}. {advice}"
    if system == "windows" and any(t.endswith("-win32") for t in here) and "x86" not in arches(tags):  # B-1538
        best = "3.12" if "3.12" in pythons or not pythons else pythons[-1]
        return (f"{start}; this Python ({sys.executable}) is the 32-bit kind, which can't use them (and no bundle "
                f"can be built for it: the OCR has no 32-bit packages): install Python {best} (64-bit) from "
                "python.org, then start AP Coder again")  # fmt: skip
    if pythons and version not in pythons:
        best = "3.12" if "3.12" in pythons else pythons[-1]
        return (f"{start}; this computer has Python {version}: install Python {best} (then start AP Coder again), "
                f"or use a bundle built for Python {version} (build it with --python {version})")  # fmt: skip
    if system == "mac" and under_rosetta():
        return (f"{start}; this Python ({sys.executable}) is an Intel build running through Rosetta on an Apple "
                "silicon Mac, so it can't use the Apple silicon packages")  # fmt: skip
    return (f"{start}; this computer ({wheel_platform()}, Python {version}) can't use it. Use a bundle built for it "
            f"(build it with --platform {wheel_platform()} --python {version})")  # fmt: skip


ROSETTA_HINT = (
    "Install Python 3.12 from https://www.python.org/downloads/ (its macOS installer runs natively on Apple silicon), "
    "delete the .venv folder in {root}, then open APProcessor.command again. If Terminal is set to Open using "
    "Rosetta (Finder > Applications > Utilities > Terminal > Get Info), untick it."
)


def under_rosetta() -> bool:
    """An Intel (x86_64) Python on an Apple silicon Mac, through Rosetta: an Intel Homebrew in /usr/local, or Terminal
    set to open using Rosetta. Asked of the system (sysctl), never through a dialog."""
    if sys.platform != "darwin" or platform.machine() != "x86_64":
        return False
    try:
        out = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.stdout.strip() == "1"


def pip_env(source: list[str]) -> dict[str, str]:
    """pip's environment. From the wheelhouse (``--no-index``) pip reads no settings of this computer: a PIP_FIND_LINKS
    or a pip.conf ``find-links`` (an office's package server, say) would still be fetched next to the wheelhouse, so
    every PIP_* variable is left out and no configuration file is read (``PIP_CONFIG_FILE=os.devnull``)."""
    env = child_env()  # UTF-8 output, read back as UTF-8
    if "--no-index" in source:
        env = {k: v for k, v in env.items() if not k.upper().startswith("PIP_")}
        env["PIP_CONFIG_FILE"] = os.devnull
        env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


# How many of AP Coder's own requirements the pip run under way installs (_ensure_packages): pip installs what those
# need too, so the count it ends with is larger, and says so.
_wanted = {"count": 0}
_proxy_said: list[str] = []  # this computer's proxy, once said in the window


def pip_install(args: list[str]) -> bool:
    """``pip install`` with its progress lines (not the long "already satisfied" list). Offline without a
    wheelhouse it runs nothing: there is nowhere to install from."""
    wanted = _wanted["count"]
    source = pip_source()
    if source is None:
        say("    Nothing installed: this offline build installs packages only from the bundle's wheelhouse folder.")
        return False
    proxy = "" if source else system_proxy()  # (from PyPI: through this computer's proxy, said once, D-231)
    if proxy and not _proxy_said:
        _proxy_said.append(proxy)
        say(f"Using this computer's proxy, {shown_proxy(proxy)}, for the downloads.")
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--progress-bar", "off",
           *source, *(["--proxy", proxy] if proxy else []), *args]  # fmt: skip
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                            errors="replace", env=pip_env(source))  # fmt: skip
    assert proc.stdout is not None
    progress = PipProgress(site_packages())
    with heartbeat(progress):
        for out in proc.stdout:
            text = out.rstrip()
            progress.feed(text)
            if text.startswith("Successfully installed"):  # sixty names: said as a count, the names in the log
                log(text)
                count = len(text.split()) - 2
                also = f" (the {wanted} missing and the ones they need)" if 0 < wanted < count else ""
                say(f"    Installed {plural(count, 'package')}{also}.")
            elif text and not text.startswith(QUIET_PIP_LINES):
                say(f"    {text}")
            elif text:
                log(text)  # pip's progress, a line a package: for IT, in the log only
            if any(sign in text for sign in DISK_FULL):
                _disk_full.append(text)
            if any(sign in text for sign in PATH_TOO_LONG):
                _path_too_long.append(text)
            if any(sign in text for sign in FILE_IN_USE):
                _file_in_use.append(text)
        return proc.wait() == 0


HEARTBEAT = 12.0  # seconds pip may work without a line in the window before one says how far it is


def _package_key(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def site_packages() -> Path | None:
    """Where pip puts this Python's packages (each one's ``<name>-<version>.dist-info`` says it is installed)."""
    import sysconfig

    try:
        return Path(sysconfig.get_paths()["purelib"])
    except (KeyError, OSError):
        return None


class PipProgress:
    """How far ``pip install`` is, from its own lines (which stay in the log): the packages it found and fetched, then,
    while it unpacks them silently, the ones whose ``.dist-info`` folder appeared (pip installs them in the order its
    "Installing collected packages" line lists them). A first setup from GitHub's ZIP is 2 to 3 minutes of pip."""

    def __init__(self, site: Path | None) -> None:
        self.site = site
        self.seen: list[str] = []  # the packages pip found it needs ("Collecting x", "Processing ./x.whl")
        self.got: list[str] = []  # the ones it has the files of ("Downloading x.whl", "Using cached x.whl")
        self.installing: list[str] = []  # "Installing collected packages: a, b, c"
        self.before: set[str] = set()  # the .dist-info folders there when it started installing

    def _dist_infos(self) -> set[str]:
        try:
            return {p.name for p in self.site.iterdir() if p.name.endswith(".dist-info")} if self.site else set()
        except OSError:
            return set()

    @staticmethod
    def _add(names: list[str], name: str) -> None:
        if name and _package_key(name) not in {_package_key(n) for n in names}:
            names.append(name)

    def feed(self, text: str) -> None:
        line = text.strip()
        words = line.split()
        if line.startswith("Collecting ") and len(words) > 1:  # "Collecting python-dotenv>=1.0 (from ap-coder)"
            self._add(self.seen, re.split(r"[<>=!~;\[(,@]", words[1])[0])
        elif line.startswith("Processing ") and len(words) > 1:  # "Processing ./wheelhouse/pandas-3.0.6-cp312-....whl"
            name = words[1].replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].split("-")[0]
            self._add(self.seen, name)
            self._add(self.got, name)  # (from the wheelhouse: found and fetched at once)
        elif line.startswith(("Downloading ", "Using cached ")):  # a wheel, or only its metadata (".whl.metadata")
            at = 2 if line.startswith("Using") else 1
            file = words[at] if len(words) > at else ""
            if file and not file.endswith(".metadata") and "-" in file:
                self._add(self.got, file.rsplit("/", 1)[-1].split("-")[0])
        elif line.startswith("Installing collected packages:"):
            self.installing = [n.strip() for n in line.split(":", 1)[1].split(",") if n.strip()]
            self.before = self._dist_infos()

    def status(self) -> str:
        """The line to say now ("" when there is nothing to tell yet)."""
        if self.installing:
            new = {_package_key(n.split("-")[0]) for n in self._dist_infos() - self.before}
            done = [i for i, n in enumerate(self.installing) if _package_key(n) in new]
            # The one after the last installed (pip goes in its list's order): a name whose .dist-info is spelled
            # another way never holds the line on itself (B-555).
            after = done[-1] + 1 if done else 0
            now = f" ({self.installing[after]})" if after < len(self.installing) else ""
            return f"    Installing packages: {len(done)} of {len(self.installing)}{now}..."
        if self.got:
            return f"    Getting packages: {len(self.got)} of {max(len(self.seen), len(self.got))} ({self.got[-1]})..."
        if self.seen:
            return f"    Working out which packages are needed: {len(self.seen)} so far ({self.seen[-1]})..."
        return "    Starting pip..."


class Step:
    """What the setup is doing between its own lines, for the heartbeat: ``now`` ("checking the packages")."""

    def __init__(self, now: str = "") -> None:
        self.now = now

    def status(self) -> str:
        return f"  Still working: {self.now}..." if self.now else ""


class heartbeat:  # noqa: N801 - used as ``with heartbeat(progress):``
    """While a long step runs (pip, the setup after it): a line every HEARTBEAT seconds the window has said nothing,
    from ``progress.status()`` (said and logged like any other). A first setup was silent for minutes (B-543)."""

    def __init__(self, progress: PipProgress | Step, every: float | None = None) -> None:
        self.progress, self.every = progress, every
        self.done = threading.Event()

    def _beat(self) -> None:
        every = HEARTBEAT if self.every is None else self.every
        wait, last = every, ""
        while not self.done.wait(min(1.0, every)):
            if time.monotonic() - _said["at"] >= wait:
                said = self.progress.status()
                _said["at"] = time.monotonic()
                wait = min(wait * 2, every * 5) if said == last else every  # the same line again: less often
                last = said
                if said:
                    say(said)

    def __enter__(self) -> heartbeat:
        self.thread = threading.Thread(target=self._beat, name="pip-heartbeat", daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.done.set()
        self.thread.join(timeout=5)


# How pip says Windows refused a file it must write or replace: open in another program (an AP Coder window still
# running from this .venv) or held by the antivirus while it scans a new .pyd.
FILE_IN_USE = ("[WinError 5]", "[WinError 32]")
_file_in_use: list[str] = []


def file_in_use_error() -> SetupError:
    return SetupError(
        "Installing the packages stopped: Windows refused a file in .venv because another program has it in use (an "
        "AP Coder window that is still open, or the antivirus checking a new file).",
        "Close every AP Coder window, wait a minute for the antivirus to finish, then double-click "
        f"{launcher_name()} again: it picks up where it stopped. If it happens again, ask IT to let the antivirus "
        f"allow the {VENV} folder.",
    )


# How pip says a file's path passed Windows' 260 characters (its own hint, or Windows' error 206).
PATH_TOO_LONG = ("Long Path support", "enable-long-paths", "[WinError 206]")
_path_too_long: list[str] = []


def path_too_long_error() -> SetupError:
    return SetupError(
        f"Installing the packages stopped: the AP Coder folder's path is too long for Windows ({len(str(ROOT))} "
        f"characters: {ROOT}), so a package file's full path passes the 260 characters Windows allows.",
        "Move this folder to a short one such as C:\\APCoder (or unzip AP Coder again there), then "
        f"double-click {launcher_name()} in it. (Or IT turns on Windows' long paths: LongPathsEnabled.)",
    )


# How pip says the disk is full (Linux and Mac: errno 28; Windows: error 112, or errno 28 from Python's own code).
DISK_FULL = ("No space left on device", "[Errno 28]", "[WinError 112]", "not enough space on the disk")
_disk_full: list[str] = []  # pip's lines saying so, on this start


def disk_full_error(step: str = "Installing the packages") -> SetupError:
    """The disk is full: said as that, with the space the older installs' .venv folders take (each can go)."""
    older = [Path(e["folder"]) / ".venv" for e in paths.installs() if not paths.same_folder(e["folder"], ROOT)]
    sizes = [(venv, upgrade.size_of(venv)) for venv in older if venv.is_dir()]
    free = ""
    try:
        free = f" ({upgrade.shown_size(shutil.disk_usage(ROOT).free)} free)"
    except OSError:
        pass
    hint = (f"Free up space on the disk of {ROOT}{free}: AP Coder's packages need about 1.5 GB. Then close any "
            "other AP Coder window and start AP Coder again.")  # fmt: skip
    if sizes:
        listed = ", ".join(f"{venv} ({upgrade.shown_size(size)})" for venv, size in sizes)
        hint += (f" The older AP Coder's .venv folder can be deleted to make room: {listed} (it holds only "
                 "packages, never your data; the older version is cleaned up once this one works).")  # fmt: skip
    return SetupError(f"{step} stopped: the disk is full.", hint)


def missing_packages(extras: tuple[str, ...]) -> tuple[list[str], str]:
    """The requirements (core and ``extras``) not met in this environment, and why ap_coder itself is not
    installed from this folder ("" when it is)."""
    importlib.invalidate_caches()
    missing = [req for req in check_deps.requirements(extras=extras) if check_deps.problem(req)]
    return missing, check_deps.self_problem()


def all_in_place(total: int) -> str:
    return f"Packages: {total} needed, all in place: nothing to install"


def missing_said(missing: list[str], total: int) -> str:
    """ "Packages: 3 of 15 missing" ("missing or too old" when one is installed below the version this one needs)."""
    old = any(check_deps.problem(r).startswith("Outdated") for r in missing)
    return f"Packages: {len(missing)} of {total} missing{' or too old' if old else ''}"


def is_ocr(requirement: str) -> bool:
    return check_deps.requirement_name(requirement) in OCR_PACKAGES


def editable(extras: tuple[str, ...]) -> list[str]:
    return ["-e", f".[{','.join(extras)}]" if extras else "."]


def names(requirements: list[str]) -> str:
    return ", ".join(check_deps.requirement_name(r) for r in requirements)


def install_hint(source: list[str], left: list[str]) -> str:
    """What to do when pip could not install ``left``: from the wheelhouse, or (opted in) from PyPI."""
    if not source:  # (no wheelhouse here: none is named, D-231)
        return f"Close any other AP Coder window. If it stops here again: {network_advice()}"
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    what = names(left) or "AP Coder itself"
    return (f"The offline bundle's wheelhouse folder has no {what} for Python {version} on this computer. "
            f"{bundle_advice(version, venv_made=True)} Then close any other AP Coder window and start AP Coder "
            "again.")  # fmt: skip


def without_wheelhouse(missing: list[str], total: int) -> tuple[str, str, bool]:
    """Offline with no wheelhouse/ folder: nothing can be installed, and nothing is downloaded. AP Coder starts
    when its core packages are there (running from this folder); what is missing is said plainly."""
    core = set(check_deps.requirements())
    missing_core = [r for r in missing if r in core]
    if missing_core:
        raise SetupError(
            f"Missing packages: {names(missing_core)}. This offline build never downloads packages: they come "
            "only from the offline bundle's wheelhouse folder, and there is none here.",
            "Unzip the full offline bundle (with its wheelhouse folder) over this folder, then start AP Coder "
            f"again. (Developers with internet: set {INTERNET_ENV}=1.)",
        )
    if missing:
        scans = " (scanned invoices can't be read without the OCR add-on)" if any(map(is_ocr, missing)) else ""
        return ("warn", f"Packages: core in place; missing {names(missing)}: it must come from the offline "
                        f"bundle's wheelhouse folder{scans}", False)  # fmt: skip
    return "ok", all_in_place(total), False  # (ap_coder itself runs from this folder: no need to say)


def cannot_set_up() -> SetupError | None:
    """Why this folder can't set itself up at all (core packages missing, and nowhere to install them from), else
    None. Asked before an AP Coder already running is stopped: a second copy double-clicked by mistake (GitHub's ZIP,
    a bundle without its wheelhouse) stopped the one that worked, then stopped itself (B-242)."""
    if pip_source() is not None or wheelhouse_candidates():
        return None
    importlib.invalidate_caches()
    missing = [r for r in check_deps.requirements() if check_deps.problem(r)]
    try:
        without_wheelhouse(missing, len(missing))
    except SetupError as exc:
        return exc
    return None


def ensure_packages(state: dict, extras: tuple[str, ...] = ("ocr",)) -> tuple[str, str, bool]:
    """Install only what is missing or too old: nothing when everything is in place. Offline (the default)
    only from the bundle's wheelhouse/ folder. Returns (level, summary line, whether pip installed something).
    The optional Azure check's packages are added when the wheelhouse has them (``ensure_azure``: never a reason to
    stop)."""
    level, summary, installed = _ensure_packages(state, extras)
    refresh_registration()
    ensure_azure(state)
    return level, summary, installed


def ensure_azure(state: dict) -> bool:
    """The packages of the optional Azure check (the ``azure`` extra), installed from the offline bundle's wheelhouse
    when it carries them, so switching the check on in the settings needs no download. Never from the internet,
    never a reason to stop (AP Coder runs without them), tried once per version when it fails. True when installed."""
    wheelhouse = wheelhouse_dir()
    core = set(check_deps.requirements())
    wanted = [r for r in check_deps.requirements(extras=("azure",)) if r not in core]
    try:
        missing = [r for r in wanted if check_deps.problem(r)]
        carried = wheelhouse.is_dir() and any(f.name.lower().startswith("azure_ai_documentintelligence")
                                              for f in wheelhouse.glob("*.whl"))  # fmt: skip
    except Exception:  # noqa: BLE001 - optional: never stops the start
        return False
    if not missing:
        state.pop("azure_failed", None)
        return False
    if not carried or state.get("azure_failed") == fingerprint() or not pip_source():
        return False  # (pip_source() [] would be the internet: never for an optional package)
    say("Installing the optional Azure check's packages from the wheelhouse (no internet needed; off until it is "
        "switched on in the settings).")  # fmt: skip
    if pip_install(missing):
        state.pop("azure_failed", None)
        return True
    state["azure_failed"] = fingerprint()
    say("(Not needed: AP Coder runs without them. Not tried again for this version.)")
    return False


def refresh_registration() -> None:
    """Unzipped over an older version, ap_coder is still registered in .venv with the older version's number (what
    the running server reports): registered again, without downloading anything. Never stops the start."""
    version = identity()["version"]
    registered = check_deps.registered_version(ROOT)
    if not registered or not version or registered == version or pip_source() is None:
        return
    say(f"Registering AP Coder {version} in .venv (it still said {registered}; nothing to download).")
    pip_install(["--no-deps", *editable(())])


def _ensure_packages(state: dict, extras: tuple[str, ...]) -> tuple[str, str, bool]:
    total = len(check_deps.requirements(extras=extras))
    missing, self_problem = missing_packages(extras)
    if not missing and not self_problem:
        return "ok", all_in_place(total), False
    if not self_problem and all(is_ocr(r) for r in missing) and state.get("ocr_failed") == fingerprint():
        return "warn", "Packages: in place, without the OCR add-on (it could not be installed here)", False

    if _holding_wheels(ROOT / "wheelhouse") is None:  # a package folder under another name?
        found = wheelhouse_candidates()
        if len(found) > 1:
            shown = ", ".join(str(f.relative_to(ROOT)) for f in found)
            raise SetupError(f"There are several package folders here, none named wheelhouse: {shown}. Nothing was "
                             "installed.", "Keep the one from the newest offline bundle, rename it to wheelhouse (next "
                             "to APProcessor), delete the others, then start AP Coder again.")  # fmt: skip
        if found:
            say(f"Using the package folder {found[0].relative_to(ROOT)} (AP Coder looks for one named wheelhouse).")
    source = pip_source()
    if source is None:
        return without_wheelhouse(missing, total)
    misfit = wheelhouse_misfit() if wheelhouse_dir().is_dir() else ""
    if misfit and source:  # offline: pip would only fail with a long, unclear error
        python = re.search(r"this computer has Python [\d.]+: install Python ([\d.]+)", misfit)  # (only Python differs)
        if python:
            hint = (
                f"Install Python {python.group(1)} on this computer (from python.org, or ask IT), then start AP Coder "
                "again: it is found and used on its own. Or unzip a bundle built for this Python."
            )
        elif "through Rosetta" in misfit:
            hint = ROSETTA_HINT.format(root=ROOT)
        else:
            hint = ("Unzip the offline bundle built for this computer (into a new folder, or over this one), then "
                    "start AP Coder again.")  # fmt: skip
        raise SetupError(f"{misfit}: nothing was installed.", hint)
    if source:
        say("Installing from the wheelhouse folder (no internet needed).")
    elif misfit:
        say(f"{misfit}. Installing from the internet (PyPI) instead: {INTERNET_ENV}=1 allows it.")
    else:  # the opt-in, or the code alone (GitHub's ZIP): said plainly before anything is downloaded (D-94)
        if self_problem or not all(map(is_ocr, missing)):  # (the OCR add-on alone is tried: never a reason to stop)
            blocked = unreachable_index()  # (a .venv left from an earlier try: not pip's minutes of retries, B-2376)
            if blocked is not None and not missing:
                # Only this folder to register again (it was moved or renamed): every package is there and AP Coder
                # runs from its own folder, so the start goes on; a later start registers it (B-2381).
                log(f"Not registered in .venv, the package site can't be reached ({self_problem}): started anyway.")
                return "ok", all_in_place(total), False
            if blocked is not None:
                raise blocked
        say_downloads("the Python packages it needs (a few hundred MB)", PACKAGE_SITE)
    plain = tuple(e for e in extras if e != "ocr")
    if self_problem and missing:
        detail(f"{missing_said(missing, total)}: installing those, with the packages they need in turn. The first "
               "time takes a few minutes.")  # fmt: skip
        tries = [editable(extras)] + ([editable(plain)] if plain != extras else [])
    elif self_problem:
        say("Registering this AP Coder folder in .venv (nothing to download).")
        tries = [["--no-deps", *editable(())]]
    else:
        say(f"{missing_said(missing, total)}: installing those ({names(missing)}); the others are left as they are.")
        core = [r for r in missing if not is_ocr(r)]
        tries = [missing] + ([core] if core and core != missing else [])
    for number, pip_args in enumerate(tries):
        if number:
            say("The OCR add-on (for scanned invoices) could not be installed here; trying without it.")
        _wanted["count"] = len(missing)
        try:
            if pip_install(pip_args):
                break
        finally:
            _wanted["count"] = 0
    left, self_left = missing_packages(extras)
    if (self_left or left) and _disk_full:
        raise disk_full_error()
    if (self_left or left) and _path_too_long:
        raise path_too_long_error()
    if (self_left or left) and _file_in_use:
        raise file_in_use_error()
    if self_left or [r for r in left if not is_ocr(r)]:
        raise SetupError(
            "Installing the packages failed (the messages above say why).",
            install_hint(source, [r for r in left if not is_ocr(r)]),
        )
    if left:  # only the OCR add-on: AP Coder runs without it, and doesn't try again until pyproject changes
        state["ocr_failed"] = fingerprint()
        return (
            "warn",
            f"Packages: installed what was missing except the OCR add-on ({total - len(left)} of {total})",
            True,
        )
    state.pop("ocr_failed", None)
    return "ok", f"Packages: installed what was missing; all {total} in place", True


def ensure_data_folder() -> Path:
    """The data folder: the one already recorded, else ``~/APCoder`` (recorded once). Data an older AP Coder kept
    inside a code folder (``private``) is moved there first (``scripts/upgrade.py``, settle_data_folder)."""
    import first_run

    data = first_run.choose_data_dir()
    data.mkdir(parents=True, exist_ok=True)
    (data / "invoices").mkdir(exist_ok=True)
    return data


def settle_settings(data: Path, version: str) -> list[tuple[str, str]]:
    """The settings file: a ``.env`` (or data) left in this code folder moves to the data folder, and settings no
    longer used are commented out, with a note, instead of looking like they still do something."""
    notes = []
    if not (ROOT / ".git").exists():  # a developer's checkout keeps its own files
        try:
            if upgrade.adopt_legacy(ROOT, data, say):
                upgrade.repoint_files(ROOT, data, ROOT, say, copy=False)  # its invoices: where their files went
        except OSError as exc:  # in use or read-only: tried again on the next start, never a reason to stop
            notes.append(("warn", f"The settings or data in {ROOT} can't be changed ({exc.strerror or exc}): not "
                                  "moved to the data folder yet"))  # fmt: skip
    return notes + retire_settings(data, version)


def retire_settings(data: Path, version: str) -> list[tuple[str, str]]:
    from ap_coder.core.config import RETIRED_SETTINGS

    env = data / ".env"
    short = ".".join(version.split(".")[:2]) or version
    try:
        found = envfile.retire(env, RETIRED_SETTINGS, f"no longer used (AP Coder {short})")
    except OSError as exc:  # read-only or open: the settings no longer used do nothing either way
        return [("info", f"Settings file {env} can't be changed ({exc.strerror or exc}): settings no longer used "
                         "are left in it (they do nothing)")]  # fmt: skip
    if not found:
        return []
    return [("info", f"Settings file: {', '.join(found)} no longer used (commented out in {env})")]


def database_too_new(data: Path, version: str, early: bool = False) -> SetupError | None:
    """A database made by a newer AP Coder: this older version never opens it (nothing changed). ``early``: asked in
    the first phase, before anything is set up (B-2377), with sqlite alone: no packages yet to import the store with."""
    database = paths.env_path("AP_DB_PATH") or data / "ap_coder.db"
    if early:
        found = recorded_schema(database)
        known = code_schema() if found else 0
    else:
        from ap_coder.core.store import SCHEMA_VERSION, database_schema

        found, known = database_schema(database), SCHEMA_VERSION
    if not found or found <= known:
        return None
    newest = paths.current_install()
    where = (f"its folder is {newest['folder']}" if newest and not paths.same_folder(newest["folder"], ROOT)
             else "unzip the newest AP Coder and double-click its APProcessor")  # fmt: skip
    return SetupError(
        f"Your database {database} was made by a newer AP Coder (database version {found}; AP Coder {version} knows "
        f"up to version {known}): this older version does not open it, and nothing was changed.",
        f"Start the newer AP Coder instead ({where}).",
    )


def backup_before_update(taking_over: bool = False) -> SetupError | None:
    """The takeover an update from GitHub hands over to (``releases.UPDATE_FROM_ENV``, D-247), or one by hand
    (``taking_over``: a newer AP Coder unzipped over or beside the older one, B-3572): the database and the data
    folder's files backed up (D-143: ``server_update.safety_copy``, which opens no Store on it) before this version
    opens them, whether or not it changes the database, as the question promised. Never on another start. A backup
    that can't be made stops this start, the database untouched: the error, else None."""
    database = paths.env_path("AP_DB_PATH") or paths.default_db_path()
    from_github = bool(os.environ.get(releases.UPDATE_FROM_ENV))
    if not (from_github or taking_over) or not database.is_file():
        return None
    from ap_coder.core.store.backup_files import Busy
    from ap_coder.ops import server_update

    try:
        made = server_update.safety_copy(database, f"before-update-{identity()['version']}")
    except (OSError, sqlite3.Error) as exc:
        full = getattr(exc, "errno", None) == errno.ENOSPC or "disk is full" in str(exc)  # (else: the folder, B-3628)
        remedy = ("Wait for that backup or restore to finish" if isinstance(exc, Busy) else  # (B-3636)
                  "Free some space on the disk" if full else f"Let AP Coder write to its backups folder "
                  f"({database.parent / 'backups'}: not read-only, not open in another program)")  # fmt: skip
        return SetupError(f"The database could not be backed up before the update ({exc}), so this AP Coder did not "
                          "open it: nothing was changed.", f"{remedy}, then start AP Coder again"
                          + ("; the older AP Coder still works in the meantime (say no to the update)." if from_github
                             else "."))  # fmt: skip
    say(f"Backed up the database and its files before the update: {made}.")
    return None


def code_schema() -> int:
    """The database version this folder's code knows (``SCHEMA_VERSION``), read from its source."""
    text = (ROOT / "ap_coder" / "core" / "store" / "_base.py").read_text(encoding="utf-8")
    return int(re.search(r"^SCHEMA_VERSION = (\d+)", text, re.MULTILINE).group(1))


def recorded_schema(database: Path) -> int | None:
    """The ``schema_version`` the database file records (None when it has none, or can't be read), read only, as a
    file that does not change when it was closed cleanly: no ``-wal`` file is left beside it (B-2317)."""
    if not database.is_file():
        return None
    how = "mode=ro" if database.with_name(database.name + "-wal").exists() else "mode=ro&immutable=1"
    try:
        # A Windows network path (a mapped drive resolves to one) goes in the address's path, not as its authority
        # (file:////server/share/...): SQLite refuses file://server/... (B-2569; the launcher's own copy of
        # read_only_uri). Made inside the try: a path that can't be resolved reads as no version, as before (B-3811).
        uri = database.resolve().as_uri()
        if not uri.startswith("file:///"):
            uri = "file:////" + uri[len("file://") :]
        conn = sqlite3.connect(f"{uri}?{how}", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = 'schema_version'").fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return None
    return int(row[0]) if row and str(row[0]).isdigit() else None


def models_attempt() -> str:
    """What a copy of the OCR models depends on: this version, the opt-in, the bundle's models/ folder and the OCR
    model files copied into the data folder's (``fetch_models.copied_in``). A copy that failed is tried again only when
    one of them changes (e.g. the full bundle is unzipped, or IT copies the files in)."""
    folder = fetch_models.BUNDLE_MODELS
    try:
        files = sorted(f"{p.name}:{p.stat().st_size}" for p in folder.iterdir()) if folder.is_dir() else []
    except OSError:
        files = []
    online = setup_online() and not folder.is_dir()
    attempt = f"{fingerprint()}|{online}|{folder.is_dir()}|{','.join(files)}"
    dropped = fetch_models.copied_in()
    return f"{attempt}|{','.join(dropped)}" if dropped else attempt  # (as before when nothing is copied in)


# A download that failed (the code alone) is tried again at the next start, at most this many starts a day: a laptop
# that went offline after its first setup is not held up at every start.
MODEL_TRIES_A_DAY = 3


def models_due(state: dict, attempt: str, online: bool) -> bool:
    """Whether to try the OCR models now, after a try that failed (state["models_failed"])."""
    import datetime

    if state.get("models_failed") != attempt:
        return True
    if not online:
        return False  # a copy from the bundle: only once the models folder changes
    tried = state.get("models_tries") or {}
    return tried.get("day") != datetime.date.today().isoformat() or int(tried.get("count") or 0) < MODEL_TRIES_A_DAY


def _models_failed(state: dict, attempt: str, online: bool) -> str:
    """Record a failed try; returns when the next one is ("next time it starts" / "tomorrow")."""
    import datetime

    state["models_failed"] = attempt
    if not online:
        return ""
    today = datetime.date.today().isoformat()
    tried = state.get("models_tries") or {}
    count = int(tried.get("count") or 0) + 1 if tried.get("day") == today else 1
    state["models_tries"] = {"day": today, "count": count}
    return "tomorrow" if count >= MODEL_TRIES_A_DAY else "next time it starts"


def ensure_models(first: bool, state: dict) -> None:
    """The OCR models (PP-OCRv4's come inside RapidOCR's package), put in place only when missing or damaged (each
    file's SHA-256 checked at every start, as capture checks it, B-3738): copied from the offline
    bundle's models/ folder; downloaded only when the setup may (:func:`setup_online`: the code alone, or
    AP_ALLOW_INTERNET=1), with the table finder's model then too (into the data folder's models/ folder, so the code
    folder never looks like a bundle). A download is tried 3 times; when it still fails it is said plainly and
    tried again at the next start (up to MODEL_TRIES_A_DAY starts a day). A copy from the bundle that failed is said
    once, and tried again when the bundle's models folder changes. On any copy, OCR model files copied by hand into
    the data folder's models/ folder (``fetch_models.copy_in_dir``: a network that blocks the model sites) are put in
    place first, each only if its SHA-256 is the pinned one, and nothing is downloaded for them."""
    from ap_coder.ops import offline

    online = not fetch_models.BUNDLE_MODELS.is_dir() and setup_online()
    finder = online and offline.onnxruntime_installed() and offline.table_finder_path() is None
    # each file's SHA-256, as capture checks it (hashed once a file version: the readiness lines reuse it)
    if (not offline.ppocrv5_installed() or not offline.missing_models(verify=True)) and not finder:
        state.pop("models_failed", None)
        state.pop("models_tries", None)
        return
    attempt = models_attempt()
    if not models_due(state, attempt, online):
        return  # said when it failed; the readiness summary still says scans are read with one engine
    if fetch_models.copied_in() and not finder:  # copied in by hand: put in place with nothing downloaded
        say(f"Copying the OCR models from {fetch_models.copy_in_dir()}.")  # (again at each start its copy fails)
        # (a copy cut off is taken at the next start offline; with downloads allowed the closing line says when)
        result = fetch_models.setup(online=False, table_finder=False, first=first, say=say, log=log,
                                    next_start=not online)  # fmt: skip
        if result.ok:
            state.pop("models_failed", None)
            state.pop("models_tries", None)
            say(f"OCR models ready: {models_said(result)}.")
            return
        if result.unreadable and not online:  # still being copied in (said): not a try that failed, so taken next start
            return
    if not online and not fetch_models.BUNDLE_MODELS.is_dir():
        say("The PP-OCRv5 OCR models are not here, and this offline build never downloads them. Scans are read with "
            f"the other OCR engine. {offline.ppocrv5_repair()}")  # fmt: skip
        state["models_failed"] = attempt
        return
    older = older_models() if online and not finder else None
    if older is not None:  # an update: a new .venv, whose models the AP Coder it updates has already
        say("Copying the OCR models from the older AP Coder (once).")
        result = fetch_models.setup(online=False, table_finder=False, first=first, say=say, log=log, older=older)
        if result.ok:
            state.pop("models_failed", None)
            state.pop("models_tries", None)
            say(f"OCR models ready: {models_said(result, 'the older AP Coder')}.")
            return
    again = online and state.get("models_failed") == attempt
    if online:
        if not again:
            say_downloads("the OCR models for scanned invoices (about 35 MB)", MODEL_SITE)
        say("Downloading the OCR models again (the last try didn't finish)." if again else
            "Downloading the OCR models (once).")  # fmt: skip
        with setup_downloads():
            result = fetch_models.setup(online=True, table_finder=finder, first=not again, say=say, log=log)
    else:
        say("Copying the OCR models from the offline bundle (once).")
        result = fetch_models.setup(online=False, table_finder=False, first=first, say=say, log=log)
    if result.ok:
        state.pop("models_failed", None)
        state.pop("models_tries", None)
        say(f"OCR models ready: {models_said(result)}.")
        return
    when = _models_failed(state, attempt, online)
    if not online:
        say("(Not needed to start: scans are read with the other OCR engine. Not tried again until the models folder "
            "changes.)")  # fmt: skip
        return
    finder_only = result.failed == [offline.TABLE_FINDER_NAME]
    what = "the table finder's model" if finder_only else "the OCR models"
    meanwhile = "line items are still read without it" if finder_only else "scans are still read with one engine"
    if result.unreachable:  # no answer at all: said once, with whom to ask (B-554); no bundle here to name (B-2375)
        them = "them" if len(result.unreachable) > 1 else "it"
        say(f"AP Coder couldn't reach {fetch_models.sites(result.unreachable)} (a firewall may block {them}): ask IT "
            f"to allow {them}. AP Coder will try again {when}; {meanwhile} meanwhile.")  # fmt: skip
        return
    why = result.reasons[0] if result.reasons else "the download didn't finish"
    where = f" from {fetch_models.sites(result.failed_hosts)}" if result.failed_hosts else ""
    say(f"Couldn't download {what}{where} ({why}). AP Coder will try again {when}; {meanwhile} meanwhile.")


def older_models() -> Path | None:
    """The RapidOCR models folder of the AP Coder this one updates (the folder an update was taken from, else an
    install on record), when it holds every OCR model file, each checked as a download is (``fetch_models.intact``):
    copied from there rather than downloaded again (each update is a new folder with a new .venv, D-247). Else None."""
    from ap_coder.ops import offline

    for folder in [os.environ.get(releases.UPDATE_FROM_ENV) or "", *(e["folder"] for e in paths.installs())]:
        if not folder or paths.same_folder(folder, ROOT):
            continue
        venv = Path(folder) / ".venv"
        for models in [*venv.glob("Lib/site-packages/rapidocr/models"),
                       *venv.glob("lib/python*/site-packages/rapidocr/models")]:  # fmt: skip
            if all(fetch_models.intact(models / m.name, m) for m in offline.ocr_files()):
                return models
    return None


def models_said(result: Any, copied_from: str = "the offline bundle") -> str:
    """ "2 downloaded and the table finder's, 1 came with the OCR package": where each model file came from."""
    from ap_coder.ops import offline

    finder = offline.TABLE_FINDER_NAME
    parts = []
    for how, files in (("downloaded", result.downloaded), (f"copied from {copied_from}", result.copied),
                       (f"copied from {fetch_models.copy_in_dir()}", result.copied_in)):  # fmt: skip
        ocr = len([f for f in files if f != finder])
        if ocr and finder in files:
            parts.append(f"{ocr} {how}, and the table finder's")
        elif ocr:
            parts.append(f"{ocr} {how}")
        elif finder in files:
            parts.append(f"the table finder's {how}")
    kept = [f for f in result.kept if f != finder]
    package = [f for f in kept if fetch_models.came_with_package(f)]
    if package:
        parts.append(f"{len(package)} came with the OCR package")
    if len(kept) > len(package):
        parts.append(f"{len(kept) - len(package)} already in place")
    return "; ".join(parts) or "all in place"


def desktop() -> Path | None:
    if MAC:
        folder = Path.home() / "Desktop"
        return folder if folder.is_dir() else None
    if not WINDOWS:
        return None
    folder = running.powershell("[Environment]::GetFolderPath('Desktop')", timeout=60)  # (read as UTF-8)
    return Path(folder) if folder else None


def ps_quoted(text: str) -> str:
    """``text`` inside a PowerShell single-quoted string: each quote PowerShell ends one at (' and the typographic
    ‘ ’ ‚ ‛) doubled, its own rule (B-2507)."""
    return re.sub("['\u2018\u2019\u201a\u201b]", lambda quote: quote.group() * 2, text)


def write_shortcut(folder: Path) -> bool:
    """One 'AP Coder' shortcut to APProcessor.bat: written over in place, never a second copy."""
    target = ps_quoted(str(ROOT / "APProcessor.bat"))
    workdir = ps_quoted(str(ROOT))
    link = ps_quoted(str(folder / SHORTCUT))
    script = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{link}');"
        f"$s.TargetPath='{target}';$s.WorkingDirectory='{workdir}';"
        "$s.Description='AP Coder: invoice review dashboard';$s.Save()"
    )
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script]
    return subprocess.run(cmd, capture_output=True).returncode == 0


def write_mac_launcher(link: Path) -> bool:
    """A Mac's "AP Coder.command" on the desktop: two lines that open the current install's APProcessor.command
    (a link would not do: APProcessor.command starts in its own folder). Only ever written over one of ours."""
    if link.exists() and LAUNCHER_MARK not in link.read_text(encoding="utf-8", errors="replace"):
        return False  # the person's own file: never replaced
    target = shlex.quote(str(ROOT / "APProcessor.command"))
    try:
        link.write_text(f"#!/bin/bash\n{LAUNCHER_MARK} (rewritten when a newer one takes over).\n"
                        f'exec {target} "$@"\n', encoding="utf-8")  # fmt: skip
        link.chmod(0o755)
    except OSError:
        return False
    return True


def unblock_launchers() -> None:
    """A ZIP downloaded from the internet (a browser, Teams, Outlook) marks what it unzips: Windows asks "Do you want
    to run this file?" on every double-click of APProcessor.bat (and of the shortcut to it), and a Mac keeps the
    .command in Gatekeeper's quarantine. AP Coder was started from this folder on purpose: the mark is taken off its
    own launchers (nothing else). Never a reason to stop."""
    if WINDOWS:
        for launcher in [*ROOT.glob("*.bat"), *ROOT.glob("*.cmd"), *(ROOT / "scripts").glob("*.bat")]:
            try:
                os.remove(f"{launcher}:Zone.Identifier")  # the Mark of the Web: an NTFS stream of the file
            except OSError:
                pass
    elif MAC:
        found = [str(p) for p in [*ROOT.glob("*.command"), *ROOT.glob("*.sh")]]
        if found:
            try:
                subprocess.run(["xattr", "-d", "com.apple.quarantine", *found], capture_output=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                pass


def shortcut_target() -> Path:
    return ROOT / ("APProcessor.bat" if WINDOWS else "APProcessor.command")


def ensure_shortcut() -> str:
    """One "AP Coder" shortcut on the desktop (Windows; a Mac gets an "AP Coder.command" launcher) that always opens
    the current install: (re)written when this install became the current one, or when an earlier try failed (then
    it is tried again on the next start). One the person deleted, or declined (--installer --no-shortcut), is not
    put back while the current install stays the same. Returns a summary line ("" = nothing to say)."""
    if not (WINDOWS or MAC) or demo_start():  # a demo leaves the pilot tester's own shortcut alone (B-1510)
        return ""
    settings = paths.read_user_settings()
    if settings.get("desktop_shortcut") is False:
        return ""
    target = shortcut_target()
    recorded = settings.get("shortcut_target")
    if paths.same_folder(recorded, target):
        return ""  # made for this install already
    folder = desktop()
    made = folder is not None and (write_shortcut(folder) if WINDOWS else write_mac_launcher(folder / MAC_LAUNCHER))
    if not made:
        name = SHORTCUT.removesuffix(".lnk") if WINDOWS else MAC_LAUNCHER
        return f"Could not put a shortcut ({name}) on the desktop (tried again next time); start AP Coder with {target}"
    paths.write_user_settings(desktop_shortcut=True, shortcut_target=str(target))
    if recorded or settings.get("desktop_shortcut"):
        return f"Desktop shortcut 'AP Coder' now opens this version ({ROOT})"
    return "Desktop shortcut 'AP Coder' made"


def old_shortcut_folder() -> str:
    """The folder an AP Coder 0.1 desktop shortcut opens (it recorded only that there is one): an older install."""
    settings = paths.read_user_settings()
    if not WINDOWS or not settings.get("desktop_shortcut") or settings.get("shortcut_target"):
        return ""
    folder = desktop()
    if folder is None or not (folder / SHORTCUT).exists():
        return ""
    link = ps_quoted(str(folder / SHORTCUT))
    target = running.powershell(f"(New-Object -ComObject WScript.Shell).CreateShortcut('{link}').TargetPath", 60)
    return str(Path(target).parent) if target else ""


CLOUD_NAMES = {"onedrive": "OneDrive", "dropbox": "Dropbox", "googledrive": "Google Drive", "box": "Box"}


def synced_by(folder: Path) -> str:
    """The service that syncs ``folder`` ("OneDrive", "iCloud Drive", ...; "" when none is known): its files can be
    kept online-only, and with no internet they can't be read."""

    def inside(parent: str | Path) -> bool:
        try:
            return Path(os.path.normcase(str(folder))).is_relative_to(os.path.normcase(str(parent)))
        except (OSError, ValueError):
            return False

    if WINDOWS:
        roots = [os.environ.get(v) for v in ("OneDriveCommercial", "OneDriveConsumer", "OneDrive")]
        return "OneDrive" if any(root and inside(root) for root in roots) else ""
    if MAC:
        library = Path.home() / "Library"
        if inside(library / "Mobile Documents"):
            return "iCloud Drive"
        if inside(library / "CloudStorage"):
            provider = folder.relative_to(library / "CloudStorage").parts[0].split("-")[0]
            return CLOUD_NAMES.get(provider.lower(), provider)
    return ""


def sync_notes(data: Path) -> list[tuple[str, str]]:
    """A warning for AP Coder's folder, and for its data folder, when a cloud service syncs it."""
    notes = []
    place = "C:\\APCoder\\app" if WINDOWS else "a folder in your home folder (e.g. ~/APCoder/app)"
    service = synced_by(ROOT)
    if service:
        notes.append(("warn", f"AP Coder's folder is synced by {service} ({ROOT}): a file it keeps online-only can't "
                              f"be read without the internet. Unzip AP Coder to a folder that is not synced, e.g. "
                              f"{place}"))  # fmt: skip
    service = synced_by(data)
    if service:
        notes.append(("warn", f"The data folder is synced by {service} ({data}): the database can be damaged while "
                              "it is synced, and an online-only invoice can't be opened offline. Choose a data folder "
                              f"that is not synced ({INSTALLER} asks for one)"))  # fmt: skip
    return notes


def lm_studio_line(status: Any = None) -> tuple[str, str]:
    """The chat model AP Coder would use (it suggests GL accounts for lines nothing was learned for), as LM Studio
    reports it: loaded, or only downloaded (LM Studio then loads it on first use). Optional: never installs, starts or
    loads anything. ``status``: LM Studio's answer already asked for this start (else it is asked now)."""
    status = status if status is not None else chat_status()
    if status is None:
        return "info", "Chat model: not checked (optional)"
    refused = getattr(status, "refused", "")  # an address this offline build doesn't contact (B-3592)
    if not status.reachable and refused:
        from ap_coder.ai.local_llm import refused_said

        return "warn", refused_said(refused) + " Until then invoices are read by OCR only and wait for a person"
    if not status.reachable:
        return "warn", ("LM Studio isn't running yet: until it is, invoices are read by OCR only and wait for a "
                        "person. To start it: open LM Studio, Developer tab → Start server; then press Check again in "
                        "AP Coder's Settings → Reading (no need to restart AP Coder)")  # fmt: skip
    if not status.active:
        return "warn", f"{status.server}: running, but no chat model is loaded (optional: load Gemma 4 12B to use it)"
    sees = "can see pages" if status.vision else "reads text only"
    if status.lm_studio and status.model not in status.loaded:
        return "info", (f"Chat model: {status.model} is downloaded but not loaded: LM Studio loads it the first time "
                        "it is needed (load it now for a quick first invoice)")  # fmt: skip
    from ap_coder.ai.local_llm import is_chat_model

    also = [m for m in status.loaded if m != status.model and is_chat_model(m)]  # (not OvisOCR2, the page reader)
    keep = "keep one chat model loaded: unload the one you don't want"
    more = f"; also loaded: {', '.join(also)} ({keep})" if also else ""
    return "ok", f"Chat model: {status.model} loaded in {status.server} ({sees}){more}"


def chat_status() -> Any:
    """LM Studio's answer about the chat model (``local_llm.ModelStatus``), or None when it can't be asked."""
    try:
        from ap_coder.ai import local_llm
        from ap_coder.core.config import Settings

        return local_llm.check_server(Settings.from_env().llm, timeout=1.0, use_cache=False)
    except Exception:  # noqa: BLE001 - the summary never stops the start
        return None


# How long the start waits for the chat model's answer to its test question (a loaded 12B model answers in seconds; a
# model LM Studio is still loading can take longer: the start goes on and says so).
CHAT_TEST_TIMEOUT = 90.0


def chat_test_line(state: dict, force: bool = False, status: Any = None) -> tuple[str, str] | None:
    """The question ``doctor --online`` asks, asked by the double-click: the loaded chat model gets two made-up lines
    and must answer with accounts from the chart. Asked once per model and version of AP Coder (remembered in the
    launcher's state), again after it failed or with --check; never when no chat model is loaded (that would make LM
    Studio load one). None when there is nothing to ask. ``status`` as for ``lm_studio_line``."""
    status = status if status is not None else chat_status()
    if status is None or not status.active or (status.lm_studio and status.model not in status.loaded):
        return None
    key = f"{status.model}|{identity()['version']}"
    last = state.get("chat_test") or {}
    if not force and last.get("key") == key and last.get("ok"):
        return "ok", f"Chat model test passed ({last.get('at', '?')}): it picks accounts from your chart"
    say(f"Asking {status.model} a test question (two made-up invoice lines; a few seconds)...")
    level, text = _ask_chat_model()
    state["chat_test"] = {"key": key, "ok": level == "ok", "at": time.strftime("%Y-%m-%d %H:%M")}
    return level, text


def _ask_chat_model() -> tuple[str, str]:
    """The doctor's local dry run, with a time limit: (level, line)."""
    result: list[tuple[str, str, str]] = []

    def ask() -> None:
        try:
            from ap_coder.core.config import Settings
            from ap_coder.ops import doctor
            from ap_coder.ops.cli import _load_reference, build_parser

            reference = _load_reference(build_parser().parse_args(["doctor"]))
            result.append(doctor._local_dry_run(Settings.from_env(), reference))
        except Exception as exc:  # noqa: BLE001 - reported, never stops the start
            result.append(("local dry run", "WARN", f"not asked ({type(exc).__name__}: {exc})"))

    worker = threading.Thread(target=ask, name="chat-model-test", daemon=True)
    worker.start()
    worker.join(CHAT_TEST_TIMEOUT)
    if not result:
        return "warn", (f"Chat model test: no answer within {CHAT_TEST_TIMEOUT:.0f} s (is LM Studio still loading "
                        "it?). AP Coder starts anyway; the next start asks again")  # fmt: skip
    _, status, detail = result[0]
    if status == "PASS":
        return "ok", f"Chat model test passed: {detail}"
    return "warn", f"Chat model test: {detail}. AP Coder starts anyway; the next start asks again"


# The doctor's checks the summary already has a line of its own for (or that never need saying at a start).
COVERED_CHECKS = ("AP Coder", "python", "package ", "OCR", "table finder", "data folder", "local model", "page reader",
                  "engine", "prompt size", "AI model")  # fmt: skip


def setup_check_lines() -> list[tuple[str, str]]:
    """The rest of ``python -m ap_coder doctor`` (offline): the GL accounts, cost centers, tax mapping, coding rules
    and settings. One line when all is well, else one line for each problem, with the doctor's own words; and one
    when no GL accounts were imported yet (the checks then ran on the bundled sample's)."""
    try:
        from ap_coder.core.config import Settings
        from ap_coder.ops.cli import build_parser, reference_source, setup_checks
        from ap_coder.ops.doctor import FAIL, WARN

        args = build_parser().parse_args(["doctor"])  # the dashboard's database (AP_DB_PATH, else the data folder's)
        checks = setup_checks(args, Settings.from_env(), llm_checks=False)  # as the doctor runs them
        sample = reference_source(args).startswith("BUNDLED")
    except Exception as exc:  # noqa: BLE001 - the summary never stops the start
        return [("warn", f"Setup checks: not run ({type(exc).__name__}: {exc})")]
    lines = [("info", NO_GL_YET)] if sample and not demo_start() else []  # (a demo loads the sample ones as it opens)
    # With no GL accounts imported, the checks of the sample's lists say nothing about this setup: not counted.
    shown = [c for c in checks if not c.area.startswith(COVERED_CHECKS) and not (sample and c.area in SAMPLE_LISTS)]
    problems = [("fail" if c.status == FAIL else "warn", f"{c.area}: {c.detail}") for c in shown
                if c.status in (FAIL, WARN)]  # fmt: skip
    if problems:
        return lines + problems
    passed = sum(1 for c in shown if c.status == "PASS")
    gl = "" if sample else "GL accounts, "
    return lines + [("ok", f"Setup checks: all {passed} passed ({gl}tax mapping, coding rules, settings)")]


NO_GL_YET = "GL accounts: none imported yet (import yours in GL accounts & tax, or use the sample ones)"
SAMPLE_LISTS = ("GL accounts", "cost centers")  # the doctor's checks of the imported lists


def page_reader_line() -> tuple[str, str]:
    """The page reader (OvisOCR2 in LM Studio): found or not, and its self-test. Never downloads or loads a model."""
    try:
        from ap_coder.ai.page_reader import reader_status
        from ap_coder.ai.page_worker import self_test_detail
        from ap_coder.core.config import Settings

        status = reader_status(Settings.from_env(), use_cache=False)
        state, _detail = self_test_detail(status.model) if status.usable else ("no model", "")
    except Exception as exc:  # noqa: BLE001 - the summary never stops the start
        return "info", f"Page reader: not checked ({type(exc).__name__})"
    if not status.usable:  # why, and what to do, as the doctor says it (B-1536)
        why = (status.note or "OvisOCR2 isn't running in LM Studio").rstrip(". ")
        return "warn", f"Page reader: {why}. Until then invoices are read by OCR only and wait for a person"
    if state == "passed":
        return "ok", f"Page reader: {status.model} found, self-test passed (reads every page of every invoice)"
    if state == "failed":
        return "warn", f"Page reader: {status.model} found, but it failed its self-test (Settings > Reading)"
    return "info", f"Page reader: {status.model} found; its self-test runs on its own before it reads invoices"


def readiness(packages: tuple[str, str], state: dict | None = None, force: bool = False) -> list[tuple[str, str]]:
    """The lines of the readiness summary: (level, text). Everything ``doctor --online`` checks, on every start: the
    packages, OCR, data folder, the chat model (and, with ``state``, its test question) and the page reader in LM
    Studio, and the GL accounts, tax mapping and settings."""
    from ap_coder.core import paths
    from ap_coder.ops import offline

    lines = [("ok", f"Python {sys.version.split()[0]}"), packages]
    v4, v5 = offline.ppocrv4_installed(), offline.ppocrv5_installed()
    # as capture checks them (each file's SHA-256), but with nothing logged: the window and launch.log get say()
    if v5 and not offline.missing_models(verify=True, models=(*offline.ppocrv4_files(), *offline.ppocrv5_files())):
        lines.append(("ok", "OCR for scanned invoices"))
    elif v4 or v5:
        lines.append(("warn", f"OCR for scanned invoices ({one_engine(v5)})"))
    else:
        lines.append(("warn", "OCR not installed: scanned invoices can't be read (text PDFs are fine)"))
    data = paths.private_dir()
    try:
        data.mkdir(parents=True, exist_ok=True)
        probe = data / ".ap_coder_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        lines.append(("ok", f"Data folder: {data}"))
    except OSError as exc:
        lines.append(("fail", f"Data folder {data} can't be written ({exc.strerror or exc})"))
    if demo_start() and os.environ.get("AP_DEMO_MODELS", "").strip() != "1":  # (the live demo asks no model, D-441)
        return lines + setup_check_lines()
    chat = chat_status()  # LM Studio asked once for both chat-model lines
    lines.append(lm_studio_line(chat))
    if state is not None:
        test = chat_test_line(state, force, chat)
        if test:
            lines.append(test)
    if chat is None or chat.reachable:  # (LM Studio not running: its line above says so, and what to do)
        lines.append(page_reader_line())
    lines += setup_check_lines()
    return lines


def one_engine(v5: bool) -> str:
    """Why scans are read by one OCR engine, by where the PP-OCRv5 models come from here."""
    if not v5:
        return "one engine"
    if fetch_models.BUNDLE_MODELS.is_dir() or not setup_online():
        if internet_forbidden() and not fetch_models.BUNDLE_MODELS.is_dir() and not (ROOT / "wheelhouse").is_dir():
            return f"one engine: the PP-OCRv5 models are downloaded at setup, and {INTERNET_ENV}=0 forbids it"
        return "one engine: the PP-OCRv5 models come from the offline bundle's models folder"
    return "one engine for now: the PP-OCRv5 models couldn't be downloaded yet; AP Coder tries again when it starts"


def self_check() -> tuple[bool, str]:
    """``scripts/pilot_check.py`` (about 10 s): the sample invoices read right, with no AI model and no Azure."""
    say("Running the self-check (reads the sample invoices; about 10 seconds)...")
    started = time.monotonic()
    try:
        out = subprocess.run([sys.executable, str(SCRIPTS / "pilot_check.py")], cwd=ROOT, capture_output=True,
                             encoding="utf-8", errors="replace", timeout=SELF_CHECK_TIMEOUT,
                             env=child_env())  # fmt: skip
    except subprocess.TimeoutExpired:
        return False, "Self-check FAILED: it did not finish in 10 minutes"
    text = out.stdout.splitlines()
    seconds = round(time.monotonic() - started)
    summary = next((t for t in text if "sample invoices read right" in t), "")
    count = summary.split(" sample invoices")[0] if summary else "?"
    if out.returncode == 0:
        if any(t.startswith("SKIP") and "scan" in t for t in text):  # no OCR add-on: said in the summary already
            return True, f"Self-check OK: {count} sample invoices read right; no scan tried (no OCR) ({seconds} s)"
        return True, f"Self-check OK: {count} sample invoices read right, and a scan with local OCR ({seconds} s)"
    wrong = [t.strip() for t in text if t.startswith("FAIL")] or (out.stderr.strip().splitlines() or ["?"])[-1:]
    log(f"The self-check's own report (scripts/pilot_check.py):\n{out.stdout}{out.stderr}")  # the details, for IT
    return False, f"Self-check FAILED: {'; '.join(wrong[:3])}"


def print_summary(lines: list[tuple[str, str]]) -> None:
    say()
    say("Checked before the demo opens:" if demo_start() else "AP Coder readiness:")
    for level, text in lines:
        if demo_start() and level == "ok" and not text.startswith("Self-check"):  # (a demo: what matters to it)
            detail(f"  {mark(level)} {text}")
        else:
            line(level, text)
    say()


# --- Already running? -------------------------------------------------------------------------------------------


def requested_port(rest: list[str]) -> int | None:
    for i, arg in enumerate(rest):
        if arg == "--port" and i + 1 < len(rest) and rest[i + 1].isdigit():
            return int(rest[i + 1])
        if arg.startswith("--port=") and arg[7:].isdigit():
            return int(arg[7:])
    return None


def candidate_ports(rest: list[str], state: dict) -> list[int]:
    """Where an AP Coder may already run: the port asked for, the one this folder's last start used, the ones the
    other installs' last starts used, and the default and the next ones (the server file in the data folder names its
    own; AP Coder 0.1 recorded none, and took the first free port from 8501: a second window's was 8502)."""
    ports = [requested_port(rest), state.get("port")]
    for entry in paths.installs():
        try:
            other = json.loads((Path(entry["folder"]) / ".venv" / STATE.name).read_text(encoding="utf-8"))
            ports.append(other.get("port"))
        except (OSError, ValueError, AttributeError):
            continue
    defaults = range(DEFAULT_PORT, DEFAULT_PORT + 10)
    return list(dict.fromkeys(p for p in [*ports, *defaults] if isinstance(p, int) and p > 0))


def running_dashboard(rest: list[str], state: dict, verdict: str = "same") -> int | None:
    """The port of this folder's own AP Coder (this version), already running here, else None. ``verdict="newer"``:
    a newer AP Coder's instead (``running.judge``)."""
    ident = identity()
    for server in running.find(candidate_ports(rest, state), paths.private_dir()):
        if running.judge(server, ROOT, ident["version"], ident["code"], paths.private_dir()) == verdict:
            return server.port
    return None


def other_users_dashboard(rest: list[str], state: dict) -> int | None:
    """The port of an AP Coder another computer account runs on this data (a second Windows user sharing this
    folder), else None: never opened here, it works under that person's name."""
    version = identity()["version"]
    for server in running.find(candidate_ports(rest, state), paths.private_dir()):
        if running.judge(server, ROOT, version) == "other":
            return server.port
    return None


def someone_elses(port: int) -> SetupError:
    """What a start says when another computer account's AP Coder is open (``running.take_over``'s "other")."""
    user = running.owner(port)
    who = f"{user}'s account" if user else "another account"
    return SetupError(f"AP Coder is open in {who} on this computer (port {port}): it works under that person's name, "
                      "so it is not opened here, and one person at a time uses AP Coder's data.",
                      f"Ask {user or 'the person signed in to it'} to close their AP Coder window, then start AP "
                      "Coder again.")  # fmt: skip


def open_elsewhere(rest: list[str], state: dict) -> SetupError | None:
    """What a start says when this folder's own AP Coder (this version) is open on another data folder (scripts/
    demo.bat's APCoder-demo, a guide's made-up company), else None: its start holds this folder's lock while it runs,
    so waiting for it would last half an hour (B-2508). Only the one serving the data folder the lock's holder
    wrote (``lock_holders_data``): a made-up company started by hand holds no lock, and this folder's own start
    beside it is waited for."""
    holder = lock_holders_data()
    if not holder:
        return None
    ident = identity()
    for server in running.find(candidate_ports(rest, state), paths.private_dir()):
        if (running.judge(server, ROOT, ident["version"], ident["code"], paths.private_dir()) == "elsewhere"
                and paths.same_folder(server.folder, ROOT) and server.version == ident["version"]
                and paths.same_folder(server.data, holder)):  # fmt: skip
            return SetupError(f"AP Coder is already open from this folder on another data folder, {server.data} "
                              f"(port {server.port}): one AP Coder at a time runs from this folder.",
                              f"Close that AP Coder window, then double-click {launcher_name()} again." if demo_start()
                              else "Close that AP Coder window (the demo's, for example), then start AP Coder "
                              "again.")  # fmt: skip
    return None


def dashboard_url(port: int) -> str:
    """The address the browser opens: the one the dashboard listens on (127.0.0.1 by default). Never "localhost": a
    Mac or Windows browser tries it as ::1 first, where another program may answer."""
    from ap_coder.ops.offline import dashboard_address

    address = dashboard_address()
    shown = "127.0.0.1" if address in ("", "0.0.0.0", "::", "localhost") else address
    return f"http://{f'[{shown}]' if ':' in shown else shown}:{port}"


def open_running(port: int) -> int:
    url = dashboard_url(port)
    say(f"AP Coder is already running: opening {url} in your browser.")
    say("Nothing new was started. This window can be closed; the AP Coder window already open runs it.")
    open_browser(url)
    return 0


SHARED_LAPTOP = -1  # team_server_instead's "set up, then start share instead of serve" (B-2353, D-246)


def team_server_instead(rest: list[str], set_up: bool = False) -> int | None:
    """The data folder is one a server-mode AP Coder serves with sign-in, or was set up to serve
    (``ap_coder/ops/safety.py:team_server``: it answers now, over HTTPS or HTTP; or, stopped, its database has sign-in
    accounts or its server.json is there): this start never opens it in laptop mode, with no sign-in (D-211). Running:
    the team's address is opened in the browser, whatever this start's own mode. Stopped: said, with how to start it,
    unless the start asks for laptop mode again by name (``--without-sign-in``, which ``serve`` is given and warns
    of). Returns the exit code, or None when this start goes on (a laptop's own data; the server's own start).
    ``set_up``: on a laptop shared with ``share`` (stopped, no service installed) it returns ``SHARED_LAPTOP``: this
    folder is set up all the same (an update unzipped there), and the start then runs ``share`` instead of ``serve``
    (:func:`start_share`, D-246): with sign-in, as before."""
    from ap_coder.ops.safety import WITHOUT_SIGN_IN, team_server

    team = team_server(paths.private_dir(), paths.default_db_path())
    if team is None or (server_mode() and not team.running):
        return None
    why, to_do = team.refusal(WITHOUT_SIGN_IN in rest)
    if not why:
        return None
    if not team.running and set_up and not team.service:
        return SHARED_LAPTOP
    if not team.running:
        again = "APProcessor.bat" if WINDOWS else "./APProcessor.command"
        return failed(SetupError(why, f"{to_do} (or {again} {WITHOUT_SIGN_IN})."))
    say(why)
    if WITHOUT_SIGN_IN in rest:
        say(f"{to_do}.")
    say(f"Opening {team.address} in your browser. Nothing was started; this window can be closed.")
    open_browser(team.address)
    return 0


def started_with_share() -> int:
    """How a double-click on a laptop shared with ``share`` ends when ``share`` must not start either (its database
    can't be read: it would begin a new one): never here without sign-in (B-2353). The window stays open on it."""
    from ap_coder.ops.safety import team_server

    why, to_do = team_server(paths.private_dir(), paths.default_db_path()).refusal()
    say()
    line("ok", f"AP Coder is set up. {why}")
    say(f"  What to do: {to_do}.")
    keep_open()
    return 0


def share_command() -> list[str]:
    """``python -m ap_coder share``, unbuffered: its lines, and its questions (the first Admin's), show as they come."""
    return [sys.executable, "-u", "-m", "ap_coder", "share"]


def start_share() -> int:
    """How a double-click on a laptop shared with ``share`` ends, once this folder is set up (D-246): ``share`` runs
    in this window, with its own checks (it says what is missing, or serves with sign-in until the window is closed).
    Its output is shown as it comes and logged, as the dashboard's is, and the browser opens once it answers (its
    "AP Coder is running at" line) at the team's address (:func:`shared_here`), else at that line's. Returns share's
    exit code."""
    import codecs

    from ap_coder.ops.safety import team_server

    if team_server(paths.private_dir(), paths.default_db_path()).unreadable:
        return started_with_share()
    say()
    say("AP Coder on this laptop is shared with your team, with sign-in: starting it with python -m ap_coder share. "
        "Keep this window open while colleagues use it; closing it stops it.")  # fmt: skip
    try:
        proc = subprocess.Popen(share_command(), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=child_env())  # fmt: skip
    except OSError as exc:
        return failed(SetupError(f"AP Coder could not start ({exc}).", "Start AP Coder again; if it happens again, "
                                 f"run  python -m ap_coder share  {IN_TERMINAL}."))  # fmt: skip
    ready: list[str] = []
    up = threading.Event()

    def show_output() -> None:  # (as it comes, not by line: a question ends with no line end)
        assert proc.stdout is not None
        decode, pending = codecs.getincrementaldecoder("utf-8")("replace"), ""
        while chunk := proc.stdout.read1(4096):
            text = decode.decode(chunk).replace("\r\n", "\n")
            sys.stdout.write(text)
            sys.stdout.flush()
            *lines, pending = (pending + text).split("\n")
            for each in lines:
                log(each.rstrip("\r"))
                if READY in each and not up.is_set():
                    ready.append(each.split(READY, 1)[1].strip())
                    up.set()
        if pending:
            log(pending)

    shown = threading.Thread(target=show_output, daemon=True)
    shown.start()
    opened = False
    while True:
        try:
            while proc.poll() is None:
                if opened:
                    proc.wait()
                elif up.wait(0.5):
                    open_browser(shared_here() or ready[0])
                    opened = True
            break
        except KeyboardInterrupt:  # Ctrl+C reached share too: it ends once its server finished what is under way
            continue
    shown.join(timeout=5)
    if proc.returncode:
        say()
        line("fail", f"AP Coder was not shared (code {proc.returncode}): the lines above say why.")
        say("  What to do: do what they say, then double-click AP Coder again (docs/SERVER.md section 16 has every "
            f"step). The lines are also in {log_path()}.")  # fmt: skip
    return proc.returncode


def shared_here() -> str:
    """The team's address of this laptop's ``share`` once it serves, "" until then (or with no server.json): what
    colleagues open (``https://AP-LAPTOP:8501``, server.json's first allowed host or this computer's name), so the
    owner's browser, once it trusts the certificate (which names the laptop, not 127.0.0.1), no longer warns."""
    from ap_coder.ops import service
    from ap_coder.ops.safety import team_server

    data = paths.private_dir()
    try:
        found = service.dashboard_answer(data, service.settings(data), timeout=1.0)
    except service.SettingsError:
        return ""
    if not found or not found[1].get("server_mode"):
        return ""
    team = team_server(data, paths.default_db_path())  # (answering: Windows' service list is not asked)
    return team.address if team is not None else ""


# --- One start at a time ----------------------------------------------------------------------------------------

_held: list[Any] = []  # the open lock file: the lock lasts as long as this process


def take_lock() -> bool:
    """An exclusive lock on ``LOCK`` for this start (setup and the dashboard), released when this process ends.
    False when another start holds it. True also when no lock file can be made here (a read-only folder: then
    there is no .venv to set up either), or the folder's file system has no locks (a NAS or network volume)."""
    if _held:
        return True
    try:
        handle = open(LOCK, "a+b")  # kept open on purpose: the lock lasts as long as the file
    except OSError:
        return True
    try:
        if os.name == "nt":  # the operating system's own lock (not WINDOWS, which tests set to try either path)
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        return not upgrade.lock_busy(exc)
    _held.append(handle)
    note_holder(handle)
    return True


def note_holder(handle: Any) -> None:
    """The data folder this start serves, written into the lock file once it holds the lock, after its first byte
    (the one locked: on Windows no other process can read it) for a start that finds the lock held
    (``lock_holders_data``, B-2508). Never a reason to stop: a start that can't write it is waited for, as before."""
    try:
        handle.truncate(0)
    except Exception:  # noqa: BLE001 - kept short only; the newest line is the one read
        pass
    try:
        handle.write(b"\n" + str(paths.private_dir()).encode("utf-8") + b"\n")  # (opened to append: at the end)
        handle.flush()
    except Exception:  # noqa: BLE001 - never stops the start
        pass


def note_settled_data() -> None:
    """The data folder said again in the lock file once it is settled: a person's very first start took the lock before
    one was on record (B-4324). Added at the end (the newest line is the one read), never written over: the first phase
    holds the lock, and on Windows this second one can't write its first byte (B-4325)."""
    data = str(paths.private_dir())
    if lock_holders_data() == data:
        return
    try:
        with open(LOCK, "ab") as handle:
            handle.write(b"\n" + data.encode("utf-8") + b"\n")
    except (OSError, ValueError):  # (no lock file can be made here: ``take_lock``)
        pass


def lock_holders_data() -> str:
    """The data folder the start holding the lock serves, as it wrote it (``note_holder``): "" when not said (an
    older AP Coder's start, a lock file that can't be read)."""
    try:
        with open(LOCK, "rb", buffering=0) as f:
            f.seek(1)  # (past the locked byte)
            lines = f.readall().decode("utf-8").splitlines()
    except (OSError, ValueError):
        return ""
    return next((line for line in reversed(lines) if line.strip()), "")


def release_lock() -> None:
    while _held:
        handle = _held.pop()
        try:
            handle.truncate(0)  # no holder said once it lets go (B-2508)
        except Exception:  # noqa: BLE001 - never stops the start
            pass
        handle.close()  # closing the file releases the lock (msvcrt and flock alike)


def wait_for_other(argv: list[str], timeout: float = WAIT_FOR_OTHER, every: float = 2.0,
                   shared: bool = False) -> int | None:  # fmt: skip
    """Another start holds the lock (a first setup, or the running dashboard): wait for its dashboard and open
    it. None when that start ended without one: this start then holds the lock and carries on. ``shared``: a laptop
    shared with ``share``, which the other start runs once it is set up (D-246): opened once it serves."""
    port = running_dashboard(argv, load_state())
    if port:
        return open_running(port)
    theirs = other_users_dashboard(argv, load_state())
    if theirs:
        return failed(someone_elses(theirs))
    blocked = stop_older(argv)
    if blocked is not None:
        return blocked
    if take_lock():
        return None
    beside = open_elsewhere(argv, load_state())
    if beside:
        return failed(beside)
    say("AP Coder is being set up or started in another window: waiting for it to open the dashboard...")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(every)
        port = running_dashboard(argv, load_state())
        if port:
            return open_running(port)
        address = shared_here() if shared else ""
        if address:
            say(f"AP Coder is shared from this computer already: opening {address} in your browser.")
            say("Nothing new was started. This window can be closed; the AP Coder window already open runs it.")
            open_browser(address)
            return 0
        theirs = other_users_dashboard(argv, load_state())
        if theirs:
            return failed(someone_elses(theirs))
        beside = open_elsewhere(argv, load_state())
        if beside:
            return failed(beside)
        if take_lock():
            return None
    say("The other AP Coder window has not opened the dashboard yet: look at that window, or close it and start "
        "AP Coder again.")  # fmt: skip
    return 1


def older_still_running(port: int | None) -> SetupError:
    """What ``running.take_over``'s "blocked" says: an older server on ``port``, or (None) an older watch or
    read-pages."""
    what = f"port {port}" if port else "python -m ap_coder watch or read-pages"
    return SetupError(f"An older AP Coder is still running ({what}): two versions never use the same data at once.",
                      "Close the old AP Coder window, then start again.")  # fmt: skip


def stop_older(argv: list[str], wait: float = 30.0) -> int | None:
    """The start holding this folder's lock serves an older AP Coder (this folder unzipped over while it ran: its
    dashboard is never this version's, so waiting for one would last half an hour): it is stopped like any older one,
    and its start then ends, freeing the lock. Returns an exit code when this start must stop, else None."""
    ident = identity()
    version, build = ident["version"], ident["code"]
    ports = candidate_ports(argv, load_state())
    if not any(running.judge(s, ROOT, version, build) == "older" for s in running.find(ports, paths.private_dir())):
        return None
    verdict, port = running.take_over(ROOT, version, ports, paths.private_dir(), say, build=build)
    if verdict == "blocked":
        return failed(older_still_running(port))
    if verdict == "other":
        return failed(someone_elses(port))
    if verdict in ("open", "newer"):
        return open_running(port)
    deadline = time.monotonic() + wait  # its start ends once its dashboard stopped
    while not take_lock() and time.monotonic() < deadline:
        time.sleep(0.5)
    return None


def free_port(start: int = DEFAULT_PORT) -> int:
    """The first port from ``start`` the dashboard can listen on and nothing answers on yet
    (``ap_coder/ops/offline.py:free_port``, which ``python -m ap_coder serve`` uses too)."""
    from ap_coder.ops.offline import dashboard_address
    from ap_coder.ops.offline import free_port as first_free

    return first_free(start, dashboard_address(), windows=WINDOWS, answers=running.listening)


def open_browser(url: str) -> None:
    """``url`` in the browser, unless BROWSER=none or there is no desktop here (``offline.browser_wanted``)."""
    if not browser_wanted():
        if (os.environ.get("BROWSER") or "").strip().lower() != "none":
            say(f"No desktop on this computer, so no browser was opened: open {url} in a browser here.")
        return
    import webbrowser

    try:
        opened = webbrowser.open(url)
    except Exception:  # noqa: BLE001 - no browser here: the address is said instead
        opened = False
    if not opened:
        say(f"Could not open a web browser here: open {url} in your browser yourself.")


# --- Start --------------------------------------------------------------------------------------------------------


def without_port(rest: list[str]) -> list[str]:
    out, skip = [], False
    for i, arg in enumerate(rest):
        if skip:
            skip = False
        elif arg == "--port" and i + 1 < len(rest):
            skip = True
        elif not arg.startswith("--port="):
            out.append(arg)
    return out


def server_command(port: int, rest: list[str]) -> list[str]:
    """AP Coder's server on ``port``, with the options given (e.g. ``--address``); the launcher opens the browser."""
    return [sys.executable, "-m", "ap_coder", "serve", "--port", str(port), "--no-browser", *without_port(rest)]


def start_dashboard(rest: list[str], state: dict) -> int:
    """Start the server on the port asked for, else the first free one from 8501 (recorded, so the next
    double-click finds this one running); its output is shown as it comes, and the browser opens once it is up
    (its "AP Coder is running at" line, or an answer on /healthz). Returns when it stops."""
    refused = team_server_instead(rest)  # (also asked first of all by a double-click: here for the installer's start)
    if refused is not None:
        return refused
    port = requested_port(rest) or free_port()
    if port != DEFAULT_PORT and not requested_port(rest):
        say(f"Port {DEFAULT_PORT} is in use by another program: AP Coder uses port {port} ({dashboard_url(port)}).")
    state["port"] = port
    save_state(state)
    running.clear_takeover()
    if demo_start():
        what = "AP Coder on your own invoices" if own_invoices() else "the demo"
        say(f"Starting {what}: it opens in your browser. Keep this window open while you use it; close it to stop.")
        guide = "PILOT.md" if own_invoices() else "DEMO_RUN_SHEET.md"
        sheet = f"docs\\{guide}" if WINDOWS else f"docs/{guide}"
        say(f"What to click then: {sheet}. If no browser opens, type the address below into one.")
    else:
        say("Starting AP Coder: it opens in your browser. Keep this window open while you use it; close it to stop.")
    try:
        proc = subprocess.Popen(server_command(port, rest), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding="utf-8", errors="replace", bufsize=1, env=child_env())  # fmt: skip
    except OSError as exc:
        return failed(SetupError(f"AP Coder could not start ({exc}).", "Start AP Coder again; if it happens again, "
                                 f"run  python -m ap_coder doctor  {IN_TERMINAL}."))  # fmt: skip
    ready = threading.Event()

    def show_output() -> None:
        assert proc.stdout is not None
        for text in proc.stdout:
            if not text.startswith(SERVER_SAYS_AGAIN):  # (said once already, without "Ctrl+C")
                sys.stdout.write(text)
                sys.stdout.flush()
            log(text)
            if READY in text:
                ready.set()

    shown = threading.Thread(target=show_output, daemon=True)
    shown.start()
    opened = False
    try:
        while proc.poll() is None:
            if opened:
                proc.wait()
            elif ready.wait(0.5) or running.health(port, timeout=1.0):
                open_browser(dashboard_url(port))
                opened = True
        shown.join(timeout=5)
        if running.taken_over(port):  # a newer AP Coder (or this folder unzipped over) stopped it to take over
            say()
            say(TOOK_OVER)
            return TOOK_OVER_CODE
        if proc.returncode:  # (the window closed: nothing is left to read this)
            say()
            line("fail", f"AP Coder stopped on its own (code {proc.returncode}); the lines above may say why.")
            again = launcher_name() if demo_start() else "AP Coder"
            say(f"  What to do: double-click {again} again. If it happens again, use Help → Report a problem, and "
                f"send IT the log {log_path()}.")  # fmt: skip
        return proc.returncode
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        return 0


def update_line(previous: dict, ident: dict) -> str:
    """What changed since this folder was last set up: "Updated AP Coder from X to Y"; "Replaced AP Coder X with an
    older build, Y" (an older ZIP or bundle unzipped over a newer one: it starts, and the self-check runs, B-553); or,
    when nothing names the two (a folder copied by hand), that its files changed."""
    exact = paths.describe(previous) == paths.describe(ident)  # the same version, rebuilt the same day
    old, new = paths.describe(previous, exact), paths.describe(ident, exact)
    if old == new:
        return "AP Coder's files in this folder changed since it was last set up: checking it again."
    if paths.compare(previous, ident) == "newer":
        return f"Replaced AP Coder {old} with an older build, {new}."
    return f"Updated AP Coder from {old} to {new}."


TOOK_OVER = "A newer AP Coder took over; you can close this window."
TOOK_OVER_CODE = 75  # the second phase tells the first (which holds the lock) to free it, then keep the window open


def keep_open() -> None:
    """Leave the window open on its last line (a double-clicked APProcessor.bat closes its window as soon as it ends,
    with nothing said): until Enter, unless AP_NO_PAUSE=1 or nobody is at the window."""
    if os.environ.get("AP_NO_PAUSE") or not (getattr(sys.stdin, "isatty", lambda: False)()):
        return
    try:
        input("Press Enter to close. ")
    except (EOFError, OSError, KeyboardInterrupt):
        pass


def installed_already(args: argparse.Namespace, rest: list[str]) -> int | None:
    """The first phase, before anything is set up: another AP Coder installed on this computer (the current install,
    read from its folder, D-231). A newer one: this older folder sets up and starts nothing, and says to use the newer
    one's shortcut, opening it when it runs; a database a newer AP Coder made stops it too. An older one: asked first
    whether to update it (:func:`update_wanted`); No changes nothing. Returns the exit code, or None to go on."""
    newer = upgrade.newer_install(ROOT)
    if newer is not None:
        upgrade.remember([ROOT])  # (an older bundle unzipped again: on record, so the newest cleans it up)
        use = f"double-click {launcher_name()} in that folder" if demo_start() else "use its shortcut"
        say(f"AP Coder {paths.describe(newer)} is installed in {newer['folder']}: {use}. Nothing was set up or started "
            "here.")  # fmt: skip
        port = running_dashboard(rest, load_state(), verdict="newer")
        if port is not None:
            return open_running(port)
        keep_open()
        return 0
    ident = identity()
    too_new = database_too_new(paths.private_dir(), ident["version"], early=True)
    if too_new is not None:
        return failed(too_new)
    older = upgrade.older_install(ROOT)
    if older is None or update_wanted(args, older, ident):
        return None
    say(f"Nothing was changed: AP Coder {paths.describe(older)} in {older['folder']} stays as it is, and its "
        "shortcut still opens it.")  # fmt: skip
    return 0


def update_wanted(args: argparse.Namespace, older: dict, ident: dict) -> bool:
    """Whether this newer AP Coder takes over from ``older``, the one installed in another folder (it stops it if it
    runs, records itself as the current install, points the shortcut here and later cleans the older one up): asked
    in the window, Enter for yes. Not asked (yes, as before) with --yes, AP_NO_PAUSE=1 or nobody at the window (CI,
    the installer's flags), nor for a demo, which takes nothing over (B-1510)."""
    if args.yes or os.environ.get("AP_NO_PAUSE") or demo_start() or not getattr(sys.stdin, "isatty", lambda: False)():
        return True
    if paths.same_folder(os.environ.get(releases.UPDATE_FROM_ENV), older["folder"]):  # (asked there already: D-247)
        return True
    exact = paths.describe(older) == paths.describe(ident)  # (the same version, rebuilt the same day)
    question = (f"AP Coder {paths.describe(older, exact)} is installed in {older['folder']}. Update it to "
                f"{paths.describe(ident, exact)}? Your invoices and settings are kept (a backup is made first). "
                "[Y/n] ")  # fmt: skip
    try:
        answer = input(question)
    except EOFError:  # (nobody to answer after all: as with no terminal)
        answer = ""
    log(f"{question}{answer}")
    return not answer.strip().lower().startswith("n")


def previous_install(state: dict, ident: dict, legacy: list[str]) -> dict | None:
    """The AP Coder this start updates (None when it is no update): this folder's own, when its version or packages
    changed since .venv was set up here (unzipped over it); else, in a new folder, the newest older install."""
    if state.get("fingerprint"):
        same = (state["fingerprint"] == ident["fingerprint"] and state.get("version", ident["version"]) ==
                ident["version"] and state.get("build", ident["build"]) == ident["build"])  # fmt: skip
        if same:
            return None
        return {
            "version": state.get("version") or registered_version(),
            "build": state.get("build", ""),
            "commit": state.get("commit", ""),
        }
    older = [i for i in upgrade.previous_versions(ROOT, legacy) if paths.is_older(i, ident)]
    if older:
        return older[-1]
    # Unzipped over an AP Coder from before this launcher (its install.bat, or by hand): only its .venv says which.
    registered = registered_version()
    if registered and paths.version_key(registered) < paths.version_key(ident["version"]):
        return {"version": registered, "build": ""}
    return None


def registered_version() -> str:
    """The version .venv registered for ap_coder when it was installed (an AP Coder 0.1 launcher kept no other)."""
    try:
        return importlib.metadata.version("ap-coder")
    except Exception:  # noqa: BLE001 - only for the message
        return ""


def legacy_folders() -> list[str]:
    """Older installs that kept no record (AP Coder 0.1): its desktop shortcut's folder, a stopped old dashboard's, and
    the older ones next to this folder (closed before the update)."""
    return [str(f) for f in [old_shortcut_folder(), *running.stopped, *upgrade.nearby_installs(ROOT)] if f]


def older_installs(ident: dict, legacy: list[str]) -> list[Path]:
    """Every other install this one replaces (on record, or AP Coder 0.1's): only one certainly older than this one, or
    another copy of this very build; never one that is newer or whose build can't be ordered with this one (B-551).
    None for a demo (``demo_start``): the install on record is the pilot tester's own."""
    if demo_start():
        return []
    folders = [Path(e["folder"]) for e in paths.installs() if not paths.same_folder(e["folder"], ROOT)]
    folders += upgrade.legacy_installs(ROOT, legacy)
    found: list[Path] = []
    for folder in folders:
        if any(paths.same_folder(folder, f) for f in found):
            continue
        if upgrade.is_install(folder) and not upgrade.replaced_by(folder, ident):
            continue
        found.append(folder)
    return found


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def settle_and_check(
    args: argparse.Namespace,
    state: dict,
    ident: dict,
    first: bool,
    previous: dict | None,
    legacy: list[str],
    packages: tuple[str, str, bool],
    step: Step,
) -> list[tuple[str, str]] | int:
    """Everything after the packages: the data folder and settings, the OCR models, the record of installs, the
    readiness lines, the self-check and the clean-up of older installs. Returns the readiness lines, or the exit code
    of a step that stops the start. ``step`` says what it is doing, for the heartbeat."""
    level, summary, installed = packages
    step.now = "checking the packages and the data folder"
    if str(ROOT) not in sys.path:  # ap_coder itself, even when it was only just installed
        sys.path.insert(0, str(ROOT))
    try:
        data = ensure_data_folder()
    except upgrade.DataMoveError as exc:  # never started on half the data: the next start finishes the move
        save_state(state)
        return failed(SetupError(str(exc), exc.hint))
    note_settled_data()
    notes = settle_settings(data, ident["version"])
    # an update by hand backs up too; never server-update's set-up (it makes its own backup)
    by_hand = previous is not None and not (server_mode() or (args.no_start and not args.shared))
    too_new = database_too_new(data, ident["version"]) or backup_before_update(by_hand)
    if too_new:
        save_state(state)
        return failed(too_new)
    step.now = "getting the OCR models"
    ensure_models(first, state)
    paths.record_install(ident)
    upgrade.write_marker(ROOT, ident)
    hid = not (server_mode() or demo_start()) and label_notes()
    shortcut = ensure_shortcut()
    step.now = "checking the setup" if demo_start() else "checking LM Studio and the setup"
    lines = readiness((level, summary), state, force=args.check) + notes + sync_notes(data)
    if hid and (previous or not first):  # (not on a new computer's first start: that folder was never seen)
        lines.append(("info", "AP Coder's own notes and logs are now in a hidden folder, so your user folder no longer "
                              f"shows them. Your data is where it was, in {data}: nothing was moved."))  # fmt: skip
    if shortcut:
        lines.append(("ok" if shortcut.startswith("Desktop") else "warn", shortcut))
    old = older_installs(ident, legacy)
    unchecked = bool(old) and not state.get("self_check")  # (set up by --installer: checked before the clean-up)
    if first or installed or args.check or previous or unchecked:
        step.now = "the self-check, reading the sample invoices"
        ok, result = self_check()
        state["self_check"] = {"ok": ok, "at": time.strftime("%Y-%m-%d %H:%M"), "result": result}
        lines.append(("ok" if ok else "fail", result))
        if not ok:
            lines.append(("info", f"AP Coder still starts. The details are in {log_path()}: send it with Help → "
                                  "Report a problem in AP Coder."))  # fmt: skip
    elif state.get("self_check"):
        last = state["self_check"]
        word = "OK" if last.get("ok") else "FAILED"
        lines.append(("ok" if last.get("ok") else "warn",
                      f"Self-check {word} at setup ({last.get('at', '?')})"))  # fmt: skip
    if old and server_mode():  # the company server: `server-update --back` goes back to the previous folder (D-100)
        kept = ", ".join(str(f) for f in old)
        lines.append(
            ("info", f"The previous AP Coder is kept in {kept} (the server keeps it for server-update --back)")
        )
    elif old and (state.get("self_check") or {}).get("ok"):
        step.now = "cleaning up the older AP Coder"
        say("Cleaning up the older AP Coder:")
        freed = upgrade.clean_up(ROOT, data, old, say)
        if freed:
            lines.append(("ok", f"Cleaned up the older AP Coder: {upgrade.shown_size(freed)} freed"))
        lines += retire_settings(data, ident["version"])  # (a settings file it moved in)
    elif old:
        kept = ", ".join(str(f) for f in old)
        lines.append(("warn", f"The older AP Coder is kept in {kept} until the self-check passes"))
    state.update(
        setup_done=True,
        fingerprint=ident["fingerprint"],
        version=ident["version"],
        build=ident["build"],
        commit=ident["commit"],
    )
    return lines


def label_notes() -> bool:
    """This user's notes folder labelled and hidden (``paths.label_notes_folder``): True when it was hidden now. A
    courtesy: a failure is logged and never stops the start."""
    try:
        return paths.label_notes_folder()
    except Exception as exc:  # noqa: BLE001 - the folder is only not hidden: the start goes on as before
        log(f"Labelling AP Coder's notes folder failed: {exc!r}")
        return False


def run(args: argparse.Namespace, rest: list[str]) -> int:
    state = load_state()
    ident = identity()
    first = args.venv in ("created", "recreated") or not state.get("setup_done")
    if args.venv in (None, "reused") and (first or state.get("fingerprint") != ident["fingerprint"]):
        detail(f"Python {sys.version.split()[0]} found: using AP Coder's setup in this folder")
    unblock_launchers()
    blocker = cannot_set_up()  # before anything running is stopped: a copy that can't start leaves it alone (B-242)
    if blocker is not None:
        if running.find(candidate_ports(rest, state), paths.private_dir()):
            blocker = SetupError(f"{blocker} The AP Coder already open was left running.", blocker.hint)
        return failed(blocker)

    # An AP Coder already running: this one opened; an older one (or another folder's) stopped first.
    # (a set-up that starts nothing, --no-start, leaves an AP Coder of another folder serving: server-update, B-1944)
    verdict, port = running.take_over(ROOT, ident["version"], candidate_ports(rest, state), paths.private_dir(), say,
                                      build=ident["code"], here_only=args.no_start)  # fmt: skip
    if verdict == "other":  # another computer account's: never opened under their name, nor stopped under them
        return failed(someone_elses(port))
    if verdict == "open":
        return open_running(port)
    if verdict == "newer":
        say("A newer AP Coder is already running: opening it (this older version starts nothing).")
        return open_running(port)
    if verdict == "blocked":
        return failed(older_still_running(port))

    legacy = legacy_folders()  # (before the shortcut is pointed here: an AP Coder 0.1 shortcut names its folder)
    previous = previous_install(state, ident, legacy)
    upgrade.remember(upgrade.legacy_installs(ROOT, legacy))  # (what found them changes below: kept on record)
    if previous:
        detail(update_line(previous, ident))
    removed, freed = upgrade.prune_stale(ROOT)
    if removed:
        say(f"Removed {plural(len(removed), 'file')} the older version left in this folder "
            f"({upgrade.shown_size(freed)}).")  # fmt: skip
    try:
        level, packages, installed = ensure_packages(state)
    except SetupError as exc:
        save_state(state)
        return failed(exc)
    step = Step()
    with heartbeat(step):
        lines = settle_and_check(args, state, ident, first, previous, legacy, (level, packages, installed), step)
    if isinstance(lines, int):
        return lines
    save_state(state)
    print_summary(lines)
    if args.no_start:
        return 0
    older_folder_setup(args)
    return start_dashboard(rest, state)


def older_folder_setup(args: argparse.Namespace) -> None:
    """A data folder an earlier AP Coder made, set up the department's way once, before the server starts (D-232,
    ``web.core.older_folder_start``): one with only the demo invoices, or none, at once, said in one line; one with
    invoices of its own only once asked in the window (Enter for yes). Not asked with --yes, AP_NO_PAUSE=1 or nobody
    at the window (CI): the queue's card asks, as before. Never the company server's, nor a demo's (scripts/demo.bat).
    A failure is logged, said in one line and never stops the start."""
    database = paths.env_path("AP_DB_PATH") or paths.default_db_path()
    if server_mode() or demo_start() or not database.is_file():
        return
    asked = not (args.yes or os.environ.get("AP_NO_PAUSE") or not getattr(sys.stdin, "isatty", lambda: False)())
    try:
        from ap_coder.web.core import older_folder_start

        said = older_folder_start(database, yes_answered if asked else None)
    except Exception as exc:  # noqa: BLE001 - the dashboard still starts: its queue's card asks instead
        log(f"Setting up the older data folder failed: {exc!r}")
        say("The set-up for JD Edwards keying could not be done, so AP Coder starts as it was. It is tried again "
            "at the next start (the card on To review, if it shows, does it too). The details are in "
            f"{log_path()}.")  # fmt: skip
        return
    if said:
        say(said)


UPDATE_CHECK_ENV = "AP_UPDATE_CHECK"  # 0 (or false / no / off): never ask GitHub for a newer AP Coder (D-247)


def update_check_wanted(args: argparse.Namespace) -> bool:
    """Whether this start asks GitHub for a newer tested AP Coder (D-247): only AP Coder from GitHub's ZIP or a
    checkout (:func:`plain_download`: never the offline bundle, never with AP_ALLOW_INTERNET=0), only a start that
    starts it (not --no-start: the server's own set-ups; a laptop shared with ``share`` starts share), never on the
    company server, for a demo, or in the new folder an update just made; never with --no-update or
    AP_UPDATE_CHECK=0."""
    off = (os.environ.get(UPDATE_CHECK_ENV) or "").strip().lower() in ("0", "false", "no", "off")
    set_up_only = args.no_start and not args.shared
    return not (args.no_update or off or set_up_only or os.environ.get(releases.UPDATE_FROM_ENV) or server_mode()
                or demo_start()) and plain_download()  # fmt: skip


def offer_update(args: argparse.Namespace, argv: list[str]) -> int | None:
    """A newer tested AP Coder on GitHub (``scripts/releases.py``, D-247): said, with what is new, and asked about
    ("Update now? [Y/n]"; --yes takes it, nobody at the window leaves it). Yes: downloaded, checked, unzipped beside
    this folder, and its own launcher started, which takes over (:func:`handover`). No: this version starts, and that
    release is not asked about again (``--update`` asks again), nor GitHub asked again that day (``update_asked``: a
    build is released at each merge). GitHub not answering, or a release that is not right:
    said, and this version starts. Returns the exit code once handed over, else None."""
    if not update_check_wanted(args):
        return None
    today = time.strftime("%Y-%m-%d")
    if paths.read_user_settings().get("update_asked") == today and not args.update:
        return None  # said no today: a build is released at each merge, so it is asked about once a day at most
    try:
        release = releases.newest()
    except Exception as exc:  # noqa: BLE001 - any failure: said in one line, the details in the log
        log(f"The check for a newer AP Coder failed: {exc!r}")
        say("Couldn't check for a newer version of AP Coder; starting this one.")
        return None
    if release is None or not releases.is_newer(release, identity()):
        return None
    if paths.read_user_settings().get("update_skipped") == release.tag and not args.update:
        again = (r"open scripts\terminal.bat in AP Coder's folder and type APProcessor.bat --update" if WINDOWS else
                 "in Terminal, in AP Coder's folder, type ./APProcessor.command --update")  # fmt: skip
        say(f"AP Coder {release.shown()} is available (you said no to it). To be asked again now: {again} (a newer "
            "one is asked about by itself).")  # fmt: skip
        return None
    say()
    say(f"A newer AP Coder is available: {release.shown()}. What's new:")
    for change in release.whats_new():
        say(f"  {change}")
    if not args.yes:
        if os.environ.get("AP_NO_PAUSE") or not getattr(sys.stdin, "isatty", lambda: False)():
            say("It was not installed: nobody is at this window to say yes. Starting this version.")
            return None
        if not yes_answered("Update now? Your invoices and settings are kept (a backup is made first). [Y/n] "):
            paths.write_user_settings(update_skipped=release.tag, update_asked=today)
            say("Starting this version. You are not asked about this one again, nor about a newer one before "
                "tomorrow.")  # fmt: skip
            return None
    try:
        folder = releases.take(release, ROOT, paths.private_dir(), say)
    except releases.UpdateError as exc:
        say()
        line("fail", f"The update was not installed: {exc}.")
        say("  Starting this version; the next start asks again.")
        return None
    say(f"AP Coder {release.shown()} is in {folder}: starting it. It takes over from this one.")
    return handover(folder, argv)


def handover(folder: Path, argv: list[str]) -> int:
    """The new folder's own launcher, in this window, as a double-click on its APProcessor runs it: it backs the
    database up, records itself, points the shortcut at itself and cleans this folder up once its self-check passed.
    This start lets go of its lock first, and the new one is told this folder said yes already
    (``releases.UPDATE_FROM_ENV``). 0 whatever it ended with: its own window said why, and paused."""
    release_lock()
    env = {name: value for name, value in os.environ.items() if name != LOCK_HELD_ENV}
    env[releases.UPDATE_FROM_ENV] = str(ROOT)
    try:
        subprocess.call(releases.handover_command(folder, argv), cwd=folder, env=env)
    except OSError as exc:
        return failed(SetupError(f"The new AP Coder in {folder} could not be started ({exc}).",
                                 f"Double-click APProcessor in {folder}."))  # fmt: skip
    except KeyboardInterrupt:
        pass
    return 0


def yes_answered(question: str) -> bool:
    """``question`` asked in the window: Enter (or anything but no) is yes."""
    try:
        answer = input(question)
    except EOFError:  # (nobody to answer after all)
        answer = ""
    log(f"{question}{answer}")
    return not answer.strip().lower().startswith("n")


def parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        prog="APProcessor.bat" if WINDOWS else "./APProcessor.command",
        description="Set up what is missing, check it, and start AP Coder.",
        epilog="The installer's own options (with --installer): --yes, --no-update, --skip-tests, --full-tests, "
        "--no-start, --fresh-start, --data-dir PATH, --no-shortcut, --reinstall.",
    )
    parser.add_argument("--installer", action="store_true", help="the installer's questions too")
    parser.add_argument("--yes", action="store_true", help="no questions (automated runs); a newer tested AP Coder "
                        "from GitHub is taken without asking: add --no-update to leave it")  # fmt: skip
    parser.add_argument("--check", action="store_true", help="run the self-check again")
    parser.add_argument("--no-start", action="store_true", help="set up and check, but don't start the dashboard")
    parser.add_argument("--no-update", action="store_true", help="don't ask GitHub for a newer AP Coder this time")
    parser.add_argument("--update", action="store_true", help="ask about the newest AP Coder, even one said no to")
    parser.add_argument("--venv", help=argparse.SUPPRESS)  # what the first phase did with .venv
    parser.add_argument("--venv-ok", action="store_true", help=argparse.SUPPRESS)  # the double-click's quick check
    parser.set_defaults(shared=False)  # (set by _main: a laptop shared with share, which starts share)
    return parser.parse_known_args(argv)


def say_demo_setup() -> None:
    """The live demo's first start, or one after a setup that was cut short: what happens, how long, what to do."""
    gets = "It downloads about 230 MB, once, and this usually takes" if pip_source() == [] else "This usually takes"
    say(f"First start on this computer: the demo sets itself up. {gets} 2 to 10 minutes. Later starts take seconds.")
    say("What to do: nothing. Leave this window open: your browser opens by itself when the demo is ready. If this "
        f"window is closed too soon, double-click {launcher_name()} again.")  # fmt: skip


ZIP_VIEW = re.compile(r"Temp\d+_.+\.zip", re.IGNORECASE)  # where Explorer unpacks a ZIP opened without Extract All


def inside_zip_view() -> bool:
    """Started from Explorer's view of the ZIP: Windows unpacked it to a temporary folder (``%TEMP%\\Temp1_<name>.zip``)
    that it deletes later, with the .venv and the desktop shortcut pointing into it."""
    return WINDOWS and any(ZIP_VIEW.fullmatch(part) for part in ROOT.parts)


def main(argv: list[str] | None = None) -> int:
    try:
        code = _main(argv)
        if code == TOOK_OVER_CODE and os.environ.get(LOCK_HELD_ENV) == str(os.getpid()):  # the window's own process
            release_lock()  # (the newer AP Coder's start may be waiting for it)
            keep_open()
            return 0
        return code
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001 - said plainly, the details in the log
        return unexpected(exc)
    finally:
        close_log()


def _main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    setup_console()
    args, rest = parse(argv)  # first: what to do when another start holds the lock depends on it
    if args.venv_ok:  # APProcessor.bat / .command: may .venv be used as it is?
        return 0 if importlib.util.find_spec("pip") is not None and venv_fits() else 1
    if inside_zip_view():
        return failed(SetupError(f"AP Coder was started from inside its ZIP: Windows unpacked it to a temporary folder "
                                 f"({ROOT}) that it deletes later.", "Close this window, right-click the ZIP, choose "
                                 "Extract All (e.g. to C:\\APCoder), then double-click "
                                 f"{launcher_name()} in the extracted folder."))  # fmt: skip
    shared = False  # a laptop shared with share: set up, then share started (B-2353, D-246)
    if not args.no_start and not args.installer:  # (the installer: asked as it starts one)
        # Before anything is set up, or stopped to make way (D-211). In both phases: the first, in a new folder,
        # has no packages yet to read the accounts with.
        code = team_server_instead(rest, set_up=True)
        shared = code == SHARED_LAPTOP
        if shared:
            args.no_start = args.shared = True
        elif code is not None:
            return code
    if not os.environ.get(LOCK_HELD_ENV):  # (set: a parent start holds it, e.g. the first phase for the second)
        if not take_lock():  # another start is setting up or running AP Coder
            if args.installer:
                # The installer may reinstall packages into the .venv the running AP Coder uses: never under it.
                line("fail", "AP Coder is open (or being set up) in another window: close AP Coder first, then run "
                             f"{INSTALLER} again. Nothing was installed.")  # fmt: skip
                return 1
            code = wait_for_other(argv, shared=shared)
            if code is not None:
                return code
        os.environ[LOCK_HELD_ENV] = str(os.getpid())  # for what this start runs: never waits for itself
    if args.venv is None:  # the first phase: what is installed already decides, before anything is set up (D-231)
        code = installed_already(args, rest)
        if code is None:
            code = offer_update(args, argv)  # a newer tested AP Coder on GitHub, asked about (D-247)
        if code is not None:
            return code
        if demo_start() and not load_state().get("setup_done") and os.environ.get(LOCK_HELD_ENV) == str(os.getpid()):
            say_demo_setup()
    if not in_venv():
        return bootstrap(argv)
    if args.installer:
        import install

        forwarded = [a for a in argv if a != "--installer" and not a.startswith("--venv")]
        return install.main(forwarded, venv=args.venv)
    code = run(args, rest)
    return start_share() if shared and code == 0 else code


if __name__ == "__main__":
    sys.exit(main())
