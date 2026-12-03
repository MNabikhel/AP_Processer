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


# Voucher Match named by a program other than its own, P4314 (J-134): "Voucher Match (P0411)", "Voucher Match rows
# (P0411)". P0411 is Supplier Ledger Inquiry's, the form Voucher Match is opened from with Add.
MATCH_AS_P0411 = re.compile(r"Voucher Match[^.()\n]{0,20}\(P0411\b")


def test_voucher_match_is_named_by_its_own_program_wherever_the_code_and_the_guides_name_it():
    """B-3473: B-3467 named Voucher Match P4314 in the checklist, three modules' docstrings and docs/JDE_E1.md
    (J-134), but docs/HANDOFF.md and the review screen's template still called its rows P0411's. The code, its pages
    and the guides (not the logs: D-264's entry is as it was written) name P4314 alone."""
    code = ROOT / "ap_coder"
    files = [*code.rglob("*.py"), *code.rglob("*.html"), *code.rglob("*.js"), *(ROOT / "docs").glob("*.md"),
             ROOT / "README.md", ROOT / "CLAUDE.md"]  # fmt: skip
    logs = {"BUGS.md", "decisions.md", "TODO.md"}
    found = [f"{path.relative_to(ROOT)}: {m[0]}" for path in files if path.name not in logs
             for m in MATCH_AS_P0411.finditer(" ".join(path.read_text(encoding="utf-8").split()))]  # fmt: skip
    assert found == [], found
    assert MATCH_AS_P0411.search("the keying sheet gives each invoice's Voucher Match rows (P0411), a row per PO line")
    assert not MATCH_AS_P0411.search("Voucher Match (P4314, opened with Add from Supplier Ledger Inquiry, P0411)")


# Each value of Invoice Number Editing as J-135 gives it: "**H**: a hard error, voided vouchers left out".
INVOICE_EDIT_VALUE = re.compile(r"\*\*([A-Z])\*\*: ([^;.]+)")
# The duplicate-invoice check said wrongly: a processing option's, or I a warning.
INVOICE_EDIT_WRONG = re.compile(
    r"\bI\s*(?:=|\()\s*warning|duplicate-invoice edit[^.]{0,40}(?:processing option|\bH\b)"
    r"|processing options?[^.;]{0,40}duplicate-invoice edit",
    re.I,
)


def test_the_duplicate_invoice_check_is_said_as_the_accounts_payable_constant_it_is():
    """B-3476: the checklist on Settings → JD Edwards E1, the worksheet's question and the guides said the
    duplicate-invoice edit was a processing option where I gives a warning. It is Invoice Number Editing, an Accounts
    Payable constant, where I is a hard error too (J-135). The checklist and the worksheet give each of J-135's
    values with its meaning; none of the four says it the old way."""
    from ap_coder.erp import jde_worksheet
    from ap_coder.web.pages import settings_jde

    fact = " ".join(items(DOCS["J"])["J-135"].split())
    values = dict(INVOICE_EDIT_VALUE.findall(fact))
    assert sorted(values) == ["H", "I", "N", "Y", "Z"] and "F0009" in fact, values
    (question,) = [q for q in jde_worksheet.QUESTIONS if q.id == "info:duplicate_edit"]  # (its id kept: B-3366)
    asked = {"the checklist": settings_jde.CHECKLIST, "the worksheet": question.question}
    for name, text in asked.items():
        said = " ".join(text.split())
        assert "Invoice Number Editing" in said, name
        assert all(f"{letter} ({meaning})" in said for letter, meaning in values.items()), (name, said)
    guides = {name: (ROOT / "docs" / name).read_text(encoding="utf-8")
              for name in ("JDE_E1.md", "JDE_ORCHESTRATIONS.md", "HANDOFF.md")}  # fmt: skip
    wrong = [f"{name}: {m[0]}" for name, text in {**asked, **guides}.items()
             for m in INVOICE_EDIT_WRONG.finditer(" ".join(text.split()))]  # fmt: skip
    assert wrong == [], wrong
    assert INVOICE_EDIT_WRONG.search("Duplicate-invoice edit in the processing options (H = hard error, I = warning)")
    assert INVOICE_EDIT_WRONG.search("the processing options (the duplicate-invoice edit H)")


# General Accounting's tax AAI named beside Accounts Payable's as one a voucher's tax posts through: "(PT / GT)".
VOUCHER_TAX_BY_GT = re.compile(r"\bPT\s*(?:/|or|and)\s*GT\b")


def test_a_vouchers_tax_is_said_to_post_through_the_accounts_payable_aais_alone():
    """B-3477: the checklist, the worksheet's question on the AAIs and erp/jde.py named the tax AAIs "PT / GT". A
    voucher's tax posts through Accounts Payable's PT items; GT is General Accounting's, used as a journal entry with
    tax is entered (J-136). The code and the guides (not the logs) name PT alone for a voucher's tax."""
    from ap_coder.erp import jde_worksheet

    fact = " ".join(items(DOCS["J"])["J-136"].split())
    assert all(word in fact for word in ("Accounts Payable", "Accounts Receivable", "General Accounting", "journal"))
    code = ROOT / "ap_coder"
    files = [*code.rglob("*.py"), *code.rglob("*.html"), *code.rglob("*.js"), *(ROOT / "docs").glob("*.md"),
             ROOT / "README.md", ROOT / "CLAUDE.md"]  # fmt: skip
    logs = {"BUGS.md", "decisions.md", "TODO.md"}
    found = [f"{path.relative_to(ROOT)}: {m[0]}" for path in files if path.name not in logs
             for m in VOUCHER_TAX_BY_GT.finditer(" ".join(path.read_text(encoding="utf-8").split()))]  # fmt: skip
    assert found == [], found
    (question,) = [q for q in jde_worksheet.QUESTIONS if q.id == "info:aai"]  # (its id kept: B-3366)
    assert "PT" in question.question and "use tax" in question.question
    assert VOUCHER_TAX_BY_GT.search("how the tax AAIs (PT / GT) post GST, HST, QST and PST")


def test_what_the_batch_processors_suppress_warning_option_does_is_said_as_oracle_documents_it():
    """B-3478: J-135 called what R04110ZA's Suppress Warning option does to a duplicate's warning unverifiable.
    Oracle's batch voucher page says it: a warning never stops a voucher, and the option set to 1 sends no warning to
    the employee work center (errors go there all the same). What stays open is whether R04110ZA applies Invoice
    Number Editing at all."""
    fact = " ".join(items(DOCS["J"])["J-135"].split())
    assert "Suppress Warning" in fact and "work center" in fact and "process_batch_vouchers" in fact, fact
    open_part = fact.split("Unverifiable:", 1)[1].split("Sources:", 1)[0]
    assert "Suppress Warning" not in open_part, open_part


def test_a_vouchers_vat_is_said_to_need_its_authoritys_pt_offset():
    """B-3479: J-136 said a voucher's GST, HST or QST posts through ``PTyyyy``, "or PT alone when the area gives
    none". Oracle's tax guide says no such thing: for VAT and Canadian GST ``PTyyyy`` is the only valid G/L offset of
    an authority, and a ``PTyyyy`` not set up is an error when the voucher is processed. J-136 says so."""
    fact = " ".join(items(DOCS["J"])["J-136"].split())
    assert "PT alone when the area gives none" not in fact, fact
    assert "only valid" in fact and "error" in fact and "setting-up-tax-rate-areas" in fact, fact
