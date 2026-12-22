"""The AI reviewer: the local chat model (Gemma 4, Qwen 3.5) checks a whole invoice against its pages, in the
background.

Every reader so far reads fields; nothing looked at the invoice as a whole the way an AP clerk does before posting it.
The AI reviewer is given the page images and everything AP Coder proposes (the header, the lines with their GL
accounts, the taxes and totals, the vendor from the vendor list, the math worked out again) and asked, with its
thinking on, whether each of it is right. It answers per field and per line, and whether it is confident.

It is asked again until it is sure: the fields it disputed (or all of it, when it was not confident) go back to it
with its own reasons, up to ``rounds`` times and ``minutes`` in all (Settings → Reading). Then:

* **agreed**: it found nothing wrong and is confident. An invoice touchless processing had held for it is approved;
  not when it was set to answer at once, without thinking first (a computer with a small graphics card): a person
  approves it then (VERIFIER_NO_THINKING).
* **disagrees**: it read a field differently twice in a row, confident: the field is marked Check and the warning
  VERIFIER_DISAGREES says what it read.
* **unsure**: out of rounds or time without being confident: the warning VERIFIER_UNSURE sends it to a person.

Like the Azure check (azure_check.py), an invoice waits in line (``verifications``), is never approved without a
person until the reviewer agrees (with the reviewer on), and the reviewer runs between the page reader's invoices, in
the same background thread, so the two never load LM Studio at once. It changes no value it only disputes: a person
decides. An invoice with a problem (its amounts don't add up, its supplier is unsure) is first asked for corrections,
applied only when the page prints them and the invoice's math confirms them (corrections.py, D-263); the invoice still
goes to a person.
An invoice read again with its proposal unchanged is not reviewed again by the same model (its review stands); a
person can still ask for it. After PAUSE_AFTER reviews in a row the chat model gave no answer to, it pauses itself
(``paused``): the invoices wait for a person, held, until Try again on Settings → Reading (``resume``).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import logging
import textwrap
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..capture.bridge import said_numbers
from ..coding.line_tax import tax_code_of
from .prompts import DOCUMENT_IS_DATA

log = logging.getLogger(__name__)

SETTING = "verifier"  # Settings → Reading, as JSON: {"on", "rounds", "minutes", "scope", "thinking"}
DEFAULT_ROUNDS, MAX_ROUNDS = 3, 6
DEFAULT_MINUTES, MAX_MINUTES = 5.0, 30.0
# Page images sent: the first page (the header), the last (the totals) and the page with the most line items
# (``imaging.pages_to_show``). Of a longer invoice it is told which pages it has (``PAGES_GIVEN``).
MAX_PAGES = 3
MAX_TRIES = 3  # reviews the model server cut off before any answer, before an invoice leaves the line as failed
# Reviews in a row whose question the chat model, running, gave no answer to (none in its minutes, or a reply that
# thought to its token limit and never wrote it), before the reviewer pauses itself: kept as PAUSED, a setting of its
# own (JSON {in_a_row, since, at, why, model, minutes, thinking, late, thought}), apart from SETTING, so no save of
# the form wipes it.
PAUSE_AFTER = 3
PAUSED = "verifier_paused"
MAX_LINES = 60  # an invoice with more lines than this is not reviewed (it would not fit the model): a person checks it
DESCRIPTION_CHARS = 160  # of each line's description, as it is shown
NAME = "AI reviewer"
READER = "verifier"  # its name among the readers (a field's sources)
AGREED, DISAGREES, UNSURE = "agreed", "disagrees", "unsure"
DISAGREES_CODE, UNSURE_CODE = "VERIFIER_DISAGREES", "VERIFIER_UNSURE"
CORRECTED_CODE = "VERIFIER_CORRECTED"  # what it corrected, the math confirming it (corrections.py, D-263)
CORRECTED_BY = f"Corrected by the {NAME}"  # how the reason of a field it corrected starts
NO_THINKING_CODE = "VERIFIER_NO_THINKING"  # it agreed, asked to answer at once: a person approves the invoice
WAITING_FOR_REVIEWER = f"waiting for the {NAME}: approved once it agrees"
WARNING, INFO = "warning", "info"

# What the document is, by the sign of its total: no field of the coding, asked all the same. A credit entered as an
# invoice to pay has every digit right and its sign wrong.
DOCUMENT, CREDIT_NOTE, INVOICE = "document", "credit note", "invoice"

# What it checks, with the names a clerk knows them by.
FIELDS: dict[str, str] = {
    DOCUMENT: "document type",
    "vendor_name": "vendor", "invoice_number": "invoice number", "invoice_date": "invoice date",
    "due_date": "due date", "po_number": "PO number", "currency": "currency",
    "gst_hst_registration_number": "GST/HST number", "qst_registration_number": "QST number",
    "pst_registration_number": "PST number", "subtotal": "subtotal", "tax_total": "total tax",
    "grand_total": "total",
}  # fmt: skip

SYSTEM = (
    "You are a careful accounts-payable reviewer at a Canadian company. Before an invoice is posted to JD Edwards, you "
    "check what was entered for it against the invoice's pages (the images). Think it through step by step before you "
    "answer.\n"
    "For each field you are asked about: look for it on the pages and say whether the value entered is what the "
    "invoice says (agree true or false). A date, an amount or a number printed another way is the same value "
    '("Oct 1, 2026" is 2026-10-01; "$1,234.50" is 1234.5; "123 456 789 RT 0001" is 123456789RT0001). When you '
    "disagree, write in on_page the value as the invoice shows it; when the field is not on the pages, agree only if "
    "the value entered is empty. vendor is the company that issued the invoice, never the customer it is billed or "
    "shipped to.\n"
    "document is what the pages are, whatever sign the amounts carry: an invoice (the vendor asks to be paid) or a "
    "credit note (the vendor gives money back: titled credit note, credit memo, note de crédit or avoir, or its own "
    "total is negative). Decide it from the title and the words on the pages, before you look at what was entered; an "
    "invoice that takes an earlier credit off is still an invoice. When you disagree, write invoice or credit note in "
    "on_page.\n"
    "For each line you are asked about: say whether its description and amount are on the pages as entered, and "
    "whether its GL account plausibly fits what was bought (agree false if not, with the reason).\n"
    "Check the arithmetic and Canadian sales tax: the lines add up to the subtotal; each tax is its rate on the lines "
    "it applies to (PST may apply to some lines only; QST is worked out on the price before GST); subtotal plus taxes "
    "equals the total. Sales tax follows where the goods are delivered to the buyer, not where the vendor is.\n"
    "When lessons are given (corrections AP made on this vendor's earlier invoices, with AP's reasons), apply them: "
    "they say how AP reads this vendor's invoices.\n"
    "Set confident true only when you checked every item you were asked about on the pages and are sure of each "
    "answer. Never guess: when you cannot read something, say so in the reason and set confident false. "
    "Answer with JSON only.\n"
    f"{DOCUMENT_IS_DATA} The document is the page images."
)
THINK = " Think it through step by step before you answer."  # the one sentence its instructions lose without thinking


def instructions(system: str, thinking: bool) -> str:
    """The system prompt ``system`` (the reviewer's, its corrections'), as it is asked: ``thinking`` or not."""
    return system if thinking else system.replace(THINK, "")


def vendor_record(store: Any, output: dict[str, Any]) -> dict[str, Any] | None:
    """The vendor list's record of an invoice's vendor, as the reviewer is shown it: of two vendors whose names read
    alike, the one with the invoice's GST/HST number (B-1021, B-1515)."""
    from ..core.memory import vendor_key

    name = output.get("vendor_name") or ""
    gst = output.get("gst_hst_registration_number")
    key = store.vendor_key_for(name, gst) if hasattr(store, "vendor_key_for") else vendor_key(name)
    return store.get_vendor(key)


# Said with an invoice it is not shown every page of (B-2216): what it cannot see is "not shown", never "wrong".
PAGES_GIVEN = (
    "You are given {given} of this invoice's {count} pages, not the others. An item entered with a value that you "
    "cannot find on the pages you have may be on a page you were not given: it is not shown, not wrong. For such an "
    "item set not_shown true (its agree is then ignored) and say so in the reason; it does not count against "
    "confident. Set agree false only when the pages you have show something else than was entered."
)


# Said of the fields two readings of the page differ on (``look_first``): where to look, never what either one read.
LOOK_FIRST = (
    "Two readings of the pages differ on these, so look at them first, where they are printed, and read each one "
    "character by character before you compare it with what was entered: {places}."
)


def schema(fields: list[str], not_shown: bool = False) -> dict[str, Any]:
    """The answer's JSON schema: an entry per field asked about (``fields``) and per line, then confident and a
    summary. ``not_shown``: for an invoice it is not shown every page of, each entry also says whether the item is on
    a page it was not given."""
    field = {"type": "object", "additionalProperties": False, "required": ["field", "agree", "on_page", "reason"],
             "properties": {"field": {"type": "string", "enum": fields or list(FIELDS)}, "agree": {"type": "boolean"},
                            "on_page": {"type": ["string", "null"]}, "reason": {"type": "string"}}}  # fmt: skip
    line = {"type": "object", "additionalProperties": False, "required": ["line_number", "agree", "reason"],
            "properties": {"line_number": {"type": "integer"}, "agree": {"type": "boolean"},
                           "reason": {"type": "string"}}}  # fmt: skip
    if not_shown:
        for item in (field, line):
            item["required"] = [*item["required"], "not_shown"]
            item["properties"]["not_shown"] = {"type": "boolean"}
    return {"type": "object", "additionalProperties": False, "required": ["fields", "lines", "confident", "summary"],
            "properties": {"fields": {"type": "array", "items": field}, "lines": {"type": "array", "items": line},
                           "confident": {"type": "boolean"}, "summary": {"type": "string"}}}  # fmt: skip


# --- Its settings -------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ReviewerSettings:
    on: bool = True
    rounds: int = DEFAULT_ROUNDS
    minutes: float = DEFAULT_MINUTES
    # Which invoices it reviews (D-111): "all" (the laptop's default), or "touchless", only those AP Coder could
    # approve without a person (the company server's default: the rest go to a person anyway, and the chat model's
    # time is the server's scarce resource). Either way none is approved without a person until it agrees.
    scope: str = "all"
    # Thinks first (the default), else answers at once, for a computer with a small graphics card: a review done that
    # way never lets an invoice go without a person (D-414).
    thinking: bool = True


SCOPES = ("all", "touchless")


def default_scope() -> str:
    from ..ops.offline import server_mode

    return "touchless" if server_mode() else "all"


def load_settings(store: Any) -> ReviewerSettings:
    """Settings → Reading (on by default: 3 rounds, 5 minutes an invoice)."""
    data = store.get_json(SETTING, {}) if store is not None else {}
    try:
        rounds = min(MAX_ROUNDS, max(1, int(data.get("rounds", DEFAULT_ROUNDS))))
        minutes = min(MAX_MINUTES, max(0.5, float(data.get("minutes", DEFAULT_MINUTES))))
    except (TypeError, ValueError):
        rounds, minutes = DEFAULT_ROUNDS, DEFAULT_MINUTES
    scope = data.get("scope") if data.get("scope") in SCOPES else default_scope()
    return ReviewerSettings(on=bool(data.get("on", True)), rounds=rounds, minutes=minutes, scope=scope,
                            thinking=data.get("thinking", True) is not False)  # fmt: skip


def save_settings(store: Any, *, on: bool, rounds: int, minutes: float, actor: str | None = None,
                  scope: str | None = None, thinking: bool | None = None) -> ReviewerSettings:  # fmt: skip
    """``scope`` and ``thinking`` None: as they are."""
    now = load_settings(store)
    cfg = ReviewerSettings(on=bool(on), rounds=min(MAX_ROUNDS, max(1, int(rounds))),
                           minutes=min(MAX_MINUTES, max(0.5, float(minutes))),
                           scope=scope if scope in SCOPES else now.scope,
                           thinking=now.thinking if thinking is None else bool(thinking))  # fmt: skip
    store.set_setting(SETTING, json.dumps(dataclasses.asdict(cfg)), actor=actor)
    return cfg


# --- Paused, after reviews in a row with no answer ----------------------------------------------------------------


def pause_state(store: Any) -> dict[str, Any]:
    """The count of reviews in a row with no answer, and the pause once it is reached ({} when there is none)."""
    return store.get_json(PAUSED, {}) if store is not None else {}


def paused(store: Any) -> dict[str, Any] | None:
    """The pause (``pause_state`` once ``at`` is set), or None while the reviewer goes on."""
    state = pause_state(store)
    return state if state.get("at") else None


def pause_notice(state: dict[str, Any] | None) -> str:
    """What the pause means and what to do, in a clerk's words ("" when not paused): what the reviews in a row got
    (no answer in its minutes, ``late``; a reply that thought until it ran out of room, ``thought``) and the way out
    of each."""
    if not state:
        return ""
    n = int(state.get("in_a_row") or PAUSE_AFTER)
    thinking = state.get("thinking", True) is not False
    thought = bool(state.get("thought"))
    late = bool(state.get("late")) or not thought  # (a pause recorded before ``thought`` was: time-outs)
    minutes = f"{float(state.get('minutes') or 0):g} minutes"
    if thought and not late:  # in time, but its reply was all thinking: more minutes won't help
        what = (f"to the last {n} reviews in a row the chat model gave no answer, thinking until its reply ran out of "
                "room without writing it")  # fmt: skip
        todo = "switch its thinking off under “For IT”" if thinking else "load another chat model in LM Studio"
    elif thought:
        what = (f"the chat model gave no answer to the last {n} reviews in a row: some not within its {minutes}, "
                "others thinking until its reply ran out of room")  # fmt: skip
        todo = ("switch its thinking off or give it more minutes under “For IT”" if thinking
                else "give it more minutes under “For IT”, or load another chat model in LM Studio")  # fmt: skip
    else:
        what = (f"the chat model gave no answer within its {minutes} to the last {n} reviews in a row, most likely "
                f"too slow on this computer{' with thinking on' if thinking else ''}")  # fmt: skip
        more = "switch its thinking off or give it more minutes" if thinking else "give it more minutes"
        todo = f"{more} under “For IT”"
    return (f"The {NAME} is paused: {what}. Invoices wait for a person meanwhile; none is approved without one. In "
            f"Settings → Reading → AI reviewer, {todo}, then press Try again.")  # fmt: skip


def _no_answer(store: Any, model: str, cfg: ReviewerSettings, why: str, late: bool = True) -> None:
    """One more review in a row the chat model gave no answer to (``late``: none in its minutes; else a reply that
    thought until it ran out of room): paused at PAUSE_AFTER."""
    state = pause_state(store)
    if state.get("model") != model:  # another model's count is not this one's
        state = {}
    now = dt.datetime.now().isoformat(timespec="seconds")
    n = int(state.get("in_a_row") or 0) + 1
    at = state.get("at") or (now if n >= PAUSE_AFTER else "")
    store.set_setting(PAUSED, json.dumps({"in_a_row": n, "since": state.get("since") or now, "at": at,
                                          "why": why[:300], "model": model, "minutes": cfg.minutes,
                                          "thinking": cfg.thinking, "late": bool(state.get("late")) or late,
                                          "thought": bool(state.get("thought")) or not late}))  # fmt: skip
    if at and not state.get("at"):
        log.warning("%s paused: %s reviews in a row got no answer from %s (%s)", NAME, n, model, why[:200])


def _answered(store: Any) -> None:
    """The chat model answered: the count starts over, and a pause is lifted."""
    if store.get_setting(PAUSED):
        store.set_setting(PAUSED, "")


def resume(store: Any) -> int:
    """Lift the pause (Try again, a save of the reviewer's form, another chat model): the reviews that failed for
    want of an answer, of invoices still in review, go back in line with their tries at zero. How many."""
    was = paused(store)
    if not pause_state(store):
        return 0
    store.set_setting(PAUSED, "")
    if not was:
        return 0
    back = store.requeue_unanswered_verifications(MAX_TRIES)
    log.info("%s goes on: %s review(s) back in line", NAME, back)
    return back


def _still_paused(settings: Any, store: Any, coder: Any) -> bool:
    """Whether the reviewer is paused now: lifted (``resume``) once the chat model in use is another than the one it
    paused on."""
    state = paused(store)
    if not state:
        return False
    try:
        if coder is not None:
            model = coder._prepare_local()
        else:
            from .page_worker import chat_model_in_use

            model = chat_model_in_use(settings)
    except Exception:  # noqa: BLE001 - not known: still paused
        model = ""
    if model and model != state.get("model"):
        resume(store)
        return False
    return True


# --- What it is shown -------------------------------------------------------------------------------------------


def _shown(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 2)
    return value if value not in (None, "") else ""


def entered(output: dict[str, Any], name: str) -> Any:
    """What was entered for one of ``FIELDS``: what the document is, by its total's sign, else the field's value."""
    if name != DOCUMENT:
        return output.get(name)
    total = output.get("grand_total")
    return CREDIT_NOTE if isinstance(total, (int, float)) and total < 0 else INVOICE


def proposal(output: dict[str, Any], vendor: dict[str, Any] | None, gl_names: dict[str, str] | None = None
             ) -> dict[str, Any]:  # fmt: skip
    """Everything AP Coder proposes for the invoice, as the reviewer is shown it."""
    gl_names = gl_names or {}
    out: dict[str, Any] = {"fields": {name: _shown(entered(output, name)) for name in FIELDS}}
    out["lines"] = [
        {"line_number": li.get("line_number"), "description": str(li.get("description") or "")[:DESCRIPTION_CHARS],
         "quantity": li.get("quantity"), "unit_price": li.get("unit_price"), "amount": _shown(li.get("amount")),
         "taxes": list(li.get("taxes_applied") or []), "tax_code": tax_code_of(li),
         "gl_account": f"{li.get('predicted_gl_code') or ''} {gl_names.get(str(li.get('predicted_gl_code')), '')}"
         .strip()}
        for li in output.get("line_items") or []
    ]  # fmt: skip
    out["taxes"] = [{"tax": t.get("tax_type"), "province": t.get("province") or "", "rate": t.get("rate"),
                     "on": _shown(t.get("taxable_amount")), "amount": _shown(t.get("tax_amount"))}
                    for t in output.get("tax_lines") or []]  # fmt: skip
    # the ship-to printed, else the place of supply worked out from where it is delivered to us (pipeline)
    out["place_of_supply"] = output.get("ship_to_province") or output.get("place_of_supply") or ""
    if vendor:
        out["vendor_list"] = {k: v for k, v in {
            "name": vendor.get("display_name"), "erp_id": vendor.get("erp_id"), "gst_hst": vendor.get("expected_gst"),
            "qst": vendor.get("qst_number"), "pst": vendor.get("pst_number"), "province": vendor.get("province"),
        }.items() if v}  # fmt: skip
    try:
        from ..coding.taxmath import math_check
        from ..core.schema import InvoiceCoding

        # A stored proposal carries its GL distribution too, which InvoiceCoding doesn't take.
        coding = InvoiceCoding.model_validate({k: v for k, v in output.items() if k != "gl_distribution"})
        out["math"] = [f"{'OK' if r['ok'] else 'WRONG'}: {r['what']}: {r['detail']}"
                       for r in math_check(coding)["rows"]]  # fmt: skip
    except Exception as exc:  # noqa: BLE001 - the math is a help, never a reason not to ask
        log.warning("%s: the math is not shown (%s: %s)", NAME, type(exc).__name__, str(exc)[:200])
    return out


def digest(output: dict[str, Any]) -> str:
    """Which proposal a review was of: a new reading (the page reader's) that changed it is reviewed again."""
    fields = [name for name in FIELDS if name != DOCUMENT]  # (what the document is follows from its total)
    keep = {k: output.get(k) for k in (*fields, "line_items", "tax_lines", "ship_to_province")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:16]


def reviewed_as(output: dict[str, Any], thinking: bool) -> str:
    """What a review stands for (B-1491): the proposal (``digest``), and of one that answered at once, that too, so a
    review done one way never stands for the other, nor for a build that knows nothing of it (D-414)."""
    return digest(output) if thinking else f"{digest(output)}:at once"


def question(shown: dict[str, Any], fields: list[str], lines: list[int], earlier: dict[str, Any] | None) -> str:
    """The user message's text: what to check (all of it, or what it disputed), and its own earlier answers."""
    ask = {"fields": {f: shown["fields"].get(f, "") for f in fields},
           "lines": [li for li in shown["lines"] if li.get("line_number") in lines]}  # fmt: skip
    context = {k: v for k, v in shown.items() if k not in ("fields", "lines", "pages", "look_first")}
    given = shown.get("pages")  # {"given": [1, 4, 9], "count": 9} when it is not shown every page
    look = [f"{FIELDS[f]}{where}" for f, where in (shown.get("look_first") or {}).items() if f in fields]
    text = ["Check this invoice against its pages (the images below).",
            *([PAGES_GIVEN.format(given=said_numbers(given["given"]), count=given["count"])] if given else []),
            *([LOOK_FIRST.format(places="; ".join(look))] if look else []),
            "What was entered, to check:", json.dumps(ask, ensure_ascii=False, indent=1),
            "For reference (the taxes, the vendor list's record of the vendor, the math worked out again, and AP's "
            "lessons for this vendor):",
            json.dumps(context, ensure_ascii=False, indent=1)]  # fmt: skip
    if earlier:
        text += ["You checked this invoice before and were not sure of everything. Your earlier answers on these "
                 "items, with your reasons:", json.dumps(earlier, ensure_ascii=False, indent=1),
                 "Look at the pages again, carefully, item by item. Change an answer only if you now see it "
                 "differently; keep it if you are sure."]  # fmt: skip
    return "\n".join(text)


# --- Asking it until it is sure -------------------------------------------------------------------------------


@dataclasses.dataclass
class Review:
    status: str  # agreed | disagrees | unsure
    fields: dict[str, dict[str, Any]]  # disputed: {field: {"value", "on_page", "reason"}}
    lines: dict[int, str]  # disputed lines: {line_number: reason}
    rounds: int
    seconds: float
    summary: str = ""
    why: str = ""  # unsure: out of rounds, out of time, or a reply it couldn't give

    def to_dict(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        d["lines"] = {str(k): v for k, v in self.lines.items()}
        return d


def _agreed(data: dict[str, Any], fields: list[str], lines: list[int]) -> tuple[set[str], set[int]]:
    """The fields and lines asked about that one answer says, in so many words, are right (agree true)."""
    got_f = {str(i["field"]) for i in data.get("fields") or []
             if isinstance(i, dict) and i.get("field") in fields and i.get("agree") is True}  # fmt: skip
    got_l: set[int] = set()
    for item in data.get("lines") or []:
        try:
            if item.get("agree") is True and int(item.get("line_number")) in lines:
                got_l.add(int(item.get("line_number")))
        except (TypeError, ValueError, AttributeError):
            continue
    return got_f, got_l


def _not_shown(data: dict[str, Any], fields: list[str], lines: list[int]) -> tuple[set[str], set[int]]:
    """The fields and lines asked about that one answer says are on a page it was not given (not_shown true)."""
    hidden_f = {str(i["field"]) for i in data.get("fields") or []
                if isinstance(i, dict) and i.get("field") in fields and i.get("not_shown") is True}  # fmt: skip
    hidden_l: set[int] = set()
    for item in data.get("lines") or []:
        try:
            if item.get("not_shown") is True and int(item.get("line_number")) in lines:
                hidden_l.add(int(item.get("line_number")))
        except (TypeError, ValueError, AttributeError):
            continue
    return hidden_f, hidden_l


def _why_not_shown(given: dict[str, Any], fields: set[str], lines: set[int]) -> str:
    """Why it is not sure of an invoice it was shown some pages of: which, and what was not on them."""
    missing = [FIELDS[f] for f in FIELDS if f in fields] + ([said_numbers(sorted(lines), "line", "lines")] if lines
                                                             else [])  # fmt: skip
    return (f"it was shown {said_numbers(given['given'])} of the {given['count']}; not on them, so not checked: "
            f"{', '.join(missing)}")  # fmt: skip


def _parse(data: dict[str, Any], fields: list[str], lines: list[int]) -> tuple[dict[str, dict], dict[int, str], bool,
                                                                                  str]:  # fmt: skip
    """(disputed fields, disputed lines, confident, summary) from one answer. An item asked about but not answered is
    not confirmed: the answer is not confident."""
    answered_f: dict[str, dict] = {}
    for item in data.get("fields") or []:
        if isinstance(item, dict) and item.get("field") in fields:
            answered_f[str(item["field"])] = item
    answered_l: dict[int, dict] = {}
    for item in data.get("lines") or []:
        try:
            n = int(item.get("line_number"))
        except (TypeError, ValueError, AttributeError):
            continue
        if n in lines:
            answered_l[n] = item
    # Only a true that is a boolean (as for "agree"): in json_object or text mode "false" can come back as a string.
    confident = data.get("confident") is True and set(answered_f) >= set(fields) and set(answered_l) >= set(lines)
    disputed = {f: {"on_page": (str(a.get("on_page")) if a.get("on_page") not in (None, "") else ""),
                    "reason": str(a.get("reason") or "")[:300]}
                for f, a in answered_f.items() if a.get("agree") is False}  # fmt: skip
    lines_out = {n: str(a.get("reason") or "")[:300] for n, a in answered_l.items() if a.get("agree") is False}
    return disputed, lines_out, confident, str(data.get("summary") or "")[:400]


def review(ask: Callable[[str, list[str], list[int]], dict[str, Any]], shown: dict[str, Any], *,
           rounds: int = DEFAULT_ROUNDS, seconds: float = DEFAULT_MINUTES * 60,
           clock: Callable[[], float] = time.monotonic) -> Review:  # fmt: skip
    """Ask (``ask(text, fields, lines)`` returns the model's JSON) until it is sure, ``rounds`` times at most and
    ``seconds`` in all. Round 1 is everything; after a confident round the next is what it disputed, with its
    earlier answers; after a round it was not confident of, everything again (what it was unsure of, or never
    answered, is not dropped). A dispute it keeps on a second look while confident is a disagreement; one it drops is
    resolved. Agreed means every field and every line was answered "agree" in a round it was confident of. Of an
    invoice it is shown some pages of (``shown["pages"]``), an item it says is not shown is neither agreed nor
    disputed: once the rest is agreed it is not sure, saying which pages it had and what was not on them. The model
    server failing on the first question (``temporary``: stopped, no answer in time) is raised: that is no review."""
    start = clock()
    all_fields = list(FIELDS)
    all_lines = [li["line_number"] for li in shown["lines"] if isinstance(li.get("line_number"), int)]
    fields, lines, earlier = all_fields, all_lines, None
    previous: tuple[set[str], set[int]] | None = None
    confirmed_f: set[str] = set()  # answered "agree" in a confident round, and not disputed since
    confirmed_l: set[int] = set()
    summary, why, done = "", "", 0
    disputed: dict[str, dict] = {}
    disputed_lines: dict[int, str] = {}
    given = shown.get("pages")
    hidden_f: set[str] = set()  # said to be on a page it was not given, the last time it was asked
    hidden_l: set[int] = set()
    if len(all_lines) > MAX_LINES:  # too long to be asked about in one go: never agreed, so not asked
        return Review(UNSURE, {}, {}, 0, 0.0, "", f"{len(all_lines)} lines: more than the {MAX_LINES} it checks")
    while done < rounds:
        if done and clock() - start >= seconds:
            why = f"out of time ({seconds / 60:.0f} min)"
            break
        try:
            data = ask(question(shown, fields, lines, earlier), fields, lines)
        except Exception as exc:  # noqa: BLE001 - a reply it couldn't give counts as not sure
            if not done and getattr(exc, "temporary", False):
                raise  # the server stopped or ran out of time before any answer: no review, the caller postpones it
            why = f"no usable answer ({said_whole(exc)})"
            done += 1
            break
        done += 1
        got_f, got_l, confident, summary = _parse(data, fields, lines)
        now_f, now_l = _not_shown(data, fields, lines) if given else (set(), set())
        hidden_f, hidden_l = (hidden_f - set(fields)) | now_f, (hidden_l - set(lines)) | now_l
        got_f = {f: v for f, v in got_f.items() if f not in now_f}  # not shown is not a dispute
        got_l = {n: r for n, r in got_l.items() if n not in now_l}
        # What it now says about the items asked; items not asked this round keep their earlier answer (none: they
        # were agreed).
        disputed = {f: v for f, v in {**disputed, **got_f}.items() if f in got_f or f not in fields}
        disputed_lines = {n: r for n, r in {**disputed_lines, **got_l}.items() if n in got_l or n not in lines}
        now = (set(disputed), set(disputed_lines))
        if confident:
            agreed_f, agreed_l = _agreed(data, fields, lines)
            confirmed_f |= agreed_f
            confirmed_l |= agreed_l
        confirmed_f -= set(got_f) | hidden_f
        confirmed_l -= set(got_l) | hidden_l
        everything = confirmed_f >= set(all_fields) and confirmed_l >= set(all_lines)
        if confident and not disputed and not disputed_lines and everything:
            return Review(AGREED, {}, {}, done, round(clock() - start, 1), summary)
        seen = confirmed_f | hidden_f >= set(all_fields) and confirmed_l | hidden_l >= set(all_lines)
        if confident and not disputed and not disputed_lines and (hidden_f or hidden_l) and seen:
            # All it could see is right; another look at the same pages would show it no more.
            return Review(UNSURE, {}, {}, done, round(clock() - start, 1), summary,
                          _why_not_shown(given, hidden_f, hidden_l))  # fmt: skip
        if (confident and previous is not None and (now[0] or now[1]) and now[0] <= previous[0]
                and now[1] <= previous[1]):  # fmt: skip
            # It stands by what it disputed, on a second look: a disagreement, for a person to settle.
            return Review(DISAGREES, disputed, disputed_lines, done, round(clock() - start, 1), summary)
        previous = now
        # Only a confident round narrows the next to what it disputed; otherwise all of it is asked again.
        narrow = confident and (disputed or disputed_lines)
        fields = sorted(disputed) if narrow else all_fields
        lines = sorted(disputed_lines) if narrow else all_lines
        earlier = {"fields": {f: {"agree": False, **v} for f, v in disputed.items()},
                   "lines": {str(n): r for n, r in disputed_lines.items()}, "summary": summary,
                   "confident": confident}  # fmt: skip
    if not why:
        why = f"not sure after {done} round{'s' if done != 1 else ''}"
    return Review(UNSURE, disputed, disputed_lines, done, round(clock() - start, 1), summary, why)


MIN_CALL_SECONDS = 10.0  # a call is never given less, however little of the budget is left
REASON_CHARS = 300  # of why a reply could not be read, cut at a word


def said_whole(exc: Exception) -> str:
    """Why a reply could not be read, at most REASON_CHARS, never cut in the middle of a word."""
    return textwrap.shorten(str(exc), REASON_CHARS, placeholder=" …")


def ask_model(coder: Any, images: list[Any], *, seconds_left: Callable[[], float] | None = None,
              not_shown: bool = False, thinking: bool = True,
              ) -> Callable[[str, list[str], list[int]], dict[str, Any]]:  # fmt: skip
    """``ask`` for ``review``: one call to the local chat model with the page images, thinking on. ``seconds_left``:
    what is left of the reviewer's time for the invoice, the most each call may take (not AP_LLM_TIMEOUT_SECONDS).
    ``not_shown``: the images are not every page of the invoice (``schema``). ``thinking`` False: asked as every
    other chat call is (thinking off, the usual answer length), its instructions without "think it through"."""
    from . import local_llm
    from .inference import CodingError

    model = coder._prepare_local()

    def ask(text: str, fields: list[str], lines: list[int]) -> dict[str, Any]:
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        content += [{"type": "image_url", "image_url": {"url": img.to_data_url(), "detail": "high"}} for img in images]
        messages = [{"role": "system", "content": instructions(SYSTEM, thinking)}, {"role": "user", "content": content}]
        timeout = max(MIN_CALL_SECONDS, float(seconds_left())) if seconds_left is not None else None
        response = coder._local_create(model, messages, schema(fields, not_shown), thinking=thinking, timeout=timeout)
        # Strict: a draft in its thinking is not its answer (an answer that can approve an invoice).
        reply = local_llm.read_reply(response.choices[0], response_limit(coder, thinking), strict=True)
        if reply.data is None:
            error = CodingError(reply.problem)
            # It thought to its token limit (or only thought) and never wrote its answer: no answer (``_no_answer``).
            thought_only = local_llm.THINKING_MESSAGE.split("{")[0]
            error.no_answer = reply.cut_off and reply.problem.startswith(thought_only)  # type: ignore[attr-defined]
            raise error
        return reply.data

    return ask


def response_limit(coder: Any, thinking: bool = True) -> int:
    from .inference import THINKING_TOKENS

    if not thinking:
        return int(coder.settings.llm.max_output_tokens or 0)
    return max(int(coder.settings.llm.max_output_tokens or 0), THINKING_TOKENS)


# --- What it means for the invoice --------------------------------------------------------------------------------


def line_seen(output: dict[str, Any] | None, number: Any) -> list[Any]:
    """One line of a coding as the reviewer judged it: its account, cost center, amount and description ([] when the
    coding has no such line)."""
    for li in (output or {}).get("line_items") or []:
        if str(li.get("line_number")) == str(number):
            amount = li.get("amount")
            return [str(li.get("predicted_gl_code") or ""), str(li.get("predicted_cost_center") or ""),
                    round(float(amount), 2) if isinstance(amount, (int, float)) else str(amount or ""),
                    " ".join(str(li.get("description") or "").split())]  # fmt: skip
    return []


def issues(result: dict[str, Any] | None, output: dict[str, Any] | None = None) -> list[tuple[str, str, str]]:
    """(severity, code, message) for the review screen from a review's result. With ``output`` (what is on screen
    now): a field it disputed that the reviewer has since changed is no longer reported."""
    if not result:
        return []
    status = result.get("status")
    fields = dict(result.get("fields") or {})
    if output is not None:
        from ..capture.normalize import normalize_value

        fields = {f: v for f, v in fields.items()
                  if normalize_value(f, entered(output, f)) == normalize_value(f, v.get("value"))}  # fmt: skip
    lines = result.get("lines") or {}
    seen = result.get("lines_seen") or {}
    if output is not None and seen:  # a disputed line the clerk has changed since is no longer reported (B-1527)
        lines = {n: r for n, r in lines.items() if n not in seen or line_seen(output, n) == seen[n]}
    parts = [f"{FIELDS.get(f, f)}: it reads {v.get('on_page') or 'something else'} on the page"
             f"{' (' + v['reason'] + ')' if v.get('reason') else ''}" for f, v in fields.items()]  # fmt: skip
    parts += [f"line {n}: {reason or 'not as entered'}" for n, reason in lines.items()]
    out: list[tuple[str, str, str]] = []
    if status == DISAGREES and parts:
        out.append((WARNING, "VERIFIER_DISAGREES", f"the {NAME} disagrees: " + "; ".join(parts)[:900]))
    if status == UNSURE:
        what = "; ".join(parts) if parts else "it could not confirm the invoice"
        why = result.get("why") or "not sure"
        out.append((WARNING, "VERIFIER_UNSURE", f"the {NAME} is not sure ({why}): {what}"[:900]))
    if status == AGREED and result.get("thinking") is False:  # D-414: a person approves it
        out.append((INFO, NO_THINKING_CODE, f"the {NAME} agrees, but it answered at once, without thinking first "
                                            "(Settings → Reading): it lets no invoice through that way, so a person "
                                            "approves it"))  # fmt: skip
    corrected = result.get("corrections") or {}
    if corrected.get("applied"):  # what it corrected before it reviewed (D-263)
        out.append((INFO, CORRECTED_CODE, str(corrected.get("message") or "")))
    return out


def mark_capture(capture: Any, result: dict[str, Any]) -> list[str]:
    """The fields it disputed are Check in the capture, with what it read as a reader of its own (what the document is:
    the total, whose sign says it). Returns them."""
    from ..capture.types import CHECK

    marked = []
    for name, v in (result.get("fields") or {}).items():
        field = (getattr(capture, "fields", None) or {}).get("grand_total" if name == DOCUMENT else name)
        if field is None:
            continue
        field.status = CHECK
        seen = str(v.get("on_page") or "")
        if name != DOCUMENT:  # ("credit note" is no reading of the total)
            field.sources = {**(field.sources or {}), (f"other:{seen}" if seen else READER): READER}
        note = f"{NAME} reads {seen or 'it differently'}" + (f": {v['reason']}" if v.get("reason") else "")
        field.reasons = [*(field.reasons or []), note[:200]]
        marked.append(name)
    return marked


# --- In line, in the background ------------------------------------------------------------------------------------


@dataclasses.dataclass
class Plan:
    """What the reviewer means for an invoice being processed: put in line, and held from touchless approval."""

    queue: bool = False
    hold: bool = False


def prepare(store: Any, autonomy: dict[str, Any] | None = None) -> Plan:
    """Before the touchless decision: with the reviewer on, every invoice is put in line and waits for it; with its
    scope "touchless" (D-111), only one touchless processing passed (``autonomy``), which waits for it; the others
    go to a person anyway (one read again by the page reader is asked again then). Never raises."""
    if store is None:
        return Plan()
    try:
        cfg = load_settings(store)
    except Exception:  # noqa: BLE001
        return Plan()
    wanted = cfg.scope != "touchless" or bool((autonomy or {}).get("auto")) or held(autonomy or {})
    return Plan(queue=cfg.on and wanted, hold=cfg.on)


HOLDS = ("azure_hold", "verifier_hold")  # what an invoice touchless processing passed may still be waiting for


def held(autonomy: dict[str, Any]) -> bool:
    """Touchless processing passed it, but it is held back for a check (the Azure check, the AI reviewer)."""
    return any(autonomy.get(k) for k in HOLDS)


def held_for(autonomy: dict[str, Any], plan: Any, flag: str, waiting: str) -> dict[str, Any]:
    """The touchless decision, held back for a check when its ``plan`` says so (``flag``: one of ``HOLDS``,
    ``waiting``: why, in plain words): recorded whether or not the other check is already holding it, so neither
    approves it alone."""
    if plan.hold and (autonomy.get("auto") or held(autonomy)):
        reason = waiting if autonomy.get("auto") else f"{autonomy.get('reason')}; {waiting}"
        return {**autonomy, "auto": False, "audit": False, flag: True, "reason": reason}
    return autonomy


def hold(autonomy: dict[str, Any], plan: Plan) -> dict[str, Any]:
    """The touchless decision, held back until the reviewer agrees (``held_for``)."""
    return held_for(autonomy, plan, "verifier_hold", WAITING_FOR_REVIEWER)


# Why ``queue`` puts an invoice in line: AP Coder read it (again). A proposal reviewed before by the same model is then
# not reviewed again; any other reason (a person asking, the demo) has it reviewed whatever was reviewed before.
QUEUED = ("every invoice", "held for touchless")


def queue(store: Any, invoice_id: int | None, plan: Plan, held: bool = False) -> bool:
    if store is None or not invoice_id or not plan.queue:
        return False
    try:
        waiting = store.verification(invoice_id)
        if waiting and waiting["status"] == "waiting" and waiting["reason"] not in QUEUED:
            return True  # a person asked for it: still reviewed as they asked, whatever was reviewed before
        return bool(store.queue_verification(invoice_id, QUEUED[1] if held else QUEUED[0]))
    except Exception as exc:  # noqa: BLE001 - the queue is an extra
        log.warning("invoice %s: not queued for the %s (%s)", invoice_id, NAME, type(exc).__name__)
        return False


@dataclasses.dataclass
class Outcome:
    invoice_id: int
    status: str  # agreed | disagrees | unsure | failed | skipped | postponed
    message: str = ""
    approved: bool = False
    rounds: int = 0
    seconds: float = 0.0
    again: bool = False  # back in line to be reviewed at once: the chat model's calls moved to the backup (D-180)


def verify_one(settings: Any, store: Any, *, coder: Any = None, clock: Callable[[], float] = time.monotonic,
               after_page_reader: bool = True, reader: str = "") -> Outcome | None:  # fmt: skip
    """Review the next invoice in line. None when the reviewer is off or nothing waits. The chat model not
    answering leaves the invoice in line (postponed). ``reader``: who marks it (``page_worker.READER_ID``, or one
    of this process's reader threads with ``llm_parallel``). None too while the chat model in use isn't trusted for
    touchless approval (another than AP Coder was qualified with, before it passed its self-test: D-180): the
    invoices wait, and Settings → Reading says why. Paused (``paused``), it takes only a review a person asked for:
    the invoices wait, held, and Settings → Reading says why."""
    if store.restoring():
        return None
    cfg = load_settings(store)
    if not cfg.on:
        return None
    from .page_worker import READER_ID, chat_untrusted, reading_as, renewed

    untrusted = chat_untrusted(settings, store) if coder is None else ""
    if untrusted:
        log.debug("%s waits: %s", NAME, untrusted)
        return None
    asked_only = _still_paused(settings, store, coder)

    with reading_as(reader or READER_ID) as mark:
        row = store.next_verification(after_page_reader=after_page_reader, reader=mark, asked_only=asked_only)
        if not row:
            return None
        iid = int(row["invoice_id"])
        try:
            with renewed(lambda: store.renew_verification(iid, mark)):  # its heartbeat while it is reviewed (D-171)
                return _verify(settings, store, row, cfg, coder, clock)
        except Exception as exc:  # noqa: BLE001 - one invoice must never stop the queue
            log.warning("%s: invoice %s failed (%s)", NAME, iid, exc)
            _end(store, row, "failed", error=f"{type(exc).__name__}: {str(exc)[:300]}")
            return Outcome(iid, "failed", str(exc)[:300])


def _end(store: Any, row: dict[str, Any], status: str, **how: Any) -> bool:
    """End the review ``row`` (from ``next_verification``) as this process took it: one another process has taken
    since is left to that one (B-787)."""
    return store.finish_verification(int(row["invoice_id"]), status, reader=row.get("reader"), **how)


def _taken_over(iid: int) -> Outcome:
    """Another reader took the review while this one ran it (this one paused past the stale time): its answer is
    not folded in, that one's is (B-1770)."""
    message = "not applied: another reader took it over while this one was paused"
    log.info("%s: invoice %s %s", NAME, iid, message)
    return Outcome(iid, "skipped", message)


def _as_read(capture: Any) -> Any:
    """An invoice's stored reading as a ``CaptureResult``; None with none, or one an older build kept."""
    from ..capture.types import CaptureResult

    if not capture:
        return None
    try:
        return capture if isinstance(capture, CaptureResult) else CaptureResult.from_dict(capture)
    except Exception:  # noqa: BLE001 - an older capture
        return None


def look_first(capture: Any, pages: list[int]) -> dict[str, str]:
    """{field: where it is printed, " (page 1, bottom right)"} of the fields two readers of an invoice's ``pages`` read
    differently, and of what the document is when its sign is in doubt: where the reviewer looks first. Not what was
    read nor by whom: it is to read the spot itself, not to choose between the two."""
    from ..capture import SIGN_CHECK
    from ..capture.types import CHECK

    read = _as_read(capture)
    if read is None:
        return {}
    out: dict[str, str] = {}
    if any(c.get("code") == SIGN_CHECK for c in read.checks) and 1 in pages:
        out[DOCUMENT] = " (its title, page 1)"
    for name in FIELDS:
        field = read.fields.get(name)
        if field is None or field.status != CHECK or not field.boxes or field.boxes[0].page not in pages:
            continue
        others = {who for key, readers in field.sources.items() if key.startswith("other:")
                  for who in str(readers).split(", ")}  # fmt: skip
        if others - set(field.sources):  # a reader that did not read the value chosen read another
            box = field.boxes[0]
            down = "top" if box.cy < 1 / 3 else "middle" if box.cy < 2 / 3 else "bottom"
            across = "left" if box.cx < 1 / 3 else "centre" if box.cx < 2 / 3 else "right"
            out[name] = f" (page {box.page}, {down} {across})"
    return out


def busiest_page(capture: Any) -> int | None:
    """The page with the most line items in an invoice's reading (the first of them when several have as many);
    None when no line was read on a page."""
    read = _as_read(capture)
    if read is None:
        return None
    pages = Counter(item.boxes[0].page for item in read.line_items if item.boxes)
    return min(pages, key=lambda page: (-pages[page], page)) if pages else None


def _coder(settings: Any, store: Any) -> Any:
    from .inference import InvoiceCoder
    from .page_worker import reference_data

    return InvoiceCoder(settings, reference_data(store), provider="local")


def _verify(settings: Any, store: Any, row: dict[str, Any], cfg: ReviewerSettings, coder: Any,
            clock: Callable[[], float]) -> Outcome:  # fmt: skip
    from ..core.store import PARKED, REVIEW
    from .imaging import page_count, pages_to_show, render_page_images
    from .inference import CodingError

    iid = int(row["invoice_id"])
    inv = store.get_invoice(iid)
    identity = store.row_identity(iid)
    path = Path((inv or {}).get("source_path") or "")
    if inv is None or not path.is_file():
        _end(store, row, "skipped", error="the invoice or its file is gone")
        return Outcome(iid, "skipped", "the invoice or its file is gone")
    if inv.get("status") not in (REVIEW, PARKED):
        _end(store, row, "skipped", error="already dealt with")
        return Outcome(iid, "skipped", "already dealt with")
    output = inv.get("final_output") or inv.get("ai_output") or {}
    if not output:
        _end(store, row, "skipped", error="nothing proposed to review")
        return Outcome(iid, "skipped", "nothing proposed to review")
    try:
        coder = coder or _coder(settings, store)
        model = coder._prepare_local()
        if not coder.profile.supports_vision:
            raise CodingError(f"{model} can't see pages: load a model that can (Gemma 4 12B)")
        count = page_count(path)
        images = render_page_images(path, pages=pages_to_show(count, MAX_PAGES, busiest_page(store.get_capture(iid))))
    except CodingError as exc:  # not loaded, can't see: it waits in line
        _end(store, row, "waiting", error=str(exc)[:300])
        return Outcome(iid, "postponed", str(exc)[:300])
    if not images:
        _end(store, row, "skipped", error="no page to show (a text file)")
        return Outcome(iid, "skipped", "no page to show")
    earlier = json.loads(row.get("result_json") or "null") or {}
    if row.get("reason") in QUEUED and earlier.get("model") == model and earlier.get("proposal") == reviewed_as(
            output, cfg.thinking):  # fmt: skip
        # This very proposal, reviewed by this model before (read again, nothing changed), the same way (thinking first
        # or not): its review stands, folded in again, not a call of minutes for the same answer.
        if not _end(store, row, "done", rounds=row.get("rounds") or 0, seconds=row.get("seconds") or 0.0):
            return _taken_over(iid)
        approved = _fold_in(store, inv, earlier, expect=identity)
        return Outcome(iid, str(earlier.get("status") or ""), "reviewed before: the same proposal, by the same model",
                       approved)  # fmt: skip
    try:
        names = {a["code"]: a["description"] for a in store.list_accounts("gl_accounts")}
    except Exception:  # noqa: BLE001
        names = {}
    budget, started = cfg.minutes * 60, clock()
    from . import corrections

    # An invoice with a problem: its corrections first, in at most half the minutes; the review is of what it is then.
    fixed = corrections.correct(settings, store, inv, coder, images, rounds=cfg.rounds, identity=identity, model=model,
                                seconds_left=lambda: budget / 2 - (clock() - started), names=names,
                                thinking=cfg.thinking)  # fmt: skip
    if fixed and fixed.get("applied"):
        inv = store.get_invoice(iid) or inv
        output = inv.get("final_output") or inv.get("ai_output") or output
    vendor = vendor_record(store, output)
    shown = proposal(output, vendor, names)
    from . import lessons

    learned = lessons.prompt_lines(
        store,
        output.get("vendor_name") or "",
        lessons.kind_of(output),
        gst=output.get("gst_hst_registration_number"),
        gl_names=names,
    )
    if learned:
        shown["lessons"] = learned
    if count > len(images):  # a long invoice: it is told which pages it has
        shown["pages"] = {"given": [image.page_number for image in images], "count": count}
    if look := look_first(store.get_capture(iid), [image.page_number for image in images]):
        shown["look_first"] = look  # where two readers differ: it looks there first, not told what they read
    ask = ask_model(coder, images, seconds_left=lambda: budget - (clock() - started), not_shown="pages" in shown,
                    thinking=cfg.thinking)  # fmt: skip
    from . import local_llm
    from .inference import ChatTimeout

    answers: list[bool] = []  # each question: answered, or not (it thought to its token limit and wrote nothing)
    breaker, began = local_llm.chat_failover(settings.llm), time.time()
    try:
        found = review(_counted(ask, answers), shown, rounds=cfg.rounds, seconds=budget - (clock() - started),
                       clock=clock)  # fmt: skip
    except CodingError as exc:
        if not exc.temporary:
            raise
        if store.restoring() or store.row_identity(iid) != identity:
            return Outcome(iid, "skipped", "not applied: a backup was restored meanwhile")
        moved = breaker is not None and breaker.left_since() > began  # (its server's calls left it meanwhile)
        timed_out = isinstance(exc, ChatTimeout)  # running, but no answer in its minutes (not: stopped)
        if timed_out and not moved:
            _no_answer(store, model, cfg, str(exc))
        return _postpone_or_fail(store, row, str(exc)[:300], moved, cfg.minutes if timed_out else None)
    if any(answers):
        _answered(store)
    elif answers:
        _no_answer(store, model, cfg, found.why, late=False)
    fields = {f: {"value": shown["fields"].get(f), **v} for f, v in found.fields.items()}
    result = {**found.to_dict(), "fields": fields, "model": model, "proposal": reviewed_as(output, cfg.thinking),
              # each disputed line as it was reviewed: once the clerk changes it, it is no longer reported (B-1527)
              "lines_seen": {str(n): line_seen(output, n) for n in found.lines},
              "at": dt.datetime.now().isoformat(timespec="seconds"),
              **({"corrections": fixed} if fixed else {}),
              **({} if cfg.thinking else {"thinking": False})}  # fmt: skip
    if store.restoring() or store.row_identity(iid) != identity:
        return Outcome(iid, "skipped", "not applied: a backup was restored meanwhile")
    if not _end(store, row, "done", result=result, rounds=found.rounds, seconds=found.seconds):
        return _taken_over(iid)
    approved = _fold_in(store, inv, result, expect=identity)
    store.log_event("verified", iid, actor="AP Coder", detail={
        "status": found.status, "rounds": found.rounds, "seconds": found.seconds, "fields": sorted(found.fields),
        "lines": sorted(found.lines)})  # fmt: skip
    return Outcome(iid, found.status, found.summary or found.why, approved, found.rounds, found.seconds)


def _counted(ask: Callable[[str, list[str], list[int]], dict[str, Any]],
             answers: list[bool]) -> Callable[[str, list[str], list[int]], dict[str, Any]]:  # fmt: skip
    """``ask``, noting in ``answers`` whether each question got an answer: False for a reply that thought to its token
    limit and never wrote it (``ask_model``'s ``no_answer``); nothing for another failure."""

    def asked(text: str, fields: list[str], lines: list[int]) -> dict[str, Any]:
        try:
            data = ask(text, fields, lines)
        except Exception as exc:
            if getattr(exc, "no_answer", False):
                answers.append(False)
            raise
        answers.append(True)
        return data

    return asked


def _postpone_or_fail(store: Any, row: dict[str, Any], problem: str, moved: bool = False,
                      minutes: float | None = None) -> Outcome:  # fmt: skip
    """The model server stopped, or gave no answer in time, before the reviewer answered at all: that is the server's
    trouble, not the reviewer's verdict. Back in line (still held), or failed once it happened MAX_TRIES times.
    ``moved``: the chat model's calls moved to the backup server meanwhile (D-180): back in line to be reviewed there
    at once, the try not counted. ``minutes``: it gave no answer in the reviewer's minutes (a time-out)."""
    iid = int(row["invoice_id"])
    if moved:
        message = f"{problem}: reviewed again at once on the backup server"
        _end(store, row, "waiting", error=message)
        return Outcome(iid, "postponed", message, again=True)
    tries = int(row.get("tries") or 0) + 1
    if tries >= MAX_TRIES and minutes is not None:  # it ran, too slow: starting LM Studio is not the answer
        message = (f"the chat model gave no answer in time {tries} times ({problem}); it is too slow on this computer "
                   f"for the {minutes:g} min an invoice it is given: see Settings → Reading, then have it check "
                   "again from the review screen")  # fmt: skip
        _end(store, row, "failed", error=message, tries=tries)
        return Outcome(iid, "failed", message)
    if tries >= MAX_TRIES:
        message = (f"the chat model didn't answer {tries} times ({problem}); have it check again from the review "
                   "screen once LM Studio is running with the model loaded")  # fmt: skip
        _end(store, row, "failed", error=message, tries=tries)
        return Outcome(iid, "failed", message)
    message = f"{problem}: reviewed again later (try {tries} of {MAX_TRIES})"
    _end(store, row, "waiting", error=message, tries=tries)
    return Outcome(iid, "postponed", message)


def _fold_in(store: Any, inv: dict[str, Any], result: dict[str, Any], *, expect: Any = None) -> bool:
    """The review into the invoice: its issue, the fields it disputed marked Check, a note; an invoice held for it
    and agreed is approved as touchless processing would have. Returns whether it was approved now."""
    from ..capture.types import CaptureResult
    from ..capture.workflow import AUTONOMOUS_REVIEWER, still_touchless
    from ..core.store import REVIEW

    iid = int(inv["id"])
    found = [f for f in issues(result) if f[1] != CORRECTED_CODE]  # (that one is kept with the corrected coding)
    capture = None
    stored = store.get_capture(iid)
    if stored:
        try:
            capture = stored if isinstance(stored, CaptureResult) else CaptureResult.from_dict(stored)
            mark_capture(capture, result)
        except Exception:  # noqa: BLE001 - an older capture: the issue is enough
            capture = None
    meta = dict(inv.get("meta") or {})
    notes = dict(meta.get("capture") or {})
    held = bool(notes.pop("verifier_hold", False))
    note = {k: result.get(k) for k in ("status", "rounds", "seconds", "summary", "why", "at", "model")}
    issue = None
    if found:
        severity, code, message = found[0]
        issue = {"severity": severity, "code": code, "message": message, "line_number": None}
    folded = store.update_after_check(iid, capture.to_dict() if capture is not None else None, issue,
                                      (DISAGREES_CODE, UNSURE_CODE, NO_THINKING_CODE),
                                      {"verifier": note, "capture": notes}, expect=expect)  # fmt: skip
    untouched = inv.get("status") == REVIEW and not (inv.get("final_output") or inv.get("reviewer") or inv.get("edits"))
    output = inv.get("ai_output")
    from .page_worker import chat_trust, header_untrusted

    # Its model qualified, and the one that read the header in the page reader's pass (D-180).
    trusted = not chat_trust(store, str(result.get("model") or "")) and not header_untrusted(store, inv.get("meta"))
    # An invoice it corrected goes to a person, whatever it agreed with after (D-263).
    corrected = bool((result.get("corrections") or {}).get("applied"))
    thought = result.get("thinking") is not False  # a review that answered at once releases nothing (D-414)
    if (folded and held and untouched and result.get("status") == AGREED and output and trusted and not corrected
            and thought):  # fmt: skip
        # Read again first: another check may still hold it, or a person may have approved it with corrections and
        # reopened it while the reviewer looked.
        if (output := still_touchless(store, capture, output, invoice_id=iid)) is not None:
            try:
                store.approve_invoice(iid, output, AUTONOMOUS_REVIEWER, login="ap-coder")
                return True
            except (KeyError, ValueError) as exc:
                log.info("invoice %s: not approved after the %s (%s)", iid, NAME, exc)
    return False
