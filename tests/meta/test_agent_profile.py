"""The ``developer`` agent (D-106) and the ``reviewer`` agent (D-338): coding work and reviews here run with only the
developer tools, so each step carries a small context. A tool added to a list costs every step of every agent; this
keeps each list a deliberate choice."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROFILES = {
    "developer": ROOT / ".claude" / "agents" / "developer.md",
    "reviewer": ROOT / ".claude" / "agents" / "reviewer.md",
}
TOOLS = {"Bash", "Read", "Edit", "Write", "WebFetch", "WebSearch"}


def _front_matter(profile: Path) -> dict[str, str]:
    text = profile.read_text(encoding="utf-8")
    assert text.startswith("---\n"), "the agent file starts with its front matter"
    head = text.split("---\n", 2)[1]
    return dict(line.split(":", 1) for line in head.splitlines() if ":" in line)


@pytest.mark.parametrize("name", PROFILES)
def test_each_agent_carries_only_the_developer_tools(name):
    meta = {k.strip(): v.strip() for k, v in _front_matter(PROFILES[name]).items()}
    assert meta["name"] == name
    assert {t.strip() for t in meta["tools"].split(",")} == TOOLS


def test_every_agent_profile_is_held_here():
    """A profile added to .claude/agents/ has its tools chosen here too."""
    assert sorted((ROOT / ".claude" / "agents").glob("*.md")) == sorted(PROFILES.values())


@pytest.mark.parametrize("name", PROFILES)
def test_the_scripts_a_profile_names_are_there(name):
    """Its rules send the agent to scripts by path (``scripts/check.py``, ``scripts/moved_same.py``): a script renamed
    or gone would leave the agent a rule it can't follow."""
    named = set(re.findall(r"scripts/[\w/]+\.\w+", PROFILES[name].read_text(encoding="utf-8")))
    assert named and not [s for s in sorted(named) if not (ROOT / s).is_file()]


def test_the_saved_workflows_run_only_the_agents_held_here():
    """A saved workflow (``.claude/workflows/``, run by the Workflow tool) starts with its ``meta`` as a plain literal
    and starts only the agent profiles held here (a profile renamed would leave it an agent that is not there), with
    no clock, chance or Node API, which the tool does not allow."""
    workflows = sorted((ROOT / ".claude" / "workflows").glob("*.js"))
    assert workflows
    for path in workflows:
        text = path.read_text(encoding="utf-8")
        assert text.startswith("export const meta = {"), path.name
        assert set(re.findall(r"agentType: '([\w-]+)'", text)) <= set(PROFILES), path.name
        assert not re.search(r"Date\.now|Math\.random|\brequire\(|^import\b", text, re.M), path.name


# The Workflow tool's own names, stood in: which agents a saved workflow started, what it said, and how it ended.
DRIVER = """
const answers = JSON.parse(process.argv[2])
const out = { started: [], said: [], stopped: '' }
Object.assign(globalThis, {
  args: { task: 'a task', branch: 'a-branch' },
  phase: () => {},
  log: (text) => out.said.push(String(text)),
  parallel: (thunks) => Promise.all(thunks.map((thunk) => thunk())),
  agent: async (prompt, opts) => { out.started.push(opts.label); return answers[opts.label] ?? null },
})
try { await import('./workflow.mjs') } catch (err) { out.stopped = String(err.message || err) }
console.log(JSON.stringify(out))
"""
ANSWERS = {
    "facts:list": {"claims": [{"id": "C-1", "claim": "a claim", "about": "the code", "known": ""}]},
    "facts:check-a": {"verdicts": [{"id": "C-1", "verdict": "confirmed", "fact": "so", "source": "a.py:1"}]},
    "facts:check-b": {"verdicts": [{"id": "C-1", "verdict": "confirmed", "fact": "so", "source": "a.py:1"}]},
    "build:a-branch": {
        "branch": "a-branch",
        "worktree": "w",
        "head_sha": "abc",
        "commits": [],
        "facts_added": [],
        "left": [],
        "proofs": [],
    },
    "review:a-branch": {"verdicts": [], "head_sha": "abc", "summary": "kept"},
}


def _check_then_build(tmp_path: Path, answers: dict) -> dict:
    node = shutil.which("node")
    if not node and os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail("no Node.js on CI: the saved workflow's tests would pass by never running")
    if not node:
        pytest.skip("Node.js, which runs the saved workflow here, is not installed")
    saved = (ROOT / ".claude" / "workflows" / "check-then-build.js").read_text(encoding="utf-8")
    (tmp_path / "workflow.mjs").write_text(saved, encoding="utf-8")
    (tmp_path / "driver.mjs").write_text(DRIVER, encoding="utf-8")
    ran = subprocess.run(
        [node, "driver.mjs", json.dumps(answers)], cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=120
    )
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


def test_check_then_build_checks_the_facts_then_builds_then_reviews(tmp_path):
    out = _check_then_build(tmp_path, ANSWERS)
    assert out["started"] == ["facts:list", "facts:check-a", "facts:check-b", "build:a-branch", "review:a-branch"]
    assert out["stopped"] == "" and "1 of 1 claims confirmed by both checks" in out["said"]


@pytest.mark.parametrize("gone", ["facts:list", "facts:check-a", "facts:check-b"])
def test_check_then_build_builds_nothing_when_an_agent_of_its_facts_step_returns_nothing(tmp_path, gone):
    """B-3787: an agent the Workflow tool gives up on returns nothing. With no list of claims the two checks got an
    empty list, "0 of 0 claims confirmed by both checks" was said and the build went ahead on no fact at all; with a
    check gone every claim the other check did not contradict came out unverifiable, as if a source had been looked
    for and not found. The run stops and names the agent, so the session that started it runs it again."""
    out = _check_then_build(tmp_path, {label: answer for label, answer in ANSWERS.items() if label != gone})
    assert not [label for label in out["started"] if label.startswith(("build:", "review:"))], out["started"]
    assert gone in out["stopped"], out


@pytest.mark.parametrize("gone", ["build:a-branch", "review:a-branch"])
def test_check_then_build_stops_when_its_build_or_its_review_agent_returns_nothing(tmp_path, gone):
    """B-3787: a build agent that returned nothing ended the run with no review and no word of it, and a review agent
    that returned nothing ended it like a run whose branch had been reviewed. The run stops and names the agent."""
    out = _check_then_build(tmp_path, {label: answer for label, answer in ANSWERS.items() if label != gone})
    assert gone in out["stopped"], out
    assert out["started"][-1] == gone, out["started"]  # and nothing is started after it


def test_the_saved_workflows_tests_fail_on_ci_without_node_and_skip_elsewhere(tmp_path, monkeypatch):
    """They skip where Node.js is not installed (a laptop); on GitHub's CI that would let them pass by never running,
    as the browser tests once could (AP_REQUIRE_BROWSER)."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(pytest.skip.Exception):
        _check_then_build(tmp_path, ANSWERS)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(pytest.fail.Exception):
        _check_then_build(tmp_path, ANSWERS)
