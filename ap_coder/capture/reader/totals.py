# ruff: noqa: E501  (label and pattern tables read best one per line)
"""The totals solver: subtotal, taxes and total that add up."""

from __future__ import annotations

import re
from bisect import bisect_left
from itertools import product

from ..normalize import find_gst_numbers, find_qst_numbers, looks_like_money
from ..types import (
    AMOUNT_FIELDS,
    EITHER_TAX,
    TAKEN_OFF,
    TWO_SUBTOTALS,
    UNMEASURED,
    Line,
    Reading,
)
from ._common import (
    _TAX_FIELDS,
    PREPAID,
)
from .labels import _LabelHit
from .values import _amounts_in, _boxes, _min_conf, _span_words

_RATES = {
    "gst_amount": (0.05,),
    "hst_amount": (0.13, 0.14, 0.15),
    "pst_amount": (0.06, 0.07, 0.08),
    "qst_amount": (0.09975,),
}


def _where(r: Reading) -> tuple:
    b = r.boxes[0] if r.boxes else None
    return (b.page, round(b.x0, 3), round(b.y0, 3)) if b else (id(r),)


def _summed(readings: list[Reading], same_sign: bool = True) -> list[Reading]:
    """Two amounts of one kind on rows of their own, with no total of them printed: a tax charged at two rates
    ("USt. 7% 19,25", "USt. 19% 37,62"), or charges and discounts ("Gesamtbetrag der Zuschläge 5,80", "... der
    Abschläge -9,07"). Their sum, as one more option for the solver to try."""
    out = []
    for i, a in enumerate(readings):
        for b in readings[i + 1 :]:
            if a.boxes and b.boxes and _where(a)[:1] == _where(b)[:1] and abs(a.boxes[0].cy - b.boxes[0].cy) > 0.005:
                if a.value and b.value and (not same_sign or (a.value > 0) == (b.value > 0)):
                    out.append(Reading(a.field, round(a.value + b.value, 2), f"{a.raw} + {b.raw}",
                                       [*a.boxes, *b.boxes], 0.9 * min(a.score, b.score), a.method + "+summed"))  # fmt: skip
    return out[:3]


def _rows_summed(readings: list[Reading]) -> list[Reading]:
    """Three or four amounts of one kind one under the other, each on a row of its own, with no total of them printed:
    a US invoice's state, county and city sales tax ("WA State Sales Tax 81.25", "Spokane County Sales Tax 6.25",
    "City of Spokane Sales Tax 26.25", B-2870). The sum of each run of three or more, as more options to try."""
    rows = sorted((r for r in readings if r.boxes and r.value), key=lambda r: (r.boxes[0].page, r.boxes[0].cy))
    out = []
    for start in range(len(rows)):
        for end in range(start + 3, len(rows) + 1):
            run = rows[start:end]
            if len({r.boxes[0].page for r in run}) == 1 and len({r.value > 0 for r in run}) == 1 and all(
                    b.boxes[0].cy - a.boxes[0].cy > 0.005 for a, b in zip(run, run[1:], strict=False)):  # fmt: skip
                out.append(Reading(run[0].field, round(sum(r.value for r in run), 2), " + ".join(r.raw for r in run),
                                   [b for r in run for b in r.boxes], 0.9 * min(r.score for r in run),
                                   run[0].method + "+summed"))  # fmt: skip
    return out


MARGIN = 1e-9  # far above the rounding of a sum of a few scores, far below any difference of two of them
_Combo = tuple[tuple[Reading | None, ...], list[Reading], float, float, tuple[tuple[str, int], ...]]


def _rated(tax_options: dict[str, list[Reading | None]], sub: Reading | None, extra: float) -> set[tuple[str, int]]:
    """The taxes read (field, id) whose amount is one of the field's rates of the subtotal, with or without the charge:
    0.3 more each."""
    if not (sub and sub.value):
        return set()
    return {(f, id(t)) for f, options in tax_options.items() for t in options if t is not None and any(
        abs(t.value - r * base) <= max(0.02, 0.01 * abs(t.value))
        for r in _RATES[f]
        for base in {sub.value, sub.value + extra}  # taxed with or without the freight
    )}  # fmt: skip


def _promising(combos: list[_Combo], by_value: list[int], by_promise: list[int], sub: Reading | None,
               total: Reading | None, charge: Reading | None, extra: float, line_sum: float | None,
               rated: set[tuple[str, int]], best: tuple | None) -> list[_Combo]:  # fmt: skip
    """The taxes' combinations worth working out with this subtotal, total and charge (no total tax), in the order
    they are tried: all of them while nothing is scored yet; else those that make the totals add up (a range of
    ``by_value``: the sum grows with the taxes' value), and those whose most possible score beats the best so far
    (``by_promise``: their scores and 0.3 a tax, the most). One that doesn't add up scores its readings' scores, at
    most 1.0 (the line items' sum) and 0.3 a tax at its rate, never 3.0: under the best it is never chosen, and only
    one that adds up balances a subtotal."""
    if best is None:
        return combos
    chosen: set[int] = set()
    if sub and total:

        def gap(i: int) -> float:  # as the solver works it out
            return sub.value + extra + (combos[i][3] + 0.0) - total.value

        low = bisect_left(by_value, True, key=lambda i: gap(i) >= -0.011)
        high = bisect_left(by_value, True, key=lambda i: gap(i) > 0.011)
        chosen.update(by_value[low:high])
    line = 1.0 if sub and line_sum is not None and abs(sub.value - line_sum) <= 0.011 else 0.0
    scored = (sub.score if sub else 0) + (total.score if total else 0) + (charge.score if charge else 0.0) + line
    for i in by_promise:
        _, present, present_score, _, keys = combos[i]
        if scored + present_score + 0.3 * len(present) + MARGIN < best[0]:
            break  # nor any after it
        at_rate = sum(key in rated for key in keys)
        if scored + present_score + 0.3 * at_rate + MARGIN >= best[0]:
            chosen.add(i)
    return [combos[i] for i in sorted(chosen)]


def _solve_totals(cands: dict[str, list[Reading]], line_sum: float | None) -> dict[str, list[Reading]]:
    """Re-rank amount candidates so that the subtotal, taxes and total that add up come first.

    Every combination of a subtotal, a total, a charge, a total tax and the four taxes is scored, the first best kept.
    Most are never worked out, with the same answer (up to 480,000 combinations took 1.3 s): with a total tax or a
    deposit only the one with no tax counts; and the taxes' combinations tried are only those that make the totals
    add up (all of them are needed for ``balanced``) and those whose most possible score (``_promising``) beats the
    best so far."""
    top = {f: sorted(cands.get(f, []), key=lambda r: -r.score)[:4] for f in AMOUNT_FIELDS}
    subs = top["subtotal"] or [None]
    totals = top["grand_total"] or [None]
    tax_options = {f: [*top[f], None] for f in _TAX_FIELDS}
    charge_options = [*top["other_charges"][:2], *_summed(top["other_charges"][:3], same_sign=False), None]
    # A sales tax that is no GST/HST/PST/QST ("WA Sales Tax 10.35%"): only its total is printed.
    total_tax_options = [*top["tax_total"][:4], *_summed(top["tax_total"]), *_rows_summed(top["tax_total"]), None]
    best = None
    any_tax = any(top[f] for f in (*_TAX_FIELDS, "tax_total"))
    balanced: set[float] = set()  # the subtotals some combination adds up with
    # The taxes' combinations, in the order they are tried: (the taxes, those read, their scores' and values' sums, the
    # (field, id) of those read), never one printed amount ("GST/HST") as two taxes. The last reads none.
    combos: list[_Combo] = []
    for taxes in product(*tax_options.values()):
        present = [t for t in taxes if t is not None]
        if len({_where(t) for t in present}) == len(present):
            keys = tuple((f, id(t)) for f, t in zip(_TAX_FIELDS, taxes, strict=True) if t is not None)
            combos.append((taxes, present, sum(t.score for t in present), sum(t.value for t in present), keys))
    by_value = sorted(range(len(combos)), key=lambda i: combos[i][3])
    by_promise = sorted(range(len(combos)), key=lambda i: -(combos[i][2] + 0.3 * len(combos[i][1])))
    for sub, total, charge, total_tax in product(subs, totals, charge_options, total_tax_options):
        if sub is not None and total is not None and sub.boxes and _where(sub) == _where(total):
            continue  # one printed amount read under two labels ("Net Total"): it is not both
        extra = charge.value if charge else 0.0
        if charge is not None and PREPAID in charge.method:
            if total_tax is not None:
                continue  # a deposit taken off a taxed total may be off before or after the tax: not settled here
            if sub is not None and any(
                t is not None
                and t.boxes
                and sub.boxes
                and t.boxes[0].page == sub.boxes[0].page
                and abs(sub.value - t.value) <= 0.011
                for t in totals
            ):
                continue  # "Total 2,344.90 | Deposit received | Balance due": the invoice's total is printed
            tried, rated = combos[-1:], set()  # (nor with a tax read)
        elif total_tax is not None:
            tried, rated = combos[-1:], set()  # the total tax stands in only when no component tax is read
        else:
            rated = _rated(tax_options, sub, extra)
            tried = _promising(combos, by_value, by_promise, sub, total, charge, extra, line_sum, rated, best)
        for taxes, present, present_score, present_value, _ in tried:
            score = (sub.score if sub else 0) + (total.score if total else 0) + present_score
            score += (charge.score if charge else 0.0) + (total_tax.score if total_tax else 0.0)
            bonus = 0.0
            if sub and total:
                tax_sum = present_value + (total_tax.value if total_tax else 0.0)
                if abs(sub.value + extra + tax_sum - total.value) <= 0.011:
                    # Subtotal = total with no tax is weaker evidence: one number printed twice.
                    taxed = len(present) + (total_tax is not None)
                    if taxed:
                        bonus += 3.0 + 0.5 * taxed
                    elif not any_tax:
                        bonus += 2.5  # one number printed twice: weaker, and no proof at all when a tax is printed
                elif present and abs(sub.value - total.value) <= 0.011:
                    bonus -= 1.0  # a total equal to the subtotal while taxes are printed: wrong total
            if sub and line_sum is not None and abs(sub.value - line_sum) <= 0.011:
                bonus += 1.0
            if sub and sub.value:
                for f, t in zip(tax_options, taxes, strict=True):
                    if t is not None and (f, id(t)) in rated:
                        bonus += 0.3
            if sub and bonus >= 3.0:
                balanced.add(round(sub.value, 2))
            if best is None or score + bonus > best[0]:
                chosen_taxes = dict(zip(tax_options, taxes, strict=True))
                best = (
                    score + bonus,
                    sub,
                    total,
                    {**chosen_taxes, "other_charges": charge, "tax_total": total_tax},
                    bonus,
                )
    if best is None:
        return cands
    _, sub, total, taxes, bonus = best
    chosen = {"subtotal": sub, "grand_total": total, **taxes}
    if sub is None:
        for f, other in (("gst_amount", "hst_amount"), ("hst_amount", "gst_amount")):
            r = taxes.get(f)
            if r is not None and any(_where(x) == _where(r) for x in cands.get(other, [])):
                # "GST/HST 16,874.00" with no subtotal read: no rate says which of the two it is.
                r.method += EITHER_TAX
    if total is not None and taxes.get("other_charges") is not None and PREPAID in taxes["other_charges"].method:
        total.method += TAKEN_OFF  # the amount due net of a deposit: whether net or gross is posted is AP's call
    out = dict(cands)
    taken = {_where(r) for f, r in chosen.items() if r is not None and f in _TAX_FIELDS}
    for f, r in chosen.items():
        if r is None:
            if bonus >= 3.0 and (f in _TAX_FIELDS or f == "other_charges"):
                out[f] = []  # the totals add up without this tax: what was read for it is not a tax
            elif f in _TAX_FIELDS:
                out[f] = [x for x in cands.get(f, []) if _where(x) not in taken]
            continue
        if bonus >= 3.0:
            r.score = min(1.0, r.score + 0.15)
            r.method += "+adds-up"
            if f == "subtotal" and len(balanced) > 1:
                # "Zwischensumme 202,76 ... Rechnungssumme Netto 193,83": the totals add up with either, with the
                # discount and freight between them or without. Which one is the subtotal is AP's convention.
                r.method += TWO_SUBTOTALS
        rest = [x for x in cands.get(f, []) if x is not r]
        out[f] = [r, *sorted(rest, key=lambda x: -x.score)]
    return out


_BARE_NUMBER = re.compile(r"[\s:#]*(\d{3}\s?\d{3}\s?\d{3,4})(?![\d.,])")


def _beside_number(hit: _LabelHit, lines: list[Line]) -> list[Reading]:
    """The money on the row of a tax's label that the supplier's GST/HST or QST number follows ("HST 13%
    (123456782RT0001)  26.00"), when the row prints nothing else: with any other word on it, whose amount it is stays
    a person's to say."""
    line, after = hit.line, hit.line.text[hit.end :]
    numbers = [(a, b) for _n, a, b, _ok in find_gst_numbers(after)] + [(a, b) for _n, a, b in find_qst_numbers(after)]
    if not numbers and (bare := _BARE_NUMBER.match(after)):  # "TPS 123456782", without its RT or TQ part
        numbers = [bare.span(1)]
    if not numbers:
        return []
    known = [(hit.end - len(hit.label_text), hit.end), *((hit.end + a, hit.end + b) for a, b in numbers)]
    out: list[Reading] = []
    for o in lines:
        if o.box.page != line.box.page or abs(o.box.cy - line.box.cy) > 0.5 * min(o.box.height, line.box.height):
            continue
        text = o.text
        for a, b in known if o is line else ():
            text = text[:a] + " " * (b - a) + text[b:]
        if re.search(r"[^\W\d_]", text):
            return []
        for value, a, b in _amounts_in(text):
            if value and looks_like_money(text[a:b]):
                words = _span_words(o, a, b)
                out.append(Reading(hit.field, round(value, 2), text[a:b].strip(), _boxes(words),
                                   0.9 * hit.strength * _min_conf(words), "label-right+adds-up" + UNMEASURED))  # fmt: skip
    return out


def _taxes_proven(cands: dict[str, list[Reading]], hits: dict[str, list[_LabelHit]], lines: list[Line],
                  sign: int) -> None:  # fmt: skip
    """The taxes printed beside the supplier's number, which no label reads (its row is the number's), added to
    ``cands`` only when the invoice proves them: each at its tax's rate of the subtotal, and all of them together
    exactly what is missing between the subtotal and the total read. Else nothing changes (B-3800, B-3871). ``sign``: -1 for a
    credit printed without a sign."""
    first = {f: cands[f][0] for f in AMOUNT_FIELDS if cands.get(f)}
    if not {"subtotal", "grand_total"} <= set(first) or "tax_total" in first:
        return
    if any(TAKEN_OFF in r.method for r in first.values()):
        return  # a deposit before or after the tax: not settled here
    sub, charge = first["subtotal"].value, first["other_charges"].value if "other_charges" in first else 0.0
    found: dict[str, Reading] = {}
    for field in _TAX_FIELDS:
        for r in [r for h in hits.get(field, []) for r in _beside_number(h, lines)] if field not in first else ():
            r.value *= sign
            if any(abs(r.value - rate * base) <= 0.02 for rate in _RATES[field] for base in (sub, sub + charge)):
                if field in found and found[field].value != r.value:
                    return
                found[field] = r
    read = sum(r.value for f, r in first.items() if f != "grand_total")
    if found and abs(read + sum(r.value for r in found.values()) - first["grand_total"].value) < 0.005:
        cands.update({f: [r] for f, r in found.items()})
