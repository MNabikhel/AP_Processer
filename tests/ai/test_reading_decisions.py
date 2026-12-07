"""Regression tests for bugs found by the reading-and-decisions bug sweep: each one reproduces a bug that was
real (a wrong value shown as right, a wrong message, an invoice approved without a person when it should not be),
so it is never made again."""

from dataclasses import replace
from pathlib import Path

import pymupdf

from ap_coder.ai.pipeline import InvoicePipeline
from ap_coder.core.config import Settings
from ap_coder.core.store import Store


def _pdf(path: Path, pages: list[list[str | tuple[float, str]]]) -> Path:
    """A digital PDF: each page's lines, one under the other (a (x, text) pair is set at that x)."""
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page(width=612, height=792)
        y = 50.0
        for line in lines:
            x, text = line if isinstance(line, tuple) else (50.0, line)
            if text:
                page.insert_text((x, y), text, fontsize=10)
            y += 14
    doc.save(path)
    return path


def _offline(tmp_path: Path, reference) -> tuple[InvoicePipeline, Store]:
    s = Settings()
    store = Store(tmp_path / "ap.db")
    return InvoicePipeline(replace(s, llm=replace(s.llm, provider="off")), reference, store=store), store


def test_a_currency_assumed_from_a_us_address_is_said_as_assumed_not_as_cad(tmp_path, reference):
    """A US supplier's invoice that prints no currency is coded in US dollars (``default_currency``), and the review
    screen said "no currency printed: taken as CAD" (info), the opposite of what an approval posts."""
    pdf = _pdf(tmp_path / "us.pdf", [[
        "Acme Widgets Inc.", "100 Main Street, Buffalo, NY 14201", "", "INVOICE", "Invoice No: AW-5521",
        "Invoice Date: 2026-09-15", "Bill To: Northern Foods Ltd, 12 King St W, Toronto, ON M5H 1A1", "",
        "Description            Qty   Unit Price    Amount", "Widgets                 10       25.00      250.00", "",
        (300, "Subtotal  250.00"), (300, "Total  250.00"),
    ]])  # fmt: skip
    pipe, _store = _offline(tmp_path, reference)
    result = pipe.process(pdf)
    assert result.ok, result.error
    assert result.output["currency"] == "USD"
    (issue,) = [i for i in result.report.issues if i.code == "CURRENCY_NOT_FOUND"]
    assert issue.severity == "warning" and "USD" in issue.message and "CAD" not in issue.message


def test_a_credit_lines_quantity_and_unit_price_are_read_with_the_credits_sign(tmp_path):
    """A credit note's row "Returned pallets 4 50.00 200.00 CR" was read as 4 at 4.00 (the quantity taken for the
    unit price too): quantity x price was only ever matched against a positive amount, so a negative line never
    found its price. The coded line then posted a unit price of 4.00 and the review warned LINE_MATH."""
    from ap_coder.capture import build_layout
    from ap_coder.capture.reader import read_line_items

    pdf = _pdf(tmp_path / "credit.pdf", [[
        "Harbour Supply Ltd.", "CREDIT NOTE", "", "Description            Qty   Unit Price    Amount",
        "Returned pallets          4       50.00      200.00 CR",
        "Returned crates           2       25.00      (50.00)",
        "Damaged drums             3      -10.00      -30.00", "", (300, "Subtotal  280.00 CR"),
    ]])  # fmt: skip
    items = [(li.description, li.quantity, li.unit_price, li.amount) for li in read_line_items(build_layout(pdf))]
    assert items == [("Returned pallets", 4.0, -50.0, -200.0), ("Returned crates", 2.0, -25.0, -50.0),
                     ("Damaged drums", 3.0, -10.0, -30.0)]  # fmt: skip


_FRENCH = ["FACTURE FL-2026-0042", "Fournitures Laval Inc.", "Papier A4 12 42,25 $ 507,00 $",
           "Toner 4 155,15 $ 620,60 $", "Bureau 2 1 234,56 $ 2 469,12 $", "Livraison 1 125,00 $ 125,00 $",
           "Sous-total 3 721,72 $", "TPS (5 %) 186,09 $", "TVQ (9,975 %) 371,24 $", "Total 4 279,05 $"]  # fmt: skip


def test_figures_are_read_in_french_and_european_formats():
    """ "1 234,56 $" was counted as the figure 234 (and "42,25" not at all): the figures of a French invoice were
    fragments, so the page reader's figure-by-figure comparison measured nothing on them."""
    from decimal import Decimal

    from ap_coder.ai.figures import compare_figures, figures

    found = figures("\n".join(_FRENCH) + "\nNetto 1.234,56 EUR\nTotal 1 050.00")
    for amount in ("42.25", "507.00", "1234.56", "2469.12", "3721.72", "186.09", "4279.05", "1050.00"):
        assert Decimal(amount) in found, amount
    assert Decimal("234") not in found and Decimal("279") not in found
    assert figures("Total 1,234.56 and 3,907.81") == {
        Decimal("1234.56"): ["1,234.56"],
        Decimal("3907.81"): ["3,907.81"],
    }
    misread = compare_figures("Total 4 279,05 $", "Total 4 279,65 $")
    assert misread.confirmed == 0 and misread.differ == [("4 279,65", "4 279,05")]


def test_a_french_pdf_whose_hidden_text_is_not_the_page_fails_the_check(tmp_path):
    """The edited-PDF check (``TEXT_LAYER_MATCHES_PAGE``) passed a French invoice whose hidden subtotal and total
    differ from the page ("the page as printed shows 13 of the 13 figures"): its figures were never compared."""
    import datetime as dt

    from ap_coder.capture import analyze

    pdf = _pdf(tmp_path / "fr.pdf", [list(_FRENCH)])
    today = dt.date(2026, 10, 1)
    same = analyze(pdf, ocr=False, page_text=["\n".join(_FRENCH)], today=today)
    check = next(c for c in same.checks if c["code"] == "TEXT_LAYER_MATCHES_PAGE")
    assert check["ok"] and check["confirmed"] == check["figures"] >= 8, check
    printed = "\n".join(_FRENCH).replace("3 721,72", "2 721,72").replace("4 279,05", "3 279,05")
    tampered = analyze(pdf, ocr=False, page_text=[printed], today=today)
    check = next(c for c in tampered.checks if c["code"] == "TEXT_LAYER_MATCHES_PAGE")
    assert not check["ok"] and set(check["fields"]) >= {"subtotal", "grand_total"}, check


def test_a_page_the_page_reader_wrote_nothing_real_for_is_not_counted_as_read(tmp_path, monkeypatch):
    """A page OCR finds words on, for which OvisOCR2 wrote only a page number or its pangram, is read as blank: the
    page reader did not read it. It was still counted as read, so a two-page invoice whose second page it never
    read passed the "every page read by the page reader" gate and could be approved without a person."""
    import json

    from ap_coder.ai import page_reader, page_worker
    from ap_coder.ai.figures import PAGE_BREAK
    from ap_coder.ai.pipeline import autonomy_decision
    from ap_coder.core.config import PageReaderSettings
    from ap_coder.core.store import load_sample_setup
    from tests.conftest import SAMPLES

    model, stem = "ath-maas_ovisocr2", "northwind_ON_HST_NW-2026-0912"  # two pages
    s = Settings()
    settings = replace(s, llm=replace(s.llm, provider="off"), page_reader=PageReaderSettings())
    store = Store(tmp_path / "ap.db")
    load_sample_setup(store)
    store.set_setting(page_worker.TEST_KEY, json.dumps({"model": model, "ok": True, "fields_right": 9,
                                                        "fields_total": 9}))  # fmt: skip
    status = page_reader.ReaderStatus(reachable=True, lm_studio=True, model=model, document_reader=True,
                                      state="downloaded", candidates=[model], note="")  # fmt: skip
    first_page = (SAMPLES / f"{stem}.md").read_text(encoding="utf-8").split(PAGE_BREAK)[0]
    monkeypatch.setattr(page_reader, "reader_status", lambda settings, use_cache=True: status)
    monkeypatch.setattr(page_reader, "load_reader", lambda settings, model=None: "")
    monkeypatch.setattr(page_reader, "read_document", lambda *a, **k: page_reader.PageReading(
        model=model, pages=[first_page, "The quick brown fox jumps over the lazy dog."], seconds=[90.0, 80.0],
        page_count=2))  # fmt: skip
    monkeypatch.setattr(page_worker, "blank_pages", lambda settings, path: (set(), 2))  # OCR found words on both
    decided = []

    def spy(*args, **kwargs):
        decided.append(kwargs.get("pages_read"))
        return autonomy_decision(*args, **kwargs)

    monkeypatch.setattr("ap_coder.ai.pipeline.autonomy_decision", spy)
    result = InvoicePipeline(settings, store.reference_data(), store=store).process(SAMPLES / f"{stem}.pdf")
    assert result.ok and result.capture.page_count == 2
    outcome = page_worker.read_one(settings, store)
    assert outcome.status == "done", outcome
    assert decided[-1] == 1  # one of its two pages read


def _touchless_supplier(tmp_path, ground_truth):
    """A store with touchless processing on, and the ground truth's supplier touchless: 30 clean reviewed invoices
    (one of them stored, approved)."""
    from ap_coder.capture.supplier import AUTONOMOUS

    store = Store(tmp_path / "ap.db")
    store.set_touchless(True, "Mia")
    store.set_touchless_limit(1_000_000, "Mia")
    old = {**ground_truth, "invoice_number": "OLD-1", "invoice_date": "2025-06-01", "po_number": ""}
    store.approve_invoice(store.add_invoice(tmp_path / "first.pdf", old, {}), old, "jane")
    key = store.supplier_key_for(ground_truth["vendor_name"], ground_truth["gst_hst_registration_number"])
    clean = [{"field": f"f{n}", "ai_value": "a", "final_value": "a", "correct": True} for n in range(13)]
    for i in range(30):
        store.record_outcomes(key, 1000 + i, clean, display_name=ground_truth["vendor_name"],
                              at=f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}")  # fmt: skip
    store.sync_autonomy(key)
    assert store.get_supplier_profile(key)["state"] == AUTONOMOUS
    return store


def _decision(store, doc, reference, tmp_path):
    """The touchless decision on ``doc``, read with every header field verified and every check passed."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.capture.types import CaptureResult, FieldResult
    from ap_coder.capture.workflow import audit_pick, autonomy_decision
    from ap_coder.coding.validation import ERROR
    from ap_coder.core.schema import InvoiceCoding

    _, report = finalise_coding(InvoiceCoding.model_validate(doc), reference, Settings(), store=store)
    report.issues = [i for i in report.issues if i.severity != ERROR]  # the sample's GL codes: not what is tested
    path = next(p for n in range(200) if not audit_pick(p := tmp_path / f"inv{n}.pdf", 0.05))
    fields = {name: FieldResult(name, doc[name], 0.99, "verified") for name in
              ("vendor_name", "invoice_number", "invoice_date", "grand_total", "subtotal")}  # fmt: skip
    capture = CaptureResult(fields, checks=[{"code": "TOTALS_ADD_UP", "ok": True, "detail": ""}], page_count=1)
    key = store.supplier_key_for(doc["vendor_name"], doc["gst_hst_registration_number"])
    return autonomy_decision(store, key, store.get_supplier_profile(key), capture, report, path, output=doc,
                             pages_read=1)  # fmt: skip


def test_another_vendor_name_on_a_touchless_suppliers_gst_number_needs_a_person(tmp_path, ground_truth, reference):
    """The supplier's record is kept by its GST/HST business number: an invoice under a vendor name never seen before
    that prints a touchless supplier's GST/HST number took that supplier's record and was approved without a person
    (VENDOR_NEW was only worth knowing). A name never approved before always goes to a person."""
    store = _touchless_supplier(tmp_path, ground_truth)
    own = _decision(store, {**ground_truth, "invoice_number": "NEW-2"}, reference, tmp_path)
    assert own["auto"], own  # its own name: touchless
    other = {**ground_truth, "invoice_number": "NEW-3", "vendor_name": "Northwind Payments Centre"}
    decision = _decision(store, other, reference, tmp_path)
    assert not decision["auto"], decision
    assert decision["reason"] == "always a person: no invoice under this vendor name was approved before"
    # With a vendor master: the name is not in it, only the GST/HST number is.
    row = {"vendor_name": ground_truth["vendor_name"], "gst": ground_truth["gst_hst_registration_number"],
           "status": "active", "status_given": False, "erp_id": "V100", "terms": None, "default_gl": None}  # fmt: skip
    store.import_vendor_master([row])
    key = store.supplier_key_for(ground_truth["vendor_name"], ground_truth["gst_hst_registration_number"])
    clean = [{"field": f"f{n}", "ai_value": "a", "final_value": "a", "correct": True} for n in range(13)]
    for i in range(30):  # the supplier's record under its vendor master id
        store.record_outcomes(key, 2000 + i, clean, display_name=ground_truth["vendor_name"],
                              at=f"2026-01-02T00:{i // 60:02d}:{i % 60:02d}")  # fmt: skip
    assert _decision(store, {**ground_truth, "invoice_number": "NEW-4"}, reference, tmp_path)["auto"]
    decision = _decision(store, {**other, "invoice_number": "NEW-5"}, reference, tmp_path)
    assert not decision["auto"] and "only its GST/HST number" in decision["reason"], decision


def test_an_invoice_that_does_not_match_its_purchase_order_needs_a_person(tmp_path, ground_truth, reference):
    """PO matching only warns (PO_UNKNOWN, PO_NOT_RECEIVED, PO_OVER_BILLED...), and touchless processing let
    warnings through: a touchless supplier's invoice quoting a PO that is not in the list, or billing goods not yet
    received, was approved without a person. A purchase-order exception always goes to a person."""
    store = _touchless_supplier(tmp_path, ground_truth)

    def po(number: str, received: bool) -> list[dict]:
        return [{"po_number": number, "vendor_name": ground_truth["vendor_name"], "line_number": li["line_number"],
                 "description": li["description"], "quantity": li["quantity"], "unit_price": li["unit_price"],
                 "amount": li["amount"], "received_quantity": li["quantity"] if received else 0, "gl_code": "",
                 "cost_center": "", "status": "open"} for li in ground_truth["line_items"]]  # fmt: skip

    store.import_purchase_orders(po("PO-70001", received=True) + po("PO-70002", received=False))
    matched = _decision(store, {**ground_truth, "invoice_number": "NEW-7", "po_number": "PO-70001"}, reference,
                        tmp_path)  # fmt: skip
    assert matched["auto"], matched  # matches its PO, ordered and received: touchless
    for number, po_number in (("NEW-8", "PO-55555"), ("NEW-9", "PO-70002")):  # not in the list; not received
        decision = _decision(store, {**ground_truth, "invoice_number": number, "po_number": po_number}, reference,
                             tmp_path)  # fmt: skip
        assert decision == {"state": "autonomous", "auto": False, "audit": False,
                            "reason": "always a person: it does not match its purchase order"}, decision  # fmt: skip


def _billed(account_lines: list[str], number: str) -> list[str | tuple[float, str]]:
    return ["Harbour Supply Ltd.", "77 Water St, Halifax, NS B3H 1A1", "HST No. 123456782 RT0001", "", "INVOICE",
            f"Invoice No: {number}", "Invoice Date: 2026-09-20", "Bill To: Northern Foods Ltd, 1 Main St, Halifax, NS",
            "", "Description            Qty   Unit Price    Amount",
            "Pallets                   4       50.00      200.00", "", (300, "Subtotal  200.00"),
            (300, "HST 14%    28.00"), (300, "Total     228.00"), "",
            "Remit by EFT within 30 days. Customer account No: 45521", *account_lines]  # fmt: skip


def test_a_changed_bank_account_is_found_without_an_ai_model(tmp_path, reference):
    """The bank account an invoice asks to be paid into was only ever read by the AI coder: offline (the local
    reader, no model) it was always blank, so VENDOR_BANK_CHANGED, a payment-fraud signal that always needs a person,
    could never be raised, and a touchless supplier's invoice with new banking details went through untouched."""
    pipe, store = _offline(tmp_path, reference)
    usual = ["Banking details for EFT:", "Transit 12345  Institution 004  Account 1234567"]
    first = pipe.process(_pdf(tmp_path / "a.pdf", [_billed(usual, "HS-1001")]))
    assert first.ok and "1234567" in first.output["remit_bank_account"]
    store.approve_invoice(first.invoice_id, first.output, "jane")
    same = pipe.process(_pdf(tmp_path / "b.pdf", [_billed(usual, "HS-1002")]))
    assert "VENDOR_BANK_CHANGED" not in {i.code for i in same.report.issues}
    changed = ["Banking details for EFT:", "Transit 99881  Institution 010  Account 7654321"]
    fraud = pipe.process(_pdf(tmp_path / "c.pdf", [_billed(changed, "HS-1003")]))
    assert "VENDOR_BANK_CHANGED" in {i.code for i in fraud.report.issues}


def test_bank_details_are_read_only_where_the_page_gives_them():
    from ap_coder.ai.offline_coder import bank_details

    assert (
        bank_details("Remit by EFT within 30 days.\nCustomer account No: 45521\n100 Bank Street, Ottawa K1P 5N2") == ""
    )
    assert bank_details("Deposit on order 1 500.00 1,500.00\nWire harness 12 45.00 540.00\nEFT fee 1 2.50 2.50") == ""
    assert bank_details("IBAN: GB29 NWBK 6016 1331 9268 19") == "IBAN: GB29 NWBK 6016 1331 9268 19"
    assert bank_details("Paiement par virement : transit 12345, institution 815, compte 1234567") == (
        "virement : transit 12345, institution 815, compte 1234567"
    )


def test_days_in_a_late_interest_clause_are_not_the_net_days():
    """ "Due on receipt. Interest of 2% per month on accounts over 30 days" (common on Canadian invoices) was read
    as net 30: the due date came out 30 days late. Days in a late-payment clause say when interest starts."""
    from ap_coder.coding.terms import parse_terms, payment

    for printed in ("Payable upon receipt, interest 2% per month after 30 days",
                    "Due on receipt; 2% per month charged on overdue accounts over 30 days"):  # fmt: skip
        terms = parse_terms(printed)
        assert terms.on_receipt and terms.net_days == 0, printed
        assert str(payment({"payment_terms": printed, "invoice_date": "2026-01-15"}).due) == "2026-01-15"
    assert parse_terms("Net 30 days, interest 1.5% per month after 60 days").net_days == 30
    assert parse_terms("Net 30 days upon receipt of invoice").net_days == 30


def _listed(store: Store, *suppliers: tuple[str, str, str]) -> None:
    """The vendor master: (name, supplier number, GST/HST number) each."""
    store.import_vendor_master([{"vendor_name": name, "erp_id": number, "gst": gst, "status": "active"}
                                for name, number, gst in suppliers], by_erp_id=True)  # fmt: skip


def test_the_gst_hst_number_of_one_supplier_on_file_names_the_supplier_the_page_does_not(tmp_path, reference):
    """B-2643: the supplier's name only in its logo, its GST/HST number printed and read right, that number one
    supplier's in the supplier list: the supplier was not found ("not found by name in the vendor master, but ..."
    was only worth knowing). The number names it, for a person to see; a name read that is another supplier's in the
    list is checked, both named."""
    from tests.pdfs import ONE_ROW_GST, ONE_ROW_SUPPLIER, one_row_totals

    pipe, store = _offline(tmp_path, reference)
    _listed(store, (ONE_ROW_SUPPLIER, "4471001", ONE_ROW_GST), ("Foothills Print Co.", "4471002", "100000009RT0001"))
    result = pipe.process(one_row_totals(tmp_path, "logo.pdf", supplier=False, customer="beside"))
    fr = result.capture.fields["vendor_name"]
    assert result.output["vendor_name"] == ONE_ROW_SUPPLIER and fr.status == "likely"
    assert any("GST/HST number 123456782RT0001" in r for r in fr.reasons)
    assert "VENDOR_MATCHED_BY_TAX_NUMBER" not in {i.code for i in result.report.issues}
    _listed(store, (ONE_ROW_SUPPLIER, "4471001", "100000009RT0001"), ("Foothills Print Co.", "4471002", ONE_ROW_GST))
    fr = pipe.process(one_row_totals(tmp_path, "named.pdf")).capture.fields["vendor_name"]
    assert fr.value == ONE_ROW_SUPPLIER and fr.status == "check"
    assert any("is Foothills Print Co.'s in the supplier list" in r for r in fr.reasons)


def test_the_companys_own_name_is_never_the_supplier(tmp_path, reference):
    """B-2642: the customer's name and address with no label over them (an envelope's window), the supplier's name
    only in its logo: the company AP Coder works for was read as the supplier. Its own names (Settings → Review) are
    never the supplier: the supplier its GST/HST number is, or none for a person to fill."""
    from tests.pdfs import ONE_ROW_CUSTOMER, ONE_ROW_GST, ONE_ROW_SUPPLIER, one_row_totals

    pipe, store = _offline(tmp_path, reference)
    store.set_setting("our_names", f"{ONE_ROW_CUSTOMER.upper()}\nMaple Ridge Holdings")
    result = pipe.process(one_row_totals(tmp_path, "ours.pdf", supplier=False, customer="unlabelled"))
    assert not result.output["vendor_name"] and result.capture.fields["vendor_name"].status == "missing"
    _listed(store, (ONE_ROW_SUPPLIER, "4471001", ONE_ROW_GST))
    result = pipe.process(one_row_totals(tmp_path, "ours2.pdf", supplier=False, customer="unlabelled"))
    assert result.output["vendor_name"] == ONE_ROW_SUPPLIER


def test_the_suppliers_letterhead_or_remit_to_level_with_bill_to_still_names_the_supplier(tmp_path, reference):
    """B-2781: the supplier's letterhead level with "BILL TO:", or its "Remit Payment To" beside "Bill To" (its name
    only in its logo), was read as the customer's block (B-2642): no supplier (MISSING_VENDOR), though the vendor
    master lists it by name and GST/HST number, and the number only "may be the customer's"."""
    from tests.pdfs import ONE_ROW_GST, ONE_ROW_SUPPLIER, supplier_beside_bill_to

    pipe, store = _offline(tmp_path, reference)
    _listed(store, (ONE_ROW_SUPPLIER, "4471001", ONE_ROW_GST), ("Foothills Print Co.", "4471002", "100000009RT0001"))
    for name, label, heading, named in (("letterhead.pdf", "BILL TO:", "", True),
                                        ("remit.pdf", "Bill To", "Remit Payment To", False)):  # fmt: skip
        result = pipe.process(supplier_beside_bill_to(tmp_path, name, label, heading, top=False, named=named))
        fields = result.capture.fields
        assert result.output["vendor_name"] == ONE_ROW_SUPPLIER, name
        assert fields["vendor_name"].status in ("likely", "verified")
        assert fields["gst_hst_registration_number"].status == "verified"
        assert "MISSING_VENDOR" not in {i.code for i in result.report.issues}


def test_a_form_of_bare_labels_never_makes_the_customer_the_supplier(tmp_path, reference):
    """B-2782: "Sold To" over "Address" and "Customer No." (or "Bill To" over "Facturer à"), no colons, the customer's
    block in a column far to their right, the supplier's name only in its logo and not in the supplier list: the
    customer, the company AP Coder works for, was the supplier ("likely", nothing to say it is the customer). As
    before B-2781: no supplier, for a person to fill."""
    from tests.pdfs import ONE_ROW_CUSTOMER, customer_beside_label

    pipe, _store = _offline(tmp_path, reference)
    values = (ONE_ROW_CUSTOMER, "200 Ridge Road SW", "Calgary AB T2P 1J9", "10045")
    for name, labels in (("sold.pdf", ("Sold To", "Address", "", "Customer No.")),
                         ("bill.pdf", ("Bill To", "Facturer à", "", "Account No."))):  # fmt: skip
        result = pipe.process(customer_beside_label(tmp_path, name, list(zip(labels, values, strict=True))))
        assert result.output["vendor_name"] != ONE_ROW_CUSTOMER, name
        assert result.capture.fields["vendor_name"].status == "missing", name
        assert "MISSING_VENDOR" in {i.code for i in result.report.issues}


def test_a_customer_id_in_the_customers_block_keeps_the_place_of_supply(tmp_path, reference):
    """B-2785: "Cust. ID 10045" under the customer's name was read as a US address (Idaho and its ZIP code): an Ontario
    supplier's GST and PST on a supply to Regina were checked as a supply outside Canada, four warnings for nothing
    (HST not charged, the tax for another province, the tax regime twice)."""
    from tests.pdfs import text_pdf

    pipe, _store = _offline(tmp_path, reference)
    result = pipe.process(text_pdf(tmp_path / "id.pdf", [
        (50, 50, "Great Lakes Mechanical Inc.", 14), (50, 68, "645 King St W, Toronto, ON M5V 2T6"),
        (50, 82, "GST/HST No. 123456782 RT0001"), (400, 50, "INVOICE", 14), (400, 70, "Invoice #: 118204"),
        (400, 84, "Invoice Date: 2026-09-14"), (50, 130, "Sold To:"), (50, 144, "Kestrel Foods Ltd."),
        (50, 158, "Cust. ID 10045"), (50, 172, "5609 Industrial Pkwy"), (50, 186, "Regina, SK S4P 3Y2"),
        (50, 260, "Description"), (500, 260, "Amount"), (50, 276, "Service call"), (500, 276, "100.00"),
        (400, 340, "Subtotal"), (500, 340, "100.00"), (400, 354, "GST 5%"), (500, 354, "5.00"), (400, 368, "PST 6%"),
        (500, 368, "6.00"), (400, 382, "Total"), (500, 382, "111.00"),
    ]))  # fmt: skip
    assert result.output["ship_to_province"] == "SK"
    codes = {i.code for i in result.report.issues}
    assert not codes & {"HST_NOT_CHARGED", "TAX_PROVINCE_DIFFERS", "TAX_REGIME_MISMATCH"}, codes


def test_the_freight_of_a_totals_table_of_one_row_is_a_jd_edwards_line_of_its_own(tmp_path, reference):
    """B-2639: the freight of "Line-Item Total | Freight Amount | ... | Amount Due:" over one row of amounts was not
    read, so it was on no line and JD Edwards would get 656.50 taxed. It is a line of its own, taxed with the goods:
    the voucher has three lines, 688.50 taxed, 34.43 of tax, 722.93."""
    from ap_coder.erp import jde_keying, jde_prototype, jde_review, jde_settings
    from tests.erp.test_jde_gl_mode import coded
    from tests.pdfs import one_row_totals

    pipe, _store = _offline(tmp_path, reference)
    out = dict(pipe.process(one_row_totals(tmp_path)).output)
    assert [(li["amount"], li["taxes_applied"]) for li in out["line_items"]] == [(599.0, ["HST"]), (57.5, ["HST"]),
                                                                              (32.0, ["HST"])]  # fmt: skip
    out.pop("gl_distribution", None)
    out["line_items"] = [{**li, "predicted_gl_code": "6420.2210", "predicted_cost_center": "0312005561"}
                         for li in out["line_items"]]  # fmt: skip
    inv, js = coded(out), jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00210"))
    (v,), held = jde_keying.vouchers([inv], js, lambda final: "40417")
    assert held == [] and [li.amount for li in v.lines] == [599.0, 57.5, 32.0]
    assert (v.tax_area, v.taxable, v.tax, v.gross) == ("CDNGST", 688.5, 34.43, 722.93)
    view = jde_review.voucher_view(inv["final_output"], js, "40417")  # the review screen's JD Edwards voucher
    assert (view["taxable"], view["tax"], view["not_ready"]) == (688.5, 34.43, [])


def test_the_freight_of_a_totals_table_of_one_row_keeps_its_printed_label(tmp_path, reference):
    """B-2831: the freight of a totals table of one row (B-2639) was a line "Charges not in the line table": its label,
    "Freight Amount", is over it, not beside it, so the text never gave it. The table reader's label is the line's
    description, and so the JD Edwards line's remark."""
    from ap_coder.erp import jde_keying, jde_prototype, jde_settings
    from tests.erp.test_jde_gl_mode import coded
    from tests.pdfs import one_row_totals

    pipe, _store = _offline(tmp_path, reference)
    out = dict(pipe.process(one_row_totals(tmp_path)).output)
    assert [(li["description"], li["amount"]) for li in out["line_items"]][2] == ("Freight Amount", 32.0)
    out.pop("gl_distribution", None)
    out["line_items"] = [{**li, "predicted_gl_code": "6420.2210", "predicted_cost_center": "0312005561"}
                         for li in out["line_items"]]  # fmt: skip
    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00210"))
    (v,), _ = jde_keying.vouchers([coded(out)], js, lambda final: "40417")
    assert v.lines[2].remark == "Freight Amount"


def test_the_address_under_the_companys_own_name_unlabelled_is_where_it_is_supplied(tmp_path):
    """B-2720: the customer's block at the top with no label (an envelope's window: the company's own name over its
    address in Ontario), the supplier only in the remit-to at the foot: no bill-to was read, so the place of supply
    fell back to Your province (Alberta) and its 13% HST was said wrong (charged where GST is, an ITC at risk) and
    the voucher given Alberta's tax area. The address under one of the company's own names is its bill-to."""
    from ap_coder.core.store import load_sample_setup
    from tests.pdfs import text_pdf

    store = Store(tmp_path / "ap.db")
    load_sample_setup(store)
    store.set_setting("our_province", "AB")
    store.set_setting("our_names", "Fraser Bend Civil Ltd.")
    s = Settings()
    pipe = InvoicePipeline(replace(s, llm=replace(s.llm, provider="off")), store.reference_data(), store=store)
    path = text_pdf(tmp_path, [
        (50, 60, "FRASER BEND CIVIL LTD.", 16), (50, 80, "75 Quarry Road, Sudbury, ON P3A 4R7"),
        (50, 94, "Attn: Accounts Payable"), (400, 60, "INVOICE", 16), (400, 80, "Invoice No: WA-33889"),
        (400, 94, "Date: 2026-11-10"), (400, 108, "Terms: Net 30"), (50, 180, "Description"), (330, 180, "Qty"),
        (400, 180, "Price"), (500, 180, "Amount"), (50, 198, "Copy paper letter size"), (330, 198, "10"),
        (400, 198, "200.00"), (500, 198, "2,000.00"), (400, 240, "Subtotal"), (500, 240, "2,000.00"),
        (400, 256, "HST 13%"), (500, 256, "260.00"), (400, 272, "Total"), (500, 272, "2,260.00"),
        (50, 700, "Please remit to: Wakefield Office Products Inc., 205 Industrial Way, Sudbury ON P3B 1Z3", 8),
        (50, 712, "GST/HST No. 853937944 RT0001", 8),
    ], name="window.pdf")  # fmt: skip
    result = pipe.process(path)
    codes = {i.code for i in result.report.issues}
    assert result.output["ship_to_province"] == "ON", result.output["ship_to_province"]
    assert not codes & {"TAX_REGIME_MISMATCH", "ITC_AT_RISK", "TAX_PROVINCE_DIFFERS"}, codes
    # A company of the group billing another: its own name over its letterhead is the supplier's, not the bill-to.
    from ap_coder.ai.offline_coder import provinces
    from ap_coder.core.memory import vendor_key

    page = ("Maple Ridge Constructors Ltd.\n1180 Marine Drive, Kamloops, BC V2C 1A4\nFRASER BEND CIVIL LTD.\n"
            "75 Quarry Road, Sudbury, ON P3A 4R7\n")  # fmt: skip
    assert provinces(page, ours=frozenset({vendor_key("Fraser Bend Civil Ltd.")})) == ("BC", "ON")


# A supplier that prints its trade name over its own address, JD Edwards keeping it under its legal name.
TRADE_NAME, LEGAL_NAME = "Larchmont Lift Rentals", "BRACKENRIDGE EQUIPMENT HOLDINGS LTD"


def _trade_named(path: Path, gst: str, *, remit: str = "77 Foundry Lane, Red Deer AB T4P 3K2", name: str = TRADE_NAME,
                 more: tuple[str, ...] = ()) -> Path:  # fmt: skip
    """An invoice from ``name`` (at the top, over ``remit``, its address), its GST/HST number line ``gst`` ("" for
    none), billed to the made-up company's own block (``tests.pdfs.ONE_ROW_CUSTOMER``, its own postal code)."""
    from tests.pdfs import ONE_ROW_ADDRESS, ONE_ROW_CUSTOMER

    return _pdf(path, [[name, remit, *more, "", "INVOICE", "Invoice No: LL-20417", "Invoice Date: 2026-10-06", gst,
                        "Bill To:", ONE_ROW_CUSTOMER, ONE_ROW_ADDRESS, "",
                        "Description            Qty   Unit Price    Amount",
                        "Scissor lift rental    3      400.00     1200.00", "", (300, "Subtotal  1200.00"),
                        (300, "GST 5%  60.00"), (300, "Total  1260.00")]])  # fmt: skip


def test_another_gst_hst_account_of_one_business_names_its_supplier(tmp_path, reference):
    """The invoice prints its trade name and its branch's GST/HST account (RT0002), the supplier list keeps the
    business under its legal name with its first account (RT0001): the same business number (the CRA's nine digits,
    T-36), but nothing matched, so the voucher had no supplier (VENDOR_NOT_IN_MASTER). The one supplier in use whose
    business number it is gets the invoice, "likely", and the other account is said, as for any supplier (B-3658)."""
    pipe, store = _offline(tmp_path, reference)
    _listed(store, (LEGAL_NAME, "10023", "123456782RT0001"), ("Foothills Print Co.", "20001", "100000009RT0001"))
    result = pipe.process(_trade_named(tmp_path / "branch.pdf", "GST/HST No: 123456782 RT0002"))
    fr, codes = result.capture.fields["vendor_name"], {i.code for i in result.report.issues}
    assert result.output["vendor_name"] == LEGAL_NAME and fr.status == "likely", (result.output["vendor_name"], codes)
    assert any("GST/HST number 123456782RT0002" in r and TRADE_NAME in r for r in fr.reasons)
    assert "VENDOR_TAX_ACCOUNT_DIFFERS" in codes and "VENDOR_NOT_IN_MASTER" not in codes
    # Two suppliers in use with that business number under other accounts: neither, as before.
    _listed(store, (LEGAL_NAME, "10023", "123456782RT0001"), ("Brackenridge Lifts Ltd.", "20001", "123456782RT0003"))
    result = pipe.process(_trade_named(tmp_path / "two.pdf", "GST/HST No: 123456782 RT0002"))
    assert result.output["vendor_name"] == TRADE_NAME


def _sharing_one_number(store: Store, red_deer: dict[str, str], calgary: dict[str, str]) -> None:
    """Two supplier numbers of one business with one GST/HST number (its legal name and a second of its names), and
    what the vendor information list says of each (``red_deer`` for 10023, ``calgary`` for 20001)."""
    rows = [{"vendor_name": LEGAL_NAME, "erp_id": "10023", "gst": "123456782RT0001", **red_deer},
            {"vendor_name": "BRACKENRIDGE EQUIPMENT - SOUTH", "erp_id": "20001", "gst": "123456782RT0001",
             **calgary}]  # fmt: skip
    from ap_coder.coding import vendor_info

    store.import_vendor_info(vendor_info.master_rows(rows), rows)


def test_a_gst_hst_number_two_supplier_numbers_share_is_narrowed_by_the_remit_postal_code(tmp_path, reference):
    """One business number under two supplier numbers (a remit-to and a branch): the GST/HST number picked neither,
    so the voucher had no supplier number. The postal code printed outside the bill-to block, the vendor
    information list's for one of them only, picks that one, with its number, "likely", and a finding that always
    needs a person (VENDOR_PICKED_BY_ADDRESS); kept for the export as that supplier's number (B-3662)."""
    from ap_coder.capture.supplier import touchless_gates
    from ap_coder.coding.bulk import AFTER_PROCESSING, needs_a_person
    from ap_coder.core.keys import master_vendor_id

    pipe, store = _offline(tmp_path, reference)
    _sharing_one_number(store, {"postal_code": "T4P 3K2", "email": "ar@brackenridge.ca"},
                        {"postal_code": "T2E 8N4", "email": "billing@brackenridge-south.ca"})  # fmt: skip
    result = pipe.process(_trade_named(tmp_path / "postal.pdf", "GST/HST No: 123456782 RT0001"))
    fr, issues = result.capture.fields["vendor_name"], {i.code: i for i in result.report.issues}
    assert result.output["vendor_name"] == f"{LEGAL_NAME} #10023" and fr.status == "likely", result.output
    said = issues["VENDOR_PICKED_BY_ADDRESS"].message
    assert "T4P 3K2" in said and "10023" in said, said
    assert touchless_gates([{"code": "VENDOR_PICKED_BY_ADDRESS", "severity": "info"}])
    assert needs_a_person("info", "VENDOR_PICKED_BY_ADDRESS") and "VENDOR_PICKED_BY_ADDRESS" in AFTER_PROCESSING
    assert master_vendor_id(store.vendor_ids(), result.output["vendor_name"], "123456782RT0001") == "10023"
    # No postal code of theirs printed: the e-mail's domain decides, never a public mailbox's.
    page = _trade_named(tmp_path / "mail.pdf", "GST/HST No: 123456782 RT0001", remit="Box 40, Olds AB T4H 1P3",
                        more=("billing@brackenridge-south.ca",))  # fmt: skip
    assert pipe.process(page).output["vendor_name"] == "BRACKENRIDGE EQUIPMENT - SOUTH #20001"


def test_a_supplier_picked_by_its_address_is_held_by_an_older_builds_bulk_approval_too(tmp_path, reference):
    """The finding of a supplier picked by its address was information: an older build after a rollback, which does
    not know its code, holds from bulk approval only an error or a warning (its ``needs_a_person``: a severity of
    "error" or "warning", or a code it lists), so it approved in bulk an invoice this build leaves for a person. It is
    a warning, stored so: every build holds it (B-3698)."""
    pipe, store = _offline(tmp_path, reference)
    _sharing_one_number(store, {"postal_code": "T4P 3K2"}, {"postal_code": "T2E 8N4"})
    result = pipe.process(_trade_named(tmp_path / "postal.pdf", "GST/HST No: 123456782 RT0001"))
    stored = {i["code"]: i for i in store.get_invoice(result.invoice_id)["validation"]["issues"]}
    picked = stored["VENDOR_PICKED_BY_ADDRESS"]

    def older_build_holds(severity: str, code: str) -> bool:  # a code it does not know: by its severity alone
        return severity in ("error", "warning")

    assert picked["severity"] == "warning" and older_build_holds(picked["severity"], picked["code"]), picked


def test_a_shared_gst_hst_number_picks_no_supplier_on_an_address_that_does_not_tell_them_apart(tmp_path, reference):
    """Both postal codes printed, none, the bill-to's postal code being one of theirs, or a public mailbox both use:
    as before, no supplier is picked, and the finding names every supplier sharing the number, each with its
    number (B-3662)."""
    from tests.pdfs import ONE_ROW_ADDRESS

    pipe, store = _offline(tmp_path, reference)
    calgary = {"postal_code": ONE_ROW_ADDRESS[-7:], "email": "brackenridge@hotmail.ca"}
    _sharing_one_number(store, {"postal_code": "T4P 3K2", "email": "brackenridge.ar@hotmail.ca"}, calgary)
    pages = {"both": _trade_named(tmp_path / "both.pdf", "GST/HST No: 123456782 RT0001",
                                  more=(f"Branch: 9 Bow Trail, Calgary AB {ONE_ROW_ADDRESS[-7:]}",)),
             "public": _trade_named(tmp_path / "public.pdf", "GST/HST No: 123456782 RT0001",
                                    remit="Box 40, Olds AB T4H 1P3", more=("brackenridge@hotmail.ca",)),
             "bill-to": _trade_named(tmp_path / "billto.pdf", "GST/HST No: 123456782 RT0001",
                                     remit="Box 40, Olds AB T4H 1P3")}  # fmt: skip
    for case, page in pages.items():
        result = pipe.process(page)
        issues = {i.code: i for i in result.report.issues}
        assert result.output["vendor_name"] == TRADE_NAME, case
        assert "VENDOR_PICKED_BY_ADDRESS" not in issues, case
        said = issues["VENDOR_MATCHED_BY_TAX_NUMBER"].message
        assert "10023" in said and "20001" in said and "BRACKENRIDGE EQUIPMENT - SOUTH" in said, (case, said)


def test_the_companys_own_name_with_more_words_is_never_the_supplier(tmp_path, reference):
    """The company's own name (Settings → Review) printed with more words at the top ("... (Canada) Inc."), the
    supplier's only in a logo: the exact name was never the supplier (B-2642), but this one was. A name whose words
    start with one of the company's own names is the company's, unless the supplier list has a supplier of that
    name: none for a person to fill, or the supplier its GST/HST number is (B-3664)."""
    from tests.pdfs import ONE_ROW_CUSTOMER

    pipe, store = _offline(tmp_path, reference)
    store.set_setting("our_names", ONE_ROW_CUSTOMER)
    ours = "Maple Ridge Holdings (Canada) Inc."
    result = pipe.process(_trade_named(tmp_path / "ours.pdf", "", name=ours))
    assert not result.output["vendor_name"] and "MISSING_VENDOR" in {i.code for i in result.report.issues}
    _listed(store, (LEGAL_NAME, "10023", "123456782RT0001"))
    result = pipe.process(_trade_named(tmp_path / "numbered.pdf", "GST/HST No: 123456782 RT0001", name=ours))
    assert result.output["vendor_name"] == LEGAL_NAME
    # A supplier of the list whose name starts with the company's stays the supplier.
    _listed(store, ("Maple Ridge Holdings Supply Ltd.", "20001", "100000009RT0001"))
    result = pipe.process(_trade_named(tmp_path / "supply.pdf", "", name="Maple Ridge Holdings Supply Ltd."))
    assert result.output["vendor_name"] == "Maple Ridge Holdings Supply Ltd."
