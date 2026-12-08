"""With JD Edwards' words the review screen and the queue say "supplier" in a check's finding only when nothing in
its message is taken from an invoice, a list, a file, a model or a person (``web.core.finding_words``, D-429): a
finding that quotes a held supplier's note, what the AI reviewer read on the page or a line's description is shown
exactly as the check wrote it (B-3714). On the made-up company (``chart_company``), whose pages speak JD Edwards'
words."""

from __future__ import annotations

import html
import json
import re

import pytest

from ap_coder.coding.vendors import ON_HOLD
from tests.review_page import queue_reasons
from tests.web.test_web_invoice import check, form_of

# Every way the word can sit in a text a person typed or a page printed: in a compound, a possessive, another word,
# another language, in capitals, at a sentence's start and in the plural.
PROBE = "vendor-managed stock; the vendor's rep; e-vendor portal; subvendor; vendeur; VENDOR; Vendor; vendors"
REWORDED = ("supplier-managed", "the supplier's rep", "e-supplier", "Supplier; suppliers", "; suppliers")


def _shown(client, invoice_id: int, answer: dict) -> str:
    """Everything the review screen shows of an invoice: its page and its check's answer, as a person reads them."""
    page = client.get(f"/review/{invoice_id}")
    assert page.status_code == 200, page.text
    return html.unescape(page.text) + json.dumps(answer, ensure_ascii=False)


def _findings(answer: dict) -> dict[str, str]:
    """{code: its words} of the findings the review screen's check draws again (each one's ``data-code``)."""

    def strings(value) -> list[str]:
        if isinstance(value, dict):
            return [s for v in value.values() for s in strings(v)]
        return [s for v in value for s in strings(v)] if isinstance(value, list) else [str(value)]

    found = re.findall(r'title="([^"]*)" data-code="(\w+)"', "".join(strings(answer)))
    return {code: html.unescape(words) for words, code in found}


def _none_reworded(text: str) -> None:
    assert not [r for r in REWORDED if r in text], [r for r in REWORDED if r in text]


def test_a_held_suppliers_note_is_shown_as_typed_on_the_review_screen_and_in_the_queue(
    chart_company, chart_company_client
):
    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    name = store.get_invoice(invoice_id)["ai_output"]["vendor_name"]
    held = store.find_vendor(name, None)
    store.save_vendor(held["vendor_key"], held["display_name"], ON_HOLD, expected_gst=held.get("expected_gst") or "",
                      notes=PROBE)  # fmt: skip
    said = f"This vendor is on hold in the vendor list: {PROBE}"  # (the check's own words too: none is listed)
    shown = _shown(chart_company_client, invoice_id, check(chart_company_client, invoice_id))
    assert said in shown
    _none_reworded(shown)
    reason = queue_reasons(chart_company_client)[invoice_id]
    assert reason.startswith(said)
    _none_reworded(reason)


def test_what_the_ai_reviewer_read_on_the_page_is_shown_as_it_wrote_it(chart_company, chart_company_client):
    from ap_coder.ai import verifier

    store = chart_company.store
    invoice_id = chart_company.invoices["four_lines"][1]
    store.queue_verification(invoice_id)
    while store.next_verification(after_page_reader=False)["invoice_id"] != invoice_id:
        pass
    number = store.get_invoice(invoice_id)["ai_output"]["invoice_number"]
    disputed = {"invoice_number": {"value": number, "on_page": "INV-77 from vendor portal",
                                   "reason": "the vendor's stamp; " + PROBE}}  # fmt: skip
    store.finish_verification(invoice_id, "done", rounds=1, seconds=9.0, result={
        "status": verifier.DISAGREES, "fields": disputed, "lines": {}, "rounds": 1, "seconds": 9.0})  # fmt: skip
    shown = _shown(chart_company_client, invoice_id, check(chart_company_client, invoice_id))
    assert f"invoice number: it reads INV-77 from vendor portal on the page (the vendor's stamp; {PROBE})" in shown
    assert "supplier portal" not in shown and "the supplier's stamp" not in shown
    _none_reworded(shown)


def test_a_lines_description_in_a_tax_finding_is_shown_as_typed(chart_company, chart_company_client):
    store = chart_company.store
    invoice_id = chart_company.invoices["four_lines"][1]
    typed = "Restock by the vendor's rep"  # (32 characters at most: a finding quotes no more of it)

    def described(rows):
        rows[3]["description"] = typed
        return rows

    data = form_of(store, invoice_id, described)
    lines = [float(a) for a in data["line_amount"]]
    taxable = round(sum(lines) - lines[3], 2)  # GST charged on all but the last line
    data.update(tax_taxable=[f"{taxable:.2f}"], tax_amount=[f"{round(taxable * 0.05, 2):.2f}"])
    said = html.unescape(json.dumps(check(chart_company_client, invoice_id, data), ensure_ascii=False))
    assert "TAX_BASE_MISMATCH" in said
    assert f"line 4 ({typed}, {lines[3]:,.2f}) may be exempt from GST" in said
    assert "the supplier's rep" not in said


def test_a_lines_description_in_a_purchase_order_finding_is_shown_as_typed(chart_company, chart_company_client):
    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    name = store.get_invoice(invoice_id)["ai_output"]["vendor_name"]
    store.import_purchase_orders([{"po_number": "PO-50718", "vendor_name": name, "line_number": 1,
                                   "description": "Courier pick-up, vendor-managed route", "quantity": 1,
                                   "unit_price": 75.0, "amount": 75.0, "status": "open"}])  # fmt: skip

    def described(rows):
        rows[0]["description"] = "e-vendor portal fee"
        return rows

    answer = check(chart_company_client, invoice_id, form_of(store, invoice_id, described, po_number="PO-50718"))
    said = json.dumps(answer, ensure_ascii=False)
    assert "PO_LINE_NOT_ON_PO" in said and "matches “e-vendor portal fee”" in said
    assert "e-supplier" not in said and "supplier-managed" not in said


# --- The findings said in the pages' words: the checks' own fixed sentences ----------------------------------------

LISTED_GST, OTHER_GST, SAME_BUSINESS = "763467404RT0001", "524173903RT0001", "763467404RT0002"
LISTED_QST, OTHER_QST = "1439316925TQ0001", "1006667775TQ0001"
LISTED_PST, OTHER_PST = "PST-6620-1187", "PST-4093-5512"
# {check code: (the made-up company's invoice, the boxes changed on its review screen, what is in the books before)}
RAISED = {
    "JDE_NO_AN8": ("usd_new_supplier", {}, None),
    "NO_TAX_CHARGED": ("usd_new_supplier", {}, None),
    "MISSING_VENDOR": ("one_line", {"vendor_name": "", "gst_hst_registration_number": ""}, None),  # (none filled in)
    "HST_NOT_CHARGED": ("one_line", {"ship_to_province": "ON"}, None),
    "VENDOR_TAX_NUMBER_CHANGED": ("one_line", {"gst_hst_registration_number": OTHER_GST}, None),
    "VENDOR_TAX_ACCOUNT_DIFFERS": ("one_line", {"gst_hst_registration_number": SAME_BUSINESS}, None),
    "VENDOR_QST_CHANGED": ("quebec", {"qst_registration_number": OTHER_QST}, None),
    "VENDOR_PST_CHANGED": ("one_line", {"pst_registration_number": OTHER_PST}, None),
    "EXEMPT_LINE_TAXED": ("four_lines", {"line_tax_code": ["GST", "GST", "GST", "EXEMPT"]}, None),
    "DUPLICATE_INVOICE": ("one_line", {}, lambda store, invoice_id, folder: _copied(store, invoice_id, folder)),
    "POSSIBLE_DUPLICATE_AMOUNT": ("one_line", {}, lambda store, invoice_id, folder: _copied(
        store, invoice_id, folder, invoice_number="70231", invoice_date="2026-11-20")),
    "AMOUNT_UNUSUAL": ("one_line", {}, lambda store, invoice_id, folder: [store.approve_invoice(copy, {
        **store.get_invoice(copy)["ai_output"]}, "Lee") for copy in [_copied(
            store, invoice_id, folder, invoice_number=f"7040{n}", invoice_date="2026-05-1{n}", subtotal=80.0,
            tax_total=4.0, grand_total=84.0) for n in range(3)]]),
    "DUPLICATE_IN_ERP": ("one_line", {}, lambda store, invoice_id, folder: store.import_erp_register([{
        **{k: store.get_invoice(invoice_id)["ai_output"][k] for k in ("vendor_name", "invoice_number", "invoice_date")},
        "total": store.get_invoice(invoice_id)["ai_output"]["grand_total"]}])),
}  # fmt: skip


def _probed(chart_company, name: str) -> int:
    """The invoice ``name`` with the probe words in every text the review screen can quote: its supplier's record
    (its note; its tax numbers the list's), a purchase order of its supplier, the AI reviewer's result and, on the
    screen, its lines' descriptions (``_lines``)."""
    from ap_coder.ai import verifier

    store = chart_company.store
    invoice_id = chart_company.invoices[name][1]
    read = store.get_invoice(invoice_id)["ai_output"]
    listed = store.find_vendor(read["vendor_name"], None)
    if listed:
        store.save_vendor(listed["vendor_key"], listed["display_name"], expected_gst=LISTED_GST, notes=PROBE,
                          qst_number=LISTED_QST, pst_number=LISTED_PST)  # fmt: skip
    store.import_purchase_orders([{"po_number": "PO-61204", "vendor_name": read["vendor_name"], "line_number": 1,
                                   "description": PROBE, "quantity": 1, "unit_price": 40.0, "amount": 40.0,
                                   "status": "open"}])  # fmt: skip
    store.queue_verification(invoice_id)
    while store.next_verification(after_page_reader=False)["invoice_id"] != invoice_id:
        pass
    disputed = {"invoice_number": {"value": read["invoice_number"], "on_page": PROBE, "reason": PROBE}}
    store.finish_verification(invoice_id, "done", rounds=1, seconds=9.0, result={
        "status": verifier.DISAGREES, "fields": disputed, "lines": {n: PROBE for n in (1,)}, "rounds": 1,
        "seconds": 9.0})  # fmt: skip
    return invoice_id


def _copied(store, invoice_id: int, folder, **changed) -> int:
    """The same bill received again: a copy of the invoice ``invoice_id`` as read, with ``changed``, in review after
    it."""
    path = folder / f"the same bill {changed.get('invoice_number', '')}.pdf"
    path.write_bytes(b"%PDF-1.4")
    return store.add_invoice(path, {**store.get_invoice(invoice_id)["ai_output"], **changed}, {})


def _lines(rows):
    for row in rows:
        row["description"] = PROBE
    return rows


@pytest.mark.parametrize("code", sorted(RAISED))
def test_a_listed_finding_says_supplier_and_nothing_it_quotes_changes(
    chart_company, chart_company_client, tmp_path, code
):
    """Each check of ``OUR_WORDS_CODES``, raised on the review screen with the probe words in every text it could
    quote: its own words say "supplier", and nothing taken from the invoice, the supplier's record, the purchase
    order or the AI reviewer has a word changed, on the screen or in the queue."""
    name, boxes, before = RAISED[code]
    invoice_id = _probed(chart_company, name)
    if before:
        before(chart_company.store, invoice_id, tmp_path)
    data = form_of(chart_company.store, invoice_id, _lines)
    data.update(boxes)
    answer = check(chart_company_client, invoice_id, data)
    shown = _shown(chart_company_client, invoice_id, answer)
    findings = _findings(answer)
    assert code in findings
    assert "supplier" in findings[code].lower() and "vendor" not in findings[code].lower()
    assert f"it reads {PROBE} on the page ({PROBE})" in shown  # (the AI reviewer's, as it wrote them)
    _none_reworded(shown)
    _none_reworded(queue_reasons(chart_company_client)[invoice_id])


def test_every_listed_code_is_raised_by_a_test():
    from ap_coder.web.core import OUR_WORDS_CODES

    assert set(RAISED) == OUR_WORDS_CODES


def test_a_finding_of_a_code_nobody_listed_is_shown_as_its_check_wrote_it(chart_company):
    from ap_coder.web.core import finding_words

    say = finding_words(chart_company.store)
    assert say("JDE_NO_AN8", "this vendor has no supplier number") == "this supplier has no supplier number"
    assert say("A_CHECK_ADDED_LATER", "this vendor; the vendor list") == "this vendor; the vendor list"
    assert say("VENDOR_ON_HOLD", f"this vendor is on hold: {PROBE}") == f"this vendor is on hold: {PROBE}"


def test_the_queue_says_a_listed_finding_as_its_review_screen_does(chart_company):
    """The queue's reason is the first finding's own sentence, said by its code as on its review screen; what else
    there is to fix counted after it."""
    from ap_coder.web.core import finding_words
    from ap_coder.web.pages.review import first_to_fix

    no_an8 = "JD Edwards: this vendor has no supplier number (AN8). Pick the vendor from the vendor list"
    held = f"this vendor is on hold: {PROBE}"
    issues = [{"severity": "error", "code": "JDE_NO_AN8", "message": no_an8},
              {"severity": "error", "code": "VENDOR_ON_HOLD", "message": held}]  # fmt: skip
    say = finding_words(chart_company.store)
    assert first_to_fix(("", "", 2, 0, False, ""), issues, {}, "", say) == (
        "JD Edwards: this supplier has no supplier number (AN8). Pick the supplier from the supplier list (and 1 more)"
    )
    assert first_to_fix(("", "", 2, 0, False, ""), issues[1:] + issues[:1], {}, "", say) == (
        f"This vendor is on hold: {PROBE} (and 1 more)"
    )


# --- The notes under the boxes --------------------------------------------------------------------------------------


def test_the_note_under_a_tax_number_box_says_supplier_on_the_page_and_after_a_check(
    chart_company, chart_company_client
):
    """The note under a tax number box the invoice prints otherwise than the supplier list ("Vendor list: ...",
    fixed words and its number) says "supplier" as the finding above it does: on the page, and as the screen draws it
    again from its check's answer (B-3714)."""
    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    listed = store.find_vendor(store.get_invoice(invoice_id)["ai_output"]["vendor_name"], None)
    store.save_vendor(listed["vendor_key"], listed["display_name"], expected_gst=OTHER_GST)
    page = html.unescape(chart_company_client.get(f"/review/{invoice_id}").text)
    assert f"Supplier list: {OTHER_GST}" in page and "Vendor list" not in page
    answer = check(chart_company_client, invoice_id)
    assert answer["header"]["flags"]["gst_hst_registration_number"] == f"Supplier list: {OTHER_GST}"
    assert "differs from the supplier list's" in _findings(answer)["VENDOR_TAX_NUMBER_CHANGED"]


# --- What a listed finding quotes: an invoice number, a number as typed ----------------------------------------------


def test_a_listed_finding_keeps_the_word_in_an_invoice_number_or_a_number_typed_that_it_quotes(
    chart_company, chart_company_client, tmp_path
):
    """A finding of fixed words still quotes an invoice number (another invoice's, the ERP's) or a tax number as it
    was typed: only the check's own "this vendor", "the vendor list's"... say "supplier", never a word of those."""
    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    listed = store.find_vendor(store.get_invoice(invoice_id)["ai_output"]["vendor_name"], None)
    store.save_vendor(listed["vendor_key"], listed["display_name"], expected_gst=LISTED_GST)
    _copied(store, invoice_id, tmp_path, invoice_number="Vendor Rebate 9")
    data = form_of(store, invoice_id)
    data["gst_hst_registration_number"] = f"{OTHER_GST} vendor copy"
    findings = _findings(check(chart_company_client, invoice_id, data))
    assert "(Vendor Rebate 9, " in findings["POSSIBLE_DUPLICATE_AMOUNT"]
    assert "from this supplier: check" in findings["POSSIBLE_DUPLICATE_AMOUNT"]
    assert f"{OTHER_GST} vendor copy differs from the supplier list's" in findings["VENDOR_TAX_NUMBER_CHANGED"]
    assert "confirm with the supplier before paying" in findings["VENDOR_TAX_NUMBER_CHANGED"]


def test_the_queue_says_lines_coded_from_other_suppliers_approvals_in_the_pages_words(
    chart_company, chart_company_client
):
    """The queue's own sentence for lines coded from other suppliers' approvals (fixed words and line numbers) says
    "supplier" with JD Edwards' words, as the findings of fixed words do."""
    import sqlite3

    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    with sqlite3.connect(store.path) as conn:
        conn.execute("UPDATE invoices SET ai_output = json_set(ai_output, '$.line_items[0].decided_by', json(?)) "
                     "WHERE id = ?", (json.dumps({"source": "others"}), invoice_id))  # fmt: skip
    assert queue_reasons(chart_company_client)[invoice_id] == (
        "Line 1 was coded from other suppliers' approvals, not this supplier's"
    )


# --- A quoted value that itself holds the checks' own phrase (B-3722) ------------------------------------------------

# Each phrase the checks' own words are said "supplier" in, as a value an invoice, a list or a person could hold.
PLANTED = ("the vendor", "This vendor", "same vendor", "No vendor", "other vendors", "Vendor list: ")
TAX_PARTS = (("gst_hst_registration_number", "expected_gst", "gst_hst_number", LISTED_GST, OTHER_GST),
             ("qst_registration_number", "qst_number", "qst_number", LISTED_QST, OTHER_QST),
             ("pst_registration_number", "pst_number", "pst_number", LISTED_PST, OTHER_PST))  # fmt: skip


def _tax_findings(printed: dict[str, str], master: dict[str, str] | None, approved: list[dict[str, str]]):
    """{code: its message} of the tax numbers' check (``vendors.tax_number_findings``) on numbers as typed
    (``printed``), against the list's (``master``) or the approved invoices' (``approved``)."""
    from types import SimpleNamespace

    from ap_coder.coding.vendors import tax_number_findings

    history = [{"status": "approved", **numbers} for numbers in approved]
    return [(code, said) for _, code, said in tax_number_findings(SimpleNamespace(**printed), master, history)]


def _quoting(phrase: str) -> list[tuple[str, str, list[str], list[str]]]:
    """(code, the check's own message, the values it quotes, its own words as the screen says them) for each listed
    finding that quotes a value, with ``phrase`` planted in each value it quotes."""
    from ap_coder.coding.vendors import entered_finding

    out = []
    planted = {field: f"{other} {phrase}" for field, _, _, _, other in TAX_PARTS}
    listed = {column: listed for _, column, _, listed, _ in TAX_PARTS}
    for code, said in _tax_findings(planted, listed, []):  # the number as typed, against the list's
        out.append((code, said, [planted[f] for f, *_ in TAX_PARTS if planted[f] in said],
                    ["differs from the supplier list's (", "confirm with the supplier before paying"]))  # fmt: skip
    usual = {past: f"{listed} {phrase}" for _, _, past, listed, _ in TAX_PARTS}  # the approved invoices' numbers
    for code, said in _tax_findings({field: other for field, _, _, _, other in TAX_PARTS}, None, [usual]):
        out.append((code, said, [v for v in usual.values() if v in said],
                    ["differs from this supplier's usual (", "confirm with the supplier before paying"]))  # fmt: skip
    business = [{"gst_hst_number": LISTED_GST}, {"gst_hst_number": f"{LISTED_GST} {phrase}"}]
    for code, said in _tax_findings({"gst_hst_registration_number": SAME_BUSINESS}, None, business):
        out.append((code, said, [f"{LISTED_GST} {phrase}"], ["the same business number as this supplier's usual ("]))
    number = f"PO for {phrase} 9"
    register = entered_finding({"invoice_number": number, "invoice_date": "2026-11-20", "total": 84.0}, [], "",
                               "the ERP")  # fmt: skip
    voucher = f": voucher 88412 ZP dated 2026-11-20, total 84.00, {phrase} paid"
    live = entered_finding({"invoice_number": number}, ["00001"], "00001", "JD Edwards", voucher)
    for _, code, said in (register, live):
        out.append((code, said, [number], ["from this supplier is already in"]))
    return out


@pytest.mark.parametrize("phrase", PLANTED)
def test_a_listed_finding_keeps_whole_a_value_it_quotes_that_holds_the_checks_own_phrase(chart_company, phrase):
    """An invoice number, a tax number as typed, the list's or the approved invoices' numbers that itself holds "the
    vendor", "this vendor"... is shown whole; the sentence's own words around it say "supplier"."""
    from ap_coder.web.core import finding_words

    say = finding_words(chart_company.store)
    cases = _quoting(phrase)
    assert {code for code, *_ in cases} == {"VENDOR_TAX_NUMBER_CHANGED", "VENDOR_QST_CHANGED", "VENDOR_PST_CHANGED",
                                            "VENDOR_TAX_ACCOUNT_DIFFERS", "DUPLICATE_IN_ERP"}  # fmt: skip
    for code, message, values, own in cases:
        shown = say(code, message)
        assert values and all(value in shown for value in values), (code, shown)
        assert all(words in shown for words in own), (code, shown)
        assert "vendor" not in shown.replace(phrase, "").lower(), (code, shown)  # nothing else said "vendor"


def test_a_value_met_twice_or_holding_the_sentences_own_words_is_shown_whole(chart_company):
    """A value quoted twice, two values where one holds the other, and a value that holds the very words around it
    ("differs from the vendor list's (") all come back whole: where the sentence's own words are met more than once,
    those are left as the check wrote them."""
    from ap_coder.web.core import finding_words

    say = finding_words(chart_company.store)
    twice = [{"gst_hst_number": f"{OTHER_GST} the vendor"}, {"gst_hst_number": f"{OTHER_GST} the vendor copy"}]
    [(code, said)] = _tax_findings({"gst_hst_registration_number": LISTED_GST}, None, twice)
    shown = say(code, said)
    assert f"({OTHER_GST} the vendor, {OTHER_GST} the vendor copy); confirm with the supplier" in shown
    assert "differs from this supplier's usual (" in shown
    mimic = f"{OTHER_GST} differs from the vendor list's ({OTHER_GST}"
    [(code, said)] = _tax_findings({"gst_hst_registration_number": mimic}, {"expected_gst": LISTED_GST}, [])
    shown = say(code, said)
    assert f"{mimic} differs from the vendor list's ({LISTED_GST}); confirm with the supplier before paying" in shown


def test_the_note_under_a_tax_number_box_keeps_whole_the_numbers_it_quotes(chart_company):
    """The note under a tax number box: its label in the pages' words ("Supplier list: ", "Usual for this
    supplier: "), the numbers after it as they are, whatever they hold; a note of fixed words said whole."""
    from ap_coder.web.core import note_words

    say = note_words(chart_company.store)
    for phrase in PLANTED:
        number = f"{LISTED_GST} {phrase}"
        assert say(f"Vendor list: {number}") == f"Supplier list: {number}"
        assert say(f"Usual for this vendor: {number}, {OTHER_GST}") == f"Usual for this supplier: {number}, {OTHER_GST}"
    assert say("Not the account on this vendor's approved invoices: confirm by phone before paying") == (
        "Not the account on this supplier's approved invoices: confirm by phone before paying"
    )


def test_with_the_pages_own_words_a_quoted_value_and_its_sentence_are_untouched_to_the_byte(store):
    from ap_coder.web.core import finding_words, jde_words, note_words

    assert not jde_words(store)
    say, noted = finding_words(store), note_words(store)
    for phrase in PLANTED:
        for code, message, _, _ in _quoting(phrase):
            assert say(code, message) == message
        assert noted(f"Vendor list: {LISTED_GST} {phrase}") == f"Vendor list: {LISTED_GST} {phrase}"


def test_an_unlisted_finding_quoting_a_planted_value_is_untouched(chart_company):
    from ap_coder.web.core import finding_words

    say = finding_words(chart_company.store)
    said = "invoice PO for the vendor 9 from this vendor is already in the ERP under company 00002, not 00001"
    assert say("DUPLICATE_OTHER_COMPANY", said) == said


def test_an_older_databases_finding_is_said_by_its_own_words_alone(chart_company):
    """A finding an older build stored, its values never kept apart: in today's words its own phrases say
    "supplier" and its value is whole; in other words (none of the sentence's own met), as the check wrote it."""
    from ap_coder.web.core import finding_words
    from ap_coder.web.pages.review import first_to_fix

    say = finding_words(chart_company.store)
    today = "invoice PO for the vendor 9 from this vendor is already in the ERP (dated 2026-11-20), total 84.00: " \
            "possible duplicate payment"  # fmt: skip
    other = "invoice PO for the vendor 9 from this vendor was entered in the ERP already"
    issues = [{"severity": "error", "code": "DUPLICATE_IN_ERP", "message": today},
              {"severity": "error", "code": "DUPLICATE_IN_ERP", "message": other}]  # fmt: skip
    assert first_to_fix(("", "", 2, 0, False, ""), issues, {}, "", say) == (
        "Invoice PO for the vendor 9 from this supplier is already in the ERP (dated 2026-11-20), total 84.00: "
        "possible duplicate payment (and 1 more)"
    )
    assert say("DUPLICATE_IN_ERP", other) == other


@pytest.mark.parametrize("phrase", ["the vendor", "Vendor list: "])
def test_the_review_screen_and_the_queue_show_a_planted_number_whole(
    chart_company, chart_company_client, tmp_path, phrase
):
    """On the review screen (its findings, the notes under the boxes, after a check) and in the queue: another
    invoice's number, this invoice's number in the ERP's register and the list's tax number, each holding the
    phrase, are shown whole; the sentences' own words say "supplier"."""
    import sqlite3

    store = chart_company.store
    invoice_id = chart_company.invoices["one_line"][1]
    read = store.get_invoice(invoice_id)["ai_output"]
    listed = store.find_vendor(read["vendor_name"], None)
    on_list = f"{LISTED_GST} {phrase.strip()} 4"
    store.save_vendor(listed["vendor_key"], listed["display_name"], expected_gst=on_list)
    other_number, number = f"PO for {phrase.strip()} 9", f"see {phrase.strip()} 77"
    _copied(store, invoice_id, tmp_path, invoice_number=other_number)
    with sqlite3.connect(store.path) as conn:  # (as read: no edit waiting on the review screen)
        conn.execute("UPDATE invoices SET ai_output = json_set(ai_output, '$.invoice_number', ?) WHERE id = ?",
                     (number, invoice_id))  # fmt: skip
    store.import_erp_register([{"vendor_name": read["vendor_name"], "invoice_number": number,
                                "invoice_date": read["invoice_date"], "total": read["grand_total"]}])  # fmt: skip
    reason = queue_reasons(chart_company_client)[invoice_id]
    assert f"nvoice {number} from this supplier is already in the ERP" in reason, reason
    answer = check(chart_company_client, invoice_id)
    findings = _findings(answer)
    assert f"({other_number}, " in findings["POSSIBLE_DUPLICATE_AMOUNT"]
    assert "from this supplier: check it is not billed twice" in findings["POSSIBLE_DUPLICATE_AMOUNT"]
    assert f"nvoice {number} from this supplier is already in the ERP" in findings["DUPLICATE_IN_ERP"]
    assert f"differs from the supplier list's ({on_list}); confirm" in findings["VENDOR_TAX_NUMBER_CHANGED"]
    assert answer["header"]["flags"]["gst_hst_registration_number"] == f"Supplier list: {on_list}"
    page = html.unescape(chart_company_client.get(f"/review/{invoice_id}").text)
    assert f"Supplier list: {on_list}" in page
    assert f"differs from the supplier list's ({on_list})" in page
