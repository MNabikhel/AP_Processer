"""The chat model reads the header from the page images (Qwen 3.5 can see pages): one more independent reader, asked
in the page reader's pass (in the background), once per file, never shown what the other readers found."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from ap_coder.ai import local_llm
from ap_coder.ai.inference import HEADER_SYSTEM, clean_header
from ap_coder.ai.pipeline import InvoicePipeline
from ap_coder.capture.types import CHECK
from ap_coder.core.store import Store
from tests.ai.test_local_llm import REAL_FETCH, FakeLMStudio, chat_reply, local_settings
from tests.conftest import SAMPLES

SAMPLE = SAMPLES / "montroyal_QC_TPS_TVQ_ACMR-2026-1187.pdf"
QWEN = [{"id": "qwen3.5-9b", "type": "vlm", "state": "loaded"}]
TEXT_ONLY = [{"id": "qwen2.5-7b-instruct", "type": "llm", "state": "loaded"}]


@pytest.fixture
def lm_studio(monkeypatch):
    monkeypatch.setattr(local_llm, "_fetch_json", REAL_FETCH)
    servers: list[FakeLMStudio] = []

    def start(v0, reply):
        servers.append(FakeLMStudio([m["id"] for m in v0], v0, reply))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


def _sees_a_page(body) -> bool:
    content = body["messages"][-1]["content"]
    return isinstance(content, list) and any(part.get("type") == "image_url" for part in content)


def _replies(header: dict):
    def reply(body):
        if _sees_a_page(body):
            return chat_reply(json.dumps(header), model="qwen3.5-9b")
        user = body["messages"][-1]["content"]
        numbers = [int(line.split(".")[0]) for line in user.splitlines() if line[:1].isdigit()]
        return chat_reply(json.dumps({"lines": [{"line_number": n, "gl_code": "6400", "cost_center": "", "reason": "x"}
                                                for n in numbers]}))  # fmt: skip

    return reply


def _read_twice(server, reference, tmp):
    """On arrival, then the page reader's pass: (arrival, page reader's pass)."""
    pipe = InvoicePipeline(local_settings(server.base_url), reference, store=Store(Path(tmp) / "ap.db"))
    first = pipe.process(SAMPLE)
    assert first.ok, first.error
    again = pipe.process(first.source, page_text=["MONT-ROYAL"], invoice_id=first.invoice_id)
    assert again.ok, again.error
    return pipe, first, again


def _sample_header(first) -> dict:
    fields = first.capture.fields
    names = ("vendor_name", "invoice_number", "invoice_date", "grand_total", "subtotal", "currency")
    return {name: fields[name].value for name in names if fields.get(name) and fields[name].value}


def test_the_model_reads_the_header_in_the_page_readers_pass_once(lm_studio, reference):
    header: dict = {}
    server = lm_studio(QWEN, _replies(header))
    with tempfile.TemporaryDirectory() as tmp:
        pipe = InvoicePipeline(local_settings(server.base_url), reference, store=Store(Path(tmp) / "ap.db"))
        first = pipe.process(SAMPLE)
        assert first.ok, first.error
        assert not any(_sees_a_page(chat) for chat in server.chats)  # on arrival: never (uploading stays quick)
        header.update(_sample_header(first))
        again = pipe.process(first.source, page_text=["MONT-ROYAL"], invoice_id=first.invoice_id)
        assert again.ok, again.error
        asked = [chat for chat in server.chats if _sees_a_page(chat)]
        assert len(asked) == 1
        assert asked[0]["messages"][0]["content"] == HEADER_SYSTEM
        sent = json.dumps(asked[0])
        assert str(header["grand_total"]) not in sent  # never shown what the other readers found
        total = again.capture.fields["grand_total"]
        assert any("ai" in reason for reason in total.reasons), total.reasons  # it is one of the readers now
        pipe.process(first.source, page_text=["MONT-ROYAL"], invoice_id=first.invoice_id)
        assert len([chat for chat in server.chats if _sees_a_page(chat)]) == 1  # asked once per file and model


def test_a_field_the_model_reads_differently_goes_to_a_person(lm_studio, reference):
    header: dict = {}
    server = lm_studio(QWEN, _replies(header))
    with tempfile.TemporaryDirectory() as tmp:
        pipe = InvoicePipeline(local_settings(server.base_url), reference, store=Store(Path(tmp) / "ap.db"))
        first = pipe.process(SAMPLE)
        header.update(_sample_header(first))
        header["invoice_number"] = "ACMR-2026-1781"  # digits swapped
        again = pipe.process(first.source, page_text=["MONT-ROYAL"], invoice_id=first.invoice_id)
    number = again.capture.fields["invoice_number"]
    assert number.status == CHECK, (number.status, number.reasons)


def test_a_model_that_cant_see_pages_is_never_asked_to_read_them(lm_studio, reference):
    server = lm_studio(TEXT_ONLY, _replies({}))
    with tempfile.TemporaryDirectory() as tmp:
        _read_twice(server, reference, tmp)
    assert not any(_sees_a_page(chat) for chat in server.chats)


def test_the_page_readers_pass_does_not_ask_for_the_same_accounts_again(lm_studio, reference):
    """A run with LM Studio: each invoice the page reader read was coded twice by the chat model, on arrival and again
    in the page reader's pass (an hour later), the same lines asked the same way; and when that second request failed
    (the model busy or unloaded beside OvisOCR2), the accounts the invoice had were gone from its proposal."""
    accounts = _replies({})

    def reply(body):
        if _sees_a_page(body) or not [c for c in server.chats if not _sees_a_page(c)][1:]:
            return accounts(body)
        return 503, {"error": "Model unloaded"}  # a second request for the accounts fails

    server = lm_studio(QWEN, reply)
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "ap.db")
        pipe = InvoicePipeline(local_settings(server.base_url), reference, store=store)
        first = pipe.process(SAMPLE)
        again = pipe.process(first.source, page_text=["MONT-ROYAL"], save=False, invoice_id=first.invoice_id)
    coded = [li.predicted_gl_code for li in first.coding.coding.line_items]
    assert coded and set(coded) == {"6400"}
    assert [li.predicted_gl_code for li in again.coding.coding.line_items] == coded
    assert len([chat for chat in server.chats if not _sees_a_page(chat)]) == 1


def test_the_models_answer_is_kept_to_the_header_as_capture_reads_it():
    assert clean_header({
        "vendor_name": " Montroyal Inc. ", "invoice_number": "ACMR-1187", "invoice_date": "2026-09-14",
        "due_date": "14/10/2026", "currency": "cad", "grand_total": "$21,578.51", "subtotal": 18768.0,
        "hst_amount": "(130.00)", "gst_amount": "938.40 CR", "qst_amount": None, "po_number": "", "other": "x",
        "pst_amount": True, "tax_total": "n/a",
    }) == {
        "vendor_name": "Montroyal Inc.", "invoice_number": "ACMR-1187", "invoice_date": "2026-09-14",
        "currency": "CAD", "grand_total": 21578.51, "subtotal": 18768.0, "hst_amount": -130.0, "gst_amount": -938.4,
    }  # fmt: skip


def test_amounts_the_model_writes_as_text_are_read_as_printed():
    # Sweep: "1 234,56" became 123456.00, "1.234,56" 1.23, "-12.50 CR" +12.50, and "nan" / "Infinity" were kept.
    got = clean_header({"grand_total": "1 234,56 $", "subtotal": "1.234,56", "gst_amount": "-12.50 CR",
                        "hst_amount": "nan", "qst_amount": "Infinity", "pst_amount": float("inf")})  # fmt: skip
    assert got == {"grand_total": 1234.56, "subtotal": 1234.56, "gst_amount": -12.5}


def test_the_prompts_say_the_invoice_number_and_date_are_never_another_fields_and_old_readings_are_asked_again(
    monkeypatch, reference
):
    """The chat model was told only that the PO number is no account number: its header reading gave a bill's account
    number as its invoice number and a billing period's date as its date. Both prompts now say what the invoice number
    and date are not, and a header reading kept under the earlier prompt is asked again (B-3734)."""
    from types import SimpleNamespace

    from ap_coder.ai import inference
    from ap_coder.ai.prompts import build_system_prompt
    from ap_coder.core import paths

    for prompt in (HEADER_SYSTEM, build_system_prompt(reference)):
        said = " ".join(prompt.split())
        assert "never the customer's account, customer or order number" in said, prompt
        assert "never a billing or service period's dates or the due date" in said, prompt
    sha = "ab" * 32
    kept = paths.private_dir() / ".cache" / "model_reading" / f"{sha}-qwen3.5-9b-v1.json"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(json.dumps({"invoice_number": "6618002945"}), encoding="utf-8")
    monkeypatch.setattr(inference, "read_header", lambda coder, images: {"invoice_number": "30417"})
    coder = SimpleNamespace(_prepare_local=lambda: "qwen3.5-9b", profile=SimpleNamespace(supports_vision=True))
    assert InvoicePipeline._model_reading(SimpleNamespace(coder=coder), SAMPLE, sha) == {"invoice_number": "30417"}
