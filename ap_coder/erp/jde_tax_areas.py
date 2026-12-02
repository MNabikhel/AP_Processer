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
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..coding.tax import PROVINCES, regime_on
from ..core.parsing import parse_date
from ..core.tax_setup import TaxRateTable
from .jde_settings import HST_PROVINCES, PST_PROVINCES, JdeSettings, area_in_force

ORDER = ("GST", "HST", "QST", "PST")  # the taxes an area may hold, as they are said
VAT_EXPENSE_LINES = (3, 4, 5)  # the lines a VAT Expense share may be on (J-04)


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
    if era is not None and isinstance(era.get("rates"), list):
        return _loaded(era, [province, *_provinces(area, settings), *PROVINCES], on, rates)
    return _by_law(area, province, on, settings, rates)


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


def offered_areas(settings: JdeSettings, on: dt.date | None = None,
                  rates: TaxRateTable | None = None) -> dict[str, Any]:  # fmt: skip
    """The areas of JD Edwards' tax areas as loaded that can be each setting of the tax areas card on ``on`` (today
    when None), offered to a person, never set alone: {"gst_only": [areas of one GST line], "meals": {province: [areas
    of its one federal tax at its rate, 50% on a VAT Expense line (D-343, D-372)]}, "use": {PST province: [areas of
    one line at its PST rate]}}. Nothing without F4008 loaded."""
    rates, on = rates or TaxRateTable.load(), on or dt.date.today()
    out: dict[str, Any] = {"gst_only": [], "meals": {}, "use": {}}
    laws_of = _laws(on, rates)  # (the law's taxes, worked out once for every area: B-3159)
    law = {(t, p): round(100 * (rates.rate_for(t, p, on) or 0.0), 4) for p in PROVINCES for t in ORDER}
    asked = [("gst_only", "AB", "GST", 0.0),  # (Alberta: the GST alone)
             *(("meals", p, "HST" if p in HST_PROVINCES else "GST", 50.0) for p in PROVINCES if p != "QC"),
             *(("use", p, "PST", 0.0) for p in PST_PROVINCES)]  # fmt: skip

    for area in sorted(settings.tax_areas):
        row = settings.tax_areas.get(area.strip().upper())
        era = area_in_force(row, on) if isinstance(row, dict) else None
        if era is None or not isinstance(era.get("rates"), list):
            continue  # (not loaded: the law's taxes, never offered)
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
