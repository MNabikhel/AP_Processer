"""How the dates of JD Edwards' tables that read two ways (03/04/2026: 3 April or 4 March) are read, the same in
``jde import`` and on the JD Edwards files page.

A file tells its order by a date after the 12th (25/03/2026, 03/25/2026); each reader reads a column one way, by the
file's own dates (B-3156; a whole pull's, B-3187). A daily refresh often holds only days 1 to 12, so it tells nothing.
The order each date column of a table showed is kept (``KEPT``, per table and column, in the data's settings) and read
by a later pull that cannot tell by itself, said in its load ("as this table's earlier pulls showed"); a pull that tells
the other order than the one kept is refused before anything of the table is written, both said (a file from another
tool, or a mistake), unless the person says to load it all the same (``--yes``). With nothing kept and nothing told,
the person's choice decides (``CHOICE``: the page's Dates setting, or ``jde import --dates``, kept), and with none,
each reader reads as before (the G/L lines month first, the voucher list's dates kept as written), said. A database
with nothing kept behaves as before until a pull tells.

A table's order is decided before it loads (``look``: its rows read once, the date columns only; ``Seen``, in a pass
that reads them for something else too); its cells that read one way by that order are then given to the readers as
YYYY-MM-DD (``normal_row``, ``normal_frame``), so nothing kept is left as text that reads two ways; the G/L lines'
order is given to the journal's reader instead (``given``), which keeps how it read them. ``keep`` saves what a load
showed once it is loaded.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..core.headers import match_columns
from ..erp.statements import column_orders, date_part, date_told, read_date, reads_two_ways

CHOICE = "jde_dates"  # the person's choice: "month first", "day first" or "" (none)
CHOICE_BY = "jde_dates_by"  # where it was made: "page" (the JD Edwards files page's Dates), "command" (--dates)
KEPT = "jde_date_orders"  # {table: {column: "month first" | "day first"}}, as the table's loads showed
# {table: {column: "page" | "command" | "chosen"}}: the orders kept that a person's choice gave, not a pull (an older
# build reads neither this nor CHOICE_BY: it says "as this table's earlier pulls showed", as before)
CHOSEN = "jde_date_orders_chosen"
# What a load says of where an order no date of its pull tells came from (``look``)
WHERE = {"page": "as chosen on the JD Edwards files page", "command": "as chosen with jde import --dates",
         "chosen": "as chosen (the Dates setting on the JD Edwards files page, or jde import --dates)"}  # fmt: skip
MONTH, DAY = "month first", "day first"
ORDERS = {False: MONTH, True: DAY}
OPTIONS = {"month-first": False, "day-first": True}  # ``jde import --dates``
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
# The tables with dates a reader reads, as each is said
TABLES = {"vouchers": "the voucher list", "gl_lines": "the G/L lines", "receivers": "the receipts",
          "tax_areas": "the tax areas", "companies": "the companies", "fiscal": "the fiscal date patterns"}  # fmt: skip
AS_BEFORE = {"gl_lines": "read month first, as before", "vouchers": "kept as written, as before",
             "companies": "not read as dates, kept blank"}  # fmt: skip
# (the tables whose own load says what it kept of such dates and what to do: ``receipts.dates_said``,
# ``jde_settings.tax_area_dates_said``, ``companies.fiscal_unread``)
SAID_BY_ITS_LOAD = ("receivers", "tax_areas", "fiscal")
CLI_ANYWAY = " Check the file, or give --yes to load it all the same (its order is then kept for this table)."
PAGE_ANYWAY = (" Check the file. If it is right, choose how dates read under Dates on this page (that forgets what the "
               "earlier loads showed) and load it again.")  # fmt: skip
# (the same, said on another page: Exports' voucher list, Learning's past coding)
ELSEWHERE_ANYWAY = (" Check the file. If it is right, choose how dates read under Dates on the JD Edwards files page "
                    "(that forgets what the earlier loads showed) and load it again.")  # fmt: skip


def _fields(table: str) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """A table's columns ({field: its names}) and its date fields."""
    from ..coding import companies, receipts
    from ..erp import jde_settings, journal, registers

    return {
        "vouchers": (registers.VOUCHER_ALIASES, ("invoice_date", "gl_date")),
        "gl_lines": (journal.FLAT_ALIASES, ("gl_date",)),
        "receivers": (receipts.COLUMN_ALIASES, receipts.DATES),
        "tax_areas": (jde_settings.TAX_AREA_ALIASES, jde_settings.TAX_AREA_DATES),
        "companies": (companies.COMPANY_ALIASES, companies.COMPANY_DATES),
        "fiscal": (companies.FISCAL_ALIASES, companies.FISCAL_DATES),
    }[table]


def date_columns(table: str, headers: Sequence[str]) -> dict[str, str]:
    """{date field: the file's column} of a table's date columns."""
    aliases, dates = _fields(table)
    found = match_columns([str(h) for h in headers], aliases)
    return {f: found[f] for f in dates if f in found}


def _setting(store: Any, key: str) -> Any:
    try:
        return json.loads(store.get_setting(key) or "null") if store is not None else None
    except ValueError:
        return None


def kept(store: Any) -> dict[str, dict[str, bool]]:
    """{table: {field: True for day first}} the tables' loads showed (anything else saved left out)."""
    saved = _setting(store, KEPT)
    if not isinstance(saved, dict):
        return {}
    return {table: {f: o == DAY for f, o in fields.items() if o in (MONTH, DAY)}
            for table, fields in saved.items() if table in TABLES and isinstance(fields, dict)}  # fmt: skip


def _chosen(store: Any) -> dict[str, dict[str, str]]:
    """{table: {field: where}} of the orders kept that a person chose (``CHOSEN``; anything else saved left out)."""
    saved = _setting(store, CHOSEN)
    if not isinstance(saved, dict):
        return {}
    return {table: {f: w for f, w in fields.items() if w in WHERE} for table, fields in saved.items()
            if table in TABLES and isinstance(fields, dict)}  # fmt: skip


def choice(store: Any) -> bool | None:
    """The person's choice: True day first, False month first, None none."""
    saved = store.get_setting(CHOICE) if store is not None else ""
    return {MONTH: False, DAY: True}.get(saved or "")


def choose(store: Any, order: bool | None, forget: bool = False, by: str = "page") -> None:
    """Save the person's choice (None: none) and where it was made (``by``: "page" or "command"), read only where no
    earlier load of a table kept an order; ``forget`` (the page's Save) forgets the orders the earlier loads showed,
    so a file the kept order refuses loads by what it shows. ``jde import --dates`` never forgets them: a scheduled
    task's choice never overrules what a pull showed."""
    if forget:
        store.set_setting(KEPT, "{}")
        store.set_setting(CHOSEN, "{}")
    store.set_setting(CHOICE, ORDERS.get(order, "") if order is not None else "")
    store.set_setting(CHOICE_BY, by if order is not None else "")


@dataclass
class Dates:
    """How a table's date columns are read in one load: what its own dates showed (``told``), the order each is read
    in (``orders``), where that came from (``by``: "pull", "kept", "choice"; ``chosen``: where a choice was made,
    ``WHERE``), what to say, and why it is refused ("" when it is not)."""

    table: str
    columns: dict[str, str] = field(default_factory=dict)
    told: dict[str, bool | None] = field(default_factory=dict)
    orders: dict[str, bool | None] = field(default_factory=dict)
    by: dict[str, str] = field(default_factory=dict)
    chosen: str = ""
    said: list[str] = field(default_factory=list)
    refused: str = ""

    def given(self, name: str) -> bool | None:
        """The order of field ``name`` when the file's own dates do not tell it (kept or chosen); None otherwise."""
        return self.orders.get(name) if self.by.get(name) in ("kept", "choice") else None

    @property
    def normal(self) -> dict[str, bool]:
        """{column: True for day first} of the columns whose order is known, their cells read so before a reader sees
        them; none of the G/L lines' (their order is given to the journal's reader: ``given``)."""
        if self.table == "gl_lines":
            return {}
        return {self.columns[f]: o for f, o in self.orders.items() if o is not None}


class Seen:
    """What a table's date columns show, its rows given one at a time (``add``), decided once all are seen
    (``decide``): so a pass that reads every row for something else (``jde import``'s first pass) tells it too."""

    def __init__(self, table: str, headers: Sequence[str]) -> None:
        self.table = table
        self.columns = date_columns(table, headers) if table in TABLES else {}
        self.where = {f: list(headers).index(c) for f, c in self.columns.items()}
        self.shown: dict[str, set[bool]] = {f: set() for f in self.columns}
        self.example: dict[tuple[str, bool], str] = {}
        self.two_ways: dict[str, str] = {}

    def add(self, row: Sequence[Any]) -> None:
        for f, at in self.where.items():
            text = date_part(row[at] if at < len(row) else "")
            if (order := date_told(text)) is not None:
                self.shown[f].add(order)
                self.example.setdefault((f, order), text)
            elif f not in self.two_ways and reads_two_ways(text):
                self.two_ways[f] = text

    def decide(self, store: Any, given: bool | None = None, yes: bool = False) -> Dates:
        """``look``'s ``Dates`` of the rows seen."""
        columns, example = self.columns, self.example
        dates = Dates(self.table, columns)
        if not columns:
            return dates
        table = self.table
        dates.told = column_orders(self.shown)
        before, chosen = kept(store).get(table, {}), given if given is not None else choice(store)
        marks = _chosen(store).get(table, {})  # (the orders kept that a choice gave)
        saved_by = (store.get_setting(CHOICE_BY) if store is not None else "") or "chosen"
        dates.chosen = "command" if given is not None else saved_by if saved_by in WHERE else "chosen"
        for f, order in dates.told.items():
            if order is not None and f in before and before[f] != order and not yes:
                text = example.get((f, order)) or next(iter(example.values()), "")
                dates.refused = (f"The dates of {columns[f]} in this pull show {ORDERS[order]} ({text}), but the "
                                 f"earlier loads of {TABLES[table]} read them {ORDERS[before[f]]}: a file from "
                                 "another tool, or a mistake. Nothing of it was loaded.")  # fmt: skip
                return dates
            dates.orders[f], dates.by[f] = ((order, "pull") if order is not None else (before[f], "kept")
                                            if f in before else (chosen, "choice") if chosen is not None
                                            else (None, ""))  # fmt: skip
        unread = {f: text for f, text in self.two_ways.items() if dates.by[f] != "pull"}
        if unread:
            f, text = next(iter(unread.items()))
            order, by = dates.orders[f], dates.by[f]
            why = (WHERE.get(marks.get(f, ""), "as this table's earlier pulls showed") if by == "kept"
                   else WHERE[dates.chosen] if by == "choice" else "")  # fmt: skip
            if order is not None:
                dates.said.append(f"Dates that read two ways ({text}) read {ORDERS[order]}, {why}.")
            elif table not in SAID_BY_ITS_LOAD:
                dates.said.append(f"Dates that read two ways ({text}) were {AS_BEFORE.get(table, 'read as before')}: "
                                  "no date of this pull tells the order, no earlier pull of this table showed it, "
                                  "and none is chosen (the Dates setting on the JD Edwards files page, or jde import "
                                  "--dates).")  # fmt: skip
        return dates


def look(store: Any, table: str, headers: Sequence[str], rows: Iterable[Sequence[Any]], given: bool | None = None,
         yes: bool = False) -> Dates:  # fmt: skip
    """How ``table``'s date columns are read (``Dates``), of its rows (each in ``headers``' order, read once):
    ``given``, the order the person gives now (``jde import --dates``), else the saved choice; ``yes``: a pull that
    shows the other order than the one kept is loaded all the same."""
    seen = Seen(table, headers)
    if seen.columns:
        for row in rows:
            seen.add(row)
    return seen.decide(store, given, yes)


def look_frame(store: Any, table: str, df: Any, given: bool | None = None, yes: bool = False) -> Dates:
    """``look`` of a sheet read whole (a pandas DataFrame of text cells)."""
    return look(store, table, [str(c) for c in df.columns], df.itertuples(index=False, name=None), given, yes)


def look_records(store: Any, table: str, records: list[dict[str, Any]], given: bool | None = None) -> Dates:
    """``look`` of a sheet's rows as records ({column: cell})."""
    headers = list(records[0]) if records else []
    return look(store, table, headers, ([r.get(h) for h in headers] for r in records), given)


def look_csv(store: Any, table: str, data: bytes, given: bool | None = None) -> Dates:
    """``look`` of a CSV file's rows, read as the journal's reader reads them, its column names on its first row or,
    for the G/L lines, on the row that reader finds them (``journal.flat_header``); none found: nothing to read."""
    from ..erp import journal

    try:
        rows = journal._rows(data)  # (as the journal's reader reads it: UTF-8, cp1252 or UTF-16, its separator)
    except ValueError:
        return Dates(table)
    at = journal.flat_header(rows)[1] if table == "gl_lines" else 0 if rows else None
    if at is None:
        return Dates(table)
    return look(store, table, rows[at], rows[at + 1 :], given)


def normal_cell(value: Any, day_first: bool) -> Any:
    """A date cell as YYYY-MM-DD when it reads one way by ``day_first`` (``statements.read_date``), else as it is."""
    text = "" if value is None else str(value).strip()
    read = read_date(text, day_first) if text else ""
    return read if ISO_DAY.fullmatch(read) else value


def normal_row(row: list[Any], at: dict[int, bool]) -> list[Any]:
    """A row with its date cells at ``at`` ({index: True for day first}) as ``normal_cell`` reads them."""
    if not at:
        return row
    row = list(row)
    for n, day_first in at.items():
        if n < len(row):
            row[n] = normal_cell(row[n], day_first)
    return row


def normal_frame(df: Any, dates: Dates | None) -> Any:
    """A sheet (DataFrame) with its date columns whose order is known as ``normal_cell`` reads them."""
    if dates is None or not (normal := {c: o for c, o in dates.normal.items() if c in df.columns}):
        return df
    df = df.copy()
    for column, day_first in normal.items():
        df[column] = [normal_cell(v, day_first) for v in df[column]]
    return df


def normal_records(records: list[dict[str, Any]], dates: Dates | None) -> list[dict[str, Any]]:
    """Records ({column: cell}) with their date cells whose order is known as ``normal_cell`` reads them."""
    if dates is None or not (normal := dates.normal):
        return records
    return [{c: normal_cell(v, normal[c]) if c in normal else v for c, v in r.items()} for r in records]


def keep(store: Any, dates: Dates) -> None:
    """Keep, once a table is loaded, the order each of its date columns showed or was read in by the person's choice,
    so a later pull that cannot tell reads it so."""
    new = {f: o for f, o in dates.orders.items() if o is not None and dates.by.get(f) in ("pull", "choice")}
    if not new or store is None:
        return
    saved = _setting(store, KEPT)
    saved = saved if isinstance(saved, dict) else {}
    table = saved.get(dates.table) if isinstance(saved.get(dates.table), dict) else {}
    table.update({f: ORDERS[o] for f, o in new.items()})
    saved[dates.table] = table
    store.set_setting(KEPT, json.dumps(saved, sort_keys=True))
    marks = _chosen(store)  # (where each came from: a choice, or a pull that showed it; saved only when one is chosen)
    mine = dict(marks.get(dates.table, {}))
    for f in new:
        if dates.by[f] == "choice":
            mine[f] = dates.chosen
        else:
            mine.pop(f, None)
    if mine != marks.get(dates.table, {}):
        marks = {**marks, dates.table: mine} if mine else {t: m for t, m in marks.items() if t != dates.table}
        store.set_setting(CHOSEN, json.dumps(marks, sort_keys=True))


def kept_said(store: Any) -> list[str]:
    """What the JD Edwards files page says of the orders kept, a line a table ([] when none)."""
    return [f"{TABLES[t][0].upper()}{TABLES[t][1:]}: {', '.join(sorted({ORDERS[o] for o in fields.values()}))}"
            for t, fields in kept(store).items() if fields]  # fmt: skip
