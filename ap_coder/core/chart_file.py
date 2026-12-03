"""The chart of accounts and the business unit master read from JD Edwards' exports as they come (D-209): an .xlsx
with its column names in row 1 (or under a grid's title rows, within the first ``HEADER_ROWS``), nearly every cell
stored as text, a business unit padded with spaces and an empty field a lone space.

The account master is wide and long (110 columns, about 14,700 rows): its one sheet unzips to about 104 MB, far over
what any other spreadsheet AP Coder opens may (``intake/triage.sheet_unzips_too_big``: 20 MB a sheet). So this
reader, and only it, has a higher limit of its own (``SHEET_MOST``), and never holds the sheet: it is read a row at a
time (``read_export`` gives the rows one by one) and only the columns the import needs are kept (six of the chart's).

What bounds a file before memory is spent (B-2123): the sheet's size unzipped (``SHEET_MOST``), every other part's
(``PART_MOST``), how many parts (``PARTS_MOST``), the longest cell (``CELL_MOST``, looked for in the sheet's XML
before it is parsed), the columns (``COLUMNS_MOST``) and the rows (``chart.ROWS_MOST``). Measured on files made up
at each bound (November 2026, a shared machine): a sheet of 249 MB as wide as the export is read in 39 s holding 7 MB
more; 200,000 rows in 18 s holding 40 MB, their import 2 s under the write lock; a file of 500,000 rows is refused
after 15 s with nothing held. A file that is no such workbook is refused in plain words that say what to do, never
with a traceback (B-2124). The survey (``sheet_survey``) takes the time of the XML's length, whatever it holds: a row of
``ROW_MOST`` at most, each sheet read once and ``SURVEYED_MOST`` of them in all (B-2760).

Entry points: ``read_chart``, ``read_business_units`` (a path, or an upload's bytes), giving ``chart.Rows``;
``read_rows``, the rows as they are, for another of JD Edwards' long exports (the vendor information list, D-219);
``sheet_heads``, each sheet's first rows; ``sheet_survey``, each sheet's rows counted without reading them (D-271).
"""

from __future__ import annotations

import codecs
import csv
import html
import io
import itertools
import re
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import chart
from .chart import ChartError
from .csvio import sniff_delimiter

SHEET_MOST = 250_000_000  # a sheet of one of these exports, unzipped (the chart's: 104 MB): read a row at a time
PART_MOST = 20_000_000  # any other file inside the workbook, unzipped (the workbook's texts are read whole)
PARTS_MOST = 1000  # the files inside the workbook (an export has nine)
CELL_MOST = 32_768  # a cell's text (Excel's own limit): a longer run of the sheet's XML with no tag is no cell of ours
COLUMNS_MOST = 1000  # the columns of the first row (the chart's export has 110)
HEADER_ROWS = 10  # the rows the column names are looked for in: a grid's title rows stand above them (B-2273)
SNIFFED = 64 * 1024  # the start of a CSV chart its separator is told from (as ``jde import`` tells it)
MB = 1_000_000
OLD_EXCEL = bytes.fromhex("D0CF11E0A1B11AE1")  # how an .xls, and an .xlsx protected with a password, begins
# What openpyxl and the zip and XML readers under it raise for a file that is no readable workbook.
UNREADABLE = (OSError, SyntaxError, IndexError, AttributeError, EOFError, KeyError, TypeError, ValueError,
              zlib.error, zipfile.BadZipFile)  # fmt: skip


def _start(source: Any) -> bytes:
    if isinstance(source, Path):
        with source.open("rb") as file:
            return file.read(len(OLD_EXCEL))
    return source.getvalue()[: len(OLD_EXCEL)]


def _refuse_too_big(source: Any, name: str) -> None:
    """``ChartError`` for a file that is no .xlsx, or that unzips to more than these exports do, or holds a cell
    longer than a cell can be: the zip's directory is read, then the sheets' XML looked through a block at a time,
    nothing kept."""
    try:
        with zipfile.ZipFile(source) as z:
            parts = [(item.filename, item.file_size) for item in z.infolist()]
            if len(parts) > PARTS_MOST:
                raise ChartError(f"{name} holds {len(parts):,} files inside, far more than a workbook exported from "
                                 "JD Edwards, so it was not opened.")  # fmt: skip
            for part, size in parts:
                most = SHEET_MOST if part.startswith("xl/worksheets/") else PART_MOST
                if size > most:
                    raise ChartError(f"{name} unzips to more than a chart of accounts does ({size // MB:,} MB in one "
                                     f"part; at most {most // MB:,} MB is read), so it was not opened.")  # fmt: skip
            for part, size in parts:
                if part.startswith("xl/worksheets/") and size > CELL_MOST:
                    _refuse_long_cell(z, part, name)
    except ChartError:
        raise
    except (zipfile.BadZipFile, ValueError) as exc:
        if _start(source) == OLD_EXCEL:
            raise ChartError(f"{name} is protected with a password, or is an older Excel file (.xls), so it was not "
                             "read. Open it in Excel, remove the password and save it as .xlsx, or export it from "
                             "JD Edwards again.") from exc  # fmt: skip
        raise ChartError(f"{name} is not an Excel workbook (.xlsx), so it was not read. Use the export as JD Edwards "
                         "saves it.") from exc  # fmt: skip


def _refuse_long_cell(z: zipfile.ZipFile, part: str, name: str) -> None:
    """``ChartError`` when the sheet's XML runs ``CELL_MOST`` bytes with no tag at all: a cell longer than Excel
    itself allows, which the XML reader would hold whole (40 MB of it took 270 MB). A run that long covers one of
    the blocks of half that size, so only whether each block holds a ``<`` is looked at."""
    block = CELL_MOST // 2
    with z.open(part) as sheet:
        while chunk := sheet.read(block * 64):
            for at in range(0, len(chunk) - block + 1, block):
                if b"<" not in chunk[at : at + block]:
                    raise ChartError(f"{name} holds a cell far longer than any of the export's (over {block:,} "
                                     "characters), so it was not opened. Export it from JD Edwards again and use "
                                     "the file as it comes.")  # fmt: skip


def _columns(rows: Iterator[tuple[Any, ...]], columns_of: Callable[[list[str], str], dict[str, str]], name: str,
             sheet: str, about: dict[str, Any]) -> list[tuple[int, str]]:  # fmt: skip
    """(where, header) of the columns to keep, from the row of the export's column names: the sheet's first row, or
    one of the ``HEADER_ROWS`` first under a grid's title rows (no row to delete). ``about`` is told which row it is
    (``header_row``) and the columns found (``found``: {field: header}). ``ChartError`` naming the file when no such
    row is there: an empty sheet, far too many columns, another file."""
    first = next(rows, ())
    headers = ["" if h is None else str(h) for h in first]
    if len(headers) > COLUMNS_MOST:
        raise ChartError(f"{name} has {len(headers):,} columns, far more than the export has, so it was not read. "
                         "Export it from JD Edwards again and use the file as it comes.")  # fmt: skip
    number = 1
    try:
        found = columns_of(headers, name)
    except ChartError as missing:
        below, found = [first], None
        while found is None and number < HEADER_ROWS:
            row = next(rows, None)
            if row is None:
                break
            number += 1
            below.append(row)
            headers = ["" if h is None else str(h) for h in row[:COLUMNS_MOST]]
            try:
                found = columns_of(headers, name)
            except ChartError:
                continue
        if found is None and not any(str(cell).strip() for row in below for cell in row if cell is not None):
            raise ChartError(f"{name}: its first sheet (“{sheet}”) is empty, so it was not read. The export must be "
                             "the first sheet of the workbook, its column names in row 1.") from None  # fmt: skip
        if found is None:
            raise missing from None
    about.update(header_row=number, found=found, width=len(headers))
    return sorted((headers.index(column), column) for column in found.values())


def read_export(source: str | Path | bytes, columns_of: Callable[[list[str], str], dict[str, str]],
                about: dict[str, Any] | None = None, sheet: str = "") -> Iterator[dict[str, Any]]:  # fmt: skip
    """The first sheet's rows, one at a time, each as {header: cell}, of the columns the import needs only: those
    ``columns_of`` finds among the headers (``chart.chart_columns`` or ``chart.bu_columns``). ``source``: the file's
    path, or its bytes. ``about``: a dict told, before the first row is given, the row the column names are on
    (``header_row``) and the columns found (``found``); ``sheet``: the sheet of that name (a workbook of several
    reports, D-266). ``ChartError``, in plain words that name the file, when it is not that export or cannot be read;
    a file open in another program is the caller's to say (``PermissionError``)."""
    name = chart.FILE if isinstance(source, bytes) else Path(source).name
    with _first_sheet(source, name, sheet) as opened:
        rows = opened.iter_rows(values_only=True)
        kept = _columns(rows, columns_of, name, opened.title, {} if about is None else about)
        for row in rows:
            yield {column: row[at] if at < len(row) else None for at, column in kept}


def read_rows(source: str | Path | bytes, name: str = chart.FILE, sheet: str = "") -> Iterator[tuple[Any, ...]]:
    """The first sheet's rows as they are (``sheet``: the sheet of that name), one at a time, for an export read by
    where its columns are (the vendor information list has two columns of one name; the voucher list, B-2433):
    bounded as ``read_export`` is, and refused in the same plain words (``ChartError``), which call the file
    ``name``."""
    with _first_sheet(source, name, sheet) as opened:
        yield from opened.iter_rows(values_only=True)


def sheet_heads(source: bytes, name: str = chart.FILE, most: int = HEADER_ROWS) -> list[tuple[str, list[tuple]]]:
    """Each sheet's name and its ``most`` first rows, of a workbook within the bounds ``read_rows`` reads in (a
    report put on another sheet than the first is found by its name). ``ChartError`` as ``read_rows``'s."""
    import openpyxl

    opened = io.BytesIO(source)
    _refuse_too_big(opened, name)
    try:
        workbook = openpyxl.load_workbook(opened, read_only=True, data_only=True)
    except UNREADABLE as exc:
        raise ChartError(f"{name} could not be read as an Excel workbook, so nothing was read: open it in Excel and "
                         "save it again as .xlsx, or export it from JD Edwards again.") from exc  # fmt: skip
    try:
        return [(sheet.title, [row[:COLUMNS_MOST] for row in itertools.islice(sheet.iter_rows(values_only=True), most)])
                for sheet in workbook.worksheets]  # fmt: skip
    finally:
        workbook.close()


# The workbook's XML as ``sheet_survey`` reads it, a sheet a block at a time with no XML reader (D-271): the start and
# end tags of a row, a cell, a cell's value, an inline string's text and a shared string (``_elements`` pairs them); a
# cell's reference ("C12") and type; a namespace prefix ("x:row") is allowed. No pattern runs past the next tag, so
# the time is the XML's length whatever it holds (B-2760).
def _tags(name: bytes) -> re.Pattern[bytes]:
    """The start and end tags of the element ``name``: whether it is the end tag, its attributes ("/" last: closed in
    itself)."""
    return re.compile(rb"<(/?)(?:\w+:)?" + name + rb"\b([^<>]*)>")


_ROW, _CELL, _VALUE, _TEXT, _SHARED = (_tags(name) for name in (b"row", b"c", b"v", b"t", b"si"))
_ROW_NUMBER = re.compile(rb'\br="(\d+)"')
_REFERENCE = re.compile(rb'\br="([A-Z]+)\d*"')
_TYPE = re.compile(rb'\bt="(\w+)"')
_SHEET = re.compile(rb"<(?:\w+:)?sheet\b[^<>]*>")
_ATTRIBUTE = re.compile(rb'(?<![\w:])([\w:]+)="([^"]*)"')
_ROWS_END = re.compile(rb"</(?:\w+:)?sheetData>|<(?:\w+:)?sheetData\b[^<>]*/>")  # (after it, no row)
BLOCK = 8 * MB  # of a sheet's XML read at a time
ROW_MOST = 8 * MB  # a row of a sheet's XML (the chart's export: 7 KB)
EXCEL_COLUMNS = 16_384  # A to XFD: a cell's reference past Excel's last column is no cell of a workbook
SURVEYED_MOST = 1_000_000_000  # the sheets a survey reads, unzipped (the made-up reports unzip to 9 times their size)


def _elements(xml: bytes, tags: re.Pattern[bytes]) -> Iterator[tuple[bytes, bytes]]:
    """Each element of the XML whose tags are ``tags``, in order: (its attributes, what is between its start and end
    tags; b"" for one closed in itself). A start tag is paired with the end tag after it, each tag looked at once
    (B-2760: a lazy ``(.*?)</row>`` searched to the end of the XML from each row never closed, 80 KB of them 12 s).
    ``ValueError`` for an element never closed, or an end tag with none open: no workbook's XML."""
    opened = None
    for tag in tags.finditer(xml):
        end, attributes = tag.groups()
        if opened is None and not end:
            if attributes.endswith(b"/"):
                yield attributes[:-1], b""
            else:
                opened = tag
        elif opened is not None and end:
            yield opened.group(2), xml[opened.end() : tag.start()]
            opened = None
        else:
            raise ValueError("an element of the XML is not closed, or closed with none open")
    if opened is not None:
        raise ValueError("an element of the XML is never closed")


def _column(letters: bytes) -> int:
    """A cell reference's column as a position from 0 ("A" is 0, "AA" 26); ``EXCEL_COLUMNS`` for one past Excel's
    last (XFD), however many letters it has (four letters are past it)."""
    n = 0
    for letter in letters[:4]:
        n = n * 26 + letter - 64
    return min(n - 1, EXCEL_COLUMNS)


def _parts(z: zipfile.ZipFile) -> tuple[dict[str, str], str]:
    """({sheet title: its part in the zip}, the shared strings' part, "" when there is none)."""
    rels = {}
    for tag in re.findall(rb"<(?:\w+:)?Relationship\b[^<>]*>", z.read("xl/_rels/workbook.xml.rels")):
        found = {k.decode(): html.unescape(v.decode()) for k, v in _ATTRIBUTE.findall(tag)}
        target = found.get("Target", "")
        target = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        rels[found.get("Id", "")] = (found.get("Type", ""), target)
    sheets = {}
    for tag in _SHEET.findall(z.read("xl/workbook.xml")):
        found = {k.decode(): html.unescape(v.decode()) for k, v in _ATTRIBUTE.findall(tag)}
        rid = next((v for k, v in found.items() if k.endswith(":id")), "")
        if rid in rels:
            sheets[found.get("name", "")] = rels[rid][1]
    shared = next((target for kind, target in rels.values() if kind.endswith("/sharedStrings")), "")
    return sheets, shared if shared in z.namelist() else ""


def _shared(z: zipfile.ZipFile, part: str) -> list[str]:
    """The workbook's shared strings, in order, each its text (a rich one's runs joined), stripped."""
    if not part:
        return []
    return [_text(item) for _attributes, item in _elements(z.read(part), _SHARED)]


def _text(xml: bytes) -> str:
    """The text of a string's runs (``<t>``) joined, stripped."""
    return html.unescape(
        b"".join(text for _attributes, text in _elements(xml, _TEXT)).decode("utf-8", "replace")
    ).strip()


def _text_of(attributes: bytes, inner: bytes, shared: list[str]) -> str:
    """A cell's value as ``_cells`` makes openpyxl's (stripped text; a whole number without ".0")."""
    kind = _TYPE.search(attributes)
    kind = kind.group(1) if kind else b"n"
    if kind == b"inlineStr":
        return _text(inner)
    value = next(_elements(inner, _VALUE), None)
    text = html.unescape(value[1].decode("utf-8", "replace")).strip() if value else ""
    if kind == b"s":
        return shared[int(text)] if text.isdigit() and int(text) < len(shared) else ""
    if kind == b"n" and text:
        try:
            return str(float(text)) if any(c in text for c in ".eE") else str(int(text))
        except ValueError:
            return text
    return text


def _last_row_start(xml: bytes) -> int:
    """Where the last row of a block of a sheet's XML starts (its "<row", or "<x:row"), the rows before it whole; 0:
    none yet. Each "row" is looked behind for its "<" within a few bytes only (B-2760: a row's "</" was looked for back
    to the block's start, for each "row>")."""
    at = len(xml)
    while (at := xml.rfind(b"row", 0, at)) >= 0:
        start = xml.rfind(b"<", max(0, at - 64), at)
        if start >= 0 and re.fullmatch(rb"<(?:\w+:)?", xml[start:at]):
            return start
    return 0


def _tally(rows: bytes, shared: list[str], below: int, company: int | None, seen: list[Any]) -> None:
    """Counts the rows of a block of a sheet's XML into ``seen`` ([the last row's number, rows, {company: rows}]):
    those numbered over ``below`` with a cell filled, each by its cell in column ``company`` (None: none)."""
    for attributes, inner in _elements(rows, _ROW):
        number = _ROW_NUMBER.search(attributes)
        seen[0] = int(number.group(1)) if number else seen[0] + 1
        if seen[0] <= below or not inner:
            continue
        filled, theirs, at = False, "", -1
        for cell, value in _elements(inner, _CELL):
            reference = _REFERENCE.search(cell)
            at = _column(reference.group(1)) if reference else at + 1
            if at == company:
                theirs = _text_of(cell, value, shared)
                filled = filled or bool(theirs)
            elif not filled:
                filled = bool(_text_of(cell, value, shared))
            if filled and (company is None or at >= company):
                break
        if filled:
            seen[1] += 1
            if theirs:
                seen[2][theirs] = seen[2].get(theirs, 0) + 1


def _blocks(z: zipfile.ZipFile, part: str) -> Iterator[bytes]:
    """A sheet's XML a block of whole rows at a time (``BLOCK``, cut before a row's start), up to the end of its rows
    (``</sheetData>``: what follows is never read). ``ValueError`` for a row longer than ``ROW_MOST``, which no
    export has: one never closed was held to the end of the sheet and searched again at each block (B-2760)."""
    with z.open(part) as sheet:
        left = b""
        while block := sheet.read(BLOCK):
            left += block
            cut = _last_row_start(left)
            end = _ROWS_END.search(left, cut)
            if end:
                yield left[: end.start()]
                return
            if cut:
                yield left[:cut]
                left = left[cut:]
            elif len(left) > ROW_MOST:
                raise ValueError("a row of the sheet's XML is longer than any export's")
        yield left


def _first_rows(z: zipfile.ZipFile, part: str, shared: list[str], most: int) -> list[list[str]]:
    """A sheet's rows 1 to ``most``, each its cells' texts (``_text_of``) in their columns, "" where there is none, up
    to ``COLUMNS_MOST``."""
    rows: list[list[str]] = []
    for block in _blocks(z, part):
        for attributes, inner in _elements(block, _ROW):
            number = _ROW_NUMBER.search(attributes)
            number = int(number.group(1)) if number else len(rows) + 1
            if number > most or len(rows) >= most:  # (rows numbered 1 again and again: no more kept, B-2761)
                return rows
            rows += [[] for _ in range(number - 1 - len(rows))]  # (rows with no cell, which the XML leaves out)
            cells: list[str] = []
            for cell, value in _elements(inner, _CELL):
                reference = _REFERENCE.search(cell)
                at = _column(reference.group(1)) if reference else len(cells)
                if at >= COLUMNS_MOST:  # (past the columns kept: never padded out to, B-2761)
                    cells += [""] * (COLUMNS_MOST - len(cells))
                    break
                cells += [""] * (at - len(cells)) + [_text_of(cell, value, shared)]
            rows.append(cells[:COLUMNS_MOST])
    return rows


def sheet_survey(source: bytes, pick: Callable[[str, list[list[str]]], tuple[int, int | None] | None],
                 name: str = chart.FILE, most: int = HEADER_ROWS) -> list[tuple[str, int, dict[str, int]]]:  # fmt: skip
    """Each sheet of the workbook, in order: (its title, how many rows under its column names have a cell filled, how
    many of them each company has). ``pick(title, its first ``most`` rows as text)`` says where a sheet's column names
    are (their row number from 1) and its company column's position (None: none); None for a sheet not counted
    (0 rows). The rows are read in the sheets' XML a block at a time, no cell made of them, of each row the cells up to
    one filled and the company's: a workbook of 50 MB in seconds, where reading every row as ``read_rows`` does took
    minutes (D-271). Within the bounds ``read_rows`` reads in, each sheet's XML read once and ``SURVEYED_MOST`` of
    them in all (B-2760); ``ChartError`` as its."""
    opened = io.BytesIO(source)
    _refuse_too_big(opened, name)
    out: list[tuple[str, int, dict[str, int]]] = []
    try:
        with zipfile.ZipFile(opened) as z:
            sheets, strings = _parts(z)
            parts = [part for part in sheets.values() if part.startswith("xl/worksheets/")]
            if len(set(parts)) < len(parts):
                raise ValueError("two sheets of the workbook are one sheet's XML")
            surveyed = sum(z.getinfo(part).file_size for part in parts)
            if surveyed > SURVEYED_MOST:
                raise ChartError(f"{name} unzips to more than a workbook of JD Edwards' reports does "
                                 f"({surveyed // MB:,} MB of sheets; at most {SURVEYED_MOST // MB:,} MB is read), so "
                                 "it was not opened. Put fewer reports in one workbook, or upload them on their own "
                                 "cards.")  # fmt: skip
            shared = _shared(z, strings)
            for title, part in sheets.items():
                if not part.startswith("xl/worksheets/"):
                    continue  # (a chart sheet: no rows)
                picked = pick(title, _first_rows(z, part, shared, most))
                seen: list[Any] = [0, 0, {}]
                for block in _blocks(z, part) if picked is not None else ():
                    _tally(block, shared, picked[0], picked[1], seen)
                out.append((title, seen[1], seen[2]))
    except ChartError:
        raise
    except UNREADABLE as exc:
        raise ChartError(f"{name} could not be read as an Excel workbook, so nothing was read: open it in Excel and "
                         "save it again as .xlsx, or export it from JD Edwards again.") from exc  # fmt: skip
    return out


@contextmanager
def _first_sheet(source: str | Path | bytes, name: str, title: str = "") -> Iterator[Any]:
    """The workbook's first sheet (``title``: the sheet of that name), opened to be read a row at a time once the
    file is within its bounds, and closed at the end. ``ChartError`` for a file that is none, or cannot be read
    (while it is read too)."""
    import openpyxl

    opened = io.BytesIO(source) if isinstance(source, bytes) else Path(source)
    workbook = None
    try:
        _refuse_too_big(opened, name)
        workbook = openpyxl.load_workbook(opened, read_only=True, data_only=True)
        sheet = workbook[title] if title in workbook.sheetnames else workbook.worksheets[0]
        sheet.reset_dimensions()  # the rows as they are, whatever size the file says the sheet has
        yield sheet
    except (ChartError, PermissionError):
        raise
    except UNREADABLE as exc:
        raise ChartError(f"{name} could not be read as an Excel workbook, so nothing was read: open it in Excel and "
                         "save it again as .xlsx, or export it from JD Edwards again.") from exc  # fmt: skip
    finally:
        if workbook is not None:
            workbook.close()


def _read(source: str | Path | bytes, columns_of: Callable[[list[str], str], dict[str, str]],
          rows_of: Callable[..., chart.Rows], wants: Iterable[str] = (),
          anyway: bool = True, sheet: str = "") -> chart.Rows:  # fmt: skip
    """The export's clean rows; what the rows' own rules refuse (``chart.chart_rows``) is said with the file's
    name. An export without a column of ``wants`` is refused before a row is kept (``chart.ColumnsMissing``),
    unless ``anyway``: its rows then say which columns they came without (``Rows.without``)."""
    name = chart.FILE if isinstance(source, bytes) else Path(source).name
    about: dict[str, Any] = {}
    records = read_export(source, columns_of, about, sheet)
    try:
        first = next(records, None)  # (the column names are read with the first row)
        without = tuple(field for field in wants if field not in about["found"])
        if without and not anyway:
            raise chart.ColumnsMissing(name, without)
        rows = itertools.chain(() if first is None else (first,), records)
        read = rows_of(rows, about["found"], about["header_row"])
        read.without = without
        return read
    except ChartError as exc:
        if name == chart.FILE or name in str(exc):
            raise
        raise ChartError(f"{name}: {exc}") from exc.__cause__
    finally:
        records.close()


def read_chart(source: str | Path | bytes, anyway: bool = False, sheet: str = "") -> chart.Rows:
    """The account master's export as clean rows (``chart.chart_rows``). ``chart.ColumnsMissing`` for an export
    without its posting edit or subsidiary column, unless ``anyway`` (``Rows.without`` then names them). ``sheet``:
    the sheet of that name (else the first)."""
    return _read(source, chart.chart_columns, chart.chart_rows, chart.CHART_WANTS, anyway, sheet)


TEXT_FILES = (".csv", ".txt", ".tsv")  # a chart saved as text, streamed from disk by the command line (D-267, D-272)
SNIFF = 1 << 20  # of a text file, the first bytes UTF-16 is told by, and the bytes looked at a time for UTF-8


def text_encoding(path: str | Path) -> str:
    """How a text file is encoded: UTF-16 (Windows' "Unicode text", ReportsNow's) or UTF-8 by its byte-order mark, or
    UTF-16 without one by its first bytes; else UTF-8 when the whole file is, looked at a block at a time (B-2763: by
    its first megabyte alone, Windows' own text whose first accent came later was read as UTF-8 and refused there),
    and text that is not is read as Windows' own (cp1252)."""
    with open(path, "rb") as file:
        head = file.read(SNIFF)
        if head.startswith(codecs.BOM_UTF8):
            return "utf-8-sig"
        if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return "utf-16"
        odd, even = head[1::2], head[0::2]
        if odd and odd.count(0) > len(odd) // 2:  # (letters of one byte each followed by a nought: UTF-16, low first)
            return "utf-16-le"
        if even and even.count(0) > len(even) // 2:
            return "utf-16-be"
        utf8 = codecs.getincrementaldecoder("utf-8")()
        block = head
        while block:
            try:
                utf8.decode(block)  # (a character cut at the block's end is kept for the next)
            except UnicodeDecodeError:
                return "cp1252"
            block = file.read(SNIFF)
    return "utf-8"


def _tab_rows(handle: Any) -> Iterator[tuple[str, ...]]:
    """A tab-delimited file's rows as JD Edwards' query tools write them: each line one row, its cells between tabs,
    never quoted (a quotation mark in a description is text, D-272), lines ended by a line feed (a carriage return
    before it dropped)."""
    for line in handle:
        yield tuple(line.rstrip("\n").rstrip("\r").split("\t"))


def _tab_header(line: str, name: str) -> bool:
    """Whether a line under the first is the chart's column names between tabs: a tab-delimited file under title
    lines (B-3065), never a CSV with a tab in a description."""
    try:
        chart.chart_columns(line.rstrip("\n").rstrip("\r").split("\t")[:COLUMNS_MOST], name)
    except ChartError:
        return False
    return True


def stream_chart_text(path: str | Path, anyway: bool = False) -> tuple[chart.Rows, Iterator[chart.ChartRow]]:
    """A chart of accounts saved as text, read from disk a row at a time: CSV (commas, or semicolons or pipes as
    ``csvio.sniff_delimiter`` tells; its column names in one of its first rows: the account master's export, or the
    build sheet's query, D-267) or tab-delimited (.txt, .tsv: ReportsNow's text, D-272), UTF-8 or UTF-16 with or without
    its byte-order mark (``text_encoding``). Returns (what was read and left out, with a few rows of each reason, and
    the columns it came without, as they are read; its clean rows, given one at a time and never held, so a chart of
    millions of accounts is read in the memory of one). A code's leading zeros and padding come as the file has them
    (the store keeps them without the padding, as JD Edwards compares them). A tab-delimited row whose cells do not line
    up with the column names (more or fewer of them: a tab or a line break inside a value, the file cut short) is left
    out, never read shifted. Up to ``chart.STREAMED_MOST`` rows; ``chart.ColumnsMissing`` as ``read_chart``'s, unless
    ``anyway``; ``ChartError`` naming the file when it is no chart, or not text."""
    name = Path(path).name
    handle = open(path, encoding=text_encoding(path), newline="\n")  # noqa: SIM115  (closed by the rows once read)
    try:
        head = [handle.readline() for _ in range(HEADER_ROWS)]  # (its column names may be under title lines)
        handle.seek(0)
        tabbed = "\t" in head[0] or any(_tab_header(line, name) for line in head[1:] if "\t" in line)
        # (a CSV's separator as ``jde import`` tells it: a semicolon from French (Canada) Excel, B-3199; then commas,
        # as before: a title line above the column names may hold a semicolon, B-3205)
        tried = ("\t",) if tabbed else tuple(dict.fromkeys((sniff_delimiter(handle.read(SNIFFED)), ",")))
        refused: ChartError | None = None
        for delimiter in tried:
            handle.seek(0)
            rows = _tab_rows(handle) if tabbed else (tuple(row) for row in csv.reader(handle, delimiter=delimiter))
            about: dict[str, Any] = {}
            try:
                kept = _columns(rows, chart.chart_columns, name, "text", about)
                break
            except ChartError as exc:
                refused = refused or exc
        else:
            raise refused  # type: ignore[misc]  (the separator told first: its message names its columns)
        without = tuple(field for field in chart.CHART_WANTS if field not in about["found"])
        if without and not anyway:
            raise chart.ColumnsMissing(name, without)
    except UnicodeDecodeError as exc:
        handle.close()
        raise ChartError(f"{name} could not be read as text, so it was not read. Save it from the query tool as "
                         "Unicode text, or UTF-8.") from exc  # fmt: skip
    except BaseException:
        handle.close()
        raise
    out = chart.Rows(without=without)
    width = about["width"]

    def records() -> Iterator[dict[str, Any] | None]:
        with handle:
            try:
                for row in rows:
                    if tabbed and len(row) != width and any(row):
                        yield None  # (cut short, or a tab inside a value: its cells would be read in the wrong columns)
                        continue
                    yield {column: row[at] if at < len(row) else None for at, column in kept}
            except UnicodeDecodeError as exc:
                raise ChartError(f"{name}: row {about['header_row'] + out.parsed + 1:,} could not be read as text, so "
                                 "the file was not read. Save it from the query tool as Unicode text, or UTF-8, and "
                                 "import it again.") from exc  # fmt: skip

    return out, chart.iter_chart_rows(records(), out, about["found"], about["header_row"], chart.STREAMED_MOST)


def read_business_units(source: str | Path | bytes, sheet: str = "") -> chart.Rows:
    """The business unit master's export as clean rows (``chart.bu_rows``); ``sheet`` as ``read_chart``'s."""
    return _read(source, chart.bu_columns, chart.bu_rows, sheet=sheet)
