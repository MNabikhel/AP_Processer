# ruff: noqa: E501  (label and pattern tables read best one per line)
"""Find where a value read by another reader (the AI, Document Intelligence) is printed.

The AI and Document Intelligence say *what* a field is; the page says *where*. A value that can be
found on the page is evidence that it was read, not invented, and its box is what the reviewer sees
highlighted. When a value is printed several times, the copy next to a label for that field wins.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import NamedTuple

from .line_memory import fold
from .normalize import (
    find_amounts,
    find_gst_numbers,
    find_pst_numbers,
    find_qst_numbers,
    norm_gst,
    norm_id,
    norm_name,
    norm_pst,
    norm_qst,
    parse_dates,
    terms_key,
)
from .reader import _TERMS, _label_hits, _span_words, plain
from .reader.labels import DISTRACTORS, _hits_at
from .reader.values import _DIGIT_LOOKALIKES
from .types import AMOUNT_FIELDS, DATE_FIELDS, DocLayout, Line, Reading, union_all


def _near_label(layout: DocLayout, field: str, line: Line) -> float:
    """1.0 when the line itself carries a label for ``field``, 0.6 when a line just left or above does."""
    if any(h.field == field for h in _label_hits(line)):
        return 1.0
    for other in _left_or_above(layout, line):
        if any(h.field == field for h in _label_hits(other)):
            return 0.6
    return 0.0


def _left_or_above(layout: DocLayout, line: Line) -> Iterator[Line]:
    """The lines of ``line``'s page just left of it on its row, or just above it (a grid's header)."""
    for other in layout.pages[line.box.page - 1].lines if 0 < line.box.page <= len(layout.pages) else []:
        if other is line:
            continue
        same_row = (
            abs(other.box.cy - line.box.cy) < 0.6 * max(line.box.height, 0.008) and other.box.x1 <= line.box.x0 + 0.01
        )
        just_above = (
            0 < line.box.y0 - other.box.y1 < 3 * max(line.box.height, 0.008) and abs(other.box.x0 - line.box.x0) < 0.06
        )
        if same_row or just_above:
            yield other


OWN_LABEL, OTHER_LABEL, NO_LABEL = "own", "other", ""  # the label beside a copy of a value (``labels_beside``)

# The labels a field's value never follows (``DISTRACTORS``: "Sales order", "Account #"), found where a word starts.
_OTHER_LABELS = {f: [re.compile(rf"(?<![a-z])(?:{rx})") for rx in pats] for f, pats in DISTRACTORS.items()}
# "Order No 61402", "PO No 61402": an order's label ending with its number word, which the bare "order" or "po" ends
# before (B-3764, B-3768).
_OTHER_LABELS["invoice_number"].append(
    re.compile(r"(?<![a-z])(?:(?:order|p(?:\.|\s?/\s?)?o\.?)\s*(?:no|n°|nº|number))")
)


class Beside(NamedTuple):
    """One copy of a value printed on the page: the label beside or above it (``kind``: ``OWN_LABEL``, the field's
    own; ``OTHER_LABEL``, one its value never follows, named in ``label`` as read; ``NO_LABEL``) and its text."""

    kind: str
    label: str
    raw: str


def labels_beside(layout: DocLayout, field: str, value: object) -> list[Beside]:
    """Each copy of ``value`` printed on the page with the label beside or above it, read as ``locate`` finds it:
    ``field``'s own label (on its line, or a line just left or above), else one of the labels its value never
    follows (``DISTRACTORS``: right before it on its line, ending a line just left of it, or the header just above it:
    ``_other_label_left_or_above``), else none. An empty list: the value is printed nowhere."""
    if value is None or value == "":
        return []
    out: list[Beside] = []
    pats = _OTHER_LABELS.get(field, [])
    for line in layout.lines():
        printed = _spans(line, field, value)
        if printed is None:
            return []
        taken: list[tuple[int, int]] = []
        for a, b in sorted(printed[0], key=lambda span: span[1] - span[0]):  # one copy once ("#: 4471", "4471")
            if any(a < y and x < b for x, y in taken) or not union_all([w.box for w in _span_words(line, a, b)]):
                continue
            taken.append((a, b))
            # The label OCR glued in front of the copy is the one before it ("Account#5520317", B-3764).
            at = _glued_start(line.text, a, b, norm_id(str(value))) if field == "invoice_number" else a
            # A label right before the copy on its own line is its label; only a copy with none there takes one from
            # its line or the lines just left or above ("P.O. Number: 4471" over "Sales Order: SO-12", B-3679). One
            # its value never follows comes first ("Service Date: 2026-05-11" is no "Date:"), then the field's own,
            # then one before a period's first date ("Period: 2026-05-01 - 2026-05-31").
            other = _label_ending(line.text[:at], pats)
            own = not other and _own_label_just_before(line, field, at)
            if own or _own_label_joined_before(line, field, at, pats):
                out.append(Beside(OWN_LABEL, "", line.text[a:b]))
                continue
            other = other or _label_ending(line.text[:at], pats, field in DATE_FIELDS)
            if not other and not _another_label_just_before(line, field, at) and _near_label(layout, field, line):
                out.append(Beside(OWN_LABEL, "", line.text[a:b]))
                continue
            other = other or _other_label_left_or_above(layout, line, a, b, pats)
            out.append(Beside(OTHER_LABEL if other else NO_LABEL, other, line.text[a:b]))
    return out


_SEPARATORS = r"[\s:#.\-–—=|]*"


def _other_label_left_or_above(layout: DocLayout, line: Line, a: int, b: int, pats: list[re.Pattern[str]]) -> str:
    """One of the labels ``pats`` (``DISTRACTORS``) ending a line just left of characters [a, b) of ``line`` on its
    row, else starting the header just above them where the copy starts, with no value after it there ("ACCOUNT
    NUMBER" over its number in a grid); as printed, "" when none. A header over a value of its own ("Date: 2026-07-03")
    is not the copy's."""
    copy = union_all([w.box for w in _span_words(line, a, b)])
    for other in _left_or_above(layout, line) if pats and copy else ():
        found = ""
        if abs(other.box.cy - line.box.cy) < 0.6 * max(line.box.height, 0.008):
            found = _label_ending(other.text, pats)
        else:
            pos = 0
            for word in other.words:
                if word.box.x1 > copy.x0:
                    found = _label_starting(other.text[pos:], pats)
                    break
                pos += len(word.text) + 1
        if found:
            return found
    return ""


def _as_printed(text: str, plain_text: str, a: int, b: int) -> str:
    """Characters [a, b) of ``plain(text)`` as ``text`` prints them, their separators off."""
    return (text if len(text) == len(plain_text) else plain_text)[a:b].strip(" :|=-–—")


# A period's first date and the word or dash to its last ("Period: 2026-05-01 - 2026-05-31", "May 1 to May 31").
_RANGE_START = r"(?:[a-z0-9/.,' -]*\d[a-z0-9/.,' -]*?(?:[-–—]|\bto\b|\bau\b|\bthrough\b|\bthru\b|\buntil\b)\s*)?"


def _label_ending(text: str, pats: list[re.Pattern[str]], dates: bool = False) -> str:
    """One of ``pats``'s labels ending ``text`` (but for separators; ``dates``: and a period's first date), as printed;
    "" when none."""
    p = plain(text)
    tail = _SEPARATORS + (_RANGE_START if dates else "") + "$"
    m = next((m for rx in pats if (m := re.search(rf"(?P<label>{rx.pattern}){tail}", p))), None)
    return _as_printed(text, p, *m.span("label")) if m else ""


def _label_starting(text: str, pats: list[re.Pattern[str]]) -> str:
    """One of ``pats``'s labels starting ``text``, followed by nothing on it or by another label (a grid's header, not
    "Date: 2026-07-03"), as printed; "" when none."""
    p = plain(text)
    m = next((m for rx in pats if (m := rx.match(p)) and re.match(rf"{_SEPARATORS}(?:$|[a-z])", p[m.end() :])), None)
    return _as_printed(text, p, *m.span()) if m else ""


def _own_label_just_before(line: Line, field: str, a: int) -> bool:
    """Whether a label of ``field`` is printed right before character ``a`` of ``line``, wherever a word starts: inside a
    line set one space apart ("Ship Via: Truck PO: 4471", "Job/PO: 4471"), where the rule reader finds no label
    (B-3679)."""
    before = plain(line.text[:a])
    starts = [0] + [m.end() for m in re.finditer(r"[\s/]+", before)]
    return any(
        h.field == field and re.fullmatch(r"[\s:#.\-–—=|]*", before[h.end :]) for h in _hits_at(line, before, starts)
    )


def _own_label_joined_before(line: Line, field: str, a: int, pats: list[re.Pattern[str]]) -> bool:
    """Whether the label right before character ``a`` of ``line`` joins the invoice number's own label with a slash to
    one its value never follows ("Invoice/Account No: 66410"): a label that names the invoice too (B-3739). The
    invoice number's only: a PO number after "PO/Sales Order" stays a sales order's (B-3679)."""
    if field != "invoice_number":
        return False
    before = plain(line.text[:a])
    m = next((m for rx in pats if (m := re.search(rf"(?:{rx.pattern}){_SEPARATORS}$", before))), None)
    joined = re.search(r"\s*/\s*$", before[: m.start()]) if m else None
    if joined is None:
        return False
    head = before[: joined.start()]
    starts = [0] + [m.end() for m in re.finditer(r"[\s/]+", head)]
    return any(h.field == field and re.fullmatch(r"[\s.#]*", head[h.end :]) for h in _hits_at(line, head, starts))


# A label that ends right before a value: words, then a colon ("Ref/Order:", "Ship Via:").
_SOME_LABEL = re.compile(r"(?<![a-z0-9])[a-z][a-z0-9 ./#&'-]{0,30}:\s*$")


def _another_label_just_before(line: Line, field: str, a: int) -> bool:
    """Whether a label other than ``field``'s own is printed right before character ``a`` of ``line``: one its value
    never follows (``DISTRACTORS``), or any words and a colon (B-3679)."""
    before = plain(line.text[:a])
    sep = r"[\s:#.\-–—=|]*$"
    return bool(_SOME_LABEL.search(before)) or any(
        re.search(rf"(?:{rx.pattern}){sep}", before) for rx in _OTHER_LABELS.get(field, [])
    )


def locate(layout: DocLayout, field: str, value: object) -> list[Reading]:
    """Every place ``value`` is printed, best first (a copy next to the field's label wins)."""
    if value is None or value == "":
        return []
    found: list[Reading] = []
    for line in layout.lines():
        text = line.text
        printed = _spans(line, field, value)
        if printed is None:
            return []
        spans, ambiguous = printed
        for a, b in spans:
            words = _span_words(line, a, b)
            box = union_all([w.box for w in words])
            if box is None:
                continue
            near = _near_label(layout, field, line)
            conf = min((w.conf for w in words), default=1.0)
            score = (0.55 + 0.4 * near) * conf
            # Found where the date is printed both ways: the page does not say which the value is.
            method = "located-ambiguous" if (a, b) in ambiguous else "located"
            found.append(Reading(field, value, text[a:b], [box], score, method))
    found.sort(key=lambda r: -r.score)
    return found


def _spans(line: Line, field: str, value: object) -> tuple[list[tuple[int, int]], set[tuple[int, int]]] | None:
    """Where ``value`` is printed on ``line`` (character spans of its text), and which of them are dates printed so
    that they read both ways (03/04/2026); None for an amount that is no number."""
    text = line.text
    spans: list[tuple[int, int]] = []
    ambiguous: set[tuple[int, int]] = set()
    if field in AMOUNT_FIELDS:
        try:
            target = round(float(value), 2)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        spans = [
            (a, b)
            for v, a, b in find_amounts(text)
            if abs(round(v, 2) - target) <= 0.005 or abs(abs(v) - abs(target)) <= 0.005 and target != 0
        ]
    elif field in DATE_FIELDS:
        printed = parse_dates(text)
        ambiguous = {(a, b) for _, a, b, amb in printed if amb}
        spans = [(a, b) for d, a, b, _ in printed if d.isoformat() == str(value)]
        spans += [
            (a, b)
            for d, a, b, amb in parse_dates(text, prefer_day_first=True)
            if amb is False and d.isoformat() == str(value) and (a, b) not in spans
        ]
        spans += [
            (a, b)
            for d, a, b, amb in parse_dates(text, prefer_day_first=False)
            if d.isoformat() == str(value) and (a, b) not in spans
        ]
    elif field == "gst_hst_registration_number":
        target_s = norm_gst(str(value))
        spans = [(a, b) for v, a, b, _ in find_gst_numbers(text) if v == target_s or v[:9] == target_s[:9]]
    elif field == "qst_registration_number":
        target_s = norm_qst(str(value))
        spans = [(a, b) for v, a, b in find_qst_numbers(text) if v == target_s]
    elif field == "pst_registration_number":
        target_s = norm_pst(str(value))
        spans = [(a, b) for v, a, b in find_pst_numbers(text) if norm_pst(v) == target_s]
    elif field in ("invoice_number", "po_number"):
        spans = _id_spans(line, norm_id(str(value)))
    elif field == "vendor_name":
        target_n = norm_name(str(value))
        if target_n and (target_n == norm_name(text) or (len(target_n) > 6 and target_n in norm_name(text))):
            spans = [(0, len(text))]
    elif field == "currency":  # the code as a word ("CAD", "CAD1,050.00"), not inside one ("Cascade")
        code = re.escape(str(value).strip())
        spans = [m.span() for m in re.finditer(rf"(?<![A-Za-z]){code}(?![A-Za-z])", text, re.I)] if code else []
    elif field == "payment_terms":  # the same terms however printed ("Net30 days" for "Net 30")
        want = terms_key(str(value))
        spans = [
            m.span() for rx, fmt in _TERMS for m in rx.finditer(text) if terms_key(fmt.format(*m.groups())) == want
        ][:1]
    else:
        p, t = plain(text), plain(str(value))
        i = p.find(t)
        if t and i >= 0:
            spans = [(i, i + len(t))]
    return spans, ambiguous


def ocr_copy(layout: DocLayout, value: object) -> str:
    """An identifier ``value`` as a line OCR read prints it, when they differ only by the characters OCR reads for one
    another (O and 0; l, I and 1; S, 5 and 3; B and 8: the reader's ``_DIGIT_LOOKALIKES``, then ``line_memory.fold``):
    "72O18" for 72018. "" when none, and on a page with its own text, whose characters are as printed."""
    want = _lookalike(str(value))
    if len(want) < 4 or not any(ch.isdigit() for ch in str(value)):
        return ""
    for line in layout.lines():
        if all(w.source != "text" for w in line.words):
            for a, b in _id_spans(line, want, _lookalike):
                copy = line.text[_glued_start(line.text, a, b, want, _lookalike) : b]  # not the label glued before it
                if any(ch.isdigit() for ch in copy) and not _another_digit(copy, str(value)):
                    return copy
    return ""


def _glued_start(text: str, a: int, b: int, target: str, norm: Callable[[str], str] = norm_id) -> int:
    """Where the copy ``target`` (normalized by ``norm``) starts in characters [a, b) of ``text``: after the label OCR
    glued in front of it in one word ("Account#5520317"), else ``a``."""
    if norm(text[a:b]) != target:
        for at in range(a, b):
            if text[at].isalnum() and norm(text[at:b]) == target:
                return at
    return a


def _another_digit(printed: str, value: str) -> bool:
    """Whether ``printed`` has another digit where ``value`` has one ("81053" for 81035: 3 and 5 are both lookalikes
    of S, but OCR reads a letter for a digit, not one digit for another)."""
    p, v = norm_id(printed), norm_id(value)
    p = p[-len(v) :] if len(p) > len(v) else p  # the label glued before it ("InvoiceNo:72O26")
    return len(p) == len(v) and any(c != d and c.isdigit() and d.isdigit() for c, d in zip(p, v, strict=True))


def _lookalike(text: str) -> str:
    return fold(text.translate(_DIGIT_LOOKALIKES))


def _id_spans(line: Line, target: str, norm: Callable[[str], str] = norm_id) -> list[tuple[int, int]]:
    """Character spans of runs of 1-3 words whose normalized text (``norm``) equals ``target``."""
    if not target:
        return []
    spans = []
    starts, pos = [], 0
    for w in line.words:
        starts.append((pos, pos + len(w.text)))
        pos += len(w.text) + 1
    for i in range(len(line.words)):
        joined = ""
        for j in range(i, min(i + 3, len(line.words))):
            joined += norm(line.words[j].text)
            if joined == target:
                spans.append((starts[i][0], starts[j][1]))
                break
            if not target.startswith(joined):
                # the label may be glued to the value ("InvoiceNo:NW-0912"): look for a suffix match
                if j == i and norm(line.words[i].text).endswith(target) and len(target) >= 4:
                    spans.append((starts[i][0], starts[i][1]))
                break
    return spans
