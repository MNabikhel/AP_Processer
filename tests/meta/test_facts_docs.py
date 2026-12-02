"""The facts docs (docs/JDE_E1_FACTS.md, docs/TAX_LAW_FACTS.md; D-355) stay true to the code: every item has its
verdict and a public source, every module they name is there with every name written beside it, and every decision or
bug they cite has its entry. A function renamed or a module moved leaves no fact pointing at nothing."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.conftest import ROOT
from tests.meta.test_claude_map import defined, store_methods
from tests.meta.test_log_entries import MENTION, all_entries

DOCS = {"J": ROOT / "docs" / "JDE_E1_FACTS.md", "T": ROOT / "docs" / "TAX_LAW_FACTS.md"}
VERDICTS = ("confirmed", "contradicted", "company practice", "unverifiable")
ITEM = re.compile(r"^- \*\*([JT]-\d+)\*\* · ([^·\n]+?) · ", re.M)
# A module in backticks, then the names written beside it: `coding/tax.py` `tip_lines`, `tax_shares`.
MODULE = re.compile(r"`([\w/]+\.py)`((?:,?\s+`[A-Za-z_][\w.]*`)*)")
FILE = re.compile(r"`((?:\.claude|docs|data|ap_coder|tests|scripts)/[\w./-]+)`")


def items(path: Path) -> dict[str, str]:
    """{id: its text, up to the next item or heading} of a facts doc."""
    text = path.read_text(encoding="utf-8")
    starts = [(m.start(), m[1]) for m in ITEM.finditer(text)]
    ends = [m.start() for m in re.finditer(r"^(?:- \*\*[JT]-|#)", text, re.M)] + [len(text)]
    return {ident: text[start : min(e for e in ends if e > start)] for start, ident in starts}


def missing_references(text: str) -> list[str]:
    """The modules and files ``text`` names that are not there, and the names beside a module it does not define."""
    out = []
    for path, names in MODULE.findall(text):
        found = ROOT / "ap_coder" / path
        if not found.is_file():
            out.append(path)
            continue
        for name in re.findall(r"`([\w.]+)`", names):
            if name.split(".")[-1] not in defined(found):
                out.append(f"{path} {name}")
    out += [path for path in FILE.findall(text) if not (ROOT / path).exists()]
    known = store_methods() | defined(ROOT / "ap_coder" / "erp" / "jde_settings.py")  # (a Store's, a setting's)
    return out + [name for name in re.findall(r"`(?:Store|JdeSettings)\.(\w+)`", text) if name not in known]


@pytest.mark.parametrize("kind", DOCS)
def test_each_fact_has_its_id_verdict_source_and_use(kind):
    """Each id once, with one of the four verdicts (a few words of its own may follow: "confirmed (on a condition)"),
    a public source, and where AP Coder uses it."""
    found = items(DOCS[kind])
    ids = ITEM.findall(DOCS[kind].read_text(encoding="utf-8"))
    assert found and len(found) == len(ids), "an id given twice"
    assert all(ident.startswith(f"{kind}-") for ident, _verdict in ids)
    bad = [ident for ident, verdict in ids if not verdict.startswith(VERDICTS)]
    no_source = [ident for ident, text in found.items() if "https://" not in text and "none found" not in text]
    no_use = [ident for ident, text in found.items() if "AP Coder" not in text]
    assert not bad and not no_source and not no_use, (bad, no_source, no_use)


@pytest.mark.parametrize("kind", DOCS)
def test_every_module_and_name_a_fact_gives_is_there(kind):
    assert not missing_references(DOCS[kind].read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind", DOCS)
def test_every_decision_and_bug_a_fact_cites_has_its_entry(kind):
    cited = {f"{k}-{int(n)}" for k, n in MENTION.findall(DOCS[kind].read_text(encoding="utf-8"))}
    known = {f"{k}-{n}" for k in "BD" for numbers in all_entries(k).values() for n in numbers}
    assert cited and not cited - known, sorted(cited - known)


def test_a_name_renamed_or_a_module_moved_is_found():
    text = (
        "`coding/tax.py` `tip_lines`, `no_such_name`; `coding/gone.py` `x`; `data/canada_tax_rates.csv`; "
        "`docs/NO_SUCH.md`; `JdeSettings.pay_status`, `Store.bank_accounts`, `JdeSettings.no_such_setting`"
    )
    assert missing_references(text) == ["coding/tax.py no_such_name", "coding/gone.py", "docs/NO_SUCH.md",
                                        "no_such_setting"]  # fmt: skip
