"""The line tables of a contractor's invoices that are no "Description | Qty | Price | Amount" (``reader.schedule`` and
the sections of ``reader.line_items``): a progress claim's schedule of values, of which only this period's column is
billed, and a time-and-material invoice's labour, equipment and materials, each a table of its own (B-3922)."""

import pymupdf
import pytest

from ap_coder.capture import build_layout
from ap_coder.capture.reader import read_fields, read_line_items
from tests.pdfs import text_pdf

HEAD = [(50, 60, "Tamarack Ridge Drywall Ltd."), (400, 60, "PROGRESS INVOICE"), (400, 76, "Invoice No: 20417"),
        (400, 92, "Date: 2026-10-31")]  # fmt: skip
VALUES = [("Mobilization", 20000.0, 20000.0, 0.0), ("Drywall - levels 1 to 3", 150000.0, 45000.0, 30000.0),
          ("Taping and finishing", 60000.0, 0.0, 12000.0),
          ("CO #2 - extra bracing", 4500.75, 0.0, 4500.75)]  # fmt: skip


def _money(value):
    return f"{value:,.2f}"


def _against(edge, text):
    """Where ``text`` starts to end at ``edge``, its column's right edge."""
    return edge - pymupdf.get_text_length(text, fontsize=9)


def _claim(columns, *, total_row=True, page_two=False):
    """A claim printing ``VALUES`` under ``columns`` ((heading's lines, what the column holds)), then its totals."""
    edges = [300 + 90 * k for k in range(len(columns))]
    items = [(50, 200, "Description of work")]
    items += [(_against(edge, part), 190 + 12 * n, part)
              for edge, (heading, _) in zip(edges, columns, strict=True) for n, part in enumerate(heading)]  # fmt: skip
    held = [{"contract": c, "previous": p, "this": t, "to_date": p + t, "balance": c - p - t} for _d, c, p, t in VALUES]
    rows = [(d, row) for (d, *_), row in zip(VALUES, held, strict=True)]
    if total_row:
        rows.append(("Total", {name: sum(row[name] for row in held) for name in held[0]}))
    for n, (description, row) in enumerate(rows):
        y = 222 + 16 * n
        items += [(50, y, description)]
        items += [(_against(edge, _money(row[name])), y, _money(row[name]))
                  for edge, (_, name) in zip(edges, columns, strict=True) if row[name]]  # fmt: skip
    for n, (label, amount) in enumerate([("Total this period", 46500.75), ("Less 10% lien holdback", -4650.08),
                                         ("Net claim", 41850.67), ("HST 13%", 5440.59),
                                         ("Total due", 47291.26)]):  # fmt: skip
        items += [(320, 330 + 16 * n, label), (500, 330 + 16 * n, _money(amount))]
    return items


BILLED = [("Drywall - levels 1 to 3", 30000.0), ("Taping and finishing", 12000.0), ("CO #2 - extra bracing", 4500.75)]


@pytest.mark.parametrize("total_row", [True, False])
@pytest.mark.parametrize(
    "columns",
    [
        [(("Contract", "value"), "contract"), (("Previously", "billed"), "previous"), (("This", "period"), "this"),
         (("Total", "to date"), "to_date")],
        [(("Budget",), "contract"), (("This claim",), "this"), (("Previous",), "previous"),
         (("Completed", "to date"), "to_date")],
        [(("Scheduled", "value"), "contract"), (("To date",), "to_date"), (("Prior",), "previous"),
         (("Current", "billing"), "this")],
    ],
)  # fmt: skip
def test_a_schedule_of_values_gives_the_lines_of_this_period_only(tmp_path, columns, total_row):
    """Each row billing something this period, at that column's amount: never the contract's, the work's to date (the
    "Total to date" column was read as the lines' amounts), nor a row billed whole before."""
    items = [*HEAD, *_claim(columns, total_row=total_row)]
    lines = read_line_items(build_layout(text_pdf(tmp_path, items, size=9)))
    assert [(li.description, li.amount) for li in lines] == BILLED


def test_a_schedule_whose_figures_do_not_add_up_is_not_read_as_one(tmp_path):
    """No total row, no subtotal of this period's column and no work to date to prove it: no lines are made up."""
    columns = [(("Contract", "value"), "contract"), (("This", "period"), "this"), (("Previous",), "previous")]
    items = [(x, y, "999.99" if text == "46,500.75" else text) for x, y, text in _claim(columns, total_row=False)]
    from ap_coder.capture.reader.schedule import schedule_lines

    assert schedule_lines(build_layout(text_pdf(tmp_path, [*HEAD, *items], size=9))) == []


CLAIM = [
    (("Contract",), "contract"),
    (("Previous",), "previous"),
    (("This period",), "this"),
    (("To date",), "to_date"),
]


def _rows(rows, top, page=1):
    """A schedule's rows under its headings, from ``top``: ((description, contract, before, this period), ...)."""
    items = [(50, top, "Description", 9, page)]
    items += [(_against(300 + 90 * k, h[0]), top, h[0], 9, page) for k, (h, _) in enumerate(CLAIM)]
    for n, (description, *cells) in enumerate(rows, 1):
        items.append((50, top + 16 * n, description, 9, page))
        for k, value in enumerate([*cells, cells[1] + cells[2]] if cells else []):
            items.append((_against(300 + 90 * k, _money(value)), top + 16 * n, _money(value), 9, page))
    return items


def _totals(work, top, page=1):
    held, tax = round(work * 0.1, 2), round(work * 0.05, 2)
    rows = [("Subtotal", work), ("GST 5%", tax), ("Total", work + tax), ("Less holdback 10%", -held),
            ("Amount due", work + tax - held)]  # fmt: skip
    return [item for n, (label, amount) in enumerate(rows) for item in
            ((320, top + 16 * n, label, 9, page), (500, top + 16 * n, _money(amount), 9, page))]  # fmt: skip


DIVISIONS = [("Division A",), ("Forming", 9000.0, 1000.0, 2000.0), ("Rebar", 8000.0, 500.0, 1500.0),
             ("Subtotal", 17000.0, 1500.0, 3500.0), ("Division B",), ("Excavation", 7000.0, 0.0, 4000.0),
             ("Backfill", 6000.0, 0.0, 700.0), ("Subtotal", 13000.0, 0.0, 4700.0)]  # fmt: skip
WORK = [("Forming", 2000.0), ("Rebar", 1500.0), ("Excavation", 4000.0), ("Backfill", 700.0)]


@pytest.mark.parametrize("grand", [True, False])
def test_a_schedule_with_a_subtotal_for_each_division_is_read_whole(tmp_path, grand):
    """B-3934: the first division's subtotal was taken for the table's total: its rows alone were the lines."""
    rows = [*DIVISIONS, *([("Total", 30000.0, 1500.0, 8200.0)] if grand else [])]
    lines = read_line_items(build_layout(text_pdf(tmp_path, [*HEAD, *_rows(rows, 180), *_totals(8200.0, 400)])))
    assert [(li.description, li.amount) for li in lines] == WORK


@pytest.mark.parametrize("page_total", [True, False])
def test_a_schedule_over_two_pages_is_read_whole(tmp_path, page_total):
    """B-3934: the first page's rows alone were the lines, proven by the page's total or by their own work to date."""
    first, second = [DIVISIONS[1], DIVISIONS[2]], [DIVISIONS[5], DIVISIONS[6]]
    if page_total:
        first, second = (
            [*first, ("Page total", 17000.0, 1500.0, 3500.0)],
            [*second, ("Page total", 13000.0, 0.0, 4700.0)],
        )
    items = [
        *HEAD,
        *_rows(first, 180),
        *_rows([*second, ("Total", 30000.0, 1500.0, 8200.0)], 60, 2),
        *_totals(8200.0, 400, 2),
    ]
    lines = read_line_items(build_layout(text_pdf(tmp_path, items, pages=2)))
    assert [(li.description, li.amount) for li in lines] == WORK


def test_a_schedule_that_is_not_all_the_invoice_bills_is_not_its_lines(tmp_path):
    """B-3934: extras billed under the table: its own total proves its rows, not that they are all of the lines."""
    from ap_coder.capture.reader.schedule import schedule_lines

    rows = [DIVISIONS[1], DIVISIONS[2], ("Total", 17000.0, 1500.0, 3500.0)]
    items = [*HEAD, *_rows(rows, 180), (50, 300, "Extra: winter heat"), (500, 300, "800.00"), *_totals(4300.0, 400)]
    assert schedule_lines(build_layout(text_pdf(tmp_path, items, size=9))) == []


def test_a_contracts_status_under_the_invoices_lines_does_not_replace_them(tmp_path):
    """B-3934: the contract's one row, billing what the three lines above it bill, took their place."""
    items = [*HEAD, (50, 150, "Description"), (500, 150, "Amount")]
    for n, (description, amount) in enumerate(WORK, 1):
        items += [(50, 150 + 16 * n, description), (500, 150 + 16 * n, _money(amount))]
    items += [*_totals(8200.0, 240), *_rows([("Base contract", 30000.0, 1500.0, 8200.0)], 400)]
    lines = read_line_items(build_layout(text_pdf(tmp_path, items, size=9)))
    assert [(li.description, li.amount) for li in lines] == WORK


def test_the_schedule_behind_a_one_line_invoice_does_not_bill_it_twice(tmp_path):
    """Page 1 bills "Progress claim 4 as per attached schedule"; page 2 is the schedule: the invoice's own line."""
    front = [*HEAD, (50, 200, "Description"), (500, 200, "Amount"),
             (50, 222, "Progress claim 4 as per attached schedule"),
             (500, 222, "46,500.75"), (320, 260, "Subtotal"), (500, 260, "46,500.75"), (320, 276, "HST 13%"),
             (500, 276, "6,045.10"), (320, 292, "Total due"), (500, 292, "52,545.85")]  # fmt: skip
    columns = [(("Contract", "value"), "contract"), (("Previous",), "previous"), (("This", "period"), "this"),
               (("Total", "to date"), "to_date")]  # fmt: skip
    behind = [i for i in _claim(columns) if i[1] < 320]
    second = [(x, y, text, 9, 2) for x, y, text in [(50, 60, "SCHEDULE OF VALUES"), *behind]]
    path = text_pdf(tmp_path, [*front, *second], size=9, pages=2)
    lines = read_line_items(build_layout(path))
    assert [(li.description, li.amount) for li in lines] == [("Progress claim 4 as per attached schedule", 46500.75)]


def _sheet(markup=621.38):
    def row(y, *cells):
        return [(x, y, text) for x, text in zip((50, 330, 420, 500), cells, strict=True) if text]

    return [
        *HEAD, (50, 180, "LABOUR"), *row(194, "Classification", "Hours", "Rate", "Amount"),
        *row(210, "Foreman", "8", "95.00", "760.00"), *row(224, "Apprentice", "4.5", "58.00", "261.00"),
        *row(240, "", "", "Total labour", "1,021.00"),
        (50, 262, "MATERIALS"), *row(276, "Description", "Qty", "Rate", "Amount"),
        *row(292, "PVC pipe 4 in.", "40", "14.50", "580.00"),
        *row(306, "Ready mix 25 MPa", "37.5", "95.00", "3,562.50"),
        *row(322, "", "", "Materials subtotal", "4,142.50"),
        *row(344, "Markup on materials 15%", "", "", f"{markup:,.2f}"),
        *row(370, "", "", "Subtotal", "5,784.88"), *row(386, "", "", "GST 5%", "289.24"),
        *row(402, "", "", "Total due", "6,074.12"),
    ]  # fmt: skip


def test_a_time_and_material_invoice_is_read_section_by_section(tmp_path):
    """Labour and materials under headings of their own, each with its total, and the markup under them: one list of
    lines, no section's total among them, and the invoice's subtotal, not the first section's."""
    layout = build_layout(text_pdf(tmp_path, _sheet(), size=9))
    lines = read_line_items(layout)
    assert [(li.description, li.amount) for li in lines] == [
        ("Foreman", 760.0), ("Apprentice", 261.0), ("PVC pipe 4 in.", 580.0), ("Ready mix 25 MPa", 3562.5),
        ("Markup on materials 15%", 621.38)]  # fmt: skip
    assert (lines[0].quantity, lines[0].unit_price) == (8.0, 95.0)
    fields = read_fields(layout)
    assert (fields["subtotal"][0].value, fields["grand_total"][0].value) == (5784.88, 6074.12)


def test_an_accounts_earlier_balance_is_no_line_of_a_sectioned_invoice(tmp_path):
    """An account's summary and its new charges are two tables whose rows add up to the balance due: the earlier balance
    is not billed again as a line."""
    items = [*HEAD, (50, 180, "Description"), (500, 180, "Amount"), (50, 196, "Previous balance"), (500, 196, "215.00"),
             (50, 230, "Description"), (500, 230, "Amount"), (50, 246, "Boom lift rental"), (500, 246, "600.00"),
             (50, 262, "Delivery"), (500, 262, "282.00"), (320, 300, "Total due"), (500, 300, "1,097.00")]  # fmt: skip
    lines = read_line_items(build_layout(text_pdf(tmp_path, items, size=9)))
    assert "Previous balance" not in [li.description for li in lines]


def test_sections_that_do_not_add_up_to_the_subtotal_are_not_joined(tmp_path):
    """A markup the subtotal does not count: the sections prove nothing, and are not read as the invoice's lines."""
    lines = read_line_items(build_layout(text_pdf(tmp_path, _sheet(markup=700.0), size=9)))
    assert "Foreman" not in [li.description for li in lines]
