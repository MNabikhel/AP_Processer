"""Claude Code's settings for this repository (``.claude/settings.json``, D-436): the rules that keep an agent's file
tools out of the data folder and the ``.env``, where a company's invoices and keys are on a laptop or a server, and
the Stop hook that sends a cloud session back to work while ``scripts/check.sh`` fails (D-453). The file travels with
every release into a company's own repository, so what it holds is a deliberate choice."""

from __future__ import annotations

import json
import os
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


def test_the_settings_hold_those_rules_the_stop_hook_and_nothing_else():
    """No other hook, no plugin list, no allow rule rides along: each would change every session here and in a
    company's own repository. One more is added here on purpose, with its decision."""
    settings = _settings()
    assert list(settings) == ["permissions", "hooks"]
    assert list(settings["permissions"]) == ["deny"]
    assert sorted(settings["permissions"]["deny"]) == RULES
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
