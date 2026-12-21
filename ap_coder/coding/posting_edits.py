"""What JD Edwards requires of a line coded to an account whose posting edit code is L, S or U (D-268).

An account of the chart with posting edit code L takes a posting only with a subledger (8 characters at most) and its
subledger type (1 character), and so does one with S, posted in summary (J-21, J-26: once a person makes S an account
AP may post to, B-3142); one with U only with units. L and U may be posted to (``chart.POSTABLE``, Settings → JD
Edwards E1 → Accounts AP posts to), so a line coded to one keeps what JD Edwards will ask for on the line itself
(``LineItem.subledger``, ``subledger_type``, ``units``), and the voucher carries it (the keying sheet, the Z-files).

Where it comes from (``fill``), a person's own always first (the review screen shows the boxes for such a line only):

* the subledger and its type: the PO line the invoice line bills (the purchase orders' Subledger and Sub Type
  columns), else the supplier's past coding of that account (the account ledger's Subledger and Sub Type, and the
  lines approved here, a typed one counting as a correction does, B-2830: its commonest,
  ``supplier_prior.AccountUse.subledger``);
* the units: the invoice line's quantity, else the units the supplier's past lines to the account all had (the units
  a person typed here for it, when there are, all the same).

A line whose account asks for neither keeps none (what is not shown is never sent). ``findings`` says what is still
missing, an error each (``JDE_SUBLEDGER_NEEDED``, ``JDE_UNITS_NEEDED``): JD Edwards would refuse the line.

Entry points: ``needed``, ``fill``, ``filled_in``, ``findings``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..core.chart import join_account
from ..core.keys import SPLIT_UNITS
from ..core.memory import pair_lines
from ..core.reference_data import UNASSIGNED, ReferenceData

SUBLEDGER, UNITS = "L", "U"  # the posting edit codes: a subledger is required; units are required
SUMMARIZED = "S"  # a subledger is required too, the postings summarized (J-21, J-26): asked for as L's
SUBLEDGER_MOST, TYPE_MOST = 8, 1  # characters JD Edwards keeps (GLSBL, GLSBLT)
ERROR, WARNING = "error", "warning"


def _code(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text == UNASSIGNED else text


def _get(line: Any, name: str) -> Any:
    return line.get(name) if isinstance(line, Mapping) else getattr(line, name, None)


def needed(reference: ReferenceData | None, line: Any) -> str:
    """``SUBLEDGER`` or ``UNITS`` when the line's account (its business unit and GL code; a line item or a dict) has
    that posting edit code (``SUBLEDGER`` for S too) and AP may post to it; "" otherwise, with no chart, and for a line
    not coded to a whole account or coded to a tax account."""
    edit = _edit(reference, line)
    return SUBLEDGER if edit == SUMMARIZED else edit


def _edit(reference: ReferenceData | None, line: Any) -> str:
    """The posting edit code of the line's account when it requires something of the line (L, S or U) and AP may post
    to it; "" otherwise."""
    pairs = reference.pairs if reference is not None else None
    gl, cc = _code(_get(line, "predicted_gl_code")), _code(_get(line, "predicted_cost_center"))
    if pairs is None or not gl or not cc or gl in reference.tax.tax_gl_codes():
        return ""
    edit = pairs.posting_edit(cc, gl)
    return edit if edit in (SUBLEDGER, SUMMARIZED, UNITS) and edit in pairs.settings.postable_codes else ""


def _po_ledgers(coding: Any, store: Any, invoice_id: int | None) -> dict[int, tuple[str, str]]:
    """{invoice line number: the (subledger, type) of the PO line it bills}, for the lines whose PO line has one."""
    from .po import match_invoice

    match = match_invoice(coding, store, invoice_id) if coding.po_number and store is not None else None
    return {m.invoice_line: m.po_subledger for m in (match.lines if match is not None else []) if m.po_subledger[0]}


def fill(coding: Any, store: Any, reference: ReferenceData, invoice_id: int | None = None) -> None:
    """Give each line of ``coding`` what its account's posting edit code requires and it has not got yet (see the
    module); a line whose account requires neither keeps none. Nothing changes with no chart of accounts."""
    if reference.pairs is None:
        return
    wants = [needed(reference, li) for li in coding.line_items]
    for li, want in zip(coding.line_items, wants, strict=True):
        if want != SUBLEDGER:
            li.subledger = li.subledger_type = ""
        if want != UNITS:
            li.units = None
    paired = list(zip(coding.line_items, wants, strict=True))
    ledgerless = [li for li, want in paired if want == SUBLEDGER and not li.subledger]
    unitless = [li for li, want in paired if want == UNITS and not li.units]
    for li in unitless:
        li.units = li.quantity or None
    unitless = [li for li in unitless if not li.units]
    if not (ledgerless or unitless) or store is None:
        return
    from ..ai.supplier_prior import prior_for

    on_po = _po_ledgers(coding, store, invoice_id) if ledgerless else {}
    prior = (prior_for(store, coding.vendor_name, always=True, gst_number=coding.gst_hst_registration_number)
             if hasattr(store, "prior_stamp") else None)  # fmt: skip
    for li in ledgerless:
        use = prior.use(join_account(li.predicted_cost_center, li.predicted_gl_code)) if prior else None
        li.subledger, li.subledger_type = on_po.get(li.line_number) or (
            (use.subledger, use.subledger_type) if use is not None else ("", ""))  # fmt: skip
    for li in unitless:
        use = prior.use(join_account(li.predicted_cost_center, li.predicted_gl_code)) if prior else None
        li.units = use.units if use is not None else None


def filled_in(coding: Any, store: Any, reference: ReferenceData, invoice_id: int | None = None,
              proposed: Sequence[Mapping[str, Any]] = ()) -> dict[int, tuple[str, str, float | None]]:  # fmt: skip
    """{line number: (subledger, type, units)} under each line of ``coding`` with nothing typed in its boxes: what
    AP Coder puts there itself, so a line approved with them was not typed by a person (B-2935). As the review screen
    has the boxes: a line still on the account it was ``proposed`` with (the lines as read) keeps the proposal's, one
    on another account starts empty, and ``fill`` fills what is empty (B-2940)."""

    def account(line: Any) -> tuple[str, str]:
        return _code(_get(line, "predicted_gl_code")), _code(_get(line, "predicted_cost_center"))

    shown = coding.model_copy(deep=True)
    for before, li in pair_lines(list(proposed), list(shown.line_items)):
        kept = before if before is not None and account(before) == account(li) else {}
        li.subledger, li.subledger_type = str(kept.get("subledger") or ""), str(kept.get("subledger_type") or "")
        li.units = kept.get("units") or None
    fill(shown, store, reference, invoice_id)
    return {li.line_number: (li.subledger, li.subledger_type, li.units or None) for li in shown.line_items}


def findings(coding: Any, reference: ReferenceData) -> list[tuple[str, str, str, int]]:
    """(severity, code, message, line number) for each line whose account's posting edit code requires what the line
    has not got, or has too long for JD Edwards; and a warning for a split line's part whose amount was changed since
    and its units not (the parts put back together by hand: B-3893)."""
    out = []
    for li in coding.line_items:
        edit = _edit(reference, li)
        want = SUBLEDGER if edit == SUMMARIZED else edit
        account = join_account(li.predicted_cost_center, li.predicted_gl_code)
        if want == SUBLEDGER and not (li.subledger and li.subledger_type):
            out.append((ERROR, "JDE_SUBLEDGER_NEEDED", f"account {account} takes a posting only with a subledger and "
                        f"its type (its posting edit code is {edit}): type them under the line",
                        li.line_number))  # fmt: skip
        elif want == SUBLEDGER and (len(li.subledger) > SUBLEDGER_MOST or len(li.subledger_type) > TYPE_MOST):
            out.append((ERROR, "JDE_SUBLEDGER_NEEDED", f"the subledger {li.subledger} (type {li.subledger_type}) is "
                        f"longer than JD Edwards keeps: {SUBLEDGER_MOST} characters, and 1 for its type",
                        li.line_number))  # fmt: skip
        elif want == UNITS and not li.units:
            out.append((ERROR, "JDE_UNITS_NEEDED", f"account {account} takes a posting only with units (its posting "
                        "edit code is U): type them under the line", li.line_number))  # fmt: skip
        elif want == UNITS and (share := SPLIT_UNITS.search(li.reasoning_justification or "")):
            if f"{li.units:.15g}" == share[1] and f"{li.amount:.2f}" != share[2]:
                out.append((WARNING, "JDE_UNITS_NEEDED", f"its {share[1]} units are its share of the line it was split "
                            f"from, for {share[2]}, and its amount is now {li.amount:.2f}: type the units it has now",
                            li.line_number))  # fmt: skip
    return out
