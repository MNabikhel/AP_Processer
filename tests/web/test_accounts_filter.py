"""GL accounts & tax: the list's category filter. A chart with many title accounts gives many categories, so the page
draws one search box and one list of the categories (most used first) instead of a pill a category. The filter only
hides rows in the browser: every row stays in the form, so Save still posts the whole list (B-655, D-415)."""

import re

import pytest

from ap_coder.web.app import create_app
from tests.browser import browser_on, wait_until
from tests.webclient import web_settings

CATEGORIES = 40  # made-up title accounts
PER = 3  # accounts under each


def _chart(store, table: str = "gl_accounts") -> list[dict]:
    rows = [
        {"code": f"7{c:02d}{n}", "description": f"Made-up expense {c}-{n}", "category": f"Title account {c}"}
        for c in range(CATEGORIES)
        for n in range(PER)
    ]
    rows += [{"code": "9990", "description": "Loose account", "category": ""}]  # one with no category
    rows += [{"code": f"80{n}", "description": "Most used", "category": "Big group"} for n in range(5)]
    store.save_accounts(table, rows)
    return rows


def _options(html: str, select_id: str) -> list[str]:
    select = re.search(rf'<select[^>]*id="{select_id}"[^>]*>(.*?)</select>', html, re.S)
    assert select, f"no select {select_id}"
    return re.findall(r"<option[^>]*>([^<]*)</option>", select.group(1))


def test_the_gl_list_draws_one_category_filter_instead_of_a_pill_a_category(client, store):
    _chart(store)
    page = client.get("/accounts").text
    assert "apc-pill gray'>Title account" not in page  # no pill a category
    options = _options(page, "accounts-category")
    assert len(options) == CATEGORIES + 2 + 1  # the made-up titles, "Big group", "Uncategorised", and "All"
    assert options[0] == f"All categories ({CATEGORIES + 1})"  # "Uncategorised" is not counted, as on the tile
    assert options[1] == "Big group · 5"  # most used first
    assert "Uncategorised · 1" in options and "Title account 7 · 3" in options
    bar = re.search(r'<div[^>]*id="accounts-filter"[^>]*>', page).group(0)
    assert "hidden" in bar  # shown by accounts.js: without JavaScript the page is the plain list
    assert 'id="accounts-search"' in page and "Find a code, description or category" in page
    rows = CATEGORIES * PER + 6
    assert f"Showing {rows} of {rows}" in page
    assert page.count('name="code"') >= rows  # every row is drawn in the form


def test_all_categories_counts_the_categories_as_the_gl_tile_does(client, store):
    _chart(store)  # 41 made-up categories, and one account with none
    page = client.get("/accounts").text
    assert f"{CATEGORIES + 1} categories" in page  # the GL accounts tile
    assert _options(page, "accounts-category")[0] == f"All categories ({CATEGORIES + 1})"  # the same count (B-3704)


def test_the_cost_center_list_draws_the_same_filter(client, store):
    _chart(store, "cost_centers")
    page = client.get("/accounts?tab=cc").text
    options = _options(page, "accounts-category")
    assert options[0] == f"All categories ({CATEGORIES + 1})" and "Title account 0 · 3" in options


def test_an_empty_list_draws_no_filter(client):
    assert 'id="accounts-filter"' not in client.get("/accounts").text


@pytest.fixture
def browser(chromium, store):
    with browser_on(chromium, create_app(web_settings(), store, start_reader=False)) as opened:
        yield opened


def _shown(page) -> list[str]:
    return page.eval_on_selector_all(
        "#accounts-form tbody tr:not([hidden]) input[name=code]", "els => els.map((e) => e.value)"
    )


@pytest.mark.slow
def test_in_a_browser_the_filter_hides_rows_and_a_save_with_a_filter_on_keeps_every_row(browser, store):
    rows = _chart(store)
    chromium, base = browser
    page = chromium.new_page(viewport={"width": 1366, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/accounts")
    assert page.is_visible("#accounts-filter")
    blank = page.locator("#accounts-form tbody tr.new").count()
    assert blank > 0

    page.fill("#accounts-search", "title account 7")  # also matches no other made-up title: 7 only
    wait_until(page, lambda: len(_shown(page)) == PER + blank)
    assert sorted(c for c in _shown(page) if c) == ["7070", "7071", "7072"]  # and the blank new rows
    assert page.inner_text("#accounts-shown") == f"Showing {PER} of {len(rows)}"

    page.fill("#accounts-search", "")
    page.select_option("#accounts-category", "Uncategorised")
    wait_until(page, lambda: [c for c in _shown(page) if c] == ["9990"])

    # a filter on, one shown description changed: Save posts every row, so none is lost
    page.fill("#accounts-form tbody tr:not([hidden]):not(.new) input[name=description]", "Loose account, renamed")
    with page.expect_navigation():
        page.click("#accounts-form button[type=submit]")
    saved = {a["code"]: a for a in store.list_accounts("gl_accounts")}
    assert len(saved) == len(rows)
    assert saved["9990"]["description"] == "Loose account, renamed"
    assert saved["7071"]["category"] == "Title account 7"
    assert not errors
