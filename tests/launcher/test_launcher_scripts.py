"""The double-click files themselves: APProcessor.command must run under the bash 3.2 every Mac has as /bin/bash,
and the .bat files (APProcessor.bat, scripts\\terminal.bat) must survive whatever folder they are unzipped into
(spaces, parentheses, ``&``, accents). Neither can be run here on the real system, so their text is checked: every
bash-4-only form is refused, ``bash -n`` must parse each script, and every path a .bat expands is inside double
quotes."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SHELL_SCRIPTS = ["APProcessor.command"]
BAT_FILES = sorted(p.relative_to(ROOT).as_posix() for p in [*ROOT.glob("*.bat"), *ROOT.glob("scripts/*.bat")])

# Forms bash 3.2 (macOS's /bin/bash) does not have: each one is a syntax error or does something else there.
BASH4_ONLY = {
    r"\b(declare|local|typeset)\s+-[a-zA-Z]*[An]": "associative arrays / namerefs (declare -A, local -n)",
    r"\b(mapfile|readarray)\b": "mapfile / readarray",
    r"\$\{[^}]*(,,|\^\^)[^}]*\}|\$\{[A-Za-z_][A-Za-z0-9_]*[,^]\}": "case conversion ${var,,} / ${var^^}",
    r"\$\{[^}]*@[QEPAaKUuL]\}": "${var@Q} transformations",
    r"&>>": "&>> (append both streams)",
    r"\|&": "|& (pipe both streams)",
    r"\bcoproc\b": "coproc",
    r";;&|;&\s*$": "case fall-through ;;& / ;&",
    r"\bshopt\s+-s\s+(globstar|lastpipe)\b": "globstar / lastpipe",
    r"\$\{?(BASHPID|EPOCHSECONDS|EPOCHREALTIME)\b": "$BASHPID / $EPOCHSECONDS",
    r"\bwait\s+-n\b": "wait -n",
    r"\[\[\s+-v\s": "[[ -v var ]]",
    r"\bdeclare\s+-g\b": "declare -g",
    r"\bread\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*[iN]": "read -i / read -N",
    r"\{\d+\.\.\d+\.\.\d+\}|\{0\d+\.\.\d+\}": "brace steps / zero padding {1..9..2} {01..10}",
    r"\$\{[A-Za-z_][A-Za-z0-9_]*\[-\d+\]\}": "negative array index ${a[-1]}",
    r"\bexec\s+\{[A-Za-z_]+\}[<>]": "exec {fd}> (automatic file descriptors)",
    r"printf\s+['\"]?%\(": "printf %(...)T",
}


def _code_lines(text: str) -> list[tuple[int, str]]:
    """The lines of a shell script without their comments (a ``#`` that starts a word)."""
    out = []
    for number, raw in enumerate(text.splitlines(), 1):
        code = re.sub(r"(^|\s)#.*$", "", raw) if not raw.startswith("#!") else ""
        if code.strip():
            out.append((number, code))
    return out


def bash4_forms(text: str) -> list[str]:
    return [f"line {n}: {what}: {code.strip()}" for n, code in _code_lines(text)
            for pattern, what in BASH4_ONLY.items() if re.search(pattern, code)]  # fmt: skip


@pytest.mark.parametrize("name", SHELL_SCRIPTS)
def test_shell_scripts_use_nothing_bash_3_2_lacks(name):
    assert bash4_forms((ROOT / name).read_text(encoding="utf-8")) == []


def test_the_bash_4_check_catches_what_it_should():
    """The check itself: each form is caught, and APProcessor.command's own forms (all bash 3.2) are not."""
    caught = ["declare -A seen", "local -n ref=x", "mapfile -t lines < f", 'echo "${name,,}"', 'echo "${name^^}"',
              "cmd &>> log", "cmd |& tee", "coproc x { :; }", "shopt -s globstar", "echo $BASHPID", "wait -n",
              "[[ -v PY ]]", "read -r -i yes answer", "for i in {1..9..2}; do :; done", 'echo "${a[-1]}"',
              "exec {fd}>log", "printf '%(%F)T'"]  # fmt: skip
    for code in caught:
        assert bash4_forms(code), code
    fine = ['v="${1%%.*}"', "for minor in {15..40}; do", 'read -r -p "Press Enter. " _', "done < <(candidates)",
            'echo $((${1%%.*} * 100 + ${1#*.}))', 'local v i=0 major="${1%%.*}"',
            "# declare -A in a comment"]  # fmt: skip
    for code in fine:
        assert not bash4_forms(code), code


@pytest.mark.skipif(shutil.which("bash") is None, reason="no bash here")
@pytest.mark.skipif(os.name == "nt", reason="Windows' bash is WSL's stub; checked on Linux and macOS")
@pytest.mark.parametrize("name", SHELL_SCRIPTS)
def test_shell_scripts_parse(name):
    out = subprocess.run(["bash", "-n", str(ROOT / name)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr


def test_the_mac_desktop_launcher_is_bash_3_2_too():
    """The "AP Coder.command" the launcher writes on a Mac's desktop (scripts/launch.py, write_mac_launcher)."""
    text = (ROOT / "scripts" / "launch.py").read_text(encoding="utf-8")
    body = re.search(r"def write_mac_launcher.*?link\.write_text\((.*?)encoding=", text, re.S).group(1)
    assert "#!/bin/bash" in body and bash4_forms(body.replace("\\n", "\n")) == []


@pytest.mark.parametrize("name", SHELL_SCRIPTS)
def test_shell_scripts_have_unix_line_endings_and_a_bash_shebang(name):
    raw = (ROOT / name).read_bytes()
    assert b"\r" not in raw
    assert raw.startswith((b"#!/bin/bash\n", b"#!/usr/bin/env bash\n"))


# --- The .bat files ---------------------------------------------------------------------------------------------

# What expands to a path: the batch file's own folder, an argument, a for-loop variable, and the usual folders.
PATH_EXPANSION = re.compile(r"%~[a-z]*[0-9*]|%%~[a-z]*[A-Za-z]|%(CD|LOCALAPPDATA|ProgramFiles|USERPROFILE|TEMP|TMP|"
                            r"APPDATA|VIRTUAL_ENV|HOMEPATH)%", re.IGNORECASE)  # fmt: skip


def unquoted_paths(text: str) -> list[str]:
    """Lines where a path is expanded outside double quotes: there an ``&`` in the folder name ends the command and
    runs the rest as another one, a ``)`` ends the block it is in, and a space splits it in two."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or re.match(r"(?i)(rem\b|::|@?echo\s+off\b)", stripped):
            continue
        for match in PATH_EXPANSION.finditer(line):
            if line.count('"', 0, match.start()) % 2 == 0:
                found.append(f"line {number}: {stripped}")
    return found


@pytest.mark.parametrize("name", BAT_FILES)
def test_every_path_a_bat_file_expands_is_quoted(name):
    """Unzipped into ``C:\\Users\\José\\AP Coder (2) & co``, every line must still mean what it says."""
    assert unquoted_paths((ROOT / name).read_text(encoding="ascii")) == []


def test_the_quoting_check_catches_what_it_should():
    assert unquoted_paths("echo AP Coder could not open its own folder: %~dp0")
    assert unquoted_paths("cd %~dp0")
    assert unquoted_paths('for /d %%D in ("x") do call :try %%~D\\python.exe')
    assert not unquoted_paths('pushd "%~dp0" || goto :nofolder')
    assert not unquoted_paths('set "PATH=%~dp0.venv\\Scripts;%PATH%"')
    assert not unquoted_paths("rem pushd, not cd: %~dp0")


@pytest.mark.parametrize("name", BAT_FILES)
def test_bat_files_are_ascii_with_windows_line_endings(name):
    """cmd reads a .bat in the console's code page (an accent would be another letter) and needs CRLF: with LF only
    it misreads labels (``goto :fail`` lands in the wrong place). .gitattributes keeps them so in a ZIP download."""
    raw = (ROOT / name).read_bytes()
    raw.decode("ascii")
    assert raw.count(b"\n") == raw.count(b"\r\n") > 0


@pytest.mark.parametrize("name", BAT_FILES)
def test_bat_files_never_cd_without_d(name):
    """``cd`` alone does not change the drive (the bundle on D:, the prompt on C:): pushd, or cd /d."""
    text = (ROOT / name).read_text(encoding="ascii")
    lines = [line for line in text.splitlines() if not re.match(r"(?i)\s*rem\b", line)]
    assert not [line for line in lines if re.search(r"(?i)(^|[\s&|(])cd\s+(?!/d)", line)]


@pytest.mark.parametrize("name", BAT_FILES)
def test_bat_files_keep_their_settings_to_themselves(name):
    """A .bat run from an open command prompt must not leave its variables (PATH, AP_YES...) or folder behind:
    ``setlocal`` before the first ``set`` or ``pushd``; run twice, terminal.bat would otherwise put .venv on PATH twice
    in the prompt that ran it."""
    lines = [line.strip().lower() for line in (ROOT / name).read_text(encoding="ascii").splitlines()]
    code = [line for line in lines if line and not line.startswith(("rem ", "rem\t", "::")) and line != "rem"]
    changes = [i for i, line in enumerate(code) if re.match(r"(set|pushd)\b", line)]
    if changes:
        assert "setlocal" in code[: changes[0]], f"{name}: setlocal must come before {code[changes[0]]!r}"


# --- What the setup never installs (D-231) ----------------------------------------------------------------------


def test_the_setup_never_installs_lm_studio_or_its_models_and_python_only_when_there_is_none():
    """LM Studio and its models are the pilot tester's own (docs/LM_STUDIO.md): the double-click and the installer only
    ask whether a model is loaded, and download or install neither. The one install of another program is Python, by
    winget, from APProcessor.bat when no Python 3.11 or newer is found (asked first)."""
    files = ["APProcessor.bat", "APProcessor.command", "scripts/terminal.bat", "scripts/demo.bat"]
    scripts = ("launch", "install", "first_run", "fetch_models", "upgrade", "check_deps", "running")
    files += [f"scripts/{name}.py" for name in scripts]
    text = "\n".join((ROOT / f).read_text(encoding="utf-8") for f in files).lower()
    for sign in ("lms get", "lms load", "lms import", "lmstudio.ai", "elementlabs", "lm-studio", "brew install --cask"):
        assert sign not in text, sign
    bat = (ROOT / "APProcessor.bat").read_text(encoding="ascii")
    assert re.findall(r"winget install[^\r\n]*", text) == [
        "winget install -e --id python.python.3.12 --scope user --accept-package-agreements --accept-source-agreements"
    ]
    assert bat.index("if not defined PY call :findpython") < bat.index("if not defined PY if defined AP_ONLINE call "
                                                                       ":installpython")  # fmt: skip


# --- The demo launcher ---------------------------------------------------------------------------------------------


def test_the_demo_launcher_runs_ap_coder_on_a_data_folder_of_its_own():
    """scripts\\demo.bat (docs/DEMO_RUN_SHEET.md): the same AP Coder as APProcessor.bat, on APCoder-demo in the
    user's folder, so a demo or a rehearsal never mixes with the pilot tester's own invoices; in scripts\\, as the
    app folder's top holds one file to open per computer."""
    text = (ROOT / "scripts" / "demo.bat").read_text(encoding="ascii")
    assert 'set "AP_PRIVATE_DIR=%USERPROFILE%\\APCoder-demo"' in text
    assert 'call "%~dp0..\\APProcessor.bat" %*' in text


def test_a_demo_launcher_without_its_folder_says_so(tmp_path):
    """B-4320: double-clicked inside the ZIP, Windows unpacks demo.bat alone, and its window closed at once on cmd's own
    error. (demo.bat itself is run so on Windows by scripts/ci/demo_walk.py.)"""
    bat = (ROOT / "scripts" / "demo.bat").read_text(encoding="ascii")
    assert bat.index('if not exist "%~dp0..\\APProcessor.bat" goto :notunzipped') < bat.index("call ")
    assert "choose Extract All" in bat and "if not defined AP_NO_PAUSE pause" in bat
    if os.name == "nt":
        return
    alone = tmp_path / "scripts" / "demo.command"
    alone.parent.mkdir()
    shutil.copy2(ROOT / "scripts" / "demo.command", alone)
    env = os.environ | {"HOME": str(tmp_path), "AP_NO_PAUSE": "1"}
    done = subprocess.run([str(alone)], env=env, capture_output=True, text=True)
    assert done.returncode == 1 and "What to do: unzip AP Coder" in done.stdout and not done.stderr


def test_ones_own_invoices_are_tried_in_a_folder_that_is_neither_the_demos_nor_the_usual_one():
    """scripts\\my_invoices.bat (docs/PILOT.md, D-452): the demo's launcher, on APCoder-my-invoices, the folder the
    guide says to delete."""
    text = (ROOT / "scripts" / "demo.bat").read_text(encoding="ascii")
    own = 'if "%AP_MY_INVOICES%"=="1" set "AP_PRIVATE_DIR=%USERPROFILE%\\APCoder-my-invoices"'
    assert text.index('\\APCoder-demo"') < text.index(own) < text.index('call "%~dp0..\\APProcessor.bat"')
    mine = (ROOT / "scripts" / "my_invoices.bat").read_bytes()
    assert mine.count(b"\n") == mine.count(b"\r\n") and b"setlocal\r\n" in mine
    assert mine.index(b'set "AP_MY_INVOICES=1"') < mine.index(b'call "%~dp0demo.bat" %*')
    guide = (ROOT / "docs" / "PILOT.md").read_text(encoding="utf-8")
    assert "scripts\\my_invoices.bat" in guide and "delete the folder `APCoder-my-invoices`" in guide


def test_the_demo_keeps_its_own_copy_of_the_per_user_settings():
    """B-1505: the reviewer name saved in Settings during a demo went into ~/.ap_coder/settings.json and renamed the
    pilot tester's own AP Coder. The demo now starts from a copy of that file, kept beside it, and writes only the copy;
    the data folder APCoder-demo stays as the launcher creates it."""
    text = (ROOT / "scripts" / "demo.bat").read_text(encoding="ascii")
    copy = 'copy /y "%USERPROFILE%\\.ap_coder\\settings.json" "%USERPROFILE%\\.ap_coder\\demo_settings.json"'
    assert copy in text
    assert 'set "AP_USER_SETTINGS=%USERPROFILE%\\.ap_coder\\demo_settings.json"' in text
    assert text.index(copy) < text.index("AP_USER_SETTINGS=") < text.index('call "%~dp0..\\APProcessor.bat"')


def test_the_demo_data_folder_is_used_as_it_is_and_never_recorded(tmp_path, monkeypatch):
    """A data folder set by hand (the demo launcher's) is the one used, and the one recorded for the usual double-click
    stays as it was: after the demo, APProcessor.bat opens the pilot tester's own data again."""
    from tests.scripts import load_script

    upgrade = load_script("upgrade", "ap_script_upgrade_demo")
    settings = tmp_path / "settings.json"
    own = tmp_path / "APCoder"
    settings.write_text(f'{{"data_dir": "{own.as_posix()}"}}', encoding="utf-8")
    monkeypatch.setenv("AP_USER_SETTINGS", str(settings))
    monkeypatch.setenv("AP_PRIVATE_DIR", str(tmp_path / "APCoder-demo"))
    assert upgrade.settle_data_folder(tmp_path / "code", lambda line: None) == tmp_path / "APCoder-demo"
    assert settings.read_text(encoding="utf-8") == f'{{"data_dir": "{own.as_posix()}"}}'
