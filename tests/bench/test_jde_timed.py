"""``python -m ap_coder.bench.jde_timed``: docs/SCALE.md's measures repeated with commands of the repository."""

from __future__ import annotations

import re

from ap_coder.bench import jde_company, jde_exports, jde_timed
from tests.conftest import ROOT


def test_the_timing_commands_load_a_pull_with_each_tables_time_and_open_the_first_invoices_and_the_pages(
    tmp_path, capsys
):
    """``load`` loads a made-up pull in this process, each table's time said, and ``first`` opens the made-up
    invoices and the pages docs/SCALE.md lists after it, each answered and timed; SCALE.md's way to repeat its
    measures names these commands, none the repository does not have (B-3328)."""
    jde_exports.pull_csvs(tmp_path / "pull", jde_company.build(1, "small", 2024), part_rows=60)
    db = str(tmp_path / "ap.db")
    assert jde_timed.main(["load", db, str(tmp_path / "pull")]) == 0
    out = capsys.readouterr().out
    for table in ("vouchers", "journal", "pos", "what the loads give as wholes"):
        assert re.search(rf"^{re.escape(table)}: \d+\.\d s$", out, re.M), out
    assert re.search(r"^Total: \d+\.\d s; peak memory \d+ MB\.$", out, re.M), out
    assert jde_timed.main(["first", db, "--pages"]) == 0
    out = capsys.readouterr().out
    assert len(re.findall(r"^Invoice \d+ .*: \d+\.\d\d s$", out, re.M)) == jde_timed.INVOICES, out
    assert "status" not in out and all(f"{page.split('{')[0]}" in out for page in jde_timed.PAGES), out
    scale = (ROOT / "docs" / "SCALE.md").read_text(encoding="utf-8")
    repeat = scale[scale.index("**To repeat it**") :].split("\n## ")[0]
    assert "python -m ap_coder.bench.jde_timed load" in repeat and "jde_timed first" in repeat
    assert "load_timed" not in scale
