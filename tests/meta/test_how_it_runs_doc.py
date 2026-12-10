"""docs/HOW_IT_RUNS.md cites the code as ``file:function``: every one of those must still exist, so the map can't
quietly drift from the code it describes."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "HOW_IT_RUNS.md"
CITATION = re.compile(r"`((?:ap_coder|scripts)/[\w/]+\.py|APProcessor\.bat|APProcessor\.command):([\w.]+)`")


def defined(text: str, name: str, suffix: str) -> bool:
    last = name.split(".")[-1]
    if suffix == ".bat":
        return re.search(rf"(?m)^:{re.escape(last)}\b", text) is not None
    if suffix == ".command":
        return re.search(rf"(?m)^{re.escape(last)}\(\)", text) is not None
    word = re.escape(last)
    return re.search(rf"(?m)^\s*(def|class|async def)\s+{word}\b|^\s*{word}\s*[:=]", text) is not None


def test_every_file_and_function_the_map_cites_exists():
    cited = CITATION.findall(DOC.read_text(encoding="utf-8"))
    assert len(cited) > 40
    missing = []
    for file, name in cited:
        path = ROOT / file
        if not path.is_file() or not defined(path.read_text(encoding="utf-8"), name, path.suffix):
            missing.append(f"{file}:{name}")
    assert missing == []


def test_the_setups_downloads_from_the_code_alone_are_said():
    """B-172: the map said pip, winget and the model download run "only with AP_ALLOW_INTERNET=1"; from the code alone
    (GitHub's ZIP or a checkout, no bundle) the setup downloads unless AP_ALLOW_INTERNET=0 (scripts/launch.py:
    plain_download, APProcessor.bat)."""
    text = DOC.read_text(encoding="utf-8")
    rows = {cell: row for row in text.splitlines() for cell in ("pip_install", ":installpython", "download`")
            if row.startswith("| ") and cell in row}  # fmt: skip
    assert sorted(rows) == [":installpython", "download`", "pip_install"]
    for cell, row in rows.items():
        assert "the code alone" in row and "AP_ALLOW_INTERNET=0" in row, cell
    windows = text.split("### Windows: `APProcessor.bat`", 1)[1].split("\n### ", 1)[0]
    step = next(s for s in re.split(r"\n(?=\d\. )", windows) if "`:installpython`" in s)
    assert "the code alone" in step and "AP_ALLOW_INTERNET=0" in step


def test_the_problems_log_is_where_the_background_work_and_the_data_folder_say():
    """The server's background work (section 8) records what went wrong into the problems log, and what AP Coder
    writes (section 9) says what that table holds: both cite the helper that writes it (``core/problems.py``
    ``went_wrong``), section 9 its table's store part and that no backup keeps its rows."""
    text = DOC.read_text(encoding="utf-8")
    server = text.split("\n## 8. ", 1)[1].split("\n## ", 1)[0]
    written = text.split("\n## 9. ", 1)[1].split("\n## ", 1)[0]
    went_wrong = "`ap_coder/core/problems.py:went_wrong`"
    assert went_wrong in server and "problems log" in server
    paragraph = next(p for p in written.split("\n\n") if p.startswith("**Problems**"))
    assert went_wrong in paragraph and "`problems` table" in paragraph
    for cited in ("`ap_coder/core/store/problems.py:ProblemsMixin`", "`ap_coder/core/problems.py:works_again`",
                  "`ap_coder/core/store/ephemeral.py:without_waiting`"):  # fmt: skip
        assert cited in paragraph, cited


def test_the_server_says_which_background_work_records_into_the_problems_log():
    """Section 8 lists the page reader's and the Azure check's threads beside the work that records into the problems
    log: its sentence names that work, and says those two record nothing there (no kind of ``core/problems.py``
    ``KINDS`` is theirs)."""
    text = DOC.read_text(encoding="utf-8")
    server = text.split("\n## 8. ", 1)[1].split("\n## ", 1)[0]
    app = " ".join(next(b for b in server.split("\n* ") if b.startswith("**App**")).split())
    said = next(s for s in app.split(". ") if "`ap_coder/core/problems.py:went_wrong`" in s)
    for work in ("daily backup", "JD Edwards worker", "finance hub feed", "page reader", "Azure check"):
        assert work in said, work
    assert "record nothing there" in said


def test_every_place_that_records_into_the_problems_log_is_cited_and_the_share_stop_mark_listed():
    """Section 9 names, with a citation, each file that records into the problems log (``went_wrong``), and its table
    lists the mark ``share --stop`` leaves in the data folder (``ops/share.py`` ``STOP_ASKED``)."""
    from ap_coder.ops.share import STOP_ASKED

    written = DOC.read_text(encoding="utf-8").split("\n## 9. ", 1)[1].split("\n## ", 1)[0]
    paragraph = " ".join(next(p for p in written.split("\n\n") if p.startswith("**Problems**")).split())
    cited = {file for file, _name in CITATION.findall(paragraph)}
    recording = {path.relative_to(ROOT).as_posix() for path in (ROOT / "ap_coder").rglob("*.py")
                 if "went_wrong(" in path.read_text(encoding="utf-8")} - {"ap_coder/core/problems.py"}  # fmt: skip
    assert recording and recording <= cited, sorted(recording - cited)
    assert [row for row in written.splitlines() if row.startswith(f"| `{STOP_ASKED}` |")]
