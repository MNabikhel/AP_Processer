"""All of JD Edwards' reports in one workbook (ap_coder/web/pages/jde_workbook.py, D-266): the made-up company's
reports queried as the pilot tester's build sheet says (``jde_exports.master_workbook_xlsx``), uploaded at the top of
the JD Edwards files page, each sheet shown with the report it is, then loaded with one click; and each card of the
reports the build sheet added (the G/L lines, the open PO lines, the payment terms, the tax areas)."""

from __future__ import annotations

import io
import json
import re

import openpyxl
import pytest

from ap_coder.ai.supplier_prior import prior_for
from ap_coder.bench import jde_company
from ap_coder.bench import jde_exports as made
from ap_coder.coding import companies
from ap_coder.coding import po as po_mod
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store
from ap_coder.erp import import_specs, jde_settings
from tests.webclient import PAGE, client_for, follow


@pytest.fixture(scope="module")
def truth():
    return jde_company.build(1, "small", 2024)


@pytest.fixture(scope="module")
def workbook(truth):
    return made.master_workbook_xlsx(truth)


def _token(answer, card: str) -> str:
    assert answer.status_code == 200, answer.text
    return re.search(rf"{card}=([^&#]+)", answer.json()["redirect"]).group(1)


def _upload(client, data: bytes, name: str = made.MASTER_FILE):
    answer = client.post("/jde-files/workbook/upload", files={"file": (name, data)}, headers=PAGE)
    token = _token(answer, "workbook")
    return token, client.get(f"/jde-files?workbook={token}").text


def _summary(page: str) -> dict[str, str]:
    """{sheet: its row's text} of the workbook's summary."""
    table = page.split('id="workbook-sheets"', 1)[1].split("</table>", 1)[0]
    rows = re.findall(r"<tr[^>]*><td><b>([^<]+)</b>(.*?)</tr>", table, re.S)
    return {title: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", rest)).strip() for title, rest in rows}


def test_each_sheet_is_shown_with_its_report_before_anything_is_loaded(client, store, truth, workbook):
    token, page = _upload(client, workbook)
    shown = _summary(page)
    assert list(shown) == [title for title, _key in made.MASTER_SHEETS] + ["Notes"]
    for title, key in made.MASTER_SHEETS:
        assert import_specs.SPECS[key].title in shown[title] and "Loads" in shown[title], (title, shown[title])
    assert "Not recognised" in shown["Notes"] and "None of the reports" in shown["Notes"]
    assert "column names on row 2" in shown["Accounts"]  # (under the sheet's title row)
    assert f" {len(truth.accounts):,} " in f" {shown['Accounts']} " and f" {len(truth.suppliers):,} " in (
        f" {shown['Suppliers']} ")  # fmt: skip
    items = sum(len(v.pay_items) for v in truth.vouchers if v.gl_date.month <= 6)
    assert f" {items:,} " in f" {shown['Ledger Jan-Jun']} "
    assert "Load all: 10 sheets" in page and not store.chart_accounts() and not store.master_vendor_count()


def test_load_all_loads_every_report_in_order_and_po_matching_and_suggestions_work(client, store, truth, workbook):
    token, _page = _upload(client, workbook)
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    said = page.split('id="workbook-said"', 1)[1].split("</div></div>", 1)[0]
    assert f"Loaded 10 sheets of {made.MASTER_FILE}." in said, said
    assert store.chart_accounts() and len(store.business_units()) == len(truth.business_units)
    assert store.master_vendor_count() == len(truth.suppliers) and store.vendor_info_count() == len(truth.suppliers)
    held = next(s for s in truth.suppliers if s.hold_payment != "N")
    assert [v["erp_hold"] for v in store.master_vendors() if v["erp_id"] == str(held.number)] == [held.hold_payment]
    assert store.erp_register_count() == len({(v.supplier, v.invoice_number) for v in truth.vouchers if v.gross})
    files = store.journal_files()
    assert len(files) == 2 and len(store.journal_vouchers()) == len(truth.vouchers)
    assert set(store.jde_terms_table()) == {code for code, *_rest in made.TERMS_TABLE}
    lines = made.open_po_lines(truth)
    assert store.open_po_count() == len({li.order for li in lines})
    # PO matching: an invoice of one order's lines (nothing coded yet) is matched to it line by line.
    first = [li for li in lines if li.order == lines[0].order]
    supplier = next(s for s in truth.suppliers if s.number == first[0].supplier)
    invoice = InvoiceCoding.model_validate({
        "vendor_name": supplier.name, "invoice_number": "PO-TEST-1", "invoice_date": "2026-09-14",
        "po_number": str(first[0].order), "currency": "CAD", "confidence_score": 0.9,
        "subtotal": float(sum(li.ordered * li.unit_cost for li in first)), "tax_total": 0.0,
        "grand_total": float(sum(li.ordered * li.unit_cost for li in first)),
        "line_items": [{"line_number": n, "description": li.description, "quantity": float(li.ordered),
                        "unit_price": float(li.unit_cost), "amount": float(li.ordered * li.unit_cost),
                        "predicted_gl_code": ""}
                       for n, li in enumerate(first, 1)]})  # fmt: skip
    codes = [code for _level, code, _text, _line in po_mod.po_findings(invoice, store)]
    # (each invoice line paired with its PO line, whose account it is told; nothing unknown, no vendor mismatch)
    assert codes.count("PO_CODING_DIFFERS") == len(first), codes
    assert not {"PO_UNKNOWN", "PO_LINE_NOT_ON_PO", "PO_VENDOR_MISMATCH", "PO_PRICE_OVER"} & set(codes), codes
    # Suggestions: a supplier's past coding is learned from the G/L lines.
    busy = max(truth.suppliers, key=lambda s: sum(1 for v in truth.vouchers if v.supplier == s.number))
    vendor = next(v for v in store.master_vendors() if v["erp_id"] == str(busy.number))
    prior = prior_for(store, vendor)
    assert prior.journal and prior.found_by == "number" and prior.accounts
    assert prior.accounts[0].account in busy.accounts


def test_two_sheets_of_a_report_replaced_whole_are_left_out_and_said(client, store, workbook):
    """Two business units sheets in one workbook with the same company: neither is loaded (each replaces its
    companies' rows, so one would be lost: D-267); two ledgers add up."""
    book = openpyxl.load_workbook(io.BytesIO(workbook))
    book.copy_worksheet(book["BUs"]).title = "BUs 2"
    out = io.BytesIO()
    book.save(out)
    _token_, page = _upload(client, out.getvalue())
    shown = _summary(page)
    assert (
        "Company 00210 is in another sheet of" in shown["BUs"]
        and "neither is loaded" in shown["BUs"]
        and "Not loaded" in shown["BUs 2"]
    )
    assert "Loads" in shown["Ledger Jan-Jun"] and "Loads" in shown["Ledger Jul-Dec"]


def test_a_chart_split_across_two_sheets_is_one_load_its_company_whole(client, store, truth, workbook):
    """The chart in two sheets, company 00210 in both (D-272): both read and checked, then swapped in once; the page
    says what was read of each, an account in both rejected once as a repeat; the card keeps the summary."""
    book = openpyxl.load_workbook(io.BytesIO(workbook))
    rows = list(book["Accounts"].iter_rows(values_only=True))
    half = (len(rows) + 2) // 2
    second = book.create_sheet("Accounts 2", 1)
    for row in [rows[1], *rows[half - 1 :]]:  # (its column names, then the second half, from the first half's last row)
        second.append(row)
    for _ in range(len(rows) - half):
        book["Accounts"].delete_rows(half + 1)
    out = io.BytesIO()
    book.save(out)
    token, page = _upload(client, out.getvalue())
    shown = _summary(page)
    assert "Loads" in shown["Accounts"] and "Loads" in shown["Accounts 2"]
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    said = page.split('id="workbook-said"', 1)[1].split("</div></div>", 1)[0]
    assert "Accounts, Accounts 2 (Chart of accounts): Read" in said and " in 2 files (Accounts " in said, said
    assert "Rejected (rows repeating an account already read): 1" in said
    assert len(store.chart_accounts()) == len(truth.accounts)
    card = client.get("/jde-files").text.split('id="chart-read"', 1)[1].split("</ul>", 1)[0]
    assert "in 2 files (Accounts" in card


def _titled_as_reportsnow(workbook: bytes) -> bytes:
    """The workbook with each report's columns titled as ReportsNow titles them, by JD Edwards' data dictionary
    (``made.DD_TITLES``: "Address Book Number", "Name - Alpha", "Document (Voucher, Invoice, etc.)"...)."""
    book = openpyxl.load_workbook(io.BytesIO(workbook))
    for title, key in (("Companies", "companies"), *made.MASTER_SHEETS):
        header = book[title][2 if key == "chart" else 1]  # (the chart's under its title row)
        for cell, (field, _title) in zip(header, made.BUILD_SHEET[key], strict=True):
            cell.value = made.DD_TITLES[field]
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _kept(store: Store, truth) -> dict:
    """What a load of the workbook kept, to compare two loads."""
    numbers = sorted(str(s.number) for s in truth.suppliers)
    info = [{k: v for k, v in (store.vendor_info(n) or {}).items() if k != "updated_at"} for n in numbers]
    settings = (companies.COMPANIES_SETTING, jde_settings.TAX_AREAS_SETTING)
    return {"accounts": store.chart_accounts(), "units": store.business_units(), "info": info,
            "suppliers": store.master_vendors_of(set(), set(numbers)), "register": store.erp_register_count(),
            "learned": len(store.journal_vouchers()), "terms": store.jde_terms_table(),
            "orders": store.open_po_count(), **{key: store.get_setting(key) for key in settings}}  # fmt: skip


def test_a_workbook_titled_as_reportsnow_titles_it_loads_as_the_build_sheets_titles_do(client, store, truth, tmp_path):
    """B-3067: the reports titled by JD Edwards' data dictionary, as ReportsNow titles a query's columns, were not
    recognised (the suppliers, the ledger, the G/L lines, the open PO lines) and the companies loaded without their
    currency ("not checked for Canadian tax"); each sheet is its report and the load keeps what the build sheet's
    titles do."""
    rows = [{"CCCO": truth.company.number, "CCNAME": truth.company.name, "CCCRCD": "CAD", "ALCTR": "CA"},
            {"CCCO": "00300", "CCNAME": "Other Co", "CCCRCD": "USD", "ALCTR": "US"}]  # fmt: skip
    built = made.master_workbook_xlsx(truth, companies=rows)
    token, page = _upload(client, _titled_as_reportsnow(built))
    shown = _summary(page)
    for title, key in (("Companies", "companies"), *made.MASTER_SHEETS):
        assert import_specs.SPECS[key].title in shown[title] and "Loads" in shown[title], (title, shown[title])
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    said = page.split('id="workbook-said"', 1)[1].split("</div></div>", 1)[0]
    assert f"Loaded 11 sheets of {made.MASTER_FILE}." in said and "checked for Canadian tax (CA and CAD)" in said, said
    other = Store(tmp_path / "built" / "ap_coder.db")
    again = client_for(other)
    token, _page = _upload(again, built)
    follow(again, again.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert _kept(store, truth) == _kept(other, truth)


def test_a_workbook_that_is_none_and_other_files_are_said_in_plain_words(client):
    answer = client.post("/jde-files/workbook/upload", files={"file": ("reports.txt", b"a,b\n1,2\n")}, headers=PAGE)
    assert answer.status_code == 400 and "a sheet for each report" in answer.json()["error"]
    # (a CSV file is a pull's: one of no report is shown with why, never loaded, D-376)
    token = _token(client.post("/jde-files/workbook/upload", files={"file": ("reports.csv", b"a,b\n1,2\n")},
                               headers=PAGE), "workbook")  # fmt: skip
    page = client.get(f"/jde-files?workbook={token}").text
    assert "None of these files can be loaded" in page and "Load all:" not in page
    book = openpyxl.Workbook()
    book.active.append(["Vendor", "Amount"])
    book.active.append(["Acme", 12])
    data = io.BytesIO()
    book.save(data)
    _token_, page = _upload(client, data.getvalue(), "other.xlsx")
    assert "No sheet of this workbook can be loaded" in page and "Load all:" not in page


def _sheet_of(workbook: bytes, *titles: str) -> bytes:
    """The workbook with only these sheets (each card's own upload: one report a file)."""
    book = openpyxl.load_workbook(io.BytesIO(workbook))
    for sheet in list(book.worksheets):
        if sheet.title not in titles:
            book.remove(sheet)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _card(client, card: str, upload: str, load: str, data: bytes, name: str) -> tuple[str, str]:
    """A file sent to a card and shown, then loaded: (the page showing it, the page after its load)."""
    token = _token(client.post(f"/jde-files/{upload}", files={"file": (name, data)}, headers=PAGE), card)
    shown = client.get(f"/jde-files?{card}={token}").text
    return shown, follow(client, client.post(f"/jde-files/{load}", data={"token": token}, headers=PAGE))


def test_each_new_report_loads_on_its_own_card_too(client, store, truth, workbook):
    """D-266: the cards take the build sheet's reports one by one: the suppliers with their vendor information (card
    3), the G/L lines as a workbook (card 4, two files adding up), the open PO lines (card 6), the payment terms (7)
    and the tax areas (8)."""
    shown, page = _card(client, "suppliers", "suppliers/upload", "suppliers/load", _sheet_of(workbook, "Suppliers"),
                        "suppliers.xlsx")  # fmt: skip
    assert 'id="suppliers-info"' in shown and "Tax ID:" in shown
    assert store.master_vendor_count() == len(truth.suppliers) == store.vendor_info_count()
    assert "with their currencies, terms and addresses" in page
    for title in ("GL lines H1", "GL lines H2"):
        shown, page = _card(client, "journal", "journal/upload", "journal/load", _sheet_of(workbook, title),
                            f"{title}.xlsx")  # fmt: skip
        assert "Past invoice coding (G/L lines)" in shown and "This is the G/L lines of JD Edwards" in shown, shown
    assert len(store.journal_files()) == 2 and len(store.journal_vouchers()) == len(truth.vouchers)
    shown, page = _card(client, "orders", "orders/upload-table", "orders/load-table", _sheet_of(workbook, "Open POs"),
                        "open_pos.xlsx")  # fmt: skip
    lines = made.open_po_lines(truth)
    assert f"{len(lines)} open lines of {len({li.order for li in lines})} orders to load" in shown
    assert store.open_po_count() == len({li.order for li in lines}) and "Open purchase order lines:" in page
    shown, page = _card(client, "terms", "terms/upload-table", "terms/load-table", _sheet_of(workbook, "Terms"),
                        "terms.xlsx")  # fmt: skip
    assert "4 terms codes to load" in shown and set(store.jde_terms_table()) == {"N", "F", "T", "E"}
    assert 'id="terms-table"' in page and "A supplier&#39;s terms code now counts as its terms" in page
    shown, page = _card(client, "areas", "areas/upload-table", "areas/load-table", _sheet_of(workbook, "Tax areas"),
                        "areas.xlsx")  # fmt: skip
    assert "5 tax areas to load" in shown and 'id="areas-said"' in page
    assert "MB: the tax area MB-GSTPST in Settings is not one of JD Edwards" in page


def test_open_po_lines_on_several_sheets_of_a_workbook_are_never_loaded_one_sheet_on_card_6(client, store):
    """B-3091: a load of the open PO lines closes each open order of its companies and order types that it doesn't
    have (D-344), so the open PO lines split over several sheets of one workbook load together, with Load all. Card 6
    reads one sheet: given such a workbook, it says so and loads nothing, never closing the other sheets' orders."""
    book = openpyxl.Workbook()
    book.remove(book.active)
    titles = ["Order Number", "Or Ty", "Order Co", "Supplier Name", "Line Number", "Line Description",
              "Quantity Ordered", "Unit Cost", "Last Status", "Next Status"]  # fmt: skip
    for title, orders in (("POs H1", (12345678, 12345679)), ("POs H2", (12345680, 12345681))):
        sheet = book.create_sheet(title)
        sheet.append(titles)
        for order in orders:
            sheet.append([order, "OP", "00123", "MADE-UP FENCING LTD", 1, "FENCE POSTS", 10, 123.45, "220", "400"])
    data = io.BytesIO()
    book.save(data)
    token, _page = _upload(client, data.getvalue(), "open_pos.xlsx")
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert store.open_po_count() == 4
    token = _token(client.post("/jde-files/orders/upload-table", files={"file": ("open_pos.xlsx", data.getvalue())},
                               headers=PAGE), "orders")  # fmt: skip
    shown = client.get(f"/jde-files?orders={token}").text
    assert "open PO lines on 2 sheets (POs H1, POs H2)" in shown and "so they load together, with Load all" in shown
    assert client.post("/jde-files/orders/load-table", data={"token": token}, headers=PAGE).status_code == 400
    assert store.open_po_count() == 4


def test_the_payment_terms_card_says_each_codes_rule_and_those_not_worked_out(client, store):
    """B-2834 (D-302): F0014's proximate date, fixed due date and split payments, titled as the build sheet says, are
    read; the card lists each code as it is worked out, and its load says which ones are not, never guessed (a
    proximate date with a discount is worked out since B-3076)."""
    from tests.coding.test_terms import F0014_RULES

    head = [title for _field, title in made.BUILD_SHEET["payment_terms"]]
    order = ["PNPTC", "PNPTD", "PNDCP", "PNDCD", "PNNDTP", "PNDDJ", "PNPXDM", "PNPXDD", "PNNSP", "PNDTPA"]
    rows = [dict(zip(order, (r[0], r[1], r[2], r[3], r[4], r[5], r[8], r[9], r[6], r[7]), strict=True))
            for r in F0014_RULES]  # fmt: skip
    book = openpyxl.Workbook()
    book.active.append(head)
    for row in rows:
        book.active.append([row[f] for f, _title in made.BUILD_SHEET["payment_terms"]])
    data = io.BytesIO()
    book.save(data)
    _shown, page = _card(client, "terms", "terms/upload-table", "terms/load-table", data.getvalue(), "terms.xlsx")
    assert set(store.jde_terms_table()) == {r[0] for r in F0014_RULES}
    assert (
        "A supplier&#39;s terms code now counts as its terms: E Net 31st prox; M Due end of month; P Net 15th "
        "prox; R 1/10 Net 25th prox; S 2/10 Net 30 in 3 payments 30 days apart; Y Due 2026-12-31."
    ) in page
    assert (
        "Not worked out as JD Edwards does, so an invoice of these is due by the days to pay (Settings → Review) "
        "and says to check its due date: D: its due date “126365” is not a date AP Coder reads; Q: proximate month "
        "3, day 15; V: 2 split payments with no days between them."
    ) in page
    listed = page.split('id="terms-table"', 1)[1].split("</details>", 1)[0]
    assert '<b>E</b> End of next month <span class="muted">· Net 31st prox</span>' in listed
    assert (
        '<b>Q</b> 15th, 3 months on <span class="muted">· rule not supported (proximate month 3, day 15)</span>'
        in listed
    )


def test_a_report_on_another_card_is_named_with_its_card(client, workbook):
    """The open PO lines dropped on the business units' card, or the payment terms on the tax areas', say which card
    they go on; nothing is loaded."""
    data = _sheet_of(workbook, "Terms")
    token = _token(
        client.post("/jde-files/areas/upload-table", files={"file": ("t.xlsx", data)}, headers=PAGE), "areas"
    )
    shown = client.get(f"/jde-files?areas={token}").text
    assert "load it under 7. Payment terms" in shown
    refused = client.post("/jde-files/areas/load-table", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and "7. Payment terms" in refused.json()["error"]


def test_in_a_browser_the_workbook_is_dropped_shown_and_loaded_on_a_laptop(chromium, workbook, tmp_path):
    """At 1366 x 768 and 390 x 844: the workbook's box is the first thing on the page; after Check its summary and
    Load all are shown, the sheets' table within the page's width; Load all says what it loaded."""
    from ap_coder.core.store import Store
    from ap_coder.web.app import create_app
    from tests.browser import browser_on
    from tests.webclient import web_settings

    path = tmp_path / made.MASTER_FILE
    path.write_bytes(workbook)
    for width, height in ((1366, 768), (390, 844)):
        store = Store(tmp_path / f"{width}.db")
        with browser_on(chromium, create_app(web_settings(), store, start_reader=False)) as (browser, base):
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(base + "/jde-files")
            first = page.locator("main section.card").first
            assert first.get_attribute("id") == "workbook"
            page.locator("#workbook input[type=file]").set_input_files(str(path))
            page.locator("#workbook .imp-upload button[type=submit]").click()
            page.wait_for_selector("#workbook-summary")
            page.wait_for_load_state("load")
            load = page.locator("#workbook-summary button[data-load]")
            assert load.inner_text().strip().endswith("Load all: 10 sheets")
            wide = page.evaluate("document.documentElement.scrollWidth")
            assert wide <= width + 1, (width, wide)
            load.click()
            page.wait_for_selector("#workbook-said", timeout=120_000)
            assert "Loaded 10 sheets" in page.locator("#workbook-said").inner_text()
            assert store.master_vendor_count() and store.journal_files()
            page.close()


def test_card_6_closes_the_orders_a_file_no_longer_lists_only_when_told_it_is_the_whole_pull(client, store):
    """A pull of the open PO lines too big for one file (an export's row limit) arrives in parts, so a file on card 6
    may be one part: its load never closes the open orders of its companies and order types that it doesn't list
    unless the person ticks "This file is the whole pull" (not ticked); the preview says how many it doesn't list. A
    line the file itself marks closed (next status 999) is closed either way (gate PO-LIN-27, D-361)."""
    titles = ["Order Number", "Or Ty", "Order Co", "Supplier Name", "Line Number", "Line Description",
              "Quantity Ordered", "Unit Cost", "Last Status", "Next Status"]  # fmt: skip

    def part(*orders, closed=()):
        book = openpyxl.Workbook()
        book.active.append(titles)
        for order in orders:
            book.active.append([order, "OP", "00123", "MADE-UP FENCING LTD", 1, "FENCE POSTS", 10, 123.45, "220",
                                "999" if order in closed else "400"])  # fmt: skip
        data = io.BytesIO()
        book.save(data)
        token = _token(client.post("/jde-files/orders/upload-table", files={"file": ("open_pos.xlsx", data.getvalue())},
                                   headers=PAGE), "orders")  # fmt: skip
        return token, client.get(f"/jde-files?orders={token}").text

    token, _shown = part(12345678, 12345679, 12345680)
    follow(client, client.post("/jde-files/orders/load-table", data={"token": token}, headers=PAGE))
    assert store.open_po_count() == 3
    token, shown = part(12345678, closed=(12345678,))
    assert "2 open orders of its companies and order types are not in this file" in shown
    assert 'name="close_missing" value="1">' in shown  # (not ticked)
    follow(client, client.post("/jde-files/orders/load-table", data={"token": token}, headers=PAGE))
    assert {n: store.purchase_order(f"00123-OP-{n}")["status"] for n in (12345678, 12345679, 12345680)} == {
        12345678: "closed", 12345679: "open", 12345680: "open"}  # fmt: skip
    token, shown = part(12345679)
    assert "1 open order of its companies and order types is not in this file" in shown
    page = follow(client, client.post("/jde-files/orders/load-table", data={"token": token, "close_missing": "1"},
                                      headers=PAGE))  # fmt: skip
    assert store.purchase_order("00123-OP-12345680")["status"] == "closed" and store.open_po_count() == 1
    assert "1 order no longer in the file closed" in page


def _receipts_book(truth, *drop: str) -> bytes:
    """The open PO lines and their receipts (F43121, the build sheet's receivers) on two sheets, the receipts without
    the columns ``drop``."""
    rows = made.pull_rows(truth)
    titles = made._titles("receivers")
    keep = [n for n, title in enumerate(titles) if title not in drop]
    receipts = [[row[n] for n in keep] for row in rows["receivers"]]
    return made._book([("Open POs", made._titles("purchase_orders"), rows["purchase_orders"], None),
                       ("Receipts", [titles[n] for n in keep], receipts, None)])  # fmt: skip


def test_the_receivers_are_surveyed_and_loaded_with_load_all_and_on_their_own_card(client, store, truth):
    """JD Edwards' receivers (F43121): a workbook's sheet of them is told as the receipts and loaded by Load all,
    after the PO lines; card 10 shows a file of them, then loads it, a receipt loaded again replacing itself (J-29);
    one without the order suffix is refused naming it, with no Load."""
    receipts = made.pull_rows(truth)["receivers"]
    token, page = _upload(client, _receipts_book(truth))
    shown = _summary(page)
    assert "Receipts (receivers)" in shown["Receipts"] and "Loads" in shown["Receipts"], shown
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert store.receipt_count() == len(receipts) and store.receipts_of(store.purchase_order(str(receipts[0][1])))
    shown, page = _card(client, "receivers", "receivers/upload-table", "receivers/load-table",
                        _sheet_of(_receipts_book(truth), "Receipts"), "receipts.xlsx")  # fmt: skip
    assert f"{len(receipts)} receipts to load" in shown and 'id="receivers"' in page, shown
    assert f"Receipts: 0 added, {len(receipts)} updated" in page and store.receipt_count() == len(receipts)
    lacking = _sheet_of(_receipts_book(truth, "Order Suffix"), "Receipts")
    answer = client.post("/jde-files/receivers/upload-table", files={"file": ("r.xlsx", lacking)}, headers=PAGE)
    token = _token(answer, "receivers")
    shown = client.get(f"/jde-files?receivers={token}").text
    assert "Order Suffix" in shown and 'action="/jde-files/receivers/load-table"' not in shown


def _aai_csv(rows: list[list[str]]) -> bytes:
    lines = [",".join(made._titles("aai")), *(",".join(row) for row in rows)]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8-sig")


def test_the_aais_card_offers_each_payable_and_tax_object_and_saves_none_until_clicked(client, store):
    """JD Edwards' AAIs (F0012, card 11, J-46): made-up items PC 4110, PCZIC 4120, PCRETN 4130, PTZGST 2310 and PB
    1110. Loaded, each object is offered on the card and nothing is saved (D-374); a click saves one, the others still
    offered; PCZIC is ticked as a company of the group's; the bank (PB) is never offered."""
    rows = [["PC", "00000", "", "4110", "", "Trade", "1"], ["PCZIC", "00000", "", "4120", "", "Group", "2"],
            ["PCRETN", "00000", "", "4130", "", "Retainage", "3"], ["PTZGST", "00000", "", "2310", "", "GST", "4"],
            ["PB", "00000", "1", "1110", "", "Bank", "5"]]  # fmt: skip
    shown, page = _card(client, "aai", "aai/upload-table", "aai/load-table", _aai_csv(rows), "F0012.csv")
    assert "5 AAIs to load" in shown and "AAIs: 5 AAIs loaded" in page, shown
    offers = page.split('id="aai-offers"', 1)[1].split("</section>", 1)[0]
    for obj, words in (("4110", "A/P trade payable"), ("4130", "retainage payable"), ("2310", "sales tax")):
        assert f'name="object" value="{obj}"' in offers and f"Use as {words}" in offers, (obj, offers)
    assert 'name="offset" value="ZIC"' in offers and "1110" not in offers
    assert store.journal_objects() == {"trade": (), "intercompany": (), "retainage": (), "tax": ()}
    page = follow(client, client.post("/jde-files/aai/use", data={"kind": "trade", "object": "4110"}, headers=PAGE))
    assert store.journal_objects()["trade"] == ("4110",) and "Object 4110 (PC of company 00000)" in page
    assert 'value="4110"' not in page.split('id="aai-offers"', 1)[1].split("</section>", 1)[0]
    refused = client.post("/jde-files/aai/use", data={"kind": "trade", "object": "1110"}, headers=PAGE)
    assert refused.status_code >= 400 and store.journal_objects()["trade"] == ("4110",)
    follow(client, client.post("/jde-files/aai/intercompany", data={"offset": ["ZIC"]}, headers=PAGE))
    assert store.journal_objects() == {"trade": ("4110",), "intercompany": ("4120",), "retainage": (), "tax": ()}


def _csv(head: list[str], rows: list[list[str]]) -> bytes:
    return ("\r\n".join(",".join(row) for row in [head, *rows]) + "\r\n").encode("utf-8-sig")


def test_the_fiscal_patterns_card_offers_each_companys_open_period_and_sets_none_until_clicked(client, store):
    """F0008 on card 12 with the companies on card 9 (their pattern, A/P current period and its year by the data
    dictionary's titles): company 00210 on pattern R of the year beginning 2025-04-01, A/P period 3, is offered
    2025-06-01 to 2025-06-30, and Settings' company values change only when it is clicked (D-301). Without the A/P
    period column the card says why and offers nothing."""
    ends = ["2025-04-30", "2025-05-31", "2025-06-30", *(f"2025-{m:02d}-28" for m in range(7, 13)), "2026-01-31",
            "2026-02-28", "2026-03-31", "2026-03-31", "2026-03-31"]  # fmt: skip
    _card(client, "fiscal", "fiscal/upload-table", "fiscal/load-table",
          _csv(made._titles("fiscal"), [["R", "2025-04-01", *ends]]), "F0008.csv")  # fmt: skip
    head = ["Company", "Name", "Currency Code - From", "Country", "Fiscal Date Pattern", "Date - Fiscal Year Begins"]
    rows = [["210", "MADE-UP HOLDINGS", "CAD", "CA", "R", "2025-04-01"], ["211", "MADE-UP US", "USD", "US", "", ""]]
    _shown, page = _card(client, "companies", "companies/upload-table", "companies/load-table", _csv(head, rows),
                         "F0010.csv")  # fmt: skip
    assert "no column of the A/P current period" in page and 'id="fiscal-offers"' not in page
    ap = ["Period Number - Accounts Payable", "Date - Fiscal Year Begins - A/P"]
    _shown, page = _card(client, "companies", "companies/upload-table", "companies/load-table",
                         _csv([*head, *ap], [[*rows[0], "3", ""], [*rows[1], "3", ""]]), "F0010.csv")  # fmt: skip
    offers = page.split('id="fiscal-offers"', 1)[1].split("</section>", 1)[0]
    assert "<b>00210</b> MADE-UP HOLDINGS · 2025-06-01 to 2025-06-30" in offers and "00211" not in offers, offers
    assert not jde_settings.load(store).company_values
    page = follow(client, client.post("/jde-files/fiscal/use", data={"company": "00210"}, headers=PAGE))
    assert jde_settings.load(store).company_values == {"00210": {"open_from": "2025-06-01", "open_to": "2025-06-30"}}
    assert "open period is now 2025-06-01 to 2025-06-30" in page and 'id="fiscal-offers"' not in page
    refused = client.post("/jde-files/fiscal/use", data={"company": "00211"}, headers=PAGE)
    assert refused.status_code >= 400


def _pull_csv(key: str, rows: list[list]) -> bytes:
    text = io.StringIO()
    import csv

    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow(made._titles(key))
    writer.writerows([made._csv_cell(cell) for cell in row] for row in rows)
    return text.getvalue().encode("utf-8-sig")


def _upload_csvs(client, named: list[tuple[str, bytes]]):
    answer = client.post("/jde-files/workbook/upload", files=[("file", (name, data)) for name, data in named],
                         headers=PAGE)  # fmt: skip
    token = _token(answer, "workbook")
    return token, client.get(f"/jde-files?workbook={token}").text


def test_several_csv_files_in_one_upload_are_surveyed_a_row_a_file_and_loaded_with_load_all(client, store, truth):
    """Three CSV files of a pull in one upload (the payment terms, the tax areas, the AAIs) are each told by their
    columns and shown as a row of the workbook's table, then loaded by Load all as ``jde import`` loads a folder
    (D-376)."""
    rows = made.pull_rows(truth)
    named = [("F0014_00210_P01.csv", _pull_csv("payment_terms", rows["payment_terms"])),
             ("F4008_00210_P01.csv", _pull_csv("tax_areas", rows["tax_areas"])),
             ("F0012_00210_P01.csv", _pull_csv("aai", rows["aai"])), ("notes.csv", b"Note\r\nnothing\r\n")]  # fmt: skip
    token, page = _upload_csvs(client, named)
    shown = _summary(page)
    assert list(shown) == sorted(name for name, _data in named), shown  # (in the order of their names)
    for name, key in zip([n for n, _d in named], ("payment_terms", "tax_areas", "aai"), strict=False):
        assert import_specs.SPECS[key].title in shown[name] and "Loads" in shown[name], (name, shown[name])
    assert "Not loaded" in shown["notes.csv"] and "Load all: 3 files" in page and not store.jde_terms_table()
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    said = page.split('id="workbook-said"', 1)[1].split("</div></div>", 1)[0]
    assert "Loaded 3 reports of 4 CSV files" in said, said
    assert set(store.jde_terms_table()) == {code for code, *_rest in made.TERMS_TABLE}
    assert len(json.loads(store.get_setting("jde_aais"))) == len(rows["aai"])


def test_two_parts_of_the_open_po_lines_in_one_upload_close_nothing_of_each_others(client, store, truth):
    """The open PO lines in two CSV files of one upload are one load (as ``jde import`` takes a table's parts): an
    order of either part is open after it, none closed by the other part."""
    lines = made.pull_rows(truth)["purchase_orders"]
    orders = sorted({row[0] for row in lines})
    first = [row for row in lines if row[0] == orders[0]]
    rest = [row for row in lines if row[0] != orders[0]]
    token, page = _upload_csvs(client, [("F4311_00210_P01.csv", _pull_csv("purchase_orders", first)),
                                        ("F4311_00210_P02.csv", _pull_csv("purchase_orders", rest))])  # fmt: skip
    assert "Load all: 2 files" in page
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert store.open_po_count() == len(orders) > 1
