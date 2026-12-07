"""JD Edwards files: all of JD Edwards' reports in one workbook, a sheet each (D-266), as the pilot tester queries them
in ReportsNow by the build sheet: one upload at the top of the page instead of one a card.

Each sheet is told by its column names (``import_specs.workbook_report``: its header row may be under title rows), and
read a row at a time within the workbook reader's bounds (``core/chart_file``). The page shows, before anything is
kept, each sheet with the report it was recognised as, its rows (and how many of each company), the columns found
and the ones missing (``look``); a sheet that is none of the reports is listed and never guessed at, and two sheets of
a report that is replaced whole (the payment terms, the tax areas, the companies, the AAIs, the fiscal date patterns)
are both left out, said. Several sheets of the supplier ledger or of the G/L lines (split by company, period or part)
are one table, loaded as ``jde import`` loads its parts (``TOGETHER``): a voucher's rows in two sheets are kept as the
same rows in one sheet are. Several sheets of the supplier master are loaded one after the other, an overlap counted
once; so are the business units split by company (each replaces its companies' rows, D-267: a company in two of them
leaves both out). The chart's sheets are
one load (D-272): read and checked in full, then swapped in once, a company split across them loaded whole.

"Load all" loads every sheet that can be, in the order the cards depend on each other (``ORDER``), through each card's
own loader (``jde_files``, ``ops/chart_cmd``, ``ops/journal_cmd``); a sheet that cannot be loaded is said, and the
others are loaded all the same. Each card's own upload stays.

Several CSV files of a pull in one upload (``CSV_MOST`` at most) take the same table, a row a file, and the same Load
all, read as ``jde import`` reads a folder (``ops/jde_import``: ``discover`` tells each file by its columns and puts the
parts of one table together, ``run`` loads them in its order with its default, upsert: an open PO line's order of no
part is not closed, D-376). They are kept zipped as one upload until loaded.
"""

from __future__ import annotations

import io
import json
import secrets
import sqlite3
import zipfile
from pathlib import Path
from typing import Any

from fastapi import File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from ap_coder.core import chart, import_lock, ui
from ap_coder.core.store import Store, dialect
from ap_coder.core.store.chart import ChartCutShort
from ap_coder.erp import import_specs
from ap_coder.erp.import_specs import SPECS
from ap_coder.ops import jde_dates, jde_import, jde_loads
from ap_coder.ops.jde_loads import (
    ORDER,
    MergedInPart,
    TableShort,
    _frame,
    _load_sheet,
    closes_too_many,
    load_orders,
    orders_closing,
    survey,
)
from ap_coder.web import errors, files
from ap_coder.web.core import current_store, done, get_store, one_connection, page_router, refuse, reviewer
from ap_coder.web.files import EMPTY, NO_ROWS, TOO_BIG, bank_refusal, drop_upload, get_upload, keep_upload, read_capped
from ap_coder.web.pages import jde_files

router = page_router()

KIND = "jde-workbook"  # a workbook as surveyed at its upload: its sheets, their reports and rows
CARD = "workbook"
WHOLE = ("payment_terms", "tax_areas", "companies", "aai", "fiscal")
# Loaded in parts, a sheet each (the business units split by company, D-267): no company in two of its sheets. The
# chart's sheets are one load, read in full and swapped in once (a company split across them loaded whole, D-272).
PARTS = ("units",)
NOT_XLSX = ("Upload the workbook as Excel saves it (.xlsx), a sheet for each report, or the reports' CSV files "
            "together (.csv).")  # fmt: skip
CSV_MOST = files._MAX  # the CSV files of one upload at most (a larger pull: ``python -m ap_coder jde import FOLDER``)
CSV_BYTES = 4 * files._MAX_BYTES  # all of them together at most
TOO_MANY = (f"Upload at most {CSV_MOST} CSV files, of {CSV_BYTES // (1024 * 1024)} MB together, at once. A larger pull "
            "is loaded from its folder on the command line: python -m ap_coder jde import FOLDER.")  # fmt: skip
NOT_ONE = "None of the reports: not loaded."
# AP Coder's own temporary folders of an upload's CSV files, told by their name: one Windows would not delete (a file
# held by an antivirus, B-3197) is tried again when the next upload, Load all or import starts, once older than the
# longest load (``LEFT_FOR`` seconds), so one still in use is never touched, with ``jde import``'s own (B-3238)
TEMP_PREFIX = jde_import.PAGE_TEMP
LEFT_FOR = jde_import.LEFT_FOR
# (Load all closing more open orders than its PO sheets list: a part of the pull missing, as ``jde import``'s, B-3236)
CLOSES = (
    "Load all would close {closed} of the purchase order sheets' companies and order types, more than the {listed} "
    "they list, so a part of the pull may be missing. Nothing was loaded or closed. Check that the sheets hold the "
    "whole pull, or tick Close them all the same and click Load all again."
)


def _verdicts(sheets: list[dict[str, Any]], store: Store) -> list[dict[str, Any]]:
    """Each sheet as the page shows it: its report (title and card), the columns found and missing, why it is not
    loaded ("" when it is), and a note on a CSV file of column names alone (``_no_rows``)."""
    times = {key: sum(1 for s in sheets if s["key"] == key) for key in {s["key"] for s in sheets}}
    rows = {key: sum(s["rows"] for s in sheets if s["key"] == key and not s.get("problem")) for key in times}
    out = []
    for sheet in sheets:
        key, spec = sheet["key"], SPECS.get(sheet["key"] or "")
        view = {**sheet, "report": spec.title if spec else "", "card": spec.card if spec else "", "found": [],
                "missing": [], "problem": "", "note": ""}  # fmt: skip
        if key is None:
            view["problem"] = sheet.get("problem") or NOT_ONE
        elif sheet.get("csv"):  # (a CSV file of an upload: told and checked as ``jde import`` does, parts as one)
            result = import_specs.check(spec, sheet["headers"]) if spec and sheet["headers"] else None
            view["found"] = [c.label for c in spec.columns if c.field in result.found] if result else []
            view["missing"] = [f"{c.header} ({c.label.lower()})" for c in (*result.missing, *result.none_of)
                               ] if result else []  # fmt: skip
            view["problem"] = sheet["problem"]
            if not view["problem"] and not rows[key]:  # (its report's files all of column names alone)
                view["problem"], view["note"] = _no_rows(store, key)
            view["report"] = view["report"] or import_specs.VOUCHER_GRIDS.get(key, "")
        elif spec is None:  # a voucher's own grid
            view["problem"] = import_specs.elsewhere(key)
            view["report"] = import_specs.VOUCHER_GRIDS[key]
        else:
            result = import_specs.check(spec, sheet["headers"])
            view["found"] = [c.label for c in spec.columns if c.field in result.found]
            view["missing"] = [f"{c.header} ({c.label.lower()})" for c in (*result.missing, *result.none_of)]
            view["problem"] = result.problem() or ("" if sheet["rows"] else NO_ROWS)
            if key in WHOLE and times[key] > 1 and not view["problem"]:
                view["problem"] = (f"{times[key]} sheets are {spec.report}, which is replaced whole: neither is "
                                   "loaded. Keep the one to load and upload the workbook again.")  # fmt: skip
            twice = sorted(_in_two(sheets, sheet)) if key in PARTS and times[key] > 1 else []
            if twice and not view["problem"]:  # (each sheet replaces its companies': a company in two, one lost)
                view["problem"] = (f"Company {', '.join(twice)} is in another sheet of {spec.report} too, and each "
                                   "sheet replaces its companies' rows: neither is loaded. Keep each company in one "
                                   "sheet and upload the workbook again.")  # fmt: skip
        view["by_company"] = ", ".join(f"{co} {n:,}" for co, n in sorted(sheet["companies"].items()))
        out.append(view)
    return out


def _no_rows(store: Store, key: str) -> tuple[str, str]:
    """(why not loaded, else a note) of a report whose CSV files hold their column names alone, as Load all's ``jde
    import`` decides it (``run``, B-3472, B-3480): a table loaded before, nothing changed; open PO lines or receipts
    never loaded, none; any other set-up table never loaded, not loaded; the suppliers, vouchers and past coding,
    nothing to load, said as the load says it (nothing changed, or none loaded before)."""
    if key in jde_import.NO_ROW_TAKEN:
        return "", jde_import.NO_ROW_CHANGED if jde_import._holds(store, key) else jde_import.NO_ROW_NONE
    if key not in jde_import.NO_ROW_REFUSED:
        return "", ""
    if jde_import._holds(store, key):
        return "", jde_import.NO_ROW_CHANGED
    if key in jde_import.MAY_HAVE_NONE:
        return "", jde_import.NO_ROW_NONE
    return jde_import.NO_ROW_FIRST.format(what=jde_import.NO_ROW_REFUSED[key]), ""


def _in_two(sheets: list[dict[str, Any]], sheet: dict[str, Any]) -> set[str]:
    """The companies of ``sheet`` that another sheet of its report has too."""
    others = {co for s in sheets if s is not sheet and s["key"] == sheet["key"] for co in s["companies"]}
    return set(sheet["companies"]) & others


def look(store: Store, token: str) -> dict[str, Any] | None:
    """The uploaded workbook as the page shows it before anything is kept (None when it is no longer kept)."""
    kept = current_store().ephemeral(KIND, token)
    if kept is None:
        return None
    surveyed = json.loads(kept)
    sheets = _verdicts(surveyed["sheets"], store)
    loads = [s for s in sheets if not s["problem"]]
    closes, listed = _closes(store, surveyed, loads)
    return {"token": token, "name": surveyed["name"], "sheets": sheets, "loads": len(loads),
            "reports": len({s["key"] for s in loads}), "loading": _being_loaded(token),
            "csv": bool(surveyed.get("csv")), "closes": closes, "listed": listed,
            "ask": closes_too_many(closes, listed)}  # fmt: skip


def _closes(store: Store, surveyed: dict[str, Any], loads: list[dict[str, Any]]) -> tuple[int, int]:
    """(how many open orders Load all closes, as its PO sheets are the whole pull (D-361), how many orders they list):
    said before it loads, and asked about above ``closes_too_many``'s share (B-3236). A pull's CSV files close none
    (``jde import``'s default)."""
    orders = [s for s in loads if s["key"] == "purchase_orders"]
    upload = get_upload(surveyed.get("upload")) if orders and not surveyed.get("csv") else None
    if upload is None:
        return 0, 0
    return orders_closing(store, [_frame(upload.content, upload.name, s) for s in orders])


def _tidy() -> None:
    """Delete the temporary folders an earlier upload, Load all or import left (``jde_import.tidy``): they hold a
    company's files."""
    jde_import.tidy()


def _being_loaded(token: str) -> bool:
    return current_store().ephemeral("lease", jde_files.LOADING + token) is not None


@router.post(jde_files.HERE + "/workbook/upload")
async def workbook_upload(request: Request, file: list[UploadFile] = File(...)) -> JSONResponse:  # noqa: B008
    """Keep an uploaded workbook, or several CSV files, and show what each sheet or file is, nothing loaded yet."""
    names = [Path(each.filename or "").name for each in file]
    if len(file) > 1 or names[0].lower().endswith(".csv"):
        return await _csv_upload(request, file, names)
    name = names[0]
    if not name.lower().endswith(".xlsx"):
        return refuse(NOT_XLSX)
    content = await read_capped(file[0])
    if content is None:
        return refuse(TOO_BIG)
    if not content:
        return refuse(EMPTY)
    return await run_in_threadpool(_keep, request, name, content)


@one_connection
def _keep(request: Request, name: str, content: bytes) -> JSONResponse:
    _tidy()
    if refusal := bank_refusal(name, content):  # (a sheet of bank accounts, or bank columns on any: never kept, D-353)
        return refuse(refusal)
    try:
        surveyed = survey(content, name)
    except chart.ChartError as exc:
        return refuse(f"Not loaded: {exc}")
    surveyed["upload"] = keep_upload(name, content)
    kept = json.dumps(surveyed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    token = current_store().keep_ephemeral(KIND, kept, jde_files.SAID_TTL, keep=2)
    return done(request, f"{jde_files.HERE}?{CARD}={token}#{CARD}-summary")


async def _csv_upload(request: Request, given: list[UploadFile], names: list[str]) -> JSONResponse:
    """Several CSV files (or one): each read within the upload's size limit, then surveyed as a pull's files."""
    if not all(name.lower().endswith(".csv") for name in names):
        return refuse(NOT_XLSX)
    if len(given) > CSV_MOST:
        return refuse(TOO_MANY)
    read: list[tuple[str, bytes]] = []
    for name, each in zip(names, given, strict=True):
        content = await read_capped(each)
        if content is None:
            return refuse(f"{name}: {TOO_BIG}")
        if not content:
            return refuse(f"{name}: {EMPTY}")
        read.append((name, content))
        if sum(len(content) for _name, content in read) > CSV_BYTES:
            return refuse(TOO_MANY)
    if len(read) == 1 and (refusal := await run_in_threadpool(bank_refusal, *read[0])):  # (never kept: D-353)
        return refuse(refusal)
    return await run_in_threadpool(_keep_csvs, request, read)


def _unpacked(folder: str, read: list[tuple[str, bytes]]) -> list[Path]:
    """The files written in ``folder`` under their names (one given twice: numbered), in the order given."""
    out: list[Path] = []
    for n, (name, content) in enumerate(read, 1):
        path = Path(folder) / name
        if path.exists():
            path = path.with_name(f"{path.stem} ({n}){path.suffix}")
        path.write_bytes(content)
        out.append(path)
    return out


@one_connection
def _keep_csvs(request: Request, read: list[tuple[str, bytes]]) -> JSONResponse:
    """Survey the CSV files as ``jde import`` tells a pull's files (``discover``): a row a file, the report it is, its
    column names and rows; a file that is none of them, or a copy of another, with why. The reports' files alone are
    kept, zipped as one upload: a file of no report (anything else) never is (B-3431), what ``discover`` said of it
    kept for Load all to say again (``left``); a file holding supplier bank accounts (``bank_refusal``: a bank file, a
    supplier list widened with bank columns) is not even written to the temporary folder, said on its row and by Load
    all (D-353)."""
    _tidy()
    refused = {name: why for name, content in read if (why := bank_refusal(name, content))}
    with jde_import.in_use(TEMP_PREFIX) as folder:  # (held: B-3197)
        paths = _unpacked(folder, [(name, content) for name, content in read if name not in refused])
        parts, said = jde_import.discover([folder])
        said = [_page_words(line, "files") for line in said] + list(refused.values())
        told = {part.path.name: part for part in parts}
        sheets = [{"title": name, "key": None, "at": 0, "headers": [], "rows": 0, "companies": {}, "csv": True,
                   "problem": why} for name, why in refused.items()]  # fmt: skip
        for path in paths:
            part = told.get(path.name)
            why = next((line.split(": ", 1)[1] for line in said if line.startswith(f"{path.name}: ")), "")
            sheets.append({"title": path.name, "key": part.key if part else None, "at": part.at if part else 0,
                           "headers": part.headers if part else [], "rows": jde_import._rows_in(part) if part else 0,
                           "companies": {}, "csv": True,
                           "problem": part.problem if part else why or NOT_ONE_FILE})  # fmt: skip
        sheets.sort(key=lambda sheet: jde_import._name_order(Path(sheet["title"])))
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as book:
            for path in [path for path in paths if path.name in told]:
                book.write(path, path.name)
    surveyed = {"name": f"{len(read)} CSV files" if len(read) > 1 else read[0][0], "csv": True, "sheets": sheets,
                "left": said, "upload": keep_upload("pull.zip", packed.getvalue())}  # fmt: skip
    kept = json.dumps(surveyed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    token = current_store().keep_ephemeral(KIND, kept, jde_files.SAID_TTL, keep=2)
    return done(request, f"{jde_files.HERE}?{CARD}={token}#{CARD}-summary")


@router.post(jde_files.HERE + "/workbook/load")
async def workbook_load(request: Request, token: str = Form(""), close_anyway: str = Form("")) -> JSONResponse:
    # (a year of every report: a minute or two)
    return await run_in_threadpool(_load_all, request, token, close_anyway == "1")


@one_connection
@import_lock.loading(store_of=lambda request, *_a, **_k: get_store(request), who_of=lambda *_a, **_k: reviewer())
def _load_all(request: Request, token: str, close_anyway: bool = False) -> JSONResponse:
    """Load every sheet the workbook's summary showed as loadable, in ``ORDER``: what each said, a sheet that could
    not be loaded with why. The open PO lines of several sheets are one load (an order's lines replace its own), and
    so are the chart's (one swap, D-272). PO sheets that would close more open orders than they list load nothing
    unless the person ticked ``close_anyway`` (B-3236)."""
    _tidy()
    store, seen = get_store(request), look(get_store(request), token)
    surveyed = json.loads(current_store().ephemeral(KIND, token) or b"{}")
    upload = get_upload(surveyed.get("upload"))
    if seen is None or upload is None:
        return refuse(jde_files._gone(token))
    sheets = [s for s in seen["sheets"] if not s["problem"]]
    if not sheets:
        return refuse("No sheet of this workbook can be loaded: each says why.")
    if seen["ask"] and not close_anyway:
        return refuse(CLOSES.format(closed=ui.plural(seen["closes"], "open order"),
                                    listed=ui.plural(seen["listed"], "order")))  # fmt: skip
    owner = secrets.token_urlsafe(8)
    if not current_store().take_lease(jde_files.LOADING + token, owner, jde_files.LOADING_MOST):
        return refuse(jde_files.BEING_LOADED)
    if surveyed.get("csv"):
        try:
            said, failed = _load_csvs(store, upload.content, len(seen["sheets"]))
            said += [f"Not loaded: {line}" for line in surveyed.get("left", [])]  # (left out of the upload kept)
        finally:
            current_store().drop_lease(jde_files.LOADING + token, owner)
        current_store().drop_ephemeral(KIND, token)
        drop_upload(surveyed["upload"])
        jde_files._loaded(token)
        nones = [s["title"] for s in seen["sheets"] if s["key"] is None]  # (said "Not loaded: " above: B-3533)
        return jde_files._said(request, CARD, said, failed + [name for name in nones if name not in failed])
    loaded, more, tried, kept = 0, [], [], []
    try:
        for key in ORDER:
            mine = [s for s in sheets if s["key"] == key]
            if key == "chart" and len(mine) > 1:
                mine = [{**mine[0], "title": ", ".join(s["title"] for s in mine), "parts": [s["title"] for s in mine],
                         "sheets": len(mine)}]  # fmt: skip
            if key in TOGETHER and len(mine) > 1:  # (a voucher's rows in two sheets: one table, as jde import's)
                mine = [{**mine[0], "title": ", ".join(s["title"] for s in mine), "together": mine,
                         "sheets": len(mine)}]  # fmt: skip
            if key == "purchase_orders" and mine:
                frames = [_frame(upload.content, upload.name, s) for s in mine]
                mine = [{**mine[0], "title": ", ".join(s["title"] for s in mine), "frames": frames,
                         "sheets": len(mine)}]  # fmt: skip
            for sheet in mine:
                tried.append(sheet["title"])
                try:
                    if key == "purchase_orders":  # (D-361)
                        lines = load_orders(store, sheet["frames"], close_missing=True, actor=reviewer())
                    elif "together" in sheet:
                        lines = _load_together(store, key, upload.name, upload.content, sheet["together"])
                    else:
                        lines = _load_sheet(store, key, upload.content, upload.name, sheet, reviewer())
                except MergedInPart as exc:  # (a voucher list's parts before it kept: loaded again, it finishes)
                    errors.record(request, exc.__cause__)
                    more.append(f"{sheet['title']} ({sheet['report']}): {exc}")
                    continue
                except sqlite3.OperationalError as exc:  # (the database busy past the wait: B-3417)
                    if not dialect.busy(exc):
                        raise
                    more.append(f"{sheet['title']} ({sheet['report']}): not loaded. {BUSY_SHEET}")
                    continue
                except TableShort as exc:  # (a part of the report, or a refresh: J-95)
                    more.append(f"{sheet['title']} ({sheet['report']}): not loaded. {exc} {SHORT_SHEET}")
                    continue
                except ChartCutShort as exc:  # (the chart or the business units: said in the page's words, D-272)
                    more.append(f"{sheet['title']} ({sheet['report']}): not loaded: {exc.why}. "
                                + CUT_SHORT_SHEET.format(card=sheet["card"]))  # fmt: skip
                    continue
                except (ValueError, files.SheetError) as exc:  # (a ChartError too; said once: B-3518)
                    more.append(f"{sheet['title']} ({sheet['report']}): not loaded. {jde_import.unlabelled(str(exc))}")
                    continue
                loaded += sheet.get("sheets", 1)
                kept.append(sheet["title"])
                more += [f"{sheet['title']} ({sheet['report']}): {lines[0]}", *lines[1:]]
    finally:
        current_store().drop_lease(jde_files.LOADING + token, owner)
    # (a report's sheet the preview refused: not loaded either, said with the preview's reason; a sheet of no report
    # is said by the preview alone)
    refused = [s for s in seen["sheets"] if s["problem"] and s["key"]]
    more += [f"{s['title']} ({s['report']}): {s['problem']}" for s in refused]
    left = len(sheets) - loaded + len(refused)
    said = [
        f"Loaded {ui.plural(loaded, 'sheet')} of {upload.name}"
        + (f"; {ui.plural(left, 'sheet')} could not be loaded (each says why below)." if left else ".")
    ]
    current_store().drop_ephemeral(KIND, token)
    drop_upload(surveyed["upload"])
    jde_files._loaded(token)
    return jde_files._said(
        request, CARD, said + more, [title for title in tried if title not in kept] + [s["title"] for s in refused]
    )


# (a sheet whose write waited for another program's past the database's busy timeout: its transaction kept nothing)
BUSY_SHEET = (
    "The database was busy with another change (another program writing to it, or AP Coder itself) for "
    "longer than AP Coder waits: what this sheet was writing then was not kept. Load the workbook again in "
    "a minute."
)
# (a sheet of the payment terms, tax areas, companies, AAIs or fiscal date patterns of under half the rows loaded)
SHORT_SHEET = (
    "Load the whole report, or load this sheet on its own card and tick Replace them all the same if this "
    "is what JD Edwards has now."
)
# (the chart or the business units refused as cut short, D-272: its card offers Load anyway, B-2832)
CUT_SHORT_SHEET = (
    "Load the whole report, or, if this is what JD Edwards has now, load it on its own card ({card}), where "
    "someone who may change the settings can click Load anyway."
)
# The reports whose sheets are one table, loaded as ``jde import`` loads its parts: a voucher's (or a G/L document's)
# rows in two sheets, as a pull split by company or period puts them, kept as the same rows in one sheet are.
TOGETHER = ("vouchers", "gl_lines")


def _load_together(store: Store, key: str, name: str, content: bytes, sheets: list[dict[str, Any]]) -> list[str]:
    """Several sheets of the voucher list or of the G/L lines loaded as one table by ``jde import`` (``run``, its
    default upsert), the workbook read a row at a time from a temporary copy: what it said; ``ValueError`` when it
    could not be loaded."""
    with jde_import.in_use(TEMP_PREFIX) as folder:  # (held: B-3197)
        path = Path(folder) / Path(name).name  # (its name, as each sheet's load names it)
        path.write_bytes(content)
        parts = [jde_import.Part(path, key, s["headers"], s["at"], sheet=s) for s in sheets]
        result = jde_import.run(store, parts, actor=reviewer(), anyway=jde_dates.PAGE_ANYWAY)
    ((label, table),) = result["tables"].items()
    if not table["loaded"]:  # (said under the sheets' own "not loaded.", without the command's: once)
        raise ValueError(" ".join(_page_words(line.removeprefix(f"{label}: not loaded. "), "workbook")
                                  for line in table["warnings"]))  # fmt: skip
    return [_page_words(line, "workbook") for line in [*table["said"], *table["warnings"]]]


def _load_csvs(store: Store, content: bytes, files_given: int) -> tuple[list[str], list[str]]:
    """Load the CSV files of an upload (kept zipped) as ``jde import`` loads a folder of them (``discover``, ``run``):
    (what it said, a table a line, then each table's own lines and the files that are none of the reports; the files
    of the tables not loaded)."""
    with jde_import.in_use(TEMP_PREFIX) as folder:  # (held: B-3197)
        with zipfile.ZipFile(io.BytesIO(content)) as book:
            book.extractall(folder)
        parts, unknown = jde_import.discover([folder])
        result = jde_import.run(store, parts, unknown=unknown, actor=reviewer(), anyway=jde_dates.PAGE_ANYWAY)
    tables = result["tables"].values()
    loaded, failed = sum(1 for t in tables if t["loaded"]), sum(1 for t in tables if not t["loaded"])
    head = f"Loaded {ui.plural(loaded, 'report')} of {ui.plural(files_given, 'CSV file')}"
    head += f"; {ui.plural(failed, 'report')} could not be loaded (each says why below)." if failed else "."
    left = [name for t in tables if not t["loaded"] for name in t["files"]]
    return [head, *(_page_words(line.strip(), "files") for line in jde_import.report_lines(result))], left


# (open PO lines without their line numbers for orders kept with them, by Load all of CSV files: B-3519)
UNNUMBERED_LOAD_ALL = (
    "Put the Line Number column back in the report and pull it again, or load the open PO lines as the whole pull, "
    "which makes each order's lines the ones it lists: one file on card 6 as The whole pull, or several as the sheets "
    "of one workbook by Load all."
)
# (a table whose write waited for another program's past the database's busy timeout, as jde_import.BUSY says it)
BUSY_TABLE = (
    "The database was busy with another change (another program writing to it, or AP Coder itself) for longer "
    "than AP Coder waits: what this table was writing then was not kept. Load the {what} again in a minute."
)


# (a file of Load all's CSV files that is none of the reports, as jde_import.NOT_ONE says it of the command's)
NOT_ONE_FILE = "none of JD Edwards' reports this page loads: its column names are no report's."


def _page_words(line: str, what: str) -> str:
    """A line ``jde import`` said, with what it tells a person to do on the command line said as the page does it:
    the {what} ("files", "workbook") loaded again in a minute, the open PO lines loaded as the whole pull here, a
    whole set-up table loaded on its card, a file of no report one of none this page loads."""
    return (line.replace(jde_loads.UNNUMBERED_COMMAND, UNNUMBERED_LOAD_ALL)
            .replace(jde_loads.UNNUMBERED_TAKEN, jde_loads.UNNUMBERED_TAKEN_PAGE)
            .replace(jde_loads.MERGED_KEPT, jde_loads.MERGED_KEPT_PAGE)
            .replace(jde_import.NOT_ONE, NOT_ONE_FILE)
            .replace(jde_import.BUSY, BUSY_TABLE.format(what=what))
            .replace(jde_import.DATES_BUSY, jde_loads.DATES_NOT_KEPT))  # fmt: skip
