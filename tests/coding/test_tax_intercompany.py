"""The closely related election (ETA s.156; the QST's own, form FP-4616-V): the suppliers listed on GL accounts & tax
charge no GST/HST (or QST) on a supply to us, so none is expected of them, and what they charge is not payable (T-16,
D-354). Made-up supplier 20001."""

from __future__ import annotations

import dataclasses
import datetime as dt

from ap_coder.ai.pipeline import finalise_coding
from ap_coder.coding import taxreturn
from ap_coder.coding.tax import check_taxes
from ap_coder.core.config import Settings
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store, load_sample_setup
from tests.erp.test_jde_gl_mode import doc, line, tl

SUPPLIER = "20001"


def _codes(d, reference, supplier=SUPPLIER, elected=(SUPPLIER,), elected_qst=()):
    setup = dataclasses.replace(reference.tax, elected=frozenset(elected), elected_qst=frozenset(elected_qst))
    found = check_taxes(InvoiceCoding.model_validate(d), setup, None, supplier=supplier)
    return {f.code: f.message for f in found}


def _nothing_charged(prov="AB"):
    return doc([line(1, 12400.0, "5100")], [], prov=prov, vendor_name="Northgate Fabrication Ltd.")


def test_a_supplier_in_the_election_charging_nothing_is_not_told_to_charge_gst_11a(reference):
    """Supplier 20001, in the election list, bills 12,400.00 and charges nothing: under the election the supply
    is deemed made for no consideration (ETA s.156(2)), so no GST/HST is due and NO_TAX_CHARGED is not said."""
    codes = _codes(_nothing_charged(), reference)
    assert "NO_TAX_CHARGED" not in codes and "INTERCOMPANY_TAX_NOT_PAYABLE" not in codes
    assert not {code for code in codes if code.startswith(("TAX_", "HST_", "ITC_"))}
    # Ontario: no HST is said missing either
    assert not {"NO_TAX_CHARGED", "TAX_REGIME_MISMATCH"} & set(_codes(_nothing_charged("ON"), reference))


def test_a_supplier_not_in_the_election_charging_nothing_is_told_as_today_11b(reference):
    """The same invoice from a supplier not listed (another number, or no list at all): NO_TAX_CHARGED, as
    before the election lists (a pair that never filed RC4616 charges GST like any supplier)."""
    for supplier, elected in ((SUPPLIER, ()), ("20002", (SUPPLIER,)), ("", (SUPPLIER,))):
        codes = _codes(_nothing_charged(), reference, supplier, elected)
        assert codes["NO_TAX_CHARGED"].startswith("no sales tax charged on a supply in Alberta; confirm it is exempt")


def test_a_supplier_in_the_election_charging_gst_is_warned_it_is_not_payable_11c(reference):
    """Supplier 20001, in the election list, charges GST 620.00 on 12,400.00: the tax isn't payable under the
    election, so it can't be claimed (INTERCOMPANY_TAX_NOT_PAYABLE, a warning). Not listed: no such warning."""
    d = doc([line(1, 12400.0, "5100", ["GST"])], [tl("GST", "", 0.05, 12400.0, 620.0)], prov="AB",
            vendor_name="Northgate Fabrication Ltd.")  # fmt: skip
    message = _codes(d, reference)["INTERCOMPANY_TAX_NOT_PAYABLE"]
    assert message.startswith("GST charged by a supplier in a closely related election with you (ETA s.156")
    assert "isn't payable and can't be claimed" in message
    assert "INTERCOMPANY_TAX_NOT_PAYABLE" not in _codes(d, reference, elected=())


def test_the_pst_is_still_due_from_a_supplier_in_the_election(reference):
    """The election covers the GST/HST only: a BC supply from a listed supplier charging nothing still owes the PST,
    self-assessed (PROVINCIAL_TAX_NOT_CHARGED), and one charging GST alone is told both."""
    codes = _codes(_nothing_charged("BC"), reference)
    assert "NO_TAX_CHARGED" not in codes
    assert codes["PROVINCIAL_TAX_NOT_CHARGED"].startswith("no PST charged on line 1 (12,400.00) of a supply in British")
    gst = doc([line(1, 12400.0, "5100", ["GST"])], [tl("GST", "", 0.05, 12400.0, 620.0)], prov="BC")
    assert {"INTERCOMPANY_TAX_NOT_PAYABLE", "PROVINCIAL_TAX_NOT_CHARGED"} <= set(_codes(gst, reference))


def test_the_qst_follows_its_own_election(reference):
    """Quebec: the s.156 list covers the GST only, the QST is checked as for anyone (a registrant owes nothing net,
    said as today); listed for the QST too (FP-4616-V), nothing is said of it, and QST charged is not payable."""
    codes = _codes(_nothing_charged("QC"), reference)
    assert "NO_TAX_CHARGED" not in codes and codes["PROVINCIAL_TAX_NOT_CHARGED"].startswith("no QST charged")
    assert not {"NO_TAX_CHARGED", "PROVINCIAL_TAX_NOT_CHARGED"} & set(
        _codes(_nothing_charged("QC"), reference, elected_qst=(SUPPLIER,))
    )
    both = doc([line(1, 12400.0, "5100", ["GST", "QST"])],
               [tl("GST", "", 0.05, 12400.0, 620.0), tl("QST", "QC", 0.09975, 12400.0, 1236.9)], prov="QC")  # fmt: skip
    assert _codes(both, reference)["INTERCOMPANY_TAX_NOT_PAYABLE"].startswith("GST charged by")
    message = _codes(both, reference, elected_qst=(SUPPLIER,))["INTERCOMPANY_TAX_NOT_PAYABLE"]
    assert message.startswith("GST and QST charged by") and "FP-4616-V" in message
    # Listed for the QST alone: its GST/HST is expected as anyone's, the BC PST said once, in NO_TAX_CHARGED
    codes = _codes(_nothing_charged("BC"), reference, elected=(), elected_qst=(SUPPLIER,))
    assert "NO_TAX_CHARGED" in codes and "PROVINCIAL_TAX_NOT_CHARGED" not in codes


def test_the_lists_saved_reach_the_checks_of_an_invoice_by_its_supplier_number(tmp_path):
    """The lists are Store settings (supplier numbers, one a line, written as JD Edwards' numbers: 020001 is 20001),
    carried by the tax setup, and an invoice is matched by its supplier's number in the vendor master."""
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    store.import_vendor_master([{"vendor_name": "Northgate Fabrication Ltd.", "erp_id": SUPPLIER}], by_erp_id=True)
    coding = InvoiceCoding.model_validate(_nothing_charged())
    _, report = finalise_coding(coding, store.reference_data(), Settings(), store=store)
    assert "NO_TAX_CHARGED" in {i.code for i in report.issues}  # (not listed yet)
    store.set_setting("intercompany_elected", "\n 020001 \n\n4410\n")
    store.set_setting("intercompany_elected_qst", "4410")
    setup = store.reference_data().tax
    assert (setup.elected, setup.elected_qst) == (frozenset({"20001", "4410"}), frozenset({"4410"}))
    _, report = finalise_coding(coding, store.reference_data(), Settings(), store=store)
    assert "NO_TAX_CHARGED" not in {i.code for i in report.issues}  # (listed)


def test_gst_charged_by_a_supplier_in_the_election_is_a_claim_to_check_on_the_tax_return(tmp_path):
    """On the sales tax return: the GST charged under the election isn't payable, so its claim is listed at risk
    with what to do (the findings open when it was approved, B-925)."""
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    store.import_vendor_master([{"vendor_name": "Northgate Fabrication Ltd.", "erp_id": SUPPLIER}], by_erp_id=True)
    store.set_setting("intercompany_elected", SUPPLIER)
    d = doc([line(1, 12400.0, "5100", ["GST"])], [tl("GST", "", 0.05, 12400.0, 620.0)], prov="AB",
            vendor_name="Northgate Fabrication Ltd.", invoice_number="IC-1")  # fmt: skip
    out, report = finalise_coding(InvoiceCoding.model_validate(d), store.reference_data(), Settings(), store=store)
    assert "INTERCOMPANY_TAX_NOT_PAYABLE" in {i.code for i in report.issues}
    invoice_id = store.add_invoice(tmp_path / "IC-1.pdf", out, report.to_dict())
    store.approve_invoice(invoice_id, out, "Jane")
    store.create_export_batch([invoice_id], "csv")
    (claim,) = taxreturn.build(store, dt.date(2026, 1, 1), dt.date(2026, 12, 31)).claims
    assert claim.amount == 620.0 and taxreturn.ELECTED in claim.issues
