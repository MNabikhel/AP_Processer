# ruff: noqa: E501  (heading patterns read best one per line)
"""A schedule of values: the table of a subcontractor's progress claim, or of a consultant's fees by phase. Each row
prints its contract amount, what was billed before, this period, to date and what is left, under headings of their
own, in any order; only this period's column is what the invoice bills ("Description | Contract value | % complete |
Previously billed | This period | Balance").

``schedule_lines`` reads the rows billing something this period, each at that column's amount, and only when the
document proves they are all of them: they add up to an amount printed outside the table (the claim's subtotal), or,
when the document prints no such amount (an application worked out to date), to the table's own total. A division's or a
page's total proves only its rows. Else [] (the table is read as any other).

It uses ``_common``, ``progress`` and ``values`` only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..normalize import looks_like_money
from ..types import Box, DocLayout, Line, LineReading, PageLayout, Word, union_all
from ._common import plain
from .progress import to_date_totals
from .values import _amounts_in, _span_words

# A column's heading (plain text, its lines joined), by what it holds. "this": this billing's own.
_THIS = r"(?:this|current)\s*(?:period|claim|billing|invoice|application|draw|month|estimate|certificate|progress|fee|amount|work)?"
_HEADS = {
    "this": re.compile(rf"^(?:(?:total|gross|amount|value|work|billed|billing|billings|claimed|completed|earned|invoiced|due|fee|fees)\s*)*{_THIS}(?:\s*(?:billing|billed|amount|claim|fee|fees|work|\(?\$\)?))?$"),
    "previous": re.compile(r"^(?:less\s*)?(?:(?:amount|work|total|value|billed|completed)\s*)*(?:previous(?:ly)?|prior)\b.*$|^billed\s*to\s*date\s*prior$|^from\s*previous\b.*$"),
    "to_date": re.compile(r"^(?:.*\bto\s*date|(?:total\s*)?(?:completed|earned)(?:\s*(?:and|&)\s*stored)?|(?:total\s*)?(?:amount|value|fee|fees)\s*earned)(?:\s*\(?\$\)?)?$"),
    "percent": re.compile(r"^(?:.*%.*|percent.*|pct.*)$"),
    "contract": re.compile(r"^(?:.*\b(?:contract|scheduled|budget|quoted?|agreed)\b.*|(?:total\s*)?fees?|value|amount|price)$"),
    "balance": re.compile(r"^(?:balance|remaining|left)\b.*$|^.*\bremaining$"),
    "retainage": re.compile(r"^.*(?:holdback|retainage|retention).*$"),
    "stored": re.compile(r"^.*(?:stored|materials).*$"),
    "description": re.compile(r"^(?:.*\bdescription\b.*|(?:work\s*)?items?|phase|task|activity|service|trade|scope(?:\s*of\s*work)?|division)$"),
}  # fmt: skip
_ORDER = ("description", "percent", "retainage", "this", "previous", "to_date", "balance", "stored", "contract")
_TOTAL = re.compile(r"^\W*(?:(?:grand|sub|page)\s*-?\s*)?totals?\b|^\W*totaux\b")  # the table's own total row
_NOTHING = re.compile(r"^[\s$]*(?:-+|–|—|nil|n/?a)?[\s$]*$")
_ROW = 0.006  # words this close down the page are on one row (as the line table's)


@dataclass
class _Column:
    name: str
    box: Box


@dataclass
class _Row:
    words: list[Word]
    box: Box
    amounts: dict[str, float] = field(default_factory=dict)
    description: str = ""


@dataclass
class _Schedule:
    rows: list[_Row]
    totals: list[float]  # this period's amount on each total row of the table (a division's, the page's, its own)
    outside: set[float]  # the amounts printed on the page outside the table


def _heading(text: str) -> str:
    text = " ".join(plain(text).split()).strip(" :")
    return next((name for name in _ORDER if _HEADS[name].match(text)), "")


def _rows(page: PageLayout) -> list[list[Line]]:
    """The page's lines by row, top to bottom."""
    out: list[list[Line]] = []
    for line in sorted(page.lines, key=lambda ln: ln.box.cy):
        if out and abs(line.box.cy - out[-1][0].box.cy) < _ROW:
            out[-1].append(line)
        else:
            out.append([line])
    return out


def _columns(rows: list[list[Line]], by_word: bool) -> list[_Column]:
    """The columns headed by these rows' words: a heading is the lines one over the other, or (``by_word``: headings
    set so close that they read as one line) the words one over the other or a space apart."""
    groups: list[list[Word]] = []
    pieces = [[w] if by_word else ln.words for row in rows for ln in row for w in (ln.words if by_word else [ln])]
    for piece in sorted(pieces, key=lambda ws: ws[0].box.x0):
        beside = [g for g in groups if any(_together(a.box, b.box) for a in piece for b in g)]
        groups = [g for g in groups if all(g is not b for b in beside)]
        groups.append([*piece, *(w for g in beside for w in g)])
    out = []
    for group in groups:
        box = union_all([w.box for w in group])
        words = sorted(group, key=lambda w: (round(w.box.cy / _ROW), w.box.x0))
        if box is not None:
            out.append(_Column(_heading(" ".join(w.text for w in words)), box))
    return sorted(out, key=lambda c: c.box.x0)


def _together(a: Box, b: Box) -> bool:
    if abs(a.cy - b.cy) < _ROW:
        return max(a.x0, b.x0) - min(a.x1, b.x1) < 0.5 * max(a.height, b.height)
    return min(a.x1, b.x1) - max(a.x0, b.x0) > 0


def _money_row(row: list[Line]) -> bool:
    return any(looks_like_money(ln.text[a:b]) or "," in ln.text[a:b]
               for ln in row for _v, a, b in _amounts_in(ln.text))  # fmt: skip


def _headed(rows: list[list[Line]]) -> tuple[int, list[_Column]] | None:
    """(the first row under the schedule's headings, its columns), or None when no row has such headings: this
    period's, one only, beside the contract's, the work before or the work to date."""
    for at, row in enumerate(rows):
        if not any(re.search(r"\b(?:this|current)\b", plain(ln.text)) for ln in row):
            continue
        for above, below in ((0, 0), (1, 0), (0, 1), (1, 1), (2, 0), (0, 2)):
            band = rows[max(at - above, 0) : at + below + 1]
            if any(_money_row(r) for r in band):
                continue
            for by_word in (False, True):
                columns = _columns(band, by_word)
                names = [c.name for c in columns]
                others = {"previous", "to_date", "contract"} & set(names)
                once = all(names.count(name) == 1 for name in ("this", *others))
                if others and once and "" not in names[1:]:
                    return at + below + 1, columns
    return None


def _read(row: list[Line], columns: list[_Column]) -> _Row | None:
    """A row's amounts by column, each under the heading nearest it, and the words left of them; None when two amounts
    are under one heading."""
    box = union_all([ln.box for ln in row])
    if box is None:
        return None
    figures = [c for c in columns if c.name not in ("description", "")]
    out = _Row([w for ln in row for w in ln.words], box)
    taken: set[int] = set()
    left = min(c.box.x0 for c in figures) - 0.02
    first = 1.0
    for line in row:
        for value, a, b in _amounts_in(line.text):
            words = _span_words(line, a, b)
            at = union_all([w.box for w in words])
            if at is None or at.x1 < left:
                continue
            near = min(figures, key=lambda c: min(abs(c.box.x1 - at.x1), abs(c.box.cx - at.cx), abs(c.box.x0 - at.x0)))
            printed_percent = "%" in line.text[a : b + 2]
            if printed_percent != (near.name == "percent") and printed_percent:
                return None
            if near.name in out.amounts:
                return None
            out.amounts[near.name] = value
            taken.update(id(w) for w in words)
            first = min(first, at.x0)
    words = [w for w in sorted(out.words, key=lambda w: (round(w.box.cy / _ROW), w.box.x0))
             if w.box.x1 <= first and w.box.x0 < left and id(w) not in taken]  # fmt: skip
    if len(columns) > 1 and columns[1].name == "description":  # an item's number has a column of its own
        words = [w for w in words if w.box.x1 > columns[1].box.x0 - 0.01]
    while words and _NOTHING.match(words[-1].text):  # (a cell printing "-" for nothing)
        words.pop()
    out.description = " ".join(w.text for w in words)
    return out


def _schedule(page: PageLayout) -> _Schedule | None:
    """The schedule of values on a page, or None."""
    rows = _rows(page)
    headed = _headed(rows)
    if headed is None:
        return None
    start, columns = headed
    read: list[_Row] = []
    totals: list[float] = []
    end = len(rows)
    for at, lines in enumerate(rows[start:], start):
        if not _money_row(lines):
            if read and read[-1].box.y1 + 0.6 * read[-1].box.height > lines[0].box.y0 and len(lines) == 1:
                read[-1].description += f" {lines[0].text}"  # the rest of the description above
                continue
            if any(re.search(r"\d", ln.text) for ln in lines) or not read or _division(rows, at, columns):
                continue
            end = at
            break
        row = _read(lines, columns)
        if row is None:
            end = at
            break
        if _TOTAL.match(plain(row.description or lines[0].text)):
            if len(row.amounts) < 2:
                end = at  # one amount alone: the claim's own totals start here
                break
            totals.append(row.amounts.get("this", 0.0))
            continue
        if len(row.amounts) == 1 and "contract" not in row.amounts:
            end = at  # one amount on its own: the claim's totals
            break
        read.append(row)
    if all(re.match(rf"{n}[.)]?\s+\S", r.description) for n, r in enumerate(read, 1)):  # an item's number
        for r in read:
            r.description = r.description.split(None, 1)[1]
    outside = {round(abs(v), 2) for r in rows[:start] + rows[end:] for ln in r for v, a, b in _amounts_in(ln.text)}
    return _Schedule(read, totals, outside) if read else None


def _division(rows: list[list[Line]], at: int, columns: list[_Column]) -> bool:
    """The row at ``at`` is a division's title inside the table: the next one is a row of it."""
    row = _read(rows[at + 1], columns) if len(rows[at]) == 1 and at + 1 < len(rows) else None
    return row is not None and len(row.amounts) >= 2


def _billed(found: list[_Schedule]) -> float:
    return round(sum(r.amounts.get("this", 0.0) for s in found for r in s.rows), 2)


def schedule_lines(layout: DocLayout) -> list[LineReading]:
    """This period's lines of the document's schedule of values, [] when nothing proves it. One going on over several
    pages is read whole; of two (another application behind this one), the first, when its sum is printed."""
    found: list[_Schedule] = []
    outside: set[float] = set()
    for page in layout.pages:
        schedule = _schedule(page)
        if schedule is not None:
            found.append(schedule)
            outside |= schedule.outside
        else:
            outside |= {round(abs(v), 2) for ln in page.lines for v, _a, _b in _amounts_in(ln.text)}
    if not found:
        return []
    proven = next((found[:n] for n in range(len(found), 0, -1) if round(abs(_billed(found[:n])), 2) in outside), None)
    if proven is None and found[-1].totals and abs(found[-1].totals[-1] - _billed(found)) < 0.011:
        proven = found if to_date_totals(layout) else None
    if proven is None or not _billed(proven):
        return []
    return [LineReading(r.description, None, None, round(r.amounts["this"], 2), [r.box], 0.8)
            for s in proven for r in s.rows if r.amounts.get("this")]  # fmt: skip
