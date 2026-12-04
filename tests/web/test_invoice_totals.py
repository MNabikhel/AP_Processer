"""The review screen's Rates and GL accounts (``invoice_totals.tax_check``) and its GL posting preview and spend bar
(``distribution``, ``spend_split``): the account each tax posts to, said true of a tax JD Edwards posts itself from the
voucher's pay item."""

from __future__ import annotations

import html
import json
import re

import pytest

from ap_coder.coding.tax import build_gl_distribution
from ap_coder.core.reference_data import ReferenceData, ReferenceTable
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import APPROVED, FAILED, PARKED, PENDING, REJECTED, REVIEW
from ap_coder.core.tax_setup import TaxRateTable, TaxSetup, TaxTreatment
from ap_coder.erp import jde_review, jde_settings
from ap_coder.web.invoice_totals import distribution, spend_split, tax_check
from tests.browser import settle
from tests.conftest import DATA
from tests.web.test_web_invoice import PAGE, form_of
from tests.web.test_web_review_voucher import _id, _jde_on, browser, demo_db, me, store

__all__ = ["browser", "demo_db", "me", "store"]  # the review screen's fixtures, shared

JDE = "posted by JD Edwards"
EXPENSE = "expense lines"
UNMAPPED = "⚠ not mapped"


def _reference(**treatments: str) -> ReferenceData:
    """A JD Edwards set-up's Tax setup: the GST, HST and QST recovered with no account of AP Coder's, the PST kept in
    the expense; ``treatments`` changes one ({"QST": "expense_to_line"}, {"GST": "recoverable:2310"})."""
    given = {"GST": "recoverable", "HST": "recoverable", "QST": "recoverable", "PST": "expense_to_line", **treatments}
    setup = {t: TaxTreatment(t, *how.split(":")) for t, how in given.items()}
    rates = TaxRateTable.load(DATA / "canada_tax_rates.csv")
    return ReferenceData(ReferenceTable("GL accounts", "gl_code", []), tax=TaxSetup(rates, setup))


def _invoice(prov: str, taxes: list[tuple[str, float]], reference: ReferenceData,
             exempt: tuple[str, ...] = ()) -> tuple[InvoiceCoding, dict]:  # fmt: skip
    """A made-up invoice of one line of 640.00, delivered in ``prov``, charged each (tax, rate); its line exempt from
    the taxes ``exempt`` names."""
    lines = [{"line_number": 1, "description": "shelving", "quantity": 1, "unit_price": 640.0, "amount": 640.0,
              "predicted_gl_code": "6010", "predicted_cost_center": "CC100",
              "taxes_applied": [t for t, _ in taxes], "tax_exempt": list(exempt)}]  # fmt: skip
    tax_lines = [{"tax_type": t, "province": "" if t == "GST" else prov, "rate": rate, "taxable_amount": 640.0,
                  "tax_amount": round(640.0 * rate, 2)} for t, rate in taxes]  # fmt: skip
    tax = round(sum(t["tax_amount"] for t in tax_lines), 2)
    out = {"vendor_name": "Birchwood Fixtures Ltd", "invoice_number": "BF-7731", "invoice_date": "2026-09-14",
           "currency": "CAD", "supplier_province": prov, "ship_to_province": prov,
           "gst_hst_registration_number": "123456782RT0001", "subtotal": 640.0, "tax_lines": tax_lines,
           "tax_total": tax, "grand_total": round(640.0 + tax, 2), "confidence_score": 0.99,
           "line_items": lines}  # fmt: skip
    coding = InvoiceCoding.model_validate(out)
    out["gl_distribution"] = build_gl_distribution(coding, reference.tax)
    return coding, out


def _posts_to(prov, taxes, js, **treatments) -> dict[str, str]:
    """{tax: its "Posts to"} as the review screen works it out, with JD Edwards in use (``js``) or not (None)."""
    reference = _reference(**treatments)
    coding, out = _invoice(prov, taxes, reference)
    return {r["tax"]: r["posts_to"] for r in tax_check(coding, reference, output=out, js=js)}


def _jde(**kw) -> jde_settings.JdeSettings:
    return jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, default_bu="100", **kw)


QUEBEC = [("GST", 0.05), ("QST", 0.09975)]
BC = [("GST", 0.05), ("PST", 0.07)]


def test_a_tax_jd_edwards_posts_itself_is_said_posted_by_jd_edwards_not_unmapped():
    """B-3603: with JD Edwards in use and the tax recovered on the voucher's pay item (no account of AP Coder's, by
    right), Rates and GL accounts said "⚠ not mapped" of the GST, the HST and a recovered QST."""
    assert _posts_to("QC", QUEBEC, _jde()) == {"GST": JDE, "QST": JDE}
    assert _posts_to("ON", [("HST", 0.13)], _jde()) == {"HST": JDE}
    # an account set in the Tax setup is not the one JD Edwards posts to
    assert _posts_to("QC", QUEBEC, _jde(), GST="recoverable:2310") == {"GST": JDE, "QST": JDE}


def test_a_tax_kept_in_the_expense_still_says_expense_lines():
    # the QST not recovered: kept in the line under code V, the GST still on the pay item
    assert _posts_to("QC", QUEBEC, _jde(), QST="expense_to_line") == {"GST": JDE, "QST": EXPENSE}
    # British Columbia under code C (the map's) and under code V: the PST in the expense either way
    assert _posts_to("BC", BC, _jde()) == {"GST": JDE, "PST": EXPENSE}
    v = _jde(tax_map={**jde_settings.default_tax_map(), "BC": jde_settings.TaxArea("ZBCGP", "V")})
    assert _posts_to("BC", BC, v) == {"GST": JDE, "PST": EXPENSE}


def test_with_the_tax_coded_to_gl_accounts_or_no_jd_edwards_the_column_is_as_before():
    gl = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GL, default_bu="100")
    assert _posts_to("QC", QUEBEC, gl) == {"GST": UNMAPPED, "QST": UNMAPPED}  # it goes to an account of ours
    assert _posts_to("QC", QUEBEC, gl, GST="recoverable:2310", QST="recoverable:2320") == {"GST": "2310", "QST": "2320"}
    assert _posts_to("QC", QUEBEC, None) == {"GST": UNMAPPED, "QST": UNMAPPED}
    assert _posts_to("BC", BC, None, GST="recoverable:2310") == {"GST": "2310", "PST": EXPENSE}
    # a tax on its own account under code V is not the pay item's: its account, or not mapped
    assert _posts_to("QC", QUEBEC, _jde(), QST="expense_separate") == {"GST": JDE, "QST": UNMAPPED}


def test_a_voucher_held_for_its_tax_area_still_says_where_the_tax_goes_once_keyed():
    """The hold is the voucher's own finding (JDE_TAX_AREA); the column says where the tax goes once it is given its
    tax area, as the checks ask no account for it."""
    held = _jde(tax_map={**jde_settings.default_tax_map(), "QC": jde_settings.TaxArea("", "V")})
    _coding, out = _invoice("QC", QUEBEC, _reference())
    assert any("no JDE tax area for QC" in why for why in jde_review.voucher_view(out, held, "10023")["not_ready"])
    assert _posts_to("QC", QUEBEC, held) == {"GST": JDE, "QST": JDE}


def test_a_tax_the_tax_setup_does_not_recover_is_never_said_posted_by_jd_edwards():
    """B-3615: the voucher's code alone decided the words, and it has no say of a tax with nothing charged, nor of
    one the Tax setup keeps out of the pay item under code C or B: a row of 0.00 of a tax kept in the expense (the
    PST printed as 0.00 on an Ontario invoice) and a GST not recovered in British Columbia said "posted by JD
    Edwards", beside tax sentences saying "not recovered" and a posting preview naming its account."""
    assert _posts_to("ON", [("HST", 0.13), ("PST", 0.0)], _jde()) == {"HST": JDE, "PST": EXPENSE}
    own = _posts_to("QC", [("GST", 0.05), ("QST", 0.0)], _jde(), QST="expense_separate:6990")
    assert own == {"GST": JDE, "QST": "6990"}
    # a row of 0.00 of a tax the Tax setup recovers is still JD Edwards' to post, never "not mapped"
    assert _posts_to("ON", [("HST", 0.13), ("GST", 0.0)], _jde()) == {"HST": JDE, "GST": JDE}
    # the GST kept in the expense, or on its own account: under code C (the map's) and code B (the PST owed)
    assert _posts_to("BC", BC, _jde(), GST="expense_to_line") == {"GST": EXPENSE, "PST": EXPENSE}
    assert _posts_to("BC", BC, _jde(), GST="expense_separate:6991") == {"GST": "6991", "PST": EXPENSE}
    assert _posts_to("BC", [("GST", 0.05)], _jde(), GST="expense_to_line") == {"GST": EXPENSE}


def test_the_review_screen_passes_the_vouchers_taxes_in(client, store):
    """The review screen's own Rates and GL accounts: the demo's GST, mapped to an account of AP Coder's, is the pay
    item's once JD Edwards is the export in use; its PST stays in the expense."""

    def posts_to(invoice_id: int) -> list[str]:
        answer = client.post(f"/review/{invoice_id}/check", data=form_of(store, invoice_id), headers=PAGE).json()
        rates = html.unescape(answer["sections"]["taxcheck"]).split("Rates and GL accounts", 1)[1]
        return re.findall(r'<td class="w">([^<]*)</td>', rates)

    invoice_id = _id(store, "Prairie")
    assert posts_to(invoice_id) == ["2310", EXPENSE]  # the GST, the province's PST
    _jde_on(store, default_bu="CC400")  # a new set-up codes the tax to G/L accounts: its own account
    assert posts_to(invoice_id) == ["2310", EXPENSE]
    _jde_on(store, default_bu="CC400", amount_mode=jde_settings.AMOUNT_TAX)
    assert posts_to(invoice_id) == [JDE, EXPENSE]


# --- The GL posting preview and the spend bar say what Rates and GL accounts says -----------------------------------


def _preview(prov, taxes, js, exempt=(), credit=False, **treatments) -> tuple[dict[str, tuple], dict[str, str], list]:
    """({tax: (GL account cell, its to-do mark, JDE account cell)} of the preview's Tax rows, {tax: Posts to} and the
    spend bar's labels, of one made-up invoice (a credit note: every amount the other way)."""
    reference = _reference(**treatments)
    coding, out = _invoice(prov, taxes, reference, exempt)
    if credit:
        out = {**out, "subtotal": -out["subtotal"], "tax_total": -out["tax_total"], "grand_total": -out["grand_total"],
               "tax_lines": [{**t, "taxable_amount": -t["taxable_amount"], "tax_amount": -t["tax_amount"]}
                             for t in out["tax_lines"]],
               "line_items": [{**li, "unit_price": -li["unit_price"], "amount": -li["amount"]}
                              for li in out["line_items"]]}  # fmt: skip
        coding = InvoiceCoding.model_validate({k: v for k, v in out.items() if k != "gl_distribution"})
        out["gl_distribution"] = build_gl_distribution(coding, reference.tax)
    rows = {r["description"].split()[0]: (r["gl"], r["todo"], r["account"])
            for r in distribution(out, reference, js)["rows"] if r["kind"] == "Tax"}  # fmt: skip
    posts = {r["tax"]: r["posts_to"] for r in tax_check(coding, reference, output=out, js=js)}
    return rows, posts, [s["label"] for s in spend_split(out, reference, js)]


def test_the_posting_preview_says_a_tax_jd_edwards_posts_itself_is_posted_by_jd_edwards():
    """B-3631: with JD Edwards in use and the tax recovered on the voucher's pay item, the preview's GL account cell
    said "⚠ not mapped" with its to-do mark and the spend bar "Unmapped (tax)", beside its own JDE account cell and
    Rates and GL accounts saying "posted by JD Edwards"."""
    posted = (JDE, False, JDE)
    rows, posts, bar = _preview("QC", QUEBEC, _jde())
    assert rows == {"GST": posted, "QST": posted} and posts == {"GST": JDE, "QST": JDE}
    assert bar == ["6010", "QST posted by JD Edwards", "GST posted by JD Edwards"]
    rows, posts, bar = _preview("ON", [("HST", 0.13)], _jde())
    assert rows == {"HST": posted} and posts == {"HST": JDE} and "HST posted by JD Edwards" in bar
    # an account set in the Tax setup is not the one JD Edwards posts to
    rows, posts, bar = _preview("QC", QUEBEC, _jde(), GST="recoverable:2310")
    assert rows == {"GST": posted, "QST": posted} and "GST posted by JD Edwards" in bar
    # the QST kept in the expense: no Tax row of its own, the GST still the pay item's
    rows, posts, _bar = _preview("QC", QUEBEC, _jde(), QST="expense_to_line")
    assert rows == {"GST": posted} and posts == {"GST": JDE, "QST": EXPENSE}
    # British Columbia under code C (the map's) and under code V: the GST the pay item's, the PST in the expense
    rows, posts, _bar = _preview("BC", BC, _jde())
    assert rows == {"GST": posted} and posts == {"GST": JDE, "PST": EXPENSE}
    v = _jde(tax_map={**jde_settings.default_tax_map(), "BC": jde_settings.TaxArea("ZBCGP", "V")})
    rows, posts, _bar = _preview("BC", BC, v)
    assert rows == {"GST": posted} and posts == {"GST": JDE, "PST": EXPENSE}
    # a credit note: the same words (nothing to draw on the bar)
    rows, posts, bar = _preview("QC", QUEBEC, _jde(), credit=True)
    assert rows == {"GST": posted, "QST": posted} and posts == {"GST": JDE, "QST": JDE} and bar == []


def test_the_posting_preview_names_no_jd_edwards_posting_where_the_vouchers_code_recovers_nothing():
    """B-3631: where the voucher's code recovers nothing (the exempt code or a blank one, the province of supply
    unknown, a British Columbia invoice of the GST alone whose lines are all exempt from the PST), the voucher posts
    the tax to an account of AP Coder's and is held for want of one (TAX_GL_UNMAPPED): the preview's JDE account cell
    said "posted by JD Edwards" all the same."""
    unmapped = (UNMAPPED, True, "not mapped")
    for code in ("E", ""):
        js = _jde(tax_map={**jde_settings.default_tax_map(), "QC": jde_settings.TaxArea("ZQCGQ", code)})
        rows, posts, bar = _preview("QC", QUEBEC, js)
        assert rows == {"GST": unmapped, "QST": unmapped} and posts == {"GST": UNMAPPED, "QST": UNMAPPED}
        assert bar == ["6010", "QST ⚠ not mapped", "GST ⚠ not mapped"]
    rows, posts, bar = _preview("", [("GST", 0.05)], _jde())
    assert rows == {"GST": unmapped} and posts == {"GST": UNMAPPED} and "GST ⚠ not mapped" in bar
    rows, posts, _bar = _preview("BC", [("GST", 0.05)], _jde(), exempt=("PST",))
    assert rows == {"GST": unmapped} and posts == {"GST": UNMAPPED}
    # with an account of AP Coder's for it: that account, as the voucher posts it
    rows, posts, bar = _preview("BC", [("GST", 0.05)], _jde(), exempt=("PST",), GST="recoverable:2310")
    assert rows["GST"][:2] == ("2310", False) and rows["GST"][2] != JDE and posts == {"GST": "2310"}
    assert "2310 (tax)" in bar


def test_with_the_tax_coded_to_gl_accounts_or_no_jd_edwards_the_preview_is_as_before():
    gl = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GL, default_bu="100")
    rows, posts, bar = _preview("QC", QUEBEC, gl)
    assert rows == {"GST": (UNMAPPED, True, "not mapped"), "QST": (UNMAPPED, True, "not mapped")}
    assert bar == ["6010", "QST ⚠ not mapped", "GST ⚠ not mapped"]
    rows, posts, bar = _preview("QC", QUEBEC, gl, GST="recoverable:2310", QST="recoverable:2320")
    assert [r[:2] for r in rows.values()] == [("2310", False), ("2320", False)] and JDE not in str(rows)
    # JD Edwards not the export in use (or hidden): every word as before
    rows, posts, bar = _preview("QC", QUEBEC, None)
    assert rows == {"GST": (UNMAPPED, True, None), "QST": (UNMAPPED, True, None)}
    assert bar == ["6010", "Unmapped (tax)"]
    rows, posts, bar = _preview("BC", BC, None, GST="recoverable:2310")
    assert rows == {"GST": ("2310", False, None)} and bar == ["6010", "2310 (tax)"]


def test_the_review_screens_posting_preview_and_spend_bar_say_where_the_voucher_puts_the_tax(client, store):
    """The review screen's own preview and bar: the demo's GST, on an account of AP Coder's while the tax is coded to
    G/L accounts, is the pay item's once JD Edwards takes the tax on the voucher."""

    def posting(invoice_id: int) -> str:
        answer = client.post(f"/review/{invoice_id}/check", data=form_of(store, invoice_id), headers=PAGE).json()
        return html.unescape(answer["sections"]["posting"])

    invoice_id = _id(store, "Prairie")
    before = posting(invoice_id)
    assert JDE not in before and "(tax)" in before  # not in use: as before
    _jde_on(store, default_bu="CC400")
    assert JDE not in posting(invoice_id)
    _jde_on(store, default_bu="CC400", amount_mode=jde_settings.AMOUNT_TAX)
    shown = posting(invoice_id)
    assert "GST posted by JD Edwards" in shown and "(tax)" not in shown and "⚠ not mapped" not in shown


# --- The read-only page of an invoice no longer in review says what the page in review said ------------------------


def _stored(store, invoice_id: int, doc: dict, status: str = APPROVED) -> None:
    """Invoice ``invoice_id`` as an older build or this one left it: ``doc`` its coding (the reviewer's once approved
    or waiting for a second approval, else the one read), in ``status``."""
    final = json.dumps(doc) if status in (APPROVED, PENDING) else None
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET status = ?, final_output = ?, ai_output = ? WHERE id = ?",
                     (status, final, json.dumps(doc), invoice_id))  # fmt: skip


def _card(client, invoice_id: int) -> tuple[dict[str, tuple], bool]:
    """({tax: (GL account cell, its to-do mark, JDE account cell or None)} of the Tax rows of the read-only page's GL
    posting card, and whether the card has its JDE account column)."""
    page = client.get(f"/review/{invoice_id}")
    assert page.status_code == 200
    card = page.text.split('<section class="card inv-posting">', 1)[1].split("</section>", 1)[0]
    rows = {}
    for row in re.findall(r"<tr data-post-line=.*?</tr>", card, re.S):
        if '<span class="rvw-kind">Tax</span>' not in row:
            continue
        gl = re.search(r'<div class="gl( todo)?" title="[^"]*">([^<]*)<small>', row)
        jde = re.search(r"<td class=\"c-jde[^\"]*\" data-ani>([^<]*)</td>", row)
        desc = re.search(r'<td class="w c-desc">([^<]*)</td>', row)
        rows[html.unescape(desc[1]).split()[0]] = (html.unescape(gl[2]), bool(gl[1]),
                                                   html.unescape(jde[1]) if jde else None)  # fmt: skip
    return rows, "JDE account</th>" in card


def test_the_read_only_page_says_a_tax_jd_edwards_posts_itself_is_posted_by_jd_edwards(client, store):
    """B-3640: with JD Edwards the export in use, the read-only page of an approved or rejected invoice drew its GL
    posting card without the JD Edwards settings: a GST, HST or QST recovered on the voucher's pay item read "⚠ not
    mapped" with the to-do mark, where the page in review said "posted by JD Edwards" (B-3631)."""
    _jde_on(store, default_bu="100", amount_mode=jde_settings.AMOUNT_TAX)
    invoice_id = _id(store, "Prairie")
    posted = (JDE, False, JDE)
    _stored(store, invoice_id, _invoice("QC", QUEBEC, _reference())[1])
    assert _card(client, invoice_id) == ({"GST": posted, "QST": posted}, True)
    _stored(store, invoice_id, _invoice("ON", [("HST", 0.13)], _reference())[1])
    assert _card(client, invoice_id) == ({"HST": posted}, True)
    _stored(store, invoice_id, _invoice("QC", QUEBEC, _reference())[1], REJECTED)
    assert _card(client, invoice_id) == ({"GST": posted, "QST": posted}, True)
    # the QST kept in the expense: no Tax row of its own, the GST still the pay item's
    _stored(store, invoice_id, _invoice("QC", QUEBEC, _reference(QST="expense_to_line"))[1])
    assert _card(client, invoice_id) == ({"GST": posted}, True)
    # needing an account of AP Coder's and having none: the voucher's code recovers nothing
    _jde_on(store, default_bu="100", amount_mode=jde_settings.AMOUNT_TAX,
            tax_map={**jde_settings.default_tax_map(), "QC": jde_settings.TaxArea("ZQCGQ", "E")})  # fmt: skip
    _stored(store, invoice_id, _invoice("QC", QUEBEC, _reference())[1])
    unmapped = (UNMAPPED, True, "not mapped")
    assert _card(client, invoice_id) == ({"GST": unmapped, "QST": unmapped}, True)
    # the tax coded to G/L lines: its account, or "not mapped" where it has none
    _jde_on(store, default_bu="100", amount_mode=jde_settings.AMOUNT_GL)
    assert _card(client, invoice_id) == ({"GST": unmapped, "QST": unmapped}, True)
    _stored(store, invoice_id, _invoice("QC", QUEBEC, _reference(GST="recoverable:2310"))[1])
    rows, _jde_column = _card(client, invoice_id)
    assert rows["GST"][:2] == ("2310", False) and rows["GST"][2] not in (JDE, "not mapped") and JDE not in str(rows)


def test_without_jd_edwards_the_read_only_pages_posting_card_is_as_before(client, store):
    invoice_id = _id(store, "Prairie")
    _stored(store, invoice_id, _invoice("QC", QUEBEC, _reference())[1])
    plain = ({"GST": (UNMAPPED, True, None), "QST": (UNMAPPED, True, None)}, False)
    assert _card(client, invoice_id) == plain
    _jde_on(store, default_bu="100", amount_mode=jde_settings.AMOUNT_TAX)
    store.set_setting(jde_settings.SHOW_SETTING, "0")  # hidden
    assert _card(client, invoice_id) == plain


def _odd(doc: dict) -> list[dict]:
    """Stored documents the voucher's rule cannot judge, as an older build or a failed reading may have left them."""
    tax = doc["tax_lines"][0]
    return [{**doc, "line_items": None}, {**doc, "tax_lines": None},
            {**doc, "tax_lines": [{**tax, "tax_type": "ECO"}]}, {**doc, "tax_lines": [{"tax_type": None}]},
            {**doc, "subtotal": "n/a"}, {**doc, "invoice_date": "last week"},
            {**doc, "currency": 7}, {**doc, "line_items": [{"description": "shelving", "amount": None}]}]  # fmt: skip


@pytest.mark.parametrize("status", [APPROVED, REJECTED, PENDING, PARKED, FAILED, "nogl"])
def test_a_stored_document_the_rule_cannot_judge_still_opens_with_the_card_as_before(client, store, monkeypatch,
                                                                                     status):  # fmt: skip
    """Whatever an invoice no longer in review holds, its read-only page opens; where the JD Edwards rule cannot judge
    it, the card is drawn as it was without the JD Edwards settings."""
    _jde_on(store, default_bu="100", amount_mode=jde_settings.AMOUNT_TAX)
    if status == "nogl":  # waiting for review, with no GL accounts to code it with yet
        monkeypatch.setattr("ap_coder.web.pages.invoice.reference_or_none", lambda _store: None)
    invoice_id = _id(store, "Prairie")
    good = _invoice("QC", QUEBEC, _reference())[1]
    _stored(store, invoice_id, good, REVIEW if status == "nogl" else status)
    assert _card(client, invoice_id)[0] == {"GST": (JDE, False, JDE), "QST": (JDE, False, JDE)}
    for doc in _odd(good):
        _stored(store, invoice_id, doc, REVIEW if status == "nogl" else status)
        assert _card(client, invoice_id) == ({"GST": (UNMAPPED, True, None), "QST": (UNMAPPED, True, None)}, False)
    # a company no longer there, or no province at all: judged, as the page in review judges them
    _stored(store, invoice_id, {**good, "company": "99999"}, REVIEW if status == "nogl" else status)
    assert _card(client, invoice_id)[0] == {"GST": (JDE, False, JDE), "QST": (JDE, False, JDE)}
    _stored(store, invoice_id, {"gl_distribution": good["gl_distribution"], "grand_total": good["grand_total"]},
            REVIEW if status == "nogl" else status)  # fmt: skip
    unmapped = (UNMAPPED, True, "not mapped")
    assert _card(client, invoice_id)[0] == {"GST": unmapped, "QST": unmapped}


# What the read-only page's GL posting card shows in a browser: the columns drawn, whether the table scrolls sideways or
# its total is past the card, and of each row its kind, the width of its GL account, whether that is cut, and its JDE
# account when the cell is drawn and says it in full.
CARD_DRAWN = """() => { const card = document.querySelector('section.inv-posting');
    const wrap = card.querySelector('.rvw-gl'); const box = wrap.getBoundingClientRect();
    const drawn = (e) => getComputedStyle(e).display !== 'none';
    const rows = [...card.querySelectorAll('tbody tr')].map((tr) => { const gl = tr.querySelector('.gl');
        const jde = tr.querySelector('td.c-jde');
        return {kind: tr.querySelector('.rvw-kind').textContent.trim().split(' ')[0],
                gl: Math.round(gl.getBoundingClientRect().width), cut: gl.scrollWidth > gl.clientWidth + 1,
                jde: drawn(jde) && jde.scrollWidth <= jde.clientWidth + 1 ? jde.textContent.trim() : null}; });
    return {columns: [...card.querySelectorAll('thead th')].filter(drawn).map((e) => e.textContent.trim()),
            scroll: wrap.scrollWidth - wrap.clientWidth, rows,
            totalIn: wrap.querySelector('tfoot td:last-child').getBoundingClientRect().right <= box.right + 1}; }"""


def test_in_a_browser_the_read_only_pages_gl_account_keeps_its_room_beside_the_jde_account(browser, store):
    """B-3642: with JD Edwards the export in use and cost centers, the read-only page's GL posting card took the JDE
    account column (B-3640) in the narrow card it has beside the document: on a 1366 laptop each line's GL account was
    cut to its first figure ("6…") and the tax's "posted by JD Edwards" to "p…", and at 150% zoom the account lost
    its name."""
    _jde_on(store, default_bu="100", amount_mode=jde_settings.AMOUNT_TAX)
    invoice_id = _id(store, "Prairie")
    _stored(store, invoice_id, _invoice("QC", QUEBEC, _reference())[1])
    chromium, base = browser
    for width, height in ((1920, 1080), (1366, 768), (911, 512), (683, 384)):  # a 1366 laptop at 100%, 150%, 200%
        page = chromium.new_page(viewport={"width": width, "height": height})
        errors: list[str] = []
        page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
        page.goto(f"{base}/review/{invoice_id}")
        settle(page)
        found = page.evaluate(CARD_DRAWN)
        said = (width, found)
        assert found["scroll"] == 0 and found["totalIn"], said  # (B-793, B-821)
        assert {"GL account", "JDE account", "Amount"} <= set(found["columns"]), said
        lines = [row for row in found["rows"] if row["kind"] == "Line"]
        taxes = [row for row in found["rows"] if row["kind"] == "Tax"]
        # each line's account: its number in full and room for the start of its name
        assert lines and all(not row["cut"] and row["gl"] >= 100 for row in lines), said
        assert len(taxes) == 2 and all(row["jde"] == JDE for row in taxes), said  # said in full, in its JDE account
        if width == 1920:  # with the room for it, the cost center stays
            assert "Cost center" in found["columns"], said
        assert errors == []
        page.close()
