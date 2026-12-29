"""Claude Code's settings for this repository (``.claude/settings.json``, D-436): the rules that keep an agent's file
tools out of the data folder and the ``.env``, where a company's invoices and keys are on a laptop or a server, and
out of what git ignores as company data, its commands that can't be undone and what decides "done" (D-455); the Stop
hook that sends a cloud session back to work while ``scripts/check.sh`` fails (D-453). The file travels with every
release into a company's own repository, so what it holds is a deliberate choice."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

import pytest

from tests.conftest import ROOT

SETTINGS = ROOT / ".claude" / "settings.json"
# The data folder inside a checkout and the project's .env (ap_coder/core/paths.py), anchored at the project by the
# leading "/"; the .env the installer set aside (scripts/install.py); the installer's default data folder, in the
# person's home.
KEPT_OUT = ("/private/**", "/.env", "/.env.moved-to-data-folder", "~/APCoder/**")
RULES = sorted(f"{tool}({path})" for path in KEPT_OUT for tool in ("Read", "Edit"))
# What git ignores because it can hold a company's data or a key (.gitignore, D-455): a Read rule each, which keeps
# out Edit and Write too. Every .env.* but .env.example, which people and tests edit: the "!" rule just after it takes
# it out again. Spreadsheets, databases and saved emails anywhere; an export, invoice, scan or ZIP dropped next to the
# code; the data folder's own folders made there.
SECRETS = ["Read(.env.*)", "Read(!.env.example)", "Read(*.xls*)", "Read(*.db*)", "Read(*.sqlite*)", "Read(*.eml)",
           "Read(*.msg)", "Read(/*.csv)", "Read(/*.pdf)", "Read(/*.tif*)", "Read(/*.png)", "Read(/*.jpg)",
           "Read(/*.jpeg)", "Read(/*.zip)", "Read(/invoices/**)", "Read(/exports/**)", "Read(/backups/**)",
           "Read(/pilot_score/**)", "Read(/training/**)"]  # fmt: skip
# Commands that can't be undone, as they are usually typed (D-455; a Bash rule matches the command's words, not every
# way to do the same): uncommitted work thrown away, a pull request merged, main pushed to or a branch force-pushed, a
# release published (or the workflow that makes one run), the data folder deleted.
COMMANDS = [
    "Bash(git reset --hard *)", "Bash(git checkout -- *)", "Bash(git checkout * -- *)", "Bash(git checkout . *)",
    "Bash(git checkout -f *)", "Bash(git restore *)", "Bash(git clean *)", "Bash(git stash drop *)",
    "Bash(git stash clear *)",
    "Bash(gh pr merge *)", "Bash(gh api *pulls/*/merge*)", "Bash(gh api *auto_merge*)",
    "Bash(git push * main)", "Bash(git push * main *)", "Bash(git push *:main)", "Bash(git push *:main *)",
    "Bash(git push *refs/heads/main*)", "Bash(git push *--force*)", "Bash(git push -f*)", "Bash(git push * -f*)",
    "Bash(git push *+*)",
    "Bash(gh release create *)", "Bash(gh release edit *)", "Bash(gh workflow run *)", "Bash(gh api *releases*POST*)",
    "Bash(gh api *POST*releases*)", "Bash(gh api *releases* -f*)", "Bash(gh api *releases* -F*)",
    "Bash(gh api *dispatches*)",
    "Bash(rm *APCoder*)", "Bash(rm *private*)",
]  # fmt: skip
# What decides whether work is done (D-453, D-455): the hook, Claude Code's settings, the check
# and what it remembers of a pass (D-454), the acceptance tests.
DONE = ["Edit(/.claude/hooks/**)", "Edit(/.claude/settings.json)", "Edit(/.claude/settings.local.json)",
        "Edit(/scripts/check.sh)", "Edit(/.venv/check-sh-passed)", "Edit(/tests/acceptance/**)"]  # fmt: skip
# Commands of every day, and those the guides and agents' profiles here tell an agent to type: no rule stops them.
EVERYDAY = [
    "git checkout main", "git checkout -b work", "git switch work", "git switch -c take-build main", "git merge work",
    "git merge --no-commit upstream-files", "git stash push -m mine", "git stash apply", "git stash pop",
    "git stash list", "git push -u origin claude/fix-domain", "git push origin main-fix", "git push --follow-tags",
    "git reset --soft HEAD~1", "git reset HEAD ap_coder/x.py", "git log --oneline main..HEAD", "git diff main",
    "git merge-base origin/main HEAD", "git fetch upstream --tags", "git pull", "git rm -r -q .",
    "git worktree remove ../ap-upstream", "git revert abc1234", "git commit -m 'Merge main'",
    "gh api repos/OWNER/REPO/releases", "gh api repos/o/r/pulls/185/ccr/review_threads",
    "gh api repos/o/r/commits/abc/check-runs", "rm -f /tmp/check.tries", "rm -rf /tmp/ap-try", "rm -rf ../ap-unzipped",
    "bash scripts/check.sh",
]  # fmt: skip
STOPPED = [
    "git reset --hard", "git reset --hard origin/main", "git checkout -- ap_coder/x.py", "git checkout main -- x.py",
    "git checkout .", "git checkout -f main", "git restore .", "git clean -fd", "git stash drop", "git stash clear",
    "gh pr merge 185 --squash", "gh api -X PUT repos/o/r/pulls/185/merge",
    "gh api -X PUT repos/o/r/pulls/185/ccr/auto_merge",
    "git push origin main", "git push -u origin main", "git push origin HEAD:main", "git push origin main --tags",
    "git push origin HEAD:refs/heads/main", "git push --force origin work", "git push -f origin work",
    "git push origin work --force-with-lease", "git push origin work -f", "git push origin +work",
    "gh release create v1 dist/a.zip", "gh release edit v1 --draft=false", "gh workflow run release.yml",
    "gh api -X POST repos/o/r/releases -f tag_name=v1", "gh api repos/o/r/releases -f tag_name=v1",
    "gh api repos/o/r/actions/workflows/release.yml/dispatches -f ref=main", "rm -rf ~/APCoder", "rm -rf private",
    "rm -rf /home/me/AP_Processer/private/invoices",
]  # fmt: skip
# The Stop hook (D-453): in a cloud session only, scripts/check.sh before Claude may stop. Its time limit, in seconds,
# is above check.sh's longest run (every test, the slow and browser ones too, and the first-day walk): a hook past it
# is cancelled, and Claude stops unchecked.
HOOK = ROOT / ".claude" / "hooks" / "on-stop.sh"
STOP = [{"hooks": [{"type": "command", "command": "bash", "args": ["${CLAUDE_PROJECT_DIR}/.claude/hooks/on-stop.sh"],
                    "timeout": 7200}]}]  # fmt: skip


def _settings() -> dict:
    if not SETTINGS.parent.is_dir():
        pytest.skip("the offline bundle leaves .claude/ out")
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def test_an_agents_file_tools_are_kept_out_of_the_data_folder_and_the_env():
    deny = _settings()["permissions"]["deny"]
    assert [rule for rule in RULES if rule not in deny] == []


def _stops(rule: str, command: str) -> bool:
    """Whether a Bash rule matches a command as Claude Code says it does: ``*`` stands for any text, and a rule ending
    in " *" (its only ``*``) also matches the command without it."""
    pattern = rule.removeprefix("Bash(").removesuffix(")")
    if pattern.endswith(" *") and pattern.count("*") == 1 and command == pattern[:-2]:
        return True
    return re.fullmatch(".*".join(map(re.escape, pattern.split("*"))), command) is not None


@pytest.mark.parametrize("command", STOPPED)
def test_a_command_that_cannot_be_undone_is_stopped(command):
    assert [rule for rule in COMMANDS if _stops(rule, command)]


@pytest.mark.parametrize("command", EVERYDAY)
def test_an_everyday_command_or_one_the_guides_give_is_never_stopped(command):
    assert [rule for rule in COMMANDS if _stops(rule, command)] == []


def test_no_file_git_tracks_is_kept_from_an_agent_but_the_data_folders_readme(tmp_path):
    """The Read rules, read by git as the gitignore patterns they are, match no file the repository has but
    private/README.md (D-436): .env.example stays readable and editable."""
    git = shutil.which("git")
    if not (ROOT / ".git").exists() or not git:
        pytest.skip("not a git checkout")
    rules = [r[len("Read(") : -1] for r in _settings()["permissions"]["deny"] if r.startswith("Read(")]
    patterns = tmp_path / "read-rules"
    patterns.write_text("\n".join(r for r in rules if not r.startswith("~/")) + "\n", encoding="utf-8")
    done = subprocess.run([git, "ls-files", "-c", "-i", f"--exclude-from={patterns}"], cwd=ROOT, capture_output=True,
                          text=True, check=True)  # fmt: skip
    assert done.stdout.split() == ["private/README.md"]


def test_the_settings_hold_those_rules_the_stop_hook_and_nothing_else():
    """No other hook, no plugin list, no allow rule rides along: each would change every session here and in a
    company's own repository. One more is added here on purpose, with its decision."""
    settings = _settings()
    assert list(settings) == ["permissions", "hooks"]
    assert list(settings["permissions"]) == ["deny"]
    deny = settings["permissions"]["deny"]
    assert sorted(deny[: len(RULES)]) == RULES and deny[len(RULES) :] == SECRETS + COMMANDS + DONE  # (in this order)
    assert settings["hooks"] == {"Stop": STOP}


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="runs a bash script")
def test_outside_a_cloud_session_the_stop_hook_lets_claude_stop_at_once(tmp_path):
    """On a person's own computer the hook runs no check: it ends at once, saying nothing."""
    if not HOOK.is_file():
        pytest.skip("the offline bundle leaves .claude/ out")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_REMOTE"}
    done = subprocess.run(["bash", str(HOOK)], cwd=tmp_path, env={**env, "CLAUDE_PROJECT_DIR": str(tmp_path)},
                          capture_output=True, text=True, timeout=30)  # fmt: skip
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_a_persons_own_claude_settings_are_never_committed():
    """``.claude/settings.local.json`` is where a person adds a rule for themselves: git ignores it."""
    git = shutil.which("git")
    if not (ROOT / ".git").exists() or not git:
        pytest.skip("not a git checkout")
    ignored = subprocess.run([git, "check-ignore", "-q", ".claude/settings.local.json"], cwd=ROOT)
    assert ignored.returncode == 0


def test_the_reviewer_can_list_the_releases_in_a_cloud_session_too():
    """``gh release list`` is refused in a Claude Code cloud session; the REST call works there and anywhere
    (B-3789)."""
    profile = ROOT / ".claude" / "agents" / "reviewer.md"
    if not profile.is_file():
        pytest.skip("the offline bundle leaves .claude/ out")
    text = profile.read_text(encoding="utf-8")
    assert "`gh release list`" in text
    assert "`gh api repos/OWNER/REPO/releases`" in text
