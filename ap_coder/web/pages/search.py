"""The invoice directory: every invoice in one table, filtered column by column (``directory.py``).

``GET /search`` shows it: a filter box over each column (query by example), sort by a heading, 100 rows a page, the
columns chosen and ordered, saved layouts ("presets"), and the filtered rows exported (CSV or Excel). The quick search
(``q``: vendor, invoice or PO number, amount; ``search.find``) narrows it further and also looks in the ERP register.
An invoice in the queue opens, a parked one can be brought back, and an approved one can be downloaded with its
APPROVED stamp (``GET /search/<id>/approved.pdf``).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, BinaryIO

from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ap_coder.core import ui
from ap_coder.core.safe import csv_row
from ap_coder.core.store import APPROVED, FAILED, PARKED, PENDING, REJECTED, REVIEW
from ap_coder.erp import directory, search
from ap_coder.web.access import is_admin
from ap_coder.web.core import (
    done,
    get_store,
    local_url,
    page_meta,
    page_router,
    refuse,
    render,
    reviewer,
    server_mode,
)
from ap_coder.web.files import XLSX, download
from ap_coder.web.identity import person
from ap_coder.web.pages import downloads
from ap_coder.web.pages.invoice_document import approved_pdf_download
from ap_coder.web.pages.invoice_drafts import changed_meanwhile

router = page_router()  # each plain handler: one connection a request

STATUS = {
    REVIEW: ("To review", "info", "inbox"),
    PARKED: ("Parked", "warn", "pause_circle"),
    PENDING: ("Second approval", "violet", "how_to_reg"),
    APPROVED: ("Approved", "ok", "task_alt"),
    REJECTED: ("Rejected", "err", "block"),
    FAILED: ("Unreadable", "err", "error"),
}


def hit_view(hit: search.Hit, exports: str) -> dict[str, Any]:
    """One search result as the template draws it (plain values: the template escapes them); ``exports``: the
    export page's name in the menu."""
    r = hit.row
    erp = hit.source == "ERP"
    if erp:
        pill = ("In the ERP register", "gray", "database")
        where = f"Found in the ERP's invoice register (imported on the {exports} page), not in AP Coder."
        status = ""
    else:
        status = r["status"]
        pill = STATUS.get(status, (status, "gray", "help"))
        where = search.where(r)
    show_due = r.get("due_date") and status not in (REJECTED, FAILED) and (r.get("grand_total") or 0) > 0
    return {
        "id": r.get("id"),
        "erp": erp,
        "status": status,
        "vendor": r.get("vendor_name") or "",
        "number": r.get("invoice_number") or "—",
        "date": r.get("invoice_date") or "no date",
        "due": r.get("due_date") if show_due else "",
        "total": r.get("grand_total") or 0,
        "currency": r.get("currency") or "",
        "pill": pill,
        "where": where,
    }


def _owner(request: Request) -> str:
    """Whose saved layouts a person changes: on the server, their own (the shared ones are an Admin's, D-109); on a
    laptop, and for an Admin, the shared ones ("")."""
    me = person()
    if not server_mode(request) or me is None or is_admin(request):
        return ""
    return f"user:{me.user_id}"


def _query(request: Request) -> directory.Query:
    """The directory's query: the page's own, else (nothing asked) the default saved layout."""
    params = request.query_params
    if not set(params) - {"flash"}:  # (the page after an action: only its message)
        preset = directory.default_preset(get_store(request), _owner(request))
        if preset:
            from urllib.parse import parse_qsl

            return directory.Query.from_params(parse_qsl(preset["query"]))
    return directory.Query.from_params(params)


def row_view(row: dict[str, Any], columns: list[str]) -> dict[str, Any]:
    """One invoice of the directory as the template draws it (plain values: the template escapes them)."""
    status = row["status"]
    return {
        "id": row["id"],
        "status": status,
        "pill": STATUS.get(status, (status, "gray", "help")),
        "cells": {key: directory.cell(row, key) for key in columns},
        "currency": row.get("currency") or "",
    }


def _by_rule(store: Any, query: directory.Query) -> dict[str, str]:
    """The fixed coding rule the directory is filtered by, said as the filter is: {text: which lines, other and
    other_url: the link to the rule's other lines, when it has some}; {} when it is filtered by none. A rule's
    number outlives what the rule says (B-2293): the lines that say what it says now, or (``query.rule_was``) the
    ones it coded before it was changed. A rule removed since is named as it last was, with every line of its
    number."""
    if not query.rule:
        return {}
    found = store.coding_rule(query.rule)
    if found is None:
        last = store.coding_rule_history(query.rule, limit=1)
        was = (last[0].before or last[0].after) if last else None
        return {"text": f"‘{was.label}’ (removed since)" if was else f"number {query.rule}"}
    before = store.rule_use(before=True).get(found.id)
    if query.rule_was:
        return {"text": f"‘{found.label}’ before it was changed, when it said something else",
                "other": "The lines it coded as it is now",
                "other_url": query.query_string(rule_was=False, page=1)}  # fmt: skip
    if not before:
        return {"text": f"‘{found.label}’"}
    return {"text": f"‘{found.label}’ as it is now",
            "other": f"The {ui.plural(before[0], 'line')} it coded before it was changed",
            "other_url": query.query_string(rule_was=True, page=1)}  # fmt: skip


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request) -> HTMLResponse:
    store = get_store(request)
    query = _query(request)
    result = directory.run(store, query)
    chosen = [directory.COLUMNS[k] for k in query.columns]
    others = [c for k, c in directory.COLUMNS.items() if k not in query.columns]
    return render(
        request,
        "search.html",
        "search",
        query=query,
        result=result,
        columns=chosen,
        others=others,
        rows=[row_view(r, query.columns) for r in result.rows],
        erp=[hit_view(h, page_meta(store, "exports").title) for h in result.erp],
        statuses=STATUS,
        presets=directory.shown_presets(store, _owner(request)),
        default_preset=(directory.default_preset(store, _owner(request)) or {}).get("name", ""),
        here=query.query_string(),
        filtered=bool(query.filters or query.q or query.rule),
        by_rule=_by_rule(store, query),
        kinds={"money": directory.MONEY, "date": directory.DATE, "number": directory.NUMBER},
        all_columns=directory.COLUMNS,
        default_columns=list(directory.DEFAULT_COLUMNS),
        export_limit=directory.EXPORT_LIMIT,
        erp_step=directory.ERP_SHOWN,
    )


def _export_rows(store: Any, query: directory.Query, step: Any = None
                 ) -> tuple[list[tuple[str, str]], Iterator[dict[str, Any]]]:  # fmt: skip
    """(the columns shown, the filtered rows' cells as they come: read a part at a time while the file is written)."""
    columns = [(k, directory.COLUMNS[k].label) for k in query.columns]

    def rows() -> Iterator[dict[str, Any]]:
        for r in directory.export_rows(store, query, step):
            row = {k: directory.cell(r, k) for k, _ in columns}
            if row.get("status") in STATUS:  # the status in plain words, as the page says it (B-1186)
                row["status"] = STATUS[row["status"]][0]
            yield row

    return columns, rows()


def export_params(request: Request) -> tuple[dict[str, Any], str]:
    """What an export of the filtered rows is of (the page's query, or the person's default layout) and its file's
    name: on the company server it is made by the background process from these (D-169)."""
    suffix = "xlsx" if request.url.path.endswith(".xlsx") else "csv"
    return {"query": _query(request).query_string(page=1)}, f"invoice_directory.{suffix}"


def _query_of(params: dict[str, Any]) -> directory.Query:
    from urllib.parse import parse_qsl

    return directory.Query.from_params(parse_qsl(params["query"]))


def _rows_step(step: Any) -> Any:
    return lambda done, total: step(done, total, f"{done:,} of {ui.plural(total, 'invoice')} written")


def write_csv(store: Any, params: dict[str, Any], out: BinaryIO, step: Any) -> None:
    """The filtered rows (all pages, up to 50,000), with the columns shown, as CSV (UTF-8 with BOM) to ``out``."""
    import csv
    import io

    from ap_coder.erp.exports import csv_amount

    columns, rows = _export_rows(store, _query_of(params), _rows_step(step))
    text = io.TextIOWrapper(out, encoding="utf-8-sig", newline="")
    writer = csv.writer(text)
    writer.writerow([label for _, label in columns])
    for r in rows:
        writer.writerow(csv_row([csv_amount(r.get(k)) if directory.COLUMNS[k].kind == directory.MONEY else r.get(k)
                                 if r.get(k) is not None else "" for k, _ in columns]))  # fmt: skip
    text.flush()
    text.detach()  # (``out`` stays open: its owner closes it)


def write_xlsx(store: Any, params: dict[str, Any], out: BinaryIO, step: Any) -> None:
    """The filtered rows (all pages, up to 50,000), with the columns shown, as an Excel workbook to ``out``."""
    from ap_coder.erp.exports import sheet_workbook

    columns, rows = _export_rows(store, _query_of(params), _rows_step(step))
    sheet_workbook(out, "Invoices", columns, rows)  # each row written as it comes, not the whole sheet held (D-157)


def _made_now(write: Any, media: str) -> Any:
    def made(request: Request) -> Response:
        params, name = export_params(request)
        return download(downloads.written(write, get_store(request), params), name, media)

    return made


@router.get("/search/export.csv")
async def export_csv(request: Request) -> Response:
    """The filtered rows (all pages, up to 50,000), with the columns shown, as CSV: on the company server made by its
    background process (``downloads``, D-169)."""
    return await downloads.answer(request, "/search/export.csv", _made_now(write_csv, "text/csv"))


@router.get("/search/export.xlsx")
async def export_xlsx(request: Request) -> Response:
    """The filtered rows (all pages, up to 50,000), with the columns shown, as an Excel workbook: on the company
    server made by its background process (``downloads``, D-169)."""
    return await downloads.answer(request, "/search/export.xlsx", _made_now(write_xlsx, XLSX))


@router.post("/search/presets")
def save_preset(
    request: Request, name: str = Form(""), query: str = Form(""), make_default: str = Form("")
) -> JSONResponse:
    """Save the layout shown (its columns, filters and sort) by name."""
    store = get_store(request)
    try:
        kept = directory.save_preset(store, name, query, make_default=bool(make_default), owner=_owner(request))
    except ValueError as exc:
        return refuse(str(exc))
    store.log_event("directory_preset_saved", None, reviewer(), {"name": kept})
    preset = next(p for p in directory.presets(store, _owner(request)) if p["name"] == kept)
    return done(request, local_url(f"/search?{preset['query']}"), f"Layout “{kept}” saved.")


@router.post("/search/presets/default")
def default_preset(request: Request, name: str = Form("")) -> JSONResponse:
    """The saved layout the directory opens with ("" for the standard one)."""
    store = get_store(request)
    if not directory.set_default(store, name, _owner(request)):
        return refuse("That layout is not saved any more.", 404)
    text = f"The directory now opens with “{name}”." if name else "The directory now opens with the standard layout."
    return done(request, "/search", text)


@router.post("/search/presets/delete")
def delete_preset(request: Request, name: str = Form("")) -> JSONResponse:
    store = get_store(request)
    if not directory.delete_preset(store, name, _owner(request)):
        if _owner(request) and any(p["name"] == name for p in directory.presets(store)):
            return refuse("That layout is shared with everyone: someone who may change settings deletes it.", 403)
        return refuse("That layout is not saved any more.", 404)
    store.log_event("directory_preset_deleted", None, reviewer(), {"name": name})
    return done(request, "/search", f"Layout “{name}” deleted.")


@router.get("/search/{invoice_id:int}/approved.pdf")
def approved_pdf(request: Request, invoice_id: int) -> Response:
    """The approved invoice with its APPROVED stamp and coding page (never before the second approval)."""
    store = get_store(request)
    inv = store.get_invoice(invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="That invoice is not in AP Coder.")
    return approved_pdf_download(store, inv)


@router.post("/search/{invoice_id:int}/unpark")
def bring_back(request: Request, invoice_id: int) -> JSONResponse:
    """A parked invoice back to the review queue, and open it."""
    store = get_store(request)
    inv = store.get_invoice(invoice_id)
    if inv is None:
        return refuse("That invoice is not in AP Coder.", 404)
    try:
        store.unpark_invoice(invoice_id, reviewer())
    except ValueError:
        if (store.get_invoice(invoice_id) or {}).get("status") != REVIEW:  # rejected, approved, deleted meanwhile
            return changed_meanwhile(request, invoice_id)
        # else someone else brought it back meanwhile: it is opened all the same
    return done(request, f"/review/{invoice_id}", "Back in the review queue.")
