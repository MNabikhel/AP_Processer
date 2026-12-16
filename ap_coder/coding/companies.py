"""Which of JD Edwards' companies an invoice is ours under (D-267), and what follows from it.

JD Edwards' companies (report 9 of the build sheet: F0010's Company, Company Name and Currency Code, with the country of
its address book entry) are loaded on JD Edwards files and kept whole in a setting (``COMPANIES_SETTING``). With fewer
than two of them (no report 9 loaded, or one company: ``several``), nothing here decides anything: every invoice is
the company of Settings → JD Edwards E1, as it always was.

With several, an invoice's company is the first of these that gives one answer (``decide``), never a guess between two:

(a) its PO with its supplier: the company of the supplier's orders of that number;
(b) the companies' names (report 9's, and the variations of Settings → Review's "Your company's names" written
    "name = company") printed on the page, the supplier's own name left out (a company of the group billing another),
    only when the supplier has no history (c) or has billed that company, there or on an invoice of the supplier a
    person picked it for and approved here (``Store.approved_companies``, never (c) itself, nor a company the name
    decided: B-3756): a name beside a history of only other companies decides nothing, (c) and (d) included, and the
    finding names both (D-431);
(c) the supplier's history: it only ever billed one company (the past invoice coding loaded, the vouchers already in
    JD Edwards);
(d) the business units its lines are coded to: all of one company (F0006);
(e) else none: the invoice is held for a person (``COMPANY_UNKNOWN``, "Pick the company"), who picks it in the
    company box on the review screen.

The coding keeps how its company was decided (``InvoiceCoding.company_how``, D-286): a person's pick (``PICKED``) is
kept whatever the rules say; a company AP Coder decided is decided again at every check, as the facts it rests on
change (a PO loaded, the supplier's history, the lines recoded). A company kept before its source was is AP Coder's.

A company gets the Canadian tax checks (GST/HST, PST, QST) only when its country is CA and its currency CAD
(``canadian``): report 9's country is not reliable (blank, or a USD company of CA), so every other company is checked
like a US one: every check but the Canadian taxes, a warning that its tax was not checked (``US_TAX_NOT_CHECKED``), and
never approved without a person. Settings → JD Edwards E1 can turn the Canadian checks on or off for a company, which
wins (``TAX_CHECKS``).

JD Edwards' fiscal date patterns (F0008, J-61: each pattern's fiscal year, the last day of each of its 14 periods) are
loaded on JD Edwards files' card 12 and kept whole in a setting (``FISCAL_SETTING``). With them and report 9's pattern
and A/P current period and year (``COMPANY_ALIASES``: the A/P columns by their data dictionary titles only, their field
names unconfirmed), each company's open period (the A/P current period's first to last day) is offered for Settings'
company values (``open_periods``, D-301), never set alone; a column not found is no offer.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..core.headers import jde_names
from ..core.keys import company_code, master_vendor_id, po_key
from ..core.memory import vendor_key
from ..core.parsing import parse_date
from ..core.schema import COMPANY_TAX

if TYPE_CHECKING:
    from ..core.schema import InvoiceCoding
    from ..core.store import Store

ERROR, WARNING, INFO = "error", "warning", "info"
COMPANIES_SETTING = "jde_companies"  # report 9 as loaded: {company: {"name", "currency", "country"}}
# F0010 as ReportsNow titles it by default ("Co", "Name", "Cur Cod"; or by its data dictionary, "Currency Code -
# From": B-3067) and as the build sheet does ("Company", "Company Name", "Currency Code", "Country"), and JD Edwards'
# fields (CCCO, CCNAME, CCCRCD; the country: the address book's ALCTR).
COMPANY_ALIASES: dict[str, tuple[str, ...]] = {
    "company": ("company", "co", "companynumber", *jde_names("F0010", "CC", "CO")),
    "name": ("companyname", "name", *jde_names("F0010", "CC", "NAME")),
    "currency": ("currencycode", "curcod", "currency", "currencycodefrom", *jde_names("F0010", "CC", "CRCD")),
    "country": ("country", "countrycode", *jde_names("F0116", "AL", "CTR")),
    # (its fiscal date pattern and the year its G/L begins: F0010's own, J-62)
    "pattern": ("Date Pattern", "Fiscal Date Pattern", *jde_names("F0010", "CC", "DTPN")),
    "year_begins": ("Fiscal Year Begins", "Date - Fiscal Year Begins", *jde_names("F0010", "CC", "DFYJ")),
    # (A/P's own current period and the year it begins: by title only, their field names unconfirmed, J-62)
    "ap_period": ("Period Number - Accounts Payable", "Period Number - A/P", "Current Period - Accounts Payable",
                  "Accounts Payable - Current Period", "A/P Current Period"),
    "ap_year": ("Date - Fiscal Year Begins - Accounts Payable", "Date - Fiscal Year Begins - A/P",
                "Beginning of Fiscal Year - Accounts Payable", "A/P Fiscal Year Begins"),
}  # fmt: skip
COMPANY_NEEDS = ("company", "name")
COMPANY_DATES = ("year_begins", "ap_year")
COMPANY_ONE_OF = ("currency", "country")  # with the company and its name, one of these: report 9, never a 2-column list
DEFAULT_COMPANY = "00000"  # JD Edwards' default company: the model of the others, no company's books
# Settings → JD Edwards E1, per company: the Canadian tax checks as worked out from report 9, or turned on or off.
AUTO, ON, OFF = "auto", "on", "off"
TAX_CHECKS = (AUTO, ON, OFF)


@dataclass(frozen=True)
class Company:
    code: str
    name: str = ""
    currency: str = ""
    country: str = ""


# How an invoice's company was decided (``Decision.how``, kept with the coding as ``company_how``): a person's pick, or
# one of AP Coder's rules, said on the review screen's Company box (``SOURCES``).
PICKED, BY_PO, BY_NAME, BY_HISTORY, BY_UNITS = "picked", "po", "name", "history", "business unit"
SOURCES = {PICKED: "Picked by a person", BY_PO: "Decided by AP Coder from its PO and supplier",
           BY_NAME: "Decided by AP Coder from a name on the page",
           BY_HISTORY: "Decided by AP Coder from the supplier's history",
           BY_UNITS: "Decided by AP Coder from the business units of its lines"}  # fmt: skip


@dataclass
class Decision:
    """An invoice's company: ``company`` ("" none), how it was decided (``how``: ``PICKED``, ``BY_PO``, ``BY_NAME``,
    ``BY_HISTORY``, ``BY_UNITS``), and why in plain words (``said``); undecided, the companies it could be
    (``could_be``)."""

    company: str = ""
    how: str = ""
    said: str = ""
    could_be: list[str] = field(default_factory=list)


# --- Report 9 ------------------------------------------------------------------------------------------------------


def _text(value: Any) -> str:
    if value is None or (isinstance(value, float) and value != value):
        return ""
    text = str(value).strip()
    return text[:-2] if re.fullmatch(r"\d+\.0", text) else text


# Report 9's country as it may be written (the address book's, typed by people): CA, CAN or Canada; US, USA or United
# States; letters only, any case (B-2689).
_CANADA, _UNITED_STATES = {"CA", "CAN", "CANADA"}, {"US", "USA", "UNITEDSTATES", "UNITEDSTATESOFAMERICA"}


def _country(value: Any) -> str:
    """A country of report 9 as compared: "CA" (CAN, Canada, " ca "), "US" (USA, United States, U.S.), any other its
    first three letters in capitals."""
    letters = re.sub(r"[^A-Z]", "", _text(value).upper())
    return "CA" if letters in _CANADA else "US" if letters in _UNITED_STATES else letters[:3]


def _currency(value: Any) -> str:
    """A currency code of report 9 as compared: its letters in capitals (" cad ", "C AD": CAD)."""
    return re.sub(r"[^A-Z]", "", _text(value).upper())[:3]


def company_table(records: list[dict[str, Any]], columns: dict[str, str]) -> tuple[dict[str, dict[str, str]], int]:
    """({company: {"name", "currency", "country"}}, rows left out) of report 9's rows (``columns``: {field: the
    file's column}). A row with no company or name is left out, and JD Edwards' default company (00000), no
    company's books."""
    table: dict[str, dict[str, str]] = {}
    if not set(COMPANY_ONE_OF) & set(columns):  # a company and a name alone: any list's, never report 9
        return table, len(records)
    orders, unread = _orders(records, columns, COMPANY_DATES)
    left = 0
    for record in records:
        code = company_code(_text(record.get(columns.get("company", ""))))
        name = _text(record.get(columns.get("name", "")))
        if not code or not name or code == DEFAULT_COMPANY:
            left += 1
            continue
        table[code] = {"name": name, "currency": _currency(record.get(columns.get("currency", ""))),
                       "country": _country(record.get(columns.get("country", "")))}  # fmt: skip
        # (the fiscal columns only when the file has them: a column not found is no open period offered)
        cells = {f: _text(record.get(columns[f])) for f in ("pattern", "year_begins", "ap_period", "ap_year")
                 if f in columns}  # fmt: skip
        table[code].update({f: _day(v, orders.get(f)) if f in COMPANY_DATES else v.upper() for f, v in cells.items()})
        if unread:  # (a column of dates that read two ways: card 12 says so, never a guess)
            table[code]["unread"] = unread
    return table, left


# --- The fiscal date patterns (F0008) and each company's open period ----------------------------------------------

FISCAL_SETTING = "jde_fiscal_patterns"  # F0008 as loaded: {"<pattern> <begins>": {"pattern", "begins", "ends"}}
PERIODS = 14  # a pattern's periods (J-61)


def _cd(*items: str) -> tuple[str, ...]:
    return jde_names("F0008", "CD", *items)


# F0008's columns: the build sheet's titles, the data dictionary's, the fields. Its key is the pattern and the day its
# fiscal year begins (9.2's own); D01J to D14J are the last days of its periods.
FISCAL_ALIASES: dict[str, tuple[str, ...]] = {
    "pattern": ("Date Pattern", "Fiscal Date Pattern", *_cd("DTPN")),
    "begins": ("Fiscal Year Begins", "Date - Fiscal Year Begins", *_cd("DFYJ")),
    **{f"end{n}": (f"Period {n} End", *_cd(f"D{n:02d}J")) for n in range(1, PERIODS + 1)},
}  # fmt: skip
FISCAL_NEEDS = ("pattern", "begins", "end1")
FISCAL_DATES = ("begins", *(f"end{n}" for n in range(1, PERIODS + 1)))


def fiscal_unread(records: list[dict[str, Any]], columns: dict[str, str]) -> str:
    """What F0008's rows say of a column of dates that read two ways ("" none: ``two_ways_said``)."""
    from ..erp.statements import two_ways_said

    unread = _orders(records, columns, FISCAL_DATES)[1] if set(FISCAL_NEEDS) <= set(columns) else ""
    return two_ways_said(unread) if unread else ""


def _day(value: Any, day_first: bool | None = None) -> str:
    """A date of F0008 or F0010 as kept (YYYY-MM-DD; "" for none, or one that does not read one way). ``day_first``:
    how its column writes its dates (``_orders``), for one that reads two ways alone (04/01/2025)."""
    from ..erp.statements import date_part

    day = parse_date(date_part(_text(value)), day_first=day_first)
    return day.isoformat() if day else ""


def _orders(records: list[dict[str, Any]], columns: dict[str, str], fields: tuple[str, ...],
            ) -> tuple[dict[str, bool | None], str]:  # fmt: skip
    """(how each date column of ``fields`` writes its dates, as the other JD Edwards importers tell it: its own dates,
    else the file's other date columns, ``statements.orders_of``; a column of dates that read two ways and nothing
    tells which: its title and one such date, else "")."""
    from ..erp.statements import orders_of, two_ways

    orders = orders_of(records, columns, fields)
    return orders, two_ways(records, columns, orders)


def fiscal_table(records: list[dict[str, Any]], columns: dict[str, str]) -> tuple[dict[str, dict[str, Any]], int]:
    """({"<pattern> <begins>": {"pattern", "begins", "ends" (each period's last day, "" for none)}}, rows left out) of
    F0008's rows (``columns``: {field: the file's column}). A row with no pattern or no day its year begins is left
    out; one given again: the later."""
    table: dict[str, dict[str, Any]] = {}
    if not set(FISCAL_NEEDS) <= set(columns):
        return table, len(records)
    orders, _unread = _orders(records, columns, FISCAL_DATES)
    left = 0
    for record in records:
        pattern = _text(record.get(columns["pattern"])).upper()
        begins = _day(record.get(columns["begins"]), orders.get("begins"))
        ends = [_day(record.get(columns[f"end{n}"]), orders.get(f"end{n}")) if f"end{n}" in columns else ""
                for n in range(1, PERIODS + 1)]  # fmt: skip
        if not pattern or not begins:
            left += any(_text(value) for value in record.values())
            continue
        table[f"{pattern} {begins}"] = {"pattern": pattern, "begins": begins, "ends": ends}
    return table, left


def _setting(store: Any, key: str) -> dict[str, Any]:
    try:
        table = json.loads(store.get_setting(key) or "{}")
    except ValueError:
        return {}
    return table if isinstance(table, dict) else {}


def fiscal_patterns(store: Any) -> dict[str, dict[str, Any]]:
    """The fiscal date patterns as loaded (card 12), by pattern and the day the year begins ({} when none are)."""
    return _setting(store, FISCAL_SETTING)


def _period(pattern: dict[str, Any], number: int) -> tuple[str, str]:
    """(first day, last day) of period ``number`` of a pattern's year; ("", "") when its dates don't give it, or give
    one that ends before it begins (an unused period 13 or 14 ending with the one before)."""
    ends = pattern.get("ends") or []
    if not 1 <= number <= min(PERIODS, len(ends)) or not ends[number - 1]:
        return "", ""
    if number == 1:
        first = str(pattern.get("begins") or "")
    else:
        before = parse_date(ends[number - 2]) if ends[number - 2] else None
        first = (before + dt.timedelta(days=1)).isoformat() if before else ""
    return (first, ends[number - 1]) if first and first <= ends[number - 1] else ("", "")


def open_periods(store: Any) -> tuple[list[dict[str, str]], str]:
    """([{"company", "name", "open_from", "open_to", "why"}] each company's open period, as Settings could take it
    (D-301): the first to the last day of its A/P current period, in its fiscal date pattern (blank: R, J-61) of the
    year its A/P begins (blank: its G/L's, J-62); one set so already left out. Why none is offered ("" when one is, or
    nothing is loaded): a column not found, never a guess."""
    table, patterns = _setting(store, COMPANIES_SETTING), fiscal_patterns(store)
    if not table or not patterns:
        return [], ""
    rows = {code: row for code, row in table.items() if isinstance(row, dict)}
    for column, words in (("pattern", "the fiscal date pattern"), ("ap_period", "the A/P current period"),
                          ("ap_year", "the year A/P's fiscal year begins")):  # fmt: skip
        if not any(column in row for row in rows.values()):
            return [], (f"No open period is offered: the companies report (card 9) has no column of {words}. Add it "
                        "to the query (its title as JD Edwards' data dictionary gives it), load the companies again, "
                        "or type each company's open period in Settings, under JD Edwards E1.")  # fmt: skip
    from ..erp import jde_settings

    own = jde_settings.load(store).company_values
    out, unread = [], ""
    for code, row in sorted(rows.items()):
        pattern = str(row.get("pattern") or "R")
        begins = str(row.get("ap_year") or row.get("year_begins") or "")
        period = str(row.get("ap_period") or "")
        found = patterns.get(f"{pattern} {begins}") if begins else None
        first, last = _period(found, int(period)) if found and period.isdigit() else ("", "")
        if not first or not last:
            unread = unread or str(row.get("unread") or "")
            continue
        if (own.get(code) or {}).get("open_from") == first and (own.get(code) or {}).get("open_to") == last:
            continue
        why = f"A/P period {int(period)} of pattern {pattern}, the fiscal year beginning {begins}"
        out.append({"company": code, "name": str(row.get("name") or ""), "open_from": first, "open_to": last,
                    "why": why, "group": f"{pattern} {begins} {int(period)} {first} {last}"})  # fmt: skip
    if unread and not out:
        from ..erp.statements import two_ways_said

        return [], f"No open period is offered. {two_ways_said(unread, 'the companies (card 9)')}"
    return out, ""


def pattern_periods(store: Any) -> list[dict[str, str]]:
    """With the fiscal date patterns loaded and no company's A/P current period (the companies not loaded, or none
    with one: J-62), each period of each pattern's year, [{"key", "label", "open_from", "open_to"}], for a person to
    pick Settings' single open period (D-182) from; [] otherwise (``open_periods`` offers each company its own)."""
    patterns = fiscal_patterns(store)
    if not patterns or any(str(row.get("ap_period") or "").isdigit() for row in _setting(store, COMPANIES_SETTING)
                           .values() if isinstance(row, dict)):  # fmt: skip
        return []
    out = []
    found_ones = sorted(((key, found) for key, found in patterns.items() if isinstance(found, dict)),
                        key=lambda kv: str(kv[1].get("begins") or ""), reverse=True)  # fmt: skip
    for key, found in sorted(found_ones, key=lambda kv: (kv[1].get("pattern") != "R", str(kv[1].get("pattern")))):
        for number in range(1, PERIODS + 1):
            first, last = _period(found, number)
            if first and last:
                year = f"Pattern {found.get('pattern')}, the fiscal year beginning {found.get('begins')}"
                out.append({"key": f"{key} {number}", "open_from": first, "open_to": last,
                            "label": f"{year}, period {number}: {first} to {last}"})  # fmt: skip
    return out


def period_groups(offers: list[dict[str, str]]) -> list[dict[str, Any]]:
    """``open_periods``' offers grouped by the same pattern, year and A/P period, so the same dates (J-61: companies
    share a pattern): [{"group", "open_from", "open_to", "why", "companies": its offers}], in the order of their first
    company. One click sets each listed company's own open period (D-301)."""
    groups: dict[str, dict[str, Any]] = {}
    for offer in offers:
        group = groups.setdefault(offer["group"], {key: offer[key] for key in ("group", "open_from", "open_to", "why")})
        group.setdefault("companies", []).append(offer)
    return list(groups.values())


def loaded(text: str) -> tuple[Company, ...]:
    """JD Edwards' companies of report 9 as loaded: ``text``, the setting it is kept in (``COMPANIES_SETTING``)."""
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return ()
    if not isinstance(data, dict):
        return ()
    return tuple(Company(company_code(code), str(row.get("name") or ""), _currency(row.get("currency")),
                         _country(row.get("country")))
                 for code, row in sorted(data.items()) if isinstance(row, dict))  # fmt: skip


def companies(store: Any) -> dict[str, Company]:
    """JD Edwards' companies as loaded (report 9), by code ({} when none are)."""
    return {c.code: c for c in loaded(store.get_setting(COMPANIES_SETTING) or "")}


def several(store: Any) -> bool:
    """Whether AP Coder works for several companies at once: report 9 lists two or more."""
    return store is not None and len(companies(store)) > 1


def name_variations(store: Any) -> dict[str, str]:
    """{a name's vendor key: its company} of Settings → Review's "Your company's names" lines written "name =
    company" (a trade name, a former name), then report 9's names."""
    out: dict[str, str] = {}
    for line in str(store.get_setting("our_names") or "").splitlines():
        name, sep, code = line.rpartition("=")
        if sep and vendor_key(name) and company_code(code):
            out[vendor_key(name)] = company_code(code)
    for company in companies(store).values():
        out.setdefault(vendor_key(company.name), company.code)
    out.pop("", None)
    return out


def unknown_variations(store: Any, text: str) -> list[str]:
    """The lines of "Your company's names" (``text``, as typed) written "name = company" whose company report 9 does
    not list, nor the pilot (D-272), each as typed: none without report 9 loaded (B-2694)."""
    table = companies(store)
    if not table:  # (B-2928)
        return []
    pilot = store.chart_settings().pilot
    return [line.strip() for line in text.splitlines() if "=" in line and line.rpartition("=")[0].strip()
            and company_code(line.rpartition("=")[2]) not in (*table, *pilot)]  # fmt: skip


def own_names(store: Any) -> list[str]:
    """The company's own names: Settings → Review's (without their "= company") and report 9's, never a supplier."""
    names = [line.rpartition("=")[0].strip() if "=" in line else line.strip()
             for line in str(store.get_setting("our_names") or "").splitlines()]  # fmt: skip
    return [n for n in names if n] + [c.name for c in companies(store).values() if c.name]


# --- Canadian tax or not -------------------------------------------------------------------------------------------


def canadian(store: Any, company: str) -> tuple[bool, str]:
    """(whether ``company``'s invoices get the Canadian tax checks, why in a few words). One company (no report 9):
    always, as before. Settings' choice for the company wins; else only a company whose country is CA and whose
    currency is CAD ("CA and CAD"); any other is checked like a US one ("currency USD", "country US", "no country",
    "not in JD Edwards' companies")."""
    table = companies(store) if store is not None else {}
    if len(table) < 2:
        return True, "one company"
    code = company_code(company)
    chosen = tax_choices(store).get(code, AUTO)
    if chosen == ON:
        return True, "turned on in Settings"
    if chosen == OFF:
        return False, "turned off in Settings"
    return worked_out(table.get(code))


def worked_out(row: Company | None) -> tuple[bool, str]:
    """Whether report 9's row of a company gives it the Canadian tax checks, and why (``canadian``)."""
    if row is None:
        return False, "not in JD Edwards' companies"
    if row.country == "CA" and row.currency == "CAD":
        return True, "CA and CAD"
    if not row.country:
        return False, "no country"
    if row.currency != "CAD":
        return False, f"currency {row.currency}" if row.currency else "no currency"
    return False, f"country {row.country}"


def tax_choices(store: Any) -> dict[str, str]:
    """{company: "on" or "off"} of Settings → JD Edwards E1's Canadian tax checks per company ("auto" left out)."""
    from ..erp import jde_settings

    return {company_code(k): v for k, v in jde_settings.load(store).company_tax.items() if v in (ON, OFF)}


# --- Which company ---------------------------------------------------------------------------------------------------


SHORT_NAME = 3  # a name of this many letters and digits or fewer ("MRB") is named only as a word in capitals (B-2690)


@dataclass(frozen=True)
class _Page:
    """The page's letters and digits run together in small letters (``run``: a scan runs words together, B-2691),
    where its words start and end in it (``edges``: a space or punctuation between, a capital after a small letter
    as in "MapleRidge", a digit beside a letter), and where each word printed in capitals is ({word: [(start, end)]},
    for the short names)."""

    run: str
    edges: frozenset[int]
    capitals: dict[str, list[tuple[int, int]]]


def _page(text: str) -> _Page:
    folded = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    run: list[str] = []
    edges, capitals, at = {0}, {}, 0  # type: ignore[var-annotated]
    for word in re.findall(r"[A-Za-z0-9]+", folded.replace("&", " and ")):
        edges.update(at + i for i in range(1, len(word)) if (word[i].isupper() and word[i - 1].islower())
                     or word[i].isdigit() != word[i - 1].isdigit())  # fmt: skip
        if word.isupper():
            capitals.setdefault(word.lower(), []).append((at, at + len(word)))
        run.append(word.lower())
        at += len(word)
        edges.add(at)
    return _Page("".join(run), frozenset(edges), capitals)


def _at(page: _Page, key: str, ends: bool = True) -> list[tuple[int, int]]:
    """Where a name (``key``, its vendor key) is printed on ``page``, its spaces and punctuation left out: (start, end)
    of each, starting a word and (``ends``) ending one; a short name (``SHORT_NAME``) only as a word of its own in
    capitals, never inside another or run into one."""
    name = key.replace(" ", "")
    if len(name) <= SHORT_NAME:
        return list(page.capitals.get(name, []))
    found, start = [], page.run.find(name)
    while start >= 0:
        if start in page.edges and (not ends or start + len(name) in page.edges):
            found.append((start, start + len(name)))
        start = page.run.find(name, start + 1)
    return found


def _own_key(name: str) -> str:
    """A supplier's name as compared with the company's own names and report 9's: its vendor key, without the
    supplier number it may be picked with ("MAPLE RIDGE CONSTRUCTORS LTD #4410900", B-2794)."""
    from ..core.store.vendor_master import without_number

    return vendor_key(without_number(str(name or "")))


def _named(text: str, names: dict[str, str], supplier: str) -> set[str]:
    """The companies whose names (``names``: {vendor key: company}) are printed in ``text``, the supplier's own left
    out, and a name printed only inside the supplier's ("fraser bend" in "Fraser Bend Aggregates Ltd.", B-2680, run
    together or not: the supplier's name found wherever it starts a word); of two names one inside the other ("maple
    ridge" in "maple ridge us"), the longer."""
    page = _page(text)
    theirs = _at(page, supplier, ends=False) if supplier else []
    hits = [key for key in names if key and key != supplier
            and any(not any(s <= a and b <= e for s, e in theirs) for a, b in _at(page, key))]  # fmt: skip
    longest = [key for key in hits if not any(key != other and f" {key} " in f" {other} " for other in hits)]
    return {names[key] for key in longest}


def group_suppliers(store: Any, text: str, coding: InvoiceCoding) -> list[tuple[str, str]]:
    """[(report 9's name, the supplier as the vendor box takes it)] of the companies of the group printed on the page
    (``text``) outside its bill-to and ship-to (``offline_coder.customer_block``) that are suppliers in use of the
    vendor master: one of them may have billed the invoice to another (an intercompany invoice), and their names are
    never read as the supplier (``own_names``: the bill-to prints one on every outside invoice), so a person is
    offered it to pick (D-298). Only with no supplier in the box, or one of the company's own names (the company
    billed, by mistake: B-2792); never the company the invoice is for (``coding.company``), one in its bill-to or
    ship-to, or the supplier in the box (its name, and a name only inside it); [] with fewer than two companies."""
    table = companies(store)
    supplier = _own_key(coding.vendor_name)
    if len(table) < 2 or not text.strip() or (supplier and supplier not in map(vendor_key, own_names(store))):
        return []
    from ..ai.offline_coder import customer_block
    from ..core.keys import IN_ERP
    from ..core.store.vendor_master import erp_stopped, with_number

    names = name_variations(store)
    billed, rest = customer_block(text)
    printed = _named(rest, names, supplier) - _named(billed, names, "")
    out = []
    for code in sorted((printed - {company_code(coding.company)}) & set(table)):
        name = table[code].name
        shared = store.vendors_sharing(name)  # several supplier numbers under the name: each with its number
        found = shared or [v for v in [store.find_vendor(name)] if v is not None]
        out += [(name, with_number(v) if shared else str(v["display_name"])) for v in found
                if v.get("in_master") == IN_ERP and not erp_stopped(v)]  # fmt: skip
    return out


def decide(store: Store, coding: InvoiceCoding, text: str = "") -> Decision:
    """The invoice's company (module docstring: (a) to (e)); ``text``: the page as read. With one company: none. A
    company a person picked (``coding.company_how``) is kept; any other is decided again (D-286)."""
    table = companies(store)
    if len(table) < 2:
        return Decision()
    has = company_code(coding.company)
    if has and coding.company_how == PICKED:
        return Decision(has, PICKED, "picked on the review screen")
    return _decided(store, coding, text, table)


def _decided(store: Store, coding: InvoiceCoding, text: str, table: dict[str, Company]) -> Decision:
    vendor = vendor_key(coding.vendor_name)
    supplier = master_vendor_id(store.vendor_ids(), coding.vendor_name, coding.gst_hst_registration_number)
    could: set[str] = set()
    number = po_key(coding.po_number)
    if number:
        from .po import of_supplier

        mine = [o for o in store.orders_numbered(number) if of_supplier(o, vendor, supplier)]
        found = {company_code(o["order_company"]) for o in mine if o.get("order_company")}
        if len(found) == 1:
            return Decision(found.pop(), BY_PO, f"the company of PO {coding.po_number.strip()}")
        could |= found
    named = _named(text, name_variations(store), _own_key(coding.vendor_name)) if text else set()
    billed = store.supplier_companies(vendor, supplier)
    if len(named) == 1:
        code = next(iter(named))
        name = table[code].name if code in table else code
        if not billed or code in billed:
            return Decision(code, BY_NAME, f"{name} is named on the invoice")
        # a person picked it on an invoice of this supplier approved here: billed too, for the name only
        here = store.approved_companies(store.vendor_key_for(coding.vendor_name, coding.gst_hst_registration_number))
        if code in here:
            return Decision(code, BY_NAME, f"{name} is named on the invoice, and an invoice of this supplier was "
                            "approved for it here")  # fmt: skip
        # its history has only billed others (those approved here too, B-3754): neither decides alone, a person picks
        billed = billed | here
        each = [f"{c} {table[c].name}" if c in table else c for c in sorted(billed)]
        others = f"{', '.join(each[:-1])} and {each[-1]}" if len(each) > 1 else each[0]  # it billed them all
        shown = f"{code} {name}" if code in table else code  # (one report 9 does not list: its code once)
        said = f"{shown} is named on the invoice, but this supplier has only billed {others}"
        return Decision(said=said, could_be=sorted(could | named | billed))
    could |= named
    if len(billed) == 1:
        return Decision(next(iter(billed)), BY_HISTORY, "the only company this supplier has billed")
    could |= billed
    pairs = store.account_pairs()
    units = {li.predicted_cost_center.strip() for li in coding.line_items if li.predicted_cost_center.strip()}
    if pairs is not None and units:
        owners = {pairs.company_of(unit) for unit in units}
        if "" not in owners and len(owners) == 1:
            return Decision(owners.pop(), BY_UNITS, "the company of the business units its lines are coded to")
        could |= owners - {""}
    return Decision(could_be=sorted(could))


def early(store: Any, vendor_name: Any, gst_number: Any = "", po_number: Any = "", text: str = "") -> str:
    """The invoice's company as its lines are first coded (``offline_coder``: the supplier's suggestions limited to
    its business units), by what is read before them: its PO, the names on the page and the supplier's history
    (``decide``'s (a) to (c)); "" with one company or none decided: an invoice held for a company named that its
    supplier never billed (D-431) is first coded from the supplier's whole history, and a company picked after keeps
    its lines as they are (B-3749)."""
    if store is None or not several(store) or not str(vendor_name or "").strip():
        return ""
    from types import SimpleNamespace

    read = SimpleNamespace(vendor_name=str(vendor_name), gst_hst_registration_number=str(gst_number or ""),
                           po_number=str(po_number or ""), company="", company_how="",
                           line_items=[])  # fmt: skip
    return decide(store, read, text).company  # type: ignore[arg-type]


def voucher_tax(store: Store, coding: InvoiceCoding) -> dict[str, str]:
    """A company not checked for Canadian tax: its voucher's tax area (``schema.COMPANY_TAX``), the PO line's (the one
    area of the lines of the order the invoice bills), else the supplier's default (JD Edwards' supplier master); ""
    when neither gives one (the voucher is held)."""
    from .po import pick_order

    number = po_key(coding.po_number)
    if number:
        vendor = vendor_key(coding.vendor_name)
        supplier = master_vendor_id(store.vendor_ids(), coding.vendor_name, coding.gst_hst_registration_number)
        order = pick_order(store.orders_numbered(number), vendor, supplier, coding.company)
        full = store.purchase_order(order["po_key"]) if order else None
        areas = {str(li.get("tax_area") or "").strip() for li in (full or {}).get("lines") or []} - {""}
        if len(areas) == 1:
            return {"tax_area": areas.pop(), "from": f"PO {coding.po_number.strip()}"}
    supplier = master_vendor_id(store.vendor_ids(), coding.vendor_name, coding.gst_hst_registration_number)
    info = store.vendor_info(supplier) if supplier else None
    area = str((info or {}).get("tax_area") or "").strip()
    return {"tax_area": area, "from": "the supplier's default" if area else ""}


def unknown_finding(decision: Decision, store: Any) -> tuple[str, str, str]:
    """``COMPANY_UNKNOWN``: the invoice's company is not decided; the companies it could be, when some are."""
    table = companies(store)
    named = [f"{c} {table[c].name}" if c in table else c for c in decision.could_be]
    could = f" (it could be {' or '.join(named)})" if named else ""
    why = decision.said or "nothing on it decides one"
    return (ERROR, "COMPANY_UNKNOWN", f"Pick the company this invoice is for{could}: {why}")


def pilot_finding(store: Any, company: str, settings_company: bool = False) -> tuple[str, str, str] | None:
    """``COMPANY_NOT_IN_PILOT``: with companies in the pilot (the chart's settings, D-272), an invoice of another one
    is held, whoever approves it (``invoice_findings.HARD_CODES``); None for one in the pilot, or with no pilot.
    ``settings_company``: the company is Settings → JD Edwards E1's (fewer than two companies: every invoice's,
    B-2683)."""
    pilot = store.chart_settings().pilot
    code = company_code(company)
    if not pilot or not code or code in pilot:
        return None
    table = companies(store)
    named = f"{code} {table[code].name}" if code in table else code
    fix = ("set the company of Settings → JD Edwards E1 if it is wrong" if settings_company
           else "pick the right company if it is wrong")  # fmt: skip
    return (ERROR, "COMPANY_NOT_IN_PILOT", f"Company {named} is not in the pilot (Settings → JD Edwards E1 → "
            f"Accounts AP posts to: {', '.join(pilot)}), so this invoice can't be approved here: {fix}, or have "
            "someone who may change the settings add it to the pilot")  # fmt: skip


def report_finding(store: Any, company: str) -> tuple[str, str, str] | None:
    """``COMPANY_NOT_IN_REPORT``: with report 9 loaded (several companies), a company the coding names that it does not
    list (a PO's, a business unit's, one kept from an earlier load): an error only Approve anyway with a reason passes;
    None for one it lists, or one the pilot names (D-272: the pilot may name a company report 9 does not have)."""
    code = company_code(company)
    if not code or code in companies(store) or code in store.chart_settings().pilot:
        return None
    return (ERROR, "COMPANY_NOT_IN_REPORT", f"Company {code} isn't in the companies report (JD Edwards files, card 9): "
            "pick the company this invoice is for, or approve anyway saying why")  # fmt: skip


def us_tax_finding(company: str, why: str) -> tuple[str, str, str]:
    """``US_TAX_NOT_CHECKED``: a company without the Canadian tax checks (``canadian``)."""
    return (WARNING, "US_TAX_NOT_CHECKED", f"Company {company} is not checked for Canadian tax ({why}): its tax "
            "is not checked here, confirm it is right")  # fmt: skip


def us_keyed_findings(output: dict[str, Any], settings: Any) -> list[tuple[str, str, str]]:
    """What is said of a US company's invoice whose tax Settings → JD Edwards E1 keys (``jde_voucher.us_keyed``,
    D-312), in place of ``US_TAX_NOT_CHECKED``: the sales tax charged, keyed as the voucher's tax
    (``US_SALES_TAX_KEYED``); none charged, the use tax that may be due (``US_USE_TAX``). ``output``: the coding with
    its voucher's tax area (``schema.COMPANY_TAX``); one neither its PO line nor its supplier gives is the voucher's own
    finding (``JDE_TAX_AREA``)."""
    from ..erp import jde_settings, jde_voucher

    own = jde_settings.for_voucher(output, settings)
    given = output.get(COMPANY_TAX) or {}
    area = str(given.get("tax_area") or "").strip()
    where = f"tax area {area} ({given['from']})" if area and given.get("from") else f"tax area {area or '(none)'}"
    charged = sum(float(t.get("tax_amount") or 0) for t in output.get("tax_lines") or [] if isinstance(t, dict))
    if abs(charged) > 0.004:
        return [(INFO, "US_SALES_TAX_KEYED", f"The sales tax charged ({charged:,.2f}) is keyed as the voucher's tax: "
                 f"code {own.sales_tax_code}, {where}; its rate is not checked here")]  # fmt: skip
    rate, units = jde_voucher.use_tax(output, own)
    worked = (f": {units / 100:,.2f} at {rate:g}%, its rate in Settings → JD Edwards E1" if rate is not None
              else f" (no rate for tax area {area or '(none)'} in Settings → JD Edwards E1: no amount is worked out "
              "here)")  # fmt: skip
    return [(WARNING, "US_USE_TAX", "No sales tax charged: use tax may be due, at the rate of where it is delivered "
             f"(the ship-to's). The voucher is keyed with code {own.use_tax_code} on {where}, for JD Edwards to work "
             f"it out and accrue it{worked}")]  # fmt: skip
