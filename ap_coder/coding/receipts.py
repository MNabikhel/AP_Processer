"""JD Edwards' receipts of purchase order lines (the receivers, F43121), read for the 3-way match (D-281, D-364).

With formal receiving, each receipt of a PO line writes a row of match type 1 to F43121, and a reversed receipt one of
match type 4; a voucher's match writes rows of other types (J-54). A row is kept by the table's own key (J-29: match
type, order number, type, company and suffix, line number, number of lines and receipt document,
``core/store/receipts.py``), so a file loaded again replaces its rows. What a PO line received is its receipts less
their reversals, netted when the store reads them (``Store.receipts_of``): the 3-way match takes it, when its order has
any, instead of the PO file's Quantity Received (``coding/po.py`` ``match_invoice``). A line is its order suffix and
line number: a change order's line 1.000 (suffix 001) is another line than the order's own line 1.000 (B-3072). A file
of vouchers' matches alone (types 2 and 3: a company matching vouchers to PO lines without receipts) is said as what
it is, nothing kept (``matched_only``), not refused.

Columns are told by their names, F43121's fields as a query tool titles them ("MATC", "PRMATC", "F43121.PRMATC") or
by their data dictionary's titles ("Type - Match Record Type", D-266, B-3067).

Entry points: ``map_columns``, ``rows_from_records`` and ``load_receivers`` (a sheet loaded, for a card and the folder
import to call).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..core import import_lock
from ..core.headers import jde_names, match_columns
from ..core.safe import parse_amount
from ..core.ui import plural
from ..erp import jde_raw
from .po import _erp_line, _text, lines_said, order_suffix, raw_lines

if TYPE_CHECKING:
    from ..core.store import Store

RECEIPT, REVERSAL = "1", "4"  # F43121's match types kept: a receipt, a reversed receipt (J-54)
VOUCHER_MATCHES = ("2", "3")  # a voucher's match to a PO line or receipt, and a reversed one (J-54): never received


def _pr(*items: str) -> tuple[str, ...]:
    return jde_names("F43121", "PR", *items)


# Each field: its names in an export, then F43121's field as a query tool titles it, then its data dictionary's title
# (compared as ``headers.header_key``).
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "match_type": ("matchtype", *_pr("MATC"), "typematchrecordtype"),
    "order_number": ("ordernumber", "ponumber", *_pr("DOCO"), "documentordernoinvoiceetc"),
    "order_type": ("orty", "ordertype", *_pr("DCTO")),
    "order_company": ("orderco", "ordercompany", *_pr("KCOO"), "ordercompanyordernumber"),
    "order_suffix": ("ordersuffix", "orsfx", *_pr("SFXO")),
    "line_number": ("linenumber", *_pr("LNID")),
    "line_count": ("numberoflines", *_pr("NLIN")),
    "document": ("receiptdocument", "receiptnumber", *_pr("DOC"), "documentvoucherinvoiceetc"),
    "document_type": ("doctype", *_pr("DCT"), "documenttype"),
    "document_company": ("doccompany", "docco", *_pr("KCO"), "documentcompany"),
    "received_quantity": ("quantityreceived", "receivedquantity", *_pr("UREC"), "unitsquantityreceived"),
    "received_amount": ("amountreceived", "receivedamount", *_pr("AREC")),
    "open_quantity": ("quantityopen", "openquantity", *_pr("UOPN"), "unitsopenquantity"),
    "open_amount": ("openamount", *_pr("AOPN"), "amountopen"),
    "received_on": ("receiptdate", "datereceived", *_pr("RCDJ")),
    "invoice_number": ("supplierinvoicenumber", *_pr("VINV")),
    "unit_price": ("unitcost", *_pr("PRRC"), "purchasingunitprice"),
    "currency": ("currencycode", *_pr("CRCD"), "currencycodefrom"),
    "updated_on": ("dateupdated", *_pr("UPMJ")),
}
DATES = ("received_on", "updated_on")
# F43121's key (J-29): a row is told from another by all of it, so a file lacking part of it is refused (B-3125): no
# order suffix would count a change order's receipts for the order's own line (B-3072), no receipt document would keep
# two receipts of a line as one, no order type or company would keep receipts no order is found by.
REQUIRED = ("match_type", "order_number", "order_type", "order_company", "order_suffix", "line_number", "line_count",
            "document")  # fmt: skip
ONE_OF = ("received_quantity", "received_amount")  # what was received: its quantity, its amount or both
# How a message names a needed column: F43121's own field and its data dictionary's title.
_NAMED = {
    "match_type": "Match Type (MATC)",
    "order_number": "Order Number (DOCO)",
    "order_type": "Order Type (DCTO)",
    "order_company": "Order Company (KCOO)",
    "order_suffix": "Order Suffix (SFXO)",
    "line_number": "Line Number (LNID)",
    "line_count": "Number of Lines (NLIN)",
    "document": "Receipt Document (DOC)",
    "received_quantity": "Units - Quantity Received (UREC)",
    "received_amount": "Amount - Received (AREC)",
}


def map_columns(headers: list[str]) -> dict[str, str]:
    """{field: the file's column} of the columns told by their names."""
    return match_columns(headers, COLUMN_ALIASES)


def missing(columns: dict[str, str]) -> list[str]:
    """The needed fields ``columns`` has no column for: each of ``REQUIRED``, and one of ``ONE_OF``."""
    lacking = [f for f in REQUIRED if f not in columns]
    return lacking + ([] if any(f in columns for f in ONE_OF) else [ONE_OF[0]])


def _company(value: Any) -> str:
    text = _text(value)
    return text.zfill(5) if text.isdigit() else text.upper()


def rows_from_records(records: list[dict[str, Any]], columns: dict[str, str],
                      orders: dict[str, bool | None] | None = None,
                      raw: bool | None = None) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
    """The receipts and reversals of a sheet's rows (``map_columns`` output): (rows, skipped). A row of another match
    type (a voucher's), or with no order number or line, is skipped. Its dates are kept as YYYY-MM-DD, as a CSV
    writes them and a .xlsx's date and time read (``statements.read_date``; one that is no date, or reads two ways
    and nothing tells which, as it is), each column read one way: ``orders`` (``date_orders``, of the whole file read
    in parts), else these rows'. Its line numbers are read as written without their decimal point (1000 for line
    1.000, ``po.RAW_LINES``) when ``raw`` says so (of the whole file read in parts), else when these rows' all are."""
    from ..erp.statements import read_date

    orders = date_orders(records, columns) if orders is None else orders
    raw = raw_lines(rec.get(columns.get("line_number", "")) for rec in records) if raw is None else raw
    rows: list[dict[str, Any]] = []
    skipped = 0
    for rec in records:

        def get(target: str, rec: dict[str, Any] = rec) -> Any:
            column = columns.get(target)
            return rec.get(column) if column else None

        kind, number, line = _text(get("match_type")), _text(get("order_number")), _erp_line(get("line_number"), raw)
        if kind not in (RECEIPT, REVERSAL) or not number or not line:
            skipped += 1
            continue
        rows.append({
            "match_type": kind, "order_number": number, "order_type": _text(get("order_type")).upper(),
            "order_company": _company(get("order_company")), "order_suffix": order_suffix(get("order_suffix")),
            "erp_line": line, "line_count": _text(get("line_count")), "document": _text(get("document")),
            "document_type": _text(get("document_type")).upper(), "document_company": _company(get("document_company")),
            "received_quantity": parse_amount(get("received_quantity")),
            "received_amount": parse_amount(get("received_amount")),
            "open_quantity": parse_amount(get("open_quantity")), "open_amount": parse_amount(get("open_amount")),
            "received_on": read_date(_text(get("received_on")), orders.get("received_on")),
            "invoice_number": _text(get("invoice_number")),
            "unit_price": parse_amount(get("unit_price")), "currency": _text(get("currency")).upper(),
            "updated_on": read_date(_text(get("updated_on")), orders.get("updated_on")),
            **({"raw_lines": True} if raw else {}),
        })  # fmt: skip
    return rows, skipped


def voucher_matches(records: list[dict[str, Any]], columns: dict[str, str]) -> int:
    """How many of a sheet's rows are of a voucher's match or its reversal (``VOUCHER_MATCHES``)."""
    column = columns.get("match_type", "")
    return sum(_text(rec.get(column)) in VOUCHER_MATCHES for rec in records)


def matched_only(matched: int, loaded: bool = True, receiving: bool = False) -> str:
    """What a receivers file with no receipt but ``matched`` rows of vouchers matched to purchase orders says: JD
    Edwards there matches vouchers to the PO lines without receipts (2-way), a normal outcome; ``loaded``: said once
    it is loaded, else of its preview. ``receiving``: receipts are kept (a company that receives, its pull of rows
    changed since holding vouchers' matches alone): no advice to match without them (B-3314)."""
    what = (f"No receipt to load: the file holds {plural(matched, 'record')} of vouchers matched to purchase orders "
            "(match types 2 and 3) and no receipt (match type 1). ")  # fmt: skip
    if receiving:
        kept = "the receipts kept are as they were."
        return what + (
            f"Nothing was loaded, {kept}" if loaded else f"Loading it keeps nothing and changes nothing: {kept}"
        )
    return what + ("JD Edwards here matches vouchers to purchase order lines without receipts, so AP Coder needs no "
                   "receipts: keep Settings → JD Edwards E1 → Match to on PO lines (2-way). "
                   + ("Nothing was loaded, the receipts are as they were." if loaded
                      else "Loading it keeps nothing and changes nothing."))  # fmt: skip


def date_orders(records: list[dict[str, Any]], columns: dict[str, str]) -> dict[str, bool | None]:
    """How the receipts' date columns write their dates, each one way (``statements.orders_of``)."""
    from ..erp.statements import orders_of

    return orders_of(records, columns, DATES)


def dates_said(records: list[dict[str, Any]], columns: dict[str, str], orders: dict[str, bool | None]) -> list[str]:
    """What a date column that reads two ways says (``statements.two_ways``), its dates kept as written (``read_date``
    of no order): [] when there is none."""
    from ..erp.statements import two_ways, two_ways_said

    unread = two_ways(records, columns, orders)
    return [two_ways_said(unread, "the receipts", ": kept as written, not read as dates")] if unread else []


def _currencies(store: Store) -> Any:
    """Each JD Edwards company's own currency (``jde_settings.currencies_of``)."""
    from ..erp.jde_settings import currencies_of

    return currencies_of(store)


@import_lock.loading
def load_receivers(store: Store, df: Any, actor: str | None, replace: bool = False,
                   counted: dict[str, int] | None = None) -> list[str]:  # fmt: skip
    """Load a sheet of JD Edwards' receivers (a pandas DataFrame, F43121 as a query exports it): each receipt and
    reversal kept by the table's key, a row loaded again replacing itself; ``replace``: every receipt loaded before is
    cleared first. What to say of it (a file of vouchers' matches alone: ``matched_only``, nothing kept); ``ValueError``
    when a needed column is missing or no row is a receipt or a voucher's match. ``counted``: given, its rows
    ``left`` out (``jde import``'s count of the rows loaded, B-3493)."""
    columns = map_columns([str(c) for c in df.columns])
    if lacking := missing(columns):
        raise ValueError("Not loaded: the receivers file has no " + " or ".join(_NAMED[f] for f in lacking)
                         + " column. Add it to the query, export it again and load that file.")  # fmt: skip
    records = df.to_dict("records")
    orders = date_orders(records, columns)
    rows, skipped = rows_from_records(records, columns, orders)
    if counted is not None:
        counted["left"] = skipped
    if not rows and (matched := voucher_matches(records, columns)):
        return [matched_only(matched, receiving=store.receipt_count() > 0)]
    if not rows:
        raise ValueError(
            f"No receipt or reversed receipt (match type 1 or 4) with an order number and a line "
            f"({plural(skipped, 'row')} skipped): nothing was loaded, the receipts are as they were."
        )
    result = store.import_receipts(rows, replace=replace, actor=actor)
    said = f"Receipts: {result['added']} added, {result['updated']} updated"
    return [said + (f", {plural(skipped, 'row')} skipped (a voucher's match, or no order number or line)."
                    if skipped else "."), *dates_said(records, columns, orders), *lines_said(rows),
            *jde_raw.Amounts.of(jde_raw.RECEIPTS, _currencies(store)).add_all(records, columns).said()]  # fmt: skip
