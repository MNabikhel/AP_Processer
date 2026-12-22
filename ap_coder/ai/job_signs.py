"""Which job (business unit) an invoice's page is for, and its account offered first (D-480).

``page_signs(text, layout, reference, order...)`` reads, once an invoice, what the page says of the job: a number or a
name after a label ("Job #: 24-118", "Project No.", "Contract", "Site", "N° de projet"; the value beside the label, or
under it in a row of titles), the project's whole name in the ship-to, the jobs of the lines of the loaded order the
page quotes, and who ordered ("Ordered by: D. Whitlock"). A number is a business unit's with its dashes, spaces and
leading zeros aside, alone or before a cost code ("24118-03200"). A number with no such label is never read as one (a
phone number, a customer number, a work order). ``offer`` then puts the accounts on those business units first among
the ones a line left for a person keeps (``LineItem.candidates``), a job the supplier never worked on too: the
supplier's object.subsidiary there, when it may be posted to.

It only orders and adds to what a person is offered: no line is coded by it, and what the chat model chooses among and
the guess a setting fills (``offline_coder._unit_to_guess``) are worked out without it. Several jobs named are all
offered, each saying so; a job under the supplier's own label ("Our Job No.") is never put first; one only a number
says is never said for certain (``_checked``: a supplier prints its own number as "Job #" too); a closed one is never
offered, and the line says it is closed (``Signs.closed``).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, NamedTuple

from ..capture.types import DocLayout, Line
from ..core import chart
from ..core.reference_data import ReferenceData
from .line_match import keys
from .supplier_prior import UNIT_NUMBER_DIGITS, Candidate, Prior, account_name, unit_words_said, units_named

SIGNS_MOST = 3  # business units named at most: more of them say nothing of which (a list of jobs, a statement)
OWN = ("vendor", "supplier")  # the sources of a supplier's own accounts
CODES_ON_A_JOB = 2  # accounts offered on a job the supplier's lines never went to
OWN_NUMBER = "check it is not the supplier's own number"  # what is said of a job only a number says
SHORTEST = 3  # digits of a number after "Job" or "Project"; after another label ``UNIT_NUMBER_DIGITS``

_OURS = r"jobs?|projects?|proj\.|projet|chantier|business\s+unit"  # (the words for a job; a shorter number is enough)
_ELSE = r"contract|contrat|job\s*site|work\s*site|site|cost\s+cent(?:er|re)|centre\s+de\s+co[uû]ts?"
_NO = r"(?:numbers?|num[ée]ro|num\b\.?|nos?\b\.?|n[°º]\.?|nbr\b\.?|name|nom|code|id\b|\#)"
_LABEL = re.compile(
    rf"(?i)(?<![\w-])(?:(?P<theirs>our|notre|supplier(?:['’]s)?|vendor(?:['’]s)?|shop|internal)\s+)?(?:{_NO}\s*(?:de\s+la|de|du|d['’])\s*)?"
    rf"(?:(?P<else>{_ELSE})|(?P<job>{_OURS}))(?![\w-])(?P<no>(?:\s*(?:/\s*)?{_NO})*)(?P<sep>\s*[:.#–-]*)\s*"
)
_RUN = re.compile(
    r"\W*((?:[A-Za-z]{1,2}-?)?\d[\dA-Za-z]*(?:(?:\s?[-./]\s?|\s)\d[\dA-Za-z]*)*"
    r"(?:\s?[-/ ]\s?[A-Za-z](?!\w))?)(?![\w,]*\d)"
)  # ("24118-A": a job of its own beside 24118)
_PARTS = 8  # of a number at most: a longer run of digits is no job's number
_OF = re.compile(
    r"(?i)\b(?:du|de(?:\s+la)?|of(?:\s+the)?)\s+$"
)  # "Date du projet", "Adresse du chantier": no number of a job
_LIST = re.compile(r"(?i)\W*\d{5,}\s*(?:[,&/;+]|and\b|et\b)\s*\d{5,}(?![\d.,])")  # "24118, 24131"
_PHONE = re.compile(r"\(?\b\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b")
# A date ("Project 10/24/2025"), an amount of money: never a job's number.
_NO_JOB = re.compile(r"\$|\W*(?:\d{1,2}/\d{1,2}/\d{2,4}|(?:19|20)\d\d-\d\d-\d\d|\d+\.\d\d)\s*$")
_WORDS = re.compile(r"[^\W_]+")
_ABOUT = re.compile(r"(?i)^\W*(?:re|regarding|objet)\s*:\s*")
_ORDERED = re.compile(r"(?i)\b(?:ordered|requested|authori[sz]ed|received|command[ée]|demand[ée])\s+(?:by|par)\b"
                      r"|\b(?:requisitioner|requester|site\s+contact|foreman|superintendent)\b\s*:")  # fmt: skip


class Sign(NamedTuple):
    """A business unit the page names, and how it is said to a person; ``codes``: its accounts on the order;
    ``number``: how many digits said it, 0 when a name or an order says it (too); ``check``: what a person checks
    when only a number says it."""

    unit: str
    said: str
    codes: tuple[str, ...] = ()
    number: int = 0
    check: str = OWN_NUMBER


@dataclass(frozen=True)
class Signs:
    """What an invoice says of its job: the open business units named; those only under the supplier's own label; what
    is said of a closed one; and the lines that say who ordered."""

    named: tuple[Sign, ...] = ()
    unsure: tuple[Sign, ...] = ()
    closed: str = ""
    ordered_by: str = ""


NONE = Signs()


class _Value(NamedTuple):
    label: str  # as printed
    texts: tuple[str, ...]  # what may be its value, the likeliest first
    shortest: int  # digits its number has at least
    theirs: bool  # the supplier's own label
    address: bool  # "Site: 24118 Range Road": words after its number make it a street's


def _key(number: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", number.upper()).lstrip("0")


def _numbers(value: _Value, text: str) -> list[str]:
    """The numbers ``text`` may start with, the longest first: the whole run ("24 118"), then without its last parts
    ("24118-03200": the job before its cost code), a year alone ("2026-77") aside."""
    run = _RUN.match(text)
    if not run or _PHONE.match(text.strip()) or _NO_JOB.match(text) or text[run.end() :].lstrip().startswith("%"):
        return []
    if value.address and text[run.end() :].strip(" .,;"):
        return []
    parts = [p for p in re.split(r"[-./\s]+", run[1]) if p]
    if len(parts) > _PARTS:
        return []
    found = [_key("".join(parts[:n])) for n in range(len(parts), 0, -1)]
    return [k for n, k in enumerate(found) if len(k) >= value.shortest and not (n and re.fullmatch(r"(19|20)\d\d", k))]


def _others(value: _Value, text: str) -> list[str]:
    """Each number of ``UNIT_NUMBER_DIGITS`` digits or more ``text`` has on its own, when it starts with a job's:
    the second job of "24118 / 24131" is named as much as the first."""
    if not _LIST.match(text) and not _numbers(value, text):
        return []
    return [k for part in re.findall(r"\d[\dA-Za-z]*", text) if len(k := _key(part)) >= UNIT_NUMBER_DIGITS]


def _beside_and_under(label: Line, lines: list[Line]) -> tuple[str, ...]:
    """The text right of a label on its row and the one under it, in the order a label is read: with a colon the one
    beside first; without, the title of a column, the one under it."""
    box, tall = label.box, max(label.box.height, 1e-6)
    beside = min((ln for ln in lines if ln.box.x0 >= box.x1 and abs(ln.box.cy - box.cy) < tall / 2),
                 key=lambda ln: ln.box.x0, default=None)  # fmt: skip
    ends = beside.box.x0 if beside is not None else float("inf")
    under = min((ln for ln in lines if box.y1 - tall / 4 <= ln.box.y0 < box.y1 + 2 * tall
                 and ln.box.x0 < min(ends, box.x1 + tall) and ln.box.x1 > box.x0 - tall),
                key=lambda ln: ln.box.y0, default=None)  # fmt: skip
    colon = label.text.rstrip().endswith(":")
    if colon and beside is not None:
        return (beside.text,)
    return tuple(ln.text for ln in (under, beside) if ln is not None)


def _further_down(label: Line, lines: list[Line]) -> list[str]:
    """The numbers under a column's title past the first: a table with a job on each line."""
    box, tall = label.box, max(label.box.height, 1e-6)
    column = sorted((ln for ln in lines if ln.box.y0 >= box.y1 - tall / 4 and ln.box.x0 < box.x1 + tall
                     and ln.box.x1 > box.x0 - tall), key=lambda ln: ln.box.y0)  # fmt: skip
    return [ln.text for ln in column[1:] if ln.text.strip()[:1].isdigit()]


def _values(text: str, layout: DocLayout | None) -> list[_Value]:
    """Each label of the page that says a job, with what may be its value."""
    pages = [page.lines for page in layout.pages] if layout is not None else []
    rows: list[tuple[str, Line | None, list[Line]]] = [(ln.text, ln, lines) for lines in pages for ln in lines]
    rows = rows or [(line, None, []) for line in text.splitlines()]
    out = []
    for printed, line, lines in rows:
        if about := _ABOUT.match(printed):
            out.append(_Value(printed.strip(), (printed[about.end() :],), 99, False, False))
            continue
        found = list(_LABEL.finditer(printed))
        for n, label in enumerate(found):
            after = printed[label.end() : found[n + 1].start() if n + 1 < len(found) else len(printed)].strip()
            marked = bool(label["no"].strip() or re.search("[:#]", label["sep"]))
            if after and not marked and not after[0].isdigit():
                continue  # ("project management", "site visit")
            texts = (after,) if after else _beside_and_under(line, lines) if line is not None and marked else ()
            shown = f"{label[0].strip()} {(texts or ('',))[0]}".strip()
            if not texts:
                continue
            shortest = SHORTEST if label["job"] else UNIT_NUMBER_DIGITS
            value = _Value(shown[:60], texts, 99 if _OF.search(printed[: label.start()]) else shortest,
                           bool(label["theirs"]), bool(label["else"]) and not label["no"].strip())  # fmt: skip
            out.append(value)
            if not after and line is not None and ":" not in label["sep"]:
                out += [value._replace(label=f"{label[0].strip()} {more}"[:60], texts=(more,))
                        for more in _further_down(line, lines)]  # fmt: skip
    return out


def _whole_names(reference: ReferenceData, text: str) -> list[str]:
    """The open business units whose whole name, of two words or more, ``text`` has."""
    line = keys(text)
    return [unit for unit in units_named(reference, text)
            if len(name := keys(reference.pairs.name_of(unit))) > 1 and name <= line]  # fmt: skip


def page_signs(text: str, layout: DocLayout | None, reference: ReferenceData, addressed: str = "",
               order: dict[str, Any] | None = None, po_number: str = "", company: str = "") -> Signs:  # fmt: skip
    """What the page says of its job (``Signs``). ``addressed``: its ship-to and attention lines; ``order``: the
    supplier's loaded order it quotes (``Store.purchase_order``); ``po_number``: the number quoted, when no order
    loaded has it; ``company``: the invoice's, of several (its business units alone)."""
    pairs = reference.pairs
    if pairs is None:
        return NONE
    values = _values(text, layout)
    asked = {number for v in values for t in v.texts for number in (*_numbers(v, t), *_others(v, t))}
    if len(quoted := _key(po_number)) >= UNIT_NUMBER_DIGITS:
        asked.add(quoted)
    within = pairs.units_of(company) if company else frozenset()
    units: dict[str, list[str]] = {}
    shut: dict[str, str] = {}
    if asked:  # (one pass over the business units' numbers, nothing kept)
        for unit in pairs.business_units():
            if (key := _key(unit)) in asked:
                units.setdefault(key, []).append(unit)
        shut = {key: unit for unit in pairs.closed_units() if (key := _key(unit)) in asked
                and (not within or unit in within)}  # fmt: skip
    named: dict[str, Sign] = {}
    unsure: dict[str, Sign] = {}
    closed = ""

    def add(unit: str, said: str, codes: Iterable[str] = (), to: dict[str, Sign] = named, number: int = 0,
            check: str = OWN_NUMBER) -> None:  # fmt: skip
        if within and unit not in within:
            return
        if unit in to and to[unit].number and not number:  # its number, and now its name or an order: both said
            to[unit] = Sign(unit, f"{to[unit].said}; {said}", tuple(dict.fromkeys(codes)))
        to.setdefault(unit, Sign(unit, said, tuple(dict.fromkeys(codes)), number, check))

    for value in values:
        for printed in value.texts:
            others = _others(value, printed)
            number = next((k for k in (*_numbers(value, printed), *others) if k in units or k in shut), "")
            by_name = [] if value.theirs else _whole_names(reference, printed)
            for unit in (u for k in dict.fromkeys((number, *others)) for u in units.get(k, ())):
                add(unit, f"the invoice prints “{value.label}”, the number of the business unit {_name(pairs, unit)}"
                    + (", but that label is usually the supplier's own number" if value.theirs else ""),
                    to=unsure if value.theirs else named, number=0 if unit in by_name else len(number))  # fmt: skip
            if number and number not in units and not value.theirs:
                closed = closed or (f"“{value.label}” is the number of business unit {_called(pairs, shut[number])}, "
                                    "which is closed")  # fmt: skip
            # (the number of one job and the name of another: both named)
            for unit in by_name if not set(by_name) & set(units.get(number, ())) else ():
                add(unit, f"“{value.label}” on the invoice names the business unit {_name(pairs, unit)}")
            if not (number or by_name or value.theirs):
                gone = _closed_named(pairs, printed)
                closed = closed or (f"“{value.label}” is business unit {_called(pairs, gone)}, which is closed"
                                    if gone else "")  # fmt: skip
            if number or by_name:
                break
    for unit in _whole_names(reference, addressed) if addressed else ():
        add(unit, f"the invoice's ship-to or attention names the business unit {_name(pairs, unit)}")
    on_order: dict[str, list[str]] = {}
    for line in (order or {}).get("lines") or []:
        unit = str(line.get("cost_center") or "").strip()
        if unit and pairs.has_business_unit(unit):
            on_order.setdefault(unit, []).append(str(line.get("gl_code") or ""))
    for unit, codes in on_order.items():
        said = f"PO {order['po_number']} is for the business unit {_name(pairs, unit)}"  # type: ignore[index]
        if unit in named:
            named[unit] = Sign(unit, f"{named[unit].said}; {said}", tuple(dict.fromkeys(codes)))
        else:
            add(unit, said, codes)
    for unit in units.get(quoted, ()) if not named else ():
        add(unit, f"the PO number the invoice prints, {po_number.strip()}, is the number of the business unit "
            f"{_name(pairs, unit)}", number=len(quoted), check="check it is not an order's number")  # fmt: skip
    ordered = "\n".join(ln for ln in text.splitlines() if _ORDERED.search(ln))
    if len(named) > SIGNS_MOST:
        named = {}
    return Signs(tuple(named.values()), tuple(s for u, s in unsure.items() if u not in named),
                 closed, ordered)  # fmt: skip


def _called(pairs: Any, unit: str) -> str:
    return f"{unit} {pairs.name_of(unit)}".strip()


def _name(pairs: Any, unit: str) -> str:
    return pairs.name_of(unit) or unit


def _closed_named(pairs: Any, text: str) -> str:
    """The closed business unit whose whole name, of two words or more, ``text`` has; "" for none."""
    said = f" {' '.join(_WORDS.findall(text.casefold()))} "
    if said.count(" ") < 3:
        return ""
    for unit in pairs.closed_units():
        name = " ".join(_WORDS.findall(pairs.name_of(unit).casefold()))
        if " " in name and f" {name} " in said:
            return unit
    return ""


def _on_line(description: str, reference: ReferenceData) -> list[Sign]:
    """The business units a line itself names: by a labelled number, or by a whole name."""
    found = {s.unit: s.number for s in page_signs(description, None, reference).named}
    found |= dict.fromkeys(_whole_names(reference, description), 0)
    return [Sign(unit, f"the line names the business unit {_name(reference.pairs, unit)}", number=digits)
            for unit, digits in found.items()]  # fmt: skip


def offer(kept: list[Candidate], found: list[Candidate], description: str, signs: Signs, reference: ReferenceData,
          prior: Prior | None = None) -> list[Candidate]:  # fmt: skip
    """``kept``, the accounts a line left for a person keeps, with those on the business units its line, else its
    page (``signs``), names first, each saying why. ``found``: every account worked out for the line, whose
    object.subsidiary are offered on a named unit that has none of them. ``kept`` as it is when nothing names one, or
    when none of the line's accounts may be posted to there."""
    if reference.pairs is None:
        return kept
    named = _on_line(description, reference)
    if not named and found and found[0].named.startswith("the line names"):
        return kept  # (the supplier's own unit, told by its name's telling words: ``suggest._named_unit_first``)
    named = named or list(signs.named)
    if not named and signs.ordered_by:
        said = unit_words_said(prior, reference, signs.ordered_by)
        named = [Sign(unit, f"the invoice's “{_one(signs.ordered_by)}” says {', '.join(f'“{w}”' for w in words)}, as "
                      f"AP's remarks for this supplier's lines on {_called(reference.pairs, unit)} alone did")
                 for unit, words in said.items()]  # fmt: skip
    used = {c.business_unit for c in found if c.source in OWN}
    used |= {u.business_unit for u in prior.accounts} if prior else set()  # (``found`` is the first of them alone)
    # A number may be the supplier's own: said, and a short one on a job this supplier never worked on never first.
    fresh = {s.unit for s in named if s.number and s.unit not in used} if len(named) == 1 else set()
    alone = len(named) == 1 and named[0].number > 0
    named = [_checked(named[0], named[0].unit in fresh, reference, prior)] if alone else named
    unsure = [*signs.unsure, *(s for s in named if s.unit in fresh and s.number < UNIT_NUMBER_DIGITS)]
    named = [s for s in named if s not in unsure]
    # the best account of each unit first, so each job named is among the first offered
    ranks = [_on_unit(sign, found, reference) for sign in named]
    first = [on[n] for n in range(max(map(len, ranks), default=0)) for on in ranks if n < len(on)]
    if len(named) > 1:  # (all of them said, one with no account to offer too)
        which = " and ".join(_called(reference.pairs, sign.unit) for sign in named)
        first = [_saying(c, f"the invoice names {len(named)} business units, {which}: check which") for c in first]
    if len(named) > 1 or alone:
        for c in first:
            c.guess = True
    there = {c.account for c in first}
    rest = [c for c in kept if c.account not in there]
    also = [c for sign in unsure for c in _on_unit(sign, found, reference)[:1]]
    for c in also:  # never first: in its place, saying what is printed, or after the others
        place = next((n for n, k in enumerate(rest) if k.account == c.account), None)
        if place is not None:
            rest[place] = c
        elif c.account not in there and (first or rest):
            rest.append(c)
    return [*first, *rest]


def _checked(sign: Sign, fresh: bool, reference: ReferenceData, prior: Prior | None) -> Sign:
    """``sign``, a job only a number says, saying what to check: whether the supplier's lines never went there
    (``fresh``), and the job most of them went to when that is another."""
    lines: Counter[str] = Counter()
    for use in prior.accounts if prior else ():
        if use.business_unit:
            lines[use.business_unit] += use.lines
    usual = max(lines, key=lambda unit: lines[unit], default="")
    never = "no line of this supplier went there before: " if fresh else ""
    where = f" (its lines went most often to {_called(reference.pairs, usual)})" if usual not in ("", sign.unit) else ""
    return sign._replace(said=f"{sign.said}; {never}{sign.check}{where}")


def _one(text: str) -> str:
    return " ".join(text.split())[:60]


def _saying(c: Candidate, said: str) -> Candidate:
    reasons = [said, *c.reasons]
    return replace(c, reasons=reasons, reason="; ".join(reasons))


def _on_unit(sign: Sign, found: list[Candidate], reference: ReferenceData) -> list[Candidate]:
    """The accounts offered on the business unit of ``sign``: the order's own and the supplier's there, else
    its first object.subsidiary on it; only what may be posted to."""
    pairs = reference.pairs
    there = {c.code: c for c in found if c.business_unit == sign.unit}
    codes = [*sign.codes, *(code for code, c in there.items() if c.source in OWN)]
    if not codes:  # (a job new to the supplier: what its lines went to elsewhere, else what the words say)
        own = [c.code for c in found if c.source in OWN]
        codes = list(dict.fromkeys(own or [*there, *(c.code for c in found)]))[:CODES_ON_A_JOB]
    out = []
    for code in dict.fromkeys(codes):
        if not code or not pairs.offered(sign.unit, code):
            continue
        c = there.get(code)
        if c is None:
            usual = next((k for k in found if k.code == code), None)
            why = [] if code in sign.codes or usual is None else [f"{code} as for {usual.account}"]
            c = Candidate(account=chart.join_account(sign.unit, code), business_unit=sign.unit, code=code,
                          source="words", reasons=why, name=account_name(reference, sign.unit, code))  # fmt: skip
        else:  # (its business unit is the invoice's, no guess any more)
            c = replace(c, guess=False, reasons=[r for r in c.reasons if r != c.named
                                                 and not r.startswith("nothing says which business unit")])  # fmt: skip
        out.append(_saying(c, sign.said))
    return out
