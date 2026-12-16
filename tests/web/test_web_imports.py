"""Every import outside JD Edwards files, as its page shows it (D-234's specs, ``erp/import_specs``): the page says the
file it wants and its columns with a blank template, shows an uploaded file's header check (each column found as which
header, or missing) above its first rows, starts each column choice from the headers, keeps the import closed while a
needed field has no column, and the server refuses the same, naming it. Columns in another order import the same."""

from __future__ import annotations

import io
import re
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import openpyxl
import pytest
from markupsafe import escape

from ap_coder.core.store import load_sample_setup
from ap_coder.erp import import_specs
from ap_coder.erp.import_specs import SPECS
from tests.webclient import PAGE, client_for, post


def _xlsx(rows: list[list[str]], sheet: str = "Sheet1") -> bytes:
    book = openpyxl.Workbook()
    book.active.title = sheet
    for row in rows:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# Each page's import: (where its file is uploaded, the import, the upload's query name and the import's token field,
# where the page is, a file of its columns as their spec writes them, what the store holds after it).
PAGES = {
    "gl_accounts": ("/accounts/gl_accounts/upload", "/accounts/gl_accounts/import", "file", "file", "/accounts",
                    [["Code", "Description", "Category", "Meals"], ["6010", "IT Hardware", "Opex", ""],
                     ["6400", "Meals", "Opex", "yes"]],
                    lambda s: sorted((a["code"], a["description"], a["category"], bool(a["meals"]))
                                     for a in s.list_accounts("gl_accounts"))),
    "cost_centers": ("/accounts/cost_centers/upload", "/accounts/cost_centers/import", "file", "file",
                     "/accounts?tab=cc", [["Code", "Description", "Category"], ["100", "Admin", "Overhead"]],
                     lambda s: sorted((a["code"], a["description"]) for a in s.list_accounts("cost_centers"))),
    "bank_accounts": ("/accounts/bank/upload", "/accounts/bank/import", "file", "file", "/accounts?tab=bank",
                      [["Code", "Name", "Currency"], ["CAD-OP", "Operating", "CAD"], ["USD-OP", "US", "USD"]],
                      lambda s: sorted((a["code"], a["name"], a["currency"]) for a in s.bank_accounts())),
    "vendor_master": ("/vendors/master/upload", "/vendors/master/import", "file", "file", "/vendors",
                      [["Vendor Name", "Vendor ID", "Payment Terms"], ["Acme Ltd", "V1", "Net 30"]],
                      lambda s: sorted((v["display_name"], v["erp_id"], v["terms"]) for v in s.master_vendors())),
    "purchase_orders": ("/purchase-orders/upload", "/purchase-orders/import", "file", "file", "/purchase-orders",
                        [["PO Number", "Description", "Amount", "Vendor"], ["PO-1", "Laptops", "2000", "Acme Ltd"]],
                        lambda s: sorted((p["po_number"], p["vendor_name"], p["total"])
                                         for p in s.purchase_orders())),
    "erp_register": ("/exports/register/upload", "/exports/register/import", "register", "file", "/exports",
                     [["Vendor", "Invoice Number", "Total", "Invoice Date"], ["Acme Ltd", "A-1", "100.00",
                                                                             "2026-01-05"]],
                     lambda s: sorted((r["vendor_name"], r["invoice_number"], r["total"]) for r in s.erp_register())),
    "past_coding": ("/learning/history/upload", "/learning/history/teach", "history", "token", "/learning",
                    [["Vendor", "Description", "GL Code", "Cost Center"], ["Acme Ltd", "Paper", "6010", ""]],
                    lambda s: s.history_count()),
}  # fmt: skip


@pytest.fixture
def client(store):
    load_sample_setup(store)  # (GL accounts: a bank account's cash GL and the past coding's accounts are checked)
    return client_for(store)


def _upload(client, key: str, rows: list[list[str]]):
    """The page an uploaded file of ``rows`` is shown on, and its token."""
    url, _import, name, _field, _page, _rows, _held = PAGES[key]
    answer = client.post(url, files={"file": ("list.xlsx", _xlsx(rows))}, headers=PAGE)
    assert answer.status_code == 200, answer.text
    redirect = answer.json()["redirect"]
    return client.get(redirect).text, parse_qs(urlsplit(redirect).query)[name][0]


def _offered(html: str) -> dict[str, str]:
    """{field: the column the page offers already chosen} of the column choices ("" for none)."""
    chosen = {}
    for field, options in re.findall(r'<select name="col_(\w+)">(.*?)</select>', html, re.S):
        picked = re.search(r'<option value="([^"]*)" selected>', options)
        chosen[field] = picked.group(1) if picked else ""
    return chosen


def _import(client, key: str, token: str, html: str):
    _url, url, _name, field, _page, _rows, _held = PAGES[key]
    picked = {f"col_{f}": c for f, c in _offered(html).items() if c}
    return post(client, url, {field: token, **picked})


def _check(html: str, key: str) -> str:
    """The header check of the file shown (``_import.html``'s preview), named by its spec's title or, on Exports,
    the page's own name of the list (B-2473): its needed columns, then its optional ones (folded: D-248)."""
    title = re.escape(str(escape(SPECS[key].title)))
    named = rf'aria-label="The (optional )?columns of ({title}|Invoices already in [^"]+) in this file"'
    lists = re.finditer(named, html)
    return "".join(html[head.end() :].split("</ul>", 1)[0] for head in lists)


@pytest.mark.parametrize("key", list(PAGES))
def test_the_page_says_what_file_it_wants_its_columns_and_gives_a_template(client, key):
    spec, page = SPECS[key], client.get(PAGES[key][4]).text
    cols = page.split(f'id="cols-{key}"', 1)[1].split("</details>", 1)[0]
    assert all(f'<span class="imp-chip need" title="{c.label}">' in cols for c in spec.required), key
    assert "How to get it:" in page and "data-imp-drop" in page and "data-imp-chosen" in page
    assert f'href="/imports/template/{key}" download' in page
    answer = client.get(f"/imports/template/{key}")
    assert answer.status_code == 200 and "attachment" in answer.headers["content-disposition"]
    header = next(openpyxl.load_workbook(io.BytesIO(answer.content)).active.iter_rows(values_only=True))
    assert list(header) == [c.header for c in spec.columns] and import_specs.check(spec, header).ok


@pytest.mark.parametrize("key", list(PAGES))
def test_an_uploaded_file_shows_each_column_found_or_missing_and_is_refused_without_a_needed_one(client, store, key):
    spec, rows = SPECS[key], PAGES[key][5]
    html, _token = _upload(client, key, rows)
    shown = _check(html, key)
    for c in spec.columns:
        if (header := c.header) in rows[0]:
            assert f'<b>{escape(c.label)}</b> <span class="muted">as</span> “{header}”' in shown, (key, c.field)
    assert "missing:" not in shown and "Every column" in html and " data-imp-go disabled" not in html
    assert f"<td>{rows[1][0]}</td>" in html  # its first rows, under the check
    needed = spec.required[0]
    without = [[cell for cell, h in zip(row, rows[0], strict=True) if h != needed.header] for row in rows]
    html, token = _upload(client, key, without)
    assert f"missing: “{needed.header}”" in _check(html, key)
    assert f"Not found by its name: {needed.label}." in html and " data-imp-go disabled" in html
    assert re.search(rf"Pick the column for: {re.escape(needed.label)}\.", html)
    before = PAGES[key][6](store)
    refused = _import(client, key, token, html)
    assert refused.status_code == 400 and refused.json()["error"] == (f"Pick the column for: {needed.label}. Nothing "
                                                                      "was loaded.")  # fmt: skip
    assert PAGES[key][6](store) == before


FOLD = re.compile(
    r'<details class="imp-more imp-optional">\s*<summary>More columns it can use \(optional\): (.*?)'
    r"</summary>(.*?)</details>",
    re.S,
)


@pytest.mark.parametrize("key", list(PAGES))
def test_the_needed_columns_are_in_sight_and_the_optional_ones_folded_with_what_each_gives(client, key):
    """D-248: the pilot tester asked why so many optional columns were listed. The page shows the needed ones; the
    optional ones are under a closed "More columns it can use (optional): N", each with what it gives; a file shown
    has its needed ones in sight and says how many of the optional ones it has; the column picker folds them too."""
    spec, page = SPECS[key], client.get(PAGES[key][4]).text
    optional = [c for c in spec.optional if c.field not in spec.one_of]
    cols = page.split(f'id="cols-{key}"', 1)[1].split("</div>", 1)[0]
    sight, fold = cols.split("<details", 1)[0], FOLD.search(cols)
    assert all(f'title="{escape(c.label)}">' in sight for c in spec.required), key
    assert not any(f'title="{escape(c.label)}">' in sight for c in optional), key
    assert fold.group(1) == str(len(optional)) and "<details open" not in cols, key
    assert all(f"<b>{escape(c.label)}</b>" in fold.group(2) for c in optional), key
    assert all(str(escape(c.about)) in fold.group(2) for c in optional if c.about), key

    rows = PAGES[key][5]
    html, _token = _upload(client, key, rows)
    title = re.escape(str(escape(spec.title)))
    head = re.search(rf'aria-label="The columns of ({title}|Invoices already in [^"]+) in this file"', html)
    in_sight = html[head.end() :].split("</ul>", 1)[0]
    shown, found = FOLD.search(html[head.end() :]), import_specs.check(spec, rows[0])
    more = [c for c in optional if c.field not in found.guessed]  # (one guessed is in sight: check it)
    there = [c for c in more if c.field in found.found]
    assert all(f"<b>{escape(c.label)}</b>" in in_sight for c in spec.required), key
    assert not any(f"<b>{escape(c.label)}</b>" in in_sight for c in more), key
    assert shown.group(1) == f"{len(there)} of {len(more)} in this file", key
    picker = html.split("data-imp-picker", 1)[1].split("data-imp-wait", 1)[0]
    in_sight, folded = picker.split("<details", 1)[0], FOLD.search(picker)
    assert all(f'name="col_{c.field}"' in in_sight for c in spec.required), key
    assert all(f'name="col_{c.field}"' in folded.group(2) for c in more), key
    assert folded.group(1) == f"<span data-imp-picked>{len(there)}</span> of {len(more)} with a column", key


@pytest.mark.parametrize("key", list(PAGES))
def test_columns_in_another_order_are_offered_and_imported_the_same(client, store, tmp_path, key):
    rows = PAGES[key][5]
    held = []
    for order in (list(range(len(rows[0]))), list(range(len(rows[0])))[::-1]):
        html, token = _upload(client, key, [[row[i] for i in order] for row in rows])
        offered = {f: c for f, c in _offered(html).items() if c}
        answer = _import(client, key, token, html)
        assert answer.status_code == 200 and answer.json()["ok"], answer.text
        held.append((offered, PAGES[key][6](store)))
    assert held[0] == held[1] and held[0][1]


def test_the_template_route_serves_every_import_that_has_one_and_jde_files_keeps_its_own(client):
    for key, spec in SPECS.items():
        assert client.get(f"/imports/template/{key}").status_code == (404 if spec.no_template else 200), key
    assert client.get("/imports/template/nothing").status_code == 404
    assert client.get("/jde-files/template/chart").status_code == 200
    assert client.get("/jde-files/template/gl_accounts").status_code == 404  # (not a JD Edwards export)


def test_the_jd_edwards_voucher_list_on_exports_is_checked_as_jd_edwards_files_checks_it(client, store):
    from tests.jde_exports import sample_pay_items, voucher_headers

    answer = client.post("/exports/register/upload", files={"file": ("v.xlsx", voucher_headers(sample_pay_items()))},
                         headers=PAGE)  # fmt: skip
    html = client.get(answer.json()["redirect"]).text
    assert "every column it needs is here." in html and 'name="col_' not in html
    assert all(f"<b>{c.label}</b>" in _check(html, "vouchers") for c in SPECS["vouchers"].required)


def test_a_statement_shows_its_columns_and_is_compared_only_with_an_amount_column(store, setup_demo_template):
    from tests.conftest import fill_from
    from tests.web.test_web_finance import _statement

    client = client_for(fill_from(store, setup_demo_template))
    key, content = _statement(store)
    page = client.get("/statements").text
    assert 'id="cols-statements"' in page and "/imports/template/statements" not in page  # (the supplier's own)
    answer = client.post("/statements/upload", data={"vendor": key}, files={"file": ("s.csv", content)}, headers=PAGE)
    redirect = answer.json()["redirect"]
    html = client.get(redirect).text
    assert '<b>Invoice number</b> <span class="muted">as</span> “Invoice No”' in _check(html, "statements")
    assert "Matched" in html
    token = parse_qs(urlsplit(redirect).query)["file"][0]
    html = client.get("/statements", params={"vendor": key, "file": token, "col_number": "Invoice No",
                                             "col_amount": ""}).text  # fmt: skip
    assert "Pick the column for: one of Amount, Credit or Open balance." in html and " data-imp-go disabled" in html
    assert "Matched" not in html


# --- Settings → JD Edwards: the GL map's file and the JDE team's worksheet, shown before they are imported -----------


def test_the_gl_map_is_shown_then_imported_and_one_without_its_gl_code_column_is_refused(client, store):
    from ap_coder.erp import jde_settings

    page, before = client.get("/settings/jde").text, jde_settings.load(store).gl_map
    assert 'id="cols-gl_map"' in page and 'href="/imports/template/gl_map" download' in page
    gl_map = before
    for order in ([0, 1, 2, 3], [3, 2, 1, 0]):
        rows = [["GL Code", "Cost Center", "BU", "Object"], ["6010", "", "100", "6010"], ["6400", "OPS", "200", ""]]
        answer = client.post("/settings/jde/gl-map/upload",
                             files={"file": ("m.xlsx", _xlsx([[r[i] for i in order] for r in rows]))},
                             headers=PAGE)  # fmt: skip
        html = client.get(answer.json()["redirect"]).text
        assert '<b>GL code</b> <span class="muted">as</span> “GL Code”' in _check(html, "gl_map")
        assert "2 mapping rows to load." in html and jde_settings.load(store).gl_map in (before, gl_map)
        token = parse_qs(urlsplit(answer.json()["redirect"]).query)["gl_map"][0]
        done = post(client, "/settings/jde/gl-map/import", {"token": token, "replace": "1"})
        assert done.status_code == 200, done.text
        gl_map = jde_settings.load(store).gl_map
        assert [(m.gl_code, m.cost_center, m.bu, m.obj) for m in gl_map] == [("6010", "", "100", "6010"),
                                                                            ("6400", "OPS", "200", "")]  # fmt: skip
    answer = client.post("/settings/jde/gl-map/upload", files={"file": ("m.xlsx", _xlsx([["BU", "Object"],
                                                                                         ["100", "6010"]]))},
                         headers=PAGE)  # fmt: skip
    html = client.get(answer.json()["redirect"]).text
    assert "missing: “GL Code”" in _check(html, "gl_map") and "this file has no “GL Code” (GL code) column" in html
    assert "Import 0" not in html and 'name="replace"' not in html.split('id="gl-map-import"', 1)[1]
    token = parse_qs(urlsplit(answer.json()["redirect"]).query)["gl_map"][0]
    refused = post(client, "/settings/jde/gl-map/import", {"token": token})
    assert refused.status_code == 400 and "“GL Code”" in refused.json()["error"]


def _worksheet(client, answers: dict[str, str], drop: str = "") -> bytes:
    book = openpyxl.load_workbook(io.BytesIO(client.get("/settings/jde/worksheet.xlsx").content))
    sheet = book["Questions"]
    header = [c.value for c in sheet[1]]
    for row in sheet.iter_rows(min_row=2):
        if row[0].value in answers:
            row[header.index("Your answer")].value = answers[row[0].value]
    if drop:
        sheet.delete_cols(header.index(drop) + 1)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_the_worksheet_shows_what_it_would_apply_then_applies_it_and_one_without_its_answers_is_refused(client, store):
    from ap_coder.erp import jde_settings

    sheet = _worksheet(client, {"company": "00042"})
    answer = client.post("/settings/jde/worksheet/upload", files={"file": ("w.xlsx", sheet)}, headers=PAGE)
    html = client.get(answer.json()["redirect"]).text
    assert '<b>Your answer</b> <span class="muted">as</span> “Your answer”' in _check(html, "jde_worksheet")
    assert "1 answer to apply:" in html and "00042" in html and jde_settings.load(store).company != "00042"
    token = parse_qs(urlsplit(answer.json()["redirect"]).query)["worksheet"][0]
    assert post(client, "/settings/jde/worksheet", {"token": token}).status_code == 200
    assert jde_settings.load(store).company == "00042"
    answer = client.post("/settings/jde/worksheet/upload", headers=PAGE, files={"file": ("w.xlsx", _worksheet(
        client, {"company": "00043"}, drop="Your answer"))})  # fmt: skip
    html = client.get(answer.json()["redirect"]).text
    assert "missing: “Your answer”" in _check(html, "jde_worksheet") and "Apply" not in html.split('id="worksheet"')[1]
    token = parse_qs(urlsplit(answer.json()["redirect"]).query)["worksheet"][0]
    refused = post(client, "/settings/jde/worksheet", {"token": token})
    assert refused.status_code == 400 and "“Your answer”" in refused.json()["error"]
    assert jde_settings.load(store).company == "00042"
    not_one = client.post("/settings/jde/worksheet/upload", files={"file": ("w.xlsx", _xlsx([["x"]]))}, headers=PAGE)
    assert not_one.status_code == 400 and "no Questions sheet" in not_one.json()["error"]


# --- In a browser: the file box, the header check and the column picker, on a laptop and a phone --------------------


def _picked_in_a_browser(chromium, store, tmp_path, start: str, box: str, file: str, rows: list[list[str]],
                         field: str, column: str) -> list[str]:  # fmt: skip
    """Upload ``rows`` (a file without ``field``'s header) through the file box at ``start``, see the import closed
    with the line naming the field, pick ``column`` for it, then import; at 1366 and 390 wide, nothing wider than the
    window. The page's errors."""
    from ap_coder.web.app import create_app
    from tests.browser import browser_on
    from tests.webclient import web_settings

    (tmp_path / file).write_bytes(_xlsx(rows))
    errors: list[str] = []
    with browser_on(chromium, create_app(web_settings(), store, start_reader=False)) as (browser, base):
        for width in (1366, 390):
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + start)
            if page.locator(f"details{box}:not([open])").count():
                page.locator(f"{box} > summary").click()
            page.locator(f"{box} input[type=file]").set_input_files(str(tmp_path / file))
            assert file in page.locator(f"{box} [data-imp-chosen]").inner_text()
            page.locator(f"{box} .imp-upload button[type=submit]").click()
            page.wait_for_selector("[data-imp-picker]")
            label = page.locator(f'[data-imp-picker] label:has(select[name="col_{field}"])').evaluate(
                "e => e.firstChild.textContent.trim()"
            )
            go = page.locator("button[data-imp-go]")
            wait = page.locator("[data-imp-wait]")
            assert go.is_disabled() and wait.is_visible(), width
            assert f"Pick the column for: {label}." in wait.inner_text(), width
            assert "missing:" in page.locator(".imp-check").first.inner_text()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            page.select_option(f'select[name="col_{field}"]', column)
            assert go.is_enabled() and not wait.is_visible(), width
            page.select_option(f'select[name="col_{field}"]', "")  # (back to none: closed again)
            assert go.is_disabled() and wait.is_visible(), width
            page.select_option(f'select[name="col_{field}"]', column)
            if width == 390:
                go.click()
                page.wait_for_selector("[data-imp-picker]", state="detached")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.close()
    return errors


def test_in_a_browser_gl_accounts_are_shown_their_code_picked_and_imported(chromium, store, tmp_path):
    rows = [["Number", "Account Description", "Group"], ["6010", "IT Hardware", "Opex"], ["6400", "Meals", "Opex"]]
    errors = _picked_in_a_browser(chromium, store, tmp_path, "/accounts", "#import", "chart.xlsx", rows, "code",
                                  "Number")  # fmt: skip
    assert errors == []
    assert sorted(a["code"] for a in store.list_accounts("gl_accounts")) == ["6010", "6400"]


def test_in_a_browser_an_optional_column_folded_is_opened_by_keyboard_picked_and_imported(chromium, store, tmp_path):
    """D-248: the optional columns are folded, closed; the fold opens from the keyboard, a column picked in it is
    counted and imported."""
    from ap_coder.web.app import create_app
    from tests.browser import browser_on
    from tests.webclient import web_settings

    (tmp_path / "vendors.xlsx").write_bytes(_xlsx([["Vendor Name", "Vendor ID", "Pay code"], ["Acme Ltd", "V1",
                                                                                            "Net 30"]]))  # fmt: skip
    with browser_on(chromium, create_app(web_settings(), store, start_reader=False)) as (browser, base):
        page = browser.new_page(viewport={"width": 390, "height": 800})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/vendors#import")
        if page.locator("details#import:not([open])").count():
            page.locator("#import > summary").click()
        folded = page.locator("#cols-vendor_master details.imp-optional")
        assert not folded.evaluate("e => e.open") and not folded.locator(".imp-col-list").is_visible()
        page.locator("#import input[type=file]").set_input_files(str(tmp_path / "vendors.xlsx"))
        page.locator("#import .imp-upload button[type=submit]").click()
        page.wait_for_selector("[data-imp-picker]")
        fold = page.locator("[data-imp-picker] details.imp-optional")
        terms = page.locator('select[name="col_terms"]')
        assert page.locator('select[name="col_vendor_name"]').is_visible() and not terms.is_visible()
        assert "1 of 11 with a column" in fold.locator("summary").inner_text()
        fold.locator("summary").focus()
        page.keyboard.press("Enter")
        assert terms.is_visible()
        terms.select_option("Pay code")
        assert "2 of 11 with a column" in fold.locator("summary").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("button[data-imp-go]").click()
        page.wait_for_selector("[data-imp-picker]", state="detached")
    assert errors == []
    assert [(v["display_name"], v["terms"]) for v in store.master_vendors()] == [("Acme Ltd", "Net 30")]


def test_in_a_browser_a_purchase_order_file_is_loaded_only_by_its_load_never_by_enter_in_a_box(
    chromium, store, tmp_path
):
    """Enter pressed on the "Replace all my purchase orders" box (or any box of the column picker's form) loaded the
    file, every column picked: the browser's implicit submission, a Load nobody clicked (and its Replace never
    ticked: Space ticks a box, Enter does not). A file is now loaded only by its Load; Enter on Load still loads
    (B-3576)."""
    from ap_coder.web.app import create_app
    from tests.browser import browser_on, settle
    from tests.webclient import web_settings

    (tmp_path / "po.xlsx").write_bytes(_xlsx([["Order Ref", "Item Words", "Dollars"], ["ZB-731", "Made-up bracket",
                                                                                      "44.10"]]))  # fmt: skip
    with browser_on(chromium, create_app(web_settings(), store, start_reader=False)) as (browser, base):
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/purchase-orders#import")
        page.locator("#import input[type=file]").set_input_files(str(tmp_path / "po.xlsx"))
        page.locator("#import .imp-upload button[type=submit]").click()
        page.wait_for_selector("[data-imp-picker]")
        for field, column in (("po_number", "Order Ref"), ("description", "Item Words"), ("amount", "Dollars")):
            page.select_option(f'select[name="col_{field}"]', column)
            page.locator(f'select[name="col_{field}"]').press("Enter")
        assert page.locator("button[data-imp-go]").is_enabled()
        page.locator('input[name="replace"]').press("Enter")
        settle(page)
        assert store.open_po_count() == 0 and page.locator("[data-imp-picker]").count(), "loaded by Enter in a box"
        page.locator("button[data-imp-go]").press("Enter")
        page.wait_for_selector("[data-imp-picker]", state="detached")
    assert errors == [] and store.open_po_count() == 1


def test_in_a_browser_the_erp_register_is_shown_its_total_picked_and_imported(chromium, store, tmp_path):
    rows = [["Vendor", "Invoice Number", "Invoice Date", "Gross"], ["Acme Ltd", "A-1", "2026-01-05", "100.00"]]
    errors = _picked_in_a_browser(chromium, store, tmp_path, "/exports#register", "#register", "erp.xlsx", rows,
                                  "total", "Gross")  # fmt: skip
    assert errors == [] and store.erp_register_count() == 1


# --- JD Edwards' own reports: on JD Edwards files only (the pilot tester's rule) -------------------------------------


@pytest.fixture(scope="module")
def jde(tmp_path_factory):
    from ap_coder.bench import jde_exports as made

    folder = tmp_path_factory.mktemp("jde")
    made.write_all(folder, size="small")
    return folder


def _grid(data: bytes) -> list[list]:
    return [list(row) for row in openpyxl.load_workbook(io.BytesIO(data)).active.iter_rows(values_only=True)]


def _without(rows: list[list], header: str) -> list[list]:
    at = rows[0].index(header)
    return [[cell for i, cell in enumerate(row) if i != at] for row in rows]


# Each page of a column picker, where its file is uploaded.
PICKERS = {"gl_accounts": "/accounts/gl_accounts/upload", "cost_centers": "/accounts/cost_centers/upload",
           "bank_accounts": "/accounts/bank/upload", "vendor_master": "/vendors/master/upload",
           "purchase_orders": "/purchase-orders/upload", "erp_register": "/exports/register/upload",
           "gl_map": "/settings/jde/gl-map/upload"}  # fmt: skip


def test_a_jd_edwards_report_is_refused_on_every_column_picker_naming_its_card(client, store, jde):
    """B-2404: GL accounts & tax took any of JD Edwards' exports: the vendor information list's Postal Code was
    picked as the code ("found by its name") and its postal codes imported as GL accounts, the chart's Account ID too.
    Each is refused, naming the card of JD Edwards files it is loaded on."""
    from ap_coder.bench import jde_exports as made

    files = {made.CHART_FILE: "1. Chart of accounts", made.UNITS_FILE: "2. Business units",
             made.VENDOR_INFO_FILE: "3. Suppliers", made.JOURNAL_FILE: "4. Past invoice coding",
             made.SUPPLIERS_FILE: "3. Suppliers", made.HEADERS_FILE: SPECS["vouchers"].card,
             "voucher_split_pay_items.xlsx": SPECS["vouchers"].card}  # fmt: skip
    before = sorted(a["code"] for a in store.list_accounts("gl_accounts"))
    for key, url in PICKERS.items():
        for name, card in files.items():
            if (key, name) in (("vendor_master", made.SUPPLIERS_FILE), ("erp_register", made.HEADERS_FILE)):
                continue  # (read there whole: B-2406)
            answer = client.post(url, files={"file": (name, (jde / name).read_bytes())}, headers=PAGE)
            assert answer.status_code == 400, (key, name)
            said = answer.json()["error"]
            assert said.startswith("Not loaded: this file is ") and f"under {card}" in said, (key, name, said)
    assert sorted(a["code"] for a in store.list_accounts("gl_accounts")) == before
    assert store.master_vendors() == [] and store.erp_register_count() == 0
    # Chosen on the page from a workbook's other sheet, at the import too.
    book = openpyxl.Workbook()
    book.active.append(["Code", "Description"])
    book.active.append(["6010", "IT Hardware"])
    chart = book.create_sheet("Chart")
    for row in _grid((jde / made.CHART_FILE).read_bytes()):
        chart.append(row)
    out = io.BytesIO()
    book.save(out)
    answer = client.post(PICKERS["gl_accounts"], files={"file": ("two.xlsx", out.getvalue())}, headers=PAGE)
    token = parse_qs(urlsplit(answer.json()["redirect"]).query)["file"][0]
    assert "1. Chart of accounts" in client.get(f"/accounts?tab=gl&file={token}&sheet=Chart").text
    refused = post(client, "/accounts/gl_accounts/import", {"file": token, "sheet": "Chart", "col_code": "Account ID"})
    assert refused.status_code == 400 and "under 1. Chart of accounts" in refused.json()["error"]
    assert sorted(a["code"] for a in store.list_accounts("gl_accounts")) == before


def test_purchase_orders_and_the_gl_map_refuse_jd_edwards_report_at_the_import_too(client, store, jde):
    """B-2463: the purchase order and GL map imports checked for JD Edwards' reports only at the upload: the chart,
    picked as the workbook's other sheet, went in as purchase orders, and a supplier master kept on JD Edwards
    files went in as the GL map when its token was posted. Each import refuses it, naming its card."""
    from ap_coder.bench import jde_exports as made

    book = openpyxl.Workbook()
    book.active.append(["PO Number", "Description", "Line Amount"])
    book.active.append(["PO-1", "Paper", "10.00"])
    chart = book.create_sheet("Chart")
    for row in _grid((jde / made.CHART_FILE).read_bytes()):
        chart.append(row)
    out = io.BytesIO()
    book.save(out)
    answer = client.post(PICKERS["purchase_orders"], files={"file": ("two.xlsx", out.getvalue())}, headers=PAGE)
    token = parse_qs(urlsplit(answer.json()["redirect"]).query)["file"][0]
    refused = post(client, "/purchase-orders/import", {"file": token, "sheet": "Chart", "col_po_number": "Account ID",
                                                       "col_description": "Account Description",
                                                       "col_amount": "Company"})  # fmt: skip
    assert refused.status_code == 400 and "under 1. Chart of accounts" in refused.json()["error"]
    assert not store.has_purchase_orders()
    rows = _grid((jde / made.SUPPLIERS_FILE).read_bytes())
    rows = [[*row, "GL Code" if i == 0 else "6000"] for i, row in enumerate(rows)]
    answer = client.post("/jde-files/suppliers/upload", files={"file": ("s.xlsx", _xlsx(rows))}, headers=PAGE)
    token = parse_qs(urlsplit(answer.json()["redirect"]).query)["suppliers"][0]
    refused = post(client, "/settings/jde/gl-map/import", {"token": token})
    assert refused.status_code == 400 and "under 3. Suppliers" in refused.json()["error"]
    page = client.get(f"/settings/jde?gl_map={token}").text
    assert "under 3. Suppliers" in page


def test_a_list_with_an_account_number_column_is_not_taken_for_the_transaction_journal(client):
    """B-2461: a CSV naming "Account Number" and two other of the journal's header words ("Co", "Description",
    "Name") was taken for the Transaction Journal and refused on every column picker: a GL account list, a GL map, a
    purchase order list, past coding. Only a file naming both Account Number and Remark, or the report's number in
    its first cell, is the journal; each of these reaches its column picker."""
    lists = [b"Account Number,Description,Name\r\n6000,Office,Office supplies\r\n",
             b"Co,Account Number,Description,Category\r\n00001,6000,Office,Opex\r\n",
             b"PO Number,Description,Amount,Name,Account Number\r\nPO-1,Paper,10.00,Acme,6000\r\n"]  # fmt: skip
    for url in (PICKERS["gl_accounts"], PICKERS["gl_map"], PICKERS["purchase_orders"], "/learning/history/upload"):
        for body in lists:
            answer = client.post(url, files={"file": ("list.csv", body)}, headers=PAGE)
            assert answer.status_code == 200 and "redirect" in answer.json(), (url, body, answer.text)


def test_a_column_guessed_by_a_word_in_its_header_is_shown_as_guessed_not_found_by_its_name(client):
    """B-2405: "Postal Code" picked as the GL account's code was shown in green, "found by its name"."""
    html, _token = _upload(client, "gl_accounts", [["Postal Code", "Company Name"], ["T5H 1L2", "Bracken"]])
    shown = _check(html, "gl_accounts")
    assert '“Postal Code” <span class="imp-tag">guessed: check it</span>' in shown
    assert "Every column" not in html and "Guessed by a word in the header" in html
    html, _token = _upload(client, "gl_accounts", [["Code", "Description"], ["6010", "IT Hardware"]])
    assert "guessed: check it" not in _check(html, "gl_accounts") and "Every column" in html


def test_vendors_and_exports_refuse_jd_edwards_report_without_a_needed_column_naming_it(client, store, jde):
    """B-2406: the supplier master without Address Number went in on Vendors (40 vendors with no number), the
    voucher list without Gross Amount on Exports (its total picked from Open Amount). Whole, each is read there."""
    from ap_coder.bench import jde_exports as made

    rows = _without(_grid((jde / made.SUPPLIERS_FILE).read_bytes()), "Address Number")
    answer = client.post("/vendors/master/upload", files={"file": ("s.xlsx", _xlsx(rows))}, headers=PAGE)
    assert answer.status_code == 400 and "“Address Number” (supplier number)" in answer.json()["error"]
    rows = _without(_grid((jde / made.HEADERS_FILE).read_bytes()), "Gross Amount")
    answer = client.post("/exports/register/upload", files={"file": ("v.xlsx", _xlsx(rows))}, headers=PAGE)
    assert answer.status_code == 400 and "“Gross Amount” (gross amount)" in answer.json()["error"]
    assert store.master_vendors() == [] and store.erp_register_count() == 0
    whole = client.post("/vendors/master/upload", files={"file": (made.SUPPLIERS_FILE,
                        (jde / made.SUPPLIERS_FILE).read_bytes())}, headers=PAGE)  # fmt: skip
    assert whole.status_code == 200, whole.text


def test_vendors_refuses_the_vendor_information_list_naming_its_card(client, store, jde):
    """B-2419: Vendors took the vendor information list for a vendor list: "Vendor name missing", its Tax ID
    offered as the GST/HST number."""
    from ap_coder.bench import jde_exports as made

    answer = client.post("/vendors/master/upload", files={"file": (made.VENDOR_INFO_FILE,
                         (jde / made.VENDOR_INFO_FILE).read_bytes())}, headers=PAGE)  # fmt: skip
    assert answer.status_code == 400
    assert answer.json()["error"] == import_specs.elsewhere("vendor_info")
    assert "under 3. Suppliers" in answer.json()["error"] and store.master_vendors() == []


def test_an_empty_file_and_a_worksheet_that_is_no_workbook_say_so_in_plain_words(client):
    """B-2417, B-2418: a 0-byte file "could not be read as a spreadsheet", an empty workbook asked to add the columns;
    the worksheet upload said "(BadZipFile)"."""
    from ap_coder.web import files

    for url in PICKERS.values():
        for data in (b"", _xlsx([])):
            answer = client.post(url, files={"file": ("list.xlsx", data)}, headers=PAGE)
            assert answer.status_code == 400 and answer.json()["error"] == files.EMPTY, url
    for data in (b"not a workbook", b""):
        answer = client.post("/settings/jde/worksheet/upload", files={"file": ("w.xlsx", data)}, headers=PAGE)
        said = answer.json()["error"]
        assert answer.status_code == 400 and "BadZipFile" not in said and "Error" not in said, said
        assert ("empty" in said) == (not data), said


# --- Review passes 3 and 4: what is said, where, and where the focus goes --------------------------------------------


def _app(store):
    from ap_coder.web.app import create_app
    from tests.webclient import web_settings

    return create_app(web_settings(), store, start_reader=False)


# Each column picker's file box, where its page opens it (a folded box is opened first).
BOXES = [("/vendors", "#import"), ("/purchase-orders", "#import"), ("/accounts", "#import"),
         ("/exports#register", "#register"), ("/learning?teach=1#history", "#history"),
         ("/jde-files#vouchers", "#vouchers")]  # fmt: skip
FOCUSED = "() => { const e = document.activeElement; return [e.tagName, e.className, e.id, e.innerText || ''] }"


def test_in_a_browser_a_refused_upload_is_said_in_its_form_the_box_emptied_and_focused(chromium, store, tmp_path):
    """B-2445: a refused upload on Vendors, purchase orders, GL accounts, Exports or Learning (and JD Edwards files'
    card 5) showed only in a message in the corner for 9 s, over the file box at 683×400; the focus dropped to the
    page and the box still said "chosen. Click Check the file". It is said in the box's form as an alert, and stays;
    the box is emptied and has the focus."""
    from tests.browser import browser_on

    load_sample_setup(store)
    (tmp_path / "list.xlsx").write_bytes(b"not a workbook at all")
    errors: list[str] = []
    with browser_on(chromium, _app(store)) as (browser, base):
        for start, box in BOXES:
            page = browser.new_page(viewport={"width": 683, "height": 400})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + start)
            if page.locator(f"details{box}:not([open])").count():
                page.locator(f"{box} > summary").click()
            page.locator(f"{box} input[type=file]").set_input_files(str(tmp_path / "list.xlsx"))
            page.locator(f"{box} .imp-upload button[type=submit]").click()
            alert = page.locator(f"{box} form.imp-upload [role=alert]")
            alert.wait_for()
            assert "could not be read as a spreadsheet" in alert.inner_text(), start
            assert page.locator("#toasts .flash").count() == 0, start
            assert "Choose the file" in page.locator(f"{box} [data-imp-chosen]").inner_text(), start
            assert page.evaluate("document.activeElement.type") == "file", start
            assert page.locator(f"{box} input[type=file]").evaluate("e => e.files.length") == 0, start
            page.wait_for_timeout(200)
            assert alert.is_visible(), start  # (kept: no message that goes)
            page.close()
    assert errors == []


def test_in_a_browser_after_check_and_load_the_focus_is_on_what_the_page_says(chromium, store, tmp_path, jde):
    """B-2446: after Check the file or Load, the page came back with the focus on the page itself, and the verdict
    (a status already in the page) was never read out. The focus is on the verdict after Check, and on what the load
    did after Load: the message on Vendors, the line of what was done on JD Edwards files."""
    from ap_coder.bench import jde_exports as made
    from tests.browser import browser_on

    load_sample_setup(store)
    (tmp_path / "vendors.xlsx").write_bytes(_xlsx([["Vendor Name", "Vendor ID"], ["Acme Ltd", "V1"]]))
    with browser_on(chromium, _app(store)) as (browser, base):
        page = browser.new_page(viewport={"width": 683, "height": 400})
        page.goto(base + "/vendors")
        if page.locator("details#import:not([open])").count():
            page.locator("#import > summary").click()
        page.locator("#import input[type=file]").set_input_files(str(tmp_path / "vendors.xlsx"))
        page.locator("#import .imp-upload button[type=submit]").click()
        page.wait_for_function("document.activeElement.classList.contains('imp-verdict')")
        assert "Every column a vendor list needs was found" in page.evaluate(FOCUSED)[3]
        page.locator("button[data-imp-go]").click()
        page.wait_for_selector(".imp-preview", state="detached")
        page.wait_for_function("document.activeElement.classList.contains('flash')")
        assert "Loaded: 1 added" in page.evaluate(FOCUSED)[3]
        page.goto(base + "/jde-files")
        page.locator("#units input[type=file]").set_input_files(str(jde / made.UNITS_FILE))
        page.locator("#units .imp-upload button[type=submit]").click()
        page.wait_for_function("document.activeElement.classList.contains('imp-verdict')")
        assert "every column it needs is here" in page.evaluate(FOCUSED)[3]
        page.locator("#units-summary button.primary").click()
        page.wait_for_function("document.activeElement.id === 'units-said'")
        page.close()


def test_in_a_browser_reconcile_says_what_was_compared_and_takes_the_person_to_it(
    chromium, store, setup_demo_template, tmp_path
):
    """B-2449: after Reconcile the statement's box still said "nothing is compared yet" and "Check them, then
    reconcile", the comparison was below the fold and the focus at the top of the page. It says what was compared
    with, and Reconcile goes to the comparison, the focus on it."""
    from tests.browser import browser_on
    from tests.conftest import fill_from
    from tests.web.test_web_finance import _statement

    store = fill_from(store, setup_demo_template)
    key, content = _statement(store)
    client = client_for(store)
    redirect = client.post("/statements/upload", data={"vendor": key}, files={"file": ("s.csv", content)},
                           headers=PAGE).json()["redirect"]  # fmt: skip
    html = client.get(redirect).text
    shown = html.split('id="statements-summary"', 1)[1].split("</p>", 1)[0]
    assert "compared with AP Coder." in shown and "not compared yet" not in html and "nothing is" not in shown
    assert "Check them, then reconcile again." in html and 'id="statements-compared"' in html
    assert re.search(r"Compared with .*&#39;s invoices in AP Coder: \d+ matched, \d+ amount differs", html)
    assert 'action="/statements#result"' in html and 'id="result" tabindex="-1" data-imp-result' in html
    with browser_on(chromium, _app(store)) as (browser, base):
        page = browser.new_page(viewport={"width": 683, "height": 400})
        page.goto(base + redirect)
        page.locator("#pick-statements button.primary").click()
        page.wait_for_function("document.activeElement.id === 'result'")
        assert page.url.endswith("#result")
        assert page.locator("#result").evaluate("e => e.getBoundingClientRect().top") < 400
        page.close()


def test_in_a_browser_past_coding_loaded_says_so_in_its_card_opened(chromium, store, tmp_path):
    """B-2450: Learning's Load of past coding came back to /learning#history with the card closed and its message at
    the top of the page, off screen ("Taught 0 past lines; 1 with a GL account that is not in your list"). The
    message is in the card, opened, and has the focus."""
    from tests.browser import browser_on

    load_sample_setup(store)
    (tmp_path / "past.xlsx").write_bytes(_xlsx([["Vendor", "Description", "GL Code"], ["Acme Ltd", "Paper", "9999"]]))
    with browser_on(chromium, _app(store)) as (browser, base):
        page = browser.new_page(viewport={"width": 683, "height": 400})
        page.goto(base + "/learning?teach=1#history")
        page.locator("#history input[type=file]").set_input_files(str(tmp_path / "past.xlsx"))
        page.locator("#history .imp-upload button[type=submit]").click()
        page.wait_for_selector("#pick-past_coding")
        page.locator("#pick-past_coding button.primary").click()
        page.wait_for_selector("#pick-past_coding", state="detached")
        page.wait_for_function("document.activeElement.classList.contains('flash')")
        said = page.locator("#history > .flash")
        assert "1 with a GL account that is not in your list" in said.inner_text()
        assert page.evaluate("document.getElementById('history').open")
        assert said.evaluate("e => e === document.activeElement")
        page.close()


def test_past_coding_whose_gl_accounts_are_not_listed_is_warned_of_before_it_is_loaded(client):
    """B-2451: past coding whose lines' GL accounts are not in the GL accounts list gave no warning before Load,
    then taught none of them. The file shown counts them, naming the column read."""
    rows = [["Vendor", "Description", "GL Code"], ["Acme Ltd", "Paper", "9999"], ["Acme Ltd", "Toner", "9998"],
            ["Acme Ltd", "Pens", "6100"]]  # fmt: skip
    html, _token = _upload(client, "past_coding", rows)
    warned = html.split('id="past_coding-unknown-gl"', 1)[1].split("</div></div>", 1)[0]
    assert "2 lines have a GL account in “GL Code” that is not in your GL accounts" in warned
    html, _token = _upload(client, "past_coding", rows[:1] + rows[3:])
    assert 'id="past_coding-unknown-gl"' not in html


def _contrast(fore: str, back: str) -> float:
    def lum(hex_colour: str) -> float:
        channels = [int(hex_colour.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    light, dark = sorted((lum(fore), lum(back)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_the_other_names_read_of_a_column_are_readable():
    """B-2452: "Also read: …" under "What each column is" was #8a93a3 on #fafbfc (2.99:1) at 10.8 px."""
    from pathlib import Path

    static = Path(__file__).parents[2] / "ap_coder" / "web" / "static"
    tokens = dict(re.findall(r"--(lg-[\w-]+):\s*(#[0-9a-fA-F]{6})", (static / "app.css").read_text(encoding="utf-8")))
    rule = re.search(r"\.imp-also \{([^}]*)\}", (static / "imports.css").read_text(encoding="utf-8")).group(1)
    colour = tokens[re.search(r"color: var\(--([\w-]+)\)", rule).group(1)]
    assert _contrast(colour, tokens["lg-head"]) >= 4.5
    assert float(re.search(r"font-size: ([\d.]+)px", rule).group(1)) >= 12


def test_an_upload_no_longer_kept_on_learning_says_so_as_everywhere(client):
    """B-2453: Learning still said "That upload has expired" (Load, the journal's Load, Read it as a table, and the
    page), where every other import says it is no longer here."""
    from ap_coder.web import files

    for url, field in (("/learning/history/teach", "token"), ("/learning/journal/load", "token"),
                       ("/learning/journal/as-table", "token")):  # fmt: skip
        answer = post(client, url, {field: "gone"})
        assert answer.status_code == 400 and answer.json()["error"] == files.GONE, url
    for query in ("history=gone", "journal=gone"):
        page = client.get(f"/learning?{query}").text
        assert "expired" not in page and "That upload is no longer here" in page, query


def test_the_words_beside_a_load_button_say_load(client):
    """B-2454: Learning's message said "Check the columns below, then teach" beside "Load 1 line", and a GL accounts
    file with a guessed column "Check each below before you import" beside "Load GL accounts"."""
    past = _xlsx([["Vendor", "Description", "GL Code"], ["A", "B", "6100"]])
    answer = client.post("/learning/history/upload", headers=PAGE, files={"file": ("past.xlsx", past)})
    page = client.get(answer.json()["redirect"]).text
    assert "Check them, then load." in page and "then teach" not in page
    html, _token = _upload(client, "gl_accounts", [["Postal Code", "Company Name"], ["T5H 1L2", "Bracken"]])
    assert "Check each below before you load." in html and "before you import" not in html


def test_the_invoices_already_in_the_erp_are_named_as_their_list_is_when_loaded(client, store):
    """B-2455: Exports' message after a load said "2 ERP invoices known", for the list named "Invoices already in
    JD Edwards" (or "your ERP")."""
    html, token = _upload(client, "erp_register", PAGES["erp_register"][5])
    page = client.get(_import(client, "erp_register", token, html).json()["redirect"]).text
    assert "Invoices already in your ERP: 1 invoice on the list now." in page and "known." not in page


def test_a_needed_column_named_twice_is_picked_by_the_person_and_that_one_is_loaded(client, store):
    """B-2469: GL accounts with "Code" twice (a junk column first) said in green "found by its name" and loaded the
    junk column; so did a vendor list with "Vendor Name" twice; the choices offered pandas' "Code.1". The page says
    which name is there twice, picks none of them, offers each as the file names it and which ("Code (2nd)"), and the
    one picked is the one loaded."""
    for key, header, junk, real in (("gl_accounts", "Code", "ZZZ", "6010"),
                                    ("vendor_master", "Vendor Name", "ZZZ", "Acme Ltd")):  # fmt: skip
        field = SPECS[key].required[0].field
        html, token = _upload(client, key, [[header, "Description", header], [junk, "IT Hardware", real]])
        assert "Every column" not in html and f"Named twice in this file: “{header}”" in html, key
        assert _offered(html)[field] == "" and " data-imp-go disabled" in html, key
        picker = re.search(rf'<select name="col_{field}">(.*?)</select>', html, re.S).group(1)
        options = {label: value for value, label in re.findall(r'<option value="([^"]*)">([^<]*)</option>', picker)}
        assert {f"{header} (1st)", f"{header} (2nd)"} <= set(options) and f"{header}.1" not in options, options
        _url, url, _name, token_field, _page, _rows, _held = PAGES[key]
        refused = post(client, url, {token_field: token, f"col_{field}": ""})
        assert refused.status_code == 400, key
        loaded = post(client, url, {token_field: token, f"col_{field}": options[f"{header} (2nd)"]})
        assert loaded.status_code == 200 and loaded.json()["ok"], loaded.text
    assert [a["code"] for a in store.list_accounts("gl_accounts") if a["code"] in ("ZZZ", "6010")] == ["6010"]
    assert [v["display_name"] for v in store.master_vendors()] == ["Acme Ltd"]


def test_a_gl_account_list_with_an_ordinary_code_header_is_not_said_guessed(client):
    """B-2470: GL accounts headed "GL Code" (Past coding's and the GL map's own template header), "Account Number" or
    "GL Account" said "Guessed by a word in the header… check each"; they are names of the code, as "Code" is."""
    for header in ("GL Code", "Account Number", "GL Account"):
        html, _token = _upload(client, "gl_accounts", [[header, "Description"], ["6010", "IT Hardware"]])
        assert "Guessed by a word" not in html and "Every column" in html, header
        assert _offered(html)["code"] == header
    html, _token = _upload(client, "gl_accounts", [["Postal Code", "Company Name"], ["T5H 1L2", "Bracken"]])
    assert "Guessed by a word" in html


def test_past_coding_shows_one_verdict_and_its_way_back_says_choose_another_file(client):
    """B-2471: Learning showed a green "Read past_miss.xlsx: 1 line. Check the columns below, then load." above the
    amber "Not found by its name: GL account", and its button back said Cancel, where every other import shows one
    verdict and says "Choose another file"."""
    html, _token = _upload(client, "past_coding", [["Vendor", "Description"], ["Acme Ltd", "Paper"]])
    assert "Not found by its name: GL account." in html
    assert "Read list.xlsx" not in html and len(re.findall(r'class="flash (?:ok|warn|err)\b', html)) == 1
    assert "Choose another file</a>" in html and ">Cancel</a>" not in html


_IMPORT_WORDS = re.compile(r"Imported[: ]|Taught \d|Vendor master: \d|mapping rows? (imported|to import)|Not "
                           r"imported|othing was imported|Import [\w ]+ from CSV|\(imported\)")  # fmt: skip


def test_every_import_says_loaded_in_its_results_refusals_titles_and_buttons(client, store, jde):
    """B-2472: behind Load buttons the pages said "Imported: 12 added…", "Imported 8 POs…", "Vendor master: 10
    added", "Taught 10 past lines", "1 mapping row imported", "Not imported:" (but "Not loaded:" on JD Edwards files),
    "Import … from CSV or Excel" and "Vendor master from the ERP (imported)"; Exports' button was a bare Load. One
    pattern: "Loaded: N added, M updated", "Not loaded:", "Load <thing>"."""
    from ap_coder.bench import jde_exports as made

    for key in PAGES:
        html, token = _upload(client, key, PAGES[key][5])
        assert not _IMPORT_WORDS.search(html), (key, _IMPORT_WORDS.search(html))
        page = client.get(_import(client, key, token, html).json()["redirect"]).text
        assert not _IMPORT_WORDS.search(page), (key, _IMPORT_WORDS.search(page))
        assert key == "erp_register" or "Loaded: " in page, key
        assert "Load</button>" not in page, key
    assert "Load invoices</button>" in _upload(client, "erp_register", PAGES["erp_register"][5])[0]
    answer = client.post("/settings/jde/gl-map/upload", headers=PAGE,
                         files={"file": ("map.csv", b"GL Code,BU,Object\r\n6010,100,6010\r\n")})  # fmt: skip
    token = parse_qs(urlsplit(answer.json()["redirect"]).query)["gl_map"][0]
    shown = client.get(answer.json()["redirect"]).text
    assert "1 mapping row to load." in shown and not _IMPORT_WORDS.search(shown)
    page = client.get(post(client, "/settings/jde/gl-map/import", {"token": token}).json()["redirect"]).text
    assert "Loaded: 1 added, 0 updated." in page and not _IMPORT_WORDS.search(page)
    chart = (jde / made.CHART_FILE).read_bytes()
    for url in PICKERS.values():
        answer = client.post(url, files={"file": (made.CHART_FILE, chart)}, headers=PAGE)
        assert answer.status_code == 400 and answer.json()["error"].startswith("Not loaded: "), url
    refused = post(
        client,
        "/accounts/gl_accounts/import",
        {"file": _upload(client, "gl_accounts", [["Description"], ["Paper"]])[1]},
    )
    assert refused.json()["error"] == "Pick the column for: Code. Nothing was loaded."


def test_exports_names_the_invoices_already_in_the_erp_as_its_section_does(client, store):
    """B-2473: with JD Edwards in use Exports' section said "Invoices already in JD Edwards" but the file shown was
    "Invoices already in the ERP", the file box "The ERP's invoice list" and the duplicate audit "the ERP invoice
    register". One name, as B-2425 gave the section: JD Edwards' when it is in use, else "your ERP"."""
    from ap_coder.web.core import SHOW_JDE

    for shown, erp in (("1", "JD Edwards"), ("0", "your ERP")):
        store.set_setting(SHOW_JDE, shown)
        page = " ".join(client.get("/exports").text.split())
        assert "ERP invoice register" not in page and "The ERP&#39;s invoice list" not in page, erp
        assert "in the ERP" not in page.split('id="register"', 1)[1].split('id="audit"', 1)[0], erp
        assert f"the invoices already in {erp} when loaded" in page.split('id="audit"', 1)[1], erp
        html, _token = _upload(client, "erp_register", PAGES["erp_register"][5])
        pill = html.split('class="imp-is"', 1)[1].split("</span></span>", 1)[0]
        assert f"Invoices already in {erp}" in pill, (erp, pill)
        assert "already in the ERP" not in html.split('id="register"', 1)[1].split('id="audit"', 1)[0], erp


def test_every_import_page_offers_one_template(client):
    """B-2474: Purchase orders and Bank accounts offered two templates, the blank .xlsx of every import and, under
    Check the file, "Or start from a template with an example…" (.csv). One, as on every other page."""
    for key in PAGES:
        page = client.get(PAGES[key][4]).text
        assert len(re.findall(r"<a [^>]*template[^>]*download", page)) == 1, key
        assert "Or start from" not in page, key


def test_jd_edwards_work_with_order_details_as_it_comes_loads_with_no_column_picked_by_hand(client, store):
    """D-264: the pilot tester's open PO lines are Purchase Order Inquiry's "Work With Order Details" grid (P4310,
    W4310G) exported as it is: no quantity, the open amount as "Amount To Receive", "Client Code" and "Long
    Description" each twice. The page picks every column it needs itself, the first "Long Description" the line's
    (not left to pick, as a needed column named twice is elsewhere: B-2469); a line JD Edwards closed (999) is left
    out; a USD order's amounts are its foreign columns; each line is amount only, matched by its amount."""
    from decimal import Decimal

    from ap_coder.bench import jde_exports
    from tests.pdfs import one_row_po_lines

    lines = [*one_row_po_lines(), replace(one_row_po_lines()[0], line=Decimal("15"), closed=True),
             replace(one_row_po_lines()[0], order=40930, currency="USD", unit_cost=Decimal("4.20"))]  # fmt: skip
    data = jde_exports.order_details_xlsx(lines, short=True)
    answer = client.post("/purchase-orders/upload", files={"file": ("order_details.xlsx", data)}, headers=PAGE)
    redirect = answer.json()["redirect"]
    html, token = client.get(redirect).text, parse_qs(urlsplit(redirect).query)["file"][0]
    offered = _offered(html)
    assert offered["description"] == "Long Description" and offered["open_amount"] == "Amount To Receive"
    assert (offered["quantity"], offered["unit_price"], offered["amount"]) == ("", "", "")
    assert _import(client, "purchase_orders", token, html).status_code == 200
    po = store.purchase_order("40917")
    assert [(li["erp_line"], li["description"], li["amount"], li["amount_only"], li["open_amount"])
            for li in po["lines"]] == [("12.000", "LUNCH COOLER BAG NON-WOVEN 2C", 599.0, 1, 599.0),
                                       ("13.000", "COOLER BAG SETUP", 57.5, 1, 57.5),
                                       ("14.000", "DELIVERY CHARGE", 32.0, 1, 32.0)]  # fmt: skip
    usd = store.purchase_order("40930")
    assert usd["currency"] == "USD" and [(li["amount"], li["open_amount"]) for li in usd["lines"]] == [(420.0, 420.0)]


def test_jd_edwards_work_with_order_details_with_its_columns_added_loads_with_no_column_picked_by_hand(client, store):
    """D-264: the same grid with the columns the pilot tester added (67): the quantity and amount to receive, the unit,
    the unit cost, the account string beside its parts, the line's own tax, and the order's "Original" and "Related"
    numbers and lines. Each needed column is found by its own name, never another order's number or line; the
    description is "Line Description" (not the "Long Description" the grid has twice); the line keeps its tax."""
    from ap_coder.bench import jde_exports
    from tests.pdfs import ONE_ROW_ACCOUNT, one_row_po_lines

    data = jde_exports.order_details_xlsx(one_row_po_lines())
    answer = client.post("/purchase-orders/upload", files={"file": ("order_details.xlsx", data)}, headers=PAGE)
    redirect = answer.json()["redirect"]
    html, token = client.get(redirect).text, parse_qs(urlsplit(redirect).query)["file"][0]
    offered = _offered(html)
    assert {f: offered[f] for f in ("po_number", "line_number", "description", "quantity", "open_quantity", "uom",
                                    "unit_price", "amount", "open_amount", "account_number", "tax_flag", "tax_code",
                                    "tax_area")} == {
        "po_number": "Order Number", "line_number": "Line Number", "description": "Line Description",
        "quantity": "", "open_quantity": "Quantity To Receive", "uom": "UM", "unit_price": "Unit Cost",
        "amount": "Original Ordered Amount", "open_amount": "Amount To Receive", "account_number": "Account Number",
        "tax_flag": "Tax Y/N", "tax_code": "Tax Expl", "tax_area": "Tax Rate/Area"}  # fmt: skip
    assert _import(client, "purchase_orders", token, html).status_code == 200
    assert [p["po_number"] for p in store.purchase_orders()] == ["40917"]
    po = store.purchase_order("40917")
    assert [(li["erp_line"], li["description"], li["quantity"], li["open_quantity"], li["uom"], li["unit_price"],
             li["amount"], li["amount_only"]) for li in po["lines"]] == [
        ("12.000", "LUNCH COOLER BAG NON-WOVEN 2C", 100, 100, "EA", 5.99, 599.0, 0),
        ("13.000", "COOLER BAG SETUP", 1, 1, "EA", 57.5, 57.5, 0),
        ("14.000", "DELIVERY CHARGE", 1, 1, "EA", 32.0, 32.0, 0)]  # fmt: skip
    business_unit, code = ONE_ROW_ACCOUNT.split(".", 1)
    assert {(li["cost_center"], li["gl_code"], li["tax_flag"], li["tax_code"], li["tax_area"]) for li in po["lines"]} \
        == {(business_unit, code, "Y", "V", "CDNGST")}  # fmt: skip


# Supplier bank account numbers in a file's columns, a made-up account number (73104826) and transit (00012-004) in each
# (D-353: AP Coder keeps no supplier bank accounts, not even in an upload kept between its check and its load)
BANK_NUMBER = "73104826"
BANK_FILES = {
    "a supplier list widened with bank columns": (
        "suppliers.csv", [["Address Number", "Alpha Name", "Search Type", "Bank Transit Number", "Bank Account Number"],
                          ["20001", "Made-up Supply", "V", "00012-004", BANK_NUMBER]]),
    "bank accounts under JD Edwards' column names": (
        "banks.csv", [["AYAN8", "AYBKTP", "AYTNST", "AYCBNK"], ["20001", "V", "00012-004", BANK_NUMBER]]),
    "bank accounts under the grid's titles": (
        "address_banks.csv", [["Address Number", "Bank Transit Number", "Bank Account Number", "Control Digit"],
                              ["20001", "00012-004", BANK_NUMBER, "7"]]),
    "a file named for the bank accounts table": (
        "F0030_00001.csv", [["Ref", "Memo"], ["20001", f"pay to {BANK_NUMBER}"]]),
}  # fmt: skip
# Every upload of a page that takes a file of JD Edwards' data: (its route, the file types it takes)
BANK_ROUTES = {
    "/jde-files/suppliers/upload": ("csv", "xlsx"), "/jde-files/vouchers/upload": ("csv", "xlsx"),
    **{f"/jde-files/{card}/upload-table": ("csv", "xlsx") for card in ("orders", "terms", "areas", "companies",
                                                                        "receivers", "aai", "fiscal")},
    "/jde-files/chart/upload": ("xlsx",), "/jde-files/units/upload": ("xlsx",),
    "/jde-files/journal/upload": ("csv", "xlsx"), "/jde-files/workbook/upload": ("csv", "xlsx"),
    "/vendors/master/upload": ("csv", "xlsx"), "/purchase-orders/upload": ("csv", "xlsx"),
    "/accounts/gl_accounts/upload": ("csv", "xlsx"), "/accounts/cost_centers/upload": ("csv", "xlsx"),
    "/exports/register/upload": ("csv", "xlsx"), "/learning/history/upload": ("csv", "xlsx"),
}  # fmt: skip


def _as(kind: str, name: str, rows: list[list[str]]) -> tuple[str, bytes]:
    if kind == "csv":
        return name, "".join(",".join(row) + "\r\n" for row in rows).encode("utf-8")
    return name.rsplit(".", 1)[0] + ".xlsx", _xlsx(rows)


def _nowhere(store, folder, number: str) -> None:
    """``number`` in none of the database's files (the database, its log beside it) nor under ``folder``."""
    from pathlib import Path

    db = Path(store.path)
    for path in [*db.parent.glob(db.name + "*"), *(p for p in Path(folder).rglob("*") if p.is_file())]:
        assert number.encode() not in path.read_bytes(), path


@pytest.mark.parametrize("what", list(BANK_FILES))
def test_an_upload_holding_supplier_bank_account_numbers_is_kept_on_no_page_and_nothing_of_it_stays(
        client, store, tmp_path, monkeypatch, what):  # fmt: skip
    """B-3442: a bank accounts file dropped on one card of the JD Edwards files page or on another page's upload, and a
    supplier list widened with bank columns on any of them, were kept whole in the dashboard's database until loaded
    or an hour had passed: their account numbers in its file."""
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    (tmp_path / "temp").mkdir()
    name, rows = BANK_FILES[what]
    for route, kinds in BANK_ROUTES.items():
        for kind in kinds:
            answer = client.post(route, files={"file": _as(kind, name, rows)}, headers=PAGE)
            said = answer.json().get("error", "") if answer.status_code == 400 else ""
            assert said.startswith("Nothing of "), (route, kind, answer.status_code, answer.text)
            assert "AP Coder keeps no supplier bank accounts" in said and "python -m ap_coder jde import" in said
            if name.startswith("F0030"):
                assert "F0030" in said, (route, said)
            else:
                assert "Bank Account Number" in said or "AYCBNK" in said, (route, said)
    _nowhere(store, tmp_path / "temp", BANK_NUMBER)


def test_a_pulls_csv_files_keep_all_but_a_supplier_list_widened_with_bank_columns_said_not_kept(client, store):
    """B-3442: among several CSV files chosen together, a supplier list widened with bank columns was kept whole."""
    name, rows = BANK_FILES["a supplier list widened with bank columns"]
    terms = [["Payment Terms Code", "Description", "Net Days to Pay"], ["IM", "Made-up terms", "30"]]
    answer = client.post("/jde-files/workbook/upload", files=[("file", _as("csv", name, rows)),
                                                              ("file", _as("csv", "F0014_00001_P01.csv", terms))],
                         headers=PAGE)  # fmt: skip
    assert answer.status_code == 200, answer.text
    page = client.get(answer.json()["redirect"]).text
    assert "Nothing of suppliers.csv was kept" in page.replace("&#39;", "'")
    _nowhere(store, store.path.parent / "none", BANK_NUMBER)


def test_a_voucher_list_widened_with_a_bank_account_column_refused_by_its_card_is_loaded_as_its_refusal_says(
    client, store, tmp_path
):
    """B-3482: the card's refusal of a report with a bank account column says to load its folder with jde import, which
    "never takes those columns": that command left a voucher list so widened out whole as a bank file. It loads it,
    the column said not read, its numbers in no file of the data folder."""
    import contextlib

    from ap_coder.bench import jde_company
    from ap_coder.bench import jde_exports as made
    from ap_coder.ops import cli

    folder = tmp_path / "pull"
    (vouchers, *_rest) = made.pull_csvs(folder, jde_company.build(1, "small", 2024), part_rows=500)["vouchers"]
    lines = vouchers.read_bytes().decode("utf-8-sig").splitlines()
    wide = [f"{lines[0]},Vendor Bank Account", *(f"{line},{46207318 + n}" for n, line in enumerate(lines[1:]))]
    vouchers.write_bytes("\r\n".join([*wide, ""]).encode("utf-8-sig"))
    answer = client.post("/jde-files/vouchers/upload", files={"file": (vouchers.name, vouchers.read_bytes())},
                         headers=PAGE)  # fmt: skip
    said = answer.json().get("error", "") if answer.status_code == 400 else ""
    assert said.startswith("Nothing of ") and "Vendor Bank Account" in said, said
    assert "python -m ap_coder jde import FOLDER" in said and "never takes those columns" in said, said
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(["--db", str(store.path), "jde", "import", str(folder), "--only", "vouchers"])
    printed = out.getvalue()
    assert code == 0 and "Not read: the column Vendor Bank Account (bank accounts)" in printed, printed
    assert store.erp_register_count() > 0
    _nowhere(store, store.path.parent, "46207318")


@pytest.mark.parametrize("code", [None, "6ljvx47VZI96BaNk"], ids=["a random link code", "a link code holding bank"])
def test_the_companys_own_bank_accounts_list_still_loads_on_its_tab_and_is_none_of_jd_edwards_reports(
    client, store, monkeypatch, code
):
    """The Bank accounts tab of /accounts takes the company's own accounts (its template's columns), never a supplier
    bank file; the JD Edwards files page says it is none of its reports. B-3791: the workbook's answer is a link
    holding a random code, which may hold "bank" (once in about 80,000): what the answer says is looked at without
    it."""
    from ap_coder.core.store import Store
    from ap_coder.web.pages.accounts import BANK_TEMPLATE
    from ap_coder.web.pages.jde_workbook import CARD, KIND

    if code:  # (the code the workbook upload's answer carried on CI)
        kept = Store.keep_ephemeral
        monkeypatch.setattr(Store, "keep_ephemeral", lambda self, kind, *a, **k: kept(
            self, kind, *a, **({"token": code} if kind == KIND else {}), **k))  # fmt: skip

    for name, data in (("bank_accounts_template.csv", BANK_TEMPLATE.encode("utf-8-sig")),
                       ("our_banks.xlsx", _xlsx([[c.label for c in SPECS["bank_accounts"].columns],
                                                 ["CAD-OP", "Operating", "CAD", "003", "00012", "4417", "", "yes",
                                                  "yes"]]))):  # fmt: skip
        answer = client.post("/accounts/bank/upload", files={"file": (name, data)}, headers=PAGE)
        assert answer.status_code == 200, answer.text
        answer = client.post("/jde-files/workbook/upload", files={"file": (name, data)}, headers=PAGE)
        if name.endswith(".csv"):
            assert answer.status_code == 200, answer.text
            page = client.get(answer.json()["redirect"]).text.replace("&#39;", "'")
            assert "none of JD Edwards' reports" in page and "bank accounts" not in page.split("workbook-summary")[-1]
        else:
            link = parse_qs(urlsplit(answer.json().get("redirect", "")).query).get(CARD, [""])[0]
            assert code in (None, link), answer.text
            assert "bank" not in answer.text.replace(link, "").lower(), answer.text
    assert import_specs.own_banks([c.label for c in SPECS["bank_accounts"].columns])
    assert import_specs.own_banks(BANK_TEMPLATE.splitlines()[0].split(","))


def test_none_of_the_made_up_companys_reports_nor_its_workbook_is_taken_for_supplier_bank_accounts(tmp_path):
    from ap_coder.bench import jde_company
    from ap_coder.bench import jde_exports as made
    from ap_coder.web import files

    truth = jde_company.build(1, "small", 2024)
    made.pull_csvs(tmp_path, truth, part_rows=60)
    named = sorted(tmp_path.iterdir())
    assert len({p.name.split("_")[0] for p in named}) >= 11  # (and the vendor information list below: 12)
    for path in named:
        assert files.bank_refusal(path.name, path.read_bytes()) == "", path.name
    assert files.bank_refusal(made.MASTER_FILE, made.master_workbook_xlsx(truth)) == ""
    for name, data in ((made.VENDOR_INFO_FILE, made.vendor_info_xlsx(truth)),
                       (made.SUPPLIERS_FILE, made.suppliers_xlsx(truth)), (made.CHART_FILE, made.chart_xlsx(truth)),
                       (made.JOURNAL_FILE, made.journal_csv(truth))):  # fmt: skip
        assert files.bank_refusal(name, data) == "", name


@pytest.mark.parametrize("write_only", [False, True], ids=["shared strings", "inline strings"])
def test_a_workbooks_titles_are_looked_for_bank_columns_in_its_xml_never_opening_it_whole(monkeypatch, write_only):
    """B-3453: the look for supplier bank accounts in an uploaded workbook opened it whole with the spreadsheet
    library, every shared string read in: a workbook of 14 MB took the JD Edwards files page's upload from under a
    second to more than five, where the page's own survey reads only the sheets' XML (D-271). Its first rows are read
    so too."""
    from ap_coder.web import files

    def book(second: list[list[str]]) -> bytes:
        made = openpyxl.Workbook(write_only=write_only)
        first = made.create_sheet("Terms") if write_only else made.active
        if not write_only:
            first.title = "Terms"
        for row in [["Payment Terms Code", "Description", "Net Days to Pay"], ["IM", "Made-up terms", 30]]:
            first.append(row)
        other = made.create_sheet("Banks")
        for row in second:
            other.append(row)
        out = io.BytesIO()
        made.save(out)
        return out.getvalue()

    banks = book([["Made-up bank list"], [], ["Address Number", "Bank Transit Number", "Bank Account Number"],
                  [20001, "00012-004", BANK_NUMBER]])  # fmt: skip
    plain = book([["Address Number", "Alpha Name"], [20001, "Made-up Supply"]])

    def opened_whole(*_args, **_kwargs):
        raise AssertionError("the workbook was opened whole")

    monkeypatch.setattr(openpyxl, "load_workbook", opened_whole)
    said = files.bank_refusal("pull.xlsx", banks)
    assert "its columns Bank Transit Number and Bank Account Number on its sheet Banks hold" in said, said
    assert files.bank_refusal("pull.xlsx", plain) == ""


# A cash account described as a bank account, as a chart sorted by its objects starts (B-3457): a data cell, never a
# column's title; "Transit" and "Account" are two cells side by side on one data row
BANK_WORDS = (["Bank Account"], ["BANK ACCOUNT"], ["Bank Acct"], ["Bank Acct."], ["IBAN"], ["Transit", "Account"])


def _with_words(titles: list[str], rows: list[list[str]], line: int, words: list[str]) -> list[list[str]]:
    """``titles`` above ``rows`` (repeated to 20 when fewer), ``words`` in the cells of file line ``line`` (the titles
    are line 1) from its description's column on."""
    rows = [list(row) for row in (rows * 20)[: max(20, len(rows))]]
    at = next(n for n, title in enumerate(titles) if "Desc" in title or "Name" in title)
    rows[line - 2][at : at + len(words)] = words
    return [titles, *rows]


def test_a_data_cell_reading_like_a_bank_column_is_never_taken_for_a_column_of_supplier_bank_accounts(client, store):
    """B-3457: every one of the first twenty rows of a file was read as column titles, so a chart, a GL accounts list,
    a G/L lines file or a purchase order file with a description "Bank Account" (or IBAN...) near its top was refused
    as holding supplier bank accounts, its words saying to take out a column it does not have."""
    from ap_coder.bench import jde_company
    from ap_coder.bench import jde_exports as made
    from ap_coder.web import files

    truth = jde_company.build(1, "small", 2024)
    raw = made.pull_rows(truth)
    kinds = ("chart", "gl_lines", "purchase_orders", "vouchers", "payment_terms", "tax_areas")
    reports = {key: made.report(key, raw[key], display=True) for key in kinds}
    reports["gl_accounts"] = (["Account", "Description"], [[str(4100 + n), "Office supplies"] for n in range(20)])
    reports["cost_centers"] = (["Code", "Description"], [[str(300 + n), "Warehouse"] for n in range(20)])
    for key, (titles, rows) in reports.items():
        rows = [["" if cell is None else str(cell) for cell in row] for row in rows]
        for line in (2, 4, 19):
            for words in BANK_WORDS:
                every = _with_words(titles, rows, line, words)
                for name, data in (_as("csv", f"{key}.csv", every), _as("xlsx", f"{key}.csv", every)):
                    assert files.bank_refusal(name, data) == "", (key, name, line, words)

    chart_titles, chart_rows = reports["chart"]
    chart = _xlsx(_with_words(chart_titles, [[str(c) for c in row] for row in chart_rows], 2, ["Bank Account"]))
    for route in ("/jde-files/chart/upload", "/jde-files/workbook/upload"):
        answer = client.post(route, files={"file": ("F0901_00001.xlsx", chart)}, headers=PAGE)
        assert answer.status_code == 200, (route, answer.text)
        assert "Nothing of" not in client.get(answer.json()["redirect"]).text, route
    listed = b"Account,Description\r\n1010,Bank Account\r\n"
    answer = client.post("/accounts/gl_accounts/upload", files={"file": ("gl_accounts.csv", listed)}, headers=PAGE)
    assert answer.status_code == 200, answer.text


# A supplier list's and a voucher list's bank account number under titles other than Oracle's own (B-3460)
OTHER_BANK_TITLES = ("Supplier Bank Account Number", "Vendor Bank Account", "Payee Bank Account", "EFT Account Number",
                     "Bank Account Number (CBNK)", "Supplier EFT Bank Acct")  # fmt: skip
# The company's own G/L bank account a voucher is paid from (data item GLBA), in a voucher list: never a supplier's
GL_BANK_TITLES = ("G/L Bank Account", "G/L Bank Account Number", "GL Bank Account", "G/L Bank Acct")


@pytest.mark.parametrize("title", OTHER_BANK_TITLES)
def test_a_list_widened_with_a_bank_account_number_under_another_title_is_kept_on_no_page(client, store, title):
    """B-3460: the look for supplier bank accounts matched a title's whole spelling, so a supplier list or a voucher
    list widened with "Supplier Bank Account Number", "Bank Account Number (CBNK)"... was kept with its numbers."""
    suppliers = [["Address Number", "Alpha Name", "Search Type", title], ["20001", "Made-up Supply", "V", "6620418"]]
    vouchers = [["Document Number", "Doc Type", "Doc Co", "Pay Item", "Supplier Number", "Invoice Number",
                 "Gross Amount", title],
                ["7001", "PV", "00001", "001", "20001", "MU-88", "412.50", "6620418"]]  # fmt: skip
    assert import_specs.bank_columns(suppliers[0]) == [title]
    for route, rows in (("/jde-files/suppliers/upload", suppliers), ("/vendors/master/upload", suppliers),
                        ("/jde-files/vouchers/upload", vouchers), ("/exports/register/upload", vouchers)):  # fmt: skip
        for kind in ("csv", "xlsx"):
            answer = client.post(route, files={"file": _as(kind, "list.csv", rows)}, headers=PAGE)
            said = answer.json().get("error", "") if answer.status_code == 400 else ""
            assert said.startswith("Nothing of ") and f"its column {title} " in said, (route, kind, answer.text)
    _nowhere(store, store.path.parent / "none", "6620418")


def test_no_title_a_reader_loads_nor_a_made_up_export_has_is_taken_for_a_supplier_bank_account():
    """B-3460: a title holding "bank account" anywhere is a bank account number, but never one a reader of AP Coder
    loads (every spec's names, but the company's own bank accounts', a list judged whole: ``own_banks``), nor JD
    Edwards' reports' and grids' as the made-up company's exports title them, nor the voucher's G/L bank account."""
    from ap_coder.bench import jde_exports as made
    from ap_coder.coding import vendor_info
    from ap_coder.coding.vendors import MASTER_ALIASES

    titles = {name for key, spec in SPECS.items() if key != "bank_accounts"
              for column in spec.columns for name in (column.header, column.label, *column.names)}  # fmt: skip
    titles |= {name for marks in import_specs.JDE_MARKS.values() for name in marks}
    titles |= {name for fields in made.BUILD_SHEET.values() for field, title in fields for name in (field, title)}
    titles |= set(made.DD_TITLES.values()) | set(GL_BANK_TITLES)
    titles |= {
        name
        for table in (MASTER_ALIASES, vendor_info.IN_MASTER, vendor_info.COLUMNS)
        for field, names in table.items()
        for name in (field, *([names] if isinstance(names, str) else names))
    }
    assert [title for title in sorted(titles) if import_specs.bank_columns(["Supplier Number", title])] == []
    assert [title for title in sorted(titles) if import_specs.bank_title(title)] == []
    assert import_specs.bank_columns(["Document Number", "Supplier Number", *GL_BANK_TITLES]) == []
    assert not import_specs.bank_header(["Document Number", "Supplier Number", *GL_BANK_TITLES])


# JD Edwards' supplier bank accounts (F0030) as they come out of it, and a supplier list widened with a bank column,
# made-up numbers (B-3462)
SUPPLIER_BANK_FILES = {
    "by JD Edwards' column names": [["AYAN8", "AYBKTP", "AYTNST", "AYCBNK"], ["20001", "V", "00417-221", "55120398"]],
    "with the table's name": [["F0030.AYAN8", "F0030.AYTNST", "F0030.AYCBNK"], ["20001", "00417-221", "55120398"]],
    "by the form's titles": [["Address Number", "Bank Transit Number", "Bank Account Number", "Control Digit"],
                             ["20001", "00417-221", "55120398", "4"]],
    "a supplier list with a bank column": [["Address Number", "Alpha Name", "Search Type", "Bank Account Number"],
                                           ["20001", "Made-up Supply", "V", "55120398"]],
}  # fmt: skip


@pytest.mark.parametrize("what", list(SUPPLIER_BANK_FILES))
def test_supplier_bank_accounts_dropped_on_the_bank_accounts_tab_or_the_statements_page_are_kept_nowhere(
        client, store, what):  # fmt: skip
    """B-3462: the Bank accounts tab of /accounts and the Statements page looked at no upload for supplier bank
    accounts, so JD Edwards' supplier bank accounts dropped there by mistake were kept for up to an hour."""
    rows = SUPPLIER_BANK_FILES[what]
    for route in ("/accounts/bank/upload", "/statements/upload"):
        for kind in ("csv", "xlsx"):
            answer = client.post(route, files={"file": _as(kind, "banks.csv", rows)}, headers=PAGE)
            said = answer.json().get("error", "") if answer.status_code == 400 else ""
            assert said.startswith("Nothing of banks."), (route, kind, answer.status_code, answer.text)
            assert "AP Coder keeps no supplier bank accounts" in said and (
                "Bank Account Number" in said or "AYCBNK" in said
            )
    assert (
        "your company's own bank accounts"
        in client.post("/accounts/bank/upload", files={"file": _as("csv", "banks.csv", rows)}, headers=PAGE).json()[
            "error"
        ]
    )
    _nowhere(store, store.path.parent / "none", "55120398")


def test_the_companys_own_bank_accounts_and_a_statement_printing_its_remit_to_bank_still_load(client, store):
    """B-3462: the company's own list loads on its tab as before: by its template, with a column of its own beside
    them, under title lines, and named F0030 (that table holds the company's own G/L bank accounts too); a supplier's
    statement printing the supplier's own remit-to bank details above its columns loads on the Statements page."""
    from ap_coder.web.pages.accounts import BANK_TEMPLATE

    titles, row = [line.split(",") for line in BANK_TEMPLATE.splitlines()]
    for name, rows in (("own.csv", [titles, row]), ("own.csv", [[*titles, "Notes"], [*row, "Main account"]]),
                       ("own.csv", [["Made-up Co. bank accounts"], [""], titles, row]),
                       ("F0030_own.csv", [titles, row]),
                       ("own.csv", [["Code", "Name", "Currency", "Institution", "Transit", "Bank Account Number"],
                                    ["CAD-OP", "Operating", "CAD", "003", "00012", "4417"]])):  # fmt: skip
        for kind in ("csv", "xlsx"):
            answer = client.post("/accounts/bank/upload", files={"file": _as(kind, name, rows)}, headers=PAGE)
            assert answer.status_code == 200, (rows, kind, answer.text)
    remit = "Made-up Bank, Transit 00417-221, Bank Account Number 55120398"
    for kind, lines in (("csv", [[remit.replace(",", " /")]]), ("xlsx", [["Remit to:", remit]])):
        statement = [["Made-up Supply Ltd. statement of account"], *lines, ["Invoice No", "Date", "Amount"],
                     ["MU-4410", "2026-10-02", "318.40"], ["MU-4418", "2026-10-09", "92.15"]]  # fmt: skip
        answer = client.post("/statements/upload", files={"file": _as(kind, "statement.csv", statement)}, headers=PAGE)
        assert answer.status_code == 200 and "&file=" in answer.json()["redirect"], (kind, answer.text)


def test_a_list_in_titles_no_reader_knows_is_looked_at_in_its_titles_never_in_a_description_under_them(client, store):
    """B-3464: a list whose titles no reader of AP Coder knows ("Dept", "Desc") with codes of letters had each of its
    first rows read as column titles, so a cost center described "Bank account reconciliation" was refused as a
    column of supplier bank accounts; its titles are the row the page's reader takes (a title line above them is
    passed when the row under it names more columns), and a bank file under such titles is still refused."""
    from ap_coder.web import files

    for route, rows in (("/accounts/cost_centers/upload", [["Dept", "Desc"], ["ADMIN", "Bank account reconciliation"],
                                                           ["SHOP", "Shop floor"]]),
                        ("/accounts/gl_accounts/upload", [["Object", "Description"],
                                                          ["CASH-OP", "Bank Account - Operating"],
                                                          ["OFFICE", "Office supplies"]])):  # fmt: skip
        for kind in ("csv", "xlsx"):
            answer = client.post(route, files={"file": _as(kind, "list.csv", rows)}, headers=PAGE)
            assert answer.status_code == 200, (route, kind, answer.text)
    titled = [["Made-up Co.", "supplier banks"], ["Vendor", "Bank Transit Number", "Bank Account Number"],
              ["Made-up Supply", "00012-004", "55120398"]]  # fmt: skip
    for kind in ("csv", "xlsx"):
        said = files.bank_refusal(*_as(kind, "banks.csv", titled))
        assert "its columns Bank Transit Number and Bank Account Number" in said, (kind, said)
