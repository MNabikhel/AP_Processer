"""The review screen for a clerk entering a JD Edwards voucher (D-75): JD Edwards readiness before approval, what
"Approve anyway" never covers, the checks at their field, the dates and the currency as typed, the one-click notes
under a field, the voucher block, the focus, the keys and the menus (in a browser)."""

from __future__ import annotations

import json
import re

import pytest

from ap_coder.core import memory
from ap_coder.core.store import APPROVED, PENDING, REVIEW
from ap_coder.erp import jde, jde_settings
from ap_coder.web import invoice_fields, invoice_findings, invoice_form, invoice_reading
from tests.browser import settle
from tests.web import test_web_invoice as screen
from tests.web.test_web_invoice import PAGE, check, clean_invoice, form_of

# The review screen's fixtures, shared with its own tests: the demo invoices, a store, a client, a browser.
demo_db, store, me, browser = screen.demo_db, screen.demo_store, screen.me, screen.browser  # (client: conftest.py)


def _id(store, vendor: str) -> int:
    return next(i["id"] for i in store.list_invoices(REVIEW) if vendor in (i["vendor_name"] or ""))


def _jde_on(store, **settings) -> None:
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    if settings:
        jde_settings.save(store, jde_settings.JdeSettings(**settings))


# --- 1. JD Edwards readiness before approval -----------------------------------------------------------------------


def test_with_jd_edwards_in_use_the_screen_says_what_its_batch_would_hold_back(client, store):
    """B-737: the dry run held back every approved voucher (supplier number V10023 is not an AN8, GL 6010 has no
    BU.Object.Subsidiary) while the review screen said nothing and approved them. Now each is a check, at its field."""
    invoice_id = _id(store, "Prairie")
    before = check(client, invoice_id, form_of(store, invoice_id))
    assert "JD Edwards" not in json.dumps(before["sections"]) and before["header"]["an8"] is None  # not in use

    vendor = store.get_invoice(invoice_id)["ai_output"]["vendor_name"]
    # no business unit for the lines (none from the cost center), and a supplier number that isn't an AN8
    _jde_on(store, bu_from_cost_center=False, an8_overrides={memory.vendor_key(vendor): "V10104"})
    answer = check(client, invoice_id, form_of(store, invoice_id))
    checks = answer["sections"]["checks"]
    assert "JD Edwards: the supplier number V10104 is not an address number" in checks
    assert re.search(r"JD Edwards: GL \d+[^<]* \(lines? [\d, ]+\)[^<]* ha(s|ve) no JDE account", checks)
    assert "is not an address number" in answer["header"]["flags"]["vendor_name"]  # under the vendor
    assert answer["header"]["an8"] == "V10104"
    assert not answer["allow"] and "Approve anyway" not in answer["sections"]["bar"]  # never approved anyway
    assert "Not ready: JD Edwards: the supplier number V10104 is not an address number" in answer["sections"]["bar"]
    # the posting preview names each line's E1 account; the voucher block shows the header in JDE's order
    assert "JDE account" in answer["sections"]["posting"] and "not mapped" in answer["sections"]["posting"]
    block = answer["sections"]["jde"]
    order = [
        block.index(label)
        for label in (
            "Company",
            "Supplier (AN8)",
            "Invoice number",
            "G/L date",
            "Due date",
            "Payment terms",
            "Currency",
            "Gross amount",
            "Tax area",
            "Pay status",
        )
    ]
    assert order == sorted(order) and "/settings/jde" in block
    assert "Not sent: JD Edwards uses the supplier&#39;s own terms" in block

    # The pilot tester sets the AN8 and a default business unit: nothing holds it back, the accounts show.
    _jde_on(store, an8_overrides={memory.vendor_key(vendor): "10104"}, default_bu="CC400", bu_from_cost_center=False)
    answer = check(client, invoice_id, form_of(store, invoice_id))
    assert "JD Edwards" not in answer["sections"]["checks"] and answer["header"]["an8"] == "10104"
    assert "CC400.6010" in answer["sections"]["posting"]


def test_the_posting_preview_shows_the_accounts_of_the_invoices_company_as_its_voucher_keys_them(client, store):
    """B-2936: with several companies, one with its own default business unit (D-301), the review screen's GL posting
    preview showed each line's JD Edwards account with Settings' default business unit (or "not mapped" without
    one), while the voucher keys the company's own."""
    from ap_coder.bench.jde_group import GROUP
    from ap_coder.coding.companies import COMPANIES_SETTING

    invoice_id = _id(store, "Prairie")
    store.set_setting(COMPANIES_SETTING, json.dumps({c[0]: {"name": c[1], "currency": c[2], "country": c[3]}
                                                     for c in GROUP[:2]}))  # fmt: skip
    _jde_on(store, default_bu="CC400", bu_from_cost_center=False, company="00220",
            company_values={"00210": {"default_bu": "21000"}})  # fmt: skip

    def accounts(company: str) -> set[str]:
        answer = check(client, invoice_id, {**form_of(store, invoice_id), "company": company})
        shown = set(re.findall(r"data-ani>([^<]*)<", answer["sections"]["posting"])) - {"posted by JD Edwards"}
        return {account.split(".")[0] for account in shown}

    assert accounts("00210") == {"21000"}
    assert accounts("00220") == {"CC400"}  # a company with none of its own: Settings'


def test_an_invoice_approved_on_the_screen_is_never_held_back_at_export(client, store):
    """What the screen allowed, the JD Edwards batch takes: the screen asks jde.validate's questions."""
    _jde_on(store, default_bu="CC400")
    settings = jde_settings.load(store)
    settings.an8_overrides = {v["vendor_key"]: str(10000 + n) for n, v in enumerate(store.vendor_choices())}
    jde_settings.save(store, settings)
    approved = 0
    for inv in store.list_invoices(REVIEW):
        data = form_of(store, inv["id"])
        answer = check(client, inv["id"], data)
        if not answer["allow"]:
            continue
        assert client.post(f"/review/{inv['id']}/approve", data={**data, "why_done": "1"}, headers=PAGE).json()["ok"]
        approved += 1
    assert approved
    done = [store.get_invoice(i["id"]) for i in store.unexported_approved()]
    assert done and jde.validate(done, jde_settings.load(store), store.vendor_ids()) == {}


def test_bulk_approval_asks_the_same_jd_edwards_questions(store):
    """The queue's bulk approval runs the same checks (finalise_coding): a voucher JD Edwards would refuse is left for
    a person."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import InvoiceCoding

    inv = store.get_invoice(_id(store, "Prairie"))
    _jde_on(store, bu_from_cost_center=False, an8_overrides={memory.vendor_key(inv["vendor_name"]): "V10104"})
    coded = {k: v for k, v in inv["ai_output"].items() if k != "gl_distribution"}
    _, report = finalise_coding(InvoiceCoding.model_validate(coded), store.reference_data(), Settings(), store=store)
    assert {"JDE_BAD_AN8", "JDE_NO_ACCOUNT"} <= {i.code for i in report.issues}


# --- 2. What "Approve anyway" never covers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change, said",
    [
        ({"invoice_number": ""}, "No invoice number"),
        ({"invoice_date": "2026-13-45"}, "is not a date"),
        ({"grand_total": "1.00"}, "Subtotal + tax"),
        ({"currency": "XYZ"}, "is not a currency code"),
    ],
)
def test_what_makes_a_voucher_invalid_is_never_approved_anyway(client, store, change, said):
    invoice_id = clean_invoice(client, store)
    data = form_of(store, invoice_id, **change)
    answer = check(client, invoice_id, data)
    assert answer["valid"] and not answer["allow"]  # the checks are all there, Approve closed
    assert 'name="override"' not in answer["sections"]["bar"] and said in answer["sections"]["bar"]
    refused = client.post(f"/review/{invoice_id}/approve", headers=PAGE,
                          data={**data, "override": "x", "override_reason": "trust me", "why_done": "1"})  # fmt: skip
    assert refused.status_code == 400 and refused.json()["error"].startswith("Not ready:")
    assert store.get_invoice(invoice_id)["status"] == REVIEW


def test_the_hard_codes_are_errors_raised_somewhere():
    from ap_coder.ops.help import CHECKS

    assert invoice_findings.HARD_CODES <= set(CHECKS)


def test_a_vendor_on_hold_is_never_approved_anyway(client, store):
    """B-1544: the Help says "Do not approve until the hold is lifted", but "Approve anyway" with a reason went over a
    vendor on hold. The hold is now lifted first (on the Vendors page, or in JD Edwards), or the invoice rejected."""
    from ap_coder.core.memory import vendor_key

    invoice_id = clean_invoice(client, store)
    name = store.get_invoice(invoice_id)["vendor_name"]
    store.save_vendor(vendor_key(name), name, "on_hold", notes="disputed bill", actor="jane")
    data = form_of(store, invoice_id)
    answer = check(client, invoice_id, data)
    assert not answer["allow"] and 'name="override"' not in answer["sections"]["bar"]
    assert "on hold" in answer["sections"]["bar"]
    tried = {**data, "override": "x", "override_reason": "paying anyway", "why_done": "1"}
    refused = client.post(f"/review/{invoice_id}/approve", headers=PAGE, data=tried)
    assert refused.status_code == 400 and refused.json()["error"].startswith("Not ready:")
    assert store.get_invoice(invoice_id)["status"] == REVIEW


def test_changed_bank_details_need_a_reason_kept_with_the_approval(client, store):
    """D-141: new bank details on an invoice (the most common payment fraud) are approved only with "Approve anyway"
    and a reason (how the change was confirmed), which the audit trail keeps with the approval."""
    invoice_id = clean_invoice(client, store)
    inv = store.get_invoice(invoice_id)
    earlier = {**inv["ai_output"], "invoice_number": "EARLIER-1", "invoice_date": "2026-01-15",
               "remit_bank_account": "004-12345-1234567"}  # fmt: skip
    first = store.add_invoice(store.path.parent / "earlier.pdf", earlier, {})
    store.approve_invoice(first, earlier, "jane")
    with store._conn() as conn:  # this invoice prints other bank details (read off the invoice: not on the form)
        other = json.dumps({**inv["ai_output"], "remit_bank_account": "010-00999-99887766"})
        conn.execute("UPDATE invoices SET ai_output = ? WHERE id = ?", (other, invoice_id))
    data = form_of(store, invoice_id)
    answer = check(client, invoice_id, data)
    assert not answer["allow"] and "Approve anyway, despite" in answer["sections"]["bar"]
    refused = client.post(f"/review/{invoice_id}/approve", data={**data, "why_done": "1"}, headers=PAGE)
    assert refused.status_code == 400 and "Approve anyway" in refused.json()["error"]
    key = re.search(r'name="override" value="([0-9a-f]+)"', answer["sections"]["bar"]).group(1)
    why = "Called the vendor on the number in our file: new account confirmed"
    data = {**data, "override": key, "override_reason": why, "why_done": "1"}
    assert client.post(f"/review/{invoice_id}/approve", data=data, headers=PAGE).json()["ok"]
    approved = next(e for e in store.events(invoice_id) if e["action"] == "approved")
    bank = [i for i in approved["detail"]["open_issues"] if i["code"] == "VENDOR_BANK_CHANGED"]
    assert bank == [{"code": "VENDOR_BANK_CHANGED", "severity": "error", "line": None, "override_reason": why}]


def test_a_tax_rate_held_for_keying_by_hand_is_approved_anyway_with_a_reason_and_never_batched(client, store):
    """B-3144: a tax at the rate its tax area had before a rate change (lawful when the supply was paid for before
    it, T-01) is held from the batch to be keyed by hand (D-371), but it could never be approved: the invoice was
    missing from the approved-invoice reports and the learning. As a holdback keyed by hand (B-2945): an error
    approved only anyway with a reason, the reason kept in the activity, never touchless, and the batch still holds
    the voucher."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import InvoiceCoding

    invoice_id = clean_invoice(client, store)
    inv = store.get_invoice(invoice_id)
    _jde_on(store, default_bu="CC400", amount_mode=jde_settings.AMOUNT_TAX,
            an8_overrides={memory.vendor_key(inv["vendor_name"]): "10023"})  # fmt: skip
    read = dict(inv["ai_output"])
    sub = round(sum(li["amount"] for li in read["line_items"]), 2)
    hst = round(sub * 0.15, 2)  # Nova Scotia's 15%, its area's rate until 2025-03-31; 14% from 2025-04-01
    read.update(invoice_date="2025-04-22", due_date="", payment_terms="", supplier_province="NS",
                ship_to_province="NS", subtotal=sub, tax_total=hst, grand_total=round(sub + hst, 2),
                tax_lines=[{"tax_type": "HST", "province": "NS", "rate": 0.15, "taxable_amount": sub,
                            "tax_amount": hst}],
                line_items=[{**li, "taxes_applied": ["HST"], "tax_exempt": []}
                            for li in read["line_items"]])  # fmt: skip
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET ai_output = ? WHERE id = ?", (json.dumps(read), invoice_id))
    data = form_of(store, invoice_id)
    answer = check(client, invoice_id, data)
    bar, checks = answer["sections"]["bar"], answer["sections"]["checks"]
    assert not answer["allow"] and "Approve anyway, despite" in bar, bar
    assert "15% was " in checks and "key this voucher by hand with the Service/Tax date of the supply" in checks
    coded = {k: v for k, v in read.items() if k != "gl_distribution"}
    _, report = finalise_coding(InvoiceCoding.model_validate(coded), store.reference_data(), Settings(), store=store)
    found = {i.code: i.severity for i in report.issues}
    # an error: never touchless, never in a bulk approval (``should_auto_approve``, ``bulk``)
    assert found.get("TAX_RATE_BY_HAND") == "error" and "JDE_TAX_RATE" not in found, found
    refused = client.post(f"/review/{invoice_id}/approve", data={**data, "why_done": "1"}, headers=PAGE)
    assert refused.status_code == 400 and "Approve anyway" in refused.json()["error"]
    key = re.search(r'name="override" value="([0-9a-f]+)"', bar).group(1)
    why = "Deposit paid in March at 15%: keyed by hand with that Service/Tax date"
    approved = client.post(f"/review/{invoice_id}/approve", headers=PAGE,
                           data={**data, "override": key, "override_reason": why, "why_done": "1"})  # fmt: skip
    assert approved.json()["ok"] and store.get_invoice(invoice_id)["status"] == APPROVED
    event = next(e for e in store.events(invoice_id) if e["action"] == "approved")
    over = [i for i in event["detail"]["open_issues"] if i["code"] == "TAX_RATE_BY_HAND"]
    assert over == [{"code": "TAX_RATE_BY_HAND", "severity": "error", "line": None, "override_reason": why}]
    held = jde.validate([store.get_invoice(invoice_id)], jde_settings.load(store), store.vendor_ids())
    assert "key this voucher by hand" in " ".join(held[invoice_id])  # never in a batch


def test_a_voucher_keyed_by_hand_is_greyed_out_in_ready_to_export_as_its_help_says(client, store):
    """B-3213: the help of TAX_RATE_BY_HAND and TAX_AREA_BY_HAND (and HOLDBACK_BY_HAND) said such a voucher is "on the
    keying sheet's Not ready list", but once approved anyway a person sees it on the Exports page: greyed out in Ready
    to export, its reason in the list under it, and left out of the batch. The help now says what the page shows."""
    from ap_coder.erp import jde_keying
    from ap_coder.ops.help import CHECKS

    invoice_id = clean_invoice(client, store)
    inv = store.get_invoice(invoice_id)
    _jde_on(store, default_bu="CC400", amount_mode=jde_settings.AMOUNT_TAX,
            an8_overrides={memory.vendor_key(inv["vendor_name"]): "10023"})  # fmt: skip
    read = dict(inv["ai_output"])
    sub = round(sum(li["amount"] for li in read["line_items"]), 2)
    hst = round(sub * 0.15, 2)  # (Nova Scotia's HST: 15% until 2025-03-31, 14% after)
    read.update(invoice_date="2025-04-09", due_date="", payment_terms="", supplier_province="NS",
                ship_to_province="NS", subtotal=sub, tax_total=hst, grand_total=round(sub + hst, 2),
                tax_lines=[{"tax_type": "HST", "province": "NS", "rate": 0.15, "taxable_amount": sub,
                            "tax_amount": hst}],
                line_items=[{**li, "taxes_applied": ["HST"], "tax_exempt": []}
                            for li in read["line_items"]])  # fmt: skip
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET ai_output = ? WHERE id = ?", (json.dumps(read), invoice_id))
    data = form_of(store, invoice_id)
    key = re.search(r'name="override" value="([0-9a-f]+)"', check(client, invoice_id, data)["sections"]["bar"])
    approved = client.post(f"/review/{invoice_id}/approve", headers=PAGE,
                           data={**data, "override": key.group(1), "override_reason": "Deposit paid in March",
                                 "why_done": "1"})  # fmt: skip
    assert approved.json()["ok"]
    for fmt in (jde_keying.FORMAT, jde_settings.FORMAT):
        page = re.sub(r"\s+", " ", client.get(f"/exports?fmt={fmt}").text)
        row = re.search(rf'<tr class="dim">\s*<td><input[^>]*value="{invoice_id}"[^>]*disabled', page)
        assert row and "cannot go to JD Edwards yet and is left out of the batch" in page, fmt
        assert "key this voucher by hand" in page, fmt
    for code in ("TAX_RATE_BY_HAND", "TAX_AREA_BY_HAND", "HOLDBACK_BY_HAND"):
        said = CHECKS[code].meaning
        assert "greyed out in Ready to export" in said and "left out of the batch" in said, code
        assert "it is on the keying sheet's Not ready list" not in said, code


def _ns_hst_invoice(store, invoice_id: int, on: str) -> dict:
    """The invoice read again as a Nova Scotia supply at its 14% HST, dated ``on``: its review form."""
    read = dict(store.get_invoice(invoice_id)["ai_output"])
    sub = round(sum(li["amount"] for li in read["line_items"]), 2)
    hst = round(sub * 0.14, 2)
    read.update(invoice_date=on, due_date="", payment_terms="", supplier_province="NS", ship_to_province="NS",
                subtotal=sub, tax_total=hst, grand_total=round(sub + hst, 2),
                tax_lines=[{"tax_type": "HST", "province": "NS", "rate": 0.14, "taxable_amount": sub,
                            "tax_amount": hst}],
                line_items=[{**li, "taxes_applied": ["HST"], "tax_exempt": []}
                            for li in read["line_items"]])  # fmt: skip
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET ai_output = ? WHERE id = ?", (json.dumps(read), invoice_id))
    return form_of(store, invoice_id)


def test_an_invoice_approved_as_keyed_by_hand_stays_out_of_jd_edwards_when_the_settings_change(client, store):
    """B-3330: a voucher held to key by hand (here: its tax area has no row in force on the invoice date in JD
    Edwards' tax areas as loaded) was approved anyway with a reason and keyed in JD Edwards by hand; once the tax
    areas were loaded again with that row, the hold was gone and Ready to export and a new keying sheet took it: the
    voucher was entered twice. The approval over a *_BY_HAND finding is remembered: held whatever the settings
    become, saying when and why; reopened and approved again with no such finding, it goes as any other."""
    from ap_coder.erp import jde_keying
    from ap_coder.web.pages import exports
    from tests.erp.test_jde_tax_areas import SUITE_F4008, f4008

    invoice_id = clean_invoice(client, store)
    inv = store.get_invoice(invoice_id)
    _jde_on(store)
    js = jde_settings.JdeSettings(default_bu="CC400", amount_mode=jde_settings.AMOUNT_TAX,
                                  an8_overrides={memory.vendor_key(inv["vendor_name"]): "10023"})  # fmt: skip
    js.tax_map["NS"] = jde_settings.TaxArea("ZNSH", "V")
    jde_settings.save(store, js)
    later = [r for r in SUITE_F4008 if r[0] != "ZNSH"] + [("ZNSH", "2026-08-01", "", [14], 0)]
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(f4008(*later)))
    data = _ns_hst_invoice(store, invoice_id, "2026-07-16")
    answer = check(client, invoice_id, data)
    assert "has no row in force on 2026-07-16" in answer["sections"]["checks"], answer["sections"]["checks"]
    key = re.search(r'name="override" value="([0-9a-f]+)"', answer["sections"]["bar"]).group(1)
    why = "Keyed by hand in JD Edwards as voucher 7731"
    approved = client.post(f"/review/{invoice_id}/approve", headers=PAGE,
                           data={**data, "override": key, "override_reason": why, "why_done": "1"})  # fmt: skip
    assert approved.json()["ok"] and store.get_invoice(invoice_id)["status"] == APPROVED
    when = store.events(invoice_id, ["approved"], limit=1)[0]["created_at"][:10]
    said = f"approved on {when} as keyed by hand in JD Edwards: “{why}”; reopen it to send it from here"
    # the tax areas loaded again, the row in force now there: the voucher's own hold is gone, the approval's is not
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(f4008(*SUITE_F4008)))
    for files in (False, True):
        ready, problems, _blocking = exports.jde_check(store, [invoice_id], files=files)
        assert ready == [] and problems[invoice_id] == [said], problems
    made = client.post("/exports/create", headers=PAGE, data={"fmt": jde_keying.FORMAT, "ids": [str(invoice_id)]})
    assert store.get_invoice(invoice_id)["export_batch"] is None, made.text
    page = re.sub(r"\s+", " ", client.get(f"/exports?fmt={jde_keying.FORMAT}").text)
    assert "as keyed by hand in JD Edwards" in page and "reopen it to send it from here" in page
    # reopened and approved again, nothing to key by hand now: it goes
    store.reopen(invoice_id, "me", "send it from AP Coder", only_approved=True)
    again = client.post(f"/review/{invoice_id}/approve", headers=PAGE, data={**form_of(store, invoice_id),
                                                                              "why_done": "1"})  # fmt: skip
    assert again.json()["ok"], again.text
    assert exports.jde_check(store, [invoice_id], files=False)[0] == [invoice_id]


def test_an_invoice_approved_as_keyed_by_hand_stays_held_once_a_gst_only_area_is_set(store):
    """B-3330: the GST alone on a Quebec area that holds the QST too is keyed by hand (TAX_AREA_BY_HAND);
    a GST-only tax area set after it was approved anyway would send it from here too. Held, as its approval says."""
    from ap_coder.erp import jde_review
    from ap_coder.web.pages import exports
    from tests.erp.test_jde_gl_mode import coded, doc, line, tl
    from tests.erp.test_jde_tax_areas import company, loaded

    invoice_id = store.list_invoices(REVIEW)[0]["id"]
    read = doc([line(1, 1880.0, taxes=["GST"], exempt=["QST"])], [tl("GST", "", 0.05, 1880.0, 94.0)], prov="QC",
               invoice_date="2026-03-05", qst_registration_number="1234567890TQ0001")  # fmt: skip
    final = {**coded(read)["final_output"], "vendor_name": store.get_invoice(invoice_id)["vendor_name"]}
    js = loaded(company(an8_overrides={memory.vendor_key(final["vendor_name"]): "10023"}))
    assert "TAX_AREA_BY_HAND" in {c for _s, c, _m, _l in jde_review.voucher_findings(final, js, "10023")}
    _jde_on(store)
    jde_settings.save(store, js)
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(js.tax_areas))
    issue = {"code": "TAX_AREA_BY_HAND", "severity": "error", "line": None, "override_reason": "Keyed by hand"}
    store.approve_invoice(invoice_id, final, "me", open_issues=[issue])
    assert exports.jde_check(store, [invoice_id], files=False)[0] == []
    js.gst_only_area = "ZGST"
    jde_settings.save(store, js)
    ready, problems, _blocking = exports.jde_check(store, [invoice_id], files=False)
    assert ready == [] and "as keyed by hand in JD Edwards: “Keyed by hand”" in problems[invoice_id][0], problems


@pytest.fixture
def held(store):
    """The server on the demo, Pacific Office Supply on hold, and a Clerk and an Approver logged in (D-142)."""
    from fastapi.testclient import TestClient

    from ap_coder.core.memory import vendor_key
    from ap_coder.core.store.users import APPROVER, CLERK
    from ap_coder.web.app import create_app
    from tests.webclient import enrol, sign_in, web_settings

    store.save_vendor(vendor_key("Pacific Office Supply Ltd"), "Pacific Office Supply Ltd", "on_hold")
    app = create_app(web_settings(), store, start_reader=False, server=True)
    clients = {}
    for role in (CLERK, APPROVER):
        uid = store.add_user(f"the.{role}", "correct horse battery", role=role, display_name=f"The {role.title()}")
        with store._conn() as conn:
            conn.execute("UPDATE users SET must_change = 0 WHERE id = ?", (uid,))
        enrol(store, uid)  # its authenticator app set up (D-146)
        client = TestClient(app, base_url="https://localhost", client=("10.0.0.5", 50000), follow_redirects=False)
        assert sign_in(client, f"the.{role}", "correct horse battery").status_code == 200
        clients[role] = client
    return clients, _id(store, "Pacific")


def vendor_key_of(store, word: str) -> str:
    """The vendor list's key of the vendor whose name has ``word``."""
    return next(v["vendor_key"] for v in store.vendor_summaries() if word in (v["vendor_name"] or ""))


def _anyway(client, invoice_id: int, data: dict) -> object:
    """Approve with "Approve anyway" ticked and a reason, as the screen offers it."""
    bar = check(client, invoice_id, data)["sections"]["bar"]
    key = re.search(r'name="override" value="([0-9a-f]+)"', bar)
    tried = {**data, "override": key.group(1) if key else "", "override_reason": "checked", "why_done": "1"}
    return client.post(f"/review/{invoice_id}/approve", data=tried, headers=PAGE)


def test_a_clerk_cannot_approve_a_held_vendors_invoice_moved_to_another_vendor(held, store):
    """B-1549: moved onto another vendor, a held vendor's invoice had only that vendor's soft error (its GST/HST number
    differs) and a Clerk approved it anyway, around D-141's hold. It needs an Approver now, as lifting the hold does."""
    clients, invoice_id = held
    moved = form_of(store, invoice_id, vendor_name="Chinook Courier & Office Services Ltd.")
    answer = _anyway(clients["clerk"], invoice_id, moved)
    assert answer.status_code == 403 and "only someone who may lift holds can approve it" in answer.json()["error"]
    assert store.get_invoice(invoice_id)["status"] == REVIEW


def test_the_review_screen_asks_the_database_as_often_with_many_vendors_on_hold(held, store, monkeypatch):
    """The held vendors' check (``held_vendor``, D-142) read each vendor on hold's invoices one by one, twice a check:
    689 statements for one invoice at 100,000 invoices. Their numbers are read in one go now."""
    import sqlite3

    from ap_coder.core import store as store_mod

    clients, invoice_id = held
    real = sqlite3.connect
    seen: list[str] = []

    def tracing(*args, **kwargs):
        conn = real(*args, **kwargs)
        conn.set_trace_callback(seen.append)
        return conn

    def statements() -> int:
        monkeypatch.setattr(store_mod.sqlite3, "connect", tracing)
        seen.clear()
        try:
            assert clients["clerk"].get(f"/review/{invoice_id}").status_code == 200
            check(clients["clerk"], invoice_id, form_of(store, invoice_id))
        finally:
            monkeypatch.setattr(store_mod.sqlite3, "connect", real)
        return len(seen)

    statements()  # warm
    few = statements()
    for i in range(30):
        store.save_vendor(f"held supplier {i}", f"Held Supplier {i}", "on_hold")
    statements()
    assert statements() == few


def _read_as(store, name: str, **fields) -> int:
    """A new invoice like Pacific's, read under ``name`` (a name that matches no vendor on hold)."""
    inv = store.get_invoice(_id(store, "Pacific"))
    doc = {**inv["ai_output"], "vendor_name": name, "invoice_number": f"N-{len(fields)}", **fields}
    return store.add_invoice(store.path.parent / f"{name}.pdf", doc, {})


def test_a_near_identical_new_vendor_does_not_get_around_the_hold(held, store):
    """Read under a name a letter off (no name tie), added on the review screen under that name, with the GST/HST
    number cleared on the form: the number read off the invoice is still the held vendor's (B-1549)."""
    clients, _ = held
    key = vendor_key_of(store, "Pacific")
    store.save_vendor(key, store.get_vendor(key)["display_name"], "on_hold", expected_gst="555666775 RT0001")
    invoice_id = _read_as(store, "Pacifik Office Supply Ltd", gst_hst_registration_number="555666775 RT0001",
                          remit_bank_account="")  # fmt: skip
    added = clients["clerk"].post(f"/review/{invoice_id}/vendor", data={"name": "Pacifik Office Supply Ltd"},
                                  headers=PAGE)  # fmt: skip
    assert added.json()["ok"]
    moved = form_of(store, invoice_id, gst_hst_registration_number="")
    answer = _anyway(clients["clerk"], invoice_id, moved)
    assert answer.status_code == 403 and "shows the GST/HST number of Pacific Office Supply" in answer.json()["error"]
    assert store.get_invoice(invoice_id)["status"] == REVIEW


def test_a_held_vendors_bank_account_under_another_name_does_not_get_around_the_hold(held, store):
    """The bank account read is the one the held vendor's approved invoices were paid to; no name or number tie."""
    clients, _ = held
    _paid_like_pacific(store)
    invoice_id = _read_as(store, "Pacifik Office Supply Ltd", gst_hst_registration_number="",
                          remit_bank_account="004-12345-1234567")  # fmt: skip
    answer = _anyway(clients["clerk"], invoice_id, form_of(store, invoice_id))
    assert answer.status_code == 403 and "shows the bank account Pacific Office Supply" in answer.json()["error"]
    assert store.get_invoice(invoice_id)["status"] == REVIEW


def test_the_bank_account_jd_edwards_pays_a_held_vendor_on_ties_it_too(held, store):
    """B-1555: with no invoice approved here, the bank tie had nothing to go on; JD Edwards' own account for the held
    vendor (``erp_bank``, from the supplier sync) counts as well."""
    clients, _ = held
    with store._conn() as conn:
        conn.execute(
            "UPDATE vendors SET erp_bank = ? WHERE vendor_key = ?", ("00012-003 …4567", vendor_key_of(store, "Pacific"))
        )
    invoice_id = _read_as(store, "Pacifik Office Supply Ltd", gst_hst_registration_number="",
                          remit_bank_account="Transit 00012, Institution 003, Account 7654567")  # fmt: skip
    answer = _anyway(clients["clerk"], invoice_id, form_of(store, invoice_id))
    assert answer.status_code == 403 and "shows the bank account Pacific Office Supply" in answer.json()["error"]


def test_a_clerk_cannot_clear_a_held_vendors_numbers_by_adding_it_again_on_the_review_screen(held, store):
    """Add new vendor… under a held vendor's own name (one AP put on hold, not in the vendor master) replaced its
    numbers with the ones typed: the same way around the hold as the Vendors page (B-1554)."""
    clients, invoice_id = held
    store.save_vendor("fraser valley fuels", "Fraser Valley Fuels Ltd", "on_hold", expected_gst="811111118 RT0001")
    added = clients["clerk"].post(f"/review/{invoice_id}/vendor", data={"name": "Fraser Valley Fuels Ltd"},
                                  headers=PAGE)  # fmt: skip
    assert added.status_code == 403 and store.get_vendor("fraser valley fuels")["expected_gst"] == "811111118 RT0001"


def test_a_clerk_cannot_clear_a_held_vendors_gst_number_to_approve_its_invoice(held, store):
    """B-1554, end to end: the held vendor's number cleared on the Vendors page by a Clerk is refused, so its invoice
    under another name still needs an Approver."""
    clients, _ = held
    key = vendor_key_of(store, "Pacific")
    store.save_vendor(key, store.get_vendor(key)["display_name"], "on_hold", expected_gst="555666775 RT0001")
    invoice_id = _read_as(store, "Chinook Courier & Office Services Ltd.",
                          gst_hst_registration_number="555666775 RT0001", remit_bank_account="")  # fmt: skip
    cleared = clients["clerk"].post("/vendors/save", data={"key": key, "status": "on_hold", "expected_gst": ""},
                                    headers=PAGE)  # fmt: skip
    assert cleared.status_code == 403 and store.get_vendor(key)["expected_gst"] == "555666775 RT0001"
    assert _anyway(clients["clerk"], invoice_id, form_of(store, invoice_id)).status_code == 403
    assert store.get_invoice(invoice_id)["status"] == REVIEW


def test_an_approver_may_approve_it_and_the_audit_trail_says_who_moved_it_from_which_vendor(held, store, me):
    clients, invoice_id = held
    approver = store.find_user("the.approver")
    me.update(name="The Approver", login=f"user:{approver['id']}")  # who the server says (the module patches it)
    moved = form_of(store, invoice_id, vendor_name="Chinook Courier & Office Services Ltd.")
    assert "VENDOR_CHANGED_FROM_HELD" in check(clients["approver"], invoice_id, moved)["sections"]["checks"]
    assert _anyway(clients["approver"], invoice_id, moved).json()["ok"]
    approved = store.events(invoice_id, ["approved"])[0]
    assert approved["actor"] == "The Approver" and approved["detail"]["user_id"] == approver["id"]
    assert {"what": "vendor", "before": "Pacific Office Supply Ltd.",
            "after": "Chinook Courier & Office Services Ltd."} in approved["detail"]["changes"]  # fmt: skip
    kept = [i for i in approved["detail"]["open_issues"] if i["code"] == "VENDOR_CHANGED_FROM_HELD"]
    assert kept and kept[0]["override_reason"] == "checked"


def _paid_like_pacific(store) -> int:
    """Pacific Office Supply (on hold) paid on bank account 004-12345-1234567 before; a new invoice read as Chinook
    Courier (in the vendor list, no invoice yet), with Chinook's GST/HST number but Pacific's bank account."""
    inv = store.get_invoice(_id(store, "Pacific"))
    earlier = {**inv["ai_output"], "invoice_number": "EARLIER-1", "remit_bank_account": "004-12345-1234567"}
    store.approve_invoice(store.add_invoice(store.path.parent / "earlier.pdf", earlier, {}), earlier, "jane")
    chinook = {**inv["ai_output"], "vendor_name": "Chinook Courier & Office Services Ltd.", "invoice_number": "CH-1",
               "gst_hst_registration_number": "823145966 RT0001", "remit_bank_account": "004-12345-1234567",
               "confidence_score": 0.99}  # fmt: skip
    return store.add_invoice(store.path.parent / "chinook.pdf", chinook, {"requires_review": False,
                                                                          "adjusted_confidence": 0.97})  # fmt: skip


def test_a_clerks_bulk_approval_leaves_out_an_invoice_paid_to_a_held_vendors_account(held, store):
    """B-1551: bulk approval approved, as coded, an invoice read under another vendor's name that asks to be paid to
    a held vendor's bank account: no screen, so no VENDOR_CHANGED_FROM_HELD. It is left for a person now, with why."""
    clients, _ = held
    invoice_id = _paid_like_pacific(store)
    answer = clients["clerk"].post("/review/bulk-approve", data={"ids": [invoice_id]}, headers=PAGE)
    assert answer.json()["ok"] and store.get_invoice(invoice_id)["status"] == REVIEW
    said = clients["clerk"].get(answer.json()["redirect"]).text
    assert "Pacific Office Supply" in said and "only someone who may lift holds can approve it" in said


def test_a_clerk_is_not_offered_approve_anyway_for_a_held_vendors_invoice_coded_to_another_vendor(held, store):
    clients, invoice_id = held
    moved = form_of(store, invoice_id, vendor_name="Chinook Courier & Office Services Ltd.")
    bar = check(clients["clerk"], invoice_id, moved)["sections"]["bar"]
    assert 'name="override"' not in bar and "Only someone who may lift holds can approve" in bar
    assert 'name="override"' in check(clients["approver"], invoice_id, moved)["sections"]["bar"]


def test_on_a_laptop_moving_a_held_vendors_invoice_is_as_before(client, store):
    from ap_coder.core.memory import vendor_key

    store.save_vendor(vendor_key("Pacific Office Supply Ltd"), "Pacific Office Supply Ltd", "on_hold")
    invoice_id = _id(store, "Pacific")
    moved = form_of(store, invoice_id, vendor_name="Chinook Courier & Office Services Ltd.")
    assert "VENDOR_CHANGED_FROM_HELD" not in check(client, invoice_id, moved)["sections"]["checks"]
    assert _anyway(client, invoice_id, moved).json()["ok"]


# --- 3. Errors next to the field ---------------------------------------------------------------------------------


def test_a_bad_date_is_said_at_its_field_and_keeps_every_other_check(client, store):
    """B-738: 2026-13-45 gave "invoice_date: Value error, …" and every other check disappeared."""
    invoice_id = _id(store, "Prairie")
    answer = check(client, invoice_id, form_of(store, invoice_id, invoice_date="2026-13-45", grand_total="1.00"))
    assert answer["valid"] and "Value error" not in json.dumps(answer)
    assert (
        answer["header"]["flags"]["invoice_date"]
        == "“2026-13-45” is not a date: type it as on the page, e.g. 2026\u201110\u201105"  # B-829: never broken
    )
    assert "Subtotal + tax" in answer["sections"]["checks"]  # the other checks stay
    assert "grand_total" in answer["header"]["flags"]  # the total is marked at its box too


def test_an_ambiguous_date_asks_which_and_a_clear_one_is_put_as_yyyy_mm_dd(client, store):
    invoice_id = _id(store, "Prairie")
    answer = check(client, invoice_id, form_of(store, invoice_id, invoice_date="12/06/2026"))
    choices = answer["header"]["help"]["invoice_date"]["actions"]
    assert {c["value"] for c in choices} == {"2026-06-12", "2026-12-06"} and not answer["allow"]
    assert "12 June 2026 or 6 December 2026" in answer["header"]["flags"]["invoice_date"]
    answer = check(client, invoice_id, form_of(store, invoice_id, invoice_date="Oct 5, 2026"))
    assert (
        answer["header"]["values"]["invoice_date"] == "2026-10-05" and "invoice_date" not in answer["header"]["flags"]
    )


def test_an_unknown_currency_is_flagged_at_the_currency(client, store):
    invoice_id = _id(store, "Prairie")
    answer = check(client, invoice_id, form_of(store, invoice_id, currency="XYZ"))
    assert answer["header"]["flags"]["currency"].startswith("“XYZ” is not a currency code in use")
    assert "currency" not in check(client, invoice_id, form_of(store, invoice_id, currency="EUR"))["header"]["flags"]


def test_a_check_about_one_field_is_shown_under_it(client, store):
    invoice_id = _id(store, "Prairie")
    answer = check(client, invoice_id, form_of(store, invoice_id, invoice_number=""))
    assert answer["header"]["flags"]["invoice_number"] == "No invoice number: type it from the page"
    page = client.get(f"/review/{invoice_id}").text
    assert 'data-field="invoice_number"' in page


def test_a_problem_that_stops_the_coding_is_said_in_plain_words():
    assert invoice_fields.plain_problem("line_items.1.amount: Value error, must be a number") == (
        "Line 2 amount: must be a number"
    )
    assert invoice_fields.plain_problem("due_date: Value error, x") == "Due date: x"


def test_the_readings_badge_is_left_out_beside_an_empty_or_changed_field(client, store):
    """An emptied Invoice # still said ✓ Verified; the currency CAD the page doesn't print said "Check 36%"."""
    invoice_id = _id(store, "Prairie")
    inv = store.get_invoice(invoice_id)
    sure = {"invoice_number": {"text": "Verified"}, "po_number": {"text": "Likely"}, "currency": {"text": "Check"}}
    header = {**invoice_form.Draft.stored(inv["ai_output"]).header, "invoice_number": "", "po_number": "X1"}
    shown = invoice_reading.shown_sure(sure, header, inv["ai_output"], None)
    assert "invoice_number" not in shown and "po_number" not in shown and "currency" in shown


# --- 8. A missing PO, and a value boxed on the page while the field is empty ----------------------------------------


def test_a_missing_po_offers_the_vendors_open_po_in_one_click(client, store):
    invoice_id = _id(store, "Prairie")
    answer = check(client, invoice_id, form_of(store, invoice_id, po_number=""))
    help_ = answer["header"]["help"]["po_number"]
    assert help_["text"].startswith("No PO on the invoice") and help_["actions"][0]["label"] == "Use PO-89904"
    page = client.get(f"/review/{invoice_id}").text
    assert "data-help-use" in page


# --- 11. After approve: Undo, and the end of the list ----------------------------------------------------------------


def test_the_approval_banner_offers_undo(client, store):
    invoice_id = clean_invoice(client, store)
    answer = client.post(f"/review/{invoice_id}/approve", data={**form_of(store, invoice_id), "why_done": "1"},
                         headers=PAGE).json()  # fmt: skip
    page = client.get(answer["redirect"]).text
    assert f'action="/review/{invoice_id}/undo-approve"' in page
    assert store.get_invoice(invoice_id)["status"] in (APPROVED, PENDING)
    undone = client.post(f"/review/{invoice_id}/undo-approve", headers=PAGE).json()
    assert undone["ok"] and store.get_invoice(invoice_id)["status"] == REVIEW
    assert "Approval undone" in client.get(undone["redirect"]).text
    again = client.post(f"/review/{invoice_id}/undo-approve", headers=PAGE)
    assert again.status_code == 400


def test_a_credit_note_says_so_with_its_amounts_signed(client, store):
    invoice_id = _id(store, "Northwind")
    credit = next(i["id"] for i in store.list_invoices(REVIEW) if (i["grand_total"] or 0) < 0)
    answer = check(client, credit, form_of(store, credit))
    assert "Credit note CN-" in answer["sections"]["summary"] and "(" not in answer["sections"]["summary"].split(
        "rvw-head-total")[1].split("</b>")[0]  # fmt: skip
    assert "-" in answer["sections"]["summary"].split("rvw-head-total")[1]
    assert 'data-credit="1"' in answer["sections"]["bar"]
    assert invoice_id


# --- In a browser ------------------------------------------------------------------------------------------------


def _page(browser, store, vendor, width=1366, height=768):
    chromium, base = browser
    page = chromium.new_page(viewport={"width": width, "height": height})
    page.errors = []
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.goto(f"{base}/review/{_id(store, vendor)}")
    page.wait_for_selector(".iv-sheet:not(.loading)")
    settle(page)
    page.wait_for_timeout(300)
    return page


def _focus(page) -> dict:
    return page.evaluate("""() => { const a = document.activeElement; const r = a.getBoundingClientRect();
      const bar = document.querySelector('.inv-actionbar').getBoundingClientRect();
      return {name: a.name || a.getAttribute('aria-label') || a.tagName, bottom: r.bottom, barTop: bar.top}; }""")


def test_in_a_browser_the_first_field_to_check_has_the_focus_above_the_approve_bar(browser, store):
    """B-742: on opening, the focus was on the page itself (31 Tabs to the vendor); then it could sit under the
    approve bar. Tab never leaves it there."""
    page = _page(browser, store, "Prairie")
    page.wait_for_function("document.activeElement && document.activeElement.name")
    first = _focus(page)
    assert first["name"] == "pst_registration_number"  # boxed on the page, the field empty
    assert page.evaluate("scrollY") == 0  # focused without scrolling: the header and the checks stay in view (B-792)
    for _ in range(12):  # Tab on: never under the bar
        page.keyboard.press("Tab")
        at = _focus(page)
        if at["name"] in ("BODY", "MAIN"):
            continue
        assert at["bottom"] <= at["barTop"] + 1, at
    assert page.errors == []


def test_in_a_browser_ctrl_z_never_falls_through_to_the_browsers_undo(browser, store):
    """B-739: after AP Coder's one-step undo, each Ctrl+Z took a character off the last box typed in (and kept it)."""
    page = _page(browser, store, "Prairie")
    terms = page.locator("[form=inv][name=payment_terms]")
    terms.fill("Net 30 EOM")
    page.evaluate("document.activeElement.blur()")
    settle(page)
    for _ in range(3):
        page.keyboard.press("Control+z")
    assert terms.input_value() == "Net 30 EOM"
    assert "Nothing to undo" in page.inner_text("#toasts")
    assert page.errors == []


def test_in_a_browser_a_line_menu_is_short_with_delete_last_and_esc_gives_the_focus_back(browser, store):
    """B-741: the line menu had 11 items, greyed ones among them, Delete first and highlighted, and it covered the
    approve bar; Esc on a field's name sent the focus to the page."""
    page = _page(browser, store, "Prairie")
    row = page.locator("[data-grid=lines] > tr").first
    row.locator("[name=line_number]").click(button="right")
    page.wait_for_selector(".cm[role=menu]")
    items = page.locator(".cm[role=menu]:not(.cm-sub) > .cm-item")
    ids = [items.nth(i).get_attribute("data-cm") for i in range(items.count())]
    assert ids[-1] == "delete" and ids[0] != "delete" and len(ids) <= 8
    assert page.locator(".cm [aria-disabled=true]").count() == 0
    assert page.locator(".cm-item[data-cm=delete] .cm-hint").inner_text() == "Alt+Del"
    menu = page.locator(".cm[role=menu]").bounding_box()
    bar = page.locator(".inv-actionbar").bounding_box()
    assert menu["y"] + menu["height"] <= bar["y"] + 1
    page.keyboard.press("Escape")
    # a field's name: Esc gives the focus to its box
    page.locator(".inv-details [data-field=invoice_number] .lbl").click(button="right")
    page.wait_for_selector(".cm[role=menu]")
    page.keyboard.press("Escape")
    assert page.evaluate("document.activeElement.name") == "invoice_number"
    assert page.errors == []


def test_in_a_browser_the_lines_are_one_row_each_on_a_wide_screen_and_cards_on_a_laptop(browser, store):
    rows = {}
    for width, height in ((1920, 1080), (1366, 768)):
        page = _page(browser, store, "Prairie", width, height)
        row = page.locator("[data-grid=lines] > tr").first
        desc = row.locator("[name=line_description]").bounding_box()
        gl = row.locator(".c-gl").bounding_box()
        rows[width] = abs(desc["y"] - gl["y"]) < 8  # on one row
        number = row.locator("[name=line_number]")
        number.fill("123")
        assert page.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1", number.element_handle())  # 3 digits fit
        assert page.errors == []
        page.close()
    assert rows == {1920: True, 1366: False}


def test_in_a_browser_one_click_puts_the_open_po_in_and_an_edit_drops_the_badge(browser, store):
    page = _page(browser, store, "Prairie")
    po = page.locator("[form=inv][name=po_number]")
    po.fill("")
    page.wait_for_selector("[data-field=po_number] [data-help]:not([hidden]) [data-help-use]")
    page.locator("[data-field=po_number] [data-help-use]").first.click()
    assert po.input_value() == "PO-89904" and page.evaluate("document.activeElement.name") == "po_number"
    number = page.locator("[data-field=invoice_number]")
    assert number.locator(".inv-sure").is_visible()
    number.locator("input").fill("")
    assert not number.locator(".inv-sure").is_visible()
    page.wait_for_selector("[data-field=invoice_number] [data-flag]:not([hidden])")
    assert "No invoice number" in number.locator("[data-flag]").inner_text()
    assert page.errors == []


def test_in_a_browser_esc_in_the_vendor_list_puts_the_vendor_back(browser, store):
    page = _page(browser, store, "Prairie")
    vendor = page.locator("#vendor-name")
    was = vendor.input_value()
    vendor.click()
    vendor.press("Control+a")
    vendor.type("Pac")
    vendor.press("Escape")
    assert vendor.input_value() == was
    assert page.errors == []


def test_in_a_browser_the_not_ready_message_names_the_reason(browser, store):
    page = _page(browser, store, "Prairie")
    page.locator("[form=inv][name=invoice_number]").fill("")
    page.wait_for_selector("[data-live=bar] .inv-hard")
    page.keyboard.press("Control+Enter")
    page.wait_for_selector("#toasts .flash")
    assert "Not ready to approve: No invoice number" in page.inner_text("#toasts")
    assert page.errors == []


def test_in_a_browser_a_vendor_name_ending_in_s_takes_no_second_s(browser, store):
    """B-740: "The GST/HST number printed is Red River Office Interiors's"."""
    page = _page(browser, store, "Prairie")
    said = page.evaluate("""() => import(document.querySelector('script[src*="invoice.js"]').src)
      .then((m) => [m.possessive('Red River Office Interiors'), m.possessive('Pacific Office Supply Ltd.')])""")
    assert said == ["Red River Office Interiors’", "Pacific Office Supply Ltd.’s"]


def test_in_a_browser_the_tax_checks_difference_column_shows_at_1366(browser, store):
    """B-744: beside the page on a 1366 laptop, the Tax check's Difference column was cut off."""
    page = _page(browser, store, "Red River")
    fits = page.evaluate("""() => { const t = document.querySelector('[data-tax-check]');
      return t.getBoundingClientRect().right <= t.closest('.card').getBoundingClientRect().right + 1; }""")
    assert fits and page.errors == []


# --- A PO-matched voucher (D-264) ----------------------------------------------------------------------------------


def test_a_po_matched_invoice_shows_each_lines_po_line_and_what_jd_edwards_gets(chart_company, chart_company_client):
    """D-264: on a JD Edwards order the PO match names each line's PO line by JD Edwards' own number (12.000) with the
    quantity it matches, the freight too; with PO-matched vouchers on, the JD Edwards voucher block shows the voucher
    match rows the keying sheet will have. A line on no PO line: not ready, said where the voucher is."""
    from tests.coding.test_po import _jde_pos
    from tests.erp.test_jde_keying import po_invoice

    store = chart_company.store
    _jde_pos(store)
    final = po_invoice()["final_output"]
    invoice_id = store.add_invoice(chart_company.folder / "118204.pdf", final, {"requires_review": True})
    page = chart_company_client.get(f"/review/{invoice_id}").text
    match = page[page.index("data-po-match") :]
    assert "PO 12.000 · LUNCH COOLER BAG NON-WOVEN 2C · <span data-po-matched>100 EA matched</span>" in match
    assert "PO 14.000 · DELIVERY CHARGE · <span data-po-matched>1 EA matched</span>" in match
    assert "data-jde-match" not in page  # PO-matched vouchers off: the voucher keeps its G/L lines

    settings = jde_settings.load(store)
    settings.po_matched = True
    jde_settings.save(store, settings)
    page = chart_company_client.get(f"/review/{invoice_id}").text
    block = page[page.index("data-jde-match") :]
    block = block[: block.index("</table>")]
    assert "Voucher match: order 40917 OP 00210" in block
    cells = [re.sub(r"<[^>]+>", "|", row).strip("|").split("||")[:4] for row in re.findall(r"<tr title.*?</tr>", block)]
    assert cells == [["12.000", "100 EA", "599.00", "0312005561.6420.2210"],
                     ["13.000", "1 EA", "57.50", "0312005561.6420.2210"],
                     ["14.000", "1 EA", "32.00", "0312005561.6420.2210"]]  # fmt: skip

    odd = po_invoice(9)["final_output"]
    odd["line_items"][1].update(description="Artwork proof", unit_price=45.0)
    odd_id = store.add_invoice(chart_company.folder / "118205.pdf", odd, {"requires_review": True})
    page = chart_company_client.get(f"/review/{odd_id}").text
    assert "Not ready to key" in page
    held = page[page.index("data-jde-held") :]
    assert "Line 2 “Artwork proof” matches no line of PO 40917 (none is guessed)" in held[: held.index("</ul>")]


def test_a_subcontracts_progress_billing_shows_each_rows_retained_amount_and_what_is_paid_now(
    chart_company, chart_company_client
):
    """D-273: a progress billing on a subcontract (report 6's lines, 10% retainage): with subcontract billings on, the
    JD Edwards voucher block shows each row's Retained Amount beside its amount matched, the holdback retained and
    the amount due now; with them off (the default), it is not ready, said where the voucher is."""
    from ap_coder.bench import jde_exports, jde_po_vouchers
    from tests.bench.test_jde_po_vouchers import load_pos

    store = chart_company.store
    case = jde_po_vouchers.progress_cases(chart_company.truth)[0]
    load_pos(store, {jde_po_vouchers.SUBCONTRACT_FILE: jde_exports.po_lines_report_xlsx(case.po_lines)})
    jde_settings.save(store, jde_po_vouchers.pilot_settings(jde_settings.load(store)))
    final = {**case.coding(), "progress_billing": case.progress()}  # (as read when it came in: kept in its meta too)
    invoice_id = store.add_invoice(chart_company.folder / "WBS-P-0101.pdf", final, {"requires_review": True},
                                   meta={"extraction": {"progress": case.progress()}})  # fmt: skip
    page = chart_company_client.get(f"/review/{invoice_id}").text
    assert "Not ready to key" in page and "data-jde-retained" not in page
    held = page[page.index("data-jde-held") :]
    assert "subcontract progress billings are off" in held[: held.index("</ul>")]

    jde_settings.save(store, jde_po_vouchers.subcontract_settings(jde_settings.load(store)))
    page = chart_company_client.get(f"/review/{invoice_id}").text
    block = page[page.index("data-jde-match") :]
    table = block[: block.index("</table>")]
    assert "Voucher match: order 41201 OS 00210" in table and '<th class="r">Retained</th>' in table
    cells = [re.sub(r"<[^>]+>", "|", row).strip("|").split("||")[:5] for row in re.findall(r"<tr title.*?</tr>", table)]
    assert cells == [["1.000", "— ", "45,000.00", "4,500.00", "0021061022.7330.3207"]]
    assert "Retained (held back): 4,500.00 · amount due now: 42,750.00" in block
    assert "Retainage: each row retains 10% of its amount matched (4,500.00 in all)" in block
    # Approved on the screen, the billing's amounts as printed stay beside the coding, for the keying sheet
    data = form_of(store, invoice_id)
    answer = check(chart_company_client, invoice_id, data)
    assert answer["allow"], answer
    assert chart_company_client.post(f"/review/{invoice_id}/approve", data={**data, "why_done": "1"},
                                     headers=PAGE).json()["ok"]  # fmt: skip
    assert store.get_invoice(invoice_id)["final_output"]["progress_billing"] == case.progress()


@pytest.mark.slow
@pytest.mark.parametrize("width", [1366, 683])
def test_in_a_browser_a_subcontract_vouchers_retained_amounts_are_in_sight_beside_the_page(
    chromium, chart_company, width
):
    """D-273: the voucher block's match table, with its Retained column, stays within its card at a laptop's width
    and at half of it, and the screen opens without a script error."""
    from ap_coder.bench import jde_exports, jde_po_vouchers
    from ap_coder.web.app import create_app
    from tests.bench.test_jde_po_vouchers import load_pos
    from tests.browser import browser_on
    from tests.webclient import web_settings

    store = chart_company.store
    case = jde_po_vouchers.progress_cases(chart_company.truth)[2]  # (two lines, a holdback other than the 10%)
    load_pos(store, {jde_po_vouchers.SUBCONTRACT_FILE: jde_exports.po_lines_report_xlsx(case.po_lines)})
    jde_settings.save(store, jde_po_vouchers.subcontract_settings(jde_settings.load(store)))
    invoice_id = store.add_invoice(
        chart_company.folder / "WBS-P-0103.pdf",
        {**case.coding()},
        {"requires_review": True},
        meta={"extraction": {"progress": case.progress()}},
    )
    with browser_on(chromium, create_app(web_settings(), store, start_reader=False)) as (browser, base):
        page = browser.new_page(viewport={"width": width, "height": 768})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{base}/review/{invoice_id}")
        page.wait_for_selector("[data-jde-retained]", state="attached")
        settle(page)
        assert "retained 2,500.00 (held back), 50,000.00 paid now" in page.inner_text(".inv-keyed-line")
        page.click("[data-more-details] > summary")  # (the voucher block is under More details)
        fits = page.evaluate("""() => { const t = document.querySelector('.inv-jde-match');
          const card = t.closest('.inv-jde').getBoundingClientRect(); const wrap = t.closest('.table-wrap');
          return {inside: wrap.getBoundingClientRect().right <= card.right + 1,
                  columns: [...t.querySelectorAll('thead th')].map((th) => th.textContent)}; }""")
        assert fits["inside"] and fits["columns"] == ["Line", "Quantity matched", "Amount matched", "Retained",
                                                      "Account", "Tax"]  # fmt: skip
        assert "Retained (held back): 2,500.00" in page.inner_text("[data-jde-retained]")
        assert errors == []


def test_the_voucher_match_of_charges_all_off_the_po_is_captioned_with_its_po(tmp_path):
    """B-2674: the review screen's voucher block captions a PO-matched voucher's rows with the order of its first row
    on the PO; a voucher whose every row is "Not on the PO" (an invoice of freight and a fuel surcharge alone, each
    keyed on the account chosen for charges, D-265) had a caption of nothing: "Voucher match: order". It names the PO
    and says none of its rows is on it."""
    from ap_coder.coding import po
    from ap_coder.erp import jde_review
    from ap_coder.web.core import templates
    from tests.erp.test_jde_keying import _coding_of, po_invoice, po_store

    store = po_store(tmp_path)
    inv = po_invoice()
    final = inv["final_output"]
    final["line_items"] = [{**final["line_items"][2], "line_number": 1, "description": "Fuel surcharge",
                            "unit_price": 6.84, "amount": 6.84}]  # fmt: skip
    final.update(subtotal=6.84, tax_lines=[{"tax_type": "GST", "province": "", "rate": 0.05, "taxable_amount": 6.84,
                                            "tax_amount": 0.34}], tax_total=0.34, grand_total=7.18)  # fmt: skip
    js = jde_settings.JdeSettings(po_matched=True, po_charges=jde_settings.CHARGES_GL,
                                  po_charge_account="0021061010.7410.4107")  # fmt: skip
    matched = po.voucher_match(po.match_invoice(_coding_of(inv), store, 8), "40917", js.charge_account)
    view = jde_review.voucher_view(final, js, "4471001", match=matched)
    assert [m["on_po"] for m in view["match"]] == [False]
    block = str(templates.env.get_template("_invoice_live.html").module.jde({"jde": view}, 8))
    caption = re.search(r"<caption[^>]*>(.*?)</caption>", block, re.S).group(1)
    assert caption == "Voucher match: PO 40917, no row on its lines (each a G/L line of its own)"
