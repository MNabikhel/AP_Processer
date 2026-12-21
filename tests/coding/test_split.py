"""Splitting a line across GL accounts / cost centers."""

import math
import re

import pandas as pd
import pytest

from ap_coder.ai.pipeline import finalise_coding
from ap_coder.coding import posting_edits
from ap_coder.coding.review import coding_from_inputs, is_blank, split_line
from ap_coder.core.chart import BuRow, ChartRow
from ap_coder.core.config import Settings
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.web import invoice_grid
from ap_coder.web.invoice_form import Draft, lines_frame, tax_frame
from tests.coding.test_posting_edits import MAIN, _chart, _coding, _found, _journal
from tests.conftest import SAMPLE_STEM, SAMPLES
from tests.webclient import client_for, draft_form, follow, post
from tests.webclient import gt as _gt


def test_split_keeps_the_total_and_the_numbering(reference):
    gt = _gt()
    lines = pd.DataFrame(gt["line_items"])
    out = split_line(lines, 4, [("6110", "CC400", 60), ("6110", "CC200", 25), ("6100", "CC200", 15)])
    assert out["line_number"].tolist() == [1, 2, 3, 4, 6, 7, 5]  # the parts under the line split (B-1188)
    assert round(out["amount"].sum(), 2) == gt["subtotal"]
    parts = out[out["description"].str.startswith("Implementation consulting")]
    assert parts["amount"].tolist() == [1080.0, 450.0, 270.0] and parts["quantity"].tolist() == [7.2, 3.0, 1.8]
    assert parts["predicted_cost_center"].tolist() == ["CC400", "CC200", "CC200"]
    header = {k: gt[k] for k in gt if k not in ("line_items", "tax_lines", "confidence_score")}
    coding, problems = coding_from_inputs(header, out, pd.DataFrame(gt["tax_lines"]), gt)
    assert problems == []
    _, report = finalise_coding(coding, reference, Settings())
    codes = {i.code for i in report.issues}
    assert not codes & {"LINE_NUMBERING", "LINE_MATH", "SUBTOTAL_MISMATCH", "TAX_BASE_MISMATCH", "POSTING_UNBALANCED"}


def test_rounding_goes_to_the_last_part():
    lines = pd.DataFrame([{"line_number": 1, "description": "x", "quantity": 1, "unit_price": 100.0, "amount": 100.0,
                           "predicted_gl_code": "6000", "predicted_cost_center": "", "taxes_applied": []}])  # fmt: skip
    out = split_line(lines, 1, [("", "", 33.33), ("", "", 33.33), ("", "", 33.34)])
    assert out["amount"].tolist() == [33.33, 33.33, 33.34] and set(out["predicted_gl_code"]) == {"6000"}


@pytest.mark.parametrize("parts", [[], [("6000", "", 60), ("6000", "", 30)], [("6000", "", 100), ("6000", "", 0)]])
def test_bad_splits_are_refused(parts):
    with pytest.raises(ValueError):
        split_line(pd.DataFrame(_gt()["line_items"]), 1, parts)
    with pytest.raises(ValueError):
        split_line(pd.DataFrame(_gt()["line_items"]), 99, [("6000", "", 100)])


def test_split_from_the_review_screen(tmp_path):
    from tests.web.test_web_invoice import form_of

    store = Store(tmp_path / "private" / "ap_coder.db")
    load_sample_setup(store)
    invoice_id = store.add_invoice(SAMPLES / f"{SAMPLE_STEM}.pdf", _gt(), {"requires_review": False})
    client = client_for(store)
    line = _gt()["line_items"][1]
    data = {**form_of(store, invoice_id), "split_line": "2", "part_gl": [line["predicted_gl_code"]] * 2,
            "part_cc": [line["predicted_cost_center"]] * 2, "part_pct": ["50", "50"]}  # fmt: skip
    answer = post(client, f"/review/{invoice_id}/split", data).json()
    assert answer["ok"] and "Line 2 split in 2" in answer["toast"]["text"]
    follow(client, post(client, f"/review/{invoice_id}/approve", draft_form(client, invoice_id)))
    final = store.get_invoice(invoice_id)["final_output"]
    servers = [li for li in final["line_items"] if li["description"].startswith("Dell PowerEdge")]
    assert [li["amount"] for li in servers] == [4450.0, 4450.0] and len(final["line_items"]) == 6
    assert len(store.feedback_rows()) == 6


# --- Split by dollar amount (D-126) --------------------------------------------------------------------------------


def _one_line(amount: float = 890.0, quantity: float = 10.0) -> pd.DataFrame:
    return pd.DataFrame([{"line_number": 1, "description": "HP 26X toner", "quantity": quantity,
                          "unit_price": amount / quantity, "amount": amount, "predicted_gl_code": "6000",
                          "predicted_cost_center": "", "taxes_applied": []}])  # fmt: skip


def test_split_by_amount_keeps_the_amounts_typed():
    """An invoice line shared out in dollars ("500.00 to office supplies, the rest to IT"): the parts are the amounts
    typed, to the cent, and the quantity follows in proportion."""
    out = split_line(_one_line(), 1, [("6000", "", 500.0), ("6010", "", 390.0)], by="amount")
    assert out["amount"].tolist() == [500.0, 390.0]
    assert out["predicted_gl_code"].tolist() == ["6000", "6010"]
    assert out["description"].tolist() == ["HP 26X toner (500.00 of 890.00)", "HP 26X toner (390.00 of 890.00)"]
    assert out["line_number"].tolist() == [1, 2] and round(out["quantity"].sum(), 6) == 10.0


def test_a_credit_note_line_is_split_by_amount_in_minus_amounts():
    out = split_line(_one_line(-100.0, 1.0), 1, [("6000", "", -60.0), ("6010", "", -40.0)], by="amount")
    assert out["amount"].tolist() == [-60.0, -40.0]


@pytest.mark.parametrize(
    ("amounts", "said"),
    [
        ([500.0, 300.0], "the amounts must add up to the line's 890.00 (they add up to 800.00)"),
        ([890.0, 0.0], "every part needs an amount above 0"),
        ([900.0, -10.0], "every part needs an amount above 0"),
        ([500.0, float("nan")], "every part needs an amount"),
    ],
)
def test_a_split_by_amount_that_does_not_add_up_is_refused(amounts, said):
    with pytest.raises(ValueError, match=re.escape(said)):
        split_line(_one_line(), 1, [("6000", "", a) for a in amounts], by="amount")


def test_a_line_of_nothing_is_split_by_percentage_only():
    with pytest.raises(ValueError, match="split by percentage"):
        split_line(_one_line(0.0, 1.0), 1, [("6000", "", 0.0), ("6010", "", 0.0)], by="amount")


def test_split_by_amount_from_the_review_screen(tmp_path):
    from tests.web.test_web_invoice import form_of

    store = Store(tmp_path / "private" / "ap_coder.db")
    load_sample_setup(store)
    invoice_id = store.add_invoice(SAMPLES / f"{SAMPLE_STEM}.pdf", _gt(), {"requires_review": False})
    client = client_for(store)
    line = _gt()["line_items"][1]
    data = {**form_of(store, invoice_id), "split_line": "2", "split_by": "amount",
            "part_gl": [line["predicted_gl_code"], "6010"], "part_cc": [line["predicted_cost_center"]] * 2,
            "part_amount": ["5000", "3900"], "part_pct": ["50", "50"]}  # fmt: skip
    answer = post(client, f"/review/{invoice_id}/split", data).json()
    assert answer["ok"] and "Line 2 split in 2" in answer["toast"]["text"]
    follow(client, post(client, f"/review/{invoice_id}/approve", draft_form(client, invoice_id)))
    final = store.get_invoice(invoice_id)["final_output"]
    servers = [li for li in final["line_items"] if li["description"].startswith("Dell PowerEdge")]
    assert [(li["amount"], li["predicted_gl_code"]) for li in servers] == [(5000.0, line["predicted_gl_code"]),
                                                                          (3900.0, "6010")]  # fmt: skip
    wrong = post(client, f"/review/{invoice_id}/split", {**data, "part_amount": ["5000", "3000"]})
    assert wrong.status_code >= 400 or not wrong.json().get("ok")


# --- Units (an account whose posting edit code is U, D-268) ---------------------------------------------------------


def test_a_split_line_shares_its_units_as_it_shares_its_quantity():
    """Each part of a line with units gets its share of them, to the 4 places JD Edwards is sent (VNU), the last part
    what is left: the parts add up to the line's units, never the line's units once a part. Units a person typed
    (37.5 hours on one call-out) are shared alike; a line with none keeps none (B-3851)."""

    def line(amount, quantity, units):
        frame = _one_line(amount, quantity)
        frame["units"] = [units]
        return frame

    thirds = [("6000", "", 33.33), ("6010", "", 33.33), ("6020", "", 33.34)]
    assert split_line(line(1500.0, 1000.0, 1000.0), 1, [("6000", "", 50), ("6010", "", 50)])["units"].tolist() == [
        500.0, 500.0]  # fmt: skip
    out = split_line(line(900.0, 1.0, "37.5"), 1, thirds)
    assert out["units"].tolist() == [12.4988, 12.4988, 12.5024] and round(out["units"].sum(), 4) == 37.5
    out = split_line(line(-890.0, -10.0, -10.0), 1, [("6000", "", -500.0), ("6010", "", -390.0)], by="amount")
    assert out["units"].tolist() == [-5.618, -4.382] and out["amount"].tolist() == [-500.0, -390.0]
    for blank in (None, "", math.nan):
        assert all(is_blank(u) for u in split_line(line(900.0, 1.0, blank), 1, thirds)["units"])


def test_a_fuel_line_split_over_two_yards_sends_its_litres_once(store):
    """1,000 litres of diesel on a units account, its units filled from the quantity, split half and half between
    two business units: JD Edwards gets 500 litres on each (F0911Z1 VNU), not 1,000 twice (B-3851)."""
    yard2 = "0042061020"
    _chart(store)
    store.import_business_units([BuRow(MAIN, "Yard Operations", "00420", "AD", "ACT"),
                                 BuRow(yard2, "North Yard", "00420", "AD", "ACT")])  # fmt: skip
    store.import_chart([ChartRow(MAIN, "", "", "Yard Operations", 3, "N"),
                        ChartRow(MAIN, "5410", "", "Stationery", 6, ""),
                        ChartRow(MAIN, "5490", "", "Fuel by the Litre", 6, "U"),
                        ChartRow(MAIN, "2310", "", "GST Paid", 6, ""),
                        ChartRow(yard2, "", "", "North Yard", 3, "N"),
                        ChartRow(yard2, "5490", "", "Fuel by the Litre", 6, "U")])  # fmt: skip
    reference = store.reference_data()
    output, _ = finalise_coding(_coding(("5490", 1500.0, 1000)), reference, Settings(), store=store)
    assert output["line_items"][0]["units"] == 1000
    draft = Draft.stored(output)
    lines = invoice_grid.split(draft, 1, [("5490", MAIN, 50.0), ("5490", yard2, 50.0)], has_cc=True)
    assert [li["quantity"] for li in lines] == [500.0, 500.0]
    header = {k: output[k] for k in ("vendor_name", "invoice_number", "invoice_date", "currency", "subtotal",
                                     "tax_total", "grand_total", "ship_to_province")}  # fmt: skip
    coding, problems = coding_from_inputs(header, lines_frame(lines), tax_frame(draft.taxes), output, "")
    assert problems == []
    final, _ = finalise_coding(coding, reference, Settings(), store=store)
    assert [li.get("units") for li in final["line_items"]] == [500.0, 500.0]


def _split_and_approved(store, tmp_path, coding, parts, **typed):
    """``coding``'s line 1 with ``typed`` in its boxes, split into ``parts`` and approved: the lines approved."""
    reference = store.reference_data()
    read, _ = finalise_coding(coding, reference, Settings(), store=store)
    draft = Draft.stored({**read, "line_items": [{**read["line_items"][0], **typed}]})
    header = {k: read[k] for k in ("vendor_name", "invoice_number", "invoice_date", "currency", "subtotal",
                                   "tax_total", "grand_total", "ship_to_province")}  # fmt: skip
    lines = invoice_grid.split(draft, 1, parts, has_cc=True)
    split, problems = coding_from_inputs(header, lines_frame(lines), tax_frame(draft.taxes), read, "")
    assert problems == []
    final, _ = finalise_coding(split, reference, Settings(), store=store)
    filled = posting_edits.filled_in(split, store, reference, None, read["line_items"])
    invoice_id = store.add_invoice(tmp_path / "split.pdf", read, {"requires_review": True})
    store.approve_invoice(invoice_id, final, "pat", filled=filled)
    return final["line_items"]


@pytest.mark.parametrize(("quantity", "typed", "shared"), [(0, {}, 20.0), (0, {"units": 95.0}, 47.5), (120, {}, 60.0)])
def test_a_split_lines_share_of_the_units_is_never_offered_for_the_suppliers_next_line(
    store, tmp_path, quantity, typed, shared
):
    """A line on a units account split half and half, its units shared (B-3851), taught the half as the supplier's
    usual units: its next whole line with no quantity got 20 units, not 40, with nothing said. What was shared is not
    what a line takes: a person is asked for that line's units (B-3881)."""
    reference = _chart(store)
    if not quantity:
        _journal(store, *[("5490", 50.0, "", "", 40.0)] * 2)
    parts = _split_and_approved(store, tmp_path, _coding(("5490", 180.0, quantity)),
                                [("5490", MAIN, 50.0), ("5410", MAIN, 50.0)], **typed)  # fmt: skip
    assert [li.get("units") for li in parts] == [shared, None]
    output, report = finalise_coding(_coding(("5490", 200.0, 0)), reference, Settings(), store=store)
    assert output["line_items"][0].get("units") is None and _found(report) == [(1, "JDE_UNITS_NEEDED")]
    output, report = finalise_coding(_coding(("5490", 200.0, 130)), reference, Settings(), store=store)
    assert output["line_items"][0]["units"] == 130 and _found(report) == []


@pytest.mark.parametrize(("quantity", "units"), [(1000, None), (1, 40.0), (0, 40.0)])
def test_the_units_of_a_split_put_back_together_by_hand_are_asked_for(store, quantity, units):
    """B-3893: a line on a units account split, then one part deleted and the whole amount and quantity typed back on
    the other (not Undo): it kept its share of the units, 500 of 1,000 litres, with nothing said (all of them before
    B-3851). It is said until the units are typed; a part left as it was split has nothing to say."""
    reference = _chart(store)
    coding = _coding(("5490", 1500.0, quantity))
    coding.line_items[0].units = units
    read, _ = finalise_coding(coding, reference, Settings(), store=store)
    whole = read["line_items"][0]["units"]
    draft = Draft.stored(read)
    parts = invoice_grid.split(draft, 1, [("5490", MAIN, 60.0), ("5490", MAIN, 40.0)], has_cc=True)
    header = {k: read[k] for k in ("vendor_name", "invoice_number", "invoice_date", "currency", "subtotal",
                                   "tax_total", "grand_total", "ship_to_province")}  # fmt: skip

    def said(lines):
        coding, problems = coding_from_inputs(header, lines_frame(lines), tax_frame(draft.taxes), read, "")
        assert problems == []
        output, report = finalise_coding(coding, reference, Settings(), store=store)
        found = [(i.line_number, i.severity) for i in report.issues if i.code == "JDE_UNITS_NEEDED"]
        return [li["units"] for li in output["line_items"]], found

    assert said(parts) == ([whole * 0.6, whole * 0.4], [])
    back = {**parts[0], "amount": 1500.0, "quantity": quantity}
    assert said([back]) == ([whole * 0.6], [(1, "warning")])
    assert said([{**back, "units": whole}]) == ([whole], [])
