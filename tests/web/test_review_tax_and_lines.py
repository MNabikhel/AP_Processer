"""The review screen with a chart of accounts in a real browser, on the made-up company (the ``chart_company``
fixture): the printed tax corrected under the lines, with the tax total kept in step (D-418); the place of supply
beside the lines (D-421); the invoice and lines cards named and set apart (D-424); the line in hand shown on the
page (B-3701, B-3713); the keyboard's way through: Tab, Enter and Ctrl+Enter; the supplier's tax numbers on the line
under the Supplier box (D-428)."""

import re

import pytest

from ap_coder.core.store import APPROVED, REVIEW
from ap_coder.web.app import create_app
from tests.browser import browser_on, settle, wait_until
from tests.webclient import web_settings

pytestmark = pytest.mark.slow

MENU = ".cm[role=menu]"
TAX_ROWS = '[data-grid="taxes"] > tr'


@pytest.fixture
def browser(chromium, chart_company):
    with browser_on(chromium, create_app(web_settings(), chart_company.store, start_reader=False)) as opened:
        yield opened


def _review(browser, chart_company, name: str, width: int = 1366, height: int = 768):
    chromium, base = browser
    page = chromium.new_page(viewport={"width": width, "height": height})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/review/{chart_company.invoices[name][1]}")
    settle(page)  # the opening check has answered
    return page, errors


def _value(page, selector: str) -> str:
    return page.locator(selector).first.input_value()


def _fold_open(page) -> bool:
    return page.evaluate("document.querySelector('details.inv-taxtable').open")


def test_in_a_browser_correct_the_printed_tax_opens_its_rows_and_one_row_and_the_tax_total_follow_each_other(
    browser, chart_company
):
    page, errors = _review(browser, chart_company, "one_line")
    assert page.locator(TAX_ROWS).count() == 1 and not _fold_open(page)
    page.click("[data-correct-tax]")
    wait_until(page, lambda: page.evaluate("document.activeElement.name") == "tax_amount")
    assert _fold_open(page)
    page.fill(f'{TAX_ROWS} [name="tax_amount"]', "211.17")
    assert _value(page, '[name="tax_total"]') == "211.17"  # the header follows the row typed
    settle(page)
    assert "TAX_LINES_TOTAL_MISMATCH" not in page.inner_html("[data-live=checks]")
    page.fill('[name="tax_total"]', "198.42")
    assert _value(page, f'{TAX_ROWS} [name="tax_amount"]') == "198.42"  # the one row follows the total typed
    settle(page)
    assert "TAX_LINES_TOTAL_MISMATCH" not in page.inner_html("[data-live=checks]")
    assert errors == []


def test_in_a_browser_with_two_printed_taxes_a_total_typed_moves_neither_and_the_finding_opens_the_rows(
    browser, chart_company
):
    page, errors = _review(browser, chart_company, "quebec")
    amounts = [box.input_value() for box in page.locator(f'{TAX_ROWS} [name="tax_amount"]').all()]
    assert len(amounts) == 2
    page.fill('[name="tax_total"]', "171.03")
    settle(page)
    assert [box.input_value() for box in page.locator(f'{TAX_ROWS} [name="tax_amount"]').all()] == amounts
    finding = page.locator('[data-live=checks] li[data-code="TAX_LINES_TOTAL_MISMATCH"]')
    assert finding.count() == 1 and not _fold_open(page)
    finding.click(button="right")
    page.wait_for_selector(MENU)
    page.click(f"{MENU} [data-cm='goto-tax']")
    wait_until(page, lambda: page.evaluate("document.activeElement.name") == "tax_amount")
    assert _fold_open(page)
    assert errors == []


def _amounts(page) -> list[str]:
    return [box.input_value() for box in page.locator(f'{TAX_ROWS} [name="tax_amount"]').all()]


def _posted(request) -> dict[str, list[str]]:
    from urllib.parse import parse_qs

    body = request.post_data or ""
    if "multipart/form-data" in (request.headers.get("content-type") or ""):
        fields = re.findall(r'name="([^"]+)"\r\n\r\n(.*?)\r\n--', body, flags=re.S)
        return {k: [v for n, v in fields if n == k] for k, _ in fields}
    return parse_qs(body, keep_blank_values=True)


def test_in_a_browser_the_tax_total_emptied_puts_the_one_tax_line_back_and_a_total_typed_later_is_followed(
    browser, chart_company
):
    """B-3719: the Tax total emptied with Backspace left the one tax line at what the last key left (a tax nobody
    typed), and a total typed after the box was left again moved it no more."""
    page, errors = _review(browser, chart_company, "one_line")
    held = _amounts(page)
    assert len(held) == 1 and _value(page, '[name="tax_total"]') == held[0]
    box = page.locator('[name="tax_total"]')
    box.click()
    box.press("End")
    for _ in range(len(held[0])):
        box.press("Backspace")
    assert box.input_value() == "" and _amounts(page) == held  # put back to what it held as the box was entered
    page.locator('[name="invoice_number"]').click()
    settle(page)
    assert _amounts(page) == held and box.input_value() == ""
    box.click()
    box.press_sequentially("57.31", delay=10)
    with page.expect_request(lambda r: r.url.endswith("/check")) as sent:
        box.press("Tab")
    settle(page)
    assert _amounts(page) == ["57.31"] and box.input_value() == "57.31"
    posted = _posted(sent.value)  # what the server is sent is what is shown
    assert posted["tax_total"] == ["57.31"] and posted["tax_amount"] == ["57.31"]
    assert errors == []


def test_in_a_browser_the_tax_total_typed_over_pasted_or_undone_leaves_the_one_tax_line_at_the_total(
    browser, chart_company
):
    page, errors = _review(browser, chart_company, "one_line")
    held = _amounts(page)
    box = page.locator('[name="tax_total"]')
    box.click()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("63.08")
    assert _amounts(page) == ["63.08"]
    for _ in range(8):  # the box's own undo, a key at a time back to the total as it was: the line with it
        if box.input_value() != held[0]:
            page.keyboard.press("ControlOrMeta+z")
    assert box.input_value() == held[0]
    assert _amounts(page) == held
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.insert_text("71.94")  # as a paste puts it
    assert _amounts(page) == ["71.94"]
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.press("Backspace")
    assert _amounts(page) == held
    page.keyboard.type("8")
    with page.expect_request(lambda r: r.url.endswith("/check")) as sent:
        page.keyboard.press("Tab")
    settle(page)
    assert _amounts(page) == ["8.00"] and _posted(sent.value)["tax_amount"] == ["8.00"]
    assert errors == []


def test_in_a_browser_approving_after_the_tax_total_was_emptied_and_pasted_back_posts_and_keeps_what_is_shown(
    browser, chart_company
):
    """B-3719: the Tax total emptied, the box left, entered again and the total pasted back: the one tax line is the
    total again, and the approval posts and keeps the amounts the two boxes show."""
    from ap_coder.core.store import APPROVED

    store, invoice_id = chart_company.store, chart_company.invoices["one_line"][1]
    page, errors = _review(browser, chart_company, "one_line")
    held = _amounts(page)
    box = page.locator('[name="tax_total"]')
    box.click()
    box.press("End")
    for _ in range(len(held[0])):
        box.press("Backspace")
    page.locator('[name="invoice_number"]').click()
    settle(page)
    box.click()
    page.keyboard.insert_text(held[0])  # as a paste puts it
    page.locator('[name="invoice_number"]').click()
    settle(page)
    assert _amounts(page) == held and box.input_value() == held[0]
    assert not page.is_disabled("[data-approve]")
    with page.expect_request(lambda r: r.url.endswith("/approve")) as sent:
        page.click("[data-approve]")
    posted = _posted(sent.value)
    assert posted["tax_total"] == held and posted["tax_amount"] == held
    wait_until(page, lambda: store.get_invoice(invoice_id)["status"] == APPROVED, 10)
    kept = store.get_invoice(invoice_id)
    assert kept["status"] == APPROVED
    assert kept["final_output"]["tax_total"] == float(held[0])
    assert [tax["tax_amount"] for tax in kept["final_output"]["tax_lines"]] == [float(held[0])]
    assert errors == []


def test_in_a_browser_with_two_printed_taxes_an_emptied_total_moves_neither(browser, chart_company):
    page, errors = _review(browser, chart_company, "quebec")
    amounts = _amounts(page)
    assert len(amounts) == 2
    box = page.locator('[name="tax_total"]')
    box.click()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.press("Backspace")
    page.locator('[name="invoice_number"]').click()
    settle(page)
    box.click()
    box.press_sequentially("12.5", delay=10)
    assert _amounts(page) == amounts
    assert errors == []


def test_in_a_browser_go_to_the_tax_lines_from_what_jd_edwards_gets_opens_the_folded_rows(browser, chart_company):
    page, errors = _review(browser, chart_company, "one_line")
    page.click('details[data-fold="posting"] > summary')
    row = page.locator('[data-live="posting"] tbody tr[data-post-line=""]').first
    row.click(button="right")
    page.wait_for_selector(MENU)
    page.click(f"{MENU} [data-cm='goto']")
    wait_until(page, lambda: page.evaluate("document.activeElement.name") == "tax_amount")
    assert _fold_open(page)
    assert errors == []


def test_in_a_browser_a_tax_amount_the_browser_refuses_opens_the_folded_rows_so_its_message_shows(
    browser, chart_company
):
    page, errors = _review(browser, chart_company, "one_line")
    page.evaluate("""() => { const box = document.querySelector('[data-grid="taxes"] [name="tax_amount"]');
      box.value = '41.875'; box.form.reportValidity(); }""")
    assert _fold_open(page)
    assert errors == []


def _tax_options(page) -> list[str]:
    return page.eval_on_selector_all(
        "[data-grid=lines] select[data-tax-code] >> nth=0 >> option", "o => o.map(x => x.textContent)"
    )


def test_in_a_browser_the_place_of_supply_beside_the_lines_refills_each_tax_box_and_keeps_each_lines_pick(
    browser, chart_company
):
    page, errors = _review(browser, chart_company, "one_line")
    select = page.locator('.inv-lines select[name="ship_to_province"]')
    assert select.is_visible()
    picked = page.locator("[data-grid=lines] select[data-tax-code]").first.input_value()
    with page.expect_response(lambda r: r.url.endswith("/check")):
        select.select_option("ON")
    settle(page)
    wait_until(page, lambda: "HST" in _tax_options(page))  # the boxes are drawn again after the check's answer
    assert "HST" in _tax_options(page)
    assert page.locator("[data-grid=lines] select[data-tax-code]").first.input_value() == picked
    assert page.locator("[data-supply-said]").text_content().startswith("ON")
    assert errors == []


def test_in_a_browser_the_blank_place_of_supply_picked_says_the_province_in_force_once_checked(browser, chart_company):
    """B-3716: the Quebec invoice's ship-to is printed, Settings' province is Alberta: the blank choice says
    Alberta before it is picked, and once the check answers the select, More details and the why all say Alberta."""
    page, errors = _review(browser, chart_company, "quebec")
    select = page.locator('.inv-lines select[name="ship_to_province"]')
    blank = "[...document.querySelector('[name=ship_to_province]').options].find((o) => !o.value).textContent"
    assert select.input_value() == "QC" and page.evaluate(blank) == "Not printed: AB · Alberta"
    with page.expect_response(lambda r: r.url.endswith("/check")):
        select.select_option("")
    settle(page)
    shown = "document.querySelector('[name=ship_to_province]').selectedOptions[0].textContent"
    wait_until(page, lambda: page.locator("[data-supply-said]").text_content() == "AB · Alberta")
    assert page.evaluate(shown) == "Not printed: AB · Alberta"
    why = page.locator(".inv-supply-why")
    assert why.text_content().startswith("your province (Settings)")
    assert why.get_attribute("title") == why.text_content()
    with page.expect_response(lambda r: r.url.endswith("/check")):
        select.select_option("ON")
    settle(page)
    wait_until(page, lambda: page.locator("[data-supply-said]").text_content() == "ON · Ontario")
    assert page.evaluate(blank) == "Not printed: AB · Alberta"
    assert why.text_content().startswith("the invoice's ship-to")
    assert errors == []


def test_in_a_browser_the_invoice_and_lines_cards_are_further_apart_than_the_rows_inside_them(browser, chart_company):
    page, errors = _review(browser, chart_company, "four_lines")
    gaps = page.evaluate("""() => {
      const box = (s) => document.querySelector(s).getBoundingClientRect();
      const rows = [...document.querySelectorAll('.inv-head > *')].filter((e) => e.getClientRects().length)
        .map((e) => e.getBoundingClientRect());
      const inside = Math.max(...rows.slice(1).map((r, i) => r.top - rows[i].bottom));
      return [box('.inv-lines').top - box('.inv-head').bottom, inside];
    }""")
    between, inside = gaps
    assert between >= 28 and between >= 3 * inside, gaps
    assert page.locator(".inv-lines .inv-card-head select[name=ship_to_province]").is_visible()
    assert errors == []


# --- the line in hand shown on the page -----------------------------------------------------------------------------

ROW = '[data-grid="lines"] > tr'
LIT = ".iv-lg.on"


def _lit(page) -> list[str]:
    return page.eval_on_selector_all(LIT, "gs => gs.map((g) => g.dataset.idx)")


def _marked(page) -> list[int]:
    return page.eval_on_selector_all(
        ROW, "rows => rows.flatMap((r, i) => r.classList.contains('inv-row-on') ? [i] : [])"
    )


def test_in_a_browser_clicking_a_lines_number_outlines_it_on_the_page_while_the_row_keeps_the_focus(
    browser, chart_company
):
    page, errors = _review(browser, chart_company, "four_lines")
    page.wait_for_selector(".iv-lg")
    number = page.locator(ROW).nth(1).locator("td.c-no")
    number.evaluate("(cell) => cell.scrollIntoView({block: 'center'})")  # clear of the approve bar
    number.click()
    page.wait_for_selector(LIT)
    assert _marked(page) == [1] and len(_lit(page)) == 1
    lit = _lit(page)
    page.locator(ROW).nth(1).locator("[data-remark-box]").focus()  # within the row: still lit, never on a timer
    page.wait_for_function("() => document.activeElement.matches('[data-remark-box]')")
    assert _lit(page) == lit and _marked(page) == [1]
    page.locator('[name="tax_total"]').focus()  # out of the row: both go
    page.wait_for_selector(LIT, state="detached")
    assert _marked(page) == []
    assert errors == []


def test_in_a_browser_a_line_on_the_second_page_turns_the_viewer_to_it_on_focus_never_on_hover(
    browser, chart_company, tmp_path
):
    from ap_coder.ai.pipeline import InvoicePipeline
    from tests.pdfs import long_invoice

    store = chart_company.store
    path, _, _ = long_invoice(tmp_path, 2, per_page=5, number="RW-55017")
    invoice_id = InvoicePipeline(web_settings(), store.reference_data(), store=store).process(path).invoice_id
    chromium, base = browser
    page = chromium.new_page(viewport={"width": 1366, "height": 768})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/review/{invoice_id}")
    settle(page)
    page.wait_for_selector(".iv-lg")
    shown = page.eval_on_selector_all(".iv-lg", "gs => gs.map((g) => g.dataset.idx)")
    last = page.locator(ROW).count() - 1
    assert last >= 5 and str(last) not in shown  # the last line is on page 2, not drawn on page 1
    page.locator(ROW).nth(last).hover()
    assert page.eval_on_selector_all(".iv-lg", "gs => gs.map((g) => g.dataset.idx)") == shown  # no page turned
    page.locator(ROW).nth(last).locator("input[data-account]").focus()
    page.wait_for_selector(f'.iv-lg.on[data-idx="{last}"]')
    assert _marked(page) == [last]
    assert errors == []


def test_in_a_browser_a_line_with_no_place_on_the_page_lights_nothing_and_says_so(browser, chart_company):
    page, errors = _review(browser, chart_company, "one_line")
    page.wait_for_selector(".iv-lg")
    before = page.eval_on_selector_all(".iv-lg", "gs => gs.map((g) => g.dataset.idx)")
    page.click('[data-add-row="lines"]')
    added = page.locator(ROW).last
    added.locator('[name="line_amount"]').fill("37.61")
    added.locator("td.c-no").evaluate("(cell) => cell.scrollIntoView({block: 'center'})")
    added.locator("td.c-no").click()
    page.wait_for_function("(row) => row.title === 'Not found on the page'", arg=added.element_handle())
    assert _lit(page) == [] and _marked(page) == []
    assert page.eval_on_selector_all(".iv-lg", "gs => gs.map((g) => g.dataset.idx)") == before
    assert errors == []


def test_in_a_browser_a_click_in_each_lines_account_box_in_turn_keeps_the_focus_there_for_typing(
    browser, chart_company
):
    """B-3713: focusing a row shows its line on the page, which may scroll the screen between the press and the
    release of the click: the click then lands on the row itself, and must not take the focus from the box clicked."""
    invoice, _ = chart_company.invoices["four_lines"]
    page, errors = _review(browser, chart_company, "four_lines")
    page.wait_for_selector(".iv-lg")
    for n, account in enumerate(part.account for part in invoice.parts):
        page.locator(ROW).nth(n).locator("input[data-account]").click()
        page.keyboard.press("Control+a")
        page.keyboard.type(account)
        assert page.evaluate("() => document.activeElement.matches('input[data-account]')"), n
        assert page.locator(ROW).nth(n).locator("input[data-account]").input_value() == account
        page.keyboard.press("Escape")
    assert errors == []


# --- the keyboard's way through the screen with a chart ---------------------------------------------------------------


def _posts(page) -> list[str]:
    """What the page posts from now on, by its path's last part ("check", "approve")."""
    sent: list[str] = []
    page.on("request", lambda r: r.method == "POST" and sent.append(r.url.rsplit("/", 1)[-1]))
    return sent


def test_in_a_browser_ctrl_enter_with_a_line_to_fix_says_why_goes_to_it_and_never_approves(browser, chart_company):
    page, errors = _review(browser, chart_company, "one_line")
    store, invoice_id = chart_company.store, chart_company.invoices["one_line"][1]
    box = page.locator(ROW).first.locator("input[data-account]")
    box.click()
    page.keyboard.press("Control+a")
    page.keyboard.type(f"{chart_company.truth.company.main_business_unit}.9999.9999")  # not in the chart
    page.keyboard.press("Tab")
    page.wait_for_selector(f"{ROW}.is-fix")
    sent = _posts(page)
    page.locator('[name="tax_total"]').focus()
    page.keyboard.press("Control+Enter")
    wait_until(page, lambda: "Not ready to approve" in page.inner_text("#toasts"))
    assert "Not ready to approve" in page.inner_text("#toasts")
    assert page.evaluate("() => document.activeElement.matches('input[data-account]')")  # the line to fix
    page.wait_for_timeout(500)
    assert "approve" not in sent and store.get_invoice(invoice_id)["status"] == REVIEW
    assert errors == []


def test_in_a_browser_the_place_of_supply_set_to_not_printed_takes_your_province_and_one_ctrl_enter_approves(
    browser, chart_company
):
    """D-421: "Unknown" is said as the province used all the same, and no check is added for it."""
    page, errors = _review(browser, chart_company, "one_line")
    store, invoice_id = chart_company.store, chart_company.invoices["one_line"][1]
    with page.expect_response(lambda r: r.url.endswith("/check")):
        page.locator('.inv-lines select[name="ship_to_province"]').select_option("")
    settle(page)
    said = page.locator('.inv-lines select[name="ship_to_province"] option:checked').text_content()
    assert said.startswith("Not printed: ")
    page.keyboard.press("Control+Enter")
    wait_until(page, lambda: store.get_invoice(invoice_id)["status"] == APPROVED, 10)
    assert store.get_invoice(invoice_id)["status"] == APPROVED
    assert errors == []


def test_in_a_browser_tab_from_the_supplier_box_reaches_the_first_account_through_the_place_of_supply(
    browser, chart_company
):
    page, errors = _review(browser, chart_company, "one_line")
    page.focus("#vendor-name")
    stops: list[str] = []
    while len(stops) < 20 and not (stops and stops[-1] == "account"):
        page.keyboard.press("Tab")
        stops.append(
            page.evaluate("""() => { const el = document.activeElement;
              return el.matches('[data-grid=lines] input[data-account]') ? 'account' : el.name || el.tagName; }""")
        )
    assert stops[-2:] == ["ship_to_province", "account"], stops  # the place of supply, then line 1's Account box
    assert len(stops) <= 12 and not any(stop.startswith("tax_") and stop != "tax_total" for stop in stops), stops
    assert errors == []


def test_in_a_browser_enter_in_the_printed_tax_rows_boxes_never_approves_or_posts(browser, chart_company):
    page, errors = _review(browser, chart_company, "one_line")
    store, invoice_id = chart_company.store, chart_company.invoices["one_line"][1]
    page.click("[data-correct-tax]")
    wait_until(page, lambda: page.evaluate("document.activeElement.name") == "tax_amount")
    boxes = page.locator(f"{TAX_ROWS} input:not([type=hidden]), {TAX_ROWS} select").all()
    assert len(boxes) >= 3
    sent = _posts(page)
    for box in boxes:
        box.focus()
        page.keyboard.press("Enter")
    page.wait_for_timeout(1000)
    assert sent == [] and store.get_invoice(invoice_id)["status"] == REVIEW
    assert errors == []


# --- the supplier's tax numbers under the Supplier box (D-428) --------------------------------------------------------

SAID = "[data-vendor-match] > span:not(.ms)"  # the line under the Supplier box, its icon aside
OWN = {"qst_number": "1219876543 TQ0001", "pst_number": "PST-4417-2209"}


def _numbers(store, key: str, **numbers: str) -> None:
    """The supplier list's tax numbers of the supplier ``key``, as an import of it would leave them."""
    import sqlite3

    with sqlite3.connect(store.path) as conn:
        conn.execute(
            "UPDATE vendors SET expected_gst = ?, qst_number = ?, pst_number = ? WHERE vendor_key = ?",
            (numbers.get("expected_gst", ""), numbers.get("qst_number", ""), numbers.get("pst_number", ""), key),
        )


def _others(store, but: str) -> list[dict]:
    """Two suppliers of the list with a supplier number, other than ``but``."""
    import sqlite3

    with sqlite3.connect(store.path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT vendor_key, display_name FROM vendors WHERE in_master = 1 AND vendor_key != ? AND erp_id != ''"
            " ORDER BY display_name LIMIT 2",
            (but,),
        ).fetchall()
    return [dict(r) for r in rows]


def test_in_a_browser_the_line_under_the_supplier_names_the_tax_numbers_its_list_holds_the_fold_kept_closed(
    browser, chart_company
):
    store = chart_company.store
    invoice_id = chart_company.invoices["four_lines"][1]
    invoice = store.get_invoice(invoice_id)
    key = store.vendor_key_for(invoice["vendor_name"])
    printed = invoice["ai_output"]["gst_hst_registration_number"]  # the list's GST/HST number is the one printed
    assert printed
    _numbers(store, key, expected_gst=printed, **OWN)
    gst_only, none = _others(store, key)
    _numbers(store, gst_only["vendor_key"], expected_gst="700100217 RT0001")
    _numbers(store, none["vendor_key"])
    page, errors = _review(browser, chart_company, "four_lines")
    said = page.locator(SAID)
    wait_until(page, lambda: "In the supplier list" in said.inner_text())
    assert said.inner_text().startswith("In the supplier list · AN8 ")
    assert said.inner_text().endswith(f" · GST/HST {printed} · QST 1219876543 TQ0001 · PST PST-4417-2209")
    assert page.locator("[data-more-details]").get_attribute("open") is None  # the fold is not opened for them
    icon, words = (page.locator(f"[data-vendor-match] > {s}").bounding_box() for s in (".ms", "span:not(.ms)"))
    assert words["y"] < icon["y"] + icon["height"]  # the words wrap beside the icon, never under it
    vendor = page.locator("#vendor-name")
    vendor.fill(gst_only["display_name"])  # typed: only the number it holds
    wait_until(page, lambda: "QST" not in said.inner_text())
    assert said.inner_text().endswith(" · GST/HST 700100217 RT0001") and "PST" not in said.inner_text()
    vendor.fill(none["display_name"])  # none held: the line as it always was
    wait_until(page, lambda: "GST/HST" not in said.inner_text())
    assert said.inner_text().startswith("In the supplier list · AN8 ") and said.inner_text().count("·") == 1
    assert errors == []


def test_in_a_browser_a_supplier_added_here_with_tax_numbers_names_them_on_its_line(browser, chart_company):
    store = chart_company.store
    store.add_vendor_here("Pemberton Lake Hardware", gst="811122233 RT0001", pst="PST-9031-5524", province="BC")
    page, errors = _review(browser, chart_company, "four_lines")
    page.locator("#vendor-name").fill("Pemberton Lake Hardware")
    said = page.locator(SAID)
    wait_until(page, lambda: "Added here" in said.inner_text())
    assert said.inner_text().startswith("Added here, not in JD Edwards yet · ")
    assert said.inner_text().endswith(" · GST/HST 811122233 RT0001 · PST PST-9031-5524")
    assert errors == []
