"""Reading the invoice date and number as real invoices print them (sweep 4): titles that carry the number and the date
("Rechnung Nr. 471102 vom 05.03.2018", "Facture n° 562044 du 2 juillet 2015"), receipts, other languages' months,
a credit note's own number beside the invoice it credits, and day/month order. Every fixture is generated here."""

from __future__ import annotations

import datetime as dt
import itertools
from pathlib import Path

import pytest

from ap_coder.capture import analyze
from ap_coder.capture.normalize import parse_date
from ap_coder.capture.reader import read_fields
from ap_coder.capture.types import CHECK, VERIFIED, Box, DocLayout, PageLayout, Word
from tests.pdfs import text_pdf as _pdf

TODAY = dt.date(2026, 10, 20)


def _read(path: Path):
    return analyze(path, ocr=False, today=TODAY, tables=False)


def _scan(rows: list[tuple[float, float, str]]) -> DocLayout:
    """A scanned page's layout: (x, y, text) per OCR line, in fractions of the page."""
    from ap_coder.capture.layout import group_lines

    words = []
    for x, y, text in rows:
        at = x
        for w in text.split():
            width = 0.0085 * len(w)
            words.append(Word(w, Box(1, at, y, at + width, y + 0.016), 0.95, "ocr"))
            at += width + 0.006
    return DocLayout([PageLayout(1, 1700, 2200, words, group_lines(words, 1))], "ocr")


def _top(layout: DocLayout, field: str):
    found = read_fields(layout).get(field) or []
    return found[0] if found else None


_TOTALS = [(380, 600, "Nettobetrag"), (500, 600, "1.000,00"), (380, 615, "Umsatzsteuer 19%"), (500, 615, "190,00"),
           (380, 630, "Gesamtbetrag"), (500, 630, "1.190,00")]  # fmt: skip


def test_a_german_title_with_the_number_and_the_date_gives_both(tmp_path):
    # "Handelsrechnung (380) Nr. 471102 vom 05.03.2018": a German invoice's title carries its number and its date (the
    # "Rechnungsnummer" and "Rechnungsdatum" labels are not printed). Neither was read.
    path = _pdf(
        tmp_path,
        [
            (60, 50, "Muster Lieferant GmbH", 14),
            (60, 90, "Handelsrechnung (380) Nr. 471102 vom 05.03.2018", 13),
            (60, 120, "Liefer- und Leistungsdatum:"),
            (250, 120, "04.03.2018"),
            *_TOTALS,
        ],
    )
    f = _read(path).fields
    assert f["invoice_number"].value == "471102"
    assert f["invoice_date"].value == "2018-03-05"
    assert f["invoice_date"].status != VERIFIED  # read from a title, not a label: measured apart, a person sees it


def test_the_date_after_the_number_may_be_the_next_pieces_of_the_row(tmp_path):
    # "Gutschrift (389) | Nr. 471102 | vom | 05.03.2018": the row printed in four pieces.
    path = _pdf(
        tmp_path,
        [
            (60, 50, "Muster Lieferant GmbH", 14),
            (60, 90, "Gutschrift (389)", 13),
            (330, 90, "Nr. 471102", 13),
            (420, 90, "vom", 13),
            (455, 90, "05.03.2018", 13),
            *_TOTALS,
        ],
    )
    f = _read(path).fields
    assert f["invoice_number"].value == "471102"
    assert f["invoice_date"].value == "2018-03-05"


def test_a_french_invoice_number_dated_du_gives_the_invoice_date_but_not_a_period(tmp_path):
    # "Facture n°562044387 du 02 Juillet 2015": the date the invoice was issued, after its number.
    layout = _scan([(0.07, 0.10, "Fibre Services SAS"), (0.07, 0.38, "Facture n°562044387 du 02 Juillet 2015")])
    assert _top(layout, "invoice_date").value == "2015-07-02"
    assert _top(layout, "invoice_number").value == "562044387"
    # "Facture no 4471 du 01/03/2026 au 31/03/2026": the period billed, not the invoice's date.
    period = _scan([(0.07, 0.10, "Fibre Services SAS"), (0.07, 0.38, "Facture no 4471 du 01/03/2026 au 31/03/2026")])
    assert _top(period, "invoice_date") is None


def test_an_english_number_issued_at_a_date_gives_the_date():
    layout = _scan([(0.1, 0.1, "Bei Spiel GmbH"), (0.1, 0.42, "Invoice # RE-20201121/508 issued at 2020-11-21")])
    assert _top(layout, "invoice_number").value == "RE-20201121/508"
    assert _top(layout, "invoice_date").value == "2020-11-21"


def test_a_grid_of_beleg_labels_with_the_colon_beside_the_value(tmp_path):
    # "Beleg-Nr | : RK21012345", "Beleg-Datum | : 16.09.2013": the label's colon printed in the value's column was taken
    # for another label before the value, and the German "document number / date" labels were not known.
    path = _pdf(
        tmp_path,
        [
            (40, 50, "MUSTERLIEFERANT GMBH", 12),
            (370, 50, "RECHNUNGS-KORREKTUR"),
            (370, 80, "Beleg-Nr"),
            (470, 80, ": RK21012345"),
            (370, 92, "Beleg-Datum"),
            (470, 92, ": 16.09.2013"),
            (370, 104, "Bestell-Nr"),
            (470, 104, ": B123456789"),
            *_TOTALS,
        ],
    )
    f = _read(path).fields
    assert f["invoice_number"].value == "RK21012345"
    assert f["invoice_date"].value == "2013-09-16"


def test_months_of_other_languages_are_read():
    assert parse_date("24. Januar 2014") == "2014-01-24"
    assert parse_date("11. März 2014") == "2014-03-11"
    assert parse_date("29 maart 2014") == "2014-03-29"
    assert parse_date("10 de febrero de 2022") == "2022-02-10"
    assert parse_date("12 de março de 2020") == "2020-03-12"
    assert parse_date("3 dicembre 2021") == "2021-12-03"
    # Short forms that are English words are not months: "1 set 2500" is a quantity and a price.
    assert parse_date("1 set 2500") is None


def test_a_month_name_with_a_two_digit_year_or_between_slashes_or_after_the_year_is_read(tmp_path):
    for printed, iso in [("Dec 31/26", "2026-12-31"), ("Oct 30/26", "2026-10-30"), ("Dec. 31/26", "2026-12-31"),
                         ("31/Dec/2026", "2026-12-31"), ("31/Dec/26", "2026-12-31"),
                         ("2026-Dec-31", "2026-12-31"), ("2026/Dec/31", "2026-12-31")]:  # fmt: skip
        assert parse_date(printed) == iso, printed
    # Not inside an invoice number, nor a date and a time run together.
    for printed in ["INV-12MAR26", "INV-DEC-31-26", "PO 2026-DEC-31A", "Dec 31 26:00"]:
        assert parse_date(printed) is None, printed
    path = _pdf(tmp_path, [
        (50, 60, "Northwind Supply Ltd.", 14), (50, 76, "500 Dock Road, Calgary, AB T2P 1J9"), (400, 60, "INVOICE"),
        (330, 90, "Invoice No:"), (430, 90, "NW-1004"), (330, 106, "Invoice Date:"), (430, 106, "Oct 15/26"),
        (330, 122, "Due Date:"), (430, 122, "Nov 14/26"), (380, 200, "Total"), (500, 200, "131.25"),
    ])  # fmt: skip
    f = _read(path).fields
    assert (f["invoice_date"].value, f["due_date"].value) == ("2026-10-15", "2026-11-14")


def test_a_month_name_then_two_numbers_or_a_month_run_into_its_day_is_no_two_digit_year_date():
    """B-2495 read "Mon D YY" with spaces, and "MAY15/24", as dates: a delivery time, a quantity, a lot or a model
    number became a date."""
    from ap_coder.core.parsing import parse_dates

    for text in ["Delivery Oct 30 12 pm", "Qty: May 2 24 pcs", "Lot JAN 10 50", "Model: OCT 1 10 BLK", "Jun 30 30 days",
                 "Ref MAY15/24", "DEC 31 26"]:  # fmt: skip
        assert parse_dates(text) == [], text


def test_a_page_number_run_into_the_label_still_reads_the_date():
    # OCR ran "Page 1/2" into the next words: "Page1/2 Invoice date(Y-M-D) 2025-06-21".
    layout = _scan([(0.06, 0.07, "POSTES CANADA"), (0.61, 0.07, "Page1/2 Invoice date(Y-M-D) 2025-06-21")])
    assert _top(layout, "invoice_date").value == "2025-06-21"


def test_a_receipts_number_and_date_are_read():
    # "ReceiptNumber334567", "ReceiptDate01/18/2024" (OCR glued the words), and "Receipt # No.: 9876".
    layout = _scan(
        [(0.27, 0.19, "Contoso"), (0.27, 0.46, "ReceiptNumber334567"), (0.27, 0.49, "ReceiptDate01/18/2024")]
    )
    assert _top(layout, "invoice_number").value == "334567"
    assert _top(layout, "invoice_date").value == "2024-01-18"
    other = _scan([(0.6, 0.03, "Project Statement"), (0.77, 0.11, "Receipt # No.: 9876")])
    assert _top(other, "invoice_number").value == "9876"


def test_a_credit_notes_own_number_not_the_invoice_it_credits(tmp_path):
    # A French credit note: "Avoir AV-2017-0005" is its number, "Facture liée FA-2017-0010" the invoice it credits.
    # The credit's number was not read and the invoice's was taken for it (likely).
    path = _pdf(
        tmp_path,
        [(40, 40, "Moulin Rouge SARL", 12), (40, 90, "Avoir AV-2017-0005", 16), (40, 210, "Date de facture"),
         (190, 210, "16/11/2017"), (40, 226, "Facture liée"), (190, 226, "FA-2017-0010"), (380, 600, "Total HT"),
         (500, 600, "-100,00"), (380, 615, "TVA 20%"), (500, 615, "-20,00"), (380, 630, "Total TTC"),
         (500, 630, "-120,00")],
    )  # fmt: skip
    assert _read(path).fields["invoice_number"].value == "AV-2017-0005"
    # Its scan, OCR glued the title to the number: "AvoirAV-2017-0005".
    scan = _scan([(0.07, 0.11, "AvoirAV-2017-0005"), (0.07, 0.36, "Facture liee"), (0.27, 0.36, "FA-2017-0010")])
    assert _top(scan, "invoice_number").value == "AV-2017-0005"


def test_a_us_customers_invoice_shows_an_unsettled_date_month_first_for_a_person_to_check(tmp_path):
    # "Date: 9/10/2020" on a statement to a customer in Walnut, WY, with no Canadian address or GST number and no other
    # date to settle it: it was shown day first (October 9). US invoices print the month first; shown so, still checked.
    path = _pdf(
        tmp_path,
        [(40, 40, "Contoso Training", 14), (450, 70, "Date: 9/10/2020"), (450, 82, "Statement # 9876"),
         (100, 110, "Sold To"), (150, 110, "Wingtip Toys"), (150, 122, "554 Magnolia Way"),
         (150, 134, "Walnut, WY, 98432"), (380, 600, "Subtotal"), (500, 600, "$1,000.00"), (380, 615, "Sales Tax"),
         (500, 615, "$30.00"), (380, 630, "Total"), (500, 630, "$1,030.00")],
    )  # fmt: skip
    f = _read(path).fields
    assert f["invoice_date"].value == "2020-09-10"
    assert f["invoice_date"].status == "check"


def test_a_date_printed_with_points_is_not_turned_month_first_by_a_german_postcode(tmp_path):
    # "DE 80333 München" reads as a Delaware ZIP code; a date printed 05.03.2018 is a European one: day first.
    path = _pdf(
        tmp_path,
        [(60, 50, "Lieferant GmbH", 14), (60, 70, "DE 80333 München"), (60, 90, "Rechnungsdatum: 05.03.2018"),
         *_TOTALS],
    )  # fmt: skip
    assert _read(path).fields["invoice_date"].value == "2018-03-05"


def test_a_year_run_into_the_time_is_not_read_as_the_year():
    # A receipt's "02/15/10 11:10AM" as OCR read it: "02/15/1011:10AM". It was read as 1011-02-15 (check).
    assert parse_date("02/15/1011:10AM") == "2010-02-15"
    assert parse_date("Date 15/02/1011") is None  # no invoice is dated 1011


def test_a_date_run_into_its_time_is_read():
    # OCR drops the space between a receipt's date and time.
    assert parse_date("27Mar201818:46") == "2018-03-27"
    assert parse_date("2018-02-1514:33:37") == "2018-02-15"
    assert parse_date("12/29/20149:54:44PM") == "2014-12-29"
    assert parse_date("2/25/125:21PM0204") == "2012-02-25"
    assert parse_date("Jun14/201718:0:41#1056651") == "2017-06-14"
    assert parse_date("Ju1/15/2017_12:25") == "2017-07-15"
    assert parse_date("1/2/2026 10:30", prefer_day_first=True) == "2026-02-01"  # a date and time apart: as before


def test_a_receipts_unlabelled_date_and_time_is_its_date_but_a_labelled_date_comes_first():
    # "6/10/2019 13:59" under the store's address, no "Date" printed: when the receipt was issued.
    receipt = _scan([(0.37, 0.09, "Contoso"), (0.18, 0.26, "Redmond, WA 98052"), (0.18, 0.40, "6/10/2019 13:59"),
                     (0.18, 0.44, "Sales Associate: Paul"), (0.27, 0.74, "Sub-Total"),
                     (0.55, 0.74, "$1098.99")])  # fmt: skip
    got = _top(receipt, "invoice_date")
    assert got.value == "2019-06-10" and got.method.startswith("date-time")
    # An invoice with its date labelled: the stamp of a printout or a call log does not outrank it.
    invoice = _scan([(0.1, 0.05, "Printed 2026-10-20 14:33"), (0.1, 0.10, "Invoice Date: 2026-10-01"),
                     (0.1, 0.5, "2026-09-12 10:32 Call to 555-0101")])  # fmt: skip
    assert _top(invoice, "invoice_date").value == "2026-10-01"
    # A stamp after another date's label is that date's.
    due = _scan([(0.1, 0.10, "Due Date 2026-11-01 17:00")])
    assert _top(due, "invoice_date") is None


def test_receipt_and_cash_invoice_labels_and_ocr_zero_in_a_label():
    layout = _scan([(0.4, 0.21, "Cash Inv No.:7803F712"), (0.29, 0.14, "INV0ICE 86907-1")])
    found = [r.value for r in read_fields(layout)["invoice_number"]]
    assert "7803F712" in found and "86907-1" in found
    assert _top(_scan([(0.66, 0.13, "FECHA:31-10-21")]), "invoice_date").value == "2021-10-31"
    assert _top(_scan([(0.25, 0.15, "Data da Emissão: 12/03/2020")]), "invoice_date").value == "2020-03-12"


def test_an_invoice_number_run_into_the_next_word_is_cut_at_the_word():
    # "INV No.:1128461Cashier:Thandar": OCR lost the space after the number; it was read "1128461Cashier".
    layout = _scan([(0.26, 0.16, "RESTORAN WAN SHENG"), (0.06, 0.39, "INV No.:1128461Cashier:Thandar")])
    assert _top(layout, "invoice_number").value == "1128461"


def test_a_receipts_item_number_is_not_its_number():
    # A receipt's first item "15.Dumplings au porc" under "#1" (the guest): read as the invoice number "15.Dumplings".
    layout = _scan([(0.27, 0.05, "Restaurant Ethan"), (0.21, 0.24, "#1"), (0.21, 0.258, "2015-08-23 20:45:57 Waiter"),
                    (0.21, 0.276, "15.Dumplings au porc et nappa"), (0.65, 0.276, "$7.95")])  # fmt: skip
    assert _top(layout, "invoice_number") is None
    # Under a label of its own as well.
    other = _scan([(0.21, 0.24, "Bill No."), (0.21, 0.258, "15.Dumplings au porc et nappa")])
    assert _top(other, "invoice_number") is None


def test_a_label_whose_value_is_printed_after_it_does_not_take_the_next_lines():
    # "GROUND FLOOR, NO.4 &6," (an address): "No." with its own value "4", no number; the postal code two lines down
    # ("47500 SUBANG JAYA") was read as the invoice number.
    layout = _scan([(0.04, 0.30, "GROUND FLOOR, NO.4 &6,"), (0.04, 0.32, "JALAN SS 15/4B,"),
                    (0.04, 0.34, "47500 SUBANG JAYA, SELANGOR")])  # fmt: skip
    assert _top(layout, "invoice_number") is None


def test_a_title_glued_to_a_number_with_slashes_beats_a_customer_reference():
    # The second OCR read "Invoice INV/2023/03/0008" as "InvoiceINV/2023/03/0008", the first as "Invoice.INV/...":
    # neither reading was strong, and "Reference: | CUSTREF123" (the customer's reference) was taken for the number.
    layout = _scan([(0.05, 0.25, "InvoiceINV/2023/03/0008"), (0.67, 0.29, "Reference:"), (0.67, 0.31, "CUSTREF123")])
    assert _top(layout, "invoice_number").value == "INV/2023/03/0008"


def test_a_date_after_a_failed_one_is_read_and_a_time_may_be_the_next_piece_of_the_row():
    # "31/31/2020 05/06/2020": the first is no date; the next word is read.
    assert parse_date("31/31/2020 05/06/2020", prefer_day_first=True) == "2020-06-05"
    # But no date is pulled out of a reference's run of numbers ("45/13/12/2026" is no 2026-12-13).
    assert parse_date("Ref 45/13/12/2026") is None
    assert parse_date("ORD#94-REG#19-21/05/2018") is None
    # A receipt's "12/22/17 | 14:40:29": the time printed apart from the date, on its row.
    layout = _scan([(0.37, 0.03, "Walmart Supercentre"), (0.30, 0.72, "12/22/17"), (0.52, 0.72, "14:40:29")])
    assert _top(layout, "invoice_date").value == "2017-12-22"


def test_a_header_row_printed_across_the_page_reads_its_value_at_the_right_margin():
    # "N°Facture ........ INV-81250" and "Date ........ 11/4/2025": the label at the left margin, the value alone at
    # the right one, further than a value is looked for beside its label.
    layout = _scan(
        [(0.04, 0.30, "N°Facture"), (0.77, 0.30, "INV-81250"), (0.04, 0.35, "Date"), (0.79, 0.35, "11/4/2025")]
    )
    number = _top(layout, "invoice_number")
    assert number.value == "INV-81250" and number.method == "label-far-right"
    # Not a date: alone across the page it may as well be the due date.
    assert _top(layout, "invoice_date") is None
    # Not when the row holds more than the value, nor a value near the label (looked at beside it already).
    busy = _scan([(0.04, 0.30, "N°Facture"), (0.55, 0.30, "Ship Via"), (0.79, 0.30, "INV-81250")])
    assert _top(busy, "invoice_number") is None


def test_a_date_alone_beside_the_title_is_the_invoice_date_but_a_labelled_one_comes_first():
    layout = _scan([(0.12, 0.34, "Beitragsrechnung"), (0.71, 0.34, "24. Januar 2014")])
    got = _top(layout, "invoice_date")
    assert got.value == "2014-01-24" and got.method == "title-dated"
    labelled = _scan([(0.1, 0.1, "INVOICE"), (0.7, 0.1, "March 3, 2026"), (0.1, 0.2, "Invoice Date: 2026-03-04")])
    assert _top(labelled, "invoice_date").value == "2026-03-04"


def test_a_spanish_numero_label_reads_the_number_but_not_a_phone_number():
    assert _top(_scan([(0.66, 0.13, "NUMERO: ABC12345")]), "invoice_number").value == "ABC12345"
    assert _top(_scan([(0.1, 0.1, "Numéro : 514 555 1234")]), "invoice_number") is None
    assert _top(_scan([(0.1, 0.1, "Numéro: (514) 555-1234")]), "invoice_number") is None


def test_a_fax_or_printer_stamp_is_not_the_invoice_date():
    # A faxed invoice: "SEP-13-2025 11:26 FROM:..." along the top edge is when it was faxed; its date is labelled
    # "Date: le 9 septembre 2025" (OCR glued "le9").
    layout = _scan([(0.04, 0.0, "SEP-13-2025 11:26 FROM:LOCATION PELLETIER INC 2392789463"), (0.55, 0.27, "Date:"),
                    (0.76, 0.27, "le9 septembre .2025")])  # fmt: skip
    assert _top(layout, "invoice_date").value == "2025-09-09"
    printed = _scan([(0.02, 0.01, "2026/05/07 16:51"), (0.3, 0.3, "Northline Energy")])
    assert _top(printed, "invoice_date") is None


def test_a_date_read_without_a_label_is_checked_however_many_readers_see_it():
    from ap_coder.capture.confidence import fuse

    layout = _scan([(0.18, 0.40, "6/22/2019 13:59"), (0.27, 0.74, "Sub-Total"), (0.55, 0.74, "$1098.99")])
    by_source = {"rules": read_fields(layout), "ocr2": read_fields(layout)}
    got = fuse(by_source, [], layout_source="ocr", fields=("invoice_date",))[0]["invoice_date"]
    assert got.value == "2019-06-22" and got.status == "check"


# Ordinary Canadian invoices (an independent review of this work): each was read wrong, most of them *likely*.
_MAPLE = [(40, 40, "Maple Fasteners Ltd", 14), (40, 54, "Toronto ON M5V 2T6")]
_HST = [(380, 600, "Subtotal"), (500, 600, "$1,000.00"), (380, 615, "HST 13%"), (500, 615, "$130.00"),
        (380, 630, "Total"), (500, 630, "$1,130.00")]  # fmt: skip


def _maple(tmp_path, items):
    return _read(_pdf(tmp_path, [*_MAPLE, *items, *_HST])).fields


def test_a_receipt_date_is_not_the_invoice_date_when_the_invoice_prints_its_date(tmp_path):
    # On a Canadian invoice "Receipt Date" is the day the goods came in: it gave 2026-10-05, likely.
    f = _maple(tmp_path, [(400, 60, "Invoice # 20417"), (400, 72, "Date: 2026-10-01"),
                          (400, 84, "Receipt Date: 2026-10-05")])  # fmt: skip
    assert f["invoice_date"].value == "2026-10-01"


def test_a_receipt_number_is_not_the_invoice_number_beside_the_invoices_own(tmp_path):
    # "INVOICE / No. 20417" and lower, a payment's "Receipt No: 556677": it gave 556677, likely.
    f = _maple(tmp_path, [(400, 40, "INVOICE", 16), (400, 60, "No. 20417"), (400, 72, "Date: 2026-10-01"),
                          (40, 300, "Receipt No: 556677")])  # fmt: skip
    assert f["invoice_number"].value == "20417"


def test_a_customers_numero_is_not_the_invoice_number(tmp_path):
    # "FACTURE" with "Client / Numéro : C-4471": the customer's number was read as the invoice's, likely.
    path = _pdf(tmp_path, [(40, 40, "Les Entreprises Gagnon", 14), (40, 54, "Montréal QC H3B 4W8"),
                           (300, 90, "FACTURE", 14), (40, 150, "Client"), (40, 162, "Numéro : C-4471"),
                           (300, 110, "Date : 2026-10-01"), *_HST])  # fmt: skip
    f = _read(path).fields
    assert f["invoice_number"].value != "C-4471"


def test_a_weak_label_is_never_likely_on_a_real_labels_record(tmp_path):
    f = _maple(tmp_path, [(300, 90, "FACTURE", 14), (300, 110, "Numéro : AB-20417"), (300, 122, "Date : 2026-10-01")])
    assert f["invoice_number"].value == "AB-20417" and f["invoice_number"].status == "check"


def test_a_bare_title_does_not_read_a_value_across_the_page(tmp_path):
    # "INVOICE" at the left margin, a GST number or a customer number alone at the right: they were taken over
    # "No. 20417".
    for far in ("R123456789", "C-10045"):
        f = _maple(tmp_path, [(30, 90, "INVOICE", 16), (450, 90, far), (30, 112, "No. 20417"),
                              (30, 124, "Date: 2026-10-01")])  # fmt: skip
        assert f["invoice_number"].value == "20417", far


def test_an_unlabelled_date_never_outranks_a_labelled_one(tmp_path):
    # A service call's "Time in: 2026-03-02 08:15" and a "Payment received 2026-04-15 14:22" stamp came before the
    # labelled "Date: 03/04/2026"; a credit note's body "Invoice # 20417 dated 2026-08-15" before its "Date:".
    for line in ("Time in: 2026-03-02 08:15", "Payment received 2026-04-15 14:22 VISA"):
        f = _maple(tmp_path, [(400, 60, "Invoice # 20417"), (400, 72, "Date: 03/04/2026"), (40, 200, line)])
        assert f["invoice_date"].value == "2026-04-03", line
    f = _maple(tmp_path, [(300, 70, "CREDIT NOTE", 14), (300, 90, "Credit Note # CN-88"),
                          (300, 102, "Date: 2026-10-01"), (40, 200, "Invoice # 20417 dated 2026-08-15")])  # fmt: skip
    assert f["invoice_date"].value == "2026-10-01"
    # With no labelled date, a stamp of what else happened ("Completed ...") is no invoice date either.
    f = _maple(tmp_path, [(400, 60, "Invoice # 20417"), (40, 200, "Completed 2026-03-02 16:15")])
    assert f["invoice_date"].value is None


def test_a_label_starting_with_invoice_is_not_the_title(tmp_path):
    # "Invoice Due Date | Nov 1, 2026" read as a date beside the title: the invoice date.
    f = _maple(tmp_path, [(300, 90, "Invoice Due Date"), (480, 90, "Nov 1, 2026"), (300, 102, "Invoice # 20417")])
    assert f["invoice_date"].value != "2026-11-01"
    layout = _scan([(0.1, 0.1, "Invoice Period Ending"), (0.7, 0.1, "Sep 30, 2026")])
    assert _top(layout, "invoice_date") is None


def test_a_canadian_page_with_a_us_address_keeps_its_date_order(tmp_path):
    # A Canadian supplier whose address is in the footer, shipping to Buffalo, NY: "Date: 03/04/2026" was turned month
    # first. A postal code or a Canadian tax anywhere on the page is something Canadian.
    f = _read(_pdf(tmp_path, [(40, 40, "Maple Fasteners Ltd", 14), (400, 60, "Invoice # 20417"),
                              (400, 72, "Date: 03/04/2026"), (40, 120, "Ship To"), (40, 132, "Acme Corp"),
                              (40, 144, "Buffalo, NY 14201"), *_HST,
                              (40, 760, "55 King St W, Toronto ON M5V 2T6")])).fields  # fmt: skip
    assert f["invoice_date"].value == "2026-04-03"
    # "CA 90210" alone may be Canada's abbreviation: no US address.
    layout = _scan([(0.1, 0.1, "Date: 03/04/2026"), (0.1, 0.2, "Ship to: Vancouver CA 90210")])
    assert _top(layout, "invoice_date").value == "2026-04-03"


def test_a_name_like_a_month_is_not_a_month():
    assert parse_date("Marco 12, 2026") is None
    assert parse_date("12 de março de 2020") == "2020-03-12"


def test_a_weak_label_stays_checked_however_many_readers_agree():
    # Two OCR reads of a scan agreeing on "Receipt No: 556677" made it likely (0.97): a weak label is checked.
    from ap_coder.capture.confidence import fuse

    for rows, field, value in (
        ([(0.1, 0.05, "Contoso Café"), (0.1, 0.2, "Receipt No: 556677"), (0.1, 0.25, "Date: 2026-10-01")],
         "invoice_number", "556677"),
        ([(0.1, 0.05, "Gagnon inc."), (0.5, 0.2, "Numéro : 4471"), (0.1, 0.25, "Date : 2026-10-01")],
         "invoice_number", "4471"),
        ([(0.1, 0.05, "Contoso"), (0.1, 0.2, "Receipt Date: 2026-10-05"), (0.1, 0.25, "Invoice # 20417")],
         "invoice_date", "2026-10-05"),
    ):  # fmt: skip
        layout = _scan(rows)
        by_source = {"rules": read_fields(layout), "ocr2": read_fields(layout)}
        got = fuse(by_source, [], layout_source="ocr", fields=(field,))[0][field]
        assert got.value == value and got.status == "check", (value, got.status, got.confidence)


def test_a_work_log_or_report_stamp_is_not_the_invoice_date():
    # "2026-03-01 09:12 Labour - J. Smith" (a work order's time line) and a report's footer "Generated 2026-10-20
    # 14:33 by SAP" are no invoice date.
    for rows in (
        [(0.1, 0.2, "Invoice # 20417"), (0.1, 0.4, "2026-03-01 09:12 Labour - J. Smith")],
        [(0.1, 0.2, "Invoice # 20417"), (0.1, 0.97, "Generated 2026-10-20 14:33 by SAP")],
        [(0.1, 0.2, "Invoice # 20417"), (0.1, 0.975, "2026-10-20 14:33")],
        [(0.1, 0.2, "Invoice # 20417"), (0.1, 0.5, "Imprimé le 2026-10-20 14:33")],
    ):
        assert _top(_scan(rows), "invoice_date") is None, rows


def test_an_iso_date_with_its_time_is_a_date():
    """B-1540: an export's "2026-10-20T00:00:00" (ISO 8601, the T before the time) was no date at all: the T ran the
    day into the hour, so the date ended nowhere."""
    assert parse_date("2026-10-20T00:00:00") == "2026-10-20"
    assert parse_date("Invoice Date: 2026-10-20T14:05:09Z") == "2026-10-20"


def test_a_french_printed_received_or_service_date_is_not_the_invoice_date_beside_a_bare_date(tmp_path):
    """B-2536: beside a bare "Date 2026-10-05", "Date d'impression" (or reçue, de service, de paiement, de début...)
    was the longer label, so its date became the invoice date, as "Date printed" never did."""
    for decoy in ("Date d'impression", "Date d’impression", "Date de réception", "Date reçue", "Date de service",
                  "Date de paiement", "Date de début", "Date de fin", "Date d'effet", "Date required",
                  "Date of last payment"):  # fmt: skip
        for first in (True, False):
            rows = [("Date", "2026-10-05"), (decoy, "2026-10-15")]
            rows = rows if first else rows[::-1]
            items = [(40, 50, "Les Entreprises Tremblay Ltée"), (40, 80, "Facture no"), (150, 80, "F-7788"),
                     (40, 110, rows[0][0]), (150, 110, rows[0][1]), (40, 126, rows[1][0]), (150, 126, rows[1][1]),
                     (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
            got = _read(_pdf(tmp_path, items, name="decoy.pdf")).fields["invoice_date"].value
            assert got == "2026-10-05", (decoy, first, got)


def test_a_number_under_a_bare_numero_is_the_invoices_not_a_reference_in_a_note(tmp_path):
    """B-4154: "Numéro" alone over the invoice's number, a header's cell, was no label (only "Numéro :"): a note's
    "Réf. 48812-07" at the foot of the page was the invoice number, likely."""
    items = [(40, 50, "Les Entreprises Boréal Rive inc."), (40, 120, "Numéro"), (200, 120, "Date de facture"),
             (360, 120, "No de projet"), (40, 134, "69084"), (200, 134, "2026-08-15"), (360, 134, "6867"),
             (40, 300, "Réf. 48812-07"), (350, 300, "Total"), (480, 300, "50,00 $")]  # fmt: skip
    assert _read(_pdf(tmp_path, items)).fields["invoice_number"].value == "69084"


def _short_dated(tmp_path, dated: str, due: str, received: dt.date, *more):
    items = [(40, 50, "Les Entreprises Boréal Rive inc."), (40, 64, "88, boul. Industriel"),
             (40, 78, "Laval (Québec) H7L 4R9"), (330, 80, "Facture no :"), (430, 80, "57196"),
             (330, 96, "Date :"), (430, 96, dated), (330, 112, "Échéance :"), (430, 112, due),
             (350, 300, "Total"), (480, 300, "50,00 $"), *more]  # fmt: skip
    return analyze(_pdf(tmp_path, items), ocr=False, today=received, tables=False).fields


def test_a_two_digit_year_printed_first_is_settled_by_the_day_the_invoice_came_in(tmp_path):
    """B-4150: "26-09-25" and "26-10-25", as many Quebec suppliers print 25 September and 25 October 2026, were read day
    first: an invoice that came in on 28 September 2026 was dated 26 September 2025, due 26 October 2025, verified."""
    got = _short_dated(tmp_path, "26-09-25", "26-10-25", dt.date(2026, 9, 28))
    assert (got["invoice_date"].value, got["due_date"].value) == ("2026-09-25", "2026-10-25")
    assert got["invoice_date"].status != VERIFIED
    assert any("year first or last" in r for r in got["invoice_date"].reasons)
    # Day first stays day first: the day it came in fits it.
    got = _short_dated(tmp_path, "26-09-25", "26-10-25", dt.date(2025, 9, 29))
    assert (got["invoice_date"].value, got["due_date"].value) == ("2025-09-26", "2025-10-26")
    got = _short_dated(tmp_path, "25/03/26", "24/04/26", dt.date(2026, 3, 30))
    assert (got["invoice_date"].value, got["due_date"].value) == ("2026-03-25", "2026-04-24")


def test_an_old_invoice_brought_in_late_is_never_likely_dated_this_year(tmp_path):
    """B-4170: an invoice of 26 September 2025 ("26-09-25", day first) dropped in a year later was dated 25 September
    2026, likely: both are dates an invoice may have, and the day it came in is no proof. A person checks it."""
    for dated, received in (("26-09-25", dt.date(2026, 10, 2)), ("26-09-25", dt.date(2027, 1, 9)),
                            ("26-09-24", dt.date(2026, 10, 2)), ("26.12.25", dt.date(2026, 12, 30))):  # fmt: skip
        got = _short_dated(tmp_path, dated, "", received)["invoice_date"]
        assert got.status == CHECK, (dated, received, got)
    # A period's "01-09-25" has its year last: the value stays too.
    got = _short_dated(tmp_path, "26-09-25", "", dt.date(2026, 10, 2), (40, 200, "Du 01-09-25 au 30-09-25"))
    assert (got["invoice_date"].value, got["invoice_date"].status) == ("2025-09-26", CHECK)
    # Where the other way is no invoice's date (2007, 2028), the day it came in settles it.
    for dated, day, received in (("26-09-07", "2026-09-07", dt.date(2026, 9, 10)),
                                 ("26/09/28", "2026-09-28", dt.date(2026, 10, 1)),
                                 ("26-12-29", "2026-12-29", dt.date(2027, 1, 5))):  # fmt: skip
        got = _short_dated(tmp_path, dated, "", received)["invoice_date"]
        assert (got.value, got.status) == (day, "likely"), (dated, got)


def test_a_two_digit_year_first_or_last_beside_a_date_with_its_year_last_is_checked(tmp_path):
    """B-4150: with another date on the page that has its year last, "26-09-25" is not settled: a person checks it."""
    got = _short_dated(tmp_path, "26-09-25", "26-10-25", dt.date(2026, 9, 28), (40, 700, "Imprimé 27/09/2026"))
    assert got["invoice_date"].status == CHECK


def test_an_invoice_number_with_a_date_in_it_is_the_invoice_number_not_the_next_rows(tmp_path):
    """B-2622: "Invoice No: INV-2026-10-30" (a number made of the date, a prefix or a suffix to it) was taken for a date
    and passed over: the customer's number on the next row, "C-10022", was proposed as the invoice number, likely. A
    date alone after the label is still no number."""
    for number in ("INV-2026-10-30", "RE-2026-11-03", "SO-03/11/26", "2026-10-30-01"):
        items = [(40, 50, "Northwind Supply Ltd."), (330, 80, "Invoice No:"), (430, 80, number),
                 (330, 96, "Customer No:"), (430, 96, "C-10022"), (330, 112, "Invoice Date:"), (430, 112, "2026-10-30"),
                 (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
        got = _read(_pdf(tmp_path, items, name="dated.pdf")).fields["invoice_number"].value
        assert got == number, (number, got)
    alone = _top(_scan([(0.1, 0.2, "Invoice No:"), (0.3, 0.2, "2026-10-30")]), "invoice_number")
    assert alone is None or alone.value != "2026-10-30"


def test_the_day_a_supplier_says_it_invoiced_is_the_date_not_the_day_of_the_order_or_the_work(tmp_path):
    """B-3924: labels the reader did not know ("Invoiced On", "Doc. Date", "Facturé le") gave no date, and "Date Out" or
    "Date travaux" was read as a bare "Date": the day a machine left the yard was the invoice date, likely."""
    for label, other in (("Invoiced On", "Date Out"), ("Doc. Date", "Date Entered"), ("Invoiced", "Date In"),
                         ("Facturé le", "Date travaux"), ("Émise le", "Date du bon"),
                         ("Date", "Date commande")):  # fmt: skip
        for rows in ([(label, "2026-10-05"), (other, "2026-09-21")], [(other, "2026-09-21"), (label, "2026-10-05")]):
            beside = [(x, 110 + 16 * i, row[j]) for i, row in enumerate(rows) for j, x in enumerate((350, 460))]
            grid = [(x, 110 + 14 * j, row[j]) for x, row in zip((60, 260), rows, strict=True) for j in (0, 1)]
            for items in (beside, grid):
                got = _maple(tmp_path, [(400, 60, "Invoice # 20417"), *items])["invoice_date"]
                assert got.value == "2026-10-05", (label, other, items, got)
    alone = _maple(tmp_path, [(400, 60, "Invoice # 20417"), (350, 110, "Date Out"), (460, 110, "2026-09-21")])
    assert alone["invoice_date"].value is None  # no invoice date is printed: a person types it


@pytest.mark.parametrize("label", ["Our Invoice No.", "Notre facture", "Rental Invoice #", "Freight Invoice #"])
def test_the_invoice_a_credit_credits_is_not_the_credits_own_number(tmp_path, label):
    """B-3933: the supplier's words for its own invoice name, on a credit, the invoice it credits."""
    for own in ("Credit Memo No.", "No.", "Memo No.", "Reference"):
        rows = [(label, "48213"), (own, "77120"), ("Date", "2026-10-05")]
        items = [(x, 90 + 14 * i, row[j]) for i, row in enumerate(rows) for j, x in enumerate((350, 480))]
        got = _maple(tmp_path, [(380, 50, "CREDIT MEMO", 14), *items])["invoice_number"]
        assert got.value in ("77120", None), (own, got)
        assert own == "No." or got.value == "77120", (own, got)


def test_a_number_or_a_date_under_words_the_benchmark_never_prints_is_checked_by_a_person(tmp_path):
    """B-3933: "Doc. No." or "Invoiced On" alone made a value likely, and another company's invoice passed on
    ("Freight Invoice #") won over the supplier's own "Inv #"."""
    for label in ("Doc. No.", "Our Invoice No.", "Rental Invoice #", "Notre facture"):
        got = _maple(tmp_path, [(350, 60, label), (480, 60, "48213"), (350, 80, "Date"), (480, 80, "2026-10-05")])
        assert (got["invoice_number"].value, got["invoice_number"].status) == ("48213", "check"), label
    got = _maple(tmp_path, [(350, 60, "Freight Invoice #"), (480, 60, "77120"), (350, 80, "Inv #"),
                            (480, 80, "48213"), (350, 100, "Date"), (480, 100, "2026-10-05")])  # fmt: skip
    assert got["invoice_number"].value == "48213"
    got = _maple(tmp_path, [(400, 60, "Invoice # 20417"), (350, 80, "Invoiced On"), (480, 80, "2026-10-05")])
    assert (got["invoice_date"].value, got["invoice_date"].status) == ("2026-10-05", "check")


def test_the_end_of_the_period_invoiced_is_not_the_invoice_date(tmp_path):
    for label in ("Invoiced Through", "Invoiced Up To", "Invoiced thru", "Date Last Invoiced"):
        end = [(400, 60, "Invoice # 20417"), (350, 80, label), (480, 80, "2026-08-31")]
        assert _maple(tmp_path, end)["invoice_date"].value is None, label
        got = _maple(tmp_path, [*end, (350, 100, "Date"), (480, 100, "2026-10-05")])["invoice_date"]
        assert (got.value, got.status) == ("2026-10-05", "likely"), label


def test_a_date_of_eight_digits_after_its_label_is_read_for_a_person_to_check(tmp_path):
    f = _maple(tmp_path, [(350, 60, "Invoice No."), (460, 60, "20261003"), (350, 76, "Invoice Date"),
                          (460, 76, "20261005"), (350, 92, "Due Date: 20261104")])  # fmt: skip
    assert (f["invoice_number"].value, f["invoice_date"].value, f["due_date"].value) == (
        "20261003", "2026-10-05", "2026-11-04")  # fmt: skip
    assert f["invoice_date"].status == f["due_date"].status == "check"
    assert _maple(tmp_path, [(350, 60, "Invoice Date: 20264512")])["invoice_date"].value is None


def test_the_invoice_number_under_the_suppliers_own_words_is_read_not_another_reference(tmp_path):
    """B-3925: the labels "Doc. No.", "Our Invoice No." and "Notre facture" were passed over, and a "Ref #" elsewhere on
    the page was the invoice number, likely; so was the customer's own reference ("Réf. client")."""
    for label, number, other in (("Doc. No.", "00012524", "Ref #"), ("Our Invoice No.", "9782384561", "Ref #"),
                                 ("Notre facture", "4700872", "Réf. client"),
                                 ("No. document", "A855456", "Réf. client"),
                                 ("RENTAL INVOICE #", "75122-04", "Ref #"), ("CM No.", "26729-09", "Ref #"),
                                 ("Invoice No.", "428-43012-46", "Ref #")):  # fmt: skip
        f = _maple(tmp_path, [(350, 60, label), (480, 60, number), (350, 80, "Date"), (480, 80, "2026-10-05"),
                              (350, 100, other), (480, 100, "WO-59749")])  # fmt: skip
        assert f["invoice_number"].value == number, (label, f["invoice_number"])
    for title in ("RENTAL INVOICE 75122-04", "Facture de service # 75122-04", "FACTURE DE LOCATION 75122-04"):
        f = _maple(tmp_path, [(350, 60, title), (350, 80, "Date: 2026-10-05")])
        assert f["invoice_number"].value == "75122-04", title
    # A phone number under the title is still none.
    f = _maple(tmp_path, [(350, 60, "INVOICE"), (350, 74, "416-555-0142"), (350, 90, "Date: 2026-10-05")])
    assert f["invoice_number"].value is None


@pytest.mark.parametrize("title", ["INVOICE", "FACTURE"])
def test_ten_digits_in_groups_under_a_bare_title_are_for_a_person_to_check(tmp_path, title):
    """B-3994: "905-5550-142" under "INVOICE", which may be a phone number, was the number, likely. Under a label
    that says number it is one."""
    for at in ((350, 74), (450, 60)):
        f = _maple(tmp_path, [(350, 60, title), (*at, "905-5550-142"), (350, 90, "Date: 2026-10-05")])
        assert (f["invoice_number"].value, f["invoice_number"].status) == ("905-5550-142", "check"), at
    f = _maple(tmp_path, [(350, 60, title), (350, 74, "No: 905-5550-142"), (350, 90, "Date: 2026-10-05")])
    assert (f["invoice_number"].value, f["invoice_number"].status) == ("905-5550-142", "likely")


def test_a_wide_date_of_the_next_column_is_not_the_date_of_the_label_it_reaches_under(tmp_path):
    # Centred cells: "Sun September 20, 2026" (the due date) reaches under "Invoiced On", and was its date, likely.
    f = _maple(tmp_path, [(400, 60, "Invoice # 20417"), (200, 110, "Due Date"), (290, 110, "Invoiced On"),
                          (165, 124, "Sun September 20, 2026"), (285, 125, "Fri August 21, 2026")])  # fmt: skip
    assert (f["invoice_date"].value, f["due_date"].value) == ("2026-08-21", "2026-09-20")


def test_a_street_number_or_a_highway_under_an_invoice_label_is_no_number(tmp_path):
    for address in ("3305 - 54 Avenue SE", "Hwy 7 Overpass"):
        f = _maple(tmp_path, [(350, 60, "Invoice No."), (350, 74, address), (350, 120, "Date: 2026-10-05")])
        assert f["invoice_number"].value is None, (address, f["invoice_number"])


def test_the_value_of_a_label_on_the_row_below_is_not_the_invoice_number_of_the_title_above(tmp_path):
    """B-2623: an invoice whose number was not read (none printed after "Invoice No:", or OCR lost it) showed the
    customer's number as its invoice number, likely: "C-10022", printed after "Customer No:", sits under the title
    "INVOICE", and was read as the title's value below it."""
    items = [(40, 50, "Northwind Supply Ltd."), (400, 50, "INVOICE"), (330, 66, "Invoice No:"),
             (330, 82, "Customer No:"), (430, 82, "C-10022"), (330, 98, "Invoice Date:"), (430, 98, "2026-10-30"),
             (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
    got = _read(_pdf(tmp_path, items, name="no_number.pdf")).fields["invoice_number"].value
    assert got != "C-10022"


@pytest.mark.parametrize(
    ("block", "beside"),
    [
        (["Northern Birch Supply", "25 Kerrow Mill", "Sudbury ON P3E 4S2"], False),
        (["1200 Bay", "Toronto ON M5R 2A5"], False),
        (["Northern Birch Supply", "P3E 4S2 Sudbury"], False),
        (["1200, Kerrow Mill", "Sudbury ON P3E 4S2"], True),
    ],
)
def test_the_suppliers_address_by_the_title_is_not_the_invoice_number(tmp_path, block, beside):
    """B-3906: the supplier's block printed under (or beside) the title "INVOICE", with no invoice number on the page
    or its label not read: the street number or the start of the postal code was the invoice's number, likely."""
    at = (150, 50) if beside else (50, 66)
    items = [(50, 50, "INVOICE"), *((at[0], at[1] + 14 * i, text) for i, text in enumerate(block)),
             (50, 150, "Bill to:"), (50, 166, "Kestrel Ridge Builders Inc."),
             (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
    got = _read(_pdf(tmp_path, items, name="address.pdf")).fields["invoice_number"].value
    assert got is None, got


@pytest.mark.parametrize(
    "under",
    ["40921", "40921 Date: 2026-10-04", "40921 Page 1 of 1", "40921 October 4, 2026", "NB-40921 Kerrow Mill",
     "40921 Rev 2", "40921 Final", "40921 Customer copy", "40921 Wed Oct 4 2026", "40921 Due on receipt",
     "40921 Project Kerrow"],
)  # fmt: skip
def test_the_number_under_a_bare_title_is_still_read(tmp_path, under):
    """B-3906: what is refused is a street number, not the number printed under the title "INVOICE"."""
    items = [(50, 50, "INVOICE"), (50, 66, under), (50, 110, "Northern Birch Supply"),
             (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
    got = _read(_pdf(tmp_path, items, name="under.pdf")).fields["invoice_number"].value
    assert got == under.split()[0]


def test_two_blocks_run_together_on_each_line_are_read_apart(tmp_path):
    """B-3907: the supplier's block and the invoice's details set side by side with one space between them ("Northern
    Birch Supply Invoice No: NB-40921" over "25 Kerrow Mill Date: 4 November 2026"): the supplier, the number and both
    dates were not read."""
    block = [
        "Northern Birch Supply Invoice No: NB-40921",
        "25 Kerrow Mill Date: 4 October 2026",
        "P3E 4S2 Sudbury Due: 3 November 2026",
        "Canada",
    ]
    items = [(50, 50, "INVOICE"), *((50, 80 + 14 * i, text) for i, text in enumerate(block)),
             (50, 150, "Bill to:"), (50, 166, "Kestrel Ridge Builders Inc."),
             (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
    f = _read(_pdf(tmp_path, items, name="together.pdf")).fields
    got = [f[k].value for k in ("vendor_name", "invoice_number", "invoice_date", "due_date")]
    assert got == ["Northern Birch Supply", "NB-40921", "2026-10-04", "2026-11-03"]


@pytest.mark.parametrize(
    "block",
    [
        ["Credit for Original Invoice No: NB-40921", "Our Purchase Order Date: 4 October 2026"],
        ["Payment against Invoice No: NB-40921", "Goods sent, Ship Date: 4 October 2026"],
        ["Your account with Invoice No: NB-40921", "The quoted Delivery Date: 4 October 2026"],
        ["Replaces cancelled Invoice No: NB-40921", "Contract Completion Date: 4 October 2026"],
        ["Kerrow Mill, second Invoice No: NB-40921", "Bridge deck pour Date: 4 October 2026"],
    ],
)
def test_words_that_belong_to_the_label_are_not_a_block_beside_it(tmp_path, block):
    """B-3907: "Original Invoice No", "Purchase Order Date" and "Ship Date" are labels of their own: the line stays
    whole, and neither another invoice's number nor another date is read as this one's."""
    items = [(50, 50, "Northern Birch Supply"), *((50, 80 + 14 * i, text) for i, text in enumerate(block)),
             (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
    f = _read(_pdf(tmp_path, items, name="labels.pdf")).fields
    assert f["invoice_date"].value != "2026-10-04"
    assert f["invoice_number"].value is None


@pytest.mark.parametrize(
    "words",
    ["Contract Completion", "Equipment Rental Return", "Substantial Completion", "Holdback Release", "Lien Expiry"],
)
def test_another_date_under_a_block_run_together_is_not_the_invoices(tmp_path, words):
    """B-3928: under a supplier's block that is read apart from the invoice's details, "Contract Completion Date: 1
    September 2026" stays whole: cut before "Date:", it was the invoice's date, likely."""
    block = ["Northern Birch Supply Invoice No: NB-40921", "25 Kerrow Mill Due: 3 November 2026",
             f"{words} Date: 1 September 2026"]  # fmt: skip
    items = [(50, 50, "INVOICE"), *((50, 80 + 14 * i, text) for i, text in enumerate(block)),
             (50, 150, "Bill to:"), (50, 166, "Kestrel Ridge Builders Inc."),
             (350, 300, "Total"), (480, 300, "50.00")]  # fmt: skip
    f = _read(_pdf(tmp_path, items, name="other-date.pdf")).fields
    assert (f["invoice_number"].value, f["due_date"].value) == ("NB-40921", "2026-11-03")
    assert f["invoice_date"].value is None


def test_a_date_labelled_after_the_invoice_number_on_its_line_is_read(tmp_path):
    """B-2624: "Invoice # 55012 Date: 2026-10-04" (one line, one space apart: a text invoice, a PDF printed so, the page
    reader's line) gave the number but no invoice date: the review screen said none was found and put in the day it
    was read. A date's label after the invoice's number on its line is read; another number's ("PO 4471 Date ...") is
    not the invoice's date."""
    for line, date in (("Invoice # 55012 Date: 2026-10-04", "2026-10-04"),
                       ("Invoice No. 55012 Invoice Date: 2026-10-04", "2026-10-04"),
                       ("Facture no F-20931 Date : 3 octobre 2026", "2026-10-03")):  # fmt: skip
        items = [(40, 50, "Northwind Supply Ltd."), (40, 110, line), (350, 300, "Total"), (480, 300, "50.00")]
        got = _read(_pdf(tmp_path, items, name="one_line.pdf")).fields["invoice_date"].value
        assert got == date, (line, got)
    items = [(40, 50, "Northwind Supply Ltd."), (40, 110, "PO 4471 Date: 2026-09-15"), (350, 300, "Total"),
             (480, 300, "50.00")]  # fmt: skip
    assert _read(_pdf(tmp_path, items, name="po_line.pdf")).fields["invoice_date"].value != "2026-09-15"


def test_the_invoice_number_and_date_after_an_account_label_on_one_line_are_read(tmp_path):
    """A header line set one space apart that starts with another field's label ("Account: 6618002945 Invoice: 30417
    Date: 2026-08-14"): the labels after the account's number were not looked for, so neither the invoice number nor
    the date was read, and the chat model's reading filled them (B-3733)."""
    rows = [(60, 50, "Hollow Pine Telecom Inc.", 14), (60, 90, "Account: 6618002945 Invoice: 30417 Date: 2026-08-14"),
            (380, 600, "Subtotal"), (500, 600, "80.00"), (380, 615, "GST 5%"), (500, 615, "4.00"),
            (380, 630, "Total"), (500, 630, "84.00")]  # fmt: skip
    f = _read(_pdf(tmp_path, rows)).fields
    assert f["invoice_number"].value == "30417", f["invoice_number"]
    assert f["invoice_date"].value == "2026-08-14", f["invoice_date"]
    layout = _scan([(0.07, 0.1, "Hollow Pine Telecom Inc."), (0.07, 0.2, "Customer # 6618002945 Bill Date 2026-08-14")])
    assert _top(layout, "invoice_date").value == "2026-08-14"
    assert _top(layout, "invoice_number") is None


def test_a_header_row_of_an_account_number_and_a_bill_date_with_the_values_below_gives_the_date(tmp_path):
    """A header row "ACCOUNT NUMBER  BILL DATE" as one line, the values below: no label started the line, so no
    date was read. A label may start where such a label ends when no value follows it on the line; the account number
    is still no invoice number (B-3733)."""
    layout = _scan([(0.07, 0.1, "Hollow Pine Telecom Inc."), (0.55, 0.2, "ACCOUNT NUMBER BILL DATE"),
                     (0.55, 0.225, "6618002945"), (0.66, 0.225, "2026-08-14")])  # fmt: skip
    assert _top(layout, "invoice_date").value == "2026-08-14"
    assert _top(layout, "invoice_number") is None
    # A label that is some field's own is not split there: "Total before tax" is the subtotal, no total tax.
    totals = _scan([(0.07, 0.1, "Hollow Pine Telecom Inc."), (0.55, 0.5, "Total before tax"), (0.8, 0.5, "80.00")])
    assert _top(totals, "tax_total") is None and _top(totals, "subtotal").value == 80.0


def test_a_date_or_number_after_an_amount_on_an_account_summary_row_is_not_the_invoices(tmp_path):
    """An account summary's row, one space apart ("Previous Balance 84.00 Due Date 2026-07-23", "GST 7.50 Due Date
    ..."): the labels after an amount's label or value were looked for too, so the earlier bill's date or number
    replaced the invoice's own, or filled a box left empty. Only after an identifier's label (an account, a customer,
    an order); a remittance stub's due date after its account number is still read (B-3740)."""

    def fields(*header):
        rows = [(60, 50, "Ridgeback Power Co.", 14), *[(60, 90 + 15 * i, t) for i, t in enumerate(header)],
                (380, 600, "Subtotal"), (500, 600, "150.00"), (380, 615, "HST 13%"), (500, 615, "19.50"),
                (380, 630, "Total"), (500, 630, "169.50")]  # fmt: skip
        return _read(_pdf(tmp_path, rows)).fields

    f = fields("Date: 2026-08-03", "Previous Balance 84.00 Invoice Date 2026-07-02")
    assert f["invoice_date"].value == "2026-08-03", f["invoice_date"]
    f = fields("Invoice # 71204", "Amount due by 2026-09-04", "Previous Balance 84.00 Due Date 2026-07-23")
    assert f["due_date"].value == "2026-09-04", f["due_date"]
    for row in ("GST 7.50 Due Date", "Balance Forward 0.00 Due", "Invoice Amount 84.00 Due"):
        f = fields("Invoice # 71206", "Date: 2026-08-03", row + " 2026-07-23")
        assert f["due_date"].value is None, (row, f["due_date"])
    for row in ("Previous Balance 84.00 Invoice 63310", "Payment Received 84.00 Invoice 63317"):
        assert fields("Date: 2026-08-03", row)["invoice_number"].value is None, row
    f = fields("Invoice # 71211", "Date: 2026-08-03", "Account Number 4410023 Amount Due 169.50 Due Date 2026-08-24")
    assert f["due_date"].value == "2026-08-24", f["due_date"]


def test_an_invoice_number_or_due_date_after_a_phone_number_a_box_or_another_date_is_not_read(tmp_path):
    """A row one space apart that starts with a label no value is read under but names no account, customer or order
    ("Phone ... Fax ... Invoice 6643", "Ship Date ... Invoice 6641", "PO Box ... Invoice 6670", "Order Date ... Due
    Date ..."): the invoice's number or due date after it was read, though it may be anything's. Only after an
    account's, a customer's or an order's label, as "Customer ID 3381 Invoice 6673" still is (B-3752)."""

    def fields(row):
        rows = [(60, 50, "Quillmark Gas Ltd.", 14), (60, 90, "Date: 2026-08-03"), (60, 120, row),
                (380, 600, "Subtotal"), (500, 600, "240.00"), (380, 615, "GST 5%"), (500, 615, "12.00"),
                (380, 630, "Total"), (500, 630, "252.00")]  # fmt: skip
        return _read(_pdf(tmp_path, rows)).fields

    for row in ("Ship Date 2026-07-01 Invoice 6641", "Phone 555 0144 Fax 555 0145 Invoice 6643",
                "Tel 555 0144 Invoice 6660", "PO Box 1234 Invoice 6670", "PO Date 2026-07-01 Invoice 6677",
                "Order Date 2026-07-01 Invoice 6651", "Quote 5512 Invoice 6672"):  # fmt: skip
        assert fields(row)["invoice_number"].value is None, row
    for row in ("Fax 555 0145 Due Date 2026-06-10", "Order Date 2026-07-01 Due Date 2026-06-11"):
        assert fields(row)["due_date"].value is None, row
    for row, number in (("Customer ID 3381 Invoice 6673", "6673"), ("Sales Order 5512 Invoice 6671", "6671"),
                        ("P.O. 4471 Invoice 6674", "6674"), ("No de compte 3381 Facture 6676", "6676")):  # fmt: skip
        assert fields(row)["invoice_number"].value == number, row
    assert fields("PO 4471 Due Date 2026-08-31")["due_date"].value == "2026-08-31"


def test_a_date_or_number_after_an_earlier_bill_on_a_row_an_account_label_starts_is_not_the_invoices(tmp_path):
    """A row one space apart that starts with an account's or a customer's label, then an earlier bill's, a payment's
    or a balance carried over ("Account No 7720 Previous Balance 63.00 Due Date ..."): the labels after every number of
    the row were looked for, so the earlier bill's date replaced the invoice's own or filled an empty due date, and
    its number filled an empty invoice number. The search stops at such a label; a remittance stub's "Account Number
    ... Amount Due ... Due Date ..." and what stands before the label are still read (B-3762)."""

    def fields(*header):
        rows = [(60, 50, "Larchmere Water Co.", 14), *[(60, 90 + 15 * i, t) for i, t in enumerate(header)],
                (380, 600, "Subtotal"), (500, 600, "210.00"), (380, 615, "GST 5%"), (500, 615, "10.50"),
                (380, 630, "Total"), (500, 630, "220.50")]  # fmt: skip
        return _read(_pdf(tmp_path, rows)).fields

    for row in ("Account No 7720 Previous Balance 63.00 Due Date 2026-06-19",
                "Account # 7720 Balance Forward 0.00 Due Date 2026-06-19",
                "Client No 7720 Past Due 0.00 Due Date 2026-06-19"):  # fmt: skip
        f = fields("Invoice # 52107", "Date: 2026-08-12", row)
        assert f["due_date"].value is None, (row, f["due_date"])
    for row in ("Account Number 7720 Previous Bill 63.00 Bill Date 2026-07-09",
                "Customer # 7720 Payment Received 63.00 Invoice Date 2026-07-09",
                "Account No 7720 Last Statement 63.00 Bill Date 2026-07-09"):  # fmt: skip
        f = fields("Invoice # 52108", "Date: 2026-08-12", row)
        assert f["invoice_date"].value == "2026-08-12", (row, f["invoice_date"])
    for row in ("Account # 7720 Balance 63.00 Invoice 52190", "Customer # 7720 Last Payment 2026-07-28 Invoice 52191",
                "Customer Number 7720 Previous Balance 140.00 Invoice 52192",
                "Client No 7720 Prior Invoice 63.00 Invoice 52193", "Account # 7720 Arrears 0.00 Invoice 52195",
                "Account # 7720 Opening Balance 63.00 Invoice 52194",
                "No de compte 7720 Solde précédent 63.00 Facture 52196",
                "Account # 7720 Invoice Amount 63.00 Previous Balance 63.00 Invoice 52197"):  # fmt: skip
        assert fields("Date: 2026-08-12", row)["invoice_number"].value is None, row
    f = fields("Invoice # 52109", "Date: 2026-08-12", "Account Number 6630 Amount Due 220.50 Due Date 2026-09-01")
    assert f["due_date"].value == "2026-09-01", f["due_date"]
    for row, number in (("Account Number 6630 Amount Due 220.50 Invoice 52198", "52198"),
                        ("Account # 6630 Invoice 52199 Previous Balance 63.00", "52199")):  # fmt: skip
        assert fields("Date: 2026-08-12", row)["invoice_number"].value == number, row
    # OCR glues the words of a scan's row: "CustomerNumber7720PreviousBalance 140.00 Invoice52192".
    layout = _scan([(0.07, 0.1, "Larchmere Water Co."), (0.07, 0.2, "Date:2026-08-12"),
                    (0.07, 0.25, "CustomerNumber7720PreviousBalance 140.00 Invoice52192")])  # fmt: skip
    assert _top(layout, "invoice_number") is None


def test_an_order_label_followed_by_a_total_an_amount_or_a_date_opens_no_wider_search(tmp_path):
    """A row one space apart that starts with an order's label followed by a word naming a total, an amount, a balance,
    a date or a charge ("Order Total 135.00 Invoice ...", "P.O. Amount 410.00 Invoice ..."): only the order's word was
    looked at, so the invoice number or the due date after the amount was read as the invoice's. Such a label names no
    identifier; "Order No", "Order #", "Account No", "Customer #" and "Client No" still do (B-3763)."""

    def fields(*header):
        rows = [(60, 50, "Fernhollow Gravel Ltd.", 14), *[(60, 90 + 15 * i, t) for i, t in enumerate(header)],
                (380, 600, "Subtotal"), (500, 600, "300.00"), (380, 615, "GST 5%"), (500, 615, "15.00"),
                (380, 630, "Total"), (500, 630, "315.00")]  # fmt: skip
        return _read(_pdf(tmp_path, rows)).fields

    for row in ("Order Total 135.00 Invoice 47301", "Order Amount 135.00 Invoice 47302",
                "P.O. Amount 410.00 Invoice 47303", "PO Total 410.00 Invoice 47304",
                "Order Charges 12.00 Invoice 47305", "Account Balance 63.00 Invoice 47306",
                "Account Total 63.00 Invoice 47307", "Customer Total 63.00 Invoice 47308",
                "Order Date 2026-07-01 Invoice 47309", "Account Date 2026-07-01 Invoice 47310",
                "Client Payment 63.00 Invoice 47311"):  # fmt: skip
        assert fields("Date: 2026-08-12", row)["invoice_number"].value is None, row
    for row in ("Order Total 135.00 Due Date 2026-06-22", "PO Amount 410.00 Due Date 2026-06-22"):
        assert fields("Invoice # 47312", "Date: 2026-08-12", row)["due_date"].value is None, row
    for row, number in (("Order No 5520 Invoice 47313", "47313"), ("Order # 5520 Invoice 47314", "47314"),
                        ("Order Number 5520 Invoice 47315", "47315"), ("Account No 7720 Invoice 47316", "47316"),
                        ("Customer # 7720 Invoice 47317", "47317"),
                        ("Client No 7720 Invoice 47318", "47318")):  # fmt: skip
        assert fields("Date: 2026-08-12", row)["invoice_number"].value == number, row


def test_a_date_or_number_after_an_earlier_bill_on_a_row_a_po_or_date_label_starts_is_not_the_invoices(tmp_path):
    """A row one space apart that starts with the PO number's own label or a date's ("PO 4471 Previous Balance 63.00
    Due Date ...", "Date 2026-08-12 Previous Balance ..."): the search for labels after its numbers stopped at an
    earlier bill's label only on a row an account's or a customer's label starts, so the earlier bill's due date or
    number was still read here. It stops there on every row but one the invoice number's own label starts; what stands
    before the earlier bill's label, and "PO 4471 Due Date ...", are still read (B-3767)."""

    def fields(*header):
        rows = [(60, 50, "Saltmarsh Propane Ltd.", 14), *[(60, 90 + 15 * i, t) for i, t in enumerate(header)],
                (380, 600, "Subtotal"), (500, 600, "140.00"), (380, 615, "GST 5%"), (500, 615, "7.00"),
                (380, 630, "Total"), (500, 630, "147.00")]  # fmt: skip
        return _read(_pdf(tmp_path, rows)).fields

    for row in ("PO 4471 Previous Balance 63.00 Due Date 2026-06-19",
                "P.O. 4471 Balance Forward 0.00 Due Date 2026-06-19",
                "Date 2026-08-12 Previous Balance 63.00 Due Date 2026-06-19"):  # fmt: skip
        f = fields("Invoice # 52310", "Date: 2026-08-12", row)
        assert f["due_date"].value is None, (row, f["due_date"])
    for row in ("PO # 4471 Balance 63.00 Invoice 52311", "Customer PO 4471 Previous Balance 140.00 Invoice 52312",
                "Due Date 2026-09-01 Previous Balance 63.00 Invoice 52313"):  # fmt: skip
        assert fields("Date: 2026-08-12", row)["invoice_number"].value is None, row
    assert fields("Date: 2026-08-12", "PO 4471 Invoice 52314 Previous Balance 63.00")["invoice_number"].value == "52314"
    f = fields("Invoice # 52315", "Date: 2026-08-12", "PO 4471 Due Date 2026-09-01")
    assert f["due_date"].value == "2026-09-01", f["due_date"]


def _summary_fields(tmp_path, *header):
    rows = [(60, 50, "Tamarack Hydro Ltd.", 14), *[(60, 90 + 15 * i, t) for i, t in enumerate(header)],
            (380, 600, "Subtotal"), (500, 600, "220.00"), (380, 615, "GST 5%"), (500, 615, "11.00"),
            (380, 630, "Total"), (500, 630, "231.00")]  # fmt: skip
    return _read(_pdf(tmp_path, rows)).fields


# An account summary's words before an earlier bill's date or number: a payment, a credit, an adjustment, a fee, any
# words the reader's tables know as no label of this invoice ("Payment - Thank You", "Solde", "Amount Paid").
_SUMMARY_WORDS = ("Payment - Thank You 47.25", "Payment 47.25", "Payments 47.25", "Payments & Credits 47.25",
                  "Payments and Adjustments 47.25", "Adjustments 47.25", "Adjustment 47.25", "Credits 47.25",
                  "Credit 47.25", "Late Fee 5.00", "Late Payment Charge 5.00", "Amount Paid 47.25", "Paid 47.25",
                  "Interest 0.95", "Received 2026-05-29", "Total Payments 47.25", "Total Credits 47.25",
                  "Total Paid 47.25", "Amount Credited 47.25", "Credit Total 47.25", "Thornbury Cartage 47.25",
                  "LastPaymentReceived 47.25", "PreviousBalanceForward 47.25", "PREVIOUSBALANCEFORWARD 47.25",
                  "PreviousBillDate 2026-05-11", "PaymentThankYou 47.25")  # fmt: skip
_FRENCH_SUMMARY_WORDS = ("Paiement - Merci 47,25", "Paiement 47,25", "Solde 47,25", "Solde du dernier relevé 47,25",
                         "Montant dû antérieur 47,25", "Ajustements 47,25", "Crédits 47,25", "Intérêts 0,95",
                         "Montant crédité 47,25")  # fmt: skip


def test_the_search_after_an_account_label_stops_at_the_first_words_no_label_of_this_invoice_starts(tmp_path):
    """A row one space apart that an account's, a customer's, a PO's or a date's label starts, then an account
    summary's words ("Account No 5806 Payment - Thank You 47.25 Due Date ...", "No de compte 5806 Solde 47,25 Facture
    ..."): the search for labels after its numbers stopped only at the earlier bill's labels its pattern named, so
    after any other words the earlier bill's due date or number was read. It goes on only while a label of a field, an
    account's or this invoice's amount (with its amount after it) starts after the number; at any other words it stops
    (B-3772)."""
    bad = []
    for lead in ("Account No 5806", "Customer # 5806", "PO 3925", "Date 2026-09-14"):
        for words in _SUMMARY_WORDS:
            row = f"{lead} {words} Due Date 2026-06-08"
            if got := _summary_fields(tmp_path, "Invoice # 61840", "Date: 2026-09-14", row)["due_date"].value:
                bad.append((row, got))
            row = f"{lead} {words} Invoice 58213"
            if got := _summary_fields(tmp_path, "Date: 2026-09-14", row)["invoice_number"].value:
                bad.append((row, got))
    for lead in ("No de compte 5806", "No de client 5806"):
        for words in _FRENCH_SUMMARY_WORDS:
            row = f"{lead} {words} Date d'échéance 2026-06-08"
            if got := _summary_fields(tmp_path, "Facture no 61841", "Date : 2026-09-14", row)["due_date"].value:
                bad.append((row, got))
            row = f"{lead} {words} Facture 58214"
            if got := _summary_fields(tmp_path, "Date : 2026-09-14", row)["invoice_number"].value:
                bad.append((row, got))
    assert not bad, bad


def test_the_search_after_an_account_label_still_reads_through_the_labels_it_knows(tmp_path):
    """What the search after an account's label reads still: the invoice's number and due date after another field's
    label, an account's, or this invoice's own amount ("Amount Due 231.00", "Current Charges 220.00"), and what stands
    before the first words it does not know (B-3772)."""
    bad = []
    for row, field, want in (
        ("Account No 5806 Invoice 58215 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account Number 5806 Amount Due 231.00 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account No 5806 Balance Due 231.00 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Customer # 5806 Current Charges 220.00 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account No 5806 Total 231.00 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("No de compte 5806 Montant dû 231,00 Date d'échéance 2026-10-14", "due_date", "2026-10-14"),
        ("PO 3925 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Bill Date 14 September 2026 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account No 5806 Bill Date 14 September 2026 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account No 5806 Payment Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account Number 5806 Amount Due 231.00 Invoice 58216", "invoice_number", "58216"),
        ("Account No 5806 Total Due 231.00 Invoice 58217", "invoice_number", "58217"),
        ("Account No 5806 Customer # 7731 Invoice 58218", "invoice_number", "58218"),
        ("Account No 5806 Invoice 58219 Previous Balance 47.25", "invoice_number", "58219"),
        ("Account No 5806 Invoice 58220 Payment - Thank You 47.25", "invoice_number", "58220"),
        ("No de client 5806 Facture 58221 Solde 47,25", "invoice_number", "58221"),
    ):  # fmt: skip
        header = ("Invoice # 61842", "Date: 2026-09-14") if field == "due_date" else ("Date: 2026-09-14",)
        if (got := _summary_fields(tmp_path, *header, row)[field].value) != want:
            bad.append((row, got))
    assert not bad, bad
    # The row an invoice number's own label starts reads as it did (B-2624).
    f = _summary_fields(tmp_path, "Invoice # 58222 Payment 47.25 Date: 2026-09-14")
    assert f["invoice_number"].value == "58222" and f["invoice_date"].value == "2026-09-14", f


def test_the_search_after_an_account_label_stops_at_words_ocr_glued_to_the_accounts_number(tmp_path):
    """OCR glued an account summary's words to the account's number ("Account No 5806PaymentThankYou 47.25 Due Date
    ...", "Account No 5806PreviousInvoiceNo4127 Invoice58240"): no space stood before the words, so the search after
    the row's numbers never looked at them and read the earlier bill's due date or a number after them. Words glued
    to a number stop it as words after a space do; two letters inside the account's own number ("58AB306") and a
    label the reader knows ("5806Amount Due 231.00") do not (B-3773)."""
    bad = []
    for words in ("PaymentThankYou 47.25", "Adjustments 47.25", "PreviousInvoiceNo4127", "LatePaymentCharge 5.00"):
        row = f"Account No 5806{words} Due Date 2026-06-08"
        if got := _summary_fields(tmp_path, "Invoice # 61843", "Date: 2026-09-14", row)["due_date"].value:
            bad.append((row, got))
        row = f"Customer # 5806{words} Invoice 58240"
        if got := _summary_fields(tmp_path, "Date: 2026-09-14", row)["invoice_number"].value:
            bad.append((row, got))
    row = "No de compte 5806Solde 47,25 Facture 58243"
    if got := _summary_fields(tmp_path, "Date : 2026-09-14", row)["invoice_number"].value:
        bad.append((row, got))
    assert not bad, bad
    layout = _scan([(0.07, 0.1, "Tamarack Hydro Ltd."), (0.07, 0.2, "Date:2026-09-14"),
                    (0.07, 0.25, "Account No 5806PaymentThankYou 47.25 Invoice58244")])  # fmt: skip
    assert _top(layout, "invoice_number") is None
    for row, field, want in (
        ("Account No 58AB306 Invoice 58245", "invoice_number", "58245"),
        ("Account No 5806Amount Due 231.00 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account No 5806 Amount Due 231.00 Due Date 2026-10-14", "due_date", "2026-10-14"),
    ):  # fmt: skip
        header = ("Invoice # 61844", "Date: 2026-09-14") if field == "due_date" else ("Date: 2026-09-14",)
        assert _summary_fields(tmp_path, *header, row)[field].value == want, row


def test_the_search_after_an_account_label_stops_at_words_after_a_comma_or_a_bar(tmp_path):
    """An account summary's words after a comma, a semicolon or a bar ("Account No 5806, Late Fee 5.00 Due Date ...",
    the page reader's "Account No 5806 | Paid 47.25 Invoice ..."): the place after the separator was no place the
    search after the row's numbers looked at, so it went on past those words and read the earlier bill's due date or
    a number after them. Words after a separator stop it as words after a space do; a label it knows there does not
    ("Account No 5806, Invoice 58250 Due Date ...") (B-3775)."""
    bad = []
    for sep in (",", ";", " |"):
        for words in ("Late Fee 5.00", "Payment - Thank You 47.25", "Paid 47.25", "Thornbury Cartage 47.25"):
            row = f"Account No 5806{sep} {words} Due Date 2026-06-08"
            if got := _summary_fields(tmp_path, "Invoice # 61845", "Date: 2026-09-14", row)["due_date"].value:
                bad.append((row, got))
            row = f"Customer # 5806{sep} {words} Invoice 58251"
            if got := _summary_fields(tmp_path, "Date: 2026-09-14", row)["invoice_number"].value:
                bad.append((row, got))
    assert not bad, bad
    for row, field, want in (
        ("Account No 5806, Invoice 58250 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account No 5806; Amount Due 231.00 Due Date 2026-10-14", "due_date", "2026-10-14"),
        ("Account No 5806 | Due Date 2026-10-14 Invoice 58252", "invoice_number", "58252"),
    ):  # fmt: skip
        header = ("Invoice # 61846", "Date: 2026-09-14") if field == "due_date" else ("Date: 2026-09-14",)
        assert _summary_fields(tmp_path, *header, row)[field].value == want, row


def _row_read(row: str) -> dict:
    """What the rule reader reads of one row of a digital page's words, set one space apart: the invoice number and
    its two dates."""
    from ap_coder.capture.layout import group_lines

    words, at = [], 0.07
    for w in ("Tamarack", "Hydro", "Ltd."):
        words.append(Word(w, Box(1, at, 0.1, at + 0.0085 * len(w), 0.116), 1.0, "text"))
        at += 0.0085 * len(w) + 0.006
    at = 0.07
    for w in row.split():
        words.append(Word(w, Box(1, at, 0.2, at + 0.0085 * len(w), 0.216), 1.0, "text"))
        at += 0.0085 * len(w) + 0.006
    found = read_fields(DocLayout([PageLayout(1, 1700, 2200, words, group_lines(words, 1))], "text"))
    return {f: found[f][0].value if found.get(f) else None for f in ("invoice_number", "invoice_date", "due_date")}


_OPENINGS = ("Account No", "Customer #", "Customer ID", "Client No", "No de compte", "Order No", "PO", "Bill Date")
_OPENING_VALUES = ("5806", "5806A", "ACME", "LGAS", "58AB306", "(5806)", "5806.", "5806:", "CUST-05806", "ACCT5806",
                   "ACME06")  # fmt: skip
_SEPARATORS = (" ", " - ", " – ", " — ", " / ", ": ", ". ", " ** ", " * ", " • ", " · ", " > ", " # ", " ( ", ", ",
               "; ", " | ", " ~ ", " = ", " + ")  # fmt: skip
_ACCOUNT_WORDS = ("Payment - Thank You", "Payment", "Paid", "Credit", "Credits", "Adjustments", "Late Fee", "Interest",
                  "Received", "Paiement - Merci", "Solde", "Thornbury Cartage")  # fmt: skip
_TAILS = (("47.25", " Due Date 2026-07-14"), ("47.25", " Invoice 58215"), ("2026-07-01", " Bill Date 2026-06-14"))


@pytest.mark.parametrize("sep", _SEPARATORS)
def test_nothing_after_an_account_summarys_words_is_read_whatever_stands_between_them(sep):
    """A row one space apart that an account's, a customer's, an order's, a PO's or a date's label starts, then an
    account summary's words after any separator ("Account No 5806 - Payment Thank You 47.25 Due Date ...", "Customer #
    ACME Payment ...", "Account No (5806) Paid 47.25 Invoice ..."): the search for labels after the row's numbers
    looked only at the places after a number and a space, glued to a number, or after a comma or a bar, so words
    anywhere else were passed and the earlier bill's due date or a number after them was read. Every word after the
    opening label is now accounted for, and the first one that is no label, no label's value, no number and no part of
    a date stops it: each row reads what it reads with the earlier bill's tail cut off. A sample of the grid, the same
    every run (every 55th row of each separator's 3,168: 58 rows each, 1,160 in all, every opening with every value;
    B-3776; codes of letters and digits as the account's number too, B-3778; the sample, B-3784)."""
    grid = list(itertools.product(_OPENINGS, _OPENING_VALUES, _ACCOUNT_WORDS, _TAILS))
    # A value or an opening added later still runs with every opening and every value somewhere in the sample.
    sampled = {(o, v) for at in range(len(_SEPARATORS)) for o, v, _w, _t in grid[at % 55 :: 55]}
    assert sampled == set(itertools.product(_OPENINGS, _OPENING_VALUES)), "choose a step that samples every pair"
    bad = []
    for opening, value, words, (amount, tail) in grid[_SEPARATORS.index(sep) % 55 :: 55]:
        value = "2026-06-02" if opening == "Bill Date" else value
        cut = f"{opening} {value}{sep}{words} {amount}"
        if (got := _row_read(cut + tail)) != (want := _row_read(cut)):
            bad.append((cut + tail, got, want))
    assert not bad, bad


def test_the_search_after_an_account_label_still_reads_its_labels_values_and_punctuation():
    """What the search after an account's label still reads when every word after it is accounted for: labels it
    knows and their values, an account's number of letters before a label, and punctuation between them (B-3776)."""
    bad = []
    for row, want in (
        ("Customer # ACME Invoice 58215 Due Date 2026-09-02", (None, None, "2026-09-02")),
        ("Account No 5806 Invoice 58215 Due Date 2026-09-02", ("58215", None, "2026-09-02")),
        ("Account No 5806A Invoice 58215 Due Date 2026-09-02", (None, None, "2026-09-02")),
        ("Account No (5806) Invoice 58215 Due Date 2026-09-02", (None, None, "2026-09-02")),
        ("Account No 5806 Terms Net 30 Due Date 2026-09-02", (None, None, "2026-09-02")),
        ("Account No 5806 Invoice INV-5521 Due Date 2026-09-02", ("INV-5521", None, "2026-09-02")),
        ("Account No 5806 Bill Date Sept. 21, 2026 Invoice 58215", ("58215", "2026-09-21", None)),
        ("Account Number 5512 Amount Due 226.00 Due Date 2026-08-26", (None, None, "2026-08-26")),
        ("PO 4471 Due Date 2026-08-31", (None, None, "2026-08-31")),
        ("Account No 5806Amount Due 231.00 Due Date 2026-08-26", (None, None, "2026-08-26")),
        # Punctuation alone stops nothing.
        ("Account No 5806 Amount Due $231.00 Due Date 2026-09-02", (None, None, "2026-09-02")),
        ("Account No 5806 Invoice #58215 Due Date 2026-09-02", ("58215", None, "2026-09-02")),
        ("Account No #5806 Invoice 58215 Due Date 2026-09-02", ("58215", None, "2026-09-02")),
        ("Account No: 5806 Invoice: 58215 Due Date: 2026-09-02", ("58215", None, "2026-09-02")),
        ("Customer #: 5806 - Invoice 58215 Due Date 2026-09-02", (None, None, "2026-09-02")),
        ("Account No 5806 - 01 Invoice 58215 Due Date 2026-09-02", ("58215", None, "2026-09-02")),
        ("Account No 5806-01 Invoice 58215 Due Date 2026-09-02", ("58215", None, "2026-09-02")),
        ("Account No 5806 Bill Date: Aug 14, 2026 Due Date 2026-09-02", (None, "2026-08-14", "2026-09-02")),
        ("Account No 5806 Invoice No. 58215 Due Date 2026-09-02", ("58215", None, "2026-09-02")),
        ("Customer # 5806 Statement Date 2026-08-14 Due Date 2026-09-02", (None, "2026-08-14", "2026-09-02")),
        ("Customer # 5806 Payment Due Date 2026-09-02 Invoice 58215", ("58215", None, "2026-09-02")),
        ("Account No 5806 Invoice 58215 Terms Net 30 Due Date 2026-09-02", ("58215", None, "2026-09-02")),
        ("Order No 5520 PO 4471 Invoice 58215 Due Date 2026-09-02", ("58215", None, "2026-09-02")),
        ("Account No 5806 Account Number 5806 Invoice 58215", ("58215", None, None)),
    ):  # fmt: skip
        if (got := tuple(_row_read(row).values())) != want:
            bad.append((row, got, want))
    assert not bad, bad


def test_an_account_summarys_due_date_after_a_customer_id_of_letters_is_not_the_invoices_through_the_pipeline(tmp_path):
    """Through the whole pipeline: a utility bill that prints its account summary as "Customer # ACME Payment - Thank
    You 47.25 Due Date 2026-10-14" under its own bill date leaves the due date empty, as the released build did, and
    says nothing of a due date before the invoice date (the earlier bill's date is not read; B-3776)."""
    import dataclasses as dc

    from ap_coder.ai.pipeline import InvoicePipeline
    from ap_coder.core.config import Settings
    from ap_coder.core.store import Store, load_sample_setup

    store = Store(tmp_path / "ap.db")
    load_sample_setup(store)
    settings = Settings()
    settings = dc.replace(settings, llm=dc.replace(settings.llm, provider="off"))
    rows = [(60, 50, "Tamarack Hydro Ltd.", 14), (380, 60, "Date: 2026-11-05"),
            (60, 120, "Customer # ACME Payment - Thank You 47.25 Due Date 2026-10-14"),
            (60, 200, "Gas supply"), (500, 200, "220.00"), (380, 600, "Subtotal"), (500, 600, "220.00"),
            (380, 615, "GST 5%"), (500, 615, "11.00"), (380, 630, "Total"), (500, 630, "231.00")]  # fmt: skip
    result = InvoicePipeline(settings, store.reference_data(), store=store).process(_pdf(tmp_path, rows))
    assert result.ok, result.error
    assert result.output["invoice_date"] == "2026-11-05"
    assert not result.output.get("due_date"), result.output.get("due_date")
    assert "DUE_BEFORE_INVOICE" not in {i.code for i in result.report.issues}


def test_an_account_number_without_letters_is_the_one_word_of_its_label_value():
    """After an account's or a customer's label, its value is one word: an account number of digits, then
    punctuation, then a summary's word before a label the reader knows ("Account No 5806 - Paid Total 47.25 Due Date
    ...") had the summary's word taken as the account's value too, so the earlier bill's due date or number after it
    was read. Only a word of letters right after the label is taken as its value when a known label follows (B-3777)."""
    bad = []
    for row, want in (
        ("Account No 5806 - Paid Total 47.25 Due Date 2026-07-14", (None, None, None)),
        ("Account No (5806) Payment Amount Due 47.25 Due Date 2026-07-14", (None, None, None)),
        ("Account No 5806: Credit Terms Net 30 Due Date 2026-07-14", (None, None, None)),
        ("Customer # 5806 / Adjustments Amount Due 47.25 Invoice 58215", (None, None, None)),
        # What the search still reads: a known label right after the number and its punctuation.
        ("Account No 5806 - Amount Due 47.25 Due Date 2026-07-14", (None, None, "2026-07-14")),
        ("Customer # ACME Total 47.25 Due Date 2026-07-14", (None, None, "2026-07-14")),
    ):  # fmt: skip
        if (got := tuple(_row_read(row).values())) != want:
            bad.append((row, got, want))
    assert not bad, bad


def test_an_account_number_of_letters_and_digits_is_the_one_word_of_its_label_value():
    """After an account's, a customer's or an order's label, its value may be a code of letters and digits
    ("CUST-00731", "ACCT6142", "ACME07"): such a word was tested as a label, being three letters or more together,
    was none, and stopped the search, so the row's own invoice number and dates were not read. It is the label's one
    word when a label the reader knows starts right after it, it holds no amount and no three letters follow a digit
    in it; each row reads what it read before the search stopped at every word it did not know (B-3778)."""
    bad = []
    for row, want in (
        ("Customer # CUST-00731 Invoice 61377 Due Date 2026-10-09", ("61377", None, "2026-10-09")),
        ("Account No ACCT6142 Invoice 61377 Due Date 2026-10-09", ("61377", None, "2026-10-09")),
        ("Account: ACCT6142 Invoice: 61377 Date: 2026-09-11", ("61377", "2026-09-11", None)),
        ("Customer ID: CUS-0083 Invoice No: 61377 Invoice Date: 2026-09-11 Due Date: 2026-10-09",
         ("61377", "2026-09-11", "2026-10-09")),
        ("Customer # ACME07 Invoice 61377 Due Date 2026-10-09", ("61377", None, "2026-10-09")),
        ("Customer No. TAMH004 Invoice No. 70452 Date 2026-09-11", ("70452", "2026-09-11", None)),
        ("Customer No TOR-20001 Invoice 61377 Due Date 2026-10-09", ("61377", None, "2026-10-09")),
        ("Order No ORD-6630 Invoice 61377 Due Date 2026-10-09", ("61377", None, "2026-10-09")),
        ("No de compte CPT-6142 Facture 61377 Date d'échéance 2026-10-09", ("61377", None, "2026-10-09")),
        ("Account Number ACCT4415 Amount Due 312.70 Due Date 2026-11-16", (None, None, "2026-11-16")),
        ("Account No ACCT6142 - Invoice 61377 Due Date 2026-10-09", (None, None, "2026-10-09")),
    ):  # fmt: skip
        if (got := tuple(_row_read(row).values())) != want:
            bad.append((row, got, want))
    assert not bad, bad


def test_a_summary_word_in_the_place_of_an_account_number_of_letters_and_digits_reads_nothing_after_it():
    """What an account's code of letters and digits does not let through: a summary's word after it or glued to it,
    one standing in its place glued to an amount or to a digit, two codes, three letters after a digit. Each row
    reads what it reads cut after the amount: the earlier bill's due date or number after it is not read (B-3778)."""
    bad = []
    for cut, tail in (
        ("Customer # CUST-00731 Paid 38.60", " Due Date 2026-08-19"),
        ("Account No ACCT6142 Payment 38.60", " Due Date 2026-08-19"),
        ("Customer # CUST-00731 - Payment Thank You 38.60", " Invoice 61377"),
        ("Customer # CUST-00731Paid 38.60", " Due Date 2026-08-19"),
        ("Customer # Paid38.60", " Due Date 2026-08-19"),
        ("Customer # Solde38,60", " Due Date 2026-08-19"),
        ("Customer # Payment1 38.60", " Due Date 2026-08-19"),
        ("Account No 6142_Payment 38.60", " Due Date 2026-08-19"),
        ("Account No 6142-Payment 38.60", " Due Date 2026-08-19"),
        ("Account No 6142​Payment 38.60", " Due Date 2026-08-19"),
        ("Account No 6142-THB 38.60", " Due Date 2026-08-19"),
        ("Account No ACCT6142 (Payment) 38.60", " Invoice 61377"),
        ("Customer # ACME07 Previous Balance 38.60", " Due Date 2026-08-19"),
        ("Customer # CUST-00731 ACCT-77 Paid 38.60", " Invoice 61377"),
    ):  # fmt: skip
        if (got := _row_read(cut + tail)) != (want := _row_read(cut)):
            bad.append((cut + tail, got, want))
    assert not bad, bad


def test_a_bilingual_account_label_is_passed_as_one_label():
    """An account's or a customer's label printed in English and French ("Account No / No de compte 6142 ..."): the
    "No" its French half starts with was passed as the rest of the English label, so the "de" after it stopped the
    search and the row's due date was not read. The French half is the label the tables know; a summary's word after
    the label, in the account number's place or after it, still stops the search (B-3779)."""
    bad = []
    for row, want in (
        ("Account No / No de compte 6142 Invoice / Facture 61377 Due Date 2026-10-09", ("61377", None, "2026-10-09")),
        ("Customer # / No de client 6142 Invoice / Facture 61377 Due Date 2026-10-09", ("61377", None, "2026-10-09")),
    ):  # fmt: skip
        if (got := tuple(_row_read(row).values())) != want:
            bad.append((row, got, want))
    for cut, tail in (
        ("Account No / Paid 38.60", " Due Date 2026-08-19"),
        ("Account No / No de compte Payé 38,60", " Date d'échéance 2026-08-19"),
        ("Account No 6142 / Paiement - Merci 38,60", " Date d'échéance 2026-08-19"),
        ("Account No / No de compte 6142 Paiement reçu 38,60", " Facture 61377"),
    ):  # fmt: skip
        if (got := _row_read(cut + tail)) != (want := _row_read(cut)):
            bad.append((cut + tail, got, want))
    assert not bad, bad


def test_an_amount_glued_to_letters_in_the_place_of_an_account_number_reads_nothing_after_it():
    """A credit's or a debit's amount OCR glued to its letters ("CR38.60") where an account's, a customer's or an
    order's number stands, in one language or two: a word with a digit and two letters was passed, so the earlier
    bill's due date or number after it was read. A word holding an amount is no such label's value; each row reads
    what it reads cut after the amount (B-3781)."""
    bad = []
    for cut, tail in (
        ("Customer # CR38.60", " Due Date 2026-08-19"),
        ("Account No: DR38.60", " Invoice 61377"),
        ("No de compte CR38,60", " Date d'échéance 2026-08-19"),
        ("Account No / No de compte CR38.60", " Due Date 2026-08-19"),
        ("Customer # / No de client - CR38.60", " Bill Date 2026-07-02"),
    ):  # fmt: skip
        if (got := _row_read(cut + tail)) != (want := _row_read(cut)):
            bad.append((cut + tail, got, want))
    assert not bad, bad


def test_a_credit_amount_glued_to_its_letters_or_a_date_glued_to_a_word_after_an_account_label_reads_nothing_after_it():
    """A credit's or a debit's amount glued to its letters ("CR38.60", "38.60CR") after an account's number, and a
    date glued to a word where the account's number stands ("Paid2026-07-03"): such a word was passed as a word with a
    digit and no three letters together, or as a code of letters and digits before a known label, so the earlier bill's
    due date or number after it was read; after a bilingual label too, where the search had stopped at its "de". A word
    with letters and an amount, outside a field's value, and a word with letters and a date in the account number's
    place now stop the search: each row reads what it reads cut there (B-3782)."""
    bad = []
    for cut, tail in (
        ("Account No / No de compte 6142 - CR38.60", " Due Date 2026-08-19"),
        ("Customer # / No de client 6142A CR38.60", " Invoice 61377"),
        ("Account No / No de compte 6142 / 41.90CR", " Due Date 2026-08-19"),
        ("Account No 6142 - CR38.60", " Due Date 2026-08-19"),
        ("Customer # CUST-00731 DR38.60", " Invoice 61377"),
        ("Customer # Paid2026-07-03", " Due Date 2026-08-19"),
        ("Account No / No de compte Pmt03/07/2026", " Invoice 61377"),
    ):  # fmt: skip
        if (got := _row_read(cut + tail)) != (want := _row_read(cut)):
            bad.append((cut + tail, got, want))
    for row, want in (
        ("Invoice A12.5 Due Date 2026-10-09", ("A12.5", None, "2026-10-09")),
        # A field's value with letters and an amount after an account's label: the search goes on past it (B-3785).
        ("Account No 6142 Invoice A12.5 Due Date 2026-10-09", ("A12.5", None, "2026-10-09")),
        ("Account No 6142 PO B7.25 Due Date 2026-10-09", (None, None, "2026-10-09")),
        ("Customer # 6142 PO AB12.5 Invoice 61377", ("61377", None, None)),
        ("Account No / No de compte 6142 Invoice / Facture 61377 Due Date 2026-10-09", ("61377", None, "2026-10-09")),
    ):  # fmt: skip
        if (got := tuple(_row_read(row).values())) != want:
            bad.append((row, got, want))
    assert not bad, bad


def test_a_long_word_in_the_place_of_an_account_number_takes_time_that_grows_with_its_length_not_its_square():
    """One very long word in an account number's place ("Account No A1111... Invoice ..."): whether three letters
    follow a digit in it was searched for from each of its digits to its end, so a word of tens of thousands of
    characters stalled the page's reading for a minute. It takes about as long as a long word of digits alone does:
    the two rows are timed on the same machine, so a slow one slows both (a search from each digit takes hundreds of
    times as long at this length; once from the first digit, about as long; B-3783)."""
    import time

    def took(row: str) -> float:
        best = float("inf")
        for _ in range(2):
            started = time.perf_counter()
            assert _row_read(row) == {"invoice_number": "61377", "invoice_date": None, "due_date": "2026-10-09"}, row
            best = min(best, time.perf_counter() - started)
        return best

    digits = took(f"Account No {'7' * 80_001} Invoice 61377 Due Date 2026-10-09")
    assert took(f"Account No K{'7' * 80_000} Invoice 61377 Due Date 2026-10-09") < 20 * digits


def test_known_limits_on_an_account_code_holding_a_date_or_an_amount_or_a_summary_word_glued_to_a_digit():
    """docs/KNOWN_LIMITS.md item 8, as the reader reads it: a code holding a date, a number with a point or a comma, or
    digits set apart as theirs are, in an account's, a customer's or an order's number place, reads nothing after it
    (left for the chat model or a person, as on the released build), and a payment's or a credit's word glued to a
    digit in that place is taken as the account's code, so the date or number after it is read (B-3782, B-3786)."""
    bad = []
    for row, want in (
        ("Order No SO-2026-07-15 Invoice 61377 Due Date 2026-10-09", (None, None, None)),
        ("Customer # C20417.01 Invoice 61377 Due Date 2026-10-09", (None, None, None)),
        ("Account No B-512-40-7781 Invoice 61377 Date 2026-09-11 Due Date 2026-10-09", (None, None, None)),
        ("Customer # K2,418 Due Date 2026-10-09", (None, None, None)),
        ("Customer # Paid38 Due Date 2026-08-19", (None, None, "2026-08-19")),
        ("Customer # Credit2 Invoice 61377", ("61377", None, None)),
    ):  # fmt: skip
        if (got := tuple(_row_read(row).values())) != want:
            bad.append((row, got, want))
    assert not bad, bad
