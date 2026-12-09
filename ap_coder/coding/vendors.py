"""Vendor master and payment-fraud / duplicate signals.

Each vendor is identified by its normalised name (``memory.vendor_key``). Its history comes from the
invoices already in the database; a small ``vendors`` table holds what AP sets by hand (on hold,
expected GST/HST number, notes). ``vendor_findings`` turns that into checks on a new invoice:

* VENDOR_ON_HOLD (error, never approved anyway: B-1544): AP put this vendor on hold, or JD Edwards did; and
  VENDOR_PAYMENTS_HELD (warning): JD Edwards holds its payments only (hold payment code 2), vouchers still entered
* VENDOR_CHANGED_FROM_HELD (error, an Approver's to approve: D-142; the server's review screen, ``moved_off_hold``): a
  held vendor's invoice (by the vendor read, its GST/HST number or bank account) coded to another vendor
* VENDOR_TAX_NUMBER_CHANGED (error, approved only with a reason: D-141): GST/HST number differs from earlier invoices /
  the vendor master, a classic sign of a fake invoice or changed payment details; and VENDOR_TAX_ACCOUNT_DIFFERS
  (warning): the same nine-digit business number with another GST/HST account after RT (a branch's: D-219)
* AMOUNT_UNUSUAL (warning): far above what this vendor usually bills
* POSSIBLE_DUPLICATE_AMOUNT (warning): same vendor, same total, close date, different invoice number
* VENDOR_NEW (info): first invoice from this vendor, or none approved yet (no penalty, but never touchless)
* DUPLICATE_IN_ERP (error): the same vendor and invoice number is in the ERP's invoice register
* DUPLICATE_OTHER_COMPANY (warning): the same vendor and invoice number is entered in JD Edwards, but only under
  another company than the invoice's (D-267): keyed to the wrong company?
* DUPLICATE_OTHER_VENDOR (warning): same invoice number and total under another vendor name
* VENDOR_NOT_IN_MASTER (error): a vendor master was imported from the ERP and this vendor is not in it
  (by name or GST/HST number): pick the vendor from the list, or add it as a new vendor
* VENDOR_ADDED_HERE (error): a new vendor added to the vendor list from the review screen, not yet in the ERP
* VENDOR_QST_CHANGED / VENDOR_PST_CHANGED (error, with a reason: D-141): the QST or PST number differs from the
  vendor's
* VENDOR_MATCHED_BY_TAX_NUMBER (info): not found by name, but the GST/HST number belongs to a master vendor
* CREDIT_NOTE_FOR (info) / CREDIT_NOTE_ORIGINAL_UNKNOWN (info) / CREDIT_EXCEEDS_INVOICE (warning): the invoice a
  credit note credits, found or not, and a credit larger than it
* VENDOR_BANK_CHANGED (error, with a reason: D-141): the bank details printed for payment differ from the ones on
  this vendor's approved invoices, the most common payment fraud (a fake "our banking details have changed"); and
  VENDOR_BANK_NOT_JDE (error, with a reason): not the account JD Edwards pays the vendor on

The changed numbers and bank details are errors that "Approve anyway" covers only with a reason (how the change was
confirmed), which the approval keeps in the audit trail (D-141).

Entry points: ``vendor_findings``, ``norm_invoice_number`` (how invoice numbers compare everywhere),
``master_vendor_id``, and ``master_columns`` / ``master_rows`` (the vendor master import).
"""

from __future__ import annotations

import datetime as dt
import re
import statistics
from collections import Counter
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from ..core.headers import header_key, jde_names, match_columns
from ..core.keys import ACCOUNT_LABEL as _ACCOUNT_LABEL
from ..core.keys import (  # noqa: F401  (the names this module had: imported from here too)
    ADDED_HERE,
    IN_ERP,
    company_code,
    mask_account,
    master_vendor_id,
    norm_invoice_number,
    norm_tax_number,
    other_tax_account,
    same_tax_number,
)
from ..core.keys import BUSINESS_NUMBER as _BUSINESS_NUMBER
from ..core.memory import vendor_key
from ..core.store.vendor_master import NEVER_TAKEN  # (X: the search types never taken unless the company lists others)

if TYPE_CHECKING:
    from ..core.schema import InvoiceCoding
    from ..core.store import Store

ERROR, WARNING, INFO = "error", "warning", "info"
ON_HOLD, ACTIVE = "on_hold", "active"
MOVED_OFF_HOLD = "VENDOR_CHANGED_FROM_HELD"  # a held vendor's invoice coded to another vendor (D-142)
UNUSUAL_FACTOR = 3.0  # total above 3x this vendor's median...
UNUSUAL_MIN_GAP = 1000.0  # ...and at least this much above it
UNUSUAL_MIN_HISTORY = 3
DUPLICATE_WINDOW_DAYS = 45

_QST_FILE = re.compile(r"(\d{10})(?:tq\d{0,4})?")


def same_qst_number(a: Any, b: Any) -> bool:
    """Whether two QST numbers are the same registration: like ``same_tax_number``, a vendor list keeping only the
    10 digits ("1234567890") matches the invoice's full number ("1234567890 TQ 0001"); two full ones must match."""
    a, b = norm_tax_number(a), norm_tax_number(b)
    if not a or not b:
        return False
    if a == b:
        return True
    file_a, file_b = _QST_FILE.fullmatch(a), _QST_FILE.fullmatch(b)
    if not file_a or not file_b or (len(a) == 16 and len(b) == 16):
        return False
    return file_a.group(1) == file_b.group(1)


def bank_digits(value: Any) -> tuple[str, tuple[str, ...]]:
    """(every digit in order, the sorted numbers without leading zeros): the same account written
    "004-12345-1234567", "Transit 12345, Institution 004, Account 1234567" or "inst 4 transit 12345 ..."
    compares equal on one of them."""
    runs = re.findall(r"\d+", str(value or ""))
    return "".join(runs), tuple(sorted(r.lstrip("0") or "0" for r in runs))


_MONEY = re.compile(r"\d[\d,. ]*[.,]\d{2}(?!\d)")
# Where the banking details end: a number after its own label (an IBAN or SWIFT code after theirs), and the words that
# start something else on the same line ("..., quoting invoice NW-2026-0912", "ref. 88231", "Call 416-555-1212"). A
# label and its number may run into each other, as a scan's OCR reads them ("Transit10184Institution005", B-2721).
_BANK_NUMBER = re.compile(
    r"(?i)\biban\b\W{0,3}[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"
    r"|\b(?:swift|bic)\b\W{0,3}[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?\b"
    r"|(?<![a-z])(?:transit|institution|inst|branch|account|acct|a/c|compte|routing|aba)(?![a-z])\D{0,15}?\d"
    r"(?:[\d -]*\d)?"
)
_BANK_END = re.compile(
    r"(?i)\b(?:quot(?:e|ing)|invoices?|inv|facture|ref|reference|r[ée]f[ée]rence|date|order|po|questions?|call|"
    r"phone|tel|t[ée]l[ée]phone|fax|e-?mail|courriel)\b"
)


def bank_digit_count(text: str) -> int:
    """How many digits bank details hold, amounts of money not counted."""
    return sum(c.isdigit() for c in _MONEY.sub(" ", text))


def cut_bank_details(details: str) -> str:
    """Bank details (from their first banking word) up to the end of the account: up to the first word of something
    else once the account's digits are in (the invoice number every invoice quotes would make each one a changed
    account), then up to the last labelled number."""
    end = next((m.start() for m in _BANK_END.finditer(details) if bank_digit_count(details[: m.start()]) >= 5), None)
    details = details[:end]
    numbers = list(_BANK_NUMBER.finditer(details))
    return (details[: numbers[-1].end()] if numbers else details).rstrip(" ,;:.(-–")


def _same_digits(a: Any, b: Any) -> bool:
    (digits_a, runs_a), (digits_b, runs_b) = bank_digits(a), bank_digits(b)
    return bool(digits_a) and (digits_a == digits_b or runs_a == runs_b)


def same_bank_account(a: Any, b: Any) -> bool:
    """One account however written. Invoices approved before B-176 stored the whole banking line ("... Account
    1234567. Questions? Call 416-555-1212"): both sides are also compared cut at the account, as they are read now."""
    if _same_digits(a, b):
        return True
    cut_a, cut_b = ("; ".join(cut_bank_details(part) for part in str(v or "").split("; ")) for v in (a, b))
    return _same_digits(cut_a, cut_b)


def bank_branch(value: Any) -> str:
    """The bank details' other numbers, as printed ("00012 003": transit, institution or the like), never the
    account's digits: the numbers outside the one after "Account", else every number but the last. "" when none."""
    text = str(value or "")
    labelled = _ACCOUNT_LABEL.search(text)
    if labelled:
        return " ".join(re.findall(r"\d+", f"{text[: labelled.start(1)]} {text[labelled.end(1) :]}"))
    return " ".join(re.findall(r"\d+", text)[:-1])


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _credit_note_findings(
    coding: InvoiceCoding, store: Store, history: list[dict[str, Any]]
) -> list[tuple[str, str, str]]:
    """A credit note names the invoice it credits: find it (here or in the ERP register) and check the credit is
    not more than that invoice."""
    printed = coding.original_invoice_number.strip()
    if coding.grand_total >= 0 or not printed:
        return []
    wanted = norm_invoice_number(printed)
    original = next(
        (h for h in history if norm_invoice_number(h["invoice_number"]) == wanted and (h["grand_total"] or 0) > 0
         and h["status"] not in ("rejected", "failed")),  # never billed: not what it credits (B-1483)
        None,
    )  # fmt: skip
    if original is None:
        posted = [r for r in store.in_erp(coding.vendor_name, printed, None) if r["total"] > 0]
        if posted:
            original = {"invoice_number": posted[0]["invoice_number"], "grand_total": posted[0]["total"], "id": None,
                        "status": "in the ERP"}  # fmt: skip
    if original is None:
        unknown = f"credits invoice {printed}, which is not in AP Coder or the ERP register: check it was billed"
        return [(INFO, "CREDIT_NOTE_ORIGINAL_UNKNOWN", unknown)]
    where = f"#{original['id']}, {original['status']}" if original.get("id") else original["status"]
    found = f"credits invoice {original['invoice_number']} ({where}, total {original['grand_total']:,.2f})"
    out = [(INFO, "CREDIT_NOTE_FOR", found)]
    # Earlier credit notes against the same invoice count too (not rejected ones).
    earlier = sum(
        abs(h["grand_total"] or 0) for h in history
        if (h["grand_total"] or 0) < 0 and h["status"] not in ("rejected", "failed")
        and norm_invoice_number(h.get("original_invoice_number") or "") == wanted
    )  # fmt: skip
    credited = abs(coding.grand_total) + earlier
    if credited > (original["grand_total"] or 0) + 0.01:
        with_earlier = f" with earlier credit notes ({credited:,.2f} in all)" if earlier else f" ({credited:,.2f})"
        out.append((WARNING, "CREDIT_EXCEEDS_INVOICE",
                    f"the credit{with_earlier} is more than invoice {original['invoice_number']} "
                    f"({original['grand_total']:,.2f}): check the amounts with the vendor"))  # fmt: skip
    return out


def _by(vendor: dict[str, Any]) -> str:
    """ " by Jane on 2026-10-16" from the note a vendor added on the review screen keeps."""
    match = re.match(r"Added by (.+?) on (\d{4}-\d{2}-\d{2})", str(vendor.get("notes") or ""))
    return f" by {match.group(1)} on {match.group(2)}" if match else ""


def norm_pst_number(value: Any) -> str:
    """A PST/RST number by its digits: "PST-1234-5678" and "1234 5678" are the same."""
    return re.sub(r"\D", "", str(value or ""))


# (severity, check code, invoice field, vendor list column, the history key from ``Store.vendor_invoices``, name,
# normaliser, same?) for each tax registration number an invoice prints. An error: approved only with a reason (D-141).
_TAX_NUMBERS = (
    (ERROR, "VENDOR_TAX_NUMBER_CHANGED", "gst_hst_registration_number", "expected_gst", "gst_hst_number",
     "GST/HST number", norm_tax_number, same_tax_number),
    (ERROR, "VENDOR_QST_CHANGED", "qst_registration_number", "qst_number", "qst_number", "QST number",
     norm_tax_number, same_qst_number),
    (ERROR, "VENDOR_PST_CHANGED", "pst_registration_number", "pst_number", "pst_number", "PST number",
     norm_pst_number, lambda a, b: norm_pst_number(a) == norm_pst_number(b)),
)  # fmt: skip


def _another_account(field: str, printed: Any, known: Any) -> bool:
    """Whether the GST/HST number an invoice prints is none of the vendor's (``known``) but another GST/HST account
    of the same business as one of them (``other_tax_account``): a warning, not a changed number (D-219)."""
    return (
        field == "gst_hst_registration_number"
        and not any(same_tax_number(printed, k) for k in known)
        and any(other_tax_account(printed, k) for k in known)
    )


def tax_number_findings(
    coding: InvoiceCoding, master: dict[str, Any] | None, history: list[dict[str, Any]]
) -> list[tuple[str, str, str]]:
    """Each tax number printed on the invoice (GST/HST, QST, PST) against the vendor's: the one in the vendor list
    when it has one, else the ones on this vendor's approved invoices. A different number is a classic sign of a
    fake invoice or a bill from another company under a known name; a GST/HST number with the vendor's nine digits
    and other digits after RT is the same business, and only said (``_another_account``)."""
    out = []
    for severity, code, field, column, past, name, norm, same in _TAX_NUMBERS:
        printed = str(getattr(coding, field, "") or "")
        if not norm(printed):
            continue
        if master and norm(master.get(column)):
            known, where = {master[column]}, "the vendor list's"
        else:
            known = {h.get(past) or "" for h in history if h["status"] == "approved"} - {""}
            where = "this vendor's usual"
        if _another_account(field, printed, known):
            out.append((WARNING, "VENDOR_TAX_ACCOUNT_DIFFERS",
                        f"{name} {printed} has the same business number as {where} ({', '.join(sorted(known))}) but "
                        "is another of its GST/HST accounts (a branch or a division can have its own); nothing to "
                        "fix: look the number up on the CRA's GST/HST registry if in doubt"))  # fmt: skip
        elif known and not any(same(printed, k) for k in known):
            out.append((severity, code, f"{name} {printed} differs from {where} ({', '.join(sorted(known))}); "
                        "confirm with the vendor before paying"))  # fmt: skip
    return out


def usual_tax_numbers(history: list[dict[str, Any]]) -> dict[str, str]:
    """{invoice field: number} of each tax number (GST/HST, QST, PST) the vendor's approved invoices (``history``,
    ``Store.vendor_invoices``, newest first) all carried, as the newest printed it; none where they carried none or
    several (B-2638)."""
    out = {}
    for _severity, _code, field, _column, past, _name, norm, _same in _TAX_NUMBERS:
        numbers = [str(h.get(past) or "") for h in history if h["status"] == "approved" and norm(h.get(past))]
        if numbers and len({norm(n) for n in numbers}) == 1:
            out[field] = numbers[0].strip()
    return out


def vendor_number_problems(vendor: dict[str, Any]) -> list[str]:
    """What is wrong with the tax numbers the vendor list holds for a vendor (the Vendors page warns, D-65): a GST/HST
    number not in the format 123456789 RT0001 (a 9-digit Business Number alone is fine) or failing the CRA's check
    digit, a QST number not in the format 1234567890 TQ0001 (its 10 digits alone are fine). The review screen fills
    these numbers in."""
    from .tax import gst_check_digit_ok, normalise_registration, valid_gst_number, valid_qst_number

    out = []
    gst = str(vendor.get("expected_gst") or "").strip()
    if gst:
        if not (valid_gst_number(gst) or re.fullmatch(r"\d{9}", normalise_registration(gst))):
            out.append(f"GST/HST number {gst} is not in the format 123456789 RT0001")
        elif not gst_check_digit_ok(gst):
            out.append(f"GST/HST number {gst} fails the CRA check digit: mistyped, or not a real number")
    qst = str(vendor.get("qst_number") or "").strip()
    # The 10-digit identification number alone is fine, as the Business Number alone is (``same_qst_number``, B-1374).
    if qst and not (valid_qst_number(qst) or re.fullmatch(r"\d{10}", normalise_registration(qst))):
        out.append(f"QST number {qst} is not in the format 1234567890 TQ0001")
    return out


def expected_tax_numbers(coding: InvoiceCoding, store: Store, exclude_invoice_id: int | None = None) -> dict[str, str]:
    """{invoice field: what it is compared with} for the tax numbers ``tax_number_findings`` checks, in a few words
    for the note under the field on the review screen (D-65): "Vendor list: 123456789 RT0001", else "Usual for this
    vendor: …" from its approved invoices; and when the invoice's GST/HST number is another account of the same
    business (``VENDOR_TAX_ACCOUNT_DIFFERS``), that it is."""
    key = store.vendor_key_for(coding.vendor_name, getattr(coding, "gst_hst_registration_number", None))
    if not key:
        return {}
    master = store.get_vendor(key)
    history = [h for h in store.vendor_invoices(key, shared=True) if h["id"] != exclude_invoice_id]
    out = {}
    for _severity, _code, field, column, past, _name, norm, _same in _TAX_NUMBERS:
        if master and norm(master.get(column)):
            known, said = [master[column]], "Vendor list"
        else:
            known = sorted({h.get(past) or "" for h in history if h["status"] == "approved"} - {""})
            said = "Usual for this vendor"
        if known:
            out[field] = f"{said}: {', '.join(known)}" + (
                ", another GST/HST account of the same business"
                if _another_account(field, getattr(coding, field, ""), known)
                else ""
            )
    return out


def vendor_findings(
    coding: InvoiceCoding, store: Store, exclude_invoice_id: int | None = None
) -> list[tuple[str, str, str]]:
    """(severity, code, message) for the vendor-level checks on one invoice."""
    key = store.vendor_key_for(
        coding.vendor_name, getattr(coding, "gst_hst_registration_number", None)
    )  # its own of two (B-1021)
    if not key:
        return []
    findings: list[tuple[str, str, str]] = []
    # The vendor's own row (a hold AP put on the name) and the master vendor it is matched to (by name, or by its
    # GST/HST number below): each carries its own controls, so both are checked for a hold.
    own = master = store.find_vendor(coding.vendor_name, getattr(coding, "gst_hst_registration_number", None))
    if master and master.get("in_master") == ADDED_HERE:
        findings.append(
            (ERROR, "VENDOR_ADDED_HERE",
             f"a new vendor, added to the vendor list from the review screen{_by(master)}: set it up in JD Edwards "
             "(and verify it by phone) before it is paid")
        )  # fmt: skip
    elif store.has_vendor_master() and not (master and master.get("in_master")):
        number = norm_tax_number(coding.gst_hst_registration_number)
        real = sum(c.isdigit() for c in number) >= 9  # a Business Number, not "N/A" or "pending"
        by_number = store.master_by_tax_number(number) if real else []
        if by_number:
            master = by_number[0]
            who = (f"{master['display_name']} ({master['erp_id'] or 'no ID'})" if len(by_number) == 1 else
                   f"shared by {len(by_number)} suppliers, each with its own supplier number: "
                   + "; ".join(f"{v['erp_id'] or 'no ID'} {v['display_name']}" for v in by_number)
                   + ": pick the one the invoice is from")  # fmt: skip
            findings.append(
                (INFO, "VENDOR_MATCHED_BY_TAX_NUMBER",
                 f"not found by name in the vendor master, but GST/HST {coding.gst_hst_registration_number} is {who}")
            )  # fmt: skip
        else:
            findings.append(_not_in_master(store, coding))
    in_master = bool(master and master.get("in_master") == IN_ERP)
    live = _jde_live_findings(coding, store, exclude_invoice_id)
    # JD Edwards' own answer says more (the voucher, paid or not) than the register the sync filled: said instead
    # of it (B-1217)
    jde_said = any(code in ("DUPLICATE_IN_ERP", "DUPLICATE_OTHER_COMPANY") for _, code, _ in live)
    if not jde_said:
        findings += [said for _posted, said in in_erp_findings(store, coding.vendor_name, coding.invoice_number,
                                                               coding.grand_total, coding.company)]  # fmt: skip
    findings += live
    for other in store.duplicates_elsewhere(
        coding.vendor_name, coding.invoice_number, coding.grand_total, exclude_invoice_id, key=key
    )[:3]:
        findings.append(
            (WARNING, "DUPLICATE_OTHER_VENDOR",
             f"invoice #{other['id']} from {other['vendor_name']} has the same number and total: the same bill "
             "under two vendor names?")
        )  # fmt: skip
    renamed = _same_number(store, own, key)
    findings += _hold_findings(own, master, *renamed)

    # the rows kept for every check, read-only: not a copy of each of a big vendor's 23,000 (D-174); a supplier
    # JD Edwards renamed is checked against its invoices under the names it had too (D-239)
    history = [h for k in (key, *(v["vendor_key"] for v in renamed)) for h in store.vendor_invoices(k, shared=True)
               if h["id"] != exclude_invoice_id]  # fmt: skip
    if renamed:
        history.sort(key=lambda h: -h["id"])  # the newest first, as one vendor's are
    findings += _credit_note_findings(coding, store, history)
    # No invoice under this name approved yet (its first, or the others still wait): a person confirms it is a known
    # supplier, even when the GST/HST number printed is a touchless supplier's. The ERP's vendor master vouches for
    # a vendor in it.
    approved = any(h["status"] in ("approved", "pending_approval") for h in history)
    if not in_master and not approved and store.has_other_vendors(key):
        findings.append((INFO, "VENDOR_NEW", "first invoice from this vendor: confirm it is a known supplier"
                         if not history else "no invoice from this vendor approved yet: confirm it is a known "
                         "supplier"))  # fmt: skip
    findings += tax_number_findings(coding, master, history)
    findings += _jde_bank_findings(coding, master or own)
    if not history:
        return findings

    # The bank details printed for payment, compared with the ones on this vendor's approved invoices.
    account = coding.remit_bank_account
    # each account once (a vendor's approved invoices carry the same few), not read for each of its invoices (D-174)
    approved_accounts = dict.fromkeys(h["bank_account"] for h in history if h["status"] == "approved")
    known_accounts = [k for k in approved_accounts if bank_digits(k)[0]]
    if bank_digits(account)[0] and known_accounts and not any(same_bank_account(account, k) for k in known_accounts):
        usual = sorted({mask_account(k) for k in known_accounts})
        shown = mask_account(account)
        if shown in usual:  # the same account number at another bank or branch
            shown = f"{shown}, at a different bank or branch number"
        findings.append(  # an error: approved only with a reason, how the change was confirmed (D-141)
            (ERROR, "VENDOR_BANK_CHANGED",
             f"the bank details printed for payment ({shown}) differ from the ones on this vendor's "
             f"approved invoices ({', '.join(usual)}): confirm by phone, on a number from your vendor file, not from "
             "the invoice, before paying or changing the vendor's banking")
        )  # fmt: skip

    total, currency = coding.grand_total, (coding.currency or "CAD").upper()  # no currency printed: CAD
    same_currency = [
        h for h in history if (h["currency"] or "CAD").upper() == currency and h["grand_total"] is not None
    ]
    approved_totals = [h["grand_total"] for h in same_currency if h["status"] == "approved" and h["grand_total"] > 0]
    if total > 0 and len(approved_totals) >= UNUSUAL_MIN_HISTORY:
        median = statistics.median(approved_totals)
        if total > UNUSUAL_FACTOR * median and total - median >= UNUSUAL_MIN_GAP:
            findings.append(
                (
                    WARNING,
                    "AMOUNT_UNUSUAL",
                    f"total {total:,.2f} is {total / median:.1f}x this vendor's usual {median:,.2f} "
                    f"(median of {len(approved_totals)} approved invoices)",
                )
            )

    this_date, this_number = _date(coding.invoice_date), norm_invoice_number(coding.invoice_number)
    for h in same_currency:
        if h["status"] in ("rejected", "failed") or abs(total) < 0.01 or abs(h["grand_total"] - total) > 0.005:
            continue
        if norm_invoice_number(h["invoice_number"]) == this_number:
            continue  # same number: the duplicate-invoice check already reports it
        other = _date(h["invoice_date"])
        if this_date and other and abs((this_date - other).days) <= DUPLICATE_WINDOW_DAYS:
            findings.append(
                (
                    WARNING,
                    "POSSIBLE_DUPLICATE_AMOUNT",
                    f"same total as invoice #{h['id']} ({h['invoice_number']}, {h['invoice_date']}) from this "
                    "vendor: check it is not billed twice under a new number",
                )
            )
            break
    return findings


# --- Vendor master import ------------------------------------------------------------------------------

# "Tax ID" in JD Edwards' address book (B-1029; not "TAX" alone: another system's tax code), read as the GST/HST
# number: free text, which may be a person's own number (``vendor_info.kept_tax_id``)
TAX_ID = ("taxid", "taxidnumber", *jde_names("F0101", "AB", "TAX")[1:])
# The titles of a GST/HST column that may hold a person's own number: nine digits alone with no person/corporation code
# are kept as none under them (D-346); a title that names a business's number keeps them
MAYBE_A_PERSONS = (*TAX_ID, "taxnumber")
# JD Edwards' address book search type (UDC 01/ST), and the one of an employee: a person AP Coder never takes as a
# supplier (D-349)
SEARCH_TYPE = ("searchtype", "schtyp", *jde_names("F0101", "AB", "AT1"))
EMPLOYEES = ("E",)
# JD Edwards' subledger inactive code (F0101's SBLI): I stops the number being used as a G/L subledger; a supplier at I
# is held only when the company uses the code so (``Store.holds_subledger_inactive``)
SUBLEDGER_INACTIVE = ("subledgerinactivecode", "subledgerinactive", *jde_names("F0101", "AB", "SBLI"))
MASTER_ALIASES: dict[str, tuple[str, ...]] = {
    "vendor_name": ("vendorname", "vendor", "name", "supplier", "suppliername", "fournisseur", "legalname",
                    "alphaname",  # "Alpha Name" in JD Edwards' address book; its field (ReportsNow, D-266)
                    "namealpha", *jde_names("F0101", "AB", "ALPH")),
    "erp_id": ("vendorid", "vendornumber", "vendorno", "vendorcode", "supplierid", "suppliernumber", "id",
               "number", "no", "code", "accountnumber", "suppliercode", "numero",  # "No." in Business Central
               "addressnumber", "an8", "suppliernumberan8",  # JD Edwards' supplier number (B-929)
               "addressbooknumber",  # its data dictionary's title, ReportsNow's (B-3067)
               *jde_names("F0101", "AB", "AN8")),
    "gst": ("gsthstnumber", "gstnumber", "hstnumber", "gsthst", "gst", "businessnumber", "bn", "taxnumber",
            "tps", "numerotps", "vatregistrationno", "taxregistrationno", "gstregistrationno",
            "gsthstregistrationno",
            *TAX_ID),
    "qst": ("qstnumber", "qst", "tvq", "numerotvq", "qstregistrationno", "qstregistrationnumber"),
    "pst": ("pstnumber", "pst", "rstnumber", "rst", "tvp", "pstregistrationno", "pstregistrationnumber",
            "provincialtaxnumber"),
    "province": ("province", "prov", "state", "region", "provincestate", *jde_names("F0116", "AL", "ADDS")),
    "terms": ("paymentterms", "terms", "termes", "conditions", "paymenttermscode", "termscode", "paymenttermsap",
              *jde_names("F0401", "A6", "TRAP")),
    "status": ("status", "active", "blocked", "hold", "statut"),
    # JD Edwards' hold payment code (its supplier master's export): read as the sync reads it, kept apart from the
    # status (B-2082). Its "Individual Tax ID" is free text and "Long Address" mostly an address: neither is guessed.
    "hold": ("holdpaymentcode", "holdpayment", "paymentholdcode", "holdcode", *jde_names("F0401", "A6", "HDPY")),
    "search_type": SEARCH_TYPE,
    "subledger_inactive": SUBLEDGER_INACTIVE,
    "default_gl": ("defaultgl", "glaccount", "gl", "glcode", "expenseaccount", "account", "defaultaccount"),
}  # fmt: skip
_GST_HST_NUMBER = re.compile(r"\d{9}rt\d{4}")  # a Canadian GST/HST number, as ``norm_tax_number`` writes it
_HOLD_WORDS = {"hold", "on hold", "on_hold", "blocked", "inactive", "suspended", "closed", "disabled", "i", "h", "b",
               "bloqué", "bloque", "inactif", "suspendu"}  # fmt: skip


def _number_keys(value: Any) -> list[Any]:
    """What a GST/HST number is the same as (``same_tax_number``): itself, and its 9-digit Business Number."""
    number = norm_tax_number(value)
    found = _BUSINESS_NUMBER.fullmatch(number) if number else None
    return ([("gst", number)] if number else []) + ([("bn", found.group(1))] if found else [])


def _account_keys(value: Any) -> list[Any]:
    """What a bank account is the same as (``same_bank_account``: its digits or its numbers, as written and cut at the
    account), and the last 4 digits JD Edwards pays on (``_jde_pays_on``); none without digits."""
    if not bank_digits(value)[0]:
        return []
    cut = "; ".join(cut_bank_details(part) for part in str(value or "").split("; "))
    (digits, runs), (cut_digits, cut_runs) = bank_digits(value), bank_digits(cut)
    shown = mask_account(value)
    return [("d", digits), ("r", runs)] + ([("cd", cut_digits), ("cr", cut_runs)] if cut_digits else []) + (
        [("jde", shown[-4:])] if shown != "(none)" else [])  # fmt: skip


def _ties(held: list[dict[str, Any]], numbers: dict[str, list[tuple[Any, Any]]]) -> dict[Any, set[str]]:
    """{what a GST/HST number or bank account is the same as: the held vendors it could be} (``_number_keys``,
    ``_account_keys``), from their own numbers, their approved invoices' and the account JD Edwards pays them on."""
    out: dict[Any, set[str]] = {}
    for v in held:
        approved = numbers.get(v["vendor_key"]) or []
        keys = [k for n in [v.get("expected_gst"), *(n for n, _ in approved)] for k in _number_keys(n)]
        keys += [k for _, b in approved for k in _account_keys(b) if k[0] != "jde"]
        if last4 := str(v.get("erp_bank") or "").strip()[-4:]:
            keys.append(("jde", last4))
        for k in keys:
            out.setdefault(k, set()).add(v["vendor_key"])
    return out


def held_vendor(store: Store, name: Any, gst: Any = None, bank: Any = None,
                held: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], str] | None:  # fmt: skip
    """The vendor on hold behind an invoice's details, and what ties it: its name ("name"), its GST/HST number given
    the vendor or printed on its approved invoices ("gst"), or the bank account its approved invoices were paid to or
    JD Edwards pays it on ("bank", ``erp_bank``: B-1555). None when no vendor on hold is behind them (B-1549).
    ``held``: the vendors on hold (``Store.held_vendors``), when the caller has them."""
    held = store.held_vendors() if held is None else held
    if not held:
        return None
    key = store.vendor_key_for(name, gst) if name else ""
    found = next((v for v in held if v["vendor_key"] == key), None)
    if found:
        return found, "name"
    real = sum(c.isdigit() for c in norm_tax_number(gst)) >= 9  # a Business Number, not "N/A" or "pending"
    if not real and not bank_digits(bank)[0]:
        return None
    # what each held vendor's approved invoices carried, read in one go (not one read per vendor on hold), and which of
    # them these details could be (``_ties``): only those are compared, in the same order (B-1863)
    numbers = store.approved_numbers([v["vendor_key"] for v in held])
    asked = (tuple(v["vendor_key"] for v in held), numbers)
    ties = store.summary_memo("held_ties", lambda: _ties(held, numbers), topic="", changes="vendors", asked=asked)
    could = set().union(*(ties.get(k, ()) for k in ((_number_keys(gst) if real else []) + _account_keys(bank))))
    for v in held:
        if v["vendor_key"] not in could:
            continue
        approved = numbers.get(v["vendor_key"]) or []
        if real and any(same_tax_number(n, gst) for n in [v.get("expected_gst"), *(n for n, _ in approved)]):
            return v, "gst"
        if bank_digits(bank)[0] and (
            _jde_pays_on(v.get("erp_bank"), bank)
            or any(same_bank_account(bank, b) for _, b in approved if bank_digits(b)[0])
        ):
            return v, "bank"
    return None


# JD Edwards' own hold payment codes, in words (a code a company added is said by its code alone).
_HOLD_MEANS = {"Y": "payments held, new vouchers stopped", "1": "payments held, new vouchers stopped",
               "2": "payments held, new vouchers still allowed"}  # fmt: skip


def hold_said(code: Any) -> str:
    """A JD Edwards hold payment code as a check says it: "hold payment code 2: payments held, new vouchers still
    allowed"."""
    code = str(code or "").strip().upper()
    return f"hold payment code {code}" + (f": {_HOLD_MEANS[code]}" if code in _HOLD_MEANS else "")


def _held_in_jde(held: list[dict[str, Any]]) -> str:
    """Where VENDOR_ON_HOLD says a vendor is held when the hold is JD Edwards' (``vendors.erp_hold``), and which."""
    return f"in JD Edwards ({hold_said(next(v['erp_hold'] for v in held if v.get('erp_hold')))})"


def _same_number(store: Store, own: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    """The vendor master's other vendors of ``own``'s supplier number: the same supplier under a name JD Edwards gave
    it before it renamed it (a second vendor here, D-222), whose invoices and AP's hold are this one's (D-239). Not
    one on hold for the marker its old name had: the name it has now is not marked. No number of zeros (a plain
    list's "code" column read as the ERP ID), and not a vendor of another Business Number: a rename keeps its own
    (B-2517)."""
    from ..core.store.vendor_master import MARKED

    ident = str((own or {}).get("erp_id") or "").strip()
    if not ident.lstrip("0"):
        return []
    gst = (own or {}).get("expected_gst")
    rows = [store.get_vendor(k) for k in store.master_vendors_of(set(), {ident}) if k != key]
    return [
        v
        for v in rows
        if v
        and not (v.get("status") == ON_HOLD and re.fullmatch(MARKED.format(".+"), v.get("notes") or ""))
        and not (gst and v.get("expected_gst") and not same_tax_number(gst, v["expected_gst"])
                 and not other_tax_account(gst, v["expected_gst"]))
    ]  # fmt: skip


def _hold_findings(own: dict[str, Any] | None, master: dict[str, Any] | None,
                   *renamed: dict[str, Any]) -> list[tuple[str, str, str]]:  # fmt: skip
    """VENDOR_ON_HOLD (error): the vendor's own row, the master vendor it is matched to or the vendor its supplier
    number had under an earlier name (``renamed``) is on hold, in the vendor list or by a JD Edwards hold payment
    code that stops vouchers. VENDOR_PAYMENTS_HELD (warning) when JD Edwards holds its payments only (code 2): the
    invoice is coded and keyed, and paid once the hold is lifted there (B-2157)."""
    from ..core.store.vendor_master import stops_vouchers

    rows = [v for v in (own, master, *renamed) if v]
    held = [v for v in rows if v.get("status") == ON_HOLD or stops_vouchers(v.get("erp_hold"))]
    if held:
        notes = list(dict.fromkeys(v["notes"] for v in held if v.get("notes")))
        note = f": {'; '.join(notes)}" if notes else ""
        where = "in the vendor list" if any(v.get("status") == ON_HOLD for v in held) else _held_in_jde(held)
        return [(ERROR, "VENDOR_ON_HOLD", f"this vendor is on hold {where}{note}")]
    code = next((v["erp_hold"] for v in rows if v.get("erp_hold")), "")
    if code:
        return [(WARNING, "VENDOR_PAYMENTS_HELD",
                 f"JD Edwards holds this supplier's payments ({hold_said(code)}): the voucher can be entered, and "
                 "is paid once the hold is lifted in JD Edwards")]  # fmt: skip
    return []


def _not_in_master(store: Store, coding: InvoiceCoding) -> tuple[str, str, str]:
    """VENDOR_NOT_IN_MASTER. In its own words when several suppliers in use go by the name printed, each under a
    supplier number of its own: which they are and, when the past invoice coding is loaded, how many vouchers each had
    (the most used said). The name alone is none of them: the one picked from the list carries its number (B-2161)."""
    several = store.vendors_sharing(coding.vendor_name)
    if not several:
        # The suppliers whose name starts with the name's first long word: words only, never put in the box.
        word = next((w for w in vendor_key(coding.vendor_name or "").split() if sum(c.isalpha() for c in w) >= 5), "")
        like = "; ".join(f"{str(v['erp_id']).strip()} {v['display_name']}" for v in store.suppliers_starting(word))
        named = f". In the list, starting “{word.capitalize()}”: {like}" if like else ""
        return (ERROR, "VENDOR_NOT_IN_MASTER",
                "this vendor is not in the vendor list imported from the ERP: pick it from the list, or add it as a "
                f"new vendor{named}")  # fmt: skip
    used: dict[str, int] = {}
    for row in store.journal_suppliers():
        number = str(row.get("supplier_number") or "").strip().lstrip("0")
        used[number] = used.get(number, 0) + int(row.get("vouchers") or 0)
    counts = [used.get(str(v["erp_id"]).strip().lstrip("0"), 0) for v in several]
    most = max(counts) if counts.count(max(counts)) == 1 else 0
    said = []
    for vendor, count in zip(several, counts, strict=True):
        journal = f" ({count:,} voucher{'' if count == 1 else 's'} posted in JD Edwards" if count else ""
        said.append(f"{str(vendor['erp_id']).strip()} {vendor['display_name']}{journal}"
                    + ((", the most)" if count == most else ")") if count else ""))  # fmt: skip
    return (ERROR, "VENDOR_NOT_IN_MASTER",
            f"{len(several)} suppliers in the vendor list read “{coding.vendor_name}”: pick one from the list, each "
            f"has its own supplier number: {'; '.join(said)}")  # fmt: skip


def held_index(held: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """The vendors on hold (``Store.held_vendors``) by vendor key and by ERP ID (its digits, as an AN8 is compared)."""
    by_id = {str(v.get("erp_id") or "").strip().lstrip("0"): v for v in held if str(v.get("erp_id") or "").strip()}
    return {"key": {v["vendor_key"]: v for v in held}, "id": by_id}


def voucher_hold(store: Store, vendor_key: Any, an8: Any) -> str:
    """Why a voucher for this vendor (the invoice's vendor key, the supplier number it is sent under) is not sent now:
    its vendor is on hold in AP Coder's vendor list, or in JD Edwards as the last supplier sync left it (R3, D-182);
    "" when not. Asked just before each voucher goes, from the vendors on hold indexed once until the vendor list
    changes (not a read of every one per voucher)."""
    index = store.summary_memo("held_index", lambda: held_index(store.held_vendors()), topic="", changes="vendors")
    return hold_reason(index, vendor_key, an8)


def hold_reason(index: dict[str, dict[str, dict[str, Any]]], vendor_key: Any, an8: Any) -> str:
    """``voucher_hold`` from the vendors on hold as ``held_index`` gives them."""
    for vendor in (index["key"].get(str(vendor_key or "")), index["id"].get(str(an8 or "").strip().lstrip("0"))):
        if not vendor:
            continue
        name = vendor.get("display_name") or vendor["vendor_key"]
        if vendor.get("status") == ON_HOLD:
            return f"{name} is on hold in AP Coder's vendor list" + (f" ({vendor['notes']})" if vendor.get("notes")
                                                                      else "")  # fmt: skip
        return (f"{name} is on hold in JD Edwards (hold code {vendor['erp_hold']}, as the supplier list was last "
                "synced or imported)")  # fmt: skip
    return ""


def moved_off_hold(store: Store, read: dict[str, Any], coding: InvoiceCoding) -> list[tuple[str, str, str]]:
    """VENDOR_CHANGED_FROM_HELD (error, approved only by an Approver or an Admin, D-142): the invoice is a held vendor's
    by its vendor as read, or by the GST/HST number or bank account read or on screen, but is coded to another vendor.
    A Clerk could otherwise move a held vendor's invoice onto a vendor not on hold and approve it (B-1549)."""
    held = store.held_vendors()  # read once for both ways of tying it
    if not held:
        return []
    key = store.vendor_key_for(coding.vendor_name, coding.gst_hst_registration_number)
    for details in ((read.get("vendor_name"), read.get("gst_hst_registration_number"), read.get("remit_bank_account")),
                    (None, coding.gst_hst_registration_number, coding.remit_bank_account)):  # fmt: skip
        found = held_vendor(store, *details, held=held)
        if found and found[0]["vendor_key"] != key:
            vendor, tie = found
            name = vendor.get("display_name") or vendor["vendor_key"]
            why = {"name": f"was read as {name}", "gst": f"shows the GST/HST number of {name}",
                   "bank": f"shows the bank account {name} is paid to"}[tie]  # fmt: skip
            return [(ERROR, MOVED_OFF_HOLD, f"this invoice {why}, a vendor on hold, but is coded to "
                     "another vendor: only someone who may lift holds can approve it")]  # fmt: skip
    return []


def entered_finding(posted: dict[str, Any], companies: list[str], company: str, where: str,
                    voucher: str = "") -> tuple[str, str, str]:  # fmt: skip
    """What a bill already entered in the ERP (``posted``: its invoice number, date and total) says of an invoice of
    ``company`` (its coding's; "": none decided): DUPLICATE_IN_ERP, unless it is entered under ``companies`` that are
    all others (JD Edwards' vouchers name theirs; a register file names none), then DUPLICATE_OTHER_COMPANY (D-267).
    ``where``: "the ERP" or "JD Edwards"; ``voucher``: JD Edwards' document, type, date, total and paid, as said."""
    date = f" (dated {posted['invoice_date']})" if posted.get("invoice_date") else ""
    said = voucher or f"{date}, total {posted['total']:,.2f}"
    mine = company_code(company)
    others = sorted({company_code(c) for c in companies if str(c or "").strip()})
    if mine and others and mine not in others:
        return (WARNING, "DUPLICATE_OTHER_COMPANY",
                f"invoice {posted['invoice_number']} from this vendor is already in {where} under company "
                f"{' and '.join(others)}{said}, not {mine}: check it isn't keyed to the wrong company")  # fmt: skip
    return (ERROR, "DUPLICATE_IN_ERP", f"invoice {posted['invoice_number']} from this vendor is already in {where}"
            f"{said}: possible duplicate payment")  # fmt: skip


def in_erp_findings(store: Store, vendor_name: str, invoice_number: str, total: float | None, company: str,
                    an8: str | None = None) -> list[tuple[dict[str, Any], tuple[str, str, str]]]:  # fmt: skip
    """[(the bill, its finding)] of the first two bills the register loaded holds of this invoice (``Store.in_erp``,
    ``entered_finding``): the check's own rule, for ``vendor_findings`` and the list of them (``entered_in_erp``).
    ``an8``: the supplier's number as ``in_erp`` takes it (None: read there)."""
    return [(posted, entered_finding(posted, posted["companies"], company, "the ERP"))
            for posted in store.in_erp(vendor_name, invoice_number, total, an8=an8)[:2]]  # fmt: skip


ENTERED_SHOWN = 200  # the invoices ``entered_in_erp`` lists at most, the newest


def entered_in_erp(store: Store, most: int = ENTERED_SHOWN) -> tuple[list[dict[str, Any]], int]:
    """([each invoice not yet exported that the register loaded already holds, the newest first, at most ``most``],
    how many there are): worked out now, by the check's own rule (``in_erp_findings``), never from the checks stored
    (an invoice read before its bill was loaded has none). Each with its "bills": the register's invoice number,
    date, gross and companies, JD Edwards' documents, and the finding's code (DUPLICATE_IN_ERP, or
    DUPLICATE_OTHER_COMPANY under another company: D-267). An exported invoice is left out: its own voucher back in
    the list is no duplicate (B-2149). JD Edwards' live check (D-104) is not asked: as the list loaded here has it."""
    ids = store.vendor_ids()  # (once, not once an invoice)
    found = []
    for row in store.not_exported():
        if bills := store.in_erp(row["vendor_name"] or "", row["invoice_number"] or "", row["grand_total"],
                                 an8=master_vendor_id(ids, row["vendor_name"])):  # fmt: skip
            found.append((row, bills))
    shown = found[:most]
    docs = {inv["id"]: inv["final_output"] or inv["ai_output"] or {} for inv in store.get_invoices(
        [row["id"] for row, _bills in shown])}  # fmt: skip
    out = []
    for row, _bills in shown:
        an8 = master_vendor_id(ids, row["vendor_name"])
        company = str(docs.get(row["id"], {}).get("company") or "")
        bills = []
        for posted, (_severity, code, _said) in in_erp_findings(store, row["vendor_name"] or "",
                                                                row["invoice_number"] or "", row["grand_total"],
                                                                company, an8=an8):  # fmt: skip
            documents = store.erp_vouchers_of(row["vendor_name"] or "", posted["invoice_number"], posted["total"],
                                              an8=an8)  # fmt: skip
            bills.append({**posted, "code": code, "documents": [v["erp_key"] for v in documents]})
        out.append({**row, "company": company, "bills": bills})
    return out, len(found)


def _jde_live_findings(
    coding: InvoiceCoding, store: Store, exclude_invoice_id: int | None
) -> list[tuple[str, str, str]]:
    """The JD Edwards API's live "already in JD Edwards?" check (D-104, ``erp.jde_sync.live_findings``): nothing while
    its step 1 is off; a problem with it never stops the other checks."""
    from ..erp import jde_ais

    try:
        if not jde_ais.AisSettings.from_json(store.get_setting(jde_ais.SETTING_KEY)).step1:
            return []
        from ..erp import jde_sync

        return jde_sync.live_findings(store, coding, exclude_invoice_id)
    except Exception:  # noqa: BLE001 - the check is a help, never a reason the invoice can't be checked
        return []


def _jde_bank_findings(coding: InvoiceCoding, vendor: dict[str, Any] | None) -> list[tuple[str, str, str]]:
    """VENDOR_BANK_NOT_JDE: the account printed for payment does not end like the one JD Edwards pays this vendor on,
    or is at another transit (``vendors.erp_bank``, "transit …last 4", from the JDE API's supplier sync, D-104)."""
    jde_bank = str((vendor or {}).get("erp_bank") or "").strip()
    printed = coding.remit_bank_account
    if not jde_bank or not bank_digits(printed)[0]:
        return []
    shown = mask_account(printed)
    if shown == "(none)" or (shown[-4:] == jde_bank[-4:] and _same_transit(jde_bank, printed)):
        return []
    branch = bank_branch(printed)
    shown = f"{branch} {shown}" if branch and not _same_transit(jde_bank, printed) else shown
    return [(ERROR, "VENDOR_BANK_NOT_JDE",  # approved only with a reason (D-141)
             f"the bank details printed for payment ({shown}) are not the account JD Edwards pays this vendor on "
             f"({jde_bank}): confirm by phone, on a number from your vendor file, not from the invoice, before paying "
             "or changing the vendor's banking")]  # fmt: skip


def _jde_pays_on(jde_bank: Any, printed: Any) -> bool:
    """Whether ``printed`` is the account JD Edwards pays a vendor on (``erp_bank``, "transit …last 4"): the same last
    4 digits and transit, as VENDOR_BANK_NOT_JDE reads them."""
    jde_bank, shown = str(jde_bank or "").strip(), mask_account(printed)
    return bool(jde_bank) and shown != "(none)" and shown[-4:] == jde_bank[-4:] and _same_transit(jde_bank, printed)


def _same_transit(jde_bank: str, printed: Any) -> bool:
    """Whether the transit and institution JD Edwards pays on ("00012-003 …4567": before the "…") are the ones printed
    (each number, leading zeros aside, among the printed ones, or all the digits as one run); True when either side
    gives none."""
    theirs = re.findall(r"\d+", jde_bank.split("…", 1)[0])
    ours = re.findall(r"\d+", bank_branch(printed))
    if not theirs or not ours:
        return True
    norm = {n.lstrip("0") or "0" for n in ours}
    joined = "".join(ours).lstrip("0")
    return all((n.lstrip("0") or "0") in norm for n in theirs) or "".join(theirs).lstrip("0") == joined


def _province_or_blank(value: str) -> str:
    """A province code from the vendor master's column ("British Columbia", "BC", "Qc"), "" when it is not one."""
    from ..core.schema import province_code

    try:
        return province_code(value) if value else ""
    except ValueError:
        return ""


def _norm_header(value: Any) -> str:
    return header_key(value)  # accents folded first: "Reçu", "Numéro" (B-657)


def master_columns(headers: list[str]) -> dict[str, str]:
    return match_columns(headers, MASTER_ALIASES)


def _is_column_of(header: Any, field: str) -> bool:
    """Whether a column with this header is one of ``field``'s as the guess knows them (MASTER_ALIASES): a "Hold"
    column, yes or no, is a status, not JD Edwards' hold payment code."""
    return _norm_header(header) in {_norm_header(name) for name in MASTER_ALIASES[field]}


def _cell(rec: dict[str, Any], columns: dict[str, str], target: str) -> str:
    """A record's value of ``target`` under ``columns`` as text, "" for none (also a sheet's NaN)."""
    value = rec.get(columns[target]) if target in columns else None
    text = "" if value is None else str(value).strip()
    return "" if text.lower() in ("nan", "none") else text


def dropped_digits(numbers: Iterable[Any]) -> str:
    """The digits of each tax number a load dropped as a person's (``vendor_info.kept_tax_id``), with spaces between
    them: the same number kept by an earlier build is cleared (``Store.import_vendor_master``, D-346)."""
    return " ".join(digits for number in numbers if (digits := re.sub(r"\D", "", str(number or ""))))


def never_taken(never: Iterable[str] = NEVER_TAKEN) -> set[str]:
    """The search types a supplier row is never taken of: the employees' and ``never``, upper case."""
    return {*EMPLOYEES, *(str(code).strip().upper() for code in never)}


def left_out_types(records: list[dict[str, Any]], columns: dict[str, str],
                   never: Iterable[str] = NEVER_TAKEN) -> dict[str, int]:  # fmt: skip
    """{search type: how many rows with a vendor name ``master_rows`` leaves out of it} (``never_taken``: D-349)."""
    left = never_taken(never)
    kinds = (_cell(rec, columns, "search_type").upper() for rec in records if _cell(rec, columns, "vendor_name"))
    return dict(Counter(kind for kind in kinds if kind in left))


def master_rows(records: list[dict[str, Any]], columns: dict[str, str],
                never: Iterable[str] = NEVER_TAKEN) -> list[dict[str, Any]]:  # fmt: skip
    """Vendor master rows from a spreadsheet, using ``master_columns`` output (a vendor name is required; an
    employee's row, JD Edwards' search type E, is never taken, nor one of a search type of ``never``: D-349).
    ``hold``: JD Edwards' hold payment code as written (None: no such column), also when its column was picked as the
    status. A GST/HST column picked by hand (one the guess does not know: JD Edwards' free-text tax ID) gives only the
    values shaped like a Canadian GST/HST number (B-2082); none keeps a person's own number, by the file's
    person/corporation code, and one titled as JD Edwards' Tax ID (or "Tax Number") no nine digits alone with no code
    (``vendor_info.kept_tax_id``, D-346, B-3195). ``search_type`` and
    ``inactive`` (JD Edwards' subledger inactive code I): what may hold a supplier JD Edwards has as inactive (D-352),
    each None when the file has no such column, which then says nothing of it (B-3098)."""
    from .vendor_info import IN_MASTER, kept_tax_id

    if "hold" not in columns and "status" in columns and _is_column_of(columns["status"], "hold"):
        columns = {**{k: v for k, v in columns.items() if k != "status"}, "hold": columns["status"]}
    free_text_gst = "gst" in columns and not _is_column_of(columns["gst"], "gst")
    # (any title: a person's code drops the number; one that may be a person's, nine digits alone too, B-3195)
    tax_id = "gst" in columns and _norm_header(columns["gst"]) in {_norm_header(name) for name in MAYBE_A_PERSONS}
    if "gst" in columns and records:
        code = "person_or_corporation"
        columns = {**columns, **match_columns(list(records[0]), {code: IN_MASTER[code]})}
    rows, left = [], never_taken(never)
    for rec in records:

        def get(target: str, rec: dict[str, Any] = rec) -> str:
            return _cell(rec, columns, target)

        name = get("vendor_name")
        if not name or get("search_type").upper() in left:
            continue
        status = get("status").lower()
        header = _norm_header(columns.get("status"))
        if header in ("active", "enabled"):  # an "Active" yes/no column: "No" means on hold
            on_hold = status in ("no", "n", "false", "0", "inactive", "disabled")
        elif header in ("blocked", "hold", "onhold", "inactive", "suspended"):  # "Blocked: Yes / All / Payment"
            on_hold = status in ("yes", "y", "true", "1", "x", "all", "payment", "payments", "blocked", "oui")
        else:  # a status column with words or codes
            on_hold = status in _HOLD_WORDS
        gst = get("gst")
        if free_text_gst and not _GST_HST_NUMBER.fullmatch(norm_tax_number(gst)):
            gst = ""
        written, code = gst, get("person_or_corporation")
        if tax_id or code:
            gst = kept_tax_id(gst, code)
        row = {"vendor_name": name, "gst": gst, "status": ON_HOLD if on_hold else ACTIVE,
               "status_given": bool(status), "qst": get("qst"), "pst": get("pst"),
               "province": _province_or_blank(get("province")),
               "dropped": dropped_digits([written] if written and not gst else [])}  # fmt: skip
        for field in ("erp_id", "terms", "default_gl", "hold"):  # None: not in this file, the vendor keeps its value
            row[field] = get(field) if field in columns else None
        row["search_type"] = get("search_type").upper() if "search_type" in columns else None
        row["inactive"] = get("subledger_inactive").upper() == "I" if "subledger_inactive" in columns else None
        rows.append(row)
    return rows
