"""Turning the dashboard's edited header fields and grids back into an ``InvoiceCoding``.

Kept free of the web app so it can be unit-tested.

Entry points: ``coding_from_inputs``, ``codes_to_pick`` (what approval still needs) and ``split_line``.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from ..core.memory import pair_lines
from ..core.reference_data import UNASSIGNED, ReferenceData
from ..core.schema import InvoiceCoding, decided
from .money import half_up, times
from .remark import one_line
from .remark import typed as typed_remark
from .rules import Rule, decided_by_rule, rule_for

if TYPE_CHECKING:  # imported where a grid is split: the queue's summary reads ``codes_to_pick`` without pandas
    import pandas as pd


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value)) or value == ""


def to_number(value: Any, default: float = 0.0) -> float:
    if is_blank(value):
        return default
    return float(str(value).replace(",", "").replace("$", "").strip())


def _blank(code: Any) -> str:
    return "" if code in (None, "", UNASSIGNED) else str(code)


PICKED = "Picked by a person."  # a line's reason once a person picked its account (``account_lines.why_words``)
# A line's reason once the review screen's "Use each line's first offer" filled its account (D5): the button writes it
# (invoice.js), in place of why the line was left for a person.
FIRST_OFFER = "First offer, taken with one click."
# why a line was left for a person (``ai.suggest.why_left``: its account, or only its business unit, B-3655)
_LEFT = re.compile(r"^.*?: pick the (?:account|business unit)\.", re.S)


def first_offer_taken(line: dict[str, Any], before: dict[str, Any] | None) -> bool:
    """Whether ``line``'s account was put there by "Use each line's first offer" (D5): its reason says so
    (``FIRST_OFFER``) and its account is still the first one offered with it as proposed (``before``'s candidates);
    one a person changed since is theirs."""
    if not str(line.get("reasoning_justification") or "").startswith(FIRST_OFFER):
        return False
    first = next(iter((before or {}).get("candidates") or []), None)
    gl, cc = _blank(line.get("predicted_gl_code")), _blank(line.get("predicted_cost_center"))
    return bool(first and gl) and first.get("code") == gl and _blank(first.get("business_unit")) in ("", cc)


def decided_on_screen(line_items: list[dict[str, Any]], proposed: list[dict[str, Any]], vendor: str = "",
                      rules: list[Rule] | None = None) -> None:  # fmt: skip
    """What decided each line's account once a person had the invoice on the review screen (``decided_by``, D-212):
    the one place a person's pick is recorded. A line still coded as proposed keeps what the proposal said; one
    with another account or cost center was coded by a person (``source`` "person": with ``was``, the source of
    what was proposed, and ``candidate``, the place from 1 of the pick among the accounts offered, when it was one of
    them), or by a fixed coding rule a person applied (the rule that codes it so). The accounts offered stay with
    the line: what the person chose among. A line without an account has no decision. A line left for a person
    ("…: pick the account.", or "…: pick the business unit." also after a guessed one, D-412) whose account a person
    picked says that instead (``PICKED``); what its reason says after (its tax code) is kept. A line "Use each
    line's first offer" filled (``first_offer_taken``, D5) says so: ``first_offer`` in what decided it,
    ``FIRST_OFFER`` in its reason, what an approval learns as a suggestion taken (``Store.approve_invoice``)."""
    for before, li in pair_lines(proposed, line_items):
        before = before or {}
        li["candidates"] = list(before.get("candidates") or [])
        gl, cc = _blank(li.get("predicted_gl_code")), _blank(li.get("predicted_cost_center"))
        reason = str(li.get("reasoning_justification") or "")
        if not gl:
            li["decided_by"] = {}
            if reason.startswith(FIRST_OFFER):  # emptied again: why it was left for a person, as proposed
                li["reasoning_justification"] = str(before.get("reasoning_justification") or "")
        elif gl == _blank(before.get("predicted_gl_code")) and cc == _blank(before.get("predicted_cost_center")):
            li["decided_by"] = dict(before.get("decided_by") or {})
        elif first_offer_taken(li, before):
            li["decided_by"] = decided("person", was=(before.get("decided_by") or {}).get("source"), candidate=1,
                                       first_offer=True)  # fmt: skip
        else:
            if reason.startswith(FIRST_OFFER):  # another account since the click: a person's pick
                li["reasoning_justification"] = PICKED + reason[len(FIRST_OFFER) :]
            rule = rule_for(rules, vendor, str(li.get("description") or "")) if rules else None
            if rule is not None and rule.gl_code.strip() == gl and rule.cost_center.strip() in ("", cc):
                li["decided_by"] = decided_by_rule(rule, before.get("decided_by"))
                continue
            picked = [n for n, c in enumerate(li["candidates"], 1)
                      if c.get("code") == gl and _blank(c.get("business_unit")) in ("", cc)]  # fmt: skip
            li["decided_by"] = decided("person", was=(before.get("decided_by") or {}).get("source"),
                                       candidate=picked[0] if picked else None)  # fmt: skip
            if _LEFT.match(str(li.get("reasoning_justification") or "")):
                li["reasoning_justification"] = _LEFT.sub(PICKED, li["reasoning_justification"], count=1)


def coding_from_inputs(
    header: dict[str, Any],
    lines: pd.DataFrame,
    taxes: pd.DataFrame,
    ai: dict[str, Any],
    default_cost_center: str = "",
    rules: list[Rule] | None = None,
) -> tuple[InvoiceCoding | None, list[str]]:
    """Rebuild the coding from the dashboard's form and grids.

    Blank GL cells become ``UNASSIGNED``; blank cost centers become ``default_cost_center``
    (``UNASSIGNED`` when cost centers are configured, so the check says what is missing). ``ai``: the coding
    proposed, which says what decided each line still coded as proposed (``decided_on_screen``); ``rules``: the
    fixed coding rules, for the lines a person had a rule code.

    A line's remark (D-213) is the grid's ``remark`` column: with a ``remark_from`` column beside it, as that says
    (the review screen's draft: ``remark.typed`` read the posted cell); without one, a remark that is not the one
    proposed is a person's. A grid with no ``remark`` column keeps the remark each line was proposed with; one with
    no ``subledger`` column, each line's subledger, its type and units (D-268).
    """
    problems: list[str] = []
    line_items = []
    remarks: list[tuple[str, str | None] | None] = []  # each line's (remark, where from) as the grid has it
    ledgers: list[tuple[str, str, float | None] | None] = []  # each line's (subledger, its type, units), D-268
    used = {int(n) for n in lines.get("line_number", []) if not is_blank(n)}
    next_no = max(used, default=0) + 1
    for row in lines.to_dict("records"):
        if all(is_blank(row.get(k)) for k in ("description", "amount")):
            continue
        number = row.get("line_number")
        if is_blank(number):
            number, next_no = next_no, next_no + 1
        taxes_applied = row.get("taxes_applied")
        amount = to_number(row.get("amount"))

        def text(field: str, default: str = "", row: dict[str, Any] = row) -> str:
            return default if is_blank(row.get(field)) else str(row[field])

        remarks.append((text("remark"), text("remark_from") if "remark_from" in row else None)
                       if "remark" in row else None)  # fmt: skip
        try:
            units = to_number(row.get("units")) if not is_blank(row.get("units")) else None
        except ValueError:  # (words in the Units box: none, said by the check)
            units = None
        ledgers.append((text("subledger"), text("subledger_type"), units or None) if "subledger" in row else None)
        line_items.append(
            {
                "line_number": int(number),
                "description": text("description"),
                "quantity": to_number(row.get("quantity"), 1.0),
                "unit_price": to_number(row.get("unit_price"), amount),
                "amount": amount,
                "predicted_gl_code": text("predicted_gl_code", UNASSIGNED),
                "predicted_cost_center": text("predicted_cost_center", default_cost_center),
                "taxes_applied": []
                if taxes_applied is None or isinstance(taxes_applied, float)
                else list(taxes_applied),
                # why a line with no tax carries none (D-64); a grid without the column says nothing
                "tax_status": text("tax_status") if "tax_status" in row else "",
                "tax_exempt": list(row["tax_exempt"]) if isinstance(row.get("tax_exempt"), list | tuple) else None,
                "reasoning_justification": text("reasoning_justification"),
            }
        )
    tax_lines = []
    for row in taxes.to_dict("records"):
        if is_blank(row.get("tax_type")):
            continue
        tax_lines.append(
            {
                "tax_type": row["tax_type"],
                "province": "" if is_blank(row.get("province")) or row["province"] == "—" else row["province"],
                # The dashboard edits rates as percentages (13 = 13%); the schema stores fractions.
                "rate": round(to_number(row["rate_pct"]) / 100, 6) if "rate_pct" in row else to_number(row.get("rate")),
                "taxable_amount": to_number(row.get("taxable_amount")),
                "tax_amount": to_number(row.get("tax_amount")),
            }
        )
    decided_on_screen(line_items, ai.get("line_items") or [], str(header.get("vendor_name") or ""), rules)
    for cell, ledger, (before, li) in zip(remarks, ledgers, pair_lines(ai.get("line_items") or [], line_items),
                                          strict=True):  # fmt: skip
        # (a grid without the boxes keeps what each line was proposed with)
        li["subledger"], li["subledger_type"], li["units"] = ledger if ledger is not None else (
            (before or {}).get("subledger") or "", (before or {}).get("subledger_type") or "",
            (before or {}).get("units"))  # fmt: skip
        if cell is None:
            cell = (str((before or {}).get("remark") or ""), str((before or {}).get("remark_from") or ""))
        li["remark"], li["remark_from"] = (
            (one_line(cell[0]), cell[1]) if cell[1] is not None else typed_remark(cell[0], before)
        )
    data = {**header, "tax_lines": tax_lines, "line_items": line_items,
            "confidence_score": ai.get("confidence_score", 0.0)}  # fmt: skip
    try:
        return InvoiceCoding.model_validate(data), []
    except ValidationError as exc:
        for err in exc.errors():
            problems.append(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}")
        return None, problems


def uses_cost_centers(reference: ReferenceData) -> bool:
    """Whether every line needs a cost center to be approved: a cost center list with codes is imported."""
    return reference.cost_centers is not None and bool(reference.cost_centers.codes)


MANY_LINES = 4  # this many lines or more to pick for: counted, and Apply to all lines… pointed to (B-667)


def codes_to_pick(lines: Any, cost_centers: bool, hint: bool = True, once: bool = False) -> str:
    """What approval still needs on the lines (dicts or line items): "Pick a GL account for line 2 and a cost center
    for lines 1, 2 to approve", or "" when every line has a GL account and, where cost centers are used, a cost
    center. The review screen's Approve bar and the queue's Ready ask this one question, so they always agree.
    ``MANY_LINES`` or more are counted ("for 15 lines"), with ``hint`` (the review screen, where it is) "(or use
    Apply to all lines…)". ``once``: a line without a GL account is not named again for its cost center (a screen
    with one Account box a line, ``account_lines.bar_words``)."""

    def code(li: Any, key: str) -> str:
        value = li.get(key) if isinstance(li, dict) else getattr(li, key, "")
        return "" if is_blank(value) else str(value)

    def which(numbers: list[str]) -> str:
        if len(numbers) >= MANY_LINES:
            return f"{len(numbers)} lines"
        return f"line{'s' if len(numbers) > 1 else ''} {', '.join(numbers)}"

    lines = list(lines or [])
    uncoded = [code(li, "line_number") for li in lines if code(li, "predicted_gl_code") in ("", UNASSIGNED)]
    no_cc = (
        [code(li, "line_number") for li in lines if code(li, "predicted_cost_center") in ("", UNASSIGNED)]
        if cost_centers
        else []
    )
    if once:
        no_cc = [number for number in no_cc if number not in uncoded]
    parts = ([f"a GL account for {which(uncoded)}"] if uncoded else []) + (
        [f"a cost center for {which(no_cc)}"] if no_cc else []
    )
    # A PST exemption inferred from the other lines: a person says whether it is exempt or missed (B-715).
    from .line_tax import exemption_to_confirm

    inferred = [(code(li, "line_number"), exemption_to_confirm(li)) for li in lines]
    inferred = [(n, name) for n, name in inferred if name]
    confirm = ""
    if inferred:
        name = inferred[0][1]
        confirm = (f"Confirm the {name} on {which([n for n, _ in inferred])}: exempt, or not charged "
                   "(self-assess)?")  # fmt: skip
    if not parts:
        return confirm
    many = hint and max(len(uncoded), len(no_cc)) >= MANY_LINES
    picked = f"Pick {' and '.join(parts)} to approve" + (" (or use Apply to all lines…)" if many else "")
    return f"{picked}. {confirm}" if confirm else picked


def split_line(
    lines: pd.DataFrame, line_number: int, parts: list[tuple[str, str, float]], by: str = "percent"
) -> pd.DataFrame:
    """Replace one line by several, one per (GL, cost center, share). ``by="percent"``: the shares are percents that
    add up to 100; ``by="amount"``: they are dollar amounts that add up to the line's amount, each of its sign (D-126).

    Quantities are split in proportion at the same unit price (so PO matching still adds up), the last
    part takes the rounding, and each part keeps the line's description and taxes. A line's units (a U account's,
    D-268) are shared the same way, to the 4 places JD Edwards is sent (VNU), the last part taking what is left: the
    parts add up to the line's units, never the line's units once a part (B-3851); a line with none keeps none. The
    first part keeps the line number and its place; the others go right under it, numbered after the last line
    (B-1188).
    """
    import pandas as pd

    numbers = pd.to_numeric(lines["line_number"], errors="coerce")
    matches = lines.index[numbers == line_number].tolist()
    if by == "amount":
        if not matches:
            raise ValueError(f"there is no line {line_number}")
        shares = _amount_shares(to_number(lines.loc[matches[0]].get("amount")), parts)
    else:
        if any(not isinstance(p, (int, float)) or not math.isfinite(p) for _, _, p in parts):
            raise ValueError("every part needs a percentage")
        if not parts or abs(sum(p for _, _, p in parts) - 100) > 0.01:
            raise ValueError("the percentages must add up to 100")
        if any(p <= 0 for _, _, p in parts):
            raise ValueError("every part needs a percentage above 0")
        if not matches:
            raise ValueError(f"there is no line {line_number}")
        shares = [(gl, cc, pct, None, f"{pct:g}%") for gl, cc, pct in parts]
    row = lines.loc[matches[0]].to_dict()
    amount = to_number(row.get("amount"))
    quantity = to_number(row.get("quantity"), 1.0)
    try:
        units = None if is_blank(row.get("units")) else to_number(row.get("units"))
    except ValueError:  # (words in the Units box: each part keeps them, for the check to name)
        units = None
    next_no = int(numbers.max()) + 1
    new_rows, allocated, units_given = [], 0.0, 0.0
    for i, (gl, cc, pct, typed, label) in enumerate(shares):
        last = i == len(shares) - 1
        if last:
            part_amount = half_up(amount - allocated)
        else:
            part_amount = typed if typed is not None else times(amount, pct / 100)  # half up (B-1864)
        allocated += part_amount
        new = dict(row)
        new.update(
            line_number=line_number if i == 0 else next_no + i - 1,
            quantity=round(quantity * pct / 100, 6),
            amount=part_amount,
            predicted_gl_code=gl or row.get("predicted_gl_code"),
            predicted_cost_center=cc if cc is not None else row.get("predicted_cost_center"),
            description=f"{row.get('description') or ''} ({label})",
            reasoning_justification=f"Split from line {line_number} ({label}).",
        )
        if quantity and new["quantity"]:
            new["unit_price"] = round(part_amount / new["quantity"], 6)
        if units is not None:
            new["units"] = half_up(units - units_given, 4) if last else times(units, pct / 100, 4)
            units_given += new["units"]
            if new["units"]:  # (said, for the check to name when the parts are put back together by hand: B-3893)
                new["reasoning_justification"] += f" Its {new['units']:.15g} units are for {part_amount:.2f}."
        new_rows.append(new)
    # The parts replace the line where it is, the first with its number; every other line keeps its number
    # (renumbering would pair lines wrongly with the AI's when learning from the approval).
    position = lines.index.get_loc(matches[0])
    return pd.concat([lines.iloc[:position], pd.DataFrame(new_rows), lines.iloc[position + 1 :]], ignore_index=True)


def _amount_shares(amount: float, parts: list[tuple[str, str, float]]) -> list[tuple[str, str, float, float, str]]:
    """Dollar amounts as split_line's shares: (GL, cost center, percent of the line, amount, label "500.00 of
    890.00"). ValueError unless every amount is of the line's sign and they add up to it, to the cent."""
    if any(not isinstance(p, (int, float)) or not math.isfinite(p) for _, _, p in parts) or not parts:
        raise ValueError("every part needs an amount")
    if round(amount, 2) == 0:
        raise ValueError("a line of 0.00 can only be split by percentage")
    if any(p == 0 or (p > 0) != (amount > 0) for _, _, p in parts):
        raise ValueError(f"every part needs an amount {'above' if amount > 0 else 'below'} 0")
    total = round(sum(round(p, 2) for _, _, p in parts), 2)
    if abs(total - round(amount, 2)) > 0.005:
        raise ValueError(f"the amounts must add up to the line's {amount:,.2f} (they add up to {total:,.2f})")
    return [(gl, cc, round(p, 2) / amount * 100, round(p, 2), f"{round(p, 2):,.2f} of {amount:,.2f}")
            for gl, cc, p in parts]  # fmt: skip
