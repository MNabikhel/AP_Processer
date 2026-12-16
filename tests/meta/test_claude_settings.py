"""Claude Code's settings for this repository (``.claude/settings.json``, D-436): the rules that keep an agent's file
tools out of the data folder and the ``.env``, where a company's invoices and keys are on a laptop or a server. The
file travels with every release into a company's own repository, so what it holds is a deliberate choice."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tests.conftest import ROOT

SETTINGS = ROOT / ".claude" / "settings.json"
# The data folder inside a checkout and the project's .env (ap_coder/core/paths.py), anchored at the project by the
# leading "/"; the .env the installer set aside (scripts/install.py); the installer's default data folder, in the
# person's home.
KEPT_OUT = ("/private/**", "/.env", "/.env.moved-to-data-folder", "~/APCoder/**")
RULES = sorted(f"{tool}({path})" for path in KEPT_OUT for tool in ("Read", "Edit"))


def _settings() -> dict:
    if not SETTINGS.parent.is_dir():
        pytest.skip("the offline bundle leaves .claude/ out")
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def test_an_agents_file_tools_are_kept_out_of_the_data_folder_and_the_env():
    deny = _settings()["permissions"]["deny"]
    assert [rule for rule in RULES if rule not in deny] == []


def test_the_settings_hold_those_rules_and_nothing_else():
    """No hook, no plugin list, no allow rule rides along: each would change every session here and in a company's
    own repository. One more is added here on purpose, with its decision."""
    settings = _settings()
    assert list(settings) == ["permissions"]
    assert list(settings["permissions"]) == ["deny"]
    assert sorted(settings["permissions"]["deny"]) == RULES


def test_a_persons_own_claude_settings_are_never_committed():
    """``.claude/settings.local.json`` is where a person lifts or adds a rule for themselves: git ignores it."""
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
