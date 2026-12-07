"""D-413: the AI reviewer pauses itself (verifier.py): after PAUSE_AFTER reviews in a row whose question the chat
model gave no answer to (no answer in its minutes, or a reply that thought to its token limit and never wrote its
answer) it takes no review from the line but one a person asked for; every invoice stays held for a person meanwhile;
Try again on Settings → Reading, a save of its form or another chat model lets it go on, with what failed for want of
an answer put back in line."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

from ap_coder.ai import local_llm, verifier
from ap_coder.ai.pipeline import InvoicePipeline
from ap_coder.core.store import APPROVED, REVIEW
from tests.ai.test_uniform_reading import _settings, store, touchless  # noqa: F401 - fixtures
from tests.ai.test_verifier import (
    PDF,
    DownCoder,
    FakeCoder,
    _answer,
    _held_for_the_reviewer,
    _read_by_the_page_reader,
)
from tests.conftest import SAMPLES
from tests.webclient import client_for, follow, post

OTHER = SAMPLES / "chinook_AB_GST_CCO-26-10418.pdf"


def _queued(store, path=OTHER):  # noqa: F811
    """A second invoice in the reviewer's line, read by the page reader already."""
    iid = InvoicePipeline(_settings(), store.reference_data(), store=store).process(path).invoice_id
    store.finish_page_read(iid, "done")
    assert store.verification(iid)["status"] == "waiting"
    return iid


def _paused(store, monkeypatch):  # noqa: F811
    """Invoice A timed out MAX_TRIES times in a row: the reviewer is paused. (A, B): B still waits in line."""
    a = _held_for_the_reviewer(store, monkeypatch)
    b = _queued(store)
    for _ in range(verifier.MAX_TRIES):
        done = verifier.verify_one(_settings(), store, coder=DownCoder("timeout"))
        assert done.invoice_id == a
    return a, b


class ThinksToItsLimit(FakeCoder):
    """A model that thinks until the token limit and never writes its answer."""

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        self.calls.append(thinking)
        message = SimpleNamespace(content="", reasoning_content="Let me look at the total… " * 50, model_extra={})
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="length")])


def test_three_reviews_in_a_row_with_no_answer_pause_the_reviewer(store, touchless, monkeypatch):  # noqa: F811
    a, b = _paused(store, monkeypatch)
    state = verifier.paused(store)
    assert state and state["in_a_row"] == verifier.PAUSE_AFTER == 3 and state["model"] == "gemma-4-12b"
    assert state["minutes"] == verifier.DEFAULT_MINUTES and state["at"]
    assert store.verification(a)["status"] == "failed"
    answering = FakeCoder(_answer())
    assert verifier.verify_one(_settings(), store, coder=answering) is None  # nothing taken from the line
    assert answering.calls == [] and store.verification(b)["status"] == "waiting"
    assert store.verification(b)["tries"] == 0


def test_an_answer_between_time_outs_starts_the_count_over(store, touchless, monkeypatch):  # noqa: F811
    a = _held_for_the_reviewer(store, monkeypatch)
    b = _queued(store)
    for _ in range(verifier.MAX_TRIES - 1):
        verifier.verify_one(_settings(), store, coder=DownCoder("timeout"))
    assert verifier.pause_state(store)["in_a_row"] == 2 and not verifier.paused(store)
    done = verifier.verify_one(_settings(), store, coder=FakeCoder(_answer()))
    assert done.invoice_id == a and done.status == verifier.AGREED
    assert verifier.pause_state(store) == {}
    assert verifier.verify_one(_settings(), store, coder=DownCoder("timeout")).invoice_id == b
    assert verifier.pause_state(store)["in_a_row"] == 1 and not verifier.paused(store)


def test_a_reply_that_thought_to_its_token_limit_counts_as_no_answer(store, touchless, monkeypatch):  # noqa: F811
    iid = _held_for_the_reviewer(store, monkeypatch)
    for n in range(1, verifier.PAUSE_AFTER + 1):
        store.queue_verification(iid, "asked by Mia")  # (each such review is done: unsure, not tried again)
        done = verifier.verify_one(_settings(), store, coder=ThinksToItsLimit())
        assert done.status == verifier.UNSURE and verifier.pause_state(store)["in_a_row"] == n
    assert verifier.paused(store)
    assert store.get_invoice(iid)["meta"]["capture"].get("verifier_hold") is None  # unsure: it went to a person


def test_a_pause_after_replies_that_thought_to_their_limit_does_not_say_it_ran_out_of_time(store, touchless,  # noqa: F811
                                                                                          monkeypatch):  # fmt: skip
    """It answered in time, but spent its reply thinking: the notice says so, and that more minutes won't help
    (B-3684)."""
    iid = _held_for_the_reviewer(store, monkeypatch)
    for _ in range(verifier.PAUSE_AFTER):
        store.queue_verification(iid, "asked by Mia")
        verifier.verify_one(_settings(), store, coder=ThinksToItsLimit())
    said = verifier.pause_notice(verifier.paused(store))
    assert said.startswith("The AI reviewer is paused:") and "Try again" in said
    assert "within its" not in said and "too slow" not in said and "more minutes" not in said
    assert "thinking until its reply ran out of room" in said and "switch its thinking off" in said
    # a time-out among them: both are said, and both ways out
    store.queue_verification(iid, "asked by Mia")
    verifier.verify_one(_settings(), store, coder=DownCoder("timeout"))
    mixed = verifier.pause_notice(verifier.paused(store))
    assert "within its 5 minutes" in mixed and "thinking until its reply ran out of room" in mixed
    assert "switch its thinking off or give it more minutes" in mixed


def test_lm_studio_stopped_does_not_pause_it(store, touchless, monkeypatch):  # noqa: F811
    iid = _held_for_the_reviewer(store, monkeypatch)
    for _ in range(verifier.MAX_TRIES):
        verifier.verify_one(_settings(), store, coder=DownCoder("stopped"))
    assert store.verification(iid)["status"] == "failed"  # as before: its line says LM Studio isn't running
    assert verifier.pause_state(store) == {}


def test_a_time_out_whose_calls_moved_to_the_backup_server_is_not_counted(store, touchless, monkeypatch):  # noqa: F811
    _held_for_the_reviewer(store, monkeypatch)
    breaker = SimpleNamespace(left_since=lambda: time.time() + 60)  # the calls left the primary meanwhile (D-180)
    monkeypatch.setattr(local_llm, "chat_failover", lambda llm: breaker)
    done = verifier.verify_one(_settings(), store, coder=DownCoder("timeout"))
    assert done.status == "postponed" and done.again
    assert verifier.pause_state(store) == {}


def test_while_paused_a_touchless_invoice_is_held_and_never_approved(store, touchless, monkeypatch):  # noqa: F811
    """The reviewer giving up never lets an invoice through: one touchless processing passes is held as with the
    reviewer on and not yet agreed, and stays held."""
    _paused(store, monkeypatch)
    assert verifier.prepare(store, {"auto": True}) == verifier.Plan(queue=True, hold=True)
    iid = InvoicePipeline(_settings(), store.reference_data(), store=store).process(PDF).invoice_id
    outcome = _read_by_the_page_reader(store, monkeypatch)
    assert outcome.invoice_id == iid and not outcome.auto_approved
    from tests.ai.test_azure_check import _code_the_lines, _touchless_vendor

    _touchless_vendor(store, _code_the_lines(store, iid))
    assert verifier.verify_one(_settings(), store, coder=FakeCoder(_answer())) is None
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW and inv["meta"]["capture"].get("verifier_hold")
    assert store.verification(iid)["status"] == "waiting"


def test_try_again_on_settings_reading_puts_back_what_got_no_answer(store, touchless, monkeypatch):  # noqa: F811
    a, b = _paused(store, monkeypatch)
    # B ended failed for another reason; C failed for want of an answer, but is no longer in review.
    store.next_verification(after_page_reader=False)
    assert store.finish_verification(b, "failed", error="the invoice or its file is gone")
    c = _queued(store, SAMPLES / "laurentides_QC_TPS_TVQ_SIL-4471.pdf")
    store.next_verification(after_page_reader=False)
    assert store.finish_verification(c, "failed", error="no answer", tries=verifier.MAX_TRIES)
    store.approve_invoice(c, store.get_invoice(c)["ai_output"], "Mia")
    assert store.get_invoice(c)["status"] == APPROVED
    page = follow(client := client_for(store), post(client, "/settings/reading/reviewer", {"resume": "1"}))
    assert "The AI reviewer goes on" in page
    assert verifier.pause_state(store) == {}
    assert store.verification(a)["status"] == "waiting" and store.verification(a)["tries"] == 0
    assert store.verification(b)["status"] == "failed" and store.verification(c)["status"] == "failed"
    assert verifier.load_settings(store) == verifier.ReviewerSettings()  # Try again saved nothing


def test_saving_the_reviewers_form_lets_it_go_on(store, touchless, monkeypatch):  # noqa: F811
    a, _b = _paused(store, monkeypatch)
    client = client_for(store)
    follow(client, post(client, "/settings/reading/reviewer", {"on": "1", "rounds": "3", "minutes": "10"}))
    assert verifier.pause_state(store) == {} and store.verification(a)["status"] == "waiting"
    assert verifier.verify_one(_settings(), store, coder=FakeCoder(_answer())).status == verifier.AGREED


def test_another_chat_model_lets_it_go_on(store, touchless, monkeypatch):  # noqa: F811
    _paused(store, monkeypatch)
    same = FakeCoder(_answer())
    assert verifier.verify_one(_settings(), store, coder=same) is None and same.calls == []
    other = FakeCoder(_answer())
    other._prepare_local = lambda: "qwen3.5-9b"
    assert verifier.verify_one(_settings(), store, coder=other).status == verifier.AGREED
    assert verifier.pause_state(store) == {}


def test_a_person_asking_for_one_invoice_is_reviewed_while_paused_and_lifts_the_pause(store, touchless, monkeypatch):  # noqa: F811
    _a, b = _paused(store, monkeypatch)
    c = _queued(store, SAMPLES / "laurentides_QC_TPS_TVQ_SIL-4471.pdf")
    assert post(client_for(store), f"/review/{b}/review-again").status_code == 200
    done = verifier.verify_one(_settings(), store, coder=FakeCoder(_answer()))
    assert done.invoice_id == b and done.status == verifier.AGREED
    assert verifier.pause_state(store) == {}
    assert store.verification(c)["status"] == "waiting"  # reviewed next, the pause lifted


def test_a_person_asking_while_paused_and_no_answer_keeps_it_paused(store, touchless, monkeypatch):  # noqa: F811
    _a, b = _paused(store, monkeypatch)
    store.queue_verification(b, "asked by Mia")
    assert verifier.verify_one(_settings(), store, coder=DownCoder("timeout")).invoice_id == b
    assert verifier.paused(store)["in_a_row"] == verifier.PAUSE_AFTER + 1


def test_the_pause_is_kept_apart_from_the_reviewers_settings(store, touchless, monkeypatch):  # noqa: F811
    """A save by a build that knows nothing of the pause (it writes the "verifier" setting whole) leaves it; the
    setting itself holds nothing of it."""
    _paused(store, monkeypatch)
    store.set_setting(verifier.SETTING, json.dumps({"on": True, "rounds": 3, "minutes": 5.0, "scope": "all"}))
    assert verifier.paused(store)
    assert "in_a_row" not in store.get_setting(verifier.SETTING)


def test_the_pause_is_said_where_a_person_looks(store, touchless, monkeypatch):  # noqa: F811
    from ap_coder.ai import reading
    from ap_coder.ops import doctor
    from ap_coder.web.invoice_reading import reviewer_state

    _a, b = _paused(store, monkeypatch)
    said = verifier.pause_notice(verifier.paused(store))
    assert said.startswith("The AI reviewer is paused: the chat model gave no answer within its 5 minutes")
    assert "Invoices wait for a person meanwhile; none is approved without one." in said and "Try again" in said
    page = client_for(store).get("/settings/reading").text
    assert "The AI reviewer is paused" in page and 'name="resume" value="1"' in page
    out = reading.ReadingStatus(page_reader_ready=True, gl_model="gemma-4-12b", lm_studio=True)
    line = reading._reviewer(store, out)
    assert line.state == reading.WARN and line.detail.startswith(said)
    assert reading._banner(out) == said  # on Add invoices and the review queue
    out.page_reader_ready, out.self_test = False, "failed"
    assert "OvisOCR2 failed its self-test" in reading._banner(out)  # the page reader's own line comes first
    waiting = " ".join(text for _icon, text in reviewer_state(store, store.get_invoice(b))["lines"])
    assert "The AI reviewer is paused" in waiting and "Settings → Reading" in waiting
    rows = {c.area: c for c in doctor.store_checks(store, server=False)}
    assert rows["AI reviewer"].status == doctor.WARN and rows["AI reviewer"].detail == said


def test_nothing_is_said_while_it_is_not_paused(store, touchless, monkeypatch):  # noqa: F811
    from ap_coder.ai import reading
    from ap_coder.ops import doctor

    out = reading.ReadingStatus(page_reader_ready=True, gl_model="gemma-4-12b", lm_studio=True)
    assert reading._reviewer(store, out).state == reading.OK and reading._banner(out) == ""
    assert "AI reviewer" not in {c.area for c in doctor.store_checks(store, server=False)}
    assert "paused" not in client_for(store).get("/settings/reading").text
