"""The JD Edwards E1 settings (Settings → JD Edwards E1): what they are and their choices (``JdeSettings``), reading
and saving them (``load``, ``save``), what stops any export (``settings_problems``), whether JD Edwards is the
export in use (``in_use``, ``show``), and the G/L date they give a voucher in the open period (``gl_date_of``,
``period_problem``). The other ``jde_*.py`` modules start from here (D-222).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from ..coding.po import JDE_CANCELLED, SUBCONTRACT, Statuses
from ..coding.tax import OUTSIDE_CANADA, PROVINCES, regime_on
from ..core.headers import jde_names
from ..core.keys import company_code
from ..core.memory import refresh_vendor_key
from ..core.parsing import parse_date
from ..core.safe import parse_amount
from ..core.tax_setup import TaxRateTable, supplier_number
from ..core.ui import plural
from .jde_formats import _date, from_julian
from .statements import date_part, orders_of, reads_two_ways, two_ways, two_ways_said

SETTING_KEY = "jde_e1"
FORMAT = "jde"
EXPORT_FORMAT = "export_format"  # the setting: the format the Exports page opens on (the last batch's)
# The formats of a batch whose vouchers go into JD Edwards: loaded as Z-files, or typed from the keying sheet
# (``jde_keying.FORMAT``, D-210). What JD Edwards does with a voucher (the PST it accrues itself) holds for both.
FORMATS = (FORMAT, "jde_keying")

AMOUNT_GROSS, AMOUNT_TAX, AMOUNT_GL = "gross", "tax", "gl"
AMOUNT_MODES = {
    AMOUNT_GL: "Tax coded to G/L accounts: the tax goes on its own G/L lines to your tax accounts, E1 computes none "
    "(VLAG, code E, no tax area)",
    AMOUNT_GROSS: "Gross amount only (VLAG): E1 calculates the tax from the tax area",
    AMOUNT_TAX: "Taxable / non-taxable / tax amounts (VLATXA, VLATXN, VLSTAM): the tax printed on the invoice",
}
# Saved settings from before D-93 (no amount mode in them, or one not known): what they were, the gross amount only.
SAVED_DEFAULT_MODE = AMOUNT_GROSS
IMPLIED, POINT = "implied", "point"
DECIMAL_MODES = {IMPLIED: "Implied decimals ($5.50 → 550)", POINT: "Decimal point ($5.50 → 5.50)"}
ACCOUNT_ANI, ACCOUNT_COLUMNS = "ani", "columns"
ACCOUNT_MODES = {
    ACCOUNT_ANI: "One account field (VNAM = 2, VNANI = BU.Object.Subsidiary)",
    ACCOUNT_COLUMNS: "Separate columns (VNMCU, VNOBJ, VNSUB)",
}
SEQUENTIAL, MATCH_HEADER = "sequential", "match_header"

LINE_NUMBERING = {
    SEQUENTIAL: "Sequential: one pay item (VLEDLN 1), distribution lines 1, 2, 3…",
    MATCH_HEADER: "Match header: one pay item per distribution line (VNEDLN = VLEDLN)",
}
GL_DATE_INVOICE, GL_DATE_EXPORT = "invoice", "export"
GL_DATES = {GL_DATE_INVOICE: "The invoice date", GL_DATE_EXPORT: "The day the batch is exported"}
# A G/L date before the open period (D-182): moved to its first day (said, and confirmed by the go-ahead), or held.
CLOSED_MOVE, CLOSED_HOLD = "move", "hold"
CLOSED_PERIODS = {CLOSED_MOVE: "Move its G/L date to the first day of the open period",
                  CLOSED_HOLD: "Hold the invoice back"}  # fmt: skip
# What the two remarks of a voucher carry (D-210): AP Coder's references (as before), or the remarks a person types.
REMARKS_REFERENCE, REMARKS_TYPED = "reference", "typed"
REMARKS = {
    REMARKS_REFERENCE: "The pay item: AP Coder's invoice number (AP Coder #12); each G/L line: the invoice number",
    REMARKS_TYPED: "The pay item: the first line's remark; each G/L line: its own remark, as typed by hand",
}
# A PO-matched voucher's charge the PO has no line for (freight, a fuel surcharge, an environmental fee, D-265): held
# for a person to match by hand (as before), or keyed as a G/L line of its own on an account chosen here.
# A subcontract's progress billing (D-273): what JD Edwards' Voucher Match works the tax out of on a row that retains
# part of its amount, as its Retainage tab's Taxes processing option (P4314) has it: the whole amount matched (blank)
# or the amount less the retained, the tax on the holdback left for its release (1).
RETAINAGE_TAX_WHOLE, RETAINAGE_TAX_NET = "whole", "net"
RETAINAGE_TAXES = {
    RETAINAGE_TAX_WHOLE: "On the whole amount matched, the holdback included (Taxes blank)",
    RETAINAGE_TAX_NET: "On the amount less the retained: the holdback's tax when it is released (Taxes 1)",
}
CHARGES_HOLD, CHARGES_GL = "hold", "gl"
PO_CHARGES = {
    CHARGES_HOLD: "Hold the voucher for a person to match by hand",
    CHARGES_GL: "Add each as its own G/L line, with its tax, on this account",
}
# What an invoice on a purchase order is matched to in JD Edwards (D-281): its PO lines (2-way, Receipt Line left blank:
# the pilot tester's), its quantity received not checked, as JD Edwards' exports give 0 received on a line nothing was
# received on through it; or the receipts (3-way), the quantity billed held against what was received.
MATCH_PO_LINES, MATCH_RECEIPTS = "po_lines", "receipts"
PO_MATCH_TO = {MATCH_PO_LINES: "PO lines (2-way)", MATCH_RECEIPTS: "Receipts (3-way)"}
# A US company's invoice (one not checked for Canadian tax, D-267), its tax as keyed on the voucher (D-312): held for a
# person to confirm, the tax kept as charged in the expense with the exempt code (as before); or keyed, the sales tax
# charged as the voucher's tax (code S) and an invoice charging none flagged for use tax (code U).
US_TAX_HELD, US_TAX_KEYED = "held", "keyed"
US_TAX = {US_TAX_HELD: "Held for a person to confirm it (as before)",
          US_TAX_KEYED: "Keyed on the voucher: its sales tax, or use tax due"}  # fmt: skip
# Seconds more than a voucher's wait before a lost answer's "not there" is believed (``JdeSettings.resend_seconds``).
RESEND_MARGIN = 60.0
PAID = "P"  # JD Edwards' pay status of a paid voucher (UDC 00/PS, J-59): never sent (``settings_problems``, J-19)
# What the settings carry that is read with them, never saved: report 9's currencies, F4008's tax areas, the supplier
# master's companies of the group and G/L offset classes.
NOT_SAVED = ("company_currencies", "tax_areas", "group_suppliers", "gl_offsets", "due_from_supplier")

PST_PROVINCES = ("BC", "SK", "MB")
HST_PROVINCES = ("ON", "NB", "NL", "NS", "PE")


@dataclass
class TaxArea:
    tax_area: str
    code: str


def default_tax_map() -> dict[str, TaxArea]:
    """Province of supply → (tax area, explanation code). The area names are placeholders: each E1
    customer names its tax areas (F4008) its own way."""
    out: dict[str, TaxArea] = {}
    for p in PROVINCES:
        if p in HST_PROVINCES:
            out[p] = TaxArea(f"{p}-HST", "V")
        elif p == "QC":
            out[p] = TaxArea("QC-GSTQST", "V")
        elif p in PST_PROVINCES:
            out[p] = TaxArea(f"{p}-GSTPST", "C")
        else:  # AB and the territories: GST only
            out[p] = TaxArea(f"{p}-GST", "V")
    out[OUTSIDE_CANADA] = TaxArea("", "")
    return out


# JD Edwards' tax areas (F4008), loaded on JD Edwards files (D-266) and compared with ``tax_map``: kept whole in a
# setting, {area: {"description", "rate", "eras"}}, each row of the area by its dates (``tax_area_table``, D-342), its
# "rate" kept for an older AP Coder gone back to (B-3087); one saved before, {area: {"description", "rate"}}, still
# reads (``area_in_force``).
TAX_AREAS_SETTING = "jde_tax_areas"


def _ta(*items: str) -> tuple[str, ...]:
    return jde_names("F4008", "TA", *items)


# Its columns: the build sheet's titles, the data dictionary's, the fields. The effective date is EFTJ and the expiry
# EFDJ, the description TAXA (B-3073; DL01 as a pull may name it). A line 3 to 5 marked VAT Expense (Oracle's data item
# TT3; the others TT1, TT2, TT4 and TT5) holds the share of the tax not recoverable (D-343); a mark on line 1 or 2, or
# other than ``VAT_EXPENSE`` and blank, is one AP Coder can't read (J-80, B-3373).
TAX_AREA_ALIASES: dict[str, tuple[str, ...]] = {
    "area": ("Tax Rate/Area", "Tax Area", *_ta("TXA1")),
    "description": ("Description", "Tax Area Description", "Description - Tax Area", *_ta("TAXA"), *_ta("DL01")),
    **{f"authority{n}": (f"Tax Authority {n}", f"Tax Auth {n}", *_ta(f"TA{n}")) for n in range(1, 6)},
    **{f"rate{n}": (f"Tax Rate {n}", *_ta(f"TXR{n}")) for n in range(1, 6)},
    "effective": ("Effective Date", "Date - Effective", *_ta("EFTJ")),
    "expired": ("Expired Date", "Date - Expired", "Expiration Date", *_ta("EFDJ")),
    **{f"vat_expense{n}": (f"VAT Expense {n}", *_ta(f"TT{n}")) for n in range(1, 6)},
}  # fmt: skip
TAX_AREA_NEEDS = ("area", "rate1")
RATE_FIELDS = tuple(f"rate{n}" for n in range(1, 6))
VAT_EXPENSE = ("R", "Y", "1")  # a line's VAT Expense marked (P4008's check box): its rate is not part of the area's


# A pull straight from F4008 writes each rate as the table keeps it, without its decimal point (J-67): 5000 for 5.000%.
# A file whose every rate is above 100, which no percent is (J-03), is read with three decimals (J-68) and said so; one
# where only some are leaves those rows out, said, never kept as a rate of 5000% (B-3224).
RATE_DECIMALS = 3
RAW_RATES = ("The tax rates of this file are all above 100, which no percent is: they are written as JD Edwards' table "
             "keeps them, without their decimal point, as a pull straight from the tables writes them. They were read "
             f"with {RATE_DECIMALS} decimals (5000 as 5.000%): check one area's rate against JD Edwards (P4008) before "
             "relying on them.")  # fmt: skip


def _rates_raw(rates: Iterable[float]) -> bool:
    """Whether a tax areas file's rates (each line's, every row's) are written without their decimal point: every one
    that is not 0 is above 100 (J-67)."""
    given = [rate for rate in rates if rate]
    return bool(given) and all(rate > 100 for rate in given)


def raw_rates_said(table: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """What the tax areas loaded (``tax_area_table``'s) say of rates read without their decimal point: ``RAW_RATES``
    when they were, else []."""
    return [RAW_RATES] if any(row.get("raw_rates") for row in table.values()) else []


TAX_AREA_DATES = ("effective", "expired")
_JULIAN = re.compile(r"\d{5,6}(?:\.0+)?")  # (a CYYDDD as the table keeps it, J-01: 127274; 127274.0 from a sheet)


def _julian(text: str) -> dt.date | None:
    """The date of JD Edwards' own CYYDDD (127274: 1 October 2027, J-01), None when ``text`` is not one."""
    if not _JULIAN.fullmatch(text) or not 1 <= int(float(text)) % 1000 <= 366:
        return None
    day = from_julian(int(float(text)))
    return day if day and day.year == 1900 + int(float(text)) // 1000 else None


def _date_columns(records: list[dict[str, Any]], columns: dict[str, str]) -> dict[str, bool | None | str]:
    """How each date column of F4008's rows writes its dates: "julian" when every date of it is a CYYDDD (J-01),
    else its order as the other readers tell it (``statements.orders_of``: its own dates, else the file's other date
    column; None when nothing tells, B-3156)."""
    fields = [f for f in TAX_AREA_DATES if f in columns]
    found: dict[str, bool | None | str] = dict(orders_of(records, columns, fields))
    for f in fields:
        texts = [t for r in records if (t := date_part(r.get(columns[f]))) and t != "0"]
        if texts and all(_julian(t) for t in texts):
            found[f] = "julian"
    return found


def _day(text: Any, order: bool | None | str = None) -> str | None:
    """A date of F4008 as the table keeps it (YYYY-MM-DD; "" for none), None for one that does not read one way.
    ``order``: how its column writes its dates (``_date_columns``)."""
    text = date_part(text)
    if not text or text == "0":  # (JD Edwards' own no date)
        return ""
    day = _julian(text) if order == "julian" else parse_date(text, day_first=order if order != "julian" else None)
    return day.isoformat() if day else None


def tax_area_dates_said(records: list[dict[str, Any]], columns: dict[str, str]) -> list[str]:
    """What F4008's rows say of a date column whose rows were left out (``tax_area_table``): one of dates that read
    two ways that nothing tells the order of (``statements.two_ways_said``), and one with a date that does not read
    as a date; [] when every date reads."""
    orders = _date_columns(records, columns)
    said = []
    if unread := two_ways(records, columns, {f: o for f, o in orders.items() if o != "julian"}):
        said.append(two_ways_said(unread))
    for f, order in orders.items():
        bad = next((text for r in records if _day(text := str(r.get(columns[f]) or "").strip(), order) is None
                    and not reads_two_ways(text)), "")  # fmt: skip
        if bad:
            said.append(f"A date of {columns[f]} ({bad}) does not read as a date: the rows with such a date were "
                        "left out, so their rates are not used. Export the dates as year-month-day and load the file "
                        "again.")  # fmt: skip
    return said


def tax_area_rates_said(records: list[dict[str, Any]], columns: dict[str, str]) -> list[str]:
    """What F4008's rows say of rates written without their decimal point (J-67): ``RAW_RATES`` when every rate is
    (``tax_area_table`` read them with three decimals: decided by the rows it keeps, B-3248), or the rows left out
    when only some are; [] for neither."""
    if said := raw_rates_said(tax_area_table(records, columns)[0]):
        return said
    rated = [(str(r.get(columns.get("area", "")) or "").strip().upper(),
              [parse_amount(str(r.get(columns[f]) or "")) or 0.0 for f in RATE_FIELDS if f in columns])
             for r in records]  # fmt: skip
    if not (high := [area for area, rates in rated if any(rate > 100 for rate in rates)]):
        return []
    return [f"{plural(len(high), 'row')} {'has' if len(high) == 1 else 'have'} a tax rate above 100 "
            f"({', '.join(dict.fromkeys(high))}), which no percent is, beside rates that read as percents: those rows "
            "were left out, so their rates are not used. Export the rates as JD Edwards shows them (5.000 for 5%) "
            "and load the file again."]  # fmt: skip


def tax_area_table(records: list[dict[str, Any]], columns: dict[str, str],
                   today: dt.date | None = None) -> tuple[dict[str, dict[str, Any]], int]:  # fmt: skip
    """(the tax areas: {area: {"description": its latest row's, "rate": the rate an older AP Coder reads (of the row
    in force ``today``, else of its latest row: it reads ``row["rate"]``, B-3087), "eras": its rows by the date each
    takes effect, each {"effective", "expired" (YYYY-MM-DD, "" for none), "rate" (its lines added up, a percent),
    "rates", "authorities" (each line's, to the last one given), and when it has one "not_recoverable" (the share of
    its tax its lines marked VAT Expense keep in the expense, a percent, left out of "rate", D-343), and "unread"
    ([line, mark] of a mark on line 1 or 2, or other than ``VAT_EXPENSE``: J-80)}}}, how many rows
    were left out: no area, or no rate that reads) of the F4008 export's rows under ``columns`` ({field: header}). A row
    given again with the same dates: the later one. The row in force on a day: ``area_in_force`` (D-342). A rate is a
    percent, as F4008 keeps it (5.000 is 5%); a file whose every rate is under 1 is read as fractions (.05 for 5%: a
    sheet formatted as percents, B-3074), and one whose every rate is above 100 as written without its decimal point
    (5000 for 5%: a pull straight from the table, J-67), each area then marked "raw_rates"; a row with a rate above 100
    in a file whose other rates read as percents is left out (``RAW_RATES``, ``tax_area_dates_said``)."""
    found: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    described: dict[str, tuple[str, str]] = {}
    left = 0
    orders = _date_columns(records, columns)
    for record in records:
        cell = {f: "" if record.get(h) is None else str(record.get(h)).strip() for f, h in columns.items()}
        lines = [(cell.get(f"authority{n}", ""), cell.get(f"rate{n}", "")) for n in range(1, 6)]
        while lines and not any(lines[-1]):
            lines.pop()
        rates = [parse_amount(rate) if rate else 0.0 for _authority, rate in lines]
        if not cell.get("area") or not any(rate for _authority, rate in lines) or None in rates:
            left += any(cell.values())
            continue
        dates = [_day(cell.get(f), orders.get(f)) for f in TAX_AREA_DATES]
        if None in dates:  # (a date that does not read: the row is left out and said, never one with no date)
            left += 1
            continue
        if all(dates) and dates[0] > dates[1]:  # (its dates the wrong way round: the earlier takes effect, B-3073)
            dates.reverse()
        marks = {n: cell.get(f"vat_expense{n}", "").upper() for n in range(1, 6)}
        marked = [n for n in range(3, 6) if marks[n] in VAT_EXPENSE]
        era = {"effective": dates[0], "expired": dates[1], "rate": 0.0, "rates": [rate or 0.0 for rate in rates],
               "authorities": [authority for authority, _rate in lines], "expense": marked}  # fmt: skip
        if unread := [[n, m] for n, m in marks.items() if m and (n < 3 or m not in VAT_EXPENSE)]:
            era["unread"] = unread  # (a mark JD Edwards' form doesn't have: what it means can't be told, J-80)
        area = cell["area"].upper()
        found.setdefault(area, {})[(era["effective"], era["expired"])] = era
        if area not in described or described[area][0] <= era["effective"]:
            described[area] = (era["effective"], cell.get("description", ""))
    raw = _rates_raw(rate for eras in found.values() for era in eras.values() for rate in era["rates"])
    for area, eras in list(found.items()):  # (a rate above 100 beside percents reads no way: the row is left out)
        for key in [key for key, era in eras.items() if not raw and any(rate > 100 for rate in era["rates"])]:
            del eras[key]
            left += 1
        if not eras:
            del found[area]
    every = [rate for eras in found.values() for era in eras.values() for rate in era["rates"]]
    scale = 10**-RATE_DECIMALS if raw else 100 if any(every) and all(rate < 1 for rate in every) else 1
    for era in (era for eras in found.values() for era in eras.values()):
        era["rates"] = [round(rate * scale, 4) for rate in era["rates"]]
        marked = era.pop("expense")
        kept = [rate for n, rate in enumerate(era["rates"], 1) if n in marked]
        era["rate"] = round(sum(era["rates"]) - sum(kept), 4)
        if any(kept):
            era["not_recoverable"] = round(sum(kept), 4)
    table = {area: {"description": described[area][1], "eras": [eras[key] for key in sorted(eras)],
                    **({"raw_rates": True} if raw else {})} for area, eras in found.items()}  # fmt: skip
    today = today or dt.date.today()
    for row in table.values():  # (gone back to an older build, it reads the area's own rate: B-3087)
        row["rate"] = (area_in_force(row, today) or row["eras"][-1])["rate"]
    return table, left


def merged_area(kept: Mapping[str, Any], pulled: dict[str, Any], today: dt.date | None = None) -> dict[str, Any]:
    """A tax area of a refresh (``tax_area_table``'s ``pulled``) merged into the same area kept, by F4008's key
    (J-95): each row pulled takes the place of the kept row of its expiry date, a new one is added, the kept rows of
    other dates stay. Its description is that of its latest row; an area kept before its rows were kept by date takes
    the pulled one's whole."""
    if "eras" not in kept:
        return pulled
    expiring = {era["expired"] for era in pulled["eras"]}
    eras = sorted([*(era for era in kept["eras"] if era.get("expired") not in expiring), *pulled["eras"]],
                  key=lambda era: (era.get("effective", ""), era.get("expired", "")))  # fmt: skip
    latest = max((era.get("effective", "") for era in kept["eras"]), default="")
    newer = max(era["effective"] for era in pulled["eras"]) >= latest
    row = {**pulled, "description": pulled["description"] if newer else kept.get("description", ""), "eras": eras}
    row["rate"] = (area_in_force(row, today or dt.date.today()) or eras[-1])["rate"]
    return row


def area_in_force(row: Mapping[str, Any], on: dt.date) -> Mapping[str, Any] | None:
    """The row of a tax area (``tax_area_table``'s) in force on ``on``: of the rows whose dates take that day in, the
    one that took effect last; None when none does. An area saved before its rows were kept by date
    ({"description", "rate"}) is one row, always in force."""
    if "eras" not in row:
        return row
    found = None
    for era in row["eras"]:  # (by the date each takes effect: the last that takes the day in took effect last)
        start, end = parse_date(era.get("effective") or ""), parse_date(era.get("expired") or "")
        if (start is None or start <= on) and (end is None or on <= end):
            found = era
    return found


def and_joined(items: list[str]) -> str:
    """``items`` in words: "AB", "AB and YT", "AB, NT and YT"."""
    return " and ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)


def tax_areas_compared(table: Mapping[str, Mapping[str, Any]], settings: JdeSettings,
                       rates: TaxRateTable | None = None, on: dt.date | None = None) -> list[str]:  # fmt: skip
    """What JD Edwards' tax areas (``tax_area_table``) say of the ones Settings gives each province (``tax_map``) on
    ``on`` (today when None), a line for each area and what is found, naming the provinces whose rows hold it
    (B-3447): an area JD Edwards does not have, or has not in force that day, or whose rates add up to another rate
    than the provinces' taxes; and one that keeps a share of its tax in the expense (its lines marked VAT Expense,
    D-343); the GST-only and meals tax areas JD Edwards does not have, each said of its own box (B-3361). The PST use
    tax areas: ``jde_tax_areas.areas_compared``."""
    rates, on = rates or TaxRateTable.load(), on or dt.date.today()
    said = []
    found: dict[tuple[str, ...], list[str]] = {}  # (what is found, the area, its rate): the provinces holding it
    dues: dict[tuple[str, ...], dict[str, list[str]]] = {}  # (of an area that adds up to another rate) {due: provinces}
    for province, area in sorted(settings.tax_map.items()):
        if not area.tax_area or province == OUTSIDE_CANADA:
            continue
        row = table.get(area.tax_area.strip().upper())
        if row is None:
            found.setdefault(("missing", area.tax_area), []).append(province)
            continue
        era = area_in_force(row, on)
        if era is None:
            found.setdefault(("not in force", area.tax_area), []).append(province)
            continue
        due = 100 * sum(rates.rate_for(t, province, on) or 0.0 for t in regime_on(province, on, rates))
        if due and abs(era["rate"] - due) > 0.005:
            found.setdefault(key := ("adds up", area.tax_area, f"{era['rate']:g}"), []).append(province)
            dues.setdefault(key, {}).setdefault(f"{due:g}", []).append(province)
        if era.get("not_recoverable"):
            found.setdefault(("expense", area.tax_area, f"{era['not_recoverable']:g}"), []).append(province)
    for key, provinces in found.items():  # (in the order of the first province each is said of)
        (what, area, *rate), rows, one = key, and_joined(provinces), len(provinces) == 1
        if what == "missing":
            said.append(f"{rows}: the tax area {area} in Settings is not one of JD Edwards' tax areas: a voucher on it "
                        f"is held until {rows if one else 'each'} is given one of them (Use JD Edwards' tax areas, "
                        "then Save the tax areas).")  # fmt: skip
        elif what == "not in force":
            said.append(f"{rows}: the tax area {area} in Settings is not in force in JD Edwards on {on}: a voucher on "
                        "it dated then is held to key by hand.")  # fmt: skip
        elif what == "adds up":
            each = dues[key]
            if one:
                taxes = f"{rows}'s taxes to {next(iter(each))}%"
            elif len(each) == 1:
                taxes = f"their taxes to {next(iter(each))}%"
            else:  # (each due rate with its provinces)
                taxes = "their taxes to " + and_joined([f"{due}% ({and_joined(ps)})" for due, ps in each.items()])
            said.append(f"{rows}: the tax area {area} adds up to {rate[0]}% in JD Edwards, and {taxes}.")
        else:
            said.append(f"{rows}: the tax area {area} keeps {rate[0]}% of its tax in the expense in JD Edwards (VAT "
                        "Expense), not recovered.")  # fmt: skip
    then = "is given one of them (Use JD Edwards' tax areas, then Save the tax areas)."
    if settings.gst_only_area and settings.gst_only_area.strip().upper() not in table:  # (each its own box: B-3361)
        said.append(f"The GST-only tax area {settings.gst_only_area} in Settings is not one of JD Edwards' tax areas: "
                    f"a voucher of the GST alone on it is held until the GST-only tax area {then}")  # fmt: skip
    for province, area in sorted(settings.meals_areas.items()):
        if area and area.strip().upper() not in table:
            said.append(f"{province}: the meals tax area {area} in Settings is not one of JD Edwards' tax areas: an "
                        f"invoice all of meals goes on {province}'s tax area, the half not claimable on its G/L lines, "
                        f"until the {province} meals tax area {then}")  # fmt: skip
    return said


# Payment terms → JD Edwards payment terms code (VLPTC, D-91): example rows, offered pre-filled in Settings → JD Edwards
# E1 until the pilot tester saves the table, each to check against the company's own codes (P0014 / F0014).
EXAMPLE_TERMS_CODES = {
    "Due on receipt": "Z", "Net 10": "N10", "Net 15": "N15", "Net 30": "N30", "Net 45": "N45", "Net 60": "N60",
    "Net 90": "N90", "1/10 Net 30": "110", "2/10 Net 30": "210", "Net 30 EOM": "E30",
}  # fmt: skip


@dataclass
class GlMap:
    """AP Coder GL code (+ cost center, blank = any) → E1 business unit / object / subsidiary. A blank
    BU or object is filled by the default rule (BU = cost center or default BU, object = GL code, or the object
    and the subsidiary of a GL code "object.subsidiary", D-209)."""

    gl_code: str
    cost_center: str = ""
    bu: str = ""
    obj: str = ""
    sub: str = ""
    sbl: str = ""
    sblt: str = ""


@dataclass
class JdeSettings:
    company: str = "00001"
    user: str = "APCODER"
    document_type: str = "PV"
    credit_document_type: str = ""  # blank: credit notes use the document type above (negative amounts)
    # A subcontract's progress billing's document type, VLDCT and VNDCT (J-13, J-14: Voucher Match's processing option
    # decides it, each company's own); blank: the document type above, as before.
    progress_document_type: str = ""
    batch_prefix: str = "APC"
    amount_mode: str = AMOUNT_GL  # a new setup (D-93); saved settings keep theirs (``from_json``)
    decimals: str = IMPLIED
    account_mode: str = ACCOUNT_ANI
    line_numbering: str = SEQUENTIAL
    po_matched: bool = False
    po_extra_columns: dict[str, str] = field(default_factory=lambda: {"VLATFLG": "", "VLPSTE": ""})
    po_document_type: str = "OP"
    po_company: str = ""  # blank: the company above
    send_po_reference: bool = True
    po_charges: str = CHARGES_HOLD  # a charge not on the purchase order (D-265)
    po_charge_account: str = ""  # its account with CHARGES_GL: BU.Object.Subsidiary ("freight in")
    # A subcontract's progress billing keyed with each row's Retained Amount (D-273): off, it is held for a person,
    # until the JD Edwards team confirms how Voucher Match is set up for them; and the base its tax is worked out on.
    po_subcontracts: bool = False
    retainage_tax: str = RETAINAGE_TAX_WHOLE
    po_match_to: str = MATCH_PO_LINES  # 2-way or 3-way (D-281)
    # The last statuses that close a PO line beside its next status 999: JD Edwards' 980 (cancelled) and the company's
    # own close and cancel statuses (UDC 40/AT, its order activity rules), read with report 6 (gate PO-LIN-27); none
    # typed: 980 (B-3093).
    po_closed_statuses: list[str] = field(default_factory=lambda: [JDE_CANCELLED])
    # The next statuses of a PO line whose order waits for an approval (the company's own, UDC 40/AT; none by
    # default): an invoice billing it is warned on (PO_ON_HOLD).
    po_approval_statuses: list[str] = field(default_factory=list)
    # The order types whose orders are subcontracts holding back retainage (UDC 00/DT): JD Edwards' OS and a company's
    # own typed beside it; none typed: OS.
    po_subcontract_types: list[str] = field(default_factory=lambda: [SUBCONTRACT])
    domestic_currency: str = "CAD"
    currencies: list[str] = field(default_factory=lambda: ["CAD", "USD"])
    header_bu: str = ""
    pay_status: str = "A"
    payment_terms_code: str = ""  # the code for terms not in ``terms_codes``; blank: E1 takes the supplier's terms
    # The meaning of the printed terms (``terms.terms_key``: "Net 30", "2/10 Net 30"...) → the company's code (D-91).
    terms_codes: dict[str, str] = field(default_factory=dict)
    # The terms code of a voucher from a company of the group, as JD Edwards' supplier master marks them
    # (``Store.intercompany``, D-353): its terms whatever the invoice prints (J-47, company practice). "": its terms
    # as any supplier's.
    intercompany_terms_code: str = ""
    send_due_date: bool = True
    remarks: str = REMARKS_REFERENCE  # VLRMK and VNEXR
    gl_date: str = GL_DATE_INVOICE
    # JD Edwards' open period (D-182, R5): G/L dates from ``open_from`` to ``open_to`` (blank: no end) take postings;
    # one before it is in a closed period (``closed_period``: moved or held), one after it is held. Blank: not checked.
    open_from: str = ""
    open_to: str = ""
    closed_period: str = CLOSED_MOVE
    # Posting through the API (D-182): how long a voucher's request may take (R04110ZA runs in it), how long one run
    # may send, and how long after a send's answer was lost JDE's "not there" is believed (it may still be making it):
    # sent again only after that, and never sooner than a voucher's wait and ``RESEND_MARGIN`` (``resend_seconds``).
    voucher_timeout: float = 120.0
    post_minutes: float = 60.0
    resend_minutes: float = 10.0
    default_bu: str = ""
    bu_from_cost_center: bool = True
    use_default_rule: bool = True
    gl_map: list[GlMap] = field(default_factory=list)
    tax_map: dict[str, TaxArea] = field(default_factory=default_tax_map)
    self_assessed_code: str = "B"
    exempt_code: str = "E"
    # {PST province: the tax area that holds its PST alone} (D-362): a supply there charged nothing, the PST owed on
    # every line, goes with the use tax code (U) on it, JD Edwards accruing the PST (J-35). None: the exempt code, the
    # PST booked from the Self-assessment report.
    pst_use_tax_areas: dict[str, str] = field(default_factory=dict)
    # The tax area that holds the GST alone (D-368): a voucher whose pay item carries the GST alone, on an area that
    # holds more (the PST or the QST too, or the HST), goes with code V on it. "": none, such a voucher goes as before.
    gst_only_area: str = ""
    # {province: the tax area its meals go on} (D-372): an area of one rate line that keeps 50% in the expense on its
    # VAT Expense line (J-04, J-37), so a voucher all of meals goes with the full tax and JD Edwards keeps the half
    # (VLNRTA). None: the half stays in the G/L lines, the tax amount the claimable half (D-90).
    meals_areas: dict[str, str] = field(default_factory=dict)
    dist_tax_columns: bool = False
    # Send each voucher's supplier's own G/L offset class (F0401 APC, as the supplier master loaded gives it) in a VLGLC
    # column of F0411Z1 (J-45): what Standard Voucher Entry defaults. Off: no column, as before (whether R04110ZA takes
    # a blank VLGLC from the supplier is the JD Edwards team's to confirm).
    send_gl_offset: bool = False
    an8_overrides: dict[str, str] = field(default_factory=dict)  # vendor key → address number
    # Pay from account code (our bank accounts, D-66) → VLGLBA, the G/L bank account E1 pays the voucher from, as the
    # JDE team gives it (E1 keeps the short account ID there). Empty: no VLGLBA column, E1 takes the AAI PB bank.
    bank_glba: dict[str, str] = field(default_factory=dict)
    answers: dict[str, str] = field(default_factory=dict)  # the JDE team's answers that are not settings (worksheet)
    # With several companies (D-267): {company: "on" or "off"}, its Canadian tax checks turned on or off whatever
    # report 9 says (none: worked out, ``companies.canadian``).
    company_tax: dict[str, str] = field(default_factory=dict)
    # JD Edwards' companies' currencies, {company: currency, "" none given} (report 9: ``companies.companies``): read
    # with the settings (``load``), never saved; a company's own is its vouchers' domestic currency (``domestic_of``).
    company_currencies: dict[str, str] = field(default_factory=dict)
    # JD Edwards' tax areas as loaded on JD Edwards files (F4008, ``TAX_AREAS_SETTING``: ``tax_area_table``'s): read
    # with the settings (``load``), never saved; what an area holds on a day: ``jde_tax_areas`` (D-367).
    tax_areas: dict[str, Any] = field(default_factory=dict)
    # {supplier number, as JD Edwards' number: why} of the companies of the group JD Edwards' supplier master marks
    # (``Store.intercompany_suppliers``): read with the settings while ``intercompany_terms_code`` is set (``load``),
    # never saved.
    group_suppliers: dict[str, str] = field(default_factory=dict)
    # {supplier number, as JD Edwards' number: its G/L offset class} of the supplier master loaded
    # (``Store.supplier_offsets``): read with the settings while ``send_gl_offset`` is on (``load``), never saved.
    gl_offsets: dict[str, str] = field(default_factory=dict)
    # The due date from the supplier's own terms (Settings → Review, ``Store.due_from_supplier``, D-406): a standard
    # voucher goes with neither a terms code nor a due date. Read with the settings (``load``), never saved.
    due_from_supplier: bool = False
    # With several companies (D-301): {company: {"open_from", "open_to", "default_bu", "header_bu": its own,
    # "bank_glba": {Pay from code: its VLGLBA}}}, only what is set; its vouchers take them, else the values above
    # (``of_company``).
    company_values: dict[str, dict[str, Any]] = field(default_factory=dict)
    # A US company's tax (D-312): how it is keyed (``US_TAX``), for every company not checked for Canadian tax and
    # {company: its own}; the explanation codes of a sales tax charged and of a use tax due; and {tax area: its rate,
    # a percent} for the use tax worked out (none given: no amount, JD Edwards' to work out).
    us_tax: str = US_TAX_HELD
    company_us_tax: dict[str, str] = field(default_factory=dict)
    sales_tax_code: str = "S"
    use_tax_code: str = "U"
    use_tax_rates: dict[str, float] = field(default_factory=dict)

    def to_json(self) -> str:
        saved = asdict(self)
        for name in NOT_SAVED:  # (report 9's, F4008's, the supplier master's: read with the settings, never saved)
            saved.pop(name)
        return json.dumps(saved, sort_keys=True)

    @classmethod
    def from_json(cls, text: str | None) -> JdeSettings:
        """Saved settings; anything missing or unreadable falls back to the default."""
        try:
            data = json.loads(text or "{}")
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        base = cls()
        known = set(asdict(base)) - set(NOT_SAVED)
        values: dict[str, Any] = {k: v for k, v in data.items() if k in known and k not in ("gl_map", "tax_map")}
        out = cls(**{**{k: getattr(base, k) for k in known if k not in ("gl_map", "tax_map")}, **values})
        out.gl_map = [
            GlMap(**{k: str(r.get(k) or "") for k in GlMap.__dataclass_fields__})
            for r in data.get("gl_map") or []
            if isinstance(r, dict) and r.get("gl_code")
        ]
        tax_map = default_tax_map()
        for prov, row in (data.get("tax_map") or {}).items():
            if isinstance(row, dict):
                tax_map[prov] = TaxArea(str(row.get("tax_area") or ""), str(row.get("code") or ""))
        out.tax_map = tax_map
        if not isinstance(out.answers, dict):
            out.answers = {}
        out.answers = {str(k): str(v) for k, v in out.answers.items()}
        if not isinstance(out.bank_glba, dict):
            out.bank_glba = {}
        out.bank_glba = {str(k).strip().upper(): str(v).strip() for k, v in out.bank_glba.items()
                         if str(k).strip() and str(v).strip()}  # fmt: skip
        if not isinstance(out.terms_codes, dict):
            out.terms_codes = {}
        out.terms_codes = {str(k): str(v).strip().upper() for k, v in out.terms_codes.items()
                           if str(k).strip() and str(v).strip()}  # fmt: skip
        out.intercompany_terms_code = text_code(out.intercompany_terms_code, 3)  # (VLPTC)
        out.progress_document_type = text_code(out.progress_document_type, 2)  # (VLDCT)
        out.company_values = clean_company_values(out.company_values)
        if not isinstance(out.company_tax, dict):
            out.company_tax = {}
        out.company_tax = {str(k).strip(): str(v) for k, v in out.company_tax.items() if str(v) in ("on", "off")}
        if out.us_tax not in US_TAX:
            out.us_tax = US_TAX_HELD
        own = out.company_us_tax if isinstance(out.company_us_tax, dict) else {}
        out.company_us_tax = {company_code(k): str(v) for k, v in own.items() if company_code(k) and str(v) in US_TAX}
        for name in ("sales_tax_code", "use_tax_code"):
            code = str(getattr(out, name) or "").strip().upper()
            setattr(out, name, code if re.fullmatch(r"[A-Z0-9]{1,2}", code) else getattr(base, name))
        out.use_tax_rates = clean_rates(out.use_tax_rates)
        out.pst_use_tax_areas = use_tax_areas(out.pst_use_tax_areas)
        out.gst_only_area = area_name(out.gst_only_area)
        out.meals_areas = province_areas(out.meals_areas, PROVINCES)
        if not isinstance(out.an8_overrides, dict):
            out.an8_overrides = {}
        # Vendor keys saved under older vendor-matching rules, as today's rules give them ("energir sec" -> "energir").
        out.an8_overrides = {refresh_vendor_key(str(k)): v for k, v in out.an8_overrides.items()}
        saved = str(text or "").strip() not in ("", "{}")  # a setup saved (or unreadable), not a new one
        if saved and "amount_mode" not in data or out.amount_mode not in AMOUNT_MODES:
            out.amount_mode = SAVED_DEFAULT_MODE
        if out.decimals not in DECIMAL_MODES:
            out.decimals = IMPLIED
        if out.account_mode not in ACCOUNT_MODES:
            out.account_mode = ACCOUNT_ANI
        if out.line_numbering not in LINE_NUMBERING:
            out.line_numbering = SEQUENTIAL
        if out.gl_date not in GL_DATES:
            out.gl_date = GL_DATE_INVOICE
        if out.remarks not in REMARKS:
            out.remarks = REMARKS_REFERENCE
        if out.po_charges not in PO_CHARGES:
            out.po_charges = CHARGES_HOLD
        if out.retainage_tax not in RETAINAGE_TAXES:
            out.retainage_tax = RETAINAGE_TAX_WHOLE
        if out.po_match_to not in PO_MATCH_TO:
            out.po_match_to = MATCH_PO_LINES
        # (none: JD Edwards' 980 again, never no status at all, which would leave every cancelled line open)
        out.po_closed_statuses = line_statuses(out.po_closed_statuses) or [JDE_CANCELLED]
        out.po_approval_statuses = line_statuses(out.po_approval_statuses)
        out.po_subcontract_types = order_types(out.po_subcontract_types) or [SUBCONTRACT]
        out.open_from, out.open_to = (str(_date(d) or "") for d in (out.open_from, out.open_to))
        if out.closed_period not in CLOSED_PERIODS:
            out.closed_period = CLOSED_MOVE
        for name, low, high in (("voucher_timeout", 0.1, 900.0), ("post_minutes", 0.01, 1440.0),
                                ("resend_minutes", 0.0, 1440.0)):  # fmt: skip
            try:
                setattr(out, name, min(high, max(low, float(getattr(out, name)))))
            except (TypeError, ValueError):
                setattr(out, name, getattr(base, name))
        return out

    @property
    def resend_seconds(self) -> float:
        """How long after a voucher's answer was lost JDE's "not there" is believed: ``resend_minutes``, never less
        than a voucher's own wait and ``RESEND_MARGIN`` (the request may have begun in JDE as AP Coder gave up)."""
        return max(self.resend_minutes * 60, self.voucher_timeout + RESEND_MARGIN)

    @property
    def tax_on_gl(self) -> bool:
        """The tax coded to G/L accounts (D-93): F0911Z1 is AP Coder's distribution, tax lines included."""
        return self.amount_mode == AMOUNT_GL

    @property
    def gl_tax_code(self) -> str:
        """VLEXR1 when the tax is coded to G/L accounts: the code for no tax handling (E), to confirm with the JDE
        administrator (R04110ZA with it and no tax area posts the G/L lines as sent)."""
        return self.exempt_code.strip().upper() or "E"

    @property
    def charge_account(self) -> str:
        """The account a PO-matched voucher's charge not on the PO goes to on a G/L line of its own (D-265); "": such
        a charge holds the voucher for a person."""
        return self.po_charge_account.strip() if self.po_charges == CHARGES_GL else ""

    @property
    def several_companies(self) -> bool:
        """Report 9 lists two or more companies (``companies.several``): each voucher is keyed under its invoice's."""
        return len(self.company_currencies) > 1

    @property
    def company_code(self) -> str:
        """VLCO: five characters, zero-padded ("1" → "00001")."""
        text = self.company.strip()
        return text.zfill(5) if text.isdigit() else text


def company_of(final: Mapping[str, Any], settings: JdeSettings) -> str:
    """The company a voucher is keyed under (VLCO): the invoice's own, with several companies (D-267), else
    Settings' company (the default company: one company, or none decided)."""
    return company_code(final.get("company")) or settings.company_code


COMPANY_OWN = ("open_from", "open_to", "default_bu", "header_bu")  # a company's own values (and its bank accounts)
SHARED = "_shared"  # what settings and a company's own made from them keep worked out once (``jde_accounts._gl_index``)


def clean_company_values(given: Any) -> dict[str, dict[str, Any]]:
    """``JdeSettings.company_values`` as saved, read: each company by its code (zero-padded), the dates as dates, only
    what is set; a company with nothing of its own left out."""
    out: dict[str, dict[str, Any]] = {}
    for code, values in (given if isinstance(given, dict) else {}).items():
        if not isinstance(values, dict) or not company_code(code):
            continue
        own = {name: str(values.get(name) or "").strip() for name in COMPANY_OWN}
        own["open_from"], own["open_to"] = (str(_date(own[d]) or "") for d in ("open_from", "open_to"))
        banks = values.get("bank_glba") if isinstance(values.get("bank_glba"), dict) else {}
        kept: dict[str, Any] = {name: value for name, value in own.items() if value}
        if mapped := {str(k).strip().upper(): str(v).strip() for k, v in banks.items() if str(k).strip()
                      and str(v).strip()}:  # fmt: skip
            kept["bank_glba"] = mapped
        if kept:
            out[company_code(code)] = kept
    return out


def clean_rates(given: Any) -> dict[str, float]:
    """``JdeSettings.use_tax_rates`` as saved, read: {tax area in capitals: its rate, a percent from 0 to under 100}."""
    out: dict[str, float] = {}
    for area, rate in (given if isinstance(given, dict) else {}).items():
        try:
            value = float(rate)
        except (TypeError, ValueError):
            continue
        if str(area).strip() and 0 <= value < 100:
            out[str(area).strip().upper()[:10]] = round(value, 4)
    return out


def text_code(given: Any, most: int) -> str:
    """A code as saved, read: in capitals, ``most`` characters at most; "" for none or anything not text."""
    return given.strip().upper()[:most] if isinstance(given, str) else ""


def area_name(given: Any) -> str:
    """A tax area's name as saved, read: in capitals, 10 characters (VLTXA1); "" for none or anything not a name."""
    return given.strip().upper()[:10] if isinstance(given, str) else ""


def use_tax_areas(given: Any) -> dict[str, str]:
    """``JdeSettings.pst_use_tax_areas`` as saved, read: {PST province: its tax area in capitals, 10 characters}."""
    return province_areas(given, PST_PROVINCES)


def province_areas(given: Any, provinces: Iterable[str]) -> dict[str, str]:
    """{province: tax area} as saved, read: each of ``provinces`` given an area, in capitals, 10 characters."""
    out: dict[str, str] = {}
    for province, area in (given if isinstance(given, dict) else {}).items():
        province, area = str(province).strip().upper(), str(area or "").strip().upper()[:10]
        if province in provinces and area:
            out[province] = area
    return out


def of_company(settings: JdeSettings, company: Any) -> JdeSettings:
    """The settings ``company``'s vouchers are keyed with (D-301): its own open period (both days, when either is
    set), default and header business units and G/L bank accounts (a Pay from account it has none for: Settings'),
    else Settings' single values; and how its US tax is keyed (D-312). Settings themselves for a company with none of
    its own, so one company is keyed as before."""
    own = settings.company_values.get(company_code(company)) if settings.company_values else None
    us_tax = settings.company_us_tax.get(company_code(company)) if settings.company_us_tax else None
    if not own and not us_tax:
        return settings
    own = own or {}
    changes: dict[str, Any] = {name: own.get(name, "") for name in ("open_from", "open_to")
                               if own.get("open_from") or own.get("open_to")}  # fmt: skip
    if us_tax:
        changes["us_tax"] = us_tax
    changes.update({name: own[name] for name in ("default_bu", "header_bu") if own.get(name)})
    if own.get("bank_glba"):
        changes["bank_glba"] = {**settings.bank_glba, **own["bank_glba"]}
    out = replace(settings, **changes)
    out.__dict__[SHARED] = settings.__dict__.setdefault(SHARED, {})  # (the account mapping's index made once)
    return out


def for_voucher(final: Mapping[str, Any], settings: JdeSettings) -> JdeSettings:
    """The settings of the company a voucher is keyed under (``company_of``, ``of_company``)."""
    return of_company(settings, company_of(final, settings))


def uses_glba(settings: JdeSettings) -> bool:
    """Whether VLGLBA is sent: a G/L bank account is mapped, in Settings or for a company (D-66, D-301)."""
    return bool(settings.bank_glba) or any(own.get("bank_glba") for own in settings.company_values.values())


def domestic_of(final: Mapping[str, Any], settings: JdeSettings) -> str:
    """The domestic currency of the company a voucher is keyed under: its own (report 9, D-267), else Settings'."""
    return (settings.company_currencies.get(company_of(final, settings)) or settings.domestic_currency).strip().upper()


def line_statuses(value: Any) -> list[str]:
    """JD Edwards' line statuses (UDC 40/AT, three digits) as kept, each once in order, of a list or of a text
    ("980, 985"); what is no status is left out."""
    words = re.split(r"[\s,;]+", value) if isinstance(value, str) else value if isinstance(value, list) else []
    return list(dict.fromkeys(w for w in (str(v).strip() for v in words) if re.fullmatch(r"\d{3}", w)))


def order_types(value: Any) -> list[str]:
    """JD Edwards' order types (UDC 00/DT, two characters) as kept, upper case, each once in order, of a list or of a
    text ("OS, ZB"); what is no order type is left out."""
    words = re.split(r"[\s,;]+", value) if isinstance(value, str) else value if isinstance(value, list) else []
    return list(dict.fromkeys(w for w in (str(v).strip().upper() for v in words) if re.fullmatch(r"[A-Z0-9]{2}", w)))


def subcontract_types(store: Any) -> frozenset[str]:
    """The order types whose orders are subcontracts (Settings → JD Edwards E1's, OS by default), for
    ``po.is_subcontract``."""
    return frozenset(load(store).po_subcontract_types)


def po_statuses(settings: JdeSettings) -> Statuses:
    """What JD Edwards' PO line statuses say, as Settings → JD Edwards E1 has them (``po.Statuses``)."""
    return Statuses(closing=frozenset(settings.po_closed_statuses), approval=frozenset(settings.po_approval_statuses))


def currencies_of(store: Any) -> Callable[[Any], str]:
    """The own currency of a JD Edwards company: report 9's (D-267), else Settings' (a company not loaded, or none
    named). An order's base currency when its file gives none (report 6 has no join to F0010: PO-LIN-30)."""
    settings = load(store)

    def currency(company: Any) -> str:
        return (settings.company_currencies.get(company_code(company)) or settings.domestic_currency).strip().upper()

    return currency


def load(store: Any) -> JdeSettings:
    from ..coding.companies import COMPANIES_SETTING

    settings = from_texts(store.get_setting(SETTING_KEY), store.get_setting(COMPANIES_SETTING),
                          store.get_setting(TAX_AREAS_SETTING))  # fmt: skip
    return with_suppliers(settings, store)


def with_suppliers(settings: JdeSettings, store: Any) -> JdeSettings:
    """``settings`` with what the supplier master says that they use: the companies of the group, while an
    intercompany terms code is set (``group_suppliers``); each supplier's G/L offset class, while it is sent
    (``gl_offsets``). Read only then: nothing is read for settings that don't. And where the due date comes from
    (``due_from_supplier``, Settings → Review)."""
    if settings.intercompany_terms_code:
        settings.group_suppliers = {supplier_number(n): why for n, why in store.intercompany_suppliers().items()}
    if settings.send_gl_offset:
        settings.gl_offsets = {supplier_number(n): code for n, code in store.supplier_offsets().items()}
    settings.due_from_supplier = store.due_from_supplier()
    return settings


def gl_offset_of(settings: JdeSettings, an8: Any) -> str:
    """VLGLC of a voucher of the supplier of this number: its own G/L offset class, as the supplier master loaded
    gives it (J-45); "" when it gives none."""
    return settings.gl_offsets.get(supplier_number(str(an8 or "")), "")


def is_group_supplier(settings: JdeSettings, an8: Any) -> bool:
    """Whether the supplier of this number is a company of the group, as the supplier master marks it (D-353)."""
    return bool(settings.group_suppliers) and supplier_number(str(an8 or "")) in settings.group_suppliers


def from_texts(text: str | None, companies: str | None, areas: str | None = None) -> JdeSettings:
    """The settings saved as ``text``, with JD Edwards' companies of report 9 as loaded (``companies``, the text of
    its setting): each one's currency; and its tax areas (F4008) as loaded (``areas``, the text of theirs). What a
    check kept for the very texts it read is worked out with (B-2075, B-2697)."""
    from ..coding.companies import loaded

    settings = JdeSettings.from_json(text)
    settings.company_currencies = {c.code: c.currency for c in loaded(companies or "")}
    try:
        table = json.loads(areas or "{}")
    except ValueError:
        table = {}
    settings.tax_areas = (
        {str(k).upper(): v for k, v in table.items() if isinstance(v, dict)} if isinstance(table, dict) else {}
    )
    return settings


# What a save may hold and still be no JD Edwards setup (``set_up``): the keying set-up keeps them as they are.
NO_SETUP = ("an8_overrides", "terms_codes", "payment_terms_code", "answers", "bank_glba", "company_currencies",
            "tax_areas", "group_suppliers", "gl_offsets", "due_from_supplier")  # fmt: skip


def set_up(settings: JdeSettings) -> bool:
    """Whether saved settings are a JD Edwards setup someone made, which the keying set-up leaves as it is
    (``web.core.keying_to_set_up``, B-2532, B-2378): any value not the default (the department's own too: keying set
    up already) but supplier numbers, terms codes, the bank accounts and the worksheet's answers (``NO_SETUP``)."""
    mine, default = asdict(settings), asdict(JdeSettings())
    return any(mine[name] != default[name] for name in mine if name not in NO_SETUP)


def save(store: Any, settings: JdeSettings, actor: str | None = None) -> bool:
    """Save to the store's settings table; True when something changed (and is logged)."""
    text = settings.to_json()
    if text == store.get_setting(SETTING_KEY):
        return False
    store.set_setting(SETTING_KEY, text, actor=actor)
    store.log_event("settings_changed", actor=actor, detail={"keys": [SETTING_KEY]})
    return True


def show(store: Any, shown: bool = True, actor: str | None = None) -> None:
    """Turn "Show JD Edwards settings" (Settings → About) on or off without the page: on, JD Edwards E1 is a tab of
    Settings and its formats are on the Exports page, and its checks run on the review screen (``in_use``)."""
    store.set_setting(SHOW_SETTING, "1" if shown else "0", actor=actor)


def settings_problems(settings: JdeSettings) -> list[str]:
    """What stops any export (the same for every invoice)."""
    out = []
    if not settings.company.strip().isdigit() or len(settings.company.strip()) > 5:
        out.append("Company (VLCO) must be up to 5 digits, e.g. 00001.")
    if not settings.user.strip() or len(settings.user.strip()) > 10:
        out.append("User ID (VLEDUS) must be 1 to 10 characters.")
    if len(settings.batch_prefix.strip()) > 9:
        out.append("Batch prefix must be 9 characters or fewer (the batch number VLEDBT is 15 at most).")
    if len(settings.document_type.strip()) not in (0, 2):
        out.append("Document type (VLDCT) must be 2 characters, e.g. PV, or blank.")
    if settings.pay_status.strip().upper() == PAID:  # (AP Coder sends no payment: J-19, its own rule)
        out.append("Pay status (VLPST) can't be P (paid): AP Coder sends no payment, so a voucher is never loaded as "
                   "paid. Use A (approved), or the status your vouchers wait for approval with.")  # fmt: skip
    if len(settings.progress_document_type.strip()) not in (0, 2):
        out.append("The progress billings' document type (VLDCT) must be 2 characters, or blank.")
    if not re.fullmatch(r"[A-Z]{3}", settings.domestic_currency.strip().upper()):
        out.append("Domestic currency must be a 3-letter code, e.g. CAD.")
    if settings.open_from and settings.open_to and settings.open_to < settings.open_from:
        out.append("The open period must end on or after its first day.")
    for code, own in sorted(settings.company_values.items()):
        if own.get("open_from") and own.get("open_to") and own["open_to"] < own["open_from"]:
            out.append(f"Company {code}'s open period must end on or after its first day.")
    return out


def gl_date_of(
    final: Mapping[str, Any], settings: JdeSettings, on: dt.date | None = None
) -> tuple[dt.date, dt.date | None]:
    """(the voucher's G/L date (VLDGJ / VNDGJ), the date it was moved from: None when not moved). The invoice date, or
    the batch's day (``on``, else today) with Settings' G/L date; one before the open period, closed, is moved to its
    first day when closed periods are moved (D-182, R5)."""
    day = on or dt.date.today()
    base = day if settings.gl_date == GL_DATE_EXPORT else (_date(final.get("invoice_date")) or day)
    first = _date(for_voucher(final, settings).open_from)  # (its company's open period, D-301)
    if first and base < first and settings.closed_period == CLOSED_MOVE:
        return first, base
    return base, None


def period_problem(day: dt.date, settings: JdeSettings) -> str:
    """Why a voucher with G/L date ``day`` can't be posted ("" when it can): in a closed period (before the open one:
    a date not moved), or after the open period (never moved, D-182)."""
    first, last = _date(settings.open_from), _date(settings.open_to)
    if first and day < first:
        return (f"G/L date {day} is in a closed period (JD Edwards' open period starts {first}, Settings → JD Edwards "
                "E1): held until the period is open, or set closed periods to be moved")  # fmt: skip
    if last and day > last:
        return (f"G/L date {day} is after the open period (it ends {last}, Settings → JD Edwards E1): held until that "
                "period is open")  # fmt: skip
    return ""


MOVED = "G/L date moved to"


def moved_note(day: dt.date, moved: dt.date) -> str:
    """What the review screen and the dry run say of a G/L date moved into the open period."""
    return f"{MOVED} {day}, the first day of JD Edwards' open period: {moved} is in a closed period"


SHOW_SETTING = "show_jde_settings"  # web.core.SHOW_JDE: "1" when JD Edwards is the export in use


def in_use(store: Any) -> bool:
    """Whether approved invoices go to JD Edwards: Settings → About's "Show JD Edwards settings" is on, or (never
    set) the database was set up for it (its settings saved, or a JD Edwards batch made), as ``web.core.jde_shown``
    reads it. Read only: nothing is stored."""
    try:
        value = store.get_setting(SHOW_SETTING, "unset")
        if value != "unset":
            return value == "1"
        return bool(store.get_setting(SETTING_KEY)) or any(b["format"] == FORMAT for b in store.export_batches())
    except Exception:  # noqa: BLE001 - a setting that can't be read: no JD Edwards checks
        return False


def receipts_none(store: Any) -> bool:
    """Whether Settings → JD Edwards E1 matches to receipts (3-way, D-281) with no receipt loaded
    (``receipts_none_said``): JD Edwards in use only."""
    return in_use(store) and load(store).po_match_to == MATCH_RECEIPTS and not store.receipt_count()


def receipts_none_said() -> str:
    """What is said when Settings matches to receipts with none loaded (``receipts_none``), the receipts' card named as
    the JD Edwards files page names it (``import_specs.RECEIVERS.card``, B-3403)."""
    from .import_specs import RECEIVERS  # (it reads this module's tables)

    return ("Match to is Receipts (3-way), but no receipt (JD Edwards' receivers, F43121) has been loaded: what each "
            "PO line received is taken from the open PO lines' file alone. Load the receivers on the JD Edwards files "
            f"page ({RECEIVERS.card}), or choose PO lines (2-way) if JD Edwards here matches vouchers to purchase "
            "order lines without receipts.")  # fmt: skip


def po_none(store: Any) -> bool:
    """Whether Settings → JD Edwards E1 makes PO-matched vouchers with no purchase order loaded (``po_none_said``):
    every invoice a PO number is read on then goes with no G/L lines (B-2921). JD Edwards in use only; computed, not
    saved (B-3654)."""
    return in_use(store) and load(store).po_matched and not store.has_purchase_orders()


def po_none_said() -> str:
    """What is said when PO-matched vouchers is on with no purchase order loaded (``po_none``), the open PO lines'
    card named as the JD Edwards files page names it (``import_specs.PURCHASE_ORDERS.card``)."""
    from .import_specs import PURCHASE_ORDERS  # (it reads this module's tables)

    return ("PO-matched vouchers is on, but no purchase order has been loaded: every invoice a PO number is read on "
            "goes with no G/L lines, to be matched in JD Edwards by hand. Load the open PO lines on the JD Edwards "
            f"files page ({PURCHASE_ORDERS.card}), or turn PO-matched vouchers off if this company does not match "
            "vouchers to purchase orders.")  # fmt: skip


def receipts_checked(store: Any) -> bool:
    """Whether an invoice's quantities are held against what its PO lines received (PO_NOT_RECEIVED, 3-way): without
    JD Edwards in use whenever the purchase orders loaded give it, as before; with it only when Settings → JD Edwards
    E1 matches to receipts (D-281)."""
    return not in_use(store) or JdeSettings.from_json(store.get_setting(SETTING_KEY)).po_match_to == MATCH_RECEIPTS
