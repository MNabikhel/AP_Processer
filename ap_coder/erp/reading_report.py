"""How the reading did (/reading-report, web/pages/reading_report.py; D-452): the invoices somebody added and approved,
as AP Coder read them (``ai_output``) against what the person approved (``final_output``), field by field.

Everything it needs was kept already. The reading is replaced only while nobody has worked on the invoice
(``Store.replace_proposal``), and what was marked for checking stays in its capture and its checks. The invoices are
``ai.training_export``'s: approved by a person who opened them, no demo invoice; nor the live demo's samples.

Each value counts once, as one of ``OUTCOMES``:

* ``SILENT``: corrected, and nothing on the screen had asked for a look: its badge was Verified or Likely, or it had
  none. A value is only taken as marked when the mark was about its reading (``ASKS``), so a doubt counts as silent.
* ``MARKED``: corrected, after its badge said Check or a check had said that it may be wrong.
* ``LEFT``: AP Coder read nothing, or gave the line no account, and the person filled it in.
* ``ACCEPTED``: approved as read. Nobody proved it right: a mistake the person missed is in here too.

``counts_text`` is the version to pass on: numbers and the fixed words of this file, nothing of any invoice.
"""

from __future__ import annotations

from pathlib import PurePath
from typing import Any

from ..ai.offline_coder import unsure
from ..capture.supplier import compare_key
from ..capture.types import CHECK, MISSING
from ..core.chart import join_account
from ..core.memory import pair_lines
from ..core.reference_data import UNASSIGNED
from ..core.store import APPROVED, Store
from .time_saved import OPEN_SETTING, read_seconds

SILENT, MARKED, LEFT, ACCEPTED = "silent", "marked", "left", "accepted"
OUTCOMES = {SILENT: "Corrected, shown as sure", MARKED: "Corrected, marked to check",
            LEFT: "Left blank, filled in", ACCEPTED: "Accepted as read"}  # fmt: skip
FEWEST = 10  # invoices, before any percentage is given
TAXES, ACCOUNT = "taxes", "account"
_TAX_PARTS = ("gst_amount", "hst_amount", "pst_amount", "qst_amount")
# Each value: its name on the page, and its fields in the capture.
FIELDS = {
    "vendor_name": ("Supplier", ("vendor_name",)),
    "invoice_number": ("Invoice number", ("invoice_number",)),
    "invoice_date": ("Invoice date", ("invoice_date",)),
    "subtotal": ("Subtotal", ("subtotal",)),
    TAXES: ("Taxes", _TAX_PARTS),
    "grand_total": ("Total", ("grand_total",)),
}
LABELS = {name: label for name, (label, _) in FIELDS.items()} | {ACCOUNT: "Account of each line"}
MONEY = ("subtotal", TAXES, "grand_total")
# The checks that ask the person to look at a value because it may be read wrong. The others under a field (a supplier
# not in the vendor list, a duplicate) say nothing of its reading.
ASKS: dict[str, tuple[str, ...]] = {
    "MISSING_VENDOR": ("vendor_name",), "VENDOR_PICKED_BY_ADDRESS": ("vendor_name",),
    "VENDOR_BY_TRADE_NAME": ("vendor_name",), "MISSING_INVOICE_NUMBER": ("invoice_number",),
    "INVOICE_DATE_NOT_FOUND": ("invoice_date",), "OLD_INVOICE_DATE": ("invoice_date",),
    "FUTURE_INVOICE_DATE": ("invoice_date",),
    "SUBTOTAL_MISMATCH": ("subtotal",), "TOTAL_MISMATCH": MONEY, "CAPTURE_TOTALS": MONEY, "NO_AMOUNTS_READ": MONEY,
    "SIGN_TO_CONFIRM": MONEY, "TAX_LINES_TOTAL_MISMATCH": (TAXES,), "TAX_CALC_MISMATCH": (TAXES,),
    "TAX_RATE_NONSTANDARD": (TAXES,), "TAX_TYPE_NOT_LEVIED": (TAXES,), "TAX_PROVINCE_DIFFERS": (TAXES,),
    "TAX_TWO_PROVINCES": (TAXES,), "TAX_REGIME_MISMATCH": (TAXES,), "TAX_BASE_MISMATCH": (TAXES,),
    "QST_ON_GST_INCLUSIVE": (TAXES,), "NO_TAX_CHARGED": (TAXES,), "HST_NOT_CHARGED": (TAXES,),
    "PROVINCIAL_TAX_NOT_CHARGED": (TAXES,),
}  # fmt: skip
# ... and those that ask for a look at a line's account.
ASKS_ACCOUNT = frozenset({"HISTORY_CONFLICT", "GL_UNKNOWN", "GL_IS_TAX_ACCOUNT", "ACCOUNT_NOT_IN_CHART",
                          "ACCOUNT_NOT_POSTABLE", "ACCOUNT_RESERVED", "ACCOUNT_CONTROL", "BU_INACTIVE",
                          "BU_NOT_IN_UNITS_REPORT"})  # fmt: skip


def _taxes(doc: dict[str, Any]) -> dict[str, float]:
    """The tax charged, by kind; a tax of 0.00 is none."""
    out: dict[str, float] = {}
    for t in doc.get("tax_lines") or []:
        kind = str(t.get("tax_type") or "")
        out[kind] = round(out.get(kind, 0.0) + float(t.get("tax_amount") or 0), 2)
    return {kind: out[kind] for kind in sorted(out) if out[kind]}


def _value(doc: dict[str, Any], name: str) -> tuple[Any, str]:
    """A value to compare and as the page shows it."""
    if name == TAXES:
        taxes = _taxes(doc)
        return taxes, ", ".join(f"{kind} {amount:,.2f}" for kind, amount in taxes.items()) or "no tax"
    raw = doc.get(name)
    return compare_key(name, raw), f"{raw:,.2f}" if isinstance(raw, int | float) else str(raw or "")


def _asked_fields(capture: dict[str, Any], issues: list[dict[str, Any]]) -> set[str]:
    """The values something on the review screen asked the person to look at: their badge said Check or Failed check
    (``invoice_reading.capture_confidence``), or a check doubted them (``ASKS``)."""
    read = capture.get("fields") or {}
    asked = {name for issue in issues for name in ASKS.get(issue.get("code") or "", ())}
    for name, (_, parts) in FIELDS.items():
        for field in (read[p] for p in parts if p in read):
            failed = any(r.startswith("check failed") for r in field.get("reasons") or [])
            if field.get("status") == CHECK or (failed and field.get("status") != MISSING):
                asked.add(name)
    return asked


def _nothing_read(name: str, was: Any, capture: dict[str, Any]) -> bool:
    """Whether a value was left blank: an empty box, or a 0.00 no reader found on the page. No tax is a reading."""
    if name == TAXES:
        return False
    status = ((capture.get("fields") or {}).get(name) or {}).get("status", MISSING)
    return was is None or (name in MONEY and not was and status == MISSING)


def _outcome(same: bool, blank: bool, asked: bool) -> str:
    if same:
        return ACCEPTED
    return LEFT if blank else MARKED if asked else SILENT


def _account(line: dict[str, Any], units: bool) -> str:
    """A line's account, with its business unit when a chart of accounts is loaded; "" for none."""
    code, unit = (str(line.get(c) or "") for c in ("predicted_gl_code", "predicted_cost_center"))
    if not code or code == UNASSIGNED:
        return ""
    return join_account(unit, code) if units and unit and unit != UNASSIGNED else code


def compare(read: dict[str, Any], final: dict[str, Any], capture: dict[str, Any], issues: list[dict[str, Any]],
            disputed: set[str], units: bool) -> dict[str, Any]:  # fmt: skip
    """One invoice: its ``values`` ({name, line, outcome, read, approved}), and its lines ``added``, ``removed`` and
    with another amount (``amounts``). ``issues``: the errors and warnings it had when it was read; ``disputed``: the
    line numbers the AI reviewer doubted; ``units``: accounts are whole strings."""
    asked = _asked_fields(capture, issues)
    values = []
    for name in FIELDS:
        (was, shown), (now, approved) = _value(read, name), _value(final, name)
        if was is None and now is None:
            continue  # not on the invoice
        outcome = _outcome(was == now, _nothing_read(name, was, capture), name in asked)
        values.append({"name": name, "line": None, "outcome": outcome, "read": shown, "approved": approved})
    doubted = disputed | {str(i.get("line_number")) for i in issues if i.get("code") in ASKS_ACCOUNT}
    lines = pair_lines(read.get("line_items") or [], final.get("line_items") or [])
    kept = [(before, after) for before, after in lines if before is not None]
    for before, after in kept:
        first, last = _account(before, units), _account(after, units)
        if not first and not last:
            continue
        number = after.get("line_number")
        guess = unsure(before.get("reasoning_justification")) or str(number) in doubted
        values.append({"name": ACCOUNT, "line": number, "outcome": _outcome(first == last, not first, guess),
                       "read": first, "approved": last})  # fmt: skip
    amounts = sum(abs(float(a.get("amount") or 0) - float(b.get("amount") or 0)) >= 0.005 for b, a in kept)
    return {"values": values, "added": len(lines) - len(kept),
            "removed": len(read.get("line_items") or []) - len(kept), "amounts": amounts}  # fmt: skip


def _is_sample(file_name: str) -> bool:
    """One of the live demo's invoices, by its file name (put in the folder a second time, it has a number after)."""
    from ..ops.live_demo import FIRST, NEXT

    return PurePath(file_name).name.startswith(tuple(PurePath(stem).name for stem in (*FIRST, *NEXT)))


def own_approved(store: Store) -> bool:
    """Whether an invoice that is not one of the demo's samples was approved."""
    return any(not _is_sample(r["file_name"]) for r in store.invoice_columns(("file_name",), status=APPROVED))


def compute(store: Store) -> dict[str, Any]:
    """The report: how many ``invoices``; the ``fields``, each with its count of every outcome; the ``corrections``
    (the silent ones first); the lines added, removed and with another amount; the seconds ``read`` and on ``screen``,
    each as (their sum, how many invoices were timed); and the approved invoices ``left_out``, by why."""
    from ..ai.training_export import training_invoices

    picked = training_invoices(store)
    own = [inv for inv in picked["invoices"] if not _is_sample(inv["file_name"])]
    samples = picked["demo"] + len(picked["invoices"]) - len(own)
    fields = {name: dict.fromkeys(OUTCOMES, 0) for name in LABELS}
    lines = {"added": 0, "removed": 0, "amounts": 0}
    corrections, units, opened = [], store.has_chart(), store.get_json(OPEN_SETTING, {})
    ids = [inv["id"] for inv in own]
    checks = {r["id"]: r["validation"] or {} for r in store.invoice_columns(("id", "validation"), ids=ids)}
    for inv in own:
        issues = [i for i in checks[inv["id"]].get("issues") or [] if i.get("severity") != "info"]
        review = (store.verification(inv["id"]) or {}).get("result") or {}
        found = compare(inv["ai_output"] or {}, inv["final_output"], store.get_capture(inv["id"]) or {}, issues,
                        {str(n) for n in review.get("lines") or {}}, units)  # fmt: skip
        for key in lines:
            lines[key] += found[key]
        for v in found["values"]:
            fields[v["name"]][v["outcome"]] += 1
            if v["outcome"] != ACCEPTED:
                label = "Account of line" if v["name"] == ACCOUNT else LABELS[v["name"]]
                corrections.append({**v, "id": inv["id"], "label": label,
                                    "vendor": inv["final_output"].get("vendor_name"),
                                    "number": inv["final_output"].get("invoice_number")})  # fmt: skip
    corrections.sort(key=lambda c: list(OUTCOMES).index(c["outcome"]))  # (the oldest invoice first within each)
    read = [s for inv in own if (s := read_seconds(inv["meta"] or {})) is not None]
    screen = [sum(opened[str(inv["id"])].values()) for inv in own if opened.get(str(inv["id"]))]
    return {"invoices": len(own), "fields": fields, "corrections": corrections, "lines": lines,
            "read": (sum(read), len(read)), "screen": (sum(screen), len(screen)),
            "left_out": {"samples": samples, "unopened": picked["unreviewed"] + picked["bulk"]}}  # fmt: skip


def share(count: dict[str, int], invoices: int) -> str:
    """The part of a value's counts accepted as read, "94%", rounded down; "" for under ``FEWEST`` invoices."""
    total = sum(count.values())
    return f"{100 * count[ACCEPTED] // total}%" if invoices >= FEWEST and total else ""


def counts_text(report: dict[str, Any]) -> str:
    """The version to pass on, whole: only counts, seconds and fixed words."""
    n = report["invoices"]
    rows = [f"AP Coder: how the reading did on {n} approved invoice{'' if n == 1 else 's'}", "Counts only.", ""]
    for name, count in report["fields"].items():
        said = share(count, n)
        rows.append(LABELS[name])
        rows += [f"  {words}: {count[key]}" + (f" ({said})" if said and key == ACCEPTED else "")
                 for key, words in OUTCOMES.items()]  # fmt: skip
    lines = report["lines"]
    rows += ["Lines of the invoices", f"  Added by the person: {lines['added']}"]
    rows += [f"  Removed by the person: {lines['removed']}", f"  With another amount: {lines['amounts']}", ""]
    for words, (seconds, timed) in (("Reading time", report["read"]), ("Time on the review screen", report["screen"])):
        rows.append(f"{words}: " + (f"{seconds:.1f} seconds in all, {timed} timed" if timed else "not timed"))
    rows += ["", "Accepted means that nobody corrected it. It does not prove that it is right."]
    if n < FEWEST:
        rows.append(f"Fewer than {FEWEST} invoices: too few for a percentage.")
    return "\n".join(rows) + "\n"
