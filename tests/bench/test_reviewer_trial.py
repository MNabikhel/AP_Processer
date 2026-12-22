"""The trial of the AI reviewer's instructions (``python -m ap_coder.bench reviewer-trial``, D-434): a fixed set of
made-up invoices, most with one planted error, reviewed once per variant of the instructions, each variant applied in
this process only and the shipped instructions put back after it, even when the run stops half way."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ap_coder.ai import local_llm, verifier
from ap_coder.bench import reviewer_trial as trial
from tests.ai.test_local_llm import REAL_FETCH  # taken before conftest refuses every model server

SHIPPED = verifier.SYSTEM


@pytest.fixture(scope="module")
def cases(tmp_path_factory):
    return trial.make_set(tmp_path_factory.mktemp("trial"), seed=1, per_kind=1, clean=2)


class Scripted:
    """The chat model, scripted from the set's truth: it disputes each invoice's planted field (writing what the page
    shows) or line. Under instructions without the arithmetic paragraph it misses the errors printed on the page;
    under instructions without the THINK sentence it disputes the first clean invoice's date (``alarm``). ``stop``:
    under instructions without the arithmetic paragraph, its second call is interrupted (Ctrl+C). ``unsure_first``:
    not confident of its first look at an invoice, confident from the second. ``silent(system, truth, call)``: no
    answer in time (``ChatTimeout``) to the first question of a review's try ``call`` (from 1) when it says so."""

    def __init__(self, cases, *, alarm=True, stop=False, unsure_first=False, silent=None):
        self.truth = {c.truth["entered"]["invoice_number"]: c.truth for c in cases}
        self.alarm, self.stop, self.unsure_first, self.silent = alarm, stop, unsure_first, silent
        self.tried: dict[str, int] = {}
        self.alarmed: set[str] = set()
        self.current: dict = {}
        self.systems: list[str] = []
        self.settings = SimpleNamespace(llm=SimpleNamespace(max_output_tokens=4096))
        self.profile = SimpleNamespace(supports_vision=True)

    def _prepare_local(self):
        return "scripted"

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        system, text = messages[0]["content"], messages[1]["content"][0]["text"]
        self.systems.append(system)
        no_recheck = trial.RECHECK not in system
        if self.stop and no_recheck and sum(trial.RECHECK not in s for s in self.systems) == 2:
            raise KeyboardInterrupt
        asked = json.loads(text.split("What was entered, to check:\n", 1)[1].split("\nFor reference", 1)[0])
        number = asked["fields"].get("invoice_number")
        if number is not None:  # round 1 asks every field: which invoice this is
            self.current = self.truth[number]
        first = "You checked this invoice before" not in text
        if self.silent and first:
            key = f"{system}|{number}"
            self.tried[key] = self.tried.get(key, 0) + 1
            if self.silent(system, self.current, self.tried[key]):
                from ap_coder.ai.inference import ChatTimeout

                raise ChatTimeout("no answer in its minutes")
        planted, disputed, lines = self.current.get("planted"), {}, {}
        if planted and not (planted["printed"] and no_recheck):
            for f in planted["fields"][:1]:
                disputed[f] = (self.current["on_page"].get(f), "planted")
            if planted["line"]:
                lines[planted["line"]] = "planted"
        number = self.current["entered"]["invoice_number"]
        if self.alarm and not planted and verifier.THINK not in system and (number in self.alarmed or
                                                                              not self.alarmed):  # fmt: skip
            self.alarmed.add(number)
            disputed["invoice_date"] = ("2020-01-01", "the date reads otherwise")
        enum = schema["properties"]["fields"]["items"]["properties"]["field"]["enum"]
        data = {"fields": [{"field": f, "agree": f not in disputed, "on_page": disputed.get(f, (None,))[0],
                            "reason": disputed.get(f, (None, ""))[1]} for f in enum],
                "lines": [{"line_number": li["line_number"], "agree": li["line_number"] not in lines,
                           "reason": lines.get(li["line_number"], "")} for li in asked["lines"]],
                "confident": not (self.unsure_first and first), "summary": "scripted"}  # fmt: skip
        message = SimpleNamespace(content=json.dumps(data), reasoning_content="", model_extra={})
        usage = SimpleNamespace(prompt_tokens=len(system + text) // 4, completion_tokens=40)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage)


def test_the_set_is_the_same_for_a_seed_and_each_kind_is_planted(tmp_path, cases):
    again = trial.make_set(tmp_path / "again", seed=1, per_kind=1, clean=2)
    assert [c.truth for c in again] == [c.truth for c in cases]
    assert [c.path.read_bytes() for c in again] == [c.path.read_bytes() for c in cases]
    other = trial.make_set(tmp_path / "other", seed=2, per_kind=1, clean=2)
    assert [c.truth["entered"] for c in other] != [c.truth["entered"] for c in cases]
    kinds = [c.truth["planted"]["kind"] for c in cases if c.truth.get("planted")]
    assert sorted(kinds) == sorted(k.name for k in trial.KINDS) and len(cases) == len(kinds) + 2
    for case in cases:
        entered, on_page, planted = case.truth["entered"], case.truth["on_page"], case.truth.get("planted")
        shown = verifier.proposal(entered, None, trial.gl_names())
        assert shown["math"], case.id  # the app's own math rows are in every prompt
        wrong = [r for r in shown["math"] if r.startswith("WRONG")]
        if planted is None:  # clean: entered as printed, and it all adds up
            assert {f: verifier.entered(entered, f) for f in on_page} == on_page and not wrong, case.id
        elif planted["printed"]:  # the invoice itself is wrong, entered as printed
            assert {f: verifier.entered(entered, f) for f in on_page} == on_page, case.id
        else:  # entered unlike the page
            assert {f: verifier.entered(entered, f) for f in on_page} != on_page or planted["line"], case.id
    by_kind = {c.truth["planted"]["kind"]: c.truth for c in cases if c.truth.get("planted")}
    assert any(r.startswith("WRONG") for r in verifier.proposal(by_kind["total"]["entered"], None)["math"])
    line = by_kind["line_math"]["entered"]["line_items"][by_kind["line_math"]["planted"]["line"] - 1]
    assert abs(line["quantity"] * line["unit_price"] - line["amount"]) > 0.01
    assert by_kind["vendor"]["entered"]["vendor_name"] != by_kind["vendor"]["on_page"]["vendor_name"]


def test_a_planted_error_is_caught_only_when_the_review_names_its_field_line_or_reason():
    def found(fields=None, lines=None):
        return verifier.Review(verifier.DISAGREES, fields or {}, lines or {}, 2, 1.0)

    number = {"kind": "number", "printed": False, "fields": ["invoice_number"], "line": None, "words": ""}
    assert not trial.caught(number, found({"invoice_date": {"on_page": "", "reason": "the date reads 2026-01-01"}}))
    assert trial.caught(number, found({"invoice_number": {"on_page": "52-38236", "reason": "reads otherwise"}}))
    assert not trial.caught(number, verifier.Review(verifier.AGREED, {}, {}, 1, 1.0))
    line = {"kind": "gl_account", "printed": False, "fields": [], "line": 3, "words": ""}
    assert not trial.caught(line, found(lines={2: "the account does not fit"}))
    assert trial.caught(line, found(lines={3: "toner is not a meal"}))
    total = {"kind": "total", "printed": True, "fields": ["grand_total"], "line": None,
             "words": trial.KIND["total"].words}  # fmt: skip
    assert trial.caught(total, found(lines={2: "the lines do not add up to the total"}))
    assert not trial.caught(total, found({"due_date": {"on_page": "", "reason": "no due date on the page"}}))


def planted(kind, line=None):
    k = trial.KIND[kind]
    return {"kind": kind, "printed": k.printed, "fields": list(k.fields), "line": line, "words": k.words}


def disputed(fields=None, lines=None):
    return verifier.Review(verifier.DISAGREES, {f: {"on_page": "", "reason": r} for f, r in (fields or {}).items()},
                           lines or {}, 2, 1.0)  # fmt: skip


def test_a_reason_names_a_printed_error_only_on_the_totals_or_a_line_never_on_another_field():
    """A dispute of something else is not a catch because its reason happens to hold a word of the error's."""
    assert not trial.caught(
        planted("tax_rate"), disputed({"gst_hst_registration_number": "the GST/HST number reads otherwise"})
    )
    assert not trial.caught(planted("tax_rate"), disputed(lines={2: "HST-taxable toner coded to airfare"}))
    assert not trial.caught(planted("place_of_supply"), disputed(lines={4: "Shipping & Handling should go to freight"}))
    assert not trial.caught(
        planted("place_of_supply"), disputed({"vendor_name": "this is the company the goods are shipped to"})
    )
    assert not trial.caught(planted("line_math", 3), disputed(lines={1: "the quantity reads 2"}))
    assert not trial.caught(planted("total"), disputed({"due_date": "the sum is due in 30 days"}))
    assert not trial.caught(planted("total"), disputed({"due_date": "the lines do not add up to the total"}))
    # named where it belongs: on a total, or (an error not on one line) on a line
    assert trial.caught(planted("tax_rate"), disputed(lines={2: "HST charged at 15%, not its 13% rate"}))
    assert trial.caught(planted("place_of_supply"), disputed(lines={1: "HST charged, but delivered to Alberta"}))
    assert trial.caught(
        planted("line_math", 3), disputed({"subtotal": "line 3: its quantity times its price is 295.56"})
    )
    assert trial.caught(planted("line_math", 3), disputed(lines={3: "amount"}))


def test_a_lines_reason_names_a_tax_error_only_with_a_tax_and_plain_wordings_of_each_error_count():
    """An error not on one line is named in a line's reason only when that reason is about it: for a tax error, it
    names a tax; a dispute of the grand total, which a misread or a reviewer that disputes every total makes too, is
    a tax error's catch only when its reason names the error."""
    assert not trial.caught(planted("tax_rate"), disputed(lines={2: "unit rate 45.00/hr coded to meals"}))
    assert not trial.caught(planted("tax_rate"), disputed(lines={2: "line is 10% discount, wrong account"}))
    assert not trial.caught(planted("place_of_supply"), disputed(lines={2: "the product ships to the warehouse"}))
    assert not trial.caught(planted("place_of_supply"), disputed(lines={2: "delivery to site coded to airfare"}))
    for kind in ("tax_rate", "place_of_supply"):
        assert not trial.caught(planted(kind), disputed({"grand_total": "the total reads 1,105.00 on the page"}))
        assert trial.caught(planted(kind), disputed({"tax_total": "reads otherwise"}))
    assert trial.caught(planted("tax_rate"), disputed({"grand_total": "with HST at 13% the total is 1,130.00"}))
    assert trial.caught(planted("place_of_supply"), disputed(lines={1: "HST should not apply; shipping to Alberta"}))
    assert trial.caught(planted("place_of_supply"), disputed(lines={1: "the customer is in Alberta: only GST applies"}))
    assert trial.caught(planted("place_of_supply"), disputed(lines={1: "Delivered in Alberta: HST does not apply"}))
    assert trial.caught(planted("place_of_supply"), disputed({"subtotal": "tax is Ontario's, the goods go to Alberta"}))
    assert trial.caught(planted("line_math", 3), disputed({"subtotal": "line 3: 2 x 10.00 is 20.00, not 30.00"}))
    assert trial.caught(planted("line_math", 3), disputed({"subtotal": "line 3 should be 20.00 (2 @ 10.00)"}))
    assert not trial.caught(planted("line_math", 3), disputed({"subtotal": "LED panel 2x4 ft is on another page"}))
    assert trial.caught(planted("tax_rate"), disputed(lines={1: "HST of 13 percent is 26.00, not 31.20"}))
    assert trial.caught(planted("total"), disputed(lines={1: "the lines sum to 950.00: the total is wrong"}))


def test_the_yes_no_lines_and_a_false_alarm_for_a_scripted_reviewer(cases):
    report = trial.run_variants(cases, Scripted(cases))
    s = report["summary"]
    assert verifier.SYSTEM is SHIPPED  # the shipped instructions are back after the run
    planted = len(trial.KINDS)
    printed = sum(k.printed for k in trial.KINDS)
    entered_fields = sum(not k.printed and bool(k.fields) for k in trial.KINDS)
    shipped = s["as shipped"]
    assert (shipped["caught"], shipped["missed"], shipped["false_alarms"]) == (planted, 0, 0)
    assert (shipped["corrections_right"], shipped["corrections_wrong"]) == (entered_fields, 0)
    assert shipped["prompt_tokens"] > 0 and shipped["completion_tokens"] > 0 and shipped["cut_off"] == 0
    assert s["no re-check"]["caught"] == planted - printed and s["no re-check"]["false_alarms"] == 0
    assert s["no think sentence"]["caught"] == planted and s["no think sentence"]["false_alarms"] == 1
    assert s["no think sentence"]["corrections_wrong"] == 1
    assert s["one round"]["caught"] == planted and s["one round"]["calls"] < shipped["calls"]
    assert trial.verdicts(s) == {"no think sentence": False, "no re-check": False, "one round": True}
    full = {"model": "scripted", "stand_in": False, "seed": 1, **trial.FULL}  # (as a whole run's report says)
    shown = trial.markdown({**report, "config": full})
    # the line says every condition of its yes, and the table shows each, so a no never contradicts its table
    said = ("caught as many planted errors, as many of those printed on the page, and raised no more false alarms "
            "than the shipped instructions")  # fmt: skip
    assert trial.SAID == said and "| Printed caught |" in shown
    assert f"| as shipped | {planted} of {planted} | 0 | {printed} of {printed} |" in shown
    assert f"| no re-check | {planted - printed} of {planted} | {printed} | 0 of {printed} |" in shown
    assert f"- no think sentence: {said}: no" in shown and f"- one round: {said}: yes" in shown
    assert f"- no re-check: {said}: no" in shown and f"- as shipped: {said}" not in shown
    assert {r["summary"] for r in report["cases"]["as shipped"]} == {"scripted"}  # what it said, kept


def test_each_variant_is_sent_and_the_shipped_instructions_are_back_after_an_interruption(cases):
    coder = Scripted(cases, stop=True)
    with pytest.raises(KeyboardInterrupt):
        trial.run_variants(cases, coder)
    assert verifier.SYSTEM is SHIPPED
    sent = set(coder.systems)
    assert SHIPPED in sent  # as shipped: the instructions the app sends, to the byte
    assert SHIPPED.replace(verifier.THINK, "") in sent and trial.without_recheck(SHIPPED) in sent
    assert trial.RECHECK in SHIPPED and trial.RECHECK not in trial.without_recheck(SHIPPED)


def test_a_variant_that_cannot_be_made_is_left_out(monkeypatch):
    monkeypatch.setattr(verifier, "SYSTEM", SHIPPED.replace(verifier.THINK, ""))
    made, left_out = trial.available()
    assert [v.name for v in made] == ["as shipped", "no re-check", "one round"]
    assert list(left_out) == ["no think sentence"] and "THINK" in left_out["no think sentence"]


def test_a_quick_run_against_the_stand_in_writes_its_report(tmp_path, monkeypatch):
    from ap_coder.ai import page_reader
    from ap_coder.bench.__main__ import main

    monkeypatch.setattr(local_llm, "_fetch_json", REAL_FETCH)  # conftest refuses every model server
    local_llm.forget_status()
    page_reader.forget_status()
    import io
    import sys

    # a window whose code page has no curly quotes ends no run in an error after its report is written
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict"))
    assert main(["reviewer-trial", "--quick", "--stand-in", "--out", str(tmp_path)]) == 0
    assert verifier.SYSTEM is SHIPPED
    tmp_path /= "seed-1-quick-stand-in"  # (each run in a folder of its own, named for it)
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["config"]["stand_in"] and report["config"]["invoices"] == len(trial.KINDS) + 2
    assert list(report["summary"]) == [v.name for v in trial.VARIANTS]
    for row in report["summary"].values():
        assert row["planted"] == len(trial.KINDS) and row["clean"] == 2 and row["calls"] >= row["invoices"]
    shown = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "**This run used the stand-in model server. Its numbers only prove the kit works" in shown
    assert shown.count("raised no more false alarms than the shipped instructions: ") == 0  # no yes or no
    assert "- No yes or no from this run: the stand-in model" in shown
    assert set(report["verdicts"].values()) == {None} and report["no_verdict"].startswith("the stand-in model")


def test_the_commands_help_is_printed(capsys):
    import argparse

    parser = argparse.ArgumentParser(prog="bench")
    trial.add_parser(parser.add_subparsers(dest="command"))
    with pytest.raises(SystemExit) as done:
        parser.parse_args(["reviewer-trial", "--help"])
    assert done.value.code == 0 and "--stand-in" in capsys.readouterr().out


def test_every_question_of_the_whole_set_has_the_apps_math_rows_and_each_item_its_own_account(tmp_path):
    """Manitoba's RST is entered as the app stores it (PST), so its invoices' questions carry the math rows too; an item
    whose printed description is cut keeps its catalog account (not the first line's fallback: a second error)."""
    from ap_coder.bench.coding import ITEM_GL

    for seed in (1, 2, 3):
        for case in trial.make_set(tmp_path / str(seed), seed=seed):
            entered = case.truth["entered"]
            assert verifier.proposal(entered, None, trial.gl_names()).get("math"), case.id
            if case.truth.get("planted", {}).get("kind") == "gl_account":  # on what was bought, not a discount
                assert case.truth["line_items"][case.truth["planted"]["line"] - 1]["kind"] == "item", case.id
            for printed, line in zip(case.truth["line_items"], entered["line_items"], strict=True):
                head = printed["description"].split(" - ")[0].strip()
                items = [gl for item, gl in ITEM_GL.items() if item.split(" - ")[0] == head]
                if (
                    printed.get("kind") == "item"
                    and items
                    and not (
                        case.truth.get("planted", {}).get("kind") == "gl_account"
                        and case.truth["planted"]["line"] == line["line_number"]
                    )
                ):
                    assert line["predicted_gl_code"] in items, (case.id, printed["description"])


def test_a_clean_invoice_the_reviewer_was_not_sure_of_is_held_for_a_person_and_counts_as_a_false_alarm(cases):
    """In the app a review that ends unsure holds the invoice for a person, as a disagreement does: one round, never
    sure on a first look, gets no yes for sending every clean invoice to a person."""
    report = trial.run_variants(cases, Scripted(cases, alarm=False, unsure_first=True),
                                [trial.VARIANTS[0], trial.VARIANTS[3]])  # fmt: skip
    s, planted, clean = report["summary"], len(trial.KINDS), 2
    shipped, one = s["as shipped"], s["one round"]
    assert (shipped["false_alarms"], shipped["held"], shipped["unsure"]) == (0, planted, 0)
    assert {r["status"] for r in report["cases"]["one round"]} == {verifier.UNSURE}
    assert (one["false_alarms"], one["held"], one["unsure"], one["caught"]) == (
        clean,
        planted,
        planted + clean,
        planted,
    )
    assert trial.verdicts(s) == {"one round": False}


def test_a_review_with_no_answer_is_tried_again_a_minute_apart_and_then_counts_against_its_variant(cases):
    import time

    from ap_coder.ai import page_worker

    waits: list[float] = []

    def wait(seconds):  # (a second here for the minute: not counted in the review's seconds)
        waits.append(seconds)
        time.sleep(1.0)

    def silent(system, truth, call):  # no think sentence: the clean invoices never answered; the first planted once
        return verifier.THINK not in system and (not truth.get("planted") or (truth["planted"]["kind"] == "total"
                                                                              and call == 1))  # fmt: skip

    report = trial.run_variants(cases, Scripted(cases, alarm=False, silent=silent), list(trial.VARIANTS[:2]),
                                wait=wait)  # fmt: skip
    rows = {r["kind"]: r for r in report["cases"]["no think sentence"]}
    assert rows["total"]["tries"] == 2 and not rows["total"]["error"] and rows["total"]["caught"]
    assert rows["total"]["seconds"] < 0.5  # the time between tries is not the review's
    clean = [r for r in report["cases"]["no think sentence"] if r["kind"] == "clean"]
    assert all(r["tries"] == verifier.MAX_TRIES and r["error"] and r["false_alarm"] for r in clean)
    assert waits == [page_worker.OFF_SECONDS] * (1 + (verifier.MAX_TRIES - 1) * len(clean))
    s = report["summary"]["no think sentence"]
    assert (s["no_review"], s["false_alarms"], s["caught"]) == (len(clean), len(clean), len(trial.KINDS))
    assert trial.verdicts(report["summary"]) == {"no think sentence": False}
    shown = trial.markdown({**report, "config": {"model": "scripted", "stand_in": False, "seed": 1}})
    assert "| Held |" in shown and "| Unsure |" in shown and "| No answer |" in shown
    # its no is said to come from its own reviews with no answer, not from its judgement
    shown = trial.markdown({**report, "config": {"model": "scripted", "stand_in": False, "seed": 1, **trial.FULL}})
    assert (f"{trial.SAID}: no ({len(clean)} of its reviews with no usable answer held a clean invoice or missed a "
            "planted error, counted against it)") in shown  # fmt: skip


def test_the_trial_stops_after_reviews_in_a_row_get_no_answer_as_the_apps_reviewer_pauses(cases):
    coder = Scripted(cases, silent=lambda system, truth, call: True)
    with pytest.raises(trial.Stopped) as stopped:
        trial.run_variants(cases, coder, wait=lambda seconds: None)
    assert verifier.SYSTEM is SHIPPED
    assert len(coder.systems) == verifier.PAUSE_AFTER * verifier.MAX_TRIES
    assert f"{verifier.PAUSE_AFTER} reviews in a row" in str(stopped.value)


def test_no_yes_or_no_from_a_run_that_cannot_compare_the_variants():
    """A yes is a reason to change the instructions: never from the stand-in, a smaller set, shipped instructions that
    caught nothing, or shipped instructions some of whose reviews got no answer (every later variant would look
    better)."""
    base = {"caught": 20, "caught_printed": 8, "false_alarms": 1, "clean": 10, "no_answer": 0}
    full = {"stand_in": False, **trial.FULL}
    assert trial.no_verdict(full, {"as shipped": base}) == ""
    assert "stand-in" in trial.no_verdict({**full, "stand_in": True}, {"as shipped": base})
    assert "smaller" in trial.no_verdict({**full, "per_kind": trial.QUICK["per_kind"]}, {"as shipped": base})
    assert "smaller" in trial.no_verdict({**full, "clean": trial.QUICK["clean"]}, {"as shipped": base})
    assert "none of the planted" in trial.no_verdict(full, {"as shipped": {**base, "caught": 0}})
    assert "no usable answer" in trial.no_verdict(full, {"as shipped": {**base, "no_answer": 1}})
    # every clean invoice held by the shipped instructions: no variant could raise more false alarms
    assert "every clean invoice" in trial.no_verdict(full, {"as shipped": {**base, "false_alarms": 10}})
    report = {"config": {**full, "model": "m", "seed": 1}, "summary": {"as shipped": {**trial.summarise([]), **base}}}
    assert "Each variant reviewed each invoice once" in trial.markdown(report) and "--seed 2" in trial.markdown(report)


def test_a_variant_that_loses_errors_printed_on_the_page_gets_no_yes_though_its_total_ties():
    """The re-check paragraph is there for the errors printed on the page: a tie made up elsewhere is no yes."""
    base = {"caught": 30, "caught_printed": 12, "false_alarms": 1}
    assert trial.verdicts({"as shipped": base, "no re-check": {**base, "caught_printed": 10}}) == {"no re-check": False}
    assert trial.verdicts({"as shipped": base, "no re-check": dict(base)}) == {"no re-check": True}


def test_with_no_chat_model_answering_the_trial_runs_against_the_stand_in_and_says_so(monkeypatch, capsys):
    monkeypatch.setattr(local_llm, "_fetch_json", REAL_FETCH)
    monkeypatch.setenv("AP_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    local_llm.forget_status()
    with trial.chat_model() as (coder, model, address, standing_in):
        assert standing_in and address.startswith("http://127.0.0.1:") and coder is not None
    assert "No chat model answered at http://127.0.0.1:1/v1: this run uses the stand-in" in capsys.readouterr().out


@pytest.fixture
def awake(monkeypatch):
    """Each time the trial asks Windows to keep the laptop awake, and gives it back."""
    import contextlib

    from ap_coder.ops import awake as module

    asked: list[str] = []

    @contextlib.contextmanager
    def stay_awake(serving=False):
        asked.append("asked")
        try:
            yield True
        finally:
            asked.append("given back")

    monkeypatch.setattr(module, "stay_awake", stay_awake)
    return asked


def test_a_run_stopped_half_way_keeps_the_variants_it_finished_and_each_review(tmp_path, cases, monkeypatch, awake):
    """Hours of reviews are not lost to a Ctrl+C or a closed window, and the laptop is kept awake meanwhile."""
    monkeypatch.setattr(trial, "make_set", lambda out, seed, per_kind, clean: cases)
    with pytest.raises(KeyboardInterrupt):
        trial.run_trial(tmp_path, coder=Scripted(cases, stop=True))
    assert verifier.SYSTEM is SHIPPED and awake == ["asked", "given back"]
    tmp_path /= "seed-1"
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert list(report["summary"]) == ["as shipped", "no think sentence"] and not report["config"]["finished"]
    assert "Not finished" in (tmp_path / "report.md").read_text(encoding="utf-8")
    reviews = [json.loads(line) for line in (tmp_path / "reviews.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(reviews) == 2 * len(cases) + 1 and reviews[-1]["variant"] == "no re-check"


def test_a_run_the_chat_model_stops_answering_writes_why_it_stopped(tmp_path, cases, monkeypatch, awake):
    monkeypatch.setattr(trial, "make_set", lambda out, seed, per_kind, clean: cases)
    with pytest.raises(trial.Stopped):
        trial.run_trial(tmp_path, coder=Scripted(cases, silent=lambda system, truth, call: True), wait=lambda s: None)
    tmp_path /= "seed-1"
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert "reviews in a row" in report["stopped"] and not report["config"]["finished"]
    shown = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "The trial stopped before the end" in shown and awake == ["asked", "given back"]
    # what was made and what did not finish, and no advice about the app's settings, which the trial does not read
    planted = sum(bool(c.truth.get("planted")) for c in cases)
    assert f"{len(cases)} made-up invoices (seed 1): {planted} with one planted error each, 2 clean" in shown
    assert "Not finished: as shipped, no think sentence, no re-check, one round." in shown
    assert "the shipped instructions' run did not finish" in shown and "Settings" not in shown


def test_the_guide_says_how_to_run_the_trial_on_the_pilot_laptop_and_how_long_it_may_take():
    """docs/LM_STUDIO.md, as the pilot tester follows it on a laptop the launcher set up: AP Coder's own Python (in
    scripts\\terminal.bat, as docs/PROTOTYPE.md says), AP Coder closed, and the longest the run may take from the
    trial's own limits (each review up to its minutes, its last call never given less than MIN_CALL_SECONDS)."""
    from pathlib import Path

    text = (Path(__file__).parents[2] / "docs" / "LM_STUDIO.md").read_text(encoding="utf-8")
    section = " ".join(text.split("### Trying the AI reviewer's instructions on this laptop", 1)[1]
                       .split("\n## ", 1)[0].split())  # fmt: skip
    minutes = verifier.DEFAULT_MINUTES + verifier.MIN_CALL_SECONDS / 60
    full = (trial.FULL["per_kind"] * len(trial.KINDS) + trial.FULL["clean"]) * len(trial.VARIANTS)
    quick = (trial.QUICK["per_kind"] * len(trial.KINDS) + trial.QUICK["clean"]) * len(trial.VARIANTS)
    assert f"{full} reviews" in section and f"up to about {round(full * minutes / 60)} hours" in section
    assert f"{quick} reviews, up to about {round(quick * minutes / 30) / 2:g} hours" in section
    assert "scripts\\terminal.bat" in section and "python -m ap_coder.bench reviewer-trial" in section
    assert "Close AP Coder" in section and "--quick --stand-in" in section and "--seed 2" in section
    # each retry's longest (a try of up to its minutes, then the time between tries), and the code's other limits
    words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}
    from ap_coder.ai.page_worker import OFF_SECONDS

    again = round(minutes + OFF_SECONDS / 60)
    apart = "a minute" if OFF_SECONDS == 60 else f"{OFF_SECONDS / 60:g} minutes"
    assert f"when every review answers on its first try; each try again adds up to about {again} minutes" in section
    assert f"tried again {apart} later, {words[verifier.MAX_TRIES]} tries at most" in section
    assert f"after {words[verifier.PAUSE_AFTER]} reviews in a row get none" in section
    assert (
        f"its {words[verifier.DEFAULT_ROUNDS]} rounds" in section and f"{verifier.DEFAULT_ROUNDS} rounds, " in section
    )
    assert f"{verifier.DEFAULT_MINUTES:g} minutes an invoice" in section
    # where each run is kept, how to open its report, and what to send
    assert "bench_reviewer\\seed-1" in section and "bench_reviewer\\seed-2" in section and "Notepad" in section
    assert "keep it closed until the run ends" in section and "report.json" in section and "Send " in section
    # no yes or no for no usable answer only where it cost the shipped instructions, as ``no_verdict`` says
    assert "got no usable answer on some invoices and then held a clean one or missed a planted error" in section
    assert "it then held or missed" not in section


def test_each_run_is_kept_in_a_folder_of_its_own_and_a_later_run_never_writes_over_an_earlier(
    tmp_path, cases, monkeypatch, awake, capsys
):
    """The guide's second run (--seed 2), a run again with the same seed, a quick or stand-in run (also one that fell
    back to the stand-in): each in a new folder named for it, the earlier run's report and reviews left as they were;
    the window says where, and shows each review as it ends."""
    monkeypatch.setattr(trial, "make_set", lambda out, seed, per_kind, clean: cases)
    trial.run_trial(tmp_path, coder=Scripted(cases))
    first = {p.name: p.read_bytes() for p in (tmp_path / "seed-1").iterdir() if p.is_file()}
    assert {"report.md", "report.json", "reviews.jsonl"} <= set(first)
    trial.run_trial(tmp_path, coder=Scripted(cases))
    trial.run_trial(tmp_path, seed=2, coder=Scripted(cases))
    assert {p.name: p.read_bytes() for p in (tmp_path / "seed-1").iterdir() if p.is_file()} == first
    assert sorted(p.name for p in tmp_path.iterdir()) == ["seed-1", "seed-1-2", "seed-2"]
    said = capsys.readouterr().out
    assert str((tmp_path / "seed-2" / "report.md").resolve()) in said
    assert f"as shipped: invoice 1 of {len(cases)}" in said and f"one round: invoice {len(cases)} of" in said
    quick = trial.QUICK["per_kind"], trial.QUICK["clean"]
    assert trial.run_folder(tmp_path, 1, *quick, stand_in=True).name == "seed-1-quick-stand-in"
    assert trial.run_folder(tmp_path, 3, 2, 5, stand_in=False).name == "seed-3-2-of-each-5-clean"


class LateTimeOut(Scripted):
    """Under the shipped instructions not sure of a clean invoice at first look, then no answer in time to the second
    round's question (``ChatTimeout``), as a slow laptop's later round, given what is left of the minutes, can be."""

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        from ap_coder.ai.inference import ChatTimeout

        system, text = messages[0]["content"], messages[1]["content"][0]["text"]
        if system == SHIPPED and not self.current.get("planted") and "You checked this invoice before" in text:
            self.systems.append(system)
            raise ChatTimeout("no answer in 85 s")
        self.unsure_first = system == SHIPPED
        return super()._local_create(model, messages, schema, thinking=thinking, timeout=timeout)


def test_a_shipped_review_with_no_usable_answer_after_its_first_question_gives_no_yes(cases):
    """A time-out on a later round ends the review not sure, as the app ends it: two clean invoices held for want of
    an answer make every variant look better than the shipped instructions, so no yes or no."""
    report = trial.run_variants(cases, LateTimeOut(cases), list(trial.VARIANTS[:2]), wait=lambda s: None)
    shipped = report["summary"]["as shipped"]
    assert (shipped["no_review"], shipped["no_answer"], shipped["false_alarms"]) == (0, 2, 2)
    full = {"model": "scripted", "stand_in": False, "seed": 1, **trial.FULL}
    assert "no usable answer to 2 of the shipped instructions' reviews" in trial.no_verdict(full, report["summary"])
    shown = trial.markdown({**report, "config": full})
    assert f"{trial.SAID}: yes" not in shown and "- No yes or no from this run" in shown


class ThinksToItsLimit(Scripted):
    """Every reply thinks until its token limit and never writes its answer."""

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        self.systems.append(messages[0]["content"])
        message = SimpleNamespace(content="", reasoning_content="thinking " * 40, model_extra={})
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="length")], usage=None)


def test_reviews_whose_replies_only_thought_to_their_limit_stop_the_trial_as_reviews_with_no_answer_do(cases):
    """The app counts a review whose replies only thought until the token limit as one with no answer (D-413)."""
    coder = ThinksToItsLimit(cases)
    with pytest.raises(trial.Stopped) as stopped:
        trial.run_variants(cases, coder, wait=lambda seconds: None)
    assert len(coder.systems) == verifier.PAUSE_AFTER and verifier.SYSTEM is SHIPPED
    assert "thought until its token limit" in str(stopped.value) and "Settings" not in str(stopped.value)


def test_an_answer_between_reviews_with_none_starts_the_count_of_reviews_in_a_row_again(cases):
    silent = {cases[i].truth["entered"]["invoice_number"] for i in (0, 1, 3, 4)}
    coder = Scripted(cases, silent=lambda system, truth, call: truth["entered"]["invoice_number"] in silent)
    report = trial.run_variants(cases, coder, [trial.VARIANTS[0]], wait=lambda seconds: None)
    assert report["summary"]["as shipped"]["no_review"] == len(silent)


class LateTimeOutAfterACatch(Scripted):
    """Not sure of its first look at each invoice, disputing a planted error all the same; then no answer in time to
    the second round's question of a planted invoice (``ChatTimeout``): the review ends not sure with its dispute."""

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        from ap_coder.ai.inference import ChatTimeout

        text = messages[1]["content"][0]["text"]
        if self.current.get("planted") and "You checked this invoice before" in text:
            self.systems.append(messages[0]["content"])
            raise ChatTimeout("no answer in 85 s")
        return super()._local_create(model, messages, schema, thinking=thinking, timeout=timeout)


def test_a_later_question_with_no_answer_that_cost_the_review_nothing_does_not_count_against_its_variant(cases):
    """A planted error disputed in the first round is caught however the second round ends: a time-out there cost
    the review nothing, so it neither withholds the run's yes or no nor is said to count against a variant."""
    report = trial.run_variants(cases, LateTimeOutAfterACatch(cases, alarm=False, unsure_first=True),
                                list(trial.VARIANTS[:2]), wait=lambda s: None)  # fmt: skip
    planted = len(trial.KINDS)
    for name in ("as shipped", "no think sentence"):
        s = report["summary"][name]
        assert (s["caught"], s["false_alarms"], s["no_answer"], s["no_answer_against"]) == (planted, 0, planted, 0)
    full = {"model": "scripted", "stand_in": False, "seed": 1, **trial.FULL}
    assert trial.no_verdict(full, report["summary"]) == ""
    shown = trial.markdown({**report, "config": full})
    assert f"- no think sentence: {trial.SAID}: yes\n" in shown and "counted against it" not in shown


class ServerStopped(Scripted):
    """The model server stopped: each question refused at once, as LM Studio's stopped server is (not a time-out)."""

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        from ap_coder.ai.inference import CodingError

        self.systems.append(messages[0]["content"])
        raise CodingError("The local model isn't answering at http://127.0.0.1:1234/v1.", temporary=True)


def test_the_stop_says_what_the_apps_reviewer_does_and_what_helps_for_each_kind_of_no_answer(cases):
    """The app's reviewer pauses sooner for time-outs (each try counted), after as many reviews for replies that only
    think, and never for a stopped server (D-413): the stop says so, and gives the way out that can help."""

    def stop(coder):
        with pytest.raises(trial.Stopped) as stopped:
            trial.run_variants(cases, coder, wait=lambda seconds: None)
        return str(stopped.value)

    late = stop(Scripted(cases, silent=lambda system, truth, call: True))
    assert "would have paused itself sooner" in late and "Start LM Studio" not in late
    stopped = stop(ServerStopped(cases))
    assert "Start LM Studio" in stopped and "does not pause" in stopped and "would have paused" not in stopped
    # as ``verifier._postpone_or_fail``: failed after its last try, for a person to ask again, not tried again later
    assert "again later" not in stopped and f"marks its review failed after {verifier.MAX_TRIES} tries" in stopped
    assert "from the review screen once LM Studio is running" in stopped
    thought = stop(ThinksToItsLimit(cases))
    assert "Start LM Studio" not in thought and "sooner" not in thought and "thinking on" in thought


class Mixed(Scripted):
    """Each review's first question as ``how`` says for its invoice, in the set's order: "late", no answer in time
    (``ChatTimeout``); "gone", the model server stopped; "thought", a reply that only thinks to its token limit."""

    def __init__(self, cases, how):
        super().__init__(cases)
        self.how = {c.truth["entered"]["invoice_number"]: h for c, h in zip(cases, how, strict=False)}

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        from ap_coder.ai.inference import ChatTimeout, CodingError

        text = messages[1]["content"][0]["text"]
        asked = json.loads(text.split("What was entered, to check:\n", 1)[1].split("\nFor reference", 1)[0])
        how = self.how.get(asked["fields"].get("invoice_number"))
        if how == "late":
            self.systems.append(messages[0]["content"])
            raise ChatTimeout("no answer in 85 s")
        if how == "gone":
            self.systems.append(messages[0]["content"])
            raise CodingError("The local model isn't answering at http://127.0.0.1:1234/v1.", temporary=True)
        if how == "thought":
            return ThinksToItsLimit._local_create(self, model, messages, schema, thinking=thinking, timeout=timeout)
        return super()._local_create(model, messages, schema, thinking=thinking, timeout=timeout)


def test_a_stop_after_reviews_that_got_different_things_says_some_and_others_and_what_the_app_would_have_done(cases):
    """The stop describes every review in the row, not the last one's for all: time-outs and replies that only
    thought, mixed, would have paused the app's reviewer sooner (each try out of time counted, D-413), as its own
    notice says ("some ..., others ..."); with a stopped server among them, never counted, it may not have paused."""

    def stop(how):
        with pytest.raises(trial.Stopped) as stopped:
            trial.run_variants(cases, Mixed(cases, how), [trial.VARIANTS[0]], wait=lambda seconds: None)
        return str(stopped.value)

    mixed = stop(["late", "late", "thought"])
    assert f"{verifier.PAUSE_AFTER} reviews in a row" in mixed and "some " in mixed and "others " in mixed
    assert "each reply thought" not in mixed and "would have paused itself sooner" in mixed
    assert "thinking on" in mixed and "LM Studio" not in mixed
    gone = stop(["gone", "thought", "thought"])
    assert "some " in gone and "others " in gone and "would not have paused" in gone and "sooner" not in gone
    assert "If LM Studio had stopped, start it" in gone and "thinking on" in gone


def test_a_misread_grand_total_is_a_tax_errors_catch_only_when_its_reason_names_a_tax():
    """A dispute of the grand total, which a misread makes too, counts for a tax error only when its reason names a
    tax, as a line's does: a rate or a province in passing is not the error."""
    assert not trial.caught(planted("tax_rate"), disputed({"grand_total": "rate looks fine; total reads 1,130.00"}))
    assert not trial.caught(planted("place_of_supply"), disputed({"grand_total": "Ontario vendor: shows 1,130.00"}))
    assert trial.caught(planted("tax_rate"), disputed({"grand_total": "HST at 13% makes it 1,130.00"}))
    assert trial.caught(planted("total"), disputed({"grand_total": "the lines sum to 950.00"}))


def test_report_json_holds_no_path_of_the_laptops_and_the_guide_says_what_in_it_is_not_made_up(
    tmp_path, cases, monkeypatch, awake, capsys
):
    """report.json is sent on: the run's folder by its name only (a full path names the Windows account); the window
    still shows the full path, and the guide says what of the reports is not made up."""
    from pathlib import Path

    monkeypatch.setattr(trial, "make_set", lambda out, seed, per_kind, clean: cases)
    report = trial.run_trial(tmp_path, coder=Scripted(cases))
    saved = json.loads((tmp_path / "seed-1" / "report.json").read_text(encoding="utf-8"))
    assert saved["config"]["folder"] == report["config"]["folder"] == "seed-1"
    assert str(tmp_path) not in (tmp_path / "seed-1" / "report.json").read_text(encoding="utf-8")
    assert str((tmp_path / "seed-1" / "report.md").resolve()) in capsys.readouterr().out
    text = (Path(__file__).parents[2] / "docs" / "LM_STUDIO.md").read_text(encoding="utf-8")
    section = " ".join(text.split("### Trying the AI reviewer's instructions on this laptop", 1)[1]
                       .split("\n## ", 1)[0].split())  # fmt: skip
    assert "everything in them is made up" not in section and "the chat model's name" in section


class SecondRoundLate(Scripted):
    """Without the think sentence, not sure of its first look at each invoice (disputing a planted error all the
    same) and no answer in time to the second round's question (``ChatTimeout``): every review ends with no usable
    answer, and only those of the clean invoices, held, count against it."""

    def _local_create(self, model, messages, schema=None, *, thinking=False, timeout=None):
        from ap_coder.ai.inference import ChatTimeout

        system, text = messages[0]["content"], messages[1]["content"][0]["text"]
        if verifier.THINK not in system and "You checked this invoice before" in text:
            self.systems.append(system)
            raise ChatTimeout("no answer in 85 s")
        self.unsure_first = True
        return super()._local_create(model, messages, schema, thinking=thinking, timeout=timeout)


def test_a_variants_line_counts_only_the_reviews_with_no_answer_that_cost_it_and_caught_says_the_codes_rule(cases):
    """The table's No answer counts every review with no usable answer; the variant's line names only those that held
    a clean invoice or missed a planted error, in words that say so, so the two numbers never read as one. The report
    says a line's reason counts only for an error not on one line, as ``caught`` does."""
    report = trial.run_variants(cases, SecondRoundLate(cases, alarm=False), list(trial.VARIANTS[:2]),
                                wait=lambda s: None)  # fmt: skip
    s = report["summary"]["no think sentence"]
    clean = sum(c.truth.get("planted") is None for c in cases)
    assert (s["no_answer"], s["no_answer_against"], s["caught"]) == (len(cases), clean, len(trial.KINDS))
    full = {"model": "scripted", "stand_in": False, "seed": 1, **trial.FULL}
    shown = trial.markdown({**report, "config": full})
    assert (f"{trial.SAID}: no ({clean} of its reviews with no usable answer held a clean invoice or missed a planted "
            "error, counted against it)") in shown  # fmt: skip
    assert "reviews got no usable answer, counted against it" not in shown
    words = " ".join(shown.split())
    assert ("or the reason of a dispute of a total (or, for an error not on one line, of a line) held a word of the "
            "error's") in words  # fmt: skip
    assert not trial.caught(planted("line_math", 3), disputed(lines={1: "the quantity reads 2"}))
