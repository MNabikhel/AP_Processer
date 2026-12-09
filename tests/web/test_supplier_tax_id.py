"""The supplier list's tax IDs on the review screen (D-219): a supplier picked fills the invoice's GST/HST number, a
number read or typed selects or offers its one supplier, and a number that differs from the chosen supplier's is
approved only with a reason, then confirmed by someone else where people sign in, or said on the keying sheet where
one person works alone."""

from __future__ import annotations

import html
import json
import re

import pytest

from ap_coder.core.store import APPROVED, PENDING, TAX_ID_DIFFERS, TAX_ID_NOTE
from ap_coder.web.pages import exports
from tests.stores import sample_setup_store  # noqa: F401  (the tests' store)
from tests.web.test_server_web import account, log_in, server_client
from tests.web.test_web_invoice import check, form_of
from tests.webclient import PAGE, add_clean, client_for, gt

NORTHWIND, NUMBER = gt()["vendor_name"], gt()["gst_hst_registration_number"]  # "123456782 RT0001"
OTHER, OTHER_NUMBER = "Quarry Road Signs Inc.", "704129930RT0001"
SISTER = "704129930 RT0002"  # another GST/HST account of the same business (a branch's, a division's)
GST = "gst_hst_registration_number"


@pytest.fixture
def listed(store):
    """The supplier list with tax IDs: the sample's supplier under its business number alone, and another."""
    store.import_vendor_master([
        {"vendor_name": NORTHWIND, "erp_id": "410001", "gst": "123456782"},
        {"vendor_name": OTHER, "erp_id": "410090", "gst": OTHER_NUMBER},
        {"vendor_name": "Tamarack Food Bank Society", "erp_id": "410120", "gst": ""},
    ], by_erp_id=True)  # fmt: skip
    return store


def _anyway(client, invoice_id: int, data: dict) -> dict:
    """The form with "Approve anyway" ticked for the errors showing, and a reason."""
    bar = check(client, invoice_id, data)["sections"]["bar"]
    key = re.search(r'name="override" value="([0-9a-f]+)"', bar).group(1)
    return {**data, "override": key, "override_reason": "confirmed with the supplier by phone", "why_done": "1"}


def test_a_number_that_is_one_suppliers_selects_it_when_no_supplier_is_chosen(listed):
    client = client_for(listed)
    invoice_id = add_clean(listed, vendor_name="")  # the number was read, the name was not
    page = client.get(f"/review/{invoice_id}").text
    assert f'name="vendor_name" value="{NORTHWIND}"' in page  # as the screen opens
    answer = check(client, invoice_id, form_of(listed, invoice_id))
    assert answer["header"]["values"]["vendor_name"] == NORTHWIND
    typed = form_of(listed, invoice_id, gst_hst_registration_number="70412 9930 RT 0001")  # typed: the other's
    assert check(client, invoice_id, typed)["header"]["values"]["vendor_name"] == OTHER
    for number in ("999999998RT0001", "CHARITABLE", ""):  # no supplier's, a word, none: nothing is selected
        answer = check(client, invoice_id, form_of(listed, invoice_id, gst_hst_registration_number=number))
        assert "vendor_name" not in answer["header"]["values"], number


def test_a_number_two_suppliers_share_selects_neither(listed):
    listed.import_vendor_master([{"vendor_name": "Northwind Leasing Corp.", "erp_id": "410002", "gst": NUMBER}],
                                by_erp_id=True)  # fmt: skip
    invoice_id = add_clean(listed, vendor_name="")
    answer = check(client_for(listed), invoice_id, form_of(listed, invoice_id))
    assert "vendor_name" not in answer["header"]["values"] and "vendor_name" not in answer["header"]["help"]


def test_a_number_that_is_another_suppliers_offers_that_supplier_with_one_click(listed):
    client = client_for(listed)
    invoice_id = add_clean(listed)
    assert "vendor_name" not in check(client, invoice_id, form_of(listed, invoice_id))["header"]["help"]  # its own
    answer = check(client, invoice_id, form_of(listed, invoice_id, vendor_name=OTHER))
    offer = answer["header"]["help"]["vendor_name"]
    assert offer["actions"] == [{"label": f"Use {NORTHWIND}", "value": NORTHWIND}]
    assert NUMBER in offer["text"] and "vendor_name" not in answer["header"]["values"]  # offered, never put in
    assert "gst_hst_registration_number" in answer["header"]["flags"]  # and the difference is flagged


def test_the_supplier_its_number_names_is_offered_under_the_vendor_box_as_the_screen_opens(listed):
    """B-2791: the one-click offer of the supplier a GST/HST number names (D-219) was worked out but never shown: the
    vendor box had no place for a note with a one-click fix, so the screen drew none, and the check's answer filled
    none (its script fills a field's own)."""
    invoice_id = add_clean(listed, vendor_name=OTHER)  # the invoice prints Northwind's number
    page = client_for(listed).get(f"/review/{invoice_id}").text
    vendor = page.split('data-field="vendor_name"', 1)[1].split("</details>", 1)[0]
    note = vendor.split("data-help", 1)[1].split("</span></span>", 1)[0]
    assert f'data-help-use="{NORTHWIND}">Use {NORTHWIND}</button>' in vendor and NUMBER in html.unescape(note)


def test_picking_a_supplier_fills_an_empty_number_and_never_one_read_or_typed(listed):
    client = client_for(listed)
    blank = add_clean(listed, vendor_name=OTHER, gst_hst_registration_number="")
    answer = check(client, blank, form_of(listed, blank))
    assert answer["header"]["values"]["gst_hst_registration_number"] == OTHER_NUMBER
    assert answer["header"]["from_vendor"]["fields"] == {"gst_hst_registration_number": OTHER_NUMBER}
    # still what was filled: it follows the supplier picked next (and says nothing of who sent the invoice)
    filled = {**form_of(listed, blank, vendor_name=NORTHWIND, gst_hst_registration_number=OTHER_NUMBER),
              "from_vendor": json.dumps(answer["header"]["from_vendor"])}  # fmt: skip
    answer = check(client, blank, filled)
    assert answer["header"]["values"]["gst_hst_registration_number"] == "123456782"
    assert "vendor_name" not in answer["header"]["help"]
    # a supplier whose tax ID is a word has no number to fill
    word = check(client, blank, form_of(listed, blank, vendor_name="Tamarack Food Bank Society"))
    assert "gst_hst_registration_number" not in word["header"]["values"]
    read = add_clean(listed, vendor_name=OTHER)  # the invoice prints Northwind's number
    answer = check(client, read, form_of(listed, read))
    assert "gst_hst_registration_number" not in answer["header"]["values"]
    assert "differs from the vendor list" in answer["sections"]["checks"]


def test_alone_on_a_laptop_the_mismatch_is_approved_with_a_reason_and_said_on_the_keying_sheet(listed):
    client = client_for(listed)
    invoice_id = add_clean(listed, vendor_name=OTHER)
    data = form_of(listed, invoice_id)
    refused = client.post(f"/review/{invoice_id}/approve", data={**data, "why_done": "1"}, headers=PAGE)
    assert refused.status_code == 400 and "Approve anyway" in refused.json()["error"]
    anyway = _anyway(client, invoice_id, data)
    assert "a second approver is needed" not in check(client, invoice_id, anyway)["sections"]["bar"]
    assert client.post(f"/review/{invoice_id}/approve", data=anyway, headers=PAGE).json()["ok"]
    inv = listed.get_invoice(invoice_id)
    assert inv["status"] == APPROVED
    detail = listed.events(invoice_id, ["approved"])[0]["detail"]
    assert detail["tax_id_differs"] == OTHER_NUMBER and "needs_second" not in detail
    over = [i for i in detail["open_issues"] if i["code"] == "VENDOR_TAX_NUMBER_CHANGED"]
    assert over[0]["override_reason"] == "confirmed with the supplier by phone"
    activity = client.get("/activity").text
    assert "Tax ID differs from the supplier list" in activity and "confirm before paying" in activity
    assert exports.tax_id_warnings(listed, [inv]) == {invoice_id: [f"{TAX_ID_NOTE}."]}
    same = add_clean(listed)  # the supplier's own number: nothing to say
    listed.approve_invoice(same, listed.get_invoice(same)["ai_output"], "AP")
    assert exports.tax_id_warnings(listed, [listed.get_invoice(same)]) == {}


def test_where_people_sign_in_the_mismatch_waits_for_someone_else_whatever_the_approval_limit(listed):
    assert listed.approval_limit() == 0  # no second approval is asked for by amount
    invoice_id = add_clean(listed, vendor_name=OTHER)
    account(listed, "ann", "clerk", "Ann Lee")
    account(listed, "bob", "clerk", "Bob Wong")
    account(listed, "cy", "approver", "Cy Tran")
    ann, bob, cy = server_client(listed), server_client(listed), server_client(listed)
    for client, name in ((ann, "ann"), (bob, "bob"), (cy, "cy")):
        log_in(client, name)
    anyway = _anyway(ann, invoice_id, form_of(listed, invoice_id))
    bar = check(ann, invoice_id, anyway)["sections"]["bar"]
    assert "The tax ID differs from the supplier list" in bar and "a second approver is needed" in bar
    assert ann.post(f"/review/{invoice_id}/approve", data=anyway, headers=PAGE).json()["ok"]
    assert listed.get_invoice(invoice_id)["status"] == PENDING
    first = listed.events(invoice_id, ["approved"])[0]["detail"]
    assert first["second_reason"] == TAX_ID_DIFFERS and first["needs_second"] is True
    assert invoice_id not in [i["id"] for i in listed.unexported_approved()]  # not ready for a keying sheet or a file
    shown = {"approval": listed.latest_approval_id(invoice_id)}
    assert bob.post(f"/review/{invoice_id}/final-approve", data=shown, headers=PAGE).status_code == 403  # a Clerk
    assert listed.get_invoice(invoice_id)["status"] == PENDING
    assert cy.post(f"/review/{invoice_id}/final-approve", data=shown, headers=PAGE).status_code == 200
    inv = listed.get_invoice(invoice_id)
    assert inv["status"] == APPROVED and inv["second_reviewer"] == "Cy Tran"
    assert [i["id"] for i in listed.unexported_approved()] == [invoice_id]
    assert exports.tax_id_warnings(listed, [inv]) == {}  # confirmed by a second person
    final = listed.events(invoice_id, ["final_approved"])[0]["detail"]
    assert final["second_reason"] == TAX_ID_DIFFERS


# --- Another GST/HST account of the same business (D-219, amended): a warning that holds nothing -------------------


def test_another_account_of_the_same_business_is_approved_as_it_is_and_the_keying_sheet_says_nothing(listed):
    client = client_for(listed)
    invoice_id = add_clean(listed, vendor_name=OTHER, **{GST: SISTER})
    data = form_of(listed, invoice_id)
    answer = check(client, invoice_id, data)
    checks = html.unescape(answer["sections"]["checks"])
    assert "another of its GST/HST accounts" in checks and OTHER_NUMBER in checks and SISTER in checks
    assert (
        "To fix before approving" not in checks and GST not in answer["header"]["flag_errors"]
    )  # no error, nothing in red
    assert 'name="override"' not in answer["sections"]["bar"]  # no "Approve anyway", so no reason to give
    assert client.post(f"/review/{invoice_id}/approve", data={**data, "why_done": "1"}, headers=PAGE).json()["ok"]
    inv = listed.get_invoice(invoice_id)
    assert inv["status"] == APPROVED
    detail = listed.events(invoice_id, ["approved"])[0]["detail"]
    assert "tax_id_differs" not in detail and "needs_second" not in detail
    assert "confirm before paying" not in client.get("/activity").text
    assert exports.tax_id_warnings(listed, [inv]) == {}


def test_where_people_sign_in_another_account_of_the_same_business_waits_for_nobody(listed):
    invoice_id = add_clean(listed, vendor_name=OTHER, **{GST: SISTER})
    account(listed, "ann", "clerk", "Ann Lee")
    ann = server_client(listed)
    log_in(ann, "ann")
    data = {**form_of(listed, invoice_id), "why_done": "1"}
    assert "a second approver is needed" not in check(ann, invoice_id, data)["sections"]["bar"]
    assert ann.post(f"/review/{invoice_id}/approve", data=data, headers=PAGE).json()["ok"]
    assert listed.get_invoice(invoice_id)["status"] == APPROVED  # no second approval
    assert [i["id"] for i in listed.unexported_approved()] == [invoice_id]  # ready for a keying sheet


def test_without_a_chart_the_line_under_the_supplier_box_leaves_the_tax_numbers_to_their_boxes_in_view(listed):
    """Without a chart of accounts the tax number boxes are in view right under the Supplier box: the line under it
    does not name them (D-428: invoice.js ``showVendorMatch``, ``data-tax-numbers``)."""
    page = client_for(listed).get(f"/review/{add_clean(listed)}").text
    assert "data-vendor-match" in page and "data-tax-numbers" not in page


def test_with_a_chart_the_line_under_the_supplier_box_names_the_tax_numbers_folded_under_more_details(
    chart_company_client, chart_company
):
    page = chart_company_client.get(f"/review/{chart_company.invoices['four_lines'][1]}").text
    assert re.search(r"<div[^>]*data-vendor-match[^>]*data-tax-numbers", page)


def test_without_jd_edwards_words_the_review_screens_findings_and_note_say_vendor_as_before(listed):
    """The checks' findings and the note under a filled tax number box keep "vendor" without JD Edwards' words
    (D-252, D-429)."""
    listed.add_vendor_here("Pemberton Lake Hardware")
    invoice_id = add_clean(listed, vendor_name="Pemberton Lake Hardware")
    client = client_for(listed)
    said = json.dumps(check(client, invoice_id), ensure_ascii=False)
    assert "A new vendor, added to the vendor list from the review screen" in said and "new supplier" not in said
    assert "From the vendor list or its approved invoices" in client.get(f"/review/{invoice_id}").text
