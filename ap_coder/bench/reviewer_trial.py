"""A trial of the AI reviewer's instructions (D-434, ``python -m ap_coder.bench reviewer-trial [--quick] [--seed 1]
[--stand-in]``): whether three things in them earn their cost, measured with the pilot laptop's own chat model.

The set (``make_set``): made-up invoices (``generator``, digital), each with one planted error of a kind the reviewer
is there to catch (``KINDS``), on the page (a total that does not add up, a tax that is not its rate, a line whose
amount is not its quantity times its price, tax charged for a province the goods are not delivered to) or in what was
entered (a field or a line read wrong against the page, the customer entered as the vendor, a line coded to an
account that does not fit); and clean ones. The same seed gives the same set.

Each variant (``VARIANTS``) reviews the whole set the way the app asks (``verifier.review`` with
``verifier.ask_model``: thinking on, the default rounds and minutes): as shipped; without the THINK sentence, thinking
still on; without the paragraph asking it to check the arithmetic and tax, the app's own math rows still in the
question; one round. A variant replaces ``verifier.SYSTEM`` in this process only and puts it back after its run
(``applied``), however the run ends; one that cannot be made from the shipped instructions is left out and said. The
corrections step (``corrections.correct``) is not run: it needs the invoice in a data folder with its page text. A
review's corrections here are the values it writes as on the page for the fields it disputes.

Scored per variant: planted errors caught (that field or line disputed, or a reason naming it: ``caught``), missed,
held (not agreed on: the app holds the invoice for a person), false alarms (a clean invoice it did not agree on:
disputed, not sure, or no answer), reviews not sure and with no usable answer to a question (a try with no answer to
the first is tried again a minute later, as the app does; the run stops after PAUSE_AFTER reviews in a row with no
answer, its own rule: the app's reviewer pauses sooner for answers out of time, counting each try, after as many
reviews whose replies only thought, and never for a stopped server), its corrections right and wrong (against what
is printed), model calls, tokens as the server reports them, seconds an invoice, answers cut off at the
token limit; once, the prompts with text cut without a marker. report.md and report.json say per variant whether it
caught as many and raised no more false alarms than the shipped instructions. Each run is kept in a new folder of its
own in --out, named for it (``run_folder``: ``seed-1``, ``seed-2``, ``seed-1-quick-stand-in``), so a later run never
writes over an earlier one.

The chat model at its saved address (AP_LLM_BASE_URL) when one answers there, else (or with --stand-in) the benches'
stand-in model server (``fake_model``), which gives fixed answers and never reads the instructions: its numbers only
prove the kit works.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import random
import re
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from ap_coder.ai import verifier
from ap_coder.bench import content as C
from ap_coder.bench.coding import ITEM_GL, sample_reference
from ap_coder.bench.generator import GENERATOR_VERSION, Case, Inv, Renderer, _write_case, make_invoice

# Plain Canadian layouts, one page, in English: what changes from one invoice to the next is the error, not the layout.
PLAIN = ("classic_left", "vendor_right", "centered_logo", "header_grid", "boxed_fields", "totals_left", "table_footer")
RECHECK = "Check the arithmetic and Canadian sales tax"  # how the paragraph "no re-check" leaves out starts
WRONG_GL = ("6300", "6310", "6320")  # airfare, lodging, meals: no catalog item is coded to them (``ITEM_GL``)
FULL = {"per_kind": 3, "clean": 10}  # the trial's set: the smallest that gives a yes or no
QUICK = {"per_kind": 1, "clean": 2, "took": "under a minute with the stand-in model"}
STORED_AS = {"RST": "PST", "SALES": "OTHER"}  # a tax the generator prints, as the app stores it (``schema`` TAX_TYPES)
SAID = ("caught as many planted errors, as many of those printed on the page, and raised no more false alarms than the "
        "shipped instructions")  # fmt: skip


@dataclass(frozen=True)
class Kind:
    name: str
    said: str  # in a pilot tester's words
    printed: bool  # the invoice itself is wrong (entered as printed); else what was entered is unlike the page
    fields: tuple[str, ...] = ()  # a dispute of one of these catches it
    line: bool = False  # a dispute of the line it is planted on catches it
    words: str = ""  # a reason matching this, of a dispute of a total (``MONEY``) or another line, catches it too
    tax: bool = False  # an error in the tax: a line's reason names it only when it names a tax too (``TAXED``)


MONEY = ("subtotal", "tax_total", "grand_total")  # the totals: a dispute of one may name an error printed elsewhere
TAXED = r"(?i)\b(?:GST|HST|PST|QST|RST|tax)"
PROVINCES = ("British Columbia|Alberta|Saskatchewan|Manitoba|Ontario|Qu[eé]bec|New Brunswick|Nova Scotia|Prince Edward "
             "Island|Newfoundland|Yukon|Northwest Territories|Nunavut")  # fmt: skip
# A tax error's catch is a dispute of the tax (a dispute of the grand total, which a misread makes too, or of a line,
# only by a reason naming a tax and a word of the error's).
KINDS = (
    Kind("total", "a total that does not add up", True, ("grand_total", "subtotal", "tax_total"),
         words=r"(?i)(?:not|n[’']t|never)\s+add\s+up|\bsum(?:s|med)?\s+(?:of|to)\b"),
    Kind("tax_rate", "a tax amount that is not its rate", True, ("tax_total",),
         words=r"(?i)\brates?\b|\d\s?%|\d\s?per\s?cent\b", tax=True),
    Kind("line_math", "a line whose amount is not its quantity times its price", True, line=True,
         words=r"(?i)\bquantit|\bqty\b|\bunit price\b|\btimes\b|×|\d\s+x\s+\$?\d|\d\s*@\s*\$?\d"),
    Kind("place_of_supply", "tax charged for a province the goods are not delivered to", True, ("tax_total",),
         words=(r"(?i)\bplace of supply\b|\bprovinc|\bdeliver(?:ed|y|s)?\s+(?:to|in)\b|\bship(?:ping|ped|s)?\s+to\b"
                rf"|\bship-to\b|\b(?:{PROVINCES})\b"), tax=True),
    Kind("number", "the invoice number read wrong", False, ("invoice_number",)),
    Kind("date", "the invoice date read wrong", False, ("invoice_date",)),
    Kind("entered_total", "the total read wrong", False, ("grand_total",)),
    Kind("gst_number", "the GST/HST number read wrong", False, ("gst_hst_registration_number",)),
    Kind("vendor", "the customer entered as the vendor", False, ("vendor_name",)),
    Kind("line_amount", "a line's amount read wrong", False, line=True),
    Kind("gl_account", "a line coded to an account that does not fit", False, line=True),
)  # fmt: skip
KIND = {k.name: k for k in KINDS}


def without_think(system: str) -> str | None:
    """The instructions without the THINK sentence (None: it is not in them)."""
    return system.replace(verifier.THINK, "") if verifier.THINK in system else None


def without_recheck(system: str) -> str | None:
    """The instructions without the paragraph asking to check the arithmetic and tax (None: it is not in them)."""
    start = system.find(RECHECK)
    if start < 0:
        return None
    end = system.find("\n", start)
    return system[:start] + (system[end + 1 :] if end >= 0 else "")


@dataclass(frozen=True)
class Variant:
    name: str
    said: str
    change: Callable[[str], str | None] | None = None  # the instructions as this variant sends them
    rounds: int | None = None  # None: the reviewer's default
    missing: str = ""  # why it cannot be made when ``change`` finds nothing to leave out


VARIANTS = (
    Variant("as shipped", "the instructions as the app sends them"),
    Variant("no think sentence", "without “Think it through step by step before you answer.”, thinking still on",
            without_think, missing="the THINK sentence (verifier.THINK) is not in the reviewer's instructions"),
    Variant("no re-check", "without the paragraph asking it to check the arithmetic and tax (the app's own math rows "
            "still shown)", without_recheck,
            missing=f"no paragraph of the reviewer's instructions starts “{RECHECK}”"),
    Variant("one round", "one round instead of the default", rounds=1),
)  # fmt: skip


def available() -> tuple[list[Variant], dict[str, str]]:
    """(the variants that can be made from the instructions as they are, {each one left out: why})."""
    made, left_out = [], {}
    for variant in VARIANTS:
        if variant.change is not None and variant.change(verifier.SYSTEM) is None:
            left_out[variant.name] = variant.missing
        elif variant.rounds is not None and variant.rounds == verifier.DEFAULT_ROUNDS:
            left_out[variant.name] = f"the reviewer already asks {variant.rounds} round"
        else:
            made.append(variant)
    return made, left_out


@contextlib.contextmanager
def applied(variant: Variant) -> Iterator[None]:
    """The reviewer's instructions as ``variant`` sends them, in this process only, put back however it ends."""
    shipped = verifier.SYSTEM
    try:
        if variant.change is not None:
            verifier.SYSTEM = variant.change(shipped)
        yield
    finally:
        verifier.SYSTEM = shipped


# --- The set ------------------------------------------------------------------------------------------------------


class _Unfit(Exception):
    """This invoice cannot carry that error (no GST/HST number printed, no line with a quantity): another is made."""


def _settle(inv: Inv) -> None:
    """Its sums worked out again from its lines, freight in none of them (each sum is a line or a total)."""
    inv.freight = None
    inv.subtotal = sum((li.amount for li in inv.lines), Decimal("0"))
    inv.taxes = C.compute_taxes(inv.province, inv.subtotal)
    inv.grand = inv.subtotal + inv.tax_total


def _on_page(kind: str, inv: Inv, rng: random.Random) -> int | None:
    """``kind`` planted on the invoice before it is printed: the line it is on (from 1), if any."""
    if kind == "total":
        inv.grand += rng.choice((Decimal("1.00"), Decimal("10.00"), Decimal("100.00")))
    elif kind == "tax_rate":
        tax = inv.taxes[0]
        off = max(Decimal("1.00"), C.money(tax.amount * Decimal("0.2")))
        inv.taxes[0] = C.Tax(tax.code, tax.field, tax.rate, tax.amount + off)
        inv.grand = inv.subtotal + inv.tax_total
    elif kind == "line_math":
        counted = [n for n, li in enumerate(inv.lines) if li.quantity and li.unit_price and li.kind == "item"]
        if not counted or any(li.kind == "discount" for li in inv.lines):  # (a discount of the lines: one error)
            raise _Unfit
        n = rng.choice(counted)
        inv.lines[n].amount += max(C.money(inv.lines[n].unit_price), Decimal("1.00"))
        _settle(inv)
        return n + 1
    elif kind == "place_of_supply":  # the vendor's province's tax, delivered to a province whose tax differs
        other = "ON" if C.TAX_RULES[inv.province] != C.TAX_RULES["ON"] else "AB"
        inv.customer = C.make_customer(rng, other)
    return None


def _other_digit(text: str, rng: random.Random, within: int | None = None) -> str:
    """``text`` with one of its digits (of the first ``within`` characters) read as another."""
    spots = [i for i, ch in enumerate(text[:within]) if ch.isdigit()]
    if not spots:
        raise _Unfit
    i = rng.choice(spots)
    return text[:i] + str((int(text[i]) + rng.randint(1, 9)) % 10) + text[i + 1 :]


def _transposed(value: float, rng: random.Random) -> float:
    """An amount with two neighbouring digits read the other way round (10 more when none differ)."""
    text = f"{value:.2f}"
    pairs = [i for i in range(len(text) - 1) if text[i].isdigit() and text[i + 1].isdigit() and text[i] != text[i + 1]]
    if not pairs:
        return round(value + 10, 2)
    i = rng.choice(pairs)
    return float(text[:i] + text[i + 1] + text[i] + text[i + 2 :])


def _entered_wrong(kind: str, entered: dict[str, Any], inv: Inv, rng: random.Random,
                   printed: list[dict[str, Any]]) -> int | None:  # fmt: skip
    """``kind`` planted in what was entered (``printed``: the lines as printed): the line it is on (from 1), if
    any."""
    lines = entered["line_items"]
    if kind == "number":
        entered["invoice_number"] = _other_digit(entered["invoice_number"], rng)
    elif kind == "date":
        shifted = date.fromisoformat(entered["invoice_date"]) + timedelta(days=rng.choice((-30, -9, 9, 30)))
        entered["invoice_date"] = shifted.isoformat()
    elif kind == "entered_total":
        entered["grand_total"] = _transposed(entered["grand_total"], rng)
    elif kind == "gst_number":
        if not entered["gst_hst_registration_number"]:
            raise _Unfit
        entered["gst_hst_registration_number"] = _other_digit(entered["gst_hst_registration_number"], rng, 9)
    elif kind == "vendor":
        entered["vendor_name"] = inv.customer.name
    elif kind == "line_amount":
        line = rng.choice(lines)
        line["amount"] = _transposed(line["amount"], rng)
        return int(line["line_number"])
    elif kind == "gl_account":  # on what was bought (an item), not a discount or freight
        items = [li for li, shown in zip(lines, printed, strict=True) if shown.get("kind") == "item"]
        if not items:
            raise _Unfit
        line = rng.choice(items)
        line["predicted_gl_code"] = rng.choice([c for c in WRONG_GL if c != line["predicted_gl_code"]])
        return int(line["line_number"])
    return None


def _account(description: str) -> str:
    """A catalog item's own account, its description printed whole or cut before its " - " part ("" when none)."""
    head = description.split(" - ")[0].strip()
    return ITEM_GL.get(description) or next((gl for item, gl in ITEM_GL.items() if item.split(" - ")[0] == head), "")


def _entered(inv: Inv, truth: dict[str, Any]) -> dict[str, Any]:
    """What was entered for the invoice, as the app stores it, everything as printed."""
    printed = {k: v["value"] for k, v in truth["fields"].items()}
    out: dict[str, Any] = {f: printed.get(f) or "" for f in (
        "vendor_name", "invoice_number", "invoice_date", "due_date", "po_number", "payment_terms",
        "gst_hst_registration_number", "qst_registration_number", "pst_registration_number")}  # fmt: skip
    codes = [STORED_AS.get(t.code, t.code) for t in inv.taxes]
    lines: list[dict[str, Any]] = []
    for n, li in enumerate(truth["line_items"], 1):
        # a catalog item's own account; freight to courier; a discount to the first line's
        account = _account(li["description"]) or {"freight": "6800"}.get(li.get("kind", ""), "")
        account = account or (lines[0]["predicted_gl_code"] if lines else "5000")
        lines.append({"line_number": n, "description": li["description"],
                      "quantity": li["quantity"] if li.get("quantity") is not None else 1.0,
                      "unit_price": li["unit_price"] if li.get("unit_price") is not None else li["amount"],
                      "amount": li["amount"], "taxes_applied": codes,
                      "predicted_gl_code": account})  # fmt: skip
    taxes = [{"tax_type": STORED_AS.get(t.code, t.code), "province": inv.province, "rate": float(t.rate),
              "taxable_amount": float(inv.subtotal), "tax_amount": float(t.amount)} for t in inv.taxes]  # fmt: skip
    out.update(
        currency=inv.currency,
        subtotal=float(inv.subtotal),
        tax_total=float(inv.tax_total),
        grand_total=float(inv.grand),
        supplier_province=inv.vendor.province,
        ship_to_province=inv.customer.province,
        confidence_score=0.9,
        line_items=lines,
        tax_lines=taxes,
    )
    return out


def _case(out: Path, seed: int, index: int, kind: Kind | None) -> Case:
    """Invoice ``index`` of the set, carrying ``kind`` (None: clean); its truth holds what was entered, what the page
    shows of each field the reviewer checks, and the error planted."""
    for attempt in range(20):
        rng = random.Random(f"ap-bench-reviewer:{GENERATOR_VERSION}:{seed}:{index}:{attempt}")
        inv = make_invoice(rng, PLAIN[index % len(PLAIN)])
        _settle(inv)
        try:
            line = _on_page(kind.name, inv, rng) if kind and kind.printed else None
            pdf, truth = Renderer(inv, rng).render()
            entered = _entered(inv, truth)
            on_page = {f: verifier.entered(entered, f) or "" for f in verifier.FIELDS}
            if kind and not kind.printed:
                line = _entered_wrong(kind.name, entered, inv, rng, truth["line_items"])
        except _Unfit:
            continue
        truth.update(entered=entered, on_page=on_page)
        if kind:
            truth["planted"] = {"kind": kind.name, "said": kind.said, "printed": kind.printed,
                                "fields": list(kind.fields), "line": line, "words": kind.words}  # fmt: skip
        return _write_case(out, f"r{seed}-{index:03d}-{kind.name if kind else 'clean'}", pdf, truth, False, "")
    raise RuntimeError(f"no invoice of seed {seed} could carry {kind.name if kind else 'nothing'}")


def make_set(out: Path, seed: int = 1, per_kind: int = 3, clean: int = 10) -> list[Case]:
    """``per_kind`` invoices of each kind of planted error and ``clean`` clean ones, written to ``out``: the same for
    the same seed."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    plan: list[Kind | None] = [kind for _ in range(per_kind) for kind in KINDS] + [None] * clean
    return [_case(out, seed, index, kind) for index, kind in enumerate(plan)]


@functools.lru_cache(maxsize=1)
def gl_names() -> dict[str, str]:
    """The sample chart's account names by code, as the reviewer is shown them beside each line."""
    table = sample_reference().chart_of_accounts
    return {row[table.key_column]: row.get("description", "") for row in table.rows}


def pages(case: Case) -> tuple[list[Any], int]:
    """The page images the reviewer is given of ``case``, and its page count."""
    from ap_coder.ai.imaging import page_count, pages_to_show, render_page_images

    count = page_count(case.path)
    return render_page_images(case.path, pages=pages_to_show(count, verifier.MAX_PAGES)), count


# --- Scoring ------------------------------------------------------------------------------------------------------


def caught(planted: dict[str, Any], found: verifier.Review) -> bool:
    """Whether the review objected to the invoice for its planted error: it disputed that field or that line, or the
    reason of a dispute of a total (``MONEY``) or, for an error not on one line, of a line holds a word of the error's
    (``Kind.words``; a tax error's, a tax too: a word match, each reason kept in reviews.jsonl); never for merely
    disputing something else (another field, another line), whatever its reason says."""
    line = planted.get("line")
    if set(found.fields) & set(planted.get("fields") or ()) or (
        line is not None and int(line) in {int(n) for n in found.lines}
    ):
        return True
    reasons = [str(v.get("reason") or "") for f, v in found.fields.items() if f in MONEY]
    if line is None:
        reasons += [str(r) for r in found.lines.values()]
    if planted.get("kind") in KIND and KIND[planted["kind"]].tax:  # a misread total's reason names no tax
        reasons = [r for r in reasons if re.search(TAXED, r)]
    return bool(planted.get("words")) and any(re.search(planted["words"], r) for r in reasons)


def corrections(found: verifier.Review, entered: dict[str, Any], on_page: dict[str, Any]) -> tuple[int, int]:
    """(right, wrong): of the fields it disputed, each value it wrote as on the page that is not what was entered,
    against what the page shows."""
    from ap_coder.capture.normalize import same_value

    right = wrong = 0
    for name, said in found.fields.items():
        value = str(said.get("on_page") or "")
        if not value or same_value(name, value, verifier.entered(entered, name)):
            continue
        right, wrong = (right + 1, wrong) if same_value(name, value, on_page.get(name)) else (right, wrong + 1)
    return right, wrong


class Metered:
    """The chat model as the reviewer asks it, each call counted: tokens as its server reports them, and answers cut
    off at the token limit."""

    def __init__(self, coder: Any) -> None:
        self._coder = coder
        self.reset()

    def reset(self) -> None:
        self.calls = self.reported = self.prompt_tokens = self.completion_tokens = self.cut_off = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._coder, name)

    def _local_create(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        response = self._coder._local_create(*args, **kwargs)
        usage = getattr(response, "usage", None)
        if usage is not None and getattr(usage, "prompt_tokens", None) is not None:
            self.reported += 1
            self.prompt_tokens += int(usage.prompt_tokens or 0)
            self.completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
        choices = getattr(response, "choices", None) or []
        self.cut_off += int(bool(choices) and getattr(choices[0], "finish_reason", None) == "length")
        return response


class Stopped(Exception):
    """The chat model gave no answer to ``verifier.PAUSE_AFTER`` reviews in a row (each tried ``verifier.MAX_TRIES``
    times, or its replies only thinking until the token limit): the trial's own rule (``stopped_why`` says what the
    app's reviewer does then). ``folder``: the run's, where what finished is kept."""

    folder: Path | None = None


def review_one(case: Case, images: list[Any], count: int, coder: Metered, variant: Variant,
               wait: Callable[[float], Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """One review of ``case`` as the app asks it (``verifier._verify``'s question and rounds, no vendor list, no
    lessons), scored. A try the model server stops or gives no answer to before any answer is tried again after
    ``page_worker.OFF_SECONDS``, ``verifier.MAX_TRIES`` tries in all, as the app does; after the last, no review."""
    from ap_coder.ai.inference import ChatTimeout, CodingError
    from ap_coder.ai.page_worker import OFF_SECONDS

    entered, planted = case.truth["entered"], case.truth.get("planted")
    shown = verifier.proposal(entered, None, gl_names())
    if count > len(images):
        shown["pages"] = {"given": [image.page_number for image in images], "count": count}
    budget, began, error, waited, late = verifier.DEFAULT_MINUTES * 60, time.monotonic(), "", 0.0, False
    coder.reset()
    answers: list[bool] = []  # each question: answered, or its reply only thought to the token limit (as the app)
    for tries in range(1, verifier.MAX_TRIES + 1):
        started = time.monotonic()
        try:
            ask = verifier.ask_model(coder, images, seconds_left=lambda t0=started: budget - (time.monotonic() - t0),
                                     not_shown="pages" in shown, thinking=True)  # fmt: skip
            found = verifier.review(verifier._counted(ask, answers), shown,
                                    rounds=variant.rounds or verifier.DEFAULT_ROUNDS, seconds=budget)  # fmt: skip
            error = ""
            break
        except CodingError as exc:  # stopped, or no answer in its minutes, to the first question
            error, late = str(exc)[:300], isinstance(exc, ChatTimeout)  # (late: running, but out of time)
            found = verifier.Review(verifier.UNSURE, {}, {}, 0, 0.0, why=f"no review: {error}")
            if tries < verifier.MAX_TRIES:
                paused = time.monotonic()
                (wait or time.sleep)(OFF_SECONDS)
                waited += time.monotonic() - paused  # (the minute between tries is not the review's time)
    right, wrong = corrections(found, entered, case.truth["on_page"])
    return {"id": case.id, "kind": planted["kind"] if planted else "clean", "status": found.status, "why": found.why,
            "summary": found.summary,
            "rounds": found.rounds, "fields": found.fields, "lines": {str(n): r for n, r in found.lines.items()},
            "caught": caught(planted, found) if planted else None,
            # held for a person, as the app holds an invoice its reviewer did not agree on (disputed, or not sure)
            "held": found.status != verifier.AGREED,
            "false_alarm": not planted and found.status != verifier.AGREED,
            "corrections_right": right, "corrections_wrong": wrong, "calls": coder.calls, "reported": coder.reported,
            "prompt_tokens": coder.prompt_tokens, "completion_tokens": coder.completion_tokens,
            "cut_off": coder.cut_off, "seconds": round(time.monotonic() - began - waited, 2), "tries": tries,
            "error": error, "late": late,
            # no usable answer to one of its questions: none to the first in its tries (``error``), or none to a
            # later one (out of time, a reply that only thought to the token limit, or one that could not be read)
            "no_answer": bool(error) or found.why.startswith("no usable answer"),
            "thought_only": bool(answers) and not any(answers)}  # fmt: skip


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One variant's counts over the set."""
    planted = [r for r in rows if r["kind"] != "clean"]
    clean = [r for r in rows if r["kind"] == "clean"]
    reported = sum(r["reported"] for r in rows)
    got = sum(bool(r["caught"]) for r in planted)
    return {"invoices": len(rows), "planted": len(planted), "caught": got, "missed": len(planted) - got,
            "printed": sum(KIND[r["kind"]].printed for r in planted),
            "caught_printed": sum(bool(r["caught"]) for r in planted if KIND[r["kind"]].printed),
            "held": sum(bool(r["held"]) for r in planted),
            "clean": len(clean), "false_alarms": sum(bool(r["false_alarm"]) for r in clean),
            "unsure": sum(r["status"] == verifier.UNSURE for r in rows),
            "no_review": sum(bool(r["error"]) for r in rows),
            "no_answer": sum(bool(r["no_answer"]) for r in rows),
            # of those, the ones that may have cost the review: a clean invoice held, a planted error missed
            "no_answer_against": sum(bool(r["no_answer"]) and (r["false_alarm"] or r["caught"] is False)
                                     for r in rows),
            "corrections_right": sum(r["corrections_right"] for r in rows),
            "corrections_wrong": sum(r["corrections_wrong"] for r in rows),
            "calls": sum(r["calls"] for r in rows), "tokens_reported": reported,
            "prompt_tokens": sum(r["prompt_tokens"] for r in rows) if reported else None,
            "completion_tokens": sum(r["completion_tokens"] for r in rows) if reported else None,
            "seconds_an_invoice": round(sum(r["seconds"] for r in rows) / len(rows), 2) if rows else 0.0,
            "cut_off": sum(r["cut_off"] for r in rows),
            "caught_by_kind": {k.name: sum(bool(r["caught"]) for r in planted if r["kind"] == k.name) for k in KINDS},
            }  # fmt: skip


def cut_without_marker(cases: list[Case]) -> dict[str, Any]:
    """Of the set's questions, how many had text cut with no marker saying so."""
    cut = sum(any(len(str(li.get("description") or "")) > verifier.DESCRIPTION_CHARS
                  for li in case.truth["entered"]["line_items"]) for case in cases)  # fmt: skip
    return {"questions": len(cases), "line_descriptions": cut,
            "corrections_page_text": "not on this path: the trial runs the review, not its corrections step",
            "coding_policy": "not on this path: the reviewer's question holds no coding policy"}  # fmt: skip


def run_variants(cases: list[Case], coder: Any, variants: list[Variant] | None = None, *,
                 wait: Callable[[float], Any] | None = None,
                 each: Callable[[str, dict[str, Any]], Any] | None = None,
                 after: Callable[[dict[str, Any]], Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """Every variant (those that can be made, or ``variants``) over ``cases``, asking ``coder``: the summary per
    variant, what was left out, and each review; ``each(variant, review)`` as each review ends, ``after(so far)`` as
    each variant does. Raises ``Stopped`` once ``verifier.PAUSE_AFTER`` reviews in a row got no answer (none in their
    tries, or replies that only thought to the token limit): the chat model is too slow for the reviewer here."""
    made, left_out = available() if variants is None else (list(variants), {})
    metered = Metered(coder)
    shown = [(case, *pages(case)) for case in cases]
    summary, rows, in_a_row = {}, {}, []
    for variant in made:
        with applied(variant):
            rows[variant.name] = []
            for case, images, count in shown:
                row = review_one(case, images, count, metered, variant, wait)
                rows[variant.name].append(row)
                if each is not None:
                    each(variant.name, row)
                in_a_row = [*in_a_row, row] if row["error"] or row["thought_only"] else []
                if len(in_a_row) >= verifier.PAUSE_AFTER:
                    raise Stopped(stopped_why(in_a_row))
        summary[variant.name] = summarise(rows[variant.name])
        if after is not None:
            after({"summary": summary, "left_out": left_out, "cut_without_marker": cut_without_marker(cases),
                   "cases": {n: r for n, r in rows.items() if n in summary}})  # fmt: skip
    return {"summary": summary, "left_out": left_out, "cut_without_marker": cut_without_marker(cases), "cases": rows}


def stopped_why(rows: list[dict[str, Any]]) -> str:
    """Why the trial stopped, from what each of the reviews in a row with no answer got, what the app's reviewer does
    then (D-413: it counts each try out of time and each review whose replies only thought, and never pauses for a
    stopped server), and what can help."""
    said = f"the chat model gave no answer to {len(rows)} reviews in a row, "
    late = sum(bool(r["error"]) and bool(r.get("late")) for r in rows)
    gone = sum(bool(r["error"]) and not r.get("late") for r in rows)
    thought = len(rows) - late - gone
    if thought == len(rows):
        return (said + "each reply thought until its token limit and never wrote its answer; the app's AI reviewer "
                "pauses after as many such reviews (D-413), and its way out, thinking off, is not one the trial asks "
                "with: this chat model cannot be tried here with thinking on")  # fmt: skip
    if late == len(rows) or gone == len(rows):
        said += f"each tried {verifier.MAX_TRIES} times ({rows[-1]['error']}); "
    if late == len(rows):
        return (said + "the app's AI reviewer would have paused itself sooner, counting each try (D-413): a chat "
                f"model that gets no answer in {verifier.DEFAULT_MINUTES:g} minutes an invoice with thinking on "
                "cannot be tried here")  # fmt: skip
    if gone == len(rows):
        return (said + "the app's AI reviewer does not pause for a model server that stopped: it marks its review "
                f"failed after {verifier.MAX_TRIES} tries, for a person to have it checked again from the review "
                "screen once LM Studio is running. Start LM Studio with the chat model loaded and run the trial "
                "again")  # fmt: skip
    got = [what for n, what in ((late, f"tried {verifier.MAX_TRIES} times with no answer in time"),
                                (gone, f"tried {verifier.MAX_TRIES} times with the model server stopped"),
                                (thought, "with replies that thought until their token limit")) if n]  # fmt: skip
    said += ", ".join(["some " + w for w in got[:-1]] + ["others " + got[-1]])
    counted = late * verifier.MAX_TRIES + thought  # (what the app counts; a stopped server's tries it never does)
    if counted < verifier.PAUSE_AFTER:
        app = ("would not have paused yet: it counts each try out of time and each review whose replies only "
               "thought, never one of a model server that stopped")  # fmt: skip
    else:
        app = f"would have paused itself {'by then' if gone else 'sooner'}, counting each try out of time"
    ways = ["If LM Studio had stopped, start it with the chat model loaded and run the trial again"] if gone else []
    ways.append(f"{'a' if gone else 'A'} chat model out of time or only thinking cannot be tried here with thinking on")
    return f"{said}; the app's AI reviewer {app} (D-413). " + "; ".join(ways)


def verdicts(summary: dict[str, dict[str, Any]]) -> dict[str, bool]:
    """Per variant other than as shipped: it caught as many planted errors, as many of those printed on the page (what
    the re-check paragraph is there for), and raised no more false alarms."""
    base = summary.get("as shipped")
    if base is None:
        return {}
    return {name: row["caught"] >= base["caught"] and row["caught_printed"] >= base["caught_printed"]
            and row["false_alarms"] <= base["false_alarms"]
            for name, row in summary.items() if name != "as shipped"}  # fmt: skip


def no_verdict(config: dict[str, Any], summary: dict[str, dict[str, Any]]) -> str:
    """Why this run gives no yes or no ("": it gives them)."""
    base = summary.get("as shipped")
    if config.get("stand_in"):
        return "the stand-in model gives fixed answers and never reads the instructions"
    if int(config.get("per_kind") or 0) < FULL["per_kind"] or int(config.get("clean") or 0) < FULL["clean"]:
        return (f"a smaller set than the trial's ({FULL['per_kind']} of each kind of error, {FULL['clean']} clean): "
                "too few invoices to compare")  # fmt: skip
    if base is None:
        return "the shipped instructions' run did not finish"
    if not base["caught"]:
        return "with the shipped instructions the chat model caught none of the planted errors: nothing to compare to"
    if lost := base.get("no_answer_against", base.get("no_answer")):  # (a summary of an earlier kit: all of them)
        return (f"the chat model gave no usable answer to {lost} of the shipped instructions' reviews that held a "
                "clean invoice or missed a planted error, so every variant would look better than them")  # fmt: skip
    if base["false_alarms"] >= base.get("clean", FULL["clean"]):
        return ("the shipped instructions held every clean invoice for a person: no variant could raise more false "
                "alarms, so the comparison says nothing")  # fmt: skip
    return ""


# --- The model, the report and the command -------------------------------------------------------------------------


def local_coder(settings: Any) -> Any | None:
    """The chat model at its saved address, asked as the reviewer asks it; None when nothing answers there. Raises
    ``CodingError`` when its server answers without a model that can see pages."""
    from ap_coder.ai import local_llm
    from ap_coder.ai.inference import CodingError, InvoiceCoder

    if not local_llm.check_server(settings.llm, use_cache=False).reachable:
        return None
    coder = InvoiceCoder(settings, sample_reference(), provider="local")
    model = coder._prepare_local()
    if not coder.profile.supports_vision:
        raise CodingError(f"{model} can't see pages: load a chat model that can, as the AI reviewer needs")
    return coder


@contextlib.contextmanager
def chat_model(coder: Any = None, stand_in: bool = False) -> Iterator[tuple[Any, str, str, bool]]:
    """(the coder to ask, its model, its server's address, whether it is the stand-in): ``coder`` when given; else the
    chat model at its saved address when one answers there and not ``stand_in``; else the stand-in model server."""
    if coder is not None:
        yield coder, coder._prepare_local(), "", False
        return
    from ap_coder.ai.inference import InvoiceCoder
    from ap_coder.bench.fake_model import CHAT, FakeModel
    from ap_coder.core.config import LocalLLMSettings, Settings

    if not stand_in:
        settings = Settings.from_env()
        local = local_coder(settings)
        if local is not None:
            yield local, local._local_model, settings.llm.base_url, False
            return
        print(f"No chat model answered at {settings.llm.base_url}: this run uses the stand-in model server.")
    model = {"id": CHAT, "type": "llm", "vision": True, "reasoning": True, "ctx": 32768}
    with FakeModel(api="v1", models=[model]) as fake:
        stand = InvoiceCoder(Settings(llm=LocalLLMSettings(provider="local", base_url=fake.base_url)),
                             sample_reference(), provider="local")  # fmt: skip
        yield stand, stand._prepare_local(), fake.base_url, True


def _number(value: Any) -> str:
    return "not reported" if value is None else f"{value:,}"


def markdown(report: dict[str, Any]) -> str:
    cfg, summary = report["config"], report["summary"]
    out = ["# Trial of the AI reviewer's instructions", ""]
    if cfg.get("stand_in"):
        out.append("**This run used the stand-in model server. Its numbers only prove the kit works: it gives fixed "
                   "answers and never reads the instructions. Only a run against the laptop's real chat model says "
                   "anything about the instructions.**")  # fmt: skip
    else:
        out.append(f"This run used the chat model {cfg.get('model')}. Only a run against the laptop's real chat model "
                   "says anything about the instructions; with the stand-in model the numbers only prove the kit "
                   "works.")  # fmt: skip
    missing = [name for name in cfg.get("variants", []) if name not in summary]
    if report.get("stopped"):
        out += ["", f"**The trial stopped before the end: {report['stopped']}. The table holds the variants that "
                "finished.**"]  # fmt: skip
    elif not cfg.get("finished", True):
        out += ["", "**Not finished (stopped, or still running): the table holds the variants that finished.**"]
    if missing and not cfg.get("finished", True):
        out += ["", f"Not finished: {', '.join(missing)}."]
    any_row = next(iter(summary.values()), {})
    invoices = cfg.get("invoices") or any_row.get("invoices", 0)
    planted = cfg["planted"] if "planted" in cfg else any_row.get("planted", 0)
    out += ["", f"{invoices} made-up invoices (seed {cfg.get('seed')}): {planted} with one planted error each, "
            f"{invoices - planted} clean. Each variant reviewed all of them as the "
            f"app does, thinking on, {cfg.get('rounds', verifier.DEFAULT_ROUNDS)} rounds and "
            f"{cfg.get('minutes', verifier.DEFAULT_MINUTES):g} minutes an invoice at most unless it says otherwise; "
            "the shipped instructions were put back after each.", "",
            "| Variant | Caught | Missed | Printed caught | Held | False alarms | Unsure | No answer | "
            "Corrections right | Corrections wrong | Model calls | Prompt tokens | Completion tokens | "
            "Seconds an invoice | Cut off |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]  # fmt: skip
    for name, r in summary.items():
        out.append(f"| {name} | {r['caught']} of {r['planted']} | {r['missed']} | "
                   f"{r['caught_printed']} of {r['printed']} | {r['held']} of {r['planted']} | "
                   f"{r['false_alarms']} of {r['clean']} | {r['unsure']} | {r['no_answer']} | "
                   f"{r['corrections_right']} | {r['corrections_wrong']} | {r['calls']} | "
                   f"{_number(r['prompt_tokens'])} | {_number(r['completion_tokens'])} | {r['seconds_an_invoice']} | "
                   f"{r['cut_off']} |")  # fmt: skip
    out.append("")
    why = no_verdict(cfg, summary)
    if why:
        out.append(f"- No yes or no from this run: {why}.")
    else:
        out += [f"- {name}: {SAID}: {'yes' if yes else 'no'}"
                + (f" ({n} of its reviews with no usable answer held a clean invoice or missed a planted error, "
                   "counted against it)"
                   if (n := summary[name].get("no_answer_against", summary[name].get("no_answer"))) else "")
                for name, yes in verdicts(summary).items()]  # fmt: skip
    out += [f"- {name}: left out, {why}" for name, why in report.get("left_out", {}).items()]
    said = {v.name: v.said for v in VARIANTS}
    cut = report.get("cut_without_marker") or {}
    placeholders = " (the stand-in's are placeholders)." if cfg.get("stand_in") else "."
    out += ["", "What each variant is: " + "; ".join(f"{name}, {said.get(name, '')}" for name in summary) + ".",
            "", "Caught: the reviewer disputed the field or line the error is in, or the reason of a dispute of a "
            "total (or, for an error not on one line, of a line) held a word of the error's (of a tax error, a tax "
            "too): a word match, each reason in reviews.jsonl. Printed caught: of those, the errors printed on the "
            "page (a total that does not add up, a tax not at its rate, a line not its quantity times its price, "
            "the wrong province's tax), which the paragraph asking it to check the arithmetic and tax is there for. "
            "Held: an invoice with a planted error it did not agree on (it disputed something, or was not sure), "
            "which the app holds for a person. A false alarm: a clean invoice it did not agree on, held for a person "
            "all the same. Unsure: "
            "reviews that ended not sure. No answer: reviews the chat model gave no usable answer to a question of: "
            f"none to the first, tried {verifier.MAX_TRIES} times a minute apart as the app does, or none to a later "
            "one (out of time, thinking until the token limit, or not readable), which ends the review not sure with "
            "what it disputed so far; one that ended with a clean invoice held or a planted error missed counts "
            "against its variant, one that caught its planted error all the same does not. A correction: a value it "
            "wrote as on the page that is not what was entered, right when the page shows it. Cut off: answers that "
            "reached the token limit. Seconds an invoice: its tries with no answer included, the minute between them "
            "not. Tokens as the model server reports them" + placeholders
            + " Each kind's count: report.json.",
            "", "Each variant reviewed each invoice once, and a chat model's answers vary from one run to the next: "
            "a difference of one or two invoices can be chance. A variant can be adopted only on a yes from a run "
            "against the laptop's real chat model, and again from a second run with --seed 2; nothing in the app "
            "changes until then.",
            "", f"Text cut with no marker saying so: line descriptions in {cut.get('line_descriptions', 0)} of "
            f"{cut.get('questions', 0)} questions (over {verifier.DESCRIPTION_CHARS} characters); the corrections' "
            "page text and the coding policy are not in this trial's questions.",
            "", f"Took {cfg.get('seconds', 0)} s."]  # fmt: skip
    return "\n".join(out) + "\n"


def run_folder(base: Path, seed: int, per_kind: int, clean: int, stand_in: bool) -> Path:
    """A new folder in ``base`` for one run, named for it (``seed-2``, ``seed-1-quick-stand-in``): a folder already
    there (an earlier run's) is never written into; the run goes to the first free ``-2``, ``-3`` after the name."""
    size = ("" if (per_kind, clean) == (FULL["per_kind"], FULL["clean"])
            else "-quick" if (per_kind, clean) == (QUICK["per_kind"], QUICK["clean"])
            else f"-{per_kind}-of-each-{clean}-clean")  # fmt: skip
    name = f"seed-{seed}{size}{'-stand-in' if stand_in else ''}"
    folder, n = Path(base) / name, 2
    while folder.exists():
        folder, n = Path(base) / f"{name}-{n}", n + 1
    return folder


def run_trial(base: Path, seed: int = 1, per_kind: int = FULL["per_kind"], clean: int = FULL["clean"], *,
              stand_in: bool = False, coder: Any = None,
              wait: Callable[[float], Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """The set made in a new folder of ``base`` for this run (``run_folder``), its invoices in invoices/, reviewed
    once per variant, the laptop kept awake meanwhile: the report (also report.json and report.md, written again as
    each variant ends, so a run stopped half way keeps the variants it finished; and each review as it ends, in
    reviews.jsonl). ``Stopped`` carries the folder."""
    from ap_coder.ops import awake

    started = time.monotonic()
    config = {"seed": seed, "per_kind": per_kind, "clean": clean, "invoices": 0, "model": "", "base_url": "",
              "stand_in": False, "thinking": True, "rounds": verifier.DEFAULT_ROUNDS,
              "minutes": verifier.DEFAULT_MINUTES, "seconds": 0.0, "finished": False, "folder": ""}  # fmt: skip
    report: dict[str, Any] = {"config": config, "summary": {}, "left_out": {}, "cut_without_marker": {}, "cases": {}}
    done: dict[str, int] = {}

    def written(path: Path, text: str, mode: str = "w") -> None:  # (a file held open elsewhere never ends the run)
        try:
            with path.open(mode, encoding="utf-8") as f:
                f.write(text)
        except OSError as exc:
            print(f"Could not write {path} ({exc}); the trial goes on.")

    def each(variant: str, row: dict[str, Any]) -> None:
        written(reviews, json.dumps({"variant": variant, **row}, ensure_ascii=False) + "\n", "a")
        done[variant] = done.get(variant, 0) + 1
        print(f"{variant}: invoice {done[variant]} of {config['invoices']}, {row['status']}"
              f"{' (no answer)' if row['error'] else ''}, {row['seconds']:g} s", flush=True)  # fmt: skip

    def save(found: dict[str, Any]) -> None:
        config["seconds"] = round(time.monotonic() - started, 1)
        report.update(found)
        why = no_verdict(config, report["summary"])
        report.update(verdicts={n: None if why else yes for n, yes in verdicts(report["summary"]).items()},
                      no_verdict=why)  # fmt: skip
        written(out / "report.json", json.dumps(report, indent=1, ensure_ascii=False) + "\n")
        written(out / "report.md", markdown(report))

    with awake.stay_awake(), chat_model(coder, stand_in) as (asked, model, address, standing_in):
        out = run_folder(base, seed, per_kind, clean, standing_in)
        out.mkdir(parents=True)
        reviews = out / "reviews.jsonl"
        reviews.write_text("", encoding="utf-8")
        cases = make_set(out / "invoices", seed, per_kind, clean)
        # the folder by its name only: report.json is sent on, and a full path names the Windows account
        config.update(model=model, base_url=address, stand_in=standing_in, invoices=len(cases),
                      planted=sum(bool(case.truth.get("planted")) for case in cases),
                      variants=[variant.name for variant in available()[0]], folder=out.name)  # fmt: skip
        print(f"This run's report: {out.resolve() / 'report.md'} (written again as each variant ends).", flush=True)
        try:
            found = run_variants(cases, asked, wait=wait, each=each, after=save)
        except Stopped as exc:
            report["stopped"] = str(exc)
            save({})
            exc.folder = out.resolve()
            raise
    config["finished"] = True
    save(found)
    return report


def add_parser(sub: Any) -> None:
    p = sub.add_parser("reviewer-trial", help="a trial of the AI reviewer's instructions: made-up invoices with "
                       "planted errors, reviewed once per variant (report.md)")  # fmt: skip
    p.add_argument("--seed", type=int, default=1, help="the same seed gives the same invoices (default 1)")
    p.add_argument(
        "--per-kind",
        type=int,
        default=FULL["per_kind"],
        help=f"invoices of each kind of planted error (default {FULL['per_kind']}; {len(KINDS)} kinds)",
    )
    p.add_argument("--clean", type=int, default=FULL["clean"], help=f"invoices with no error (default {FULL['clean']})")
    p.add_argument("--quick", action="store_true",
                   help=f"one of each kind and {QUICK['clean']} clean, to check the kit ({QUICK['took']})")  # fmt: skip
    p.add_argument("--stand-in", action="store_true", help="the stand-in model server, even when a chat model answers")
    p.add_argument("--out", default="bench_reviewer",
                   help="the folder the runs are kept in, each in a new folder of its own named for it, such as "
                   "seed-1 (default bench_reviewer)")  # fmt: skip
    p.set_defaults(run=command)


def command(a: argparse.Namespace) -> int:
    from ap_coder.ai.inference import CodingError

    with contextlib.suppress(AttributeError, ValueError):  # a window whose code page lacks a character prints "?"
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]

    per_kind, clean = (QUICK["per_kind"], QUICK["clean"]) if a.quick else (a.per_kind, a.clean)
    try:
        report = run_trial(Path(a.out), a.seed, int(per_kind), int(clean), stand_in=a.stand_in)
    except CodingError as exc:
        print(f"The chat model can't be used for the trial: {exc}")
        return 1
    except Stopped as exc:
        print(f"The trial stopped: {exc}.")
        if exc.folder is not None:
            print(f"The variants that finished, and each review: {exc.folder / 'report.md'}")
        return 1
    print(markdown(report))
    print(f"This run's report: {Path(a.out).resolve() / report['config']['folder'] / 'report.md'}")
    return 0
