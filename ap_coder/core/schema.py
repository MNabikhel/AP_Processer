"""Target output schema.

Two representations are kept side by side:

* ``build_json_schema`` produces the JSON Schema sent to Azure OpenAI with
  ``strict: true`` so the service itself guarantees the response shape.
* ``InvoiceCoding`` is the Pydantic mirror used to re-validate the response
  locally (dates, ranges) before anything downstream consumes it.

The original target fields are unchanged; Canadian sales tax adds the
province fields, supplier registration numbers, ``tax_lines`` (one per tax
type charged) and ``taxes_applied`` on each line item, with ``tax_status`` saying why a line carries no tax
(exempt, zero-rated, out of scope: decision D-64).
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

from .reference_data import UNASSIGNED, ReferenceData
from .tax_setup import OUTSIDE_CANADA, PLACE_OF_SUPPLY, PROVINCE_NAMES, PROVINCES, TAX_TYPES

SCHEMA_NAME = "ap_invoice_coding"

# Structured Outputs enum limits. Azure OpenAI documents at most 500 enum values across ALL enum
# properties of a schema (OpenAI's own limit is higher) and a cap on their total string length, so
# the budget is shared by every enum in the schema. Over budget, code lists fall back to free text
# plus local validation.
MAX_ENUM_VALUES_TOTAL = 500
MAX_ENUM_CHARS_TOTAL = 7_500

PROVINCE_VALUES = [*PROVINCES, OUTSIDE_CANADA, ""]
# Why a line carries no tax (only with no taxes on it): "" when it carries some, or nothing is said (D-64).
TAX_STATUSES = ["", "exempt", "zero_rated", "out_of_scope"]
# Enums that are always present: supplier/ship-to/tax-line provinces, three tax-type fields (a tax line's type, a
# line's taxes charged and those it is exempt from) and a line's tax status.
FIXED_ENUM_VALUES = 3 * len(PROVINCE_VALUES) + 3 * len(TAX_TYPES) + len(TAX_STATUSES)
FIXED_ENUM_CHARS = (
    3 * sum(len(p) for p in PROVINCE_VALUES) + 3 * sum(len(t) for t in TAX_TYPES) + sum(len(s) for s in TAX_STATUSES)
)


def _code_property(description: str, codes: list[str] | None) -> dict[str, Any]:
    prop: dict[str, Any] = {"type": "string", "description": description}
    if codes is not None:
        prop["enum"] = codes
    return prop


def plan_code_enums(gl_codes: list[str], cc_codes: list[str] | None) -> tuple[list[str] | None, list[str] | None]:
    """Decide which code lists can be enforced as enums within the shared budget.

    GL accounts get priority (they matter most); cost centers are enforced only if both fit.
    Returns the enum value lists (with ``UNASSIGNED``) or ``None`` for free text.
    """
    budget_n = MAX_ENUM_VALUES_TOTAL - FIXED_ENUM_VALUES
    budget_c = MAX_ENUM_CHARS_TOTAL - FIXED_ENUM_CHARS
    gl = [*gl_codes, UNASSIGNED]
    cc = [*cc_codes, UNASSIGNED] if cc_codes is not None else None

    def size(values: list[str] | None) -> tuple[int, int]:
        return (len(values), sum(len(v) for v in values)) if values else (0, 0)

    (gn, gc), (cn, cchars) = size(gl), size(cc)
    if gn + cn <= budget_n and gc + cchars <= budget_c:
        return gl, cc
    if gn <= budget_n and gc <= budget_c:
        return gl, None
    if cc is not None and cn <= budget_n and cchars <= budget_c:
        return None, cc
    return None, None


def line_gl_codes(reference: ReferenceData) -> list[str]:
    """GL codes an expense line may use: everything except accounts mapped to a tax type (and, with a chart of
    accounts imported, those never offered): ``ReferenceData.line_accounts``."""
    return reference.line_accounts()


# What a tax line's tax_type may be, as the chat model's instructions say it (``ai/prompts.py``, B-3150, B-3162)
TAX_TYPE_SAID = ("GST, HST, PST (incl. MB RST), QST, or OTHER for any other tax: a non-Canadian tax (US sales tax, "
                 "VAT) with an empty province, or BC's Municipal and Regional District Tax on a hotel bill with "
                 "province BC.")  # fmt: skip


def build_json_schema(reference: ReferenceData | None = None, *, constrain_codes: bool = True) -> dict[str, Any]:
    """Build the strict JSON Schema for the target output.

    When ``constrain_codes`` is set and reference data is supplied, the GL code
    and cost center fields become enums of the valid codes (plus
    ``UNASSIGNED``), so the model physically cannot invent an account. When no
    cost centers are configured the field is fixed to an empty string.
    """
    gl_codes = cc_codes = None
    cc_description = f"Cost center code from the Cost Center list, or {UNASSIGNED} if none fits."
    if reference is not None:
        if constrain_codes:
            cost_centers = reference.line_cost_centers()
            gl_codes, cc_codes = plan_code_enums(line_gl_codes(reference), cost_centers)
        if reference.cost_centers is None:
            cc_codes, cc_description = [""], "Cost centers are not configured: always an empty string."

    line_properties: dict[str, Any] = {
        "line_number": {"type": "integer", "description": "1-based position of the line on the invoice."},
        "description": {"type": "string", "description": "Line description as printed on the invoice."},
        "quantity": {"type": "number", "description": "Billed quantity. Use 1 if the invoice states none."},
        "unit_price": {"type": "number", "description": "Price per unit, excluding tax."},
        "amount": {"type": "number", "description": "Line net amount, excluding tax."},
        "predicted_gl_code": _code_property(
            f"Expense/asset GL account from the GL accounts list, or {UNASSIGNED} if none fits.", gl_codes
        ),
        "predicted_cost_center": _code_property(cc_description, cc_codes),
        "taxes_applied": {
            "type": "array",
            "description": "Sales taxes charged on this line (empty if exempt / zero-rated).",
            "items": {"type": "string", "enum": list(TAX_TYPES)},
        },
        "tax_exempt": {
            "type": "array",
            "description": "Taxes this line is exempt or zero-rated from while it may carry others (e.g. PST on a "
            "service in BC that carries GST), as the invoice shows it (a code, or the tax charged on other lines and "
            "not this one); empty otherwise.",
            "items": {"type": "string", "enum": list(TAX_TYPES)},
        },
        "tax_status": {
            "type": "string",
            "enum": TAX_STATUSES,
            "description": "Only when taxes_applied is empty: exempt, zero_rated or out_of_scope when the invoice says "
            "so for this line (a code or word printed beside it); otherwise an empty string.",
        },
        "reasoning_justification": {
            "type": "string",
            "description": "One or two sentences explaining the GL, cost center and tax determination.",
        },
    }
    tax_line_properties: dict[str, Any] = {
        "tax_type": {
            "type": "string",
            "enum": list(TAX_TYPES),
            "description": TAX_TYPE_SAID,
        },
        "province": {
            "type": "string",
            "enum": PROVINCE_VALUES,
            "description": "Province the tax belongs to (empty for GST).",
        },
        "rate": {"type": "number", "description": "Rate as a decimal fraction (13% -> 0.13, 9.975% -> 0.09975)."},
        "taxable_amount": {"type": "number", "description": "Amount the tax was calculated on, excluding tax."},
        "tax_amount": {"type": "number", "description": "Tax charged, as printed."},
    }

    properties: dict[str, Any] = {
        "vendor_name": {"type": "string", "description": "Legal or trading name of the supplier."},
        "invoice_number": {"type": "string", "description": "Supplier's invoice identifier."},
        "invoice_date": {"type": "string", "description": "Invoice issue date formatted YYYY-MM-DD."},
        "po_number": {
            "type": "string",
            "description": "Buyer's purchase order number as printed (PO #, Customer PO, Order Ref), empty if none.",
        },
        "payment_terms": {
            "type": "string",
            "description": "Payment terms as printed (e.g. Net 30, 2/10 Net 30, Due on receipt), empty if none.",
        },
        "due_date": {"type": "string", "description": "Due date printed on the invoice, YYYY-MM-DD; empty if none."},
        "currency": {"type": "string", "description": "ISO 4217 currency code, e.g. CAD, USD."},
        "supplier_province": {
            "type": "string",
            "enum": PROVINCE_VALUES,
            "description": "Province of the supplier's address; OUTSIDE_CANADA or empty if unknown.",
        },
        "ship_to_province": {
            "type": "string",
            "enum": PROVINCE_VALUES,
            "description": "Province where goods are delivered / services performed (bill-to if no ship-to).",
        },
        "gst_hst_registration_number": {
            "type": "string",
            "description": "Supplier GST/HST number as printed (e.g. 123456789 RT0001), empty if absent.",
        },
        "qst_registration_number": {
            "type": "string",
            "description": "Supplier QST number as printed (e.g. 1234567890 TQ0001), empty if absent.",
        },
        "pst_registration_number": {
            "type": "string",
            "description": "Supplier provincial sales tax number (BC PST, Manitoba RST, Saskatchewan PST) as printed "
            "after its label (e.g. PST-1234-5678), empty if absent.",
        },
        "original_invoice_number": {
            "type": "string",
            "description": "For a credit note: the number of the invoice it credits, as printed; empty otherwise.",
        },
        "remit_bank_account": {
            "type": "string",
            "description": "Bank account the supplier asks to be paid into, as printed (institution, transit and "
            "account numbers, or SWIFT/IBAN and account), empty if none.",
        },
        "subtotal": {"type": "number", "description": "Total before tax."},
        "tax_lines": {
            "type": "array",
            "description": "One entry per sales tax charged, as printed on the invoice.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": list(tax_line_properties),
                "properties": tax_line_properties,
            },
        },
        "tax_total": {"type": "number", "description": "Total tax charged (sum of tax_lines)."},
        "grand_total": {"type": "number", "description": "Amount due including tax."},
        "confidence_score": {
            "type": "number",
            "description": "Confidence 0.0-1.0 that the header fields are read right.",
        },
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": list(line_properties),
                "properties": line_properties,
            },
        },
    }
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


def response_format(schema: dict[str, Any]) -> dict[str, Any]:
    """Wrap a schema into the Chat Completions ``response_format`` payload."""
    return {
        "type": "json_schema",
        "json_schema": {"name": SCHEMA_NAME, "strict": True, "schema": schema},
    }


# Other ways a province is written: old postal abbreviations, short forms, French names (accents and dots dropped).
_PROVINCE_ALIASES = {
    **{name.upper(): code for code, name in PROVINCE_NAMES.items()},
    **{code: code for code in PROVINCES},
    "ALTA": "AB", "COLOMBIE BRITANNIQUE": "BC", "MAN": "MB", "NOUVEAU BRUNSWICK": "NB",
    "NF": "NL", "NFLD": "NL", "NEWFOUNDLAND": "NL", "LABRADOR": "NL", "TERRE NEUVE": "NL",
    "TERRE NEUVE ET LABRADOR": "NL", "NOUVELLE ECOSSE": "NS", "NWT": "NT", "TERRITOIRES DU NORD OUEST": "NT",
    "ONT": "ON", "PEI": "PE", "ILE DU PRINCE EDOUARD": "PE", "PQ": "QC", "QUE": "QC", "SASK": "SK",
    "YK": "YT", "YUKON TERRITORY": "YT",
}  # fmt: skip
_PROVINCE_TAILS = sorted(((alias.split(), code) for alias, code in _PROVINCE_ALIASES.items()), key=lambda a: -len(a[0]))
# Names, not abbreviations ("MAN", "QUE", "ONT" are words too), looked for anywhere when nothing else tells.
_PROVINCE_NAMED = [(words, code) for words, code in _PROVINCE_TAILS if len(" ".join(words)) >= 5]
_US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK "
    "OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR".split()
)
_US_NAMES = [
    name.split()
    for name in (
        "USA,US,UNITED STATES,UNITED STATES OF AMERICA,ALABAMA,ALASKA,ARIZONA,ARKANSAS,CALIFORNIA,COLORADO,"
        "CONNECTICUT,DELAWARE,FLORIDA,GEORGIA,HAWAII,IDAHO,ILLINOIS,INDIANA,IOWA,KANSAS,KENTUCKY,LOUISIANA,MAINE,"
        "MARYLAND,MASSACHUSETTS,MICHIGAN,MINNESOTA,MISSISSIPPI,MISSOURI,MONTANA,NEBRASKA,NEVADA,NEW HAMPSHIRE,"
        "NEW JERSEY,NEW MEXICO,NEW YORK,NORTH CAROLINA,NORTH DAKOTA,OHIO,OKLAHOMA,OREGON,PENNSYLVANIA,RHODE ISLAND,"
        "SOUTH CAROLINA,SOUTH DAKOTA,TENNESSEE,TEXAS,UTAH,VERMONT,VIRGINIA,WASHINGTON,WEST VIRGINIA,WISCONSIN,WYOMING"
    ).split(",")
]
# Countries Canadian businesses buy from, as an address ends with them ("London, UK", "Paris, France"): no
# province's name ends like one, so they are OUTSIDE_CANADA rather than an error the model is asked to fix.
_COUNTRY_NAMES = [
    name.split()
    for name in (
        "UK,UNITED KINGDOM,GREAT BRITAIN,ENGLAND,SCOTLAND,WALES,IRELAND,FRANCE,GERMANY,DEUTSCHLAND,ITALY,SPAIN,"
        "PORTUGAL,NETHERLANDS,BELGIUM,SWITZERLAND,AUSTRIA,SWEDEN,NORWAY,DENMARK,FINLAND,POLAND,MEXICO,BRAZIL,CHINA,"
        "HONG KONG,TAIWAN,JAPAN,KOREA,SOUTH KOREA,INDIA,SINGAPORE,AUSTRALIA,NEW ZEALAND,ISRAEL"
    ).split(",")
]


def _province_at_end(words: list[str]) -> str | None:
    """The province (or OUTSIDE_CANADA) an address ends with, ignoring postal/ZIP codes and the country."""
    words = [w for w in words if not any(c.isdigit() for c in w)]
    upper = [w.upper() for w in words]
    while upper and upper[-1] in ("CANADA", "CAN"):
        words, upper = words[:-1], upper[:-1]
    if not upper:
        return None
    if upper[-1] == "CA" and len(upper) > 1:  # "Toronto, ON, CA" is Canada; "Los Angeles, CA" is California
        before = _province_at_end(words[:-1])
        if before and before != OUTSIDE_CANADA:
            return before
    for tail, code in _PROVINCE_TAILS:
        if upper[-len(tail) :] == tail:
            return code
    # A state code as written in capitals ("Boston, MA"), so a trailing "or"/"in"/"me" is not read as a state.
    if upper[-1] in _US_STATES and (len(words) == 1 or words[-1].isupper()):
        return OUTSIDE_CANADA
    if any(upper[-len(tail) :] == tail for tail in _US_NAMES + _COUNTRY_NAMES):
        return OUTSIDE_CANADA
    return None


def province_named(text: str) -> str:
    """The province ``text`` is, spelled out or abbreviated and nothing else ("British Columbia", "Québec", "B.C.",
    "Sask.", "Colombie-Britannique"), or ""."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))
    return _PROVINCE_ALIASES.get(" ".join(plain.replace(".", "").replace("-", " ").upper().split()), "")


def province_code(value: str) -> str:
    """A province code from what a model wrote: "BC", "Vancouver, BC", "British Columbia", "Québec", "PEI", "Nfld".
    The province at the end of an address wins, so a street named after one ("500 Quebec St, Vancouver, BC",
    "1234 Rue Ontario Est, Montréal, QC") is not read as the province. A US state or ZIP is OUTSIDE_CANADA."""
    text = (value or "").strip()
    upper = text.upper()
    if upper in PROVINCE_VALUES:
        return upper
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).replace(".", "")
    if re.search(r"\boutside[\s_-]+canada\b", plain.lower()):
        return OUTSIDE_CANADA
    words = re.findall(r"[A-Za-z0-9]+", plain)
    found = _province_at_end(words)
    if found:
        return found
    # A province code standing alone somewhere else ("BC (Vancouver)"), as written in capitals.
    codes = {w for w in words if w in PROVINCES}
    if len(codes) == 1:
        return codes.pop()
    zip_code = re.search(r"\b\d{5}(?:-\d{4})?$", text)  # "Portland 97201": a US ZIP at the end
    if "US" in words or zip_code or re.search(r"\b(?:usa|united states)\b", plain.lower()):
        return OUTSIDE_CANADA
    # A province named anywhere, when only one is ("Quebec City", "Ontario Region", "Manitoba (RST)").
    upper_words = [w.upper() for w in words]
    named = {
        code
        for name, code in _PROVINCE_NAMED
        if any(upper_words[i : i + len(name)] == name for i in range(len(upper_words) - len(name) + 1))
    }
    if len(named) == 1:
        return named.pop()
    raise ValueError(f"province must be a Canadian province code, got {text!r}")


class TaxLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tax_type: str
    province: str = ""
    rate: float = Field(ge=0, le=1)
    taxable_amount: float
    tax_amount: float

    @field_validator("tax_type")
    @classmethod
    def _tax_type(cls, value: str) -> str:
        value = value.strip().upper()
        if value not in TAX_TYPES:
            raise ValueError(f"tax_type must be one of {TAX_TYPES}, got {value!r}")
        return value

    @field_validator("province")
    @classmethod
    def _province(cls, value: str) -> str:
        return province_code(value)


# What may decide a line's account (``LineItem.decided_by``'s "source", D-212): a fixed coding rule; this vendor's own
# approved lines; the supplier's coding (the journal of past invoices and its approvals); other vendors' lines like
# it; the words of an account's name; the chat model (a guess); a person on the review screen.
DECIDED_SOURCES = ("rule", "vendor", "supplier", "others", "words", "model", "person")
CANDIDATES_KEPT = 5  # accounts kept with a line left for a person...
CANDIDATES_MOST = 15  # ...and with a chart imported, the supplier's other business units of those, in all (D-226)
# Where a line's remark came from (``LineItem.remark_from``, D-213): the supplier's usual remark, the invoice's own
# line, the account's name, or a person who typed it.
REMARK_SOURCES = ("supplier", "invoice", "account", "person")


def decided(source: str, **evidence: Any) -> dict[str, Any]:
    """What decided a line's account, as the line keeps it (``LineItem.decided_by``): the one place that makes it.
    ``source``: one of ``DECIDED_SOURCES``; ``evidence``: what it went by, as plain values (a rule's ``rule_id``,
    the counts ``lines``, ``of`` and ``share``, the source it replaced as ``was``...); one that is None or blank is
    left out."""
    if source not in DECIDED_SOURCES:
        raise ValueError(f"a line's account is decided by one of {DECIDED_SOURCES}, not {source!r}")
    return {"source": source, **{k: v for k, v in evidence.items() if v is not None and v != ""}}


class LineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_number: int = Field(ge=1)
    description: str
    quantity: float
    unit_price: float
    amount: float
    predicted_gl_code: str
    predicted_cost_center: str = ""
    taxes_applied: list[str] = Field(default_factory=list)
    # The taxes the line is exempt or zero-rated from, tax by tax (D-64); None: stored before it existed, read as the
    # vendor meant it (InvoiceCoding fills it: line_tax.legacy_exempt).
    tax_exempt: list[str] | None = None
    tax_status: str = ""  # TAX_STATUSES: why a line with no taxes carries none (D-64)
    # The tax amounts printed on this line, tax by tax ({"GST": 12.50}); None: the invoice prints no tax for a line
    # (most print one total). The model is never asked for it (``build_json_schema`` leaves it out), and None is
    # left out of what is stored, so an invoice without it is stored as it always was. ``taxmath.line_taxes`` reads it.
    taxes_read: dict[str, float] | None = None
    reasoning_justification: str = ""
    # The accounts offered for a line left for a person, the likeliest first, ``CANDIDATES_KEPT`` at most (with a
    # chart, ``CANDIDATES_MOST``; D-212, D-226):
    # each {"account": the whole string, "business_unit", "code", "name", "reason": why, in plain words, "source":
    # where it came from; with the supplier's counts also "lines", "of" and "share"; "guess": True when nothing said
    # which business unit}. Left out of the stored coding when there are none.
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    # What decided the line's account (``decided``, D-212): {"source": one of ``DECIDED_SOURCES``, and what it went
    # by: "rule_id" and "rule", "lines" / "of" / "share", "similarity", "was"...}. Left out of the stored coding when
    # nothing is recorded (a line with no account, an invoice stored before).
    decided_by: dict[str, Any] = Field(default_factory=dict)
    # The remark AP keys with the line in JD Edwards, in its own short words ("May janitorial 410 Elm"; D-213), and
    # where it came from (``REMARK_SOURCES``; "person": typed on the review screen, never replaced by a suggestion).
    # JD Edwards keeps 30 characters (``coding/remark.py`` fits it). The model is never asked for either, and both
    # are left out of the stored coding when empty.
    remark: str = ""
    remark_from: str = ""
    # What JD Edwards requires of a line coded to an account whose posting edit code is L (its subledger, 8 characters,
    # and subledger type, 1) or U (its units), D-268: filled from the PO line, the supplier's past coding or the line's
    # quantity (``coding/posting_edits.fill``), else typed on the review screen. The model is never asked for them, and
    # they are left out of the stored coding when empty.
    subledger: str = ""
    subledger_type: str = ""
    units: float | None = None
    # The fields left out of the stored coding while they say nothing (``_without_empty``).
    OPTIONAL: ClassVar[tuple[str, ...]] = ("taxes_read", "candidates", "decided_by", "remark", "remark_from",
                                           "subledger", "subledger_type", "units")  # fmt: skip

    @field_validator("candidates")
    @classmethod
    def _few_candidates(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return value[:CANDIDATES_MOST]

    @field_validator("decided_by")
    @classmethod
    def _decided_source(cls, value: dict[str, Any]) -> dict[str, Any]:
        if value and value.get("source") not in DECIDED_SOURCES:
            raise ValueError(f"decided_by's source must be one of {DECIDED_SOURCES}, got {value.get('source')!r}")
        return value

    @field_validator("subledger", "subledger_type", mode="before")
    @classmethod
    def _ledger_code(cls, value: Any) -> str:
        return " ".join(str(value or "").split()).upper()

    @field_validator("remark_from")
    @classmethod
    def _remark_source(cls, value: str) -> str:
        if value and value not in REMARK_SOURCES:
            raise ValueError(f"remark_from must be one of {REMARK_SOURCES}, got {value!r}")
        return value

    @field_validator("taxes_read", mode="before")
    @classmethod
    def _taxes_read(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        out = {str(k).strip().upper(): v for k, v in value.items()}
        if unknown := [k for k in out if k not in TAX_TYPES]:
            raise ValueError(f"taxes_read entries must be one of {TAX_TYPES}, got {unknown[0]!r}")
        return {t: out[t] for t in TAX_TYPES if t in out}

    @model_serializer(mode="wrap")
    def _without_empty(self, handler: Any) -> dict[str, Any]:
        # A line stored before these fields existed, or one they say nothing about, is stored as it always was: each
        # of these keys is there only when it says something. ONE serializer for the class: a second one would
        # replace the first, not join it (``OPTIONAL``: add a later field there).
        data = handler(self)
        for name in self.OPTIONAL:
            if data.get(name) is None or (name != "taxes_read" and not data[name]):
                data.pop(name, None)
        return data

    @field_validator("taxes_applied")
    @classmethod
    def _taxes(cls, value: list[str]) -> list[str]:
        out = []
        for v in value:
            v = v.strip().upper()
            if v not in TAX_TYPES:
                raise ValueError(f"taxes_applied entries must be one of {TAX_TYPES}, got {v!r}")
            if v not in out:
                out.append(v)
        return out

    @field_validator("tax_exempt")
    @classmethod
    def _exempt(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        out = []
        for v in value:
            v = v.strip().upper()
            if v not in TAX_TYPES:
                raise ValueError(f"tax_exempt entries must be one of {TAX_TYPES}, got {v!r}")
            if v not in out:
                out.append(v)
        return [t for t in TAX_TYPES if t in out]

    @field_validator("tax_status", mode="before")
    @classmethod
    def _tax_status(cls, value: Any) -> str:
        text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
        text = {"zero": "zero_rated", "zerorated": "zero_rated", "out": "out_of_scope"}.get(text, text)
        if text not in TAX_STATUSES:
            raise ValueError(f"tax_status must be one of {TAX_STATUSES}, got {value!r}")
        return text

    @model_validator(mode="after")
    def _status_only_without_taxes(self) -> LineItem:
        # A line that carries a tax is taxed: a status saying why it carries none means nothing there, and is dropped
        # (the taxes are what was charged; a reader or the chat model may send both).
        if self.taxes_applied and self.tax_status:
            self.tax_status = ""
        if self.tax_exempt:  # a tax charged is not exempt; a status says it for every tax
            self.tax_exempt = [] if self.tax_status else [t for t in self.tax_exempt if t not in self.taxes_applied]
        return self


# The tax registration numbers filled from the vendor list, not printed on the invoice (the review screen, D-65): a list
# of field names stored beside the coding, like the place of supply worked out.
FROM_VENDOR_LIST = "tax_numbers_from_vendor_list"
# A company not checked for Canadian tax (a US one, D-267): its voucher's tax area and where it came from, worked out
# beside the coding ({"tax_area", "from"}: ``coding/companies.voucher_tax``) for the JD Edwards voucher.
COMPANY_TAX = "company_tax"
# A progress billing's amounts as printed (D-274: the work this period, before and to date, the holdback, the amount
# due; ``capture.reader.progress``), read off its page when it came in and kept beside the coding, for its voucher's
# retained amounts.
PROGRESS_BILLING = "progress_billing"
# A PO-matched voucher's Voucher Match rows as matched when it was approved (D-284: ``coding/po.py`` ``kept_match``),
# kept beside the coding so that its keying sheet and Z-files key them each time, whatever the purchase orders loaded
# since; absent when they could not be made then.
VOUCHER_MATCH = "voucher_match"
WORKED_OUT = (PLACE_OF_SUPPLY, FROM_VENDOR_LIST, COMPANY_TAX, PROGRESS_BILLING, VOUCHER_MATCH)


def as_read(final: dict[str, Any], proposed: dict[str, Any]) -> dict[str, Any]:
    """``final`` with each tax number filled from the vendor list (``FROM_VENDOR_LIST``, only numbers the reviewer
    left as filled) put back as ``proposed`` had it: what was read, for learning and for counting edits. Such a
    number is no correction of the reading (D-65, B-681)."""
    # only a number the reading left blank: one read and replaced is a correction (B-688)
    filled = [f for f in final.get(FROM_VENDOR_LIST) or [] if isinstance(f, str) and not proposed.get(f)]
    if not filled:
        return final
    return {**final, **{f: proposed.get(f, "") for f in filled}}


class InvoiceCoding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor_name: str
    invoice_number: str
    invoice_date: str
    po_number: str = ""
    payment_terms: str = ""
    due_date: str = ""
    currency: str
    supplier_province: str = ""
    ship_to_province: str = ""
    gst_hst_registration_number: str = ""
    qst_registration_number: str = ""
    pst_registration_number: str = ""
    original_invoice_number: str = ""
    remit_bank_account: str = ""  # the vendor's banking details as printed: evidence for the fraud check, never paid to
    pay_from_account: str = ""  # the code of OUR bank account it is paid from (coding/banks.py, D-66)
    # The JD Edwards company it is ours under ("00210"), with several companies (D-267): AP Coder's answer
    # (``coding/company.py``) or a person's pick; "" when none is decided (one company: always).
    company: str = ""
    # How it was decided (``companies.PICKED``: a person, kept; else AP Coder's rule, "po", "name", "history",
    # "business unit", decided again at each check): "" with none, or a company kept before this was (AP Coder's).
    company_how: str = ""
    subtotal: float
    tax_lines: list[TaxLine] = Field(default_factory=list)
    tax_total: float
    grand_total: float
    confidence_score: float = Field(ge=0, le=1)
    line_items: list[LineItem]

    @model_validator(mode="before")
    @classmethod
    def _drop_worked_out(cls, data: Any) -> Any:
        # A stored invoice keeps the place of supply worked out when no ship-to is printed beside the coding
        # (pipeline.finalise_coding); it is worked out again from the lines each time, so it is dropped here.
        # Likewise the tax numbers the review screen filled from the vendor list (D-65): kept beside the coding.
        if isinstance(data, dict) and any(k in data for k in WORKED_OUT):
            data = {k: v for k, v in data.items() if k not in WORKED_OUT}
        return data

    @model_validator(mode="after")
    def _fill_exempt(self) -> InvoiceCoding:
        # An invoice stored before tax_exempt existed: read as the vendor meant it (line_tax.legacy_exempt, D-64).
        if any(li.tax_exempt is None for li in self.line_items):
            from ..coding.line_tax import fill_exempt

            self.line_items = fill_exempt(self.line_items, self.tax_lines)
        return self

    @field_validator("invoice_date")
    @classmethod
    def _iso_date(cls, value: str) -> str:
        try:
            dt.date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"invoice_date must be YYYY-MM-DD, got {value!r}") from exc
        if len(value) != 10:
            raise ValueError(f"invoice_date must be YYYY-MM-DD, got {value!r}")
        return value

    @field_validator("due_date")
    @classmethod
    def _due_date(cls, value: str) -> str:
        value = (value or "").strip()
        if value:
            try:
                dt.date.fromisoformat(value)
            except ValueError as exc:
                raise ValueError(f"due_date must be YYYY-MM-DD (or empty), got {value!r}") from exc
            if len(value) != 10:
                raise ValueError(f"due_date must be YYYY-MM-DD (or empty), got {value!r}")
        return value

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("supplier_province", "ship_to_province")
    @classmethod
    def _provinces(cls, value: str) -> str:
        return province_code(value)

    def to_output(self) -> dict[str, Any]:
        """The target schema; ``pay_from_account`` and ``company`` (with how it was decided) only when one is chosen
        (they are ours, not read from the invoice: an invoice coded without bank accounts or several companies keeps
        the target schema exactly, D-66, D-267)."""
        out = self.model_dump()
        for name in ("pay_from_account", "company"):  # (ours, only when chosen: D-66, D-267)
            if not out.get(name):
                out.pop(name, None)
        if not out.get("company") or not out.get("company_how"):  # (how it was decided: with a company, D-286)
            out.pop("company_how", None)
        return out
