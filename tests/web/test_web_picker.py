"""The account picker (static/js/picker.js, D-56): the review screen's GL accounts and cost centers, the vendor and
the currency are picked from a searchable list; the chart of accounts is printed once in the page, not once a line."""

from __future__ import annotations

import copy
import json
import re
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from ap_coder.ai.inference import MODEL_SUGGESTED
from ap_coder.core.config import Settings
from ap_coder.core.memory import ACCEPTED, CODED, CORRECTED
from ap_coder.core.reference_data import UNASSIGNED
from ap_coder.core.store import REVIEW, Store
from ap_coder.web import invoice_grid
from ap_coder.web.app import create_app
from tests.browser import browser_on, settle, wait_until
from tests.stores import demo_store  # noqa: F401  (the tests' store)
from tests.webclient import PAGE, REVIEW_SCREEN

LAPTOP = {"width": 1366, "height": 768}


@pytest.fixture(scope="module")
def demo_db(cost_centers_demo_template):
    """The demo invoices and the sample cost centers (the demo has none: D-53), made once a run (tests/conftest.py)."""
    return cost_centers_demo_template


def _app(store):
    s = Settings()
    return create_app(replace(s, llm=replace(s.llm, provider="off")), store, start_reader=False)


@pytest.fixture
def client(store):
    return TestClient(_app(store), base_url="http://localhost")


@pytest.fixture(autouse=True)
def me(monkeypatch):
    for module in ("ap_coder.web.core", *REVIEW_SCREEN, "ap_coder.web.pages.review"):
        monkeypatch.setattr(f"{module}.reviewer", lambda: "Pat Tester", raising=False)
        monkeypatch.setattr(f"{module}.login", lambda: "ptester", raising=False)


def _set_output(store: Store, invoice_id: int, output: dict) -> None:
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET ai_output = ?, vendor_name = ? WHERE id = ?",
                     (json.dumps(output), output.get("vendor_name"), invoice_id))  # fmt: skip


def _accounts(store: Store) -> list[str]:
    reference = store.reference_data()
    return [c for c, _ in invoice_grid.gl_options(reference, []) if c != UNASSIGNED]


# --- Without a browser ---------------------------------------------------------------------------------------------


def test_vendor_accounts_are_the_ones_its_approved_lines_went_to_most_used_first(store):
    with store._conn() as conn:
        rows = [  # (vendor_key, suggested, final, outcome), oldest first
            ("acme", "6000", "6100", CORRECTED), ("acme", "6100", "6100", ACCEPTED), ("acme", None, "6200", CODED),
            ("acme", "6900", "6200", CORRECTED), ("acme", "6200", "6200", ACCEPTED), ("acme", None, UNASSIGNED, CODED),
            ("acme", None, "6300", "history"), ("other", "6400", "6400", ACCEPTED),
        ]  # fmt: skip
        for key, suggested, final, outcome in rows:
            conn.execute(
                """INSERT INTO feedback (invoice_id, line_number, vendor_key, vendor_name, description, amount,
                   suggested_gl, final_gl, suggested_cc, final_cc, outcome, reviewer, created_at)
                   VALUES (NULL, 1, ?, ?, 'x', 1, ?, ?, '', '', ?, 'Pat Tester', datetime('now'))""",
                (key, key.title(), suggested, final, outcome),
            )
    # 6200 three times, 6100 twice, then 6300 (the ERP's history); never what the AI proposed (6000, 6900), nor a
    # line left without one, nor another vendor's
    assert invoice_grid.vendor_accounts(store, "Acme Inc.") == ["6200", "6100", "6300"]
    assert invoice_grid.vendor_accounts(store, "Acme", limit=2) == ["6200", "6100"]
    assert invoice_grid.vendor_accounts(store, "Nobody") == [] and invoice_grid.vendor_accounts(store, " ") == []


def test_the_review_screen_prints_the_chart_of_accounts_once_not_once_a_line(client, store):
    inv = store.get_invoice(store.list_invoices(REVIEW)[0]["id"])
    output = copy.deepcopy(inv["ai_output"])
    lines = output["line_items"]
    output["line_items"] = [{**copy.deepcopy(lines[i % len(lines)]), "line_number": i + 1} for i in range(20)]
    _set_output(store, inv["id"], output)
    page = client.get(f"/review/{inv['id']}").text
    reference = store.reference_data()
    full = len(invoice_grid.gl_options(reference, [])) + len(reference.cost_centers.codes) + 1
    rows = page.split('<tbody data-grid="lines">', 1)[1].split("</tbody>", 1)[0]
    selects = re.findall(r'<select name="line_(?:gl|cc)".*?</select>', rows, re.S)
    assert len(selects) == 40 and all(s.count("<option") <= 2 for s in selects)
    # once each in the page: 20 lines printed every account and cost center before (20 x full options). A line's
    # tax code is a short list of its own (D-64), not counted.
    codes = sum(s.count("<option") for s in re.findall(r'<select name="line_tax_code".*?</select>', page, re.S))
    assert page.count("<option") - codes < 20 * full / 2, (page.count("<option"), codes, full)
    listed = json.loads(re.search(r'id="gl-options">(.*?)</script>', page, re.S).group(1))
    expected = invoice_grid.gl_options(reference, output["line_items"])
    assert [code for code, _ in listed] == [code for code, _ in expected]
    assert 'id="cc-options"' in page and 'aria-label="Line 3 GL account"' in page
    # each line's own choice is still the select's (what is posted, and what the tests and the server read)
    first = selects[0]
    code = output["line_items"][0]["predicted_gl_code"] or UNASSIGNED
    assert f'<option value="{code}" selected>' in first


# --- In a browser --------------------------------------------------------------------------------------------------


@pytest.fixture
def browser(chromium, store):
    with browser_on(chromium, _app(store)) as opened:
        yield opened


def _open(browser, path):
    chromium, base = browser
    page = chromium.new_page(viewport=LAPTOP)
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + path)
    return page, errors


def _review(browser, invoice_id):
    page, errors = _open(browser, f"/review/{invoice_id}")
    page.wait_for_selector(".iv-sheet:not(.loading)")
    settle(page)  # the opening check has answered
    return page, errors


GL = "[data-grid=lines] .pk-input[data-picker-name=line_gl]"
# The vendor list the screen fetched (the address in #vendor-seed, D-160), read again from there
VENDORS = "fetch(JSON.parse(document.getElementById('vendor-seed').textContent).url).then((r) => r.json())"


def _options(page):
    return page.locator(".pk-layer:not([hidden]) [role=option]")


def _posted_gls(request) -> list[str]:
    return re.findall(r'name="line_gl"\r\n\r\n([^\r]*)\r\n', request.post_data or "")


def _a_word_inside(store) -> tuple[str, str]:
    """An account and a word from the middle of its name (not its first word)."""
    reference = store.reference_data()
    for code, label in invoice_grid.gl_options(reference, []):
        words = label.split(" · ", 1)[-1].split()
        if code != UNASSIGNED and len(words) >= 3 and len(words[1]) >= 4:
            return code, words[1]
    raise AssertionError("no account with a long enough name")


def test_in_a_browser_typing_a_word_from_inside_an_account_name_finds_it_and_enter_picks_it(browser, store):
    invoice_id = store.list_invoices(REVIEW)[0]["id"]
    code, word = _a_word_inside(store)
    page, errors = _review(browser, invoice_id)
    field = page.locator(GL).first
    field.click()
    assert field.get_attribute("aria-expanded") == "true"
    assert page.locator(".pk-layer [role=listbox]").get_attribute("id") == field.get_attribute("aria-controls")
    everything = _options(page).count()
    page.keyboard.type(word.upper()[:-1])  # in capitals, one letter short: it matches inside the name
    shown = _options(page)
    assert 0 < shown.count() < everything
    texts = shown.all_inner_texts()
    assert all(word[:-1].lower() in t.lower() for t in texts), texts
    assert shown.first.locator("mark").count() >= 1
    target = next(i for i, t in enumerate(texts) if t.startswith(code))
    for _ in range(target):
        page.keyboard.press("ArrowDown")
    assert field.get_attribute("aria-activedescendant") == shown.nth(target).get_attribute("id")
    with page.expect_request(lambda r: r.url.endswith("/check") and r.method == "POST") as checked:
        page.keyboard.press("Enter")
    assert _posted_gls(checked.value)[0] == code  # the select's value is what the form posts
    assert page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value") == code
    assert field.input_value().startswith(code) and field.get_attribute("aria-expanded") == "false"
    settle(page)
    page.reload()  # the check kept it as the draft
    page.wait_for_selector(".iv-sheet:not(.loading)")
    assert page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value") == code
    assert page.locator(GL).first.input_value().startswith(code)
    assert errors == []


def test_in_a_browser_a_code_or_a_name_typed_then_clicking_away_picks_its_account(browser, store):
    """A GL code typed in full, or words only one account's name has, then a click elsewhere: the box went back to the
    account it had and what was typed was lost (only Tab and Enter picked). Now the account typed is picked, its code
    and its name together; text that names no single account leaves the account as it was, never half typed
    (B-1445)."""
    invoice_id = store.list_invoices(REVIEW)[-1]["id"]  # not the first: the test before edits that one
    options = invoice_grid.gl_options(store.reference_data(), [])
    accounts = {code: label for code, label in options if code != UNASSIGNED}
    page, errors = _review(browser, invoice_id)
    field = page.locator(GL).first
    value = lambda: page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value")  # noqa: E731
    first, second = [code for code in accounts if code != value()][:2]

    def typed_then_away(text):
        field.click()
        page.keyboard.press("ControlOrMeta+a")
        page.keyboard.type(text)
        page.locator(".inv-actionbar").click(position={"x": 5, "y": 5})  # somewhere else on the page
        settle(page)  # the check the change starts has answered

    typed_then_away(first)  # the code alone
    assert value() == first and field.input_value() == accounts[first]
    name = accounts[second].split(" · ", 1)[1]
    typed_then_away(name.lower())  # the name alone, as typed
    assert value() == second and field.input_value() == accounts[second]
    typed_then_away("zzzz qqq")  # no account: the one it had, code and name
    assert value() == second and field.input_value() == accounts[second]
    assert errors == []


def test_in_a_browser_a_code_typed_then_the_page_scrolled_away_picks_its_account(browser, store):
    """A GL code typed in full, then the page scrolled so the box goes out of view (to reach the approve bar) before
    any click: the list closed and what was typed was lost, the box back to the account it had, as no click elsewhere
    would leave it (B-1445). Out of view now picks as leaving the box does: the account typed when it names one,
    else the account as it was (B-1713)."""
    invoice_id = store.list_invoices(REVIEW)[-1]["id"]
    options = invoice_grid.gl_options(store.reference_data(), [])
    accounts = {code: label for code, label in options if code != UNASSIGNED}
    page, errors = _review(browser, invoice_id)
    field = page.locator(GL).first
    value = lambda: page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value")  # noqa: E731
    first = next(code for code in accounts if code != value())

    def typed_then_scrolled(text):
        field.click()
        page.keyboard.press("ControlOrMeta+a")
        page.keyboard.type(text)
        assert page.locator(".pk-layer:not([hidden])").count() == 1  # its list open, what was typed in the box
        page.evaluate("() => window.scrollBy(0, -innerHeight)")  # the box out of view: the list closes
        page.wait_for_selector(".pk-layer", state="hidden")

    typed_then_scrolled(first)
    assert value() == first and field.input_value() == accounts[first]
    typed_then_scrolled("zzzz qqq")  # no account: the one it had, code and name
    assert value() == first and field.input_value() == accounts[first]
    assert errors == []


def test_in_a_browser_escape_closes_the_list_and_keeps_the_account(browser, store):
    invoice_id = store.list_invoices(REVIEW)[0]["id"]
    page, errors = _review(browser, invoice_id)
    field = page.locator(GL).first
    before = field.input_value()
    value = page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value")
    field.focus()
    page.keyboard.type("zzzz qqq")
    assert "No account matches “zzzz qqq”" in page.inner_text(".pk-layer")
    page.keyboard.press("Escape")
    assert page.locator(".pk-layer").is_hidden() and field.input_value() == before
    assert page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value") == value
    # Alt+↓ opens it again; Tab with nothing typed picks nothing
    page.keyboard.press("Alt+ArrowDown")
    assert _options(page).count() > 3
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Tab")
    assert page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value") == value
    assert errors == []


def test_in_a_browser_the_accounts_used_for_this_vendor_come_first(browser, store):
    first, second = (store.get_invoice(i["id"]) for i in store.list_invoices(REVIEW)[:2])
    accounts = _accounts(store)
    approved = copy.deepcopy(first["ai_output"])
    for i, li in enumerate(approved["line_items"]):
        li["predicted_gl_code"] = accounts[-1] if i else accounts[-2]
    store.approve_invoice(first["id"], approved, "Pat Tester")
    output = copy.deepcopy(second["ai_output"])  # another invoice of the same vendor
    output["vendor_name"] = first["ai_output"]["vendor_name"]
    _set_output(store, second["id"], output)
    used = invoice_grid.vendor_accounts(store, output["vendor_name"])
    assert set(used) == {accounts[-1], accounts[-2]} or used == [accounts[-2]]

    page, errors = _review(browser, second["id"])
    page.locator(GL).first.click()
    groups = page.locator(".pk-layer .pk-group").all_inner_texts()
    assert [g.lower() for g in groups[:1]] == ["used for this vendor"] and groups[-1].lower() == "all accounts", groups
    vendor_group = page.locator(".pk-layer [role=group]").first
    assert vendor_group.locator("[role=option]").all_inner_texts()[0].startswith(used[0])
    field = page.locator(GL).first
    assert field.get_attribute("aria-activedescendant") is None  # none highlighted: Enter keeps the account
    page.keyboard.press("ArrowDown")
    first_used = vendor_group.locator("[role=option]").first
    assert field.get_attribute("aria-activedescendant") == first_used.get_attribute("id")
    page.keyboard.type("a")  # typing: one list, no groups
    assert page.locator(".pk-layer .pk-group").count() == 0
    assert errors == []


def test_in_a_browser_picking_an_account_for_a_guessed_line_takes_the_guess_mark_away(browser, store):
    inv = store.get_invoice(store.list_invoices(REVIEW)[0]["id"])
    output = copy.deepcopy(inv["ai_output"])
    accounts = _accounts(store)
    output["line_items"][0]["predicted_gl_code"] = accounts[0]
    output["line_items"][0]["reasoning_justification"] = f"{MODEL_SUGGESTED}: office supplies"
    _set_output(store, inv["id"], output)
    page, errors = _review(browser, inv["id"])
    cell = page.locator("[data-grid=lines] td.c-gl").first
    assert "A guess, not learned yet: check it" in cell.inner_text()
    assert "is-guess" in cell.get_attribute("class")
    page.locator(GL).first.click()
    page.keyboard.type(accounts[1])
    page.keyboard.press("Enter")
    assert "A guess" not in cell.inner_text() and "is-guess" not in cell.get_attribute("class")
    assert page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value") == accounts[1]
    assert errors == []


def test_in_a_browser_new_lines_and_split_lines_get_the_picker(browser, store):
    invoice_id = store.list_invoices(REVIEW)[0]["id"]
    accounts = _accounts(store)
    page, errors = _review(browser, invoice_id)
    rows = page.locator("[data-grid=lines] tr").count()
    page.click("[data-add-row=lines]")
    assert page.locator(GL).count() == rows + 1
    new = page.locator(GL).last
    assert new.get_attribute("aria-label") == "GL account"  # no line number yet
    new.click()
    page.keyboard.type(accounts[2])
    page.keyboard.press("Enter")
    assert page.locator("[data-grid=lines] select[name=line_gl]").last.input_value() == accounts[2]
    settle(page)

    # Split the first line in two: the parts' accounts are pickers too, and the new rows from the server get theirs
    page.click("[data-split] > summary")
    parts = page.locator("[data-parts] .pk-input[data-picker-name=part_gl]")
    parts.nth(1).wait_for()  # the popover's "toggle" (it fills the parts) comes after the click
    assert parts.count() == 2
    parts.nth(1).click()
    page.keyboard.type(accounts[3])
    page.keyboard.press("Enter")
    assert page.locator("[data-split]").get_attribute("open") is not None  # picking in it doesn't close it
    assert page.locator("[data-parts] select[name=part_gl]").nth(1).input_value() == accounts[3]
    page.click("[data-split-go]")
    assert page.locator("[data-split-go][aria-busy=true]").count() == 1 or page.locator(GL).count() == rows + 2
    page.wait_for_function(f"() => document.querySelectorAll('[data-grid=lines] tr').length === {rows + 2}")
    settle(page)
    assert page.locator(GL).count() == rows + 2
    assert page.locator("[data-grid=lines] .pk").count() >= rows + 2
    values = page.eval_on_selector_all("[data-grid=lines] select[name=line_gl]", "ss => ss.map((s) => s.value)")
    assert accounts[3] in values
    labels = page.locator(GL).evaluate_all("els => els.map((e) => e.value)")
    shown = page.eval_on_selector_all(
        "[data-grid=lines] select[name=line_gl]", "ss => ss.map((s) => s.selectedOptions[0].textContent)"
    )
    assert labels == shown
    # the button was busy while the split was made, and is usable again after
    page.wait_for_function("() => !document.querySelector('[data-split-go]').hasAttribute('aria-busy')")
    # and they work: a new row's picker opens
    page.locator(GL).nth(1).click()
    assert _options(page).count() > 3
    assert errors == []


def test_in_a_browser_each_line_has_a_split_button_that_opens_the_split_for_it(browser, store):
    """The split was only offered under the table ("Split a line…") and in a line's right-click menu: a pilot tester
    looking at a line did not find it (D-126). Each line has its own split button: the split opens on that line."""
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    second = page.locator("[data-grid=lines] tr").nth(1)
    number = second.locator("[name=line_number]").input_value()
    second.locator("[data-split-row]").click()
    assert page.locator("[data-split]").get_attribute("open") is not None
    assert page.locator("[data-split-line]").input_value() == number
    page.locator("[data-parts] tr").nth(1).wait_for()
    assert page.locator("[data-parts] tr").count() == 2
    assert errors == []


def test_in_a_browser_a_line_is_split_by_dollar_amount(browser, store):
    """By amount (D-126): the parts start as the line's two halves in dollars; Split is offered once they add up to the
    line, and the new lines carry the amounts typed."""
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    first = page.locator("[data-grid=lines] tr").first
    amount = float(first.locator("[name=line_amount]").input_value())
    rows = page.locator("[data-grid=lines] tr").count()
    first.locator("[data-split-row]").click()
    page.locator("[data-parts] tr").nth(1).wait_for()
    page.check("[data-split-by][value=amount]")
    amounts = page.locator("[data-parts] [name=part_amount]")
    half = round(amount / 2, 2)
    assert [float(v) for v in amounts.evaluate_all("els => els.map((e) => e.value)")] == [half, round(amount - half, 2)]
    assert page.locator("[data-parts] [name=part_pct]").first.is_hidden()
    amounts.nth(0).fill("10")
    assert page.locator("[data-split-go]").is_disabled()
    assert "must match the line" in page.inner_text("[data-split-total]")
    amounts.nth(1).fill(f"{amount - 10:.2f}")
    assert page.locator("[data-split-go]").is_enabled()
    page.click("[data-split-go]")
    page.wait_for_function(f"() => document.querySelectorAll('[data-grid=lines] tr').length === {rows + 1}")
    got = page.eval_on_selector_all("[data-grid=lines] [name=line_amount]", "els => els.map((e) => Number(e.value))")
    assert 10.0 in got and round(amount - 10, 2) in got
    assert errors == []


def test_in_a_browser_the_split_popover_closes_on_escape_and_gives_back_the_focus(browser, store):
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    page.click("[data-split] > summary")
    page.locator("[data-parts] .pk-input").first.click()
    page.keyboard.press("Escape")  # the list first
    assert page.locator(".pk-layer").is_hidden() and page.locator("[data-split]").get_attribute("open") is not None
    page.keyboard.press("Escape")  # then the popover
    assert page.locator("[data-split]").get_attribute("open") is None
    assert page.evaluate("document.activeElement.matches('[data-split] > summary')")
    assert errors == []


def test_in_a_browser_the_vendor_is_typed_or_picked_from_the_vendor_list(browser, store):
    invoice_id = next(i["id"] for i in store.list_invoices(REVIEW) if i["vendor_name"].startswith("Cascade"))
    page, errors = _review(browser, invoice_id)
    vendors = page.evaluate(VENDORS)
    target = vendors["list"][-1]
    vendor = page.locator("#vendor-name")
    vendor.fill("")
    word = target["name"].split()[-1] if len(target["name"].split()) > 1 else target["name"]
    vendor.type(word[: max(3, len(word) - 1)].lower())
    shown = _options(page)
    assert shown.count() >= 1
    names = [t.split("\n")[0] for t in shown.all_inner_texts()]
    at = next(i for i, t in enumerate(shown.all_inner_texts()) if t.startswith(target["name"]))
    for _ in range(at + 1):
        page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    assert vendor.input_value() == target["name"], names
    match = page.inner_text("[data-vendor-match]")
    assert "In the vendor list" in match or "Approved before" in match or "Added here" in match, match
    # free text: a name not in the list is kept as typed
    vendor.fill("")
    vendor.type("Zebra Unknown Supplies")
    assert page.locator(".pk-layer").is_hidden()
    page.keyboard.press("Tab")
    assert vendor.input_value() == "Zebra Unknown Supplies"
    if vendors["enforced"]:
        # said once under the field: AP Coder's line, or the check's own note once checked (B-796)
        assert "not in the vendor list" in page.inner_text(".inv-details [data-field=vendor_name]").lower()
    # the currency: picked, or typed
    currency = page.locator("[name=currency][form=inv]")
    currency.fill("")
    currency.type("us")
    assert "US dollar" in page.inner_text(".pk-layer")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    assert currency.input_value() == "USD"
    currency.fill("CHF")
    assert currency.input_value() == "CHF"
    assert errors == []


def test_in_a_browser_the_list_is_not_cut_off_and_flips_above_near_the_bottom(browser, store):
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    field = page.locator(GL).first
    field.scroll_into_view_if_needed()
    page.evaluate("(y) => window.scrollBy(0, y)", 0)
    field.click()
    box = page.locator(".pk-layer").bounding_box()
    assert box["height"] <= 12 * 30 + 60 and box["y"] >= 0 and box["y"] + box["height"] <= LAPTOP["height"]
    # the field low on the screen, just above the approve bar: the list opens above it
    field.evaluate("e => { e.blur(); }")
    bar_top = page.locator(".inv-actionbar").bounding_box()["y"]
    top = field.bounding_box()["y"]
    page.evaluate("(dy) => window.scrollBy(0, dy)", top - (bar_top - 50))
    field.click()
    f = field.bounding_box()
    layer = page.locator(".pk-layer").bounding_box()
    assert layer["y"] + layer["height"] <= f["y"] + 1, (layer, f)
    assert errors == []


def test_in_a_browser_the_accounts_rules_and_statements_selects_are_pickers(browser, store):
    page, errors = _open(browser, "/rules")
    rules = page.locator("select[name=gl_code]").count()
    assert rules >= 3 and page.locator(".pk-input[data-picker-name=gl_code]").count() == rules
    page.locator(".pk-input[data-picker-name=gl_code]").first.click()
    page.keyboard.type(_accounts(store)[0])
    page.keyboard.press("Enter")  # picks: the rules form is not sent
    assert page.locator("select[name=gl_code]").first.input_value() == _accounts(store)[0]
    assert page.url.endswith("/rules")
    page, errors2 = _open(browser, "/statements")
    pick = page.locator(".pk-input[data-picker-name=vendor]").first
    pick.click()
    assert _options(page).count() >= 2
    before = page.locator("select[name=vendor]").first.input_value()
    page.keyboard.press("End")
    page.keyboard.press("Enter")
    assert page.locator("select[name=vendor]").first.input_value() != before
    assert errors == [] and errors2 == []


def test_in_a_browser_checking_shows_while_a_check_runs_and_goes_after_even_when_it_fails(browser, store):
    import time

    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    status = page.locator("[data-checking]")
    assert status.inner_text() == ""

    def slow(route):
        time.sleep(0.6)
        route.continue_()

    page.route("**/check", slow)
    page.fill("[name=invoice_number][form=inv]", "A-1")
    page.wait_for_function("() => document.querySelector('[data-checking]').textContent === 'Checking…'")
    # checked and kept: "Draft saved" and the time (D-76)
    page.wait_for_function("() => document.querySelector('[data-checking]').textContent.startsWith('Draft saved')")
    page.unroute("**/check")

    def failed(route):  # AP Coder not answering
        time.sleep(0.6)
        route.abort()

    page.route("**/check", failed)
    page.fill("[name=invoice_number][form=inv]", "A-2")
    page.wait_for_function("() => document.querySelector('[data-checking]').textContent === 'Checking…'")
    page.wait_for_function("() => document.querySelector('[data-checking]').textContent === ''", timeout=5000)
    assert errors == []


def test_in_a_browser_draft_saved_says_its_time_as_the_server_does_b1596(browser, store):
    """B-1596: "Draft saved 0:37" read as a duration, the 24-hour clock B-997 had put right only in the server's
    wording ("today at 12:37 a.m."): the screen says the time the same way."""
    import datetime as dt

    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    for at, said in ((dt.datetime(2026, 11, 5, 0, 37), "12:37 a.m."), (dt.datetime(2026, 11, 5, 16, 5), "4:05 p.m.")):
        page.clock.set_fixed_time(at)
        with page.expect_response(lambda r: r.url.endswith("/check")):
            page.fill("[name=invoice_number][form=inv]", f"A-{at.hour}")
        page.wait_for_function("() => document.querySelector('[data-checking]').textContent.startsWith('Draft saved')")
        assert page.locator("[data-checking]").inner_text() == f"Draft saved {said}"
    assert errors == []


# --- The second review's findings (B-590, B-593, B-595 to B-597, D-56) -------------------------------------------


def _clean(client, store) -> int:
    """An invoice of the queue that may be approved as it is."""
    for inv in store.list_invoices(REVIEW):
        if client.post(f"/review/{inv['id']}/check", data={}, headers=PAGE).json()["allow"]:
            return inv["id"]
    raise AssertionError("no clean demo invoice")


def _is_open(page) -> bool:
    return page.evaluate("!document.querySelector('.pk-layer')?.hidden && !!document.querySelector('.pk-layer')")


def test_in_a_browser_ctrl_enter_with_the_list_open_approves_the_account_typed(browser, client, store):
    """B-590: an account typed (the list open, its match highlighted), then Ctrl+Enter: the approval sent the old
    account and the list stayed open."""
    invoice_id = _clean(client, store)
    page, errors = _review(browser, invoice_id)
    before = page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value")
    code = next(c for c in _accounts(store) if c != before)
    sent: list[str] = []

    def keep(route):
        sent.append(route.request.post_data or "")
        route.abort()

    page.route("**/approve", keep)
    page.locator(GL).first.click()
    page.keyboard.type(code)
    assert _is_open(page) and _options(page).first.inner_text().startswith(code)
    page.keyboard.press("Control+Enter")
    page.wait_for_function("() => document.querySelector('.pk-layer').hidden")
    wait_until(page, lambda: sent)
    assert sent and _posted_gls_in(sent[0])[0] == code, [_posted_gls_in(s) for s in sent]
    assert page.eval_on_selector("[data-grid=lines] select[name=line_gl]", "s => s.value") == code
    assert errors == []


def _posted_gls_in(body: str) -> list[str]:
    return re.findall(r'name="line_gl"\r\n\r\n([^\r]*)\r\n', body)


def test_in_a_browser_tab_onto_an_account_box_leaves_its_list_closed(browser, store):
    """D-56: tabbing through a grid of 20 lines opened a list on every account box. The list opens on typing, a click,
    Alt+↓, F4, or Enter (Space on a box without an account)."""
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    field = page.locator(GL).first
    page.click("textarea[name=line_description] >> nth=0")
    for _ in range(4):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement.dataset.pickerName") == "line_gl":
            break
    assert page.evaluate("document.activeElement.dataset.pickerName") == "line_gl"
    assert not _is_open(page) and field.get_attribute("aria-expanded") == "false"
    for key in ("Alt+ArrowDown", "F4", "Enter"):
        page.keyboard.press(key)
        assert _is_open(page), key
        page.keyboard.press("Escape")
        assert not _is_open(page), key
    page.keyboard.type("a")
    assert _is_open(page)
    page.keyboard.press("Escape")
    page.click("textarea[name=line_description] >> nth=0")
    field.click()
    assert _is_open(page)
    # Space on a box without an account opens the list (and types no space)
    page.keyboard.press("Escape")
    page.select_option("[data-grid=lines] select[name=line_gl] >> nth=0", UNASSIGNED)
    page.click("textarea[name=line_description] >> nth=0")
    field.focus()
    assert not _is_open(page)
    page.keyboard.press(" ")
    assert _is_open(page) and _options(page).count() > 3
    assert errors == []


def _layer(page):
    return page.locator(".pk-layer").bounding_box()


def test_in_a_browser_an_open_list_follows_its_box_and_closes_once_the_box_scrolls_away(browser, store):
    """B-593: the list stayed where it opened while the page scrolled; its box gone off the screen, a click on the
    list still changed that line."""
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    field = page.locator(GL).first
    field.scroll_into_view_if_needed()
    page.evaluate("window.scrollTo(0, 0)")
    field.click()
    assert _is_open(page)
    page.evaluate("window.scrollBy(0, 60)")
    page.wait_for_timeout(150)
    f, layer = field.bounding_box(), _layer(page)
    assert _is_open(page) and abs(layer["y"] - (f["y"] + f["height"] + 4)) <= 2, (f, layer)
    page.evaluate("window.scrollBy(0, 2000)")  # the box is gone above the screen
    page.wait_for_timeout(150)
    assert not _is_open(page) and field.get_attribute("aria-expanded") == "false"
    # Under the approve bar: closed too.
    low = page.locator(GL).last
    page.evaluate("window.scrollTo(0, 0)")
    bar_top = page.locator(".inv-actionbar").bounding_box()["y"]
    page.evaluate("(dy) => window.scrollBy(0, dy)", low.bounding_box()["y"] - (bar_top - 50))
    low.click()
    assert _is_open(page)
    page.evaluate("window.scrollBy(0, -60)")
    page.wait_for_timeout(150)
    assert low.bounding_box()["y"] > bar_top and not _is_open(page)
    assert errors == []


def test_in_a_browser_a_resize_keeps_the_open_list_on_the_screen_above_the_approve_bar(browser, store):
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    field = page.locator(GL).first
    page.evaluate("window.scrollTo(0, 0)")
    bar_top = page.locator(".inv-actionbar").bounding_box()["y"]
    page.evaluate("(dy) => window.scrollBy(0, dy)", field.bounding_box()["y"] - (bar_top - 300))
    field.click()
    assert _is_open(page)
    for height in (640, 560, 900):
        page.set_viewport_size({"width": 1366, "height": height})
        page.wait_for_timeout(200)
        if not _is_open(page):  # its box gone under the approve bar: closed
            assert field.bounding_box()["y"] + 10 > page.locator(".inv-actionbar").bounding_box()["y"], height
            break
        layer, bar = _layer(page), page.locator(".inv-actionbar").bounding_box()["y"]
        assert layer["y"] >= 0 and layer["y"] + layer["height"] <= bar + 1, (height, layer, bar)
    assert errors == []


def test_in_a_browser_a_vendor_pointed_at_then_tab_keeps_the_name_typed(browser, store):
    """B-595: the vendor typed, the mouse resting on a vendor of the list, then Tab: the name typed was replaced by the
    vendor under the mouse."""
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    vendors = page.evaluate(VENDORS)["list"]
    vendor = page.locator("#vendor-name")
    vendor.fill("")
    typed = vendors[0]["name"][:3].lower()
    vendor.type(typed)
    assert _options(page).count() >= 1
    page.locator(".pk-layer [role=option]").first.hover()
    page.keyboard.press("Tab")
    assert vendor.input_value() == typed
    # A vendor reached with the arrow keys is picked by Tab
    vendor.fill("")
    vendor.type(typed)
    page.keyboard.press("ArrowDown")
    name = page.evaluate("document.querySelector('.pk-option.is-active').title.split(' · ')[0]")
    page.keyboard.press("Tab")
    assert vendor.input_value() == name
    # Enter on a vendor pointed at picks it
    vendor.fill("")
    vendor.type(typed)
    option = page.locator(".pk-layer [role=option]").first
    option.hover()
    name = option.get_attribute("title").split(" · ")[0]
    page.keyboard.press("Enter")
    assert vendor.input_value() == name
    assert errors == []


def test_in_a_browser_the_accounts_used_for_this_vendor_follow_the_vendor_field(browser, store):
    """B-596: "Used for this vendor" kept the vendor of the page as it opened: another vendor picked, the list still
    offered the first one's accounts."""
    first, second = (store.get_invoice(i["id"]) for i in store.list_invoices(REVIEW)[:2])
    assert first["vendor_name"] != second["vendor_name"]
    accounts = _accounts(store)
    approved = copy.deepcopy(first["ai_output"])
    for li in approved["line_items"]:
        li["predicted_gl_code"] = accounts[-1]
    store.approve_invoice(first["id"], approved, "Pat Tester")
    assert invoice_grid.vendor_accounts(store, first["vendor_name"]) == [accounts[-1]]
    assert accounts[-1] not in invoice_grid.vendor_accounts(store, second["vendor_name"])

    page, errors = _review(browser, second["id"])
    vendor = page.locator("#vendor-name")
    with page.expect_response(lambda r: r.url.endswith("/check")) as answered:
        vendor.fill(first["vendor_name"])
        vendor.press("Escape")
    assert answered.value.json()["vendor_accounts"] == [accounts[-1]]
    settle(page)
    page.locator(GL).first.click()
    group = page.locator(".pk-layer [role=group]").first
    assert group.locator(".pk-group").inner_text().lower() == "used for this vendor"
    assert group.locator("[role=option]").all_inner_texts()[0].startswith(accounts[-1])
    assert errors == []


def test_in_a_browser_the_vendor_list_ends_with_add_as_a_new_vendor(browser, store):
    """B-597: while the vendor list showed, it covered "Not in the vendor list: … add it as a new vendor" under the
    field: its last row now says it, and adds the vendor."""
    page, errors = _review(browser, store.list_invoices(REVIEW)[0]["id"])
    vendors = page.evaluate(VENDORS)
    assert vendors["enforced"]
    vendor = page.locator("#vendor-name")
    vendor.fill("")
    vendor.type(vendors["list"][0]["name"][:3].lower())
    last = _options(page).last
    assert last.inner_text().startswith("Not in the vendor list: add as a new vendor")
    assert page.evaluate("document.querySelector('[data-vendor-add]').open") is False
    page.keyboard.press("Tab")  # Tab never picks it
    assert page.evaluate("document.querySelector('[data-vendor-add]').open") is False
    vendor.fill("")
    vendor.type(vendors["list"][0]["name"][:3].lower())
    _options(page).last.click()
    page.wait_for_function("document.querySelector('[data-vendor-add]').open")
    typed = vendors["list"][0]["name"][:3].lower()  # filled by its "toggle", a moment after it opened
    wait_until(page, lambda: page.input_value("[data-new=name]") == typed)
    assert page.input_value("[data-new=name]") == typed
    assert not _is_open(page)
    # The name of a vendor of the list, typed in full: nothing to add
    vendor.fill("")
    page.keyboard.press("Escape")
    vendor.fill(vendors["list"][0]["name"][:-1])
    vendor.type(vendors["list"][0]["name"][-1])
    assert not any(t.startswith("Not in the vendor list") for t in _options(page).all_inner_texts())
    assert errors == []


# --- The vendor list fetched as the screen opens (D-160) -------------------------------------------------------------

VENDOR_LIST = "**/review/vendors.json*"
MATCH = "[data-vendor-match]"
SAID = "[data-vendor-match] > span:not(.ms)"  # what the line under the vendor field says, its icon aside


def _agence(store):
    """The Agence invoice (its vendor in the vendor master), and a vendor of the list the page doesn't name."""
    from ap_coder.core.memory import vendor_key
    from ap_coder.web.pages.invoice_lookups import business_number, vendor_options

    inv = store.get_invoice(next(i["id"] for i in store.list_invoices(REVIEW) if "Agence" in (i["vendor_name"] or "")))
    number = business_number((inv["ai_output"] or {}).get("gst_hst_registration_number"))
    other = next(
        v
        for v in vendor_options(store)["list"]
        if v["key"] != vendor_key(inv["vendor_name"]) and business_number(v["gst"]) != number and v["id"]
    )
    return inv, other


def _held_open(browser, invoice_id, route, retry_ms=None, clock=False):
    """The review screen with its vendor list's requests answered by ``route(route, n)`` (n: from 1). ``clock``: the
    page's time is Playwright's, moved on with ``page.clock``; "paused": it moves on only so, never while the test
    works (B-2854)."""
    chromium, base = browser
    page = chromium.new_page(viewport=LAPTOP)
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.asked = []
    page.route(VENDOR_LIST, lambda r: page.asked.append(r.request.url) or route(r, len(page.asked)))
    if retry_ms is not None:
        page.add_init_script(f"window.AP_VENDORS_RETRY_MS = {retry_ms}")
    if clock:
        page.clock.install()
    if clock == "paused":
        page.clock.pause_at(time.time() + 5)  # (a moment ahead: the time can't go back)
    page.goto(f"{base}/review/{invoice_id}")
    page.wait_for_selector(".iv-sheet:not(.loading)")
    wait_until(page, lambda: page.asked)
    return page, errors


def test_in_a_browser_the_vendor_list_comes_after_the_page_and_a_list_opened_before_it_is_drawn_again(browser, store):
    """The page holds only the vendors it names as it opens (#vendor-seed): the line under the vendor field is right
    at once for the invoice's vendor. Another vendor typed before the list came is "Checking the vendor list…" (never
    "Not in the vendor list"), and a vendor list opened meanwhile shows the vendors once they come. Fetched once."""
    inv, other = _agence(store)
    held = []
    page, errors = _held_open(browser, inv["id"], lambda r, n: held.append(r))
    match = page.locator(SAID)
    assert "In the vendor list" in match.inner_text()  # the invoice's own vendor, from the page
    vendor = page.locator("#vendor-name")
    vendor.fill(other["name"])
    assert match.inner_text() == "Checking the vendor list…"
    assert "warn" not in page.get_attribute(MATCH, "class")
    vendor.fill("")
    vendor.type(other["name"][:4].lower())  # the vendor list opened: nothing of it here yet
    assert page.locator(".pk-layer").is_hidden()
    held[0].continue_()
    wait_until(page, lambda: _options(page).count() > 0)
    names = [t.split("\n")[0] for t in _options(page).all_inner_texts()]
    assert other["name"] in names and names[-1].startswith("Not in the vendor list: add as a new vendor")
    _options(page).nth(names.index(other["name"])).click()
    wait_until(page, lambda: other["id"] in match.inner_text())
    assert match.inner_text().startswith("In the vendor list") and len(page.asked) == 1
    assert errors == []


def test_in_a_browser_a_vendor_added_before_the_vendor_list_came_is_kept_when_it_comes(browser, store, client):
    """The vendor list fetched before a vendor was added on the screen: the vendor added stays in it, and the line
    says so from the moment it is added."""
    inv, other = _agence(store)
    before = client.get(json.loads(re.search(r'id="vendor-seed">(.*?)</script>', client.get(
        f"/review/{inv['id']}").text, re.S)[1])["url"]).text  # fmt: skip
    held = []
    page, errors = _held_open(browser, inv["id"], lambda r, n: held.append(r))
    page.click("[data-vendor-add] > summary")
    page.fill("[data-new=name]", "Brand New Supply Co")
    page.click("[data-new-go]")
    match = page.locator(SAID)
    wait_until(page, lambda: "Added here" in match.inner_text())
    held[0].fulfill(status=200, content_type="application/json", body=before)  # the list as it was before
    wait_until(page, lambda: page.evaluate("document.querySelector('#vendor-name').value") == "Brand New Supply Co")
    settle(page)  # the list drawn
    assert "Added here, not in JD Edwards yet" in match.inner_text()
    vendor = page.locator("#vendor-name")
    vendor.fill("")
    vendor.type("brand new")
    offered = [t.split("\n")[0] for t in _options(page).all_inner_texts()]
    assert offered[0] == "Brand New Supply Co" and not [t for t in offered[1:] if not t.startswith("Not in the")]
    vendor.fill("")
    vendor.type(other["name"][:4].lower())  # and the list's vendors are here
    assert other["name"] in [t.split("\n")[0] for t in _options(page).all_inner_texts()]
    assert errors == []


def test_in_a_browser_add_new_vendor_fills_the_tax_numbers_ap_gave_the_vendor(browser, store):
    """B-2549: Add new vendor keeps the GST/HST, QST and PST numbers AP gave the vendor on the Vendors page where the
    dialog's boxes are blank, but the screen took the dialog's blank boxes as the vendor's and, the vendor typed
    already, filled nothing: the numbers kept showed only once the invoice was opened again. They fill the blank
    boxes at once now."""
    invoice_id = store.list_invoices(REVIEW)[0]["id"]
    blank = dict.fromkeys(("gst_hst_registration_number", "qst_registration_number", "pst_registration_number"), "")
    _set_output(store, invoice_id, {**store.get_invoice(invoice_id)["ai_output"], **blank,
                                    "vendor_name": "Unlisted Supply Co"})  # fmt: skip
    store.save_vendor("cascade cloudworks", "Cascade Cloudworks", expected_gst="123456789RT0001",
                      qst_number="1234567890TQ0001", pst_number="PST-1", province="QC")  # fmt: skip
    page, errors = _review(browser, invoice_id)
    # The check of the name typed fills the numbers AP gave the vendor (B-2638): held, as on a slow server, so the
    # dialog opens with its boxes blank (the test raced the check before, and lost on a slow runner: B-2853)
    held: list = []
    page.route("**/check", lambda r: held.append(r) if held is not None else r.continue_())
    page.fill("#vendor-name", "Cascade Cloudworks")
    page.dispatch_event("#vendor-name", "change")  # the name typed and left: not in the vendor list
    page.keyboard.press("Escape")
    wait_until(page, lambda: held)
    assert [page.input_value(f"[name={n}]") for n in blank] == ["", "", ""]
    page.click("[data-vendor-add] > summary")  # (the dialog fills its name as it opens: waited for, not raced)
    wait_until(page, lambda: page.input_value("[data-new=name]") == "Cascade Cloudworks")
    assert page.input_value("[data-new=gst]") == ""
    page.click("[data-new-go]")
    wait_until(page, lambda: "Added here" in page.locator(SAID).inner_text())
    wait_until(page, lambda: page.input_value("[name=gst_hst_registration_number]") != "")
    kept = ["123456789RT0001", "1234567890TQ0001", "PST-1"]
    assert [page.input_value(f"[name={n}]") for n in blank] == kept  # from the vendor added, the check still held
    held, holding = None, held  # the checks go through from now on
    for route in holding:
        route.continue_()
    settle(page)
    assert [page.input_value(f"[name={n}]") for n in blank] == kept
    assert errors == []


@pytest.mark.parametrize("failure", ["dropped", "500", "502", "503"])
def test_in_a_browser_a_vendor_list_that_did_not_come_is_asked_for_again_at_the_next_need(browser, store, failure):
    """A fetch that failed (dropped, an error, the company server's proxy busy) left the screen with only the
    vendors the page named. Meanwhile, with a vendor master, the line says the list could not be loaded, never "Not
    in the vendor list" nor whose GST/HST number is printed, and the vendor list offers no "add as a new vendor"; the
    next need (the vendor typed, the list opened), a while after the failure, asks for it again."""
    inv, other = _agence(store)

    def answer(route, n):
        if n > 1:
            route.continue_()
        elif failure == "dropped":
            route.abort()
        else:
            route.fulfill(status=int(failure), body="busy")

    page, errors = _held_open(browser, inv["id"], answer, retry_ms=60_000)
    match = page.locator(SAID)
    settle(page)  # the fetch as it opened failed, the opening check answered
    vendor = page.locator("#vendor-name")
    vendor.fill(other["name"])
    said = match.inner_text()
    assert said == "Couldn't load the vendor list: the check on approval still compares the vendor with it.", said
    assert "warn" in page.get_attribute(MATCH, "class") and len(page.asked) == 1
    vendor.fill("")
    vendor.type(other["name"][:4].lower())
    assert not any(t.startswith("Not in the vendor list") for t in _options(page).all_inner_texts())
    page.keyboard.press("Escape")
    vendor.fill(other["name"][:-1])
    assert len(page.asked) == 1  # not again so soon after it failed
    page.evaluate("window.AP_VENDORS_RETRY_MS = 0")  # (5 s in use)
    vendor.fill(other["name"])  # a need, the wait over: asked for again
    wait_until(page, lambda: other["id"] in match.inner_text())
    assert match.inner_text().startswith("In the vendor list") and len(page.asked) == 2
    assert errors == []


def test_in_a_browser_a_failed_vendor_list_is_asked_for_again_though_the_clocks_time_was_set_back(browser, store):
    """B-1718: the wait before the vendor list is asked for again was timed by the computer's clock: set back after a
    failure (a time sync, someone changing the time), the list wasn't asked for again until the clock caught up (an
    hour back: an hour of "Couldn't load the vendor list" and no "add as a new vendor"). The wait is timed as it
    passes."""
    inv, other = _agence(store)
    page, errors = _held_open(browser, inv["id"], lambda r, n: r.abort() if n == 1 else r.continue_(), clock=True)
    match = page.locator(SAID)
    vendor = page.locator("#vendor-name")
    vendor.fill(other["name"])
    wait_until(page, lambda: match.inner_text().startswith("Couldn't load the vendor list"))
    page.clock.set_system_time((page.evaluate("Date.now()") - 3_600_000) / 1000)  # an hour back (in seconds)
    page.clock.run_for(5_100)
    vendor.fill(other["name"][:-1])  # a need, the wait over: asked for again
    wait_until(page, lambda: len(page.asked) == 2)
    assert len(page.asked) == 2
    vendor.fill(other["name"])
    wait_until(page, lambda: other["id"] in match.inner_text())
    assert match.inner_text().startswith("In the vendor list"), match.inner_text()
    assert errors == []


def test_in_a_browser_a_vendor_list_that_never_comes_is_asked_for_a_few_times_only(browser, store):
    inv, other = _agence(store)
    page, errors = _held_open(browser, inv["id"], lambda r, n: r.fulfill(status=503, body="busy"), retry_ms=20)
    vendor = page.locator("#vendor-name")
    for n in range(12):
        page.wait_for_timeout(60)
        vendor.fill(other["name"][: 3 + n])
    page.wait_for_timeout(200)
    assert len(page.asked) == 5
    assert page.inner_text(SAID).startswith("Couldn't load the vendor list")
    assert errors == []


def test_in_a_browser_a_vendor_list_that_takes_too_long_is_given_up_and_asked_for_again(browser, store):
    """A busy company server: the fetch is given up after 30 seconds, as a failure (asked for again 5 s on)."""
    inv, other = _agence(store)
    held = []
    # the page's time stands still but for run_for: the test's own steps never count in the list's 30 s (on a slow
    # runner they took more than the 1 s the 29 below leaves, and the list was given up before it looked: B-2854)
    page, errors = _held_open(browser, inv["id"], lambda r, n: held.append(r), clock="paused")
    match = page.locator(SAID)
    vendor = page.locator("#vendor-name")
    vendor.fill(other["name"])
    assert match.inner_text() == "Checking the vendor list…"
    page.clock.run_for(29_000)
    assert match.inner_text() == "Checking the vendor list…"
    page.clock.run_for(1_500)
    wait_until(page, lambda: match.inner_text().startswith("Couldn't load the vendor list"))
    page.clock.run_for(5_100)
    vendor.fill(other["name"][:-1])
    wait_until(page, lambda: len(page.asked) == 2)
    assert match.inner_text() == "Checking the vendor list…"
    held[1].continue_()
    vendor.fill(other["name"])
    wait_until(page, lambda: other["id"] in match.inner_text())
    assert errors == []
