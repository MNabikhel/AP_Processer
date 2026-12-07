# ruff: noqa: E501  (label and pattern tables read best one per line)
"""Find where a value read by another reader (the AI, Document Intelligence) is printed.

The AI and Document Intelligence say *what* a field is; the page says *where*. A value that can be
found on the page is evidence that it was read, not invented, and its box is what the reviewer sees
highlighted. When a value is printed several times, the copy next to a label for that field wins.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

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


class Beside(NamedTuple):
    """One copy of a value printed on the page: the label beside or above it (``kind``: ``OWN_LABEL``, the field's
    own; ``OTHER_LABEL``, one its value never follows, named in ``label`` as read; ``NO_LABEL``) and its text."""

    kind: str
    label: str
    raw: str


def labels_beside(layout: DocLayout, field: str, value: object) -> list[Beside]:
    """Each copy of ``value`` printed on the page with the label beside or above it, read as ``locate`` finds it:
    ``field``'s own label (on its line, or a line just left or above), else one of the labels its value never
    follows (``DISTRACTORS``: before it on its line, or on a line just left or above), else none. An empty list: the
    value is printed nowhere."""
    if value is None or value == "":
        return []
    out: list[Beside] = []
    for line in layout.lines():
        printed = _spans(line, field, value)
        if printed is None:
            return []
        taken: list[tuple[int, int]] = []
        for a, b in sorted(printed[0], key=lambda span: span[1] - span[0]):  # one copy once ("#: 4471", "4471")
            if any(a < y and x < b for x, y in taken) or not union_all([w.box for w in _span_words(line, a, b)]):
                continue
            taken.append((a, b))
            # A label right before the copy on its own line is its label; only a copy with none there takes one from
            # its line or the lines just left or above ("P.O. Number: 4471" over "Sales Order: SO-12", B-3679).
            if _own_label_just_before(line, field, a) or (
                not _another_label_just_before(line, field, a) and _near_label(layout, field, line)
            ):
                out.append(Beside(OWN_LABEL, "", line.text[a:b]))
                continue
            texts = [plain(line.text[:a]), *(plain(other.text) for other in _left_or_above(layout, line))]
            other = next((m.group(0) for t in texts for rx in _OTHER_LABELS.get(field, []) if (m := rx.search(t))), "")
            out.append(Beside(OTHER_LABEL if other else NO_LABEL, other, line.text[a:b]))
    return out


def _own_label_just_before(line: Line, field: str, a: int) -> bool:
    """Whether a label of ``field`` is printed right before character ``a`` of ``line``, wherever a word starts: inside a
    line set one space apart ("Ship Via: Truck PO: 4471", "Job/PO: 4471"), where the rule reader finds no label
    (B-3679)."""
    before = plain(line.text[:a])
    starts = [0] + [m.end() for m in re.finditer(r"[\s/]+", before)]
    return any(
        h.field == field and re.fullmatch(r"[\s:#.\-–—=|]*", before[h.end :]) for h in _hits_at(line, before, starts)
    )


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


def _id_spans(line: Line, target: str) -> list[tuple[int, int]]:
    """Character spans of runs of 1-3 words whose normalized text equals ``target``."""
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
            joined += norm_id(line.words[j].text)
            if joined == target:
                spans.append((starts[i][0], starts[j][1]))
                break
            if not target.startswith(joined):
                # the label may be glued to the value ("InvoiceNo:NW-0912"): look for a suffix match
                if j == i and norm_id(line.words[i].text).endswith(target) and len(target) >= 4:
                    spans.append((starts[i][0], starts[i][1]))
                break
    return spans
