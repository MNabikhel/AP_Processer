"""The chat model on an invoice's arrival (D-168): on the company server it waits at most ARRIVAL_SECONDS, a chat
slot included; a hung or slow model holds up no import (a breaker stops asking after two timeouts in a row), and the
page reader's pass asks again. A model that answers in time codes as before."""

from __future__ import annotations

import json
import time
from dataclasses import replace

import pytest

from ap_coder.ai import local_llm, pipeline
from ap_coder.ai.inference import MODEL_SUGGESTED
from ap_coder.ai.pipeline import ArrivalBreaker, InvoicePipeline
from ap_coder.bench.fake_model import FakeModel
from ap_coder.core.config import Settings
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.core.store.folder import read_file
from ap_coder.intake.imports import Reader
from tests.conftest import SAMPLES

REAL_FETCH = local_llm._fetch_json  # conftest replaces it for every test: these ask a fake model server


@pytest.fixture(autouse=True)
def fresh_breaker(monkeypatch):
    monkeypatch.setattr(pipeline, "ARRIVAL_BREAKER", ArrivalBreaker())


@pytest.fixture
def real_fetch(monkeypatch):
    monkeypatch.setattr(local_llm, "_fetch_json", REAL_FETCH)
    local_llm.forget_status()
    yield
    local_llm.forget_status()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AP_PRIVATE_DIR", str(tmp_path / "private"))  # (the chat model's answers kept there)
    store = Store(tmp_path / "private" / "ap_coder.db")
    load_sample_setup(store)
    return store


def _settings(base_url: str) -> Settings:
    s = Settings()
    return replace(s, llm=replace(s.llm, provider="local", base_url=base_url, timeout_seconds=600))


def _text_invoices(store: Store, n: int) -> list[tuple]:
    """``n`` invoices as text (the samples' text copies, each made distinct): read in a moment, each with lines
    nothing has taught yet, so each asks the chat model."""
    folder = store.path.parent / "invoices"
    folder.mkdir(exist_ok=True)
    texts = sorted(p for p in SAMPLES.glob("*.md") if p.name != "README.md")
    read = []
    for k in range(n):
        source = texts[k % len(texts)]
        path = folder / f"{k:02d}-{source.name}"
        path.write_text(source.read_text(encoding="utf-8") + f"\n\nCopy {k}\n", encoding="utf-8")
        read.append(read_file(path))
    return read


def test_a_model_that_never_answers_holds_up_no_import(store, monkeypatch, real_fetch):
    """20 invoices in under 60 s against a model server that lists its models but never answers a question (600 s
    of AP_LLM_TIMEOUT_SECONDS each before): two arrivals wait their 20 s, then the breaker asks no more. Each
    invoice is in the review queue, its lines left for AP, and none is left out of the page reader's pass."""
    monkeypatch.setenv("AP_SERVER_MODE", "1")  # the company server's default: 20 s
    monkeypatch.delenv(pipeline.ARRIVAL_ENV, raising=False)
    with FakeModel(hang_rate=1.0) as fake:
        store.queue_imports(_text_invoices(store, 20), source="upload", person=True)
        started = time.monotonic()
        read = Reader(store, _settings(fake.base_url), "r").read_all()
        took = time.monotonic() - started
        hung = fake.stats()["hung"]
    assert read == 20 and took < 60, took
    assert len(store.list_invoices()) == 20 and hung == pipeline.BREAKER_FAILURES
    assert pipeline.ARRIVAL_BREAKER.opened is not None


def test_a_model_that_answers_in_time_codes_as_before(store, monkeypatch, real_fetch):
    """The same invoices coded with the arrival's limit (the server) and without it (a laptop, as before), against a
    model that answers in a moment: the same coding."""
    texts = _text_invoices(store, 3)
    with FakeModel(latency="0-0") as fake:
        codings = {}
        for limit in ("20", "0"):
            monkeypatch.setenv(pipeline.ARRIVAL_ENV, limit)
            run = InvoicePipeline(_settings(fake.base_url), store.reference_data(), store=store)
            assert run.arrival_seconds == float(limit)
            results = [run.process(read[0], save=False) for read in texts]
            assert all(r.ok and not r.chat_deferred for r in results)
            codings[limit] = [r.output for r in results]
        asked = fake.stats()["by_kind"].get("suggest", 0)
    assert codings["20"] == codings["0"] and asked
    assert MODEL_SUGGESTED in json.dumps(codings["20"])  # the model's accounts are in, both times


def test_the_breaker_opens_after_two_timeouts_then_lets_one_ask(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(pipeline.time, "monotonic", lambda: clock[0])
    breaker = ArrivalBreaker()
    assert breaker.asks()
    breaker.answered(False)
    assert breaker.asks()  # one timeout: still asked
    breaker.answered(False)
    assert not breaker.asks()  # two in a row: open
    clock[0] += pipeline.BREAKER_SECONDS
    assert breaker.asks() and not breaker.asks()  # half open: one asks, the others don't meanwhile
    breaker.answered(False)
    assert not breaker.asks()  # out of time again: open again
    clock[0] += pipeline.BREAKER_SECONDS
    assert breaker.asks()
    breaker.answered(True)
    assert breaker.asks() and breaker.failures == 0  # in time: closed
    breaker.answered(None)  # not running: said at once, no wait to count
    assert breaker.asks() and breaker.failures == 0


def test_the_arrival_waits_on_the_company_server_only(monkeypatch):
    monkeypatch.delenv(pipeline.ARRIVAL_ENV, raising=False)
    monkeypatch.delenv("AP_SERVER_MODE", raising=False)
    assert pipeline.arrival_seconds() == 0.0  # a laptop: as before
    monkeypatch.setenv("AP_SERVER_MODE", "1")
    assert pipeline.arrival_seconds() == pipeline.ARRIVAL_SECONDS == 20.0
    monkeypatch.setenv(pipeline.ARRIVAL_ENV, "30")
    assert pipeline.arrival_seconds() == 30.0


def test_a_chat_slot_not_free_in_time_is_a_timeout(monkeypatch):
    """The arrival's wait for a chat slot counts too: the slots held by the AI reviewer's long questions don't hold
    an import up."""
    import threading

    from ap_coder.ai import local_llm

    slots = local_llm.Slots("test")
    held, release = threading.Event(), threading.Event()

    def hold():
        with slots.held(1):
            held.set()
            release.wait(10)

    threading.Thread(target=hold, daemon=True).start()
    assert held.wait(5)
    started = time.monotonic()
    with pytest.raises(TimeoutError), slots.held(1, deadline=time.monotonic() + 0.3):
        pass
    assert time.monotonic() - started < 2
    release.set()


def test_an_arrival_no_page_read_asks_again_for_is_asked_again(store, monkeypatch, real_fetch):
    """Text invoices whose arrival's chat call ran out of time: the page reader's pass, the second chance D-168
    counted on, never comes for a text file (no page to read), nor while the page reader can't read (OvisOCR2 not
    in LM Studio): their lines stayed for AP for good (B-1765). The background process's page reader asks again for
    them when it has nothing to read, with no limit, as its pass asks; one a person dealt with meanwhile is left."""
    from ap_coder.ai import page_worker

    monkeypatch.setenv("AP_SERVER_MODE", "1")
    monkeypatch.setenv(pipeline.ARRIVAL_ENV, "1")
    with FakeModel(hang_rate=1.0) as fake:
        settings = _settings(fake.base_url)
        store.queue_imports(_text_invoices(store, 2), source="upload", person=True)
        results = []
        Reader(store, settings, "r", on_result=lambda row, result: results.append(result)).read_all()
        assert [r.chat_deferred for r in results] == [True, True]
        first, second = sorted(r.invoice_id for r in results)
        assert MODEL_SUGGESTED not in json.dumps(store.get_invoice(first)["ai_output"])
        store.park_invoice(second, "Ann", "Waiting on the vendor")
        fake.set(hang_rate=0.0)  # the model answers again
        reader = page_worker.BackgroundReader(lambda: settings, lambda: store)
        assert reader._round(settings, store) == 0.0  # it asked again for the first, nothing else to do
        assert reader._round(settings, store) == page_worker.IDLE_SECONDS  # (asked once)
    coded = store.get_invoice(first)
    assert MODEL_SUGGESTED in json.dumps(coded["ai_output"]) and not coded["meta"]["chat_deferred"]
    assert store.get_invoice(second)["ai_output"] == next(r.output for r in results if r.invoice_id == second)


def test_the_chat_model_asked_again_tells_a_screen_open_on_the_invoice_or_leaves_it_alone(
    store, monkeypatch, real_fetch
):
    """B-3040: the chat model asked again for an arrival it was put off for (``page_worker.chat_again``, B-1765)
    replaced the proposal of an invoice a person had open, logged as the page reader's reading, not a revision: on a
    laptop (nothing kept of who has it open, D-184) the screen went on showing the coding before, and its check saved
    that as the person's draft over the new one; on the company server it replaced it under the person who had it open.
    As Azure's reading again and the AI reviewer's corrections (B-2985, B-2805): it leaves an invoice a person has open
    alone, and it is a revision: a laptop's screen says "Coded again by AP Coder today at ...", read-only, and its
    check and approval are refused."""
    from ap_coder.ai import page_worker
    from ap_coder.core.store import REVIEW
    from ap_coder.web.pages.invoice_drafts import OPEN_RENEW_SECONDS, OPEN_SECONDS
    from tests.web.test_web_invoice import form_of
    from tests.web.test_web_invoice_together import _open, _poll
    from tests.webclient import PAGE, client_for

    monkeypatch.delenv("AP_SERVER_MODE", raising=False)
    monkeypatch.setenv(pipeline.ARRIVAL_ENV, "1")  # (an arrival limit on a laptop too)
    with FakeModel(hang_rate=1.0) as fake:
        settings = _settings(fake.base_url)
        store.queue_imports(_text_invoices(store, 2), source="upload", person=True)
        results = []
        Reader(store, settings, "r", on_result=lambda row, result: results.append(result)).read_all()
        assert [r.chat_deferred for r in results] == [True, True]
        first, second = sorted(r.invoice_id for r in results)
        laptop = client_for(store)
        screen, shown = _open(laptop, first), form_of(store, first)
        store.keep_open(second, "ann", "Ann", OPEN_SECONDS, OPEN_RENEW_SECONDS)  # Ann has it open on the server
        before = store.get_invoice(second)["ai_output"]
        fake.set(hang_rate=0.0)  # the model answers again
        assert page_worker.chat_again(settings, store).updated  # (the laptop's: nothing kept of who has it open)
        stale = _poll(laptop, first, screen).get("stale") or {}
        assert str(stale.get("text")).startswith("Coded again by AP Coder today at ") and "read-only" in stale["sub"]
        for action in ("check", "approve"):
            answer = laptop.post(f"/review/{first}/{action}", data={**shown, **screen}, headers=PAGE)
            assert answer.status_code == 409 and answer.json()["stale"]["text"] == stale["text"], (action, answer.text)
        assert page_worker.chat_again(settings, store) is None  # Ann's, left alone while she has it open (B-3042)
    assert store.get_invoice(second)["ai_output"] == before
    assert store.get_invoice(first)["status"] == REVIEW and not store.invoice_drafts()


def test_an_invoice_open_or_kept_as_a_draft_is_coded_again_once_it_is_free(store, monkeypatch, real_fetch):
    """B-3042: B-3040's chat model asked again left an invoice a person had open or kept a draft of alone, but its mark
    (``meta.chat_deferred``) was cleared as it was taken, so it was never asked again: its lines stayed for AP for good,
    B-1765's problem, and its touchless approval was lost. One in use is not taken until it is free, one opened while
    the model was asked gets its mark back, and the background reader waits meanwhile (no round after round while
    someone keeps it open): each is coded once it is free."""
    from ap_coder.ai import page_worker
    from ap_coder.web.pages.invoice_drafts import OPEN_RENEW_SECONDS, OPEN_SECONDS

    def coded(invoice_id: int) -> bool:
        return MODEL_SUGGESTED in json.dumps(store.get_invoice(invoice_id)["ai_output"])

    monkeypatch.setenv("AP_SERVER_MODE", "1")
    monkeypatch.setenv(pipeline.ARRIVAL_ENV, "1")
    with FakeModel(hang_rate=1.0) as fake:
        settings = _settings(fake.base_url)
        store.queue_imports(_text_invoices(store, 3), source="upload", person=True)
        results = []
        Reader(store, settings, "r", on_result=lambda row, result: results.append(result)).read_all()
        assert [r.chat_deferred for r in results] == [True, True, True]
        opened, drafted, meanwhile = sorted(r.invoice_id for r in results)
        store.keep_open(opened, "ann", "Ann", OPEN_SECONDS, OPEN_RENEW_SECONDS)  # Ann has it open
        store.save_invoice_draft(drafted, "bob", {"header": {"vendor_name": "Typed by Bob"}})  # Bob's draft
        real = store.replace_proposal

        def asked(*args, **kwargs):  # Cy opens it while the chat model is asked
            store.keep_open(meanwhile, "cy", "Cy", OPEN_SECONDS, OPEN_RENEW_SECONDS)
            return real(*args, **kwargs)

        monkeypatch.setattr(store, "replace_proposal", asked)
        fake.set(hang_rate=0.0)  # the model answers again
        reader = page_worker.BackgroundReader(lambda: settings, lambda: store)
        assert reader._round(settings, store) == 0.0  # the one nobody had open, asked again (and Cy opened it)
        monkeypatch.setattr(store, "replace_proposal", real)
        assert reader._round(settings, store) == page_worker.IDLE_SECONDS  # all three in use: it waits
        assert [coded(i) for i in (opened, drafted, meanwhile)] == [False, False, False]
        for invoice_id, person in ((opened, "ann"), (meanwhile, "cy")):
            store.drop_ephemeral(f"open:{invoice_id}", person)  # they closed it
        store.drop_invoice_drafts(drafted)  # Bob's Start over
        assert [reader._round(settings, store) for _ in range(4)] == [0.0, 0.0, 0.0, page_worker.IDLE_SECONDS]
    assert [coded(i) for i in (opened, drafted, meanwhile)] == [True, True, True]
    store.park_invoice(opened, "Ann", "Waiting on the vendor")  # one a person decided keeps no mark (D-172)
    assert not store.give_back_chat_deferred(opened) and store.give_back_chat_deferred(drafted)
