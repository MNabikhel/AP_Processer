"""The checks only the vendor can fix (``ASKABLE``): a missing GST/HST number, amounts that don't add up, a price above
the PO... Internal controls are never among them: fraud and duplicate signals (bank account or GST/HST number changed,
vendor on hold, unusual amount, not in the vendor master), GL coding, and how the document was read.

The invoices' summary counts them for the vendors that make work (``erp/insights.py`` ``workload_facts``). AP Coder no
longer drafts the email asking the vendor for them (D-417).
"""

from __future__ import annotations

_TOTALS = {"SUBTOTAL_MISMATCH", "TOTAL_MISMATCH", "LINE_MATH", "TAX_CALC_MISMATCH", "TAX_LINES_TOTAL_MISMATCH",
           "TAX_BASE_MISMATCH"}  # fmt: skip
_TAX_WRONG = {"TAX_RATE_NONSTANDARD", "TAX_REGIME_MISMATCH", "TAX_TYPE_NOT_LEVIED", "TAX_PROVINCE_DIFFERS",
              "QST_ON_GST_INCLUSIVE", "PROVINCIAL_TAX_NOT_CHARGED", "EXEMPT_LINE_TAXED"}  # fmt: skip
_PO_LINE = {"PO_LINE_NOT_ON_PO", "PO_PRICE_OVER", "PO_QTY_OVER", "PO_NOT_RECEIVED"}
ASKABLE = (
    _TOTALS | _TAX_WRONG | _PO_LINE
    | {"NO_TAX_CHARGED", "GST_HST_NUMBER_MISSING", "GST_HST_NUMBER_FORMAT", "GST_NUMBER_CHECK_DIGIT",
       "QST_NUMBER_MISSING", "QST_NUMBER_FORMAT",
       "PO_UNKNOWN", "PO_CLOSED", "PO_VENDOR_MISMATCH", "PO_OVER_BILLED", "PO_NOT_QUOTED", "MISSING_INVOICE_NUMBER",
       "DUE_BEFORE_INVOICE", "DUPLICATE_INVOICE", "DUPLICATE_IN_ERP", "CREDIT_NOTE_ORIGINAL_UNKNOWN",
       "CREDIT_EXCEEDS_INVOICE", "INTERCOMPANY_TAX_NOT_PAYABLE"}
)  # fmt: skip
