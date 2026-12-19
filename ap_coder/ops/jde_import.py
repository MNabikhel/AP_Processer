"""``python -m ap_coder jde import PATH...`` (D-365): a pull of JD Edwards' tables loaded in one go, each report as
the JD Edwards files page loads it (``ops/jde_loads``), from the console or a scheduled task.

A pull comes as many files: CSV files of at most 10,000 rows each, one table in several parts
(``F0911_00210_P01.csv``, ``..._P02.csv``), and workbooks (``.xlsx``, a report a sheet, surveyed as the page's
workbook is). A folder gives every ``.csv`` and ``.xlsx`` in it (``discover``). Each file is told by its column
names (``import_specs.workbook_report``); its name's JD Edwards table (``REPORTS``' ``prefixes``) only breaks a tie
or names one the columns don't, and it loads only when ``import_specs.check`` finds every column it needs. The parts
of one table are one table, in the order of their names, whatever their file type: a voucher cut across two of them
read whole.

The reports load in ``ORDER``, the order the page's cards depend on each other. One that fails is said, with how
much of it was loaded before it stopped; the tables loaded before it stay loaded, and the rest are loaded all the
same (as the workbook's Load all does). With ``replace`` each report is emptied and loaded in one transaction, so one
that fails part way keeps nothing of it and leaves what was kept as it was.

* Read whole: the companies, the fiscal date patterns, the AAIs, the payment terms and the tax areas (small tables:
  merged by their key, or replaced whole; with ``--by-company`` the companies and the AAIs only of the pull's
  companies, ``jde_loads.load_table``), the chart and the business units (``chart_cmd.import_files``, within the chart
  reader's own bounds: the chart one swap, D-272, merged by account (``upsert``, B-3278) or its companies' whole chart
  (``replace``: the other companies' accounts kept, each company refused as cut short against its own unless
  ``--yes``, B-3304); the business units, their parts put together first, merged by their code (``upsert``) or each
  company's replacing its own (``replace``, D-267), B-3270), and the open purchase order lines of a workbook's sheets,
  one load across them all.
* Streamed, memory bounded whatever the file's size: the supplier master (by supplier number), the voucher list (by
  company, document type and document), the G/L lines (and their G/L date) and the open purchase order lines of CSV
  parts (by order, B-3310: merged into the orders kept by line, ``upsert``, B-3279, or an order's lines replacing its
  own, ``replace``, what is told of the whole pull told by a first pass, ``_orders_seen``). A CSV file or a workbook's
  sheet is read a row at a time (its parts in turn, CSV and .xlsx alike, B-3225) and loaded in chunks of
  ``--chunk-rows`` rows at most (5,000), each cut only where the group changes, so a voucher is never split. The rows
  are read twice: once to count them and find the groups whose rows are apart (a pull split by company, period or part
  puts a voucher's later row, a void or a retainage release, in another file), once to load, those groups' rows put
  together after the rest through temporary files on disk (``_chunks``), so each voucher and document is loaded whole,
  kept row for row as the same rows sorted; a file without its rows' own key within the group (the voucher list's pay
  item extension, the G/L lines' line number: ``ROW_KEYS``) has its groups put together the same way, a group's rows
  in the pull's order, and the load says that a later pull of a voucher or document then takes its place whole
  (``LOOSE``). The G/L lines are read once more, to decide their payable and tax objects for the whole pull
  (``journal_cmd.pull_objects``; a large one's from documents picked across it, ``OBJECT_SAMPLE_ROWS``, B-3255).
  The G/L lines' chunks are each a journal file of their own ("<file> (rows a-b)", ``journal_cmd.load``): a document
  voided in a later chunk, file or run takes the original out of the learning by the journal's own voids (B-3107), and
  the same chunk again adds nothing. A voucher kept from an earlier pull with the same lines is not stored again, and of
  one whose lines changed since each line pulled takes the place of the line kept of its number, its other lines staying
  (B-3175, B-3259), so a rolling window pulled every day keeps each voucher once. A pull of only the rows changed since
  (J-71) is merged into what is kept by each row's key: the voucher list by pay item (B-3257), the G/L lines by line
  number (B-3259); each load says the vouchers whose gross and the documents whose lines it changed.

Modes (``--mode``): ``upsert`` (the default) adds and updates and never closes or deletes: a delta pull keeps the
orders it does not list open, and the lines it does not list of an order it lists (a line it marks closed or
cancelled leaves, B-3279), and refuses the whole table, writing nothing, when its open PO lines with no JD Edwards line
number may be lines kept with one, which would be kept twice (``_doubles``, B-3519); ``replace`` makes the pull the
whole of its table: the purchase orders of its companies and order types it no longer lists are closed (D-344,
D-361), the voucher list is emptied first (with ``--by-company``, only the vouchers of the pull's companies:
``Store.clear_erp_register``), every journal file is forgotten first (never by company: a journal file holds several
companies' vouchers), and the suppliers are refused (they are never deleted);
a voucher list or G/L lines with no row is refused, emptying nothing (B-3124), and so is
one with fewer than half the vouchers (or G/L documents) now kept for its companies (of every company when the
replace empties every company's, B-3138), unless ``--yes`` (D-369); so is a purchase order pull that would close more
open orders than it lists (B-3194), the count said, in a dry run too; and so is a table whose numbered parts skip one
(P01 and P03 without P02, or P02 without P01: ``_missing_parts``, B-3214; files numbered with no part marker are
not checked), which the default mode loads, saying which file is missing, or of two file types (P01.csv beside
P02.xlsx, B-3503), which it loads as one table, saying so.
``--dry-run`` tells and counts every file, writing nothing (the database is opened only to compare a replace with
what is kept, and only when up to date): a table its replace would refuse is said as the real run says it, a set-up
table, the chart or the business units refused as short too (``_refused_as_short``), and so is one its load refuses
by the command's options, the files' type or their having no row alone (``_refused_before``, which the load calls
too: B-3483), and so are the open PO lines a refresh refuses as kept twice, told by their first pass (``_doubles``,
the database read when up to date); a refusal that needs each row read (a date or number that is not one) is the
load's alone. A report's bank columns are said as not read, as its load says them (``jde_loads.banks_said``).

The receivers (F43121, ``receivers``) are kept by the table's own key (J-29), a row loaded again replacing itself, so
their rows need no order and are loaded ``--chunk-rows`` at a time; ``replace`` clears the receipts first (with
``--by-company``, those of the pull's orders' companies only). A pull of vouchers' matches alone, no receipt in it, is
a table with nothing to load, said as what it is (``receipts.matched_only``), nothing emptied. Another report is
added by putting a ``Report`` in ``REPORTS`` and its key in ``ORDER``: its loader is given the run and the table's
parts.
Nothing here touches the network.
"""

from __future__ import annotations

import codecs
import contextlib
import csv
import functools
import hashlib
import io
import itertools
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..coding import po, receipts
from ..coding.vendors import master_columns
from ..core import chart, chart_file, import_lock
from ..core.csvio import sniff_delimiter
from ..core.headers import match_columns
from ..core.keys import company_code, order_key, order_key_of
from ..core.safe import parse_amount
from ..core.store import SCHEMA_VERSION, Store, database_schema, dialect
from ..core.store.chart import ChartCutShort
from ..core.store.purchasing import CHANGED_NAMED, given_keys
from ..core.ui import plural
from ..erp import import_specs, jde_raw, jde_settings, journal, registers, statements
from ..erp.import_specs import SPECS
from ..web import files
from . import chart_cmd, jde_dates, jde_loads, journal_cmd
from .console import write_line

ACTOR = "the console (jde import)"
CHUNK_ROWS = 5_000  # the rows a table that adds up is loaded in at most (a group of more is one chunk of its own)
# the G/L lines' payable and tax objects are worked out from a pull of up to this many rows whole, and from a larger
# one's documents picked across it by their key, about as many rows: the same whatever the chunks (B-3255)
OBJECT_SAMPLE_ROWS = 20_000
HEAD_BYTES = 64 * 1024  # the start of a CSV file its encoding, separator and column names are told from
HEADER_ROWS = 10  # the rows a CSV file's column names may be under (a report's title rows)
# A table said as it starts (``Progress``): of this many files or more, or this many MB of CSV files or rows of sheets
PROGRESS_FILES, PROGRESS_MB, PROGRESS_ROWS = 10, 10, 50_000
MODES = ("upsert", "replace")
TYPES = (".csv", ".xlsx")
WHOLE_CARDS = {"payment_terms": "terms", "tax_areas": "areas", "companies": "companies", "aai": "aai",
               "fiscal": "fiscal"}  # fmt: skip
NOT_ONE = "none of JD Edwards' reports this command loads: its column names are no report's."
# JD Edwards' bank accounts (F0030, J-48), never loaded from a file (D-353): a file told by its name (``bank_named``:
# the table first, J-110, nothing of it read), a CSV file by the line of its column titles (``bank_titles``), a
# workbook's sheet by its header row (``jde_loads.survey``), as ``import_specs.bank_header`` tells them: titles no
# report has (a report widened with bank columns is that report, loaded, the columns said not read: ``_banks_said``,
# B-3482)
BANK_TABLE = "F0030"
BANK_FILE = ("{name} holds supplier bank accounts (F0030): AP Coder loads no supplier bank accounts from a file. "
             "Nothing under its column titles was read, and it was not kept. Keep it out of this folder.")  # fmt: skip
BANK_SHEET = ("holds supplier bank accounts (F0030): AP Coder loads no supplier bank accounts from a file; none of it "
              "was loaded or kept. Take it out of the workbook.")  # fmt: skip
# (a group's rows put together in a pull without its rows' own key, ``ROW_KEYS``: kept, as a later pull will replace
# the group whole, B-3257, B-3259)
LOOSE = {"vouchers": ("This pull has no pay item extension column (F0411 RPSFXE), so a later pull of a voucher takes "
                      "the place of the whole voucher kept, all its pay items: pull every pay item of a changed "
                      "voucher, or add the column."),
         "gl_lines": ("This pull has no line number column (F0911 JELN), so a later pull of a document takes the place "
                      "of the whole document kept (one of fewer lines that does not add up to nothing is not taken): "
                      "pull every line of a changed document, or add the column.")}  # fmt: skip
# (rows of a document put together in a pull without its line number that repeat another of it exactly: two
# overlapping files give a row twice, each loaded as a line, so the document no longer balances; said, not dropped)
REPEATS = (
    "{rows} of documents put together repeat another row of their document exactly, as two overlapping files "
    "of the pull would give a row twice: each was loaded as a line of its own, so such a document may no "
    "longer add up to nothing. The line number column (F0911 JELN) would tell a repeat from a "
    "second line of the same amounts: add it, or pull each document in one file only."
)
# (rows of a table's own key read again in one pull, ``ROW_KEY``: overlapping files or pages give a row twice)
TWICE = ("{rows} {repeat} a row of the same key read before in this pull ({key}), as overlapping files or pages give a "
         "row twice: each was kept once, as last read.")  # fmt: skip
NOT_ALL = "{done:,} of its rows were loaded before it stopped, and stay loaded."
# (a replace is loaded in one transaction: one that stops part way keeps nothing of it, and what was kept stays)
UNDONE = (
    "With --mode replace a table is loaded whole or not at all: nothing of it was kept, and what was kept is as it was."
)
# (a replace of the past coding some rows of which could not be read is not whole: refused unless --yes, B-3495)
UNREAD_REPLACE = ("{rows} of it could not be read (the account, the amount or the voucher it belongs to), in {where}. "
                  "Give --yes to replace the past coding without them.")  # fmt: skip
# (a replace with no row: refused, as the page refuses it, B-1405, B-3124)
NOTHING_TO_REPLACE = (
    "Its files have no row under their column names, and with --mode replace that would empty the "
    "{what}: nothing was loaded, and what was kept is as it was."
)
# (a refresh of a table nothing changed in since the last pull: its report's column titles alone, loaded as such; the
# voucher list's, the G/L lines' and the suppliers' loaders take it so themselves, the others' refuse a file of no row)
# (refused by the command's options or the files' type alone, before a row is read: by the load and a dry run alike)
SUPPLIERS_KEPT = ("Suppliers are never deleted, so they are not loaded with --mode replace: load them with --mode "
                  "upsert, which adds and updates them.")  # fmt: skip
VENDOR_INFO_BOOK = ("The vendor information list is read from its Excel workbook (.xlsx), as JD Edwards saves it: load "
                    "that file.")  # fmt: skip
JOURNAL_BY_COMPANY = ("The past coding is not replaced by company: a journal file holds several companies' vouchers. "
                      "Load it with --mode upsert, or --mode replace without --by-company.")  # fmt: skip
# (what a replace by files of no row would empty, by report; any other report's such replace: ``NO_ROW_REPLACE``)
EMPTIED = {"vouchers": "voucher list", "journal": "past coding", "gl_lines": "past coding", "receivers": "receipts"}
NO_ROW_REPLACE = ("Its files have no row under their column names, so with --mode replace there is nothing to load in "
                  "the place of the {what} kept: nothing was loaded, and what was kept is as it was.")  # fmt: skip
NO_ROW_CHANGED = "Its files have no row under their column names: nothing changed since the last pull, nothing to load."
NO_ROW_REFUSED = {"companies": "companies", "fiscal": "fiscal date patterns", "aai": "AAIs", "chart": "chart",
                  "units": "business units", "payment_terms": "payment terms", "tax_areas": "tax areas",
                  "purchase_orders": "purchase orders", "receivers": "receipts"}  # fmt: skip
# (such a file of a table nothing is loaded of yet: no last pull to have changed since, B-3480; a company always has a
# chart, business units and set-up tables, but may have no open purchase order or receipt yet)
NO_ROW_FIRST = ("Its files have no row under their column names, and nothing of the {what} is loaded yet, so there "
                "is no earlier pull it could leave unchanged: nothing was loaded. Check the report's data selection "
                "and pull it again.")  # fmt: skip
NO_ROW_NONE = "Its files have no row under their column names: none to load, and none was loaded before."
# (the reports whose loads take such a file as nothing to load themselves, said in the same words when it is the only
# report of its table in the pull: the suppliers are never replaced, an upsert never closes or deletes)
NO_ROW_TAKEN = ("supplier_master", "vouchers", "journal", "gl_lines")
MAY_HAVE_NONE = ("purchase_orders", "receivers")
# (a replace of under half what is kept: a CSV pull has no totals row for the page's cut-short guard to read, B-2434;
# D-369)
SHRINKS = (
    "With --mode replace this pull would leave {pulled} of {companies}, where {kept} {of}kept now: fewer than half, "
    "so a part of the pull may be missing. Nothing was emptied or loaded. Check that every file of the pull is there, "
    "or give --yes to replace them all the same."
)
# (a replace of a chart that looks cut short: ``Store.swap_chart``'s guard, D-272)
CHART_SHORT = (
    "Not loaded: {why}, and the chart was left as it was. If that is what JD Edwards has now, give --yes to load it "
    "all the same."
)
# (a replace of the payment terms, tax areas, companies, AAIs or fiscal date patterns by under half as many: J-95)
TABLE_SHORT = ("Pull the whole report, or load a refresh of the rows changed since without --mode replace (it is "
               "merged into those loaded), or give --yes to replace them all the same.")  # fmt: skip
# (a replace of purchase orders that would close more open orders than it lists: a part of the pull missing, B-3194)
CLOSES = (
    "With --mode replace this pull would close {closed} of its companies and order types, more than the "
    "{listed} it lists, so a part of the pull may be missing. Nothing was closed or loaded. Check that every file of "
    "the pull is there, or give --yes to close them all the same."
)

# (a write that waited for another program's past the database's busy timeout: its transaction kept nothing, B-3417)
BUSY = (
    "The database was busy with another change (another program writing to it, or AP Coder itself) for longer "
    "than AP Coder waits: what this table was writing then was not kept. Run the command again in a minute."
)
# (a table whose rows were saved, the order its dates showed then not kept for a lock held past the wait: its load
# merged, in a write of its own, B-3440)
DATES_BUSY = (
    "Its rows were loaded and stay loaded, but the database was then busy with another change for longer than AP "
    "Coder waits, so the order its dates showed was not kept. Run the same command again in a minute to keep it."
)
# (the order of dates given with --dates not kept for a lock held past the wait: before any table, B-3440)
BUSY_FIRST = (
    "The database was busy with another change (another program writing to it, or AP Coder itself) for longer than "
    "AP Coder waits, as the order of dates given with --dates was being kept: nothing was loaded. Run the command "
    "again in a minute."
)
# (a gap in the running numbers of a table's parts, P01 and P03 without P02, or parts from P02 on: a part not copied; a
# missing last part cannot be told from a pull that ends there, B-3214)
GAP = "{missing} {verb} missing: the pull's other parts are numbered {around}."
GAP_REFUSED = (
    " With --mode replace nothing of it was emptied or loaded. Copy the missing file in with the others, or give "
    "--yes to replace it all the same."
)
# (a table's numbered parts of two file types, P01.csv beside P02.xlsx: loaded as one table, their gaps told over every
# type, B-3503)
MIXED = (
    "{first} to {last} are numbered parts of one table in two file types ({types}): save them alike, all CSV files or "
    "all workbooks."
)
MIXED_REFUSED = (
    " With --mode replace nothing of it was emptied or loaded. Save the parts alike and load them again, or give "
    "--yes to replace it all the same."
)
BOTH_REFUSED = (  # (a part missing and parts of two file types: what was done said once, B-3510)
    " With --mode replace nothing of it was emptied or loaded. Copy the missing file in with the others and save the "
    "parts alike, then load them again, or give --yes to replace it all the same."
)
# (a CSV file that ends inside a quoted cell, a quote opened and never closed: copied or saved cut short, B-3380)
CUT_SHORT = (
    "{name} ends inside a quoted cell (a quote opened and never closed): the file looks cut short. Nothing of this "
    "table was loaded. Copy or save the file again whole."
)
PART_NUMBER_BELOW = 1000  # a running number of parts is below it (a company, a year or a date is not)
# (what names a number a part's, "_P01" or "part 1": such a run starts at 1, so one starting above it lost its first)
PART_MARKER = re.compile(r"(?:^|[^a-z])(?:p|pt|part)[\s_.-]*$", re.IGNORECASE)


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
    yes: bool = False  # (a replace of under half what is kept goes ahead: ``_shrinks``; dates the other way round)
    # by report, how its date columns are read (``jde_dates.look``): their cells given to the readers so
    date_reads: dict[str, jde_dates.Dates] = field(default_factory=dict)
    cleared: set[str] = field(default_factory=set)  # the tables a replace emptied already in this run
    read: int = 0  # the rows of the report being loaded
    done: int = 0  # of them, those loaded (said when it stops part way)
    emptied: bool = False  # the report being loaded emptied its table (a replace: undone when it stops)
    checked: dict[str, tuple[int, set[str]]] = field(default_factory=dict)  # ``_check_order``'s, by report
    # by report, its groups whose rows are apart in the pull (seen again further on): put together by ``_chunks``
    apart: dict[str, set[tuple[str, ...]]] = field(default_factory=dict)
    groups: dict[str, set[tuple[str, ...]]] = field(default_factory=dict)  # its documents (company, type, number)
    # the receipts' date columns: how each writes its dates in all the parts, and a date of each that reads two ways
    receipt_dates: tuple[dict[str, bool | None], list[dict[str, str]]] = ({}, [])
    receipt_raw: bool = False  # (every line number of the receipts' parts ``po.raw_line``: ``po.RAW_LINES``)
    # the receipts' CSV parts' rows of a receipt or reversal (kept), and of a voucher's match (``VOUCHER_MATCHES``)
    receipt_kinds: tuple[int, int] = (0, 0)
    # by report, the dates its order is told from in all the parts (each once): the G/L lines' G/L dates, the voucher
    # list's invoice dates, so a date that reads two ways is read one way whichever chunk it is in (B-3187)
    dates: dict[str, list[str]] = field(default_factory=dict)
    # the G/L lines' documents (company, type, number) and the G/L dates each is on, as written (B-3229)
    dated: dict[tuple[str, str, str], set[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)  # what the report being loaded left out, said as a warning
    # by report, the rows of its groups put together without its rows' own key that repeat another of their group,
    # as its last read of them counted
    repeats: dict[str, int] = field(default_factory=dict)
    # by report, the rows of its own key (``ROW_KEY``) read again in the pull, each kept once, as its last read counted
    twice: dict[str, int] = field(default_factory=dict)
    # what the report being loaded changed of what was kept: how many vouchers' gross or documents' lines, the first
    # few by document number (``--json``'s "changed")
    changed: dict[str, Any] = field(default_factory=dict)
    orders: OrdersSeen | None = None  # the open PO lines' first pass (``_orders_seen``)
    # by report, its rows of JD Edwards' automatic entries (the G/L lines' document type AE, J-90): left out before its
    # rows are counted, chunked or told from (``_rows``), as its first pass counted them
    automatic: dict[str, int] = field(default_factory=dict)
    # what the chart or the business units said last of the accounts a line may be coded to (``chart_cmd.tally_lines``)
    tally: list[str] = field(default_factory=list)

    def forget(self) -> None:
        """What was kept of a table's rows while it loaded (its groups, their dates, its order told), let go once
        another table is read: a large group's 221,000 documents and their G/L dates held while the open PO lines
        load after them came to 1,112 MB at the peak."""
        self.checked, self.groups, self.dates, self.dated = {}, {}, {}, {}
        self.orders = None

    def rows(self, parts: Sequence[Part], raw: bool = False) -> Iterator[list[str]]:
        """The rows of a table's parts, CSV files or workbooks' sheets, one at a time, each in the first part's column
        order, its dates whose order is known as YYYY-MM-DD (``date_reads``; ``raw``: as written)."""
        headers = parts[0].headers
        dates = None if raw else self.date_reads.get(parts[0].key)
        at = {headers.index(c): o for c, o in dates.normal.items() if c in headers} if dates else {}
        for part in parts:
            where = [part.headers.index(h) if h in part.headers else None for h in headers]
            for row in _csv_rows(part) if part.csv else _sheet_rows(part):
                yield jde_dates.normal_row(row if part.headers == headers else [
                    row[i] if i is not None and i < len(row) else "" for i in where], at)  # fmt: skip

    def frame(self, parts: Sequence[Part]) -> Any:
        """A table's parts read whole as one sheet of text cells (``files.rows_frame``): its CSV files and its
        workbooks' sheets."""
        sheets = [p for p in parts if not p.csv]
        frames = [jde_loads._frame(p.path.read_bytes(), p.path.name, p.sheet) for p in sheets]
        if text := [p for p in parts if p.csv]:
            frames.append(files.rows_frame([text[0].headers, *self.rows(text)]))
        if len(frames) == 1:
            return jde_dates.normal_frame(frames[0], self.date_reads.get(parts[0].key))
        import pandas as pd

        return jde_dates.normal_frame(pd.concat(frames, ignore_index=True).fillna(""),
                                      self.date_reads.get(parts[0].key))  # fmt: skip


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


class _Lines:
    """A file's lines as ``csv.reader`` takes them, holding those of the row it is reading: Python's reader ends a
    file cut short inside a quoted cell with that cell as it is, saying nothing (unless ``strict``, which refuses more
    than RFC 4180 does), so a row read once the file has ended is told by its quotes (an odd number: one left open)."""

    def __init__(self, opened: Any) -> None:
        self.opened, self.ended, self.row = opened, False, []

    def __iter__(self) -> _Lines:
        return self

    def __next__(self) -> str:
        try:
            line = next(self.opened)
        except StopIteration:
            self.ended = True
            raise
        self.row.append(line)
        return line


def _csv_rows(part: Part) -> Iterator[list[str]]:
    """A CSV part's rows under its column names, a row at a time, the empty ones left out; ``csv.Error`` for a file
    that ends inside a quoted cell (``CUT_SHORT``)."""
    with part.path.open(encoding=part.encoding, newline="", errors="replace") as opened:
        lines = _Lines(opened)
        for n, row in enumerate(csv.reader(lines, delimiter=part.delimiter)):
            if lines.ended and sum(line.count('"') for line in lines.row) % 2:
                raise csv.Error(CUT_SHORT.format(name=part.path.name))
            lines.row.clear()
            if n > part.at and any(cell.strip() for cell in row):
                yield row


def _sheet_rows(part: Part) -> Iterator[list[str]]:
    """A workbook part's rows under its column names, a row at a time as text cells (the G/L lines' as the journal
    reads a sheet, ``journal.sheet_cell``; the others' as a card reads one, ``files._cell``), the empty ones left
    out: the sheet is never read whole, as a CSV file is not (B-3225)."""
    assert part.sheet is not None
    cell = journal.sheet_cell if part.key == "gl_lines" else files._cell
    rows = chart_file.read_rows(part.path, part.path.name, part.sheet["title"])
    for row in itertools.islice(rows, part.at + 1, None):
        cells = [cell(value) for value in row]
        if any(text.strip() for text in cells):
            yield cells


def bank_named(name: str) -> bool:
    """Whether a file's name says it is JD Edwards' bank accounts: F0030 at its start, in any case, as a pull's other
    names say their table (``_by_name``); whatever its columns."""
    return name.upper().startswith(BANK_TABLE)


def bank_titles(path: Path) -> bool:
    """Whether a CSV file is JD Edwards' bank accounts (``import_specs.bank_header``), by the line of its column
    titles: looked for among its first ``HEADER_ROWS`` lines as the other readers look (title lines above it, a comma
    in them or not), a line at a time up to the first that is a bank file's titles or a report's
    (``import_specs.workbook_report``), each read a byte at a time so that not a byte of the rows under a bank file's
    titles is read, in UTF-16 by its mark or its NULs (``files._encodings``), else as UTF-8."""
    with path.open("rb", buffering=0) as opened:
        start = opened.read(2)
        wide = start.startswith((b"\xff\xfe", b"\xfe\xff")) or (len(start) == 2 and 0 in start)
        encoding = ("utf-16-le" if start[1:] == b"\x00" or start == b"\xff\xfe" else "utf-16-be") if wide else "utf-8"
        line, end = bytearray(b"" if start in (b"\xff\xfe", b"\xfe\xff") else start), "\n".encode(encoding)
        titles: list[str] = []  # the line above, when it may be the column titles (``files.title_cells``)
        for _row in range(HEADER_ROWS):
            while not line.endswith(end) and len(line) < HEAD_BYTES and (unit := opened.read(2 if wide else 1)):
                line += unit
            text = bytes(line).decode(encoding, errors="ignore").lstrip("\ufeff")
            cells = [cell.strip().strip('"') for cell in re.split(r"[,;\t|]", text.strip())]
            if filled := sum(1 for cell in cells if cell):
                if titles and filled <= len(titles):
                    return False  # (the line above was the titles, as the pages take them: this one is data, B-3468)
                if (titles := files.title_cells(cells)) and import_specs.bank_header(cells):
                    return True
            if import_specs.workbook_report(cells) is not None or not text.endswith("\n"):
                return False
            line = bytearray()
    return False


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
        if sheet.get("bank"):
            part.problem = BANK_SHEET
        elif key not in REPORTS:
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


def _missing_parts(parts: Sequence[Part]) -> tuple[str, str]:
    """(what is said of a gap in a report's numbered parts, of its parts of two file types: "" for none): files named
    alike but for their last number and their file type (a gap told over every type, B-3503; .csv and .CSV are one
    type, B-3523),
    a running number of parts named as parts (``PART_MARKER``: "_P02", "part 2"; below ``PART_NUMBER_BELOW``, written
    in fewer than five digits: five are a company's, J-29), whose numbers skip one (1 and 3) name the files missing
    between them, and a run starting above 1 its missing first ones, alone as well (B-3219). A missing last part is
    not guessed, and numbers with no part marker are not checked: a month's or a company's need not run one after
    another."""
    runs: dict[tuple[str, ...], dict[int, tuple]] = {}  # (by name: each number's digits, type, file, name as written)
    for path in dict.fromkeys(part.path for part in parts):
        bits = re.split(r"(\d+)", path.name)
        if len(bits) > 1:
            rest, dot, kind = bits[-1].rpartition(".")
            shape = (*bits[:-2], rest if dot else bits[-1])  # (p01 and P02 one run, as on Windows: B-3541)
            numbers = runs.setdefault(tuple(bit.casefold() for bit in shape), {})
            numbers[int(bits[-2])] = (bits[-2], dot + kind, path.name, shape)
    said, mixed = [], []
    for folded, numbers in runs.items():
        width = len(numbers[min(numbers)][0])
        if max(numbers) >= PART_NUMBER_BELOW or width >= 5 or not PART_MARKER.search(folded[-2]):
            continue
        written = Counter((numbers[n][3], numbers[n][1]) for n in sorted(numbers))  # (a part missing named as most
        types = {kind.lower() for _, kind in written}  # parts are; .csv and .CSV are one type: B-3523)
        gone = [n for n in range(1, max(numbers)) if n not in numbers]
        if gone:
            shape, most = written.most_common(1)[0][0]
            named = [f"{''.join(shape[:-1])}{str(n).zfill(width)}{shape[-1]}{most}" for n in gone[:5]]
            named += [f"{plural(len(gone) - 5, 'other')} between them"] if len(gone) > 5 else []
            said.append(GAP.format(missing=_listed(named), verb="is" if len(gone) == 1 else "are",
                                   around=_listed([numbers[n][0] for n in sorted(numbers)])))  # fmt: skip
        if len(types) > 1:
            first, last = (numbers[n][2] for n in (min(numbers), max(numbers)))
            mixed.append(MIXED.format(first=first, last=last, types=_listed(sorted(types))))
    return " ".join(said), " ".join(mixed)


def _listed(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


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
    # (bank accounts: nothing read past their titles, not even to tell a copy: B-3407)
    banks = {path for path in ordered if path.suffix.lower() in TYPES and bank_named(path.name)
             or path.suffix.lower() == ".csv" and bank_titles(path)}  # fmt: skip
    digests = {path: _digest(path) for path in ordered if path.suffix.lower() in TYPES and path not in banks}
    kept: dict[str, Path] = {}  # each content's file, the shortest name of its copies (B-3133)
    for path in sorted(digests, key=lambda p: len(p.name)):
        kept.setdefault(digests[path], path)
    for path in ordered:
        if path.suffix.lower() not in TYPES:
            said.append(f"{path.name}: not read: a pull's files are .csv or .xlsx.")
            continue
        if path in banks:
            said.append(BANK_FILE.format(name=path.name))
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
# The columns a table's rows are told apart by within their group (F0411's pay item extension, F0911's line number:
# J-29; without them a later pull replaces a group whole, ``LOOSE``), as the pull's guide names them; a
# supplier's number is its group. (Every voucher list has its pay item, ``registers.VOUCHER_REQUIRED``; one of a single
# company may lack the company or the document type column, which tell groups apart, not rows: B-3285.)
ROW_KEYS = {"vouchers": (("pay_ext",), "pay item extension (F0411 RPSFXE)"),
            "gl_lines": (("line",), "line number (F0911 JELN)")}  # fmt: skip
# A row's own key in its table (J-29), as the pull's guide names it, with the group's (``GROUPS``): F0411's pay item
# and extension; F0911's line number, line extension and ledger type (J-28: a foreign voucher's CA rows share the AA
# rows' line numbers); F4311's suffix and line number. A row of a key read again in one pull is kept once (``_cut``).
ROW_KEY = {"vouchers": "company, document type, document, pay item and pay item extension",
           "gl_lines": "company, document type, document, G/L date, line number, line extension and ledger type",
           "purchase_orders": "order, order type, order company, suffix and line number"}  # fmt: skip
APART_FILES = 64  # the temporary files the rows of groups apart in a pull are sorted out in, at most
# AP Coder's own temporary folders, told by their name: this command's, of the rows put together (``_chunks``), and the
# JD Edwards files page's, of an upload's files (``web/pages/jde_workbook.py``). One Windows would not delete (a file
# held by an antivirus: a company's rows left in it) is deleted when the next import or upload starts, once older than
# an hour after it was last in use (``LEFT_FOR`` seconds): one in use has its date moved on every ``FRESH_EVERY``
# seconds however long its load (``in_use``), so it is never touched (``tidy``; B-3238)
PULL_TEMP, PAGE_TEMP = "ap-coder-pull-", "apcoder-csv-"
LEFT_FOR = 3600
FRESH_EVERY = 300


def _group_of(key: str, headers: list[str]) -> Callable[[list[str]], tuple[str, ...]]:
    """A row's group in a table that adds up (``GROUPS``), its cells as found by the report's own reader."""
    if key == "vouchers":
        found = registers.voucher_columns(headers)
        where = [headers.index(found[f]) for f in GROUPS[key][0] if f in found]
    elif key == "gl_lines":
        flat = journal.flat_header([headers])[0]
        where = [flat[f] for f in GROUPS[key][0] if f in flat]
    elif key == "purchase_orders":  # (an order: its key as the store keeps it, ``keys.order_key``)
        columns = po.map_columns(_frame_names(headers))
        at = [headers.index(columns[f]) if columns.get(f) else None for f in ("po_number", "order_type",
                                                                              "order_company")]  # fmt: skip
        return lambda row: (order_key(*(row[i] if i is not None and i < len(row) else "" for i in at)),)
    else:
        where = [headers.index(master_columns(headers)["erp_id"])]
    return lambda row: tuple(row[i].strip() if i < len(row) else "" for i in where)


def _keyed(key: str, headers: list[str]) -> str:
    """The column a table lacks to tell its rows apart within their group (``ROW_KEYS``); "" when it has it."""
    if key not in ROW_KEYS:
        return ""
    found = registers.voucher_columns(headers) if key == "vouchers" else journal.flat_header([headers])[0]
    return "" if all(f in found for f in ROW_KEYS[key][0]) else ROW_KEYS[key][1]


def _row_key(key: str, headers: list[str]) -> Callable[[list[str]], tuple[str, ...] | None] | None:
    """A row's own cells within its group (``ROW_KEY``), None for a row without its own number (the pay item, the line
    number: an extension or suffix alone tells no row apart) or without its document or order number; None when the
    table lacks a column of its key (its rows then never taken for repeats here)."""
    if key == "vouchers":
        found = registers.voucher_columns(headers)
        names: tuple[str, ...] = ("company", "doc_type", "pay_item", "pay_ext")
        if not all(f in found for f in (*names, "document")):
            return None
        at, document = [headers.index(found[f]) for f in names[2:]], headers.index(found["document"])
        numbered = 1
    elif key == "gl_lines":  # (the journal's own rule, a file read whole keeping one row a key too)
        return journal.row_key(headers)
    elif key == "purchase_orders":
        columns = po.map_columns(_frame_names(headers))
        if not all(columns.get(f) for f in ("po_number", "order_type", "order_company", "line_number")):
            return None
        at = [headers.index(columns[f]) for f in ("line_number", "erp_line") if columns.get(f)]
        numbered = len(at)
        at += [headers.index(columns["order_suffix"])] if columns.get("order_suffix") else []
        document = headers.index(columns["po_number"])
    else:
        return None

    # (a PO line number that is not one, 'x', is none: the line kept in its own place, as the card keeps it, B-3502)
    number = po._erp_line if key == "purchase_orders" else str

    def own(row: list[str]) -> tuple[str, ...] | None:
        cells = tuple(row[i].strip() if i < len(row) else "" for i in at)
        if not any(map(number, cells[:numbered])) or document >= len(row) or not row[document].strip():
            return None
        return cells

    return own


def _rows(run: Run, key: str, parts: list[Part], raw: bool = False, counted: bool = False) -> Iterator[list[str]]:
    """A table's rows (``Run.rows``) but, of the G/L lines, JD Edwards' automatic entries (``journal.automatic_entry``,
    J-90): left out, so the rest is read, chunked and loaded as the same pull without them; ``counted``: how many were
    left out kept in ``run.automatic`` (the first pass's)."""
    automatic = journal.automatic_entry(parts[0].headers) if key == "gl_lines" else None
    if automatic is None:
        yield from run.rows(parts, raw)
        return
    left = 0
    for row in run.rows(parts, raw):
        if automatic(row):
            left += 1
        else:
            yield row
    if counted:
        run.automatic[key] = left


def _check_order(run: Run, table: str, key: str, parts: list[Part], dated: jde_dates.Seen | None = None,
                 decide: Callable[[], None] | None = None) -> tuple[int, set[str]]:  # fmt: skip
    """(how many rows the table's parts have, CSV files and workbooks' sheets alike, the companies of its groups),
    read once a run, with the groups whose rows come again after another's (``run.apart``: a pull split by company or
    period puts a voucher's later row, a void or a retainage release, in another file), put together whether or not
    the file has its rows' own key (``_keyed``: without it, said, ``LOOSE``). What is kept meanwhile is each group's
    key, never its rows. ``dated``: the rows' dates are seen in the same pass, as written, and its order decided
    (``decide``) once all are (``run``)."""
    if key in run.checked:
        if decide is not None and dated is not None:  # (its dates not seen yet)
            for row in _rows(run, key, parts, raw=True):
                dated.add(row)
            decide()
        return run.checked[key]
    group, seen, current, count = _group_of(key, parts[0].headers), set(), None, 0
    apart = run.apart.setdefault(key, set())
    at, dates = _dated(key, parts[0].headers), {}
    rows = _rows(run, key, parts, raw=dated is not None, counted=True)
    for count, row in enumerate(rows, 1):  # noqa: B007 (the rows' count, after it)
        if dated is not None:
            dated.add(row)
        if at is not None and at < len(row):
            dates[row[at].strip()] = None
        now = group(row)
        if now != current:
            if now in seen:
                apart.add(now)
            seen.add(now)
            current = now
            if key == "gl_lines" and len(now) == 4:
                run.dated.setdefault((company_code(now[0]), now[1], now[2].lstrip("0") or now[2]), set()).add(now[3])
    if decide is not None:
        decide()
    # (its dates as the readers are given them: those whose order is known as YYYY-MM-DD, ``Run.rows``)
    reads = run.date_reads.get(key)
    order = reads.normal.get(parts[0].headers[at]) if reads is not None and at is not None else None
    if order is not None:
        dates = dict.fromkeys(str(jde_dates.normal_cell(day, order)).strip() for day in dates)
    run.checked[key] = (count, {g[0] for g in seen if g and key != "supplier_master"})
    run.dates[key] = list(dates)
    run.groups[key] = {g[:3] for g in seen} if key != "supplier_master" else set()
    return run.checked[key]


def _dated(key: str, headers: list[str]) -> int | None:
    """Where the date a table's order of dates is told from is (``Run.dates``): the G/L lines' G/L date, the voucher
    list's invoice date (``registers.vouchers_from_pay_items`` reads its G/L dates by it too); None for none."""
    if key == "gl_lines":
        return journal.flat_header([headers])[0].get("gl_date")
    if key == "vouchers" and (column := registers.voucher_columns(headers).get("invoice_date")):
        return headers.index(column)
    return None


def _chunks(run: Run, key: str, parts: list[Part]) -> Iterator[list[list[str]]]:
    """A table's rows (``Run.rows``) in chunks of ``run.chunk_rows`` at most, each cut where a group ends (a group of
    more rows than that is a chunk of its own), so each group is loaded whole, as the same rows sorted are. The rows
    of a group apart in the pull (``run.apart``) come after the rest, put together: written as they are read to
    temporary files on disk, a group's in one, then each file read back and sorted by group (its rows in their order
    in the pull), so memory holds a chunk and one such file (about 1/64th of those rows), whatever the pull's size
    (B-3272)."""
    group = _group_of(key, parts[0].headers)
    apart = run.apart.get(key)
    if not apart:
        yield from _once(run, key, parts, _cut(run, group, _rows(run, key, parts)))
        return
    with in_use(PULL_TEMP) as folder:
        count = min(APART_FILES, max(1, -(-run.checked[key][0] // run.chunk_rows)))
        paths = [Path(folder) / f"{n}.csv" for n in range(count)]
        handles = [path.open("w", encoding="utf-8", newline="") for path in paths]
        writers = [csv.writer(handle) for handle in handles]

        def together() -> Iterator[list[str]]:
            for row in _rows(run, key, parts):
                if (of := group(row)) in apart:
                    writers[zlib.crc32("\x1f".join(of).encode()) % count].writerow(row)
                else:
                    yield row
            for handle in handles:
                handle.close()
            loose, current, seen = key == "gl_lines" and bool(_keyed(key, parts[0].headers)), None, set()
            repeats = 0
            for path in paths:
                with path.open(encoding="utf-8", newline="") as handle:
                    for row in sorted(csv.reader(handle), key=group):
                        if loose:  # (a repeat told only within its group: ``REPEATS``)
                            if (now := group(row)) != current:
                                current, seen = now, set()
                            repeats += (cells := tuple(row)) in seen
                            seen.add(cells)
                        yield row
            run.repeats[key] = repeats  # (the same each time the table's rows are read)

        try:
            yield from _once(run, key, parts, _cut(run, group, together()))
        finally:
            for handle in handles:
                handle.close()


@contextlib.contextmanager
def in_use(prefix: str) -> Iterator[str]:
    """A temporary folder of AP Coder's own (``prefix``), deleted after (one whose file is held stays, for ``tidy``),
    its date moved on every ``FRESH_EVERY`` seconds while in use, so a sweep started meanwhile by another import or
    upload never takes it, however long the load. (A date, not a marker file: a run that stops dead leaves a folder
    whose date stops too, swept an hour later as any other, on Windows as elsewhere.)"""
    stopped = threading.Event()
    with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as folder:

        def keep_fresh() -> None:
            while not stopped.wait(FRESH_EVERY):
                with contextlib.suppress(OSError):
                    os.utime(folder)

        fresh = threading.Thread(target=keep_fresh, name="ap-coder-temp-in-use", daemon=True)
        fresh.start()
        try:
            yield folder
        finally:
            stopped.set()
            fresh.join()


def tidy() -> None:
    """Delete the temporary folders an earlier import, upload or Load all left (``PULL_TEMP``, ``PAGE_TEMP``, not in
    use for ``LEFT_FOR``: ``in_use``): they hold a company's rows. One whose file is still held stays, for the next
    time; a folder of any other program is never looked at."""
    before = time.time() - LEFT_FOR
    for prefix in (PULL_TEMP, PAGE_TEMP):
        for path in Path(tempfile.gettempdir()).glob(f"{prefix}*"):
            try:
                if path.is_dir() and path.stat().st_mtime < before:
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:  # (gone meanwhile, or not ours to read)
                continue


def _once(run: Run, key: str, parts: list[Part], chunks: Iterable[list[list[str]]]) -> Iterator[list[list[str]]]:
    """``chunks`` (each of whole groups) with a row of a key read before in the pull (``_row_key``) kept once, as last
    read, in the place of its first; how many were dropped counted in ``run.twice`` once all are read."""
    group, own = _group_of(key, parts[0].headers), _row_key(key, parts[0].headers)
    if own is None:
        yield from chunks
        return
    twice = 0
    for chunk in chunks:
        kept: dict[Any, list[str]] = {}
        for n, row in enumerate(chunk):
            cells = own(row)
            kept[(*group(row), cells) if cells is not None else n] = row
        twice += len(chunk) - len(kept)
        yield list(kept.values()) if len(kept) < len(chunk) else chunk
    run.twice[key] = twice  # (the same each time the table's rows are read)


def _cut(run: Run, group: Callable[[list[str]], tuple[str, ...]], rows_in: Iterable[list[str]]
         ) -> Iterator[list[list[str]]]:  # fmt: skip
    """``rows_in`` in chunks of ``run.chunk_rows`` at most, each cut where a group ends."""
    chunk: list[list[str]] = []
    rows: list[list[str]] = []
    current = None
    for row in rows_in:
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
    text = [p for p in mine if p.csv or counted in GROUPS]  # (a table that adds up: its sheets read as its CSV files)
    if text and counted == "receivers":
        pulled, companies = _receipt_rows(run, text)
    else:
        companies = set(_check_order(run, table, counted, text)[1]) if text else set()
        pulled = len(run.groups.get(counted, ())) if text else 0
    for part in [p for p in mine if p not in text]:  # (a workbook's sheet: its rows, each company's, as surveyed)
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


def _closes(run: Run, key: str, parts: list[Part]) -> tuple[str, str]:
    """(why a replace of the purchase orders is refused, "" when it is not; how many open orders it closes, "" for
    none): refused when it would close more open orders of its companies and order types than it lists, unless
    ``--yes`` (as ``_shrinks``)."""
    if run.mode != "replace" or run.store is None or key != "purchase_orders":
        return "", ""
    if _all_csv(parts):  # (of the first pass: each order of the pull)
        orders = _orders_seen(run, parts).orders
        closed, listed = run.store.open_orders_missing(list(orders.values())), len(orders)
    else:
        closed, listed = jde_loads.orders_closing(run.store, [run.frame(parts)])
    if not closed:
        return "", ""
    note = f"With --mode replace it would close {plural(closed, 'open order')} of its companies and order types."
    refused = jde_loads.closes_too_many(closed, listed) and not run.yes
    return CLOSES.format(closed=plural(closed, "open order"), listed=f"{listed:,}") if refused else "", note


def _doubles(run: Run, key: str, parts: list[Part], kept: Store | None) -> str:
    """Why a refresh of the open PO lines (the default mode) is refused before any of it is written ("" when it is
    not), ``--yes`` or not: lines it gives with no JD Edwards line number may be lines kept with one of their orders,
    which would stay beside them, kept twice (``Store.unnumbered_beside``, B-3519). ``kept``: the database (a dry
    run's, read only; None: none to compare with). A CSV pull is told by its first pass (``_orders_seen``), read again
    only for the orders given lines of both kinds."""
    if run.mode == "replace" or kept is None or key != "purchase_orders":
        return ""
    given: dict[str, tuple[set[tuple[str, str]], int]] = {}
    if not _all_csv(parts):
        for row in jde_loads._order_rows(kept, run.frame(parts), closed=True)[0]:
            _line_given(given, row)
    elif (seen := _orders_seen(run, parts)).unnumbered:
        given = {k: (set(), 1) for k in seen.unnumbered - seen.numbered}
        if both := seen.unnumbered & seen.numbered:
            names = _frame_names(parts[0].headers)
            columns = po.map_columns(names)
            rows = iter(run.rows(parts))
            while chunk := list(itertools.islice(rows, run.chunk_rows)):
                read = jde_loads.order_rows(kept, _records(names, chunk), columns, closed=True, raw=seen.raw)[0]
                for row in read:
                    if order_key_of(row) in both:
                        _line_given(given, row)
    orders, lines = kept.unnumbered_beside(given)
    return jde_loads.unnumbered_refused(orders, lines, jde_loads.UNNUMBERED_COMMAND) if orders else ""


def _line_given(given: dict[str, tuple[set[tuple[str, str]], int]], row: dict[str, Any]) -> None:
    """Add a PO line given to its order's in ``given`` (``purchasing.given_keys``)."""
    if key := order_key_of(row):
        numbered, unnumbered = given.get(key, (set(), 0))
        mine, none = given_keys([row])
        numbered |= mine
        given[key] = (numbered, unnumbered + none)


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
        line_at, lines, whole = parts[0].headers.index(columns["line_number"]), False, True
        kind_at, found, matched = parts[0].headers.index(columns["match_type"]), 0, 0
        for row in run.rows(parts):
            count += 1
            kind = row[kind_at].strip() if kind_at < len(row) else ""
            found, matched = found + (kind in (receipts.RECEIPT, receipts.REVERSAL)), matched + (
                kind in receipts.VOUCHER_MATCHES)  # fmt: skip
            companies.add(row[where].strip() if where < len(row) else "")
            if parse_amount(text := row[line_at].strip() if line_at < len(row) else ""):
                lines, whole = True, whole and po.raw_line(text)
            for f, at in dates.items():
                text = row[at] if at < len(row) else ""
                if (order := statements.date_told(text)) is not None:
                    told[f].add(order)
                elif f not in two_ways and statements.reads_two_ways(text):
                    two_ways[f] = text
        orders = statements.column_orders(told)
        run.checked["receivers"] = (count, companies - {""})
        run.receipt_dates = (orders, [{columns[f]: two_ways[f] for f in two_ways}])
        run.receipt_raw = lines and whole
        run.receipt_kinds = (found, matched)
    count, companies = run.checked["receivers"]
    return count, set(companies)


def _matched_only(run: Run, parts: list[Part]) -> int:
    """How many rows of a voucher's match the receivers' parts have when none of them is a receipt or a reversal (JD
    Edwards matching vouchers to PO lines without receipts: nothing to load), else 0. A workbook's sheet is read
    whole, as it loads."""
    if text := [p for p in parts if p.csv]:
        _receipt_rows(run, text)
    found, matched = run.receipt_kinds if text else (0, 0)
    for part in [p for p in parts if not p.csv]:
        at = part.headers.index(receipts.map_columns(part.headers)["match_type"])
        for row in _sheet_rows(part):
            kind = row[at].strip() if at < len(row) else ""
            found, matched = found + (kind in (receipts.RECEIPT, receipts.REVERSAL)), matched + (
                kind in receipts.VOUCHER_MATCHES)  # fmt: skip
    return 0 if found else matched


# The amounts each report's rows are told by (``jde_raw``), and how its columns are found.
AMOUNTS: dict[str, tuple[Any, Callable[[list[str]], dict[str, str]]]] = {
    "purchase_orders": (jde_raw.ORDERS, po.map_columns),
    "receivers": (jde_raw.RECEIPTS, receipts.map_columns),
    "vouchers": (jde_raw.VOUCHERS, registers.voucher_columns),
    "gl_lines": (jde_raw.GL_LINES, lambda headers: match_columns(headers, journal.FLAT_ALIASES)),
}
STREAMED_AMOUNTS = ("vouchers", "gl_lines", "receivers")  # (their CSV parts loaded a chunk at a time: told here)


def _amounts_said(run: Run, key: str, parts: list[Part], sheets: bool = False) -> list[str]:
    """What a report's CSV parts (``sheets``: and its workbooks' sheets) say of amounts written without their decimal
    point (``jde_raw.RAW_AMOUNTS``), read a row at a time, stopping at the first amount with cents."""
    kind, columns_of = AMOUNTS[key]
    amounts = jde_raw.Amounts.of(kind, jde_settings.currencies_of(run.store) if run.store else None)
    for part in [p for p in parts if not p.csv] if sheets else []:
        frame = run.frame([part])
        amounts.add_all(frame.to_dict("records"), columns_of([str(c) for c in frame.columns]))
    if text := [p for p in parts if p.csv]:
        headers = text[0].headers
        columns = columns_of(headers)
        for row in _rows(run, key, text):
            if amounts.cents:
                break
            amounts.add(dict(zip(headers, row, strict=False)), columns)
    return [] if amounts.cents else amounts.said()


def _raw_said(run: Run, key: str, parts: list[Part]) -> list[str]:
    """What a dry run says of a table's numbers written as JD Edwards' tables keep them, without their decimal point
    (J-67), as its load would say it."""
    said = _amounts_said(run, key, parts, sheets=True) if key in AMOUNTS else []
    return _lines_said(run, key, parts) + said


def _lines_said(run: Run, key: str, parts: list[Part]) -> list[str]:
    if key == "gl_lines":  # (JD Edwards' automatic entries, left out: J-90)
        return [journal.automatic_said(run.automatic[key])] if run.automatic.get(key) else []
    if key == "tax_areas":
        frame = run.frame(parts)
        columns = match_columns([str(c) for c in frame.columns], jde_settings.TAX_AREA_ALIASES)
        return jde_settings.tax_area_rates_said(frame.to_dict("records"), columns)
    if key == "purchase_orders" and _all_csv(parts):
        seen = _orders_seen(run, parts)
        raw = [po.RAW_LINES] if seen.lines and any(seen.raw.values()) else []
        return raw + po.retainage_unread([], {}, seen.over)
    if key == "purchase_orders":
        frame = run.frame(parts)
        columns = po.map_columns(list(frame.columns))
        records = frame.to_dict("records")
        read, _skipped = po.rows_from_records(records, columns, pull=True)
        return po.lines_said(read) + po.retainage_unread(records, columns)
    if key == "receivers":
        sheets = [run.frame([p]) for p in parts if not p.csv]
        raw = any(
            po.lines_said(receipts.rows_from_records(f.to_dict("records"), receipts.map_columns(list(f.columns)))[0])
            for f in sheets
        )
        if text := [p for p in parts if p.csv]:
            _receipt_rows(run, text)
            raw = raw or run.receipt_raw
        return [po.RAW_LINES] if raw else []
    return []


def _label(parts: Sequence[Part]) -> str:
    return parts[0].name if len(parts) == 1 else f"{parts[0].name} to {parts[-1].name}"


# --- The loaders ----------------------------------------------------------------------------------------------------


def _store(run: Run) -> Store:
    assert run.store is not None  # (a dry run loads nothing)
    return run.store


def _load_whole(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The payment terms, the tax areas, the companies, the AAIs or the fiscal date patterns: every part one table.
    ``upsert`` merges it into the one loaded by the table's key, none removed (a refresh of the rows changed since,
    J-95); ``replace`` takes the place of the one loaded (``--by-company``: the companies' and the AAIs' rows of the
    pull's companies alone), refused when it holds under half as many unless ``--yes``."""
    _refused_before(run, parts[0].key, parts)
    frame = run.frame(parts)
    counted: dict[str, int] = {}
    try:
        said = jde_loads.load_table(_store(run), WHOLE_CARDS[parts[0].key], frame, run.actor,
                                    merge=run.mode != "replace", anyway=run.yes,
                                    by_company=run.by_company, counted=counted)  # fmt: skip
    except jde_loads.TableShort as exc:  # (said with this command's own ways to go on)
        raise ValueError(f"{exc} {TABLE_SHORT}") from exc
    return len(frame) - counted["left"], said  # (the rows left out never loaded: B-3491)


def _charts(parts: list[Part]) -> list[tuple[Any, str, str]]:
    """The chart's parts as ``chart_cmd.import_files`` takes them: a CSV by its path, a sheet by its workbook."""
    return [(str(p.path), "", p.name) if p.csv else (p.path.read_bytes(), p.sheet["title"], p.name) for p in parts]


def _load_chart(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The chart's files and sheets one load, swapped in once (D-272); a CSV streamed from disk. ``upsert`` merges
    them into the chart kept by each account's business unit, object and subsidiary, none removed (a refresh of the
    accounts changed since, J-71, B-3278); ``replace`` makes them their companies' whole chart, the other companies'
    accounts kept, refused when it looks cut short (each company's against its own accounts kept) unless ``--yes``."""
    _refused_before(run, "chart", parts)
    charts = _charts(parts)
    results: list[dict[str, Any]] = []
    try:
        said = chart_cmd.import_files(_store(run), charts=charts, actor=run.actor, merge=run.mode != "replace",
                                      results=results, short=run.yes)  # fmt: skip
    except ChartCutShort as exc:  # (said with this command's own way to load it all the same)
        raise ValueError(CHART_SHORT.format(why=exc.why)) from exc
    if (moved := results[-1]) and (moved["added"] or moved["updated"] or moved["removed"]):
        run.changed = {"accounts": moved["added"] + moved["updated"] + moved["removed"],
                       **({"first": moved["first"][:CHANGED_SHOWN]} if moved.get("first") else {})}  # fmt: skip
    return results[-1]["kept"], said  # (the rows rejected never loaded: B-3488)


def _load_units(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The business units: a workbook's sheet each, as the workbook loads them; the CSV parts put together first, as
    one sheet (the business unit master is read from a workbook, within its reader's bounds). ``upsert`` merges them
    by their code, none removed (a refresh of the units changed since, J-71); ``replace`` makes them the whole list of
    their companies (D-267: a company may run across two parts), refused as cut short when it would leave a company
    under half its units, unless ``--yes``."""
    _refused_before(run, "units", parts)
    said: list[str] = []
    merge, yes = run.mode != "replace", run.yes
    before = {unit.code: unit for unit in _store(run).business_units()}  # (what the load changed: said, B-3257's way)
    results: list[dict[str, Any]] = []
    for source, sheet in _unit_sources(run, parts):
        said += _units_loaded(run, units_source=source, units_sheet=sheet, merge=merge, anyway=yes, results=results)
    after = {unit.code: unit for unit in _store(run).business_units()}
    if moved := sorted(code for code in before.keys() | after.keys() if before.get(code) != after.get(code)):
        run.changed = {"units": len(moved), "first": moved[:CHANGED_SHOWN]}
    return sum(result["kept"] for result in results), said  # (the rows left out never loaded: B-3489)


def _unit_sources(run: Run, parts: list[Part]) -> Iterator[tuple[bytes, str]]:
    """The business units' workbooks to load, each with its sheet's title: a workbook's sheet each, the CSV parts put
    together as one sheet ("": its first)."""
    for part in [p for p in parts if not p.csv]:
        yield part.path.read_bytes(), part.sheet["title"]  # type: ignore[index]
    if text := [p for p in parts if p.csv]:
        from openpyxl import Workbook

        book = Workbook(write_only=True)
        sheet = book.create_sheet("Units")
        sheet.append(text[0].headers)
        for row in run.rows(text):
            sheet.append(row)
        out = io.BytesIO()
        book.save(out)
        yield out.getvalue(), ""


def _units_short(exc: ChartCutShort) -> ValueError:
    """A refusal of the business units as cut short, said with this command's own way to load them all the same."""
    return ValueError(f"Not loaded: {exc.why}. Check that every file of the pull is there, or give --yes to load it "
                      "all the same.")  # fmt: skip


def _units_loaded(run: Run, **given: Any) -> list[str]:
    """``chart_cmd.import_files`` of the business units, a refusal as cut short said with this command's own way
    to load them all the same."""
    try:
        return chart_cmd.import_files(_store(run), actor=run.actor, **given)
    except ChartCutShort as exc:
        raise _units_short(exc) from exc


def _refused_as_short(run: Run, key: str, parts: list[Part]) -> None:
    """In a dry run of a replace, the refusal its load would give a table as short before it writes (the set-up
    tables, B-3414; the chart, D-272; the business units, B-3270), raised as that load raises it, so the dry run says
    what the real run says (``--yes``: none)."""
    if run.mode != "replace" or run.yes or run.store is None:
        return
    if key in WHOLE_CARDS:
        short = jde_loads.table_short(run.store, WHOLE_CARDS[key], run.frame(parts), run.by_company)
        if short is not None:
            raise ValueError(f"{short} {TABLE_SHORT}")
    elif key == "chart" and (cut := chart_cmd.chart_cut_short(run.store, _charts(parts))) is not None:
        raise ValueError(CHART_SHORT.format(why=cut.why))
    elif key == "units":
        for source, sheet in _unit_sources(run, parts):
            units = chart_file.read_business_units(source, sheet)
            if (cut := run.store.units_replaced(units.rows)[1]) is not None:
                raise _units_short(cut)


def _refused_before(run: Run, key: str, parts: list[Part]) -> None:
    """The refusals of a report's load that hang on the command's options, its files' type or how many rows they have
    alone, never on what a row holds: raised by its load before it writes anything of it and by a dry run alike, in
    the same words (B-3483; a replace by files of no row of any report, B-3484). The past coding's replace is checked
    until it is emptied, once a run."""
    if key in ("supplier_master", "vendor_info") and run.mode == "replace":
        raise ValueError(SUPPLIERS_KEPT)
    if key == "vendor_info" and any(p.csv for p in parts):
        raise ValueError(VENDOR_INFO_BOOK)
    if run.mode != "replace" or (EMPTIED.get(key) == "past coding" and "journal" in run.cleared):
        return
    if key in EMPTIED and not run.read:
        raise ValueError(NOTHING_TO_REPLACE.format(what=EMPTIED[key]))
    if key in NO_ROW_REFUSED and not run.read:  # (no row its load could put in the place of what is kept)
        raise ValueError(NO_ROW_REPLACE.format(what=NO_ROW_REFUSED[key]))
    if key in ("journal", "gl_lines") and run.by_company:
        raise ValueError(JOURNAL_BY_COMPANY)


def _load_suppliers(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The supplier master, by supplier number: a CSV a chunk at a time, a workbook's sheet as the workbook loads it;
    the vendor information list from its workbook (one saved as CSV refused, nothing of it loaded). Never deleted, so
    ``replace`` is refused."""
    _refused_before(run, parts[0].key, parts)
    said: list[str] = []
    for part in [p for p in parts if not p.csv and p.key == "vendor_info"]:
        counted: dict[str, int] = {}
        said += jde_loads._load_sheet(_store(run), part.key, part.path.read_bytes(), part.path.name, part.sheet,
                                      run.actor, counted=counted)  # fmt: skip
        run.done += part.sheet["rows"] - counted["left"]  # (the rows left out never loaded: B-3492)
    if text := [p for p in parts if p.key == "supplier_master"]:  # (its CSV files and sheets one table, B-3225)
        _check_order(run, table, "supplier_master", text)
        no_name, types = 0, Counter[str]()  # (its rows left out, said once for the pull: B-3490)
        for chunk in _chunks(run, "supplier_master", text):
            counted: dict[str, Any] = {}
            lines = jde_loads.load_supplier_master(_store(run), files.rows_frame([text[0].headers, *chunk]),
                                                   run.actor, counted)  # fmt: skip
            left = jde_loads.suppliers_left_said(counted["no_name"], counted["types"])
            said += [line for line in lines if not (line.startswith(jde_loads.BANKS_NOT_READ) and line in said)
                     and line not in left]  # fmt: skip
            no_name, types = no_name + counted["no_name"], types + Counter(counted["types"])
            run.done += counted["kept"]
        said += jde_loads.suppliers_left_said(no_name, dict(types))
    return run.done, said


def _load_vouchers(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """JD Edwards' voucher list, added to the register a chunk at a time (an overlap counted once, a voucher at 0.00
    taken off: ``jde_loads.load_vouchers``); with ``replace`` the register (``by_company``: of the pull's companies)
    emptied first, once every part is seen to be in order."""
    store, text = _store(run), parts  # (its CSV files and workbooks' sheets one table, a voucher cut across two read
    # whole, B-3225)
    count, companies = _check_order(run, table, "vouchers", text)
    _refused_before(run, "vouchers", parts)
    if run.mode == "replace":
        if run.by_company:
            store.clear_erp_register(run.actor, companies=companies)
        else:
            store.clear_erp_register(run.actor)
    said: list[str] = []
    kept = left = no_document = totals = 0
    out: dict[str, list[int]] = {}  # (the vouchers left out, by why: how many, their pay items)
    changed: list[str] = []  # (the vouchers kept before whose gross the pull changed)
    whole: list[str] = []  # (of them, those kept whole before, with no pay items: B-3416)
    whole_left: list[str] = []  # (those kept whole before it showed only voided: left as kept)
    for chunk in _chunks(run, "vouchers", text):
        # (merged into the pay items kept, by F0411's key: a pull of only the rows changed since holds some, J-71; read
        # and written in one transaction, so another load's change between is never put back, B-3351)
        with store.transaction():
            found = jde_loads.jde_vouchers(store, files.rows_frame([text[0].headers, *chunk]), run.dates["vouchers"],
                                           True)  # fmt: skip
            if found is None:
                raise ValueError(files.NO_ROWS)
            refusal, gone = jde_loads.load_vouchers(store, *found, replace=False, whole=False, actor=run.actor)
        kept += 0 if refusal else len(found[0])
        left += gone
        read = found[1]
        changed += read.get("changed", [])
        whole += read.get("changed_whole", [])
        whole_left += read.get("whole_left", [])
        for why, (vouchers, items) in read["skipped"].items():
            if why in LEFT_OUT:  # (one at 0.00 or voided is not left out: it takes an earlier list's off)
                out[why] = [out.get(why, [0, 0])[0] + vouchers, out.get(why, [0, 0])[1] + items]
        totals += read["totals_rows"]
        no_document += len(chunk) - read["pay_items"] - read.get("repeated", 0) - read["totals_rows"]
        unread = sum(items for why, (_vouchers, items) in read["skipped"].items() if why in LEFT_OUT)
        run.done += read["pay_items"] + read.get("repeated", 0) - unread  # (its rows loaded)
    if count:
        said.append(f"Vouchers: {plural(count, 'pay item')} read, {plural(kept, 'voucher')} kept"
                    + (f"; {plural(left, 'voucher')} an earlier list gave taken off (voided)" if left else "")
                    + f". {plural(store.erp_register_count(), 'bill')} on the list now.")  # fmt: skip
    if changed or whole_left:  # (said every time: a change to what was kept is seen the day it happens)
        said.append(jde_loads.changed_said(changed, whole, whole_left))
    if changed:
        run.changed = {"vouchers": len(changed), "first": [jde_loads.document(k) for k in changed[:CHANGED_SHOWN]]}
    if whole_left:
        run.changed |= {"kept_whole_left": len(whole_left)}
    # (what was left out and why, as the page says it: registers.vouchers_said, B-3231)
    why = [f"{plural(vouchers, 'voucher')} {reason} ({plural(items, 'pay item')})"
           for reason, (vouchers, items) in out.items()]  # fmt: skip
    why += [f"{plural(no_document, 'row')} with no document number"] if no_document else []
    why += [f"{plural(totals, 'totals row')}"] if totals else []
    run.notes += [f"Left out: {'; '.join(why)}."] if why else []
    return run.done, said


def _forget_journals(run: Run, key: str, parts: list[Part]) -> list[str]:
    _refused_before(run, key, parts)
    if run.mode != "replace" or "journal" in run.cleared:
        return []
    run.cleared.add("journal")
    forgotten = _store(run).forget_journals(run.actor)
    return [f"Every journal file loaded before forgotten ({plural(forgotten, 'voucher')})."]


def _journal_said(outcome: str, said: list[str]) -> None:
    if outcome in (journal_cmd.REFUSED, journal_cmd.DIFFERS):
        raise ValueError(said[-1])


def _load_printed(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The Transaction Journal (R09321) saved as CSV: a printed report, each file whole (``journal_cmd.load``)."""
    said = _forget_journals(run, "journal", parts)
    unread: dict[str, list[str]] = {}  # (by file, its rows that could not be read: each file read whole)
    undated: dict[str, list[str]] = {}  # (by file, the rows of its vouchers kept with no G/L date: B-3501)
    year_first: dict[str, None] = {}  # (its G/L dates left unread as they may be written year first: B-3797)
    for part in parts:
        loaded: dict[str, Any] = {}
        outcome, lines = journal_cmd.load(
            _store(run), part.path.read_bytes(), part.name, actor=run.actor, learn=False, result=loaded
        )  # (learned once the run is done)
        _journal_said(outcome, lines)
        said.append(lines[-1])
        run.done += 1
        if rows := [str(n) for n in loaded.get("unreadable", ())]:
            unread[part.name] = rows
        if rows := [str(n) for n in loaded.get("undated", ())]:
            undated[part.name] = rows
        year_first |= dict.fromkeys(loaded.get("year_first", ()))
    if unread:
        count = sum(map(len, unread.values()))
        if run.mode == "replace" and not run.yes:  # (undone in its one transaction: B-3495)
            where = "; ".join(f"{name}, row {_first(rows)}" for name, rows in unread.items())
            raise ValueError(UNREAD_REPLACE.format(rows=plural(count, "row"), where=where))
        run.notes.append(journal.unreadable_said(count, "; ".join(f"in {name}, row {_first(rows)}"
                                                                  for name, rows in unread.items())))  # fmt: skip
    if undated:
        run.notes.append(journal.undated_said(sum(map(len, undated.values())), "; ".join(
            f"in {name}, row {_first(rows)}" for name, rows in undated.items())))  # fmt: skip
    run.notes += [journal.year_first_said(tuple(year_first))] if year_first else []
    return run.done, said


def _load_gl_lines(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The G/L lines of the vouchers, its CSV files and workbooks' sheets one table (a document cut across two read
    whole, B-3225), a chunk at a time, each chunk a journal file "<file> (rows a-b)" (the same chunk again: nothing
    added)."""
    store, text = _store(run), parts
    _check_order(run, table, "gl_lines", text)
    said = _forget_journals(run, "gl_lines", text)
    first, already, unread, undated, kept, refusal = 1, 0, 0, 0, False, ""
    year_first: dict[str, None] = {}  # (the pull's G/L dates left unread as they may be written year first: B-3797)
    # (what the reader left out besides, put together over the chunks and said once: B-3486)
    left: dict[str, Any] = {"voided": set(), "reversing": set(), "reversing_rows": 0, "ledgers": Counter(),
                            "titles_totals": [0, 0]}  # fmt: skip
    documents: dict[str, list[str]] = {"replaced": [], "kept_as_was": []}  # (what the pull changed of what was kept)
    pull = journal_cmd.pull_objects(store, _gl_sample(run, text))  # (a line's kind whatever its chunk, B-3255)
    masters = journal_cmd.Masters()  # (the vendor master and the chart read once, again only when changed)
    for chunk in _chunks(run, "gl_lines", text):
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\r\n")
        writer.writerow(text[0].headers)
        writer.writerows(chunk)
        name = f"{_label(text)} (rows {first:,}-{first + len(chunk) - 1:,})"
        # (a voucher kept from an earlier pull: once, B-3175, its lines merged into those kept, B-3259; one order and
        # one set of objects for the pull, B-3187, B-3255)
        loaded: dict[str, Any] = {}
        outcome, lines = journal_cmd.load(store, out.getvalue().encode("utf-8-sig"), name, actor=run.actor, once=True,
                                          gl_dates=run.dates["gl_lines"], pull=pull, result=loaded,
                                          day_first=_given(run, "gl_lines"), masters=masters,
                                          told=False)  # fmt: skip
        _journal_said(outcome, lines)
        for kind, numbers in loaded.get("documents", {}).items():
            documents[kind] += numbers
        # (its rows loaded before, counted as the load's line counts them: those its reader leaves out apart, B-3517)
        already += len(chunk) - loaded.get("left_out", 0) if outcome == journal_cmd.SAME_FILE else 0
        said += [] if outcome in (journal_cmd.SAME_FILE, journal_cmd.NOTHING_KEPT) else [lines[-1]]
        kept |= outcome != journal_cmd.NOTHING_KEPT
        refusal = refusal or (lines[-1] if outcome == journal_cmd.NOTHING_KEPT else "")
        first += len(chunk)
        unread += len(loaded.get("unreadable", ()))  # (numbered by the chunk: the files named instead, B-3485)
        undated += len(loaded.get("undated", ()))  # (B-3501)
        year_first |= dict.fromkeys(loaded.get("year_first", ()))  # (the whole pull's, each chunk read by it)
        run.done += len(chunk) - loaded.get("left_out", 0)
        left["voided"] |= set(loaded.get("voided", ()))
        left["reversing"] |= set(loaded.get("reversing", ()))
        left["reversing_rows"] += loaded.get("reversing_rows", 0)
        left["ledgers"].update(dict(loaded.get("ledgers", ())))
        left["titles_totals"] = [
            a + b for a, b in zip(left["titles_totals"], loaded.get("titles_totals", (0, 0)), strict=True)
        ]
    if refusal and not kept:  # (no chunk kept a voucher: refused as the reader refuses such a file, B-3495)
        raise ValueError(refusal)
    if unread and run.mode == "replace" and not run.yes:  # (undone in its one transaction: B-3495)
        raise ValueError(UNREAD_REPLACE.format(rows=plural(unread, "row"), where=_label(text)))
    if already:
        said.append(f"{plural(already, 'row')} loaded before, by an earlier load of the same pull: nothing added.")
    run.notes += [journal.unreadable_said(unread, f"in {_label(text)}")] if unread else []
    run.notes += [journal.undated_said(undated, f"in {_label(text)}")] if undated else []
    run.notes += [journal.year_first_said(tuple(year_first))] if year_first else []  # (B-3797's, its chunks' unread)
    said += _documents_said(run, documents)
    if run.automatic.get("gl_lines"):  # (left out before the rows were chunked: J-90)
        said.append(journal.automatic_said(run.automatic["gl_lines"]))
    said += journal.left_out_said({**left, "ledgers": sorted(left["ledgers"].items())})
    if not pull[0]["tax"]:  # (no tax object given, saved, named by the AAIs or told by the lines: B-3400)
        said += [journal_cmd.NO_TAX_OBJECT, *([journal_cmd.KEPT_KIND] if journal_cmd.kept_without_tax(store) else [])]
    said += [line.strip() for line in pull[1] if journal_cmd.NOT_SAVED in line]  # (B-3413)
    if moved := _forget_moved(run):
        said.append(f"{plural(moved, 'voucher')} kept before on its G/L date read the other way round (this pull "
                    "lists the same document on the date as it reads it now): taken out of the past coding, kept "
                    "once.")  # fmt: skip
    return run.done, said


def _documents_said(run: Run, documents: dict[str, list[str]]) -> list[str]:
    """What a pull of the G/L lines says of the documents kept before whose lines it changed and of those it kept as
    they were (B-3259), the first few by document number (``run.changed``: ``--json``'s too); none: nothing."""
    said = []
    if changed := documents["replaced"]:
        its = "its" if len(changed) == 1 else "their"
        said.append(f"{plural(len(changed), 'document')} kept before changed {its} lines: {_first(changed)}.")
        run.changed |= {"documents": len(changed), "first": changed[:CHANGED_SHOWN]}
    if same := documents["kept_as_was"]:
        was, it, its = ("was", "it", "its") if len(same) == 1 else ("were", "they", "their")
        said.append(f"{plural(len(same), 'document')} kept before {was} kept as {it} {was}: this pull holds fewer of "
                    f"{its} lines, which do not add up to nothing, or lines that would no longer balance with those "
                    f"kept ({_first(same)}). A pull with the line number (F0911 JELN) merges a document's lines "
                    "changed since; a document kept before without line numbers takes them from the next pull that "
                    "lists all its lines.")  # fmt: skip
        run.changed |= {"kept_as_was": len(same), "kept_first": same[:CHANGED_SHOWN]}
    return said


def _first(numbers: list[str]) -> str:
    more = f" and {len(numbers) - CHANGED_SHOWN:,} more" if len(numbers) > CHANGED_SHOWN else ""
    return ", ".join(numbers[:CHANGED_SHOWN]) + more


def _gl_sample(run: Run, parts: list[Part]) -> Iterator[bytes]:
    """The G/L lines their payable and tax objects are worked out from, chunk by chunk as CSV files: every document of
    a pull of up to ``OBJECT_SAMPLE_ROWS`` rows, else the documents picked by their key (its CRC-32), about that many
    rows spread across the pull, whatever the chunks."""
    group = _group_of("gl_lines", parts[0].headers)
    step = -(-run.checked["gl_lines"][0] // OBJECT_SAMPLE_ROWS)
    for every in _chunks(run, "gl_lines", parts):
        chunk = [row for row in every if step < 2 or zlib.crc32("\x1f".join(group(row)).encode()) % step == 0]
        if not chunk:
            continue
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\r\n")
        writer.writerow(parts[0].headers)
        writer.writerows(chunk)
        yield out.getvalue().encode("utf-8-sig")


def _forget_moved(run: Run) -> int:
    """How many vouchers kept before of the documents the whole pull lists (``run.dated``) were taken out, as kept on
    a date the pull read the other way round when it could not tell which (B-3229), each read as the pull reads it
    (``journal.read_gl_dates``). Never a date the pull does not list: a pull of only the rows changed since says
    nothing of it (B-3260); nor a copy kept by a file that read its dates the same way (B-3412). A replace
    forgot every journal first: none."""
    if run.mode == "replace" or not run.dated:
        return 0
    given = _given(run, "gl_lines")
    read = journal.read_gl_dates(run.dates.get("gl_lines", ()), given)
    dated, swapped = {}, {}
    for key, texts in run.dated.items():
        dated[key] = {read[t][0] for t in texts if t in read and read[t][0]}
        swapped[key] = {read[t][1] for t in texts if t in read and read[t][1]}
    day_first = journal.gl_date_order(run.dates.get("gl_lines", ()))[0] if given is None else given
    return _store(run).forget_moved(dated, swapped, "day first" if day_first else "month first")


def _given(run: Run, key: str) -> bool | None:
    """The order kept or chosen for the G/L dates of a pull that does not tell it (``jde_dates``), else None."""
    dates = run.date_reads.get(key)
    return dates.given("gl_date") if dates else None


@dataclass
class OrdersSeen:
    """What a first pass over a pull's open PO lines (its CSV parts) tells of them all, before any is loaded: how many
    rows and PO lines they have, how each column of line numbers is written (``po.raw_lines``: B-3227, B-3256), each
    order (its key: its ``po_number``, ``order_type`` and ``order_company``) and the order of each line whose retainage
    percent is above 100 (``po.retainage_over``); the orders given a line with no JD Edwards line number
    (``unnumbered``) and those given one with a number (``numbered``), by key (``_doubles``, B-3519)."""

    count: int
    lines: int
    raw: dict[str, bool]
    orders: dict[str, dict[str, str]]
    over: list[str]
    unnumbered: set[str] = field(default_factory=set)
    numbered: set[str] = field(default_factory=set)


def _all_csv(parts: Sequence[Part]) -> bool:
    return bool(parts) and all(p.csv for p in parts)


def _frame_names(headers: Sequence[str]) -> list[str]:
    """The names a sheet of these column names reads under (``files.rows_frame``): a blank one "Unnamed: N", a second
    of one name with ".1"."""
    names: list[str] = []
    for j, cell in enumerate(headers):
        name = cell or f"Unnamed: {j}"
        while name in names:
            name += ".1"
        names.append(name)
    return names


def _records(names: list[str], rows: Iterable[list[str]]) -> list[dict[str, str]]:
    """Rows as a sheet read whole gives them (``files.rows_frame``'s records): {name: cell}, a short row filled."""
    return [dict(zip(names, row + [""] * (len(names) - len(row)), strict=False)) for row in rows]


def _orders_seen(run: Run, parts: list[Part]) -> OrdersSeen:
    """The open PO lines' first pass (``OrdersSeen``), once a run, which also finds the orders whose lines are apart in
    the pull (``run.apart``), for ``_chunks`` to load each order whole. What is kept is each order's key, never its
    lines."""
    if run.orders is not None:
        return run.orders
    headers = parts[0].headers
    names = _frame_names(headers)
    columns = po.map_columns(names)
    told = {f: po.RawLines() for f in ("line_number", "erp_line") if columns.get(f)}
    at = {f: names.index(columns[f]) for f in told}
    group, current, seen = _group_of("purchase_orders", headers), None, set()
    apart = run.apart.setdefault("purchase_orders", set())
    orders: dict[str, dict[str, str]] = {}
    over: list[str] = []
    marked: tuple[set[str], set[str]] = (set(), set())  # (the orders given a line without a number, with one)
    count = lines = 0
    batch: list[list[str]] = []

    def tell(rows: list[list[str]]) -> int:
        records = _records(names, rows)
        over.extend(po.retainage_over(records, columns))
        read, _skipped = po.rows_from_records(records, columns, pull=True, raw={})  # (its orders: their keys)
        for row in read:
            if key := order_key(row["po_number"], row["order_type"], row["order_company"]):
                orders.setdefault(key, {f: row[f] for f in ("po_number", "order_type", "order_company")})
                marked[bool(row["erp_line"])].add(key)
        return len(read)

    for row in run.rows(parts):
        count += 1
        for f, i in at.items():
            told[f].add(row[i] if i < len(row) else "")
        now = group(row)
        if now != current:
            if now in seen:
                apart.add(now)
            seen.add(now)
            current = now
        batch.append(row)
        if len(batch) >= run.chunk_rows:
            lines += tell(batch)
            batch = []
    lines += tell(batch) if batch else 0
    run.checked["purchase_orders"] = (count, set())  # (for ``_chunks``)
    run.orders = OrdersSeen(count, lines, {f: bool(t) for f, t in told.items()}, orders, over, *marked)
    return run.orders


def _load_orders(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """The open purchase order lines of every part as one load. ``upsert``: a refresh of the lines changed since
    (J-71), each merged into its order kept by its own key (F4311's, J-29), the order's other lines kept, a line the
    pull marks closed or cancelled closed (B-3279); ``replace``: the pull is whole, an order's lines replace its own and
    an open order of its companies and order types it no longer lists is closed (D-361). CSV parts are loaded
    ``run.chunk_rows`` rows of whole orders at a time (``_chunks``), what is told of the whole pull told first
    (``_orders_seen``): a large group's 200,000 lines read whole took 881 MB; a workbook's sheet is read whole."""
    _refused_before(run, "purchase_orders", parts)
    if _all_csv(parts):
        return _load_orders_streamed(run, parts)
    frames = [jde_loads._frame(p.path.read_bytes(), p.path.name, p.sheet) for p in parts if not p.csv]
    if text := [p for p in parts if p.csv]:
        frames.append(files.rows_frame([text[0].headers, *run.rows(text)]))
    rows = sum(len(frame) for frame in frames)
    merge, store = run.mode != "replace", _store(run)
    results: list[dict[str, Any]] = []
    said = jde_loads.load_orders(store, frames, close_missing=not merge, actor=run.actor, merge=merge, results=results)
    if merge and (moved := results[-1])["changed"]:
        lines = sum(moved["lines_merged"].values())
        run.changed = {"orders": moved["changed"], "lines": lines, "first": moved["first"][:CHANGED_SHOWN]}
    return rows - results[-1]["rows_skipped"], said  # (the rows skipped never loaded: B-3487)


def _load_orders_streamed(run: Run, parts: list[Part]) -> tuple[int, list[str]]:
    """``_load_orders`` of a pull's CSV parts, an order at a time: each chunk's lines as ``jde_loads.load_orders``
    reads a sheet's (its line numbers as the whole pull writes them), merged or replacing its orders' own; a replace
    closes the open orders of its companies and order types it no longer lists once all are loaded; what was done is
    said and logged once, as one load (one that stops after a chunk was written: what it wrote, so the checks read the
    POs again)."""
    seen, store, merge = _orders_seen(run, parts), _store(run), run.mode != "replace"
    names = _frame_names(parts[0].headers)
    columns = po.map_columns(names)
    amounts = jde_raw.Amounts.of(jde_raw.ORDERS, jde_settings.currencies_of(store))
    counts = {"orders": 0, "added": 0, "updated": 0, "lines": 0}
    moved, changed, first, headers = {"added": 0, "changed": 0, "closed": 0, "unnumbered": 0}, 0, [], 0
    lines = skipped = waiting = 0
    try:
        for chunk in _chunks(run, "purchase_orders", parts):
            records = _records(names, chunk)
            amounts.add_all(records, columns)
            read, left = jde_loads.order_rows(store, records, columns, closed=merge, raw=seen.raw)
            skipped += left
            rows: dict[tuple[str, ...], dict[str, Any]] = {}
            for row in read:
                rows[jde_loads.order_line_key(row, len(rows))] = row
            waiting += len(chunk) - left  # (the rows skipped never loaded: B-3487)
            if not rows:
                continue
            result = store.import_purchase_orders(list(rows.values()), actor=run.actor, merge=merge, log=False)
            counts = {k: n + result[k] for k, n in counts.items()}
            if merge:
                moved = {k: n + result["lines_merged"][k] for k, n in moved.items()}
                changed, first = changed + result["changed"], first + result["first"]
                headers += result["headers"]
            lines += len(rows)
            run.done, waiting = run.done + waiting, 0
    except BaseException:
        if lines:  # (the chunks written stay: their load recorded, the POs' count of changes moved; B-3324)
            with contextlib.suppress(Exception):
                store.log_event("pos_imported", actor=run.actor, detail={**counts, "replace_all": False})
        raise
    if not lines:
        raise ValueError(jde_loads.NO_ORDER_LINE.format(skipped=plural(skipped, "row")))
    run.done += waiting
    if merge:
        counts |= {"lines_merged": moved, "changed": changed, "first": first[:CHANGED_NAMED], "headers": headers}
    else:  # (the whole pull: D-344, as ``Store.import_purchase_orders``' ``close_missing``)
        counts["closed"] = store.close_orders_missing(list(seen.orders.values()))
    store.log_event("pos_imported", actor=run.actor, detail={**counts, "replace_all": False})
    if merge and changed:
        run.changed = {"orders": changed, "lines": sum(moved.values()), "first": first[:CHANGED_SHOWN]}
    raw = [po.RAW_LINES] if any(seen.raw.values()) else []
    more = [*raw, *amounts.said(), *po.retainage_unread([], {}, seen.over)]
    # (a row given again, kept once as last read, is counted as skipped, as the voucher list's are: B-3515)
    loaded = seen.count - skipped - run.twice.get("purchase_orders", 0)
    return loaded, jde_loads.orders_said(counts, lines, skipped, merge, more)


def _load_receivers(run: Run, table: str, parts: list[Part]) -> tuple[int, list[str]]:
    """JD Edwards' receivers (F43121): each receipt and reversal kept by the table's key (J-29), a row loaded again
    replacing itself; a CSV ``run.chunk_rows`` rows at a time, a workbook's sheet as the workbook loads it. With
    ``replace`` the receipts (``by_company``: of the pull's orders' companies) are cleared first."""
    store, text = _store(run), [p for p in parts if p.csv]
    _count, companies = _receipt_rows(run, text) if text else (0, set())
    _refused_before(run, "receivers", parts)
    if matched := _matched_only(run, parts):  # (no receipt to load: nothing emptied, nothing kept)
        return 0, [receipts.matched_only(matched, receiving=store.receipt_count() > 0)]
    if run.mode == "replace":
        for part in [p for p in parts if not p.csv]:
            companies |= set(part.sheet.get("companies") or {})
        store.clear_receipts(companies if run.by_company else None, actor=run.actor)
        run.emptied = True
    said: list[str] = []
    for part in [p for p in parts if not p.csv]:
        counted: dict[str, int] = {}
        said += jde_loads._load_sheet(store, "receivers", part.path.read_bytes(), part.path.name, part.sheet,
                                      run.actor, dates=run.date_reads.get("receivers"), counted=counted)  # fmt: skip
        run.done += part.sheet["rows"] - counted.get("left", 0)  # (the rows skipped never loaded: B-3493)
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
            rows, left = receipts.rows_from_records(records, columns, orders, run.receipt_raw)
            if rows:  # (a chunk of other match types alone: nothing of it kept, the table carries on)
                done = store.import_receipts(rows, actor=run.actor)
                added, updated = added + done["added"], updated + done["updated"]
                run.done += done["added"] + done["updated"]  # (the rows kept, never those skipped: B-3232)
            skipped += left
            chunk = []
    if not added + updated:
        raise ValueError(f"No receipt or reversed receipt (match type 1 or 4) with an order number and a line "
                         f"({plural(skipped, 'row')} skipped): nothing was loaded.")  # fmt: skip
    said.append(f"Receipts: {added:,} added, {updated:,} updated"
                + (f", {plural(skipped, 'row')} skipped (a voucher's match, or no order number or line)." if skipped
                   else "."))  # fmt: skip
    said += receipts.dates_said(two_ways, columns, orders) + ([po.RAW_LINES] if run.receipt_raw else [])
    return run.done, said


# The accounts a line may be coded to, said again once the past coding changed them since the chart said them
TALLY_NOW = "With the past coding loaded, accounts a line may be coded to"
CHANGED_SHOWN = 10  # the vouchers or documents ``--json`` names of those whose kept gross or lines changed
# Why a voucher of the voucher list can't be kept: left out, its rows not loaded (B-3231); a voided voucher's adjusting
# row alone too (B-3343, B-3415).
LEFT_OUT = (registers.NO_INVOICE_NUMBER, registers.NO_SUPPLIER, registers.NO_AMOUNT, registers.NO_FOREIGN,
            registers.ADJUSTED_ONLY)  # fmt: skip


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


def _nothing_changed(said: dict[str, Any], key: str, table: str, loaded: list[str], kept: Store | None) -> None:
    """Report ``key`` of ``table`` said as loaded with nothing changed: its files have no row (``NO_ROW_CHANGED``).
    When ``kept`` (the database, a dry run's read only; None: none) holds nothing of the table yet, a first load, not a
    refresh (B-3480): said so (``NO_ROW_NONE``) for the open PO lines and the receipts, else ``ValueError``
    (``NO_ROW_FIRST``)."""
    first = not _holds(kept, key)
    if first and key not in MAY_HAVE_NONE:
        raise ValueError(NO_ROW_FIRST.format(what=NO_ROW_REFUSED[key]))
    said["said"].append(NO_ROW_NONE if first else NO_ROW_CHANGED)
    said["done"].append(key)
    said["loaded"] = not said["failed"]
    loaded += [] if table in loaded else [table]


def _none_read(work: Run, key: str, table: list[Part], said: dict[str, Any], kept: Store | None) -> None:
    """Say a report of ``NO_ROW_TAKEN`` whose files have no row, loaded as nothing, as the other tables say theirs:
    nothing changed since the last pull, or none loaded before; not when another report of its table is in the pull,
    nor of files whose rows were all left out as JD Edwards' automatic entries (B-3610)."""
    if work.read or work.automatic.get(key) or key not in NO_ROW_TAKEN or work.mode == "replace":
        return
    if {p.key for p in table} != {key}:
        return
    said["said"].append(NO_ROW_CHANGED if _holds(kept, key) else NO_ROW_NONE)


def _holds(kept: Store | None, key: str) -> bool:
    """Whether ``kept`` holds rows of the table of ``key`` (one of ``NO_ROW_REFUSED`` or ``NO_ROW_TAKEN``) already,
    loaded before."""
    if kept is None:
        return False
    if key in WHOLE_CARDS:
        return bool(jde_loads.kept_table(kept, WHOLE_CARDS[key]))
    if key == "chart":
        return kept.has_chart()
    if key == "units":
        return bool(kept.business_units())
    if key == "supplier_master":
        return kept.has_vendor_master()
    if key == "vouchers":
        return kept.erp_voucher_count() > 0
    if key in ("journal", "gl_lines"):
        return kept.journal_voucher_count() > 0
    return kept.has_purchase_orders() if key == "purchase_orders" else kept.receipt_count() > 0


def _named(key: str) -> str:
    """A report as said when its table has another report in the pull (``SPECS``' report)."""
    return SPECS[key].report if key in SPECS else key


def _rows_in(part: Part) -> int:
    return part.sheet["rows"] if part.sheet else 1 if part.key == "journal" else sum(1 for _row in _csv_rows(part))


def _count(run: Run, table: str, key: str, parts: list[Part], dated: jde_dates.Seen | None = None,
           decide: Callable[[], None] | None = None) -> int:  # fmt: skip
    """How many rows a report's parts have (a workbook's sheet as surveyed; a printed journal a file), a group out of
    order refused. ``dated``, ``decide``: its order of dates told from its rows and decided (``run``), in the same pass
    when it has groups (``_check_order``), else before they are counted."""
    if key in GROUPS:  # (its CSV files and sheets read as one table)
        return _check_order(run, table, key, parts, dated, decide)[0]
    if key == "purchase_orders" and _all_csv(parts):  # (its first pass: ``_orders_seen``)
        return _orders_seen(run, parts).count
    if dated is not None and decide is not None:
        for row in run.rows(parts, raw=True):
            dated.add(row)
        decide()
    return sum(_rows_in(p) for p in parts)


def _decided(run: Run, key: str, dated: jde_dates.Seen, said: list[str], settings: Any, given: bool | None,
             anyway: str) -> None:  # fmt: skip
    """A table's order of dates decided of its rows seen (``jde_dates.Seen``), before anything of it is written: a pull
    showing the other order than the one kept refused (``ValueError``), nothing written; what to say added to
    ``said``."""
    found = dated.decide(settings, given, run.yes)
    if found.refused:
        raise ValueError(found.refused + anyway)
    run.date_reads[key] = found
    said += found.said


def unlabelled(why: str) -> str:
    """A refusal said under its table's "not loaded." without the "Not loaded: " its own words begin with (the past
    coding's reader's, the chart's and the business units' guards, as a card says them alone): said once (B-3516)."""
    rest = why.removeprefix("Not loaded: ")
    return rest[:1].upper() + rest[1:] if rest != why else why


def _not_loaded(label: str, exc: Exception, stopped: str, others: list[str]) -> str:
    """What ``run`` says of a table it could not load: why (the database busy past the wait, or the refusal said once,
    ``unlabelled``), what of it was undone or kept (``stopped``), and the tables loaded before it, which stay."""
    before = f" The tables loaded before it stay loaded ({', '.join(others)})." if others else ""
    why = BUSY if dialect.busy(exc) else unlabelled(str(exc))
    return f"{label}: not loaded. {why}{stopped}{before}"


def _dates_kept(store: Store | None, dates: jde_dates.Dates) -> bool:
    """Keep the order a table's dates showed once its rows are saved (``jde_dates.keep``): False when the database was
    busy past the wait (its rows stay saved: ``DATES_BUSY``, B-3440)."""
    try:
        jde_dates.keep(store, dates)
    except sqlite3.Error as exc:
        if not dialect.busy(exc):
            raise
        return False
    return True


def _tally_said(run: Run, key: str, table: str, lines: list[str]) -> list[str]:
    """The accounts a line may be coded to, said again by the past coding's load when its control accounts changed the
    count since the chart or the business units said it in this run (B-3471); [] when not. ``lines``: what the report
    just loaded said."""
    told = [i for i, line in enumerate(lines) if line.startswith(chart_cmd.CODED_TO)]
    if key in ("chart", "units") and told:  # (its last lines: ``chart_cmd.tally_lines``)
        run.tally = lines[told[-1] :]
    elif table == "journal" and run.tally and (now := chart_cmd.tally_lines(_store(run))) != run.tally:
        run.tally = now
        return [now[0].replace(chart_cmd.CODED_TO, TALLY_NOW, 1), *now[1:]]
    return []


def _banks_said(parts: list[Part], said: list[str]) -> None:
    """Add to ``said`` what a report's load says of its files' bank columns, never read (``jde_loads.banks_said``),
    once each: a supplier list's load says it itself, any other report's is said here."""
    for part in parts:
        said += [line for line in jde_loads.banks_said(_frame_names(part.headers)) if line not in said]


def _dry_run_said(work: Run, key: str, mine: list[Part], said: dict[str, Any], note: str,
                  kept: Store | None) -> None:  # fmt: skip
    """What a dry run says of a report it counted, nothing written: refused as its load refuses it, else its lines
    added to ``said``; ``kept``: the dry run's database, read only (None: none)."""
    _refused_before(work, key, mine)  # (as its load refuses it: B-3483)
    if key in ("journal", "gl_lines") and work.mode == "replace":  # (as its load empties the past coding once)
        work.cleared.add("journal")
    _refused_as_short(work, key, mine)  # (as its load refuses it: B-3439)
    said["said"] += ([note] if note else []) + _raw_said(work, key, mine)
    _banks_said(mine, said["said"])  # (its bank columns, said as its load says them: B-3463)
    if key == "receivers" and (matched := _matched_only(work, mine)):
        said["said"].append(receipts.matched_only(matched, loaded=False, receiving=kept is not None
                                                  and kept.receipt_count() > 0))  # fmt: skip


def _wholes(store: Store, work: Run) -> None:
    """What the past coding and the chart give as wholes, worked out once a load is done."""
    work.forget()  # (the last table's documents let go first)
    journal_cmd.learned(store)
    if (pairs := store.account_pairs()) is not None:
        pairs.offered_codes()


@import_lock.loading  # (the whole run, unless a dry run: D-399)
def run(store: Store | None, parts: list[Part], *, unknown: Sequence[str] = (), only: Iterable[str] = (),
        mode: str = "upsert", by_company: bool = False, chunk_rows: int = CHUNK_ROWS, actor: str = ACTOR,
        dry_run: bool = False, yes: bool = False, dates: bool | None = None,
        anyway: str = jde_dates.CLI_ANYWAY, settings: Store | None = None,
        progress: Progress | None = None) -> dict[str, Any]:  # fmt: skip
    """Load ``parts`` (``discover``) into ``store`` in ``ORDER``: {"ok" (every table loaded), "tables" ({table:
    {"files", "read", "imported", "skipped", "loaded", "said", "warnings"}}, in the order loaded), "unknown" (the
    files that are none of the reports, a line each)}. ``only``: those tables alone. ``dry_run``: each table's files
    told and their rows counted, nothing written (``store`` may be None: a replace is then not compared with what is
    kept). ``yes``: a replace of under half what is kept goes ahead (``_shrinks``), and a table whose dates show the
    other order than its earlier loads (``jde_dates``, else refused, said with ``anyway``). ``dates``: the order of
    dates that read two ways the person gives (True day first), else the one chosen on the JD Edwards files page.
    ``settings``: the database the orders of dates kept and chosen are read from when ``store`` is None (a dry run's,
    so it reads and refuses the dates as the load would). ``progress``: told as each table starts (``Progress``)."""
    wanted = set(only)
    tidy()  # (what an earlier run or upload left on Windows: B-3238)
    work = Run(store, mode, by_company, max(1, chunk_rows), actor, yes)
    result: dict[str, Any] = {"ok": True, "tables": {}, "unknown": list(unknown)}
    loaded: list[str] = []
    for key in [k for k in ORDER if k in REPORTS]:
        report = REPORTS[key]
        mine = [p for p in parts if p.key == key]
        if not mine or (wanted and report.table not in wanted):
            continue
        table = [p for p in parts if REPORTS[p.key].table == report.table]
        if progress is not None:  # (the tables before it said, and a large one's start)
            progress.starts(result, report.table, table)
        if report.table not in result["tables"]:  # (what the tables before it kept of their documents let go)
            work.forget()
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
        work.notes, work.emptied, work.changed = [], False, {}
        cleared, whole = set(work.cleared), mode == "replace" and store is not None and not dry_run
        # (one write of its rows and the order its dates showed: a replace's, or a set-up table's, read whole; else its
        # chunks are written as they are loaded and the order kept after them)
        single = store is not None and not dry_run and (whole or key in WHOLE_CARDS)
        try:
            # (its order of dates told in the pass that counts its rows, decided before anything of it is read for
            # loading: refused, nothing written)
            dated = jde_dates.Seen(key, mine[0].headers) if key in jde_dates.TABLES else None
            kept = store if store is not None else settings
            decide = functools.partial(_decided, work, key, dated, said["said"], kept, dates,
                                       anyway) if dated is not None else None  # fmt: skip
            work.read = _count(work, label, key, mine, dated, decide)
            # (JD Edwards' automatic entries, left out before the rows are counted: read and skipped all the same)
            said["read"] += work.read + work.automatic.get(key, 0)
            said["skipped"] += work.automatic.get(key, 0)
            if not work.read and key in NO_ROW_REFUSED and mode != "replace":  # (nothing changed: B-3472)
                _nothing_changed(said, key, report.table, loaded, kept)
                continue
            closes, note = _closes(work, key, mine)
            gap, mixed = _missing_parts(mine)
            if (gap or mixed) and mode == "replace" and not yes:
                then = BOTH_REFUSED if gap and mixed else GAP_REFUSED if gap else MIXED_REFUSED
                raise ValueError(" ".join(text for text in (gap, mixed) if text) + then)
            said["warnings"] += [text for text in (gap, mixed) if text]
            if refusal := _shrinks(work, label, key, table) or closes or _doubles(work, key, mine, kept):
                raise ValueError(refusal)
            if dry_run:
                _dry_run_said(work, key, mine, said, note, kept)
                _none_read(work, key, table, said, kept)
                said["loaded"] = not said["failed"]
                continue
            with store.transaction() if single else contextlib.nullcontext():  # type: ignore[union-attr]
                imported, lines = report.load(work, label, mine)
                if single and key in work.date_reads:
                    jde_dates.keep(store, work.date_reads[key])
        except (ValueError, chart.ChartError, files.SheetError, OSError, csv.Error, sqlite3.Error) as exc:
            if isinstance(exc, sqlite3.Error) and not dialect.busy(exc):  # (a database busy past the wait alone)
                raise
            result["ok"] = False
            said["loaded"] = False
            said["failed"].append(key)
            # (a replace that emptied its table or loaded rows of it: undone; else the rows kept before it stopped)
            stopped = (f" {UNDONE}" if work.done or work.emptied else "") if whole else (
                f" {NOT_ALL.format(done=work.done)}" if work.done else "")  # fmt: skip
            if whole:  # (undone: what it emptied is kept again, B-3192)
                work.done, work.cleared = 0, cleared
            said["imported"] += work.done
            said["skipped"] += work.read - work.done
            said["warnings"].append(_not_loaded(label, exc, stopped, [t for t in loaded if t != report.table]))
            continue
        said["imported"] += imported
        said["skipped"] += max(0, work.read - imported)
        said["said"] += lines + (_amounts_said(work, key, mine) if key in STREAMED_AMOUNTS else [])
        _none_read(work, key, table, said, store)
        _banks_said(mine, said["said"])
        if work.apart.get(key) and _keyed(key, mine[0].headers):  # (put together without the rows' key: B-3257)
            said["said"].append(LOOSE[key])
        if work.repeats.get(key):
            said["warnings"].append(REPEATS.format(rows=plural(work.repeats[key], "row")))
        if work.twice.get(key):
            said["said"].append(TWICE.format(rows=plural(work.twice[key], "row"), key=ROW_KEY[key],
                                             repeat="repeats" if work.twice[key] == 1 else "repeat"))  # fmt: skip
        said["warnings"] += work.notes
        if EMPTIED.get(key) == "past coding":  # (a printed journal's vouchers the G/L lines hold too: once, J-90)
            said["warnings"] = journal_cmd.twice_said(store, said["warnings"])
        if work.changed:
            said["changed"] = {**said.get("changed", {}), **work.changed}
        said["done"].append(key)
        said["loaded"] = not said["failed"]
        said["said"] += _tally_said(work, key, report.table, lines)
        if not single and key in work.date_reads and not _dates_kept(store, work.date_reads[key]):
            result["ok"] = False
            said["warnings"].append(DATES_BUSY)
        if report.table not in loaded:
            loaded.append(report.table)
    if store is not None and not dry_run and result["tables"]:
        _wholes(store, work)
    result["ok"] = result["ok"] and bool(result["tables"]) and all(t["loaded"] for t in result["tables"].values())
    return result


def report_lines(result: dict[str, Any], dry_run: bool = False) -> list[str]:
    """What a run did, a line a table, what each said under it, then the files that are none of the reports."""
    out = [line for table, said in result["tables"].items() for line in table_lines(table, said, dry_run)]
    return out + [f"Not loaded: {line}" for line in result["unknown"]]


def table_lines(table: str, said: dict[str, Any], dry_run: bool = False) -> list[str]:
    """What a run did of one table (``report_lines``): its line, then what it said under it."""
    out = []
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
    return out


class ReaderGone(Exception):
    """A dry run's output can no longer be read (``write_line``): it has nothing to finish, so it ends there."""


class Progress:
    """What the command says while it runs, so a first load of many minutes is seen to move: each table's lines
    (``table_lines``) once it is done, as the next one starts, and a line as a table of many files or rows starts
    (``PROGRESS_FILES``), each flushed; ``rest`` gives the lines still to say once the run has ended, so what is
    printed in all is ``report_lines``' and the starts. ``lines`` False (``--json``): the starts alone, on standard
    error, the standard output kept for the one JSON document."""

    def __init__(self, dry_run: bool = False, lines: bool = True) -> None:
        self.dry_run, self.lines, self.said = dry_run, lines, set[str]()

    def _say(self, text: str) -> None:
        if not write_line(text, None if self.lines else sys.stderr) and self.dry_run:
            raise ReaderGone

    def starts(self, result: dict[str, Any], table: str, parts: Sequence[Part]) -> None:
        if table in result["tables"]:  # (its second report: started already)
            return
        for line in self._done(result):
            self._say(line)
        if big := _large(parts):
            self._say(f"{table}: reading {big}...")

    def _done(self, result: dict[str, Any]) -> list[str]:
        if not self.lines:
            return []
        out = []
        for table, said in result["tables"].items():
            if table not in self.said:
                self.said.add(table)
                out += table_lines(table, said, self.dry_run)
        return out

    def rest(self, result: dict[str, Any]) -> list[str]:
        """The lines not said yet: the last tables', then the files that are none of the reports."""
        return self._done(result) + [f"Not loaded: {line}" for line in result["unknown"]]


def _large(parts: Sequence[Part]) -> str:
    """How many files a table has and their size, when it is a large one (``PROGRESS_FILES``); "" when not."""
    paths = {p.path for p in parts}
    megabytes = sum(path.stat().st_size for path in paths if path.suffix.lower() == ".csv") / 1024 / 1024
    rows = sum(p.sheet["rows"] for p in parts if p.sheet)
    if len(paths) < PROGRESS_FILES and megabytes < PROGRESS_MB and rows < PROGRESS_ROWS:
        return ""
    size = [f"{megabytes:,.0f} MB" if megabytes >= 1 else ""] + [f"{plural(rows, 'row')} of sheets" if rows else ""]
    return plural(len(paths), "file") + (f" ({', '.join(filter(None, size))})" if any(size) else "")


def main(store_path: str, paths: list[str], *, only: Sequence[str] = (), mode: str = "upsert",
         by_company: bool = False, dry_run: bool = False, as_json: bool = False,
         chunk_rows: int = CHUNK_ROWS, yes: bool = False, dates: str = "", wait: float = 0) -> int:  # fmt: skip
    """The command: 0 when every table found was loaded, 1 when one could not be, 2 when no file is a report it
    loads (or the options do not go together), 3 (``import_lock.EXIT``) when another load of JD Edwards' files held
    the lock (``wait``: minutes waited for it first), nothing loaded."""
    import json

    def refused(words: str, unknown: Sequence[str] = ()) -> int:  # (with --json, JSON as the busy refusal's)
        if as_json:
            write_line(json.dumps({"ok": False, "tables": {}, "unknown": list(unknown), "busy": "", "stopped": words},
                                  indent=2))  # fmt: skip
            return 2
        for line in unknown:
            write_line(f"Not loaded: {line}")
        write_line(words)
        return 2

    if by_company and mode != "replace":
        return refused("--by-company goes with --mode replace: it says which companies' rows a replace takes off.")
    if not paths:
        return refused("Name the pull's files or its folder: python -m ap_coder jde import FOLDER")
    parts, unknown = discover(paths)
    if wanted := set(only):
        parts = [p for p in parts if REPORTS[p.key].table in wanted]
    if not parts:
        return refused("No file is one of JD Edwards' reports this command loads: nothing was loaded.", unknown)
    # (a dry run opens the database only to compare a replace with what is kept, and only one up to date: never
    # brought up to date, which would write)
    current = database_schema(Path(store_path)) == SCHEMA_VERSION
    store = Store(store_path) if not dry_run or (current and mode == "replace") else None
    # (and to read the orders of dates its tables' loads kept: an older database has none, B-3283)
    settings = store if store is not None else Store(store_path) if current else None
    given = jde_dates.OPTIONS.get(dates)
    writes = store is not None and not dry_run
    progress = Progress(dry_run, lines=not as_json)  # (each table said as it is done; with --json, on standard error)
    try:  # (the lock taken first: a command refused for it keeps nothing, its --dates neither, D-399)
        with import_lock.waiting(wait), import_lock.held(store.path, ACTOR) if writes else contextlib.nullcontext():
            if given is not None and writes:  # (the person's choice, kept for the next pulls)
                try:
                    jde_dates.choose(store, given, by="command")
                except sqlite3.Error as exc:
                    if not dialect.busy(exc):
                        raise
                    write_line(json.dumps({"ok": False, "tables": {}, "unknown": unknown, "busy": "",
                                           "stopped": BUSY_FIRST}, indent=2) if as_json else BUSY_FIRST)  # fmt: skip
                    return 1
            result = run(store, parts, unknown=unknown, only=only, mode=mode, by_company=by_company,
                         chunk_rows=chunk_rows, dry_run=dry_run, yes=yes, dates=given, settings=settings,
                         progress=progress)  # fmt: skip
    except import_lock.Busy as exc:  # (another load holds the lock: nothing loaded, D-399)
        result = {"ok": False, "tables": {}, "unknown": unknown, "busy": str(exc)}
    except ReaderGone:  # (a dry run no one reads any more: ended, as Python ends on a closed pipe)
        return 1
    if as_json:
        # (``said``: what each load says beside the counts and warnings, as printed: B-3362)
        shown = {"ok": result["ok"], "tables": {name: {k: t[k] for k in ("files", "read", "imported", "skipped",
                                                                         "warnings", "changed", "said") if k in t}
                                                for name, t in result["tables"].items()},
                 "unknown": result["unknown"], "busy": result.get("busy", "")}  # fmt: skip
        read = write_line(json.dumps(shown, indent=2, sort_keys=False))
    else:
        said = [result["busy"]] if result.get("busy") else progress.rest(result)
        read = all([write_line(line) for line in said])  # (each line written, read or not)
    if dry_run and not read:  # (a dry run no one read to its end: 1, as when its reader went sooner, B-3474)
        return 1
    return import_lock.EXIT if result.get("busy") else 0 if result["ok"] else 1
