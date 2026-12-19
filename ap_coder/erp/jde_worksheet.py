"""The JD Edwards settings worksheet: one Excel file AP sends the JDE team, and AP Coder reads back.

``build(settings, gl_accounts, vendors)`` writes a workbook with every question AP Coder needs answered before the
first live load (the open questions of ``docs/JDE_E1.md``), what AP Coder uses now, and a column for the answer:

* **Questions**: company, document types, batch and user, amounts, line numbering, dates, PO path, currencies, and
  the questions that are not settings (the R04110ZA version, its duplicate edit, how the AAIs post tax ...), whose
  answers are kept with the settings so nothing the JDE team wrote is lost; one asked only while an answer can
  change a setting, a hold or what a person does, and the newer ones say why it matters, what AP Coder does until it
  is answered and what it decides (``RETIRED``: those taken off);
* **Tax areas**: province → tax area (VLTXA1) and explanation code (VLEXR1);
* **Account mapping**: each AP Coder GL account (and cost centre) → business unit, object, subsidiary, subledger;
* **Suppliers**: each vendor → its JDE address number (AN8).

``read(content, settings)`` applies the answers to a copy of the settings and says what changed and what could not
be used (a value of the wrong form is reported, never guessed). A blank answer keeps what AP Coder has.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any

from ..coding.tax import OUTSIDE_CANADA, PROVINCES, province_label
from ..core.memory import vendor_key
from ..core.safe import neutralise_sheet
from ..intake import triage
from . import jde_accounts, jde_settings, jde_voucher
from .jde_formats import _norm

TEXT, BOOL, CHOICE, LIST, EXTRAS, INFO = "text", "bool", "choice", "list", "extras", "info"


@dataclass(frozen=True)
class Question:
    id: str  # a JdeSettings field, or an "info:" question that is not a setting
    topic: str
    question: str
    jde_field: str = ""
    kind: str = TEXT
    choices: dict[str, str] = field(default_factory=dict)
    width: int = 0  # most characters allowed (0: no limit)


QUESTIONS = [
    Question("company", "Company", "Which company number do AP Coder's vouchers belong to?", "VLCO / VNCO", width=5),
    Question(
        "header_bu", "Company", "Which business unit goes on the voucher header (blank if none)?", "VLMCU", width=12
    ),
    Question(
        "default_bu",
        "Company",
        "Default business unit for G/L lines with no cost centre mapped (the tax lines too)?",
        "VNMCU",
        width=12,
    ),
    Question(
        "bu_from_cost_center",
        "Company",
        "Is a line's business unit its AP Coder cost centre? (yes / no)",
        "VNMCU",
        BOOL,
    ),
    Question(
        "po_company",
        "Company",
        "Company of the purchase orders, if different (blank: the company above)",
        "VLPKCO",
        width=5,
    ),
    Question(
        "document_type",
        "Document types",
        "Document type for imported vouchers (PV, or a custom one)?",
        "VLDCT",
        width=2,
    ),
    Question(
        "credit_document_type",
        "Document types",
        "Document type for credit notes (blank: the type above, with negative amounts)?",
        "VLDCT",
        width=2,
    ),
    Question(
        "progress_document_type",
        "Document types",
        "Which document type does Voucher Match (P4314) give a subcontract's progress billing? (blank: the document "
        "type above)",
        "VLDCT / VNDCT",
        width=2,
    ),
    Question(
        "info:p0400047",
        "Document types",
        "Which P0400047 version does R04110ZA run with? (Its processing options set defaults and edits.)",
        "R04110ZA",
        INFO,
    ),
    Question(
        "info:tax_recalc",
        "Document types",
        "Does that version recalculate tax, or take the tax amounts AP Coder sends?",
        "P0400047",
        INFO,
    ),
    Question(
        "info:duplicate_edit",
        "Document types",
        "Invoice Number Editing in the Accounts Payable constants (a constant, not a processing option): H (a hard "
        "error, voided vouchers left out), I (a hard error, voided vouchers counted), Y (a warning, voided vouchers "
        "left out), Z (a warning, voided vouchers counted) or N (no check)? Does R04110ZA apply it to the batch's "
        "vouchers?",
        "F0009",
        INFO,
    ),
    Question(
        "batch_prefix",
        "Batch",
        "Prefix for batch numbers (the batch is prefix + AP Coder's batch number)?",
        "VLEDBT",
        width=9,
    ),
    Question("user", "Batch", "User ID the batches are loaded and R04110ZA run for?", "VLEDUS", width=10),
    Question(
        "info:batch_size", "Batch", "Should a batch be limited in size (how many vouchers at most)?", "VLEDBT", INFO
    ),
    Question(
        "amount_mode",
        "Amounts",
        "Code the tax to G/L accounts (each tax on its own G/L line, E1 computes none), send the gross amount only "
        "(E1 calculates the tax), or the taxable / tax amounts printed on the invoice?",
        "VLAG or VLATXA / VLSTAM",
        CHOICE,
        jde_settings.AMOUNT_MODES,
    ),
    Question(
        "info:gl_code_e",
        "Amounts",
        "With the tax coded to G/L accounts: does R04110ZA, with code E and no tax area, post our G/L lines as sent "
        "(the tax lines to the tax accounts) and work out no tax of its own? Or should VLEXR1 be blank?",
        "VLEXR1 / VLTXA1",
        INFO,
    ),
    Question(
        "decimals",
        "Amounts",
        "Are amounts loaded with implied decimals (5.50 as 550) or a decimal point?",
        "all amounts",
        CHOICE,
        jde_settings.DECIMAL_MODES,
    ),
    Question(
        "line_numbering",
        "Amounts",
        "How are G/L lines numbered under the pay item?",
        "VNEDLN",
        CHOICE,
        jde_settings.LINE_NUMBERING,
    ),
    Question(
        "info:edln_decimals",
        "Amounts",
        "Line numbers are written 1, 2, 3; E1 shows EDLN with display decimals: does your load read 1 as line 1, "
        "or as 0.001 (a direct table load may need 1000)?",
        "VLEDLN / VNEDLN",
        INFO,
    ),
    Question(
        "dist_tax_columns",
        "Amounts",
        "Should the G/L lines carry the tax area and code too? (yes / no)",
        "VNTXA1 / VNEXR1",
        BOOL,
    ),
    Question(
        "account_mode",
        "Accounts",
        "Is the account sent as one field (BU.Object.Subsidiary) or as separate columns?",
        "VNANI or VNMCU / VNOBJ / VNSUB",
        CHOICE,
        jde_settings.ACCOUNT_MODES,
    ),
    Question(
        "use_default_rule",
        "Accounts",
        "For a GL account not in the Account mapping sheet, use BU = cost centre and object = GL code? (yes / no)",
        "VNANI",
        BOOL,
    ),
    Question(
        "info:bu_justified",
        "Accounts",
        "Must business units be right-justified in 12 characters for your load method?",
        "VNMCU",
        INFO,
    ),
    Question(
        "info:aai",
        "Tax",
        "How do Accounts Payable's tax AAIs post GST, HST, QST and PST (PT followed by each authority's G/L offset for "
        "a voucher's GST, HST and QST; PT alone for a use tax), in particular for codes C and B? Is a voucher's use "
        "tax credited to the voucher company's own PT, else company 00000's?",
        "AAIs",
        INFO,
    ),
    Question(
        "info:tax_codes_balance",
        "Tax",
        "Run one voucher each of code C, code B (on a tax area that holds the PST) and code U through R04110ZA in "
        "proof mode, with the G/L lines as AP Coder sends them (C: the goods and the PST; B and U: the goods and the "
        "use tax). Does each balance, with no tax line added by the program? In P0411, once a B or U voucher's goods "
        "lines are keyed, is an amount left to distribute (the use tax), or has the screen added it?",
        "VLEXR1 / F0911Z1",
        INFO,
    ),
    Question(
        "info:two_tax_area",
        "Tax",
        "With a tax amount typed under code V (or C) on a tax area that holds two taxes (GST and PST, or GST and QST), "
        "does JD Edwards share the amount out between the area's tax lines?",
        "VLSTAM / VLTXA1",
        INFO,
    ),
    Question(
        "info:nrta",
        "Tax",
        "A voucher on a tax area with a VAT Expense line (meals), with the share not recoverable given: does R04110ZA "
        "keep it, or work it out again? Left blank: does it fill it from the tax area? When it takes half of an odd "
        "tax, does it round the half cent up, down or to even?",
        "VLNRTA",
        INFO,
    ),
    Question(
        "info:blank_gross",
        "Tax",
        "A voucher of code V, C or E sent with the gross amount left blank and the taxable, non-taxable and tax "
        "amounts given: does R04110ZA work the gross out as all three added up, the tax amount included? (Oracle's "
        "page names only the taxable and non-taxable amounts.)",
        "VLAG / VLSTAM",
        INFO,
    ),
    Question(
        "info:credit_tax_rate",
        "Tax",
        "Does Voucher Entry (P0411) work a credit memo's tax out from its tax area's rate on its Service/Tax date, as "
        "it does an invoice's, or take the tax as keyed? Until we know, AP Coder does not check a credit's tax against "
        "its tax area's rate.",
        "VLDSVJ / VLTXA1",
        INFO,
    ),
    Question(
        "info:tax_tolerance",
        "Tax",
        "What are the tax tolerances in Tax Rules (P0022) for company 00000 and for each company AP Coder keys "
        "vouchers for, and is a voucher over them a warning or an error that stops it? Why: a tax amount sent other "
        "than the one JD Edwards works out passes only within them (a meals half under V among them). Until answered, "
        "AP Coder checks the tax against its area's rate itself, holding or warning on a voucher off it, whatever the "
        "tolerance. It decides whether such a voucher may be keyed as it is.",
        "P0022",
        INFO,
    ),
    Question(
        "info:service_date",
        "Tax",
        "When the Service/Tax date is left blank in P0411, does JD Edwards fill it from the invoice date or the G/L "
        "date?",
        "VLDSVJ",
        INFO,
    ),
    Question(
        "info:b_pst_rate",
        "Tax",
        "Under code B on a tax area that holds the GST and the PST, does R04110ZA (or P0411) accrue the PST at the "
        "area's own F4008 rate, or take the tax amount sent? Why: AP Coder works the PST out at the law's rate. Until "
        "answered, with JD Edwards' tax areas loaded, a code B voucher on an area whose PST rate is not the law's "
        "that day is held to key by hand. It decides whether that hold is needed.",
        "VLEXR1 / F4008",
        INFO,
    ),
    Question(
        "info:tax_area_marks",
        "Tax",
        "Does your F4008 export ever write a VAT Expense flag other than R or blank (such as N) for a line, or a mark "
        "on line 1 or 2? Why: Oracle names R (not recoverable) and blank, on lines 3 to 5 only; AP Coder reads R, Y "
        "and 1 as a mark and blank as none. Until answered, an area with any other value, or a mark on line 1 or 2, "
        "is kept unread, never offered, and a voucher on it is held to key by hand. It decides whether such a value "
        "can be read, and as what.",
        "F4008 TT1 to TT5",
        INFO,
    ),
    Question(
        "self_assessed_code",
        "Tax",
        "Explanation code for self-assessed PST (supplier charged GST only)?",
        "VLEXR1",
        width=2,
    ),
    Question(
        "info:offered_tax_area",
        "Tax",
        "When AP keys a voucher in Voucher Entry (P0411), JD Edwards offers the business unit's tax area (F0006), else "
        "the supplier's (F0401), and the supplier's explanation code. Does AP keep what is offered, or key the area "
        "and code of the invoice's province of supply? Why: AP Coder keys the province of supply's area and code "
        "(the Tax areas sheet). Until answered, the keying sheet says under a voucher what JD Edwards will offer when "
        "it is not what is keyed. It decides whether AP types over what is offered.",
        "VLTXA1 / VLEXR1",
        INFO,
    ),
    Question("exempt_code", "Tax", "Explanation code when no tax is charged?", "VLEXR1", width=2),
    Question("gl_date", "Dates", "Which date is the G/L date?", "VLDGJ", CHOICE, jde_settings.GL_DATES),
    Question(
        "send_due_date",
        "Dates",
        "Send the due date printed on the invoice? (no: E1 calculates it from the terms; none is sent with the due "
        "date from the supplier's own terms, Settings → Review)",
        "VLDDJ",
        BOOL,
    ),
    Question(
        "payment_terms_code",
        "Payment",
        "Payment terms code for terms not in AP Coder's terms table (blank: E1 takes the supplier's terms)?",
        "VLPTC",
        width=3,
    ),
    Question(
        "intercompany_terms_code",
        "Payment",
        "Payment terms code for the vouchers of the companies of the group, whatever their invoices print (blank: "
        "their terms as any supplier's)?",
        "VLPTC",
        width=3,
    ),
    Question(
        "info:prox_terms",
        "Payment",
        "Payment terms with a proximate month of 0: when the invoice is dated after that day of the month, is it due "
        "that day of the next month?",
        "F0014",
        INFO,
    ),
    Question(
        "info:terms_no_due_date",
        "Payment",
        "When a voucher is sent with a payment terms code, should its due date be left blank so E1 works it out from "
        "the code, rather than sent as printed on the invoice?",
        "VLPTC / VLDDJ",
        INFO,
    ),
    Question("pay_status", "Payment", "Pay status of new vouchers (e.g. A approved, H held)?", "VLPST", width=1),
    Question(
        "info:glc_blank",
        "Payment",
        "With VLGLC blank, does R04110ZA take the supplier's G/L offset from the supplier master (F0401)?",
        "VLGLC",
        INFO,
    ),
    Question(
        "send_gl_offset",
        "Payment",
        "Send each supplier's own G/L offset class in VLGLC? (yes if R04110ZA does not take it from the supplier "
        "master itself)",
        "VLGLC",
        BOOL,
    ),
    Question(
        "info:category_07",
        "Payment",
        "With category code 07 not sent, does R04110ZA take it from the supplier, so vouchers loaded from the batch "
        "files reach the T5018 report (R04614)?",
        "VLAC07",
        INFO,
    ),
    Question(
        "po_matched",
        "Purchase orders",
        "Do PO-matched vouchers come in through the Z-tables? (yes / no)",
        "F0411Z1",
        BOOL,
    ),
    Question(
        "send_po_reference",
        "Purchase orders",
        "Send the PO number on vouchers that are not matched? (yes / no)",
        "VLPO",
        BOOL,
    ),
    Question("po_document_type", "Purchase orders", "Purchase order document type?", "VLPDCT", width=2),
    Question(
        "po_extra_columns",
        "Purchase orders",
        "Extra columns and values for PO-matched pay items (e.g. VLATFLG=1, VLPSTE=)",
        "F0411Z1",
        EXTRAS,
    ),
    Question(
        "info:retainage_types",
        "Purchase orders",
        "Which order types besides OS hold back retainage? Is an order header's retainage percent always filled when "
        "its retainage flag is Y?",
        "DCTO / F4301",
        INFO,
    ),
    Question(
        "info:holdback_release_type",
        "Purchase orders",
        "Which document type does Voucher Match (P4314) give the release of a subcontract's holdback: the progress "
        "billing's or another?",
        "DCT / P4314",
        INFO,
    ),
    Question(
        "po_closed_statuses",
        "Purchase orders",
        "Which last statuses close a PO line, besides a next status of 999 (your order activity rules, UDC 40/AT)? "
        "List every one, JD Edwards' own 980 (cancelled) too if you use it: your answer replaces the whole list AP "
        "Coder uses now ({now}), so a list of only your extra codes drops the others.",
        "F4311 LTTR",
        LIST,
    ),
    Question(
        "po_approval_statuses",
        "Purchase orders",
        "Which next statuses mean a PO line waits for an approval (your order activity rules, UDC 40/AT)?",
        "F4311 NXTR",
        LIST,
    ),
    Question(
        "info:text_line_types",
        "Purchase orders",
        "Besides T, which line types have the Text Line flag set to Y?",
        "F40205 LFTXYN",
        INFO,
    ),
    Question(
        "info:receipt_reversal",
        "Purchase orders",
        "If you receive purchase orders (3-way): on a receipt reversal (F43121 match type 4), are its quantity and "
        "amount negative, and does the receipt's own row (match type 1) stay as it was? On a line received by amount, "
        "is the quantity 0 or blank, and is the amount always filled? Is the foreign received amount (FREC) in the "
        "export? (Matching vouchers to PO lines alone, 2-way, there are no receipts: skip this.)",
        "F43121",
        INFO,
    ),
    Question(
        "info:receipt_titles",
        "Purchase orders",
        'Does your report tool title F43121\'s received amount and dates "Amount - Received", "Date - Received" '
        'and "Date - Updated"? (AP Coder reads them by field name either way.)',
        "F43121",
        INFO,
    ),
    Question(
        "info:po_path",
        "Purchase orders",
        "How are PO invoices matched to their orders (to receipts, or to PO lines alone): by hand in E1, a custom "
        "program reading a match file, or an orchestration? With a match file, should the order's own rows carry "
        "suffix 000 in SFXO (AP Coder leaves it blank)?",
        "P4314",
        INFO,
    ),
    Question(
        "po_match_to",
        "Purchase orders",
        "Are vouchers matched to receipts (3-way: formal receiving, F43121 holds a row of each receipt) or to PO lines "
        "alone (2-way: no receipt, only the voucher's match is written)?",
        "P4314 / F43121",
        CHOICE,
        jde_settings.PO_MATCH_TO,
    ),
    Question(
        "info:match_reversal",
        "Purchase orders",
        "When a voucher's match to a PO line or receipt is reversed, how does F43121 show it: the match row's type "
        "changed from 2 to 3, a new reversing row of type 3, or both? Why: Oracle's pages name types 2 and 3 but not "
        "how a reversal is written. Until answered, AP Coder reads no voucher match from F43121: what a line received "
        "is its receipts less their reversals (types 1 and 4), what it billed is counted from the invoices on it. It "
        "decides whether F43121's matches can be read for what a line billed, a reversed one taken off, and whether "
        "a refresh by Date Updated shows a reversal.",
        "F43121 MATC",
        INFO,
    ),
    Question(
        "info:charge_not_on_order",
        "Purchase orders",
        "On a voucher matched to its order, where does a charge that is not on the order go (freight, a fee): to "
        "which account, and how is it keyed or loaded? The match file has no account column.",
        "P4314 / F0411Z1T",
        INFO,
    ),
    Question(
        "info:revised_vouchers",
        "Vouchers already entered",
        "A posted voucher whose gross is changed: does its own A/P ledger row keep the old gross (the PE row the "
        "change) or take the new one, and is the adjusting document type ever set on its extension-0 row? (AP Coder "
        "adds a voucher's rows up, and takes its own rows alone when that would turn the gross to the other sign or "
        "to 0.00.) Which code does the Void Flag hold on a voided voucher, and what does the export write for one not "
        "voided? (AP Coder takes blank, N, 0, NO and FALSE as not voided and any other mark as voided, and a list "
        "whose vouchers read mostly as voided is said before it loads; without the column, a pay item whose rows "
        "add up to 0.00 is voided.)",
        "RPAG / RPDCTA / RPVOD",
        INFO,
    ),
    Question(
        "info:void_re",
        "Vouchers already entered",
        "Do all of a voided voucher's G/L rows (the original and the reversal) carry RE = V?",
        "F0911 GLRE",
        INFO,
    ),
    Question(
        "info:refresh_rows",
        "Vouchers already entered",
        "When a refresh is pulled by Date Updated, does it hold every pay item of a voucher changed since that date "
        "and every G/L line of a changed document, or only the rows that changed? (AP Coder merges a refresh by pay "
        "item and line number, so either is kept right when the pull has the pay item extension and line number "
        "columns; without them, only a refresh of every row of a changed voucher or document is.)",
        "F0411 RPUPMJ / F0911 GLUPMJ",
        INFO,
    ),
    Question(
        "info:date_updated",
        "Vouchers already entered",
        "Is a row's Date Updated set on every change of it, by every program and process that writes the table? Why: "
        "a refresh by Date Updated misses a row changed without it. Until answered, AP Coder takes a refresh as "
        "holding every row changed since, and only a whole pull loaded with replace shows what it missed or what was "
        "deleted. It decides how often the tables are to be pulled whole.",
        "UPMJ",
        INFO,
    ),
    Question(
        "info:csv_encoding",
        "Vouchers already entered",
        "Which character encoding does the export write a CSV in: UTF-8, UTF-16 or Windows-1252 (ANSI), or another? "
        "Why: a supplier's or an account's name with an accent (é, ç) reads wrong in another. Until answered, AP Coder "
        "takes UTF-16 by its mark, else UTF-8, else Windows-1252, told from the file's start. It decides whether the "
        "export's encoding is to be changed to one of those.",
        "CSV",
        INFO,
    ),
    Question(
        "info:date_format",
        "Vouchers already entered",
        "Which date format does the export write into a CSV: year-month-day, day first, month first, or E1's Julian "
        "(CYYDDD)? (A file whose dates cannot show their order, all on days 1 to 12, is read in the order that "
        "table's earlier pulls showed; else as chosen in Dates on the JD Edwards files page or with jde import "
        "--dates; else as before: the G/L lines month first, the voucher list's dates kept as written. Each load "
        "says which. Your answer is the Dates choice to make.)",
        "F0411 / F0911",
        INFO,
    ),
    Question(
        "info:pull_numbers",
        "Vouchers already entered",
        "Does the export write each number as E1's screens show it (a 5% tax rate as 5.000, PO line 1 as 1.000, "
        "$1,234.56 as 1234.56) or as the table stores it, without its decimal point (5000, 1000, 123456)? AP Coder "
        "expects the first; it reads whole-thousand line numbers and tax rates over 100 the second way and says so, "
        "and only warns on amounts.",
        "F4008 TXR1-5 / F4311 LNID / amounts",
        INFO,
    ),
    Question(
        "info:doc_numbers_by_year",
        "Vouchers already entered",
        "Are voucher numbers given by Next Numbers by company and fiscal year, so that the same company, document type "
        "and number can come back in a later year?",
        "F0411 DOC",
        INFO,
    ),
    Question(
        "info:offset_gl_date",
        "Vouchers already entered",
        "When a voucher's pay items have different G/L dates, does the post (R09801) write each pay item's A/P offset "
        "on that pay item's own G/L date? Why: AP Coder reads a voucher's G/L lines of one G/L date as one document. "
        "Until answered, one that does not add up to nothing (its offset on another date) is kept and marked, never "
        "learned from. It decides whether such vouchers' coding can be learned.",
        "F0911 DGJ",
        INFO,
    ),
    Question(
        "info:ais_supplier",
        "Set-up",
        "Can the suppliers' orchestration (AIS) return the person/corporation code (F0101 TAXC) and the search type "
        "(AT1)?",
        "AIS",
        INFO,
    ),
    Question(
        "info:taxc_codes",
        "Set-up",
        "Is the person/corporation code checked against UDC H00/TA, and which codes did you add to Oracle's C, N, P "
        "and 1 to 5?",
        "F0101 TAXC",
        INFO,
    ),
    Question(
        "info:search_types",
        "Set-up",
        "Which search types (UDC 01/ST) are never paid as suppliers besides E, which mean a retired supplier, and "
        "which search types or G/L offset classes mark the companies of your group?",
        "F0101 AT1 / F0401 APC",
        INFO,
    ),
    Question(
        "info:posting_edits",
        "Set-up",
        "Besides blank, which posting edit codes (UDC H00/PE) may AP post to?",
        "F0901 PEC",
        INFO,
    ),
    Question(
        "info:fiscal_titles",
        "Set-up",
        "What are the field names of F0010's A/P current period and A/P fiscal year start, and the titles your report "
        "tool gives them and F0008's D01J to D14J?",
        "F0010 / F0008",
        INFO,
    ),
    Question("domestic_currency", "Currency", "Domestic currency?", "VLCRCD", width=3),
    Question("currencies", "Currency", "Currencies AP Coder may send (comma-separated)?", "VLCRCD", LIST),
    Question(
        "info:exchange_rates",
        "Currency",
        "Exchange rates: from E1's table (VLCRR blank) or the rate AP Coder has?",
        "VLCRR",
        INFO,
    ),
]
BY_ID = {q.id: q for q in QUESTIONS}
# Questions taken off because no answer changes anything now (B-3364): never an id again, for another meaning; an
# older worksheet's answer to one is kept with the others, shown by the question it answered (B-3366). Whether a pull's
# parts are sorted (read in any order since B-3272, B-3298); how F4008 writes its dates (Julian, any order and a blank
# as 0 all read, a row whose date does not read said); which fields lines 4 and 5's flags are (all five read: B-3373,
# B-3425)
RETIRED = {
    "info:pull_order": "Are the CSV parts of a large export sorted by the table's key (F0411: company, document type, "
    "document; F0911: the same and the G/L date)? What part size and file names does the export use? (No longer "
    "asked: the parts are read in any order.)",
    "info:tax_area_dates": "Does your export write F4008's effective and expiry dates as E1's Julian dates (CYYDDD), "
    "and a blank date as 0? (No longer asked: every way is read.)",
    "info:tax_area_lines": "In your release, are F4008's VAT Expense lines 4 and 5 the fields TT4 and TT5 (Oracle "
    "names TT3 for line 3)? (No longer asked: the flags of all five lines are read under their names, TT1 to TT5.)",
}
STATUSES = {"po_closed_statuses", "po_approval_statuses"}  # (JD Edwards' PO line statuses: three digits each)
UPPER = {"document_type", "credit_document_type", "po_document_type", "domestic_currency", "self_assessed_code",
         "exempt_code", "progress_document_type", "intercompany_terms_code"}  # fmt: skip
YES, NO = {"yes", "y", "true", "1", "oui", "o", "x"}, {"no", "n", "false", "0", "non"}
ID, ANSWER = "ID", "Your answer"  # the Questions sheet's columns its answers are read from


def _current(q: Question, settings: jde_settings.JdeSettings) -> str:
    if q.kind == INFO:
        return settings.answers.get(q.id, "")
    value = getattr(settings, q.id)
    if q.kind == BOOL:
        return "yes" if value else "no"
    if q.kind == CHOICE:
        return q.choices.get(value, str(value))
    if q.kind == LIST:
        return ", ".join(value)
    if q.kind == EXTRAS:
        return ", ".join(f"{k}={v}" for k, v in value.items())
    return str(value)


def _asked(q: Question, settings: jde_settings.JdeSettings) -> str:
    """The question as the worksheet writes it: a question that says what AP Coder uses now ("{now}") names it."""
    return q.question.replace("{now}", _current(q, settings) or "none")


def build(settings: jde_settings.JdeSettings, gl_accounts: list[dict[str, Any]], vendors: list[dict[str, Any]],
          an8_of: Any = None) -> bytes:  # fmt: skip
    """The worksheet as .xlsx bytes. ``gl_accounts``: [{"code", "description"}]; ``vendors``: [{"vendor_name"}];
    ``an8_of(name)``: the address number AP Coder would send for a vendor now ("" if none)."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = openpyxl.Workbook()
    bold, head_fill = Font(bold=True), PatternFill("solid", fgColor="DCE6F2")
    answer_fill = PatternFill("solid", fgColor="FFF2CC")
    wrap = Alignment(wrap_text=True, vertical="top")

    def table(ws: Any, widths: list[int], answer_cols: tuple[int, ...], code_cols: tuple[int, ...] = ()) -> None:
        """Style a sheet whose first row is its header: widths, a bold header, the answer columns in yellow. The
        answer and code columns are Text cells ("@"): Excel would keep 01 typed in a General cell as the number 1,
        and subsidiary 01 or payment terms 01 are not the codes 1 in JD Edwards."""
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
            cell = ws.cell(row=1, column=i)
            cell.font, cell.fill = bold, head_fill
        ws.freeze_panes = "A2"
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = wrap
                if cell.column in answer_cols:
                    cell.fill = answer_fill
                if cell.column in answer_cols or cell.column in code_cols:
                    cell.number_format = "@"

    readme = wb.active
    readme.title = "Read me"
    for line in [
        "AP Coder: questions for the JD Edwards team",
        "",
        "AP Coder writes JD Edwards E1 voucher batches (F0411Z1 / F0911Z1 files for R04110ZA). Before the first load",
        "into a JDE test environment, it needs your answers to the questions in this workbook.",
        "",
        "How to fill it in: write your answer in the yellow column of each sheet. A blank answer keeps what AP Coder",
        "uses now (shown next to it). Do not change the ID column or the sheet names. Some questions also say why",
        "they matter, what AP Coder does until they are answered, and what the answer decides.",
        "",
        "Sheets: Questions (settings and questions about R04110ZA), Tax areas (per province), Account mapping (AP",
        "Coder GL account -> BU.Object.Subsidiary), Suppliers (JDE address number, AN8, for each vendor).",
        "",
        'Send it back to AP, who loads it in AP Coder: Settings -> JD Edwards E1, card "Questions for the JDE team".',
        'There: choose the file, click "Check the file" (AP Coder lists what it would change and anything it cannot',
        'use), then "Load N answers". Every change is in its activity log.',
    ]:
        readme.append([line])
    readme["A1"].font = Font(bold=True, size=13)
    readme.column_dimensions["A"].width = 110

    ws = wb.create_sheet("Questions")
    ws.append([ID, "Topic", "Question for the JDE team", "JDE field", "AP Coder uses now", ANSWER, "Allowed answers"])
    choice_dv: dict[str, DataValidation] = {}
    for q in QUESTIONS:
        allowed = {BOOL: "yes or no", CHOICE: " / ".join(q.choices.values()), LIST: "codes separated by commas",
                   EXTRAS: "COLUMN=value, separated by commas", INFO: "free text"}.get(q.kind, "")  # fmt: skip
        if q.kind == TEXT and q.width:
            allowed = f"up to {q.width} characters"
        ws.append([q.id, q.topic, _asked(q, settings), q.jde_field, _current(q, settings), "", allowed])
        if q.kind in (BOOL, CHOICE):
            values = ["yes", "no"] if q.kind == BOOL else list(q.choices.values())
            formula = '"' + ",".join(v.replace('"', "'").replace(",", ";") for v in values) + '"'
            if len(formula) <= 255:  # Excel's limit for a list typed in the rule
                dv = choice_dv.setdefault(formula, DataValidation(type="list", formula1=formula, allow_blank=True))
                dv.add(f"F{ws.max_row}")
    for dv in choice_dv.values():
        ws.add_data_validation(dv)
    table(ws, [18, 14, 60, 18, 34, 34, 34], (6,), (5,))

    tax = wb.create_sheet("Tax areas")
    tax.append(["Province", "Name", "Tax area now", "Code now", "Your tax area (VLTXA1)", "Your code (VLEXR1)"])
    for p in [*PROVINCES, OUTSIDE_CANADA]:
        area = settings.tax_map.get(p) or jde_settings.TaxArea("", "")
        tax.append([p, province_label(p), area.tax_area, area.code, "", ""])
    table(tax, [10, 26, 16, 10, 24, 18], (5, 6), (3, 4))

    acc = wb.create_sheet("Account mapping")
    acc.append(["GL code", "Cost centre", "Description", "BU", "Object", "Subsidiary", "Subledger", "Subledger type"])
    sent = jde_accounts._gl_index(settings)  # a GL code and cost centre listed twice: the row sent, the first (B-3849)
    rows = {_key(m): [m.gl_code, m.cost_center, ""] for m in reversed(settings.gl_map)}  # one each, as first written
    for a in gl_accounts:
        if a.get("code"):
            gl = str(a["code"])
            rows.setdefault(_key(jde_settings.GlMap(gl)), [gl, "", ""])[2] = str(a.get("description") or "")
    for gl, cc, desc in sorted(rows.values()):
        m = sent.get(_key(jde_settings.GlMap(gl, cc))) or jde_settings.GlMap(gl, cc)
        acc.append([gl, cc, desc, m.bu, m.obj, m.sub, m.sbl, m.sblt])
    table(acc, [12, 12, 40, 12, 10, 12, 12, 14], (4, 5, 6, 7, 8), (1, 2))

    sup = wb.create_sheet("Suppliers")
    sup.append(["Vendor", "AN8 AP Coder sends now", "Your AN8"])
    for v in sorted(vendors, key=lambda r: str(r.get("vendor_name") or "")):
        name = str(v.get("vendor_name") or "")
        if name:
            sup.append([name, (an8_of(name) if an8_of else "") or "", ""])
    table(sup, [44, 22, 16], (3,), (2,))
    for sheet in wb.worksheets:
        neutralise_sheet(sheet)  # a vendor name or GL description read from a document is text, never a formula
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@dataclass
class Result:
    settings: jde_settings.JdeSettings
    changes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _key(m: jde_settings.GlMap) -> tuple[str, str]:
    """A mapping row's GL code and cost centre as AP Coder looks them up (``jde_accounts._gl_index``)."""
    return _norm(m.gl_code), _norm(m.cost_center)


def _account(m: jde_settings.GlMap) -> tuple[str, ...]:
    """The account a mapping row gives, as ``jde_accounts.account_for`` reads it (its spaces around a value aside)."""
    return tuple(v.strip() for v in (m.bu, m.obj, m.sub, m.sbl, m.sblt))


def _rows(wb: Any, name: str) -> list[dict[str, str]]:
    if name not in wb.sheetnames:
        return []
    rows = list(wb[name].iter_rows(values_only=True))
    if not rows:
        return []
    header = [str(h or "").strip() for h in rows[0]]
    return [{h: "" if c is None else str(c).strip() for h, c in zip(header, r, strict=False)} for r in rows[1:]]


def _choice(q: Question, answer: str) -> str | None:
    """The choice an answer names: its code, its label (as the drop-down list writes it: commas as semicolons),
    or the start of its label."""
    folded = answer.strip().lower().replace(";", ",").replace("'", '"')
    for key, label in q.choices.items():
        full = label.lower()
        if folded in (key.lower(), full) or (len(folded) >= 4 and full.startswith(folded)):
            return key
    return None


NOT_A_WORKBOOK = ("This file could not be opened as an Excel workbook (.xlsx): download the worksheet again on this "
                  "page, fill in its answers in Excel and load the file Excel saved.")  # fmt: skip
EMPTY_FILE = "This file is empty (0 bytes): load the worksheet as Excel saved it, its answers filled in."
TOO_LARGE = (
    "This workbook is too large to open here: it unzips to far more than AP Coder's worksheet (some 30 KB). "
    "Download the worksheet again on this page, fill in its answers in Excel and load the file Excel saved."
)


def read(content: bytes, settings: jde_settings.JdeSettings) -> Result:
    """The settings with the worksheet's answers applied (a copy), what changed and what could not be used."""
    import openpyxl

    out = Result(jde_settings.JdeSettings.from_json(settings.to_json()))
    s = out.settings
    if triage.sheet_unzips_too_big(content):  # an uploaded workbook: its unzipped sizes are checked first (W2-01)
        out.problems.append(TOO_LARGE)
        return out
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception:  # noqa: BLE001 - not an Excel file, or damaged
        out.problems.append(NOT_A_WORKBOOK if content else EMPTY_FILE)
        return out
    if "Questions" not in wb.sheetnames:
        out.problems.append("This is not AP Coder's JDE worksheet (it has no Questions sheet).")
        return out
    header = {str(h or "").strip() for h in next(wb["Questions"].iter_rows(max_row=1, values_only=True), ())}
    if lost := [f"“{name}”" for name in (ID, ANSWER) if name not in header]:  # (renamed or deleted: B-2399)
        out.problems.append(f"The worksheet's Questions sheet has no {' or '.join(lost)} column: nothing was read. "
                            f"Download the worksheet again and fill in its “{ANSWER}” column.")  # fmt: skip
        return out
    for row in _rows(wb, "Questions"):
        q, answer = BY_ID.get(row.get(ID, "")), row.get(ANSWER, "")
        if q is None and answer and (asked := RETIRED.get(row.get(ID, ""))) is not None:
            if s.answers.get(row[ID]) != answer:  # (what the JDE team wrote, kept: B-3366)
                s.answers[row[ID]] = answer
                out.changes.append(f"{asked} → {answer}")
            continue
        if q is None or not answer:
            continue
        label = f'"{q.question[:60]}"'
        if q.kind == INFO:
            if s.answers.get(q.id) != answer:
                s.answers[q.id] = answer
                out.changes.append(f"{q.topic}: {q.question} → {answer}")
            continue
        value: Any
        if q.kind == BOOL:
            if answer.lower() not in YES | NO:
                out.problems.append(f"{label}: answer yes or no, not “{answer}”.")
                continue
            value = answer.lower() in YES
        elif q.kind == CHOICE:
            value = _choice(q, answer)
            if value is None:
                out.problems.append(f"{label}: “{answer}” is not one of: {' / '.join(q.choices.values())}.")
                continue
        elif q.kind == LIST:
            value = [c.strip().upper() for c in re.split(r"[,;\s]+", answer) if c.strip()]
            if q.id in STATUSES and (bad := [c for c in value if c not in jde_settings.line_statuses(value)]):
                out.problems.append(f"{label}: “{', '.join(bad)}” is not a line status (three digits, UDC 40/AT).")
                continue
        elif q.kind == EXTRAS:
            value = {}
            for part in re.split(r"[,;]", answer):
                if part.strip():
                    key, _, val = part.partition("=")
                    value[key.strip().upper()] = val.strip()
        else:
            value = answer.upper() if q.id in UPPER else answer
            if q.width and len(value) > q.width:
                out.problems.append(f"{label}: “{answer}” is longer than {q.width} characters.")
                continue
        if getattr(s, q.id) != value:
            setattr(s, q.id, value)
            out.changes.append(f"{q.topic}: {_asked(q, settings)} → {_current(q, s)}")
    for row in _rows(wb, "Tax areas"):
        prov = row.get("Province", "")
        area, code = row.get("Your tax area (VLTXA1)", ""), row.get("Your code (VLEXR1)", "").upper()
        if prov not in s.tax_map or not (area or code):
            continue
        if code and code not in jde_voucher.MAP_CODES:
            out.problems.append(f"Tax areas, {prov}: code “{code}” is not one a province's tax area takes (V, C, B "
                                "or E; U, the use tax code, goes with a PST province's use tax area, set in Settings "
                                "→ JD Edwards E1).")  # fmt: skip
            continue
        new = jde_settings.TaxArea(area or s.tax_map[prov].tax_area, code or s.tax_map[prov].code)
        if new != s.tax_map[prov]:
            s.tax_map[prov] = new
            out.changes.append(f"Tax area for {prov}: {new.tax_area}, code {new.code}")
    filled = [
        r for r in _rows(wb, "Account mapping") if any(r.get(k) for k in ("BU", "Object", "Subsidiary", "Subledger"))
    ]
    if filled:
        gl_map = list(s.gl_map)
        first: dict[tuple[str, str], int] = {}  # the row sent of each GL code and cost centre: the first (B-3849)
        for i, m in enumerate(gl_map):
            first.setdefault(_key(m), i)
        for m in jde_accounts.gl_map_from_records(filled):
            i = first.get(_key(m))
            if i is not None and _account(gl_map[i]) == _account(m):  # left as it came: the row sent is kept
                continue
            if i is None:
                first[_key(m)] = len(gl_map)
                gl_map.append(m)
            else:
                gl_map[i] = m  # in place of the row sent; a later row listed for it stays unused, as before
            out.changes.append(
                f"Account {m.gl_code}{' / ' + m.cost_center if m.cost_center else ''} → {jde_accounts.ani(m)}"
            )
        s.gl_map = gl_map
    for row in _rows(wb, "Suppliers"):
        name, an8 = row.get("Vendor", ""), row.get("Your AN8", "")
        if not (name and an8):
            continue
        if not an8.isdigit() or len(an8) > 8:
            out.problems.append(f"Suppliers, {name}: the address number “{an8}” should be up to 8 digits.")
            continue
        key = vendor_key(name)
        if s.an8_overrides.get(key) != an8:
            s.an8_overrides[key] = an8
            out.changes.append(f"Supplier {name} → AN8 {an8}")
    out.problems += [f"After the answers: {p}" for p in jde_settings.settings_problems(s)]
    return out
