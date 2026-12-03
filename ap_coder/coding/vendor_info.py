"""JD Edwards' vendor information list (D-219): the second supplier export, one row for each supplier paid by any
company of the group (about 20,000), with what the supplier master's grid does not give: the tax ID, the currency,
the payment terms in words, the address and an e-mail address.

The file as it comes: the column names in row 1, 22 columns of which two are both named "Business Unit" (the
number, then its name: read by where they are), every cell text but the supplier number, and a last row of totals
that is no supplier. A name can start with a space or carry a retired supplier's marker; the import keeps the name
as the supplier master's import does (``Store.import_vendor_master``), so the two lists meet on the supplier number.

The tax ID is free text. It is kept as written, and in a compared form (``compared``: its letters and digits, none
for a word such as CHARITABLE or N/A, which is never matched as a number). Only one that reads as a Canadian business
number is the supplier's GST/HST number (``gst_number``), the one an invoice's GST/HST number is filled from and
compared with: with its RT account as written, the nine digits alone for another program account of the same
business (RC, RP), an older "R" number or nine digits of a supplier in Canada. An EIN or a number from outside Canada is
kept and compared with nothing. A person's own number is never kept (``kept_tax_id``, D-346): the tax IDs of a
supplier whose person/corporation code is no business's, and nine digits alone with no code, dashes aside (an EIN
too: the vendor information list has no code, so it keeps none of nine digits).

Entry points: ``is_vendor_info`` (the column names), ``read`` (a workbook's rows and what was found), ``said``
(the summary shown before anything is kept), ``master_rows`` (the rows as the vendor list's import takes them).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

from ..core import chart_file, ui
from ..core.chart import ChartError
from ..core.headers import header_key, jde_names, match_columns
from ..core.keys import norm_tax_number
from .vendors import EMPLOYEES, NEVER_TAKEN, SEARCH_TYPE, SUBLEDGER_INACTIVE, dropped_digits, never_taken

# Each field's column name in the list, as ``header_key`` reads it; "business_unit_name" is the second column named
# as "business_unit" is.
COLUMNS = {
    "erp_id": "internalsuppliernumber", "vendor_name": "companyname", "address1": "addressline1",
    "address2": "addressline2", "address3": "addressline3", "address4": "addressline4", "city": "citycty1",
    "state": "state", "country": "country", "postal_code": "postalcode", "tax_id": "taxid", "currency": "curcod",
    "email": "jdeemailaddress", "terms": "paymenttermsap", "business_unit": "businessunit", "tax_area": "taxratearea",
    "search_type": "schtyp",
}  # fmt: skip
SECOND = {"business_unit_name": "business_unit"}
NEEDS = ("erp_id", "vendor_name", "tax_id")  # the columns that make a file this list
LABELS = {
    "erp_id": "Supplier number", "vendor_name": "Name", "tax_id": "Tax ID", "currency": "Currency",
    "terms": "Payment terms", "address1": "Address", "city": "City", "state": "Province or state",
    "country": "Country", "postal_code": "Postal code", "email": "E-mail", "business_unit": "Business unit",
}  # fmt: skip
# The same fields in JD Edwards' supplier master queried with its address book in one report (F0101 and F0401, with
# F0116's address and F01151's e-mail: the build sheet's tab 3, D-266), beside the master's own supplier number and
# name: titled as this list titles them, as the build sheet does, or by their fields. ``tax_id2``: the additional tax
# ID, where a company may keep the GST/HST or QST number.
IN_MASTER = {
    "tax_id": ("taxid", *jde_names("F0101", "AB", "TAX")),
    "tax_id2": ("additionaltaxid", "additionalindividualtaxid", "taxidadditionalindividual",
                *jde_names("F0101", "AB", "TX2")),
    # whose the tax IDs are, a person's or a business's (UDC H00/TA): a person's are never kept (``kept_tax_id``)
    "person_or_corporation": ("personcorporationcode", *jde_names("F0101", "AB", "TAXC")),
    "currency": ("curcod", "currencycodeap", *jde_names("F0401", "A6", "CRRP")),
    "terms": ("paymenttermsap", *jde_names("F0401", "A6", "TRAP")),
    **{f"address{n}": (f"addressline{n}", *jde_names("F0116", "AL", f"ADD{n}")) for n in range(1, 5)},
    "city": ("citycty1", "city", *jde_names("F0116", "AL", "CTY1")),
    "state": ("state", *jde_names("F0116", "AL", "ADDS")),
    "country": ("country", *jde_names("F0116", "AL", "CTR")),
    "postal_code": ("postalcode", "zipcode", *jde_names("F0116", "AL", "ADDZ")),
    "email": ("jdeemailaddress", "electronicaddress", "emailaddress", *jde_names("F01151", "EA", "EMAL")),
    # the supplier's default tax area (D-267: a US company's voucher takes it)
    "tax_area": ("taxratearea", "taxratearea2", *jde_names("F0401", "A6", "TXA2")),
    # the supplier's tax explanation code, which voucher entry always offers (J-74)
    "tax_code": ("taxexpl", "taxexplanationcode", "taxexplanationcode2", *jde_names("F0401", "A6", "EXR2")),
    "search_type": SEARCH_TYPE,  # (an employee's row is left out: D-349)
    # the supplier master's G/L offset class (the AAI item PC<class> its vouchers' payable goes to) and payment
    # instrument (UDC 00/PY): kept; a class or search type the company lists marks a company of the group (D-353)
    "gl_class": ("gloffset", *jde_names("F0401", "A6", "APC")),
    "pay_instrument": ("paymentinstrument", *jde_names("F0401", "A6", "PYIN")),
    "subledger_inactive": SUBLEDGER_INACTIVE,  # kept and shown; a hold only for a company that uses it so
}  # fmt: skip
# JD Edwards' codes, kept upper case
CODES = ("search_type", "gl_class", "pay_instrument", "subledger_inactive", "tax_code")
# what only this list gives, the supplier master's grid never: one of them makes a report carry the vendor information
# (a lean suppliers report gives the country, state and tax area alone: B-3083)
_OWN = ("tax_id", "tax_id2", "currency", "address1", "postal_code", "email", "country", "state", "tax_area", "gl_class",
        "pay_instrument")  # fmt: skip
CANADA = ("", "CA", "CAN", "CANADA")
_QST_NUMBER = re.compile(r"\d{10}tq\d{4}")  # a QST number, as ``norm_tax_number`` writes it
_GST_ACCOUNT = re.compile(r"\d{9}rt\d{0,4}")  # as ``norm_tax_number`` writes it
_OTHER_ACCOUNT = re.compile(r"(\d{9})r[a-z]\d{0,4}")  # the same business' payroll or income tax account
_OLD_NUMBER = re.compile(r"r(\d{9})")
_DASHED = re.compile(r"\d+-\d")  # an EIN (12-3456789) or a personal number (123-45-6789)
# JD Edwards' person/corporation codes of a business (UDC H00/TA, J-64): C (or blank) a corporate entity, N a
# non-corporate one, 2 a corporate entity and 4 a non-corporate one outside the US, 5 a customs authority. Any other
# code (P and 1 an individual, 3 both, one a company added) may be a person's.
BUSINESS_CODES = ("C", "N", "2", "4", "5")
_NINE_DIGITS = re.compile(r"\d{9}")  # a social insurance (or security) number's shape, as ``norm_tax_number`` writes it


def positions(headers: Iterable[Any]) -> dict[str, int]:
    """{field: where its column is} among a file's column names, each compared as ``header_key``."""
    keys = [header_key(h) for h in headers]
    found = {field: keys.index(key) for field, key in COLUMNS.items() if key in keys}
    for field, first in SECOND.items():
        if first in found and COLUMNS[first] in keys[found[first] + 1 :]:
            found[field] = keys.index(COLUMNS[first], found[first] + 1)
    return found


def in_master(headers: Iterable[Any]) -> dict[str, str]:
    """{field: header} of the vendor information a supplier master export carries beside its own columns (its tax
    ID, currency, address, e-mail, country, state, tax area: ``IN_MASTER``); {} when it carries none of them (the
    supplier master's grid)."""
    found = match_columns([str(h) for h in headers if h is not None], IN_MASTER)
    return found if set(found) & set(_OWN) else {}


def is_vendor_info(headers: Iterable[Any]) -> bool:
    """Whether a file with these column names is the vendor information list: it has the list's own supplier number,
    name and tax ID columns (the supplier master's grid names them otherwise)."""
    found = positions(headers)
    return all(field in found for field in NEEDS)


def compared(tax_id: Any) -> str:
    """A tax ID as it is compared: its letters and digits, lower case; "" for one with fewer than nine digits (a
    word, N/A), which is no number to match."""
    text = norm_tax_number(tax_id)
    return text if sum(c.isdigit() for c in text) >= 9 else ""


def gst_number(tax_id: Any, country: Any = "") -> str:
    """The GST/HST number a tax ID is, "" when it is none: a business number with its RT account as written; the nine
    digits of one written with another program account or as an older "R" number; nine digits alone, without a
    dash, of a supplier in Canada (or of no country)."""
    written = str(tax_id or "").strip()
    text = norm_tax_number(written)
    if _GST_ACCOUNT.fullmatch(text):
        return written.lstrip("#").strip()
    other = _OTHER_ACCOUNT.fullmatch(text) or _OLD_NUMBER.fullmatch(text)
    if other:
        return other.group(1)
    here = str(country or "").strip().upper() in CANADA
    return text if re.fullmatch(r"\d{9}", text) and here and not _DASHED.search(written) else ""


def kept_tax_id(tax_id: Any, code: Any) -> str:
    """A supplier's tax ID as it may be kept: "" for one that may be a person's own number, which AP Coder never keeps
    (D-346): any tax ID of a supplier whose person/corporation code (``code``) is not a business's (``BUSINESS_CODES``),
    and, with no code, one of nine digits alone whatever its spaces and dashes. A business's is kept as written."""
    written = str(tax_id or "").strip()
    code = str(code or "").strip().upper()
    if code and code not in BUSINESS_CODES:
        return ""
    return "" if not code and _NINE_DIGITS.fullmatch(norm_tax_number(written)) else written


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def rows_of(records: Iterable[tuple[Any, ...]], where: dict[str, int],
            never: Iterable[str] = NEVER_TAKEN) -> tuple[list[dict[str, str]], Counter[str]]:  # fmt: skip
    """(the suppliers, what was left out) of the list's rows under its column names. Left out, counted: "totals", a
    row with neither number nor name (the last row, only its payment count filled); "no number", "no name";
    "employee", one of search type E, and "search type <type>", one of a type of ``never`` (D-349); an empty row is
    not counted. A supplier number listed twice is kept
    once, its last row ("twice"). A row carries the fields of the columns its file has, and its tax ID (with
    ``tax_id_norm``) only from a file with one: what a load replaces (``Store.import_vendor_info``). A tax ID that may
    be a person's is kept as none (``kept_tax_id``), the row marked ``tax_id_dropped``."""
    kept: dict[str, dict[str, str]] = {}
    left: Counter[str] = Counter()
    never = never_taken(never)
    for record in records:
        if not any(cell not in (None, "") for cell in record):
            continue
        row = {field: _text(record[at]) if at < len(record) else "" for field, at in where.items()}
        if not row["erp_id"] or not row["vendor_name"]:
            left["no name" if row["erp_id"] else "no number" if row["vendor_name"] else "totals"] += 1
            continue
        row.update({field: row[field].upper() for field in CODES if field in row})
        if row.get("search_type") in never:
            left["employee" if row["search_type"] in EMPLOYEES else f"search type {row['search_type']}"] += 1
            continue
        code, row["gst"], row["qst"] = row.pop("person_or_corporation", ""), "", ""
        if "tax_id" in row or "tax_id2" in row:
            written = (row.get("tax_id", ""), row.pop("tax_id2", ""))
            # (the additional tax ID, ``second``: the GST/HST number when the tax ID is none)
            row["tax_id"], second = (kept_tax_id(tax_id, code) for tax_id in written)
            if (row["tax_id"], second) != written:
                row["tax_id_dropped"] = "1"
                row["dropped"] = dropped_digits(was for was, kept in zip(written, (row["tax_id"], second),
                                                                         strict=True) if was and not kept)  # fmt: skip
            row["gst"] = gst_number(row["tax_id"], row.get("country"))
            if not row["gst"] and gst_number(second, row.get("country")):
                row["gst"], row["tax_id"] = gst_number(second, row.get("country")), row["tax_id"] or second
            row["qst"] = second if _QST_NUMBER.fullmatch(norm_tax_number(second)) else ""
            row["tax_id_norm"] = compared(row["tax_id"])
        if row["erp_id"] in kept:
            left["twice"] += 1
        kept[row["erp_id"]] = row
    return list(kept.values()), left


def read(source: bytes, name: str, sheet: str = "", never: Iterable[str] = NEVER_TAKEN) -> dict[str, Any] | None:
    """An uploaded workbook read as the vendor information list: {"name", "rows" (``rows_of``), "left" (what was
    left out), "found" and "missing" (the columns, by their labels)}; None when its column names are not this
    list's or it cannot be opened (another supplier file: the caller reads it its own way). ``ChartError``, in plain
    words, for the list when its rows cannot be read."""
    records = chart_file.read_rows(source, name, sheet)  # (``sheet``: the sheet of that name, else the first)
    try:
        for at in range(chart_file.HEADER_ROWS):  # (row 1, or under a grid's title rows: B-2273)
            try:
                headers = next(records, None)
            except ChartError:  # no workbook that can be read: the caller's own reader says why
                return None
            if headers is None:
                return None
            where, above = positions(headers), at
            if all(field in where for field in NEEDS):
                break
        else:
            return None
        rows, left = rows_of(records, where, never)
    finally:
        records.close()
    return {"name": name, "rows": _numbers_first(rows), "left": dict(left), "header_row": above,
            "found": [(label, _text(headers[where[field]])) for field, label in LABELS.items() if field in where],
            "missing": [label for field, label in LABELS.items() if field not in where]}  # fmt: skip


_UNIT = re.compile(r"[0-9][0-9A-Z]*")  # a business unit's number as JD Edwards writes it ("00210", "0031045990")


def _numbers_first(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """The rows with the business unit's number and name each in its own field: the list's two "Business Unit"
    columns told apart by what they hold, not by their order (put the other way round, the name was kept as the
    number)."""

    def numbers(field: str) -> int:
        return sum(1 for row in rows if _UNIT.fullmatch(row.get(field, "")))

    if not rows or "business_unit_name" not in rows[0]:
        return rows
    if numbers("business_unit_name") <= numbers("business_unit"):
        return rows
    return [{**row, "business_unit": row["business_unit_name"], "business_unit_name": row["business_unit"]}
            for row in rows]  # fmt: skip


def master_rows(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The list's suppliers as the vendor list's import takes them (``Store.import_vendor_master``): the name, the
    number, the GST/HST number its tax ID is, the payment terms and, for a supplier in Canada, its province. No hold
    code, status or default account: the vendor keeps what it has."""
    from .vendors import ACTIVE, _province_or_blank

    return [{"vendor_name": row["vendor_name"], "erp_id": row["erp_id"], "gst": row["gst"], "terms": row.get("terms"),
             "status": ACTIVE, "status_given": False, "qst": row.get("qst", ""), "pst": "", "default_gl": None,
             "hold": None, "dropped": row.get("dropped", ""),
             "province": _province_or_blank(row.get("state", ""))
             if str(row.get("country") or "").strip().upper() in CANADA else ""}
            for row in rows]  # fmt: skip


def with_master(rows: list[dict[str, Any]], info: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The supplier master's rows (``vendors.master_rows``: each with its payment hold) of a report that carries the
    vendor information too (``in_master``), with what that says of each supplier (``info``: ``rows_of``): its GST/HST
    number only when its tax ID reads as one (an EIN or a word is none), its QST number, and for a supplier in
    Canada its province; the payment terms when the master's own column gives none. A report with no tax ID column
    keeps its own GST/HST number (B-3101)."""
    by_number = {row["erp_id"]: row for row in master_rows(info)}
    tax_ids = bool(info) and "tax_id" in info[0]  # (the columns its file has: ``rows_of``)
    out = []
    for row in rows:
        mine = by_number.get(str(row.get("erp_id") or "").strip())
        if mine is not None:
            row = {**row, "gst": mine["gst"] if tax_ids else row.get("gst") or "",
                   "qst": mine["qst"] or row.get("qst") or "",
                   "province": mine["province"] or row.get("province") or "",
                   "terms": row.get("terms") if row.get("terms") is not None else mine["terms"],
                   "dropped": " ".join(filter(None, (row.get("dropped"), mine["dropped"])))}  # fmt: skip
        out.append(row)
    return out


def left_said(left: dict[str, int]) -> list[str]:
    """What is said of the rows the list leaves out (``read``'s ``left``): a line, none when none is."""
    out = [f"{ui.plural(left[why], 'row')} {words}" for why, words in (
        ("totals", "of totals at the end"), ("no number", "without a supplier number"),
        ("no name", "without a name"), ("twice", "of a supplier number listed twice (its last row is kept)"),
        ("employee", "of search type E (employees): AP Coder takes no employees"),
    ) if left.get(why)] + [f"{ui.plural(count, 'row')} of {why}, never taken" for why, count in left.items()
                           if why.startswith("search type ") and count]  # fmt: skip
    return [f"Left out: {'; '.join(out)}."] if out else []


def said(read: dict[str, Any], known: set[str], markers: int) -> list[str]:
    """What the list holds, a line each, before anything is kept. ``known``: the supplier numbers the vendor list has
    already; ``markers``: how many of the names carry a retired supplier's marker."""
    rows, left = read["rows"], read["left"]
    there = sum(1 for row in rows if row["erp_id"].lstrip("0") in known)
    lines = [f"{ui.plural(len(rows), 'supplier')} to load: {there:,} already in the supplier list by their number "
             f"(each keeps its hold and everything set on it), {len(rows) - there:,} new.",
             *left_said(left)]  # fmt: skip
    with_id = [row for row in rows if row.get("tax_id")]
    numbers = Counter(row["gst"] for row in rows if row["gst"])
    if any("tax_id" in row for row in rows):  # (a supplier file without a tax ID column says nothing of them)
        lines.append(
            f"Tax ID: {len(with_id):,} have one. {sum(numbers.values()):,} read as a Canadian business number (the "
            f"GST/HST number an invoice's is filled from and compared with); "
            f"{sum(1 for row in with_id if row['tax_id_norm'] and not row['gst']):,} are another number (an EIN or a "
            f"foreign one), and {sum(1 for row in with_id if not row['tax_id_norm']):,} are words such as "
            "CHARITABLE or N/A: both kept as written, compared with nothing.")  # fmt: skip
    dropped = sum(1 for row in rows if row.get("tax_id_dropped"))
    if dropped:
        lines.append(f"Not kept: the tax ID of {ui.plural(dropped, 'supplier')}, a person's own number or nine "
                     "digits alone with no person/corporation code to say whose: AP Coder keeps no person's "
                     "number.")  # fmt: skip
    shared = sum(1 for count in numbers.values() if count > 1)
    if shared:
        lines.append(f"{ui.plural(shared, 'business number')} {'is' if shared == 1 else 'are'} listed for more than "
                     "one supplier: a number like that picks no supplier on its own.")  # fmt: skip
    currencies = Counter(row.get("currency") or "none" for row in rows)
    if any("currency" in row for row in rows):
        lines.append("Currency: " + ", ".join(f"{code} {count:,}" for code, count in currencies.most_common(6)) + ".")
    if markers:
        lines.append(f"{ui.plural(markers, 'name')} {'carries' if markers == 1 else 'carry'} a retired supplier's "
                     "marker (DNU, DO NOT USE): kept on hold, as the supplier list keeps them.")  # fmt: skip
    return lines
