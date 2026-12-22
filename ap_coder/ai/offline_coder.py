"""Coding an invoice with no AI model: the capture reader's header and lines, coded from memory.

When neither LM Studio nor Azure OpenAI is available, an invoice still gets a full proposal: every header
field and line as the local reader found them (capture, with its own confidence), each line's GL account
from what AP approved before for this vendor and these words (``suggest.suggest_gl``), the vendor master's
default account, and fixed coding rules (applied later by the pipeline). Nothing is guessed: a line with
no history, or only a weak match, is left UNASSIGNED (the review screen suggests accounts for it) and a field
the reader could not find stays empty, so review asks for it. A weak match is never put in the line, with or without
the chat model (B-463): the model is asked about the line, and the weak match only shown as a suggestion.
"""

from __future__ import annotations

import datetime as dt
import functools
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..capture import analyze, build_layout
from ..capture.bridge import TAX_FIELD, printed_taxes, said_pages, vendor_record
from ..capture.confidence import apply_supplier_record, reading_confidence
from ..capture.reader import us_address
from ..capture.reader.patterns import OUR_NAMES
from ..capture.reader.progress import PROGRESS_LINE, layout_rows, read_progress
from ..capture.types import LIKELY, QUANTITY_NOTE, VERIFIED, CaptureResult, DocLayout, Line
from ..capture.workflow import (
    apply_header_lessons,
    apply_line_memory,
    apply_supplier_by_number,
    apply_vendor_alias,
    local_evidence,
    our_name_keys,
    supplier_for,
    supplier_record,
)
from ..coding import companies
from ..coding.po import of_supplier, pick_order
from ..coding.tax import OUTSIDE_CANADA, TaxRateTable
from ..coding.vendors import bank_digit_count, cut_bank_details
from ..core.keys import po_key
from ..core.memory import vendor_key
from ..core.reference_data import UNASSIGNED, ReferenceData
from ..core.schema import (
    CANDIDATES_KEPT,
    CANDIDATES_MOST,
    PROVINCE_VALUES,
    InvoiceCoding,
    LineItem,
    TaxLine,
    province_named,
)
from ..core.store.vendor_master import without_number
from .extraction import ExtractionResult
from .inference import CHAT_SUGGESTED, MODEL_SUGGESTED, CodingResult
from .job_signs import Signs, offer, page_signs
from .suggest import by_pairs, candidates, why_left
from .supplier_prior import Candidate, Prior, account_name, prior_for

log = logging.getLogger(__name__)

MODEL_NAME = "local reader (no AI model)"
NO_HISTORY = "No earlier approval to learn from: pick the account."
OFFERED = 20  # accounts worked out for a line (``suggest.candidates``): the chat model chooses among them
OWN = ("vendor", "supplier")  # the sources of a supplier's own accounts (``kept_offered``)
# A line an older version coded from a weak match (an account's name, the vendor's default): never approved without a
# person. This version leaves such a line blank (B-463); invoices already in the queue may still carry it.
WEAK_MATCH = "A weak match, for a person to confirm"
# A line's account that no approval backs (the chat model's own pick, or an older weak match): a guess for a person to
# check. Marked on the review screen, and a guess kept is the reviewer's coding, not "coded as suggested" (B-463).
GUESSED = (MODEL_SUGGESTED, WEAK_MATCH)
# A line filled with the supplier's usual account on a business unit nothing backs (``ChartSettings
# .fill_usual_account``, off by default, D-412): ``decided_by["unit"]`` says whether the unit is the first offered or
# the one the line names, and its reason starts with ``WEAK_MATCH``, so every build takes it for a guess.
UNIT_GUESSES = ("guessed", "named")


RENAMED = "described as AP approved it on an earlier invoice"  # a line read as AP named it before (D-120)


def renamed_from(reason: Any) -> str:
    """The text printed on a line its reasoning says was described as AP approved it before (``RENAMED``), else ""."""
    match = re.search(re.escape(RENAMED) + r" \(read “(.*)”\)", str(reason or ""))
    return match.group(1) if match else ""


def guessed(reason: Any) -> bool:
    """Whether a line's reasoning says its account is a guess (``GUESSED``), not learned from AP's approvals."""
    return str(reason or "").startswith(GUESSED)


def unit_guessed(decided_by: Any, reason: Any) -> bool:
    """Whether a line's account is the supplier's usual one on a business unit only guessed (``UNIT_GUESSES``): a
    person checks it, the queue says so and bulk approval leaves it."""
    return (decided_by or {}).get("unit") in UNIT_GUESSES and guessed(reason)


def unsure(reason: Any) -> bool:
    """Whether a line's account counts as a guess in the Coding (``validation.GUESS_SURE``): a guess (``guessed``),
    or the account the chat model chose coding the whole invoice (Azure OpenAI, ``CHAT_SUGGESTED``, B-894). That one
    stays AP Coder's suggestion for the learning: a reviewer changing it corrects it."""
    return guessed(reason) or str(reason or "").startswith(CHAT_SUGGESTED)


_TAXES = (("gst_amount", "GST"), ("hst_amount", "HST"), ("pst_amount", "PST"), ("qst_amount", "QST"))
# The rates a Canadian invoice charges (a rate worked out from rounded amounts snaps to the nearest one), and
# the province a rate names when only one has it (HST 13% Ontario, 14% Nova Scotia from April 2025; PST 6% SK).
_OFFICIAL = {"GST": (0.05,), "HST": (0.13, 0.14, 0.15), "QST": (0.09975,), "PST": (0.06, 0.07, 0.08)}
_RATE_PROVINCE = {("HST", 0.13): "ON", ("HST", 0.14): "NS", ("QST", 0.09975): "QC", ("PST", 0.06): "SK"}
# A province code, then its postal code: "Calgary, AB T2P 1J9", "(ON) M5V 2T6", and as OCR glues them, "Calgary,AB"
# and "Steinbach,MBR6X5X0" (the postal code straight after the code, standing alone after it) (B-810).
# OCR reads a postal code's 0 and 1 as O and I now and then ("T0J 1G2" as "TOJ1G2", "J1Z" as "JIZ", B-920).
_POSTAL = r"[A-Z][\dOI][A-Z]\s?[\dOI][A-Z][\dOI]"
_PROVINCE_AT = re.compile(
    r"(?:\(|\b)(ON|QC|BC|AB|MB|SK|NS|NB|NL|PE|YT|NT|NU)"
    rf"(?:(?:\)|\b)\s*,?\s*{_POSTAL}|(?={_POSTAL}(?![A-Za-z0-9])){_POSTAL})"
)
# A scan's postal code with one of its last three characters lost too ("Regina,SKS4P48" for S4P 4K8, B-2891): a city's
# name and its comma, the province code, its postal district (a letter that is the province's own, ``_POSTAL_LETTERS``,
# a digit, a letter) and two more characters, one a digit; never words ("ON NOV 12", B-2893). Read only in a labelled
# address's block when nothing stronger is (``_cut_province``).
_PROVINCE_CUT = re.compile(
    r"[^\W\d_]{3}\.?\s*,\s*(ON|QC|BC|AB|MB|SK|NS|NB|NL|PE|YT|NT|NU)\s*([A-Z])\d[A-Z]\s?(?:\d[A-Z\d]|[A-Z]\d)"
    r"(?![A-Za-z0-9])"
)
_POSTAL_LETTERS = {"NL": "A", "NS": "B", "PE": "C", "NB": "E", "QC": "GHJ", "ON": "KLMNP", "MB": "R", "SK": "S",
                   "AB": "T", "BC": "V", "NT": "X", "NU": "X", "YT": "Y"}  # fmt: skip
# A province spelled out or abbreviated after a city's comma or in brackets, then its postal code or the line's end:
# "Toronto, Ontario M5V 2T6", "Burnaby, British Columbia", "Québec (Québec) G1V 2M2", "Vancouver, B.C.", "Regina,
# Sask." (``schema.province_named`` says which). A bare code ("Vancouver, BC") still needs its postal code, and with
# none a name needs its five letters or its dots: "Labour (man)", "Smith, Ont" are no address ("Hours, Man." is).
_PROVINCE_NAMED_AT = re.compile(
    rf"[,(][ \t]*([^\W\d_](?:[^\W\d_]|[.' \t-]){{1,30}}?)[ \t]*\)?[ \t]*,?[ \t]*"
    rf"(?:(?P<postal>{_POSTAL})(?![A-Za-z0-9])|(?i:canada)?[ \t]*$)",
    re.M,
)
# Labels, not any line with the word: "FACTURE" (a French invoice's title), "Customer service" or
# "Date de livraison" in the letterhead are not the customer's address.
_SHIP_LABEL = re.compile(
    r"(?i)\b(?:ship|deliver)(?:ped|ed)?\s*to\b|\b(?:livr|exp[ée]di)(?:é|e|er|ée)\s*(?:à|a)\b"
    r"|\b(?:adresse|lieu)\s+de\s+livraison\b"
    # Where a service is done is its place of supply too (B-920): "Service Address", "Job site", "Site address".
    r"|\bservice\s+(?:address|location|site)\b|\b(?:job|work|project|install(?:ation)?)\s*site\b"
    r"|\bsite\s+(?:address|location)\b|\b(?:adresse|lieu)\s+(?:du\s+service|des\s+travaux|du\s+chantier)\b"
)
_CUSTOMER_LABEL = re.compile(
    r"(?i)\b(?:bill|ship|sold|invoice|deliver)(?:ed)?\s*to\b|^\W*(?:client|customer)\s*(?::|$)"
    r"|^\W*to\s*:"  # "To:" before the customer's name and address (B-920)
    r"|\b(?:factur(?:é|e|er|ée)|vendue?)\s*(?:à|a)\b|\badresse\s+de\s+facturation\b"
)


def read_invoice(path: str | Path, store: Any = None, layout: DocLayout | None = None,
                 page_text: list[str] | None = None, ai_values: dict[str, Any] | None = None,
                 today: dt.date | None = None,
                 di_raw: dict[str, Any] | None = None) -> tuple[CaptureResult, str, dict[str, Any] | None]:  # fmt: skip
    """(capture, supplier key, supplier profile): a first read, then again with the supplier's template
    and vendor-master record once the first read says who the supplier is. ``layout``: the page, already
    read (a scan is OCR'd once). ``page_text``: the page reader's transcription of each page, when it has
    read them (one more independent reader). ``ai_values``: the chat model's own reading of the header from the page
    images (another one). ``di_raw``: Azure Document Intelligence's reading, when an Admin switched it on and it
    has read the invoice (one more, never first: D-245). What AP approved on this computer calibrates the
    confidence. ``today``: the day it is processed (today; the learning benchmark gives the day its invoice
    arrives)."""
    path = Path(path)
    today = today or dt.date.today()
    layout = layout or build_layout(path)
    local = local_evidence(store)
    ours = OUR_NAMES.set(our_name_keys(store))  # the company's own names: never read as the supplier (B-2642)
    try:
        capture = analyze(path, layout=layout, today=today, page_text=page_text, local_evidence=local,
                          ai_values=ai_values or None, di_raw=di_raw or None)  # fmt: skip
        first = _values(capture)
        key, profile = supplier_for(store, first)
        template = (profile or {}).get("template") or None
        vendor = vendor_record(store, first.get("vendor_name"), first.get("gst_hst_registration_number"))
        if template or vendor:
            capture = analyze(path, layout=layout, template=template, vendor=vendor, today=today,
                              page_text=page_text, local_evidence=local, ai_values=ai_values or None,
                              di_raw=di_raw or None)  # fmt: skip
    finally:
        OUR_NAMES.reset(ours)
    if template:  # a verified value its template read: as sure as this supplier's record of it (D-89)
        apply_supplier_record(capture.fields, supplier_record(store, key))
    apply_vendor_alias(store, capture)  # a vendor name read as AP corrected it before (D-119)
    apply_supplier_by_number(store, capture, layout.text())  # its GST/HST number's, never our own name (B-2642, B-2643)
    apply_header_lessons(store, capture)  # what AP taught about its header fields, without the chat model (D-121)
    apply_line_memory(store, capture)  # its lines read as AP named them before (D-120)
    return capture, key, profile


def _values(capture: CaptureResult) -> dict[str, Any]:
    return {f: r.value for f, r in capture.fields.items() if r.value not in (None, "")}


def _amount(values: dict[str, Any], field: str) -> float:
    try:
        return round(float(values.get(field) or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def _rate_table() -> Any:
    """The tax-rate table (``tax.rates_path``), read again once the file changes, as ``Store.reference_data`` does: an
    edited rate is seen without a restart (B-957). None without one."""
    from ..coding import tax

    path = tax.rates_path()
    try:
        seen = path.stat()
        stamp: tuple[Any, ...] = (str(path), seen.st_mtime_ns, seen.st_size)
    except OSError:
        stamp = (str(path), None, None)
    return _rate_table_at(stamp)


@functools.lru_cache(maxsize=4)
def _rate_table_at(stamp: tuple[Any, ...]) -> Any:
    try:
        return TaxRateTable.load(stamp[0])
    except Exception:  # no rate table: rates are worked out from the amounts
        return None


def provinces(text: str, layout: DocLayout | None = None, ours: frozenset[str] = frozenset()) -> tuple[str, str]:
    """(supplier province, ship-to province) from the addresses on the page: the ship-to printed, else the address
    printed under a customer label ("Bill to", "Sold to", "Client", "Facturé à": ours, as the customer), else "".
    Never the vendor's own province (its letterhead): with no address of ours printed, the place of supply is worked
    out as D-23 says, the cost center's site or our province (D-61, B-651). With the page's ``layout``, each label's
    address is read from where it is printed, under or right of the label (``spatial_addresses``, B-920); the text's
    line order only for what that does not find. ``ours``: the company's own names (vendor keys, ``our_name_keys``):
    on a page with no customer or ship-to label, the address under one of them is the bill-to (B-2720)."""
    supplier, ship_to, bill_to = addresses(text, ours)
    if layout is not None:
        ship, bill = spatial_addresses(layout, ours)
        ship_to, bill_to = ship or ship_to, bill or bill_to
    return supplier, ship_to or bill_to


# A labelled address is printed within this many lines of its label ("Bill to:", the name, two street lines, the
# city): a province further down is the vendor's footer, a remit-to or another block, never the bill-to's (B-672).
ADDRESS_BLOCK_LINES = 6
# The vendor's own payment address: never ours, whatever label waits for an address.
# The line items' column headings: what is under them is no letterhead ("Hotel stay - Montreal, Quebec").
_TABLE_HEADING = re.compile(r"(?i)^\s*(?:description|items?|qty|quantity|d[ée]signation|article)\b")
_REMIT_LABEL = re.compile(
    r"(?i)\bremit(?:tance)?\b|\bpay(?:able|ment)?\s+to\b|cheques?\s+payable|\bpayable\s+(?:à|a)\b|"
    r"\bveuillez\s+(?:remettre|payer)\b|\bfaire\s+(?:le|votre)\s+ch[eè]que\b"
)
REMIT_BLOCK_LINES = 4


_ATTENTION = re.compile(r"(?i)^\W*(?:attn|attention|(?:à|a)\s+l\W?\s*attention\s+de)\b")


def addressed_to(text: str) -> str:
    """The lines of the page that say who an invoice is for: the address after a "Ship to" label
    (``ADDRESS_BLOCK_LINES`` at most, up to the next label) and each "Attn:" / "Attention:" line but one in the
    bill-to or a remit-to (AP's own: "Attn: Accounts Payable"). What names the business unit a line left for a
    person goes to when the line names none (``suggest.candidates``, D-226)."""
    out, ship, other = [], -1, -1  # (the last line of the ship-to block, and of a bill-to or remit-to)
    for n, line in enumerate(text.splitlines()):
        if _SHIP_LABEL.search(line):
            out.append(line)
            ship, other = n + ADDRESS_BLOCK_LINES, -1
        elif _CUSTOMER_LABEL.search(line) or _REMIT_LABEL.search(line):
            ship, other = -1, n + ADDRESS_BLOCK_LINES
        elif n <= ship or (n > other and _ATTENTION.search(line)):
            out.append(line)
    return "\n".join(out)


# A customer's block labelled in other words than _CUSTOMER_LABEL's and _SHIP_LABEL's (``customer_block``, B-2792).
_CUSTOMER_WORDS = re.compile(
    r"(?i)\binvoiced\s*to\b|^\W*(?:customer|client)\s+(?:name|address)\b|\b(?:billing|shipping|delivery)\s+address\b"
)


def customer_block(text: str) -> tuple[str, str]:
    """(the page's bill-to and ship-to blocks, the rest of it): each "Bill to", "Ship to", "Client" or "Attn:"
    label's line ("Bill-To", "SOLD-TO", "Invoiced To", "Customer Name", "Billing Address" too) and the
    ``ADDRESS_BLOCK_LINES`` under it, up to a remit-to (the supplier's: an "Attn:" in it is the supplier's too) or the
    line items' headings. Who an invoice is for, told from who sent it by the page's text alone
    (``companies.group_suppliers``, D-298)."""
    block, rest, until, remit = [], [], -1, -1  # (the last line of the customer's block, and of a remit-to)
    for n, line in enumerate(text.splitlines()):
        label = line.replace("-", " ")  # "Bill-To:", "SHIP-TO" (B-2792)
        if any(rx.search(label) for rx in (_SHIP_LABEL, _CUSTOMER_LABEL, _CUSTOMER_WORDS)) or (
            n > remit and _ATTENTION.search(label)  # "Attn: Accounts Receivable" in a remit-to (B-2793)
        ):
            until = n + ADDRESS_BLOCK_LINES
        elif _REMIT_LABEL.search(label):
            until, remit = -1, n + REMIT_BLOCK_LINES
        elif _TABLE_HEADING.match(label):
            until = -1
        (block if n <= until else rest).append(line)
    return "\n".join(block), "\n".join(rest)


def addresses(text: str, ours: frozenset[str] = frozenset()) -> tuple[str, str, str]:
    """(supplier, ship-to, bill-to) provinces from the addresses on the page: the first address is the supplier's
    (its letterhead), the first after a "Ship to" / "Livré à" label the ship-to, the first after a "Bill to" /
    "Sold to" / "Client" label the customer's. A US address is OUTSIDE_CANADA. Each labelled address goes to the
    labels in the order they were read, so "Bill to" and "Ship to" side by side (labels on one row, then each
    column's address) are told apart; only from its own block (``ADDRESS_BLOCK_LINES``), never from a remit-to. On a
    page with no customer or ship-to label, a line that is one of the company's own names (``ours``, vendor keys) is
    the customer's label: the address under it is the bill-to, never the letterhead (an envelope's window, B-2720)."""
    supplier = bill_to = ship_to = named_supplier = ""
    after_label = table = False
    pending: list[tuple[str, int]] = []  # labels read whose address has not come yet, with their line
    remit_until = -1
    rows = text.splitlines()
    ours = frozenset() if any(_SHIP_LABEL.search(ln) or _CUSTOMER_LABEL.search(ln) for ln in rows) else ours
    for n, line in enumerate(rows):
        if _REMIT_LABEL.search(line):
            remit_until = n + REMIT_BLOCK_LINES
        elif _SHIP_LABEL.search(line):
            after_label, table = True, False  # its own block, even under the line items (B-2493)
            pending.append(("ship", n))
        elif _CUSTOMER_LABEL.search(line) or (ours and vendor_key(line) in ours):
            after_label, table = True, False
            pending.append(("bill", n))
        table = table or bool(_TABLE_HEADING.match(line))
        pending = [(kind, at) for kind, at in pending if n - at <= ADDRESS_BLOCK_LINES]
        where = _province_of(line, named=False)
        named = "" if where else _province_of(line)
        if not where and not named and pending and not table:
            end = pending[0][1] + ADDRESS_BLOCK_LINES
            if not any(_PROVINCE_AT.search(r) for r in rows[n + 1 : end + 1]):  # (a full postal code comes first)
                where = _cut_province(line)
        if not where and not named:
            continue
        if not supplier and not after_label:
            # The letterhead's address with its postal code over a province only named (a tagline, "Proudly serving
            # Ottawa, Gatineau, Quebec"); one only named counts in the letterhead's first lines, never a line item's.
            if where:
                supplier = where
            elif n < ADDRESS_BLOCK_LINES and not table:
                named_supplier = named_supplier or named
            continue
        where = where or ("" if table else named)  # a line item's place is no labelled address (B-2493)
        if not where:
            continue
        if pending and n > remit_until:  # a remit-to is the vendor's, never ours
            if pending.pop(0)[0] == "ship":
                ship_to = ship_to or where  # the place of supply: where the goods or services go
            else:
                bill_to = bill_to or where
    return supplier or named_supplier, ship_to, bill_to


# How far under its label an address is looked for, in the label's line heights (the name, an "Attn:" line, a site
# name, two street lines, the city: two columns of it read in turn put the city 8 or 9 text lines after the label).
SPATIAL_BLOCK_LINES = 9
SPATIAL_COLUMN = 0.5  # a label's column: from it to the next label on its row, at most half the page across


def spatial_addresses(layout: DocLayout, ours: frozenset[str] = frozenset()) -> tuple[str, str]:
    """(ship-to, bill-to) provinces read where each address is printed (B-920): for each "Ship to" / "Bill to" /
    "Customer" label, the first province (or US address) in its own block, the lines under it (or right of it on its
    row) in its column, which ends at the next label to its right on the row and at the next label under it. Side by
    side columns, which a PDF's text gives one after the other, so are told apart. A remit-to's block is never ours.
    On a page with no customer or ship-to label, a line that is one of the company's own names (``ours``) is the
    bill-to's label (B-2720)."""
    ship = bill = ""
    for page in layout.pages[:2]:
        width, height = 1.0, 1.0
        lines = [ln for ln in page.lines if ln.text.strip()]
        if lines and max(ln.box.x1 for ln in lines) > 1.5:  # in points: as fractions of the page
            width, height = page.width or 1.0, page.height or 1.0
        labels = []
        for ln in lines:
            kind = ("remit" if _REMIT_LABEL.search(ln.text) else "ship" if _SHIP_LABEL.search(ln.text)
                    else "bill" if _CUSTOMER_LABEL.search(ln.text) else "")  # fmt: skip
            if kind:
                labels.append((kind, ln))
        if ours and not any(kind in ("ship", "bill") for kind, _ in labels):
            labels += [("ours", ln) for ln in lines if vendor_key(ln.text) in ours]
        for kind, label in labels:
            if kind == "remit" or (kind == "ship" and ship) or (kind in ("bill", "ours") and bill):
                continue
            where = _block_province(label, lines, [ln for _, ln in labels], width, height, kind == "ours")
            if kind == "ship":
                ship = where
            else:
                bill = where
    return ship, bill


def _block_province(label: Line, lines: list[Line], labels: list[Line], width: float, height: float,
                    named: bool = False) -> str:  # fmt: skip
    """The province of the address printed in ``label``'s block (``spatial_addresses``), "" when none is. ``named``:
    the label is the company's own name, no label's words before an address."""

    def box(ln: Line) -> tuple[float, float, float, float]:
        b = ln.box
        return b.x0 / width, b.y0 / height, b.x1 / width, b.y1 / height

    lx0, ly0, lx1, ly1 = box(label)
    tall = max(ly1 - ly0, 0.008)
    same_row = [box(o) for o in labels if o is not label and abs((box(o)[1] + box(o)[3]) / 2 - (ly0 + ly1) / 2) < tall]
    right = min([b[0] for b in same_row if b[0] > lx0 + 0.01], default=lx0 + SPATIAL_COLUMN)
    left = max([b[2] for b in same_row if b[2] <= lx0 + 0.01], default=0.0)
    left = max(left, lx0 - 0.03)
    below = [b for o in labels if o is not label and (b := box(o))[1] > ly1 - tall / 4
             and b[0] < right and b[2] > left and not any(b == r for r in same_row)]  # fmt: skip
    bottom = min([b[1] for b in below], default=ly1 + SPATIAL_BLOCK_LINES * tall)
    bottom = min(bottom, ly1 + SPATIAL_BLOCK_LINES * tall)
    after = _SHIP_LABEL.split(label.text, 1)[-1] if _SHIP_LABEL.search(label.text) else (
        _CUSTOMER_LABEL.split(label.text, 1)[-1])  # fmt: skip
    found = "" if named else _province_of(after)
    if found:
        return found
    block = []
    marked = {id(o) for o in labels}
    for ln in lines:
        if id(ln) in marked:
            continue
        x0, y0, _x1, _y1 = box(ln)
        if y0 < ly0 - tall / 2 or y0 >= bottom or not left <= x0 < right:
            continue
        block.append(((y0, x0), ln))
    for _, ln in sorted(block, key=lambda item: item[0]):
        found = _province_of(ln.text)
        if found:
            return found
    for text in ("" if named else after, *(ln.text for _, ln in sorted(block, key=lambda item: item[0]))):
        found = _cut_province(text)  # (only when no address of the block is read whole)
        if found:
            return found
    return ""


def _cut_province(text: str) -> str:
    """The province of an address on ``text`` whose postal code a scan cut short (``_PROVINCE_CUT``); "" if none."""
    for m in _PROVINCE_CUT.finditer(text or ""):
        if m.group(2) in _POSTAL_LETTERS[m.group(1)]:
            return m.group(1)
    return ""


def _province_of(text: str, named: bool = True) -> str:
    """The province (or OUTSIDE_CANADA) of the address on ``text``, "" when none is; ``named``: one named with no
    postal code too ("Montreal, Quebec")."""
    m = _PROVINCE_AT.search(text or "")
    if m:
        return m.group(1)
    for m in _PROVINCE_NAMED_AT.finditer(text or ""):
        name, letters = m.group(1), re.sub(r"[\W\d_]", "", m.group(1))
        if m.group("postal"):
            ok = len(letters) >= 3 or "." in name  # "Ontario", "B.C.", not "ON" alone
        else:  # "Labrador" alone is a region, not the province's name
            ok = named and ("." in name or (len(letters) >= 5 and letters.upper() != "LABRADOR"))
        found = province_named(name) if ok else ""
        if found:
            return found
    return OUTSIDE_CANADA if text and us_address(text) else ""


def default_currency(supplier_province: str) -> str:
    """The currency of an invoice that prints none: US dollars from a supplier with a US address, Canadian dollars
    otherwise. Never silent: the review report warns that the currency was not read (``bridge.review_issues``)."""
    return "USD" if supplier_province == OUTSIDE_CANADA else "CAD"


def _tax_lines(values: dict[str, Any], subtotal: float, province: str, on: dt.date | None = None,
               amounts: Sequence[float] = ()) -> list[TaxLine]:  # fmt: skip
    """The tax lines of a reading: each tax's amount, on the subtotal until the lines' tax codes say which lines
    carry it (``line_tax.settled_tax_lines``). ``amounts``: the lines' amounts."""
    from ..coding.line_tax import can_explain

    out = []
    table = _rate_table()
    for field, tax_type in _TAXES:
        amount = _amount(values, field)
        if not amount:
            continue
        official = table.rate_for(tax_type, province, on) if table and province in PROVINCE_VALUES else None
        charged = abs(amount / subtotal) if subtotal else 0.0
        where = province
        if tax_type == "HST" and official is None and all(abs(charged - r) > 0.002 for r in _OFFICIAL["HST"]):
            # HST where the place of supply levies none, and not on the whole subtotal: some lines were supplied in
            # another province. Its rate is the one HST rate that some of the lines make it at, in the province
            # that rate names (B-2226).
            fits = [r for r in _OFFICIAL["HST"] if can_explain(amounts, amount, r)]
            if len(fits) == 1:
                official, where = fits[0], _RATE_PROVINCE.get(("HST", fits[0]), "")
        # Less tax than the province's rate on the whole subtotal: charged on part of it (delivery exempt from
        # Manitoba RST), the province's rate on its base. More than that (14% Nova Scotia HST with the province
        # read as Ontario) is no partial base: the rate the amounts show is kept, with the province it names,
        # and the tax check flags the place of supply that differs (TAX_PROVINCE_DIFFERS).
        partial = bool(official) and (not subtotal or abs(amount) < official * abs(subtotal))
        if official and tax_type != "GST" and abs(charged - official) > 0.002 and partial:
            base = round(amount / official, 2)
            out.append(
                TaxLine(tax_type=tax_type, province=where, rate=official, taxable_amount=base, tax_amount=amount)
            )
            continue
        rate = abs(amount / subtotal) if subtotal else 0.0
        rate = (
            min(_OFFICIAL[tax_type], key=lambda r: abs(r - rate))
            if any(abs(r - rate) <= 0.002 for r in _OFFICIAL[tax_type])
            else round(min(rate, 1.0), 5)
        )
        where = "" if tax_type == "GST" else (_RATE_PROVINCE.get((tax_type, rate)) or province)
        if where not in PROVINCE_VALUES or where == OUTSIDE_CANADA:
            where = ""
        out.append(TaxLine(tax_type=tax_type, province=where, rate=rate, taxable_amount=subtotal, tax_amount=amount))
    total_tax = _amount(values, "tax_total")
    if not out and total_tax and subtotal:  # a sales tax that is none of these (a US state's): its total only
        rate = round(min(abs(total_tax / subtotal), 1.0), 5)
        out.append(TaxLine(tax_type="OTHER", province="", rate=rate, taxable_amount=subtotal, tax_amount=total_tax))
    return out


# The supplier's banking details: words only banking details use ("Transit", "Institution", "IBAN", "SWIFT", "bank
# account", "direct deposit", "virement"...), on a line with an account's digits (amounts don't count: "Deposit
# 500.00" is a line item). "Remit by EFT within 30 days" has none; "100 Bank Street" is an address. A word may run into
# the numbers around it, as a scan's OCR reads them ("Transit10184Institution005", B-2721).
_BANKING = re.compile(
    r"(?i)(?<![a-z])(?:transit|institution|iban|swift|bic|routing|aba|bank\s+(?:account|acct)|banking|banque|bancaires?|"
    r"direct\s+deposit|d[ée]p[ôo]t\s+direct|virement|wire\s+transfer|eft)(?![a-z])"
)
_BANK_WORDS = re.compile(
    r"(?i)\b(?:transit|institution|inst\b|iban|swift|bic|routing|aba|bank(?!\s+(?:st|street|ave|avenue|rd|road|"
    r"blvd)\b)|banque|account|acct|compte|virement|eft|wire|direct)"
)


def bank_details(text: str) -> str:
    """The bank account the invoice asks to be paid into, as printed ("Transit 12345 Institution 004 Account
    1234567", "IBAN GB29 NWBK 6016 1331 9268 19"), or "". Read so that a change of account from one invoice to the
    next is found (``vendors.VENDOR_BANK_CHANGED``, a payment-fraud signal that always needs a person): lines that
    name banking details with at least 5 digits on them, and the account lines under a "Banking details" heading."""

    found: list[str] = []
    lines = [ln.strip() for ln in (text or "").splitlines()]
    for i, line in enumerate(lines):
        if not _BANKING.search(line):
            continue
        heading = bank_digit_count(line) < 5 and (line.endswith(":") or len(line.split()) <= 4)  # "Banking details:"
        for row in [line] if not heading else lines[i + 1 : i + 4]:  # under a heading: the account lines
            m = _BANK_WORDS.search(row)
            details = cut_bank_details(row[m.start() :]) if m else ""
            if bank_digit_count(details) >= 5 and details not in found:
                found.append(details)
    return "; ".join(found)[:200]


READ_CHARGE = "Charges not in the line table"  # the freight read beside the subtotal, when its label is not found

LINES_CHECK = "LINE_AMOUNTS"  # the capture check that fails when the lines read are left not adding up

_TAKEN_OFF = re.compile(r"(?i)\b(?:discount|escompte|rabais|remise|rebate|coupon|credit|cr[ée]dit|less|moins)\b")


def _charge_label(text: str, amount: float) -> str:
    """The label printed beside an amount outside the line table ("Delivery & handling: $95.00"); "" when the
    amount is printed nowhere under a label of its own (a total's, a tax's and a table row's are not: the cells
    before the figure are no label). An amount taken off is printed so: with its sign, or under a label that says
    it ("Discount 50.00")."""
    figure = re.compile(rf"(?<![\d,.]){re.escape(f'{abs(amount):,.2f}')}(?!\d)")  # whole: not "50.00" in "1,250.00"
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = figure.search(line)
        if m:
            label = line[: m.start()].strip(" :$-–\t(")
            signed = bool(
                re.search(r"[-–(]\s*\$?\s*$", line[: m.start()]) or re.match(r"\s*(?:-|\)|CR\b)", line[m.end() :])
            )
            if not label and i:  # the figure alone on its line (a PDF's text, a cell a line): its label just above
                label = lines[i - 1].strip(" :$-–\t")
            if (2 < len(label) < 60 and re.search(r"[^\W\d_]", label) and not re.search(r"\d[.,]\d{2}(?!\d)", label)
                    and not re.search(r"(?i)sub\s*-?total|total|tax|gst|hst|pst|qst|tps|tvq", label)
                    and (amount > 0 or signed or _TAKEN_OFF.search(label))):  # fmt: skip
                return label
    return ""


def _charges_outside(text: str, short: float, freight: float, label: str = "") -> list[tuple[str, float]]:
    """The charges printed outside the line table, of what the lines fall ``short`` of the subtotal and the freight
    read beside it: each one READ from the page, never worked out as what is missing. The freight (``freight``: the
    reader's own field) is one, described by the label the reader read it under (``label``: a totals table of one
    row's "Freight Amount", B-2831), else the one printed beside it; what is short beside it is one only when that
    amount is printed under a label of its own (``_charge_label``). Anything else is left short: the lines stay as
    read, the totals check fails and ``_lines_to_check`` says why, where a line "Charges not in the line table" of
    whatever was missing made a wrong reading add up unseen (the tax taken back off lines read with their tax in them,
    B-2107; the discount of a line read before it, B-2199)."""
    out = []
    if abs(freight) >= 0.01:
        out.append((label or _charge_label(text, freight) or READ_CHARGE, freight))
        short = round(short - freight, 2)
    label = _charge_label(text, short) if abs(short) >= 0.01 else ""
    return [*out, (label, short)] if label else out


def _lines_to_check(readings: list[Any], lines: float, expected: float, tax_charged: float, total: float,
                    pages_not_read: list[int] | tuple[int, ...] = ()) -> str:  # fmt: skip
    """What a person is told when the lines read are left not adding up to the invoice (``lines``: their sum with the
    charges read; ``expected``: the subtotal and the freight); "" when they add up. The lines' amounts include their
    tax when taking off the invoice's tax, or the tax printed on the rows, makes them add up; and when they add up
    only because no subtotal and no tax was read under a table that prints a tax on its rows. Lines that fall short
    on an invoice with ``pages_not_read`` are missing those pages' lines: said so, with the pages."""
    printed = round(sum(v for li in readings for v in (li.taxes_read or {}).values() if v), 2)
    if abs(lines - expected) < 0.01:
        if abs(printed) >= 0.01 and abs(tax_charged) < 0.01 and abs(lines - total) < 0.01:
            return (f"the line table's amounts include the tax: its rows print {printed:,.2f} of tax, they add up to "
                    f"the total ({total:,.2f}) and no tax was read under them. Enter each line's amount before tax, "
                    "and the invoice's tax")  # fmt: skip
        return ""
    if any(abs(t) >= 0.01 and abs(lines - t - expected) < 0.01 for t in (tax_charged, printed)):
        return (f"the line table's amounts include the tax: the lines add up to {lines:,.2f} with it, the invoice "
                f"says {expected:,.2f} before tax. Enter each line's amount before tax")  # fmt: skip
    if pages_not_read and 0 < abs(lines) < abs(expected) and lines * expected > 0:
        one = len(pages_not_read) == 1
        return (f"the lines add up to {lines:,.2f}, the invoice says {expected:,.2f}: {said_pages(pages_not_read)} "
                f"{'was' if one else 'were'} not read, so what {'it bills' if one else 'they bill'} "
                f"({expected - lines:,.2f}) is not among the lines. Add {'its' if one else 'their'} lines from "
                f"{'that page' if one else 'those pages'}")  # fmt: skip
    return (f"the lines add up to {lines:,.2f}, the invoice says {expected:,.2f}: check which column of the line "
            "table is each line's amount, and that no line is missing")  # fmt: skip


def not_sure(top: Any) -> str:
    """Why a line with a suggestion was left without an account."""
    if getattr(top, "check", ""):
        return f"{top.check}."
    code = getattr(top, "gl_code", None) or top.code  # (a ``Suggestion``, or a ``Candidate``)
    return f"Not sure enough to code it (maybe {code}: {'; '.join(top.reasons[:2])}): pick the account."


# The invoice a credit note credits, as printed: "Original Invoice: NW-2026-0912", "Credit for invoice #INV-4471",
# "Re: Invoice 88213", "Applies to invoice no. A-100", "Facture d'origine : SIL-4471", "Avoir sur facture n° 2026-118".
_CREDITED = re.compile(
    r"(?i)(?:original\s+invoice|credit(?:s|ed)?\s+(?:to|for|against|on)\s+invoice|re\s*:\s*invoice"
    r"|applies\s+to\s+invoice|(?:reference|related)\s+invoice|facture\s+(?:d['’]\s*origine|originale)"
    r"|(?:avoir|note\s+de\s+cr[ée]dit)\s+sur\s+(?:la\s+)?facture)"
    r"\s*(?:no\.?|n[o°º]\.?|#|number|num[ée]ro)?\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/.]{1,24}[A-Z0-9])"
)


def credited_invoice(text: str) -> str:
    """The invoice number a credit note says it credits, read off its text ("" when it names none): the chat model
    reads it too, but without LM Studio the credit note's checks (CREDIT_NOTE_FOR, CREDIT_EXCEEDS_INVOICE) need it
    (B-1521)."""
    for match in _CREDITED.finditer(text or ""):
        number = match.group(1)
        if any(c.isdigit() for c in number):
            return number
    return ""


@dataclass(frozen=True)
class _Evidence:
    """What an invoice's lines are coded from: the vendor, AP's approvals and the accounts; with a journal loaded
    the supplier's coding (``prior``); with a chart of accounts the cost centers the vendor's approved lines used
    (``units``), the invoice's ship-to and attention lines (``addressed``: ``addressed_to``) and the jobs its page
    names (``signs``: ``job_signs.page_signs``), which order what a line left for a person is offered alone."""

    vendor: str
    feedback: list[dict[str, Any]]
    reference: ReferenceData
    default_gl: str
    key: str
    prior: Prior | None = None
    units: tuple[str, ...] = ()
    addressed: str = ""
    signs: Signs = Signs()


def supplier_evidence(store: Any, vendor: Any, key: str, reference: ReferenceData,
                      company: str = "") -> tuple[Prior | None, tuple[str, ...]]:  # fmt: skip
    """(the supplier's prior, the cost centers the vendor's approved lines used) for an invoice's vendor: the vendor
    list's row, or the name printed. (None, ()) without a store that keeps them; no cost centers when lines are
    suggested GL codes as before (``suggest.by_pairs``). ``company``: the invoice's, with several companies: the
    supplier's coding to that company's business units alone (D-267)."""
    if store is None or not vendor or not hasattr(store, "prior_stamp"):
        return None, ()
    prior = prior_for(store, vendor, always=reference.pairs is not None)
    if company and reference.pairs is not None and (units := reference.pairs.units_of(company)):
        prior = prior.within(units)
    if not by_pairs(reference, prior):
        return prior, ()
    name = vendor if isinstance(vendor, str) else str(vendor.get("display_name") or "")
    return prior, tuple(sorted(store.vendor_lessons(name, key).cost_centers))


def _evidence(store: Any, found: dict[str, Any] | None, ev: _Evidence, values: dict[str, Any], text: str,
              layout: DocLayout | None, company: str) -> _Evidence:  # fmt: skip
    """``ev`` with the supplier's coding (``found``: its row of the vendor list) and the jobs the page names."""
    prior, units = supplier_evidence(store, found or ev.vendor, ev.key, ev.reference, company)
    signs = _job_signs(store, ev.reference, text, layout, ev.addressed, str(values.get("po_number") or ""), ev.key,
                       str((found or {}).get("erp_id") or ""), company)  # fmt: skip
    return replace(ev, prior=prior, units=units, signs=signs)


def _job_signs(store: Any, reference: ReferenceData, text: str, layout: DocLayout | None, addressed: str,
               number: str, key: str, supplier: str, company: str) -> Signs:  # fmt: skip
    """The jobs the page names (``job_signs.page_signs``), with the loaded order it quotes when that is the
    supplier's own; none with no chart imported."""
    if reference.pairs is None:
        return Signs()
    orders = store.orders_numbered(po_key(number)) if number and store is not None else []
    mine = pick_order([o for o in orders if of_supplier(o, key, supplier)], key, supplier, company)
    order = store.purchase_order(mine["po_key"]) if mine else None
    return page_signs(text, layout, reference, addressed, order, "" if orders else number, company)


def kept_offered(found: list[Candidate], reference: ReferenceData) -> list[Candidate]:
    """The accounts a line left for a person keeps (``LineItem.candidates``) of those offered, ``found``: the first
    ``CANDIDATES_KEPT``; with a chart of accounts imported, also the supplier's own (its coding, this vendor's lines)
    on the GL codes of those, on its other business units, ``CANDIDATES_MOST`` in all (D-226): who ordered decides,
    and each unit the supplier's lines went to is there to pick (the made-up company's telephone supplier has one
    code on thirteen)."""
    kept = found[:CANDIDATES_KEPT]
    if reference.pairs is None:
        return kept
    codes = {c.code for c in kept if c.source in OWN}
    more = [c for c in found[CANDIDATES_KEPT:] if c.code in codes and c.source in OWN]
    return kept + more[: CANDIDATES_MOST - len(kept)]


def _unit_to_guess(top: Candidate | None, prior: Prior | None, reference: ReferenceData) -> str:
    """With the chart setting to fill the supplier's usual account (``ChartSettings.fill_usual_account``, off by
    default): "named" or "guessed" (``UNIT_GUESSES``) when the line left for a person has only its business unit
    open (``Prior.one_code``) and its first offer is the supplier's own account of that object.subsidiary, on a unit
    the line or its ship-to names or on the first otherwise; else "". A guess for a person to check, never coded
    alone (D-212)."""
    pairs = reference.pairs
    if pairs is None or not pairs.settings.fill_usual_account or top is None or prior is None or prior.several:
        return ""
    if top.guess or top.check or top.source not in OWN:
        return ""
    one = prior.one_code()
    if not one or top.account not in {u.account for u in one if u.business_unit}:
        return ""
    return "named" if top.named else "guessed"


def _coded_line(number: int, reading: tuple[str, float, float, float], ev: _Evidence, printed: str,
                hints: dict[int, str], offered: dict[int, list[Candidate]], worked: str = "") -> LineItem:  # fmt: skip
    """One line of the invoice: coded when the evidence is strong enough (``Candidate.auto``), else left for a
    person with why, and the accounts offered kept with it (D-212). ``printed``: the text printed, when the line is
    described as AP approved it before. The weak match of a line left goes in ``hints``; with whole account strings
    (``suggest.by_pairs``) every account offered goes in ``offered``, for the chat model to choose among.
    ``worked``: how its quantity was worked out when it was not read (``LineReading.quantity_from``)."""
    description, quantity, unit_price, amount = reading
    reference = ev.reference
    found = candidates(description, ev.vendor, ev.feedback, reference, OFFERED, ev.default_gl, ev.key, ev.prior,
                       ev.units, ev.addressed)  # fmt: skip
    top = found[0] if found else None
    # Only a strong match codes the line; a weaker one is left for AP, suggested on the review screen.
    best = top if top is not None and top.auto else None
    if top is not None and best is None:
        hints[number] = top.code
    unit = ""  # the business unit of the supplier's usual account filled as a guess (``_unit_to_guess``)
    if best is not None:
        why = "; ".join(best.reasons)
    elif by_pairs(reference, ev.prior):
        why = why_left(ev.prior, found, reference, description)
        offered[number] = found
        unit = _unit_to_guess(top, ev.prior, reference)
        if unit:
            said = f" ({top.named})" if unit == "named" else ", the first offered"
            why = f"{WEAK_MATCH}: the business unit is a guess{said}: check it. {why}"
    else:
        why = not_sure(top) if top is not None else NO_HISTORY
    if printed:
        why = f"{why}; {RENAMED} (read “{printed}”)"
    if worked:
        why = f"{why}; quantity {quantity:g} worked out from {worked}: {QUANTITY_NOTE}"
    if best is None and ev.signs.closed:
        why = f"{why} {ev.signs.closed}."
    filled = best or (top if unit else None)
    kept = [] if best is not None else [
        {**c.kept(), "name": c.name or account_name(reference, c.business_unit, c.code)}
        for c in offer(kept_offered(found, reference), found, description, ev.signs, reference, ev.prior)
    ]  # fmt: skip
    return LineItem(
        line_number=number,
        description=description.strip() or f"Line {number}",
        quantity=quantity,
        unit_price=round(unit_price, 4),
        amount=round(amount, 2),
        predicted_gl_code=filled.code if filled else UNASSIGNED,
        predicted_cost_center=(filled.business_unit if filled else "")
        or (UNASSIGNED if reference.cost_centers is not None else ""),
        reasoning_justification=why,
        candidates=kept,
        decided_by=best.decided() if best else {**filled.decided(), "unit": unit} if filled else {},
    )


def _with_charges(capture: CaptureResult, readings: list[Any], rows: list[tuple[str, float, float, float]], text: str,
                  expected: float, freight: float, tax_charged: float, total: float,
                  ) -> list[tuple[str, float, float, float]]:  # fmt: skip
    """``rows`` (each line read: description, quantity, unit price, amount) with the charges printed outside the
    line table that they fall short of ``expected`` by (the subtotal and the freight; ``_charges_outside``). Lines
    left not adding up are said on the capture (the check ``LINES_CHECK``, ``bridge.review_issues``'
    LINE_AMOUNTS_TO_CHECK), in ``_lines_to_check``'s words."""
    short = round(expected - sum(r[3] for r in rows), 2)
    if (readings or freight) and abs(short) >= 0.01:
        charges = capture.fields.get("other_charges")
        label = charges.label if charges is not None and freight else ""
        rows = [*rows, *((label, 1.0, amount, amount) for label, amount in _charges_outside(text, short, freight,
                                                                                            label))]  # fmt: skip
    capture.checks = [c for c in capture.checks if c.get("code") != LINES_CHECK]
    doubt = (
        _lines_to_check(
            readings, round(sum(r[3] for r in rows), 2), expected, tax_charged, total, capture.pages_not_read
        )
        if readings
        else ""  # fmt: skip
    )
    if doubt:
        capture.checks.append({"code": LINES_CHECK, "ok": False, "fields": [], "severity": "warning", "detail": doubt})
    return rows


def _printed(readings: list[Any], tax_lines: list[TaxLine]) -> tuple[list[str], list[dict[str, float] | None]]:
    """(each line's tax code as printed, the tax amounts printed on each line): the tax-code cell of its row ("G R",
    "E"), read with the invoice's legend (D-64); else what the tax amounts printed on its row say, with the taxes
    the invoice charges (``bridge.printed_taxes``). One "" for an invoice with no line read."""
    said = printed_taxes(readings, _charged(tax_lines))
    flags = [li.tax_flags or code for li, (code, _) in zip(readings, said, strict=True)]
    return flags or [""], [read for _, read in said]


def _taxes_kept(lines: list[LineItem], readings: list[Any], printed: list[dict[str, float] | None]) -> list[LineItem]:
    """``lines`` with the tax amounts printed on each one's row (``LineItem.taxes_read``, B-2203), signed as the
    line is: a credit note's lines printed without their sign are credits, and so are their taxes."""
    out = list(lines)
    for k, (reading, taxes) in enumerate(zip(readings, printed, strict=True)):
        if taxes:
            sign = -1 if (reading.amount or 0.0) * lines[k].amount < 0 else 1
            out[k] = lines[k].model_copy(update={"taxes_read": {tax: sign * v or 0.0 for tax, v in taxes.items()}})
    return out


def _charged(tax_lines: list[TaxLine]) -> dict[str, float]:
    """{tax: its amount on the invoice} of the tax lines."""
    out: dict[str, float] = {}
    for t in tax_lines:
        if t.tax_type in TAX_FIELD:  # (not a tax total the invoice does not break down)
            out[t.tax_type] = round(out.get(t.tax_type, 0.0) + t.tax_amount, 2)
    return out


def code_from_capture(capture: CaptureResult, reference: ReferenceData, feedback: list[dict[str, Any]],
                      store: Any = None, text: str = "", layout: DocLayout | None = None,
                      ) -> CodingResult:  # fmt: skip
    """``text``: the page text (labels a charge printed outside the line table); ``layout``: the page as read, for
    where each address is printed (``provinces``). A line gets an account only when
    the evidence is strong enough (``Suggestion.auto``); the others stay UNASSIGNED and the review screen suggests
    accounts for them. The weak match of each line left blank is kept in ``CodingResult.hints`` (its place on the
    invoice, from 1 -> account), for the chat model's answer to be compared with (``pipeline._local_accounts``)."""
    values, progress = _progress_values(_values(capture), layout)  # a progress billing's own (D-274)
    vendor = str(values.get("vendor_name") or "")
    readings = [li for li in capture.line_items if li.amount is not None]
    # No subtotal found: the lines read are the subtotal (not a charge that cancels them all).
    subtotal = _amount(values, "subtotal") if "subtotal" in values or not readings else (
        round(sum(float(li.amount) for li in readings), 2)
    )  # fmt: skip
    # Freight read beside the subtotal is part of the coded subtotal (lines + charges, before tax) and taxed.
    charges = None if progress else capture.fields.get("other_charges")  # (a progress billing's: its holdback)
    freight = _freight(charges, values, readings, subtotal)
    # (the company's own names but the supplier's: a company of the group billing another, its letterhead its own)
    own = vendor_key(without_number(vendor))  # (its supplier number off, as one of a name's is picked: B-2794)
    supplier_province, ship_to_province = provinces(text, layout, our_name_keys(store) - {own})
    invoice_on = _iso_or_empty(values.get("invoice_date"))
    # The province a tax line names when its rate does not say: where it is delivered as best known (the vendor's
    # province is never stored as the ship-to, D-61).
    ours = getattr(getattr(reference, "tax", None), "our_province", "") or ""
    tax_lines = _tax_lines(
        values, round(subtotal + freight, 2), ship_to_province or ours or supplier_province,
        dt.date.fromisoformat(invoice_on) if invoice_on else None, [float(li.amount) for li in readings],
    )  # fmt: skip
    default_gl, key, found = "", vendor_key(vendor), None
    if store is not None and vendor:
        try:  # the vendor of two whose names read alike by its GST/HST number (B-1021)
            found = store.find_vendor(vendor, values.get("gst_hst_registration_number"))
        except Exception:  # an older store without the vendor table
            found = None
        default_gl = (found or {}).get("default_gl") or ""
        key = (found or {}).get("vendor_key") or key

    if not readings:  # no table the reader could split: one line for the whole subtotal
        said = PROGRESS_LINE if progress else "Invoice " + str(values.get("invoice_number") or "")
        readings_data = [(said, 1.0, subtotal, subtotal)]
    else:
        readings_data = [
            (li.description or f"Line {i}", li.quantity if li.quantity is not None else 1.0,
             li.unit_price if li.unit_price is not None
             else float(li.amount) / li.quantity if li.quantity else float(li.amount), float(li.amount))
            for i, li in enumerate(readings, 1)
        ]  # fmt: skip
    flags, taxes_printed = _printed(readings, tax_lines)  # each line's tax code and tax amounts, as printed
    # A line read as AP named it on an earlier invoice of the supplier: the text printed, said in its reasoning (D-120).
    printed_as = [li.read_as for li in readings]
    # A credit note that prints its lines without a sign but its subtotal negative: the lines are the credit (their
    # sum is minus the subtotal), not lines owed with a charge twice their size taking them back. The quantity
    # keeps its sign and the unit price carries the credit's, as the reader codes a credit's line.
    listed = round(sum(r[3] for r in readings_data), 2)
    if readings and subtotal < 0 < listed and abs(listed + subtotal) < 0.01:
        readings_data = [(d, q, -u, -a) for d, q, u, a in readings_data]
    tax_charged = _amount(values, "tax_total") or round(sum(t.tax_amount for t in tax_lines), 2)
    readings_data = _with_charges(capture, readings, readings_data, text, round(subtotal + freight, 2), freight,
                                  tax_charged, _amount(values, "grand_total"))  # fmt: skip
    # A tip printed between the tax and the total (a restaurant's "Gratuity 120.00"): a line with no tax, in the
    # subtotal, so the invoice adds up (B-931).
    tip = _tip_after_tax(text, round(_amount(values, "grand_total") - subtotal - freight - tax_charged, 2))
    if tip:
        readings_data.append((tip[0], 1.0, tip[1], tip[1]))
        flags.append("")
        subtotal = round(subtotal + tip[1], 2)
    company = companies.early(store, vendor, values.get("gst_hst_registration_number"), values.get("po_number"), text)
    evidence = _Evidence(vendor, feedback, reference, default_gl, key, addressed=addressed_to(text))
    evidence = _evidence(store, found, evidence, values, text, layout, company)
    hints: dict[int, str] = {}
    offered: dict[int, list[Candidate]] = {}
    worked = [li.quantity_from for li in readings]
    lines = [_coded_line(number, reading, evidence, printed_as[number - 1] if number <= len(printed_as) else "",
                         hints, offered, worked[number - 1] if number <= len(worked) else "")
             for number, reading in enumerate(readings_data, 1)]  # fmt: skip
    # Which taxes each line carries: the codes printed beside the lines, else the lines that make each tax charged
    # add up (not every tax on every line: a delivery or a service is often exempt from the provincial tax).
    lines, tax_lines = _taxed(lines, tax_lines, flags, text, ship_to_province or ours or supplier_province,
                              invoice_on, tip, supplier_province=supplier_province,
                              pst_number=str(values.get("pst_registration_number") or ""), feedback=feedback,
                              vendor=vendor, qst_number=str(values.get("qst_registration_number") or ""),
                              vendor_key=key)  # fmt: skip
    lines, tax_lines = _taxes_kept(lines, readings, taxes_printed), _progress_taxes(tax_lines, progress)

    # The coding's confidence_score is the Reading (D-89): how sure the header is. How sure the lines' accounts and
    # tax codes are is the Coding, worked out from the lines by the checks (``validation.coding_confidence``).
    confidence = reading_confidence(capture.fields)
    invoice_date = str(values.get("invoice_date") or "")
    try:
        dt.date.fromisoformat(invoice_date)
    except ValueError:
        invoice_date = dt.date.today().isoformat()  # the day it arrived; capture already flags the date as missing
    coding = InvoiceCoding(
        vendor_name=vendor,
        invoice_number=str(values.get("invoice_number") or ""),
        invoice_date=invoice_date,
        po_number=str(values.get("po_number") or ""),
        payment_terms=str(values.get("payment_terms") or ""),
        due_date=_iso_or_empty(values.get("due_date")),
        currency=str(values.get("currency") or default_currency(supplier_province)),
        supplier_province=supplier_province,
        ship_to_province=ship_to_province,
        gst_hst_registration_number=str(values.get("gst_hst_registration_number") or ""),
        qst_registration_number=str(values.get("qst_registration_number") or ""),
        pst_registration_number=str(values.get("pst_registration_number") or ""),
        remit_bank_account=bank_details(text),
        # a credit note: the invoice it credits, as printed (B-1521)
        original_invoice_number=credited_invoice(text)
        if capture.credit_note or _amount(values, "grand_total") < 0
        else "",
        subtotal=round(subtotal + freight, 2),
        tax_lines=tax_lines,
        tax_total=_amount(values, "tax_total") or round(sum(t.tax_amount for t in tax_lines), 2),
        grand_total=_amount(values, "grand_total"),
        confidence_score=confidence,
        line_items=lines,
    )
    return CodingResult(coding=coding, raw_response="", model=MODEL_NAME, attempts=0, hints=hints,
                        offered=offered)  # fmt: skip


def _freight(charges: Any, values: dict[str, Any], readings: list[Any], subtotal: float) -> float:
    """The charge read beside the subtotal that the coded subtotal counts: one read verified or likely; one read with
    doubt that the line table holds too ("S/H 18.00" below the subtotal and as a row) only when it is, to the cent,
    what the lines exceed the printed subtotal by, and the subtotal, it and the tax are the total read. Else 0.0.
    Nothing is worked out and no line added; a doubtful reading stays one to check (B-3668)."""
    if charges is None:
        return 0.0
    read = _amount(values, "other_charges")
    if charges.status in (VERIFIED, LIKELY):
        return read
    if not readings or "subtotal" not in values:
        return 0.0
    over = round(sum(float(li.amount) for li in readings) - subtotal, 2)
    taxed = _amount(values, "tax_total") or round(sum(_amount(values, f) for f, _t in _TAXES), 2)
    if read and abs(over - read) < 0.005 and abs(subtotal + read + taxed - _amount(values, "grand_total")) < 0.005:
        return read
    return 0.0


def _progress_values(values: dict[str, Any], layout: DocLayout | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(the reading's values, the progress billing read): a progress billing's own when it is one that adds up as
    printed (``reader.progress``, no release): the work this period the subtotal, each tax as printed and no other
    (it adds up without one: a supplier's template reading another layout's spot, B-2949), the total the one before
    the holdback (the work and the taxes), whatever totals the reader chose (its amount due is net of the holdback)."""
    progress = read_progress(layout_rows(layout)) if layout is not None else None
    if not progress or not progress["adds_up"] or progress["release"]:
        return values, None
    taxes = progress["taxes"]
    out = {**values, "subtotal": progress["this_period"], "tax_total": round(sum(taxes.values()), 2),
           "grand_total": round(progress["this_period"] + sum(taxes.values()), 2)}  # fmt: skip
    for field, tax_type in _TAXES:
        if tax_type in taxes:
            out[field] = taxes[tax_type]
        else:
            out.pop(field, None)
    out.pop("other_charges", None)
    return out, progress


def _progress_taxes(tax_lines: list[TaxLine], progress: dict[str, Any] | None) -> list[TaxLine]:
    """A progress billing's tax lines charged on the work less the holdback (not on all of it): at the rate that makes
    them, on that base. Charged on the work itself, as most are, they stay as they are (and any other invoice's)."""
    if not progress:
        return tax_lines
    held = progress["holdback"]
    net = round(progress["this_period"] - held, 2)
    if not held or not net:
        return tax_lines
    out = []
    for t in tax_lines:
        rate = next((r for r in _OFFICIAL.get(t.tax_type, ()) if abs(round(net * r, 2) - t.tax_amount) < 0.015), None)
        if rate is not None and all(abs(t.rate - r) > 1e-9 for r in _OFFICIAL.get(t.tax_type, ())):
            t = t.model_copy(update={"rate": rate, "taxable_amount": net})
        out.append(t)
    return out


_TIP_LABEL = re.compile(
    r"(?i)^\W*(?:tips?|gratuit(?:y|ies|é|e)s?|pourboires?|service\s+charge|frais\s+de\s+service)\b[^0-9\n]{0,24}"
)
_TAX_LABEL = re.compile(r"(?i)\b(?:gst|hst|pst|qst|rst|tps|tvq|tvh|tax(?:es)?|taxe)\b")
_TOTAL_LABEL = re.compile(r"(?i)\b(?:total|amount\s+due|balance\s+due|montant\s+d[uû])\b")
_LINE_AMOUNT = re.compile(r"(?<![\d.,])-?\$?\s?\d{1,3}(?:[ ,]\d{3})*(?:[.,]\d{2})(?![\d])")


def _tip_after_tax(text: str, gap: float) -> tuple[str, float] | None:
    """(its label, amount) of a tip, gratuity or service charge printed after a tax line and before the total, whose
    amount is what the subtotal and the tax fall short of the total by (``gap``); None when there is none."""
    if gap < 0.01 or not text:
        return None
    rows = [r.strip() for r in text.splitlines() if r.strip()]
    taxed = False
    for i, row in enumerate(rows):
        if _TOTAL_LABEL.search(row) and taxed and not _TIP_LABEL.match(row) and "sub" not in row.lower():
            return None  # the total came first
        if _TAX_LABEL.search(row) and not _TIP_LABEL.match(row):
            taxed = True
            continue
        m = _TIP_LABEL.match(row)
        if not (m and taxed):
            continue
        after = row[m.end() :] + " " + (rows[i + 1] if i + 1 < len(rows) else "")
        found = _LINE_AMOUNT.search(after)
        if found and abs(_money_of(found.group(0)) - gap) < 0.01:
            return " ".join(m.group(0).split()).strip(" :").capitalize() or "Gratuity", gap
    return None


def _money_of(text: str) -> float:
    digits = re.sub(r"[^\d.,-]", "", text)
    if "," in digits and digits.rfind(",") > digits.rfind("."):  # 1.234,56
        digits = digits.replace(".", "").replace(",", ".")
    try:
        return float(digits.replace(",", ""))
    except ValueError:
        return 0.0


def _taxed(lines: list[LineItem], tax_lines: list[TaxLine], flags: list[str], text: str, province: str,
           invoice_on: str, tip: bool, **vendor: Any) -> tuple[list[LineItem], list[TaxLine]]:  # fmt: skip
    """The lines with their tax codes (``tax_codes``; a voluntary tip is no taxable supply), then the tax lines with
    what each tax was charged on, now that the codes say which lines carry it (``line_tax.settled_tax_lines``)."""
    from ..coding.line_tax import OUT_OF_SCOPE, settled_tax_lines

    lines = tax_codes(lines, tax_lines, flags, text, province, invoice_on, **vendor)
    if tip:
        lines[-1] = lines[-1].model_copy(update={"taxes_applied": [], "tax_exempt": [], "tax_status": OUT_OF_SCOPE})
    return lines, settled_tax_lines(lines, tax_lines, _rates_in_force(province, invoice_on))


def _rates_in_force(province: str, invoice_on: str = "") -> Callable[[str, str], float | None]:
    """``rate_for(tax_type, province)``: a tax's official rate on the invoice's date, in the province its tax line
    names, else where the invoice is supplied (``province``). None without a rate table, or where it is not levied."""
    table = _rate_table()
    try:
        on = dt.date.fromisoformat(invoice_on) if invoice_on else None
    except ValueError:
        on = None

    def rate_for(tax_type: str, tax_province: str) -> float | None:
        where = tax_province or province
        if table is None or (tax_type != "GST" and where not in PROVINCE_VALUES):
            return None
        return table.rate_for(tax_type, where if where != OUTSIDE_CANADA else "", on)

    return rate_for


def tax_codes(lines: list[LineItem], tax_lines: list[TaxLine], flags: list[str], text: str, province: str,
              invoice_on: str = "", keep: list[int] | None = None, *, supplier_province: str | None = None,
              pst_number: str | None = None, feedback: list[dict[str, Any]] | None = None,
              vendor: str = "", qst_number: str | None = None,
              vendor_key: str | None = None) -> list[LineItem]:  # fmt: skip
    """The lines with their tax codes (``line_tax.prefill``): ``flags`` the tax-code cell read on each line, ``text``
    the page text (its legend: "Tax codes: G = GST 5%, R = Manitoba RST 7%"), the official rates in force on the
    invoice's date where it is supplied; ``feedback`` (the learning memory) and ``vendor``: the codes AP approved on
    the vendor's similar lines before (``line_tax.learned_codes``, D-70)."""
    from ..coding.line_tax import learned_codes, parse_legend, prefill

    rate_for = _rates_in_force(province, invoice_on)
    # A vendor out of the province of supply, or without a PST (QST) number that charges none (B-715, B-719): the
    # provincial tax it does not charge on a line is due (self-assess). The codes learned are only those approved
    # where the vendor collected the provincial taxes as it does now (B-760).
    from ..coding.line_tax import uncollected

    missing = uncollected(province, supplier_province, pst_number, qst_number, tax_lines)
    learned = learned_codes(lines, feedback, vendor, province, missing, vendor_key) if feedback and vendor else None
    return prefill(lines, tax_lines, flags, parse_legend(text), keep=keep or [], rate_for=rate_for,
                   vendor_collects={t: t not in missing for t in ("PST", "QST")}, learned=learned,
                   learned_alike=True).lines  # fmt: skip


def _iso_or_empty(value: Any) -> str:
    try:
        return dt.date.fromisoformat(str(value)).isoformat() if value else ""
    except ValueError:
        return ""


def text_layout(text: str) -> DocLayout:
    """A text invoice (.md, .txt: an invoice already typed out, tables in markdown or HTML) as a layout the rule
    reader reads, like a PDF's text layer: its characters are exact. Pages are split where the text marks a page
    break."""
    from ..capture.transcript import layout_from_transcript
    from .figures import PAGE_BREAK

    pages = [page for page in (text or "").replace("\f", PAGE_BREAK).split(PAGE_BREAK) if page.strip()] or [""]
    layout = layout_from_transcript(pages)
    return DocLayout(layout.pages, "text")


def local_extraction(path: str | Path, layout: DocLayout | None = None) -> ExtractionResult:
    """The page text as the local reader saw it (text layer, or OCR for scans), for search and the review page."""
    from .figures import PAGE_BREAK

    path = Path(path)
    layout = layout or build_layout(path)
    words = list(layout.words())
    ocr_conf = [w.conf for w in words if w.source == "ocr"]
    content = f"\n\n{PAGE_BREAK}\n\n".join("\n".join(line.text for line in page.lines) for page in layout.pages)
    return ExtractionResult(
        progress=read_progress(layout_rows(layout)),  # a progress billing's amounts (D-274)
        source=str(path),
        model_id=f"local-{layout.source}",
        content=content,
        page_count=len(layout.pages),
        mean_word_confidence=(sum(ocr_conf) / len(ocr_conf)) if ocr_conf else None,
        low_confidence_word_count=sum(1 for c in ocr_conf if c < 0.8),
    )
