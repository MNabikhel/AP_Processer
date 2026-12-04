"""What a JD Edwards tax area holds on a day (D-367): its taxes (GST, HST, PST, QST) and their rates, so a voucher's
tax area can be checked against the tax on its pay item (``jde_voucher``).

With JD Edwards' tax areas loaded (F4008, ``JdeSettings.tax_areas``): the area's row in force that day
(``jde_settings.area_in_force``, D-342), each of its rate lines matched to the law's tax of that rate (5% the GST, 7%
BC's PST, 9.975% the QST...), its lines marked VAT Expense left out (a share kept in the expense, not a tax: J-04,
D-343). Without them, or an area they don't have in force: the law's rates (``data/canada_tax_rates.csv``) of the
provinces the tax map gives the area, an area shared by several holding only the taxes they have in common (the GST
of AB, BC and QC: ``jde_voucher._holds_pst``'s rule); a PST use tax area its province's PST. An area the map gives one
province alone may hold its PST or QST, or be its GST-only area (D-210): that tax is only believed held
(``AreaTaxes.unsure``), and no check holds a voucher on it. No area's name is in the code: they come from Settings and
the loaded F4008 only.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from ..coding.tax import PROVINCE_NAMES, PROVINCES, regime_on
from ..core.parsing import parse_date
from ..core.tax_setup import TaxRateTable
from .jde_settings import (
    HST_PROVINCES,
    PST_PROVINCES,
    JdeSettings,
    and_joined,
    area_in_force,
    tax_areas_compared,
)

ORDER = ("GST", "HST", "QST", "PST")  # the taxes an area may hold, as they are said
VAT_EXPENSE_LINES = (3, 4, 5)  # the lines a VAT Expense share may be on (J-04)
SHOWN = 8  # the areas named beside a box of the tax areas card and in what the fill leaves; the others counted


@dataclass(frozen=True)
class AreaTaxes:
    """What a tax area holds on a day: {tax: its rate, a percent}, whether JD Edwards' own rows said so (F4008
    loaded) or the law and the tax map did, and the taxes among them only believed held: the PST or QST of an area the
    map gives one province alone, which may be a GST-only area of that province (D-210), until F4008 says."""

    rates: dict[str, float]
    loaded: bool
    unsure: frozenset[str] = frozenset()
    kept: float = 0.0  # the share of the tax its VAT Expense line keeps in the expense, a percent (J-04; loaded only)

    @property
    def taxes(self) -> frozenset[str]:
        return frozenset(self.rates)

    @property
    def rate(self) -> float:
        """The rate of all its taxes, a percent (a VAT Expense share left out)."""
        return round(sum(self.rates.values()), 4)

    def said(self) -> str:
        """Its taxes in words: "GST and PST"."""
        names = [t for t in ORDER if t in self.rates]
        return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 2 else names)


def area_taxes(area: str, province: str, on: dt.date | None, settings: JdeSettings,
               rates: TaxRateTable | None = None) -> AreaTaxes | None:  # fmt: skip
    """What tax area ``area`` holds on ``on`` (today when None) for a voucher whose place of supply is ``province``;
    None when that can't be told: no area, a loaded row with a rate no tax of the law has, or no province to read the
    law's rates for."""
    area = area.strip().upper()
    if not area:
        return None
    rates, on = rates or TaxRateTable.load(), on or dt.date.today()
    row = settings.tax_areas.get(area)
    era = area_in_force(row, on) if isinstance(row, dict) else None
    if era is not None and era.get("unread"):
        return None  # (a VAT Expense mark AP Coder can't read: J-80, held by ``jde_voucher``)
    if era is not None and isinstance(era.get("rates"), list):
        return _loaded(era, [province, *_provinces(area, settings), *PROVINCES], on, rates)
    return _by_law(area, province, on, settings, rates)


def use_area_misfit(area: str, province: str, on: dt.date, settings: JdeSettings,
                    rates: TaxRateTable | None = None) -> tuple[str, str] | None:  # fmt: skip
    """Why ``province``'s PST use tax area ``area`` can't take the use tax code on ``on``: (what JD Edwards' tax
    areas as loaded say it holds, what JD Edwards would do), when they don't have it hold the province's PST alone at
    its rate: JD Edwards accrues the use tax at the area's rate (J-35) and shares a tax amount out between the area's
    taxes (J-39). None when it does, or with the tax areas not loaded. The voucher's hold (``jde_voucher``) and
    Settings' tax areas card (``areas_compared``) both say it."""
    if not settings.tax_areas:
        return None
    rates = rates or TaxRateTable.load()
    held = area_taxes(area, province, on, settings, rates)
    law = round(100 * (rates.rate_for("PST", province, on) or 0.0), 4)
    if held is not None and held.loaded and held.taxes == {"PST"} and abs(held.rates["PST"] - law) <= 0.0005:
        return None
    if held is None or not held.loaded:
        return (f"is not in JD Edwards' tax areas as loaded on {on}, or holds a rate no tax has",
                "JD Edwards would not accrue the PST as owed")  # fmt: skip
    if held.taxes == {"PST"}:
        return (f"holds the PST at {held.rates['PST']:g}% in JD Edwards' tax areas as loaded",
                "JD Edwards would accrue the PST at that rate")  # fmt: skip
    return (f"holds the {held.said()} in JD Edwards' tax areas as loaded",
            "JD Edwards would share the PST it accrues out between the area's taxes")  # fmt: skip


def areas_compared(table: Mapping[str, Mapping[str, Any]], settings: JdeSettings, rates: TaxRateTable | None = None,
                   on: dt.date | None = None) -> list[str]:  # fmt: skip
    """What Settings' tax areas card says of JD Edwards' tax areas ``table`` (``tax_area_table``) on ``on`` (today
    when None): ``jde_settings.tax_areas_compared``'s lines, and a line for each PST use tax area that doesn't hold
    its province's PST alone at its rate, for which a voucher is held (``use_area_misfit``, B-3183)."""
    rates, on = rates or TaxRateTable.load(), on or dt.date.today()
    said = tax_areas_compared(table, settings, rates, on)
    loaded = replace(settings, tax_areas=dict(table))
    for province, area in sorted(settings.pst_use_tax_areas.items()):
        if area and (found := use_area_misfit(area, province, on, loaded, rates)) is not None:
            said.append(f"{province}: the PST use tax area {area} {found[0]}: {found[1]}, so a voucher on it is held "
                        "to key by hand.")  # fmt: skip
    if unread := sorted(a for a, row in table.items() if isinstance(row, dict) and any(
            era.get("unread") for era in row.get("eras") or [])):  # fmt: skip
        said.append(f"{_few(unread)}: a line of {'each' if len(unread) > 1 else 'it'} is marked VAT Expense where AP "
                    "Coder can't read it (line 1 or 2, which JD Edwards lets only lines 3 to 5 be, or a mark other "
                    f"than R, Y, 1 or blank): a voucher on {'any of them' if len(unread) > 1 else 'it'} is held to "
                    "key by hand.")  # fmt: skip
    halves: dict[tuple[str, str], list[str]] = {}  # (an area of half the GST: B-3372) {(area, tax): provinces}
    for province, row in sorted(settings.tax_map.items()):
        if province in PROVINCES and half_rate(row.tax_area, province, on, loaded, rates):
            halves.setdefault((row.tax_area, "HST" if province in HST_PROVINCES else "GST"), []).append(province)
    for (area, tax), provinces in halves.items():  # (said once, naming the rows that hold it: B-3447)
        whose = f"{provinces[0]}'s" if len(provinces) == 1 else "their"
        said.append(f"{and_joined(provinces)}: the tax area {area} holds half the {tax}'s rate with no line marked VAT "
                    f"Expense (a way to recover half the {tax} on meals): it is not {whose} own tax area, and a "
                    "voucher on it is held.")  # fmt: skip
    if settings.gst_only_area and half_rate(settings.gst_only_area, "", on, loaded, rates):  # (the GST's: B-3423)
        said.append(f"The GST-only tax area {settings.gst_only_area} holds half the GST's rate with no line marked VAT "
                    "Expense (a way to recover half the GST on meals): it is not a GST-only tax area, and a voucher on "
                    "it is held.")  # fmt: skip
    for province, area in sorted(settings.meals_areas.items()):
        if area and (half := half_rate(area, province, on, loaded, rates)):
            tax = "HST" if province in HST_PROVINCES else "GST"
            said.append(f"{province}: the meals tax area {area} holds {half[0]:g}% in JD Edwards' tax areas, half the "
                        f"{tax}'s {half[1]:g}%, with no line marked VAT Expense: it is not a meals tax area (one rate "
                        f"line and a VAT Expense line of 50%), so {province}'s meals go on {province}'s own tax area "
                        "with the half not claimable on the G/L lines.")  # fmt: skip
    return said


def half_rate(area: str, province: str, on: dt.date, settings: JdeSettings,
              rates: TaxRateTable | None = None) -> tuple[float, float] | None:  # fmt: skip
    """(its rate, the federal tax's) when tax area ``area``'s row in force on ``on`` in JD Edwards' tax areas as loaded
    is one line at half ``province``'s GST or HST rate with no line marked VAT Expense: a company's own way to recover
    half the tax on meals, never a meals tax area (that is one rate line and a VAT Expense line of 50%: J-04, D-343) nor
    a province's (B-3372). None otherwise, or with the tax areas not loaded."""
    row = settings.tax_areas.get(area.strip().upper()) if area else None
    era = area_in_force(row, on) if isinstance(row, dict) else None
    if era is None or era.get("not_recoverable") or not isinstance(era.get("rates"), list):
        return None
    lines = [float(r) for r in era["rates"] if r]
    rates = rates or TaxRateTable.load()
    federal = round(100 * (rates.rate_for("HST" if province in HST_PROVINCES else "GST", province, on) or 0.0), 4)
    if len(lines) == 1 and federal and abs(2 * lines[0] - federal) < 0.0005:
        return lines[0], federal
    return None


def _laws(on: dt.date, rates: TaxRateTable) -> dict[str, dict[str, float]]:
    """{province: {each tax of its law on ``on``: its rate, a percent}}, its taxes in ``ORDER``: a rate two of them
    share (Saskatchewan's GST and PST, both 5% to 2017-03-22) is read as the first, the GST, on every run (B-3167)."""
    return {p: {t: round(100 * (rates.rate_for(t, p, on) or 0.0), 4) for t in ORDER if t in regime_on(p, on, rates)}
            for p in PROVINCES}  # fmt: skip


def _loaded(era: Any, provinces: list[str], on: dt.date, rates: TaxRateTable,
            laws_of: dict[str, dict[str, float]] | None = None) -> AreaTaxes | None:  # fmt: skip
    """An F4008 row's taxes: each rate line the law's tax of that rate in the first of ``provinces`` that has one.
    ``laws_of``: ``_laws`` of ``on``, worked out once for many areas."""
    laws_of = laws_of or _laws(on, rates)
    laws = [laws_of[p] for p in dict.fromkeys(p for p in provinces if p in PROVINCES)]
    found: dict[str, float] = {}
    kept = 0.0  # the lines that are no tax: the VAT Expense share's (J-04)
    for n, rate in enumerate(era.get("rates") or [], 1):
        if not rate:
            continue
        tax = next((t for law in laws for t, r in law.items() if abs(r - float(rate)) < 0.0005), "")
        if tax and tax not in found:
            found[tax] = float(rate)
        elif n in VAT_EXPENSE_LINES and era.get("not_recoverable"):
            kept += float(rate)
        else:
            return None  # a rate the law has no tax of: can't be told
    if abs(kept - float(era.get("not_recoverable") or 0.0)) > 0.0005 or not found:
        return None
    return AreaTaxes(found, True, kept=round(kept, 4))


def _provinces(area: str, settings: JdeSettings) -> list[str]:
    """The provinces the tax map gives ``area``."""
    return [p for p, row in settings.tax_map.items() if p in PROVINCES and row.tax_area.strip().upper() == area]


def _by_law(area: str, province: str, on: dt.date, settings: JdeSettings, rates: TaxRateTable) -> AreaTaxes | None:
    """The law's taxes of the provinces the tax map gives ``area`` (those they all have); a PST use tax area's, its
    province's PST; an area the map doesn't give: the voucher's province's taxes."""
    if area == settings.gst_only_area:  # (Settings' GST-only tax area, D-368)
        return AreaTaxes({"GST": round(100 * (rates.rate_for("GST", province, on) or 0.0), 4)}, False)
    use = [p for p, a in settings.pst_use_tax_areas.items() if a.strip().upper() == area]
    if use:
        return _common(use, on, rates, only=("PST",))
    found = _common(_provinces(area, settings) or [province], on, rates, first=province)
    if found is None or len(_provinces(area, settings)) > 1:
        return found
    return AreaTaxes(found.rates, False, frozenset(t for t in found.rates if t in ("PST", "QST")))


def _common(provinces: Iterable[str], on: dt.date, rates: TaxRateTable, only: tuple[str, ...] = (),
            first: str = "") -> AreaTaxes | None:  # fmt: skip
    """The taxes every one of ``provinces`` has on ``on``, at the rate of ``first`` among them (else the first's)."""
    provinces = [p for p in provinces if p in PROVINCES]
    if not provinces:
        return None
    held = frozenset.intersection(*(regime_on(p, on, rates) for p in provinces))
    if only:
        held &= frozenset(only)
    at = first if first in provinces else provinces[0]
    found = {t: round(100 * (rates.rate_for(t, at, on) or 0.0), 4) for t in ORDER if t in held}
    return AreaTaxes(found, False) if found else None


@dataclass(frozen=True)
class Period:
    """A tax area's rate over a stretch of days: ``start`` to ``end`` (None: open)."""

    rate: float
    start: dt.date | None
    end: dt.date | None


def periods(area: str, province: str, settings: JdeSettings, rates: TaxRateTable | None = None) -> list[Period]:
    """Each rate tax area ``area`` has had or will have, a period each (the whole tax, a VAT Expense share left out),
    by date: its F4008 rows when loaded, else the law's rate changes (``data/canada_tax_rates.csv``) of the taxes
    ``area_taxes`` gives it."""
    area, rates = area.strip().upper(), rates or TaxRateTable.load()
    row = settings.tax_areas.get(area)
    if isinstance(row, dict) and isinstance(row.get("eras"), list):
        out = []
        for era in row["eras"]:
            start, end = parse_date(era.get("effective") or ""), parse_date(era.get("expired") or "")
            held = _loaded(era, [province, *_provinces(area, settings), *PROVINCES], start or end or dt.date.today(),
                           rates)  # fmt: skip
            if held is not None:
                out.append(Period(held.rate, start, end))
        return out
    provinces = {*_provinces(area, settings), province, ""}
    days = sorted({r.effective_from for r in rates.rates if r.province in provinces and r.tax_type in ORDER})
    out = []
    for n, day in enumerate(days):
        held = _by_law(area, province, day, settings, rates)
        end = days[n + 1] - dt.timedelta(days=1) if n + 1 < len(days) else None
        if held is None:
            continue
        if out and out[-1].rate == held.rate and out[-1].end == day - dt.timedelta(days=1):
            out[-1] = Period(held.rate, out[-1].start, end)
        else:
            out.append(Period(held.rate, day, end))
    return out


def misfit(on_item: Iterable[str], held: AreaTaxes) -> tuple[list[str], list[str]]:
    """(the taxes the area holds that the pay item doesn't carry, the ones the pay item carries that the area doesn't
    hold), each in ``ORDER``; a tax only believed held (``AreaTaxes.unsure``) is in neither. The GST and the HST count
    as one: either is an area's one federal line, and which of them is charged is a question of its rate, not of a
    tax JD Edwards would share the tax amount out to (J-39)."""
    item = {_federal(t) for t in on_item}
    area = {_federal(t) for t in held.taxes}
    more = [t for t in ORDER if t in held.taxes - held.unsure and _federal(t) not in item]
    missing = [t for t in ORDER if t in set(on_item) - held.unsure and _federal(t) not in area]
    return more, missing


def _federal(tax: str) -> str:
    return "GST" if tax == "HST" else tax


def in_force(settings: JdeSettings, on: dt.date) -> dict[str, Mapping[str, Any] | None]:
    """{each area of JD Edwards' tax areas as loaded: its row in force on ``on`` (``area_in_force``), None when none
    is}: the dates of each area read once for the offers of one page (B-3531)."""
    return {area: area_in_force(row, on) if isinstance(row, dict) else None for area, row in settings.tax_areas.items()}


def offered_areas(settings: JdeSettings, on: dt.date | None = None, rates: TaxRateTable | None = None,
                  eras: Mapping[str, Mapping[str, Any] | None] | None = None) -> dict[str, Any]:  # fmt: skip
    """The areas of JD Edwards' tax areas as loaded that can be each setting of the tax areas card on ``on`` (today
    when None), offered to a person, never set alone: {"gst_only": [areas of one GST line], "meals": {province: [areas
    of its one federal tax at its rate, 50% on a VAT Expense line (D-343, D-372)]}, "use": {PST province: [areas of
    one line at its PST rate]}}. Nothing without F4008 loaded. ``eras``: ``in_force`` of ``on``, read once for both
    this and ``province_offers``."""
    rates, on = rates or TaxRateTable.load(), on or dt.date.today()
    eras = in_force(settings, on) if eras is None else eras
    out: dict[str, Any] = {"gst_only": [], "meals": {}, "use": {}}
    laws_of = _laws(on, rates)  # (the law's taxes, worked out once for every area: B-3159)
    law = {(t, p): round(100 * (rates.rate_for(t, p, on) or 0.0), 4) for p in PROVINCES for t in ORDER}
    asked = [("gst_only", "AB", "GST", 0.0),  # (Alberta: the GST alone)
             *(("meals", p, "HST" if p in HST_PROVINCES else "GST", 50.0) for p in PROVINCES if p != "QC"),
             *(("use", p, "PST", 0.0) for p in PST_PROVINCES)]  # fmt: skip

    for area in sorted(settings.tax_areas):
        era = eras.get(area.strip().upper())
        if era is None or not isinstance(era.get("rates"), list) or era.get("unread"):
            continue  # (not loaded: the law's taxes, never offered; nor a mark that can't be read, J-80)
        lines = [float(r) for r in era["rates"] if r]
        mapped = _provinces(area.strip().upper(), settings)
        for what, province, tax, kept in asked:
            if not any(abs(r - law[tax, province]) < 0.0005 for r in lines):  # (no line at the rate asked)
                continue
            held = _loaded(era, [province, *mapped, *PROVINCES], on, rates, laws_of)
            if (held is not None and set(held.rates) == {tax} and abs(held.kept - kept) < 0.0005
                    and abs(held.rates[tax] - law[tax, province]) < 0.0005):  # fmt: skip
                if what == "gst_only":
                    out[what].append(area)
                else:
                    out[what].setdefault(province, []).append(area)
    return out


def province_offers(settings: JdeSettings, on: dt.date | None = None, rates: TaxRateTable | None = None,
                    eras: Mapping[str, Mapping[str, Any] | None] | None = None) -> dict[str, list[str]]:  # fmt: skip
    """{province: the areas of JD Edwards' tax areas as loaded that hold its taxes on ``on`` (today when None), each
    at the law's rate, and nothing more: no other tax and no VAT Expense share}: what can be its row of the tax map.
    An area fits every province whose taxes it holds (a GST and 7% PST area fits BC and MB alike). Nothing without
    F4008 loaded. ``eras``: ``in_force`` of ``on``, as ``offered_areas``."""
    rates, on = rates or TaxRateTable.load(), on or dt.date.today()
    eras = in_force(settings, on) if eras is None else eras
    laws_of = _laws(on, rates)
    out: dict[str, list[str]] = {}
    for area in sorted(settings.tax_areas):
        era = eras.get(area)
        if era is None or not isinstance(era.get("rates"), list) or era.get("not_recoverable") or era.get("unread"):
            continue
        for province in PROVINCES:
            law = laws_of[province]
            if not law or abs(sum(law.values()) - float(era.get("rate") or 0.0)) > 0.0005:
                continue  # (its rates add up to another rate than the province's taxes)
            held = _loaded(era, [province, *PROVINCES], on, rates, laws_of)
            if (
                held is not None
                and held.rates.keys() == law.keys()
                and all(abs(held.rates[t] - r) < 0.0005 for t, r in law.items())
            ):
                out.setdefault(province, []).append(area)
    for province in HST_PROVINCES:  # (an HST area for the province its description names first: D-398)
        if province in out:
            out[province] = [a for group in _hst_groups(out[province], province, settings) for a in group]
    return out


def _hst_groups(areas: list[str], province: str, settings: JdeSettings) -> tuple[list[str], ...]:
    """``areas`` (each at ``province``'s HST rate) by what their descriptions name (``_named``, D-398): (those naming
    ``province`` alone, those naming it and another, those naming none, those naming other provinces only)."""
    named = {a: _named(a, settings, list(PROVINCES)) for a in areas}
    return ([a for a in areas if named[a] == [province]],
            [a for a in areas if province in named[a] and len(named[a]) > 1],
            [a for a in areas if not named[a]],
            [a for a in areas if named[a] and province not in named[a]])  # fmt: skip


@dataclass(frozen=True)
class AreasFilled:
    """What "Use JD Edwards' tax areas" puts in the tax areas card's boxes (``filled_from_jde``), shown before it is
    saved: each box's value (the ones it fills, the others as saved), what it changes, what it leaves for the person
    and why, the explanation code that fits each province's area and the areas that can be each province's (offered,
    never set)."""

    tax_map: dict[str, str]
    gst_only: str
    meals: dict[str, str]
    use: dict[str, str]
    changed: list[str]
    left: list[str]
    codes: dict[str, str]
    offers: dict[str, list[str]]  # {province: the areas that can be its} (``province_offers``)


# A province's names a tax area's description may give besides its English one (``PROVINCE_NAMES``): in French, and
# the short names (D-398). Matched without accents, capitals or hyphens.
OTHER_NAMES = {"BC": ("Colombie-Britannique",), "NB": ("Nouveau-Brunswick",), "NL": ("Newfoundland", "Terre-Neuve"),
               "NS": ("Nouvelle-Écosse",), "NT": ("Territoires du Nord-Ouest",), "PE": ("Île-du-Prince-Édouard", "PEI"),
               "QC": ("Québec",)}  # fmt: skip


def _plain(text: str) -> str:
    """``text`` in capitals, without accents, each run of other than letters and digits one space, a space each end."""
    import unicodedata

    folded = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return f" {re.sub(r'[^A-Z0-9]+', ' ', folded.upper()).strip()} "


# Each province's names a description may give (``_named``), each ``_plain``: folded once, not once an area (B-3531).
PLAIN_NAMES = {p: tuple(_plain(name) for name in (PROVINCE_NAMES.get(p, ""), *OTHER_NAMES.get(p, ())) if name)
               for p in {**PROVINCE_NAMES, **OTHER_NAMES}}  # fmt: skip


def _named(area: str, settings: JdeSettings, provinces: list[str]) -> list[str]:
    """Those of ``provinces`` the description of ``area`` in JD Edwards' tax areas names: by its code as a word in
    capitals, or its name in English or French (``OTHER_NAMES``). "on" in small letters is the word, not Ontario
    ("HST on purchases", B-3375), and so is "ON" in a description all in capitals ("GST ON MEALS")."""
    given = str((settings.tax_areas.get(area) or {}).get("description") or "")
    words = _plain(given)
    codes = set(re.findall(r"[A-Za-z0-9]+", given))  # (its words as written, capitals and small letters: B-3375)
    found = []
    for p in provinces:
        code = p in codes and not (p == "ON" and given.upper() == given)
        if code or any(name in words for name in PLAIN_NAMES.get(p, ())):
            found.append(p)
    return found


def _sorted_out(
    offers: dict[str, list[str]],
    settings: JdeSettings,
    said: list[str],
    what: str,
    away: dict[str, list[str]] | None = None,
) -> dict[str, list[str]]:
    """``offers`` ({province: areas}) with each area that holds a provincial sales tax (a PST or the QST) and fits
    several provinces kept for the one its description names (``_named``), else for none, said in ``said``: JD
    Edwards credits a PST it accrues to the area's own authority (J-33), so one province's area is never put in for
    another by its rates alone. ``away``: {province: those of its areas sorted out as naming another province}."""
    by_area: dict[str, list[str]] = {}
    for province, areas in offers.items():
        for area in areas:
            by_area.setdefault(area, []).append(province)
    out = {p: list(areas) for p, areas in offers.items()}
    elsewhere: dict[tuple[str, str], list[str]] = {}  # (province, the one named): its areas sorted out
    alike: dict[tuple[tuple[str, ...], tuple[str, ...]], list[str]] = {}  # (provinces, those named): areas left
    for area, provinces in by_area.items():
        if len(provinces) < 2 or not set(provinces) & {*PST_PROVINCES, "QC"}:
            continue
        named = _named(area, settings, provinces)
        for p in provinces:
            if named != [p]:
                out[p].remove(area)
            if len(named) == 1 and named != [p]:
                elsewhere.setdefault((p, named[0]), []).append(area)
                if away is not None:
                    away.setdefault(p, []).append(area)
        if len(named) != 1:
            alike.setdefault((tuple(provinces), tuple(named)), []).append(area)
    for (provinces, named), areas in alike.items():  # (one line a group, a few named, as below)
        two = len(provinces) == 2
        which = ("both" if two else " and ".join(named)) if named else ("neither" if two else "none of them")
        if len(areas) == 1:
            said.append(f"{areas[0]} fits {what} of {' and '.join(provinces)} alike by its rates, and its description "
                        f"names {which}: put it in the one it is for (one click beside it).")  # fmt: skip
        else:
            said.append(f"{len(areas)} areas fit {what} of {' and '.join(provinces)} alike by their rates "
                        f"({_few(areas)}; all are listed on the JD Edwards files page, under the tax areas loaded), "
                        f"and their descriptions name {which}: put in each province's box the one that is its own "
                        "(one click beside the box, or type it).")  # fmt: skip
    for (p, name), areas in elsewhere.items():  # (one line a group, a few named: an area a job is hundreds, B-3370)
        one = len(areas) == 1
        said.append(
            f"{p}: {_few(areas)} {'fits' if one else 'fit'} {what} by {'its' if one else 'their'} rates, but "
            f"{'its description names' if one else 'their descriptions name'} {name}: not put in here."
        )
    return out


def own_first(offers: dict[str, list[str]], settings: JdeSettings) -> dict[str, list[str]]:
    """The areas offered beside each province's box (``offers``: ``province_offers``, or ``offered_areas``' "use"),
    its own first, by the split the fill uses: those the fill keeps for it (``_sorted_out``; an HST province's naming
    it alone, ``_hst_groups``), then those naming it with another or naming none. Left out: an HST province's areas
    whose description names another province only, and another province's area holding a PST or the QST that fits
    several provinces (``_sorted_out``), which one click would put in this province's box, its tax credited to the
    other's authorities (J-05). A GST-only area named for another province is still offered (the GST has one
    authority, J-05). Typed in the box, an area left out is still saved (``named_elsewhere``)."""
    away: dict[str, list[str]] = {}
    kept = _sorted_out(offers, settings, [], "", away)
    out = {}
    for p, areas in offers.items():
        if p in HST_PROVINCES:
            mine, shared, unnamed, _others = _hst_groups(areas, p, settings)
            out[p] = mine + shared + unnamed
        else:
            out[p] = kept[p] + [a for a in areas if a not in kept[p] and a not in away.get(p, [])]
    return out


def named_elsewhere(area: str, province: str, settings: JdeSettings) -> list[str]:
    """The provinces the description of ``area`` in JD Edwards' tax areas names when it names others than
    ``province`` only (``_named``); [] when it names ``province``, names none, or ``area`` is not loaded."""
    named = _named(area.strip().upper(), settings, list(PROVINCES)) if area.strip() else []
    return [] if province in named else named


def _few(areas: list[str]) -> str:
    return ", ".join(areas[:SHOWN]) + (f" and {len(areas) - SHOWN} more" if len(areas) > SHOWN else "")


def _hst_sorted(fits: dict[str, list[str]], settings: JdeSettings, said: list[str]) -> dict[str, list[str]]:
    """``fits`` ({province: the areas that fit its taxes}) with each HST province's sorted by what the areas'
    descriptions name (``_hst_groups``, D-398): the one area naming it alone is put in (a box already holding another
    that fits keeps it); an area naming other provinces only, never; one naming none, only when it alone fits, as
    before. What is left, and why, said in ``said``."""
    out = dict(fits)
    for p in HST_PROVINCES:
        if not (areas := fits.get(p)):
            continue
        mine, shared, unnamed, others = _hst_groups(areas, p, settings)
        rest = shared + unnamed
        was = settings.tax_map[p].tax_area.strip().upper() if p in settings.tax_map else ""
        if others:
            one = len(others) == 1
            said.append(f"{p}: {_few(others)} {'fits' if one else 'fit'} the taxes by {'its' if one else 'their'} "
                        f"rates, but {'its description names' if one else 'their descriptions name'} another "
                        "province: not put in here.")  # fmt: skip
        if len(mine) == 1 and was in rest:
            out[p] = [was]
            said.append(f"{p}: {was} is kept; {mine[0]} is the area whose description names {p} (one click beside "
                        "it).")  # fmt: skip
        elif len(mine) == 1:
            out[p] = mine
            if rest:
                too = "fits by its rates" if len(rest) == 1 else "fit by their rates"
                said.append(f"{p}: {mine[0]} was put in: its description names {p}; {_few(rest)} {too} too (one "
                            "click beside it).")  # fmt: skip
        elif not mine and len(rest) == 1 and others:
            out[p] = []
            said.append(f"{p}: {rest[0]} fits the taxes by its rates and its description names no province: put it "
                        f"in if it is {p}'s (one click beside it).")  # fmt: skip
        else:
            out[p] = mine + rest
    return out


def filled_from_jde(settings: JdeSettings, qst_recovered: bool, on: dt.date | None = None,
                    rates: TaxRateTable | None = None) -> AreasFilled:  # fmt: skip
    """The tax areas card filled from JD Edwards' tax areas as loaded, in force on ``on`` (today when None): each
    province whose taxes one area alone holds (``province_offers``) takes it, as do the GST-only tax area, each
    province's meals tax area and each PST use tax area when one area alone fits (``offered_areas``, D-383); an area
    of a PST that fits two provinces' (BC's and MB's 7%) goes only to the one its description names (``_sorted_out``).
    A box with none or several areas that fit keeps its value and is said in ``left``; one whose value changes is said
    in ``changed`` (was → now). The codes stay the person's: ``codes`` offers the one that fits the area left in each
    province's box (J-07, J-31), as loaded: on an area of all the province's taxes, C for the GST and a PST the supplier
    charged, not recovered; V for the GST or the HST alone, and for the GST and the QST when the QST is recovered
    (``qst_recovered``), none for a Quebec area while the QST is kept in the expense; on a GST-only area, V, its PST or
    QST kept in the expense (D-210), none with the QST recovered; on any other, none."""
    rates, on = rates or TaxRateTable.load(), on or dt.date.today()
    eras = in_force(settings, on)
    offers = offered_areas(settings, on, rates, eras)
    left: list[str] = []
    every = province_offers(settings, on, rates, eras)
    fits = _hst_sorted(_sorted_out(every, settings, left, "the taxes"), settings, left)
    uses = _sorted_out(offers["use"], settings, left, "the PST")
    changed: list[str] = []
    none: dict[str, list[str]] = {}

    def put(kind: str, where: str, was: str, areas: list[str], offered: list[str] | None = None) -> str:
        if len(areas) > SHOWN:  # (hundreds may fit: the first few named, B-3370)
            left.append(f"{where}: {len(areas)} areas fit ({', '.join(areas[:SHOWN])} and {len(areas) - SHOWN} "
                        "more), so none was put in: choose one (one click beside it, or type it).")  # fmt: skip
        elif len(areas) > 1:
            left.append(f"{where}: {', '.join(areas)} all fit, so none was put in: choose one (one click beside it).")
        elif not areas:
            if not offered:  # (an area sorted out is said already)
                none.setdefault(kind, []).append(where.split()[0])
        elif areas[0] != was:
            changed.append(f"{where}: {was or '(blank)'} → {areas[0]}")
        return areas[0] if len(areas) == 1 else was

    tax_map = {p: put("province", p, settings.tax_map[p].tax_area if p in settings.tax_map else "", fits.get(p, []),
                      every.get(p))
               for p in PROVINCES}  # fmt: skip
    gst_only = put("GST-only", "GST-only tax area", settings.gst_only_area, offers["gst_only"])
    meals = {p: put("meals", f"{p} meals tax area", settings.meals_areas.get(p, ""), offers["meals"].get(p, []))
             for p in PROVINCES if p != "QC"}  # fmt: skip
    use = {p: put("use", f"{p} PST use tax area", settings.pst_use_tax_areas.get(p, ""), uses.get(p, []),
                  offers["use"].get(p))
           for p in PST_PROVINCES}  # fmt: skip
    kinds = {"province": "holds the taxes of {} alone at their rates", "GST-only": "holds the GST alone",
             "meals": "is a meals tax area of {}", "use": "holds the PST of {} alone"}  # fmt: skip
    for kind, where in none.items():
        left.append(f"No area of JD Edwards' tax areas {kinds[kind].format(', '.join(where))}: "
                    f"left as {'it is' if len(where) == 1 else 'they are'}.")  # fmt: skip
    laws_of = _laws(on, rates)
    codes: dict[str, str] = {}
    for province, area in tax_map.items():  # (the code that fits the area in the box, not the province's taxes)
        taxes = set(laws_of[province])
        held = area_taxes(area, province, on, settings, rates) if area else None
        if held is None or not held.loaded or held.kept:
            continue
        if area in every.get(province, []):
            if "PST" in taxes:
                codes[province] = "C"
            elif "QST" not in taxes or qst_recovered:
                codes[province] = "V"
        elif (
            held.taxes == {"GST"}
            and "HST" not in taxes
            and abs(held.rates["GST"] - laws_of[province].get("GST", 0.0)) < 0.0005
            and ("QST" not in taxes or not qst_recovered)
        ):  # a GST-only area: V, its PST or QST kept in the expense (D-210); a QST recovered can't go on it
            codes[province] = "V"
    if said := _quebec_held(settings, tax_map.get("QC", ""), gst_only, offers["gst_only"], qst_recovered, on, rates):
        left.append(said)
    return AreasFilled(
        tax_map,
        gst_only,
        {p: a for p, a in meals.items() if a},
        {p: a for p, a in use.items() if a},
        changed,
        left,
        codes,
        every,
    )


def _quebec_held(settings: JdeSettings, area: str, gst_only: str, fitting: list[str], qst_recovered: bool,
                 on: dt.date, rates: TaxRateTable) -> str:  # fmt: skip
    """What the fill leaves for the person when it leaves Quebec on ``area``, one that holds the GST and the QST, under
    code V with the QST kept in the expense and no GST-only tax area (``gst_only``): a Quebec voucher's tax amount is
    then the GST alone, held on that area (``jde_voucher._check_area_fits``, B-3129, J-39). The two ways out: a
    GST-only tax area (of the areas ``fitting`` it, when there are any), or the QST set to recoverable (B-3575). ""
    otherwise."""
    row = settings.tax_map.get("QC")
    if qst_recovered or gst_only or not area or row is None or row.code.strip().upper() != "V":
        return ""
    held = area_taxes(area, "QC", on, settings, rates)
    if held is None or not held.loaded or not {"GST", "QST"} <= held.taxes:
        return ""
    way = ("Choose the GST-only tax area (one click beside it)" if fitting else
           "None of JD Edwards' tax areas as loaded holds the GST alone for the GST-only tax area: have one set up in "
           "JD Edwards and the tax areas loaded again")  # fmt: skip
    return (f"QC: {area} holds the GST and the QST, but the QST is kept in the expense (GL accounts & tax), so under "
            "code V a Quebec voucher's tax amount is the GST alone, which JD Edwards would share out between the "
            f"area's two taxes: such a voucher is held. {way}, or set the QST to recoverable if it is (GL accounts & "
            "tax).")  # fmt: skip


def _nothing(code: str) -> str:
    return ""


@dataclass(frozen=True)
class Offered:
    """What JD Edwards' Standard Voucher Entry offers a voucher (J-74): the business unit's tax rate/area when it has
    one (F0006 TXA1, ``unit``: by its code), else the supplier's (F0401 TXA2), and always the supplier's tax
    explanation code (F0401 EXR2): ``supplier`` gives a supplier's (area, code) by its number, ("", "") for one not
    loaded. ``units_known``: the business units loaded give areas (some unit has one), so a unit without one has
    none; else a unit's is unknown (a units file without its Tax Rate/Area column, B-3315)."""

    supplier: Callable[[str], tuple[str, str]]
    unit: Callable[[str], str] = _nothing
    units_known: bool = False


def offered_by(store: Any) -> Offered:
    """What voucher entry offers, as loaded: the supplier master's area and code (``Store.vendor_info``) and the
    business units' areas (``Store.unit_tax_areas``)."""
    units = store.unit_tax_areas()

    def supplier(an8: str) -> tuple[str, str]:
        info = store.vendor_info(an8) or {}
        return str(info.get("tax_area") or ""), str(info.get("tax_code") or "")

    return Offered(supplier, lambda code: units.get(code.strip(), ""), bool(units))


def offered_said(offered: Offered, an8: str, unit: str, area: str, code: str, province: str,
                 settings: JdeSettings) -> str:  # fmt: skip
    """What the keying sheet says under a voucher of supplier ``an8`` keyed with tax area ``area`` and explanation
    code ``code`` on header business unit ``unit`` ("" when none is keyed) when Standard Voucher Entry will offer
    another (``Offered``, J-74): the area (the business unit's or the supplier's) and the supplier's code, whose each
    is; the one keyed is the tax map's for the invoice's province (or another of Settings' areas: the GST-only, meals
    or use tax area). "" when what it offers agrees with what is keyed, or it offers nothing."""
    own_area, own_code = (text.strip().upper() for text in offered.supplier(an8))
    unit_area = offered.unit(unit).strip().upper() if unit else ""
    area, code = area.strip().upper(), code.strip().upper()
    offers_area = unit_area or own_area
    other_area, other_code = bool(offers_area) and offers_area != area, bool(own_code) and own_code != code
    if not (other_area or other_code):
        return ""
    whose = f"business unit {unit}'s" if unit_area else "this supplier's" if unit and offered.units_known else (
        "this supplier's, unless the business unit has one")  # fmt: skip
    offers = [*([f"tax area {offers_area} ({whose})"] if other_area else []),
              *([f"tax explanation code {own_code} (this supplier's)"] if other_code else [])]  # fmt: skip
    row = settings.tax_map.get(province)
    gives = "the tax map gives" if row is not None and row.tax_area.strip().upper() == area else "Settings give"
    keyed = [*([area or "no tax area"] if other_area else []), *([f"code {code}" if code else "no code"]
                                                              if other_code else [])]  # fmt: skip
    return (
        f"JD Edwards will offer {' and '.join(offers)}; {gives} {' and '.join(keyed)} for "
        f"{province or 'this invoice'}: key what is below."
    )
