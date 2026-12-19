"""Sales-tax return support: the GST/HST and QST paid to vendors that can be claimed back for a period.

* Input tax credits (ITCs): GST and HST on approved invoices dated in the period, where it was posted recoverable
  (to the tax account, not into the lines) when the invoice was approved; as the tax setup treats it today for an
  invoice whose posting lines were not kept (D-238)
* Input tax refunds (ITRs): the same for Quebec's QST
* Claims at risk: tax claimed on an invoice of $100 or more ($30 before April 20, 2021) that shows no valid GST/HST
  (or QST) registration number (a documentary requirement for the claim; a GST/HST number failing the CRA's check
  digit is not a valid one), tax in a foreign currency (the return
  is in Canadian dollars), and approved invoices not exported to the ERP yet (the ERP's receivable will
  not match)

Credit notes reduce the claim. Invoices still in review or waiting for a second approval are counted
separately, not claimed. On meals and entertainment only half the tax is claimed (ITA s.67.1, ETA s.236 and Quebec's
QST Act alike, D-90): the other half was expensed with the line when the invoice was approved, and the report says so.

Entry points: ``build`` (the claims of a period, a ``Report``) and ``to_csv``; ``self_assessment`` and
``self_assessment_csv``; ``tax_facts`` and ``self_assessment_facts`` are what the invoices' summary keeps (D-110).
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
from collections import defaultdict
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from ..core.safe import csv_row
from ..core.schema import COMPANY_TAX, FROM_VENDOR_LIST, PLACE_OF_SUPPLY, InvoiceCoding
from ..core.store import APPROVED, PARKED, PENDING, REVIEW, Store
from ..core.store.summary import broken, computed
from .money import half_up, nil, times
from .tax import (
    DEFAULT_TREATMENTS,
    RECOVERABLE,
    TIPS_UNTAXED,
    TaxRateTable,
    TaxSetup,
    TaxTreatment,
    currency_places,
    gst_check_digit_ok,
    place_of_supply,
    regime_on,
    valid_gst_number,
    valid_qst_number,
)

ITC, ITR = "GST/HST input tax credits (ITCs)", "QST input tax refunds (ITRs)"
GROUPS = {"GST": ITC, "HST": ITC, "QST": ITR}
# Below this total, no registration number is required on the invoice: $100 for invoices dated from 2021-04-20, $30
# before (Input Tax Credit Information (GST/HST) Regulations s.3, amended by S.C. 2024, c. 15 (Bill C-59), s.142,
# deemed in force on April 20, 2021 by its s.142(4); Quebec's QST rules follow the same amounts). From $500 ($150
# before) more is required (the recipient's name, the terms of payment, a description of each supply), which this
# report does not check. Source: CRA, "Input tax credits – Documents required" (GST/HST Memorandum 8.4, "Documentary
# Requirements for Claiming Input Tax Credits"), checked 2026-10; the date from S.C. 2024, c. 15, checked 2026-12.
DOCUMENT_THRESHOLD = 100.0
DOCUMENT_THRESHOLD_BEFORE_2021 = 30.0
DOCUMENT_THRESHOLD_FROM = "2021-04-20"


def document_threshold(invoice_date: str) -> float:
    """The invoice total from which the supplier's registration number is needed to claim the tax."""
    return DOCUMENT_THRESHOLD if str(invoice_date or "") >= DOCUMENT_THRESHOLD_FROM else DOCUMENT_THRESHOLD_BEFORE_2021


NO_GST_NUMBER = "No valid GST/HST number"
GST_NOT_PRINTED = "GST/HST number not printed on the invoice (from the vendor list)"
QST_NOT_PRINTED = "QST number not printed on the invoice (from the vendor list)"
NO_QST_NUMBER = "No valid QST number"
GST_CHECK_DIGIT = "GST/HST number fails the CRA check digit"
FOREIGN = "Foreign currency: convert to CAD"
NOT_EXPORTED = "Not exported yet"
# Half the tax on meals and entertainment is not claimable (D-90): a reason the claim is less than the tax, not a risk.
MEALS = "Meals & entertainment: 50% of the tax claimable"
MEALS_WHY = (
    "Only 50% of the GST/HST and QST paid on meals and entertainment is claimable (Income Tax Act s.67.1, Excise Tax "
    "Act s.236, and Quebec's QST Act alike): the other 50% was expensed with the meal when the invoice was approved. "
    "The ITC total above is already net of it: report it as is on line 106 of the GST/HST return, with no add-back "
    "for these meals on line 104 at year end."
)
# Tax charged in error (B-925): only the tax properly payable is claimable (ETA s.169); what was charged too much is
# recovered from the vendor (s.232: a credit note), not claimed. From the findings still open when it was approved.
WRONG_RATE = (
    "Tax charged at the wrong rate: claim the tax at the right rate, never more than was charged (ETA s.169); recover "
    "the excess from the vendor (credit note, ETA s.232)"
)
NOT_PAYABLE = (
    "Tax charged that isn't payable here (HST where GST applies: claim the GST part only; GST beside the HST: claim "
    "the HST only), or get a corrected invoice (ETA s.169)"
)
TAX_WRONG = "Tax doesn't match the rate on the lines: claim only the tax properly charged, or get a corrected invoice"
ELECTED = (
    "Tax charged by a supplier in a closely related election with you (ETA s.156; the QST's: form FP-4616-V): not "
    "payable, so not claimable; get a corrected invoice"
)
CHARGED_IN_ERROR = {"TAX_RATE_NONSTANDARD": WRONG_RATE, "ITC_AT_RISK": NOT_PAYABLE, "TAX_CALC_MISMATCH": TAX_WRONG,
                    "INTERCOMPANY_TAX_NOT_PAYABLE": ELECTED}  # fmt: skip
RISKS = {NO_GST_NUMBER, NO_QST_NUMBER, GST_CHECK_DIGIT, GST_NOT_PRINTED, QST_NOT_PRINTED, FOREIGN,
         *CHARGED_IN_ERROR.values()}  # fmt: skip


@dataclass
class Claim:
    invoice_id: int
    vendor: str
    invoice_number: str
    invoice_date: str
    currency: str
    grand_total: float
    tax_type: str
    province: str
    rate: float
    amount: float
    registration: str
    issues: list[str] = field(default_factory=list)
    meals: float = 0.0  # the tax on meals not claimed (D-90): ``amount`` is what is claimed

    @property
    def group(self) -> str:
        return GROUPS[self.tax_type]


@dataclass
class Report:
    start: dt.date
    end: dt.date
    claims: list[Claim]
    not_approved: int  # invoices dated in the period still in review, parked or waiting for a second approval
    not_recoverable: list[str]  # tax types the setup expenses instead of claiming

    def totals(self) -> dict[str, dict[str, float]]:
        """{ITC / ITR: {currency: total}}."""
        out: dict[str, dict[str, float]] = {ITC: {}, ITR: {}}
        for c in self.claims:
            out[c.group][c.currency] = round(out[c.group].get(c.currency, 0.0) + c.amount, 2)
        return out

    def by_type(self) -> list[tuple[str, str, float, str, float]]:
        """(tax type, province, rate, currency, total) for each rate claimed."""
        totals: dict[tuple[str, str, float, str], float] = defaultdict(float)
        for c in self.claims:
            totals[(c.tax_type, c.province, c.rate, c.currency)] += c.amount
        return [(t, p, r, cur, round(v, 2)) for (t, p, r, cur), v in sorted(totals.items())]

    def meals_totals(self) -> dict[str, dict[str, float]]:
        """{"GST/HST" / "QST": {currency: the tax on meals and entertainment not claimed}}, only the taxes that have
        some, each currency apart (B-870), as ``totals``."""
        out: dict[str, dict[str, float]] = {}
        for c in self.claims:
            if c.meals:
                by = out.setdefault("QST" if c.tax_type == "QST" else "GST/HST", {})
                by[c.currency] = round(by.get(c.currency, 0.0) + c.meals, 2)
        return out

    def at_risk(self) -> list[Claim]:
        """Claims to check before filing (not exporting to the ERP yet is only a reconciliation note)."""
        return [c for c in self.claims if set(c.issues) & RISKS]


def _registration_issue(tax_type: str, doc: dict[str, Any]) -> tuple[str, str]:
    """(the number on the invoice, the issue when it is missing or invalid). A number the review screen filled from
    the vendor list is not on the invoice (D-65): the claim needs it printed there."""
    filled = set(doc.get(FROM_VENDOR_LIST) or [])
    if tax_type == "QST":
        number = str(doc.get("qst_registration_number") or "")
        if valid_qst_number(number) and "qst_registration_number" in filled:
            return number, QST_NOT_PRINTED
        return number, "" if valid_qst_number(number) else NO_QST_NUMBER
    number = str(doc.get("gst_hst_registration_number") or "")
    if not valid_gst_number(number):
        return number, NO_GST_NUMBER
    if not gst_check_digit_ok(number):
        return number, GST_CHECK_DIGIT
    return number, GST_NOT_PRINTED if "gst_hst_registration_number" in filled else ""


def supply_setup(store: Store, rates: TaxRateTable | None = None) -> TaxSetup:
    """What the place of supply needs from Settings → Review: our province and the provinces of our sites."""
    return TaxSetup(
        rates or TaxRateTable.load(), our_province=store.our_province(), site_provinces=store.site_provinces()
    )


def supply_province(doc: dict[str, Any], setup: TaxSetup | None = None) -> str:
    """The place of supply of a stored invoice, by the same rule as the tax checks (``tax.supply_source``): the
    ship-to, else the province of the site the lines are coded to, else ours, else the vendor's."""
    lines = [li for li in doc.get("line_items") or [] if isinstance(li, dict)]
    coding = SimpleNamespace(
        ship_to_province=str(doc.get("ship_to_province") or ""),
        supplier_province=str(doc.get("supplier_province") or ""),
        line_items=[SimpleNamespace(predicted_cost_center=li.get("predicted_cost_center") or "") for li in lines],
    )
    return place_of_supply(coding, setup)


def province(tax_type: str, tax_line: dict[str, Any], doc: dict[str, Any], setup: TaxSetup | None = None) -> str:
    """The province a tax line belongs to: GST is federal (the same wherever the supply is), HST and QST
    from the line or else the place of supply."""
    if tax_type == "GST":
        return ""
    return str(tax_line.get("province") or supply_province(doc, setup))


def build(store: Store, start: dt.date, end: dt.date, treatments: dict[str, TaxTreatment] | None = None) -> Report:
    """The claimable tax on approved invoices dated from ``start`` to ``end`` (inclusive), from the invoices' summary
    (``tax_facts``, D-110)."""
    treatments = treatments if treatments is not None else store.tax_treatments()

    def recoverable(tax_type: str) -> bool:
        t = treatments.get(tax_type)
        return (t.treatment if t else DEFAULT_TREATMENTS[tax_type]) == RECOVERABLE

    setup = supply_setup(store)
    supply = _supply_memo(setup)
    first, last = start.isoformat(), end.isoformat()
    claims, not_approved = [], 0
    kept = _jde_meals_kept(store)
    # (an invoice the summary could not read is read again: failing as it did when every invoice was read)
    rows = store.summary_rows(f"tax_date BETWEEN ? AND ? AND +status IN (?, ?, ?, ?) OR {broken('tax')}",
                              (first, last, APPROVED, REVIEW, PARKED, PENDING), "id, status, tax_date, export_batch, "
                              "broken, t_facts")  # fmt: skip
    for r in rows:
        found = computed(store, r, "tax")
        date = found["tax_date"]
        if not (first <= date <= last):
            continue
        if r["status"] in (REVIEW, PARKED, PENDING):
            not_approved += 1
            continue
        f = _json(found["t_facts"]) if r["status"] == APPROVED else None
        if f is None:  # approved without the reviewer's coding: nothing to claim
            continue
        lines = f["lines"]
        if any(line[2] for line in lines):  # (meals: on a meals tax area, JD Edwards' share kept, B-3244)
            lines = _as_kept(lines, kept(r["export_batch"], lambda r=r: _final(store, r["id"])))
        for tax_type, amount, not_claimed, rate, province_text, number, issue, posted in lines:
            if not (recoverable(tax_type) if posted is None else posted):  # as posted (D-238)
                continue
            issues = [issue] if issue and abs(f["total"]) >= document_threshold(date) else []
            issues += f["err"]
            if not_claimed:
                issues.append(MEALS)
            if f["cur"] != "CAD":
                issues.append(FOREIGN)
            if r["export_batch"] is None:
                issues.append(NOT_EXPORTED)
            place = "" if tax_type == "GST" else str(province_text or supply(f["supply"]))
            claims.append(Claim(r["id"], f["vendor"], f["number"], date, f["cur"], f["total"], tax_type, place,
                                float(rate), amount, number, issues, not_claimed))  # fmt: skip
    claims.sort(key=lambda c: (c.invoice_date, c.invoice_id))
    not_recoverable = [t for t in GROUPS if not recoverable(t)]
    return Report(start, end, claims, not_approved, not_recoverable)


def setup_key(store: Store) -> tuple[Any, ...]:
    """What ``build`` and ``self_assessment`` read beside the invoices' summary: the tax setup, the rate table, our
    provinces, and whether JD Edwards accrues the PST (its settings, its batches): an answer of theirs kept for a page
    is one for these (the Sales tax page's, D-179), so that a change of one of them is worked out at once."""
    from ..erp import jde_aai, jde_settings

    batches = [
        b["id"] for b in store.export_batches() if b.get("format") in jde_settings.FORMATS and not b.get("undone_at")
    ]
    return (store.tax_treatments(), TaxRateTable.load(), store.our_province(), store.site_provinces(), batches,
            jde_settings.in_use(store), store.get_setting(jde_settings.SETTING_KEY),
            store.get_setting(jde_aai.AAI_SETTING), store.get_setting(jde_settings.TAX_AREAS_SETTING))  # fmt: skip


def _jde_meals_kept(store: Store) -> Any:
    """The share of an approved invoice's tax a meals tax area keeps in the expense when it goes to JD Edwards, as it
    was sent: exported in a batch of the batch files not undone, the files' (``jde_zfiles.meals_area_kept_sent``: with
    a pay item a G/L line, each pay item's share, B-3335); on the keying sheet, or not exported yet while JD Edwards
    is the export in use, the one pay item's (``jde_voucher.meals_area_kept``); None otherwise."""
    from ..erp import jde_settings, jde_voucher, jde_zfiles

    batches = {
        b["id"]: b.get("format")
        for b in store.export_batches()
        if b.get("format") in jde_settings.FORMATS and not b.get("undone_at")
    }
    pending = jde_settings.in_use(store)
    settings = jde_settings.load(store) if batches or pending else None
    if settings is None or not settings.meals_areas:
        return lambda batch, doc: None

    def kept(batch: Any, doc: Any) -> float | None:  # ``doc``: the coding, read when it is needed
        if batches.get(batch) == jde_settings.FORMAT:
            return jde_zfiles.meals_area_kept_sent(doc(), settings)
        if batch in batches or batch is None and pending:
            return jde_voucher.meals_area_kept(doc(), settings)
        return None

    return kept


def _as_kept(lines: list[list[Any]], share: float | None) -> list[list[Any]]:
    """``tax_facts``' lines with the meals' tax not claimed made ``share``, what JD Edwards keeps of the pay item's
    whole tax on a meals tax area (J-04, B-3172), and the claim the rest: the cent or two it differs from the meals
    lines' halves added on the line with the most of them. As they were when ``share`` is None."""
    if share is None:
        return lines
    out = [list(line) for line in lines]
    top = max((line for line in out if line[2]), key=lambda line: abs(line[2]))
    more = round(share - sum(line[2] for line in out), 2)
    top[1], top[2] = round(top[1] - more, 2), round(top[2] + more, 2)
    return out


def tax_facts(row: dict[str, Any], approval: dict[str, Any] | None) -> dict[str, Any]:
    """What ``build`` needs of an approved invoice (``row``: its columns, the JSON ones decoded; ``approval``: its
    latest ``approved`` event), whatever the tax setup: kept in the invoices' summary (D-110). Each tax line that may
    be claimed: (tax type, the amount claimed, the meals' half not claimed, rate, province printed, registration
    number, its issue, whether it was posted recoverable: None when no posting lines were kept)."""
    doc = row["final_output"]
    meals = meals_by_tax_line(doc)
    posted = posted_recoverable(doc)
    lines = []
    for position, tl in enumerate(doc.get("tax_lines") or []):
        tax_type = str(tl.get("tax_type") or "").upper()
        amount = round(float(tl.get("tax_amount") or 0), 2)
        if tax_type not in GROUPS or abs(amount) < 0.005 or not_canadian(doc):
            continue
        not_claimed = meals.get(position, 0.0)
        number, issue = _registration_issue(tax_type, doc)
        rate = tl.get("rate") or 0
        lines.append([tax_type, round(amount - not_claimed, 2), not_claimed, _float_or(rate), tl.get("province"),
                      number, issue, None if posted is None else posted.get(position)])  # fmt: skip
    return {"cur": str(doc.get("currency") or "CAD").upper(), "total": float(doc.get("grand_total") or 0),
            "vendor": str(doc.get("vendor_name") or ""), "number": str(doc.get("invoice_number") or ""),
            "err": charged_in_error(row, approval), "lines": lines, "supply": supply_inputs(doc)}  # fmt: skip


def not_canadian(doc: dict[str, Any]) -> bool:
    """Whether an invoice's company is not checked for Canadian tax (a US one, ``schema.COMPANY_TAX``, D-267): none of
    its tax is a Canadian company's to claim back or to self-assess (B-2872)."""
    return isinstance(doc.get(COMPANY_TAX), dict)


def _json(text: str | None) -> Any:
    return json.loads(text) if text is not None else None


def _float_or(value: Any) -> Any:
    """``float(value)``, or ``value`` itself when it is not a number: converted where it is used, which then fails
    as it did before (a tax setup that never claims that tax never reads it)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


def supply_inputs(doc: dict[str, Any]) -> list[Any]:
    """What ``supply_province`` reads of an invoice's coding: its ship-to, its vendor's province, its lines' cost
    centers."""
    lines = [li for li in doc.get("line_items") or [] if isinstance(li, dict)]
    return [str(doc.get("ship_to_province") or ""), str(doc.get("supplier_province") or ""),
            [li.get("predicted_cost_center") or "" for li in lines]]  # fmt: skip


def _supply_memo(setup: TaxSetup) -> Any:
    """``supply_province`` of ``supply_inputs``, worked out once per different inputs."""
    known: dict[str, str] = {}

    def supply(inputs: list[Any]) -> str:
        key = json.dumps(inputs)
        if key not in known:
            ship, supplier, centers = inputs
            known[key] = supply_province(
                {
                    "ship_to_province": ship,
                    "supplier_province": supplier,
                    "line_items": [{"predicted_cost_center": c} for c in centers],
                },
                setup,
            )
        return known[key]

    return supply


def charged_in_error(row: dict[str, Any], approval: dict[str, Any] | None) -> list[str]:
    """What the tax checks said of tax charged in error on an approved invoice (B-925), as claim issues: from the
    findings still open when it was approved (the approval's ``open_issues``); an approval that kept none (approved
    outside the review screen) reads the checks stored when it was read, as long as its tax lines were not changed
    since."""
    detail = (approval or {}).get("detail") or {}
    if "open_issues" in detail:
        found = detail.get("open_issues") or []
    elif approval is not None and detail.get("login") is not None:
        found = []  # approved on the review screen with nothing open
    else:
        before = (row.get("ai_output") or {}).get("tax_lines")
        same = before == (row.get("final_output") or {}).get("tax_lines")
        found = ((row.get("validation") or {}).get("issues") or []) if same else []
    codes = {str(i.get("code") or "") for i in found if isinstance(i, dict)}
    return [CHARGED_IN_ERROR[c] for c in CHARGED_IN_ERROR if c in codes]


def meals_by_tax_line(doc: dict[str, Any]) -> dict[int, float]:
    """{tax line position: the tax on meals not claimed} as posted when the invoice was approved (its stored GL
    distribution, D-90): an invoice approved before, or with no meals line, has none. A tax line wholly on meals with
    nothing left to claim (a cent) has no tax entry: its meals lines say it (``meals_tax_lines``, B-893)."""
    out: dict[int, float] = {}
    held: dict[int, float] = {}
    for e in doc.get("gl_distribution") or []:
        if not isinstance(e, dict):
            continue
        try:
            if e.get("kind") == "tax" and e.get("meals_tax") and e.get("tax_line") is not None:
                out[int(e["tax_line"])] = round(out.get(int(e["tax_line"]), 0.0) + float(e["meals_tax"]), 2)
            elif e.get("kind") == "expense" and isinstance(e.get("meals_tax_lines"), dict):
                for position, part in e["meals_tax_lines"].items():
                    held[int(position)] = round(held.get(int(position), 0.0) + float(part), 2)
        except (TypeError, ValueError):
            continue
    return {**held, **out}


def posted_recoverable(doc: dict[str, Any]) -> dict[int, bool] | None:
    """{tax line position: whether it was posted recoverable} by the invoice's stored GL distribution, as
    ``tax.build_gl_distribution`` made it when the invoice was approved (D-238): each tax line posted to a tax account
    has a tax entry of its own, in order, recoverable or not; one expensed into the lines has none, nor one wholly on
    meals (recoverable: its meals lines keep it), nor one of nothing (not in the answer). None when no distribution was
    kept (coded by an older version)."""
    entries = [e for e in doc.get("gl_distribution") or [] if isinstance(e, dict)]
    if not entries:
        return None
    taxes = [e for e in entries if e.get("kind") == "tax"]
    meals = meals_by_tax_line(doc)
    out: dict[int, bool] = {}
    for position, tl in enumerate(doc.get("tax_lines") or []):
        rate, amount = _float_or(tl.get("rate") or 0), _float_or(tl.get("tax_amount") or 0)
        if not isinstance(rate, float) or not isinstance(amount, float) or nil(amount):
            continue
        place = f" {tl['province']}" if tl.get("province") else ""
        label = f"{tl.get('tax_type')}{place} {rate * 100:.6g}% ("  # the tax entry's description begins so
        entry = next((e for e in taxes if e.get("tax_line") == position), None)
        # (by its label only an entry that names no tax line: one that does is that line's)
        unnamed = taxes[0] if taxes and taxes[0].get("tax_line") is None else {}
        if entry is None and str(unnamed.get("description") or "").startswith(label):
            entry = unnamed
        if entry is None:
            out[position] = position in meals
            continue
        taxes.remove(entry)
        out[position] = not _float_or(entry.get("non_recoverable_tax") or 0)
    return out


def _charged(tax_line: dict[str, Any]) -> bool:
    try:
        return abs(float(tax_line.get("tax_amount") or 0)) > 0.004
    except (TypeError, ValueError):
        return False


@dataclass
class SelfAssessment:
    invoice_id: int
    vendor: str
    invoice_number: str
    invoice_date: str
    province: str
    tax_type: str
    base: float
    rate: float
    estimate: float
    currency: str
    note: str = ""  # e.g. JD Edwards accrues it itself (its tax explanation code): not to book again (B-722)


# Code B accrues it, and the use-tax code U too (T-09, docs/TAX_LAW_FACTS.md): its tax explanation code, not "code B".
JDE_ACCRUES = "JD Edwards accrues this one (its tax explanation code): don't book it again from this report"
# Approved, not exported yet, while JD Edwards is the export and its settings would accrue it (B-928).
JDE_WILL_ACCRUE = (
    "JD Edwards will accrue this one once exported (its tax explanation code): don't book it from this report"
)


def _jde_accruing(store: Store) -> Any:
    """The note of a coded invoice whose PST JD Edwards accrues itself with the self-assessed code (B): exported to
    JD Edwards (in a batch not undone), or not exported yet while JD Edwards is the export in use ("" otherwise)."""
    from ..erp import jde_aai, jde_settings, jde_voucher
    from .companies import DEFAULT_COMPANY

    batches = {
        b["id"] for b in store.export_batches() if b.get("format") in jde_settings.FORMATS and not b.get("undone_at")
    }
    pending = jde_settings.in_use(store)
    if not batches and not pending:
        return lambda batch, doc: ""
    settings = jde_settings.load(store)
    # AAI PT of each company, as loaded (card 11): where JD Edwards' post credits the use tax (J-33, J-35, J-46)
    taxes = {str(row.get("company")): row for row in jde_aai.loaded(store) if row.get("item") == jde_aai.TAXES}

    def credited(final: dict[str, Any]) -> str:
        """Where JD Edwards credits the PST it accrues: the voucher's company's AAI PT, else company 00000's (J-45);
        a note only, AP Coder posts nothing ("" without one loaded)."""
        company = jde_settings.company_of(final, settings)
        row = taxes.get(company) or taxes.get(DEFAULT_COMPANY)
        if not row or not str(row.get("object") or "").strip():
            return ""
        return (f". Its post credits it to AAI PT of company {row['company']}, object {row['object']}, the tax area "
                "as subsidiary")  # fmt: skip

    def note(batch: Any, doc: Any) -> str:  # ``doc``: the coding, read when it is needed
        if batch in batches or batch is None and pending:
            final = doc()
            if jde_voucher.jde_accrues(final, settings):  # (by its code's letter: B-3613)
                return (JDE_ACCRUES if batch in batches else JDE_WILL_ACCRUE) + credited(final)
        return ""

    return note


def self_assessment(
    store: Store, start: dt.date, end: dt.date, rates: TaxRateTable | None = None
) -> list[SelfAssessment]:
    """Approved invoices for a supply in a PST or QST province with lines the PST / QST is due on and not charged (an
    out-of-province or unregistered vendor, or a line the vendor missed): the buyer self-assesses it (BC PSTA s.49 and
    the SK, MB and QST acts alike), at the official rate on those lines (``self_assessed_base``, line by line, D-64).
    From the invoices' summary (``self_assessment_facts``, D-110)."""
    rates = rates or TaxRateTable.load()
    supply = _supply_memo(supply_setup(store, rates))
    out = []
    accrued = _jde_accruing(store)
    first, last = start.isoformat(), end.isoformat()
    rows = store.summary_rows(f"f_date BETWEEN ? AND ? AND +status = ? OR status = ? AND {broken('spend', 'sa')}",
                              (first, last, APPROVED, APPROVED),
                              "id, f_date, export_batch, broken, s_facts")  # fmt: skip
    for r in rows:
        found = computed(store, r, "spend", "sa")
        f, date = _json(found["s_facts"]), found["f_date"]
        if f is None or not (first <= date <= last):
            continue
        province = supply(f["supply"])
        try:
            on = dt.date.fromisoformat(date)
        except ValueError:
            on = None
        for tax_type, rate in self_assessed_rates(province, on, rates).items():
            base = f["base"][tax_type]
            if abs(base) < 0.005:
                continue
            note = accrued(r["export_batch"], lambda r=r: _final(store, r["id"])) if tax_type == "PST" else ""
            # Half up, to the cent or the whole yen, as the Tax check says it (D-183, B-1864, B-1868).
            estimate = times(base, rate, currency_places(f["cur"]))
            out.append(SelfAssessment(r["id"], f["vendor"], f["number"], date, province, tax_type, half_up(base),
                                      rate, estimate, f["cur"], note))  # fmt: skip
    return sorted(out, key=lambda s: (s.province, s.invoice_date, s.invoice_id))


def self_assessed_rates(province: str, on: dt.date | None, rates: TaxRateTable) -> dict[str, float]:
    """The provincial taxes the Self-assessment report lists for a supply in ``province`` on ``on``, by name, with
    their rates: the PST, Quebec's the QST, where the province levies it on that day (T-02); none in an HST province,
    whose provincial part a registrant does not self-assess (T-15), nor where nothing is levied."""
    if on is None:
        return {}
    taxes = sorted(regime_on(province, on, rates) & {"PST", "QST"})
    return {t: rate for t in taxes if (rate := rates.rate_for(t, province, on))}


def self_assessment_facts(doc: dict[str, Any]) -> dict[str, Any]:
    """What ``self_assessment`` needs of an approved invoice's coding, whatever the settings: kept in the invoices'
    summary (D-110)."""
    # A printed "PST 0.00" is not a charge (as in the tax checks): that PST may still be owed.
    charged = {str(tl.get("tax_type") or "").upper() for tl in doc.get("tax_lines") or [] if _charged(tl)}
    items = doc.get("line_items") or []
    return {
        "supply": supply_inputs(doc),
        "base": {t: 0.0 if not_canadian(doc) else self_assessed_base(doc, items, t, charged) for t in ("PST", "QST")},
        "vendor": str(doc.get("vendor_name") or ""),
        "number": str(doc.get("invoice_number") or ""),
        "cur": str(doc.get("currency") or "CAD").upper(),
    }


def _final(store: Store, invoice_id: int) -> dict[str, Any]:
    rows = store.invoice_columns(("id", "final_output"), ids=[invoice_id])
    return (rows[0]["final_output"] if rows else None) or {}


def self_assessed_base(doc: dict[str, Any], items: list[dict[str, Any]], tax_type: str,
                       charged: Any = None) -> float:  # fmt: skip
    """What a PST or QST the vendor did not collect is owed on (D-64), line by line: the lines it is due on and not
    charged (neither charged nor exempt), and the lines marked with it on an invoice that charges none of it. A line
    exempt or zero-rated from it, or out of scope, owes nothing. An invoice without lines: its subtotal when the tax
    is not charged. ``charged``: the taxes the invoice charges (worked out from its tax lines when not given)."""
    from .line_tax import CHARGED, DUE, legacy_basis, tax_state

    if charged is None:
        charged = {str(tl.get("tax_type") or "").upper() for tl in doc.get("tax_lines") or [] if _charged(tl)}
    if not items:
        return 0.0 if tax_type in charged else round(float(doc.get("subtotal") or 0), 2)
    basis = legacy_basis(items, doc.get("tax_lines") or [])
    tips = untaxed_tip_lines(doc, items, tax_type)
    owed = 0.0
    for i, li in enumerate(items):
        if i in tips:
            continue  # a tip that bears no tax there (T-30)
        state = tax_state(li, tax_type, basis)
        if state == DUE or (state == CHARGED and tax_type not in charged):
            owed += float(li.get("amount") or 0)
    return round(owed, 2)


def untaxed_tip_lines(doc: dict[str, Any], items: list[dict[str, Any]], tax_type: str) -> frozenset[int]:
    """The positions among ``items`` of the tips that bear no ``tax_type`` where the invoice is supplied
    (``tax.untaxed_tips``, T-30), the meals accounts its GL distribution halved the tax of taken as meals (none: by
    its words alone). Where it is supplied: its ship-to, else the place of supply stored with it (our province or a
    site's, D-61), else its vendor's, as the Tax check and the voucher (``jde_voucher._place_of_supply``) have it,
    whatever the settings are now (D-110)."""
    from .tax import _TIP, IMPOSED_TIPS_TAXED, untaxed_tips

    lines = [li for li in items if isinstance(li, dict)]
    unmarked = any(not li.get("taxes_applied") for li in lines)  # (a tip: a line marked with no tax)
    # (where even an imposed gratuity bears none, one the bill taxes with the GST too: B-3334)
    worded = tax_type not in IMPOSED_TIPS_TAXED and any(_TIP.search(str(li.get("description") or "")) for li in lines)
    if tax_type not in TIPS_UNTAXED or not (unmarked or worded):
        return frozenset()
    try:
        coding = InvoiceCoding.model_validate({k: x for k, x in doc.items() if k != "gl_distribution"})
    except ValueError:
        return frozenset()
    if len(coding.line_items) != len(items):
        return frozenset()
    meals = {str(e.get("gl_code") or "").strip() for e in doc.get("gl_distribution") or []
             if isinstance(e, dict) and e.get("meals_tax")}  # fmt: skip
    stored = {**doc, "ship_to_province": doc.get("ship_to_province") or doc.get(PLACE_OF_SUPPLY) or ""}
    return untaxed_tips(coding, tax_type, supply_province(stored), meals)


def self_assessment_csv(items: list[SelfAssessment], start: dt.date, end: dt.date) -> bytes:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([f"PST / QST possibly to self-assess, invoices dated {start.isoformat()} to {end.isoformat()}"])
    w.writerow(["Province", "Tax", "Rate", "Subtotal", "Estimate", "Currency", "Vendor", "Invoice", "Invoice date",
                "AP Coder #", "Note"])  # fmt: skip
    for s in items:
        w.writerow(csv_row([s.province, s.tax_type, f"{s.rate * 100:g}%", f"{s.base:.2f}", f"{s.estimate:.2f}",
                            s.currency, s.vendor, s.invoice_number, s.invoice_date, s.invoice_id,
                            s.note]))  # fmt: skip
    return ("\ufeff" + out.getvalue()).encode("utf-8")


def to_csv(report: Report) -> bytes:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([f"Sales tax to claim, invoices dated {report.start.isoformat()} to {report.end.isoformat()}"])
    w.writerow(["Claim", "Tax", "Province", "Rate", "Tax amount", "Currency", "Vendor", "Invoice", "Invoice date",
                "Invoice total", "Registration number", "AP Coder #", "To check",
                "Not claimed: meals & entertainment (50%)"])  # fmt: skip
    for c in report.claims:
        w.writerow(
            csv_row(
                [
                    c.group,
                    c.tax_type,
                    c.province,
                    f"{c.rate * 100:g}%",
                    f"{c.amount:.2f}",
                    c.currency,
                    c.vendor,
                    c.invoice_number,
                    c.invoice_date,
                    f"{c.grand_total:.2f}",
                    c.registration,
                    c.invoice_id,
                    "; ".join(c.issues),
                    f"{c.meals:.2f}" if c.meals else "",
                ]
            )  # fmt: skip
        )
    if any(c.meals for c in report.claims):
        w.writerow([])
        w.writerow([MEALS_WHY])
    return ("\ufeff" + out.getvalue()).encode("utf-8")


def default_period(today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    """The previous calendar quarter (the most common filing period)."""
    today = today or dt.date.today()
    quarter_start = dt.date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    end = quarter_start - dt.timedelta(days=1)
    return dt.date(end.year, 3 * ((end.month - 1) // 3) + 1, 1), end
