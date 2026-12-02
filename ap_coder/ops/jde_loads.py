"""JD Edwards' exports loaded into the store: the loaders the JD Edwards files page's cards, its workbook's "Load all"
and Exports' voucher list call, in one place so that the command line's ``jde import`` (``ops/jde_import``) loads a
file exactly as a page does.

* the supplier master (``load_supplier_master``, with the vendor information it carries: D-266), the open purchase
  order lines of one sheet or several as one load (``load_orders``), the payment terms, tax areas and companies
  (``load_table``, replacing those loaded), the G/L lines of a workbook's sheet as the journal's CSV
  (``gl_lines_csv``);
* JD Edwards' voucher list (``jde_vouchers``, ``named_vouchers``, ``load_vouchers``: added to the register, or
  replacing it);
* the receipts (``coding/receipts.load_receivers``, kept by F43121's key);
* the AAIs (``erp/jde_aai``) and the fiscal date patterns (``coding/companies``), by ``load_table``: kept whole,
  nothing set from them until a person clicks an offer;
* the master workbook (D-266): each sheet told by its column names and counted (``survey``), read (``_frame``) and
  loaded by its card's loader (``_load_sheet``), in ``ORDER``.

Nothing here reads a request: each takes the store and what was read, and says what it did, a line each.
"""

from __future__ import annotations

import itertools
import json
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
from ap_coder.core import chart, chart_file, ui
from ap_coder.core.headers import match_columns
from ap_coder.core.store import Store
from ap_coder.core.store.vendor_master import JDE_FILES
from ap_coder.erp import import_specs, jde_aai, jde_settings, journal, registers
from ap_coder.erp.import_specs import SPECS
from ap_coder.ops import chart_cmd, journal_cmd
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


def load_supplier_master(store: Store, df: Any, actor: str | None = None) -> list[str]:
    """Load a supplier master sheet (``df``, every column it needs: the card's or the workbook's) by supplier number,
    and what it says, a line each. One that carries the vendor information too (the build sheet's suppliers report,
    D-266) is loaded as both, in one go: each supplier's hold, and its tax ID, currency, terms and address."""
    records, columns = df.to_dict("records"), master_columns(list(df.columns))
    never = store.never_search_types()
    rows, left_types = master_rows(records, columns, never), left_out_types(records, columns, never)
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
    if people := left_types.get("E"):  # (D-349)
        said.append(f"Left out: {ui.plural(people, 'row')} of search type E (employees): AP Coder takes no employees.")
    for kind, count in left_types.items():
        if kind != "E":
            said.append(f"Left out: {ui.plural(count, 'row')} of search type {kind}, never taken.")
    return said + _duplicates_said(result)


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


def load_orders(store: Store, frames: list[Any], close_missing: bool = False, actor: str | None = None) -> list[str]:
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
    result = store.import_purchase_orders(list(rows.values()), actor=actor, close_missing=close_missing)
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
    if card == "aai":
        return jde_aai.aai_table(records, match_columns(headers, jde_aai.AAI_ALIASES))
    if card == "fiscal":
        return companies.fiscal_table(records, match_columns(headers, companies.FISCAL_ALIASES))
    return jde_settings.tax_area_table(records, match_columns(headers, jde_settings.TAX_AREA_ALIASES))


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


def load_table(store: Store, card: str, df: Any, actor: str | None = None) -> list[str]:
    """Load JD Edwards' payment terms (``card`` "terms"), tax areas ("areas"), companies ("companies"), AAIs ("aai")
    or fiscal date patterns ("fiscal") of a sheet, replacing those loaded, and what that says. ``ValueError`` when no
    row can be read."""
    table, left = _table_of(card, df)
    what = TABLE_WHAT[card]
    unread = companies.fiscal_unread(df.to_dict("records"), match_columns([str(c) for c in df.columns],
                                     companies.FISCAL_ALIASES)) if card == "fiscal" else ""  # fmt: skip
    if not table:
        raise ValueError(f"No {what} of this file can be read: nothing was loaded." + (f" {unread}" if unread else ""))
    key = TABLE_SETTING[card]
    store.set_setting(key, json.dumps(table, sort_keys=True), actor=actor)
    store.log_event(TABLE_EVENT, actor=actor, detail={"table": SPECS[CARDS[card][1][0]].key, "rows": len(table)})
    why = {
        "companies": "no company or name, or JD Edwards' default company 00000",
        "aai": "no item or company",
        "fiscal": "no pattern or no day its year begins",
    }.get(card, f"no {what}, or no rate or days that read")
    out = f", {ui.plural(left, 'row')} left out ({why})." if left else "."
    said = [f"{CARDS[card][0]}: {ui.plural(len(table), what, TABLE_MANY.get(card, ''))} loaded{out}"]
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
        said += jde_settings.tax_areas_compared(table, jde_settings.load(store)) or [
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
        return "Load the companies (card 9) with their A/P current period: each one's open period is then offered."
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


def jde_vouchers(store: Store, df: Any) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """JD Edwards' voucher list (Supplier Ledger Inquiry's grid, one row per pay item) read as it comes: (the
    register's vouchers, what was read), its suppliers named from the vendor master by their number; None when the
    file is any other list, whose columns are picked (B-2084)."""
    columns = registers.voucher_columns(list(df.columns))
    if not columns:
        return None
    return named_vouchers(store, df.to_dict("records"), columns)


def named_vouchers(store: Store, records: list[dict[str, Any]],
                   columns: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:  # fmt: skip
    """The voucher list's pay items (``records``, in its ``columns``: ``registers.voucher_columns``) as the
    register's vouchers and what was read, their suppliers named from the vendor master by their number, each
    company's own currency JD Edwards' companies' (report 9, D-267)."""
    names = {v["erp_id"]: v["display_name"] for v in store.master_vendors() if v.get("erp_id")}
    home = {code: c.currency for code, c in companies.companies(store).items() if c.currency}
    return registers.vouchers_from_pay_items(records, columns, names, home)


CUT_SHORT_REPLACE = (
    "Not loaded with Replace: this list's totals row is missing or is not the sum of its rows, so the file may be cut "
    "short, and Replace would take off the list every voucher it does not show. Export the whole list again (its "
    "totals row last), or load it without Replace. The list is as it was."
)


def load_vouchers(store: Store, rows: list[dict[str, Any]], read: dict[str, Any], *, replace: bool,
                  whole: bool, actor: str | None = None) -> tuple[str, int]:  # fmt: skip
    """JD Edwards' voucher list into the register, as Exports and JD Edwards files' card 5 both load it (B-2435):
    its vouchers added (``replace``: the register is these and nothing else, refused for a list that may be cut
    short, B-2434), and out of it the vouchers the list shows at 0.00 (voided in JD Edwards since an earlier list
    gave them) and, when the list is whole and the person says the grid was not filtered (``whole``), the vouchers
    of the period it covers that it no longer shows (B-2164). (why nothing was loaded, "" when it was; how many
    vouchers an earlier list gave were taken off.)"""
    if replace and not read["complete"]:
        return CUT_SHORT_REPLACE, 0
    covers = read["covers"] if whole and read["complete"] else {}
    if rows:
        store.import_erp_vouchers(rows, replace_all=replace, actor=actor)
    left = store.erp_vouchers_left(read["voided"], covers, [row["key"] for row in rows])
    if not rows and not left:  # "Replace" would empty the list the duplicate checks look in (B-1405)
        said = registers.vouchers_said(read)
        return f"No voucher of this list can be kept: nothing was loaded, the list is as it was. {said}", 0
    return "", left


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
    column alone read (``chart_file.sheet_survey``: a 50 MB workbook in seconds, D-271). ``ChartError`` for a
    workbook that cannot be read."""
    sheets: dict[str, dict[str, Any]] = {}

    def pick(title: str, head: list[list[str]]) -> tuple[int, int | None] | None:
        key, at = next(((key, n) for n, row in enumerate(head)
                        if (key := import_specs.workbook_report(row, head[n + 1 :]))), (None, 0))  # fmt: skip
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


def _load_sheet(store: Store, key: str, content: bytes, name: str, sheet: dict[str, Any],
                actor: str | None = None) -> list[str]:  # fmt: skip
    """Load one sheet as its card loads its report, and what that says; ``ValueError`` (or ``ChartError``) when it
    cannot be."""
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
        return [f"Suppliers: {result['added']:,} added, {result['updated']:,} updated, from the vendor information "
                "list; the payment holds are as they were."]  # fmt: skip
    if key == "gl_lines":
        data = gl_lines_csv(content, name, title) or b""
        outcome, said = journal_cmd.load(store, data, f"{name} ({title})", actor=actor)
        if outcome in (journal_cmd.REFUSED, journal_cmd.DIFFERS):
            raise ValueError(said[-1])
        return [said[-1]]
    df = _frame(content, name, sheet)
    if key == "supplier_master":
        return load_supplier_master(store, df, actor)
    if key in ("payment_terms", "tax_areas", "companies", "aai", "fiscal"):
        card = {"payment_terms": "terms", "tax_areas": "areas", "companies": "companies", "aai": "aai",
                "fiscal": "fiscal"}[key]  # fmt: skip
        return load_table(store, card, df, actor)
    if key == "receivers":  # (each receipt by F43121's key: a row loaded again replaces itself, J-29)
        return receipts.load_receivers(store, df, actor)
    found = jde_vouchers(store, df)  # (the supplier ledger: added to the vouchers loaded, never replacing them)
    if found is None:
        raise ValueError(NO_ROWS)
    refusal, _left = load_vouchers(store, *found, replace=False, whole=False, actor=actor)
    if refusal:
        raise ValueError(refusal)
    return [registers.vouchers_said(found[1])]
