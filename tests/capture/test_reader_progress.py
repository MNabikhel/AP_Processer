"""A progress billing read off its page (``capture.reader.progress``, D-273): the work this period, before and to date,
the holdback and its percent, the taxes and the amount due, by their labels on each row of the page; a holdback
release; and an invoice that is none."""

import pytest

from ap_coder.capture import build_layout
from ap_coder.capture.reader.progress import billed_totals, layout_rows, read_progress
from tests.pdfs import text_pdf

HEAD = [(50, 60, "Westmeadow Building Services Inc."), (400, 60, "INVOICE"), (400, 76, "Invoice No: WBS-P-0102"),
        (400, 92, "Date: 2026-10-31"), (400, 108, "PO Number: 41201")]  # fmt: skip


def _rows(tmp_path, rows, name="p.pdf"):
    """``rows`` ((label, amount), or a line of text) printed under the head, each label at the left and its amount
    far to its right, as the page's rows read them."""
    items = list(HEAD)
    for n, row in enumerate(rows):
        y = 200 + 16 * n
        items += [(50, y, row[0]), (480, y, row[1])] if isinstance(row, tuple) else [(50, y, row)]
    return layout_rows(build_layout(text_pdf(tmp_path, items, name=name)))


APPLICATION = [("1. Original contract sum", "250,000.00"), ("2. Net change by change orders", "0.00"),
               ("3. Contract sum to date", "250,000.00"), ("4. Total completed to date", "120,000.00"),
               ("5. Less previous applications", "45,000.00"), ("6. Work completed this period", "75,000.00"),
               ("7. Less holdback 10%", "(7,500.00)"), ("8. Net amount this period", "67,500.00"),
               ("9. GST 5% on 75,000.00", "3,750.00"), ("10. Current payment due", "71,250.00")]  # fmt: skip


def test_an_application_for_payment_is_read_line_by_line(tmp_path):
    """A G702-style application: its numbered lines; the contract sum to date is no work to date, the net amount this
    period no work this period. It adds up: 75,000.00 - 7,500.00 + 3,750.00 = 71,250.00, and 120,000.00 - 45,000.00
    is the work this period."""
    read = read_progress(_rows(tmp_path, ["Application for Payment No. 2", *APPLICATION]))
    assert read == {"this_period": 75000.0, "previous": 45000.0, "to_date": 120000.0, "holdback": 7500.0,
                    "holdback_rate": 10.0, "taxes": {"GST": 3750.0}, "amount_due": 71250.0, "release": False,
                    "adds_up": True}  # fmt: skip


def test_a_progress_invoice_with_less_holdback_under_its_subtotal_is_read(tmp_path):
    """The simple Canadian progress invoice: a line table, then "Subtotal", "Less holdback 10%", the HST on the work
    and the amount due; what was billed before and to date printed above the table."""
    rows = [
        ("Billed to date", "200,000.00"),
        ("Previously billed", "120,000.00"),
        "Description",
        ("Mechanical rough-in - work this period", "80,000.00"),
        ("Subtotal", "80,000.00"),
        ("Less holdback 10%", "(8,000.00)"),
        ("HST 13% on 80,000.00", "10,400.00"),
        ("Amount due", "82,400.00"),
    ]
    read = read_progress(_rows(tmp_path, rows))
    assert (read["this_period"], read["previous"], read["to_date"], read["holdback"], read["holdback_rate"],
            read["taxes"], read["amount_due"], read["adds_up"]) == (80000.0, 120000.0, 200000.0, 8000.0, 10.0,
                                                                    {"HST": 10400.0}, 82400.0, True)  # fmt: skip


@pytest.mark.parametrize("label", ["Less holdback 10%", "Holdback (10%)", "Less: Holdback (10%)", "Less 10% holdback",
                                   "Retainage (10% of completed work)", "Less retainage 10%", "Retention 10%",
                                   "Moins retenue 10 %", "Retenue de garantie 10 %"])  # fmt: skip
def test_a_holdback_is_read_by_any_of_its_labels(label):
    read = read_progress(["Subtotal   1,000.00", f"{label}   (100.00)", "GST 5%   50.00", "Amount due   950.00"])
    assert (read["holdback"], read["holdback_rate"], read["adds_up"]) == (100.0, 10.0, True), label


def test_the_gst_on_the_work_less_the_holdback_adds_up_too():
    """The tax is the invoice's, whatever base it is charged on: 60,000.00 - 6,000.00 + 2,700.00 = 56,700.00."""
    read = read_progress(["Work completed this period   60,000.00", "Less holdback 10%   (6,000.00)",
                          "Net amount this period   54,000.00", "GST 5% on 54,000.00   2,700.00",
                          "Current payment due   56,700.00"])  # fmt: skip
    assert (read["this_period"], read["taxes"], read["amount_due"], read["adds_up"]) == (
        60000.0, {"GST": 2700.0}, 56700.0, True)  # fmt: skip


@pytest.mark.parametrize(
    "holdback",
    ["Lien Holdback 10%", "Less: 10% Statutory Holdback", "Builders Lien Holdback (10%)", "Current Holdback (10%)",
     "Holdback This Period 10%", "Holdback Retained 10%", "Deficiency Holdback 10%", "Less 10% HB"],
)  # fmt: skip
@pytest.mark.parametrize("work", ["Total This Period", "Gross Billing", "Total Current Billing", "Current Work"])
def test_a_billing_is_read_whatever_its_work_and_its_holdback_are_called(tmp_path, work, holdback):
    """B-3919: "Lien holdback 10%" was no holdback, and "Total this period" the invoice's total: the net after the
    holdback was read as a verified subtotal and the work as a verified total, with nothing said."""
    from ap_coder.capture import analyze

    rows = [(work, "$87,145.67"), (holdback, "($8,714.57)"), ("GST 5%", "$4,357.28"), ("Net Amount Due", "$82,788.38")]
    items = list(HEAD)
    for n, (label, amount) in enumerate(rows):
        items += [(330, 300 + 16 * n, label), (480, 300 + 16 * n, amount)]
    fields = analyze(text_pdf(tmp_path, items), tables=False).fields
    assert (fields["subtotal"].value, fields["gst_amount"].value) == (87145.67, 4357.28)
    assert (fields["grand_total"].value, fields["grand_total"].status) == (91502.95, "check")


def test_the_net_after_the_holdback_is_not_the_subtotal(tmp_path):
    """The GST charged on the net, itself printed as "Subtotal": the work this period is the subtotal, for the coding
    too, and the lines are not taken down by the holdback."""
    read = read_progress(["Total This Period   101,400.00", "Current Holdback (10%)   (10,140.00)",
                          "Subtotal   91,260.00", "Add HST 13%   11,863.80",
                          "Total Due This Invoice   103,123.80"])  # fmt: skip
    assert (read["this_period"], read["holdback"], read["taxes"], read["amount_due"], read["adds_up"]) == (
        101400.0, 10140.0, {"HST": 11863.8}, 103123.8, True)  # fmt: skip


@pytest.mark.parametrize("before", ["Less previous certificates for payment", "Less previous payments",
                                    "Less previous applications"])  # fmt: skip
def test_an_application_worked_out_to_date_bills_its_net_and_never_the_work_before(tmp_path, before):
    """B-3920: a G702 that holds back 10% of all the work to date and takes off what was certified before, net of its
    own holdback: 200,000.00 less 20,000.00 less 90,000.00 is the 90,000.00 billed. The work to date less those
    certificates (110,000.00) was taken for the work this period, 10,000.00 more than was done, and coded so."""
    from ap_coder.capture import analyze

    rows = [("1. Contract sum to date", "500,000.00"), ("2. Total completed and stored to date", "200,000.00"),
            ("3. Less holdback 10%", "20,000.00"), ("4. Total earned less holdback", "180,000.00"),
            (f"5. {before}", "90,000.00"), ("6. Net amount this claim", "90,000.00"), ("7. GST 5%", "4,500.00"),
            ("8. Current payment due", "94,500.00")]  # fmt: skip
    assert read_progress(_rows(tmp_path, rows))["adds_up"] is False
    items = list(HEAD)
    for n, (label, amount) in enumerate(rows):
        items += [(50, 200 + 16 * n, label), (480, 200 + 16 * n, amount)]
    fields = analyze(text_pdf(tmp_path, items, name="to_date.pdf"), tables=False).fields
    assert (fields["subtotal"].value, fields["gst_amount"].value) == (90000.0, 4500.0)
    assert (fields["grand_total"].value, fields["grand_total"].status) == (94500.0, "check")


def test_the_contract_and_the_work_to_date_are_never_the_total(tmp_path):
    """B-3921: a holdback release under its contract's figures: "Total contract value" was read as the
    invoice's total."""
    from ap_coder.capture import analyze

    items = list(HEAD)
    for n, (label, amount) in enumerate([("Total contract value", "827,500.00"), ("Total billed to date", "827,500.00"),
                                         ("Holdback retained to date", "82,750.00")]):  # fmt: skip
        items += [(50, 180 + 13 * n, label), (270, 180 + 13 * n, amount)]
    items += [(50, 240, "Description"), (480, 240, "Amount"), (50, 258, "Release of 10% holdback"),
              (480, 258, "82,750.00")]  # fmt: skip
    totals = [("Subtotal", "82,750.00"), ("GST 5%", "4,137.50"), ("Total due", "86,887.50")]
    for n, (label, amount) in enumerate(totals):
        items += [(330, 300 + 16 * n, label), (480, 300 + 16 * n, amount)]
    fields = analyze(text_pdf(tmp_path, items), tables=False).fields
    assert (fields["subtotal"].value, fields["grand_total"].value) == (82750.0, 86887.5)


@pytest.mark.parametrize("words", ["Total due to date", "Total amount this month", "Total earned", "Total this period",
                                   "Total contract price"])  # fmt: skip
@pytest.mark.parametrize("subtotal", [True, False])
def test_a_billings_words_are_the_total_where_the_page_prints_no_other(tmp_path, words, subtotal):
    """B-3935: an ordinary invoice whose only total, under its tax, is called as a claim's work or its contract is: read
    as its total, never as its subtotal, and not lost."""
    from ap_coder.capture import analyze

    rows = [("Subtotal", "1,000.00")] if subtotal else []
    items = list(HEAD)
    for n, (label, amount) in enumerate([*rows, ("GST 5%", "50.00"), (words, "1,050.00")]):
        items += [(330, 300 + 16 * n, label), (480, 300 + 16 * n, amount)]
    fields = analyze(text_pdf(tmp_path, items), tables=False).fields
    assert fields["grand_total"].value == 1050.0
    assert "subtotal" not in fields or fields["subtotal"].value in (None, 1000.0)


def test_an_application_worked_out_to_date_is_read_whatever_its_net_is_called(tmp_path):
    """B-3935: "Amount this certificate" is no label of the net: the work less the certificates and the amount due it
    makes with the tax prove it, and nothing is coded at 0.00."""
    rows = [("Total completed and stored to date", "200,000.00"), ("Less holdback 10%", "20,000.00"),
            ("Total earned less holdback", "180,000.00"), ("Less previous certificates", "90,000.00"),
            ("Amount this certificate", "90,000.00"), ("GST 5%", "4,500.00"),
            ("Current payment due", "94,500.00")]  # fmt: skip
    items = list(HEAD)
    for n, (label, amount) in enumerate(rows):
        items += [(50, 200 + 16 * n, label), (480, 200 + 16 * n, amount)]
    billing = billed_totals(build_layout(text_pdf(tmp_path, items)))
    assert billing == {"subtotal": 90000.0, "taxes": {"GST": 4500.0}, "grand_total": 94500.0}


def test_a_billing_whose_amounts_do_not_add_up_is_read_but_said_so():
    """The work to date less the work before is not the work this period, or the amount due is not the work less the
    holdback plus the tax: read, never used (``adds_up`` False)."""
    wrong_to_date = ["Total completed to date   130,000.00", "Less previous applications   45,000.00",
                     "Work completed this period   75,000.00", "Less holdback 10%   (7,500.00)",
                     "GST 5%   3,750.00", "Current payment due   71,250.00"]  # fmt: skip
    assert read_progress(wrong_to_date)["adds_up"] is False
    assert read_progress(["Subtotal   1,000.00", "Less holdback 10%   (100.00)", "GST 5%   50.00",
                          "Amount due   1,050.00"])["adds_up"] is False  # fmt: skip
    no_due = read_progress(["Subtotal   1,000.00", "Less holdback 10%   (100.00)", "GST 5%   50.00"])
    assert no_due["holdback"] == 100.0 and no_due["adds_up"] is False


def test_a_holdback_under_a_printed_total_is_a_holdback_billing_that_adds_up():
    """B-2492's invoice: "Total 621.50 | Less 10% holdback (100.00) | Balance due 521.50"."""
    read = read_progress(["Subtotal   550.00", "HST 13%   71.50", "Total   621.50", "Less 10% holdback   (100.00)",
                          "Balance Due   521.50"])  # fmt: skip
    assert (read["this_period"], read["holdback"], read["amount_due"], read["adds_up"]) == (550.0, 100.0, 521.5, True)


@pytest.mark.parametrize(
    "line",
    [
        "Holdback release - Phase 1   25,000.00",
        "Release of holdback   25,000.00",
        "10% retainage release   25,000.00",
        "Libération de la retenue   25 000,00",
    ],
)
def test_a_line_billing_a_holdback_held_before_is_a_release(line):
    read = read_progress(["Description   Amount", line, "Subtotal   25,000.00", "GST 5%   1,250.00",
                          "Amount due   26,250.00"])  # fmt: skip
    assert read["release"] is True and read["holdback"] == 0.0, line


def test_an_invoice_that_holds_nothing_back_is_no_progress_billing():
    """A plain invoice; a line item named for a retainage ("Retainage billing - Phase 2", B-2492: no holdback taken
    off); a holdback of nothing; a sentence about the holdback with no amount; and a release spoken of in a sentence,
    with no amount billed for it."""
    plain = ["Consulting services   550.00", "Subtotal   550.00", "HST 13%   71.50", "Total Due   621.50"]
    assert read_progress(plain) is None
    assert read_progress(["Retainage billing - Phase 2   550.00", *plain[1:]]) is None
    assert read_progress([*plain, "Holdback   0.00"]) is None
    assert read_progress([*plain, "Holdback of 10% is payable within 60 days of completion."]) is None
    assert read_progress([*plain, "The holdback release will be invoiced at substantial performance."]) is None


def test_a_scans_tax_rows_with_the_spaces_lost_are_read(tmp_path):
    """B-2890: a scan's OCR runs a tax's name into its rate ("9.GST5%on45,000.00", "HST13%on80,000.00"): each is still
    the billing's tax, so it adds up and its amounts are used (it read no tax, and the billing was coded at nothing)."""
    application = ["4.Totalcompleted todate   45,000.00", "5.Less previous applications   0.00",
                   "6.Workcompleted thisperiod   45,000.00", "7.Lessholdback10%   (4,500.00)",
                   "8.Net amount thisperiod   40,500.00", "9.GST5%on45,000.00   2,250.00",
                   "10.Current payment due   42,750.00"]  # fmt: skip
    read = read_progress(application)
    assert (read["taxes"], read["adds_up"]) == ({"GST": 2250.0}, True)
    invoice = ["Mechanical rough-in-work thisperiod   80,000.00", "Subtotal   80,000.00",
               "Lessholdback 10%   (8,000.00)", "HST13%on80,000.00   10,400.00", "Amountdue   82,400.00"]  # fmt: skip
    read = read_progress(invoice)
    assert (read["taxes"], read["amount_due"], read["adds_up"]) == ({"HST": 10400.0}, 82400.0, True)


@pytest.mark.parametrize("words", [("Total this claim", "Holdback - 10%", "Net amount"),
                                   ("Subtotal", "Holdback on this claim", "Subtotal after holdback"),
                                   ("Work this period", "Deficiency holdback", "Subtotal")])  # fmt: skip
def test_what_is_left_after_a_holdback_is_no_sure_subtotal(tmp_path, words):
    """B-4383: a billing whose rows are worded as no reader knows ("Holdback - 10%", "Pay this amount") was not added up
    as a progress billing: the net after its holdback was the subtotal, verified, with only the total to check."""
    from ap_coder.capture import analyze

    work, held, net = words
    rows = [(work, "94,968.58"), (held, "-9,496.86"), (net, "85,471.72"), ("GST 5%", "4,273.59"),
            ("Pay this amount", "89,745.31")]  # fmt: skip
    items = [*HEAD, *((330, 300 + 16 * n, a) for n, (a, _) in enumerate(rows)),
             *((480, 300 + 16 * n, b) for n, (_, b) in enumerate(rows))]  # fmt: skip
    read = analyze(text_pdf(tmp_path, items), tables=False).fields
    assert read["subtotal"].value == 94968.58 or read["subtotal"].status == "check"
    assert read["grand_total"].status == "check"


def test_the_total_of_a_billing_holding_back_is_held_for_a_person_to_check(tmp_path):
    """B-2946: an application for payment prints no total before its holdback (its work this period, the holdback,
    the GST, the payment due), so the coding's total, the one before the holdback (D-274), was no value read: nothing
    held it for a person, though B-2492 holds the total of any invoice taking something off before the amount to pay
    (D-47). The capture's total is the one coded, to check, saying why; a total read above a holdback keeps its
    reading, one that holds nothing back stays as it is."""
    from ap_coder.capture import analyze

    taken_off = "something is taken off before the amount to pay (a deposit, a holdback, a commission)"
    items = list(HEAD)
    for n, (label, amount) in enumerate(APPLICATION):
        items += [(50, 200 + 16 * n, label), (480, 200 + 16 * n, amount)]
    total = analyze(text_pdf(tmp_path, items, name="application.pdf"), tables=False).fields["grand_total"]
    assert (total.value, total.status) == (78750.0, "check")
    assert any(r.startswith(taken_off) for r in total.reasons), total.reasons
    printed = [("Subtotal", "550.00"), ("HST 13%", "71.50"), ("Total", "621.50"), ("Less 10% holdback", "(100.00)"),
               ("Balance Due", "521.50")]  # fmt: skip
    items = list(HEAD)
    for n, (label, amount) in enumerate(printed):
        items += [(330, 300 + 16 * n, label), (480, 300 + 16 * n, amount)]
    total = analyze(text_pdf(tmp_path, items, name="printed.pdf"), tables=False).fields["grand_total"]
    assert (total.value, total.status, sum(r.startswith(taken_off) for r in total.reasons)) == (621.5, "check", 1)
    assert total.boxes  # (as read)
    nothing = [("Billed to date", "200,000.00"), ("Previously billed", "120,000.00"), ("Subtotal", "80,000.00"),
               ("HST 13% on 80,000.00", "10,400.00"), ("Amount due", "90,400.00")]  # fmt: skip
    items = list(HEAD)
    for n, (label, amount) in enumerate(nothing):
        items += [(330, 300 + 16 * n, label), (480, 300 + 16 * n, amount)]
    total = analyze(text_pdf(tmp_path, items, name="nothing.pdf"), tables=False).fields["grand_total"]
    assert (total.value, total.status) == (90400.0, "verified") and not any(r.startswith(taken_off)
                                                                           for r in total.reasons)  # fmt: skip
