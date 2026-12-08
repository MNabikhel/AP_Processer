"""All of JD Edwards' reports in one workbook (ap_coder/web/pages/jde_workbook.py, D-266): the made-up company's
reports queried as the pilot tester's build sheet says (``jde_exports.master_workbook_xlsx``), uploaded at the top of
the JD Edwards files page, each sheet shown with the report it is, then loaded with one click; and each card of the
reports the build sheet added (the G/L lines, the open PO lines, the payment terms, the tax areas)."""

from __future__ import annotations

import html
import io
import json
import re
from pathlib import Path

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
from ap_coder.ops import jde_loads
from ap_coder.web import files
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


def test_load_all_of_the_workbook_as_a_report_writer_displays_it_keeps_what_the_plain_workbook_keeps(tmp_path, truth):
    """The master workbook with every cell text as a report writer displays it ('.00', a PO line '.999', '1.0',
    01/15/2024, pay item '001') and the same workbook as it is today, each uploaded and loaded with Load all into a
    database of its own: every table the same row by row (B-3271)."""
    from tests.erp.test_e1_readiness import COMPANY_ROW, every_row, odd_lines

    lines = odd_lines(truth)
    kept = []
    for display in (False, True):
        store = Store(tmp_path / f"{display}.db")
        client = client_for(store)
        token, _page = _upload(client, made.master_workbook_xlsx(truth, lines, [COMPANY_ROW], display=display))
        page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
        assert f"Loaded 11 sheets of {made.MASTER_FILE}." in page
        kept.append(every_row(store))
    assert kept[0]["po_receipts"] == [] and kept[0]["erp_vouchers"]
    differ = [t for t in kept[0] if kept[1].get(t) != kept[0][t]]
    assert not differ, {t: [r for r in kept[1][t] if r not in kept[0][t]][:2] for t in differ}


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
    # (the G/L lines' two sheets one table, a document's lines in both kept whole: one chunk)
    assert len(files) == 1 and len(store.journal_vouchers()) == len(truth.vouchers)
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
    (``made.DD_TITLES``: "Address Book Number", "Name - Alpha", "Document (Voucher, Invoice, etc.)"...); a field with
    none known keeps the build sheet's title."""
    book = openpyxl.load_workbook(io.BytesIO(workbook))
    for title, key in (("Companies", "companies"), *made.MASTER_SHEETS):
        header = book[title][2 if key == "chart" else 1]  # (the chart's under its title row)
        for cell, (field, title) in zip(header, made.BUILD_SHEET[key], strict=True):
            cell.value = made.DD_TITLES.get(field, title)  # (``made.NO_DD_TITLE``: the build sheet's own title)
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
    assert store.open_po_count() == len({li.order for li in lines}) and "Open purchase orders:" in page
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
    unless the person chooses "The whole pull" (not chosen); the preview says how many it doesn't list. A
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
    assert 'name="pull" value="whole">' in shown and 'name="pull" value="" checked>' in shown  # (not chosen)
    follow(client, client.post("/jde-files/orders/load-table", data={"token": token}, headers=PAGE))
    assert {n: store.purchase_order(f"00123-OP-{n}")["status"] for n in (12345678, 12345679, 12345680)} == {
        12345678: "closed", 12345679: "open", 12345680: "open"}  # fmt: skip
    token, shown = part(12345679)
    assert "1 open order of its companies and order types is not in this file" in shown
    page = follow(client, client.post("/jde-files/orders/load-table", data={"token": token, "pull": "whole"},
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


def test_the_guide_and_the_cards_say_to_load_the_aais_before_the_past_coding_and_link_to_them(client, store):
    """A G/L pull as JD Edwards posts it holds the distribution lines alone (J-90): the AAIs are then the only way to
    tell the tax object without a person naming it. The guide and the past coding card say to load them (card 11)
    first; a past coding load that knows no tax object links to the AAIs' card; and card 11 says a load of the past
    coding takes its PT objects by itself while none is saved (B-3400), not only on a click (B-3419)."""
    from pathlib import Path

    guide = Path(__file__).parents[2].joinpath("docs", "PROTOTYPE.md").read_text(encoding="utf-8")
    assert "load the AAIs (card 11) first" in guide and "the AAIs before the past coding" in guide
    assert "Load the AAIs (card 11) first" in import_specs.SPECS["gl_lines"].more
    lines = ("Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number,"
             "Supplier Name\r\n7811,ZP,00001,2026-09-17,1,1110.6300,184.35,fence posts,20001,RIDGEWAY SUPPLY\r\n"
             "7811,ZP,00001,2026-09-17,2,1000.4110,-184.35,,20001,RIDGEWAY SUPPLY\r\n")  # fmt: skip
    answer = client.post("/jde-files/journal/upload", files={"file": ("gl.csv", lines.encode())}, headers=PAGE)
    page = follow(client, client.post("/jde-files/journal/load", data={"token": _token(answer, "journal")},
                                      headers=PAGE))  # fmt: skip
    link = page.split('id="journal-aai"', 1)[1].split("</p>", 1)[0]
    assert "No tax object is known" in link and 'href="#aai"' in link, link
    rows = [["PTZGST", "00000", "", "2310", "", "GST", "1"]]
    _shown, page = _card(client, "aai", "aai/upload-table", "aai/load-table", _aai_csv(rows), "F0012.csv")
    offers = page.split('id="aai-offers"', 1)[1].split("</section>", 1)[0]
    assert "Nothing is set until you click" not in offers and "a load of the past coding (card 4)" in offers, offers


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


def _periods_loaded(store, periods: dict[str, str]) -> None:
    """Pattern R of the year beginning 2025-04-01 (a period a month) and the companies ``periods`` ({code: its A/P
    current period}), each on pattern R."""
    from ap_coder.core.headers import match_columns

    ends = ["2025-04-30", "2025-05-31", "2025-06-30", "2025-07-31", "2025-08-31", "2025-09-30", "2025-10-31",
            "2025-11-30", "2025-12-31", "2026-01-31", "2026-02-28", *["2026-03-31"] * 3]  # fmt: skip
    head = ["CDDTPN", "CDDFYJ", *(f"CDD{n:02d}J" for n in range(1, 15))]
    table, _left = companies.fiscal_table([dict(zip(head, ["R", "2025-04-01", *ends], strict=True))],
                                          match_columns(head, companies.FISCAL_ALIASES))  # fmt: skip
    store.set_setting(companies.FISCAL_SETTING, json.dumps(table))
    head = ["Company", "Name", "Currency Code - From", "Fiscal Date Pattern", "Date - Fiscal Year Begins",
            "Period Number - Accounts Payable", "Date - Fiscal Year Begins - A/P"]  # fmt: skip
    rows = [dict(zip(head, [code, f"MADE-UP {code}", "CAD", "R", "2025-04-01", period, ""], strict=True))
            for code, period in periods.items()]  # fmt: skip
    table, _left = companies.company_table(rows, match_columns(head, companies.COMPANY_ALIASES))
    store.set_setting(companies.COMPANIES_SETTING, json.dumps(table))


def test_companies_on_the_same_dates_take_their_open_period_with_one_click_each_its_own(client, store):
    """Companies 00401 to 00403 on pattern R, A/P period 3, and 00404 on period 5: card 12 draws one row for the
    three (which companies, folded) and today's row for 00404. The three's click sets each one's own open period
    (D-301, D-416), not Settings' single one, and leaves 00404 offered; a group whose offers changed since the page was
    drawn is refused with nothing changed."""
    _periods_loaded(store, {"401": "3", "402": "3", "403": "3", "404": "5"})
    page = client.get("/jde-files").text
    offers = page.split('id="fiscal-offers"', 1)[1].split("</section>", 1)[0]
    assert offers.count('action="/jde-files/fiscal/use"') == 2, offers
    assert "3 companies</b> · 2025-06-01 to 2025-06-30" in offers and "Use for these 3 companies" in offers
    assert "Which companies" in offers and "<b>00401</b> MADE-UP 401" in offers
    assert "<b>00404</b> MADE-UP 404 · 2025-08-01 to 2025-08-31" in offers and "Use as its open period" in offers
    group = re.search(r'name="group" value="([^"]+)"', offers).group(1)
    posted = {"group": group, "company": ["00401", "00402", "00403"]}
    _periods_loaded(store, {"401": "3", "402": "4", "403": "3", "404": "5"})  # (00402 moved on meanwhile)
    refused = client.post("/jde-files/fiscal/use", data=posted, headers=PAGE)
    assert refused.status_code == 400 and "nothing was changed" in refused.json()["error"]
    assert not jde_settings.load(store).company_values
    _periods_loaded(store, {"401": "3", "402": "3", "403": "3", "404": "5"})
    page = follow(client, client.post("/jde-files/fiscal/use", data=posted, headers=PAGE))
    june = {"open_from": "2025-06-01", "open_to": "2025-06-30"}
    settings = jde_settings.load(store)
    assert settings.company_values == {"00401": june, "00402": june, "00403": june}
    assert (settings.open_from, settings.open_to) == ("", "")
    assert "The open period of 3 companies (00401, 00402, 00403) is now 2025-06-01 to 2025-06-30" in page
    offers = page.split('id="fiscal-offers"', 1)[1].split("</section>", 1)[0]
    assert offers.count('action="/jde-files/fiscal/use"') == 1 and "<b>00404</b>" in offers


def test_with_no_companys_ap_period_one_pick_of_the_patterns_sets_the_open_period_of_every_company(client, store):
    """Pattern R of the year beginning 2025-04-01 loaded and no companies: card 12 offers its periods, each with its
    dates, in one form; period 3 sets Settings' single open period to 2025-06-01 to 2025-06-30, company 00101's own
    (2025-04-01 to 2025-04-30) kept, and says every company without its own is checked against it. Once companies with
    their A/P period are loaded, each is offered its own instead (D-182, D-301, D-419)."""
    _periods_loaded(store, {})
    assert "Or pick one open period for every company on card 12." in jde_loads._periods_said(store)
    april = {"open_from": "2025-04-01", "open_to": "2025-04-30"}
    jde_settings.save(store, jde_settings.JdeSettings(company_values={"00101": april}))
    page = client.get("/jde-files").text
    form = page.split('id="fiscal-pick"', 1)[1].split("</form>", 1)[0]
    assert '<option value="R 2025-04-01 3">' in form and "period 3: 2025-06-01 to 2025-06-30" in form, form
    assert "Use as the open period of every company" in form
    refused = client.post("/jde-files/fiscal/use", data={"period": "R 2025-04-01 13"}, headers=PAGE)
    assert refused.status_code == 400 and "nothing was changed" in refused.json()["error"]
    page = follow(client, client.post("/jde-files/fiscal/use", data={"period": "R 2025-04-01 3"}, headers=PAGE))
    settings = jde_settings.load(store)
    assert (settings.open_from, settings.open_to) == ("2025-06-01", "2025-06-30")
    assert settings.company_values == {"00101": april}
    assert "The open period is now 2025-06-01 to 2025-06-30" in page
    assert "the G/L date check of every company without its own open period now uses it" in page
    assert "1 company keeps its own (00101)" in page
    _periods_loaded(store, {"401": "3"})
    page = client.get("/jde-files").text
    assert 'id="fiscal-pick"' not in page and "<b>00401</b>" in page
    refused = client.post("/jde-files/fiscal/use", data={"period": "R 2025-04-01 3"}, headers=PAGE)
    assert refused.status_code == 400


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


def test_a_supplier_bank_accounts_file_among_the_csv_files_is_said_on_its_row_and_by_load_all_and_never_kept(
    client, store, truth
):
    """A file of JD Edwards' bank accounts (F0030) among a pull's CSV files is told by its column titles alone and
    said so on its row and by Load all, the other reports loaded; it is left out of the upload the page keeps until
    Load all, so nothing of it is kept (AP Coder keeps no supplier bank accounts: D-353). B-3407."""
    import zipfile

    from ap_coder.web import files
    from ap_coder.web.pages import jde_workbook

    rows = made.pull_rows(truth)
    bank = b"AYAN8,AYBKTP,AYTNST,AYCBNK\r\n20001,V,00012-003,9876543210\r\n"
    named = [("F0014_00210_P01.csv", _pull_csv("payment_terms", rows["payment_terms"])), ("F0030_00210.csv", bank)]
    token, page = _upload_csvs(client, named)
    words = ("Nothing of F0030_00210.csv was kept: its name says it is JD Edwards' bank accounts table (F0030), and "
             "AP Coder keeps no supplier bank accounts, not even until a load. Upload the reports without it: python "
             "-m ap_coder jde import FOLDER leaves such a file where it lies, nothing of it read.")  # fmt: skip
    assert words in html.unescape(_summary(page)["F0030_00210.csv"]), _summary(page)
    surveyed = json.loads(store.ephemeral(jde_workbook.KIND, token))
    kept = store.ephemeral(files.UPLOAD_KIND, surveyed["upload"], any_of=True).partition(b"\0")[2]
    assert zipfile.ZipFile(io.BytesIO(kept)).namelist() == ["F0014_00210_P01.csv"]
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    said = html.unescape(page.split('id="workbook-said"', 1)[1].split("</div></div>", 1)[0])
    assert "Loaded 1 report of 2 CSV files" in said and f"Not loaded: {words}" in said, said
    assert set(store.jde_terms_table()) == {code for code, *_rest in made.TERMS_TABLE}


def test_csv_files_load_when_windows_will_not_let_their_temporary_folder_be_deleted(client, store, truth, monkeypatch):
    """Windows refuses to delete a folder while a file in it is held (an antivirus reading the files just unzipped:
    PermissionError, WinError 32): the upload and Load all of CSV files still answer, the reports loaded, the upload
    no longer offered (B-3197)."""
    import tempfile

    real = tempfile.TemporaryDirectory._rmtree

    def held(name, ignore_errors=False, *args, **kwargs):
        if ignore_errors:
            return real(name, ignore_errors, *args, **kwargs)
        raise PermissionError(32, "The process cannot access the file because it is being used by another process")

    monkeypatch.setattr(tempfile.TemporaryDirectory, "_rmtree", staticmethod(held))
    rows = made.pull_rows(truth)
    token, page = _upload_csvs(client, [("F0014_00210_P01.csv", _pull_csv("payment_terms", rows["payment_terms"]))])
    assert "Load all: 1 file" in page, page
    answer = client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)
    assert answer.status_code < 400 and set(store.jde_terms_table()) == {code for code, *_rest in made.TERMS_TABLE}
    assert "workbook-summary" not in client.get(f"/jde-files?workbook={token}").text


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


def test_load_all_and_card_6_say_how_many_orders_they_close_and_ask_before_closing_more_than_they_list(client, store):
    """The workbook's Load all closes the open orders its PO sheets no longer list (D-361), and card 6 does with its
    tick box: a sheet cut short, or filtered to one buyer, closed the company's other open orders with no count before
    and no guard, where `jde import` refuses a pull closing more than it lists (B-3194). The summary says how many
    Load all closes; above that share each asks to be told to close them all the same, the same rule deciding, and
    closes nothing until it is (B-3236)."""
    import html

    titles = made._titles("purchase_orders")

    def book(*orders):
        sheet = openpyxl.Workbook()
        sheet.active.title = "Open PO lines"
        sheet.active.append(titles)
        for order in orders:
            line = {"Order Number": order, "Or Ty": "ZB", "Order Co": "00001", "Supplier Name": "BRAMBLE OFFICE SUPPLY",
                    "Line Number": 1, "Line Description": "TONER CARTRIDGES", "Quantity Ordered": 6,
                    "Unit Cost": 41.35, "Last Status": "220", "Next Status": "400"}  # fmt: skip
            sheet.active.append([line.get(title) for title in titles])
        data = io.BytesIO()
        sheet.save(data)
        return data.getvalue()

    def status():
        return {n: store.purchase_order(f"00001-ZB-{n}")["status"] for n in (71001, 71002, 71003, 71004)}

    token, _page = _upload(client, book(71001, 71002, 71003, 71004))
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert set(status().values()) == {"open"}
    token, page = _upload(client, book(71001))
    page = html.unescape(re.sub(r"\s+", " ", page))
    assert "Load all closes 3 open orders" in page and 'name="close_anyway"' in page, page
    refused = client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)
    assert refused.status_code != 200 or "redirect" not in refused.json(), refused.text
    assert "more than the 1 order" in refused.text and set(status().values()) == {"open"}, refused.text
    follow(client, client.post("/jde-files/workbook/load", data={"token": token, "close_anyway": "1"}, headers=PAGE))
    assert status() == {71001: "open", 71002: "closed", 71003: "closed", 71004: "closed"}
    # within the share (closing no more than it lists): no question asked
    token, _page = _upload(client, book(71001, 71002, 71003, 71004))
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    token, page = _upload(client, book(71001, 71002))
    assert 'name="close_anyway"' not in page
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert status() == {71001: "open", 71002: "open", 71003: "closed", 71004: "closed"}
    # card 6, its tick box ticked: the same rule
    token, _page = _upload(client, book(71001, 71002, 71003, 71004))
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    answer = client.post("/jde-files/orders/upload-table", files={"file": ("open_pos.xlsx", book(71004))},
                         headers=PAGE)  # fmt: skip
    token = _token(answer, "orders")
    shown = html.unescape(client.get(f"/jde-files?orders={token}").text)
    assert "3 open orders of its companies and order types are not in this file" in shown
    assert 'name="close_anyway"' in shown
    refused = client.post("/jde-files/orders/load-table", data={"token": token, "pull": "whole"}, headers=PAGE)
    assert "more than the 1 order" in refused.text and set(status().values()) == {"open"}, refused.text
    follow(client, client.post("/jde-files/orders/load-table", data={"token": token, "pull": "whole",
                                                                      "close_anyway": "1"}, headers=PAGE))  # fmt: skip
    assert status() == {71001: "closed", 71002: "closed", 71003: "closed", 71004: "open"}


def test_a_temporary_folder_windows_would_not_delete_is_removed_when_the_next_upload_starts(
    client, store, truth, monkeypatch, tmp_path
):
    """B-3197 let an upload of CSV files finish when Windows would not delete the temporary folder they were unzipped
    into: the folder stayed, with a company's files in it. AP Coder's own temporary folders, told by their name, left
    from an earlier upload or Load all are deleted when the next one starts; a folder of another program, or one an
    upload may still be using, stays (B-3238)."""
    import os
    import tempfile
    import time

    from ap_coder.web.pages import jde_workbook

    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    real = tempfile.TemporaryDirectory._rmtree

    def held(name, ignore_errors=False, *args, **kwargs):  # (a file still held: the folder stays, said or not)
        if not ignore_errors:
            raise PermissionError(32, "The process cannot access the file because it is being used by another process")

    monkeypatch.setattr(tempfile.TemporaryDirectory, "_rmtree", staticmethod(held))
    rows = made.pull_rows(truth)
    upload = [("F0014_00210_P01.csv", _pull_csv("payment_terms", rows["payment_terms"]))]
    token, _page = _upload_csvs(client, upload)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    left = list(temp.iterdir())
    assert len(left) == 2 and all(p.name.startswith(jde_workbook.TEMP_PREFIX) for p in left), left
    assert any(f.name == "F0014_00210_P01.csv" for p in left for f in p.iterdir())
    other = temp / "someone_elses"
    other.mkdir()
    long_ago = time.time() - 2 * jde_workbook.LEFT_FOR
    for path in [*left, other]:
        os.utime(path, (long_ago, long_ago))
    monkeypatch.setattr(tempfile.TemporaryDirectory, "_rmtree", staticmethod(real))
    _upload_csvs(client, upload)
    assert sorted(p.name for p in temp.iterdir()) == ["someone_elses"]
    # one an upload may still be using (newer than the longest load) stays
    held_now = temp / f"{jde_workbook.TEMP_PREFIX}busy"
    held_now.mkdir()
    _upload_csvs(client, upload)
    assert held_now.exists()


def _rows_kept(store: Store) -> list[list[tuple]]:
    """Each voucher (key, gross, pay items) and each G/L document (G/L date, gross, lines in their order)."""
    with store._conn() as conn:
        return [sorted(tuple(r) for r in conn.execute("SELECT erp_key, ROUND(total, 2), items FROM erp_vouchers")),
                sorted(tuple(r) for r in conn.execute(
                    "SELECT v.document, v.gl_date, ROUND(v.gross, 2), v.counted, (SELECT group_concat(l.account || '|' "
                    "|| ROUND(l.amount, 2) || '|' || l.kind, ';') FROM (SELECT * FROM journal_lines WHERE voucher_id "
                    "= v.id ORDER BY n) l) FROM journal_vouchers v"))]  # fmt: skip


def test_load_all_of_a_documents_rows_in_two_sheets_or_files_keeps_them_as_jde_import_does(truth, tmp_path):
    """The voucher list and the G/L lines dealt alternately into two sheets of a workbook, and into two CSV files of
    one upload (a voucher's pay items and a document's lines in both), loaded with Load all: kept as ``jde import``
    keeps the same rows sorted in one file (B-3272)."""
    import random

    from ap_coder.ops import jde_import

    rows = made.pull_rows(truth)
    whole = Store(tmp_path / "whole.db")
    for key in ("vouchers", "gl_lines"):
        made.write_pull(tmp_path / "sorted", key, rows[key], "00210")
    parts, _unknown = jde_import.discover([str(tmp_path / "sorted")])
    assert jde_import.run(whole, parts, actor="test")["ok"]
    expected = _rows_kept(whole)
    dealt = {}
    for key in ("vouchers", "gl_lines"):
        shuffled = list(rows[key])
        random.Random(4).shuffle(shuffled)
        dealt[key] = (shuffled[0::2], shuffled[1::2])
    book = openpyxl.Workbook()
    book.remove(book.active)
    for key, title in (("vouchers", "Ledger"), ("gl_lines", "GL")):
        for n, part in enumerate(dealt[key], 1):
            sheet = book.create_sheet(f"{title} {n}")
            sheet.append(made._titles(key))
            for row in part:
                sheet.append([made._csv_cell(cell) for cell in row])
    out = io.BytesIO()
    book.save(out)
    named = [(f"{made.PULL_TABLES[key]}_period{n}.csv", _pull_csv(key, part))
             for key in ("vouchers", "gl_lines") for n, part in enumerate(dealt[key], 1)]  # fmt: skip
    for how in ("workbook", "csv"):
        store = Store(tmp_path / f"{how}.db")
        with client_for(store) as client:
            token, _page = _upload(client, out.getvalue()) if how == "workbook" else _upload_csvs(client, named)
            follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
        assert _rows_kept(store) == expected, how


def test_load_all_of_one_g_l_sheet_merges_a_refresh_of_some_lines_by_their_line_number(tmp_path):
    """Load all of a workbook whose one G/L lines sheet is a refresh of one line of a document kept: merged by its
    line number into the document (B-3259), as several sheets and jde import merge it, not kept as a second copy
    (B-3293)."""
    head = ["Document Number", "Doc Type", "Doc Co", "G/L Date", "Line Number", "Account Number", "Amount", "Remark",
            "Supplier Number", "Supplier Name"]  # fmt: skip

    def book(*lines):
        out, wb = io.BytesIO(), openpyxl.Workbook()
        wb.active.title = "GL"
        wb.active.append(head)
        for n, account, amount, remark in lines:
            wb.active.append(["7302", "ZP", "00001", "2026-08-24", str(n), account, amount, remark, "20001",
                              "HARBOUR TARP CO"])  # fmt: skip
        wb.save(out)
        return out.getvalue()

    store = Store(tmp_path / "ap.db")
    with client_for(store) as client:
        for data in (book((1, "1110.6300", "96.40", "grommets"), (2, "1110.6420", "14.10", "cord"),
                          (3, "1000.4110", "-110.50", "")),
                     book((1, "1110.6310", "96.40", "brass grommets"))):  # fmt: skip
            token, _page = _upload(client, data, "gl.xlsx")
            follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    (kept,) = store.journal_vouchers()
    assert kept["balanced"] and [(li["account"], li["remark"]) for li in kept["lines"]] == [
        ("1110.6310", "brass grommets"), ("1110.6420", "cord"), ("1000.4110", "")]  # fmt: skip


def test_card_6_loads_a_file_of_the_lines_changed_since_the_last_pull_merged_by_line_when_chosen(client, store):
    """A refresh of the open PO lines pulled by Date Updated (J-71) holds only the lines changed since: on card 6 it
    took the place of every line of its orders, an order of three left with the one line listed. The card offers the
    choice jde import has: the lines changed since the last pull, merged by line (B-3279), beside the whole pull and
    the default; the form says what each does. A line it marks closed (next status 999) closes alone (B-3295)."""
    titles = ["Order Number", "Or Ty", "Order Co", "Supplier Name", "Line Number", "Line Description",
              "Quantity Ordered", "Unit Cost", "Last Status", "Next Status"]  # fmt: skip

    def upload(*lines):
        book = openpyxl.Workbook()
        book.active.append(titles)
        for n, what, cost, status in lines:
            book.active.append([4417, "OP", "00123", "MADE-UP GRAVEL CO", n, what, 4, cost, "220", status])
        data = io.BytesIO()
        book.save(data)
        token = _token(client.post("/jde-files/orders/upload-table", files={"file": ("pos.xlsx", data.getvalue())},
                                   headers=PAGE), "orders")  # fmt: skip
        return token, client.get(f"/jde-files?orders={token}").text

    def lines():
        return {(li["line_number"], li["description"], li["unit_price"])
                for li in store.purchase_order("00123-OP-4417")["lines"]}  # fmt: skip

    token, _shown = upload((1, "CRUSHED STONE", 61.25, "400"), (2, "PEA GRAVEL", 48.10, "400"),
                           (3, "SAND", 22.75, "400"))  # fmt: skip
    follow(client, client.post("/jde-files/orders/load-table", data={"token": token}, headers=PAGE))
    token, shown = upload((2, "PEA GRAVEL", 52.30, "400"))
    form = shown.split('action="/jde-files/orders/load-table"', 1)[1].split("</form>", 1)[0]
    for value in ("", "changed", "whole"):
        assert f'name="pull" value="{value}"' in form, form
    assert "The lines changed since my last pull" in form and "The whole pull" in form
    follow(client, client.post("/jde-files/orders/load-table", data={"token": token, "pull": "changed"},
                               headers=PAGE))  # fmt: skip
    assert lines() == {(1, "CRUSHED STONE", 61.25), (2, "PEA GRAVEL", 52.30), (3, "SAND", 22.75)}
    token, _shown = upload((3, "SAND", 22.75, "999"))
    follow(client, client.post("/jde-files/orders/load-table", data={"token": token, "pull": "changed"},
                               headers=PAGE))  # fmt: skip
    assert lines() == {(1, "CRUSHED STONE", 61.25), (2, "PEA GRAVEL", 52.30)}
    assert store.purchase_order("00123-OP-4417")["status"] == "open"


def test_card_6_counts_the_lines_marked_closed_that_the_lines_changed_since_the_last_pull_close(client, store):
    """A refresh of the open PO lines holding one line changed and two lines marked closed (next status 999) of an
    order with a line still open: the card's preview counted one line to load and its Load button said 1 line, though
    with The lines changed since my last pull chosen the load applies all three, closing two. The preview and the
    button now count the lines marked closed that such a load closes, and the load does what they say (B-3319)."""
    titles = ["Order Number", "Or Ty", "Order Co", "Supplier Name", "Line Number", "Line Description",
              "Quantity Ordered", "Unit Cost", "Last Status", "Next Status"]  # fmt: skip

    def upload(*lines):
        book = openpyxl.Workbook()
        book.active.append(titles)
        for n, what, cost, status in lines:
            book.active.append([5520, "ZB", "00001", "MADE-UP LUMBER CO", n, what, 3, cost, "220", status])
        data = io.BytesIO()
        book.save(data)
        token = _token(client.post("/jde-files/orders/upload-table", files={"file": ("pos.xlsx", data.getvalue())},
                                   headers=PAGE), "orders")  # fmt: skip
        return token, client.get(f"/jde-files?orders={token}").text

    token, _shown = upload((1, "CEDAR BOARDS", 84.40, "400"), (2, "DECK SCREWS", 19.65, "400"),
                           (3, "JOIST HANGERS", 7.15, "400"))  # fmt: skip
    follow(client, client.post("/jde-files/orders/load-table", data={"token": token}, headers=PAGE))
    token, shown = upload((1, "CEDAR BOARDS", 88.90, "400"), (2, "DECK SCREWS", 19.65, "999"),
                          (3, "JOIST HANGERS", 7.15, "999"))  # fmt: skip
    summary = shown.split('id="orders-summary"', 1)[1].split("</section>", 1)[0]
    assert "1 open line of 1 order to load" in summary, summary
    assert "2 lines marked closed or cancelled" in summary, summary
    button = summary.split('data-load="orders"', 1)[1].split("</button>", 1)[0]
    assert "Load 1 line of 1 order" in button and "close 2 lines marked closed" in button, button
    page = follow(client, client.post("/jde-files/orders/load-table", data={"token": token, "pull": "changed"},
                                      headers=PAGE))  # fmt: skip
    assert "1 changed, 2 closed" in page, page
    assert {(li["line_number"], li["unit_price"]) for li in store.purchase_order("00001-ZB-5520")["lines"]} == {
        (1, 88.90)
    }


def test_the_chart_and_units_cards_say_csv_files_by_load_all_are_merged_as_jde_import_merges_them(client, store, truth):
    """The chart and business units cards said a file loaded "on this card or by Load all" replaces the accounts (or
    units) of the companies it has, though CSV files loaded by Load all are loaded as ``jde import`` loads a folder
    (D-376): merged by account and by code, none removed. A part of the chart loaded that way keeps every account
    the whole one loaded. B-3411."""
    rows = made.pull_rows(truth)
    named = [
        ("F0901_00210_P01.csv", _pull_csv("chart", rows["chart"])),
        ("F0006_00210_P01.csv", _pull_csv("units", rows["units"])),
    ]
    token, _page = _upload_csvs(client, named)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    whole = store.chart_accounts()
    assert whole
    token, _page = _upload_csvs(client, [("F0901_00210_P01.csv", _pull_csv("chart", rows["chart"][:10]))])
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert len(store.chart_accounts()) == len(whole)  # (merged by account: none removed)
    page = html.unescape(client.get("/jde-files").text)
    holds = page.split("What the chart holds", 1)[1].split('id="chart-tally"', 1)[0]
    units = page.split('id="units"', 1)[1].split("</section>", 1)[0]
    for said in (holds, units, import_specs.CHART.more, import_specs.UNITS.more):
        assert "on this card or by Load all replaces" not in said, said
        assert "CSV files loaded by Load all" in said, said


def _terms_csv(codes: range) -> bytes:
    return _csv(made._titles("payment_terms")[:5], [[f"T{n:02d}", f"Net {n}", "0", "0", str(n)] for n in codes])


def _terms_sheet(codes: range) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Terms"
    sheet.append(made._titles("payment_terms")[:5])
    for n in codes:
        sheet.append([f"T{n:02d}", f"Net {n}", 0, 0, n])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_a_set_up_card_or_load_all_never_replaces_most_of_its_table_by_a_short_file_unasked(client, store):
    """A card of the payment terms, tax areas, companies, AAIs or fiscal date patterns replaces the table loaded: a
    file of the few rows changed since the last pull took the place of all of them, silently. Its preview now says
    that a file of under half the rows loaded would take their place, with both counts, and its load is refused unless
    Replace them all the same is ticked; Load all refuses such a sheet and says how to go on (J-95, B-3414)."""
    _card(client, "terms", "terms/upload-table", "terms/load-table", _terms_csv(range(1, 21)), "F0014.csv")
    assert len(store.jde_terms_table()) == 20
    token = _token(client.post("/jde-files/terms/upload-table", files={"file": ("F0014.csv", _terms_csv(range(1, 4)))},
                               headers=PAGE), "terms")  # fmt: skip
    shown = client.get(f"/jde-files?terms={token}").text
    short = "This file lists 3 terms codes, fewer than half of the 20 loaded now"
    assert short in html.unescape(shown) and 'name="replace_anyway"' in shown
    refused = client.post("/jde-files/terms/load-table", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and short in refused.json()["error"], refused.text
    assert "tick Replace them all the same" in refused.json()["error"] and len(store.jde_terms_table()) == 20
    token, _page = _upload(client, _terms_sheet(range(1, 4)), "terms.xlsx")
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert short in html.unescape(page) and "load this sheet on its own card" in page
    assert len(store.jde_terms_table()) == 20
    token = _token(client.post("/jde-files/terms/upload-table", files={"file": ("F0014.csv", _terms_csv(range(1, 4)))},
                               headers=PAGE), "terms")  # fmt: skip
    page = follow(client, client.post("/jde-files/terms/load-table", data={"token": token, "replace_anyway": "1"},
                                      headers=PAGE))  # fmt: skip
    assert "Payment terms: 3 terms codes loaded" in page and sorted(store.jde_terms_table()) == ["T01", "T02", "T03"]


def test_a_card_or_load_all_meeting_a_database_busy_past_the_wait_says_so_plainly_and_changes_nothing(
        client, store, monkeypatch):  # fmt: skip
    """Another program holding the database's write lock past the wait: a card's load answers in plain words that
    nothing was saved (never a 500), and Load all says that sheet was not loaded and goes on; the table loaded is as
    it was (B-3417)."""
    import sqlite3

    from ap_coder.web import errors
    from ap_coder.web.pages import jde_workbook

    _card(client, "terms", "terms/upload-table", "terms/load-table", _terms_csv(range(1, 5)), "F0014.csv")
    before = store.jde_terms_table()
    token = _token(client.post("/jde-files/terms/upload-table", files={"file": ("F0014.csv", _terms_csv(range(3, 7)))},
                               headers=PAGE), "terms")  # fmt: skip
    book, _page = _upload(client, _terms_sheet(range(3, 7)), "terms.xlsx")
    holder = sqlite3.connect(store.path, check_same_thread=False)
    connect, load_sheet = sqlite3.connect, jde_workbook._load_sheet
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))

    def another_program_writes(*args, **kwargs):  # (while Load all loads a sheet: the lock held past the wait)
        holder.execute("BEGIN IMMEDIATE")
        try:
            return load_sheet(*args, **kwargs)
        finally:
            holder.rollback()

    monkeypatch.setattr(jde_workbook, "_load_sheet", another_program_writes)
    try:
        holder.execute("BEGIN IMMEDIATE")
        answer = client.post("/jde-files/terms/load-table", data={"token": token}, headers=PAGE)
        holder.rollback()
        loaded = client.post("/jde-files/workbook/load", data={"token": book}, headers=PAGE)
    finally:
        holder.close()
    assert answer.status_code == 503 and answer.json()["error"] == errors.LOCKED, answer.text
    assert loaded.status_code == 200, loaded.text
    page = follow(client, loaded)
    assert jde_workbook.BUSY_SHEET in html.unescape(page) and "database is locked" not in page
    assert store.jde_terms_table() == before


def test_load_all_says_a_sheet_refused_in_its_readers_own_words_not_loaded_once(client, monkeypatch):
    """A sheet its reader refuses in words that begin "Not loaded: " (the past coding with no voucher, a chart cut
    short) was said by Load all as "…: not loaded. Not loaded: …"; it is said once, as ``jde import`` says it
    (B-3518)."""
    from ap_coder.web.pages import jde_workbook

    book, _page = _upload(client, _terms_sheet(range(3, 7)), "terms.xlsx")

    def refused(*args, **kwargs):
        raise ValueError("Not loaded: No voucher could be read from this file.")

    monkeypatch.setattr(jde_workbook, "_load_sheet", refused)
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": book}, headers=PAGE)))
    assert "): not loaded. No voucher could be read from this file." in page and "Not loaded: " not in page, page


def test_load_all_says_g_l_lines_in_two_sheets_none_of_which_can_be_read_not_loaded_once(client, workbook):
    """The G/L lines in two sheets (a half-year each, as the build sheet has them) are one table loaded by ``jde
    import`` (``_load_together``); none of their rows read, Load all said "…: not loaded. journal: not loaded. No
    voucher …", the command's own table name and "not loaded" again. Said once, as one sheet of them is (B-3521)."""
    book = openpyxl.load_workbook(io.BytesIO(_sheet_of(workbook, "GL lines H1", "GL lines H2")))
    for sheet in book.worksheets:
        at = [cell.value for cell in sheet[1]].index("Amount")
        for row in sheet.iter_rows(min_row=2):
            row[at].value = "n/a"
    data = io.BytesIO()
    book.save(data)
    token, _page = _upload(client, data.getvalue(), "gl.xlsx")
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    said = "GL lines H1, GL lines H2 (Past invoice coding (G/L lines)): not loaded. No voucher could be read"
    assert said in page and "journal: not loaded" not in page, page


def test_a_workbook_with_a_sheet_of_bank_accounts_is_refused_whole_and_nothing_of_it_kept(client, store, workbook):
    """B-3428: a workbook's sheet of JD Edwards' bank accounts was kept with the workbook until Load all (D-353)."""

    book = openpyxl.load_workbook(io.BytesIO(workbook))
    banks = book.create_sheet("Bank accounts")
    for row in (["Address Number", "Alpha Name", "Bank Transit Number", "Bank Account Number"],
                ["10023", "Made-up Supply", "00417-221", "40817226"]):  # fmt: skip
        banks.append(row)
    data = io.BytesIO()
    book.save(data)
    answer = client.post("/jde-files/workbook/upload", files={"file": ("pull.xlsx", data.getvalue())}, headers=PAGE)
    assert answer.status_code == 400 and answer.json()["error"] == (
        "Nothing of pull.xlsx was kept: its columns Bank Transit Number and Bank Account Number on its sheet Bank "
        "accounts hold supplier bank accounts, and AP Coder keeps no supplier bank accounts, not even until a load. "
        + files.BANK_COLUMNS_TODO)  # fmt: skip
    kept = b"".join(path.read_bytes() for path in Path(store.path).parent.glob(Path(store.path).name + "*"))
    assert b"40817226" not in kept and store.master_vendor_count() == 0  # (the database, its log beside it)


def test_only_the_reports_files_among_the_csv_files_are_kept_never_one_of_no_report_nor_a_bank_file(
    client, store, truth
):
    """B-3431: the upload kept zipped every CSV file but the bank files told by their titles, a file of no report
    with an account number in it too, until Load all; now only the files that are a part of a report are kept, and
    Load all still says why each other one was not loaded."""
    import tempfile

    from ap_coder.ops import jde_import

    rows = made.pull_rows(truth)
    named = [("F0014_00210_P01.csv", _pull_csv("payment_terms", rows["payment_terms"])),
             ("notes.csv", b"Ref,Memo\r\n1,pay to account 40817226\r\n"),
             ("F0030_00210.csv", b"Address Number,Bank Account Number,Control Digit,Bank Type\r\n"
                                 b"20001,52190334,4,V\r\n")]  # fmt: skip
    token, page = _upload_csvs(client, named)
    shown = _summary(page)
    assert "Not loaded" in shown["notes.csv"] and "AP Coder keeps no supplier bank accounts" in html.unescape(
        shown["F0030_00210.csv"])  # fmt: skip
    kept = b"".join(path.read_bytes() for path in Path(store.path).parent.glob(Path(store.path).name + "*"))
    assert b"40817226" not in kept and b"52190334" not in kept  # (the database, its log beside it)
    temp = [p for p in Path(tempfile.gettempdir()).glob(jde_import.PAGE_TEMP + "*/*") if p.is_file()]
    assert not [p for p in temp if b"40817226" in p.read_bytes() or b"52190334" in p.read_bytes()]
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    said = html.unescape(page.split('id="workbook-said"', 1)[1].split("</div></div>", 1)[0])
    assert "Loaded 1 report of 3 CSV files" in said and "Not loaded: notes.csv: " in said, said
    assert f"Not loaded: {files.bank_refusal('F0030_00210.csv', b'')}" in said, said  # (B-3442)


def test_a_workbook_named_for_the_bank_table_is_refused_by_its_name_and_not_kept(client, store, workbook):
    """B-3431: a workbook whose name says it is JD Edwards' bank accounts (F0030) is never kept, whatever its sheets."""

    answer = client.post("/jde-files/workbook/upload", files={"file": ("f0030_00210.xlsx", workbook)}, headers=PAGE)
    assert answer.status_code == 400 and answer.json()["error"] == files.bank_refusal("f0030_00210.xlsx", b"")


def test_load_all_meeting_a_database_busy_after_a_sheets_rows_were_saved_never_says_it_was_not_loaded(
        client, store, monkeypatch):  # fmt: skip
    """Another program taking the database's write lock once a sheet's rows were saved, before its event (a set-up
    table's) or the order its dates showed (the supplier ledger's) was kept, made Load all say that sheet was not
    loaded and nothing of it kept, though its rows were saved. A set-up table's rows, event and dates are now one
    write, and a sheet whose rows were saved is said as loaded, with what was not kept (B-3440)."""
    import sqlite3

    from ap_coder.ops import jde_dates, jde_loads

    ledger = [
        ["00001", "ZP", "7801", "001", "0", "20001", "RIDGEWAY SUPPLY", "RW-7801", "318.75", "17/11/2026", ""],
        ["00001", "ZP", "7802", "001", "0", "20001", "RIDGEWAY SUPPLY", "RW-7802", "64.20", "25/11/2026", ""],
    ]
    head = "RPKCO,RPDCT,RPDOC,RPSFX,RPSFXE,RPAN8,RPALPH,RPVINV,RPAG,RPDGJ,RPVOD".split(",")
    book = made._book([("Terms", made._titles("payment_terms")[:5], [["T07", "Net 23", 0, 0, 23]], None),
                       ("Ledger", head, ledger, None)])  # fmt: skip
    token, _page = _upload(client, book, "refresh.xlsx")
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))
    holder = connect(store.path, timeout=0, check_same_thread=False)
    taken = []

    def taking_the_lock(owner, name, when=lambda *a, **k: True):
        original = getattr(owner, name)

        def another_program_writes(*args, **kwargs):
            took = False
            if when(*args, **kwargs):
                try:
                    holder.execute("BEGIN IMMEDIATE")
                    took = True
                    taken.append(name)
                except sqlite3.OperationalError:  # (the load's own write holds it)
                    pass
            try:
                return original(*args, **kwargs)
            finally:
                if took:
                    holder.rollback()

        monkeypatch.setattr(owner, name, another_program_writes)

    taking_the_lock(Store, "log_event", lambda self, action, **k: action == jde_loads.TABLE_EVENT)
    taking_the_lock(jde_dates, "keep")
    try:
        loaded = client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)
    finally:
        holder.close()
    page = html.unescape(follow(client, loaded))
    assert taken == ["keep"], taken  # (the terms: its rows and event one write; the ledger's dates after its rows)
    assert "Loaded 2 sheets of refresh.xlsx." in page and "): not loaded" not in page, page
    assert jde_loads.DATES_NOT_KEPT in page and "database is locked" not in page
    assert store.jde_terms_table()["T07"]["net_days"] == 23 and store.erp_register_count() == 2


def test_load_all_counts_g_l_documents_that_say_the_same_once_each_as_jde_import_does(tmp_path):
    """G/L documents that say the same (type, company, G/L date, supplier and lines) in two sheets of a workbook and
    in a second workbook loaded later: each document is counted once, as `jde import` counts the same rows in any
    chunks, not one of each set (B-3507)."""
    import csv

    from ap_coder.ops import jde_import

    head = ["Document Number", "Doc Type", "Doc Co", "G/L Date", "Line Number", "Account Number", "Amount",
            "Supplier Number", "Supplier Name"]  # fmt: skip

    def rows(*numbers):
        return [
            [str(n), "ZP", "00001", "2026-08-27", str(line), account, amount, "20001", "HARBOUR TARP CO"]
            for n in numbers
            for line, account, amount in ((1, "1110.6300", "57.35"), (2, "1000.4110", "-57.35"))
        ]

    def book(*sheets):
        out, wb = io.BytesIO(), openpyxl.Workbook()
        wb.remove(wb.active)
        for n, sheet in enumerate(sheets, 1):
            ws = wb.create_sheet(f"GL {n}")
            for row in [head, *sheet]:
                ws.append(row)
        wb.save(out)
        return out.getvalue()

    store = Store(tmp_path / "ap.db")
    with client_for(store) as client:
        for data in (book(rows(7311, 7313), rows(7312)), book(rows(7314))):
            token, _page = _upload(client, data, "gl.xlsx")
            follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    pulled = Store(tmp_path / "pull.db")
    (tmp_path / "pull").mkdir()
    with (tmp_path / "pull" / "F0911_00001.csv").open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\r\n").writerows([head, *rows(7311, 7312, 7313, 7314)])
    parts, _unknown = jde_import.discover([str(tmp_path / "pull")])
    assert jde_import.run(pulled, parts, actor="test", chunk_rows=2)["ok"]
    assert store.journal_voucher_count() == pulled.journal_voucher_count() == 4


def test_load_all_says_once_that_a_printed_journal_and_the_g_l_lines_of_the_same_months_count_twice(tmp_path):
    """The printed Transaction Journal loaded, then Load all of a workbook of the G/L lines of the same months (JD
    Edwards' automatic entries left out, J-90), in one sheet or two: each voucher was counted twice with nothing
    said. Load all says it once (B-3520)."""
    from ap_coder.ops import journal_cmd
    from tests.core.test_journal_store import _gl_posted, _printed_whole

    head, *rows = [line.split(",") for line in _gl_posted().decode().splitlines()]
    for sheets in ([rows], [rows[:1], rows[1:]]):
        store = Store(tmp_path / f"{len(sheets)}.db")
        store.save_journal_objects(trade=["4110"], tax=["4220"])  # (as JD Edwards' AAIs name them)
        assert journal_cmd.load(store, _printed_whole(), "R09321_sept.csv")[0] == journal_cmd.DONE
        out, wb = io.BytesIO(), openpyxl.Workbook()
        wb.remove(wb.active)
        for n, sheet in enumerate(sheets, 1):
            ws = wb.create_sheet(f"GL {n}")
            for row in [head, *sheet]:
                ws.append(row)
        wb.save(out)
        with client_for(store) as client:
            token, _page = _upload(client, out.getvalue(), "gl.xlsx")
            page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
        said = journal_cmd.TWICE.format(vouchers="2 vouchers", are="are", files="journal 1, R09321_sept.csv", ids=1)
        assert html.unescape(page).count(said) == 2, len(sheets)  # (said by the load, and above the journals listed)


def _set_up_rows() -> dict[str, list[dict]]:
    """Four made-up rows of each set-up table, by its build sheet's fields: (report, the card's name, its file)."""
    ends = [f"2026-{m:02d}-28" for m in range(1, 13)]
    return {
        "payment_terms": [{"PNPTC": code, "PNPTD": f"Net {n}", "PNDCP": 0, "PNDCD": 0, "PNNDTP": n}
                          for code, n in (("IM", 0), ("Z15", 15), ("Z30", 30), ("Z45", 45))],
        "tax_areas": [{"TATXA1": area, "TATAXA": f"Made-up {area}", "TATA1": 9001, "TATXR1": rate,
                       "TAEFTJ": "2016-07-01", "TAEFDJ": "2040-12-31"}
                      for area, rate in (("ZGST", 5), ("ZONH", 13), ("ZNBH", 15), ("ZNSH", 15))],
        "companies": [{"CCCO": f"0000{n}", "CCNAME": f"Made-up Company {n}", "CCCRCD": "CAD", "ALCTR": "CA",
                       "CCDTPN": "R", "CCDFYJ": "2026-01-01"} for n in range(1, 5)],
        "aai": [{"KGITEM": "PC", "KGCO": f"0000{n}", "KGOBJ": "2110", "KGDL01": "Trade payable", "KGSEQN": n}
                for n in range(1, 5)],
        "fiscal": [{"CDDTPN": pattern, "CDDFYJ": "2026-01-01", **{f"CDD{m:02d}J": day for m, day in
                                                                   enumerate(ends, 1)}} for pattern in "RFGH"],
    }  # fmt: skip


def _set_up_sheet(key: str, rows: list[list]) -> bytes:
    book = openpyxl.Workbook()
    book.active.title = key
    book.active.append(made._titles(key))
    for row in rows:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_load_all_of_csv_files_merges_a_set_up_table_by_key_and_of_a_workbook_takes_it_whole(client, store):
    """The guides said each set-up table's card "and Load all" take a file as the whole table. True of a card and of
    Load all of a workbook: a sheet of one row of the four loaded is refused as short. Load all of a pull's CSV files
    loads as ``jde import``'s default does: that one row merged by the table's key, the other three kept. The guides
    now say so (B-3525)."""
    from pathlib import Path

    from ap_coder.ops import jde_loads
    from ap_coder.ops.jde_import import WHOLE_CARDS

    for key, records in _set_up_rows().items():
        card, rows = WHOLE_CARDS[key], made._rows_of(key, records)
        name = f"{made.PULL_TABLES[key]}_00001_P01.csv"
        _card(client, card, f"{card}/upload-table", f"{card}/load-table", _pull_csv(key, rows), name)
        assert len(jde_loads.kept_table(store, card)) == 4, key
        token, _page = _upload_csvs(client, [(name, _pull_csv(key, rows[:1]))])
        follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
        assert len(jde_loads.kept_table(store, card)) == 4, key  # (merged by key: none removed)
        token, _page = _upload(client, _set_up_sheet(key, rows[:1]), f"{key}.xlsx")
        page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
        assert "fewer than half of the 4 loaded now" in html.unescape(page), (key, page)
        assert len(jde_loads.kept_table(store, card)) == 4, key
        token = _token(client.post(f"/jde-files/{card}/upload-table", files={"file": (name, _pull_csv(key, rows[:1]))},
                                   headers=PAGE), card)  # fmt: skip
        refused = client.post(f"/jde-files/{card}/load-table", data={"token": token}, headers=PAGE)
        assert refused.status_code == 400 and "fewer than half" in refused.json()["error"], (key, refused.text)
    docs = Path(__file__).parents[2] / "docs"
    guide = re.sub(r"\s+", " ", (docs / "PROTOTYPE.md").read_text(encoding="utf-8"))
    reference = re.sub(r"\s+", " ", (docs / "JDE_E1.md").read_text(encoding="utf-8"))
    for words in (guide, reference):
        assert "and Load all, take a file as the whole table" not in words
        assert "their cards and Load all take a file as the whole table" not in words
        assert "Load all of a pull's CSV files merges them by key" in words


def test_load_all_with_a_sheet_or_file_not_loaded_never_says_every_file_is_loaded(client, store, truth, workbook):
    """Every card loaded, Load all's box said "Every file is loaded." in green under its own head saying a sheet could
    not be loaded. Now a Load all that left one out says which, where it says why (opened), in a warning's colours;
    one that loaded everything still says every file is loaded (B-3527)."""

    def box(page: str) -> str:
        return html.unescape(page.split('id="workbook-said"', 1)[0].rsplit("<div", 1)[1] + page.split(
            'id="workbook-said"', 1)[1].split("</details>", 1)[0])  # fmt: skip

    token, _page = _upload(client, workbook)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    terms = made._rows_of("payment_terms", _set_up_rows()["payment_terms"])
    _card(client, "terms", "terms/upload-table", "terms/load-table", _pull_csv("payment_terms", terms), "F0014.csv")
    for rows, left in ((terms[:1], "payment_terms: not loaded (why is said below)."), (terms, "")):
        token, _page = _upload(client, _set_up_sheet("payment_terms", rows), "terms.xlsx")
        said = box(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
        if left:
            assert "1 sheet could not be loaded" in said and "Every file is loaded" not in said, said
            assert left in said and "flash warn" in said and "flash ok" not in said and "<details class" in said
            assert "imp-more" in said and " open>" in said, said
        else:
            assert "Every file is loaded." in said and "flash ok" in said and "not loaded (why" not in said, said
    unread = ("F0008_00001_P01.csv", _pull_csv("fiscal", [["Z", "n/a", *["n/a"] * 14]]))  # (no date of it reads)
    for named, left in ((unread, "F0008_00001_P01.csv: not loaded (why is said below)."),
                        (("F0014_00001_P01.csv", _pull_csv("payment_terms", terms)), "")):  # fmt: skip
        token, _page = _upload_csvs(client, [named])
        said = box(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
        if left:
            assert "1 report could not be loaded" in said and "Every file is loaded" not in said, said
            assert left in said and "flash warn" in said and "flash ok" not in said, said
        else:
            assert "Every file is loaded." in said and "flash ok" in said and "not loaded (why" not in said, said


def test_load_all_of_csv_files_with_a_file_of_no_report_never_says_every_file_is_loaded(client, store, workbook):
    """Every card loaded, Load all of CSV files with a file that is none of the reports beside one that loads said
    "Not loaded: notes.csv: ..." under "Every file is loaded." in green. It names that file as not loaded too, in a
    warning's colours (B-3533)."""

    def box(page: str) -> str:
        return html.unescape(page.split('id="workbook-said"', 1)[0].rsplit("<div", 1)[1] + page.split(
            'id="workbook-said"', 1)[1].split("</details>", 1)[0])  # fmt: skip

    token, _page = _upload(client, workbook)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    terms = _pull_csv("payment_terms", made._rows_of("payment_terms", _set_up_rows()["payment_terms"]))
    token, _page = _upload_csvs(client, [("F0014_00001_P01.csv", terms), ("notes.csv", b"Made up,Notes\r\n1,2\r\n")])
    said = box(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    assert "Not loaded: notes.csv" in said and "Every file is loaded" not in said, said
    assert "notes.csv: not loaded (why is said below)." in said and "flash warn" in said, said
    token, _page = _upload_csvs(client, [("F0014_00001_P01.csv", terms)])
    said = box(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    assert "Every file is loaded." in said and "flash ok" in said, said


def test_load_all_of_a_workbook_names_a_report_sheet_its_preview_refused(client, store, workbook):
    """Every card loaded, Load all of a workbook whose tax areas sheet lacks its Tax Rate/Area column (refused by the
    preview) beside a payment terms sheet that loads said "Loaded 1 sheet of book.xlsx. Every file is loaded." in
    green, naming the tax areas sheet nowhere; the same files as CSV gave a warning naming it. The refused sheet is now
    counted as not loaded and named with the preview's reason, in a warning's colours. A sheet of no report is left
    out as before, said by the preview alone (B-3643)."""
    from ap_coder.ops import jde_loads
    from ap_coder.ops.jde_import import WHOLE_CARDS

    def box(page: str) -> str:
        return html.unescape(page.split('id="workbook-said"', 1)[0].rsplit("<div", 1)[1] + page.split(
            'id="workbook-said"', 1)[1].split("</details>", 1)[0])  # fmt: skip

    def book(*sheets: tuple[str, list[str], list[list]]) -> bytes:
        made_book = openpyxl.Workbook()
        made_book.remove(made_book.active)
        for title, titles, rows in sheets:
            sheet = made_book.create_sheet(title)
            sheet.append(titles)
            for row in rows:
                sheet.append(row)
        out = io.BytesIO()
        made_book.save(out)
        return out.getvalue()

    token, _page = _upload(client, workbook)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    areas_before = len(jde_loads.kept_table(store, WHOLE_CARDS["tax_areas"]))
    terms_titles = made._titles("payment_terms")
    terms = made._rows_of("payment_terms", _set_up_rows()["payment_terms"])
    titles = made._titles("tax_areas")
    cut = titles.index("Tax Rate/Area")
    areas = [row[:cut] + row[cut + 1 :] for row in made._rows_of("tax_areas", _set_up_rows()["tax_areas"])]
    upload = book(("Terms now", terms_titles, terms), ("Areas now", titles[:cut] + titles[cut + 1 :], areas))
    token, page = _upload(client, upload, "book.xlsx")
    assert "Tax Rate/Area" in html.unescape(page)
    said = box(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    assert "Every file is loaded" not in said and "flash warn" in said and "flash ok" not in said, said
    assert "Loaded 1 sheet of book.xlsx; 1 sheet could not be loaded (each says why below)." in said, said
    assert "Areas now: not loaded (why is said below)." in said, said
    assert said.count("Areas now (Tax areas): Not loaded: this file has no “Tax Rate/Area”") == 1, said
    assert len(jde_loads.kept_table(store, WHOLE_CARDS["tax_areas"])) == areas_before
    notes = ("Notes", ["Made up", "Notes"], [["1", "2"]])  # (no report: said by the preview alone, as before)
    token, _page = _upload(client, book(("Terms now", terms_titles, terms), notes), "book.xlsx")
    said = box(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    assert "Loaded 1 sheet of book.xlsx.<" in said and "Every file is loaded." in said and "flash ok" in said, said
    assert "Notes" not in said, said


def test_load_all_of_csv_files_says_two_refusals_in_the_pages_words_not_the_commands(client, store, truth,
                                                                                    monkeypatch):  # fmt: skip
    """Load all of a pull's CSV files said two refusals as ``jde import`` says them: open PO lines without their line
    numbers for orders kept with them, "... or load the whole pull with --mode replace ...", and the database busy
    part way, "Run the command again in a minute." (and of the order its dates showed, "Run the same command again in
    a minute to keep it."). Each now says what a person can do on the page; the command line's words are as they were
    (B-3529)."""
    import sqlite3

    from ap_coder.ops import jde_import, jde_loads

    rows = made.pull_rows(truth)["purchase_orders"]
    at = made._titles("purchase_orders").index("Line Number")
    token, _page = _upload_csvs(client, [("F4311_00001_P01.csv", _pull_csv("purchase_orders", rows))])
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    unnumbered = [[*row[:at], None, *row[at + 1 :]] for row in rows]
    token, _page = _upload_csvs(client, [("F4311_00001_P01.csv", _pull_csv("purchase_orders", unnumbered))])
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    said = page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0]
    assert "Nothing of the open PO lines was loaded." in said and "--mode replace" not in said, said
    assert "--yes" not in said and "on card 6 as The whole pull" in said, said
    assert "--mode replace" in jde_loads.UNNUMBERED_COMMAND  # (the command line's own words)

    monkeypatch.setattr(jde_import, "_dates_kept", lambda *a: False)  # (the order its dates showed: busy, not kept)
    receipts = _pull_csv("receivers", made.pull_rows(truth)["receivers"])
    token, _page = _upload_csvs(client, [("F43121_00001_P01.csv", receipts)])
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    said = page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0]
    assert "Load it again in a minute to keep it." in said and "command" not in said, said
    monkeypatch.undo()

    holder = sqlite3.connect(store.path, check_same_thread=False)
    connect, load_table = sqlite3.connect, jde_loads.load_table
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))

    def another_program_writes(*args, **kwargs):  # (while the terms load: the lock held past the wait)
        holder.execute("BEGIN IMMEDIATE")
        try:
            return load_table(*args, **kwargs)
        finally:
            holder.rollback()

    monkeypatch.setattr(jde_loads, "load_table", another_program_writes)
    terms = made._rows_of("payment_terms", _set_up_rows()["payment_terms"])
    token, _page = _upload_csvs(client, [("F0014_00001_P01.csv", _pull_csv("payment_terms", terms))])
    try:
        page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token},
                                                        headers=PAGE)))  # fmt: skip
    finally:
        holder.close()
    said = page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0]
    assert "The database was busy" in said and "Load the files again in a minute." in said, said
    assert "command" not in said and "Run the command again in a minute." in jde_import.BUSY, said


def test_load_all_of_g_l_lines_in_two_sheets_with_the_database_busy_says_it_in_the_pages_words(
    client, store, workbook, monkeypatch
):
    """The G/L lines in two sheets are one table loaded by ``jde import`` (``_load_together``): with another program
    holding the database past the wait as they load, Load all says the two sheets not loaded once, in the page's
    words ("Load the workbook again in a minute."), never the command's, and nothing of them is kept; loaded again,
    they load whole (B-3529's words, on the two sheets' path)."""
    import sqlite3

    from ap_coder.ops import jde_import, journal_cmd

    data = _sheet_of(workbook, "GL lines H1", "GL lines H2")
    holder = sqlite3.connect(store.path, check_same_thread=False)
    connect, load = sqlite3.connect, journal_cmd.load
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))

    def another_program_writes(*args, **kwargs):  # (while the G/L lines load: the lock held past the wait)
        holder.execute("BEGIN IMMEDIATE")
        try:
            return load(*args, **kwargs)
        finally:
            holder.rollback()

    monkeypatch.setattr(journal_cmd, "load", another_program_writes)
    token, _page = _upload(client, data, "gl.xlsx")
    try:
        page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token},
                                                        headers=PAGE)))  # fmt: skip
    finally:
        holder.close()
    said = page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0]
    assert "Loaded 0 sheets of gl.xlsx; 2 sheets could not be loaded" in said, said
    assert said.count("not loaded") == 2 and "GL lines H1, GL lines H2: not loaded (why is said below)." in said
    assert ("GL lines H1, GL lines H2 (Past invoice coding (G/L lines)): not loaded. The database was busy" in said
            and said.endswith("Load the workbook again in a minute.</li></ul>"))  # fmt: skip
    assert "command" not in said and "Run the command again in a minute." in jde_import.BUSY, said
    assert "Every file is loaded" not in said and store.journal_vouchers() == []
    monkeypatch.undo()
    token, _page = _upload(client, data, "gl.xlsx")
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    assert "Loaded 2 sheets of gl.xlsx." in page and len(store.journal_vouchers()) == 120


def test_load_all_of_csv_files_says_a_file_of_no_report_in_the_pages_words_not_the_commands(client, store):
    """Load all of CSV files with a file that is none of the reports said it was "none of JD Edwards' reports this
    command loads", the command line's words on the page. It says the reports this page loads; ``jde import`` keeps
    its own words (B-3546)."""
    from ap_coder.ops import jde_import

    terms = _pull_csv("payment_terms", made._rows_of("payment_terms", _set_up_rows()["payment_terms"]))
    token, page = _upload_csvs(client, [("F0014_00001_P01.csv", terms), ("notes.csv", b"Made up,Notes\r\n1,2\r\n")])
    words = "none of JD Edwards' reports this page loads: its column names are no report's."
    assert words in _summary(html.unescape(page))["notes.csv"] and "this command" not in html.unescape(page)
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    said = page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0]
    assert f"Not loaded: notes.csv: {words}" in said, said
    assert "command" not in said and "this command loads" in jde_import.NOT_ONE, said


def test_load_all_of_csv_files_previews_a_file_of_column_names_alone_as_its_load_takes_it(client, store, workbook):
    """CSV files holding only their column names (a refresh in which nothing changed) were each shown "Not loaded:
    This file has no rows under its header line." and left out of Load all's count, then loaded as nothing changed.
    The preview now decides such a file as the load does: a table already loaded, nothing changed; open PO lines or
    receipts never loaded, none to load; a chart never loaded, not loaded and why; and counts it as the load does
    (B-3554)."""
    from ap_coder.ops import jde_import

    def said_of(page: str) -> str:
        return html.unescape(page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0])

    def titles(key: str) -> tuple[str, bytes]:
        return f"{made.PULL_TABLES[key]}_00001_P01.csv", _pull_csv(key, [])

    terms = _pull_csv("payment_terms", made._rows_of("payment_terms", _set_up_rows()["payment_terms"]))
    named = [titles("chart"), titles("receivers"), titles("supplier_master"), ("F0014_00001_P01.csv", terms)]
    token, page = _upload_csvs(client, named)
    shown = _summary(html.unescape(page))
    first = jde_import.NO_ROW_FIRST.format(what="chart")
    assert "Not loaded" in shown["F0901_00001_P01.csv"] and first in shown["F0901_00001_P01.csv"], shown
    assert "Loads" in shown["F43121_00001_P01.csv"] and jde_import.NO_ROW_NONE in shown["F43121_00001_P01.csv"]
    assert "Loads" in shown["F0101_00001_P01.csv"] and files.NO_ROWS not in shown["F0101_00001_P01.csv"], shown
    assert "Load all: 3 files" in page, page
    said = said_of(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    assert "Loaded 3 reports of 4 CSV files; 1 report could not be loaded" in said, said

    token, _page = _upload(client, workbook)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    named = [titles("chart"), titles("units"), titles("supplier_master"), titles("vouchers")]
    token, page = _upload_csvs(client, named)
    shown = _summary(html.unescape(page))
    for name, _data in named:
        assert "Loads" in shown[name] and files.NO_ROWS not in shown[name], (name, shown[name])
    for name in ("F0901_00001_P01.csv", "F0006_00001_P01.csv"):
        assert jde_import.NO_ROW_CHANGED in shown[name], shown[name]
    assert "4 files of 4 reports can be loaded." in page and "Load all: 4 files" in page, page
    said = said_of(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    assert "Loaded 4 reports of 4 CSV files." in said and "Every file is loaded" in said, said


def test_load_all_says_a_supplier_or_voucher_file_of_column_names_alone_as_it_says_the_other_tables(client, workbook):
    """A supplier list or voucher list of column names alone (a refresh in which nothing changed) was previewed and
    loaded with no word under it, where the chart's or the business units' said "nothing changed since the last pull".
    Both now say it, before Load all and after it (B-3601)."""
    from ap_coder.ops import jde_import

    token, _page = _upload(client, workbook)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    named = [(f"{made.PULL_TABLES[key]}_00001_P01.csv", _pull_csv(key, [])) for key in ("supplier_master", "vouchers")]
    token, page = _upload_csvs(client, named)
    shown = _summary(html.unescape(page))
    for name, _data in named:
        assert "Loads" in shown[name] and jde_import.NO_ROW_CHANGED in shown[name], (name, shown[name])
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    said = html.unescape(page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0])
    assert said.count(jde_import.NO_ROW_CHANGED) == 2, said


def test_load_all_of_csv_files_says_how_to_load_a_whole_table_in_the_pages_words_not_the_commands(client, store, truth):
    """Load all of a pull's CSV files said, of a set-up table merged by key, that a row JD Edwards no longer has
    "stays until the whole report is loaded with --mode replace.", and of open PO lines without line numbers taken
    out, "... (jde import: --mode replace; on the page: as the whole pull)": the command line's words. The page says
    the card that takes the whole table; ``jde import`` says what it said (B-3557)."""
    from ap_coder.ops import jde_loads

    terms = made._rows_of("payment_terms", _set_up_rows()["payment_terms"])
    _card(client, "terms", "terms/upload-table", "terms/load-table", _pull_csv("payment_terms", terms), "F0014.csv")
    rows = made.pull_rows(truth)["purchase_orders"]
    at, order = (
        made._titles("purchase_orders").index("Line Number"),
        made._titles("purchase_orders").index("Order Number"),
    )
    first = rows[0][order]
    unnumbered = [[*row[:at], None, *row[at + 1 :]] if row[order] == first else row for row in rows]
    named = [("F4311_00001_P01.csv", _pull_csv("purchase_orders", unnumbered))]
    token, _page = _upload_csvs(client, named)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    numbered = [("F4311_00001_P01.csv", _pull_csv("purchase_orders", rows))]
    token, _page = _upload_csvs(client, [*numbered, ("F0014_00001_P01.csv", _pull_csv("payment_terms", terms[:3]))])
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    said = page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0]
    assert "as they were" in said and "no JD Edwards line number taken out" in said, said
    assert "--mode replace" not in said and "jde import" not in said, said
    assert jde_loads.MERGED_KEPT_PAGE in said and jde_loads.UNNUMBERED_TAKEN_PAGE in said, said
    assert "--mode replace" in jde_loads.MERGED_KEPT and "--mode replace" in jde_loads.UNNUMBERED_TAKEN


def test_receipts_whose_dates_read_two_ways_say_once_they_are_kept_as_written_and_warn_to_load_them_again(
    client, store, truth
):
    """Receipts whose dates read two ways (no day after the 12th), with no Dates choice made, said both "Dates that
    read two ways ... were read as before" and "... they are not guessed. Choose how such dates read under Dates ...
    and load the receipts again", under a green "Every file is loaded.". One sentence now says what was kept (the
    dates as written, not read as dates) and what to do, shown unfolded in a warning's colours while the receipts
    must be loaded again; ``jde import`` says that one sentence too (B-3564)."""
    import sqlite3

    from ap_coder.ops import jde_import

    rows = made.pull_rows(truth)["receivers"]
    at = made._titles("receivers").index("Receipt Date")
    written = [[*row[:at], f"0{n % 9 + 1}/1{n % 3}/2026", *row[at + 1 :]] for n, row in enumerate(rows)]
    data = _pull_csv("receivers", written)
    token, _page = _upload_csvs(client, [("F43121_00001_P01.csv", data)])
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    box = page.split('id="workbook-said"', 1)[0].rsplit("<div", 1)[1] + page.split('id="workbook-said"', 1)[1]
    box = box.split("</details>", 1)[0]
    assert "read as before" not in box and box.count("read two ways") == 1, box
    assert "kept as written, not read as dates" in box and "load the receipts again" in box, box
    assert "Every file is loaded" not in box and "flash ok" not in box and "flash warn" in box, box
    assert box.index("read two ways") < box.index("<details"), box  # (said unfolded)
    with sqlite3.connect(store.path) as conn:
        kept = {day for (day,) in conn.execute("SELECT received_on FROM po_receipts")}
    assert kept == {row[at] for row in written}, kept
    folder = Path(store.path).parent / "pull"
    folder.mkdir()
    (folder / "F43121_00001_P01.csv").write_bytes(data)
    parts, _unknown = jde_import.discover([str(folder)])
    lines = jde_import.report_lines(jde_import.run(store, parts, actor="test"))
    assert sum("read two ways" in line for line in lines) == 1 and not any("read as before" in x for x in lines), lines


def test_a_load_all_of_two_tables_whose_dates_read_two_ways_says_each_on_the_page_under_ids_used_once(
    client, store, truth
):
    """Load all of the receipts and the tax areas, both with dates that read two ways (no day after the 12th),
    said "load ... again" for each, every line under the one id ``workbook-again``: two elements with one id on
    the page. Every id on the JD Edwards files page is used once after such a load, both lines still said (B-3599)."""
    pulled = made.pull_rows(truth)

    def two_ways(key: str, title: str, rows: list[list]) -> bytes:
        at = made._titles(key).index(title)
        return _pull_csv(
            key, [[*row[:at], f"0{n % 9 + 1}/0{n % 3 + 1}/2027", *row[at + 1 :]] for n, row in enumerate(rows)]
        )

    receipts = two_ways("receivers", "Receipt Date", pulled["receivers"])
    areas = two_ways("tax_areas", "Effective Date", pulled["tax_areas"])
    token, _page = _upload_csvs(client, [("F43121_00001_P01.csv", receipts), ("F4008_00001_P01.csv", areas)])
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)))
    box = page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0]
    assert "load the receipts again" in box and box.count("read two ways") >= 2, box
    ids = re.findall(r'\sid="([^"]+)"', page)
    assert [i for i in set(ids) if ids.count(i) > 1] == [], sorted(ids)
