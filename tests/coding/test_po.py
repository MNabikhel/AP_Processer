"""Purchase orders: import, matching (2- and 3-way) and the checks on invoices that quote a PO."""

import copy
import json
import random
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ap_coder.ai.pipeline import finalise_coding
from ap_coder.coding import po as po_mod
from ap_coder.coding.po import (
    map_columns,
    match_invoice,
    po_findings,
    po_key,
    po_label,
    po_lines_billed,
    rows_from_records,
    similarity,
    template_csv,
)
from ap_coder.core.caches import Bounded, size_of
from ap_coder.core.chart import code_of, split_account
from ap_coder.core.config import Settings
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store, load_sample_purchase_orders
from ap_coder.core.store import purchasing as purchasing_module
from ap_coder.core.store._base import VENDOR_CHANGES_KEPT
from ap_coder.core.store.summary import SUMMARY_TRIGGERS
from ap_coder.ops.demo import load_demo, remove_demo
from ap_coder.web.invoice_coding import po_section
from ap_coder.web.pages.purchase_orders import po_detail
from tests.webclient import gt as _gt

NW = "northwind_ON_HST_NW-2026-0912"
CN = "northwind_ON_HST_CN-2026-0047"


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ap.db")
    load_sample_purchase_orders(s)
    return s


def _issues(store, doc, reference, exclude=None):
    _, report = finalise_coding(InvoiceCoding.model_validate(doc), reference, Settings(), store=store,
                                exclude_invoice_id=exclude)  # fmt: skip
    return {(i.code, i.line_number) for i in report.issues}, report


def _codes(store, doc, reference, exclude=None):
    return {code for code, _ in _issues(store, doc, reference, exclude)[0]}


def test_po_numbers_compare_the_way_people_mean_them():
    assert po_key("PO-00412") == po_key("PO 412") == po_key("412") == po_key("po#412") == "412"
    assert po_key("") == ""
    assert po_label("PO-90377") == "PO-90377" and po_label("90377") == "PO 90377"
    assert po_label("P.O. 55") == "P.O. 55" and po_label("POL-1") == "PO POL-1"


def test_columns_are_recognised_from_common_erp_headers():
    headers = ["PO #", "Supplier", "Line", "Item Description", "Qty Ordered", "Unit Cost", "Extended",
               "Qty Received", "GL Account", "Dept", "Status"]  # fmt: skip
    cols = map_columns(headers)
    assert cols == {
        "po_number": "PO #", "vendor_name": "Supplier", "line_number": "Line", "description": "Item Description",
        "quantity": "Qty Ordered", "unit_price": "Unit Cost", "amount": "Extended", "received_quantity": "Qty Received",
        "gl_code": "GL Account", "cost_center": "Dept", "status": "Status",
    }  # fmt: skip


def test_an_item_column_is_an_sku_never_the_po_line_number():
    """B-138: an export's "Item" (or "Item Number") column holds the part number: SKU 88341 was taken as PO line
    88341. Only a line column is the line number; without one, the lines are numbered in file order."""
    headers = ["PO Number", "Vendor", "Item", "Description", "Qty", "Unit Price", "Amount"]
    assert "line_number" not in map_columns(headers)
    assert "line_number" not in map_columns(["PO", "Item Number", "Description", "Amount"])
    records = [
        {"PO Number": "PO-1", "Vendor": "Acme", "Item": "WID-0042", "Description": "Widget", "Qty": 10,
         "Unit Price": 5, "Amount": 50},
        {"PO Number": "PO-1", "Vendor": "Acme", "Item": "88341", "Description": "Gadget", "Qty": 2,
         "Unit Price": 20, "Amount": 40},
    ]  # fmt: skip
    rows, _ = rows_from_records(records, map_columns(headers))
    assert [r["line_number"] for r in rows] == [None, None]


def test_rows_fill_in_missing_numbers_and_skip_incomplete_rows():
    records = [
        {"po": "PO-1", "desc": "Widgets", "qty": "4", "price": "2.50", "total": "", "received": "", "status": "Open"},
        {"po": "PO-1", "desc": "Gadget", "qty": "", "price": "", "total": "1,200.00", "received": "1",
         "status": "Closed"},
        {"po": "", "desc": "orphan", "qty": "1", "price": "1", "total": "1", "received": "", "status": ""},
    ]  # fmt: skip
    rows, skipped = rows_from_records(records, map_columns(list(records[0])))
    assert skipped == 1
    assert rows[0]["amount"] == 10.0 and rows[0]["received_quantity"] is None and rows[0]["status"] == "open"
    assert rows[1]["quantity"] == 1.0 and rows[1]["unit_price"] == 1200.0 and rows[1]["status"] == "closed"


def test_lump_sum_line_exported_with_zero_quantity_and_price_is_amount_only():
    """ERP exports often write 0 (not blank) for the quantity and price of a lump-sum line."""
    records = [
        {"po": "PO-1", "desc": "Consulting", "qty": "0", "price": "0", "total": "5,000.00"},
        {"po": "PO-1", "desc": "Install", "qty": "", "price": "0", "total": "800.00"},
        {"po": "PO-1", "desc": "Freebie", "qty": "0", "price": "0", "total": "0"},
    ]  # fmt: skip
    rows, _ = rows_from_records(records, map_columns(list(records[0])))
    numbers = [(r["quantity"], r["unit_price"], r["amount"], r["amount_only"]) for r in rows]
    assert numbers == [(1.0, 5000.0, 5000.0, True), (1.0, 800.0, 800.0, True), (0.0, 0.0, 0.0, False)]


def test_template_has_every_column():
    header = template_csv().decode("utf-8-sig").splitlines()[0].split(",")
    assert set(map_columns(header)) == set(header)


def test_the_templates_example_row_is_under_its_own_columns():
    """B-2401: the open amount column was added to the template's header but not to its example row: the received
    quantity read 6000 (the GL account), the cost center "open" and the status nothing."""
    import csv
    import io

    (row,) = list(csv.DictReader(io.StringIO(template_csv().decode("utf-8-sig"))))
    assert None not in row and list(row) == list(po_mod.TEMPLATE_COLUMNS)
    (line,), _ = rows_from_records([row], map_columns(list(row)))
    assert (line["received_quantity"], line["gl_code"], line["cost_center"]) == (10.0, "6000", "")
    assert row["status"] == "open"


def test_reimport_replaces_the_lines_of_that_po_only(store):
    before = {p["po_number"]: p for p in store.purchase_orders()}
    assert set(before) == {"PO-88213", "PO-89904", "PO-90155", "PO-90377"}
    result = store.import_purchase_orders(
        [{"po_number": "PO 90377", "vendor_name": "Red River Office Interiors Ltd.", "line_number": 1,
          "description": "Desk", "quantity": 2, "unit_price": 100.0, "amount": 200.0, "received_quantity": 2,
          "gl_code": "1510", "cost_center": "CC700", "status": "open"}]
    )  # fmt: skip
    assert result == {"orders": 1, "added": 0, "updated": 1, "lines": 1}
    assert len(store.purchase_order(po_key("PO-90377"))["lines"]) == 1
    assert len(store.purchase_order(po_key("PO-88213"))["lines"]) == 5
    store.import_purchase_orders([], replace_all=True)
    assert not store.has_purchase_orders()


def test_lines_pair_with_the_po_line_they_bill(store):
    po = store.purchase_order(po_key("PO-88213"))
    assert po_lines_billed(_gt(NW)["line_items"], po["lines"]) == [1, 2, 3, 4, 5]
    credit = po_lines_billed(_gt(CN)["line_items"], po["lines"])
    assert credit == [1, 4]  # "Return - Dell Latitude..." and "Credit - implementation consulting..."
    assert similarity("Office chair", "Dell PowerEdge server") < 0.45


def test_matching_invoice_is_reported_as_matched(store, reference):
    doc = _gt(NW)
    for li in doc["line_items"]:
        if li["line_number"] == 4:
            li["quantity"], li["amount"] = 8, 1200.0  # only the hours received
    doc["subtotal"] = sum(li["amount"] for li in doc["line_items"])
    issues, report = _issues(store, doc, reference)
    assert ("PO_MATCHED", None) in issues
    assert not [i for i in report.issues if i.code.startswith("PO_") and i.severity != "info"]


def test_three_way_match_flags_quantities_not_received(store, reference):
    issues, _ = _issues(store, _gt(NW), reference)  # 12 consulting hours billed, 8 received
    assert ("PO_NOT_RECEIVED", 4) in issues


def _hours(hours, number):
    """A Northwind invoice on PO-88213 that bills only ``hours`` of its consulting (PO line 4: 12 ordered, 8
    received)."""
    doc = _gt(NW)
    doc["invoice_number"] = number
    doc["line_items"] = [{**doc["line_items"][3], "quantity": hours, "amount": 150.0 * hours}]
    doc["subtotal"] = 150.0 * hours
    return doc


def test_what_earlier_invoices_billed_counts_against_what_was_received(store, reference, tmp_path):
    """5 hours billed, then 5 more on a second invoice: each is within the 8 received, together they are not, so the
    second waits for a person (and is within the 12 ordered)."""
    assert "PO_NOT_RECEIVED" not in _codes(store, _hours(5, "NW-2026-0901"), reference)
    first = store.add_invoice(tmp_path / "a.pdf", _hours(5, "NW-2026-0901"), {})
    store.approve_invoice(first, _hours(5, "NW-2026-0901"), "jane")
    issues, report = _issues(store, _hours(5, "NW-2026-0902"), reference)
    assert ("PO_NOT_RECEIVED", 4) in issues and ("PO_QTY_OVER", 4) not in issues
    assert "10 billed but only 8 received" in next(i.message for i in report.issues if i.code == "PO_NOT_RECEIVED")


def test_price_above_the_po_price(store, reference):
    issues, report = _issues(store, _gt("prairie_SK_GST_PST_PNS-104882"), reference)
    assert ("PO_PRICE_OVER", 1) in issues  # 1,180 billed vs 1,150 on the PO
    message = next(i.message for i in report.issues if i.code == "PO_PRICE_OVER")
    assert "$1,150.00" in message and "+2.6%" in message


def test_a_price_more_than_50_cents_above_a_po_price_of_a_few_dollars_is_flagged(tmp_path):
    """On a PO price of 12.50, 2% is 25 cents, so the price may be up to 50 cents above it: 60 cents above is
    flagged, even on one unit, whose amount is within a line's own tolerance (2% and a dollar)."""
    store = Store(tmp_path / "ap.db")
    record = {"po_number": "PO-500", "vendor_name": "Acme Fasteners Ltd", "line_number": "1",
              "description": "Anchor bolt 3/4 in", "quantity": "10", "unit_price": "12.50", "amount": "125.00",
              "received_quantity": "10", "gl_code": "6010", "cost_center": "", "status": "open"}  # fmt: skip
    store.import_purchase_orders(rows_from_records([record], map_columns(list(record)))[0])

    def found(price):
        coding = InvoiceCoding.model_validate({
            "vendor_name": "Acme Fasteners Ltd", "invoice_number": "AF-1", "invoice_date": "2026-10-02",
            "po_number": "PO-500", "currency": "CAD", "subtotal": price, "tax_total": 0.0, "grand_total": price,
            "confidence_score": 0.9,
            "line_items": [{"line_number": 1, "description": "Anchor bolt 3/4 in", "quantity": 1, "unit_price": price,
                            "amount": price, "predicted_gl_code": "6010"}]})  # fmt: skip
        return [f[1] for f in match_invoice(coding, store).findings]

    assert found(13.10) == ["PO_PRICE_OVER"]
    assert found(12.95) == ["PO_MATCHED"]


def test_quantities_add_up_across_invoices_and_credits_subtract(store, reference, tmp_path):
    first = _gt(NW)
    invoice_id = store.add_invoice(tmp_path / "a.pdf", first, {})
    store.approve_invoice(invoice_id, first, "jane")
    second = copy.deepcopy(first)
    second["invoice_number"] = "NW-2026-0999"
    second["line_items"] = [li for li in second["line_items"] if li["line_number"] == 1]
    second["subtotal"] = second["line_items"][0]["amount"]
    issues, report = _issues(store, second, reference)
    assert ("PO_QTY_OVER", 1) in issues  # 3 laptops ordered, 3 + 3 billed
    assert "PO_OVER_BILLED" in {code for code, _ in issues}
    assert "3 on earlier invoices" in next(i.message for i in report.issues if i.code == "PO_QTY_OVER")

    credit = _gt(CN)
    credit_id = store.add_invoice(tmp_path / "cn.pdf", credit, {})
    store.approve_invoice(credit_id, credit, "jane")
    second["line_items"][0].update(quantity=1, amount=1450.0)
    second["subtotal"] = 1450.0
    assert "PO_QTY_OVER" not in _codes(store, second, reference)  # 3 - 1 returned + 1 = 3


def test_one_more_than_was_ordered_is_flagged(store, reference):
    """4 laptops billed on a line of 3 ordered (and 3 received), well within the PO's total: over the quantity
    ordered, never let through as within it."""
    assert {c for c in _codes(store, _laptops(3), reference) if c.startswith("PO_")} == {"PO_MATCHED"}
    assert {c for c in _codes(store, _laptops(4), reference) if c.startswith("PO_")} == {"PO_QTY_OVER"}


def test_lines_not_on_the_po_and_coding_hints(store, reference):
    doc = _gt("redriver_MB_GST_RST_RRO-55821")
    doc["line_items"][0]["predicted_gl_code"] = "6900"
    doc["line_items"].append({**doc["line_items"][3], "line_number": 5, "description": "Rush fee for weekend install"})
    issues, _ = _issues(store, doc, reference)
    assert ("PO_CODING_DIFFERS", 1) in issues
    assert ("PO_LINE_NOT_ON_PO", 5) in issues
    assert ("PO_NOT_RECEIVED", 2) in issues  # 8 chairs billed, 6 received


def test_unknown_closed_and_other_vendor_pos(store, reference):
    doc = _gt(NW)
    doc["po_number"] = "PO-12345"
    assert "PO_UNKNOWN" in _codes(store, doc, reference)
    doc["po_number"] = "90377"  # Red River's PO, quoted without the prefix
    assert "PO_VENDOR_MISMATCH" in _codes(store, doc, reference)
    store.set_po_status(po_key("PO-88213"), "closed")
    assert "PO_CLOSED" in _codes(store, _gt(NW), reference)


def test_a_po_billed_by_another_supplier_sharing_a_word_of_its_name_is_flagged(store, reference):
    """PO-88213 was raised for Northwind IT Solutions Inc.: an invoice of Northwind Janitorial Ltd. quoting it is
    another supplier's, though both names start with Northwind."""
    doc = _gt(NW)
    doc["vendor_name"] = "Northwind Janitorial Ltd."
    assert "PO_VENDOR_MISMATCH" in _codes(store, doc, reference)


def test_missing_po_number_is_mentioned_when_the_vendor_has_open_pos(store, reference):
    doc = _gt(NW)
    doc["po_number"] = ""
    _, report = _issues(store, doc, reference)
    info = next(i for i in report.issues if i.code == "PO_NOT_QUOTED")
    assert info.severity == "info" and "PO-88213" in info.message
    assert "PO_NOT_QUOTED" not in _codes(store, _gt("pacific_BC_GST_PST_PO-77120"), reference)


def test_no_po_checks_without_purchase_orders(tmp_path, reference):
    empty = Store(tmp_path / "empty.db")
    assert not {c for c in _codes(empty, _gt(NW), reference) if c.startswith("PO_")}
    assert match_invoice(InvoiceCoding.model_validate(_gt(NW)), empty) is None


def test_purchase_order_summary_counts_invoices(store, tmp_path):
    doc = _gt(NW)
    store.add_invoice(tmp_path / "a.pdf", doc, {})
    po = next(p for p in store.purchase_orders() if p["po_number"] == "PO-88213")
    assert po["invoices"] == 1 and po["in_review"] == 1
    assert po["billed"] == pytest.approx(doc["subtotal"]) and po["remaining"] == pytest.approx(0)


def test_upgrade_backfills_the_po_of_existing_invoices(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    invoice_id = store.add_invoice(tmp_path / "a.pdf", _gt(NW), {})
    with sqlite3.connect(path) as conn:  # pretend it was made by version 3
        conn.execute("UPDATE invoices SET po_key = ''")
        conn.execute("UPDATE settings SET value = '3' WHERE key = 'schema_version'")
    store = Store(path)
    load_sample_purchase_orders(store)
    assert [i["id"] for i in store.po_invoices(po_key("PO-88213"))] == [invoice_id]


def test_demo_loads_and_removes_its_purchase_orders(tmp_path):
    store = Store(tmp_path / "demo.db")
    load_demo(store)
    assert len(store.purchase_orders()) == 4
    redriver = next(i for i in store.list_invoices() if i["vendor_name"].startswith("Red River"))
    codes = {i["code"] for i in store.get_invoice(redriver["id"])["validation"]["issues"]}
    assert {"PO_CODING_DIFFERS", "PO_NOT_RECEIVED"} <= codes
    remove_demo(store)
    assert not store.has_purchase_orders()


def test_demo_keeps_purchase_orders_that_were_already_there(store, tmp_path):
    load_demo(store)
    remove_demo(store)
    assert len(store.purchase_orders()) == 4  # they were imported before the demo, so they stay


# --- Left to expense on each PO line (shown on the review screen, never checked) ------------------------------------

PO_TOTAL = 15945.0  # PO-88213: five lines, line 1 three laptops at 1,450.00


def _laptops(quantity, number="NW-2026-0912"):
    """A Northwind invoice on PO-88213 that bills only ``quantity`` laptops (PO line 1)."""
    doc = _gt(NW)
    doc["invoice_number"] = number
    doc["line_items"] = [{**doc["line_items"][0], "quantity": quantity, "amount": 1450.0 * quantity}]
    doc["subtotal"] = 1450.0 * quantity
    return doc


def _left(store, doc, invoice_id=None):
    return match_invoice(InvoiceCoding.model_validate(doc), store, invoice_id)


def test_left_to_expense_is_the_po_line_less_the_other_invoices_and_this_one(store, tmp_path):
    match = _left(store, _laptops(2))
    line = match.left[1]
    assert (line.amount, line.open_amount, line.others, line.this_invoice) == (4350.0, None, 0.0, 2900.0)
    assert line.left == 1450.0
    assert match.left[2].left == 8900.0  # a PO line this invoice doesn't bill: all of it left
    assert match.total_left == pytest.approx(PO_TOTAL - 2900.0)

    store.add_invoice(tmp_path / "a.pdf", _laptops(1, "NW-2026-0901"), {})  # in review: counts
    rejected = store.add_invoice(tmp_path / "b.pdf", _laptops(3, "NW-2026-0902"), {})
    store.reject_invoice(rejected, "jane")  # not live: doesn't
    this = store.add_invoice(tmp_path / "c.pdf", _laptops(2), {})
    match = _left(store, _laptops(2), this)  # this invoice once, not again as another one
    assert (match.left[1].others, match.left[1].this_invoice, match.left[1].left) == (1450.0, 2900.0, 0.0)
    assert match.total_left == pytest.approx(PO_TOTAL - 1450.0 - 2900.0)


def test_over_the_po_line_is_below_zero_and_the_checks_are_as_before(store, reference, tmp_path):
    earlier = store.add_invoice(tmp_path / "a.pdf", _laptops(3, "NW-2026-0901"), {})
    store.approve_invoice(earlier, _laptops(3, "NW-2026-0901"), "jane")
    match = _left(store, _laptops(2))
    assert match.left[1].left == -2900.0
    assert match.total_left == pytest.approx(PO_TOTAL - 4350.0 - 2900.0)
    assert {c for c in _codes(store, _laptops(2), reference) if c.startswith("PO_")} == {"PO_QTY_OVER"}


def test_with_an_open_amount_only_the_invoices_not_exported_yet_count(tmp_path):
    """The ERP's open amount at import has counted the invoices exported to it: only the ones not exported yet, and
    this one, come off it. A PO line without one: its amount less every live invoice on it."""
    store = Store(tmp_path / "ap.db")
    records = [
        {"PO Number": "PO-88213", "Vendor": "Northwind IT Solutions Inc.", "Line": 1,
         "Description": "Dell Latitude 7450 laptop, 32GB RAM", "Qty": 3, "Unit Price": 1450, "Amount": 4350,
         "Open Amt": "2,900.00"},
        {"PO Number": "PO-88213", "Vendor": "Northwind IT Solutions Inc.", "Line": 2,
         "Description": "Dell PowerEdge R760 rack server", "Qty": 1, "Unit Price": 8900, "Amount": 8900,
         "Open Amt": ""},
    ]  # fmt: skip
    rows, _ = rows_from_records(records, map_columns(list(records[0])))
    store.import_purchase_orders(rows)
    exported = store.add_invoice(tmp_path / "a.pdf", _laptops(1, "NW-2026-0901"), {})
    store.approve_invoice(exported, _laptops(1, "NW-2026-0901"), "jane")
    store.create_export_batch([exported], "csv")
    store.add_invoice(tmp_path / "b.pdf", _laptops(1, "NW-2026-0902"), {})  # in review, not exported

    match = _left(store, _laptops(1))
    line = match.left[1]
    assert (line.open_amount, line.others, line.this_invoice, line.left) == (2900.0, 1450.0, 1450.0, 0.0)
    assert (match.left[2].open_amount, match.left[2].left) == (None, 8900.0)
    assert match.total_left == pytest.approx(8900.0)
    # The exported invoice looked at again: the ERP has counted it, so it doesn't come off the open amount twice.
    assert _left(store, _laptops(1, "NW-2026-0901"), exported).left[1].left == 1450.0


def test_the_po_import_reads_an_optional_open_amount_column():
    for header in ("Open amount", "Amount open", "Open Amt", "AOPN"):
        cols = map_columns(["PO", "Description", "Amount", header])
        assert cols["open_amount"] == header and cols["amount"] == "Amount"
    assert "open_amount" not in map_columns(["PO", "Description", "Amount"])
    records = [{"PO": "PO-1", "Description": "Widget", "Amount": "100", "AOPN": "60.50"},
               {"PO": "PO-1", "Description": "Gadget", "Amount": "40", "AOPN": ""}]  # fmt: skip
    rows, _ = rows_from_records(records, map_columns(list(records[0])))
    assert [r["open_amount"] for r in rows] == [60.5, None]
    assert "open_amount" in template_csv().decode("utf-8-sig").splitlines()[0].split(",")


def test_the_po_import_reads_an_optional_currency_column():
    """B-2612: a PO's currency, from its file's currency column (upper case); none: '' (taken as CAD)."""
    for header in ("Currency", "Currency Code", "CRCD", "Curr Code"):
        assert map_columns(["PO", "Description", "Amount", header])["currency"] == header
    records = [{"PO": "PO-1", "Description": "Widget", "Amount": "100", "Currency": " usd "},
               {"PO": "PO-2", "Description": "Gadget", "Amount": "40", "Currency": ""}]  # fmt: skip
    rows, _ = rows_from_records(records, map_columns(list(records[0])))
    assert [r["currency"] for r in rows] == ["USD", ""]
    (none,), _ = rows_from_records(records[1:], map_columns(["PO", "Description", "Amount"]))
    assert none["currency"] == ""
    assert "currency" in template_csv().decode("utf-8-sig").splitlines()[0].split(",")


def _in_currency(store, number, currency):
    """``number``'s lines imported again, the PO in ``currency`` ('': the file gave none)."""
    po = store.purchase_order(po_key(number))
    store.import_purchase_orders([{**li, "po_number": po["po_number"], "vendor_name": po["vendor_name"],
                                   "status": po["status"], "currency": currency} for li in po["lines"]])  # fmt: skip


def test_the_po_list_adds_up_only_the_invoices_in_the_pos_currency(store, tmp_path):
    """B-2613: the Purchase orders list added a CAD invoice's subtotal to a USD PO's Invoiced and took it off its
    Remaining, and its tiles added USD and CAD POs together. A PO's amounts are in its currency: an invoice in another
    is left out, and said; the tiles keep each currency apart."""
    from tests.webclient import client_for

    _in_currency(store, "PO-88213", "USD")
    store.add_invoice(tmp_path / "a.pdf", {**_laptops(1, "NW-1"), "currency": "USD"}, {})
    store.add_invoice(tmp_path / "b.pdf", _laptops(2, "NW-2"), {})  # in CAD
    po = next(p for p in store.purchase_orders() if p["po_number"] == "PO-88213")
    assert (po["invoices"], po["billed"], po["other_currency"]) == (2, 1450.0, 1)
    assert po["remaining"] == pytest.approx(PO_TOTAL - 1450.0)
    page = client_for(store).get("/purchase-orders").text
    row = page.split("<b>PO-88213</b></a>")[1].split("</tr>")[0]
    assert "15,945.00 USD" in row and "1,450.00 USD" in row and "14,495.00 USD" in row
    assert "1 invoice in another currency, left out" in row
    assert "plus 14,495.00 USD" in page and "plus 1,450.00 USD" in page  # the tiles: not added to the CAD POs
    others = next(p for p in store.purchase_orders() if p["po_number"] == "PO-90377")
    assert others["other_currency"] == 0


def test_amounts_are_compared_with_a_po_only_in_its_own_currency(store, reference):
    """B-2612: an invoice in CAD on a USD PO had its CAD prices compared with the PO's USD ones; amounts are compared
    only in one currency, and the match says why not. Quantities are compared whatever the currency."""
    dear = _laptops(2)
    dear["line_items"][0] |= {"unit_price": 1600.0, "amount": 3200.0}
    dear["subtotal"] = 3200.0
    assert "PO_PRICE_OVER" in _codes(store, dear, reference)  # a PO with no currency, a CAD invoice: compared
    _in_currency(store, "PO-88213", "USD")
    issues, report = _issues(store, dear, reference)
    assert {c for c, _ in issues if c.startswith("PO_")} == {"PO_CURRENCY_DIFFERS"}
    (said,) = [i.message for i in report.issues if i.code == "PO_CURRENCY_DIFFERS"]
    assert said == "PO-88213 is in USD, the invoice in CAD: its prices and amounts are not compared"
    assert "PO_QTY_OVER" in _codes(store, _laptops(5), reference)  # 5 laptops billed, 3 ordered
    match = match_invoice(InvoiceCoding.model_validate(dear), store)
    assert match.left == {} and match.currencies == said.split(": ")[0]
    shown = po_section(store, InvoiceCoding.model_validate(dear), 0)
    assert shown["total_left"] == shown["rows"][0]["left"] == "—" and "PO total 15,945.00 USD" in shown["notes"]
    assert "PO_PRICE_OVER" in _codes(store, {**dear, "currency": "USD"}, reference)  # in the PO's currency: compared

    _in_currency(store, "PO-88213", "")  # the file gave none: CAD, said to be taken so
    issues, report = _issues(store, {**dear, "currency": "USD"}, reference)
    assert {c for c, _ in issues if c.startswith("PO_")} == {"PO_CURRENCY_DIFFERS"}
    assert next(i.message for i in report.issues if i.code == "PO_CURRENCY_DIFFERS") == (
        "PO-88213 has no currency in the purchase-order file, so it is taken as CAD; the invoice is in USD: its "
        "prices and amounts are not compared"
    )


def test_a_database_from_before_the_open_amount_gets_its_column(tmp_path):
    path = tmp_path / "old.db"
    Store(path)
    with sqlite3.connect(path) as conn:  # as an AP Coder before the open amount made it
        conn.execute("ALTER TABLE po_lines DROP COLUMN open_amount")
    store = Store(path)
    row = {"po_number": "PO-1", "vendor_name": "Acme", "line_number": 1, "description": "Widget", "quantity": 1,
           "unit_price": 100.0, "amount": 100.0, "open_amount": 60.0, "status": "open"}  # fmt: skip
    store.import_purchase_orders([row, {**row, "line_number": 2, "open_amount": None}])
    assert [li["open_amount"] for li in store.purchase_order(po_key("PO-1"))["lines"]] == [60.0, None]


def test_a_pos_invoices_read_lean_give_what_their_whole_codings_gave(store, tmp_path):
    """D-199: ``po_invoices`` has SQLite read out each invoice's subtotal, date and lines (a PO billed by every
    invoice of a big vendor has thousands, whose whole codings took 1.5 s to decode at each open and check), and the
    PO's billed lines match each (description, unit price) once. What the PO's match and page read is what the whole
    codings gave: the invoices, their subtotals and dates, what each PO line was billed (quantities and amounts, with
    and without credits); a coding that isn't JSON fails as it did."""
    import json
    import random

    from ap_coder.coding import po as po_mod
    from ap_coder.core.store.purchasing import PO_CODING

    key = po_key("PO-88213")
    order = store.purchase_order(key)
    base, rnd = _gt(NW), random.Random(7)
    words = [pl["description"] for pl in order["lines"]] + ["Freight", "Fuel surcharge", "Something else entirely"]
    for n in range(80):
        doc = copy.deepcopy(base)
        doc["invoice_number"] = f"NW-{n}"
        doc["line_items"] = [{**base["line_items"][0], "description": rnd.choice(words),
                              "unit_price": rnd.choice([1.5, 2.0, 120.0, "120.00", None]),
                              "quantity": rnd.choice([1, 2, -1, 0, 3.5]), "amount": rnd.choice([10.0, -10.0, 0, 7.25])}
                             for _ in range(rnd.randint(0, 6))]  # fmt: skip
        if n % 7 == 0:
            doc.pop("subtotal", None)
        if n % 11 == 0:
            doc.pop("line_items")
        store.add_invoice(tmp_path / f"{n}.pdf", doc, {})
    with sqlite3.connect(store.path) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM invoices WHERE po_key = ? ORDER BY id", (key,))]
        for n in ids[::3]:  # approved with a coding of their own
            doc = json.loads(conn.execute("SELECT ai_output FROM invoices WHERE id = ?", (n,)).fetchone()[0])
            doc["subtotal"], doc["line_items"] = 99.5, (doc.get("line_items") or [])[:2]
            conn.execute("UPDATE invoices SET status = 'approved', final_output = ?, export_batch = ? WHERE id = ?",
                         (json.dumps(doc), "batch-1" if n % 2 else None, n))  # fmt: skip
        conn.execute("UPDATE invoices SET final_output = '' WHERE id = ?", (ids[1],))  # (AP Coder's coding, then)
        conn.execute("UPDATE invoices SET final_output = 'null' WHERE id = ?", (ids[4],))  # (valid JSON, no object)
        conn.execute("UPDATE invoices SET status = 'rejected' WHERE id = ?", (ids[5],))
        whole = [{"id": r[0], "status": r[1], "invoice_number": r[2], "invoice_date": r[3],
                  "coding": json.loads(r[5] or r[4] or "{}"), "export_batch": r[6]}
                 for r in conn.execute("SELECT id, status, invoice_number, invoice_date, ai_output, final_output, "
                                       "export_batch FROM invoices WHERE po_key = ? AND status IN ('review', 'parked', "
                                       "'pending_approval', 'approved') ORDER BY id", (key,))]  # fmt: skip
    with pytest.raises(AttributeError):  # ("null": not an object, as before)
        po_mod.billed_by_line(order, store.po_invoices(key))
    with sqlite3.connect(store.path) as conn:
        conn.execute("UPDATE invoices SET final_output = '{}' WHERE id = ?", (ids[4],))
    whole = [{**w, "coding": {} if w["id"] == ids[4] else w["coding"]} for w in whole]
    lean = store.po_invoices(key)
    assert len(lean) == len(whole) > 50
    for got, was in zip(lean, whole, strict=True):
        assert got == {**was, "coding": {k: was["coding"].get(k) for k in PO_CODING}}
    assert [o["id"] for o in store.po_invoices(key, exclude_id=ids[0])] == [w["id"] for w in whole[1:]]

    def billed(invoices, positive_only=False, amounts=False):  # (as before: every line matched afresh)
        out = {}
        for inv in invoices:
            lines = inv["coding"].get("line_items") or []
            if positive_only:
                lines = [li for li in lines if po_mod.billed_quantity(li) > 0]
            for li, line in zip(lines, po_mod.po_lines_billed(lines, order["lines"]), strict=True):
                if line is not None:
                    value = float(li.get("amount") or 0) if amounts else po_mod.billed_quantity(li)
                    out[line] = out.get(line, 0.0) + value
        return out

    matched = {}
    for positive_only, amounts in ((False, False), (False, True), (True, False), (True, True)):
        assert po_mod.billed_by_line(order, lean, positive_only, amounts, matched) == billed(whole, positive_only,
                                                                                               amounts)  # fmt: skip
    assert billed(whole) and matched
    with sqlite3.connect(store.path) as conn:
        conn.execute("UPDATE invoices SET final_output = 'not JSON' WHERE id = ?", (ids[3],))
    with pytest.raises(json.JSONDecodeError):
        store.po_invoices(key)


# --- A big PO's invoices kept in each process (D-202) ----------------------------------------------------------------

KEY = po_key("PO-88213")
VENDORS = ("Northwind IT Solutions Inc.", "Acme Supply", "Gamma Inc.")
WORDS = ("Dell Latitude 7450 laptop, 32GB RAM", "Dell PowerEdge R760 rack server - datacentre",
         "Microsoft 365 E3 licences - monthly", "Implementation consulting - endpoint rollout (hours)",
         "Delivery & handling", "Return - Dell Latitude 7450 laptop", "Freight", "Something else entirely")  # fmt: skip
_LOGGING = [name for name in SUMMARY_TRIGGERS if name.startswith("changes_vendor_invoice_")]


class _Afresh:
    """The store as the PO's match read it before D-202: ``po_invoices_since`` says a write is under way, so each ask
    reads the PO's invoices afresh (``po_invoices``) and matches every line of theirs again (``billed_by_line``)."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def __getattr__(self, name):
        return getattr(self._store, name)

    def po_invoices_since(self, *_args, **_kwargs):
        return None


class _Worker:
    """A web worker: a Store of its own and the POs' invoices and matches it keeps (``po._KEPT``, ``po._MATCHED``),
    its own."""

    def __init__(self, path) -> None:
        self.store = Store(path)
        self.kept = Bounded("POs' invoices", po_mod.PO_KEPT_MOST, po_mod._kept_size)
        self.matched = Bounded("POs' matched lines", po_mod.MATCHED_MOST)

    @contextmanager
    def running(self):
        """This worker's turn (inside another's, that one's again after it)."""
        before = po_mod._KEPT, po_mod._MATCHED
        po_mod._KEPT, po_mod._MATCHED = self.kept, self.matched
        try:
            yield self.store
        finally:
            po_mod._KEPT, po_mod._MATCHED = before


@pytest.fixture
def workers(store, monkeypatch):
    """Two web workers on one database with the sample POs, a PO kept from 3 invoices on (their keeping restored
    after the test)."""
    monkeypatch.setattr(po_mod, "_KEPT", po_mod._KEPT)
    monkeypatch.setattr(po_mod, "_MATCHED", po_mod._MATCHED)
    monkeypatch.setattr(po_mod, "PO_KEPT_FROM", 3)
    return _Worker(store.path), _Worker(store.path)


def _lines(rng: random.Random, clean: bool = False) -> list[dict]:
    """Lines as invoices on PO-88213 carry them: its lines and others, prices as numbers, text and none, credits."""
    base = _gt(NW)["line_items"][0]
    prices = [1450.0, 8900.0, 32.0, 150.0, 95.0, 2.0] + ([] if clean else ["150.00", None])
    return [{**base, "line_number": n + 1, "description": rng.choice(WORDS), "unit_price": rng.choice(prices),
             "quantity": rng.choice([1, 2, -1, 0, 3.5, 12, 0.1, 0.7]),
             "amount": rng.choice([4350.0, -1450.0, 0, 95.0, 7.25, 0.1, 0.2, 0.3])}
            for n in range(rng.randint(1 if clean else 0, 5))]  # fmt: skip


def _doc(rng: random.Random, n: int, clean: bool = False, po: str = "PO-88213") -> dict:
    doc = _gt(NW)
    doc.update(invoice_number=f"NW-{n}", po_number=po, vendor_name=rng.choice(VENDORS), line_items=_lines(rng, clean),
               subtotal=rng.choice([1450.0, 99.5, 0, 15945.0]))  # fmt: skip
    return doc


def _ids(path, sql: str = "SELECT id FROM invoices WHERE po_key = ? ORDER BY id") -> list:
    with sqlite3.connect(path) as conn:
        return [r[0] for r in conn.execute(sql, (KEY,) if "?" in sql else ())]


def _plain(path, sql: str, *args) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(sql, args)


def _short_log(path, keep: int) -> None:
    """The log's triggers made again keeping ``keep`` changes, not ``VENDOR_CHANGES_KEPT``: pruned at once."""
    with sqlite3.connect(path) as conn:
        for name in _LOGGING:
            conn.execute(f"DROP TRIGGER {name}")
            conn.execute(SUMMARY_TRIGGERS[name].replace(f"- {VENDOR_CHANGES_KEPT}", f"- {keep}"))


def _outcome(work) -> tuple:
    """What ``work()`` gives, every value to the last digit (its ``repr``), or the error it raises."""
    try:
        return "gave", repr(work())
    except Exception as exc:  # (a coding the match can't read fails, kept or not, where it did)
        return type(exc).__name__, str(exc)


def _answers(store, coding: InvoiceCoding, exclude) -> tuple:
    """The PO match of ``coding`` with ``exclude`` left out, as every caller has it: the match, the checks, the review
    screen's PO section, the PO page's lines and invoices."""
    with store.session():
        p = {**store.purchase_order(KEY), "billed": 1000.0}
        return (_outcome(lambda: match_invoice(coding, store, exclude)),
                _outcome(lambda: po_findings(coding, store, exclude)),
                _outcome(lambda: po_section(store, coding, exclude or 0)),
                _outcome(lambda: po_detail(store, p)))  # fmt: skip


ACTIONS = ("add", "add elsewhere", "approve", "reject", "reopen", "park", "unpark", "delete", "export", "undo export",
           "sql lines", "sql approved", "po line", "po open amount", "vendor move", "vendor merge", "po key",
           "no vendor", "broken", "sql insert", "undone", "restore")  # fmt: skip


def _step(rng: random.Random, action: str, store: Store, tmp_path, n: int, backup) -> str:
    """One write, among the ways an invoice on a PO (or the PO) changes: through a Store (a worker's) or plain SQL."""
    path = store.path
    review = _ids(path, "SELECT id FROM invoices WHERE status = 'review' ORDER BY id")
    on_po = _ids(path, "SELECT id FROM invoices WHERE po_key = ? AND status IN ('review', 'parked', "
                       "'pending_approval', 'approved') ORDER BY id")  # fmt: skip
    if action in ("add", "add elsewhere") or not review:
        pdf = tmp_path / f"po-{n}.pdf"
        pdf.write_bytes(f"invoice {n}".encode())
        elsewhere = action == "add elsewhere"
        store.add_invoice(pdf, _doc(rng, n, po=rng.choice(("PO-89904", "")) if elsewhere else "PO-88213"), {})
        return action if elsewhere else "add"
    if action == "approve":  # (its PO may be another now)
        store.approve_invoice(rng.choice(review), _doc(rng, n, True, rng.choice(("PO-88213", "PO-89904"))), "Jordan")
    elif action == "reject":
        store.reject_invoice(rng.choice(review), "Ann", "a copy")
    elif action == "reopen" and (rejected := _ids(path, "SELECT id FROM invoices WHERE status = 'rejected'")):
        store.reopen(rng.choice(rejected), "Ann", "again")
    elif action == "park":
        store.park_invoice(rng.choice(review), "Ann", "waiting for the PO")
    elif action == "unpark" and (parked := _ids(path, "SELECT id FROM invoices WHERE status = 'parked'")):
        store.unpark_invoice(rng.choice(parked), "Ann")
    elif action == "delete":
        store.delete_invoice(rng.choice(review), actor="Ann")
    elif action == "export" and (ready := _ids(path, "SELECT id FROM invoices WHERE status = 'approved' AND "
                                                     "export_batch IS NULL")):  # fmt: skip
        store.create_export_batch(rng.sample(ready, min(2, len(ready))), "csv", "Ann")
    elif action == "undo export" and (batches := _ids(path, "SELECT DISTINCT export_batch FROM invoices WHERE "
                                                            "export_batch IS NOT NULL")):  # fmt: skip
        store.undo_export_batch(rng.choice(batches), "Ann")
    elif action == "sql lines":  # AP Coder's lines of one in review
        _plain(path, "UPDATE invoices SET ai_output = json_set(ai_output, '$.line_items', json(?)) WHERE id = ?",
               json.dumps(_lines(rng)), rng.choice(review))  # fmt: skip
    elif action == "sql approved" and (approved := _ids(path, "SELECT id FROM invoices WHERE status = 'approved'")):
        _plain(path, "UPDATE invoices SET final_output = json_set(final_output, '$.subtotal', ?, '$.line_items', "
                     "json(?)) WHERE id = ?", rng.choice([10.0, "12.5", None]), json.dumps(_lines(rng)),
               rng.choice(approved))  # fmt: skip
    elif action == "po line":  # the PO's lines: what its invoices' lines match changes
        _plain(path, "UPDATE po_lines SET description = ?, unit_price = ? WHERE po_key = ? AND line_number = ?",
               rng.choice(WORDS), rng.choice([1450.0, 2.0, 95.0]), KEY, rng.randint(1, 5))  # fmt: skip
    elif action == "po open amount":
        _plain(path, "UPDATE po_lines SET open_amount = ? WHERE po_key = ? AND line_number = ?",
               rng.choice([None, 100.0, 5000.0]), KEY, rng.randint(1, 5))  # fmt: skip
    elif action == "vendor move" and on_po:  # one invoice now another vendor's
        name = rng.choice(VENDORS)
        _plain(path, "UPDATE invoices SET vendor_name = ?, vendor_key = lower(?) WHERE id = ?", name, name,
               rng.choice(on_po))  # fmt: skip
    elif action == "vendor merge" and (
        keys := _ids(path, "SELECT DISTINCT vendor_key FROM invoices WHERE vendor_key IS NOT NULL")
    ):  # (a vendor renamed or merged)
        old, new = rng.sample(keys, 2) if len(keys) > 1 else (keys[0], "zeta")
        _plain(path, "UPDATE invoices SET vendor_key = ? WHERE vendor_key = ?", new, old)
    elif action == "po key":  # one joins or leaves the PO by its PO key alone: no change the log follows
        _plain(path, "UPDATE invoices SET po_key = CASE WHEN po_key = ? THEN '' ELSE ? END WHERE id = ?", KEY, KEY,
               rng.choice(_ids(path, "SELECT id FROM invoices")))  # fmt: skip
    elif action == "no vendor" and on_po:  # its changes logged under no vendor from now on
        _plain(path, "UPDATE invoices SET vendor_key = NULL WHERE id = ?", rng.choice(on_po))
    elif action == "broken" and on_po:  # a coding the match can't read (mended after the asks)
        bad = rng.choice(
            (
                "null",
                "not JSON",
                '{"line_items": "x"}',
                '{"subtotal": "abc"}',
                "[1, 2]",
                json.dumps({"line_items": [{"description": WORDS[0], "unit_price": 1450, "quantity": "x"}]}),
            )
        )
        _plain(path, f"UPDATE invoices SET {rng.choice(('ai_output', 'final_output'))} = ? WHERE id = ?", bad,
               rng.choice(on_po))  # fmt: skip
    elif action == "sql insert":
        _plain(path, "INSERT INTO invoices (source_path, file_name, status, created_at, vendor_key, vendor_name, "
                     "invoice_number, ai_output, po_key) VALUES ('x', 'x', ?, '2026-01-05T09:00:00', ?, 'Gamma Inc.', "
                     "?, ?, ?)", rng.choice(("review", "approved", "rejected")), rng.choice(("gamma inc", None)),
               f"P-{n}", json.dumps(_doc(rng, n)), KEY)  # fmt: skip
    elif action == "undone" and on_po:  # a write under way, the PO asked inside it, then undone
        invoice, coding = rng.choice(on_po), InvoiceCoding.model_validate(_doc(rng, n, True))
        with pytest.raises(RuntimeError), store.session(), store._conn() as conn:
            conn.execute("UPDATE invoices SET status = 'rejected' WHERE id = ?", (invoice,))
            inside = match_invoice(coding, store)
            assert invoice not in [o["id"] for o in inside.other_invoices]
            assert repr(inside) == repr(match_invoice(coding, _Afresh(store)))
            raise RuntimeError("undone")
    elif action == "restore":
        store.restore_from(backup)
    else:
        return "nothing"
    return action


def _mend(path) -> None:
    """Every coding the match can't read made one it can again (each a change)."""
    with sqlite3.connect(path) as conn:
        for column in ("ai_output", "final_output"):
            conn.execute(f"UPDATE invoices SET {column} = ? WHERE CASE WHEN {column} IS NULL THEN 0 WHEN NOT "
                         f"json_valid({column}) THEN 1 WHEN json_type({column}) != 'object' THEN 1 ELSE "
                         f"json_type({column}, '$.line_items') = 'text' OR json_type({column}, '$.subtotal') = 'text' "
                         f"OR {column} LIKE '%\"quantity\": \"x\"%' END",
                         (json.dumps(_doc(random.Random(0), 0)),))  # fmt: skip


@pytest.mark.parametrize("seed, keep, kept_from", [(1, 1000, 3), (2, 1000, 3), (3, 8, 3), (4, 1000, 10**6)])
def test_each_workers_kept_po_gives_what_a_fresh_read_gives_after_any_writes_in_any_order(
    workers, tmp_path, monkeypatch, seed, keep, kept_from
):
    """D-202: random writes by two workers and plain SQL, in every way an invoice on a PO changes (added, approved
    onto it or off it, rejected, reopened, parked, deleted, exported and its batch undone, its lines and its approved
    coding changed, moved to another vendor, its vendor merged, its PO key changed alone, left with no vendor, a
    coding the match can't read, a write undone, a restore) and the PO's own lines; each worker asking between them,
    the changes of several writes taken at once, with a log of ``keep`` changes (8: some pruned before a worker asks).
    Every answer, to the last digit or the error raised, is what reading the PO's invoices afresh and matching each
    line again gives: the match, its checks, the review screen's PO section, the PO page; the PO kept whole (from
    ``kept_from`` invoices on) or read at each ask, its lines' matches kept."""
    monkeypatch.setattr(po_mod, "PO_KEPT_FROM", kept_from)
    rng = random.Random(seed)
    first, second = workers
    with first.running() as store:
        for n in range(5):
            _step(rng, "add", store, tmp_path, n, None)
    backup = first.store.backup_now("manual")
    _short_log(first.store.path, keep)
    plan = [*ACTIONS, *rng.choices(ACTIONS, [0.3 if a == "restore" else 1 for a in ACTIONS], k=70)]
    done, kept = [], 0
    for n, action in enumerate(plan, start=10):
        writer = rng.choice((first, second))
        with writer.running() as store:
            done.append(_step(rng, action, store, tmp_path, n, backup))
        if done[-1] == "restore":  # (the migration made the log's triggers as they are)
            _short_log(first.store.path, keep)
        for worker in (first, second):
            with worker.running() as store:
                coding = InvoiceCoding.model_validate(_doc(rng, n, True))
                exclude = rng.choice([*_ids(store.path), None])
                kept += (str(store.path), KEY) in (worker.kept if kept_from < 10**6 else worker.matched)
                assert _answers(store, coding, exclude) == _answers(_Afresh(store), coding, exclude), (
                    seed, n, done[-3:])  # fmt: skip
        if done[-1] == "broken":
            _mend(first.store.path)
    assert set(ACTIONS) - {"reopen", "unpark", "undo export"} <= set(done) and kept > 100


def _reads(monkeypatch) -> tuple[list, list]:
    """The invoices each read of a PO's reads (``_po_invoices_of``) and those each work-out matches (``_billed``)."""
    read, matched = [], []
    real_read, real_billed = purchasing_module.PurchasingMixin._po_invoices_of, po_mod._billed

    def reading(conn, ids):
        read.extend([list(ids)] if ids else [])
        return real_read(conn, ids)

    def billing(row, po_lines, done):
        matched.append(row["id"])
        return real_billed(row, po_lines, done)

    monkeypatch.setattr(purchasing_module.PurchasingMixin, "_po_invoices_of", staticmethod(reading))
    monkeypatch.setattr(po_mod, "_billed", billing)
    return read, matched


def test_a_big_pos_invoices_are_read_and_matched_again_only_where_they_changed(workers, tmp_path, monkeypatch):
    """D-202: a PO of PO_KEPT_FROM invoices or more is read and matched once; after a change to one of its invoices
    by another worker, that one alone is read and matched again; after a change elsewhere, none; after its own lines
    changed, none is read and every one is matched again. The answers are a fresh read's each time."""
    first, second = workers
    rng = random.Random(4)
    with first.running() as store:
        for n in range(4):
            _step(rng, "add", store, tmp_path, n, None)
    ids = _ids(first.store.path)
    coding = InvoiceCoding.model_validate(_doc(rng, 9, True))
    read, matched = _reads(monkeypatch)

    def ask():
        with first.running() as store:
            got = match_invoice(coding, store, ids[0])
            assert repr(got) == repr(match_invoice(coding, _Afresh(store), ids[0]))
        return got

    ask()
    assert read == [ids] and matched == ids
    del read[:], matched[:]
    ask()
    assert read == [] and matched == []
    with second.running() as other:
        other.park_invoice(ids[2], "Ann", "waiting")
        other.add_invoice(tmp_path / "x.pdf", _doc(rng, 20, po="PO-89904"), {})  # another PO's
    assert [o["status"] for o in ask().other_invoices] == ["review", "parked", "review"]
    assert read == [[ids[2]]] and matched == [ids[2]]
    del read[:], matched[:]
    _plain(first.store.path, "UPDATE po_lines SET unit_price = 2.0 WHERE po_key = ? AND line_number = 1", KEY)
    ask()
    assert read == [] and sorted(matched) == ids


def test_a_po_of_few_invoices_is_read_at_each_ask_and_not_kept(workers, tmp_path):
    """A PO of fewer than PO_KEPT_FROM invoices is read and matched at each ask, as before D-202; one that falls
    below it is let go."""
    first, _ = workers
    rng = random.Random(5)
    with first.running() as store:
        for n in range(2):
            _step(rng, "add", store, tmp_path, n, None)
        coding = InvoiceCoding.model_validate(_doc(rng, 9, True))
        assert repr(match_invoice(coding, store)) == repr(match_invoice(coding, _Afresh(store)))
        assert not first.kept
        _step(rng, "add", store, tmp_path, 3, None)
        match_invoice(coding, store)
        assert (str(store.path), KEY) in first.kept
        store.delete_invoice(_ids(store.path)[0], actor="Ann")
        assert repr(match_invoice(coding, store)) == repr(match_invoice(coding, _Afresh(store)))
        assert not first.kept


def test_a_change_an_older_ap_coder_made_without_the_log_reads_that_vendors_invoices_on_the_po_again(workers, tmp_path):
    """As B-1811 for a vendor's invoices: an older AP Coder's triggers count each vendor's changes and log none. A
    vendor whose count moved by more than the log says has its invoices on the PO read again."""
    first, _ = workers
    rng = random.Random(6)
    with first.running() as store:
        for n in range(4):
            _step(rng, "add", store, tmp_path, n, None)
        coding = InvoiceCoding.model_validate(_doc(rng, 9, True))
        match_invoice(coding, store)
        with sqlite3.connect(store.path) as conn:  # the older version's triggers: counting only
            for name in _LOGGING:
                conn.execute(f"DROP TRIGGER {name}")
                conn.execute(re.sub(r"; INSERT INTO vendor_changes .*? - \d+", "", SUMMARY_TRIGGERS[name]))
        _plain(store.path, "UPDATE invoices SET status = 'approved', final_output = ? WHERE id = ?",
               json.dumps(_doc(rng, 1, True)), _ids(store.path)[1])  # fmt: skip
        got = match_invoice(coding, store)
        assert repr(got) == repr(match_invoice(coding, _Afresh(store)))
        assert got.other_invoices[1]["status"] == "approved"


def test_a_pos_invoices_brought_up_to_date_are_those_of_one_moment(workers, tmp_path, monkeypatch):
    """As B-1812: which invoices quote the PO, the log and the invoices it names are read in one moment, so another
    worker's change between them is taken at the next ask, not half of it at this one (the invoice read again as
    after it, the one kept as before it)."""
    first, _ = workers
    rng = random.Random(7)
    with first.running() as store:
        for n in range(4):
            _step(rng, "add", store, tmp_path, n, None)
        coding = InvoiceCoding.model_validate(_doc(rng, 9, True))
        match_invoice(coding, store)
        ids = _ids(store.path)
        _plain(store.path, "UPDATE invoices SET status = 'parked' WHERE id = ?", ids[0])
        before = repr(match_invoice(coding, _Afresh(store)))
        real, raced = purchasing_module.PurchasingMixin._po_invoices_of, []

        def racing(conn, todo):
            if not raced:  # another worker's one write, just after the log was read: of an invoice this ask reads
                raced.append(1)  # again (ids[0]) and of one it takes as kept (ids[1])
                _plain(store.path, "UPDATE invoices SET status = CASE id WHEN ? THEN 'review' ELSE 'parked' END WHERE "
                                   "id IN (?, ?)", ids[0], ids[0], ids[1])  # fmt: skip
            return real(conn, todo)

        monkeypatch.setattr(purchasing_module.PurchasingMixin, "_po_invoices_of", staticmethod(racing))
        assert repr(match_invoice(coding, store)) == before and raced
        assert repr(match_invoice(coding, store)) == repr(match_invoice(coding, _Afresh(store)))


def _one_vendors(store: Store, tmp_path, rng: random.Random, n: int) -> list[int]:
    """``n`` invoices on PO-88213, all of one vendor (its count of changes and the log's, the same)."""
    for i in range(n):
        pdf = tmp_path / f"one-{i}.pdf"
        pdf.write_bytes(f"invoice {i}".encode())
        store.add_invoice(pdf, {**_doc(rng, i), "vendor_name": VENDORS[0]}, {})
    return _ids(store.path)


def test_a_po_asked_in_a_write_that_is_undone_is_neither_kept_nor_taken(workers, tmp_path):
    """Inside a write under way the log holds that write and the invoices read show it: kept, they would be taken
    once a later change took the undone write's place in the log, though the write was undone (as D-159's)."""
    first, _ = workers
    rng = random.Random(8)
    with first.running() as store:
        ids = _one_vendors(store, tmp_path, rng, 4)
        coding = InvoiceCoding.model_validate(_doc(rng, 9, True))
        match_invoice(coding, store)
        held = first.kept[(str(store.path), KEY)]
        with pytest.raises(RuntimeError), store.session(), store._conn() as conn:
            conn.execute("UPDATE invoices SET status = 'rejected' WHERE id = ?", (ids[1],))
            assert ids[1] not in [o["id"] for o in match_invoice(coding, store).other_invoices]
            assert first.kept[(str(store.path), KEY)] is held
            raise RuntimeError("undone")
        _plain(store.path, "UPDATE invoices SET invoice_date = '2026-02-02' WHERE id = ?", ids[2])  # (in its place)
        got = match_invoice(coding, store)
        assert repr(got) == repr(match_invoice(coding, _Afresh(store)))
        assert [o["status"] for o in got.other_invoices] == ["review"] * 4


def test_a_po_kept_before_a_restore_is_read_whole_after_it(workers, tmp_path):
    """After a restore the vendors' counts and the log are the backup's: a later change brings them back to those a
    PO was kept with before the restore, of other invoices. The new ``summary_id`` tells them apart."""
    first, _ = workers
    rng = random.Random(9)
    with first.running() as store:
        ids = _one_vendors(store, tmp_path, rng, 4)
        backup = store.backup_now("manual")
        _plain(store.path, "UPDATE invoices SET status = 'parked' WHERE id = ?", ids[1])
        coding = InvoiceCoding.model_validate(_doc(rng, 9, True))
        assert match_invoice(coding, store).other_invoices[1]["status"] == "parked"
        store.restore_from(backup)
        _plain(store.path, "UPDATE invoices SET invoice_date = '2026-02-02' WHERE id = ?", ids[2])
        got = match_invoice(coding, store)
        assert repr(got) == repr(match_invoice(coding, _Afresh(store)))
        assert [o["status"] for o in got.other_invoices] == ["review"] * 4


def test_a_change_an_older_ap_coder_made_after_the_po_was_brought_up_to_date_reads_that_vendors_invoices_again(
    workers, tmp_path
):
    """B-1811's rule after the PO was brought up to date once, not only after it was read whole: the stamp holds the
    count of every kept invoice's vendor, not only of those just read (here the other vendor's)."""
    first, _ = workers
    rng = random.Random(6)
    with first.running() as store:
        for i in range(4):  # two vendors
            pdf = tmp_path / f"v-{i}.pdf"
            pdf.write_bytes(f"invoice {i}".encode())
            store.add_invoice(pdf, {**_doc(rng, i), "vendor_name": VENDORS[i % 2]}, {})
        ids = _ids(store.path)
        coding = InvoiceCoding.model_validate(_doc(rng, 9, True))
        match_invoice(coding, store)
        _plain(store.path, "UPDATE invoices SET invoice_date = '2026-02-02' WHERE id = ?", ids[0])  # (logged)
        match_invoice(coding, store)  # brought up to date: ids[0] alone read again
        with sqlite3.connect(store.path) as conn:  # the older version's triggers: counting only
            for name in _LOGGING:
                conn.execute(f"DROP TRIGGER {name}")
                conn.execute(re.sub(r"; INSERT INTO vendor_changes .*? - \d+", "", SUMMARY_TRIGGERS[name]))
        _plain(store.path, "UPDATE invoices SET status = 'parked' WHERE id = ?", ids[1])  # the other vendor's
        got = match_invoice(coding, store)
        assert repr(got) == repr(match_invoice(coding, _Afresh(store)))
        assert got.other_invoices[1]["status"] == "parked"


def test_a_kept_po_is_counted_at_its_size_within_the_bound(workers, tmp_path):
    """The bound holds only if each kept PO is counted at its bytes, and again once it changed."""
    first, _ = workers
    rng = random.Random(3)
    with first.running() as store:
        ids = _one_vendors(store, tmp_path, rng, 6)
        coding = InvoiceCoding.model_validate(_doc(rng, 9, True))
        match_invoice(coding, store)
        entry = first.kept[(str(store.path), KEY)]
        assert first.kept.held == entry.size == size_of(replace(entry, size=0)) > 6 * 1000
        _plain(
            store.path,
            "UPDATE invoices SET ai_output = json_set(ai_output, '$.line_items', json(?)) WHERE id = ?",
            json.dumps([{"description": "x" * 20_000, "quantity": 1, "unit_price": 1, "amount": 1}]),
            ids[0],
        )
        match_invoice(coding, store)
        again = first.kept[(str(store.path), KEY)]
        assert first.kept.held == again.size == size_of(replace(again, size=0)) >= entry.size + 15_000
        assert first.kept.held <= po_mod.PO_KEPT_MOST


def _northwind(store: Store, tmp_path, n: int) -> list[int]:
    """``n`` invoices on PO-88213 of one vendor, each with the sample's five lines."""
    for i in range(n):
        pdf = tmp_path / f"nw-{i}.pdf"
        pdf.write_bytes(f"invoice {i}".encode())
        store.add_invoice(pdf, {**_gt(NW), "invoice_number": f"NW-{i}"}, {})
    return _ids(store.path)


def test_an_invoice_read_again_alone_shares_the_kept_rows_texts(workers, tmp_path):
    """A kept PO's lines hold each text once, keys and values, also an invoice read again alone after a change: a PO
    brought up to date an invoice at a time holds what it held (at 300,000: 22.5 MB, not 30.2)."""
    first, _ = workers
    with first.running() as store:
        ids = _northwind(store, tmp_path, 4)
        coding = InvoiceCoding.model_validate(_gt(NW))
        match_invoice(coding, store)
        _plain(store.path, "UPDATE invoices SET invoice_date = '2026-02-02' WHERE id = ?", ids[1])
        got = match_invoice(coding, store)
        assert repr(got) == repr(match_invoice(coding, _Afresh(store)))
        one, two = (o["coding"]["line_items"][0] for o in got.other_invoices[:2])
        assert one is not two and one == two and one["description"] is two["description"]
        assert all(a is b for a, b in zip(one, two, strict=True))  # (its keys)


def test_a_po_read_at_each_ask_matches_its_invoices_lines_once_while_its_lines_stay(workers, tmp_path, monkeypatch):
    """A PO of fewer than PO_KEPT_FROM invoices is read at each ask, its invoices' lines' matches kept in the process
    (``po._MATCHED``): they are matched again only once the PO's lines changed, whatever the descriptions (the pairs'
    cache holds 8,192); each worker its own. The answers are a fresh read's each time."""
    first, second = workers
    monkeypatch.setattr(po_mod, "PO_KEPT_FROM", 10**6)
    calls, real = [], po_mod._po_candidates
    monkeypatch.setattr(po_mod, "_po_candidates", lambda *args: calls.append(1) or real(*args))
    coding = InvoiceCoding.model_validate(_gt(NW))
    own = len(coding.line_items)

    def ask(worker):
        with worker.running() as store:
            del calls[:]
            got, n = repr(match_invoice(coding, store)), len(calls)
            assert got == repr(match_invoice(coding, _Afresh(store)))
        return n

    with first.running() as store:
        _northwind(store, tmp_path, 4)
    assert ask(first) == own + own and ask(first) == own  # (the invoices' 5 lines once, then the invoice's own alone)
    assert ask(second) == own + own and not first.kept and (str(first.store.path), KEY) in first.matched
    _plain(first.store.path, "UPDATE po_lines SET unit_price = 2.0 WHERE po_key = ? AND line_number = 1", KEY)
    assert ask(first) == own + own and ask(first) == own


# --- JD Edwards' open PO lines and the voucher match (D-264) -------------------------------------------------------


def _jde_pos(store, lines=None):
    """The made-up JD Edwards open PO lines export (``jde_exports.open_po_lines_xlsx``; ``lines``: the one-row
    invoice's PO) read and loaded with the columns the Purchase orders page finds, none picked by hand."""
    from ap_coder.bench import jde_exports
    from ap_coder.erp.import_specs import PURCHASE_ORDERS, check
    from ap_coder.web.files import read_sheet
    from tests.pdfs import one_row_po_lines

    data = jde_exports.open_po_lines_xlsx(one_row_po_lines() if lines is None else lines)
    sheet, _ = read_sheet(jde_exports.OPEN_PO_FILE, data)
    found = check(PURCHASE_ORDERS, list(sheet.columns))
    assert found.ok and not found.unused, found  # every column of the export read, none picked by hand
    rows, skipped = rows_from_records(sheet.to_dict("records"), found.found)
    assert skipped == 0
    store.import_purchase_orders(rows)
    return rows


def test_a_jd_edwards_open_po_lines_export_loads_with_no_column_picked_by_hand(tmp_path):
    """D-264: JD Edwards' open order lines (Open Order Inquiry's grid, exported) are read by their own column names:
    the order type and company and each line's own number (12.000) are kept for the voucher match, the supplier is
    its address number (its name from the vendor list), the account string is the business unit and the GL code."""
    from ap_coder.bench import jde_company, jde_exports
    from tests.pdfs import ONE_ROW_ACCOUNT, ONE_ROW_PO, ONE_ROW_SUPPLIER, ONE_ROW_SUPPLIER_NUMBER

    store = Store(tmp_path / "ap.db")
    store.import_vendor_master([{"vendor_name": ONE_ROW_SUPPLIER, "erp_id": str(ONE_ROW_SUPPLIER_NUMBER),
                                 "status": "active"}], by_erp_id=True)  # fmt: skip
    _jde_pos(store)
    po = store.purchase_order(po_key(ONE_ROW_PO))
    assert (po["order_type"], po["order_company"], po["supplier_number"]) == ("OP", "00210", "4471001")
    assert po["vendor_name"] == ONE_ROW_SUPPLIER and po["status"] == "open"
    assert [(li["line_number"], li["erp_line"], li["uom"], li["quantity"], li["open_quantity"], li["amount"])
            for li in po["lines"]] == [(12, "12.000", "EA", 100, 100, 599.0), (13, "13.000", "EA", 1, 1, 57.5),
                                       (14, "14.000", "EA", 1, 1, 32.0)]  # fmt: skip
    business_unit, code = ONE_ROW_ACCOUNT.split(".", 1)
    assert {(li["cost_center"], li["gl_code"]) for li in po["lines"]} == {(business_unit, code)}
    # The made-up company's own: several orders, each with a freight line, a line received closing nothing.
    truth = jde_company.build(1, "small", 2024)
    lines = jde_exports.open_po_lines(truth)
    rows = _jde_pos(store, lines)
    assert len(rows) == len(lines) and {r["order_type"] for r in rows} == {"OP"}
    assert all(r["status"] == "open" for r in rows) and sum(r["description"] == "FREIGHT" for r in rows) >= 3


def test_jd_edwards_statuses_close_a_line_and_a_supplier_column_of_digits_is_its_number():
    """D-264: next status 999 is a closed line, last status 980 a cancelled one; JD Edwards' "Supplier" column holds
    the address number, never a name to compare with the invoice's supplier."""
    records = [{"Order Number": "41", "Supplier": "4471001", "Description": "Toner", "Quantity Ordered": 2,
                "Unit Cost": 40, "Next Status": nxt, "Last Status": last, "Currency": "CAD"}
               for nxt, last in (("400", "220"), ("999", "400"), ("400", "980"))]  # fmt: skip
    rows, _ = rows_from_records(records, map_columns(list(records[0])))
    assert [r["status"] for r in rows] == ["open", "closed", "closed"]
    assert {(r["vendor_name"], r["supplier_number"], r["currency"]) for r in rows} == {("", "4471001", "CAD")}
    assert map_columns(["Or Ty", "Order Co", "UM", "Quantity Open", "Account Number", "Cur Cod"]) == {
        "order_type": "Or Ty", "order_company": "Order Co", "open_quantity": "Quantity Open", "uom": "UM",
        "account_number": "Account Number", "currency": "Cur Cod"}  # fmt: skip


def test_rows_of_order_number_0_or_type_star_and_text_lines_are_left_out_of_an_orders_lines():
    """B-3070: JD Edwards' order detail (F4311) holds rows that are no order's line: a row of order number 0 or order
    type "*" (what such a row is, no public JD Edwards page says) and an order's text lines (line type T: words,
    nothing ordered). Neither is loaded, never matched to an invoice line or added to an order's total; they count as
    skipped."""
    titles = ["Order Number", "Or Ty", "Ln Ty", "Line Number", "Line Description", "Original Ordered Amount"]
    rows = [[0, "*", "", 0, "PLACEHOLDER", 0], ["00000000", "OP", "J", 1, "SITE FENCING", 500],
            [12345678, "*", "J", 1, "SITE FENCING", 500], [12345678, "OP", "J", 1, "SITE FENCING", 1234.56],
            [12345678, "OP", "t", 2, "SEE THE ATTACHED SCOPE OF WORK", 0],
            [12345678, "OP", "N", 3, "SAFETY SIGNS", 100]]  # fmt: skip
    records = [dict(zip(titles, row, strict=True)) for row in rows]
    columns = map_columns(titles)
    assert columns["line_type"] == "Ln Ty"
    read, skipped = rows_from_records(records, columns)
    assert [(r["po_number"], r["erp_line"], r["amount"]) for r in read] == [
        ("12345678", "1.000", 1234.56),
        ("12345678", "3.000", 100.0),
    ]
    assert skipped == 4


def test_a_foreign_order_named_by_jd_edwards_base_currency_field_is_read_in_its_own_currency():
    """B-3071: a query of F4311 gives the company's currency in BCRC (PDBCRC, or its data dictionary title "Currency
    Code - Base"): an order in USD of a company in CAD has its unit cost, amount and open amount in the foreign columns,
    never the company's amounts compared with a USD invoice."""
    for base in ("BCRC", "PDBCRC", "F4311.PDBCRC", "Currency Code - Base"):
        titles = ["PDDOCO", "PDDSC1", "PDCRCD", base, "PDUORG", "PDPRRC", "PDAEXP", "PDAOPN", "PDFRRC", "PDFEA",
                  "PDFAP"]  # fmt: skip
        records = [dict(zip(titles, row, strict=True)) for row in (
            [12345678, "ANCHOR BOLTS", "USD", "CAD", 400, 3.4, 1360, 680, 2.5, 1000, 500],
            [12345679, "WASHERS", "CAD", "CAD", 100, 1.5, 150, 150, 0, 0, 0])]  # fmt: skip
        columns = map_columns(titles)
        assert columns["base_currency"] == base
        rows, _ = rows_from_records(records, columns)
        assert [(r["currency"], r["unit_price"], r["amount"], r["open_amount"]) for r in rows] == [
            ("USD", 2.5, 1000.0, 500.0), ("CAD", 1.5, 150.0, 150.0)], base  # fmt: skip


def test_a_foreign_order_never_mixes_the_companys_amount_with_its_own_foreign_ones():
    """B-3080: a file with some of an order's foreign columns and not all (the build sheet's report 6 had the foreign
    unit cost and open amount, not the foreign ordered amount): a foreign order's line amount is worked out in its own
    currency (its quantity at its foreign unit cost), never the company's amount beside its foreign unit cost and open
    amount; the build sheet's report 6 has the foreign ordered amount too. A file with no foreign column reads the
    amounts it has, as before."""
    from ap_coder.bench.jde_exports import BUILD_SHEET

    titles = ["PDDOCO", "PDDSC1", "PDCRCD", "PDBCRC", "PDUORG", "PDPRRC", "PDAEXP", "PDAOPN", "PDFRRC", "PDFAP"]
    record = dict(zip(titles, [12345678, "ANCHOR BOLTS", "USD", "CAD", 100, 1.6667, 166.67, 166.67, 1.2345, 123.45],
                      strict=True))  # fmt: skip
    rows, _ = rows_from_records([record], map_columns(titles))
    assert [(r["unit_price"], r["amount"], r["open_amount"]) for r in rows] == [(1.2345, 123.45, 123.45)]
    domestic = titles[:8]
    rows, _ = rows_from_records([{t: record[t] for t in domestic}], map_columns(domestic))
    assert [(r["unit_price"], r["amount"], r["open_amount"]) for r in rows] == [(1.6667, 166.67, 166.67)]
    assert "PDFEA" in {field for field, _title in BUILD_SHEET["purchase_orders"]}


def test_an_orders_base_currency_is_its_companys_when_the_file_gives_none(tmp_path):
    """D-341, gate PO-LIN-30: report 6 has no join to the companies (F0010), so it gives no base currency, or a blank
    one: an order's base currency is then its order company's, as the companies loaded give it (report 9), else
    Settings'. A USD order of a company in CAD is a foreign order (its foreign unit cost 1.2345 used); a USD order of a
    company in USD is the company's own (its unit cost used, never the blank foreign one); on card 6 and the Purchase
    orders page alike."""
    import pandas as pd

    from ap_coder.coding.companies import COMPANIES_SETTING
    from ap_coder.erp import jde_settings
    from ap_coder.web.pages.jde_files import load_orders

    store = Store(tmp_path / "ap.db")
    store.set_setting(COMPANIES_SETTING, json.dumps({
        "00123": {"name": "MADE-UP CANADA LTD", "currency": "CAD", "country": "CA"},
        "00456": {"name": "MADE-UP STATES INC", "currency": "USD", "country": "US"}}))  # fmt: skip
    titles = ["Order Number", "Or Ty", "Order Co", "Line Number", "Line Description", "Curr", "Quantity Ordered",
              "Unit Cost", "Foreign Unit Cost"]  # fmt: skip
    rows = [
        [12345678, "OP", "00123", 1, "ANCHOR BOLTS", "USD", 100, 1.6667, 1.2345],
        [12345679, "OP", "00456", 1, "ANCHOR BOLTS", "USD", 100, 1.2345, None],
        [12345680, "OP", "00999", 1, "ANCHOR BOLTS", "USD", 100, 1.6667, 1.2345],
    ]  # (a company not loaded: CAD)
    records = [dict(zip(titles, row, strict=True)) for row in rows]
    expected = [("USD", 1.2345, 123.45), ("USD", 1.2345, 123.45), ("USD", 1.2345, 123.45)]
    base_of = jde_settings.currencies_of(store)
    for blank in (False, True):  # no base currency column; one whose cells are blank
        mine = [{**r, "Base Curr": ""} for r in records] if blank else records
        read, _ = rows_from_records(mine, map_columns(list(mine[0])), base_of=base_of)
        assert [(r["currency"], r["unit_price"], r["amount"]) for r in read] == expected, blank
    load_orders(store, [pd.DataFrame(records)])
    assert [store.purchase_order(f"{company}-OP-{number}")["lines"][0]["unit_price"]
            for number, company in (("12345678", "00123"), ("12345679", "00456"), ("12345680", "00999"))] == [
                1.2345, 1.2345, 1.2345]  # fmt: skip


def test_a_change_orders_line_never_takes_the_place_of_the_orders_own_line_of_its_number(tmp_path):
    """B-3072: a line of an order is named by its order suffix (SFXO) and its line number: a change order's line (suffix
    001, line 1.000) is another line than the order's own line 1.000 (suffix 000). Both are loaded and kept, each with
    its suffix, from one sheet or two."""
    import pandas as pd

    from ap_coder.web.pages.jde_files import load_orders

    titles = ["Order Number", "Or Ty", "Order Co", "Order Suffix", "Line Number", "Line Description",
              "Original Ordered Amount", "Amount To Receive"]  # fmt: skip
    rows = [[12345678, "OS", "00123", "000", 1, "SITE WORK", 100000, 100000],
            [12345678, "OS", "00123", "001", 1, "EXTRA ROCK EXCAVATION", 12345.67, 12345.67],
            [12345678, "OS", "00123", "", 2, "CONCRETE", 50000, 50000]]  # fmt: skip
    records = [dict(zip(titles, row, strict=True)) for row in rows]
    read, _ = rows_from_records(records, map_columns(titles))
    assert [(r["order_suffix"], r["erp_line"]) for r in read] == [("", "1.000"), ("001", "1.000"), ("", "2.000")]
    for sheets in ([records], [records[:1], records[1:]]):
        store = Store(tmp_path / f"ap{len(sheets)}.db")
        load_orders(store, [pd.DataFrame(sheet) for sheet in sheets])
        lines = store.purchase_order("00123-OS-12345678")["lines"]
        assert sorted((li["order_suffix"], li["erp_line"], li["description"], li["amount"]) for li in lines) == [
            ("", "1.000", "SITE WORK", 100000.0), ("", "2.000", "CONCRETE", 50000.0),
            ("001", "1.000", "EXTRA ROCK EXCAVATION", 12345.67)]  # fmt: skip


_FENCING = ["Order Number", "Or Ty", "Order Co", "Supplier Name", "Line Number", "Line Description",
            "Quantity Ordered", "Unit Cost", "Last Status", "Next Status"]  # fmt: skip


def _fencing_line(order, n, words, last, nxt, company="00123"):
    """A made-up order line of report 6, JD Edwards' last and next status as given."""
    return dict(zip(_FENCING, [order, "OP", company, "MADE-UP FENCING LTD", n, words, 10, 123.45, last, nxt],
                    strict=True))  # fmt: skip


def _fencing_coding(number, words):
    """A made-up invoice quoting ``number`` with one line of ``words``: 10 at 123.45."""
    return InvoiceCoding.model_validate({
        "vendor_name": "MADE-UP FENCING LTD", "invoice_number": "F-1", "invoice_date": "2026-11-02",
        "po_number": str(number), "currency": "CAD", "subtotal": 1234.5, "tax_total": 61.73, "grand_total": 1296.23,
        "confidence_score": 0.9,
        "line_items": [{"line_number": 1, "description": words, "quantity": 10, "unit_price": 123.45,
                        "amount": 1234.5, "predicted_gl_code": "", "predicted_cost_center": ""}]})  # fmt: skip


def _fencing_bill(store, number, words):
    """(the codes found, the PO lines matched) of ``_fencing_coding``'s invoice."""
    match = match_invoice(_fencing_coding(number, words), store)
    return {f[1] for f in match.findings}, [m.po_line for m in match.lines if m.po_line is not None]


def test_closed_and_cancelled_po_lines_are_never_matched_and_an_order_gone_from_a_newer_pull_is_closed(tmp_path):
    """D-344, gate PO-LIN-27: report 6 keeps the closed lines. An order whose every line is closed (next status 999)
    gives PO_CLOSED and none of its lines is matched; a cancelled line (last status 980) is never matched, beside an
    open line (left out) or in an order whose every line is cancelled; a status of the company's own that closes a line,
    typed in Settings, closes it too. An order of a company and order type in the whole of a newer pull that no longer
    has it (it closed and aged out of the pull) is closed; another company's is left as it was, and a part of a pull
    closes none."""
    import pandas as pd

    from ap_coder.erp import jde_settings
    from ap_coder.web.pages.jde_files import load_orders

    store = Store(tmp_path / "ap.db")
    first = [_fencing_line(12345678, 1, "CHAIN LINK FENCE", "400", "999"),
             _fencing_line(12345678, 2, "FENCE POSTS", "220", "999"),
             _fencing_line(12345679, 1, "CHAIN LINK FENCE", "220", "400"),
             _fencing_line(12345679, 2, "GATE HARDWARE", "980", "999"),
             _fencing_line(12345680, 1, "GATE HARDWARE", "980", "999"),
             _fencing_line(12345681, 1, "GATE HARDWARE", "985", "400"),
             _fencing_line(12345682, 1, "FENCE POSTS", "220", "400"),
             _fencing_line(22222222, 1, "FENCE POSTS", "220", "400", company="00456")]  # fmt: skip
    load_orders(store, [pd.DataFrame(first)])
    codes, matched = _fencing_bill(store, 12345678, "CHAIN LINK FENCE")
    assert "PO_CLOSED" in codes and matched == []
    codes, matched = _fencing_bill(store, 12345679, "GATE HARDWARE")
    assert "PO_CLOSED" not in codes and "PO_LINE_NOT_ON_PO" in codes and matched == []
    codes, matched = _fencing_bill(store, 12345680, "GATE HARDWARE")
    assert "PO_CLOSED" in codes and matched == []
    assert _fencing_bill(store, 12345681, "GATE HARDWARE") == ({"PO_MATCHED"}, [1])  # (985: not typed, open)
    settings = jde_settings.load(store)
    settings.po_closed_statuses = ["980", "985"]
    jde_settings.save(store, settings)
    load_orders(store, [pd.DataFrame(first)])
    codes, matched = _fencing_bill(store, 12345681, "GATE HARDWARE")
    assert "PO_CLOSED" in codes and matched == []
    assert store.purchase_order("00123-OP-12345682")["status"] == "open"
    load_orders(store, [pd.DataFrame(first[2:4])])  # a part of a newer pull: nothing closed (D-361)
    assert store.purchase_order("00123-OP-12345682")["status"] == "open"
    # the whole of a newer pull: 12345679 alone of company 00123's orders (OP)
    load_orders(store, [pd.DataFrame(first[2:4])], close_missing=True)
    assert {n: store.purchase_order(n)["status"] for n in ("00123-OP-12345679", "00123-OP-12345682",
                                                           "00456-OP-22222222")} == {
        "00123-OP-12345679": "open", "00123-OP-12345682": "closed", "00456-OP-22222222": "open"}  # fmt: skip
    codes, matched = _fencing_bill(store, 12345682, "FENCE POSTS")
    assert "PO_CLOSED" in codes and matched == []


def test_an_order_on_hold_or_waiting_for_approval_is_warned_on_and_its_headers_retainage_is_read(tmp_path):
    """D-345: report 6 joined to its order's header (F4301) gives each line the order's hold code (PHHOLD), retainage
    percent (PHPCRT) and retainage flag (PHRETI), every order type an invoice bills (OP, OS, a company's own: made-up
    ZB, ZM and OZ) loaded and matched alike. An order with a hold code gives PO_ON_HOLD (a warning: a person confirms it
    may be billed); so does one whose lines' next status is one typed in Settings as waiting for an approval (made-up
    333; none by default). The header's retainage percent is each line's; an order whose flag is Y is no subcontract
    by that alone (D-363)."""
    import pandas as pd

    from ap_coder.erp import jde_settings
    from ap_coder.web.pages.jde_files import load_orders

    titles = ["PDDOCO", "PDDCTO", "PDKCOO", "ABALPH", "PDLNID", "PDDSC1", "PDUORG", "PDPRRC", "PDLTTR", "PDNXTR",
              "PHPCRT", "PHHOLD", "PHRETI"]  # fmt: skip
    rows = [
        [12345678, "ZB", "00123", "MADE-UP FENCING LTD", 1, "FENCE POSTS", 10, 123.45, "220", "400", 0, "ZZ", "N"],
        [12345679, "OP", "00123", "MADE-UP FENCING LTD", 1, "FENCE POSTS", 10, 123.45, "220", "333", 0, "", "N"],
        [12345680, "ZM", "00123", "MADE-UP FENCING LTD", 1, "FENCE POSTS", 10, 123.45, "220", "400", 10, "", "Y"],
        [12345681, "OZ", "00123", "MADE-UP FENCING LTD", 1, "FENCE POSTS", 10, 123.45, "220", "400", 0, "", ""],
        [12345682, "OP", "00123", "MADE-UP FENCING LTD", 1, "FENCE POSTS", 10, 123.45, "220", "400", 0, "", "Y"],
    ]
    records = [dict(zip(titles, row, strict=True)) for row in rows]
    store = Store(tmp_path / "ap.db")
    load_orders(store, [pd.DataFrame(records)])
    codes = {number: _fencing_bill(store, number, "FENCE POSTS") for number in range(12345678, 12345683)}
    assert codes[12345678] == ({"PO_ON_HOLD"}, [1]) and codes[12345681] == ({"PO_MATCHED"}, [1])
    assert codes[12345679] == ({"PO_MATCHED"}, [1])  # (333: not typed as waiting for an approval)
    on_hold = next(f for f in match_invoice(_fencing_coding(12345678, "FENCE POSTS"), store).findings
                   if f[1] == "PO_ON_HOLD")  # fmt: skip
    assert on_hold[0] == "warning" and "hold code ZZ" in on_hold[2]
    orders = {n: store.purchase_order(f"00123-{kind}-{n}") for n, kind in ((12345680, "ZM"), (12345682, "OP"),
                                                                           (12345681, "OZ"))}  # fmt: skip
    assert [li["retainage"] for li in orders[12345680]["lines"]] == [10.0]
    assert [po_mod.is_subcontract(orders[n]) for n in (12345680, 12345682, 12345681)] == [True, False, False]
    settings = jde_settings.load(store)
    settings.po_approval_statuses = ["333"]
    jde_settings.save(store, settings)
    load_orders(store, [pd.DataFrame(records)])
    codes, matched = _fencing_bill(store, 12345679, "FENCE POSTS")
    assert codes == {"PO_ON_HOLD"} and matched == [1]
    said = next(f[2] for f in match_invoice(_fencing_coding(12345679, "FENCE POSTS"), store).findings)
    assert "waiting for an approval" in said and "333" in said


def _freight_invoice(**kw):
    from tests.pdfs import ONE_ROW_PO

    lines = [{"line_number": 1, "description": "CB-220 Non-Woven Lunch Cooler Bag, 2 colour", "quantity": 100,
              "unit_price": 5.99, "amount": 599.0, "predicted_gl_code": "6420.2210",
              "predicted_cost_center": "0312005561"},
             {"line_number": 2, "description": "SETUP Lunch Cooler Setup", "quantity": 1, "unit_price": 57.5,
              "amount": 57.5, "predicted_gl_code": "6420.2210", "predicted_cost_center": "0312005561"},
             {"line_number": 3, "description": kw.pop("freight", "Freight Amount"), "quantity": 0, "unit_price": 32.0,
              "amount": 32.0, "predicted_gl_code": "6420.2210", "predicted_cost_center": "0312005561"}]  # fmt: skip
    return InvoiceCoding.model_validate({
        "vendor_name": "Prairie Promo Supply Inc.", "invoice_number": "118204", "invoice_date": "2026-09-14",
        "po_number": ONE_ROW_PO, "currency": "CAD", "subtotal": 688.5, "tax_total": 34.43, "grand_total": 722.93,
        "confidence_score": 0.9, "line_items": lines, **kw})  # fmt: skip


def test_a_freight_line_pairs_with_the_freight_line_of_its_po_whatever_its_words(tmp_path):
    """D-264: the invoice's freight ("Freight Amount", "Shipping & handling", or the reader's own words for a charge
    printed beside the subtotal) has no word of the PO's freight line ("DELIVERY CHARGE"): it was paired by its
    price alone, or matched nothing at another price. A charge pairs with a charge, its quantity matched 1."""
    from ap_coder.ai.offline_coder import READ_CHARGE

    store = Store(tmp_path / "ap.db")
    _jde_pos(store)
    for freight in ("Freight Amount", "Shipping & handling", READ_CHARGE):
        coding = _freight_invoice(freight=freight)
        coding.line_items[2].unit_price = coding.line_items[2].amount = 30.0  # not the PO's price: words alone
        match = match_invoice(coding, store)
        assert [(m.po_line, m.po_erp_line, m.matched_quantity) for m in match.lines] == [
            (12, "12.000", 100),
            (13, "13.000", 1),
            (14, "14.000", 1),
        ], freight
    assert not po_mod.is_charge("Same-day document courier - downtown runs")  # a courier's service: no charge
    # Only a charge pairs with the freight line so: a line of goods of no word of any PO line matches none
    coding = _freight_invoice(freight="Artwork proof")
    coding.line_items[2].unit_price = coding.line_items[2].amount = 30.0
    assert match_invoice(coding, store).lines[2].po_line is None


def test_the_voucher_match_names_each_po_line_and_guesses_none(tmp_path):
    """D-264: the voucher match of an invoice on a JD Edwards PO, a row for each line: the order number, type and
    company, the PO line's own number, the quantity and amount matched, its unit and account. A line that matches no
    PO line, a PO not loaded or loaded without JD Edwards' line numbers: held, said in plain words."""
    from tests.pdfs import ONE_ROW_ACCOUNT, ONE_ROW_PO

    store = Store(tmp_path / "ap.db")
    _jde_pos(store)
    matched = po_mod.voucher_match(match_invoice(_freight_invoice(), store), ONE_ROW_PO)
    assert matched.held == []
    assert {(r.order_number, r.order_type, r.order_company, r.uom, r.account) for r in matched.rows} == {
        (ONE_ROW_PO, "OP", "00210", "EA", ONE_ROW_ACCOUNT)}  # fmt: skip
    assert [(r.line, r.quantity, r.amount) for r in matched.rows] == [("12.000", 100, 599.0), ("13.000", 1, 57.5),
                                                                       ("14.000", 1, 32.0)]  # fmt: skip
    odd = _freight_invoice()
    odd.line_items[1].description, odd.line_items[1].unit_price = "Artwork proof", 45.0
    held = po_mod.voucher_match(match_invoice(odd, store), ONE_ROW_PO)
    assert len(held.rows) == 2 and held.held == [
        "line 2 “Artwork proof” matches no line of PO 40917 (none is guessed): correct the line or the PO "
        "number, or match it in JD Edwards by hand"]  # fmt: skip
    assert po_mod.voucher_match(None, "40918").held == [
        "PO 40918 is not in the purchase orders loaded: load its open lines from JD Edwards (Purchase orders), then "
        "make the keying sheet again, or clear the PO number if the invoice is on no purchase order"]  # fmt: skip
    # (the same order, D-267: its company and type, loaded again without JD Edwards' line numbers)
    store.import_purchase_orders([{**r, "erp_line": "", "order_type": "OP", "order_company": "00210"}
                                  for r in rows_from_records(
        [{"po": ONE_ROW_PO, "desc": "LUNCH COOLER BAG NON-WOVEN 2C", "qty": 100, "price": 5.99}],
        map_columns(["po", "desc", "qty", "price"]))[0]])  # fmt: skip
    one = _freight_invoice()
    one.line_items = one.line_items[:1]
    assert po_mod.voucher_match(match_invoice(one, store), ONE_ROW_PO).held == [
        "PO 40917 line 1 has no JD Edwards line number in the purchase orders loaded: load the PO's open lines from "
        "JD Edwards again"]  # fmt: skip


ACCOUNT_PARTS = [
    ("Cost Center", "Obj Acct", "Sub"),
    ("Business Unit", "Object Account", "Subsidiary"),
    ("Business Unit", "Obj Acct", "Sub"),
]


@pytest.mark.parametrize("parts", ACCOUNT_PARTS)
def test_an_account_in_another_format_is_read_from_its_cost_center_object_and_subsidiary(parts):
    """D-266: F4311's account number is as the line was entered (a short account ID after "*", for one); the build
    sheet adds the line's cost center, object and subsidiary, which are read then. One written as business
    unit.object.subsidiary is read as before."""
    head = ["Order Number", "Line Description", "Amount To Receive", "Account Number", *parts]
    records = [dict(zip(head, row, strict=True)) for row in (
        ["59000", "TONER", "40.00", "*00123456", "   21061010", "7200", "01"],
        ["59000", "PAPER", "10.00", "", "   21061010", "7210", ""],
        ["59001", "FREIGHT", "15.00", "0021061010.7410", "   21061010", "7200", "01"])]  # fmt: skip
    rows, skipped = po_mod.rows_from_records(records, po_mod.map_columns(head))
    assert skipped == 0 and [(r["cost_center"], r["gl_code"]) for r in rows] == [
        ("21061010", "7200.01"), ("21061010", "7210"), ("0021061010", "7410")]  # fmt: skip


def test_a_line_titled_by_the_data_dictionary_takes_its_own_cost_center_never_its_orders_business_unit():
    """B-3068: F4311 titled as ReportsNow titles it (B-3067) names the line's cost center (OMCU) "Business Unit -
    Object Account" and the order's business unit (MCU) "Business Unit"; with both in the query, a line entered by a
    short account ID took the order's business unit as its cost center, so its PO coding was another account."""
    head = ["Document (Order No, Invoice, etc.)", "Description", "Amount - Open",
            "Account Number - Input (Mode Unknown)", "Business Unit", "Business Unit - Object Account",
            "Object Account", "Subsidiary"]  # fmt: skip
    records = [dict(zip(head, row, strict=True)) for row in (
        ["59000", "TONER", "40.00", "*00123456", "          30", "   21061010", "7200", "01"],
        ["59001", "FREIGHT", "15.00", "0021061010.7410", "          30", "   21061010", "7200", "01"])]  # fmt: skip
    rows, skipped = po_mod.rows_from_records(records, po_mod.map_columns(head))
    assert skipped == 0 and [(r["cost_center"], r["gl_code"]) for r in rows] == [
        ("21061010", "7200.01"), ("0021061010", "7410")]  # fmt: skip


def test_a_lump_sum_line_jd_edwards_exports_with_a_quantity_and_cost_of_0_is_matched_by_its_open_amount(tmp_path):
    """B-2660: JD Edwards keeps 0, never blank, for the quantity and unit cost of a PO line entered as an amount (a
    service, a lump sum), and Open Order Inquiry's export gives it so with its Amount Open alone. The line was read as
    0 ordered at $0.00: its invoice was warned over the PO price (+100%), over the quantity ordered and over the PO
    total, and its voucher match row "1 matched, but JD Edwards had 0 open". It is a line of an amount, its open one."""
    from tests.pdfs import ONE_ROW_PO

    head = ["Order Number", "Or Ty", "Order Co", "Line Number", "Address Number", "Description", "Quantity Ordered",
            "Quantity Open", "Amount Open", "Unit Cost", "UM", "Account Number", "Cur Cod"]  # fmt: skip
    records = [dict(zip(head, row, strict=True)) for row in (
        [ONE_ROW_PO, "OP", "00210", 12.0, 4471001, "LUNCH COOLER BAG NON-WOVEN 2C", 100, 100, 599.0, 5.99, "EA",
         "0312005561.6420.2210", "CAD"],
        [ONE_ROW_PO, "OP", "00210", 13.0, 4471001, "COOLER BAG SETUP", 0, 0, 57.5, 0, "", "0312005561.6420.2210",
         "CAD"],
        [ONE_ROW_PO, "OP", "00210", 14.0, 4471001, "DELIVERY CHARGE", 1, 1, 32.0, 32.0, "EA", "0312005561.6420.2210",
         "CAD"])]  # fmt: skip
    rows, _ = rows_from_records(records, map_columns(head))
    assert [(r["quantity"], r["unit_price"], r["amount"], r["amount_only"]) for r in rows][1] == (1.0, 57.5, 57.5, True)
    store = Store(tmp_path / "ap.db")
    store.import_purchase_orders(rows)
    match = match_invoice(_freight_invoice(), store)
    assert [f[1] for f in match.findings] == ["PO_MATCHED"], match.findings
    matched = po_mod.voucher_match(match, ONE_ROW_PO)
    assert [(r.line, r.quantity, r.amount, r.no_quantity) for r in matched.rows][1] == ("13.000", 1, 57.5, True)


def test_a_po_line_billed_by_amount_is_checked_against_what_jd_edwards_has_open_as_its_left_to_expense_is(tmp_path):
    """B-2666: the pilot's order details grid as it comes (D-264) gives each open line's Amount To Receive alone: the
    line is billed by amount, that open amount its only amount. Progress billing (a line billed by several invoices)
    with the PO loaded again after the first was keyed (JD Edwards' open amount down by it) warned the next one over
    the line (PO_QTY_OVER "$599.00 billed ... more than the $239.60 ordered") and over the PO (PO_OVER_BILLED): the
    first invoice was counted again, though JD Edwards' open amount had counted it. Such a line is checked as its left
    to expense is (D-139): what is open less the invoices not exported yet and this one; the PO likewise."""
    from ap_coder.bench import jde_exports
    from ap_coder.erp import jde_keying
    from ap_coder.web.files import read_sheet
    from ap_coder.web.invoice_coding import po_section
    from tests.pdfs import one_row_po_lines

    store = Store(tmp_path / "ap.db")

    def load(*lines):
        sheet, _ = read_sheet("order_details.xlsx", jde_exports.order_details_xlsx(lines, short=True))
        store.import_purchase_orders(rows_from_records(sheet.to_dict("records"), map_columns(list(sheet.columns)))[0])

    def bags(quantity, number):
        coding = _freight_invoice(invoice_number=number)
        coding.line_items = coding.line_items[:1]
        coding.line_items[0].quantity, coding.line_items[0].amount = quantity, round(quantity * 5.99, 2)
        coding.subtotal = coding.line_items[0].amount
        return coding

    bags_line, setup, freight = one_row_po_lines()
    load(bags_line, setup, freight)
    first = store.add_invoice(tmp_path / "a.pdf", bags(60, "118204").model_dump(), {})
    store.approve_invoice(first, bags(60, "118204").model_dump(), "Pat Tester")
    before = match_invoice(bags(60, "118205"), store).findings  # (the first not exported yet: it counts)
    assert [f[1] for f in before] == ["PO_QTY_OVER", "PO_OVER_BILLED"]
    assert before[1][2] == ("invoices on PO 40917 add up to $718.80 ($359.40 on invoices not exported yet), more "
                            "than the $688.50 open on the PO")  # fmt: skip
    store.create_export_batch([first], jde_keying.FORMAT, actor="Pat Tester")  # keyed in JD Edwards
    load(replace(bags_line, vouchered=60), setup, freight)  # JD Edwards has 40 bags open: 239.60
    second = bags(40, "118205")
    match = match_invoice(second, store)
    assert [f[1] for f in match.findings] == ["PO_MATCHED"], match.findings
    assert match.left[12].left == 0.0
    assert po_section(store, second, 0, match)["rows"][0]["qty"] == "239.60 / 239.60"
    # The Purchase orders list and page say the same: not over-billed
    from ap_coder.web.pages.purchase_orders import po_detail, status_pill

    (listed,) = store.purchase_orders()
    assert (listed["by_open"], listed["total"], listed["billed"], status_pill(listed)[0]) == (True, 329.1, 0.0, "Open")
    assert po_detail(store, listed)["lines"][0]["flag"] is None
    # (a line billed by amount whose file gives its ordered amount too: the list totals what is open on it)
    store.import_purchase_orders([{"po_number": "88", "description": "SITE SERVICES", "quantity": 1.0,
                                   "unit_price": 1000.0, "amount": 1000.0, "amount_only": True, "open_amount": 400.0,
                                   "status": "open"}])  # fmt: skip
    assert next(p for p in store.purchase_orders() if p["po_number"] == "88")["total"] == 400.0
    # A third invoice in review beside it, before the second is exported: over what is open
    store.add_invoice(tmp_path / "b.pdf", second.model_dump(), {})
    over = match_invoice(bags(10, "118206"), store)
    assert over.findings == [("warning", "PO_QTY_OVER", "$299.50 billed on PO 40917 line 12, more than the $239.60 "
                              "open, $239.60 on invoices not exported yet", 1)]  # fmt: skip


def _subcontract_lines():
    """A made-up subcontract (OS) of two lump-sum lines holding back 10% of each billing, and a PO (OP) line, as the
    build sheet's report 6 gives them (D-273)."""
    import datetime as dt
    from decimal import Decimal

    from ap_coder.bench.jde_exports import OpenPoLine

    def line(order, n, words, amount, kind="OS", retainage="10", billed="0"):
        return OpenPoLine(order, Decimal(n), 541706, words, Decimal(0), Decimal(0), "", "0021061022.7330.3207",
                          "00210", vouchered=Decimal(billed), order_type=kind, supplier_name="WESTMEADOW",
                          order_date=dt.date(2026, 9, 1), lump_sum=Decimal(amount),
                          retainage=Decimal(retainage) if retainage else None)  # fmt: skip

    return [line(41201, 1, "SITE WORK", "100000"), line(41201, 2, "CONCRETE FOUNDATIONS", "150000", billed="60000"),
            line(41299, 1, "SNOW CLEARING SEASON", "8000", kind="OP", retainage="")]  # fmt: skip


def test_a_subcontracts_lines_and_their_retainage_percent_load_from_the_build_sheets_report():
    """D-273: report 6 of the build sheet (F4311 in ReportsNow) holds subcontracts (Or Ty OS) beside the purchase
    orders, each line's retainage percent in its "Retainage %" column (JD Edwards' PDPCRT): read by its own name, none
    picked by hand, kept with the line; a lump-sum line (no quantity, no unit cost) is matched by its amount, its open
    amount what JD Edwards has not vouchered of it."""
    from ap_coder.bench import jde_exports
    from ap_coder.erp.import_specs import PURCHASE_ORDERS, check
    from ap_coder.web.files import read_sheet

    sheet, _ = read_sheet("report6.xlsx", jde_exports.po_lines_report_xlsx(_subcontract_lines()))
    found = check(PURCHASE_ORDERS, list(sheet.columns))
    assert found.ok and not found.guessed and found.found["retainage"] == "Retainage %"
    rows, skipped = rows_from_records(sheet.to_dict("records"), found.found)
    assert skipped == 0
    assert [(r["order_type"], r["erp_line"], r["amount"], r["open_amount"], r["amount_only"], r["retainage"])
            for r in rows] == [("OS", "1.000", 100000.0, 100000.0, True, 10.0),
                               ("OS", "2.000", 150000.0, 90000.0, True, 10.0),
                               ("OP", "1.000", 8000.0, 8000.0, True, None)]  # fmt: skip


def test_a_retainage_percent_is_read_by_any_of_its_names_as_a_percent_and_never_from_a_rule_code(tmp_path):
    """D-273: "Retainage %", "Retention %", "Holdback %", "Retainage Percent", JD Edwards' PDPCRT (PCRT, F4311.PDPCRT,
    the header's PHPCRT) name it; 10, 10.000, "10%" and the fraction 0.1 are 10%; nothing, 0, a code (the Retainage
    Rule, PDRTNR, is no percent and no name of it) or over 100 is none. Kept with the line, it makes the PO a
    subcontract, as JD Edwards' order type OS does."""
    for name in ("Retainage %", "Retention %", "Holdback %", "Retainage Percent", "Percent - Retainage", "PDPCRT",
                 "PCRT", "F4311.PDPCRT", "PHPCRT"):  # fmt: skip
        assert map_columns(["Order Number", "Description", "Amount", name]).get("retainage") == name, name
    assert "retainage" not in map_columns(["Order Number", "Description", "Amount", "PDRTNR"])
    values = [10, "10.000", "10%", 0.1, "5", None, "", 0, "A", 150, -10]
    records = [{"po": "41", "desc": "Site work", "amount": 1000, "Retainage %": v} for v in values]
    rows, _ = rows_from_records(records, map_columns(["po", "desc", "amount", "Retainage %"]))
    assert [r["retainage"] for r in rows] == [10.0, 10.0, 10.0, 10.0, 5.0, None, None, None, None, None, None]
    store = Store(tmp_path / "ap.db")
    store.import_purchase_orders(rows[:1] + [{**rows[5], "po_number": "42"}])
    assert [li["retainage"] for li in store.purchase_order("41")["lines"]] == [10.0]
    assert po_mod.is_subcontract(store.purchase_order("41"))
    assert not po_mod.is_subcontract(store.purchase_order("42"))
    assert po_mod.is_subcontract({"order_type": "OS", "lines": []})


def test_the_retainage_flag_alone_makes_no_order_a_subcontract_but_still_holds_it_for_a_person():
    """D-345 had an order whose header's retainage flag (F4301 RETI) is Y matched as a subcontract (its lump sums by
    their amount alone), whatever its type; Oracle says the indicator is for display and does nothing by itself
    (J-49). The order's type (Settings' order types of subcontracts, D-358) and a retainage percent decide; a flagged
    order with no percent is still held for a person (PO_RETAINAGE_UNKNOWN, D-360)."""
    flagged = {"po_number": "41", "order_type": "OP", "retainage_flag": "Y", "lines": [{"retainage": None}]}
    assert not po_mod.is_subcontract(flagged)
    assert "retainage percent isn't loaded" in po_mod.retainage_unknown(flagged)
    assert po_mod.is_subcontract({**flagged, "lines": [{"retainage": 10.0}]})
    assert po_mod.is_subcontract({**flagged, "order_type": "OS"})


def test_an_order_of_a_type_typed_as_a_subcontracts_is_one_without_a_percent_or_flag(tmp_path):
    """An order is a subcontract by its order type when the type is one of Settings' order types of subcontracts:
    JD Edwards' OS by default, and a company's own typed beside it (made-up ZB). An order of a type not typed, with no
    retainage percent or flag, is none (D-358)."""
    from ap_coder.erp import jde_settings

    store = Store(tmp_path / "ap.db")
    order = {"order_type": "ZB", "lines": []}
    assert po_mod.is_subcontract({"order_type": "OS", "lines": []}, jde_settings.subcontract_types(store))
    assert not po_mod.is_subcontract(order, jde_settings.subcontract_types(store))
    settings = jde_settings.load(store)
    settings.po_subcontract_types = ["OS", "ZB"]
    jde_settings.save(store, settings)
    assert po_mod.is_subcontract(order, jde_settings.subcontract_types(store))
    assert not po_mod.is_subcontract({"order_type": "OP", "lines": []}, jde_settings.subcontract_types(store))


def _billing(po_number, *lines):
    """A progress billing on ``po_number``: each line (description, amount), GST on all."""
    items = [{"line_number": n, "description": words, "quantity": 1, "unit_price": amount, "amount": amount,
              "predicted_gl_code": "7330.3207", "predicted_cost_center": "0021061022", "taxes_applied": ["GST"]}
             for n, (words, amount) in enumerate(lines, 1)]  # fmt: skip
    subtotal = sum(amount for _, amount in lines)
    return InvoiceCoding.model_validate({
        "vendor_name": "Westmeadow Building Services Inc.", "invoice_number": "WBS-P-1", "invoice_date": "2026-10-31",
        "po_number": po_number, "currency": "CAD", "subtotal": subtotal, "tax_total": round(subtotal * 0.05, 2),
        "grand_total": round(subtotal * 1.05, 2), "confidence_score": 0.9, "line_items": items})  # fmt: skip


def test_a_progress_billing_bills_the_subcontract_line_it_can_be_by_its_amount_and_none_is_guessed(tmp_path):
    """D-273: a progress billing names the billing ("Progress billing #2"), not the subcontract's line ("SITE WORK"):
    it bills the subcontract's only line, else the only line open for its amount; a line of the work's words still
    pairs by them. Several lines open for it, or none: it matches none (held, never guessed). Each match row carries
    the line's retainage percent and the work billed on it before (JD Edwards' amount less its open amount)."""
    from ap_coder.bench import jde_exports
    from ap_coder.erp.import_specs import PURCHASE_ORDERS, check
    from ap_coder.web.files import read_sheet

    store = Store(tmp_path / "ap.db")
    sheet, _ = read_sheet("report6.xlsx", jde_exports.po_lines_report_xlsx(_subcontract_lines()))
    store.import_purchase_orders(
        rows_from_records(sheet.to_dict("records"), check(PURCHASE_ORDERS, list(sheet.columns)).found)[0]
    )
    # (41201: SITE WORK 100,000 open; CONCRETE FOUNDATIONS 150,000, 60,000 vouchered: 90,000 open)
    by_words = match_invoice(_billing("41201", ("Concrete foundations - this period", 30000.0)), store)
    assert [m.po_line for m in by_words.lines] == [2]
    over_concrete = match_invoice(_billing("41201", ("Progress billing #4", 95000.0)), store)
    assert [m.po_line for m in over_concrete.lines] == [1]  # (only the site work has 95,000 open)
    either = match_invoice(_billing("41201", ("Progress billing #4", 40000.0)), store)
    assert [m.po_line for m in either.lines] == [None]
    assert [m.po_line for m in match_invoice(_billing("41201", ("Progress billing #4", 120000.0)), store).lines] == [
        None]  # fmt: skip
    rows = po_mod.voucher_match(by_words, "41201").rows
    assert [(r.order_type, r.line, r.amount, r.retainage, r.billed_before, r.quantity) for r in rows] == [
        ("OS", "2.000", 30000.0, 10.0, 60000.0, None)
    ]  # fmt: skip (a lump sum's: matched by its amount alone)
    # A one-line subcontract: its line, whatever the billing's words; a PO's (no retainage) never by its amount
    store.import_purchase_orders([{"po_number": "41202", "description": "ELECTRICAL", "line_number": 1,
                                   "quantity": 1.0, "unit_price": 50000.0, "amount": 50000.0, "amount_only": True,
                                   "open_amount": 50000.0, "erp_line": "1.000", "order_type": "OS",
                                   "order_company": "00210", "retainage": 10.0}])  # fmt: skip
    assert [m.po_line for m in match_invoice(_billing("41202", ("Progress billing #1", 12000.0)), store).lines] == [1]
    assert [m.po_line for m in match_invoice(_billing("41299", ("Progress billing #1", 2000.0)), store).lines] == [
        None]  # fmt: skip


def test_a_two_way_match_never_says_a_po_line_was_not_received(tmp_path):
    """B-2668: JD Edwards' exports give Quantity Received 0 on every line nothing was received on through it, and the
    pilot tester matches straight to the PO lines (2-way: Receipt Line blank on their voucher match), so every line of
    every PO-matched invoice was PO_NOT_RECEIVED. Settings → JD Edwards E1 says what an invoice is matched to: PO lines
    (2-way, the default), its quantity received not checked; or receipts (3-way), checked as before."""
    from ap_coder.erp import jde_settings
    from ap_coder.web.invoice_coding import po_section

    store = Store(tmp_path / "ap.db")
    _jde_pos(store)  # (nothing received: 0 on every line)
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, jde_settings.JdeSettings(po_matched=True))
    match = match_invoice(_freight_invoice(), store)
    assert [f[1:3] for f in match.findings] == [("PO_MATCHED", "matches PO 40917: 3 line(s) within price and quantity "
                                                 "ordered")]  # fmt: skip
    assert not po_section(store, _freight_invoice(), 0, match)["received"]
    billing = store.add_invoice(tmp_path / "a.pdf", _freight_invoice().model_dump(), {})
    (listed,) = store.purchase_orders()  # (the Purchase orders page: no line "Not received")
    assert [line["flag"] for line in po_detail(store, listed)["lines"]] == [("Billed", "ok", "check")] * 2 + [None]
    jde_settings.save(store, jde_settings.JdeSettings(po_matched=True, po_match_to=jde_settings.MATCH_RECEIPTS))
    assert [(f[1], f[3]) for f in match_invoice(_freight_invoice(), store, billing).findings] == [
        ("PO_NOT_RECEIVED", 1), ("PO_NOT_RECEIVED", 2)]  # fmt: skip
    assert [line["flag"][0] for line in po_detail(store, listed)["lines"][:2]] == ["Not received"] * 2
    store.set_setting(jde_settings.SHOW_SETTING, "0")  # no JD Edwards: the quantity received checked, as before
    assert {f[1] for f in match_invoice(_freight_invoice(), store, billing).findings} == {"PO_NOT_RECEIVED"}


STEEL = "Northern Rebar Supply Ltd."


def _rebar_po(store, open_first=100.0, line_one="1100", second=100.0):
    """PO 4512 of the made-up JD Edwards company: REBAR 15M twice, the same price, for two jobs (business units 1100
    and 1200, ``line_one`` the first's), ``open_first`` of the first line's 100 open, the second's ``second`` ordered
    and open."""
    store.import_purchase_orders([
        {"po_number": "4512", "vendor_name": STEEL, "supplier_number": "71120", "order_type": "OP",
         "order_company": "00210", "line_number": n, "erp_line": f"{n}.000", "description": "REBAR 15M",
         "quantity": ordered, "unit_price": 12.5, "amount": ordered * 12.5, "open_quantity": opened, "uom": "EA",
         "gl_code": "5010", "cost_center": bu, "status": "open", "currency": "CAD"}
        for n, bu, ordered, opened in ((1, line_one, 100.0, open_first), (2, "1200", second, second))])  # fmt: skip


def _rebar(quantity=100, cost_center="", description="REBAR 15M", number="NR-1"):
    amount = round(quantity * 12.5, 2)
    return InvoiceCoding.model_validate({
        "vendor_name": STEEL, "invoice_number": number, "invoice_date": "2026-10-02", "po_number": "4512",
        "currency": "CAD", "subtotal": amount, "tax_total": 0.0, "grand_total": amount, "confidence_score": 0.9,
        "line_items": [{"line_number": 1, "description": description, "quantity": quantity, "unit_price": 12.5,
                        "amount": amount, "predicted_gl_code": "5010",
                        "predicted_cost_center": cost_center}]})  # fmt: skip


def test_two_po_lines_alike_are_shared_out_by_what_tells_them_apart_and_never_guessed(tmp_path):
    """B-2670 (D-282): two lines of a PO with the same description and price (REBAR 15M for two jobs, each on its
    own account) were matched by the first always: an invoice billing the second job's 100 was over the first line
    (PO_QTY_OVER), keyed on the first job's account, while the second line stayed open. An invoice line now takes
    the line its own coding or words point to (the job's business unit), else the one with room left for it after
    the invoices before it not exported yet and its own lines before it; between lines that could each take it, none
    is guessed: PO_LINE_AMBIGUOUS names them, and its voucher match is held."""
    store = Store(tmp_path / "ap.db")
    _rebar_po(store)
    alone = match_invoice(_rebar(), store)  # nothing tells the two lines apart, both open: not guessed
    assert alone.lines[0].po_line is None and [f[1:] for f in alone.findings] == [(
        "PO_LINE_AMBIGUOUS", "line 1 “REBAR 15M” could bill PO 4512 line 1.000 (1100.5010) or line 2.000 "
        "(1200.5010): they have the same description and price, and each has room for it, so none is guessed. Code "
        "the line to the business unit or account of the one it bills, or match it in JD Edwards by hand",
        1)]  # fmt: skip
    shown = po_section(store, _rebar(), 0, alone)["rows"][0]  # (the review screen's PO match)
    assert (shown["po_line"], shown["pills"]) == ("1.000 or 2.000", [("Which PO line?", "warn")])
    held = po_mod.voucher_match(alone, "4512")
    assert held.rows == [] and held.held == held.said == [
        "line 1 “REBAR 15M” could bill PO 4512 line 1.000 or line 2.000 (none is guessed): code the line to the "
        "business unit or account of the one it bills, or match it in JD Edwards by hand"]  # fmt: skip
    # Told apart by the line's business unit, or a job's number in its words
    for told in (_rebar(cost_center="1200"), _rebar(description="REBAR 15M - job 1200")):
        match = match_invoice(told, store)
        assert match.lines[0].po_line == 2 and [f[1] for f in match.findings] == ["PO_MATCHED"], match.findings
        assert [(r.line, r.account) for r in po_mod.voucher_match(match, "4512").rows] == [("2.000", "1200.5010")]
    # The first job's 100 on an invoice before it: the next 100 go on the line with room left, and an invoice's own
    # lines before take room too
    first = store.add_invoice(tmp_path / "a.pdf", _rebar(cost_center="1100").model_dump(), {})
    match = match_invoice(_rebar(number="NR-2"), store)
    assert match.lines[0].po_line == 2 and [f[1] for f in match.findings] == ["PO_MATCHED"], match.findings
    assert match_invoice(_rebar(cost_center="1100"), store, first).lines[0].po_line == 1  # (itself: not before it)
    two = _rebar(number="NR-3")
    two.line_items.append(two.line_items[0].model_copy(update={"line_number": 2}))
    match = match_invoice(two, store)
    assert [m.po_line for m in match.lines] == [2, None]
    assert match.findings[0][1:3] == ("PO_LINE_AMBIGUOUS", (
        "line 2 “REBAR 15M” could bill PO 4512 line 1.000 (1100.5010) or line 2.000 (1200.5010): they have the same "
        "description and price, and none has room left for it, so none is guessed. Code the line to the business "
        "unit or account of the one it bills, or match it in JD Edwards by hand"))  # fmt: skip
    # Keyed in JD Edwards (60 of the first job's), the PO loaded again: what JD Edwards has open counts it
    store.approve_invoice(first, _rebar(60, cost_center="1100").model_dump(), "Pat Tester")
    store.create_export_batch([first], "jde_keying", actor="Pat Tester")
    _rebar_po(store, open_first=40.0)
    assert match_invoice(_rebar(60, number="NR-4"), store).lines[0].po_line == 2
    assert match_invoice(_rebar(40, number="NR-4"), store).lines[0].po_line is None  # (40 fits either)
    # The Purchase orders page counts each invoice where it bills
    store.add_invoice(tmp_path / "b.pdf", _rebar(60, number="NR-5").model_dump(), {})
    (listed,) = store.purchase_orders()
    assert [line["billed"] for line in po_detail(store, listed)["lines"]] == ["60", "60"]


def test_lines_alike_are_shared_out_alike_whether_a_pos_invoices_are_kept_or_read_afresh(workers, tmp_path):
    """D-282 with D-202: what each invoice on a PO with lines alike bills, shared out among them in order, is the same
    from the invoices kept in the process (a PO of PO_KEPT_FROM invoices or more) as from a fresh read: the match,
    its checks and the Purchase orders page."""
    first, _ = workers
    with first.running() as store:
        _rebar_po(store)
        for n, (quantity, cost_center) in enumerate(((60, "1100"), (60, ""), (30, ""), (50, "1200"), (40, "")), 1):
            store.add_invoice(tmp_path / f"{n}.pdf", _rebar(quantity, cost_center, number=f"NR-{n}").model_dump(), {})
        (order,) = store.orders_numbered(po_key("4512"))
        listed = next(p for p in store.purchase_orders() if p["po_number"] == "4512")
        for coding, exclude in ((_rebar(40, number="NR-9"), None), (_rebar(30, number="NR-3"), 3),
                                (_rebar(40, number="NR-5"), 5)):  # fmt: skip
            got = match_invoice(coding, store, exclude)
            assert repr(got) == repr(match_invoice(coding, _Afresh(store), exclude))
        assert (str(store.path), order["po_key"]) in first.kept
        assert [m.po_line for m in got.lines] == [1]  # (the last: 40 left on the first job's line alone)
        assert match_invoice(_rebar(30, number="NR-3"), store, 3).findings[0][1] == "PO_LINE_AMBIGUOUS"  # (30: both)
        assert po_detail(store, listed) == po_detail(_Afresh(store), listed)
        assert [line["billed"] for line in po_detail(store, listed)["lines"]] == ["100", "110"]


def _jde_rebar(store):
    """JD Edwards in use with PO-matched vouchers (D-264), the rebar supplier's number 71120."""
    from ap_coder.core.memory import vendor_key
    from ap_coder.erp import jde_settings

    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, jde_settings.JdeSettings(po_matched=True, an8_overrides={vendor_key(STEEL): "71120"}))
    store.import_accounts("gl_accounts", [{"code": "5010"}], "code", None)


def _approve(store, invoice_id, coding):
    """``coding`` approved as the review screen approves it (its output from ``finalise_coding``): the (PO line,
    quantity) of each row of the voucher match kept with it (D-284)."""
    from ap_coder.core.schema import VOUCHER_MATCH

    output, _ = finalise_coding(coding, store.reference_data(), Settings(), store=store, exclude_invoice_id=invoice_id)
    store.approve_invoice(invoice_id, output, "Pat Tester")
    return [(row["line"], row["quantity"]) for row in output[VOUCHER_MATCH]["rows"]]


def _billed(store):
    (listed,) = store.purchase_orders()
    return [line["billed"] for line in po_detail(store, listed)["lines"]]


def test_an_approved_invoice_on_po_lines_alike_keeps_billing_the_line_its_kept_voucher_match_keys(tmp_path):
    """B-2912 (D-320): of two PO lines alike (job 1100's 100, job 1200's 50), an invoice of 50 with no job took the
    second as the first had no room left after an invoice of 80 before it, and was approved with its Voucher Match
    rows kept on 2.000. The 80 rejected, the lines were shared out again in invoice order: the approved 50 billed
    neither (ambiguous), the PO page showed 0 on both lines, and job 1200's next 50 passed with PO_MATCHED, keyed on
    the same line of 50. Likewise a rejected invoice of 60 reopened after an 80 was approved on the first line took
    the first line again, nothing said: 140 keyed on a line of 100. An approved invoice's lines are the ones its kept
    rows key: counted first, never shared out again; the invoices in review are shared out over the room left."""
    store = Store(tmp_path / "ap.db")
    _rebar_po(store, second=50.0)
    _jde_rebar(store)
    a = store.add_invoice(tmp_path / "a.pdf", _rebar(80, number="NR-A").model_dump(), {})
    b = store.add_invoice(tmp_path / "b.pdf", _rebar(50, number="NR-B").model_dump(), {})
    assert _approve(store, b, _rebar(50, number="NR-B")) == [("2.000", 50.0)]
    store.reject_invoice(a, "Pat Tester", "a duplicate")
    match = match_invoice(_rebar(50, number="NR-B"), store, b)
    assert [m.po_line for m in match.lines] == [2] and [f[1] for f in match.findings] == ["PO_MATCHED"]
    assert _billed(store) == ["0", "50"]
    assert [f[1:3] for f in match_invoice(_rebar(50, "1200", number="NR-C"), store).findings] == [
        ("PO_QTY_OVER", "100 billed on PO 4512 line 2 but 50 ordered, 50 on earlier invoices")]  # fmt: skip

    store = Store(tmp_path / "again.db")
    _rebar_po(store, second=50.0)
    _jde_rebar(store)
    a = store.add_invoice(tmp_path / "a.pdf", _rebar(60, number="NR-A").model_dump(), {})
    b = store.add_invoice(tmp_path / "b.pdf", _rebar(80, number="NR-B").model_dump(), {})
    store.reject_invoice(a, "Pat Tester", "not ours")
    assert _approve(store, b, _rebar(80, number="NR-B")) == [("1.000", 80.0)]
    store.reopen(a, "Pat Tester", "ours after all", only_rejected=True)
    match = match_invoice(_rebar(60, number="NR-A"), store, a)  # (20 left on the first line, 50 on the second)
    assert match.lines[0].po_line is None and [f[1] for f in match.findings] == ["PO_LINE_AMBIGUOUS"]
    assert "and none has room left for it, so none is guessed" in match.findings[0][2]
    assert _billed(store) == ["80", "0"]


def test_an_invoice_on_po_lines_alike_counts_what_an_approved_invoices_kept_match_keys_on_them(tmp_path):
    """B-2913 (D-320): of two PO lines alike of 100 each, an invoice of 100 with no job was approved with its Voucher
    Match rows kept on the second line (job 1100's 100 in review before it took the first). That one rejected, the
    approved invoice counted on no line: job 1200's 100 was approved with PO_MATCHED alone and keyed on the same
    line, 200 on a line of 100, the first line never billed. The kept rows are counted on the line they key: the next
    invoice on it is over (PO_QTY_OVER), and a keying sheet's match made afresh (an invoice approved before matches
    were kept) is told by the room the kept rows leave."""
    from ap_coder.erp import jde_keying

    store = Store(tmp_path / "ap.db")
    _rebar_po(store)
    _jde_rebar(store)
    a = store.add_invoice(tmp_path / "a.pdf", _rebar(100, "1100", number="NR-A").model_dump(), {})
    b = store.add_invoice(tmp_path / "b.pdf", _rebar(100, number="NR-B").model_dump(), {})
    assert _approve(store, b, _rebar(100, number="NR-B")) == [("2.000", 100.0)]
    store.reject_invoice(a, "Pat Tester", "a duplicate")
    assert _billed(store) == ["0", "100"]
    assert [f[1:3] for f in match_invoice(_rebar(100, "1200", number="NR-D"), store).findings] == [
        ("PO_QTY_OVER", "200 billed on PO 4512 line 2 but 100 ordered, 100 on earlier invoices")]  # fmt: skip
    e = store.add_invoice(tmp_path / "e.pdf", _rebar(100, number="NR-E").model_dump(), {})
    store.approve_invoice(e, _rebar(100, number="NR-E").model_dump(), "Pat Tester")  # (no match kept with it)
    store.create_export_batch([e], jde_keying.FORMAT, actor="Pat Tester")
    (matched,) = jde_keying.po_matches(store, store.get_invoices([e])).values()
    assert matched.held == [] and [(row.line, row.quantity) for row in matched.rows] == [("1.000", 100.0)]


def test_an_exported_invoice_on_po_lines_alike_stays_on_its_line_once_the_pos_are_loaded_again(tmp_path):
    """B-2914 (D-320): an exported invoice of 80 with no job, on the first of two PO lines alike (job 1100's 100, job
    1200's 50) by room, was checked for room against what JD Edwards had open once the POs were loaded again (20 on
    the first line): an open quantity that has the invoice off it already. It became PO_LINE_AMBIGUOUS, the PO page
    counted it on no line, and an invoice approved before the matches were kept had its keying sheet made again Not
    ready; with the second line raised to 100 it moved there, keyed on job 1200's account. An exported invoice with
    its match kept stays on the line it keys; one without is checked against what was ordered, less every invoice
    before it."""
    from ap_coder.erp import jde_keying

    for kept in (True, False):
        store = Store(tmp_path / f"{kept}.db")
        _rebar_po(store, second=50.0)
        _jde_rebar(store)
        a = store.add_invoice(tmp_path / "a.pdf", _rebar(80, number="NR-A").model_dump(), {})
        if kept:
            assert _approve(store, a, _rebar(80, number="NR-A")) == [("1.000", 80.0)]
        else:  # (approved before the matches were kept)
            store.approve_invoice(a, _rebar(80, number="NR-A").model_dump(), "Pat Tester")
        store.create_export_batch([a], jde_keying.FORMAT, actor="Pat Tester")
        _rebar_po(store, open_first=20.0, second=50.0)  # (keyed in JD Edwards: 80 off the first line's open)
        match = match_invoice(_rebar(80, number="NR-A"), store, a)
        assert [m.po_line for m in match.lines] == [1] and [f[1] for f in match.findings] == ["PO_MATCHED"], kept
        assert _billed(store) == ["80", "0"]
        (matched,) = jde_keying.po_matches(store, store.get_invoices([a])).values()
        assert matched.held == [] and [(row.line, row.quantity) for row in matched.rows] == [("1.000", 80.0)]
        _rebar_po(store, open_first=20.0, second=100.0)  # (the second line raised to 100 in JD Edwards)
        (matched,) = jde_keying.po_matches(store, store.get_invoices([a])).values()
        assert [row.line for row in matched.rows] == (["1.000"] if kept else []), kept  # (never moved to 2.000)


def test_a_later_kept_match_never_takes_the_line_of_an_invoice_approved_before_it_with_none_kept(tmp_path):
    """B-2915 (D-320): of two PO lines alike (job 1100's 100, job 1200's 50), an invoice of 80 with no job was
    approved on the first line with no voucher match kept (held by a line on no PO line, or approved before matches
    were kept). Job 1100's 30 after it was PO_QTY_OVER and approved over it, its match kept on the first line: counted
    before every other invoice, it left the 80 no room, which then billed neither line (the PO page 30 on the first),
    the next 20 of job 1100 passed with PO_MATCHED, and the 80's keying sheet made again was Not ready. An approved
    invoice is shared out after the invoices before it alone; only one in review comes after every kept match."""
    from ap_coder.erp import jde_keying

    for exported in (False, True):
        store = Store(tmp_path / f"{exported}.db")
        _rebar_po(store, second=50.0)
        _jde_rebar(store)
        x = store.add_invoice(tmp_path / "x.pdf", _rebar(80, number="NR-X").model_dump(), {})
        store.approve_invoice(x, _rebar(80, number="NR-X").model_dump(), "Pat Tester")  # (no match kept with it)
        if exported:
            store.create_export_batch([x], jde_keying.FORMAT, actor="Pat Tester")
        y = store.add_invoice(tmp_path / "y.pdf", _rebar(30, "1100", number="NR-Y").model_dump(), {})
        assert _approve(store, y, _rebar(30, "1100", number="NR-Y")) == [("1.000", 30.0)]  # (over PO_QTY_OVER)
        match = match_invoice(_rebar(80, number="NR-X"), store, x)
        assert [m.po_line for m in match.lines] == [1] and _billed(store) == ["110", "0"], exported
        assert [f[1:3] for f in match_invoice(_rebar(20, "1100", number="NR-Z"), store).findings] == [
            ("PO_QTY_OVER", "130 billed on PO 4512 line 1 but 100 ordered, 110 on earlier invoices")]  # fmt: skip
        (matched,) = jde_keying.po_matches(store, store.get_invoices([x])).values()
        assert matched.held == [] and [(row.line, row.quantity) for row in matched.rows] == [("1.000", 80.0)]
    # An invoice before it, approved after the kept match (reopened, approved over PO_LINE_AMBIGUOUS): still after it
    store = Store(tmp_path / "later.db")
    _rebar_po(store, second=50.0)
    _jde_rebar(store)
    a = store.add_invoice(tmp_path / "a.pdf", _rebar(60, number="NR-A").model_dump(), {})
    b = store.add_invoice(tmp_path / "b.pdf", _rebar(80, number="NR-B").model_dump(), {})
    store.reject_invoice(a, "Pat Tester", "not ours")
    assert _approve(store, b, _rebar(80, number="NR-B")) == [("1.000", 80.0)]
    store.reopen(a, "Pat Tester", "ours after all", only_rejected=True)
    store.approve_invoice(a, _rebar(60, number="NR-A").model_dump(), "Pat Tester")  # (its match held: none kept)
    assert match_invoice(_rebar(60, number="NR-A"), store, a).lines[0].po_line is None and _billed(store) == ["80", "0"]


# --- B-3043: a line coded to another job than its PO line's ---------------------------------------------------------

FUEL = (("REGULAR UNLEADED", 310.0), ("DIESEL", 480.0), ("PROPANE", 95.0), ("MOTOR OIL", 42.0))


def _two_jobs(chart_company):
    """The made-up company's fuel supplier, which AP coded to one account on two jobs (business units) last year (the
    invoice "split_line" splits a line across them): (the supplier, the first job's account, the other job's)."""
    invoice, _ = chart_company.invoices["split_line"]
    first, other = (part.account for part in invoice.lines[1].parts)
    return invoice.supplier, first, other


def _fuel_po(store, supplier, account, number="45120"):
    """PO ``number`` of ``supplier`` for one job: a line of each of ``FUEL``, all on ``account``."""
    job, code = split_account(account)
    store.import_purchase_orders([
        {"po_number": number, "vendor_name": "", "supplier_number": str(supplier.number), "order_type": "OP",
         "order_company": "00210", "line_number": n, "erp_line": f"{n}.000", "description": words, "quantity": 1.0,
         "unit_price": price, "amount": price, "open_quantity": 1.0, "uom": "EA", "gl_code": code, "cost_center": job,
         "status": "open", "currency": "CAD"}
        for n, (words, price) in enumerate(FUEL, start=1)])  # fmt: skip


def _fuel(supplier, coded, number="45120"):
    """An invoice of ``FUEL`` on PO ``number``, each line coded to its (business unit, GL code) of ``coded``."""
    total = sum(price for _, price in FUEL)
    lines = [{"line_number": n, "description": words, "quantity": 1.0, "unit_price": price, "amount": price,
              "predicted_gl_code": code, "predicted_cost_center": unit}
             for n, ((words, price), (unit, code)) in enumerate(zip(FUEL, coded, strict=True), start=1)]  # fmt: skip
    return InvoiceCoding.model_validate({
        "vendor_name": supplier.name, "invoice_number": "UF-1", "invoice_date": "2026-10-02", "po_number": number,
        "currency": "CAD", "subtotal": total, "tax_total": 0.0, "grand_total": total, "confidence_score": 0.9,
        "line_items": lines})  # fmt: skip


def test_a_line_coded_to_another_job_than_its_po_lines_is_a_warning_naming_both(chart_company):
    """B-3043: an invoice on a PO for one job, its line coded to the same account on another job (the first account
    offered under it: the supplier's past invoices, every job), was only "Good to know" (PO_CODING_DIFFERS, info),
    and approved so the other job went to JD Edwards and was learned. A line coded to another business unit than its
    PO line's is now a warning naming both; a line with no account yet, or on the PO's job with another object, is
    said as before; the same account written otherwise (JD Edwards' padding) is no difference."""
    from ap_coder.coding.bulk import needs_a_person
    from ap_coder.web.invoice_findings import HARD_CODES

    store = chart_company.store
    supplier, account, other = _two_jobs(chart_company)
    job, code = split_account(account)
    _fuel_po(store, supplier, account)
    elsewhere = next(a for a in chart_company.truth.suggestable()
                     if a.business_unit == job and code_of(a.object, a.subsidiary) != code)  # fmt: skip
    coded = [split_account(other), ("", ""), (job, code_of(elsewhere.object, elsewhere.subsidiary)),
             (f"  {job}", f"{code} ")]  # fmt: skip
    match = match_invoice(_fuel(supplier, coded), store)
    assert [m.po_line for m in match.lines] == [1, 2, 3, 4]
    said = [(level, words, line) for level, finding, words, line in match.findings if finding == "PO_CODING_DIFFERS"]
    assert said == [
        ("warning", f"PO 45120 line 1 is for job {job}; this line is coded to {coded[0][0]}: use the PO's coding", 1),
        ("info", f"PO 45120 line 2 is coded to GL {code} · {job}", 2),
        ("info", f"PO 45120 line 3 is coded to GL {code} · {job}", 3),
    ]
    assert [m.invoice_line for m in match.coding_differs] == [1, 2, 3]
    # A warning keeps Approve open, but a person looks: never approved in bulk nor touchless.
    assert "PO_CODING_DIFFERS" not in HARD_CODES and needs_a_person("warning", "PO_CODING_DIFFERS")
    # The PO's coding used on the lines that differ: nothing left to say.
    used = [(job, code)] * len(FUEL)
    assert [f for f in match_invoice(_fuel(supplier, used), store).findings if f[1] == "PO_CODING_DIFFERS"] == []


def test_without_a_cost_center_list_a_line_on_another_business_unit_than_its_po_lines_is_a_warning(tmp_path):
    """B-3043: with no cost center list a PO line's cost center is never copied nor said (B-534), but a line that has
    a business unit other than the one in its PO line's account is still warned of; a line without one is not."""
    store = Store(tmp_path / "ap.db")
    supplier = SimpleNamespace(number=75835, name="UPLAND FUEL STOP")
    _fuel_po(store, supplier, "0021061014.7830.8307")
    coded = [("0021062110", "7830.8307"), ("", "7830.8307"), ("", "7830.8307"), ("", "7830.8307")]
    match = match_invoice(_fuel(supplier, coded), store)
    said = [(level, words, line) for level, finding, words, line in match.findings if finding == "PO_CODING_DIFFERS"]
    assert said == [("warning", "PO 45120 line 1 is for job 0021061014; this line is coded to 0021062110: use the "
                     "PO's coding", 1)]  # fmt: skip
    assert all(not m.po_cc for m in match.lines)


def test_the_po_page_and_the_review_screen_say_what_the_receipts_received(tmp_path):
    """D-364: with JD Edwards' receipts (F43121) loaded, the Purchase orders page's line and the review screen's PO
    match say what the line's receipts received, less their reversals, not the order line's Quantity Received."""
    import pandas as pd

    from ap_coder.coding.receipts import load_receivers

    store = Store(tmp_path / "ap.db")
    titles = ["Order Number", "Or Ty", "Order Co", "Supplier Name", "Line Number", "Line Description",
              "Quantity Ordered", "Unit Cost", "Received Quantity"]  # fmt: skip
    read, _ = rows_from_records([dict(zip(titles, [4512, "OP", "00001", "MADE-UP FENCING LTD", 1, "CHAIN LINK", 10,
                                                   123.45, 10], strict=True))], map_columns(titles))  # fmt: skip
    store.import_purchase_orders(read)
    load_receivers(store, pd.DataFrame([["1", 4512, "OP", "00001", "000", 1, 1, "7001", 8],
                                        ["4", 4512, "OP", "00001", "000", 1, 1, "7001", -2]],
                                       columns=["PRMATC", "PRDOCO", "PRDCTO", "PRKCOO", "PRSFXO", "PRLNID", "PRNLIN",
                                                "PRDOC", "PRUREC"]),
                   "tester")  # fmt: skip
    billing = store.add_invoice(tmp_path / "a.pdf", _fencing_coding(4512, "CHAIN LINK").model_dump(), {})
    match = match_invoice(_fencing_coding(4512, "CHAIN LINK"), store, billing)
    assert [m.received for m in match.lines] == [6.0]
    assert [(f[1], f[2]) for f in match.findings] == [
        ("PO_NOT_RECEIVED", "10 billed but only 6 received on PO 4512 line 1")
    ]
    (listed,) = store.purchase_orders()
    assert [(line["received"], line["flag"]) for line in po_detail(store, listed)["lines"]] == [
        ("6", ("Not received", "warn", ""))
    ]


def test_line_numbers_without_their_decimal_point_are_read_as_jd_edwards_shows_them(tmp_path):
    """A pull straight from F4311 writes each line number as the table keeps it (1000 for line 1.000, J-69): the lines
    were kept as 1000.000 and 2000.000, the keying sheet told the person to key line 1000.000 in Voucher Match (its
    line is 1.000), and an order loaded formatted once and raw another time changed its lines' numbers. A file whose
    every line number is a whole thousand is read as JD Edwards shows them now, and said; one with a line 1000 beside
    a line 1 is read as written (B-3227)."""
    import pandas as pd

    from ap_coder.ops import jde_loads

    titles = ["Order Number", "Or Ty", "Order Co", "Line Number", "Line Description", "Quantity Ordered", "Unit Cost",
              "Original Ordered Amount", "Amount To Receive"]  # fmt: skip

    def sheet(*lines):
        return pd.DataFrame([[7342, "OP", "00001", n, words, qty, cost, round(qty * cost, 2), round(qty * cost, 2)]
                             for n, words, qty, cost in lines], columns=titles)  # fmt: skip

    raw = sheet((1000, "CULVERT PIPE 600MM", 4, 812.25), (2000, "GRANULAR A", 30, 41.10))
    formatted = sheet(("1.000", "CULVERT PIPE 600MM", 4, 812.25), ("2.000", "GRANULAR A", 30, 41.10))
    store = Store(tmp_path / "ap.db")
    said = jde_loads.load_orders(store, [formatted])
    assert po_mod.RAW_LINES not in said
    said = jde_loads.load_orders(store, [raw])
    assert said[-1] == po_mod.RAW_LINES, said
    lines = store.purchase_order("00001-OP-7342")["lines"]
    assert sorted((li["line_number"], li["erp_line"], li["amount"]) for li in lines) == [
        (1, "1.000", 3249.0), (2, "2.000", 1233.0)]  # fmt: skip
    # (the voucher match keys each PO line's own line number: ``MatchRow.line`` is the line's ``erp_line``)
    beside = sheet((1, "CULVERT PIPE 600MM", 4, 812.25), (1000, "GRANULAR A", 30, 41.10))
    read, _ = rows_from_records(beside.to_dict("records"), map_columns(titles), pull=True)
    assert [(r["line_number"], r["erp_line"]) for r in read] == [(1, "1.000"), (1000, "1000.000")]
    assert po_mod.lines_said(read) == []
    # another ERP's lines numbered in thousands are not JD Edwards' table: read as written
    read, _ = rows_from_records(raw.to_dict("records"), map_columns(titles))
    assert [r["erp_line"] for r in read] == ["1000.000", "2000.000"]


def test_a_retainage_percent_above_100_is_never_kept_and_is_said_with_its_order(tmp_path):
    """A retainage percent pulled straight from the table, without its decimal point (J-67), is above 100: it was left
    unread without a word, so an order flagged for retainage was held with nothing said of why. It is still not read,
    and the load names its order now; a percent as JD Edwards shows it says nothing (B-3235)."""
    import pandas as pd

    from ap_coder.ops import jde_loads

    titles = ["Order Number", "Or Ty", "Order Co", "Line Number", "Line Description", "Original Ordered Amount",
              "Amount To Receive", "Retainage %"]  # fmt: skip
    sheet = pd.DataFrame([[8817, "OS", "00001", 1, "EARTHWORKS", 48250.0, 48250.0, "1000"],
                          [8818, "OS", "00001", 1, "STORM SEWER", 21400.0, 21400.0, "10"]], columns=titles)  # fmt: skip
    store = Store(tmp_path / "ap.db")
    said = " ".join(jde_loads.load_orders(store, [sheet]))
    assert "1 line with a retainage percent above 100, which no percent is (order 8817): not read" in said, said
    lines = {o: store.purchase_order(f"00001-OS-{o}")["lines"][0]["retainage"] for o in (8817, 8818)}
    assert lines == {8817: None, 8818: 10.0}
    assert "retainage percent above 100" not in " ".join(jde_loads.load_orders(store, [sheet.iloc[1:]]))
