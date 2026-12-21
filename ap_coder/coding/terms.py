"""Payment terms: when an invoice is due and whether an early-payment discount is on offer.

Terms are read as printed ("Net 30", "2/10 Net 30", "1% 15 days, net 45", "Due on receipt",
"Payable dans les 30 jours"...). The due date is the one printed on the invoice when there is one,
otherwise the invoice date plus the net days of the terms, otherwise the organisation's default
(Settings, 30 days unless changed).

JD Edwards gives a supplier's terms as a code ("N"). Its payment terms table (F0014, loaded on JD Edwards files, D-266)
says what each code means: its discount and net days, read as the words they stand for (``jde_words``: "2/10 Net
30"), so a supplier's code counts as JD Edwards counts it (``jde_meaning``; the store reads it so: ``vendor_terms``).

Entry points: ``parse_terms``, ``payment`` (due date and discount), ``payment_findings`` (the checks),
``describe`` and ``terms_key`` (the standard wording, the key of the JD Edwards terms table); ``JDE_TERMS_ALIASES``,
``jde_table`` (the F0014 export read), ``jde_meaning``.
"""

from __future__ import annotations

import calendar
import datetime as dt
import functools
import json
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any

from ..core.headers import jde_names
from ..core.parsing import parse_date
from ..core.safe import parse_amount
from .money import times

DEFAULT_TERMS_DAYS = 30
# Where the due date comes from (Settings → Review): the invoice, its printed due date or terms (as always), or the
# supplier's own terms in the supplier list, as JD Edwards keys a voucher with none given (J-65): a company's choice.
DUE_FROM_SETTING = "due_date_from"
DUE_FROM_INVOICE, DUE_FROM_SUPPLIER = "invoice", "supplier"
# An approved invoice's meta: its kept due date followed the supplier's own terms, never sent as the invoice's
DUE_KEPT_FROM_SUPPLIER = "due_from_supplier"
WARNING, INFO = "warning", "info"
DUE_SOON_DAYS = 7

_RECEIPT = re.compile(
    r"(on|upon|due on|payable on|at)\s+receipt|sur\s+r[ée]ception|[àa]\s+r[ée]ception|comptant|cash on delivery|"
    r"\bcod\b|immediate(ly)?|due now",
    re.IGNORECASE,
)
_EOM = re.compile(r"\b(eom|end of (the )?month|fin de mois)\b", re.I)
# "EOM" spelled "E.O.M." (its last full stop too, so "E.O.M. 30" reads as "EOM 30") or "fin du mois", the latter only
# alone, after the days or after "net": read as "EOM" only where it is said of the terms (``_eom_written_out``).
_EOM_SPELLED = re.compile(r"\b(?:e\.\s?o\.\s?m\b\.?|(?P<fin>fin\s*du\s*mois\b))", re.I)
_FIN_DU_MOIS_AFTER = re.compile(r"(?:\A\W*|\d\s*|\bjours?\s*|\bnet\s*)\Z", re.I)
# Around it in its clause, only the words of terms: a statement, a delivery or a credit at the month's end moves no due
# date, and "1 month E.O.M.", "fin du mois d'avril" or "E.O.M. on the 10th" is not the end of the invoice's own month.
_TERMS_ONLY = re.compile(
    r"(?:[\W\d_]|(?<![^\W\d_])(?:terms?|conditions?|payment|paiement|payable|paid|due|net|n|days?|jours?|j|"
    r"from|after|the|of|at|by|within|in|if|dans|les|sous|[aà]|la|en|invoice|date|discount|escompte|or|ou|and|et)(?![^\W\d_]))*",
    re.I,
)
_TERMS_ONLY_AFTER = re.compile(
    r"(?:[\W\d_]|(?<![^\W\d_])(?:net|n|days?|jours?|j|de|la|l|date|factur(?:e|ation)|courant|discount|escompte|plus|"
    r"or|ou|and|et)(?![^\W\d_]))*(?<!\bde)(?<!\bla)(?<!\bdate)\W*",  # ("fin du mois de": another word was cut off)
    re.I,
)
# Right before it: a rate with no days of its own ("2% E.O.M., net 30", "2% discount if paid by E.O.M."), or a choice
# ("Net 30 or E.O.M.").
_NOT_ITS_DAYS = re.compile(r"(?:(?:%|\bdiscount\b|\bescompte\b)\D*|\b(?:or|ou)\s*)\Z", re.I)
# After it, what makes it another month's end or a day after it ("Fin du mois, le 10", "E.O.M. (following)").
_ANOTHER_DAY = re.compile(
    r"\b(?:suivant|prochain|subs[ée]quent|ult[ée]rieur|qui\s*suit|apr[eè]s|following|next|after|prox|second|"
    r"m\s*\+|le\s*(?:\d|dix\b|quinze\b)|\d+\s*(?:(?:st|nd|rd|th|er|e|[eè]me)\b|months?\b|mois\b))",
    re.I,
)
# "E.O.M. + 10", "Fin du mois -10": days after it or before it, unless they say days.
_AND_A_NUMBER = re.compile(r"\s*(?:[-–+]|plus\b)\s*\d+(?!\d|[.,]\d|\s*(?:%|/|days?\b|jours?\b|j\b))", re.I)
# A rate and its days ("2% 10", "2% si payé dans les 10", "2/10"): the numbers left are the net days, one at most.
_A_RATE = re.compile(r"\d+(?:[.,]\d+)?\s*%\D*\d*|(?<![\d/.,-])\d(?:[.,]\d+)?\s*/\s*\d+(?![\d/-])")
# Between the same terms said in two languages: "Net 30 days E.O.M. / Net 30 jours fin du mois", "... (30 jours ...)"
_BOTH_LANGUAGES = re.compile(r"(?<=[^\d\s])\s*[/|;(\n]\s*|\s[-–—/]\s")
_LABEL = re.compile(r"[^\d:]{0,40}:")
# A discount: 2/10 net 30, 2/10 EOM net 30, 2/10 EOM, 1.5/15 n60 (a net part or EOM is required, and the rate
# must look like a discount, so "Due 10/15 net 45" stays a date), 2% 10 net 30, 2% discount if paid within 10 days,
# "Net 30, 2% 10" (the word "days" may be left out), 2/10/N30 (B-1461), 2/10 or net 30 (B-1485).
_SLASH = re.compile(
    r"(?<![\d/.,])(\d(?:[.,]\d+)?)\s*%?\s*/\s*(\d+)\s*(?:days?)?\s*(?:eom\b)?\s*[,;/]?\s*(?:(?:or|ou)\s+)?"
    r"(?:n(?:et)?\s*[:/\-–]?\s*(\d+)|(?<=eom))",
    re.I,
)
# The net first and a slash discount after it ("Net 1 month, 2/10", "Net 30 or 2/10"): read as "2/10 Net 1 month"
# (B-1486). The discount's days end the number, so a date after the net ("Net 30, 1/15/2026") stays a date.
_NET_THEN_SLASH = re.compile(
    r"(\bn(?:et)?\s*[:/\-–]?\s*\d{1,3}(?:\s*(?:days?|jours?|months?|mois))?)\s*[,;]?\s*(?:(?:or|ou)\s+)?"
    r"(\d(?:[.,]\d+)?\s*%?\s*/\s*\d+)\b(?![/.,]\d)",
    re.I,
)
_DISCOUNT = [
    _SLASH,
    re.compile(r"(?<![\d/.,])(\d+(?:[.,]\d+)?)\s*%\s*(\d+)\s*[,;]?\s*n(?:et)?\s*[:/\-–]?\s*(\d+)", re.I),
    re.compile(
        r"(?<![\d/.,])(\d+(?:[.,]\d+)?)\s*%\s*(?:discount|escompte)?\s*(?:if paid|si pay[ée]e?)?"
        r"\s*(?:within|in|dans les|sous)?\s*(\d+)\b(?!\s*%|[.,]\d)"
        r"(?!\s*(?:months?|mois|years?|yrs?|ans?|ann[ée]es?|weeks?|wks?|semaines?)\b)\s*(?:days?|jours?)?",
        re.I,
    ),
]
# A fraction of a percent: "1/2% 10 net 30" is a 0.5% discount (never 2%); with a whole number before it, "1 1/2%"
# or "1-1/2%", 1.5% (never 0.5%), unless that number is days ("Net 5 1/2% 10", "2% 5 1/2% 10").
_FRACTION_PCT = re.compile(r"(?<![\d/.,])(?:(\d)(?:\s+|\s*-\s*))?(\d)\s*/\s*(\d)\s*%")
_NET_BEFORE = re.compile(r"(?:\bn(?:et)?\s*[:/\-–]?|%\s*/?)\s*$", re.I)
# A fraction printed as one sign before a percent ("1½%"); not after a longer number ("12½%": never 0.5%).
_FRACTION_SIGN = re.compile(r"(?<!\d)(?<!\d[.,])(\d?)([\u00bc-\u00be\u2150-\u215e])(?=\s*%)")
# A rate charged on late payment, not a discount: "1.5% 1 month interest", "2% 30 days past due".
_INTEREST = re.compile(
    r"interest|int[ée]r[êe]ts?|per\s+month|par\s+mois|monthly|\blate\b|overdue|past\s+due|retard|arrears|penalt|"
    r"p[ée]nalit",
    re.I,
)
# Where one clause of the terms ends: "," ";" a full stop (not a decimal point) or a spaced dash.
_CLAUSE_END = re.compile(r"[,;]|\.(?!\d)|\s[-–—/]\s")


def _clause(text: str, start: int, end: int) -> str:
    """The clause of ``text`` around ``text[start:end]`` (the whole of "Interest of 2% 30 days after due date")."""
    before = [m.end() for m in _CLAUSE_END.finditer(text, 0, start)]
    after = _CLAUSE_END.search(text, end)
    return text[before[-1] if before else 0 : after.start() if after else len(text)]


def _discount_clause(text: str, start: int, end: int) -> str:
    """The clause around a discount, for the interest words that would make it a late-payment rate. When another
    rate follows in the same clause ("2/10 net 30 interest 1.5% per month"), the words after the discount are that
    rate's, so the clause stops at the discount."""
    before = [m.end() for m in _CLAUSE_END.finditer(text, 0, start)]
    after = _CLAUSE_END.search(text, end)
    first, last = before[-1] if before else 0, after.start() if after else len(text)
    return text[first : end if "%" in text[end:last] else last]


def fractions_written_out(text: str) -> str:
    """``text`` with a fraction sign before a percent written out: "1½%" is "1.5%" (its 1 is never net days: "30 days
    net 1½% 10 days"), "½%" is "1/2%" (``_FRACTION_PCT``)."""

    def written(m: re.Match[str]) -> str:
        if m[1]:
            return f"{int(m[1]) + unicodedata.numeric(m[2]):g}"
        return " " + unicodedata.normalize("NFKC", m[2]).replace("\u2044", "/")

    return _FRACTION_SIGN.sub(written, text)


def _fraction_pct(m: re.Match[str]) -> str:
    whole, num, den = m.group(1), int(m.group(2)), int(m.group(3))
    if not den:
        return m.group(0)
    if whole and _NET_BEFORE.search(m.string, 0, m.start()):  # "Net 5 1/2% 10": the net days, then the rate
        return m.string[m.start() : m.start(2)] + f"{num / den:g}%"
    return f"{int(whole or 0) + num / den:g}%"


def _eom_written_out(text: str) -> str:
    """``text`` with "E.O.M." and "fin du mois" as "EOM" where they are said of the terms; anywhere else they are left
    as printed, which moves no due date."""

    def said(m: re.Match[str]) -> str:
        before, after = text[: m.start()], text[m.end() :]
        starts = [0, *(c.end() for c in _CLAUSE_END.finditer(before))]
        clause = next((before[at:] for at in reversed(starts) if re.search(r"\w", before[at:])), "")  # ("30 jours, ")
        if m["fin"] and not _FIN_DU_MOIS_AFTER.search(before):
            return m.group()
        if not _TERMS_ONLY.fullmatch(clause) or _NOT_ITS_DAYS.search(clause) or _RECEIPT.search(before):
            return m.group()
        first, *later = _CLAUSE_END.split(after)
        # After the days, a new sentence or a late-payment rate ("Net 30 E.O.M. Overdue accounts are charged 2%")
        if re.search(r"\d", before) and (_INTEREST.search(first) or (not m["fin"] and re.match(r"\s+[A-Z]", after))):
            later, first = [first, *later], ""
        rest = " ; ".join([first, *(c for c in later if not _INTEREST.search(c))])
        if not _TERMS_ONLY_AFTER.fullmatch(_A_RATE.sub(" ", first)) or _AND_A_NUMBER.match(after):
            return m.group()
        if _ANOTHER_DAY.search(rest) or _ANOTHER_DAY.search((first or after).split(",")[0]):
            return m.group()
        numbers = [n for part in (before, rest) for n in re.findall(r"\d+", _A_RATE.sub(" ", part))]
        if days := [n for n in numbers if len(n) <= 3 or re.fullmatch(r"(?:19|20)\d\d", n)]:
            numbers = days  # ("Net 30 E.O.M. PO 4471": a number too long to be days, and no year)
        if len(numbers) > 1 or (not numbers and _A_RATE.search(rest)):  # ("Net 30 E.O.M. 10"; "Due E.O.M., 2% 10 days")
            return m.group()
        return " EOM " if m["fin"] else "EOM "

    return _EOM_SPELLED.sub(said, text)


def _eom(text: str) -> bool:
    """EOM terms ("Net 30 EOM", "fin de mois"). End of month in a late-payment clause ("interest charged at end of
    month on overdue accounts") says when interest is charged, not where the terms count from."""
    for m in _EOM.finditer(text):
        before = [c.end() for c in _CLAUSE_END.finditer(text, 0, m.start())]
        if not _INTEREST.search(text, before[-1] if before else 0, m.start()):
            return True
    return False


# "2/10 EOM" prints no net days: the usual reading is that the net amount is due 20 days after the discount date.
EOM_NET_AFTER_DISCOUNT = 20
_MONTHS = r"(?:months?|mois)\b"
_WEEKS = r"(?:weeks?|wks?|semaines?)\b"
_NOT_NET_DAYS = r"(?!\s*(?:" + _MONTHS + "|" + _WEEKS + r"|prox|%)|[.,]\d+\s*%)"
# (pattern, days in each unit it counts). "Net 1 month", "Net 2 weeks" and "Net 10 prox" are not 1, 2 or 10 days.
# "Net 45", "Net: 45", "Net - 45", "NET-45", "N45"; then "30 EOM" and "EOM 30" (days after the end of the month: the
# EOM itself is read by ``_eom``, D-62), days, "45 net" and weeks. Not a rate's own figures ("Net 0.5%").
_NET = [
    (re.compile(r"\bn(?:et)?\s*[:/\-–]?\s*(\d{1,3})\b" + _NOT_NET_DAYS, re.I), 1),
    (re.compile(r"(?<![\d/.,%])\b(\d{1,3})\s*(?:days?\s*)?eom\b|\beom\s*[:\-–]?\s*(\d{1,3})\b(?!\s*(?:%|/))", re.I), 1),
    (re.compile(r"(\d{1,3})\s*(?:days?|jours?)\b", re.I), 1),
    (re.compile(r"(?<![\d/.,%])\b(\d{1,3})\s*net\b", re.I), 1),
    (re.compile(r"(\d{1,2})\s*" + _WEEKS, re.I), 7),
]
# "Net 10 prox" (proximo): due on the 10th of the month after the invoice's. Not a discount's day ("2/10th prox").
_PROX = re.compile(r"(?<![\d/.,])\b(?:n(?:et)?\s*/?\s*)?(\d{1,2})(?:st|nd|rd|th)?\s*prox(?:imo)?\b", re.I)
# A discount by a day of the next month: "2/10th prox net 30th", "2% 10th prox", "1/10 prox net 25 prox".
_PROX_DISCOUNT = re.compile(
    r"(?<![\d/.,])(\d(?:[.,]\d+)?)\s*(?:%\s*/?|/)\s*(\d{1,2})(?:st|nd|rd|th)?\s*prox(?:imo)?\b", re.I
)
# After a prox discount, "net 30th" is the 30th of the next month (a plain "net 30" stays 30 days).
_NET_ORDINAL = re.compile(r"\bn(?:et)?\s*/?\s*(\d{1,2})(?:st|nd|rd|th)\b", re.I)
# A day of the invoice's own month, the next month's once it has come ("Net 15th of the month": JD Edwards' proximate
# month 0, B-3076); after a discount's net, the same or a day of the next month ("2/10 Net 25th prox").
_OF_THE_MONTH = r"(?:st|nd|rd|th)\s+(of\s+the\s+month)\b(?!\s+(?:following|after|next))"
_MONTH_DAY = re.compile(r"\bn(?:et)?\s*/?\s*(\d{1,2})" + _OF_THE_MONTH, re.I)
_DAY_AFTER_NET = re.compile(r"(?:st|nd|rd|th)?\s*prox(?:imo)?\b|" + _OF_THE_MONTH, re.I)
# Weeks, counted as days before anything else is read: "2% 2 weeks net 30" is a 14-day discount.
_IN_WEEKS = re.compile(r"(?<![\d/.,])\b(\d{1,2})\s*" + _WEEKS, re.I)
# Net months ("Net 1 month", "net 2 mois"): calendar months from the invoice date, up to a year ("Net 12 months",
# B-1487).
_NET_MONTHS = re.compile(r"\bn(?:et)?\s*/?\s*(\d{1,2})\s*" + _MONTHS, re.I)


def _net_months(text: str) -> int | None:
    for m in _NET_MONTHS.finditer(text):
        if not _INTEREST.search(_clause(text, m.start(), m.end())) and 0 < int(m.group(1)) <= 12:
            return int(m.group(1))
    return None


def _add_months(day: dt.date, months: int) -> dt.date:
    """The same day ``months`` calendar months later, or the last day of a shorter month (Jan 31 + 1 -> Feb 28)."""
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    if year > dt.MAXYEAR:
        raise OverflowError("date value out of range")
    return dt.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


# The most a term is read as: more net days, or a discount for more days or of a larger rate, is not read.
NET_DAYS_MOST, DISCOUNT_DAYS_MOST, DISCOUNT_PCT_BELOW = 180, 60, 20


def _net_days(text: str, *, outside_interest: bool = False) -> int | None:
    """``outside_interest``: days in a late-payment clause ("2% per month on accounts over 30 days") are left out:
    they say when interest starts, which is the net days only when nothing else says when it is due."""
    for pattern, unit in _NET:
        for m in pattern.finditer(text):
            if outside_interest and pattern is not _NET[0][0] and _INTEREST.search(_clause(text, m.start(), m.end())):
                continue
            n = int(next(g for g in m.groups() if g is not None))
            if 0 <= n * unit <= NET_DAYS_MOST:
                return n * unit
    return None


def _prox_discount(text: str) -> Terms | None:
    """A discount by a day of the next month, with the net due on a later prox day, in net days or (none printed)
    on the discount's day."""
    for m in _PROX_DISCOUNT.finditer(text):
        if _INTEREST.search(_discount_clause(text, m.start(), m.end())):
            continue
        pct, day = float(m.group(1).replace(",", ".")), int(m.group(2))
        if not (0 < pct < 20 and 1 <= day <= 31):
            continue
        rest = text[m.end() :]
        ordinal = _NET_ORDINAL.search(rest)
        net_day = _prox_day(rest) or (int(ordinal.group(1)) if ordinal and 1 <= int(ordinal.group(1)) <= 31 else None)
        if net_day:
            return Terms(net_days=30, discount_pct=pct, discount_prox_day=day, prox_day=net_day)
        net = _net_days(rest, outside_interest=True)
        if net is not None:
            return Terms(net_days=net, discount_pct=pct, discount_prox_day=day)
        return Terms(net_days=30, discount_pct=pct, discount_prox_day=day, prox_day=day)
    return None


def _prox_day(text: str) -> int | None:
    for m in _PROX.finditer(text):
        if not _INTEREST.search(_clause(text, m.start(), m.end())) and 1 <= int(m.group(1)) <= 31:
            return int(m.group(1))
    return None


def _month_day(text: str) -> int | None:
    for m in _MONTH_DAY.finditer(text):
        if not _INTEREST.search(_clause(text, m.start(), m.end())) and 1 <= int(m.group(1)) <= 31:
            return int(m.group(1))
    return None


@dataclass(frozen=True)
class Terms:
    net_days: int | None = None
    discount_pct: float | None = None  # 2.0 for 2%
    discount_days: int | None = None
    on_receipt: bool = False
    eom: bool = False  # counted from the end of the invoice's month ("Net 30 EOM")
    net_months: int | None = None  # "Net 1 month": calendar months (net_days then holds about 30 a month)
    prox_day: int | None = None  # "Net 10 prox": that day of the next month (net_days then holds about 30)
    this_month: bool = False  # prox_day is of the invoice's own month, the next one's once it has come (B-3076)
    discount_prox_day: int | None = None  # "2/10th prox": the discount runs to that day of the next month
    # JD Edwards' rules (F0014, D-302): due on a fixed day ("Due 2026-12-31": net_days then holds 0), or in equal
    # payments that many days apart, the first at the net days ("Net 30 in 3 payments 30 days apart").
    fixed_due: str | None = None
    splits: int | None = None
    split_days: int | None = None


@dataclass(frozen=True)
class Payment:
    due: dt.date | None
    source: str  # "printed", "terms", "default" or ""
    terms: Terms
    discount_by: dt.date | None = None
    discount_amount: float = 0.0

    def days_left(self, today: dt.date | None = None) -> int | None:
        return None if self.due is None else (self.due - (today or dt.date.today())).days

    def discount_open(self, today: dt.date | None = None) -> bool:
        return self.discount_by is not None and self.discount_by >= (today or dt.date.today())

    def instalments(self) -> list[dt.date]:
        """Each payment's due date: the terms' split payments as JD Edwards makes them, the first on the due date
        (D-302); else the due date alone."""
        if self.due is None:
            return []
        if not self.terms.splits or self.source not in ("terms", "vendor"):
            return [self.due]
        return [self.due + dt.timedelta(days=(self.terms.split_days or 0) * n) for n in range(self.terms.splits)]


# JD Edwards' fixed due date and split payments as ``jde_words`` writes them (D-302).
_FIXED_DUE = re.compile(r"due\s+(\d{4}-\d{2}-\d{2})", re.I)
_SPLITS = re.compile(r"\s+in\s+(\d{1,2})\s+payments\s+(\d{1,3})\s+days\s+apart$", re.I)


@functools.lru_cache(maxsize=4096)  # a report reads the terms of every approved invoice: most say the same (D-110)
def parse_terms(text: str | None) -> Terms:
    text = (text or "").strip()
    if not text or text.startswith(JDE_UNSUPPORTED):  # (a JD Edwards rule not worked out: no terms, never a guess)
        return Terms()
    if fixed := _FIXED_DUE.fullmatch(text):
        return Terms(net_days=0, fixed_due=fixed.group(1)) if _date(fixed.group(1)) else Terms()
    if split := _SPLITS.search(text):
        first, (splits, apart) = _read_terms(text[: split.start()]), (int(g) for g in split.groups())
        plain = first.net_days is not None and not (first.on_receipt or first.eom or first.prox_day or
                                                    first.discount_prox_day or first.net_months)  # fmt: skip
        return replace(first, splits=splits, split_days=apart) if plain and splits > 1 and apart > 0 else Terms()
    return _read_terms(text)


def _read_terms(text: str) -> Terms:
    if not text:
        return Terms()
    if twice := _said_twice(text):
        return twice
    written = _eom_written_out(text)
    terms = _read_written(written)
    if written != text and terms.eom and terms.net_days == 0 and re.search(r"\d", text):
        return _read_written(text)  # days it could not read ("30 j E.O.M."): never the end of the invoice's own month
    return terms


def _said_twice(text: str) -> Terms | None:
    """The end of month terms ``text`` says in two languages ("Net 30 days E.O.M. / Net 30 jours fin du mois"): what
    each part reads as, read alone. None when they differ, or it says them once."""
    if not _EOM_SPELLED.search(text):
        return None
    label = _LABEL.match(text)
    parts = [p for p in _BOTH_LANGUAGES.split(text[label.end() if label else 0 :]) if re.search(r"\w", p)]
    read = {_read_terms(p) for p in parts} if len(parts) > 1 else set()
    terms = read.pop() if len(read) == 1 else Terms()
    return terms if terms.eom and terms.net_days else None


def _read_written(text: str) -> Terms:
    eom = _eom(text)
    # "30 fin de mois", "end of month 30": read as "30 EOM" and "EOM 30" (B-674, D-62).
    text = _EOM.sub("EOM", text)
    text = _FRACTION_PCT.sub(_fraction_pct, fractions_written_out(text))
    text = _IN_WEEKS.sub(lambda m: f"{int(m.group(1)) * 7} days", text)
    text = _NET_THEN_SLASH.sub(r"\2 \1,", text)  # the net still ends its clause ("Net 1 month, 2/10 interest ...")
    if prox_discount := _prox_discount(text):
        return prox_discount
    months = _net_months(text)
    for pattern in _DISCOUNT:
        for m in pattern.finditer(text):
            if _INTEREST.search(_discount_clause(text, m.start(), m.end())):
                continue  # a late-payment rate ("1.5% per month on overdue accounts"), not a discount
            pct = float(m.group(1).replace(",", "."))
            days = int(m.group(2))
            net = int(m.group(3)) if m.lastindex and m.lastindex >= 3 and m.group(3) else None
            day = _DAY_AFTER_NET.match(text, m.end(3)) if net is not None and 1 <= net <= 31 else None
            if day and 0 < pct < DISCOUNT_PCT_BELOW and 0 < days <= DISCOUNT_DAYS_MOST:  # "2/10 Net 25th prox"
                return Terms(net_days=30, discount_pct=pct, discount_days=days, prox_day=net,
                             this_month=bool(day.group(1)))  # fmt: skip
            if net is not None and re.match(r"\s*" + _MONTHS, text[m.end(3) :], re.I):
                net = None  # "2/10 Net 1 month": a month, not 1 day (B-1460)
            if net is None and months:  # "2% 10 days, net 1 month"
                net = 30 * months
            if net is None:  # "Net 45, 1% 15 days" or "2% 10 days, net 30": the net days are elsewhere
                net = _net_days(text[: m.start()] + " " + text[m.end() :])
            if net is None and eom:  # "2/10 EOM": 2% by the 10th after month end, the net 20 days later
                net = days + EOM_NET_AFTER_DISCOUNT
            if 0 < pct < DISCOUNT_PCT_BELOW and 0 < days <= DISCOUNT_DAYS_MOST:
                in_months = months if months and net == 30 * months else None
                return Terms(net_days=net, discount_pct=pct, discount_days=days, eom=eom, net_months=in_months)
    # Before "on receipt": "Net 30 days upon receipt of invoice" is net 30. "Due on receipt, 2% per month on accounts
    # over 30 days" is due on receipt: the days of an interest clause count only when nothing else gives the terms.
    if months:
        return Terms(net_days=30 * months, eom=eom, net_months=months)
    net = _net_days(text, outside_interest=True)
    if net is not None:
        return Terms(net_days=net, eom=eom)
    if prox := _prox_day(text):
        return Terms(net_days=30, prox_day=prox)
    if day := _month_day(text):
        return Terms(net_days=30, prox_day=day, this_month=True)
    if _RECEIPT.search(text):
        return Terms(net_days=0, on_receipt=True)
    net = _net_days(text)
    if net is not None:
        return Terms(net_days=net, eom=eom)
    # "Net EOM", "Due EOM": no days printed, so due at the end of the invoice's month.
    return Terms(net_days=0, eom=True) if eom else Terms()


def _ordinal(day: int) -> str:
    return f"{day}{'th' if 10 <= day % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')}"


def terms_label(t: Terms) -> str:
    """What terms mean, in one standard wording ("Net 30", "2/10 Net 30", "Net 30 EOM", "Due on receipt", "Net 10th
    prox"...), "" when nothing was understood. It reads back as the same terms (``parse_terms``), so it is the key of
    the JD Edwards payment terms table (D-91): "Net 30", "30 days" and "N30" are one row."""
    if t.fixed_due:
        return f"Due {t.fixed_due}"
    if t.splits:
        first = terms_label(replace(t, splits=None, split_days=None))
        return f"{first} in {t.splits} payments {t.split_days} days apart"
    if t.on_receipt:
        return "Due on receipt"
    if t.net_days is None:
        return ""
    eom = " EOM" if t.eom else ""
    if t.discount_pct and t.discount_prox_day:
        net = f"Net {_ordinal(t.prox_day)} prox" if t.prox_day else f"Net {t.net_days}"
        return f"{t.discount_pct:g}/{_ordinal(t.discount_prox_day)} prox {net}"
    day = f"Net {_ordinal(t.prox_day)} {'of the month' if t.this_month else 'prox'}" if t.prox_day else ""
    if t.discount_pct and t.discount_days is not None:
        net = f"Net {t.net_months} month{'s' if t.net_months > 1 else ''}" if t.net_months else f"Net {t.net_days}"
        return f"{t.discount_pct:g}/{t.discount_days}{eom} {day or net}"
    if t.prox_day:
        return day
    if t.net_months:
        return f"Net {t.net_months} month{'s' if t.net_months > 1 else ''}{eom}"
    if t.eom and not t.net_days:
        return "Due end of month"
    return f"Net {t.net_days}{eom}"


def terms_key(text: str | None) -> str:
    """The standard wording of printed terms (``terms_label``), "" when they are not understood."""
    return terms_label(parse_terms(text))


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value or "")[:10]) if value else None
    except ValueError:
        return None


def _prox(invoice_date: dt.date, day: int, this_month: bool = False) -> dt.date:
    """That day of the month after the invoice's, or the last day of a shorter one (Net 30 prox in January: Feb 28);
    ``this_month``: of the invoice's own month while that day is still to come (B-3076)."""
    if this_month:
        same = invoice_date.replace(day=min(day, calendar.monthrange(invoice_date.year, invoice_date.month)[1]))
        if same > invoice_date:
            return same
    next_month = _add_months(invoice_date.replace(day=1), 1)
    return next_month.replace(day=min(day, calendar.monthrange(next_month.year, next_month.month)[1]))


def _start(invoice_date: dt.date, terms: Terms) -> dt.date:
    """Where the terms count from: the invoice date, or the end of its month for EOM terms."""
    if not terms.eom:
        return invoice_date
    return (invoice_date.replace(day=1) + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)


def payment(coding: dict[str, Any], default_days: int = DEFAULT_TERMS_DAYS, vendor_terms: str = "",
            supplier_first: bool = False) -> Payment:  # fmt: skip
    """Due date and discount for an invoice (``coding`` as stored: ai_output / final_output). Terms printed on
    the invoice come first, then ``vendor_terms`` (the vendor master's), then ``default_days``. ``supplier_first``
    (Settings → Review, ``Store.due_from_supplier``, D-406): the vendor master's terms, once understood, come before
    the printed due date and terms, their discount too; the printed ones are left as read."""
    printed_terms = (coding.get("payment_terms") or "").strip()
    terms = parse_terms(printed_terms)
    from_vendor = False
    own = parse_terms(vendor_terms) if supplier_first and vendor_terms else Terms()
    if own.net_days is not None or own.on_receipt:
        terms, from_vendor = own, True
    elif vendor_terms and terms.net_days is None and not terms.on_receipt:  # none printed, or unreadable ("As agreed")
        vendor = parse_terms(vendor_terms)
        if vendor.net_days is not None or vendor.on_receipt:
            if terms.discount_pct:  # "2% 10 days" printed: the vendor master gives the net days, not the discount
                vendor = replace(
                    vendor, discount_pct=terms.discount_pct, discount_days=terms.discount_days,
                    discount_prox_day=terms.discount_prox_day,
                )  # fmt: skip
            terms, from_vendor = vendor, True
    invoice_date = _date(coding.get("invoice_date"))
    try:
        if invoice_date:  # a placeholder 9999-12-31: nothing can be counted from it
            _start(invoice_date, terms) + dt.timedelta(days=max(terms.net_days or 0, terms.discount_days or 0,
                                                                default_days, 0))  # fmt: skip
            if terms.net_months:
                _add_months(_start(invoice_date, terms), terms.net_months)
            for day in (terms.prox_day, terms.discount_prox_day):
                if day:
                    _prox(invoice_date, day)
    except OverflowError:
        invoice_date = None
    # The supplier's own terms count from the invoice date: with none to count from, the printed date stands (B-3678)
    printed = None if from_vendor and supplier_first and invoice_date else _date(coding.get("due_date"))
    if printed:
        due, source = printed, "printed"
    elif invoice_date and terms.net_days is not None:
        start = _start(invoice_date, terms)
        if terms.fixed_due:
            due = _date(terms.fixed_due)
        elif terms.prox_day:
            due = _prox(invoice_date, terms.prox_day, terms.this_month)
        elif terms.net_months:
            due = _add_months(start, terms.net_months)
        else:
            due = start + dt.timedelta(days=terms.net_days)
        source = "vendor" if from_vendor else "terms"
    elif invoice_date:
        due, source = invoice_date + dt.timedelta(days=default_days), "default"
    else:
        due, source = None, ""
    discount_by, amount = None, 0.0
    total = float(coding.get("grand_total") or 0)
    if terms.discount_pct and terms.discount_prox_day and invoice_date and total > 0:
        discount_by = _prox(invoice_date, terms.discount_prox_day)
        amount = times(float(coding.get("subtotal") or total), terms.discount_pct / 100)  # half up (B-1864)
    elif terms.discount_pct and terms.discount_days is not None and invoice_date and total > 0:
        discount_by = _start(invoice_date, terms) + dt.timedelta(days=terms.discount_days)
        amount = times(float(coding.get("subtotal") or total), terms.discount_pct / 100)  # half up (B-1864)
    return Payment(due, source, terms, discount_by, amount)


LONG_OVERDUE_DAYS = 60  # past this, "Overdue since Dec 2012", not "Overdue by 5042 days" (B-469)
# An invoice dated after the day it is checked: a misread date, or a bill sent ahead; JD Edwards would get a G/L date in
# the future. A warning, and a person sees it (touchless_gates), B-811.
FUTURE_INVOICE_DAYS = 0
OLD_INVOICE_DAYS = 365  # an invoice dated more than this before today is flagged: a misread date, or a very late bill


def overdue_since(due: dt.date) -> str:
    """'Dec 2012': the month a long-overdue bill fell due."""
    return f"{due:%b %Y}"


def describe(p: Payment, today: dt.date | None = None) -> str:
    """'Due in 5 days (Oct 14)', 'Overdue by 3 days (Oct 10)', 'Overdue since Dec 2012', 'Due today'..."""
    left = p.days_left(today)
    if left is None:
        return "No due date"
    when = f"{p.due:%b} {p.due.day}"
    if left < -LONG_OVERDUE_DAYS:
        return f"Overdue since {overdue_since(p.due)}"
    if left < 0:
        return f"Overdue by {-left} day{'s' if left != -1 else ''} ({when})"
    if left == 0:
        return f"Due today ({when})"
    return f"Due in {left} day{'s' if left != 1 else ''} ({when})"


def payment_findings(
    coding: dict[str, Any], default_days: int = DEFAULT_TERMS_DAYS, today: dt.date | None = None,
    vendor_terms: str = "", received: dt.date | None = None, supplier_first: bool = False,
) -> list[tuple[str, str, str]]:  # fmt: skip
    """(severity, code, message) for ``validate_coding``: discounts on offer, due dates passed or odd.
    ``received``: the day AP Coder read the invoice (default ``today``): an invoice dated more than a year before it
    is noted (OLD_INVOICE_DATE, information only, B-476); one dated after ``today`` is a warning
    (FUTURE_INVOICE_DATE, B-811)."""
    today = today or dt.date.today()
    p = payment(coding, default_days, vendor_terms, supplier_first)
    findings: list[tuple[str, str, str]] = []
    invoice_date = _date(coding.get("invoice_date"))
    printed_due = _date(coding.get("due_date"))  # the date printed, whichever terms give the due date (D-406)
    if printed_due and invoice_date and printed_due < invoice_date:
        findings.append((WARNING, "DUE_BEFORE_INVOICE", f"due date {printed_due} is before the invoice date "
                         f"{invoice_date}"))  # fmt: skip
    if p.discount_open(today) and p.discount_by is not None:
        findings.append(
            (INFO, "DISCOUNT_AVAILABLE",
             f"{p.terms.discount_pct:g}% early-payment discount (about {p.discount_amount:,.2f}) if paid by "
             f"{p.discount_by:%b} {p.discount_by.day}")
        )  # fmt: skip
    if p.source == "default" and float(coding.get("grand_total") or 0) > 0:  # never silent (B-663)
        printed = (coding.get("payment_terms") or "").strip()
        if vendor_terms.startswith(JDE_UNSUPPORTED):  # the supplier's JD Edwards code, its rule not worked out (D-302)
            findings.append((INFO, "JDE_TERMS_UNSUPPORTED", f"{vendor_terms}, check the due date: it assumes "
                             f"{default_days} days (Settings → Review, Days to pay)"))  # fmt: skip
        else:
            what = f"Payment terms “{printed}” not understood" if printed else "Payment terms not found"
            findings.append((INFO, "TERMS_NOT_FOUND", f"{what}: the due date assumes {default_days} days (Settings → "
                             "Review, Days to pay). Check the invoice."))  # fmt: skip
    said = _from_supplier(coding, p, vendor_terms, default_days) if supplier_first else ""
    if said and float(coding.get("grand_total") or 0) > 0:
        findings.append((INFO, "TERMS_FROM_SUPPLIER", said))  # information only: it holds nothing back (D-406)
    left = p.days_left(today)
    if left is not None and left < 0 and float(coding.get("grand_total") or 0) > 0:
        ago = f"overdue since {overdue_since(p.due)}" if left < -LONG_OVERDUE_DAYS else f"{-left} days ago"
        findings.append((INFO, "PAYMENT_OVERDUE", f"due {p.due} ({ago}): late fees may apply"))
    if invoice_date and (invoice_date - today).days > FUTURE_INVOICE_DAYS:
        findings.append((WARNING, "FUTURE_INVOICE_DATE",
                         f"dated {invoice_date}, after today: check the date on the page; the G/L date would be in "
                         "the future"))  # fmt: skip
    # Information only: it blocks no approval, bulk or touchless; a credit note is often old on purpose (B-476).
    received = received or today
    if invoice_date and (received - invoice_date).days > OLD_INVOICE_DAYS and float(coding.get("grand_total") or 0) > 0:
        findings.append((INFO, "OLD_INVOICE_DATE",
                         f"dated {invoice_date}, more than a year before it was received: check the date on the "
                         "page"))  # fmt: skip
    return findings


def _from_supplier(coding: dict[str, Any], p: Payment, vendor_terms: str, default_days: int) -> str:
    """TERMS_FROM_SUPPLIER's words, with the due date from the supplier's own terms (D-406): the printed terms or due
    date that differ from the supplier's, which give it; or the supplier's not worked out, so the invoice's give it
    (or, with none printed, the days to pay: B-3681). "" when there is nothing to say."""
    shown = ("no due date is shown" if p.due is None
             else f"the due date shown counts {default_days} days to pay (Settings → Review)" if p.source == "default"
             else "the due date shown is the invoice's")  # fmt: skip
    shown += "; JD Edwards works out its own from its supplier master (Settings → Review)"
    if p.source != "vendor":
        if vendor_terms:
            return f"The supplier's own terms “{vendor_terms}” are not worked out: {shown}"
        return f"The supplier list has no terms for this supplier: {shown}"
    printed, printed_due = (coding.get("payment_terms") or "").strip(), _date(coding.get("due_date"))
    differ = printed and terms_key(printed) != terms_label(p.terms) or printed_due not in (None, p.due)
    if p.due is None or not differ:
        return ""
    what = [f"“{printed}”"] if printed else []
    what += [f"due {printed_due:%b} {printed_due.day}"] if printed_due else []
    return (f"Printed {', '.join(what)}; the supplier's own terms, {terms_label(p.terms)}, make it due {p.due:%b} "
            f"{p.due.day}: the due date follows the supplier's terms (Settings → Review)")  # fmt: skip


# --- JD Edwards' payment terms table (F0014, D-266) ---------------------------------------------------------------

JDE_TERMS_SETTING = "jde_payment_terms"  # the table as loaded: JSON {code: {description, discount_pct, ...}}
# Its columns: the build sheet's titles, JD Edwards' data dictionary's names, the fields.
JDE_TERMS_ALIASES: dict[str, tuple[str, ...]] = {
    "code": ("Payment Terms Code", "Pmt Trm", *jde_names("F0014", "PN", "PTC")),
    "description": ("Payment Terms Description", "Description - Payment Terms", *jde_names("F0014", "PN", "PTD")),
    "discount_pct": ("Discount Percent", "Discount %", "Percent - Discount", *jde_names("F0014", "PN", "DCP")),
    "discount_days": ("Discount Days", "Days - Discount", *jde_names("F0014", "PN", "DCD")),
    "net_days": ("Net Days to Pay", "Days - Net Days to Pay", "Net Days", *jde_names("F0014", "PN", "NDTP")),
    # JD Edwards' other rules (D-302): a fixed due date, a proximate date, split payments
    "due_date": ("Due Date", "Fixed Due Date", "Date - Net Due", *jde_names("F0014", "PN", "DDJ")),
    "prox_month": ("Prox Date Month", "Proximate Month", "Proximate Date Month", "Prox Date - Months", "Prox Month",
                   *jde_names("F0014", "PN", "PXDM")),
    "prox_day": ("Prox Date Day", "Proximate Day", "Proximate Date Day", "Prox Day", *jde_names("F0014", "PN", "PXDD")),
    "splits": ("Number of Split Payments", "Split Payments", *jde_names("F0014", "PN", "NSP")),
    "split_days": ("Days To Pay Aging", "Days to Pay - Aging", *jde_names("F0014", "PN", "DTPA")),
}  # fmt: skip
JDE_TERMS_NEEDS = ("code", "net_days")


def jde_table(records: list[dict[str, Any]], columns: dict[str, str]) -> tuple[dict[str, dict[str, Any]], int]:
    """(the table: {code: {"description", "discount_pct", "discount_days", "net_days"}, and the other rules' fields
    only when set: "due_date" (YYYY-MM-DD, else as written), "prox_month", "prox_day", "splits", "split_days"}, how
    many rows were left out: no code nor description, or net days that are no number) of the F0014 export's rows
    under ``columns`` ({field: header}). A discount as JD Edwards keeps it, a fraction (.02), is read as the percent it
    is (2). The blank code's row (JD Edwards' terms of a supplier with no code of its own) is kept under "" (B-3075)."""
    table: dict[str, dict[str, Any]] = {}
    left = 0
    for record in records:
        cell = {f: "" if record.get(h) is None else str(record.get(h)).strip() for f, h in columns.items()}
        net = parse_amount(cell.get("net_days"))
        if not (cell.get("code") or cell.get("description")) or net is None:
            left += any(cell.values())
            continue
        pct = parse_amount(cell.get("discount_pct")) or 0.0
        table[cell["code"].upper()] = {
            "description": cell.get("description", ""), "net_days": int(net),
            "discount_pct": round(pct * 100 if 0 < pct < 1 else pct, 3),
            "discount_days": int(parse_amount(cell.get("discount_days")) or 0),
        }  # fmt: skip
        for name in ("prox_month", "prox_day", "splits", "split_days"):
            if number := int(parse_amount(cell.get(name)) or 0):
                table[cell["code"].upper()][name] = number
        if (due := cell.get("due_date", "")) not in ("", "0"):  # (a date-time's day; as written when it isn't one)
            table[cell["code"].upper()]["due_date"] = str(parse_date(due[:10]) or due)
    return table, left


def jde_unsupported(row: dict[str, Any]) -> str:
    """Why AP Coder does not work out a code's due date as JD Edwards does ("" when it does, D-302): it works out a
    discount and net days, a fixed due date alone, a proximate date of a day of the next month or of the invoice's
    month, with a discount or not, or of the end of the invoice's month without one (B-3076), and split payments some
    days apart (the first at the net days); not two of these together, nor a fixed date with net days or a discount,
    nor a proximate date with net days, nor more net days or a longer or larger discount than a term is read as
    (B-2939)."""
    net, pct, fixed = row.get("net_days") or 0, row.get("discount_pct") or 0, str(row.get("due_date") or "")
    month, day, splits, apart = (row.get(name) or 0 for name in ("prox_month", "prox_day", "splits", "split_days"))
    rules = [rule for rule, given in (("a fixed due date", fixed), ("a proximate date", month or day),
                                      ("split payments", splits > 1)) if given]  # fmt: skip
    if len(rules) > 1:
        return f"{' and '.join(rules)} together"
    if fixed and _date(fixed) is None:
        return f"its due date “{fixed}” is not a date AP Coder reads"
    if fixed and (net or pct):
        return f"a fixed due date with {'a discount' if pct else 'net days'}"
    if (month or day) and net:
        return "a proximate date with net days"
    if (month or day) and not (month in (0, 1) and 1 <= day <= 31):
        return f"proximate month {month}, day {day}"
    if month == 0 and day == 31 and pct:
        return "the end of the month with a discount"
    if splits > 1 and apart <= 0:
        return f"{splits} split payments with no days between them"
    if net > NET_DAYS_MOST:
        return f"net {net} days: AP Coder reads {NET_DAYS_MOST} at most"
    if pct and (row.get("discount_days") or 0) > DISCOUNT_DAYS_MOST:
        return f"a discount for {row['discount_days']} days: AP Coder reads {DISCOUNT_DAYS_MOST} at most"
    if pct >= DISCOUNT_PCT_BELOW:
        return f"a discount of {pct:g}%: AP Coder reads less than {DISCOUNT_PCT_BELOW}%"
    return ""


def jde_words(row: dict[str, Any]) -> str:
    """A code's terms as the words AP Coder reads ("2/10 Net 30", "Net 45", "Due on receipt", "Net 31st prox", "1/10
    Net 25th prox", "Net 15th of the month", "Due end of month", "Due 2026-12-31", "Net 30 in 3 payments 30 days
    apart"), its rule one ``jde_unsupported`` passes."""
    pct, days, net = row.get("discount_pct") or 0, row.get("discount_days") or 0, row.get("net_days") or 0
    if row.get("due_date"):
        return f"Due {row['due_date']}"
    if row.get("prox_month") or row.get("prox_day"):
        if not row.get("prox_month") and row.get("prox_day") == 31:
            return "Due end of month"
        prox = f"Net {_ordinal(row['prox_day'])} {'prox' if row.get('prox_month') else 'of the month'}"
        return f"{pct:g}/{days} {prox}" if pct and days else prox
    if (row.get("splits") or 0) > 1:
        first = f"{pct:g}/{days} Net {net}" if pct and days else f"Net {net}"
        return f"{first} in {row['splits']} payments {row['split_days']} days apart"
    if pct and days:
        return f"{pct:g}/{days} Net {net}"
    return f"Net {net}" if net else "Due on receipt"


# A supplier's JD Edwards code AP Coder does not work out as JD Edwards does: read as no terms (``parse_terms``), said.
JDE_UNSUPPORTED = "JD Edwards terms code"
CODE_WIDTH = 3  # a JD Edwards payment terms code (PTC) is 3 characters at most
BLANK_CODE = "(blank)"  # the blank code, where a code is named (B-3075)


def jde_meaning(text: Any, table: dict[str, dict[str, Any]]) -> str:
    """A supplier's terms as AP Coder reads them: a code of JD Edwards' table (``jde_table``) as the words it stands
    for (``jde_words``), no code as the blank code's when the table has one (B-3075); a code whose rule it does not
    work out, or (a table loaded) one not in it, as that (``JDE_UNSUPPORTED``, D-302); anything else as written."""
    written = str(text or "").strip()
    row = table.get(written.upper())
    if row is None and table and written and len(written) <= CODE_WIDTH:
        why = ("not in JD Edwards' payment terms loaded (F0014): an advanced payment term's due date rules (F00141, "
               "F00142) are not read")  # fmt: skip
    elif row is not None:
        why = jde_unsupported(row)
    else:
        return written
    return f"{JDE_UNSUPPORTED} {written.upper() or BLANK_CODE}: rule not supported ({why})" if why else jde_words(row)


def jde_table_of(text: str | None) -> dict[str, dict[str, Any]]:
    """The table as its setting keeps it ({} for none)."""
    try:
        table = json.loads(text or "{}")
    except ValueError:
        return {}
    return table if isinstance(table, dict) else {}
