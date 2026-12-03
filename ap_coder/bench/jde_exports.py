"""A made-up company's JD Edwards exports, in the layouts EnterpriseOne writes them, for the tests, the benches, a
demo and the docs. The values are invented (``jde_company``: Maple Ridge Holdings Ltd., company ``00210``); the
layouts, with their quirks, are a real E1's:

* every ``.xlsx`` (a grid's export): one sheet ``Sheet1``, the header in row 1, nearly everything text (codes with
  leading zeros, the company, the pay item), a blank field one space (some columns truly empty), numbers and dates
  real, a business unit right-justified to 12 characters;
* ``chart_xlsx``: the account master, 110 columns, sorted by padded business unit, object, subsidiary; the
  description indented by the level of detail and cut at 30 characters in all; a business unit's own header row has
  no object;
* ``business_units_xlsx``: the business-unit master, 67 columns; ``suppliers_xlsx``: the supplier master, 10;
* ``vendor_info_xlsx``: the vendor information list, 22 columns, one row per supplier paid by any company of the
  group (the books' suppliers and a few of another company's), sorted by name as stored (a name starting with a
  space first). Two columns are both named ``Business Unit`` (the number, then its name). Every cell is text
  (number format ``@``; an empty one truly empty) but the supplier number and the payment count (numbers) and the
  last payment's date (``mm-dd-yy``); the last row is a totals row, only its payment count filled. A name can
  start with a space or carry ``(DNU)``, ``DO NOT USE``, ``O/A`` or a run of spaces and an old reference number;
  the tax ID is free text (a business number with or without its program account, an EIN, a word);
* ``journal_csv``: report R09321 "Transaction Journal" (vouchers only) saved as CSV. A printed report, not a table:
  UTF-8 with a BOM, CRLF, 5 title rows, the header over rows 6 and 7, data from row 8 at fixed positions
  (``JOURNAL_POSITIONS``), a voucher's first row starting ``PV``, company, G/L date and its other rows with those
  three blank, no document number, rows as long as their last filled cell, a company total row and ``Grand Total``.
  A voucher is its coding lines, then for each pay item JDE's own payable line and (when taxed) GST line;
* ``voucher_headers_xlsx``: the supplier ledger inquiry grid, one row per pay item, 56 columns, a totals row last;
* ``gl_distribution_xlsx``, ``pay_items_xlsx``, ``payment_history_xlsx``: one voucher's three grids (36, 44 and 24
  columns), the first two ending with the blank row the screen keeps for the next entry;
* ``open_po_lines_xlsx``: the open purchase order lines (F4311, as Open Order Inquiry's grid exports them), 16 columns,
  one row per line: the order number, type and company, the line number with three decimals (12.000), the supplier by
  its address number, the quantities and amounts as numbers, the unit of measure, the account string padded as the
  chart's, the last and next status. ``open_po_lines(truth)``: a few orders of the books' suppliers that buy on POs,
  each with its goods and a freight line (D-264). Not in ``write_all``: a test writes the lines it needs;
* ``order_details_xlsx``: the same lines as Purchase Order Inquiry's "Work With Order Details" grid (P4310, W4310G)
  exports them, 67 columns as the pilot tester's grid has them: the quantity and amount to receive, the unit, the unit
  cost, the account string and its parts, the order's own number and line beside its "Original" and "Related" ones,
  the line's tax, and "Client Code" and "Long Description" each twice (the second description another text); with
  ``short``, the 27 the grid has by default: no quantity, unit cost (but a foreign order's) or unit of measure.

* ``master_workbook_xlsx``: every report of the build sheet the pilot tester queries JD Edwards' tables by in ReportsNow
  (D-266) in one workbook, a sheet each, each column titled as the build sheet says (``BUILD_SHEET``): the chart, the
  business units, the suppliers with their tax IDs and addresses, the supplier ledger and the vouchers' G/L lines
  (each in two sheets, by half year; the G/L lines without the payable lines, as the build sheet asks), the open
  purchase order lines, the payment terms and the tax areas; one sheet's header under a title row, and a sheet of
  notes that is no report.

Only the standard grid and report column names are kept; a company's own category-code labels are ``Cat Code NN``
here. ``write_all(folder)`` writes every file and returns the truth they were written from; the same seed and size
give the same bytes.

* ``pull_csvs``: the same reports as a pull of JD Edwards' tables writes them, CSV files named by their table, each of
  at most 10,000 rows (``PULL_PART_ROWS``): a longer report in parts (``F0911_00210_P01.csv``, ``..._P02.csv``), for
  ``python -m ap_coder jde import`` (``ops/jde_import``). With ``display`` (and ``master_workbook_xlsx``'s), every cell
  is text as a report writer displays it (``DISPLAY_DECIMALS``): amounts with 2 decimals and no leading zero under 1
  (``.00``, ``-86.40``), a PO line ``1.000`` (``.999``), a G/L line ``1.0``, quantities ``.0000``, dates
  ``MM/DD/YYYY`` and empty when unset, the pay item ``001``, and the G/L lines' line extension, blank.

* ``volume_pull``: a group's year of every table at a large group's size (``jde_company.VOLUME``: 2,000,000 G/L
  lines, about 256,000 pay items, a chart of 1,000,000 rows; remarks from 3,000 phrases, 2% debit memos, 1% voids),
  streamed into a pull's CSV parts; ``volume_refresh``: a refresh of it, only the rows changed since, a document's
  rows in two files.

* ``GL_SHAPES``: the G/L lines as every test ran them first (each voucher's tax lines under its own type), or as JD
  Edwards posts them (its distribution lines alone, the payable and tax lines as automatic entries, AE, left out of the
  pull or in it: ``posted_lines``), for ``pull_rows``, ``volume_pull`` and ``jde_group``'s books alike.

    python -m ap_coder.bench.jde_exports OUT [--seed 1] [--size small|year] [--pull [--part-rows N] [--display]]
    python -m ap_coder.bench.jde_exports OUT --size volume [--share 0.01] [--refresh 0.01|100 [--together]]
    ... [--gl-shape made-up|posted|posted+ae]"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import functools
import io
import itertools
import random
import re
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font

from ..core.chart import join_account, split_account, split_code
from .jde_company import (
    GST_RATE,
    OVERHEAD_CLASS,
    VOLUME,
    Account,
    BusinessUnit,
    Supplier,
    Truth,
    Volume,
    Voucher,
    build,
    money,
)

BLANK = " "  # an empty text field of a grid's export
DATE_FORMAT, THOUSANDS = "MM/dd/yyyy", "#,##0.00"
TEXT_FORMAT, SHORT_DATE = "@", "mm-dd-yy"  # the vendor information list's cells
CHART_FILE, UNITS_FILE, SUPPLIERS_FILE = "chart_of_accounts.xlsx", "business_units.xlsx", "supplier_master.xlsx"
JOURNAL_FILE, HEADERS_FILE = "transaction_journal.csv", "voucher_headers.xlsx"
VENDOR_INFO_FILE = "vendor_info.xlsx"
# Where the journal's fields are in a data row (0-based).
JOURNAL_POSITIONS = {"doc_type": 0, "company": 1, "gl_date": 2, "account": 3, "description": 7, "debit": 9,
                     "credit": 11, "remark": 13, "supplier_number": 15, "supplier_name": 16}  # fmt: skip
JOURNAL_CUTS = {"description": 24, "remark": 30, "supplier_name": 26}
JOURNAL_HEADER = (
    ["Document"] + [""] * 14 + ["Address"],
    ["Number", "Co".rjust(4), "G/L Date".rjust(9), "Account Number".rjust(37), "", "", "", "Description".rjust(26),
     "", "Debit Amount".rjust(18), "", "Credit Amount".rjust(18), "", "Remark".rjust(19), "", "Number".rjust(7),
     "Name".rjust(23)],
)  # fmt: skip
CHART_HEADER = [
    "Business Unit", "Object Account", "Subsidiary", "Account Description", "Company", "L D", "P E", "Currency Code",
    "Account ID", "M C", "Business Unit Description", "Taxable Account", "Tax Rate/Area",
    *(f"Cat Code {n:02d}" for n in range(1, 44)), *(f"BU Cat {n}" for n in range(1, 51)),
    "Adj Entry", "Adjustment Entry Description", "WCI Code", "Rt Cd",
]  # fmt: skip
UNIT_CATEGORIES = [{4: "District", 16: "Job Sts"}.get(n, f"Cat Code {n:02d}") for n in range(1, 51)]
UNITS_HEADER = [
    "Job Number", "Job Name", "Co", "Company Name", "LOD", "BU Ty", *UNIT_CATEGORIES, "Related BU",
    "Related Bu Description", "Address Number", *(f"Address Number{n}" for n in range(1, 7)), "Adj Entry",
    "Adjustment Entry Description",
]  # fmt: skip
SUPPLIERS_HEADER = ["Address Number", "Alpha Name", "Individual Tax ID", "Long Address", "Industry Class", "Sch Typ",
                    "C M", "Status", "Hold Payment Code", "Hold Orders Code"]  # fmt: skip
VENDOR_INFO_HEADER = [
    "Internal Supplier Number", "Company Name", "Complete Address", "Address Line 1", "Address Line 2",
    "Address Line 3", "Address Line 4", "City - CTY1", "State", "Country", "Postal Code", "Tax ID", "Cur Cod",
    "Check/ Itm Date", "JDE email address", "Total Payment Count", "Pmt Trm", "Payment Terms - A/P", "Business Unit",
    "Business Unit", "DUNS Number", "Sch Typ",
]  # fmt: skip
# Another company's suppliers, in the list beside the books' own: (name as stored, city, state, country, postal
# code, tax ID, currency). Invented, each for a shape such a list has.
OTHER_SUPPLIERS = (
    (" HARBOURVIEW MARINE SUPPLY LTD", "Halifax", "NS", "CA", "B3J 1P3", "70412 9930 RT0001", "CAD"),
    ("(DNU) OLD MILL STATIONERS", "Brandon", "MB", "CA", "R7A5Y1", "", "CAD"),
    ("(DO NOT USE)REDWATER TOWING", "Red Deer", "AB", "CA", "T4N 3T2", "R104482261", "CAD"),
    ("TAMARACK SIGNS - DO NOT USE", "Kenora", "ON", "CA", "P9N 1T1", "CHARITABLE", "CAD"),
    ("OKAFOR, DANIEL O/A PRAIRIE SHARPENING", "Estevan", "SK", "CA", "S4A 0W5", "714-20-3381", "CAD"),
    ("C/O NORTHGATE PROPERTY MGMT", "Thunder Bay", "ON", "CA", "P7B-5E1", "88104 2267 RC0001", "CAD"),
    ("WINDROW SEED CLEANING               00417", "Swift Current", "SK", "CA", "S9H 3W4", " 131904417", "CAD"),
    ("TOWN OF COPPER CREEK", "Copper Creek", "BC", "CA", "V0B 1G0", "GOVERNMENT", "CAD"),
    ("ST. BRENDAN'S FOOD BANK SOCIETY", "Corner Brook", "NL", "CA", "A2H 6J8", "CHARITABLE", "CAD"),
    ("CASCADE BEARING & DRIVE INC", "Spokane", "WA", "US", "99201-4410", "91-4402718", "USD"),
    ("LONE PINE CALIBRATION LLC", "Billings", "MT", "US", "59101", "#814402719", "USD"),
    ("KOORA FIELD SYSTEMS PTY LTD", "", "WA", "AU", "6000", "51 824 753 556", "AUD"),
    ("FENWICK INSTRUMENTS LTD", "Leeds", "", "GB", "LS1 4AP", "GB 318 4402 71", "CAD"),
    ("9042 1187 QUEBEC INC", "Sherbrooke", "QC", "CA", "J1H 5N4", "720481193RT0001", "CAD"),
    ("ATELIER  BEAUSÉJOUR", "Moncton", "NB", "CA", "E1C 4Z5", "N/A", "CAD"),
)  # fmt: skip
OTHER_UNIT = ("0031045990", "SHARED SERVICES 00310")  # the business unit the other company's suppliers are paid on
# (code, description) of the payment terms a supplier can have: a code with no description's is blank for some.
VENDOR_TERMS = (("N", "Net 30"), ("F", "Net 45"), ("T", "Net 15"), ("", "Due on receipt"), ("E", "End of next month"),
                ("", ""))  # fmt: skip
MAIL_DOMAINS = ("example.com", "example.org", "example.net")  # reserved for examples: no one's address
HEADERS_HEADER = [
    "Document Number", "Doc Type", "Document Type", "Doc Co", "Invoice Date", "G/L Date", "Due Date", "Gross Amount",
    "Open Amount", "Foreign Amount", "Foreign Open", "Pay Stat", "Pay Status Code", "Supplier Number",
    "Supplier Number Desc", "Invoice Number", "Co", "Batch Number", "Batch Type", "Batch Type Desc", "Batch Date",
    "Discount Available", "Foreign Disc Available", "Purchase Order", "PO Doc Type", "PO Document Type",
    "Doc Co (PO)", "Pay Item", "Pay Ext", "P C", "Curr Code", "No. Pymts", "Recur Freq", "Frequency - Recurring",
    "Adjust Doc Type", "Document Type- Adjusting", "Reg Code", "Business Unit", "G/L Offset", "Pay When Paid",
    "Pay When Paid Group Number", "Netting Transaction ID", "Netting Doc Number", "Netting Line ID",
    "Netting Status", "Netting Status Code", "Contract Code", "Block Code", "Harvest Period", "Harvest Suffix",
    "Contract ID", "Harvest ID", "User ID", "Program ID", "Date - Updated", "Time - Last Updated",
]  # fmt: skip
DISTRIBUTION_HEADER = [
    "Account Number", "Account Description", "Amount", "Explanation -Remark-", "Co", "Sub Type", "Sub- ledger",
    "Subledger Description", "LT", "B C", "P C", "Units", "UM", "PO Doc Co", "PO Doc Type", "Purchase Order",
    "PO Sfx", "Reference 2", "1099 Flag", "Asset ID", "Line Extension", "G/L Date", "R V", "JE Line Number",
    "Pay Itm", "Phase", "Short Item No", "Tax ExpCode", "TaxRate Area", "Tax Item No", "Track Taxes",
    "Alternate Home Business Unit", "Job Typ", "Job Step", "Employee Pool Grouping Code", "Job Pool Grouping Code",
]  # fmt: skip
PAY_ITEMS_HEADER = [
    "Pay Itm", "Gross Amount", "Pymt Terms", "Discount Available", "Remark", "Due Date", "Pay Status", "P C",
    "Open Amount", "G/L Bank Account Number", "Payee Number", "G/L Offset", "Tax Ex", "Tax Rate/Area", "Tax Amount",
    "Taxable Amount", "Non-Taxable Amount", "Non-Recoverable Tax Amount", "Amount To Distribute", "Adjust Doc Ty",
    "Recur Freq", "No. Pym", "Hdl Cod", "Cat Cd 07", "1099 Flag", "Pay Ext", "C/R I/R", "Closed Item",
    "G/L Credit Account ID", "Property Unit No.", "Domestic Gross Amount", "Domestic Discount Available",
    "Domestic Taxable Amount", "Domestic Tax", "Domestic Non-Taxable", "Foreign Gross Amount",
    "Foreign Discount Available", "Foreign Taxable Amount", "Foreign Tax", "Foreign Non-Taxable",
    "Netting Transaction ID", "Netting Doc Number", "Netting Line ID", "Netting Status",
]  # fmt: skip
PAYMENTS_HEADER = [
    "Doc Type", "Document Number", "Company", "Doc Pay Item", "Invoice Number", "Due Date", "Address Number",
    "Open Amount", "Payment Amount", "Discount Available", "Discount Taken", "Curr Code", "Remark", "Doc Type-M",
    "Exchange Rate", "Netting Transaction ID", "Netting Doc Number", "Netting Line ID", "Contract Code", "Block Code",
    "Harvest Period", "Harvest Suffix", "Contract ID", "Harvest ID",
]  # fmt: skip
PAY_STATUS = {"P": "Paid in Full", "A": "Approved for Payment", "H": "Held/Pending Approval"}
OPEN_PO_FILE = "open_po_lines.xlsx"
OPEN_PO_HEADER = ["Order Number", "Or Ty", "Order Co", "Line Number", "Address Number", "Description",
                  "Quantity Ordered", "Quantity Open", "Amount Open", "Unit Cost", "UM", "Account Number",
                  "Last Status", "Next Status", "Cur Cod", "Quantity Received"]  # fmt: skip
LINE_FORMAT, COST_FORMAT = "0.000", "#,##0.0000"
# Work With Order Details (P4310, W4310G) as the pilot tester's grid exports it, its columns in its order (D-264);
# ORDER_DETAILS_SHORT: the grid as it comes (no quantity, unit cost or unit of measure).
ORDER_DETAILS_HEADER = [
    "Order Number", "Quantity To Receive", "UM", "Amount To Receive", "Ship To", "Or Ty", "Order Co", "Change Order",
    "Supplier Number", "Supplier Name", "Line Description", "Ln Ty", "2nd Item Number", "Account Number", "Sub Type",
    "Subledger", "Cost Center", "Obj Acct", "Sub", "Commodity Code", "Base Curr", "Foreign Amount To Receive",
    "Buyer Number", "Transaction Originator", "Curr", "Unit Cost", "Foreign Unit Cost", "Order Date", "Request Date",
    "Original Promise", "Promised Delivery Date", "G/L Date", "Last Status", "Next Status", "Cancel Date",
    "Original Ordered Amount", "Report Code 1", "Report Code 2", "Report Code 3", "Report Code 4",
    "Original Ordered Foreign Amount", "3rd Item Number", "Short Item No", "Asset ID", "Cost Rule",
    "Supplier Item Number", "Original Number", "Original Type", "Original Co", "Original Line", "Orig Sfx",
    "Related Number", "Related Type", "Related Co", "Related Line", "Line Number", "Tax Y/N", "Tax Expl",
    "Tax Rate/Area", "Receipt Date", "Plan", "Elevation", "Client Code", "Long Description", "Description Line 2",
    "Client Code", "Long Description",
]  # fmt: skip
ORDER_DETAILS_SHORT = [
    "Line Number", "Ln Ty", "Order Co", "Order Number", "Or Ty", "Supplier Number", "Supplier Name", "Long Description",
    "Account Number", "Amount To Receive", "Subledger", "Sub Type", "Asset ID", "Order Date", "Last Status",
    "Next Status", "Buyer Number", "Transaction Originator", "Description Line 2", "Client Code", "Base Curr",
    "Foreign Amount To Receive", "Curr", "Foreign Unit Cost", "Original Ordered Foreign Amount", "Client Code",
    "Long Description",
]  # fmt: skip
_WRITTEN = dt.datetime(2025, 1, 14, 9, 41, 7)  # every file's "written" time, so the same books give the same bytes


# The build sheet (D-266): for each report, its JD Edwards fields (with their table's prefix) and the column title the
# pilot tester gives each, in its order. "Account Number" of the G/L lines is made of GLMCU, GLOBJ and GLSUB.
BUILD_SHEET: dict[str, tuple[tuple[str, str], ...]] = {
    "chart": (("GMCO", "Company"), ("GMMCU", "Business Unit"), ("GMOBJ", "Object Account"), ("GMSUB", "Subsidiary"),
              ("GMDL01", "Account Description"), ("GMLDA", "L D"), ("GMPEC", "P E"), ("GMAID", "Account ID"),
              ("GMCRCD", "Currency Code"), ("GMFMOD", "Model/Consolidated")),
    "units": (("MCMCU", "Job Number"), ("MCDL01", "Job Name"), ("MCCO", "Co"), ("MCSTYL", "BU Ty"),
              ("MCPECC", "Job Sts"), ("MCLDM", "LOD"), ("MCADDS", "State"), ("MCTXA1", "Tax Rate/Area")),
    "supplier_master": (("ABAN8", "Address Number"), ("ABALPH", "Alpha Name"), ("ABTAX", "Tax ID"),
                        ("ABTX2", "Additional Tax ID"), ("ABAT1", "Sch Typ"), ("A6HDPY", "Hold Payment Code"),
                        ("A6CRRP", "Cur Cod"), ("A6TRAP", "Payment Terms - A/P"), ("A6TXA2", "Tax Rate/Area"),
                        ("A6EXR2", "Tax Expl"), *((f"ALADD{n}", f"Address Line {n}") for n in range(1, 5)),
                        ("ALCTY1", "City"), ("ALADDS", "State"), ("ALADDZ", "Postal Code"), ("ALCTR", "Country"),
                        ("EAEMAL", "JDE Email Address"), ("ABTAXC", "Person/Corporation Code"),
                        ("ABSBLI", "Subledger Inactive Code"), ("A6APC", "G/L Offset"),
                        ("A6PYIN", "Payment Instrument")),
    "vouchers": (("RPDOC", "Document Number"), ("RPDCT", "Doc Type"), ("RPKCO", "Doc Co"), ("RPSFX", "Pay Item"),
                 ("RPSFXE", "Pay Ext"), ("RPAN8", "Supplier Number"), ("RPALPH", "Supplier Number Desc"),
                 ("RPVINV", "Invoice Number"), ("RPDIVJ", "Invoice Date"), ("RPDGJ", "G/L Date"),
                 ("RPDDJ", "Due Date"), ("RPAG", "Gross Amount"), ("RPAAP", "Open Amount"),
                 ("RPACR", "Foreign Amount"), ("RPCRCD", "Curr Code"), ("RPICU", "Batch Number"),
                 ("RPPST", "Pay Stat"), ("RPPO", "Purchase Order"), ("RPPDCT", "PO Doc Type"),
                 ("RPPKCO", "Doc Co (PO)"), ("RPMCU", "Business Unit"), ("RPDCTA", "Adjust Doc Type"),
                 ("RPVOD", "Void Flag")),
    "gl_lines": (("GLDOC", "Document Number"), ("GLDCT", "Doc Type"), ("GLKCO", "Doc Co"), ("GLDGJ", "G/L Date"),
                 ("GLJELN", "Line Number"), ("GLEXTL", "Line Extension"), ("GLANI", "Account Number"),
                 ("GMDL01", "Account Description"),
                 ("GLAA", "Amount"), ("GLEXA", "Explanation"), ("GLEXR", "Remark"), ("GLAN8", "Supplier Number"),
                 ("ABALPH", "Supplier Name"), ("GLVINV", "Invoice Number"), ("GLPO", "Purchase Order"),
                 ("GLCRCD", "Curr Code"), ("GLSBL", "Subledger"), ("GLSBLT", "Sub Type"), ("GLU", "Units"),
                 ("GLRE", "Reverse or Void"), ("GLLT", "Ledger Type")),
    "purchase_orders": (("PDDOCO", "Order Number"), ("PDDCTO", "Or Ty"), ("PDKCOO", "Order Co"),
                        ("PDSFXO", "Order Suffix"), ("PDLNID", "Line Number"), ("PDAN8", "Supplier Number"),
                        ("ABALPH", "Supplier Name"),
                        ("PDDSC1", "Line Description"), ("PDDSC2", "Description Line 2"), ("PDLNTY", "Ln Ty"),
                        ("PDUOM", "UM"), ("PDUORG", "Quantity Ordered"), ("PDUOPN", "Quantity To Receive"),
                        ("PDUREC", "Quantity Received"), ("PDPRRC", "Unit Cost"),
                        ("PDAEXP", "Original Ordered Amount"), ("PDAOPN", "Amount To Receive"),
                        ("PDANI", "Account Number"), ("PDOMCU", "Cost Center"), ("PDOBJ", "Obj Acct"),
                        ("PDSUB", "Sub"), ("PDTX", "Tax Y/N"), ("PDEXR1", "Tax Expl"), ("PDTXA1", "Tax Rate/Area"),
                        ("PDLTTR", "Last Status"), ("PDNXTR", "Next Status"), ("PDCRCD", "Curr"),
                        ("PDFRRC", "Foreign Unit Cost"), ("PDFEA", "Original Ordered Foreign Amount"),
                        ("PDFAP", "Foreign Amount To Receive"),
                        ("PDTRDJ", "Order Date"), ("PDSBL", "Subledger"), ("PDSBLT", "Sub Type"),
                        ("PHPCRT", "Retainage %"), ("PHHOLD", "Order Hold"), ("PHRETI", "Retainage Flag")),
    "payment_terms": (("PNPTC", "Payment Terms Code"), ("PNPTD", "Payment Terms Description"),
                      ("PNDCP", "Discount Percent"), ("PNDCD", "Discount Days"), ("PNNDTP", "Net Days to Pay"),
                      ("PNDDJ", "Due Date"), ("PNPXDM", "Prox Date Month"), ("PNPXDD", "Prox Date Day"),
                      ("PNNSP", "Number of Split Payments"), ("PNDTPA", "Days To Pay Aging")),
    "tax_areas": (("TATXA1", "Tax Rate/Area"), ("TATAXA", "Description"),
                  *((f"TATA{n}", f"Tax Authority {n}") for n in range(1, 6)),
                  *((f"TATXR{n}", f"Tax Rate {n}") for n in range(1, 6)),
                  ("TAEFTJ", "Effective Date"), ("TAEFDJ", "Expired Date"),
                  *((f"TATT{n}", f"VAT Expense {n}") for n in range(1, 6))),
    "companies": (("CCCO", "Company"), ("CCNAME", "Company Name"), ("CCCRCD", "Currency Code"), ("ALCTR", "Country"),
                  ("CCDTPN", "Date Pattern"), ("CCDFYJ", "Fiscal Year Begins")),
    # F43121's key (J-29) whole, what was received and is open, by quantity and amount (J-54), and when
    "receivers": (("PRMATC", "Match Type"), ("PRDOCO", "Order Number"), ("PRDCTO", "Order Type"),
                  ("PRKCOO", "Order Company"), ("PRSFXO", "Order Suffix"), ("PRLNID", "Line Number"),
                  ("PRNLIN", "Number of Lines"), ("PRDOC", "Receipt Document"), ("PRDCT", "Doc Type"),
                  ("PRKCO", "Doc Company"), ("PRUREC", "Quantity Received"), ("PRAREC", "Amount Received"),
                  ("PRUOPN", "Quantity Open"), ("PRAOPN", "Open Amount"), ("PRRCDJ", "Receipt Date"),
                  ("PRPRRC", "Unit Cost"), ("PRCRCD", "Currency Code")),
    # F0012's key (the item and the company, J-46) and the account it gives
    "aai": (("KGITEM", "AAI Item"), ("KGCO", "Company"), ("KGMCU", "Business Unit"), ("KGOBJ", "Object Account"),
            ("KGSUB", "Subsidiary"), ("KGDL01", "Description"), ("KGSEQN", "Sequence Number")),
    # F0008's key (the pattern and the day its year begins) and the last day of each of its 14 periods (J-61)
    "fiscal": (("CDDTPN", "Date Pattern"), ("CDDFYJ", "Fiscal Year Begins"),
               *((f"CDD{n:02d}J", f"Period {n} End") for n in range(1, 15))),
}  # fmt: skip
# The title ReportsNow gives each field of ``BUILD_SHEET`` by default: its description in JD Edwards' data dictionary
# (B-3067), the build sheet's own titles being typed over them. Some are many tables' (Address Book Number, Name -
# Alpha, Description, Currency Code - From).
DD_TITLES: dict[str, str] = {
    "GMCO": "Company", "GMMCU": "Business Unit", "GMOBJ": "Object Account", "GMSUB": "Subsidiary",
    "GMDL01": "Description", "GMLDA": "Account Level of Detail", "GMPEC": "Posting Edit", "GMAID": "Account ID",
    "GMCRCD": "Currency Code - From", "GMFMOD": "Model Accounts and Consolidation Flag",
    "MCMCU": "Business Unit", "MCDL01": "Description", "MCCO": "Company", "MCSTYL": "Business Unit Type",
    "MCPECC": "Posting Edit - Business Unit", "MCLDM": "Level of Detail - Bus Unit", "MCADDS": "State",
    "MCTXA1": "Tax Rate/Area",
    "ABAN8": "Address Book Number", "ABALPH": "Name - Alpha", "ABTAX": "Tax ID",
    "ABTX2": "Tax ID - Additional Individual", "ABAT1": "Search Type", "A6HDPY": "Hold Payment Code",
    "A6CRRP": "Currency Code - A/P", "A6TRAP": "Payment Terms - A/P", "A6TXA2": "Tax Rate/Area 2",
    "A6EXR2": "Tax Explanation Code 2", **{f"ALADD{n}": f"Address Line {n}" for n in range(1, 5)}, "ALCTY1": "City",
    "ALADDS": "State", "ALADDZ": "Postal Code", "ALCTR": "Country", "EAEMAL": "Electronic Address",
    "ABTAXC": "Person/Corporation Code", "ABSBLI": "Subledger Inactive Code", "A6APC": "G/L Offset",
    "A6PYIN": "Payment Instrument",
    "RPDOC": "Document (Voucher, Invoice, etc.)", "RPDCT": "Document Type", "RPKCO": "Document Company",
    "RPSFX": "Document Pay Item", "RPSFXE": "Pay Item Extension Number", "RPAN8": "Address Book Number",
    "RPALPH": "Name - Alpha", "RPVINV": "Supplier Invoice Number", "RPDIVJ": "Date - Invoice - Julian",
    "RPDGJ": "Date - For G/L (and Voucher) - Julian", "RPDDJ": "Date - Net Due - Julian", "RPAG": "Amount - Gross",
    "RPAAP": "Amount - Open", "RPACR": "Amount - Currency", "RPCRCD": "Currency Code - From",
    "RPICU": "Batch Number", "RPPST": "Pay Status Code", "RPPO": "Purchase Order",
    "RPPDCT": "Document Type - Purchase Order", "RPPKCO": "Order Company (Purchase Order)", "RPMCU": "Business Unit",
    "RPDCTA": "Document Type - Adjusting", "RPVOD": "Void Flag",
    "GLDOC": "Document (Voucher, Invoice, etc.)", "GLDCT": "Document Type", "GLKCO": "Document Company",
    "GLDGJ": "Date - For G/L (and Voucher) - Julian", "GLJELN": "Journal Entry Line Number",
    "GLEXTL": "Line Extension Code",
    "GLANI": "Account Number - Input (Mode Unknown)", "GLAA": "Amount", "GLEXA": "Name - Alpha Explanation",
    "GLEXR": "Name - Remark Explanation", "GLAN8": "Address Book Number", "GLVINV": "Supplier Invoice Number",
    "GLPO": "Purchase Order", "GLCRCD": "Currency Code - From", "GLSBL": "Subledger - G/L",
    "GLSBLT": "Subledger Type", "GLU": "Units", "GLRE": "Reverse or Void (R/V)", "GLLT": "Ledger Type",
    "PDDOCO": "Document (Order No, Invoice, etc.)", "PDDCTO": "Order Type", "PDKCOO": "Order Company (Order Number)",
    "PDSFXO": "Order Suffix",
    "PDLNID": "Line Number", "PDAN8": "Address Book Number", "PDDSC1": "Description", "PDDSC2": "Description - Line 2",
    "PDLNTY": "Line Type", "PDUOM": "Unit of Measure as Input", "PDUORG": "Units - Order/Transaction Quantity",
    "PDUOPN": "Units - Open Quantity", "PDUREC": "Units - Quantity Received", "PDPRRC": "Purchasing Unit Price",
    "PDAEXP": "Amount - Extended Price", "PDAOPN": "Amount - Open", "PDANI": "Account Number - Input (Mode Unknown)",
    "PDOMCU": "Business Unit - Object Account", "PDOBJ": "Object Account", "PDSUB": "Subsidiary",
    "PDTX": "Taxable (Y/N)", "PDEXR1": "Tax Explanation Code", "PDTXA1": "Tax Rate/Area",
    "PDLTTR": "Status Code - Last", "PDNXTR": "Status Code - Next", "PDCRCD": "Currency Code - From",
    "PDFRRC": "Purchasing Unit Price - Foreign", "PDFEA": "Amount - Foreign Extended Price",
    "PDFAP": "Amount - Foreign Open",
    "PDTRDJ": "Date - Order/Transaction", "PDSBL": "Subledger - G/L", "PDSBLT": "Subledger Type",
    "PHPCRT": "Percent - Retainage", "PHHOLD": "Hold Orders Code", "PHRETI": "Retainage Indicator",
    "PNPTC": "Payment Terms Code", "PNPTD": "Description - Payment Terms", "PNDCP": "Discount %",
    "PNDCD": "Days - Discount", "PNNDTP": "Days - Net Days to Pay", "PNDDJ": "Date - Net Due",
    "PNPXDM": "Prox Date - Months", "PNPXDD": "Prox Date - Day", "PNNSP": "Number of Split Payments",
    "PNDTPA": "Days to Pay - Aging",
    "TATXA1": "Tax Rate/Area", "TATAXA": "Description - Tax Area",
    **{f"TATA{n}": f"Tax Authority {n}" for n in range(1, 6)}, **{f"TATXR{n}": f"Tax Rate {n}" for n in range(1, 6)},
    "TAEFTJ": "Date - Effective", "TAEFDJ": "Date - Expired",
    "CCCO": "Company", "CCNAME": "Name", "CCCRCD": "Currency Code - From", "CCDTPN": "Fiscal Date Pattern",
    "CCDFYJ": "Date - Fiscal Year Begins", "CDDTPN": "Fiscal Date Pattern", "CDDFYJ": "Date - Fiscal Year Begins",
    "PRMATC": "Type - Match Record Type", "PRDOCO": "Document (Order No, Invoice, etc.)", "PRDCTO": "Order Type",
    "PRKCOO": "Order Company (Order Number)", "PRSFXO": "Order Suffix", "PRLNID": "Line Number",
    "PRNLIN": "Number of Lines", "PRDOC": "Document (Voucher, Invoice, etc.)", "PRDCT": "Document Type",
    "PRKCO": "Document Company", "PRUREC": "Units - Quantity Received", "PRAREC": "Amount - Received",
    "PRUOPN": "Units - Open Quantity", "PRAOPN": "Amount - Open", "PRRCDJ": "Date - Received",
    "PRPRRC": "Purchasing Unit Price", "PRCRCD": "Currency Code - From",
    "KGITEM": "Item Number", "KGCO": "Company", "KGMCU": "Business Unit", "KGOBJ": "Object Account",
    "KGSUB": "Subsidiary", "KGDL01": "Description", "KGSEQN": "Sequence Number",
}  # fmt: skip
# What the build sheet asks each report's query to pull, in plain words, where its rows are not the whole table. The
# G/L lines: the coding of the vouchers alone (J-90: the post's automatic entries are the payable and tax lines it
# adds, nothing to learn from), each row with F0911's key within its document (J-29).
BUILD_SHEET_FILTERS = {
    "gl_lines": ("G/L lines (F0911): only the vouchers' own document types (those your vouchers and debit memos are "
                 "entered under, as in the supplier ledger), posted (Posted Code P), in the actual amounts' ledger "
                 "(Ledger Type AA). Leave out JD Edwards' automatic entries (document type AE: the payable and tax "
                 "lines the post adds; AP Coder leaves them out if they come). Each row with its line number and "
                 "line extension (JELN, EXTL)."),
}  # fmt: skip
# (F0008's D01J to D14J and F4008's TT1 to TT5: their data dictionary titles are not known here, so they have none:
# ``NO_DD_TITLE``)
NO_DD_TITLE = (*(f"CDD{n:02d}J" for n in range(1, 15)), *(f"TATT{n}" for n in range(1, 6)))
# The order types report 6 (the open PO lines, F4311) is queried for: JD Edwards' own purchase orders (OP) and, for
# their progress billings with retainage, subcontracts (OS, D-273; the pilot tester's query had OP alone). A company's
# own order types that invoices bill (UDC 00/DT) are added to its own query: the reader takes every order type.
BUILD_SHEET_ORDER_TYPES = ("OP", "OS")
# The master workbook's sheets: (title, report); two of the supplier ledger and of the G/L lines, by half year.
MASTER_SHEETS = (("Accounts", "chart"), ("BUs", "units"), ("Suppliers", "supplier_master"),
                 ("Ledger Jan-Jun", "vouchers"), ("Ledger Jul-Dec", "vouchers"), ("GL lines H1", "gl_lines"),
                 ("GL lines H2", "gl_lines"), ("Open POs", "purchase_orders"), ("Terms", "payment_terms"),
                 ("Tax areas", "tax_areas"))  # fmt: skip
MASTER_FILE = "jde_reports.xlsx"
# The payment terms codes (F0014) of ``VENDOR_TERMS``: (code, description, discount %, discount days, net days).
TERMS_TABLE = (("N", "Net 30", ".02", 0, 30), ("F", "Net 45", "0", 0, 45), ("T", "2% 10, Net 15", ".02", 10, 15),
               ("E", "End of next month", "0", 0, 45))  # fmt: skip
# The tax areas (F4008) of the default tax map (``jde_settings.default_tax_map``): (area, description, rates).
TAX_AREA_ROWS = (("AB-GST", "Alberta GST", (5,)), ("BC-GSTPST", "British Columbia GST and PST", (5, 7)),
                 ("ON-HST", "Ontario HST", (13,)), ("QC-GSTQST", "Quebec GST and QST", (5, 9.975)),
                 ("CDNGST", "GST only", (5,)))  # fmt: skip
# A company's own tax areas (F4008), made up, as one that keys with its own areas and explanation codes has them
# (``pilotday --tax-setup own``): an area a province (its PST provinces' holding the GST and the PST, keyed with code C,
# J-31), a GST-only area, a BC PST use tax area (code U, J-35), meals areas keeping half the GST or HST in the expense
# (a VAT Expense line 3, J-04), Quebec's holding the GST and the QST: (area, description, rates, effective, expired,
# the line marked VAT Expense or 0). Each at the law's rates of its dates (T-01, T-02).
OWN_TAX_AREA_ROWS = (
    ("ZGST", "GST only", (5,), dt.date(2013, 4, 1), dt.date(2040, 12, 31), 0),
    ("ZGSTNR", "GST meals half not recoverable", (5, 0, 50), dt.date(2013, 4, 1), dt.date(2040, 12, 31), 3),
    ("ZONH", "Ontario HST", (13,), dt.date(2013, 4, 1), dt.date(2040, 12, 31), 0),
    ("ZONHNR", "Ontario HST meals", (13, 0, 50), dt.date(2013, 4, 1), dt.date(2040, 12, 31), 3),
    ("ZNBH", "New Brunswick HST", (15,), dt.date(2016, 7, 1), dt.date(2040, 12, 31), 0),
    ("ZNSH", "Nova Scotia HST", (15,), dt.date(2013, 4, 1), dt.date(2025, 3, 31), 0),
    ("ZNSH", "Nova Scotia HST", (14,), dt.date(2025, 4, 1), dt.date(2040, 12, 31), 0),
    ("ZBCGP", "British Columbia GST and PST", (5, 7), dt.date(2013, 4, 1), dt.date(2040, 12, 31), 0),
    ("ZBCUSE", "British Columbia PST use tax", (7,), dt.date(2013, 4, 1), dt.date(2040, 12, 31), 0),
    ("ZMBGP", "Manitoba GST and RST", (5, 7), dt.date(2019, 7, 1), dt.date(2040, 12, 31), 0),
    ("ZSKGP", "Saskatchewan GST and PST", (5, 6), dt.date(2017, 3, 23), dt.date(2040, 12, 31), 0),
    ("ZQCGQ", "Quebec GST and QST", (5, 9.975), dt.date(2013, 4, 1), dt.date(2040, 12, 31), 0),
)
OWN_VAT_EXPENSE = ("TATT3", "VAT Expense 3")  # the column the own areas' sheet adds (``TAX_AREA_ALIASES``)


def own_tax_area_records() -> list[dict[str, Any]]:
    """``OWN_TAX_AREA_ROWS`` as F4008's records by JD Edwards' field names, the VAT Expense column with them."""
    return [{"TATXA1": area, "TATAXA": words, **{f"TATA{n}": 9000 + n for n, _r in enumerate(rates, 1)},
             **{f"TATXR{n}": rate for n, rate in enumerate(rates, 1)}, "TAEFTJ": _date(start),
             "TAEFDJ": _date(end), OWN_VAT_EXPENSE[0]: "Y" if expense else None}
            for area, words, rates, start, end, expense in OWN_TAX_AREA_ROWS]  # fmt: skip


# --- cells ---------------------------------------------------------------------------------------


def _text(value: str) -> str:
    return value or BLANK


def _unit(number: str) -> str:
    return number.rjust(12)


def _padded(account: str) -> str:
    """An account string as the exports print it: its business unit right-justified to 12."""
    return " " * (12 - len(split_account(account)[0])) + account


def _number(amount: Decimal | None, always: bool = False) -> Any:
    """An amount's cell: a real number, shown with thousands separators from 1,000 (and on a totals row)."""
    if amount is None:
        return None
    return (float(amount), THOUSANDS) if always or abs(amount) >= 1_000 else float(amount)


def _date(day: dt.date) -> tuple[dt.datetime, str]:
    return dt.datetime(day.year, day.month, day.day), DATE_FORMAT


def _workbook(header: list[str], rows: Iterable[list[Any]]) -> bytes:
    """A grid's export: ``Sheet1``, the header in bold, then the rows. A cell is its value, or (value, number
    format); ``None`` is a truly empty cell."""
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Sheet1")
    bold = Font(bold=True)
    titles = [WriteOnlyCell(sheet, value=name) for name in header]
    for cell in titles:
        cell.font = bold
    sheet.append(titles)
    for row in rows:
        cells = []
        for value in row:
            if isinstance(value, tuple):
                cell = WriteOnlyCell(sheet, value=value[0])
                cell.number_format = value[1]
                cells.append(cell)
            else:
                cells.append(value)
        sheet.append(cells)
    book.properties.creator = "Apache POI"  # what E1's export writes
    book.properties.created = _WRITTEN
    buffer = io.BytesIO()
    book.save(buffer)
    return _steady(buffer.getvalue())


def _book(sheets: Iterable[tuple[str, list[str], Iterable[list[Any]], list[str] | None]]) -> bytes:
    """A workbook of several sheets, as ``_workbook`` writes one: (title, header, rows, a title row above the header
    or None)."""
    book = Workbook(write_only=True)
    bold = Font(bold=True)
    for title, header, rows, above in sheets:
        sheet = book.create_sheet(title)
        if above:
            sheet.append(above)
        names = [WriteOnlyCell(sheet, value=name) for name in header]
        for cell in names:
            cell.font = bold
        sheet.append(names)
        for row in rows:
            cells = []
            for value in row:
                cell = value
                if isinstance(value, tuple):
                    cell = WriteOnlyCell(sheet, value=value[0])
                    cell.number_format = value[1]
                cells.append(cell)
            sheet.append(cells)
    book.properties.created = _WRITTEN
    buffer = io.BytesIO()
    book.save(buffer)
    return _steady(buffer.getvalue())


def _steady(data: bytes) -> bytes:
    """The same bytes for the same content: a zip stamps each part with the time it was written, and the workbook's
    properties say when it was saved."""
    out, saved = io.BytesIO(), _WRITTEN.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            content = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                content = re.sub(rb"(<dcterms:modified[^>]*>)[^<]*", rb"\g<1>" + saved, content)
            target.writestr(zipfile.ZipInfo(info.filename, (1980, 1, 1, 0, 0, 0)), content, zipfile.ZIP_DEFLATED)
    return out.getvalue()


# --- the masters ---------------------------------------------------------------------------------


def _unit_categories(truth: Truth, unit: BusinessUnit) -> list[str]:
    """A business unit's 50 category codes (the master's columns, repeated on each of its accounts in the chart)."""
    it = len(unit.number) == 8
    codes = {2: "HQ", 3: "ADM", 4: truth.company.district, 6: "ADM", 8: "0", 11: "SVC" if it else "COR", 14: "N",
             15: "NR", 16: unit.status, 17: "ADM", 26: "C1", 32: "ADM", 34: "INH", 36: "ADM"}  # fmt: skip
    if it:
        codes |= {27: "11.02", 28: "11.08", 29: f"11.0{10 + int(unit.number[-1])}", 30: "11.21"}
    return [codes.get(n, BLANK) for n in range(1, 51)]


def _chart_row(truth: Truth, account: Account, unit: BusinessUnit, unit_codes: list[str]) -> list[Any]:
    detail = account.level >= 7 and account.object[:1] == OVERHEAD_CLASS
    codes = [BLANK] * 43
    if detail:
        codes[2] = f"G{account.object[1]}"  # the overhead group it reports under
        codes[9] = "Y" if account.object[:2] == "77" else BLANK  # may be claimed on an expense report
    taxable = "0" if account.level >= 7 and int(account.account_id) % 4 else BLANK
    description = (" " * account.level + account.description)[:30]
    return [
        _unit(account.business_unit), _text(account.object), _text(account.subsidiary), description,
        truth.company.number, str(account.level), _text(account.posting_edit), BLANK, account.account_id, BLANK,
        unit.name, taxable, None, *codes, *unit_codes, "0", "Not Restricted", None, BLANK,
    ]  # fmt: skip


def chart_xlsx(truth: Truth) -> bytes:
    """The chart of accounts (the account master's export), 110 columns."""
    units = {unit.number: unit for unit in truth.business_units}
    codes = {number: _unit_categories(truth, unit) for number, unit in units.items()}
    rows = (_chart_row(truth, a, units[a.business_unit], codes[a.business_unit]) for a in truth.accounts)
    return _workbook(CHART_HEADER, rows)


def business_units_xlsx(truth: Truth) -> bytes:
    """The business-unit master's export, 67 columns."""
    names = {unit.number: unit.name for unit in truth.business_units}
    rows = [
        [_unit(unit.number), unit.name, truth.company.number, truth.company.name, unit.level, unit.kind,
         *_unit_categories(truth, unit), _unit(unit.related), names[unit.related], unit.address_number,
         *[None] * 6, "0", "Not Restricted"]
        for unit in truth.business_units
    ]  # fmt: skip
    return _workbook(UNITS_HEADER, rows)


def suppliers_xlsx(truth: Truth) -> bytes:
    """The supplier master's export, 10 columns, by address number."""
    rows = [
        [s.number, s.name, _text(s.tax_id), _text(s.long_address), s.industry_class.rjust(9) if s.industry_class
         else BLANK, "V", _text(s.credit_message), BLANK, s.hold_payment, BLANK]
        for s in truth.suppliers
    ]  # fmt: skip
    return _workbook(SUPPLIERS_HEADER, rows)


def _check_digit(digits: str) -> str:
    """The digit that makes ``digits`` and it pass the Luhn formula: a business number's ninth."""
    total = 0
    for n, ch in enumerate(reversed(digits)):
        doubled = int(ch) * (1 if n % 2 else 2)
        total += doubled - 9 if doubled > 9 else doubled
    return str(-total % 10)


def vendor_tax_id(supplier: Supplier) -> str:
    """The tax ID the vendor information list holds for a supplier of the books, in the shapes such a list has: a
    business number with its program account for most that charge the GST (with spaces for some, the nine digits
    alone or another account of the same business for others), an EIN for a foreign one, a personal number for some
    people, a word or nothing for the rest. Invented from the supplier's number; a business number passes its check
    digit."""
    rng = random.Random(f"tax-id-{supplier.number}")
    eight = "7" + "".join(rng.choice("0123456789") for _ in range(7))
    number = eight + _check_digit(eight)
    if supplier.currency != "CAD":
        return f"{number[:2]}-{number[2:]}"
    if supplier.kind == "employee":
        return f"{number[:3]}-{number[3:5]}-{number[5:]}" if supplier.number % 3 == 0 else ""
    if supplier.kind == "remittance":
        return "GOVERNMENT"
    if not supplier.taxed:
        return ("", "N/A", number)[supplier.number % 3]
    shapes = (f"{number}RT0001", f"{number}RT0001", f"{number[:5]} {number[5:]} RT0001", number,
              f"{number} RT 0001", f"{number}RT0002")  # fmt: skip
    return shapes[rng.randrange(len(shapes))]


def _vendor_row(truth: Truth, rng: random.Random, number: int, name: str, lines: list[str], place: tuple[str, ...],
                tax_id: str, currency: str, unit: tuple[str, str]) -> list[Any]:  # fmt: skip
    """One row of the vendor information list; ``place``: (city, state, country, postal code)."""
    city, state, country, postal = place
    lines = (lines + [""] * 4)[:4]
    where = f"{city}, {state} {postal}".strip() if country else ",  "
    complete = "\n".join([name.strip(), *[text for text in lines if text], where, country, ""])
    mail = re.sub(r"[^a-z]+", "", name.lower())[:14] or "accounts"
    email = ("", f"ap@{mail}.{rng.choice(MAIL_DOMAINS)}", f"AR@{mail.upper()}.{rng.choice(MAIL_DOMAINS).upper()}",
             f"{mail} billing <billing@{mail}.{rng.choice(MAIL_DOMAINS)}>")[rng.randrange(4)]  # fmt: skip
    code, terms = VENDOR_TERMS[rng.randrange(len(VENDOR_TERMS))]
    paid = dt.datetime(truth.company.year, rng.randint(1, 12), rng.randint(1, 28))
    duns = "" if rng.randrange(3) else str(rng.randrange(10**8, 10**9))

    def text(*values: str) -> list[Any]:
        return [(value, TEXT_FORMAT) if value else None for value in values]

    return [number, *text(name, complete, *lines, city, state, country, postal, tax_id, currency),
            (paid, SHORT_DATE), *text(email), rng.choice((1, 2, 3, 7, 12, 31, 118, 1204)),
            *text(code, terms, *unit, duns, "V")]  # fmt: skip


def _vendor_rows(truth: Truth) -> list[list[Any]]:
    """The vendor information list's rows before they are sorted: the books' suppliers under their names as the
    supplier master has them (one in eleven stored with a space before it), then the other company's."""
    rows: list[list[Any]] = []
    units = [unit for unit in truth.business_units if unit.status == "ACT"] or truth.business_units
    cities = {"AB": "Edmonton", "BC": "Kamloops", "QC": "Trois-Rivieres", "WA": "Yakima", "MT": "Helena",
              "MN": "Duluth"}  # fmt: skip
    for n, s in enumerate(truth.suppliers):
        rng = random.Random(f"vendor-info-{s.number}")
        foreign = s.currency != "CAD"
        state = rng.choice(("WA", "MT", "MN")) if foreign else {"0.07": "BC", "0.09975": "QC"}.get(
            str(s.provincial_rate), "AB")  # fmt: skip
        postal = str(rng.randrange(10000, 99999)) if foreign else (
            f"{'TVG'[('AB', 'BC', 'QC').index(state)]}{rng.randrange(1, 9)}{rng.choice('ABCEGHJ')} "
            f"{rng.randrange(1, 9)}{rng.choice('KLMNPRS')}{rng.randrange(1, 9)}")  # fmt: skip
        street = f"{rng.randrange(100, 9900)} {rng.choice(('Alder St', 'Quarry Rd', '104 St NW', 'Ferry Rd'))}"
        lines = ([street], [f"PO BOX {rng.randrange(100, 999)}", street], ["", street], [])[rng.randrange(4)]
        unit = units[n % len(units)]
        name = f" {s.name}"[:40] if n % 11 == 3 else s.name
        rows.append(_vendor_row(truth, rng, s.number, name, lines, (cities[state], state, "US" if foreign else "CA",
                                                                    postal), vendor_tax_id(s), s.currency,
                                (unit.number, unit.name)))  # fmt: skip
    for n, (name, city, state, country, postal, tax_id, currency) in enumerate(OTHER_SUPPLIERS):
        rng = random.Random(f"vendor-info-other-{n}")
        lines = [f"{rng.randrange(10, 990)} {rng.choice(('Harbour Rd', 'Mill Lane', 'Station St'))}"] if n % 4 else []
        rows.append(_vendor_row(truth, rng, 900_001 + 7 * n, name, lines, (city, state, country, postal), tax_id,
                                currency, OTHER_UNIT))  # fmt: skip
    return rows


def vendor_info_xlsx(truth: Truth) -> bytes:
    """The vendor information list, 22 columns, by name as stored, a totals row last (only its payment count)."""
    rows = sorted(_vendor_rows(truth), key=lambda row: row[1][0])
    count = VENDOR_INFO_HEADER.index("Total Payment Count")
    totals: list[Any] = [None] * len(VENDOR_INFO_HEADER)
    totals[count] = sum(row[count] for row in rows)
    return _workbook(VENDOR_INFO_HEADER, [*rows, totals])


# --- the journal ---------------------------------------------------------------------------------


def _amount(amount: Decimal) -> str:
    """An amount as the report prints it: two decimals, no thousands separator, no zero before the point."""
    text = f"{amount:.2f}"
    return text[1:] if text.startswith("0.") else text


def _sides(amount: Decimal, both: bool = False) -> tuple[Decimal | None, Decimal | None]:
    """(debit, credit) of a signed amount; ``both``: the same amount on each side (a voucher that does not balance)."""
    if both:
        return abs(amount), abs(amount)
    return (amount, None) if amount > 0 else (None, -amount)


def _journal_lines(truth: Truth, voucher: Voucher) -> list[tuple]:
    """A voucher's lines in the journal: (account, description, debit, credit, remark, with the supplier or not).
    The coding lines, then for each pay item JDE's payable line and, when taxed, its GST line. A voucher that does
    not balance prints its coding lines as credits and the same amount on both sides of JDE's own lines."""
    company, odd = truth.company, voucher.oddity == "unbalanced"
    lines = []
    for line in voucher.lines:
        debit, credit = _sides(-line.amount if odd else line.amount)
        description = truth.account(line.account).description
        lines.append((line.account, description, debit, credit, line.remark, voucher.oddity != "no_address"))
    remark = voucher.lines[-1].remark
    payable = truth.account(join_account(company.main_business_unit, voucher.payable_object))
    clearing = truth.account(join_account(company.main_business_unit, company.gst_object))
    for item in voucher.pay_items:
        lines.append((payable.string, payable.description, *_sides(-item.gross, odd), remark, True))
        if item.tax:
            lines.append((clearing.string, clearing.description, *_sides(item.tax, odd), remark, True))
    return lines


def _trimmed(row: list[str]) -> list[str]:
    """A printed row ends at its last filled cell."""
    while row and not row[-1]:
        row = row[:-1]
    return row


def journal_rows(truth: Truth) -> list[list[str]]:
    """The Transaction Journal's rows, as the CSV holds them (titles, header, vouchers by G/L date, totals)."""
    company, at, cut = truth.company, JOURNAL_POSITIONS, JOURNAL_CUTS
    rows = [
        ["R09321"] + [""] * 7 + [company.group] + [""] * 9 + [f"1/14/{company.year + 1}", "09:41:07"],
        [""] * 8 + ["Transaction Journal"] + [""] * 9 + ["Page -", "1"],
        ["Company", "", company.name],
        ["Tax ID", "", company.tax_id],
        ["From", "", "", "Thru"],
        *JOURNAL_HEADER,
    ]
    debits = credits = Decimal(0)
    for voucher in truth.vouchers:
        supplier = truth.supplier(voucher.supplier)
        day = voucher.gl_date
        first = ["PV", company.number, f"{day.month}/{day.day}/{day.year}"]
        for n, (account, description, debit, credit, remark, named) in enumerate(_journal_lines(truth, voucher)):
            row = (first if n == 0 else ["", "", ""]) + [""] * 14
            row[at["account"]] = _padded(account)
            row[at["description"]] = description[: cut["description"]]
            row[at["debit"]] = _amount(debit) if debit is not None else ""
            row[at["credit"]] = _amount(credit) if credit is not None else ""
            row[at["remark"]] = remark[: cut["remark"]]
            if named:
                row[at["supplier_number"]] = str(supplier.number)
                row[at["supplier_name"]] = supplier.name[: cut["supplier_name"]]
            debits, credits = debits + (debit or 0), credits + (credit or 0)
            rows.append(_trimmed(row))
    totals = [_amount(debits), "", _amount(credits)]
    rows.append([""] * 9 + totals + [""] * 71 + [company.name])
    rows.append([""] * 7 + ["Grand Total", ""] + totals)
    return rows


def journal_csv(truth: Truth) -> bytes:
    """Report R09321 "Transaction Journal" (document type PV) saved as CSV: UTF-8 with a BOM, CRLF."""
    text = io.StringIO(newline="")
    csv.writer(text, lineterminator="\r\n").writerows(journal_rows(truth))
    return text.getvalue().encode("utf-8-sig")


# --- vouchers ------------------------------------------------------------------------------------


def voucher_headers_xlsx(truth: Truth, month: int | None = None) -> bytes:
    """The supplier ledger inquiry grid: one row per pay item, 56 columns, then a totals row with only the gross
    and open amounts. ``month``: only the vouchers with a G/L date in it (the screen is usually asked for one)."""
    company, rows = truth.company, []
    gross = open_ = Decimal(0)
    for voucher in truth.vouchers:
        if month and voucher.gl_date.month != month:
            continue
        supplier, order = truth.supplier(voucher.supplier), voucher.purchase_order
        offset = voucher.payable_object if voucher.payable_object == company.intercompany_object else ""
        clock = voucher.updated
        for item in voucher.pay_items:
            unpaid = item.gross if item.status != "P" else None
            gross, open_ = gross + item.gross, open_ + (unpaid or 0)
            rows.append([
                voucher.document, "PV", "Voucher", company.number, _date(voucher.invoice_date),
                _date(voucher.gl_date), _date(item.due_date), _number(item.gross), _number(unpaid),
                _number(item.foreign_gross), _number(item.foreign_gross if unpaid else None), item.status,
                PAY_STATUS[item.status], supplier.number, supplier.name[:30], voucher.invoice_number, company.number,
                voucher.batch, "V", "Voucher Entry", _date(voucher.batch_date), None, None, _text(order),
                "OP" if order else BLANK, "Purchase Order" if order else None, company.number if order else BLANK,
                item.number, None, "D", voucher.currency, None, BLANK, None, BLANK, None, "M" if order else BLANK,
                _unit(voucher.business_unit), _text(offset), BLANK, None, 0, None, None, "0",
                "Ineligible for Netting", BLANK, BLANK, BLANK, BLANK, None, 0, voucher.user,
                "EP0413M" if item.status == "P" else "R09801", _date(clock.date()),
                clock.hour * 10000 + clock.minute * 100 + clock.second,
            ])  # fmt: skip
    totals: list[Any] = [None] * len(HEADERS_HEADER)
    totals[7], totals[8] = _number(gross, always=True), _number(open_, always=True)
    return _workbook(HEADERS_HEADER, [*rows, totals])


def gl_distribution_xlsx(truth: Truth, voucher: Voucher) -> bytes:
    """A voucher's G/L distribution grid, 36 columns: its coding lines (net amounts; the purchase order and the tax
    fields only when it was matched to an order), then the blank entry row, which has only the G/L date (and the
    order)."""
    company, order, day = truth.company, voucher.purchase_order, _date(voucher.gl_date)
    matched = [company.number, "OP", order] if order else [BLANK, BLANK, BLANK]
    taxed = bool(order and voucher.tax)
    rows = [
        [_padded(line.account), truth.account(line.account).description, _number(line.amount), _text(line.remark),
         company.number, BLANK, BLANK, None, "AA", BLANK, "P", 1 if order else None, BLANK, *matched,
         "000" if order else BLANK, BLANK, BLANK, None, BLANK, day, BLANK, n, "001" if order else BLANK, BLANK, None,
         "V" if taxed else BLANK, company.tax_area if taxed else BLANK, 0, "1" if taxed else "0", " " * 12, BLANK,
         BLANK, BLANK, BLANK]
        for n, line in enumerate(voucher.lines, start=1)
    ]  # fmt: skip
    entry = [None] * 13 + [*matched, BLANK] + [None] * 4 + [day] + [None] * 8 + [BLANK] + [None] * 5
    return _workbook(DISTRIBUTION_HEADER, [*rows, entry])


def pay_items_xlsx(truth: Truth, voucher: Voucher) -> bytes:
    """A voucher's pay-item grid, 44 columns: where AP enters the tax (tax explanation code, tax area, taxable and
    tax amounts), with the bank account and the terms; then the empty next pay item."""
    company, rows = truth.company, []
    offset = voucher.payable_object if voucher.payable_object == company.intercompany_object else ""
    for item in voucher.pay_items:
        foreign = item.foreign_gross
        tax, taxable = (_number(item.tax), _number(item.taxable)) if item.tax else (None, None)
        rows.append([
            item.number, _number(foreign or item.gross), company.payment_terms, None, _text(voucher.lines[-1].remark),
            _date(item.due_date), item.status, "D", _number(None if item.status == "P" else foreign or item.gross),
            _padded(company.bank_account), voucher.supplier, _text(offset), _text(item.tax_code),
            _text(item.tax_area), tax, taxable, None, None, _number(foreign or item.taxable), BLANK, BLANK, None,
            BLANK, BLANK, BLANK, None, BLANK, BLANK, BLANK, BLANK, _number(item.gross), None, taxable, tax, None,
            _number(foreign), None, _number(foreign), None, None, 0, None, None, "0",
        ])  # fmt: skip
    following = [f"{len(voucher.pay_items) + 1:03d}", None, None, None, BLANK] + [None] * 39
    return _workbook(PAY_ITEMS_HEADER, [*rows, following])


def payment_history_xlsx(truth: Truth, voucher: Voucher) -> bytes:
    """A voucher's payment-history grid, 24 columns: one row per pay item that was paid."""
    rate = float(voucher.exchange_rate) if voucher.exchange_rate else None
    rows = [
        ["PV", voucher.document, truth.company.number, item.number, voucher.invoice_number, _date(item.due_date),
         voucher.supplier, None, _number(item.foreign_gross or item.gross), None, None, voucher.currency,
         _text(voucher.lines[-1].remark), "PT", rate, None, None, None, BLANK, BLANK, BLANK, BLANK, None, 0]
        for item in voucher.pay_items if item.status == "P"
    ]  # fmt: skip
    return _workbook(PAYMENTS_HEADER, rows)


def example_vouchers(truth: Truth) -> dict[str, Voucher]:
    """The vouchers whose three grids ``write_all`` writes, all paid and with GST: one split across business units,
    one of a single line with GST only, one matched to a purchase order (with PST or QST in the expense when there
    is one)."""
    plain = [v for v in truth.vouchers if not v.oddity and v.currency == "CAD" and v.pay_items[0].status == "P"]
    wanted = (
        ("split", lambda v: len(v.business_units) > 1 and len(v.lines) <= 6 and v.tax),
        ("gst_only", lambda v: len(v.lines) == 1 and v.tax and not v.provincial_tax and not v.purchase_order),
        ("purchase_order", lambda v: v.purchase_order and v.tax and v.provincial_tax),
        ("purchase_order", lambda v: v.purchase_order and v.tax),
    )
    found: dict[str, Voucher] = {}
    for label, fits in wanted:
        match = next((v for v in plain if fits(v)), None)
        if match and label not in found:
            found[label] = match
    return found


# --- open purchase order lines (D-264) ------------------------------------------------------------


@dataclass(frozen=True)
class OpenPoLine:
    """One open line of a purchase order, as JD Edwards' F4311 holds it."""

    order: int
    line: Decimal  # 12.000; a line split later 12.500
    supplier: int  # the address number
    description: str  # 30 characters at most
    ordered: Decimal
    unit_cost: Decimal
    uom: str
    account: str  # BusinessUnit.Object.Subsidiary
    company: str
    received: Decimal = Decimal(0)
    vouchered: Decimal = Decimal(0)  # the quantity matched on vouchers already: what is open is the rest
    order_type: str = "OP"
    currency: str = "CAD"
    supplier_name: str = ""
    order_date: dt.date = dt.date(2026, 9, 1)
    closed: bool = False  # JD Edwards closed it (next status 999)
    tax_flag: str = "Y"  # its Tax Y/N, explanation code and rate/area as the PO has them
    tax_code: str = "V"
    tax_area: str = "CDNGST"
    # A subcontract's line (order type OS, D-273): the percent held back of each progress billing (its order header's
    # PHPCRT, F4311 having none); its lump sum when it has no quantity or unit cost (``ordered`` and ``unit_cost`` 0),
    # and what was vouchered of it
    lump_sum: Decimal | None = None
    retainage: Decimal | None = None

    @property
    def open_quantity(self) -> Decimal:
        return self.ordered - self.vouchered

    @property
    def ordered_amount(self) -> Decimal:
        return self.lump_sum if self.lump_sum is not None else money(self.ordered * self.unit_cost)

    @property
    def open_amount(self) -> Decimal:
        """What is open: a lump sum less what was vouchered of it (``vouchered``, an amount then)."""
        if self.lump_sum is not None:
            return self.lump_sum - self.vouchered
        return money(self.open_quantity * self.unit_cost)


def open_po_lines(truth: Truth, orders: int = 4) -> list[OpenPoLine]:
    """``orders`` purchase orders of the books' suppliers that buy on POs (the first ones in use), each with two or
    three lines of goods on the supplier's accounts and a freight line on the first, some received; the numbers
    follow the books' last order numbers."""
    rng = random.Random("jde-open-po")
    buyers = [s for s in truth.suppliers if s.purchase_orders and s.kind == "trade" and s.currency == "CAD"
              and s.accounts and s.hold_payment == "N"][:orders]  # fmt: skip
    out = []
    for n, supplier in enumerate(buyers):
        order, line = 59000 + 17 * n, 1 + rng.randrange(3)
        for k in range(2 + rng.randrange(2)):
            account = truth.account(supplier.accounts[k % len(supplier.accounts)])
            ordered, cost = Decimal(rng.choice((4, 10, 24, 50, 100))), money(rng.uniform(4, 240))
            out.append(OpenPoLine(order, Decimal(line), supplier.number, account.description[:30].upper(), ordered,
                                  cost, rng.choice(("EA", "BX", "CS")), account.string, truth.company.number,
                                  received=ordered if rng.random() < 0.5 else Decimal(0)))  # fmt: skip
            line += 1
        out.append(OpenPoLine(order, Decimal(line), supplier.number, "FREIGHT", Decimal(1), money(rng.uniform(15, 90)),
                              "EA", supplier.accounts[0], truth.company.number))  # fmt: skip
    return out


def open_po_lines_xlsx(lines: Iterable[OpenPoLine]) -> bytes:
    """The open lines as Open Order Inquiry's grid exports them: the order company and status codes as text, the line
    number a number with three decimals, a received line at status 400 (next: voucher match, 510)."""
    rows = []
    for li in lines:
        received = li.received >= li.ordered and li.received > 0
        rows.append([
            li.order, li.order_type, li.company, (float(li.line), LINE_FORMAT), li.supplier, li.description,
            _number(li.ordered), _number(li.open_quantity), _number(money(li.open_quantity * li.unit_cost)),
            (float(li.unit_cost), COST_FORMAT), li.uom, _padded(li.account), "400" if received else "220",
            "510" if received else "400", li.currency, _number(li.received),
        ])  # fmt: skip
    return _workbook(OPEN_PO_HEADER, rows)


def order_details_xlsx(lines: Iterable[OpenPoLine], base: str = "CAD", rate: Decimal = Decimal("1.35"),
                       short: bool = False) -> bytes:  # fmt: skip
    """The open lines as Work With Order Details (P4310, W4310G) exports them, the columns of ``ORDER_DETAILS_HEADER``
    (``short``: ``ORDER_DETAILS_SHORT``, no quantity, unit cost or unit of measure): what is left to receive, a line's
    line type J (a G/L account line), its tax as the PO has it; an order in another currency than ``base`` with its
    foreign columns filled and its base amounts at ``rate``, a domestic one with them zero. The order's own number
    and line are not its "Original" or "Related" ones (another order's, here made up apart). Of a name the grid has
    twice ("Client Code", "Long Description") the first is the line's, the second another text."""
    rows = []
    for li in lines:
        foreign = li.currency != base

        def at_base(amount: Decimal, foreign: bool = foreign) -> Any:
            return _number(money(amount * rate) if foreign else amount)

        def own(amount: Decimal, foreign: bool = foreign) -> Any:
            return _number(amount if foreign else Decimal(0))

        open_amount, ordered = money(li.open_quantity * li.unit_cost), money(li.ordered * li.unit_cost)
        last, nxt = ("999", "999") if li.closed else ("400", "510") if li.received >= li.ordered > 0 else ("220", "400")
        business_unit, code = split_account(li.account)
        obj, _, sub = code.partition(".")
        cost = money(li.unit_cost * rate) if foreign else li.unit_cost
        cells: dict[str, Any] = {
            "Order Number": li.order,
            "Quantity To Receive": _number(li.open_quantity),
            "UM": li.uom,
            "Amount To Receive": at_base(open_amount),
            "Ship To": li.company + "0",
            "Or Ty": li.order_type,
            "Order Co": li.company,
            "Change Order": "000",
            "Supplier Number": li.supplier,
            "Supplier Name": _text(li.supplier_name),
            "Line Description": li.description,
            "Ln Ty": "J",
            "Account Number": _padded(li.account),
            "Cost Center": _unit(business_unit),
            "Obj Acct": obj,
            "Sub": _text(sub),
            "Base Curr": base,
            "Foreign Amount To Receive": own(open_amount),
            "Buyer Number": 4400,
            "Transaction Originator": "BUYER1",
            "Curr": li.currency,
            "Unit Cost": (float(cost), COST_FORMAT),
            "Foreign Unit Cost": (float(li.unit_cost) if foreign else 0.0, COST_FORMAT),
            "Order Date": _date(li.order_date),
            "Request Date": _date(li.order_date),
            "G/L Date": _date(li.order_date),
            "Last Status": last,
            "Next Status": nxt,
            "Original Ordered Amount": at_base(ordered),
            "Original Ordered Foreign Amount": own(ordered),
            "Original Number": li.order + 9000,
            "Original Type": "OR",
            "Original Co": li.company,
            "Original Line": (float(li.line) + 100, LINE_FORMAT),
            "Related Number": li.order + 7000,
            "Related Type": "OQ",
            "Related Co": li.company,
            "Related Line": (float(li.line) + 50, LINE_FORMAT),
            "Line Number": (float(li.line), LINE_FORMAT),
            "Tax Y/N": li.tax_flag,
            "Tax Expl": li.tax_code,
            "Tax Rate/Area": li.tax_area,
            # (the short grid's description; beside a Line Description, the longer text)
            "Long Description": li.description if short else f"{li.description} (full text)",
        }
        seen: set[str] = set()
        row = []
        for name in ORDER_DETAILS_SHORT if short else ORDER_DETAILS_HEADER:
            again = name in seen and name == "Long Description"
            row.append(f"ITEM {li.order}-{li.line}" if again else cells.get(name, BLANK))
            seen.add(name)
        rows.append(row)
    return _workbook(ORDER_DETAILS_SHORT if short else ORDER_DETAILS_HEADER, rows)


# --- the master workbook (D-266) -------------------------------------------------------------------


def _titles(key: str) -> list[str]:
    return [title for _field, title in BUILD_SHEET[key]]


def _rows_of(key: str, records: Iterable[dict[str, Any]]) -> list[list[Any]]:
    """Each record ({field: value}) as a row of the build sheet's columns for ``key`` (a field not given: blank)."""
    return [[record.get(field) for field, _title in BUILD_SHEET[key]] for record in records]


def _master_chart(truth: Truth) -> list[list[Any]]:
    return _rows_of("chart", ({"GMCO": truth.company.number, "GMMCU": _unit(a.business_unit), "GMOBJ": a.object,
                               "GMSUB": a.subsidiary or None, "GMDL01": a.description[:30], "GMLDA": str(a.level),
                               "GMPEC": a.posting_edit or None, "GMAID": a.account_id, "GMCRCD": "CAD"}
                              for a in truth.accounts))  # fmt: skip


def _master_units(truth: Truth) -> list[list[Any]]:
    return _rows_of("units", ({"MCMCU": _unit(u.number), "MCDL01": u.name, "MCCO": truth.company.number,
                               "MCSTYL": u.kind, "MCPECC": None if u.status == "ACT" else "N", "MCLDM": u.level,
                               "MCADDS": "AB"} for u in truth.business_units))  # fmt: skip


def _master_suppliers(truth: Truth) -> list[list[Any]]:
    """The books' suppliers with what the vendor information list says of each (its tax ID, currency, terms code,
    address and e-mail), by address number."""
    info = {row[0]: [cell[0] if isinstance(cell, tuple) else cell for cell in row] for row in _vendor_rows(truth)}
    records = []
    for s in truth.suppliers:
        row = info[s.number]  # number, name, complete, address 1-4, city, state, country, postal, tax ID, currency,
        records.append({"ABAN8": s.number, "ABALPH": s.name, "ABTAX": row[11], "ABAT1": "V",  # paid, e-mail, ...
                        "A6HDPY": s.hold_payment, "A6CRRP": row[12], "A6TRAP": row[16],
                        **{f"ALADD{n}": row[2 + n] for n in range(1, 5)}, "ALCTY1": row[7], "ALADDS": row[8],
                        "ALADDZ": row[10], "ALCTR": row[9], "EAEMAL": row[14],
                        "ABTAXC": "P" if s.kind == "employee" else "C", "A6PYIN": "T" if s.number % 2 else None,
                        "A6APC": "ZZIC" if s.kind == "affiliate" else None})  # fmt: skip
    return _rows_of("supplier_master", records)


def _master_ledger(truth: Truth, half: int) -> list[list[Any]]:
    """The supplier ledger's pay items of the vouchers with a G/L date in the first half year (``half`` 1) or the
    second (2)."""
    company, records = truth.company, []
    for v in truth.vouchers:
        if (v.gl_date.month > 6) + 1 != half:
            continue
        supplier = truth.supplier(v.supplier)
        for item in v.pay_items:
            records.append({"RPDOC": v.document, "RPDCT": "PV", "RPKCO": company.number, "RPSFX": item.number,
                            "RPSFXE": 0, "RPAN8": supplier.number, "RPALPH": supplier.name,
                            "RPVINV": v.invoice_number, "RPDIVJ": _date(v.invoice_date), "RPDGJ": _date(v.gl_date),
                            "RPDDJ": _date(item.due_date), "RPAG": _number(item.gross),
                            "RPAAP": _number(item.gross if item.status != "P" else Decimal(0)),
                            "RPACR": _number(item.foreign_gross or Decimal(0)), "RPCRCD": v.currency,
                            "RPICU": v.batch, "RPPST": item.status, "RPPO": v.purchase_order or None,
                            "RPPDCT": "OP" if v.purchase_order else None,
                            "RPPKCO": company.number if v.purchase_order else None,
                            "RPMCU": _unit(v.business_unit)})  # fmt: skip
    return _rows_of("vouchers", records)


# How a pull's G/L lines are shaped (``pull_rows``' ``gl_shape``, ``volume_pull``'s, ``jde_group.GroupBooks``'):
# GL_MADE_UP, each voucher's coding lines and tax lines under its own document type and no payable line, the shape
# every test and the rehearsal ran first; or as JD Edwards posts a voucher (J-90): its distribution lines alone under
# its own type, a tax-account line keyed by hand among them on one taxed voucher in HAND_KEYED_EVERY, and the payable
# and tax lines the post adds as automatic entries (document type AE, the voucher's company and number, their own
# line numbers from 1), left out of the pull (GL_POSTED) or in it (GL_POSTED_AE).
GL_MADE_UP, GL_POSTED, GL_POSTED_AE = "made-up", "posted", "posted+ae"
GL_SHAPES = (GL_MADE_UP, GL_POSTED, GL_POSTED_AE)
HAND_KEYED_EVERY = 300


def posted_lines(records: list[dict[str, Any]], payable: list[dict[str, Any]], tax_objects: Iterable[str],
                 shape: str = GL_MADE_UP, hand_keyed: bool = False) -> list[dict[str, Any]]:  # fmt: skip
    """A voucher's G/L records as ``shape`` has them (``GL_SHAPES``): ``records``, its coding and tax lines in the
    made-up shape (its tax lines told by their object, ``tax_objects``), and ``payable``, the payable lines the post
    adds (records of the voucher's own, numbered after them). ``hand_keyed``: its tax lines keyed by hand among its
    distribution lines, the post adding none."""
    if shape == GL_MADE_UP or not records:
        return records
    taxes = set(tax_objects)

    def taxed(record: dict[str, Any]) -> bool:
        return split_code(split_account(str(record["GLANI"]))[1])[0] in taxes

    def number(n: int) -> Any:
        return f"{n}.0" if isinstance(records[0]["GLJELN"], str) else float(n)

    own = [r for r in records if hand_keyed or not taxed(r)]
    out = [{**r, "GLJELN": number(n)} for n, r in enumerate(own, 1)]
    if shape == GL_POSTED_AE:
        entries = [*payable, *(r for r in records if not hand_keyed and taxed(r))]
        out += [{**r, "GLDCT": AUTOMATIC_TYPE, "GLJELN": number(n), "GLEXR": "", "GLSBL": None, "GLSBLT": None,
                 "GLU": None} for n, r in enumerate(entries, 1)]  # fmt: skip
    return out


AUTOMATIC_TYPE = "AE"  # the document type of the post's automatic entries (J-90)


def _master_gl_lines(truth: Truth, half: int, shape: str = GL_MADE_UP) -> list[list[Any]]:
    """The vouchers' G/L lines of a half year, one signed amount each, the account as business unit.object.subsidiary:
    the coding lines and the GST lines, without the payable lines (left out, as the build sheet asks); or as JD
    Edwards posts them (``shape``: ``posted_lines``)."""
    company, records = truth.company, []
    payables = {company.payable_object, company.intercompany_object}
    taxed = 0
    for v in truth.vouchers:
        hand_keyed = bool(v.tax) and taxed % HAND_KEYED_EVERY == 0
        taxed += bool(v.tax)
        if (v.gl_date.month > 6) + 1 != half:
            continue
        supplier = truth.supplier(v.supplier)
        number = 0
        lines, payable = [], []
        for account, description, debit, credit, remark, named in _journal_lines(truth, v):
            record = {"GLDOC": v.document, "GLDCT": "PV", "GLKCO": company.number, "GLDGJ": _date(v.gl_date),
                      "GLJELN": float(number + 1), "GLANI": account, "GMDL01": description,
                      "GLAA": float((debit or 0) - (credit or 0)), "GLEXA": supplier.name, "GLEXR": remark,
                      "GLAN8": supplier.number if named else None, "ABALPH": supplier.name if named else None,
                      "GLVINV": v.invoice_number, "GLPO": v.purchase_order or None,
                      "GLCRCD": v.currency, "GLLT": "AA"}  # fmt: skip
            if split_account(account)[1].partition(".")[0] in payables:
                payable.append(record)
                continue
            number += 1
            lines.append(record)
        records += posted_lines(lines, payable, (company.gst_object,), shape, hand_keyed)
    return _rows_of("gl_lines", records)


def _master_po_lines(lines: Iterable[OpenPoLine]) -> list[list[Any]]:
    records = []
    for li in lines:
        business_unit, code = split_account(li.account)
        obj, _, sub = code.partition(".")
        received = li.received >= li.ordered > 0
        lump = li.lump_sum is not None  # (a subcontract's lump sum: no quantity, no unit cost, D-273)
        records.append({"PDDOCO": li.order, "PDDCTO": li.order_type, "PDKCOO": li.company, "PDSFXO": "000",
                        "PDLNID": (float(li.line), LINE_FORMAT), "PDAN8": li.supplier,
                        "ABALPH": li.supplier_name or None, "PDDSC1": li.description, "PDLNTY": "J", "PDUOM": li.uom,
                        "PDUORG": _number(li.ordered), "PDUOPN": _number(Decimal(0) if lump else li.open_quantity),
                        "PDUREC": _number(li.received), "PDPRRC": (float(li.unit_cost), COST_FORMAT),
                        "PDAEXP": _number(li.ordered_amount), "PDAOPN": _number(li.open_amount), "PDANI": li.account,
                        "PDOMCU": _unit(business_unit), "PDOBJ": obj, "PDSUB": sub or None, "PDTX": li.tax_flag,
                        "PDEXR1": li.tax_code, "PDTXA1": li.tax_area, "PDLTTR": "400" if received else "220",
                        "PDNXTR": "510" if received else "400", "PDCRCD": li.currency,
                        "PDTRDJ": _date(li.order_date),
                        "PHPCRT": _number(li.retainage) if li.retainage is not None else None,
                        "PHRETI": "Y" if li.retainage is not None else None})  # fmt: skip
    return _rows_of("purchase_orders", records)


def _master_receivers(lines: Iterable[OpenPoLine]) -> list[list[Any]]:
    """The receipts of the open PO lines (F43121 queried in ReportsNow, the build sheet's receivers): a line received
    has one receipt row (match type 1, J-54) of what it received, its open part what is not vouchered yet."""
    records = []
    for n, li in enumerate(li for li in lines if li.received > 0):
        cost = li.unit_cost
        records.append({"PRMATC": "1", "PRDOCO": li.order, "PRDCTO": li.order_type, "PRKCOO": li.company,
                        "PRSFXO": "000", "PRLNID": (float(li.line), LINE_FORMAT), "PRNLIN": 1,
                        "PRDOC": 71000 + n, "PRDCT": "OV", "PRKCO": li.company, "PRUREC": _number(li.received),
                        "PRAREC": _number(money(li.received * cost)),
                        "PRUOPN": _number(li.received - li.vouchered),
                        "PRAOPN": _number(money((li.received - li.vouchered) * cost)),
                        "PRRCDJ": _date(li.order_date + dt.timedelta(days=7)), "PRPRRC": (float(cost), COST_FORMAT),
                        "PRCRCD": li.currency})  # fmt: skip
    return _rows_of("receivers", records)


AAI_OFFSET = "ZIC"  # the made-up G/L offset of the companies of the group (their payable: PCZIC)


def _master_aais(truth: Truth) -> list[list[Any]]:
    """The made-up company's AAIs (F0012, the build sheet's aai) as company 00000 keeps them (J-46): the trade payable
    (PC), the group's (PCZIC), the tax (PT) and the bank (PB, on the main business unit)."""
    company = truth.company
    bank, unit = company.bank_account.split(".")[1], _unit(company.main_business_unit)
    items = (("PC", "", company.payable_object, "Accounts payable - trade"),
             (f"PC{AAI_OFFSET}", "", company.intercompany_object, "Accounts payable - group companies"),
             ("PT", "", company.gst_object, "GST paid"), ("PB", unit, bank, "Bank"))  # fmt: skip
    records = ({"KGITEM": item, "KGCO": "00000", "KGMCU": mcu or None, "KGOBJ": obj, "KGSUB": None, "KGDL01": words,
                "KGSEQN": n} for n, (item, mcu, obj, words) in enumerate(items, 1))  # fmt: skip
    return _rows_of("aai", records)


def _master_fiscal(truth: Truth) -> list[list[Any]]:
    """The made-up company's fiscal date pattern (F0008, the build sheet's fiscal): the regular pattern R of its year,
    a period a month ending on the month's last day, periods 13 and 14 not used (J-61)."""
    year = truth.company.year
    ends = [dt.date(year + month // 12, month % 12 + 1, 1) - dt.timedelta(days=1) for month in range(1, 13)]
    record = {"CDDTPN": "R", "CDDFYJ": _date(dt.date(year, 1, 1)),
              **{f"CDD{n:02d}J": _date(day) for n, day in enumerate(ends, 1)}}  # fmt: skip
    return _rows_of("fiscal", [record])


def po_lines_report_xlsx(lines: Iterable[OpenPoLine]) -> bytes:
    """The open PO lines as the build sheet's report 6 gives them (F4311 queried in ReportsNow, titled as
    ``BUILD_SHEET`` says), its order types only (``BUILD_SHEET_ORDER_TYPES``: purchase orders, subcontracts...)."""
    kept = [li for li in lines if li.order_type in BUILD_SHEET_ORDER_TYPES]
    return _workbook(_titles("purchase_orders"), _master_po_lines(kept))


def master_workbook_xlsx(truth: Truth, lines: Iterable[OpenPoLine] | None = None,
                         companies: Iterable[dict[str, str]] = (), display: bool = False) -> bytes:  # fmt: skip
    """Every report of the build sheet in one workbook, a sheet each (``MASTER_SHEETS``), titled as the build sheet
    says; the open PO lines ``lines`` (``open_po_lines`` when None); with ``companies`` (report 9's rows: CCCO,
    CCNAME, CCCRCD, ALCTR; ``jde_group``), a sheet "Companies" first. The chart's header is under a title row; a last
    sheet of notes is no report. With ``display``, every cell is text as a report writer displays it (``report``)."""
    lines = open_po_lines(truth) if lines is None else lines
    terms = [{"PNPTC": code, "PNPTD": words, "PNDCP": pct, "PNDCD": days, "PNNDTP": net}
             for code, words, pct, days, net in TERMS_TABLE]  # fmt: skip
    areas = [{"TATXA1": area, "TATAXA": words, **{f"TATA{n}": 9000 + n for n, _r in enumerate(rates, 1)},
              **{f"TATXR{n}": rate for n, rate in enumerate(rates, 1)}, "TAEFTJ": _date(dt.date(2013, 4, 1)),
              "TAEFDJ": _date(dt.date(2040, 12, 31))} for area, words, rates in TAX_AREA_ROWS]  # fmt: skip
    rows = {"chart": _master_chart(truth), "units": _master_units(truth), "supplier_master": _master_suppliers(truth),
            "purchase_orders": _master_po_lines(lines), "payment_terms": _rows_of("payment_terms", terms),
            "tax_areas": _rows_of("tax_areas", areas)}  # fmt: skip
    halves = {"Ledger Jan-Jun": _master_ledger(truth, 1), "Ledger Jul-Dec": _master_ledger(truth, 2),
              "GL lines H1": _master_gl_lines(truth, 1), "GL lines H2": _master_gl_lines(truth, 2)}  # fmt: skip
    sheets = [(title, *report(key, halves.get(title) or rows[key], display),
               [f"{truth.company.name}: account master (F0901)"] if key == "chart" else None)
              for title, key in MASTER_SHEETS]  # fmt: skip
    if companies:
        sheets.insert(0, ("Companies", *report("companies", _rows_of("companies", companies), display), None))
    notes = [["Queried in ReportsNow from the build sheet."], *([words] for words in BUILD_SHEET_FILTERS.values())]
    sheets.append(("Notes", ["Note"], notes, None))
    return _book(sheets)


# The JD Edwards table each report of the build sheet is queried from: a pull's CSV file is named by it
# (``pull_csvs``), as the ``jde import`` command reads a file name's table when the columns leave a tie.
PULL_TABLES = {"companies": "F0010", "chart": "F0901", "units": "F0006", "payment_terms": "F0014",
               "tax_areas": "F4008", "supplier_master": "F0101", "vouchers": "F0411", "gl_lines": "F0911",
               "purchase_orders": "F4311", "receivers": "F43121", "aai": "F0012",
               "fiscal": "F0008"}  # fmt: skip
PULL_PART_ROWS = 10_000  # the rows of one CSV file of a pull at most: a table of more comes in parts


# A report writer's display format (``display``): each field's decimals, a leading minus and no leading zero under 1
# ('.00', '-86.40', '.999'), a date month first ('MM/DD/YYYY') and empty when unset, the pay item '001'.
DISPLAY_DECIMALS = {
    **dict.fromkeys(("RPAG", "RPAAP", "RPACR", "GLAA", "PDAEXP", "PDAOPN", "PDFEA", "PDFAP", "PRAREC", "PRAOPN"), 2),
    **dict.fromkeys((f"TATXR{n}" for n in range(1, 6)), 3), "PDLNID": 3, "PRLNID": 3, "GLJELN": 1,
    **dict.fromkeys(("PDUORG", "PDUOPN", "PDUREC", "PRUREC", "PRUOPN", "GLU", "PDPRRC", "PRPRRC", "PDFRRC"), 4),
}  # fmt: skip
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")  # a date as a volume record writes it
# (columns a report writer's display format adds to a report: none now, the G/L lines' line extension, F0911's EXTL,
# being the build sheet's own, blank on an ordinary line)
DISPLAY_MORE: dict[str, tuple[tuple[str, str], ...]] = {}


def _display_cell(name: str, value: Any) -> str:
    """A cell of field ``name`` as a report writer displays it (``DISPLAY_DECIMALS``)."""
    value = value[0] if isinstance(value, tuple) else value
    if value is None or value == "":
        return ""
    if isinstance(value, dt.datetime | dt.date):
        return value.strftime("%m/%d/%Y")
    if name == "RPSFX":
        return f"{int(value):03d}"
    places = DISPLAY_DECIMALS.get(name)
    if places is None:
        return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
    shown = f"{Decimal(str(value)):.{places}f}"
    return re.sub(r"^(-?)0\.", r"\1.", shown)


def report(key: str, rows: Iterable[list[Any]], display: bool = False) -> tuple[list[str], list[list[Any]]]:
    """Report ``key``'s column titles and rows, as they are (a cell its value, or (value, number format)) or, with
    ``display``, every cell a report writer's text (``_display_cell``) and the columns it adds (``DISPLAY_MORE``)."""
    if not display:
        return _titles(key), list(rows)
    fields = [*BUILD_SHEET[key], *DISPLAY_MORE.get(key, ())]
    titles = [title for _field, title in fields]
    return titles, [[_display_cell(name, cell) for (name, _t), cell in itertools.zip_longest(fields, row)]
                    for row in rows]  # fmt: skip


def _csv_cell(value: Any) -> str:
    """A cell of the build sheet's reports as a CSV export writes it: a number as it reads (12.000 as 12), a date as
    YYYY-MM-DD, nothing as blank."""
    value = value[0] if isinstance(value, tuple) else value
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def pull_rows(truth: Truth, lines: Iterable[OpenPoLine] | None = None, companies: Iterable[dict[str, str]] = (),
              gl_shape: str = GL_MADE_UP) -> dict[str, list[list[Any]]]:  # fmt: skip
    """{report: its rows} of every report of the build sheet, as ``master_workbook_xlsx`` writes them (the ledger and
    the G/L lines of the whole year, each voucher's rows together, as ``gl_shape`` has them: ``GL_SHAPES``), the
    receipts of the open PO lines, the AAIs and the fiscal date pattern; the companies only when given."""
    lines = list(open_po_lines(truth) if lines is None else lines)
    workbook = {"chart": _master_chart(truth), "units": _master_units(truth),
                "supplier_master": _master_suppliers(truth),
                "vouchers": _master_ledger(truth, 1) + _master_ledger(truth, 2),
                "gl_lines": _master_gl_lines(truth, 1, gl_shape) + _master_gl_lines(truth, 2, gl_shape),
                "purchase_orders": _master_po_lines(lines), "receivers": _master_receivers(lines),
                "aai": _master_aais(truth), "fiscal": _master_fiscal(truth),
                "payment_terms": _rows_of("payment_terms", [
                    {"PNPTC": code, "PNPTD": words, "PNDCP": pct, "PNDCD": days, "PNNDTP": net}
                    for code, words, pct, days, net in TERMS_TABLE]),
                "tax_areas": _rows_of("tax_areas", [
                    {"TATXA1": area, "TATAXA": words, **{f"TATA{n}": 9000 + n for n, _r in enumerate(rates, 1)},
                     **{f"TATXR{n}": rate for n, rate in enumerate(rates, 1)}, "TAEFTJ": _date(dt.date(2013, 4, 1)),
                     "TAEFDJ": _date(dt.date(2040, 12, 31))} for area, words, rates in TAX_AREA_ROWS])}  # fmt: skip
    if companies := list(companies):
        workbook = {"companies": _rows_of("companies", companies), **workbook}
    return workbook


def write_pull(folder: str | Path, key: str, rows: list[list[Any]], company: str,
               part_rows: int = PULL_PART_ROWS, display: bool = False) -> list[Path]:  # fmt: skip
    """One report's rows (``key`` of ``BUILD_SHEET``) as a pull writes them: CSV files (UTF-8 with its mark, CRLF) of
    at most ``part_rows`` rows each, the column titles on each, named ``<table>_<company>_P01.csv``,
    ``..._P02.csv``; a part cut wherever the rows reach the count, a voucher's rows split across two parts too. With
    ``display``, every cell as a report writer displays it (``report``). Returns the files written."""
    out, written = Path(folder), []
    out.mkdir(parents=True, exist_ok=True)
    titles, rows = report(key, rows, display)
    for n, start in enumerate(range(0, max(len(rows), 1), part_rows), 1):
        text = io.StringIO()
        writer = csv.writer(text, lineterminator="\r\n")
        writer.writerow(titles)
        writer.writerows([_csv_cell(cell) for cell in row] for row in rows[start : start + part_rows])
        path = out / f"{PULL_TABLES[key]}_{company}_P{n:02d}.csv"
        path.write_bytes(text.getvalue().encode("utf-8-sig"))
        written.append(path)
    return written


def pull_csvs(folder: str | Path, truth: Truth, part_rows: int = PULL_PART_ROWS,
              lines: Iterable[OpenPoLine] | None = None, companies: Iterable[dict[str, str]] = (),
              display: bool = False, gl_shape: str = GL_MADE_UP) -> dict[str, list[Path]]:  # fmt: skip
    """Every report of the build sheet (``pull_rows``, its G/L lines as ``gl_shape`` has them) as a pull of JD
    Edwards' tables writes it, in ``folder``: a report in CSV files of at most ``part_rows`` rows (``write_pull``; with
    ``display``, as a report writer displays each cell). Returns {report: its files}."""
    return {key: write_pull(folder, key, rows, truth.company.number, part_rows, display)
            for key, rows in pull_rows(truth, lines, companies, gl_shape).items()}  # fmt: skip


# --- A group's year at a large group's size (``jde_company.Volume``) -----------------------------------------------
# Too many rows to hold: each table is drawn and written a row at a time into its CSV parts (``_Parts``), each voucher
# from its own seed (``_volume_voucher``), so a refresh draws the same voucher again and changes some of its rows.

VOLUME_OBJECTS = ("2110", "2420", *(str(5000 + 10 * k) for k in range(1, 39)))  # the payable, the GST, 38 costs
VOLUME_PER_UNIT = 1 + 2 * len(VOLUME_OBJECTS)  # a business unit's rows of the chart: its title, each object twice
VOLUME_YEAR = 2025
# A remark is a task and a thing (and one in four a lot number): 3,000 phrases, 30,000 forms, as varied as AP's own
VOLUME_TASKS = ("Supply", "Deliver", "Rent", "Repair", "Install", "Haul", "Test", "Service", "Clean", "Inspect",
                "Replace", "Pump", "Cut", "Weld", "Paint", "Seal", "Grade", "Pour", "Survey", "Remove", "Store",
                "Move", "Mark", "Flag", "Patch", "Fit", "Load", "Wash", "Mount", "Wire", "Tune", "Drain", "Coat",
                "Sand", "Frame", "Lay", "Trim", "Fix", "Hire", "Buy", "Order", "Return", "Rebuild", "Check", "Fill",
                "Set", "Hang", "Strip", "Bore", "Lift")  # fmt: skip
VOLUME_ITEMS = ("rebar", "lumber", "gravel", "sand", "concrete", "pipe", "valves", "fittings", "cable", "conduit",
                "lights", "fencing", "barriers", "signs", "cones", "pumps", "hoses", "filters", "tires", "batteries",
                "diesel", "propane", "oil", "grease", "gloves", "vests", "helmets", "boots", "ladders", "scaffold",
                "forms", "anchors", "bolts", "nails", "screws", "drywall", "paint", "sealant", "membrane", "culverts",
                "manholes", "grates", "asphalt", "topsoil", "sod", "trees", "heaters", "fans", "generator", "loader",
                "excavator", "crane", "trailer", "truck", "skid steer", "compactor", "welder", "radios", "laptops",
                "toner")  # fmt: skip
VOLUME_PHRASES = len(VOLUME_TASKS) * len(VOLUME_ITEMS)
VOLUME_CREDITS = 0.02  # the vouchers that are debit memos (PD, J-12): every amount negative
VOLUME_VOIDS = 0.01  # the vouchers voided (J-11, J-27): their pay items flagged, their G/L lines reversed later
VOLUME_WORDS = ("NORTHGATE", "BRAMBLE", "COPPERLINE", "STILLWATER", "IRONWOOD", "LARKSPUR", "FERNHILL", "GALEWAY")
_ORDER_BASE, _DOCUMENT_BASE, _RECEIPT_BASE = 500_000, 1_000_000, 8_000_000


class _Parts:
    """One table written as a pull's CSV parts (``<table>_<label>_P01.csv`` on, UTF-8 with its mark, CRLF, the build
    sheet's titles on each), ``part_rows`` rows a part at most, a record ({field: text}) at a time; with ``display``,
    each cell as a report writer displays it (``_display_cell``: its date, written YYYY-MM-DD, month first)."""

    def __init__(self, folder: Path, key: str, label: str, part_rows: int, display: bool = False) -> None:
        self.folder, self.key, self.label, self.part_rows, self.display = folder, key, label, part_rows, display
        self.fields = [name for name, _title in BUILD_SHEET[key]]
        self.files: list[Path] = []
        self.rows = 0
        self._out: Any = None
        self._writer: Any = None

    def write(self, record: dict[str, Any]) -> None:
        if self.rows % self.part_rows == 0:
            self.close()
            path = self.folder / f"{PULL_TABLES[self.key]}_{self.label}_P{len(self.files) + 1:02d}.csv"
            self._out = path.open("w", encoding="utf-8-sig", newline="")
            self._writer = csv.writer(self._out, lineterminator="\r\n")
            self._writer.writerow(_titles(self.key))
            self.files.append(path)
        if self.display:
            self._writer.writerow([_display_cell(name, _volume_value(record.get(name))) for name in self.fields])
        else:
            self._writer.writerow([_csv_cell(record.get(name)) for name in self.fields])
        self.rows += 1

    def close(self) -> None:
        if self._out is not None:
            self._out.close()
            self._out = None


def _volume_value(value: Any) -> Any:
    """A volume record's cell as ``_display_cell`` takes it: a date written YYYY-MM-DD as the date it is."""
    if isinstance(value, str) and ISO_DAY.fullmatch(value):
        return dt.date.fromisoformat(value)
    return value


def _cents(amount: Decimal) -> str:
    return f"{amount:.2f}"


@functools.lru_cache(maxsize=16)
def _volume_units(volume: Volume, company: str) -> tuple[str, ...]:
    """A company's business units: its number's last three digits and five more ("21000001")."""
    each = max(1, volume.chart_rows // (len(volume.companies) * VOLUME_PER_UNIT))
    return tuple(f"{company[-3:]}{k:05d}" for k in range(1, each + 1))


def _volume_currency(volume: Volume, company: str) -> str:
    return "USD" if company == volume.companies[-1] else "CAD"


def _volume_supplier(k: int) -> dict[str, Any]:
    us = k % 10 == 9
    return {"ABAN8": str(100_000 + k), "ABALPH": f"{VOLUME_WORDS[k % len(VOLUME_WORDS)]} SUPPLY {k:05d} LTD",
            "ABTAX": "" if us else f"{100_000_000 + k * 7:09d}RT0001", "ABAT1": "V", "A6CRRP": "USD" if us else "CAD",
            "A6TRAP": "N", "A6TXA2": "" if us else "AB-GST", "A6EXR2": "E" if us else "V",
            "ALADD1": f"{100 + k % 900} {VOLUME_WORDS[k % 7]} ROAD", "ALCTY1": "Seattle" if us else "Calgary",
            "ALADDS": "WA" if us else "AB", "ALADDZ": "98101" if us else "T2E 7H1", "ALCTR": "US" if us else "CA",
            "EAEMAL": f"ap{k}@example.com", "ABTAXC": "C"}  # fmt: skip


def _volume_order(volume: Volume, order: int) -> tuple[str, int]:
    """An order's company and supplier number."""
    return volume.companies[order % len(volume.companies)], 100_000 + (order * 7919) % volume.suppliers


def _volume_voucher(volume: Volume, seed: int, i: int,
                    shape: str = GL_MADE_UP) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:  # fmt: skip
    """Voucher ``i`` of the year: its pay items' rows (the voucher list) and its G/L lines (the payable lines left
    out, as the build sheet asks; or as JD Edwards posts them, ``shape``: ``posted_lines``), drawn from its own seed:
    the same every time."""
    rng = random.Random(seed * 1_000_003 + i)
    kind = random.Random(seed * 1_000_003 - i - 1).random()  # (a credit, a void or a plain voucher)
    sign = Decimal(-1) if kind < VOLUME_CREDITS else Decimal(1)
    voided = VOLUME_CREDITS <= kind < VOLUME_CREDITS + VOLUME_VOIDS
    orders = volume.po_lines // 5
    if orders and rng.random() < 0.06:
        order = rng.randrange(orders)
        company, supplier = _volume_order(volume, order)
        po = str(_ORDER_BASE + order)
    else:
        k = rng.randrange(volume.suppliers)
        company, supplier, po = volume.companies[k % len(volume.companies)], 100_000 + k, ""
    name = f"{VOLUME_WORDS[(supplier - 100_000) % len(VOLUME_WORDS)]} SUPPLY {supplier - 100_000:05d} LTD"
    units, currency = _volume_units(volume, company), _volume_currency(volume, company)
    document, gl = str(_DOCUMENT_BASE + i), dt.date(VOLUME_YEAR, 1, 1) + dt.timedelta(days=i * 365 // volume.vouchers)
    invoice, invoice_date = f"V{i:07d}", gl - dt.timedelta(days=rng.randrange(1, 20))
    count = 1 + int(rng.random() * (2 * volume.gl_lines / volume.vouchers - 1))
    taxed = currency == "CAD" and count > 1 and rng.random() < 0.7
    head = {"GLDOC": document, "GLDCT": "PD" if sign < 0 else "PV", "GLKCO": company, "GLDGJ": gl.isoformat(),
            "GLEXA": name, "GLAN8": str(supplier), "ABALPH": name, "GLVINV": invoice, "GLPO": po, "GLCRCD": currency,
            "GLLT": "AA"}  # fmt: skip
    lines, net = [], Decimal(0)
    k, costs = supplier - 100_000, len(VOLUME_OBJECTS) - 2
    for n in range(1, count - taxed + 1):
        # (a supplier's lines go mostly to its own three business units and three accounts, one in ten elsewhere)
        home = rng.random() < 0.9
        unit = units[(k * 7 + rng.randrange(3) * 131) % len(units)] if home else units[rng.randrange(len(units))]
        obj = VOLUME_OBJECTS[2 + ((k * 5 + rng.randrange(3) * 11) % costs if home else rng.randrange(costs))]
        amount = sign * Decimal(rng.randrange(500, 250_000)) / 100
        net += amount
        remark = _volume_remark(k, rng)
        lines.append({**head, "GLJELN": f"{n}.0", "GLANI": f"{unit}.{obj}", "GMDL01": f"Cost {obj}",
                      "GLAA": _cents(amount), "GLEXR": f"{remark} {unit}"[:30] if n % 3 else remark})  # fmt: skip
    tax = money(net * GST_RATE) if taxed else Decimal(0)
    if taxed:
        lines.append({**head, "GLJELN": f"{count}.0", "GLANI": f"{units[0]}.2420", "GMDL01": "GST paid",
                      "GLAA": _cents(tax), "GLEXR": "GST"})  # fmt: skip
    payable = [{**head, "GLJELN": "", "GLANI": f"{units[0]}.2110", "GMDL01": "Accounts payable - trade",
                "GLAA": _cents(-(net + tax)), "GLEXR": ""}]  # fmt: skip
    lines = posted_lines(lines, payable, ("2420",), shape, taxed and i % HAND_KEYED_EVERY == 0)
    if voided:  # (marked V and reversed on a later G/L date of the year, the same document and lines; the year's last
        # day's on the next: a row F0911 holds once by its key, J-29)
        later = max(min(gl + dt.timedelta(days=20), dt.date(VOLUME_YEAR, 12, 31)), gl + dt.timedelta(days=1))
        later = later.isoformat()
        lines = [{**line, "GLRE": "V"} for line in lines]
        lines += [{**line, "GLDGJ": later, "GLAA": _cents(-Decimal(line["GLAA"]))} for line in lines]
    gross = net + tax
    items = 2 + rng.randrange(3) if rng.random() < volume.several else 1
    share = (gross / items).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    paid = gl < dt.date(VOLUME_YEAR, 11, 15) or voided
    pay = []
    for n in range(1, items + 1):
        amount = share if n < items else gross - share * (items - 1)
        pay.append({"RPDOC": document, "RPDCT": head["GLDCT"], "RPKCO": company, "RPSFX": f"{n:03d}", "RPSFXE": "0",
                    "RPAN8": str(supplier), "RPALPH": name, "RPVINV": invoice, "RPDIVJ": invoice_date.isoformat(),
                    "RPDGJ": gl.isoformat(), "RPDDJ": (invoice_date + dt.timedelta(days=30 * n)).isoformat(),
                    "RPAG": _cents(amount), "RPAAP": "0.00" if paid else _cents(amount), "RPACR": "0.00",
                    "RPCRCD": currency, "RPICU": str(70_000 + i // 200), "RPPST": "P" if paid else "A", "RPPO": po,
                    "RPPDCT": "OP" if po else "", "RPPKCO": company if po else "",
                    "RPMCU": units[0].rjust(12), "RPVOD": "V" if voided else ""})  # fmt: skip
    return pay, lines


def _volume_remark(supplier: int, rng: random.Random) -> str:
    """A remark of a supplier's line: mostly one of its own six phrases, one in ten any phrase, one in four with a lot
    number."""
    if rng.random() < 0.9:
        phrase = (supplier * 17 + rng.randrange(6) * 7) % VOLUME_PHRASES
    else:
        phrase = rng.randrange(VOLUME_PHRASES)
    task, item = VOLUME_TASKS[phrase % len(VOLUME_TASKS)], VOLUME_ITEMS[phrase // len(VOLUME_TASKS)]
    lot = rng.randrange(1, 40)
    return f"{task} {item}" + (f" lot {lot}" if lot % 4 == 0 else "")


def _volume_po_lines(volume: Volume, order: int) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """An order's five lines (the open PO lines' rows), each with its receipt's row (received in full, open to
    voucher)."""
    company, supplier = _volume_order(volume, order)
    units, currency = _volume_units(volume, company), _volume_currency(volume, company)
    day = dt.date(VOLUME_YEAR, 1, 1) + dt.timedelta(days=order * 330 // max(1, volume.po_lines // 5))
    out = []
    for line in range(1, 6):
        unit, obj = units[(order * 31 + line) % len(units)], VOLUME_OBJECTS[2 + (order + line) % 38]
        quantity, cost = Decimal(5 * line), Decimal(1_000 + (order * 37 + line * 101) % 40_000) / 100
        amount = money(quantity * cost)
        key = {"PDDOCO": str(_ORDER_BASE + order), "PDDCTO": "OP", "PDKCOO": company, "PDSFXO": "000",
               "PDLNID": f"{line}.000"}  # fmt: skip
        po_line = {**key, "PDAN8": str(supplier), "PDDSC1": f"Material {line} for job {unit}", "PDLNTY": "J",
                   "PDUOM": "EA", "PDUORG": f"{quantity:.4f}", "PDUOPN": f"{quantity:.4f}", "PDUREC": f"{quantity:.4f}",
                   "PDPRRC": f"{cost:.4f}", "PDAEXP": _cents(amount), "PDAOPN": _cents(amount),
                   "PDANI": f"{unit}.{obj}", "PDOMCU": unit.rjust(12), "PDOBJ": obj, "PDTX": "Y",
                   "PDEXR1": "V" if currency == "CAD" else "E", "PDTXA1": "AB-GST" if currency == "CAD" else "",
                   "PDLTTR": "400", "PDNXTR": "510", "PDCRCD": currency, "PDTRDJ": day.isoformat()}  # fmt: skip
        receipt = {"PRMATC": "1", "PRDOCO": key["PDDOCO"], "PRDCTO": "OP", "PRKCOO": company, "PRSFXO": "000",
                   "PRLNID": f"{line}.000", "PRNLIN": "1", "PRDOC": str(_RECEIPT_BASE + order * 5 + line),
                   "PRDCT": "OV", "PRKCO": company, "PRUREC": f"{quantity:.4f}", "PRAREC": _cents(amount),
                   "PRUOPN": f"{quantity:.4f}", "PRAOPN": _cents(amount),
                   "PRRCDJ": (day + dt.timedelta(days=7)).isoformat(), "PRPRRC": f"{cost:.4f}",
                   "PRCRCD": currency}  # fmt: skip
        out.append((po_line, receipt))
    return out


def _volume_chart(volume: Volume) -> Iterator[tuple[str, dict[str, Any]]]:
    """The chart's rows and the business units' rows, ("chart" or "units", its record), a unit's row before its
    accounts, one at a time."""
    n = 0
    for company in volume.companies:
        currency = _volume_currency(volume, company)
        for unit in _volume_units(volume, company):
            yield "units", {"MCMCU": unit.rjust(12), "MCDL01": f"Job {unit}", "MCCO": company, "MCSTYL": "JB",
                            "MCLDM": "4", "MCADDS": "AB"}  # fmt: skip
            accounts = [("", "", f"Job {unit}", "3", "N")] + [
                (obj, sub, f"Cost {obj}{' labour' if sub else ''}", "8" if sub else "7", "")
                for obj in VOLUME_OBJECTS for sub in ("", "0100")]  # fmt: skip
            for obj, sub, words, level, edit in accounts:
                n += 1
                yield "chart", {"GMCO": company, "GMMCU": unit.rjust(12), "GMOBJ": obj, "GMSUB": sub,
                                "GMDL01": words, "GMLDA": level, "GMPEC": edit, "GMAID": f"{n:08d}",
                                "GMCRCD": currency}  # fmt: skip


def _volume_small(volume: Volume, folder: Path, part_rows: int, display: bool = False) -> dict[str, int]:
    """The small tables whole (``_volume_setup``)."""
    tables = _volume_setup(volume)
    for key, records in tables.items():
        rows = [[_volume_value(r.get(name)) for name, _t in BUILD_SHEET[key]] for r in records]
        write_pull(folder, key, rows, "GROUP", part_rows, display)
    return {key: len(records) for key, records in tables.items()}


def _volume_setup_refresh(volume: Volume, two: Any) -> None:
    """The small tables' changed rows of ``volume_refresh`` (J-95): a tax area's rate changed from a date to come (a
    new dated row of ON-HST beside its row in force), the GST-only area's description changed, a payment term's
    description changed and a new AAI (the first company's retainage payable). None changes a voucher of the year."""
    tables = _volume_setup(volume)
    area = next(r for r in tables["tax_areas"] if r["TATXA1"] == "ON-HST")
    gst = next(r for r in tables["tax_areas"] if r["TATXA1"] == "CDNGST")
    two("tax_areas", [(0, {**area, "TATXR1": 14, "TAEFTJ": "2041-01-01", "TAEFDJ": "2045-12-31"}),
                      (1, {**gst, "TATAXA": "GST only, renamed"})])  # fmt: skip
    term = tables["payment_terms"][1]
    two("payment_terms", [(1, {**term, "PNPTD": f"{term['PNPTD']} days"})])
    first = tables["aai"][0]
    two("aai", [(0, {**first, "KGITEM": "PCRETN", "KGOBJ": "2115", "KGDL01": "Retainage payable", "KGSEQN": 3})])


def _volume_setup(volume: Volume) -> dict[str, list[dict[str, Any]]]:
    """The small tables whole: the companies, the payment terms, the tax areas, each company's AAIs (the payable and
    the GST on its first business unit) and the regular fiscal date pattern of the year."""
    begins = dt.date(VOLUME_YEAR, 1, 1)
    ends = [dt.date(VOLUME_YEAR + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1) for m in range(1, 13)]
    return {
        "companies": [{"CCCO": c, "CCNAME": f"Volume Company {c}", "CCCRCD": _volume_currency(volume, c),
                       "ALCTR": "US" if _volume_currency(volume, c) == "USD" else "CA", "CCDTPN": "R",
                       "CCDFYJ": begins.isoformat()} for c in volume.companies],
        "payment_terms": [{"PNPTC": code, "PNPTD": words, "PNDCP": pct, "PNDCD": days, "PNNDTP": net}
                          for code, words, pct, days, net in TERMS_TABLE],
        "tax_areas": [{"TATXA1": area, "TATAXA": words, **{f"TATA{n}": 9000 + n for n, _r in enumerate(rates, 1)},
                       **{f"TATXR{n}": rate for n, rate in enumerate(rates, 1)}, "TAEFTJ": "2013-04-01",
                       "TAEFDJ": "2040-12-31"} for area, words, rates in TAX_AREA_ROWS],
        "aai": [{"KGITEM": item, "KGCO": c, "KGMCU": _volume_units(volume, c)[0].rjust(12), "KGOBJ": obj,
                 "KGDL01": words, "KGSEQN": n} for c in volume.companies
                for n, (item, obj, words) in enumerate((("PC", "2110", "Accounts payable - trade"),
                                                        ("PT", "2420", "GST paid")), 1)],
        "fiscal": [{"CDDTPN": "R", "CDDFYJ": begins.isoformat(),
                    **{f"CDD{n:02d}J": day.isoformat() for n, day in enumerate(ends, 1)}}],
    }  # fmt: skip


def volume_pull(folder: str | Path, volume: Volume = VOLUME, seed: int = 1, part_rows: int = PULL_PART_ROWS,
                gl_shape: str = GL_MADE_UP, display: bool = False) -> dict[str, int]:  # fmt: skip
    """A group's year of every table at ``volume``'s size as a pull writes it into ``folder``: CSV parts of at most
    ``part_rows`` rows, each document's rows together and in the order of their documents, the G/L lines as
    ``gl_shape`` has them (``GL_SHAPES``), streamed (its memory the same whatever the size); with ``display``, each
    cell as a report writer displays it. {report: its rows}."""
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    keys = ("chart", "units", "supplier_master", "vouchers", "gl_lines", "purchase_orders", "receivers")
    tables = {key: _Parts(out, key, "GROUP", part_rows, display) for key in keys}
    for key, record in _volume_chart(volume):
        tables[key].write(record)
    for k in range(volume.suppliers):
        tables["supplier_master"].write(_volume_supplier(k))
    for i in range(volume.vouchers):
        pay, lines = _volume_voucher(volume, seed, i, gl_shape)
        for record in pay:
            tables["vouchers"].write(record)
        for record in lines:
            tables["gl_lines"].write(record)
    for order in range(volume.po_lines // 5):
        for po_line, receipt in _volume_po_lines(volume, order):
            tables["purchase_orders"].write(po_line)
            tables["receivers"].write(receipt)
    for parts in tables.values():
        parts.close()
    return {**{key: parts.rows for key, parts in tables.items()}, **_volume_small(volume, out, part_rows, display)}


def _picked(rng: random.Random, count: int, wanted: int) -> list[int]:
    return sorted(rng.sample(range(count), min(count, max(1, wanted))))


def volume_refresh(folder: str | Path, volume: Volume = VOLUME, seed: int = 1, share: float = 0.01,
                   rows: int | None = None, apart: bool = True, masters: bool = False,
                   part_rows: int = PULL_PART_ROWS, gl_shape: str = GL_MADE_UP,
                   display: bool = False) -> dict[str, int]:  # fmt: skip
    """A refresh of ``volume_pull``'s tables: only the rows changed since, ``share`` of each table's rows (or about
    ``rows`` of each), as two files a table (``<table>_H1_P01.csv``, ``<table>_H2_P01.csv``: the changes of two
    periods). The voucher list's changed pay items are paid, the G/L lines' remarks changed, the suppliers' streets,
    the receipts vouchered in full; with ``masters`` the chart's descriptions, the business units' names and the
    open PO lines' quantities to receive too. A voucher on several pay items and a document of several lines has
    only some of its rows changed; with ``apart`` one in three of those has its rows split between the two files
    (its first row in the first, the rest in the second), as a later period's change lands in another file.
    The small tables' rows changed too with ``masters`` (``_volume_setup_refresh``). With ``display``, each cell as a
    report writer displays it. {report: its rows}."""
    out, rng = Path(folder), random.Random(f"volume-refresh:{seed}:{share}:{rows}")
    out.mkdir(parents=True, exist_ok=True)
    written: dict[str, int] = {}

    def two(key: str, records: list[tuple[int, dict[str, Any]]]) -> None:
        halves = [_Parts(out, key, label, part_rows, display) for label in ("H1", "H2")]
        for half, record in records:
            halves[half].write(record)
        for parts in halves:
            parts.close()
        written[key] = sum(parts.rows for parts in halves)

    pay_rows = int(volume.vouchers * (1 + 2 * volume.several))
    each = max(1.0, volume.gl_lines / volume.vouchers / 2)  # (a document's G/L lines changed: about half of them)
    for key, wanted in (("vouchers", (rows or pay_rows * share) / 1.1),
                        ("gl_lines", (rows or volume.gl_lines * share) / each)):  # fmt: skip
        two(key, _volume_changed(volume, seed, _picked(rng, volume.vouchers, int(wanted)), key, apart, gl_shape))
    sup = _picked(rng, volume.suppliers, rows or int(volume.suppliers * share))
    two("supplier_master", [(int(n >= len(sup) // 2), {**_volume_supplier(k), "ALADD1": f"{k % 97} NEW STREET"})
                            for n, k in enumerate(sup)])  # fmt: skip
    orders = _picked(rng, volume.po_lines // 5, (rows or int(volume.po_lines * share)) // 5)
    lines_of = [(n, _volume_po_lines(volume, o)) for n, o in enumerate(orders)]
    two("receivers", [(int(n >= len(orders) // 2), {**r, "PRUOPN": "0.0000", "PRAOPN": "0.00"})
                      for n, found in lines_of for _p, r in found])  # fmt: skip
    if masters:
        two("purchase_orders", [(int(n >= len(orders) // 2), {**p, "PDUOPN": "0.0000", "PDAOPN": "0.00"})
                                for n, found in lines_of for p, _r in found])  # fmt: skip
        _volume_chart_refresh(volume, rng, rows, share, two)
        _volume_setup_refresh(volume, two)
    return written


def _volume_changed(volume: Volume, seed: int, vouchers: list[int], key: str, apart: bool,
                    shape: str = GL_MADE_UP) -> list[tuple[int, dict[str, Any]]]:  # fmt: skip
    """The changed rows of ``vouchers`` in one table of ``volume_refresh``, each (its file: 0 or 1, its record): a
    voucher's pay items paid (all of them, or all but the first), a document's G/L lines (about half) with their
    remarks changed; the first half of the documents in the first file, the rest in the second, and with ``apart`` one
    in three of the first half with its rows after the first in the second file."""
    out = []
    for n, i in enumerate(vouchers):
        pay, lines = _volume_voucher(volume, seed, i, shape)
        half = int(n >= len(vouchers) // 2)
        split = apart and n % 3 == 0 and not half
        if key == "vouchers":
            changed = [{**r, "RPPST": "P", "RPAAP": "0.00"} for r in (pay[1:] if len(pay) > 1 and n % 2 else pay)]
        else:
            changed = [{**r, "GLEXR": f"{r['GLEXR'][:24]} again"} for r in lines[: max(1, len(lines) // 2)]]
        out += [(1 if split and k else half, record) for k, record in enumerate(changed)]
    return out


def _volume_chart_refresh(volume: Volume, rng: random.Random, rows: int | None, share: float, two: Any) -> None:
    """The chart's and the business units' changed rows of ``volume_refresh``: their descriptions and names, picked
    by their place in the table and kept as the table streams past."""
    units = len(volume.companies) * len(_volume_units(volume, volume.companies[0]))
    counts = {"chart": units * VOLUME_PER_UNIT, "units": units}
    picked = {key: set(_picked(rng, count, rows or max(1, int(count * share)))) for key, count in counts.items()}
    found: dict[str, list[dict[str, Any]]] = {"chart": [], "units": []}
    seen = {"chart": 0, "units": 0}
    for key, record in _volume_chart(volume):
        if seen[key] in picked[key]:
            words = "GMDL01" if key == "chart" else "MCDL01"
            found[key].append({**record, words: f"{record[words]} renamed"[:30]})
        seen[key] += 1
    for key, records in found.items():
        two(key, [(int(n >= len(records) // 2), record) for n, record in enumerate(records)])


def write_all(folder: str | Path, seed: int = 1, size: str = "small", year: int = 2024) -> Truth:
    """Every export of the made-up company in ``folder`` (made if missing): the chart, the business units, the
    suppliers, the vendor information list, the journal, the voucher headers, and the three grids of each example
    voucher (``voucher_<which>_gl_distribution.xlsx``, ``..._pay_items.xlsx``, ``..._payment_history.xlsx``). Returns
    the truth the files were written from."""
    truth = build(seed, size, year)
    files = {CHART_FILE: chart_xlsx(truth), UNITS_FILE: business_units_xlsx(truth),
             SUPPLIERS_FILE: suppliers_xlsx(truth), VENDOR_INFO_FILE: vendor_info_xlsx(truth),
             JOURNAL_FILE: journal_csv(truth), HEADERS_FILE: voucher_headers_xlsx(truth)}  # fmt: skip
    for label, voucher in example_vouchers(truth).items():
        files[f"voucher_{label}_gl_distribution.xlsx"] = gl_distribution_xlsx(truth, voucher)
        files[f"voucher_{label}_pay_items.xlsx"] = pay_items_xlsx(truth, voucher)
        files[f"voucher_{label}_payment_history.xlsx"] = payment_history_xlsx(truth, voucher)
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (out / name).write_bytes(data)
    return truth


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a made-up company's JD Edwards exports into a folder.")
    parser.add_argument("out", help="the folder to write into")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--size", choices=("small", "year", "volume"), default="small", help="volume: a group's year "
                        "at a large group's size (jde_company.VOLUME), always as a pull, streamed")  # fmt: skip
    parser.add_argument("--share", type=float, default=1.0, help="--size volume: the share of its size to write")
    parser.add_argument("--refresh", type=float, default=None, help="--size volume: write a refresh of only the "
                        "rows changed since instead: a share of each table (0.01), or as many rows (100)")  # fmt: skip
    parser.add_argument("--together", action="store_true", help="--refresh: each document's rows in one file")
    parser.add_argument("--masters", action="store_true", help="--refresh: the chart, the business units, the open "
                        "PO lines, the tax areas, the payment terms and the AAIs changed too")  # fmt: skip
    parser.add_argument("--pull", action="store_true", help="write every report of the build sheet as a pull's CSV "
                        "parts instead (for python -m ap_coder jde import)")  # fmt: skip
    parser.add_argument("--part-rows", type=int, default=PULL_PART_ROWS, help="--pull, --size volume: the rows of a "
                        "CSV file at most")  # fmt: skip
    parser.add_argument("--display", action="store_true", help="--pull, --size volume: every cell as a report writer "
                        "displays it (each field's decimals: amounts 2, tax rates and PO line numbers 3, quantities 4, "
                        "unit costs 4, G/L line numbers 1; no leading zero under 1; dates month first)")  # fmt: skip
    parser.add_argument("--gl-shape", choices=GL_SHAPES, default=GL_MADE_UP, help="--pull, --size volume: the G/L "
                        "lines' shape: made-up (default: each voucher's tax lines under its own type); posted (as JD "
                        "Edwards posts them: the distribution lines alone, the post's automatic entries left out); "
                        "posted+ae (the automatic entries, document type AE, in the pull)")  # fmt: skip
    args = parser.parse_args(argv)
    if args.size == "volume":
        volume = VOLUME.scaled(args.share) if args.share != 1 else VOLUME
        if args.refresh is None:
            counts = volume_pull(args.out, volume, args.seed, args.part_rows, args.gl_shape, args.display)
        else:
            many = args.refresh >= 1
            counts = volume_refresh(args.out, volume, args.seed, 0.0 if many else args.refresh,
                                    int(args.refresh) if many else None, not args.together, args.masters,
                                    args.part_rows, args.gl_shape, args.display)  # fmt: skip
        print(", ".join(f"{key} {rows:,}" for key, rows in counts.items()) + f" rows written to {args.out}")
        return 0
    if args.pull:
        written = pull_csvs(args.out, build(args.seed, args.size), args.part_rows, display=args.display,
                            gl_shape=args.gl_shape)  # fmt: skip
        print(f"{sum(len(paths) for paths in written.values())} CSV files of {len(written)} reports written to "
              f"{args.out}")  # fmt: skip
        return 0
    truth = write_all(args.out, args.seed, args.size)
    print(f"{len(truth.accounts)} accounts, {len(truth.business_units)} business units, {len(truth.suppliers)} "
          f"suppliers, {len(truth.vouchers)} vouchers written to {args.out}")  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
