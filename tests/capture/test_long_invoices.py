"""A long invoice (B-2215): every page is read up to the pages setting (AP_READ_PAGES, 60), so the totals on the last
page are read; of a longer file the first and the last pages are read and the finding names the pages that were not."""

import pytest

from ap_coder.capture import analyze, layout
from ap_coder.capture.bridge import review_issues
from tests.pdfs import long_invoice, text_pdf


def _read(path):
    return analyze(path, ocr=False, tables=False, second_read=False)


def _pages_finding(capture) -> list[str]:
    return [words for _, code, words in review_issues(capture, "CAD") if code == "PAGES_NOT_READ"]


@pytest.mark.parametrize("pages", [21, 25, 60])
def test_a_long_invoice_keeps_the_totals_of_its_last_page(tmp_path, pages):
    path, subtotal, total = long_invoice(tmp_path, pages)
    read = _read(path)
    assert (read.page_count, read.pages_left_out) == (pages, 0)
    assert (read.fields["subtotal"].value, read.fields["grand_total"].value) == (subtotal, total)
    assert len(read.line_items) == pages * 20
    assert not _pages_finding(read)


def test_past_the_pages_setting_the_first_and_last_pages_are_read_and_the_rest_are_named(tmp_path):
    path, subtotal, total = long_invoice(tmp_path, 70)
    read = _read(path)
    assert (read.page_count, read.pages_left_out) == (70, 10)
    assert read.pages_not_read == list(range(56, 66))
    assert (read.fields["subtotal"].value, read.fields["grand_total"].value) == (subtotal, total)  # the last page
    assert read.fields["invoice_number"].value == "RW-88213"  # the first
    assert _pages_finding(read) == [
        "pages 56 to 65 of its 70 pages were not read (of a file longer than 60 pages the first 55 and the last 5 "
        "are read): nothing on them is in the lines or totals shown; check them yourself before approving"]  # fmt: skip
    assert CaptureResult_round_trip(read).pages_not_read == read.pages_not_read


# --- long invoices of building-material, electrical, steel and freight suppliers -------------------------------------

LEFT, RIGHT = 0, 1  # which edge a column's cells are printed from


def _supplier_pdf(where, columns, *pages, totals=(), headings=(1,)):
    """A made-up supplier's invoice: ``columns`` (heading, x, LEFT or RIGHT), ``pages`` of rows (one text a column; a
    row of two texts is a label and its amount), ``headings``: the pages that print them, ``totals`` (label, amount)
    under the last page's rows."""
    import pymupdf

    font = pymupdf.Font("helv")

    def at(x, side, text):
        return x - font.text_length(text, 8) if side == RIGHT else x

    items = [(40, 40, "Tamarack Ridge Supply Ltd."), (420, 40, "INVOICE"), (420, 56, "Invoice No: TR-55120"),
             (420, 70, "Invoice Date: 2026-05-04"), (40, 56, "GST/HST No. 814275533 RT0001")]  # fmt: skip
    amount_x = columns[-1][1]
    for n, rows in enumerate(pages, 1):
        y = 110
        if n in headings:
            items += [(at(x, side, head), y, head, 8, n) for head, x, side in columns]
        for row in rows:
            y += 14
            cells = zip(columns, row, strict=True) if len(row) == len(columns) else ()
            items += [(at(x, side, text), y, text, 8, n) for (_, x, side), text in cells if text]
            if not cells:
                items += [(200, y, row[0], 8, n)]
                items += [(at(amount_x, RIGHT, row[1]), y, row[1], 8, n)] if len(row) > 1 else []
    for label, amount in totals:
        y += 20
        items += [(400, y, label, 8, len(pages)), (at(amount_x, RIGHT, amount), y, amount, 8, len(pages))]
    return text_pdf(where, items, name="supplier.pdf", pages=len(pages))


def _lines(pdf):
    return [(li.quantity, li.unit_price, li.amount) for li in _read(pdf).line_items]


ORDERED = (("QTY ORD", 70, RIGHT), ("QTY SHP", 115, RIGHT), ("QTY B/O", 160, RIGHT), ("DESCRIPTION", 170, LEFT),
           ("U/M", 400, LEFT), ("PRICE", 480, RIGHT), ("EXTENSION", 560, RIGHT))  # fmt: skip


@pytest.mark.parametrize("heads", [("QTY ORD", "QTY SHP", "QTY B/O"), ("Ordered", "Shipped", "B/O"),
                                   ("Order Qty", "Ship Qty", "Back Ord."), ("Cmdée", "Expédiée", "B/O")])  # fmt: skip
def test_the_quantity_billed_is_the_one_shipped(tmp_path, heads):
    """A supplier's Ordered / Shipped / Back-ordered columns: the lines were not read, or read with the quantity
    ordered; a line with nothing shipped yet has a quantity of 0."""
    columns = [(head, *column[1:]) for head, column in zip(heads, ORDERED, strict=False)] + list(ORDERED[3:])
    pdf = _supplier_pdf(tmp_path, columns, [
        ("12", "10", "2", "BR120 20A 1P BREAKER", "EA", "21.50", "215.00"),
        ("5", "0", "5", "LB-75 CONDUIT BODY 3/4", "EA", "9.80", "0.00"),
        ("4", "4", "0", "EMT CONDUIT 1/2 IN X 10 FT", "EA", "7.25", "29.00"),
    ], totals=(("Subtotal", "244.00"), ("GST 5%", "12.20"), ("Total Due", "256.20")))  # fmt: skip
    assert _lines(pdf) == [(10, 21.5, 215.0), (0, 9.8, 0.0), (4, 7.25, 29.0)]


@pytest.mark.parametrize("heads", ["LN QTY ORD QTY SHP QTY B/O DESCRIPTION|U/M|Disc. % Your Price|Extension",
                                   "LN Ordered Shipped B/O Item / Description|UOM Net|Ext Amount"])  # fmt: skip
def test_headings_set_close_together_are_each_a_column(tmp_path, heads):
    """Read as one segment, they named no column and the invoice had no line."""
    from ap_coder.capture.reader.line_items import _heading_cells
    from ap_coder.capture.types import Box, Line, Word

    named = {}
    for n, text in enumerate(heads.split("|")):
        words = [Word(w, Box(1, n * 0.3 + k * 0.03, 0.2, n * 0.3 + k * 0.03 + 0.025, 0.21), 1.0, "text")
                 for k, w in enumerate(text.split())]  # fmt: skip
        line = Line(words, Box(1, words[0].box.x0, 0.2, words[-1].box.x1, 0.21), text)
        named.update({name: " ".join(w.text for w in words if box.x0 <= w.box.cx <= box.x1)
                      for name, box in _heading_cells(line, named)})  # fmt: skip
    assert named.pop("quantity") in ("QTY SHP", "Shipped")
    assert named.pop("description") in ("DESCRIPTION", "Item / Description")
    assert named.pop("amount") in ("Extension", "Ext Amount")
    assert named in ({}, {"unit_price": "Your Price"})


def test_a_price_per_hundred_or_thousand_is_given_for_one_unit(tmp_path):
    """3,800 of a cable at 366.54 a thousand came out 3.8 at 366.54, with nothing said, and 4,600 at 354.92 a hundred
    failed quantity x price: the quantity is as printed, the unit price for one. A quantity in no such unit is not
    touched."""
    pdf = _supplier_pdf(tmp_path, ORDERED, [
        ("3,800", "3,800", "0", "THHN 12 AWG BLACK CU WIRE", "M", "366.54", "1,392.85"),
        ("4,600", "4,600", "0", "WIRE NUT RED", "C", "354.92", "16,326.32"),
        ("1,200", "1,200", "0", "TECK90 CABLE", "", "500.00", "600.00"),  # its unit not printed
        ("40", "40", "0", "CONDUIT BODY", "EA", "12.50", "500.00"),
    ], totals=(("Subtotal", "18,819.17"), ("GST 5%", "940.96"), ("Total Due", "19,760.13")))  # fmt: skip
    assert _lines(pdf) == [(3800, 0.36654, 1392.85), (4600, 3.5492, 16326.32), (1200, 0.5, 600.0), (40, 12.5, 500.0)]


def test_steel_and_freight_are_priced_per_hundred_pounds(tmp_path):
    """The weight at its rate a hundredweight makes the amount: "PLATE 12MM" gives no quantity of 12."""
    columns = (("Pcs", 70, RIGHT), ("DESCRIPTION", 90, LEFT), ("Weight (lb)", 330, RIGHT), ("Rate/CWT", 440, RIGHT),
               ("CHARGES", 560, RIGHT))  # fmt: skip
    pdf = _supplier_pdf(tmp_path, columns, [
        ("7", "PLATE 12MM 300W 48X96", "1,200", "173.46", "2,081.52"),
        ("2", "W250X33 BEAM 350W", "4,612", "20.28", "935.31"),
    ], totals=(("Subtotal", "3,016.83"), ("GST 5%", "150.84"), ("Total Due", "3,167.67")))  # fmt: skip
    assert _lines(pdf) == [(1200, 1.7346, 2081.52), (4612, 0.2028, 935.31)]


@pytest.mark.parametrize("label, second", [("Section total", "Section total"), ("Subtotal", "Subtotal"),
                                           ("Total Level 1", "Total Level 2"), ("Sub-total Parkade", "Sub-total Roof"),
                                           ("Total Labour", "Equipment Subtotal")])  # fmt: skip
def test_the_total_of_a_part_of_the_table_is_no_line_and_not_its_end(tmp_path, label, second):
    """The lines after the first section's total were lost."""
    row = ("2", "2", "0", "HARD HAT TYPE 2", "EA", "25.00", "50.00")
    other = ("3", "3", "0", "CUT RESISTANT GLOVE", "PR", "10.00", "30.00")
    pdf = _supplier_pdf(tmp_path, ORDERED, [row, other, (label, "80.00"), other, (second, "30.00"), row, row],
                        totals=(("Subtotal", "210.00"), ("GST 5%", "10.50"), ("Total Due", "220.50")))  # fmt: skip
    assert [amount for _, _, amount in _lines(pdf)] == [50.0, 30.0, 30.0, 50.0, 50.0]


@pytest.mark.parametrize("foot", ["Carried forward", "Page total", "Subtotal this page", "Total de la page"])
def test_a_page_with_no_headings_carries_the_table_on(tmp_path, foot):
    """The headings on the first page only: the lines of the other pages were lost. A page's own total and the sum
    brought forward are no lines."""
    row = ("2", "2", "0", "HARD HAT TYPE 2", "EA", "25.00", "50.00")
    totals = (("Subtotal", "165.00"), ("GST 5%", "8.25"), ("Total Due", "173.25"))
    pdf = _supplier_pdf(tmp_path, ORDERED, [row, (foot, "50.00")], [("Brought forward", "50.00"), row, row],
                        [("FUEL SURCHARGE", "15.00")], totals=totals)  # fmt: skip
    assert [amount for _, _, amount in _lines(pdf)] == [50.0, 50.0, 50.0, 15.0]


def test_another_page_with_figures_is_no_part_of_the_table(tmp_path):
    """A price list or a delivery slip behind an invoice whose table a total ended, or whose figures prove nothing, is
    read as no line."""
    row = ("2", "2", "0", "HARD HAT TYPE 2", "EA", "25.00", "50.00")
    other = ("3", "3", "0", "CUT RESISTANT GLOVE", "PR", "", "31.00")
    ended = [row, ("Subtotal", "50.00"), ("GST 5%", "2.50"), ("Total Due", "52.50")]
    assert [amount for _, _, amount in _lines(_supplier_pdf(tmp_path, ORDERED, ended, [row, row]))] == [50.0]
    assert [amount for _, _, amount in _lines(_supplier_pdf(tmp_path, ORDERED, [row], [other, other]))] == [50.0]


FOUR = (("Description", 40, LEFT), ("Qty", 360, RIGHT), ("Unit Price", 460, RIGHT), ("Amount", 560, RIGHT))
VEST = ("Safety vest", "2", "25.00", "50.00")
GLOVE = ("Work glove", "3", "10.00", "30.00")


@pytest.mark.parametrize("under", [("Detail of line 1: crew A", "1", "20.00", "20.00"),
                                   ("Payment due 2026-06-01", "1", "42.00", "42.00")])  # fmt: skip
def test_what_is_priced_under_the_tax_and_the_total_to_pay_is_no_line(tmp_path, under):
    """The detail of a line, or instalments, under the invoice's total were read as more lines, its GST row too."""
    totals = [("Subtotal", "80.00"), ("GST 5%", "4.00"), ("Total Due", "84.00")]
    pdf = _supplier_pdf(tmp_path, FOUR, [VEST, GLOVE, *totals, under, under])
    assert [amount for _, _, amount in _lines(pdf)] == [50.0, 30.0]


def test_a_tax_row_with_its_rate_and_base_is_no_line_beside_a_weight(tmp_path):
    """ "GST | 5.00 | 3,016.83 | 150.84" is a rate and a base: read as 5 at a price per hundred pounds."""
    columns = (("Description", 40, LEFT), ("Weight (lb)", 330, RIGHT), ("Rate/CWT", 440, RIGHT), ("Amount", 560, RIGHT))
    pdf = _supplier_pdf(tmp_path, columns, [
        ("Plate 300W", "1,200", "173.46", "2,081.52"), ("Beam 350W", "4,612", "20.28", "935.31"),
        ("Subtotal", "3,016.83"), ("GST", "5.00", "3,016.83", "150.84"), ("Total Due", "3,167.67"),
    ])  # fmt: skip
    assert _lines(pdf) == [(1200, 1.7346, 2081.52), (4612, 0.2028, 935.31)]


@pytest.mark.parametrize("shipped", [("2026-04-12", "2026-04-13"), ("Apr 12", "Apr 13"), ("04/12/26", "04/13/26"),
                                     ("Yes", "Yes")])  # fmt: skip
def test_the_day_a_line_was_shipped_is_no_quantity(tmp_path, shipped):
    """Under "Shipped" beside a "Qty" column, the date was read as the quantity (2,026), with nothing said."""
    columns = (("Shipped", 40, LEFT), ("Description", 110, LEFT), ("Qty", 360, RIGHT), ("Amount", 560, RIGHT))
    pdf = _supplier_pdf(tmp_path, columns, [(shipped[0], "Safety vest", "2", "50.00"),
                                            (shipped[1], "Work glove", "3", "30.00")],
                        totals=(("Subtotal", "80.00"), ("GST 5%", "4.00"), ("Total Due", "84.00")))  # fmt: skip
    assert [(quantity, amount) for quantity, _, amount in _lines(pdf)] == [(2, 50.0), (3, 30.0)]


def test_a_line_billed_for_what_was_ordered_is_said(tmp_path, reference):
    """10 ordered, 4 shipped, 10 billed: read as a quantity of 10, nobody was told that 6 were never shipped."""
    from ap_coder.ai.offline_coder import code_from_capture
    from ap_coder.coding.validation import validate_coding

    pdf = _supplier_pdf(tmp_path, ORDERED, [("10", "4", "6", "HARD HAT TYPE 2", "EA", "25.00", "250.00"),
                                            ("3", "3", "0", "CUT RESISTANT GLOVE", "PR", "10.00", "30.00")],
                        totals=(("Subtotal", "280.00"), ("GST 5%", "14.00"), ("Total Due", "294.00")))  # fmt: skip
    assert _lines(pdf) == [(4, 25.0, 250.0), (3, 10.0, 30.0)]
    coding = code_from_capture(_read(pdf), reference, [], text="").coding
    assert [i.line_number for i in validate_coding(coding, reference).issues if i.code == "LINE_MATH"] == [1]


def test_a_line_named_with_a_tax_that_prints_the_amount_above_it_is_kept(tmp_path):
    """ "Property tax recovery" at the same amount as the line above it is no part's total: with it the lines make the
    subtotal."""
    pdf = _supplier_pdf(tmp_path, FOUR, [VEST, ("Property tax recovery", "", "", "50.00"), GLOVE],
                        totals=(("Subtotal", "130.00"), ("GST 5%", "6.50"), ("Total Due", "136.50")))  # fmt: skip
    assert [amount for _, _, amount in _lines(pdf)] == [50.0, 50.0, 30.0]


def test_a_priced_page_behind_an_invoice_whose_totals_are_at_its_top_is_no_part_of_it(tmp_path):
    items = [("Subtotal", "80.00"), ("GST 5%", "4.00"), ("Total Due", "84.00"), tuple(head for head, _, _ in FOUR)]
    pdf = _supplier_pdf(tmp_path, FOUR, [*items, VEST, GLOVE], [GLOVE, GLOVE], headings=())
    assert [amount for _, _, amount in _lines(pdf)] == [50.0, 30.0]


def test_a_minus_after_the_amount_and_its_tax_code_is_a_minus(tmp_path):
    """A return printed "50.00- G" was read as 50.00 to pay."""
    columns = (*ORDERED[:-1], ("AMOUNT", 540, RIGHT), ("TX", 545, LEFT))
    pdf = _supplier_pdf(tmp_path, columns, [
        ("6", "6", "0", "HARD HAT TYPE 2", "EA", "25.00", "150.00", "G"),
        ("-2", "-2", "0", "HARD HAT TYPE 2", "EA", "25.00", "50.00-", "G"),
    ], totals=(("Subtotal", "100.00"), ("GST 5%", "5.00"), ("Total Due", "105.00")))  # fmt: skip
    assert [amount for _, _, amount in _lines(pdf)] == [150.0, -50.0]


def CaptureResult_round_trip(capture):
    return type(capture).from_dict(capture.to_dict())


def test_the_pages_read_are_a_setting(tmp_path, monkeypatch):
    path, _, total = long_invoice(tmp_path, 12, per_page=3)
    monkeypatch.setenv("AP_READ_PAGES", "8")
    read = _read(path)
    assert read.pages_not_read == [5, 6, 7, 8] and read.fields["grand_total"].value == total
    assert _pages_finding(read)[0].startswith("pages 5 to 8 of its 12 pages were not read (of a file longer than 8 "
                                              "pages the first 4 and the last 4 are read)")  # fmt: skip
    for typo in ("sixty", "0", "-3"):  # a typo never stops the reading: the default
        monkeypatch.setenv("AP_READ_PAGES", typo)
        assert layout.read_pages() == layout.READ_PAGES == 60
    assert _read(path).pages_not_read == []


def test_a_capture_with_every_page_read_is_stored_as_before(tmp_path):
    path, _, _ = long_invoice(tmp_path, 2, per_page=3)
    assert "pages_not_read" not in _read(path).to_dict()


def test_which_pages_are_read():
    assert layout.pages_read(3, 60) == [0, 1, 2]
    assert layout.pages_read(60, 60) == list(range(60))
    assert layout.pages_read(61, 60) == [*range(55), *range(56, 61)]
    assert layout.pages_read(300, 60) == [*range(55), *range(295, 300)]
    assert layout.pages_read(9, 4) == [0, 1, 7, 8]  # a small setting: half of it for the end
