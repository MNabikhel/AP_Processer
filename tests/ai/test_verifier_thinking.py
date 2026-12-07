"""D-414: the AI reviewer asked to answer at once, without thinking first (Settings → Reading → For IT), for a
computer with a small graphics card: asked as every other chat call to the same model is, and a review done that way
never lets an invoice go without a person (D-20 kept whole)."""

from __future__ import annotations

import json

from ap_coder.ai import corrections, verifier
from ap_coder.capture.workflow import still_untouched
from ap_coder.core.store import REVIEW
from tests.ai.test_local_llm import REAL_FETCH, FakeLMStudio, chat_reply, local_settings
from tests.ai.test_uniform_reading import _settings, store, touchless  # noqa: F401 - fixtures
from tests.ai.test_verifier import SHOWN, DownCoder, FakeCoder, _answer, _held_for_the_reviewer
from tests.webclient import client_for, follow, post


def _bodies(monkeypatch, reference, thinking):
    """What LM Studio is sent by the review and by the corrections, ``thinking`` or not."""
    from ap_coder.ai import local_llm
    from ap_coder.ai.imaging import PageImage
    from ap_coder.ai.inference import InvoiceCoder

    monkeypatch.setattr(local_llm, "_fetch_json", REAL_FETCH)
    fixes = {"corrections": [], "problem": "nothing to correct", "confident": True}

    def answer(body):
        wanted = "corrections" in json.dumps(body.get("response_format") or body["messages"][0]["content"])
        return chat_reply(json.dumps(fixes if wanted else _answer()), model="gemma-4-12b")

    server = FakeLMStudio(["gemma-4-12b"], [{"id": "gemma-4-12b", "type": "vlm", "state": "loaded"}], answer)
    try:
        coder = InvoiceCoder(local_settings(server.base_url), reference, provider="local")
        image = PageImage(1, "image/png", b"\x89PNG\r\n\x1a\n" + b"0" * 20)
        found = verifier.review(verifier.ask_model(coder, [image], thinking=thinking), SHOWN)
        assert found.status == verifier.AGREED
        corrections.ask_model(coder, [image], lambda: 300.0, thinking=thinking)("what is wrong?")
    finally:
        server.close()
    return server.chats[-2], server.chats[-1], coder


def test_without_thinking_the_reviewer_and_its_corrections_are_asked_as_every_other_chat_call(monkeypatch, reference):
    review, fixes, coder = _bodies(monkeypatch, reference, thinking=False)
    plain = coder._local_kwargs("gemma-4-12b", "json_schema", {}, thinking=False)  # (a coding call's)
    for body in (review, fixes):
        assert body["reasoning_effort"] == plain["extra_body"]["reasoning_effort"] == "none"
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert body["max_tokens"] == plain["max_tokens"] == coder.settings.llm.max_output_tokens
        system = body["messages"][0]["content"]
        assert "Think it through" not in system and "step by step" not in system
    assert review["messages"][0]["content"] == verifier.SYSTEM.replace(verifier.THINK, "")
    assert fixes["messages"][0]["content"] == corrections.SYSTEM.replace(verifier.THINK, "")


def test_with_thinking_on_the_request_is_the_same_as_before(monkeypatch, reference):
    review, fixes, _coder = _bodies(monkeypatch, reference, thinking=True)
    for body in (review, fixes):
        assert body["reasoning_effort"] == "high" and body["chat_template_kwargs"] == {"enable_thinking": True}
        assert "Think it through step by step before you answer." in body["messages"][0]["content"]
    assert review["messages"][0]["content"] == verifier.SYSTEM


def test_thinking_is_on_by_default_and_an_older_setting_reads_as_on(store):  # noqa: F811
    assert verifier.load_settings(store).thinking is True  # nothing saved
    store.set_setting(verifier.SETTING, json.dumps({"on": True, "rounds": 3, "minutes": 5}))  # an older build's save
    assert verifier.load_settings(store).thinking is True
    verifier.save_settings(store, on=True, rounds=3, minutes=5, thinking=False)
    assert verifier.load_settings(store).thinking is False
    verifier.save_settings(store, on=True, rounds=2, minutes=5)  # a save that doesn't say keeps it
    assert verifier.load_settings(store).thinking is False and verifier.load_settings(store).rounds == 2
    store.set_setting(verifier.SETTING, json.dumps({"on": True, "thinking": "no"}))  # never off by a stray value
    assert verifier.load_settings(store).thinking is True


def test_the_choice_is_in_for_it_and_saved_from_the_form(store):  # noqa: F811
    client = client_for(store)
    page = " ".join(client.get("/settings/reading").text.split())
    assert 'name="thinking"' in page and "Thinks first" in page and "Answers at once" in page
    assert "never lets an invoice through" in page
    follow(client, post(client, "/settings/reading/reviewer", {"on": "1", "rounds": "3", "minutes": "5",
                                                               "thinking": "off"}))  # fmt: skip
    assert verifier.load_settings(store).thinking is False
    follow(client, post(client, "/settings/reading/reviewer", {"on": "1", "rounds": "3", "minutes": "5"}))
    assert verifier.load_settings(store).thinking is False  # a form without the choice keeps it


def test_the_for_it_fold_says_it_thinks_first_only_while_it_does(store):  # noqa: F811
    """Set to answer at once, the fold no longer says it thinks first (B-3685)."""
    client = client_for(store)
    assert "It thinks first, and is asked again" in " ".join(client.get("/settings/reading").text.split())
    verifier.save_settings(store, on=True, rounds=3, minutes=5, thinking=False)
    page = " ".join(client.get("/settings/reading").text.split())
    assert "It thinks first" not in page and "is asked again about anything it disputed" in page


def test_a_review_without_thinking_never_lets_a_held_invoice_through(store, touchless, monkeypatch):  # noqa: F811
    """A supplier that has earned going through alone, its invoice held for the reviewer: the reviewer answering at
    once agrees, which is recorded and shown, but a person approves the invoice; nothing says it still waits for the
    reviewer, and no other check agreeing later approves it either."""
    from ap_coder.web.invoice_reading import reviewer_state

    iid = _held_for_the_reviewer(store, monkeypatch, coded=True)  # (thinking on, it would be approved: B-1526's test)
    verifier.save_settings(store, on=True, rounds=3, minutes=5, thinking=False)
    coder = FakeCoder(_answer())
    done = verifier.verify_one(_settings(), store, coder=coder)
    assert done.status == verifier.AGREED and not done.approved and coder.calls == [False]
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW and not inv["meta"]["capture"].get("verifier_hold")
    assert inv["meta"]["verifier"]["status"] == verifier.AGREED
    assert verifier.NO_THINKING_CODE in {i["code"] for i in inv["validation"]["issues"]}
    assert not still_untouched(store, iid, inv["ai_output"])  # an Azure check agreeing after approves nothing
    said = " ".join(text for _icon, text in reviewer_state(store, inv)["lines"])
    assert "agrees" in said and "a person approves" in said and "waiting" not in said
    assert store.verification(iid)["result"]["thinking"] is False


def test_each_gate_alone_keeps_a_review_answered_at_once_from_approving(store, touchless, monkeypatch):  # noqa: F811
    """Two gates keep an invoice the reviewer agreed with, answering at once, for a person: the approval's own
    condition on its thinking, and the VERIFIER_NO_THINKING finding folded in, which ``still_touchless`` reads. Each
    holds alone: with the finding's gate opened (a stand-in that would approve), the condition holds; with the
    condition opened, ``still_touchless`` refuses the invoice for the finding, and would take it without it (B-3694)."""
    from ap_coder.capture import workflow
    from ap_coder.capture.types import CaptureResult

    iid = _held_for_the_reviewer(store, monkeypatch, coded=True)  # (thinking on, it would be approved: B-1526's test)
    verifier.save_settings(store, on=True, rounds=3, minutes=5, thinking=False)
    real, asked = workflow.still_touchless, []
    monkeypatch.setattr(workflow, "still_touchless", lambda *a, **kw: asked.append(a) or a[2])  # (would approve)
    done = verifier.verify_one(_settings(), store, coder=FakeCoder(_answer()))
    assert done.status == verifier.AGREED and not done.approved and asked == []
    inv = store.get_invoice(iid)
    assert inv["status"] == REVIEW
    capture = CaptureResult.from_dict(store.get_capture(iid))
    assert real(store, capture, inv["ai_output"], invoice_id=iid) is None  # the finding alone holds it
    store.update_after_check(iid, None, None, (verifier.NO_THINKING_CODE,))  # (the finding taken away)
    assert real(store, capture, inv["ai_output"], invoice_id=iid) == inv["ai_output"]  # nothing else holds it


def test_a_review_done_one_way_does_not_stand_for_the_other(store, touchless, monkeypatch):  # noqa: F811
    """B-1491's shortcut: a proposal read again unchanged keeps its review by the same model; one done without
    thinking does not stand once thinking is on again (nor the other way)."""
    iid = _held_for_the_reviewer(store, monkeypatch)
    verifier.save_settings(store, on=True, rounds=3, minutes=5, thinking=False)
    assert verifier.verify_one(_settings(), store, coder=FakeCoder(_answer())).status == verifier.AGREED
    # an older build (after a rollback) compares the proposal alone: the review done at once never stands there either
    assert store.verification(iid)["result"]["proposal"] != verifier.digest(store.get_invoice(iid)["ai_output"])
    verifier.queue(store, iid, verifier.Plan(queue=True))
    verifier.save_settings(store, on=True, rounds=3, minutes=5, thinking=True)
    again = FakeCoder(_answer())
    assert verifier.verify_one(_settings(), store, coder=again).status == verifier.AGREED and again.calls == [True]
    verifier.queue(store, iid, verifier.Plan(queue=True))
    kept = FakeCoder()  # asked anything, it fails: the review stands
    assert verifier.verify_one(_settings(), store, coder=kept).status == verifier.AGREED and kept.calls == []


def test_the_pause_says_to_switch_thinking_off_only_while_it_is_on(store, touchless, monkeypatch):  # noqa: F811
    _held_for_the_reviewer(store, monkeypatch)
    for _ in range(verifier.MAX_TRIES):
        verifier.verify_one(_settings(), store, coder=DownCoder("timeout"))
    said = verifier.pause_notice(verifier.paused(store))
    assert "with thinking on" in said and "switch its thinking off or give it more minutes" in said
    off = verifier.pause_notice({**verifier.paused(store), "thinking": False})
    assert "thinking" not in off and "give it more minutes" in off
