"""The supplier prior (D-212): which account strings a supplier's lines went to, counted, and how alike a new line is
to each. It is what AP Coder knows of a supplier before anyone approved an invoice of it here: the Transaction
Journal of past invoices (``core/store/journal.py``), to which the vendor's own approved lines in AP Coder are added
as they come.

``prior_for(store, vendor)`` finds the supplier and counts, for each account string (business unit +
object.subsidiary): the lines, the vouchers, the share, the latest G/L date and the commonest shapes of the
department's remark (``remark_shape``: months, quarters, years and long numbers taken out); and for the supplier, the
share of its vouchers that have one coding line and the business units each object.subsidiary was used on.

How the supplier is found. By its JD Edwards number when the vendor list gives the vendor one (its ERP ID): that
number alone, and a number the journal does not have is a supplier not in the journal, never looked up by
name. Else by the name as the journal prints it, cut at 26 characters (``NAME_CUT``), both names read without case,
accents or punctuation and "&" as "and":

* a journal name shorter than the cut is whole: it is the vendor's when the two read the same, legal forms at the end
  aside (``memory.vendor_key``: "NORTHERN PAPER LTD." is "Northern Paper Inc."), never when one only starts the
  other ("NORTHERN PAPER" is not "Northern Paper Recycling");
* a journal name as long as the cut may be cut: it is the vendor's when the vendor's name starts with it
  ("RAPIDWAY COURIER CANADA LT" starts "Rapidway Courier Canada Ltd.");
* a whole-name match wins over a cut one, and when two supplier numbers of the journal still fit, neither is taken
  (``Prior.note`` says so): two suppliers whose names start with the same 26 characters cannot be told apart by name.

What counts for how much. A coding line of the journal counts 1 (``JOURNAL_WEIGHT``) within 12 months of the latest
G/L date of the journals loaded, half as much for each year older (``age_weight``, D-251: a supplier recoded last
year is offered its new account, and one seen only long ago still has its own); a line of imported past coding or one
approved in bulk, which nobody looked at, counts 1; a line a person approved here as proposed counts 3
(``APPROVAL_WEIGHT``); a line a person coded or changed here counts 5 (``CORRECTION_WEIGHT``): a correction outweighs
history. An account's ``share`` is its weight over the supplier's. The remarks AP approved here are counted with the
journal's the same way (``_Counted.remarked``, D-213): one a person typed counts 5, one a person approved as
suggested 3, one nobody looked at 1, so an account's commonest remark (``AccountUse.remarks``) follows what AP types.

``rank(prior, line_text, reference)`` orders the supplier's accounts for one invoice line: the log of the share, plus
how alike the line is to the remarks AP wrote for that account, to the lines AP approved to it here, and to the
account's own name. Each ``Candidate`` says why in plain words, with the counts.

Priors are kept in each process (``_KEPT``, bounded by bytes) while ``Store.prior_stamp`` holds. A database with no
journal loaded has no prior (``EMPTY``): nothing of this is used there.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import math
import re
import sqlite3
import threading
import weakref
import zlib
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from ..capture.normalize import luhn_ok
from ..core import paths
from ..core.caches import MB, Bounded
from ..core.chart import clean, code_of, join_account, split_code
from ..core.keys import BUSINESS_NUMBER, norm_tax_number, other_tax_account, same_tax_number
from ..core.memory import ACCEPTED, CODED, CORRECTED, _fold, _normalise, vendor_key
from ..core.reference_data import UNASSIGNED, ReferenceData
from ..core.schema import decided
from ..core.store.journal import supplier_key
from .line_match import PREFIX, Index, keys, similarity, word_match
from .purchase_kinds import kinds

JOURNAL_WEIGHT = 1.0  # a coding line of the journal (or of imported past coding, or approved in bulk)
AGE_HALVES = 12  # months: a journal line counts half as much for each this many it is older than the latest G/L date
APPROVAL_WEIGHT = 3.0  # a line a person approved in AP Coder as it was proposed
CORRECTION_WEIGHT = 5.0  # a line a person coded or changed in AP Coder: a correction outweighs history
WEIGHTS = {ACCEPTED: APPROVAL_WEIGHT, CORRECTED: CORRECTION_WEIGHT, CODED: CORRECTION_WEIGHT}
# Sure enough to code a line with no one picking (``Prior.sure``; measured with ``bench coding --journal``, D-212):
SURE_SHARE = 0.90  # one account has this share of the supplier's lines...
SURE_LINES = 3  # ...and the supplier has this many lines at least
# ``rank``: the log of the share plus these times each likeness (0 to 1).
W_REMARK = 3.0  # to the remarks AP wrote for the account
W_NAME = 2.0  # to the account's own name
W_LINE = 4.0  # to the invoice lines AP approved to the account here (the supplier's own wording)
AMOUNTS_KEPT = 100  # different amounts of a supplier's lines in the journal kept, the latest
NAME_CUT = 26  # characters of a supplier's name the journal prints
REMARKS_KEPT = 3  # shapes of remark kept for an account, the commonest
TEXTS_KEPT = 24  # different remarks (and approved lines) of an account a new line is compared with
SAID_ALIKE = 0.2  # a likeness from which the words are named in the reason
TITLE_SAYS = 0.5  # what a kind of purchase only the title above an account says counts for (``kinds_named``)
DISTINCT = 3  # a word the names of more accounts (or business units) than this have says little of any one of them
UNIT_WORD_LINES = 2  # lines of one business unit a word of the supplier's remarks is on, to tell the unit (D-226)...
# ...and a word of the journal's remarks for this share of its GL codes, and as many as this at least (the made-up
# year's 121 codes: a thing's words 1 to 5, an office's 45 and more).
UNIT_WORD_SHARE, UNIT_WORD_CODES = 0.1, 3
UNIT_NUMBER_DIGITS = 5  # a business unit's number printed on a line, leading zeros aside, has this many digits at least

_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|"
    "aug|sept|sep|oct|nov|dec|janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre"
)
# French written short (``remark._FR_SHORT``): with its full stop, or a year after a space or / ' - ("AVR25": a part),
# but "avr" and "fev": with their full stop alone ("AVR 25 kVA", ``remark._PARTS``)
_FR_SHORT = "janv|fevr|juill|juil"
_YEAR = r"\s*[/'-]?\s*(?:20)?\d\d(?!\d)"
_PERIOD = re.compile(
    rf"(?<![a-z0-9])(?:(?:{_MONTHS})(?![a-z])\.?(?:{_YEAR})?|(?:{_FR_SHORT})(?![a-z])(?:\.(?:{_YEAR})?|(?=[\s/'-]){_YEAR})|"
    rf"(?:avr|fev)\.(?:{_YEAR})?|"
    r"q[1-4](?![a-z0-9])|(?:19|20)\d\d(?!\d)|\d{5,})"
)

# "AVR." and "FEV." in capitals: a regulator's or a test's name at a sentence's end ("Replace gen AVR.") as likely as a
# month, which they are only before a year in a text all in capitals ("LOYER AVR. 2026")
_PART = re.compile(r"(?<![^\W_])(?:AVR|FEV)\b\.?(?P<year>\s*[/'-]?\s*(?:20)?2\d(?!\d))?")


def is_part(text: str, at: int) -> bool:
    """Whether the "AVR" or "FEV" in capitals at ``text[at]`` is a part's name, not a French month written short."""
    found = _PART.match(text, at)
    return bool(found) and not (found["year"] and text.isupper())


_NOT_SHAPE = re.compile(r"[^0-9a-z&/#-]+")  # what a remark's shape does not keep


def age_weight(gl_date: Any, latest: Any) -> float:
    """What a coding line of the journal counts for by its age (D-251): ``JOURNAL_WEIGHT`` within ``AGE_HALVES``
    months of ``latest`` (the latest G/L date of the journals loaded: not today, so a prior does not change from one
    day to the next), half as much for each further ``AGE_HALVES``, never 0. A line whose date could not be read
    counts in full, as before: its age is not known, and a journal read without its dates is not made worth less."""
    try:
        day, last = dt.date.fromisoformat(str(gl_date or "")), dt.date.fromisoformat(str(latest or ""))
    except ValueError:
        return JOURNAL_WEIGHT
    months = (last.year - day.year) * 12 + last.month - day.month - (last.day < day.day)
    return JOURNAL_WEIGHT * 0.5 ** (max(0, months) // AGE_HALVES)


def remark_shape(remark: Any) -> str:
    """A remark without what changes from one voucher to the next: lower case, the month ("Jul", "July 24"), the
    quarter ("Q3"), the year and numbers of five digits or more taken out, the rest as written: "KT Jul.cellphone"
    and "KT Aug.cellphone" are both "kt cellphone"; the office a remark ends with stays ("janitorial 410 elm")."""
    text = str(remark or "")
    text = _PART.sub(lambda m: m[0].replace(".", " ") if is_part(text, m.start()) else m[0], text)
    text = _PERIOD.sub(" ", _fold(text))
    return " ".join(_NOT_SHAPE.sub(" ", text).split()).strip(" -/&#")


def _plain(name: Any) -> str:
    """A name as two are compared: no case, accents or punctuation, "&" as "and"."""
    return _normalise(_fold(str(name or "")).replace("&", " and "))


@dataclass(frozen=True)
class Remark:
    """One shape of the remarks AP wrote for an account: how many lines, and the latest one as written."""

    shape: str
    lines: int
    example: str
    typed: bool = False  # a person typed it here for a line approved (D-213)


@dataclass(frozen=True)
class AccountUse:
    """How much of a supplier's coding went to one account string."""

    account: str  # "0021061010.7340.2210"; the GL code alone when the line was approved without a business unit
    business_unit: str
    code: str  # "7340.2210"
    lines: int  # the journal's coding lines and the lines approved here
    vouchers: int  # the journal's vouchers and the invoices approved here
    journal_lines: int
    approved: int  # of ``lines``, those a person approved here (as proposed, coded or changed)
    weight: float
    share: float  # ``weight`` over the supplier's
    last_date: str  # the latest G/L date or approval, YYYY-MM-DD
    remarks: tuple[Remark, ...] = ()  # the commonest shapes of AP's remark, ``REMARKS_KEPT`` at most
    remarked: int = 0  # the lines that have a remark: the journal's and the ones approved here with one
    remark_keys: tuple[frozenset[str], ...] = ()  # the words of each different remark (``line_match.keys``)
    line_keys: tuple[frozenset[str], ...] = ()  # the words of each different invoice line approved to it here
    # Each of those lines: (its words, what it counts for, the id of its latest lesson), for ``Prior.sure``.
    approved_lines: tuple[tuple[frozenset[str], float, int], ...] = ()
    newest: int = 0  # the id of the latest lesson of a line a person approved to it here (0: none)
    # What the journal's lines to it and the lines approved here were keyed with (D-268, B-2830): the commonest
    # subledger and its type, by what each counts for; the units when every line that had units had the same, or
    # every line a person typed units for here ("" and None: none; none once a line's were split, B-3881)
    subledger: str = ""
    subledger_type: str = ""
    units: float | None = None


@dataclass(frozen=True)
class Prior:
    """What is known of how one supplier is coded. False when it has no line to go by."""

    journal: bool = False  # a journal is loaded (without one there is no prior at all)
    supplier_number: str = ""  # the journal's supplier it was counted from ("" when not found)
    supplier_name: str = ""  # as the journal prints it
    found_by: str = ""  # "number", "name", or "" when the journal has no such supplier
    note: str = ""  # why the supplier was not taken, when that needs saying (two suppliers print the name)
    accounts: tuple[AccountUse, ...] = ()  # the most used first
    lines: int = 0
    journal_lines: int = 0
    approved: int = 0
    vouchers: int = 0
    weight: float = 0.0
    one_line_share: float = 0.0  # the share of the supplier's journal vouchers that have one coding line
    units_of: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # object.subsidiary -> business units used
    latest_approved: str = ""  # the account string of the latest line a person approved here ("" for none)
    latest_approved_on: str = ""
    word_lines: Mapping[str, Mapping[str, int]] = field(default_factory=dict)  # a word -> {account: lines with it}
    word_weight: Mapping[str, float] = field(default_factory=dict)  # a word several accounts share counts for less
    recent: bool = False  # its lines' ages (``age_weight``) made its shares other than they would be without them
    # A word of AP's remarks for the supplier that only one of its business units' lines have, on ``UNIT_WORD_LINES``
    # lines at least ("4410 Alder" on Facilities alone): what tells a unit apart when the line says it (D-226).
    unit_words: Mapping[str, str] = field(default_factory=dict)
    # An amount of the supplier's lines in the journal, in cents -> {account: lines of it}: the rent, a phone plan and a
    # lease are the same amount every month
    amounts: Mapping[int, Mapping[str, int]] = field(default_factory=dict)
    # A supplier the journal does not have: the journal as a whole, what it is offered from (``from_book``, D-226).
    book: Book | None = field(default=None, compare=False, repr=False)
    # Several suppliers in use go by the name, and nothing says which it is: what was approved here under the name is
    # offered, and no line is coded by it with no one picking (B-3873).
    several: bool = False

    def __bool__(self) -> bool:
        return bool(self.accounts)

    def use(self, account: str) -> AccountUse | None:
        return next((u for u in self.accounts if u.account == account), None)

    def within(self, units: frozenset[str]) -> Prior:
        """The supplier's coding to ``units`` alone (one company's business units, D-267), each account's share of
        theirs: a supplier billing two companies is never suggested the other company's accounts."""
        kept = tuple(u for u in self.accounts if u.business_unit in units)
        if len(kept) == len(self.accounts):
            return self
        weight = sum(u.weight for u in kept)
        kept = tuple(replace(u, share=u.weight / weight if weight else 0.0) for u in kept)
        return replace(self, accounts=kept, lines=sum(u.lines for u in kept), weight=weight,
                       units_of={code: tuple(bu for bu in found if bu in units)
                                 for code, found in self.units_of.items() if set(found) & units})  # fmt: skip

    def sure(self, line_text: str | None = None) -> AccountUse | None:
        """The one account a line of this supplier may be coded to with no one picking, or None: it has
        ``SURE_SHARE`` of the supplier's lines (by weight), of ``SURE_LINES`` lines at least, and the latest line a
        person approved here did not go elsewhere. For the line ``line_text``, the lines a person approved here to
        another account that are not alike to it (under ``SAID_ALIKE``) are left out of both: a lunch coded by hand
        on a courier's invoice is evidence about the next lunch, not about the supplier's ordinary lines (B-2252)."""
        top = self.accounts[0] if self.accounts else None
        if top is None or self.lines < SURE_LINES:
            return None
        line = None if line_text is None else keys(line_text)
        weight, latest = self.weight, 0  # (the latest lesson of a line approved to another account that counts)
        for use in self.accounts[1:]:
            lessons = {n: w for _, w, n in use.approved_lines}
            unlike = {n for k, _, n in use.approved_lines if line is not None and similarity(line, k) < SAID_ALIKE}
            weight -= sum(lessons[n] for n in unlike)
            latest = max([latest, *(n for n in (use.newest, *lessons) if n not in unlike)])
        if top.weight / weight < SURE_SHARE or latest > top.newest:
            return None
        return top

    def one_code(self) -> tuple[AccountUse, ...]:
        """The supplier's accounts of the one object.subsidiary that has ``SURE_SHARE`` of its lines (by weight), of
        ``SURE_LINES`` lines at least, when they are on several business units: its code is known and only the unit
        is open. Nothing is coded by it (D-212): it says why a line was left. () when there is none."""
        if self.lines < SURE_LINES or not self.weight:
            return ()
        by_code: dict[str, list[AccountUse]] = {}
        for use in self.accounts:
            by_code.setdefault(use.code, []).append(use)
        for uses in by_code.values():
            if (sum(u.weight for u in uses) / self.weight >= SURE_SHARE
                    and len({u.business_unit for u in uses if u.business_unit}) > 1):  # fmt: skip
                return tuple(uses)
        return ()

    @property
    def weighed(self) -> str:
        """What its counts are said with when its shares are not theirs: its lines of different ages count for
        different weights (``recent``)."""
        return ", recent lines counting more" if self.recent else ""

    def shares(self, most: int = 4) -> str:
        """The accounts' shares, the largest first: "60% / 25% / 15%"."""
        return " / ".join(f"{100 * u.share:.0f}%" for u in self.accounts[:most])

    def total_said(self) -> str:
        """How many lines it is counted from: "24 lines posted in JD Edwards", "27 lines (24 posted in JD Edwards, 3
        approved here)", "1 line posted in JD Edwards" (the journal's, of whatever period it covers: D-248)."""
        if self.approved and self.journal_lines:
            return f"{self.lines} lines ({self.journal_lines} posted in JD Edwards, {self.approved} approved here)"
        lines = "1 line" if self.lines == 1 else f"{self.lines} lines"
        return f"{lines} {'approved here' if self.approved else 'posted in JD Edwards'}"


EMPTY = Prior()


@dataclass
class Candidate:
    """One account offered for a line. ``account`` is the whole string, ``reason`` says why in plain words."""

    account: str
    business_unit: str
    code: str
    score: float = 0.0
    reason: str = ""
    source: str = ""  # vendor, supplier, others, words (or master: the vendor master's default account)
    lines: int = 0  # the lines behind it...
    of: int = 0  # ...of this many of the supplier's (0: not counted that way)
    share: float = 0.0
    guess: bool = False  # nothing says which business unit: the home one, for a person to confirm
    auto: bool = False  # strong enough to code the line with no one picking
    check: str = ""  # why a person must check it, said plainly
    name: str = ""  # the account's name
    example: str = ""  # a remark AP usually wrote for it, as written
    reasons: list[str] = field(default_factory=list)
    recent: bool = False  # its supplier's lines count by their age: ``share`` is not ``lines`` over ``of`` (D-251)
    named: str = ""  # put first for the line because the line or its ship-to names its business unit, said (B-2253)

    def decided(self) -> dict[str, Any]:
        """What decided a line coded to this candidate with no one picking (``LineItem.decided_by``): where the
        evidence came from, with the supplier's counts when it has them. The vendor's usual account is this
        vendor's own approvals."""
        source = "vendor" if self.source == "usual" else self.source
        counts = {"lines": self.lines, "of": self.of, "share": round(self.share, 4)} if self.of else {}
        if self.of and self.recent:
            counts["recent"] = True
        return decided(source, usual=True if self.source == "usual" else None, **counts)

    def kept(self) -> dict[str, Any]:
        """The candidate as a line keeps it (``LineItem.candidates``): plain values only."""
        out: dict[str, Any] = {"account": self.account, "business_unit": self.business_unit, "code": self.code,
                               "name": self.name, "reason": self.reason, "source": self.source}  # fmt: skip
        if self.of:
            out.update(lines=self.lines, of=self.of, share=round(self.share, 4))
        if self.guess:
            out["guess"] = True
        return out


# --- Finding the supplier, and counting --------------------------------------------------------------------------

# What each process keeps (D-195): a supplier's prior by vendor and the words of each chart's account names; and apart
# from them, so no prior lets them go, what is read of the journal as a whole, by database (its names, the words of
# its offices, its latest date, the journal as a whole for a supplier it does not have: a large group's 50,000
# suppliers' names 16 MB); its book apart from those too, which it would let go each time (B-4251: a big journal's
# passes any of these bounds, 54 MB for 200,000 lines, and is then kept alone); each while its stamp holds, the ones
# used longest ago let go first, and read back from the database (D-396).
_KEPT = Bounded("supplier priors", 6 * MB)
_WHOLE = Bounded("the journal's names and offices", 17 * MB)
_BOOK = Bounded("the journal as a whole", 6 * MB)
_LOCK = threading.Lock()


def _kept(key: tuple[Any, ...], stamp: Any, make: Any, kept: Bounded = _KEPT) -> Any:
    with _LOCK:
        hit = kept.get(key)
    if hit is not None and (hit[0] is stamp or hit[0] == stamp):
        return hit[1]
    made = make()
    with _LOCK:
        kept[key] = (stamp, made)
    return made


def _vendor(store: Any, vendor: Any, gst_number: Any = None) -> tuple[str, str, str, tuple[str, ...]]:
    """(the name, the vendor's key, its supplier number or "", the supplier numbers in use the name is shared by when
    nothing says which: else ()) of ``vendor``: the vendor list's row, or the name an invoice prints. Of two vendors
    whose names read alike, the one whose name is exactly the name printed; of several suppliers in use each under a
    number of its own (B-2161), the one the invoice's GST/HST number ``gst_number`` is (``Store.find_vendor``), else
    none of them, never the first in silence."""
    if isinstance(vendor, Mapping):
        name = str(vendor.get("display_name") or vendor.get("vendor_name") or "")
        return name, str(vendor.get("vendor_key") or vendor_key(name)), str(vendor.get("erp_id") or "").strip(), ()
    name = str(vendor or "")
    key = vendor_key(name)
    if not key:
        return name, "", "", ()
    rows = store.vendors_named(key)
    if not rows:
        found = store.find_vendor(name)  # (a name AP corrected to this vendor's, a person's name written another way)
        rows = [found] if found else []
    if not rows:
        return name, key, "", ()
    if len(rows) > 1 and (shared := store.vendors_sharing(name)):
        found = store.find_vendor(name, gst_number)
        if found is None:
            return name, key, "", tuple(str(v["erp_id"]).strip() for v in shared)
        return name, str(found["vendor_key"]), str(found.get("erp_id") or "").strip(), ()
    exact = [r for r in rows if _plain(r.get("display_name")) == _plain(name)]
    row = (exact or [r for r in rows if r["vendor_key"] == key] or rows)[0]
    return name, str(row["vendor_key"]), str(row.get("erp_id") or "").strip(), ()


@dataclass(frozen=True)
class _Names:
    """The journal's suppliers by name: whole names by their key, and the names long enough to have been cut."""

    whole: Mapping[str, tuple[tuple[str, str], ...]]  # vendor key -> ((supplier number, name as printed), ...)
    # (the name read plainly, supplier number, name as printed, its vendor key: worked out once, not for every prior)
    cut: tuple[tuple[str, str, str, str], ...]

    def __bool__(self) -> bool:
        return bool(self.whole or self.cut)


def _names_read(store: Any) -> tuple[_Names, dict[str, Any]]:
    """(the journal's suppliers by name, {supplier key: the last name it is listed under})."""
    whole: dict[str, dict[str, tuple[str, str]]] = {}
    cut = []
    rows = store.journal_supplier_names()
    for row in rows:
        number, name = str(row["supplier_number"]).strip(), str(row["supplier_name"] or "").strip()
        if not name:
            continue
        if len(name) >= NAME_CUT - 1:  # (25: the 26th character was a space, lost with the padding)
            cut.append((_plain(name), number, name, vendor_key(name)))
        else:
            whole.setdefault(vendor_key(name), {})[row["supplier_key"]] = (number, name)
    return _Names({k: tuple(v.values()) for k, v in whole.items()}, tuple(cut)), {r["supplier_key"]: r["supplier_name"]
                                                                                  for r in rows}  # fmt: skip


def _journal_names(store: Any, journal_stamp: tuple[Any, ...]) -> _Names:
    return _kept(("names", str(store.path)), journal_stamp, lambda: _whole(store, journal_stamp, NAMES), _WHOLE)


def suppliers_by_name(names: _Names, name: str) -> tuple[list[tuple[str, str]], bool, str]:
    """(the journal's suppliers that go by ``name``, each (supplier number, the name printed); whether their whole
    name reads as it; a note). By the rules at the top of this module: every supplier whose whole name reads as
    ``name``, else the one supplier whose cut name starts it; none, and the note says why, when two cut names do."""
    key, plain = vendor_key(name), _plain(name)
    found = list(names.whole.get(key, ()))
    # A name as long as the cut is also whole when nothing was cut off it but a legal form ("... LTD").
    found += [(number, printed) for _text, number, printed, its in names.cut if its == key]
    if found:
        return list(dict.fromkeys(found)), True, ""
    found = [(number, printed) for text, number, printed, _key in names.cut if plain.startswith(text)]
    numbers = sorted({supplier_key(number) for number, _ in found})
    if len(numbers) > 1:
        return [], False, (f"{len(numbers)} suppliers of the past invoice coding print the start of this name "
                           f"({', '.join(numbers[:4])}): give the vendor its supplier number")  # fmt: skip
    return found[:1], False, ""


def _left_out(store: Any, key: str, number: str, twins: Iterable[str], used: bool) -> frozenset[str]:
    """Which of ``twins``, the other supplier numbers the journal prints with the vendor's whole name
    (``supplier_key``), are not counted with ``number``, the vendor's own, when the vendor list keeps several suppliers
    in use under the name of ``key`` (``Store.vendors_sharing``, B-2161); none when it is one supplier's.

    Told apart by their GST/HST numbers, each has its own lines only (B-3832). A twin the numbers do not tell apart
    (the same number, another account of the business, none or no real one in the list, or a supplier number the list
    does not have) may be who sent the invoice, ``find_vendor`` giving the first in silence. So with one of those, in
    the list or the journal, a vendor with lines of its own (``used``: in the journal; or approved here) has every twin
    counted, as a name that is one supplier's has: its own lines alone never decide (B-3894). One with none takes none,
    but of a supplier set up twice under one number when no other goes by the name (B-3865)."""

    def real(gst: Any) -> bool:  # (not "000000000" or "123456789RT0001", typed where a number was asked for)
        found = BUSINESS_NUMBER.fullmatch(norm_tax_number(gst))
        return found is not None and len(set(found[1])) > 1 and luhn_ok(found[1])

    shared = store.vendors_sharing(key.partition(" #")[0]) if key else []
    if not shared:
        return frozenset()
    listed = {supplier_key(v["erp_id"]): v.get("expected_gst") for v in shared}
    listed.pop(supplier_key(number), None)
    twins = frozenset(twins)
    gst = (store.get_vendor(key) or {}).get("expected_gst")  # (its own row's, in use or stopped)
    if used or store.approved_coding(key)["accounts"]:
        told = all(real(listed.get(n)) and not same_tax_number(listed[n], gst) and not other_tax_account(listed[n], gst)
                   for n in twins | listed.keys())  # fmt: skip
        return twins if real(gst) and told else frozenset()
    twice = real(gst) and all(same_tax_number(other, gst) for other in listed.values())
    return frozenset() if twice else twins


def _journal_lines(store: Any, names: _Names, name: str, number: str,
                   key: str = "") -> tuple[list[dict[str, Any]], str, str]:  # fmt: skip
    """(the supplier's coding lines in the journal, the oldest first; how it was found: "number", "name" or ""; a
    note). Under the vendor's supplier number when it has one, and under any other number the journal prints with
    the same whole name: a supplier set up twice is one vendor in the vendor list, which keeps one number. Not when
    the vendor list keeps several suppliers in use under the name of ``key`` (the vendor's), told apart by their
    GST/HST numbers (``_left_out``, B-2161): the number is the supplier, its own lines only."""
    by_name, whole, note = suppliers_by_name(names, name)
    numbers = [number] if number else []
    read = {supplier_key(n): store.journal_lines_for(n) for n in numbers}
    if whole or not number:
        twins = {supplier_key(n) for n, _ in by_name} - read.keys()
        left_out = _left_out(store, key, number, twins, bool(read[supplier_key(number)])) if number and twins else ()
        numbers += [n for n, _ in by_name if supplier_key(n) not in left_out]
    for n in numbers:
        if supplier_key(n) not in read:
            read[supplier_key(n)] = store.journal_lines_for(n)
    used = [n for n, lines in read.items() if lines]
    lines = sorted((line for found in read.values() for line in found),
                   key=lambda line: (line["gl_date"], line["voucher_id"], line["n"]))  # fmt: skip
    if len(used) > 1:
        note = f"{len(used)} supplier numbers of the past invoice coding go by this name ({', '.join(used[:4])})"
    found_by = "" if not lines else "number" if number and read.get(supplier_key(number)) else "name"
    return lines, found_by, note


class _Count:
    """One account's use while it is counted."""

    def __init__(self) -> None:
        self.journal_lines = self.approved = self.other = self.invoices = self.newest = 0
        self.weight = 0.0
        self.unaged = 0.0  # ``weight`` with every journal line counting ``JOURNAL_WEIGHT``, whatever its age
        self.vouchers: set[Any] = set()
        self.last = ""
        self.shapes: Counter[str] = Counter()
        self.example: dict[str, str] = {}
        self.kept: Counter[str] = Counter()  # the remarks approved here, by shape: lines...
        self.kept_weight: Counter[str] = Counter()  # ...and what they count for
        self.typed: set[str] = set()  # the shapes a person typed here
        self.line_texts: dict[str, list[float]] = {}  # a line a person approved: [what it counts for, its lesson]
        # The (subledger, type) of the journal's lines and the lines approved here, by what they count for (D-268,
        # B-2830); their units, and the units a person typed here (those decide when there are: a correction)
        self.ledgers: Counter[tuple[str, str]] = Counter()
        self.units: set[float] = set()
        self.typed_units: set[float] = set()
        self.units_shared = False  # (a line's units shared over the parts it was split into: B-3881)


class _Counted:
    """A supplier's coding while it is counted: each (business unit, GL code)'s use, and what is said of the supplier
    as a whole."""

    def __init__(self) -> None:
        self.uses: dict[tuple[str, str], _Count] = {}
        self.vouchers: dict[Any, int] = {}  # a journal voucher -> its coding lines
        self.words: dict[str, Counter[str]] = {}  # a word -> {account: lines with it}
        self.latest: tuple[int, str, str] = (0, "", "")  # the latest line a person approved: (id, account, day)
        self.amounts: dict[int, Counter[str]] = {}  # an amount in cents -> {account: lines}, the latest used last

    def said(self, pair: tuple[str, str], text: Any, lines: int = 1) -> None:
        for word in keys(str(text or "")):
            self.words.setdefault(word, Counter())[join_account(*pair)] += lines

    def journal(self, lines: list[dict[str, Any]], latest: str = "") -> None:
        """The journal's coding lines of the supplier, the oldest first (``Store.journal_lines_for``), each counting by
        its age from ``latest``, the latest G/L date of the journals loaded (``age_weight``)."""
        for line in lines:
            pair = (clean(line["business_unit"]), code_of(line["object"], line["subsidiary"]))
            use = self.uses.setdefault(pair, _Count())
            use.journal_lines += 1
            use.weight += age_weight(line["gl_date"], latest)
            use.unaged += JOURNAL_WEIGHT
            use.vouchers.add(line["voucher_id"])
            use.last = max(use.last, str(line["gl_date"] or ""))
            self.vouchers[line["voucher_id"]] = int(line["voucher_coding_lines"] or 1)
            if clean(line.get("subledger")):
                use.ledgers[(clean(line["subledger"]), clean(line.get("subledger_type")))] += 1
            if line.get("units"):
                use.units.add(float(line["units"]))
            if cents := round(100 * float(line["amount"] or 0)):
                same = self.amounts[cents] = self.amounts.pop(cents, None) or Counter()
                same[join_account(*pair)] += 1
            shape = remark_shape(line["remark"])
            if shape:
                use.shapes[shape] += 1
                use.example[shape] = str(line["remark"]).strip()  # (the latest one as written)
                self.said(pair, line["remark"])

    def approved(self, counted: dict[str, Any]) -> None:
        """The vendor's lessons, counted (``Store.approved_coding``)."""

        def pair_of(row: dict[str, Any]) -> tuple[str, str]:
            unit = clean(row["final_cc"])
            return ("" if unit == UNASSIGNED else unit, clean(row["final_gl"]))

        for row in counted["accounts"]:
            pair = pair_of(row)
            use = self.uses.setdefault(pair, _Count())
            n, by_person = int(row["lines"]), row["outcome"] in WEIGHTS
            use.weight += n * WEIGHTS.get(row["outcome"], JOURNAL_WEIGHT)
            use.unaged += n * WEIGHTS.get(row["outcome"], JOURNAL_WEIGHT)
            use.approved += n if by_person else 0
            use.other += 0 if by_person else n
            use.invoices += int(row["invoices"] or 0)
            use.last = max(use.last, str(row["last_at"] or "")[:10])
            use.newest = max(use.newest, row["newest"] if by_person else 0)
            if by_person and row["newest"] > self.latest[0]:
                self.latest = (row["newest"], join_account(*pair), str(row["last_at"] or "")[:10])
        for row in counted["descriptions"]:
            pair = pair_of(row)
            use = self.uses.get(pair)
            if use is None:
                continue
            self.said(pair, row["description"], int(row["lines"]))
            if row["outcome"] in WEIGHTS:
                had = use.line_texts.setdefault(row["description"], [0.0, 0])
                had[0] += int(row["lines"]) * WEIGHTS[row["outcome"]]
                had[1] = max(had[1], row["newest"])
                continue
            shape = remark_shape(row["description"])  # imported past coding: the department's words, as a remark is
            if shape:
                use.shapes[shape] += int(row["lines"])
                use.example.setdefault(shape, str(row["description"]).strip())
        self.remarked(counted.get("remarks") or [], pair_of)
        self.ledgered(counted.get("ledgers") or [], pair_of)

    def remarked(self, rows: list[dict[str, Any]], pair_of: Any) -> None:
        """The remarks approved here with the vendor's lines (the newest first), counted with the journal's: one a
        person typed counts as a correction does, one a person approved as suggested as an approval, one nobody
        looked at (approved in bulk) as a line of the journal. The latest wording is the shape's example."""
        for row in reversed(rows):
            use, shape = self.uses.get(pair_of(row)), remark_shape(row["final_remark"])
            if use is None or not shape:
                continue
            by_person, typed = row["outcome"] in WEIGHTS, row["remark_from"] == "person"
            weight = CORRECTION_WEIGHT if typed else APPROVAL_WEIGHT if by_person else JOURNAL_WEIGHT
            use.kept[shape] += int(row["lines"])
            use.kept_weight[shape] += int(row["lines"]) * weight
            use.example[shape] = str(row["final_remark"]).strip()
            if typed:
                use.typed.add(shape)

    def ledgered(self, rows: list[dict[str, Any]], pair_of: Any) -> None:
        """The subledgers and units approved here with the vendor's lines (B-2830), counted with the journal's as a
        remark is: one a person typed counts as a correction, one a person approved as filled as an approval, one
        nobody looked at as a line of the journal. The units of a split line's part are its share, never the units of
        the supplier's next line: none is suggested on that account from then on, a person types them (B-3881)."""
        for row in rows:
            use = self.uses.get(pair_of(row))
            if use is None:
                continue
            typed = row["ledger_from"] == "person" and row["outcome"] in WEIGHTS
            weight = CORRECTION_WEIGHT if typed else APPROVAL_WEIGHT if row["outcome"] in WEIGHTS else JOURNAL_WEIGHT
            if clean(row["final_subledger"]):
                use.ledgers[(clean(row["final_subledger"]), clean(row["final_subledger_type"]))] += (
                    int(row["lines"]) * weight)  # fmt: skip
            if row["final_units"] and row["ledger_from"] == "split":
                use.units_shared = True
            elif row["final_units"]:
                (use.typed_units if typed else use.units).add(float(row["final_units"]))


def _use(pair: tuple[str, str], u: _Count, weight: float) -> AccountUse:
    ledger = u.ledgers.most_common(1)[0][0] if u.ledgers else ("", "")
    units = set() if u.units_shared else u.typed_units or u.units
    shapes = u.shapes.most_common(TEXTS_KEPT)
    said = u.shapes + u.kept  # the journal's remarks and the ones approved here, the heaviest shape first
    usual = sorted(said, key=lambda shape: u.shapes[shape] * JOURNAL_WEIGHT + u.kept_weight[shape], reverse=True)
    lines: dict[frozenset[str], list[float]] = {}  # the lines a person approved to it, by their words
    for text, (counts, lesson) in list(u.line_texts.items())[:TEXTS_KEPT]:
        if k := keys(text):
            had = lines.setdefault(k, [0.0, 0])
            had[0], had[1] = had[0] + counts, max(had[1], lesson)
    return AccountUse(
        account=join_account(*pair), business_unit=pair[0], code=pair[1],
        lines=u.journal_lines + u.approved + u.other, vouchers=len(u.vouchers) + u.invoices,
        journal_lines=u.journal_lines, approved=u.approved, weight=u.weight, share=u.weight / weight,
        last_date=u.last, remarks=tuple(Remark(shape, said[shape], u.example[shape], shape in u.typed)
                                        for shape in usual[:REMARKS_KEPT]), remarked=sum(said.values()),
        remark_keys=tuple(dict.fromkeys(k for shape, _ in shapes if (k := keys(shape)))),
        line_keys=tuple(lines), approved_lines=tuple((k, counts, int(lesson)) for k, (counts, lesson) in lines.items()),
        newest=u.newest, subledger=ledger[0], subledger_type=ledger[1],
        units=next(iter(units)) if len(units) == 1 else None,
    )  # fmt: skip


def _built(number: str, name: str, found_by: str, note: str, lines: list[dict[str, Any]],
           approved: dict[str, Any], offices: frozenset[str] = frozenset(), latest: str = "") -> Prior:  # fmt: skip
    """The prior from a supplier's journal lines and the vendor's lessons counted; ``offices``: the journal's words
    that say for whom (``_offices``), for ``Prior.unit_words``; ``latest``: the latest G/L date of the journals
    loaded, the lines' age is measured from (``age_weight``)."""
    counted = _Counted()
    counted.journal(lines, latest)
    counted.approved(approved)
    weight = sum(u.weight for u in counted.uses.values())
    if weight <= 0:
        return Prior(journal=True, supplier_number=number, supplier_name=name, found_by=found_by, note=note)
    accounts = sorted((_use(pair, u, weight) for pair, u in counted.uses.items()),
                      key=lambda a: (a.weight, a.last_date), reverse=True)  # fmt: skip
    units: dict[str, Counter[str]] = {}
    for a in accounts:
        if a.business_unit:
            units.setdefault(a.code, Counter())[a.business_unit] += a.lines
    vouchers = counted.vouchers
    return Prior(
        unit_words=_unit_words(counted.uses, offices) if len({a.business_unit for a in accounts}) > 1 else {},
        journal=True, supplier_number=number, supplier_name=name, found_by=found_by, note=note,
        accounts=tuple(accounts), lines=sum(a.lines for a in accounts),
        journal_lines=sum(a.journal_lines for a in accounts), approved=sum(a.approved for a in accounts),
        vouchers=len(vouchers) + sum(u.invoices for u in counted.uses.values()), weight=weight,
        one_line_share=sum(1 for n in vouchers.values() if n == 1) / len(vouchers) if vouchers else 0.0,
        units_of={code: tuple(u for u, _ in c.most_common()) for code, c in units.items()},
        latest_approved=counted.latest[1], latest_approved_on=counted.latest[2],
        word_lines={w: dict(c) for w, c in counted.words.items()},
        word_weight={w: 1.0 / len(c) for w, c in counted.words.items() if len(c) > 1},
        recent=_aged(counted.uses.values(), weight),
        amounts={cents: dict(c) for cents, c in list(counted.amounts.items())[-AMOUNTS_KEPT:]}
        if len(counted.uses) > 1 else {},  # (with one account an amount tells nothing apart)
    )  # fmt: skip


def _aged(uses: Any, weight: float) -> bool:
    """Whether the lines' ages changed the accounts' shares (``Prior.recent``): not when every line is of the latest
    year, nor when all of them went to one account."""
    unaged = sum(u.unaged for u in uses)
    return any(abs(u.weight / weight - u.unaged / unaged) > 1e-9 for u in uses)


def _unit_words(uses: Mapping[tuple[str, str], _Count], offices: frozenset[str]) -> dict[str, str]:
    """{a word of AP's remarks: the one business unit of the supplier whose lines have it}, on ``UNIT_WORD_LINES``
    lines at least, and one of the ``offices``: it says for whom, not what was bought. ``Prior.unit_words``."""
    on: dict[str, Counter[str]] = {}
    for (unit, _), use in uses.items():
        for shape, lines in (use.shapes + use.kept).items():
            for word in keys(shape):
                on.setdefault(word, Counter())[unit] += lines
    return {word: unit for word, units in on.items()
            if len(units) == 1 and (unit := next(iter(units))) and units[unit] >= UNIT_WORD_LINES
            and word in offices}  # fmt: skip


def prior_for(store: Any, vendor: Any, always: bool = False, gst_number: Any = None) -> Prior:
    """The prior of the supplier ``vendor`` is: the vendor list's row of an invoice's vendor (``Store.find_vendor``),
    or the name the invoice prints, with its GST/HST number ``gst_number`` (it says which of several suppliers in use
    that share the name the invoice is from; when nothing does, none of their journal lines are counted, B-3833).
    ``EMPTY`` when no journal is loaded, unless ``always`` (the caller codes to whole account strings: a chart of
    accounts was imported): then it is counted from the vendor's approved lines alone, and ``Prior.journal`` is
    False. A supplier the journal does not have still has a prior once lines of it were approved here;
    ``Prior.found_by`` and ``note`` say how it was looked for. Kept in this process until the journal, the vendor's
    lessons or the vendor list change. Shared: read it, don't change it. A supplier the journal does not have
    carries the journal as a whole (``Prior.book``, D-226), kept with the priors."""
    name, key, number, shared = _vendor(store, vendor, gst_number)
    if not key:
        return EMPTY
    stamp = store.prior_stamp(key)
    if not stamp[0] and not always:  # no journal was ever loaded
        return EMPTY
    journal = stamp[:3]  # (what is learned of the journal: its count of changes on this database, B-2995; the pilot)

    def make() -> Prior:
        names = _journal_names(store, journal)
        if not names and not always:  # every journal was taken out again
            return EMPTY
        if shared:  # several suppliers in use go by the name, and nothing says which: none of their lines
            lines, found_by = [], ""
            note = f"{len(shared)} suppliers of the vendor list go by this name ({', '.join(shared[:4])}): pick one"
        else:
            lines, found_by, note = _journal_lines(store, names, name, number, key) if names else ([], "", "")
        offices = _offices(store, journal) if names else frozenset()
        latest = _kept(("latest", str(store.path)), journal, lambda: _whole(store, journal, LATEST),
                       _WHOLE) if names else ""  # fmt: skip
        return replace(_built(str(lines[-1]["supplier_number"]).strip() if lines else "",
                              str(lines[-1]["supplier_name"]) if lines else "", found_by, note, lines,
                              store.approved_coding(key), offices, latest), journal=bool(names),
                       several=bool(shared))  # fmt: skip

    prior = _kept(("prior", str(store.path), key, number, "" if number else _plain(name), always, shared), stamp,
                  make)  # fmt: skip
    if prior.journal and not prior:  # a supplier the journal does not have: offered from the journal as a whole
        return replace(prior, book=_book(store, journal))
    return prior


# --- Ranking a line ----------------------------------------------------------------------------------------------


def _listed_names(reference: ReferenceData) -> Mapping[str, tuple[str, str]]:
    """{GL code: (its description, its description and category)} of the GL account list, worked out once for a list
    (kept while the list lives: by a weak reference, so the cache holds no chart)."""
    table = reference.chart_of_accounts
    kept_key = ("chart", id(table))
    with _LOCK:
        hit = _KEPT.get(kept_key)
    if hit is not None and hit[0]() is table:
        return hit[1]
    names = {row[table.key_column]: (str(row.get("description") or ""),
                                     " ".join(str(v) for k, v in row.items() if k != table.key_column))
             for row in table.rows}  # fmt: skip
    with _LOCK:
        _KEPT[kept_key] = (weakref.ref(table), names)
    return names


def account_name(reference: ReferenceData, business_unit: str, code: str) -> str:
    """An account's name as shown: its description on that business unit when a chart of accounts was imported, else
    the GL account list's ("" for a code the list does not have)."""
    own = reference.pairs.description(business_unit, code) if reference.pairs is not None and business_unit else ""
    return own or _listed_names(reference).get(code, ("", ""))[0]


def name_words(reference: ReferenceData, business_unit: str, code: str) -> frozenset[str]:
    """The words of an account's name a line is compared with: its description on that business unit when a chart of
    accounts was imported, and the GL account list's description and category (the title account above it, which
    says what a description cut at 30 characters no longer does)."""
    listed = _listed_names(reference).get(code, ("", ""))[1]
    own = reference.pairs.description(business_unit, code) if reference.pairs is not None and business_unit else ""
    return keys(f"{own} {listed}" if own else listed)


_LISTED = re.compile(r"\s*(?:[&/,;+]|\band\b|\bet\b)\s*", re.I)  # between the things an account's name lists


def _told(reference: ReferenceData) -> tuple[Mapping[str, tuple[str, ...]], Mapping[str, tuple[Any, ...]]]:
    """What the names of the GL account list say, for ``reads_like``: ({a telling word: the codes whose name has
    it}, {a code: (the words of its name, the things the name lists)}). A word tells when at most ``DISTINCT`` names
    have it ("Laptops", not "Fees"). What a name lists is the name before a dash ("Courier - Domestic" is a courier
    account), cut at "&", "/", "," and "and" ("Laptops & Desktops" lists two things), each as its words; a thing
    with no telling word is left out."""
    names = {code: name for code, (name, _) in _listed_names(reference).items()}
    words = {code: keys(name) for code, name in names.items()}
    common = Counter(word for found in words.values() for word in found)
    by_word: dict[str, list[str]] = {}
    told = {}
    for code, name in names.items():
        telling = {word for word in words[code] if common[word] <= DISTINCT}
        things = (keys(thing) for thing in _LISTED.split(name.partition(" - ")[0]))
        told[code] = (words[code], tuple(thing for thing in things if thing & telling))
        for word in telling:
            by_word.setdefault(word, []).append(code)
    return {word: tuple(codes) for word, codes in by_word.items()}, told


def reads_like(reference: ReferenceData, line_text: str) -> list[str]:
    """The GL codes of the GL account list whose name a line says, the name with most of the line's words first: the
    line has every word of one of the things the name lists ("Dell Latitude 5540 laptop" has the "Laptops" of
    "Laptops & Desktops", "Annual software subscription renewal" both words of "Software Subscriptions"), or says
    nothing but words of the name ("Consulting services - October" for "Management Consulting"); and one of those
    words is a telling one (``_told``). One word of two is not the name: "Ground shipment waybill" is not "Ground
    Transport", nor "Fuel surcharge" "Fleet Fuel", nor "Duties and brokerage" "Brokerage Fees". Singular and plural
    are one word (``line_match.keys``). The names are read once for a list, as ``_listed_names``."""
    table = reference.chart_of_accounts
    by_word, told = _kept(("told", id(table)), weakref.ref(table), lambda: _told(reference))
    line = keys(line_text)
    found = []
    for code in dict.fromkeys(code for word in sorted(line) for code in by_word.get(word, ())):
        words, things = told[code]
        if line <= words or any(thing <= line for thing in things):
            found.append((len(line & words), code))
    return [code for _, code in sorted(found, key=lambda f: -f[0])]


_NUMBER = re.compile(r"(?<![\w.,/-])0*(\d+)(?![\w.,/]|-\d)")  # a number on its own, its leading zeros aside
UNIT_NUMBER = 10  # what a unit's number printed counts for in ``units_named``: more than every word of a name


def units_named(reference: ReferenceData, line_text: str) -> dict[str, int]:
    """{a business unit a line names: how many words of its name the line has}: the line has every word of the
    unit's name, the words more than ``DISTINCT`` business units' names have aside ("Smartphone device balance - IT
    - Data Centre" names IT - Data Centre; "Prairie" is Prairie Administration where four units are an
    Administration), or of a name of two words or more every word of which that many have ("Finance & Accounting"
    where four units are a Finance & Accounting, B-2372); or the unit's number, leading zeros aside, of
    ``UNIT_NUMBER_DIGITS`` digits at least ("Cost centre 21061028" names 0021061028; it counts ``UNIT_NUMBER``,
    D-226). A unit whose name is part of another's named ("Finance & Accounting" of "Prairie Finance &
    Accounting") is not named. Of the business units with an account offered; none with no chart imported."""
    pairs = reference.pairs
    if pairs is None:
        return {}

    def read() -> tuple[dict[str, frozenset[str]], dict[str, str], dict[str, frozenset[str]]]:
        units = pairs.business_units()
        names = {unit: keys(pairs.name_of(unit)) for unit in units}
        common = Counter(word for found in names.values() for word in found)
        told = {unit: frozenset(w for w in found if common[w] <= DISTINCT) for unit, found in names.items()}
        told = {unit: words or (names[unit] if len(names[unit]) > 1 else words) for unit, words in told.items()}
        numbers = {unit.lstrip("0"): unit for unit in units if len(unit.lstrip("0")) >= UNIT_NUMBER_DIGITS}
        return {unit: words for unit, words in told.items() if words}, numbers, names

    line = keys(line_text)
    told, numbers, names = _kept(("units", id(pairs)), weakref.ref(pairs), read)
    found = {unit: len(words) for unit, words in told.items() if words <= line}
    found = {unit: n for unit, n in found.items() if not any(names[unit] < names[other] for other in found)}
    for number in _NUMBER.findall(line_text) if numbers else ():
        if number in numbers:
            found[numbers[number]] = UNIT_NUMBER
    return found


def unit_words_said(prior: Prior | None, reference: ReferenceData, text: str) -> dict[str, list[str]]:
    """{a business unit of the supplier: the words of ``text`` that AP's remarks for its lines alone have}
    (``Prior.unit_words``: "4410 Alder", the office a remark ends with), but a word of an account's name of the GL
    account list (it says what was bought, not for whom). None with no chart imported."""
    if prior is None or not prior.unit_words or reference.pairs is None:
        return {}
    found: dict[str, list[str]] = {}
    for word in sorted(keys(text)):
        unit = prior.unit_words.get(word)
        if unit is not None and word not in _named_words(reference):
            found.setdefault(unit, []).append(word)
    return found


def _named_words(reference: ReferenceData) -> frozenset[str]:
    """Every word of the names (and categories) of the GL account list, worked out once for a list."""
    table = reference.chart_of_accounts

    def read() -> frozenset[str]:
        return frozenset(word for _, listed in _listed_names(reference).values() for word in keys(listed))

    return _kept(("name words", id(table)), weakref.ref(table), read)


def names_with(reference: ReferenceData) -> Mapping[str, int]:
    """{a word of the names (and categories) of the GL account list: how many accounts' have it}, worked out once for
    a list: "Furniture" one, "Fees" most of the professional fees."""
    table = reference.chart_of_accounts

    def read() -> Mapping[str, int]:
        return Counter(word for _, listed in _listed_names(reference).values() for word in keys(listed))

    return _kept(("names with", id(table)), weakref.ref(table), read)


def kinds_named(reference: ReferenceData) -> tuple[Mapping[str, Mapping[str, float]], Mapping[str, float]]:
    """({a kind of purchase (``purchase_kinds``): {a GL code whose name says it: 1.0, or ``TITLE_SAYS`` when only the
    title account above it does}}, {a kind: what it counts for, 1 over the accounts whose name says it}), worked out
    once for a list: "Courier - Domestic" is courier and parcels, and postage only by its title "Postage & Courier"."""
    table = reference.chart_of_accounts

    def read() -> tuple[Mapping[str, Mapping[str, float]], Mapping[str, float]]:
        found: dict[str, dict[str, float]] = {}
        for code, (name, listed) in _listed_names(reference).items():
            own = kinds(keys(name))
            for kind in {*own, *kinds(keys(listed))}:
                found.setdefault(kind, {})[code] = 1.0 if kind in own else TITLE_SAYS
        return found, {kind: 1.0 / max(1, sum(1 for says in codes.values() if says == 1.0))
                       for kind, codes in found.items()}  # fmt: skip

    return _kept(("kinds named", id(table)), weakref.ref(table), read)


# --- A supplier the journal does not have: the journal as a whole (D-226) -----------------------------------------

BOOK_ALIKE = 0.2  # another supplier's remark this alike to a line (``line_match.similarity``) is evidence for it
NAMED_MOST = 12  # a word of the vendor's name more of the journal's suppliers' names have says nothing of what it sells
W_VENDOR = 1.5  # ``from_book``: times the share of the code in the lines of the suppliers named alike
BOOK_OFFERED = 8  # GL codes ``from_book`` offers at most...
BOOK_LEAST = 0.3  # ...of this score at least (by the name alone: a fifth of the lines of the suppliers named alike)
_APART = "\x1f"  # between the business units of a GL code in ``Book.units_of``


@dataclass(frozen=True)
class Book:
    """The journal as a whole, for a supplier it does not have: each different shape of remark AP wrote and
    the GL code it went to (``index``, by words: a word that went to several codes counts for less), with its lines
    and its suppliers; the words of the suppliers' names, each with the share of each GL code in each of those
    suppliers' lines; and the business units of each GL code."""

    index: Index
    lines: tuple[int, ...]  # of each entry of ``index``...
    suppliers: tuple[int, ...]
    examples: tuple[str, ...]  # ...and a remark of it as written
    named: Mapping[str, tuple[Mapping[str, float], ...]]  # a word of suppliers' names -> each one's {code: share}
    by_letter: Mapping[str, tuple[str, ...]]  # the words of ``named`` and ``crowded`` by their first letter
    # a GL code -> the business units its lines went to, the most first, as one text (``units``): a large group's
    # 80 codes each on 12,000 business units are 1,000,000 references as tuples, 9 MB as texts
    units_of: Mapping[str, str]
    # the words of more than NAMED_MOST suppliers' names, which say nothing (``from_book``): kept without their shares
    crowded: frozenset[str] = frozenset()

    def units(self, code: str) -> tuple[str, ...]:
        """The business units ``code``'s lines went to, the most first."""
        return tuple(self.units_of[code].split(_APART)) if self.units_of.get(code) else ()


def _book(store: Any, journal_stamp: tuple[Any, ...]) -> Book:
    """The ``Book`` of ``store``'s journal, read when a supplier it does not have is coded and kept with the priors
    while ``journal_stamp`` holds (the made-up year's 7,500 lines: 0.1 s, 1.5 MB)."""
    return _kept(("book", str(store.path)), journal_stamp, lambda: _whole(store, journal_stamp, BOOK), _BOOK)


SHAPES_KEPT = 100_000  # remarks whose words ``_Shaped`` keeps at once (a remark that names an office is one of many)


class _Shaped(dict):
    """The words of each remark's shape (``keys(remark_shape(...))``), worked out once a remark while the journal is
    read: a large group's 1,500,000 rows of counted remarks have far fewer different remarks. At most
    ``SHAPES_KEPT``, then begun again: a journal whose remarks name an office or a job each has a million."""

    def __call__(self, remark: Any) -> frozenset[str]:
        text = str(remark or "")
        words = self.get(text)
        if words is None:
            if len(self) >= SHAPES_KEPT:
                self.clear()
            words = self[text] = keys(remark_shape(text))
        return words


def _offices(store: Any, journal_stamp: tuple[Any, ...]) -> frozenset[str]:
    """The words of the journal's remarks that went to ``UNIT_WORD_SHARE`` of its GL codes and ``UNIT_WORD_CODES``
    at least: they say for whom a purchase was ("alder" of "4410 Alder"), not what it was ("filter" of "filter
    change" goes with one code), for ``Prior.unit_words``. Kept while ``journal_stamp`` holds."""
    return _kept(("offices", str(store.path)), journal_stamp, lambda: _whole(store, journal_stamp, OFFICES), _WHOLE)


def _remarks_read(store: Any, names: Mapping[str, Any]) -> tuple[frozenset[str], Book]:
    """(``_offices``, ``_book``) of one pass over the journal's counted remarks."""
    entries: dict[tuple[frozenset[str], str], list[Any]] = {}  # (words, code) -> [lines, its suppliers, a remark]
    coded: dict[str, Counter[str]] = {}  # a supplier -> {code: lines}
    units_of: dict[str, Counter[str]] = {}
    units: dict[Any, str] = {}  # (each business unit's text once, however many codes went to it, as written -> kept)
    codes: dict[str, set[str]] = {}  # a word of the remarks -> the codes it went to
    every = set()
    shaped = _Shaped()
    code_at: dict[tuple[Any, Any], str] = {}  # (each object and subsidiary's code worked out once)
    for supplier, business_unit, obj, subsidiary, remark, counted in store.journal_remark_counts():
        code, lines = code_at.get((obj, subsidiary)), int(counted)
        if code is None:
            code = code_at[(obj, subsidiary)] = code_of(obj, subsidiary)
        every.add(code)
        if (of_supplier := coded.get(supplier)) is None:  # (a new Counter only for a new supplier, code, unit)
            of_supplier = coded[supplier] = Counter()
        of_supplier[code] += lines
        unit = units.get(business_unit)
        if unit is None:
            unit = units[business_unit] = clean(business_unit)
        if (on_units := units_of.get(code)) is None:
            on_units = units_of[code] = Counter()
        on_units[unit] += lines
        words = shaped(remark)
        for word in words:
            codes.setdefault(word, set()).add(code)
        if words:  # (its suppliers: the one, else a set of them: most remarks are one supplier's)
            entry = entries.get((words, code))
            if entry is None:
                entries[(words, code)] = [lines, supplier, str(remark).strip()]
                continue
            entry[0] += lines
            if isinstance(entry[1], set):
                entry[1].add(supplier)
            elif entry[1] != supplier:
                entry[1] = {entry[1], supplier}
    least = max(UNIT_WORD_CODES, UNIT_WORD_SHARE * len(every))
    offices = frozenset(word for word, found in codes.items() if len(found) >= least)
    named: dict[str, list[Mapping[str, float]]] = {}
    for supplier, name in names.items():
        if supplier in coded:
            total = sum(coded[supplier].values())
            shares = {code: n / total for code, n in coded[supplier].items()}
            for word in keys(vendor_key(name)):
                named.setdefault(word, []).append(shares)
    letters: dict[str, list[str]] = {}
    for word in named:
        letters.setdefault(word[0], []).append(word)
    found = list(entries.items())
    return offices, Book(
        index=Index([words for (words, _), _ in found], [code for (_, code), _ in found]),
        lines=tuple(e[0] for _, e in found), suppliers=tuple(len(e[1]) if isinstance(e[1], set) else 1
                                                             for _, e in found),
        examples=tuple(e[2] for _, e in found),
        named={w: tuple(v) for w, v in named.items() if len(v) <= NAMED_MOST},
        by_letter={k: tuple(v) for k, v in letters.items()},
        units_of={code: _APART.join(u for u, _ in c.most_common()) for code, c in units_of.items()},
        crowded=frozenset(w for w, v in named.items() if len(v) > NAMED_MOST),
    )  # fmt: skip


# --- What is worked out of the journal as a whole, kept in the database (D-396) ----------------------------------
# Its names, the words of its offices, its latest date and the journal as a whole for a supplier it does not have:
# worked out when the past coding is loaded or forgotten (``learn``), in one pass, and kept in the database under the
# stamp they were worked out with (``Store.keep_learned``), so the first invoice after a load reads them (a large
# group's journal: 13 to 30 s to work out, under a second to read back) and a process whose cache let one go reads it
# back rather than working it out again. Never trusted under another stamp: worked out again then, as before, and
# kept. Data, never code: JSON, compressed.

NAMES, OFFICES, LATEST, BOOK = "journal names", "journal offices", "journal latest", "journal book"
LEARNED_FORM = 2  # the form they are kept in; one kept in another is worked out again (1: names without their keys)


def _stamp_text(journal_stamp: tuple[Any, ...]) -> str:
    """The stamp what is kept is kept under: its form, the journal's stamp and the app's build (``_build``), so an
    update works it out again once (a large group's: about 22 s), even one that changed how without raising
    ``LEARNED_FORM``."""
    build = _build()
    return json.dumps([LEARNED_FORM, *journal_stamp, *([build] if build else [])])


@functools.cache
def _build() -> str:
    """The app's build as its stamp names it (ap_coder/BUILD, filled in by a ZIP, git archive or the offline bundle),
    read once a process; "" for a checkout or a folder without one (the stamp then as before)."""
    stamp = paths.build_stamp(paths.PROJECT_DIR)
    return stamp["commit"] if stamp["source"] == "stamp" else ""


def _packed(value: Any) -> bytes:
    """``value`` as compressed JSON, a dict's values one at a time (the book's whole text is never held at once)."""
    packer, out = zlib.compressobj(6), []
    items = value.items() if isinstance(value, dict) else None
    if items is None:
        out.append(packer.compress(json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf-8")))
    else:
        for n, (key, each) in enumerate(items):
            text = json.dumps(each, separators=(",", ":"), allow_nan=False)
            out.append(packer.compress(f"{',' if n else '{'}{json.dumps(key)}:{text}".encode()))
        out.append(packer.compress(b"}" if value else b"{}"))
    out.append(packer.flush())
    return b"".join(out)


def _unpacked(data: bytes) -> Any:
    return json.loads(zlib.decompress(data).decode("utf-8"))


def _names_out(names: _Names) -> Any:
    return {"whole": {k: [list(p) for p in v] for k, v in names.whole.items()}, "cut": [list(c) for c in names.cut]}


def _names_in(kept: Any) -> _Names:
    return _Names({k: tuple((str(n), str(name)) for n, name in v) for k, v in kept["whole"].items()},
                  tuple((str(a), str(b), str(c), str(d)) for a, b, c, d in kept["cut"]))  # fmt: skip


def _book_out(book: Book) -> Any:
    at: dict[int, int] = {}  # (a supplier's shares once, however many words of its name have them)
    listed: list[Mapping[str, float]] = []
    named = {}
    for word, found in book.named.items():
        for each in found:
            if id(each) not in at:
                at[id(each)] = len(listed)
                listed.append(each)
        named[word] = [at[id(each)] for each in found]
    return {"entries": [sorted(e) for e in book.index.entries], "codes": list(book.index.accounts),
            "lines": list(book.lines), "suppliers": list(book.suppliers), "examples": list(book.examples),
            "shares": listed, "named": named, "letters": {k: list(v) for k, v in book.by_letter.items()},
            "units": dict(book.units_of), "crowded": sorted(book.crowded)}  # fmt: skip


def _book_in(kept: Any) -> Book:
    shares = [dict(each) for each in kept["shares"]]
    words: dict[tuple[str, ...], frozenset[str]] = {}  # (each set of words once, however many codes it went to)
    return Book(
        index=Index([words.setdefault(tuple(e), frozenset(e)) for e in kept["entries"]],
                    [str(c) for c in kept["codes"]]),
        lines=tuple(kept["lines"]), suppliers=tuple(kept["suppliers"]), examples=tuple(kept["examples"]),
        named={w: tuple(shares[n] for n in found) for w, found in kept["named"].items()},
        by_letter={k: tuple(v) for k, v in kept["letters"].items()}, units_of=dict(kept["units"]),
        crowded=frozenset(kept["crowded"]),
    )  # fmt: skip


_FORMS: dict[str, tuple[Any, Any]] = {
    NAMES: (_names_out, _names_in),
    OFFICES: (sorted, frozenset),
    LATEST: (str, str),
    BOOK: (_book_out, _book_in),
}


def _read_back(store: Any, what: str, journal_stamp: tuple[Any, ...]) -> Any:
    """What is kept of the journal as a whole under ``what`` for ``journal_stamp``; None when it is not."""
    try:
        kept = store.learned(what, _stamp_text(journal_stamp))
        return None if kept is None else _FORMS[what][1](_unpacked(kept))
    except (sqlite3.Error, zlib.error, ValueError, TypeError, KeyError, IndexError):
        return None


# The parts worked out by a look that could not keep them (a load holding the write lock), by database and stamp: the
# others that look asks are taken from here, not worked out again each (B-3327); each let go once given, and all once
# what is kept is read back.
_MADE: dict[tuple[str, str], dict[str, Any]] = {}


def _whole(store: Any, journal_stamp: tuple[Any, ...], what: str) -> Any:
    """``what`` of the journal as a whole (``NAMES``, ``OFFICES``, ``LATEST``, ``BOOK``): kept in the database under
    ``journal_stamp``, else worked out now with the rest, kept (a moment's wait at most for another writer) and
    given; the rest, when they could not be kept, given to the next asks (``_MADE``)."""
    place = (str(store.path), _stamp_text(journal_stamp))
    found = _read_back(store, what, journal_stamp)
    with _LOCK:
        if found is not None:
            _MADE.pop(place, None)
            return found
        found = _MADE.get(place, {}).pop(what, None)
    if found is None:
        made, kept = _work_out(store, journal_stamp, wait=False)
        found = made.pop(what)
        with _LOCK:
            for other in [p for p in _MADE if p[0] == place[0]]:  # (another stamp's of this database: let go)
                del _MADE[other]
            if not kept:
                _MADE[place] = made
    return found


def _work_out(store: Any, journal_stamp: tuple[Any, ...], wait: bool) -> tuple[dict[str, Any], bool]:
    """Every part of the journal as a whole, worked out now and kept in the database under ``journal_stamp`` (read
    before the journal is: a change meanwhile is never kept under the stamp it came after), and whether it was
    kept."""
    names, by_supplier = _names_read(store)
    offices, book = _remarks_read(store, by_supplier)
    made = {NAMES: names, OFFICES: offices, LATEST: store.journal_last_date(), BOOK: book}
    stamp = _stamp_text(journal_stamp)
    try:
        kept = store.keep_learned({what: (stamp, _packed(_FORMS[what][0](value))) for what, value in made.items()},
                                  wait)  # fmt: skip
    except sqlite3.Error:
        kept = False
    return made, kept


def learn(store: Any) -> bool:
    """Work out what the supplier prior reads of the journal as a whole and keep it in the database, when what is
    kept is not of the journal as it is now: after the past coding is loaded, refreshed or forgotten, so the first
    invoice after it opens as the next ones do. True when it was worked out now."""
    journal_stamp = store.prior_stamp("")[:3]
    stamp = _stamp_text(journal_stamp)
    kept = store.learned_stamps()
    if not journal_stamp[0] or all(kept.get(what) == stamp for what in _FORMS):
        return False
    _work_out(store, journal_stamp, wait=True)
    return True


@dataclass(frozen=True)
class BookCandidate:
    """A GL code ``from_book`` offers, the business units to offer it on (the likeliest first) and why."""

    code: str
    units: tuple[str, ...]
    score: float
    reasons: list[str]


def from_book(book: Book, line_text: str, vendor_name: str, reference: ReferenceData) -> list[BookCandidate]:
    """The GL codes the journal as a whole has for a line of a supplier it does not have, the likeliest first,
    ``BOOK_OFFERED`` at most: by how alike the line is to a remark AP wrote for other suppliers' lines (``W_REMARK``
    times the likeness, of ``BOOK_ALIKE`` at least) and to the code's name (``W_NAME``), and by the codes of the
    suppliers whose names have a word of the vendor's ("Courier", "Janitorial": ``W_VENDOR`` times the code's share
    of their lines, as far as they sell one kind of thing; a word more than ``NAMED_MOST`` suppliers' names have says
    nothing); ``BOOK_LEAST`` at least. Its business units: those the code's lines went to, the most lines first
    (``complete_pair`` offers the first that may be posted to, as a guess when there are several). Only a code of
    the GL account list a line may be offered (``ReferenceData.line_accounts``)."""
    line = keys(line_text)
    remarked: dict[str, tuple[float, int, int]] = {}  # code -> (likeness, lines, the entry most alike)
    for i, sim in book.index.similar(line, BOOK_ALIKE) if line else ():
        code = book.index.accounts[i]
        if (sim, book.lines[i]) > remarked.get(code, (0.0, 0, -1))[:2]:
            remarked[code] = (sim, book.lines[i], i)
    by_name: dict[str, tuple[float, str, int, int]] = {}  # code -> (share, the word, suppliers on it, of)
    for word in sorted(keys(vendor_key(vendor_name))):
        matched = [w for w in book.by_letter.get(word[0], ()) if word_match(word, w) >= PREFIX]
        if any(w in book.crowded for w in matched):  # (more suppliers than NAMED_MOST)
            continue
        suppliers = [shares for w in matched for shares in book.named[w]]
        if not suppliers or len(suppliers) > NAMED_MOST:
            continue
        # As far as those suppliers sell one kind of thing: of n, k whose lines went most to one object, (k - 1) / n
        # ("Courier": 5 of 5 on postage and courier, 0.8; a place's name two unlike suppliers share, 0; one, 0).
        kinds = Counter(_object_most(shares) for shares in suppliers)
        agree = (kinds.most_common(1)[0][1] - 1) / len(suppliers)
        codes: Counter[str] = Counter()
        for shares in suppliers:
            codes.update(shares)
        for code, total in codes.items():
            share = agree * total / len(suppliers)
            if share > by_name.get(code, (0.0,))[0]:
                by_name[code] = (share, word, sum(1 for s in suppliers if code in s), len(suppliers))
    valid = frozenset(reference.line_accounts())
    scored = []
    for code in sorted({*remarked, *by_name} & valid):
        sim, _, i = remarked.get(code, (0.0, 0, -1))
        share, word, have, of = by_name.get(code, (0.0, "", 0, 0))
        reasons = []
        if i >= 0:
            lines, others = book.lines[i], book.suppliers[i]
            reasons.append(f"AP wrote “{book.examples[i]}” for {lines} line{'s' * (lines != 1)} of {others} other "
                           f"supplier{'s' * (others != 1)} in JD Edwards")  # fmt: skip
        if share:
            reasons.append(f"{have} of the {of} suppliers named “{word}” had lines on it in JD Edwards")
        name = similarity(line, name_words(reference, "", code)) if line else 0.0
        score = W_REMARK * sim + W_NAME * name + W_VENDOR * share
        if score >= BOOK_LEAST:
            scored.append(BookCandidate(code, book.units(code), score, reasons))
    scored.sort(key=lambda c: -c.score)
    return scored[:BOOK_OFFERED]


def _object_most(shares: Mapping[str, float]) -> str:
    """The object account a supplier's lines went to most, of its {GL code: share}."""
    objects: Counter[str] = Counter()
    for code, share in shares.items():
        objects[split_code(code)[0]] += share
    return objects.most_common(1)[0][0]


def _shared(line: frozenset[str], words: frozenset[str]) -> list[str]:
    return sorted(line & words)


def _why(prior: Prior, use: AccountUse, line: frozenset[str], remark: float, own: float, name: float,
         name_keys: frozenset[str]) -> list[str]:  # fmt: skip
    """Why this account is offered, in plain words with the counts: its share of the supplier's lines, then the
    words of the line that go with it."""
    said = [f"{use.lines} of this supplier's {prior.total_said()}{prior.weighed}"]
    best: tuple[float, int, int, str] | None = None
    for word in sorted(line):  # (of two words that say as much, the first in the alphabet: the same every time)
        counts = prior.word_lines.get(word)
        if counts and counts.get(use.account):
            n, of = counts[use.account], sum(counts.values())
            if best is None or (n / of, n) > best[:2]:
                best = (n / of, n, of, word)
    if best is not None and max(remark, own) >= SAID_ALIKE:
        said.append(f"{best[1]} of its {best[2]} “{best[3]}” lines")
    shared = _shared(line, name_keys)
    if shared and name >= SAID_ALIKE:
        said.append(("the word " if len(shared) == 1 else "the words ") + ", ".join(f"“{w}”" for w in shared[:3])
                    + " in the account's name")  # fmt: skip
    return said


def alike(prior: Prior, use: AccountUse, line_text: str, reference: ReferenceData) -> float:
    """How alike a line is to what is known of one of the supplier's accounts: the most of its likeness to a remark
    AP wrote for it, to a line AP approved to it here and to the account's name (the three ``rank`` scores)."""
    line = keys(line_text)
    if not line:
        return 0.0
    return max([*(similarity(line, k, prior.word_weight) for k in use.remark_keys),
                *(similarity(line, k) for k in use.line_keys),
                similarity(line, name_words(reference, use.business_unit, use.code))])  # fmt: skip


def rank(prior: Prior, line_text: str, reference: ReferenceData) -> list[Candidate]:
    """The supplier's accounts for one invoice line, the likeliest first: each scored by the log of its share plus
    ``W_REMARK`` times how alike the line is to a remark AP wrote for it, ``W_LINE`` times how alike it is to a line
    AP approved to it here, and ``W_NAME`` times how alike it is to the account's name (``line_match.similarity``; a
    word the supplier's remarks use for several accounts counts for less). Among equals, the account used more, then
    the one used last. Nothing is checked against the chart here (``suggest.candidates`` does)."""
    line = keys(line_text)
    scored = []
    for use in prior.accounts:
        name_keys = name_words(reference, use.business_unit, use.code)
        remark = max((similarity(line, k, prior.word_weight) for k in use.remark_keys), default=0.0) if line else 0.0
        own = max((similarity(line, k) for k in use.line_keys), default=0.0) if line else 0.0
        name = similarity(line, name_keys) if line else 0.0
        score = math.log(use.share) + W_REMARK * remark + W_NAME * name + W_LINE * own
        scored.append((score, use, _why(prior, use, line, remark, own, name, name_keys)))
    scored.sort(key=lambda found: (found[0], found[1].weight, found[1].last_date), reverse=True)
    return [
        Candidate(account=use.account, business_unit=use.business_unit, code=use.code, score=score,
                  reason="; ".join(why), source="supplier", lines=use.lines, of=prior.lines, share=use.share,
                  example=use.remarks[0].example if use.remarks else "", reasons=why, recent=prior.recent)
        for score, use, why in scored
    ]  # fmt: skip
