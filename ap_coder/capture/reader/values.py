# ruff: noqa: E501  (label and pattern tables read best one per line)
"""Reading the value printed beside or under a label."""

from __future__ import annotations

import re
import unicodedata
from contextvars import ContextVar

from ..normalize import (
    find_gst_numbers,
    find_pst_numbers,
    find_qst_numbers,
    looks_like_money,
    norm_id,
    parse_dates,
)
from ..types import (
    AMOUNT_FIELDS,
    PART_OF_TERMS,
    Box,
    Line,
    Reading,
    Word,
    union_all,
)
from ._common import (
    _AS_PRINTED,
    _TAX_BASE,
    _TAX_FIELDS,
    plain,
    plain_with_offsets,
)
from .labels import (
    _DISTRACT,
    _LABELS,
    _NEXT_WORD,
    _NO,
    _OCR_LABEL_GAP,
    _OCR_LABEL_ONE,
    _OCR_LABEL_ZERO,
    _PAGE_NUMBER,
    _PERCENT,
    _REG_WORDS,
    _SPLIT_BN,
    _hits_at,
    _LabelHit,
)


def _label_hits(line: Line) -> list[_LabelHit]:
    """Labels that start a line or follow a separator inside it ("... | Date: ...")."""
    # OCR puts dots, dashes or middots between label words ("Total.before tax", "Bon·de commande").
    text = _OCR_LABEL_ONE.sub("l", _OCR_LABEL_GAP.sub(" ", plain(line.text)))  # OCR's "Tota1" (same length)
    text = _OCR_LABEL_ZERO.sub("o", text)  # OCR's "INV0ICE" (same length)
    starts = [0] + [m.end() for m in re.finditer(r"(?:\s{2,}|\s\|\s|[,;]\s)", text)]
    page_no = _PAGE_NUMBER.match(text)
    if page_no:
        starts.append(page_no.end())  # "Page 1/2 Invoice date 2025-06-21": OCR ran the page number into the label
    first = list(starts)
    hits = _hits_at(line, text, starts)
    # A header row of bilingual labels set one space apart ("Date of issue / Date de facturation Payment Terms /
    # Conditions"): a label may also start where such a label ends, when no value follows it on the line. (Only after
    # a bilingual label: "Delivery Date" is one label, not "Delivery" and a "Date".)
    for _ in range(3):
        more = set()
        for hit in hits:
            m = _NEXT_WORD.match(text, hit.end)
            if (m and "/" in hit.label_text and m.end() not in starts
                    and not _value_reading(hit.field, line, hit.end, 1.0, "x")):  # fmt: skip
                more.add(m.end())
        if not more:
            break
        starts += sorted(more)
        hits = _hits_at(line, text, starts, chained=set(starts) - set(first))
    # "Service Address / Adresse de livraison: Payment Terms / Conditions de paiement:" and "Fax / Téléc.: 905.555.2439
    # Issued / Date de facturation:": a bilingual label may also start after another label's colon or value.
    after_colon = [m.end() for m in re.finditer(r"(?::|\d)\s+(?=[a-z])", text) if m.end() not in starts]
    if after_colon:
        seen = {h.field for h in hits}
        hits += [h for h in _hits_at(line, text, after_colon, chained=set(after_colon))
                 if "/" in h.label_text and h.field not in seen]  # fmt: skip
    # A header row of labels set one space apart that starts with one no value is read under ("ACCOUNT NUMBER BILL
    # DATE", the values below): a label may also start where such a label ends, when no value follows it on the line.
    # Not a label of the field it is no label of: "Applies to Invoice #" is the invoice a credit note credits; and
    # only where it is no field's label itself ("Total before tax" is the subtotal's, not a total and a "tax").
    # Only an identifier's label (an account, a customer, an order): not an amount's ("Previous Balance", "Invoice
    # Amount"), a phone's, a box's or another date's ("Fax", "PO Box", "Ship Date", "Order Date").
    others = [found for st in first if (found := _identifier_label_at(text, st))[0] and not _hits_at(line, text, [st])]
    seen = {h.field for h in hits}
    for end, fields in others:
        m = _NEXT_WORD.match(text, end)
        if m and m.end() not in starts:
            hits += [h for h in _hits_at(line, text, [m.end()], chained={m.end()})
                     if h.field not in seen | fields and not _value_reading(h.field, line, h.end, 1.0, "x")]  # fmt: skip
    # "Invoice # 55012 Date: 2026-10-04", one space apart (a text invoice, the page reader's line): the date's label
    # after the invoice's number on a line the number's label starts (B-2624). After another label's value, one no
    # value is read under too ("Account: 6618002945 Invoice: 30417"), the invoice number's label, and a date's that
    # names it: "PO 4471 Date: ..." is the order's date, "Customer # 6618002945 Bill Date ..." the invoice's. Not on a
    # line an amount's label starts: "GST 7.50 Due Date ..." is an account summary's row, an earlier bill's date.
    numbered = any(h.field == "invoice_number" and h.start == 0 for h in hits)
    led = numbered or any(h.start == 0 and h.field not in AMOUNT_FIELDS and not _NO_IDENTIFIER_NEXT.match(text, h.end)
                          for h in hits)  # fmt: skip
    if led or others:
        after_number = [m.end() for m in re.finditer(r"\d\s+(?=[a-z])", text) if m.end() not in starts]
        opened = [end for end, _ in others] + [h.end for h in hits if h.start == 0 and h.field not in AMOUNT_FIELDS]
        if not numbered:
            # "Account No 7720 Previous Balance 63.00 Due Date ...", "Customer # ACME Payment - Thank You 63.00 Due Date
            # ...": on a row no invoice number's label opens, every word after the label that opens it is accounted
            # for, left to right, and the search stops for the row at the first word that is no label the reader
            # knows, no such label's value, no number or punctuation, no part of a date and no number with letters
            # (``_first_unknown_word``): the date or number after an earlier bill's, a payment's, a fee's or a name's
            # words may be an earlier bill's.
            start = min(opened)
            earlier = _EARLIER_BILL.search(text, start)
            stop = earlier.start() if earlier else len(text)
            ends, known = {end for end, _ in others}, {}
            stop = _first_unknown_word(line, text, start, stop,
                                       [] if start in ends else [h for h in hits if h.end == start], known)  # fmt: skip
            # And, as before, the words after a number, glued to one or after a comma or a bar must be a label it
            # knows or inside a date there ("Terms 2% 10 Net 30 Due Date ...", "Account No 7720 AB12 Invoice ..."
            # stop at "Net" and "AB12"), so nothing is read that was not.
            glued = [m.end() for m in re.finditer(r"\d(?=[a-z]{3})", text) if m.end() not in starts]
            dates = None
            for at in sorted({*after_number, *glued, *starts}):
                if at < start:
                    continue  # before the label that opens the row
                if at >= stop:
                    break
                if _known_label_at(line, text, at, known)[0]:
                    continue
                if dates is None:
                    dates = [(a, b) for _d, a, b, _amb in parse_dates(text)]
                if not any(a < at < b for a, b in dates):  # not inside a date ("14 September 2026")
                    stop = at
                    break
            after_number = [at for at in after_number if at < stop]
        seen = {h.field for h in hits}
        more = [h for h in _hits_at(line, text, after_number, chained=set(after_number)) if h.field not in seen]
        numbered = numbered or any(h.field == "invoice_number" for h in more)
        hits += [h for h in more if h.field == "invoice_number" or h.field in ("invoice_date", "due_date")
                 and (numbered or h.strength >= _NAMED_DATE)]  # fmt: skip
    if len(text) != len(line.text):
        # "Fittings ½ in., PO # 4500123456": "½" is three characters in plain text; the value is read from the line.
        at = plain_with_offsets(line.text)[1]
        for h in hits:
            h.start, h.end = at[min(h.start, len(at) - 1)], at[min(h.end, len(at) - 1)]
    return hits


_NOT_AN_IDENTIFIER = r"total|amount|montant|balance|solde|date|box|charge"
_NO_IDENTIFIER = re.compile(_NOT_AN_IDENTIFIER)  # "Invoice Total", "Order Date", "PO Box"
# The word after the label: "Order Total", "P.O. Amount".
_NO_IDENTIFIER_NEXT = re.compile(rf"[\s.]*(?:{_NOT_AN_IDENTIFIER})")
_IDENTIFIER = re.compile(r"account|customer|client|compte|order|commande|(?<![a-z])p(?:\.|\s?/\s?)?o(?![a-z])")

# An earlier bill's, a payment's or a balance carried over (``DISTRACTORS["grand_total"]``, ``line_items._ACCOUNT_ROW``):
# "Previous Balance", "Last Payment", "Balance Forward", "Solde précédent", a bare "Balance" but not "Balance Due"; and
# a credit's total, which the tables know as a credit note's ("Amount Credited", "Credit Total", "Montant crédité").
_EARLIER_BILL = re.compile(
    r"(?<![a-z])(?:(?:previous|prior|last|opening)\s*(?:account\s*)?(?:balance|bill|invoice|statement|payment)s?|previous"
    r"|balance\s*(?:brought\s*|carried\s*)?forward|balance(?!\s*due)|payments?\s*(?:received|applied|recu)"
    r"|paiements?\s*recus?|overdue|past\s*due|arrears"
    r"|solde\s*(?:precedent|anterieur|reporte)"
    r"|(?:amount|total)\s*credited|credit\s*total|montant\s*credite|total\s*(?:du\s*)?credit)(?![a-z])"
)

_NAMED_DATE = 0.7  # a date's label that names it ("Bill Date", "Due"), not the bare "Date" (0.55)

# This invoice's amount right after its label: "Amount Due 220.50", "Montant dû : 220,50 $", "Total $220.50", not
# "Total Payments 63.00" (the bare "Total" then a payment's word) nor "Montant dû antérieur 63,00".
_AMOUNT_AFTER = re.compile(r"[\s:]*[$(-]?\s*\$?\s*\d")


def _identifier_label_at(text: str, at: int) -> tuple[int, set[str]]:
    """Where an identifier's label no value is read under (an account's, a customer's, a client's, an order's:
    "Account No", "Customer #", "P.O.") starting at ``at`` ends (0 when none starts there), and the fields it is no
    label of. Not an amount's, a phone's, a box's or a date's ("Account Balance", "PO Box", "Order Date"); a field's
    own label starting there is the caller's to rule out."""
    found = _other_label_at(text, at)
    if (found[0] and not found[1] & set(AMOUNT_FIELDS)
            and _IDENTIFIER.search(text, at, found[0]) and not _NO_IDENTIFIER.search(text, at, found[0])
            and not _NO_IDENTIFIER_NEXT.match(text, found[0])):  # fmt: skip
        return found
    return 0, set()


def _known_label_at(line: Line, text: str, at: int, known: dict | None = None) -> tuple[int, list[_LabelHit]]:
    """Where a label the reader knows starting at ``at`` ends (0 when none starts there), and its field's hits (none
    for an identifier's): a field's own that is no amount's ("Invoice", "Due Date", "PO"), an identifier's ("Customer
    #"), or this invoice's total with its amount right after it ("Amount Due 220.50", "Current Charges 210.00").
    ``known``: the answers found before on this line, by place."""
    if known is not None:
        if at not in known:
            known[at] = _known_label_at(line, text, at)
        return known[at]
    if not _ANY_LABEL.match(text, at):
        return 0, []  # (most words: no label of the tables starts there)
    if hits := _hits_at(line, text, [at]):
        ok = [h for h in hits if h.field not in AMOUNT_FIELDS or h.field == "grand_total"
              and _AMOUNT_AFTER.match(text, h.end)]  # fmt: skip
        return max((h.end for h in ok), default=0), ok
    return _identifier_label_at(text, at)[0], []


# Every label of the tables and every label no value is read under, in one pattern: where none of them matches, no
# label starts (``_hits_at`` and ``_other_label_at`` try each).
_ANY_LABEL = re.compile("|".join(f"(?:{rx.pattern})" for rx in [*(rx for pats in _LABELS.values() for rx, _s in pats),
                                                                 *(rx for rxs in _DISTRACT.values() for rx in rxs)]))  # fmt: skip
_WORD = re.compile(r"\S+")
_LETTER = re.compile(r"[^\W\d_]")
_LETTER_RUN = re.compile(r"[^\W\d_]{3,}")
_NUMBER_WORD = re.compile(rf"{_NO}(?![a-z])")
_ALNUM_CHAR = re.compile(r"[^\W_]")
_ALNUM = re.compile(r"[^\W_](?:.*[^\W_])?")  # a word without the punctuation glued to it: "(5806)", "Fee:"
_AMOUNT_IN_WORD = re.compile(r"\d[.,]\d")  # "Paid47.25", "Solde47,25"
_DATE_IN_WORD = re.compile(r"\d[-/.]\d\d?[-/.]\d")  # "Paid2026-07-03", "Pmt03/07/2026"
_DIGIT = re.compile(r"\d")


def _letters_after_digit(word: str) -> bool:
    """Whether three letters together follow a digit in ``word`` ("5806-Payment", "5806_Payment", "58215-REV"): looked
    for from its first digit on, once, so the time grows with the word's length, not with its square."""
    digit = _DIGIT.search(word)
    return bool(digit and _LETTER_RUN.search(word, digit.start()))


def _first_unknown_word(line: Line, text: str, start: int, stop: int, opening: list[_LabelHit], known: dict) -> int:
    """Where the first word after ``start`` (the end of the label that opens the row; ``opening``: its field's hits,
    none for an identifier's) that the search for labels may not go past starts, ``stop`` when none before it. It goes
    past (a) a label the reader knows (``_known_label_at``), at a word's start or glued after a number ("5806Invoice");
    (b) that label's value: for a field's label what the reader reads as its value there ("Terms Net 30", "Invoice
    INV-5521"), for an identifier's one word: a number, one with a digit and no three letters together ("5806A"), or,
    only when a label it knows follows, one of letters ("Customer # ACME Invoice ...") or of letters and digits with
    no three letters after a digit ("Customer # CUST-00412 Invoice ..."), never one with letters and an amount
    ("CR47.25"), a date ("Paid2026-07-03") or digits set apart as theirs are ("SO-2026-07-15", "B-512-40-7781",
    "C20417.01"); (c) a word with no letter (a number, an amount, "-", "**", "(5806)");
    (d) a word inside a date (the "September" of "14 September 2026"); (e) a word with a digit and no three letters
    together and no amount ("3rd", "58AB306"). Any other word stops it: "Payment", "Paid", "Late Fee", a name,
    "5806PaymentThankYou", a credit's amount glued to its letters ("CR47.25") outside a field's value."""
    dates = value_end = None
    pos, label_end, hits, identifier = start, start, opening, not opening
    while (m := _WORD.search(text, pos)) and m.start() < stop:
        a, pos = m.span()
        core = _ALNUM.search(m.group())
        if not core or not _LETTER.search(core.group()):  # (c)
            identifier = identifier and not core  # a number is an identifier's one word ("5806 - Paid Total ...")
            continue
        at = a + core.start()
        if identifier and _NUMBER_WORD.match(text, at):
            end, found = _known_label_at(line, text, at, known)
            if end and not found:  # (a) a bilingual identifier's label in full: "Account No / No de compte"
                pos = end
            continue  # (a) the rest of an identifier's label: "Order Number", "Order No."
        # (b) an identifier's value, one word, never one with letters and an amount or a date, or digits set apart as
        # theirs are ("CR47.25", "Paid2026-07-03", "B-512-40-7781"): one with a digit and no three letters together is
        # passed as (e) passes it; one of letters only ("ACME"), or of letters and digits ("CUST-00412", "ACCT5806")
        # with no three letters after a digit ("5806-Payment"), only when a label it knows follows.
        if identifier:
            identifier = False
            word = core.group()
            if _AMOUNT_IN_WORD.search(word) or _DATE_IN_WORD.search(word):
                return a
            nxt = _ALNUM_CHAR.search(text, pos)  # the next word, past punctuation: "Customer # ACME - Invoice ..."
            if ((word.isalpha() or any(c.isdigit() for c in word) and not _letters_after_digit(word))
                    and nxt and _known_label_at(line, text, nxt.start(), known)[0]):  # fmt: skip
                continue
        if any(c.isdigit() for c in core.group()):
            run = _LETTER_RUN.search(core.group())
            if not run and not _AMOUNT_IN_WORD.search(core.group()):  # (e)
                continue
            at += run.start() if run else 0  # letters glued to a number: tested as a word; "CR47.25" is no
            # label, so it stops the search unless it is a field's value ("Invoice A12.5")
        end, found = _known_label_at(line, text, at, known)
        if end:  # (a)
            pos, label_end, hits, identifier, value_end = end, end, found, not found, None
            continue
        if hits and value_end is None:
            value_end = _value_end(line, text, label_end, hits)
        if hits and a < value_end:  # (b) a field's value
            pos = max(pos, value_end)
            continue
        if dates is None:
            dates = [(da, db) for _d, da, db, _amb in parse_dates(text)]
        if any(da < at < db for da, db in dates):  # (d)
            continue
        return a
    return stop


def _value_end(line: Line, text: str, end: int, hits: list[_LabelHit]) -> int:
    """Where the value the reader reads under a field's label (``hits``, ending at ``end``) ends, when it follows the
    label with no letter between ("Terms Net 30", "Invoice: INV-5521"); ``end`` when there is none. Read as printed, in
    the next 80 characters (a value is shorter: a long row's labels are not each read to its end)."""
    cut = min(h.end for h in hits)
    near = Line([], line.box, line.text[cut : end + 80])
    for h in hits:
        if (r := _value_reading(h.field, near, h.end - cut, 1.0, "x")) and r.raw:
            at = text.find(plain(r.raw), h.end)
            if at >= 0 and not _LETTER.search(text, h.end, at):
                return at + len(plain(r.raw))
    return end


def _other_label_at(text: str, at: int) -> tuple[int, set[str]]:
    """Where the longest label no value is read under (``DISTRACTORS``: "Account Number", "Customer #") starting at
    ``at`` of ``text`` ends (0 when none starts there), and the fields it is no label of."""
    found = [(m.end(), f) for f, rxs in _DISTRACT.items() for rx in rxs if (m := rx.match(text, at))]
    return max((end for end, _ in found), default=0), {f for _, f in found}


def _span_words(line: Line, start: int, end: int) -> list[Word]:
    """Words of ``line`` covering characters [start, end) of ``line.text``."""
    out, pos = [], 0
    for w in line.words:
        a, b = pos, pos + len(w.text)
        if b > start and a < end:
            out.append(w)
        pos = b + 1
    return out


def _boxes(words: list[Word]) -> list[Box]:
    b = union_all([w.box for w in words])
    return [b] if b else []


def _min_conf(words: list[Word]) -> float:
    return min((w.conf for w in words), default=1.0)


# After the label, its "No." / "No:" too: "Receipt # No.: 9876" (capitals, so with its point or colon: "NO-4471" is a number).
_SEP = re.compile(r"^[\s:#.\-–—=|]*(?:(?:no|n°|nº|#|number)\b\.?\s*[:#]?\s*|(?i:no)(?:\.\s*:?|\s*:)\s*)?")

_ID_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_/.]*[A-Za-z0-9]|[A-Za-z0-9]")

# Groups of three digits after the first one ("123 456"), with nothing after them on the line or a word next.
_DIGIT_GROUPS = re.compile(r"(?: \d{3})+(?=\s*$|\s+[^\W\d_])")


def _id_from(text: str, offset: int) -> tuple[str, int, int] | None:
    """An identifier at the start of ``text`` (after separators): letters/digits/dashes, with a digit."""
    m = _SEP.match(text)
    pos = m.end() if m else 0
    rest = text[pos:]
    tokens = list(_ID_TOKEN.finditer(rest))
    if not tokens:
        return None
    first = tokens[0]
    value, a, b = first.group(0), first.start(), first.end()
    end = None
    if not any(c.isdigit() for c in value) and len(tokens) > 1:
        nxt = tokens[1]
        gap = rest[b : nxt.start()]
        if len(gap) <= 1 and any(c.isdigit() for c in nxt.group(0)) and len(value) <= 4:
            value, b = rest[a : nxt.end()], nxt.end()
        elif re.fullmatch(r" ?- ?", gap) and nxt.group(0)[:1].isdigit() and len(value) <= 4 and value.isupper():
            # OCR's space beside the hyphen of "PO-20203": "PO -20203" is the one number.
            value, end = value + "-" + nxt.group(0), nxt.end()
    elif re.fullmatch(r"\d{1,3}", value) and (groups := _DIGIT_GROUPS.match(rest, b)):
        # "No de facture 123 456": a number printed in groups of three, alone after its label or before the next
        # words on its line ("123 456 Date ..."), is one number.
        value = rest[a : groups.end()]
    if not any(c.isdigit() for c in value):
        return None
    value = value.strip(".-/")
    return value, offset + pos + a, offset + pos + (end if end is not None else a + len(value))


# A label OCR glued to the number after it: "No.066", "Inv321", "N°factureFA2627633", "INVOICEA-2026-1".
# An all-capitals "INV2026..." is left alone: suppliers print that as part of the number.
_GLUED_LABEL = re.compile(
    r"^(?:(?:(?i:tax|sales)\s*)?(?i:invoice|facture)(?:\s*(?i:number|no)\.?)?|(?i:n°\s*facture)|(?i:no)\.+|(?i:n°|nº)|Inv\.?|#)\s*(?=[A-Za-z]{0,4}-?\d)"
)


def _unglue_label(value: str) -> str:
    rest = _GLUED_LABEL.sub("", value, count=1)
    return rest if rest != value and len(rest) >= 1 and any(c.isdigit() for c in rest) else value


def _unglue_next_word(value: str) -> str:
    """OCR ran the number into the next word on its line: "1128461Cashier" (from "1128461 Cashier: Thandar")."""
    m = re.fullmatch(r"(.*\d)([A-Z][a-z]{3,}\S*)", value)
    return m.group(1) if m and len(norm_id(m.group(1))) >= 2 else value


def _ocr_id_fix(value: str) -> str:
    """OCR reads the letter O in a prefix as a zero ("P0-40059" -> "PO-40059"), and a zero among
    digits as the letter o ("Fo8005" -> "F08005")."""
    value = re.sub(r"(?<=[A-Z])o(?=\d)|(?<=\d)o(?=\d)", "0", value)
    return re.sub(r"^([A-Za-z]+)0([A-Za-z]*)(?=-)", lambda m: m.group(1) + "O" + m.group(2), value)


_OCR_NAME_WORDS = {"itee": "ltée", "ltee": "ltée", "itée": "ltée", "ltée": "ltée", "lnc": "Inc", "lnc.": "Inc.", "ine": "Inc",
                   "ine.": "Inc.", "ltd": "Ltd", "ltd.": "Ltd.", "limitee": "limitée"}  # fmt: skip


def _ocr_name_fix(name: str) -> str:
    """Common OCR slips in company names: "Itee" for "ltée", "lronwood" for "Ironwood"."""
    out = []
    name = re.sub(r"(?<=[a-z])(?=(?:LP|LLP|LLC|Inc|Ltd|Corp)\b)", " ", name)
    name = re.sub(r"\.{2,}$", ".", name)  # a speck after the suffix: "Ltd.."  # "ServicesLP" -> "Services LP"
    name = re.sub(r"(?<!\bMc)(?<!\bMac)(?<=[a-z])(?=[A-Z][a-z])", " ", name)  # "TrueNorth" -> "True North"
    for word in name.split():
        key = word.lower()
        if key in _OCR_NAME_WORDS:  # a known word (spelled right or as OCR slips): never "repaired" below
            if key not in ("ltd", "ltd."):
                word = _OCR_NAME_WORDS[key]
        elif re.match(r"^l[bcdfghjkmnpqrstvwxz]", word):  # English words do not start "lr", "ln", ...
            word = "I" + word[1:]
        out.append(word)
    return " ".join(out)


def _looks_like_phone_or_postal(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    if re.fullmatch(r"\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]\d{4}", value) or (
        len(digits) == 10 and "-" in value and value.count("-") == 2 and len(value.split("-")[0]) == 3
    ):
        return True
    return bool(re.fullmatch(r"[A-Za-z]\d[A-Za-z]\s?\d[A-Za-z]\d", value))


_MONTH_DAY = re.compile(
    r"^(?:jan|feb|fev|mar|apr|avr|may|mai|jun|juin|jul|juil|aug|aou|sep|oct|nov|dec)[a-z]*\.?\s*\d{1,2}\b"
)

# The document's numeric date order while it is read (None: 03/04/2026 stays ambiguous).
_DAY_FIRST: ContextVar[bool | None] = ContextVar("day_first", default=None)

_STREET = re.compile(
    # "4833 Barrington St", "12 Main Street": a street's name, then its kind (English);
    r"^\s*,?\s*(?:[A-ZÀ-Ý0-9][\w'.-]*\s+){1,3}(?i:st|street|ave?|avenue|rd|road|blvd|boulevard|dr|drive|way|cres|"
    r"crescent|hwy|highway|pkwy|ln|lane|ct|court|pl|place)\b\.?(?:\s|,|$)|"
    # "2565 av. du Parc", "9777, boul. des Laurentides", "1234 rue Sainte-Catherine", "4099 Hwy 7": its kind first.
    r"^\s*,?\s*(?i:rue|boul(?:evard)?|av(?:enue)?|ch(?:emin)?|route|rang|mont[ée]e|hwy|highway)\b\.?\s+\S",
)

_DIGIT_LOOKALIKES = str.maketrans("01358", "OISSB")  # OCR's digits for letters

_LABEL_WORDS = {"invoice", "facture", "number", "numero", "date", "total", "amount", "page", "order", "bill",
                "account", "customer", "client", "reference", "receipt", "statement", "credit"}  # fmt: skip

# A due date's label and its date are in one sentence; a discount's deadline is no due date.
_SENTENCE_BREAK = re.compile(r"[.;!?]\s+[A-Z]")

_DUE_DISCOUNT = re.compile(r"discount|escompte|skonto")

_RATE_CLAUSE = re.compile(
    r"[,;]\s*\d{1,2}(?:[.,]\d{1,2})?\s*%"
)  # "..., 2% Skonto innerhalb 10 Tagen": a clause of its own

# An exchange rate for one unit of a currency: "(1 USD = 1.235 CAD)", "USD 1 = CAD 1.3521". Not arithmetic ("10 x 62.15 =
# 621.50", "13% of 550.00 = 71.50") nor a converted total ("CAD 621.50 = USD 460.37").
_FX_RATE = re.compile(
    r"\(?\s*(?:1(?:[.,]0+)?\s*[A-Z]{3}|[A-Z]{3}\s*1(?:[.,]0+)?)\s*=\s*(?:[A-Z]{3}\s*)?\d+(?:[.,]\d+)?\s*(?:[A-Z]{3})?\s*\)?"
)

_GLUED_WORD = re.compile(r"/[A-Z][a-z]{3,}$")  # a capitalised word after a slash ending an ID: "/Contract"


def _value_reading(field: str, line: Line, start: int, base: float, method: str) -> Reading | None:
    """Read ``field`` from ``line.text[start:]``."""
    text = line.text
    rest = text[start:]
    if field in ("invoice_number", "po_number"):
        got = _id_from(rest, start)
        if not got:
            return None
        value, a, b = got
        glued = _GLUED_WORD.search(value)
        if glued and field == "po_number" and any(c.isdigit() for c in value[: glued.start()]):
            # "PO#474192803B/Contract": the next label's word run onto the number after a slash, in the PDF's text.
            value, b = value[: glued.start()], b - (len(value) - glued.start())
        dated = any(da == 0 and db == len(value) for _d, da, db, _amb in parse_dates(value))
        if _looks_like_phone_or_postal(value) or dated or _MONTH_DAY.match(plain(value)):
            return None  # a date, not a number ("INV-2026-10-30", a date with more to it, is a number: B-2622)
        if any(da <= a - start < db and db >= b - start for _d, da, db, _amb in parse_dates(rest)):
            return None  # the day of a date ("30 Jun 2025"), not a number
        if any(ga == a for _v, ga, _gb, _ok in find_gst_numbers(text)):
            return None  # "782311542 RT 0001", "No. 123456782 RT0001": a business number, not an invoice or a PO
        if value.isdigit() and _STREET.search(text[b:]):
            return None  # a street number ("4833 Barrington St", "9777, boul. des Laurentides"), not an ID
        if re.fullmatch(r"(?i)(?:unit|suite|ste|bureau|apt|room|local|piece|box)\s*#?\s*\d+[a-z]?", value):
            return None  # part of an address ("Unit 7")
        if value.translate(_DIGIT_LOOKALIKES).strip("#:.-").casefold() in _LABEL_WORDS:
            return None  # a label OCR misread ("INVO1CE"), not its value
        if re.fullmatch(r"(?i)net-?\d{1,3}(?:days?|jours?)?", value):
            return None  # "Net30days": the terms (OCR ran them together), not a number
        if field == "po_number" and re.fullmatch(r"(?i)net\s?-?\d{1,3}(?:\s?(?:days?|jours?))?", value):
            return None  # "Net 30" under the next column of a tight grid: the terms, not a purchase order
        if re.fullmatch(r"(?i)page-?\d{1,3}", value):
            return None  # "Page - 1" (OCR's spaces beside the hyphen joined), not a number
        if re.fullmatch(r"\d{1,4}[.)][A-Za-z]{3,}.*", value):
            return None  # "15.Dumplings": a receipt's item number run into its description, not a number
        if re.fullmatch(r"[A-Za-z]{1,4}-?\d+[.,]\d{2}", value):
            base *= 0.5  # "PO-636.19": a dot OCR put inside the number, or a price; not to be trusted alone
        if field == "po_number" and (
            re.fullmatch(r"\$?\d{1,3}(?:[.,]\d{2})?", value) or re.fullmatch(r"\d{1,2}", value)
        ):
            return None  # a quantity, a price or a day of the month, not a purchase order
        if len(norm_id(value)) < 2 or len(value) > 30:
            return None
        words = _span_words(line, a, b)
        if any(w.source not in _AS_PRINTED for w in words):
            value = _ocr_id_fix(_unglue_label(_unglue_next_word(value)))
        return Reading(field, value, value, _boxes(words), base * _min_conf(words), method)
    if field in ("invoice_date", "due_date"):
        found = parse_dates(rest, prefer_day_first=_DAY_FIRST.get())
        if not found:
            return None
        d, a, b, ambiguous = found[0]
        if a > 30:  # the date must be close to its label
            return None
        if field == "due_date" and (
            _SENTENCE_BREAK.search(rest[:a]) or _DUE_DISCOUNT.search(_RATE_CLAUSE.split(plain(rest))[0])
        ):
            return None  # "Payment is due by the 15th. Next service 2026-12-01", "Please pay by ... to take the 2% discount"
        words = _span_words(line, start + a, start + b)
        raw = rest[a:b]
        return Reading(field, d.isoformat(), raw, _boxes(words), base * (0.6 if ambiguous else 1.0) * _min_conf(words),
                       method + ("-ambiguous" if ambiguous else ""))  # fmt: skip
    if field in AMOUNT_FIELDS:
        taxed = field.endswith("_amount") or field == "tax_total"
        number_free = _tax_line_number(rest) if taxed else None  # "HST 13% (123456782RT0001)  $26.00" (B-329)
        if number_free is not None and not looks_like_money(number_free):
            return None  # the number and the rate, the amount further right
        rest_ = rest if number_free is None else number_free
        cleaned = _PERCENT.sub(lambda m: " " * len(m.group(0)), rest_)
        cleaned = _FX_RATE.sub(lambda m: " " * len(m.group(0)), cleaned)  # "(1 USD = 1.235 CAD)": a rate, no amount
        for _d, da, db, _amb in parse_dates(cleaned):
            # "AMOUNT DUE ON April 1, 2022": the date's year is no amount; on the supplier's number's row, no date's
            # figures are ("HST 13% (123456782RT0001) 15.04.2026", B-3828)
            if number_free is not None or re.search(r"[a-z]{3}", plain(cleaned[da:db])):
                cleaned = cleaned[:da] + " " * (db - da) + cleaned[db:]
        if taxed:
            # "GST/HST Reg. No. 123456789RT0001" is a registration number, not an amount.
            if (
                (_REG_WORDS.search(plain(rest_[:12])) and not looks_like_money(rest_))
                or find_gst_numbers(rest_)
                or find_qst_numbers(rest_)
                or find_pst_numbers(f"PST {rest_[:40]}")  # "PST No. 1234567": rest is what follows the label
                or _SPLIT_BN.search(rest_)  # OCR broke the number: "HST # 18337 5716 RT 00.01"
            ):
                return None
        amounts = _amounts_in(cleaned)
        if field in _TAX_FIELDS or field == "tax_total":
            # "HST 13% on $1,000.00": the amount the tax is charged on, not the tax (further right, or the next column)
            amounts = [x for x in amounts if not _TAX_BASE.search(cleaned[: x[1]])]
        if not amounts:
            return None
        money = [a for a in amounts if looks_like_money(cleaned[a[1] : a[2]])]
        if not money and field in _TAX_FIELDS and all(abs(v) < 200 and float(v).is_integer() for v, _, _ in amounts):
            return None  # "HST 138": the rate (13% read with the % as an 8), the amount is further right
        if not money and field == "other_charges":
            return None  # "Shipping - UPS Ground   1": a line's quantity, not a charge (charges are money: 45.00)
        money = money or amounts
        value, a, b = money[-1]  # the rightmost amount on a totals row is the amount column
        words = _span_words(line, start + a, start + b)
        moneyish = looks_like_money(cleaned[a:b])
        return Reading(field, round(value, 2), rest[a:b].strip(), _boxes(words),
                       base * (1.0 if moneyish else 0.7) * _min_conf(words), method)  # fmt: skip
    if field == "payment_terms":
        value = _terms(rest)
        if not value:
            return None
        a = plain(rest).find(plain(value)[:6]) if value else 0
        words = _span_words(line, start + max(a, 0), start + max(a, 0) + len(value))
        if _DEPOSIT.search(plain(rest)):
            method += PART_OF_TERMS  # "30% d'acompte, solde à 30 j": the net days are only the balance's
        return Reading(field, value, value, _boxes(words), base * _min_conf(words), method)
    return None


# "HST 13% (123456782RT0001)  26.00", "HST #123456782RT0001 13%", "TPS (123456782RT0001)  $3.82": a receipt's tax
# line prints the supplier's number in brackets or beside the rate, the tax amount after it or further right (B-329).
_RATE = r"(?:@\s*)?\d{1,2}(?:[.,]\d{1,3})?\s*%"
_BEFORE_NUMBER = re.compile(rf"[\s:#@]*(?:{_RATE}[\s:#@]*)?([(（\[])?[\s#]*")
_AFTER_NUMBER = re.compile(rf"\s*([)）\]])?\s*({_RATE})?")


def _tax_line_number(rest: str, alone: bool = False) -> str | None:
    """``rest`` (what follows a tax's label) with the supplier's GST/HST or QST number blanked, when it prints only
    the number, in brackets or with the rate, and then nothing but figures (``alone``: nothing at all); else None."""
    found = [(a, b) for _n, a, b, _ok in find_gst_numbers(rest)] + [(a, b) for _n, a, b in find_qst_numbers(rest)]
    if len(found) != 1:
        return None
    a, b = found[0]
    before, after = _BEFORE_NUMBER.fullmatch(rest[:a]), _AFTER_NUMBER.match(rest, b)
    if not before or not after:
        return None
    tail = rest[after.end() :]
    if tail.strip() if alone else re.search(r"[^\W\d_]", tail):
        return None  # "GST/HST No. 123456782RT0001 Total 500.00": not a tax line's own words
    if not (before.group(1) and after.group(1)) and not re.search(_RATE, rest[:a]) and not after.group(2):
        return None  # "GST/HST # 123456782 RT0001": the number alone, no rate and no brackets
    return rest[:a] + " " * (b - a) + rest[b:]


# Terms that ask for part of the amount first (a deposit): "Net 30" is only the balance's terms.
_DEPOSIT = re.compile(
    r"acompte|deposit|down\s*payment|advance\s*payment|anzahlung|\d\s*%\s*(?:a|à|on|upon|at)\s*(?:la\s*)?(?:commande|order|signature)"
)


def _amounts_in(text: str) -> list[tuple[float, int, int]]:
    from ..normalize import find_amounts

    out = []
    for value, a, b in find_amounts(text):
        token = text[a:b].strip()
        digits = re.sub(r"\D", "", token)
        if not digits:
            continue
        if len(digits) >= 9 and not looks_like_money(token):  # registration and account numbers
            continue
        out.append((value, a, b))
    return out


_TERMS = [
    # "2% 10 Net 30", "2/10 Net 30", "2/10, n/30", "2% 10 days, Net 30": the rate, the discount days, the net days
    (re.compile(r"(?<![\d.])(\d{1,2})(?:\s*%\s*/?\s*|\s*/\s*|[\s.]+)(\d{1,2})(?!\d)(?:\s*(?:days?|jours?))?[\s,.;]*(?:net|n\s*/)[\s.:]*(\d{1,3})(?!\d)", re.I),
     "{0}% {1} Net {2}"),
    (re.compile(r"\bnet[\s.:]*(\d{1,3})(?!\d)", re.I), "Net {0}"),
    (re.compile(r"\bn\s*/?\s*(\d{1,3})\b", re.I), "Net {0}"),
    (re.compile(r"(?<!\d)(\d{1,3})\s*(?:days|jours|j\b)", re.I), "Net {0}"),
    (re.compile(r"\bdue[\s.]*(?:up)?on[\s.]*receipt\b|payable[\s.]*(?:a|à|sur|des|dès)[\s.]*(?:la[\s.]*)?r[ée]ception|on[\s.]*receipt", re.I), "Due on receipt"),  # a speck between words: "on.receipt"
]  # fmt: skip

_ON_RECEIPT = re.compile(
    r"(?i)\b(?:payable|due)\s+(?:up)?on\s+receipt\b|payable\s+(?:à|a|dès|des)\s+(?:la\s+)?r[ée]ception"
)

# Terms as printed, put in the words the terms parser (``coding.terms.parse_terms``) reads, on plain text (accents off):
# OCR's specks and glued words, and other languages' days, discount and "at once" ("14 Tage netto", "30 días",
# "50 gg DF", "3% Skonto innerhalb 10 Tagen", "zahlbar sofort").
_TERMS_WORDS = [
    (re.compile(r"(?<=\d)\s*(?:tag(?:en|e)(?=netto)|(?:tag(?:en|e)|dias|giorni|gg|dagen)(?![a-z]))"), " days "),
    (re.compile(r"(?<=\d)\s*j(?![a-z])"), " jours"),  # "solde à 30 j"
    (re.compile(r"(?<=\d)\s*(?=(days?|jours?))\1(?=[a-z])"), r" \1 "),  # OCR's "15jourssuivant la datedelafacture"
    (re.compile(r"(?<![a-z])skonto(?![a-z])"), "discount"),
    (re.compile(r"(?<![a-z])(?:innerhalb|binnen)(?:\s*von)?(?![a-z])"), "within"),
    (re.compile(r"(?<![a-z])bei\s*zahlung(?![a-z])"), "if paid"),
    (re.compile(r"(?<![a-z])(?:df\s*fm|dffm|fine\s*mese|fin\s*de\s*mes)(?![a-z])"), " eom "),
    (
        re.compile(r"zahlbar\s*sofort|sofort\s*(?:zahlbar|fallig)|paiement\s*immediat|payable\s*immediatement"),
        "due on receipt",
    ),  # fmt: skip
    (re.compile(r"(?<![a-z])net[\s.:]+(?=\d)"), "net "),  # "Net: 30", "Net.30"
    (re.compile(r"(?<=on)[\s.]*(?=receipt)"), " "),  # "on.receipt", "uponreceipt"
    (
        re.compile(r"(?:(?<![a-z])a|des|sur)[\s.]*(?=reception)"),
        " a ",
    ),  # also OCR's "Payablesurréception"  # "à.réception", "dès réception"
]

# "Bei Zahlung innerhalb 14 Tagen gewähren wir 2,0% Skonto": the discount's days printed before its rate.
_DAYS_THEN_RATE = re.compile(
    r"within\s*(\d{1,2})\s*days\b[^%\d]{0,40}?(\d{1,2}(?:[.,]\d{1,2})?)\s*%\s*discount(?!\s*(?:if\s*paid\s*)?(?:within\s*)?\d)"
)  # but not "zahlbar innerhalb 30 Tagen netto, 2% Skonto innerhalb 10 Tagen": that rate has its own days

# Where the terms phrase ends on its line: a sentence's end ("Net 30 days. Statements are issued at the end of the
# month."), a wide gap, or another label ("Ship Via: UPS 2 Day", "Lead time 2 weeks", "Freight: 2 Day").
_TERMS_SENTENCE_END = re.compile(r"(?<=[\w)%])[.;!?](?=\s+[A-Z])(?!\s+(?i:net|n\s*/)(?![a-z]))")

_TERMS_NEXT_LABEL = re.compile(
    r"\s{2,}(?!\s|(?i:net|n\s*/|\d))|(?<=\S)\s+(?=[A-Z][A-Za-z.#/'-]*(?: [A-Za-z#][A-Za-z.#/'-]*)?\s?:)"
    r"|(?<=\S)\s+(?=(?i:ship(?:ping)?\s*(?:via|date)|lead\s*time|freight|(?<!on )deliver(?:y|ed)|livraison|statements?|"
    r"f\.?o\.?b|(?:sales\s*)?rep|carrier|due\s*date|customer|account|p(?:\.|\s?/\s?)?o\.?\s*(?:#|no|number))(?![a-z]))"
)

_TERMS_LABEL_WORDS = re.compile(r"(?i)\s*(?:payment\s*)?terms?(?:\s*of\s*payment)?\s*:|\s*conditions?\b[^:]{0,30}:")

# A discount stated in a sentence of its own, after or before the net terms: "2% discount if paid within 10 days".
_DISCOUNT_SENTENCE = re.compile(r"(?i)^\W*\d{1,2}(?:[.,]\d{1,2})?\s*%\s*(?:discount|escompte|skonto)")

# End of month, said of the net days themselves ("Net 30 EOM", "30 days end of month", "Net 30 days from end of
# month", "within 30 days of month end", "2/10 EOM", "Net EOM"): not a month's end said of something else
# ("Statements are issued at the end of the month").
_EOM_WORDS = r"(?:eom|e\.o\.m\.?|end\s*of\s*(?:the\s*)?month|month\s*end|fin\s*de\s*mois)"

_EOM_ATTACHED = re.compile(
    r"\d{1,3}(?:st|nd|rd|th)?\s*(?:days?|jours?|months?|mois)?\s*(?:net\s*)?"
    r"(?:(?:from|after|of|following)\s*(?:the\s*)?(?:invoice\s*date\s*)?)?"
    + _EOM_WORDS
    + r"|(?:^|\bnet|\bdue)\W*"
    + _EOM_WORDS
    + r"|"
    + _EOM_WORDS
    + r"\s*(?:net\s*)?\d"
)

_EOM_ANY = re.compile(_EOM_WORDS)

# Due on receipt (or paid ahead): days elsewhere on the line are not its net days, unless the net days are printed
# with it ("Net 30 days upon receipt of invoice").
_AT_ONCE = re.compile(
    r"(?:up)?on\s*receipt|a\s*reception|\bc\.?o\.?d\b|cash\s*on\s*delivery|comptant|immediate|due\s*now"
)

_PREPAID = re.compile(r"(?<![a-z])pre-?paid(?![a-z])")

_NET_PRINTED = re.compile(r"\bn(?:et)?\s*/?\s*\d|\d{1,3}\s*(?:days?|jours?)\s*net")

# A net day of the next month ("Net 10th prox"), or net months: not the net days of OCR's run-together discount.
# "2% 10 net 1 month": the discount's days stated as days, so the net is read as months, not as 1 day.
_RATE_THEN_MONTHS = re.compile(
    r"(\d{1,2}(?:[.,]\d{1,2})?\s*%\s*\d{1,2})(?!\s*(?:days?|jours?))\s*[,;]?\s*(?=n(?:et)?\s*/?\s*\d{1,2}\s*(?:months?|mois))"
)

# "Net 15th following (month)": the 15th of the next month, as "15 prox".
_FOLLOWING = re.compile(r"(\d{1,2})(?:st|nd|rd|th)\s*(?:of\s*(?:the\s*)?)?following(?:\s*month)?(?![a-z])")

_AFTER_NET_NUMBER = re.compile(r"\s*(?:st|nd|rd|th|months?|mois|weeks?|wks?|semaines?|prox)(?![a-z])")

# OCR runs a row's words together ("Net30Freight:2Day", "Net30ShipVia:UPS2Day", "Net10thprox", "Net 1Oth prox"): the
# words are set apart again where figures and letters meet (an ordinal's "th" stays with its number).
_UNGLUE = [
    (re.compile(r"(?<=\d)[Oo](?=\d|th)"), "0"),
    (re.compile(r"(\d(?:st|nd|rd|th))(?=[A-Za-z])"), r"\1 "),
    (re.compile(r"(?<=\d)(?=[A-Za-z])(?!(?:st|nd|rd|th)(?![A-Za-z]))"), " "),
    (re.compile(r"(?<=[A-Za-z])(?=\d)"), " "),
]

# "Net 30th" with no month after it: OCR's or the printer's "th" on the net days.
_NET_ORDINAL_DAYS = re.compile(r"\bnet\s*(\d{1,3})(?:st|nd|rd|th)(?!\s*(?:prox|following|of|month))")


def _terms_phrase(text: str) -> str:
    """The terms phrase at the start of ``text`` (a terms label's value, or a sentence): up to the next sentence, wide
    gap or label, with a discount stated in the next sentence."""
    text = unicodedata.normalize("NFKC", text)  # a speck read as a middle dot is a space later, not a gap
    for rx, sub in _UNGLUE:
        text = rx.sub(sub, text)
    label = _TERMS_LABEL_WORDS.match(text)
    start = label.end() if label else 0
    sentences = []
    pos = start
    for m in _TERMS_SENTENCE_END.finditer(text, start):
        sentences.append(text[pos : m.start()])
        pos = m.end()
    sentences.append(text[pos:])
    first = _clip_at_label(sentences[0])
    rest = [_clip_at_label(x) for x in sentences[1:] if _DISCOUNT_SENTENCE.match(x)]
    return ". ".join([first, *rest[:1]]) if first.strip() else first


def _clip_at_label(text: str) -> str:
    m = _TERMS_NEXT_LABEL.search(text.strip())
    return text.strip()[: m.start()] if m else text.strip()


def _terms(text: str) -> str | None:
    """The terms printed in ``text``, in the short form the app counts the due date from ("Net 30", "2% 10 Net 30",
    "Net 30 EOM", "Net 10 prox", "Net 1 month", "2% 10 days", "Due on receipt"): what ``parse_terms`` reads in the
    terms phrase, written so that it reads the same in the short form."""
    from ...coding.terms import parse_terms

    # OCR's full-width comma ("2%10，Net30") and a speck read as a middle dot ("Net·30")
    text = plain(_terms_phrase(text))
    # "2%10,.Net45", "2.10 net 30": a rate, its days and the net days as OCR runs them together.
    text = _TERMS[0][0].sub(
        lambda m: (
            m.group(0) if _AFTER_NET_NUMBER.match(text, m.end()) else f" {m.group(1)}% {m.group(2)} net {m.group(3)} "
        ),
        text,
    )
    for rx, words in _TERMS_WORDS:
        text = rx.sub(words, text)
    text = _DAYS_THEN_RATE.sub(lambda m: f"{m.group(2)}% discount within {m.group(1)} days", text)
    text = _RATE_THEN_MONTHS.sub(r"\1 days, ", text)
    text = _FOLLOWING.sub(r"\1 prox", text)
    if "prox" not in text:
        text = _NET_ORDINAL_DAYS.sub(r"net \1", text)
    if not _NET_PRINTED.search(text):
        if _AT_ONCE.search(text):
            return "Due on receipt"
        if _PREPAID.search(text):
            return None
    text = _EOM_ANY.sub(" eom " if _EOM_ATTACHED.search(text) else " ", text)  # "month end" too, as "EOM"
    t = parse_terms(text)
    if t.discount_days is not None and not t.prox_day and not t.discount_prox_day:
        from ...coding.terms import _prox_day

        if day := _prox_day(text):  # "2% 10 days, Net 10th prox": the app counts no discount with prox net days
            return f"Net {day} prox"
    return _terms_form(t)


def _terms_form(t) -> str | None:  # noqa: ANN001 - a coding.terms.Terms
    """``t`` written as short terms that ``parse_terms`` reads back as ``t``."""
    if t.on_receipt:
        return "Due on receipt"
    eom = " EOM" if t.eom else ""
    rate = f"{t.discount_pct:g}%" if t.discount_pct else ""
    if rate and t.discount_prox_day:
        if t.prox_day == t.discount_prox_day:
            return f"{rate} {t.discount_prox_day} prox"
        return f"{rate} {t.discount_prox_day} prox, Net " + (f"{t.prox_day} prox" if t.prox_day else f"{t.net_days}")
    if t.prox_day and t.this_month:  # (a day of the invoice's own month, B-3076)
        from ...coding.terms import _ordinal

        return f"Net {_ordinal(t.prox_day)} of the month"
    if t.prox_day:
        return f"Net {t.prox_day} prox"
    if t.net_months:
        net = f"Net {t.net_months} month{'s' if t.net_months > 1 else ''}{eom}"
        return f"{rate} {t.discount_days} days, {net}" if rate and t.discount_days is not None else net
    if rate and t.discount_days is not None:
        return (
            f"{rate} {t.discount_days} days"
            if t.net_days is None
            else f"{rate} {t.discount_days} Net {t.net_days}{eom}"
        )
    if t.net_days is not None:
        return "Due EOM" if t.net_days == 0 and t.eom else f"Net {t.net_days}{eom}"
    return None
