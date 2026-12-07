# ruff: noqa: E501
"""Capture inside AP Coder's workflow: read every invoice, route touchless invoices, learn on approval.

* ``capture_invoice``: run every reader on a processed invoice (rule reader, the supplier's learned
  template, Document Intelligence, the AI's answer located on the page) and the checks.
* ``autonomy_decision``: approve without a person only when touchless processing is on (one switch for the
  company), the supplier has earned it (one bar for every supplier, reached by itself), nothing on the invoice
  always needs a person (``touchless_gates``: bank account changed, possible duplicate, unusual amount, over the
  touchless or approval limit, credit note, vendor not in the master, not read by every reader), every printed
  header field is verified and every check passes; a deterministic sample still goes to a person (audit).
* ``learn_from_approval``: what AP approved trains the supplier's template and counts towards its
  accuracy; a correction on an autonomous supplier suspends it at once. ``taught_message`` says what was learned.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
from pathlib import Path
from typing import Any

from ..ai.extraction import TEXT_EXTENSIONS
from ..core.keys import company_code
from ..core.memory import AUTONOMOUS_REVIEWER  # noqa: F401  (its name here too)
from ..core.schema import as_read
from ..core.ui import FIELD_WORDS
from . import analyze, build_layout, line_memory
from .bridge import ai_values, vendor_record
from .confidence import apply_supplier_record
from .supplier import (
    AUTONOMOUS,
    READY,
    SUPERVISED,
    autonomy_status,
    clean_invoices_to_go,
    confirmed_values,
    judged_stats,
    learn,
    others_coded,
    outcome_rows,
    should_auto_approve,
    touchless_gates,
)
from .types import Box, CaptureResult

log = logging.getLogger(__name__)


def supplier_for(store: Any, output: dict[str, Any] | None) -> tuple[str, dict[str, Any] | None]:
    if store is None or not output:
        return "", None
    name = output.get("vendor_name") or ""
    key = store.supplier_key_for(name, output.get("gst_hst_registration_number"))
    return key, (store.get_supplier_profile(key) if key else None)


VENDOR_ALIAS = "vendor alias"  # a vendor name's source: the name AP corrected the one read to before (D-119)


def printed_vendor_name(capture: CaptureResult | dict[str, Any] | None) -> str:
    """The vendor name as the readers read it off the page: before the vendor master's spelling or a name AP
    corrected it to replaced it ("" when no reader read one)."""
    if isinstance(capture, dict):
        capture = CaptureResult.from_dict(capture)
    fr = capture.fields.get("vendor_name") if capture is not None else None
    if fr is None or fr.value in (None, ""):
        return ""
    for reader, raw in fr.sources.items():
        if not reader.startswith("other:") and reader not in NOT_READERS and str(raw or "").strip():
            return str(raw).strip()
    return str(fr.value)


ALIAS_VOUCHED = 2  # approvals under the corrected name, after the correction, before it is vouched for (verified)
BY_TRADE_NAME = "VENDOR_BY_TRADE_NAME"  # a capture check: the supplier proposed by a trade name alone (B-3697)


def apply_vendor_alias(store: Any, capture: CaptureResult | None) -> str:
    """A vendor name read as AP corrected it on an earlier invoice (``Store.vendor_alias``): the name AP gave, with
    the one printed in the reasons. At most likely until AP has approved it so (a name corrected once may be a slip);
    verified once AP has approved it under that name ``ALIAS_VOUCHED`` times since the correction. A name unlike
    the vendor's (a trade name, remembered on its GST/HST number) is never more than likely, and a capture check
    (``BY_TRADE_NAME``) for a person when the page prints no GST/HST number of the vendor's business to confirm it.
    In place; returns the name given ("" when none)."""
    from ..core.keys import other_tax_account, same_tax_number
    from ..core.store.vendors import alike_names
    from .types import LIKELY, VERIFIED

    fr = capture.fields.get("vendor_name") if capture is not None else None
    if store is None or fr is None or fr.value in (None, "") or not hasattr(store, "vendor_alias"):
        return ""
    gst = capture.fields.get("gst_hst_registration_number")
    try:
        alias = store.vendor_alias(str(fr.value), gst.value if gst is not None else None)
    except Exception as exc:  # an older store: the name as read stands
        log.warning("vendor alias not looked up (%s)", exc)
        return ""
    if not alias:
        return ""
    name, printed = alias["vendor_name"], str(fr.value)
    fr.sources = {VENDOR_ALIAS: name, **fr.sources}
    fr.reasons = [*fr.reasons, f"the name AP corrected it to on an earlier invoice (printed: {printed})"]
    fr.value = name
    confirmed, alike = int(alias.get("confirmed") or 0), alike_names(printed, name)
    if (confirmed < 2 or not alike) and fr.status == VERIFIED:
        fr.status, fr.confidence = LIKELY, min(fr.confidence, 0.97)
    elif confirmed >= 1 + ALIAS_VOUCHED and alike and fr.status == LIKELY:
        # Read exactly so again, and AP approved it under that name twice since correcting it: vouched for, as the
        # page itself never can (it prints the misread). Else the vendor could never skip review (B-1437).
        fr.status, fr.confidence = VERIFIED, max(fr.confidence, 0.99)
        fr.reasons = [*fr.reasons, f"AP approved it under this name {confirmed} times"]
    number = gst.value if gst is not None else None
    if not alike and not any(same_tax_number(number, n) or other_tax_account(number, n)
                             for n in (alias.get("gst_number"), _listed_number(store, name, number))):  # fmt: skip
        said = (f"{printed} is the trade name AP corrected to {name} on an earlier invoice, and this invoice prints no "
                f"GST/HST number of {name}'s to confirm it: check {name} is the supplier to pay, else pick the right "
                "one")  # fmt: skip
        capture.checks.append({"code": BY_TRADE_NAME, "ok": True, "fields": ["vendor_name"], "severity": "warning",
                               "detail": said})  # fmt: skip
    return name


def _listed_number(store: Any, name: str, number: Any) -> str:
    """The GST/HST number the vendor list has for the vendor ``name`` ("" when none, or not looked up)."""
    try:
        return str((store.find_vendor(name, number) or {}).get("expected_gst") or "")
    except Exception as exc:  # an older store: none
        log.warning("vendor's GST/HST number not looked up (%s)", exc)
        return ""


VENDOR_BY_NUMBER = "supplier list (GST/HST number)"  # a vendor name's source: the supplier its GST/HST number is


def our_name_keys(store: Any) -> frozenset[str]:
    """The company's own names (``Store.our_names``, and JD Edwards' companies: ``companies.own_names``, D-267) as
    vendor keys: the customer's, never the supplier's."""
    from ..coding.companies import own_names
    from ..core.memory import vendor_key

    names = own_names(store) if store is not None and hasattr(store, "our_names") else []
    return frozenset(k for k in (vendor_key(n) for n in names) if k)


PICKED_BY_ADDRESS = "VENDOR_PICKED_BY_ADDRESS"  # a capture check: the supplier of several picked by its address
_POSTAL_CODE = re.compile(r"\b([ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z]) ?(\d[ABCEGHJ-NPRSTV-Z]\d)\b")
_DOMAIN = re.compile(r"(?:@|\bwww\.)((?:[a-z0-9-]+\.)+[a-z]{2,})\b")
# Mailboxes anyone can have: a domain of theirs says nothing of which supplier it is.
PUBLIC_MAIL = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "hotmail.ca", "live.com", "live.ca", "msn.com",
    "yahoo.com", "yahoo.ca", "icloud.com", "me.com", "aol.com", "protonmail.com", "proton.me", "shaw.ca",
    "telus.net", "rogers.com", "bell.net", "sympatico.ca", "videotron.ca", "cogeco.ca", "eastlink.ca", "sasktel.net",
    "mts.net", "xplornet.com", "gmx.com",
})  # fmt: skip


def _postal_codes(text: str) -> set[str]:
    return {a + b for a, b in _POSTAL_CODE.findall(text.upper())}


def _domains(text: str) -> set[str]:
    return set(_DOMAIN.findall(text.lower())) - PUBLIC_MAIL


def picked_by_address(store: Any, several: list[dict[str, Any]], text: str) -> tuple[dict[str, Any] | None, str]:
    """(the one of ``several`` suppliers sharing a GST/HST number that the page's text says, what said it): a
    Canadian postal code printed outside the bill-to and ship-to blocks (``offline_coder.customer_block``) that the
    vendor information list (``Store.vendor_info``, by supplier number) gives one of them, else an e-mail or web
    domain printed that is one of theirs' e-mail domain (never a public mailbox's, ``PUBLIC_MAIL``). (None, "") when
    none or more than one is left."""
    from ..ai.offline_coder import customer_block

    rest = customer_block(text)[1]
    postal, domains = _postal_codes(rest), _domains(rest)
    info = {str(v["erp_id"]).strip(): store.vendor_info(v["erp_id"]) or {} for v in several}
    left, said = several, ""
    by_postal = [v for v in left if _postal_codes(info[str(v["erp_id"]).strip()].get("postal_code") or "") & postal]
    if by_postal:
        code = sorted(_postal_codes(info[str(by_postal[0]["erp_id"]).strip()]["postal_code"]) & postal)[0]
        left, said = by_postal, f"the postal code {code[:3]} {code[3:]} printed"
    if len(left) > 1:
        by_domain = [v for v in left if _domains(info[str(v["erp_id"]).strip()].get("email") or "") & domains]
        if by_domain:
            mail = sorted(_domains(info[str(by_domain[0]["erp_id"]).strip()]["email"]) & domains)[0]
            left, said = by_domain, f"the domain {mail} printed"
    return (left[0], said) if len(left) == 1 and said else (None, "")


def apply_supplier_by_number(store: Any, capture: CaptureResult | None, text: str = "") -> str:
    """The supplier the GST/HST number printed is: ONE supplier in use of the vendor master has it, or, none having
    it, another account of its business (``Store.suppliers_of_tax_number``, D-219), not read only in the bill-to
    block. A name read that another supplier goes by is "check", both named; with the number read sure enough (not
    "check"), a name read that no supplier goes by, the company's own (``Store.our_names``) or none becomes that
    supplier's, "likely" (B-2643); so does a name whose words start with one of the company's own, no supplier's
    in the list. A number several suppliers in use share: the one the page's ``text`` says by its address
    (``picked_by_address``), with its supplier number and a capture check (``PICKED_BY_ADDRESS``) for a person to
    confirm. The company's own name with no supplier to put in its place is taken off, for a person to fill
    (B-2642). In place; returns the name given ("" when none)."""
    from ..core.memory import vendor_key
    from ..core.store.vendor_master import with_number
    from .confidence import BILL_TO_REASON
    from .types import CHECK, LIKELY, MISSING, FieldResult

    if store is None or capture is None or not hasattr(store, "suppliers_of_tax_number"):
        return ""
    fr = capture.fields.get("vendor_name")
    read = str(fr.value or "").strip() if fr is not None else ""
    key, ours = vendor_key(read), our_name_keys(store)
    own = bool(read) and key in ours
    gst = capture.fields.get("gst_hst_registration_number")
    number = gst.value if gst is not None and gst.value and BILL_TO_REASON not in gst.reasons else None
    try:
        several = store.suppliers_of_tax_number(number) if number else []
        one = several[0] if len(several) == 1 else None
        found = store.find_vendor(read, number) if read and not own else None
    except Exception as exc:  # an older store: the name as read stands
        log.warning("supplier not looked up by its GST/HST number (%s)", exc)
        return ""
    if read and found is None and any(key.startswith(f"{k} ") for k in ours):
        own = True  # the company's own name with more words ("... (Canada) Inc."), no supplier's in the list
    if one is not None and found is None and gst.status in (CHECK, MISSING):
        one = None  # a number in doubt names no supplier
    picked = ""
    if len(several) > 1 and found is None and gst.status not in (CHECK, MISSING) and text:
        try:
            one, picked = picked_by_address(store, several, text)
        except Exception as exc:  # an older store: none picked, as before
            log.warning("supplier not picked by its address (%s)", exc)
    if fr is not None and own and one is None:
        fr.reasons = [*fr.reasons, f"{read} is your company's own name (Settings → Review): the customer, not the "
                      "supplier"]  # fmt: skip
        fr.value, fr.status, fr.confidence, fr.boxes = None, MISSING, 0.0, []
        return ""
    if one is None or (found is not None and found["vendor_key"] == one["vendor_key"]):
        return ""  # no supplier by the number, or the name read is its own
    name = with_number(one) if picked or store.vendors_sharing(one["display_name"]) else str(one["display_name"])
    if found is not None and fr is not None:
        fr.status, fr.confidence = CHECK, min(fr.confidence, 0.6)
        fr.reasons = [*fr.reasons, f"GST/HST number {gst.value} is {name}'s in the supplier list, not "
                      f"{found['display_name']}'s: check who sent the invoice"]  # fmt: skip
        return ""
    if fr is None:
        fr = capture.fields["vendor_name"] = FieldResult("vendor_name", None, 0.0, MISSING)
    printed = f" (printed: {read})" if read else ""
    fr.sources = {VENDOR_BY_NUMBER: name, **fr.sources}
    if picked:
        said = (f"GST/HST number {gst.value} is shared by {len(several)} suppliers in the supplier list; {picked} is "
                f"in the vendor information list for supplier {str(one['erp_id']).strip()} ({one['display_name']}) "
                "only: check it is the one to pay")  # fmt: skip
        fr.reasons = [*fr.reasons, f"{said}{printed}"]
        capture.checks.append({"code": PICKED_BY_ADDRESS, "ok": True, "fields": ["vendor_name"], "severity": "warning",
                               "detail": said})  # fmt: skip
    else:
        fr.reasons = [*fr.reasons, f"GST/HST number {gst.value} is this supplier's in the supplier list{printed}"]
    fr.value, fr.status, fr.confidence = name, LIKELY, 0.9
    if own or not read:
        fr.boxes = list(gst.boxes)  # where the page says who it is: the number
    return name


AP_LESSON = "AP's lesson"  # a field's source: what AP set on this vendor's last invoices (D-121)
# Fields whose value a vendor keeps from one invoice to the next: what AP set on its last invoices is proposed on the next
# one that does not print it. Not its tax numbers: one AP types in is no number printed on the invoice, which an input
# tax credit needs.
STEADY_FIELDS = ("payment_terms", "currency")
VOUCHED = 2  # approvals that kept a lesson's value as proposed before it is vouched for (verified), as D-119's names


def apply_header_lessons(store: Any, capture: CaptureResult | None) -> list[str]:
    """What AP taught about this vendor's header fields, applied without the chat model (D-121). A lesson applies once
    AP has corrected the field to the same value twice (or once, with a reason: ``lessons.reaches_ai``, D-72) and has
    not kept another value since (AP's latest decision, D-118):

    * the reader reads exactly what AP keeps correcting (a customer account number taken for the PO number, cleared
      each time; a currency read "CAD" that AP sets to "USD"): AP's value, or the field cleared;
    * a steady field (``STEADY_FIELDS``) the invoice does not print: AP's value.

    A value the invoice prints otherwise stands. A value set is *likely* until AP approved it so ``VOUCHED`` times, then
    *verified*. In place; returns the fields changed. Never raises."""
    from ..ai.lessons import CREDIT_NOTE, INVOICE, reaches_ai, vendor_of
    from ..core.memory import vendor_key
    from .supplier import compare_key
    from .types import FIELDS, LIKELY, MISSING, VERIFIED, FieldResult

    name = capture.fields.get("vendor_name") if capture is not None else None
    if store is None or name is None or not vendor_key(str(name.value or "")) or not hasattr(store, "lessons_for"):
        return []
    try:
        kind = CREDIT_NOTE if capture.credit_note else INVOICE
        gst = capture.fields.get("gst_hst_registration_number")
        key = vendor_of(store, str(name.value), gst.value if gst is not None else None)  # its own (B-1514)
        lessons = [r for r in store.lessons_for(key, kind)
                   if r.get("field") in FIELDS and r.get("field") != "vendor_name" and reaches_ai(r)]  # fmt: skip
        history = store.lesson_history([r["situation"] for r in lessons]) if lessons else {}
    except Exception as exc:  # the readers' values stand
        log.warning("lessons not looked up (%s)", exc)
        return []
    done = []
    for lesson in lessons:
        field, value = lesson["field"], lesson["value"]
        latest = (history.get(lesson["situation"]) or [None])[-1]
        if latest and not latest["corrected"] and compare_key(field, latest["value"]) != compare_key(field, value):
            continue  # AP kept another value since: the lesson no longer holds
        current = capture.fields.get(field)
        shown = current.value if current is not None and current.status != MISSING else None
        if compare_key(field, shown) == compare_key(field, value):
            continue
        misread = shown not in (None, "") and compare_key(field, shown) == compare_key(field, lesson.get("proposed"))
        if not misread and (shown not in (None, "") or field not in STEADY_FIELDS):
            continue  # the invoice prints another value (the page wins), or a field AP only fills in when printed
        was = f" (read “{shown}”)" if misread else ""
        if value in (None, ""):
            why = f"left blank, as AP did on this vendor's last invoices{was}"
            capture.fields[field] = FieldResult(field, None, 0.0, MISSING, sources={AP_LESSON: ""}, reasons=[why])
        else:
            vouched = int(lesson.get("confirmed") or 0) >= VOUCHED
            capture.fields[field] = FieldResult(
                field, value, 0.99 if vouched else 0.9, VERIFIED if vouched else LIKELY, sources={AP_LESSON: value},
                reasons=[f"as AP set it on this vendor's last invoices{was}"],
            )  # fmt: skip
        done.append(field)
    return done


def supplier_key_of(store: Any, capture: CaptureResult | None) -> str:
    """The supplier ``capture`` reads as (its vendor name and GST/HST number, ``Store.supplier_key_for``); "" when
    it names none."""
    fr = capture.fields.get("vendor_name") if capture is not None else None
    if store is None or fr is None or fr.value in (None, ""):
        return ""
    gst = capture.fields.get("gst_hst_registration_number")
    return store.supplier_key_for(str(fr.value), gst.value if gst is not None and gst.value else None)


def apply_line_memory(store: Any, capture: CaptureResult | None) -> int:
    """The lines of ``capture`` read as lines AP approved on an earlier invoice of the supplier, shown as AP named
    them (``line_memory.apply``, D-120). In place; returns how many were renamed. Never raises."""
    if capture is None or not capture.line_items or not hasattr(store, "line_texts"):
        return 0
    try:
        return line_memory.apply(capture.line_items, store.line_texts(supplier_key_of(store, capture)))
    except Exception as exc:  # the lines as read stand
        log.warning("line descriptions not looked up (%s)", exc)
        return 0


def remember_lines(store: Any, key: str, invoice_id: int, capture: dict[str, Any] | None, proposed: dict[str, Any],
                   final: dict[str, Any], *, bulk: bool = False) -> int:  # fmt: skip
    """What an approval says about the supplier's lines (D-120): each line AP approved, with the text it was read as
    (the capture's line it was proposed from), for ``apply_line_memory`` on the next invoice. ``bulk``: nobody opened
    it, so only the lines AP changed (on a reopened invoice) say anything. Returns how many were corrected."""
    from ..coding.remark import unsplit
    from ..core.memory import pair_lines

    read_lines = list((capture or {}).get("line_items") or [])
    pairs = []
    for before, after in pair_lines(proposed.get("line_items") or [], final.get("line_items") or []):
        if not before or not after.get("description"):
            continue  # a line AP added: nothing was read for it
        printed = line_memory.as_read(read_lines, before.get("description") or "", before.get("amount"))
        if bulk and line_memory.same_text(before.get("description"), after.get("description")):
            continue
        # (a part of a line AP split: its description without the split's share, which is no new name, B-2519)
        pairs.append((printed, str(before.get("description") or ""), unsplit(after)))
    return store.remember_line_texts(key, line_memory.observations(pairs), invoice_id=invoice_id)


def local_evidence(store: Any) -> dict[str, tuple[int, int]] | None:
    """{evidence: (cases, right)}: how often each evidence pattern was right on the invoices AP approved here
    (``store.evidence_counts``), for the local calibration of confidence. None without a store, or with a store
    that does not count them."""
    counts = getattr(store, "evidence_counts", None) if store is not None else None
    if counts is None:
        return None
    try:
        return dict(counts() or {})
    except Exception as exc:  # the benchmark's calibration stands alone
        log.warning("local calibration not used (%s)", exc)
        return None


def supplier_record(store: Any, key: str) -> dict[str, tuple[int, int]] | None:
    """{field: (cases, right)}: how often each header field of this supplier was read right on its invoices AP
    reviewed (``SupplierStats`` over the autonomy policy's window), for ``confidence.apply_supplier_record`` (D-89).
    None without a store or a supplier."""
    if store is None or not key:
        return None
    try:
        stats = store.supplier_stats(key, store.autonomy_policy().window)
    except Exception as exc:  # the readers' own confidence stands
        log.warning("supplier record not used (%s)", exc)
        return None
    return {name: (f.n, f.correct) for name, f in stats.fields.items()}


def capture_invoice(path: str | Path, output: dict[str, Any] | None, *, store: Any = None,
                    di_raw: dict[str, Any] | None = None,
                    page_text: list[str] | None = None) -> tuple[CaptureResult | None, str, dict[str, Any] | None]:  # fmt: skip
    """(capture, supplier key, supplier profile). None for text files or when the file cannot be read.
    ``page_text``: the page reader's transcription of each page, when it has read them."""
    path = Path(path)
    if path.suffix.lower() in TEXT_EXTENSIONS or not path.exists():
        return None, "", None
    key, profile = supplier_for(store, output)
    template = (profile or {}).get("template") or None
    vendor = vendor_record(store, (output or {}).get("vendor_name"), (output or {}).get("gst_hst_registration_number"))
    try:
        # Processed the day it arrives: that date also settles a 03/04/2026 the page leaves open.
        capture = analyze(path, di_raw=di_raw, ai_values=ai_values(output), template=template, vendor=vendor,
                          today=dt.date.today(), page_text=page_text, local_evidence=local_evidence(store))  # fmt: skip
        if template:
            apply_supplier_record(capture.fields, supplier_record(store, key))
        apply_vendor_alias(store, capture)
        apply_header_lessons(store, capture)
    except Exception as exc:  # capture is an extra check: never lose an invoice over it
        log.warning("%s: capture failed (%s)", path.name, exc)
        return None, key, profile
    return capture, key, profile


def audit_pick(path: str | Path, rate: float) -> bool:
    """Whether a person audits this autonomous invoice (deterministic on the file's content)."""
    if rate <= 0:
        return False
    if rate >= 1:
        return True
    try:
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        digest = hashlib.sha256(str(path).encode()).hexdigest()
    return int(digest[:15], 16) / float(16**15) < rate


WAITING_FOR_PAGE_READER = "waiting for OvisOCR2 to read it"
TOUCHLESS_OFF = "touchless processing is off: every invoice is reviewed"


def _amounts(capture: CaptureResult | None, output: dict[str, Any] | None) -> dict[str, Any]:
    """{"grand_total", "currency"} of the invoice: the coding's (what an approval posts), else what capture read
    (the same values on any invoice that can go touchless: every printed field verified against the coding)."""
    coding = {k: (output or {}).get(k) for k in ("grand_total", "currency")}
    fields = capture.fields if capture is not None else {}
    for name in ("grand_total", "currency"):
        if coding[name] in (None, "") and fields.get(name) is not None:
            coding[name] = fields[name].value
    coding["currency"] = coding["currency"] or "CAD"  # no currency printed: CAD, as the vendor checks take it
    return coding


def invoice_gates(store: Any, capture: CaptureResult | None, report: Any, output: dict[str, Any] | None = None, *,
                  awaiting_page_reader: bool = False, pages_read: int | None = None,
                  no_page: bool = False) -> list[str]:  # fmt: skip
    """Why this invoice always goes to a person, whatever its supplier's record (``supplier.touchless_gates``):
    its findings, a credit note, a total over the touchless limit (Settings → Automation) or over the approval
    limit (a second approver), a foreign currency with no exchange rate to check the limit with, and not yet read
    by the page reader, or not every page of it (``pages_read``: the pages it read, at most
    AP_PAGE_READER_MAX_PAGES), nor by the local readers (a file longer than 60 pages), a text file the page reader
    cannot look at (``no_page``), or a line of ``output`` whose account only the local chat model chose (``inference.MODEL_SUGGESTED``) or a weak match coded
    (``offline_coder.WEAK_MATCH``: an account's name, the vendor's default, an account AP moved away from), or that
    its ``decided_by`` calls a guess (``validation.GUESS_SOURCES``: other vendors' approvals among them, D-241)."""
    issues = [{"code": i.code, "severity": i.severity} for i in (report.issues if report else [])]
    coding = _amounts(capture, output)
    over_limit = store.touchless_limit() if store.over_touchless_limit(coding) else None
    unread = max(0, capture.page_count - pages_read) if capture is not None and pages_read is not None else 0
    currency = str(coding["currency"]).strip().upper()
    no_rate = "" if currency in store.fx_rates() else currency  # the limit is in CAD: unknown without a rate
    from ..ai.offline_coder import guessed as is_guess
    from ..coding.validation import GUESS_SOURCES

    lines = (output or {}).get("line_items") or []
    guessed = sum(1 for li in lines if (source := (li.get("decided_by") or {}).get("source")) != "others" and
                  (source in GUESS_SOURCES or is_guess(li.get("reasoning_justification"))))  # fmt: skip
    others = others_coded(lines)
    return touchless_gates(issues, grand_total=coding["grand_total"], over_limit=over_limit,
                           over_approval_limit=store.over_approval_limit(coding),
                           awaiting_page_reader=awaiting_page_reader, pages_unread=unread,
                           no_rate_for=no_rate, no_page=no_page, model_coded_lines=guessed,
                           lines_from_others=others,
                           credit_note=capture is not None and capture.credit_note,
                           pages_left_out=capture.pages_left_out if capture is not None else 0)  # fmt: skip


def autonomy_decision(store: Any, key: str, profile: dict[str, Any] | None, capture: CaptureResult | None,
                      report: Any, path: str | Path, *, awaiting_page_reader: bool = False,
                      output: dict[str, Any] | None = None, pages_read: int | None = None) -> dict[str, Any]:  # fmt: skip
    """{"state", "auto": bool, "audit": bool, "reason"} for one processed invoice. ``awaiting_page_reader``: the
    page reader (OvisOCR2) has not read this invoice yet, so it is never approved without a person now: every
    invoice is read by every reader before anything is decided for it. ``output``: the coding an approval would
    post (its total and currency; what capture read otherwise). ``pages_read``: the pages the page reader read (it
    stops at AP_PAGE_READER_MAX_PAGES): an invoice with more pages than that goes to a person.

    Nothing is approved without a person while touchless processing is off. With it on, a supplier that meets the
    bar is made touchless first (``Store.sync_autonomy``), then the invoice must pass every gate that always needs
    a person and ``should_auto_approve``; a share of those that pass still goes to a person (the audit sample)."""
    if store is None or not key:
        return {"state": "", "auto": False, "audit": False, "reason": "no supplier"}
    policy = store.autonomy_policy()
    on = store.touchless_enabled()
    if on:
        store.sync_autonomy(key)  # a supplier that reached the bar since its last approval goes touchless now
        profile = store.get_supplier_profile(key) or profile
    stored = (profile or {}).get("state") or SUPERVISED
    state, _, _ = autonomy_status(store.supplier_stats(key, policy.window), policy, stored,
                                  (profile or {}).get("autonomous_since"), touchless_on=on,
                                  suspended_at=(profile or {}).get("suspended_at"))  # fmt: skip
    if not on:
        would = state == READY  # the supplier meets the bar: it would be touchless with the switch on
        return {"state": state, "auto": False, "audit": False, "reason": TOUCHLESS_OFF if would else ""}
    if state != AUTONOMOUS:
        return {"state": state, "auto": False, "audit": False, "reason": ""}
    if awaiting_page_reader:
        return {"state": state, "auto": False, "audit": False, "reason": WAITING_FOR_PAGE_READER}
    no_page = Path(path).suffix.lower() in TEXT_EXTENSIONS  # OvisOCR2 never reads it: one reader only
    gates = invoice_gates(store, capture, report, output, pages_read=pages_read, no_page=no_page)
    if gates:
        return {"state": state, "auto": False, "audit": False, "reason": "always a person: " + "; ".join(gates)}
    issues = [{"code": i.code, "severity": i.severity} for i in (report.issues if report else [])]
    ok, reason = should_auto_approve(state, capture, checks_ok=not (report and report.errors), issues=issues,
                                     requires_review=bool(report and report.requires_review))  # fmt: skip
    audit = ok and audit_pick(path, policy.audit_rate)  # the same audit share for every supplier
    if audit:
        reason = "picked for the audit sample"
    return {"state": state, "auto": ok and not audit, "audit": audit, "reason": reason}


CHECK_CODES = ("VERIFIER_", "AZURE_DI_")  # the issues of a check made after processing (AI reviewer, Azure check)


def has_draft(store: Any, invoice_id: int) -> bool:
    """Whether a person has unapproved corrections on the invoice (a draft, D-86): never approved by AP Coder over
    them (B-953)."""
    return any(d[0] == invoice_id for d in store.invoice_drafts())


def still_untouched(store: Any, invoice_id: int, output: dict[str, Any]) -> bool:
    """The invoice as stored now (read again, right before an approval by AP Coder): still in the review queue with
    ``output`` as its proposal, nobody's coding or draft on it (a person may have approved it with corrections and
    reopened it meanwhile), no check still holding it (``azure_hold``, ``verifier_hold``) and no open issue from one."""
    from ..ai.verifier import HOLDS
    from ..core.store import REVIEW

    inv = store.get_invoice(invoice_id)
    if not inv or inv.get("status") != REVIEW or inv.get("final_output") or inv.get("reviewer") or inv.get("edits"):
        return False
    if inv.get("ai_output") != output:  # read again meanwhile: what was checked is not what is proposed now
        return False
    if has_draft(store, invoice_id):  # a person is correcting it
        return False
    notes = (inv.get("meta") or {}).get("capture") or {}
    if any(notes.get(k) for k in HOLDS):
        return False
    issues = (inv.get("validation") or {}).get("issues") or []
    return not any(str(i.get("code") or "").startswith(CHECK_CODES) for i in issues if isinstance(i, dict))


def checks_today(store: Any, invoice_id: int, output: dict[str, Any], settings: Any = None) -> Any:
    """The coding's checks of ``output`` (an invoice in the queue) done again now, as ``bulk_approve`` does: a vendor
    put on hold, or the same invoice entered in the ERP, while it waited is found (B-951). The ``ValidationReport``;
    None when the coding can't be read."""
    from ..ai.extraction import kept_extraction
    from ..ai.pipeline import finalise_coding
    from ..coding.bulk import _received_on
    from ..core.config import Settings
    from ..core.schema import InvoiceCoding

    if settings is None:
        try:
            settings = Settings.from_env()
        except Exception:  # noqa: BLE001 - an unreadable .env: the defaults
            settings = Settings()
    try:
        coding = InvoiceCoding.model_validate({k: v for k, v in output.items() if k != "gl_distribution"})
        inv = store.get_invoice(invoice_id) or {}
        _, report = finalise_coding(coding, store.reference_data(), settings, kept_extraction(inv), store=store,
                                    exclude_invoice_id=invoice_id, received=_received_on(inv))  # fmt: skip
    except Exception as exc:  # noqa: BLE001 - not checked again: a person looks
        log.info("invoice %s: checks not done again (%s)", invoice_id, exc)
        return None
    return report


def still_touchless(store: Any, capture: CaptureResult | None, output: dict[str, Any],
                    invoice_id: int | None = None, settings: Any = None) -> dict[str, Any] | None:  # fmt: skip
    """The coding to approve without a person now (``output``, as it was checked and reviewed), of an invoice
    touchless processing passed earlier but held back (for the Azure check, the AI reviewer); None when it may no
    longer be: the switch is still on, its supplier still touchless (not suspended or kept supervised by an AP lead
    meanwhile) and its total still within the touchless and approval limits. With ``invoice_id``: the invoice as
    stored now is also ``still_untouched``, and its checks done again now (``checks_today``) find nothing a person
    must see: no error, no warning, nothing that always goes to a person and no review flag (B-951), and decide the
    company ``output`` was worked out under: decided again otherwise (D-286), its PO match, taxes and place of supply
    are another company's, so a person looks, said why in its notes (B-2926, B-2930, D-321)."""
    if store is None or not store.touchless_enabled():
        return None
    report = None
    if invoice_id is not None:
        if not still_untouched(store, invoice_id, output):
            return None
        from ..coding.bulk import needs_a_person

        report = checks_today(store, invoice_id, output, settings)
        if report is None or report.requires_review:
            return None
        if any(needs_a_person(i.severity, i.code) for i in report.issues):
            return None
        decided = report.checks.get("company")
        was = company_code(output.get("company"))
        if decided and company_code(decided["company"]) != was:
            why = (f"not approved without a person: its company was decided again while it waited ({was or 'none'}, "
                   f"now {decided['company']}), so its coding is checked under it by a person")  # fmt: skip
            notes = ((store.get_invoice(invoice_id) or {}).get("meta") or {}).get("capture") or {}
            store.update_after_check(invoice_id, None, None, (), {"capture": {**notes, "reason": why}})
            log.info("invoice %s: %s", invoice_id, why)
            return None
    key, _ = supplier_for(store, output)
    if not key:
        return None
    store.sync_autonomy(key)
    profile = store.get_supplier_profile(key) or {}
    policy = store.autonomy_policy()
    state, _, _ = autonomy_status(store.supplier_stats(key, policy.window), policy, profile.get("state") or SUPERVISED,
                                  profile.get("autonomous_since"), touchless_on=True,
                                  suspended_at=profile.get("suspended_at"))  # fmt: skip
    return output if state == AUTONOMOUS and not invoice_gates(store, capture, report, output) else None


NOT_READERS = ("computed", "vendor master", VENDOR_ALIAS, AP_LESSON)  # a field's sources that did not read the page


def reader_outcome_rows(capture: CaptureResult | dict[str, Any] | None, final: dict[str, Any]) -> list[dict[str, Any]]:
    """Each reader against what AP approved: per header field AP approved, one row per reader with what it read
    ({reader, field, read_value, final_value, correct, layout_source}), plus reader "fused": the value AP saw,
    with its evidence key and status. ``correct``: the same value once normalized (``normalize.same_value``).

    A reader whose own value lost to another is scored on that value (the ``other:<value>`` sources); one that
    only offered the winning value as a runner-up counts as having read it. Fields AP left blank are not
    scored: blank may mean not printed, or not needed."""
    from .normalize import same_value
    from .supplier import header_values

    if not capture:
        return []
    if isinstance(capture, dict):
        capture = CaptureResult.from_dict(capture)
    rows: list[dict[str, Any]] = []
    for field, approved in header_values(final).items():
        fr = capture.fields.get(field)
        if approved in (None, "") or fr is None or fr.value in (None, ""):
            continue
        base = {"field": field, "final_value": approved, "layout_source": capture.layout_source}
        scored: set[str] = set()
        for reader, raw in fr.sources.items():  # the readers behind the value AP saw
            if reader.startswith("other:") or reader in NOT_READERS:
                continue
            scored.add(reader)
            # They all read that value; the raw text decides when the vendor master's name replaced theirs.
            right = same_value(field, fr.value, approved) or same_value(field, raw, approved)
            rows.append({**base, "reader": reader, "read_value": raw, "correct": right})
        for other, readers in fr.sources.items():  # readers that read something else
            if not other.startswith("other:"):
                continue
            value = other[len("other:") :]
            for reader in (r.strip() for r in str(readers).split(",")):
                if reader and reader not in scored and reader not in NOT_READERS:
                    scored.add(reader)
                    rows.append({**base, "reader": reader, "read_value": value,
                                 "correct": same_value(field, value, approved)})  # fmt: skip
        rows.append({**base, "reader": "fused", "read_value": fr.value, "correct": same_value(field, fr.value, approved),
                     "evidence": fr.evidence, "status": fr.status})  # fmt: skip
    return rows


def learn_from_approval(store: Any, invoice_id: int, final: dict[str, Any], *, actor: str = "",
                        taught: dict[str, list[Box]] | None = None, bulk: bool = False,
                        _again: bool = False) -> dict[str, Any]:  # fmt: skip
    """After a person approves: score each reader against what AP approved (the Learning page's Readers tab and
    the local calibration of confidence), count what was corrected, field by field, towards the supplier's accuracy,
    and teach the supplier's template where each confirmed value sits on the page.

    ``bulk``: approved in bulk, without anyone opening it. Its corrections (made earlier, on a reopened or sent-back
    invoice) still count, but an untouched bulk approval does not count as a clean invoice towards touchless
    processing: nobody checked its fields. For the same reason, a value of it AP kept does not count towards the
    local calibration of confidence (a value AP corrected still does: a person changed it). Returns what was learned ({"supplier", "name", "fields", "corrected":
    [fields], "counted", "template"}), for ``taught_message``."""
    learned: dict[str, Any] = {"supplier": "", "name": "", "fields": 0, "corrected": [], "counted": False,
                               "template": False}  # fmt: skip
    from ..core.store import APPROVED, PENDING

    generation = store.approval_generation(invoice_id)  # the approval learned from (B-960)
    inv = store.get_invoice(invoice_id)
    if inv is None or inv.get("status") not in (APPROVED, PENDING):  # withdrawn meanwhile: nothing to learn (B-782)
        return learned
    from ..ai.lessons import record as record_lessons

    # A tax number the review screen filled from the vendor list was not read, nor corrected: everything learned here
    # takes it as it was read (D-65, B-681). The approved coding keeps it.
    approved = final
    final = as_read(final, inv.get("ai_output") or {})
    record_lessons(store, invoice_id, inv.get("ai_output") or {}, final, actor, bulk=bulk)  # never raises
    try:
        reader_rows = reader_outcome_rows(store.get_capture(invoice_id), final)
        if bulk:  # nobody checked a value AP kept: scored on the Readers tab, but no proof for the calibration
            reader_rows = [{**r, "evidence": ""} if r.get("correct") else r for r in reader_rows]
        store.record_reader_outcomes(invoice_id, reader_rows)
    except Exception as exc:  # learning must never block an approval
        log.warning("invoice %s: reader outcomes not recorded (%s)", invoice_id, exc)
    name = final.get("vendor_name") or ""
    key = store.supplier_key_for(name, approved.get("gst_hst_registration_number"))
    if not key:
        return learned
    learned.update(supplier=key, name=name)
    rows = outcome_rows(inv.get("ai_output") or {}, final)
    corrected = [r["field"] for r in rows if not r["correct"]]
    try:  # a vendor name read wrong and corrected: known again on the next invoice that reads so (D-119)
        printed = printed_vendor_name(store.get_capture(invoice_id)) or str((inv.get("ai_output") or {}).get(
            "vendor_name") or "")  # fmt: skip
        # Approved in bulk, nobody looked at the name: it says nothing about it, unless AP corrected it before.
        from ..core.memory import vendor_key

        # A trade name is remembered on the GST/HST number as read, never the company's own name (D-409).
        read_number = "" if vendor_key(printed) in our_name_keys(store) else (inv.get("ai_output") or {}).get(
            "gst_hst_registration_number")  # fmt: skip
        if printed and (not bulk or "vendor_name" in corrected) and store.remember_vendor_alias(
                printed, name, approved.get("gst_hst_registration_number"), invoice_id=invoice_id,
                read_number=read_number):  # fmt: skip
            learned["alias"] = printed
    except Exception as exc:  # learning must never block an approval
        log.warning("invoice %s: vendor name as read not remembered (%s)", invoice_id, exc)
    try:  # each line's description as AP approved it: the supplier's next invoice that reads so (D-120)
        learned["lines"] = remember_lines(store, key, invoice_id, store.get_capture(invoice_id),
                                          inv.get("ai_output") or {}, approved, bulk=bulk)  # fmt: skip
    except Exception as exc:  # learning must never block an approval
        log.warning("invoice %s: line descriptions not remembered (%s)", invoice_id, exc)
    source = "audit" if ((inv.get("meta") or {}).get("capture") or {}).get("audit") else "review"
    learned.update(fields=len(rows), corrected=corrected)
    # Written otherwise but the same to AP Coder ("BDO Canada" -> "BDO Canada LLP"): no correction, but said (B-666).
    learned["reworded"] = [(r["field"], str(r["ai_value"] or ""), str(r["final_value"] or "")) for r in rows
                           if r["correct"] and r["field"] in ("vendor_name", "invoice_number", "po_number")
                           and " ".join(str(r["ai_value"] or "").split()).casefold()
                           != " ".join(str(r["final_value"] or "").split()).casefold()]  # fmt: skip
    if not bulk or learned["corrected"]:
        try:
            store.record_outcomes(key, invoice_id, rows, source=source, display_name=name)
            learned["counted"] = True
        except Exception as exc:  # learning must never block an approval
            log.warning("invoice %s: outcomes not recorded (%s)", invoice_id, exc)
    path = Path(inv.get("source_path") or "")
    if path.suffix.lower() in TEXT_EXTENSIONS or not path.exists():
        return learned
    try:
        from ..core.paths import private_dir
        from .layout import ocr_cache

        with ocr_cache(private_dir() / ".cache" / "ocr"):  # the pages the pipeline OCR'd on arrival (B-1294)
            layout = build_layout(path)
        profile = store.get_supplier_profile(key) or {}
        # Approved in bulk, nobody opened it: only the fields AP corrected (on a reopened or sent-back invoice) were
        # checked by a person; the rest shows where they are printed, but settles no spot (D-119).
        template = learn(profile.get("template") or None, layout, confirmed_values(final, taught),
                         document=str(inv.get("file_sha256") or ""),
                         checked=set(learned["corrected"]) if bulk else None)  # fmt: skip
        # Put back if this approval is withdrawn (D-71); refused if it was withdrawn meanwhile (B-782).
        learned["template"] = store.save_supplier_profile(
            key, display_name=name, template=template, actor=actor or None, invoice_id=invoice_id
        )
    except Exception as exc:
        log.warning("invoice %s: supplier template not updated (%s)", invoice_id, exc)
    try:  # where AP clicked, kept with what capture read: the training export's boxes (D-73)
        _keep_taught(store, invoice_id, approved, taught)
    except Exception as exc:  # learning must never block an approval
        log.warning("invoice %s: taught boxes not kept (%s)", invoice_id, exc)
    # Withdrawn while it was learned from: taken back (B-782). Withdrawn and approved again meanwhile: taken back too,
    # and learned from the approval that stands (B-960).
    if store.forget_if_withdrawn(invoice_id, generation):
        learned.update(counted=False, template=False)
        return learned if _again else _learn_again(store, invoice_id, actor)
    return learned


def replay_template(before: dict[str, Any] | None, approvals: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The supplier's template learned again from ``before`` (as it was before an approval now withdrawn) through the
    approvals that came after it, in order, as ``learn_from_approval`` learned from each: the template after each one.
    Each approval: {"source_path", "file_sha256", "final", "ai", "taught" ({field: [box lists]}), "bulk",
    "layout_source"}. None when one of them cannot be read again quickly (a scan, which would be OCR'd again, or a
    file gone): the withdrawal then keeps the template as it is (D-71, D-119)."""
    from .normalize import same_value

    template: Any = before
    afters: list[dict[str, Any]] = []
    for a in approvals:
        path = Path(a.get("source_path") or "")
        if a.get("layout_source") != "text" or path.suffix.lower() in TEXT_EXTENSIONS or not path.exists():
            return None
        final = as_read(a.get("final") or {}, a.get("ai") or {})
        corrected = [r["field"] for r in outcome_rows(a.get("ai") or {}, final) if not r["correct"]]
        # The boxes clicked at that approval, while its field still has the value they were clicked for (_keep_taught).
        values = a.get("taught_values") or {}
        taught = {f: [Box.from_list(b) for b in boxes] for f, boxes in (a.get("taught") or {}).items()
                  if boxes and (f not in values or same_value(f, values[f], final.get(f)))}  # fmt: skip
        template = learn(template, build_layout(path, ocr=False), confirmed_values(final, taught or None),
                         document=str(a.get("file_sha256") or ""),
                         checked=set(corrected) if a.get("bulk") else None)  # fmt: skip
        afters.append(template.to_dict())
    return afters


def _learn_again(store: Any, invoice_id: int, actor: str) -> dict[str, Any]:
    """Learning from the approval that stands now, once the one learned from was withdrawn and made again meanwhile
    (``learn_from_approval``): nothing when it is no longer approved, or was approved by AP Coder on its own."""
    from ..core.store import APPROVED, PENDING

    inv = store.get_invoice(invoice_id) or {}
    final = inv.get("final_output")
    if inv.get("status") not in (APPROVED, PENDING) or not final or inv.get("reviewer") == AUTONOMOUS_REVIEWER:
        return {"supplier": "", "name": "", "fields": 0, "corrected": [], "counted": False, "template": False}
    last = store.events(invoice_id=invoice_id, actions=["approved"], limit=1)
    bulk = bool(last and (last[0].get("detail") or {}).get("bulk"))
    return learn_from_approval(store, invoice_id, final, actor=inv.get("reviewer") or actor, bulk=bulk, _again=True)


def _keep_taught(store: Any, invoice_id: int, approved: dict[str, Any], taught: dict[str, list[Box]] | None) -> None:
    """The boxes AP clicked at this approval, kept with what capture read (``taught``) beside the value each was
    clicked for (``taught_values``). A box clicked at an earlier approval of the invoice stays only while its field
    was approved with the same value (B-784): reopened and changed, the old box is not where the new value is."""
    from .normalize import same_value

    capture = store.get_capture(invoice_id)
    if capture is None:
        return
    old, old_values = capture.get("taught") or {}, capture.get("taught_values") or {}
    boxes = {f: [b.to_list() for b in bs] for f, bs in (taught or {}).items() if bs}
    values = {f: approved.get(f) for f in boxes}
    for f, kept in old.items():
        was, now = old_values.get(f), approved.get(f)
        if f not in boxes and was not in (None, "") and now not in (None, "") and same_value(f, was, now):
            boxes[f], values[f] = kept, was
    if (boxes, values) != (old, old_values):
        capture["taught"], capture["taught_values"] = boxes, values
        store.save_capture(invoice_id, capture)


def supplier_progress(store: Any, key: str) -> tuple[str, int, str]:
    """(state, invoices reviewed, plain English: where it stands on the way to touchless processing)."""
    from .supplier import HELD, LEARNING, SUSPENDED, to_go_text

    policy = store.autonomy_policy()
    profile = store.get_supplier_profile(key) or {}
    stats = store.supplier_stats(key, policy.window)
    on = store.touchless_enabled()
    stored = profile.get("state") or SUPERVISED
    state, _, _ = autonomy_status(stats, policy, stored, profile.get("autonomous_since"), touchless_on=on,
                                  suspended_at=profile.get("suspended_at"))  # fmt: skip
    if state == AUTONOMOUS:
        where = "its invoices skip review (touchless)"
    elif state == HELD:
        where = "kept supervised by an AP lead"
    elif state == READY:
        where = "approved often enough to skip review" + (
            "" if on else ", once touchless processing is turned on (Settings → Automation)"
        )
    else:
        judged = judged_stats(stats, stored, profile.get("suspended_at"))
        to_go = clean_invoices_to_go(judged, policy)
        where = to_go_text(to_go, done=judged.clean_streak) + (" again" if state == SUSPENDED and to_go else "")
        if state == LEARNING and not stats.invoices:
            where = "nothing reviewed yet"
    return state, stats.invoices, where


def taught_message(store: Any, learned: dict[str, Any]) -> str:
    """What an approval taught, in plain words: "Learned from your 2 corrections (invoice number, due date). Acme
    Ltd: 14 invoices reviewed, about 6 more invoices approved without a correction before this vendor can skip
    review." "" when no supplier was found."""
    from ..core.ui import plural

    key = learned.get("supplier")
    if not key:
        return ""
    corrected = [FIELD_WORDS.get(f, "a field") for f in learned.get("corrected") or []]
    reworded = learned.get("reworded") or []
    if corrected:
        head = f"Learned from your {plural(len(corrected), 'correction')} ({', '.join(corrected)})."
    elif reworded:
        said = ", ".join(f"the {FIELD_WORDS.get(f, 'field')} (“{a}” to “{b}”)" for f, a, b in reworded)
        same = "the same vendor" if [f for f, _, _ in reworded] == ["vendor_name"] else "the same"
        head = f"You changed {said}: {same} to AP Coder, so not a correction."
    elif learned.get("fields"):
        head = "You changed no header field."  # what is known: not that each was read right (B-472)
    else:
        head = "Learned this vendor's layout." if learned.get("template") else ""
    if learned.get("lines"):  # line descriptions AP corrected: named so on the vendor's next invoices (D-120)
        lines = plural(learned["lines"], "line description")
        head = f"{head} Remembered your {lines}: named so when the vendor's next invoice reads the same way.".strip()
    try:
        _, invoices, where = supplier_progress(store, key)
    except Exception as exc:  # the message must never block an approval
        log.warning("supplier %s: progress not shown (%s)", key, exc)
        return head
    name = (learned.get("name") or key).rstrip(".")
    return f"{head} {name}: {plural(invoices, 'invoice')} reviewed, {where}.".strip()


def on_reopen(store: Any, invoice_id: int, actor: str, reason: str = "", *,
              before: dict[str, Any] | None = None) -> None:  # fmt: skip
    """Reopening an invoice approved without a person means the autonomous run got something wrong:
    the supplier goes back to supervised review. ``before``: the invoice as it was before it was reopened (the
    reopen clears who approved it); called once the reopen succeeded, so a refused reopen suspends nobody."""
    inv = before if before is not None else store.get_invoice(invoice_id)
    if not inv or inv.get("reviewer") != AUTONOMOUS_REVIEWER:
        return
    final = inv.get("final_output") or {}
    key = store.supplier_key_for(final.get("vendor_name") or "", final.get("gst_hst_registration_number"))
    if key:
        store.set_supplier_state(key, "suspended", actor or "AP Coder",
                                 reason=f"an invoice approved without review was reopened: {reason}".strip(": "))  # fmt: skip
