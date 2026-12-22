"""The review screen's row for an install with a chart of accounts (D-214), on the made-up company (the
``chart_company`` fixture): one Account box a line that holds the whole account string, what the row says under it
(the account's name, its business unit, why it was coded so; or why it is left for a person, with the accounts
offered), and what the server does with what is typed. An install without a chart keeps its own row."""

import json
import re
from html import unescape as html_unescape

import pytest

from ap_coder.core import chart
from ap_coder.core.tax_setup import PROVINCE_NAMES
from ap_coder.web import account_lines
from ap_coder.web.account_lines import LINE_ACCOUNT, SAID_ABOVE
from ap_coder.web.invoice_form import LINE_REMARK
from tests.conftest import copy_database
from tests.review_page import ReviewPage
from tests.webclient import PAGE, client_for

ROW_NAMES = ("line_key", "line_reason", "line_number", LINE_ACCOUNT, "line_gl", "line_cc", "line_amount",
             "line_description", "line_tax_code", "line_quantity", "line_unit_price")  # fmt: skip


def _page(chart_company, client, name: str) -> ReviewPage:
    return ReviewPage(client, chart_company.invoices[name][1])


def _rows(text: str) -> list[str]:
    """Each line's row of the page, as drawn (the line template's is not one)."""
    body = text.split('<tbody data-grid="lines">', 1)[1].split("</tbody>", 1)[0]
    return re.findall(r"<tr data-row=.*?</tr>", body, flags=re.S)


def test_every_row_posts_every_name_once(chart_company, chart_company_client):
    page = _page(chart_company, chart_company_client, "fifteen_lines")
    assert {name: len(page.form[name]) for name in ROW_NAMES} == dict.fromkeys(ROW_NAMES, 15)


def test_a_coded_line_says_the_accounts_name_its_business_unit_and_why(chart_company, chart_company_client):
    invoice, _ = chart_company.invoices["one_line"]
    page = _page(chart_company, chart_company_client, "one_line")
    (account,) = [part.account for part in invoice.parts]
    unit, code = chart.split_account(account)
    pairs = chart_company.store.reference_data().pairs
    (row,) = _rows(page.text)
    assert f'name="{LINE_ACCOUNT}" value="{account}"' in row and 'class="acct-row"' in row
    caption = re.search(r'data-live-line="cap">(.*?)</td>', row, flags=re.S).group(1)
    assert pairs.description(unit, code) in caption and pairs.name_of(unit).replace("&", "&amp;") in caption
    assert "this supplier's usual account: 8 of 8 past lines" in caption.replace("&#39;", "'")


def test_a_line_left_for_a_person_is_marked_with_why_and_the_accounts_offered(chart_company, chart_company_client):
    page = _page(chart_company, chart_company_client, "four_lines")
    proposed = chart_company.store.get_invoice(page.id)["ai_output"]["line_items"]
    rows = _rows(page.text)
    assert len(rows) == 4
    # D6: the reason the four lines share ("This supplier's 3 lines ... went to 3 accounts ...") is said once, above
    # them, not on every line
    said = re.search(r"<p class=\"acct-said\" data-lines-note><span [^>]*>error</span><span [^>]*>([^<]*)</span>",
                     page.text).group(1)  # fmt: skip
    assert html_unescape(said) == f"Lines 1, 2, 3, 4: t{proposed[0]['reasoning_justification'][1:]}"
    for row, line in zip(rows, proposed, strict=True):
        assert 'class="acct-row is-fix"' in row and f'name="{LINE_ACCOUNT}" value=""' in row
        slot = row.split('data-live-line="slot">', 1)[1]
        assert f"<b>To fix:</b> <span data-acct-why>{SAID_ABOVE}</span>" in slot and "went to 3 accounts" not in slot
        offered = re.findall(r'data-use-account="([^"]+)"', row)
        assert offered == [c["account"] for c in line["candidates"]][:3] and len(offered) == 3  # the first three
        assert line["candidates"][0]["name"] in row and "of this supplier" in row  # its name and why it is offered


def test_the_reason_lines_share_is_said_above_them_by_each_check_and_goes_back_to_a_line_left_alone(
    chart_company, chart_company_client
):
    """D6: each check says the shared reason again for the lines still to fix; once one line is left, its row says it
    and nothing is said above."""
    invoice, _ = chart_company.invoices["four_lines"]
    page = _page(chart_company, chart_company_client, "four_lines")
    page.set_account(1, invoice.parts[0].account)
    answer = page.check()
    assert answer["lines_note"].startswith("Lines 2, 3, 4: this supplier's 3 lines")
    assert [SAID_ABOVE in view["slot"] for view in answer["lines"]] == [False, True, True, True]
    page.set_account(2, invoice.parts[1].account)
    page.set_account(3, invoice.parts[2].account)
    answer = page.check()
    assert answer["lines_note"] == "" and "went to 3 accounts" in answer["lines"][3]["slot"]
    views = [{"state": account_lines.FIX, "note": "One reason"}, {"state": account_lines.FIX, "note": "Another"}]
    assert account_lines.said_above(views, [1, 2]) == "" and views[0]["note"] == "One reason"  # nothing shared


def test_a_string_the_chart_does_not_have_is_refused_and_never_replaced_by_the_account_before(
    chart_company, chart_company_client
):
    """The Account box is what is posted: the row's hidden cells still hold the account the line had, and the line
    is checked on what was typed."""
    page = _page(chart_company, chart_company_client, "one_line")
    before = page.lines[0].account
    main = chart_company.truth.company.main_business_unit
    moved = next(a for a in chart_company.truth.accounts if a.object == "1450" and a.subsidiary)
    typed = f"{main}.{moved.object}.{moved.subsidiary}"
    unit, code = chart.split_account(before)
    form = {**page.form, LINE_ACCOUNT: [typed], "line_cc": [unit], "line_gl": [code]}
    answer = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()
    assert answer["ok"] and not answer["allow"]
    (row,) = answer["lines"]
    assert row["state"] == "fix" and row["text"] == typed
    assert f"Account {typed} is not in the chart of accounts" in row["slot"]  # the check's own words, on the line
    page.open()
    assert page.lines[0].account == typed and before not in page.form[LINE_ACCOUNT]
    assert "ACCOUNT_NOT_IN_CHART" in page.findings and page.not_ready
    assert page.approve()["ok"] is False


@pytest.mark.parametrize("typed", ["audit fees", "7420", "0021061010"])
def test_words_or_part_of_a_number_stay_in_the_box_and_keep_approve_closed(chart_company, chart_company_client, typed):
    page = _page(chart_company, chart_company_client, "one_line")
    page.set_account(1, typed)
    form = {**page.form, LINE_ACCOUNT: [typed]}
    answer = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()
    assert not answer["allow"] and answer["lines"][0]["state"] == "fix"
    page.open()
    assert page.form[LINE_ACCOUNT] == [typed] and page.approve()["ok"] is False


def test_an_account_a_person_picks_says_so_and_approves(chart_company, chart_company_client):
    invoice, _ = chart_company.invoices["four_lines"]
    page = _page(chart_company, chart_company_client, "four_lines")
    for n, part in enumerate(invoice.parts, start=1):
        page.set_account(n, part.account)
    answer = page.check()
    assert answer["allow"] and [row["state"] for row in answer["lines"]] == [""] * 4
    assert all("picked by a person" in row["cap"] and not row["slot"] for row in answer["lines"])
    assert page.approve()["ok"]
    stored = chart_company.store.get_invoice(page.id)["final_output"]["line_items"]
    assert [chart.join_account(li["predicted_cost_center"], li["predicted_gl_code"]) for li in stored] == [
        part.account for part in invoice.parts]  # fmt: skip
    assert {li["decided_by"]["source"] for li in stored} == {"person"}


def test_a_line_a_person_coded_no_longer_says_to_pick_the_account(chart_company, chart_company_client):
    """B-2260: a line left for a person ("…: pick the account.") kept that sentence as its reason once a person had
    picked its account, and was stored with it. It says who picked it; a line still without an account keeps why."""
    invoice, _ = chart_company.invoices["four_lines"]
    page = _page(chart_company, chart_company_client, "four_lines")
    assert all(row.reason.endswith(": pick the account.") for row in page.lines)
    for n, part in enumerate(invoice.parts, start=1):
        page.set_account(n, part.account)
    assert page.approve()["ok"]
    stored = chart_company.store.get_invoice(page.id)["final_output"]["line_items"]
    assert [li["reasoning_justification"] for li in stored] == ["Picked by a person."] * 4


def test_a_line_left_for_its_business_unit_no_longer_says_to_pick_it_once_coded(chart_company, chart_company_client):
    """B-3676: B-3655 made the reason of a line whose supplier's lines all went to one object.subsidiary end "…:
    pick the business unit.", which ``review._LEFT`` (and invoice.js) did not know: once a person picked the account
    the line kept saying to pick it, and "Use each line's first offer" put its words after that sentence (B-2260,
    D5)."""
    from ap_coder.coding.review import FIRST_OFFER, PICKED

    invoice, _ = chart_company.invoices["fifteen_lines"]
    page = _page(chart_company, chart_company_client, "fifteen_lines")
    assert all(row.reason.endswith(": pick the business unit.") for row in page.lines)
    proposed = chart_company.store.get_invoice(page.id)["ai_output"]["line_items"]
    page.take_first_offer(1, proposed[0]["candidates"][0]["account"])
    for n, line in enumerate(invoice.lines[1:], start=2):
        page.set_account(n, line.parts[0].account)
    assert page.approve()["ok"]
    stored = chart_company.store.get_invoice(page.id)["final_output"]["line_items"]
    assert stored[0]["reasoning_justification"] == FIRST_OFFER
    assert [li["reasoning_justification"] for li in stored[1:]] == [PICKED] * (len(stored) - 1)


def test_the_review_screen_knows_a_line_left_for_a_person_as_the_server_does():
    """invoice.js's ``LEFT_FOR_A_PERSON`` (what "Use each line's first offer" replaces) is ``review._LEFT``."""
    from pathlib import Path

    import ap_coder
    from ap_coder.coding.review import _LEFT

    js = (Path(ap_coder.__file__).parent / "web" / "static" / "js" / "invoice.js").read_text(encoding="utf-8")
    found = re.search(r"const LEFT_FOR_A_PERSON = /(.+?)/;", js)
    assert found and found.group(1).replace(r"[\s\S]", ".") == _LEFT.pattern


def test_lines_the_first_offer_filled_say_so_and_are_learned_as_suggestions_taken(chart_company, chart_company_client):
    """D5: the lines "Use each line's first offer" filled said "picked by a person", and an approval learned them
    as a person's own coding (weighed as a correction in the supplier's coding, 5 against 3). They say "first offer,
    taken with one click" under the box and in their reason, and are learned as the suggestion taken; a line a person
    picked among the offers is still theirs."""
    from ap_coder.coding.review import FIRST_OFFER, PICKED

    store = chart_company.store
    page = _page(chart_company, chart_company_client, "four_lines")
    proposed = store.get_invoice(page.id)["ai_output"]["line_items"]
    for n in (1, 3, 4):
        page.take_first_offer(n, proposed[n - 1]["candidates"][0]["account"])
    page.set_account(2, proposed[1]["candidates"][-1]["account"])  # a person's own pick among the offers
    caps = [row["cap"] for row in page.check()["lines"]]
    assert ["first offer, taken with one click" in cap for cap in caps] == [True, False, True, True], caps
    assert "picked by a person" in caps[1]
    assert page.approve()["ok"]
    stored = store.get_invoice(page.id)["final_output"]["line_items"]
    assert [li["decided_by"].get("first_offer", False) for li in stored] == [True, False, True, True]
    assert [li["reasoning_justification"].startswith(FIRST_OFFER) for li in stored] == [True, False, True, True]
    assert stored[1]["reasoning_justification"].startswith(PICKED)
    with store._conn() as conn:
        learned = conn.execute("SELECT line_number, outcome, suggested_gl FROM feedback WHERE invoice_id = ? "
                               "ORDER BY line_number", (page.id,)).fetchall()  # fmt: skip
    assert [(r[0], r[1]) for r in learned] == [(1, "accepted"), (2, "coded"), (3, "accepted"), (4, "accepted")]
    assert learned[0][2] == proposed[0]["candidates"][0]["code"]  # the offer taken, as what was suggested


def test_a_first_offer_changed_or_emptied_after_the_click_is_no_longer_said_to_be_one():
    from ap_coder.coding.review import FIRST_OFFER, PICKED, decided_on_screen

    left = "This supplier's 3 lines posted in JD Edwards went to 3 accounts: 33% / 33% / 33%: pick the account."
    offers = [{"account": f"0021022510.{gl}", "code": gl, "business_unit": "0021022510"} for gl in ("1450", "2480")]
    proposed = [{"line_number": n, "description": f"item {n}", "predicted_gl_code": "UNASSIGNED",
                 "predicted_cost_center": "UNASSIGNED", "reasoning_justification": left, "candidates": offers}
                for n in (1, 2, 3)]  # fmt: skip
    clicked = {"reasoning_justification": FIRST_OFFER}
    lines = [{**proposed[0], **clicked, "predicted_gl_code": "1450", "predicted_cost_center": "0021022510"},
             {**proposed[1], **clicked, "predicted_gl_code": "2480", "predicted_cost_center": "0021022510"},
             {**proposed[2], **clicked}]  # fmt: skip
    decided_on_screen(lines, proposed)
    assert lines[0]["decided_by"] == {"source": "person", "candidate": 1, "first_offer": True}
    assert (
        lines[1]["decided_by"] == {"source": "person", "candidate": 2} and lines[1]["reasoning_justification"] == PICKED
    )
    assert lines[2]["decided_by"] == {} and lines[2]["reasoning_justification"] == left


def test_a_reason_a_person_picked_keeps_what_the_line_says_of_its_tax():
    from ap_coder.coding.line_tax import GUESS_NOTE
    from ap_coder.coding.review import decided_on_screen

    left = "This supplier's 3 lines posted in JD Edwards went to 3 accounts: 33% / 33% / 33%: pick the account."
    proposed = [{"line_number": n, "description": f"item {n}", "predicted_gl_code": "UNASSIGNED",
                 "predicted_cost_center": "UNASSIGNED", "reasoning_justification": f"{left} {GUESS_NOTE}"}
                for n in (1, 2)]  # fmt: skip
    lines = [{**proposed[0], "predicted_gl_code": "7420.4213", "predicted_cost_center": "0021061010"},
             dict(proposed[1])]  # fmt: skip
    decided_on_screen(lines, proposed)
    assert lines[0]["reasoning_justification"] == f"Picked by a person. {GUESS_NOTE}"
    assert lines[1]["reasoning_justification"] == f"{left} {GUESS_NOTE}"  # no account yet: why it was left
    decided_on_screen(lines, proposed)
    assert lines[0]["reasoning_justification"] == f"Picked by a person. {GUESS_NOTE}"  # checked again: the same


def test_words_in_the_account_box_say_one_thing_and_an_empty_box_is_counted_once(chart_company, chart_company_client):
    """B-2262: "off" typed in line 1's Account box read "Line 1: cost center off is not in your cost centers", and
    the bar asked for "the business unit of the account of lines 2, 3, 4", whose boxes are empty."""
    page = _page(chart_company, chart_company_client, "four_lines")
    form = {**page.form, LINE_ACCOUNT: ["off", "", "", ""]}
    answer = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()
    checks, bar = (html_unescape(answer["sections"][part]) for part in ("checks", "bar"))
    assert "Line 1: “off” is not an account: pick one from the list" in checks
    assert "Lines 2, 3, 4: no account yet: pick one" in checks and "Lines 1, 2, 3, 4" not in checks
    assert "cost center off" not in checks and "CC_UNKNOWN" not in checks
    assert "To fix: an account for 4 lines</button>" in bar and "business unit" not in bar
    assert "“off” is not an account: pick one from the list" in html_unescape(answer["lines"][0]["slot"])
    # A line with its GL code and no business unit is still asked for it.
    code = chart.split_account(chart_company.invoices["four_lines"][0].parts[0].account)[1]
    form = {**page.form, LINE_ACCOUNT: [code, "", "", ""]}
    bar = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()["sections"]["bar"]
    assert "To fix: an account for lines 2, 3, 4 and the business unit of the account of line 1</button>" in bar


def test_the_same_account_for_all_fills_the_lines_without_one(chart_company, chart_company_client):
    invoice, _ = chart_company.invoices["four_lines"]
    page = _page(chart_company, chart_company_client, "four_lines")
    account = invoice.parts[0].account
    page.set_account(2, invoice.parts[1].account)
    answer = chart_company_client.post(f"/review/{page.id}/fill-lines", data={**page.form, "fill_account": account},
                                       headers=PAGE).json()  # fmt: skip
    assert answer["ok"] and "set on 3 lines" in answer["toast"]["text"]
    page.open()
    assert [row.account for row in page.lines] == [account, invoice.parts[1].account, account, account]
    refused = chart_company_client.post(f"/review/{page.id}/fill-lines", headers=PAGE,
                                        data={**page.form, "fill_account": "0021061010.0000.0000"}).json()  # fmt: skip
    assert refused["ok"] is False and "is not an account of the chart" in refused["error"]


def test_the_box_as_posted():
    assert account_lines.posted("") == ("", "")
    assert account_lines.posted("  0021061010.7420.4213 ") == ("7420.4213", "0021061010")
    assert account_lines.posted("0021061010\t7420\t4213") == ("7420.4213", "0021061010")  # three cells pasted
    assert account_lines.posted("0021061010 7420 4213") == ("7420.4213", "0021061010")
    assert account_lines.posted("audit fees") == ("", "audit fees")  # words: kept as typed, no account
    assert account_lines.account_text("", "audit fees") == "audit fees"
    assert account_lines.account_text("7420.4213", "0021061010") == "0021061010.7420.4213"
    assert account_lines.account_text("UNASSIGNED", "UNASSIGNED") == ""


def test_why_a_line_was_coded_in_plain_words():
    why = account_lines.why_words
    assert why({"source": "supplier", "lines": 8, "of": 8}) == "this supplier's usual account: 8 of 8 past lines"
    assert why({"source": "vendor", "lines": 3}) == "approved this way 3 times"
    assert why({"source": "rule", "rule": "Courier → 7420"}) == "the rule “Courier → 7420”"
    assert why({"source": "person"}) == "picked by a person"
    assert why({"source": "model"}) == "AP Coder's guess: check it"
    assert why({}) == "" and why(None) == ""


def test_an_install_without_a_chart_keeps_its_own_row(demo_template, tmp_path):
    store = copy_database(demo_template, tmp_path / "private" / "ap_coder.db")
    invoice_id = store.list_invoices()[0]["id"]
    text = client_for(store).get(f"/review/{invoice_id}").text
    assert f'name="{LINE_ACCOUNT}"' not in text and "acct-row" not in text and "inv-lines-grid acct" not in text
    assert '<select name="line_gl" form="inv"' in text and 'data-live="suggest"' in text
    assert not account_lines.in_use(store.reference_data())


# --- the frame (W2) -------------------------------------------------------------------------------------------------


def test_the_screen_with_a_chart_puts_the_lines_under_a_compact_header(chart_company, chart_company_client):
    page = _page(chart_company, chart_company_client, "one_line")
    text = page.text
    assert "data-menu-toggle" in text and 'class="inv-split inv-acct"' in text
    order = ['data-live="checks"', 'class="card inv-details inv-head"', 'data-live="keyed"', "data-more-details",
             'id="lines"', 'data-grid="taxes"', 'data-fold="posting"']  # fmt: skip
    assert [text.index(mark) for mark in order] == sorted(text.index(mark) for mark in order)
    head = text[text.index('class="card inv-details inv-head"') : text.index("data-more-details")]
    for name in ("vendor_name", "invoice_number", "invoice_date", "grand_total", "tax_total", "currency", "due_date"):
        assert f'name="{name}"' in head, name
    folded = text[text.index("data-more-details") : text.index('<section class="card inv-lines">')]
    for name in ("po_number", "payment_terms", "gst_hst_registration_number", "subtotal"):
        assert f'name="{name}"' in folded and f'name="{name}"' not in head, name
    assert 'name="ship_to_province"' not in folded + head  # picked beside the lines (D-421)
    assert '<details class="inv-more-details" data-more-details>' in text  # closed: nothing in it has a finding


def test_what_is_keyed_on_the_pay_item_is_one_line_from_the_voucher(chart_company, chart_company_client):
    from ap_coder.erp import jde_accounts, jde_review, jde_settings

    page = _page(chart_company, chart_company_client, "one_line")
    store = chart_company.store
    final = store.get_invoice(page.id)["ai_output"]
    settings = jde_settings.load(store)
    keyed = jde_review.voucher_view(final, settings, jde_accounts.resolve_an8(final, store.vendor_ids(), settings))[
        "keyed"
    ]
    assert keyed.startswith("Keyed on the pay item: ")
    line = page.check()["sections"]["keyed"]
    assert keyed.partition(": ")[2].split(" · ")[0] in line and "Keyed on the pay item" in line
    four = _page(chart_company, chart_company_client, "four_lines")
    assert "Not ready to key" in four.check()["sections"]["keyed"]  # no account yet: said, not a wrong voucher


def test_not_ready_to_key_points_to_the_findings_and_never_says_their_reason_again(chart_company, chart_company_client):
    """B-2602: the review screen said "Not ready to key: a line has no GL account (…): code it in the review screen"
    on the review screen itself, the third time the same problem was said (the findings, the bar); and "set the
    vendor's ERP ID in the vendor master", which no page calls it. The line now only points to the findings; the
    reason held back at export says what to do in plain words."""
    from ap_coder.erp import jde_voucher

    four = _page(chart_company, chart_company_client, "four_lines")
    line = re.sub(r"\s+", " ", four.check()["sections"]["keyed"])
    assert "Not ready to key" in line and "fix what is listed at the top first" in line
    assert "review screen" not in line and "no GL account" not in line
    assert "ERP ID" not in jde_voucher.NO_AN8_FIX and "vendor master" not in jde_voucher.NO_AN8_FIX


def test_a_line_without_its_account_is_one_finding(chart_company, chart_company_client):
    page = _page(chart_company, chart_company_client, "four_lines")
    checks = page.check()["sections"]["checks"]
    assert "Lines 1, 2, 3, 4: no account yet: pick one" in checks
    assert "To fix before approving (1)" in checks and "no GL account yet" not in checks.split("Details and what")[0]
    assert 'data-code="CC_UNASSIGNED" hidden>' in checks  # the same line's second code: in the list, not shown


def test_an_install_without_a_chart_keeps_its_screen(demo_template, tmp_path):
    store = copy_database(demo_template, tmp_path / "private" / "ap_coder.db")
    client = client_for(store)
    invoice_id = store.list_invoices()[0]["id"]
    page = ReviewPage(client, invoice_id)
    assert "data-menu-toggle" not in page.text and "inv-acct" not in page.text and "data-fold" not in page.text
    assert '<section class="card inv-summary" data-live="summary">' in page.text
    assert '<section class="card inv-details">' in page.text and "data-more-details" not in page.text
    answer = page.check()
    assert "keyed" not in answer["sections"] and "lines" not in answer


# --- tax on every line (W4) -----------------------------------------------------------------------------------------


def test_every_line_says_which_tax_was_charged_and_how_much_each_tax_its_own_amount(
    chart_company, chart_company_client
):
    """The Quebec invoice: the GST is recovered, the QST stays in the lines. Each line shows the two amounts apart,
    the amount keyed for it under its Amount box, and under the lines one sentence a tax."""
    page = _page(chart_company, chart_company_client, "quebec")
    answer = page.check()
    first, second = answer["lines"]
    assert "GST <b>50.00</b>" in first["tax"] and "QST <b>99.75</b> · in the line" in first["tax"]
    assert "GST <b>12.00</b>" in second["tax"] and "QST <b>23.94</b> · in the line" in second["tax"]
    assert first["has_keyed"] and "keyed <b>1,099.75</b>" in first["keyed"]
    assert second["has_keyed"] and "keyed <b>263.94</b>" in second["keyed"]
    assert "≠" not in first["tax"] and ">read<" not in first["tax"]  # the usual tax, worked out from the total
    said = answer["sections"]["taxline"]
    assert "GST: lines taxed 1,240.00 × 5% = 62.00 · printed 62.00" in said and "(recovered: on the pay item)" in said
    assert "QST: lines taxed 1,240.00 × 9.975% = 123.69" in said and "(not recovered: inside the lines)" in said
    rows = _rows(page.text)  # the page as drawn says the same as the check's answer
    assert "GST <b>50.00</b>" in rows[0] and "keyed <b>263.94</b>" in rows[1] and "has-keyed" in rows[0]
    assert "Show the tax table" in page.text


def test_a_line_with_no_tax_kept_in_it_shows_no_keyed_amount(chart_company, chart_company_client):
    (row,) = _page(chart_company, chart_company_client, "one_line").check()["lines"]
    assert "GST <b>240.00</b>" in row["tax"] and not row["has_keyed"] and not row["keyed"]


def test_a_meals_line_says_so_under_its_tax():
    """B-2208: a line coded to a meals account says under its tax that half is claimable; another line doesn't."""
    from ap_coder.coding.tax import meals_note
    from ap_coder.coding.taxmath import LineTaxes

    def line(meals):
        return LineTaxes(0, 1, "G", "GST 5%", False, 100.0, (), (), 0.0, 100.0, meals, False, ())

    note = meals_note("AB")
    assert account_lines.tax_view(line(True), note)["notes"] == [note]
    assert account_lines.tax_view(line(False), note)["notes"] == []
    assert account_lines.tax_view(line(True))["notes"] == []


def test_a_line_whose_tax_is_not_the_invoices_usual_one_is_marked(chart_company, chart_company_client):
    page = _page(chart_company, chart_company_client, "four_lines")
    codes = page.form["line_tax_code"]
    form = {**page.form, "line_tax_code": [*codes[:3], "EXEMPT"]}
    answer = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()
    *usual, odd = [row["tax"] for row in answer["lines"]]
    assert all("≠" not in tax and "odd" not in tax for tax in usual)
    assert "≠" in odd and 'class="tx-list odd"' in odd and "no tax" in odd


def _with_a_tax_printed_on_its_line(store, invoice_id: int, read: dict[str, float]) -> None:
    proposed = store.get_invoice(invoice_id)["ai_output"]
    proposed["line_items"][0]["taxes_read"] = read
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET ai_output = ? WHERE id = ?", (json.dumps(proposed), invoice_id))


def test_a_tax_amount_printed_on_a_line_is_marked_read_and_survives_the_save(chart_company, chart_company_client):
    """B-2207: the form posts no tax amount for a line, and the coding rebuilt from it dropped the one the invoice
    prints on the line."""
    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    _with_a_tax_printed_on_its_line(store, invoice_id, {"GST": 240.0})
    page = ReviewPage(chart_company_client, invoice_id)
    (row,) = page.check()["lines"]
    assert 'GST <b>240.00</b> <i class="rd"' in row["tax"] and ">read</i>" in row["tax"]
    assert page.approve()["ok"]
    assert store.get_invoice(invoice_id)["final_output"]["line_items"][0]["taxes_read"] == {"GST": 240.0}


def test_a_tax_printed_for_another_amount_is_not_the_lines(chart_company, chart_company_client):
    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    _with_a_tax_printed_on_its_line(store, invoice_id, {"GST": 240.0})
    page = ReviewPage(chart_company_client, invoice_id)
    form = {**page.form, "line_amount": ["4000.00"]}
    (row,) = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()["lines"]
    assert ">read</i>" not in row["tax"]  # worked out again for the amount typed


def test_two_tax_areas_on_one_invoice_say_why_the_voucher_is_held():
    from types import SimpleNamespace

    from ap_coder.coding.validation import Issue

    taxes = SimpleNamespace(two_tax_areas=True, check=[], notes=())
    held = Issue("error", "JDE_TAX_AREA", "the lines are in two tax areas: key two pay items")
    assert account_lines.tax_said(taxes, [held])["hold"] == "The lines are in two tax areas: key two pay items"
    assert account_lines.tax_said(taxes, [])["hold"] == account_lines.TWO_AREAS
    assert account_lines.tax_said(SimpleNamespace(two_tax_areas=False, check=[], notes=()), [held])["hold"] == ""


# --- the account list (W5) ------------------------------------------------------------------------------------------


def _seed(text: str) -> dict:
    return json.loads(text.split('<script type="application/json" id="account-seed">', 1)[1].split("</script>", 1)[0])


def test_the_account_list_is_fetched_once_not_printed_in_the_page(chart_company, chart_company_client):
    client, store = chart_company_client, chart_company.store
    page = _page(chart_company, client, "fifteen_lines")
    seed, pairs = _seed(page.text), store.reference_data().pairs
    offered = [(unit, code) for unit in pairs.business_units() for code in pairs.accounts_of(unit)]
    assert seed["count"] == len(offered) > 100 and seed["home"] == pairs.settings.home_business_unit
    assert 'id="gl-options"' not in page.text and 'id="cc-options"' not in page.text  # no chart in the page
    answer = client.get(seed["url"])
    rows = answer.json()["list"]
    assert [row[0] for row in rows] == [chart.join_account(unit, code) for unit, code in offered]
    unit, code = offered[0]
    assert rows[0] == [chart.join_account(unit, code), pairs.description(unit, code), pairs.name_of(unit)]
    assert all(pairs.offered(*chart.split_account(row[0])) for row in rows)  # nothing reserved, closed or a title
    assert answer.headers["content-encoding"] == "gzip" and answer.headers["vary"] == "Accept-Encoding"
    assert answer.headers["cache-control"] == "private, max-age=31536000, immutable"
    tag = answer.headers["etag"]
    other = client.get("/review/accounts.json?v=0123", headers={"If-None-Match": 'W/"0123"'})
    assert other.status_code == 200 and other.headers["cache-control"] == "private, no-cache"
    unchanged = client.get("/review/accounts.json?v=0123", headers={"If-None-Match": tag})
    assert unchanged.status_code == 304 and not unchanged.content
    # The page's weight no longer follows the chart's size: of the chart it holds only the accounts offered for its
    # own lines and the supplier's of last year.
    named = [row[0] for row in rows if row[0] in page.text]
    assert 0 < len(named) <= 5 * 15 + 8 and len(named) < len(rows) / 2, (len(named), len(rows))


def test_the_page_offers_the_suppliers_accounts_and_each_lines_candidates(chart_company, chart_company_client):
    invoice, _ = chart_company.invoices["four_lines"]
    page = _page(chart_company, chart_company_client, "four_lines")
    seed = _seed(page.text)
    assert {row[0] for row in seed["supplier"]} == set(invoice.supplier.accounts)  # its three accounts last year
    assert all(lines == 1 and name and unit for _, lines, name, unit in seed["supplier"])
    proposed = chart_company.store.get_invoice(page.id)["ai_output"]["line_items"]
    listed = [json.loads(html_unescape(found)) for found in re.findall(r'data-candidates="([^"]*)"', page.text)]
    assert [[row[0] for row in line] for line in listed[:4]] == [
        [c["account"] for c in line["candidates"]] for line in proposed]  # fmt: skip
    answer = page.check()
    assert answer["supplier_accounts"] == seed["supplier"]
    assert [row["candidates"] for row in answer["lines"]] == listed[:4]


def test_an_install_without_a_chart_has_no_account_list(demo_template, tmp_path):
    store = copy_database(demo_template, tmp_path / "private" / "ap_coder.db")
    client = client_for(store)
    assert client.get("/review/accounts.json").json() == {"list": []}  # no page asks for it without a chart
    text = client.get(f"/review/{store.list_invoices()[0]['id']}").text
    assert 'id="account-seed"' not in text and 'id="gl-options"' in text


# --- approving (W6) -------------------------------------------------------------------------------------------------


def test_the_bar_says_in_one_sentence_what_approving_does_and_what_is_to_fix(chart_company, chart_company_client):
    ready = _page(chart_company, chart_company_client, "one_line").check()["sections"]["bar"]
    assert ">Ready</span>" in ready and 'data-not-ready=""' in ready
    assert "Approving posts 5,040.00 CAD on 1 line and teaches AP Coder this coding, then opens the next one" in ready
    four = _page(chart_company, chart_company_client, "four_lines")
    closed = four.check()["sections"]["bar"]
    assert "To fix: an account for 4 lines</button>" in closed and "data-goto-pick" in closed
    assert "Approving posts 1,393.61 CAD on 4 lines and teaches AP Coder this coding once that is fixed." in closed
    # what Ctrl+Enter says while Approve is closed: the screen's own words, it has no cost center box (B-4206)
    assert four.not_ready == "Pick an account for 4 lines"
    credit = _page(chart_company, chart_company_client, "credit_note").check()["sections"]["bar"]
    assert "Approving credits -606.90 CAD on 1 line" in credit


def test_a_finding_about_an_invoice_detail_is_a_button_to_its_box(chart_company, chart_company_client):
    """B-4201: of the findings listed at the top only a line's was a link; "Subtotal + tax = ... but the total is ..."
    had to be found on the form by eye (its right-click menu apart)."""
    page = _page(chart_company, chart_company_client, "usd_new_supplier")
    checks = page.check()["sections"]["checks"]
    item = checks.split('data-code="VENDOR_NOT_IN_MASTER"', 1)[1].split("</li>", 1)[0]
    assert 'class="rvw-goto" data-goto-field="vendor_name"' in item and "not in the" in item
    line = checks.split('data-code="GL_UNASSIGNED"', 1)[1].split("</li>", 1)[0]
    assert "data-goto-line" in line and "data-goto-field" not in line  # a line's, as before
    assert "Press F8 to go to the next one." in checks and "Press G" not in checks  # G typed in a box is a letter


def test_what_approval_still_needs_in_the_words_of_one_account_box():
    words = account_lines.pick_words
    assert words("Pick a GL account for 4 lines and a cost center for 4 lines to approve (or use Apply to all "
                 "lines…)") == "an account for 4 lines"  # fmt: skip
    assert words("Pick a GL account for line 2 and a cost center for lines 1, 2 to approve") == (
        "an account for line 2 and the business unit of the account of lines 1, 2")  # fmt: skip
    assert words("Pick a cost center for line 3 to approve") == "the business unit of the account of line 3"
    confirm = "Confirm the PST on line 1: exempt, or not charged (self-assess)?"
    assert words(f"Pick a GL account for line 2 to approve. {confirm}") == f"an account for line 2. {confirm}"
    assert words(confirm) == confirm


# --- the Remark box (W7) --------------------------------------------------------------------------------------------


def _remark_boxes(text: str) -> list[tuple[str, str]]:
    """Each row's Remark box as drawn: (what it shows, its classes)."""
    return [(html_unescape(value), classes) for value, classes in
            re.findall(r'data-remark-box value="([^"]*)" class="([^"]*)"', text)]  # fmt: skip


def test_every_line_has_a_remark_box_showing_the_suggestion_marked_as_suggested(chart_company, chart_company_client):
    page = _page(chart_company, chart_company_client, "four_lines")
    proposed = chart_company.store.get_invoice(page.id)["ai_output"]["line_items"]
    boxes = _remark_boxes(page.text)[:4]
    assert [shown for shown, _ in boxes] == [li["remark"] for li in proposed]
    assert all("is-suggested" in classes and "is-over" not in classes for _, classes in boxes)
    assert page.form[LINE_REMARK] == [""] * 4  # a suggestion is not posted: it follows the line's account
    rows = _rows(page.text)
    for row, li in zip(rows, proposed, strict=True):
        assert f"{len(li['remark'])} / 30</span>" in row  # the count under the box
        assert f"“{li['description']}”" in html_unescape(row)  # the line as the invoice prints it
        assert 'name="line_description"' in row  # still posted (the row's details change it)
    assert ">suggested</span>" in page.text  # the column's legend


def test_the_suggested_remark_follows_the_account_and_a_typed_one_stays(chart_company, chart_company_client):
    invoice, _ = chart_company.invoices["one_line"]
    page = _page(chart_company, chart_company_client, "one_line")
    before = _remark_boxes(page.text)[0][0]
    (row,) = page.check()["lines"]
    assert row["remark_box"] == {"text": before, "typed": False, "posted": "", "why": row["remark_box"]["why"]}
    assert row["remark_box"]["why"].startswith("Suggested")
    typed = "KT parcels 3-1-204"
    form = {**page.form, LINE_REMARK: [typed]}
    (row,) = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()["lines"]
    assert row["remark_box"] == {"text": typed, "typed": True, "posted": typed, "why": ""}
    page.open()  # the draft kept it: drawn as a person's, posted as typed
    assert _remark_boxes(page.text)[0] == (typed, "") and page.form[LINE_REMARK] == [typed]
    assert page.approve()["ok"]
    stored = chart_company.store.get_invoice(page.id)["final_output"]["line_items"][0]
    assert (stored["remark"], stored["remark_from"]) == (typed, "person")


def test_a_remark_over_30_characters_is_never_cut_and_says_the_findings_words(chart_company, chart_company_client):
    page = _page(chart_company, chart_company_client, "one_line")
    long = "coffee supplies for the 3rd floor kitchen"
    form = {**page.form, LINE_REMARK: [long]}
    answer = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()
    (row,) = answer["lines"]
    assert not answer["allow"] and row["remark_box"]["text"] == long  # whole, as typed
    assert "The remark has 41 characters and JD Edwards keeps 30" in row["remark"]  # REMARK_LONG's words, on the line
    page.open()
    shown, classes = _remark_boxes(page.text)[0]
    assert shown == long and "is-over" in classes and "41 / 30: 11 too many" in page.text


def _posting_edit(store, account: str, code: str) -> None:
    """The chart's ``account`` given posting edit code ``code`` (as JD Edwards' export would have it)."""
    unit, gl = chart.split_account(account)
    obj, sub = chart.split_code(gl)
    with store._conn() as conn:
        conn.execute("UPDATE chart_accounts SET posting_edit = ? WHERE bu = ? AND object = ? AND subsidiary = ?",
                     (code, unit, obj, sub))  # fmt: skip
        store._chart_stamped(conn)


def test_a_line_on_an_account_that_takes_a_subledger_shows_its_boxes_and_is_approved_once_they_are_typed(
    chart_company, chart_company_client
):
    """D-268: an account whose posting edit code is L takes a posting only with a subledger and its type: the row
    shows the two boxes (and no others), the finding keeps Approve closed, and what is typed is kept and stored."""
    page = _page(chart_company, chart_company_client, "one_line")
    _posting_edit(chart_company.store, page.lines[0].account, "L")
    page.check()
    (row,) = _rows(page.text)
    ledger = re.search(r'<td class="c-ledger" data-ledger="L"[^>]*>(.*?)</td>', row, flags=re.S).group(1)
    assert re.search(r'data-ledger-for="L">Subledger', ledger) and 'data-ledger-for="U" hidden' in ledger
    assert "takes a posting only with a subledger" in ledger
    assert "JDE_SUBLEDGER_NEEDED" in page.findings and page.approve()["ok"] is False
    form = {**page.form, "line_subledger": ["4500777"], "line_subledger_type": ["w"]}
    answer = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()
    assert answer["allow"] and answer["lines"][0]["ledger"] == {"needs": "L", "subledger": "4500777",
                                                                "subledger_type": "W", "units": ""}  # fmt: skip
    page.open()
    assert page.form["line_subledger"] == ["4500777"] and page.approve()["ok"]
    (stored,) = chart_company.store.get_invoice(page.id)["final_output"]["line_items"]
    assert (stored["subledger"], stored["subledger_type"]) == ("4500777", "W")


def test_a_line_on_an_ordinary_account_shows_no_subledger_or_units_box(chart_company, chart_company_client):
    page = _page(chart_company, chart_company_client, "one_line")
    (row,) = _rows(page.text)
    assert re.search(r'<td class="c-ledger" data-ledger=""[^>]* hidden>', row)
    assert page.form["line_subledger"] == [""] and page.form["line_units"] == [""]


def _ledger_rows(store, invoice_id: int) -> list[tuple]:
    with store._conn() as conn:
        return [tuple(r) for r in conn.execute("SELECT line_number, final_units, ledger_from FROM feedback WHERE "
                                               "invoice_id = ? ORDER BY line_number", (invoice_id,))]  # fmt: skip


def test_units_the_screen_filled_are_approved_as_the_apps_and_units_typed_as_a_persons(
    chart_company, chart_company_client
):
    """B-2935: a line's account takes units (posting edit code U) but the line was read before it did: the screen
    fills the line's quantity in, and approved as shown the units were recorded as typed by a person (a correction's
    weight, deciding over the past coding's units), as the line read had none. Only units neither proposed nor
    filled are a person's."""
    store = chart_company.store
    page = _page(chart_company, chart_company_client, "one_line")
    _posting_edit(store, page.lines[0].account, "U")
    page.check()
    assert page.form["line_units"] == ["1"]  # the line's quantity, filled by the screen
    assert page.approve()["ok"]
    assert _ledger_rows(store, page.id) == [(1, 1.0, "")]
    page = _page(chart_company, chart_company_client, "quebec")
    _posting_edit(store, page.lines[0].account, "U")
    page.check()
    units = page.form["line_units"]
    answer = chart_company_client.post(f"/review/{page.id}/check", data={**page.form, "line_units": ["7", *units[1:]]},
                                       headers=PAGE)  # fmt: skip
    assert answer.status_code == 200
    page.open()
    assert page.form["line_units"][0] == "7" and page.approve()["ok"]
    assert _ledger_rows(store, page.id)[0] == (1, 7.0, "person")


def test_units_typed_over_the_proposed_ones_are_a_persons_though_the_corrected_quantity_gives_them(
    chart_company, chart_company_client
):
    """B-2940: B-2935 held approved units against what AP Coder would fill in an empty box, though the screen fills
    only an empty one: the line read with its quantity misread as 4 on an account taking units (proposed: units 4),
    the person corrected the quantity to 1 and typed 1 over the 4, and the units were recorded as AP Coder's."""
    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    page = _page(chart_company, chart_company_client, "one_line")
    _posting_edit(store, page.lines[0].account, "U")
    ai = store.get_invoice(invoice_id)["ai_output"]  # as read on that account: the units the misread quantity
    amount = float(ai["line_items"][0]["amount"])
    ai["line_items"][0].update(quantity=4.0, unit_price=amount / 4, units=4.0)
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET ai_output = ? WHERE id = ?", (json.dumps(ai), invoice_id))
    page.open()
    assert page.form["line_units"] == ["4"]
    typed = {**page.form, "line_quantity": ["1"], "line_unit_price": [f"{amount:.2f}"], "line_units": ["1"]}
    assert chart_company_client.post(f"/review/{page.id}/check", data=typed, headers=PAGE).status_code == 200
    page.open()
    assert page.form["line_units"] == ["1"] and page.approve()["ok"]
    assert _ledger_rows(store, page.id) == [(1, 1.0, "person")]


def test_a_line_filled_on_a_guessed_business_unit_is_marked_to_check(store):
    """The chart setting to fill the supplier's usual account: the row says the business unit is guessed, to check
    (its state CHECK), and what decided it; the same account a person picks is theirs."""
    from ap_coder.ai.offline_coder import WEAK_MATCH
    from tests.books import FACILITIES, load_chart

    reference = load_chart(store)
    row = {"predicted_gl_code": "7510.5107", "predicted_cost_center": FACILITIES}
    before = {**row, "reasoning_justification": f"{WEAK_MATCH}: the business unit is a guess",
              "decided_by": {"source": "supplier", "lines": 3, "of": 10, "share": 0.3, "unit": "guessed"}}  # fmt: skip
    view = account_lines._view(reference, row, before, None)
    assert (view["state"], view["note"]) == (account_lines.CHECK, "Business unit guessed: check it")
    assert view["why"] == "this supplier's usual object.subsidiary, its business unit a guess"
    picked = account_lines._view(reference, {**row, "predicted_cost_center": "0031061010"}, before, None)
    assert picked["state"] != account_lines.CHECK


# --- the printed tax under the lines --------------------------------------------------------------------------------

TAX_NAMES = ("tax_type", "tax_province", "tax_rate_pct", "tax_taxable", "tax_amount")


def test_an_invoice_with_two_printed_taxes_approved_untouched_keeps_every_tax_row_to_the_cent(
    chart_company, chart_company_client
):
    """D-418: the printed tax has no card of its own on the screen with a chart; its rows are still posted, once each,
    so the page sent as opened keeps every tax the invoice prints (a form without them would store none)."""
    page = _page(chart_company, chart_company_client, "quebec")
    printed = chart_company.store.get_invoice(page.id)["ai_output"]["tax_lines"]
    assert len(printed) >= 2
    before = {name: page.form.get(name) for name in TAX_NAMES}
    page.check()
    assert {name: page.form.get(name) for name in TAX_NAMES} == before
    assert page.approve().get("redirect")
    kept = chart_company.store.get_invoice(page.id)["final_output"]["tax_lines"]
    columns = ("tax_type", "rate", "taxable_amount", "tax_amount")
    assert [[f"{t[c]:.5f}" if c != "tax_type" else t[c] for c in columns] for t in kept] == [
        [f"{t[c]:.5f}" if c != "tax_type" else t[c] for c in columns] for t in printed
    ]


def test_the_printed_tax_is_corrected_under_the_lines_with_no_card_of_its_own(chart_company, chart_company_client):
    """D-418: with a chart the "Tax as printed" card is gone; the tax rows are in the lines card's tax table fold,
    opened by "Correct the printed tax" beside the tax sentence, with "Add a tax the reader missed"."""
    page = _page(chart_company, chart_company_client, "quebec")
    text = page.text
    assert 'data-fold="tax"' not in text and "Tax as printed" not in text
    card = text[text.index('<section class="card inv-lines">') : text.index('data-fold="posting"')]
    fold = card[card.index('<details class="inv-taxtable"') :]
    for name in TAX_NAMES:
        assert text.count(f'name="{name}"') == fold.count(f'name="{name}"') >= 3, name  # two rows and the template
    assert '<tbody data-grid="taxes">' in fold and "Add a tax the reader missed" in fold
    assert card.index('data-live="taxline"') < card.index("data-correct-tax") < card.index('class="inv-taxtable"')
    assert "Correct the printed tax" in card


# --- the place of supply beside the lines ---------------------------------------------------------------------------


def test_the_place_of_supply_is_one_select_in_the_lines_card_with_a_mention_left_under_more_details(
    chart_company, chart_company_client
):
    """D-421: with a chart the province whose taxes each line's Tax box offers is picked above the lines, always
    in view; More details only says it. One select, so one value is posted."""
    page = _page(chart_company, chart_company_client, "one_line")
    text = page.text
    assert text.count('name="ship_to_province"') == 1 and len(page.form["ship_to_province"]) == 1
    card = text[text.index('<section class="card inv-lines">') : text.index('id="lines"')]
    pick = card[card.index('data-field="ship_to_province"') :]
    assert 'name="ship_to_province"' in pick and "<details" not in card
    more = text[text.index("data-more-details") : text.index('<section class="card inv-lines">')]
    assert "data-supply-said" in more and 'data-field="ship_to_province"' not in more


def _blank_choice(text: str) -> str:
    select = re.search(r'<select name="ship_to_province".*?</select>', text, flags=re.S).group(0)
    return html_unescape(re.search(r'<option value=""(?: selected)?>([^<]*)</option>', select).group(1))


def test_the_blank_place_of_supply_names_the_province_picking_it_gives_not_the_one_printed(
    chart_company, chart_company_client
):
    """B-3716: the Quebec invoice's ship-to is printed, Settings' province is Alberta: the blank choice says
    Alberta, the province the checks use once it is picked, and says it again once the page is drawn with it
    picked."""
    page = _page(chart_company, chart_company_client, "quebec")
    assert page.form["ship_to_province"] == ["QC"]
    assert _blank_choice(page.text) == "Not printed: AB · Alberta"
    form = {**page.form, "ship_to_province": [""]}
    answer = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()
    assert answer["supply"]["label"] == "AB · Alberta" and answer["supply"]["blank"] == "Not printed: AB · Alberta"
    assert answer["supply"]["why"].startswith("your province (Settings)")
    again = _page(chart_company, chart_company_client, "quebec")
    assert again.form["ship_to_province"] == [""] and _blank_choice(again.text) == "Not printed: AB · Alberta"
    assert re.search(r"data-supply-said>AB · Alberta<", again.text)


def test_the_blank_place_of_supply_is_the_province_the_tax_check_takes_with_no_ship_to():
    from types import SimpleNamespace

    from ap_coder.coding.tax import place_of_supply
    from ap_coder.web.invoice_grid import supply_line

    ours = SimpleNamespace(site_provinces={"CC7": "MB"}, our_province="SK")
    nothing = SimpleNamespace(site_provinces={}, our_province="")
    cases = [  # (header, cost centers, setup, what the blank choice says)
        ({"ship_to_province": "QC", "supplier_province": "ON"}, [""], ours, "Not printed: SK · Saskatchewan"),
        ({"ship_to_province": "QC", "supplier_province": "ON"}, ["cc7"], ours, "Not printed: MB · Manitoba"),
        ({"ship_to_province": "NB", "supplier_province": "ON"}, [], nothing, "Not printed: ON · Ontario"),
        ({"ship_to_province": "OUTSIDE_CANADA", "supplier_province": ""}, [], ours, "Not printed: SK · Saskatchewan"),
        ({"ship_to_province": "", "supplier_province": "NS"}, [], ours, "Not printed: SK · Saskatchewan"),
        ({"ship_to_province": "PE", "supplier_province": ""}, [], nothing, "Unknown"),
    ]
    for header, centers, setup, words in cases:
        lines = [{"predicted_cost_center": c} for c in centers]
        assert supply_line(header, lines, setup)["blank"] == words, header
        blank = SimpleNamespace(ship_to_province="", supplier_province=header["supplier_province"],
                                line_items=[SimpleNamespace(predicted_cost_center=c) for c in centers])  # fmt: skip
        checked = place_of_supply(blank, setup)
        assert words.endswith(f"{checked} · {PROVINCE_NAMES[checked]}" if checked else "Unknown"), header
        assert supply_line({**header, "ship_to_province": ""}, lines, setup)["blank"] == words, header


def test_a_tax_of_another_province_points_at_the_place_of_supply_beside_the_lines(chart_company, chart_company_client):
    """D-421: QST charged on an invoice set to Alberta: the findings about the province name the place of
    supply, so their menu's "Go to" lands on the select beside the lines."""
    page = _page(chart_company, chart_company_client, "quebec")
    form = {**page.form, "ship_to_province": ["AB"]}
    checks = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()["sections"]["checks"]
    pointed = dict(re.findall(r'data-code="(\w+)" data-field-of="(\w+)"', checks))
    assert {"TAX_PROVINCE_DIFFERS", "TAX_REGIME_MISMATCH"} <= set(pointed), checks
    for code in ("TAX_TYPE_NOT_LEVIED", "TAX_REGIME_MISMATCH", "TAX_PROVINCE_DIFFERS"):
        assert pointed.get(code, "ship_to_province") == "ship_to_province", code


def test_an_unknown_place_of_supply_points_at_the_select_beside_the_lines(chart_company, chart_company_client):
    """B-3720: no ship-to, no vendor province and none in Settings: the finding's menu goes to the place of supply
    above the lines, and its Help says where that is."""
    from ap_coder.ops.help import CHECKS

    chart_company.store.set_setting("our_province", "")
    page = _page(chart_company, chart_company_client, "quebec")
    form = {**page.form, "ship_to_province": [""], "supplier_province": [""]}
    checks = chart_company_client.post(f"/review/{page.id}/check", data=form, headers=PAGE).json()["sections"]["checks"]
    pointed = dict(re.findall(r'data-code="(\w+)" data-field-of="(\w+)"', checks))
    assert pointed.get("PROVINCE_UNKNOWN") == "ship_to_province", checks
    assert "above the lines" in CHECKS["PROVINCE_UNKNOWN"].action


def test_the_right_panel_names_its_invoice_and_lines_sections(
    chart_company, chart_company_client, demo_template, tmp_path
):
    """D-424: with a chart the invoice card and the lines card each open on a one-line head; the place of supply
    is on the lines' head. The screen without a chart keeps its own heads."""
    text = _page(chart_company, chart_company_client, "one_line").text
    head = text[text.index('class="card inv-details inv-head"') : text.index("data-more-details")]
    assert '<div class="inv-card-head"><b>Invoice</b>' in head
    lines = text[text.index('<section class="card inv-lines">') : text.index('id="lines"')]
    named = lines[lines.index('<div class="inv-card-head inv-lines-head"><b>Lines</b>') :]
    assert 'name="ship_to_province"' in named
    store = copy_database(demo_template, tmp_path / "plain" / "ap_coder.db")
    plain = client_for(store).get(f"/review/{store.list_invoices()[0]['id']}").text
    assert "inv-card-head" not in plain and "Invoice details" in plain and "Line items" in plain


def test_units_are_shown_and_approved_as_they_are_whole_or_split(chart_company, chart_company_client):
    """B-3857: the Units box showed a line's units to 6 significant figures, and the page posts what it shows: a fuel
    meter's 1,234.567 litres typed on an account taking units (posting edit code U) were approved as 1,234.57, and
    split half and half (B-3851) as 617.285 twice, not 617.2835: JD Edwards (VNU) got 1,234.57."""
    store = chart_company.store
    page = _page(chart_company, chart_company_client, "one_line")
    account = page.lines[0].account
    _posting_edit(store, account, "U")
    page.check()
    answer = chart_company_client.post(f"/review/{page.id}/check", data={**page.form, "line_units": ["1234.567"]},
                                       headers=PAGE)  # fmt: skip
    assert answer.status_code == 200 and answer.json()["lines"][0]["ledger"]["units"] == "1234.567"
    page.open()
    assert page.form["line_units"] == ["1234.567"]
    page.split(1, {account: 50.0, f"{account} ": 50.0})  # (the same account twice: the box ignores the space)
    assert page.form["line_units"] == ["617.2835", "617.2835"]
    assert page.approve()["ok"]
    stored = store.get_invoice(page.id)["final_output"]["line_items"]
    assert [li["units"] for li in stored] == [617.2835, 617.2835]
