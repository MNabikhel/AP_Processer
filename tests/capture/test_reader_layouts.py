"""Reading bugs found by testing on a hard corpus of Canadian invoices (sweep 4): page layouts and printed formats the
rule reader read wrong or not at all. Each fixture is a small generated PDF; the corpus itself is not in the repo."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from ap_coder.capture import analyze
from ap_coder.capture.types import MISSING, VERIFIED
from tests.pdfs import text_pdf as _pdf

TODAY = dt.date(2026, 10, 20)


def _read(path: Path, today: dt.date = TODAY):
    return analyze(path, ocr=False, today=today)


_VENDOR = [
    (60, 60, "Distributions Gagnon Ltd.", 16), (60, 80, "9235 Main St, Halifax, NS B3H 1A1"),
    (60, 95, "GST/HST No. 123456782 RT0001"),
]  # fmt: skip
_TABLE = [
    (60, 330, "Description"), (400, 330, "Qty"), (500, 330, "Amount"),
    (60, 345, "Forklift rental (weekly)"), (400, 345, "2"), (500, 345, "1,000.00"),
    (380, 500, "Subtotal"), (500, 500, "1,000.00"), (380, 515, "HST 15%"), (500, 515, "150.00"),
    (380, 530, "Invoice Total"), (500, 530, "1,150.00"),
]  # fmt: skip


def test_a_grid_that_prints_each_label_under_its_value(tmp_path):
    """A header grid of values, each with its small label printed UNDER it, two rows deep: the value under "Invoice
    Number" is the next row's PO number (one digit off), and the invoice date, the due date and the PO were missed."""
    grid = [
        (60, 200, "5874088"), (160, 200, "25/10/2025"), (260, 200, "8574088"), (360, 200, "09/12/2025"),
        (60, 209, "Invoice Number", 7), (160, 209, "Date", 7), (260, 209, "Sales Order", 7),
        (360, 209, "Payment Due", 7),
        (60, 232, "5874082"), (160, 232, "5847088"), (260, 232, "146890"),
        (60, 241, "PO #", 7), (160, 241, "Reference", 7), (260, 241, "Client ID", 7),
    ]  # fmt: skip
    got = _read(_pdf(tmp_path, _VENDOR + grid + _TABLE)).fields
    assert got["invoice_number"].value == "5874088"
    assert got["invoice_date"].value == "2025-10-25"
    assert got["due_date"].value == "2025-12-09"
    assert got["po_number"].value == "5874082"
    assert got["invoice_number"].status != VERIFIED  # a layout the benchmark has not measured


def test_a_grid_of_labels_over_values_is_still_read_below(tmp_path):
    """The usual grid (labels over values, and an address line just over the labels) is read as before."""
    grid = [
        (60, 189, "Bill To: Kestrel Foods, 12 Bay St"),
        (60, 200, "Invoice Number", 7), (160, 200, "Invoice Date", 7), (260, 200, "PO #", 7),
        (60, 213, "INV-7781"), (160, 213, "2026-09-14"), (260, 213, "PO-5521"),
    ]  # fmt: skip
    got = _read(_pdf(tmp_path, _VENDOR + grid + _TABLE)).fields
    assert (got["invoice_number"].value, got["invoice_date"].value, got["po_number"].value) == (
        "INV-7781",
        "2026-09-14",
        "PO-5521",
    )


def test_one_label_under_its_value_with_a_quote_number_under_the_next(tmp_path):
    """A scan's tilt runs most of a labels-under grid's labels into one line, so the page is not seen to print its
    labels under their values; "Inv # / No de facture" still has its number just over it, and the number under it is
    the quote's, printed right over "Quote # / Soumission". The quote number was verified as the invoice number (the
    page reader, reading the same words, agreed)."""
    import pymupdf

    grid = [
        (60, 200, "075037"), (60, 209, "Inv # / No de facture", 7),
        (160, 200, "4 Mar 2026"), (260, 200, "3 Apr 2026"),
        (160, 209, "Billing Date / Date de facturation Payment Due / Payable avant le", 7),
        (60, 232, "Q-2026-625"), (60, 241, "Quote # / Soumission", 7),
    ]  # fmt: skip
    path = _pdf(tmp_path, _VENDOR + grid + _TABLE)
    with pymupdf.open(path) as doc:
        text = [page.get_text() for page in doc]
    fields = analyze(path, ocr=False, today=TODAY, page_text=text).fields
    got = fields["invoice_number"]
    assert got.value == "075037"
    assert got.status != VERIFIED
    # The labels of the dates over them run into one line: nothing under it reads as a date, the line over each label
    # does (the page reader's transcription, a column of text, is left to disagree: a person checks).
    alone = _read(path).fields
    assert (alone["invoice_date"].value, alone["due_date"].value) == ("2026-03-04", "2026-04-03")


def test_a_business_number_is_not_an_invoice_number(tmp_path):
    """ "GST/HST No. 123456782 RT0001" (its "No." a label of the invoice number's shape) and "782311542 RT 0001" under
    a grid's label were read as the invoice number."""
    from ap_coder.capture.reader import _value_reading
    from ap_coder.capture.types import Box, Line, Word

    def line(text: str) -> Line:
        box = Box(1, 0.1, 0.1, 0.5, 0.12)
        return Line([Word(w, box) for w in text.split()], box, text)

    assert _value_reading("invoice_number", line("782311542 RT 0001"), 0, 1.0, "x") is None
    assert _value_reading("invoice_number", line("No. 123456782 RT0001"), 4, 1.0, "x") is None
    assert _value_reading("invoice_number", line("No. 123456782"), 4, 1.0, "x").value == "123456782"
    assert _value_reading("invoice_number", line("Net30days"), 0, 1.0, "x") is None  # the terms, OCR run together


def test_a_credit_whose_title_is_lost_is_known_by_its_credit_total(tmp_path):
    """A faxed credit memo printed with positive amounts lost its "CREDIT MEMO" title (and the supplier's name) to the
    fax: the amounts were verified as a bill's, positive, and the customer's name over "Attn: Accounts Payable" was
    verified as the supplier."""
    lines = [
        (300, 120, "6484 Main St, Vancouver, BC V9Y 9N3"), (300, 135, "GST No. 123456782 RT0001"),
        (60, 205, "Groupe Boisvert ltee", 12), (60, 220, "Attn: Accounts Payable"), (60, 235, "2818 Albert St"),
        (60, 280, "Credit No: CM2025-59874"), (300, 280, "Date: 2026-04-21"),
        (60, 330, "Description"), (400, 330, "Qty"), (500, 330, "Amount"),
        (60, 345, "Forklift rental (weekly)"), (400, 345, "2"), (500, 345, "1,000.00"),
        (380, 500, "Sub Total:"), (500, 500, "1,000.00"), (380, 515, "G.S.T. (5%):"), (500, 515, "50.00"),
        (380, 530, "CREDIT TOTAL:"), (500, 530, "1,050.00"),
    ]  # fmt: skip
    got = _read(_pdf(tmp_path, lines))
    assert (got.fields["subtotal"].value, got.fields["gst_amount"].value, got.fields["grand_total"].value) == (
        -1000.0,
        -50.0,
        -1050.0,
    )
    assert got.line_items[0].amount == -1000.0
    assert got.fields["vendor_name"].value != "Groupe Boisvert ltee"


def test_an_invoices_credit_line_does_not_make_it_a_credit(tmp_path):
    """ "Credit total" on an invoice (a line smaller than its total) is not the document's total."""
    lines = _VENDOR + [(380, 150, "Invoice No:"), (460, 150, "INV-7781")] + _TABLE + [
        (380, 560, "Credit total"), (500, 560, "25.00"),
    ]  # fmt: skip
    assert _read(_pdf(tmp_path, lines)).fields["grand_total"].value == 1150.0


def test_an_amount_nothing_confirms_on_a_scan_is_not_verified():
    """A photo's tilt put the shipping line's amount on the "Sub Total" label; both OCR reads agreed, no total was read
    and nothing added up, and the wrong subtotal was verified on the measured record of its evidence alone."""
    from ap_coder.capture.confidence import fuse
    from ap_coder.capture.types import Box, Reading

    box = [Box(1, 0.8, 0.57, 0.95, 0.6)]
    by_source = {
        s: {"subtotal": [Reading("subtotal", 171.03, "171,03", box, 0.95, "label-inline")]} for s in ("rules", "ocr2")
    }
    scan = fuse(by_source, [], layout_source="ocr", fields=("subtotal",))[0]["subtotal"]
    assert scan.value == 171.03 and scan.status != VERIFIED


def _tilted_scan(rows: list[tuple[float, float, str]], skew: float):
    """A scanned page's layout, tilted by ``skew`` (down per across): (x, y on the straight page, text) per segment."""
    from ap_coder.capture.layout import group_lines
    from ap_coder.capture.types import Box, DocLayout, PageLayout, Word

    words = []
    for x, y, text in rows:
        at = x
        for w in text.split():
            width = 0.0085 * len(w)
            dy = skew * (at + width / 2 - 0.5)
            words.append(Word(w, Box(1, at, y + dy, at + width, y + 0.016 + dy), 0.95, "ocr"))
            at += width + 0.006
    page = PageLayout(1, 1700, 2200, words, group_lines(words, 1), skew=skew)
    return DocLayout([page], "ocr")


def test_a_tilted_scans_label_is_read_level_with_its_value():
    """A scan tilted 2.5 degrees: the value two inches right of "Invoice Number" sits a row lower, level with "Bill of
    lading No."'s value, and the next row's number (one digit off) was read as the invoice number. The line items were
    read straightened; the header was not."""
    from ap_coder.capture.reader import read_fields

    rows = [
        (0.08, 0.237, "B/L No."), (0.44, 0.237, "1803062"),
        (0.08, 0.258, "Invoice Number"), (0.44, 0.258, "1803462"),
        (0.08, 0.279, "Ship Via"), (0.44, 0.279, "UPS Ground"),
    ]  # fmt: skip
    got = read_fields(_tilted_scan(rows, 0.045))["invoice_number"][0]
    assert got.value == "1803462"
    printed = 0.258 + 0.045 * (0.44 + 0.0085 * 7 / 2 - 0.5)  # where the number is printed on the tilted page
    assert got.boxes[0].y0 <= printed + 0.001 and got.boxes[0].y1 >= printed + 0.015


def test_labels_under_values_the_value_to_the_right_is_the_next_labels():
    """Labels under their values, on a scan whose rows are a little off: the next column's value ("A-26-54597", over
    "Applies to Invoice") sits level with "Credit Note #" and was read as the credit's number."""
    from ap_coder.capture.reader import read_fields

    rows = [
        (0.08, 0.282, "2025-09-11"), (0.08, 0.300, "Credit Date"),
        (0.25, 0.291, "CM2026-77832"), (0.25, 0.308, "Credit Note #"),
        (0.43, 0.302, "A-26-54597"), (0.43, 0.319, "Applies to Invoice"),
        (0.60, 0.305, "4500070761"), (0.60, 0.322, "Customer PO"),
    ]  # fmt: skip
    got = read_fields(_tilted_scan(rows, 0.0))
    assert got["invoice_number"][0].value == "CM2026-77832"
    assert got["po_number"][0].value == "4500070761"


def test_a_title_glued_to_its_number_read_twice_by_ocr():
    """OCR read "TAX INVOICE 82-78605" as "TAX INVOICE82-78605 82-78605": the invoice number was the two run together,
    "82-7860582-78605"."""
    from ap_coder.capture.reader import _glued_title_numbers

    rows = [(0.5, 0.05, "TAX INVOICE82-78605 82-78605"), (0.5, 0.2, "INVOICEA-2026-29266")]
    assert [r.value for r in _glued_title_numbers(_tilted_scan(rows, 0.0))] == ["82-78605", "A-2026-29266"]


def test_compact_dates_with_a_month_name(tmp_path):
    """ "12APR26" (day, month and two-digit year run together) and "Oct-15-26" (month, day and year by dashes) were
    not read as dates at all; a number with such a date inside it is still a number."""
    from ap_coder.capture.normalize import parse_date, parse_dates
    from ap_coder.capture.supplier import parse_date as template_date

    assert parse_date("12APR26") == "2026-04-12"
    assert parse_date("Billing Date: 24NOV25") == "2025-11-24"
    assert parse_date("Oct-15-26") == "2026-10-15"
    assert parse_date("Sept-05-2026") == "2026-09-05"
    assert parse_dates("INV-12MAR26") == [] and parse_dates("SKU 12ABC26") == []
    assert (template_date("12APR26"), template_date("Oct-15-26")) == ("2026-04-12", "2026-10-15")
    lines = _VENDOR + [
        (380, 150, "Invoice No:"), (460, 150, "INV-12MAR26"), (380, 165, "Invoice Date:"), (460, 165, "12APR26"),
        (380, 180, "Due Date:"), (460, 180, "Oct-15-26"),
    ] + _TABLE  # fmt: skip
    got = _read(_pdf(tmp_path, lines)).fields
    assert (got["invoice_number"].value, got["invoice_date"].value, got["due_date"].value) == (
        "INV-12MAR26",
        "2026-04-12",
        "2026-10-15",
    )


QUEBEC_HEAD = ["Fournitures Lavoie Inc.", "45 rue Principale, Laval, QC H7N 1A1"]
QUEBEC_TAIL = ["Date : 20 octobre 2026", "Sous-total : 100,00 $", "TPS 5 % : 5,00 $", "TVQ 9,975 % : 9,98 $",
               "Total : 114,98 $"]  # fmt: skip


def _quebec(tmp_path, name, rows):
    path = _pdf(tmp_path, [(50, 50 + 16 * i, t) for i, t in enumerate([*QUEBEC_HEAD, *rows, *QUEBEC_TAIL])], name=name)
    return analyze(path, ocr=False, tables=False).fields


@pytest.mark.parametrize(
    ("title", "label"),
    [("NOTE DE CREDIT", "No de note : NC-77"), ("NOTE DE CREDIT", "No. de la note : NC-77"),
     ("AVOIR", "Avoir no : NC-77"), ("AVOIR", "N° d'avoir : NC-77")],
)  # fmt: skip
def test_a_french_credit_notes_number_is_read_after_its_label(tmp_path, title, label):
    """B-1541: "No de note", "No. de la note" and "Avoir no" (a Quebec credit note's number) were not labels: the
    number came out missing."""
    rows = ["TPS : 123456782 RT0001", "TVQ : 1234567890 TQ0001", title, label]
    assert _quebec(tmp_path, "nc.pdf", rows)["invoice_number"].value == "NC-77"


def test_french_tax_numbers_with_no_before_the_tax_and_no_program_account_are_read(tmp_path):
    """B-1541: "No TPS : 123456782" and "No TVQ : 1234567890" (the numbers alone, "No" first as French puts it) were
    not read at all: both came out missing. They are read as printed, never verified (the whole number is longer)."""
    fields = _quebec(tmp_path, "regs.pdf", ["No TPS : 123456782", "No TVQ : 1234567890", "FACTURE",
                                            "No de facture : F-77"])  # fmt: skip
    gst, qst = fields["gst_hst_registration_number"], fields["qst_registration_number"]
    assert gst.value == "123456782" and gst.status != VERIFIED
    assert qst.value == "1234567890" and qst.status != VERIFIED
    # The QST alone after "QST:" too, and never the customer's.
    fields = _quebec(tmp_path, "qst.pdf", ["GST/HST Registration: 123456782", "QST: 1234567890", "FACTURE",
                                           "No de facture : F-77"])  # fmt: skip
    assert fields["qst_registration_number"].value == "1234567890"
    fields = _quebec(tmp_path, "client.pdf", ["TPS : 123456782 RT0001", "No TVQ du client : 1234567890", "FACTURE",
                                              "No de facture : F-77"])  # fmt: skip
    assert fields["qst_registration_number"].status == MISSING


@pytest.mark.parametrize("label", ["Prepared for:", "Purchaser:", "Buyer:", "Recipient:", "Destinataire :",
                                   "Adressé à :", "Bill To:"])  # fmt: skip
def test_the_customer_under_any_bill_to_style_label_is_never_the_vendor(tmp_path, label):
    """B-1542: the supplier's name only in its logo (a picture), the customer's block under "Prepared for:" (or
    "Purchaser:", "Buyer:", "Destinataire :"): the customer was read as the vendor, shown Likely. Only "Bill To"-style
    labels marked a customer's block."""
    cells = [(50, 90, "88 Bay St, Toronto, ON M5J 2N8"), (50, 104, "416-555-0100  info@brightline.ca"),
             (400, 60, "INVOICE", 16), (400, 80, "Invoice No: 90311"), (400, 94, "Date: 2026-10-20"),
             (50, 150, label), (50, 164, "Our Company Inc."), (50, 178, "1 King St W, Toronto, ON M5H 1A1"),
             (50, 266, "Office cleaning, October"), (480, 266, "100.00"), (380, 400, "Subtotal 100.00"),
             (380, 416, "HST 13% 13.00"), (380, 432, "Total 113.00")]  # fmt: skip
    vendor = analyze(_pdf(tmp_path, cells, name="logo.pdf"), ocr=False, tables=False).fields["vendor_name"]
    assert vendor.value != "Our Company Inc.", vendor


_LARGE_HEADING = [
    (330, 330, "Total before tax"), (500, 330, "1,900.00"), (330, 345, "GST 5%"), (500, 345, "95.00"),
    (330, 360, "Total"), (500, 360, "1,995.00"), (60, 200, "Date:"), (120, 200, "2026-01-20"),
    (60, 215, "No:"), (120, 215, "AT-7731"), (36, 700, "GST/HST Reg. No. 734316789 RT0001"),
]  # fmt: skip


def _large_heading(tmp_path: Path, title: str, size: float, small: list[tuple], font: str = "cobo"):
    """A page whose heading is set in a large type beside rows of small text."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((36, 63), title, fontsize=size, fontname=font)
    for x, y, text in [*small, *_LARGE_HEADING]:
        page.insert_text((x, y), text, fontsize=9, fontname="cour" if font == "cobo" else "helv")
    doc.save(tmp_path / "heading.pdf")
    return tmp_path / "heading.pdf"


_LETTERHEAD = [(330, 56, "Juniper Lane Training Institute Inc."), (330, 79, "2004 Portage Ave"),
               (330, 91, "Red Deer, AB T3J 7M2")]  # fmt: skip


@pytest.mark.parametrize("title", ["CREDIT NOTE", "CREDIT MEMO", "NOTE DE CRÉDIT"])
def test_a_credits_large_heading_beside_small_text_is_one_heading(tmp_path, title):
    """B-3891: the space in a large "CREDIT NOTE" (a typewriter face's is as wide as a letter) was measured against the
    small text at its right, so the heading came apart into "CREDIT" and "NOTE", and the credit was read as an invoice
    of the same amount, "verified", with nothing said."""
    got = _read(_large_heading(tmp_path, title, 22, _LETTERHEAD))
    assert (got.fields["grand_total"].value, got.fields["gst_amount"].value) == (-1995.0, -95.0)


def test_the_word_tax_of_a_large_heading_is_no_label(tmp_path):
    """B-3891: of a large "TAX INVOICE" that came apart, "TAX" was a label, and the street number under it the tax."""
    address = [(36, 162, "Maple Ridge Holdings Ltd."), (36, 174, "5506 Main St"), (36, 186, "Lethbridge, AB T8N 8A5")]
    got = _read(_large_heading(tmp_path, "TAX INVOICE", 34, [*_LETTERHEAD, *address])).fields
    assert (got["tax_total"].value, got["gst_amount"].value, got["grand_total"].value) == (95.0, 95.0, 1995.0)


@pytest.mark.parametrize("font", ["cobo", "hebo", "tibo"])
@pytest.mark.parametrize("company", ["Prairie Fasteners Ltd.", "Gravel & Sons Ltd."])
def test_two_rows_of_small_text_beside_a_tall_heading_stay_two_rows(tmp_path, font, company):
    """B-3891: a heading as tall as two rows of the header grid beside it put them on one row, their words mixed by
    where they stand across ("Invoice Customer No: PO:"): no invoice number or PO read, or no supplier."""
    grid = [(420, 61, "Invoice No:"), (510, 61, "AT-5512"), (420, 71, "Customer PO:"), (510, 71, "4500012345"),
            (420, 82, "Due Date:"), (510, 82, "2026-02-19")]  # fmt: skip
    size = 24 if font == "cobo" else 32
    got = _read(_large_heading(tmp_path, company, size, grid, font)).fields
    assert (got["invoice_number"].value, got["po_number"].value, got["due_date"].value) == (
        "AT-5512", "4500012345", "2026-02-19")  # fmt: skip
    assert got["vendor_name"].value == company


def test_rows_of_one_size_of_type_are_put_together_as_before():
    """The sizes count only where they differ by half and more: words of one row whose boxes differ a little (OCR's)
    and a dash with a box of its own height stay on the row, and its columns stay apart."""
    from ap_coder.capture.layout import group_lines
    from ap_coder.capture.types import Box, Word

    words = [Word(t, Box(1, x0, y0, x1, y1), 1.0, "ocr") for t, x0, y0, x1, y1 in [
        ("Invoice", 0.10, 0.100, 0.16, 0.112), ("no", 0.165, 0.103, 0.18, 0.112), ("-", 0.185, 0.106, 0.19, 0.108),
        ("A12", 0.195, 0.100, 0.22, 0.113), ("Total", 0.60, 0.100, 0.64, 0.112), ("95.00", 0.70, 0.101, 0.74, 0.112),
    ]]  # fmt: skip
    assert sorted(ln.text for ln in group_lines(words, 1)) == ["95.00", "Invoice no - A12", "Total"]


def _drawn(tmp_path: Path, items: list[tuple]) -> Path:
    """A page of (x, y, text, size, face)."""
    import pymupdf

    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        for x, y, text, size, face in items:
            page.insert_text((x, y), text, fontsize=size, fontname=face)
        doc.save(tmp_path / "drawn.pdf")
    return tmp_path / "drawn.pdf"


def _small(*rows: tuple) -> list[tuple]:
    return [(x, y, text, 8, "cour") for x, y, text in rows]


@pytest.mark.parametrize("size,gap", [(20, 23), (24, 33)])
def test_a_suppliers_name_and_a_title_in_one_large_type_stay_two(tmp_path, size, gap):
    """B-3899: B-3891 measured the gap between a supplier's name and the title beside it, both large, at their size
    and put them on one line ("Prairie Fasteners Ltd. AVOIR") where small text stood on the row: a credit read right
    before was read as a bill, "verified", with nothing said. A heading's space is about as wide as its letters."""
    import pymupdf

    name = "Prairie Fasteners Ltd."
    title = 36 + pymupdf.get_text_length(name, "hebo", size) + gap
    after = title + pymupdf.get_text_length("AVOIR", "hebo", size) + 14
    got = _read(_drawn(tmp_path, [
        (36, 60, name, size, "hebo"), (title, 60, "AVOIR", size, "hebo"),
        *_small((after, 58, "Page 1 of 1 2026-09-20"), (36, 76, "2004 Portage Ave"), (36, 88, "Red Deer, AB T4N 3T2"),
                (400, 140, "No:"), (480, 140, "AT-7731"), (400, 154, "Date:"), (480, 154, "2026-09-20"),
                (380, 420, "Subtotal"), (500, 420, "1,900.00"), (380, 435, "GST 5%"), (500, 435, "95.00"),
                (380, 450, "Total"), (500, 450, "1,995.00")),
    ])).fields  # fmt: skip
    assert (got["grand_total"].value, got["gst_amount"].value) == (-1995.0, -95.0)
    assert got["vendor_name"].value == name


def test_a_small_cr_after_a_large_total_is_the_totals_own(tmp_path):
    """B-3899: the "CR" of a large total set in small type came off it (B-3891 measured the space before it at the
    small type's size), and the total of a credit was read positive."""
    got = _read(_drawn(tmp_path, [
        *_small((36, 60, "Prairie Fasteners Ltd."), (36, 76, "Red Deer, AB T4N 3T2"),
                (400, 140, "No:"), (480, 140, "AT-7731"), (400, 154, "Date:"), (480, 154, "2026-09-20"),
                (330, 420, "Subtotal"), (480, 420, "1,900.00 CR"), (330, 435, "GST 5%"), (490, 435, "95.00 CR")),
        (330, 480, "Total", 8, "cour"), (430, 480, "1,995.00", 20, "cour"), (538, 480, "CR", 6, "cour"),
    ])).fields  # fmt: skip
    assert [got[f].value for f in ("subtotal", "gst_amount", "grand_total")] == [-1900.0, -95.0, -1995.0]


def test_a_name_beside_a_tall_heading_and_the_address_under_it_stay_two_rows():
    """Three sizes of type (B-3899): the address under the supplier's name, level with the foot of a tall heading but
    not with the name, was put on the name's row ("Juniper 2004 Portage Lane Ave Supply Inc.")."""
    from ap_coder.capture.layout import group_lines
    from ap_coder.capture.types import Box, Word

    words = [Word(t, Box(1, x0, y0, x1, y1), 1.0, "text") for t, x0, y0, x1, y1 in [
        ("CREDIT", 0.50, 0.036, 0.70, 0.090), ("NOTE", 0.73, 0.036, 0.86, 0.090),
        ("Juniper", 0.06, 0.060, 0.13, 0.080), ("Supply", 0.137, 0.060, 0.20, 0.080),
        ("2004", 0.06, 0.080, 0.09, 0.092), ("Portage", 0.094, 0.080, 0.14, 0.092), ("Ave", 0.144, 0.080, 0.17, 0.092),
    ]]  # fmt: skip
    assert sorted(ln.text for ln in group_lines(words, 1)) == ["2004 Portage Ave", "CREDIT NOTE", "Juniper Supply"]
