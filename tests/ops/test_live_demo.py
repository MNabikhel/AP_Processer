"""The live demo (ap_coder/ops/live_demo.py, scripts/demo.bat, docs/DEMO_RUN_SHEET.md): a new demo folder opens ready,
its sample PDFs are really read, one line is corrected, the supplier's next invoice comes out right, the export is
Excel, and the demo starts again; an ordinary data folder has none of it."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ap_coder.core.store import APPROVED, REVIEW
from ap_coder.ops import live_demo
from ap_coder.web.app import create_app
from ap_coder.web.core import first_run
from tests.browser import browser_on, settle
from tests.conftest import ROOT
from tests.pdfs import pdf_bytes
from tests.web.test_web_invoice import form_of
from tests.webclient import PAGE


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("AP_PRIVATE_DIR", str(tmp_path / "APCoder-demo"))
    monkeypatch.setenv("AP_USER_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("AP_REVIEWER", "Demo reviewer")
    monkeypatch.delenv("AP_DEMO_MODELS", raising=False)
    return tmp_path / "APCoder-demo" / "ap_coder.db"


@pytest.fixture
def demo(folder, monkeypatch):
    monkeypatch.setenv("AP_DEMO", "1")
    store = first_run(folder, server=False)
    app = create_app(store=store, start_reader=False)  # its own settings, as demo.bat's start has them
    return app, TestClient(app, base_url="http://localhost"), store


def _menu(page: str) -> list[str]:
    return re.findall(r'class="nav-link[^"]*" title="([^"]+)"', page)


def _add(app, client):
    answer = client.post("/demo/samples", headers=PAGE).json()
    assert answer["ok"], answer
    assert app.state.jobs.get("process").wait(120)


def _codes(store, number):
    found = next(i for i in store.list_invoices() if i["invoice_number"] == number)
    return found["id"], [li["predicted_gl_code"] for li in store.get_invoice(found["id"])["ai_output"]["line_items"]]


def test_a_new_demo_folder_opens_on_its_one_path_with_nothing_to_set_up(demo):
    _, client, store = demo
    start = client.get("/")
    assert start.url.path == "/process" and "Add the sample invoices" in start.text
    assert _menu(start.text) == ["To review", "Add invoices", "Exports"]
    assert "Demo reviewer" in start.text and "made-up data" in start.text
    for hidden in ("JD Edwards", "Purchase orders", "LM Studio", "Getting started", "Invoices folder"):
        assert hidden not in start.text, hidden
    lines = len(list(csv.DictReader(live_demo.HISTORY_FILE.open(encoding="utf-8"))))
    assert store.history_count() == lines and f"sample history of {lines} past invoice lines" in start.text
    assert not store.has_invoices()  # nothing is there before it is read


def test_the_run_sheet_from_the_sample_invoices_to_excel_and_back_to_the_beginning(demo):
    openpyxl = pytest.importorskip("openpyxl")
    app, client, store = demo
    _add(app, client)
    waiting = store.list_invoices(REVIEW)
    assert len(waiting) == len(live_demo.FIRST) == 8
    for invoice in waiting:  # read from the PDF, never from an answer kept with it: the local reader coded it
        kept = store.get_invoice(invoice["id"])
        assert kept["meta"]["inference"]["model"] == "local reader (no AI model)" and not kept["meta"].get("demo")
    queue = client.get("/review").text
    assert (
        "Ready · 6" in queue and "Needs attention · 2" in queue and "Overdue" not in queue and "past due" not in queue
    )

    # the monitor has no account; picked and approved, the supplier's next invoice has it
    pacific, codes = _codes(store, "PO-77120")
    assert codes == ["6000", "UNASSIGNED", "6000"]
    assert client.post("/demo/samples", headers=PAGE).json().get("ok") is not True  # not before it is approved

    def corrected(rows):
        rows[1]["predicted_gl_code"] = "6010"
        return rows

    assert client.post(f"/review/{pacific}/approve", data=form_of(store, pacific, corrected), headers=PAGE).json()["ok"]
    assert "Add its next invoice" in client.get("/process").text
    _add(app, client)
    second, codes = _codes(store, "PO-77311")
    assert codes == ["6000", "6000", "6010"]
    card = client.get("/process").text  # B-4302: it pointed at the exports before this invoice was approved
    assert "Open PO-77311 in the review queue" in card and "Go to Exports" not in card
    assert client.post(f"/review/{second}/approve", data=form_of(store, second), headers=PAGE).json()["ok"]
    assert "Go to Exports" in client.get("/process").text

    page = client.get("/exports").text
    assert "Excel workbook" in page and "JD Edwards" not in page
    made = client.post("/exports/create", data={"fmt": "xlsx", "ids": [str(pacific), str(second)]}, headers=PAGE).json()
    batch = re.search(r"batch=(\d+)", made["redirect"]).group(1)
    book = openpyxl.load_workbook(io.BytesIO(client.get(f"/exports/batches/{batch}/download?fmt=xlsx").content))
    assert {r[0]: r[3] for r in book["By GL account"].iter_rows(min_row=2, values_only=True) if r[0]} == {
        "2310": 247.9, "6000": 3192.88, "6010": 2112.18}  # fmt: skip

    # twice over, the same demo again
    for _ in range(2):
        assert client.post("/demo/restart", headers=PAGE).json()["ok"]
        assert not store.has_invoices() and not store.export_batches() and store.history_count() == 33
        assert not list((store.path.parent / "invoices").glob("*.pdf"))
        assert "Add the sample invoices" in client.get("/").text
        _add(app, client)
        assert _codes(store, "PO-77120")[1] == ["6000", "UNASSIGNED", "6000"]


def test_the_demos_workbook_starts_with_what_a_person_looks_for_and_its_totals_tie_to_the_invoices(demo):
    """D-448, the file opened in front of everyone: vendor and invoice first, no empty or technical column, and the
    same total to the cent on its three sheets, a row for each currency."""
    openpyxl = pytest.importorskip("openpyxl")
    app, client, store = demo
    for stem in ("laurentides_QC_TPS_TVQ_SIL-4471", "montroyal_QC_TPS_TVQ_ACMR-2026-1187",
                 "northwind_ON_HST_CN-2026-0047", "cascade_US_SalesTax_INV-30981"):  # fmt: skip
        _upload(app, client, (f"{stem}.pdf", (live_demo.SAMPLES / f"{stem}.pdf").read_bytes()))
    for invoice in store.list_invoices(REVIEW):
        coding = store.get_invoice(invoice["id"])["ai_output"]
        if invoice["currency"] == "USD":  # what a document says is never a formula
            coding = {**coding, "vendor_name": "=1+1 Ltd."}
        store.approve_invoice(invoice["id"], coding, "Sam")
    ids = [str(i["id"]) for i in store.list_invoices(APPROVED)]
    made = client.post("/exports/create", data={"fmt": "xlsx", "ids": ids}, headers=PAGE).json()
    batch = re.search(r"batch=(\d+)", made["redirect"]).group(1)
    book = openpyxl.load_workbook(io.BytesIO(client.get(f"/exports/batches/{batch}/download?fmt=xlsx").content))

    assert book.sheetnames == ["Invoices", "GL lines", "By GL account"]
    due = {"CAD": 0, "USD": 0}  # in cents, from the invoices themselves
    for i in ids:
        final = store.get_invoice(int(i))["final_output"]
        due[final["currency"]] += round(final["grand_total"] * 100)
    for ws, total in zip(book.worksheets, ("Total", "Amount", "Amount"), strict=True):
        heads, *rows = [list(r) for r in ws.iter_rows(values_only=True)]
        assert heads[0] == ("GL account" if ws.title == "By GL account" else "Vendor")
        assert not {"Batch", "AP Coder #", "Pay from", "Pay from GL", "Second approver"} & set(heads)
        body, last = rows[:-2], rows[-2:]
        assert all(any(r[n] not in (None, "") for r in body) for n in range(len(heads))), ws.title  # none empty
        said = {r[heads.index("Currency")]: round(r[heads.index(total)] * 100) for r in last}
        assert said == due and all("Total" in r for r in last), ws.title
        for currency, cents in due.items():
            added = sum(round(r[heads.index(total)] * 100) for r in body if r[heads.index("Currency")] == currency)
            assert added == cents, (ws.title, currency)
        assert ws.auto_filter.ref.endswith(str(len(rows) - 1)) and ws.freeze_panes == "A2"  # a sort leaves the totals
        assert not [c.coordinate for row in ws.iter_rows() for c in row if c.data_type == "f"]
    invoices = book["Invoices"]
    column = {c.value: c.column for c in invoices[1]}
    shown = {invoices.cell(n, column["Invoice #"]).value: n for n in range(2, invoices.max_row - 1)}
    credit = invoices.cell(shown["CN-2026-0047"], column["Total"])
    assert credit.value == -2316.5 and credit.number_format == "#,##0.00"
    assert isinstance(invoices.cell(shown["CN-2026-0047"], column["Invoice date"]).value, dt.datetime)
    vendors = {r[0] for r in invoices.iter_rows(min_row=2, values_only=True)}
    assert {"Agence Créative Mont-Royal", "=1+1 Ltd."} <= vendors


def test_the_demos_pages_show_no_figure_from_three_lines_and_no_setup_of_the_enterprise_parts(demo):
    """B-3936, seen giving the demo: "Coding accuracy 100.0%" right after a line had to be filled in, "about 10 minutes
    of review" (a rule of thumb) beside a measured time, a Reading tools button about LM Studio, exports for an ERP."""
    app, client, store = demo
    _add(app, client)
    pacific, _ = _codes(store, "PO-77120")
    invoice = client.get(f"/review/{pacific}").text
    assert "Line 2: no GL account yet" in invoice  # (the page itself, not an error)
    assert "Reading tools" not in invoice and "LM Studio" not in invoice and "JD Edwards" not in invoice

    def coded(rows):
        rows[1]["predicted_gl_code"] = "6010"
        return rows

    assert client.post(f"/review/{pacific}/approve", data=form_of(store, pacific, coded), headers=PAGE).json()["ok"]
    queue = client.get("/review").text
    assert "7 invoices waiting" in queue and "Approved today" in queue
    for hidden in ("Coding accuracy", "Coding memory", "of review", "AI model"):
        assert hidden not in queue, hidden
    made = client.post("/exports/create", data={"fmt": "xlsx", "ids": [str(pacific)]}, headers=PAGE).json()
    exports = client.get(made["redirect"]).text
    assert "ERP" not in re.sub(r"(?s)<!--.*?-->", "", exports)
    assert 0 < exports.index("See the time saved") < exports.index('id="ready"')  # on the first screen, not below it


def _upload(app, client, *files: tuple[str, bytes]) -> dict:
    """A viewer's own files put in on Add invoices, read: what the card says once done."""
    answer = client.post("/process/upload", files=[("files", f) for f in files], headers=PAGE).json()
    assert answer["ok"], answer
    assert app.state.jobs.get("process").wait(300)  # (scans on a busy machine)
    return client.get("/process/status").json()


OWN = ("Maple Fork Supply Ltd.", "12 Mill Road, Guelph, ON N1H 2A1", "INVOICE", "Invoice No: MF-2041",
       "Invoice Date: 2026-12-10", "Bill to: Fabrikam Canada Ltd., Mississauga, ON",
       "Description    Qty    Unit Price    Amount", "Safety vests    10    12.50    125.00", "Subtotal: 125.00",
       "HST 13%: 16.25", "Total: 141.25")  # fmt: skip


def _shown(page: str) -> str:
    return re.sub(r"(?s)<!--.*?-->|<script.*?</script>", "", page)


def test_a_viewers_own_invoice_is_checked_with_no_word_about_jd_edwards_or_an_erp(demo):
    """B-3953: "This vendor is not in the vendor list imported from the ERP" was the first thing said of any invoice a
    viewer handed over, on the queue and on its screen, with "set it up in JD Edwards" once the vendor was added."""
    import pymupdf

    app, client, store = demo
    _upload(app, client, ("mine.pdf", pdf_bytes(*OWN)))
    (invoice,) = store.list_invoices(REVIEW)
    for added in (False, True):
        if added:
            form = {**form_of(store, invoice["id"]), "name": "Maple Fork Supply Ltd."}
            answer = client.post(f"/review/{invoice['id']}/vendor", data=form, headers=PAGE).json()
            assert answer["ok"] and "JD Edwards" not in str(answer), answer
        said = "added to the vendor list from the review screen" if added else "This vendor is not in the vendor list"
        page, queue = client.get(f"/review/{invoice['id']}").text, client.get("/review").text
        assert said in page and (added or said in queue)
        for text in (_shown(page), _shown(queue)):
            assert not re.search(r"JD Edwards|LM Studio|\bERP\b", text), re.findall(r".{60}(?:JD Edwards|ERP).*", text)

    def coded(rows):
        return [{**row, "predicted_gl_code": "6000"} for row in rows]

    # approved with a reason, as any vendor nobody set up: the approved list, the invoice and the export say none either
    form = form_of(store, invoice["id"], coded)
    bar = client.post(f"/review/{invoice['id']}/check", data=form, headers=PAGE).json()["sections"]["bar"]
    form |= {"override": re.search(r'name="override" value="(\w+)"', bar)[1], "override_reason": "A sample to try"}
    assert client.post(f"/review/{invoice['id']}/approve", data=form, headers=PAGE).json()["ok"]
    for address in ("/review?tab=approved", f"/review/{invoice['id']}", "/exports", "/time-saved"):
        text = _shown(client.get(address).text)
        assert not re.search(r"JD Edwards|LM Studio|\bERP\b", text), (address, re.findall(r".{60}\bERP.*", text))
    made = client.post("/exports/create", data={"fmt": "xlsx", "ids": [str(invoice["id"])]}, headers=PAGE).json()
    assert made["ok"], made
    stamped = client.get(f"/review/{invoice['id']}/approved.pdf").content  # (B-3956) its stamp said "ERP batch 1"
    with pymupdf.open(stream=stamped, filetype="pdf") as doc:
        text = "".join(p.get_text() for p in doc)
    assert "export batch 1" in text and not re.search(r"JD Edwards|LM Studio|\bERP\b", text), text


def test_a_viewers_damaged_file_and_one_with_no_amounts_say_so_and_the_demo_still_starts_again(demo):
    """B-3950 and B-3951: a PDF cut off, its totals lost, read "0.00, All adds up" with only a line to code."""
    app, client, store = demo
    whole = (live_demo.SAMPLES / "northwind_ON_HST_NW-2026-0912.pdf").read_bytes()
    snap = _upload(app, client, ("cut.pdf", whole[: len(whole) * 6 // 10]), ("note.pdf", pdf_bytes(*OWN[:7])),
                   ("empty.pdf", b""))  # fmt: skip
    assert "empty.pdf can't be opened as a PDF" in " ".join(line["text"] for line in snap["lines"])
    assert "empty.pdf: empty.pdf" not in " ".join(line["text"] for line in snap["lines"])  # B-3954: named once
    pages = {i["file_name"]: client.get(f"/review/{i['id']}").text for i in store.list_invoices(REVIEW)}
    assert "looks cut off (its end is missing" in pages["cut.pdf"]
    assert "very amount is 0.00: none could be read" in pages["note.pdf"] and "All adds up" not in pages["note.pdf"]
    assert client.post("/demo/restart", headers=PAGE).json()["ok"]
    assert not store.has_invoices() and "Add the sample invoices" in client.get("/").text


def test_the_demo_is_said_in_the_words_of_somebody_seeing_it_for_the_first_time(demo):
    """B-3970, B-3971 and D-443, seen on a projector: "1 need attention", a supplier's name without the accent its
    invoice prints, an export called a batch; the accounts and the tax check a long scroll down the review screen."""
    app, client, store = demo
    _add(app, client)
    names = {i["vendor_name"] for i in store.list_invoices()}
    assert "Agence Créative Mont-Royal" in names and "2 need attention" in client.get("/review").text
    pacific, _ = _codes(store, "PO-77120")
    page = client.get(f"/review/{pacific}").text
    assert "data-folded-first" in page  # (the menu as icons, on this screen only)
    order = ['data-live="checks"', 'data-grid="lines"', 'data-live="taxcheck"', 'data-field="vendor_name"',
             'data-grid="taxes"']  # fmt: skip
    assert [page.count(part) for part in order] == [1] * 5
    assert sorted(order, key=page.index) == order  # every part still there, the lines and the tax check first

    def coded(rows):
        rows[1]["predicted_gl_code"] = "6010"
        return rows

    assert client.post(f"/review/{pacific}/approve", data=form_of(store, pacific, coded), headers=PAGE).json()["ok"]
    queue = client.get("/review").text
    assert "1 needs attention" in queue and "data-folded-first" not in queue
    made = client.post("/exports/create", data={"fmt": "xlsx", "ids": [str(pacific)]}, headers=PAGE).json()
    exports = re.sub(r"(?s)<!--.*?-->|<[^>]+>", " ", client.get(made["redirect"]).text)
    assert "Past exports" in exports and "Undo this export" in exports and "Export 1 is ready" in exports
    assert not re.search(r"(?i)\bbatch(es)?\b|\bZIP\b", exports)
    approved = client.get(f"/review/{pacific}").text  # B-3975: the approved invoice said "batch", the page "export"
    assert "Exported in export 1" not in approved and "In export 1: to correct it, undo the export on" in approved
    assert client.post("/exports/batches/1/undo", headers=PAGE).json()["ok"]
    assert "Export 1 is not" in client.post("/exports/batches/1/undo", headers=PAGE).text
    assert "Export 1 was undone" in client.get("/exports/batches/1/download?fmt=xlsx").text


@pytest.mark.slow
def test_in_a_browser_the_lines_and_the_tax_check_are_on_a_projectors_screen(demo, chromium):
    """D-443: at 1280 and 1366 the corrected invoice's lines show without scrolling, one click then shows its Tax
    check with them, and no sample invoice has a description, an amount or a price cut off. B-3972: the upload button
    stands clear of the box above it."""
    app, client, store = demo
    _add(app, client)
    pacific, _ = _codes(store, "PO-77120")
    top_and_foot = "(e) => {const r = e.getBoundingClientRect(); return [r.top, r.bottom];}"
    cut = """() => [...document.querySelectorAll(".inv-lines td:not(.c-gl) input, .inv-lines textarea")].filter((e) =>
        e.getClientRects().length && e.scrollWidth > e.clientWidth + 1).map((e) => [e.name, e.value])"""
    with browser_on(chromium, app) as (browser, base):
        for width, height in ((1280, 720), (1366, 768)):
            page = browser.new_page(viewport={"width": width, "height": height})
            for invoice in store.list_invoices():
                page.goto(f"{base}/review/{invoice['id']}")
                settle(page)
                assert page.evaluate(cut) == [], (width, invoice["invoice_number"])
                assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
            page.goto(f"{base}/review/{pacific}")
            settle(page)
            _, foot = page.locator("[data-grid=lines]").evaluate(top_and_foot)
            assert foot <= page.locator(".inv-actionbar").evaluate(top_and_foot)[0]
            page.get_by_text("Line 2: no GL account yet").first.click()
            page.wait_for_timeout(600)  # the page scrolls to the line, smoothly
            top, _ = page.locator("[data-grid=lines]").evaluate(top_and_foot)
            _, foot = page.locator("[data-live=taxcheck] tbody tr").nth(1).evaluate(top_and_foot)  # GST, then PST
            assert top >= 0 and foot <= page.locator(".inv-actionbar").evaluate(top_and_foot)[0]
            page.goto(f"{base}/review")
            settle(page)
            clear = """() => [...document.querySelectorAll(".c-status:has(.why) > :first-child")].map((e) =>
                e.getBoundingClientRect().top - e.closest(".rq-row").getBoundingClientRect().top)"""
            assert len(page.evaluate(clear)) == 2 and min(page.evaluate(clear)) >= 4  # B-3973
            page.goto(f"{base}/process")
            settle(page)
            _, box = page.locator("#dropzone").evaluate(top_and_foot)
            assert page.locator("#upload-go").evaluate(top_and_foot)[0] >= box + 8


@pytest.mark.slow
def test_in_a_browser_a_click_too_early_or_on_the_way_does_not_lose_the_presenter(demo, chromium):
    """B-4300: a click on a button before the page's scripts had loaded (Approve pressed twice) left the page for a
    white one saying only "Use the AP Coder page for this.". B-4301: while the next invoice was being read, Recently
    processed offered a queue it was not in yet."""
    app, client, store = demo
    with browser_on(chromium, app) as (browser, base):
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        held = []
        page.route("**/js/app.js*", lambda route: held.append(route))  # drawn, its scripts on their way
        page.goto(f"{base}/process", wait_until="commit")
        page.get_by_role("button", name="Add the sample invoices").click()
        page.wait_for_timeout(500)
        assert held and page.url == f"{base}/process"
        assert page.get_by_role("heading", name="Add invoices").is_visible() and not store.has_invoices()
        page.unroute("**/js/app.js*")
        page.goto(f"{base}/process")
        settle(page)
        page.get_by_role("button", name="Add the sample invoices").click()  # and the same button, once they are there
        page.locator("#job-actions a").wait_for(timeout=120_000)  # (there once all are read)
        settle(page)
        link = page.locator("section", has_text="Recently processed").get_by_role("link", name="Go to the review queue")
        assert link.is_visible()
        page.evaluate("document.getElementById('job').dataset.state = 'running'")  # (as process.js marks it)
        assert not link.is_visible()


@pytest.mark.slow
def test_in_a_browser_the_demos_review_screen_fits_with_the_menu_open_and_on_a_wider_laptop(demo, chromium):
    """B-3976: with the menu unfolded (to "Start the demo again") the page was 118 px wider than a 1280 screen, and at
    1440 and 1536 the lines' quantities and account names were cut off more than in the ordinary app."""
    app, client, store = demo
    _add(app, client)
    montroyal, _ = _codes(store, "ACMR-2026-1187")  # quantities of four figures
    cut = """() => [...document.querySelectorAll(".inv-lines td input, .inv-lines textarea")].filter((e) =>
        e.getClientRects().length && e.scrollWidth > e.clientWidth + 1).map((e) => [e.name, e.value])"""
    with browser_on(chromium, app) as (browser, base):
        page = browser.new_page()
        for menu in ("open", "folded"):
            page.goto(f"{base}/process")
            page.evaluate("(menu) => localStorage.setItem('apc-menu-folded', menu)", menu)
            for width, height in ((1200, 700), (1280, 720), (1366, 768), (1440, 900), (1536, 864)):
                page.set_viewport_size({"width": width, "height": height})
                page.goto(f"{base}/review/{montroyal}")
                settle(page)
                assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0, (menu, width)
                if width >= 1440 and (menu, width) != ("open", 1440):
                    assert page.evaluate(cut) == [], (menu, width)


def test_the_sample_dates_move_to_this_week_and_nothing_else_changes():
    import pymupdf

    def words(pdf: bytes) -> list[str]:
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            return sorted(line.strip() for page in doc for line in page.get_text().splitlines())

    today = dt.date(2027, 3, 9)
    for which in (live_demo.FIRST, live_demo.NEXT):
        for (stem, ago), (_, pdf) in zip(which.items(), live_demo.samples(which, today), strict=True):
            before, after = words((live_demo.SAMPLES / f"{stem}.pdf").read_bytes()), words(pdf)
            new = [line for line in after if line not in before]
            gone = [line for line in before if line not in after]
            assert len(new) == len(gone) in (1, 2) and len(before) == len(after), (stem, new, gone)
            on = today - dt.timedelta(days=ago)
            assert any(on.isoformat() in line or f"{on.day}, 2027" in line or f"{on.day} mars 2027" in line
                       for line in new), (stem, new)  # fmt: skip


HARDER = "Add two harder ones: a scan and a photo"


def _path_done(app, client, store):
    """The demo's path walked to its end: the two invoices of Pacific Office Supply in, both approved."""
    _add(app, client)
    pacific, _ = _codes(store, "PO-77120")

    def coded(rows):
        rows[1]["predicted_gl_code"] = "6010"
        return rows

    assert client.post(f"/review/{pacific}/approve", data=form_of(store, pacific, coded), headers=PAGE).json()["ok"]
    assert HARDER not in client.get("/process").text  # its next invoice first
    _add(app, client)
    assert HARDER not in client.get("/process").text  # then its approval
    follows, _ = _codes(store, "PO-77311")
    form = form_of(store, follows, lambda rows: rows)
    assert client.post(f"/review/{follows}/approve", data=form, headers=PAGE).json()["ok"]


def test_the_scan_and_the_photo_are_offered_only_once_the_path_is_done(demo, monkeypatch):
    """D-450: optional, never in the way of the path, and not offered where no picture can be read."""
    from ap_coder.capture import layout

    monkeypatch.setattr(layout, "ocr_available", lambda: True)
    app, client, store = demo
    for _ in range(2):  # (an empty demo, then one begun)
        assert HARDER not in client.get("/process").text
        assert client.post("/demo/harder", headers=PAGE).json().get("ok") is not True
        if not store.has_invoices():
            _add(app, client)
    assert client.post("/demo/restart", headers=PAGE).json()["ok"]
    _path_done(app, client, store)
    page = client.get("/process").text
    assert HARDER in page and page.index("Every sample invoice is added") < page.index(HARDER)
    monkeypatch.setattr(layout, "ocr_available", lambda: False)
    assert HARDER not in client.get("/process").text
    assert client.post("/demo/harder", headers=PAGE).json().get("ok") is not True


def test_the_harder_card_says_only_its_marks_and_fits_one_picture_alone(demo, monkeypatch):
    """B-4400: one picture in (added with Choose files, or the other not read) was told "On both", and a value AP Coder
    only marks sure was said to be "read well": the card knows its marks, not whether a value is right."""
    app, client, store = demo
    _add(app, client)
    pacific, _ = _codes(store, "PO-77120")
    only = {"id": pacific, "vendor_name": "Pacific Office Supply", "file_name": "x.pdf", "paper": "a poor scan"}
    monkeypatch.setattr(live_demo, "harder_in", lambda s: [only])
    page = client.get("/process").text
    card = page[page.index('id="live-demo-harder"') :]
    card = card[: card.index("</section>")]
    assert "On both" not in card and "read well" not in card
    assert "marked Verified or Likely" in card or "To check:" in card


def test_the_harder_samples_are_small_go_into_the_bundle_and_add_up():
    from scripts.build_offline_bundle import excluded

    folder = live_demo.SAMPLES / "harder"
    answers = json.loads((folder / "answers.json").read_text(encoding="utf-8"))
    pictures = {p.name for p in folder.iterdir()} - {"answers.json"}
    assert pictures == set(answers) >= set(live_demo.HARDER) and len(pictures) == 4
    for name, right in answers.items():
        assert (folder / name).stat().st_size < 300_000, name
        assert not excluded((folder / name).relative_to(ROOT)), name
        assert all(round(li["quantity"] * li["unit_price"], 2) == li["amount"] for li in right["line_items"]), name
        assert round(sum(li["amount"] for li in right["line_items"]), 2) == right["subtotal"], name
        assert round(right["subtotal"] + sum(right["taxes"].values()), 2) == right["grand_total"], name


@pytest.mark.slow
def test_every_value_misread_on_the_harder_samples_is_marked_to_check(demo):
    """D-450, all four pictures read with OCR: a value that is not the one printed is never shown as sure,
    and the lines, whose words OCR does misread, are said to need a look. The demo adds two of them by its button, says
    of each how much was read well, and starts again without them."""
    pytest.importorskip("rapidocr")
    from scripts.make_sample_pdf import HARDER as HARDER_MADE

    app, client, store = demo
    folder = live_demo.SAMPLES / "harder"
    answers = json.loads((folder / "answers.json").read_text(encoding="utf-8"))
    _path_done(app, client, store)
    before = client.get(f"/review/{_codes(store, 'PO-77311')[0]}").text
    assert "Read from a picture" not in before
    assert client.post("/demo/harder", headers=PAGE).json()["ok"]
    assert app.state.jobs.get("process").wait(300)
    page = client.get("/process").text
    assert HARDER not in page and client.post("/demo/harder", headers=PAGE).json().get("ok") is not True
    _upload(app, client, *((n, (folder / n).read_bytes()) for n in answers if n not in live_demo.HARDER))
    found = {Path(i["file_name"]).stem: i["id"] for i in store.list_invoices()}
    for name, right in answers.items():
        invoice = found[Path(name).stem]
        fields = store.get_capture(invoice)["fields"]
        wanted = {k: v for k, v in right.items() if k not in ("taxes", "line_items")}
        wanted |= {f"{tax.lower()}_amount": amount for tax, amount in right["taxes"].items()}
        wanted["tax_total"] = round(sum(right["taxes"].values()), 2)  # (the card counts these two as well)
        made = next(m for m in HARDER_MADE.values() if m["number"] == right["invoice_number"])
        wanted["gst_hst_registration_number"] = "".join(re.search(r"(\d{9}) (RT\d{4})", made["supplier"][2]).groups())
        for field, value in wanted.items():
            read = fields.get(field) or {"value": None, "status": "missing"}
            same = read["value"] == value or str(read["value"]) == str(value)
            assert same or read["status"] in ("check", "missing"), (name, field, read, value)
        rows = store.get_invoice(invoice)["ai_output"]["line_items"]
        figures = ("quantity", "unit_price", "amount")
        assert [[r[k] for k in figures] for r in rows] == [[r[k] for k in figures] for r in right["line_items"]], name
        shown = client.get(f"/review/{invoice}").text
        assert "Read from a picture: check each line's words" in shown, name
    for name, paper in live_demo.HARDER.items():
        said = page[page.index(f'href="/review/{found[Path(name).stem]}"', page.index("harder paper")) :]
        assert re.search(rf"{paper}:\s+(all \d|not sure of any|\d of \d)", said), said[:300]
    assert "not sure of any of its 8 main values" in page  # the poor scan: nothing on it is vouched for

    assert client.post("/demo/restart", headers=PAGE).json()["ok"]
    invoices = store.path.parent / "invoices"
    assert not store.has_invoices() and not [p for p in invoices.rglob("*") if p.is_file()]
    assert "harder paper" not in client.get("/process").text


def test_the_demo_asks_no_model_unless_told_to(demo, monkeypatch):
    app, _, store = demo
    assert app.state.settings_factory().llm.provider == "off"
    monkeypatch.setenv("AP_DEMO_MODELS", "1")
    assert not live_demo.models_off(store)
    assert create_app(store=store, start_reader=False).state.settings_factory().llm.provider == "auto"


def test_an_ordinary_new_folder_has_nothing_of_the_demo(folder, monkeypatch):
    monkeypatch.delenv("AP_DEMO", raising=False)
    store = first_run(folder, server=False)
    client = TestClient(create_app(store=store, start_reader=False), base_url="http://localhost")
    page = client.get("/process").text
    assert "data-folded-first" not in page
    assert "live-demo" not in page and "Start the demo again" not in page and "JD Edwards files" in _menu(page)
    assert not store.list_accounts("gl_accounts") and not store.history_count()
    exports = client.get("/exports").text
    assert "to the ERP in batches" in exports and "Past batches" in exports
    assert "harder paper" not in page
    for address in ("/demo/samples", "/demo/harder", "/demo/restart"):
        assert client.post(address, headers=PAGE).json().get("ok") is not True
    assert not store.list_invoices(APPROVED) and not store.has_invoices()


def test_both_launchers_start_the_demo_and_the_run_sheet_names_what_is_on_the_screen():
    bat = (ROOT / "scripts" / "demo.bat").read_text(encoding="ascii")
    command = (ROOT / "scripts" / "demo.command").read_text(encoding="ascii")
    for text in (bat, command):
        for name in ("AP_PRIVATE_DIR", "AP_DEMO", "AP_USER_SETTINGS", "AP_REVIEWER", "APCoder-demo", "Demo reviewer"):
            assert name in text, name
    sheet = (ROOT / "docs" / "DEMO_RUN_SHEET.md").read_text(encoding="utf-8")
    pages = "".join(p.read_text(encoding="utf-8") for p in Path(ROOT / "ap_coder" / "web" / "templates").glob("*.html"))
    for label in ("Add the sample invoices", "Go to the review queue", "Approve & teach", "Add its next invoice",
                  "See the time saved", "Start the demo again", HARDER):  # fmt: skip
        assert f"**{label}**" in sheet and label in pages.replace("&amp;", "&"), label
    assert len(sheet.splitlines()) <= 50 and "JD Edwards" not in sheet


@pytest.mark.skipif(os.name == "nt", reason="scripts/demo.command is the Mac's and Linux's; Windows has demo.bat")
@pytest.mark.parametrize(("launcher", "data"), [("demo", "APCoder-demo"), ("my_invoices", "APCoder-my-invoices")])
def test_the_mac_and_linux_launcher_starts_ap_coder_on_the_demos_own_folder(tmp_path, launcher, data):
    app = tmp_path / "AP Coder"
    (app / "scripts").mkdir(parents=True)
    for name in ("demo.command", "my_invoices.command"):
        shutil.copy2(ROOT / "scripts" / name, app / "scripts" / name)
    says = '#!/bin/bash\necho "$AP_DEMO|$AP_PRIVATE_DIR|$AP_REVIEWER|$1"\n'
    (app / "APProcessor.command").write_text(says, encoding="utf-8")
    (app / "APProcessor.command").chmod(0o755)
    home = tmp_path / "home"
    (home / ".ap_coder").mkdir(parents=True)
    (home / ".ap_coder" / "settings.json").write_text('{"reviewer": "Sam"}', encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "AP_REVIEWER"} | {"HOME": str(home)}
    done = subprocess.run(
        [str(app / "scripts" / f"{launcher}.command"), "--no-start"], env=env, capture_output=True, text=True
    )
    hello, given = done.stdout.splitlines()
    said = "AP Coder demo, on made-up invoices." if launcher == "demo" else "AP Coder, on invoices of your own."
    assert hello == f"{said} One moment..."
    assert given == f"1|{home}/{data}|Demo reviewer|--no-start", done.stderr
    assert (home / ".ap_coder" / "demo_settings.json").read_text(encoding="utf-8") == '{"reviewer": "Sam"}'
