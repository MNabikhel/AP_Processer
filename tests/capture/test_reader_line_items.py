"""Line items on real-world and hard invoices (sweep 4): page subtotals and balances carried from page to page, and
the other rows a line table prints that are no lines. Small generated pages: one table each."""

from pathlib import Path

from ap_coder.capture import _page_lines, layout
from ap_coder.capture.reader import listed_items, read_line_items
from ap_coder.capture.types import Box, DocLayout, FieldResult, PageLayout, Word


def _words(*cells: tuple[str, float, float, float]) -> list[Word]:
    """The words of cells (text, x0, x1, y middle), one text line high, spread over the cell by their length."""
    out = []
    for text, x0, x1, y in cells:
        per = (x1 - x0) / len(text)
        at = 0
        for word in text.split(" "):
            box = Box(1, x0 + at * per, y - 0.006, x0 + (at + len(word)) * per, y + 0.006)
            out.append(Word(word, box, 1.0, "text"))
            at += len(word) + 1
    return out


def _layout(words: list[Word], source: str = "text") -> DocLayout:
    return DocLayout([PageLayout(1, 612, 792, words, layout.group_lines(words, 1))], source)


def _read(words: list[Word]) -> list[tuple]:
    return [(li.description, li.quantity, li.unit_price, li.amount) for li in read_line_items(_layout(words))]


HEADINGS = (("Description", 0.10, 0.20, 0.20), ("Qty", 0.55, 0.58, 0.20), ("Unit Price", 0.68, 0.76, 0.20),
            ("Amount", 0.85, 0.90, 0.20))  # fmt: skip


def _row(y: float, desc: str, qty: str, price: str, amount: str) -> list[tuple[str, float, float, float]]:
    return [(desc, 0.10, 0.10 + 0.008 * len(desc), y), (qty, 0.56, 0.56 + 0.008 * len(qty), y),
            (price, 0.70, 0.70 + 0.008 * len(price), y), (amount, 0.90 - 0.008 * len(amount), 0.90, y)]  # fmt: skip


def test_page_subtotals_and_balances_carried_between_pages_are_no_lines():
    """A long table prints its page's subtotal at the foot of each page and the balance brought forward at the top
    of the next ("Balance brought forward / Montant reporté", "Page subtotal", "Sous-total de la page", OCR's
    "Balancebrought forward"): sums of the lines, never lines themselves."""
    for label in ("Balance brought forward", "Balance brought forward / Montant reporté", "Balancebrought forward",
                  "Montant reporté", "Übertrag"):  # fmt: skip
        words = _words(*HEADINGS, (label, 0.10, 0.10 + 0.008 * len(label), 0.22), ("1,234.56", 0.836, 0.90, 0.22),
                       *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                       *_row(0.26, "Copy paper", "10", "38.65", "386.50"))  # fmt: skip
        assert _read(words) == [("Bearing 6205-2RS", 4.0, 10.31, 41.24), ("Copy paper", 10.0, 38.65, 386.5)], label
    for label in ("Page subtotal", "Subtotal this page", "Sous-total de la page", "Total de la page",
                  "Balance carried forward", "Page total"):  # fmt: skip
        words = _words(*HEADINGS, *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                       *_row(0.26, "Copy paper", "10", "38.65", "386.50"),
                       (label, 0.10, 0.10 + 0.008 * len(label), 0.28), ("427.74", 0.836, 0.90, 0.28))  # fmt: skip
        assert _read(words) == [("Bearing 6205-2RS", 4.0, 10.31, 41.24), ("Copy paper", 10.0, 38.65, 386.5)], label


# A row whose description starts with a word a carried row starts with ("Suite 210 base rent", "Report preparation",
# French "Report de rendez-vous": a postponed appointment), with its own quantity and unit price that make its amount.
PRICED = ("Suite 210 base rent - May", "Report preparation", "Continued groundwater monitoring",
          "Suite 210 loyer de base - mai", "Report de rendez-vous")  # fmt: skip


def test_a_priced_line_whose_description_starts_with_a_carried_word_is_a_line():
    """A carried row sums the lines ("Report", "Suite", "Continued" at a page's top or foot); a row with a quantity
    and a unit price under their headings whose product is its amount is a line of the invoice, whatever its first
    word (B-3802). Before, "Suite 210 base rent" was dropped, and a property's rent invoice had no lines at all."""
    for desc in PRICED:
        words = _words(*HEADINGS, *_row(0.24, "Site visit", "1", "640.00", "640.00"),
                       *_row(0.26, desc, "1", "4,250.00", "4,250.00"),
                       *_row(0.28, "Lab analysis", "2", "155.00", "310.00"))  # fmt: skip
        assert _read(words) == [("Site visit", 1.0, 640.0, 640.0), (desc, 1.0, 4250.0, 4250.0),
                                ("Lab analysis", 2.0, 155.0, 310.0)], desc  # fmt: skip
        alone = _words(*HEADINGS, *_row(0.24, desc, "1", "4,250.00", "4,250.00"))
        assert _read(alone) == [(desc, 1.0, 4250.0, 4250.0)], desc


def test_a_carried_row_printing_only_a_running_amount_is_still_no_line():
    """A carried row, English or French, at the foot of a page or the top of the next, prints its running amount
    (in the amount's column, at times in the price's too) and no quantity that makes it: no line, as before."""
    lines = [("Bearing 6205-2RS", 4.0, 10.31, 41.24), ("Copy paper", 10.0, 38.65, 386.5)]
    for label in ("Continued on next page", "Continued", "Report", "À reporter", "Suite", "Suite à la page suivante",
                  "Montant reporté de la page 1", "Sous-total de la page"):  # fmt: skip
        cell = (label, 0.10, 0.10 + 0.008 * len(label))
        foot = _words(*HEADINGS, *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                      *_row(0.26, "Copy paper", "10", "38.65", "386.50"),
                      (*cell, 0.28), ("427.74", 0.70, 0.748, 0.28), ("427.74", 0.852, 0.90, 0.28))  # fmt: skip
        assert _read(foot) == lines, label
        if "total" in label:
            continue  # a subtotal's row above the lines ends the table: never there
        head = _words(*HEADINGS, (*cell, 0.22), ("427.74", 0.852, 0.90, 0.22),
                      *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                      *_row(0.26, "Copy paper", "10", "38.65", "386.50"))  # fmt: skip
        assert _read(head) == lines, label
        # A page's number printed in the quantity's column makes no amount: still no line.
        numbered = _words(*HEADINGS, *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                          *_row(0.26, "Copy paper", "10", "38.65", "386.50"),
                          *_row(0.28, label, "2", "427.74", "427.74"))  # fmt: skip
        assert _read(numbered) == lines, label


# Carried rows, English and French, that print a quantity of 1 (a page's number in the quantity's column) and their
# running amount in the price's column too: 1 x the amount makes the amount, as a priced line's do.
ONE_PAGE = ("Balance brought forward", "Carried forward", "Brought forward", "Montant reporté", "À reporter",
            "Übertrag", "Report", "Suite", "Continued", "Continued:", "Continued from page 1", "Continued on next page",
            "Continued from previous page", "Suite à la page suivante", "Suite de la page 1", "Report de la page 1",
            "Report page 1", "Reporté")  # fmt: skip


def test_a_carried_row_with_a_quantity_of_one_is_still_no_line():
    """A quantity of 1 makes any amount: only a row starting with a word an item starts with too ("Suite 210 base
    rent", "Report preparation", "Reported leak repair") is a priced line (B-3802); a carried row's own words alone,
    or with a page's, are no line, at a page's foot or top (B-3817)."""
    lines = [("Bearing 6205-2RS", 4.0, 10.31, 41.24), ("Copy paper", 10.0, 38.65, 386.5)]
    for label in ONE_PAGE:
        foot = _words(*HEADINGS, *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                      *_row(0.26, "Copy paper", "10", "38.65", "386.50"),
                      *_row(0.28, label, "1", "427.74", "427.74"))  # fmt: skip
        assert _read(foot) == lines, label
        head = _words(*HEADINGS, *_row(0.22, label, "1", "1,234.56", "1,234.56"),
                      *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                      *_row(0.26, "Copy paper", "10", "38.65", "386.50"))  # fmt: skip
        assert _read(head) == lines, label
    for desc in ("Reported leak repair", "Suite 210", "Continued - May"):
        words = _words(*HEADINGS, *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                       *_row(0.26, desc, "1", "4,250.00", "4,250.00"))  # fmt: skip
        assert _read(words) == [lines[0], (desc, 1.0, 4250.0, 4250.0)], desc


# Carried rows worded with more than a page: where the sum comes from or goes to ("from previous", "over", "au dos",
# "des pages précédentes"), what it is ("Report du solde", "Report à nouveau", "Continued total"), or the carried word
# alone in another form ("Reporter", OCR's "À reporter" without its "À"; "Suites"). Printed with a quantity of 1.
WORDED = ("Continued from previous", "Continued from previous pages", "Continued from previous sheet",
          "Continued from above", "Continued below", "Continued over", "Continued on reverse", "Continued on back",
          "Continued from p. 1", "Continued from pg 1", "Continued — p.2", "Continued total", "Continued balance",
          "Continued from invoice 1234", "Report à nouveau", "Report du solde", "Report solde antérieur",
          "Report des pages précédentes", "Report p. 1", "Reporter", "Reporté du relevé précédent",
          "Reporté de la feuille précédente", "Suites", "Suite au dos", "Suite des pages précédentes",
          "Suite feuille suivante", "Suite p. 2", "Suite de la facture", "Suite à reporter",
          "Suite - report")  # fmt: skip


def test_a_carried_row_worded_with_more_than_a_page_and_a_quantity_of_one_is_still_no_line():
    """A carried row's words after "Report", "Suite" or "Continued" say where the sum comes from or what it is
    ("Continued from previous pages", "Report du solde", "Suite au dos"): with 1 in the quantity's column and its
    running amount as the price too, still no line, at a page's foot or top (B-3836). A line an item's words start
    so ("Suite 210 base rent", "Suites 210-212 rent", "Reporter appearance fee") is still read."""
    lines = [("Bearing 6205-2RS", 4.0, 10.31, 41.24), ("Copy paper", 10.0, 38.65, 386.5)]
    for label in WORDED:
        foot = _words(*HEADINGS, *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                      *_row(0.26, "Copy paper", "10", "38.65", "386.50"),
                      *_row(0.28, label, "1", "427.74", "427.74"))  # fmt: skip
        assert _read(foot) == lines, label
        head = _words(*HEADINGS, *_row(0.22, label, "1", "1,234.56", "1,234.56"),
                      *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                      *_row(0.26, "Copy paper", "10", "38.65", "386.50"))  # fmt: skip
        assert _read(head) == lines, label
    items = ("Suite 210 base rent - May", "Suites 210-212 rent", "Suite 4B CAM charges", "Suite 210 back rent",
             "Suite 210 prior year CAM adjustment", "Reporter appearance fee", "Report: Q2 audit",
             "Report de rendez-vous", "Continued - May", "Continued groundwater monitoring")  # fmt: skip
    for desc in items:
        words = _words(*HEADINGS, *_row(0.24, "Bearing 6205-2RS", "4", "10.31", "41.24"),
                       *_row(0.26, desc, "1", "4,250.00", "4,250.00"))  # fmt: skip
        assert _read(words) == [lines[0], (desc, 1.0, 4250.0, 4250.0)], desc


# Carried rows in yet other words ("Report antérieur", "Report cumul", "Suite 2/3", OCR's "Continued from Page1"):
# no list of words is ever whole, but a carried row prints the sum of the lines read before it.
SUMMED = ("Report antérieur", "Report du mois précédent", "Report cumul", "Report HT", "Report de la page1",
          "Continued from Page1", "Continued from preceding", "Continued 1/2", "Continued items", "Suite 2/3",
          "Suite T.S.V.P.")  # fmt: skip


def _on_page(n: int, words: list[Word]) -> PageLayout:
    words = [Word(w.text, Box(n, w.box.x0, w.box.y0, w.box.x1, w.box.y1), w.conf, w.source) for w in words]
    return PageLayout(n, 612, 792, words, layout.group_lines(words, n))


def test_a_carried_row_printing_the_sum_of_the_lines_read_before_it_is_no_line_whatever_its_words():
    """A row starting with "Report", "Suite" or "Continued" whose quantity and price make its amount, the amount the
    sum of two or more lines read before it (at its page's foot, or at the top of the next page: 1 x the sum, or the
    hours carried at the one rate), is a carried row, not a line: its sum counted twice (B-3863). Months of rent of
    one amount are lines still."""
    hours = [("Field inspection", 16.0, 125.0, 2000.0), ("Drafting and review", 24.0, 125.0, 3000.0)]
    rows = [*_row(0.24, "Field inspection", "16", "125.00", "2,000.00"),
            *_row(0.26, "Drafting and review", "24", "125.00", "3,000.00")]  # fmt: skip
    for label in SUMMED:
        for qty, price in (("1", "5,000.00"), ("40", "125.00")):
            foot = _words(*HEADINGS, *rows, *_row(0.28, label, qty, price, "5,000.00"))
            assert _read(foot) == hours, (label, qty)
            top = _words(*HEADINGS, *_row(0.22, label, qty, price, "5,000.00"),
                         *_row(0.24, "Site visit", "1", "640.00", "640.00"))  # fmt: skip
            two = DocLayout([_on_page(1, _words(*HEADINGS, *rows)), _on_page(2, top)], "text")
            read = [(li.description, li.quantity, li.unit_price, li.amount) for li in read_line_items(two)]
            assert read == [*hours, ("Site visit", 1.0, 640.0, 640.0)], (label, qty)
    rent = [(f"Suite 210 base rent - {month}", 1.0, 4250.0, 4250.0) for month in ("April", "May", "June")]
    words = _words(*HEADINGS, *(cell for i, line in enumerate(rent)
                                for cell in _row(0.24 + 0.02 * i, line[0], "1", "4,250.00", "4,250.00")))  # fmt: skip
    assert _read(words) == rent


# A table whose column headings the reader doesn't know (German: "Bezeichnung", "Menge", "Einzelpreis", "Betrag"),
# found by the table finder, with the invoice's totals inside the box found: rows read by their amount column.
FOREIGN = [("Bezeichnung", 0.10, 0.20, 0.30), ("Menge", 0.50, 0.55, 0.30), ("Einzelpreis", 0.62, 0.72, 0.30),
           ("Betrag", 0.84, 0.90, 0.30),
           ("Trennblätter A4", 0.10, 0.22, 0.33), ("20", 0.53, 0.55, 0.33), ("9,90", 0.68, 0.72, 0.33),
           ("198,00", 0.85, 0.90, 0.33),
           ("Joghurt Banane", 0.10, 0.22, 0.36), ("50", 0.53, 0.55, 0.36), ("5,50", 0.68, 0.72, 0.36),
           ("275,00", 0.85, 0.90, 0.36)]  # fmt: skip
TOTALS_DE = [("Umsatzsteuer 7 %", 0.50, 0.65, 0.40), ("19,25", 0.86, 0.90, 0.40),
             ("Umsatzsteuer 19 %", 0.50, 0.65, 0.43), ("37,62", 0.86, 0.90, 0.43),
             ("Rechnungsbetrag netto", 0.50, 0.70, 0.46), ("473,00", 0.85, 0.90, 0.46),
             ("Bruttosumme", 0.50, 0.62, 0.49), ("529,87", 0.85, 0.90, 0.49)]  # fmt: skip
ITEMS_DE = [("Trennblätter A4", 20.0, 9.9, 198.0), ("Joghurt Banane", 50.0, 5.5, 275.0)]


def _table_rows(cells, box, targets=None) -> list[tuple]:
    doc = _layout(_words(*cells), source="ocr")
    items = read_line_items(doc, {1: [box]}, targets=targets)
    return [(li.description, li.quantity, li.unit_price, li.amount) for li in items]


def test_rows_read_by_their_amounts_end_at_the_row_that_sums_them():
    """With no column headings to go by, the rows of the table found end at the first row that prints the sum of the
    rows above it (a subtotal in a wording the reader doesn't know: "Rechnungsbetrag netto", "Positionssumme"): it,
    the taxes and the totals under it are no lines; nor is a tax's row ("Umsatzsteuer 19 %")."""
    box = Box(1, 0.08, 0.28, 0.92, 0.51)
    assert _table_rows([*FOREIGN, *TOTALS_DE], box) == ITEMS_DE
    # A sum in a wording no rule knows ("Warenwert", the goods' value), then a charge and the total.
    unknown = [("Warenwert", 0.50, 0.60, 0.40), ("473,00", 0.85, 0.90, 0.40),
               ("Fracht pauschal", 0.50, 0.65, 0.43), ("12,00", 0.86, 0.90, 0.43),
               ("Endbetrag", 0.50, 0.60, 0.46), ("485,00", 0.85, 0.90, 0.46)]  # fmt: skip
    assert _table_rows([*FOREIGN, *unknown], box) == ITEMS_DE


def test_rows_read_by_their_amounts_are_kept_only_when_they_add_up():
    """Rows read by their amounts alone are a guess: kept when they add up to a sum printed under them or to the
    invoice's subtotal, else none (a wrong line is worse than a missing one). The totals' block read alone (a
    table of label and amount) is no line table."""
    box = Box(1, 0.08, 0.28, 0.92, 0.38)  # the box ends above the totals
    assert _table_rows(FOREIGN, box) == []  # nothing to say they add up
    assert _table_rows(FOREIGN, box, targets=[473.0]) == ITEMS_DE
    assert _table_rows(FOREIGN, box, targets=[999.0]) == []
    netto = [("Summe netto", 0.50, 0.62, 0.70), ("473,00", 0.85, 0.90, 0.70)]  # printed under the box found
    assert _table_rows([*FOREIGN, *netto], box) == ITEMS_DE
    totals = [("Positionssumme", 0.50, 0.65, 0.40), ("473,00", 0.85, 0.90, 0.40),
              ("Gesamtbetrag der Zuschläge", 0.50, 0.70, 0.43), ("0,00", 0.86, 0.90, 0.43),
              ("Rechnungssumme ohne USt.", 0.50, 0.70, 0.46), ("473,00", 0.85, 0.90, 0.46),
              ("Steuerbetrag", 0.50, 0.62, 0.49), ("56,87", 0.86, 0.90, 0.49),
              ("Bruttosumme", 0.50, 0.62, 0.52), ("529,87", 0.85, 0.90, 0.52)]  # fmt: skip
    assert _table_rows(totals, Box(1, 0.45, 0.37, 0.92, 0.54)) == []


# A till receipt: no column headings, each item's amount at the right with its tax flag ("J"), a product code between.
RECEIPT = [("Walmart Supercentre", 0.37, 0.60, 0.04),
           ("GR MN 6PK", 0.13, 0.29, 0.19), ("085430100956", 0.36, 0.58, 0.19), ("$12.97", 0.66, 0.76, 0.19),
           ("BATH TOWEL", 0.12, 0.30, 0.21), ("002215445066", 0.36, 0.58, 0.21), ("$7.97J", 0.68, 0.79, 0.21),
           ("OPP BT 896400119106", 0.12, 0.58, 0.23), ("$4.00 J", 0.68, 0.79, 0.23),
           ("OPP BT", 0.12, 0.24, 0.25), ("896400119105", 0.36, 0.58, 0.25), ("$4.00J", 0.68, 0.78, 0.25),
           ("COUPON", 0.12, 0.24, 0.27), ("1.00-", 0.70, 0.77, 0.27),
           ("$27.94", 0.66, 0.77, 0.30), ("SUBTOTAL", 0.46, 0.60, 0.302),
           ("GST 5%", 0.42, 0.53, 0.32), ("$1.40", 0.68, 0.77, 0.32),
           ("TOTAL", 0.51, 0.60, 0.34), ("$29.34", 0.66, 0.77, 0.34),
           ("VISA TEND", 0.42, 0.60, 0.36), ("$29.34", 0.66, 0.77, 0.36),
           ("#ITEMS SOLD 4", 0.22, 0.77, 0.40)]  # fmt: skip
RECEIPT_ITEMS = [("GR MN 6PK", 12.97), ("BATH TOWEL", 7.97), ("OPP BT", 4.0), ("OPP BT", 4.0), ("COUPON", -1.0)]


def test_a_receipts_items_are_the_amounts_above_its_subtotal_that_add_up_to_it():
    """A receipt prints no column headings: its items are the amounts in the column right above the subtotal, each
    with the words on its row (the product code left out), read up from the subtotal until they add up to it (a
    coupon taken off too). Kept only when they add up: to the subtotal, or the total less the tax."""
    doc = _layout(_words(*RECEIPT), source="ocr")
    assert read_line_items(doc) == []  # no headings: the reader under the headings reads nothing
    items = listed_items(doc, [27.94])
    assert [(li.description, li.amount) for li in items] == RECEIPT_ITEMS
    assert listed_items(doc, [999.0]) == [] and listed_items(doc, []) == []
    fields = {"subtotal": FieldResult("subtotal", 27.94, 0.9, "likely")}
    chosen, _readings = _page_lines(Path("receipt.png"), doc, fields, [], False)
    assert [(li.description, li.amount) for li in chosen] == RECEIPT_ITEMS


def test_a_bills_totals_above_its_total_are_not_listed_items():
    """Amounts above the total that add up to it but name the bill's totals ("Montant HT", "Remise totale", "TVA"),
    or the subtotal printed once more with no words, are no items."""
    summary = _words(("Montant HT", 0.50, 0.65, 0.60), ("1 000,00", 0.80, 0.90, 0.60),
                     ("TVA 20 %", 0.50, 0.62, 0.62), ("200,00", 0.84, 0.90, 0.62),
                     ("TOTAL", 0.50, 0.58, 0.66), ("1 200,00", 0.80, 0.90, 0.66))  # fmt: skip
    assert listed_items(_layout(summary, source="ocr"), [1200.0]) == []
    again = _words(("1,200.00", 0.80, 0.90, 0.62), ("TOTAL", 0.50, 0.58, 0.66), ("1,200.00", 0.80, 0.90, 0.66))
    assert listed_items(_layout(again, source="ocr"), [1200.0]) == []


def test_net_price_and_net_worth_headings_name_the_price_and_the_amount():
    """ "Net price" is the unit price and "Net worth" the line's amount, its "VAT [%]" set close beside it another
    column, and "No. Description" the description; the "Gross worth" (with VAT) is not the line's amount: the lines
    add up to the subtotal before tax."""
    words = _words(
        ("No. Description", 0.09, 0.23, 0.36), ("Qty", 0.41, 0.44, 0.36), ("UM", 0.47, 0.50, 0.36),
        ("Net price Net worth VAT[%]", 0.54, 0.81, 0.36), ("Gross worth", 0.84, 0.91, 0.36),
        ("1.", 0.10, 0.12, 0.40), ("Marble coffee table", 0.15, 0.35, 0.40), ("5,00", 0.41, 0.44, 0.40),
        ("each", 0.46, 0.50, 0.40), ("271,01", 0.57, 0.62, 0.40), ("1 355,05", 0.65, 0.72, 0.40),
        ("10%", 0.77, 0.81, 0.40), ("1 490,55", 0.84, 0.91, 0.40),
        ("with malachite inlay", 0.15, 0.33, 0.413), ("Home Decor H5372", 0.15, 0.30, 0.426),
        ("2.", 0.10, 0.12, 0.45), ("Black marble top", 0.15, 0.35, 0.45), ("1,00", 0.41, 0.44, 0.45),
        ("each", 0.46, 0.50, 0.45), ("280,50", 0.57, 0.62, 0.45), ("280,50", 0.67, 0.72, 0.45),
        ("10%", 0.77, 0.81, 0.45), ("308,55", 0.86, 0.91, 0.45),
    )  # fmt: skip
    assert [(q, p, a) for _d, q, p, a in _read(words)] == [(5.0, 271.01, 1355.05), (1.0, 280.5, 280.5)]


def test_a_description_wrapped_onto_the_lines_under_its_row_is_read_whole():
    """A long description wraps onto one or two more lines under its row, in the description's column: they are the
    rest of it, not dropped. A line under the table that reaches other columns, or a total, is not."""
    words = _words(*HEADINGS, *_row(0.24, "Marble coffee table", "5", "271.01", "1,355.05"),
                   ("with malachite inlay", 0.10, 0.26, 0.253), ("Home Decor H5372", 0.10, 0.23, 0.266),
                   *_row(0.29, "Black marble top", "1", "280.50", "280.50"),
                   ("Thank you for your business, payment due in 30 days", 0.10, 0.80, 0.303))  # fmt: skip
    assert [d for d, *_ in _read(words)] == ["Marble coffee table with malachite inlay Home Decor H5372",
                                            "Black marble top"]  # fmt: skip


def test_a_summary_row_with_no_words_under_the_lines_is_no_line():
    """Under the lines, a summary row with no words prints the rate, the lines' sum, the tax and the gross ("10%
    1 635,55 163,56 1 799,11"): it prints the sum of the rows above it, so it is no line."""
    words = _words(*HEADINGS, *_row(0.24, "Marble coffee table", "5", "271.01", "1,355.05"),
                   *_row(0.27, "Black marble top", "1", "280.50", "280.50"),
                   ("10%", 0.50, 0.53, 0.31), ("1,635.55", 0.62, 0.70, 0.31), ("163.56", 0.74, 0.80, 0.31),
                   ("1,799.11", 0.84, 0.90, 0.31))  # fmt: skip
    assert [a for *_r, a in _read(words)] == [1355.05, 280.5]
    # A balance brought forward whose label OCR lost, at the top of the next page's rows: dropped, the lines after it
    # kept.
    words = _words(*HEADINGS, *_row(0.24, "Marble coffee table", "5", "271.01", "1,355.05"),
                   *_row(0.27, "Black marble top", "1", "280.50", "280.50"), ("1,635.55", 0.82, 0.90, 0.30),
                   *_row(0.33, "Copy paper", "2", "10.00", "20.00"))  # fmt: skip
    assert [a for *_r, a in _read(words)] == [1355.05, 280.5, 20.0]
    # The subtotal's row whose label OCR lost, then the tax: neither is a line.
    words = _words(*HEADINGS, *_row(0.24, "Marble coffee table", "5", "271.01", "1,355.05"),
                   *_row(0.27, "Black marble top", "1", "280.50", "280.50"), ("1,635.55", 0.82, 0.90, 0.30),
                   ("GST (5%)", 0.10, 0.17, 0.33), ("81.78", 0.86, 0.90, 0.33))  # fmt: skip
    assert [a for *_r, a in _read(words)] == [1355.05, 280.5]


def test_a_scan_tilted_five_degrees_is_straightened():
    """A page scanned 5 degrees off (a hand-fed scanner, a phone held askew) is a tilt to straighten, not a turn: at
    5 degrees a row's description sits more than three rows above or below its amount at the other end of the table.
    A page turned a quarter (text running down the page) is not straightened."""
    import math

    from ap_coder.capture.layout import _skew

    slope = math.tan(math.radians(5))
    lines = [([[0, 100 + 40 * i], [400, 100 + 40 * i + 400 * slope], [400, 120 + 40 * i + 400 * slope],
               [0, 120 + 40 * i]], "some text here", 0.9) for i in range(8)]  # fmt: skip
    assert abs(_skew(lines, 1000, 1300) - slope * 1000 / 1300) < 1e-6
    turned = [([[0, 0], [100, 50], [100, 70], [0, 20]], "sideways text", 0.9)] * 8
    assert _skew(turned, 1000, 1300) == 0.0


def test_a_discount_printed_without_its_sign_is_taken_off_when_that_adds_up():
    """ "Discount 5%  2,689.02" with its minus lost (OCR, or printed in a column of its own): taken off, when the
    lines then add up to the subtotal; left as printed otherwise."""
    from ap_coder.capture import _discounts_taken_off
    from ap_coder.capture.types import LineReading

    lines = [LineReading("Bolts", 2.0, 50.0, 100.0), LineReading("Nuts", 5.0, 10.0, 50.0),
             LineReading("Discount 5%", None, None, 7.5)]  # fmt: skip
    assert [li.amount for li in _discounts_taken_off(lines, [142.5])] == [100.0, 50.0, -7.5]
    assert [li.amount for li in _discounts_taken_off(lines, [157.5])] == [100.0, 50.0, 7.5]  # it adds up as printed
    assert [li.amount for li in _discounts_taken_off(lines, [999.0])] == [100.0, 50.0, 7.5]


def test_a_table_with_no_amount_printed_as_money_is_no_line_table():
    """Rows whose "amounts" are none of them printed as money ("774320", "-9692": a customer number and a phone
    number under headings read off a page upside down) are no line items, unless they add up to the subtotal."""
    words = _words(*HEADINGS, ("Cust. ID: Billed To", 0.10, 0.30, 0.24), ("774320", 0.85, 0.90, 0.24),
                   ("Ordered: www.liberty.com", 0.10, 0.34, 0.27), ("-9692", 0.86, 0.90, 0.27))  # fmt: skip
    assert _read(words) == []
    doc = _layout(words)
    assert len(read_line_items(doc, {1: [Box(1, 0.05, 0.15, 0.95, 0.30)]}, targets=[764628.0])) == 2


def _summary(rows: list[tuple[str, str, str, str]], total: str) -> list[Word]:
    cells = [("Summary of charges", 0.10, 0.35, 0.29),
             ("Subtotal", 0.44, 0.50, 0.37), ("GST", 0.57, 0.59, 0.37), ("HST", 0.62, 0.65, 0.37),
             ("PST/QST", 0.75, 0.80, 0.37), ("Total", 0.88, 0.92, 0.37)]  # fmt: skip
    for k, (desc, sub, tax, tot) in enumerate(rows):
        y = 0.39 + 0.016 * k
        cells += [(desc, 0.10, 0.10 + 0.007 * len(desc), y), (sub, 0.50 - 0.007 * len(sub), 0.50, y),
                  (tot, 0.92 - 0.007 * len(tot), 0.92, y)]  # fmt: skip
        if tax:
            cells.append((tax, 0.59 - 0.007 * len(tax), 0.59, y))
    y = 0.39 + 0.016 * (len(rows) + 5)
    cells += [(total, 0.50 - 0.007 * len(total), 0.50, y), ("$ " + total, 0.86, 0.92, y)]
    return _words(*cells)


def test_a_summary_of_charges_reads_each_service_before_tax():
    """Canada Post's "Summary of charges": no heading over the services, the columns headed Subtotal, GST, HST,
    PST/QST and Total. Each service is a line at its amount before tax (the Subtotal column), checked against the
    subtotal printed under the column."""
    rows = [("Parcels", "97.98", "", "97.98"), ("Commercial/Smartmail Marketing", "216.90", "", "216.90"),
            ("Specialized services", "1,240.00", "", "1,240.00"), ("Shipments", "168.13", "8.41", "176.54"),
            ("Adjustments", "-50.00", "", "-50.00")]  # fmt: skip
    assert [(d, a) for d, _q, _p, a in _read(_summary(rows, "1,673.01"))] == [
        ("Parcels", 97.98), ("Commercial/Smartmail Marketing", 216.9), ("Specialized services", 1240.0),
        ("Shipments", 168.13), ("Adjustments", -50.0)]  # fmt: skip
    assert _read(_summary(rows, "1,999.99")) == []  # they don't add up to the subtotal printed: none
    total_row = [*_summary(rows, "1,673.01"), *_words(("Total", 0.10, 0.14, 0.39 + 0.016 * 10))]
    assert len(_read(total_row)) == 5  # the total row labelled "Total" ends them too


def test_rows_read_by_their_amounts_in_a_table_found_cut_short_are_no_lines():
    """The table found stops short of the rows' last amounts (a summary of charges whose total column was left out):
    the rows' last amounts in the box are a tax's, even when their sum is printed (the tax's total under them)."""
    cells = [("Colis", 0.10, 0.14, 0.39), ("72,05", 0.46, 0.50, 0.39), ("3,60", 0.56, 0.59, 0.39),
             ("75,65", 0.87, 0.91, 0.39),
             ("Envois", 0.10, 0.15, 0.41), ("168,13", 0.46, 0.50, 0.41), ("8,41", 0.56, 0.59, 0.41),
             ("176,54", 0.87, 0.91, 0.41),
             ("12,01", 0.55, 0.59, 0.46)]  # fmt: skip
    assert _table_rows(cells, Box(1, 0.08, 0.37, 0.62, 0.43)) == []


def test_a_subtotal_row_under_a_label_the_reader_doesnt_know_ends_the_lines():
    """ "Montant HT 1 635,55" under the lines (a French subtotal's wording no totals' label knows), then the discount
    and the tax: the row that names a total and prints the lines' sum ends them. A row with no words and nothing to
    pay ("0.00") is no line."""
    words = _words(*HEADINGS, *_row(0.24, "Marble coffee table", "5", "271.01", "1,355.05"),
                   *_row(0.27, "Black marble top", "1", "280.50", "280.50"),
                   ("Montant HT", 0.10, 0.20, 0.30), ("1,635.55", 0.84, 0.90, 0.30),
                   ("Remise totale", 0.10, 0.22, 0.33), ("81.78", 0.86, 0.90, 0.33),
                   ("TVA", 0.10, 0.13, 0.36), ("310.75", 0.85, 0.90, 0.36))  # fmt: skip
    assert [a for *_r, a in _read(words)] == [1355.05, 280.5]
    zero = _words(*HEADINGS, *_row(0.24, "Consulting", "2", "50.00", "100.00"), ("0.00", 0.86, 0.90, 0.27))
    assert [a for *_r, a in _read(zero)] == [100.0]


def test_an_amount_run_together_with_the_vat_rate_beside_it_is_read_under_its_heading():
    """OCR ran "Amount VAT" (two headings) and each row's "100.00 20.00" (the amount and the VAT rate) together: the
    amount is the one under "Amount", not the rate."""
    words = _words(
        ("Description", 0.36, 0.42, 0.39), ("Qty", 0.52, 0.55, 0.39), ("Amount VAT", 0.606, 0.74, 0.39),
        ("Wood Pallet", 0.28, 0.37, 0.44), ("1", 0.54, 0.55, 0.44), ("100.00 20.00", 0.618, 0.74, 0.44),
        ("Steel rods", 0.28, 0.36, 0.46), ("2", 0.54, 0.55, 0.46), ("50.00 20.00", 0.619, 0.74, 0.46),
    )  # fmt: skip
    assert [a for *_r, a in _read(words)] == [100.0, 50.0]


def _numbered(y: float, number: str, desc: str, qty: str, price: str, amount: str, number_y: float | None = None):
    """A row of a table with a "#" column: its number under the "#", then ``_row``'s cells further right."""
    cells = [(text, x0 + 0.04, x1 + 0.04, cy) if x0 == 0.10 else (text, x0, x1, cy)
             for text, x0, x1, cy in _row(y, desc, qty, price, amount)]  # fmt: skip
    return [(number, 0.10, 0.10 + 0.008 * len(number), y if number_y is None else number_y), *cells]


NUMBERED_HEADINGS = (("#", 0.10, 0.108, 0.20), ("Description", 0.14, 0.24, 0.20), *HEADINGS[1:])


def test_a_row_number_under_its_own_heading_is_no_part_of_the_description():
    """A table with a "#" column and one row read "1 Copy paper, letter" (B-2095): the row's number was taken for
    the start of the description, and only two rows or more, each starting with its own number, lost it. OCR sets
    the number a hair lower than the row, so it came last ("Copy paper, letter 1"), in a table of any length."""
    one = _words(*NUMBERED_HEADINGS, *_numbered(0.24, "1", "Copy paper, letter", "40", "52.00", "2,080.00"))
    assert _read(one) == [("Copy paper, letter", 40.0, 52.0, 2080.0)]
    for heading in ("No.", "Pos", "N°"):
        named = _words((heading, 0.10, 0.12, 0.20), *NUMBERED_HEADINGS[1:],
                       *_numbered(0.24, "1", "Copy paper, letter", "40", "52.00", "2,080.00"))  # fmt: skip
        assert _read(named) == [("Copy paper, letter", 40.0, 52.0, 2080.0)], heading
    lower = _words(*NUMBERED_HEADINGS,
                   *_numbered(0.24, "1", "Copy paper, letter", "40", "52.00", "2,080.00", number_y=0.244),
                   *_numbered(0.27, "2", "Toner cartridges", "2", "89.00", "178.00", number_y=0.274))  # fmt: skip
    assert [d for d, *_r in _read(lower)] == ["Copy paper, letter", "Toner cartridges"]
    # The number set close to the description reads as one cell with it ("1 Copy paper", under "# Description").
    close = _words(("# Description", 0.10, 0.204, 0.20), *HEADINGS[1:],
                   ("7 Copy paper, letter", 0.10, 0.26, 0.24), ("40", 0.56, 0.576, 0.24), ("52.00", 0.70, 0.74, 0.24),
                   ("2,080.00", 0.836, 0.90, 0.24))  # fmt: skip
    assert _read(close) == [("Copy paper, letter", 40.0, 52.0, 2080.0)]


def test_a_number_that_starts_a_description_is_kept_where_no_row_number_is_printed():
    """ "6 Dell monitors" on its own is a description, with no "#" column; with one, a description that starts with
    a number keeps it ("1 year licence", row 3), and a description that is a number alone stays one."""
    plain = _words(*HEADINGS, *_row(0.24, "6 Dell monitors", "6", "200.00", "1,200.00"))
    assert _read(plain) == [("6 Dell monitors", 6.0, 200.0, 1200.0)]
    part = _words(*HEADINGS, ("4021", 0.10, 0.132, 0.24), ("2", 0.56, 0.568, 0.24), ("50.00", 0.70, 0.74, 0.24),
                  ("100.00", 0.852, 0.90, 0.24))  # fmt: skip
    assert _read(part) == [("4021", 2.0, 50.0, 100.0)]
    licence = _words(*NUMBERED_HEADINGS, *_numbered(0.24, "3", "1 year licence", "1", "900.00", "900.00"))
    assert _read(licence) == [("1 year licence", 1.0, 900.0, 900.0)]
    unnumbered = _words(*NUMBERED_HEADINGS, *_numbered(0.24, "", "1 year licence", "1", "900.00", "900.00")[1:])
    assert _read(unnumbered) == [("1 year licence", 1.0, 900.0, 900.0)]


def test_an_item_whose_description_starts_with_a_totals_word_is_a_line():
    """B-2538: "Total Station survey rental | 2 | 250.00 | 500.00" ended the table there (its first word a total's
    label), so its lines and those under it were dropped; a totals row under the lines still ends them. A row named
    "Subtotal ..." is still left out as a page's subtotal, but no longer drops the lines under it."""
    items = [("Widget", "1", "100.00", "100.00"), ("Gadget", "1", "50.00", "50.00"), ("Bracket", "2", "25.00", "50.00")]
    for named in ("Total Station survey rental", "Subtotal Systems licence", "Amount Due collections software"):
        for at in (0, 1, 3):
            rows = [*items[:at], (named, "2", "250.00", "500.00"), *items[at:]]
            cells = [c for i, r in enumerate(rows) for c in _row(0.24 + 0.03 * i, *r)]
            totals = [("Total hours", 0.10, 0.20, 0.40), ("4", 0.56, 0.568, 0.40), ("700.00", 0.85, 0.90, 0.40),
                      ("Subtotal", 0.60, 0.68, 0.43), ("700.00", 0.85, 0.90, 0.43)]  # fmt: skip
            got = [a for *_r, a in _read(_words(*HEADINGS, *cells, *totals))]
            want = [float(r[3]) for r in (items if named.startswith("Subtotal") else rows)]
            assert got == want, (named, at, got)


def test_a_totals_row_with_a_quantity_or_three_figures_still_ends_the_lines():
    """B-2538: a totals row named with more words and two figures or more beside it ("Total Units | 4 |
    200.00", "Total Current Charges | 200.00 | 10.00 | 210.00") read as one more line, the table's total again. An
    item named with a total's word is priced as the lines are: its quantity times its price is its amount."""
    items = [("Widget", "1", "100.00", "100.00"), ("Gadget", "1", "50.00", "50.00"), ("Bracket", "2", "25.00", "50.00")]
    cells = [c for i, r in enumerate(items) for c in _row(0.24 + 0.03 * i, *r)]
    rows = {"Total Units": [("4", 0.56, 0.58), ("200.00", 0.84, 0.90)],
            "Total pieces": [("4", 0.56, 0.58), ("200.00", 0.84, 0.90)],
            "Total Services Rendered": [("4", 0.56, 0.58), ("35.00", 0.70, 0.76), ("200.00", 0.84, 0.90)],
            "Total Current Charges": [("200.00", 0.60, 0.66), ("10.00", 0.70, 0.76), ("210.00", 0.84, 0.90)],
            }  # fmt: skip
    for label, figures in rows.items():
        totals = [(label, 0.10, 0.10 + 0.008 * len(label), 0.36), *((t, a, b, 0.36) for t, a, b in figures)]
        got = [a for *_r, a in _read(_words(*HEADINGS, *cells, *totals))]
        assert got == [100.0, 50.0, 50.0], (label, got)
