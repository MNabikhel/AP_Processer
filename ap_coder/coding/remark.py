"""The remark of a G/L line (D-213): the 30 characters AP keys with each line of a JD Edwards voucher, in its own
short words ("Courier charges", "KT May.cellphone", "coffee supplies 3-1-204": often ending in the office it is for).

``suggest_remark(line, invoice, prior, account, reference)`` gives (the remark, why in plain words):

a. the supplier's commonest remark *shape* for that account (``supplier_prior.remark_shape``: the journal
   and the remarks approved here, a person's typed one counting most), in its latest wording, with what changes from
   one voucher to the next put back from this invoice (``with_period``): the month, the quarter and the year of its
   period (``period_of``: the month its lines name, else the invoice date), and its invoice number after "INV". The
   office the remark ends with stays as the supplier's usual one: free text, never looked up;
b. no remark for that account yet: the supplier's commonest shape overall, only when one shape is on most of its
   lines (``MOST``) and it has ``supplier_prior.SURE_LINES`` of them; but the commonest one of its object.subsidiary
   on other business units (a job new to the supplier) when they never had that shape; never one with a word only
   another business unit's remarks have ("rebar Elm" on another job: ``Prior.unit_words``, B-4300);
c. else from the invoice: the line's own description shortened to 30 characters at a word end (``shortened``:
   filler words and long numbers dropped first, a month kept), else the account's name.

Nothing is ever longer than ``REMARK_MOST`` and nothing is cut without saying: ``fit`` returns the text and whether
it was shortened. ``typed`` reads the review screen's remark cell (a person's remark is ``PERSON``, which no
suggestion replaces), ``fill_remarks`` gives each line of a coding its remark (the parts of a split line share the
line's), ``long_remarks`` finds the ones too long for JD Edwards (the check ``REMARK_LONG``).
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping
from typing import Any, NamedTuple

from ..ai.line_match import keys
from ..ai.supplier_prior import SURE_LINES, AccountUse, Prior, Remark, account_name, is_part, prior_for
from ..core.chart import join_account, split_account
from ..core.keys import SPLIT_PART
from ..core.memory import _fold
from ..core.reference_data import UNASSIGNED, ReferenceData

REMARK_MOST = 30  # characters of a remark JD Edwards keeps (F0911 GLEXR, the pay item's RPRMK)
SUPPLIER, INVOICE, ACCOUNT, PERSON = "supplier", "invoice", "account", "person"  # ``schema.REMARK_SOURCES``
CLEARED = " "  # the review screen's remark cell of a box a person emptied: no remark, theirs (B-2363, D-229)
MOST = 0.5  # (b): a supplier's one shape is its usual remark when it is on more than this share of its lines

_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
       "November", "December")  # fmt: skip
_FR = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
       "décembre")  # fmt: skip
# The French months written short, as the Office québécois de la langue française shortens them (its "Abréviation
# des noms de mois": mars, mai, juin and août are too short to be), with the full stop after them left as written. One
# with neither its full stop nor a year after it is no month, but "déc" ("Gen AVR replacement", "FEV1": a part's name).
# "avr" and "fev" need the full stop: the number after a part's name can read as a year ("AVR 25 kVA", B-3872).
_PARTS = frozenset({"avr", "fev"})
_FR_SHORT = ("janv", "févr", "mars", "avr", "mai", "juin", "juill", "août", "sept", "oct", "nov", "déc")
# A month as written (no case, no accents) -> (its number, how it is written: "long", "short", "fr" or "fr-short"),
# and the French short forms with an accent as they are written ("déc": "dec" is December in English). The same
# words ``supplier_prior.remark_shape`` takes out of a remark.
_MONTH_OF: dict[str, tuple[int, str]] = {
    word: (n, how)
    for n, (en, fr) in enumerate(zip(_EN, _FR, strict=True), 1)
    for word, how in ((_fold(fr), "fr"), (en.lower(), "long"), (en[:3].lower(), "short"))  # ("may": short)
} | {"sept": (9, "short")}
_MONTH_OF |= {
    word: (n, "fr-short")
    for n, short in [*enumerate(_FR_SHORT, 1), (2, "fév"), (7, "juil")]  # (two more often written: OQLF's "FÉV")
    for word in {short, _fold(short)}
    if word not in _MONTH_OF and _fold(word) not in {_fold(fr) for fr in _FR}  # (mars, mai, juin, août: "fr")
}
_MONTH = "|".join(sorted({*_MONTH_OF, *_FR}, key=len, reverse=True))
_NOT_AFTER, _NOT_LETTER = r"(?<![^\W_])", r"(?![^\W\d_])"  # not right after a letter or digit; no letter next
_JOINS = "_/\\-\u2010\u2011\u2013\u2014"  # what joins a label to its number besides ":.#": "INV-54001", "INV_54001"
_LABEL_END = rf"\s*(?:[:.#{_JOINS}]\s*)*(?:no\.?|n°|#)?\s*(?:[:.#{_JOINS}]\s*)*"  # "INV.-54001", "INV-No-54001"
# What changes from one voucher to the next in a remark, as ``remark_shape`` takes it out: an invoice number after
# "INV" (five digits or more: "invoice 410 Elm" ends with an office), a month (with the year written after it), a
# quarter, a whole date (left as written: its month and day can't follow), a month as a number beside its year
# ("2025-11", "11/2025"; ``_month_number``), a year, a number of five digits or more. A number of letters and digits
# ("job 2025-07A", "A-11/2025") is none of them.
_VARYING = re.compile(
    rf"{_NOT_AFTER}(?:(?P<label>(?:invoice|inv|facture|fact|fac){_LABEL_END})(?P<labelled>\d{{5,}}[\w-]*)"
    rf"|(?P<month>{_MONTH}){_NOT_LETTER}(?P<dot>\.)?(?:(?P<gap>\s*[/'-]?\s*)(?P<month_year>(?:20)?\d\d)(?!\d))?"
    r"|(?P<q>q)(?P<quarter>[1-4])(?![^\W_])"
    r"|(?P<date>(?:19|20)\d\d[/-]\d\d?[/-]\d\d?|\d\d?[/-]\d\d?[/-](?:19|20)\d\d)(?!\w)"
    r"|(?P<ym_year>(?:19|20)\d\d)(?P<ym_sep>[/-])(?P<ym_month>\d\d?)(?![\w/-])"
    r"|(?<!\w[/-])(?P<my_month>\d\d?)(?P<my_sep>[/-])(?P<my_year>(?:19|20)\d\d)(?![\w/-])"
    rf"|(?P<year>(?:19|20)\d\d)(?!\d)|(?P<number>\d{{5,}}))",
    re.IGNORECASE,
)
# An invoice number's own label ("INV-55123", "Invoice #55123"): not repeated after the remark's "INV".
_OWN_LABEL = re.compile(rf"^(?:invoice|inv|facture|fact|fac){_LABEL_END}-?\s*(?=\d)", re.IGNORECASE)
_ACCOUNT_LABEL = re.compile(rf"(?:acct|account|a/c|compte|cust|customer|client|contract|contrat){_LABEL_END}$", re.I)
# A month an invoice line names: any month with a year after it ("Apr 30, 2026", "mai 2026", "Mar/26"), or a month
# written in full that is no other word ("may" and "mai" are).
_ALONE = "|".join(sorted({w for w in (*_MONTH_OF, *_FR) if _MONTH_OF[_fold(w)][1] not in ("short", "fr-short")
                          and w != "mai"}, key=len, reverse=True))  # fmt: skip
_LINE_MONTH = re.compile(
    rf"{_NOT_AFTER}(?:(?P<dated>{_MONTH}){_NOT_LETTER}\.?(?:[\s\d,./–-]{{0,12}}?(?<!\d)(?P<y4>20\d\d)|\s*[/'-]\s*"
    rf"(?P<y2>\d\d))(?!\d)|(?P<alone>{_ALONE}){_NOT_LETTER})",
    re.IGNORECASE,
)
_LINE_QUARTER = re.compile(rf"{_NOT_AFTER}q([1-4])(?![^\W_])(?:\s*[/'-]?\s*(20\d\d)(?!\d))?", re.IGNORECASE)
# Words that say nothing in a remark (``shortened`` drops them first).
_FILLER = frozenset(
    "a an and as at by for from in of on or our per the this to with your "
    "au aux avec dans de des du en et la le les par pour sur un une votre".split()
)


class Period(NamedTuple):
    """The period an invoice is for: its year, month and quarter."""

    year: int
    month: int
    quarter: int


class Suggestion(NamedTuple):
    """A remark suggested for a line: the text, why in plain words, where it came from (``LineItem.remark_from``)."""

    text: str
    why: str
    source: str


NONE = Suggestion("", "", "")


def one_line(text: Any) -> str:
    """A remark as it is kept: one line, single spaces, accented letters as one character each."""
    return " ".join(unicodedata.normalize("NFC", str(text or "")).split())


def fit(text: Any) -> tuple[str, bool]:
    """(the remark in ``REMARK_MOST`` characters at most, whether it was shortened): the whole words that fit; a
    first word longer than that has no word end to cut at, and is cut at ``REMARK_MOST``."""
    text = one_line(text)
    if len(text) <= REMARK_MOST:
        return text, False
    kept = text[: REMARK_MOST + 1].rsplit(" ", 1)[0] if " " in text[: REMARK_MOST + 1] else text[:REMARK_MOST]
    return kept.rstrip(" ,;:-–/&"), True


def _get(thing: Any, name: str) -> Any:
    return thing.get(name) if isinstance(thing, Mapping) else getattr(thing, name, None)


def described(line: Any) -> str:
    """A line's description as the invoice prints it, on one line: a part of a split line without the split's mark."""
    return one_line(unsplit(line))


def unsplit(line: Any) -> str:
    """A line's description as it is, a part of a split line's without the split's mark (``review.split_line``'s
    "Diesel - card 30419 (40%)" is "Diesel - card 30419"): what the line memory learns of it (B-2519)."""
    text = str(_get(line, "description") or "")
    part = SPLIT_PART.match(str(_get(line, "reasoning_justification") or ""))
    return text.rstrip().removesuffix(f"({part[2]})").rstrip() if part else text


def _first_part(line: Any, coding: Any) -> Any:
    """The first part of the split line ``line`` is another part of (it keeps the line's number, and comes before
    it); None for a first part and for a line that is no part."""
    part = SPLIT_PART.match(str(line.reasoning_justification or ""))
    if not part or int(part[1]) == line.line_number:
        return None
    return next((li for li in coding.line_items if li.line_number == int(part[1])), None)


def _date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _named(text: str, on: dt.date | None) -> tuple[int | None, int | None, int | None]:
    """(year, month, quarter) a line's words name, each None when they name none. A month with no year is the one
    nearest the invoice date ("December" on a January invoice is last year's), so is a quarter (by its middle month:
    "Q4" on a January invoice is last year's, B-2373)."""
    year = month = quarter = None
    for found in _LINE_MONTH.finditer(text):  # (of "January to March 2026", the last one)
        if found["dated"] and _part_name(found, on):
            continue
        month = _MONTH_OF[_fold(found["dated"] or found["alone"])][0]
        year = int(found["y4"]) if found["y4"] else 2000 + int(found["y2"]) if found["y2"] else None
    if month and year is None and on is not None:
        year = _nearest(month, on)
    q = _LINE_QUARTER.search(text)
    if q:
        quarter, year = int(q[1]), int(q[2]) if q[2] else year
        if year is None and on is not None:
            year = _nearest(3 * quarter - 1, on)
    return year, month, quarter


def _part_name(found: re.Match[str], on: dt.date | None) -> bool:
    """Whether a French month written short that a line names with a year is none: its year is not within a year of the
    invoice date ``on`` (a day, an amount or a number: "déc-30", "janv. 2050.00", "AVR 2000 regulator"), or, with no
    full stop, it is a part's name: "avr" and "fev" always are (``_PARTS``: "AVR-26 relay"), another but "déc" is when
    more than a space or / ' - comes before its year ("Location janv 2026" is a month)."""
    word = found["dated"]
    if _how(word)[1] != "fr-short":
        return False
    year = int(found["y4"]) if found["y4"] else 2000 + int(found["y2"])
    if (on is not None and abs(year - on.year) > 1) or is_part(found.string, found.start("dated")):
        return True
    if _fold(word) == "dec" or found.string[found.end("dated") :].startswith("."):
        return False
    between = found.string[found.end("dated") : found.start("y4" if found["y4"] else "y2")]
    return word.lower() in _PARTS or not (between and re.fullmatch(r"\s*[/'-]?\s*", between))


def _nearest(month: int, on: dt.date) -> int:
    """The year of month ``month`` nearest the date ``on``."""
    return on.year - 1 if month > on.month + 6 else on.year + 1 if month < on.month - 6 else on.year


def period_of(line: Any, invoice: Any) -> Period | None:
    """The period a line is for: the month (or quarter) its description names, else the one the invoice's other
    lines name when they name only one, else the invoice date's. None when nothing says (no date was read)."""
    on = _date(_get(invoice, "invoice_date"))
    named = _named(one_line(_get(line, "description")), on)
    if not (named[1] or named[2]):
        others = {found for li in _get(invoice, "line_items") or []
                  if (found := _named(one_line(_get(li, "description")), on))[1] or found[2]}  # fmt: skip
        named = others.pop() if len(others) == 1 else named
    year, month, quarter = named
    if month or quarter:
        year = year or (on.year if on else None)
        if year is None:
            return None
        month = month or (on.month if on and (on.month - 1) // 3 + 1 == quarter else quarter * 3)
        return Period(year, month, quarter or (month - 1) // 3 + 1)
    return Period(on.year, on.month, (on.month - 1) // 3 + 1) if on else None


def _cased(word: str, like: str) -> str:
    return (
        word.upper() if like.isupper() and len(like) > 1 else word.capitalize() if like[:1].isupper() else word.lower()
    )


def _how(written: str) -> tuple[int, str]:
    """(the month's number, how it is written) of a month as written: ``_MONTH_OF``'s, "déc" with its accent French."""
    return _MONTH_OF.get(written.lower()) or _MONTH_OF[_fold(written)]


def _month_like(written: str, month: int, plain: bool) -> str:
    """Month ``month`` as ``written`` writes its own: in full, in three letters, in French, or in French written short
    (its own month as written: "juil." stays), in its case."""
    number, how = _how(written)
    if how == "fr-short":
        if number == month:
            return written
        name = _FR_SHORT[month - 1]
        return _cased(_fold(name) if plain and name != "déc" else name, written)
    name = _EN[month - 1] if how == "long" else _EN[month - 1][:3] if how == "short" else _FR[month - 1]
    return _cased(_fold(name) if plain else name, written)


def _month_number(found: re.Match[str], period: Period | None, year: bool) -> str:
    """A month written as a number beside its year ("2025-11", "11/2025", "3/2025"), as ``period``'s, in as many
    digits; taken out with no ``period``. Left as written when that is no year (``year``), no month (13), or one digit
    but in "3/2025" ("lot 3-2025", "ref 2025/1": a lot or a reference as likely)."""
    digits = found["ym_month"] or found["my_month"]
    one_digit = len(digits) == 1 and not (found["my_month"] and found["my_sep"] == "/")
    if not year or not 1 <= int(digits) <= 12 or one_digit:
        return found[0]
    if period is None:
        return ""
    month = f"{period.month:0{len(digits)}d}"
    return f"{period.year}{found['ym_sep']}{month}" if found["ym_year"] else f"{month}{found['my_sep']}{period.year}"


def with_period(remark: str, period: Period | None, invoice_number: Any = "", written: int | None = None) -> str:
    """A remark as the supplier's was last written, for this invoice: its month, quarter and year are ``period``'s
    (each written as it was: "Jul" gives "May", "juillet" gives "mai", "2025-11" gives "2026-05"; a whole date stays),
    the number after "INV" is ``invoice_number`` (without its own "INV"); the rest stays, the office it ends with too.
    A long number nothing says is the supplier's account is taken out: it was that voucher's. ``written``: the year
    the remark was written, which tells a year ("2025 audit", "Jul 25") from a street number. With no ``period`` the
    month is taken out, not kept stale."""
    remark = one_line(remark)
    number = _OWN_LABEL.sub("", one_line(invoice_number))
    plain = remark.isascii()

    def a_year(digits: str) -> bool:
        return written is None or abs(int(digits) - written) <= 1

    def put(found: re.Match[str]) -> str | None:
        if found["labelled"]:
            return f"{found['label']}{number}" if number else re.sub(rf"[{_JOINS}][\s{_JOINS}]*$", " ", found["label"])
        if found["month"]:
            dot, fr_short, digits = found["dot"] or "", _how(found["month"])[1] == "fr-short", found["month_year"]
            year = bool(digits) and (
                a_year(digits)
                if len(digits) == 4
                else bool(found["gap"].strip(" .")) or (written is not None and a_year(f"20{digits}"))
            )
            near = bool(digits and found["gap"]) and found["month"].lower() not in _PARTS and a_year(
                digits if len(digits) == 4 else f"20{digits}")  # fmt: skip
            if fr_short and _fold(found["month"]) != "dec" and (not (dot or near) or is_part(remark, found.start())):
                return None  # (no full stop, no year of the remark's after a gap: "AVR", "FEV1", "janv 30")
            if period is None:
                return "" if digits or fr_short else dot
            out = _month_like(found["month"], period.month, plain)
            if out == "AVR" and not (year and remark.isupper()):
                out = "AVRIL"  # ("LOYER JANV." in April: "AVR." would be a part's name the next time)
            # (mars, mai, juin, août: no short form, no full stop)
            if fr_short and (out == "AVRIL" or _FR_SHORT[period.month - 1] in _FR):
                glued = dot and found.string[found.end("dot") : found.end("dot") + 1].isalnum()  # ("janv.2026")
                dot = " " if glued else ""
            elif fr_short and not (dot or (near and out.lower() not in _PARTS)) and _fold(out) != "dec":
                dot = "."  # ("déc", "déc2025", "déc 30": "janv" without its stop or a year after a gap is no month)
            if not digits:
                return out + dot
            return out + dot + found["gap"] + (str(period.year)[-len(digits) :] if year else digits)
        if found["quarter"]:
            return f"{found['q']}{period.quarter}" if period else ""
        if found["date"]:
            return found["date"]
        if found["ym_year"] or found["my_year"]:
            return _month_number(found, period, written is not None and a_year(found["ym_year"] or found["my_year"]))
        if found["year"]:
            if written is None or not a_year(found["year"]):
                return found["year"]
            return str(period.year) if period else ""
        return found["number"] if _ACCOUNT_LABEL.search(remark[: found.start()]) else ""

    parts, at = [], 0
    while (found := _VARYING.search(remark, at)) is not None:
        put_back = put(found)
        if put_back is None:  # (a French short month that is none: its word as written, what follows it read again)
            parts.append(remark[at : found.end("month")])
            at = found.end("month")
            continue
        parts += [remark[at : found.start()], put_back]
        at = found.end()
    return one_line("".join([*parts, remark[at:]])).strip(" -/,;:")


def shortened(description: Any) -> str:
    """An invoice line's own words as a remark: as written when they fit; else without the words that say nothing
    and the long numbers, then the first words that fit, with the month the line names kept at the end."""
    text = one_line(description)
    if len(text) <= REMARK_MOST:
        return text
    words = [w for w in text.split() if re.search(r"\w", w) and _fold(w).strip(".,;:()") not in _FILLER]
    for drop_numbers in (False, True):
        if drop_numbers:
            words = [w for w in words if not re.search(r"\d{5,}", w)]
        if len(" ".join(words)) <= REMARK_MOST:
            return " ".join(words).strip(" ,;:-–")
    named = next((found for found in _LINE_MONTH.finditer(" ".join(words))
                  if not (found["dated"] and _part_name(found, None))), None)  # fmt: skip
    month = (named["dated"] or named["alone"]) if named else ""
    fr_short = bool(month) and _how(month)[1] == "fr-short"
    if fr_short and _fold(month) != "dec":
        month += "."  # ("janv" alone is no month: "Location janv." stays one the next time)
    room = REMARK_MOST - (len(month) + 1 if month else 0)
    kept: list[str] = []
    for word in words:
        if len(" ".join([*kept, word])) > room:
            break
        kept.append(word)
    bare = _fold(month).rstrip(".")
    there = any(_fold(w).strip(".,;:()") == bare for w in kept) or (
        fr_short and any(re.match(rf"\W*{bare}\W*\d", _fold(w)) for w in kept)  # ("janv-26")
    )
    if month and not there:
        kept.append(month)
    return fit(" ".join(kept) if kept else " ".join(words))[0].rstrip(" ,;:-–")


def _usual(prior: Prior | None, account: str) -> tuple[AccountUse, Remark, str] | None:
    """(the account's use, the supplier's usual remark for a line coded to ``account``, why), or None. The account
    as a whole string; a line with no business unit yet takes the most used account of its GL code."""
    if not prior or not account:
        return None
    use = prior.use(account)
    if use is None:  # (``account`` is a GL code alone: the line has no business unit yet)
        use = next((u for u in prior.accounts if u.code == account and u.remarks), None)
    if use is not None and use.remarks:
        usual = use.remarks[0]
        times = "the one time" if use.remarked == 1 else f"{usual.lines} of {use.remarked} times"
        said = "the remark AP typed for this supplier's account here" if usual.typed else (
            "this supplier's usual remark for this account")  # fmt: skip
        return use, usual, f"{said}, {times}"
    unit, code = split_account(account)
    alike = tuple(u for u in prior.accounts if u.code == code and u.remarks)
    overall = _commonest(prior, prior.accounts, unit)
    if not alike or (overall is not None and any(r.shape == overall[1].shape for u in alike for r in u.remarks)):
        return overall
    return _commonest(prior, alike, unit, f"for {code} on other business units") or overall


def _commonest(prior: Prior, uses: tuple[AccountUse, ...], unit: str,
               which: str = "") -> tuple[AccountUse, Remark, str] | None:  # fmt: skip
    """The remark most of the supplier's lines on ``uses`` have (rule b), as ``_usual`` gives it; None when no one
    shape is, or when it has a word that is another business unit's than ``unit``."""
    said: Counter[str] = Counter()
    for u in uses:
        for remark in u.remarks:
            said[remark.shape] += remark.lines
    total = sum(u.remarked for u in uses)
    if not said or total < SURE_LINES:
        return None
    shape, lines = said.most_common(1)[0]
    if lines <= MOST * total:
        return None
    use, usual = max(((u, r) for u in uses for r in u.remarks if r.shape == shape),
                     key=lambda found: found[0].last_date)  # fmt: skip
    if unit and any(prior.unit_words.get(word, unit) != unit for word in keys(usual.example)):
        return None
    return use, usual, (f"this supplier's usual remark{f' {which}' if which else ''}, {lines} of its {total} lines "
                        "(none for this account yet)")  # fmt: skip


def suggested(line: Any, invoice: Any, prior: Prior | None, account: str,
              reference: ReferenceData | None = None) -> Suggestion:  # fmt: skip
    """``suggest_remark`` with where the remark came from."""
    usual = _usual(prior, account)
    if usual is not None:
        use, remark, why = usual
        written = _date(use.last_date)
        text, cut = fit(with_period(remark.example, period_of(line, invoice), _get(invoice, "invoice_number"),
                                    written.year if written else None))  # fmt: skip
        if text:
            return Suggestion(text, why + (f", shortened to {REMARK_MOST} characters" if cut else ""), SUPPLIER)
    cut = f", shortened to {REMARK_MOST} characters"
    text = shortened(described(line))
    if text:
        return Suggestion(text, "from the invoice's line" + (cut if text != described(line) else ""), INVOICE)
    name = ""
    if reference is not None and account:  # (a GL code alone, or a business unit and its code)
        name = account_name(reference, "", account) or account_name(reference, *split_account(account))
    text, was_cut = fit(name)
    return Suggestion(text, "the account's name" + (cut if was_cut else ""), ACCOUNT) if text else NONE


def suggest_remark(line: Any, invoice: Any, prior: Prior | None, account: str,
                   reference: ReferenceData | None = None) -> tuple[str, str]:  # fmt: skip
    """(the remark suggested for ``line``, why in plain words), by the rules at the top of this module. ``line`` and
    ``invoice``: a ``LineItem`` and its ``InvoiceCoding``, or their stored dicts; ``prior``: the supplier's
    (``supplier_prior.prior_for``; None or empty: no history); ``account``: the whole account string the line is
    coded to ("0021061010.7340.2210"; the GL code alone without business units; "" for a line with no account,
    which gets the invoice's wording). ("", "") when nothing says anything."""
    return suggested(line, invoice, prior, account, reference)[:2]


def account_of(line: Any) -> str:
    """The account string a line is coded to, "" when it has no GL account yet."""
    code = str(_get(line, "predicted_gl_code") or "").strip()
    unit = str(_get(line, "predicted_cost_center") or "").strip()
    return "" if code in ("", UNASSIGNED) else join_account("" if unit == UNASSIGNED else unit, code)


def typed(posted: Any, before: Mapping[str, Any] | None = None) -> tuple[str, str]:
    """(the remark, where it is from) of a line whose remark cell the review screen posted, ``before`` being the
    line as the screen had it: left as it was, it is what it was; anything else is a person's (``PERSON``); blank
    asks for the suggestion again, and ``CLEARED`` (the box emptied) is a person's empty remark (D-229)."""
    text = one_line(posted)
    if not text:
        return ("", PERSON) if posted == CLEARED else ("", "")
    if before and text == one_line(before.get("remark")):
        return text, str(before.get("remark_from") or "")
    return text, PERSON


def remarks_typed(store: Any) -> bool:
    """Whether the remarks go to JD Edwards as typed (Settings → JD Edwards E1 → Remarks), JD Edwards in use."""
    from ..erp import jde_settings

    return (
        store is not None
        and jde_settings.in_use(store)
        and jde_settings.load(store).remarks == jde_settings.REMARKS_TYPED
    )


def fill_remarks(coding: Any, store: Any, reference: ReferenceData, wanted: bool | None = None) -> None:
    """Give each line of ``coding`` its remark (``LineItem.remark`` and ``remark_from``): the one suggested for the
    account it is coded to now, so a line whose account changes gets that account's; a line with no account gets
    the invoice's wording. A part of a split line with no remark of the supplier's for its own account takes the
    line's remark as the first part has it. A remark a person typed (``remark_from`` "person"), or emptied, is never
    replaced; typed exactly as suggested, it is the suggestion. Only where remarks are used (``wanted``, default: a
    chart of accounts is imported, or the remarks go to JD Edwards as typed): any other install stores its invoices
    as before."""
    if wanted is None:
        wanted = reference.pairs is not None or remarks_typed(store)
    if not wanted:
        return
    prior = None
    if store is not None and hasattr(store, "prior_stamp"):
        prior = prior_for(store, coding.vendor_name, always=reference.pairs is not None,
                          gst_number=coding.gst_hst_registration_number)  # fmt: skip
    for line in coding.line_items:
        found = suggested(line, coding, prior, account_of(line), reference)
        first = _first_part(line, coding)
        if first is not None and found.source != SUPPLIER and one_line(first.remark):
            # (typed on the first part, it is no person's remark here: this part follows the first)
            source = INVOICE if first.remark_from == PERSON else first.remark_from
            found = Suggestion(one_line(first.remark), "the remark of the line's first part", source)
        if line.remark_from == PERSON and one_line(line.remark) != found.text:
            continue
        line.remark, line.remark_from = found.text, found.source


def long_remarks(coding: Any) -> list[tuple[int, str]]:
    """The lines whose remark is longer than JD Edwards keeps: (line number, what to tell the person)."""
    out = []
    for line in coding.line_items:
        text = one_line(line.remark)
        if len(text) > REMARK_MOST:
            out.append((line.line_number, f"The remark has {len(text)} characters and JD Edwards keeps "
                        f"{REMARK_MOST}: shorten it, or it is keyed as “{fit(text)[0]}”"))  # fmt: skip
    return out
