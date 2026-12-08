"""Settings → Reading, the reading banner and OvisOCR2's line on the review screen (ap_coder/web), with a faked reading
status and page reader: nothing to choose, every reader's state shown, the self-test run again in the background,
cloud services only in a developer build, and the invoice's own state with OvisOCR2."""

import html
import json
import re
import time

import pytest

from ap_coder.ai import local_llm, page_reader, page_worker, reading
from ap_coder.ai.reading import ReaderLine, ReadingStatus
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.web.pages import settings_reading
from ap_coder.web.pages.settings import TAB_KEYS
from tests.conftest import ROOT, SAMPLES, fill_from
from tests.web.test_web_invoice import form_of
from tests.webclient import follow, post, web_settings

STEM = "harbourview_NS_HST_HPS-2026-0347"
REAL_FETCH = local_llm._fetch_json  # conftest replaces it for every test: the backup servers' tests ask stand-ins
MODEL = "ath-maas_ovisocr2"
# (JD Edwards E1 hidden: D-52; Getting started: D-427)
TAB_NAMES = ["Review", "Getting started", "Reading", "Automation", "Data & backups", "About"]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AP_ENV_FILE", str(tmp_path / "private" / ".env"))
    return Store(tmp_path / "private" / "ap_coder.db")


def _reader_status(state="downloaded", model=MODEL):
    return page_reader.ReaderStatus(reachable=state != "down", lm_studio=state != "down", model=model,
                                    document_reader=bool(model), state=state, candidates=[model] if model else [],
                                    note="" if model else page_reader.NOT_DOWNLOADED)  # fmt: skip


def working(**changes) -> ReadingStatus:
    """Every reader working, OvisOCR2 found and trusted."""
    status = ReadingStatus(
        readers=[
            ReaderLine("PDF text layer", "ok", "reads a digital PDF's own text"),
            ReaderLine("OCR (two engines)", "ok", "reads scans and photos"),
            ReaderLine("Page reader (OvisOCR2)", "ok", "reads every page as a second reader"),
            ReaderLine("Rule reader", "ok", "finds each field by its label"),
        ],
        page_reader_model=MODEL, page_reader_ready=True, self_test="passed",
        self_test_detail="read 9 of 9 fields right on 2026-10-10", queue=3, eta_minutes=12.0,
        figures_agree=0.97, figures_count=120, lm_studio=True,
    )  # fmt: skip
    for name, value in changes.items():
        setattr(status, name, value)
    return status


def broken(**changes) -> ReadingStatus:
    """LM Studio answers but has no OvisOCR2: the page reader can't read, the banner says so."""
    status = ReadingStatus(
        readers=[
            ReaderLine("PDF text layer", "ok", "reads a digital PDF's own text"),
            ReaderLine("OCR (two engines)", "warn", "one engine only: run the launcher again"),
            ReaderLine("Page reader (OvisOCR2)", "off", "OvisOCR2 isn't in LM Studio: copy its two files from IT"),
        ],
        page_reader_model="", page_reader_ready=False, self_test="no model", queue=4, lm_studio=True,
        banner="OvisOCR2 isn't in LM Studio: invoices wait for it and need a person to approve them.",
    )  # fmt: skip
    for name, value in changes.items():
        setattr(status, name, value)
    return status


@pytest.fixture
def status(monkeypatch):
    """The reading status the pages see: set ``status.now`` (a ReadingStatus, or an exception to raise)."""

    class Holder:
        now: object = working()
        asked: list = []

    def fake(settings, store, *, use_cache=True):
        Holder.asked.append(use_cache)
        if isinstance(Holder.now, Exception):
            raise Holder.now
        return Holder.now

    monkeypatch.setattr(reading, "reading_status", fake)
    monkeypatch.setattr(page_reader, "reader_status", lambda settings, use_cache=True: _reader_status())
    monkeypatch.setattr(page_reader, "lm_studio_models", lambda settings, use_cache=True: [])
    monkeypatch.setattr(page_reader, "page_seconds_estimate", lambda settings, model=None: 180.0)
    return Holder


@pytest.fixture
def tested(monkeypatch):
    """OvisOCR2's self-test reads every field right."""

    def run(settings, model=None, on_page=None):
        for number in (1, 2):
            if on_page:
                on_page(number, 2)
        rows = [
            {"field": "invoice_number", "expected": "NW-2026-0912", "read": "NW-2026-0912", "match": True},
            {"field": "grand_total", "expected": "2,457.83", "read": "2,457.83", "match": True},
        ]
        return page_reader.ReaderTest(model=model or MODEL, ok=True, seconds=171.0, rows=rows, fields_right=2,
                                      fields_total=2, when="2026-10-10T09:00")  # fmt: skip

    monkeypatch.setattr(page_reader, "test_reader", run)


def _text(page: str) -> str:
    """A page as its words read (tags dropped, entities decoded)."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


def _self_test_button(page: str) -> str:
    return page.split('action="/settings/reading/self-test"', 1)[1].split("</button>", 1)[0]


def _test_finished(store, seconds=30):
    deadline = time.monotonic() + seconds
    while page_worker.test_under_way(store) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not page_worker.test_under_way(store), "the test never finished"


# --- Settings: the tabs, nothing to choose -------------------------------------------------------------------------


def test_settings_tabs_are_review_getting_started_reading_automation_data_about(client, status):
    page = client.get("/settings").text
    tabs = re.findall(r'href="/settings/(\w+)"[^>]*>(?:<span[^>]*>[^<]*</span>)?\s*([^<]+)<', page)
    assert [key for key, _ in tabs][:6] == ["review", "start", "reading", "automation", "data", "about"]
    assert [html.unescape(name).strip() for _, name in tabs][:6] == TAB_NAMES
    assert sorted(TAB_KEYS) == sorted([*(key for key, _ in tabs[:6]), "jde", "hub"])  # the finance hub (D-103)
    labels = " ".join(name for _, name in tabs)
    assert "AI model" not in labels and "Page reader" not in labels and "Azure" not in labels


def test_every_settings_tab_the_app_names_exists():
    """No message points AP to a Settings tab that is gone ("Settings → AI model", "Settings → Page reader")."""
    named = []
    for path in [
        *(ROOT / "ap_coder").rglob("*.py"),
        *(ROOT / "ap_coder").rglob("*.html"),
        *(ROOT / "scripts").rglob("*.py"),
    ]:
        source = re.sub(r"\"\s*\n\s*(f?)\"", "", path.read_text(encoding="utf-8"))  # strings split over lines
        named += [
            (path.name, m.group(1)) for m in re.finditer(r"Settings (?:→|->|>|&rarr;) ([A-Za-z&][\w &;]*)", source)
        ]
    assert named
    wrong = [
        (name, tab)
        for name, tab in named
        if not any(tab.startswith(t) or t.startswith(tab) for t in TAB_NAMES)
        and not tab.startswith(("JD", "Data &amp;", "Finance hub"))
    ]  # (JD Edwards E1: hidden, D-52)
    assert not wrong, wrong


def test_there_is_nothing_to_choose_about_reading(client, status):
    page = client.get("/settings/reading").text
    for gone in ("pr_mode", "pr_scope", "pr_model", "pr_base_url", "llm_provider", "llm_model", "llm_vision",
                 "llm_base_url"):  # fmt: skip
        assert f'name="{gone}"' not in page, gone
    text = _text(page)
    assert "page images" not in text and "When it reads" not in text and "Which invoices" not in text
    assert "linked" not in text.lower()  # it is a self-test now


def test_a_developer_build_shows_cloud_services_inside_reading(client, status, monkeypatch):
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    text = _text(client.get("/settings/reading").text)
    assert "Developer: cloud services" in text and "Document Intelligence endpoint" in text
    assert "The offline build ignores these settings" in text


# --- Settings → Reading ---------------------------------------------------------------------------------------------


def test_reading_tab_when_every_reader_works(client, status):
    page = client.get("/settings/reading").text
    text = _text(page)
    assert "How AP Coder reads every invoice" in text and "OvisOCR2 reads every page too" in text
    for name in ("PDF text layer", "OCR (two engines)", "Page reader (OvisOCR2)", "Rule reader"):
        assert name in text, name
    assert "Working" in text and "Not working" not in text
    assert "Found in LM Studio" in text and MODEL in text and "Self-test passed" in text
    assert "read 9 of 9 fields right" in text
    assert "3 invoices waiting" in text and "about 12 minutes" in text
    assert "read 97% of figures the same as the PDF's own text (120 figures)" in text
    assert " disabled" not in _self_test_button(page)
    assert "LM Studio is running" in text and "OvisOCR2 is in LM Studio" in text
    assert "Self-test passed (automatic)" in text and "Chat model for GL suggestions (optional)" in text


def test_the_page_readers_model_name_is_in_the_pages_own_ink_beside_its_pill(client, status):
    status.now = working(page_reader_model="made-up_ovisocr2-q4")
    lm = client.get("/settings/reading").text.split('class="st-lm"', 1)[1].split("</div>", 1)[0]
    assert re.search(r'class="muted">\s*made-up_ovisocr2-q4', lm) is None  # not greyed as if it were off (B-3696)
    assert "Found in LM Studio made-up_ovisocr2-q4" in _text(lm)  # the order the release job's stand-in checks


def _above_for_it(client) -> str:
    return client.get("/settings/reading").text.split('id="for-it"', 1)[0]


def test_an_ocr_reader_that_needs_a_look_is_said_above_the_for_it_fold(client, status):
    lines = [ReaderLine(reading.OCR, "warn", "Scans and photos: one OCR model only (a made-up reason).")]
    status.now = working(readers=lines)
    head = _above_for_it(client)
    note = head.split('id="ocr-note"', 1)[1].split("</div></div>", 1)[0]
    assert 'role="status"' in head.split('id="ocr-note"', 1)[0][-80:]
    said = _text(note)
    assert "OCR (scans and photos): needs a look." in said and "one OCR model only (a made-up reason)" in said
    assert "<th>Reader</th>" not in head  # the readers table stays folded (B-506)
    assert head.index('id="ocr-note"') > head.index('id="reading"')  # right after the LM Studio card (B-3696)


def test_ocr_that_works_adds_nothing_above_the_for_it_fold(client, status):
    status.now = working()
    assert 'id="ocr-note"' not in _above_for_it(client)


def test_no_ocr_is_said_above_the_fold_as_the_server_has_it():
    lines = [ReaderLine(reading.OCR, "off", "Not installed: scans and photos can't be read on this computer.")]
    assert settings_reading.ocr_note(working(readers=lines)) == {
        "label": "Not working",
        "detail": "Not installed: scans and photos can't be read on this computer.",
    }
    on_server = settings_reading.ocr_note(working(readers=lines), server=True)
    assert on_server["detail"] == "Not installed: scans and photos can't be read on the server."
    assert settings_reading.ocr_note(working(readers=[])) is None  # no OCR row: nothing said


def test_reading_tab_when_ovisocr2_is_missing(client, status, monkeypatch):
    status.now = broken()
    monkeypatch.setattr(page_reader, "reader_status", lambda settings, use_cache=True: _reader_status("missing", ""))
    page = client.get("/settings/reading").text
    text = _text(page)
    assert "Not working" in text and "Needs a look" in text and "Not in LM Studio" in text
    assert "No self-test: OvisOCR2 isn't in LM Studio" in text
    assert " disabled" in _self_test_button(page)
    assert "ATH-MaaS_OvisOCR2-GGUF" in text and "nothing is downloaded" in text  # copied in, never downloaded
    assert "4 invoices waiting" in text


def test_reading_tab_when_lm_studio_is_not_running(client, status, monkeypatch):
    status.now = broken(page_reader_model="", readers=[], lm_studio=False)
    monkeypatch.setattr(page_reader, "reader_status", lambda settings, use_cache=True: _reader_status("down", ""))
    monkeypatch.setattr(page_reader, "lm_studio_models", lambda settings, use_cache=True: None)
    text = _text(client.get("/settings/reading").text)
    assert "IT team installs it" in text and "Start server" in text and "lmstudio.ai" not in text
    assert "start LM Studio first to check" in text
    assert "LM Studio isn't answering" in text
    assert "ATH-MaaS_OvisOCR2-GGUF" not in text  # the copy-in note waits until LM Studio can be asked


def test_reading_tab_when_the_status_cannot_be_read(client, status):
    status.now = RuntimeError("database locked")
    page = client.get("/settings/reading")
    assert page.status_code == 200 and "couldn't check the readers just now" in _text(page.text)
    for key in TAB_KEYS:  # the rest of Settings still works
        assert client.get(f"/settings/{key}").status_code == 200


def test_check_again_asks_afresh(client, status):
    client.get("/settings/reading")
    status.asked.clear()
    follow(client, post(client, "/settings/reading/check"))
    assert False in status.asked  # not from the cache


def test_check_again_looks_up_again_a_model_servers_name_that_resolved_to_nothing(client, status, monkeypatch):
    """A name that resolved to nothing is kept UNRESOLVED_SECONDS (B-3050); Check again asks afresh, so a Mac Studio
    switched on is found at once, not after those 10 s (B-3053)."""
    import socket

    from ap_coder.core import config

    real, asked = socket.getaddrinfo, []

    def getaddrinfo(host, *args, **kwargs):
        if host != "studio.local":
            return real(host, *args, **kwargs)
        asked.append(host)
        raise OSError("no such name")

    monkeypatch.setattr(config.socket, "getaddrinfo", getaddrinfo)
    config.forget_resolved()
    for _ in range(2):  # the settings read twice: one lookup, kept
        config.normalise_base_url("http://studio.local:1234/v1")
    assert asked == ["studio.local"]
    follow(client, post(client, "/settings/reading/check"))
    config.normalise_base_url("http://studio.local:1234/v1")
    assert asked == ["studio.local"] * 2
    config.forget_resolved()


def test_the_self_test_runs_in_the_background_and_its_result_is_kept(client, store, status, tested):
    page = follow(client, post(client, "/settings/reading/self-test"))
    assert f"Self-test of {MODEL} started in the background (about 6 minutes)" in _text(page)
    _test_finished(store)  # in the background: the page needn't stay open for it
    saved = json.loads(store.get_setting("page_reader_test"))["models"][MODEL]
    assert saved["ok"] and saved["fields_right"] == 2 and saved["model"] == MODEL
    assert "page_reader_tested" in [e["action"] for e in store.events()]
    assert "What it read on the test invoice (Read 2 of 2 fields" in _text(client.get("/settings/reading").text)


def test_a_self_test_under_way_shows_its_progress_and_isnt_started_twice(client, store, status, monkeypatch):
    """The self-test runs in the background: the tab says since when and how many pages are read; the button waits."""
    import threading

    release, started = threading.Event(), threading.Event()

    def slow(settings, model=None, on_page=None):
        on_page(1, 2)
        on_page(2, 2)
        started.set()
        release.wait(30)
        return page_reader.ReaderTest(model=model, ok=True, seconds=1157.0, rows=[], fields_right=9, fields_total=9,
                                      when="2026-10-10T22:27")  # fmt: skip

    monkeypatch.setattr(page_reader, "test_reader", slow)
    follow(client, post(client, "/settings/reading/self-test"))
    try:
        assert started.wait(30)
        page = client.get("/settings/reading").text  # the page opened again (or another browser)
        text = _text(page)
        assert f"Self-test of {MODEL} … started " in text and "1 of 2 pages read" in text
        assert "close the browser" in text
        assert " disabled" in _self_test_button(page)
        answer = post(client, "/settings/reading/self-test").json()
        assert "already running" in answer["toast"]["text"]
    finally:
        release.set()
    _test_finished(store)
    assert page_worker.saved_test(store, MODEL)["ok"]


def test_the_self_test_table_shows_each_value_as_text(client, store, status):
    rows = [{"field": "invoice_number", "expected": "NW-2026-0912", "read": "NW-2026-0912", "match": True},
            {"field": "tax_total", "expected": 2072.85, "read": None, "match": False},
            {"field": "grand_total", "expected": 18017.85, "read": 18017.85, "match": True}]  # fmt: skip
    page_worker.save_test(store, {"model": MODEL, "ok": False, "fields_right": 2, "fields_total": 3, "rows": rows})
    page = client.get("/settings/reading").text
    table = page.split("On the invoice", 1)[1].split("</table>", 1)[0]
    cells = [_text(c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", table, re.S)]
    assert "2072.85" in cells and "18017.85" in cells and "None" not in cells


def test_the_wait_for_the_self_test_is_per_page_times_its_pages(monkeypatch):
    asked = []

    def estimate(settings, model=None):
        asked.append(model)
        return speeds[model]

    speeds = {MODEL: 90.0, "fast": 2.0, "new": None}
    monkeypatch.setattr(page_reader, "page_seconds_estimate", estimate)
    assert settings_reading.test_page_count() == 2  # the test invoice's two pages
    assert settings_reading.test_wait(None, MODEL) == "about 3 minutes"  # 90 s a page, two pages
    assert settings_reading.test_wait(None, "fast") == "about 10 seconds"  # never "about 0 min"
    assert settings_reading.test_wait(None, "new") == "about 10–20 minutes on a laptop without a graphics card"
    assert asked == [MODEL, "fast", "new"]  # the model being tested, not whichever read last


def test_setup_steps_follow_the_one_way_of_reading():
    setup_steps = settings_reading.setup_steps
    steps = {label: (state, detail) for state, label, detail in setup_steps(working(), True, (True, "LM Studio · q"))}
    assert [s for s, _ in steps.values()] == ["ok", "ok", "ok", "ok"]
    assert steps["OvisOCR2 is in LM Studio"][1] == f"found: {MODEL}"
    steps = {label: (state, detail) for state, label, detail in setup_steps(broken(), False, (False, ""))}
    assert steps["LM Studio is running"][0] == "todo"
    assert "start LM Studio first" in steps["OvisOCR2 is in LM Studio"][1]
    assert steps["Self-test passed (automatic)"] == ("todo", "runs by itself once OvisOCR2 is found")
    assert steps["Chat model for GL suggestions (optional)"][0] == "opt"  # optional, never a to-do
    failed = setup_steps(working(self_test="failed"), True, (False, ""))
    assert failed[2][0] == "bad" and "Run the self-test again" in failed[2][2]


# --- The banner on the working pages --------------------------------------------------------------------------------


BANNER = '<div class="banner warn"'


def test_the_banner_shows_on_the_process_page_from_the_cache(client, status):
    status.now = broken()
    status.asked.clear()
    page = client.get("/process").text
    assert BANNER in page and "OvisOCR2 isn't in LM Studio: invoices wait for it" in _text(page)
    assert status.asked and all(status.asked)  # from the cache: cheap


def test_the_banner_shows_on_the_review_queue_with_a_link_to_settings(client, store, status, demo_template):

    fill_from(store, demo_template)
    status.now = broken()
    page = client.get("/review").text
    banner = page.split(BANNER, 1)[1].split("</div>", 1)[0]
    assert "OvisOCR2 isn't in LM Studio" in _text(banner) and "Open Settings → Reading" in _text(banner)
    assert 'href="/settings/reading"' in banner


def test_no_banner_when_every_reader_works_or_the_status_fails(client, status):
    assert BANNER not in client.get("/process").text
    status.now = RuntimeError("no status")
    page = client.get("/process")
    assert page.status_code == 200 and BANNER not in page.text  # never breaks the page


def test_the_banner_is_not_on_other_pages(client, status):
    status.now = broken()
    assert BANNER not in client.get("/spend").text


# --- OvisOCR2's line on the review screen ---------------------------------------------------------------------------


def _invoice(store, queued=True):
    """One sample invoice processed, in OvisOCR2's queue (``queued``) or not."""
    from ap_coder.ai.page_worker import TEST_KEY
    from ap_coder.ai.pipeline import InvoicePipeline

    load_sample_setup(store)
    store.set_setting(TEST_KEY, json.dumps({"model": MODEL, "ok": True, "fields_right": 9, "fields_total": 9}))
    settings = web_settings()
    result = InvoicePipeline(settings, store.reference_data(), store=store).process(SAMPLES / f"{STEM}.pdf")
    assert result.ok, result.error
    with store._conn() as conn:  # however the pipeline queued it, the test says
        conn.execute("DELETE FROM page_reads WHERE invoice_id = ?", (result.invoice_id,))
    if queued:
        store.queue_page_read(result.invoice_id, "new invoice")
    return result.invoice_id, settings


def _reader_line(client, invoice_id) -> str:
    return _text(client.get(f"/review/{invoice_id}/reader").json()["html"])


def test_waiting_for_ovisocr2_says_how_many_are_ahead_and_how_long(client, store, status):
    invoice_id, _ = _invoice(store)
    for other in (901, 902):  # queued after it
        store.queue_page_read(other, "new invoice")
    with store._conn() as conn:
        conn.execute("UPDATE page_reads SET created_at = '2999-01-01T00:00:00' WHERE invoice_id IN (901, 902)")
    page = client.get(f"/review/{invoice_id}").text
    shown = _text(page)
    assert "Waiting for OvisOCR2: it's next, about 4 minutes." in shown  # 12 minutes for 3: a third of it
    assert "can't be approved without a person until OvisOCR2 has read it" in shown
    assert f"/review/{invoice_id}/read-pages" not in page  # nothing to ask for

    store.queue_page_read(900, "asked", requested_by="clerk@example.com")  # a person's request goes first (D-171)
    assert "Waiting for OvisOCR2: 1 invoice ahead, about 8 minutes." in _reader_line(client, invoice_id)


def test_when_ovisocr2_isnt_running_the_invoice_says_so(client, store, status):
    status.now = broken()
    invoice_id, _ = _invoice(store)
    shown = _text(client.get(f"/review/{invoice_id}").text)
    assert "OvisOCR2 isn't running: see Settings → Reading." in shown
    assert "can't be approved without a person until OvisOCR2 has read it" in shown


def test_a_model_address_the_offline_build_does_not_contact_is_said_on_an_invoice_not_lm_studio_isnt_running(
    client, store, status
):
    """The banner, which says why, gave way on an invoice to "LM Studio isn't running: a person approves it", for an
    address this offline build never contacts (B-3592)."""
    said = local_llm.refused_said("8.8.4.4:1234 is not on this computer or the office network: this offline build "
                                  "does not contact it (AP_ALLOW_INTERNET=1 allows it)")  # fmt: skip
    status.now = broken(lm_studio=False, refused=said, banner=reading._banner(broken(lm_studio=False, refused=said)))
    invoice_id, _ = _invoice(store)
    page = client.get(f"/review/{invoice_id}").text
    shown = _text(page)
    assert said in shown and "a person approves it" in shown
    assert "LM Studio isn't running" not in shown and "LM Studio isn't running" not in page
    status.now = broken(lm_studio=False, banner=reading._banner(broken(lm_studio=False)))  # not running: as before
    assert "LM Studio isn't running: a person approves it" in _text(client.get(f"/review/{invoice_id}").text)


def test_when_ovisocr2_couldnt_read_it_a_person_decides(client, store, status):
    invoice_id, _ = _invoice(store)
    store.next_page_read(invoice_id)
    store.finish_page_read(invoice_id, "failed", MODEL, 1, 3.0, "LM Studio stopped answering.")
    assert "OvisOCR2 couldn't read it: LM Studio stopped answering; a person decides." in _text(
        client.get(f"/review/{invoice_id}").text
    )


def test_an_invoice_ovisocr2_failed_to_read_can_be_added_again(client, store, status):
    """Cut off by the model server MAX_TRIES times, the invoice leaves the queue as failed, and its message says to
    read it again from the invoice (Add it to OvisOCR2's queue): that button is there."""
    invoice_id, _ = _invoice(store)
    store.next_page_read(invoice_id)
    message = ("the model server cut the reading off 3 times (no answer); read it again from the invoice (Add it to "
               "OvisOCR2's queue) once LM Studio is running with the model loaded")  # fmt: skip
    store.finish_page_read(invoice_id, "failed", MODEL, 0, 3.0, message, tries=3)
    page = client.get(f"/review/{invoice_id}").text
    assert "OvisOCR2 couldn't read it" in _text(page) and f"/review/{invoice_id}/read-pages" in page
    post(client, f"/review/{invoice_id}/read-pages")
    assert store.page_read(invoice_id)["status"] == "waiting" and store.page_read(invoice_id)["tries"] == 0
    assert "Waiting for OvisOCR2" in _reader_line(client, invoice_id)


def test_a_reading_that_arrives_while_the_invoice_is_open_is_shown(client, store, status, monkeypatch):
    invoice_id, settings = _invoice(store)
    transcript = (SAMPLES / f"{STEM}.md").read_text(encoding="utf-8")

    def read(settings, path, model=None, on_page=None, should_stop=None):
        return page_reader.PageReading(model=MODEL, pages=[transcript], seconds=[120.0], page_count=1)

    monkeypatch.setattr(page_reader, "read_document", read)
    assert "Waiting for OvisOCR2" in _text(client.get(f"/review/{invoice_id}").text)  # queued: waiting for its turn
    assert client.get(f"/review/{invoice_id}/reader").json()["poll"]  # the page keeps looking

    outcome = page_worker.read_one(settings, store)  # the background thread's work
    assert outcome.updated, outcome
    progress = client.get(f"/review/{invoice_id}/reader").json()
    # the reading is over (the screen still asks: who else has it open, whether it is out of date, D-184)
    assert progress["state"] not in ("waiting", "reading") and progress.get("reading", progress["poll"]) is False
    shown = _text(client.get(f"/review/{invoice_id}").text)
    assert "OvisOCR2 read this invoice: " in shown and " fields agree" in shown
    assert "figures on the page read the same" in shown
    assert "can't be approved without a person" not in shown


def test_an_edit_made_as_the_reading_arrives_is_kept(client, store, status):
    """The reading lands in the store after the reviewer started editing: the edit is kept, not wiped by the fields
    being drawn from the reading, and the screen offers to start over from the reading."""
    invoice_id, _ = _invoice(store)
    inv = store.get_invoice(invoice_id)
    from tests.web.test_web_invoice import check

    check(client, invoice_id, form_of(store, invoice_id, invoice_number="CORRECTED-123"))
    read = dict(inv["ai_output"], po_number="PO-FROM-THE-READER")
    assert store.replace_proposal(invoice_id, read, inv["validation"], None,
                                  meta={"page_reader": {"model": MODEL, "at": "2026-10-10T12:00:00"}})  # fmt: skip
    page = client.get(f"/review/{invoice_id}").text
    assert 'value="CORRECTED-123"' in page
    assert "your edits are kept" in _text(page) and f"/review/{invoice_id}/start-over" in page


def test_agreement_line_counts_every_field_compared():
    from ap_coder.web.invoice_reading import agreement_line

    line = agreement_line({"agree": ["a", "b", "c"], "differ": ["d"], "only": ["e"], "seconds": 90})
    assert line == ("OvisOCR2 read this invoice: 3 of 5 fields agree (1 read differently, marked Check; 1 found only "
                    "by OvisOCR2) · 1.5 min")  # fmt: skip


def test_check_again_and_load_ask_lm_studio_to_load_a_model_that_failed_before(client, status, monkeypatch):
    """A page reader LM Studio couldn't load is not asked again for half an hour, so as not to ask before every page;
    a person pressing Check again (once they freed memory) or Load is asking now: the failure is forgotten."""
    monkeypatch.setitem(page_reader._load_failures, MODEL, (time.monotonic(), "Not enough memory"))
    follow(client, post(client, "/settings/reading/check"))
    assert MODEL not in page_reader._load_failures
    monkeypatch.setitem(page_reader._load_failures, MODEL, (time.monotonic(), "Not enough memory"))
    monkeypatch.setattr(page_reader, "load_model", lambda settings, model: dict(page_reader._load_failures).get(model,
                        ("", ""))[1])  # fmt: skip
    assert post(client, "/settings/reading/load-model", {"model": MODEL}).status_code == 200


# --- The backup model servers (D-180) --------------------------------------------------------------------------------


@pytest.fixture
def two_servers(monkeypatch):
    """The model server and its backup (stand-ins on 127.0.0.1), the same models on both, asked for real."""
    from ap_coder.ai import local_llm
    from ap_coder.bench.fake_model import READER, FakeModel

    monkeypatch.setattr(local_llm, "_fetch_json", REAL_FETCH)
    local_llm.forget_status()
    local_llm.forget_failovers()
    models = ["gemma-4-12b-it", READER]
    with FakeModel(models=models) as primary, FakeModel(models=models) as backup:
        yield primary, backup
    local_llm.forget_status()
    local_llm.forget_failovers()


def test_with_a_backup_the_reading_tab_says_which_model_server_answers_and_how(store, status, two_servers):
    from dataclasses import replace

    from ap_coder.ai import local_llm
    from tests.webclient import client_for

    primary, backup = two_servers
    s = web_settings()
    settings = replace(s, llm=replace(s.llm, provider="local", base_url=primary.base_url, backup_url=backup.base_url))
    client = client_for(store, settings)
    page = _text(client.get("/settings/reading").text)
    assert "Model servers" in page and primary.base_url in page and backup.base_url in page
    assert "The calls go to " + primary.base_url in page and "Standing by" in page
    breaker = local_llm.chat_failover(settings.llm)
    for _ in range(local_llm.FAILOVER_FAILURES):
        breaker.failed(primary.base_url, "not answering")
    follow(client, post(client, "/settings/reading/check"))  # each one asked a one-word question
    page = _text(client.get("/settings/reading").text)
    assert "The calls go to the backup " + backup.base_url in page and "not answering" in page
    assert page.count("answered in") >= 2  # both answer: the primary came back meanwhile, its probe says so


def test_without_a_backup_the_reading_tab_shows_only_the_form_for_one(client, status):
    page = _text(client.get("/settings/reading").text)
    assert "Model servers" not in page and "Backup model servers" in page


def test_a_backup_address_is_saved_only_on_the_company_network_and_never_the_main_server(
    client, store, status, tmp_path, monkeypatch
):
    from ap_coder.core.envfile import read_env

    env = tmp_path / "private" / ".env"
    refused = post(client, "/settings/reading/servers", {"chat_backup": "8.8.8.8:1234"})
    assert refused.status_code == 400 and "offline build" in refused.json()["error"]
    itself = post(client, "/settings/reading/servers", {"chat_backup": "127.0.0.1:1234"})  # the main one
    assert itself.status_code == 400 and "main server itself" in itself.json()["error"]
    assert "AP_LLM_BACKUP_URL" not in read_env(env)
    saved = post(client, "/settings/reading/servers", {"chat_backup": "192.168.1.40:1234/v1/chat/completions"})
    assert saved.status_code == 200 and read_env(env)["AP_LLM_BACKUP_URL"] == "http://192.168.1.40:1234/v1"
    assert any(e["action"] == "settings_changed" for e in store.events())
    # One the server's own settings give (server.json, which win over the .env) is shown, and left as it is.
    monkeypatch.setenv("AP_PAGE_READER_BACKUP_URL", "http://192.168.1.41:8081/v1")
    page = client.get("/settings/reading").text
    assert "server.json" in page and "192.168.1.41:8081" in page
    post(client, "/settings/reading/servers", {"chat_backup": "192.168.1.40:1234", "pages_backup": "192.168.1.99"})
    assert "AP_PAGE_READER_BACKUP_URL" not in read_env(env)
    cleared = post(client, "/settings/reading/servers", {"chat_backup": ""})
    assert cleared.status_code == 200 and read_env(env).get("AP_LLM_BACKUP_URL", "") == ""


def test_a_backup_address_with_an_invisible_control_character_is_refused_and_nothing_is_saved(
    client, store, status, tmp_path
):
    """A NUL pasted with an address was written to the .env, and then every page and every start stopped (B-3561)."""
    from ap_coder.core.envfile import read_env
    from ap_coder.web.pages import settings as settings_page

    env = tmp_path / "private" / ".env"
    answer = post(client, "/settings/reading/servers", {"chat_backup": "http://zq\x00k:1234",
                                                         "pages_backup": "192.168.1.99"})  # fmt: skip
    assert answer.status_code == 400 and "invisible character" in answer.json()["error"]
    assert answer.json()["error"].startswith("The chat model's backup server")
    assert read_env(env) == {} and not any(e["action"] == "settings_changed" for e in store.events())
    assert client.get("/settings/reading").status_code == 200
    with pytest.raises(ValueError, match="invisible character"):  # every Settings form's way to the .env
        settings_page.save_env(store, {"AZURE_OPENAI_DEPLOYMENT": "made\x1bup"})
    assert read_env(env) == {} and not any(e["action"] == "settings_changed" for e in store.events())


def test_a_model_address_the_offline_build_refuses_is_said_on_settings_and_add_invoices_not_start_lm_studio(
    client, status, monkeypatch
):
    """Its address in the .env on the internet: Settings → Reading and Add invoices said LM Studio wasn't running and
    to start it, though it was never asked (B-3565)."""
    said = local_llm.refused_said("8.8.4.4:1234 is not on this computer or the office network: this offline build "
                                  "does not contact it (AP_ALLOW_INTERNET=1 allows it)")  # fmt: skip
    status.now = broken(lm_studio=False, refused=said, banner=reading._banner(broken(lm_studio=False, refused=said)))
    down = _reader_status("down", model="")
    down.note = down.refused = said
    monkeypatch.setattr(page_reader, "reader_status", lambda settings, use_cache=True: down)
    monkeypatch.setattr(page_reader, "lm_studio_models", lambda settings, use_cache=True: None)
    page = _text(client.get("/settings/reading").text)
    assert said in page and "LM Studio: address not contacted" in page
    for phrase in ("LM Studio: not running", "isn't answering", "Start server"):
        assert phrase not in page, page[max(page.find(phrase) - 300, 0) : page.find(phrase) + 100]
    shown = _text(client.get("/process").text)
    assert "does not contact it" in shown and "AP_LLM_BASE_URL in the .env" in shown
    assert "LM Studio isn't running" not in shown and "Start server" not in shown
    checked = _text(follow(client, post(client, "/settings/reading/check")))
    assert "Checked again just now: 8.8.4.4:1234 is not on this computer" in checked
    assert "still isn't running" not in checked


def test_a_chat_model_not_trusted_yet_is_said_on_the_reviewer_s_card(client, status, monkeypatch):
    """D-180: a chat model other than the one AP Coder was qualified with: the person sees why the AI reviewer waits."""
    why = "the chat model is now qwen/qwen3.5-9b, not gemma-4-12b-it, which AP Coder was qualified with"
    monkeypatch.setattr(page_worker, "chat_untrusted", lambda settings, store: why)
    page = _text(client.get("/settings/reading").text)
    assert "The AI reviewer waits: " + why in page and "no invoice is approved without a person" in page


def test_the_developer_azure_test_judges_the_taxes_as_the_doctor_does(tmp_path, monkeypatch):
    """B-3616: the developer build's Azure test ran the doctor's checks without the taxes JD Edwards posts itself from
    the voucher's pay item, so on a folder set up for JD Edwards it said the GST and HST "will error" where the
    doctor passes them."""
    from ap_coder.bench import jde_exports
    from ap_coder.ops import chart_cmd, doctor
    from ap_coder.web.core import first_run
    from tests.webclient import client_for

    monkeypatch.setenv("AP_ENV_FILE", str(tmp_path / "none.env"))
    store = first_run(tmp_path / "ap_coder.db", server=False)  # set up for JD Edwards keying
    jde_exports.write_all(tmp_path / "jde")
    chart_cmd.import_files(store, tmp_path / "jde" / jde_exports.CHART_FILE, tmp_path / "jde" / jde_exports.UNITS_FILE)
    seen: dict = {}
    monkeypatch.setattr(doctor, "run_checks", lambda settings, reference, **kwargs: seen.update(kwargs) or [])
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    client = client_for(store)
    assert post(client, "/settings/reading/azure-test").json()["ok"] is True
    assert client.app.state.jobs.get(settings_reading.DOCTOR_JOB).wait(60)
    assert seen.get("erp_posts") == doctor.taxes_jde_posts(store) and {"GST", "HST"} <= seen["erp_posts"], seen
