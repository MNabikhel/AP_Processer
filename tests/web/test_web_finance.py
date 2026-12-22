"""The web dashboard's close & compliance pages: the Invoice directory, Exports, Month-end, Sales tax, Vendor
statements.

Each page draws on an empty and on a busy database (sample setup + demo invoices); every download is the file the
earlier dashboard gave (the same ``exports`` / ``jde`` / ``stamp`` / ``accruals`` / ``taxreturn`` / ``statements``
calls);
uploads go through the column check; destructive actions ask first."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile

import openpyxl
import pytest

from ap_coder.coding import taxreturn
from ap_coder.core.store import APPROVED, PARKED, REJECTED, REVIEW, Store
from ap_coder.erp import accruals, dupaudit, export_layout, exports, stamp
from ap_coder.erp import statements as stm
from ap_coder.web import core, files
from ap_coder.web.pages import exports as export_page
from tests.conftest import fill_from
from tests.webclient import PAGE

FINANCE_PAGES = [
    "/search",
    "/search?q=northwind",
    "/exports",
    "/exports?fmt=jde",
    "/exports?fmt=custom",
    "/exports?audit=1",
    "/month-end",
    "/sales-tax",
    "/sales-tax?show=all",
    "/statements",
]


@pytest.fixture
def busy(store, setup_demo_template):
    return fill_from(store, setup_demo_template)  # the sample setup, then the demo


def follow(client, response):
    """The page a POST's answer leads to (its message included)."""
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"], body
    return client.get(body["redirect"])


def attachment(response, name_part: str, mime: str) -> bytes:
    assert response.status_code == 200, response.text[:500]
    assert response.headers["content-type"].startswith(mime)
    assert (
        "attachment" in response.headers["content-disposition"] and name_part in response.headers["content-disposition"]
    )
    assert response.content
    return response.content


# --- Every page draws ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("url", FINANCE_PAGES)
def test_pages_draw_on_an_empty_database(client, url):
    response = client.get(url)
    assert response.status_code == 200
    assert "is on its way" not in response.text  # not the placeholder any more
    assert core.static_url("/static/data.css") in response.text


@pytest.mark.parametrize("url", FINANCE_PAGES)
def test_pages_draw_on_a_busy_database(client, busy, url):
    response = client.get(url)
    assert response.status_code == 200
    assert "is on its way" not in response.text


def test_empty_pages_say_so(client):
    assert "Nothing waiting" in client.get("/exports").text
    assert "No exports yet" in client.get("/exports").text
    assert "Nothing to accrue" in client.get("/month-end").text
    assert "Nothing to claim" in client.get("/sales-tax").text
    assert "No vendors yet" in client.get("/statements").text
    assert "Not found" in client.get("/search?q=zzz-nothing").text


# --- Invoice directory -------------------------------------------------------------------------------------------


def test_search_finds_an_invoice_and_says_where_it_is(client, busy):
    approved = busy.list_invoices(APPROVED)[0]
    text = client.get("/search", params={"q": approved["invoice_number"]}).text
    assert approved["vendor_name"].replace("&", "&amp;") in text and "Approved" in text
    assert f'href="/search/{approved["id"]}/approved.pdf"' in text
    pending = busy.list_invoices(REVIEW)[0]
    text = client.get("/search", params={"q": pending["invoice_number"]}).text
    assert f'href="/review/{pending["id"]}"' in text


def test_search_with_a_nul_in_it_answers_the_page(client, busy):
    """B-2040: a NUL in the search box (pasted) gave a 500."""
    assert client.get("/search", params={"q": "gra\x00nite"}).status_code == 200


def test_find_an_invoice_opens_in_its_search_box_until_something_is_found(client):
    """B-4205: every look-up began with a click (or 16 Tabs) to reach the quick search; with invoices found, the
    focus is left alone."""
    box = client.get("/search").text.split('type="search" name="q"', 1)[1].split(">", 1)[0]
    assert " autofocus" in box
    found = client.get("/search?q=a").text.split('type="search" name="q"', 1)[1].split(">", 1)[0]
    assert "autofocus" not in found


def test_search_downloads_the_stamped_pdf_only_when_fully_approved(client, busy):
    approved = busy.list_invoices(APPROVED)[0]
    data = attachment(client.get(f"/search/{approved['id']}/approved.pdf"), "approved.pdf", "application/pdf")
    assert data.startswith(b"%PDF")
    assert (
        stamp.file_name(busy.get_invoice(approved["id"])).split(" ")[0]
        in client.get(f"/search/{approved['id']}/approved.pdf").headers["content-disposition"]
    )
    pending = busy.list_invoices(REVIEW)[0]
    assert client.get(f"/search/{pending['id']}/approved.pdf").status_code == 409
    assert client.get("/search/9999/approved.pdf").status_code == 404


def test_search_brings_a_parked_invoice_back(client, busy):
    inv = busy.list_invoices(REVIEW)[0]
    busy.park_invoice(inv["id"], "tester", "Waiting for the PO")
    text = client.get("/search", params={"q": inv["invoice_number"]}).text
    assert "Parked" in text and f'action="/search/{inv["id"]}/unpark"' in text
    assert client.post(f"/search/{inv['id']}/unpark").status_code == 403  # not from AP Coder's page
    page = follow(client, client.post(f"/search/{inv['id']}/unpark", headers=PAGE))
    assert page.url.path == f"/review/{inv['id']}"
    assert busy.get_invoice(inv["id"])["status"] == REVIEW
    assert busy.get_invoice(inv["id"])["status"] != PARKED


def test_bring_back_of_an_invoice_rejected_meanwhile_says_it_changed(client, busy):
    """B-194: "Bring back" on the directory swallowed the store's refusal and said "Back in the review queue." for
    an invoice rejected in another tab after the directory was drawn."""
    inv = busy.list_invoices(REVIEW)[0]
    busy.park_invoice(inv["id"], "Pat", "waiting for the buyer")
    busy.reject_invoice(inv["id"], "Sam", "not ours")
    page = follow(client, client.post(f"/search/{inv['id']}/unpark", headers=PAGE)).text
    assert "Back in the review queue." not in page and "changed meanwhile" in page and "rejected" in page
    assert busy.get_invoice(inv["id"])["status"] == REJECTED
    other = busy.list_invoices(REVIEW)[0]  # brought back meanwhile by someone else: it is in the queue, as asked
    busy.park_invoice(other["id"], "Pat", "waiting")
    busy.unpark_invoice(other["id"], "Sam")
    page = follow(client, client.post(f"/search/{other['id']}/unpark", headers=PAGE)).text
    assert "Back in the review queue." in page


def test_search_escapes_what_an_invoice_says(client, store, tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    store.add_invoice(
        pdf, {"vendor_name": "<script>alert(1)</script> Ltd", "invoice_number": "X-1", "grand_total": 5}, {"issues": []}
    )
    text = client.get("/search?q=ltd").text
    assert "<script>alert(1)</script>" not in text and "&lt;script&gt;alert(1)&lt;/script&gt; Ltd" in text


# --- Exports ----------------------------------------------------------------------------------------------------


def test_the_ready_list_and_a_new_batch(client, busy):
    ready = busy.unexported_approved()
    text = client.get("/exports").text
    assert "Ready to export" in text and f"Export {len(ready)} invoices" in text
    for inv in ready:
        assert f'name="ids" value="{inv["id"]}"' in text
    assert client.post("/exports/create", data={"fmt": "xlsx", "ids": [ready[0]["id"]]}).status_code == 403
    assert client.post("/exports/create", data={"fmt": "nope", "ids": [1]}, headers=PAGE).status_code == 400
    assert client.post("/exports/create", data={"fmt": "xlsx"}, headers=PAGE).status_code == 400
    page = follow(client, client.post("/exports/create", data={"fmt": "xlsx", "ids": [ready[0]["id"]]}, headers=PAGE))
    batch = busy.export_batches()[0]["id"]
    assert f"Batch {batch} created with 1 invoice" in page.text and f"Batch {batch} is ready" in page.text
    assert f'href="/exports/batches/{batch}/download?fmt=xlsx"' in page.text
    assert busy.batch_invoice_ids(batch) == [ready[0]["id"]]
    # the same invoice cannot go out twice
    again = client.post("/exports/create", data={"fmt": "xlsx", "ids": [ready[0]["id"]]}, headers=PAGE)
    assert again.status_code == 200 and "exported meanwhile" in follow(client, again).text
    assert len(busy.export_batches()) == 1


def test_an_export_refused_as_exported_meanwhile_refreshes_the_page(client, busy):
    """It says "The page is refreshed": the answer goes to the Exports page again (in the same format), where the
    invoices exported meanwhile are no longer listed."""
    ready = [r["id"] for r in busy.unexported_approved()]
    busy.create_export_batch(ready, "csv", actor="Other tab")
    answer = client.post("/exports/create", data={"fmt": "csv", "ids": ready}, headers=PAGE).json()
    assert answer["ok"] and answer["redirect"].startswith("/exports?fmt=csv")
    page = client.get(answer["redirect"]).text
    assert "exported meanwhile" in page and "The page is refreshed" in page
    assert not any(f'name="ids" value="{i}"' in page for i in ready)


def _batch(client, store, fmt="xlsx"):
    ids = [i["id"] for i in store.unexported_approved()]
    follow(client, client.post("/exports/create", data={"fmt": fmt, "ids": ids}, headers=PAGE))
    return store.export_batches()[0]["id"]


def test_batch_downloads_are_the_export_functions_files(client, busy):
    names, ids = export_page.gl_names(busy), busy.vendor_ids()
    # CSV and custom CSV: byte for byte, each of a batch made in it (a batch goes again only in its own format, or as
    # the Excel workbook: B-2619)
    for fmt in ("csv", "custom"):
        batch = _batch(client, busy, fmt)
        invoices = [busy.get_invoice(i) for i in busy.batch_invoice_ids(batch)]
        data, name, _ = exports.build(fmt, invoices, names, batch, ids, layout=export_page.layout(busy))
        assert attachment(client.get(f"/exports/batches/{batch}/download?fmt={fmt}"), name, "text/csv") == data
        busy.undo_export_batch(batch)
    batch = _batch(client, busy)
    invoices = [busy.get_invoice(i) for i in busy.batch_invoice_ids(batch)]
    # Excel: the same cells (the workbook's own creation time differs by the second)
    data, name, mime = exports.build("xlsx", invoices, names, batch, ids)
    got = attachment(client.get(f"/exports/batches/{batch}/download"), name, mime)

    def cells(raw: bytes) -> dict[str, list]:
        book = openpyxl.load_workbook(io.BytesIO(raw))
        return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in book.worksheets}

    assert cells(got) == cells(data)
    assert client.get("/exports/batches/99/download").status_code == 404
    assert client.get(f"/exports/batches/{batch}/download?fmt=pdf").status_code == 400


def test_jde_download_is_the_zip_jde_builds(client, busy):
    batch = busy.create_export_batch([i["id"] for i in busy.unexported_approved()], "jde")  # (made as JD Edwards)
    data, name, mime = export_page.jde_file(busy, batch)
    got = attachment(client.post(f"/exports/batches/{batch}/download?fmt=jde", headers=PAGE), name, mime)
    with zipfile.ZipFile(io.BytesIO(got)) as a, zipfile.ZipFile(io.BytesIO(data)) as b:
        assert a.namelist() == b.namelist() and "README.txt" in a.namelist()
        assert all(a.read(n) == b.read(n) for n in a.namelist())
    text = client.get(f"/exports?batch={batch}&bfmt=jde").text
    invoices, left_out = export_page.jde_left_out(busy, batch)
    if left_out:
        assert "cannot go to JD Edwards" in text


def test_the_jde_check_leaves_out_what_cannot_go(client, busy):
    ok, problems, blocking = export_page.jde_check(busy, [i["id"] for i in busy.unexported_approved()])
    text = client.get("/exports?fmt=jde").text
    assert "JD Edwards E1" in text
    for p in blocking:
        assert p.split(".")[0] in text
    if blocking or not ok:
        answer = client.post(
            "/exports/create", data={"fmt": "jde", "ids": [i["id"] for i in busy.unexported_approved()]}, headers=PAGE
        )
        assert answer.status_code == 400
    for inv_id in problems:
        assert f'name="ids" value="{inv_id}" class="export-pick"' in text
        assert "Why not" in text


def test_approved_pdfs_zip_and_undo_with_a_confirmation(client, busy):
    batch = _batch(client, busy)
    text = client.get("/exports").text
    assert f'action="/exports/batches/{batch}/undo" data-confirm="Undo batch {batch}?' in text
    data = attachment(client.get(f"/exports/batches/{batch}/approved-pdfs.zip"), "approved_pdfs.zip", "application/zip")
    expected = stamp.batch_zip([busy.get_invoice(i) for i in busy.batch_invoice_ids(batch)], export_page.gl_names(busy))
    with zipfile.ZipFile(io.BytesIO(data)) as a, zipfile.ZipFile(io.BytesIO(expected)) as b:
        assert a.namelist() == b.namelist() and a.namelist()
    count = len(busy.batch_invoice_ids(batch))
    page = follow(client, client.post(f"/exports/batches/{batch}/undo", headers=PAGE))
    assert f"Batch {batch} undone: {count} invoice" in page.text
    assert busy.batch_invoice_ids(batch) == [] and len(busy.unexported_approved()) == count
    assert "Undone" in page.text
    assert client.post(f"/exports/batches/{batch}/undo", headers=PAGE).status_code == 400  # not twice


def test_two_undos_of_a_batch_at_once_record_one_undo(client, busy, monkeypatch):
    """Two clicks on Undo at the same moment both found the batch not undone yet: the second wrote a second
    "export undone" event (0 invoices) to the audit trail and took over the batch's "undone by"."""
    batch = _batch(client, busy)
    before = busy.export_batches()  # as both requests read it, before either undid the batch
    follow(client, client.post(f"/exports/batches/{batch}/undo", headers=PAGE))
    monkeypatch.setattr(busy, "export_batches", lambda *a, **k: before)
    late = client.post(f"/exports/batches/{batch}/undo", headers=PAGE)
    assert late.status_code == 400 and "not an export that can be undone" in late.json()["error"]
    assert len(busy.events(actions=["export_undone"])) == 1


def test_an_undone_batch_cannot_be_downloaded(client, busy):
    batch = _batch(client, busy)
    follow(client, client.post(f"/exports/batches/{batch}/undo", headers=PAGE))
    for url in (f"/exports/batches/{batch}/download", f"/exports/batches/{batch}/download?fmt=jde",
                f"/exports/batches/{batch}/approved-pdfs.zip"):  # fmt: skip
        answer = client.get(url)
        assert answer.status_code == 410 and "undone" in answer.text


def test_the_custom_layout_is_saved_and_previewed(client, busy):
    form = {
        "header": ["Vendor", "Amount", "Company", "Half"],
        "field": ["vendor_name", "amount", export_layout.FIXED, ""],
        "text": ["", "", "ACME01", ""],
        "date_format": "YYYYMMDD",
        "delimiter": ";",
        "decimal_comma": "1",
        "header_row": "1",
    }
    preview = client.post("/exports/layout/preview", data=form, headers=PAGE).json()
    assert preview["ok"] and preview["preview"].startswith("Vendor;Amount;Company")
    assert any("row 4 (Half)" in w for w in preview["warnings"])
    page = follow(client, client.post("/exports/layout", data=form, headers=PAGE))
    assert "Export layout saved" in page.text and "row 4 (Half)" in page.text
    layout = export_page.layout(busy)
    assert [c.header for c in layout.columns] == ["Vendor", "Amount", "Company"]
    assert layout.delimiter == ";" and layout.decimal_comma and layout.date_format == "YYYYMMDD"
    custom = client.get("/exports?fmt=custom").text
    assert 'value="ACME01"' in custom and "Macro" not in custom
    assert '<pre class="code" id="layout-preview">Vendor;Amount;Company' in custom
    empty = client.post("/exports/layout", data={"header": [""], "field": [""], "text": [""]}, headers=PAGE)
    assert empty.status_code == 400


def test_the_custom_layout_keeps_or_leaves_out_the_byte_order_mark(client, busy):
    """B-224: a checkbox on the layout, ticked unless it was unticked, says whether the file starts with a BOM."""
    assert 'name="byte_order_mark" value="1" checked' in client.get("/exports?fmt=custom").text
    form = {"header": ["Vendor"], "field": ["vendor_name"], "text": [""], "header_row": "1"}
    follow(client, client.post("/exports/layout", data=form, headers=PAGE))
    assert export_page.layout(busy).byte_order_mark is False
    assert 'name="byte_order_mark" value="1">' in client.get("/exports?fmt=custom").text
    follow(client, client.post("/exports/layout", data={**form, "byte_order_mark": "1"}, headers=PAGE))
    assert export_page.layout(busy).byte_order_mark is True


def test_the_erp_register_is_uploaded_checked_imported_and_cleared(client, busy):
    sheet = "Supplier,Doc No,Doc Date,Amount\nAcme Ltd,A-1,2026-01-05,100.00\nBeta Inc,B-7,2026-02-01,55.10\n"
    bad = client.post(
        "/exports/register/upload", files={"file": ("list.pdf", b"%PDF", "application/pdf")}, headers=PAGE
    )
    assert bad.status_code == 400 and "CSV or Excel" in bad.json()["error"]
    page = follow(
        client,
        client.post("/exports/register/upload", files={"file": ("erp.csv", sheet.encode(), "text/csv")}, headers=PAGE),
    )
    assert "erp.csv" in page.text and "Doc No" in page.text and "A-1" in page.text
    token = page.url.params["register"]
    missing = client.post("/exports/register/import", data={"file": token, "col_vendor_name": "Supplier"}, headers=PAGE)
    assert missing.status_code == 400 and "Invoice number" in missing.json()["error"]
    page = follow(
        client,
        client.post(
            "/exports/register/import",
            data={
                "file": token,
                "col_vendor_name": "Supplier",
                "col_invoice_number": "Doc No",
                "col_invoice_date": "Doc Date",
                "col_total": "Amount",
            },
            headers=PAGE,
        ),
    )
    assert ": 2 invoices on the list now" in page.text and busy.erp_register_count() == 2
    assert 'action="/exports/register/clear" data-confirm=' in page.text
    follow(client, client.post("/exports/register/clear", headers=PAGE))
    assert busy.erp_register_count() == 0
    gone = client.post("/exports/register/import", data={"file": token}, headers=PAGE)
    assert gone.status_code == 400 and "Upload the file again" in gone.json()["error"]


def test_the_registers_heading_says_it_is_what_jd_edwards_holds_for_the_duplicate_check_not_a_batch(client, store):
    """The register's heading said "Invoices already in JD Edwards (3 known)", read as a batch waiting to be keyed:
    it says the 3 bills are loaded for the duplicate check, and first that they are not a batch to key but what JD
    Edwards already holds, so none is paid twice (B-3699)."""
    store.set_setting(core.SHOW_JDE, "1")
    store.import_erp_register([{"vendor_name": f"Made-Up Supply {n}", "invoice_number": f"MS-{n}", "total": 40.0 + n}
                               for n in range(3)])  # fmt: skip
    page = " ".join(client.get("/exports").text.split())
    card = page.split('id="register"', 1)[1].split("</details>", 1)[0]
    assert "Invoices already in JD Edwards: 3 loaded for the duplicate check</summary>" in card, card
    assert "known)" not in page
    assert (
        "Not a batch to key: the invoices JD Edwards already holds, loaded so that each invoice in AP Coder is "
        "checked against them and none is paid twice."
    ) in card


def test_the_invoices_here_already_in_jd_edwards_are_listed_only_when_asked(client, store, monkeypatch):
    """The register's card offers the list of the invoices here JD Edwards already holds; it is worked out only when
    asked (/exports?in_erp=1), each row linking to its review screen with JD Edwards' document and company, as the
    list loaded here has it, and saying how many it shows of how many (D-422)."""
    from ap_coder.coding import vendors
    from tests.webclient import gt

    store.set_setting(core.SHOW_JDE, "1")
    ids = [store.add_invoice(f"made-up-{n}.pdf", gt(vendor_name="Kestrel Fuels Inc", invoice_number=f"KF-{n}",
                                                    grand_total=310.0, company="00001"), {"requires_review": True})
           for n in range(3)]  # fmt: skip
    store.import_erp_vouchers([{"key": f"0000{1 + (n == 2)}-PV-60010{n}", "vendor_name": "Kestrel Fuels Inc",
                                "invoice_number": f"KF-{n}", "total": 310.0, "invoice_date": "2026-04-01",
                                "an8": "10023", "document": f"60010{n}"} for n in range(3)])  # fmt: skip
    asked = []
    real = vendors.entered_in_erp
    monkeypatch.setattr(vendors, "entered_in_erp", lambda s, most=2: asked.append(1) or real(s, most))
    page = " ".join(client.get("/exports").text.split())
    assert not asked and 'href="/exports?in_erp=1#register"' in page
    page = " ".join(client.get("/exports?in_erp=1").text.split())
    assert asked and 'id="in-erp"' in page
    listed = page.split('id="in-erp"', 1)[1].split("</table>", 1)[0]
    assert f'href="/review/{ids[2]}"' in listed and f'href="/review/{ids[1]}"' in listed
    assert f'href="/review/{ids[0]}"' not in listed
    assert "00002-PV-600102" in listed and "Under another company" in listed and "00001-PV-600101" in listed
    assert "The newest 2 of 3" in page and "as the list loaded here has it" in page


def test_on_the_server_each_role_that_may_open_exports_sees_the_invoices_already_in_jd_edwards(tmp_path):
    """B-3717: on the company server only an Admin got the list of the invoices here JD Edwards already holds: the
    card a role that may not change the export layout sees had neither the offer nor the list, though Help
    (DUPLICATE_IN_ERP) says the Exports page lists them. Every role that may open Exports gets it, read-only (no form
    to load or clear the ERP's list); one that may not open Exports gets nothing."""
    from fastapi.testclient import TestClient

    from ap_coder.core.permissions import ROLES
    from ap_coder.web.app import create_app
    from ap_coder.web.identity import SESSION_COOKIE
    from tests.webclient import enrol, gt, web_settings

    store = Store(tmp_path / "ap_coder.db")
    store.set_setting(core.SHOW_JDE, "1")
    bought = gt(vendor_name="Heron Paper Ltd", invoice_number="HP-77", grand_total=148.25, company="00001")
    invoice = store.add_invoice("made-up-7.pdf", bought, {"requires_review": True})
    store.import_erp_vouchers([{"key": "00001-PV-700707", "vendor_name": "Heron Paper Ltd", "invoice_number": "HP-77",
                                "total": 148.25, "invoice_date": "2026-05-04", "an8": "20001",
                                "document": "700707"}])  # fmt: skip
    app = create_app(web_settings(), store, start_reader=False, server=True)
    client = TestClient(app, base_url="http://localhost", client=("10.0.0.5", 50000), follow_redirects=False)
    seen = {}
    for role in ROLES:
        uid = store.add_user(f"the.{role}", "correct horse battery", role=role, must_change=False)
        enrol(store, uid)
        cookie = {"Cookie": f"{SESSION_COOKIE}={store.start_session(uid)}"}
        offered, listed = client.get("/exports", headers=cookie), client.get("/exports?in_erp=1", headers=cookie)
        seen[role] = (offered.status_code, 'href="/exports?in_erp=1#register"' in offered.text, listed.status_code,
                      listed.text.count('id="in-erp"'), f'href="/review/{invoice}"' in listed.text)  # fmt: skip
        if listed.status_code == 200 and role != "admin":
            card = listed.text.split('id="register"', 1)[1].split("</section>", 1)[0]
            assert "<form" not in card and "/exports/register/" not in card, role
    shown = (200, True, 200, 1, True)
    assert seen == {"readonly": shown, "clerk": shown, "approver": shown, "admin": shown,
                    "manager": (403, False, 403, 0, False)}  # fmt: skip


def test_a_bill_entered_twice_in_the_erp_is_named_when_the_register_is_imported(client, busy):
    sheet = "Supplier,Invoice,Date,Amount\nAcme Ltd,A-1,2026-01-05,100.00\nAcme Ltd,A-1,2026-02-05,100.00\n"
    page = follow(
        client,
        client.post("/exports/register/upload", files={"file": ("erp.csv", sheet.encode(), "text/csv")}, headers=PAGE),
    )
    data = {"file": page.url.params["register"], "col_vendor_name": "Supplier", "col_invoice_number": "Invoice",
            "col_invoice_date": "Date", "col_total": "Amount"}  # fmt: skip
    page = follow(client, client.post("/exports/register/import", data=data, headers=PAGE))
    assert ": 1 invoice on the list now" in page.text
    assert "1 bill entered more than once in the ERP: see the duplicate payment audit." in page.text


def test_jd_edwards_voucher_list_is_imported_as_it_comes_and_says_what_was_read(client, store):
    """B-2084: Supplier Ledger Inquiry's grid (one row per pay item, a supplier number and no vendor name the guess
    knows) imported 0 rows. Uploaded, the page says what it reads, with no column to pick; imported, its vouchers are
    the register's bills, each with its document number and batch."""
    from tests.jde_exports import sample_pay_items, voucher_headers

    store.import_vendor_master([{"vendor_name": "Quickship Courier Canada Ltd.", "erp_id": "410002"}])
    upload = ("vouchers.xlsx", voucher_headers(sample_pay_items()), "application/zip")
    page = follow(client, client.post("/exports/register/upload", files={"file": upload}, headers=PAGE))
    read = ("JD Edwards&#39; voucher list: 5 vouchers read from 11 pay items (2 vouchers added up from more than one "
            "pay item). 2 named from the vendor master by their supplier number, 3 by the name on the list (cut at 30 "
            "characters). 1 voucher in USD, by its foreign amount. Left out: the totals row; 1 voucher with no invoice "
            "number (1 pay item); 1 voucher adding up to 0.00 (2 pay items).")  # fmt: skip
    assert read in page.text and 'name="col_vendor_name"' not in page.text
    page = follow(client, client.post("/exports/register/import", data={"file": page.url.params["register"]},
                                      headers=PAGE))  # fmt: skip
    assert ": 5 invoices on the list now." in page.text and read in page.text and store.erp_register_count() == 5
    found = store.erp_vouchers_of("Quickship Courier Canada Ltd.", "7-100-20001", 700.00)
    assert [(v["document"], v["batch"]) for v in found] == [("700102", "5550002")]
    assert store.in_erp("Maple Leaf Coffee Services Inc.", "ML-3318", 642.90)
    # a list with no voucher to keep changes nothing, Replace ticked or not
    empty = ("vouchers.xlsx", voucher_headers(sample_pay_items()[7:10]), "application/zip")
    page = follow(client, client.post("/exports/register/upload", files={"file": empty}, headers=PAGE))
    refused = client.post("/exports/register/import", data={"file": page.url.params["register"], "replace": "1"},
                          headers=PAGE)  # fmt: skip
    assert refused.status_code == 400 and "nothing was loaded" in refused.json()["error"]
    assert "Left out: the totals row; 1 voucher with no invoice number" in refused.json()["error"]
    assert store.erp_register_count() == 5
    # B-2164: a later list that shows a voucher at 0.00 (voided in JD Edwards since) takes it off the list; what a
    # whole list no longer shows goes only when the person says the grid was not filtered
    from tests.jde_exports import pay_item

    void = pay_item(700101, "001", 0.00, 410001, "MAPLE LEAF COFFEE SERVICES INC.", "INV-0042")
    later = ("vouchers.xlsx", voucher_headers([void, *sample_pay_items()[1:4], *sample_pay_items()[5:7]]),
             "application/zip")  # fmt: skip
    page = follow(client, client.post("/exports/register/upload", files={"file": later}, headers=PAGE))
    assert 'name="whole"' in page.text and "takes off the list any voucher it shows at 0.00" in page.text
    token = page.url.params["register"]
    page = follow(client, client.post("/exports/register/import", data={"file": token}, headers=PAGE))
    assert (
        ": 4 invoices on the list now." in page.text
        and store.in_erp("Maple Leaf Coffee Services Inc.", "INV-0042", 214.2) == []
    )
    assert (
        "1 voucher an earlier list gave is voided or no longer in JD Edwards by this one: taken off the list."
        in page.text
    )
    assert store.in_erp("Maple Leaf Coffee Services Inc.", "ML-3318", 642.90)  # not shown by this list: still there
    page = follow(client, client.post("/exports/register/upload", files={"file": later}, headers=PAGE))
    ticked = {"file": page.url.params["register"], "whole": "1"}
    page = follow(client, client.post("/exports/register/import", data=ticked, headers=PAGE))
    assert (
        ": 3 invoices on the list now." in page.text
        and store.in_erp("Maple Leaf Coffee Services Inc.", "ML-3318", 642.90) == []
    )
    assert store.in_erp("Quickship Courier Canada Ltd.", "Q-9", 61.00)  # another company's: not this list's period


def test_the_duplicate_audit_and_its_csv(client, busy):
    text = client.get("/exports?audit=1").text
    pairs = dupaudit.find(busy)
    assert "Duplicate payment audit" in text
    assert ("No likely duplicates found" in text) == (not pairs)
    data = attachment(client.get("/exports/duplicates.csv"), "duplicate_audit_", "text/csv")
    assert data == dupaudit.to_csv(pairs)


# --- Month-end and sales tax -----------------------------------------------------------------------------------


def test_month_end_shows_the_accruals_and_downloads_them(client, busy):
    end = dt.date.today() + dt.timedelta(days=60)
    items = accruals.build(busy, end)
    text = client.get(f"/month-end?end={end}").text
    assert f'value="{end}"' in text
    if items:
        assert "Accruals schedule" in text and "By GL account" in text
    data = attachment(client.get(f"/month-end/accruals.csv?end={end}"), f"accruals_{end}.csv", "text/csv")
    assert data == accruals.to_csv(items, end)
    assert client.get("/month-end?end=not-a-date").status_code == 200  # the default period instead


def test_month_end_finds_each_rows_gl_account_by_its_code_not_by_reading_the_chart_for_each(client, busy, monkeypatch):
    """B-1800: month-end looked each row's GL account up by reading the chart of accounts from its top (8,215 rows on
    1,500 accounts: 0.25 s of each visit at 20,000 invoices); the chart is read once a visit, each code's first row
    named as before."""
    import html

    from ap_coder.core.reference_data import ReferenceTable, short_name

    end = dt.date.today() + dt.timedelta(days=60)
    items = accruals.build(busy, end)
    chart = busy.reference_data().chart_of_accounts
    named = {a.gl_code for a in items if chart.get(a.gl_code)}
    assert named
    looked: list[str] = []
    real = ReferenceTable.get
    monkeypatch.setattr(ReferenceTable, "get", lambda self, code: looked.append(code) or real(self, code))
    text = client.get(f"/month-end?end={end}").text
    assert looked == []
    for code in named:
        assert html.escape(short_name(real(chart, code)["description"])) in text


def test_sales_tax_claims_and_self_assessment_downloads(client, busy):
    start, end = dt.date(2020, 1, 1), dt.date.today()
    report = taxreturn.build(busy, start, end)
    text = client.get(f"/sales-tax?start={start}&end={end}&show=all").text
    assert "GST/HST to claim" in text
    if report.claims:
        assert "By tax and rate" in text
    data = attachment(
        client.get(f"/sales-tax/claims.csv?start={start}&end={end}"), f"sales_tax_{start}_{end}.csv", "text/csv"
    )
    assert data == taxreturn.to_csv(report)
    items = taxreturn.self_assessment(busy, start, end)
    data = attachment(
        client.get(f"/sales-tax/self-assessment.csv?start={start}&end={end}"), "self_assessment_", "text/csv"
    )
    assert data == taxreturn.self_assessment_csv(items, start, end)
    backwards = client.get(f"/sales-tax?start={end}&end={start}").text
    assert "The start date is after the end date." in backwards
    assert client.get(f"/sales-tax/claims.csv?start={end}&end={start}").status_code == 400


def test_the_sales_tax_page_is_worked_out_once_for_every_process_and_settles_but_its_csvs_and_tax_setup_never_do(
    client, busy, monkeypatch
):
    """B-1835: the Sales tax page read the period's claims and self-assessments whole at every visit (the default
    quarter: 0.23 s at 20,000 invoices, about 3.5 s at 300,000, 6.3% of the busy web workers' CPU). What it shows is
    worked out once for every process, the same page as worked out afresh, and under a stream of approvals at most
    every ``SETTLE_SECONDS`` (D-164); a change of the tax setup shows at once, and the CSVs are never settled."""
    from ap_coder.core.store import reports
    from ap_coder.web.pages import sales_tax as page

    clock = [1000.0]
    monkeypatch.setattr(reports, "wall", lambda: clock[0])
    worked = []
    real = taxreturn.build
    monkeypatch.setattr(taxreturn, "build", lambda *a, **k: worked.append(a[1:]) or real(*a, **k))
    start, end = dt.date(2020, 1, 1), dt.date.today()
    url, csv_url = f"/sales-tax?start={start}&end={end}&show=all", f"/sales-tax/claims.csv?start={start}&end={end}"

    def shown() -> str:  # (the page's own part: the rail's counts settle on their own, B-1738)
        return client.get(url).text.split('id="main"')[1].split("</main>")[0]

    def another_process(afresh: bool = False) -> None:
        monkeypatch.setattr(reports, "_KEPT", {})
        monkeypatch.setattr(reports, "_WORKING", {})
        if afresh:  # (nothing kept anywhere: worked out whole)
            with busy._conn() as conn:
                conn.execute("DELETE FROM report_answers")

    first = shown()
    assert "By tax and rate" in first and len(worked) == 1
    another_process()
    assert shown() == first and len(worked) == 1  # (the first process's)
    waiting = next(i for i in busy.list_invoices(REVIEW) if start.isoformat() <= (i["invoice_date"] or "") <= str(end))
    busy.approve_invoice(waiting["id"], busy.get_invoice(waiting["id"])["ai_output"], "Jordan Lee")
    clock[0] += page.SETTLE_SECONDS - 1
    assert shown() == first  # settled
    assert client.get(csv_url).content == taxreturn.to_csv(real(busy, start, end))  # (never settled)
    clock[0] += 1
    worked.clear()
    after = shown()
    assert after != first and len(worked) == 1
    another_process(afresh=True)
    assert shown() == after and len(worked) == 2  # the same page as worked out afresh
    busy.set_tax_treatment("QST", "expense_to_line")  # (within the settle: shown at once)
    assert "QST is set up\n  as not recoverable" in shown() and len(worked) == 3


def test_the_sales_tax_lists_show_a_part_at_a_time_and_the_csvs_and_tiles_every_row(client, busy, monkeypatch):
    """The claims and the self-assessments, ``ROWS_SHOWN`` at a time each ("Show more", D-162), each keeping the
    other's length; the CSVs, tiles and counts have every row; under the step, the page is as it was."""
    from ap_coder.web.pages import sales_tax as page

    start, end = dt.date(2020, 1, 1), dt.date.today()
    period = f"start={start}&end={end}"
    report = taxreturn.build(busy, start, end)
    items = [taxreturn.SelfAssessment(n, f"Vendor {n}", f"SA-{n}", "2026-01-05", "BC", "PST", 100.0, 0.07, 7.0, "CAD",
                                      taxreturn.JDE_ACCRUES if n == 3 else "") for n in range(1, 4)]  # fmt: skip
    monkeypatch.setattr(taxreturn, "self_assessment", lambda store, first, last: items)
    whole = client.get(f"/sales-tax?{period}&show=all").text
    assert len(report.claims) == 2 and "Show more" not in whole and 'id="more-' not in whole
    monkeypatch.setattr(page, "ROWS_SHOWN", 1)

    def rows(text: str) -> tuple[int, int]:
        claims, rest = text.split('id="claims"')[1].split('id="self"')
        return claims.count("<tr") - 1, rest.count("<tr") - 1  # (less each table's head)

    first = client.get(f"/sales-tax?{period}&show=all").text
    assert rows(first) == (1, 1) and first.count("of 2 shown; the CSV has every one.") == 1
    assert "1 of 3 shown; the CSV has every one." in first and "2 invoices, estimate" in first  # (tiles: every item)
    assert "JD Edwards accrues 1 of them itself" in first
    assert f'href="/sales-tax?{period}&show=all&rows=2#more-claims"' in first
    assert f'href="/sales-tax?{period}&show=all&self_rows=2#more-self"' in first
    both = client.get(f"/sales-tax?{period}&show=all&rows=2&self_rows=2").text
    assert rows(both) == (2, 2) and both.count('id="more-claims"') == both.count('id="more-self"') == 1
    assert f'href="/sales-tax?{period}&show=all&rows=2&self_rows=3#more-self"' in both and "of 2 shown" not in both
    everything = client.get(f"/sales-tax?{period}&show=all&rows=9&self_rows=9").text
    assert rows(everything) == (2, 3) and "Show more" not in everything
    claims = attachment(client.get(f"/sales-tax/claims.csv?{period}"), "sales_tax_", "text/csv")
    assert claims == taxreturn.to_csv(report)
    sa = attachment(client.get(f"/sales-tax/self-assessment.csv?{period}"), "self_assessment_", "text/csv")
    assert sa == taxreturn.self_assessment_csv(items, start, end)


# --- Vendor statements -----------------------------------------------------------------------------------------


def _statement(store: Store) -> tuple[str, bytes]:
    vendor = store.vendor_summaries()[0]
    invoices = store.vendor_invoices(vendor["vendor_key"])
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Invoice No", "Date", "Amount"])
    for inv in invoices:
        w.writerow([inv["invoice_number"], inv["invoice_date"], f"{inv['grand_total']:.2f}"])
    w.writerow(["MISSING-<b>1</b>", "2026-09-01", "123.45"])
    return vendor["vendor_key"], out.getvalue().encode()


def test_a_statement_is_reconciled_and_downloaded(client, busy):
    key, content = _statement(busy)
    page = follow(
        client,
        client.post(
            "/statements/upload",
            data={"vendor": key},
            files={"file": ("statement.csv", content, "text/csv")},
            headers=PAGE,
        ),
    )
    text = page.text
    assert "statement.csv" in text and "Matched" in text and "Not received" in text
    assert "MISSING-&lt;b&gt;1&lt;/b&gt;" in text and "MISSING-<b>1</b>" not in text  # the vendor's text is escaped
    assert "Ask the vendor" not in text and "mailto:" not in text and "Open in email" not in text  # (no drafted email)
    query = page.url.query.decode()
    data = attachment(client.get(f"/statements/reconciliation.csv?{query}"), "statement_reconciliation.csv", "text/csv")
    records = list(csv.DictReader(io.StringIO(content.decode())))
    columns = stm.map_columns(["Invoice No", "Date", "Amount"])
    assert data == stm.to_csv(stm.reconcile(records, columns, busy.vendor_invoices(key)))
    older = client.get(f"/statements?{query}&lang=fr")  # (an address saved when it chose the email's language)
    assert older.status_code == 200 and "Matched" in older.text and "Votre relevé de compte" not in older.text


def test_a_statement_whose_period_cannot_be_told_says_so(client, busy):
    """Every date reads day or month first and no invoice of AP Coder's tells which: the page says the period is
    unknown rather than showing nothing left out."""
    key = busy.vendor_summaries()[0]["vendor_key"]
    content = b"Invoice No,Date,Amount\nNOT-HELD-1,09/02/2026,10.00\nNOT-HELD-2,09/05/2026,20.00\n"
    page = follow(client, client.post("/statements/upload", data={"vendor": key},
                                      files={"file": ("s.csv", content, "text/csv")}, headers=PAGE))  # fmt: skip
    assert 'id="statement-period-unknown"' in page.text and "period unknown" in page.text


def test_a_statement_whose_dates_cannot_be_read_says_its_period_is_unknown(client, busy):
    """Dates written 01-Sep-2026: none reads, so the page says the invoices left out are not listed (B-2544)."""
    key = busy.vendor_summaries()[0]["vendor_key"]
    content = b"Invoice No,Date,Amount\nNOT-HELD-1,01-Sep-2026,10.00\nNOT-HELD-2,30-Sep-2026,20.00\n"
    page = follow(client, client.post("/statements/upload", data={"vendor": key},
                                      files={"file": ("s.csv", content, "text/csv")}, headers=PAGE))  # fmt: skip
    assert 'id="statement-dates-unread"' in page.text and "period unknown" in page.text
    assert 'id="statement-period-unknown"' not in page.text


def test_an_open_items_statement_counts_the_invoices_exported_instead_of_listing_them(client, busy):
    """D-242: ticked on the upload, the choice stays through the page (the Reconcile form, the CSV, another file):
    the vendor's exported invoice is counted in one line, not listed Not on statement; unticked, it is listed."""
    key = "northwind it solutions"  # the demo's: #1 approved, #10 in review, both in September
    exported = busy.get_invoice(1)
    busy.create_export_batch([1], "csv")
    content = b"Invoice No,Date,Amount\nOPEN-1,2026-09-01,10.00\nOPEN-2,2026-09-30,20.00\n"
    upload = {"vendor": key, "open_items": "1"}
    page = follow(client, client.post("/statements/upload", data=upload,
                                      files={"file": ("s.csv", content, "text/csv")}, headers=PAGE))  # fmt: skip
    assert page.url.params["open_items"] == "1"
    text = page.text
    assert "1 invoice already exported is not expected on an open-items statement." in text
    assert "Exported (batch" not in text and "1 not on statement" in text
    assert 'name="open_items" value="1" checked' in text  # the Reconcile form keeps it
    assert f"/statements?vendor={key.replace(' ', '%20')}&amp;open_items=1" in text  # and Choose another file
    assert 'name="open_items" value="1" checked' in client.get(f"/statements?vendor={key}&open_items=1").text
    query = page.url.query.decode()
    data = attachment(client.get(f"/statements/reconciliation.csv?{query}"), "statement_reconciliation.csv", "text/csv")
    records = list(csv.DictReader(io.StringIO(content.decode())))
    columns = stm.map_columns(["Invoice No", "Date", "Amount"])
    assert data == stm.to_csv(stm.reconcile(records, columns, busy.vendor_invoices(key), open_items=True))
    assert exported["invoice_number"] not in data.decode("utf-8-sig")
    plain = client.get("/statements", params={"vendor": key, "file": page.url.params["file"]}).text
    assert "already exported" not in plain and "Exported (batch" in plain and "2 not on statement" in plain
    assert 'name="open_items" value="1">' in plain


def test_the_sheet_picker_keeps_the_open_items_choice_only_when_ticked(client, busy):
    """D-242: choosing another sheet of a workbook keeps open_items=1 when ticked; unticked, the address gets no empty
    open_items= at all."""
    key = busy.vendor_summaries()[0]["vendor_key"]
    book = openpyxl.Workbook()
    book.active.append(["Nothing here"])
    book.create_sheet("Statement").append(["Invoice No", "Amount"])
    raw = io.BytesIO()
    book.save(raw)
    page = follow(client, client.post("/statements/upload", data={"vendor": key},
                                      files={"file": ("s.xlsx", raw.getvalue(), "application/octet-stream")},
                                      headers=PAGE))  # fmt: skip
    assert 'name="sheet" data-autosubmit' in page.text and 'type="hidden" name="open_items"' not in page.text
    ticked = client.get("/statements", params={**page.url.params, "open_items": "1"}).text
    assert '<input type="hidden" name="open_items" value="1">' in ticked


def test_statement_columns_can_be_picked(client, busy):
    key, content = _statement(busy)
    page = follow(
        client,
        client.post(
            "/statements/upload", data={"vendor": key}, files={"file": ("s.csv", content, "text/csv")}, headers=PAGE
        ),
    )
    token = page.url.params["file"]
    unpicked = client.get("/statements", params={"vendor": key, "file": token, "col_number": "", "col_amount": ""})
    assert "Pick the invoice number column" in unpicked.text and "Matched" not in unpicked.text
    gone = client.get("/statements", params={"vendor": key, "file": "nope"})
    assert "Upload the file again" in gone.text


def test_a_statement_from_excel_with_two_sheets(client, busy):
    key, content = _statement(busy)
    book = openpyxl.Workbook()
    book.active.title = "Notes"
    book.active.append(["Nothing here"])
    sheet = book.create_sheet("Statement")
    for row in csv.reader(io.StringIO(content.decode())):
        sheet.append(row)
    raw = io.BytesIO()
    book.save(raw)
    page = follow(
        client,
        client.post(
            "/statements/upload",
            data={"vendor": key},
            files={"file": ("s.xlsx", raw.getvalue(), "application/octet-stream")},
            headers=PAGE,
        ),
    )
    # The sheet that is a statement opens first (its columns looked for, B-2546); the other can still be picked.
    assert 'name="sheet" data-autosubmit' in page.text and "Matched" in page.text
    token = page.url.params["file"]
    text = client.get("/statements", params={"vendor": key, "file": token, "sheet": "Notes"}).text
    assert "Nothing here" in text and "Matched" not in text
    text = client.get("/statements", params={"vendor": key, "file": token, "sheet": "Statement"}).text
    assert "Matched" in text


def test_a_sheet_of_thousands_of_columns_is_refused_before_it_is_read(client, monkeypatch):
    """B-1499: a CSV of 100,000 short columns (0.9 MB) took 0.3 GB and 4 s to read, one of 50 MB some 10 GB, and
    anyone who may upload a statement could send it. A CSV or a workbook's sheet over MAX_COLUMNS columns is now
    refused, before pandas reads it."""

    def not_read(*args, **kwargs):
        raise AssertionError("pandas read it")

    monkeypatch.setattr(files.pd, "read_csv", not_read)
    monkeypatch.setattr(files.pd, "read_excel", not_read)
    cells = [f"c{i}" for i in range(100_000)]
    wide = (",".join(cells) + "\n" + ",".join("1" * len(cells)) + "\n").encode()
    sent = client.post("/statements/upload", files={"file": ("statement.csv", wide, "text/csv")}, headers=PAGE)
    assert sent.status_code == 400 and "This file has 100,000 columns" in sent.json()["error"]
    # The header after blank lines, a line break inside its first (quoted) cell: still its header.
    hidden = ('\r\n\n"Invoice\nNo",' + ",".join(cells[:1_000]) + "\n1\n").encode()
    with pytest.raises(files.SheetError, match="1,001 columns"):
        files.read_sheet("statement.csv", hidden)
    book = openpyxl.Workbook()
    book.active.append(cells[:1_000])
    raw = io.BytesIO()
    book.save(raw)
    with pytest.raises(files.SheetError, match="1,000 columns"):
        files.read_sheet("statement.xlsx", raw.getvalue())


def test_a_statement_is_compared_with_the_vouchers_loaded_from_jd_edwards_too(chart_company, chart_company_client):
    """B-2605: a statement was compared only with AP Coder's own invoices, so every invoice already keyed in JD
    Edwards (the voucher list loaded on JD Edwards files) showed "Not received". It is compared with both, and each
    line says where its invoice was found."""
    store, client = chart_company.store, chart_company_client
    key = next(v["vendor_key"] for v in store.vendor_summaries() if v["vendor_name"].startswith("Quill"))
    in_jde = [r for r in store.erp_register() if r["an8"] == store.vendor_ids()[key]]
    (mine,) = store.vendor_invoices(key)
    content = ("Invoice No,Date,Amount\n"
               f"{in_jde[0]['invoice_number']},{in_jde[0]['invoice_date']},{in_jde[0]['total']:.2f}\n"
               f"{in_jde[1]['invoice_number']},{in_jde[1]['invoice_date']},{in_jde[1]['total'] + 5:.2f}\n"
               f"{mine['invoice_number']},{mine['invoice_date']},{mine['grand_total']:.2f}\n"
               "NOWHERE-1,2025-02-01,10.00\n").encode()  # fmt: skip
    page = follow(client, client.post("/statements/upload", data={"vendor": key},
                                      files={"file": ("s.csv", content, "text/csv")}, headers=PAGE))  # fmt: skip
    rows = {re.sub(r"<[^>]+>", "", cells[1]).strip(): [re.sub(r"<[^>]+>|\s+", " ", c).strip() for c in cells]
            for cells in (re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
                          for row in page.text.split('id="result"', 1)[1].split("<tbody>", 1)[1]
                          .split("</tbody>", 1)[0].split("</tr>")) if len(cells) > 1}  # fmt: skip
    first, second = in_jde[0]["invoice_number"], in_jde[1]["invoice_number"]
    assert rows[first][0].endswith("Matched") and "In JD Edwards" in rows[first][6], rows[first]
    assert rows[second][0].endswith("Amount differs") and "In JD Edwards" in rows[second][6], rows[second]
    assert rows[mine["invoice_number"]][0].endswith("Matched") and "JD Edwards" not in rows[mine["invoice_number"]][6]
    assert rows["NOWHERE-1"][0].endswith("Not received")
    assert "and the vouchers loaded from JD Edwards" in page.text
    query = page.url.query.decode()
    data = client.get(f"/statements/reconciliation.csv?{query}").content.decode("utf-8-sig")
    assert data.count("In JD Edwards") == 2


def test_a_statement_finds_the_vouchers_of_a_supplier_number_typed_with_a_leading_zero(chart_company):
    """B-2614: the vouchers loaded from JD Edwards under another name were found by the supplier number compared as
    text, so a number typed with a leading zero in Settings → JD Edwards ("0886135" for 886135, as B-2487's) missed
    them and the statement's invoices already in JD Edwards showed "Not received"."""
    from ap_coder.erp import jde_settings
    from ap_coder.web.pages import statements as statements_page

    store = chart_company.store
    key = next(v["vendor_key"] for v in store.vendor_summaries() if v["vendor_name"].startswith("Quill"))
    an8 = store.vendor_ids()[key]
    (first, *_) = [r for r in store.erp_register() if r["an8"] == an8]
    settings = jde_settings.load(store)
    settings.an8_overrides["quill courier services"] = f"0{an8}"  # AP Coder's own name for it, and its number
    jde_settings.save(store, settings)
    records = [
        {"Invoice No": first["invoice_number"], "Date": first["invoice_date"], "Amount": f"{first['total']:.2f}"}
    ]
    rec = statements_page.reconciliation(store, "quill courier services", records,
                                         {"number": "Invoice No", "date": "Date", "amount": "Amount"})  # fmt: skip
    (line,) = rec.lines
    assert (line.status, line.note.split(",")[0]) == (stm.MATCHED, stm.IN_JDE)


def test_month_end_with_a_chart_shows_each_account_as_its_one_string(chart_company, chart_company_client):
    """B-2606: in a chart company Month-end showed an account as "7420.4213" with its business unit under it, and the
    By GL account table added up the lines of one object and subsidiary on every business unit as one account: a
    line's account is one string, business unit.object.subsidiary (``chart.join_account``), shown and totalled so."""
    from ap_coder.core import chart

    end = dt.date.today() + dt.timedelta(days=60)
    items = [a for a in accruals.build(chart_company.store, end) if a.gl_code not in ("", "UNASSIGNED")]
    assert items
    text = re.sub(r"\s+", " ", chart_company_client.get(f"/month-end?end={end}").text)
    by_gl = text.split("By GL account", 1)[1].split("Accruals schedule", 1)[0]
    schedule = text.split("Accruals schedule", 1)[1]
    for a in items:
        whole = chart.join_account(a.cost_center, a.gl_code)
        assert f'<div class="gl">{whole}<small>' in by_gl and f'<div class="gl">{whole}<small>' in schedule, whole
        assert f'<small class="muted">{a.cost_center}</small>' not in schedule


def test_the_accruals_csv_of_a_chart_company_gives_each_account_as_its_one_string(chart_company, chart_company_client):
    """B-2615: the accruals CSV (booked from) gave a chart company's account as its object and subsidiary
    ("1620.130") with the business unit beside it ("0021061010"), as the page did before B-2606: opened in Excel they
    are the numbers 1620.13 and 21061010, an account JD Edwards does not have. The GL account column is the one
    string, business unit.object.subsidiary, as the page shows it (text in Excel: it is no number)."""
    from ap_coder.core import chart

    end = dt.date.today() + dt.timedelta(days=60)
    items = [a for a in accruals.build(chart_company.store, end) if a.gl_code not in ("", "UNASSIGNED")]
    assert items and all(a.cost_center for a in items)
    data = attachment(chart_company_client.get(f"/month-end/accruals.csv?end={end}"), f"accruals_{end}.csv", "text/csv")
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig").split("\n", 1)[1])))
    coded = [r for r in rows if r["GL account"] not in ("", "UNASSIGNED")]
    assert sorted(r["GL account"] for r in coded) == sorted(chart.join_account(a.cost_center, a.gl_code) for a in items)


def _sheet(response, name: str) -> list[list]:
    data = attachment(response, name, files.XLSX)
    return [list(row) for row in openpyxl.load_workbook(io.BytesIO(data)).active.iter_rows(values_only=True)]


def test_the_accruals_schedule_downloads_as_a_workbook_whose_accounts_stay_text(chart_company_client):
    """B-2633: the accruals CSV, opened in Excel, made an account 0021061010.1620.130 a number or a reference 000417
    the number 417. The page's main download is a workbook to read: the CSV's rows, each code a text cell, leading
    zeros and all, each amount a number; the CSV stays, a link beside it."""
    from tests.web.test_web_jde_loaded import same_rows

    client = chart_company_client
    end = dt.date.today() + dt.timedelta(days=60)
    page = client.get(f"/month-end?end={end}").text
    assert f'href="/month-end/accruals.xlsx?end={end}"' in page and f'href="/month-end/accruals.csv?end={end}"' in page
    sheet = _sheet(client.get(f"/month-end/accruals.xlsx?end={end}"), f"accruals_{end}.xlsx")
    lines = list(csv.reader(io.StringIO(client.get(f"/month-end/accruals.csv?end={end}").content.decode("utf-8-sig"))))
    same_rows(sheet, lines[1:])  # (the CSV's first line is its title: the sheet's name)
    assert len(sheet) > 1 and all(isinstance(cells[6], (int, float)) for cells in sheet[1:])
    accounts = [cells[4] for cells in sheet[1:] if cells[4] not in (None, "UNASSIGNED")]
    assert accounts and all(isinstance(a, str) and a.startswith("0") for a in accounts)  # 0021061010.1620.130


def test_a_statement_reconciliation_downloads_as_a_workbook_whose_invoice_numbers_stay_text(client, busy):
    """B-2633: the reconciliation's CSV, opened in Excel, made the invoice number 000417 the number 417. Its main
    download is a workbook: the CSV's rows, invoice numbers text, amounts numbers; the CSV stays beside it."""
    from tests.web.test_web_jde_loaded import same_rows

    key, content = _statement(busy)
    content += b"000417,2026-09-02,50.00\n"
    page = follow(client, client.post("/statements/upload", data={"vendor": key},
                                      files={"file": ("s.csv", content, "text/csv")}, headers=PAGE))  # fmt: skip
    query = page.url.query.decode()
    assert "/statements/reconciliation.xlsx?" in page.text and "/statements/reconciliation.csv?" in page.text
    sheet = _sheet(client.get(f"/statements/reconciliation.xlsx?{query}"), "statement_reconciliation.xlsx")
    lines = list(csv.reader(io.StringIO(client.get(f"/statements/reconciliation.csv?{query}").text.lstrip("﻿"))))
    same_rows(sheet, lines)
    assert ["000417", 50.0] in [[cells[1], cells[3]] for cells in sheet]
    assert all(isinstance(cells[3], (int, float)) for cells in sheet[1:] if cells[3] is not None)
