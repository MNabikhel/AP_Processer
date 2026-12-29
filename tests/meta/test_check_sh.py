"""scripts/check.sh, the one check of a checkout before it is handed back: it names scripts/check.py every file that
differs from main, committed or not, ends with what failed, and checks the same files once (D-454). Run here in a small
git repository of its own, with a stand-in for .venv's Python that records what check.py was asked, and one for uv."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="runs a bash script")

# .venv/bin/python: check.py writes its arguments to a file; check.py and ruff fail when asked to, and check.py writes
# to a file of the repository when named one.
PYTHON = """#!/bin/bash
if [ "$1" = scripts/check.py ]; then shift; printf '%s\\n' "$@" > "$ASKED"; echo "FAILED tests/x.py::test_y"
  [ -z "$WRITES_TO" ] || echo "w = 1" >> "$WRITES_TO"
  [ -z "$CHECK_FAILS" ] && echo "check: OK" && exit 0; echo "check: FAILED"; exit 1; fi
if [ "$2 $3" = "ruff check" ] && [ -n "$LINT_FAILS" ]; then echo "ap_coder/x.py:1:1: F401 unused"; exit 1; fi
exit 0
"""


def git(repo, *args: str) -> str:
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo,
                          capture_output=True, text=True, check=True)  # fmt: skip
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "check.sh", repo / "scripts" / "check.sh")
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").write_text(PYTHON, encoding="utf-8")
    (repo / ".venv" / "bin" / "python").chmod(0o755)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "uv").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    (tmp_path / "bin" / "uv").chmod(0o755)
    for name in ("pyproject.toml", "kept.py", "gone.py", "edited.py"):
        (repo / name).write_text("x = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "main")
    return repo


def run(repo, *args: str, **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    """check.sh run from another folder with no input: what it did, and what check.py was asked."""
    asked = repo.parent / "asked.txt"
    asked.unlink(missing_ok=True)
    keep = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    keep |= {"PATH": f"{repo.parent / 'bin'}{os.pathsep}{os.environ['PATH']}", "ASKED": str(asked), "CHECK_FAILS": "",
             "LINT_FAILS": "", "WRITES_TO": ""}  # fmt: skip
    done = subprocess.run(["bash", str(repo / "scripts" / "check.sh"), *args], cwd=repo.parent, env={**keep, **env},
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)  # fmt: skip
    return done, asked.read_text(encoding="utf-8").splitlines() if asked.is_file() else []


def test_every_file_that_differs_from_main_is_checked_committed_or_not(repo):
    git(repo, "switch", "-q", "-c", "work")
    (repo / "committed.py").write_text("y = 2\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "work")
    (repo / "gone.py").unlink()
    (repo / "edited.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "new.py").write_text("z = 3\n", encoding="utf-8")
    done, asked = run(repo)
    assert done.returncode == 0, done.stdout + done.stderr
    assert asked[:3] == ["--rules", "--since", git(repo, "rev-parse", "main")]
    assert sorted(asked[3:]) == ["committed.py", "edited.py", "gone.py", "new.py"]
    assert done.stdout.splitlines()[-1].startswith("scripts/check.sh: OK")


def test_what_failed_is_in_the_last_lines(repo):
    git(repo, "switch", "-q", "-c", "work")
    done, asked = run(repo, CHECK_FAILS="1", LINT_FAILS="1")
    assert done.returncode == 1
    last = done.stdout.splitlines()[-6:]
    assert "  ap_coder/x.py:1:1: F401 unused" in last and "  FAILED tests/x.py::test_y" in last
    assert last[-1].startswith("scripts/check.sh: FAILED")
    assert asked == ["--rules", "--since", git(repo, "rev-parse", "HEAD")]  # nothing differs: the rules still run


def test_files_that_passed_are_checked_again_only_when_something_changed(repo):
    """The Stop hook runs check.sh each time Claude stops: the same files are not checked twice in a day, a commit of
    them included; anything the tests could see differently is."""
    git(repo, "switch", "-q", "-c", "work")
    (repo / "edited.py").write_text("x = 2\n", encoding="utf-8")
    assert run(repo)[1][-1] == "edited.py"
    git(repo, "commit", "-q", "-am", "work")
    done, asked = run(repo)
    assert (done.returncode, asked) == (0, []) and done.stdout.splitlines()[-1].startswith("scripts/check.sh: OK")
    assert run(repo, "--again")[1][-1] == "edited.py"
    (repo / "edited.py").write_text("x = 3\n", encoding="utf-8")
    assert run(repo)[1] and not run(repo)[1]
    (repo / "new.py").write_text("z = 3\n", encoding="utf-8")
    assert run(repo)[1] and not run(repo)[1]
    git(repo, "add", "new.py")  # (rules that ask git which files it has see one more)
    assert run(repo)[1] and not run(repo)[1]
    (repo / ".venv" / "lib" / "python3.12" / "site-packages" / "playwright").mkdir(parents=True)
    assert run(repo)[1] and not run(repo)[1]
    assert run(repo, AP_MADE_UP_SETTING="1")[1]
    git(repo, "update-ref", "refs/heads/main", git(repo, "rev-parse", "work"))
    assert run(repo)[1]


def test_a_run_that_failed_or_whose_files_changed_meanwhile_is_not_remembered(repo):
    git(repo, "switch", "-q", "-c", "work")
    for asks in ({"CHECK_FAILS": "1"}, {"LINT_FAILS": "1"}, {"WRITES_TO": "kept.py"}):
        run(repo, **asks)
        assert run(repo)[1], asks
        (repo / ".venv" / "check-sh-passed").unlink()


def test_a_run_that_fails_forgets_that_the_same_files_passed_before(repo):
    """A test that fails only now and then: once it has been seen to fail, an earlier pass of the same files does not
    let the next stop through."""
    git(repo, "switch", "-q", "-c", "work")
    assert run(repo)[0].returncode == 0
    assert run(repo, "--again", CHECK_FAILS="1")[0].returncode == 1
    done, asked = run(repo, CHECK_FAILS="1")
    assert asked and done.returncode == 1


def test_where_uv_cannot_install_pip_does(repo):
    """A company's own package index may be known to pip only (pip.conf, PIP_INDEX_URL), which uv does not read
    (a private index)."""
    bin_ = repo.parent / "bin"
    said = repo.parent / "installed.txt"
    (bin_ / "uv").write_text("#!/bin/bash\necho no such index; exit 1\n", encoding="utf-8")
    shutil.move(repo / ".venv" / "bin" / "python", repo.parent / "made")
    (bin_ / "python3").write_text(
        f'#!/bin/bash\n[ "$1 $2" = "-m venv" ] && mkdir -p "$3/bin" && cp "{repo.parent / "made"}" "$3/bin/python"\n',
        encoding="utf-8",
    )
    (bin_ / "python3").chmod(0o755)
    made = (repo.parent / "made").read_text(encoding="utf-8")
    recorder = f'#!/bin/bash\n[ "$2" = pip ] && echo "$@" >> "{said}" && exit 0\n'
    (repo.parent / "made").write_text(made.replace("#!/bin/bash\n", recorder, 1), encoding="utf-8")
    done, asked = run(repo)
    assert done.returncode == 0 and asked, done.stdout + done.stderr
    assert ".[dev,parallel]" in said.read_text(encoding="utf-8")


def test_on_main_the_commits_not_pushed_yet_are_checked_and_a_stale_origin_main_is_passed_over(repo):
    first = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/main", first)
    (repo / "kept.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "not pushed")
    assert run(repo)[1] == ["--rules", "--since", first, "kept.py"]  # on main: since origin/main
    git(repo, "switch", "-q", "-c", "work")
    assert run(repo)[1] == ["--rules", "--since", git(repo, "rev-parse", "main")]  # a branch: since the newer main


def test_with_no_main_to_compare_with_every_test_runs(repo):
    """No origin/main nor main (nor a remote to fetch it from); on main with no origin/main, none to compare with."""
    assert run(repo)[1] == ["--rules", "--walk", "pyproject.toml"]
    git(repo, "branch", "-m", "main", "other")
    done, asked = run(repo, "--again")
    assert done.returncode == 0 and asked == ["--rules", "--walk", "pyproject.toml"]
