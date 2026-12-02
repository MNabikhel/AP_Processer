"""The sales-tax reports of the fourth bug sweep: tax charged in error flagged on the claim (B-925), the
self-assessment tile without what JD Edwards accrues (B-928)."""

import datetime as dt

from ap_coder.ai.pipeline import finalise_coding
from ap_coder.coding import taxreturn
from ap_coder.core.config import Settings
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.erp import jde_settings
from tests.erp.test_jde_gl_mode import doc, line, tl


def _store(tmp_path):
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    return store


def _approve(store, tmp_path, d, fmt="csv", open_issues=None):
    out, rep = finalise_coding(InvoiceCoding.model_validate(d), store.reference_data(), Settings(), store=store)
    i = store.add_invoice(tmp_path / f"{d['invoice_number']}.pdf", out, rep.to_dict())
    store.approve_invoice(i, out, "Jane", open_issues=open_issues)
    if fmt:
        store.create_export_batch([i], fmt)
    return i, rep


def test_tax_charged_in_error_is_a_claim_to_check(tmp_path):
    store = _store(tmp_path)
    ns = doc(
        [line(1, 1000.0, taxes=["HST"], cc="CC400")],
        [tl("HST", "NS", 0.15, 1000.0, 150.0)],
        prov="NS",
        invoice_date="2025-06-10",
        invoice_number="NS-1",
    )  # fmt: skip  (14% then)
    ab = doc(
        [line(1, 1000.0, taxes=["HST"], cc="CC400")],
        [tl("HST", "ON", 0.13, 1000.0, 130.0)],
        prov="AB",
        invoice_date="2025-06-11",
        invoice_number="AB-1",
    )  # fmt: skip  (HST where GST applies)
    ok = doc([line(1, 1000.0, taxes=["HST"], cc="CC400")], [tl("HST", "ON", 0.13, 1000.0, 130.0)],
             invoice_date="2025-06-12", invoice_number="ON-1")  # fmt: skip
    _approve(store, tmp_path, ns)
    _approve(store, tmp_path, ab)
    _approve(store, tmp_path, ok)
    report = taxreturn.build(store, dt.date(2025, 4, 1), dt.date(2025, 6, 30))
    issues = {c.invoice_number: c.issues for c in report.claims}
    assert taxreturn.WRONG_RATE in issues["NS-1"]
    assert taxreturn.NOT_PAYABLE in issues["AB-1"]
    assert not issues["ON-1"]
    assert {c.invoice_number for c in report.at_risk()} == {"NS-1", "AB-1"}
    assert "ETA s.232" in taxreturn.WRONG_RATE and "recover the excess" in taxreturn.WRONG_RATE
    assert b"wrong rate" in taxreturn.to_csv(report)


def test_tax_charged_below_the_rate_is_never_claimed_at_the_rate_in_force(tmp_path):
    """B-2610: HST charged at 13% on a Nova Scotia supply (14% in force) was flagged "Tax charged at the wrong rate:
    recover the excess from the vendor ..., claim only the right rate": there is no excess, and the claim at 14% is
    more than the tax paid. Only the tax charged may be claimed (ETA s.169), never more."""
    store = _store(tmp_path)
    under = doc([line(1, 1000.0, taxes=["HST"], cc="CC400")], [tl("HST", "NS", 0.13, 1000.0, 130.0)], prov="NS",
                invoice_date="2025-06-10", invoice_number="NS-2")  # fmt: skip
    _approve(store, tmp_path, under)
    report = taxreturn.build(store, dt.date(2025, 4, 1), dt.date(2025, 6, 30))
    (claim,) = report.claims
    assert claim.amount == 130.0 and taxreturn.WRONG_RATE in claim.issues
    assert "claim only the right rate" not in taxreturn.WRONG_RATE
    assert "never more than was charged" in taxreturn.WRONG_RATE


def test_a_finding_fixed_before_approval_is_no_risk(tmp_path):
    # Read at 15% (the finding stored when it was read), the reviewer corrected the rate to 14% and approved with
    # nothing left open: the approval's open issues are what counts.
    store = _store(tmp_path)
    d = doc([line(1, 1000.0, taxes=["HST"], cc="CC400")], [tl("HST", "NS", 0.15, 1000.0, 150.0)], prov="NS",
            invoice_date="2025-06-10", invoice_number="NS-2")  # fmt: skip
    out, rep = finalise_coding(InvoiceCoding.model_validate(d), store.reference_data(), Settings(), store=store)
    i = store.add_invoice(tmp_path / "ns2.pdf", out, rep.to_dict())
    fixed = {**out, "tax_lines": [{**out["tax_lines"][0], "rate": 0.14, "tax_amount": 140.0}], "tax_total": 140.0,
             "grand_total": 1140.0}  # fmt: skip
    store.approve_invoice(i, fixed, "Jane")
    report = taxreturn.build(store, dt.date(2025, 4, 1), dt.date(2025, 6, 30))
    assert report.at_risk() == []
    # Approved with the finding still open: flagged
    j, _ = _approve(store, tmp_path, {**d, "invoice_number": "NS-3"},
                    open_issues=[{"code": "TAX_RATE_NONSTANDARD", "severity": "warning", "line": None}])  # fmt: skip
    report = taxreturn.build(store, dt.date(2025, 4, 1), dt.date(2025, 6, 30))
    assert [c.invoice_id for c in report.at_risk()] == [j]


def test_the_jd_edwards_accrual_note_names_its_tax_explanation_code_not_code_b():
    """The Self-assessment report's note on a PST JD Edwards accrues said "(code B)": the use-tax code U accrues it too
    (a PST owed and not charged: T-09, docs/TAX_LAW_FACTS.md), so the note names the voucher's tax explanation code."""
    for note in (taxreturn.JDE_ACCRUES, taxreturn.JDE_WILL_ACCRUE):
        assert "(its tax explanation code)" in note and "code B" not in note
    assert taxreturn.JDE_ACCRUES == ("JD Edwards accrues this one (its tax explanation code): don't book it again "
                                     "from this report")  # fmt: skip


def test_the_self_assessment_tile_leaves_out_what_jd_edwards_accrues(tmp_path):
    from ap_coder.web.pages.sales_tax import self_tiles

    store = _store(tmp_path)
    # code B: E1 accrues the PST
    jde_settings.save(store, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX))
    bc = dict(prov="BC", supplier_province="AB", invoice_date="2026-09-10")
    _approve(store, tmp_path, doc([line(1, 1000.0, taxes=["GST"], cc="CC400")], [tl("GST", "", 0.05, 1000.0, 50.0)],
                                  invoice_number="B-1", **bc), fmt="jde")  # fmt: skip
    _approve(
        store,
        tmp_path,
        doc(
            [line(1, 500.0, taxes=["GST"], cc="CC400")], [tl("GST", "", 0.05, 500.0, 25.0)], invoice_number="B-2", **bc
        ),
        fmt=None,
    )  # fmt: skip  (approved, not exported yet)
    items = taxreturn.self_assessment(store, dt.date(2026, 7, 1), dt.date(2026, 9, 30))
    notes = {s.invoice_number: s.note for s in items}
    assert notes["B-1"] == taxreturn.JDE_ACCRUES
    assert notes["B-2"] == taxreturn.JDE_WILL_ACCRUE  # JD Edwards in use, the mode accrues it: said before export
    assert self_tiles(items) == []  # neither is to book from the report
    # The tax coded to G/L accounts: E1 will accrue nothing, the report has the one not exported yet to book
    jde_settings.save(store, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GL))
    items = taxreturn.self_assessment(store, dt.date(2026, 7, 1), dt.date(2026, 9, 30))
    assert {s.invoice_number: s.note for s in items}["B-2"] == ""  # not exported yet: to book from the report
