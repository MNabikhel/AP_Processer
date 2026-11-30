"""The repository stays easy for an agent to read: no line a file reader would cut off, decisions wrapped, and the
instructions for other coding agents short and true."""

import re

from tests.conftest import ROOT

# What other coding agents read (GitHub Copilot first): each sends the agent to CLAUDE.md, the map and the rules.
AGENT_FILES = (ROOT / "AGENTS.md", ROOT / ".github" / "copilot-instructions.md")


def test_no_doc_line_is_cut_off_when_read():
    """A line over 2,000 characters is truncated by the agent's file reader, so the doc gets read again another way."""
    long = [f"{p.name}:{n}" for p in [*ROOT.glob("docs/**/*.md"), ROOT / "README.md", ROOT / "CLAUDE.md", *AGENT_FILES]
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if len(line) > 2000]  # fmt: skip
    assert not long, long


def test_decisions_are_wrapped():
    """Also each decision's own file (D-328; the numbers and the frozen logs: tests/meta/test_log_entries.py)."""
    for path in [ROOT / "docs" / "decisions.md", *ROOT.glob("docs/archive/decisions-*.md"),
                 *ROOT.glob("docs/decisions/*.md")]:  # fmt: skip
        text = path.read_text(encoding="utf-8")
        assert max(len(line) for line in text.splitlines()) <= 120, path.name


def test_the_other_agents_instructions_are_short_and_name_only_what_is_there():
    """AGENTS.md and .github/copilot-instructions.md (D-340) are read with every request: each stays under 150 lines,
    sends the agent to CLAUDE.md, and names the same scripts (a rule added to one is added to the other); every
    script, doc, test or module path they name is there (one renamed would leave the agent a rule it can't follow)."""
    scripts, missing = [], []
    for path in AGENT_FILES:
        text = path.read_text(encoding="utf-8")
        assert len(text.splitlines()) < 150 and "CLAUDE.md" in text, path.name
        named = re.findall(r"(?<![\w/.])(?:ap_coder|scripts|docs|tests|\.claude|\.github)/[\w./-]*\w", text)
        missing += [f"{path.name}: {p}" for p in named if not (ROOT / p).exists()]
        scripts.append(set(re.findall(r"scripts/\w+\.py", text)))
    assert not missing, missing
    assert scripts[0] == scripts[1], scripts[0] ^ scripts[1]
