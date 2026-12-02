"""JD Edwards' receipts (the receivers, F43121) in the 3-way match (ap_coder/coding/receipts.py, D-364): what a PO
line received is its receipts' (match type 1), less their reversals (match type 4), when they are loaded; a line of a
change order (order suffix 001) is another line than the order's own line of its number (B-3072); a dollar line
compares amounts received; the amount tolerance is the Purchase orders page's. Made-up values only."""

from __future__ import annotations

import pandas as pd
import pytest

from ap_coder.coding import po as po_mod
from ap_coder.coding import receipts
from ap_coder.coding.po import map_columns, match_invoice, rows_from_records
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store
from ap_coder.erp import jde_settings

SUPPLIER = "MADE-UP SUPPLY LTD"
ORDER = "00001-OP-4512"
_LINES = ["Order Number", "Or Ty", "Order Co", "Order Suffix", "Supplier Name", "Line Number", "Line Description",
          "Quantity Ordered", "Unit Cost", "Original Ordered Amount", "Received Quantity"]  # fmt: skip
# F43121's fields as a query tool titles them, with the table's prefix (D-266)
_FIELDS = ["PRMATC", "PRDOCO", "PRDCTO", "PRKCOO", "PRSFXO", "PRLNID", "PRNLIN", "PRDOC", "PRDCT", "PRKCO", "PRUREC",
           "PRAREC"]  # fmt: skip


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ap.db")
    rows = [  # (suffix, line, description, quantity, unit cost, amount, received as F4311 says)
        ("000", 1, "REBAR 15M", 100, 10.0, 1000.0, 100),
        ("001", 1, "EXTRA GRAVEL", 50, 20.0, 1000.0, 50),
        ("000", 2, "SITE SUPERVISION", 0, 0, 5000.0, None),
    ]
    records = [dict(zip(_LINES, [4512, "OP", "00001", sfx, SUPPLIER, n, words, qty, cost, amount, got], strict=True))
               for sfx, n, words, qty, cost, amount, got in rows]  # fmt: skip
    read, _ = rows_from_records(records, map_columns(_LINES))
    s.import_purchase_orders(read)
    return s


def _receive(store, *rows, actor="tester"):
    """Load receipt rows (match type, suffix, line, receipt document, quantity, amount) of order 4512 OP 00001."""
    records = [dict(zip(_FIELDS, [matc, 4512, "OP", "00001", sfx, line, 1, doc, "OV", "00001", qty, amount],
                        strict=True)) for matc, sfx, line, doc, qty, amount in rows]  # fmt: skip
    return receipts.load_receivers(store, pd.DataFrame(records), actor)


def _bill(lines, number="4512"):
    """A made-up invoice quoting ``number``: each line (description, quantity, unit price, amount)."""
    subtotal = round(sum(a for *_, a in lines), 2)
    return InvoiceCoding.model_validate({
        "vendor_name": SUPPLIER, "invoice_number": "R-1", "invoice_date": "2026-11-02", "po_number": number,
        "currency": "CAD", "subtotal": subtotal, "tax_total": round(subtotal * 0.05, 2),
        "grand_total": round(subtotal * 1.05, 2), "confidence_score": 0.9,
        "line_items": [{"line_number": n, "description": words, "quantity": qty, "unit_price": price, "amount": amount,
                        "predicted_gl_code": "", "predicted_cost_center": ""}
                       for n, (words, qty, price, amount) in enumerate(lines, 1)]})  # fmt: skip


def _found(store, coding):
    return [(f[1], f[2]) for f in match_invoice(coding, store).findings if f[1] != "PO_MATCHED"]


def test_a_line_billed_beyond_its_receipts_is_not_received_with_what_they_add_up_to(store):
    """An invoice billing 100 on a line with receipts of 60 and 30: 90 received, whatever the PO file said (100)."""
    rebar = _bill([("REBAR 15M", 100, 10.0, 1000.0)])
    assert _found(store, rebar) == []  # (F4311's own 100 received)
    _receive(store, ("1", "000", "1.000", "7001", 60, 600.0), ("1", "000", "1.000", "7002", 30, 300.0))
    assert _found(store, rebar) == [("PO_NOT_RECEIVED", "100 billed but only 90 received on PO 4512 line 1")]


def test_a_reversed_receipt_is_taken_off_what_was_received(store):
    _receive(store, ("1", "000", "1.000", "7001", 60, 600.0), ("1", "000", "1.000", "7002", 30, 300.0),
             ("4", "000", "1.000", "7002", -30, -300.0))  # fmt: skip
    assert _found(store, _bill([("REBAR 15M", 100, 10.0, 1000.0)])) == [
        ("PO_NOT_RECEIVED", "100 billed but only 60 received on PO 4512 line 1")
    ]
    # (a reversal with its quantity unsigned is taken off the same; a voucher's match rows, type 2, are no receipts)
    _receive(store, ("4", "000", "1.000", "7002", 30, 300.0), ("2", "000", "1.000", "9001", 40, 400.0))
    assert _found(store, _bill([("REBAR 15M", 60, 10.0, 600.0)])) == []
    assert _found(store, _bill([("REBAR 15M", 61, 10.0, 610.0)])) == [
        ("PO_NOT_RECEIVED", "61 billed but only 60 received on PO 4512 line 1")
    ]


def test_the_amount_tolerance_is_a_setting_of_its_own(store):
    """A line's amount 40.00 above its quantity at the PO price: flagged with the default tolerance (1.00), not with
    50.00; on a dollar line received by amount, likewise what is billed above what was received."""
    over = _bill([("REBAR 15M", 10, 10.0, 140.0)])
    assert [code for code, _ in _found(store, over)] == ["PO_PRICE_OVER"]
    _receive(store, ("1", "000", "2.000", "7003", 0, 3000.0))
    supervision = _bill([("SITE SUPERVISION", 1, 3040.0, 3040.0)])
    assert _found(store, supervision) == [
        ("PO_NOT_RECEIVED", "$3,040.00 billed but only $3,000.00 received on PO 4512 line 3")
    ]
    store.set_setting(po_mod.TOLERANCE_SETTING, "50.00")
    assert _found(store, over) == [] and _found(store, supervision) == []
    assert po_mod.amount_tolerance(store) == 50.0
    for bad in ("", "abc", "-5", "nan"):  # (a value saved wrong, or none: the default)
        store.set_setting(po_mod.TOLERANCE_SETTING, bad)
        assert po_mod.amount_tolerance(store) == po_mod.AMOUNT_TOLERANCE_ABS == 1.00


def test_a_change_orders_receipts_never_count_for_the_orders_own_line_of_its_number(store):
    _receive(store, ("1", "001", "1.000", "7004", 40, 800.0), ("1", "000", "1.000", "7005", 10, 100.0))
    assert _found(store, _bill([("REBAR 15M", 20, 10.0, 200.0)])) == [
        ("PO_NOT_RECEIVED", "20 billed but only 10 received on PO 4512 line 1")
    ]
    assert _found(store, _bill([("EXTRA GRAVEL", 40, 20.0, 800.0)])) == []


def test_two_way_matching_is_unchanged_with_receipts_loaded(store):
    """D-281: with JD Edwards in use and matched to the PO lines, what was received is never checked."""
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, jde_settings.JdeSettings(po_matched=True))
    _receive(store, ("1", "000", "1.000", "7001", 5, 50.0))
    rebar = _bill([("REBAR 15M", 100, 10.0, 1000.0)])
    assert _found(store, rebar) == []
    jde_settings.save(store, jde_settings.JdeSettings(po_matched=True, po_match_to=jde_settings.MATCH_RECEIPTS))
    assert _found(store, rebar) == [("PO_NOT_RECEIVED", "100 billed but only 5 received on PO 4512 line 1")]


def test_receipts_are_kept_by_their_tables_key_and_loaded_again_once(store):
    """J-29: F43121's key is its match type, order (number, type, company, suffix, line), number of lines and receipt
    document: the same rows loaded again replace themselves; replacing clears what was loaded before."""
    said = _receive(store, ("1", "000", "1.000", "7001", 60, 600.0), ("1", "000", "1.000", "7002", 30, 300.0))
    assert said == ["Receipts: 2 added, 0 updated."]
    assert _receive(store, ("1", "000", "1.000", "7002", 30, 300.0)) == ["Receipts: 0 added, 1 updated."]
    order = store.purchase_order(ORDER)
    assert store.receipts_of(order) == {("", "1.000"): (90.0, 900.0)}
    records = [dict(zip(_FIELDS, ["1", 4512, "OP", "00001", "000", 1, 1, "7009", "OV", "00001", 5, 50.0],
                        strict=True))]  # fmt: skip
    assert receipts.load_receivers(store, pd.DataFrame(records), "tester", replace=True) == [
        "Receipts: 1 added, 0 updated."
    ]
    assert store.receipts_of(order) == {("", "1.000"): (5.0, 50.0)}
    assert [e["action"] for e in store.events()][:1] == ["receipts_imported"]


def test_the_receivers_are_read_by_their_data_dictionary_titles_and_a_file_without_a_receipt_is_refused(store):
    titles = ["Type - Match Record Type", "Document (Order No, Invoice, etc.)", "Order Type",
              "Order Company (Order Number)", "Order Suffix", "Line Number", "Number of Lines",
              "Document (Voucher, Invoice, etc.)", "Document Type", "Document Company", "Units - Quantity Received",
              "Amount - Received", "Units - Open Quantity", "Amount - Open", "Date - Received",
              "Supplier Invoice Number", "Purchasing Unit Price", "Currency Code - From", "Date - Updated"]  # fmt: skip
    assert set(receipts.map_columns(titles)) == set(receipts.COLUMN_ALIASES)
    row = ["1", "4512", "OP", "1", "000", "1.000", "1", "7001", "OV", "1", "90", "900", "90", "900", "2026-10-01",
           "", "10", "CAD", "2026-10-02"]  # fmt: skip
    assert receipts.load_receivers(store, pd.DataFrame([row], columns=titles), "tester") == [
        "Receipts: 1 added, 0 updated."
    ]
    assert store.receipts_of(store.purchase_order(ORDER)) == {("", "1.000"): (90.0, 900.0)}
    with pytest.raises(ValueError, match="No receipt"):
        receipts.load_receivers(store, pd.DataFrame([["2", "4512", "OP", "1", "", "1.000", "1", "9001", "5"]],
                                                    columns=[*_FIELDS[:8], "PRUREC"]), "t")  # fmt: skip
    with pytest.raises(ValueError, match="Match Type"):
        receipts.load_receivers(store, pd.DataFrame([["4512", "1.000", "5"]], columns=["PRDOCO", "PRLNID", "PRUREC"]),
                                "tester")  # fmt: skip


def _foreign_store(tmp_path):
    """Order 4512 OP 00001 in USD (the company's own currency CAD): a line of 1 at 5,000.00 not yet received as F4311
    says, and a line ordered by amount alone."""
    s = Store(tmp_path / "usd.db")
    titles = [*_LINES, "Currency Code"]
    rows = [(1, "SURVEY EQUIPMENT", 1, 5000.0, 5000.0, 0), (2, "SITE SUPERVISION", 0, 0, 5000.0, None)]
    records = [dict(zip(titles, [4512, "OP", "00001", "000", SUPPLIER, n, words, qty, cost, amount, got, "USD"],
                        strict=True)) for n, words, qty, cost, amount, got in rows]  # fmt: skip
    read, _ = rows_from_records(records, map_columns(titles), jde_settings.currencies_of(s))
    s.import_purchase_orders(read)
    return s


def test_a_foreign_orders_amounts_received_are_never_compared_with_its_invoice(tmp_path):
    """F43121's Amount - Received (AREC) is in the company's own currency; an order in another currency bills in its
    own: a line received by amount is then checked as before (F4311's quantity received), never against AREC
    (B-3125)."""
    store = _foreign_store(tmp_path)
    usd = _bill([("SURVEY EQUIPMENT", 1, 3900.0, 3900.0)]).model_copy(update={"currency": "USD"})
    before = _found(store, usd)
    assert before == [("PO_NOT_RECEIVED", "1 billed but only 0 received on PO 4512 line 1")]
    # 2,900.00 USD received, 4,002.00 in CAD: 3,900.00 USD billed is still not received
    _receive(store, ("1", "000", "1.000", "7001", 0, 4002.0), ("1", "000", "2.000", "7002", 0, 4002.0))
    assert _found(store, usd) == before
    supervision = _bill([("SITE SUPERVISION", 1, 3900.0, 3900.0)]).model_copy(update={"currency": "USD"})
    assert [m.received_amount for m in match_invoice(supervision, store).lines] == [None]


def test_a_receivers_file_without_the_tables_whole_key_is_refused(store):
    """J-29: a row is kept by F43121's key. Without the order suffix a change order's receipts would count for the
    order's own line (B-3072), and without the receipt document two receipts of a line would be one."""
    whole = ["PRMATC", "PRDOCO", "PRDCTO", "PRKCOO", "PRSFXO", "PRLNID", "PRNLIN", "PRDOC", "PRUREC"]
    row = ["1", 4512, "OP", "00001", "001", 1, 1, "7001", 40]
    for gone, named in (("PRSFXO", "Order Suffix (SFXO)"), ("PRDOC", "Receipt Document (DOC)"),
                        ("PRDCTO", "Order Type (DCTO)"), ("PRKCOO", "Order Company (KCOO)"),
                        ("PRNLIN", "Number of Lines (NLIN)")):  # fmt: skip
        kept = [i for i, c in enumerate(whole) if c != gone]
        sheet = pd.DataFrame([[row[i] for i in kept]], columns=[whole[i] for i in kept])
        with pytest.raises(ValueError, match=named.replace("(", r"\(").replace(")", r"\)")):
            receipts.load_receivers(store, sheet, "tester")
    assert store.receipts_of(store.purchase_order(ORDER)) == {}


def test_a_dollar_line_received_to_the_cent_is_not_flagged_with_no_tolerance(store):
    """A tolerance of 0: 0.10 and 0.20 billed against 0.30 received is all of it, not a cent over."""
    store.set_setting(po_mod.TOLERANCE_SETTING, "0")
    _receive(store, ("1", "000", "2.000", "7003", 0, 0.3))
    assert _found(store, _bill([("SITE SUPERVISION", 1, 0.1, 0.1), ("SITE SUPERVISION", 1, 0.2, 0.2)])) == []
    assert _found(store, _bill([("SITE SUPERVISION", 1, 0.31, 0.31)])) == [
        ("PO_NOT_RECEIVED", "$0.31 billed but only $0.30 received on PO 4512 line 3")
    ]


def test_a_receipts_dates_are_kept_as_dates_whichever_file_brings_them(store, tmp_path):
    """B-3152: a receipt's received and updated dates were kept as the file wrote them: '2026-09-08 00:00:00' from a
    .xlsx (pandas gives a date and time), '2026-09-08' from a CSV. Each is kept as YYYY-MM-DD, and rows kept before
    are put right when the data folder is opened; a value that is no date is kept as it is."""
    from ap_coder.core.store import Store

    titles = [*_FIELDS, "PRRCDJ", "PRUPMJ"]
    stamp = pd.Timestamp("2026-09-08 00:00:00")
    key = ["1", 4512, "OP", "00001", "000", 1, 1]
    rows = [[*key, "7101", "OV", "00001", 12, 120.0, stamp, "2026-09-09 00:00:00"],
            [*key, "7102", "OV", "00001", 3, 30.0, "2026-09-10", "126254"]]  # fmt: skip
    receipts.load_receivers(store, pd.DataFrame(rows, columns=titles), "tester")

    def kept(s):
        with s._conn() as conn:
            return [tuple(r) for r in conn.execute(
                "SELECT document, received_on, updated_on FROM po_receipts ORDER BY document").fetchall()]  # fmt: skip

    assert kept(store) == [("7101", "2026-09-08", "2026-09-09"), ("7102", "2026-09-10", "126254")]
    with store._conn() as conn:  # (as an earlier build kept them)
        conn.execute("UPDATE po_receipts SET received_on = '2026-09-08 00:00:00', updated_on = '2026-09-09T00:00:00' "
                     "WHERE document = '7101'")  # fmt: skip
    assert kept(Store(store.path)) == [("7101", "2026-09-08", "2026-09-09"), ("7102", "2026-09-10", "126254")]


def test_a_receipts_date_column_is_read_one_way_and_one_that_reads_two_ways_is_said(store):
    """Receipt dates written month/day/year: 09/03/2026 reads two ways alone, 09/21/2026 in the same column tells
    the order, so the column is read month first (the updated dates too, which tell nothing of their own: the file's
    order). A file whose every date reads two ways keeps them as written and the load says so, never a guess
    (B-3156)."""
    titles = [*_FIELDS, "PRRCDJ", "PRUPMJ"]
    key = ["1", 4512, "OP", "00001", "000", 1, 1]
    rows = [[*key, "7201", "OV", "00001", 5, 50.0, "09/03/2026", "10/02/2026"],
            [*key, "7202", "OV", "00001", 2, 20.0, "09/21/2026", "10/05/2026"]]  # fmt: skip
    said = receipts.load_receivers(store, pd.DataFrame(rows, columns=titles), "tester")
    assert not any("two ways" in s for s in said), said

    def kept():
        with store._conn() as conn:
            found = conn.execute("SELECT document, received_on, updated_on FROM po_receipts ORDER BY document")
            return [tuple(r) for r in found.fetchall()]

    assert kept() == [("7201", "2026-09-03", "2026-10-02"), ("7202", "2026-09-21", "2026-10-05")]
    rows[1][-2] = "09/11/2026"
    said = receipts.load_receivers(store, pd.DataFrame(rows, columns=titles), "tester")
    assert kept() == [("7201", "09/03/2026", "10/02/2026"), ("7202", "09/11/2026", "10/05/2026")]
    assert any("PRRCDJ (09/03/2026) read two ways" in s for s in said), said
