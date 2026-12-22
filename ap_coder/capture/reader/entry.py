# ruff: noqa: E501  (label and pattern tables read best one per line)
"""The entry point: read_fields and the reading it returns."""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
from collections import Counter

from ..layout import group_lines
from ..normalize import (
    _codes_in_order,
    currency_evidence,
    find_amounts,
    find_currency,
    find_gst_numbers,
    find_qst_numbers,
    infer_day_first,
    looks_like_money,
    parse_dates,
)
from ..types import (
    AMOUNT_FIELDS,
    EITHER_TAX,
    PART_OF_TERMS,
    TAKEN_OFF,
    UNMEASURED,
    DocLayout,
    Line,
    LineReading,
    PageLayout,
    Reading,
    Word,
    union_all,
)
from ._common import (
    _AS_PRINTED,
    _TAX_FIELDS,
    _US_ADDRESS,
    HELD_BACK,
    HOLDBACK,
    PREPAID,
    _table_header_line,
    plain,
    plain_with_offsets,
    us_address,
)
from .labels import (
    _DISTRACT,
    _PERIOD_CHARGES,
    _PROVINCE_TAX_NAMED,
    _PST_OR_QST,
    _PST_REG,
    _QST_OR_PST,
    _QST_REG,
    _UNMEASURED_LABEL,
    BILLED_WORK,
    NOT_BILLED,
    NOT_ON_A_CREDIT,
    _LabelHit,
)
from .line_items import (
    STRAIGHTEN_FROM,
    _credit_titled,
    _on_tilted_page,
    credit_printed_positive,
    credit_titled,
    read_line_items,
    straightened,
)
from .patterns import (
    _CITIES,
    _POSTAL_CODE,
    _PROVINCES,
    _REMIT,
    _in_bill_to,
    _registration_numbers,
    _vendor_names,
)
from .progress import billed_totals, layout_rows
from .spatial import (
    _aligned,
    _below,
    _labelled,
    _right_of,
    label_row_tables,
    labels_under_values,
)
from .totals import (
    _RATES,
    _solve_totals,
    _taxes_proven,
)
from .values import (
    _DAY_FIRST,
    _DEPOSIT,
    _DISCOUNT_SENTENCE,
    _NAMED_DATE,
    _ON_RECEIPT,
    _amounts_in,
    _boxes,
    _id_from,
    _label_hits,
    _looks_like_phone_or_postal,
    _min_conf,
    _span_words,
    _terms,
    _value_reading,
)


def _us_vendor(layout: DocLayout) -> bool:
    """The supplier's address (top of the first page, outside the customer's block) is in the US."""
    if not layout.pages:
        return False
    for line in layout.pages[0].lines:
        if line.box.cy < 0.3 and not _in_bill_to(layout, line) and us_address(line.text):
            return True
    return False


def _us_supplier(layout: DocLayout) -> bool:
    """The first page prints a US address (a state and its ZIP code) outside the customer's block, and nothing
    Canadian outside it: no GST/HST, PST or QST (a word or a number), no postal code or province. A Canadian customer
    named under "Bill to" does not count against it; an unlabelled Canadian address does."""
    if not layout.pages:
        return False
    text = layout.text()
    if _CANADIAN_TAX.search(text) or find_gst_numbers(text) or find_qst_numbers(text):
        return False
    if re.search(r"\bCA?\$|\bCDN\b|\bCAD\b|canadian\s+dollar", text, re.I):
        return False
    page = layout.pages[0].lines
    lines = [ln for ln in page if not _in_bill_to(layout, ln)]
    if any(_POSTAL_CODE.search(ln.text) or _PROVINCE_NAME.search(plain(ln.text)) or _CA_CITY.search(plain(ln.text))
           for ln in lines):  # fmt: skip
        return False
    # A remit-to or lockbox address is where the money goes (a Canadian supplier may bank in the US), not the supplier's.
    remit = {id(o) for ln in page if _REMIT.search(plain(ln.text)) or _LOCKBOX.search(ln.text)
             for o in [ln, *_below(page, ln, ln.box)[:3]]}  # fmt: skip
    return any(us_address(_STATE_COMMA.sub("", ln.text)) for ln in lines if id(ln) not in remit)


_CA_CITY = re.compile(rf"(?<![a-z])(?:{_CITIES})(?![a-z])")

_LOCKBOX = re.compile(r"lock\s*box", re.I)

_PROVINCE_NAME = re.compile(rf"(?<![a-z])(?:{_PROVINCES})(?![a-z])")


def _canadian_vendor(layout: DocLayout) -> bool:
    """The supplier's address (top of the first page, outside the customer's block) has a Canadian postal code."""
    if not layout.pages:
        return False
    return any(
        ln.box.cy < 0.3 and not _in_bill_to(layout, ln) and re.search(r"\b[A-Za-z]\d[A-Za-z]\s?\d[A-Za-z]\d\b", ln.text)
        for ln in layout.pages[0].lines
    )


def read_fields(layout: DocLayout, received: dt.date | None = None) -> dict[str, list[Reading]]:
    """Candidate readings for every header field, best first. ``received``: the day the invoice came
    in (it settles a 03/04/2026 the page itself does not: invoices arrive days after their date).
    A tilted scan is read straightened, as its line items are (``straightened``): at 2.5 degrees a value two inches
    right of its label sits a row lower, level with the next label's. The boxes are given on the page as scanned."""
    skews = {page.number: page.skew for page in layout.pages if abs(page.skew) >= STRAIGHTEN_FROM}
    if not skews:
        return _year_first(_read_fields_on(layout, received), layout, received)
    level = straightened(layout)
    level = DocLayout([dataclasses.replace(p, skew=0.0, turn=page.turn, dpi=page.dpi) for p, page in
                       zip(level.pages, layout.pages, strict=True)], layout.source, layout.pages_left_out,
                      layout.pages_unread_locally)  # fmt: skip
    cands = _year_first(_read_fields_on(level, received), level, received)
    for readings in cands.values():
        for r in readings:
            r.boxes = [_on_tilted_page(b, skews[b.page]) if b.page in skews else b for b in r.boxes]
    return cands


# What only the customer's own rubber stamp asks for, where AP codes and approves the invoice by hand.
_CODING_LABEL = re.compile(
    r"(?:cost\s*(?:code|type)|g\s*/\s*l|g\.?l\.?\s*(?:code|acct|account|#|no)|coded\s*by|entered\s*by|"
    r"ok(?:ay)?\s*to\s*pay|approved|approuve\s*par|code\s*de\s*cout)(?![a-z])(?:\s*(?:for\s*payment|by)(?![a-z]))?\W*"
)
# Its other rows' labels, which a supplier prints too.
_STAMP_LABEL = re.compile(
    r"(?:job|project|projet|phase|acct|account|compte|amount|amt|montant|total|p\s*\.?\s*o|date|gst|hst|pst|qst|tps|tvq|"
    r"vendor|voucher|batch|received|recu|entered|posted|initials?|accounts\s*payable)(?![a-z])"
    r"\s*\.?\s*(?:(?:no|number|code|#)(?![a-z])\.?)?\W*"
)
# A row no such stamp has: the block is the supplier's own, the customer's cost code printed among its fields.
_SUPPLIERS_ROW = re.compile(
    r"(?:invoice|facture|inv|due|terms|termes|payment|bill\s*to|sold\s*to|ship|sub\s*-?\s*total|customer|purchase)(?![a-z])"
)
_AMOUNT_ROW = re.compile(r"(?:amount|amt|montant|total|gst|hst|pst|qst|tps|tvq)(?![a-z])")
_STAMP_ROWS = 3  # a coding stamp has at least this many rows of labels, one under the other


def _coding_stamp(page: PageLayout) -> set[int]:
    """The words (by ``id``) of a coding or approval stamp on a scanned page ("JOB # / COST CODE / G/L / AMOUNT / PO # /
    APPROVED / DATE", filled in by hand): three rows of labels or more, one under the other, one of them asked for by
    no supplier. None of a block that holds a supplier's own row ("Invoice No.", "Terms"), whatever else it says."""
    rows: list[tuple[Word, list[Word], bool, bool]] = []  # (first word, the row's words, coding label, supplier's row)
    for line in page.lines:
        size = line.box.height * page.height / max(page.width, 1.0)
        for i, word in enumerate(line.words):
            if i and word.box.x0 - line.words[i - 1].box.x1 < 0.6 * size:
                continue  # inside a sentence: "Net 30 on approved credit"
            rest = plain(" ".join(w.text for w in line.words[i : i + 4]))
            coding, theirs = _CODING_LABEL.match(rest), _SUPPLIERS_ROW.match(rest)
            label = coding or _STAMP_LABEL.match(rest)
            if theirs or label:
                words = _stamp_row(page, line, i, label.end()) if label else [word]
                rows.append((word, words, bool(coding), bool(theirs)))
    rows.sort(key=lambda r: r[0].box.y0)
    for first in (r for r in rows if r[2]):
        box = first[0].box
        size = box.height * page.height / max(page.width, 1.0)
        column = [r for r in rows if abs(r[0].box.x0 - box.x0) < 1.5 * size]
        start = end = next(i for i, r in enumerate(column) if r is first)
        while start and column[start][0].box.y0 - column[start - 1][0].box.y0 < 2.6 * box.height:
            start -= 1
        while end + 1 < len(column) and column[end + 1][0].box.y0 - column[end][0].box.y0 < 2.6 * box.height:
            end += 1
        block = column[start : end + 1]
        # An "APPROVED" stamped over the totals stands above "GST" and "Total": two of its rows ask for no amount.
        others = sum(not _AMOUNT_ROW.match(plain(r[0].text)) for r in block)
        if len(block) >= _STAMP_ROWS and others >= 2 and not any(r[3] for r in block):
            return {id(w) for r in block for w in r[1]}
    return set()


def _stamp_row(page: PageLayout, line: Line, at: int, label_end: int) -> list[Word]:
    """The words of a stamp's row whose label starts at word ``at`` of ``line`` (``label_end`` letters long): the label
    and what is written after it, up to a gap or to a label of the supplier's own print beside the stamp."""
    size = line.box.height * page.height / max(page.width, 1.0)
    words, taken = [line.words[at]], len(plain(line.words[at].text)) + 1
    after = line.words[at + 1 :]
    while after and taken < label_end:
        words.append(after[0])
        taken += len(plain(after[0].text)) + 1
        after = after[1:]
    if not after:  # what is written there may be a line of its own
        beside = [o for o in page.lines if o is not line and 0 <= o.box.x0 - words[-1].box.x1 < 8 * size
                  and abs(o.box.cy - line.box.cy) < 0.7 * line.box.height]  # fmt: skip
        after = min(beside, key=lambda o: o.box.x0).words if beside else []
    wide = 8 * size
    for i, word in enumerate(after):
        rest = plain(" ".join(w.text for w in after[i : i + 3]))
        if word.box.x0 - words[-1].box.x1 > wide or any(
            rx.match(rest) for rx in (_CODING_LABEL, _STAMP_LABEL, _SUPPLIERS_ROW)
        ):
            break
        words.append(word)
        wide = 1.2 * size
    return words


def _read_fields_on(layout: DocLayout, received: dt.date | None) -> dict[str, list[Reading]]:
    """The fields as the supplier printed them: a scan's coding stamp is the customer's writing, and its date, amounts and
    tax are none of the invoice's. The PO number and the date written there are read where the page prints none under a
    label, as before (a person checks both). A block that holds the page's only total, or the tax that makes up its
    total, is the supplier's own print signed off under it ("GST / Total / Approved by / Date"): read as printed."""
    stamps = {p.number: _coding_stamp(p) for p in layout.pages if any(w.source == "ocr" for w in p.words[:1])}
    if not any(stamps.values()):
        return _read_as_printed(layout, received)
    pages = []
    for page in layout.pages:
        if stamps.get(page.number):
            words = [w for w in page.words if id(w) not in stamps[page.number]]
            page = dataclasses.replace(page, words=words, lines=group_lines(words, page.number))
        pages.append(page)
    cands = _read_as_printed(dataclasses.replace(layout, pages=pages), received)
    whole = _read_as_printed(layout, received)
    if whole.get("grand_total") and not cands.get("grand_total"):
        return whole
    if not _adds_up(cands):
        amounts = ("subtotal", *_TAX_FIELDS, "tax_total") if _adds_up(whole) else ()
        if not amounts and not any(cands.get(f) for f in _TAX_FIELDS):
            amounts = _TAX_FIELDS  # nothing tells whose tax it is: read as before, for a person to check
        cands.update({f: whole[f] for f in amounts if whole.get(f)})
    for f in ("po_number", "invoice_date"):
        if whole.get(f) and not any(not _UNLABELLED.match(r.method) for r in cands.get(f, [])[:1]):
            cands[f] = whole[f]
    return cands


_UNLABELLED = re.compile(r"weak-|date-time|letter-dated")  # how a value with no label of its own is read


def _adds_up(cands: dict[str, list[Reading]]) -> bool:
    """The subtotal and the taxes read make the total read, with one tax at least."""
    first = {f: cands[f][0].value for f in ("subtotal", "grand_total", *_TAX_FIELDS) if cands.get(f)}
    total, sub = first.pop("grand_total", None), first.pop("subtotal", None)
    return bool(total and sub and first) and abs(sub + sum(first.values()) - total) < 0.005


def _read_as_printed(layout: DocLayout, received: dt.date | None) -> dict[str, list[Reading]]:
    pages = [dataclasses.replace(page, lines=blocks_apart(page)) for page in layout.pages]
    layout = dataclasses.replace(layout, pages=pages)
    text = layout.text()
    order = infer_day_first(text)
    # US invoices print month first. A Canadian supplier need not, whatever its currency or a US line on its letterhead
    # (a warehouse, a label's number read as a ZIP code): its Canadian postal code or GST/HST number tells.
    canadian = _canadian_vendor(layout) or any(valid for *_, valid in find_gst_numbers(text))
    # Dates printed with points (05.03.2018) are Europe's, day first: the US does not print them so ("DE 80333
    # München" reads as a Delaware ZIP code, a German supplier's invoice may be in US dollars).
    dotted = _dotted_dates(text)
    if order is None and not canadian and not dotted and (_us_vendor(layout) or find_currency(text) == "USD"):
        order = False
    if order is not None:
        return _read_with_order(layout, order)
    cands = _read_with_order(layout, None)
    if not any("ambiguous" in r.method for f in ("invoice_date", "due_date") for r in cands.get(f, [])[:1]):
        return cands
    # 03/04/2026: the order that makes the dates agree with each other and with the terms wins.
    options = {o: _read_with_order(layout, o) for o in (True, False)}
    fit = {o: _date_fit(c) for o, c in options.items()}
    if fit[True] != fit[False] and max(fit.values()) >= 2:
        best = max(fit, key=fit.get)
        out = options[best]
        for f in ("invoice_date", "due_date"):
            for r in out.get(f, []):
                r.method += "+terms" if fit[best] >= 3 else "+dates"
        return out
    if received is not None:
        near = {o: _received_fit(c, received) for o, c in options.items()}
        if near[True] != near[False] and max(near.values()) > 0:
            out = options[max(near, key=near.get)]
            for f in ("invoice_date", "due_date"):
                for r in out.get(f, []):
                    r.method += "+received"
            return out
    if not canadian and not dotted and layout.pages and _us_page(layout.pages[0]):
        # Nothing settles 9/10/2020, but the page prints a US address (the customer's, or the supplier's where the
        # reader does not take it for the supplier's) and nothing Canadian: US invoices print the month first. Shown
        # month first, still as ambiguous (a person checks it).
        out = options[False]
        for f in ("invoice_date", "due_date"):
            for r in out.get(f, []):
                if any(amb for *_, amb in parse_dates(str(r.raw))[:1]) and "ambiguous" not in r.method:
                    r.method += "-ambiguous"
        return out
    return cands


# The invoice's own labels, each with its colon, after other words on the line ("... Invoice No: ", "... Date: ").
_NUMBER_INSIDE = re.compile(r"(?<=\S)\s+(?=(?:invoice|facture)\s*(?:no\b\.?|n\s?°|#|number|numero)\s*:\s*\S*\d)")

_DATE_INSIDE = re.compile(
    r"(?<=\S)\s+(?=(?:(?:invoice|due)\s*)?date(?:\s*(?:due|d'echeance))?\s*:\s*\S|(?:due|echeance)\s*:\s*\S)"
)

# A last word before the label that belongs to it ("Original Invoice No:", "Ship Date:"), and one that makes the words
# before it a sentence or another label's.
_LABEL_GOES_ON = re.compile(
    r"(?:^|[^a-z])(?:original|originale|ref|reference|re|credit(?:ed)?|to|against|for|with|on|of|our|your|the|this|that|and|"
    r"tax|sales|commercial|cash|previous|related|customer|client|order|commande|purchase|p\.?o\.?|ship\w*|deliver\w*|"
    r"livraison|service|statement|print\w*|start\w*|end\w*|from|period\w*|quote\w*|work|job|project|invoice|facture|bill\w*|"
    r"issue\w*|due|payment|paid|past|amount|balance|total|receipt|received|pour|de|du|la|le|sur|no|number|"
    r"completion|return\w*|pick\s?up|award\w*|reading|effective|expir\w*|visit|closing|application|performed|release\w*|"
    r"signature|signed|approv\w*|contract|claim|rental|rented|lease|inspection|revis\w*|renewal|effet|fin|debut|"
    r"cancelled|agreement|earlier|also|under|prior|void\w*|replaces|remplace|corrected|correct\w*|next|last)\W*$"
)

# A block's address: words after a street number, or a postal code ("25 Kerrow Mill", "P3E 4S2 Sudbury", "80331 Munchen").
_ADDRESS_PART = re.compile(r"\s*\d{1,6}[a-z]?\W+[a-z]{2}|(?:^|.*\s)[a-z]\d[a-z]\s?\d[a-z]\d(?![^\W_])")


def blocks_apart(page: PageLayout) -> list[Line]:
    """The page's lines, two blocks run together on each line read apart: the supplier's block and the invoice's
    details side by side with one space between them ("Northern Birch Supply Invoice No: NB-40921" over "25 Kerrow Mill
    Date: 4 November 2026"). Only where the invoice number's label and, on a line right above or under it, a date's
    each follow two words and more that are no part of the label ("Contract Completion Date"), and one of those lines
    starts with the block's address: with none, the words may be another date's or another invoice's label."""
    cuts: dict[int, int] = {}
    numbered: set[int] = set()
    for i, line in enumerate(page.lines):
        text = plain(line.text)
        number = _NUMBER_INSIDE.search(text)
        found = number or _DATE_INSIDE.search(text)
        before = text[: found.start()] if found else ""
        if len(before.split()) < 2 or ":" in before or _LABEL_GOES_ON.search(before):
            continue
        if len(text) != len(line.text) or len(text.split()) != len(line.words):
            continue
        cuts[i] = len(before.split())
        if number:
            numbered.add(i)
    together: set[int] = set()
    for i in numbered:
        block = {i}
        for step in (-1, 1):
            at, last = i + step, page.lines[i]
            while at in cuts and _row_after(last, page.lines[at]):
                block.add(at)
                at, last = at + step, page.lines[at]
        if len(block) > 1 and any(_ADDRESS_PART.match(plain(" ".join(w.text for w in page.lines[n].words[: cuts[n]])))
                                  for n in block):  # fmt: skip
            together |= block
    out: list[Line] = []
    for i, line in enumerate(page.lines):
        if i in together:
            left, right = line.words[: cuts[i]], line.words[cuts[i] :]
            out += [Line(ws, union_all([w.box for w in ws]), " ".join(w.text for w in ws)) for ws in (left, right)]
        else:
            out.append(line)
    return out


def _row_after(a: Line, b: Line) -> bool:
    """``a`` and ``b`` are rows of one block: at the same left edge, a line apart."""
    return abs(a.box.x0 - b.box.x0) < 0.01 and abs(a.box.cy - b.box.cy) < 2.2 * max(a.box.height, b.box.height)


# An invoice older than this is flagged as too old (``confidence``): no date to weigh another against.
BELIEVABLE_YEARS = 3

_SHORT_DATE = re.compile(r"(\d{2})([-/.])(\d{2})\2(\d{2})")


def _year_first(
    cands: dict[str, list[Reading]], layout: DocLayout, received: dt.date | None
) -> dict[str, list[Reading]]:
    """26-09-25 on an invoice that came in at the end of September 2026 is 25 September 2026, the year first as many
    Quebec suppliers print it, not 26 September 2025. Read so only when the day it came in says so: the
    invoice date the other way is months away from that day or after it. Likely (at best, as a 03/04/2026 is) only when
    the other way is no date an invoice has: after the day it came in, or more than ``BELIEVABLE_YEARS`` before it. Last
    year's 26 September is one, on an old invoice brought in late: a person checks it (B-4170). With another date on
    the page that has its year last, the value stays, for a person to check too."""
    top = (cands.get("invoice_date") or [None])[0]
    if received is None or top is None or not (first := _year_first_date(top)):
        return cands
    flipped = {"invoice_date": [dataclasses.replace(top, value=first)]}
    if _received_fit(cands, received) > 0 or _received_fit(flipped, received) <= 0:
        return cands
    age = (received - dt.date.fromisoformat(top.value)).days
    believable = 0 <= age <= BELIEVABLE_YEARS * 366
    printed = [m.groups() for m in _NUMERIC_DATE_PARTS.finditer(layout.text())]
    # "14/05/2026", "05/14/26", "01-09-25" on an invoice of 2026: the year is printed last
    last = any(len(y) == 4 or not 1 <= int(m) <= 12 or not 1 <= int(y) <= 31
               or abs(2000 + int(d) - received.year) > BELIEVABLE_YEARS for d, m, y in printed)  # fmt: skip
    for f in ("invoice_date", "due_date"):
        for r in cands.get(f, []):
            if first := _year_first_date(r):
                r.method = r.method.replace("-ambiguous", "").replace("+received", "") + "+year-first"
                r.method += "-ambiguous" if last or believable else "+received"
                r.value = r.value if last else first
    return cands


def _year_first_date(r: Reading) -> str | None:
    """The date ``r`` was read from, its two-digit year first (YYYY-MM-DD); None when it is printed another way."""
    m = _SHORT_DATE.fullmatch(str(r.raw).strip())
    try:
        return dt.date(2000 + int(m[1]), int(m[3]), int(m[4])).isoformat() if m else None
    except ValueError:
        return None


def _dotted_dates(text: str) -> bool:
    """The page's numeric dates (day, month and year) are printed with points: 05.03.2018."""
    seps = [m.group(0)[len(m.group(1))] for m in _NUMERIC_DATE.finditer(text)]
    return bool(seps) and seps.count(".") > len(seps) / 2


_NUMERIC_DATE_PARTS = re.compile(r"(?<![\d.,/-])(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})(?![\d.,/-])")

_NUMERIC_DATE = re.compile(r"(?<!\d)(?<!\d[.,/-])(\d{1,2})[-/.]\d{1,2}[-/.](?:\d{4}|\d{2})(?!\d)(?![.,/-]\d)")


def _us_page(page: PageLayout) -> bool:
    """The page prints a US address (a state and ZIP code, not "CA 12345" alone: that may be Canada) and nothing Canadian
    anywhere: no postal code or province, no GST/HST, PST, QST, TPS or TVQ."""
    text = "\n".join(ln.text for ln in page.lines)
    if _POSTAL_CODE.search(text) or _CANADIAN_TAX.search(text):
        return False
    for ln in page.lines:
        found = _US_ADDRESS.search(_STATE_COMMA.sub("", ln.text))
        if found and not re.search(r"(?<![A-Za-z])CA\s+\d{5}", found.group(0)):
            return True
    return False


_CANADIAN_TAX = re.compile(r"(?<![A-Za-z])(?:GST|HST|PST|QST|TPS|TVQ|TVH|TVP)(?![A-Za-z])")

_STATE_COMMA = re.compile(r"(?<=\b[A-Z]{2}),(?=\s*\d{5}\b)")  # "Walnut, WY, 98432": the comma before the ZIP code


def _received_fit(cands: dict[str, list[Reading]], received: dt.date) -> float:
    """How plausible the invoice date is for an invoice received on ``received``: not after it,
    and the closer before it the better (most invoices arrive within weeks of their date)."""
    inv = cands.get("invoice_date")
    if not inv:
        return 0.0
    days = (received - dt.date.fromisoformat(inv[0].value)).days
    if days < -3:
        return -1.0
    if days < 0:
        return 0.01  # dated a day or three after it came in: possible (a clock, a post-dated invoice), never preferred
    return max(0.0, 1.0 - days / 120)


def _read_with_order(layout: DocLayout, order: bool | None) -> dict[str, list[Reading]]:
    token = _DAY_FIRST.set(order)
    try:
        return _read_fields(layout)
    finally:
        _DAY_FIRST.reset(token)


def _date_fit(cands: dict[str, list[Reading]]) -> int:
    """How well the invoice date, due date and terms agree (higher is better)."""

    inv, due, terms = (
        cands.get(f, [None])[0] if cands.get(f) else None for f in ("invoice_date", "due_date", "payment_terms")
    )
    if inv is None or due is None:
        return 0
    days = (dt.date.fromisoformat(due.value) - dt.date.fromisoformat(inv.value)).days
    if days < 0:
        return -2
    m = re.search(r"net\s*(\d+)", str(terms.value), re.I) if terms else None
    if m and days == int(m.group(1)):
        return 3
    if m and abs(days - int(m.group(1))) <= 1:
        return 2
    if m:
        return 1
    return 2 if days in (0, 7, 10, 14, 15, 20, 21, 30, 45, 60, 90) else 1


_PREPAYMENT = re.compile(
    r".*(pre\s*-?\s*payment|deposit|payments?\s*(?:applied|received)|hold\s*back|%\s*\)?\s*h\s*/?\s*b\b|retainage|retention|retenue|depot|acompte|"
    r"(?:paiements?|versements?)\s*(?:recus?|appliques?)|credits?\s*(?:memo\s*|note\s*)?(?:applied|appliques?)|"
    r"(?:less|moins)\s*:?\s*(?:la\s*|le\s*)?(?:(?:note|avis)\s*de\s*)?credit)"
)

_DISCOUNT = re.compile(
    r".*(discount|escompte|rabais|remise|abschlag|rabatt|abzgl|abzuglich|nachlass|pre\s*-?\s*payment|deposit|"
    r"payments?\s*(?:applied|received)|hold\s*back|%\s*\)?\s*h\s*/?\s*b\b|retainage|retention|retenue|depot|acompte|"
    r"(?:paiements?|versements?)\s*(?:recus?|appliques?)|credits?\s*(?:memo\s*|note\s*)?(?:applied|appliques?)|"
    r"(?:less|moins)\s*:?\s*(?:la\s*|le\s*)?(?:(?:note|avis)\s*de\s*)?credit)"
)

_GLUED_TITLE = re.compile(
    r"^(?:(?i:tax|sales)\s*)?(?i:invoice|facture)\s*(?:(?i:n°|no)\.?\s*|#\s*)?([A-Z]{0,4}[-/]?\d[\w/-]*)$"
)


def _glued_title_numbers(layout: DocLayout) -> list[Reading]:
    """OCR glued the title to the number beside it: "INVOICEA-2026-29266", "TAXINVOICEA-90595"; and read the number
    a second time on its own ("TAX INVOICE82-78605 82-78605"): once."""
    out = []
    for line in layout.lines():
        if all(w.source in _AS_PRINTED for w in line.words):
            continue
        tokens = line.text.split()
        if len(tokens) >= 2 and len(tokens[-1]) >= 3 and tokens[-2].endswith(tokens[-1]) and tokens[-2] != tokens[-1]:
            tokens = tokens[:-1]
        m = _GLUED_TITLE.match("".join(tokens))
        if m and len(m.group(1)) >= 3:
            out.append(Reading("invoice_number", m.group(1), m.group(1), [line.box], 0.75 * _min_conf(line.words),
                               "glued-title"))  # fmt: skip
    return out


# "Facture n° 562044387 du 02 juillet 2015", "Rechnung Nr. 471102 vom 05.03.2018", "Invoice # RE-508 issued at
# 2020-11-21": the word that dates the document, right after its number.
_DATED_WORD = re.compile(r"\s*[,;]?\s*(?:vom|von|du|dated|issued(?:\s*(?:on|at))?|del|dd\.?)(?![a-z])\s*:?")

_PERIOD_AFTER = re.compile(r"\s*(?:-|–|au|to|bis|al|through|thru)(?![a-z])")


def _dated_number(hit: _LabelHit, lines: list[Line]) -> Reading | None:
    """The invoice date printed right after the invoice number its label reads on the line ("Nr. 471102 vom
    05.03.2018"), or in the next pieces of the row ("Nr. 471102 | vom | 05.03.2018"). Not a period's first day
    ("du 01/03/2026 au 31/03/2026"). Its own method ("number-dated"): it is measured apart from labelled dates."""
    line = hit.line
    got = _id_from(line.text[hit.end :], hit.end)
    if not got:
        return None
    pieces = [(line, got[2])] + [(other, 0) for other in _right_of(lines, line)[:2]]
    dated = False
    for piece, start in pieces:
        rest = piece.text[start:]
        if not dated:
            m = _DATED_WORD.match(plain(rest))
            if not m:
                if rest.strip():
                    return None
                continue  # the number ends its piece of the row: the word may be in the next one
            dated, start = True, start + m.end()
            rest = piece.text[start:]
            if not rest.strip():
                continue
        found = parse_dates(rest, prefer_day_first=_DAY_FIRST.get())
        if not found or rest[: found[0][1]].strip(" :,"):
            return None
        d, a, b, ambiguous = found[0]
        if _PERIOD_AFTER.match(plain(rest[b:])) and parse_dates(rest[b:]):
            return None  # "du 01/03/2026 au 31/03/2026": a period, not the invoice's date
        words = _span_words(piece, start + a, start + b)
        method = "number-dated" + ("-ambiguous" if ambiguous else "")
        return Reading("invoice_date", d.isoformat(), rest[a:b], _boxes(words),
                       0.85 * hit.strength * (0.6 if ambiguous else 1.0) * _min_conf(words), method)  # fmt: skip
    return None


# A time after a date: "6/10/2019 13:59", "2015-08-23 20:45:57", OCR's "Ju1/15/2017_12:25".
_TIME_AFTER = re.compile(r"[\s_,.@-]*(?:a\s+|at\s+|à\s+)?\d{1,2}\s?:\s?\d(?:\d(?::\d\d)?(?:\s?[ap]\.?m\.?)?)?", re.I)

# A dated line that says what else happened then: a service call's times, a payment, a delivery, a period.
_NOT_ISSUED = re.compile(
    r"(?<![a-z])(?:received|recu|paid|payee?|payment|paiement|completed|complete|termine|time\s*(?:in|out)|"
    r"arrival|arrive|depart(?:ure)?|call|appel|delivered|delivery|livre|livraison|shipped|ship|expedie|period|"
    r"periode|ending|ended|from|to|du|au|thru|through|start|end|labou?r|main\s*d'?\s*oeuvre|generated|genere|created|"
    r"cree|run|report|rapport|log|journal|printed|imprime)(?![a-z])"
)

STAMP_MARGIN = (
    0.04  # a stamp printed this close to the top of the page (fraction of its height) is a printer's or a fax's
)

_FAX_HEADER = re.compile(r"(?<![a-z])(?:from|to|fax|de|a)\s*:|(?<![a-z])p\.\s?\d{1,3}(?!\d)|page\s*\d")


def _stamped_dates(layout: DocLayout) -> list[Reading]:
    """A receipt's date and time, printed with no label ("6/10/2019 13:59", "27Mar2018 18:46"): when it was issued.
    The topmost one on each page, outranked by any labelled date ("date-time": measured apart, never verified on a
    labelled date's record). Not after another date's label ("Printed", "Due", "Ship date")."""
    out: dict[int, Reading] = {}
    lines = sorted(layout.lines(), key=lambda ln: (ln.box.page, ln.box.y0))
    for line in lines:
        page = line.box.page
        if (page in out or line.box.y0 < STAMP_MARGIN or line.box.y1 > 1 - STAMP_MARGIN
                or _FAX_HEADER.search(plain(line.text))):  # fmt: skip
            continue  # a printer's or a fax's stamp in the page's top margin ("SEP-13-2025 11:26 FROM: ..."), not the date
        found = parse_dates(line.text, prefer_day_first=_DAY_FIRST.get())
        if not found:
            continue
        d, a, b, ambiguous = found[0]
        if not _TIME_AFTER.match(line.text, b) and not (
            not line.text[b:].strip()
            and any(_TIME_AFTER.fullmatch(o.text.split()[0]) for o in _right_of(lines, line)[:1] if o.text.split())
        ):
            continue  # no time after the date, on its line or as the next piece of its row ("12/22/17 | 14:40:29")
        before = plain(line.text[:a])
        if (
            _NOT_ISSUED.search(plain(line.text))
            or any(rx.search(before) for rx in _DISTRACT["invoice_date"])
            or any(h.field in ("due_date", "invoice_number", "po_number") for h in _label_hits(line))
        ):
            continue
        words = _span_words(line, a, b)
        method = "date-time" + ("-ambiguous" if ambiguous else "")
        out[page] = Reading("invoice_date", d.isoformat(), line.text[a:b], _boxes(words),
                            0.45 * (0.6 if ambiguous else 1.0) * _min_conf(words), method)  # fmt: skip
    return list(out.values())


_DOC_TITLE = re.compile(
    r"(?:[a-z]*rechnung|(?:tax\s*|sales\s*|commercial\s*)?invoice|facture|factuur|fattura|factura|gutschrift|"
    r"credit\s*note|note\s*de\s*credit|avoir)(?![a-z])"
    r"(?!\s*(?:due|period|periode|total|totale|amount|montant|date|datum|balance|solde|no\b|number|nr|#|ref|to\b|a\b))"
)


def _title_dates(layout: DocLayout) -> list[Reading]:
    """The date printed alone beside the document's title, on its row: "Beitragsrechnung | 24. Januar 2014",
    "INVOICE | March 3, 2026". The first page's first such date; its own method ("title-dated"), weaker than a
    labelled date."""
    if not layout.pages:
        return []
    lines = layout.pages[0].lines
    for line in sorted(lines, key=lambda ln: ln.box.y0):
        title = plain(line.text).strip()
        if line.box.cy > 0.5 or not _DOC_TITLE.match(title) or parse_dates(line.text) or _NOT_ISSUED.search(title):
            continue
        right = _right_of(lines, line)[:1]
        found = parse_dates(right[0].text, prefer_day_first=_DAY_FIRST.get()) if right else []
        if not found or right[0].text[: found[0][1]].strip() or right[0].text[found[0][2] :].strip(" ."):
            continue  # nothing beside the title, or more than a date
        d, a, b, ambiguous = found[0]
        words = _span_words(right[0], a, b)
        method = "title-dated" + ("-ambiguous" if ambiguous else "")
        return [Reading("invoice_date", d.isoformat(), right[0].text[a:b], _boxes(words),
                        0.5 * (0.6 if ambiguous else 1.0) * _min_conf(words), method)]  # fmt: skip
    return []


def _letter_dates(layout: DocLayout) -> list[Reading]:
    """A letter-style invoice's date: a line that is a date written out and nothing else ("June 30, 2021"), in the top
    part of the first page, the only such line there. Read only when no date has a label; its own method
    ("letter-dated"): a person checks it."""
    if not layout.pages:
        return []
    found = []
    for line in layout.pages[0].lines:
        text = line.text.strip()
        dates = parse_dates(text, prefer_day_first=_DAY_FIRST.get()) if line.box.cy < 0.45 else []
        if (
            len(dates) == 1
            and dates[0][1] == 0
            and dates[0][2] >= len(text.rstrip("."))
            and re.search(r"[A-Za-z]{3}", text)
            # alone on its row: not a label's value ("Invoice Due Date | Nov 1, 2026")
            and not any(o is not line and abs(o.box.cy - line.box.cy) < 0.006 for o in layout.pages[0].lines)
        ):
            found.append((line, dates[0]))
    if len(found) != 1:
        return []
    line, (d, a, b, _amb) = found[0]
    words = _span_words(line, a, b)
    return [
        Reading("invoice_date", d.isoformat(), line.text[a:b], _boxes(words), 0.45 * _min_conf(words), "letter-dated")
    ]


_CUSTOMER_HEADING = re.compile(
    r"^(?:client|customer|cust\.?|compte|account|acheteur|buyer|bill(?:ed)?\s*to|sold\s*to|ship\s*to|"
    r"facturee?\s*a|vendu\s*a)(?![a-z])"
)


def _customer_line(layout: DocLayout, line: Line, by_page: dict[int, list[Line]]) -> bool:
    """``line`` is in the customer's block: a bill-to region, or a customer heading one or two lines above it."""
    if _in_bill_to(layout, line) or _CUSTOMER_HEADING.match(plain(line.text).strip()):
        return True
    h = max(line.box.height, 0.008)
    return any(
        o is not line
        and o.box.cy < line.box.cy
        and line.box.y0 - o.box.y1 <= 2.5 * h
        and _aligned(line.box, o.box)
        and _CUSTOMER_HEADING.match(plain(o.text).strip())
        for o in by_page.get(line.box.page, [])
    )


# An advertising invoice's agency commission (sweep 4, TV stations' invoices to agencies): "Gross Total 17,000.00 |
# Commission (2,550.00) | Net Total 14,450.00", "Less: Agency Fee", "Rep. Firm Commission". The agency pays the net.
_TOTAL_SALE = re.compile(r"total\s*sales?\b")

_COMMISSION = re.compile(
    r"^(?:less\s*:?\s*)?(?:(?:agency|rep\.?(?:\s*firm)?|representative|[a-z]{2,4}\s+rep\.?)\s*(?:commission|fee)s?|"
    r"commissions?)(?![a-z])"
)

_GROSS = re.compile(r"^(?:total\s*)?gross(?![a-z])")

_NET = re.compile(r"^(?:total\s*)?net(?![a-z])(?!\s*\d)")  # "Net Total", "Net Amount Due"; not "Net 30"


def _claim_totals(hits: dict[str, list[_LabelHit]], taxes: list[Line]) -> None:
    """The words that are a subtotal over the taxes and the total under them ("HST 71.50 | Total Sale 621.50", "GST
    5.00 | Total this period 105.00"): a subtotal only with a tax under it, or no tax on its page. And the contract's
    amount, or the work's to date (``NOT_BILLED``), is no total where another is printed, or no tax is over it."""

    def over(hit: _LabelHit) -> bool:
        return any(t.box.page == hit.line.box.page and t.box.y0 > hit.line.box.y1 - 0.002 for t in taxes)

    def billed(hit: _LabelHit) -> bool:
        return not NOT_BILLED.match(plain(hit.label_text + hit.line.text[hit.end :]))

    pages = {t.box.page for t in taxes}
    hits["subtotal"] = [
        h for h in hits.get("subtotal", [])
        if over(h) or not (_TOTAL_SALE.match(plain(h.label_text))
                           or (h.line.box.page in pages and BILLED_WORK.match(plain(h.label_text))))
    ]  # fmt: skip
    totals = hits.get("grand_total", [])
    others = any(billed(h) for h in totals)
    hits["grand_total"] = [h for h in totals if billed(h) or not (others or over(h) or h.line.box.page not in pages)]


def _net_of_commission(hits: dict[str, list[_LabelHit]], by_page: dict[int, list[Line]]) -> None:
    """On a page that takes an agency's commission off the gross ("Gross Total / Commission / Net Total"), the gross
    (on that page or another: "Gross Total" at the foot of the schedule, the commission on the next page) is neither
    the invoice's total nor its subtotal, and a net amount printed under the commission is the total to
    pay ("Net Total" is a subtotal's label elsewhere). A net amount stays a subtotal too when a total is printed
    under it (a tax charged on the net: "Net Amount Due 29,962.50 | Excise Tax 1,411.83 | Amount Due 31,374.33")."""
    below: dict[int, float] = {}  # page -> the top of its first commission line with an amount
    for page, page_lines in by_page.items():
        for ln in page_lines:
            p = plain(ln.text).strip()
            if _COMMISSION.match(p) and (
                _amounts_in(ln.text)
                or any(
                    _amounts_in(o.text)
                    for o in page_lines
                    if o.box.x0 > ln.box.x1 and abs(o.box.cy - ln.box.cy) < 0.006
                )
            ):
                below[page] = min(below.get(page, 1.0), ln.box.y0)
    if not below:
        return
    grossed = any(_GROSS.match(plain(h.label_text)) for f in ("subtotal", "grand_total") for h in hits.get(f, []))
    for field in ("subtotal", "grand_total"):
        hits[field] = [h for h in hits.get(field, []) if not _GROSS.match(plain(h.label_text))]
    totals = hits.get("grand_total", [])
    for hit in list(hits.get("subtotal", [])):
        page = hit.line.box.page
        if page not in below or hit.line.box.y0 < below[page] or not _NET.match(plain(hit.label_text)):
            continue
        if not any(t.line is hit.line for t in totals):
            totals.append(_LabelHit("grand_total", hit.line, 0.9, hit.end, hit.label_text, hit.start, unmeasured=True))
        if not any(t.line.box.page == page and t.line.box.y0 > hit.line.box.y1 and not _NET.match(plain(t.label_text))
                   for t in totals):  # fmt: skip
            hits["subtotal"].remove(hit)  # nothing charged on it: the net is the total, not a subtotal
    for t in totals:
        if grossed or (
            _NET.match(plain(t.label_text)) and t.line.box.page in below and t.line.box.y0 >= below[t.line.box.page]
        ):
            t.unmeasured = True  # a total on a document that takes a commission off the gross: AP's call
    hits["grand_total"] = totals


_TAX_WORDS = re.compile(r"(?<![a-z])(gst|hst|pst|qst|rst|tps|tvh|tvq|tvp)(?![a-z])")


def _tax_named_by_page(cands: dict[str, list[Reading]], text: str) -> None:
    """A Canadian invoice that prints its tax only as "Tax (13%)" or "Total Taxes" and names one tax elsewhere ("HST
    Number: 835582081", "HST-14015 0269" over the tax table): the tax is that one when its rate fits the subtotal
    (13 to 15% for the HST, 5% for the GST). Marked ``UNMEASURED``: the benchmark always names its taxes."""
    if any(cands.get(f) for f in _TAX_FIELDS) or not cands.get("tax_total") or not cands.get("subtotal"):
        return
    tax, sub = cands["tax_total"][0], cands["subtotal"][0]
    if not sub.value or not tax.value:
        return
    named = set(_TAX_WORDS.findall(text))
    if named & {"pst", "qst", "rst", "tvq", "tvp"}:
        return  # a provincial tax may be in it too
    rate = tax.value / sub.value
    if named & {"hst", "tvh"} and any(abs(rate - r) <= 0.0005 for r in _RATES["hst_amount"]):
        field = "hst_amount"
    elif named & {"gst", "tps"} and not named & {"hst", "tvh"} and abs(rate - 0.05) <= 0.0005:
        field = "gst_amount"
    elif named == {"gst", "hst"} and abs(rate - 0.05) <= 0.0005:
        field = "gst_amount"  # "GST/HST No." printed, taxed at 5%: the GST
    else:
        return
    cands[field] = [Reading(field, tax.value, tax.raw, list(tax.boxes), 0.9 * tax.score,
                            tax.method.split("+")[0] + "+named-by-page" + UNMEASURED)]  # fmt: skip


# The GST and a province's tax together on a sale taxed by both: 5% and Saskatchewan's 6%, British Columbia's or
# Manitoba's 7%, Quebec's 9.975% (T-02). Not 13% (Manitoba's 8% until 2019): that is Ontario's HST too.
_TWO_TAX_RATES = (0.11, 0.12, 0.14975)


def _two_taxes_named(hit: _LabelHit, got: list[Reading], shared: list[Reading]) -> None:
    """The readings ``got`` of a tax's label that names two: "PST/QST" (or "TVP/TVQ") is whichever of the two the
    province charges (``EITHER_TAX``); a GST's on a line naming a province's tax too is added to ``shared``."""
    if hit.field in ("pst_amount", "qst_amount") and (
        _PST_OR_QST.search(hit.label_text) or _QST_OR_PST.match(plain(hit.line.text)[hit.start :])
    ):
        for r in got:
            r.method += EITHER_TAX
    if hit.field == "gst_amount" and _PROVINCE_TAX_NAMED.search(plain(hit.line.text)):
        shared += got


def _two_taxes_together(cands: dict[str, list[Reading]], shared: list[Reading]) -> None:
    """One amount printed for the GST and the province's tax together ("GST/PST 22.00" on 200.00 in Saskatchewan) is
    the total tax, for a person to split, not the GST its label starts with (D-437, B-3799). ``shared``: the GST's
    readings whose line names a province's tax too. The words prove nothing ("GST 5% / PST exempt 10.00" is the GST);
    the amounts do: it is the only tax read, the subtotal and the total add up with it, and to the cent it is the two
    taxes' rates together on all that is charged before it, which is what the tax check holds it to
    (``coding.tax._taxes_together``; else it would say a foreign tax, B-3886), and not the GST's or the HST's (15% of
    a small amount is within a cent of Quebec's 14.975%). Otherwise it stays as read."""
    if [f for f in _TAX_FIELDS if cands.get(f)] != ["gst_amount"]:
        return
    tax = cands["gst_amount"][0]
    if "+adds-up" not in tax.method or not any(tax is r for r in shared):
        return
    printed = cands.get("tax_total")
    if printed and abs(printed[0].value - tax.value) > 0.011:
        return  # another total tax is printed
    charged = cands["grand_total"][0].value - tax.value  # the subtotal, with any charge beside it

    def off(rates: tuple[float, ...], *bases: float) -> float:
        return min(abs(tax.value - rate * base) for rate in rates for base in (charged, *bases))

    one_tax = off((*_RATES["gst_amount"], *_RATES["hst_amount"]), cands["subtotal"][0].value)
    if off(_TWO_TAX_RATES) <= 0.011 < one_tax:
        cands["gst_amount"] = []
        if not printed:
            cands["tax_total"] = [Reading("tax_total", tax.value, tax.raw, list(tax.boxes), tax.score, tax.method)]


def _row_tables(hits: dict[str, list[_LabelHit]], by_page: dict[int, list[Line]]) -> dict[int, Reading | None]:
    """Totals as a table of one row (B-2639): each label of the row in ``hits`` (in place of the row's labels found
    before), with the amount in its column or None, by the label's ``id``."""
    tabled: dict[int, Reading | None] = {}
    for page, page_lines in by_page.items():
        labelled = {id(h.line): h.line for f in AMOUNT_FIELDS for h in hits.get(f, []) if h.line.box.page == page}
        found = label_row_tables(page_lines, list(labelled.values()))
        rows = {id(h.line) for h, _r in found}
        for f in AMOUNT_FIELDS:
            if f in hits:
                hits[f] = [h for h in hits[f] if id(h.line) not in rows]
        for h, r in found:
            hits.setdefault(h.field, []).append(h)
            tabled[id(h)] = r
    return tabled


def _of_this_kind(layout: DocLayout, hits: dict[str, list[_LabelHit]]) -> None:
    """Leaves out the number labels that name something else on this kind of document: "Memo No" on an invoice, and on a
    credit the invoice it credits ("Our Invoice No.", "Rental Invoice #")."""
    named = hits.get("invoice_number", [])
    credited = [h for h in named if NOT_ON_A_CREDIT.match(plain(h.label_text))]
    if not credited and not any(h.credit_only for h in named):
        return
    if credit_titled(layout):
        hits["invoice_number"] = [h for h in named if h not in credited]
    else:
        hits["invoice_number"] = [h for h in named if not h.credit_only]


def _several_days(hit: _LabelHit, by_page: dict[int, list[Line]]) -> bool:
    """The column under a line table's "Date" heading prints more than one day."""
    box = hit.line.box
    under = [ln for ln in by_page[box.page] if ln.box.y0 > box.y1 - 0.002 and abs(ln.box.x0 - box.x0) < 0.03]
    return len({r.value for ln in under if (r := _value_reading("invoice_date", ln, 0, 1.0, "x"))}) > 1


def _field_hits(lines: list[Line], by_page: dict[int, list[Line]]) -> dict[str, list[_LabelHit]]:
    """Every label of each field on the pages, but those over the line table's own columns."""
    hits: dict[str, list[_LabelHit]] = {}
    column_dates: list[_LabelHit] = []  # the line table's own "Date" headings
    for ln in lines:
        in_table_head = None
        for hit in _label_hits(ln):
            if hit.field in AMOUNT_FIELDS or hit.field == "invoice_date":
                if in_table_head is None:
                    in_table_head = _table_header_line(ln, by_page.get(ln.box.page, []))
                if in_table_head and hit.field == "invoice_date" and hit.strength < _NAMED_DATE:
                    column_dates.append(hit)  # (not "Bill date", which names the invoice's wherever it is)
                    continue
                if in_table_head and hit.field in AMOUNT_FIELDS:
                    continue  # "Total" over the line-items' amount column is not the invoice total
            hits.setdefault(hit.field, []).append(hit)
    if column_dates:
        # "Date" over the line table's first column (each fuel purchase's day) is the invoice's only when no other
        # date is, and the column prints one day. A bare "Date" under the table ("Received by ____ Date: ...") may be a
        # signature's: beside the column's days it leaves the date for a person to check, as two dates do.
        dated = [h for h in hits.get("invoice_date", []) if _labelled([h], by_page[h.line.box.page])]
        table = min((h.line.box.page, h.line.box.y0) for h in column_dates)
        if not any(h.strength >= _NAMED_DATE or (h.line.box.page, h.line.box.y0) < table for h in dated):
            hits.setdefault("invoice_date", []).extend(
                h for h in column_dates if dated or not _several_days(h, by_page))  # fmt: skip
    return hits


def _charges_before_tax(hits: dict[str, list[_LabelHit]]) -> list[_LabelHit]:
    """ "Total charges this month | 500.00" with the tax right under it: the subtotal's label too, for the solver to
    take the one that adds up."""
    amounts = [h for field in AMOUNT_FIELDS for h in hits.get(field, [])]
    out = []
    for hit in hits.get("grand_total", []):
        if not _PERIOD_CHARGES.match(plain(hit.label_text)):
            continue
        box = hit.line.box
        under = [h for h in amounts if h.line.box.page == box.page and h.line.box.y0 > box.y1 - 0.002]
        nxt = min(under, key=lambda h: h.line.box.y0, default=None)
        if nxt is not None and nxt.field in (*_TAX_FIELDS, "tax_total"):
            out.append(dataclasses.replace(hit, field="subtotal", strength=0.65))
    return out


def _read_fields(layout: DocLayout) -> dict[str, list[Reading]]:
    lines = list(layout.lines())
    by_page: dict[int, list[Line]] = {}
    for ln in lines:
        by_page.setdefault(ln.box.page, []).append(ln)
    under = {page for page, page_lines in by_page.items() if labels_under_values(page_lines)}
    hits = _field_hits(lines, by_page)
    discounts: list[Reading] = []
    tabled = _row_tables(hits, by_page)
    _of_this_kind(layout, hits)
    _net_of_commission(hits, by_page)
    taxes_at = [h.line for f in (*_TAX_FIELDS, "tax_total") for h in hits.get(f, [])]
    _claim_totals(hits, taxes_at)
    hits["subtotal"] += _charges_before_tax(hits)
    for field in _TAX_FIELDS:
        # A tax's code in a column of the line items ("HST ON" on every row, the line's amount beside it): a tax is
        # printed once, or once a rate, not on three rows and more with the same words.
        rows = Counter((h.line.box.page, plain(h.line.text).strip()) for h in hits.get(field, []))
        if any(n >= 3 for n in rows.values()):
            hits[field] = [h for h in hits[field] if rows[(h.line.box.page, plain(h.line.text).strip())] < 3]
    cands: dict[str, list[Reading]] = {}
    shared: list[Reading] = []  # the GST's, on a line naming a province's tax too
    number_dates: list[Reading] = []
    for field, fhits in hits.items():
        page_lines = by_page
        readings: list[Reading] = []
        fallback: list[Reading] = []
        for hit in fhits:
            if hit.weak and field == "invoice_number" and _customer_line(layout, hit.line, by_page):
                continue  # "Client / Numéro : C-4471": the customer's number, under the customer's heading
            got = (([r] if (r := tabled[id(hit)]) else []) if id(hit) in tabled
                   else _labelled([hit], page_lines.get(hit.line.box.page, []), hit.line.box.page in under))  # fmt: skip
            if hit.unmeasured or (field in _UNMEASURED_LABEL and _UNMEASURED_LABEL[field].match(hit.label_text)):
                for r in got:
                    r.method += UNMEASURED
            if hit.unmeasured:
                for r in got:
                    r.method += TAKEN_OFF  # the net after a commission (``_net_of_commission``)
            if hit.weak:
                for r in got:
                    r.method = "weak-" + r.method  # measured apart: never on a real label's record
            if hit.fallback:
                fallback += got
                continue
            if field == "other_charges" and _DISCOUNT.match(plain(hit.label_text)):
                for r in got:
                    r.value = -abs(r.value)  # a discount lowers the total, however it is printed
                    discounts.append(r)
                    if _PREPAYMENT.match(plain(hit.label_text)):
                        r.method += PREPAID
            if field in _TAX_FIELDS:
                _two_taxes_named(hit, got, shared)
            if field == "invoice_number" and any(r.method.endswith("label-inline") for r in got):
                dated = _dated_number(hit, page_lines.get(hit.line.box.page, []))
                if dated:
                    number_dates.append(dated)
            readings += got
        cands[field] = readings or fallback  # "Receipt Date" only when no other date label reads a value
    unlabelled = number_dates + _stamped_dates(layout) + _title_dates(layout)
    if not cands.get("invoice_date") and not unlabelled:
        unlabelled = _letter_dates(layout)
    labelled = cands.get("invoice_date") or []
    if labelled and unlabelled:
        # A date read with no label of its own ranks below every labelled one: "Invoice # 20417 dated 2026-08-15" in
        # a credit note's body, a receipt's stamp, a date beside the title are not over "Date: 2026-10-01".
        below = 0.5 * min(r.score for r in labelled)
        for r in unlabelled:
            r.score = min(r.score, below)
    cands.setdefault("invoice_date", []).extend(unlabelled)
    if not cands.get("payment_terms"):
        # "Due Date: Upon Receipt" (no date): the terms, printed where the due date goes.
        for hit in hits.get("due_date", []):
            terms = _value_reading("payment_terms", hit.line, hit.end, 0.95 * hit.strength, "label-inline")
            if terms and terms.value == "Due on receipt":
                cands.setdefault("payment_terms", []).append(terms)
    if not cands.get("payment_terms"):
        # Terms printed only in a note ("... Payable on receipt."): weaker than a labelled value, so a person confirms.
        for line in (ln for page in by_page.values() for ln in page):
            m = _ON_RECEIPT.search(line.text)
            terms = _value_reading("payment_terms", line, m.start(), 0.6, "label-inline") if m else None
            if terms:
                cands.setdefault("payment_terms", []).append(terms)
                break
    if not cands.get("payment_terms"):
        cands["payment_terms"] = _terms_sentences(lines)
    if not cands.get("due_date"):
        cands["due_date"] = _due_sentences(lines)
    if not cands.get("po_number") and by_page:
        cands["po_number"] = _po_mentions(by_page[min(by_page)]) or _po_as_your_reference(by_page, under)
    if credit_printed_positive(layout):
        stated = not _credit_titled(layout)  # a credit only by a sentence of its body: a person confirms the sign
        for field in AMOUNT_FIELDS:
            for r in cands.get(field, []):
                r.value = -r.value if r.value else r.value
                if stated:
                    r.method += UNMEASURED
    elif discounts and _negative_totals(cands):
        # A credit note printed with negative totals ("Positionssumme -7,90") and its discount as printed (0,23): the
        # discount lowers the credit, it is added to it.
        for r in discounts:
            r.value = abs(r.value)
    # Totals: the lowest "total" on the last page with one is usually the invoice total.
    if cands.get("grand_total"):
        last_page = max(r.boxes[0].page for r in cands["grand_total"] if r.boxes)
        for r in cands["grand_total"]:
            if r.boxes and r.boxes[0].page == last_page:
                r.score = min(1.0, r.score + 0.02 * r.boxes[0].cy)
    # Reading order breaks ties: earlier pages and higher on the page first for header fields.
    for field in ("invoice_number", "invoice_date", "po_number", "due_date"):
        for r in cands.get(field, []):
            if r.boxes:
                r.score -= 0.03 * (r.boxes[0].page - 1) + 0.01 * r.boxes[0].cy
    cands.setdefault("invoice_number", []).extend(_glued_title_numbers(layout))
    cands.update(_registration_numbers(layout))
    _settle_pst_or_qst(cands, plain(layout.text()))
    cands["vendor_name"] = _vendor_names(layout)
    currency = currency_evidence(layout.text())
    if currency:
        # Several codes and none clearly the invoice's: its own evidence pattern, so it is not calibrated as sure.
        method = "pattern" if currency[1] >= 0.8 else "pattern-several-codes"
        cands["currency"] = [Reading("currency", currency[0], currency[0], [], currency[1], method)]
    elif "$" in layout.text() and _us_supplier(layout):
        # Dollars from a supplier in the US, with nothing Canadian about it: US dollars. Never printed so, so a person
        # checks it (``UNMEASURED``): a Canadian supplier's "$" is Canadian dollars.
        cands["currency"] = [Reading("currency", "USD", "$", [], 0.8, "us-supplier" + UNMEASURED)]
    items = read_line_items(layout)
    cands.setdefault("tax_total", []).extend(_us_tax_rows(cands, by_page, items, under))
    line_sum = round(sum(i.amount for i in items if i.amount is not None), 2) if items else None
    cands = _solved_totals(cands, line_sum, items, hits, layout)
    _tax_named_by_page(cands, plain(layout.text()))
    if not _us_vendor(layout):  # (a US supplier's is said to be a foreign tax: read as it was)
        _two_taxes_together(cands, shared)
    for field, readings in cands.items():
        readings.sort(key=lambda r: -r.score) if field not in AMOUNT_FIELDS else None
        cands[field] = _dedupe(readings)
    return cands


# A US state's, county's or city's sales tax on a row of its own (plain text): "Spokane County Sales Tax 0.5%", "City of
# Spokane Sales Tax", "State Tax 6.5%", "Transit District Tax" (B-2870). No label wherever a line starts with it: a line
# item says the same words ("City of Vancouver tax certificate", "Local tax services", B-2874).
_US_TAX_ROW = re.compile(
    r"(?:(?:city|county|town|village)\s+of\s+(?:[a-z.]+\s+){1,3}|(?:[a-z.]+\s+){0,2}(?:state|county|city|parish|borough"
    r"|local)\s+|(?:transit|special)\s+(?:district\s+)?)(?:sales\s*(?:and\s*use\s*|&\s*use\s*)?)?tax\b"
)
_RATE = re.compile(r"\d{1,2}(?:[.,]\d{1,4})?\s*%")


def _at(r: Reading) -> tuple[float, ...]:
    """Where a reading's value is printed (its first box), or the reading itself when it has none."""
    b = r.boxes[0] if r.boxes else None
    return (b.page, round(b.x0, 4), round(b.y0, 4)) if b else (id(r),)


def _us_tax_row(line: Line, lines: list[Line]) -> bool:
    """``line`` is a US sales tax's row: its label (``_US_TAX_ROW``), an amount at its right."""
    return bool(_US_TAX_ROW.match(plain(line.text))) and any(
        looks_like_money(_RATE.sub(" ", ln.text)) for ln in _right_of(lines, line)
    )


def _us_tax_rows(cands: dict[str, list[Reading]], by_page: dict[int, list[Line]], items: list[LineReading],
                 under: set[int]) -> list[Reading]:  # fmt: skip
    """The tax total's readings of a US invoice's state, county and city sales tax rows (``_US_TAX_ROW``), for the
    solver to add up (``totals._rows_summed``): only in the totals block, under a subtotal read and on no line item's
    row, each at the left of one amount alone on its row (B-2870, B-2874); one a label read already ("WA State Sales
    Tax") is not read twice. With no subtotal read, two such rows or more leave the total tax to a person (B-4153)."""
    subtotals = [r.boxes[0] for r in cands.get("subtotal", []) if r.boxes]
    if not subtotals and sum(_us_tax_row(ln, lines) for lines in by_page.values() for ln in lines) > 1:
        for r in cands.get("tax_total", []):  # a state's tax beside a county's, not added up: not the whole for sure
            r.method += UNMEASURED
    rows = [b for item in items for b in item.boxes]
    read = {_at(r) for r in cands.get("tax_total", []) if r.boxes}
    out: list[Reading] = []
    for page, lines in by_page.items():
        top = min((b.cy for b in subtotals if b.page == page), default=None)
        for line in lines if top is not None else ():
            text, at = plain_with_offsets(line.text)
            m = _US_TAX_ROW.match(text)
            if not m or line.box.cy <= top or any(b.page == page and b.y0 <= line.box.cy <= b.y1 for b in rows):
                continue
            end = at[m.end()]
            rest = _RATE.sub(" ", line.text[end:])  # (its rate is no amount: "State Tax @ 6.50%")
            amounts = [ln for ln in _right_of(lines, line) if looks_like_money(_RATE.sub(" ", ln.text))]
            if len(amounts) + looks_like_money(rest) != 1:
                continue
            hit = _LabelHit("tax_total", line, 0.85, end, line.text[:end])
            out += [r for r in _labelled([hit], lines, page in under) if _at(r) not in read]
    return out


def _solved_totals(
    cands: dict[str, list[Reading]],
    line_sum: float | None,
    items: list[LineReading],
    hits: dict[str, list[_LabelHit]],
    layout: DocLayout,
) -> dict[str, list[Reading]]:
    """``_solve_totals``, then every total held to check (``TAKEN_OFF``) when a deposit, a prepayment or a holdback is
    printed, before or after a printed total: the totals may add up without it, and it is dropped, but whether the
    total before or after it is posted is still AP's call (D-47). Not a line item's own words ("Holdback release -
    Phase 1"), nor a row of nothing taken off ("Holdback 0.00"). So is a total over a smaller amount to pay, whatever
    the words between them (``_less_to_pay``). Last, the taxes beside the supplier's number that these totals prove
    (``_taxes_proven``). A progress billing that adds up has its own totals (``_progress_totals``)."""
    rows = [b for item in items for b in item.boxes]
    taken_off = any(
        TAKEN_OFF in r.method
        and abs(r.value or 0) >= 0.005
        and not any(r.boxes and b.page == r.boxes[0].page and b.y0 <= r.boxes[0].cy <= b.y1 for b in rows)
        for r in cands.get("other_charges", [])
    )
    # "Amount Payable" repeating the total another label gives is that total: it is not read by the new words alone.
    known = {r.value for r in cands.get("grand_total", []) if UNMEASURED not in r.method}
    cands["grand_total"] = [
        r
        for r in cands.get("grand_total", [])
        if UNMEASURED not in r.method or TAKEN_OFF in r.method or r.value not in known
    ]
    cands = _solve_totals(cands, line_sum)
    progress = _progress_totals(cands, layout)
    if not progress:
        _net_of_holdback(cands, layout)
    if (
        progress
        or taken_off
        or _less_to_pay(cands, hits, layout)
        or any(TAKEN_OFF in r.method for r in cands.get("other_charges", []))
    ):
        for r in cands.get("grand_total", []):
            if TAKEN_OFF not in r.method:
                r.method += TAKEN_OFF
    _taxes_proven(cands, hits, list(layout.lines()), -1 if credit_printed_positive(layout) else 1)
    return cands


_HOLDBACK_ROW = re.compile(rf"{HELD_BACK}|(?<![a-z]){HOLDBACK}(?![a-z])")


def _net_of_holdback(cands: dict[str, list[Reading]], layout: DocLayout) -> None:
    """The subtotal read is what is left after a holdback, by the page's own rows ("Total this claim 94,968.58 |
    Holdback - 10% (9,496.86) | Net amount 85,471.72"), on a billing ``progress`` could not add up: not the work
    billed, so a person checks it (``TAKEN_OFF``), as the total is."""
    net = next(iter(cands.get("subtotal", [])), None)
    if net is None or TAKEN_OFF in net.method:
        return
    printed, held = set(), set()
    for row in layout_rows(layout):
        amounts = {round(abs(value), 2) for value, _a, _b in find_amounts(row)}
        printed |= amounts
        if _HOLDBACK_ROW.search(plain(row)):
            held |= amounts
    if any(h and round(abs(net.value) + h, 2) in printed for h in held):
        net.method += TAKEN_OFF


_TO_PAY = re.compile(
    r"(?:invoice\s*)?(?:(?:total|net)\s*)?(?:(?:amount|balance)\s*)?(?:due|payable|owing)|please\s*(?:pay|remit)|"
    r"pay\s*this\s*amount|(?:solde|montant|total|somme)\s*(?:du|a\s*payer)"
)

# "Amount due if paid by 15 December 257.25": the terms' price, not what is left to pay.
_ON_TERMS = re.compile(r"\s*[(,]?\s*(?:if|by|before|within|after|si|avant|apres)(?![a-z])")


def _less_to_pay(cands: dict[str, list[Reading]], hits: dict[str, list[_LabelHit]], layout: DocLayout) -> bool:
    """The page asks for less than the total read: "Total 262.50 | Advance paid 62.50 | Amount Payable 200.00", whatever
    the words of what was taken off. Paid at the total, it is paid twice. ("Total payable in USD" on a Canadian invoice
    is the total converted: ``currency_check``. A row of the net, the tax and the total, "Total due 1,000.00 130.00
    1,130.00", asks for its last amount.)"""
    total, *others = cands.get("grand_total") or [None]
    if total is None:
        return False
    said = [r.value for r in cands.get("currency", [])[:1]]
    asked = [h.line.box for h in hits.get("grand_total", [])
             if _TO_PAY.match(plain(h.label_text)) and not _ON_TERMS.match(plain(h.line.text[h.end :]))
             and _codes_in_order(h.line.text.upper()) in ([], said)]  # fmt: skip
    return any(0.005 <= r.value <= total.value - 0.005 and r.boxes and any(
        b.page == r.boxes[0].page and b.y0 <= r.boxes[0].cy <= b.y1 and b.x0 < r.boxes[0].x1 for b in asked)
        and not _net_of_its_row(r, total.value, layout) for r in others)  # fmt: skip


def _net_of_its_row(r: Reading, total: float, layout: DocLayout) -> bool:
    """``r`` starts a row's amounts that add up to the ``total`` printed last on it: its net, then the taxes."""
    box = r.boxes[0]
    row = sorted((w for page in layout.pages if page.number == box.page for w in page.words
                  if box.y0 <= w.box.cy <= box.y1 and w.box.x0 >= box.x0 - 0.002), key=lambda w: w.box.x0)  # fmt: skip
    values = [v for v, _a, _b in find_amounts(" | ".join(w.text for w in row))]
    return len(values) > 2 and abs(values[-1] - total) < 0.005 and abs(sum(values[:-1]) - total) < 0.011


def _progress_totals(cands: dict[str, list[Reading]], layout: DocLayout) -> bool:
    """The totals of a progress billing that holds part of it back and adds up as printed (``progress``), first in
    ``cands``: the work this period the subtotal, its taxes, and the total before the holdback, as the coding takes
    them (D-274); of one worked out to date, the net it bills and its amount due. Whatever the solver chose adds up
    another way: the net after the holdback a subtotal, the work a total. Each where it is printed; a total printed
    nowhere has no box. Whether it is one."""
    billing = billed_totals(layout)
    if billing is None or credit_printed_positive(layout):
        return False
    said = {"subtotal": billing["subtotal"], "grand_total": billing["grand_total"],
            **{f"{name.lower()}_amount": tax for name, tax in billing["taxes"].items()}}  # fmt: skip
    for field in ("subtotal", *_TAX_FIELDS, "other_charges", "grand_total"):
        if field not in said:
            cands[field] = []  # (it adds up without: a tax it does not print, the holdback)
            continue
        value, read = said[field], cands.get(field, [])
        first = next((r for r in read if abs(r.value - value) < 0.005), None) or _printed_as(field, value, layout)
        cands[field] = [first, *[r for r in read if r is not first]]
    return True


def _printed_as(field: str, value: float, layout: DocLayout) -> Reading:
    """The reading of an amount a progress billing's rows say, where the page prints it last."""
    for line in reversed(list(layout.lines())):
        for amount, a, b in _amounts_in(line.text):
            if abs(abs(amount) - abs(value)) < 0.005 and looks_like_money(line.text[a:b]):
                words = _span_words(line, a, b)
                return Reading(field, value, line.text[a:b].strip(), _boxes(words), 0.8 * _min_conf(words),
                               "progress" + UNMEASURED)  # fmt: skip
    return Reading(field, value, f"{value:,.2f}", [], 0.6, "progress" + UNMEASURED)


# Terms printed as a sentence with no label (plain text): "15 days from date of invoice.", "15 jours suivant la date de
# la facture.", "Payment is due within 45 days", "Please remit payment upon receipt", "Zahlbar innerhalb 30 Tagen
# netto", "14 Tage netto", "2% Skonto", "Die Rechnung ist sofort fällig". Days in a sentence about something else
# ("discrepancies must be reported within 90 days of the invoice date") are not: the sentence starts with the days,
# or says the payment is due within them.
_TERMS_SENTENCE = re.compile(
    r"^\W*(?:net\s*)?\d{1,3}\s*(?:days?|jours?)\s*(?:nets?\s*)?(?:from|after|of|suivant|apres|a\s*compter\s*de)\s*(?:the\s*|la\s*)?"
    r"(?:date\s*(?:of|de)\s*(?:the\s*|la\s*)?)?(?:invoice|factur)"
    r"|(?:payable|due|payment\s*(?:is\s*)?(?:due|required)|pay\s*in\s*full|paiement)\s*(?:in\s*full\s*)?(?:within|dans\s*les|sous)"
    r"\s*\d{1,3}\s*(?:days?|jours?)|payable\s*a\s*\d{1,3}\s*jours"
    r"|remit\s*payment\s*(?:up)?on\s*receipt"
    r"|zahlbar\s*(?:innerhalb|binnen)\s*(?:von\s*)?\d{1,3}\s*tag|(?<![a-z\d])\d{1,3}\s*tag(?:en|e)\s*(?:rein\s*)?netto"
    r"|\d(?:[.,]\d{1,2})?\s*%\s*skonto|skonto\w*\s*:?\s*\d(?:[.,]\d{1,2})?\s*%"
    r"|zahlbar\s*sofort|sofort\s*(?:zahlbar|fallig)|ist\s*sofort\s*fallig"
)  # fmt: skip

# Where a sentence ends: ".", "!", "?" or ";" (a full stop between two digits is a date's or an amount's).
_SENTENCE_END = re.compile(r"[!?;]|\.(?!\d)|(?<!\d)\.")

# A sentence about something other than paying the invoice: its days are a warranty's, a claim's, a return's, a
# holdback's, a statement's or an interest charge's (plain text).
_NOT_TERMS = re.compile(
    r"warrant|guarant|garanti|return|retour|claim|reclamation|holdback|retenue|completion|achevement|dispute|"
    r"discrepanc|restocking|statement|releve|valid|einwand|beanstand"
)

# Interest or late charges: a sentence that starts with the days and speaks of them counts the days to the charge.
_LATE_WORDS = re.compile(r"interest|interet|zinsen|per\s*month|par\s*mois|overdue|late|retard|souffrance|past\s*due")


def _sentences(text: str) -> list[tuple[int, int]]:
    starts = [0] + [m.end() for m in _SENTENCE_END.finditer(text)]
    return list(zip(starts, [*starts[1:], len(text)], strict=True))


def _terms_sentences(lines: list[Line]) -> list[Reading]:
    """The terms in the first sentence on the invoice that states them, read for a person to check: one reading, or
    none when two sentences state different terms. A discount stated in the sentence before or after belongs to
    them."""
    from ..normalize import normalize_value

    found: list[Reading] = []
    for line in lines:
        text, at = plain_with_offsets(line.text)
        spans = _sentences(text)
        for k, (a, b) in enumerate(spans):
            sentence = text[a:b].strip()
            m = _TERMS_SENTENCE.search(sentence)
            if not m or _NOT_TERMS.search(sentence):
                continue  # "90 days from date of invoice: warranty", "Holdback of 10% is payable within 60 days..."
            if m.start() == 0 and sentence[:1].isdigit() and _LATE_WORDS.search(sentence):
                continue  # "30 days from date of invoice, interest at 2% per month is charged"
            near = [text[x:y].strip() for x, y in spans[max(k - 1, 0) : k] + spans[k + 1 : k + 2]]
            discount = next((x for x in near if _DISCOUNT_SENTENCE.match(x)), "")
            value = _terms(f"{sentence.rstrip('.')}. {discount}" if discount else sentence)
            if value:
                words = _span_words(line, at[a], at[b])
                method = "sentence" + UNMEASURED + (PART_OF_TERMS if _DEPOSIT.search(sentence) else "")
                found.append(Reading("payment_terms", value, line.text[at[a] : at[b]].strip(), _boxes(words),
                                     0.6 * _min_conf(words), method))  # fmt: skip
    values = {normalize_value("payment_terms", r.value) for r in found}
    return found[:1] if len(values) == 1 else []


# A PO label inside a line, after other words (plain text): "York University Purchase Order Number: PO12345" (OCR may
# glue it: "UniversityPurchaseOrderNumber:PO12345"), "Rechnung gemäß Bestellung Nr. 2013-471331 vom 01.03.2013". With
# its "number", so "PO Box" and a "purchase order" in a sentence are not.
_PO_MENTION = re.compile(
    r"(?:purchase\s*order|(?<![a-z])p(?:\.|\s?/)?\s?o\.?)\s*(?:number|no(?![a-z])\.?|#|n\s?°)\s*[:#]?"
    r"|(?<![a-z])bestell(?:ung)?\s*-?\s*(?:nr(?![a-z])\.?|nummer)\s*[:#]?"
    r"|(?<![a-z])bon\s*de\s*commande\s*(?:n\s?[o°]|numero)(?![a-z])\.?\s*[:#]?"
)

# "Your reference" / "Votre référence", "Customer Ref.", "Réf. client", "V/Réf.": the customer's order number is often
# given so, but it may be another reference of the customer's. Read only when no PO label gives one.
_YOUR_REFERENCE = re.compile(
    r"(?:(?:your|votre|customer|cust\.?|client)\s*|v\s?/\s?)ref(?:erence)?(?![a-z])\.?(?:\s*(?:no\b\.?|#|number))?"
    r"|ref(?:erence)?\.?\s*(?:du\s*)?(?:client|customer)(?![a-z])"
)

_ASKS_FOR_PO = re.compile(
    r"(?:quote|reference|indicate|include|mention|show|rappeler|indiquer)\s*(?:the\s*|your\s*|our\s*|this\s*|le\s*|votre\s*)?$"
)

_PHONE_SHAPE = re.compile(r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}")


def _a_plain_po(r: Reading) -> bool:
    """A number read for the PO without a PO label: one token, not a phone number ("call 416-555-1212")."""
    value = str(r.value)
    return not re.search(r"\s", value) and not _PHONE_SHAPE.search(value) and not _looks_like_phone_or_postal(value)


def _po_mentions(page_lines: list[Line]) -> list[Reading]:
    """The PO named mid-line on the first page, for a person to check; none when two different ones are (the order
    of each line item: "* Bestellung Nr. ORDER84359 Zeile 1")."""
    from ..normalize import normalize_value

    found = []
    for line in page_lines:
        text, at = plain_with_offsets(line.text)
        for m in _PO_MENTION.finditer(text):
            if m.start() == 0 or _ASKS_FOR_PO.search(text[: m.start()]):
                continue  # a label starting its line (read as one), or "Please quote PO number ... with payment"
            got = _value_reading("po_number", line, at[m.end()], 0.55, "mention" + UNMEASURED)
            if got and _a_plain_po(got):
                found.append(got)
    return found[:1] if len({normalize_value("po_number", r.value) for r in found}) == 1 else []


def _po_as_your_reference(by_page: dict[int, list[Line]], under: set[int]) -> list[Reading]:
    """The customer's reference read as the PO, for a person to check; none when two different ones are printed."""
    from ..normalize import normalize_value

    found = []
    for page, page_lines in by_page.items():
        for line in page_lines:
            text, at = plain_with_offsets(line.text)
            m = _YOUR_REFERENCE.match(text)
            if m:
                hit = _LabelHit("po_number", line, 0.6, at[m.end()], text[: m.end()])
                for r in _labelled([hit], page_lines, page in under):
                    if _a_plain_po(r):
                        r.method += UNMEASURED
                        found.append(r)
    return found[:1] if len({normalize_value("po_number", r.value) for r in found}) == 1 else []


# A due date stated in a sentence (plain text): "Bitte überweisen Sie bis zum 09.06.2014", "Zahlbar innerhalb 30 Tagen
# netto bis 04.04.2013" (the net amount's date: not the discount's "3% Skonto ... bis 15.03.2013"), "Payment is due by
# October 15, 2026", "Payable avant le 15 octobre 2026". The date follows the words, in the same sentence.
_DUE_SENTENCE = re.compile(
    r"(?:netto|ohne\s*(?:abzug|abschlag))\s*bis\s*(?:zum\s*)?"
    r"|(?:uberweisen|zahlen|begleichen)\s*sie\s*(?:[a-z]+\s*){0,3}?bis\s*(?:zum\s*)?"
    r"|(?:payment|amount|balance|total)\s*(?:is\s*)?due\s*(?:on|by)\s*|please\s*pay\s*(?:on\s*or\s*)?(?:by|before)\s*"
    r"|(?:payable|a\s*payer)\s*(?:avant|au\s*plus\s*tard)\s*(?:le\s*)?"
)  # fmt: skip

# A date in such a sentence that is not the one to pay by: a balance as of a day, a discount's deadline, a delivery,
# a later charge.
_NOT_DUE = re.compile(
    r"as\s*of|on\s*account|discount|escompte|rabatt|deliver|livraison|interest|interet|after|apres|through|"
    r"until|valid|service|quote"
)


def _due_sentences(lines: list[Line]) -> list[Reading]:
    """The due date a sentence on the invoice states, for a person to check; none when two sentences state different
    ones."""
    found = []
    for line in lines:
        text, at = plain_with_offsets(line.text)
        for a, b in _sentences(text):
            sentence = text[a:b]
            if _NOT_DUE.search(sentence):
                continue
            for m in _DUE_SENTENCE.finditer(sentence):
                dates = parse_dates(line.text[at[a + m.end()] : at[b]], prefer_day_first=_DAY_FIRST.get())
                if not dates or dates[0][1] > 2:
                    continue  # the date must follow the words, before the sentence ends ("due by the 15th. Next...")
                got = _value_reading("due_date", line, at[a + m.end()], 0.6, "sentence" + UNMEASURED)
                if got:
                    found.append(got)
    return found[:1] if len({r.value for r in found}) == 1 else []


def _negative_totals(cands: dict[str, list[Reading]]) -> bool:
    """The subtotal and total read are printed negative (a credit note's)."""
    tops = [r.value for f in ("subtotal", "grand_total") for r in cands.get(f, [])[:2] if r.value]
    return bool(tops) and all(v < 0 for v in tops)


def _settle_pst_or_qst(cands: dict[str, list[Reading]], text: str) -> None:
    """An amount under a "PST/QST" (or "TVP/TVQ") label is the QST when the supplier prints a QST registration number
    and no PST one, and the PST the other way round. Otherwise both stay proposed, marked ``EITHER_TAX``: the totals
    solver picks one by its rate, and it is never verified."""
    either = {f: [r for r in cands.get(f, []) if EITHER_TAX in r.method] for f in ("pst_amount", "qst_amount")}
    if not either["pst_amount"] and not either["qst_amount"]:
        return
    qst = bool(cands.get("qst_registration_number")) or bool(_QST_REG.search(text))
    pst = bool(cands.get("pst_registration_number")) or bool(_PST_REG.search(text))
    if qst == pst:
        return
    keep, drop = ("qst_amount", "pst_amount") if qst else ("pst_amount", "qst_amount")
    cands[drop] = [r for r in cands.get(drop, []) if EITHER_TAX not in r.method]
    for r in either[keep]:
        r.method = r.method.replace(EITHER_TAX, "")


def _dedupe(readings: list[Reading]) -> list[Reading]:
    """One reading per distinct value (the best one), keeping order."""
    from ..normalize import normalize_value

    seen: dict[object, Reading] = {}
    out = []
    for r in readings:
        key = normalize_value(r.field, r.value)
        if key in seen:
            seen[key].score = min(1.0, max(seen[key].score, r.score) + 0.02)  # printed twice, read twice
            continue
        seen[key] = r
        out.append(r)
    return out
