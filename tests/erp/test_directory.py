"""The invoice directory (directory.py, /search): filters over each column, sort, pages, columns, layouts, export."""

from __future__ import annotations

import csv
import io
import json
from urllib.parse import parse_qsl

import pytest
from openpyxl import load_workbook

from ap_coder.core.store import APPROVED, PARKED, REVIEW, Store
from ap_coder.erp import directory as d
from tests.conftest import SAMPLE_STEM, SAMPLES, copy_database
from tests.webclient import PAGE, client_for, follow


@pytest.fixture
def store(tmp_path, setup_demo_template):
    return copy_database(setup_demo_template, tmp_path / "private" / "ap.db")  # sample setup, then demo


def ids(store, **filters):
    return sorted(r["id"] for r in d.run(store, d.Query(filters=filters)).rows)


def every(store, column):
    return [d.cell(r, column) for r in d.run(store, d.Query(), everything=True).rows]


# --- Filters ----------------------------------------------------------------------------------------------------------


def test_text_filters_contain_start_end_exact_and_not(store):
    vendors = every(store, "vendor")
    assert len(ids(store, vendor="north")) == sum("north" in v.lower() for v in vendors)
    assert len(ids(store, vendor="north*")) == sum(v.lower().startswith("north") for v in vendors)
    assert len(ids(store, vendor="*inc.")) == sum(v.lower().endswith("inc.") for v in vendors)
    assert ids(store, vendor="=northwind it solutions inc.") == ids(store, vendor="north*")
    assert len(ids(store, vendor="!north")) == len(vendors) - len(ids(store, vendor="north"))
    assert ids(store, invoice_number="nw-2026-091?") == ids(store, invoice_number="=NW-2026-0912")


def test_wildcards_never_reach_sql_as_its_own(store, tmp_path):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    a = store.add_invoice(pdf, {"vendor_name": "100% Pure_Water Ltd", "invoice_number": "A_1", "grand_total": 5},
                          {"issues": []})  # fmt: skip
    store.add_invoice(pdf, {"vendor_name": "100X PureXWater Ltd", "invoice_number": "AB1", "grand_total": 5},
                      {"issues": []})  # fmt: skip
    assert ids(store, vendor="100%") == [a]  # % and _ are letters here, not SQL's wildcards
    assert ids(store, invoice_number="=a_1") == [a]
    assert ids(store, vendor="'; DROP TABLE invoices; --") == []
    assert store.get_invoice(a)


def test_text_filters_ignore_accents_and_case_beyond_ascii(store, tmp_path):
    """SQLite's lower() and LIKE fold only A to Z: "énergir" never found "Énergir S.E.C."."""
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    a = store.add_invoice(pdf, {"vendor_name": "Énergir S.E.C.", "invoice_number": "É-100", "grand_total": 5},
                          {"issues": []})  # fmt: skip
    for typed in ("énergir", "ÉNERGIR", "energir", "=énergir s.e.c.", "=ENERGIR S.E.C.", "*gir s.e.c."):
        assert ids(store, vendor=typed) == [a], typed
    assert ids(store, invoice_number="=é-100") == [a]
    assert a not in ids(store, vendor="!énergir")


def test_amount_filters(store):
    totals = every(store, "total")
    assert len(ids(store, total=">10000")) == sum(t > 10000 for t in totals)
    assert len(ids(store, total="<=3053.12")) == sum(t <= 3053.12 for t in totals)
    assert len(ids(store, total="2000..12000")) == sum(2000 <= t <= 12000 for t in totals)
    assert len(ids(store, total="12000..2000")) == len(ids(store, total="2000..12000"))  # either order
    assert len(ids(store, total="18,017.85")) == 1 and len(ids(store, total="$18017.85")) == 1
    assert len(ids(store, total="!18017.85")) == len(totals) - 1
    assert len(ids(store, total="<0")) == 1  # the credit note


def test_date_filters_by_day_month_year_and_range(store):
    dates = every(store, "invoice_date")
    assert len(ids(store, invoice_date="2026-09")) == sum(x.startswith("2026-09") for x in dates)
    assert len(ids(store, invoice_date="2026")) == len(dates)
    assert len(ids(store, invoice_date="2026-09-14")) == sum(x == "2026-09-14" for x in dates)
    assert len(ids(store, invoice_date=">2026-09-14")) == sum(x > "2026-09-14" for x in dates)
    assert len(ids(store, invoice_date=">=2026-09-14")) == sum(x >= "2026-09-14" for x in dates)
    assert len(ids(store, invoice_date="<2026-09")) == sum(x < "2026-09-01" for x in dates)
    assert len(ids(store, invoice_date="2026-07..2026-09")) == sum("2026-07-01" <= x <= "2026-09-30" for x in dates)
    assert len(ids(store, invoice_date="!2026-09")) == sum(not x.startswith("2026-09") for x in dates)


def test_po_gl_status_and_has_or_has_not(store):
    pos = every(store, "po")
    assert len(ids(store, po="*")) == sum(bool(p) for p in pos)
    assert len(ids(store, po="!*")) == sum(not p for p in pos)
    gls = every(store, "gl")
    assert len(ids(store, gl="1550")) == sum("1550" in (g or "") for g in gls)
    assert len(ids(store, gl="15*")) == sum(any(c.startswith("15") for c in (g or "").split(", ")) for g in gls)
    assert len(ids(store, gl="!6010")) == sum("6010" not in (g or "") for g in gls)
    assert all("UNASSIGNED" not in (g or "") for g in gls)
    assert ids(store, status="approved") == sorted(i["id"] for i in store.list_invoices(APPROVED))
    assert len(ids(store, status="approved,review")) == len(gls)
    assert ids(store, batch="*") == [] and len(ids(store, batch="!*")) == len(gls)


def test_gl_has_one_or_has_none_is_what_the_gl_accounts_column_shows(tmp_path):
    """B-3842: an invoice whose lines have no GL account yet (UNASSIGNED) shows none in the GL accounts column, but "!*"
    (has none) left it out and "*" (has one) found it."""
    own = Store(tmp_path / "ap.db")
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    line = {"line_number": 1, "description": "Gravel", "quantity": 1, "unit_price": 100.0, "amount": 100.0}
    coded = own.add_invoice(pdf, {"vendor_name": "Northern Gravel Ltd.", "invoice_number": "G-1", "grand_total": 105,
                                  "line_items": [{**line, "predicted_gl_code": "5410"}]}, {})  # fmt: skip
    uncoded = own.add_invoice(pdf, {"vendor_name": "Prairie Fuel Stop", "invoice_number": "F-2", "grand_total": 63,
                                    "line_items": [{**line, "predicted_gl_code": "UNASSIGNED"}]}, {})  # fmt: skip
    shown = {r["id"]: d.cell(r, "gl") for r in d.run(own, d.Query(), everything=True).rows}
    assert shown == {coded: "5410", uncoded: None}  # the GL accounts column
    assert ids(own, gl="!*") == ids(own, gl="!") == [uncoded]  # has none
    assert ids(own, gl="*") == [coded]  # has one
    assert ids(own, gl="unassigned") == [uncoded]  # the word typed still finds them
    assert ids(own, gl="!5410") == [uncoded]


def test_filters_that_cannot_be_read_are_explained_and_left_out(store):
    result = d.run(store, d.Query(filters={"total": "lots", "invoice_date": "yesterday", "vendor": ">north",
                                           "id": "abc", "where": "x"}))  # fmt: skip
    assert set(result.problems) == {"total", "invoice_date", "vendor", "id", "where"}
    assert "not an amount" in result.problems["total"] and "not a date" in result.problems["invoice_date"]
    assert result.total == 10  # nothing filtered


def test_quick_search_on_top_of_the_filters(store):
    assert d.run(store, d.Query(q="northwind")).total == 2
    assert d.run(store, d.Query(q="northwind", filters={"total": "<0"})).total == 1
    assert d.run(store, d.Query(q="zzz-nothing")).total == 0


def test_quick_search_binds_nothing_per_hit_and_a_long_query_fits_older_sqlite(store, few_sql_variables):
    """The quick search's hits are counted, sorted and paged by SQLite (D-157): nothing is bound per hit (a stock
    SQLite build takes 32,766 bound variables, an older one 999), and the longest query (200 characters, every part
    a number) stays within 999."""
    from ap_coder.erp import search

    real = {i["id"] for i in store.list_invoices()}
    found = d.run(store, d.Query(q="pdf"), everything=True)  # every file name
    assert found.total == len(real) and {r["id"] for r in found.rows} == real
    for long in (" ".join(str(n) for n in range(100, 200)), " ".join(str(n) for n in range(10, 99))):
        query = d.Query.from_params({"q": long})
        assert len(d.where(query)[1]) < 999 and d.run(store, query).total == len(search.find(store, query.q))


# --- Sort, pages, columns -------------------------------------------------------------------------------------------


def test_sorting_puts_empty_values_last_either_way(store):
    for descending in (False, True):
        pos = [d.cell(r, "po") for r in d.run(store, d.Query(sort="po", descending=descending)).rows]
        filled = [p for p in pos if p]
        assert pos[: len(filled)] == sorted(filled, key=str.lower, reverse=descending) and not any(pos[len(filled) :])
    totals = [d.cell(r, "total") for r in d.run(store, d.Query(sort="total", descending=False)).rows]
    assert totals == sorted(totals)


def test_pages_of_a_hundred(tmp_path):
    store = Store(tmp_path / "a.db")
    gt = json.loads((SAMPLES / "ground_truth" / f"{SAMPLE_STEM}.json").read_text(encoding="utf-8"))
    for i in range(205):
        store.add_invoice(tmp_path / f"{i}.pdf", {**gt, "invoice_number": f"N-{i}"}, {"issues": []})
    first, last = d.run(store, d.Query()), d.run(store, d.Query(page=99))
    assert (first.total, first.pages, len(first.rows), first.first, first.last) == (205, 3, 100, 1, 100)
    assert (last.page, len(last.rows), last.first, last.last) == (3, 5, 201, 205)
    seen = [r["id"] for p in (1, 2, 3) for r in d.run(store, d.Query(page=p)).rows]
    assert sorted(seen) == sorted(set(seen)) and len(seen) == 205  # no invoice twice, none missing
    assert len(d.run(store, d.Query(), everything=True).rows) == 205


def test_the_query_is_its_url():
    q = d.Query(columns=["gl", "vendor", "po"], filters={"vendor": "n*", "total": ">5"}, sort="total",
                descending=False, page=2, q="0912")  # fmt: skip
    assert d.Query.from_params(parse_qsl(q.query_string())) == q
    odd = d.Query.from_params([("col", "nope"), ("col", "vendor"), ("col", "vendor"), ("f_nope", "x"),
                               ("sort", "where"), ("page", "-4"), ("f_po", "  ")])  # fmt: skip
    assert (odd.columns, odd.filters, odd.sort, odd.page) == (["vendor"], {}, d.DEFAULT_SORT, 1)
    assert d.Query.from_params({}).columns == list(d.DEFAULT_COLUMNS)


# --- Layouts ----------------------------------------------------------------------------------------------------------


def test_layouts_saved_replaced_defaulted_and_deleted(store):
    assert d.presets(store) == [] and d.default_preset(store) is None
    with pytest.raises(ValueError):
        d.save_preset(store, "   ", "")
    d.save_preset(store, "Approved", "col=vendor&f_status=approved&page=3&evil=1", make_default=True)
    d.save_preset(store, "approved", "col=total")  # the same name, another case: replaced
    assert [(p["name"], p["query"]) for p in d.presets(store)] == [("approved", "col=total&sort=received&dir=desc")]
    assert d.default_preset(store)["name"] == "approved"  # the default follows the new spelling
    assert d.set_default(store, "approved") and d.default_preset(store)["name"] == "approved"
    assert not d.set_default(store, "nope")
    assert d.delete_preset(store, "approved") and d.presets(store) == [] and d.default_preset(store) is None
    assert not d.delete_preset(store, "approved")
    store.set_setting(d.PRESETS_SETTING, "not json")
    assert d.presets(store) == []


def test_a_default_layout_saved_again_in_another_case_stays_the_default(store):
    """Saved again as "month end", the default layout "Month end" is still the one the directory opens with."""
    d.save_preset(store, "Month end", "f_status=review", make_default=True)
    d.save_preset(store, "month end", "f_status=approved")  # the default not ticked again
    assert d.default_preset(store) == {"name": "month end", "query": d._clean("f_status=approved"), "shared": False}


def test_a_layout_named_standard_leaves_a_choice_of_the_standard_layout_alone(store):
    """A person who chose the standard layout saves one named "(Standard)": their choice stays the standard one."""
    d.set_default(store, "", "user:1")
    d.save_preset(store, d.STANDARD.title(), "f_status=approved", owner="user:1")
    assert d.default_preset(store, "user:1") is None


# --- The page ---------------------------------------------------------------------------------------------------------


def test_the_page_filters_sorts_and_shows_the_columns_chosen(store):
    client = client_for(store)
    page = client.get("/search").text
    assert "Find an invoice" in page and page.count("<tr>") >= 10 and 'name="f_vendor"' in page
    page = client.get("/search?col=gl&col=vendor&col=total&f_total=%3C0&sort=total&dir=asc").text
    assert page.index(">GL accounts<") < page.index(">Vendor<") and "Rows 1–1 of 1" in page
    assert 'aria-sort="ascending"' in page
    assert "is not a date" in client.get("/search?f_due_date=soon").text


def test_the_page_opens_with_the_default_layout(store):
    client = client_for(store)
    answer = client.post("/search/presets", data={"name": "Credits", "query": "col=vendor&col=total&f_total=<0",
                                                  "make_default": "1"}, headers=PAGE)  # fmt: skip
    assert "Layout “Credits” saved." in follow(client, answer)
    page = client.get("/search").text
    assert "Rows 1–1 of 1" in page and "Opens first" in page
    assert "Rows 1–10 of 10" in client.get("/search?sort=received").text  # its own query wins
    assert client.post("/search/presets", data={"name": "Credits"}).status_code == 403  # not from AP Coder's page
    follow(client, client.post("/search/presets/default", data={"name": ""}, headers=PAGE))
    assert "Rows 1–10 of 10" in client.get("/search").text
    assert client.post("/search/presets/default", data={"name": "gone"}, headers=PAGE).status_code == 404
    assert "deleted" in follow(client, client.post("/search/presets/delete", data={"name": "Credits"}, headers=PAGE))
    assert client.post("/search/presets/delete", data={"name": "Credits"}, headers=PAGE).status_code == 404
    assert client.post("/search/presets", data={"name": ""}, headers=PAGE).status_code == 400


def test_the_page_after_choosing_or_deleting_a_layout_opens_with_the_default(store):
    """The page that says "now opens with Credits" (its address only ``?flash=``) shows Credits, as does the page
    after another layout is deleted, not the standard layout."""
    client = client_for(store)
    for name in ("Credits", "Other"):
        client.post("/search/presets", data={"name": name, "query": "col=vendor&col=total&f_total=<0"}, headers=PAGE)
    assert "Rows 1–1 of 1" in follow(client, client.post("/search/presets/default", data={"name": "Credits"},
                                                         headers=PAGE))  # fmt: skip
    assert "Rows 1–1 of 1" in follow(client, client.post("/search/presets/delete", data={"name": "Other"},
                                                         headers=PAGE))  # fmt: skip


def test_export_has_the_columns_shown_and_every_row_kept(store):
    client = client_for(store)
    query = "col=vendor&col=total&col=status&f_status=approved&sort=total&dir=asc"
    response = client.get(f"/search/export.csv?{query}")
    assert response.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    approved = sorted(store.list_invoices(APPROVED), key=lambda r: r["grand_total"])
    assert rows == [["Vendor", "Total", "Status"]] + [
        [r["vendor_name"], f"{r['grand_total']:.2f}", "Approved"] for r in approved
    ]
    book = load_workbook(io.BytesIO(client.get(f"/search/export.xlsx?{query}").content))
    sheet = book.active
    assert [c.value for c in sheet[1]] == ["Vendor", "Total", "Status"] and sheet.max_row == len(approved) + 1


def test_the_directorys_excel_export_writes_approved_on_and_received_as_dates(store):
    """Real dates Excel sorts and filters, not text ("2026-11-12T09:05:04"), as the invoice and due dates are."""
    query = "col=vendor&col=reviewed_at&col=received&f_status=approved"
    sheet = load_workbook(io.BytesIO(client_for(store).get(f"/search/export.xlsx?{query}").content)).active
    assert [c.value for c in sheet[1]] == ["Vendor", "Approved on", "Received"] and sheet.max_row > 1
    assert {tuple(c.data_type for c in row) for row in sheet.iter_rows(min_row=2)} == {("s", "d", "d")}


def _cells(content: bytes) -> list:
    """What a workbook's first sheet shows: its title, frozen panes, filter, column widths and every cell's value,
    type and look."""
    sheet = load_workbook(io.BytesIO(content)).worksheets[0]
    widths = {k: d.width for k, d in sheet.column_dimensions.items()}
    cells = [(c.coordinate, c.value, c.data_type, c.number_format, c.font.b, c.fill.fgColor.rgb, c.alignment.vertical,
              c.quotePrefix) for row in sheet.iter_rows() for c in row]  # fmt: skip
    return [sheet.title, sheet.freeze_panes, sheet.auto_filter.ref, widths, cells]


def test_the_directorys_workbook_written_row_by_row_is_the_sheet_it_was(tmp_path):
    """The directory's Excel export, written a row at a time without openpyxl's cells (D-157, D-169:
    ``sheet_workbook``), has the cells, types, formats, widths, frozen header and filter the whole sheet held in memory
    had (``exports._sheet``)."""
    from openpyxl import Workbook

    from ap_coder.erp.exports import _sheet, sheet_workbook

    columns = [("vendor", "Vendor"), ("invoice_date", "Invoice date"), ("total", "Total"),
               ("reviewed_at", "Approved at"), ("status", "Status"), ("batch", "Export batch")]  # fmt: skip
    rows = [{"vendor": v, "invoice_date": day, "total": total, "reviewed_at": at, "status": "Approved", "batch": n}
            for n, (v, day, total, at) in enumerate([
                ("North", "2026-09-14", 1250.5, "2026-09-15 10:04:05"), ('=HYPERLINK("x")', "", None, None),
                ("-5 Ltd", "not a date", -12.0, "2026-09-15T10:04:05"), ("+1 @x", None, 0, ""),
                ("bad\x01text", "2026-02-30", 3, "x"), ("x" * 90, "2026-01-01", 1e9, None)])]  # fmt: skip
    rows += [
        {"vendor": v, "total": total, "status": status, "batch": batch, "reviewed_at": at}
        for v, total, status, batch, at in [
            (" two spaces ", "", True, False, "2026-09-15 10:04:05.250"),
            ("   ", "=1+1", "#N/A", "#DIV/0!", 7),
            ('A & B <Co> "x"', 12345678901234567890, "line\nbreak", 2**53 + 1, "2026-12-31 23:59:59"),
            ("é ü 東京 \r", 0.1 + 0.2, "tab\there", -0.0, "1900-02-28"),
            ("y" * 40_000, 1 / 3, None, "", None),
        ]
    ]
    rows += [{"vendor": f"Vendor {n}" + "y" * (n // 20), "total": n / 3, "invoice_date": "2026-03-01"}
             for n in range(600)]  # fmt: skip
    for shown in (rows, rows[:3], []):
        whole = Workbook()
        _sheet(whole.active, "Invoices", columns, shown)
        path = tmp_path / "whole.xlsx"
        whole.save(path)
        written = io.BytesIO()
        sheet_workbook(written, "Invoices", columns, iter(shown))
        assert _cells(path.read_bytes()) == _cells(written.getvalue())


def test_export_never_writes_a_formula(store, tmp_path):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    store.add_invoice(pdf, {"vendor_name": '=HYPERLINK("x")', "invoice_number": "1", "grand_total": 1}, {"issues": []})
    text = client_for(store).get("/search/export.csv?col=vendor&f_invoice_number==1").content.decode("utf-8-sig")
    assert "\n=HYPERLINK" not in text and "'=HYPERLINK" in text


def test_row_actions_follow_where_the_invoice_is(store):
    client = client_for(store)
    review = store.list_invoices(REVIEW)[0]
    store.park_invoice(review["id"], "tester", "Waiting for the PO")
    page = client.get("/search?col=vendor").text
    assert f'action="/search/{review["id"]}/unpark"' in page
    approved = store.list_invoices(APPROVED)[0]
    assert f'href="/search/{approved["id"]}/approved.pdf"' in page
    assert store.get_invoice(review["id"])["status"] == PARKED


def test_a_status_filter_with_more_statuses_than_sqlite_takes_variables(store, few_sql_variables):
    """The Status filter comes from the address: a link or a script can list a status a thousand times. One "?" per
    status typed failed past SQLite's variable limit (999 on older builds), and a status that doesn't exist just
    matched nothing without a word (B-126)."""
    assert ids(store, status=",".join(["review"] * 1200)) == ids(store, status="review")
    with pytest.raises(d.FilterError):
        d.condition("status", "reveiw")


def test_the_directorys_ids_and_rows_are_read_in_one_step_as_row_by_row(store, monkeypatch):
    """B-1735: an export read its invoices' ids (up to 50,000) and then their rows (1,000 at a time) one row at a time.
    Each row handed the worker's lock on Python back to SQLite and took it again: with three other requests busy in
    the worker, 50,000 ids took 132 s instead of 0.2 s, a part of 1,000 rows 27.5 s instead of 15 ms. Both are read
    in one step, each in its order, the rows as reading them one by one gives them."""
    from ap_coder.core.store import summary

    query = d.Query(sort="total", descending=False)
    where, params, _ = d.where(query)
    order = d.order_by(query)
    with store._conn() as conn:
        listed = [r[0] for r in conn.execute(f"{d.ROWS_SQL} SELECT id FROM rows WHERE {where} ORDER BY {order} LIMIT ? "
                                             "OFFSET ?", [*params, 50_000, 0])]  # fmt: skip
        shown = {r["id"]: dict(r) for r in conn.execute(f"{d.ROWS_SQL} SELECT {d.ROW_FIELDS} FROM rows")}
    stepped = []
    real = summary.fetch_rows
    monkeypatch.setattr(summary, "fetch_rows", lambda conn, sql, args=(): stepped.append(sql) or real(conn, sql, args))
    assert store.directory_ids(d.ROWS_SQL, where, params, order, 50_000) == listed and len(listed) > 3
    assert store.directory_ids(d.ROWS_SQL, where, params, order, 2, 1) == listed[1:3]
    picked = [listed[2], listed[0], 10**9, listed[1]]  # (one gone meanwhile: left out)
    rows = store.directory_rows_of(d.ROWS_SQL, d.ROW_FIELDS, picked)
    assert [{k: v for k, v in r.items() if k != "exported_at"} for r in rows] == [shown[i] for i in picked[:2]] + [
        shown[listed[1]]]  # fmt: skip
    assert len(stepped) == 3 and all("FROM rows" in sql for sql in stepped)
