"""A supplier's next invoice after AP corrected one: wrong this time, right next time. The template read on an invoice
like the ones it learned from, a vendor name read wrong the same way each time (remembered once AP corrects it), what
an untouched bulk approval may teach, and a withdrawn approval's teaching taken back after a later one."""

import datetime as dt
import itertools
from pathlib import Path

import pymupdf
import pytest

from ap_coder.capture import build_layout
from ap_coder.capture.supplier import apply_template, learn
from ap_coder.capture.types import DocLayout
from tests.pdfs import text_pdf


def _layout(path: Path) -> DocLayout:
    return build_layout(path, ocr=False)


def _right(x1: float, y: float, text: str, size: float = 10) -> tuple:
    """``text`` set to end at ``x1`` (right-aligned, as totals are)."""
    return (x1 - pymupdf.get_text_length(text, fontsize=size), y, text)


def _french_totals(path: Path, subtotal: str, tps: str, tvq: str, total: str) -> Path:
    return text_pdf(path, [
        (40, 50, "Fournitures Laval inc."), (330, 90, "Facture no :"), (430, 90, "F-1001"),
        (330, 560, "Sous-total :"), _right(560, 560, subtotal), (330, 575, "TPS :"), _right(560, 575, tps),
        (330, 590, "TVQ :"), _right(560, 590, tvq), (330, 605, "TOTAL :"), _right(560, 605, total),
    ])  # fmt: skip


def test_a_total_over_a_thousand_printed_with_a_space_is_read_whole(tmp_path):
    """Learned from totals under a thousand ("211,29"), the template read "11 211,29" as 211.29: the shape it knew beat
    the longer reading of the same words (bench learn, quebec_fr supplier, invoice 5: subtotal, QST, tax and total
    wrong, worse than without the template). Digits grouped by a space are one amount."""
    template = None
    for n, (sub, tps, tvq, tot) in enumerate([("211,29", "10,56", "21,08", "242,93"),
                                              ("305,10", "15,26", "30,43", "350,79")]):  # fmt: skip
        layout = _layout(_french_totals(tmp_path / f"a{n}.pdf", sub, tps, tvq, tot))
        amounts = {"subtotal": sub, "gst_amount": tps, "qst_amount": tvq, "grand_total": tot}
        confirmed = {f: (float(v.replace(",", ".")), None) for f, v in amounts.items()}
        template = learn(template, layout, confirmed)
    later = _layout(_french_totals(tmp_path / "b.pdf", "11 211,29", "560,56", "1 118,33", "12 890,18"))
    got = apply_template(template, later)
    assert got["subtotal"][0].value == 11211.29
    assert got["qst_amount"][0].value == 1118.33
    assert got["grand_total"][0].value == 12890.18
    assert got["gst_amount"][0].value == 560.56
    # Only the whole amount is offered: its last three digits are no rival reading.
    assert 211.29 not in [r.value for r in got["subtotal"]]


# --- A vendor name read wrong the same way on every invoice -------------------------------------------------------

PRINTED, NAME = "N0rthwind Supp1y Ltd.", "Northwind Supply Ltd."


def _misread_invoice(path: Path, number: str, total: str) -> Path:
    """No GST/HST number: nothing but the name (read wrong: a zero and a one) to know the supplier by."""
    return text_pdf(path, [
        (40, 50, PRINTED, 14), (330, 90, "Invoice No:"), (430, 90, number),
        (330, 105, "Date:"), (430, 105, "2026-09-12"),
        (40, 300, "Description"), (450, 300, "Amount"), (40, 320, "Toner"), (450, 320, total),
        (330, 560, "Subtotal:"), (450, 560, total), (330, 590, "Total:"), (450, 590, total),
    ])  # fmt: skip


def _approve(store, path: Path, capture, final: dict, bulk: bool = False) -> int:
    from ap_coder.capture.workflow import learn_from_approval

    proposed = {f: fr.value for f, fr in capture.fields.items() if fr.value not in (None, "")}
    invoice_id = store.add_invoice(path, {**proposed, "line_items": []}, None)
    store.save_capture(invoice_id, capture.to_dict())
    coding = {**proposed, **final, "line_items": []}
    store.approve_invoice(invoice_id, coding, "Ann", bulk=bulk)
    learn_from_approval(store, invoice_id, coding, actor="Ann", bulk=bulk)
    return invoice_id


def test_a_vendor_name_ap_corrected_is_known_again_on_the_next_invoice(tmp_path, store):
    """The name printed reads "N0rthwind Supp1y Ltd." on every invoice and there is no GST/HST number: AP corrected it
    to Northwind Supply Ltd., but the next invoice was looked up by the name as read, so it had no template, no vendor
    history and no lessons, and AP corrected the name again. The misread name AP corrected is remembered: the next
    invoice is the vendor's, under its name, with its template."""
    from ap_coder.ai.offline_coder import read_invoice

    first = _misread_invoice(tmp_path / "a.pdf", "NW-1001", "100.00")
    capture, key, profile = read_invoice(first, store)
    assert capture.fields["vendor_name"].value == PRINTED and profile is None
    _approve(store, first, capture, {"vendor_name": NAME})

    later = _misread_invoice(tmp_path / "b.pdf", "NW-1002", "250.00")
    capture, key, profile = read_invoice(later, store)
    assert key == store.supplier_key_for(NAME) and (profile or {}).get("template")  # the vendor's own template
    assert capture.fields["vendor_name"].value == NAME
    assert capture.fields["invoice_number"].value == "NW-1002"
    assert store.vendor_key_for(PRINTED) == store.vendor_key_for(NAME)  # its coding memory and lessons
    # Corrected once: not vouched for yet. Approved again under that name: it is.
    assert capture.fields["vendor_name"].status != "verified"
    _approve(store, later, capture, {})
    third = read_invoice(_misread_invoice(tmp_path / "c.pdf", "NW-1003", "75.00"), store)[0]
    assert third.fields["vendor_name"].value == NAME


def test_the_misread_name_finds_the_vendor_in_the_vendor_master(tmp_path, store):
    from ap_coder.capture.bridge import vendor_record

    store.import_vendor_master([{"vendor_name": NAME, "gst": "", "erp_id": "V-17", "status": "active"}])
    assert vendor_record(store, PRINTED) is None
    first = _misread_invoice(tmp_path / "a.pdf", "NW-1001", "100.00")
    from ap_coder.ai.offline_coder import read_invoice

    capture, _, _ = read_invoice(first, store)
    _approve(store, first, capture, {"vendor_name": NAME})
    assert (store.find_vendor(PRINTED) or {}).get("erp_id") == "V-17"
    assert store.supplier_key_for(PRINTED) == "id:V-17"
    capture, _, _ = read_invoice(_misread_invoice(tmp_path / "b.pdf", "NW-1002", "250.00"), store)
    assert capture.fields["vendor_name"].value == NAME
    assert not [c for c in capture.checks if c["code"] == "VENDOR_NAME_MATCH" and not c["ok"]]


def test_a_withdrawn_correction_forgets_the_name_and_another_vendor_is_never_taken_for_it(tmp_path, store):
    from ap_coder.ai.offline_coder import read_invoice

    first = _misread_invoice(tmp_path / "a.pdf", "NW-1001", "100.00")
    capture, _, _ = read_invoice(first, store)
    invoice_id = _approve(store, first, capture, {"vendor_name": NAME})
    assert store.vendor_alias(PRINTED)
    store.reopen(invoice_id, "Ann", "wrong vendor")
    assert store.vendor_alias(PRINTED) is None
    # A name that does not look like the one printed (the customer's, read as the vendor) is not remembered for it.
    capture, _, _ = read_invoice(first, store)
    _approve(store, first, capture, {"vendor_name": "Fabrikam Industries Inc."})
    assert store.vendor_alias(PRINTED) is None
    # A GST/HST number on the invoice that is not the vendor's: not that vendor.
    store.remember_vendor_alias(PRINTED, NAME, "123456782", invoice_id=None)
    assert store.vendor_alias(PRINTED, "897654321RT0001") is None
    assert store.vendor_alias(PRINTED, "123456782 RT0001")["vendor_name"] == NAME


TRADE, LEGAL, LISTED_GST = "Halyard Sign Works", "PEMBERTON VISUAL MEDIA INC", "123456782RT0001"


def _trade_named(path: Path, number: str, gst: str = "") -> Path:
    """An invoice under the supplier's trade name, its GST/HST number printed (``gst``) or not."""
    return text_pdf(path, [
        (40, 50, TRADE, 14), (330, 90, "Invoice No:"), (430, 90, number), (330, 105, "Date:"), (430, 105, "2026-10-19"),
        *([(40, 70, f"GST/HST No. {gst}")] if gst else []),
        (40, 300, "Description"), (450, 300, "Amount"), (40, 320, "Window decals"), (450, 320, "400.00"),
        (330, 560, "Subtotal:"), (450, 560, "400.00"), (330, 575, "GST 5%:"), (450, 575, "20.00"),
        (330, 595, "Total:"), (450, 595, "420.00"),
    ])  # fmt: skip


def test_a_trade_name_corrected_to_the_supplier_whose_gst_hst_number_it_prints_is_known_again(tmp_path, store):
    """The invoice prints the supplier's trade name, nothing like the legal name the supplier list keeps, and the
    supplier's own GST/HST number: AP corrected the name, but an unlike name was never remembered (D-119), so every
    invoice from it came back under the trade name. A correction backed by the number printed (as read) is
    remembered; the next invoice printing that name is the supplier's, "likely", and never vouched for (verified)
    on the name alone, however often AP approves it so (D-409)."""
    from ap_coder.ai.offline_coder import read_invoice

    first = _trade_named(tmp_path / "a.pdf", "HS-501", "123456782 RT0001")
    capture = read_invoice(first, store)[0]  # (no supplier list yet)
    assert capture.fields["vendor_name"].value == TRADE
    store.import_vendor_master([{"vendor_name": LEGAL, "erp_id": "10023", "gst": LISTED_GST, "status": "active"},
                                {"vendor_name": "Foothills Print Co.", "erp_id": "20001", "gst": "100000009RT0001",
                                 "status": "active"}], by_erp_id=True)  # fmt: skip
    _approve(store, first, capture, {"vendor_name": LEGAL})
    assert store.vendor_alias(TRADE)["vendor_name"] == LEGAL
    statuses = []
    for n in range(4):
        path = _trade_named(tmp_path / f"{n}.pdf", f"HS-6{n}")
        capture = read_invoice(path, store)[0]
        statuses.append((capture.fields["vendor_name"].value, capture.fields["vendor_name"].status))
        _approve(store, path, capture, {})
    assert statuses == [(LEGAL, "likely")] * 4, statuses


def _alias_rows(store, name: str) -> int:
    """The rows of ``vendor_aliases`` for ``name``: what every build, an older one too, reads as its supplier's."""
    from ap_coder.core.memory import vendor_key

    with store._conn() as conn:
        found = conn.execute("SELECT COUNT(*) FROM vendor_aliases WHERE alias_key = ?", (vendor_key(name),))
        return found.fetchone()[0]


def test_a_trade_name_is_kept_where_an_older_build_never_reads_it_as_the_suppliers_name(tmp_path, store):
    """Each later invoice prints the number too, so each approval remembers the pair again. The trade name was kept
    among the names AP corrected (``vendor_aliases``), which an older build reads as the supplier's own names: after
    a rollback it found the supplier in the vendor master by it, and two readings agreeing made it verified and
    touchless (B-3695, D-409). It is kept apart now: the supplier's here, "likely", but no row an older build reads;
    its newest approval withdrawn, the one before it still says so; every one withdrawn, it is forgotten."""
    from ap_coder.ai.offline_coder import read_invoice

    first = _trade_named(tmp_path / "a.pdf", "HS-501", "123456782 RT0001")
    capture = read_invoice(first, store)[0]  # (no supplier list yet)
    store.import_vendor_master([{"vendor_name": LEGAL, "erp_id": "10023", "gst": LISTED_GST, "status": "active"}],
                               by_erp_id=True)  # fmt: skip
    ids = [_approve(store, first, capture, {"vendor_name": LEGAL})]
    statuses = []
    for n in range(3):
        path = _trade_named(tmp_path / f"{n}.pdf", f"HS-6{n}", "123456782 RT0001")
        capture = read_invoice(path, store)[0]
        statuses.append((capture.fields["vendor_name"].value, capture.fields["vendor_name"].status))
        ids.append(_approve(store, path, capture, {}))
    later = read_invoice(_trade_named(tmp_path / "b.pdf", "HS-701"), store)[0].fields["vendor_name"]
    assert statuses == [(LEGAL, "likely")] * 3 and (later.value, later.status) == (LEGAL, "likely"), statuses
    assert _alias_rows(store, TRADE) == 0 and store.vendor_alias(TRADE, trade_names=False) is None
    assert store.find_vendor(TRADE, LISTED_GST) is None  # the vendor master never confirms the supplier by it
    # Filed under the supplier all the same: its history, its lessons, its template.
    assert store.vendor_key_for(TRADE) == store.vendor_key_for(LEGAL)
    assert store.supplier_key_for(TRADE, LISTED_GST) == store.supplier_key_for(LEGAL, LISTED_GST) == "id:10023"
    store.reopen(ids[-1], "Ann", "checking")
    assert store.vendor_alias(TRADE)["vendor_name"] == LEGAL
    for invoice_id in ids[:-1]:
        store.reopen(invoice_id, "Ann", "checking")
    assert store.vendor_alias(TRADE) is None and store.vendor_key_for(TRADE) != store.vendor_key_for(LEGAL)


def test_trade_names_kept_are_few_and_go_with_what_taught_them(tmp_path, store, monkeypatch):
    """Two approvals kept a trade name, a thousand trade names at most (the oldest go first); an invoice deleted
    with its lessons takes its trade name with it; approved as printed, the name is no longer taken for the
    supplier."""
    from ap_coder.core.store import vendors

    store.import_vendor_master([{"vendor_name": LEGAL, "erp_id": "10023", "gst": LISTED_GST, "status": "active"}],
                               by_erp_id=True)  # fmt: skip
    monkeypatch.setattr(vendors, "TRADE_NAMES_KEPT", 2)
    stamps = itertools.count(1)
    monkeypatch.setattr(vendors, "_now", lambda: f"2026-11-01T09:{next(stamps):02d}:00")
    names = ["Larchmont Banner Co.", "Sixpenny Print House", "Quillon Display Studio"]
    for n, name in enumerate(names):
        for k in range(3):
            assert store.remember_vendor_alias(name, LEGAL, LISTED_GST, invoice_id=10 * n + k, read_number=LISTED_GST)
    assert [bool(store.vendor_alias(name)) for name in names] == [False, True, True]
    with store._conn() as conn:
        assert [len(rows) for _, rows in vendors._all_trade_rows(conn)] == [2, 2]
    store.delete_invoice(22, forget_lessons=True)
    store.delete_invoice(21, forget_lessons=True)
    assert store.vendor_alias(names[2]) is None and store.vendor_alias(names[1])["vendor_name"] == LEGAL
    assert store.remember_vendor_alias(names[1], names[1], invoice_id=30)  # kept as printed: another business
    assert store.vendor_alias(names[1]) is None and store.vendor_key_for(names[1]) != store.vendor_key_for(LEGAL)


def _trade_page(path: Path, number: str, name: str = TRADE, subtotal: float = 612.0, footer: str = "") -> Path:
    """An invoice printing ``name``, the supplier's own GST/HST number and its due date (``footer``: a line under
    the totals)."""
    tax = round(subtotal * 0.05, 2)
    return text_pdf(path, [
        (40, 50, name, 14), (40, 70, "GST/HST No. 123456782 RT0001"), (330, 90, "Invoice No:"), (430, 90, number),
        (330, 105, "Date:"), (430, 105, "2026-10-19"), (330, 120, "Due Date:"), (430, 120, "2026-11-18"),
        (40, 300, "Description"), (450, 300, "Amount"), (40, 320, "Vinyl lettering"), (450, 320, f"{subtotal:.2f}"),
        (330, 560, "Subtotal:"), (450, 560, f"{subtotal:.2f}"), (330, 575, "GST 5%:"), (450, 575, f"{tax:.2f}"),
        (330, 595, "Total:"), (450, 595, f"{subtotal + tax:.2f}"), *([(40, 700, footer)] if footer else []),
    ])  # fmt: skip


def _chat_reading(name: str, number: str, subtotal: float) -> dict:
    """The chat model's reading of ``_trade_page``: what is printed, the name as printed."""
    tax = round(subtotal * 0.05, 2)
    return {"vendor_name": name, "gst_hst_registration_number": LISTED_GST, "invoice_number": number,
            "invoice_date": "2026-10-19", "due_date": "2026-11-18", "subtotal": subtotal, "gst": tax,
            "grand_total": round(subtotal + tax, 2)}  # fmt: skip


def _trade_name_learned(store) -> None:
    store.import_vendor_master([{"vendor_name": LEGAL, "erp_id": "10023", "gst": LISTED_GST, "status": "active"}],
                               by_erp_id=True)  # fmt: skip
    assert store.remember_vendor_alias(TRADE, LEGAL, LISTED_GST, read_number="123456782 RT0001")


# (printed twice, the rule reader reads it off the "payable to" line: "check", one notch below "likely")
@pytest.mark.parametrize(("read", "status"), [("two readers agree", "likely"), ("printed twice", "check")])
def test_a_trade_name_however_many_readings_agree_on_it_is_never_verified(tmp_path, store, read, status):
    """A trade name remembered on the supplier's GST/HST number (D-409) is never more than "likely". But the name
    found the supplier in the vendor master as one of its own names, so the name check against the master passed
    and the master's name came in verified as soon as two readings agreed on the trade name (the chat model and
    the rule reader, or the name printed again in a "payable to" line): approved with no person for a touchless
    supplier (B-3692)."""
    from ap_coder.ai.offline_coder import read_invoice
    from ap_coder.capture.supplier import AUTONOMOUS, should_auto_approve
    from ap_coder.capture.workflow import capture_invoice

    _trade_name_learned(store)
    if read == "two readers agree":
        path = _trade_page(tmp_path / "a.pdf", "HS-931", subtotal=734.0)
        capture = capture_invoice(path, _chat_reading(TRADE, "HS-931", 734.0), store=store)[0]
    else:
        path = _trade_page(tmp_path / "a.pdf", "HS-931", subtotal=734.0,
                           footer=f"Please make cheques payable to {TRADE}")  # fmt: skip
        capture = read_invoice(path, store)[0]
    name = capture.fields["vendor_name"]
    assert (name.value, name.status) == (LEGAL, status), (name.status, name.reasons)
    said = f"vendor name is {status}, not verified"
    assert should_auto_approve(AUTONOMOUS, capture, True, [], False) == (False, said)


def test_an_alike_name_ap_corrected_two_readers_agree_on_is_still_the_masters_verified(tmp_path, store):
    """A misread of the supplier's own name (D-119) is as before: two readings agreeing on it, it is the vendor
    master's name, verified by the name and the GST/HST number together."""
    from ap_coder.capture.workflow import capture_invoice

    store.import_vendor_master([{"vendor_name": LEGAL, "erp_id": "10023", "gst": LISTED_GST, "status": "active"}],
                               by_erp_id=True)  # fmt: skip
    misread = "PEMBERT0N VISUAL MED1A INC"
    assert store.remember_vendor_alias(misread, LEGAL, LISTED_GST)
    path = _trade_page(tmp_path / "a.pdf", "HS-932", misread, 856.0)
    name = capture_invoice(path, _chat_reading(misread, "HS-932", 856.0), store=store)[0].fields["vendor_name"]
    assert (name.value, name.status) == (LEGAL, "verified"), (name.status, name.reasons)


def test_a_touchless_suppliers_invoice_under_its_trade_name_goes_to_a_person(tmp_path, store):
    """End to end: the supplier touchless (its template learned from an approved invoice, 30 clean ones), its trade
    name remembered. The invoice under its own name, read alike by the chat model and the rule reader, is approved
    with no person; the same invoice under the trade name goes to a person."""
    from ap_coder.ai.offline_coder import read_invoice
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.capture.workflow import audit_pick, autonomy_decision, capture_invoice
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.store import load_sample_setup
    from tests.webclient import web_settings

    load_sample_setup(store, cost_centers=False)
    _trade_name_learned(store)
    first = _trade_page(tmp_path / "first.pdf", "HS-930", LEGAL, 505.0)
    _approve(store, first, read_invoice(first, store)[0], {})
    key = store.supplier_key_for(LEGAL, LISTED_GST)
    store.set_touchless(True, "Mia")
    store.set_touchless_limit(100_000, "Mia")
    clean = [{"field": f"f{n}", "ai_value": "a", "final_value": "a", "correct": True} for n in range(13)]
    later = dt.datetime.now() + dt.timedelta(seconds=5)  # after the approval's own
    for i in range(30):
        store.record_outcomes(key, 10_000 + i, clean, display_name=LEGAL,
                              at=(later + dt.timedelta(seconds=i)).isoformat(timespec="seconds"))  # fmt: skip
    decided, rate = {}, store.autonomy_policy().audit_rate  # (a file not picked for the audit sample)
    for name, number, subtotal in ((LEGAL, "HS-933", 612.0), (TRADE, "HS-934", 734.0)):
        # The audit sample is picked on the bytes of a file, new each time it is made: looked at once written (B-3702).
        written = (_trade_page(tmp_path / f"{number}-{n}.pdf", number, name, subtotal) for n in range(200))
        path = next(p for p in written if not audit_pick(p, rate))
        reading = _chat_reading(name, number, subtotal)
        capture, found, profile = capture_invoice(path, reading, store=store)
        tax = reading["gst"]
        coding = InvoiceCoding.model_validate({
            **{k: v for k, v in reading.items() if k != "gst"}, "vendor_name": capture.fields["vendor_name"].value,
            "currency": "CAD", "supplier_province": "AB", "ship_to_province": "AB", "tax_total": tax,
            "confidence_score": 1.0,
            "tax_lines": [{"tax_type": "GST", "province": "AB", "rate": 0.05, "taxable_amount": subtotal,
                           "tax_amount": tax}],
            "line_items": [{"line_number": 1, "description": "Vinyl lettering", "quantity": 1, "unit_price": subtotal,
                            "amount": subtotal, "predicted_gl_code": "6000", "predicted_cost_center": "CC100",
                            "taxes_applied": ["GST"]}],
        })  # fmt: skip
        _, report = finalise_coding(coding, store.reference_data(), web_settings(), store=store)
        decided[name] = autonomy_decision(store, found, profile, capture, report, path, output=coding.model_dump(),
                                          pages_read=1)  # fmt: skip
    assert found == key and decided[LEGAL]["auto"], decided[LEGAL]  # the guard below is not vacuous
    assert not decided[TRADE]["auto"] and decided[TRADE]["reason"] == "vendor name is likely, not verified"


def _small_trade_invoice(path: Path, number: str, gst: str, address: str) -> Path:
    """A small invoice under the trade name (no GST/HST number needed under $100, T-24), its number printed
    (``gst``) or not."""
    return text_pdf(path, [
        (40, 50, TRADE, 14), (40, 85, address), *([(40, 70, f"GST/HST No. {gst}")] if gst else []),
        (330, 90, "Invoice No:"), (430, 90, number), (330, 105, "Date:"), (430, 105, "2026-11-04"),
        (330, 120, "Terms: Net 30"), (40, 300, "Description"), (450, 300, "Amount"), (40, 320, "Window decals"),
        (450, 320, "18.00"), (330, 560, "Subtotal:"), (450, 560, "18.00"), (330, 575, "GST 5%:"), (450, 575, "0.90"),
        (330, 595, "Total CAD:"), (450, 595, "18.90"),
    ])  # fmt: skip


@pytest.mark.parametrize("printed", ["", "123456782 RT0001"])
def test_an_invoice_filed_by_a_trade_name_alone_is_never_bulk_approved(tmp_path, store, printed):
    """A trade name AP corrected once (D-409) files a later invoice under the supplier. One that prints no GST/HST
    number (none is needed under $100, T-24) may be another business of the same name: it was filed under the
    supplier with no finding and bulk approval approved it. It is a warning now, a person checks the supplier; one
    that prints the supplier's own number is as before (B-3697)."""
    from ap_coder.ai.pipeline import InvoicePipeline
    from ap_coder.capture.workflow import learn_from_approval
    from ap_coder.coding.bulk import bulk_approve
    from ap_coder.core.store import load_sample_setup
    from tests.webclient import web_settings

    load_sample_setup(store, cost_centers=False)
    pipe = InvoicePipeline(web_settings(), store.reference_data(), store=store)
    first = pipe.process(_trade_named(tmp_path / "a.pdf", "HS-480", "123456782 RT0001"))
    store.import_vendor_master([{"vendor_name": LEGAL, "erp_id": "10023", "gst": LISTED_GST, "status": "active"}],
                               by_erp_id=True)  # fmt: skip
    coding = {**store.get_invoice(first.invoice_id)["ai_output"], "vendor_name": LEGAL}
    for line in coding.get("line_items") or []:
        line["predicted_gl_code"] = "6000"
    store.approve_invoice(first.invoice_id, coding, "Ann")
    learn_from_approval(store, first.invoice_id, coding, actor="Ann")
    later = pipe.process(_small_trade_invoice(tmp_path / "b.pdf", "7731", printed, "9 Kettle Rd, Brooks, AB T1R 0B2"))
    invoice = store.get_invoice(later.invoice_id)
    found = {i["code"]: i for i in invoice["validation"]["issues"]}
    assert invoice["ai_output"]["vendor_name"] == LEGAL
    done = bulk_approve(store, store.reference_data(), web_settings(), [later.invoice_id], "Bob")
    if printed:  # the number confirms the business: as before
        assert "VENDOR_BY_TRADE_NAME" not in found and done["approved"] == [later.invoice_id], (found, done)
        return
    assert found["VENDOR_BY_TRADE_NAME"]["severity"] == "warning", found
    assert f"{TRADE} is the trade name AP corrected to {LEGAL}" in found["VENDOR_BY_TRADE_NAME"]["message"]
    assert done["approved"] == [] and [i for i, _ in done["skipped"]] == [later.invoice_id], done
    from ap_coder.capture.supplier import touchless_gates
    from ap_coder.coding.bulk import AFTER_PROCESSING

    assert touchless_gates([{"code": "VENDOR_BY_TRADE_NAME", "severity": "warning"}])
    assert "VENDOR_BY_TRADE_NAME" in AFTER_PROCESSING  # kept from the stored checks when today's are done again


def test_a_trade_name_that_is_another_suppliers_own_name_leaves_that_suppliers_invoices_to_it(tmp_path, store):
    """A trade name AP corrected to one supplier, on an invoice printing that supplier's GST/HST number, is also the
    name another supplier goes by in the supplier list. That supplier's own invoice printing no number was proposed
    as the first supplier: it stays the second's, by its own name. With the first supplier's number printed, the
    trade name still gives the first supplier, as AP taught (D-409, B-3703)."""
    from ap_coder.ai.offline_coder import read_invoice

    store.import_vendor_master([
        {"vendor_name": LEGAL, "erp_id": "10023", "gst": LISTED_GST, "status": "active"},
        {"vendor_name": TRADE, "erp_id": "20001", "gst": "876543216RT0001", "status": "active"},
    ], by_erp_id=True)  # fmt: skip
    assert store.remember_vendor_alias(TRADE, LEGAL, LISTED_GST, invoice_id=7, read_number="123456782 RT0001")
    own = read_invoice(_trade_named(tmp_path / "a.pdf", "HS-811"), store)[0]
    name, codes = own.fields["vendor_name"], [c.get("code") for c in own.checks]
    assert (name.value, "VENDOR_BY_TRADE_NAME" in codes) == (TRADE, False), (name.value, name.reasons, codes)
    taught = read_invoice(_trade_named(tmp_path / "b.pdf", "HS-812", "123456782 RT0001"), store)[0]
    assert taught.fields["vendor_name"].value == LEGAL


def test_an_unlike_correction_without_the_suppliers_own_gst_hst_number_is_not_remembered(tmp_path, store):
    """The number read another supplier's, none read, or the name printed the company's own: as before, an unlike
    name is not remembered (D-119, D-409)."""
    store.import_vendor_master([{"vendor_name": LEGAL, "erp_id": "10023", "gst": LISTED_GST, "status": "active"},
                                {"vendor_name": "Foothills Print Co.", "erp_id": "20001", "gst": "100000009RT0001",
                                 "status": "active"}], by_erp_id=True)  # fmt: skip
    assert not store.remember_vendor_alias(TRADE, LEGAL, LISTED_GST, read_number="100000009RT0001")
    assert not store.remember_vendor_alias(TRADE, LEGAL, LISTED_GST, read_number="")
    assert not store.remember_vendor_alias(TRADE, LEGAL, LISTED_GST)  # the number filled from the list: not read
    assert store.vendor_alias(TRADE) is None
    # The company's own name read, the supplier's number printed, AP correcting the name: not remembered either.
    from ap_coder.capture.workflow import learn_from_approval

    ours = "Maple Ridge Holdings Ltd."
    store.set_setting("our_names", ours)
    read = {"vendor_name": ours, "invoice_number": "HS-701", "invoice_date": "2026-10-19", "currency": "CAD",
            "gst_hst_registration_number": LISTED_GST, "grand_total": 420.0, "line_items": []}  # fmt: skip
    invoice_id = store.add_invoice(tmp_path / "ours.pdf", read, None)
    store.approve_invoice(invoice_id, {**read, "vendor_name": LEGAL}, "Ann")
    learn_from_approval(store, invoice_id, {**read, "vendor_name": LEGAL}, actor="Ann")
    assert store.vendor_alias(ours) is None
    # another GST/HST account of the supplier's business is its own
    assert store.remember_vendor_alias(TRADE, LEGAL, LISTED_GST, read_number="123456782 RT0002")


# --- What an approval teaches the template: a bulk approval, a withdrawn one -------------------------------------


def _numbered(path: Path, number: str, date: str, stub: bool = False) -> Path:
    return text_pdf(path, [
        (40, 50, "Acme Supply Ltd."), (330, 90, "Invoice No:"), (430, 90, number),
        (330, 105, "Date:"), (430, 105, date),
        *([(330, 700, "Remit with invoice"), (460, 700, number)] if stub else []),
        (330, 560, "Total:"), (450, 560, "100.00"),
    ])  # fmt: skip


def _read(store, path: Path):
    from ap_coder.capture.workflow import capture_invoice

    return capture_invoice(path, {"vendor_name": "Acme Supply Ltd."}, store=store)[0]


def _variants(store, field: str) -> list:
    from ap_coder.capture.supplier import Template

    template = Template.from_dict((store.get_supplier_profile(store.supplier_key_for("Acme Supply Ltd.")) or {})
                                  .get("template"))  # fmt: skip
    return template.fields.get(field, [])


def test_an_untouched_bulk_approval_does_not_vouch_for_a_spot(tmp_path, store):
    """Approved in bulk, nobody opened the invoice: its values are what was proposed, right or wrong, and nobody
    confirmed one. It taught the template like a reviewed approval, so a spot of a value printed twice (vouched for
    after two approvals in a row) was vouched for by an approval nobody looked at."""
    from ap_coder.capture.types import UNSETTLED

    a = _numbered(tmp_path / "a.pdf", "INV-100", "2026-09-01", stub=True)
    _approve(store, a, _read(store, a), {"invoice_number": "INV-100"})
    b = _numbered(tmp_path / "b.pdf", "INV-101", "2026-09-08", stub=True)
    _approve(store, b, _read(store, b), {}, bulk=True)
    spots = _variants(store, "invoice_number")
    assert spots and not any(v.vouched for v in spots)
    c = _numbered(tmp_path / "c.pdf", "INV-102", "2026-09-15", stub=True)
    from ap_coder.capture.supplier import apply_template

    profile = store.get_supplier_profile(store.supplier_key_for("Acme Supply Ltd."))
    assert all(UNSETTLED in r.method for r in apply_template(profile["template"], _layout(c))["invoice_number"])
    _approve(store, c, _read(store, c), {})  # a person approved it: the spots are vouched for now
    assert any(v.vouched for v in _variants(store, "invoice_number"))


def test_withdrawing_an_approval_takes_back_its_teaching_after_a_later_approval(tmp_path, store, tmp_path_factory):
    """The clerk clicked the date for the invoice number and approved; the next invoice was approved before a second
    look caught it. The withdrawal put nothing back ("kept: a later approval changed the vendor's layout"): the right
    spot kept the label and the misses the wrong value gave it. What the withdrawn approval taught is taken back: the
    template is learned again from the later approvals, as if it had never been approved."""
    from ap_coder.capture import build_layout
    from ap_coder.capture.supplier import _find_spans
    from ap_coder.capture.workflow import learn_from_approval
    from ap_coder.core.store import Store

    pages = [_numbered(tmp_path / f"{n}.pdf", f"INV-{100 + n}", f"2026-09-{n + 1:02d}") for n in range(3)]
    _approve(store, pages[0], _read(store, pages[0]), {"invoice_number": "INV-100"})
    # The slip: the invoice date's words taught as the invoice number.
    words = _find_spans(build_layout(pages[1], ocr=False), "invoice_date", "2026-09-02")[0][1]
    capture = _read(store, pages[1])
    proposed = {f: fr.value for f, fr in capture.fields.items() if fr.value not in (None, "")}
    slip = store.add_invoice(pages[1], {**proposed, "line_items": []}, None)
    store.save_capture(slip, capture.to_dict())
    coding = {**proposed, "invoice_number": "2026-09-02", "line_items": []}
    store.approve_invoice(slip, coding, "Ann")
    learn_from_approval(store, slip, coding, actor="Ann", taught={"invoice_number": [w.box for w in words]})
    _approve(store, pages[2], _read(store, pages[2]), {"invoice_number": "INV-102"})  # AP corrected it
    store.reopen(slip, "Ann", "the wrong words were taught")

    # As if the slip had never been approved: the first and the third invoices only.
    other = Store(tmp_path_factory.mktemp("clean") / "s.db")
    for n in (0, 2):
        _approve(other, pages[n], _read(other, pages[n]), {"invoice_number": f"INV-{100 + n}"})

    def record(s):
        return sorted(
            (v.count, v.settled, v.streak, v.missed, (v.anchor.text if v.anchor else ""))
            for v in _variants(s, "invoice_number")
        )

    assert record(store) == record(other)
    assert "taken back" in str(store.events(actions=["reopened"])[0]["detail"])


def test_two_dates_side_by_side_are_never_read_as_one(tmp_path):
    """A header grid prints "September 10, 2025" and the due date "October 10, 2025" side by side: the template learned
    the due date on "10, 2025 October" (the invoice date's day and year, the due date's month) and read the due date as
    that text, not a date (bench learn, bilingual supplier, invoices 24, 25 and 30: worse than without the template)."""
    from ap_coder.capture.supplier import date_candidates

    months = ["February", "March", "May", "June", "July", "August", "September"]

    def invoice(n: int) -> Path:
        dated, due = f"{months[n]} {10 + n}, 2025", f"{months[n + 1]} {10 + n}, 2025"
        return text_pdf(tmp_path / f"d{n}.pdf", [
            (40, 50, "Contoso Ltd."), (60, 250, "DATE / Date de facturation"), (160, 250, "Date Due / Échéance"),
            (60, 264, dated), (60 + pymupdf.get_text_length(dated, fontsize=10) + 18, 264, due),
        ])  # fmt: skip

    template = None
    for n in range(6):
        layout = _layout(invoice(n))
        for reading in (apply_template(template, layout).get("due_date") or []) if template else []:
            assert date_candidates(reading.raw) and str(reading.value)[4:5] == "-"  # a date, never words
        dated, due = (f"2025-{[2, 3, 5, 6, 7, 8, 9][k]:02d}-{10 + n:02d}" for k in (n, n + 1))
        template = learn(template, layout, {"invoice_date": (dated, None), "due_date": (due, None)})
    for variant in template.fields["due_date"]:
        assert all(not p.startswith("9") for p in variant.shape.patterns)  # learned on the due date's own words
    assert date_candidates("10, 2025 October") == [] and date_candidates("2025 March 15,") == []
    assert date_candidates("March 15, 2025")[0][0] == "2025-03-15" and date_candidates("15 mars 2025")


def test_a_misread_name_ap_approved_so_twice_more_is_vouched_for(tmp_path, store):
    """D-119 said a corrected vendor name is likely until AP has approved it so twice, but nothing ever made it
    verified: the page cannot vouch for it (it prints the misread), so the vendor could never skip review, however
    long its record. Read exactly as before and confirmed twice since the correction, it is verified."""
    from ap_coder.ai.offline_coder import read_invoice

    statuses = []
    for n in range(5):
        path = _misread_invoice(tmp_path / f"{n}.pdf", f"NW-{1000 + n}", "100.00")
        capture = read_invoice(path, store)[0]
        statuses.append((capture.fields["vendor_name"].value, capture.fields["vendor_name"].status))
        _approve(store, path, capture, {"vendor_name": NAME})
    assert statuses[1] == (NAME, "likely") and statuses[2] == (NAME, "likely")  # corrected once, then once more
    assert statuses[3] == (NAME, "verified") and statuses[4] == (NAME, "verified")


def test_the_value_on_the_line_below_the_learned_spot_is_no_rival_reading(tmp_path, store):
    """A US vendor prints "Date:" and, on the line right below, "Pay By:": the template read the invoice date at its
    learned spot, and the due date on the next line as a second reading close enough to cast doubt, so the date was to
    check on every invoice and the vendor could never skip review. With its label found, a value is read on the
    label's own line."""
    from ap_coder.ai.offline_coder import read_invoice

    def invoice(n: int) -> Path:
        return text_pdf(tmp_path / f"{n}.pdf", [
            (40, 50, "Lone Pine Tools Inc.", 14), (40, 90, "Invoice No."), (120, 90, f"LP-{300 + n}"),
            (40, 102, "Date:"), (120, 102, f"May {10 + n}, 2025"),
            (40, 114, "Pay By"), (120, 114, f"Jun {20 + n}, 2025"),
            (40, 300, "Description"), (450, 300, "Amount"), (40, 320, "Wrenches"), (450, 320, "90.00"),
            (330, 560, "Subtotal:"), (450, 560, "90.00"), (330, 590, "Total:"), (450, 590, "90.00")])  # fmt: skip

    for n in range(3):
        capture = read_invoice(invoice(n), store)[0]
        _approve(store, tmp_path / f"{n}.pdf", capture, {"invoice_date": f"2025-05-{10 + n}"})
    date = read_invoice(invoice(3), store)[0].fields["invoice_date"]
    assert date.value == "2025-05-13" and date.status == "verified", (date.status, date.reasons)
    assert not any(k.startswith("other:") for k in date.sources)


def test_a_total_tax_the_page_does_not_print_stays_worked_out_from_the_taxes(tmp_path, store):
    """The vendor prints HST alone, no total tax (bench supplier 16, "minimal courier"): the total tax was worked out
    from the HST (verified), until the template, taught the approved total tax at the HST's spot, read it there alone:
    likely, so the invoice could not skip review."""
    import datetime as dt

    from ap_coder.ai.offline_coder import read_invoice
    from ap_coder.bench.generator import make_stream_case
    from ap_coder.bench.learning import approved_values

    statuses = []
    for i in range(5):
        case = make_stream_case(tmp_path / "cases", 1, 16, i)
        today = dt.date.fromisoformat(case.truth["fields"]["invoice_date"]["value"]) + dt.timedelta(days=3)
        capture = read_invoice(case.path, store, today=today)[0]
        statuses.append(capture.fields["tax_total"].status)
        _approve(store, case.path, capture, approved_values(case.truth, capture))
    assert statuses == ["verified"] * 5, statuses


def test_a_label_after_the_previous_columns_hash_is_found_where_it_is_printed(tmp_path, store):
    """The vendor prints its header as columns, "P.O. #" then "Terms", in two arrangements (bench supplier 9,
    "remittance stub"). Where "Terms" came right after the "#", the label was found as "# Terms", its box starting at
    the "#": the value was looked for under the P.O. column, the terms read by the rules alone (likely), and the
    invoice could not skip review."""
    import datetime as dt

    from ap_coder.ai.offline_coder import read_invoice
    from ap_coder.bench.generator import make_stream_case
    from ap_coder.bench.learning import approved_values

    statuses = []
    for i in range(9):
        case = make_stream_case(tmp_path / "cases", 1, 9, i)
        today = dt.date.fromisoformat(case.truth["fields"]["invoice_date"]["value"]) + dt.timedelta(days=3)
        capture = read_invoice(case.path, store, today=today)[0]
        statuses.append(capture.fields["payment_terms"].status)
        _approve(store, case.path, capture, approved_values(case.truth, capture))
    assert statuses[3:] == ["verified"] * 6, statuses
