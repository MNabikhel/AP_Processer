"""Exports: approved invoices go to the ERP in batches; each invoice is exported once, plus the
duplicate payment audit.

* JD Edwards through the API (D-104, step 2 on): ``POST /exports/batches/<n>/jde-api/dry-run`` (a Clerk: what would
  post, checked here and by JDE's proof mode), ``.../jde-api/post`` (an Approver or Admin: the go-ahead) and
  ``POST /exports/jde-api/retry`` (the queue), each a background job; the batch's vouchers and their results are on
  the batch's panel (``jde_post.status_rows``).
* ``GET /exports``: the ready list (``?fmt=`` picks the format; JD Edwards E1 checks every invoice first), the batch
  just made (``?made=<batch>``; ``&get=1``: downloaded as the page opens, ``downloads_at_once``), the custom CSV
  layout, the ERP's invoice register, past batches (``?batch=&bfmt=`` picks one to download again, stamp or undo) and
  the duplicate audit (``?audit=1``); in the Simple screens the other formats and these tools are folded.
* Downloads (GET; a batch's JD Edwards ZIP by POST, D-135): ``/exports/batches/<n>/download?fmt=``,
  ``/exports/batches/<n>/approved-pdfs.zip``, ``/exports/duplicates.csv``, ``/exports/jde/dry-run.txt`` (what a JD
  Edwards batch of the ready invoices would load). The files are the ones ``exports.build`` / ``jde.build_zip`` /
  ``stamp.batch_zip`` / ``dupaudit.to_csv`` / ``jde.dry_run_text`` make.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any, BinaryIO

import pandas as pd
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ap_coder.coding import companies, vendors
from ap_coder.core import import_lock, ui
from ap_coder.core.reference_data import short_name
from ap_coder.core.store import Store
from ap_coder.core.store.invoices import TAX_ID_NOTE
from ap_coder.erp import (
    dupaudit,
    export_layout,
    exports,
    import_specs,
    jde,
    jde_ais,
    jde_keying,
    jde_post,
    jde_settings,
    jde_tax_areas,
    jde_voucher,
    jde_zfiles,
    reading_report,
    registers,
    stamp,
)
from ap_coder.erp.import_specs import ERP_REGISTER, VOUCHERS
from ap_coder.ops import jde_dates
from ap_coder.ops.jde_loads import (
    MergedInPart,
    changed_said,
    jde_vouchers,
    kept_dates,
    load_vouchers,
    merge_vouchers,
    named_vouchers,
    previewed,
)
from ap_coder.web import account_lines, errors
from ap_coder.web.core import (
    by_currency,
    current_store,
    done,
    flash_message,
    get_store,
    in_live_demo,
    jde_shown,
    jobs,
    message,
    one_connection,
    page_meta,
    page_router,
    posted_form,
    reference_or_none,
    refuse,
    render,
    run_heavy,
    simple_screens,
)
from ap_coder.web.core import reviewer as current_reviewer
from ap_coder.web.files import (
    NO_ROWS,
    PREVIEW_ROWS,
    SheetError,
    Upload,
    download,
    drop_upload,
    first_rows,
    jde_refusal,
    keep_upload,
    pick_refusal,
    picked_columns,
    read_sheet,
    read_upload,
    receive_sheet,
    spec_sheet,
)
from ap_coder.web.pages import downloads, time_saved

router = page_router()  # each plain handler: one connection a request

LAYOUT_SETTING = "export_layout"
SHORT_FORMATS = {
    "xlsx": "Excel workbook",
    "csv": "CSV, one row per GL line",
    "custom": "Custom CSV layout",
    jde_settings.FORMAT: "JD Edwards E1 (Z-tables)",
    jde_keying.FORMAT: "JD Edwards keying sheet",
}
AGAIN_FORMATS = {"custom": "Custom CSV", jde_settings.FORMAT: "JD Edwards E1 (ZIP)",
                 jde_keying.FORMAT: "JD Edwards keying sheet"}  # the others read as XLSX, CSV  # fmt: skip
# A batch goes again in its own format, or as the Excel workbook (people read it; no loader takes it): in any other
# its invoices could go into the ERP twice, a keying sheet typed by hand and its Z-files loaded too (B-2619).
READ_ONLY_FORMAT = "xlsx"
TWICE = (
    "Batch {batch} went out as {made}: it is downloaded again only as that, or as the Excel workbook to look at, "
    "so its invoices can't go into the ERP twice. To send them another way, undo the batch and make a new one."
)


def again_formats(batch: dict[str, Any] | None) -> list[str]:
    """The formats batch ``batch`` may be downloaded again in: its own, and the Excel workbook (B-2619)."""
    own = (batch or {}).get("format") or READ_ONLY_FORMAT
    return list(dict.fromkeys([own, READ_ONLY_FORMAT]))


# JD Edwards' formats: the Z-files to load and the sheet to type from. A batch made in one holds only invoices that
# passed the JD Edwards checks (the others stay in Ready to export, listed with why: B-2148).
JDE_FORMATS = (jde_settings.FORMAT, jde_keying.FORMAT)
FORMAT_SETTING = jde_settings.EXPORT_FORMAT  # the format of the last batch made: the page opens on it (Excel at first)


def shown_formats(store: Store, *keep: str) -> list[str]:
    """The export formats offered: JD Edwards E1 and its keying sheet only once its settings are shown (Settings →
    About; a laptop exports to Excel and CSV), or when ``keep`` names one (a JD Edwards batch made before, a link to
    it)."""
    shown = jde_shown(store)
    return [f for f in exports.FORMATS if f not in JDE_FORMATS or shown or f in keep]


def last_format(store: Store) -> str:
    """The format the page opens on: the last one a batch was made in (M4), else the Excel workbook."""
    fmt = store.get_setting(FORMAT_SETTING) or "xlsx"
    return fmt if fmt in shown_formats(store) else "xlsx"


def opening_format(store: Store) -> str:
    """The format the page opens on: in the Simple screens the keying sheet while JD Edwards is shown (the other
    formats are folded under "Other formats and tools"), else ``last_format``."""
    if simple_screens(store) and jde_keying.FORMAT in shown_formats(store):
        return jde_keying.FORMAT
    return last_format(store)


def downloads_at_once(store: Store, fmt: str) -> bool:
    """Whether Export downloads the new batch's file in the same click: in the Simple screens, any file but the JD
    Edwards ZIP (downloaded by its own button, which records it: D-134)."""
    return simple_screens(store) and fmt != jde_settings.FORMAT


def _batch_word(store: Store) -> str:
    """What a message calls a batch: an export in the live demo, as its page does (``exports.html``)."""
    return "Export" if in_live_demo(store) else "Batch"


BLANK_LAYOUT_ROWS = 3  # empty rows under the layout's columns, to add more
AUDIT_SHOWN = 100


# --- What the files are made of ------------------------------------------------------------------------------------


def gl_names(store: Store) -> dict[str, str]:
    reference = reference_or_none(store)
    if reference is None:
        return {}
    return {row["gl_code"]: short_name(row.get("description") or "") for row in reference.chart_of_accounts.rows}


def layout(store: Store) -> export_layout.Layout:
    return export_layout.Layout.from_json(store.get_setting(LAYOUT_SETTING))


def jde_left_out(store: Store, batch: int, files: bool = True) -> tuple[list[dict[str, Any]], dict[int, list[str]]]:
    """(the batch's invoices, {invoice: why it cannot go to JD Edwards}) with the current JD Edwards settings;
    ``files``: for the batch files (False: the keying sheet, ``jde.validate``).

    A batch made as JD Edwards, or as its keying sheet, passed the checks when it was made and keeps every invoice:
    checking it again would count its own vouchers, once in the ERP register, as duplicates of themselves (B-2149:
    a sheet's vouchers, typed and back in the voucher list, were each "already in the ERP"). A batch made in
    another format is checked now, as it never was for JD Edwards."""
    ids = store.batch_invoice_ids(batch)
    invoices = store.get_invoices(ids)
    known = store.export_batch(batch)
    if known and known["format"] in JDE_FORMATS:
        return invoices, {}
    prior = jde.prior_records(store, exclude_ids=ids, invoices=invoices)  # only what has their numbers (D-156)
    created = (known or {}).get("created_at") or ""  # its G/L date's day, the export day's (B-2490)
    left_out = jde.validate(invoices, jde_settings.load(store), store.vendor_ids(), prior,
                            on=dt.date.fromisoformat(created[:10]) if created else None, files=files)  # fmt: skip
    return invoices, left_out


def jde_file(store: Store, batch: int) -> tuple[bytes, str, str]:
    """The batch's JD Edwards ZIP, rebuilt from the approved data and the current JD Edwards settings. A JD Edwards
    batch holds the same vouchers every time (what the current settings would now refuse is listed in the README
    to check before loading); in another batch an invoice that does not pass the checks is left out."""
    invoices, left_out = jde_left_out(store, batch)
    # Vouchers JD Edwards has, or may have, through the API (D-104, D-105) are left out of the files: loaded again,
    # they would be twice. The README lists them (the unknown ones: check in JD Edwards before loading).
    left_out = {**left_out, **jde_post.left_out_of_files(store, batch)}
    settings, lookup = jde_settings.load(store), store.vendor_ids()
    known = store.export_batch(batch) or {}
    # A voucher match the keying sheet would hold is never written to the files either: its rows can't be keyed
    # (the API refuses it too, ``jde_post``)
    made = known.get("format") in JDE_FORMATS
    for inv_id, why in jde_keying.match_problems(store, invoices, settings, lookup, made=made).items():
        left_out[inv_id] = list(dict.fromkeys([*left_out.get(inv_id, []), *why]))
    created = known.get("created_at") or ""
    kept = [i for i in invoices if i["id"] not in left_out]
    return jde.build_zip(
        kept,
        settings,
        lookup,
        batch=batch,
        fx_rates=store.fx_rates(),
        on=dt.date.fromisoformat(created[:10]) if created else None,
        left_out=left_out,
        check_now=True,  # to_check: what the current settings would now refuse (B-21)
        left_invoices=[i for i in invoices if i["id"] in left_out],
        no_undo=jde_post.undo_problem(store, batch),
        site=jde_zfiles.batch_site(known, invoices),  # the keys the API sends too (D-182)
        po_matches=jde_keying.po_matches(store, kept, settings.charge_account) if settings.po_matched else None,
        prior=jde.batch_prior(store, kept),  # (what its invoices' approvals went over: B-2925)
        exports=page_meta(store, "exports").title,  # (where the undo is, as the menu names it)
    )


def jde_check(store: Store, invoice_ids: list[int],
              files: bool = True) -> tuple[list[int], dict[int, list[str]], list[str]]:  # fmt: skip
    """(invoices that can go out, {invoice: why not}, settings problems that stop everything). ``files``: for the
    Z-files; not so for the keying sheet, which a setting only the files need (the user ID, the batch prefix) does
    not stop."""
    settings = jde_settings.load(store)
    blocking = jde_settings.settings_problems(settings) if files else []
    invoices = store.get_invoices(invoice_ids)
    problems = jde_problems(store, invoices, settings, files)
    ok = [] if blocking else [i["id"] for i in invoices if i["id"] not in problems]
    return ok, problems, blocking


def jde_problems(store: Store, invoices: list[dict[str, Any]], settings: jde_settings.JdeSettings,
                 files: bool) -> dict[int, list[str]]:  # fmt: skip
    """{invoice: why it can't go to JD Edwards} of approved ``invoices`` (``jde.validate``'s), with the PO-matched
    vouchers held for their voucher match (``jde_keying.match_problems``: the keying sheet's own hold, a kept match JD
    Edwards no longer offers), for the batch files and the keying sheet alike: what a new batch, Ready to export and
    the dry run all check (B-3044)."""
    lookup = store.vendor_ids()
    problems = jde.validate(invoices, settings, lookup, jde.prior_records(store, invoices=invoices), files=files)
    for inv_id, why in jde_keying.match_problems(store, invoices, settings, lookup).items():
        problems.setdefault(inv_id, []).extend(why)
    return problems


def keying_file(store: Store, batch: int) -> tuple[bytes, str, str]:
    """The batch's JD Edwards keying sheet, from the approved data and the current JD Edwards settings: every invoice
    of the batch is on it, one the checks hold back (a batch made in another format, or settings changed since), or
    that JD Edwards has (or may have) through the API, on its "Not ready" sheet with why."""
    invoices, left_out = jde_left_out(store, batch, files=False)
    left_out = {**left_out, **jde_post.left_out_of_files(store, batch)}
    created = (store.export_batch(batch) or {}).get("created_at") or ""
    js = jde_settings.load(store)
    return jde_keying.build(invoices, js, store.vendor_ids(), batch=batch,
                            gl_names=gl_names(store),
                            on=dt.date.fromisoformat(created[:10]) if created else None, left_out=left_out,
                            fx_rates=store.fx_rates(), warned=tax_id_warnings(store, invoices),
                            bank_accounts={a["code"]: a for a in store.bank_accounts(active_only=True)},
                            po_matches=jde_keying.po_matches(store, invoices, js.charge_account),
                            offered=jde_tax_areas.offered_by(store))  # fmt: skip


def tax_id_warnings(store: Store, invoices: list[dict[str, Any]]) -> dict[int, list[str]]:
    """{invoice: the keying sheet's warning} for the vouchers whose tax ID differs from the supplier list's and that
    no second person approved (one person on a laptop, where the approval asked for the reason: D-219). Where people
    sign in such a voucher waits for its second approval, so it comes here confirmed."""
    return {inv["id"]: [f"{TAX_ID_NOTE}."] for inv in invoices
            if not inv.get("second_reviewer") and store.tax_id_differs(inv.get("final_output") or {})}  # fmt: skip


def batch_file(store: Store, batch: int, fmt: str) -> tuple[bytes, str, str]:
    """(bytes, file name, content type) of export batch ``batch`` in format ``fmt``."""
    if fmt == jde_settings.FORMAT:
        return jde_file(store, batch)
    if fmt == jde_keying.FORMAT:
        return keying_file(store, batch)
    invoices = store.get_invoices(store.batch_invoice_ids(batch))
    return exports.build(fmt, invoices, gl_names(store), batch, store.vendor_ids(), layout=layout(store),
                         tax_treatments=store.tax_treatments(), bank_accounts=bank_accounts(store),
                         joined=account_lines.in_use(reference_or_none(store)),
                         supplier_first=store.due_from_supplier(), to_read=in_live_demo(store))  # fmt: skip


# What the list of the invoices here the register already holds says of each bill's finding
ENTERED_SAID = {"DUPLICATE_IN_ERP": ("Possible duplicate payment", "err"),
                "DUPLICATE_OTHER_COMPANY": ("Under another company", "warn")}  # fmt: skip


def entered_view(store: Store, asked: bool) -> dict[str, Any]:
    """The invoices here the register already holds (``vendors.entered_in_erp``), worked out only when ``asked``
    (/exports?in_erp=1), as the register's card shows them; ``entered`` None when not asked."""
    entered, count = vendors.entered_in_erp(store) if asked else (None, 0)
    return {"entered": entered, "entered_count": count, "entered_codes": ENTERED_SAID,
            "status_pills": ui.STATUS_PILLS}  # fmt: skip


def register_name(store: Store) -> str:
    """The list's one name, as JD Edwards files' card 5 names it (another system's: "your ERP")."""
    return "Invoices already in " + register_erp(store)


def register_erp(store: Store) -> str:
    """The ERP the list comes from, as the page names it wherever it says the list (B-2473)."""
    return "JD Edwards" if jde_shown(store) else "your ERP"


def bank_accounts(store: Store) -> dict[str, dict[str, Any]]:
    """Our bank accounts by code: the Pay from columns of the exports (D-66)."""
    return {a["code"]: a for a in store.bank_accounts()}


READY_FORMAT = "ready-2"  # ``ready_problems``' rows as kept for every process; another when what is kept changes


def ready_problems(store: Store, invoice_ids: list[int], files: bool = True) -> list[dict[str, Any]]:
    """The invoices ready to export (``invoice_ids``) that cannot go to JD Edwards (``files``: in its batch files,
    else on its keying sheet), as the page lists them
    (``problem_rows``): ``jde_check``'s, worked out once for every process (D-169) and kept until an invoice, the
    vendor master, the ERP register, JD Edwards' settings or companies, the tax-rate file (the amount sent gross reads
    it, B-2074), the purchase orders loaded (a PO-matched voucher's match) or the day change (0.6 s at 300,000
    invoices with 1,100 ready, at every visit before: D-206). Making a batch checks its invoices again
    (``_create_batch``). Shared: read it, don't change it."""
    # (checked by the very settings it is kept for, not read again: B-2075), with JD Edwards' companies as a batch
    # made reads them (each one's currency, B-2697), and the supplier master's marks as a batch reads them too
    # (``jde_settings.with_suppliers``: the companies of the group, each supplier's offset class, B-3160)
    text, table = store.get_setting(jde_settings.SETTING_KEY), store.get_setting(companies.COMPANIES_SETTING)
    areas = store.get_setting(jde_settings.TAX_AREAS_SETTING)  # (what each tax area holds: D-367)
    settings = jde_settings.with_suppliers(jde_settings.from_texts(text, table, areas), store)
    marks = (sorted(settings.group_suppliers.items()), sorted(settings.gl_offsets.items()))

    def work() -> list[dict[str, Any]]:
        invoices = store.get_invoices(invoice_ids)
        problems = jde_problems(store, invoices, settings, files)
        return problem_rows(store, problems, invoices)

    asked = (invoice_ids, text, table, areas, dt.date.today().isoformat(), store.rates_stamp(), files, marks)
    return store.shared_answer("jde_ready", work, version=READY_FORMAT,
                               changes=("register", "vendors", "purchase_orders"), asked=asked)  # fmt: skip


def problem_rows(store: Store, problems: dict[int, list[str]],
                 invoices: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """The page's rows of ``problems`` ({invoice: why it cannot go}), with each invoice's vendor and number (of
    ``invoices``, when they were read already)."""
    found = {i["id"]: i for i in (store.get_invoices(list(problems)) if invoices is None else invoices)}
    rows = []
    for inv_id, reasons in problems.items():
        inv = found.get(inv_id) or {}
        rows.append(
            {
                "id": inv_id,
                "vendor": inv.get("vendor_name") or "",
                "number": inv.get("invoice_number") or "",
                "reasons": list(reasons),
                "an8": any(jde_voucher.an8_problem(r) for r in reasons),  # linked to Settings → JD Edwards E1
            }
        )
    return rows


def batch_total(b: dict[str, Any], totals: dict[int, dict[str, float]], exported: dict[int, dict[str, float]]) -> list:
    """[(amount, currency)] a batch held: undone batches from the audit trail; always per currency."""
    amounts = totals.get(b["id"]) or exported.get(b["id"]) or {}
    return sorted(amounts.items())


def layout_preview(store: Store, new: export_layout.Layout, ready: list[dict[str, Any]] | None = None) -> str:
    """The first lines of a custom CSV in layout ``new``, from invoices ready to export (``ready``, when the page has
    read them already), else batch 1's."""
    ready = store.unexported_approved() if ready is None else ready
    sample = ready[:3] or [{"id": i} for i in store.batch_invoice_ids(1)[:3]]
    invoices = store.get_invoices([i["id"] for i in sample])
    rows = exports.custom_rows(invoices, gl_names(store), "", store.vendor_ids(), store.tax_treatments(),
                               bank_accounts(store), store.due_from_supplier())  # fmt: skip
    if not rows or not new.columns:
        return ""
    return export_layout.build(rows[:6], new).decode("utf-8-sig")


def layout_from_form(form: Any) -> tuple[export_layout.Layout, list[str], list[str]]:
    """(the layout the form describes, incomplete rows, warnings). A row needs both a header and a value."""
    headers, fields, texts = form.getlist("header"), form.getlist("field"), form.getlist("text")
    columns, incomplete = [], []
    for n, header in enumerate(headers, 1):
        header = str(header).strip()
        field = str(fields[n - 1] if n - 1 < len(fields) else "").strip()
        text = str(texts[n - 1] if n - 1 < len(texts) else "").strip()
        if field and field not in export_layout.FIELDS and field != export_layout.FIXED:
            field = ""
        if header and field:
            columns.append(export_layout.Column(header, field, text))
        elif header or field:
            incomplete.append(f"row {n} ({header or export_layout.FIELDS.get(field, field)})")
    date_format = str(form.get("date_format") or "")
    delimiter = str(form.get("delimiter") or "")
    date_format = date_format if date_format in export_layout.DATE_FORMATS else next(iter(export_layout.DATE_FORMATS))
    delimiter = delimiter if delimiter in export_layout.DELIMITERS else ","
    comma = bool(form.get("decimal_comma"))
    new = export_layout.Layout(columns, date_format, delimiter, comma, bool(form.get("header_row")),
                               bool(form.get("byte_order_mark")))  # fmt: skip
    warnings = []
    if incomplete:
        warnings.append(f"Not in the layout until it has both a Header and a Value: {', '.join(incomplete)}.")
    if comma and delimiter == ",":
        warnings.append("With a decimal comma, use a semicolon or tab as the separator.")
    return new, incomplete, warnings


# --- The page ----------------------------------------------------------------------------------------------------


@router.get("/exports", response_class=HTMLResponse)
@one_connection
def exports_page(
    request: Request,
    fmt: str = "",
    made: int = 0,
    batch: int = 0,
    bfmt: str = "",
    audit: int = 0,
    in_erp: int = 0,
    register: str = "",
    sheet: str = "",
    get: int = 0,
) -> HTMLResponse:
    store = get_store(request)
    opening = opening_format(store)
    fmt = fmt if fmt in exports.FORMATS else opening
    ready = store.unexported_approved()
    batches = store.export_batches()
    live = [b for b in batches if not b["undone_at"]]

    # Ready to export: with JD Edwards (its files or its keying sheet), the invoices that cannot go are shown, not
    # ticked.
    problems: list[dict[str, Any]] = []
    blocking: list[str] = []
    if fmt in JDE_FORMATS and ready:
        problems = ready_problems(store, [r["id"] for r in ready], files=fmt == jde_settings.FORMAT)
        blocking = jde_settings.settings_problems(jde_settings.load(store)) if fmt == jde_settings.FORMAT else []
    held = {p["id"] for p in problems}
    rows = [{**r, "blocked": r["id"] in held or bool(blocking)} for r in ready]

    # The batch just made, ready to download
    just = next((b for b in live if b["id"] == made), None)

    # Past batches: the one picked to download again, stamp or undo
    chosen = next((b for b in live if b["id"] == batch), live[0] if live else None)
    offered = again_formats(chosen)
    again_fmt = bfmt if bfmt in offered else offered[0]
    if again_fmt not in exports.FORMATS:
        again_fmt = "xlsx"
    left_out = (0, 0)
    if chosen and again_fmt in JDE_FORMATS:
        invoices, missing = jde_left_out(store, chosen["id"])
        left_out = (len(missing), len(invoices))
    totals = store.batch_totals()
    # What an undone batch held, from the audit trail (0.5 s at 100,000 invoices): read only when one is shown (D-166).
    exported = store.exported_totals() if any(not totals.get(b["id"]) for b in batches) else {}

    # JD Edwards through the API (D-104): the chosen batch's vouchers and the queue
    jde_api = api_context(store, chosen)

    # The custom layout
    current = layout(store)
    layout_rows = [{"header": c.header, "field": c.field, "text": c.text} for c in current.columns]
    layout_rows += [{"header": "", "field": "", "text": ""}] * BLANK_LAYOUT_ROWS

    # The ERP register: an uploaded list waiting for its columns
    reg, reg_error = _register_view(store, register, sheet) if register else (None, "")

    # The duplicate payment audit, when asked for
    pairs = dupaudit.find(store) if audit else None
    return render(
        request,
        "exports.html",
        "exports",
        ready=rows,
        ready_total=by_currency(ready),
        live=live,
        time_saved=time_saved.shown(request),
        own_approved=time_saved.shown(request) and reading_report.own_approved(store),
        batches=[
            {
                **b,
                "amounts": batch_total(b, totals, exported),
                "format_label": exports.FORMATS.get(b["format"], b["format"]).split(":")[0],
                "keying": b["format"] == jde_keying.FORMAT,  # typed by hand: on a sheet, not yet in the ERP
                "when": (b["created_at"] or "").replace("T", " ")[:16],
            }
            for b in batches
        ],
        exported_count=sum(b["invoices"] for b in live),
        fmt=fmt,
        formats={f: SHORT_FORMATS[f] for f in shown_formats(store, fmt) if f in SHORT_FORMATS},
        format_help=exports.FORMATS,
        jde_format=jde_settings.FORMAT,
        keying_format=jde_keying.FORMAT,
        problems=problems,
        blocking=blocking,
        selectable=sum(1 for r in rows if not r["blocked"]),
        just=just,
        # the batch just made, downloaded as the page opens (``downloads_at_once``)
        auto_download=bool(get and just and downloads_at_once(store, just["format"])),
        # Simple screens: the other formats and the tools folded, open while one of them is in use
        tools_open=bool(fmt != opening or audit or register or in_erp),
        chosen=chosen,
        again_fmt=again_fmt,
        again_formats={f: AGAIN_FORMATS.get(f, f.upper()) for f in offered if f in exports.FORMATS},
        left_out=left_out,
        layout=current,
        layout_rows=layout_rows,
        layout_fields={**export_layout.FIELDS, export_layout.FIXED: "Fixed text…"},
        date_formats=list(export_layout.DATE_FORMATS),
        delimiters=export_layout.DELIMITERS,
        csv_preview=layout_preview(store, current, ready),
        register_count=store.erp_register_count(),
        register_name=register_name(store),
        register_erp=register_erp(store),
        reg=reg,
        reg_error=reg_error,
        register_spec=ERP_REGISTER,
        **entered_view(store, bool(in_erp)),
        pairs=pairs[:AUDIT_SHOWN] if pairs else pairs,
        pair_count=len(pairs or []),
        reasons=dupaudit.REASONS,
        exact=dupaudit.EXACT,
        audit_at=dt.datetime.now().strftime("%H:%M"),
        empty_art=ui.EMPTY_INBOX_SVG if live else ui.EMPTY_TRAY_SVG,
        jde_api=jde_api,
    )


def api_context(store: Store, chosen: dict[str, Any] | None) -> dict[str, Any]:
    """The batch panel's "JD Edwards API" part: shown for a JD Edwards batch while step 2 is on, or once any of its
    vouchers went that way."""
    cfg = jde_ais.load(store)
    rows = jde_post.status_rows(store, chosen["id"]) if chosen and chosen["format"] == jde_settings.FORMAT else []
    shown = bool(chosen and chosen["format"] == jde_settings.FORMAT and (cfg.step2 or rows))
    posted = sum(r["status"] == jde_post.POSTED for r in rows)
    # Its ZIP downloaded (D-134): posting it too asks for a person's word that the file was not loaded.
    downloads = [{**d, "at": d["at"].replace("T", " ")[:16]} for d in jde_post.downloads(store, chosen["id"])] if (
        shown) else []  # fmt: skip
    return {"shown": shown, "on": cfg.step2, "rows": rows,
            "checked": sum(r["status"] == jde_post.CHECKED for r in rows),
            # their G/L date moved into the open period by the dry run: the go-ahead confirms it (D-182)
            "moved": sum(r["status"] == jde_post.CHECKED and r["error"].startswith(jde_settings.MOVED) for r in rows),
            "waiting": len(jde_post.waiting(store)), "done": all(r["status"] == jde_post.POSTED for r in rows) and
            bool(rows), "downloads": downloads, "posted": posted,
            "maybe": sum(r["locked"] for r in rows) - posted}  # fmt: skip


# --- Exporting ---------------------------------------------------------------------------------------------------


@router.post("/exports/create")
async def create_batch(request: Request) -> JSONResponse:
    """A new batch of the ticked invoices, in the chosen format (JD Edwards: only those that pass its checks)."""
    form = await posted_form(request)  # one field per invoice ticked
    return await run_heavy(request, _create_batch, request, form)  # on a thread: never the worker's loop (D-153)


@one_connection
def _create_batch(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    fmt = str(form.get("fmt") or "")
    if fmt not in exports.FORMATS:
        return refuse("Choose the ERP format first.")
    try:
        chosen = [int(str(i)) for i in form.getlist("ids")]
    except ValueError:
        return refuse("Tick the invoices to export.")
    if not chosen:
        return refuse("Tick the invoices to export.")
    ticked = len(chosen)
    if fmt in JDE_FORMATS:
        chosen, _problems, blocking = jde_check(store, chosen, files=fmt == jde_settings.FORMAT)
        if blocking:
            return refuse(" ".join(f"{p} Set it in Settings → JD Edwards E1." for p in blocking))
        if not chosen:
            return refuse("None of the ticked invoices can go to JD Edwards yet: fix them first (see the list).")
    try:
        batch = store.create_export_batch(chosen, fmt, actor=current_reviewer())
        if fmt != store.get_setting(FORMAT_SETTING):
            store.set_setting(FORMAT_SETTING, fmt)  # the page opens on it next time (M4)
    except ValueError:  # the page is drawn again: what is still ready to export, without them
        return done(
            request,
            f"/exports?fmt={fmt}",
            "These invoices were exported meanwhile (or are no longer approved). The page is refreshed.",
            tone="warn",
        )
    count = len(store.batch_invoice_ids(batch))
    at_once = downloads_at_once(store, fmt)
    said = f"{_batch_word(store)} {batch} created with {ui.plural(count, 'invoice')}. " + (
        "Its file is downloading." if at_once else "Download it below."
    )
    if fmt in JDE_FORMATS and ticked > len(chosen):  # ticked on a page drawn before one stopped being ready
        left = ticked - len(chosen)
        said += (f" {ui.plural(left, 'ticked invoice')} {'is' if left == 1 else 'are'} not ready for JD Edwards and "
                 f"{'stays' if left == 1 else 'stay'} in Ready to export: the list says why.")  # fmt: skip
    return done(
        request,
        f"/exports?made={batch}&fmt={fmt}&batch={batch}{'&get=1' if at_once else ''}",
        flash_message(said, "ok", icon="ios_share"),
    )


@router.get("/exports/jde/dry-run.txt")
@one_connection
def jde_dry_run(request: Request) -> Response:
    """What a JD Edwards batch of the invoices ready to export would load, row by row, and why any invoice is held
    back (what Ready to export and a new batch hold: ``jde_problems``). Nothing is exported and no batch is made."""
    store = get_store(request)
    invoices = store.get_invoices([r["id"] for r in store.unexported_approved()])
    js = jde_settings.load(store)
    report = jde.dry_run(invoices, js, store.vendor_ids(), batch="(next)", fx_rates=store.fx_rates(),
                         po_matches=jde_keying.po_matches(store, invoices, js.charge_account) if js.po_matched
                         else None, problems=jde_problems(store, invoices, js, files=True))  # fmt: skip
    return download(jde.dry_run_text(report).encode("utf-8"), "ap_coder_jde_dry_run.txt", "text/plain; charset=utf-8")


def live_batch(store: Store, batch: int) -> dict[str, Any]:
    """Export batch ``batch``, to download. An undone batch holds no invoice any more (they are back in Ready to
    export, or in a later batch): its file would be empty, so it is refused."""
    known = store.export_batch(batch)
    if known is None:
        raise HTTPException(status_code=404, detail="There is no such export batch.")
    if known["undone_at"]:
        said = f"{_batch_word(store)} {batch} was undone: its invoices can be exported again."
        raise HTTPException(status_code=410, detail=said)
    return known


@router.get("/exports/batches/{batch:int}/download")
@router.post("/exports/batches/{batch:int}/download")
@one_connection
def download_batch(request: Request, batch: int, fmt: str = "") -> Response:
    """Batch ``batch`` as a file again: in ``fmt``, else in the format it went out in. The JD Edwards ZIP only by a
    POST from the page: its download is recorded and puts back the vouchers waiting in the queue (D-134), which a GET
    must not do, as another page of the site can make the browser send one (D-135)."""
    store = get_store(request)
    known = live_batch(store, batch)
    fmt = fmt or known["format"]
    if fmt not in exports.FORMATS:
        raise HTTPException(status_code=400, detail="Unknown export format.")
    if fmt not in again_formats(known):  # never into the ERP twice: typed from a sheet and loaded too (B-2619)
        made = SHORT_FORMATS.get(known["format"], known["format"])
        raise HTTPException(status_code=409, detail=TWICE.format(batch=batch, made=made))
    if fmt == jde_settings.FORMAT and request.method != "POST":
        said = f"Download the JD Edwards file with its button on the {page_meta(store, 'exports').title} page."
        raise HTTPException(status_code=405, detail=said)
    if fmt == jde_settings.FORMAT and (blocking := jde_settings.settings_problems(jde_settings.load(store))):
        # Z-files made with these settings cannot load (their own dry run says "NOTHING CAN LOAD"): say what to fix.
        detail = " ".join(f"{p} Set it in Settings → JD Edwards E1, then download the batch again." for p in blocking)
        raise HTTPException(status_code=409, detail=detail)
    # who and when; posting the batch through the API too then asks if it was loaded (D-134)
    if fmt == jde_settings.FORMAT:
        jde_post.file_downloaded(store, batch, current_reviewer())
    return download(*batch_file(store, batch, fmt))


@router.get("/exports/batches/{batch:int}/approved-pdfs.zip")
@one_connection
def approved_pdfs(request: Request, batch: int) -> Response:
    """Each invoice of the batch with its APPROVED stamp and coding page, in one ZIP (to attach in the ERP)."""
    store = get_store(request)
    live_batch(store, batch)
    invoices = store.get_invoices(store.batch_invoice_ids(batch))
    data = stamp.batch_zip(invoices, gl_names(store), store.tax_treatments(), store.due_from_supplier())
    return download(data, f"ap_coder_batch_{batch}_approved_pdfs.zip", "application/zip")


@router.post("/exports/batches/{batch:int}/undo")
@one_connection
def undo_batch(request: Request, batch: int) -> JSONResponse:
    """The ERP import failed: the batch's invoices go back to Ready to export (the batch stays, marked undone)."""
    store = get_store(request)
    known = store.export_batch(batch)
    if known is None or known["undone_at"]:
        return refuse(f"{_batch_word(store)} {batch} is not an export that can be undone.")
    try:  # refused in the same transaction when JD Edwards has (or may have) one of its vouchers (D-104, D-105)
        count = jde_post.undo_batch(store, batch, actor=current_reviewer())
    except jde_post.Locked as exc:
        return refuse(str(exc))
    except ValueError:  # undone meanwhile (another click, another tab)
        return refuse(f"{_batch_word(store)} {batch} is not an export that can be undone.")
    return done(
        request,
        "/exports",
        flash_message(
            f"{_batch_word(store)} {batch} undone: {ui.plural(count, 'invoice')} ready to export again.",
            "ok",
            icon="undo",
        ),
    )


# --- The custom layout --------------------------------------------------------------------------------------------


@router.post("/exports/layout")
async def save_layout(request: Request) -> JSONResponse:
    form = await posted_form(request)
    return await run_in_threadpool(_save_layout, request, form)


@one_connection
def _save_layout(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    new, _incomplete, warnings = layout_from_form(form)
    if not new.columns:
        return refuse("Give the layout at least one column (a header and a value).")
    store.set_setting(LAYOUT_SETTING, new.to_json(), actor=current_reviewer())
    store.log_event("settings_changed", actor=current_reviewer(), detail={"keys": ["export_layout"]})
    notes = [flash_message("Export layout saved. Choose Custom CSV when exporting.", "ok", icon="view_column")]
    notes += [flash_message(w, "warn") for w in warnings]
    return done(request, "/exports?fmt=custom#layout", *notes)


@router.post("/exports/layout/preview")
async def preview_layout(request: Request) -> JSONResponse:
    """The first lines of the custom CSV as the form stands (nothing is saved)."""
    form = await posted_form(request)
    return await run_in_threadpool(_preview_layout, request, form)


@one_connection
def _preview_layout(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    new, _incomplete, warnings = layout_from_form(form)
    return JSONResponse({"ok": True, "preview": layout_preview(store, new), "warnings": warnings})


# --- Invoices already in the ERP -----------------------------------------------------------------------------------


REGISTER_JDE = ("vouchers",)  # JD Edwards' report the register reads as it comes, whole (B-2406)
# What was read of an uploaded voucher list, kept under its upload's token as long as the upload (B-2468).
READ_KIND, READ_TTL = "register-read", 3600


@router.post("/exports/register/upload")
async def register_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    token, problem = await receive_sheet(file, keep=_keep_register)
    if problem:
        return refuse(problem)
    return done(request, f"/exports?register={token}#register")


def _keep_register(name: str, content: bytes) -> tuple[str, str]:
    """(token, "") of an uploaded list, kept as it came (its columns are picked, or another sheet chosen); and of
    JD Edwards' voucher list, what was read of its sheet, kept under the same token: the page and the import read
    it once, as JD Edwards files' card 5 does (a year's list as .xlsx: 8 s, B-2441). ("", why) when it is refused."""
    try:
        df, sheets = read_sheet(name, content)
    except SheetError as exc:
        return "", str(exc)
    if refusal := jde_refusal(first_rows(df), REGISTER_JDE):
        return "", refusal
    token = keep_upload(name, content)
    headers = [str(c) for c in df.columns]
    columns = registers.voucher_columns(headers)
    if columns and not df.empty:
        used = list(dict.fromkeys(columns.values()))
        read_as, dates = previewed(current_store(), df, jde_dates.ELSEWHERE_ANYWAY)  # (in its order of dates: B-3273)
        said = " ".join([registers.vouchers_said(jde_vouchers(current_store(), read_as)[1]), *dates])
        read = {"name": name, "sheets": sheets, "sheet": df.attrs.get("sheet", sheets[0] if sheets else ""),
                "headers": headers, "count": len(df), "head": df.head(PREVIEW_ROWS).values.tolist(),
                "columns": columns, "items": df[used].values.tolist(),
                "said": said}  # fmt: skip
        kept = json.dumps(read, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        current_store().keep_ephemeral(READ_KIND, kept, READ_TTL, keep=4, token=token)
    return token, ""


def _register_view(store: Store, register: str, sheet: str) -> tuple[dict[str, Any] | None, str]:
    """(what the page shows of the uploaded list ``register``, ""), or (None, why it cannot be read). JD Edwards'
    voucher list is read as it comes, no column to pick, as read at its upload (``_register_read``), its columns
    checked as JD Edwards files checks them."""
    if read := _register_read(register, sheet):
        df = pd.DataFrame(read["head"], columns=read["headers"])
        df.attrs["sheet"] = read["sheet"]
        reg = spec_sheet(register, Upload(read["name"], b""), df, read["sheets"], sheet, ERP_REGISTER,
                         accept=REGISTER_JDE)  # fmt: skip
        reg["count"] = reg["look"]["count"] = read["count"]
        reg["vouchers"], head = read["said"], [reg["columns"], *read["head"]]
    else:
        try:
            upload, df, sheets = read_upload(register, sheet or None, [ERP_REGISTER])
        except SheetError as exc:
            return None, str(exc)
        reg = spec_sheet(register, upload, df, sheets, sheet, ERP_REGISTER, accept=REGISTER_JDE)
        read_as, dates = previewed(store, df, jde_dates.ELSEWHERE_ANYWAY)  # (in the table's order of dates: B-3273)
        found = jde_vouchers(store, read_as)
        reg["vouchers"] = " ".join([registers.vouchers_said(found[1]), *dates]) if found else ""
        head = [reg["columns"], *df.head(import_specs.PREVIEW_ROWS).values.tolist()]
    reg["look"]["title"] = register_name(store)  # (the section's name, B-2473)
    if reg["vouchers"]:
        check = import_specs.check(VOUCHERS, reg["columns"])
        reg["look"] |= {"spec": VOUCHERS, "check": check, "pick": False,
                        "sample": import_specs.preview(head, 0, check.found.values())}  # fmt: skip
    return reg, ""


def _register_read(token: str, sheet: str) -> dict[str, Any] | None:
    """What was read of the voucher list ``token`` at its upload (``_keep_register``) when ``sheet`` is the one read
    (or none is chosen); None otherwise."""
    kept = current_store().ephemeral(READ_KIND, token)
    read = None if kept is None else json.loads(kept)
    return read if read is not None and sheet in ("", read["sheet"]) else None


@router.post("/exports/register/import")
async def register_import(request: Request) -> JSONResponse:
    form = await posted_form(request)
    return await run_in_threadpool(_register_import, request, form)  # a large company's list: 600,000 rows


def vouchers_left_said(left: int, whole: bool, read: dict[str, Any]) -> str:
    """What a voucher list's load took off the list (``load_vouchers``) and the vouchers kept before whose gross it
    changed (``changed_said``), in the same words on both pages."""
    changed = changed_said(read.get("changed", []), read.get("changed_whole", []), read.get("whole_left", []))
    if left:
        return (f"{ui.plural(left, 'voucher')} an earlier list gave {'is' if left == 1 else 'are'} voided or no "
                f"longer in JD Edwards by this one: taken off the list. {changed}").strip()  # fmt: skip
    if whole and not read["complete"]:
        return ("Nothing was taken off the list for the vouchers this file does not show: it may be cut short. "
                f"{changed}").strip()  # fmt: skip
    return changed


def _vouchers_import(request: Request, form: Any, token: str, items: list[dict[str, Any]], columns: dict[str, str],
                     dates: jde_dates.Dates) -> JSONResponse:  # fmt: skip
    """JD Edwards' voucher list (``items``, in its ``columns``) into the register, saying what was read and what left
    it, and how its dates were read (``dates``: kept for the table once loaded, B-3273): merged into the pay items kept
    a part at a time (``merge_vouchers``, J-71, B-3448), unless it replaces them or is said to be whole (read and
    written in one transaction, B-3351)."""
    store, replace, whole = get_store(request), bool(form.get("replace")), bool(form.get("whole"))
    if replace or whole:
        with store.transaction():
            rows, read = named_vouchers(store, items, columns)
            refusal, left = load_vouchers(store, rows, read, replace=replace, whole=whole, actor=current_reviewer())
    else:
        try:
            refusal, left, read = merge_vouchers(store, items, columns, actor=current_reviewer())
        except MergedInPart as exc:  # (the parts before it kept: loaded again, it finishes)
            errors.record(request, exc.__cause__)
            return refuse(str(exc))
    said = registers.vouchers_said(read)
    if refusal:
        return refuse(refusal)
    drop_upload(token)
    current_store().drop_ephemeral(READ_KIND, token)
    text = f"{register_name(store)}: {ui.plural(store.erp_register_count(), 'invoice')} on the list now. {said}"
    if gone := vouchers_left_said(left, whole, read):
        text += f" {gone}"
    text += "".join(f" {line}" for line in kept_dates(store, dates))
    if repeats := store.erp_register_repeats():
        text += f" {ui.plural(repeats, 'bill')} entered more than once in the ERP: see the duplicate payment audit."
    return done(request, "/exports#register", flash_message(text, "ok", icon="receipt_long"))


@one_connection
@import_lock.loading(store_of=lambda request, *_a, **_k: get_store(request),
                     who_of=lambda *_a, **_k: current_reviewer())  # fmt: skip
def _register_import(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    token, sheet = str(form.get("file") or ""), str(form.get("sheet") or "")
    if read := _register_read(token, sheet):  # JD Edwards' voucher list, as read at its upload
        if refusal := jde_refusal([read["headers"], *read["head"]], REGISTER_JDE):
            return refuse(refusal)
        used = list(dict.fromkeys(read["columns"].values()))
        items = [dict(zip(used, item, strict=True)) for item in read["items"]]
        dates = jde_dates.look_records(store, "vouchers", items)  # (in the voucher list's order of dates, or refused)
        if dates.refused:
            return refuse(dates.refused + jde_dates.ELSEWHERE_ANYWAY)
        return _vouchers_import(request, form, token, jde_dates.normal_records(items, dates), read["columns"], dates)
    try:
        _upload, df, _sheets = read_upload(token, sheet or None, [ERP_REGISTER])
    except SheetError as exc:
        return refuse(str(exc))
    if refusal := jde_refusal(first_rows(df), REGISTER_JDE):
        return refuse(refusal)
    if df.empty:
        return refuse(NO_ROWS)
    dates = jde_dates.look_frame(store, "vouchers", df)  # (JD Edwards' voucher list: in its order of dates)
    frame = jde_dates.normal_frame(df, dates)
    if columns := registers.voucher_columns(list(frame.columns)):  # (JD Edwards' voucher list, as ``jde_vouchers``)
        if dates.refused:
            return refuse(dates.refused + jde_dates.ELSEWHERE_ANYWAY)
        return _vouchers_import(request, form, token, frame.to_dict("records"), columns, dates)
    chosen = picked_columns(form, registers.COLUMN_ALIASES, list(df.columns), {})
    if refusal := pick_refusal(ERP_REGISTER, chosen):
        return refuse(refusal)
    rows, skipped = registers.rows_from_records(df.to_dict("records"), chosen)
    if not rows:  # "Replace" would empty the list the duplicate checks look in (B-1405)
        return refuse(f"No row has a vendor, an invoice number and an amount in the columns picked ({skipped} "
                      "skipped): nothing was loaded, the list is as it was. Check the columns, then load "
                      "again.")  # fmt: skip
    total = store.import_erp_register(rows, replace_all=bool(form.get("replace")), actor=current_reviewer())
    drop_upload(token)
    text = f"{register_name(store)}: {ui.plural(total, 'invoice')} on the list now" + (
        f"; {ui.plural(skipped, 'row')} skipped." if skipped else "."
    )
    if repeats := store.erp_register_repeats():
        text += f" {ui.plural(repeats, 'bill')} entered more than once in the ERP: see the duplicate payment audit."
    return done(request, "/exports#register", flash_message(text, "ok", icon="receipt_long"))


@router.post("/exports/register/clear")
def register_clear(request: Request) -> JSONResponse:
    store = get_store(request)
    if not store.erp_register_count():
        return message("The list is already empty.", "info")
    with import_lock.held(store.path, current_reviewer()):  # (JD Edwards' voucher list loads into it: D-399)
        store.clear_erp_register(actor=current_reviewer())
    return done(request, "/exports#register", f"“{register_name(store)}” was cleared.")


# --- Duplicate payment audit ------------------------------------------------------------------------------------------


@router.get("/exports/duplicates.csv")
async def duplicates_csv(request: Request) -> Response:
    """Every pair the duplicate payment audit finds, as a CSV: on the company server made by its background process
    (``downloads``, D-169)."""
    return await downloads.answer(request, "/exports/duplicates.csv", _duplicates_now)


def _duplicates_now(request: Request) -> Response:
    pairs = dupaudit.find(get_store(request))
    return download(dupaudit.to_csv(pairs), f"duplicate_audit_{dt.date.today()}.csv", "text/csv")


def duplicates_params(request: Request) -> tuple[dict[str, Any], str]:
    return {}, f"duplicate_audit_{dt.date.today()}.csv"


def write_duplicates(store: Store, params: dict[str, Any], out: BinaryIO, step: Any) -> None:
    step(0, 0, "Looking for bills paid twice…")
    out.write(dupaudit.to_csv(dupaudit.find(store)))


# --- JD Edwards through the API (D-104) -----------------------------------------------------------------------------

API_JOB = "jde-api"


def _api_job(request: Request, note: str, work: Any) -> JSONResponse:
    if not jobs(request).get(API_JOB).start(work, total=1, note=note):
        return refuse("JD Edwards is being sent something already: wait for it to finish.", status=409)
    return JSONResponse({"ok": True, "job": API_JOB, "status": f"/jobs/{API_JOB}"})


def _progress(job: Any) -> Any:
    """Each voucher's outcome as the job's progress (D-182): how many of the run's vouchers are done, and of them how
    many posted, are being checked (answered late), were refused and wait in the queue."""

    def step(found: dict[str, Any]) -> None:
        parts = [f"{found[k]} {label}" for k, label in (("posted", "posted"), ("unknown", "being checked"),
                 ("failed", "refused"), ("queued", "waiting"), ("checked", "held back")) if found.get(k)]  # fmt: skip
        job.step(found["done"], found["total"], f"{found['note']} {found['done']} of {found['total']}"
                 + (f": {', '.join(parts)}" if parts else ""))  # fmt: skip

    return step


def _api_messages(result: dict[str, Any]) -> list[dict[str, str]]:
    parts = [f"{result[k]} {label}" for k, label in (("posted", "posted"), ("failed", "refused by JD Edwards"),
             ("queued", "waiting in the queue"), ("unknown", "sent, being checked"),
             ("held", "held back for a new dry run")) if result.get(k)]  # fmt: skip
    out = [
        {
            "text": ("JD Edwards: " + ", ".join(parts) + ".") if parts else "Nothing was sent.",
            "tone": "ok" if not any(result.get(k) for k in ("failed", "queued", "unknown", "held")) else "warn",
        }
    ]
    if result.get("error"):
        out.append({"text": result["error"], "tone": "warn"})
    out += [{"text": s, "tone": "warn"} for s in result.get("skipped") or []]
    return out


@router.post("/exports/batches/{batch:int}/jde-api/dry-run")
def jde_api_dry_run(request: Request, batch: int) -> JSONResponse:
    """What the batch's vouchers would post, checked here and in JD Edwards' proof mode; nothing is posted."""
    store = get_store(request)
    try:
        jde_post.payloads(store, batch)
    except ValueError as exc:
        return refuse(str(exc))
    actor = current_reviewer()

    def work(job: Any) -> dict[str, Any]:
        job.step(0, 1, "Checking the vouchers with JD Edwards…")
        found = jde_post.dry_run(store, batch, actor=actor)
        rows = found["rows"]
        ok = sum(r["status"] == jde_post.CHECKED for r in rows)
        if found["jde"]:  # JD Edwards' proof not received: never "ready" in green (B-1209)
            return {"messages": [{"text": f"Dry run of batch {batch}: {ok} of {ui.plural(len(rows), 'voucher')} "
                                  "checked here only: JD Edwards' proof wasn't received "
                                  f"({found['jde']}). They can still be posted; JD Edwards checks each one then.",
                                  "tone": "warn"}]}  # fmt: skip
        return {"messages": [{"text": f"Dry run of batch {batch}: {ok} of {ui.plural(len(rows), 'voucher')} ready "
                              "to post.", "tone": "ok" if ok == len(rows) else "warn"}]}  # fmt: skip

    return _api_job(request, "Dry run through the JD Edwards API", work)


@router.post("/exports/batches/{batch:int}/jde-api/post")
def jde_api_post(request: Request, batch: int, not_loaded: str = Form(""), why: str = Form("")) -> JSONResponse:
    """The go-ahead (an Approver or Admin): the vouchers that passed the dry run, unchanged since, are posted. Once
    the batch's ZIP was downloaded, only with ``not_loaded`` ticked and ``why`` (what was checked) said (D-134)."""
    store = get_store(request)
    if not jde_ais.load(store).step2:
        return refuse("Step 2 of the JD Edwards API (vouchers) is off: someone who may change settings switches "
                      "it on in Settings → JD "
                      "Edwards E1 → API connection.")  # fmt: skip
    if not any(p["status"] == jde_post.CHECKED for p in jde_post.postings(store, batch)):
        return refuse("Run the dry run first: only the vouchers that passed it are posted.")
    from ap_coder.web.identity import person

    who = person()
    refused = store.posting_refusal(batch, who.user_id if who else None)  # separation of duties (D-109)
    if refused:
        return refuse(refused, 403)
    downloaded, why = jde_post.downloads(store, batch), " ".join(why.split())
    if downloaded and not not_loaded:
        return refuse(jde_post.downloaded_message(batch, downloaded))
    if downloaded and not why:
        return refuse("Say what you checked in JD Edwards: it is kept with the go-ahead in the audit trail.")
    actor = current_reviewer()

    def work(job: Any) -> dict[str, Any]:
        job.step(0, 1, "Posting the vouchers to JD Edwards…")
        try:
            return {"messages": _api_messages(jde_post.post(store, batch, actor=actor, not_loaded=why,
                                                            progress=_progress(job)))}  # fmt: skip
        except (ValueError, jde_ais.AisError) as exc:
            return {"messages": [{"text": str(exc), "tone": "warn"}]}

    return _api_job(request, "Posting to JD Edwards", work)


@router.post("/exports/batches/{batch:int}/jde-api/release")
def jde_api_release(request: Request, batch: int, invoice_id: int = Form(0), note: str = Form("")) -> JSONResponse:
    """An Admin's "I've checked in JD Edwards: release this voucher" (D-107): a voucher held here (JD Edwards answered
    EXISTS for another invoice, say) is marked not sent, with the Admin's name and note in the history."""
    try:
        jde_post.release(get_store(request), batch, invoice_id, current_reviewer(), note)
    except ValueError as exc:
        return refuse(str(exc))
    return done(request, f"/exports?batch={batch}#jde-api", flash_message(
        f"AP Coder #{invoice_id} released: it is not sent, so the batch files hold it again and the batch can be "
        "undone.", "ok", icon="lock_open"))  # fmt: skip


@router.post("/exports/jde-api/retry")
def jde_api_retry(request: Request) -> JSONResponse:
    """The queue now: each voucher waiting is looked up in JD Edwards by its key first, then sent if it isn't there."""
    store = get_store(request)
    if not jde_post.waiting(store):
        return message("Nothing is waiting for JD Edwards.", "info")
    actor = current_reviewer()

    def work(job: Any) -> dict[str, Any]:
        job.step(0, 1, "Sending the queue to JD Edwards…")
        return {"messages": _api_messages(jde_post.retry_queue(store, actor=actor, progress=_progress(job)))}

    return _api_job(request, "Sending the JD Edwards queue", work)
