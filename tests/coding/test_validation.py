import copy

from ap_coder.ai.extraction import result_from_raw
from ap_coder.coding.tax import build_gl_distribution
from ap_coder.coding.validation import validate_coding
from ap_coder.core.reference_data import UNASSIGNED
from ap_coder.core.schema import InvoiceCoding


def _codes(report):
    return {i.code for i in report.issues}


def test_an_invoice_whose_every_account_is_a_guess_is_not_approved_in_one_click(reference, ground_truth):
    """B-2218: the chat model's pick, an account's name or other vendors' lines decided every account."""
    gt = copy.deepcopy(ground_truth)
    for n, li in enumerate(gt["line_items"]):
        li["decided_by"] = {"source": ("model", "words", "others")[n % 3]}
    count = len(gt["line_items"])
    assert count > 1
    found = [i for i in validate_coding(InvoiceCoding.model_validate(gt), reference).issues
             if i.code == "ACCOUNTS_ALL_GUESSED"]  # fmt: skip
    assert [(i.severity, i.message) for i in found] == [("error", (
        f"{count} accounts are still guesses: look at them. Nothing AP approved, posted in JD Edwards or set as a rule "
        "backs any of them; change the wrong ones, or tick “Approve anyway” and say why to keep them"))]  # fmt: skip
    # One a person, a rule, the vendor's approvals or last year's journal decided: no longer every account.
    for source in ("person", "rule", "vendor", "supplier"):
        gt["line_items"][0]["decided_by"] = {"source": source}
        assert "ACCOUNTS_ALL_GUESSED" not in _codes(validate_coding(InvoiceCoding.model_validate(gt), reference))
    assert "ACCOUNTS_ALL_GUESSED" not in _codes(validate_coding(InvoiceCoding.model_validate(ground_truth), reference))


def test_clean_invoice_passes(reference, ground_truth):
    report = validate_coding(InvoiceCoding.model_validate(ground_truth), reference)
    assert report.issues == []
    assert report.requires_review is False
    assert report.adjusted_confidence == 1.0


def test_unknown_and_unassigned_codes(reference, ground_truth):
    gt = copy.deepcopy(ground_truth)
    gt["line_items"][0]["predicted_gl_code"] = "9999"
    gt["line_items"][1]["predicted_cost_center"] = UNASSIGNED
    report = validate_coding(InvoiceCoding.model_validate(gt), reference)
    assert {"GL_UNKNOWN", "CC_UNASSIGNED"} <= _codes(report)
    assert report.requires_review is True


def test_inactive_account_is_unknown(reference, ground_truth):
    gt = copy.deepcopy(ground_truth)
    gt["line_items"][0]["predicted_gl_code"] = "6999"
    assert "GL_UNKNOWN" in _codes(validate_coding(InvoiceCoding.model_validate(gt), reference))


def test_totals_reconciliation(reference, ground_truth):
    gt = copy.deepcopy(ground_truth)
    gt["line_items"].pop()  # drop the freight line -> subtotal no longer matches
    gt["grand_total"] = 1.0
    report = validate_coding(InvoiceCoding.model_validate(gt), reference)
    assert {"SUBTOTAL_MISMATCH", "TOTAL_MISMATCH"} <= _codes(report)
    assert report.adjusted_confidence < 0.5


def test_a_total_not_read_is_said_so_and_never_worked_out(reference, ground_truth):
    """B-3656: no total was read off the page: the coding's total is 0.00. TOTAL_MISMATCH says that none was read
    (not that the invoice's total is 0.00), stays hard, and the total stays as read: nothing adds the lines and the
    tax up."""
    from ap_coder.web.invoice_findings import is_hard

    gt = copy.deepcopy(ground_truth)
    gt["grand_total"] = 0.0
    report = validate_coding(InvoiceCoding.model_validate(gt), reference)
    (found,) = [i for i in report.issues if i.code == "TOTAL_MISMATCH"]
    worked = gt["subtotal"] + gt["tax_total"]
    assert found.message == (f"No total was read from the page (subtotal + tax = {worked:.2f}): type the total as "
                             "printed")  # fmt: skip
    assert found.severity == "error" and is_hard(found) and "POSTING_UNBALANCED" in _codes(report)
    # A total read that is off keeps its own words.
    gt["grand_total"] = 1.0
    (found,) = [i for i in validate_coding(InvoiceCoding.model_validate(gt), reference).issues
                if i.code == "TOTAL_MISMATCH"]  # fmt: skip
    assert found.message == f"subtotal + tax = {worked:.2f} but the total is 1.00"


def test_an_invoice_with_every_amount_at_zero_says_none_was_read(reference, ground_truth):
    """B-3951: nothing read off the page (a poor photo, a form with no prices): 0.00 = 0.00, so no check spoke and the
    math said "All adds up". A person is told; one amount typed and the other checks take over."""
    from ap_coder.coding.taxmath import math_check
    from ap_coder.ops.help import help_for

    gt = copy.deepcopy(ground_truth)
    gt.update(subtotal=0.0, tax_total=0.0, grand_total=0.0, tax_lines=[], line_items=gt["line_items"][:1])
    gt["line_items"][0].update(amount=0.0, unit_price=0.0)
    coding = InvoiceCoding.model_validate(gt)
    report = validate_coding(coding, reference)
    (found,) = [i for i in report.issues if i.code == "NO_AMOUNTS_READ"]
    assert found.severity == "warning" and report.requires_review and help_for("NO_AMOUNTS_READ")
    # (B-3955) a page that prints 0.00, a repair under warranty, was told that nothing was read from it
    assert found.message.startswith("every amount is 0.00: none could be read, or the invoice charges nothing")
    math = math_check(coding)
    assert not math["ok"] and math["text"] == "No amounts to add up"
    gt["grand_total"] = 5.0
    assert "NO_AMOUNTS_READ" not in _codes(validate_coding(InvoiceCoding.model_validate(gt), reference))
    assert "NO_AMOUNTS_READ" not in _codes(validate_coding(InvoiceCoding.model_validate(ground_truth), reference))


def test_line_math_and_numbering(reference, ground_truth):
    gt = copy.deepcopy(ground_truth)
    gt["line_items"][2]["quantity"] = 2
    gt["line_items"][3]["line_number"] = 9
    report = validate_coding(InvoiceCoding.model_validate(gt), reference)
    assert {"LINE_MATH", "LINE_NUMBERING"} <= _codes(report)


def test_a_currency_code_not_in_use_is_an_error_of_the_coding_itself(reference, ground_truth):
    """B-2503: "XYZ" or "CDN" (no currency in use, D-75) was said only on the review screen, so bulk approval, the
    queue's Ready and touchless approval passed it. The coding's own checks say it, once."""
    for code in ("XYZ", "CDN"):
        report = validate_coding(InvoiceCoding.model_validate({**ground_truth, "currency": code}), reference)
        found = [(i.severity, i.message) for i in report.issues if i.code == "CURRENCY_UNKNOWN"]
        assert found == [("error", f"“{code}” is not a currency code in use: type it as on the page, e.g. CAD, USD or "
                                   "EUR")]  # fmt: skip
        assert report.requires_review
    for code in ("CAD", "USD", "EUR", "JPY"):
        report = validate_coding(InvoiceCoding.model_validate({**ground_truth, "currency": code}), reference)
        assert "CURRENCY_UNKNOWN" not in _codes(report)


def test_a_credit_line_printed_as_a_positive_quantity_and_price_is_no_line_math(reference):
    """B-1484: a credit note's line printed 4 × 150.00 = -600.00 raised LINE_MATH: the sign is where the credit note
    puts it, not a misread. A real difference is still caught."""
    import json

    from tests.conftest import SAMPLES

    credit = json.loads((SAMPLES / "ground_truth" / "northwind_ON_HST_CN-2026-0047.json").read_text(encoding="utf-8"))
    credit["line_items"][1]["quantity"] = 4  # 4 × 150.00, the amount -600.00
    assert "LINE_MATH" not in _codes(validate_coding(InvoiceCoding.model_validate(credit), reference))
    credit["line_items"][1]["quantity"] = 3  # 3 × 150.00 is not 600.00, whatever the sign
    assert "LINE_MATH" in _codes(validate_coding(InvoiceCoding.model_validate(credit), reference))


def test_low_model_confidence_triggers_review(reference, ground_truth):
    gt = dict(ground_truth, confidence_score=0.7)
    report = validate_coding(InvoiceCoding.model_validate(gt), reference, review_threshold=0.85)
    assert report.issues == [] and report.requires_review is True


def test_an_invoice_read_just_under_the_review_threshold_goes_to_a_person(reference, ground_truth):
    """No finding at all: read at 0.84 against a threshold of 0.85 it is for a person, at 0.85 it is not."""
    for confidence, held in ((0.84, True), (0.85, False)):
        gt = dict(ground_truth, confidence_score=confidence)
        report = validate_coding(InvoiceCoding.model_validate(gt), reference, review_threshold=0.85)
        assert report.issues == [] and report.requires_review is held, confidence


def _ten_lines(ground_truth, taxable):
    """The Ontario sample as ten lines of 100.00, each marked HST, the HST 13% of ``taxable``."""
    gt = copy.deepcopy(ground_truth)
    item = gt["line_items"][0]
    gt["line_items"] = [
        {**item, "line_number": n, "quantity": 1, "unit_price": 100.0, "amount": 100.0} for n in range(1, 11)
    ]
    hst = round(taxable * 0.13, 2)
    gt["tax_lines"] = [
        {"tax_type": "HST", "province": "ON", "rate": 0.13, "taxable_amount": taxable, "tax_amount": hst}
    ]
    gt.update(subtotal=1000.0, tax_total=hst, grand_total=round(1000.0 + hst, 2))
    return gt


def test_one_line_with_no_account_or_a_tax_base_in_doubt_keeps_a_long_invoice_for_a_person(reference, ground_truth):
    """On ten lines one thing left for a person takes the invoice's confidence only to 0.90, above the threshold of
    0.85: a line with no account yet, or HST charged on 900.00 of the 1,000.00 of lines marked with it, still keeps
    the invoice for a person whatever the numbers."""
    assert validate_coding(InvoiceCoding.model_validate(_ten_lines(ground_truth, 1000.0)), reference).issues == []
    no_account = _ten_lines(ground_truth, 1000.0)
    no_account["line_items"][9]["predicted_gl_code"] = UNASSIGNED
    tax_base = _ten_lines(ground_truth, 900.0)
    for gt, code in ((no_account, "GL_UNASSIGNED"), (tax_base, "TAX_BASE_MISMATCH")):
        report = validate_coding(InvoiceCoding.model_validate(gt), reference, review_threshold=0.85)
        assert [(i.severity, i.code) for i in report.issues] == [("warning", code)]
        assert report.adjusted_confidence >= 0.85 and report.requires_review is True, code


def test_cross_check_against_prebuilt_invoice(reference, ground_truth):
    raw = {
        "modelId": "prebuilt-invoice",
        "content": "",
        "pages": [{"words": [{"confidence": 0.6}]}],
        "documents": [
            {
                "fields": {
                    "InvoiceId": {"valueString": "NW 2026 0912", "confidence": 0.9},
                    "InvoiceDate": {"valueDate": "2026-09-15", "confidence": 0.9},
                    "InvoiceTotal": {"valueCurrency": {"amount": 18000.0}, "confidence": 0.9},
                }
            }
        ],
    }
    report = validate_coding(InvoiceCoding.model_validate(ground_truth), reference, result_from_raw("x.pdf", raw))
    codes = _codes(report)
    assert "DI_INVOICE_ID_DIFFERS" not in codes  # punctuation-insensitive match
    assert {"DI_DATE_DIFFERS", "DI_AMOUNT_DIFFERS", "LOW_OCR_CONFIDENCE"} <= codes


def test_posting_checked_as_it_is_posted_line_by_line(reference, ground_truth):
    """Two lines of 10.005 post as 10.00 each (every posting line is rounded to the cent): the export would be
    22.60 for a 22.61 invoice, so the check must not add the lines up first (20.01) and pass it."""
    gt = copy.deepcopy(ground_truth)
    item = gt["line_items"][0]
    gt["line_items"] = [
        {**item, "line_number": n, "quantity": 1, "unit_price": 10.005, "amount": 10.005} for n in (1, 2)
    ]
    gt["tax_lines"] = [{"tax_type": "HST", "province": "ON", "rate": 0.13, "taxable_amount": 20.01, "tax_amount": 2.60}]
    gt.update(subtotal=20.01, tax_total=2.60, grand_total=22.61)
    coding = InvoiceCoding.model_validate(gt)
    report = validate_coding(coding, reference)
    posted = round(sum(e["amount"] for e in build_gl_distribution(coding, reference.tax)), 2)
    assert posted != 22.61 and report.checks["posting_total"] == posted
    assert "POSTING_UNBALANCED" in _codes(report) and report.requires_review is True
    # Amounts to the cent balance.
    gt["line_items"][0].update(unit_price=10.01, amount=10.01)
    gt["line_items"][1].update(unit_price=10.00, amount=10.00)
    assert "POSTING_UNBALANCED" not in _codes(validate_coding(InvoiceCoding.model_validate(gt), reference))


def test_a_finding_about_the_coding_keeps_the_invoice_for_a_person(reference, ground_truth):
    """D-89 took a coding finding off the Coding alone (1.0 x 0.9), no longer the Reading: read at 0.94, one past
    decision against a line's account left the invoice at 0.90, above the review threshold, where the old reckoning
    gave 0.846. A doubt about the coding now keeps it for a person, as a business finding does (B-892)."""
    gt = dict(ground_truth, confidence_score=0.94)
    line = gt["line_items"][0]
    history = [{"line_number": line["line_number"], "status": "conflict", "history_gl": "6999", "decisions": 3}]
    report = validate_coding(InvoiceCoding.model_validate(gt), reference, review_threshold=0.85, history=history)
    assert _codes(report) == {"HISTORY_CONFLICT"}
    assert report.reading_confidence == 0.94 and report.coding_confidence == 0.9  # counted once, in the Coding
    assert report.requires_review is True


def test_a_line_with_no_account_yet_is_not_held_against_what_reviewers_coded(reference, ground_truth):
    """B-2261: "reviewers coded similar lines from this vendor to GL …" was raised on a line left for a person, which
    has no account to compare; it is said of a line that has one."""
    gt = dict(ground_truth)
    gt["line_items"] = [dict(li) for li in gt["line_items"]]
    gt["line_items"][0]["predicted_gl_code"] = "UNASSIGNED"
    first, second = (li["line_number"] for li in gt["line_items"][:2])
    history = [{"line_number": n, "status": "conflict", "history_gl": "6999", "decisions": 3} for n in (first, second)]
    report = validate_coding(InvoiceCoding.model_validate(gt), reference, history=history)
    assert [i.line_number for i in report.issues if i.code == "HISTORY_CONFLICT"] == [second]
    assert report.checks["history"] == history  # what reviewers used is still known for the line


def test_a_duplicate_says_which_came_first_and_where_the_other_stands():
    """Both invoices of a duplicate pair said the same, "reject this one" (B-2101): the message names which was
    received first and the other's state, and tells the one that came first to reject the other, unless the other
    is approved already. With the others' numbers alone it says what it said."""
    from ap_coder.coding.validation import duplicate_message

    year = __import__("datetime").date.today().year
    assert duplicate_message([20]) == "same vendor and invoice number as invoice #20: possible duplicate payment"
    waiting = {"id": 20, "first": True, "status": "review", "approved": ""}
    assert duplicate_message([waiting]) == (
        "same vendor and invoice number as invoice #20 (received first, waiting for review): possible duplicate "
        "payment. If it is the same bill, reject this one"
    )
    later = {"id": 21, "first": False, "status": "parked", "approved": ""}
    assert duplicate_message([later]) == (
        "same vendor and invoice number as invoice #21 (received after this one, set aside): possible duplicate "
        "payment. This one came first: if it is the same bill, reject the other"
    )
    approved = {"id": 20, "first": True, "status": "approved", "approved": f"{year}-11-10T09:30:00"}
    assert duplicate_message([approved]) == (
        "same vendor and invoice number as invoice #20 (received first, approved on Nov 10): possible duplicate "
        "payment. If it is the same bill, reject this one"
    )
    second = {"id": 20, "first": True, "status": "pending_approval", "approved": ""}
    assert "invoice #20 (received first, waiting for a second approval): possible" in duplicate_message([second])
    after = {"id": 21, "first": False, "status": "approved", "approved": "2024-03-05T09:30:00", "exported": True}
    assert duplicate_message([after]) == (
        "same vendor and invoice number as invoice #21 (received after this one, approved on Mar 5, 2024 and "
        "exported): possible duplicate payment. It is approved already: if it is the same bill, reject this one"
    )
    assert duplicate_message([later, {**later, "id": 22, "status": "review"}]) == (
        "same vendor and invoice number as invoice #21 (received after this one, set aside), #22 (received after "
        "this one, waiting for review): possible duplicate payment. This one came first: if it is the same bill, "
        "reject the others"
    )


def test_an_invoice_whose_every_account_is_on_a_guessed_business_unit_is_held(reference, ground_truth):
    """Lines filled with the supplier's usual account on a guessed business unit (the chart setting to fill them):
    guesses, as the chat model's are, even under the supplier's source."""
    from ap_coder.ai.offline_coder import WEAK_MATCH

    gt = copy.deepcopy(ground_truth)
    for li in gt["line_items"]:
        li["decided_by"] = {"source": "supplier", "unit": "guessed"}
        li["reasoning_justification"] = f"{WEAK_MATCH}: the business unit is a guess"
    assert "ACCOUNTS_ALL_GUESSED" in _codes(validate_coding(InvoiceCoding.model_validate(gt), reference))
    gt["line_items"][0]["decided_by"] = {"source": "supplier"}
    gt["line_items"][0]["reasoning_justification"] = "10 of this supplier's 10 lines posted in JD Edwards"
    assert "ACCOUNTS_ALL_GUESSED" not in _codes(validate_coding(InvoiceCoding.model_validate(gt), reference))
