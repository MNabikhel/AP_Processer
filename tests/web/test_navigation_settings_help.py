"""Before the pilot tester starts testing (the bug log, Sweep 4, "Before testing: navigation, settings and help"):
the menu fits a laptop, the getting-started checklist counts what it shows, Settings opens on what a tester changes,
Help is grouped by what the tester does, and nothing in the offline build talks about a cloud it doesn't use."""

from __future__ import annotations

import re
import shutil
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from ap_coder.core.store import Store
from ap_coder.web.app import create_app
from ap_coder.web.pages import PAGES
from ap_coder.web.pages import exports as exports_page
from tests.browser import browser_on
from tests.webclient import PAGE, web_settings

# The Simple menu's names in the whole menu too (D3)
CORE = ["To review", "Add invoices", "Find an invoice", "Exports", "GL accounts & tax", "Settings", "Help"]
MORE = ["Rules", "Manager confirmations", "Month-end", "Sales tax", "Vendor statements", "JD Edwards files",
        "Vendors", "Purchase orders", "What was learned", "Spend", "Insights", "Activity"]  # fmt: skip


@pytest.fixture
def client(store):
    return TestClient(create_app(web_settings(), store, start_reader=False), base_url="http://localhost")


@pytest.fixture
def demo_store(demo_db, tmp_path):
    target = tmp_path / "demo" / "ap_coder.db"
    target.parent.mkdir(parents=True)
    shutil.copy(demo_db, target)
    return Store(target)


def _rail(text: str) -> str:
    return text.split('<aside class="rail"', 1)[1].split("</aside>", 1)[0]


# --- The menu (B-502, B-503) ------------------------------------------------------------------------------------------


def test_the_menu_shows_the_seven_core_pages_and_folds_the_rest_under_more(client):
    rail = _rail(client.get("/review").text)
    main, more = rail.split('id="nav-more"', 1)
    more, pinned = more.split("</details>", 1)
    labels = lambda html: re.findall(r'<span class="label">([^<]+)</span>', html)  # noqa: E731
    assert [label.replace("&amp;", "&") for label in labels(main)] == CORE[:5]
    assert [label.replace("&amp;", "&") for label in labels(more)] == ["More", *MORE]
    assert [label.replace("&amp;", "&") for label in labels(pinned)] == CORE[5:]
    assert "<details" in rail and 'id="nav-more" open' not in rail  # folded on a core page
    assert {p.title for p in PAGES} == set(CORE) | set(MORE)


def test_the_more_fold_opens_by_itself_on_one_of_its_pages(client):
    for path in ("/spend", "/activity", "/month-end"):
        rail = _rail(client.get(path).text)
        assert 'id="nav-more" open' in rail, path
        assert 'aria-current="page"' in rail.split('id="nav-more"', 1)[1].split("</details>", 1)[0], path


def _crumbs(text: str) -> list[str]:
    nav = text.split("<nav class='apc-crumbs'", 1)[1].split("</nav>", 1)[0]
    return re.sub(r"<[^>]+>", "|", nav.split(">", 1)[1]).replace("&amp;", "&").replace("/", "").split("|")


def test_the_breadcrumb_is_the_menu_group_and_with_jd_edwards_a_vendor_is_a_supplier(client, store):
    """D3: the breadcrumbs said "Close & compliance", "Master data", "Analytics", groups the menu doesn't have; the
    menu said "Vendors" where JD Edwards files said "Suppliers"."""
    from ap_coder.web import core

    crumbs = lambda path: [c for c in _crumbs(client.get(path).text) if c.strip()]  # noqa: E731
    assert crumbs("/process") == crumbs("/settings") == ["AP Coder"]
    assert crumbs("/month-end") == crumbs("/vendors") == ["AP Coder", "More"]
    labels = lambda html: [x.replace("&amp;", "&") for x in re.findall(r'<span class="label">([^<]+)</span>', html)]  # noqa: E731
    assert "Vendors" in labels(_rail(client.get("/review").text))
    store.set_setting(core.SHOW_JDE, "1")
    shown = labels(_rail(client.get("/review").text))
    assert {"Suppliers", "Supplier statements", "To key into JDE"} <= set(shown) and "Vendors" not in shown
    assert "<title>Suppliers · AP Coder</title>" in client.get("/vendors").text
    store.set_setting(core.SCREENS, core.SIMPLE)
    assert crumbs("/jde-files") == crumbs("/vendors") == ["AP Coder", "Setup"]
    assert crumbs("/process") == ["AP Coder"]


def test_with_jd_edwards_words_no_text_on_the_suppliers_or_statements_page_says_vendor(demo_store):
    """With JD Edwards' words the Suppliers page still said "Vendors who bill on a regular rhythm" and, in its notes,
    paragraphs, pills and a supplier's own section, "vendor"; so did Supplier statements (B-3571)."""
    from ap_coder.web import core

    store = demo_store
    client = TestClient(create_app(web_settings(), store, start_reader=False), base_url="http://localhost")
    key = store.vendor_key_for(store.list_invoices()[0]["vendor_name"])
    store.set_setting(core.SHOW_JDE, "1")
    for path in ("/vendors", "/vendors/" + quote(key, safe=""), "/statements"):
        answer = client.get(path)
        assert answer.status_code == 200, path  # (the supplier's own page itself, not its "not in AP Coder")
        page = answer.text
        # (the import's own report names a file's columns as an ERP's export heads them, "Vendor ID": not page words)
        page = re.sub(r'<div class="imp-report">.*?Download a blank template.*?</div>', " ", page, flags=re.S)
        shown = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S))
        shown += " ".join(re.findall(r'(?:title|placeholder|aria-label)="([^"]*)"', page))
        said = [shown[max(m.start() - 60, 0) : m.end() + 40] for m in re.finditer(r"\b[Vv]endors?\b", shown)]
        assert said == [], (path, said)


def test_with_jd_edwards_words_the_pages_say_supplier_and_vendor_without_them(demo_store):
    """D3, finished (D-252): with JD Edwards shown (and in Simple screens) the menu said Suppliers, but the queue's
    column and search box, the Suppliers page's own labels, the review screen's vendor box, the setup checklist and
    Help still said vendor. One helper says the word (``core.our_words``); without JD Edwards, "vendor" as before."""
    from ap_coder.web import core

    store = demo_store
    client = TestClient(create_app(web_settings(), store, start_reader=False), base_url="http://localhost")
    invoice = store.list_invoices()[0]["id"]

    def pages() -> str:
        return "".join(client.get(path).text for path in ("/review", "/vendors", f"/review/{invoice}",
                                                          "/settings/start"))  # (the checklist: D-427)  # fmt: skip

    said = [
        "Search {} or invoice #",
        "<span>{}</span>",
        "Load {}s from CSV or Excel",
        "Search {}s",
        "Start typing to pick from the {} list",
        "Add to the {} list",
        "Add new {}…",
        "{} PDF</span>",  # how the invoice came in, beside the page
        "{} master<span",  # the setup checklist's step (its key in step_links stays "Vendor master")
    ]
    before = pages()
    for words in said:
        assert words.format("vendor") in before or words.format("Vendor") in before, words
    assert "data-supplier" not in before
    store.set_setting(core.SHOW_JDE, "1")
    after = pages()
    for words in said:
        assert words.format("supplier") in after or words.format("Supplier") in after, words
        assert words.format("vendor") not in after and words.format("Vendor") not in after, words
    assert "data-supplier" in after  # the review screen's own lines say it too (app.js ourWords)
    assert 'href="/vendors' in after and 'class="vendor-link"' in after  # addresses and the code's names kept
    plain = client.get("/help").text
    assert "supplier" in plain and not re.search(r"\b[Vv]endors?\b", re.sub(r"<[^>]+>", " ", plain)), re.findall(
        r".{40}\b[Vv]endors?\b.{40}", re.sub(r"<[^>]+>", " ", plain)
    )[:5]


@pytest.fixture
def browser(chromium, demo_store):
    with browser_on(chromium, create_app(web_settings(), demo_store, start_reader=False)) as opened:
        yield opened


def _visible_in_window(page, selector: str) -> bool:
    """The element is inside the window and nothing (the menu's footer) is drawn over its middle."""
    return page.evaluate(
        """(sel) => { const el = document.querySelector(sel); const r = el.getBoundingClientRect();
           if (r.bottom > innerHeight || r.top < 0) return false;
           const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
           return !!hit && (hit === el || el.contains(hit)); }""",
        selector,
    )


@pytest.mark.parametrize("height", [768, 650])
def test_in_a_browser_settings_and_help_are_on_screen_on_a_laptop(browser, height):
    """At 1366 x 768 the menu scrolled under its sticky footer: Settings and Help were below the window (A2)."""
    chromium, base = browser
    page = chromium.new_page(viewport={"width": 1366, "height": height})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/review")
    for href in ("/settings", "/help"):
        assert _visible_in_window(page, f'.rail a[href="{href}"]'), (height, href)
    page.click("#nav-more > summary")  # opened: still on screen, the core pages scroll above them
    for href in ("/settings", "/help"):
        assert _visible_in_window(page, f'.rail a[href="{href}"]'), (height, href)
    page.close()
    assert errors == []


def test_in_a_browser_the_more_fold_is_remembered(browser):
    chromium, base = browser
    page = chromium.new_page(viewport={"width": 1366, "height": 768})
    page.goto(base + "/review")
    assert not page.evaluate("document.getElementById('nav-more').open")
    page.click("#nav-more > summary")
    page.goto(base + "/exports")
    assert page.evaluate("document.getElementById('nav-more').open")  # opened stays open on the next page
    page.click("#nav-more > summary")
    page.goto(base + "/spend")  # a page under More opens it, without changing what was chosen
    assert page.evaluate("document.getElementById('nav-more').open")
    page.goto(base + "/review")
    assert not page.evaluate("document.getElementById('nav-more').open")
    page.close()


# --- Getting started: LM Studio first, a counter that counts what it shows (B-504, B-505) ----------------------------


def _step_rows(html: str) -> list[str]:
    return re.findall(r"<div class='apc-step'><span class='dot (\w+)'", html)


def _step_labels(html: str) -> list[str]:
    row = r"<div class='apc-step'><span class='dot \w+' aria-hidden='true'>[^<]*</span>(?:<a [^>]*>)?([^<]+)"
    return re.findall(row, html)


def test_the_welcome_checklist_counts_exactly_the_rows_it_shows_with_lm_studio_first(client):
    page = client.get("/review").text
    card = page.split("Getting started", 1)[1]
    rows = _step_rows(card)
    done = rows.count("ok")
    assert f"aria-label='{done}/{len(rows)}'" in card, rows
    labels = _step_labels(card)
    assert labels[0] == "LM Studio running" and "OvisOCR2" not in labels and "Your province" in labels
    nxt = page.split('class="card next-step"', 1)[1]  # how to start it: the Next step card above (B-529)
    assert "Developer" in nxt and "Start server" in nxt
    assert 'action="/settings/reading/check"' in nxt and "Check again" in nxt


def _getting_started(page: str) -> str:
    return page.split("<h4>Getting started</h4>", 1)[1].split("</section>", 1)[0]


def test_settings_getting_started_counts_the_same_rows(client):
    card = _getting_started(client.get("/settings/start").text)
    rows = _step_rows(card)
    assert f"{rows.count('ok')} of {len(rows)} done" in card
    assert _step_labels(card)[0] == "LM Studio running"


def test_import_invoices_says_lm_studio_is_not_running_in_its_banner_not_in_a_card_too(client):
    """D2: with LM Studio not running, Add invoices said so three times while it said "Ready to read invoices": its
    banner, a big "Next step: Start LM Studio" card and the checklist's first row. The card is left out there (the
    welcome page keeps it); the next step after it shows instead, if any. The checklist, its first row LM Studio, is on
    Settings → Getting started now (D-427)."""
    page = client.get("/process").text
    assert "LM Studio isn&#39;t running" in page  # (the banner)
    nxt = page.split('class="card next-step"', 1)[1].split("</section>", 1)[0] if "card next-step" in page else ""
    assert "Start LM Studio" not in nxt and "Developer tab" not in nxt and "Start server" not in nxt
    assert "Add your name" in nxt  # the next step after it
    card = _getting_started(client.get("/settings/start").text)
    assert _step_rows(card)[0] == "todo" and _step_labels(card)[0] == "LM Studio running"


def test_settings_getting_started_shows_the_checklist_add_invoices_no_longer_does(tmp_path):
    """The getting-started checklist was a card on Add invoices, after the first invoice the only place it showed. It
    is a Settings tab, Getting started (D-427); Add invoices keeps its status, its Next step card and the line saying
    to finish the setup, with a link to the tab."""
    empty = Store(tmp_path / "empty" / "ap_coder.db")
    fresh = TestClient(create_app(web_settings(), empty, start_reader=False), base_url="http://localhost")
    tab = fresh.get("/settings/start")
    assert tab.status_code == 200 and 'href="/settings/start" class="on" aria-current="page"' in tab.text
    card = _getting_started(tab.text)
    rows = _step_rows(card)
    assert rows and f"{rows.count('ok')} of {len(rows)} done" in card and "GL accounts" in _step_labels(card)
    assert 'href="/process"' in card  # (its last row: Process your first invoices, on Add invoices)
    page = fresh.get("/process").text
    assert "<h4>Setup</h4>" not in page and "<h4>Getting started</h4>" not in page and not _step_rows(page)
    assert "Setup not finished" in page and "Finish the setup first (GL accounts)" in page
    assert page.count('href="/settings/start"') == 2  # (beside the status, and the line under Process)
    assert 'class="card next-step"' in page


def test_on_the_server_a_clerk_is_refused_getting_started_and_add_invoices_says_who_sets_up(tmp_path):
    """A Clerk may open no Settings tab: Getting started is refused them (D-427, no new route), Add invoices links
    none, and its line under Process still says who does the setup."""
    from tests.web.test_server_two_step import GOOD, account, server_client
    from tests.webclient import sign_in

    store = Store(tmp_path / "server" / "ap_coder.db")
    account(store, "the.clerk")
    clerk = server_client(store)
    sign_in(clerk, "the.clerk", GOOD)
    assert clerk.get("/settings/start").status_code == 403
    page = clerk.get("/process")
    assert page.status_code == 200 and 'href="/settings/start"' not in page.text
    assert "Setup not finished" in page.text and "someone who may change the setup imports them" in page.text


def test_settings_still_opens_on_review_with_getting_started_second(client):
    page = client.get("/settings").text
    assert _tabs(page)[:2] == ["review", "start"]
    assert 'href="/settings/review" class="on" aria-current="page"' in page


def test_the_province_counts_once_given(client, store):
    count = lambda html: int(re.search(r"aria-label='(\d+)/\d+'", html).group(1))  # noqa: E731
    before = count(client.get("/review").text)
    store.set_setting("our_province", "ON")
    assert count(client.get("/review").text) == before + 1


def test_check_again_from_the_welcome_page_comes_back_to_it(client):
    answer = client.post("/settings/reading/check", data={"back": "/review"}, headers=PAGE).json()
    assert answer["redirect"].startswith("/review")
    answer = client.post("/settings/reading/check", data={"back": "https://elsewhere.example/"}, headers=PAGE).json()
    assert answer["redirect"].startswith("/settings/reading")


def test_without_lm_studio_the_ai_reviewer_says_to_start_it_and_check_again(client):
    from ap_coder.ai import reading

    status = reading.reading_status(web_settings(), None)
    line = status.reader(reading.REVIEWER)
    assert line.state == reading.WAITING and "Start server" in line.detail and "Check again" in line.detail
    assert "Waiting for LM Studio" in client.get("/settings/reading").text


def test_the_reading_queue_counts_only_invoices_still_to_approve(store, tmp_path):
    from ap_coder.core.store import APPROVED

    ids = []
    for name in ("a", "b"):
        pdf = tmp_path / f"{name}.pdf"
        pdf.write_bytes(b"%PDF-1.4 " + name.encode())
        coding = {"vendor_name": name, "invoice_number": "1", "grand_total": 1}
        ids.append(store.add_invoice(pdf, coding, {"issues": []}))
        store.queue_page_read(ids[-1], "new")
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET status = ? WHERE id = ?", (APPROVED, ids[1]))
    assert store.page_reads_waiting() == 2  # the reader still reads both (its record against approved values)
    assert store.page_reads_waiting(still_open=True) == 1  # what the tester waits for


# --- Settings (B-506, B-507, B-508, B-511, B-521, B-522, D-52) --------------------------------------------------------


def _tabs(html: str) -> list[str]:
    bar = html.split('<nav class="tabs" aria-label="Settings">', 1)[1].split("</nav>", 1)[0]
    return re.findall(r'href="/settings/(\w+)"', bar)


def test_settings_opens_on_review_and_hides_jd_edwards_until_asked(client, store):
    page = client.get("/settings").text
    assert _tabs(page) == ["review", "start", "reading", "automation", "data", "about", "hub"]  # the hub last (D-103)
    assert 'href="/settings/review" class="on" aria-current="page"' in page
    hidden = client.get("/settings/jde")  # still there (nothing removed), and says how to show it
    assert hidden.status_code == 200 and "Show JD Edwards settings" in hidden.text
    assert "jde" not in exports_page.shown_formats(store)  # nor offered on Exports
    answer = client.post("/settings/about/show", data={"show_jde": "1"}, headers=PAGE).json()
    assert answer["ok"] and "jde" in _tabs(client.get("/settings").text)
    assert "jde" in exports_page.shown_formats(store)
    assert "Show JD Edwards settings" not in client.get("/settings/jde").text.split("<form", 1)[0]


def test_the_review_tab_is_one_form_with_one_save_and_the_risky_settings_folded(client):
    page = client.get("/settings/review").text
    tab = page.split('class="st-tab"', 1)[1]
    assert tab.count('method="post"') == 1 and tab.count('type="submit"') == 1
    advanced = tab.split('id="advanced"', 1)[1].split("</details>", 1)[0]
    for name in ('name="threshold"', 'name="constrain"', 'name="why_after"'):
        assert name in advanced, name
    assert "Ask why after the same correction (times)" not in page
    assert "share this laptop with them" in tab  # how colleagues sign in (no Who are you? page any more: B-2600)


def test_saving_your_name_says_your_name_was_saved(client):
    form = {"reviewer_name": "Dana Clerk", "threshold": "85", "constrain": "1", "approval_limit": "0",
            "terms_days": "30", "fx_rates": "", "why_after": "3", "our_province": ""}  # fmt: skip
    answer = client.post("/settings/review", data=form, headers=PAGE).json()
    text = client.get(answer["redirect"]).text
    assert "Saved your name." in text and "Invoices read from now on" not in text
    answer = client.post("/settings/review", data={**form, "our_province": "ON"}, headers=PAGE).json()
    assert "Saved your province: invoices read from now on use it." in client.get(answer["redirect"]).text
    answer = client.post("/settings/review", data={**form, "our_province": "ON"}, headers=PAGE).json()
    assert "Nothing changed." in client.get(answer["redirect"]).text


def test_where_the_due_date_comes_from_is_chosen_beside_the_days_to_pay(client, store):
    """The supplier's own terms in the supplier list may give the due date over the printed ones: a choice on
    Settings → Review, the invoice's by default; what the page says of the due dates already kept (D-406)."""
    from html import unescape

    tab = unescape(client.get("/settings/review").text.split('class="st-tab"', 1)[1])
    choice = tab.split('name="due_date_from"', 1)[1].split("</select>", 1)[0]
    assert tab.index('name="terms_days"') < tab.index('name="due_date_from"')
    assert '<option value="invoice" selected>' in choice and '<option value="supplier">' in choice
    assert "already approved keeps its own" in tab
    assert not store.due_from_supplier()
    answer = client.post("/settings/review", data={"due_date_from": "supplier"}, headers=PAGE).json()
    assert "Saved where the due date comes from." in unescape(client.get(answer["redirect"]).text)
    assert store.get_setting("due_date_from") == "supplier" and store.due_from_supplier()
    assert '<option value="supplier" selected>' in client.get("/settings/review").text
    client.post("/settings/review", data={"due_date_from": "whatever"}, headers=PAGE)  # (not one of the two)
    assert store.get_setting("due_date_from") == "invoice" and not store.due_from_supplier()


def test_the_companys_own_names_are_saved_one_a_line(client, store):
    """B-2642: the company's own names, never an invoice's supplier, are set on Settings → Review."""
    form = {"approval_limit": "0", "terms_days": "30", "fx_rates": "", "why_after": "3", "our_province": "",
            "our_names": "  Maple Ridge Holdings Ltd.\n\nMaple Ridge Group  "}  # fmt: skip
    answer = client.post("/settings/review", data=form, headers=PAGE).json()
    from html import unescape

    said = "Saved the list of your company's names: invoices read from now on use it."
    assert said in unescape(client.get(answer["redirect"]).text)
    assert store.our_names() == ["Maple Ridge Holdings Ltd.", "Maple Ridge Group"]
    assert "Maple Ridge Group</textarea>" in client.get("/settings/review").text


def test_reading_says_whether_lm_studio_runs_and_folds_the_rest_for_it(client):
    page = client.get("/settings/reading").text
    head = page.split('id="for-it"', 1)[0]
    assert "LM Studio: not running" in head and "Check again" in head and "Start server" in head
    assert "<th>Reader</th>" not in head and 'name="rounds"' not in head.split('id="reviewer"', 1)[0]
    folded = page.split('id="for-it"', 1)[1]
    assert "<th>Reader</th>" in folded and "Models in LM Studio" in folded


def test_touchless_is_not_the_pages_main_button_and_says_to_leave_it_off(client):
    page = client.get("/settings/automation").text
    assert '<summary class="btn"><span class="ms" aria-hidden="true">bolt</span>Turn on' in page
    assert "Leave it off during the pilot." in page and "20 to 30" in page


def test_supplier_learning_says_how_many_more_invoices_once(client, demo_store):
    demo = TestClient(create_app(web_settings(), demo_store, start_reader=False), base_url="http://localhost")
    page = demo.get("/learning?tab=suppliers").text
    assert "accuracy at least" not in page
    rows = page.split("an-supplier")[1:]
    assert rows and all(row.count("more invoice") <= 1 for row in rows)


def test_the_readers_tab_and_the_training_data_are_developer_tools(client, store, monkeypatch):
    page = client.get("/learning").text
    assert "tab=readers" not in page
    assert "A tool for developers" in client.get("/learning?tab=readers").text
    assert client.get("/learning/training.zip").status_code == 404
    monkeypatch.setenv("AP_DEVELOPER_TOOLS", "1")
    assert "tab=readers" in client.get("/learning").text
    assert client.get("/learning/training.zip").status_code == 200


def test_about_folds_the_full_paths_for_it(client, store):
    page = client.get("/settings/about").text
    tab = page.split('class="st-tab"', 1)[1]
    head, folded = tab.split('id="for-it"', 1)
    assert str(store.path.parent) not in head and "Data folder" in folded
    assert "close AP Coder" not in tab  # an update may be started with it open


def test_who_is_a_proper_page_linking_to_settings(client, monkeypatch):
    from ap_coder.web import identity

    monkeypatch.setattr(identity, "from_this_computer", lambda scope: True)  # (the test client is no browser here)
    page = client.get("/who").text
    assert "Who are you?" in page and 'href="/settings/review"' in page and "Activity log" in page


# --- Plain words, one place for each thing (B-512, B-513, B-515, B-517, B-519, M4) ---------------------------------


def _demo_client(demo_store) -> TestClient:
    return TestClient(create_app(web_settings(), demo_store, start_reader=False), base_url="http://localhost")


def test_the_queue_figures_are_plain_and_the_coding_memory_has_one_name(demo_store):
    client = _demo_client(demo_store)
    queue = client.get("/review").text
    assert "fully approved in all" not in queue and "Lessons learned" not in queue
    assert "still to review" in queue and "fully approved" in queue and "Coding memory" in queue  # (B-1006)
    learning = client.get("/learning").text
    assert "Recent lessons" not in learning and "Memory: every lesson" not in learning
    assert "Coding memory: every line AP confirmed, corrected or coded" in learning
    assert "Coding memory" in client.get("/settings/data").text
    assert "Lesson" in client.get("/learning?tab=lessons").text  # lessons: the repeated corrections, their own tab


def test_the_duplicate_payment_audit_is_in_one_place(demo_store):
    client = _demo_client(demo_store)
    assert 'href="/exports?audit=1#audit"' in client.get("/activity").text
    assert "Run the audit" not in client.get("/activity?audit=1").text
    assert "Duplicate payment audit" in client.get("/exports").text


def test_insights_has_no_cloud_cost_offline_and_waits_for_twenty_approvals(demo_store, monkeypatch):
    from ap_coder.web.pages import insights

    client = _demo_client(demo_store)
    early = client.get("/insights").text
    assert "Insights come after 20 approvals" in early and "Cloud cost" not in early
    monkeypatch.setattr(insights, "MIN_APPROVALS", 1)
    page = client.get("/insights").text
    assert "Hours saved" in page and "Cloud cost" not in page and "Azure" not in page
    answer = client.post("/insights/assumptions", headers=PAGE, data={  # the hidden prices are posted as they are
        f["name"]: f["value"] for f in insights.assumption_fields(insights.Assumptions())}).json()  # fmt: skip
    assert answer["ok"]


def test_vendors_that_make_work_still_counts_what_only_the_vendor_can_fix_and_names_no_email(demo_store, tmp_path):
    """The drafted email to a supplier is gone; the card of the vendors that make work still lists one whose invoices
    lack what only it can fix (the same set of checks), and its words no longer point to an email."""
    doc = demo_store.get_invoice(demo_store.list_invoices()[0]["id"])["ai_output"]
    for n in (1, 2):  # a vendor that makes work, still to review (B-1183)
        demo_store.add_invoice(tmp_path / f"{n}.pdf", {**doc, "invoice_number": f"W-{n}"},
                               {"issues": [{"severity": "error", "code": "GST_HST_NUMBER_MISSING"}]})  # fmt: skip
    page = _demo_client(demo_store).get("/vendors").text
    card = page[page.index('id="workload"') :]
    assert doc["vendor_name"].replace("&", "&amp;") in card and "GST/HST number" in card
    assert "Ask the vendor" not in card and "email" not in card


def test_exports_open_on_the_last_format_used(demo_store):
    client = _demo_client(demo_store)
    page = client.get("/exports").text
    assert 'href="/exports?fmt=xlsx#ready" class="on"' in page  # Excel at first
    ids = [str(r["id"]) for r in demo_store.unexported_approved()]
    answer = client.post("/exports/create", data={"fmt": "csv", "ids": ids}, headers=PAGE).json()
    assert answer["ok"] and exports_page.last_format(demo_store) == "csv"
    assert "CSV" in client.get("/exports").text


# --- Help, the setup report and the offline build (B-514, B-516, B-520) ---------------------------------------------


def test_help_groups_the_checks_by_what_to_do_folded_without_codes(client):
    from ap_coder.ops.help import CLOUD_CHECKS, QUICK_START

    page = client.get("/help").text
    checks = page.split('id="checks"', 1)[1].split("</section>", 1)[0]
    assert checks.count('<details class="hp-group"') >= 5 and '<details class="hp-group" open' not in checks
    assert "Fix the coding" in checks and "Before you pay: duplicates and fraud" in checks
    assert "hp-code" not in checks  # the codes are not shown (still searchable, and anchors)
    assert "DUPLICATE_INVOICE</div>" not in checks and 'id="check-DUPLICATE_INVOICE"' in checks
    for code in CLOUD_CHECKS:  # Azure's checks: not in the offline build
        assert f'id="check-{code}"' not in checks, code
    assert "open" in client.get("/help?q=duplicate").text.split('class="hp-group"', 1)[1][:10]
    # Getting started in the Quick start's order, LM Studio first; the developer changelog only for developers
    started = page.split("Getting started", 1)[1].split("</section>", 1)[0]
    assert [t for t, _, _ in QUICK_START][0] == "Start LM Studio" and "Start LM Studio" in started
    assert started.index("Your name and province") < started.index("Your GL accounts and sales tax")
    assert "What's new for testers" in page and "developer changelog" not in page
    assert "PR #" not in page and "schema v" not in page


def test_report_a_problem_opens_at_once_and_fetches_the_setup_report(client, monkeypatch):
    from ap_coder.web.pages import help as help_page

    made = []
    monkeypatch.setattr(help_page, "_make_setup_report", lambda store: made.append(1) or "## report")
    help_page._setup_cache.clear()
    page = client.get("/help/report").text
    assert made == [] and 'data-url="/help/report/setup"' in page  # not made while the page is drawn
    assert client.get("/help/report/setup").text == "## report"
    assert client.get("/help/report/setup").text == "## report" and made == [1]  # kept
    assert "## report" in client.get("/help/report").text  # once made, the page has it at once


def test_report_a_problem_writes_nothing_and_names_each_invoice_by_its_number(client, store, monkeypatch):
    """B-1606: each view of Report a problem (a GET) wrote share_report_key.csv into the data folder, and read the
    invoices one at a time. Its doc numbers followed the review order, so they changed from one view to the next and
    that file was the only record of which was which. An invoice is now doc-<its number in AP Coder> (doc-07 is #7),
    the same at every view, and the page writes nothing."""
    from tests.webclient import SAMPLE_STEM, SAMPLES, add_clean, gt

    first = add_clean(store)
    second = store.add_invoice(SAMPLES / f"{SAMPLE_STEM}.pdf", {**gt(), "invoice_number": "INV-2"},
                               {"requires_review": True, "adjusted_confidence": 0.5})  # reviewed first  # fmt: skip
    folder = store.path.parent

    def files() -> set[str]:
        return {str(p.relative_to(folder)) for p in folder.rglob("*") if not p.name.endswith(("-wal", "-shm"))}

    before = files()

    def one_at_a_time(self, invoice_id):
        raise AssertionError("the invoices are read in one query")

    monkeypatch.setattr(Store, "get_invoice", one_at_a_time)
    page = client.get("/help/report").text
    assert f"| doc-{first:02d} |" in page and f"| doc-{second:02d} |" in page
    assert files() == before


def test_report_a_problem_summarises_the_latest_invoices(client, store, monkeypatch):
    """A year of invoices made a report of every one (27 MB, 22 s at 100,000): the page summarises the latest
    REPORT_INVOICES and says so (D-157); the command line's share-report still has them all."""
    from ap_coder.ops.share_report import build_share_report
    from ap_coder.web.pages import help as help_page
    from tests.webclient import add_clean

    ids = [add_clean(store) for _ in range(3)]
    whole = build_share_report(store.path.parent / "output", db_path=store.path)
    assert "- invoices: 3 (ok 3, failed 0)" in whole and all(f"| doc-{n:02d} |" in whole for n in ids)
    monkeypatch.setattr(help_page, "REPORT_INVOICES", 3)
    assert help_page.activity_report(store, False) == whole  # no more than that: the same report
    monkeypatch.setattr(help_page, "REPORT_INVOICES", 2)
    import html

    page = html.unescape(client.get("/help/report").text)
    assert "- invoices: the latest 2 of 3 (ok 2, failed 0)" in page and "over the latest\n        2 at most:" in page
    assert f"| doc-{ids[0]:02d} |" not in page and all(f"| doc-{n:02d} |" in page for n in ids[1:])


def test_report_a_problem_says_the_logs_can_hold_file_and_supplier_names_before_they_are_sent(client):
    """It said only "Attach them if you are asked to": nothing told the tester to look through them first (B-3573)."""
    page = re.sub(r"\s+", " ", client.get("/help/report").text)
    said = page.split("on this computer. Attach them if you are asked to.", 1)[1][:200]
    assert said.startswith(" They can hold file names and supplier names: look through them before you send them.")


def test_the_offline_doctor_report_has_no_cloud_lines(monkeypatch):
    from ap_coder.ops.doctor import FAIL, PASS, SKIP, Check, format_checks

    checks = [Check("package openai", PASS, "3.0"), Check("DI endpoint", SKIP, "not set"),
              Check("AOAI connectivity", SKIP, "run with --online"), Check("prompt size", PASS, "~2,450 tokens"),
              Check("GL accounts", PASS, "26 active rows; enforced as schema enum"), Check("x", FAIL, "y")]  # fmt: skip
    text = format_checks(checks)
    for gone in ("DI endpoint", "AOAI", "prompt size", "schema enum"):
        assert gone not in text, gone
    assert "LM Studio's client" in text and "1 failure(s)" in text
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    assert "AOAI connectivity" in format_checks(checks)


def test_the_azure_document_intelligence_page_shows_its_card_in_the_offline_build(client):
    """D-245: the Admin sets it up without the developer tools (it was "Not part of this build", B-516)."""
    page = client.get("/settings/azure-check").text
    assert "Not part of this build" not in page and 'id="azure-check"' in page


# --- No cost centers for the pilot (D-53) ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["/review/sample-gl", "/accounts/sample"])
def test_the_sample_gl_accounts_come_without_cost_centers(client, store, url):
    assert client.post(url, headers=PAGE).json()["ok"]
    assert store.list_accounts("gl_accounts") and store.list_accounts("cost_centers") == []
    assert store.reference_data().cost_centers is None  # a line needs only its GL account


def test_the_demo_needs_no_cost_centers(demo_store):
    from ap_coder.core.store import REVIEW

    assert demo_store.list_accounts("cost_centers") == []
    reports = [demo_store.get_invoice(i["id"])["validation"] or {} for i in demo_store.list_invoices(REVIEW)]
    codes = {i.get("code") for r in reports for i in r.get("issues", [])}
    assert reports and not codes & {"CC_UNASSIGNED", "CC_UNKNOWN"}
    page = _demo_client(demo_store).get(f"/review/{demo_store.list_invoices(REVIEW)[0]['id']}")
    assert page.status_code == 200


def test_the_accounts_page_names_its_tax_tab_apart_from_the_sales_tax_page(client):
    page = client.get("/accounts").text
    assert ">Sales tax accounts</a>" in page and "sample GL accounts, cost centers" not in page


# --- The guides say what the app does (B-505, B-518, B-525) ---------------------------------------------------------


def test_the_page_modules_hold_the_real_reviewer_whichever_test_ran_first():
    """B-581: the page modules are imported by ``create_app`` the first time it runs. In a test whose ``me`` fixture had
    patched ``web.core.reviewer`` (test_web_invoice, test_web_pilot_walkthrough), ``from ap_coder.web.core import
    reviewer`` copied the patched one into pages/settings.py for the rest of the run, and saving your name a second time
    said it was saved again. conftest.py imports them first."""
    import importlib

    from ap_coder.web import core
    from ap_coder.web.pages import MORE_MODULES, PAGES

    for name in {*(p.module for p in PAGES), *MORE_MODULES}:
        module = importlib.import_module(f"ap_coder.web.pages.{name}")
        for attr in ("reviewer", "login"):
            if hasattr(module, attr):
                assert getattr(module, attr) is getattr(core, attr), (name, attr)


def test_settings_review_on_a_laptop_says_how_colleagues_sign_in_and_names_only_pages_shown(
    chart_company, chart_company_client
):
    """B-2600: Settings → Review sent colleagues to a "Who are you?" page and told the person to sign in with a
    second Windows account or have IT set up the office network, where a laptop now has its own sign-in and
    ``share``; in a chart company it asked for sites by cost center, its lines carrying business units; and in the
    Simple screens its exchange-rate note named Spend and Sales tax, pages not in the menu."""
    from ap_coder.web.core import SCREENS, SIMPLE

    chart_company.store.set_setting(SCREENS, SIMPLE)
    chart_company.store.set_setting("site_provinces", "CC400=BC")
    page = re.sub(r"\s+", " ", chart_company_client.get("/settings/review").text)
    for gone in ("Who are you?", "second Windows account", "office network", "IT sets that up", "(Spend, Sales tax)",
                 "by cost center"):  # fmt: skip
        assert gone not in page, gone
    assert "share this laptop with them" in page and "Sites in other provinces, by business unit" in page


def test_in_a_browser_the_review_screen_says_in_the_supplier_list_with_jd_edwards(chromium, chart_company):
    """D3 (D-252): with JD Edwards the line under the review screen's Supplier box said "In the vendor list · AN8"."""
    app = create_app(web_settings(), chart_company.store, start_reader=False)
    with browser_on(chromium, app) as (browser, base):
        page = browser.new_page(viewport={"width": 1366, "height": 800})
        page.goto(f"{base}/review/{chart_company.invoices['four_lines'][1]}")
        match = page.locator("#vendor-match")
        match.filter(has_text="In the supplier list").wait_for()
        assert "vendor" not in match.inner_text()
        page.close()


# --- The checks' findings in the pages' words (D-429) ------------------------------------------------------------

ADDED = "Pemberton Lake Hardware"


def _said(answer: dict) -> str:
    import json

    return json.dumps(answer, ensure_ascii=False)


def test_with_jd_edwards_words_the_no_an8_finding_and_tax_number_note_say_supplier(chart_company, chart_company_client):
    """With JD Edwards' words the review screen said "vendor" in three places: the note under a tax number box the
    supplier list filled, the finding of a supplier added here and the one of a supplier with no AN8 (D-429). The
    second names the person who added the supplier: it keeps its check's own words (B-3714)."""
    from tests.web.test_web_invoice import check, form_of

    store = chart_company.store
    store.add_vendor_here(ADDED, gst="811122233 RT0001")
    invoice_id = chart_company.invoices["four_lines"][1]
    said = _said(check(chart_company_client, invoice_id, form_of(store, invoice_id, vendor_name=ADDED)))
    assert "JD Edwards: this supplier has no supplier number (AN8). Pick the supplier from the supplier list" in said
    assert "A new vendor, added to the vendor list from the review screen" in said
    page = chart_company_client.get(f"/review/{invoice_id}").text
    assert "From the supplier list or its approved invoices" in page and "From the vendor list" not in page


def test_with_jd_edwards_words_the_queues_reason_says_a_finding_as_its_review_screen_does(
    chart_company, chart_company_client
):
    """A finding that can name suppliers is said in its check's words on the queue, as on its review screen."""
    page = chart_company_client.get("/review").text
    assert "This vendor is not in the vendor list imported from the ERP" in page
    assert "not in the supplier list" not in page


def test_with_jd_edwards_words_a_finding_added_on_the_review_screen_is_said_by_its_code_too(
    chart_company, chart_company_client
):
    """The findings the review screen adds to the checks' (the AI reviewer's here) are said by their code as the
    checks' own are, and as the queue says them (D-429, B-3707): the AI reviewer's quotes what it read, so it keeps
    its own words (B-3714)."""
    from ap_coder.ai import verifier
    from tests.web.test_web_invoice import check

    store = chart_company.store
    invoice_id = chart_company.invoices["four_lines"][1]
    name = store.get_invoice(invoice_id)["ai_output"]["vendor_name"]
    store.queue_verification(invoice_id)
    while store.next_verification(after_page_reader=False)["invoice_id"] != invoice_id:
        pass
    disputed = {"vendor_name": {"value": name, "on_page": "Pemberton Lake Hardware", "reason": "the letterhead"}}
    store.finish_verification(invoice_id, "done", rounds=1, seconds=12.0, result={
        "status": verifier.DISAGREES, "fields": disputed, "lines": {}, "rounds": 1, "seconds": 12.0})  # fmt: skip
    said = _said(check(chart_company_client, invoice_id))
    assert "VERIFIER_DISAGREES" in said
    assert "vendor: it reads Pemberton Lake Hardware on the page" in said and "supplier: it reads" not in said
