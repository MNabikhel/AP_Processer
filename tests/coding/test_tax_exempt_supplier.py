"""A supplier JD Edwards' supplier master puts on an exempt tax explanation code (E, or a company's own beginning with
E: J-06, J-07), and an invoice of it that charges no tax: a switch on GL accounts & tax, off by default (whether such a
code may be trusted so is each company's practice: D-407). Made-up suppliers 10023 and 20001, amounts of our own."""

from __future__ import annotations

from ap_coder.core.store import Store, load_sample_setup
from ap_coder.core.tax_setup import SUPPLIER_EXEMPT_SETTING, exempt_code

SUPPLIER, OTHER = "10023", "20001"
NAME, OTHER_NAME = "Larchwood Training Institute", "Northgate Fabrication Ltd."


def _supplier_codes(store: Store, codes: dict[str, str]) -> None:
    """The vendor information list, each made-up supplier with its tax explanation code."""
    rows = [{"vendor_name": f"Supplier {number}", "erp_id": number} for number in codes]
    store.import_vendor_info(rows, [{"erp_id": number, "tax_code": code} for number, code in codes.items()])


def test_the_switch_is_off_by_default_and_reaches_the_tax_setup(tmp_path):
    """No setting saved (any database, an older one too): off. Saved "1": on, carried by the tax setup, and the
    reference data's stamp changes with it, so the queue's checks are worked out again."""
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    assert store.reference_data().tax.supplier_exempt is False
    before = store.reference_stamp()
    store.set_setting(SUPPLIER_EXEMPT_SETTING, "1")
    assert store.reference_data().tax.supplier_exempt is True
    assert store.reference_stamp() != before
    store.set_setting(SUPPLIER_EXEMPT_SETTING, "")
    assert store.reference_data().tax.supplier_exempt is False


def test_a_code_beginning_with_e_is_an_exempt_code():
    """JD Edwards' E, and a company's own code beginning with E (J-06), whatever the case and spaces; no other."""
    assert all(exempt_code(code) for code in ("E", "e", " E ", "EX", "E7"))
    assert not any(exempt_code(code) for code in ("", "V", "VE", "B", "C", None))


def test_the_suppliers_on_an_exempt_code_are_counted_in_one_query(tmp_path):
    """How many of the suppliers with vendor information are on a code beginning with E, beside how many there are."""
    store = Store(tmp_path / "t.db")
    assert store.exempt_code_suppliers() == (0, 0)
    _supplier_codes(store, {SUPPLIER: "E", OTHER: "V", "10031": "ex", "10032": "", "10033": "B"})
    assert store.exempt_code_suppliers() == (2, 5)


def test_the_switch_is_on_the_tax_tab_and_saved_by_the_election_route_alone(store, client):
    """GL accounts & tax shows the switch in plain words with how many suppliers are on such a code; it is posted to
    the election lists' route (no new route, the same permission) and saved alone, the lists left as they were; the
    lists saved alone leave the switch as it was."""
    from tests.webclient import PAGE

    load_sample_setup(store)
    _supplier_codes(store, {SUPPLIER: "E", OTHER: "V"})
    store.set_setting("intercompany_elected", OTHER)
    page = client.get("/accounts?tab=tax").text
    assert "A supplier on an exempt tax explanation code in JD Edwards charges no tax" in page
    assert "1 of the 2 suppliers loaded from JD Edwards" in page
    assert 'name="supplier_exempt_code" value="1">' in page
    saved = client.post("/accounts/intercompany", data={"exempt_shown": "1", "supplier_exempt_code": "1"}, headers=PAGE)
    assert saved.status_code == 200 and saved.json()["ok"], saved.text
    assert store.get_setting(SUPPLIER_EXEMPT_SETTING) == "1" and store.get_setting("intercompany_elected") == OTHER
    assert 'name="supplier_exempt_code" value="1" checked' in client.get("/accounts?tab=tax").text
    client.post("/accounts/intercompany", data={"elected": f"{OTHER}\n4410"}, headers=PAGE)
    assert store.get_setting(SUPPLIER_EXEMPT_SETTING) == "1"
    assert store.get_setting("intercompany_elected") == f"{OTHER}\n4410"
    client.post("/accounts/intercompany", data={"exempt_shown": "1"}, headers=PAGE)  # (unticked)
    assert store.get_setting(SUPPLIER_EXEMPT_SETTING) == ""
    assert store.get_setting("intercompany_elected") == f"{OTHER}\n4410"


def test_the_election_lists_emptied_and_saved_are_cleared_the_switch_left_as_it_was(store, client):
    """The election card's own form with its boxes emptied (a browser sends them empty, which the form reader takes as
    not sent): each list emptied is cleared, as before the switch shared the route (B-3669); the switch is not that
    form's, and stays as it was."""
    from tests.webclient import PAGE

    load_sample_setup(store)
    for key, value in (("intercompany_elected", OTHER), ("intercompany_elected_qst", SUPPLIER),
                       (SUPPLIER_EXEMPT_SETTING, "1")):  # fmt: skip
        store.set_setting(key, value)
    kept = client.post("/accounts/intercompany", data={"elected": "", "elected_qst": SUPPLIER}, headers=PAGE)
    assert kept.status_code == 200 and kept.json()["ok"], kept.text
    assert (store.get_setting("intercompany_elected"), store.get_setting("intercompany_elected_qst")) == ("", SUPPLIER)
    client.post("/accounts/intercompany", data={"elected": "", "elected_qst": ""}, headers=PAGE)
    assert (store.get_setting("intercompany_elected"), store.get_setting("intercompany_elected_qst")) == ("", "")
    assert store.reference_data().tax.elected_qst == frozenset()
    assert store.get_setting(SUPPLIER_EXEMPT_SETTING) == "1"


# --- An invoice charging no tax from a supplier on an exempt code (D-410) --------------------------------------------


def _untaxed(prov="AB", status="", **kw):
    """Two lines, 735.00 and 418.40, nothing charged (made-up)."""
    from tests.erp.test_jde_gl_mode import doc, line

    lines = [line(1, 735.0, "5100", status=status, desc="Fall arrest course, 3 seats"),
             line(2, 418.4, "5100", status=status, desc="Course binders")]  # fmt: skip
    return doc(lines, [], prov=prov, vendor_name=NAME, **{"invoice_number": "LT-2207", **kw})


def _findings(d, reference, code="E", on=True, supplier=SUPPLIER):
    import dataclasses

    from ap_coder.coding.tax import check_taxes
    from ap_coder.core.schema import InvoiceCoding

    setup = dataclasses.replace(reference.tax, supplier_exempt=on)
    found = check_taxes(InvoiceCoding.model_validate(d), setup, None, supplier=supplier, supplier_code=code)
    return {f.code: (f.severity, f.message) for f in found}


def test_no_tax_charged_is_information_for_a_supplier_on_an_exempt_code_with_the_switch_on(reference):
    """Alberta, Ontario, Nova Scotia: a supplier on E (or EX, a code of the company's own) charging nothing is said as
    information with the reason; on V, on none, with no supplier number matched, or with the switch off: the warning
    as today."""
    for prov in ("AB", "ON", "NS"):
        for code in ("E", "EX"):
            severity, message = _findings(_untaxed(prov), reference, code)["NO_TAX_CHARGED"]
            assert severity == "info", (prov, code)
            assert f"tax explanation code {code} in JD Edwards' supplier master" in message
            assert "GL accounts & tax" in message
    today = _findings(_untaxed(), reference, "E", on=False)["NO_TAX_CHARGED"]
    assert today[0] == "warning" and today[1].startswith("no sales tax charged on a supply in Alberta; confirm it is")
    for code, supplier in (("V", SUPPLIER), ("", SUPPLIER), ("", "")):
        assert _findings(_untaxed(), reference, code, supplier=supplier)["NO_TAX_CHARGED"] == today
    # every line marked exempt by a person: the same information
    assert _findings(_untaxed(status="exempt"), reference)["NO_TAX_CHARGED"][0] == "info"


def test_a_province_with_its_own_sales_tax_is_told_as_today_whatever_the_suppliers_code(reference):
    """BC, Saskatchewan, Manitoba, Quebec: the PST, RST or QST not charged is due (self-assessed: T-09, T-10, T-12;
    the QST Act), so nothing changes: the same findings, word for word, switch on or off."""
    for prov in ("BC", "SK", "MB", "QC"):
        assert _findings(_untaxed(prov), reference, "E") == _findings(_untaxed(prov), reference, "E", on=False), prov
        assert _findings(_untaxed(prov), reference, "E")["NO_TAX_CHARGED"][0] == "warning"


def test_a_supplier_abroad_on_an_exempt_code_is_told_as_today(reference):
    """A supplier outside Canada: its GST/HST is paid at the border or self-assessed (B-2875): the warning stays."""
    d = _untaxed(supplier_province="OUTSIDE_CANADA")
    assert _findings(d, reference)["NO_TAX_CHARGED"] == _findings(d, reference, on=False)["NO_TAX_CHARGED"]


def test_no_tax_charged_always_goes_to_a_person(reference):
    """Information or warning, the invoice is never approved in bulk nor touchless for it (the owner's choice)."""
    from ap_coder.capture.supplier import ALWAYS_A_PERSON, touchless_gates
    from ap_coder.coding.bulk import needs_a_person

    assert needs_a_person("info", "NO_TAX_CHARGED") and "NO_TAX_CHARGED" in ALWAYS_A_PERSON
    assert touchless_gates([{"code": "NO_TAX_CHARGED", "severity": "info"}], grand_total="1153.40")


def _company(tmp_path, on=True, code="E"):
    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    store.import_vendor_info([{"vendor_name": NAME, "erp_id": SUPPLIER}], [{"erp_id": SUPPLIER, "tax_code": code}])
    store.set_setting(SUPPLIER_EXEMPT_SETTING, "1" if on else "")
    return store


def test_the_checks_find_the_suppliers_code_by_its_number(tmp_path):
    """The supplier's number (the voucher's) and its code loaded from JD Edwards reach the checks with the switch on;
    a newer supplier list moving it from E to V makes the queue check it again (the vendor master's changes count)."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import InvoiceCoding

    def severity(store):
        coding = InvoiceCoding.model_validate(_untaxed())
        _, report = finalise_coding(coding, store.reference_data(), Settings(), store=store)
        return next(i.severity for i in report.issues if i.code == "NO_TAX_CHARGED")

    store = _company(tmp_path)
    assert severity(store) == "info"
    before = store.checks_stamp()
    store.import_vendor_info([{"vendor_name": NAME, "erp_id": SUPPLIER}], [{"erp_id": SUPPLIER, "tax_code": "V"}])
    assert severity(store) == "warning" and store.checks_stamp() != before
    store.import_vendor_info([{"vendor_name": NAME, "erp_id": SUPPLIER}], [{"erp_id": SUPPLIER, "tax_code": "E"}])
    store.set_setting(SUPPLIER_EXEMPT_SETTING, "")
    assert severity(store) == "warning"


def _read(store, tmp_path, prov="AB"):
    """The invoice read off a PDF, as it comes in."""
    from ap_coder.ai.pipeline import InvoicePipeline
    from tests.pdfs import text_pdf
    from tests.webclient import web_settings

    town = {"AB": "Lethbridge, AB T1J 0P6", "BC": "Kamloops, BC V2C 1A9"}[prov]
    items = [(60, 60, NAME, 14), (60, 78, "88 Made Up Way"), (60, 92, town), (400, 60, "INVOICE", 14),
             (400, 82, "Invoice No: LT-2207"), (400, 96, "Invoice Date: 2026-11-18"), (400, 110, "Terms: Net 30"),
             (60, 130, "Bill To:"), (60, 144, "Maple Ridge Holdings Ltd."), (60, 158, "12 Example Road"),
             (60, 172, town), (60, 210, "Description"), (330, 210, "Qty"), (400, 210, "Unit Price"),
             (500, 210, "Amount")]  # fmt: skip
    for y, (words, amount) in ((228, ("Fall arrest course, 3 seats", "735.00")), (244, ("Course binders", "418.40"))):
        items += [(60, y, words), (330, y, "1"), (400, y, amount), (500, y, amount)]
    items += [(400, 280, "Subtotal"), (500, 280, "1,153.40"), (400, 296, "Total"), (500, 296, "1,153.40")]
    pdf = text_pdf(tmp_path / f"{prov}.pdf", items)
    result = InvoicePipeline(web_settings(), store.reference_data(), store=store).process(pdf)
    assert result.ok, result.error
    return result


def test_lines_read_with_no_tax_from_a_supplier_on_an_exempt_code_are_exempt_where_no_provincial_tax_is_due(tmp_path):
    """Read in Alberta with the switch on: both lines Exempt, NO_TAX_CHARGED information. Switch off, or in British
    Columbia (the PST is self-assessed): "No tax charged" and the warning, as today."""
    from ap_coder.coding.line_tax import tax_code_of

    def read(on, prov="AB"):
        folder = tmp_path / f"{prov}-{on}"
        folder.mkdir()
        result = _read(_company(folder, on), folder, prov)
        codes = [tax_code_of(li) for li in result.output["line_items"]]
        return codes, {i.code: (i.severity, i.message) for i in result.report.issues}

    codes, found = read(True)
    assert codes == ["EXEMPT", "EXEMPT"] and found["NO_TAX_CHARGED"][0] == "info"
    codes, found = read(False)
    assert codes == ["NONE", "NONE"] and found["NO_TAX_CHARGED"][0] == "warning"
    codes, found = read(True, "BC")
    assert codes == ["NONE", "NONE"] and found["NO_TAX_CHARGED"][0] == "warning"
    assert "the PST is still due on its taxable lines: self-assess it" in found["NO_TAX_CHARGED"][1]


def test_a_persons_pick_after_reading_stands_at_every_check(tmp_path):
    """Exempt only when it is read: a line a person sets back to "No tax charged", or to GST, stays so when it is
    checked again (the queue's re-check, saving the review screen)."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.coding.line_tax import apply_tax_code, tax_code_of
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import InvoiceCoding

    store = _company(tmp_path)
    result = _read(store, tmp_path)
    coding = InvoiceCoding.model_validate({k: v for k, v in result.output.items() if k != "gl_distribution"})
    coding.line_items = [apply_tax_code(coding.line_items[0], "NONE"), apply_tax_code(coding.line_items[1], "GST")]
    out, _ = finalise_coding(coding, store.reference_data(), Settings(), store=store,
                             exclude_invoice_id=result.invoice_id)  # fmt: skip
    assert [tax_code_of(li) for li in out["line_items"]] == ["NONE", "GST"]


def _checked_again(store, output, invoice_id=None, **changed):
    """A stored coding checked again as the review screen and the queue check it, ``changed``: what a person set in
    its details meanwhile."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import InvoiceCoding

    coding = InvoiceCoding.model_validate({**{k: v for k, v in output.items() if k != "gl_distribution"}, **changed})
    out, report = finalise_coding(coding, store.reference_data(), Settings(), store=store,
                                  exclude_invoice_id=invoice_id)  # fmt: skip
    return out, {i.code: (i.severity, i.message) for i in report.issues}


def test_the_readings_exempt_mark_is_taken_back_where_a_provincial_tax_turns_out_to_be_due(tmp_path):
    """Read under Alberta with the switch on, the lines are Exempt by the reading's own mark, said in each line's
    reason. The place of supply then set to British Columbia, Saskatchewan, Manitoba or Quebec by a person, or the
    supplier to outside Canada: the lines are back to "No tax charged", told word for word as with the switch off, and
    British Columbia's PST not charged is on the Self-assessment report, 7% of 1,153.40: 80.74 (B-3670). Set to
    Ontario, where none is due, the mark stays."""
    import datetime as dt

    from ap_coder.coding import taxreturn
    from ap_coder.coding.line_tax import EXEMPT_AS_READ, tax_code_of

    def read(on):
        folder = tmp_path / f"switch-{on}"
        folder.mkdir()
        store = _company(folder, on)
        return store, _read(store, folder)

    (store, result), (store_off, result_off) = read(True), read(False)
    assert all(EXEMPT_AS_READ in li["reasoning_justification"] for li in result.output["line_items"])
    assert not any(EXEMPT_AS_READ in li["reasoning_justification"] for li in result_off.output["line_items"])
    moves = [{"ship_to_province": prov} for prov in ("BC", "SK", "MB", "QC")]
    for moved in [*moves, {"supplier_province": "OUTSIDE_CANADA"}]:
        out, found = _checked_again(store, result.output, result.invoice_id, **moved)
        as_off, found_off = _checked_again(store_off, result_off.output, result_off.invoice_id, **moved)
        assert [tax_code_of(li) for li in out["line_items"]] == ["NONE", "NONE"], moved
        assert out["line_items"] == as_off["line_items"], moved  # (the mark's note gone with it)
        assert found["NO_TAX_CHARGED"] == found_off["NO_TAX_CHARGED"] and found["NO_TAX_CHARGED"][0] == "warning"
    out, found = _checked_again(store, result.output, result.invoice_id, ship_to_province="ON")
    assert [tax_code_of(li) for li in out["line_items"]] == ["EXEMPT", "EXEMPT"]
    assert found["NO_TAX_CHARGED"][0] == "info"
    assert all(EXEMPT_AS_READ in li["reasoning_justification"] for li in out["line_items"])
    out, _ = _checked_again(store, result.output, result.invoice_id, ship_to_province="BC")
    store.approve_invoice(result.invoice_id, out, "Pat Tester")
    (owed,) = taxreturn.self_assessment(store, dt.date(2026, 1, 1), dt.date(2026, 12, 31))
    assert (owed.province, owed.tax_type, owed.base, owed.estimate) == ("BC", "PST", 1153.4, 80.74)


def test_exempt_picked_by_a_person_stays_exempt_wherever_the_invoice_is_supplied(tmp_path):
    """The mark is the reading's only until a person picks the line's code: the screen takes its note off the line's
    reason as it does a learned code's (``confirm_line``, invoice.js ``confirmTaxCode``). Line 1's Exempt picked by a
    person stays in British Columbia, to confirm as any exemption there; line 2, left as read, is "No tax charged"."""
    from pathlib import Path

    from ap_coder.coding.line_tax import EXEMPT_AS_READ, confirm_line, tax_code_of

    store = _company(tmp_path)
    result = _read(store, tmp_path)
    lines = [dict(li) for li in result.output["line_items"]]
    lines[0]["reasoning_justification"] = confirm_line(lines[0]["reasoning_justification"], "EXEMPT")
    assert EXEMPT_AS_READ not in lines[0]["reasoning_justification"]
    out, _ = _checked_again(store, {**result.output, "line_items": lines}, result.invoice_id, ship_to_province="BC")
    assert [tax_code_of(li) for li in out["line_items"]] == ["EXEMPT", "NONE"]
    script = (Path(__file__).parents[2] / "ap_coder/web/static/js/invoice.js").read_text(encoding="utf-8")
    assert f'const EXEMPT_AS_READ = "{EXEMPT_AS_READ}";' in script and ".replace(EXEMPT_AS_READ" in script


def test_the_readings_mark_approved_as_read_teaches_the_tax_memory_nothing(tmp_path):
    """Approving lines left Exempt by the reading's own mark is no vote for Exempt (as a learned code kept is none:
    nobody judged the supply): approved so on two days, the supplier's next invoice is marked by the switch again,
    not "learned", and with the switch off again it is read "No tax charged" as before (B-3672). Exempt picked by a
    person (the note off its line) is a person's pick, and teaches as any."""
    from ap_coder.coding.line_tax import EXEMPT_AS_READ, LEARNED_NOTE, confirm_line, tax_code_of

    store = _company(tmp_path)
    gl, cc = (store.list_accounts(table)[0]["code"] for table in ("gl_accounts", "cost_centers"))

    def approved(n, pick=()):
        folder = tmp_path / f"day-{n}"
        folder.mkdir()
        result = _read(store, folder)
        lines = [{**li, "predicted_gl_code": gl, "predicted_cost_center": cc} for li in result.output["line_items"]]
        for at in pick:  # (as the screen does when a person picks the line's code)
            lines[at]["reasoning_justification"] = confirm_line(lines[at]["reasoning_justification"], "EXEMPT")
        store.approve_invoice(result.invoice_id, {**result.output, "line_items": lines}, "Pat Tester")
        with store._conn() as conn:  # (each on a day of its own, under a number of its own)
            conn.execute("UPDATE feedback SET created_at = ? WHERE invoice_id = ?",
                         (f"2026-11-{17 + n}T10:00:00", result.invoice_id))  # fmt: skip
            conn.execute("UPDATE invoices SET invoice_number = ? WHERE id = ?", (f"LT-220{n}", result.invoice_id))
        rows = [f for f in store.feedback_rows() if f["invoice_id"] == result.invoice_id]
        return result, [(f["final_tax_code"], f["tax_source"]) for f in sorted(rows, key=lambda f: f["line_number"])]

    for n in (1, 2):
        result, votes = approved(n)
        assert votes == [("", "kept"), ("", "kept")], n
    result, _ = approved(3)
    reasons = [li["reasoning_justification"] for li in result.output["line_items"]]
    assert all(EXEMPT_AS_READ in reason and LEARNED_NOTE not in reason for reason in reasons)
    store.set_setting(SUPPLIER_EXEMPT_SETTING, "")
    off = Store(tmp_path / "t.db")
    folder = tmp_path / "off"
    folder.mkdir()
    assert [tax_code_of(li) for li in _read(off, folder).output["line_items"]] == ["NONE", "NONE"]
    store.set_setting(SUPPLIER_EXEMPT_SETTING, "1")
    _, votes = approved(4, pick=(0,))
    assert votes == [("EXEMPT", "picked"), ("", "kept")]


def test_the_review_screen_shows_the_mark_taken_back_and_approves_what_it_shows(store, client, tmp_path):
    """On the review screen: the place of supply set to British Columbia, the check's answer gives the lines' boxes
    their codes again ("No tax charged", for the page to show), the draft kept has them, the page drawn again shows
    them with the PST to self-assess, and approving keeps them. A check that takes no mark back answers as before; a
    page opened on an invoice stored under British Columbia since (nothing kept of a screen) shows them too."""
    import re

    from ap_coder.coding.line_tax import EXEMPT_AS_READ, tax_code_of
    from tests.web.test_web_ctxmenu import _set_output
    from tests.web.test_web_invoice import check, form_of
    from tests.webclient import PAGE

    load_sample_setup(store)
    store.import_vendor_info([{"vendor_name": NAME, "erp_id": SUPPLIER}], [{"erp_id": SUPPLIER, "tax_code": "E"}])
    store.set_setting(SUPPLIER_EXEMPT_SETTING, "1")
    invoice_id = _read(store, tmp_path).invoice_id
    page = client.get(f"/review/{invoice_id}").text
    assert page.count('<option value="EXEMPT" selected>') == 2 + 1 and EXEMPT_AS_READ in page  # (+ a new line's)
    assert "line_codes" not in check(client, invoice_id, form_of(store, invoice_id))
    answer = check(client, invoice_id, form_of(store, invoice_id, ship_to_province="BC"))
    assert [row["code"] for row in answer["line_codes"]] == ["NONE", "NONE"]
    assert not any(EXEMPT_AS_READ in row["reason"] for row in answer["line_codes"])
    assert [tax_code_of(row) for row in client.app.state.invoice_drafts[invoice_id]["lines"]] == ["NONE", "NONE"]
    page = client.get(f"/review/{invoice_id}").text
    assert page.count('<option value="NONE" selected>') == 2 + 1 and '<option value="EXEMPT" selected>' not in page
    reasons = re.findall(r'name="line_reason" value="([^"]*)"', page)  # (the lines' own; "as read" still says it)
    assert len(reasons) >= 2 and not any(EXEMPT_AS_READ in reason for reason in reasons)
    assert "the PST is still due on its taxable lines: self-assess it" in page
    # opened on the invoice stored under British Columbia, nothing kept of a screen: the same
    assert client.post(f"/review/{invoice_id}/start-over", headers=PAGE).status_code == 200
    _set_output(store, invoice_id, {**store.get_invoice(invoice_id)["ai_output"], "ship_to_province": "BC"})
    page = client.get(f"/review/{invoice_id}").text
    assert page.count('<option value="NONE" selected>') == 2 + 1 and '<option value="EXEMPT" selected>' not in page
    gl, cc = (store.list_accounts(table)[0]["code"] for table in ("gl_accounts", "cost_centers"))

    def coded(rows):
        return [{**row, "predicted_gl_code": gl, "predicted_cost_center": cc} for row in rows]

    # (a page that had not shown the codes yet: Exempt posted with the reading's note)
    posted = form_of(store, invoice_id, coded)
    assert posted["line_tax_code"] == ["EXEMPT", "EXEMPT"]
    approved = client.post(f"/review/{invoice_id}/approve", data=posted, headers=PAGE)
    assert approved.status_code == 200 and approved.json()["ok"], approved.text
    final = store.get_invoice(invoice_id)["final_output"]
    assert [tax_code_of(li) for li in final["line_items"]] == ["NONE", "NONE"] and final["ship_to_province"] == "BC"


def test_an_exempt_line_claims_what_a_no_tax_charged_line_does_and_bc_is_still_self_assessed(tmp_path):
    """Approved: Alberta's invoice with its lines Exempt and the same with "No tax charged" claim nothing on the sales
    tax return; British Columbia's (left at "No tax charged" as it is read) is on the Self-assessment report, PST 7%
    on 1,153.40: 80.74."""
    import datetime as dt

    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.coding import taxreturn
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import InvoiceCoding

    store = _company(tmp_path)
    for n, (prov, status) in enumerate((("AB", "exempt"), ("AB", ""), ("BC", "")), 1):
        coding = InvoiceCoding.model_validate(_untaxed(prov, status, invoice_number=f"LT-22{n}"))
        out, report = finalise_coding(coding, store.reference_data(), Settings(), store=store)
        invoice_id = store.add_invoice(tmp_path / f"LT-22{n}.pdf", out, report.to_dict())
        store.approve_invoice(invoice_id, out, "Pat Tester")
    start, end = dt.date(2026, 1, 1), dt.date(2026, 12, 31)
    assert taxreturn.build(store, start, end).claims == []
    (owed,) = taxreturn.self_assessment(store, start, end)
    assert (owed.province, owed.tax_type, owed.base, owed.estimate) == ("BC", "PST", 1153.4, 80.74)


def test_exempt_and_no_tax_charged_lines_give_the_same_voucher_in_every_amount_mode():
    """What JD Edwards gets of an invoice supplied where no provincial tax is due (Alberta, each HST province, each
    territory), its lines "No tax charged", Exempt, or Exempt by the reading's own mark (its note is in no file): the
    keying sheet's vouchers and the batch files, byte for byte, with tax amounts, the gross only, and the tax on G/L
    lines."""
    import datetime as dt

    from ap_coder.coding.line_tax import exempt_as_read
    from ap_coder.erp import jde_keying, jde_settings, jde_zfiles
    from tests.erp.test_jde_gl_mode import coded

    on = dt.date(2026, 11, 30)
    for prov in ("AB", "ON", "NS", "NB", "NL", "PE", "NT", "NU", "YT"):
        for mode in (jde_settings.AMOUNT_TAX, jde_settings.AMOUNT_GROSS, jde_settings.AMOUNT_GL):
            js = jde_settings.JdeSettings(amount_mode=mode, default_bu="CORP")
            made = []
            for status in ("exempt", "", "as read"):
                d = _untaxed(prov, status if status == "exempt" else "")
                if status == "as read":
                    d["line_items"] = [exempt_as_read(li) for li in d["line_items"]]
                invoices = [coded(d)]
                ready, held = jde_keying.vouchers(invoices, js, lambda final: SUPPLIER, on=on)
                files = jde_zfiles.export_batch(invoices, js, lambda final: SUPPLIER, batch=1, on=on)
                made.append((repr(ready), repr(held), files))
                assert not held and [v.tax_code for v in ready] == ["E"], (prov, mode)
                assert set(files) >= {"F0411Z1.csv", "F0911Z1.csv"}
            assert made[0] == made[1] == made[2], (prov, mode)


# --- An invoice that charges tax from a supplier on an exempt code (D-411) --------------------------------------------


def test_the_tax_sentence_notes_a_supplier_on_an_exempt_code_whose_invoice_charges_tax():
    """Under the lines' tax sentence: a supplier on E (or EX) whose invoice charges tax is said so, the tax it charges
    being what is coded; on V or none, nothing more is said."""
    from ap_coder.web.account_lines import exempt_note

    assert exempt_note("E", ["GST"]) == (
        "This supplier is on tax explanation code E in JD Edwards' supplier master (no tax), but this invoice charges "
        "tax: it is coded with the tax it charges, and JD Edwards will offer code E when the voucher is entered."
    )
    assert "code EX in" in exempt_note(" ex ", ["GST", "PST"])
    assert exempt_note("V", ["GST"]) == exempt_note("", ["GST"]) == exempt_note("E", []) == ""


def test_the_review_screen_says_it_switch_on_or_off(chart_company, chart_company_client):
    """The made-up company's invoice charging GST, its supplier put on E in the supplier list loaded: the note is on
    the review screen whether the switch is on or off (it is true either way and holds nothing); before, none."""
    from ap_coder.coding.line_tax import charged_types
    from ap_coder.erp import jde_accounts, jde_settings

    store = chart_company.store
    read = {iid: store.get_invoice(iid)["ai_output"] for _, iid in chart_company.invoices.values()}
    invoice_id = next(iid for iid, output in read.items() if charged_types(output["tax_lines"]))
    output = store.get_invoice(invoice_id)["ai_output"]
    number = jde_accounts.resolve_an8(output, store.vendor_ids(), jde_settings.load(store))
    words = "in JD Edwards&#39; supplier master (no tax), but this invoice charges tax"
    assert number and words not in chart_company_client.get(f"/review/{invoice_id}").text
    store.import_vendor_info([{"vendor_name": output["vendor_name"], "erp_id": number}],
                             [{"erp_id": number, "tax_code": "E"}])  # fmt: skip
    assert words in chart_company_client.get(f"/review/{invoice_id}").text
    store.set_setting(SUPPLIER_EXEMPT_SETTING, "1")
    assert words in chart_company_client.get(f"/review/{invoice_id}").text


def test_the_review_screen_says_nothing_of_the_suppliers_code_when_the_voucher_is_keyed_on_it(
    chart_company, chart_company_client
):
    """With the tax keyed on G/L lines the voucher itself goes on the exempt code (D-93): JD Edwards offers what is
    keyed, so the keying sheet says nothing of the supplier's code, and nor does the review screen (B-3671). With tax
    amounts, or the gross only, the voucher is on the tax map's code: both say it."""
    import dataclasses

    from ap_coder.coding.line_tax import charged_types
    from ap_coder.erp import jde_accounts, jde_review, jde_settings, jde_tax_areas

    store = chart_company.store
    read = {iid: store.get_invoice(iid)["ai_output"] for _, iid in chart_company.invoices.values()}
    invoice_id = next(iid for iid, output in read.items() if charged_types(output["tax_lines"]))
    output = read[invoice_id]
    number = jde_accounts.resolve_an8(output, store.vendor_ids(), jde_settings.load(store))
    store.import_vendor_info([{"vendor_name": output["vendor_name"], "erp_id": number}],
                             [{"erp_id": number, "tax_code": "E"}])  # fmt: skip
    words = "in JD Edwards&#39; supplier master (no tax), but this invoice charges tax"
    for mode, said in ((jde_settings.AMOUNT_TAX, True), (jde_settings.AMOUNT_GROSS, True),
                       (jde_settings.AMOUNT_GL, False)):  # fmt: skip
        jde_settings.save(store, dataclasses.replace(jde_settings.load(store), amount_mode=mode))
        js = jde_settings.load(store)
        view = jde_review.voucher_view(output, js, number)
        sheet = jde_tax_areas.offered_said(jde_tax_areas.offered_by(store), number, "", view["tax_area"],
                                           view["tax_code"], "AB", js)  # fmt: skip
        assert (view["tax_code"] != "E") is said and bool(sheet) is said, mode
        assert (words in chart_company_client.get(f"/review/{invoice_id}").text) is said, mode


def test_the_help_and_the_guide_say_what_the_switch_does():
    """NO_TAX_CHARGED's help, the touchless rules and the sales tax guide name the supplier's exempt code."""
    from pathlib import Path

    from ap_coder.capture.supplier import ALWAYS_A_PERSON_RULES
    from ap_coder.ops.help import help_for

    about = help_for("NO_TAX_CHARGED")
    words = f"{about.meaning} {about.action}"
    assert "tax explanation code E" in words and "GL accounts & tax" in words
    assert "no sales tax charged" in dict(ALWAYS_A_PERSON_RULES)["Tax to look at"]
    guide = (Path(__file__).parents[2] / "docs" / "SALES_TAX.md").read_text(encoding="utf-8")
    assert "## Suppliers on an exempt tax explanation code in JD Edwards" in guide


def test_the_known_limits_say_an_older_build_keeps_the_readings_exempt_mark_after_a_rollback():
    """An older build after a rollback ignores the switch but keeps the Exempt marks already read, as a person's pick,
    where this build takes them back (B-3670): D-410 and the known limits say so, and what a person does (B-3693)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    limits = " ".join((root / "docs" / "KNOWN_LIMITS.md").read_text(encoding="utf-8").split())
    assert "The older build keeps it, as if a person had picked Exempt" in limits
    assert ("After a rollback, read again the invoices still in the queue that were read with the switch on, or set "
            "their lines back to \"No tax charged\".") in limits  # fmt: skip
    decision = " ".join((root / "docs" / "decisions" / "D-410.md").read_text(encoding="utf-8").split())
    assert "After a rollback an older build ignores the switch but keeps the marks already read" in decision
