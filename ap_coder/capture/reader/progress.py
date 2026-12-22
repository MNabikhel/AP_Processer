# ruff: noqa: E501  (label tables read best one per line)
"""A progress billing (D-274): a contractor's application for payment on a subcontract, read from the page's lines by
their labels: the work completed to date, the work billed before, the work this period, the holdback taken off it
(and its percent), the taxes, the total before the holdback and the amount due; and whether it releases a holdback
held before. Each amount is the last printed on its label's row of the page ("6. Less holdback 10%   (7,500.00)",
``layout_rows``); a label must be the row's own words, so a line item named for one ("Retainage billing - Phase 2")
is none.

``read_progress`` gives what is read as a plain dict (kept beside the coding, ``schema.PROGRESS_BILLING``), or None
for an invoice that is no progress billing: one holds something back, releases a holdback, or bills the work this
period beside what was billed before or to date. ``adds_up``: the work this period, less the holdback, plus the taxes
is the amount due as printed (and the work to date less the work before is the work this period, when both are
printed): only then are its amounts used for the coding (``ai/offline_coder``) and the voucher (``erp/jde_retainage``),
and its totals the reader's (``entry``). ``progress_billing`` reads a document's pages.

Its own part of the rule reader: it uses ``_common`` only.
"""

from __future__ import annotations

import re
from typing import Any

from ...core.parsing import find_amounts
from ..types import DocLayout
from ._common import HELD_BACK, HOLDBACK, PCT, THIS_PERIOD, plain

# The line a progress billing printed without a line table is coded as (a G702-style application: ``ai/offline_coder``)
PROGRESS_LINE = "Work completed this period"
# Before a label: a G702's line number ("5.", "6 a)").
_NUMBERED = r"\W*(?:\d{1,2}\s*[.)]\s*)?(?:[a-h]\s*[.)]\s*)?"
_TAXES = r"tax(?:es)?"
# Each amount's labels, the line's words before its amount (accents off, lower case); in this order, the first that
# fits a line is its.
LABELS: dict[str, str] = {
    "holdback": rf"{HELD_BACK}(?:\s*(?:for\s*)?{THIS_PERIOD})?(?:\s*(?:of|on|at|de|a|@)?\s*{PCT})?"
    r"(?:\s*\(?(?:of|on|sur)\s*(?:the\s*)?(?:completed\s*)?(?:work|travaux)(?:\s*this\s*period)?\)?)?",
    "net": rf"net\s*(?:amount\s*)?(?:{THIS_PERIOD}|of\s*{HOLDBACK}|after\s*{HOLDBACK}|billing|claim|before\s*{_TAXES})|current\s*amount\s*before\s*{_TAXES}"
    rf"|(?:amount|(?:sub\s*-?\s*)?total)\s*(?:less|net\s*of|after)\s*{HOLDBACK}|total\s*earned\s*less\s*{HOLDBACK}|montant\s*net",
    "previous": r"(?:less\s*:?\s*|moins\s*:?\s*)?(?:previous(?:ly)?\s*(?:billed|billings?|applications?|certificates?(?:\s*for\s*payment)?"
    r"|claims?|invoiced|progress\s*billings?|work)|(?:billed|invoiced)\s*previously|(?:travaux\s*)?factur[ea]s?\s*(?:precedemment|anterieurement))",
    "held": rf"(?:less\s*:?\s*)?(?:{PCT}\s*)?{HOLDBACK}\s*(?:retained\s*|held\s*)?to\s*date(?:\s*{PCT})?",
    "paid": r"less\s*:?\s*previous\s*payments?(?:\s*certified)?",
    "to_date": r"(?:total\s*)?(?:work\s*)?(?:completed|done|performed)(?:\s*(?:and|&)\s*stored)?\s*to\s*date|(?:total\s*)?(?:billed|work)\s*to\s*date"
    r"|travaux\s*(?:executes|realises)\s*a\s*ce\s*jour|facture\s*a\s*ce\s*jour",
    "amount_due": r"(?:(?:current|net|total|invoice)\s*)*(?:payment|amount|balance|total)\s*(?:now\s*)?(?:due|payable|owing)"
    rf"(?:\s*(?:now|(?:for\s*)?(?:{THIS_PERIOD}|this\s*invoice)))?"
    r"|net\s*payable(?:\s*this\s*(?:claim|invoice))?|please\s*pay|montant\s*(?:du|a\s*payer)|solde\s*(?:du|a\s*payer)|total\s*a\s*payer",
    "total": rf"(?:invoice\s*|gross\s*|grand\s*)?total(?:\s*(?:amount|invoice|this\s*invoice|before\s*holdback|(?:including|incl\.?|with)\s*{_TAXES}))?|total\s*de\s*la\s*facture",
    "subtotal": rf"sub\s*-?\s*total(?:\s*{THIS_PERIOD})?|sous\s*-?\s*total|total\s*(?:before\s*{_TAXES}|work|avant\s*taxes)"
    rf"|(?:total|gross)\s*(?:amount|value|work|progress)?\s*(?:completed|performed|billed|claimed)?\s*{THIS_PERIOD}"
    rf"|gross\s*(?:billing|claim|progress)|current\s*work|(?:value\s*of\s*)?work\s*(?:completed|performed|done)\s*{THIS_PERIOD}",
}  # fmt: skip
_LABELS = {name: re.compile(rf"^{_NUMBERED}(?:{pattern})\W*$") for name, pattern in LABELS.items()}
# The work this period, anywhere in a line of its own words ("Mechanical rough-in - work this period"), never a
# holdback's, a tax's or a net's
_THIS_PERIOD = re.compile(r"\bthis\s*(?:period|application|billing|claim)\b|\bcurrent\s*(?:period|billing|application|claim)\b"
                          r"|travaux\s*de\s*la\s*periode")  # fmt: skip
_NOT_THIS_PERIOD = re.compile(
    rf"{HOLDBACK}|\bnet\b|\b(?:gst|hst|pst|qst|rst|tps|tvq|tvh|tax(?:es)?)\b|\bdue\b|\bpayable\b"
)
# A holdback paid out: a line that bills it ("Holdback release - Phase 1", "Release of retainage")
_RELEASE = re.compile(rf"{HOLDBACK}\s*(?:release|released|payout|paid\s*out)|release\s*(?:of\s*)?(?:the\s*)?(?:\d{{1,2}}\s*%\s*)?{HOLDBACK}"
                      r"|liberation\s*(?:de\s*)?(?:la\s*)?retenue|retenue\s*liberee")  # fmt: skip
# (its rate may follow with no space: a scan's "GST5%on45,000.00")
_TAX = re.compile(rf"^{_NUMBERED}(?:(?:total|add|plus)\s*:?\s*)?(?:{PCT}\s*)?(gst\s*/\s*hst|hst|gst|qst|pst|rst|tps|tvq|tvh)(?![a-z])")  # fmt: skip
_TAX_TYPES = {
    "gst": "GST",
    "tps": "GST",
    "hst": "HST",
    "tvh": "HST",
    "qst": "QST",
    "tvq": "QST",
    "pst": "PST",
    "rst": "PST",
}
_MONEY = re.compile(r"\d[.,]\d{2}$")
_RATE = re.compile(r"(\d{1,2}(?:[.,]\d{1,2})?)\s*%")


def _last_money(text: str) -> tuple[float, int] | None:
    """The last amount printed as money on a line (two decimals) and where it starts; None when there is none."""
    found = [(value, start) for value, start, end in find_amounts(text)
             if _MONEY.search(text[start:end].rstrip(")-CRcr "))]  # fmt: skip
    return found[-1] if found else None


def _rate(label: str) -> float | None:
    m = _RATE.search(label)
    return float(m.group(1).replace(",", ".")) if m else None


def layout_rows(layout: DocLayout) -> list[str]:
    """The pages' rows, top to bottom, each its lines read left to right: a label and its amount printed apart are
    one row ("Less holdback 10%" ... "(4,500.00)")."""
    out: list[str] = []
    for page in layout.pages:
        rows: list[list[Any]] = []
        for line in sorted(page.lines, key=lambda li: li.box.cy):
            if rows and abs(line.box.cy - rows[-1][0].box.cy) <= max(line.box.height, rows[-1][0].box.height) / 2:
                rows[-1].append(line)
            else:
                rows.append([line])
        out += ["   ".join(li.text for li in sorted(row, key=lambda li: li.box.x0)) for row in rows]
    return out


def _lines_read(rows_text: list[str]) -> tuple[dict[str, list[float]], dict[str, Any], list[float]]:
    """{label: its amounts, in the page's order}; the holdback's percent, the taxes by type added up and whether a row
    releases a holdback; and the amounts of the rows billing the work this period."""
    read: dict[str, list[float]] = {}
    said: dict[str, Any] = {"taxes": {}, "release": False, "rate": None}
    rows: list[float] = []
    for line in rows_text:
        money = _last_money(line)
        if money is None:
            continue
        value, at = money
        words = plain(line[:at]).strip().rstrip("$ ")
        if _RELEASE.search(words):
            said["release"] = True
            continue
        tax = _TAX.match(words)
        if tax:
            kind = tax.group(1).replace(" ", "")
            rate = _rate(words)
            name = "HST" if kind == "gst/hst" and rate and rate > 5 else _TAX_TYPES.get(kind, "GST")
            said["taxes"][name] = round(said["taxes"].get(name, 0.0) + value, 2)
            continue
        label = next((name for name, pattern in _LABELS.items() if pattern.match(words)), None)
        if label == "holdback":
            value, said["rate"] = abs(value), _rate(words)
        if label is not None:
            read.setdefault(label, []).append(value)
        elif _THIS_PERIOD.search(words) and not _NOT_THIS_PERIOD.search(words):
            rows.append(value)
    return read, said, rows


def read_progress(rows_text: list[str]) -> dict[str, Any] | None:
    """What a progress billing's rows (``layout_rows``) say (the module's first lines), or None when it is none."""
    read, said, rows = _lines_read(rows_text)
    last = {label: amounts[-1] for label, amounts in read.items()}
    to_date, previous = last.get("to_date"), last.get("previous")
    taxes = said["taxes"]
    on_all = _to_date_less_paid(read, taxes)
    holdback = round(last.get("holdback") or (last["held"] if on_all and "held" in last else 0.0), 2)
    if not holdback and not said["release"] and not (rows and (to_date is not None or previous is not None)):
        return None
    # What may be the work this period, the likeliest first: a subtotal (the last, or one above it: "Total this period
    # | Holdback | Subtotal | GST"), the rows billing it, the work to date less the work before.
    works = [*reversed(read.get("subtotal", [])), *([round(sum(rows), 2)] if rows else [])]
    if to_date is not None and previous is not None:
        works.append(round(to_date - abs(previous), 2))
    dues = [*reversed(read.get("amount_due", [])), *reversed(read.get("total", []))]
    add_up = [(work, due) for work in works for due in dues
              if abs(work - holdback + sum(taxes.values()) - due) < 0.005]  # fmt: skip
    this_period, due = add_up[0] if add_up else (works[0] if works else None, last.get("amount_due"))
    adds_up = bool(add_up) and on_all is None
    if adds_up and to_date is not None and said["rate"] and abs(holdback - to_date * said["rate"] / 100) < 0.011:
        # Held back on all the work to date, so what was billed before may be net of its holdback: no work this period
        adds_up = abs(to_date - this_period) < 0.005
    if adds_up and to_date is not None and previous is not None:
        adds_up = abs(to_date - abs(previous) - this_period) < 0.005
    return {
        "this_period": this_period, "previous": abs(previous) if previous is not None else None,
        "to_date": to_date, "holdback": holdback, "holdback_rate": said["rate"], "taxes": taxes,
        "amount_due": due, "release": said["release"], "adds_up": adds_up,
    }  # fmt: skip


def _to_date_less_paid(read: dict[str, list[float]], taxes: dict[str, float]) -> tuple[float, float] | None:
    """(the net billed, the amount due) of a G702-style application worked out from the start of the work: the work to
    date less the holdback on all of it is what is earned, and that less the certificates before (net of theirs) is the
    net billed ("Total earned less holdback | Less previous certificates | Net amount this claim"), whatever its row is
    called, proven by the amount due it makes with the taxes. The work this period is printed nowhere: what the page's work to date less those certificates leaves is no work. None for any other."""
    before = [*read.get("previous", []), *read.get("paid", [])]
    held = [*read.get("held", []), *read.get("holdback", [])]
    if not (before and before[-1] and read.get("to_date") and held):  # (nothing before: all the work is this period's)
        return None
    earned = round(read["to_date"][-1] - abs(held[-1]), 2)
    if not any(abs(net - earned) < 0.005 for net in read.get("net", [])):
        return None
    net = round(earned - abs(before[-1]), 2)
    due = round(net + sum(taxes.values()), 2)
    if any(abs(v - due) < 0.005 for v in [*read.get("amount_due", []), *read.get("total", [])]):
        return net, due
    return None


def billed_totals(layout: DocLayout) -> dict[str, Any] | None:
    """{"subtotal", "taxes", "grand_total"} of a progress billing that holds part of it back and adds up as printed: the
    work this period and the total before the holdback (D-274), or, of one worked out to date (``_to_date_less_paid``),
    the net it bills and its amount due. None for any other."""
    billing = progress_billing(layout)
    if not billing or billing["release"] or not billing["holdback"]:
        return None
    work, taxes = billing["this_period"], billing["taxes"]
    if billing["adds_up"]:
        return {"subtotal": work, "taxes": taxes, "grand_total": round(work + sum(taxes.values()), 2)}
    return to_date_totals(layout)


def to_date_totals(layout: DocLayout) -> dict[str, Any] | None:
    """``billed_totals`` of an application worked out to date, None for any other: its work this period is printed
    nowhere outside its schedule of values."""
    for page in layout.pages:
        read, said, _rows = _lines_read(layout_rows(DocLayout([page], layout.source)))
        found = _to_date_less_paid(read, said["taxes"])
        if found:
            return {"subtotal": found[0], "taxes": said["taxes"], "grand_total": found[1]}
    return None


def progress_billing(layout: DocLayout) -> dict[str, Any] | None:
    """``read_progress`` of a document: its first page whose own amounts add up (a claim with its schedule of values, or
    another application, behind it prints the holdback and the taxes again), else all its pages together."""
    whole = read_progress(layout_rows(layout))
    if whole is None or whole["adds_up"] or len(layout.pages) < 2:
        return whole
    for page in layout.pages:
        read = read_progress(layout_rows(DocLayout([page], layout.source)))
        if read is not None and read["adds_up"] and read["holdback"]:
            return {**read, "release": whole["release"]}
    return whole
