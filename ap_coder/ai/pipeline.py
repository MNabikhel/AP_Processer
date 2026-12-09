"""One invoice from its file to the review queue: read, code, check, decide, save.

* ``InvoicePipeline.process``: a PDF, picture or text file read on this computer (the PDF's text layer or local OCR,
  read by capture with the supplier's template), its lines coded from AP's approvals (``offline_coder``) and the chat
  model for those left over, the checks, the touchless decision, then saved to the review queue and put in line for
  the page reader and the AI reviewer. ``process_many`` runs a batch.
* ``finalise_coding``: the checks and the output (target schema, GL distribution) of a coding, again each time a
  reviewer edits the invoice.
* ``invoice_files``, ``discover_inputs``, ``other_files``: which files in a folder are invoices; ``write_outputs``:
  the command line's JSON files; ``plain_error``: what AP reads when a file can't be read.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import functools
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..capture.bridge import review_issues
from ..capture.layout import PDF_LOCK, CannotRead
from ..capture.workflow import AUTONOMOUS_REVIEWER, WAITING_FOR_PAGE_READER, autonomy_decision, capture_invoice
from ..coding import banks, companies, posting_edits
from ..coding.claim import claim_findings
from ..coding.po import kept_match, match_invoice, po_findings, voucher_match
from ..coding.remark import fill_remarks
from ..coding.rules import apply as apply_rules
from ..coding.tax import (
    PLACE_OF_SUPPLY,
    SUPPLY_OURS,
    SUPPLY_SITE,
    build_gl_distribution,
    quebec_premium_tax,
    supply_source,
)
from ..coding.terms import payment_findings
from ..coding.validation import WARNING, Issue, ValidationReport, validate_coding
from ..coding.vendors import vendor_findings
from ..core.config import Settings
from ..core.memory import compare_patterns, compare_with_history, format_examples, select_examples, vendor_key
from ..core.reference_data import ReferenceData, short_name
from ..core.schema import COMPANY_TAX, PROGRESS_BILLING, VOUCHER_MATCH, InvoiceCoding, decided
from ..core.store.imports import ClaimLost
from ..core.store.joined import CLAIM
from ..core.store.reports import anywhere_in
from ..intake.files import folder_names
from . import azure_check, verifier
from .extraction import TEXT_EXTENSIONS, DocumentExtractor, ExtractionResult
from .imaging import render_first_and_last, render_page_images
from .inference import CHAT_SUGGESTED, MODEL_SUGGESTED, CodingError, CodingResult, InvoiceCoder, ModelRefused

if TYPE_CHECKING:
    from ..core.store import Store

log = logging.getLogger(__name__)

# --- The chat model on arrival (D-168) ------------------------------------------------------------------------------
# An invoice coming in asks the chat model for the lines nothing else could code. On the company server it waits at
# most ARRIVAL_SECONDS for the answer, a chat slot included (AP_LLM_ARRIVAL_SECONDS; 0: AP_LLM_TIMEOUT_SECONDS, a
# laptop's default): past it, the invoice goes in with the local coding and the page reader's pass asks again. After
# BREAKER_FAILURES arrivals in a row that got no answer in time, arrivals don't ask for BREAKER_SECONDS (then one asks:
# an answer in time asks again from the next one on). A hung or slow model never holds up the imports. With a backup
# server (D-180) the chat model's breaker (``local_llm.Failover``) moves the calls there first, and this one counts
# afresh for the server in use: arrivals stop asking only when neither answers in time.
HEADER_PAGES = 2  # pages the chat model reads the header from: the first, and the last (the totals)
ARRIVAL_ENV = "AP_LLM_ARRIVAL_SECONDS"
ARRIVAL_SECONDS = 20.0
BREAKER_FAILURES = 2
BREAKER_SECONDS = 120.0


def arrival_seconds() -> float:
    """The most an arriving invoice waits for the chat model (``ARRIVAL_ENV``; else ARRIVAL_SECONDS on the company
    server, none on a laptop: 0)."""
    from ..ops.offline import server_mode

    try:
        return max(0.0, float((os.environ.get(ARRIVAL_ENV) or "").strip()))
    except ValueError:
        return ARRIVAL_SECONDS if server_mode() else 0.0


class ArrivalBreaker:
    """Whether arriving invoices ask the chat model now (``asks``), from how its last answers went (``answered``):
    closed, open for BREAKER_SECONDS after BREAKER_FAILURES timeouts in a row, then half open (one asks). One per
    process; threads of one process share it. ``server``: the chat model's server in use (its backup's answers are
    counted afresh: D-180)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.failures = 0
        self.opened: float | None = None  # time.monotonic() it opened at (None: closed)
        self.trying = False  # half open: one arrival asks
        self.server = ""  # the server its counts are about

    def _on(self, server: str) -> None:
        if server != self.server:  # the calls moved to another server: what the last one did says nothing of it
            self.failures, self.opened, self.trying, self.server = 0, None, False, server

    def asks(self, server: str = "") -> bool:
        with self._lock:
            self._on(server)
            if self.opened is None:
                return True
            if self.trying or time.monotonic() - self.opened < BREAKER_SECONDS:
                return False
            self.trying = True
            return True

    def answered(self, in_time: bool | None, server: str = "") -> None:
        """How an arrival's ask went: in time (True), out of time (False), or failed some other way (None: the
        model not running is said at once, no wait)."""
        with self._lock:
            if server != self.server:  # asked of a server the calls left since: says nothing of the one in use
                return
            self.trying = False
            if in_time:
                self.failures, self.opened = 0, None
            elif in_time is False:
                self.failures += 1
                if self.failures >= BREAKER_FAILURES or self.opened is not None:
                    self.opened = time.monotonic()


ARRIVAL_BREAKER = ArrivalBreaker()


@dataclass
class PipelineResult:
    source: Path
    output: dict[str, Any] | None = None
    report: ValidationReport | None = None
    extraction: ExtractionResult | None = None
    coding: CodingResult | None = None
    error: str | None = None
    timings: dict[str, float] = field(default_factory=dict)
    history_examples: int = 0
    invoice_id: int | None = None  # row id when saved to the dashboard store
    rules_applied: list[dict[str, Any]] = field(default_factory=list)  # lines a fixed coding rule changed
    capture: Any = None  # capture.CaptureResult: every header field located, with its confidence
    autonomy: dict[str, Any] = field(default_factory=dict)  # supplier state and whether it went touchless
    original: dict[str, Any] | None = None  # the picture this PDF was made from (intake/pictures): name, kept, sha256
    sha256: str | None = None  # the file's SHA-256 as the import queue read it (None: read when it is saved, D-168)
    chat_deferred: bool = False  # the chat model wasn't asked on arrival, or gave no answer in time (D-168)
    header_model: str = ""  # the chat model that read the header from the pages (the page reader's pass; D-180)

    @property
    def ok(self) -> bool:
        return self.error is None and self.output is not None

    def summary(self) -> dict[str, Any]:
        row: dict[str, Any] = {"file": self.source.name, "status": "ok" if self.ok else "failed"}
        if self.error:
            row["error"] = self.error
        if self.report:
            row.update(
                model_confidence=self.report.model_confidence,
                adjusted_confidence=self.report.adjusted_confidence,
                reading_confidence=self.report.reading_confidence,
                coding_confidence=self.report.coding_confidence,
                requires_review=self.report.requires_review,
                errors=len(self.report.errors),
                warnings=len(self.report.warnings),
            )
        if self.output:
            row["line_items"] = len(self.output["line_items"])
            row["grand_total"] = self.output["grand_total"]
            row["currency"] = self.output["currency"]
        row["seconds"] = round(sum(self.timings.values()), 2)
        return row


def invoice_files(folder: Path) -> list[Path]:
    """Supported invoice files in a folder (sorted, non-recursive), as ``intake.files.folder_names`` lists them: a
    .md/.txt file beside a PDF or picture of its name is a text copy of it (the bundled samples), so nothing is coded
    twice; README files, hidden files (a Mac's "._inv.pdf") and Office lock files ("~$...") are never invoices."""
    return [folder / name for name in folder_names(folder)[0]]


def other_files(folder: Path) -> list[Path]:
    """The files in ``folder`` (not its subfolders) that are not a kind AP Coder reads, nor saved emails: said to the
    person, never passed over in silence (``intake.files.folder_names``)."""
    return [folder / name for name in folder_names(folder)[2]]


def discover_inputs(paths: list[str | Path]) -> list[Path]:
    """Expand directories into supported invoice files (sorted, non-recursive)."""
    found: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            found += invoice_files(p)
        elif p.is_file():
            found.append(p)
        else:
            raise FileNotFoundError(p)
    return found


def duplicates_known(store: Store, others: list[int], invoice_id: int | None) -> list[dict[str, Any]]:
    """What DUPLICATE_INVOICE says of each other invoice with this vendor and invoice number
    (``validation.duplicate_message``): whether it was received before this one (``invoice_id``; None: this one is
    coming in now), where it stands, when it was approved, and its company ("" for none decided, D-270). Read as the
    checks run, so each of a pair says the other's state as its screen is drawn (B-2101)."""
    from ..core.store import APPROVED

    known = []
    for inv in store.get_invoices(others):
        approved = inv["status"] == APPROVED
        coded = inv.get("final_output") or inv.get("ai_output") or {}
        known.append({"id": inv["id"], "first": invoice_id is None or inv["id"] < invoice_id, "status": inv["status"],
                      "approved": (inv.get("reviewed_at") or "") if approved else "",
                      "exported": approved and inv.get("export_batch") is not None,
                      "company": companies.company_code(coded.get("company") or "")})  # fmt: skip
    return known


def _company_checks(store: Store | None, coding: InvoiceCoding, extraction: ExtractionResult | None,
                    js: Any) -> tuple[list[tuple[str, str, str]], bool, companies.Decision | None]:  # fmt: skip
    """Which of JD Edwards' companies it is ours under, with several (D-267): decided (``coding.company``, and how:
    ``company_how``) before the checks that read it (its PO, the duplicates, its voucher), again at each check unless
    a person picked it (D-286); none decided holds it for a person. A company not
    checked for Canadian tax (a US one) has every check but those, and a warning that its tax was not checked. With
    fewer than two, a voucher is keyed under Settings' company (``js``: JD Edwards in use), or one the coding kept from
    when several were known: asked of the pilot too (B-2683). Returns (what is said, whether the Canadian tax checks
    apply, the decision: None with fewer than two companies)."""
    said: list[tuple[str, str, str]] = []
    if store is None or not companies.several(store):
        kept = companies.company_code(coding.company)
        outside = (companies.pilot_finding(store, kept or js.company_code, settings_company=not kept)
                   if store is not None and js is not None else None)  # fmt: skip
        return ([outside] if outside is not None else []), True, None
    decision = companies.decide(store, coding, extraction.content if extraction is not None else "")
    coding.company, coding.company_how = decision.company, decision.how
    if not coding.company.strip():
        return [companies.unknown_finding(decision, store)], True, decision
    # (D-272: held, whoever approves it; else not in report 9: only approved anyway, B-2693)
    outside = companies.pilot_finding(store, coding.company) or companies.report_finding(store, coding.company)
    if outside is not None:
        said.append(outside)
    canadian_tax, why = companies.canadian(store, coding.company)
    if not canadian_tax:
        said.append(companies.us_tax_finding(companies.company_code(coding.company), why))
    return said, canadian_tax, decision


def _progress_billing(extraction: ExtractionResult | None) -> dict[str, Any]:
    """What is kept beside the coding of a progress billing: its amounts as printed (D-274); nothing for another."""
    return {PROGRESS_BILLING: extraction.progress} if extraction is not None and extraction.progress else {}


def finalise_coding(
    coding: InvoiceCoding,
    reference: ReferenceData,
    settings: Settings,
    extraction: ExtractionResult | None = None,
    store: Store | None = None,
    exclude_invoice_id: int | None = None,
    feedback: list[dict[str, Any]] | None = None,
    received: dt.date | None = None,
) -> tuple[dict[str, Any], ValidationReport]:
    """Validate a coding and build the output (target schema + GL distribution).

    Used after inference and again by the dashboard whenever a reviewer edits an invoice. ``received``: the day the
    invoice was read (an invoice in the queue: its import day), default today.
    """
    # the vendor's key: of two vendors whose names read alike, the one with this GST/HST number (B-1021)
    key = store.vendor_key_for(coding.vendor_name, coding.gst_hst_registration_number) if store is not None else None
    usable = frozenset(reference.line_accounts())  # (not an account closed since: B-2521)
    if feedback is None and store is not None:  # the history check: this vendor's lessons only
        patterns = store.vendor_lessons(coding.vendor_name, key).patterns
        history = compare_patterns(coding, patterns, usable) if patterns else None
    else:
        history = compare_with_history(coding, feedback, key, usable) if feedback else None
    duplicates = (
        duplicates_known(
            store,
            store.find_duplicates(
                coding.vendor_name,
                coding.invoice_number,
                exclude_id=exclude_invoice_id,
                grand_total=coding.grand_total,
                key=key,
            ),
            exclude_invoice_id,
        )
        if store is not None
        else None
    )
    # The bank account it is paid from (ours, D-66): the vendor's last one, else the currency's default, when none is
    # chosen yet; checked once our accounts are set up.
    bank_findings: list[tuple[str, str, str]] = []
    if store is not None:
        accounts = store.bank_accounts()
        if accounts and not coding.pay_from_account:
            coding.pay_from_account = banks.choose(
                accounts,
                coding.currency,
                store.last_pay_from(key or vendor_key(coding.vendor_name)),  # B-1515
            )
        bank_findings = banks.findings(coding.pay_from_account, coding.currency, accounts)
    # JD Edwards in use: its settings. Each line's remark for it (D-213), where remarks are used: a chart of accounts
    # is imported, or the remarks go to JD Edwards as typed; any other install stores its invoices as before.
    js = None
    if store is not None:
        from ..erp import jde_review, jde_settings

        js = jde_settings.load(store) if jde_settings.in_use(store) else None
    company_said, canadian_tax, decision = _company_checks(store, coding, extraction, js)
    _exempt_marks_that_stand(coding, reference, canadian_tax)
    remarks_typed = js is not None and js.remarks == jde_settings.REMARKS_TYPED
    fill_remarks(coding, store, reference, wanted=reference.pairs is not None or remarks_typed)
    posting_edits.fill(coding, store, reference, exclude_invoice_id)  # an account's subledger or units (D-268)
    if canadian_tax:  # Quebec's tax on insurance premiums read as the QST: a tax kept in the expense (T-26)
        quebec_premium_tax(coding)
    output = coding.to_output()
    # No ship-to printed: where it is delivered to us (tax.supply_source); none for a company not checked for Canadian
    # tax (a US one: no province of ours is where it is delivered, B-2871).
    if not coding.ship_to_province and canadian_tax:
        place, source = supply_source(coding, reference.tax)
        # Stored beside the printed ship-to, never in it, so that recoding the lines moves it (worked out again
        # each time); never the vendor's province: it stays a guess.
        if source in (SUPPLY_SITE, SUPPLY_OURS):
            output[PLACE_OF_SUPPLY] = place
    if not canadian_tax:  # a US company's voucher: its tax area from the PO line or the supplier (D-267)
        output[COMPANY_TAX] = companies.voucher_tax(store, coding)
        from ..erp import jde_voucher

        if js is not None and jde_voucher.us_keyed(output, js):  # its tax keyed as Settings say, not held (D-312)
            company_said = [said for said in company_said if said[1] != "US_TAX_NOT_CHECKED"]
            company_said += companies.us_keyed_findings(output, js)
    output.update(_progress_billing(extraction))
    output["gl_distribution"] = build_gl_distribution(coding, reference.tax)
    # JD Edwards in use: what its batch would hold back, asked before approval (D-75).
    erp_findings, po_match = _erp_findings(coding, output, js, store, exclude_invoice_id)
    tax = reference.tax  # its supplier's number for the election lists (T-16) and the exempt code's switch (D-410)
    supplier = _supplier_number(store, output, js) if tax.elected or tax.elected_qst or tax.supplier_exempt else ""
    report = validate_coding(
        coding,
        reference,
        extraction,
        review_threshold=settings.engine.review_threshold,
        history=history,
        duplicate_of=duplicates,
        vendor_findings=company_said
        + (vendor_findings(coding, store, exclude_invoice_id) if store is not None else [])
        + bank_findings
        + payment_findings(
            coding.to_output(),
            store.default_terms_days() if store is not None else 30,
            vendor_terms=store.vendor_terms(key or vendor_key(coding.vendor_name)) if store is not None else "",
            received=received,
            supplier_first=store is not None and store.due_from_supplier(),
        ),
        po_findings=po_findings(coding, store, exclude_invoice_id, po_match) if store is not None else None,
        erp_findings=erp_findings,
        remarks_typed=remarks_typed,
        erp_posts_tax=jde_review.taxes_e1_posts(output, js) if js is not None else frozenset(),
        canadian_tax=canadian_tax,
        supplier=supplier,
        supplier_code=_supplier_code(store, supplier) if tax.supplier_exempt else "",
    )
    if decision is not None:  # (why this company, for the review screen's company box)
        report.checks["company"] = {"company": companies.company_code(coding.company), "how": decision.how,
                                    "said": decision.said, "could_be": decision.could_be}  # fmt: skip
    if store is not None and exclude_invoice_id is not None:  # the receipts of one expense claim say so (D-216)
        claim_findings(report, store.joined_files(invoice_id=exclude_invoice_id), coding)
    return output, report


def _supplier_number(store: Store | None, output: dict[str, Any], js: Any) -> str:
    """The supplier's number: the one its JD Edwards voucher is keyed under (Settings → JD Edwards, else the vendor
    master's), or the vendor master's without JD Edwards; "" when neither knows it."""
    if store is None:
        return ""
    from ..erp import jde_accounts, jde_settings

    return jde_accounts.resolve_an8(output, store.vendor_ids(), js or jde_settings.JdeSettings())


def _supplier_code(store: Store | None, number: str) -> str:
    """The tax explanation code JD Edwards' supplier master gives the supplier of this number (F0401 EXR2, as loaded:
    ``Store.vendor_info``); "" when none is loaded."""
    info = store.vendor_info(number) if store is not None and number else None
    return str((info or {}).get("tax_code") or "")


def _exempt_by_supplier(coding: InvoiceCoding, reference: ReferenceData, store: Store | None) -> None:
    """An invoice charging no tax as it is read, from a supplier on an exempt tax explanation code in JD Edwards with
    GL accounts & tax's switch on (D-410), supplied in Canada where no provincial tax is due (none to self-assess,
    T-09, T-10, T-12): its lines left at "No tax charged" (no code printed or learned said otherwise) are marked
    Exempt, each saying so in its reason (``line_tax.EXEMPT_AS_READ``). Marked only here, as it is read: a person's
    pick afterwards stands at every check, and a mark left as read is taken back where a provincial tax turns out to
    be due (``_exempt_marks_that_stand``)."""
    from ..coding.line_tax import CODE_NONE, charged_types, exempt_as_read, tax_code_of, tax_learned
    from ..coding.money import nil
    from ..core.tax_setup import exempt_code
    from ..erp import jde_settings

    if store is None or not reference.tax.supplier_exempt or charged_types(coding.tax_lines):
        return
    if not nil(coding.tax_total or 0) or _own_tax_due(coding, reference.tax) is not False:
        return
    js = jde_settings.load(store) if jde_settings.in_use(store) else None
    if not exempt_code(_supplier_code(store, _supplier_number(store, coding.to_output(), js))):
        return
    coding.line_items = [exempt_as_read(li) if tax_code_of(li) == CODE_NONE and not tax_learned(li)
                         else li for li in coding.line_items]  # fmt: skip


def _own_tax_due(coding: InvoiceCoding, tax: Any) -> bool | None:
    """Whether a tax is due that an Exempt mark made for the supplier's code would hide: the invoice is supplied
    where the province has a sales tax of its own (the PST, RST or QST: self-assessed when not charged, T-09, T-10,
    T-12), or its supplier or ship-to is outside Canada (the GST/HST paid at the border or self-assessed, B-2875).
    None: the place of supply is not known."""
    from ..coding.tax import OUTSIDE_CANADA, regime_on

    if OUTSIDE_CANADA in (coding.supplier_province, coding.ship_to_province):
        return True
    prov, _ = supply_source(coding, tax)
    if not prov:
        return None
    try:
        on: dt.date | None = dt.date.fromisoformat(coding.invoice_date)
    except (TypeError, ValueError):
        on = None
    return bool(regime_on(prov, on, tax.rates) & {"PST", "QST"})


def _exempt_marks_that_stand(coding: InvoiceCoding, reference: ReferenceData, canadian_tax: bool) -> None:
    """The reading's own Exempt marks (``_exempt_by_supplier``), at each check: a line still Exempt by one, where the
    invoice is now supplied in a province with a sales tax of its own, from outside Canada, or under a company not
    checked for Canadian tax (the ship-to, the lines' cost centers or the company set since it was read), is back to
    "No tax charged", as it would have been read there (B-3670). A person's pick carries no mark and is left."""
    from ..coding.line_tax import EXEMPT_AS_READ, exempt_mark_stands

    if not any(EXEMPT_AS_READ in (li.reasoning_justification or "") for li in coding.line_items):
        return
    stands = canadian_tax and _own_tax_due(coding, reference.tax) is not True
    coding.line_items = [exempt_mark_stands(li, stands) for li in coding.line_items]


def _erp_findings(coding: InvoiceCoding, output: dict[str, Any], js: Any, store: Store | None,
                  exclude_invoice_id: int | None) -> tuple[list[tuple[str, str, str, int | None]], Any]:  # fmt: skip
    """(what JD Edwards' batch would hold back of the voucher ``output``, ``jde_review.voucher_findings``; with
    PO-matched vouchers, the invoice's PO match, None without one): what holds its voucher match rows back from the
    keying sheet too (``jde_review.match_findings``, B-2667), its PO match made once for the PO checks as well. None
    and nothing to say without JD Edwards in use (``js`` None). The voucher match's rows go in ``output``
    (``schema.VOUCHER_MATCH``): approved, it is what its keying sheet and Z-files key (D-284)."""
    if js is None or store is None:
        return [], None
    from ..erp import jde_accounts, jde_review

    an8 = jde_accounts.resolve_an8(output, store.vendor_ids(), js)
    quoted = coding.po_number.strip()
    if not (js.po_matched and quoted):
        return jde_review.voucher_findings(output, js, an8), None
    match = match_invoice(coding, store, exclude_invoice_id)  # (its voucher match rows, as the sheet keys them)
    matched = voucher_match(match, quoted, js.charge_account)
    if (kept := kept_match(matched)) is not None:  # (kept first: the order it names is what VLPO sends, B-2951)
        output[VOUCHER_MATCH] = kept
    found = jde_review.voucher_findings(output, js, an8)
    return found + jde_review.match_findings(output, js, an8, matched), match


def _say_on(lines: dict[int, Any], said: str | dict[int, str]) -> None:
    """Why the chat model gave a line no account, added to what the line says of itself (``said``: for all of
    ``lines``, or by line number): asked and silent, not asked, or an answer that was not an account offered."""
    for n, li in lines.items():
        note = said if isinstance(said, str) else said.get(n, "")
        if note:
            li.reasoning_justification = f"{str(li.reasoning_justification or '').strip()} {note.rstrip('.')}.".strip()


def _mark_chat_accounts(coding: InvoiceCoding) -> None:
    """Each line's account the chat model chose, coding the whole invoice (Azure OpenAI), marked a guess
    (``CHAT_SUGGESTED``), as the local model's are: its ``confidence_score`` is about the header (D-89), so without
    the mark the Coding took every known account as sure (B-894)."""
    from ..core.reference_data import UNASSIGNED
    from .offline_coder import unsure

    for li in coding.line_items:
        if li.predicted_gl_code in ("", UNASSIGNED) or unsure(li.reasoning_justification):
            continue
        reason = str(li.reasoning_justification or "").strip()
        li.reasoning_justification = f"{CHAT_SUGGESTED}: {reason}" if reason else CHAT_SUGGESTED
        li.decided_by = decided("model")


def _model_line_taxes(coding: InvoiceCoding, text: str, feedback: list[dict[str, Any]] | None = None) -> None:
    """The chat model's lines with their taxes worked out when it said nothing of them (no line has a tax or a
    status) and a tax is charged: the codes printed on the page are not there to read, so the lines that make each
    tax add up (``line_tax.prefill``, D-64). What the model said is kept."""
    from ..coding.line_tax import charged_types, fill_exempt, model_gave_no_taxes
    from .offline_coder import tax_codes

    charged = charged_types(coding.tax_lines)
    if (
        coding.line_items
        and not model_gave_no_taxes(coding.line_items)
        and not any(li.tax_exempt or li.tax_status for li in coding.line_items)
    ):  # its taxes, and nothing of what is exempt: read as the vendor meant it (a tax charged on others is exempt)
        coding.line_items = fill_exempt([li.model_copy(update={"tax_exempt": None}) for li in coding.line_items],
                                        coding.tax_lines)  # fmt: skip
    if not coding.line_items or not model_gave_no_taxes(coding.line_items) or not charged:
        return
    province = coding.ship_to_province or coding.supplier_province
    coding.line_items = tax_codes(list(coding.line_items), list(coding.tax_lines), [], text, province,
                                  coding.invoice_date, supplier_province=coding.supplier_province,
                                  pst_number=coding.pst_registration_number, feedback=feedback,
                                  vendor=coding.vendor_name, qst_number=coding.qst_registration_number)  # fmt: skip


DAMAGED_PICTURE = ("UnidentifiedImageError",)
DAMAGED_PDF = ("FileDataError", "EmptyFileError")


def _picture(path: Path) -> bool:
    from ..capture.layout import IMAGE_EXTENSIONS

    return path.suffix.lower() in IMAGE_EXTENSIONS


def plain_error(exc: Exception, path: Path) -> str:
    """What AP reads when an invoice can't be processed: a damaged picture or PDF said plainly with what to do
    (``file_error``), anything else as the error it is."""
    return file_error(exc, path) or f"{type(exc).__name__}: {exc}"


def _raised_by_pillow(exc: Exception, of: tuple[str, ...] = ("PIL", "pillow_heif")) -> bool:
    """The error was raised inside Pillow (or its HEIC add-on; ``of``: those packages): the last frame of its
    traceback is their code."""
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    module = str(tb.tb_frame.f_globals.get("__name__") or "") if tb is not None else ""
    return module.split(".")[0] in of


def file_error(exc: Exception, path: Path) -> str | None:
    """What is wrong with the file and what to do, when the error is the file's (too large or damaged a picture, an
    empty or damaged PDF, a PDF with a password): AP Coder's window says that one line, not a traceback (B-2097).
    None for an error nobody expected."""
    name = type(exc).__name__
    kind = path.suffix.lstrip(".").upper() or "picture"
    if name == "DecompressionBombError":  # Pillow's guard: over ~179 million pixels (a phone's 200 MP mode)
        pixels = re.search(r"\((\d+) pixels\)", str(exc))
        megapixels = int(pixels.group(1)) / 1e6 if pixels else 0.0
        size = f" ({megapixels:,.{0 if megapixels >= 10 else 1}f} megapixels)" if pixels else ""
        return (f"{path.name} is too large a picture{size} to be opened safely. Take the photo at the phone's normal "
                "resolution (12 megapixels is plenty), or scan the page.")  # fmt: skip
    # Pillow's own errors on a picture it can't decode (an OSError without a system error number, a TypeError such as
    # "Missing dimensions", a SyntaxError): the file, not the computer (B-1528). Only when Pillow raised it: the
    # same kind of error from AP Coder's own code is a bug, and keeps its traceback (B-2204). The HEIC add-on raises a
    # ValueError for an iPhone photo cut off or damaged ("Invalid input: Unexpected end of file", B-2979).
    pillow = ((name in ("OSError", "TypeError", "SyntaxError") and getattr(exc, "errno", None) is None
               and _raised_by_pillow(exc))
              or (name == "ValueError" and _raised_by_pillow(exc, ("pillow_heif",))))  # fmt: skip
    if name in DAMAGED_PICTURE or (name == "OSError" and "image file" in str(exc)) or (pillow and _picture(path)):
        return (f"{path.name} can't be opened as a picture: the file is damaged or not really a {kind}. Ask the "
                "vendor for a new copy, or scan it again.")  # fmt: skip
    if name in DAMAGED_PDF:
        return (f"{path.name} can't be opened as a PDF: the file is damaged or incomplete. Ask the vendor for a new "
                "copy.")  # fmt: skip
    if path.suffix.lower() == ".pdf" and _needs_password(path):  # PyMuPDF says "document closed or encrypted"
        return f"{path.name} is protected by a password, so it can't be read. Ask the vendor for a copy without one."
    return None


NO_PAGES = "{name} has no pages in it: the file is empty or was not saved completely. Ask the vendor for a new copy."


def _check_pdf(path: Path) -> None:
    """Raises ``CannotRead`` for a PDF with no pages (read, it would go to the queue as a blank invoice). A PDF that
    can't be opened is left to the readers, whose error is worded by ``plain_error``."""
    if path.suffix.lower() != ".pdf":
        return
    try:
        import pymupdf

        with PDF_LOCK, pymupdf.open(path) as doc:  # PyMuPDF one thread at a time (D-170)
            pages = None if doc.needs_pass else doc.page_count  # a password: said as such (``plain_error``)
    except Exception:  # noqa: BLE001 - damaged, or not a PDF: said by the reader that fails on it
        return
    if pages == 0:
        raise CannotRead(NO_PAGES.format(name=path.name))


CUT_OFF = "FILE_CUT_OFF"
CUT_OFF_TEXT = ("{name} looks cut off (its end is missing: it was still downloading or being saved when it came in), "
                "so part of the invoice may be missing. Compare it with the vendor's copy, or ask the vendor for a new "
                "one.")  # fmt: skip


def _cut_off(path: Path) -> bool:
    """A PDF whose end is missing (``intake.looks_incomplete``): PyMuPDF reads what is there, maybe part of it."""
    from ..intake.pictures import looks_incomplete

    try:
        return path.suffix.lower() == ".pdf" and looks_incomplete(path)
    except OSError:
        return False


def _needs_password(path: Path) -> bool:
    try:
        import pymupdf

        with PDF_LOCK, pymupdf.open(path) as doc:
            return bool(doc.needs_pass)
    except Exception:  # noqa: BLE001 - only asked to word an error: a file that can't be opened says so otherwise
        return False


class InvoicePipeline:
    def __init__(
        self,
        settings: Settings,
        reference: ReferenceData,
        extractor: DocumentExtractor | None = None,
        coder: InvoiceCoder | None = None,
        cache_dir: str | Path | None = None,
        store: Store | None = None,
    ) -> None:
        self.settings = settings
        self.reference = reference
        self.extractor = extractor or DocumentExtractor(settings.document_intelligence, cache_dir=cache_dir)
        self.coder = coder or InvoiceCoder(settings, reference)
        self.store = store
        self.arrival_seconds = arrival_seconds()

    def _account_names(self) -> dict[str, str]:
        """{GL code: its name}: what the chat model's examples name each account by."""
        table = self.reference.chart_of_accounts
        return {row[table.key_column]: short_name(str(row.get("description") or "")) for row in table.rows}

    def _local_accounts(self, result: CodingResult, history: str, arriving: bool = False) -> bool:
        """The local model's account for each line the approval memory has not taught. Never fatal: a model
        that is slow or wrong leaves the line as it was for AP to code. ``arriving``: a new invoice, which waits at
        most ``arrival_seconds`` (D-168). True when the model was not asked for that reason, or gave no answer in time:
        the page reader's pass asks again."""
        from ..core.reference_data import UNASSIGNED
        from .inference import ChatTimeout, suggest_accounts
        from .offline_coder import unit_guessed

        coding = result.coding
        # Lines nothing could code, weak matches included (an account's name: never put in a line on its own, B-463).
        # Each is numbered by its place on the invoice, not its printed line number: those can repeat (a second
        # page that numbers from 1 again), and a suggestion must never land on a line already coded. A line the model
        # gives no account stays blank, its weak match shown as a suggestion on the review screen.
        # A line filled on a guessed business unit (``offline_coder.unit_guessed``, a setting) is asked as a blank one.
        todo = {n: li for n, li in enumerate(coding.line_items, start=1) if li.predicted_gl_code == UNASSIGNED
                or unit_guessed(li.decided_by, li.reasoning_justification)}  # fmt: skip
        hints = getattr(result, "hints", None) or {}
        if not todo:
            return False
        within = (getattr(self, "arrival_seconds", 0.0) or None) if arriving else None
        llm = getattr(getattr(getattr(self, "coder", None), "settings", None), "llm", None)
        server = ""  # the chat model's server in use, with a backup (D-180)
        if within is not None and getattr(llm, "backup_url", ""):
            from .local_llm import serving_llm

            server = serving_llm(llm).base_url
        if within is not None and not ARRIVAL_BREAKER.asks(server):
            log.info("the chat model gave no answer in time to the last arriving invoices: not asked now (D-168); the "
                     "page reader's pass asks again")  # fmt: skip
            _say_on(todo, "The chat model was not asked yet: it gave no answer in time to the last invoices")
            return True
        from .lessons import prompt_lines

        learned = prompt_lines(
            getattr(self, "store", None), coding.vendor_name, gst=coding.gst_hst_registration_number, fields="lines"
        )  # AP's corrections, with its reasons
        if learned:
            history = "\n".join([history, "AP's lessons for this vendor:", *learned]).strip()
        kept = None
        if getattr(self, "store", None) is not None:  # an app pipeline: the page reader's pass asks no question twice
            from ..core.paths import private_dir

            kept = private_dir() / ".cache" / "model_accounts"
        # With whole account strings the model chooses among the accounts offered for each line, never the whole
        # chart (D-212); what it says of a line it gives no account is kept on the line.
        offered = getattr(result, "offered", None) or None
        notes: dict[int, str] = {}
        try:
            picks = suggest_accounts(
                self.coder, coding.vendor_name, [(n, li.description, li.amount) for n, li in todo.items()], history,
                kept=kept, within=within, offered=offered, notes=notes,
            )  # fmt: skip
        except ChatTimeout as exc:  # slow or hung: on arrival, the page reader's pass asks again
            log.info("local model could not suggest accounts in time (%s); left for AP", exc)
            _say_on(todo, f"The chat model was asked and gave no answer in time ({exc})")
            if within is not None:
                ARRIVAL_BREAKER.answered(False, server)
            return within is not None
        except CodingError as exc:  # the chat model isn't running (it is optional): the lines stay for AP
            log.info("local model could not suggest accounts (%s); left for AP", exc)
            refused = isinstance(exc, ModelRefused)  # its address isn't contacted: never asked
            _say_on(
                todo,
                f"The chat model wasn't asked: {exc}"
                if refused
                else f"The chat model was asked and gave no answer ({exc})",
            )
            if within is not None:
                ARRIVAL_BREAKER.answered(None, server)
            return False
        except Exception as exc:  # the model is an extra here: the invoice is already read and checked
            log.warning("local model could not suggest accounts (%s); left for AP", exc)
            _say_on(todo, f"The chat model was asked and gave no answer ({exc})")
            if within is not None:
                ARRIVAL_BREAKER.answered(None, server)
            return False
        if within is not None:
            ARRIVAL_BREAKER.answered(True, server)
        model = getattr(self.coder, "_local_model", "") or "local model"
        for n, (gl, cc, reason) in picks.items():
            li = todo.get(n)
            if li is None:
                continue
            li.predicted_gl_code = gl
            if cc:
                li.predicted_cost_center = cc
            why = f"{MODEL_SUGGESTED}: {reason}" if reason else MODEL_SUGGESTED
            hint = hints.get(n)
            if hint == gl:
                why += " (the account's name matches the line too)"
            elif hint:
                why += f" (the account's name pointed to {hint} instead)"
            li.reasoning_justification = why
            li.decided_by = decided("model", model=model)  # a guess: a person checks it
        _say_on({n: li for n, li in todo.items() if n not in picks}, notes)
        result.model = f"local reader + {model}"
        return False

    def _model_reading(self, path: Path, sha256: str | None = None) -> dict[str, Any] | None:
        """The chat model's own reading of the header from the page images (``inference.read_header``), when the model
        loaded in LM Studio can see pages (Qwen 3.5 can). Asked once per file and model: kept in the data folder
        (``.cache/model_reading``), by the file's SHA-256 (``sha256``, else read). Never fatal: without it the invoice
        is read as before."""
        import hashlib

        from ..core.paths import private_dir, prune_kept
        from .inference import read_header

        try:
            model = self.coder._prepare_local()
            if not self.coder.profile.supports_vision:
                return None
        except Exception as exc:  # the chat model is optional: not answering, the invoice is read without it
            log.info("%s: the chat model can't read the page (%s)", path.name, exc)
            return None
        try:
            digest = sha256 or hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None
        slug = re.sub(r"[^a-z0-9._-]+", "-", model.lower()).strip("-")[:60]
        # The prompt's version: a reading kept under an earlier one is asked again (v2: what the invoice number and date
        # are not, B-3734).
        kept = private_dir() / ".cache" / "model_reading" / f"{digest}-{slug}-v2.json"
        try:
            values = json.loads(kept.read_text(encoding="utf-8"))
            if isinstance(values, dict):
                return values
        except (OSError, ValueError):
            pass
        try:
            # The header on the first page, and the totals on the LAST one (B-2216).
            values = read_header(self.coder, render_first_and_last(path, HEADER_PAGES))
        except Exception as exc:  # an extra reader: never fatal
            log.warning("%s: the chat model could not read the header (%s)", path.name, exc)
            return None
        try:
            kept.parent.mkdir(parents=True, exist_ok=True)
            part = kept.with_suffix(".part")
            part.write_text(json.dumps(values), encoding="utf-8")
            part.replace(kept)
        except OSError:
            pass
        else:
            prune_kept(kept.parent, kept)  # by age and size (D-171)
        return values

    def _reads_locally(self, path: Path) -> bool:
        """Read the file on this computer: no Document Intelligence client handed in, and its endpoint unset or the
        internet not allowed (this offline build). Text files are read as they are either way."""
        from ..ops.offline import internet_allowed

        ex = self.extractor
        return (
            path.suffix.lower() not in TEXT_EXTENSIONS
            and isinstance(ex, DocumentExtractor)
            and ex._client is None
            and (not ex.settings.endpoint or not internet_allowed())
        )

    def _images(self, path: Path) -> list[Any] | None:
        """Page images for a coder that looks at them (Azure OpenAI with AP_VISION, a client handed in): rendered only
        then, never for the local readers, which read the page's text."""
        wants_images = getattr(self.coder, "wants_images", lambda: self.settings.engine.vision)
        if path.suffix.lower() in TEXT_EXTENSIONS or not wants_images():
            return None
        try:
            return render_page_images(path, self.settings.engine.vision_max_pages)
        except Exception as exc:  # vision is an extra; the text extraction is enough to code
            log.warning("%s: could not render page images (%s); coding from text only", path.name, exc)
            return None

    def process(
        self, path: str | Path, page_text: list[str] | None = None, save: bool = True, invoice_id: int | None = None,
        pages_read: int | None = None, sha256: str | None = None,
    ) -> PipelineResult:  # fmt: skip
        """``_process``, with each scanned page's OCR kept in the data folder (``.cache/ocr``) for an app pipeline (one
        with a store): an invoice is read on arrival, with its supplier's template, and again once the page reader has
        read it, and its pages are OCR'd once. Its fifty-odd calls on the database share one connection. ``sha256``:
        the file's, as the import queue read it (the file is hashed once, D-168)."""
        from ..capture.layout import ocr_cache

        folder = None
        if self.store is not None:
            from ..core.paths import private_dir

            folder = private_dir() / ".cache" / "ocr"
        with ocr_cache(folder), self.store.session() if self.store is not None else contextlib.nullcontext():
            return self._process(path, page_text, save, invoice_id, pages_read, sha256)

    def _process(
        self, path: str | Path, page_text: list[str] | None = None, save: bool = True, invoice_id: int | None = None,
        pages_read: int | None = None, sha256: str | None = None,
    ) -> PipelineResult:  # fmt: skip
        """Read, code and check one invoice, and save it to the review queue (``save``). ``page_text``: the page
        reader's reading of each page (OvisOCR2), read as one more independent reader. ``invoice_id``: the invoice is
        already in the store as this row (read again by the page reader), so the checks against other invoices
        (duplicate, vendor history, purchase order) leave it out instead of finding it against itself.
        ``pages_read``: the pages the page reader really read (a page it wrote nothing real for is in ``page_text``,
        blank, but was not read); all of ``page_text`` when not given.

        Every file is read the same way: a PDF's text layer where its page has one, local OCR (two engines) for a scan
        or a photo, a text file as it is; the same readers and checks, then coded from AP's history. A document the
        page reader hasn't read yet (``page_text`` None) is never approved without a person: it is queued for the
        page reader, which decides that once it has read it."""
        result = PipelineResult(source=Path(path), sha256=sha256)
        text_file = result.source.suffix.lower() in TEXT_EXTENSIONS
        # (capture, supplier key, profile) when read without AI: kept even if a later step of the reading fails
        captured: dict[str, tuple[Any, str, Any]] = {}
        receipts = self._receipts(result.source, sha256, invoice_id)
        try:
            if receipts:
                self._read_claim(result, receipts, page_text, invoice_id)
            else:
                self._read_and_code(result, page_text, invoice_id, text_file, captured)
        except CannotRead as exc:  # no OCR or photo add-on, no pages, a web page: said plainly, never an empty reading
            log.warning("%s: %s", result.source.name, exc)
            result.error = str(exc)
        except Exception as exc:  # one bad invoice must not stop a batch
            result.error = file_error(exc, result.source)
            if result.error:  # the file's own fault: one line in the window, as on the page
                log.warning("%s", result.error)
                log.debug("%s: the error as it was raised", result.source.name, exc_info=True)
            else:
                log.exception("Failed to process %s", result.source)
                result.error = plain_error(exc, result.source)
        if receipts:  # each receipt was read on its own: no capture of the whole, and a person approves it
            azure, reviewer_plan = azure_check.Plan(), verifier.Plan()
        else:
            azure, reviewer_plan = self._checks_after_coding(result, captured.get("local"), page_text, invoice_id,
                                                             pages_read, text_file)  # fmt: skip
        self._save_and_queue(result, save, invoice_id, azure, reviewer_plan)
        if save and result.invoice_id and (result.original or result.source != Path(path)):
            self._note_own_file(result.source)
        return result

    def _receipts(self, path: Path, sha256: str | None, invoice_id: int | None) -> list[dict[str, Any]]:
        """The files joined in this document when they are the receipts of one expense claim (``intake/joined.py``,
        D-216: ``Store.joined_files``); [] for any other file."""
        if self.store is None or path.suffix.lower() != ".pdf":
            return []
        if invoice_id is not None:
            files = self.store.joined_files(invoice_id=invoice_id)
        else:
            try:
                files = self.store.joined_files(sha256 or hashlib.sha256(path.read_bytes()).hexdigest())
            except OSError:  # gone or locked: the reading says so
                return []
        return files if files and files[0]["kind"] == CLAIM else []

    def _read_claim(self, result: PipelineResult, files: list[dict[str, Any]], page_text: list[str] | None,
                    invoice_id: int | None) -> None:  # fmt: skip
        """The receipts of one expense claim (``files``, joined in this document): each one's pages read and coded on
        their own as an invoice is (``_read_and_code``; of ``page_text``, its own pages), then one voucher of them
        (``coding.claim.claim_coding``) checked as any invoice is. A receipt that can't be read is named in a
        finding, and the others are still read."""
        from ..coding.claim import Receipt, claim_coding, tax_area
        from ..intake.joined import pages_of

        _check_pdf(result.source)
        receipts, read = [], []
        with tempfile.TemporaryDirectory() as work:
            for f in files:
                first, pages = f["first_page"], f["pages"]
                target = Path(work) / str(f["position"]) / Path(f["name"]).with_suffix(".pdf").name
                target.parent.mkdir()
                one = PipelineResult(source=pages_of(result.source, first, pages, target))
                own_text = None if page_text is None else page_text[first - 1 : first - 1 + pages]
                try:
                    self._read_and_code(one, own_text, None, False, {})
                    receipts.append(Receipt(f["name"], one.coding.coding))
                    read.append(one)
                except Exception as exc:  # noqa: BLE001 - one receipt that can't be read must not lose the others
                    log.warning("%s: %s could not be read (%s)", result.source.name, f["name"], exc)
                    said = str(exc) if isinstance(exc, CannotRead) else plain_error(exc, target)
                    receipts.append(Receipt(f["name"], None, said.rstrip(".")))
        coding, notes = claim_coding(receipts, self.reference.tax, self.reference.cost_centers is not None)
        # the tax area of each receipt in the total: two of them are one voucher a tax area for JD Edwards (B-2288)
        taxes = [tax_area(r.coding.tax_lines) if r.coding is not None and not note else ""
                 for r, note in zip(receipts, notes, strict=True)]  # fmt: skip
        result.extraction = ExtractionResult(
            source=str(result.source), model_id=read[0].extraction.model_id if read else "",
            content="\n\n".join(f"## {r.source.name}\n\n{r.extraction.content}" for r in read),
            page_count=sum(f["pages"] for f in files),
            mean_word_confidence=min((r.extraction.mean_word_confidence for r in read
                                      if r.extraction.mean_word_confidence is not None), default=None),
        )  # fmt: skip
        result.coding = CodingResult(coding, "", read[0].coding.model if read else "")
        result.chat_deferred = any(r.chat_deferred for r in read)
        for step in ("extraction", "inference"):
            result.timings[step] = sum(r.timings.get(step, 0.0) for r in read)
        self.store.note_joined_files(files[0]["joined"], notes, taxes)
        result.output, result.report = finalise_coding(coding, self.reference, self.settings, result.extraction,
                                                       store=self.store, exclude_invoice_id=invoice_id)  # fmt: skip
        if invoice_id is None:  # (read again, ``finalise_coding`` finds the invoice's files itself)
            said = [{**f, "note": note, "tax": tax} for f, note, tax in zip(files, notes, taxes, strict=True)]
            claim_findings(result.report, said, coding)

    def _note_reading(self, sha256: str | None, path: Path, seen: os.stat_result | None = None) -> None:
        """A file AP Coder writes in the invoices folder while it reads the one in line (the PDF made from a picture,
        pages turned upright: ``seen``, as written, before it takes its name; a file renamed to the kind it is): noted
        as read with the content of the one in line (``sha256``, as the import queue read it), so until its invoice is
        stored (``_note_own_file``) a pick-up neither lists it nor puts it in line as a new file, to be read twice
        (B-2978)."""
        if self.store is None or not sha256:
            return
        with contextlib.suppress(OSError):  # gone meanwhile: nothing to list
            seen = seen or path.stat()
            self.store.note_files([(str(path.parent.resolve() / path.name), seen.st_size, seen.st_mtime_ns, sha256)])

    def _note_own_file(self, path: Path) -> None:
        """The file stored is one AP Coder wrote in the invoices folder itself (the PDF made from a picture, a file
        renamed to the kind it is, pages turned upright): kept as read by the pick-up, which read the file as it
        came, so the import page does not list AP Coder's own file as a new one (B-2098)."""
        from ..core.store.folder import read_file

        with contextlib.suppress(OSError):  # gone meanwhile: nothing to list
            self.store.note_files([read_file(path)])

    def _read_and_code(self, result: PipelineResult, page_text: list[str] | None, invoice_id: int | None,
                       text_file: bool, captured: dict[str, tuple[Any, str, Any]]) -> None:  # fmt: skip
        """Read the invoice (``result.extraction``), code it (``result.coding``, AP's fixed rules applied) and check
        it (``result.output``, ``result.report``). ``captured["local"]``: the capture (with its supplier key and
        profile) when the local readers read it (the chat model's coding is read against the page afterwards)."""
        came_in, noted = result.source, functools.partial(self._note_reading, result.sha256)  # (as the queue read it)
        # A photo or a scanned picture coming in is made a PDF first; one stored as a picture by an older version
        # (read again by the page reader) stays where the database has it.
        path = result.source = _as_pdf(came_in, result, convert=invoice_id is None, noted=noted)
        if path != came_in:  # (renamed to the kind it is)
            noted(path)
        _check_pdf(path)
        t0 = time.perf_counter()
        layout = None
        if self._reads_locally(path):  # offline: the page's text layer, or local OCR for a scan
            from ..capture import build_layout
            from .offline_coder import local_extraction

            # Azure's words, once it read the invoice and while it is on, for a page OCR can't read (D-245).
            layout = build_layout(path, di_raw=azure_check.kept_reading(self.store, path, result.sha256))
            if invoice_id is None and any(page.turn for page in layout.pages):
                path = result.source = _upright(path, layout, result, noted=noted)
            result.extraction = local_extraction(path, layout)
        else:
            result.extraction = self.extractor.extract(path)
        result.timings["extraction"] = time.perf_counter() - t0

        # Reviewer history relevant to this document (immediate learning).
        vendor_hint = (result.extraction.invoice_fields.get("VendorName") or {}).get("value")
        feedback = self.store.learning_rows(vendor_hint) if self.store is not None else []
        examples = select_examples(feedback, result.extraction.content, vendor_hint)
        result.history_examples = len(examples)
        history_text = format_examples(examples, self.reference.cost_centers is not None, self._account_names())

        # Read again (the page reader): as of the day it came in, which settles a 03/04/2026 the page leaves open.
        received = None
        if invoice_id is not None and self.store is not None:
            from ..coding.bulk import _received_on

            stored = self.store.get_invoice(invoice_id) or {}
            received = _received_on(stored)
            result.sha256 = result.sha256 or stored.get("file_sha256")
        t1 = time.perf_counter()
        provider = getattr(self.coder, "provider", "")
        if provider in ("off", "local"):
            feedback = self._code_locally(result, path, layout, page_text, feedback, history_text, text_file,
                                          captured, received)  # fmt: skip
        else:
            result.coding = self.coder.code(result.extraction, self._images(path), history_text)
            _mark_chat_accounts(result.coding.coding)
            _model_line_taxes(result.coding.coding, result.extraction.content if result.extraction else "",
                              feedback)  # fmt: skip
        result.timings["inference"] = time.perf_counter() - t1
        if self.store is not None:  # fixed coding rules set by AP win over the AI
            coded, result.rules_applied = apply_rules(result.coding.coding, self.store.coding_rules())
            result.coding.coding = coded
        _exempt_by_supplier(result.coding.coding, self.reference, self.store)  # (as it is read only: D-410)

        result.output, result.report = finalise_coding(
            result.coding.coding,
            self.reference,
            self.settings,
            result.extraction,
            store=self.store,
            exclude_invoice_id=invoice_id,
            feedback=feedback,
            received=received,
        )
        if _cut_off(path):  # what is there is read and shown; the person is told part may be missing
            result.report.issues.append(Issue(WARNING, CUT_OFF, CUT_OFF_TEXT.format(name=path.name)))

    def _code_locally(self, result: PipelineResult, path: Path, layout: Any, page_text: list[str] | None,
                      feedback: list[Any], history_text: str, text_file: bool,
                      captured: dict[str, tuple[Any, str, Any]],
                      received: dt.date | None = None) -> list[Any]:  # fmt: skip
        """The local readers' header, lines and taxes (they read invoices better than a small model), each line coded
        from what AP approved before; the chat model suggests the lines left over when it answers. A text file is read
        by the same rule reader, its text taken as exact. The capture goes in ``captured``; returns the vendor's
        feedback. ``received``: the day it came in, when it is read again (default today)."""
        from .offline_coder import code_from_capture, read_invoice, text_layout

        provider = getattr(self.coder, "provider", "")
        if layout is None and text_file:
            layout = text_layout(result.extraction.content)
        # Once the page reader has read the pages (in the background), the chat model reads the header from the page
        # images too, when it can see pages: one more independent reader of every field.
        model_values = self._model_reading(path, result.sha256) if page_text is not None and provider == "local" \
            else None  # fmt: skip
        if model_values:  # its trust decides whether anything is approved without a person (D-180)
            result.header_model = getattr(self.coder, "_local_model", "")
        # Azure Document Intelligence's reading, kept once it read the invoice, while an Admin has it on (D-245).
        di_raw = None if text_file else azure_check.kept_reading(self.store, path, result.sha256)
        local = captured["local"] = read_invoice(path, self.store, layout=layout, page_text=page_text,
                                                 ai_values=model_values, today=received, di_raw=di_raw)  # fmt: skip
        vendor = local[0].fields.get("vendor_name")
        if vendor is not None and vendor.value:
            # The vendor is known now: its lessons, past the cap too, and its examples for the chat model, even when
            # its name is not on the page as AP's history has it ("&" for "and", B-600).
            if self.store is not None:
                feedback = self.store.learning_rows(str(vendor.value))
            examples = select_examples(feedback, result.extraction.content, str(vendor.value))
            result.history_examples = len(examples)
            history_text = format_examples(examples, self.reference.cost_centers is not None, self._account_names())
        # A weak match (an account's name) is never put in the line: it is left blank, suggested on the review
        # screen, and the chat model is asked about it when it answers (B-463).
        result.coding = code_from_capture(
            local[0], self.reference, feedback, self.store, text=result.extraction.content, layout=layout
        )  # fmt: skip
        if provider == "local":
            result.chat_deferred = self._local_accounts(result.coding, history_text, arriving=page_text is None)
        return feedback

    def _checks_after_coding(self, result: PipelineResult, captured: tuple[Any, str, Any] | None,
                             page_text: list[str] | None, invoice_id: int | None, pages_read: int | None,
                             text_file: bool) -> tuple[Any, Any]:  # fmt: skip
        """The capture against the coding, the review issues it raises, and whether the invoice may skip review
        (``result.autonomy``), held for the Azure check and the AI reviewer. Returns their plans."""
        path = result.source
        azure = azure_check.Plan()
        reviewer_plan = verifier.Plan()
        if result.output is None:
            return azure, reviewer_plan
        try:
            t2 = time.perf_counter()
            if captured is not None:  # already read (no AI model): the capture is the proposal itself
                result.capture, key, profile = captured
            else:
                result.capture, key, profile = capture_invoice(
                    path, result.output, store=self.store, page_text=page_text,
                    di_raw=result.extraction.raw if result.extraction else None,
                )  # fmt: skip
            result.timings["capture"] = time.perf_counter() - t2
            if result.capture is not None and result.report is not None:
                for severity, code, message in review_issues(
                    result.capture, result.output.get("currency"), assumed_date=result.output.get("invoice_date")
                ):
                    result.report.issues.append(Issue(severity, code, message))
                # The optional Azure check (off unless turned on): a check already done is folded in again (read
                # again by the page reader); otherwise whether it goes in line, and waits for it.
                azure = azure_check.prepare(self.store, self.settings, invoice_id, result.capture, result.report, path)
                # Not read by the page reader yet: it will be (queued below), and decides then.
                awaiting = page_text is None and not text_file
                read = None if page_text is None else len(page_text)  # it stops at AP_PAGE_READER_MAX_PAGES
                if read is not None and pages_read is not None:
                    read = min(read, pages_read)
                result.autonomy = autonomy_decision(self.store, key, profile, result.capture, result.report, path,
                                                    output=result.output, awaiting_page_reader=awaiting,
                                                    pages_read=read)  # fmt: skip
                result.autonomy = azure_check.hold(result.autonomy, azure)
                # The AI reviewer (on by default): every invoice goes in line, and none is approved without a person
                # until it agrees.
                reviewer_plan = verifier.prepare(self.store, result.autonomy)
                result.autonomy = verifier.hold(result.autonomy, reviewer_plan)
        except Exception:  # one bad invoice must not stop a batch: saved for a person, never touchless
            log.exception("Checks after coding failed for %s", path)
            result.autonomy = {}
        return azure, reviewer_plan

    def _save_and_queue(self, result: PipelineResult, save: bool, invoice_id: int | None, azure: Any,
                        reviewer_plan: Any) -> None:  # fmt: skip
        """Saved to the review queue (``save``) with its capture; queued for the Azure check, the AI reviewer and the
        page reader; approved by AP Coder on its own when its supplier is touchless and nothing holds it back."""
        if self.store is None:
            return
        path = result.source
        if not save and invoice_id:  # read again (the page reader): same invoice
            azure_check.queue(self.store, invoice_id, azure)
            verifier.queue(self.store, invoice_id, reviewer_plan, held=bool(result.autonomy.get("verifier_hold")))
        if not save:
            return
        try:
            result.invoice_id = self.store.add_invoice(
                path,
                result.output,
                result.report.to_dict() if result.report else None,
                extraction_md=result.extraction.content if result.extraction else "",
                meta=_meta(result),
                error=result.error,
                original_sha256=(result.original or {}).get("sha256"),
                sha256=result.sha256,
            )
            if result.capture is not None:
                self.store.save_capture(result.invoice_id, result.capture.to_dict())
            self.store.joined_read(result.invoice_id)  # who joined its files is in its history (B-2284)
            azure_check.queue(self.store, result.invoice_id, azure)
            verifier.queue(self.store, result.invoice_id, reviewer_plan,
                           held=bool(result.autonomy.get("verifier_hold")))  # fmt: skip
            if result.autonomy.get("auto") and result.output is not None:
                self.store.approve_invoice(result.invoice_id, result.output, AUTONOMOUS_REVIEWER, login="ap-coder")
            elif result.output is not None:  # the page reader reads every page of it in the background
                from .page_worker import queue_new_invoice, skip_new_invoice, skip_reason

                why = skip_reason(self.settings, result.capture, result.autonomy, path)  # (server: D-111)
                why = "" if result.chat_deferred else why  # its pass asks the chat model again (D-168)
                if not why or not skip_new_invoice(self.store, result.invoice_id, result.capture.page_count, why):
                    touchless = result.autonomy.get("reason") == WAITING_FOR_PAGE_READER  # read first (D-171)
                    queue_new_invoice(self.store, result.invoice_id, path, touchless=touchless)
        except ClaimLost as exc:  # another reader took the file after this one stalled past its lease: it stores it
            log.warning("%s", exc)
            result.error = result.error or str(exc)
        except Exception as exc:  # a file that cannot be saved (locked, gone) must not stop the batch
            log.exception("Could not save %s", path)
            result.error = result.error or f"not saved: {type(exc).__name__}: {exc}"

    def process_many(
        self,
        paths: list[Path],
        workers: int = 1,
        on_result: Callable[[int, PipelineResult], None] | None = None,
    ) -> list[PipelineResult]:
        """Process several invoices; results come back in input order.

        ``on_result(index, result)`` is called as each one finishes, so outputs can be saved
        straight away (an interrupted batch keeps everything finished so far).
        """
        results: list[PipelineResult | None] = [None] * len(paths)

        def done(i: int, result: PipelineResult) -> None:
            results[i] = result
            if on_result is not None:
                on_result(i, result)

        if workers <= 1 or len(paths) <= 1:
            for i, p in enumerate(paths):
                done(i, self.process(p))
            return [r for r in results if r is not None]
        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            # each file in a copy of the caller's context: who started the run, for the events (B-130); never a
            # page's brief wait for a report's answer (B-2063)
            futures = {pool.submit(anywhere_in(contextvars.copy_context()).run, self.process, p): i
                       for i, p in enumerate(paths)}  # fmt: skip
            for future in as_completed(futures):
                done(futures[future], future.result())
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown()
        return [r for r in results if r is not None]


def _as_pdf(path: Path, result: PipelineResult, convert: bool = True, noted: Any = None) -> Path:
    """The PDF to read. A file coming in (``convert``) named as another kind is renamed to what it is
    (``intake.as_its_kind``), and a picture (JPEG, PNG, HEIC, TIFF, BMP, WEBP, GIF) is made into one, the picture
    kept in ``originals/`` (``intake.to_pdf``, ``noted`` told of it); a PDF made from a picture before says which
    (``result.original``)."""
    from ..intake import pictures as intake

    if convert and path.suffix.lower() not in TEXT_EXTENSIONS:  # a PDF named .jpg, a PNG named .pdf: what it is
        path = result.source = intake.as_its_kind(path)
    if intake.is_image(path) and convert:
        converted = intake.to_pdf(path, noted=noted)
        result.original = {"file": path.name, "kept": str(converted.original), "sha256": converted.sha256,
                           "pages": converted.pages}  # fmt: skip
        log.info("%s: made into %s (the picture is kept in %s)", path.name, converted.pdf.name, converted.original)
        result.sha256 = None  # the PDF made is another file: hashed as it is saved
        return converted.pdf
    if path.suffix.lower() == ".pdf":
        note = intake.original_of(path)
        if note:
            kept = path.parent / str(note.get("kept") or "")
            result.original = {"file": note.get("original"), "kept": str(kept), "sha256": note.get("sha256")}
    return path


def _upright(path: Path, layout: Any, result: PipelineResult, noted: Any = None) -> Path:
    """A PDF with pages scanned sideways or upside down, shown upright (``intake.turn_upright``): the words OCR read
    on the upright pages are where the review screen shows them. Left as it is when it can't be written."""
    from ..intake import pictures as intake

    turns = {page.number: page.turn for page in layout.pages if page.turn}
    try:
        turned = intake.turn_upright(path, turns, noted=noted)
    except Exception as exc:  # a locked or damaged file: read all the same, shown as it was scanned
        log.warning("%s: pages scanned turned not set upright (%s)", path.name, exc)
        return path
    for page in layout.pages:
        page.turn = 0  # the page now shows as it was read
    if turned is not None:
        result.original = {"file": path.name, "kept": str(turned.original), "sha256": turned.sha256,
                           "pages": turned.pages}  # fmt: skip
        result.sha256 = None  # written again upright: hashed as it is saved
    log.info("%s: pages %s were scanned turned and are now shown upright", path.name, sorted(turns))
    return path


def output_stems(paths: list[Path]) -> list[str]:
    """One output name per input. Same-named files from different folders (e.g. two vendors'
    ``Invoice.pdf``) get ``_2``, ``_3``... so their results don't overwrite each other."""
    taken = {p.stem.lower() for p in paths}  # a file's own name stays its own (c/Invoice_2.pdf keeps Invoice_2)
    first: set[str] = set()
    stems = []
    for p in paths:
        key = p.stem.lower()
        if key not in first:
            first.add(key)
            stems.append(p.stem)
            continue
        n = 2
        while f"{key}_{n}" in taken:
            n += 1
        taken.add(f"{key}_{n}")
        stems.append(f"{p.stem}_{n}")
    return stems


def write_outputs(
    result: PipelineResult, out_dir: str | Path, save_extraction: bool = True, stem: str | None = None
) -> list[Path]:
    """Persist ``<stem>.json`` (target schema only), ``<stem>.validation.json`` and ``<stem>.extraction.md``."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = stem or result.source.stem
    written: list[Path] = []

    if result.output is not None:
        p = out_dir / f"{stem}.json"
        p.write_text(json.dumps(result.output, indent=2, ensure_ascii=False), encoding="utf-8")
        written.append(p)

    meta = _meta(result)
    if result.report:
        meta["validation"] = result.report.to_dict()

    p = out_dir / f"{stem}.validation.json"
    p.write_text(json.dumps(meta, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    written.append(p)

    if save_extraction and result.extraction and result.extraction.model_id != "pre-extracted":
        p = out_dir / f"{stem}.extraction.md"
        p.write_text(result.extraction.content, encoding="utf-8")
        written.append(p)
    return written


def _meta(result: PipelineResult) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "source": str(result.source),
        "status": "ok" if result.ok else "failed",
        "error": result.error,
        "timings_seconds": {k: round(v, 3) for k, v in result.timings.items()},
    }
    if result.rules_applied:
        meta["rules_applied"] = result.rules_applied
    if result.extraction:
        meta["extraction"] = {
            "model_id": result.extraction.model_id,
            "page_count": result.extraction.page_count,
            "table_count": result.extraction.table_count,
            "mean_word_confidence": result.extraction.mean_word_confidence,
            "low_confidence_word_count": result.extraction.low_confidence_word_count,
            "invoice_fields": result.extraction.invoice_fields,
            **({"progress": result.extraction.progress} if result.extraction.progress else {}),
        }
    if result.coding:
        meta["inference"] = {
            "model": result.coding.model,
            "attempts": result.coding.attempts,
            "images_attached": result.coding.images_attached,
            "usage": result.coding.usage,
        }
    meta["history_examples"] = result.history_examples
    if result.original:
        meta["original"] = result.original
    if result.capture is not None:
        meta["capture"] = {
            "status_counts": result.capture.status_counts(),
            "layout": result.capture.layout_source,
            **{k: v for k, v in result.autonomy.items() if v not in ("", None)},
        }
    if result.chat_deferred:  # asked again where no page read will ask (``Store.take_chat_deferred``, B-1765)
        meta["chat_deferred"] = True
    return meta
