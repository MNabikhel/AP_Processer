"""The AI reviewer (verifier.py): the local chat model checks a whole invoice against its pages, thinking first, and is
asked again until it is sure; an invoice touchless processing would approve waits for it."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ap_coder.ai import page_reader, page_worker, verifier
from ap_coder.ai.pipeline import InvoicePipeline
from ap_coder.capture.types import CHECK, Box, CaptureResult, FieldResult
from ap_coder.core.store import APPROVED, REVIEW
from tests.ai.test_local_llm import (  # imported first: the real fetch
    REAL_FETCH,
    FakeLMStudio,
    chat_reply,
    local_settings,
)
from tests.ai.test_uniform_reading import MODEL, PDF, STEM, _settings, store, touchless  # noqa: F401 - fixtures

SHOWN = {"fields": {f: "" for f in verifier.FIELDS} | {"grand_total": 1150.0, "invoice_number": "HPS-2026-0347"},
         "lines": [{"line_number": 1, "description": "Consulting", "amount": 1000.0}], "taxes": []}  # fmt: skip


def _answer(disputed=None, lines=None, confident=True, fields=None, numbers=(1,)):
    disputed = disputed or {}
    asked = fields or list(verifier.FIELDS)
    return {"fields": [{"field": f, "agree": f not in disputed, "on_page": disputed.get(f), "reason": "x"}
                       for f in asked],
            "lines": [{"line_number": n, "agree": n not in (lines or {}), "reason": (lines or {}).get(n, "")}
                      for n in numbers],
            "confident": confident, "summary": "checked"}  # fmt: skip


class Script:
    """A model answering from a list, keeping what it was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def __call__(self, text, fields, lines):
        self.asked.append((text, fields, lines))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer(fields) if callable(answer) else answer


# --- Asked until it is sure ----------------------------------------------------------------------------------------


def test_it_agrees_at_once():
    found = verifier.review(Script(_answer()), SHOWN)
    assert (found.status, found.rounds, found.fields) == (verifier.AGREED, 1, {})


def test_a_field_it_reads_differently_twice_is_a_disagreement():
    ask = Script(_answer({"grand_total": "1,105.00"}),
                 lambda fields: _answer({"grand_total": "1,105.00"}, fields=fields))  # fmt: skip
    found = verifier.review(ask, SHOWN)
    assert found.status == verifier.DISAGREES and found.rounds == 2
    assert found.fields["grand_total"]["on_page"] == "1,105.00"
    text, fields, lines = ask.asked[1]
    assert fields == ["grand_total"] and lines == []  # the second round: only what it disputed...
    assert "earlier answers" in text and "1,105.00" in text  # ...with its own earlier answer


def test_a_second_look_can_settle_it():
    ask = Script(_answer({"invoice_number": "HPS-2026-0374"}, confident=False),
                 lambda fields: _answer(fields=fields))  # fmt: skip
    found = verifier.review(ask, SHOWN)
    assert (found.status, found.rounds) == (verifier.AGREED, 2)


def test_never_sure_is_unsure_after_the_rounds():
    ask = Script(*[_answer(confident=False)] * 3)
    found = verifier.review(ask, SHOWN, rounds=3)
    assert found.status == verifier.UNSURE and found.rounds == 3 and "3 rounds" in found.why
    assert all(fields == list(verifier.FIELDS) for _, fields, _ in ask.asked)  # nothing disputed: all of it again


def test_the_time_cap_stops_it():
    now = [0.0]

    def ask(text, fields, lines):
        now[0] += 200.0  # 200 s an answer on a slow laptop
        return _answer(confident=False)

    found = verifier.review(ask, SHOWN, rounds=6, seconds=300, clock=lambda: now[0])
    assert found.status == verifier.UNSURE and found.rounds == 2 and "out of time" in found.why


def test_an_answer_it_cannot_give_is_unsure():
    found = verifier.review(Script(RuntimeError("cut off at the token limit")), SHOWN)
    assert found.status == verifier.UNSURE and "cut off" in found.why


def test_an_outage_on_the_first_question_is_not_an_answer():
    from ap_coder.ai.inference import CodingError

    with pytest.raises(CodingError):
        verifier.review(Script(CodingError("The local model isn't answering", temporary=True)), SHOWN)
    # Answered once, then out of time on the second look: that is its verdict (not sure).
    late = verifier.review(Script(_answer(confident=False), CodingError("took longer", temporary=True)), SHOWN)
    assert late.status == verifier.UNSURE and late.rounds == 2 and "took longer" in late.why


def test_an_item_left_unanswered_is_not_confident():
    partial = {"fields": [{"field": "grand_total", "agree": True, "on_page": None, "reason": ""}], "lines": [],
               "confident": True, "summary": ""}  # fmt: skip
    found = verifier.review(Script(partial, partial, partial), SHOWN)
    assert found.status == verifier.UNSURE


def test_agreed_needs_every_item_agreed_in_a_confident_round():
    """Round 1 disputes one field, skips the rest and is not confident; round 2 answers only that field, confident.
    Nothing else was ever confirmed: it is not agreed, and the round that was not confident did not narrow the next."""
    skipped = {"fields": [{"field": "invoice_number", "agree": False, "on_page": "HPS-2026-0374", "reason": "x"}],
               "lines": [], "confident": False, "summary": ""}  # fmt: skip
    only_that = {"fields": [{"field": "invoice_number", "agree": True, "on_page": None, "reason": "ok"}],
                 "lines": [], "confident": True, "summary": ""}  # fmt: skip
    ask = Script(skipped, only_that, only_that)
    found = verifier.review(ask, SHOWN, rounds=3)
    assert found.status != verifier.AGREED
    assert ask.asked[1][1] == list(verifier.FIELDS) and ask.asked[1][2] == [1]  # all of it again
    # Extreme: only the vendor answered, then an empty confident answer.
    vendor_only = {"fields": [{"field": "vendor_name", "agree": True, "on_page": None, "reason": ""}], "lines": [],
                   "confident": False, "summary": ""}  # fmt: skip
    empty = {"fields": [], "lines": [], "confident": True, "summary": ""}
    assert verifier.review(Script(vendor_only, empty, empty), SHOWN, rounds=3).status != verifier.AGREED


def test_a_confident_round_still_narrows_to_what_it_disputed():
    ask = Script(_answer({"grand_total": "1,105.00"}), lambda fields: _answer(fields=fields, numbers=()))
    found = verifier.review(ask, SHOWN)
    assert (found.status, found.rounds) == (verifier.AGREED, 2) and ask.asked[1][1:] == (["grand_total"], [])


def test_every_hold_is_recorded_whatever_the_order():
    from ap_coder.ai import azure_check

    decided = {"state": "autonomous", "auto": True, "audit": False, "reason": "ok"}
    for first, second in ((azure_check.hold, verifier.hold), (verifier.hold, azure_check.hold)):
        held = first(decided, azure_check.Plan(hold=True) if first is azure_check.hold else verifier.Plan(hold=True))
        held = second(held, azure_check.Plan(hold=True) if second is azure_check.hold else verifier.Plan(hold=True))
        assert held["auto"] is False and held.get("azure_hold") and held.get("verifier_hold")
    not_auto = {"auto": False, "reason": "x"}
    assert verifier.hold(azure_check.hold(not_auto, azure_check.Plan(hold=True)), verifier.Plan(hold=True)) == not_auto


def test_a_line_it_disputes_twice():
    ask = Script(_answer(lines={1: "GL 6000 Office Supplies does not fit consulting"}),
                 lambda fields: _answer(lines={1: "still not office supplies"}, fields=fields))  # fmt: skip
    found = verifier.review(ask, SHOWN)
    assert found.status == verifier.DISAGREES and 1 in found.lines


# --- What it means for the invoice ---------------------------------------------------------------------------------


def test_the_issues_say_what_it_read_and_drop_a_field_since_corrected():
    result = {
        "status": verifier.DISAGREES,
        "fields": {"grand_total": {"value": 1150.0, "on_page": "1,105.00", "reason": "the total box"}},
        "lines": {},
    }
    [(severity, code, message)] = verifier.issues(result)
    assert (severity, code) == ("warning", "VERIFIER_DISAGREES") and "1,105.00" in message and "total" in message
    assert verifier.issues(result, {"grand_total": 1150.0}) and not verifier.issues(result, {"grand_total": 1105.0})
    unsure = verifier.issues({"status": verifier.UNSURE, "why": "out of time (5 min)", "fields": {}, "lines": {}})
    assert unsure[0][1] == "VERIFIER_UNSURE" and "out of time" in unsure[0][2]
    assert verifier.issues({"status": verifier.AGREED}) == []


def test_it_is_asked_whether_the_document_is_an_invoice_or_a_credit():
    """A credit entered as an invoice to pay: every digit right, the sign wrong. What the document is, by its total's
    sign, is asked like any field, so an answer that leaves it out is no agreement."""
    bill = {"grand_total": 325.5, "invoice_number": "CR-2045", "line_items": []}
    assert verifier.proposal(bill, None)["fields"]["document"] == "invoice"
    assert verifier.proposal({**bill, "grand_total": -325.5}, None)["fields"]["document"] == "credit note"
    shown = verifier.proposal(bill, None)
    left_out = _answer(numbers=(), fields=[f for f in verifier.FIELDS if f != "document"])
    assert verifier.review(Script(left_out, left_out, left_out), shown).status == verifier.UNSURE
    ask = Script(_answer({"document": "credit note"}, numbers=()),
                 lambda fields: _answer({"document": "credit note"}, fields=fields, numbers=()))  # fmt: skip
    found = verifier.review(ask, shown)
    assert found.status == verifier.DISAGREES and '"document": "invoice"' in ask.asked[0][0]
    result = {**found.to_dict(), "fields": {"document": {"value": "invoice", **found.fields["document"]}}}
    ((_, code, said),) = verifier.issues(result, bill)
    assert code == "VERIFIER_DISAGREES" and "document type: it reads credit note" in said
    assert verifier.issues(result, {**bill, "grand_total": -325.5}) == []  # turned round: no longer reported
    # The total, whose sign says it, is a person's to check; its value gets no rival "credit note".
    total = FieldResult("grand_total", 325.5, 0.99, "verified", sources={"rules": "325.50"})
    assert verifier.mark_capture(CaptureResult(fields={"grand_total": total}), result) == ["document"]
    assert total.status == CHECK and total.sources == {"rules": "325.50"} and "credit note" in total.reasons[0]


def test_it_is_told_where_two_readers_differ_not_what_they_read():
    """The total two readers read differently: the reviewer is told to look there first, and where it is printed; never
    the other value, nor who read which. A reader's own second choice, or a page it is not given, is not named."""
    at = Box(1, 0.80, 0.86, 0.92, 0.88)
    total = FieldResult("grand_total", 1150.0, 0.5, CHECK, [at], {"rules": "1,150.00", "other:1105.0": "vlm"})
    own_second = FieldResult("subtotal", 1000.0, 0.5, CHECK, [at], {"rules": "1,000.00", "other:900.0": "rules"})
    sure = FieldResult("tax_total", 150.0, 0.99, "verified", [at], {"rules": "150.00", "other:15.0": "vlm"})
    capture = CaptureResult(fields={"grand_total": total, "subtotal": own_second, "tax_total": sure})
    look = verifier.look_first(capture, [1])
    assert look == {"grand_total": " (page 1, bottom right)"} == verifier.look_first(capture.to_dict(), [1])
    assert verifier.look_first(capture, [2]) == {} == verifier.look_first(None, [1])
    asked = verifier.question({**SHOWN, "look_first": look}, list(verifier.FIELDS), [1], None)
    assert "total (page 1, bottom right)" in asked and "1105" not in asked
    assert not any(who in asked for who in ("vlm", "rules", "OvisOCR2", "look_first"))
    assert "differ" not in verifier.question({**SHOWN, "look_first": look}, ["currency"], [], None)  # not asked again
    assert "differ" not in verifier.question(SHOWN, list(verifier.FIELDS), [1], None)
    capture.checks.append({"code": "CREDIT_SIGN", "ok": True, "fields": [], "detail": "titled both"})
    assert verifier.look_first(capture, [1])["document"] == " (its title, page 1)"


def test_settings_are_kept_within_bounds(tmp_path):
    from ap_coder.core.store import Store

    s = Store(tmp_path / "a.db")
    assert verifier.load_settings(s) == verifier.ReviewerSettings(True, 3, 5.0)
    verifier.save_settings(s, on=False, rounds=99, minutes=0)
    assert verifier.load_settings(s) == verifier.ReviewerSettings(False, verifier.MAX_ROUNDS, 0.5)


def test_the_queue(tmp_path):
    from ap_coder.core.store import Store

    s = Store(tmp_path / "a.db")
    assert s.queue_verification(5, "every invoice") and s.queue_verification(6)
    taken = s.next_verification(after_page_reader=False)
    assert taken["invoice_id"] == 5 and s.verification(5)["status"] == "verifying"
    assert not s.queue_verification(5)  # being reviewed: left to finish
    s.finish_verification(5, "done", result={"status": "agreed"}, rounds=1, seconds=40)
    assert s.verification(5)["result"] == {"status": "agreed"} and s.verification_counts()["agreed"] == 1
    assert s.queue_verification(5)  # read again (the page reader): reviewed again, its old result kept until then
    assert s.verification(5)["status"] == "waiting" and s.verification(5)["result"] == {"status": "agreed"}
    s.queue_page_read(6, "new")
    assert s.next_verification(after_page_reader=True)["invoice_id"] == 5  # 6 waits for the page reader
    assert s.next_verification(after_page_reader=True) is None


def _reviews(store, ground_truth, *rows):  # noqa: F811
    """Invoices in the AI reviewer's line, each (why it is in line, its due date, hours it has waited)."""
    import datetime as dt

    ids = []
    for reason, due, hours in rows:
        invoice_id = store.add_invoice(PDF, ground_truth, None)
        store.queue_verification(invoice_id, reason)
        asked = (dt.datetime.now() - dt.timedelta(hours=hours)).isoformat(timespec="seconds")
        with store._conn() as conn:
            conn.execute("UPDATE invoices SET due_date = ? WHERE id = ?", (due, invoice_id))
            conn.execute("UPDATE verifications SET created_at = ? WHERE invoice_id = ?", (asked, invoice_id))
        ids.append(invoice_id)
    return ids


def _reviewed(store):  # noqa: F811
    order = []
    while (row := store.next_verification(after_page_reader=False)) is not None:
        order.append(row["invoice_id"])
    return order


def test_the_reviewer_reviews_what_a_person_asked_for_first(store, ground_truth):  # noqa: F811
    """The review screen's "Have it checked again" before the invoices waiting longer, a touchless one or one due
    sooner (D-171)."""
    waiting, held, asked = _reviews(
        store,
        ground_truth,
        ("every invoice", "2026-01-01", 3),
        ("held for touchless", "2026-01-01", 2),
        ("asked by Ann", "2027-01-01", 1),
    )
    assert _reviewed(store) == [asked, held, waiting]


def test_then_an_invoice_touchless_processing_waits_on(store, ground_truth):  # noqa: F811
    older, sooner, held = _reviews(
        store,
        ground_truth,
        ("every invoice", "2026-03-01", 3),
        ("every invoice", "2026-01-01", 2),
        ("held for touchless", "2026-06-01", 1),
    )
    assert _reviewed(store) == [held, sooner, older]


def test_then_the_one_due_soonest_and_of_those_due_alike_the_one_waiting_longest(store, ground_truth):  # noqa: F811
    later, sooner, no_date, newer, oldest = _reviews(
        store,
        ground_truth,
        ("every invoice", "2026-12-01", 5),
        ("every invoice", "2026-11-10", 1),
        ("every invoice", None, 9),
        ("every invoice", "2026-11-20", 2),
        ("demo", "2026-11-20", 3),
    )
    assert _reviewed(store) == [sooner, oldest, newer, later, no_date]


def test_a_review_under_way_is_renewed_while_it_runs(store, monkeypatch):  # noqa: F811
    """Its reviewer renews it (D-171), as the page reader does its reads: another takes it again only once this one
    stopped renewing it for READING_STALE_SECONDS, not after two hours."""
    import time

    from ap_coder.core.store import Store, page_queue

    monkeypatch.setattr(page_queue, "READING_RENEW_SECONDS", 0.05)
    verifier.save_settings(store, on=True, rounds=1, minutes=1.0)
    store.queue_verification(41, "asked by Ann")
    renewed, real = [], Store.renew_verification
    monkeypatch.setattr(Store, "renew_verification",
                        lambda self, iid, reader: renewed.append((iid, reader)) or real(self, iid, reader))  # fmt: skip

    def review(*_: object) -> verifier.Outcome:  # runs until renewed 3 times (a write takes ~150 ms on Windows)
        deadline = time.monotonic() + 10
        while len(renewed) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        return verifier.Outcome(41, "agreed")

    monkeypatch.setattr(verifier, "_verify", review)
    assert verifier.verify_one(_settings(), store).status == "agreed"
    assert len(renewed) >= 3 and set(renewed) == {(41, page_worker.READER_ID)}
    time.sleep(0.1)  # (a renewal that began as the review ended)
    count = len(renewed)
    time.sleep(0.2)
    assert len(renewed) == count  # its heartbeat ended with it


def test_a_review_that_ends_without_a_result_keeps_the_last_result(tmp_path):
    from ap_coder.core.store import Store

    s = Store(tmp_path / "a.db")
    s.queue_verification(5)
    s.next_verification(after_page_reader=False)
    s.finish_verification(5, "done", result={"status": "disagreed"}, rounds=2, seconds=30)
    s.queue_verification(5)
    s.next_verification(after_page_reader=False)
    s.finish_verification(5, "failed", error="the chat model stopped")
    assert s.verification(5)["status"] == "failed" and s.verification(5)["result"] == {"status": "disagreed"}


# --- With the chat model: thinking on, the page images, the schema -------------------------------------------------


def test_the_model_is_asked_to_think_with_the_pages(monkeypatch, reference):
    from ap_coder.ai import local_llm
    from ap_coder.ai.imaging import PageImage
    from ap_coder.ai.inference import THINKING_TOKENS

    monkeypatch.setattr(local_llm, "_fetch_json", REAL_FETCH)
    server = FakeLMStudio(["gemma-4-12b"], [{"id": "gemma-4-12b", "type": "vlm", "state": "loaded"}],
                          lambda body: chat_reply(json.dumps(_answer()), model="gemma-4-12b"))  # fmt: skip
    try:
        from ap_coder.ai.inference import InvoiceCoder

        coder = InvoiceCoder(local_settings(server.base_url), reference, provider="local")
        image = PageImage(1, "image/png", b"\x89PNG\r\n\x1a\n" + b"0" * 20)
        found = verifier.review(verifier.ask_model(coder, [image]), SHOWN)
    finally:
        server.close()
    assert found.status == verifier.AGREED
    body = server.chats[-1]
    assert body["chat_template_kwargs"] == {"enable_thinking": True} and body["reasoning_effort"] == "high"
    assert body["max_tokens"] >= THINKING_TOKENS
    content = body["messages"][-1]["content"]
    assert any(part.get("type") == "image_url" for part in content)
    assert "Think it through" in body["messages"][0]["content"]


def test_a_draft_in_its_thinking_is_not_its_answer():
    class Thinker(FakeCoder):
        def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
            draft = "Draft: " + json.dumps(_answer()) + " wait"
            message = SimpleNamespace(content="Hmm, the total looks wrong.", reasoning_content=draft, model_extra={})
            return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])

    found = verifier.review(verifier.ask_model(Thinker(), []), SHOWN)
    assert found.status == verifier.UNSURE and "no usable answer" in found.why


def test_each_call_is_given_only_the_time_left():
    """The budget (5 minutes an invoice) bounds each call, not only the gap between calls: one call can't run the
    full AP_LLM_TIMEOUT_SECONDS."""
    left = [300.0]
    coder = FakeCoder(_answer(), _answer())
    verifier.ask_model(coder, [], seconds_left=lambda: left[0])("check", list(verifier.FIELDS), [1])
    left[0] = 2.0
    verifier.ask_model(coder, [], seconds_left=lambda: left[0])("check", list(verifier.FIELDS), [1])
    assert coder.timeouts == [300.0, verifier.MIN_CALL_SECONDS]


# --- In line: held from touchless approval until it agrees ---------------------------------------------------------


class FakeCoder:
    """The chat model, answering ``answers`` in turn (agree, or what to dispute)."""

    def __init__(self, *answers, vision=True):
        self.answers = list(answers)
        self.settings = _settings()
        self.profile = SimpleNamespace(supports_vision=vision)
        self.calls, self.timeouts = [], []

    def _prepare_local(self):
        return "gemma-4-12b"

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        import re

        self.calls.append(thinking)
        self.timeouts.append(timeout)
        data = self.answers.pop(0)
        fields = schema["properties"]["fields"]["items"]["properties"]["field"]["enum"]
        data = data(fields) if callable(data) else data
        # Every line it was asked about is answered (agreed, unless disputed).
        asked = messages[-1]["content"][0]["text"].split("For reference")[0]
        numbers = sorted({int(n) for n in re.findall(r'"line_number": (\d+)', asked)})
        disputed = {li["line_number"]: li for li in data["lines"] if not li["agree"]}
        data = {**data, "lines": [disputed.get(n) or {"line_number": n, "agree": True, "reason": ""}
                                  for n in numbers]}  # fmt: skip
        message = SimpleNamespace(content=json.dumps(data), reasoning_content="", model_extra={})
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])


def _read_by_the_page_reader(store, monkeypatch):  # noqa: F811
    transcript = (PDF.parent / f"{STEM}.md").read_text(encoding="utf-8")
    status = page_reader.ReaderStatus(reachable=True, lm_studio=True, model=MODEL, document_reader=True,
                                      state="loaded", candidates=[MODEL])  # fmt: skip
    monkeypatch.setattr(page_reader, "reader_status", lambda settings, use_cache=True: status)
    monkeypatch.setattr(page_reader, "load_reader", lambda settings, model=None: "")
    monkeypatch.setattr(page_reader, "read_document", lambda settings, path, **kw: page_reader.PageReading(
        model=MODEL, pages=[transcript], seconds=[90.0], page_count=1))  # fmt: skip
    return page_worker.read_one(_settings(), store)


def test_touchless_waits_for_the_reviewer_then_it_approves(store, touchless, monkeypatch):  # noqa: F811
    result = InvoicePipeline(_settings(), store.reference_data(), store=store).process(PDF)
    iid = result.invoice_id
    assert store.verification(iid)["status"] == "waiting"
    outcome = _read_by_the_page_reader(store, monkeypatch)
    assert outcome.status == "done" and outcome.updated and not outcome.auto_approved  # held for the reviewer
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW and inv["meta"]["capture"].get("verifier_hold")
    assert store.verification(iid)["status"] == "waiting"  # reviewed again, as the page reader left it

    from tests.ai.test_azure_check import _code_the_lines, _touchless_vendor

    _touchless_vendor(store, _code_the_lines(store, iid))  # touchless still applies, as it stands now
    coder = FakeCoder(_answer())
    done = verifier.verify_one(_settings(), store, coder=coder)
    assert done.status == verifier.AGREED and done.approved and coder.calls == [True]  # asked with thinking on
    assert 0 < coder.timeouts[0] <= 300  # within the reviewer's 5 minutes, not the 600 s of any call
    inv = store.get_invoice(iid)
    assert inv["status"] == APPROVED and "verifier_hold" not in inv["meta"]["capture"]
    assert inv["meta"]["verifier"]["status"] == verifier.AGREED


def _held_for_the_reviewer(store, monkeypatch, coded=False, **capture):  # noqa: F811
    """An invoice waiting for the AI reviewer, of a touchless vendor. ``coded``: its lines given accounts, so that only
    the guard a test is about can keep it from being approved (B-1526)."""
    from tests.ai.test_azure_check import _code_the_lines, _touchless_vendor

    iid = InvoicePipeline(_settings(), store.reference_data(), store=store).process(PDF).invoice_id
    _read_by_the_page_reader(store, monkeypatch)
    _touchless_vendor(store, store.get_invoice(iid)["ai_output"])
    if coded:
        _code_the_lines(store, iid)
    if capture:
        notes = {**store.get_invoice(iid)["meta"]["capture"], **capture}
        store.update_after_check(iid, None, None, (), {"capture": notes})
    return iid


def test_the_guards_below_are_not_vacuous_the_reviewer_agreeing_approves_a_coded_invoice(store, touchless, monkeypatch):  # noqa: F811
    """B-1526: the two guard tests below held an invoice whose lines had no account, which is never approved without a
    person anyway: they passed with nothing guarded. Coded, with nothing else in the way, the reviewer agreeing
    approves it: each guard is what keeps it back."""
    iid = _held_for_the_reviewer(store, monkeypatch, coded=True)
    done = verifier.verify_one(_settings(), store, coder=FakeCoder(_answer()))
    assert done.status == verifier.AGREED and done.approved and store.get_invoice(iid)["status"] == "approved"


@pytest.mark.parametrize("meanwhile", ["named", "companies loaded"])
def test_the_reviewer_agreeing_leaves_one_whose_company_changed_for_a_person(store, touchless, monkeypatch, meanwhile):  # noqa: F811
    """B-2926, B-2930: held for the AI reviewer under the company its supplier's history gave, then its company was
    decided otherwise while it waited (a Settings → Review name line saying whose the bill-to printed is), or JD
    Edwards' companies loaded (it had none): the reviewer agreeing approved it without a person under the company it
    was processed with (or none, later held at the batch), though the checks it passed decided another; then under the
    one decided, with its PO match and taxes worked out under the other. Its coding is another company's than its
    checks decide: it is left for a person, said why."""
    from tests.ai.test_azure_check import _companies_loaded

    store.import_erp_vouchers([{"key": "00210-PV-700101-001", "vendor_name": "Harbourview Professional Services LLP",
                                "invoice_number": "HPS-2025-0001", "total": 100.0, "invoice_date": "2025-01-02",
                                "an8": "", "document": "700101"}])  # fmt: skip
    if meanwhile == "named":
        _companies_loaded(store)
    iid = _held_for_the_reviewer(store, monkeypatch, coded=True)
    held = store.get_invoice(iid)["ai_output"]
    assert (held.get("company"), held.get("company_how")) == (("00210", "history") if meanwhile == "named" else
                                                              (None, None))  # fmt: skip
    if meanwhile == "named":
        store.set_setting("our_names", "Fabrikam Canada = 220")  # the bill-to printed: 00220's
        # (one the supplier has billed too: a name its history never billed decides nothing, D-431)
        store.import_erp_vouchers([{"key": "00220-PV-700102-001", "vendor_name": "Harbourview Professional Services "
                                    "LLP", "invoice_number": "HPS-2025-0002", "total": 100.0,
                                    "invoice_date": "2025-01-03", "an8": "", "document": "700102"}])  # fmt: skip
    else:
        _companies_loaded(store)
    done = verifier.verify_one(_settings(), store, coder=FakeCoder(_answer()))
    assert done.status == verifier.AGREED and not done.approved
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW and not inv["final_output"]
    was, now = ("00210", "00220") if meanwhile == "named" else ("none", "00210")
    assert f"its company was decided again while it waited ({was}, now {now})" in inv["meta"]["capture"]["reason"]


def test_a_review_another_reader_took_over_is_not_folded_in(store, touchless, monkeypatch):  # noqa: F811
    """The AI reviewer paused past the stale time (a VM saved): another reader took the review. As the first woke, its
    end of the review was refused (B-787), but it folded its answer in all the same, and approved the invoice held
    for it on that answer (B-1770). Only the reader whose review it still is folds its answer in."""
    iid = _held_for_the_reviewer(store, monkeypatch, coded=True)  # (agreed, it would be approved: the test above)

    def taken_meanwhile(fields):  # the reviewer paused as it asked: another reader took the review meanwhile
        with store._conn() as conn:
            conn.execute("UPDATE verifications SET updated_at = '2000-01-01T00:00:00', renewed = julianday('now') - 1 "
                         "WHERE invoice_id = ?", (iid,))  # fmt: skip
        assert store.next_verification(after_page_reader=False, reader="another")["invoice_id"] == iid
        return _answer(fields=fields)

    done = verifier.verify_one(_settings(), store, coder=FakeCoder(taken_meanwhile))
    assert done.status == "skipped" and "another reader" in done.message and not done.approved, done
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW and "verifier" not in inv["meta"]
    assert (store.verification(iid)["status"], store.verification(iid)["reader"]) == ("verifying", "another")


def test_the_reviewer_agreeing_does_not_approve_past_a_pending_azure_hold(store, touchless, monkeypatch):  # noqa: F811
    iid = _held_for_the_reviewer(store, monkeypatch, coded=True, azure_hold=True)
    done = verifier.verify_one(_settings(), store, coder=FakeCoder(_answer()))
    assert done.status == verifier.AGREED and not done.approved
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW and inv["meta"]["capture"].get("azure_hold")


def test_a_reopen_during_the_review_keeps_aps_corrections(store, touchless, monkeypatch):  # noqa: F811
    """AP approves with a correction and reopens it while the reviewer is still looking: the reviewer agreeing with
    the old proposal must not approve it over AP's coding."""
    iid = _held_for_the_reviewer(store, monkeypatch, coded=True)
    proposed = store.get_invoice(iid)["ai_output"]
    corrected = {**proposed, "invoice_number": "CORRECTED-1"}

    def meanwhile(fields):
        store.approve_invoice(iid, corrected, "Mia")
        store.reopen(iid, "Mia", "one more look")
        return _answer(fields=fields)

    done = verifier.verify_one(_settings(), store, coder=FakeCoder(meanwhile))
    assert done.status == verifier.AGREED and not done.approved
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW and inv["final_output"]["invoice_number"] == "CORRECTED-1"


def test_a_disagreement_marks_the_field_and_sends_it_to_a_person(store, touchless, monkeypatch):  # noqa: F811
    result = InvoicePipeline(_settings(), store.reference_data(), store=store).process(PDF)
    iid = result.invoice_id
    _read_by_the_page_reader(store, monkeypatch)
    wrong = {"grand_total": "9,999.00"}
    coder = FakeCoder(_answer(wrong), lambda fields: _answer(wrong, fields=fields))
    done = verifier.verify_one(_settings(), store, coder=coder)
    assert done.status == verifier.DISAGREES and not done.approved
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW and inv["requires_review"]
    codes = {i["code"] for i in inv["validation"]["issues"]}
    assert "VERIFIER_DISAGREES" in codes
    capture = store.get_capture(iid)
    total = capture["fields"]["grand_total"]
    assert total["status"] == CHECK and "other:9,999.00" in total["sources"]
    assert any("AI reviewer reads 9,999.00" in r for r in total["reasons"])
    # Reviewed again (a new reading): the old issue is replaced, not added to.
    store.queue_verification(iid)
    verifier.verify_one(_settings(), store, coder=FakeCoder(_answer()))
    codes = [i["code"] for i in store.get_invoice(iid)["validation"]["issues"]]
    assert "VERIFIER_DISAGREES" not in codes


def test_a_proposal_it_reviewed_with_the_same_model_is_not_reviewed_again(store, touchless, monkeypatch):  # noqa: F811
    """Read again by the page reader with nothing changed, the invoice went back in line and was reviewed again: a
    multi-minute call for the same answer. That very proposal's review by that model stands, folded in again; a
    person asking for it again, a changed proposal or another model still has it reviewed."""
    from tests.webclient import client_for, post

    iid = InvoicePipeline(_settings(), store.reference_data(), store=store).process(PDF).invoice_id
    _read_by_the_page_reader(store, monkeypatch)
    wrong = {"grand_total": "9,999.00"}
    coder = FakeCoder(_answer(wrong), lambda fields: _answer(wrong, fields=fields))
    assert verifier.verify_one(_settings(), store, coder=coder).status == verifier.DISAGREES
    store.queue_page_read(iid, "read again", requested_by="Mia")
    _read_by_the_page_reader(store, monkeypatch)  # the same reading: the same proposal, put in line again
    assert store.verification(iid)["status"] == "waiting"
    silent = FakeCoder()  # no answer to give: asked anything, it fails
    kept = verifier.verify_one(_settings(), store, coder=silent)
    assert kept.status == verifier.DISAGREES and silent.calls == [] and store.verification(iid)["status"] == "done"
    assert "VERIFIER_DISAGREES" in {i["code"] for i in store.get_invoice(iid)["validation"]["issues"]}

    def reviewed(model="gemma-4-12b", *answers):
        coder = FakeCoder(*answers)
        coder._prepare_local = lambda: model
        done = verifier.verify_one(_settings(), store, coder=coder)
        return done.status == verifier.AGREED and coder.calls == [True] * len(answers)

    assert post(client_for(store), f"/review/{iid}/review-again").status_code == 200  # a person asks
    store.queue_page_read(iid, "read again", requested_by="Mia")
    _read_by_the_page_reader(store, monkeypatch)  # the page reader's reading meanwhile: still as the person asked
    assert reviewed("gemma-4-12b", _answer())
    inv = store.get_invoice(iid)
    changed = {**inv["ai_output"], "invoice_number": "HPS-2026-0348"}
    assert store.replace_proposal(iid, changed, inv["validation"], None)
    verifier.queue(store, iid, verifier.Plan(queue=True))
    assert reviewed("gemma-4-12b", _answer())
    verifier.queue(store, iid, verifier.Plan(queue=True))
    assert reviewed("qwen3.5-9b", _answer())
    verifier.queue(store, iid, verifier.Plan(queue=True))
    assert reviewed("qwen3.5-9b")  # its review of this proposal stands: not asked


def test_no_chat_model_leaves_it_in_line(store, touchless, monkeypatch):  # noqa: F811
    result = InvoicePipeline(_settings(), store.reference_data(), store=store).process(PDF)
    store.finish_page_read(result.invoice_id, "done")
    done = verifier.verify_one(_settings(), store, coder=FakeCoder(vision=False))
    assert done.status == "postponed" and store.verification(result.invoice_id)["status"] == "waiting"
    assert "can't see pages" in store.verification(result.invoice_id)["error"]


class DownCoder(FakeCoder):
    """LM Studio stopped (or one call ran out of time) after the model was found: every call fails as the real
    coder's does."""

    def __init__(self, failure):
        super().__init__()
        self.failure = failure

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        import httpx
        import openai

        from ap_coder.ai.inference import InvoiceCoder

        request = httpx.Request("POST", "http://127.0.0.1:9/v1/chat/completions")
        exc = openai.APITimeoutError(request) if self.failure == "timeout" else openai.APIConnectionError(
            request=request)  # fmt: skip
        raise InvoiceCoder._local_error(self, exc, timeout)


@pytest.mark.parametrize("failure", ["stopped", "timeout"])
def test_the_servers_outage_is_not_the_reviewers_verdict(store, touchless, monkeypatch, failure):  # noqa: F811
    """The chat model not answering the first question is no review: the invoice stays in line, held, with no
    VERIFIER_UNSURE; after MAX_TRIES such outages it leaves the line as failed (put in line again, it starts over)."""
    iid = _held_for_the_reviewer(store, monkeypatch)
    for attempt in range(1, verifier.MAX_TRIES):
        done = verifier.verify_one(_settings(), store, coder=DownCoder(failure))
        row = store.verification(iid)
        assert done.status == "postponed" and row["status"] == "waiting" and row["tries"] == attempt
        inv = store.get_invoice(iid)
        assert inv["meta"]["capture"].get("verifier_hold") and "verifier" not in inv["meta"]
        assert not any(i["code"].startswith("VERIFIER") for i in inv["validation"]["issues"])
    done = verifier.verify_one(_settings(), store, coder=DownCoder(failure))
    assert done.status == "failed" and store.verification(iid)["status"] == "failed"
    assert store.get_invoice(iid)["meta"]["capture"].get("verifier_hold")  # never approved without the review
    assert store.queue_verification(iid) and store.verification(iid)["tries"] == 0


def test_the_reviewer_is_shown_the_math(store):  # noqa: F811
    """The stored proposal carries gl_distribution, which the coding model refuses: the math is still worked out."""
    iid = InvoicePipeline(_settings(), store.reference_data(), store=store).process(PDF).invoice_id
    output = store.get_invoice(iid)["ai_output"]
    assert "gl_distribution" in output
    shown = verifier.proposal(output, None)
    assert shown.get("math") and all(row.startswith(("OK", "WRONG")) for row in shown["math"])
    assert "the math worked out again" in verifier.question(shown, ["grand_total"], [], None)
    assert '"math"' in verifier.question(shown, ["grand_total"], [], None)


def test_with_the_reviewer_off_nothing_waits_for_it(store, touchless, monkeypatch):  # noqa: F811
    verifier.save_settings(store, on=False, rounds=3, minutes=5)
    result = InvoicePipeline(_settings(), store.reference_data(), store=store).process(PDF)
    assert store.verification(result.invoice_id) is None
    assert verifier.verify_one(_settings(), store, coder=FakeCoder()) is None
    assert _read_by_the_page_reader(store, monkeypatch).auto_approved


def test_the_background_thread_reviews_when_nothing_is_left_to_read(store, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(verifier, "verify_one", lambda settings, store, **kw: seen.append(kw) or None)
    reader = page_worker.BackgroundReader(_settings, lambda: store)
    monkeypatch.setattr(page_worker, "ready", lambda settings, store: ("", "OvisOCR2 isn't running"))
    assert reader._review_one(_settings(), store) is None  # nothing reviewed: the round's pause is the reader's
    assert seen == [{"after_page_reader": False}]  # OvisOCR2 not running: nothing waits for it


def test_the_reviewer_is_shown_the_gl_account_names(store, touchless, monkeypatch):  # noqa: F811
    """It asked the store for the accounts of table "gl", which raises: the error was swallowed and the AI reviewer
    never saw an account's name, only its code."""
    _held_for_the_reviewer(store, monkeypatch)
    shown = []
    real = verifier.proposal
    monkeypatch.setattr(verifier, "proposal", lambda output, vendor, names=None: shown.append(names) or real(
        output, vendor, names))  # fmt: skip
    verifier.verify_one(_settings(), store, coder=FakeCoder(_answer()))
    names = {a["code"]: a["description"] for a in store.list_accounts("gl_accounts")}
    assert names and shown == [names]


def test_a_review_cut_short_is_put_back_in_line_at_once(tmp_path):
    """A review interrupted (the dashboard closed during it) stayed "verifying" for two hours, and a review that
    ended after its invoice was put back in line still wrote its end over it. Like the page reader's queue, each
    review now names the process doing it, and the end of one no longer under way changes nothing."""
    import sqlite3

    from ap_coder.core.store import Store

    s = Store(tmp_path / "a.db")
    for invoice_id in (5, 6):
        s.queue_verification(invoice_id)
    gone = "999999999:dead:"  # a process that no longer runs
    assert s.next_verification(after_page_reader=False, reader=gone)["reader"] == gone
    assert s.next_verification(after_page_reader=False, reader=page_worker.READER_ID)["invoice_id"] == 6
    assert s.release_verifications(lambda reader: reader != gone) == 1
    assert s.verification(5)["status"] == "waiting" and s.verification(6)["status"] == "verifying"
    assert not s.finish_verification(5, "done", result={"status": "agreed"})  # no longer under way: left in line
    assert s.verification(5)["status"] == "waiting" and s.verification(5)["result"] is None
    assert s.finish_verification(6, "done", result={"status": "agreed"})
    assert s.next_verification(after_page_reader=False, reader=gone)["invoice_id"] == 5
    assert page_worker.release_interrupted(s) == 1 and s.verification(5)["status"] == "waiting"
    with sqlite3.connect(s.path) as conn:  # a database of an older version, without the column
        conn.execute("ALTER TABLE verifications DROP COLUMN reader")
    assert Store(s.path).next_verification(after_page_reader=False)["reader"] == ""


def test_a_review_taken_over_by_another_process_is_not_ended_by_the_first(tmp_path):
    """A review put back in line and taken by another process could still be ended by the process that started it
    first: its result went over the second one's review under way (B-787). Only the process doing it ends it."""
    from ap_coder.core.store import Store

    s = Store(tmp_path / "a.db")
    s.queue_verification(5)
    first, second = "999999999:dead:", page_worker.READER_ID
    assert s.next_verification(after_page_reader=False, reader=first)["reader"] == first
    assert s.release_verifications(lambda reader: reader != first) == 1
    assert s.next_verification(after_page_reader=False, reader=second)["reader"] == second
    assert not s.finish_verification(5, "done", result={"status": "agreed"}, reader=first)
    assert s.verification(5)["status"] == "verifying" and s.verification(5)["result"] is None
    assert s.finish_verification(5, "done", result={"status": "agreed"}, reader=second)


def test_the_reviewers_timeout_names_its_own_minutes_not_the_environment_variable():
    """B-1525: the AI reviewer's calls are capped by its own minutes (Settings → Reading), yet its timeout said "allow
    longer with AP_LLM_TIMEOUT_SECONDS", which changes nothing for it, and "LM Studio may still be loading it" while
    the model was loaded and slow."""
    import httpx
    import openai

    from ap_coder.ai.inference import InvoiceCoder
    from ap_coder.core.config import Settings

    class Bare:
        settings = Settings()

    exc = openai.APITimeoutError(httpx.Request("POST", "http://127.0.0.1:9/v1/chat/completions"))
    reviewer = InvoiceCoder._local_error(Bare(), exc, 30.0)
    assert "Settings → Reading" in str(reviewer) and "AP_LLM_TIMEOUT_SECONDS" not in str(reviewer)
    assert reviewer.temporary
    coding = InvoiceCoder._local_error(Bare(), exc)  # the coding call: the environment variable is its limit
    assert "AP_LLM_TIMEOUT_SECONDS" in str(coding)


def test_a_line_it_disputed_is_no_longer_reported_once_the_clerk_recodes_it(store, touchless, monkeypatch):  # noqa: F811
    """B-1527: a field the AI reviewer disputed drops from its warning once the clerk changes it, as its help says ("the
    warning goes once it matches"); a disputed line stayed whatever the clerk did to it."""
    iid = _held_for_the_reviewer(store, monkeypatch, coded=True)
    disputes = {"lines": [{"line_number": 1, "agree": False, "reason": "the GL account does not fit consulting"}]}

    def twice(fields):
        return {**_answer(fields=fields), **disputes}

    verifier.verify_one(_settings(), store, coder=FakeCoder(twice, twice))
    result = store.verification(iid)["result"]
    output = dict(store.get_invoice(iid)["ai_output"])
    assert any("line 1" in message for _, _, message in verifier.issues(result, output))  # as it was reviewed
    lines = [dict(li) for li in output["line_items"]]
    lines[0]["predicted_gl_code"] = "6100"
    assert not any("line 1" in m for _, _, m in verifier.issues(result, {**output, "line_items": lines}))
    assert any("line 1" in message for _, _, message in verifier.issues(result))  # no screen: as stored


def test_the_readers_tally_counts_the_reviews_that_could_not_be_done(store, touchless, monkeypatch):  # noqa: F811
    """B-3673: Settings → Reading's line for the AI reviewer counted those agreed, disagreeing, not sure and waiting,
    never those that failed: once every review had failed it showed no count at all."""
    from ap_coder.ai import reading

    iid = _held_for_the_reviewer(store, monkeypatch)
    for _ in range(verifier.MAX_TRIES):
        verifier.verify_one(_settings(), store, coder=DownCoder("stopped"))
    assert store.verification(iid)["status"] == "failed"
    out = reading.ReadingStatus(page_reader_ready=True, gl_model="gemma-4-12b", lm_studio=True)
    assert "1 couldn't be checked" in reading._reviewer(store, out).detail


def test_the_last_try_after_time_outs_does_not_say_to_start_lm_studio(store, touchless, monkeypatch):  # noqa: F811
    """B-3674: after its last time-out the review said to check again "once LM Studio is running with the model
    loaded": it was running, only too slow for the minutes given."""
    iid = _held_for_the_reviewer(store, monkeypatch)
    for _ in range(verifier.MAX_TRIES):
        verifier.verify_one(_settings(), store, coder=DownCoder("timeout"))
    error = store.verification(iid)["error"]
    assert "LM Studio is running" not in error
    assert "too slow" in error and "5 min" in error and "Settings → Reading" in error


def test_the_last_try_after_lm_studio_stopped_still_says_to_start_it(store, touchless, monkeypatch):  # noqa: F811
    iid = _held_for_the_reviewer(store, monkeypatch)
    for _ in range(verifier.MAX_TRIES):
        verifier.verify_one(_settings(), store, coder=DownCoder("stopped"))
    assert "once LM Studio is running with the model loaded" in store.verification(iid)["error"]


def test_no_usable_answer_is_never_cut_in_the_middle_of_a_word():
    """B-3675: the reason a reply could not be read was cut at 160 characters, part way through a word."""
    from ap_coder.ai.local_llm import THINKING_MESSAGE

    said = THINKING_MESSAGE.format(limit=" (it stopped at the 12,000-token limit)")
    found = verifier.review(Script(RuntimeError(said)), SHOWN)
    assert found.why == f"no usable answer ({said})"
