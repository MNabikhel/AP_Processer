# ruff: noqa: E501  (label and pattern tables read best one per line)
"""What every part of the rule reader shares: words, number shapes and small helpers."""

from __future__ import annotations

import functools
import re
import unicodedata

from ...core.schema import _US_NAMES
from ..types import (
    TAKEN_OFF,
    Line,
)


def plain(text: str) -> str:
    """Lowercase, accents off, OCR's "·" a space. Called thousands of times per invoice on the same few hundred lines:
    plain ASCII (most of an invoice) is only lowercased, the rest remembered."""
    if text.isascii():
        return text.lower()
    return _plain(text)


@functools.lru_cache(maxsize=16384)
def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text).replace("·", " ")  # OCR reads a space as "·"
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


# Words spelled as printed: a PDF's text layer, and a page reader's transcription (it writes words apart and
# whole). OCR's slips (a label glued to its value, O read as 0) are undone only in the other words.
_AS_PRINTED = ("text", "vlm")

# A field's label: "Order No.", "Quotation No.", "Delivery Date", "Numero de compte"; a table header.
_LABEL_SHAPE = re.compile(
    r"^(?:[a-z.'/]+\s*){1,3}(?:no\.?|n°|#|date|id|number)\s*:?$|^(?:numero|no|n°)\s+d[e']|"
    r"\b(?:description|designation|qty|quantite|quantity)\b"
)

_TAX_FIELDS = ("gst_amount", "hst_amount", "pst_amount", "qst_amount")

# "13% on $1,000.00", "5 % sur 1 000,00 $", "13% of 1,000.00" (never the "of" of "includes HST of 130.00")
_TAX_BASE = re.compile(r"(?i)(?:\b(?:on|sur)|%\s*of)\s*\$?\s*$")

# The headings of a supplier's order columns: what was shipped (billed), what was ordered, what is still to come ("QTY
# SHP", "Shipped", "Qté expédiée"; "QTY ORD", "Ordered"; "B/O", "Back Ord."). Not a label: "Shipped via", "Ordered by".
_QTY_WORD = r"(?:qty|quantity|qte|quantite)\.?\s*"
_NOT_A_LABEL = r"(?![a-z0-9])\.?(?!\s*(?:via|to|from|by|on|date|per|a|par|le)\b|\s*[:#])"
_SHIPPED_HEAD = re.compile(
    rf"^(?:{_QTY_WORD}(?:shipped|shpd|shp|ship|delivered|del|invoiced|inv|billed|livree?|expediee?|facturee?)"
    rf"|(?:shipped|ship|shp|delivered|invoiced|billed)\s*(?:qty|quantity)|shipped|shpd|expediee?s?|livree?s?){_NOT_A_LABEL}"
)
_ORDERED_HEAD = re.compile(
    rf"^(?:{_QTY_WORD}(?:ordered|ord|order|commandee?|cmdee?)|(?:ordered|ord|order)\s*(?:qty|quantity)|ordered"
    rf"|commandee?s?|cmdee?s?){_NOT_A_LABEL}"
)
_BACK_ORDER_HEAD = re.compile(
    rf"^(?:{_QTY_WORD})?(?:b\s*/\s*o|back\s*-?\s*ord(?:ered|ers?)?|bko|en\s*souffrance)(?:\s*(?:qty|quantity))?{_NOT_A_LABEL}"
)

_HEAD = {
    "description": re.compile(r"^(description|desc\.?|item|article|details|designation|produit|service|libelle|particulars|(?:product|material)(?:\s*desc(?:ription|\.)?)?(?=\s*(?:$|/|\(|code|no\b|number|#|name|u\s*/\s*m|uom|um\b|qty|unit|price)))"),
    "quantity": re.compile(rf"{_SHIPPED_HEAD.pattern}|{_ORDERED_HEAD.pattern}|^(qty|quantity|qte|quantite|qte\.|units?|hrs?|hours|heures|pcs|pieces|lit(?:re|er)s)\b"),
    "unit_price": re.compile(r"^(unit\s*price|price|rate|unit\s*cost|net\s*price|(?:your|net\s*unit)\s*price|prix(\s*unit(?:aire|\.)?)?|taux|p\.?u\.?|cost)(?![a-z0-9])"),
    "amount": re.compile(r"^(amount|total(?!\s*(?:(?:work\s*)?(?:completed|billed|earned)|previous|contract|to\s*date))(?:\s*price)?|montant|line\s*total|ext(?:ended)?\.?\s*(?:price|amount)?|extension|net\s*(?:worth|amount|value)|value|valeur|prix\s*total|fees|honoraires|frais)\b"),
}  # fmt: skip

# A line table's amount before tax under a heading that says so ("Net", "Excl. tax", "Before tax", "Pre-tax", "Montant
# HT", "Subtotal"), and its amount with the tax in it ("Incl. tax", "After tax", "Gross", "Montant TTC"): beside a tax
# column the first is the line's amount, never the second (B-2106).
_BEFORE_TAX_WORDS = (r"(?:excl(?:uding|\.)?\s*(?:of\s*)?tax(?:es)?|before\s*tax(?:es)?|pre-?\s*tax|hors\s*taxes?|"
                     r"avant\s*taxes?|h\.?t\.?)")  # fmt: skip
_WITH_TAX_WORDS = (r"(?:incl(?:uding|\.)?\s*(?:of\s*)?tax(?:es)?|after\s*tax(?:es)?|with\s*tax(?:es)?|"
                   r"taxes?\s*incl(?:uded|uses|\.)?|t\.?t\.?c\.?)")  # fmt: skip
_AMOUNT_WORD = r"(?:amount|montant|total|prix|price|line\s*total)"
_PRETAX_HEAD = re.compile(rf"^(?:net(?:\s*(?:amount|total))?|(?:{_AMOUNT_WORD}\s*)?{_BEFORE_TAX_WORDS}|sub\s*-?\s*total|"
                          rf"sous\s*-?\s*total)\s*:?$")  # fmt: skip
_TAXED_HEAD = re.compile(rf"^(?:(?:{_AMOUNT_WORD}\s*)?{_WITH_TAX_WORDS}|gross(?:\s*(?:amount|total))?)\s*:?$")

# A state and ZIP code after a city, a comma or at the start of a line ("Seattle, WA 98101", "Boise ID 83702", "WA
# 98101"); not after a label: "Order ID 77812", "Store IN 46204", "Cust. ID 10045" (B-2785) are a label's numbers,
# not Idaho or Indiana.
_ID_LABEL_WORDS = (
    "order|vendor|supplier|store|job|ticket|customer|cust|client|account|acct|member|employee|tax|ref|reference|batch|"
    "lot|work|purchase|transaction|tracking|user|invoice|inv|document|doc|file|case|project|contract|site|location|"
    "unit|item|product|part|serial|payment|po|no|number|box|route|shipment|delivery|quote|receipt|confirmation"
)

_US_ADDRESS = re.compile(
    r"(?:^\s*|,\s*|(?<![A-Za-z])(?!(?i:" + _ID_LABEL_WORDS + r")[.:#]?\s)[A-Za-z][A-Za-z.'-]*\s+)"
    r"(?:A[LKZR]|C[AOT]|D[CE]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[AT]|W[AIVY])"
    r"\s+\d{5}(?:-\d{4})?\b"
    # A state spelled out after its city's comma: "Buffalo, New York 14202", "Cupertino, California 95014".
    r"|,\s*(?i:"
    + "|".join(r"\s+".join(name) for name in _US_NAMES if len(" ".join(name)) > 3)
    + r"),?\s+\d{5}(?:-\d{4})?\b",
    re.M,
)


def us_address(text: str) -> bool:
    """``text`` holds a US address's state and ZIP code (``offline_coder.provinces`` reads the supplier's with it)."""
    return bool(_US_ADDRESS.search(text))


PREPAID = TAKEN_OFF  # a payment made before the invoice, taken off its total

# A progress billing's words (plain text), for its labels here and in ``progress`` and ``schedule``. A percent as a
# label prints it: "10%", "(10 %)".
PCT = r"\(?\s*\d{1,2}(?:[.,]\d{1,2})?\s*%\s*\)?"
HOLDBACK = r"(?:holdback|hold\s*back|retainage|retention|retenue(?:\s*de\s*garantie)?)"
# Held back until the work is done: "Less 10% holdback", "Lien holdback 10%", "Less: 10% Statutory Holdback", "Retenue
# 10 %", "Less 10% HB". Not what is held so far ("Holdback retained to date"), nor one paid out ("Holdback release").
HELD_BACK = (rf"(?:(?:(?:less|moins|minus|deduct)\s*:?\s*)?(?:{PCT}\s*)?(?:(?:current|new|statutory|legal|deficiency|maintenance|warranty|"
             r"(?:(?:builder|construction|mechanic)s?\s*['’]?\s*s?\s*)?lien|construction|contract)\s*)*"
             rf"(?:{PCT}\s*)?{HOLDBACK}(?!\s*(?:(?:retained|withheld|held)\s*)?(?:to\s*date|releas|invoice|payable|"
             r"receivable|balance|a\s*ce\s*jour))(?:\s*(?:retained|withheld|deducted|held))?"
             rf"|(?:less\s*:?\s*)?{PCT}\s*h\s*/?\s*b(?![a-z]))")  # fmt: skip
# This billing's own, not the contract's nor the work's to date: "this period", "current billing".
THIS_PERIOD = r"(?:this|current)\s*(?:period|claim|billing|application|draw|month|estimate|certificate)"
# "Work completed this period" with nothing but its amount after it: a claim's subtotal, or a line's own words.
WORK_THIS_PERIOD = rf"(?:value\s*of\s*)?work\s*(?:completed|performed|done)\s*{THIS_PERIOD}(?=[\s:$]*(?:[\d(]|$))"


def _table_header_line(line: Line, page_lines: list[Line]) -> bool:
    """The line is a column heading of a line-item table (two or more other headings beside it; beside the
    description's or the quantity's, a heading that says before or after tax is one too: "Description | Before tax |
    Tax | After tax", whose "Tax" is no label of the invoice's tax)."""
    others = worded = 0
    table = False
    for other in page_lines:
        if other is not line and abs(other.box.cy - line.box.cy) < 0.006:
            p = plain(other.text).strip()
            if any(rx.match(p) for rx in _HEAD.values()):
                others += 1
                table = table or bool(_HEAD["description"].match(p) or _HEAD["quantity"].match(p))
            elif _PRETAX_HEAD.match(p) or _TAXED_HEAD.match(p):
                worded += 1
    return others >= 2 or (table and others + worded >= 2)


def plain_with_offsets(text: str) -> tuple[str, list[int]]:
    """``plain(text)`` and, for each of its characters, where it comes from in ``text`` (one more for the end): "½",
    "™" and "…" are one character in ``text`` and several in ``plain(text)``."""
    out, index = [], []
    for i, ch in enumerate(text):
        p = plain(ch)
        out.append(p)
        index += [i] * len(p)
    return "".join(out), [*index, len(text)]
