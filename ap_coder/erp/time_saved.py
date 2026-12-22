"""The demo's "Time saved" page (/time-saved, web/pages/time_saved.py; D-440): the approved invoices keyed by hand,
estimated, beside the same ones in AP Coder, measured.

Nobody was timed keying them by hand: ``by_hand`` counts what a clerk would type of each invoice (``keyed``) and puts
the ``Assumptions`` on it, each with its source or called an assumption (``SOURCES``), all of them editable. The
estimate is a range: from the typing alone, at published speeds (``typing``), to all of it (D-443). With AP
Coder: the seconds it took to read the invoice (its ``timings_seconds`` and the page reader's), plus the seconds the
invoice was open on the review screen (``add_open_time``, from static/js/time_open.js), which only a demo records. An
invoice without both, or approved from the queue, is left out of the totals, never filled in.

Entry points: ``compute``, ``add_open_time``.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, fields
from typing import Any

from ..core.audit import HEADER_LABELS
from ..core.store import APPROVED, Store

ASSUMPTIONS_SETTING = "demo_time_assumptions"
OPEN_SETTING = "demo_open_seconds"  # {invoice id: {visit: seconds}}, written in a demo only
IDLE_SECONDS = 300  # with no key, click, scroll or mouse move for this long, the time stops counting (time_open.js)
TEXT_KEYS = 30  # a name, the terms or a description is typed up to this many characters
DATE_KEYS = 8  # a date typed without its dashes
_adding = threading.Lock()  # two tabs' times are added one after the other


@dataclass
class Assumptions:
    key_seconds: float = 0.2
    field_seconds: float = 1.2
    account_seconds: float = 10.0
    math_seconds: float = 20.0

    @classmethod
    def load(cls, store: Store) -> Assumptions:
        saved = store.get_json(ASSUMPTIONS_SETTING, {})
        return cls(**{f.name: float(saved[f.name]) for f in fields(cls) if f.name in saved})

    def save(self, store: Store) -> None:
        store.set_setting(ASSUMPTIONS_SETTING, json.dumps(asdict(self)))


KLM = "David Kieras, Using the Keystroke-Level Model to Estimate Execution Times, University of Michigan, 1993"
# Each assumption: (what it is, in seconds; where its starting value comes from)
SOURCES = {
    "key_seconds": ("Typing one key", f"0.2: an average skilled typist, 55 words a minute ({KLM})."),
    "field_seconds": ("Finding each value on the invoice",
                      f"1.2: one routine mental step, such as finding something on a page ({KLM})."),
    "account_seconds": ("Looking up an account", "10: our assumption, no published figure. Counted once for each "
                        "different account on an invoice, not for each line."),
    "math_seconds": ("Checking the taxes and the total", "20 an invoice: our assumption, no published figure."),
}  # fmt: skip


def keyed(doc: dict[str, Any]) -> dict[str, int]:
    """What a clerk would key of an approved invoice: how many ``values``, their ``keys`` (one more each, to go to the
    next box), its ``lines`` and its different ``accounts``."""
    lines = doc.get("line_items") or []
    texts = [doc.get("vendor_name"), doc.get("invoice_number"), doc.get("payment_terms")]
    texts += [li.get("description") for li in lines] + [li.get("predicted_gl_code") for li in lines]
    amounts = [doc.get("subtotal"), doc.get("grand_total")]
    amounts += [t.get("tax_amount") for t in doc.get("tax_lines") or []] + [li.get("amount") for li in lines]
    sizes = [min(len(str(t).strip()), TEXT_KEYS) for t in texts if str(t or "").strip()]
    sizes += [len(f"{float(a):.2f}") for a in amounts if a is not None]
    sizes += [DATE_KEYS] if doc.get("invoice_date") else []
    accounts = {li["predicted_gl_code"] for li in lines if li.get("predicted_gl_code")}
    return {"values": len(sizes), "keys": sum(sizes) + len(sizes), "lines": len(lines), "accounts": len(accounts)}


def typing(count: dict[str, int], a: Assumptions) -> float:
    """The low end of the estimate by hand: only the finding and typing of ``keyed``'s values, whose starting seconds
    are published; no account looked up, no tax or total checked."""
    return count["keys"] * a.key_seconds + count["values"] * a.field_seconds


def by_hand(count: dict[str, int], a: Assumptions) -> float:
    """The high end: ``typing``, plus the accounts and the math at our own assumptions. Picking an invoice up and
    moving to the next is in neither side: with AP Coder, the queue between two invoices is not timed."""
    return typing(count, a) + count["accounts"] * a.account_seconds + a.math_seconds


def add_open_time(store: Store, invoice_id: int, visit: str, seconds: float) -> None:
    """The seconds invoice ``invoice_id`` has been open in this ``visit`` of its review screen, so far: the page sends
    its running total, so one sent twice counts once."""
    with _adding:
        times = store.get_json(OPEN_SETTING, {})
        visits = times.setdefault(str(invoice_id), {})
        visits[visit] = max(seconds, visits.get(visit, 0.0))
        store.set_setting(OPEN_SETTING, json.dumps(times))


def _read_seconds(meta: dict[str, Any]) -> float | None:
    """How long AP Coder took to read an invoice, the page reader's own reading included. None: not measured (the ready
    made demo invoices of ``ops/demo.load_demo`` come with typical figures, not measured ones)."""
    timings = meta.get("timings_seconds")
    if meta.get("demo") or not timings:
        return None
    return sum(timings.values()) + float((meta.get("page_reader") or {}).get("seconds") or 0)


def _changed(approval: dict[str, Any], doc: dict[str, Any]) -> dict[str, int]:
    """What the person changed before approving, of all there was: the accounts, and the other values (the invoice's
    details, each line's description, amount and tax code, and the sales tax)."""
    what = [str(c.get("what") or "") for c in approval.get("changes") or []]
    accounts = sum(w.startswith("line ") and w.endswith(" GL") for w in what)
    lines = len(doc.get("line_items") or [])
    others = sum(doc.get(f) not in (None, "") for f in HEADER_LABELS) + 3 * lines + bool(doc.get("tax_lines"))
    return {"accounts": accounts, "of_accounts": lines, "others": len(what) - accounts, "of_others": others}


def compute(store: Store, a: Assumptions) -> dict[str, Any]:
    """The approved invoices with both times measured (``rows``), their totals in seconds, and how many approved ones
    are left out (``untimed``)."""
    times = store.get_json(OPEN_SETTING, {})
    rows, untimed = [], 0
    for light in store.list_invoices_full():
        if light["status"] != APPROVED:
            continue
        read, visits = _read_seconds(light["meta"]), times.get(str(light["id"]))
        approval = next(iter(store.events(light["id"], ["approved"], limit=1)), {}).get("detail") or {}
        if read is None or not visits or approval.get("bulk"):  # (from the queue, whose time is not measured)
            untimed += 1
            continue
        doc = (store.get_invoice(light["id"]) or {}).get("final_output") or {}
        count, on_screen = keyed(doc), sum(visits.values())
        rows.append({
            "id": light["id"], "vendor": doc.get("vendor_name"), "number": doc.get("invoice_number"), **count,
            "low": typing(count, a), "hand": by_hand(count, a),
            "read": read, "open": on_screen, "app": read + on_screen,
            "changed": _changed(approval, doc),
        })  # fmt: skip
    return {"rows": rows, "untimed": untimed, "low": sum(r["low"] for r in rows),
            "hand": sum(r["hand"] for r in rows), "app": sum(r["app"] for r in rows)}  # fmt: skip
