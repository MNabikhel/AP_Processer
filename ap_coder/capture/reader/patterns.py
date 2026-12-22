# ruff: noqa: E501  (label and pattern tables read best one per line)
"""Fields read from their shape alone (tax numbers, dates, the vendor's name...)."""

from __future__ import annotations

import re
from contextvars import ContextVar

from ..normalize import (
    find_gst_numbers,
    find_pst_numbers,
    find_qst_numbers,
    looks_like_money,
    luhn_ok,
    parse_dates,
)
from ..types import (
    BILL_TO_READING,
    RIVAL_NAME,
    UNMEASURED,
    Box,
    DocLayout,
    Line,
    PageLayout,
    Reading,
    Word,
    union_all,
)
from ._common import (
    _AS_PRINTED,
    _HEAD,
    _LABEL_SHAPE,
    _table_header_line,
    plain,
    plain_with_offsets,
    us_address,
)
from .spatial import (
    _below,
    _right_of,
)
from .values import (
    _boxes,
    _label_hits,
    _min_conf,
    _ocr_name_fix,
    _span_words,
)

# The customer's own numbers, also as OCR prints the words ("C1ient", "Cust0mer").
_CUSTOMER_WORD = re.compile(r"c[l1i|]ient|cust[o0]mer|y[o0]ur|v[o0]tre|acheteur|buyer")


def _registration_numbers(layout: DocLayout) -> dict[str, list[Reading]]:
    """The registration numbers printed. One printed for the customer (in the bill-to block, after "Client:") is
    read "+bill-to" (``BILL_TO_READING``): it may be the customer's, and is never verified on its own."""
    gst: list[Reading] = []
    qst: list[Reading] = []
    pst: list[Reading] = []
    for line in layout.lines():
        text = line.text
        lower = plain(text)
        bill_to = _in_bill_to(layout, line)
        for value, a, b, valid in find_gst_numbers(text):
            words = _span_words(line, a, b)
            score = (0.95 if valid else 0.55) * _min_conf(words)
            near = lower[max(0, a - 40) : a]
            if re.search(r"gst|hst|tps|tvh|bn\b|business|entreprise|reg", near):
                score = min(1.0, score + 0.03)
            if _CUSTOMER_WORD.search(near):
                continue  # the customer's own number, printed for them
            if bill_to:
                score *= 0.35
            if line.box.page == 1 and line.box.cy < 0.3:
                score = min(1.0, score + 0.02)
            method = "pattern" + (BILL_TO_READING if bill_to else "")
            gst.append(Reading("gst_hst_registration_number", value, text[a:b], _boxes(words), score, method))
        for value, a, b in find_qst_numbers(text):
            words = _span_words(line, a, b)
            score = 0.95 * _min_conf(words)
            near = lower[max(0, a - 40) : a]
            customer = bool(_CUSTOMER_WORD.search(near)) or bill_to
            if customer:
                score *= 0.35
            method = "pattern" + (BILL_TO_READING if customer else "")
            qst.append(Reading("qst_registration_number", value, text[a:b], _boxes(words), score, method))
        for value, a, b in find_pst_numbers(text):
            words = _span_words(line, a, b)
            score = 0.9 * _min_conf(words)
            customer = bool(_CUSTOMER_WORD.search(lower[max(0, a - 40) : a])) or bill_to
            if customer:
                score *= 0.35
            method = "pattern" + (BILL_TO_READING if customer else "")
            pst.append(Reading("pst_registration_number", value, text[a:b], _boxes(words), score, method))
    if not gst:
        gst = _bare_business_numbers(layout)
    if not qst:
        qst = _bare_qst_numbers(layout)
    return {"gst_hst_registration_number": gst, "qst_registration_number": qst, "pst_registration_number": pst}


# A GST/HST number's label: "GST/HST Registration No.:", "HST #", "HST Number:", "GST No.", "TPS/TVH no".
_GST_REG_LABEL = re.compile(
    r"(?<![a-z])(?:gst|hst|tps|tvh)(?:\s*/\s*(?:gst|hst|tps|tvh))?(?:\s*\(\s*[a-z]{2}\s*\))?\s*(?:reg(?:istration|\.)?|registration)?\s*"
    r"(?:no\b\.?|nos?\.|number|num\b\.?|#|n\s?°)\s*:?\s*"
    r"|(?<![a-z])(?:gst|hst|tps|tvh)(?:\s*/\s*(?:gst|hst|tps|tvh))?\s*reg(?:istration|\.)?\s*:?\s*"
    # French puts the "No" first: "No TPS :", "N° de TPS", "Numéro de TVH" (B-1541).
    r"|(?<![a-z])(?:no\b\.?|n\s?°|nº|numero)\s*(?:de\s*)?(?:la\s*)?(?:gst|hst|tps|tvh)(?:\s*/\s*(?:gst|hst|tps|tvh))?"
    r"\s*:?\s*"
)
# A QST number's label, the number after it printed without its TQ program account: "No TVQ : 1234567890",
# "QST: 1234567890", "TVQ no 1234567890" (B-1541).
_QST_REG_LABEL = re.compile(
    r"(?<![a-z])(?:(?:no\b\.?|n\s?°|nº|numero)\s*(?:de\s*)?(?:la\s*)?)?(?:qst|tvq)(?:\s*/\s*(?:qst|tvq))?\s*"
    r"(?:reg(?:istration|\.)?\s*)?(?:no\b\.?|nos?\.|number|num\b\.?|#|n\s?°)?\s*:?\s*"
)
_TEN_DIGITS = re.compile(r"^(\d{10})(?![\d.,%])")

_OTHER_PARTY = re.compile(
    r"purchaser|buyer|carrier|sub\s*-?\s*contractor|exempt|recipient|agent|broker|shipper|consignee|customer|client"
)

_NINE_DIGITS = re.compile(r"^(\d{9}|\d{5}\s\d{4}|\d{3}\s\d{3}\s\d{3})(?![\d.,%])")


def _bare_business_numbers(layout: DocLayout) -> list[Reading]:
    """The supplier's business number printed without its RT program account, after its GST/HST label: "HST #
    108162333", or on the line under "GST/HST Registration No.:". Read as the nine digits, "label-bn", marked
    ``UNMEASURED`` (the benchmark prints the whole number); not for a customer's number (bill-to block, "Client")."""
    out: list[Reading] = []
    for page in layout.pages:
        for line in page.lines:
            p = plain(line.text)
            for m in _GST_REG_LABEL.finditer(p):
                if _CUSTOMER_WORD.search(p[max(0, m.start() - 40) : m.start()]) or _OTHER_PARTY.search(
                    p[max(0, m.start() - 40) : m.start()]
                ):
                    continue  # "Client HST #", "Purchaser's HST #", "Carrier HST #": another party's number
                bill_to = _in_bill_to(layout, line)
                spots = [(line, m.end())]
                if not p[m.end() :].strip():
                    # The number beside the label, or under it.
                    spots += [(o, 0) for o in _right_of(page.lines, line)[:1]]
                    spots += [(o, 0) for o in _below(page.lines, line, line.box)[:1]]
                for where, at in spots:
                    rest = where.text[at:].strip()
                    got = _NINE_DIGITS.match(rest)
                    if not got or re.match(r"[\s.:-]*[RT]", rest[got.end() :], re.I):
                        continue  # "232672980-RT-0001" misread: the whole number is printed, not read here
                    digits = re.sub(r"\s", "", got.group(1))
                    a = where.text.find(got.group(1), at)
                    words = _span_words(where, a, a + len(got.group(1)))
                    score = (0.9 if luhn_ok(digits) else 0.5) * _min_conf(words) * (0.35 if bill_to else 1.0)
                    out.append(Reading("gst_hst_registration_number", digits, got.group(1), _boxes(words), score,
                                       "label-bn" + UNMEASURED + (BILL_TO_READING if bill_to else "")))  # fmt: skip
                    break
    return out


def _bare_qst_numbers(layout: DocLayout) -> list[Reading]:
    """The supplier's QST number printed without its TQ program account, after its label on the same line: read as
    the ten digits, marked ``UNMEASURED`` as the bare business number is; not for another party's (B-1541)."""
    out: list[Reading] = []
    for line in layout.lines():
        p = plain(line.text)
        for m in _QST_REG_LABEL.finditer(p):
            before = p[max(0, m.start() - 40) : m.start()]
            if _CUSTOMER_WORD.search(before) or _OTHER_PARTY.search(before):
                continue
            rest = line.text[m.end() :]
            got = _TEN_DIGITS.match(rest)
            if not got or re.match(r"[\s.:-]*T", rest[got.end() :], re.I):
                continue  # the whole number is printed (and read by find_qst_numbers) or misread
            a = m.end()
            words = _span_words(line, a, a + 10)
            bill_to = _in_bill_to(layout, line)
            score = 0.85 * _min_conf(words) * (0.35 if bill_to else 1.0)
            out.append(Reading("qst_registration_number", got.group(1), got.group(1), _boxes(words), score,
                               "label-qst" + UNMEASURED + (BILL_TO_READING if bill_to else "")))  # fmt: skip
            break
    return out


# "Bill-To" as "Bill To", "Billing Address" (B-2784).
_BILL_TO = re.compile(r"^(bill(?:ed)?[\s-]*to|charged?[\s-]*to|sold[\s-]*to|ship[\s-]*to|invoice[\s-]*to|deliver[\s-]*to|for\s*:|to\s*:|"
                      r"(?:service|billing|shipping)\s*address|"
                      # French as "Facturé à" and as "Facturer à" (B-2783).
                      r"account\s*(?:holder|name)|customer|client|factur(?:[ée]|er)\s*a|vendu\s*a|livr(?:[ée]|er)?\s*a|"
                      r"expedier?\s*a|adresse\s*de\s*(?:livraison|facturation)|attention|attn|"
                      # The customer under another name (B-1542): "Prepared for:", "Destinataire :", "Adressé à :".
                      r"prepared\s*for|purchaser|buyer|recipient|destinataire|adresse\s*a)(?:\b|(?<=:))")  # fmt: skip


def _bill_to_regions(layout: DocLayout) -> list[Box]:
    """Rough areas holding the customer's address (below a 'Bill to'-style label)."""
    regions = []
    lines = list(layout.lines())
    for line in lines:
        m = _BILL_TO.match(plain(line.text))
        if m:
            b = line.box
            regions.append(Box(b.page, b.x0 - 0.01, b.y0 - 0.002, min(1.0, b.x0 + 0.42), b.y1 + 0.12))
            if not plain(line.text)[m.end() :].strip(" :#-") and (region := _block_beside(lines, line)):
                regions.append(region)
    return regions


def _block_beside(lines: list[Line], label: Line) -> Box | None:
    """The customer's block beside a bare bill-to label: "Customer:" at the left margin, the name in a column far to
    its right (B-2642). Only when no name or address is under the label (else its block is there, and what is level
    with it is another: the supplier's letterhead or remit-to; labels such as "Facturer à" or "Account No." may be,
    B-2782), from a line beside it that is no heading of its own, down to a heading, a GST/HST number or a gap, and
    not into the next column (B-2781)."""
    b = label.box
    beside = [o for o in lines if o.box.page == b.page and o.box.x0 > b.x1
              and abs(o.box.cy - b.cy) < 0.5 * max(b.height, o.box.height)]  # fmt: skip
    if not beside:
        return None
    value = min(beside, key=lambda o: o.box.x0)
    v = value.box
    left = Box(b.page, b.x0, b.y0, max(b.x1, v.x0 - 0.03), b.y1)  # under the label, short of the value's column
    if any(_name_or_address(o) for o in _below(lines, label, left)):
        return None
    block, at = [], [value]
    while at and at[0].box.y0 < v.y1 + 0.12 and not _a_heading(at[0]) and not find_gst_numbers(at[0].text):
        block.append(at[0])
        # Always down the page: two overlapping lines under a point tall are each "below" the other.
        at = [o for o in _below(lines, at[0], v) if o.box.y0 > at[0].box.y0][:1]
    if not block:
        return None
    x1 = min([1.0, v.x0 + 0.42] + [o.box.x0 for o in _right_of(lines, value)])
    return Box(v.page, v.x0 - 0.01, v.y0 - 0.002, x1, block[-1].box.y1 + 0.002)


def _a_heading(line: Line) -> bool:
    """``line`` is a label or heading of its own, never the customer's: a field's ("Invoice #: 118204", "Due Date"),
    a bill-to label ("Ship To"), or the supplier's ("Remit To", "Vendor", "From", "Pay To")."""
    p = plain(line.text)
    return (":" in line.text or bool(_label_hits(line)) or bool(_BILL_TO.match(p)) or bool(_SELLER_LABEL.match(p))
            or bool(_REMIT.match(p)) or bool(re.match(r"pay\s*to\b", p)))  # fmt: skip


def _name_or_address(line: Line) -> bool:
    """``line`` is a line of a party's block: a company's name ("Maple Ridge Holdings Ltd."), a street address or PO
    box, or a postal code; never a label ("Facturer à", "Address", "Account No. 10045", "Cust. ID 10045": no ZIP
    code, as ``us_address`` would read it, Idaho's)."""
    p = plain(line.text).strip()
    return bool(_COMPANY.search(p) or _STREET_START.match(p) or _POSTAL_CODE.search(line.text))


_REGIONS: ContextVar[tuple[DocLayout, list[Box]] | None] = ContextVar("bill_to_regions", default=None)

# The company's own names as vendor keys (``Store.our_names``): the customer's, never read as the supplier (B-2642).
# Set by whoever reads an invoice for a store (``offline_coder.read_invoice``).
OUR_NAMES: ContextVar[frozenset[str]] = ContextVar("our_names", default=frozenset())


def _in_bill_to(layout: DocLayout, line: Line) -> bool:
    cached = _REGIONS.get()
    if cached is None or cached[0] is not layout:  # identity, not id(): ids are reused after a layout is freed
        cached = (layout, _bill_to_regions(layout))
        _REGIONS.set(cached)
    for r in cached[1]:
        b = line.box
        if b.page == r.page and r.x0 <= b.cx <= r.x1 and r.y0 <= b.cy <= r.y1:
            return True
    return False


_COMPANY = re.compile(r"\b(inc|lnc|ltd|ltee|itee|limited|limitee|llc|llp|lp|l\.p|ulc|plc|corp|corporation|co\.|company|cie|enr|"
                      r"s\.?e\.?n\.?c|s\.e\.c|products|gmbh|ag|kg|b\.v|n\.v|s\.a\.?s?|sarl|eurl|sas|s\.r\.l|s\.p\.a|sdn\.?\s*bhd|bhd|pvt|pte|"
                      r"group|groupe|services|solutions|supply|supplies|industries|technologies|consulting|"
                      r"distribution|holdings|partners|associates|enterprises|entreprises)\b\.?", re.I)  # fmt: skip

# A company's legal form ending its name: "... Mechanical Contracting Services Ltd.", "... et Associés Ltée".
_LEGAL_END = re.compile(r"(?<![a-z])(?:inc|incorporated|ltd|ltee|limited|limitee|corp|corporation|co|company|cie|llc|llp|"
                        r"lp|ulc|plc|enr|s\.?e\.?n\.?c(?:\.?r\.?l)?)\.?$")  # fmt: skip


# A numbered company's number: "9417-2288 Québec inc.", "1234567 Canada Inc.", "2876543 Ontario Limited".
_NUMBERED_COMPANY = re.compile(
    r"^(?:\d{4}\s?-\s?\d{4}(?=\s+quebec\s)|\d{6,10}(?=\s+(?:canada|quebec|ontario|british\s+columbia|b\.?c\.?|alberta|"
    r"manitoba|saskatchewan|nova\s+scotia|new\s+brunswick|nouveau-brunswick|n\.?b\.?)\s))"
)


def _name_digits(name: str) -> int:
    """How many digits ``name`` has, a numbered company's number apart: a name has few, an address or a phone more."""
    p = plain(name).strip()
    if _LEGAL_END.search(p):
        p = _NUMBERED_COMPANY.sub("", p)
    return sum(c.isdigit() for c in p)


def _long_name(text: str) -> bool:
    """``text`` may be a long company name rather than a sentence: its legal form at the end and every word of four
    letters or more capitalised ("Western Canada Industrial Maintenance and Mechanical Contracting Services Ltd.", not
    "Please make cheques payable to Western Canada Maintenance Ltd.")."""
    return bool(_LEGAL_END.search(plain(text).strip())) and all(w[:1].isupper() for w in text.split() if len(w) > 3)


_NOT_NAME = re.compile(r"^(invoice|facture|credit\s*memo|debit\s*(?:note|memo)|avis\s*de\s*credit|(?:sales|tax|commercial|proforma|pro\s*forma)\s*invoice|please\s*pay|your\b|votre\b|credit\s*note|note\s*de\s*credit|statement|page\b|date|bill|"
                       r"ship|sold|remit|total|amount|description|qty|www\.|http|tel|phone|fax|email|courriel|"
                       r"gst|hst|tps|tvq|qst|po\b|p\.o|account|terms|due|original|copy|duplicata|paid|"
                       r"customer|client|attention|attn|from|de\s*:|to\s*:|a\s*:|bon\s*de)", re.I)  # fmt: skip

_REMIT = re.compile(r"(?:make\s*(?:all\s*)?cheques?\s*payable\s*to|payable\s*(?:to|a\s*l'ordre\s*de)|"
                    r"remit\s*(?:payment\s*)?to|pay\s*to\s*the\s*order\s*of|libeller\s*(?:le|les)?\s*cheques?\s*a|"
                    r"remit(?:tance)?\s*address|send\s*(?:all\s*)?payments?\s*to|"
                    r"mail\s*(?:all\s*)?(?:payments?\s*|remittances?\s*)?to(?![a-z]))\s*:?\s*",
                    re.I)  # fmt: skip

# A column's label OCR or the PDF's text ran onto the end of a name: "REMIT TO Sinclair Broadcast G Advertiser".
_REMIT_WHERE = re.compile(r"(?:the\s*)?(?:bank|address|account|following|below)\s*:?")

_ACCOUNT_NAME = re.compile(r"^(?:a/c|account|beneficiary)\s*name\s*:\s*", re.I)  # "A/C Name: MICROSOFT CANADA INC"

_TRAILING_LABEL = re.compile(
    r"\s+(?:advertiser|agency|buyer|product|customer|client|salesperson|station|brand)\s*:?$", re.I
)

_LEGAL_FORMS = {"LP", "LLP", "LLC", "INC", "LTD", "CO", "PLC", "SA", "SAS", "ULC", "SRL"}

_LOGO_MARKS = "■□▪▫◆◇◊●○•·►▶★☆|*~"  # a logo's mark as OCR reads it, at the start of the name's line


def _without_logo_initials(words: list[Word]) -> list[Word]:
    """Drop a logo's initials printed on the name's line: "BT Bluewater Telecom" -> "Bluewater Telecom"; and a mark
    with no letter or digit in it, OCR's reading of a logo: "■ Birchmount Logistics Limited", "•Acme Supply"."""
    words = list(words)
    while words and not any(ch.isalnum() for ch in words[0].text):
        words.pop(0)
    while words and not any(ch.isalnum() for ch in words[-1].text):
        words.pop()
    if words and words[0].text[0] in _LOGO_MARKS:
        words[0] = Word(words[0].text.lstrip(_LOGO_MARKS + " "), words[0].box, words[0].conf, words[0].source)

    def initials_of(ws: list[Word], n: int) -> str:
        # Word starts, and capitals inside words OCR glued together ("BirchmountHydraulics").
        caps = [
            c
            for w in ws
            for i, c in enumerate(w.text)
            if c.isalpha() and (i == 0 or (c.isupper() and w.text[i - 1].islower()))
        ]
        return "".join(caps[:n]).upper()

    out = list(words)
    if len(out) > 2 and re.fullmatch(r"[A-Z]", out[-1].text) and out[-2].text.strip(".,").upper() in _LEGAL_FORMS:
        out = out[:-1]  # a logo's initial OCR read after the legal form: "Prairie Landscaping LP P"
    for i in (0, -1):
        if len(out) < 2:
            break
        tok = out[i].text.strip(".")
        # "LP" after "Lakeshore Plumbing" is the legal form, not the logo
        if 2 <= len(tok) <= 3 and tok.isalpha() and tok.isupper() and not (i == -1 and tok in _LEGAL_FORMS):
            rest = out[1:] if i == 0 else out[:-1]
            if initials_of(rest, len(tok)) == tok:
                out = rest
    return out


_CONTACT = re.compile(
    r"@|www|https?:|\.(?:com|ca|net|org|qc\.ca)\b|^(?:bureau|suite|unit|local|apt|room|piece)\s*\d|"
    r"^(?:issued|dated?|due|terms|conditions|page|tel|phone|fax|ph(?=\s*[.:#(\d])|p(?:\.|\s?/)?\s?o\.?\s*date|podate|payment|"
    r"echeance|modalites|reference|ref|c/o|attn|attention|payments?\s+received|balance\s+(?:forward|due|brought))\b|"
    r":\s*$|^\d+(?:\s*,\s*|\s+)(?:[a-z]+\.?\s+)*(?:rue|boul|blvd|ave|av|st|rd|road|street|chemin|ch|route|hwy|dr|way|cres|pkwy)\b|"
    r"\s-\s(?:jan|feb|fev|mar|apr|avr|may|mai|jun|juin|jul|juil|aug|aou|sep|oct|nov|dec)"  # "Consulting services - September": a line item
)

_COLUMN_WORD = re.compile(r"^(?:net\s*\d+|code|item\s*code|part\s*(?:#|no\.?)|sku|uom|unit|ref\.?|#)$")

_POSTAL_CODE = re.compile(r"[A-Za-z]\d[A-Za-z]\s?\d[A-Za-z]\d|,\s*(?:ON|QC|BC|AB|MB|SK|NS|NB|NL|PE|YT|NT|NU)(?![a-z])")

_TITLE_PREFIX = re.compile(
    r"^(?:sales\s*|tax\s*|commercial\s*)?(?:invoice|facture)\s*(?:#|no\.?|n°)?\s*[a-z]{0,3}[\d/-]*\d\S*\s+"
)

# The title printed on the row of the name, right after its legal form: "Polar Heating ULC CREDIT MEMO".
_TITLE_AFTER = re.compile(
    r"\b(?:inc|ltd|ltee|limited|limitee|corp|corporation|llp|ulc|lp|enr)\b\.?\s+((?:return|sales|tax|commercial|rental|service|"
    r"progress)?\s*(?:invoice|facture|credit(?:\s+(?:memo|note|adjustment|invoice))?|note\s+de\s+credit|statement|quotation|quote)"
    r"(?:\s*(?:no\b\.?|n°|#|number)?[\s:#]*[a-z]{0,4}-?\d[\w/-]*)?)$"
)

_ATTENTION = re.compile(r"^(?:attn|attention|a\s*l'?\s*attention\s*de|c\s*/\s*o)\b|^accounts\s*payable\b")


def _over_attention(lines: list[Line], line: Line) -> bool:
    """``line`` is printed just over an "Attn: Accounts Payable" or "c/o ..." line starting where it starts: a
    customer's name in its address block."""
    h = max(line.box.height, 0.008)
    return any(
        other is not line
        and abs(other.box.x0 - line.box.x0) < 0.02
        and 0 < other.box.cy - line.box.cy < 2.2 * h
        and _ATTENTION.match(plain(other.text).strip())
        for other in lines
    )


# Lines at the top of a page that are no supplier's name, however they are printed (sweep 4, real invoices): a
# document's title or a section's heading ("SAMPLE INVOICE WITH REQUIRED INFORMATION", "Summary of charges",
# "Sommaire des frais"), a form's placeholder ("Company Name", "Address Line1"), a receipt's staff or table line
# ("Server: Bhomik", "Table 23"), a field's label with its value ("Guest Name: Sanjay"), and a city or province
# printed alone ("VAUGHAN ON", "Montreal,Quebec", "Toronto").
_TITLE_WORDS = re.compile(
    r"(?<![a-z])(?:invoices?|invoicing|facture|facturation|receipt|recu|statement|summary|sommaire|details|"
    r"requirements|rechnung(?:en)?|gutschrift|factura|fattura|factuur|bon\s+de\s+commande|purchase\s+order|quotation|"
    r"soumission|estimate|devis|charges|frais|contact(?:ez)?|renseignements|information|inquiries|questions|"
    r"thank\s+you|merci|important|message|notice)(?![a-z])"
)

_PLACEHOLDER = re.compile(
    r"^(?:(?:registered\s+)?(?:company|business|vendor|supplier|legal)\s+name|address(?:\s*line\s*\d*)?|"
    r"postal\s+code|(?:city|province)(?!\s+of\s+[a-z])|phone|logo|your\s+(?:company|logo|name))\b"
)

_STAFF = re.compile(
    r"^(?:server|cashier|caissiere?|serveu(?:r|se)|table|tbl|guests?|host|clerk|operator|register|till|"
    r"trans(?:action)?|chk|check\s*#|check\s*(?:in|out)|cover|station|terminal|store\s*#|order\s*#)(?![a-z])"
)

_FIELD_AND_VALUE = re.compile(r"^[a-z][a-z .'/#-]{1,24}:\s*\S")

# A receipt's other words: "SEE BACK", "SALE", "PROMO****", "Welcome", "Customer copy"; a slogan ("always more for
# less!"); a line item ("+MASHED POTATO").
_RECEIPT_WORDS = re.compile(
    r"^(?:see\s+back|sale|promo|welcome|bienvenue|thank|merci|customer\s+copy|copie\s+client|duplicate|reprint|"
    r"approved|approuvee?|void|annule)(?![a-z])|!\s*$|^[+=]"
)

_PROVINCES = (
    r"ontario|quebec|british\s+columbia|alberta|manitoba|saskatchewan|nova\s+scotia|new\s+brunswick|"
    r"newfoundland(?:\s+and\s+labrador)?|prince\s+edward\s+island|yukon|nunavut|northwest\s+territories"
)

_CITIES = (
    r"toronto|montreal|vancouver|calgary|edmonton|ottawa|winnipeg|quebec(?:\s+city)?|hamilton|kitchener|london|"
    r"victoria|halifax|oshawa|windsor|saskatoon|regina|st\.?\s+john'?s|barrie|kelowna|abbotsford|sherbrooke|"
    r"guelph|kingston|moncton|trois-rivieres|saguenay|levis|laval|gatineau|longueuil|mississauga|brampton|"
    r"markham|vaughan|richmond(?:\s+hill)?|burnaby|surrey|oakville|burlington|scarborough|north\s+york|"
    r"etobicoke|waterloo|whitby|ajax|pickering|thornhill|concord|woodbridge|brossard|terrebonne|"
    r"repentigny|boucherville|dorval|pointe-claire|saint-laurent|anjou|lachine|verdun|montreal-nord"
)

_COUNTRIES = (
    r"canada|usa|u\.s\.a\.?|united\s+states(?:\s+of\s+america)?|united\s+kingdom|deutschland|germany|france|"
    r"espana|spain|italia|italy|nederland|netherlands|belgique|belgie|osterreich|schweiz|suisse|portugal|mexico"
)

_PLACE = re.compile(
    rf"^(?:(?:{_CITIES})(?:\s*,?\s*(?:{_PROVINCES}|on|qc|bc|ab|mb|sk|ns|nb|nl|pe|yt|nt|nu|{_COUNTRIES}))?|"
    rf"(?:[a-z.'-]+\s*){{1,3}},?\s*(?<![a-z])(?:{_PROVINCES}|on|qc|bc|ab|mb|sk|ns|nb|nl|pe|yt|nt|nu)|"
    rf"(?:[a-z.'-]+\s*){{1,3}},\s*(?:{_COUNTRIES})|"
    rf"(?:{_PROVINCES}|{_COUNTRIES}))"
    r"\s*[.,]?$"
)

# A street address: "15Wertheim Court", "70 La Gauchetiere Ouest, 2etage", "Jalan SS 15/4B".
_ADDRESS_LINE = re.compile(
    r"^(?:\d+[a-z]?[\s,-]*(?:[a-z.'-]+\s+){0,4}(?:rue|boul|blvd|ave|av|avenue|st|street|rd|road|chemin|ch|route|hwy|"
    r"dr|drive|way|cres|crescent|pkwy|court|ct|lane|ln|place|pl|ouest|est|nord|sud|west|east|north|south|square|sq)"
    r"(?![a-z])|(?:jalan|jln|lorong)(?![a-z]))"
)

_GLUED_TITLE_WORDS = re.compile(r"invoice|facture|renseignements|summary|sommaire|statement|account|question")

_CURRENCY_CODE = re.compile(r"^(?:eur|usd|cad|gbp|chf|aud|jpy|inr|myr|idr|sgd|nzd|mxn)$")

_LIST_ITEM = re.compile(r"^\(?\d{1,2}[.)]\s")  # "2. Vendor's FULL LEGAL NAME, remit": a numbered note

# A legal form OCR glued to the name: "CONTOSOLTD.", "AcmeInc".
_GLUED_FORM = re.compile(r"[a-z]{3}(?:ltd|inc|llc|gmbh|ltee|corp)\b\.?", re.I)

# Lines at the top of English vendor PDFs that name no supplier (sweep 4): a letter's subject line and salutation
# ("Subject: Ongoing Planning Services", "Dear Scott,", "Mr. Scott Surette"), a column's or a box's label printed alone
# ("Advertiser", "AGENCY", "Sales Office", "Product"), a month of a usage chart ("Dec", "Nov 2012"), opening hours
# ("Monday to Friday 8:30 am - 4:30 pm.", "Closed Saturday, Sunday, and Stat. Holidays").
_MONTH_WORDS = r"jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"

_WEEKDAYS = r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun"

_TERMS_ALONE = re.compile(r"^net\s*\d{1,3}(?!\d)")  # payment terms in a header's cell: "Net 30 jours"

_NOT_A_PARTY = re.compile(
    r"^(?:subject|re|regarding|reference|object)\s*:|^(?:dear|mr|mrs|ms|miss|messrs)\b\.?\s|"
    r"^(?:advertiser|agency|buyer|product|brand|station|salesperson|sales\s*(?:office|region|rep(?:resentative)?)|"
    r"account\s*executive|contractor|actual|estimated?|program|campaign|market|demo|revision|comments?|remarks?)"
    r"(?:\s*(?:no\b\.?|#|code|name|id\b))?\s*:?$|"
    rf"^(?:{_MONTH_WORDS})[a-z]*\.?(?:[\s-]*\d{{2,4}})?$|"
    rf"^(?:closed|open|hours)\b.*\b(?:{_WEEKDAYS}|holidays?)\b|^(?:{_WEEKDAYS})\b.*\d\s*(?:am|pm|a\.m|p\.m)\b"
)


# A document's title or a form's box printed alone, which no word of ``_TITLE_WORDS`` tells ("CREDIT ADJUSTMENT", "Packing
# slip", "Printed"); and a line saying whose company the supplier is, under its name ("A member of the Red Maple Group
# of Companies", "Une division de ...").
_TITLE_ALONE = re.compile(
    r"^(?:(?:(?:return|sales|customer|account|vendor)\s+)?(?:credit|debit)(?:\s+(?:adjustment|memo|memorandum|note|return))?|"
    r"credit|avis\s+de\s+(?:credit|debit)|pro\s*-?\s*forma|(?:packing|delivery|shipping|pick(?:ing)?)\s+(?:slip|list|ticket|order)|"
    r"(?:sales|work)\s+order|bill\s+of\s+lading|connaissement|bon\s+de\s+(?:livraison|travail)|printed(?:\s+on)?|imprime(?:\s+le)?)$"
)
# A column's heading or a tagline made of words that end companies' names, with no name before them ("Services" over the
# work billed, "Professional services", "Products & Services").
_TRADE_WORDS_ALONE = re.compile(
    r"^(?:(?:professional|professionnels|general|other|autres|our|nos|technical|field|monthly|produits|products|parts|sales|"
    r"supplies)\s+)?(?:(?:&|and|et)\s+)?(?:services|solutions|products|supplies|distribution)(?:\s+professionnels)?$"
)
_WHOSE_COMPANY = re.compile(
    r"^(?:(?:an?|une?|the)\s+)?(?:proud\s+)?(?:(?:member|part|division|subsidiary|affiliate)\s+of|(?:membre|filiale)\s+(?:de|du|des))(?![a-z])|"
    r"^une\s+division\s+(?:de|du|des)(?![a-z])"
)
_A_COMPANY_OF = re.compile(r"^(?:an?|une?)\s+.+\s(?:company|subsidiary|affiliate|societe|compagnie)$|\sdivision$")


def _not_a_name(text: str) -> bool:
    """``text`` is a title, heading, placeholder, staff line, field label with its value, a sentence or a place."""
    p = plain(text).strip()
    if _PLACEHOLDER.match(p) or _STAFF.match(p) or _PLACE.match(p) or _LIST_ITEM.match(p) or _CURRENCY_CODE.match(p):
        return True
    if _RECEIPT_WORDS.search(p) or _ADDRESS_LINE.match(p) or _TITLE_ALONE.match(p) or _WHOSE_COMPANY.match(p):
        return True
    if any(len(w) > 14 for w in p.split()) and _GLUED_TITLE_WORDS.search(p):
        return True  # OCR's words run together: "Questionsaboutyourinvoice/account", "Renseignementsgeneraux"
    words = p.split()
    if len(words) > 8 and not (len(words) <= 12 and _long_name(text)):
        return True  # a sentence of the page's notes, not a name
    if _TERMS_ALONE.match(p) and not _LEGAL_END.search(p):
        return True  # payment terms, not "Net 9 Networks Inc."
    if _NOT_A_PARTY.search(p):
        return True  # a subject line, a salutation, a column's label, a month, opening hours
    if _COMPANY.search(p):
        return False  # "Chinook Courier & Office Services Ltd."
    if len(words) >= 4 and p.endswith(".") and len(words[-1].strip(".")) >= 3:
        return True  # a sentence: "A quick overview of your bill."
    if len(words) >= 4 and (text.strip()[:1].islower() or (p.endswith(".") and len(words[-1].strip(".")) > 4)):
        return True  # a sentence ("Thank you for your business."), not "Bluewater Equipment Rentals Co."
    return bool(_TITLE_WORDS.search(p) or _FIELD_AND_VALUE.match(p))


# The supplier's own label: "From:", "Seller", "Verkäufer", "Lieferant", "Fournisseur". Its value (after it, or on the
# line below) is the supplier's name.
_SELLER_LABEL = re.compile(
    r"^(?:from|seller|vendor|supplier|sold\s+by|issued\s+by|bill(?:ed)?\s+from|verkaufer|lieferant|"
    r"rechnungsersteller|leistungserbringer|fournisseur|vendeur|emetteur|leverancier|proveedor|fornitore)"
    r"(?![a-z])\s*:?\s*"
)

_SENDER_SPLIT = re.compile(r"\s+[•·|–-]\s+")

_SELLER_NOT = re.compile(r"^(?:#|no\b|nr\b|n°|number|id\b|code\b|num)|^\d")  # "Vendor # 4471", "Supplier ID"

# The supplier named with its registration numbers: "Canada Post registration nos.: HST/GST 119321495", "Numéros
# d'enregistrement de Postes Canada TVH/TPS 119321495".
_REG_NAMED_EN = re.compile(
    r"^(?P<name>[A-Z][\w&'’.\- ]{1,60}?)\s*(?:'s\s+)?(?:(?:gst|hst|tps|tvh|qst|tvq)[\s/]*)*"
    r"(?:registration|reg\.)\s*(?:nos?\.?|numbers?|#)?\s*:?\s*(?:gst|hst|tps|tvh|qst|tvq|bn|business)",
    re.I,
)

_REG_NAMED_FR = re.compile(
    r"^num[ée]ros?\s+d['’]\s*(?:enregistrement|inscription)\s+(?:de\s+la\s+|de\s+l['’]|du\s+|des\s+|de\s+)"
    r"(?P<name>[A-Z][\w&'’.\- ]{1,60}?)\s*:?\s*(?:gst|hst|tps|tvh|qst|tvq)",
    re.I,
)


# The same with the label first: "Tamarack Welding Ltd. GST/HST Registration No. 812345672 RT0001" (a company's name with
# its legal form, before the label of its own number).
_NAME_THEN_REG = re.compile(
    r"^(?P<name>[A-ZÀ-Ý0-9][\w&'’.,\- ]{1,60}?)[\s,;:|–-]+(?:(?:n[o°]\.?\s*)?(?:gst|hst|tps|tvh)[\s/]*)+"
    r"(?:registration|reg\.?|number|nos?\.?|n°|#)?[\s:.#]*(?:nos?\.?|number|#)?[\s:.]*\d{5}",
    re.I,
)


def _seller_named(page: PageLayout) -> list[Reading]:
    """The supplier's name where the page gives it as such: after a seller's label ("From: Lions and Co.", or on
    the line under "Verkäufer"), or with its registration numbers ("Canada Post registration nos.: HST/GST ...")."""
    out: list[Reading] = []
    for line in page.lines:
        text = line.text.strip()
        p = plain(text)
        for rx in (_REG_NAMED_EN, _REG_NAMED_FR, _NAME_THEN_REG):
            m = rx.match(text)
            if m and (rx is not _NAME_THEN_REG or _LEGAL_END.search(plain(m.group("name")).strip(" ,;:-"))):
                name = m.group("name").strip(" ,:;" if rx is _NAME_THEN_REG else " .,:;")
                a = line.text.find(name)
                if _name_like(name) and a >= 0:
                    words = _span_words(line, a, a + len(name))
                    out.append(Reading("vendor_name", name, name, _boxes(words), 0.85 * _min_conf(words),
                                       "registration-line" + (UNMEASURED if rx is _NAME_THEN_REG else "")))  # fmt: skip
                break
        parts = _SENDER_SPLIT.split(text)
        if len(parts) >= 3 and page.number == 1 and line.box.cy < 0.4:
            # The sender's line over the window of the envelope: "Hetzner Online GmbH • Industriestr. 25 • 91710
            # Gunzenhausen". Its first part is the supplier when it is a company's name.
            name = parts[0].strip()
            # The rest is an address ("Industriestr. 25", "91710 Gunzenhausen"), not a line item's description
            # ("Implementation Services - CA - GC").
            if (
                _name_like(name)
                and _COMPANY.search(plain(name))
                and any(any(c.isdigit() for c in x) for x in parts[1:])
            ):
                words = _span_words(line, 0, len(line.text.split(name, 1)[0]) + len(name))
                out.append(Reading("vendor_name", name, name, _boxes(words), 0.9 * _min_conf(words), "sender-line"))
            continue
        m = _SELLER_LABEL.match(p)
        if not m or _SELLER_NOT.match(p[m.end() :]) or (m.end() < len(p) and ":" not in p[: m.end()]):
            continue  # "Vendor # 4471"; "Lieferant GmbH" (a name that starts with the word), not "Lieferant: ..."
        rest = text[m.end() :].strip(" :")
        # In Canada "Vendeur" is the salesperson: only a company's name after it is the supplier.
        person = p.startswith("vendeur")
        if rest:
            if _name_like(rest) and not (person and not _COMPANY.search(plain(rest))):
                words = _span_words(line, len(text) - len(rest), len(text))
                out.append(Reading("vendor_name", rest, rest, _boxes(words), 0.85 * _min_conf(words), "seller-label"))
            continue
        got = _under_seller_label(page, line)
        if got is not None and not (person and not _COMPANY.search(plain(got[0]))):
            name, box, conf = got
            out.append(Reading("vendor_name", name, name, [box], 0.85 * conf, "seller-label"))
    return out


_NAME_LABEL = re.compile(r"^(?:name|firma|firmenname|company(?:\s*name)?|raison\s*sociale|nom)\s*:?$")


def _under_seller_label(page: PageLayout, label: Line) -> tuple[str, Box, float] | None:
    """The name under a seller's label: the first line below it (left edges lined up) that could be a name, past the
    seller's own fields printed first ("Nummer : 12345676"); "Name:" gives the value beside it."""
    h = max(label.box.height, 0.008)
    below = sorted((ln for ln in page.lines if ln is not label and 0 <= ln.box.y0 - label.box.y1 + 0.2 * h <= 6 * h
                    and abs(ln.box.x0 - label.box.x0) < 0.03), key=lambda ln: ln.box.y0)  # fmt: skip
    for nxt in below[:4]:
        p = plain(nxt.text).strip()
        beside = _right_of(page.lines, nxt)
        if _NAME_LABEL.match(p):
            if beside and _name_like(beside[0].text.strip(" :")):
                return beside[0].text.strip(" :"), beside[0].box, _min_conf(beside[0].words)
            return None
        if p.endswith(":") or (beside and beside[0].text.lstrip().startswith(":")) or _label_hits(nxt):
            continue  # one of the seller's fields: "Nummer : 12345676", "Globale Nummer:"
        name = nxt.text.strip()
        return (name, nxt.box, _min_conf(nxt.words)) if _name_like(name) else None
    return None


_STREET_START = re.compile(
    r"^(?:\d{1,6}[a-z]?(?:-\d{1,6})?[\s,]+[a-z]|p(?:\.|\s?/)?\s?o\.?\s*box\b|c\.?p\.?\s*\d|"
    r"(?:suite|unit|ste|apt|bureau|floor|room)\.?\s*#?\s*\d)"  # "Suite 200, 123 King Street West", "Unit 4 - 88 ..."
)


def _amount_beside(lines: list[Line], line: Line) -> bool:
    """The next cell on ``line``'s row is an amount (not another label's: "Amount Due: $587.50" across the page)."""
    for o in _right_of(lines, line)[:2]:
        if _label_hits(o) or o.text.rstrip().endswith(":"):
            return False
        if any(looks_like_money(t) for t in o.text.split()):
            return True
    return False


def _over_address(lines: list[Line], line: Line, under: bool = False) -> bool:
    """``line`` is printed just over a street address or a PO box starting where it starts ("Distill Mobile" over
    "301-311 Richmond Road"); ``under``: just under one."""
    h = max(line.box.height, 0.008)
    return any(
        o is not line and abs(o.box.x0 - line.box.x0) < 0.02
        and 0 < ((line.box.y0 - o.box.y1) if under else (o.box.y0 - line.box.y1)) + 0.3 * h < 1.5 * h
        and _STREET_START.match(plain(o.text).strip())
        for o in lines
    )  # fmt: skip


# The label of a form's box that holds a person's name, a place or a job, never the supplier's name.
_FORM_BOX = re.compile(
    r"^(?:(?:ordered|requested|prepared|approved|received|taken|entered|shipped|issued\s+to|authori[sz]ed|created|placed)"
    r"(?:\s+by)?|(?:ship(?:ped)?|deliver(?:y|ed)?)\s*via|sales\s*(?:person|rep\.?(?:resentative)?|man)|f\.?o\.?b\.?|contact|driver|"
    r"operator|technician|foreman|project|job|job\s*site|site|location|(?:project|job|site)\s*(?:name|location)|carrier|"
    r"(?:no\.?\s+(?:de\s+)?)?(?:projet|chantier)|vendeur|representant|transporteur|commande\s+par|contremaitre|lieu|"
    r"work\s+(?:completed|performed)|(?:our|your|notre|votre)\s+ref(?:erence)?\.?|rental\s+(?:start|end)|"
    r"n[o°]\.?\s+(?:de\s+|d['’]\s*)?(?:connaissement|expedition|soumission|contrat|fournisseur|client|compte|dossier)|"
    r"(?:(?:billing|rental|service|invoice)\s+)?period|periode(?:\s+de\s+(?:service|location|facturation))?)"
    r"\s*(?:no\b\.?|#)?\s*:?$"
)


# A number alone ("611-2450", "WO-12870"), not a phone or a GST number, which a letterhead prints under its name.
_ONE_NUMBER = re.compile(r"(?!\D{0,4}(?:1[-. ]?)?\d{3}[-. ]?\d{3}[-. ]?\d{4}$)(?!\d{9}\s?R)[A-Za-z]{0,4}-?\d[\w/-]*")
# The supplier's own label, beside its name: "Invoice from:", "Your supplier:".
_SELLER_WORD = re.compile(r"(?<![a-z])(?:from|vendor|supplier|seller|fournisseur|payable)(?![a-z])")


def _whole_date(text: str) -> bool:
    return any(a == 0 and b >= len(text) for _d, a, b, _amb in parse_dates(text))


def _in_a_form_s_box(lines: list[Line], line: Line, p: str) -> bool:
    """``line`` (``p``: its plain text) is the value of a form's box ("Salesperson" beside or over "Dana Whitlock"),
    or stands beside any label ending with a colon that is not the seller's ("Site: | Hwy 7 Overpass"); never a line
    with a company's word in it."""
    if _COMPANY.search(p):
        return False
    if _FORM_BOX.match(p.strip()):
        return True  # the label itself, printed alone
    b, h = line.box, max(line.box.height, 0.008)
    # (a label as large as the line: a letterhead's larger name on the row of "Invoice #:" is no box's label)
    boxed = any(b.height <= 1.15 * o.box.height
                and (_FORM_BOX.match(q := plain(o.text).strip()) or _LABEL_SHAPE.search(q) or _label_hits(o))
                for o in lines if o is not line and o.box.page == b.page and abs(o.box.cy - b.cy) < 0.3 * h)  # fmt: skip
    for o in lines:
        if o is line or o.box.page != b.page:
            continue
        label = plain(o.text).strip()
        beside = 0 <= b.x0 - o.box.x1 + 0.002 < 0.25 and abs(o.box.cy - b.cy) < 0.5 * h
        if beside and line not in _right_of(lines, o)[:1]:
            continue
        over = -0.3 * h <= b.y0 - o.box.y1 <= 1.2 * h and (abs(o.box.x0 - b.x0) < 0.02 or abs(o.box.cx - b.cx) < 0.02)
        if (beside or over) and _FORM_BOX.match(label):
            return True
        # A box's label over its number or date, in a row of them: "Branch | Ship Date" over their values.
        if (
            boxed
            and 0 <= o.box.y0 - b.y1 + 0.3 * h <= 1.5 * h
            and (abs(o.box.x0 - b.x0) < 0.02 or abs(o.box.cx - b.cx) < 0.02)
            and (_ONE_NUMBER.fullmatch(o.text.strip()) or _whole_date(o.text.strip()))
        ):
            return True
        if (
            beside
            and label.endswith(":")
            and not any(rx.search(label) for rx in (_SELLER_LABEL, _SELLER_WORD, _NAME_LABEL, _REMIT))
        ):
            return True
    return False


def _under_its_company(lines: list[Line], line: Line, p: str) -> bool:
    """``line`` says whose company the name printed larger just over it is, or which part of it: "A Wolverine company",
    "Waste Services Division"; not under a title ("INVOICE" over "A & B Paving Company")."""
    h = max(line.box.height, 0.008)
    return bool(_A_COMPANY_OF.search(p)) and any(
        o.box.page == line.box.page and o.box.height > 1.05 * line.box.height and 0 < line.box.cy - o.box.cy < 3 * h
        and (abs(o.box.x0 - line.box.x0) < 0.02 or abs(o.box.cx - line.box.cx) < 0.03) and _name_like(o.text.strip())
        for o in lines if o is not line)  # fmt: skip


def _not_ours(names: list[Reading]) -> list[Reading]:
    """``names`` without the company's own: the customer's, never the supplier's."""
    ours = OUR_NAMES.get()
    if not ours:
        return names
    from ...core.memory import vendor_key

    return [r for r in names if vendor_key(str(r.value)) not in ours]


def _names_at_the_foot(page: PageLayout) -> list[Reading]:
    """The supplier's name in the page's foot, when nothing else on the page names it (a letterhead that is only a
    picture): a company's name with its legal form that starts a line of its address ("Polar Fasteners Corp.  1420
    Industrial Road, Calgary AB"), for a person to check."""
    out = []
    for line in page.lines:
        m = _FOOT_NAME.match(line.text) if line.box.cy > 0.75 else None
        name = m.group(1).strip(" ,") if m else ""
        if m and _name_like(name) and _LEGAL_END.search(plain(name)) and not _REMIT.search(plain(name)):
            words = _span_words(line, m.start(1), m.start(1) + len(name))
            out.append(Reading("vendor_name", name, name, _boxes(words), 0.6 * _min_conf(words),
                               "page-foot" + UNMEASURED))  # fmt: skip
    return out if len({plain(str(r.value)) for r in out}) == 1 else []


_FOOT_NAME = re.compile(
    r"^\s*([A-ZÀ-Ý0-9][\w&'’.,\- ]{2,60}?)(?:\s*[,•·|–-]\s*|\s+)(?=(?:\d{1,6}[,\s-]|P\.?\s?O\.?\s*Box|C\.?P\.?\s*\d|Unit\s*\d|Suite\s*\d))"
)


_NOT_BILLED = re.compile(r"ship|deliver|livr|expedi|service|attn|attention")  # labels printed beside a bill-to block


def _names_the_customer(p: str) -> bool:
    """``p`` (a line's plain text) is a bill-to label, alone or with the name after its colon; not a field's that starts
    with the same word ("Customer PO", "Client ID")."""
    m = _BILL_TO.match(p)
    return bool(m) and not _NOT_BILLED.match(p) and (m.group(0).endswith(":") or p[m.end() :].strip()[:1] in ("", ":"))


def _labels_a_customer(page: PageLayout) -> bool:
    """A bill-to label is printed on the page; not one with the customer's account number ("Client : | 30112")."""
    for line in page.lines:
        p = plain(line.text).strip()
        if _names_the_customer(p):
            beside = [plain(o.text) for o in _right_of(page.lines, line)[:1]]
            if not any(re.fullmatch(r"\W*[a-z]{0,6}[\s-]?\d[\w-]*", v) for v in (p.partition(":")[2], *beside)):
                return True
    return False


def _doubt_the_name(page: PageLayout, out: list[Reading]) -> None:
    """The signs that the best name may not be the supplier's, so a person checks it."""
    _unlabelled_customer(page, out)
    _numbered_customer(page, out)
    _under_a_refused_line(page, out)


def _unlabelled_customer(page: PageLayout, out: list[Reading]) -> None:
    """The best name on a page with no bill-to label may be the customer's, over its address in an envelope's window.
    With another name higher up, over an address of its own and printed as large, that one is the supplier; with a
    smaller one, or none and the name well below the page's top (the letterhead a picture), it stays. A person checks it
    either way. So is a name at the very top that ``_may_be_the_customer`` tells of."""
    if not out or out[0].method != "top-of-page" or not out[0].boxes:
        return
    if _labels_a_customer(page):
        return
    best, b = out[0], out[0].boxes[0]
    addresses = [
        ln.box for ln in page.lines if _STREET_START.match(plain(ln.text).strip()) or _POSTAL_CODE.search(ln.text)
    ]

    def heads(name: Box, until: float) -> bool:
        return any(name.y1 - 0.4 * name.height < a.y0 < min(until, name.y1 + 0.06)
                   and (abs(a.x0 - name.x0) < 0.02 or abs(a.cx - name.cx) < 0.03) for a in addresses)  # fmt: skip

    if not heads(b, 1.0):
        return
    over = [r for r in out[1:] if r.method == "top-of-page" and r.boxes and r.boxes[0].y1 < b.y0 - 0.02
            and heads(r.boxes[0], b.y0)]  # fmt: skip
    first = min(over, key=lambda r: r.boxes[0].y0, default=None)
    if first and _seller_signs(page.lines, best) == 2 > _seller_signs(page.lines, first):
        return  # the supplier's tax number under the lower name: the customer's is printed over it
    if first and first.boxes[0].height >= 0.95 * b.height:
        first.score = best.score + 0.001
        first.method += UNMEASURED
        out.sort(key=lambda r: -r.score)
    elif first or b.y0 > 0.12 or _may_be_the_customer(page, out, addresses):
        best.method += UNMEASURED


# A mailbox anyone may have: its domain says nothing of whose invoice it is.
_ANYONES_MAIL = re.compile(
    r"^(?:gmail|googlemail|outlook|hotmail|live|msn|yahoo|ymail|icloud|me|mac|aol|bell|bellnet|sympatico|rogers|shaw|telus|"
    r"telusplanet|videotron|cogeco|eastlink|sasktel|mts|mymts|xplornet|protonmail|proton)$"
)
_DOMAIN = re.compile(r"(?:@|\bwww\.|https?://)((?:[a-z0-9-]+\.)+[a-z]{2,})")


def _its_domain(name: str, domain: str) -> bool:
    """``domain`` ("tidewater-fuels.ca", "ap.bmrgroup.ca") may be ``name``'s: a word of four letters of the name, or its
    first word, is in it, or it starts with the name's initials."""
    words = re.findall(r"[a-z0-9]+", plain(name))
    label = re.sub(r"[^a-z0-9.]", "", domain)
    initials = "".join(w[0] for w in words if not _LEGAL_END.search(w))
    return any(w in label for w in words if len(w) > 3 or w == words[0]) or (
        len(initials) > 1 and any(part.startswith(initials) for part in label.split("."))
    )


# A tax number with its business number in two groups ("81234 5678 RT0001"), which ``_TAX_NUMBER`` leaves out.
_SPACED_NUMBER = re.compile(r"\b\d{5}\s?\d{4}\s?rt\s?\d{4}")


def _may_be_the_customer(page: PageLayout, names: list[Reading], addresses: list[Box]) -> bool:
    """The best of ``names`` heads the page's only address block and nothing there is a supplier's own (a tax number, a
    phone, an e-mail), so the block may be the customer's, its "Bill to" not printed: when a logo with no text is at
    the top of the page, or the page's web address, cheque line or foot names somebody else. A web address or a cheque
    line that names it settles it: it is the supplier."""
    best, b = names[0], names[0].boxes[0]
    if _seller_signs(page.lines, best) or any(map(_SPACED_NUMBER.search, _block_under(page.lines, best))):
        return False
    if any(b.y1 + 0.1 < a.cy < 0.5 for a in addresses) or any(
        r.method.startswith("top-of-page") and r.boxes[0].y0 > b.y1 and r.score >= WEAK_NAME for r in names[1:]
    ) or any(_ATTENTION.match(plain(ln.text).strip()) and any(_name_like(o.text.strip()) for o in page.lines
             if _just_over(ln.box, o.box)) for ln in page.lines):  # fmt: skip
        return False  # another party is printed under it: the customer
    domains = {d.split(".")[-2] if d.count(".") else d: d for ln in page.lines for d in _DOMAIN.findall(plain(ln.text))}
    others = [_its_domain(str(best.value), d) for main, d in domains.items() if not _ANYONES_MAIL.match(main)]
    others += [_same_name(str(best.value), str(r.value)) for r in [*names[1:], *_names_at_the_foot(page)]
               if r.method.startswith(("remit-to", "page-foot"))]  # fmt: skip
    return not any(others) and bool(others or page.logos)


def _under_a_refused_line(page: PageLayout, out: list[Reading]) -> None:
    """The best name is the line just under another as large that was refused as a name ("Price Brothers" over "Quality
    you can trust"): the refused one may be the supplier's name, and this its tagline. A person checks it."""
    if not out or out[0].method != "top-of-page" or not out[0].boxes:
        return
    b = out[0].boxes[0]
    read = [r.boxes[0] for r in out if r.boxes]
    for line in page.lines:
        o, p = line.box, plain(line.text).strip()
        if (
            o.height >= 0.95 * b.height and _just_over(o, b) and not any(o.cy == r.cy for r in read)
            and sum(c.isalpha() for c in p) >= 5 and " " in p and ":" not in p and not p[-1:].isdigit()
            and not _DOCUMENT.match(p) and not _SELLER_LABEL.fullmatch(p) and not _REMIT.search(p)
        ):  # fmt: skip
            out[0].method += UNMEASURED
            return


# A document's title in two words or more, over the supplier's name.
_DOCUMENT = re.compile(
    r"^(?:(?:sales|tax|commercial|service|rental|progress|freight|final|original|proforma|pro\s*forma|customer|vendor|"
    r"supplier|credit|debit|note|avis|memo|de|du|facture|invoice|copie?|statement|of|account|billing|bill|page|en|"
    r"gst|hst|tps|tvh|receipt|paid|/|-|&|and|et)(?:\s+|$))+$"
)


def _numbered_customer(page: PageLayout, out: list[Reading]) -> None:
    """A numbered company alone at the top ("9417-2288 Québec inc.") may be the customer, the supplier's name a logo: a
    person checks it, unless its block prints a tax number of its own or the page labels a customer beside it."""
    best = out[0] if out else None
    if best is None or best.method != "top-of-page" or not _NUMBERED_COMPANY.match(plain(str(best.value))):
        return
    if not _labels_a_customer(page) and (not best.boxes or _seller_signs(page.lines, best) < 2):
        best.method += UNMEASURED


def _just_over(a: Box, b: Box) -> bool:
    """``a`` is printed just over ``b``, starting where it starts."""
    h = max(a.height, b.height, 0.008)
    return a.page == b.page and abs(a.x0 - b.x0) < 0.02 and 0 < b.y0 - a.y1 + 0.3 * h < 1.5 * h


def _trade_name_first(names: list[Reading]) -> None:
    """A name over "9288-4410 Québec inc.": the supplier goes by its trade name (B-4172)."""
    top = [r for r in names if r.method == "top-of-page"]
    for r in top:
        if _NUMBERED_COMPANY.match(plain(str(r.value))):
            for o in top:
                if o is not r and _just_over(o.boxes[0], r.boxes[0]):
                    r.score = min(r.score, 0.95 * o.score)


def _own_address(lines: list[Line], line: Line) -> bool:
    """The very next line under ``line``, starting where it starts, is a street address or a PO box."""
    under = [o for o in lines if o.box.cy > line.box.cy and o is not line and abs(o.box.x0 - line.box.x0) < 0.02]
    nxt = min(under, key=lambda o: o.box.y0, default=None)
    return (nxt is not None and nxt.box.y0 - line.box.y1 < 1.5 * max(nxt.box.height, 0.008)
            and bool(_STREET_START.match(plain(nxt.text).strip())))  # fmt: skip


_TAX_NUMBER = re.compile(r"\b(?:gst|hst|tps|tvh|bn|business\s+n\w*)\b.*\d{3}\s?\d{3}\s?\d{3}|\d{9}\s?rt\s?\d{4}")
_REACHED_AT = re.compile(r"@|\bwww\.|\(?\b\d{3}\)?[-. ]\s?\d{3}[-. ]\d{4}\b")  # an e-mail, a web page, a phone number


def _block_under(lines: list[Line], name: Reading) -> list[str]:
    box = name.boxes[0]
    return [plain(o.text) for o in lines if 0 < o.box.cy - box.cy < 0.1 and abs(o.box.x0 - box.x0) < 0.02]


def _seller_signs(lines: list[Line], name: Reading) -> int:
    """What the block under ``name`` prints of a supplier's own: 2, its tax number; 1, how to reach it; 0, neither."""
    block = _block_under(lines, name)
    return 2 if any(map(_TAX_NUMBER.search, block)) else int(any(map(_REACHED_AT.search, block)))


def _customers_below(lines: list[Line], names: list[Reading]) -> list[Reading]:
    """Of the names at the top of the page, the customer's in a block with no "Bill to" over it, under the supplier's
    larger name and address: each name is over an address of its own, and the smaller one below is the customer's ("Big
    Spruce Rentals" over "Fernhill Ltd."). Each is scored down. Not a block that says more of itself as a supplier's
    does than the one above: a customer printed large at the top, the supplier's tax number under its own address."""
    blocks = [r for r in names if r.method == "top-of-page" and r.boxes and any(
        ln.box.cy == r.boxes[0].cy and _own_address(lines, ln) for ln in lines)]  # fmt: skip
    customers = [r for r in blocks if any(o.boxes[0].y1 < r.boxes[0].y0
                 and o.boxes[0].height >= LETTERHEAD_LARGER * r.boxes[0].height
                 and _seller_signs(lines, o) >= _seller_signs(lines, r) for o in blocks)]  # fmt: skip
    if any(r is max(names, key=lambda n: n.score) for r in customers):
        # The larger name above it wins by its size alone when its block prints nothing of a supplier's own: a guess.
        for r in names:
            if r.method == "top-of-page" and r not in customers and r.boxes and not _seller_signs(lines, r):
                r.method += UNMEASURED
    for r in customers:
        r.score *= 0.3
    return customers


def _without_headings(names: list[Reading]) -> list[Reading]:
    """``names`` less the column headings and taglines of trade words alone ("Services", B-4381). One that heads the
    page, no name over it, stays: a supplier goes by such a name too ("General Supplies", B-4385)."""

    def heading(r: Reading) -> bool:
        if r.method != "top-of-page" or not _TRADE_WORDS_ALONE.match(plain(str(r.value)).strip()):
            return False
        top = r.boxes[0].y0
        return top > 0.12 or any(o is not r and o.boxes and o.boxes[0].y0 < top for o in names)

    return [r for r in names if not heading(r)]


def _under_remit_label(page: PageLayout, label: Line) -> tuple[str, Box, float] | None:
    """The name on the first line under a remit-to label on its own ("PLEASE REMIT TO:" over "TEKSYSTEMS CANADA
    CORP"), its left edge lined up with the label's (or indented a little)."""
    h = max(label.box.height, 0.008)
    beside = _right_of(page.lines, label)[:1]
    below = sorted((ln for ln in page.lines if ln is not label and 0 <= ln.box.y0 - label.box.y1 + 0.3 * h <= 3 * h
                    and -0.01 < ln.box.x0 - label.box.x0 < 0.04), key=lambda ln: ln.box.y0)  # fmt: skip
    # "Mail to:  Comcast Spotlight" in a cell beside the label, close to it; else the line under it.
    for nxt in [b for b in beside if b.box.x0 - label.box.x1 < 0.1] + below[:1]:
        name = _TRAILING_LABEL.sub("", _ACCOUNT_NAME.sub("", nxt.text.strip())).strip(" :.,")
        if _name_like(name):
            return name, nxt.box, _min_conf(nxt.words)
    return None


def _name_like(name: str) -> bool:
    """``name`` could be a supplier's name: a few words, letters, no address, contact or label."""
    p = plain(name)
    return (
        2 < len(name) < 70
        and sum(c.isalpha() for c in name) >= 3
        and _name_digits(name) <= 3
        and not _NOT_NAME.match(p)
        and not _not_a_name(name)
        and not _CONTACT.search(p)
        and not _POSTAL_CODE.search(name)
        and not us_address(name)
    )


def _before_its_title(line: Line) -> Line:
    """``line`` up to the document's title printed after the name on its row (``_TITLE_AFTER``)."""
    text, at = plain_with_offsets(line.text.strip())
    m = _TITLE_AFTER.search(text)
    words = _span_words(line, 0, line.text.find(line.text.strip()) + at[m.start(1)]) if m else line.words
    return Line(words, union_all([w.box for w in words]) or line.box, " ".join(w.text for w in words))


def _in_envelope_window(names: list[Reading]) -> None:
    """The address block under a sender's line is the customer's, shown through the envelope's window: scored down."""
    for sender in [r for r in names if r.method == "sender-line" and r.boxes]:
        sb = sender.boxes[0]
        for r in names:
            b = r.boxes[0] if r.boxes else None
            if r.method == "top-of-page" and b and b.page == sb.page and 0 < b.y0 - sb.y1 < 0.12 and b.x0 < sb.x1:
                r.score *= 0.5


def _vendor_names(layout: DocLayout) -> list[Reading]:
    if not layout.pages:
        return []
    page = layout.pages[0]
    out: list[Reading] = [r for pg in layout.pages[:2] for r in _seller_named(pg)]
    heights = sorted((ln.box.height for ln in page.lines), reverse=True)
    tall = heights[min(2, len(heights) - 1)] if heights else 0.0
    usual = heights[len(heights) // 2] if heights else 0.0
    customer_names = {plain(ln.text.strip()) for ln in layout.lines() if _in_bill_to(layout, ln)}
    # The line-items table starts below the header: nothing from it is the supplier's name.
    table_top = min((ln.box.y0 for ln in page.lines if _table_header_line(ln, page.lines)), default=1.0)
    for line in page.lines:
        text = line.text.strip()
        p = plain(text)
        title = _TITLE_PREFIX.match(p) or _ACCOUNT_NAME.match(text)  # "A/C Name: MICROSOFT CANADA INC": the name
        if title and title.end() < len(text):  # "SALES INVOICE #26/41538 Fraser Valley Fasteners Co."
            line = Line(_span_words(line, title.end(), len(text)), line.box, text[title.end() :].strip())
            line = Line(line.words, union_all([w.box for w in line.words]) or line.box, line.text)
            text, p = line.text, plain(line.text)
        if _TITLE_AFTER.search(p):
            line = _before_its_title(line)
            text, p = line.text, plain(line.text)
        m = _REMIT.search(p)
        if m:
            name = _TRAILING_LABEL.sub("", text[m.end() :].strip(" :.,")).strip(" :.,")
            if name[:1] in "/(" or _REMIT_WHERE.fullmatch(plain(name)):
                name = ""  # "Please Remit To/S'il vous plaît remettre à:", "REMIT TO BANK": no name
            if 2 < len(name) < 70 and not _NOT_NAME.match(plain(name)) and _name_like(name):
                words = _span_words(line, m.end(), m.end() + len(name))
                out.append(Reading("vendor_name", name, name, _boxes(words), 0.9 * _min_conf(words), "remit-to"))
            elif not name or name[:1] in "/(" or not _name_like(name):
                # "PLEASE REMIT TO:", "Please Remit To/S'il vous plaît remettre à:", "Send Payment To:": the name is on
                # the line under the label.
                got = _under_remit_label(page, line)
                if got is not None:
                    out.append(Reading("vendor_name", got[0], got[0], [got[1]], 0.9 * got[2], "remit-to" + UNMEASURED))
            continue
        if line.box.cy > 0.33 or line.box.y0 >= table_top - 0.002 or _in_bill_to(layout, line):
            continue
        if _over_attention(page.lines, line):
            continue  # "Groupe Boisvert ltée" over "Attn: Accounts Payable": the customer, its "Bill To" unread
        longest = 100 if _long_name(text) else 70
        if len(text) < 3 or len(text) > longest or _NOT_NAME.match(p) or _name_digits(text) > 3:
            continue
        if _not_a_name(text) or _SELLER_LABEL.fullmatch(p):
            continue  # a title, heading, placeholder, staff line, place, or the seller's label itself
        if _POSTAL_CODE.search(text) or us_address(text) or _CONTACT.search(p):
            continue  # an address, e-mail or web line
        heading = (
            len(p.split()) <= 2
            and not _COMPANY.search(p)
            and (any(rx.match(p.strip()) for rx in _HEAD.values()) or _COLUMN_WORD.match(p.strip()))
        )
        if heading or ((_label_hits(line) or _LABEL_SHAPE.search(p)) and not _COMPANY.search(p)):
            continue  # a field's label ("Cust. P.O.#") or a column heading ("Code") is not a name
        letters = sum(c.isalpha() for c in text)
        if letters < 3:
            continue
        if not _COMPANY.search(p) and _amount_beside(page.lines, line):
            continue  # a label with its amount on the row ("Previous Balance   111.54"), not a name
        if not _COMPANY.search(p) and _over_address(page.lines, line, under=True):
            continue  # the town under a street address ("845 Hwy. 401" over "Port Hope"): a name is over its address
        if _in_a_form_s_box(page.lines, line, p) or _under_its_company(page.lines, line, p):
            continue  # "Ordered By | Dana Whitlock", "Job: | Hwy 7 Overpass"; "A Red Maple company" under the name
        score = 0.35
        if _COMPANY.search(p) or (_GLUED_FORM.search(p) and any(w.source not in _AS_PRINTED for w in line.words)):
            score += 0.35
        if line.box.height >= tall * 0.95 and (_COMPANY.search(p) or line.box.height > usual * 1.05
                                               or _over_address(page.lines, line)):  # fmt: skip
            score += 0.15  # (a logo's page prints its headings and values in one size: "Représentant", "Ground")
        score += 0.12 * (1 - min(line.box.cy / 0.33, 1))
        if text.isupper() and len(text.split()) == 1:
            score -= 0.1
        if plain(text) in customer_names:
            score *= 0.3
        words = _without_logo_initials(line.words)
        if words != line.words:
            text = " ".join(w.text for w in words)
        if any(w.source not in _AS_PRINTED for w in words):
            text = _ocr_name_fix(text)
        out.append(Reading("vendor_name", text, text, [union_all([w.box for w in words])] if words else [line.box],
                           min(score, 0.95) * _min_conf(line.words), "top-of-page"))  # fmt: skip
    _trade_name_first(out)
    _in_envelope_window(out)
    customers = _customers_below(page.lines, out)
    for pg in layout.pages[1:2]:
        # "... cheque or money order payable to Canada Post Corporation;" in the payment notes on the back: a
        # company's name only (notes say "payable to your bank" too).
        for line in pg.lines:
            m = _REMIT.search(plain(line.text))
            name = line.text[m.end() :].strip(" :.,;") if m else ""
            if m and _name_like(name) and _COMPANY.search(plain(name)):
                words = _span_words(line, m.end(), len(line.text))
                out.append(Reading("vendor_name", name, name, _boxes(words), 0.8 * _min_conf(words), "remit-to"))
    for r in out:
        if UNMEASURED in r.method and any(o is not r and UNMEASURED not in o.method and _same_name(o.value, r.value)
                                          for o in out):  # fmt: skip
            r.method = r.method.replace(UNMEASURED, "")  # printed again elsewhere on the page: two places agree
        elif r.method.startswith("remit-to") and UNMEASURED in r.method:
            first = plain(str(r.value)).split()[:1]
            for o in out:
                if o.method == "top-of-page" and o.score >= 0.6 and plain(str(o.value)).split()[:1] == first:
                    # "Contoso Billing" under "Remit to:", "CONTOSO LTD." at the top: one company, its legal name
                    r.score = min(r.score, 0.95 * o.score)
    out = _not_ours(_without_headings(out)) or _not_ours(_names_at_the_foot(page))
    out.sort(key=lambda r: -r.score)
    _doubt_the_name(page, out)
    if out and out[0].method == "top-of-page" and out[0].score < WEAK_NAME:
        # No company's form, not printed larger, low on the page ("SOMETHING JOHN" over a street address, "Previous
        # Balance" on a utility bill's summary): a guess the benchmark's names never test. A person checks it.
        out[0].method += UNMEASURED
    # A rival: another name at the top of the page (a letterhead's brand and the operator's legal name).
    rivals = [r for r in out[1:] if not _same_name(r.value, out[0].value) and r.method == "top-of-page"]
    if out and out[0].method == "top-of-page" and rivals and (
            customers or rivals[0].score >= RIVAL_SHARE * out[0].score):  # fmt: skip
        # "CANADIAN TIRE 235" over "Gestions Daniel Picard Inc": a store's brand and its operator's legal name, or a
        # name and another line of the letterhead. Which one is the supplier the page does not say.
        out[0].method += RIVAL_NAME
    return out


LETTERHEAD_LARGER = 1.25  # a letterhead's name is printed at least this much larger than the customer's below it

RIVAL_SHARE = 0.6  # a second name scored this close to the first one is its rival

WEAK_NAME = 0.5  # a name from the top of the page scored below this has nothing of a supplier's name about it


def _same_name(a: str, b: str) -> bool:
    """Two readings of one name: one inside the other, or an OCR slip apart ("ANADIANTIRE235", "CANADIAN TIRE235")."""
    from difflib import SequenceMatcher

    x, y = re.sub(r"[^a-z0-9]", "", plain(str(a))), re.sub(r"[^a-z0-9]", "", plain(str(b)))
    return bool(x and y) and (x in y or y in x or SequenceMatcher(None, x, y).ratio() >= 0.85)
