"""The page's width: every page fills a wide window (no cap on ``.main``), while its running text and its form fields
are never wider than the widest a 1912 px window gives them (``--measure``), so nothing moves at 1912 px or narrower
(D-420). Swept in a real Chromium on the made-up company's pages."""

import pytest

from ap_coder.web.app import create_app
from tests.browser import browser_on, settle
from tests.webclient import web_settings

pytestmark = pytest.mark.slow

PAGES = ("/exports", "/accounts", "/review", "/jde-files", "/settings/jde")
MEASURE = 1768  # the folded menu's content width under the old cap: 1848 less 40 px of padding a side
RAIL, FOLDED = 256, 64

LOOK = """() => {
  const main = document.querySelector(".main").getBoundingClientRect();
  const de = document.documentElement;
  const widest = (selector) => Math.max(0, ...[...document.querySelectorAll(selector)]
    .filter((e) => !e.closest("table") && e.getClientRects().length)
    .map((e) => e.getBoundingClientRect().width));
  return {
    left: main.left, right: main.right, width: main.width, client: de.clientWidth, scroll: de.scrollWidth,
    text: widest(".main :is(p, ul:not([class]), ol:not([class]), .st-steps, label.check, .flash > div, .st-note)"),
    rows: [...document.querySelectorAll(".rq-list > li")].map((e) => e.getBoundingClientRect().width),
    list: document.querySelector(".rq-list")?.getBoundingClientRect().width,
    fields: widest(".main .field, .main input:not([type=checkbox]):not([type=radio]), .main select, .main textarea"),
  };
}"""


@pytest.fixture
def browser(chromium, chart_company):
    with browser_on(chromium, create_app(web_settings(), chart_company.store, start_reader=False)) as opened:
        yield opened


def _look(browser, width: int, folded: bool = False) -> dict[str, dict]:
    chromium, base = browser
    page = chromium.new_page(viewport={"width": width, "height": 900})
    seen = {}
    for address in PAGES:
        page.goto(base + address)
        settle(page)
        if folded:
            page.evaluate("document.documentElement.classList.add('menu-folded')")
        seen[address] = page.evaluate(LOOK)
    page.close()
    return seen


@pytest.mark.parametrize("width", [2560, 3840])
def test_in_a_browser_every_page_fills_a_wide_window_and_keeps_its_text_and_fields_to_a_measure(browser, width):
    for address, seen in _look(browser, width).items():
        assert seen["scroll"] <= seen["client"], f"{address} scrolls sideways at {width}"
        assert seen["right"] >= seen["client"] - 1, f"{address} stops at {seen['right']} in {seen['client']} px"
        assert seen["text"] <= MEASURE + 0.5, f"{address}: a line of text {seen['text']} px wide at {width}"
        assert seen["fields"] <= MEASURE + 0.5, f"{address}: a field {seen['fields']} px wide at {width}"
        assert all(row == seen["list"] for row in seen["rows"]), f"{address}: a queue row narrower than its list"


@pytest.mark.parametrize(("width", "folded"), [(1366, False), (1912, False), (1912, True)])
def test_in_a_browser_a_window_of_1912_px_or_narrower_is_laid_out_as_before(browser, width, folded):
    rail, cap = (FOLDED, 1848) if folded else (RAIL, 1656)
    for address, seen in _look(browser, width, folded).items():
        assert seen["left"] == rail and seen["width"] == min(seen["client"] - rail, cap), address
