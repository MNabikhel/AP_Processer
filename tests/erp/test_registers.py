"""Duplicates against the ERP's invoice register."""

import datetime as dt

from ap_coder.ai.pipeline import finalise_coding
from ap_coder.core.config import Settings
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.erp import jde_sync, registers
from tests.jde_exports import LONG_NAME, VOUCHER_HEAD, pay_item, records, sample_pay_items, voucher_headers
from tests.webclient import gt as _gt


def _codes(store, doc):
    _, report = finalise_coding(InvoiceCoding.model_validate(doc), store.reference_data(), Settings(), store=store)
    return {i.code: i.severity for i in report.issues}


def test_register_columns_and_rows():
    records = [
        {"Supplier": "Northwind IT Solutions", "Vendor Invoice": "NW 2026 0912", "Posting Date": "2026-09-16",
         "Gross Amount": "18,017.85"},
        {"Supplier": "Northwind IT Solutions", "Vendor Invoice": "", "Posting Date": "", "Gross Amount": "1"},
    ]  # fmt: skip
    cols = registers.map_columns(list(records[0]))
    assert cols == {"vendor_name": "Supplier", "invoice_number": "Vendor Invoice", "invoice_date": "Posting Date",
                    "total": "Gross Amount"}  # fmt: skip
    rows, skipped = registers.rows_from_records(records, cols)
    assert skipped == 1 and rows[0]["total"] == 18017.85


def test_the_suppliers_invoice_number_is_chosen_over_the_erps_document_number():
    """An ERP register lists its own document number next to the supplier's invoice number: the duplicate check
    needs the supplier's."""
    for header in ("Supplier Invoice", "Vendor Invoice", "Supplier Invoice Number", "Vendor Invoice No"):
        for document in ("Document Number", "Doc No", "Document"):
            cols = registers.map_columns(["Supplier Name", document, header, "Date", "Amount"])
            assert cols["invoice_number"] == header, (document, header)
    assert registers.map_columns(["Vendor", "Document Number", "Amount"])["invoice_number"] == "Document Number"


def test_invoice_already_in_the_erp_is_an_error(tmp_path):
    store = Store(tmp_path / "a.db")
    load_sample_setup(store)
    assert "DUPLICATE_IN_ERP" not in _codes(store, _gt())
    rows = [{"vendor_name": "Northwind IT Solutions", "invoice_number": "NW 2026 0912", "invoice_date": "2026-09-16",
             "total": 18017.85}]  # fmt: skip
    assert store.import_erp_register(rows) == 1
    assert store.import_erp_register(rows) == 1  # importing again adds nothing
    assert _codes(store, _gt())["DUPLICATE_IN_ERP"] == "error"
    assert "DUPLICATE_IN_ERP" not in _codes(store, _gt(invoice_number="NW-2026-0999"))
    credit = _gt(grand_total=-18017.85, subtotal=-15945.0, tax_total=-2072.85)  # reverses it: not a duplicate
    credit["line_items"] = [{**li, "amount": -li["amount"], "quantity": -li["quantity"]} for li in credit["line_items"]]
    credit["tax_lines"] = [{**t, "taxable_amount": -t["taxable_amount"], "tax_amount": -t["tax_amount"]}
                           for t in credit["tax_lines"]]  # fmt: skip
    assert "DUPLICATE_IN_ERP" not in _codes(store, credit)
    store.clear_erp_register()
    assert store.erp_register_count() == 0


# --- JD Edwards' voucher list (Supplier Ledger Inquiry's grid): one row per pay item ---------------------------------

NAMES = {"410001": "MAPLE LEAF COFFEE SERVICES INC.", "410002": "QUICKSHIP COURIER CANADA LTD",
         "410005": "HARBOUR TELECOM"}  # fmt: skip


def _voucher_list(head=None):
    return records("vouchers.xlsx", voucher_headers(sample_pay_items(), head))


def test_jd_edwards_voucher_list_is_read_as_it_comes():
    """B-2084: the grid has no vendor name column the register's guess knows (a supplier number, and its name cut at
    30 characters): 0 rows were imported. Its vouchers are read by their own columns: the supplier by number, the pay
    items of one voucher added up, the totals row left out, a USD voucher by its foreign amount."""
    columns, listed = _voucher_list()
    assert "vendor_name" not in registers.map_columns(columns)  # what gave 0 rows
    chosen = registers.voucher_columns(columns)
    assert chosen == {"document": "Document Number", "doc_type": "Doc Type", "company": "Doc Co",
                      "pay_item": "Pay Item", "an8": "Supplier Number", "supplier_name": "Supplier Number Desc",
                      "invoice_number": "Invoice Number", "invoice_date": "Invoice Date", "gross": "Gross Amount",
                      "foreign": "Foreign Amount", "currency": "Curr Code", "batch": "Batch Number",
                      "gl_date": "G/L Date"}  # fmt: skip
    rows, read = registers.vouchers_from_pay_items(listed, chosen, NAMES)
    kept = ("key", "vendor_name", "an8", "invoice_number", "invoice_date", "total")
    assert [tuple(r[field] for field in kept) for r in rows] == [
        ("08801-PV-700101", "MAPLE LEAF COFFEE SERVICES INC.", "410001", "INV-0042", "2026-03-04", 214.20),
        ("08801-PV-700102", "QUICKSHIP COURIER CANADA LTD", "410002", "7-100-20001", "2026-03-04", 700.00),
        ("08801-PV-700103", "MAPLE LEAF COFFEE SERVICES INC.", "410001", "ML-3318", "2026-03-04", 642.90),
        ("08801-PV-700104", LONG_NAME[:30], "410009", "US-5001", "2026-03-04", 1100.00),  # not in the master
        ("08802-PV-700101", "QUICKSHIP COURIER CANADA LTD", "410002", "Q-9", "2026-03-04", 61.00),
    ]  # fmt: skip
    assert [(r["document"], r["batch"], r["currency"]) for r in rows] == [
        ("700101", "5550001", "CAD"), ("700102", "5550002", "CAD"), ("700103", "5550001", "CAD"),
        ("700104", "5550001", "USD"), ("700101", "5550001", "CAD"),
    ]  # fmt: skip
    day = ["2026-03-04", "2026-03-04"]
    assert read == {"pay_items": 11, "vouchers": 5, "added_up": 2, "totals_rows": 1, "named": 4, "foreign": {"USD": 1},
                    "skipped": {"with no invoice number": [1, 1], "adding up to 0.00": [1, 2]}, "by_supplier": False,
                    "domestic": {}, "complete": True, "covers": {"08801-PV-": day, "08802-PV-": day},
                    "voided": ["08801-PV-700106"]}  # fmt: skip
    assert registers.vouchers_said(read) == (
        "JD Edwards' voucher list: 5 vouchers read from 11 pay items (2 vouchers added up from more than one pay "
        "item). 4 named from the vendor master by their supplier number, 1 by the name on the list (cut at 30 "
        "characters). 1 voucher in USD, by its foreign amount. Left out: the totals row; 1 voucher with no invoice "
        "number (1 pay item); 1 voucher adding up to 0.00 (2 pay items). It covers company 08801 PV, G/L dates "
        "2026-03-04 to 2026-03-04; company 08802 PV, G/L dates 2026-03-04 to 2026-03-04 (its own rows' dates; its "
        "totals row adds up)."
    )
    # the grid's other caption for the pay item; a file without the foreign amount and the currency
    short = [h if h != "Pay Item" else "Pay Itm" for h in VOUCHER_HEAD if h not in ("Foreign Amount", "Curr Code")]
    columns, listed = _voucher_list(short)
    rows, read = registers.vouchers_from_pay_items(listed, registers.voucher_columns(columns), {})
    assert rows[3]["total"] == 1507.00 and rows[3]["currency"] == "" and read["foreign"] == {} and read["named"] == 0
    # any other list is not one: the columns are picked as before
    assert registers.voucher_columns(["Supplier", "Vendor Invoice", "Posting Date", "Gross Amount"]) == {}
    assert registers.voucher_columns(["Document Number", "Supplier Number", "Invoice Number", "Gross Amount"]) == {}


def test_jd_edwards_vouchers_are_duplicates_by_supplier_number_and_keep_their_document_and_batch(tmp_path):
    """B-2084: the vouchers read are the register's bills (the duplicate check finds one by its supplier's number
    whatever name the list cut), each with JD Edwards' document number and batch, looked up by the supplier, the
    invoice number and the gross."""
    store = Store(tmp_path / "a.db")
    load_sample_setup(store)
    store.import_vendor_master([{"vendor_name": LONG_NAME + " AND SUPPLY", "erp_id": "410009"},
                                {"vendor_name": "Quickship Courier Canada Ltd.", "erp_id": "410002"}])  # fmt: skip
    columns, listed = _voucher_list()
    names = {v["erp_id"]: v["display_name"] for v in store.master_vendors()}
    rows, read = registers.vouchers_from_pay_items(listed, registers.voucher_columns(columns), names)
    assert read["named"] == 3 and rows[3]["vendor_name"] == LONG_NAME + " AND SUPPLY"
    assert store.import_erp_vouchers(rows, actor="jane") == 5
    assert store.import_erp_vouchers(rows) == 5  # the same list again adds nothing
    assert {r["copies"] for r in store.erp_register()} == {1}
    quickship = _gt(vendor_name="Quickship Courier Canada Ltd.", invoice_number="7-100-20001", grand_total=700.00,
                    gst_hst_registration_number="")  # fmt: skip
    assert _codes(store, quickship)["DUPLICATE_IN_ERP"] == "error"
    assert "DUPLICATE_IN_ERP" not in _codes(store, {**quickship, "invoice_number": "7-100-20002"})
    # the supplier as the invoice prints it, not as the list names it: found by its number
    plains = {**quickship, "vendor_name": "Great Plains Industrial Equipment Rental and Supply",
              "invoice_number": "US-5001", "grand_total": 1100.00, "currency": "USD"}  # fmt: skip
    assert _codes(store, plains)["DUPLICATE_IN_ERP"] == "error"
    assert store.erp_vouchers_of("Quickship Courier Canada Ltd.", "7-100-20001", 700.00) == [
        {"erp_key": "08801-PV-700102", "document": "700102", "batch": "5550002", "currency": "CAD",
         "invoice_date": "2026-03-04", "total": 700.00}
    ]  # fmt: skip
    found = store.erp_vouchers_of("GREAT PLAINS INDUSTRIAL", "US 5001", 1100.0, an8="410009")  # by supplier number
    assert [(v["document"], v["batch"], v["currency"]) for v in found] == [("700104", "5550001", "USD")]
    assert store.erp_vouchers_of("Quickship Courier Canada Ltd.", "7-100-20001", 300.00) == []  # a pay item's gross
    assert store.erp_vouchers_of("Quickship Courier Canada Ltd.", "Q-9", 61.0)[0]["erp_key"] == "08802-PV-700101"
    assert "jane" in {e["actor"] for e in store.events(actions=["erp_register_imported"])}
    # Replace: the list as it now is, and nothing else
    assert store.import_erp_vouchers(rows[:1], replace_all=True) == 1 and store.erp_register_count() == 1
    assert store.erp_vouchers_of("Quickship Courier Canada Ltd.", "7-100-20001", 700.00) == []
    # the vouchers replaced are gone themselves, not only their bills: the same bill listed again by a plain
    # register (no document number) has no voucher of the old list under it
    store.import_erp_register([{"vendor_name": "Quickship Courier Canada Ltd.", "invoice_number": "7-100-20001",
                                "total": 700.00}])  # fmt: skip
    assert store.in_erp("Quickship Courier Canada Ltd.", "7-100-20001", 700.00)
    assert store.erp_vouchers_of("Quickship Courier Canada Ltd.", "7-100-20001", 700.00) == []


def test_a_supplier_number_written_with_leading_zeros_is_named_from_the_master():
    """The voucher list writes "0410002" where the master has 410002 (or the reverse): the same supplier."""
    items = [pay_item(700201, "001", 10.0, 410002, "QUICKSHIP COURIER CANADA LTD", "Z-1")]
    items[0]["Supplier Number"] = "0410002"
    columns, listed = records("vouchers.xlsx", voucher_headers(items))
    rows, read = registers.vouchers_from_pay_items(listed, registers.voucher_columns(columns), NAMES)
    assert (rows[0]["vendor_name"], read["named"]) == ("QUICKSHIP COURIER CANADA LTD", 1)
    rows, read = registers.vouchers_from_pay_items(listed, registers.voucher_columns(columns),
                                                   {"00410002": "Quickship Courier"})  # fmt: skip
    assert (rows[0]["vendor_name"], read["named"]) == ("Quickship Courier", 1)


# --- What the voucher list cannot tell, and the vouchers voided since (B-2164, B-2165) -----------------------------


def _read(items, head=None, names=None):
    columns, listed = records("vouchers.xlsx", voucher_headers(items, head))
    return registers.vouchers_from_pay_items(listed, registers.voucher_columns(columns), names or {})


def test_a_voucher_list_without_its_company_or_foreign_amount_says_what_was_assumed():
    """B-2165: with no "Doc Co" / "Doc Type" column, the pay items of two suppliers under one document number were
    added up as one voucher; a USD voucher with no foreign amount column was kept at its Canadian gross, labelled USD,
    without a word; and a USD pay item whose foreign amount was blank fell out of its voucher's sum."""
    courier, coffee = (410002, "QUICKSHIP COURIER CANADA LTD"), (410001, "MAPLE LEAF COFFEE SERVICES INC.")
    items = [pay_item(800401, "001", 10.00, *courier, "A-1"), pay_item(800401, "002", 20.00, *courier, "A-1"),
             pay_item(800401, "001", 5.00, *coffee, "C-9")]  # fmt: skip
    bare = [h for h in VOUCHER_HEAD if h not in ("Doc Co", "Doc Type")]
    rows, read = _read(items, bare)
    assert sorted((r["key"], r["an8"], r["invoice_number"], r["total"]) for r in rows) == [
        ("--800401-410001", "410001", "C-9", 5.00), ("--800401-410002", "410002", "A-1", 30.00)
    ]  # fmt: skip
    assert read["by_supplier"] and read["covers"] == {}  # (no company: no period it can be said to cover)
    assert ("The list has no document company or document type column: a voucher is told by its document number and "
            "its supplier.") in registers.vouchers_said(read)  # fmt: skip
    usd = [pay_item(800500, "001", 1370.00, *courier, "US-1", currency="USD"),
           pay_item(800501, "001", 1370.00, *courier, "US-2", foreign=1000.00, currency="USD"),
           pay_item(800501, "002", 137.00, *courier, "US-2", currency="USD")]  # fmt: skip
    rows, read = _read(usd)
    assert [(r["key"], r["total"], r["currency"]) for r in rows] == [("08801-PV-800500", 1370.00, "USD")]
    assert read["domestic"] == {"USD": 1} and read["skipped"] == {"with a pay item that has no foreign amount": [1, 2]}
    said = registers.vouchers_said(read)
    assert ("1 voucher in USD kept at its gross amount in Canadian dollars (the list gives no foreign amount): it will "
            "not match an invoice's USD total.") in said  # fmt: skip
    assert "1 voucher with a pay item that has no foreign amount (2 pay items)" in said


def test_a_voucher_voided_since_it_was_imported_leaves_the_register(tmp_path):
    """B-2164: a voucher voided in JD Edwards after its list was imported stayed in the register: re-keyed, the bill
    counted two copies, and an invoice whose only voucher was voided stayed DUPLICATE_IN_ERP. A later list that shows
    it at 0.00 takes it off; one that no longer shows it takes it off only when it is whole and said not filtered."""
    store = Store(tmp_path / "a.db")
    coffee = (410001, "MAPLE LEAF COFFEE SERVICES INC.")
    march = [pay_item(810001, "001", 214.20, *coffee, "INV-0042"), pay_item(810002, "001", 99.00, *coffee, "INV-0043"),
             pay_item(810003, "001", 12.00, *coffee, "INV-0044", date=dt.datetime(2026, 3, 20))]  # fmt: skip
    rows, read = _read(march)
    assert store.import_erp_vouchers(rows) == 3 and read["voided"] == [] and read["complete"]
    assert read["covers"] == {"08801-PV-": ["2026-03-04", "2026-03-20"]}
    # the next list: 810001 voided and keyed again as 810050; 810002 no longer shown (deleted); 810003 as it was
    april = [pay_item(810001, "001", 0.00, *coffee, "INV-0042"), pay_item(810050, "001", 214.20, *coffee, "INV-0042"),
             march[2]]  # fmt: skip
    rows, read = _read(april)
    assert read["voided"] == ["08801-PV-810001"] and store.import_erp_vouchers(rows) == 3
    assert store.erp_vouchers_left(read["voided"], {}, [r["key"] for r in rows]) == 1
    assert [v["document"] for v in store.erp_vouchers_of(coffee[1], "INV-0042", 214.20)] == ["810050"]
    assert store.erp_register_repeats() == 0 and store.in_erp(coffee[1], "INV-0043", 99.00)  # not shown: still there
    # said whole and not filtered: what it no longer shows for its period goes too; a second time nothing more does
    assert store.erp_vouchers_left(read["voided"], read["covers"], [r["key"] for r in rows]) == 1
    assert store.in_erp(coffee[1], "INV-0043", 99.00) == [] and store.erp_register_count() == 2
    assert store.erp_vouchers_left(read["voided"], read["covers"], [r["key"] for r in rows]) == 0
    # a voucher dated outside the list's own dates, or another company's, is not the list's to take off
    store.import_erp_vouchers(_read([pay_item(810099, "001", 7.00, *coffee, "LATE", date=dt.datetime(2026, 4, 2)),
                                     pay_item(810001, "001", 8.00, *coffee, "OTHER", company="08802")])[0])  # fmt: skip
    assert store.erp_vouchers_left([], read["covers"], [r["key"] for r in rows]) == 0
    # a file cut short (no totals row, or one that is not the sum of its rows) is not whole
    columns, listed = records("vouchers.xlsx", voucher_headers(april))
    cut = registers.vouchers_from_pay_items(listed[:-1], registers.voucher_columns(columns), {})[1]
    short = registers.vouchers_from_pay_items(listed[:1] + listed[2:], registers.voucher_columns(columns), {})[1]
    assert not cut["complete"] and not short["complete"]
    assert "may be cut short: a voucher it does not show is never taken off the list" in registers.vouchers_said(cut)
    # only the void in the list: the invoice is no duplicate any more
    store.import_erp_vouchers(_read([pay_item(810200, "001", 55.00, *coffee, "INV-0050")])[0])
    rows, read = _read([pay_item(810200, "001", 0.00, *coffee, "INV-0050")])
    assert rows == [] and store.erp_vouchers_left(read["voided"], {}, []) == 1
    assert store.in_erp(coffee[1], "INV-0050", 55.00) == []


def test_a_pay_item_listed_twice_counts_once_and_its_extension_tells_another():
    """D-266: two files of the supplier ledger (split by year or company) may overlap; a pay item is its document's
    company, type and number with its pay item and extension: the same one again counts once, another extension
    adds."""
    courier = (410002, "QUICKSHIP COURIER CANADA LTD")
    items = [pay_item(800401, "001", 10.00, *courier, "A-1"), pay_item(800401, "001", 10.00, *courier, "A-1"),
             {**pay_item(800401, "001", 4.00, *courier, "A-1"), "Pay Ext": "001"}]  # fmt: skip
    for item in items[:2]:
        item["Pay Ext"] = "000"
    columns, listed = records("v.xlsx", voucher_headers(items, [*VOUCHER_HEAD, "Pay Ext"]))
    rows, read = registers.vouchers_from_pay_items(listed, registers.voucher_columns(columns), {})
    assert [r["total"] for r in rows] == [14.00] and read["repeated"] == 1
    assert "1 pay item listed twice (counted once)" in registers.vouchers_said(read)


VOID_HEAD = [*VOUCHER_HEAD, "Pay Ext", "Adjust Doc Type", "Void Flag"]


def _row(document, item, gross, invoice, ext="000", adjusting="", void="", status="A"):
    courier = (410002, "QUICKSHIP COURIER CANADA LTD")
    return {**pay_item(document, item, gross, *courier, invoice), "Pay Ext": ext, "Adjust Doc Type": adjusting,
            "Void Flag": void, "Pay Stat": status}  # fmt: skip


def test_a_voucher_voided_after_it_was_posted_leaves_the_register_and_a_changed_gross_is_added(tmp_path):
    """D-347 (INV-CRD-05): a posted voucher voided in JD Edwards keeps its pay item at 0.00 (paid) and a row adjusting
    it (PE, the extension one up) of minus its gross: the list read it as a bill of -1234.56, a credit that does not
    exist, which took the voucher's place in the register. A void leaves the register; a gross changed by an
    adjustment of -100.00 is the voucher at 1134.56, as before; a pay item flagged void (V) leaves it too."""
    store = Store(tmp_path / "a.db")
    store.import_erp_vouchers(_read([_row(820001, "001", 1234.56, "XX-12345")], VOID_HEAD)[0])
    voided = [_row(820001, "001", 0.00, "XX-12345", status="P"),
              _row(820001, "001", -1234.56, "XX-12345", ext="001", adjusting="PE", status="P"),
              _row(820002, "001", 1234.56, "XX-12346"),
              _row(820002, "001", -100.00, "XX-12346", ext="001", adjusting="PE")]  # fmt: skip
    rows, read = _read(voided, VOID_HEAD)
    assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820002", 1134.56)]
    assert read["voided"] == ["08801-PV-820001"] and read["skipped"] == {"voided in JD Edwards": [1, 2]}
    assert "1 voucher voided in JD Edwards (2 pay items)" in registers.vouchers_said(read)
    store.import_erp_vouchers(rows)
    assert store.erp_vouchers_left(read["voided"], {}, [r["key"] for r in rows]) == 1
    courier = "QUICKSHIP COURIER CANADA LTD"
    assert store.in_erp(courier, "XX-12345", 1234.56) == [] and store.in_erp(courier, "XX-12346", 1134.56)
    # the adjustment told by its extension alone, when the list has no adjusting document type
    rows, read = _read(voided, [h for h in VOID_HEAD if h != "Adjust Doc Type"])
    assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820002", 1134.56)]
    assert read["voided"] == ["08801-PV-820001"]
    # a pay item flagged void: its voucher leaves, or keeps its other pay items, the voided one counted and said
    flagged = [_row(820003, "001", 500.00, "XX-12347", void="V"), _row(820004, "001", 300.00, "XX-12348"),
               _row(820004, "002", 45.00, "XX-12348", void="v")]  # fmt: skip
    rows, read = _read(flagged, VOID_HEAD)
    assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820004", 300.00)]
    assert read["voided"] == ["08801-PV-820003"] and read["voided_items"] == 1
    said = registers.vouchers_said(read)
    assert "1 voucher voided in JD Edwards (1 pay item)" in said
    assert "1 pay item voided in JD Edwards (its voucher kept without it)" in said
    # with neither column, as before: the pay item at 0.00 and the row beside it are one pay item listed twice
    rows, read = _read(voided[:2], VOUCHER_HEAD)
    assert rows == [] and read["voided"] == ["08801-PV-820001"] and read["repeated"] == 1


def test_an_adjustment_told_by_its_adjusting_document_type_alone_is_no_pay_item_listed_twice():
    """B-3097: a voucher list with the adjusting document type and no pay item extension column took the row adjusting
    a pay item (PE) for that pay item listed twice and kept whichever came first: a void listed adjustment first was
    a bill of minus its gross, and a gross changed by -100.00 was a bill of -100.00. The adjusting document type tells
    the row apart as the extension does (D-347): the void leaves, the changed gross is added, in either order."""
    listed = [
        _row(820001, "001", -1234.56, "XX-12345", adjusting="PE", status="P"),
        _row(820001, "001", 0.00, "XX-12345", status="P"),
        _row(820002, "001", -100.00, "XX-12346", adjusting="PE"),
        _row(820002, "001", 1234.56, "XX-12346"),
    ]
    head = [h for h in VOID_HEAD if h != "Pay Ext"]
    for rows_in in (listed, [listed[1], listed[0], listed[3], listed[2]]):
        rows, read = _read(rows_in, head)
        assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820002", 1134.56)]
        assert read["voided"] == ["08801-PV-820001"] and "repeated" not in read
    # the same row given twice (two files overlapping) still counts once
    rows, read = _read([*listed, listed[2]], head)
    assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820002", 1134.56)] and read["repeated"] == 1


def test_with_the_pay_item_extension_the_own_row_is_extension_0_whatever_its_adjusting_type():
    """A row was an adjustment when it had any adjusting document type (B-3097); should JD Edwards stamp that type on
    the voucher's own row too (Oracle's guide does not say it never does: J-11), a void read as a bill of minus its
    gross and a gross cut from 1,300.00 to 300.00 as a credit of -1,000.00. With the Pay Ext column, the own row is
    the one at extension 0 and the rows adjusting it those above, whatever their type; without it, the type decides."""
    listed = [_row(820090, "001", 0.00, "XX-12590", adjusting="PE", status="P"),
              _row(820090, "001", -1234.56, "XX-12590", ext="001", adjusting="PE", status="P"),
              _row(820091, "001", 1300.00, "XX-12591", adjusting="PE"),
              _row(820091, "001", -1000.00, "XX-12591", ext="001", adjusting="PE")]  # fmt: skip
    for head in (VOID_HEAD, [h for h in VOID_HEAD if h != "Void Flag"]):
        rows, read = _read(listed, head)
        assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820091", 300.00)], head
        assert read["voided"] == ["08801-PV-820090"] and "repeated" not in read, head


def test_the_pay_item_extension_is_read_by_its_field_name_sfxe_and_the_older_sfe():
    """B-3082: F0411's pay item extension is SFXE (RPSFXE); the reader knew it as SFE, which F0411 does not have, so a
    ledger titled by its fields had no extension: a row adjusting pay item 001 (its extension 1: a gross changed after
    posting) was taken for the pay item listed twice and dropped, the voucher kept at its old gross."""
    head = ["RPDOC", "RPDCT", "RPKCO", "RPSFX", "RPSFXE", "RPAN8", "RPALPH", "RPVINV", "RPAG"]
    courier = (410002, "QUICKSHIP COURIER CANADA LTD")
    listed = [dict(zip(head, row, strict=True)) for row in (
        [820010, "PV", "08801", "001", 0, *courier, "XX-12350", 1234.56],
        [820010, "PV", "08801", "001", 1, *courier, "XX-12350", -100.00])]  # fmt: skip
    for title in ("RPSFXE", "F0411.RPSFXE", "SFXE", "RPSFE"):
        named = [title if h == "RPSFXE" else h for h in head]
        columns = registers.voucher_columns(named)
        rows, read = registers.vouchers_from_pay_items([dict(zip(named, r.values(), strict=True)) for r in listed],
                                                       columns, {})  # fmt: skip
        assert columns["pay_ext"] == title and "repeated" not in read, title
        assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820010", 1134.56)], title


def test_a_us_companys_vouchers_in_its_own_currency_are_not_said_kept_in_canadian_dollars(tmp_path):
    """B-2722: with JD Edwards' companies loaded (report 9, D-267), a US company's vouchers are in US dollars, their
    gross its domestic amount; the voucher list said each was "kept at its gross amount in Canadian dollars: it will
    not match an invoice's USD total", which it does (its duplicate is found). Only a voucher in another currency than
    its company's own, with no foreign amount, is said so."""
    import json

    from ap_coder.coding import companies
    from ap_coder.web.pages.exports import named_vouchers

    store = Store(tmp_path / "a.db")
    store.set_setting(companies.COMPANIES_SETTING, json.dumps({
        "00210": {"name": "Maple Ridge Holdings Ltd.", "currency": "CAD", "country": "CA"},
        "00310": {"name": "Maple Ridge Builders Inc.", "currency": "USD", "country": "US"}}))  # fmt: skip
    head = ["Document Number", "Doc Type", "Doc Co", "Pay Item", "Supplier Number", "Supplier Number Desc",
            "Invoice Number", "Gross Amount", "Curr Code"]  # fmt: skip
    cascade = ("4420201", "CASCADE BEARING & DRIVE INC")
    listed = [dict(zip(head, row, strict=True)) for row in (
        ["700101", "PV", "00310", "001", *cascade, "CA-1", "1250.00", "USD"],
        ["700102", "PV", "00310", "001", *cascade, "CA-2", "300.00", "USD"],
        ["700103", "PV", "00210", "001", *cascade, "CA-3", "1700.00", "USD"])]  # fmt: skip
    rows, read = named_vouchers(store, listed, registers.voucher_columns(head))
    assert [r["total"] for r in rows] == [1250.0, 300.0, 1700.0]
    assert read["domestic"] == {"USD": 1}, read["domestic"]
    assert "1 voucher in USD kept at its gross amount in Canadian dollars" in registers.vouchers_said(read)


def test_a_pay_item_whose_void_flag_holds_any_mark_is_voided():
    """B-3104: Oracle's guide names F0411's Void Flag (VOD), set when a voucher is voided, but not the code it holds;
    only V was read as void, so a pay item flagged with another mark stayed in the register as a bill. Any mark is a
    void now, whatever it is; a blank flag is none."""
    flagged = [_row(820020, "001", 500.00, "XX-12360", void="X"), _row(820021, "001", 300.00, "XX-12361", void="1"),
               _row(820022, "001", 200.00, "XX-12362"), _row(820022, "002", 45.00, "XX-12362", void="Y")]  # fmt: skip
    rows, read = _read(flagged, VOID_HEAD)
    assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820022", 200.00)]
    assert read["voided"] == ["08801-PV-820020", "08801-PV-820021"] and read["voided_items"] == 1


def test_a_void_flag_that_says_no_is_no_void_and_a_file_read_mostly_voided_is_questioned():
    """B-3104 read any mark in the Void Flag (F0411 VOD) as a void (J-11: Oracle names the field, not its code), so an
    export writing N, 0, NO or FALSE for "not voided" read every voucher as voided: the load emptied the register of
    them without a word of doubt. Those (any letter case) and a blank are no void; any other mark is; and a file whose
    vouchers read mostly as voided says so first, so the person checks the column before it loads."""
    marks = ["N", "n", "0", "NO", "No", "false", "FALSE", ""]
    listed = [_row(820040 + n, "001", 100.00, f"XX-124{n:02d}", void=mark) for n, mark in enumerate(marks)]
    rows, read = _read([*listed, _row(820050, "001", 50.00, "XX-12450", void="V")], VOID_HEAD)
    assert len(rows) == len(marks) and read["voided"] == ["08801-PV-820050"]
    assert "read as voided" not in registers.vouchers_said(read)
    mostly = [_row(820060 + n, "001", 100.00, f"XX-125{n:02d}", void=mark) for n, mark in enumerate("YYYN")]
    rows, read = _read(mostly, VOID_HEAD)
    doubt = "3 of 4 vouchers read as voided: check the Void Flag column of the export."
    assert len(rows) == 1 and registers.vouchers_said(read).startswith(f"{doubt} JD Edwards' voucher list: ")
    half = [*mostly[:2], _row(820070, "001", 1.00, "XX-12570"), _row(820071, "001", 1.00, "XX-12571")]
    rows, read = _read(half, VOID_HEAD)
    assert len(rows) == 2 and "read as voided" not in registers.vouchers_said(read)  # (half: not questioned)


def test_a_void_and_a_changed_gross_are_right_whichever_way_jd_edwards_keeps_them(tmp_path):
    """B-3105: Oracle's guide shows a void of a posted voucher as its own row at 0.00 and a PE row of minus its gross;
    for a gross changed after posting it says only that a PE row adjusts it, not whether the voucher's own row keeps
    the old gross (the PE row the change, so the rows add up to the new gross) or takes the new one. The reader added
    the rows up (right only when the own row keeps the old gross), and told a void only by its own row at 0.00: a
    void kept as own row and PE row adding up to 0.00 was "adding up to 0.00", not voided, and a pay item so voided
    in a voucher kept was never said; a gross cut from 1,300.00 to 300.00 with the own row holding 300.00 was a bill
    of -700.00, a credit that does not exist: a re-keyed invoice of 300.00 was not caught, a credit note of that number
    was. Now a pay item whose rows add up to 0.00 is voided whichever row holds what, and a voucher never takes the
    other sign than its own rows: in either order, with or without the extension or the adjusting type column."""
    courier = "QUICKSHIP COURIER CANADA LTD"
    shapes = {
        "void, own row 0.00": [_row(820030, "001", 0.00, "XX-12370", status="P"),
                               _row(820030, "001", -1234.56, "XX-12370", ext="001", adjusting="PE", status="P")],
        "void, own row kept": [_row(820031, "001", 1234.56, "XX-12371", status="P"),
                               _row(820031, "001", -1234.56, "XX-12371", ext="001", adjusting="PE", status="P")],
        "changed, own row new": [_row(820032, "001", 300.00, "XX-12372"),
                                 _row(820032, "001", -1000.00, "XX-12372", ext="001", adjusting="PE")],
        "changed, own row kept": [_row(820033, "001", 1300.00, "XX-12373"),
                                  _row(820033, "001", -1000.00, "XX-12373", ext="001", adjusting="PE")],
    }  # fmt: skip
    bare = [h for h in VOID_HEAD if h != "Void Flag"]  # (with it, the flag is trusted: B-3116)
    heads = (bare, [h for h in bare if h != "Pay Ext"], [h for h in bare if h != "Adjust Doc Type"])
    for head in heads:
        for flip in (False, True):
            listed = [row for rows in shapes.values() for row in (rows[::-1] if flip else rows)]
            rows, read = _read(listed, head)
            assert sorted((r["key"], r["total"]) for r in rows) == [
                ("08801-PV-820032", 300.00), ("08801-PV-820033", 300.00)], (head, flip)  # fmt: skip
            assert read["voided"] == ["08801-PV-820030", "08801-PV-820031"], (head, flip)
            assert read["skipped"] == {"voided in JD Edwards": [2, 4]}, (head, flip)
    store = Store(tmp_path / "a.db")
    store.import_erp_vouchers(rows)
    assert store.in_erp(courier, "XX-12372", 300.00) and store.in_erp(courier, "XX-12372", 1300.00)
    assert store.in_erp(courier, "XX-12372", -700.00) == [] and store.in_erp(courier, "XX-12373", -1000.00) == []
    # a pay item voided with its rows adding up to 0.00, beside one kept: the voucher keeps the other, the void said
    rows, read = _read([*shapes["void, own row kept"], _row(820031, "002", 45.00, "XX-12371")], bare)
    assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820031", 45.00)] and read["voided_items"] == 1


def test_with_the_void_flag_column_rows_adding_up_to_nothing_are_no_void_by_themselves(tmp_path):
    """B-3105 voided a pay item whose rows add up to 0.00, but that shape is also a gross cut to exactly half kept as
    the own row at the new gross and a PE row of the change (Oracle's guide leaves which unsaid): with the Void Flag
    column in the file, a voucher cut from 1,300.00 to 650.00 left the register as voided. With the column the flag
    is trusted: voided when it is set, or when the own row is 0.00 beside PE rows (Oracle's void); rows adding up to
    0.00 with a blank flag are the bill at its own row's gross. Without the column, B-3105's rule stands."""
    courier = "QUICKSHIP COURIER CANADA LTD"
    listed = [_row(820080, "001", 650.00, "XX-12580"), _row(820080, "001", -650.00, "XX-12580", ext="001",
                                                             adjusting="PE"),
              _row(820081, "001", 0.00, "XX-12581", status="P"),
              _row(820081, "001", -400.00, "XX-12581", ext="001", adjusting="PE", status="P"),
              _row(820082, "001", 500.00, "XX-12582", void="V", status="P"),
              _row(820082, "001", -500.00, "XX-12582", ext="001", adjusting="PE", void="V", status="P")]  # fmt: skip
    for head in (VOID_HEAD, [h for h in VOID_HEAD if h != "Pay Ext"], [h for h in VOID_HEAD if h != "Adjust Doc Type"]):
        rows, read = _read(listed, head)
        assert [(r["key"], r["total"]) for r in rows] == [("08801-PV-820080", 650.00)], head
        assert read["voided"] == ["08801-PV-820081", "08801-PV-820082"], head
    store = Store(tmp_path / "a.db")
    store.import_erp_vouchers(rows)
    assert store.in_erp(courier, "XX-12580", 650.00)
    rows, read = _read(listed, [h for h in VOID_HEAD if h != "Void Flag"])  # without the column: as B-3105
    assert rows == [] and read["voided"] == ["08801-PV-820080", "08801-PV-820081", "08801-PV-820082"]


def test_a_voucher_list_without_the_pay_item_extension_says_it_and_names_the_column_to_add():
    """B-3151: a voucher list without the Pay Ext column (the pay item extension) tells a row adjusting a pay item (a
    void, or a gross changed after posting) from its own row by its Adjust Doc Type alone (B-3097), which JD Edwards
    may stamp on the own row too (J-11, B-3117), or, without that column too, takes it for the pay item listed twice:
    its summary now says so when the list has such rows, and names the column to add to the pull; with the column, or
    with no such row, nothing more is said."""
    pair = [_row(830001, "001", 0.00, "YY-501", status="P"),
            _row(830001, "001", -812.40, "YY-501", ext="001", adjusting="PE", status="P")]  # fmt: skip
    add = "add Pay Ext (F0411 SFXE, the pay item extension) to the voucher report and load it again"
    for head in ([h for h in VOID_HEAD if h != "Pay Ext"], VOUCHER_HEAD):
        _rows, read = _read(pair, head)
        said = registers.vouchers_said(read)
        assert "The list has no Pay Ext column" in said and add in said, said
    for rows_in, head in ((pair, VOID_HEAD), ([_row(830002, "001", 96.00, "YY-502")], VOUCHER_HEAD)):
        _rows, read = _read(rows_in, head)
        assert "Pay Ext" not in registers.vouchers_said(read)


def test_a_voucher_listed_under_company_1_and_00001_is_one_voucher(tmp_path):
    """B-3211: a company is five characters in JD Edwards (J-29): one pull writes 00001, another 1. The same voucher
    in both is one voucher of the register, not two copies of its bill; a void or a whole period listed under either
    spelling takes it off; and one an older AP Coder kept under the short spelling meets the long one."""
    store = Store(tmp_path / "a.db")
    tools = (10023, "ACME SUPPLY")
    first = _read([pay_item(930001, "001", 316.45, *tools, "T-77", company="00001")])[0]
    later, read = _read([pay_item(930001, "001", 316.45, *tools, "T-77", company="1")])
    assert [r["key"] for r in later] == ["00001-PV-930001"] and read["covers"] == {"00001-PV-": ["2026-03-04"] * 2}
    store.import_erp_vouchers(first)
    store.import_erp_vouchers(later)
    assert store.erp_register_repeats() == 0
    assert [b["companies"] for b in store.in_erp(tools[1], "T-77", 316.45)] == [["00001"]]
    voided = _read([pay_item(930001, "001", 0.00, *tools, "T-77", company="1")])[1]["voided"]
    assert store.erp_vouchers_left(voided, {}, []) == 1 and store.in_erp(tools[1], "T-77", 316.45) == []
    # kept by an older build under "1-PV-..." beside the same voucher under "00001-PV-...": one, once opened again
    store.import_erp_vouchers([{**first[0], "key": "1-PV-930001"}, {**first[0], "key": "00001-PV-930002"},
                               {**first[0], "key": "1-PV-930002"}])  # fmt: skip
    again = Store(tmp_path / "a.db")
    with again._conn() as conn:
        assert [r[0] for r in conn.execute("SELECT erp_key FROM erp_vouchers ORDER BY erp_key")] == [
            "00001-PV-930001", "00001-PV-930002"]  # fmt: skip
    assert again.erp_register_repeats() == 1  # two documents of one bill: entered twice, as JD Edwards keeps them
    assert again.erp_vouchers_left(["00001-PV-930001"], {}, []) == 1 and again.erp_register_repeats() == 0
    # the JD Edwards sync's vouchers are kept by the same spelling
    synced = jde_sync.voucher_rows([{"company": "1", "doc_type": "PV", "document": "930003", "an8": "10023",
                                     "supplier_name": tools[1], "invoice_number": "T-78", "gross": "12.00"}],
                                   {})  # fmt: skip
    assert [r["key"] for r in synced] == ["00001-PV-930003"]


def test_a_voided_vouchers_adjusting_row_alone_in_a_later_list_is_no_bill(tmp_path):
    """A voucher voided after posting (its pay item flagged V and a PE row of minus its gross) leaves the register;
    a later pull of only the rows changed since then held its PE row alone, which was kept as a bill of minus the
    voucher's gross, though a whole list of the same rows has no bill of it. A voucher of only rows adjusting a pay
    item, its own row neither listed nor kept, is no bill: left out and said (B-3343)."""
    store = Store(tmp_path / "a.db")
    store.import_erp_vouchers(_read([_row(830001, "001", 612.40, "ZZ-5501")], VOID_HEAD)[0])
    void = [_row(830001, "001", 612.40, "ZZ-5501", void="V", status="P"),
            _row(830001, "001", -612.40, "ZZ-5501", ext="001", adjusting="PE")]  # fmt: skip
    rows, read = _read(void, VOID_HEAD)
    assert rows == [] and store.erp_vouchers_left(read["voided"], {}, []) == 1
    columns, listed = records("vouchers.xlsx", voucher_headers([{**void[1], "Pay Stat": "P"}], VOID_HEAD))
    rows, read = registers.vouchers_from_pay_items(listed, registers.voucher_columns(columns), {},
                                                   kept=store.erp_pay_items)  # fmt: skip
    assert rows == [] and read["skipped"] == {registers.ADJUSTED_ONLY: [1, 1]}, (rows, read)
    assert "1 voucher with only rows adjusting a pay item (PE)" in registers.vouchers_said(read)
