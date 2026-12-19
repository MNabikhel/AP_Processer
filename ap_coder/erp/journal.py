"""The past invoice coding out of JD Edwards, of any period (D-248): report R09321 "Transaction Journal" saved as
CSV, read as it comes.

The file is a printed report, not a table: five title rows, a header split over two rows, rows of 3 to 84 cells,
the page header again every page, total rows at the end and no document number. So:

* a data row is a row with a "." in its account cell; every other row is a title, a page header or a total
* a voucher is a row whose first cell is filled (the document type) plus the rows after it whose first three cells
  are blank; its only identity is the number of its first row
* a line is one account string with a debit or a credit: a coding line AP chose, or a payable or tax line JD Edwards
  made itself, told apart by the account's object. Those objects are a company's own account numbers, so the caller
  passes them
* the columns are found by the header's words, and are the report's standard positions when it has no header

Nothing is stored and nothing is refused here: ``Journal.notes`` says in plain words what was read and what was
left out, and ``Journal.totals.differ`` that the lines do not add up to the file's ``Grand Total`` row (the caller
decides what to do about it).

The same lines come as a table too (D-266): JD Edwards' account ledger (F0911) as a query tool exports it (ReportsNow:
the build sheet's tab 5), a row for each G/L line with its document number and one signed amount (``FLAT_ALIASES``),
read by ``read_journal`` as well (``is_gl_lines`` tells it). A voucher is the lines of one document (company, type and
number), in any order. Such an export may leave out the payable lines JD Edwards adds (the build sheet asks for that
when it can be done): a voucher with no payable line whose lines do not add up to nothing is read as one whose
payable line was left out (``Voucher.payable_left_out``): complete, the supplier owed the sum of its lines.

A pull of only the lines changed since the last one (J-71) holds some lines of a document: ``merged_voucher`` puts
them in the place of the lines kept of their number (F0911's key: ``Line.line_number``, ``Line.line_ext``).

Entry points: ``read_journal`` (a ``Journal``), ``looks_like_journal``, ``is_gl_lines``, ``sheet_csv``,
``coding_lines``, ``suggest_objects`` (which objects are the payable and tax ones, worked out from the file itself) and
``merged_voucher``.
"""

from __future__ import annotations

import calendar
import codecs
import csv
import datetime as dt
import functools
import io
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from ..core.chart import SEPARATOR, clean, code_of, join_account, split_account, split_code
from ..core.csvio import sniff_delimiter
from ..core.headers import header_key, jde_names, match_columns
from ..core.keys import company_code
from ..core.parsing import date_candidates, infer_day_first, parse_amount, parse_date
from ..core.ui import plural

REPORT = "R09321"
CODING, PAYABLE, TAX = "coding", "payable", "tax"
# The report's standard columns, used when the file has no header row to find them by.
POSITIONS = {"doc_type": 0, "company": 1, "gl_date": 2, "account": 3, "description": 7, "debit": 9, "credit": 11,
             "remark": 13, "supplier": 15, "name": 16}  # fmt: skip
# The header's words, read with ``header_key``. "Document / Number" and "Address / Number" are split over two rows,
# so both columns are headed "Number" on the row that names the others: see ``_positions``.
HEADER_WORDS = {"company": "co", "gl_date": "gldate", "account": "accountnumber", "description": "description",
                "debit": "debitamount", "credit": "creditamount", "remark": "remark", "name": "name"}  # fmt: skip
_NUMBER_HEADERS = ("number", "documentnumber", "addressnumber")
_HEAD = ("doc_type", "company", "gl_date")  # filled on a voucher's first row, blank on the rows that continue it
HEADER_ROWS = 30  # the header is looked for in the first rows only
_HEAD_BYTES = 16384  # enough of a file to recognise it by
SHOWN = 5  # how many rows or vouchers a note names before "and N more"


def _gl(*items: str) -> tuple[str, ...]:
    return jde_names("F0911", "GL", *items)


# The columns of the account ledger exported as a table (F0911, D-266): the build sheet's titles first, then the grids'
# and JD Edwards' data dictionary's names, then the fields. A line's account is its "Account Number" (business
# unit.object.subsidiary), or its business unit, object and subsidiary when the export has them (the account number's
# format is the one the line was entered in).
FLAT_ALIASES: dict[str, tuple[str, ...]] = {
    "document": ("Document Number", "Doc Number", "Document (Voucher, Invoice, etc.)", *_gl("DOC")),
    "doc_type": ("Doc Type", "Doc Ty", *_gl("DCT")),  # (not "Document Type": a grid's column of its name)
    "company": ("Doc Co", "Document Company", *_gl("KCO")),
    "gl_date": ("G/L Date", "Date - For G/L (and Voucher) - Julian", *_gl("DGJ")),
    "line": ("Line Number", "JE Line Number", "Journal Entry Line Number", *_gl("JELN")),
    "line_ext": ("Line Ext", "Line Extension", "Line Extension Code", *_gl("EXTL")),
    "account": ("Account Number", "Account Number - Input (Mode Unknown)", *_gl("ANI")),
    "business_unit": ("Business Unit", "Cost Center", *_gl("MCU")),
    "object": ("Object Account", "Obj Acct", *_gl("OBJ")),
    "subsidiary": ("Subsidiary", "Sub", *_gl("SUB")),
    "description": ("Account Description", *jde_names("F0901", "GM", "DL01")[1:]),
    "amount": ("Amount", *_gl("AA")),
    "remark": ("Remark", "Explanation - Remark", "Name - Remark Explanation", *_gl("EXR")),
    "explanation": ("Explanation", "Explanation - Name Alpha", "Name - Alpha Explanation", *_gl("EXA")),
    "supplier": ("Supplier Number", "Address Number", "Address Book Number", *_gl("AN8")),
    "name": ("Supplier Name", "Alpha Name", "Name - Alpha", *jde_names("F0101", "AB", "ALPH")[1:]),
    "invoice": ("Invoice Number", "Supplier Invoice Number", *_gl("VINV")),
    "po": ("Purchase Order", *_gl("PO")),
    "currency": ("Curr Code", "Currency Code", "Currency Code - From", *_gl("CRCD")),
    # Optional (D-268): what an account whose posting edit code is L or U was keyed with, learned with its coding.
    "subledger": ("Subledger", "Subledger - G/L", *_gl("SBL")),
    "subledger_type": ("Sub Type", "Subledger Type", *_gl("SBLT")),
    "units": ("Units", *_gl("U")),
    # A line of a voucher voided (V, the voucher's and its void's) or of an entry JD Edwards reverses by itself in the
    # next period (R, an accrual): its whole document is left out, nothing learned from it (HIS-GL-00)
    "reverse_void": ("Reverse or Void", "Reverse or Void (R/V)", *_gl("RE")),
    # The ledger: only the actual amounts (AA, the company's currency) are read; a foreign voucher's lines in its own
    # currency (CA) and an account's units (AU) are the same lines again
    "ledger_type": ("Ledger Type", *_gl("LT")),
    # Recognised, not used yet: the line's G/L offset (the class of its payable) and its currency mode
    "gl_offset": ("G/L Offset", *_gl("GLC")),
    "currency_mode": ("Currency Mode", *_gl("CRRM")),
}  # fmt: skip
# The columns that make a table the account ledger: these, and its account number or its business unit and object.
FLAT_NEEDS = ("document", "amount", "supplier")
FLAT_ACCOUNT = (("account",), ("business_unit", "object"))
VOIDED, REVERSING = "V", "R"  # the Reverse or Void codes of a line voided, and of one reversed by itself next period
ACTUAL = "AA"  # the ledger of the actual amounts, in the company's currency: the one read
# The document type of the automatic entries JD Edwards' post writes for a voucher (its payable and tax lines, under
# the voucher's company and number, their own line numbers: J-90): left out, nothing learned from them
AUTOMATIC = "AE"
_NOWHERE = 1 << 30  # the column of a field a table does not have: every row's cell there is blank
# ``suggest_objects``: a payable object closes at least this share of the vouchers it is looked for in; a tax object
# is on at least TAX_ON of the vouchers (and TAX_VOUCHERS of them), the same share of the rest of the voucher, to the
# nearest percent and no more than TAX_MOST, on TAX_STEADY of those it is on.
CLOSES_MOST = 0.5
TAX_ON, TAX_VOUCHERS, TAX_MOST, TAX_STEADY = 0.05, 5, 16, 0.6


@dataclass(frozen=True, slots=True)
class PayableObjects:
    """The objects of the payable lines JD Edwards adds to a voucher (a company's own account numbers): the trade
    payable ones, the intercompany ones, which make a voucher an affiliate's, and the retainage payable ones (what a
    progress billing holds back, owed to the supplier later), never worked out from a file: named."""

    trade: tuple[str, ...]
    intercompany: tuple[str, ...] = ()
    retainage: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Line:
    """One row of a voucher: an account string with a debit (positive) or a credit (negative)."""

    row: int  # its row in the file, from 1
    account: str  # "0880133142.7340.2210", the report's padding gone
    business_unit: str
    object: str
    subsidiary: str  # blank, digits or letters
    description: str  # the account's name as the report prints it (24 characters)
    amount: float  # debit - credit
    remark: str  # AP's words (30 characters)
    kind: str  # CODING, PAYABLE or TAX
    # (the account ledger as a table, D-268) the line's subledger and its type, and its units: blank and None when
    # the export has none
    subledger: str = ""
    subledger_type: str = ""
    units: float | None = None
    # (the account ledger as a table) its line number and line extension, F0911's key within its document (JELN,
    # EXTL: J-29), as compared (``_line_number``); blank when the export has none
    line_number: str = ""
    line_ext: str = ""


@dataclass(frozen=True, slots=True)
class Voucher:
    """A voucher's first row and the rows that continue it."""

    row: int  # its first row in the file, from 1: its only identity (the report prints no document number)
    doc_type: str
    company: str
    gl_date: str  # YYYY-MM-DD; blank when it could not be read
    supplier_number: str
    supplier_name: str  # as the report prints it (26 characters)
    lines: tuple[Line, ...]
    gross: float  # what the supplier is owed: minus the payable lines
    tax: float  # the tax lines
    affiliate: bool  # a payable line is an intercompany one
    credit: bool  # the gross is negative
    balanced: bool  # debits = credits within a cent
    both_columns: bool  # a line has an amount in the debit and in the credit column
    # (the account ledger as a table, D-266) it has no payable line and its lines do not add up to nothing: the
    # export left JD Edwards' payable lines out. Read as balanced, the supplier owed the sum of its lines.
    payable_left_out: bool = False
    document: str = ""  # (the account ledger as a table) its document number: a void in a later file finds it (B-3107)


@dataclass(frozen=True, slots=True)
class Totals:
    """What was read, and the control total: the lines' two columns against the file's ``Grand Total`` row."""

    vouchers: int
    lines: int
    coding: int
    payable: int
    tax: int
    first_date: str  # the period covered: the first and last G/L date, YYYY-MM-DD
    last_date: str
    debit: float  # the debit column of the lines read
    credit: float
    file_debit: float | None  # the Grand Total row's; None when the file has none (cut short?)
    file_credit: float | None
    differ: bool  # the lines do not add up to the Grand Total row: rows are missing or misread


@dataclass(frozen=True, slots=True)
class Journal:
    """A journal file as read: plain data, ``dataclasses.asdict`` makes it JSON."""

    vouchers: tuple[Voucher, ...]
    notes: tuple[str, ...]  # for a person: what was read, what was left out and why
    totals: Totals
    day_first: bool = False  # its G/L dates that read two ways read day first (03/04/2026: 3 April, B-2543)
    flat: bool = False  # the account ledger as a table (``FLAT_ALIASES``), not the printed report (D-266)
    # (the account ledger as a table) the documents voided in JD Edwards (a line marked V), left out: (company, type,
    # number) each, which take a voucher of that key another file holds out of the learning too (B-3107)
    voided: tuple[tuple[str, str, str], ...] = ()
    # (the account ledger as a table) its order of G/L dates unknown: none given or kept, none of its dates (nor the
    # pull's) tells it, so a date that reads two ways may be one kept read the other way round (B-3187, B-3341)
    order_guessed: bool = False
    other_ledgers: int = 0  # (the account ledger as a table) its lines of another ledger than ACTUAL, left out
    automatic: int = 0  # (the account ledger as a table) its rows of JD Edwards' automatic entries, left out (J-90)
    repeated: int = (
        0  # (the account ledger as a table) its rows of a key read before in it: each kept once, as last read
    )
    unnumbered: int = 0  # (the account ledger as a table, with the line number column) its rows with none: each kept
    unreadable: tuple[int, ...] = ()  # the rows left out as their account, amount or voucher could not be read
    # (the account ledger as a table) the documents JD Edwards reverses by itself next period (a line marked R), left
    # out: (company, type, number) each; its lines of another ledger, by ledger; its title and total rows, skipped
    reversing: tuple[tuple[str, str, str], ...] = ()
    reversing_rows: int = 0  # (the account ledger as a table) the rows of ``reversing``, left out with them
    ledgers: tuple[tuple[str, int], ...] = ()
    titles_totals: tuple[int, int] = (0, 0)
    left_out: int = 0  # (the account ledger as a table) its rows neither a line kept nor a void's (B-3486)
    # its G/L dates (of the table, the pull's) left unread as they may be written year first (``year_first_said``,
    # B-3797), for ``jde import`` to say: its chunks' notes nobody reads
    year_first: tuple[str, ...] = ()

    @property
    def undated(self) -> tuple[int, ...]:
        """The rows of its vouchers with no G/L date that could be read (kept)."""
        return tuple(voucher.row for voucher in self.vouchers if not voucher.gl_date)


@dataclass(frozen=True, slots=True)
class CodingLine:
    """A line AP chose, with what its voucher says about it: what the coding is learned from."""

    line: Line
    voucher_row: int
    supplier_number: str
    supplier_name: str
    gl_date: str
    voucher_coding_lines: int  # 1: the whole voucher went to this account


@dataclass(slots=True)
class _Draft:
    """A voucher while its rows are being read."""

    row: int
    doc_type: str
    company: str
    gl_date: str
    lines: list[Line] = field(default_factory=list)
    supplier_number: str = ""
    supplier_name: str = ""
    net: int = 0  # debits - credits, in cents
    both_columns: bool = False
    document: str = ""


@dataclass(slots=True)
class _Seen:
    """What the rows held besides the vouchers' lines."""

    titles: int = 0
    total_rows: int = 0
    unreadable: list[int] = field(default_factory=list)
    debit: int = 0  # the two columns of the lines read, in cents
    credit: int = 0
    grand: tuple[int, int] | None = None  # the Grand Total row's two amounts, in cents
    no_header: bool = False
    dates: str = ""  # how the dates that read two ways were read, and why (none: no date did)
    voided: set[tuple[str, str, str]] = field(default_factory=set)  # documents voided (V): left out
    reversing: set[tuple[str, str, str]] = field(default_factory=set)  # documents reversed by themselves (R): left out
    reversing_rows: int = 0  # their rows
    ledgers: Counter[str] = field(default_factory=Counter)  # the lines of another ledger than ACTUAL, by ledger
    automatic: int = 0  # the rows of JD Edwards' automatic entries (AUTOMATIC): left out
    repeated: int = 0  # the rows of a key read before in the file (``row_key``): each kept once, the last read
    unnumbered: int = 0  # the rows of a document with no line number, in a table with the column: each kept
    left_out: int = 0  # (the account ledger as a table) the rows neither a line kept nor a void's


def _rows(data: bytes) -> list[list[str]]:
    """The file's rows as they are, each with its own number of cells: UTF-8 (with or without a mark), Windows'
    cp1252, or UTF-16 with its mark (Excel's "Unicode Text", tabs between the cells: B-2276); comma, semicolon or
    tab, Excel's quoting (a name with a comma is in quotes)."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=sniff_delimiter(text)))
    except csv.Error as exc:
        raise ValueError("This file could not be read as a CSV file. Save the report as CSV and try again.") from exc


_NEEDED = ("account", "remark")  # the header's columns a journal is not read without
HEADER_NAMES = 3  # the header's words a row names, one of ``_NEEDED`` among them, to be the header without the other


def _positions(rows: list[list[str]], loose: bool = False) -> tuple[dict[str, int], int | None]:
    """({field: its column}, the header row's index): the header is the first row naming the account number and the
    remark, and each column is where its words are. ``loose`` (the journal's own reader, to name the column of
    ``_NEEDED`` a header lacks: ``header_lacks``, B-2407): also a row naming one of them and others of the header's
    words, ``HEADER_NAMES`` in all; never to tell a file is the journal (a GL list has "Account Number" and
    "Description": B-2461). Two columns are headed "Number" ("Document" and "Address" are on the row above): the one
    before the account is the document type's, the one after it the supplier number's. With no header: the standard
    positions, and None."""
    for at, row in enumerate(rows[:HEADER_ROWS]):
        if _flat_columns(row):  # (the account ledger as a table names an account number and a remark too)
            continue
        keys = [header_key(cell) for cell in row]
        found = {name: keys.index(word) for name, word in HEADER_WORDS.items() if word in keys}
        named = set(_NEEDED) & set(found)
        if len(named) < len(_NEEDED) and not (loose and named and len(found) >= HEADER_NAMES):
            continue
        numbers = [i for i, key in enumerate(keys) if key in _NUMBER_HEADERS]
        account = found.get("account", POSITIONS["account"])
        before = [i for i in numbers if i < account]
        after = [i for i in numbers if i > account]
        if before:
            found["doc_type"] = before[0]
        if after:
            found["supplier"] = after[-1]
        return {**POSITIONS, **found}, at
    return dict(POSITIONS), None


def _flat_columns(row: Sequence[Any]) -> dict[str, int]:
    """{field: its column} of a row that is the header of the account ledger as a table (it names each of
    ``FLAT_NEEDS``); {} for any other row."""
    cells = ["" if cell is None else str(cell).strip() for cell in row]
    found = match_columns([cell for cell in cells if cell], FLAT_ALIASES)
    if not all(name in found for name in FLAT_NEEDS) or not any(set(names) <= set(found) for names in FLAT_ACCOUNT):
        return {}
    return {name: cells.index(header) for name, header in found.items()}


def flat_header(rows: Sequence[Sequence[Any]]) -> tuple[dict[str, int], int | None]:
    """({field: its column}, the header row's index) of the account ledger as a table, its header within the first
    ``HEADER_ROWS`` (under a title); ({}, None) for any other file."""
    for at, row in enumerate(rows[:HEADER_ROWS]):
        if found := _flat_columns(row):
            return found, at
    return {}, None


def header_lacks(row: list[str]) -> list[str]:
    """The columns of ``_NEEDED`` the header row ``row`` does not name, as the report prints them ("Remark")."""
    keys = {header_key(cell) for cell in row}
    return [{"account": "Account Number", "remark": "Remark"}[name] for name in _NEEDED
            if HEADER_WORDS[name] not in keys]  # fmt: skip


def _cell(row: list[str], at: int) -> str:
    return row[at].strip() if at < len(row) else ""


def _cents(text: str) -> int | None:
    """An amount cell in cents (".26" is 26); 0 when blank, None when it is not an amount."""
    if not text:
        return 0
    amount = parse_amount(text)
    return None if amount is None else round(amount * 100)


def _line(n: int, row: list[str], pos: dict[str, int], kinds: dict[str, str]) -> tuple[Line, int, int] | None:
    """A data row as (line, debit, credit), the amounts in cents; None when its account or its amounts can't be
    read. An amount in both columns is kept: the line is the difference (zero when they are the same)."""
    business_unit, code = split_account(_cell(row, pos["account"]))
    obj, subsidiary = split_code(code)
    debit_text, credit_text = _cell(row, pos["debit"]), _cell(row, pos["credit"])
    debit, credit = _cents(debit_text), _cents(credit_text)
    if not (business_unit and obj and (debit_text or credit_text)) or debit is None or credit is None:
        return None
    description, remark, amount = _cell(row, pos["description"]), _cell(row, pos["remark"]), (debit - credit) / 100
    account, kind = join_account(business_unit, code), kinds.get(obj, CODING)
    return Line(n, account, business_unit, obj, subsidiary, description, amount, remark, kind), debit, credit


def _not_data(row: list[str], pos: dict[str, int], seen: _Seen) -> None:
    """Counts a row that is no voucher line: a total row (amounts under the two columns; the ``Grand Total`` one is
    kept for the control total), or a title or page header."""
    texts = [_cell(row, pos["debit"]), _cell(row, pos["credit"])]
    debit, credit = (_cents(text) for text in texts)
    if any(texts) and debit is not None and credit is not None:
        seen.total_rows += 1
        if any(header_key(cell) == "grandtotal" for cell in row):
            seen.grand = (debit, credit)
    elif any(cell.strip() for cell in row):
        seen.titles += 1


def _voucher(draft: _Draft, intercompany: frozenset[str], retainage: frozenset[str], flat: bool = False) -> Voucher:
    """A voucher of its lines. Of the account ledger as a table, one with no trade or intercompany payable line whose
    lines do not add up to nothing had its payable lines left out (a retainage one may be in): the supplier is owed
    the sum of its other lines."""
    paid = [round(line.amount * 100) for line in draft.lines if line.kind == PAYABLE]
    left_out = (
        flat
        and abs(draft.net) > 1
        and not any(line.kind == PAYABLE and line.object not in retainage for line in draft.lines)
    )
    gross = draft.net - sum(paid) if left_out else -sum(paid)
    tax = sum(round(line.amount * 100) for line in draft.lines if line.kind == TAX)
    return Voucher(
        row=draft.row, doc_type=draft.doc_type, company=draft.company, gl_date=draft.gl_date,
        supplier_number=draft.supplier_number, supplier_name=draft.supplier_name, lines=tuple(draft.lines),
        gross=gross / 100, tax=tax / 100, credit=gross < 0, balanced=left_out or abs(draft.net) <= 1,
        affiliate=any(line.kind == PAYABLE and line.object in intercompany for line in draft.lines),
        both_columns=draft.both_columns, payable_left_out=left_out, document=draft.document,
    )  # fmt: skip


@functools.lru_cache(maxsize=4096)  # (read once a process: a pull has few G/L dates, each on many lines, B-3405)
def _gl_date(text: str, day_first: bool | None = None) -> dt.date | None:
    """A G/L date as the report prints it, as the user's profile in JD Edwards says: 3/7/2025, 2025-03-07, or with
    a two-digit year (03/07/25)."""
    return parse_date(text, day_first=day_first) or parse_date(text, printed=True, day_first=day_first)


def read_gl_dates(texts: Iterable[str], given: bool | None = None) -> dict[str, tuple[str, str]]:
    """Each of a pull's G/L dates ``texts`` as the pull reads them (``gl_date_order``; ``given``: the order kept or
    chosen for a pull that does not tell it, ``ops/jde_dates``): {text: (its date, YYYY-MM-DD, "" for none; the date
    it is the other way round when it reads two ways, no order is given and no date of the pull tells it, else "")}:
    what ``jde import`` takes a date read the other way round by (B-3229, B-3341)."""
    dates = list(dict.fromkeys(texts))
    unread = frozenset(_year_first(dates))
    day_first = gl_date_order(dates)[0] if given is None else given
    known = given is not None or _told(t for t in dates if t not in unread)  # (the order given or kept: B-3341)
    read = {}
    for text in dates:
        if text in unread:
            read[text] = ("", "")
            continue
        day = _gl_date(text, day_first=day_first)
        other = None if known or _gl_date(text) is not None else _gl_date(text, day_first=not day_first)
        read[text] = (day.isoformat() if day else "", other.isoformat() if other and other != day else "")
    return read


def _told(texts: Iterable[str]) -> bool:
    """Whether G/L dates ``texts`` tell their order: some read one way only, and all of those the same way."""
    kinds = {infer_day_first(text) for text in texts}
    return (True in kinds) != (False in kinds)


_TWO_DIGIT_YEAR = re.compile(r"(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{2})")


def _today() -> dt.date:
    """Today: what a G/L date read year first or with the year last is weighed against (``_year_first``)."""
    return dt.date.today()


def _year_first(texts: Iterable[str]) -> tuple[str, ...]:
    """The G/L dates of ``texts`` (a file's or a pull's) left unread as they may be written year first: a user
    profile's Date Format YMD writes 5 March 2026 as 26/03/05, which reads day first too, as 26 March 2005 (J-73).
    Nothing in a file tells one from the other but how far apart its dates are and when, so they are left unread when
    every date with a two-digit year reads year first and, read with the year last, they would be further apart than
    read year first (26/03/05, 26/03/20 and 26/04/30: 2005 to 2030, or all in 2026), one of them in a year after next
    (2030, read in 2026) and none read year first (B-3806); each date only if it reads as another day the other way
    (26/03/26 does not). A journal printed day or month first, its dates fewer years apart than days or none of them
    in a year after next (every voucher on the month's last day, five years: 2028 to 2031 read year first), reads as
    before (B-2580, B-3797, B-3806)."""
    found = {}
    for text in dict.fromkeys(texts):
        if m := _TWO_DIGIT_YEAR.fullmatch(text.strip()):
            found[text] = (int(m[1]), int(m[2]), int(m[3]))
    try:
        first = {text: dt.date(2000 + a, b, c).isoformat() for text, (a, b, c) in found.items()}
    except ValueError:  # (a date that does not read year first, 11/30/25: the year is last)
        return ()
    years, last = [a for a, _, _ in found.values()], [c for _, _, c in found.values()]
    if not found or max(years) - min(years) >= max(last) - min(last):
        return ()
    if not 2000 + max(years) <= _today().year + 1 < 2000 + max(last):  # (no G/L date is in a year after next)
        return ()
    return tuple(text for text, day in first.items() if {iso for iso, _ in date_candidates(text)} - {day})


def year_first_said(unread: Sequence[str]) -> str:
    """What is said of the G/L dates ``unread`` (``_year_first``), "" when there are none."""
    if not unread:
        return ""
    a, b, c = (int(n) for n in re.split(r"[-/. ]", unread[0].strip()))
    days = [dt.date(2000 + a, b, c), *(dt.date.fromisoformat(iso) for iso, _ in date_candidates(unread[0]))]
    ways = " or ".join(dict.fromkeys(f"{d.day} {calendar.month_name[d.month]} {d.year}" for d in days))
    return (f"{plural(len(unread), 'G/L date')} with a two-digit year may be written year first and were left "
            f"unread ({unread[0]}: {ways}): read with the year last they would be further apart than read year "
            "first, one of them years ahead, and nothing in the file tells which. Export the G/L lines with "
            "four-digit years (a Date Format of DME, MDE or EMD in the user's profile in JD Edwards) and load them "
            "again, taking out what was loaded of them before first (the Learning page, or a pull with --mode "
            "replace), or they are counted twice.")  # fmt: skip


def gl_date_order(texts: Iterable[str]) -> tuple[bool, str]:
    """How a file (or a pull of several, ``jde import``: B-3187) prints its G/L dates ``texts``, from those that read
    one way only (25/03/2026: day first), month first when none tells (or they mix); and, when a date reads two ways,
    the note that says how it was read and why (a wrong guess can be seen); no note when the file says it prints month
    first, as journals always read. Dates that may be written year first are left out of it, and said
    (``_year_first``)."""
    every = list(dict.fromkeys(texts))
    unread = _year_first(every)
    day_first, said = _date_order(t for t in every if t not in unread)
    return day_first, " ".join(note for note in (said, year_first_said(unread)) if note)


def _date_order(texts: Iterable[str]) -> tuple[bool, str]:
    """``gl_date_order`` of G/L dates ``texts`` none of which may be written year first."""
    dates = dict.fromkeys(texts)
    told: dict[bool | None, str] = {}
    for text in dates:
        told.setdefault(infer_day_first(text), text)
    day_first = True in told and False not in told
    if False in told and True not in told:
        return False, ""
    two_ways = next((text for text in dates if _gl_date(text) is None and _gl_date(text, day_first=True)), "")
    read = _gl_date(two_ways, day_first=day_first)
    if read is None:
        return day_first, ""
    said = (f"Dates that read two ways were read {'day' if day_first else 'month'} first ({two_ways}: {read.day} "
            f"{calendar.month_name[read.month]} {read.year})")  # fmt: skip
    if True in told and False in told:
        return day_first, f"{said}: the file has dates printed both ways ({told[True]} and {told[False]})."
    if day_first:
        return day_first, f"{said}, as {told[True]} in the file says."
    return day_first, f"{said}: no date in the file tells the order, as a day after the 12th would."


def read_journal(data: bytes, *, payable_objects: PayableObjects, tax_objects: Iterable[str],
                 gl_dates: Sequence[str] | None = None, day_first: bool | None = None) -> Journal:  # fmt: skip
    """The vouchers of a Transaction Journal saved as CSV, or of the account ledger as a table. ``payable_objects``
    and ``tax_objects``: the objects of the lines AP did not choose (trade, intercompany and retainage payable; the
    GST clearing account). Every voucher is kept, also one that does not balance or pays an affiliate: it is marked, and
    ``coding_lines`` leaves it out. ``gl_dates`` (the account ledger as a table): the G/L dates its order is told
    from, a whole pull's when the file is one chunk of it (B-3187); None: the file's own. ``day_first`` (the account
    ledger as a table): the order kept or chosen for dates that nothing in the pull tells (``ops/jde_dates``), read
    so. Raises ValueError when the file is not a CSV at all."""
    rows = _rows(data)
    intercompany = frozenset(clean(o) for o in payable_objects.intercompany)
    retainage = frozenset(clean(o) for o in payable_objects.retainage)
    kinds = {clean(o): TAX for o in tax_objects}
    kinds |= {clean(o): PAYABLE for o in (*payable_objects.trade, *intercompany, *retainage)}
    flat, at = flat_header(rows)
    if at is not None:
        return _read_flat(rows, at, flat, kinds, intercompany, retainage, gl_dates, day_first)
    pos, header = _positions(rows, loose=True)
    if header is not None and (lacks := header_lacks(rows[header])):  # (never read by position: B-2407)
        named = " and ".join(f"“{name}”" for name in lacks)
        raise ValueError(f"The report's header row has no {named} column{'s' if len(lacks) > 1 else ''}, so its "
                         "lines cannot be read: run report R09321 again and save it as CSV as it comes.")  # fmt: skip
    start = 0 if header is None else header + 1
    seen = _Seen(titles=sum(1 for row in rows[:start] if any(cell.strip() for cell in row)), no_header=header is None)
    drafts: list[_Draft] = []
    texts = [_cell(row, pos["gl_date"]) for row in rows[start:] if SEPARATOR in _cell(row, pos["account"])]
    day_first, seen.dates = gl_date_order(texts)
    year_first = _year_first(texts)
    unread = frozenset(year_first)
    for n, row in enumerate(rows[start:], start=start + 1):
        if SEPARATOR not in _cell(row, pos["account"]):
            _not_data(row, pos, seen)
            continue
        doc_type, company, gl_date = (_cell(row, pos[name]) for name in _HEAD)
        if doc_type:
            date = None if gl_date in unread else _gl_date(gl_date, day_first=day_first)
            drafts.append(_Draft(n, doc_type, company, date.isoformat() if date else ""))
        read = _line(n, row, pos, kinds)
        if read is None or not drafts or not doc_type and (company or gl_date):
            seen.unreadable.append(n)  # no amount, before the first voucher, or neither a first row nor a next one
            continue
        line, debit, credit = read
        draft = drafts[-1]
        draft.lines.append(line)
        draft.net += debit - credit
        draft.both_columns = draft.both_columns or bool(debit and credit)
        draft.supplier_number = draft.supplier_number or _cell(row, pos["supplier"])
        draft.supplier_name = draft.supplier_name or _cell(row, pos["name"])
        seen.debit += debit
        seen.credit += credit
    vouchers = tuple(_voucher(draft, intercompany, retainage) for draft in drafts if draft.lines)
    totals = _totals(vouchers, seen)
    return Journal(
        vouchers,
        tuple(_notes(vouchers, totals, seen)),
        totals,
        day_first,
        unreadable=tuple(seen.unreadable),
        year_first=year_first,
    )


def _flat_account(row: list[str], where: dict[str, int], parts: bool) -> str:
    """A table row's account string: of its business unit, object and subsidiary when the table has them (``parts``)
    and the row an object, else its account number as written."""
    if parts and _cell(row, where["object"]):
        code = code_of(_cell(row, where["object"]), _cell(row, where["subsidiary"]))
        return join_account(_cell(row, where["business_unit"]), code)
    return _cell(row, where["account"])


def _read_flat(rows: list[list[str]], at: int, pos: dict[str, int], kinds: dict[str, str],
               intercompany: frozenset[str], retainage: frozenset[str],
               gl_dates: Sequence[str] | None = None, given: bool | None = None) -> Journal:  # fmt: skip
    """The vouchers of the account ledger as a table, its header on row ``at``: a voucher is the lines of one document
    (company, type and number) of one G/L date, wherever they are (F0911's key, J-29: a pay item added later is a
    voucher of its own date, so a pull holding one of its dates keeps the other's, B-3182); a line's account is its
    business unit, object and subsidiary when the table has them, else its account number. A row with no account is a
    total (an amount alone) or a title. A document with a line voided (``VOIDED``) or reversed by itself next period
    (``REVERSING``) is left out whole, and each said (HIS-GL-00; a document with a line of each is a void); a row of
    another ledger than the actual amounts (``ACTUAL``) is left out, and said; so is a row of JD Edwards' automatic
    entries (``AUTOMATIC``, J-90), counted, the rest read as the same rows without them."""
    where = {name: pos.get(name, _NOWHERE) for name in (*FLAT_ALIASES, *POSITIONS)}
    parts = "business_unit" in pos and "object" in pos
    seen = _Seen(titles=sum(1 for row in rows[:at] if any(cell.strip() for cell in row)))
    numbered = [(n, row) for n, row in enumerate(rows[at + 1 :], start=at + 2)]
    automatic = automatic_entry(rows[at])
    if automatic is not None:
        numbered = [(n, row) for n, row in numbered if not automatic(row)]
        seen.automatic = len(rows) - at - 1 - len(numbered)
    numbered, seen.repeated, seen.unnumbered = _once_a_key(rows[at], numbered)
    data = [row for _n, row in numbered]
    accounts = [_flat_account(row, where, parts) for row in data]
    dated = [[account, _cell(row, where["gl_date"])] for account, row in zip(accounts, data, strict=True)]
    texts = [date for account, date in dated if SEPARATOR in account] if gl_dates is None else gl_dates
    year_first = _year_first(texts)
    day_first, seen.dates = (given, year_first_said(year_first)) if given is not None else gl_date_order(texts)
    unread = frozenset(year_first)
    marked: dict[tuple[str, str, str], str] = {}
    for row in data:
        code = _cell(row, where["reverse_void"]).upper()
        if code in (VOIDED, REVERSING):
            key = _document(row, where)
            marked[key] = VOIDED if VOIDED in (code, marked.get(key)) else code
    drafts: dict[tuple[str, str, str, str], _Draft] = {}
    for (n, row), account in zip(numbered, accounts, strict=True):
        cents = _cents(_cell(row, where["amount"]))
        document = _cell(row, where["document"])
        if SEPARATOR not in account and not document:
            if any(cell.strip() for cell in row):
                seen.total_rows += cents is not None and bool(_cell(row, where["amount"]))
                seen.titles += cents is None or not _cell(row, where["amount"])
                seen.left_out += 1
            continue
        ledger = _cell(row, where["ledger_type"]).upper()
        if ledger and ledger != ACTUAL:
            seen.ledgers[ledger] += 1
            seen.left_out += 1
            continue
        business_unit, code = split_account(account)
        obj, subsidiary = split_code(code)
        if cents is None or not document or not obj or SEPARATOR not in account:  # (a document's line: B-3486)
            seen.unreadable.append(n)
            seen.left_out += 1
            continue
        key = _document(row, where)
        if key in marked:
            (seen.voided if marked[key] == VOIDED else seen.reversing).add(key)
            seen.left_out += marked[key] != VOIDED  # (a void's rows take its voucher out of the learning: B-3107)
            seen.reversing_rows += marked[key] != VOIDED
            continue
        text = _cell(row, where["gl_date"])
        date = None if text in unread else _gl_date(text, day_first=day_first)
        day = date.isoformat() if date else ""
        draft = drafts.get((*key, day))  # (a G/L document is of one G/L date: F0911's key, J-29, B-3182)
        if draft is None:
            company = _cell(row, where["company"])  # (as the file writes it: the voucher's identity, D-266)
            draft = drafts[(*key, day)] = _Draft(n, key[1], company, day, document=key[2])
        units = parse_amount(_cell(row, where["units"])) if _cell(row, where["units"]) else None
        draft.lines.append(Line(n, join_account(business_unit, code), business_unit, obj, subsidiary,
                                _cell(row, where["description"]), cents / 100, _cell(row, where["remark"]),
                                kinds.get(obj, CODING), _cell(row, where["subledger"]).upper(),
                                _cell(row, where["subledger_type"]).upper()[:1], units or None,
                                _line_number(_cell(row, where["line"])),
                                _cell(row, where["line_ext"]).upper()))  # fmt: skip
        draft.net += cents
        draft.supplier_number = draft.supplier_number or _cell(row, where["supplier"])
        draft.supplier_name = draft.supplier_name or _cell(row, where["name"]) or _cell(row, where["explanation"])
        seen.debit += max(cents, 0)
        seen.credit += max(-cents, 0)
    for draft in drafts.values():  # (numbered: in F0911's order, wherever the file put each line, as merged_voucher)
        if all(line.line_number for line in draft.lines):
            draft.lines.sort(key=_line_order)
    vouchers = tuple(_voucher(draft, intercompany, retainage, flat=True) for draft in drafts.values())
    totals = _totals(vouchers, seen)
    told = gl_dates if gl_dates is not None else [date for _, date in dated]
    guessed = given is None and not _told(date for date in told if date not in unread)
    return Journal(vouchers, tuple(_notes(vouchers, totals, seen, flat=True)), totals, day_first, flat=True,
                   voided=tuple(sorted(seen.voided)), order_guessed=guessed,
                   other_ledgers=seen.ledgers.total(), automatic=seen.automatic, repeated=seen.repeated,
                   unnumbered=seen.unnumbered, unreadable=tuple(seen.unreadable),
                   reversing=tuple(sorted(seen.reversing)), reversing_rows=seen.reversing_rows,
                   ledgers=tuple(sorted(seen.ledgers.items())),
                   titles_totals=(seen.titles, seen.total_rows), left_out=seen.left_out,
                   year_first=year_first)  # fmt: skip


def row_key(header: Sequence[Any]) -> Callable[[Sequence[Any]], tuple[str, ...] | None] | None:
    """A G/L row's own key within its document (F0911's, J-29: its line number, its line extension when the table has
    it, its ledger type, blank read as ``ACTUAL``), its cells as written; None for a row with no line number or no
    document number. None when the table lacks the company, document type, document number or line number column: its
    rows are never taken for repeats. One rule for ``jde import``'s pull (``ops/jde_import._row_key``) and a file
    read whole (``_read_flat``)."""
    flat = _flat_columns(header)
    if not all(f in flat for f in ("company", "doc_type", "document", "line")):
        return None
    at, document, ledger = [flat["line"], *(flat[f] for f in ("line_ext",) if f in flat)], flat["document"], flat.get(
        "ledger_type")  # fmt: skip

    def own(row: Sequence[Any]) -> tuple[str, ...] | None:
        cells = tuple(str(row[i] or "").strip() if i < len(row) else "" for i in at)
        if not cells[0] or document >= len(row) or not str(row[document] or "").strip():
            return None
        kind = str(row[ledger] or "").strip().upper() if ledger is not None and ledger < len(row) else ""
        return (*cells, kind or ACTUAL)

    return own


def _once_a_key(header: Sequence[Any], numbered: list[tuple[int, list[str]]]
                ) -> tuple[list[tuple[int, list[str]]], int, int]:  # fmt: skip
    """``numbered`` (a table's rows, each with its row number) with a row of a key read before in it (its document
    and G/L date, and ``row_key``) kept once, as last read, in the place of its first, as ``jde import`` keeps a
    pull's (B-3325); how many were dropped; and how many rows of a document have no line number (each kept, never
    taken for a repeat), 0 when the table has no line number column."""
    own = row_key(header)
    if own is None:
        return numbered, 0, 0
    flat = _flat_columns(header)
    group = [flat[f] for f in ("company", "doc_type", "document", "gl_date") if f in flat]
    kept: dict[Any, tuple[int, list[str]]] = {}
    unnumbered = 0
    for i, (n, row) in enumerate(numbered):
        cells = own(row)
        if cells is None:
            unnumbered += bool(_cell(row, flat["document"])) and not _cell(row, flat["line"])
            kept[i] = (n, row)
        else:
            kept[(*(_cell(row, g) for g in group), cells)] = (n, row)
    return list(kept.values()), len(numbered) - len(kept), unnumbered


def repeats_said(count: int) -> str:
    """What is said of ``count`` rows of a G/L file whose key (``row_key``) came before in it."""
    repeat = "repeats" if count == 1 else "repeat"
    return (f"{plural(count, 'row')} {repeat} a row of the same key read before in this file (company, document type, "
            "document, G/L date, line number, line extension and ledger type), as overlapping files or pages give a "
            "row twice: each was kept once, as last read.")  # fmt: skip


def unnumbered_said(count: int) -> str:
    """What is said of ``count`` rows of a G/L file with no line number (F0911 JELN), each kept."""
    return (f"{plural(count, 'row')} with no line number (F0911 JELN): each kept as a line of its own, never taken for "
            "a repeat of another row.")  # fmt: skip


def automatic_entry(header: Sequence[Any]) -> Callable[[Sequence[Any]], bool] | None:
    """Whether a row of the account ledger as a table (its header ``header``) is one of JD Edwards' automatic
    entries (document type ``AUTOMATIC``, J-90); None when the table has no document type column."""
    at = _flat_columns(header).get("doc_type")
    if at is None:
        return None
    return lambda row: at < len(row) and str(row[at] or "").strip().upper() == AUTOMATIC


def automatic_said(count: int) -> str:
    """What is said of ``count`` rows of JD Edwards' automatic entries left out (``AUTOMATIC``)."""
    it = "it" if count == 1 else "them"
    return (
        f"{plural(count, 'row')} of JD Edwards' automatic entries (document type {AUTOMATIC}: the payable and tax "
        f"lines the post adds) left out: nothing to learn from {it}."
    )


def voided_said(count: int) -> str:
    """What is said of ``count`` documents voided in JD Edwards (``VOIDED``), left out."""
    were, them = ("was", "it") if count == 1 else ("were", "them")
    return (f"{plural(count, 'voucher')} voided in JD Edwards (a line marked {VOIDED}) {were} left out: nothing is "
            f"learned from {them}.")  # fmt: skip


def reversing_said(count: int, rows: int = 0) -> str:
    """What is said of ``count`` entries JD Edwards reverses by itself next period (``REVERSING``), left out, and
    of their ``rows`` when given (a load that counts the rows it left out says them, so its counts add up)."""
    were, them = ("was", "it") if count == 1 else ("were", "them")
    rows_said = f"; {plural(rows, 'row')}" if rows else ""
    return (f"{plural(count, 'entry', 'entries')} JD Edwards reverses by itself in the next period (a line marked "
            f"{REVERSING}, an accrual{rows_said}) {were} left out: nothing is learned from {them}.")  # fmt: skip


def ledgers_said(ledgers: Iterable[tuple[str, int]]) -> str:
    """What is said of the lines of another ledger than ``ACTUAL`` left out, ``ledgers`` (ledger, lines) in order."""
    ledgers = list(ledgers)
    count = sum(n for _ledger, n in ledgers)
    return (f"{plural(count, 'line')} of another ledger than the actual amounts ({ACTUAL}) "
            f"{'was' if count == 1 else 'were'} left out: " + ", ".join(f"{ledger} {n:,}" for ledger, n in ledgers)
            + ".")  # fmt: skip


def skipped_said(titles: int, totals: int) -> str:
    """What is said of a file's title or page header rows and its total rows, skipped."""
    return f"Skipped: {plural(titles, 'title or page header row')} and {plural(totals, 'total row')}."


def left_out_said(left: dict[str, Any]) -> list[str]:
    """What is said of the documents and rows a G/L table's reader left out but those it could not read
    (``unreadable_said``) and JD Edwards' automatic entries (``automatic_said``): ``left`` a ``Journal``'s, or several
    chunks' put together (B-3486): its ``voided`` and ``reversing`` documents (and ``reversing_rows``, their rows),
    its ``ledgers`` (ledger, lines) and its ``titles_totals`` (title rows, total rows)."""
    said = [voided_said(len(left["voided"]))] if left.get("voided") else []
    said += [reversing_said(len(left["reversing"]), left.get("reversing_rows", 0))] if left.get("reversing") else []
    said += [ledgers_said(left["ledgers"])] if left.get("ledgers") else []
    said += [skipped_said(*left["titles_totals"])] if any(left.get("titles_totals", ())) else []
    return said


def undated_said(count: int, where: str) -> str:
    """What is said of ``count`` vouchers kept with no G/L date that could be read (``where``: their rows' numbers,
    or the files of a pull whose chunks number their rows their own way)."""
    return f"{plural(count, 'voucher')} with no G/L date that could be read: {where}."


def unreadable_said(count: int, where: str) -> str:
    """What is said of ``count`` rows left out as their account, amount or voucher could not be read (``where``: the
    rows' numbers, or the files of a pull whose chunks number their rows their own way)."""
    return (f"{plural(count, 'row')} left out, because the account, the amount or the voucher it belongs to could not "
            f"be read: {where}.")  # fmt: skip


def _line_number(text: str) -> str:
    """A G/L line's number as compared: "1", "1.0" and "1.000" are line 1; "" for none."""
    amount = parse_amount(text) if text else None
    if amount is None:
        return text
    return str(int(amount)) if amount == int(amount) else f"{amount:.3f}".rstrip("0")


def _line_order(line: Line) -> tuple[Any, ...]:
    amount = parse_amount(line.line_number)
    return (amount if amount is not None else float("inf"), line.line_number, line.line_ext)


def merged_voucher(voucher: Voucher, kept: Sequence[Line], intercompany: Iterable[str] = (),
                   retainage: Iterable[str] = ()) -> Voucher | None:  # fmt: skip
    """A G/L document of a later pull (``voucher``) beside the lines kept of it before (``kept``, the same document
    and G/L date): the voucher to keep, or None to keep what was kept as it was (B-3259). A pull of only the lines
    changed since (J-71) holds some of its lines. When every line has its number (F0911's key within the document,
    J-29), the lines listed take the place of those kept of their number and the others stay, the voucher worked out
    again from them (``intercompany``, ``retainage``: the payable objects it is read with), unless that no longer
    balances where what was kept did (two lines of one number written two ways: kept as it was). Without the
    numbers, a copy with fewer lines than kept whose lines do not add up to nothing is not the whole document: kept
    as it was; any other replaces it, as before."""
    if not kept:
        return voucher
    if not all(line.line_number for line in (*voucher.lines, *kept)):
        short = len(voucher.lines) < len(kept) and abs(sum(round(li.amount * 100) for li in voucher.lines)) > 1
        return None if short else voucher
    listed = {(line.line_number, line.line_ext) for line in voucher.lines}
    lines = sorted([*[li for li in kept if (li.line_number, li.line_ext) not in listed], *voucher.lines],
                   key=_line_order)  # fmt: skip
    net = sum(round(line.amount * 100) for line in lines)
    if abs(net) > 1 and abs(sum(round(li.amount * 100) for li in kept)) <= 1:
        return None
    draft = _Draft(voucher.row, voucher.doc_type, voucher.company, voucher.gl_date, lines,
                   voucher.supplier_number, voucher.supplier_name, net, document=voucher.document)  # fmt: skip
    return _voucher(draft, frozenset(clean(o) for o in intercompany), frozenset(clean(o) for o in retainage), True)


def _document(row: list[str], where: dict[str, int]) -> tuple[str, str, str]:
    """The document a row of the table is of: its company (as ``company_code`` writes it), type and number (without
    its leading zeros), so a file writing 1 and 0007002 names the document another writes 00001 and 7002 (B-3119)."""
    number = _cell(row, where["document"])
    return company_code(_cell(row, where["company"])), _cell(row, where["doc_type"]), number.lstrip("0") or number


def _totals(vouchers: tuple[Voucher, ...], seen: _Seen) -> Totals:
    kinds = [line.kind for voucher in vouchers for line in voucher.lines]
    dates = sorted(voucher.gl_date for voucher in vouchers if voucher.gl_date)
    grand = seen.grand
    return Totals(
        vouchers=len(vouchers), lines=len(kinds),
        coding=kinds.count(CODING), payable=kinds.count(PAYABLE), tax=kinds.count(TAX),
        first_date=dates[0] if dates else "", last_date=dates[-1] if dates else "",
        debit=seen.debit / 100, credit=seen.credit / 100,
        file_debit=grand[0] / 100 if grand else None, file_credit=grand[1] / 100 if grand else None,
        differ=grand is not None and grand != (seen.debit, seen.credit),
    )  # fmt: skip


def _first(items: list[str]) -> str:
    """ "8, 12 and 3 more": the first few of a long list."""
    more = len(items) - SHOWN
    return ", ".join(items[:SHOWN]) + (f" and {more:,} more" if more > 0 else "")


def _notes(vouchers: tuple[Voucher, ...], totals: Totals, seen: _Seen, flat: bool = False) -> list[str]:
    """What a person should know about the file before it is used, in plain words."""
    notes = []
    if seen.no_header:
        notes.append("No header row was found, so the report's standard column positions were used.")
    period = f", G/L dates {totals.first_date} to {totals.last_date}" if totals.first_date else ""
    notes.append(f"Read: {plural(totals.vouchers, 'voucher')} with {plural(totals.lines, 'line')}{period}.")
    notes.append(
        f"The lines by kind: {totals.coding:,} coding (what AP chose), {totals.payable:,} payable and "
        f"{totals.tax:,} tax (what JD Edwards added)."
    )
    companies = Counter(voucher.company for voucher in vouchers if voucher.company)
    if flat and companies:  # (every company's vouchers are kept, each with its company, D-266)
        notes.append("Vouchers by company: " + ", ".join(f"{company} {count:,}" for company, count in
                                                         sorted(companies.items())) + ".")  # fmt: skip
    if seen.voided:
        notes.append(voided_said(len(seen.voided)))
    if seen.reversing:
        notes.append(reversing_said(len(seen.reversing)))
    if seen.automatic:
        notes.append(automatic_said(seen.automatic))
    if seen.repeated:
        notes.append(repeats_said(seen.repeated))
    if seen.unnumbered:
        notes.append(unnumbered_said(seen.unnumbered))
    if seen.ledgers:
        notes.append(ledgers_said(sorted(seen.ledgers.items())))
    left_out = sum(voucher.payable_left_out for voucher in vouchers)
    if left_out:
        notes.append(
            f"{plural(left_out, 'voucher')} with no payable line (the export left out the payable lines JD "
            "Edwards adds): each is read as complete, what the supplier is owed the sum of its lines."
        )
    if seen.titles or seen.total_rows:
        notes.append(skipped_said(seen.titles, seen.total_rows))
    if seen.dates:
        notes.append(seen.dates)
    undated = [str(voucher.row) for voucher in vouchers if not voucher.gl_date]
    if undated:
        notes.append(undated_said(len(undated), f"row {_first(undated)}"))
    affiliates = sum(voucher.affiliate for voucher in vouchers)
    if affiliates:
        notes.append(f"{plural(affiliates, 'voucher')} with an intercompany payable line (an affiliate's).")
    credits = sum(voucher.credit for voucher in vouchers)
    if credits:
        notes.append(f"{plural(credits, 'voucher')} with a negative amount (a credit).")
    unbalanced = [f"row {v.row} ({' '.join((v.supplier_number, v.supplier_name)).strip() or 'no supplier'})"
                  for v in vouchers if not v.balanced]  # fmt: skip
    if unbalanced:
        notes.append(
            f"{plural(len(unbalanced), 'voucher')} where the debits and the credits are not the same amount "
            f"(kept and marked): {_first(unbalanced)}."
        )
    both = [str(voucher.row) for voucher in vouchers if voucher.both_columns]
    if both:
        notes.append(
            f"{plural(len(both), 'voucher')} with a line that has an amount in both the debit and the credit column "
            f"(kept and marked): row {_first(both)}."
        )
    if seen.unreadable:
        notes.append(unreadable_said(len(seen.unreadable), f"row {_first([str(n) for n in seen.unreadable])}"))
    notes.append(_control_note(totals, flat))
    return notes


def _control_note(totals: Totals, flat: bool = False) -> str:
    read = f"debits {totals.debit:,.2f} and credits {totals.credit:,.2f}"
    if flat and totals.file_debit is None:
        return f"The lines read: {read}. A table of G/L lines has no Grand Total row to check them against."
    if totals.file_debit is None:
        return (
            f"The file has no Grand Total row, so the lines read ({read}) could not be checked against the report's "
            "own total. The file may be cut short."
        )
    if totals.differ:
        return (
            f"Warning: the lines read do not add up to the report's Grand Total. The lines read: {read}. The Grand "
            f"Total row: debits {totals.file_debit:,.2f} and credits {totals.file_credit:,.2f}. Rows are missing "
            "from this file or could not be read."
        )
    return f"No row is missing: the lines read match the report's Grand Total row ({read}, as the report prints them)."


def journal_of(vouchers: Iterable[Voucher]) -> Journal:
    """A journal of these vouchers alone (a part of a file's, or the ones a database keeps): no notes, and no control
    total to add up to."""
    kept = tuple(vouchers)
    return Journal(kept, (), _totals(kept, _Seen()))


def looks_like_journal(data: bytes) -> bool:
    """True for a Transaction Journal saved as CSV: its first cell is the report's number, or its header row is
    there (only the start of the file is read)."""
    try:
        rows = _rows(data[:_HEAD_BYTES])
    except ValueError:
        return False
    named = any(_cell(row, 0).upper() == REPORT for row in rows[:1])
    return named or _positions(rows)[1] is not None


def is_gl_lines(data: bytes) -> bool:
    """True for the account ledger as a table saved as CSV (``FLAT_ALIASES``): its header is in the start of the
    file."""
    try:
        rows = _rows(data[:_HEAD_BYTES])
    except ValueError:
        return False
    return flat_header(rows)[1] is not None


def numbered_lines(data: bytes) -> bool:
    """True for the account ledger as a table (``is_gl_lines``) with each line's number (F0911's JELN, J-29), by which
    a file's lines are merged into a document kept (``merged_voucher``, B-3259)."""
    try:
        rows = _rows(data[:_HEAD_BYTES])
    except ValueError:
        return False
    columns, at = flat_header(rows)
    return at is not None and "line" in columns


def sheet_cell(cell: Any) -> str:
    """A workbook's cell (text, a number, a date) as the journal's reader reads it: a whole number without its ".0", a
    date as YYYY-MM-DD, nothing as blank."""
    if cell is None:
        return ""
    if isinstance(cell, dt.datetime):
        return cell.date().isoformat()
    if isinstance(cell, dt.date):
        return cell.isoformat()
    return str(int(cell)) if isinstance(cell, float) and cell.is_integer() else str(cell)


def sheet_csv(rows: Iterable[Sequence[Any]]) -> bytes:
    """A sheet's rows (a workbook's cells: ``sheet_cell``) as the CSV the journal's reader reads."""
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\r\n")
    for row in rows:
        writer.writerow([sheet_cell(cell) for cell in row])
    return text.getvalue().encode("utf-8-sig")


def _voided(voucher: Voucher) -> bool:
    """A voucher voided, its lines and the void's in one document (D-258): each account's lines add up to nothing."""
    cents: Counter[str] = Counter()
    for line in voucher.lines:
        cents[line.account] += round(line.amount * 100)
    return not any(cents.values())


def payable_left_out(journal: Journal) -> bool:
    """Whether the account ledger as a table came without its payable lines (none needs a trade payable object to
    tell its payable lines from AP's coding): a voucher of it has none and does not add up to nothing, no line of it
    is a payable object's, and no object closes two or more of the vouchers that add up to nothing and most of them
    (``_closing``), as a trade payable object closes those posted with it, however many are not posted yet (B-2751).
    A voided voucher (each account's lines add up to nothing) says nothing of it, nor one voucher moving an amount
    between accounts (B-2740)."""
    if not journal.flat or not any(v.payable_left_out for v in journal.vouchers):
        return False
    if any(
        line.kind == PAYABLE for voucher in journal.vouchers if not voucher.payable_left_out for line in voucher.lines
    ):  # (a retainage line beside the payable lines left out says nothing of them)
        return False
    whole = [v for v in journal.vouchers if v.balanced and not v.payable_left_out and not _voided(v)]
    closing = _closing(whole)
    trade = closing.best()
    return not trade or closing.either[trade] < max(2, CLOSES_MOST * len(whole))


def cut_by_excel(journal: Journal, units: Iterable[str] = (), objects: Iterable[str] = ()) -> list[str]:
    """The account strings of ``journal`` a save through Excel cut short, in order (B-2346): an account cell with one
    dot reads to Excel as a number, so "0021061010.2110" became "21061010.211". ``units``, ``objects``: the chart's
    business units and objects (none without a chart). Such a line's business unit is one of the chart's or the
    file's own without its leading zeros, or shorter than every one of the chart's; or its object is shorter than
    every one of the chart's, or one of them without its last zeros."""
    lines = [line for voucher in journal.vouchers for line in voucher.lines]
    units, objects = {clean(u) for u in units} - {""}, {clean(o) for o in objects} - {""}
    padded = {u.lstrip("0"): u for u in {*units, *(line.business_unit for line in lines)} if u.startswith("0")}
    trailing = {o.rstrip("0"): o for o in objects if o.endswith("0")}
    shortest_unit, shortest_object = min(map(len, units), default=0), min(map(len, objects), default=0)
    cut = [line.account for line in lines
           if not line.subsidiary and (line.business_unit in padded or len(line.business_unit) < shortest_unit
                                       or len(line.object) < shortest_object
                                       or (line.object not in objects and line.object in trailing))]  # fmt: skip
    return list(dict.fromkeys(cut))


def coding_lines(
    journal: Journal, *, include_affiliates: bool = False, include_unbalanced: bool = False
) -> list[CodingLine]:
    """The lines to learn from: the coding lines of the vouchers, without those of an affiliate's voucher or of one
    that does not balance unless asked for. Each carries its voucher's supplier, G/L date and how many coding lines
    the voucher has; its ``line.remark`` is what AP wrote."""
    found: list[CodingLine] = []
    for voucher in journal.vouchers:
        if voucher.affiliate and not include_affiliates or not voucher.balanced and not include_unbalanced:
            continue
        coding = [line for line in voucher.lines if line.kind == CODING]
        found += [
            CodingLine(line, voucher.row, voucher.supplier_number, voucher.supplier_name, voucher.gl_date, len(coding))
            for line in coding
        ]
    return found


# --- Which objects are the payable and tax ones ---------------------------------------------------------------------


def _side_objects(voucher: Voucher) -> tuple[set[str], set[str]]:
    """The objects of a voucher's credit lines and of its debit lines (a line of zero is on neither side)."""
    credits = {line.object for line in voucher.lines if line.amount < 0}
    debits = {line.object for line in voucher.lines if line.amount > 0}
    return credits, debits


@dataclass(slots=True)
class _Closing:
    """How often each object closes a voucher: its lines alone are one side, every other line the other side."""

    credit: Counter[str] = field(default_factory=Counter)  # as credits: what a payable is on an invoice
    either: Counter[str] = field(default_factory=Counter)  # as credits, or as debits (a credit note)
    suppliers: dict[str, set[str]] = field(default_factory=dict)  # the suppliers of the vouchers it closes

    def best(self) -> str:
        """The object that closes the most vouchers from the credit side ("" when none does)."""
        ranked = sorted(self.credit, key=lambda obj: (-self.credit[obj], -self.either[obj], obj))
        return ranked[0] if ranked else ""


def _closing(vouchers: Iterable[Voucher]) -> _Closing:
    found = _Closing()
    for voucher in vouchers:
        credits, debits = _side_objects(voucher)
        for side, other in ((credits, debits), (debits, credits)):
            if len(side) == 1 and other and not side & other:
                (obj,) = side
                found.either[obj] += 1
                found.credit[obj] += side is credits
                found.suppliers.setdefault(obj, set()).add(voucher.supplier_number)
    return found


def _tax_shares(vouchers: Iterable[Voucher], payable: set[str]) -> tuple[Counter[str], dict[str, Counter[int]]]:
    """For each object that is not a payable one: (how many vouchers it is on with other lines beside it, {its
    lines as a percentage of the rest of the voucher, to the nearest percent: on how many vouchers})."""
    on: Counter[str] = Counter()
    shares: dict[str, Counter[int]] = {}
    for voucher in vouchers:
        cents: Counter[str] = Counter()
        for line in voucher.lines:
            cents[line.object] += round(line.amount * 100)
        gross = (
            sum(cents.values())
            if voucher.payable_left_out
            else -sum(amount for obj, amount in cents.items() if obj in payable)
        )
        for obj, amount in cents.items():
            rest = gross - amount
            if obj in payable or not gross or not rest:
                continue
            on[obj] += 1
            shares.setdefault(obj, Counter())[round(100 * amount / rest)] += 1
    return on, shares


def _tax_guess(closed: list[Voucher], payable: set[str]) -> tuple[tuple[str, ...], list[str]]:
    """The objects whose lines are a small steady share of their voucher on many vouchers, and why."""
    on, shares = _tax_shares(closed, payable)
    found, why = [], []
    for obj in sorted(on, key=lambda o: (-on[o], o)):
        percent, steady = shares[obj].most_common(1)[0]
        if on[obj] < max(TAX_VOUCHERS, TAX_ON * len(closed)) or not 0 < percent <= TAX_MOST:
            continue
        if steady >= TAX_STEADY * on[obj]:
            found.append(obj)
            why.append(f"Tax: object {obj} is on {plural(on[obj], 'voucher')} and is {percent}% of the rest of the "
                       f"voucher on {steady:,} of them.")  # fmt: skip
    if not found:
        why.append("Tax: no object is the same small share of its vouchers time after time, so none is taken. If "
                   "the journal has a tax line (GST clearing), name its object.")  # fmt: skip
    return tuple(found), why


def _payable_guess(balanced: list[Voucher]) -> tuple[PayableObjects, list[str]]:
    """The trade payable object and the intercompany one, and why."""
    closing = _closing(balanced)
    trade = closing.best()
    if not trade or closing.either[trade] < CLOSES_MOST * len(balanced):
        return PayableObjects(()), ["Trade payable: no object closes most of the vouchers (its lines alone on one "
                                    "side, every other line on the other), so none is taken. Name the trade payable "
                                    "object."]  # fmt: skip
    why = [f"Trade payable: object {trade} closes {closing.either[trade]:,} of {plural(len(balanced), 'voucher')} "
           "that balance (its lines alone are the other side of the coding lines)."]  # fmt: skip
    rest = [v for v in balanced if all(line.object != trade for line in v.lines)]
    others = _closing(rest)
    second = others.best()
    apart = second and not others.suppliers[second] & closing.suppliers[trade]
    if second and apart and others.either[second] >= max(2, CLOSES_MOST * len(rest)):
        why.append(
            f"Intercompany payable: object {second} closes {others.either[second]:,} of the "
            f"{plural(len(rest), 'voucher')} that {trade} is not on, for "
            f"{plural(len(others.suppliers[second]), 'supplier')} with no voucher that {trade} closes. An "
            "affiliate's vouchers are kept but not learned from; if this is a second trade payable object, move it."
        )
        return PayableObjects((trade,), (second,)), why
    if rest:
        why.append(f"Intercompany payable: none found among the {plural(len(rest), 'voucher')} that {trade} is not "
                   "on.")  # fmt: skip
    return PayableObjects((trade,)), why


def unmarked(chunks: Iterable[bytes]) -> Journal:
    """The G/L lines of a whole pull, its chunks each read with nothing marked, as one journal to work the payable
    and tax objects out from (``suggest_objects``), so every chunk is read with the same ones (B-3255). Each line
    keeps only its account, object and amount."""
    vouchers: list[Voucher] = []
    flat = False
    for data in chunks:
        journal = read_journal(data, payable_objects=PayableObjects(()), tax_objects=())
        flat = flat or journal.flat
        vouchers += [replace(v, lines=tuple(Line(0, sys.intern(line.account), "", sys.intern(line.object), "", "",
                                                 line.amount, "", CODING) for line in v.lines))
                     for v in journal.vouchers]  # fmt: skip
    return Journal(tuple(vouchers), (), _totals(tuple(vouchers), _Seen()), flat=flat)


def suggest_objects(
    data: bytes | Journal, tax_setup_objects: Iterable[str] = ()
) -> tuple[PayableObjects, tuple[str, ...], tuple[str, ...]]:
    """Which objects of a journal file are the lines AP did not choose, worked out from the file itself (read once
    with nothing marked; or a whole pull's, ``unmarked``): (the payable objects, the tax objects, why: a sentence for
    each guess, with its counts).

    * The trade payable object: the one that closes the most vouchers (its lines alone are the credit side, every
      other line the debit side; the other way round on a credit note), when that is most of those that balance.
    * The intercompany payable object: the one that closes most of the vouchers the trade one is not on, for
      suppliers none of which has a voucher the trade one closes.
    * The tax objects: those of ``tax_setup_objects`` (the objects of the tax setup's GL accounts) that the file
      has; with none of them, the objects whose lines are the same small share of the rest of the voucher, to the
      nearest percent, on most of the many vouchers they are on.

    A guess that cannot be made is left empty and said. Raises ValueError when the file is not a CSV at all."""
    journal = data if isinstance(data, Journal) else read_journal(data, payable_objects=PayableObjects(()),
                                                                  tax_objects=())  # fmt: skip
    balanced = [v for v in journal.vouchers if v.balanced and all(_side_objects(v)) and not v.payable_left_out]
    left_out = [v for v in journal.vouchers if v.payable_left_out]
    if payable_left_out(journal):  # (a voucher there that adds up to nothing has no payable line to find, B-2740)
        objects = PayableObjects(())
        why = ["Trade payable: none is needed, the file has no payable lines (the export left them out)."]
    else:
        objects, why = _payable_guess(balanced)
        if not objects.trade:
            return objects, (), tuple(why)
    lines = Counter(line.object for voucher in journal.vouchers for line in voucher.lines)
    mapped = tuple(dict.fromkeys(o for o in (clean(o) for o in tax_setup_objects) if o in lines))
    if mapped:
        why += [f"Tax: object {obj} is a GL account of the tax setup; it is on {plural(lines[obj], 'line')}."
                for obj in mapped]  # fmt: skip
        return objects, mapped, tuple(why)
    payable = {*objects.trade, *objects.intercompany}
    closed = [v for v in balanced if any(line.object in payable for line in v.lines)] + left_out
    tax, said = _tax_guess(closed, payable)
    return objects, tax, tuple(why + said)
