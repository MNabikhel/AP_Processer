"""``python -m ap_coder jde import PATH...`` (D-365): a pull of JD Edwards' tables loaded in one go, each report as
the JD Edwards files page loads it (``ops/jde_loads``), from the console or a scheduled task.

A pull comes as many files: CSV files of at most 10,000 rows each, one table in several parts
(``F0911_00210_P01.csv``, ``..._P02.csv``), and workbooks (``.xlsx``, a report a sheet, surveyed as the page's
workbook is). A folder gives every ``.csv`` and ``.xlsx`` in it (``discover``). Each file is told by its column
names (``import_specs.workbook_report``); its name's JD Edwards table (``REPORTS``' ``prefixes``) only breaks a tie
or names one the columns don't, and it loads only when ``import_specs.check`` finds every column it needs. The parts
of one table are one table, in the order of their names, a voucher cut across two of them read whole.

The reports load in ``ORDER``, the order the page's cards depend on each other. One that fails is said, with how
much of it was loaded before it stopped; the tables loaded before it stay loaded, and the rest are loaded all the
same (as the workbook's Load all does).

* Read whole: the companies, the fiscal date patterns, the AAIs, the payment terms and the tax areas (replaced whole:
  small tables), the chart and the business units (``chart_cmd.import_files``, within the chart reader's own bounds:
  the chart one swap, D-272; each company's business units replacing its own, D-267, their parts put together first),
  and the open purchase order lines, one load across all their files because an order's lines replace its own
  (memory: the PO lines).
* Streamed, memory bounded whatever the file's size: the supplier master (by supplier number), the voucher list (by
  company, document type and document) and the G/L lines (and their G/L date). A CSV is read a row at a time and
  loaded in chunks of ``--chunk-rows`` rows at most (5,000), each cut only where the group changes, so a voucher is
  never split. The rows are read twice: once to count them and see that each group's rows are together (a group
  seen again further on refuses that table before anything of it is written: "sort the pull by ..."), once to load.
  The G/L lines' chunks are each a journal file of their own ("<file> (rows a-b)", ``journal_cmd.load``): a
  document voided in a later chunk, file or run takes the original out of the learning by the journal's own voids
  (B-3107), and the same chunk again adds nothing. A voucher kept from an earlier pull with the same lines is not
  stored again, and one whose lines changed since replaces what was kept (B-3175), so a rolling window pulled every
  day keeps each voucher once.

Modes (``--mode``): ``upsert`` (the default) adds and updates and never closes or deletes: a delta pull keeps the
orders it does not list open; ``replace`` makes the pull the whole of its table: the purchase orders of its companies
and order types it no longer lists are closed (D-344, D-361), the voucher list is emptied first (with
``--by-company``, only the vouchers of the pull's companies: ``Store.clear_erp_register``), every journal file is
forgotten first (never by company: a journal file holds several companies' vouchers), and the suppliers are refused
(they are never deleted); a voucher list or G/L lines with no row is refused, emptying nothing (B-3124), and so is
one with fewer than half the vouchers (or G/L documents) now kept for its companies (of every company when the
replace empties every company's, B-3138), unless ``--yes`` (D-369). ``--dry-run`` tells and counts every file,
writing nothing (the database is opened only to compare a replace with what is kept, and only when up to date).

The receivers (F43121, ``receivers``) are kept by the table's own key (J-29), a row loaded again replacing itself, so
their rows need no order and are loaded ``--chunk-rows`` at a time; ``replace`` clears the receipts first (with
``--by-company``, those of the pull's orders' companies only). Another report is added by putting a ``Report`` in
``REPORTS`` and its key in ``ORDER``: its loader is given the run and the table's parts.
Nothing here touches the network.
"""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
import itertools
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..coding import receipts
from ..coding.vendors import master_columns
from ..core import chart
from ..core.csvio import sniff_delimiter
from ..core.store import SCHEMA_VERSION, Store, database_schema
from ..core.ui import plural
from ..erp import import_specs, journal, registers, statements
from ..erp.import_specs import SPECS
from ..web import files
from . import chart_cmd, jde_loads, journal_cmd

ACTOR = "the console (jde import)"
CHUNK_ROWS = 5_000  # the rows a table that adds up is loaded in at most (a group of more is one chunk of its own)
HEAD_BYTES = 64 * 1024  # the start of a CSV file its encoding, separator and column names are told from
HEADER_ROWS = 10  # the rows a CSV file's column names may be under (a report's title rows)
MODES = ("upsert", "replace")
TYPES = (".csv", ".xlsx")
WHOLE_CARDS = {"payment_terms": "terms", "tax_areas": "areas", "companies": "companies", "aai": "aai",
               "fiscal": "fiscal"}  # fmt: skip
NOT_ONE = "none of JD Edwards' reports this command loads: its column names are no report's."
UNSORTED = ("The rows of {group} come again at row {row:,} of {name}, after other rows: nothing of {table} was loaded. "
            "Sort the pull by {by} and pull it again.")  # fmt: skip
NOT_ALL = "{done:,} of its rows were loaded before it stopped, and stay loaded."
# (a replace with no row: refused, as the page refuses it, B-1405, B-3124)
NOTHING_TO_REPLACE = (
    "Its files have no row under their column names, and with --mode replace that would empty the "
    "{what}: nothing was loaded, the {what} is as it was."
)
# (a replace of under half what is kept: a CSV pull has no totals row for the page's cut-short guard to read, B-2434;
# D-369)
SHRINKS = (
    "With --mode replace this pull would leave {pulled} of {companies}, where {kept} {of}kept now: fewer than half, "
    "so a part of the pull may be missing. Nothing was emptied or loaded. Check that every file of the pull is there, "
    "or give --yes to replace them all the same."
)


@dataclass
class Part:
    """One file of a pull, or one sheet of a workbook: the report it is (``key``), its column names, the rows above
    them (``at``), how a CSV is read (``encoding``, ``delimiter``), the workbook's sheet (``sheet``: as
    ``jde_loads.survey`` gives it), its rows (counted by ``plan``), and why it is not loaded ("" when it is)."""

    path: Path
    key: str
    headers: list[str] = field(default_factory=list)
    at: int = 0
    encoding: str = "utf-8-sig"
    delimiter: str = ","
    sheet: dict[str, Any] | None = None
    problem: str = ""

    @property
    def name(self) -> str:
        return f"{self.path.name} ({self.sheet['title']})" if self.sheet else self.path.name

    @property
    def csv(self) -> bool:
        return self.sheet is None


Loader = Callable[["Run", str, list[Part]], tuple[int, list[str]]]


@dataclass(frozen=True)
class Report:
    """A report the command loads: its key (``import_specs.SPECS``' when it has one), the command's name of its table
    (``--only``; several reports may share one), the JD Edwards tables a file name of it starts with, and its loader
    (given the run, the table's name and its parts; returns how many rows were loaded and what to say, a line each;
    ``ValueError`` when it cannot be)."""

    key: str
    table: str
    prefixes: tuple[str, ...]
    load: Loader


@dataclass
class Run:
    """One run of the command: the database (None in a dry run), the mode, and what each table did."""

    store: Store | None
    mode: str = "upsert"
    by_company: bool = False
    chunk_rows: int = CHUNK_ROWS
    actor: str = ACTOR
    yes: bool = False  # (a replace of under half what is kept goes ahead: ``_shrinks``)
    cleared: set[str] = field(default_factory=set)  # the tables a replace emptied already in this run
    read: int = 0  # the rows of the report being loaded
    done: int = 0  # of them, those loaded (said when it stops part way)
    checked: dict[str, tuple[int, set[str]]] = field(default_factory=dict)  # ``_check_order``'s, by report
    groups: dict[str, set[tuple[str, ...]]] = field(default_factory=dict)  # its documents (company, type, number)
    # the receipts' date columns: how each writes its dates in all the parts, and a date of each that reads two ways
    receipt_dates: tuple[dict[str, bool | None], list[dict[str, str]]] = ({}, [])

    def rows(self, parts: Sequence[Part]) -> Iterator[list[str]]:
        """The rows of a table's CSV parts, one at a time, each in the first part's column order."""
        headers = parts[0].headers
        for part in parts:
            where = [part.headers.index(h) if h in part.headers else None for h in headers]
            for row in _csv_rows(part):
                yield row if part.headers == headers else [row[i] if i is not None and i < len(row) else ""
                                                           for i in where]  # fmt: skip

    def frame(self, parts: Sequence[Part]) -> Any:
        """A table's parts read whole as one sheet of text cells (``files.rows_frame``): its CSV files and its
        workbooks' sheets."""
        sheets = [p for p in parts if not p.csv]
        frames = [jde_loads._frame(p.path.read_bytes(), p.path.name, p.sheet) for p in sheets]
        if text := [p for p in parts if p.csv]:
            frames.append(files.rows_frame([text[0].headers, *self.rows(text)]))
        if len(frames) == 1:
            return frames[0]
        import pandas as pd

        return pd.concat(frames, ignore_index=True).fillna("")


# --- Telling the files ----------------------------------------------------------------------------------------------


def _encoding(head: bytes) -> str:
    """The encoding a CSV file is read in (``files._encodings``), told from its start: a character cut at the end of
    the start read is no reason to try another."""
    for encoding in files._encodings(head):
        try:
            head.decode(encoding)
        except UnicodeDecodeError as exc:
            if len(head) < HEAD_BYTES or exc.start < len(head) - 3:
                continue
        return encoding
    return "cp1252"


def _all_utf8(path: Path) -> bool:
    """Whether the whole of a file reads as UTF-8, read a block at a time: a Windows-1252 file may be plain ASCII for
    far past its start, its first accent near its end (B-3126)."""
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    with path.open("rb") as opened:
        try:
            while block := opened.read(1 << 20):
                decoder.decode(block)
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            return False
    return True


def _csv_rows(part: Part) -> Iterator[list[str]]:
    """A CSV part's rows under its column names, a row at a time, the empty ones left out."""
    with part.path.open(encoding=part.encoding, newline="", errors="replace") as opened:
        for n, row in enumerate(csv.reader(opened, delimiter=part.delimiter)):
            if n > part.at and any(cell.strip() for cell in row):
                yield row


def _by_name(name: str) -> str | None:
    """The report a file's name says it is, by its JD Edwards table ("F0911_00210_P01.csv": the G/L lines)."""
    upper = name.upper()
    return next((key for key, report in REPORTS.items() for prefix in report.prefixes if upper.startswith(prefix)),
                None)  # fmt: skip


def _csv_part(path: Path) -> Part:
    with path.open("rb") as opened:
        head = opened.read(HEAD_BYTES)
    encoding = _encoding(head)
    if encoding == "utf-8-sig" and len(head) == HEAD_BYTES and not _all_utf8(path):
        encoding = "cp1252"  # (as the page tells it from the whole file, B-3126)
    text = head.decode(encoding, errors="ignore")
    if journal.looks_like_journal(head):
        return Part(path, "journal", encoding=encoding)
    delimiter = sniff_delimiter(text)
    every = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]
    every = every if len(head) < HEAD_BYTES else every[:-1]  # (the last row of a head cut short may be cut)
    rows = every[:HEADER_ROWS]
    # (every row of the head under the names: the AAIs' items under bare titles, B-3174)
    found = next(((key, n) for n, row in enumerate(rows)
                  if (key := import_specs.workbook_report(row, every[n + 1 :]))), None)  # fmt: skip
    named = _by_name(path.name)
    if found is None or (named and named != found[0] and named in SPECS
                         and import_specs.check(SPECS[named], rows[found[1]]).ok):  # fmt: skip
        if named is None:
            return Part(path, "", problem=NOT_ONE)
        found = (named, found[1] if found else 0)
    key, at = found
    part = Part(path, key, rows[at] if rows else [], at, encoding, delimiter)
    if key not in REPORTS:
        part.problem = import_specs.elsewhere(key) if key in SPECS or key in import_specs.VOUCHER_GRIDS else NOT_ONE
    elif key in SPECS:
        part.problem = import_specs.check(SPECS[key], part.headers).problem()
    return part


def _xlsx_parts(path: Path) -> list[Part]:
    try:
        surveyed = jde_loads.survey(path.read_bytes(), path.name)
    except chart.ChartError as exc:
        return [Part(path, "", problem=str(exc))]
    parts = []
    for sheet in surveyed["sheets"]:
        key = sheet["key"] or ""
        part = Part(path, key, sheet["headers"], sheet["at"], sheet=sheet)
        if key not in REPORTS:
            part.problem = import_specs.elsewhere(key) if key in SPECS else NOT_ONE
        elif key in SPECS:
            part.problem = import_specs.check(SPECS[key], sheet["headers"]).problem()
        parts.append(part)
    return parts


def _name_order(path: Path) -> tuple[Any, ...]:
    """A file's place among a pull's by its name, its numbers as numbers ("..._P2.csv" before "..._P10.csv"), however
    the files were named on the command line (B-3127)."""
    bits = tuple((0, int(bit)) if bit.isdigit() else (1, bit) for bit in re.split(r"(\d+)", path.name.casefold()))
    return bits, str(path)


def _digest(path: Path) -> str:
    with path.open("rb") as opened:
        return hashlib.file_digest(opened, "sha256").hexdigest()


def _matched(path: Path) -> list[Path]:
    """The files a name with a wildcard (* or ?, in its last part) stands for, as a Unix shell expands it."""
    if not any(mark in path.name for mark in "*?") or not path.parent.is_dir():
        return []
    return [p.resolve() for p in path.parent.glob(path.name) if p.is_file()]


def discover(paths: Iterable[str]) -> tuple[list[Part], list[str]]:
    """(the parts of the files and folders ``paths`` that are a report the command loads, in the order of their
    names; what is said of every other file, a line each)."""
    found: list[Path] = []
    said: list[str] = []
    for given in paths:
        path = Path(given)
        if path.is_dir():
            found += [p.resolve() for p in path.iterdir() if p.is_file() and p.suffix.lower() in TYPES]
        elif path.is_file():
            found.append(path.resolve())
        elif matched := _matched(path):  # (a wildcard Windows' cmd hands on as typed, B-3134)
            found += matched
        else:
            said.append(f"{given}: not found.")
    parts: list[Part] = []
    ordered = sorted(dict.fromkeys(found, None), key=_name_order)  # (each once, B-3127)
    digests = {path: _digest(path) for path in ordered if path.suffix.lower() in TYPES}
    kept: dict[str, Path] = {}  # each content's file, the shortest name of its copies (B-3133)
    for path in sorted(digests, key=lambda p: len(p.name)):
        kept.setdefault(digests[path], path)
    for path in ordered:
        if path.suffix.lower() not in TYPES:
            said.append(f"{path.name}: not read: a pull's files are .csv or .xlsx.")
            continue
        if (first := kept[digests[path]]) != path:
            said.append(f"{path.name}: a copy of {first.name} (the same content), which is loaded: not loaded twice.")
            continue
        for part in _xlsx_parts(path) if path.suffix.lower() == ".xlsx" else [_csv_part(path)]:
            if part.key in REPORTS:
                parts.append(part)
            else:
                said.append(f"{part.name}: {part.problem or NOT_ONE}")
    return parts, said


# --- The groups of a table that adds up -----------------------------------------------------------------------------


GROUPS = {
    "vouchers": (("company", "doc_type", "document"), "company, document type and document number"),
    "gl_lines": (("company", "doc_type", "document", "gl_date"),
                 "company, document type, document number and G/L date"),
    "supplier_master": (("erp_id",), "address number (the supplier's number)"),
}  # fmt: skip


def _group_of(key: str, headers: list[str]) -> Callable[[list[str]], tuple[str, ...]]:
    """A row's group in a table that adds up (``GROUPS``), its cells as found by the report's own reader."""
    if key == "vouchers":
        found = registers.voucher_columns(headers)
        where = [headers.index(found[f]) for f in GROUPS[key][0] if f in found]
    elif key == "gl_lines":
        flat = journal.flat_header([headers])[0]
        where = [flat[f] for f in GROUPS[key][0] if f in flat]
    else:
        where = [headers.index(master_columns(headers)["erp_id"])]
    return lambda row: tuple(row[i].strip() if i < len(row) else "" for i in where)


def _check_order(run: Run, table: str, key: str, parts: list[Part]) -> tuple[int, set[str]]:
    """(how many rows the table's CSV parts have, the companies of its groups) once every group's rows are seen to
    be together (read once a run); ``ValueError`` (``UNSORTED``) for a group whose rows come again after another's.
    What is kept meanwhile is each group's key, never its rows."""
    if key in run.checked:
        return run.checked[key]
    group, seen, current, count = _group_of(key, parts[0].headers), set(), None, 0
    rows = run.rows(parts)
    for count, row in enumerate(rows, 1):
        now = group(row)
        if now != current:
            if now in seen:
                raise ValueError(UNSORTED.format(group=" ".join(now), row=count, name=_label(parts), table=table,
                                                 by=GROUPS[key][1]))  # fmt: skip
            seen.add(now)
            current = now
    run.checked[key] = (count, {g[0] for g in seen if g and key != "supplier_master"})
    run.groups[key] = {g[:3] for g in seen} if key != "supplier_master" else set()
    return run.checked[key]


def _chunks(run: Run, key: str, parts: list[Part]) -> Iterator[list[list[str]]]:
    """A table's CSV rows in chunks of ``run.chunk_rows`` at most, each cut where a group ends (a group of more rows
    than that is a chunk of its own)."""
    group = _group_of(key, parts[0].headers)
    chunk: list[list[str]] = []
    rows: list[list[str]] = []
    current = None
    for row in run.rows(parts):
        now = group(row)
        if now != current and rows:
            if chunk and len(chunk) + len(rows) > run.chunk_rows:
                yield chunk
                chunk = []
            chunk += rows
            rows = []
        current = now
        rows.append(row)
    if chunk and len(chunk) + len(rows) > run.chunk_rows:
        yield chunk
        chunk = []
    if chunk + rows:
        yield chunk + rows


# What a replace compares with what is kept, by report: the report counted (the past coding's printed report has no
# document numbers: its G/L lines are counted), what it counts, and how many of those are kept for some companies.
KEPT: dict[str, tuple[str, str, Callable[[Store, set[str] | None], int]]] = {
    "vouchers": ("vouchers", "voucher", Store.erp_voucher_count),
    "journal": ("gl_lines", "document", Store.journal_voucher_count),
    "gl_lines": ("gl_lines", "document", Store.journal_voucher_count),
    "receivers": ("receivers", "receipt row", lambda store, companies: store.receipt_count(companies)),
}


def _shrinks(run: Run, table: str, key: str, parts: list[Part]) -> str:
    """Why a replace is refused before anything is emptied ("" when it is not): its pull (``parts``: its table's) has
    fewer than half the vouchers or documents now kept for the companies it covers, and ``--yes`` was not given."""
    if run.mode != "replace" or run.yes or run.store is None or key not in KEPT:
        return ""
    counted, what, kept_of = KEPT[key]
    mine = [p for p in parts if p.key == counted]
    text = [p for p in mine if p.csv]
    if text and counted == "receivers":
        pulled, companies = _receipt_rows(run, text)
    else:
        companies = set(_check_order(run, table, counted, text)[1]) if text else set()
        pulled = len(run.groups.get(counted, ())) if text else 0
    for part in [p for p in mine if not p.csv]:  # (a workbook's sheet: its rows, each company's, as surveyed)
        companies |= set(part.sheet.get("companies") or {})
        pulled += part.sheet["rows"]
    # (a replace that empties every company's, the past coding's always, is compared with every company's: a pull
    # missing a whole company's files would otherwise pass, B-3138)
    # (no row at all: the loader's own refusal says so, B-3124)
    every = pulled > 0 and (counted == "gl_lines" or not run.by_company)
    kept = kept_of(run.store, None) if every else kept_of(run.store, companies) if companies else 0
    if pulled * 2 >= kept:
        return ""
    named = ", ".join(sorted(companies))
    of = "of every company are " if every else "are "
    return SHRINKS.format(pulled=plural(pulled, what), kept=f"{kept:,}", of=of,
                          companies=f"compan{'y' if len(companies) == 1 else 'ies'} {named}")  # fmt: skip


def _receipt_rows(run: Run, parts: list[Part]) -> tuple[int, set[str]]:
    """(how many rows the receivers' CSV parts have, their orders' companies), read once a run, with how each date
    column writes its dates in all of them (``run.receipt_dates``: a column read one way whichever chunk a row is
    in). A receipt is kept by its own whole key (J-29), so its rows need no order and are cut anywhere."""
    if "receivers" not in run.checked:
        columns = receipts.map_columns(parts[0].headers)
        where = parts[0].headers.index(columns["order_company"])
        dates = {f: parts[0].headers.index(columns[f]) for f in receipts.DATES if f in columns}
        told: dict[str, set[bool]] = {f: set() for f in dates}
        two_ways: dict[str, str] = {}  # (a date of each column that reads two ways alone)
        count, companies = 0, set()
        for row in run.rows(parts):
            count += 1
            companies.add(row[where].strip() if where < len(row) else "")
            for f, at in dates.items():
                text = row[at] if at < len(row) else ""
                if (order := statements.date_told(text)) is not None:
                    told[f].add(order)
                elif f not in two_ways and statements.reads_two_ways(text):
                    two_ways[f] = text
        orders = statements.column_orders(told)
        run.checked["receivers"] = (count, companies - {""})
        run.receipt_dates = (orders, [{columns[f]: two_ways[f] for f in two_ways}])
    count, companies = run.checked["receivers"]
    return count, set(companies)


def _label(parts: Sequence[Part]) -> str:
    return parts[0].name if len(parts) == 1 else f"{parts[0].name} to {parts[-1].name}"


# --- The loaders ----------------------------------------------------------------------------------------------------


def _store(run: Run) -> Store:
    assert run.store is not None  # (a dry run loads nothing)
    return run.store


def _load_whole(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The payment terms, the tax areas, the companies, the AAIs or the fiscal date patterns: every part one table,
    replacing the one loaded."""
    frame = run.frame(parts)
    return len(frame), jde_loads.load_table(_store(run), WHOLE_CARDS[parts[0].key], frame, run.actor)


def _load_chart(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The chart's files and sheets one load, swapped in once (D-272); a CSV streamed from disk."""
    charts = [(str(p.path), "", p.name) if p.csv else (p.path.read_bytes(), p.sheet["title"], p.name) for p in parts]
    return run.read, chart_cmd.import_files(_store(run), charts=charts, actor=run.actor)


def _load_units(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The business units: a workbook's sheet each, as the workbook loads them; the CSV parts put together first, as
    one sheet (the business unit master is read from a workbook, within its reader's bounds), since each load replaces
    its companies' units (D-267) and a company may run across two parts."""
    said: list[str] = []
    for part in [p for p in parts if not p.csv]:
        said += chart_cmd.import_files(_store(run), units_source=part.path.read_bytes(),
                                       units_sheet=part.sheet["title"], actor=run.actor)  # fmt: skip
    if text := [p for p in parts if p.csv]:
        from openpyxl import Workbook

        book = Workbook(write_only=True)
        sheet = book.create_sheet("Units")
        sheet.append(text[0].headers)
        for row in run.rows(text):
            sheet.append(row)
        out = io.BytesIO()
        book.save(out)
        said += chart_cmd.import_files(_store(run), units_source=out.getvalue(), actor=run.actor)
    return run.read, said


def _load_suppliers(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The supplier master, by supplier number: a CSV a chunk at a time, a workbook's sheet as the workbook loads it;
    the vendor information list from its workbook. Never deleted, so ``replace`` is refused."""
    if run.mode == "replace":
        raise ValueError("Suppliers are never deleted, so they are not loaded with --mode replace: load them with "
                         "--mode upsert, which adds and updates them.")  # fmt: skip
    said: list[str] = []
    for part in [p for p in parts if not p.csv]:
        said += jde_loads._load_sheet(_store(run), part.key, part.path.read_bytes(), part.path.name, part.sheet,
                                      run.actor)  # fmt: skip
        run.done += part.sheet["rows"]
    if [p for p in parts if p.csv and p.key == "vendor_info"]:
        raise ValueError("The vendor information list is read from its Excel workbook (.xlsx), as JD Edwards saves "
                         "it: load that file.")  # fmt: skip
    if text := [p for p in parts if p.csv]:
        _check_order(run, table, "supplier_master", text)
        for chunk in _chunks(run, "supplier_master", text):
            said += jde_loads.load_supplier_master(_store(run), files.rows_frame([text[0].headers, *chunk]),
                                                   run.actor)  # fmt: skip
            run.done += len(chunk)
    return run.done, said


def _load_vouchers(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """JD Edwards' voucher list, added to the register a chunk at a time (an overlap counted once, a voucher at 0.00
    taken off: ``jde_loads.load_vouchers``); with ``replace`` the register (``by_company``: of the pull's companies)
    emptied first, once every part is seen to be in order."""
    store, text = _store(run), [p for p in parts if p.csv]
    count, companies = _check_order(run, table, "vouchers", text) if text else (0, set())
    if run.mode == "replace" and not run.read:
        raise ValueError(NOTHING_TO_REPLACE.format(what="voucher list"))
    if run.mode == "replace":
        if run.by_company:
            for part in parts:
                companies |= set((part.sheet or {}).get("companies") or {})
            store.clear_erp_register(run.actor, companies=companies)
        else:
            store.clear_erp_register(run.actor)
    said: list[str] = []
    for part in [p for p in parts if not p.csv]:
        said += jde_loads._load_sheet(store, "vouchers", part.path.read_bytes(), part.path.name, part.sheet,
                                      run.actor)  # fmt: skip
        run.done += part.sheet["rows"]
    kept = left = 0
    for chunk in _chunks(run, "vouchers", text) if text else ():
        found = jde_loads.jde_vouchers(store, files.rows_frame([text[0].headers, *chunk]))
        if found is None:
            raise ValueError(files.NO_ROWS)
        refusal, gone = jde_loads.load_vouchers(store, *found, replace=False, whole=False, actor=run.actor)
        kept += 0 if refusal else len(found[0])
        left += gone
        run.done += len(chunk)
    if text:
        said.append(f"Vouchers: {plural(count, 'pay item')} read, {plural(kept, 'voucher')} kept"
                    + (f"; {plural(left, 'voucher')} an earlier list gave taken off (voided)" if left else "")
                    + f". {plural(store.erp_register_count(), 'bill')} on the list now.")  # fmt: skip
    return run.done, said


def _forget_journals(run: Run) -> list[str]:
    if run.mode != "replace" or "journal" in run.cleared:
        return []
    if not run.read:
        raise ValueError(NOTHING_TO_REPLACE.format(what="past coding"))
    if run.by_company:
        raise ValueError("The past coding is not replaced by company: a journal file holds several companies' "
                         "vouchers. Load it with --mode upsert, or --mode replace without --by-company.")  # fmt: skip
    run.cleared.add("journal")
    forgotten = _store(run).forget_journals(run.actor)
    return [f"Every journal file loaded before forgotten ({plural(forgotten, 'voucher')})."]


def _journal_said(outcome: str, said: list[str]) -> None:
    if outcome in (journal_cmd.REFUSED, journal_cmd.DIFFERS):
        raise ValueError(said[-1])


def _load_printed(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The Transaction Journal (R09321) saved as CSV: a printed report, each file whole (``journal_cmd.load``)."""
    said = _forget_journals(run)
    for part in parts:
        outcome, lines = journal_cmd.load(_store(run), part.path.read_bytes(), part.name, actor=run.actor)
        _journal_said(outcome, lines)
        said.append(lines[-1])
        run.done += 1
    return run.done, said


def _load_gl_lines(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The G/L lines of the vouchers: a workbook's sheet as the workbook loads it, a CSV a chunk at a time, each
    chunk a journal file "<file> (rows a-b)" (the same chunk again: nothing added)."""
    store, text = _store(run), [p for p in parts if p.csv]
    if text:
        _check_order(run, table, "gl_lines", text)
    said = _forget_journals(run)
    for part in [p for p in parts if not p.csv]:
        said += jde_loads._load_sheet(store, "gl_lines", part.path.read_bytes(), part.path.name, part.sheet,
                                      run.actor)  # fmt: skip
        run.done += part.sheet["rows"]
    first, already = 1, 0
    for chunk in _chunks(run, "gl_lines", text) if text else ():
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\r\n")
        writer.writerow(text[0].headers)
        writer.writerows(chunk)
        name = f"{_label(text)} (rows {first:,}-{first + len(chunk) - 1:,})"
        # (a voucher kept from an earlier pull: once, B-3175)
        outcome, lines = journal_cmd.load(store, out.getvalue().encode("utf-8-sig"), name, actor=run.actor, once=True)
        _journal_said(outcome, lines)
        already += len(chunk) if outcome == journal_cmd.SAME_FILE else 0
        said += [] if outcome == journal_cmd.SAME_FILE else [lines[-1]]
        first += len(chunk)
        run.done += len(chunk)
    if already:
        said.append(f"{plural(already, 'row')} of chunks loaded before: nothing added.")
    return run.done, said


def _load_orders(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The open purchase order lines of every part as one load (an order's lines replace its own); with ``replace``
    the pull is whole, so an open order of its companies and order types it no longer lists is closed (D-361)."""
    frames = [jde_loads._frame(p.path.read_bytes(), p.path.name, p.sheet) for p in parts if not p.csv]
    if text := [p for p in parts if p.csv]:
        frames.append(files.rows_frame([text[0].headers, *run.rows(text)]))
    rows = sum(len(frame) for frame in frames)
    return rows, jde_loads.load_orders(_store(run), frames, close_missing=run.mode == "replace", actor=run.actor)


def _load_receivers(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """JD Edwards' receivers (F43121): each receipt and reversal kept by the table's key (J-29), a row loaded again
    replacing itself; a CSV ``run.chunk_rows`` rows at a time, a workbook's sheet as the workbook loads it. With
    ``replace`` the receipts (``by_company``: of the pull's orders' companies) are cleared first."""
    store, text = _store(run), [p for p in parts if p.csv]
    _count, companies = _receipt_rows(run, text) if text else (0, set())
    if run.mode == "replace" and not run.read:
        raise ValueError(NOTHING_TO_REPLACE.format(what="receipts"))
    if run.mode == "replace":
        for part in [p for p in parts if not p.csv]:
            companies |= set(part.sheet.get("companies") or {})
        store.clear_receipts(companies if run.by_company else None, actor=run.actor)
    said: list[str] = []
    for part in [p for p in parts if not p.csv]:
        said += jde_loads._load_sheet(store, "receivers", part.path.read_bytes(), part.path.name, part.sheet,
                                      run.actor)  # fmt: skip
        run.done += part.sheet["rows"]
    if not text:
        return run.done, said
    headers = text[0].headers
    columns = receipts.map_columns(headers)
    orders, two_ways = run.receipt_dates
    added = updated = skipped = 0
    chunk: list[list[str]] = []
    for row in itertools.chain(run.rows(text), [None]):  # (a row at a time, then the last chunk)
        if row is not None:
            chunk.append(row)
        if chunk and (row is None or len(chunk) == run.chunk_rows):
            records = [dict(zip(headers, cells, strict=False)) for cells in chunk]  # (a short row: its cells only)
            rows, left = receipts.rows_from_records(records, columns, orders)
            if rows:  # (a chunk of other match types alone: nothing of it kept, the table carries on)
                done = store.import_receipts(rows, actor=run.actor)
                added, updated = added + done["added"], updated + done["updated"]
            skipped += left
            run.done += len(chunk)
            chunk = []
    if not added + updated:
        raise ValueError(f"No receipt or reversed receipt (match type 1 or 4) with an order number and a line "
                         f"({plural(skipped, 'row')} skipped): nothing was loaded.")  # fmt: skip
    said.append(f"Receipts: {added:,} added, {updated:,} updated"
                + (f", {plural(skipped, 'row')} skipped (a voucher's match, or no order number or line)." if skipped
                   else "."))  # fmt: skip
    said += receipts.dates_said(two_ways, columns, orders)
    return run.done, said


# The reports this command loads, by key; another is added with its key in ``ORDER``.
REPORTS: dict[str, Report] = {report.key: report for report in (
    Report("companies", "companies", ("F0010",), _load_whole),
    Report("fiscal", "fiscal", ("F0008",), _load_whole),
    Report("aai", "aai", ("F0012",), _load_whole),
    Report("chart", "chart", ("F0901",), _load_chart),
    Report("units", "units", ("F0006",), _load_units),
    Report("payment_terms", "terms", ("F0014",), _load_whole),
    Report("tax_areas", "tax", ("F4008",), _load_whole),
    Report("supplier_master", "suppliers", ("F0101", "F0401"), _load_suppliers),
    Report("vendor_info", "suppliers", (), _load_suppliers),
    Report("vouchers", "vouchers", ("F0411",), _load_vouchers),
    Report("journal", "journal", ("R09321",), _load_printed),
    Report("gl_lines", "journal", ("F0911",), _load_gl_lines),
    Report("purchase_orders", "pos", ("F4311",), _load_orders),
    Report("receivers", "receivers", ("F43121",), _load_receivers),
)}  # fmt: skip
# The order the reports are loaded in (``jde_loads.ORDER``, extended): the companies, their fiscal date patterns and
# AAIs, the chart and business units, the terms and tax areas, the suppliers, then what is checked against them.
ORDER = ("companies", "fiscal", "aai", "chart", "units", "payment_terms", "tax_areas", "supplier_master",
         "vendor_info", "vouchers", "journal", "gl_lines", "purchase_orders", "receivers")  # fmt: skip


def tables() -> list[str]:
    """The command's names of the tables it loads (``--only``), in their order."""
    return list(dict.fromkeys(REPORTS[key].table for key in ORDER if key in REPORTS))


# --- One run --------------------------------------------------------------------------------------------------------


def _empty(parts: list[Part]) -> dict[str, Any]:
    return {"files": sorted({p.name for p in parts}), "read": 0, "imported": 0, "skipped": 0, "loaded": False,
            "said": [], "warnings": [], "done": [], "failed": []}  # fmt: skip


def _named(key: str) -> str:
    """A report as said when its table has another report in the pull (``SPECS``' report)."""
    return SPECS[key].report if key in SPECS else key


def _rows_in(part: Part) -> int:
    return part.sheet["rows"] if part.sheet else 1 if part.key == "journal" else sum(1 for _row in _csv_rows(part))


def _count(run: Run, table: str, key: str, parts: list[Part]) -> int:
    """How many rows a report's parts have (a workbook's sheet as surveyed; a printed journal a file), a group out of
    order refused."""
    text = [p for p in parts if p.csv]
    if key in GROUPS and text:
        return sum(_rows_in(p) for p in parts if not p.csv) + _check_order(run, table, key, text)[0]
    return sum(_rows_in(p) for p in parts)


def run(store: Store | None, parts: list[Part], *, unknown: Sequence[str] = (), only: Iterable[str] = (),
        mode: str = "upsert", by_company: bool = False, chunk_rows: int = CHUNK_ROWS, actor: str = ACTOR,
        dry_run: bool = False, yes: bool = False) -> dict[str, Any]:  # fmt: skip
    """Load ``parts`` (``discover``) into ``store`` in ``ORDER``: {"ok" (every table loaded), "tables" ({table:
    {"files", "read", "imported", "skipped", "loaded", "said", "warnings"}}, in the order loaded), "unknown" (the
    files that are none of the reports, a line each)}. ``only``: those tables alone. ``dry_run``: each table's files
    told and their rows counted, nothing written (``store`` may be None: a replace is then not compared with what is
    kept). ``yes``: a replace of under half what is kept goes ahead (``_shrinks``)."""
    wanted = set(only)
    work = Run(store, mode, by_company, max(1, chunk_rows), actor, yes)
    result: dict[str, Any] = {"ok": True, "tables": {}, "unknown": list(unknown)}
    loaded: list[str] = []
    for key in [k for k in ORDER if k in REPORTS]:
        report = REPORTS[key]
        mine = [p for p in parts if p.key == key]
        if not mine or (wanted and report.table not in wanted):
            continue
        table = [p for p in parts if REPORTS[p.key].table == report.table]
        said = result["tables"].setdefault(report.table, _empty(table))
        # (a table of two reports in the pull, the past coding's or the suppliers': each said by its report)
        label = report.table if len({p.key for p in table}) == 1 else f"{report.table}, {_named(key)}"
        if bad := [p for p in mine if p.problem]:
            said["warnings"] += [f"{p.name}: {p.problem}" for p in bad]
            said["skipped"] += sum(_rows_in(p) for p in bad)
            said["failed"].append(key)
            said["loaded"] = result["ok"] = False
            continue
        work.done = work.read = 0
        try:
            work.read = _count(work, label, key, mine)
            said["read"] += work.read
            if refusal := _shrinks(work, label, key, table):
                raise ValueError(refusal)
            if dry_run:
                said["loaded"] = not said["failed"]
                continue
            imported, lines = report.load(work, label, mine)
        except (ValueError, chart.ChartError, files.SheetError, OSError, csv.Error) as exc:
            result["ok"] = False
            said["loaded"] = False
            said["failed"].append(key)
            said["imported"] += work.done
            said["skipped"] += work.read - work.done
            stopped = f" {NOT_ALL.format(done=work.done)}" if work.done else ""
            others = [t for t in loaded if t != report.table]
            before = f" The tables loaded before it stay loaded ({', '.join(others)})." if others else ""
            said["warnings"].append(f"{label}: not loaded. {exc}{stopped}{before}")
            continue
        said["imported"] += imported
        said["skipped"] += max(0, work.read - imported)
        said["said"] += lines
        said["done"].append(key)
        said["loaded"] = not said["failed"]
        if report.table not in loaded:
            loaded.append(report.table)
    result["ok"] = result["ok"] and bool(result["tables"]) and all(t["loaded"] for t in result["tables"].values())
    return result


def report_lines(result: dict[str, Any], dry_run: bool = False) -> list[str]:
    """What a run did, a line a table, what each said under it, then the files that are none of the reports."""
    out = []
    for table, said in result["tables"].items():
        files_ = plural(len(said["files"]), "file")
        if dry_run:
            out.append(f"{table}: {files_}, {plural(said['read'], 'row')}"
                       + ("; would be loaded." if said["loaded"] else "; would not be loaded."))  # fmt: skip
        elif said["loaded"]:
            out.append(f"{table}: {files_}, {plural(said['read'], 'row')} read, {said['imported']:,} loaded.")
        elif said["done"]:  # (one of its reports loaded, another not)
            out.append(f"{table}: {files_}, {plural(said['read'], 'row')} read, {said['imported']:,} loaded: "
                       f"{' and '.join(map(_named, said['done']))} loaded; "
                       f"{' and '.join(map(_named, said['failed']))} not loaded.")  # fmt: skip
        out += [f"  {line}" for line in said["said"]]
        out += [f"  {line}" if said["loaded"] or said["done"] or dry_run else line for line in said["warnings"]]
    out += [f"Not loaded: {line}" for line in result["unknown"]]
    return out


def main(store_path: str, paths: list[str], *, only: Sequence[str] = (), mode: str = "upsert",
         by_company: bool = False, dry_run: bool = False, as_json: bool = False,
         chunk_rows: int = CHUNK_ROWS, yes: bool = False) -> int:  # fmt: skip
    """The command: 0 when every table found was loaded, 1 when one could not be, 2 when no file is a report it
    loads (or the options do not go together)."""
    import json

    if by_company and mode != "replace":
        print("--by-company goes with --mode replace: it says which companies' rows a replace takes off.")
        return 2
    if not paths:
        print("Name the pull's files or its folder: python -m ap_coder jde import FOLDER")
        return 2
    parts, unknown = discover(paths)
    if wanted := set(only):
        parts = [p for p in parts if REPORTS[p.key].table in wanted]
    if not parts:
        for line in unknown:
            print(f"Not loaded: {line}")
        print("No file is one of JD Edwards' reports this command loads: nothing was loaded.")
        return 2
    # (a dry run opens the database only to compare a replace with what is kept, and only one up to date: never
    # brought up to date, which would write)
    current = mode == "replace" and database_schema(Path(store_path)) == SCHEMA_VERSION
    store = Store(store_path) if not dry_run or current else None
    result = run(store, parts, unknown=unknown, only=only, mode=mode, by_company=by_company, chunk_rows=chunk_rows,
                 dry_run=dry_run, yes=yes)  # fmt: skip
    if as_json:
        shown = {"ok": result["ok"], "tables": {name: {k: t[k] for k in ("files", "read", "imported", "skipped",
                                                                         "warnings")}
                                                for name, t in result["tables"].items()},
                 "unknown": result["unknown"]}  # fmt: skip
        print(json.dumps(shown, indent=2, sort_keys=False))
    else:
        for line in report_lines(result, dry_run):
            print(line)
    return 0 if result["ok"] else 1
