"""Reading English vendor PDFs (sweep 4): what 48 real digital invoices from Canadian and US suppliers taught (cloud
and consulting firms' invoices to a federal agency, utility bills, TV stations' advertising invoices, a university's
sample invoices). Every fixture is generated here: small PDFs of a few lines."""

from __future__ import annotations

import datetime as dt
import io
from pathlib import Path

import pytest

from ap_coder.capture import analyze, build_layout, read_fields
from ap_coder.capture.normalize import parse_dates
from ap_coder.capture.types import CHECK, LIKELY, MISSING, VERIFIED
from tests.pdfs import text_pdf as _pdf

TODAY = dt.date(2026, 10, 20)


def _read(path: Path):
    return analyze(path, ocr=False, today=TODAY).fields


# ---------------------------------------------------------------- dates


def test_a_date_run_into_the_next_label_or_printed_with_soft_hyphens_is_read():
    # "Invoice Date: 08-01-2016Contract ID: 1272709": the PDF's text has no space between the year and the next label.
    assert [d for d, *_ in parse_dates("08-01-2016Contract ID: 1272709", prefer_day_first=False)] == [
        dt.date(2016, 8, 1)
    ]
    # "10­31­2016" with soft hyphens (U+00AD) as the separators.
    assert [d for d, *_ in parse_dates("10­31­2016")] == [dt.date(2016, 10, 31)]


def test_the_invoice_date_run_into_the_next_label_is_not_lost_to_a_date_in_the_schedule(tmp_path):
    path = _pdf(tmp_path, [
        (40, 40, "Bayside Media LLC", 14), (40, 56, "PO Box 105353"), (40, 70, "Atlanta, GA 30348"),
        (40, 200, "Invoice ID: 1354259"), (160, 200, "Invoice Date: 08-01-2016Contract ID: 1272709"),
        (40, 250, "Description"), (480, 250, "Amount"), (40, 265, "Advertising Fee"), (480, 265, "$611.00"),
        (400, 300, "Total"), (480, 300, "$611.00"),
        (40, 400, "Date"), (120, 400, "Program"), (480, 400, "Cost"),
        (40, 415, "06/27/16"), (120, 415, "Morning News"), (480, 415, "45.00"),
    ])  # fmt: skip
    assert _read(path)["invoice_date"].value == "2016-08-01"


# ---------------------------------------------------------------- credit memos


def test_a_credit_memo_that_says_so_only_in_its_body_is_read_as_a_credit(tmp_path):
    # Titled "EXERCISE 9", numbered CR4597, "DO NOT PAY – THIS IS A CREDIT MEMO" across the body, amounts unsigned.
    path = _pdf(tmp_path, [
        (440, 40, "EXERCISE 9", 14), (50, 55, "Grand & Work", 14), (50, 72, "P.O. Box 5500"),
        (50, 84, "Don Mills, Ontario M3C 3L5"), (470, 100, "INVOICE NO: CR4597"), (470, 112, "DATE: July 22, 2019"),
        (50, 150, "To:"), (80, 162, "University of Toronto"),
        (60, 270, "QUANTITY"), (250, 270, "DESCRIPTION"), (450, 270, "UNIT PRICE"), (530, 270, "AMOUNT"),
        (80, 288, "1"), (120, 288, "Stats 520 laser pointer"), (480, 288, "23.99"), (550, 288, "23.99"),
        (120, 410, "DO NOT PAY - THIS IS A CREDIT MEMO", 14),
        (460, 600, "SUBTOTAL"), (550, 600, "$23.99"), (420, 622, "13% HST SALES TAX"), (558, 622, "3.12"),
        (455, 646, "TOTAL DUE"), (550, 646, "$27.11"),
    ])  # fmt: skip
    f = _read(path)
    assert f["grand_total"].value == -27.11
    assert f["subtotal"].value == -23.99
    assert f["hst_amount"].value == -3.12


def test_a_credit_memo_numbered_under_memo_no_has_its_number_and_an_invoice_keeps_its_own(tmp_path):
    # "CREDIT MEMO" over "Memo No: CN-0913": the credit memo's own number (it was MISSING_INVOICE_NUMBER). On an
    # invoice a "Memo No" is not its number.
    def doc(title: str, *more: tuple) -> list[tuple]:
        return [
            (60, 60, "Acme Supply Ltd."), (60, 75, "12 Main St, Calgary, AB T2P 1A1"), (400, 60, title, 14),
            (380, 100, "Memo No: CN-0913"), (380, 115, "Date: 2026-09-20"), *more,
            (60, 200, "Description"), (500, 200, "Amount"),
            (60, 215, "Returned toner cartridges"), (500, 215, "1,000.00"),
            (380, 500, "Subtotal"), (500, 500, "1,000.00"), (380, 515, "GST 5%"), (500, 515, "50.00"),
            (380, 530, "Total"), (500, 530, "1,050.00"),
        ]  # fmt: skip

    number = _read(_pdf(tmp_path, doc("CREDIT MEMO"), "credit.pdf"))["invoice_number"]
    assert number.value == "CN-0913" and number.status != VERIFIED  # the benchmark never prints it: a person checks
    assert _read(_pdf(tmp_path, doc("INVOICE"), "invoice.pdf"))["invoice_number"].value is None
    invoice = doc("INVOICE", (380, 130, "Invoice No: INV-5512"))
    assert _read(_pdf(tmp_path, invoice, "numbered.pdf"))["invoice_number"].value == "INV-5512"


# ---------------------------------------------------------------- amounts taken off the total


def test_the_amount_due_after_a_prepayment_is_the_total_and_not_verified_on_the_subtotal(tmp_path):
    # "Sub Total 611.00 | Posted Pre-Payments (519.35) | Total This Invoice 91.65", and a schedule's "Grand Total
    # 611.00" on the next page: the total is 91.65, never 611.00 verified because it equals the subtotal.
    path = _pdf(tmp_path, [
        (40, 40, "Bayside Media LLC", 14), (40, 56, "PO Box 105353"), (40, 70, "Atlanta, GA 30348"),
        (40, 200, "Invoice ID: 1354259"), (300, 200, "Invoice Date: 08/01/2016"),
        (40, 250, "Description"), (480, 250, "Amount"), (40, 270, "Gross Advertising Fee"), (480, 270, "$611.00"),
        (350, 300, "Sub Total"), (480, 300, "$611.00"), (100, 315, "Posted Pre-Payments"), (475, 315, "($519.35)"),
        (320, 345, "Total This Invoice"), (485, 345, "$91.65"),
        (40, 100, "Affidavit of Performance", 12, 2), (200, 300, "Grand Total", 10, 2), (300, 300, "24", 10, 2),
        (340, 300, "$611.00", 10, 2),
    ], pages=2)  # fmt: skip
    f = _read(path)
    assert f["grand_total"].value == 91.65
    assert f["grand_total"].status != VERIFIED  # a total net of a payment made before: the benchmark prints none


def test_an_agency_commission_is_taken_off_the_gross_the_net_is_the_total(tmp_path):
    # A TV station's invoice to an agency: "Gross Total 17,000.00 | Commission (2,550.00) | Net Total 14,450.00".
    path = _pdf(tmp_path, [
        (40, 40, "WTTE FOX 28", 14), (40, 56, "PO Box 206270"), (40, 70, "Dallas, TX 75320-6270"),
        (420, 40, "Invoice 4828683"), (420, 55, "Inv Date 11/6/2016"),
        (40, 200, "Program"), (480, 200, "Amount"), (40, 215, "FOX NFL Early Game"), (480, 215, "$17,000.00"),
        (380, 600, "Gross Total"), (480, 600, "$17,000.00"), (380, 615, "Commission"), (475, 615, "($2,550.00)"),
        (380, 630, "Net Total"), (480, 630, "$14,450.00"),
    ])  # fmt: skip
    f = _read(path)
    assert f["grand_total"].value == 14450.0
    assert f["subtotal"].value is None  # the gross is no subtotal, and the net is the total, not a subtotal


def test_a_tax_charged_on_the_net_after_the_commission_still_adds_up(tmp_path):
    # "Gross Total 35,250.00" on one page; "Agency Commission 5,287.50 | Net Amount Due 29,962.50 | HI General Excise
    # Tax 1,411.83 | Amount Due 31,374.33" on the next.
    path = _pdf(tmp_path, [
        (40, 40, "KHON", 14), (40, 56, "PO Box 844304"), (40, 70, "Dallas, TX 75284"),
        (420, 40, "Invoice # 500734-1"), (420, 55, "Invoice Date 10/26/14"),
        (300, 700, "Gross Total"), (420, 700, "$35,250.00"),
        (300, 100, "Agency Commission", 10, 2), (420, 100, "$5,287.50", 10, 2),
        (300, 115, "Net Amount Due", 10, 2), (420, 115, "$29,962.50", 10, 2),
        (260, 130, "HI General Excise Tax", 10, 2), (360, 130, "4.712%", 10, 2), (420, 130, "$1,411.83", 10, 2),
        (300, 145, "Amount Due", 10, 2), (420, 145, "$31,374.33", 10, 2),
    ], pages=2)  # fmt: skip
    f = _read(path)
    assert (f["subtotal"].value, f["tax_total"].value, f["grand_total"].value) == (29962.5, 1411.83, 31374.33)


# ---------------------------------------------------------------- the supplier's name

_CUSTOMER = [(40, 200, "CANADA BORDER SERVICES AGENCY (CLOUD)"), (40, 214, "333 NORTH RIVER RD"),
             (40, 228, "OTTAWA ON K1L 8B9")]  # fmt: skip
_AMOUNTS = [(40, 330, "Description"), (480, 330, "Amount"), (40, 345, "Consulting"), (480, 345, "1,000.00"),
            (380, 500, "Subtotal"), (480, 500, "1,000.00"), (380, 515, "HST 13%"), (480, 515, "130.00"),
            (380, 530, "Total"), (480, 530, "1,130.00")]  # fmt: skip


def test_the_name_under_a_remit_to_label_is_the_supplier_not_the_customer_above_it(tmp_path):
    path = _pdf(tmp_path, [
        (250, 50, "INVOICE", 14), (200, 80, "PLEASE REMIT TO:", 8), (200, 92, "TEKSYSTEMS CANADA CORP", 8),
        (200, 104, "PO BOX 15520", 8), (200, 116, "TORONTO ON M5W 1C1", 8), (420, 80, "Invoice No:", 8),
        (500, 80, "MAR21KAVA", 8), (420, 95, "Invoice Date:", 8), (500, 95, "2021-03-24", 8),
        (40, 186, "CANADA BORDER SERVICES AGENCY (CLOUD)", 10), (40, 200, "BTID PROCUREMENT"), *_AMOUNTS,
    ])  # fmt: skip
    assert _read(path)["vendor_name"].value == "TEKSYSTEMS CANADA CORP"


def test_a_bilingual_remit_label_is_no_name_and_a_column_label_run_onto_a_name_is_dropped(tmp_path):
    path = _pdf(tmp_path, [
        (60, 90, "Please Remit To/S'il vous plait remettre a:"), (70, 105, "Modis Canada Inc."),
        (70, 118, "20 Bay Street, Suite 1500, Toronto, ON M5J 2N8"), (330, 90, "Invoice No:"), (470, 90, "11311308"),
        (330, 105, "Invoice Date:"), (470, 105, "2020-05-03"), *_CUSTOMER, *_AMOUNTS,
    ])  # fmt: skip
    assert _read(path)["vendor_name"].value == "Modis Canada Inc."
    assert not any(str(r.value).startswith("/") for r in read_fields(build_layout(path, ocr=False))["vendor_name"])
    path = _pdf(tmp_path, [
        (130, 30, "REMIT TO Sinclair Broadcast G"), (282, 30, "Advertiser"), (340, 30, "NRA-National Rifle Assoc"),
        (130, 45, "PO Box 206270"), (130, 58, "Dallas, TX 75320-6270"), (480, 30, "Invoice 4828683"), *_AMOUNTS,
    ], name="two.pdf")  # fmt: skip
    assert _read(path)["vendor_name"].value == "Sinclair Broadcast G"


def test_the_payee_beside_a_mail_to_label_at_the_foot_is_the_supplier(tmp_path):
    path = _pdf(tmp_path, [
        (330, 45, "INVOICE NO."), (440, 45, "INVOICE DATE"), (330, 60, "EN5579496"), (440, 60, "10/30/2016"),
        (40, 140, "GREER MARGOUS MITCHELL BURN"), (40, 152, "1010 WISCONSIN AVENUE, NW"),
        (40, 164, "Washington, DC 20007"),
        (40, 250, "AGENCY"), (180, 250, "AGENCY NO."), (300, 250, "CUSTOMER"),
        (300, 600, "Net Advertising Total"), (480, 600, "$1,035.30"),
        (40, 650, "Mail to:"), (110, 650, "Comcast Spotlight"), (110, 662, "P.O. Box 415949"),
        (110, 674, "Boston, MA 02241-5949"),
    ])  # fmt: skip
    assert _read(path)["vendor_name"].value == "Comcast Spotlight"


def test_lines_that_name_no_supplier_are_not_read_as_its_name(tmp_path):
    # A letter's subject line and salutation, opening hours, a usage chart's month, a box's label printed alone: none
    # is the supplier, so the name is missing (or the right one), never one of these shown as likely.
    cases = [
        [(150, 100, "February 08, 2024"), (150, 115, "Mr. Scott Surette"), (150, 128, "Municipality of Argyle"),
         (150, 141, "PO Box 10"), (150, 154, "Tusket, NS, B0W 3M0"),
         (150, 205, "Subject: Ongoing Planning Services - Municipality of Argyle"), (150, 245, "Dear Scott,")],
        [(360, 80, "Monday to Friday 8:30 am - 4:30 pm."), (360, 92, "Closed Saturday, Sunday, and Stat. Holidays")],
        [(110, 220, "Dec"), (160, 220, "Nov"), (210, 220, "Dec")],
        [(280, 70, "Advertiser"), (340, 70, "POL/NEA Advocacy Fund")],
        [(330, 30, "A quick overview of your bill.", 16)],
    ]  # fmt: skip
    bad = ("Subject", "Mr.", "Dear", "Closed", "Monday", "Dec", "Nov", "Advertiser", "A quick")
    for i, lines in enumerate(cases):
        f = _read(_pdf(tmp_path, [*lines, (420, 40, "Invoice # 1001"), *_AMOUNTS], name=f"c{i}.pdf"))
        got = f["vendor_name"]
        assert not (got.value and str(got.value).startswith(bad) and got.status in (VERIFIED, "likely")), got


def _head(tmp_path, name: str, *more):
    items = [*([(40, 50, name)] if name else []), (40, 64, "88, boul. Industriel"), (40, 78, "Laval (Québec) H7L 4R9"),
             (330, 80, "Facture no :"), (430, 80, "57196"), (330, 96, "Modalités :"), (430, 96, "Net 30 jours"),
             (330, 112, "Transporteur :"), (430, 112, "Camion"), (330, 128, "Date :"), (430, 128, "2026-09-25"),
             *more, (350, 300, "Total"), (480, 300, "50,00 $")]  # fmt: skip
    return analyze(_pdf(tmp_path, items), ocr=False, today=TODAY, tables=False).fields["vendor_name"]


@pytest.mark.parametrize("name", ["9417-2288 Québec inc.", "9417-2288 Quebec Inc.", "12345678 Canada Inc.",
                                  "2876543 Ontario Limited", "1234567 Alberta Ltd."])  # fmt: skip
def test_a_numbered_company_is_the_supplier(tmp_path, name):
    """B-4151: "9417-2288 Québec inc." was no name, as an address or a phone with more than three digits is none: no
    supplier was read, or the payment terms' "Net 30 jours" as it, likely."""
    assert _head(tmp_path, name).value == name


@pytest.mark.parametrize("y", [50, 90, 150])
@pytest.mark.parametrize("name", ["9417-2288 Québec inc.", "2876543 Ontario Limited"])
@pytest.mark.parametrize("account", [(), ((330, 144, "Client : 30112"),),
                                     ((330, 144, "Client"), (430, 144, "30112")),
                                     ((330, 144, "Customer"), (430, 144, "ACC 1182")),  # B-3997
                                     ((330, 144, "Client : CUST-30112B"),)])  # fmt: skip
def test_a_numbered_customer_under_a_logo_is_for_a_person_to_check(tmp_path, name, y, account):
    """B-3991: the supplier's name in a picture only, and a numbered company as the customer with no "Bill to" over it:
    the customer was read as the supplier, likely and nobody told. With its own tax number under it, it is one."""
    items = [(40, y, name), (40, y + 14, "88, boul. Industriel"), (40, y + 28, "Laval (Québec) H7L 4R9"),
             (330, 80, "Facture no :"), (430, 80, "57196"), (330, 96, "Date :"), (430, 96, "2026-09-25"), *account,
             (350, 300, "Total"), (480, 300, "50,00 $")]  # fmt: skip
    got = _read(_pdf(tmp_path, items))["vendor_name"]
    assert (got.value, got.status) == (name, CHECK)
    own = _read(_pdf(tmp_path, [*items, (40, y + 42, "TPS 123456782 RT0001")], name="own.pdf"))["vendor_name"]
    assert (own.value, own.status) == (name, LIKELY if y < 100 else CHECK)  # (low on the page: an envelope's window)


def _with_logo(tmp_path, items, logo=(40, 20, 170, 40), name="logo.pdf"):
    """``items`` on a page whose logo is a picture with no text."""
    import pymupdf

    path = _pdf(tmp_path, items, name="no-" + name)
    with pymupdf.open(path) as doc:
        picture = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 30))
        picture.clear_with(120)
        doc[0].insert_image(pymupdf.Rect(*logo), pixmap=picture)
        doc.save(tmp_path / name)
    return tmp_path / name


def _top(name="Fernhill Construction Ltd.", *more):
    return [(40, 58, name), (40, 72, "77 Millrace Road"), (40, 86, "Guelph ON N1H 3T9"), (330, 80, "Invoice No:"),
            (430, 80, "57196"), (330, 96, "Date:"), (430, 96, "2026-09-25"), (40, 256, "Monthly fee"),
            (480, 256, "50.00"), (350, 300, "Total"), (480, 300, "50.00"), *more]  # fmt: skip


@pytest.mark.parametrize("foot", ["", "Questions? billing@tidewaterfuels.ca", "www.tidewaterfuels.ca",
                                  "Please make cheques payable to Tidewater Fuels Inc."])  # fmt: skip
def test_a_customer_alone_at_the_top_under_a_logo_is_for_a_person_to_check(tmp_path, foot):
    """B-4380: the supplier's name in a picture only and its customer at the top of the page with no "Bill to" over it:
    the customer was read as the supplier, likely and nobody told. A web address or a cheque line naming somebody else
    says so without the picture."""
    items = _top("Fernhill Construction Ltd.", *([(40, 740, foot)] if foot else []))
    assert _read(_with_logo(tmp_path, items))["vendor_name"].status == CHECK
    assert _read(_pdf(tmp_path, items))["vendor_name"].status == (CHECK if foot else LIKELY)


def test_a_customer_under_the_logo_of_a_turned_page_is_for_a_person_to_check(tmp_path):
    """B-4380 on a page turned in a viewer (B-4384): the logo is found where the page is read, not where it is drawn."""
    import pymupdf

    path = _with_logo(
        tmp_path, _top("Fernhill Construction Ltd.", *((40, 400 + 40 * n, f"Note {n}") for n in range(6)))
    )
    with pymupdf.open(path) as doc:
        doc[0].set_rotation(90)
        doc.save(tmp_path / "turned.pdf")
    got = _read(tmp_path / "turned.pdf")["vendor_name"]
    assert (got.value, got.status) == ("Fernhill Construction Ltd.", CHECK)


@pytest.mark.parametrize("more", [
    [(40, 140, "Bill To"), (40, 154, "Westmere Builders Inc.")],  # the customer has its label
    [(40, 140, "Westmere Builders Inc."), (40, 154, "412 Tannery Road")],  # or its own block under the supplier's
    [(40, 140, "Attention: Accounts Payable"), (40, 154, "Westmere Builders Inc.")],
    [(40, 100, "Tel: 416-555-0142")],  # what a supplier prints of itself
    [(40, 740, "Questions? billing@fernhill.ca")],
    [(40, 740, "Questions? accounts@fclgroup.ca")],  # its initials
    [(40, 740, "Please make cheques payable to Fernhill Construction Ltd.")],
    [(40, 100, "GST/HST No. 81234 5678 RT0001")],  # its business number printed in two groups
])  # fmt: skip
def test_a_supplier_under_its_logo_stays_sure(tmp_path, more):
    """B-4380's other side: an ordinary letterhead under a logo sends nobody to look."""
    got = _read(_with_logo(tmp_path, _top("Fernhill Construction Ltd.", *more)))["vendor_name"]
    assert got.value == "Fernhill Construction Ltd." and got.status != CHECK


@pytest.mark.parametrize("heading", ["Services", "Professional services", "Products & Services"])
def test_a_heading_of_trade_words_is_never_the_supplier(tmp_path, heading):
    """B-4381: "Services" over a column, a word that ends companies' names, was read as the supplier, likely, before
    the supplier's own name ("Calgary Glass") printed at the top."""
    items = _top("Calgary Glass", (40, 130, "Bill To"), (40, 144, "Westmere Builders Inc."), (40, 240, heading),
                 (40, 700, "Thank you"))  # fmt: skip
    assert _read(_pdf(tmp_path, items))["vendor_name"].value == "Calgary Glass"


@pytest.mark.parametrize("name", ["General Supplies", "Technical Services", "Parts Distribution"])
def test_a_supplier_named_by_trade_words_at_the_top_is_still_read(tmp_path, name):
    """B-4385: such a name heading the page is the supplier's: refused as a column heading, a line of the work billed
    ("Monthly fee") was read as the supplier instead. Under another name it is that name's tagline."""
    rest = [(40, 130, "Bill To"), (40, 144, "Westmere Builders Inc."), (40, 240, "Services")]
    assert _read(_pdf(tmp_path, _top(name, *rest)))["vendor_name"].value == name
    under = _read(_pdf(tmp_path, _top(name, (40, 46, "Calgary Glass"), *rest)))["vendor_name"]
    assert under.value == "Calgary Glass"


@pytest.mark.parametrize("name", ["Price Brothers", "Bill's Plumbing", "Date Palm Foods"])
def test_a_tagline_under_a_name_that_was_refused_is_for_a_person_to_check(tmp_path, name):
    """B-4382: a supplier's name that starts as a label does ("Price", "Bill", "Date") is refused as a name, and the
    tagline under it was the supplier, likely. Under the page's title the supplier's name stays sure."""
    rest = [(40, 130, "Bill To"), (40, 144, "Westmere Builders Inc.")]
    got = _read(_pdf(tmp_path, _top("Quality you can trust", (40, 46, name), *rest)))["vendor_name"]
    assert got.status == CHECK
    for title in ("SALES INVOICE", "Invoice No. 57196"):
        got = _read(_pdf(tmp_path, _top("Tidewater Fuels Inc.", (40, 46, title), *rest)))["vendor_name"]
        assert (got.value, got.status != CHECK) == ("Tidewater Fuels Inc.", True)


@pytest.mark.parametrize("name", ["Net 9 Networks Inc.", "Net 30 Payroll Ltd."])
def test_a_company_named_as_payment_terms_are_is_the_supplier(tmp_path, name):
    """B-3996: such a name was taken for payment terms ("Net 30 jours") and passed over: a word of the line table was
    the supplier."""
    items = [(40, 50, name), (40, 64, "77 Millrace Road"), (40, 78, "Guelph ON N1H 3T9"), (330, 80, "Invoice No:"),
             (430, 80, "57196"), (330, 96, "Date:"), (430, 96, "2026-09-25"), (40, 140, "Bill To"),
             (40, 154, "Fernhill Construction Ltd."), (40, 240, "Services"), (480, 240, "Charges"),
             (40, 256, "Monthly fee"), (480, 256, "50.00"), (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
    assert _read(_pdf(tmp_path, items))["vendor_name"].value == name


@pytest.mark.parametrize("size", [10, 15])
def test_a_trade_name_over_its_numbered_company_is_the_supplier(tmp_path, size):
    """B-4172: with "9288-4410 Québec inc." under the shop's own name, the numbered company was the supplier, likely."""
    items = [(40, 50, "Menuiserie Tardivel", size), (40, 65, "9288-4410 Québec inc."), (40, 80, "88, boul. Industriel"),
             (330, 80, "Facture no :"), (430, 80, "57196"), (350, 300, "Total"), (480, 300, "50,00 $")]  # fmt: skip
    got = analyze(_pdf(tmp_path, items), ocr=False, today=TODAY, tables=False).fields["vendor_name"]
    assert got.value == "Menuiserie Tardivel"


def test_a_name_in_the_page_s_one_size_over_its_address_is_a_likely_supplier(tmp_path):
    """B-4172: a supplier with no "Inc." or "Ltd." on a page printed in one size was no longer likely (B-4151)."""
    items = [(40, 50, "Hollowbrook Electric"), (40, 64, "77 Millrace Road"), (40, 78, "Guelph ON N1H 3T9"),
             (330, 80, "Invoice No:"), (430, 80, "57196"), (330, 96, "Date:"), (430, 96, "2026-09-25"),
             (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
    got = analyze(_pdf(tmp_path, items), ocr=False, today=TODAY, tables=False).fields["vendor_name"]
    assert (got.value, got.status) == ("Hollowbrook Electric", LIKELY)


def test_a_headers_words_are_never_a_likely_supplier_when_its_name_is_a_logo(tmp_path):
    """B-4151: with the supplier's name in a picture only, a header's cell ("Net 30 jours", "Camion", "Représentant")
    printed in the page's one size counted as large print, as a name is: it was the supplier, likely."""
    got = _head(tmp_path, "", (330, 144, "Représentant"), (430, 144, "M. Roy"))
    assert got.status not in (VERIFIED, LIKELY), got
    assert "Net 30" not in str(got.value)


def test_a_name_ending_in_a_province_s_letters_is_still_a_name(tmp_path):
    # "KHON" (a TV station) ends in "ON", Ontario's code: it was taken for a place ("Toronto ON") and never read.
    from ap_coder.capture.reader import _not_a_name

    assert not _not_a_name("KHON")
    assert not _not_a_name("Johnson")
    assert _not_a_name("Toronto ON")
    assert _not_a_name("Tusket, NS")


def test_a_long_company_name_ending_in_its_legal_form_is_read(tmp_path):
    names = ["Western Canada Industrial Maintenance and Mechanical Contracting Services Ltd.",
             "Les Entreprises de Construction et de Rénovation Côté-Bélanger et Associés Ltée"]  # fmt: skip
    for i, name in enumerate(names):
        f = _read(_pdf(tmp_path, [(40, 40, name, 9), (40, 56, "500 Dock Road, Calgary, AB T2P 1J9"),
                                  (420, 40, "Invoice # 1001"), *_AMOUNTS], name=f"n{i}.pdf"))  # fmt: skip
        assert f["vendor_name"].value == name
    # A sentence ending in a company's name is still a sentence.
    from ap_coder.capture.reader import _not_a_name

    assert _not_a_name("Please make all cheques payable to Western Canada Industrial Maintenance Ltd.")


def test_a_large_line_over_the_supplier_is_not_taken_for_its_letterhead(tmp_path):
    # A customer's or a project's name printed large over the supplier's letterhead: the size says nothing about whose
    # name it is (the review's probes). Two names at the top: never verified, and the supplier's is not lost to it.
    for i, big in enumerate(["Kestrel Foods", "Riverside Condominium Project", "Fall Promotion"]):
        path = _pdf(tmp_path, [
            (50, 25, big, 20), (50, 60, "Northwind Supply Ltd.", 12), (50, 72, "123 King Street West"),
            (50, 84, "Toronto, ON M5H 1A1"), (50, 96, "HST Reg. No. 123456782 RT0001"), (420, 40, "INVOICE", 18),
            (380, 90, "Invoice #:"), (470, 90, "INV-1001"), *_AMOUNTS,
        ], name=f"big{i}.pdf")  # fmt: skip
        assert _read(path)["vendor_name"].value == "Northwind Supply Ltd.", big


def test_a_line_item_with_dashes_is_not_an_envelope_s_sender_line(tmp_path):
    # "Implementation Services - CA - GC" in the line items is no "Name • Street • Town" sender line.
    path = _pdf(tmp_path, [
        (320, 40, "Amazon Web Services Canada, Inc."), (320, 52, "PO Box 4290"), (320, 64, "Toronto, Ont M5W 0E1"),
        (420, 120, "Invoice Number:"), (520, 120, "10002100"),
        (60, 245, "Description"), (480, 245, "Amount"), (90, 260, "Implementation Services - CA - GC"),
        (480, 260, "1,000.00"), *_AMOUNTS[4:],
    ])  # fmt: skip
    assert _read(path)["vendor_name"].value == "Amazon Web Services Canada, Inc."
    assert "Implementation Services" not in [r.value for r in read_fields(build_layout(path, ocr=False))["vendor_name"]]


# ---------------------------------------------------------------- the HST and the GST/HST number

_SUPPLIER = [(40, 40, "Distill Mobile Inc.", 14), (40, 56, "561 Golden Avenue"), (40, 68, "Ottawa ON K2A 2E4"),
             (400, 40, "Invoice Number"), (500, 40, "INV-799"), (400, 55, "Invoice Date"),
             (500, 55, "2022-04-30")]  # fmt: skip


def test_total_hst_with_its_rate_and_a_bilingual_total_hst_label_are_the_hst(tmp_path):
    path = _pdf(tmp_path, [
        *_SUPPLIER, (40, 330, "Description"), (480, 330, "Amount"), (40, 345, "Consulting - June"),
        (480, 345, "279,400.00"),
        (380, 500, "Subtotal"), (480, 500, "279,400.00"), (380, 515, "TOTAL  HST 13%"), (480, 515, "36,322.00"),
        (380, 530, "TOTAL CAD"), (480, 530, "315,722.00"),
    ])  # fmt: skip
    f = _read(path)
    assert (f["hst_amount"].value, f["tax_total"].value) == (36322.0, 36322.0)
    path = _pdf(tmp_path, [
        *_SUPPLIER, (40, 330, "Description"), (480, 330, "Amount"), (40, 345, "Services"), (480, 345, "23,889.31"),
        (130, 500, "SUBTOTAL/Totale:"), (480, 500, "23,889.31"), (130, 515, "Total HST/Montant TVH Total"),
        (290, 515, "871072369RT:"), (480, 515, "3,105.60"), (130, 530, "TOTAL AMOUNT DUE/Montant Total Du :"),
        (480, 530, "26,994.91"),
    ], name="two.pdf")  # fmt: skip
    assert _read(path)["hst_amount"].value == 3105.6


def test_a_tax_code_column_does_not_crowd_out_the_hst_in_the_totals(tmp_path):
    # "Services | 20 | 1,792.20 | HST ON | 35,844.00" on every row: the tax's code in its column, the line's amount.
    rows = [(40, 300 + 15 * i, "Services against task authorization") for i in range(9)]
    rows += [(300, 300 + 15 * i, "10") for i in range(9)] + [(340, 300 + 15 * i, "100.00") for i in range(9)]
    rows += [(420, 300 + 15 * i, "HST ON") for i in range(9)] + [(480, 300 + 15 * i, "1,000.00") for i in range(9)]
    path = _pdf(tmp_path, [
        *_SUPPLIER, (40, 285, "ACTIVITY"), (300, 285, "QTY"), (340, 285, "RATE"), (420, 285, "TAX"),
        (480, 285, "AMOUNT"), *rows,
        (330, 500, "SUBTOTAL"), (480, 500, "9,000.00"), (330, 515, "HST (ON) @ 13%"), (480, 515, "1,170.00"),
        (330, 530, "TOTAL"), (480, 530, "10,170.00"),
        (40, 580, "TAX SUMMARY"), (200, 600, "RATE"), (330, 600, "TAX"), (420, 600, "NET"),
        (110, 615, "HST (ON) @ 13%"), (320, 615, "1,170.00"), (410, 615, "9,000.00"),
    ])  # fmt: skip
    assert _read(path)["hst_amount"].value == 1170.0


def test_a_tax_printed_as_tax_13_percent_is_the_hst_the_page_names(tmp_path):
    path = _pdf(tmp_path, [
        *_SUPPLIER, (40, 330, "Description"), (480, 330, "Amount"), (40, 345, "Consulting"), (480, 345, "$200,000.00"),
        (380, 500, "Subtotal"), (480, 500, "$200,000.00"), (380, 515, "Tax (13%)"), (480, 515, "$26,000.00"),
        (380, 530, "Amount Due"), (480, 530, "$226,000.00"), (40, 600, "Notes"), (40, 615, "HST Number: 835582081"),
    ])  # fmt: skip
    f = _read(path)
    assert f["hst_amount"].value == 26000.0
    assert f["hst_amount"].status != VERIFIED
    # A US invoice's "Tax (8%)" names no Canadian tax: no HST.
    path = _pdf(tmp_path, [
        (40, 40, "Pacific Supply LLC", 14), (40, 56, "14368 Pipeline Ave"), (40, 68, "Chino, CA 91710"),
        (400, 40, "Invoice # 1001"), (380, 500, "Subtotal"), (480, 500, "$1,000.00"), (380, 515, "Tax (8%)"),
        (480, 515, "$80.00"), (380, 530, "Amount Due"), (480, 530, "$1,080.00"),
    ], name="us.pdf")  # fmt: skip
    f = _read(path)
    assert f["hst_amount"].status == MISSING and f["gst_amount"].status == MISSING


def test_a_business_number_after_its_gst_hst_label_is_read_alone(tmp_path):
    for i, lines in enumerate([
        [(40, 80, "GST/HST Registration No.:"), (40, 93, "121628366")],
        [(40, 80, "HST (ON) Registration No.: 713892313")],
        [(40, 80, "HST # 835582081")],
    ]):  # fmt: skip
        f = _read(_pdf(tmp_path, [(40, 40, "GC Strategies Inc.", 14), *lines, (400, 40, "Invoice # 2101"), *_AMOUNTS],
                       name=f"bn{i}.pdf"))  # fmt: skip
        got = f["gst_hst_registration_number"]
        assert got.value in ("121628366", "713892313", "835582081"), got
        assert got.status != VERIFIED  # the benchmark prints the whole number: a person checks or it is likely
    # The customer's number is not the supplier's.
    f = _read(_pdf(tmp_path, [(40, 40, "GC Strategies Inc.", 14), (40, 80, "Client GST/HST No.: 121628366"),
                              (400, 40, "Invoice # 2101"), *_AMOUNTS], name="client.pdf"))  # fmt: skip
    assert f["gst_hst_registration_number"].status == MISSING


# ---------------------------------------------------------------- currency


def test_dollars_from_a_us_supplier_are_us_dollars_never_more_than_checked(tmp_path):
    us = [(40, 40, "Bayside Media LLC", 14), (40, 56, "PO Box 105353"), (40, 70, "Atlanta, GA 30348"),
          (400, 40, "Invoice # 1001"), (380, 500, "Subtotal"), (480, 500, "$1,000.00"), (380, 530, "Total"),
          (480, 530, "$1,000.00")]  # fmt: skip
    capture = analyze(_pdf(tmp_path, us), ocr=False, today=TODAY)
    f = capture.fields
    assert f["currency"].value == "USD" and f["currency"].status not in (VERIFIED, "likely")
    from ap_coder.capture.bridge import review_issues

    # Not printed: the review still says the currency was assumed.
    assert "CURRENCY_NOT_FOUND" in [code for _, code, _ in review_issues(capture)]
    # A US supplier billing a Canadian customer named under "Bill To": still US dollars.
    customer = [(40, 150, "Bill To:"), (40, 163, "Northshore Ltd."), (40, 176, "Halifax, NS B3H 1A1")]
    f = _read(_pdf(tmp_path, [*us, *customer], name="ca_customer.pdf"))
    assert f["currency"].value == "USD"
    # A Canadian supplier's "$" (its postal code, its GST/HST) is not US dollars.
    f = _read(_pdf(tmp_path, [(40, 40, "Northshore Ltd.", 14), (40, 56, "45 Harbour Rd, Halifax, NS B3H 1A1"),
                              (40, 150, "Ship To:"), (40, 163, "Bayside Media LLC"), (40, 176, "Atlanta, GA 30348"),
                              *us[3:]], name="ca.pdf"))  # fmt: skip
    assert f["currency"].value != "USD"


# ---------------------------------------------------------------- PO numbers, totals' rows, dates


def test_a_po_run_into_the_next_word_after_a_slash_is_cut_there(tmp_path):
    path = _pdf(tmp_path, [*_SUPPLIER, (440, 120, "Customer PO #"), (440, 133, "PO#474192803B/Contract"), *_AMOUNTS])
    assert _read(path)["po_number"].value == "474192803B"


def test_a_subtotal_row_with_the_hours_first_is_read_from_its_amount_column(tmp_path):
    path = _pdf(tmp_path, [
        *_SUPPLIER, (40, 300, "Contractor"), (400, 300, "Qty"), (500, 300, "Total"), (40, 315, "Consultant"),
        (400, 315, "23.00"), (500, 315, "23,115.00"), (310, 400, "SUBTOTAL:"), (390, 400, "23.00"),
        (490, 400, "23,115.00"), (310, 415, "HST 13%"), (495, 415, "3,004.95"), (310, 430, "TOTAL"),
        (490, 430, "26,119.95"),
    ])  # fmt: skip
    assert _read(path)["subtotal"].value == 23115.0


def test_an_exchange_rate_or_a_date_s_year_on_the_total_s_row_is_no_amount(tmp_path):
    path = _pdf(tmp_path, [
        (40, 40, "Amazon Web Services Canada, Inc.", 12), (240, 130, "AMOUNT DUE ON"), (355, 130, "April 1, 2022"),
        (540, 130, "CAD 4,000,000"), (30, 300, "Total Amount in CAD (1 USD = 1.235 CAD)"), (540, 300, "CAD 4,000,000"),
    ])  # fmt: skip
    assert _read(path)["grand_total"].value == 4000000.0


def test_a_letter_s_date_alone_under_the_letterhead_is_the_invoice_date_checked(tmp_path):
    path = _pdf(tmp_path, [
        (40, 40, "BDO Canada LLP", 14), (40, 56, "180 Kent Street"), (40, 68, "Ottawa, ON K1P 0B6"),
        (40, 100, "June 30, 2021"), (40, 130, "Canada Border Services Agency"), (40, 160, "Invoice CINV1271478"),
        *_AMOUNTS,
    ])  # fmt: skip
    f = _read(path)
    assert f["invoice_date"].value == "2021-06-30" and f["invoice_date"].status not in (VERIFIED, "likely")


def test_a_date_in_another_sentence_over_a_due_date_label_is_not_the_due_date(tmp_path):
    # A utility bill: "Mailed 11/14/22 for Account # 0000" over the box "AMOUNT DUE | DUE DATE", "$117.89 | 12/12/22".
    path = _pdf(tmp_path, [
        (160, 40, "Mailed 11/14/22 for Account # 0000-0000-0000", 6), (160, 48, "AMOUNT DUE", 6),
        (220, 48, "DUE DATE", 6),
        (160, 56, "$117.89", 9), (220, 56, "12/12/22", 9), (330, 40, "Old Dominion Power", 14), *_AMOUNTS,
    ])  # fmt: skip
    assert _read(path)["due_date"].value != "2022-11-14"


def test_a_page_whose_text_runs_up_the_page_is_read_turned(tmp_path):
    # Microsoft's landscape invoices are set on portrait pages with their text drawn sideways: almost nothing was read.
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    lines = [(40, "Microsoft Canada Inc., 1950 Meadowvale Blvd., Mississauga, ON, L5N8L9"),
             (80, "Document No: 9988434410"), (100, "Document Date: 06-AUG-2021"),
             (120, "Bill to PO Number: 2B3035175"), (400, "Total Sale  540,600.00"),
             (420, "GST/HST (13.000%)  70,278.00"), (440, "Total Amount  610,878.00")]  # fmt: skip
    for x, text in lines:
        # Text running up the page: read upright once the page is turned a quarter turn clockwise.
        page.insert_text((60 + x * 1.1, 700), text, fontsize=9, rotate=90)
    path = tmp_path / "turned.pdf"
    doc.save(path)
    layout = build_layout(path, ocr=False)
    assert layout.pages[0].turn == 90
    f = analyze(path, ocr=False, today=TODAY, layout=layout).fields
    assert f["invoice_number"].value == "9988434410"
    assert f["invoice_date"].value == "2021-08-06"
    assert f["po_number"].value == "2B3035175"
    assert (f["subtotal"].value, f["hst_amount"].value, f["grand_total"].value) == (540600.0, 70278.0, 610878.0)


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_a_page_turned_with_its_text_is_read_upright(tmp_path, turn):
    """B-4384: a PDF made by a computer whose page was turned in a viewer and saved so shows its text sideways: it was
    read across the lines ("Vancouver, Ltd." the supplier, a postal code the invoice number, likely)."""
    import pymupdf

    items = _top("Tidewater Fuels Inc.", (40, 130, "Bill To"), (40, 144, "Westmere Builders Inc."),
                 *((40, 400 + 40 * n, f"Note {n} of this page") for n in range(6)))  # fmt: skip
    path = _pdf(tmp_path, items)
    said = {f: r.value for f, r in _read(path).items()}
    with pymupdf.open(path) as doc:
        doc[0].set_rotation(turn)
        doc.save(tmp_path / "turned.pdf")
    layout = build_layout(tmp_path / "turned.pdf", ocr=False)
    assert layout.pages[0].turn == 360 - turn  # what sets it upright
    assert {f: r.value for f, r in _read(tmp_path / "turned.pdf").items()} == said


def test_telling_which_way_a_pages_text_runs_never_unpacks_its_pictures(tmp_path, monkeypatch):
    """B-4252: which way the text of a page runs was asked with the page's pictures, each made a file again in memory
    and thrown away: the whole scan, twice a page (0.09 s of the processor each). Only the text is asked, and the same
    turn found with a picture among the lines."""
    import pymupdf
    from PIL import Image

    from ap_coder.capture import layout

    picture = io.BytesIO()
    Image.effect_noise((200, 200), 60).save(picture, "PNG")
    doc = pymupdf.open()
    for turn in (90, 0):
        page = doc.new_page(width=612, height=792)
        for n in range(8):
            at = (80 + n * 60, 700) if turn else (80, 80 + n * 60)
            page.insert_text(at, f"Invoice line {n} of this page", fontsize=9, rotate=turn)
        page.insert_image(pymupdf.Rect(150, 200, 400, 400), stream=picture.getvalue())
    asked, get_text = [], pymupdf.Page.get_text

    def seen(self, *args, **kwargs):
        found = get_text(self, *args, **kwargs)
        asked.append([b for b in found["blocks"] if b.get("image")] if isinstance(found, dict) else [])
        return found

    monkeypatch.setattr(pymupdf.Page, "get_text", seen)
    assert [layout._text_turn(page) for page in doc] == [90, 0]
    assert len(asked) == 2 and not any(asked)
    doc.close()


def test_a_gst_hst_amount_with_no_subtotal_to_tell_its_rate_is_not_verified_as_either_tax(tmp_path):
    path = _pdf(tmp_path, [
        *_SUPPLIER, (380, 515, "GST/HST"), (480, 515, "16,874.00"), (380, 530, "QST/PST"), (480, 530, "0.00"),
        (380, 545, "Total Amount"), (480, 545, "146,674.00"),
    ])  # fmt: skip
    f = _read(path)
    for field in ("gst_amount", "hst_amount", "qst_amount", "pst_amount"):
        assert f[field].status != VERIFIED, field


def test_remit_to_bank_is_no_name_the_account_s_name_under_it_is(tmp_path):
    path = _pdf(tmp_path, [
        (20, 85, "REMIT TO BANK"), (20, 97, "A/C Name: MICROSOFT CANADA INC"), (20, 109, "Bank Name: CITIBANK NA"),
        (420, 40, "Invoice", 18), (400, 85, "Document No:"), (480, 85, "9988434410"), *_AMOUNTS,
    ])  # fmt: skip
    assert _read(path)["vendor_name"].value == "MICROSOFT CANADA INC"


def test_a_deposit_under_a_printed_total_leaves_the_total_as_printed(tmp_path):
    # "Subtotal 2,344.90 | Total 2,344.90 | Deposit received (586.23) | Balance due 1,758.67": the invoice's total is
    # printed; the balance after the deposit is not read as it.
    path = _pdf(tmp_path, [
        *_SUPPLIER, (40, 330, "Description"), (480, 330, "Amount"), (40, 345, "Furniture"), (480, 345, "2,344.90"),
        (380, 500, "Subtotal"), (480, 500, "2,344.90"), (380, 515, "Total"), (480, 515, "2,344.90"),
        (380, 530, "Deposit received"), (480, 530, "(586.23)"), (380, 545, "Balance due"), (480, 545, "1,758.67"),
    ])  # fmt: skip
    assert _read(path)["grand_total"].value == 2344.9


def test_a_whole_business_number_misread_is_not_read_as_its_nine_digits(tmp_path):
    from ap_coder.capture.reader import _bare_business_numbers

    path = _pdf(
        tmp_path, [(40, 40, "GC Strategies Inc.", 14), (40, 80, "GST/HST Reg. No. 232672980-RT-O001"), *_AMOUNTS]
    )
    assert _bare_business_numbers(build_layout(path, ocr=False)) == []


# ---------------------------------------------------------------- review of this sweep: ordinary invoices stay right

_NORTHWIND = [(50, 60, "Northwind Supply Ltd.", 16), (50, 80, "123 King Street West"), (50, 93, "Toronto, ON M5H 1A1"),
              (50, 106, "HST Reg. No. 123456782 RT0001"), (430, 60, "INVOICE", 22), (380, 95, "Invoice #:"),
              (470, 95, "INV-3001"), (380, 109, "Invoice Date:"), (470, 109, "2026-10-01"), (50, 160, "Bill To:"),
              (50, 173, "Acme Corp"), (50, 186, "45 Queen Street"), (50, 199, "Ottawa, ON K1P 1J9"),
              (50, 240, "Description"), (500, 240, "Amount"), (50, 258, "Consulting services"),
              (500, 258, "550.00")]  # fmt: skip


def _totals(tmp_path, rows: list, name: str = "inv.pdf", head: list | None = None, extra: list | None = None):
    items = list(head if head is not None else _NORTHWIND)
    for i, row in enumerate(rows):
        items += (
            [(330, 300 + 15 * i, row[0]), (500, 300 + 15 * i, row[1])]
            if isinstance(row, tuple)
            else [(330, 300 + 15 * i, row)]
        )
    return _read(_pdf(tmp_path, items + list(extra or []), name=name))


_PLAIN = [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total Due", "621.50")]


def test_a_sentence_about_credit_memos_does_not_make_an_invoice_a_credit(tmp_path):
    for i, note in enumerate([
        "If this document is a credit memo, the amount will be applied to your account.",
        "Where this is a credit note, no payment is required.",
        "Unless this is a credit memo, payment is due within 30 days.",
        "If this is a credit memo, do not pay.",
        "Note: this is a credit memo only if marked CREDIT above.",
    ]):  # fmt: skip
        f = _totals(tmp_path, _PLAIN, name=f"n{i}.pdf", extra=[(50, 700, note, 8)])
        assert f["grand_total"].value == 621.5, note
    # The statement on a line of its own is a credit, but only likely: the title does not say it.
    f = _totals(tmp_path, _PLAIN, name="stated.pdf", extra=[(50, 700, "THIS IS A CREDIT MEMO", 8)])
    assert f["grand_total"].value == -621.5 and f["grand_total"].status != VERIFIED


def test_an_unlabelled_customer_block_lower_down_is_not_the_supplier(tmp_path):
    # The supplier's second line is "Suite 200, 123 King Street West"; the customer's block (a window envelope's,
    # no "Bill To") is over its own street address lower down: the supplier stays the one at the top.
    for i, second in enumerate(["Suite 200, 123 King Street West", "Unit 4 - 88 Industrial Rd"]):
        for j, street in enumerate(["45 Queen Street", "PO Box 455"]):
            path = _pdf(tmp_path, [
                (50, 50, "Northwind Supply Ltd.", 12), (50, 65, second, 9), (50, 76, "Toronto, ON M5H 1A1", 9),
                (50, 87, "HST Reg. No. 123456782 RT0001", 9), (50, 110, "Acme Industries Inc."), (50, 123, street),
                (50, 136, "Ottawa, ON K1P 1J9"), (380, 110, "Invoice #:"), (470, 110, "INV-1001"),
                (50, 220, "Description"), (500, 220, "Amount"), (50, 238, "Consulting"), (500, 238, "550.00"),
                (380, 280, "Subtotal"), (500, 280, "550.00"), (380, 295, "HST 13%"), (500, 295, "71.50"),
                (380, 310, "Total"), (500, 310, "621.50"),
            ], name=f"w{i}{j}.pdf")  # fmt: skip
            assert _read(path)["vendor_name"].value == "Northwind Supply Ltd.", (second, street)


def test_an_unlabelled_customer_with_a_legal_form_is_not_the_supplier_without_one(tmp_path):
    """B-3926: no "Bill To" over the customer's block, and only the customer's name ends in "Ltd.": it was the supplier,
    likely. The name at the top, over an address of its own, is the supplier; with only a picture for a letterhead,
    the customer's name is never more than checked."""
    page = [(350, 180, "Customer PO"), (450, 180, "A66229"), (50, 126, "Northgate Constructors Ltd."),
            (50, 139, "88 Rexdale Blvd"), (50, 152, "Hamilton, ON L8E 2L9"),
            (380, 110, "Invoice #:"), (470, 110, "INV-1001"), *_AMOUNTS]  # fmt: skip
    top = [(50, 50, "Kestrel Paving", 13), (50, 63, "1420 Industrial Road"), (50, 76, "Calgary, AB T2C 4X5")]
    got = _read(_pdf(tmp_path, [*top, *page]))["vendor_name"]
    assert (got.value, got.status) == ("Kestrel Paving", "check")
    assert _read(_pdf(tmp_path, page))["vendor_name"].status == "check"
    small = [(50, 40, "Kestrel Paving", 8), (50, 50, "1420 Industrial Road", 8), (50, 85, "Eastport Builders Inc.", 13),
             (50, 98, "12 Commerce Way"), (380, 110, "Invoice #:"), (470, 110, "INV-1001"), *_AMOUNTS]  # fmt: skip
    assert _read(_pdf(tmp_path, small))["vendor_name"].status == "check"


def test_whose_company_the_supplier_is_a_title_and_a_forms_box_are_not_its_name(tmp_path):
    name = [(50, 50, "Iron Ridge Trucking", 14)]
    street = [(50, 78, "1420 Industrial Road"), (50, 91, "Calgary, AB T2C 4X5"), (400, 110, "Invoice # 1001")]
    for line in ("A Beaver Creek Group of Companies company", "Part of the Beaver Creek Group of Companies",
                 "A member of the Red Maple Group of Companies", "Waste Services Division"):  # fmt: skip
        got = _read(_pdf(tmp_path, [*name, (50, 64, line), *street, *_AMOUNTS]))["vendor_name"]
        assert got.value == "Iron Ridge Trucking", (line, got)
    # The letterhead is a picture: a title, a box's label or its value is not the supplier.
    for rows in ([(400, 50, "CREDIT ADJUSTMENT", 14)], [(400, 50, "Printed"), (480, 50, "2026-10-01")],
                 [(50, 180, "Ordered By"), (50, 193, "Dana Whitlock")],
                 [(50, 180, "Job:"), (150, 180, "Hwy 7 Overpass")],
                 [(50, 180, "Charge To")], [(50, 180, "Period")], [(50, 180, "No connaissement")],
                 [(50, 180, "Expédié à")],
                 [(50, 180, "Branch"), (50, 193, "611-2450"),
                                                (200, 180, "Ship Date"), (200, 193, "2026-10-01")],
                 [(50, 180, "Vendeur :"), (150, 180, "Sam Oduya")]):  # fmt: skip
        got = _read(_pdf(tmp_path, [*rows, (400, 110, "Invoice # 1001"), *_AMOUNTS]))["vendor_name"]
        assert got.value is None, (rows, got)
    # The title run onto the name on its row.
    got = _read(_pdf(tmp_path, [(50, 50, "Polar Heating ULC CREDIT MEMO", 14), *street, *_AMOUNTS]))["vendor_name"]
    assert got.value == "Polar Heating ULC"


def test_a_name_with_no_company_s_word_over_a_date_or_a_number_is_still_the_supplier(tmp_path):
    for under in ("October 5, 2026", "1-800-555-0142", "812345672RT0001"):
        rows = [(50, 50, "Kestrel Paving", 13), (50, 63, under), (400, 110, "Invoice # 1001")]
        got = _read(_pdf(tmp_path, [*rows, *_AMOUNTS]))["vendor_name"]
        assert got.value == "Kestrel Paving", (under, got)


def test_a_company_under_the_title_or_beside_the_number_s_label_is_still_the_supplier(tmp_path):
    """B-3933: "A & B Paving Company" under "INVOICE" was taken for a line saying whose company it is, and a larger name
    over the date, on the row of "Invoice #:", for a form's box: the supplier was lost."""
    title = [(50, 40, "INVOICE", 18), (50, 64, "A & B Paving Company", 11), (50, 80, "1420 Industrial Road")]
    row = [(50, 50, "Kestrel Paving", 12), (50, 64, "October 5, 2026"), (350, 50, "Invoice #:"), (480, 50, "48213")]
    for rows, name in ((title, "A & B Paving Company"), (row, "Kestrel Paving")):
        customer = [(50, 170, "Bill To"), (50, 183, "Clearview Contractors LP"), (50, 196, "88 Rexdale Blvd")]
        assert _read(_pdf(tmp_path, [*rows, *customer, *_AMOUNTS]))["vendor_name"].value == name


def test_a_supplier_named_only_at_the_foot_is_read_for_a_person_to_check(tmp_path):
    for foot in ("Polar Fasteners Corp.  1420 Industrial Road, Calgary AB T2C 4X5",
                 "Polar Fasteners Corp. GST/HST Registration No. 81234 5672 RT0001"):  # fmt: skip
        got = _read(_pdf(tmp_path, [(400, 50, "INVOICE", 14), (400, 80, "Invoice # 1001"), *_AMOUNTS, (50, 740, foot)]))
        assert (got["vendor_name"].value, got["vendor_name"].status) == ("Polar Fasteners Corp.", "check"), foot


def test_sideways_text_in_the_margin_does_not_turn_an_upright_page(tmp_path):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for x, y, text, *size in _NORTHWIND + [
        (330, 300, "Subtotal"),
        (500, 300, "550.00"),
        (330, 315, "HST 13%"),
        (500, 315, "71.50"),
        (330, 330, "Total Due"),
        (500, 330, "621.50"),
    ]:
        page.insert_text((x, y), text, fontsize=size[0] if size else 10)
    for i in range(4):  # the terms in small print up the right margin
        page.insert_text((580 + 7 * i, 760), "Terms and conditions: goods remain the property of Northwind Supply " * 2,
                         fontsize=5.5, rotate=90)  # fmt: skip
    path = tmp_path / "margin.pdf"
    doc.save(path)
    layout = build_layout(path, ocr=False)
    assert layout.pages[0].turn == 0
    f = analyze(path, ocr=False, today=TODAY, layout=layout).fields
    assert f["vendor_name"].value == "Northwind Supply Ltd." and f["grand_total"].value == 621.5


def test_total_sale_under_the_tax_is_the_total_and_the_hst_is_kept(tmp_path):
    for i, rows in enumerate([
        [("HST 13%", "71.50"), ("Total Sale", "621.50"), ("Balance Due", "621.50")],
        [("Net Amount", "550.00"), ("HST 13%", "71.50"), ("Amount Due", "621.50")],
    ]):  # fmt: skip
        f = _totals(tmp_path, rows, name=f"k{i}.pdf")
        assert f["hst_amount"].value == 71.5, rows
        assert not (f["subtotal"].value == 621.5 and f["subtotal"].status == VERIFIED), rows
    f = _totals(tmp_path, [("Total Sales (incl. HST)", "621.50"), ("HST 13% included", "71.50")], name="incl.pdf")
    assert f["subtotal"].value != 621.5


def test_arithmetic_on_a_totals_line_is_not_an_exchange_rate(tmp_path):
    f = _totals(tmp_path, ["Subtotal 550.00", "HST 13% of 550.00 = 71.50", "Total 621.50"], name="a.pdf")
    assert f["hst_amount"].value == 71.5
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), "Total: 10 x 62.15 = 621.50"], name="b.pdf")
    assert f["grand_total"].value in (621.5, None)
    assert f["grand_total"].value != 10.0


def test_total_hst_incl_is_the_invoice_total(tmp_path):
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("TOTAL HST INCL.", "621.50")])
    assert (f["grand_total"].value, f["hst_amount"].value) == (621.5, 71.5)


def test_the_supplier_s_name_with_an_amount_due_label_across_its_row_is_still_read(tmp_path):
    head = [x for x in _NORTHWIND if x[2] != "INVOICE"] + [(380, 60, "Amount Due:", 11), (500, 60, "$621.50", 11)]
    f = _totals(tmp_path, _PLAIN, head=head)
    assert f["vendor_name"].value == "Northwind Supply Ltd."


def test_a_canadian_supplier_banking_in_the_us_is_not_billing_in_us_dollars(tmp_path):
    head = [(50, 60, "Northwind Supply Ltd.", 16), (50, 80, "123 King Street West"), (50, 93, "Toronto"),
            (380, 95, "Invoice #:"), (470, 95, "INV-3001"), (50, 240, "Description"), (500, 240, "Amount")]  # fmt: skip
    f = _totals(tmp_path, [("Subtotal", "$550.00"), ("Total Due", "$550.00")], head=head,
                extra=[(50, 700, "Remit to: Lockbox 774, Chicago, IL 60693", 8)])  # fmt: skip
    assert f["currency"].value != "USD"
    us = [(50, 60, "Pacific Supply LLC", 16), (50, 80, "14368 Pipeline Ave"), (50, 93, "Chino, CA 91710"),
          (380, 95, "Invoice #:"), (470, 95, "INV-3001")]  # fmt: skip
    f = _totals(tmp_path, [("Subtotal", "CA$550.00"), ("Total Due", "CA$550.00")], head=us, name="ca.pdf")
    assert f["currency"].value != "USD"


def test_an_excise_tax_in_a_fuel_price_is_no_sales_tax(tmp_path):
    f = _totals(tmp_path, [("Fuel", "510.00"), ("Excise Tax", "40.00"), ("GST 5%", "27.50"), ("Total", "577.50")])
    assert f["tax_total"].value in (None, 27.5)


def test_another_party_s_business_number_is_not_the_supplier_s(tmp_path):
    head = [x for x in _NORTHWIND if not x[2].startswith("HST Reg")]
    for i, who in enumerate(["Purchaser's", "Exempt purchaser", "Carrier", "Subcontractor"]):
        f = _totals(tmp_path, _PLAIN, head=head, extra=[(50, 700, f"{who} HST # 876543216", 8)], name=f"b{i}.pdf")
        assert f["gst_hst_registration_number"].status == MISSING, who
    f = _totals(tmp_path, _PLAIN, head=head, extra=[(50, 700, "HST # 123456782", 8)], name="ours.pdf")
    assert f["gst_hst_registration_number"].value == "123456782"
    assert f["gst_hst_registration_number"].status == "check"  # the check digit alone confirms nothing (D-47)


def test_a_deposit_on_a_taxed_invoice_leaves_the_total_for_a_person_to_check(tmp_path):
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Deposit received", "(200.00)"),
                           ("Balance Due", "421.50")])  # fmt: skip
    assert f["grand_total"].status not in (VERIFIED, "likely")
    assert f["other_charges"].status not in (VERIFIED, "likely")


def test_a_deposit_or_holdback_under_a_printed_total_holds_the_total_for_a_person_to_check(tmp_path):
    # The totals add up without what is taken off after the printed total; whether the total or the amount due after
    # it is posted is still AP's call (D-47).
    for i, label in enumerate(["Deposit received", "Less payment received", "Less 10% holdback", "Holdback 10%",
                               "Less: Holdback (10%)", "Retenue 10 %", "Less retainage 10%"]):  # fmt: skip
        f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total", "621.50"), (label, "(100.00)"),
                               ("Balance Due", "521.50")], name=f"d{i}.pdf")  # fmt: skip
        assert f["grand_total"].value == 621.5, label
        assert f["grand_total"].status == "check", label
    # A plain invoice, and a sentence about a holdback with no amount, leave the total as it is.
    assert _totals(tmp_path, _PLAIN, name="plain.pdf")["grand_total"].status == VERIFIED
    held = _totals(tmp_path, [*_PLAIN, "Holdback of 10% is payable within 60 days of completion."], name="note.pdf")
    assert held["grand_total"].status == VERIFIED


@pytest.mark.parametrize(
    ("taken", "asked"),
    [
        ("Advance paid", "Amount Payable"),
        ("Amount Paid", "Balance payable"),
        ("Paid to date", "Total Due"),
        ("Retainer on file", "Balance owing"),
        ("Déjà versé", "Solde à payer"),
        ("Avance", "Somme due"),  # B-3992
        ("Less retainer", "Pay this amount"),
        ("Paid", "Owing"),  # B-3995
    ],
)
def test_a_smaller_amount_to_pay_under_the_total_holds_the_total_for_a_person_to_check(tmp_path, taken, asked):
    """B-3908: "Total 621.50 | Advance paid (100.00) | Amount Payable 521.50" left the total verified at 621.50, more
    than what is owed: only the words of a deposit, a holdback or "payment received" were known. Whatever was taken
    off, a page asking for less than its total is a person's to check."""
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total", "621.50"), (taken, "(100.00)"),
                           (asked, "521.50")])  # fmt: skip
    assert (f["grand_total"].value, f["grand_total"].status) == (621.5, "check")


@pytest.mark.parametrize(
    "rows",
    [
        [("Amount Payable", "621.50")],
        [("Previous balance", "400.00"), ("Total amount due", "1,021.50")],
        [("Amount due if paid by 2026-12-15", "609.07")],
        [("Minimum order", "100.00")],
        [("Amount Payable: $621.50", "")],
    ],
)
def test_a_total_the_page_asks_for_in_full_stays_verified(tmp_path, rows):
    """B-3908: the same total again, an older balance on top or the price for paying early is nothing taken off."""
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total", "621.50"), *rows])
    assert (f["grand_total"].value, f["grand_total"].status) == (621.5, VERIFIED)


def test_a_row_of_the_net_the_tax_and_the_total_asks_for_its_total(tmp_path):
    """B-3928: "Total due | 550.00 | 71.50 | 621.50" was taken for a page asking for less than its total."""
    row = [(230, 350, "Total due"), (340, 350, "550.00"), (420, 350, "71.50"), (500, 350, "621.50")]
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total", "621.50")], extra=row)
    assert (f["grand_total"].value, f["grand_total"].status) == (621.5, VERIFIED)


@pytest.mark.parametrize(
    "label",
    ["Total (excluding holdback)", "Total (before discount)", "Total (excl. shipping)"],
)
def test_a_total_printed_as_before_something_else_than_tax_is_still_the_total(tmp_path, label):
    """B-3928: "Total (excluding holdback) 621.50" was no total any more, only because of the words in its brackets."""
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), (label, "621.50")])
    assert [f[k].value for k in ("subtotal", "hst_amount", "grand_total")] == [550.0, 71.5, 621.5]


@pytest.mark.parametrize(
    "label", ["Total Exclusive", "Total (excl. tax)", "Total (before tax)", "Total (excl. GST/HST)"]
)
def test_a_total_printed_as_exclusive_of_tax_is_the_subtotal(tmp_path, label):
    """B-3909: "Total Exclusive 550.00 | Total HST 71.50 | Sub Total 621.50 | Total 621.50" (an accounting package's
    usual layout) read 621.50 as the subtotal, which then did not add up."""
    f = _totals(tmp_path, [(label, "$550.00"), ("Total HST", "$71.50"), ("Sub Total", "$621.50"), ("Total", "$621.50")])
    got = [f[k].value for k in ("subtotal", "hst_amount", "grand_total")]
    assert got == [550.0, 71.5, 621.5]
    assert (f["subtotal"].status, f["grand_total"].status) == ("likely", VERIFIED)


@pytest.mark.parametrize("label", ["Amount Payable", "Balance owing", "Solde à payer"])
def test_an_amount_payable_is_the_total_when_no_other_is_printed(tmp_path, label):
    """B-3908: a progress claim whose only total is "Amount Payable" had none read. Likely at most, never verified: a
    holdback may be off it."""
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), (label, "621.50")])
    assert (f["grand_total"].value, f["grand_total"].status) == (621.5, "likely")


def test_a_french_deposit_under_a_printed_total_holds_the_total_for_a_person_to_check(tmp_path):
    """B-2625: "Total 1 149,75 | Dépôt reçu -500,00 | Solde à payer 649,75" had its total verified, the deposit never
    said: a person, or an invoice approved without one, took 1 149,75 for what is owed, 500,00 more than the balance.
    As "Deposit received" and "Less payment received" are, the French words for what was paid before are held."""
    for i, label in enumerate(["Dépôt reçu", "Moins dépôt", "Acompte reçu", "Moins acompte", "Acompte versé",
                               "Moins paiement reçu"]):  # fmt: skip
        f = _totals(tmp_path, [("Sous-total", "1 000,00"), ("TPS", "50,00"), ("TVQ", "99,75"), ("Total", "1 149,75"),
                               (label, "-500,00"), ("Solde à payer", "649,75")], name=f"fr{i}.pdf")  # fmt: skip
        assert f["grand_total"].value == 1149.75, label
        assert f["grand_total"].status == "check", label
    head = [x for x in _NORTHWIND if x[2] not in ("Consulting services", "550.00")]
    row = [(50, 258, "Acompte reçu sur BC 1234"), (500, 258, "550.00")]
    f = _totals(tmp_path, _PLAIN, head=[*head, *row], name="li.pdf")
    assert (f["grand_total"].value, f["grand_total"].status) == (621.5, VERIFIED)


def test_a_credit_applied_under_a_printed_total_holds_the_total_for_a_person_to_check(tmp_path):
    """B-2626: "Total 1,149.75 | Credit applied -149.75 | Balance due 1,000.00" (a credit memo the supplier took off
    this invoice) had its total verified, the credit never said: posted at 1,149.75 with the credit memo posted as
    well, the credit was taken twice, or the invoice overpaid. Held for a person to check, as a deposit is."""
    labels = [("Credit applied", "Balance due"), ("Less credit memo CM-55", "Amount due"),
              ("Crédit appliqué", "Solde dû"), ("Moins note de crédit NC-55", "Montant dû")]  # fmt: skip
    for i, (label, due) in enumerate(labels):
        f = _totals(tmp_path, [("Subtotal", "1,000.00"), ("GST", "50.00"), ("QST", "99.75"), ("Total", "1,149.75"),
                               (label, "-149.75"), (due, "1,000.00")], name=f"cr{i}.pdf")  # fmt: skip
        assert f["grand_total"].value == 1149.75, label
        assert f["grand_total"].status == "check", label


def test_a_line_item_named_for_a_deposit_or_holdback_or_a_holdback_of_nothing_leaves_the_total_as_it_is(tmp_path):
    """B-2492 held every total of a document printing a deposit or holdback with an amount: a line item's own words
    ("Holdback release - Phase 1 550.00") and a totals row of nothing ("Holdback 0.00") held ordinary invoices too."""
    for i, desc in enumerate(["Holdback release - Phase 1", "10% Holdback release", "Prepayment 50% of order 1234",
                              "Retainage billing - Phase 2", "Deposit received on PO 1234"]):  # fmt: skip
        head = [x for x in _NORTHWIND if x[2] not in ("Consulting services", "550.00")]
        f = _totals(tmp_path, _PLAIN, head=[*head, (50, 258, desc), (500, 258, "550.00")], name=f"li{i}.pdf")
        assert (f["grand_total"].value, f["grand_total"].status) == (621.5, VERIFIED), desc
    f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total", "621.50"), ("Holdback", "0.00")],
                name="none.pdf")  # fmt: skip
    assert (f["grand_total"].value, f["grand_total"].status) == (621.5, VERIFIED)


def test_an_invoice_number_ending_in_a_word_after_a_slash_is_kept_whole(tmp_path):
    head = [x for x in _NORTHWIND if x[2] != "INV-3001"] + [(470, 95, "1234/Revised")]
    assert _totals(tmp_path, _PLAIN, head=head)["invoice_number"].value == "1234/Revised"


def test_the_net_after_an_agency_commission_is_checked(tmp_path):
    f = _totals(tmp_path, [("Gross Total", "$1,400.00"), ("Agency Commission", "($210.00)"),
                           ("Net Amount Due", "$1,190.00")])  # fmt: skip
    assert f["grand_total"].value == 1190.0 and f["grand_total"].status == "check"


def test_a_customer_block_level_with_a_right_aligned_supplier_is_not_the_supplier(tmp_path):
    # The supplier right-aligned at the top right, the customer's block at the top left at about the same height
    # (the review's sweep of layouts): the customer won by its "name over a street address" bonus (B-419).
    import pymupdf

    for i, (vy, cy) in enumerate([(50, 60), (60, 60), (50, 50)]):
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)
        for text, y, size in [("Northwind Supply Ltd.", vy, 11), ("123 King Street West", vy + 13, 9),
                              ("Toronto, ON M5H 1A1", vy + 24, 9)]:  # fmt: skip
            w = pymupdf.get_text_length(text, fontname="hebo" if size == 11 else "helv", fontsize=size)
            page.insert_text((560 - w, y), text, fontsize=size, fontname="hebo" if size == 11 else "helv")
        for x, y, text in [(50, cy, "Acme Industries Inc."), (50, cy + 13, "45 Queen Street"),
                           (50, cy + 26, "Ottawa, ON K1P 1J9"), (380, 130, "Invoice #:"), (470, 130, "INV-1001"),
                           (50, 220, "Description"), (500, 220, "Amount"), (50, 238, "Consulting"),
                           (500, 238, "550.00"),
                           (380, 280, "Subtotal"), (500, 280, "550.00"), (380, 295, "HST 13%"), (500, 295, "71.50"),
                           (380, 310, "Total"), (500, 310, "621.50")]:  # fmt: skip
            page.insert_text((x, y), text, fontsize=10)
        path = tmp_path / f"tr{i}.pdf"
        doc.save(path)
        got = _read(path)["vendor_name"]
        assert not (got.value == "Acme Industries Inc." and got.status in (VERIFIED, "likely")), (vy, cy, got)


def test_a_bare_payment_or_deposit_line_under_a_printed_total_holds_the_total_for_a_person_to_check(tmp_path):
    """B-2628: "Payment received", "Paiement reçu", "Acompte" or "Deposit" with its amount under the total (no "Less")
    left the total verified at the gross amount, more than what is owed. Held for a person to check, as "Less
    payment received" is."""
    for i, label in enumerate(["Payment received", "Paiement reçu", "Acompte", "Deposit", "Payments received"]):
        f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total", "621.50"), (label, "(100.00)"),
                               ("Balance Due", "521.50")], name=f"bare{i}.pdf")  # fmt: skip
        assert f["grand_total"].value == 621.5, label
        assert f["grand_total"].status == "check", label


def test_a_deposit_or_credit_line_with_its_reference_number_holds_the_total_for_a_person_to_check(tmp_path):
    """B-2629: "Less credit memo #55", "Deposit no 1234", "Acompte n° 12", "Moins note de crédit 2026-55": the number
    after the label made the line a registration number's ("No.", "#", a PST number's shape), so what was taken off
    was never read and the total stayed verified. A real GST/HST number's line is still no amount."""
    labels = ["Less credit memo #55", "Deposit no 1234", "Acompte n° 12", "Moins note de crédit 2026-55",
              "Deposit received #4471"]  # fmt: skip
    for i, label in enumerate(labels):
        f = _totals(tmp_path, [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total", "621.50"), (label, "(100.00)"),
                               ("Balance Due", "521.50")], name=f"ref{i}.pdf")  # fmt: skip
        assert f["grand_total"].value == 621.5, label
        assert f["grand_total"].status == "check", label
    f = _totals(tmp_path, [*_PLAIN, ("GST/HST Reg. No.: 123456782 RT0001", "")], name="reg.pdf")
    assert (f["grand_total"].value, f["grand_total"].status) == (621.5, VERIFIED)
    assert f["gst_hst_registration_number"].value == "123456782RT0001"
