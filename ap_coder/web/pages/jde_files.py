"""JD Edwards files (GL accounts & tax's neighbour, under Setup in Simple screens): JD Edwards' own exports loaded in
one place, in the order they depend on each other.

1. the chart of accounts and 2. the business units (``ops/chart_cmd.import_files``, the reader's own size limit:
   ``core/chart_file``), with the chart's settings a person must set (``Store.save_chart_settings``);
3. the suppliers, either of two exports told apart by their column names: the supplier master's grid (the vendor
   master's import, as on Vendors: ``coding/vendors.master_rows``, ``Store.import_vendor_master``), which gives the
   payment holds, and the vendor information list (``coding/vendor_info``, ``Store.import_vendor_info``, D-219),
   which gives the tax IDs, currencies, terms and addresses. Each goes to the supplier of its number, and neither
   removes what only the other gives;
4. the past invoice coding, the Transaction Journal (``ops/journal_cmd``: ``look``, then ``load``; ``forget``), or
   the G/L lines of the vouchers as a table (F0911 queried in ReportsNow, D-266: a workbook's sheet is read as its
   CSV, ``gl_lines_csv``); each file adds to those loaded;
5. the vouchers already in JD Edwards (the voucher list, as on Exports: ``erp/registers``,
   ``Store.import_erp_vouchers``), added to those loaded;
6. the open purchase order lines (as on Purchase orders, which Simple screens hide: ``load_orders``), 7. the
   payment terms (F0014) and 8. the tax areas (F4008), both optional (``load_table``, D-266); 9. the companies
   (F0010, optional: ``coding/companies``, D-267).

All of them in one workbook, a sheet each, are loaded by one click (``pages/jde_workbook.py``).

Nothing is read here: each card calls the importer the command line and the other pages call, and shows what it
says. Every card looks before it keeps (D-234): the file is uploaded and shown first (its name and rows, each column
of the report found as which header or missing, its other columns and first rows: ``erp/import_specs``), and "Load"
is offered only when it is that report with every column it needs (there is no "load it anyway" for a column
missing); a file that is another report this page loads says which card it goes on. A chart refused as cut short
(D-272) is shown again with why and what it holds, and Load anyway for someone who may change the settings
(D-300). Each card says which JD Edwards report to export and its columns, and gives a blank template of them. The
chart and the business units are replaced whole by their file. Two things the files cannot say are offered with one
click each, never set alone: the meals accounts (the accounts whose names read like meals: ``_meals``) and JD
Edwards' company number (the one company of the business units: ``_company_offer``). In server mode loading is an
Admin's (web/roles.py).
"""

from __future__ import annotations

import dataclasses
import json
import secrets
from pathlib import Path
from typing import Any

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ap_coder.coding import companies, vendor_info
from ap_coder.coding import po as po_mod
from ap_coder.coding.terms import (
    BLANK_CODE,
    JDE_TERMS_ALIASES,
    JDE_TERMS_SETTING,
    jde_table,
    jde_unsupported,
    jde_words,
)
from ap_coder.coding.vendors import left_out_types, master_columns, master_rows
from ap_coder.core import chart, chart_file, ui
from ap_coder.core.headers import match_columns
from ap_coder.core.permissions import SETTINGS
from ap_coder.core.reference_data import reads_like_meals
from ap_coder.core.store import Store
from ap_coder.core.store.chart import ChartCutShort
from ap_coder.core.store.vendor_master import (
    INTERCOMPANY_CLASSES_SETTING,
    INTERCOMPANY_TYPES_SETTING,
    JDE_FILES,
    NEVER_TYPES_SETTING,
    RETIRED_TYPES_SETTING,
    SUBLEDGER_HOLD_SETTING,
    listed,
    name_marker,
)
from ap_coder.erp import import_specs, jde_settings, journal, registers
from ap_coder.erp.import_specs import SPECS, ImportSpec
from ap_coder.erp.journal import looks_like_journal
from ap_coder.ops import chart_cmd, journal_cmd
from ap_coder.web import files
from ap_coder.web.access import has
from ap_coder.web.core import current_store, done, get_store, one_connection, page_router, refuse, render, reviewer
from ap_coder.web.files import (
    EMPTY,
    NO_ROWS,
    TOO_BIG,
    SheetError,
    download,
    drop_upload,
    get_upload,
    keep_upload,
    read_capped,
    read_upload,
    receive_sheet,
)
from ap_coder.web.pages import learning
from ap_coder.web.pages.exports import jde_vouchers, load_vouchers, named_vouchers, vouchers_left_said

router = page_router()  # each plain handler: one connection a request

HERE = "/jde-files"
SAID_KIND = "jde-files-said"  # what a load said, kept for the page that follows it
SAID_TTL = 3600
INFO_KIND = "jde-vendor-info"  # the vendor information list as read at its upload, kept for its summary and its load
LOOK_KIND = "jde-files-look"  # a chart or business unit file's first rows and count as read at its upload
VOUCHERS_KIND = "jde-files-vouchers"  # the voucher list as read at its upload, for its summary and its load
ORDER = ("Load them in this order: the chart of accounts and the business units first, because the suppliers, the "
         "past invoice coding and the vouchers are checked against them; then the suppliers; then the past invoice "
         "coding; then the invoices already in JD Edwards, its voucher list; then the open purchase order lines, if "
         "you use them. The payment terms, the tax areas and the companies are optional, at any time (with several "
         "companies, load them first). All of them in one workbook, a sheet each, are loaded in the right order by one "
         "click.")  # fmt: skip
# Each card: its title, and the reports loaded on it (``import_specs.SPECS``), in the order the page names them.
CARDS = {
    "chart": ("Chart of accounts", ("chart",)),
    "units": ("Business units", ("units",)),
    "suppliers": ("Suppliers", ("supplier_master", "vendor_info")),
    "journal": ("Past invoice coding", ("journal", "gl_lines")),
    "vouchers": ("Invoices already in JD Edwards", ("vouchers",)),
    "orders": ("Open purchase order lines", ("purchase_orders",)),
    "terms": ("Payment terms", ("payment_terms",)),
    "areas": ("Tax areas", ("tax_areas",)),
    "companies": ("Companies", ("companies",)),
}
# (D-266: the reports a company may not have, never the next to load)
OPTIONAL = ("orders", "terms", "areas", "companies")
TABLE_EVENT = "jde_table_loaded"  # the payment terms or the tax areas loaded: {"table", "rows"}
NOT_XLSX = "Upload the export as JD Edwards saves it, an Excel workbook (.xlsx)."
GONE = files.GONE  # (one message for an upload no longer kept, on every page)
LOADED_KIND = "jde-files-loaded"  # an upload's token once its file is loaded: a second Load says so (B-2416)
LOADED = "That file is loaded already: the card says what it holds. To load another, upload it."
# A chart or business unit file being loaded (its lease, ``Store.take_lease``): the card says so, a second Load waits
# for none (B-2437). A load takes 10 to 20 s; a lease of a load that stopped half way ends after LOADING_MOST.
LOADING, LOADING_MOST = "jde-files-loading:", 600
BEING_LOADED = ("That file is being loaded now (a chart takes 10 to 20 seconds): nothing more to do. Open the page "
                "again in a moment to see what was loaded.")  # fmt: skip
ANYWAY_WHO = ("Only someone who may change the settings can load a chart that looks cut short. Nothing was "
              "changed.")  # fmt: skip
JOURNAL_XLSX = ("This is the Transaction Journal saved as an Excel workbook: it is read as CSV. Open it in Excel, "
                "save it as CSV UTF-8 (File, Save As) and load that file.")  # fmt: skip


def _url(card: str, **query: str) -> str:
    asked = "&".join(f"{key}={value}" for key, value in query.items() if value)
    return f"{HERE}{'?' + asked if asked else ''}#{card}"


def _shown(card: str, token: str) -> str:
    """The page on the file just checked on ``card``: at its summary (``#<card>-summary``), so its verdict and its
    Load are in view, not the card's top above them (B-2479)."""
    return f"{HERE}?{card}={token}#{card}-summary"


def _said(request: Request, card: str, lines: list[str]) -> JSONResponse:
    """Go back to ``card`` showing what its load said, a line each."""
    kept = json.dumps({"card": card, "lines": lines}).encode("utf-8")
    return done(request, _url(card, said=current_store().keep_ephemeral(SAID_KIND, kept, SAID_TTL, keep=8)))


def _loaded(token: str) -> None:
    """Remember that the upload ``token`` was loaded, for an hour: a second Load of it says so (``_gone``)."""
    current_store().keep_ephemeral(LOADED_KIND, b"1", SAID_TTL, token=token)


def _gone(token: str) -> str:
    """Why an upload is not here to load: it was loaded already, or it is no longer kept."""
    return LOADED if token and current_store().ephemeral(LOADED_KIND, token) is not None else GONE


def _last(store: Store, action: str, table: str = "") -> dict[str, Any] | None:
    """When ``action`` was last recorded (for ``table``, an ``accounts_imported``), by whom, and what it said of the
    files it read (``summary``: the chart's rows read, accepted and rejected and its posting edit codes, D-272; from
    the page or the command line)."""
    for event in store.events(actions=[action], limit=50):
        if not table or event["detail"].get("table") == table:
            return {"when": str(event["created_at"]).replace("T", " ")[:16], "by": event["actor"] or "",
                    "summary": [str(line).strip() for line in event["detail"].get("summary") or []]}  # fmt: skip
    return None


# --- What an uploaded file is, shown before it is loaded ------------------------------------------------------------


def _where(spec: ImportSpec | None) -> str:
    """The card a report is loaded on, as the page numbers it ("1. Chart of accounts": ``ImportSpec.card``)."""
    return spec.card if spec is not None else ""


def _cells(row: Any) -> list[str]:
    return ["" if cell is None else str(cell).strip() for cell in row]


def _judge(card: str, headers: list[str]) -> dict[str, Any]:
    """A file's column names against the card's reports: which one it is (``import_specs.identify``, else by
    JD Edwards' own headers whichever columns it lacks: ``recognise``), each of its columns found as which header or
    missing, and why it is not loaded ("" when it can be): a column it needs is missing, or it is another report of
    the page, named with the card it goes on, or a voucher's own grid. A file that is none of them is judged as the
    card's report with the most of its needed columns there."""
    own = [SPECS[key] for key in CARDS[card][1]]
    seen = import_specs.workbook_report(headers)  # (the open PO lines and the G/L lines by their own columns: D-266)
    known = SPECS[seen] if seen in ("purchase_orders", "gl_lines") else (
        import_specs.identify(headers) or SPECS.get(seen or ""))  # fmt: skip
    checks = {spec.key: import_specs.check(spec, headers) for spec in own}
    most = max(own, key=lambda spec: len(spec.required) - len(checks[spec.key].missing))
    spec = known if known in own else most
    belongs = known if known is not None and known not in own else None
    result = checks[spec.key]
    problem = result.problem(belongs, _where(belongs))
    if seen in import_specs.VOUCHER_GRIDS:
        problem = import_specs.elsewhere(seen, card)
    return {"spec": spec, "check": result, "belongs": belongs, "where": _where(belongs), "problem": problem}


def _look(card: str, token: str, name: str, headers: list[str], sample: dict[str, Any] | None = None,
          count: int | None = None) -> dict[str, Any]:  # fmt: skip
    """What the card shows of an uploaded file before anything is kept: its name and rows (``count``), the header
    check (``_judge``) and its first rows under the columns the report uses (``sample``: ``import_specs.preview``)."""
    judged = _judge(card, headers)
    return {"card": card, "token": token, "name": name, "count": count, "sample": sample, **judged}


def _sample(df: Any, used: Any) -> dict[str, Any]:
    columns = [str(c) for c in df.columns]
    return import_specs.preview([columns, *df.head(import_specs.PREVIEW_ROWS).values.tolist()], 0, used)


def _read_head(content: bytes, name: str, store: Store | None = None) -> dict[str, Any]:
    """A chart or business unit export's first rows (its title rows, its column names and the rows under them) and
    how many rows it has with a cell filled, and in each column (``filled``: how many accounts a chart holds, its
    rows with an object account), read a row at a time by the chart's reader (its own bounds: ``core/chart_file``).
    With ``store``, a chart's GL accounts too, as its load would list them (``gl``: {code: description}, worked out
    in the same read: B-2438). ``ChartError`` in plain words for a file that is no workbook it can read."""
    rows: list[list[str]] = []
    count = 0
    filled: list[int] = []
    found: dict[str, str] | None = None
    at, picked = 0, []
    for number, row in enumerate(chart_file.read_rows(content, name), 1):
        if store is not None and found is None and number <= chart_file.HEADER_ROWS:
            try:  # (the chart reader's own way to its column names: ``chart_file._columns``)
                found = chart.chart_columns(["" if h is None else str(h) for h in row[: chart_file.COLUMNS_MOST]])
                headers = ["" if h is None else str(h) for h in row]
                at, kept = number, [(headers.index(column), column) for column in found.values()]
            except chart.ChartError:
                pass
        elif found is not None:
            picked.append({column: row[j] if j < len(row) else None for j, column in kept})
        cells = _cells(row)[: chart_file.COLUMNS_MOST]
        if not any(cells):
            continue
        count += 1
        filled += [0] * (len(cells) - len(filled))
        for j, cell in enumerate(cells):
            filled[j] += bool(cell)
        if len(rows) < chart_file.HEADER_ROWS + import_specs.PREVIEW_ROWS:
            rows.append(cells)
    head = {"name": name, "rows": rows, "count": count, "filled": filled}
    if found is not None:
        try:
            read = chart.chart_rows(picked, found, at)
        except chart.ChartError:  # (its load says why)
            return head
        accounts = chart.account_lists(read.rows, store.business_units(), store.chart_settings())[0]
        head["gl"] = {code: description for code, (description, _category) in accounts.items()}
        companies = {row.company for row in read.rows if row.company}
        if companies:  # (it replaces its companies' accounts alone: the GL accounts of the others' stay, D-267)
            gone = {row["code"] for row in store.list_accounts("gl_accounts")} - accounts.keys()
            head["gl_kept"] = sorted(store.chart_codes_kept(companies, {row.bu for row in read.rows}, gone))
    return head


def _gl_replaced(store: Store, look: dict[str, Any] | None) -> dict[str, int] | None:
    """What loading the chart previewed does to the GL accounts listed now (B-2438): how many leave the list
    (``removed``: a code only a list imported on GL accounts & tax had) and how many get the chart's description
    (``changed``); None with no chart to load. A file of some companies replaces their accounts alone: the GL accounts
    of the others' stay (``gl_kept``, B-2746)."""
    gl = (look or {}).get("gl")
    if gl is None or look.get("problem"):
        return None
    listed = {row["code"]: row["description"] for row in store.list_accounts("gl_accounts")}
    changed = sum(1 for code, description in listed.items() if code in gl and gl[code] != description)
    kept = set(look.get("gl_kept") or ())
    return {"removed": sum(1 for code in listed if code not in gl and code not in kept), "changed": changed}


def _export_look(card: str, token: str) -> dict[str, Any] | None:
    """The uploaded chart or business unit file as its card shows it (None when the upload has expired); ``loading``:
    a Load of it is under way."""
    kept = current_store().ephemeral(LOOK_KIND, token)
    if kept is None:
        return None
    head = json.loads(kept)
    rows = head["rows"]
    at = import_specs.header_row(rows[: chart_file.HEADER_ROWS], [SPECS[key] for key in import_specs.JDE_REPORTS])
    look = _look(card, token, head["name"], rows[at] if rows else [], count=max(head["count"] - at - 1, 0))
    look["loading"] = _being_loaded(token)  # (a Load of it under way: the card says so, B-2437)
    look["refused"] = head.get("refused")  # (refused as cut short: why, what it holds, Load anyway; B-2832)
    look["gl"], look["gl_kept"] = head.get("gl"), head.get("gl_kept")  # (what its load lists: ``_gl_replaced``)
    look["sample"] = import_specs.preview(rows, at, look["check"].found.values()) if rows else None
    if not rows:
        look["problem"] = EMPTY
    elif not look["problem"] and not look["count"]:
        look["problem"] = NO_ROWS
    elif look["problem"] and head.get("on_sheet"):
        look["problem"] += " " + _on_sheet(head["first_sheet"], head["on_sheet"], look["spec"])
    if card == "chart" and rows and (named := look["check"].found.get("object")) in rows[at]:
        column = rows[at].index(named)  # the accounts: the rows under the column names with an object account
        filled = head.get("filled") or []
        if column < len(filled):
            look["accounts"] = filled[column] - sum(1 for row in rows[: at + 1] if column < len(row) and row[column])
    return look


def _on_sheet(first: str, other: str, spec: ImportSpec) -> str:
    return (f"Only the workbook's first sheet (“{first}”) is read, and {spec.title.lower()} is on its sheet “{other}”: "
            "move that sheet to the front in Excel (or delete the others), save, and load the file again.")  # fmt: skip


def _report_sheet(content: bytes, name: str, card: str) -> tuple[str, str]:
    """(the first sheet's name, the name of a later sheet that is the card's report whole) of a workbook whose
    first sheet is not that report; ("", "") when no later sheet is (or the workbook has one sheet)."""
    own = [SPECS[key] for key in CARDS[card][1]]
    sheets = chart_file.sheet_heads(content, name)
    for title, rows in sheets[1:]:
        rows = [_cells(row) for row in rows]
        at = import_specs.header_row(rows, own) if rows else 0
        if rows and any(import_specs.check(spec, rows[at]).ok for spec in own):
            return sheets[0][0], title
    return "", ""


@one_connection
def _keep_vendor_info(request: Request, name: str, content: bytes) -> tuple[str, str]:
    """(token, "") of an uploaded workbook that is the vendor information list, read once (20,000 suppliers: about
    5 s) and kept as read for its summary and its load, with its column names and first rows; ("", why) when its
    rows cannot be read; ("", "") for any other file. The search types never taken are left out as it is read."""
    try:
        read = vendor_info.read(content, name, never=get_store(request).never_search_types())
    except chart.ChartError as exc:
        return "", str(exc)
    if read is None:
        return "", ""
    head = []
    for at, row in enumerate(chart_file.read_rows(content, name)):
        if at >= read["header_row"]:  # (under a grid's title rows)
            head.append(_cells(row))
        if len(head) > import_specs.PREVIEW_ROWS:
            break
    read["head"] = head
    kept = json.dumps(read, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return current_store().keep_ephemeral(INFO_KIND, kept, SAID_TTL, keep=2), ""


def _vendor_info_look(store: Store, token: str, read: dict[str, Any]) -> dict[str, Any]:
    """The vendor information list as it would be loaded, nothing written (``vendor_info.said``)."""
    words = store.supplier_markers()
    known = {str(number).strip().lstrip("0") for _key, number in store.master_vendor_ids() if number}
    marked = sum(1 for row in read["rows"] if name_marker(row["vendor_name"], words)[1])
    look = _look(
        "suppliers", token, read["name"], read["head"][0], count=len(read["rows"]) + sum(read["left"].values())
    )
    look["sample"] = import_specs.preview(read["head"], 0, look["check"].found.values())
    new = sum(1 for row in read["rows"] if row["erp_id"].lstrip("0") not in known)  # (as vendor_info.said counts)
    return {**look, "info": True, "kept": len(read["rows"]), "new": new, "said": vendor_info.said(read, known, marked),
            "problem": look["problem"] or ("" if read["rows"] else NO_ROWS)}  # fmt: skip


def _suppliers_look(store: Store, token: str) -> dict[str, Any]:
    """The uploaded supplier list as it would be loaded, nothing written: its rows, the columns found by their
    names and the ones that were not; the vendor information list, what it holds (``_vendor_info_look``)."""
    kept = current_store().ephemeral(INFO_KIND, token)
    if kept is not None:
        return _vendor_info_look(store, token, json.loads(kept))
    try:
        upload, df, sheets = _card_sheet("suppliers", token)
    except SheetError as exc:
        return {"problem": str(exc)}
    look = _look("suppliers", token, upload.name, [str(c) for c in df.columns], count=len(df))
    look["sample"] = _sample(df, look["check"].found.values())
    problem = NO_ROWS if df.empty and not look["problem"] else _master_problem(look, df, sheets)
    records, columns = df.to_dict("records"), master_columns(list(df.columns))
    never = store.never_search_types()
    rows = [] if problem else master_rows(records, columns, never)
    left_types = {} if problem else left_out_types(records, columns, never)
    people = sum(left_types.values())
    # (the suppliers it would add: those of no supplier loaded now, by the import's own rules, nothing written)
    there = {key for key, _number in store.master_vendor_ids()}
    new = sum(1 for key in store._master_rows_merged(rows, True)[0] if key not in there) if rows else 0
    look = {**look, "kept": len(rows), "left_out": len(df) - len(rows) - people, "employees": left_types.get("E", 0),
            "never": {kind: count for kind, count in left_types.items() if kind != "E"},
            "problem": problem, "new": new, "rules": {field: ", ".join(_codes(store.get_setting(key)))
                                                      for field, key in SUPPLIER_RULES}
                      | {"never_types": ", ".join(never)},
            "hold_inactive": store.holds_subledger_inactive()}  # fmt: skip
    found, info = ({}, []) if problem else _info_of_master(df, never)
    if info:  # (the supplier master with its vendor information, D-266: its columns are used too, B-3086)
        known = {str(number).strip().lstrip("0") for _key, number in store.master_vendor_ids() if number}
        look["said"] = vendor_info.said({"rows": info, "left": {}}, known, 0)[1:]
        check = look["check"]
        look["check"] = dataclasses.replace(check, unused=tuple(h for h in check.unused if h not in found.values()))
    return look


def _card_sheet(card: str, token: str) -> tuple[Any, Any, list[str]]:
    """The upload ``token`` read as the card's reports: the sheet that is one of them, its column names under its
    title rows (``files.read_upload``)."""
    return read_upload(token, specs=[SPECS[key] for key in CARDS[card][1]])


def _master_problem(judged: dict[str, Any], df: Any, sheets: list[str]) -> str:
    """Why a supplier file read as a sheet is not loaded as the supplier master ("" when it is): the header check's
    words, or the vendor information list saved otherwise than JD Edwards saves it (it is read from its workbook's
    first sheet)."""
    if judged["problem"] or judged["spec"].key == "supplier_master":
        return judged["problem"]
    if sheets and df.attrs.get("sheet", sheets[0]) != sheets[0]:
        return "Not loaded: " + _on_sheet(sheets[0], df.attrs["sheet"], judged["spec"])
    return "Load the vendor information list as JD Edwards saves it, an Excel workbook (.xlsx): nothing was loaded."


def _keep_vouchers(name: str, content: bytes) -> tuple[str, str]:
    """(token, "") of an uploaded voucher list, read once (a year's list as .xlsx: 8 s) and kept as read for its
    summary and its load (B-2441): its column names, rows and first rows, the pay items in the columns the voucher
    reader uses, and what it reads of them; ("", why) when the file cannot be read as a sheet."""
    try:
        df, _sheets = files.read_sheet(name, content, specs=[SPECS[key] for key in CARDS["vouchers"][1]])
    except SheetError as exc:
        return "", str(exc)
    headers = [str(c) for c in df.columns]
    found = None if df.empty or _judge("vouchers", headers)["problem"] else jde_vouchers(current_store(), df)
    columns = registers.voucher_columns(headers) if found else {}
    used = list(dict.fromkeys(columns.values()))
    head = df.head(import_specs.PREVIEW_ROWS).values.tolist()
    read = {"name": name, "headers": headers, "count": len(df), "columns": columns, "head": head,
            "items": df[used].values.tolist() if used else [],
            "said": registers.vouchers_said(found[1]) if found else "",
            "kept": len(found[0]) if found else 0}  # fmt: skip
    kept = json.dumps(read, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return current_store().keep_ephemeral(VOUCHERS_KIND, kept, SAID_TTL, keep=4), ""


def _kept_vouchers(token: str) -> dict[str, Any] | None:
    kept = current_store().ephemeral(VOUCHERS_KIND, token)
    return None if kept is None else json.loads(kept)


def _vouchers_look(store: Store, token: str) -> dict[str, Any]:
    """The uploaded voucher list as it would be loaded, nothing written, as read at its upload (``_keep_vouchers``:
    ``registers.vouchers_said``)."""
    read = _kept_vouchers(token)
    if read is None:
        return {"problem": GONE}
    look = _look("vouchers", token, read["name"], read["headers"], count=read["count"])
    look["sample"] = import_specs.preview([read["headers"], *read["head"]], 0, look["check"].found.values())
    if look["problem"] or not read["count"] or not read["columns"]:
        return {**look, "problem": look["problem"] or NO_ROWS}
    return {**look, "said": read["said"], "kept": read["kept"],
            "problem": "" if read["kept"] else "No voucher of this list can be kept."}  # fmt: skip


def _journal_look(look: dict[str, Any] | None) -> dict[str, Any] | None:
    """The uploaded journal's summary (``learning._journal_context``) with its header check and first lines."""
    kept = learning.get_journal(look["token"]) if look else None
    if look is None or kept is None:
        return look
    try:
        rows, at = import_specs.journal_head(kept[1])
    except ValueError:
        return look
    _columns, table_at = journal.flat_header(rows)
    if table_at is not None:  # (the G/L lines as a table, D-266)
        judged = _judge("journal", [str(cell) for cell in rows[table_at]])
        sample = import_specs.preview(rows, table_at, judged["check"].found.values())
        return {**look, **judged, "problem": look["problem"] or judged["problem"], "sample": sample}
    if at is None:  # (no header row: the report's first cell is its number, read by its standard positions)
        return {**look, "positions": True}
    judged = _judge("journal", [str(cell) for cell in rows[at]])
    return {**look, **judged, "problem": look["problem"] or judged["problem"],
            "sample": import_specs.journal_lines(rows, at)}  # fmt: skip


def _known_report(name: str, content: bytes) -> ImportSpec | None:
    """Which report of the page a file that is not the journal saved as CSV is, by its first rows (None when none):
    the journal itself when it is a workbook."""
    try:
        if name.lower().endswith(".xlsx"):
            rows = []
            for row in chart_file.read_rows(content, name):
                rows.append(_cells(row))
                if len(rows) >= chart_file.HEADER_ROWS:
                    break
        else:
            rows = import_specs.journal_head(content)[0][: chart_file.HEADER_ROWS]
    except ValueError:  # (a ChartError too)
        return None
    if name.lower().endswith(".xlsx") and rows and (_cells(rows[0])[:1] == [journal.REPORT] or any(
            import_specs.check(import_specs.JOURNAL, row).found for row in rows)):  # fmt: skip
        return import_specs.JOURNAL  # (the journal saved as a workbook)
    for row in rows:
        if found := import_specs.identify(row) or SPECS.get(import_specs.recognise(row) or ""):
            return found
    return None


def template_links(card: str) -> list[dict[str, str]]:
    return [{"key": key, "title": SPECS[key].title, "url": f"{HERE}/template/{key}"} for key in CARDS[card][1]
            if not SPECS[key].no_template]  # fmt: skip


def _meals(accounts: list[dict[str, Any]]) -> dict[str, Any]:
    """The meals accounts of the GL accounts (``accounts``): how many are ticked and, when none is, the accounts
    whose names read like meals (``reference_data.reads_like_meals``), offered for the tick: a chart of accounts does
    not say which accounts are meals, and half the GST/HST of a line coded to one that is not ticked is claimed in
    full (B-2277)."""
    ticked = sum(1 for row in accounts if row["meals"])
    return {"ticked": ticked,
            "like": [] if ticked else [row for row in accounts if reads_like_meals(row["description"])]}  # fmt: skip


def _company_offer(store: Store, units: list[chart.BuRow]) -> str:
    """The one company every business unit loaded belongs to, when JD Edwards' company number is still the one a
    new installation starts with and is another ("" otherwise: several companies, none, or a number set already)."""
    companies = {unit.company for unit in units if unit.company}
    settings = jde_settings.load(store)
    if len(companies) != 1 or settings.company != jde_settings.JdeSettings().company:
        return ""
    (company,) = companies
    return "" if company in (settings.company, settings.company_code) else company


def page_context(store: Store, q: Any) -> dict[str, Any]:
    (accounts, chart_units), units, pairs = store.chart_counts(), store.business_units(), store.account_pairs()
    settings = store.chart_settings()
    journals = learning._journal_context(store, q.get("journal"), q)
    said = current_store().ephemeral(SAID_KIND, q.get("said"))
    terms_table, areas_table, company_table = store.jde_terms_table(), tax_areas_of(store), companies.companies(store)
    loaded = {
        "chart": accounts,
        "units": len(units),
        "suppliers": store.master_vendor_count(),
        "journal": len(journals["journals"]),
        "vouchers": store.erp_register_count(),
        "orders": store.open_po_count(),
        "terms": len(terms_table),
        "areas": len(areas_table),
        "companies": len(company_table),
    }
    # Each opens its rows (pages/jde_loaded.py, D-221); the three a person may change say how many rows were. The
    # purchase orders are on their own page; the payment terms and tax areas are listed on their card.
    rows_of = {
        "chart": "accounts",
        "units": "business units",
        "suppliers": "suppliers",
        "journal": "lines",
        "vouchers": "vouchers",
        "orders": "purchase orders",
        "terms": "terms codes",
        "areas": "tax areas",
        "companies": "companies",
    }
    see = {"orders": "/purchase-orders", "terms": _url("terms"), "areas": _url("areas"),
           "companies": _url("companies")}  # fmt: skip
    edits = store.hand_edits()
    by_hand = {"chart": len(edits["chart_accounts"]), "units": len(edits["business_units"]),
               "suppliers": len(edits["vendors"])}  # fmt: skip
    looks = {
        "chart": _export_look("chart", q["chart"]) if q.get("chart") else None,
        "units": _export_look("units", q["units"]) if q.get("units") else None,
        "suppliers": _suppliers_look(store, q["suppliers"]) if q.get("suppliers") else None,
        "journal": _journal_look(journals.pop("journal")),
        "vouchers": _vouchers_look(store, q["vouchers"]) if q.get("vouchers") else None,
        **{card: _table_look(store, card, q[card]) if q.get(card) else None for card in TABLE_CARDS},
    }
    last = {
        "chart": _last(store, "accounts_imported", "chart_accounts"),
        "units": _last(store, "accounts_imported", "business_units"),
        "suppliers": _last(store, "vendors_imported"),
        "journal": max(
            ({"when": f["when"], "by": f.get("loaded_by") or ""} for f in journals["journals"]),
            key=lambda f: f["when"],
            default=None,
        ),
        "vouchers": _last(store, "erp_register_imported"),
        "orders": _last(store, "pos_imported"),
        "terms": _last(store, TABLE_EVENT, "payment_terms"),
        "areas": _last(store, TABLE_EVENT, "tax_areas"),
        "companies": _last(store, TABLE_EVENT, "companies"),
    }
    tax_ids = store.vendor_info_count(tax_ids=True)  # (a lean suppliers report gives none: B-3099)
    gl = store.list_accounts("gl_accounts")  # (read once: B-2436)
    meals = _meals(gl) if chart_units else None
    return {
        "order": ORDER,
        "checklist": [
            {
                "card": card,
                "name": title,
                "loaded": loaded[card],
                "rows": rows_of[card],
                "see": see.get(card, f"{HERE}/loaded/{card}"),
                "optional": card in OPTIONAL,
                "by_hand": by_hand.get(card, 0),
                "last": last[card],
                "attention": _attention(card, looks[card], loaded[card], store, tax_ids)
                or ("No meals account ticked yet" if card == "chart" and meals and not meals["ticked"] else ""),
            }
            for card, (title, _keys) in CARDS.items()
        ],  # fmt: skip
        "loaded": loaded,
        "last": last,
        "specs": {card: [SPECS[key] for key in keys] for card, (_title, keys) in CARDS.items()},
        "templates": {card: template_links(card) for card in CARDS},
        "chart_units": chart_units,
        "meals": meals,
        "lists": {"gl": len(gl), "cc": len(store.list_accounts("cost_centers"))},
        "load": {card: _load_words(card, looks[card], loaded[card], by_hand.get(card, 0)) for card in CARDS},
        "company": _company_offer(store, units),
        "gl_replaced": _gl_replaced(store, looks["chart"]),
        "tally": [line.strip() for line in chart_cmd.tally_lines(store)] if chart_units else [],
        "chart_settings": settings.saved(),
        "home_name": pairs.name_of(settings.home_business_unit) if pairs and settings.home_business_unit else "",
        "said": _said_view(json.loads(said), loaded) if said else None,
        "looks": looks,
        "upload_gone": journals.pop("upload_gone", False)
        or any(q.get(card) and looks[card] is None for card in ("chart", "units")),
        "tax_ids": tax_ids,
        "card_titles": {card: title for card, (title, _keys) in CARDS.items()},
        "optional": OPTIONAL,
        "rows_of": rows_of,
        "rows_one": {"companies": "company"},
        "terms_table": [
            (
                code or BLANK_CODE,
                row,
                f"rule not supported ({why})" if (why := jde_unsupported(row)) else jde_words(row),
            )
            for code, row in sorted(terms_table.items())
        ],
        "areas_table": sorted(areas_table.items()),
        "areas_said": jde_settings.tax_areas_compared(areas_table, jde_settings.load(store)) if areas_table else [],
        "companies_said": companies_said(
            {c.code: {"name": c.name, "currency": c.currency, "country": c.country} for c in company_table.values()},
            store,
        ),
        "workbook": _workbook_look(store, q["workbook"]) if q.get("workbook") else None,
        **journals,
    }


def _load_words(card: str, look: dict[str, Any] | None, loaded: int, by_hand: int) -> dict[str, str]:
    """What a card's Load button loads, and the line above it saying what that replaces or adds to ({} with nothing
    to load): the chart and the business units are replaced whole, the suppliers updated by their number, a journal
    added to those loaded, the voucher list added to or replacing the one loaded."""
    if not look or look.get("problem") or not look.get("name"):
        return {}
    kept = f" The {ui.plural(by_hand, 'row')} changed by hand {'is' if by_hand == 1 else 'are'} kept." * bool(by_hand)
    if card == "chart":
        accounts = look.get("accounts")
        button = f"Load {ui.plural(accounts or look['count'], 'account' if accounts else 'row')}"
        then = (f"Replaces the accounts of the companies in this file (its Company column) among the "
                f"{ui.plural(loaded, 'account')} loaded now, the other companies' kept; a file without a Company "
                f"column replaces the chart whole.{kept}")  # fmt: skip
    elif card == "units":
        button = f"Load {ui.plural(look['count'], 'business unit')}"
        then = (f"Replaces the business units of the companies in this file among the "
                f"{ui.plural(loaded, 'business unit')} loaded now, the other companies' kept; a file without a "
                f"company column replaces the list whole.{kept}")  # fmt: skip
    elif card == "suppliers":
        button = f"Load {ui.plural(look['kept'], 'supplier')}"
        new = look.get("new", 0)
        then = (f"Updates the {ui.plural(look['kept'] - new, 'supplier')} loaded already and adds {new:,}: no "
                f"supplier is removed.{kept}")  # fmt: skip
        if look.get("info"):  # (each one's hold stays; its tax ID and the rest are this list's, B-2459)
            then += " Each keeps its payment hold; its tax ID, currency, terms and address are taken from this list."
    elif card == "journal":
        button = "Load this journal" + (f": {look['size']}" if look.get("size") else "")
        then = f"Added to the {ui.plural(loaded, 'journal')} loaded now: a voucher in both is counted once."
    elif card == "orders":
        button = f"Load {ui.plural(look.get('kept', 0), 'line')} of {ui.plural(look.get('orders', 0), 'order')}"
        then = (f"Added to the {ui.plural(loaded, 'open purchase order')} loaded now: an order in this file replaces "
                "its lines, the others are kept.")  # fmt: skip
    elif card in TABLE_CARDS:
        button = f"Load {ui.plural(look.get('kept', 0), TABLE_WHAT[card], TABLE_MANY.get(card, ''))}"
        then = f"Replaces the {ui.plural(loaded, 'row')} loaded now: the table is taken whole from this file."
    else:
        button, then = f"Load {ui.plural(look.get('kept', 0), 'voucher')}", ""
    return {"button": button, "then": then if loaded else ""}


def _said_view(said: dict[str, Any], loaded: dict[str, int]) -> dict[str, Any]:
    """What a load said, as its card shows it: the line that says what was done first (``head``; the journal's
    "Loaded …", the voucher list's count), the rest folded under it (``more``), and the next card still to load
    (``next``: None once every file is loaded)."""
    lines, card = said["lines"], said["card"]
    at = 0
    if card == "journal":
        at = next((n for n, line in enumerate(lines) if line.startswith("Loaded ")), 0)
    elif card == "vouchers":
        at = len(lines) - 1
    cards = [c for c in CARDS if c not in OPTIONAL]  # (the optional ones are never the next to load)
    at_card = cards.index(card) if card in cards else -1
    after = cards[at_card + 1 :] + cards[: max(at_card, 0)]
    coming = next((c for c in after if not loaded[c]), None)
    shown = {"card": coming, "name": f"{cards.index(coming) + 1}. {CARDS[coming][0]}"} if coming else None
    return {**said, "head": lines[at] if lines else "", "more": lines[:at] + lines[at + 1 :], "next": shown}


def _attention(card: str, look: dict[str, Any] | None, loaded: int, store: Store, tax_ids: int) -> str:
    """What the checklist says a card needs ("" nothing): a file chosen that cannot be loaded, a chart loaded
    without a column it needs (from the command line's --anyway), the vendor information list still to load."""
    if look and look.get("problem"):
        return "The file chosen cannot be loaded"
    if card == "chart" and loaded and store.chart_without():
        return "Loaded without a column it needs"
    if card == "suppliers" and loaded and not tax_ids:
        return "The vendor information list is still to load"
    return ""


@router.get(HERE, response_class=HTMLResponse)
def jde_files_page(request: Request) -> HTMLResponse:
    may_anyway = has(request, SETTINGS)  # (a chart refused as cut short loaded anyway: B-2832)
    return render(request, "jde_files.html", "jde_files", **page_context(get_store(request), request.query_params),
                  may_anyway=may_anyway)  # fmt: skip


# --- 1 and 2: the chart of accounts and the business units ----------------------------------------------------------


async def _workbook(file: UploadFile) -> tuple[bytes | None, str]:
    """An uploaded export's bytes, or (None, why not). The 50 MB of any upload on disk; how far it may unzip is
    the reader's to say (a chart's sheet unzips to 104 MB: ``core/chart_file``'s own limit, D-209). The Transaction
    Journal dropped here is named with its card; an empty file is said to be empty."""
    if not (file.filename or "").lower().endswith(".xlsx"):
        content = await read_capped(file) if (file.filename or "").lower().endswith((".csv", ".txt")) else None
        return None, import_specs.elsewhere("journal") if content and looks_like_journal(content) else NOT_XLSX
    content = await read_capped(file)
    if content == b"":
        return None, EMPTY
    return (None, TOO_BIG) if content is None else (content, "")


@router.get(HERE + "/template/{key}")
def template_download(key: str) -> Response:
    """A blank template of one of the page's reports: its columns' names, as JD Edwards writes them."""
    spec = SPECS.get(key)
    if spec is None or not spec.jde:
        raise HTTPException(status_code=404, detail="No such template.")
    return any_template(key)


@router.get("/imports/template/{key}")
def any_template(key: str) -> Response:
    """A blank template of any import of the app (``import_specs.SPECS``) that has one: its columns' names, as the
    page that imports it reads them first."""
    spec = SPECS.get(key)
    if spec is None or spec.no_template:
        raise HTTPException(status_code=404, detail="No such template.")
    return download(*import_specs.template(spec))


@router.post(HERE + "/chart/upload")
async def chart_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    return await _export_upload(request, "chart", file)


@router.post(HERE + "/units/upload")
async def units_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    return await _export_upload(request, "units", file)


async def _export_upload(request: Request, card: str, file: UploadFile) -> JSONResponse:
    """Keep an uploaded chart or business unit file and show it on its card, nothing loaded yet."""
    content, problem = await _workbook(file)
    if content is None:
        return refuse(problem)
    return await run_in_threadpool(_keep_export, request, card, Path(file.filename or "").name, content)


@one_connection
def _keep_export(request: Request, card: str, name: str, content: bytes) -> JSONResponse:
    try:
        head = _read_head(content, name, get_store(request) if card == "chart" else None)
        head["first_sheet"], head["on_sheet"] = _report_sheet(content, name, card)
    except chart.ChartError as exc:
        return refuse(f"Not loaded: {exc}")
    head["upload"] = keep_upload(name, content)
    kept = json.dumps(head, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    token = current_store().keep_ephemeral(LOOK_KIND, kept, SAID_TTL, keep=4)
    return done(request, _shown(card, token))


@router.post(HERE + "/chart/load")
async def chart_load(request: Request, token: str = Form(""), whole: str = Form(""),
                     anyway: str = Form("")) -> JSONResponse:  # fmt: skip
    return await run_in_threadpool(_chart_import, request, "chart", token, bool(whole), bool(anyway))  # (10 to 20 s)


@router.post(HERE + "/units/load")
async def units_load(request: Request, token: str = Form(""), whole: str = Form("")) -> JSONResponse:
    return await run_in_threadpool(_chart_import, request, "units", token, bool(whole))


@one_connection
def _chart_import(request: Request, card: str, token: str, whole: bool = False, anyway: bool = False) -> JSONResponse:
    """Load the uploaded chart or business unit file as its card showed it: only a file with every column the
    report needs (no "load it anyway" for a column missing; the command line keeps its --anyway). ``whole``: it
    replaces the whole chart or every business unit (start over), not only the companies it names (D-267). A chart
    refused as cut short (D-272) goes back to its card, which says why and what the file holds and offers Load anyway
    (``anyway``) to someone who may change the settings (B-2832)."""
    look, upload = _export_look(card, token), json.loads(current_store().ephemeral(LOOK_KIND, token) or b"{}")
    kept = get_upload(upload.get("upload"))
    if look is None or kept is None:
        return refuse(_gone(token))
    if look["problem"]:
        return refuse(look["problem"])
    if anyway and not has(request, SETTINGS):
        return refuse(ANYWAY_WHO, status=403)
    owner = secrets.token_urlsafe(8)
    if not current_store().take_lease(LOADING + token, owner, LOADING_MOST):  # (a Load of it under way, B-2437)
        return refuse(BEING_LOADED)
    given = {"charts": [(kept.content, "", kept.name)]} if card == "chart" else {"units_source": kept.content}
    try:
        said = chart_cmd.import_files(get_store(request), **given, actor=reviewer(), whole=whole,
                                      anyway=anyway and card == "chart")  # fmt: skip
    except ChartCutShort as exc:
        refused = {"why": exc.why, "said": [line.strip() for line in exc.said], "whole": whole}
        kept_look = json.dumps({**upload, "refused": refused}, ensure_ascii=False, separators=(",", ":"))
        current_store().keep_ephemeral(LOOK_KIND, kept_look.encode("utf-8"), SAID_TTL, token=token)
        return done(request, _shown(card, token))
    except ValueError as exc:  # (a ChartError too: the file cannot be read as what it should be)
        return refuse(f"Not loaded: {exc}")
    finally:
        current_store().drop_lease(LOADING + token, owner)
    current_store().drop_ephemeral(LOOK_KIND, token)
    drop_upload(upload["upload"])
    _loaded(token)
    return _said(request, card, said)


def _being_loaded(token: str) -> bool:
    """Whether a Load of the chart or business unit file ``token`` is under way (``_chart_import``)."""
    return current_store().ephemeral("lease", LOADING + token) is not None


@router.post(HERE + "/chart/settings")
def chart_settings_save(request: Request, never_offered: str = Form(""), skip_words: str = Form(""),
                        home_business_unit: str = Form("")) -> JSONResponse:  # fmt: skip
    """The chart's settings a person sets: the accounts never offered, the words that retire a business unit or a
    supplier, the home business unit (``chart settings`` on the command line)."""
    store = get_store(request)
    typed = {"never_offered": never_offered, "skip_words": skip_words, "home_business_unit": home_business_unit}
    wanted = chart.ChartSettings.read({**store.chart_settings().saved(), **typed})
    pairs, home = store.account_pairs(), wanted.home_business_unit
    if home and pairs is not None and not pairs.has_business_unit(home):
        return refuse(f"There is no business unit {home} in the chart of accounts or the business unit master. "
                      "Nothing was changed.")  # fmt: skip
    try:
        changed = store.save_chart_settings(wanted, actor=reviewer())
    except ValueError as exc:
        return refuse(f"Not saved: {exc}")
    if not changed:
        return done(request, _url("chart"), "Nothing changed.")
    return _said(request, "chart", ["The chart's settings were saved.", *chart_cmd.settings_lines(store)[1:4]])


@router.post(HERE + "/meals")
def meals_mark(request: Request, code: list[str] = Form([])) -> JSONResponse:  # noqa: B008
    """Tick the accounts the page named as meals accounts (each can be unticked on GL accounts & tax)."""
    try:
        ticked = get_store(request).mark_meals_accounts(code, actor=reviewer())
    except ValueError as exc:
        return refuse(str(exc))
    return done(request, _url("chart"), f"{ui.plural(len(ticked), 'account')} ticked as meals accounts: half "
                "the GST/HST of a line coded to one is claimable.")  # fmt: skip


@router.post(HERE + "/company")
def company_use(request: Request) -> JSONResponse:
    """Make the one company of the business units JD Edwards' company number (Settings → JD Edwards E1)."""
    store = get_store(request)
    company = _company_offer(store, store.business_units())
    wanted = dataclasses.replace(jde_settings.load(store), company=company)
    if not company or jde_settings.settings_problems(wanted):
        return refuse("The business units loaded do not give one company number to use. Set it in Settings, under "
                      "JD Edwards E1.")  # fmt: skip
    jde_settings.save(store, wanted, actor=reviewer())
    return _said(request, "units", [f"JD Edwards' company number is now {company}, the company of the business "
                                    "units loaded: vouchers and the keying sheet carry it. It is changed in "
                                    "Settings, under JD Edwards E1."])  # fmt: skip


# --- 3: the suppliers -----------------------------------------------------------------------------------------------


@router.post(HERE + "/suppliers/upload")
async def suppliers_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    """Either supplier export. The vendor information list (told by its column names) is read here, once, by the
    reader of JD Edwards' long exports: its sheet unzips to more than any other spreadsheet may."""
    name = Path(file.filename or "").name
    if name.lower().endswith(".xlsx"):
        content = await read_capped(file)
        if content is None:
            return refuse(TOO_BIG)
        if not content:
            return refuse(EMPTY)
        token, problem = await run_in_threadpool(_keep_vendor_info, request, name, content)
        if token or problem:
            return refuse(problem) if problem else done(request, _shown("suppliers", token))
        await file.seek(0)
    token, problem = await receive_sheet(file, accept=None)
    if problem:
        return refuse(problem)
    return done(request, _shown("suppliers", token))


# The supplier master's own rules typed on card 3's load form, each the company's own codes with commas between them,
# kept as a setting for this load and the next: (the form's field, the setting). The search types of retired
# suppliers (D-352); the search types and G/L offset classes of the companies of the group (D-353); the search types
# never taken beside the employees' E (D-349: X unless the company lists others, ``Store.never_search_types``). With
# them, the box "Hold suppliers whose subledger is inactive (code I)" (``SUBLEDGER_HOLD_SETTING``), not ticked by
# default.
SUPPLIER_RULES = (("retired_types", RETIRED_TYPES_SETTING), ("group_types", INTERCOMPANY_TYPES_SETTING),
                  ("group_classes", INTERCOMPANY_CLASSES_SETTING), ("never_types", NEVER_TYPES_SETTING))  # fmt: skip


def _codes(text: Any) -> list[str]:
    return [code.upper() for code in listed(text)]


@router.post(HERE + "/suppliers/load")
async def suppliers_load(request: Request, token: str = Form(""), retired_types: str | None = Form(None),
                         group_types: str | None = Form(None),
                         group_classes: str | None = Form(None), never_types: str | None = Form(None),
                         hold_inactive: str | None = Form(None),
                         rules: str | None = Form(None)) -> JSONResponse:  # fmt: skip
    typed = {"retired_types": retired_types, "group_types": group_types, "group_classes": group_classes,
             "never_types": never_types, "hold_inactive": hold_inactive, "rules": rules}  # fmt: skip
    # (a large company's list: 20,000 vendors)
    return await run_in_threadpool(_suppliers_load, request, token, typed)


@one_connection
def _suppliers_load(request: Request, token: str, typed: dict[str, str | None] | None = None) -> JSONResponse:
    """Load the uploaded supplier list as its summary showed it. Each row goes to the supplier of its number
    (``by_erp_id``): of two suppliers by one name, each keeps its own number, hold and tax ID whatever order a list
    is in (B-2298). The supplier master's own rules typed on its form (``typed``: ``SUPPLIER_RULES``) are kept first,
    for this load and the next."""
    store = get_store(request)
    kept = current_store().ephemeral(INFO_KIND, token)
    if kept is None and get_upload(token) is None:
        return refuse(_gone(token))
    if kept is not None:
        read = json.loads(kept)
        if problem := _vendor_info_look(store, token, read)["problem"]:  # (as its card judged it: B-2462)
            return refuse(problem)
        rows = read["rows"]
        result = store.import_vendor_info(vendor_info.master_rows(rows), rows, actor=reviewer())
        current_store().drop_ephemeral(INFO_KIND, token)
        said = [f"Suppliers: {result['added']:,} added, {result['updated']:,} updated, from the vendor information "
                f"list. Tax IDs kept for {sum(1 for row in rows if row['tax_id']):,} of them; the payment holds "
                "are as they were."]  # fmt: skip
    else:
        try:
            _upload, df, sheets = _card_sheet("suppliers", token)
        except SheetError as exc:
            return refuse(str(exc))
        if problem := _master_problem(_judge("suppliers", [str(c) for c in df.columns]), df, sheets) or (
                NO_ROWS if df.empty else ""):  # fmt: skip
            return refuse(problem)
        typed = typed or {}
        for field, key in SUPPLIER_RULES:
            # (a box left empty comes as no value: on a form with the rules, it is none of them)
            text = typed.get(field) if typed.get(field) is not None or not typed.get("rules") else ""
            # (compared with the codes in force: the never-taken types are X until a load saves others, B-3113)
            now = store.never_search_types() if key == NEVER_TYPES_SETTING else _codes(store.get_setting(key))
            if text is not None and _codes(text) != now:
                store.set_setting(key, ", ".join(_codes(text)), actor=reviewer())
        if typed.get("rules"):  # (the form had its rules, the box among them: not ticked, not sent)
            hold = "1" if typed.get("hold_inactive") else ""
            if hold != store.get_setting(SUBLEDGER_HOLD_SETTING):
                store.set_setting(SUBLEDGER_HOLD_SETTING, hold, actor=reviewer())
        said = load_supplier_master(store, df)
        drop_upload(token)
        _loaded(token)
        return _said(request, "suppliers", said)
    _loaded(token)
    return _said(request, "suppliers", said + _duplicates_said(result))


def _duplicates_said(result: dict[str, Any]) -> list[str]:
    dupes = result["duplicates"]
    if not dupes:
        return []
    return [f"{ui.plural(len(dupes), 'supplier')} {'appears' if len(dupes) == 1 else 'appear'} more than once in the "
            "file under similar names (merged here; one on hold keeps the supplier on hold): "
            + "; ".join(" / ".join(names) for names in dupes[:8]) + "."]  # fmt: skip


def _info_of_master(df: Any, never: list[str]) -> tuple[dict[str, str], list[dict[str, str]]]:
    """({field: header} of the vendor information a supplier master sheet carries, its rows as the vendor information
    list's: ``vendor_info.rows_of``, ``never`` the search types never taken); ({}, []) for the supplier master's grid,
    which carries none (D-266)."""
    headers = [str(c) for c in df.columns]
    found, columns = vendor_info.in_master(headers), master_columns(headers)
    if not found or "erp_id" not in columns:
        return {}, []
    where = {"erp_id": headers.index(columns["erp_id"]), "vendor_name": headers.index(columns["vendor_name"]),
             **{field: headers.index(header) for field, header in found.items()}}  # fmt: skip
    return found, vendor_info.rows_of(df.itertuples(index=False, name=None), where, never)[0]


def load_supplier_master(store: Store, df: Any) -> list[str]:
    """Load a supplier master sheet (``df``, every column it needs: the card's or the workbook's) by supplier number,
    and what it says, a line each. One that carries the vendor information too (the build sheet's suppliers report,
    D-266) is loaded as both, in one go: each supplier's hold, and its tax ID, currency, terms and address."""
    records, columns = df.to_dict("records"), master_columns(list(df.columns))
    never = store.never_search_types()
    rows, left_types = master_rows(records, columns, never), left_out_types(records, columns, never)
    found, info = _info_of_master(df, never)
    if info and "tax_id" in info[0]:
        result = store.import_vendor_info(vendor_info.with_master(rows, info), info, actor=reviewer())
        said = [f"Suppliers: {result['added']:,} added, {result['updated']:,} updated, each with its payment hold. "
                f"Tax IDs kept for {sum(1 for row in info if row['tax_id']):,} of them, with their currencies, terms "
                "and addresses."]  # fmt: skip
    elif info:  # (a lean report: what it has no column for is kept as the other supplier export gave it, B-3081)
        result = store.import_vendor_info(vendor_info.with_master(rows, info), info, actor=reviewer())
        gave = [words for field, words in (("terms", "payment terms"), ("currency", "currency"),
                                           ("address1", "address"), ("postal_code", "postal code"),
                                           ("email", "e-mail"), ("state", "province or state"), ("country", "country"),
                                           ("tax_area", "tax area"), ("gl_class", "G/L offset class"),
                                           ("pay_instrument", "payment instrument")) if field in found]  # fmt: skip
        said = [f"Suppliers: {result['added']:,} added, {result['updated']:,} updated, each with its payment hold and "
                f"its {' and '.join([', '.join(gave[:-1]), gave[-1]] if len(gave) > 1 else gave)}; what the file has "
                "no column for is kept as the other supplier export gave it."]  # fmt: skip
    else:
        result = store.import_vendor_master(rows, actor=reviewer(), by_erp_id=True, where=JDE_FILES)
        said = [f"Suppliers: {result['added']:,} added, {result['updated']:,} updated."]
    retired, subledger = store.retired_search_types(), store.holds_subledger_inactive()
    if held := sum(1 for row in rows if (subledger and row["inactive"]) or row["search_type"] in retired):  # D-352
        why = [*(["subledger inactive code I"] if subledger else []), *([f"search type {', '.join(retired)}"]
                                                                        if retired else [])]  # fmt: skip
        said.append(f"Held: {ui.plural(held, 'supplier')} JD Edwards has as inactive ({', or '.join(why)}).")
    if not subledger and (inactive := sum(1 for row in rows if row["inactive"])):
        said.append(f"Subledger inactive (code I): {ui.plural(inactive, 'supplier')}, not held, as the box to hold "
                    "them is not ticked; the code is shown on What is loaded.")  # fmt: skip
    types, classes = store.intercompany_codes()
    if group := sum(1 for row in info if row.get("gl_class") in classes or row.get("search_type") in types):  # D-353
        said.append(f"Companies of the group: {ui.plural(group, 'supplier')}, by their search type or G/L offset "
                    "class.")  # fmt: skip
    if people := left_types.get("E"):  # (D-349)
        said.append(f"Left out: {ui.plural(people, 'row')} of search type E (employees): AP Coder takes no employees.")
    for kind, count in left_types.items():
        if kind != "E":
            said.append(f"Left out: {ui.plural(count, 'row')} of search type {kind}, never taken.")
    return said + _duplicates_said(result)


# --- 6 to 9: the open purchase order lines, the payment terms, the tax areas (D-266), the companies (D-267) ----------

# read as a sheet with every column of its report: no column is picked
TABLE_CARDS = ("orders", "terms", "areas", "companies")


def tax_areas_of(store: Store) -> dict[str, dict[str, Any]]:
    """JD Edwards' tax areas as loaded on card 8 ({} when none are)."""
    try:
        table = json.loads(store.get_setting(jde_settings.TAX_AREAS_SETTING) or "{}")
    except ValueError:
        return {}
    return table if isinstance(table, dict) else {}


def _by_company(df: Any, column: str | None) -> str:
    """How many rows of each company a sheet has ("" without a company column, or of one company only): every row is
    loaded, each with its company (D-266)."""
    if not column or column not in df.columns:
        return ""
    counts = df[column].astype(str).str.strip().replace("", "(none)").value_counts()
    if len(counts) < 2:
        return ""
    return "Rows by company: " + ", ".join(f"{company} {count:,}" for company, count in sorted(counts.items())) + "."


def _order_rows(store: Store, df: Any) -> tuple[list[dict[str, Any]], int]:
    """The open purchase order lines of a sheet (``po.rows_from_records``), each PO's closed lines left out
    (``po.open_lines``), and how many rows had no PO number or description. An order in a foreign currency is read in
    it when the sheet has its foreign columns: a row with no base currency (a query of F4311 has none) takes its order
    company's (report 9, else Settings, JD Edwards E1: PO-LIN-30)."""
    columns = po_mod.map_columns([str(c) for c in df.columns])
    statuses = jde_settings.po_statuses(jde_settings.load(store))  # (a company's own closing statuses: PO-LIN-27)
    rows, skipped = po_mod.rows_from_records(df.to_dict("records"), columns, jde_settings.currencies_of(store),
                                             statuses)  # fmt: skip
    return po_mod.open_lines(rows), skipped


def load_orders(store: Store, frames: list[Any], close_missing: bool = False) -> list[str]:
    """Load the open purchase order lines of one sheet or several (split by company or year, D-266) as one file: an
    order in them replaces its lines, a line given twice counts once (a line: its order suffix and line number, a change
    order's line 1.000 another than its order's own). ``close_missing``: they are the whole pull (card 6's tick box,
    Load all's every sheet), so an open order of their companies and order types that they don't have is closed.
    ``ValueError`` when no line can be read."""
    rows: dict[tuple[str, ...], dict[str, Any]] = {}
    skipped = 0
    for df in frames:
        read, left = _order_rows(store, df)
        skipped += left
        for row in read:
            rows[(row["order_company"], row["order_type"], row["po_number"], row["order_suffix"], row["erp_line"] or
                  str(row["line_number"] or len(rows)))] = row  # fmt: skip
    if not rows:
        raise ValueError(f"No row has a PO number and a description ({ui.plural(skipped, 'row')} skipped): nothing "
                         "was loaded, the purchase orders are as they were.")  # fmt: skip
    # (the whole pull: an order of the companies and order types loaded that the file no longer has is closed, as it
    # closed in JD Edwards and aged out of report 6, gate PO-LIN-27; a part of a pull closes none, D-344)
    result = store.import_purchase_orders(list(rows.values()), actor=reviewer(), close_missing=close_missing)
    said = (
        f"Open purchase order lines: {result['added']} added, {result['updated']} updated "
        f"({ui.plural(result['orders'], 'order')} with {ui.plural(result['lines'], 'line')})"
        + (f"; {ui.plural(result['closed'], 'order')} no longer in the file closed" if result.get("closed") else "")
    )
    return [said + (f", {ui.plural(skipped, 'row')} skipped (no PO number or description, or a text line)." if skipped
                    else ".")]  # fmt: skip


def _table_of(card: str, df: Any) -> tuple[dict[str, dict[str, Any]], int]:
    records = df.to_dict("records")
    headers = [str(c) for c in df.columns]
    if card == "terms":
        return jde_table(records, match_columns(headers, JDE_TERMS_ALIASES))
    if card == "companies":
        return companies.company_table(records, match_columns(headers, companies.COMPANY_ALIASES))
    return jde_settings.tax_area_table(records, match_columns(headers, jde_settings.TAX_AREA_ALIASES))


TABLE_WHAT = {"terms": "terms code", "areas": "tax area", "companies": "company"}
TABLE_MANY = {"companies": "companies"}
TABLE_SETTING = {"terms": JDE_TERMS_SETTING, "areas": jde_settings.TAX_AREAS_SETTING,
                 "companies": companies.COMPANIES_SETTING}  # fmt: skip


def companies_said(table: dict[str, dict[str, Any]], store: Store | None = None) -> list[str]:
    """Each company of report 9 as its card says it: its name, currency and country, and whether it is checked for
    Canadian tax and why (``companies.worked_out``; with ``store``, as Settings may have turned it on or off:
    ``companies.canadian``, D-267)."""
    out = []
    for code, row in sorted(table.items()):
        checked, why = (
            companies.canadian(store, code)
            if store is not None and len(table) > 1
            else companies.worked_out(companies.Company(code, row["name"], row["currency"], row["country"]))
        )
        out.append(
            f"{code} {row['name']} · {row['currency'] or 'no currency'}, {row['country'] or 'no country'}: "
            + ("checked for Canadian tax" if checked else "not checked for Canadian tax")
            + f" ({why})"
        )
    return out


def load_table(store: Store, card: str, df: Any) -> list[str]:
    """Load JD Edwards' payment terms (``card`` "terms"), tax areas ("areas") or companies ("companies") of a sheet,
    replacing those loaded, and what that says. ``ValueError`` when no row can be read."""
    table, left = _table_of(card, df)
    what = TABLE_WHAT[card]
    if not table:
        raise ValueError(f"No {what} of this file can be read: nothing was loaded.")
    key = TABLE_SETTING[card]
    store.set_setting(key, json.dumps(table, sort_keys=True), actor=reviewer())
    store.log_event(TABLE_EVENT, actor=reviewer(), detail={"table": SPECS[CARDS[card][1][0]].key, "rows": len(table)})
    why = "no company or name, or JD Edwards' default company 00000" if card == "companies" else \
        f"no {what}, or no rate or days that read"  # fmt: skip
    out = f", {ui.plural(left, 'row')} left out ({why})." if left else "."
    said = [f"{CARDS[card][0]}: {ui.plural(len(table), what, TABLE_MANY.get(card, ''))} loaded{out}"]
    if card == "companies":
        said += companies_said(table)
        if len(table) > 1:
            said.append("Each invoice is now told which company it is for; one nothing decides is held for a person "
                        "to pick.")  # fmt: skip
    elif card == "terms":
        worked = [code for code, row in sorted(table.items()) if not jde_unsupported(row)]
        if worked:
            said.append(
                "A supplier's terms code now counts as its terms: "
                + "; ".join(f"{code or BLANK_CODE} {jde_words(table[code])}" for code in worked[:6])
                + ("…" if len(worked) > 6 else ".")
            )
        if apart := [
            f"{code or BLANK_CODE}: {jde_unsupported(table[code])}" for code in sorted(set(table) - set(worked))
        ]:
            more = f"; and {len(apart) - 6} more (listed on the card)" if len(apart) > 6 else ""
            said.append(f"Not worked out as JD Edwards does, so an invoice of these is due by the days to pay "
                        f"(Settings → Review) and says to check its due date: {'; '.join(apart[:6])}"
                        f"{more}.")  # fmt: skip
    else:
        said += jde_settings.tax_areas_compared(table, jde_settings.load(store)) or [
            "Every tax area Settings gives a province is one of JD Edwards', at the rate of its taxes."
        ]
    return said


def _table_look(store: Store, card: str, token: str) -> dict[str, Any]:
    """An uploaded sheet of open PO lines, payment terms or tax areas as it would be loaded, nothing written."""
    try:
        upload, df, _sheets = _card_sheet(card, token)
    except SheetError as exc:
        return {"problem": str(exc)}
    look = _look(card, token, upload.name, [str(c) for c in df.columns], count=len(df))
    look["sample"] = _sample(df, look["check"].found.values())
    if look["problem"] or df.empty:
        return {**look, "problem": look["problem"] or NO_ROWS}
    if card == "orders":
        if len(parts := df.attrs.get("report_sheets") or []) > 1:  # (the parts of one pull: B-3091)
            said = f"This workbook has its open PO lines on {len(parts)} sheets ({', '.join(parts)}): they are one "
            return {**look, "problem": said + "pull, which closes each open order of their companies and order types "
                    "that none of them has, so they load together, with Load all (All your JD Edwards reports in one "
                    "workbook, above). This card reads one sheet: nothing was loaded."}  # fmt: skip
        rows, skipped = _order_rows(store, df)
        orders = {(row["order_company"], row["order_type"], row["po_number"]) for row in rows}
        said = [
            f"{ui.plural(len(rows), 'open line')} of {ui.plural(len(orders), 'order')} to load"
            + (f"; {ui.plural(skipped, 'row')} without a PO number or description left out." if skipped else ".")
        ]
        said += [line for line in [_by_company(df, look["check"].found.get("order_company"))] if line]
        if missing := store.open_orders_missing(rows):  # (closed only when the person says it is the whole pull)
            said.append(f"{ui.plural(missing, 'open order')} of its companies and order types "
                        f"{'is' if missing == 1 else 'are'} not in this file: closed only if you tick that it is the "
                        "whole pull, as a pull too big for one file is loaded one part at a time.")  # fmt: skip
        return {
            **look,
            "kept": len(rows),
            "orders": len(orders),
            "said": said,
            "problem": "" if rows else "No row has a PO number and a description: nothing can be loaded.",
        }
    table, left = _table_of(card, df)
    said = [
        f"{ui.plural(len(table), TABLE_WHAT[card], TABLE_MANY.get(card, ''))} to load"
        + (f", {ui.plural(left, 'row')} left out." if left else ".")
    ]
    if card == "areas" and table:
        said += jde_settings.tax_areas_compared(table, jde_settings.load(store))
    if card == "companies" and table:
        said += companies_said(table)
    return {**look, "kept": len(table), "said": said, "problem": "" if table else "No row of this file can be read."}


@router.post(HERE + "/{card}/upload-table")
async def table_upload(request: Request, card: str, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    if card not in TABLE_CARDS:
        raise HTTPException(status_code=404, detail="No such card.")
    token, problem = await receive_sheet(file, accept=None)
    if problem:
        return refuse(problem)
    return done(request, _shown(card, token))


@router.post(HERE + "/{card}/load-table")
async def table_load(request: Request, card: str, token: str = Form(""), close_missing: str = Form("")) -> JSONResponse:
    if card not in TABLE_CARDS:
        raise HTTPException(status_code=404, detail="No such card.")
    return await run_in_threadpool(_table_load, request, card, token, close_missing == "1")


@one_connection
def _table_load(request: Request, card: str, token: str, close_missing: bool = False) -> JSONResponse:
    """Load the uploaded sheet as its card showed it: only one that is its report with every column it needs; open PO
    lines told to be the whole pull (``close_missing``) close the open orders they don't have."""
    store = get_store(request)
    if get_upload(token) is None:
        return refuse(_gone(token))
    look = _table_look(store, card, token)
    if look.get("problem"):
        return refuse(look["problem"])
    _upload, df, _sheets = _card_sheet(card, token)
    try:
        said = load_orders(store, [df], close_missing) if card == "orders" else load_table(store, card, df)
    except ValueError as exc:
        return refuse(str(exc))
    drop_upload(token)
    _loaded(token)
    return _said(request, card, said)


# --- All the reports in one workbook (D-266: pages/jde_workbook.py) -------------------------------------------------


def _workbook_look(store: Store, token: str) -> dict[str, Any] | None:
    from ap_coder.web.pages import jde_workbook

    return jde_workbook.look(store, token)


# --- 4: the past invoice coding (the Transaction Journal) -----------------------------------------------------------


def gl_lines_csv(content: bytes, name: str, sheet: str = "") -> bytes | None:
    """The G/L lines of the vouchers as a table (D-266) in a workbook's sheet ``sheet`` (else the first that is
    them), as the CSV the journal's reader reads (``journal.sheet_csv``, its rows from the header on, a row at a time
    within the workbook reader's bounds); None when no sheet is them or the workbook cannot be read."""
    try:
        for title, head in chart_file.sheet_heads(content, name):
            at = journal.flat_header([_cells(row) for row in head])[1]
            if at is not None and sheet in ("", title):
                rows = chart_file.read_rows(content, name, title)
                return journal.sheet_csv(row for n, row in enumerate(rows) if n >= at)
    except chart.ChartError:
        return None
    return None


@router.post(HERE + "/journal/upload")
async def journal_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    name = Path(file.filename or "journal.csv").name
    content = await read_capped(file)
    if content is None:
        return refuse(TOO_BIG)
    if not content:
        return refuse(EMPTY)
    if name.lower().endswith(".xlsx") and (lines := await run_in_threadpool(gl_lines_csv, content, name)):
        return done(request, _shown("journal", learning.keep_journal(name, lines)))  # (the G/L lines, D-266)
    if not looks_like_journal(content) and not journal.is_gl_lines(content):
        known = await run_in_threadpool(_known_report, name, content)
        if known is import_specs.JOURNAL:
            return refuse(JOURNAL_XLSX)
        return refuse(journal_cmd.NOT_A_JOURNAL + (f" It looks like {known.report}: load it under {_where(known)}."
                                                   if known else ""))  # fmt: skip
    return done(request, _shown("journal", learning.keep_journal(name, content)))


@router.post(HERE + "/journal/load")
async def journal_load(request: Request, token: str = Form(""), anyway: str = Form("")) -> JSONResponse:
    return await run_in_threadpool(_journal_load, request, token, bool(anyway))


@one_connection
def _journal_load(request: Request, token: str, anyway: bool) -> JSONResponse:
    """Load the uploaded journal as its summary showed it (the payable and tax objects saved, or worked out from
    the file; Learning has the boxes to change them)."""
    kept = learning.get_journal(token)
    if kept is None:
        return refuse(_gone(token))
    name, data = kept
    outcome, said = journal_cmd.load(get_store(request), data, name, anyway=anyway, actor=reviewer())
    if outcome in (journal_cmd.REFUSED, journal_cmd.DIFFERS):
        return refuse(said[-1])
    current_store().drop_ephemeral(learning.JOURNAL_KIND, token)
    _loaded(token)
    return _said(request, "journal", [line.strip() for line in said])


@router.post(HERE + "/journal/forget")
def journal_forget(request: Request, file_id: str = Form(...)) -> JSONResponse:
    forgotten, said = journal_cmd.forget(get_store(request), file_id, actor=reviewer())
    if not forgotten:
        return refuse("That journal is not loaded any more.")
    return done(request, _url("journal"), said)


# --- 5: the vouchers already in JD Edwards --------------------------------------------------------------------------


@router.post(HERE + "/vouchers/upload")
async def vouchers_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    token, problem = await receive_sheet(file, accept=None, keep=_keep_vouchers)
    if problem:
        return refuse(problem)
    return done(request, _shown("vouchers", token))


@router.post(HERE + "/vouchers/load")
async def vouchers_load(request: Request, token: str = Form(""), replace: str = Form(""),
                        whole: str = Form("")) -> JSONResponse:  # fmt: skip
    return await run_in_threadpool(_vouchers_load, request, token, bool(replace), bool(whole))  # 600,000 rows


@one_connection
def _vouchers_load(request: Request, token: str, replace: bool, whole: bool) -> JSONResponse:
    """Load the uploaded voucher list as Exports loads it (``exports.load_vouchers``): its vouchers added, or
    replacing the list (never for a list that may be cut short), the ones it shows at 0.00 taken off, and with
    ``whole`` (the grid not filtered) the ones of its period it no longer shows."""
    store = get_store(request)
    kept = _kept_vouchers(token)
    if kept is None:
        return refuse(_gone(token))
    if problem := _judge("vouchers", kept["headers"])["problem"]:
        return refuse(problem)
    if not kept["count"] or not kept["columns"]:  # (the header check found its columns: the reader finds the same)
        return refuse(NO_ROWS)
    used = list(dict.fromkeys(kept["columns"].values()))
    items = [dict(zip(used, item, strict=True)) for item in kept["items"]]
    rows, read = named_vouchers(store, items, kept["columns"])
    refusal, left = load_vouchers(store, rows, read, replace=replace, whole=whole)
    if refusal:
        return refuse(refusal)
    current_store().drop_ephemeral(VOUCHERS_KIND, token)
    _loaded(token)
    gone = vouchers_left_said(left, whole, read)
    total = store.erp_register_count()
    return _said(request, "vouchers", [registers.vouchers_said(read), *([gone] if gone else []),
                                       f"{ui.plural(total, 'voucher')} of JD Edwards known now."])  # fmt: skip
