"""The ERP's AP invoice register: invoices entered in the ERP before (or outside) AP Coder.

AP Coder only knows the invoices it has processed. Importing the ERP's invoice list (vendor, invoice
number, date, total) lets the duplicate check also catch a bill that was already entered or paid in the
ERP: DUPLICATE_IN_ERP.

Entry points: ``map_columns`` and ``rows_from_records`` (the import; ``Store.import_erp_register`` keeps them); for
JD Edwards' voucher list, read as it comes, ``voucher_columns``, ``vouchers_from_pay_items`` (or ``read_pay_items``
and its ``PayItems.rows`` a part at a time) and ``vouchers_said`` (``Store.import_erp_vouchers`` keeps them).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ..core.headers import jde_names, match_columns
from ..core.keys import company_code
from ..core.safe import parse_amount
from ..core.ui import plural
from . import jde_raw
from .statements import day_first_order, read_date

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "vendor_name": ("vendorname", "vendor", "supplier", "suppliername", "name", "fournisseur"),
    # The supplier's own number first: a register lists the ERP's document number next to it.
    "invoice_number": ("supplierinvoice", "supplierinvoicenumber", "supplierinvoiceno", "vendorinvoice",
                       "vendorinvoicenumber", "vendorinvoiceno", "invoicenumber", "invoice", "invoiceno", "invno",
                       "facture", "documentnumber", "document", "docno", "reference"),
    "invoice_date": ("invoicedate", "date", "documentdate", "postingdate"),
    "total": ("total", "invoicetotal", "amount", "grossamount", "totalamount", "montant", "invoiceamount"),
}  # fmt: skip
REQUIRED = ("vendor_name", "invoice_number", "total")


def map_columns(headers: list[str]) -> dict[str, str]:
    return match_columns(headers, COLUMN_ALIASES)


def iso_date(text: str, day_first: bool | None = None) -> str:
    """YYYY-MM-DD when the date can be read ("2026-09-11", "2026-09-11 00:00:00", "25/09/2026", "1/5/2026 0:00"),
    else the text as it is. ``day_first``: the order the file's other dates show, for an ambiguous one."""
    return read_date(text, day_first)


def rows_from_records(records: list[dict[str, Any]], columns: dict[str, str]) -> tuple[list[dict[str, Any]], int]:
    rows, skipped = [], 0
    column = columns.get("invoice_date")
    order = day_first_order([str(rec.get(column) or "") for rec in records]) if column else None
    for rec in records:

        def get(target: str, rec: dict[str, Any] = rec) -> str:
            value = rec.get(columns[target]) if target in columns else None
            text = "" if value is None else str(value).strip()
            return "" if text.lower() in ("nan", "none") else text

        row = {"vendor_name": get("vendor_name"), "invoice_number": get("invoice_number"),
               "invoice_date": iso_date(get("invoice_date"), order), "total": parse_amount(get("total"))}  # fmt: skip
        if not row["vendor_name"] or not row["invoice_number"] or row["total"] is None:
            skipped += 1
            continue
        rows.append(row)
    return rows, skipped


# --- JD Edwards' voucher list: Supplier Ledger Inquiry's grid, one row per pay item (B-2084) -------------------------
# The grid has no vendor name column: the supplier's number, and its name cut at 30 characters. Each caption is one
# of the grid's own ("Doc Type" is the code, "Document Type" its words; "Doc Co" the voucher's company).
# The supplier ledger's columns as its grid names them, then its table's fields (F0411) as a query tool titles them
# (ReportsNow, D-266), and their names in JD Edwards' data dictionary (ReportsNow's own titles, B-3067).
VOUCHER_ALIASES: dict[str, tuple[str, ...]] = {
    "document": ("documentnumber", "docnumber", *jde_names("F0411", "RP", "DOC"), "documentvoucherinvoiceetc"),
    # (not "Document Type": the grid's column of the type's name, beside "Doc Type")
    "doc_type": ("doctype", "docty", *jde_names("F0411", "RP", "DCT")),
    "company": ("docco", "documentcompany", *jde_names("F0411", "RP", "KCO")),
    "pay_item": ("payitem", "payitm", "documentpayitem", *jde_names("F0411", "RP", "SFX")),
    # (with the pay item, a pay item's own key: a row given twice, two files of a list overlapping, counts once;
    # F0411's field is SFXE, and SFE is read as before)
    "pay_ext": ("payext", "payitemextensionnumber", *jde_names("F0411", "RP", "SFXE", "SFE")),
    "an8": ("suppliernumber", "supplierno", *jde_names("F0411", "RP", "AN8"), "addressnumber", "addressbooknumber"),
    "supplier_name": (
        "suppliernumberdesc",
        "suppliername",
        *jde_names("F0411", "RP", "ALPH"),
        *jde_names("F0101", "AB", "ALPH")[1:],
        "alphaname",
        "namealpha",
    ),
    "invoice_number": ("invoicenumber", "supplierinvoicenumber", *jde_names("F0411", "RP", "VINV")),
    "invoice_date": ("invoicedate", *jde_names("F0411", "RP", "DIVJ"), "dateinvoicejulian", "dateinvoice"),
    "gl_date": ("gldate", *jde_names("F0411", "RP", "DGJ"), "dateforglandvoucherjulian"),
    "gross": ("grossamount", "amountgross", *jde_names("F0411", "RP", "AG")),
    "foreign": ("foreignamount", "amountcurrency", *jde_names("F0411", "RP", "ACR")),
    "currency": ("currcode", "currencycode", "currency", *jde_names("F0411", "RP", "CRCD"), "currencycodefrom"),
    "batch": ("batchnumber", "batchno", *jde_names("F0411", "RP", "ICU")),
    # A posted pay item voided or its gross changed: a row of its own adjusting it (PE, its extension one up); a void
    # sets the pay item's own row to 0.00 (INV-CRD-05). (not "Document Type- Adjusting": the grid's column of its name)
    "adjusting_doc_type": ("adjustdoctype", *jde_names("F0411", "RP", "DCTA")),
    "void_flag": ("voidflag", *jde_names("F0411", "RP", "VOD")),
}
VOUCHER_REQUIRED = ("document", "pay_item", "an8", "invoice_number", "gross")
NO_INVOICE_NUMBER, NO_SUPPLIER, NO_AMOUNT, NOTHING, NO_FOREIGN, VOIDED = (
    "with no invoice number", "with no supplier", "with an amount that could not be read", "adding up to 0.00",
    "with a pay item that has no foreign amount", "voided in JD Edwards",
)  # fmt: skip
# A voucher of only rows adjusting a pay item, its own row neither listed nor kept (a voided voucher's PE row alone in
# a later pull of the rows changed since): no bill (B-3343).
ADJUSTED_ONLY = "with only rows adjusting a pay item (PE), not its own row"
NOT_VOIDED = ("", "N", "0", "NO", "FALSE")  # a Void Flag saying "not voided", in capitals (B-3115)
HOME_CURRENCY = "CAD"  # a voucher in another currency is compared by its foreign amount, when the list gives it
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def voucher_columns(headers: list[str]) -> dict[str, str]:
    """{field: the file's column} when the file is JD Edwards' voucher list (it has a document number, a pay item, a
    supplier number, an invoice number and a gross amount); {} for any other list, whose columns are picked."""
    found = match_columns(headers, VOUCHER_ALIASES)
    return found if all(field in found for field in VOUCHER_REQUIRED) else {}


def vouchers_from_pay_items(
    records: list[dict[str, Any]],
    columns: dict[str, str],
    names: dict[str, str],
    home: dict[str, str] | None = None,
    told: Sequence[str] | None = None,
    kept: Callable[[list[str]], dict[str, list[dict[str, str]]]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """JD Edwards' voucher list (``voucher_columns``) as (the register's vouchers, what was read). The pay items of
    one voucher (the same document number, type and company) are one voucher: its gross is their sum (a negative
    pay item subtracts), or the sum of their foreign amounts when it has them (a USD voucher, with its currency when
    the list gives it). Its supplier is named from the vendor master by its number (``names``: {ERP ID: name}), else
    as the list names it (cut at 30 characters). The grid's totals row (only amounts) is left out, and so is a
    voucher with no invoice number, with no supplier, or adding up to nothing; a pay item voided in JD Edwards is
    left out of its voucher (``voided_pay_items``: ``voided_items`` counts those of the vouchers kept), and a voucher
    voided whole with it. Each voucher keeps JD Edwards' document number, batch and G/L date
    (``Store.import_erp_vouchers``).

    What was read also says what the list could not tell (B-2165): ``by_supplier``, the list has no document company
    or type column, so a voucher is told by its document number and its supplier; ``domestic``, the vouchers in
    another currency than their company's own (``home``: {company: its currency}, JD Edwards' companies, D-267; else
    Canadian dollars) kept at their gross for want of a foreign amount: a US company's in US dollars are at their own
    (B-2722). And what it covers (B-2164): ``voided``, the keys of the vouchers it shows adding up to nothing or voided;
    ``no_pay_ext``, how many of its rows adjust a pay item or repeat one with no pay item extension column to tell them
    by; ``complete``, its totals row is the sum of its rows (a file cut short has none, or one that is not); ``covers``,
    {"<company>-<type>-": (the first G/L date of its rows, the last)}: the period it covers, when the person says the
    grid was not filtered. ``told``: the invoice dates the list's order is told from (``day_first_order``), a whole
    pull's when ``records`` are a chunk of it (``jde import``, B-3187); None: the records' own.

    A list that gives each row's whole key (F0411's: company, type, document, pay item and its extension, J-29)
    gives each voucher its rows (``items``), kept with it (``Store.import_erp_vouchers``). With
    ``kept`` (the rows kept of these vouchers' keys, ``Store.erp_pay_items``), a voucher is its rows kept with the
    list's rows put in their place by that key (``merged_items``): a pull of only the rows changed since the last one
    (J-71) holds one pay item of a voucher of three, and the voucher stays the sum of all three (B-3257);
    ``kept_whole``, the keys of those kept whole without their rows (the JD Edwards sync's), which are the list's rows
    alone (B-3416); ``whole_left``, those of them the list would read as voided or adding up to nothing, left as kept
    and not taken off: a list of the rows changed since may hold only a pay item voided of several."""
    listed = read_pay_items(records, columns, home, told)
    stored = kept(listed.keys()) if listed.keyed and kept is not None and listed.vouchers else None
    rows = listed.rows(list(listed.vouchers), names, stored)
    return rows, listed.finished()


@dataclass
class PayItems:
    """A voucher list's pay items read (``read_pay_items``), their vouchers not yet merged with those kept nor made
    rows: ``rows`` makes the rows of some of them at a time, each merged with the rows kept of it, so a long list is
    merged and written a part at a time (``jde_loads.merge_vouchers``), what was read the same as in one go."""

    vouchers: dict[tuple[str, ...], list[dict[str, str]]]
    read: dict[str, Any]
    order: bool | None
    keyed: bool
    home: dict[str, str] | None
    voided_vouchers: int = 0
    raw: bool = False
    void_flag: bool = False
    pay_ext: bool = True

    def keys(self, of: Sequence[tuple[str, ...]] | None = None) -> list[str]:
        """The keys (company-type-document) of the vouchers ``of`` (None: every one), as the store keeps them."""
        return ["-".join(key) for key in (self.vouchers if of is None else of)]

    def rows(self, keys: Sequence[tuple[str, ...]], names: dict[str, str],
             stored: dict[str, list[dict[str, str]]] | None = None) -> list[dict[str, Any]]:  # fmt: skip
        """The register's rows of the vouchers ``keys``, what was read of them added to ``read``; with ``stored``
        (``Store.erp_pay_items`` of these keys), each its rows kept with the list's put in their place."""
        read, home = self.read, self.home
        if stored is not None:  # (the rows kept of each voucher, the list's in their place)
            for key in keys:
                self.vouchers[key] = merged_items(stored.get("-".join(key), []), self.vouchers[key])
            # (kept whole, without its rows: the JD Edwards sync's; its gross is the list's rows alone, B-3416)
            whole = [key for key, items in stored.items() if not items]
            read["kept_whole"] = sorted([*read.get("kept_whole", []), *whole])
        known = {str(ident).strip().lstrip("0"): name for ident, name in names.items()}
        rows = []
        for key in keys:
            items = self.vouchers[key]
            voided = voided_pay_items(items)
            self.voided_vouchers += bool(voided)
            kept = [item for item in items if item["pay_item"] not in voided]
            row = (VOIDED if not kept else ADJUSTED_ONLY if all(adjusting(item) for item in kept)
                   else _voucher(key, kept, known, self.order))  # fmt: skip
            if isinstance(row, str):
                if row in (NOTHING, VOIDED) and stored is not None and stored.get("-".join(key)) == []:
                    # (kept whole by the sync: a list of the rows changed since may hold only the pay items voided of
                    # it, the others alive, so it is left as kept until a whole list or the sync settles it)
                    read["whole_left"] = [*read.get("whole_left", []), "-".join(key)]
                    continue
                counted = read["skipped"].setdefault(row, [0, 0])
                counted[0], counted[1] = counted[0] + 1, counted[1] + len(items)
                if row in (NOTHING, VOIDED):  # out of the register if an earlier list gave it (B-2164, INV-CRD-05)
                    read["voided"].append("-".join(key))
                continue
            if voided:
                read["voided_items"] = read.get("voided_items", 0) + len(voided)
            if self.keyed:
                row["items"] = items
            read["vouchers"] += 1
            read["added_up"] += len(items) > 1
            read["named"] += row.pop("named")
            if row.pop("in_foreign"):
                read["foreign"][row["currency"]] = read["foreign"].get(row["currency"], 0) + 1
            elif row["currency"] not in ("", (home or {}).get(company_code(key[0]) if key[0] else "", HOME_CURRENCY)):
                read["domestic"][row["currency"]] = read["domestic"].get(row["currency"], 0) + 1
            rows.append(row)
        return rows

    def finished(self) -> dict[str, Any]:
        """What was read, once every voucher's rows are made (``rows``)."""
        read = self.read
        if self.raw:
            read["raw_amounts"] = True
        if self.void_flag and (doubt := voids_doubted(self.voided_vouchers, len(self.vouchers))):
            read["voids_doubted"] = doubt
        if not self.pay_ext:  # (rows adjusting a pay item told by their adjusting type alone, or not at all)
            unsure = read.get("repeated", 0) + sum(adjusting(item) for items in self.vouchers.values()
                                                   for item in items)  # fmt: skip
            if unsure:
                read["no_pay_ext"] = unsure
        return read


def read_pay_items(records: list[dict[str, Any]], columns: dict[str, str], home: dict[str, str] | None = None,
                   told: Sequence[str] | None = None) -> PayItems:  # fmt: skip
    """The pay items of JD Edwards' voucher list as ``vouchers_from_pay_items`` reads them, each voucher's together,
    before any is merged with those kept or made a row (``PayItems``)."""
    column = columns.get("invoice_date")
    if told is None:
        told = [str(rec.get(column) or "") for rec in records] if column else []
    order = day_first_order(list(told))
    by_supplier = "company" not in columns or "doc_type" not in columns
    keyed = not by_supplier and "pay_ext" in columns
    read: dict[str, Any] = {"pay_items": 0, "vouchers": 0, "added_up": 0, "totals_rows": 0, "named": 0,
                            "foreign": {}, "skipped": {}, "by_supplier": by_supplier, "domestic": {},
                            "complete": False, "covers": {}, "voided": []}  # fmt: skip
    items_seen: set[tuple[str, ...]] = set()
    vouchers: dict[tuple[str, ...], list[dict[str, str]]] = {}
    listed_total, gross_sum = None, 0.0
    # (written without their decimal point: J-67; a company's in the yen never told so, B-3258)
    amounts = jde_raw.Amounts.of(jde_raw.VOUCHERS, lambda co: (home or {}).get(company_code(co), ""))
    for rec in records:
        item = {field: _cell(rec.get(header)) for field, header in columns.items()}
        if not item["document"]:
            if not item["an8"] and not item["invoice_number"] and item["gross"]:
                read["totals_rows"] += 1
                listed_total = parse_amount(item["gross"])
            continue
        # (its company as JD Edwards keeps it, five characters: "1" and "00001" are one voucher's, J-29)
        key = (company_code(item.get("company")), item.get("doc_type", ""), item["document"])
        # (a row adjusting a pay item is another row of it, told by its extension or its adjusting type: B-3097)
        own = (*key, item["pay_item"], item.get("pay_ext", ""), item.get("adjusting_doc_type", "").upper())
        if (
            not by_supplier and item["pay_item"] and own in items_seen
        ):  # (the same pay item of a document again: counted once, D-266)
            read["repeated"] = read.get("repeated", 0) + 1
            continue
        items_seen.add(own)
        read["pay_items"] += 1
        amounts.add(item, {"gross": "gross", "company": "company"})
        gross_sum += parse_amount(item["gross"]) or 0.0
        _read_as_kept(item, order)
        vouchers.setdefault((*key, item["an8"]) if by_supplier else key, []).append(item)
        _covered(read["covers"], key, iso_date(item.get("gl_date", ""), order), by_supplier)
    read["complete"] = read["totals_rows"] == 1 and listed_total is not None and abs(listed_total - gross_sum) < 0.005
    return PayItems(vouchers, read, order, keyed, home, raw=bool(amounts.raw), void_flag="void_flag" in columns,
                    pay_ext="pay_ext" in columns)  # fmt: skip


def _cell(value: Any) -> str:
    text = "" if value is None else str(value).strip()
    return "" if text.lower() in ("nan", "none") else text


def _read_as_kept(item: dict[str, str], order: bool | None) -> None:
    """A pay item's row as it is kept with its voucher (``items``): its dates YYYY-MM-DD when they read one way
    (``iso_date``, by the list's ``order``) and its amounts as numbers (".00" and "0", "1,234.50" and "1234.5" alike),
    so a later pull merged into it reads it the same whichever way either file wrote its cells."""
    for name in ("invoice_date", "gl_date"):
        if item.get(name):
            item[name] = iso_date(item[name], order)
    for name in ("gross", "foreign"):
        if (amount := parse_amount(item.get(name) or "")) is not None:
            item[name] = format(Decimal(str(amount)).normalize(), "f") if amount else "0"


def _number(text: str) -> str:
    """A pay item or its extension as compared: "001", "1" and "1.0" are pay item 1; a blank extension is 0."""
    amount = parse_amount(text) if text else 0.0
    return str(int(amount)) if amount is not None and amount == int(amount) else text.upper()


def item_key(item: dict[str, str]) -> tuple[str, str]:
    """A row of a voucher by F0411's key within it (J-29): its pay item and pay item extension."""
    return _number(item["pay_item"]), _number(item.get("pay_ext", ""))


def merged_items(kept: list[dict[str, str]], listed: list[dict[str, str]]) -> list[dict[str, str]]:
    """A voucher's rows kept (``kept``) with a later list's rows of it (``listed``) in their place, by F0411's key
    (``item_key``): a row listed replaces the kept row of its key, a new one is added, and a kept row the list does not
    give stays; in pay item order, as a whole list gives them."""
    given = {item_key(item) for item in listed}
    rows = [item for item in kept if item_key(item) not in given] + listed

    def order(item: dict[str, str]) -> tuple[tuple[int, Any], ...]:
        return tuple((0, int(part)) if part.isdigit() else (1, part) for part in item_key(item))

    return sorted(rows, key=order)


def _covered(covers: dict[str, list[str]], key: tuple[str, str, str], day: str, by_supplier: bool) -> None:
    """``covers`` widened by a pay item's G/L date, under its company and document type; nothing without both of
    them or a date that reads as one (the list then says no period it covers)."""
    if by_supplier or not ISO_DAY.fullmatch(day):
        return
    span = covers.setdefault(f"{key[0]}-{key[1]}-", [day, day])
    span[0], span[1] = min(span[0], day), max(span[1], day)


def voided_pay_items(items: list[dict[str, str]]) -> set[str]:
    """The pay items (``pay_item``) of a voucher's rows (also ``pay_ext``, ``adjusting_doc_type``, ``void_flag``,
    ``gross``: as read, blank where a list lacks them) voided in JD Edwards (INV-CRD-05): a row of it flagged void
    (``void_flagged``), or one with rows adjusting it whose own row is at 0.00 or, in a list without the void flag
    column (no ``void_flag`` in its rows), whose rows add up to 0.00. Oracle's guide: a void of a posted voucher sets
    the pay item's gross to 0.00 and keeps the reversal as an adjustment (adjusting document type PE); a list that
    kept the own row's gross adds up to 0.00 instead (B-3105), as does a gross cut to half kept as the own row at the
    new gross and a PE row of the change: with the column, its flag tells them apart (B-3116). An adjustment of a
    gross that is not 0.00 changed it (``kept_gross``). Read so by the voucher list and ``pilot-score``."""
    rows: dict[str, list[dict[str, str]]] = {}
    for item in items:
        rows.setdefault(item["pay_item"], []).append(item)
    voided = set()
    for number, own in rows.items():
        base = [item for item in own if not adjusting(item)]
        flagged = any(void_flagged(item) for item in own)
        summed = "void_flag" not in own[0] and not _gross(own)  # (rows adding up to 0.00: a void only without the flag)
        if flagged or (base and len(base) < len(own) and (not _gross(base) or summed)):
            voided.add(number)
    return voided


def void_flagged(item: dict[str, str]) -> bool:
    """A row's void flag set: any mark but N, 0, NO, FALSE (any letter case) or a blank, which an export may write for
    "not voided" (Oracle names the flag, not its code: J-11, B-3115)."""
    return item.get("void_flag", "").strip().upper() not in NOT_VOIDED


def voids_doubted(voided: int, vouchers: int) -> str:
    """What to check when more than half of a file's ``vouchers`` read as ``voided`` by its void flag column: a code
    for "not voided" read as a void would take them all off the register (B-3115); "" otherwise."""
    if voided * 2 <= vouchers:
        return ""
    return f"{voided:,} of {plural(vouchers, 'voucher')} read as voided: check the Void Flag column of the export."


def adjusting(item: dict[str, str]) -> bool:
    """A row adjusting a posted pay item (PE): one whose pay item extension is above 0, whatever its adjusting
    document type, which JD Edwards may stamp on the voucher's own row too (extension 0: B-3117); a row with no
    extension (a list without the column), by its adjusting document type (B-3097)."""
    if (item.get("pay_ext") or "").strip():
        return bool(parse_amount(item["pay_ext"]))
    return bool(item.get("adjusting_doc_type"))


def kept_gross(total: float, own: float) -> float:
    """A voucher's gross from the sum of its rows (``total``) and of its rows adjusting nothing (``own``): a gross
    changed after posting is its rows added up, unless that turns the bill to the other sign than its own rows, which
    then hold the new gross (Oracle's guide does not say which JD Edwards keeps: B-3105), or to 0.00 (a pay item the
    void flag says is not voided: B-3116)."""
    return own if own and (not total or (total < 0) != (own < 0)) else total


def _gross(items: list[dict[str, str]]) -> float:
    return round(sum(parse_amount(item["gross"]) or 0.0 for item in items), 2)


def _voucher(key: tuple[str, ...], items: list[dict[str, str]], known: dict[str, str],
             order: bool | None) -> dict[str, Any] | str:  # fmt: skip
    """One voucher of its pay items, or why it is left out (NO_INVOICE_NUMBER, NO_SUPPLIER, NO_AMOUNT, NOTHING,
    NO_FOREIGN: some of its pay items have a foreign amount and one has none, so their sum would be short)."""

    def first(field: str) -> str:
        return next((item[field] for item in items if item.get(field)), "")

    an8, number = first("an8"), first("invoice_number")
    master = known.get(an8.lstrip("0"), "")
    name = master or first("supplier_name")
    if not number:
        return NO_INVOICE_NUMBER
    if not name:
        return NO_SUPPLIER
    gross = [parse_amount(item["gross"]) for item in items]
    foreign = [parse_amount(item.get("foreign", "")) or 0.0 for item in items]
    if any(amount is None for amount in gross):
        return NO_AMOUNT
    in_foreign = any(foreign)
    if in_foreign and not all(amount or not own for amount, own in zip(foreign, gross, strict=True)):
        return NO_FOREIGN
    amounts = foreign if in_foreign else gross
    own = round(sum(a for a, item in zip(amounts, items, strict=True) if not adjusting(item)), 2)  # type: ignore[misc]
    total = kept_gross(round(sum(amounts), 2), own)  # type: ignore[arg-type]
    if not total:
        return NOTHING
    return {"key": "-".join(key), "document": key[2], "batch": first("batch"), "currency": first("currency").upper(),
            "vendor_name": name, "an8": an8, "invoice_number": number, "total": total,
            "invoice_date": iso_date(first("invoice_date"), order), "gl_date": iso_date(first("gl_date"), order),
            "named": bool(master), "in_foreign": in_foreign}  # fmt: skip


def vouchers_said(read: dict[str, Any]) -> str:
    """What ``vouchers_from_pay_items`` read, in plain words: the vouchers and their pay items, how their suppliers
    were named, the ones in another currency, what was left out and why, what the list could not tell, the period it
    covers (or that it may be cut short), and whether its amounts look written without their decimal point
    (``raw_amounts``: ``jde_raw.RAW_AMOUNTS``)."""
    said = f"{read['voids_doubted']} " if read.get("voids_doubted") else ""  # (first: B-3115)
    said += f"JD Edwards' voucher list: {plural(read['vouchers'], 'voucher')} read from "
    said += plural(read["pay_items"], "pay item")
    if read["added_up"]:
        said += f" ({plural(read['added_up'], 'voucher')} added up from more than one pay item)"
    named, listed = read["named"], read["vouchers"] - read["named"]
    by = [f"{named:,} named from the vendor master by their supplier number"] if named else []
    by += [f"{listed:,} by the name on the list (cut at 30 characters)"] if listed else []
    said += f". {', '.join(by)}." if by else "."
    for currency, count in read["foreign"].items():
        said += (f" {plural(count, 'voucher')} in {currency or 'another currency'}, by "
                 f"{'its' if count == 1 else 'their'} foreign amount.")  # fmt: skip
    for currency, count in read.get("domestic", {}).items():
        its, it = ("its", "it") if count == 1 else ("their", "they")
        said += (f" {plural(count, 'voucher')} in {currency} kept at {its} gross amount in Canadian dollars (the list "
                 f"gives no foreign amount): {it} will not match an invoice's {currency} total.")  # fmt: skip
    if read.get("by_supplier"):
        said += (" The list has no document company or document type column: a voucher is told by its document "
                 "number and its supplier.")  # fmt: skip
    if read.get("no_pay_ext"):  # (B-3097, B-3117: JD Edwards may stamp the adjusting type on the own row too)
        said += (" The list has no Pay Ext column, so a row adjusting a pay item (a void, or a gross changed after "
                 "posting) is told from the pay item's own row by its Adjust Doc Type alone, or taken for the pay "
                 "item listed twice: add Pay Ext (F0411 SFXE, the pay item extension) to the voucher report and load "
                 "it again.")  # fmt: skip
    out = [plural(read["totals_rows"], "totals row")] if read["totals_rows"] > 1 else []
    out = ["the totals row"] if read["totals_rows"] == 1 else out
    out += [f"{plural(vouchers, 'voucher')} {why} ({plural(items, 'pay item')})"
            for why, (vouchers, items) in read["skipped"].items()]  # fmt: skip
    if read.get("repeated"):
        out.append(f"{plural(read['repeated'], 'pay item')} listed twice (counted once)")
    if read.get("voided_items"):
        its = "its voucher kept without it" if read["voided_items"] == 1 else "their vouchers kept without them"
        out.append(f"{plural(read['voided_items'], 'pay item')} voided in JD Edwards ({its})")
    said += (f" Left out: {'; '.join(out)}." if out else "") + _period_said(read)
    return said + (f" {jde_raw.RAW_AMOUNTS}" if read.get("raw_amounts") else "")


def _period_said(read: dict[str, Any]) -> str:
    """The period a voucher list covers, by the G/L dates of its own rows, said when its totals row is the sum of
    its rows (so the file is whole). A voucher it shows at 0.00 always leaves the register; one of that period it no
    longer shows leaves only when the person says the grid was not filtered (by supplier, batch or pay status: the
    file cannot tell). A list that may be cut short takes nothing off by its absence (B-2164)."""
    covers = read.get("covers") or {}
    if not covers:
        return ""
    if not read.get("complete"):
        return (" Its totals row is missing or is not the sum of its rows, so the file may be cut short: a voucher it "
                "does not show is never taken off the list.")  # fmt: skip
    spans = [f"company {prefix.split('-')[0]} {prefix.split('-')[1]}, G/L dates {first} to {last}"
             for prefix, (first, last) in sorted(covers.items())]  # fmt: skip
    return f" It covers {'; '.join(spans)} (its own rows' dates; its totals row adds up)."
