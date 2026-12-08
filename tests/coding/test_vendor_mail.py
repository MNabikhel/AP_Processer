"""The checks only the vendor can fix (``ASKABLE``): never the internal fraud controls. AP Coder drafts no email from
them; the invoices' summary counts them for the vendors that make work."""

from ap_coder.coding import vendor_mail


def test_internal_controls_are_never_the_vendors_to_fix():
    internal = {"VENDOR_TAX_NUMBER_CHANGED", "VENDOR_NEW", "VENDOR_BANK_CHANGED", "VENDOR_ON_HOLD", "AMOUNT_UNUSUAL",
                "GL_UNKNOWN"}  # fmt: skip
    assert not internal & vendor_mail.ASKABLE
    assert {"GST_HST_NUMBER_MISSING", "PO_PRICE_OVER", "LINE_MATH", "TOTAL_MISMATCH"} <= vendor_mail.ASKABLE


def test_every_askable_code_is_a_real_check():
    from ap_coder.ops.help import CHECKS

    assert vendor_mail.ASKABLE <= set(CHECKS)


def test_a_gst_number_failing_its_check_digit_is_the_vendors_to_fix():
    assert "GST_NUMBER_CHECK_DIGIT" in vendor_mail.ASKABLE


def test_tax_charged_under_a_closely_related_election_is_the_suppliers_to_fix():
    """D-384: INTERCOMPANY_TAX_NOT_PAYABLE (T-16, D-354): what fixes it is the supplier's corrected invoice, so it stays
    among the checks only the supplier can fix, and the vendors that make work count it."""
    assert "INTERCOMPANY_TAX_NOT_PAYABLE" in vendor_mail.ASKABLE


def test_the_module_drafts_no_email():
    """The drafted email to a supplier is gone: nothing here writes one, nor a mailto: link."""
    for gone in ("draft", "points", "statement_request", "Draft", "LANGUAGES", "suggested_language"):
        assert not hasattr(vendor_mail, gone), gone
