"""Vendor statements: reconcile a vendor's statement of account with the invoices AP Coder holds.

The statement is uploaded (``POST /statements/upload``, or picked from the emails triage set aside:
``POST /statements/emailed/<entry>/<n>``) and waits an hour (``files.keep_upload``: never kept with the invoices), then
``GET /statements?vendor=&file=&col_<field>=`` shows its columns and the reconciliation, the email asking the vendor
for what is missing (``&lang=``) and ``GET /statements/reconciliation.xlsx`` (same address) downloads it as a
workbook to read, ``reconciliation.csv`` as ``statements.to_csv``. ``&open_items=1``: the statement lists only unpaid
invoices, ticked on the upload and kept in each address after it (D-242).
"""

from __future__ import annotations

import io
from collections.abc import Collection
from typing import Any
from urllib.parse import urlencode

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ap_coder.coding import vendor_mail
from ap_coder.core.store import Store
from ap_coder.erp import jde_keying, jde_settings
from ap_coder.erp import statements as stm
from ap_coder.erp.exports import table_workbook
from ap_coder.erp.import_specs import STATEMENTS
from ap_coder.intake import inbox
from ap_coder.web.core import done, get_store, invoice_dir, money, page_router, refuse, render, reviewer
from ap_coder.web.files import (
    _MAX_BYTES,
    STATEMENT_TAKES,
    TOO_BIG,
    XLSX,
    SheetError,
    download,
    keep_upload,
    picked_columns,
    read_sheet,
    read_upload,
    receive_sheet,
    spec_sheet,
    unpicked,
)

router = page_router()  # each plain handler: one connection a request

TONES = {
    stm.MATCHED: ("ok", "check"),
    stm.DIFFERS: ("err", "error"),
    stm.NOT_RECEIVED: ("warn", "mail"),
    stm.NOT_ON_STATEMENT: ("info", "help"),
    stm.PAYMENT: ("gray", "payments"),
}
TILED = (stm.MATCHED, stm.DIFFERS, stm.NOT_RECEIVED, stm.NOT_ON_STATEMENT)  # what a comparison counts (its tiles)


def ap_status(line: stm.Line, invoices: dict[int, dict[str, Any]], keying: Collection[int] = ()) -> str:
    """Where AP has a statement line's invoice; ``keying``: the batches that are keying sheets
    (``jde_keying.keying_batches``), typed into JD Edwards by hand."""
    if not line.invoice_id:
        return ""
    inv = invoices.get(line.invoice_id) or {}
    if inv.get("export_batch") in keying:
        return f"On keying sheet {inv['export_batch']}"
    if inv.get("export_batch"):
        return f"Exported (batch {inv['export_batch']})"
    return {"approved": "Approved", "review": "In review", "pending_approval": "Second approval"}.get(
        line.ap_status, line.ap_status
    )


def mapping_ready(chosen: dict[str, str]) -> bool:
    """The invoice number column and an amount, credit or balance column are needed (``import_specs.STATEMENTS``)."""
    return not unpicked(STATEMENTS, chosen)


def reconciliation(
    store: Store, vendor: str, records: list[dict[str, Any]], chosen: dict[str, str], open_items: bool = False
) -> Any:
    """The statement compared with the vendor's invoices in AP Coder, then with its vouchers loaded from JD Edwards:
    filed under its name, or under its supplier number (AN8: Settings → JD Edwards first, then the vendor master),
    whatever name JD Edwards has (B-2605); the number compared without its leading zeros, "0886135" being 886135
    (B-2614, as the batch's duplicate check: B-2487)."""
    an8 = str(jde_settings.load(store).an8_overrides.get(vendor) or store.vendor_ids().get(vendor) or "").strip()
    an8 = an8.lstrip("0")
    register = [row for row in store.erp_register(stm.statement_numbers(records, chosen))
                if row["vendor_key"] == vendor
                or (an8 and str(row.get("an8") or "").strip().lstrip("0") == an8)]  # fmt: skip
    found_in = stm.IN_JDE if jde_settings.in_use(store) else stm.IN_ERP
    return stm.reconcile(records, chosen, store.vendor_invoices(vendor), open_items, register, found_in)


@router.get("/statements", response_class=HTMLResponse)
def statements_page(
    request: Request,
    vendor: str = "",
    file: str = "",
    sheet: str = "",
    lang: str = vendor_mail.ENGLISH,
    open_items: str = "",
) -> HTMLResponse:
    store = get_store(request)
    vendors = sorted(store.vendor_summaries(), key=lambda v: v["vendor_name"] or "")
    names = {v["vendor_key"]: v["vendor_name"] for v in vendors}
    vendor = vendor if vendor in names else (next(iter(names)) if names else "")
    context: dict[str, Any] = {"names": names, "vendor": vendor, "s": None, "error": "", "rec": None,
                               "emailed": inbox.statements(store, invoice_dir(store)), "spec": STATEMENTS,
                               "open_items": bool(open_items)}  # fmt: skip
    if file and names:
        try:
            upload, df, sheets = read_upload(file, sheet or None, [STATEMENTS])
        except SheetError as exc:
            context["error"] = str(exc)
        else:
            context["s"] = spec_sheet(file, upload, df, sheets, sheet, STATEMENTS, request.query_params)
            context["s"]["look"] |= {"done": "compared", "go": "reconcile"}
            chosen = {f["key"]: f["value"] for f in context["s"]["fields"] if f["value"]}
            if not df.empty and not mapping_ready(chosen):  # (no rows: the file as shown says so, spec_sheet)
                context["error"] = "Pick the invoice number column and an amount or balance column."
            elif not df.empty:
                rec = reconciliation(store, vendor, df.to_dict("records"), chosen, bool(open_items))
                by_id = {i["id"]: i for i in store.vendor_invoices(vendor)}
                keying = jde_keying.keying_batches(store)
                lang = lang if lang in vendor_mail.LANGUAGES else vendor_mail.ENGLISH
                mail = vendor_mail.statement_request(rec.lines, lang, reviewer())
                params = [(k, v) for k, v in request.query_params.multi_items() if k != "lang"]
                counts = ", ".join(f"{rec.count(status):,} {stm.LABELS[status].lower()}" for status in TILED)
                context["s"]["look"] |= {"go": "reconcile again", "compared": "compared with AP Coder."}
                erp = ("the vouchers loaded from JD Edwards" if jde_settings.in_use(store)
                       else "the ERP's invoice register") if store.erp_register_count() else ""  # fmt: skip
                context["erp"] = ("JD Edwards" if jde_settings.in_use(store) else "the ERP") if erp else ""
                context["compared"] = (f"Compared with {names[vendor]}'s invoices in AP Coder"
                                       f"{f' and {erp}' if erp else ''}: {counts}.")  # fmt: skip
                context.update(
                    rec=rec,
                    tiles=[
                        ("Matched", rec.count(stm.MATCHED), money(rec.total(stm.MATCHED))),
                        ("Amount differs", rec.count(stm.DIFFERS), "same number, different amount"),
                        (
                            "Not received",
                            rec.count(stm.NOT_RECEIVED),
                            f"{money(rec.total(stm.NOT_RECEIVED))} to request",
                        ),
                        (
                            "Not on statement",
                            rec.count(stm.NOT_ON_STATEMENT),
                            "period unknown"
                            if rec.period_unknown or rec.dates_unread
                            else "in AP Coder for the period",
                        ),
                    ],
                    lines=[
                        {
                            "line": li,
                            "tone": TONES[li.status],
                            "label": stm.LABELS[li.status],
                            "where": ap_status(li, by_id, keying) or li.note,
                        }
                        for li in rec.lines
                    ],
                    mail=mail,
                    mailto=mail.mailto() if mail else "",
                    lang=lang,
                    languages=vendor_mail.LANGUAGES,
                    query=urlencode(params),
                )
    return render(request, "statements.html", "statements", **context)


@router.post("/statements/upload")
async def statements_upload(
    request: Request,
    vendor: str = Form(""),
    open_items: str = Form(""),
    file: UploadFile = File(...),  # noqa: B008
) -> JSONResponse:
    """Keep the statement for the page (an hour, ``files.keep_upload``) and show its reconciliation."""
    token, problem = await receive_sheet(file, banks=STATEMENT_TAKES)  # (no file of JD Edwards' data)
    if problem:
        return refuse(problem)
    ticked = {"open_items": "1"} if open_items else {}
    return done(request, "/statements?" + urlencode({"vendor": vendor, "file": token, **ticked}))


@router.post("/statements/emailed/{entry_id}/{n}")
def statements_emailed(
    request: Request, entry_id: str, n: int, vendor: str = Form(""), open_items: str = Form("")
) -> JSONResponse:
    """Reconcile a statement spreadsheet that arrived by email (triage put it in ``statements/``)."""
    path = inbox.file_of(invoice_dir(get_store(request)), entry_id, n)
    if path is None:
        return refuse("That statement is no longer in the invoices folder.")
    with path.open("rb") as fh:  # an email's attachment: capped like an upload before anything reads it (W2-01)
        content = fh.read(_MAX_BYTES + 1)
    if len(content) > _MAX_BYTES:
        return refuse(TOO_BIG)
    try:
        read_sheet(path.name, content)
    except SheetError as exc:
        return refuse(str(exc))
    ticked = {"open_items": "1"} if open_items else {}
    return done(
        request, "/statements?" + urlencode({"vendor": vendor, "file": keep_upload(path.name, content), **ticked})
    )


def _reconciled(request: Request, vendor: str, file: str, sheet: str, open_items: str) -> stm.Reconciliation:
    """The reconciliation the page shows, for its downloads."""
    store = get_store(request)
    try:
        _upload, df, _sheets = read_upload(file, sheet or None, [STATEMENTS])
    except SheetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    columns = list(df.columns)
    chosen = picked_columns(request.query_params, stm.COLUMN_ALIASES, columns, stm.map_columns(columns))
    if not mapping_ready(chosen):
        raise HTTPException(status_code=400, detail="Pick the invoice number column and an amount or balance column.")
    return reconciliation(store, vendor, df.to_dict("records"), chosen, bool(open_items))


@router.get("/statements/reconciliation.csv")
def reconciliation_csv(
    request: Request, vendor: str = "", file: str = "", sheet: str = "", open_items: str = ""
) -> Response:
    rec = _reconciled(request, vendor, file, sheet, open_items)
    return download(stm.to_csv(rec), "statement_reconciliation.csv", "text/csv")


@router.get("/statements/reconciliation.xlsx")
def reconciliation_xlsx(
    request: Request, vendor: str = "", file: str = "", sheet: str = "", open_items: str = ""
) -> Response:
    """The reconciliation as an Excel workbook, to read: invoice numbers stay text (B-2633)."""
    out = io.BytesIO()
    rec = _reconciled(request, vendor, file, sheet, open_items)
    table_workbook(out, "Statement reconciliation", stm.HEADER, stm.table(rec), stm.CODES, stm.AMOUNTS)
    return download(out.getvalue(), "statement_reconciliation.xlsx", XLSX)
