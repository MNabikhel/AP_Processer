"""JD Edwards' exports loaded into the store: the loaders the JD Edwards files page's cards, its workbook's "Load all"
and Exports' voucher list call, in one place so that the command line's ``jde import`` (``ops/jde_import``) loads a
file exactly as a page does.

* the supplier master (``load_supplier_master``, with the vendor information it carries: D-266), the open purchase
  order lines of one sheet or several as one load (``load_orders``), the payment terms, tax areas and companies
  (``load_table``, replacing those loaded, or merged into them by their table's key: J-95), the G/L lines of a
  workbook's sheet as the journal's CSV (``gl_lines_csv``);
* JD Edwards' voucher list (``jde_vouchers``, ``named_vouchers``, ``load_vouchers``: added to the register, or
  replacing it; ``merge_vouchers``: merged into it a part at a time);
* the receipts (``coding/receipts.load_receivers``, kept by F43121's key);
* the AAIs (``erp/jde_aai``) and the fiscal date patterns (``coding/companies``), by ``load_table``: kept whole,
  nothing set from them until a person clicks an offer;
* the master workbook (D-266): each sheet told by its column names and counted (``survey``), read (``_frame``) and
  loaded by its card's loader (``_load_sheet``), in ``ORDER``.

Nothing here reads a request: each takes the store and what was read, and says what it did, a line each.
"""

from __future__ import annotations

import functools
import itertools
import json
import sqlite3
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

from ap_coder.coding import companies, receipts, vendor_info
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
from ap_coder.core import chart, chart_file, import_lock, ui
from ap_coder.core.headers import match_columns
from ap_coder.core.keys import order_key_of
from ap_coder.core.store import Store, dialect
from ap_coder.core.store.purchasing import UnnumberedRefresh
from ap_coder.core.store.vendor_master import JDE_FILES
from ap_coder.erp import import_specs, jde_aai, jde_raw, jde_settings, jde_tax_areas, journal, registers
from ap_coder.erp.import_specs import SPECS
from ap_coder.ops import chart_cmd, jde_dates, journal_cmd
from ap_coder.web import files
from ap_coder.web.files import NO_ROWS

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
    "receivers": ("Receipts (receivers)", ("receivers",)),
    "aai": ("AAIs", ("aai",)),
    "fiscal": ("Fiscal date patterns", ("fiscal",)),
}


TABLE_EVENT = "jde_table_loaded"  # the payment terms or the tax areas loaded: {"table", "rows"}
BANKS_NOT_READ = "Not read: the column"  # (a supplier list's bank columns, said once a load: B-3429)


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


def banks_said(columns: Iterable[Any]) -> list[str]:
    """What a supplier list's load says of its bank columns, never taken (D-353): a line, or none without them; a dry
    run of ``jde import`` says the same of the same columns."""
    if not (banks := [str(c) for c in columns if import_specs.bank_title(c)]):
        return []
    named = f"{', '.join(banks[:-1])} and {banks[-1]}" if len(banks) > 1 else banks[0]
    return [f"{BANKS_NOT_READ}{'s' if len(banks) > 1 else ''} {named} (bank accounts): AP Coder loads no supplier bank "
            "accounts from a file."]  # fmt: skip


def suppliers_left_said(no_name: int, types: dict[str, int]) -> list[str]:
    """What a supplier master's load says of its rows left out: ``no_name`` rows with no supplier name (B-3490), and
    ``types`` ({search type: rows}) of the search types never taken (D-349)."""
    said = [f"Left out: {ui.plural(no_name, 'row')} with no supplier name."] if no_name else []
    if people := types.get("E"):  # (D-349)
        said.append(f"Left out: {ui.plural(people, 'row')} of search type E (employees): AP Coder takes no employees.")
    for kind, count in types.items():
        if kind != "E":
            said.append(f"Left out: {ui.plural(count, 'row')} of search type {kind}, never taken.")
    return said


@import_lock.loading
def load_supplier_master(store: Store, df: Any, actor: str | None = None,
                         counted: dict[str, Any] | None = None) -> list[str]:  # fmt: skip
    """Load a supplier master sheet (``df``, every column it needs: the card's or the workbook's) by supplier number,
    and what it says, a line each. One that carries the vendor information too (the build sheet's suppliers report,
    D-266) is loaded as both, in one go: each supplier's hold, and its tax ID, currency, terms and address.
    ``counted``: given, its rows ``kept``, and those left out with no supplier name (``no_name``) and by search type
    (``types``), for ``jde import`` to count and say once for a pull's chunks (B-3490)."""
    records, columns = df.to_dict("records"), master_columns(list(df.columns))
    never = store.never_search_types()
    rows, left_types = master_rows(records, columns, never), left_out_types(records, columns, never)
    no_name = len(records) - len(rows) - sum(left_types.values())
    if counted is not None:
        counted |= {"kept": len(rows), "no_name": no_name, "types": left_types}
    found, info = _info_of_master(df, never)
    if info and "tax_id" in info[0]:
        result = store.import_vendor_info(vendor_info.with_master(rows, info), info, actor=actor)
        said = [f"Suppliers: {result['added']:,} added, {result['updated']:,} updated, each with its payment hold. "
                f"Tax IDs kept for {sum(1 for row in info if row['tax_id']):,} of them, with their currencies, terms "
                "and addresses."]  # fmt: skip
    elif info:  # (a lean report: what it has no column for is kept as the other supplier export gave it, B-3081)
        result = store.import_vendor_info(vendor_info.with_master(rows, info), info, actor=actor)
        gave = [words for field, words in (("terms", "payment terms"), ("currency", "currency"),
                                           ("address1", "address"), ("postal_code", "postal code"),
                                           ("email", "e-mail"), ("state", "province or state"), ("country", "country"),
                                           ("tax_area", "tax area"), ("gl_class", "G/L offset class"),
                                           ("pay_instrument", "payment instrument")) if field in found]  # fmt: skip
        said = [f"Suppliers: {result['added']:,} added, {result['updated']:,} updated, each with its payment hold and "
                f"its {' and '.join([', '.join(gave[:-1]), gave[-1]] if len(gave) > 1 else gave)}; what the file has "
                "no column for is kept as the other supplier export gave it."]  # fmt: skip
    else:
        result = store.import_vendor_master(rows, actor=actor, by_erp_id=True, where=JDE_FILES)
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
    said += banks_said(df.columns)
    said += suppliers_left_said(no_name, left_types)
    return said + _duplicates_said(result)


def _order_rows(store: Store, df: Any, closed: bool = False) -> tuple[list[dict[str, Any]], int]:
    """The open purchase order lines of a sheet (``po.rows_from_records``), each PO's closed lines left out
    (``po.open_lines``; ``closed``: kept, for a refresh to close them, B-3279), and how many rows had no PO number or
    description. An order in a foreign currency is read in
    it when the sheet has its foreign columns: a row with no base currency (a query of F4311 has none) takes its order
    company's (report 9, else Settings, JD Edwards E1: PO-LIN-30)."""
    return order_rows(store, df.to_dict("records"), po_mod.map_columns([str(c) for c in df.columns]), closed)


def order_rows(store: Store, records: list[dict[str, Any]], columns: dict[str, str], closed: bool = False,
               raw: dict[str, bool] | None = None) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
    """``_order_rows`` of a sheet's records ({column: cell}) and its columns (``po.map_columns``); ``raw``: how its
    line numbers are written, told of the whole pull (``po.rows_from_records``)."""
    statuses = jde_settings.po_statuses(jde_settings.load(store))  # (a company's own closing statuses: PO-LIN-27)
    rows, skipped = po_mod.rows_from_records(records, columns, jde_settings.currencies_of(store), statuses, pull=True,
                                             raw=raw)  # fmt: skip
    return rows if closed else po_mod.open_lines(rows), skipped


def order_line_key(row: dict[str, Any], count: int) -> tuple[str, ...]:
    """A PO line's place among the lines loaded (``load_orders``): its order, suffix and line number, or ``count``
    (how many lines are kept before it) for one without a line number."""
    return (row["order_company"], row["order_type"], row["po_number"], row["order_suffix"], row["erp_line"] or
            str(row["line_number"] or count))  # fmt: skip


def orders_closing(store: Store, frames: list[Any]) -> tuple[int, int]:
    """(how many open orders of their companies and order types the open PO lines of ``frames`` would close loaded as
    the whole pull, how many orders they list): what ``jde import``, Load all and card 6 say before closing (B-3236)."""
    rows = [row for df in frames for row in _order_rows(store, df)[0]]
    return store.open_orders_missing(rows), len({order_key_of(row) for row in rows} - {""})


def closes_too_many(closed: int, listed: int) -> bool:
    """Whether a whole pull of open PO lines would close more open orders than it lists, so a part of it may be
    missing: closed only when a person says to close them all the same (``--yes``, a tick box; B-3194, B-3236)."""
    return closed > listed


@import_lock.loading
def load_orders(store: Store, frames: list[Any], close_missing: bool = False, actor: str | None = None,
                merge: bool = False, results: list[dict[str, Any]] | None = None) -> list[str]:  # fmt: skip
    """Load the open purchase order lines of one sheet or several (split by company or year, D-266) as one file: an
    order in them replaces its lines, a line given twice counts once (a line: its order suffix and line number, a change
    order's line 1.000 another than its order's own). ``close_missing``: they are the whole pull (card 6's tick box,
    Load all's every sheet), so an open order of their companies and order types that they don't have is closed.
    ``merge``: a refresh of only the lines changed since (J-71, ``jde import``'s default mode): each line merged into
    its order kept by its own key, the others kept, a line it marks closed or cancelled closed (B-3279). ``results``:
    given, the store's result is added to it (``Store.import_purchase_orders``), with ``rows_skipped``: the rows
    left out. ``ValueError`` when no line can be read."""
    rows: dict[tuple[str, ...], dict[str, Any]] = {}
    skipped = 0
    amounts, unread = jde_raw.Amounts.of(jde_raw.ORDERS, jde_settings.currencies_of(store)), []
    for df in frames:
        columns = po_mod.map_columns([str(c) for c in df.columns])
        amounts.add_all(df.to_dict("records"), columns)
        unread += po_mod.retainage_unread(df.to_dict("records"), columns)
        read, left = _order_rows(store, df, closed=merge)
        skipped += left
        for row in read:
            rows[order_line_key(row, len(rows))] = row
    if not rows:
        raise ValueError(NO_ORDER_LINE.format(skipped=ui.plural(skipped, "row")))
    # (the whole pull: an order of the companies and order types loaded that the file no longer has is closed, as it
    # closed in JD Edwards and aged out of report 6, gate PO-LIN-27; a part of a pull closes none, D-344)
    try:
        result = store.import_purchase_orders(list(rows.values()), actor=actor, close_missing=close_missing,
                                              merge=merge)  # fmt: skip
    except UnnumberedRefresh as exc:  # (the card's lines changed since: refused in the page's words, B-3519)
        raise ValueError(unnumbered_refused(exc.orders, exc.lines, UNNUMBERED_PAGE)) from exc
    if results is not None:
        results.append({**result, "rows_skipped": skipped})
    return orders_said(result, len(rows), skipped, merge, [*po_mod.lines_said(rows.values()), *amounts.said(),
                                                           *unread])  # fmt: skip


NO_ORDER_LINE = ("No row has a PO number and a description ({skipped} skipped): nothing was loaded, the purchase "
                 "orders are as they were.")  # fmt: skip


# (a line kept with no JD Edwards line number, F4311's key, J-29: an order a refresh gives keeps only its own such
# lines, B-3508)
UNNUMBERED_TAKEN = (
    "Lines with no JD Edwards line number can't be merged by line: an order the file gives keeps the file's own such "
    "lines, those kept before taken out, so a file holding only some of an order's lines without a line number leaves "
    "it without the others. A pull without line numbers can be loaded whole (jde import: --mode replace; on the "
    "page: as the whole pull), not refreshed line by line."
)
# (the same said by Load all of a pull's CSV files on the page, in the page's words: ``jde_workbook._page_words``)
UNNUMBERED_TAKEN_PAGE = UNNUMBERED_TAKEN.replace(
    "(jde import: --mode replace; on the page: as the whole pull)",
    "(one file on card 6 as The whole pull, or several as the sheets of one workbook by Load all)",
)


# (a row of a set-up table merged by key that JD Edwards no longer has, by ``jde import``; on the page, by Load all of
# a pull's CSV files, the cards and Load all of a workbook take a file as the whole table: ``jde_workbook._page_words``)
MERGED_KEPT = "stays until the whole report is loaded with --mode replace."
MERGED_KEPT_PAGE = ("stays until the whole report is loaded on its own card, or by Load all of a workbook, which take "
                    "a file as the whole table.")  # fmt: skip


# (lines with no JD Edwards line number given for orders kept with numbered lines they may be: refused whole, nothing
# written, as they would be kept beside them, B-3519)
UNNUMBERED_REFUSED = (
    "Open PO lines with no JD Edwards line number were given for {orders} kept with line numbers ({named}): such lines "
    "can't be merged by line, so the {lines} kept that they may be would stay beside them, kept twice. Nothing of the "
    "open PO lines was loaded. {then}"
)
UNNUMBERED_COMMAND = (
    "Put the Line Number column back in the report and pull it again, or load the whole pull with --mode replace, "
    "which makes each order's lines the ones it lists (--yes doesn't load it: the lines would be kept twice)."
)
UNNUMBERED_PAGE = (
    "Put the Line Number column back in the report and pull it again, or load this file as the whole pull, which "
    "makes each order's lines the ones it lists."
)
UNNUMBERED_NAMED = 3  # the orders named of those a refusal counts


def unnumbered_refused(orders: list[str], lines: int, then: str) -> str:
    """Why a refresh of open PO lines is refused (``UnnumberedRefresh``): ``orders``, ``lines``, and what to do
    (``then``: ``UNNUMBERED_COMMAND`` or ``UNNUMBERED_PAGE``)."""
    named = ", ".join(orders[:UNNUMBERED_NAMED]) + (
        f" and {len(orders) - UNNUMBERED_NAMED} more" if len(orders) > UNNUMBERED_NAMED else "")  # fmt: skip
    return UNNUMBERED_REFUSED.format(orders=ui.plural(len(orders), "order"), named=named,
                                     lines=ui.plural(lines, "line"), then=then)  # fmt: skip


def orders_said(result: dict[str, Any], lines: int, skipped: int, merge: bool, more: list[str]) -> list[str]:
    """What a load of open PO lines says (``load_orders``): of ``result`` (``Store.import_purchase_orders``'s), its
    ``lines`` loaded and ``skipped`` rows, merged or not, then ``more``."""
    if merge:  # (what the refresh changed of the orders kept, said every time: B-3257's way)
        moved, headers = result["lines_merged"], result.get("headers", 0)
        lined = result["changed"] - headers  # (the orders whose lines changed; the others, their header alone)
        taken = moved.get("unnumbered", 0)
        changes = "; ".join(
            ([f"{moved['added']} added, {moved['changed']} changed, {moved['closed']} closed, "
              + (f"{taken} with no JD Edwards line number taken out, " if taken else "")
              + f"of {ui.plural(lined, 'order')} kept"] if lined else [])
            + ([f"the header alone of {ui.plural(headers, 'order')} kept changed (its hold code, retainage flag or "
                "supplier)"] if headers else [])) or "none of the lines kept changed"  # fmt: skip
        said = (f"Open purchase order lines: {ui.plural(lines, 'line')} of "
                f"{ui.plural(result['orders'], 'order')} merged by line into the orders kept ({changes}; "
                f"{ui.plural(result['added'], 'order')} new)")  # fmt: skip
        return [said + (f", {ui.plural(skipped, 'row')} skipped (no PO number or description, or a text line)." if
                        skipped else "."), *([UNNUMBERED_TAKEN] if taken else []), *more]  # fmt: skip
    said = (
        f"Open purchase orders: {result['added']} added, {result['updated']} updated "
        f"({ui.plural(result['orders'], 'order')} with {ui.plural(result['lines'], 'line')})"
        + (f"; {ui.plural(result['closed'], 'order')} no longer in the file closed" if result.get("closed") else "")
    )
    return [said + (f", {ui.plural(skipped, 'row')} skipped (no PO number or description, or a text line)." if skipped
                    else "."), *more]  # fmt: skip


def _table_of(card: str, df: Any) -> tuple[dict[str, dict[str, Any]], int]:
    records = df.to_dict("records")
    headers = [str(c) for c in df.columns]
    if card == "terms":
        return jde_table(records, match_columns(headers, JDE_TERMS_ALIASES))
    if card == "companies":
        return companies.company_table(records, match_columns(headers, companies.COMPANY_ALIASES))
    if card == "aai":
        return jde_aai.aai_table(records, match_columns(headers, jde_aai.AAI_ALIASES))
    if card == "fiscal":
        return companies.fiscal_table(records, match_columns(headers, companies.FISCAL_ALIASES))
    return jde_settings.tax_area_table(records, match_columns(headers, jde_settings.TAX_AREA_ALIASES))


def areas_unread(df: Any) -> list[str]:
    """What the tax areas' sheet says of rates written without their decimal point (``tax_area_rates_said``, J-67)
    and of a date column whose rows were left out (``tax_area_dates_said``, B-3184)."""
    columns = match_columns([str(c) for c in df.columns], jde_settings.TAX_AREA_ALIASES)
    records = df.to_dict("records")
    return jde_settings.tax_area_rates_said(records, columns) + jde_settings.tax_area_dates_said(records, columns)


TABLE_WHAT = {"terms": "terms code", "areas": "tax area", "companies": "company", "aai": "AAI", "fiscal": "fiscal year"}


TABLE_MANY = {"companies": "companies"}


TABLE_SETTING = {"terms": JDE_TERMS_SETTING, "areas": jde_settings.TAX_AREAS_SETTING,
                 "companies": companies.COMPANIES_SETTING, "aai": jde_aai.AAI_SETTING,
                 "fiscal": companies.FISCAL_SETTING}  # fmt: skip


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


class TableShort(ValueError):
    """A load of one of ``TABLE_SETTING``'s tables that would replace what is kept by fewer than half as many rows
    (``pulled`` of ``kept``, ``what``: "3 tax areas"; ``company``: of that company's rows alone, a load by company): a
    part of the report, or only the rows changed since the last pull (J-95). Said plainly; each place that loads it
    adds how to go on."""

    def __init__(self, card: str, pulled: int, kept: int, company: str = "") -> None:
        self.pulled = ui.plural(pulled, TABLE_WHAT[card], TABLE_MANY.get(card, ""))
        self.kept = f"{kept:,}"
        of = f" of company {company}" if company else ""
        super().__init__(f"This file lists {self.pulled}{of}, fewer than half of the {self.kept} loaded now, and a "
                         "load takes their place: it may be a part of the report, or only the rows changed since the "
                         "last pull. Nothing was loaded.")  # fmt: skip


# The company of a row of the tables that hold one (J-95: F0010 is keyed by company, F0012 by item and company; the
# AAIs' company 00000 holds the defaults, a company like any other here); the other set-up tables have none
COMPANY_OF: dict[str, Any] = {
    "companies": lambda key, row: key,
    "aai": lambda key, row: str(row.get("company", "")) if isinstance(row, dict) else "",
}


def kept_table(store: Store, card: str) -> dict[str, Any]:
    """The table of ``card`` as loaded ({} when none is)."""
    try:
        table = json.loads(store.get_setting(TABLE_SETTING[card]) or "{}")
    except ValueError:
        return {}
    return table if isinstance(table, dict) else {}


def is_short(pulled: int, kept: int) -> bool:
    """Whether a table of ``pulled`` rows taking the place of ``kept`` looks cut short (the chart's guard: under
    half, D-272)."""
    return pulled * 2 < kept


def _by_company(card: str, kept: dict[str, Any], table: dict[str, Any],
                anyway: bool) -> tuple[dict[str, Any], int, int]:  # fmt: skip
    """(``table``, a whole pull of some companies' rows, in place of the kept rows of those companies alone, the rows of
    the other companies kept; how many kept rows stayed so, of how many companies). ``TableShort`` when it lists under
    half the rows kept of one of its companies (each against its own, as the chart's, B-3304), unless ``anyway``."""
    company = COMPANY_OF[card]
    pulled = Counter(company(key, row) for key, row in table.items())
    had = Counter(company(key, row) for key, row in kept.items())
    if not anyway and (short := next((co for co in sorted(pulled) if is_short(pulled[co], had[co])), None)):
        raise TableShort(card, pulled[short], had[short], short)
    stay = {key: row for key, row in kept.items() if company(key, row) not in pulled}
    return {**stay, **table}, len(stay), len({company(key, row) for key, row in stay.items()})


def table_short(store: Store, card: str, df: Any, by_company: bool = False) -> TableShort | None:
    """The refusal as short ``load_table`` gives ``df`` when it replaces the table loaded (``by_company``: as it does
    then), None when it gives none: a dry run's, nothing written."""
    table, _left = _table_of(card, df)
    kept = kept_table(store, card)
    try:
        if by_company and card in COMPANY_OF:
            _by_company(card, kept, table, False)
        elif is_short(len(table), len(kept)):
            return TableShort(card, len(table), len(kept))
    except TableShort as exc:
        return exc
    return None


def _merged(card: str, kept: dict[str, Any], table: dict[str, Any]) -> tuple[dict[str, Any], int, int]:
    """(``table``, a refresh, merged into ``kept`` by the table's own key (J-95): each of its rows takes the place of
    the kept row of its key, a new key is added, every other kept row stays; how many kept rows it changed, how many
    are new). A tax area by its rows' expiry dates (``jde_settings.merged_area``)."""
    out = dict(kept)
    changed = new = 0
    for key, row in table.items():
        if key not in kept:
            new += 1
        elif card == "areas" and isinstance(kept[key], dict):
            row = jde_settings.merged_area(kept[key], row)
        changed += key in kept and row != kept[key]
        out[key] = row
    return out, changed, new


@import_lock.loading
def load_table(store: Store, card: str, df: Any, actor: str | None = None, *, merge: bool = False,
               anyway: bool = False, by_company: bool = False,
               counted: dict[str, int] | None = None) -> list[str]:  # fmt: skip
    """Load JD Edwards' payment terms (``card`` "terms"), tax areas ("areas"), companies ("companies"), AAIs ("aai")
    or fiscal date patterns ("fiscal") of a sheet, replacing those loaded, and what that says. ``ValueError`` when no
    row can be read; ``TableShort`` when it would replace them by fewer than half as many, unless ``anyway``.
    ``merge``: a refresh (``jde import``'s default), merged into those loaded by the table's key, none removed.
    ``by_company`` (``jde import --by-company``): a table that holds a company (``COMPANY_OF``) replaces the rows of
    its companies alone, the others kept, each company refused as short against its own rows. ``counted``: given,
    its rows ``left`` out (``jde import``'s count of the rows loaded, B-3491)."""
    table, left = _table_of(card, df)
    if counted is not None:
        counted["left"] = left
    what = TABLE_WHAT[card]
    unread = companies.fiscal_unread(df.to_dict("records"), match_columns([str(c) for c in df.columns],
                                     companies.FISCAL_ALIASES)) if card == "fiscal" else ""  # fmt: skip
    if card == "areas":
        unread = " ".join(areas_unread(df))
    if not table:
        raise ValueError(f"No {what} of this file can be read: nothing was loaded." + (f" {unread}" if unread else ""))
    kept, pulled = kept_table(store, card), len(table)
    stayed = others = 0
    if merge:
        table, changed, new = _merged(card, kept, table)
    elif by_company and card in COMPANY_OF:
        named = sorted({COMPANY_OF[card](key, row) for key, row in table.items()})
        table, stayed, others = _by_company(card, kept, table, anyway)
    elif is_short(pulled, len(kept)) and not anyway:
        raise TableShort(card, pulled, len(kept))
    key = TABLE_SETTING[card]
    with store.transaction():  # (its rows and its event one write: a lock taken between them shows neither, B-3440)
        store.set_setting(key, json.dumps(table, sort_keys=True), actor=actor)
        store.log_event(TABLE_EVENT, actor=actor, detail={"table": SPECS[CARDS[card][1][0]].key, "rows": len(table)})
    why = {
        "companies": "no company or name, or JD Edwards' default company 00000",
        "aai": "no item or company",
        "fiscal": "no pattern or no day its year begins",
        "areas": "no tax area or no rate, or a date that does not read",
    }.get(card, f"no {what}, or no rate or days that read")
    out = f", {ui.plural(left, 'row')} left out ({why})." if left else "."
    said = [f"{CARDS[card][0]}: {ui.plural(len(table), what, TABLE_MANY.get(card, ''))} loaded{out}"]
    if stayed:  # (a replace by company: the rows of the companies the pull does not hold kept)
        listed = " and ".join([", ".join(named[:-1]), named[-1]] if len(named) > 1 else named)
        those = f"compan{'y' if len(named) == 1 else 'ies'} {listed}"
        verb = "stays as it was" if stayed == 1 else "stay as they were"
        rest = (f"the other {'company' if stayed == 1 else f'{stayed:,} companies'}, which this pull does not hold, "
                f"{verb}" if card == "companies" else f"the other {ui.plural(stayed, what)}, of "
                f"{ui.plural(others, 'company', 'companies')} this pull does not hold, {verb}")  # fmt: skip
        said = [f"{CARDS[card][0]}: {ui.plural(pulled, what, TABLE_MANY.get(card, ''))} loaded in place of those of "
                f"{those}{out[:-1]}; {rest}."]  # fmt: skip
    if merge and kept:  # (a refresh: said in the words of the chart's, B-3278)
        said = [f"{CARDS[card][0]}: {ui.plural(pulled, what, TABLE_MANY.get(card, ''))} read and merged into those "
                f"loaded: {changed:,} changed, {new:,} new, the other {len(table) - changed - new:,} as they were"
                f"{out} {'An' if what[0] in 'aeiouAEIOU' else 'A'} {what} JD Edwards no longer has "
                f"{MERGED_KEPT}"]  # fmt: skip
    if card == "companies":
        said += companies_said(table)
        if len(table) > 1:
            said.append("Each invoice is now told which company it is for; one nothing decides is held for a person "
                        "to pick.")  # fmt: skip
        if companies.fiscal_patterns(store):
            said.append(_periods_said(store))
    elif card == "aai":
        offered = jde_aai.offers(store)
        said.append(f"{ui.plural(len(offered), 'object')} offered on card 11 for the lines JD Edwards adds to a "
                    "voucher itself: nothing is set until you click one." if offered else
                    "No object to offer: each payable and tax object they give is saved already.")  # fmt: skip
        if (named := journal_cmd.aai_tax(store)) and journal_cmd.kept_without_tax(store):
            objects = f"{'object' if len(named) == 1 else 'objects'} {', '.join(named)}"
            said.append(journal_cmd.AAI_KEPT.format(objects=objects))
    elif card == "fiscal":
        said += [unread] if unread else []
        said.append(_periods_said(store))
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
        said += [unread] if unread else []
        said += jde_tax_areas.areas_compared(table, jde_settings.load(store)) or [
            "Every tax area Settings gives a province is one of JD Edwards', at the rate of its taxes."
        ]
    return said


def _periods_said(store: Store) -> str:
    """What the companies and the fiscal date patterns loaded offer: each company's open period (card 12)."""
    offered, why = companies.open_periods(store)
    if offered:
        return (f"{ui.plural(len(offered), 'company', 'companies')} offered an open period on card 12: nothing is set "
                "until you click one.")  # fmt: skip
    if not companies.companies(store):
        return ("Load the companies (card 9) with their A/P current period: each one's open period is then offered. "
                "Or pick one open period for every company on card 12.")  # fmt: skip
    return why or ("No open period to offer: no company's A/P current period is in these patterns, or each is set so "
                   "already.")  # fmt: skip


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


def jde_vouchers(store: Store, df: Any, told: Sequence[str] | None = None, merge: bool = False,
                 ) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:  # fmt: skip
    """JD Edwards' voucher list (Supplier Ledger Inquiry's grid, one row per pay item) read as it comes: (the
    register's vouchers, what was read), its suppliers named from the vendor master by their number; None when the
    file is any other list, whose columns are picked (B-2084). ``told``, ``merge``: ``named_vouchers``'."""
    columns = registers.voucher_columns(list(df.columns))
    if not columns:
        return None
    return named_vouchers(store, df.to_dict("records"), columns, told, merge)


def named_vouchers(store: Store, records: list[dict[str, Any]], columns: dict[str, str],
                   told: Sequence[str] | None = None,
                   merge: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:  # fmt: skip
    """The voucher list's pay items (``records``, in its ``columns``: ``registers.voucher_columns``) as the
    register's vouchers and what was read, their suppliers named from the vendor master by their number, each
    company's own currency JD Edwards' companies' (report 9, D-267). ``told``: ``registers.vouchers_from_pay_items``';
    ``merge``: each voucher the list gives some rows of is its rows kept with these in their place (a load that adds
    to what is kept: a pull of only the rows changed since, J-71), those kept read under the write lock, which a
    caller's ``Store.transaction()`` holds until it writes the vouchers (B-3351); without, each is the list's rows
    alone (a list the person says is whole, or one that replaces what is kept)."""
    names, home = _named(store)
    kept = functools.partial(store.erp_pay_items, lock=True) if merge else None  # (the caller's transaction: B-3351)
    return registers.vouchers_from_pay_items(records, columns, names, home, told, kept)


def _named(store: Store) -> tuple[dict[str, str], dict[str, str]]:
    """({a supplier's number: its name in the vendor master}, {a JD Edwards company: its own currency})."""
    names = {v["erp_id"]: v["display_name"] for v in store.master_vendors() if v.get("erp_id")}
    return names, {code: c.currency for code, c in companies.companies(store).items() if c.currency}


MERGED_AT_ONCE = 5_000  # the vouchers a merge reads, merges and writes under one hold of the write lock (B-3430)
# (the pause between two holds: another writer waiting polls the lock every 100 ms at most, SQLite's busy handler, so
# it gets in before the next hold rather than waiting through every part)
BETWEEN_HOLDS = 0.15


@import_lock.loading
def merge_vouchers(store: Store, records: list[dict[str, Any]], columns: dict[str, str], *,
                   told: Sequence[str] | None = None, actor: str | None = None,
                   at_once: int | None = None) -> tuple[str, int, dict[str, Any]]:  # fmt: skip
    """JD Edwards' voucher list merged into the vouchers kept (``named_vouchers`` with ``merge``, then
    ``load_vouchers``, neither replacing nor whole), ``at_once`` (``MERGED_AT_ONCE``) whole vouchers at a time: each
    part's rows kept read under the write lock, merged and written in one transaction (B-3351), so another writer (an
    approval) waits for one part, never the whole list (B-3430). Merging by key gives what it gives once, so a load
    stopped between parts and loaded again is one clean load; a part failing after others were written raises
    ``MergedInPart``, saying so (B-3450). (why nothing was loaded, "" when it was; how many
    vouchers an earlier list gave were taken off; what was read, as ``named_vouchers``' gives it, with ``changed`` and
    ``changed_whole``.)"""
    names, home = _named(store)
    at_once = at_once or MERGED_AT_ONCE
    listed = registers.read_pay_items(records, columns, home, told)
    keys, read = list(listed.vouchers), listed.read
    left, kept, changed, whole = 0, 0, [], []
    for start in range(0, len(keys), at_once):
        part = keys[start : start + at_once]
        if start:
            time.sleep(BETWEEN_HOLDS)
        voided = len(read["voided"])
        try:
            with store.transaction():
                stored = store.erp_pay_items(listed.keys(part), lock=True) if listed.keyed else None
                rows = listed.rows(part, names, stored)
                # (what was read so far, so a part with nothing to keep says it in full words: its refusal is not
                # this load's, which is said below once every part is merged)
                done = {**read, "complete": False, "covers": {}, "voided": read["voided"][voided:],
                        "kept_whole": [key for key, items in (stored or {}).items() if not items]}  # fmt: skip
                _refusal, gone = load_vouchers(store, rows, done, replace=False, whole=False, actor=actor)
        except Exception as exc:
            if not (kept or left):  # (nothing written before it: the error says it all)
                raise
            raise MergedInPart(start, len(keys), exc) from exc
        kept, left = kept + len(rows), left + gone
        changed, whole = changed + done["changed"], whole + done["changed_whole"]
    read = listed.finished()
    read["changed"], read["changed_whole"] = changed, whole
    if not kept and not left and not read.get("whole_left"):  # (no part had a voucher to keep, take off or leave as
        # kept: nothing was written)
        return NOTHING_KEPT.format(said=registers.vouchers_said(read)), 0, read
    return "", left, read


NOTHING_KEPT = "No voucher of this list can be kept: nothing was loaded, the list is as it was. {said}"
PARTLY_MERGED = (
    "This list was loaded only in part: {why}. Its first {done} of {total} vouchers are merged and kept; the rest are "
    "not loaded yet. Load the same file again to finish: each voucher is matched by its company, type and number, "
    "so the ones already merged are not changed twice."
)
BUSY_PART = "the database was busy with another change for longer than AP Coder waits"
FAILED_PART = "an error stopped it (the details are in the dashboard's error log)"


class MergedInPart(Exception):
    """A merge by parts (``merge_vouchers``) that failed after writing some: ``str()`` says what is kept and that the
    same file loaded again finishes it; ``__cause__``: the error."""

    def __init__(self, done: int, total: int, cause: Exception) -> None:
        why = BUSY_PART if dialect.busy(cause) else FAILED_PART
        super().__init__(PARTLY_MERGED.format(why=why, done=f"{done:,}", total=f"{total:,}"))


CUT_SHORT_REPLACE = (
    "Not loaded with Replace: this list's totals row is missing or is not the sum of its rows, so the file may be cut "
    "short, and Replace would take off the list every voucher it does not show. Export the whole list again (its "
    "totals row last), or load it without Replace. The list is as it was."
)


@import_lock.loading
def load_vouchers(store: Store, rows: list[dict[str, Any]], read: dict[str, Any], *, replace: bool,
                  whole: bool, actor: str | None = None) -> tuple[str, int]:  # fmt: skip
    """JD Edwards' voucher list into the register, as Exports and JD Edwards files' card 5 both load it (B-2435):
    its vouchers added (``replace``: the register is these and nothing else, refused for a list that may be cut
    short, B-2434), and out of it the vouchers the list shows at 0.00 (voided in JD Edwards since an earlier list
    gave them) and, when the list is whole and the person says the grid was not filtered (``whole``), the vouchers
    of the period it covers that it no longer shows (B-2164). (why nothing was loaded, "" when it was; how many
    vouchers an earlier list gave were taken off.) The keys of the vouchers kept before whose gross it changed go in
    ``read``'s ``changed`` (``changed_said``), and those of them kept whole before, without their pay items (the JD
    Edwards sync's: ``kept_whole``), in its ``changed_whole`` too (B-3416)."""
    if replace and not read["complete"]:
        return CUT_SHORT_REPLACE, 0
    covers = read["covers"] if whole and read["complete"] else {}
    read["changed"] = []
    if rows:
        store.import_erp_vouchers(rows, replace_all=replace, actor=actor, changed=read["changed"])
    whole_before = set(read.get("kept_whole", ()))
    read["changed_whole"] = [key for key in read["changed"] if key in whole_before]
    left = store.erp_vouchers_left(read["voided"], covers, [row["key"] for row in rows])
    if not rows and not left:  # "Replace" would empty the list the duplicate checks look in (B-1405)
        return NOTHING_KEPT.format(said=registers.vouchers_said(read)), 0
    return "", left


CHANGED_SHOWN = 10  # the vouchers or documents a load names of those whose kept gross or lines it changed


def changed_said(keys: Sequence[str], whole: Sequence[str] = (), left: Sequence[str] = ()) -> str:
    """What a load says of the vouchers kept before whose gross it changed (``load_vouchers``' ``changed``), the first
    few by their document number; "" for none: a change to what was kept is seen the day it happens. ``whole``: those
    of them kept whole before, with no pay items (``changed_whole``), whose gross is now only the pay items this list
    gives until a whole list (B-3416). ``left``: those kept whole before that this list shows only voided or adding
    up to nothing (``vouchers_from_pay_items``' ``whole_left``), left as they were kept."""
    said = ""
    if keys:
        shown = ", ".join(document(key) for key in keys[:CHANGED_SHOWN])
        more = f" and {len(keys) - CHANGED_SHOWN:,} more" if len(keys) > CHANGED_SHOWN else ""
        its = "its" if len(keys) == 1 else "their"
        said = f"{ui.plural(len(keys), 'voucher')} kept before changed {its} gross: {shown}{more}."
    if whole:
        one = len(whole) == 1
        its, it = ("its", "it") if one else ("their", "they")
        said += (f" {ui.plural(len(whole), 'voucher')} kept whole before, with no pay items (by the JD Edwards sync "
                 f"or a list without the pay item extension), {'takes' if one else 'take'} {its} gross from this "
                 f"list's pay items alone: if the list holds only the rows changed since, {it} may be short of other "
                 "pay items until a whole voucher list is loaded. An invoice keyed again is still found by its "
                 "supplier and number.")  # fmt: skip
    if left:
        one = len(left) == 1
        shown = ", ".join(document(key) for key in left[:CHANGED_SHOWN])
        more = f" and {len(left) - CHANGED_SHOWN:,} more" if len(left) > CHANGED_SHOWN else ""
        said += (f" {ui.plural(len(left), 'voucher')} kept whole before, with no pay items (by the JD Edwards sync "
                 f"or a list without the pay item extension), {'is' if one else 'are'} shown by this list only "
                 f"voided or adding up to nothing: left as kept, not taken off (the list may hold only the pay items "
                 f"changed since), until the JD Edwards sync reads it again or a whole voucher list is loaded with "
                 f"Replace: {shown}{more}.")  # fmt: skip
    return said.strip()


def document(key: str) -> str:
    """A voucher's document number, of its key (company-type-document)."""
    return key.split("-", 2)[-1]


# The order the reports are loaded in: the companies (their names are never read as a supplier, D-267), the chart and
# the business units (the rest is checked against them), the payment terms and tax areas (the suppliers' terms read
# with them), the suppliers, then the rest, the receipts after the orders they are of; the fiscal date patterns and the
# AAIs with the companies.
ORDER = ("companies", "fiscal", "aai", "chart", "units", "payment_terms", "tax_areas", "supplier_master", "vendor_info",
         "vouchers", "gl_lines", "purchase_orders", "receivers")  # fmt: skip


# The column of each report a row's company is in.
COMPANY = {"units": "company", "vouchers": "company", "gl_lines": "company", "purchase_orders": "order_company",
           "chart": "company", "receivers": "order_company", "aai": "company"}  # fmt: skip


def _cells(row: Any) -> list[str]:
    return ["" if cell is None else str(cell).strip() for cell in row]


def survey(content: bytes, name: str) -> dict[str, Any]:
    """Each sheet of the workbook: its title, the report it is (``import_specs.workbook_report``; None: none), the
    row its column names are on (``at``), its column names, how many rows it has under them with a cell filled
    (``rows``) and of each company (``companies``). The rows are counted in the sheets' XML, of each row the company
    column alone read (``chart_file.sheet_survey``: a 50 MB workbook in seconds, D-271); a sheet of JD Edwards' bank
    accounts (``import_specs.bank_header``) is ``bank``, nothing of it counted. ``ChartError`` for a workbook that
    cannot be read."""
    sheets: dict[str, dict[str, Any]] = {}

    def pick(title: str, head: list[list[str]]) -> tuple[int, int | None] | None:
        key, at = None, 0
        titles = [id(row) for row in files.title_rows(head)]  # (never a row of data under them, as the pages: B-3468)
        for n, row in enumerate(head):  # (the first row of titles: a report's, or bank accounts')
            if id(row) in titles and import_specs.bank_header(row):  # (F0030: never loaded nor counted, D-353)
                sheets[title] = {"title": title, "key": None, "at": n, "headers": [], "rows": 0, "companies": {},
                                 "bank": True}  # fmt: skip
                return None
            if key := import_specs.workbook_report(row, head[n + 1 :]):
                at = n
                break
        sheets[title] = {"title": title, "key": key, "at": at, "headers": head[at] if key else [], "rows": 0,
                         "companies": {}}  # fmt: skip
        if not key:
            return None
        spec = SPECS.get(key)
        found = import_specs.check(spec, head[at]).found if spec else {}
        return at + 1, head[at].index(found[COMPANY[key]]) if COMPANY.get(key) in found else None

    for title, rows, companies in chart_file.sheet_survey(content, pick, name):  # noqa: F402
        sheets[title].update(rows=rows, companies=companies)
    return {"name": name, "sheets": list(sheets.values())}


def _frame(content: bytes, name: str, sheet: dict[str, Any]) -> Any:
    """A sheet as text cells from its column names on, as a card reads a sheet (``files.rows_frame``)."""
    rows = chart_file.read_rows(content, name, sheet["title"])
    return files.rows_frame(
        [[files._cell(value) for value in row] for row in itertools.islice(rows, sheet["at"], None)]
    )


def dated(store: Store, key: str, df: Any, dates: jde_dates.Dates | None = None) -> tuple[Any, jde_dates.Dates]:
    """(a sheet of report ``key`` with its dates read in its table's order, how they were read: ``dates`` when
    ``jde import`` decided it for a whole pull, else ``jde_dates.look``'s of the sheet); ``ValueError`` when its dates
    show the other order than the table's earlier loads, nothing loaded."""
    found = dates or jde_dates.look_frame(store, key, df)
    if found.refused:
        raise ValueError(found.refused + jde_dates.PAGE_ANYWAY)
    return jde_dates.normal_frame(df, found), found


def previewed(store: Store, df: Any, anyway: str = jde_dates.PAGE_ANYWAY) -> tuple[Any, list[str]]:
    """(a voucher list's sheet with its dates read as its load reads them, what to say of how: ``dated``'s, or why
    the load would refuse it, its dates as they are) for a page's preview, nothing kept."""
    found = jde_dates.look_frame(store, "vouchers", df)
    if found.refused:
        return df, [found.refused + anyway]
    return jde_dates.normal_frame(df, found), found.said


# (a file whose rows were saved, the order its dates showed then not kept for a lock held past the wait: B-3440)
DATES_NOT_KEPT = (
    "Its rows were loaded and stay loaded, but the database was then busy with another change for longer than AP "
    "Coder waits, so the order its dates showed was not kept. Load it again in a minute to keep it."
)


def kept_dates(store: Store, found: jde_dates.Dates, dates: jde_dates.Dates | None = None) -> list[str]:
    """Keep the order a sheet's dates showed once it is loaded (``jde_dates.keep``) and what to say of how they were
    read ([] when ``jde import`` decided it: it keeps and says it)."""
    if dates is not None:
        return []
    try:
        jde_dates.keep(store, found)
    except sqlite3.OperationalError as exc:  # (its rows saved, the order of its dates not: B-3440)
        if not dialect.busy(exc):
            raise
        return [*found.said, DATES_NOT_KEPT]
    return found.said


@import_lock.loading
def _load_sheet(store: Store, key: str, content: bytes, name: str, sheet: dict[str, Any],
                actor: str | None = None, dates: jde_dates.Dates | None = None,
                counted: dict[str, int] | None = None) -> list[str]:  # fmt: skip
    """Load one sheet as its card loads its report, and what that says; ``ValueError`` (or ``ChartError``) when it
    cannot be. Its dates are read in its table's order (``dated``; ``dates``: ``jde import``'s for the whole pull).
    ``counted``: given, the vendor information list's or the receivers' rows ``left`` out (but a supplier number's
    repeats, its last row kept: ``jde import``'s count of the rows loaded, B-3492, B-3493)."""
    title = sheet["title"]
    if key == "chart":  # (its sheets one load, each named by its title: D-272)
        parts = sheet.get("parts") or [title]
        return chart_cmd.import_files(store, charts=[(content, part, part) for part in parts], actor=actor)
    if key == "units":
        return chart_cmd.import_files(store, units_source=content, units_sheet=title, actor=actor)
    if key == "vendor_info":
        read = vendor_info.read(content, name, title, never=store.never_search_types())
        if read is None or not read["rows"]:
            raise ValueError(NO_ROWS)
        result = store.import_vendor_info(vendor_info.master_rows(read["rows"]), read["rows"], actor=actor)
        if counted is not None:
            counted["left"] = sum(n for why, n in read["left"].items() if why != "twice")
        return [f"Suppliers: {result['added']:,} added, {result['updated']:,} updated, from the vendor information "
                "list; the payment holds are as they were.", *vendor_info.left_said(read["left"])]  # fmt: skip
    if key == "gl_lines":
        data = gl_lines_csv(content, name, title) or b""
        read = dates or jde_dates.look_csv(store, key, data)
        if read.refused:
            raise ValueError(read.refused + jde_dates.PAGE_ANYWAY)
        # (the G/L lines with their line numbers: merged by line into the documents kept, B-3259)
        loaded: dict[str, Any] = {}
        outcome, said = journal_cmd.load(store, data, f"{name} ({title})", actor=actor, day_first=read.given("gl_date"),
                                         once=journal.numbered_lines(data), result=loaded)  # fmt: skip
        if outcome in (journal_cmd.REFUSED, journal_cmd.DIFFERS):
            raise ValueError(said[-1])
        told = [
            say(loaded[key])
            for key, say in (
                ("automatic", journal.automatic_said),
                ("repeated", journal.repeats_said),
                ("unnumbered", journal.unnumbered_said),
            )
            if loaded.get(key)
        ]  # (J-90, B-3325)
        if loaded.get("unreadable"):  # (numbered from the sheet's header row on: the sheet named instead)
            told.append(journal.unreadable_said(len(loaded["unreadable"]), f"in {name} ({title})"))
        told += journal.left_out_said(loaded)  # (B-3486)
        return [said[-1], *told, *(line for line in said if line == jde_raw.RAW_AMOUNTS),
                *kept_dates(store, read, dates), *journal_cmd.twice_said(store)]  # fmt: skip
    df = _frame(content, name, sheet)
    if key == "supplier_master":
        return load_supplier_master(store, df, actor)
    df, read = dated(store, key, df, dates) if key in jde_dates.TABLES else (df, None)
    if key in ("payment_terms", "tax_areas", "companies", "aai", "fiscal"):
        card = {"payment_terms": "terms", "tax_areas": "areas", "companies": "companies", "aai": "aai",
                "fiscal": "fiscal"}[key]  # fmt: skip
        with store.transaction():  # (its rows, its event and the order its dates showed one write: B-3440)
            return load_table(store, card, df, actor) + (kept_dates(store, read, dates) if read else [])
    elif key == "receivers":  # (each receipt by F43121's key: a row loaded again replaces itself, J-29)
        said = receipts.load_receivers(store, df, actor, counted=counted)
    else:
        columns = registers.voucher_columns(list(df.columns))
        if not columns:
            raise ValueError(NO_ROWS)
        # (the supplier ledger: added to the vouchers loaded, its pay items merged into those kept, never replacing
        # them, a part at a time, each read and written in one transaction: B-3351, B-3430)
        refusal, _left, found = merge_vouchers(store, df.to_dict("records"), columns, actor=actor)
        if refusal:
            raise ValueError(refusal)
        said = [
            registers.vouchers_said(found),
            *filter(None, [changed_said(found["changed"], found["changed_whole"], found.get("whole_left", []))]),
        ]
    return said + (kept_dates(store, read, dates) if read else [])
