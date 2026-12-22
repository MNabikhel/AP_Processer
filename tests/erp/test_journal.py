"""The reader of JD Edwards' report R09321 "Transaction Journal" saved as CSV (erp/journal.py).

The journals are written here, in the report's own layout, with invented values: a made-up company, accounts,
suppliers and amounts."""

import calendar
import csv
import dataclasses
import datetime as dt
import io
import json
from decimal import Decimal

import pytest

from ap_coder.erp import journal as jr

COMPANY = "06120"
MAIN, FLOOR, SHORT, EIGHT = "0612038810", "0612038825", "61204", "06120377"  # business units of 10, 5 and 8 digits
TRADE, INTERCO, GST = "2105", "2140", "2310"
OBJECTS = jr.PayableObjects(trade=(TRADE,), intercompany=(INTERCO,))
ACCOUNT_NAMES = {  # object -> the account's name; the report cuts it at 24 characters
    "7410": "Courier & Freight - General",
    "7630": "Legal Fees",
    "7715": "Conferences & Seminars - Staff",
    "1480": "Shared Services Receivable",
    "7905": "Community Sponsorships",
    "7520": "Language Training",
    "7200": "Office Supplies - General",
    "7340": "Computer Equipment under 2500",
    TRADE: "Trade Accounts Payable - Other",
    INTERCO: "Intercompany Payable",
    GST: "GST Clearing Account",
}
PAGE = "page"  # among a voucher's lines: the report starts a new page here

TITLES = [
    ["R09321", *[""] * 7, "NORTHFIELD GROUP OF COMPANIES", *[""] * 9, "9/14/2026", "08:41:07"],
    [*[""] * 8, "Transaction Journal", *[""] * 9, "Page -", "1"],
    ["Company", "", "NORTHFIELD BUILDERS INC."],
    ["Tax ID", "", "700000019RT0001"],
    ["From", "", "", "Thru"],
]
HEADER = [
    ["Document", *[""] * 14, "Address"],
    ["Number", "  Co", " G/L Date", "                       Account Number", "", "", "",
     "               Description", "", "      Debit Amount", "", "     Credit Amount", "",
     "             Remark", "", " Number", "                   Name"],
]  # fmt: skip


def line(account, debit="", credit="", remark="", supplier=True):
    """A voucher's line as the report prints it; ``supplier`` False: the row ends after the remark."""
    return (account, debit, credit, remark, supplier)


def voucher(date, number, name, *lines, doc_type="PV"):
    return {"date": date, "number": number, "name": name, "lines": lines, "doc_type": doc_type}


def vouchers():
    """Seven vouchers, one for each thing the report does."""
    return [
        # two coding lines on two business units, an amount with no leading zero, a date that reads two ways
        voucher("3/7/2025", "300417", "Kestrel Courier & Freight Ltd.",
                line(f"{MAIN}.7410.2260", "118.40", "", "courier Feb"),
                line(f"{FLOOR}.7410.2260", ".26", "", "courier Feb 4th floor"),
                line(f"{MAIN}.{TRADE}", "", "124.59", "courier Feb 4th floor"),
                line(f"{MAIN}.{GST}", "5.93", "", "courier Feb 4th floor")),
        # a name with commas (in quotes), an 8-digit business unit, a subsidiary of letters, a last row that ends
        # before the supplier
        voucher("11/30/2025", "300652", "Hollis, Pryce, Tan & Okafor LLP",
                line(f"{EIGHT}.7630.A14", "2400.00", "", "legal fees file 2291"),
                line(f"{MAIN}.{TRADE}", "", "2520.00", "legal fees file 2291"),
                line(f"{MAIN}.{GST}", "120.00", "", "legal fees file 2291", supplier=False)),
        # a negative voucher: money back from an employee; a 5-digit business unit, an 8-digit subsidiary
        voucher("1/15/2026", "300988", "Okonkwo-Reyes, M.",
                line(f"{SHORT}.7715.00381204", "", "75.00", "refund conference fee"),
                line(f"{MAIN}.{TRADE}", "75.00", "", "refund conference fee")),
        # an affiliate: the payable line is the intercompany one
        voucher("2/2/2026", "301200", "Meridian Holdings (West) Inc.",
                line(f"{MAIN}.1480.6001", "900.00", "", "shared services Jan"),
                line(f"{MAIN}.{INTERCO}", "", "900.00", "shared services Jan")),
        # does not balance: the payable and tax lines have the same amount in both columns
        voucher("2/14/2026", "301355", "Lantern Festival Society",
                line(f"{MAIN}.7905.3300", "500.00", "", "sponsorship table of 8"),
                line(f"{MAIN}.{TRADE}", "525.00", "525.00", "sponsorship table of 8"),
                line(f"{MAIN}.{GST}", "25.00", "25.00", "sponsorship table of 8")),
        # no remarks, no subsidiary, an accented name, and a first row that ends before the supplier
        voucher("12/1/2025", "301478", "École de langues Bélanger",
                line(f"{MAIN}.7520", "310.00", "", "", supplier=False),
                line(f"{MAIN}.{TRADE}", "", "310.00", "")),
        # a new page in the middle of the voucher
        voucher("4/9/2026", "301690", "Tamarack Office Outfitters Corp.",
                line(f"{MAIN}.7200.1105", "61.15", "", "toner 4th floor"),
                PAGE,
                line(f"{EIGHT}.7340.5512", "1289.00", "", "monitor for RJ"),
                line(f"{MAIN}.{TRADE}", "", "1417.66", "monitor for RJ"),
                line(f"{MAIN}.{GST}", "67.51", "", "monitor for RJ")),
    ]  # fmt: skip


def rows_of(found, *, header=True, grand=None):
    """The report's rows: five title rows, the header split over two rows (``header`` False: none), each voucher's
    first row and the rows that continue it, the page header again at ``PAGE``, the company's total row (84 cells)
    and ``Grand Total`` (``grand``: (debit, credit) to print instead of the true ones; False: no total rows)."""
    top = TITLES + (HEADER if header else [])
    rows = [list(row) for row in top]
    debit = credit = Decimal(0)
    for v in found:
        head = [v["doc_type"], COMPANY, v["date"]]
        for item in v["lines"]:
            if item == PAGE:
                rows += [list(row) for row in top]
                continue
            account, dr, cr, remark, supplier = item
            unit, _, rest = account.partition(".")
            name = ACCOUNT_NAMES.get(rest.partition(".")[0], "")[:24]
            row = [*head, f"{unit:>12}.{rest}", "", "", "", name, "", dr, "", cr, "", remark[:30]]
            rows.append(row + (["", v["number"], v["name"].upper()[:26]] if supplier else []))
            head = ["", "", ""]
            debit, credit = debit + Decimal(dr or 0), credit + Decimal(cr or 0)
    if grand is not False:
        debit, credit = grand or (debit, credit)
        rows.append([*[""] * 9, f"{debit:.2f}", "", f"{credit:.2f}", *[""] * 71, "NORTHFIELD BUILDERS INC."])
        rows.append([*[""] * 7, "Grand Total", "", f"{debit:.2f}", "", f"{credit:.2f}"])
    return rows


def as_csv(rows, *, shift=0, delimiter=",", encoding="utf-8-sig"):
    """The rows as the file JD Edwards saves: a byte-order mark, CRLF, quotes only where needed. ``shift``: that
    many empty columns in front of every row."""
    text = io.StringIO()
    csv.writer(text, delimiter=delimiter, lineterminator="\r\n").writerows([""] * shift + row for row in rows)
    return text.getvalue().encode(encoding)


def read(data):
    return jr.read_journal(data, payable_objects=OBJECTS, tax_objects=[GST])


@pytest.fixture(scope="module")
def journal():
    return read(as_csv(rows_of(vouchers())))


def test_the_made_up_file_has_the_reports_layout():
    data = as_csv(rows_of(vouchers()))
    assert data.startswith(b"\xef\xbb\xbfR09321,")
    assert data.count(b"\r\n") == data.count(b"\n") == 36
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    assert {len(row) for row in rows} == {3, 4, 12, 14, 16, 17, 20, 84}
    assert rows[7][:4] == ["PV", COMPANY, "3/7/2025", "  0612038810.7410.2260"]  # row 8: the first data row
    assert rows[8][:3] == ["", "", ""]  # a row that continues the voucher
    assert b'"HOLLIS, PRYCE, TAN & OKAFO"' in data  # the name, cut at 26 characters, in quotes for its commas
    assert rows[-2][83] == "NORTHFIELD BUILDERS INC." and rows[-1][7] == "Grand Total"


def test_a_voucher_is_a_first_row_and_the_rows_that_continue_it(journal):
    assert [v.row for v in journal.vouchers] == [8, 12, 15, 17, 19, 22, 24]  # its id: the row it starts on
    assert [len(v.lines) for v in journal.vouchers] == [4, 3, 2, 2, 3, 2, 4]
    first = journal.vouchers[0]
    assert (first.doc_type, first.company, first.gl_date) == ("PV", COMPANY, "2025-03-07")  # m/d/yyyy: March 7
    assert (first.supplier_number, first.supplier_name) == ("300417", "KESTREL COURIER & FREIGHT")
    assert [line.row for line in first.lines] == [8, 9, 10, 11]
    assert [v.gl_date for v in journal.vouchers[1:]] == [
        "2025-11-30", "2026-01-15", "2026-02-02", "2026-02-14", "2025-12-01", "2026-04-09",
    ]  # fmt: skip


def test_an_account_is_split_into_business_unit_object_and_subsidiary(journal):
    def parts(v, n):
        found = journal.vouchers[v].lines[n]
        return found.account, found.business_unit, found.object, found.subsidiary

    assert parts(0, 0) == ("0612038810.7410.2260", MAIN, "7410", "2260")  # the padding to 12 is gone
    assert parts(1, 0) == ("06120377.7630.A14", EIGHT, "7630", "A14")  # 8 digits; letters
    assert parts(2, 0) == ("61204.7715.00381204", SHORT, "7715", "00381204")  # 5 digits; 8 digits
    assert parts(5, 0) == ("0612038810.7520", MAIN, "7520", "")  # no subsidiary
    assert parts(0, 2) == ("0612038810.2105", MAIN, TRADE, "")


def test_a_line_has_its_amount_remark_description_and_kind(journal):
    first = journal.vouchers[0]
    assert [line.amount for line in first.lines] == [118.40, 0.26, -124.59, 5.93]  # debit - credit; ".26"
    assert [line.kind for line in first.lines] == [jr.CODING, jr.CODING, jr.PAYABLE, jr.TAX]
    assert first.lines[1].remark == "courier Feb 4th floor"
    assert first.lines[0].description == "Courier & Freight - Gene"  # the account's name, 24 characters
    assert journal.vouchers[3].lines[1].kind == jr.PAYABLE  # the intercompany payable line
    assert [line.remark for line in journal.vouchers[5].lines] == ["", ""]  # a voucher with no remarks


def test_gross_and_tax_come_from_the_payable_and_tax_lines(journal):
    assert [(v.gross, v.tax) for v in journal.vouchers] == [
        (124.59, 5.93), (2520.0, 120.0), (-75.0, 0.0), (900.0, 0.0), (0.0, 0.0), (310.0, 0.0), (1417.66, 67.51),
    ]  # fmt: skip
    assert [v.credit for v in journal.vouchers] == [False, False, True, False, False, False, False]
    assert [v.affiliate for v in journal.vouchers] == [False, False, False, True, False, False, False]


def test_a_voucher_that_does_not_balance_is_kept_and_marked(journal):
    assert [v.balanced for v in journal.vouchers] == [True, True, True, True, False, True, True]
    odd = journal.vouchers[4]
    assert odd.both_columns and [v.both_columns for v in journal.vouchers].count(True) == 1
    assert [(line.kind, line.amount) for line in odd.lines] == [
        (jr.CODING, 500.0), (jr.PAYABLE, 0.0), (jr.TAX, 0.0),
    ]  # fmt: skip
    assert (
        "1 voucher where the debits and the credits are not the same amount (kept and marked): "
        "row 19 (301355 LANTERN FESTIVAL SOCIETY)." in journal.notes
    )
    assert (
        "1 voucher with a line that has an amount in both the debit and the credit column (kept and marked): row 19."
        in journal.notes
    )


def test_balanced_means_within_a_cent():
    def balanced(credit):
        one = voucher("5/5/2026", "302001", "Any Supplier", line(f"{MAIN}.7200.1105", "10.00"),
                      line(f"{MAIN}.{TRADE}", "", credit))  # fmt: skip
        return read(as_csv(rows_of([one]))).vouchers[0].balanced

    assert balanced("10.00") and balanced("10.01") and balanced("9.99")
    assert not balanced("10.02") and not balanced("9.98")


def test_the_supplier_comes_from_any_line_of_the_voucher(journal):
    school = journal.vouchers[5]  # its first row ends after the remark; the second voucher's last row does
    assert journal.vouchers[1].supplier_number == "300652"
    assert (school.supplier_number, school.supplier_name) == ("301478", "ÉCOLE DE LANGUES BÉLANGER")
    assert journal.vouchers[1].supplier_name == "HOLLIS, PRYCE, TAN & OKAFO"  # the commas were inside quotes
    assert all(len(v.supplier_name) <= 26 for v in journal.vouchers)


def test_a_page_header_in_the_middle_of_a_voucher_is_skipped(journal):
    last = journal.vouchers[6]
    assert [line.row for line in last.lines] == [24, 32, 33, 34]  # rows 25 to 31 are the next page's header
    assert last.balanced and last.gross == 1417.66
    assert "Skipped: 14 title or page header rows and 2 total rows." in journal.notes


def test_the_totals_and_the_control_total(journal):
    totals = journal.totals
    assert (totals.vouchers, totals.lines, totals.coding, totals.payable, totals.tax) == (7, 20, 9, 7, 4)
    assert (totals.first_date, totals.last_date) == ("2025-03-07", "2026-04-09")
    assert (totals.debit, totals.credit) == (6397.25, 5897.25)  # every line read, both columns of the odd ones
    assert (totals.file_debit, totals.file_credit) == (6397.25, 5897.25)  # the Grand Total row
    assert not totals.differ
    assert journal.notes[-1] == (
        "No row is missing: the lines read match the report's Grand Total row (debits 6,397.25 and credits "
        "5,897.25, as the report prints them)."
    )


def test_the_notes_say_what_was_read(journal):
    assert journal.notes[:2] == (
        "Read: 7 vouchers with 20 lines, G/L dates 2025-03-07 to 2026-04-09.",
        "The lines by kind: 9 coding (what AP chose), 7 payable and 4 tax (what JD Edwards added).",
    )
    assert "1 voucher with an intercompany payable line (an affiliate's)." in journal.notes
    assert "1 voucher with a negative amount (a credit)." in journal.notes
    assert not any("could not be read" in note or "No header" in note for note in journal.notes)


def test_a_grand_total_that_differs_is_said_and_flagged():
    wrong = read(as_csv(rows_of(vouchers(), grand=(Decimal("6397.25"), Decimal("5897.24")))))
    assert wrong.totals.differ and (wrong.totals.file_debit, wrong.totals.file_credit) == (6397.25, 5897.24)
    assert wrong.notes[-1] == (
        "Warning: the lines read do not add up to the report's Grand Total. The lines read: debits 6,397.25 and "
        "credits 5,897.25. The Grand Total row: debits 6,397.25 and credits 5,897.24. Rows are missing from this "
        "file or could not be read."
    )
    assert len(wrong.vouchers) == 7  # nothing is refused here: the caller decides


def test_a_file_with_rows_missing_does_not_add_up():
    rows = rows_of(vouchers())
    del rows[12:14]  # two rows of the second voucher were lost on the way
    cut = read(as_csv(rows))
    assert cut.totals.differ and cut.totals.lines == 18
    assert not cut.vouchers[1].balanced


def test_a_file_with_no_grand_total_row_says_it_could_not_be_checked():
    cut = read(as_csv(rows_of(vouchers(), grand=False)))
    assert (cut.totals.file_debit, cut.totals.file_credit, cut.totals.differ) == (None, None, False)
    assert cut.totals.debit == 6397.25
    assert cut.notes[-1].startswith("The file has no Grand Total row") and "cut short" in cut.notes[-1]


def test_rows_that_cannot_be_read_are_left_out_and_named():
    rows = rows_of(vouchers()[:1], grand=(Decimal("124.59"), Decimal("124.59")))
    account = f"{MAIN:>12}.7200.1105"
    rows.insert(7, ["", "", "", account, "", "", "", "", "", "40.00", "", "", "", "before any voucher"])  # row 8
    rows.insert(10, ["", "", "", account, "", "", "", "", "", "n/a", "", "", "", "not an amount"])  # row 11
    rows.insert(11, ["", "", "", account, "", "", "", "", "", "", "", "", "", "no amount"])  # row 12
    rows.insert(12, ["", COMPANY, "3/7/2025", account, "", "", "", "", "", "9.00", "", "", "", "no type"])  # row 13
    rows.insert(15, ["PV", COMPANY, "3/9/2025", account, "", "", "", "", "", "n/a", "", "", "", "alone"])  # row 16
    found = read(as_csv(rows))
    assert len(found.vouchers) == 1 and [line.row for line in found.vouchers[0].lines] == [9, 10, 14, 15]
    assert (
        "5 rows left out, because the account, the amount or the voucher it belongs to could not be read: "
        "row 8, 11, 12, 13, 16." in found.notes
    )
    assert not found.totals.differ  # the rows left out are not in the lines' total either


def test_a_long_list_in_a_note_is_cut_short():
    one = voucher("5/5/2026", "302001", "Any Supplier", line(f"{MAIN}.7200.1105", "10.00"))
    found = read(as_csv(rows_of([one] * 8)))
    note = next(note for note in found.notes if "not the same amount" in note)
    assert note.startswith("8 vouchers where") and note.count("302001 ANY SUPPLIER") == 5
    assert note.endswith("row 12 (302001 ANY SUPPLIER) and 3 more.")


def test_a_voucher_whose_date_cannot_be_read_is_kept_and_said():
    one = voucher("sometime", "302001", "Any Supplier", line(f"{MAIN}.7200.1105", "10.00"),
                  line(f"{MAIN}.{TRADE}", "", "10.00"))  # fmt: skip
    found = read(as_csv(rows_of([one])))
    assert found.vouchers[0].gl_date == "" and found.totals.first_date == ""
    assert "1 voucher with no G/L date that could be read: row 8." in found.notes
    assert found.notes[0] == "Read: 1 voucher with 2 lines."


def test_the_columns_are_found_by_the_headers_words(journal):
    shifted = as_csv(rows_of(vouchers()), shift=1)  # an empty column in front: every position is one further
    assert read(shifted).vouchers == journal.vouchers
    assert read(shifted).totals == journal.totals
    # ... and it is the header that does it: the same shifted file without one is read at the standard positions,
    # where the G/L date is in the account's place, so nothing is found
    blind = read(as_csv(rows_of(vouchers(), header=False), shift=1))
    assert blind.vouchers == () and blind.notes[0].startswith("No header row was found")


def test_a_header_in_one_row_and_a_column_more_are_read():
    rows = rows_of(vouchers())
    for row in rows:
        if len(row) > 9:
            row.insert(8, "")  # one more spacer before the amounts
        if row and row[0] == "Number":
            row[0], row[16] = "Document Number", "Address Number"  # someone tidied the header up
    found = read(as_csv([row for row in rows if row[:1] != ["Document"]]))
    assert [(v.supplier_number, v.gross, v.balanced) for v in found.vouchers][:2] == [
        ("300417", 124.59, True), ("300652", 2520.0, True),
    ]  # fmt: skip
    assert found.totals.lines == 20 and found.vouchers[0].row == 7


def test_a_file_with_no_header_is_read_at_the_standard_positions(journal):
    found = read(as_csv(rows_of(vouchers(), header=False)))
    assert found.notes[0] == "No header row was found, so the report's standard column positions were used."

    def facts(vs):
        return [(v.supplier_number, v.supplier_name, v.gl_date, v.gross, [x.account for x in v.lines]) for v in vs]

    assert facts(found.vouchers) == facts(journal.vouchers)
    assert found.vouchers[0].row == 6 and not found.totals.differ
    assert jr.POSITIONS == {"doc_type": 0, "company": 1, "gl_date": 2, "account": 3, "description": 7, "debit": 9,
                            "credit": 11, "remark": 13, "supplier": 15, "name": 16}  # fmt: skip


def test_a_file_saved_as_windows_text_keeps_its_accents(journal):
    data = as_csv(rows_of(vouchers()), encoding="cp1252")
    assert "É".encode("cp1252") in data and not data.startswith(b"\xef\xbb\xbf")
    with pytest.raises(UnicodeDecodeError):
        data.decode("utf-8")
    assert read(data) == journal


def test_a_file_saved_with_semicolons_is_read(journal):
    data = as_csv(rows_of(vouchers()), delimiter=";")
    assert b"PV;06120;3/7/2025;" in data and b";300652;HOLLIS, PRYCE, TAN & OKAFO\r\n" in data  # no quotes needed
    assert read(data) == journal


def test_a_real_size_file_with_a_page_header_every_page():
    found, lines, pages = [], 0, 0
    for n in range(7000):
        coding = [line(f"{MAIN}.7200.{1100 + n % 40}", "20.00", "", f"supplies {n}") for _ in range(1 + n % 4)]
        items = [*coding, line(f"{MAIN}.{TRADE}", "", f"{21 * len(coding)}.00", f"supplies {n}"),
                 line(f"{MAIN}.{GST}", f"{len(coding)}.00", "", f"supplies {n}")]  # fmt: skip
        if n % 12 == 5:
            items.insert(1, PAGE)  # a new page inside the voucher
            pages += 1
        lines += len(items) - items.count(PAGE)
        found.append(voucher(f"{1 + n % 12}/{1 + n % 28}/2025", str(400000 + n % 900), f"Supplier {n % 900}", *items))
    data = as_csv(rows_of(found))
    assert data.count(b"\r\n") > 25000
    big = read(data)
    assert (big.totals.vouchers, big.totals.lines, big.totals.coding) == (7000, lines, lines - 14000)
    assert lines == 31500 and all(v.balanced for v in big.vouchers)
    assert not big.totals.differ and big.totals.debit == big.totals.credit == big.totals.file_debit == 367500.0
    assert f"Skipped: {7 * (pages + 1):,} title or page header rows and 2 total rows." in big.notes
    assert (big.totals.first_date, big.totals.last_date) == ("2025-01-01", "2025-12-28")


def test_a_journal_is_recognised():
    rows = rows_of(vouchers())
    assert jr.looks_like_journal(as_csv(rows))
    assert jr.looks_like_journal(as_csv(rows, shift=1))  # by the header's words
    assert jr.looks_like_journal(as_csv(rows_of(vouchers(), header=False)))  # by the report's number
    assert jr.looks_like_journal(as_csv(rows, delimiter=";", encoding="cp1252"))
    assert jr.looks_like_journal(as_csv(rows[5:], encoding="utf-8"))  # no title rows, no byte-order mark
    assert not jr.looks_like_journal(b"")
    assert not jr.looks_like_journal(b"Invoice Number,Supplier,Amount,Remark\r\n1001,Any Supplier,10.00,paper\r\n")
    assert not jr.looks_like_journal(b'PK\x03\x04\x14\x00\x06\x00\x08\x00\x00\x00!\x00\x81\x8d\x90\xff"\x00')


def test_the_lines_to_learn_from(journal):
    learned = jr.coding_lines(journal)
    assert [c.voucher_row for c in learned] == [8, 8, 12, 15, 22, 24, 24]  # not the affiliate's, not the odd one
    assert all(c.line.kind == jr.CODING for c in learned)
    first = learned[1]
    assert (first.supplier_number, first.supplier_name, first.gl_date) == (
        "300417", "KESTREL COURIER & FREIGHT", "2025-03-07",
    )  # fmt: skip
    assert (first.line.account, first.line.remark, first.line.amount, first.line.row) == (
        "0612038825.7410.2260", "courier Feb 4th floor", 0.26, 9,
    )  # fmt: skip
    assert [c.voucher_coding_lines for c in learned] == [2, 2, 1, 1, 1, 2, 2]
    assert [c.voucher_row for c in jr.coding_lines(journal, include_affiliates=True)] == [8, 8, 12, 15, 17, 22, 24, 24]
    assert [c.voucher_row for c in jr.coding_lines(journal, include_unbalanced=True)] == [8, 8, 12, 15, 19, 22, 24, 24]
    everything = jr.coding_lines(journal, include_affiliates=True, include_unbalanced=True)
    assert len(everything) == journal.totals.coding == 9


def test_the_objects_are_the_callers(journal):
    """Which lines are payable or tax lines is a company's own account numbers: nothing is built in."""
    data = as_csv(rows_of(vouchers()))
    none = jr.read_journal(data, payable_objects=jr.PayableObjects(trade=()), tax_objects=())
    assert (none.totals.coding, none.totals.payable, none.totals.tax) == (20, 0, 0)
    assert not any(v.affiliate or v.gross for v in none.vouchers)
    spaced = jr.PayableObjects(trade=(f" {TRADE}",), intercompany=(f"{INTERCO} ",))
    assert jr.read_journal(data, payable_objects=spaced, tax_objects={f"{GST} "}) == journal


def test_a_journal_is_plain_frozen_data(journal):
    again = json.loads(json.dumps(dataclasses.asdict(journal)))
    assert again["vouchers"][0]["lines"][1]["amount"] == 0.26 and again["totals"]["differ"] is False
    assert again["notes"] == list(journal.notes)
    for item in (journal, journal.totals, journal.vouchers[0], journal.vouchers[0].lines[0], OBJECTS,
                 jr.coding_lines(journal)[0]):  # fmt: skip
        assert not hasattr(item, "__dict__")  # slots
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(item, dataclasses.fields(item)[0].name, None)


def test_a_file_that_is_no_csv_is_refused_in_plain_words():
    with pytest.raises(ValueError, match="could not be read as a CSV file"):
        read(b'R09321,"' + b"x" * 200_000)


# --- Which objects are the payable and tax ones (suggest_objects) ----------------------------------------------------


def _made_up(size, seed=1):
    """A made-up company's journal for a year (``ap_coder.bench``): (its truth's company, the file's bytes)."""
    from ap_coder.bench import jde_company, jde_exports

    truth = jde_company.build(seed, size)
    return truth.company, jde_exports.journal_csv(truth)


def test_the_payable_and_tax_objects_are_worked_out_from_the_file():
    company, data = _made_up("small")
    objects, tax, why = jr.suggest_objects(data)
    assert objects == jr.PayableObjects((company.payable_object,), (company.intercompany_object,))
    assert tax == (company.gst_object,)
    assert why == (
        "Trade payable: object 2110 closes 103 of 119 vouchers that balance (its lines alone are the other side of "
        "the coding lines).",
        "Intercompany payable: object 2150 closes 16 of the 16 vouchers that 2110 is not on, for 2 suppliers with no "
        "voucher that 2110 closes. An affiliate's vouchers are kept but not learned from; if this is a second trade "
        "payable object, move it.",
        "Tax: object 2420 is on 71 vouchers and is 5% of the rest of the voucher on 71 of them.",
    )
    for seed in (2, 3):
        company, data = _made_up("small", seed)
        assert jr.suggest_objects(data)[:2] == (jr.PayableObjects(("2110",), ("2150",)), ("2420",))


def test_the_objects_of_a_year_of_vouchers_are_found():
    company, data = _made_up("year")
    objects, tax, why = jr.suggest_objects(data)
    assert objects == jr.PayableObjects((company.payable_object,), (company.intercompany_object,))
    assert tax == (company.gst_object,)
    assert why[0].startswith("Trade payable: object 2110 closes 4,752 of 5,467 vouchers that balance")
    assert "object 2150 closes 715 of the 715 vouchers that 2110 is not on, for 5 suppliers" in why[1]


def test_the_tax_setups_objects_are_the_tax_objects_when_the_file_has_them():
    _, data = _made_up("small")
    objects, tax, why = jr.suggest_objects(data, ["2420 ", "2425", ""])  # (2425: in the setup, on no line)
    assert objects.trade == ("2110",) and tax == ("2420",)
    assert why[-1] == "Tax: object 2420 is a GL account of the tax setup; it is on 81 lines."
    # A tax setup of another chart: none of its objects is in the file, so they are worked out from it.
    assert jr.suggest_objects(data, ["1300", "1310"])[1:] == jr.suggest_objects(data)[1:]


def test_a_guess_that_cannot_be_made_is_left_empty_and_said():
    """Seven vouchers: the trade payable object is plain; one affiliate's voucher and three tax lines are too few
    to go by."""
    objects, tax, why = jr.suggest_objects(as_csv(rows_of(vouchers())))
    assert objects == jr.PayableObjects((TRADE,)) and tax == ()
    assert why == (
        f"Trade payable: object {TRADE} closes 5 of 6 vouchers that balance (its lines alone are the other side of "
        "the coding lines).",
        f"Intercompany payable: none found among the 1 voucher that {TRADE} is not on.",
        "Tax: no object is the same small share of its vouchers time after time, so none is taken. If the journal "
        "has a tax line (GST clearing), name its object.",
    )
    only_odd = [v for v in vouchers() if v["number"] == "301355"]  # the one that does not balance
    objects, tax, why = jr.suggest_objects(as_csv(rows_of(only_odd)))
    assert objects == jr.PayableObjects(()) and tax == ()
    assert why == ("Trade payable: no object closes most of the vouchers (its lines alone on one side, every other "
                   "line on the other), so none is taken. Name the trade payable object.",)  # fmt: skip


def test_an_expense_beside_others_is_not_taken_for_tax():
    """Freight is on every voucher beside the goods, a different share each time: no tax object."""
    found = [voucher(f"3/{day}/2025", "300417", "Kestrel Courier & Freight Ltd.",
                     line(f"{MAIN}.7200.1105", f"{100 + 37 * day}.00", "", "paper"),
                     line(f"{MAIN}.7410.2260", f"{3 + (day * 7) % 11}.00", "", "freight"),
                     line(f"{MAIN}.{TRADE}", "", f"{103 + 37 * day + (day * 7) % 11}.00", "freight"))
             for day in range(1, 13)]  # fmt: skip
    objects, tax, why = jr.suggest_objects(as_csv(rows_of(found)))
    assert objects == jr.PayableObjects((TRADE,)) and tax == ()
    assert why[0].startswith(f"Trade payable: object {TRADE} closes 12 of 12 vouchers") and len(why) == 2


def test_a_header_row_without_the_remark_column_is_refused_naming_it_never_read_by_position():
    """B-2407: a header naming Account Number but not Remark was no header at all: the file was read by the report's
    positions, the supplier numbers taken for names and no remark kept. Read by position only with no header."""
    rows = rows_of(vouchers())
    at = next(i for i, row in enumerate(rows) if "             Remark" in row)
    remark = rows[at].index("             Remark")
    cut = [[cell for i, cell in enumerate(row) if i != remark] for row in rows]
    assert jr.looks_like_journal(as_csv(cut))
    with pytest.raises(ValueError, match="no “Remark” column"):
        read(as_csv(cut))
    assert read(as_csv(rows_of(vouchers(), header=False))).vouchers  # (no header row: the report's positions)


def test_a_journal_printed_day_first_reads_its_dates_that_read_two_ways_day_first():
    """25/03/2026 in the file says it prints day first: 03/04/2026 is 3 April, not 4 March."""
    found = read(as_csv(rows_of([
        voucher(date, number, "Any Supplier", line(f"{MAIN}.7200.1105", "10.00"), line(f"{MAIN}.{TRADE}", "", "10.00"))
        for date, number in (("25/03/2026", "302001"), ("03/04/2026", "302002"), ("04/04/2026", "302003"))
    ])))  # fmt: skip
    assert [v.gl_date for v in found.vouchers] == ["2026-03-25", "2026-04-03", "2026-04-04"]
    assert (found.totals.first_date, found.totals.last_date) == ("2026-03-25", "2026-04-04")


def test_a_journal_printed_month_first_still_reads_them_month_first(journal):
    assert journal.vouchers[0].gl_date == "2025-03-07"  # 3/7/2025: 11/30/2025 says the file prints month first


def _dated(*dates):
    """A journal of one voucher a G/L date, as printed."""
    return read(as_csv(rows_of([
        voucher(date, f"30200{n}", "Supplier", line(f"{MAIN}.7200.1105", "10.00"), line(f"{MAIN}.{TRADE}", "", "10"))
        for n, date in enumerate(dates)
    ])))  # fmt: skip


@pytest.mark.parametrize(("dates", "said"), [
    (("25/03/2026", "03/04/2026"), "read day first (03/04/2026: 3 April 2026), as 25/03/2026 in the file says."),
    (("03/04/2026",), "read month first (03/04/2026: 4 March 2026): no date in the file tells the order, as a day "
                      "after the 12th would."),
    (("25/03/2026", "03/25/2026", "03/04/2026"), "read month first (03/04/2026: 4 March 2026): the file has dates "
                                                 "printed both ways (25/03/2026 and 03/25/2026)."),
])  # fmt: skip
def test_the_notes_say_which_way_the_dates_that_read_two_ways_were_read(dates, said):
    """B-2543: a wrong guess (an extract with no day after the 12th, of a journal printed day first) can be seen."""
    assert f"Dates that read two ways were {said}" in _dated(*dates).notes


@pytest.mark.parametrize(("dates", "read_as"), [
    (("3/7/25", "11/30/25"), ["2025-03-07", "2025-11-30"]),
    (("25/03/26", "03/04/26"), ["2026-03-25", "2026-04-03"]),
    (("03/04/26",), ["2026-03-04"]),
])  # fmt: skip
def test_a_journal_printed_with_two_digit_years_reads_its_dates(dates, read_as):
    """JD Edwards prints a date as the user's profile says, MM/DD/YY too: every G/L date was blank (the period, the
    latest coding, a voucher in two overlapping files told by its date)."""
    found = _dated(*dates)
    assert [v.gl_date for v in found.vouchers] == read_as
    assert not any("no G/L date" in note for note in found.notes)
    assert any("two ways" in note for note in found.notes) is ("03/04/26" in dates)


def test_g_l_dates_that_may_be_written_year_first_with_two_digit_years_are_said(monkeypatch):
    """A user profile's Date Format YMD writes 5 March 2026 as 26/03/05 (J-73). Read day first (26 is after the 12th)
    it is 26 March 2005, 26/03/20 26 March 2020 and 26/04/30 26 April 2030: G/L dates 25 years apart, with nothing
    said. Nothing in such a file tells the year first from the day first, so its dates are read as ever and that is
    said, in the printed journal, the table and a chunk of a pull (B-3797), when read with the year last one is in a
    year after next (2030, read in 2026: B-3806)."""
    monkeypatch.setattr(jr, "_today", lambda: dt.date(2026, 12, 19))
    dates = ("26/03/05", "26/03/20", "26/04/30")
    read_as = ["2005-03-26", "2020-03-26", "2030-04-26"]
    table = flat(*(gl(5001 + n, f"{MAIN}.7410", 100.0, date=date) for n, date in enumerate(dates)))
    for found in (
        _dated(*dates),
        jr.read_journal(table, payable_objects=OBJECTS, tax_objects=()),
        jr.read_journal(table, payable_objects=OBJECTS, tax_objects=(), gl_dates=dates, day_first=True),
    ):
        assert [v.gl_date for v in found.vouchers] == read_as
        (note,) = [note for note in found.notes if "may be written year first" in note]
        assert "26/03/05: 5 March 2026 or 26 March 2005" in note and "counted twice" in note
    assert jr.read_gl_dates(dates) == {date: (iso, "") for date, iso in zip(dates, read_as, strict=True)}


@pytest.mark.parametrize(
    ("dates", "read_as"),
    [  # one date typed years ahead, the others within a few days of each other
        (("12/05/25", "12/06/25", "12/05/31"), ["2025-12-05", "2025-12-06", "2031-12-05"]),  # month first
        (("20/07/26", "21/07/26", "20/07/30"), ["2026-07-20", "2026-07-21", "2030-07-20"]),  # day first
    ],
)
def test_one_g_l_date_typed_years_ahead_leaves_the_others_read_as_before(monkeypatch, dates, read_as):
    """B-3882: a journal printed month or day first with one G/L date typed years ahead looks like one written year
    first, and lost every G/L date it had. They are read as ever, and the date years ahead is said."""
    monkeypatch.setattr(jr, "_today", lambda: dt.date(2026, 12, 19))
    table = flat(*(gl(5001 + n, f"{MAIN}.7410", 100.0, date=date) for n, date in enumerate(dates)))
    for found in (_dated(*dates), jr.read_journal(table, payable_objects=OBJECTS, tax_objects=())):
        assert [v.gl_date for v in found.vouchers] == read_as
        assert any("check the date years ahead" in note for note in found.notes)
    assert [jr.read_gl_dates(dates)[date][0] for date in dates] == read_as


MONTH_ENDS = tuple(
    f"{calendar.monthrange(y, m)[1]:02}/{m:02}/{y % 100:02}" for y in range(2021, 2026) for m in range(1, 13)
)


@pytest.mark.parametrize(
    "dates",
    [
        MONTH_ENDS,  # every voucher on its month's last day, five years: read year first 2028 to 2031
        tuple(f"15/{m:02}/{y % 100:02}" for y in (2025, 2026) for m in range(1, 13)),  # every voucher on the 15th
        ("20/12/25", "20/01/26"),  # a pull of the rows changed since, over the new year
    ],
)
def test_g_l_dates_printed_day_first_with_two_digit_years_that_could_be_year_first_read_as_before(monkeypatch, dates):
    """B-3806: G/L dates printed day first with two-digit years whose days vary less than their years (every voucher
    on the month's last day, or on the 15th) read year first too. Nothing is said of it: none of them, read with the
    year last, is in a year after next."""
    monkeypatch.setattr(jr, "_today", lambda: dt.date(2026, 12, 19))
    right = [dt.datetime.strptime(date, "%d/%m/%y").date().isoformat() for date in dates]
    table = flat(*(gl(5001 + n, f"{MAIN}.7410", 100.0, date=date) for n, date in enumerate(dates)))
    for found in (
        _dated(*dates),
        jr.read_journal(table, payable_objects=OBJECTS, tax_objects=()),
        jr.read_journal(table, payable_objects=OBJECTS, tax_objects=(), gl_dates=dates, day_first=True),
    ):
        assert [v.gl_date for v in found.vouchers] == right
        assert not any("year first" in note for note in found.notes)
    assert [jr.read_gl_dates(dates)[date][0] for date in dates] == right


def test_no_note_on_the_order_when_no_date_reads_two_ways(journal):
    """B-2543: nor when the file says it prints month first, as AP Coder always read a journal: 3/7/2025 reads one
    way only beside 11/30/2025, and an ordinary journal is not given a note of it."""
    assert not any("two ways" in note for note in _dated("25/03/2026", "2026-04-03").notes)
    assert not any("two ways" in note for note in _dated("03/25/2026", "03/04/2026").notes)
    assert journal.vouchers[0].gl_date == "2025-03-07" and not any("two ways" in note for note in journal.notes)


# --- The account ledger as a table (F0911 in ReportsNow, D-266) -----------------------------------------------------

FLAT_HEAD = ["Document Number", "Doc Type", "Doc Co", "G/L Date", "Line Number", "Account Number",
             "Account Description", "Amount", "Explanation", "Remark", "Supplier Number", "Supplier Name"]  # fmt: skip


def flat(*rows, head=FLAT_HEAD) -> bytes:
    return jr.sheet_csv([["G/L lines of vouchers"], head, *rows])


def gl(document, account, amount, remark="", supplier="41001", company=COMPANY, date="2026-03-04", line=1.0):
    return [document, "PV", company, date, line, account, "", amount, "NORTHERN COURIER", remark, supplier,
            "NORTHERN COURIER LTD"]  # fmt: skip


def test_the_account_ledger_as_a_table_is_read_a_voucher_a_document_with_or_without_its_payable_lines():
    """A row a G/L line, one signed amount; the lines of one document (in any order) are one voucher. Without the
    payable lines (left out by the export) a voucher is complete, the supplier owed the sum of its lines; with
    them, the payable lines are told by their object as in the report."""
    rows = [
        gl(5001, f"{MAIN}.7410", 100.0, "COURIER MARCH"),
        gl(5002, f"{FLOOR}.7630", 800.0, "LEGAL Q1"),
        gl(5001, f"{MAIN}.{GST}", 5.0, line=2.0),
        gl(5001, f"{MAIN}.7200.01", 20.0, "PAPER", line=3.0),
    ]
    data = flat(*rows)
    assert jr.is_gl_lines(data) and not jr.looks_like_journal(data)
    read = jr.read_journal(data, payable_objects=OBJECTS, tax_objects=(GST,))
    assert read.flat and [(v.row, v.gross, v.tax, v.balanced, v.payable_left_out) for v in read.vouchers] == [
        (3, 125.0, 5.0, True, True), (4, 800.0, 0.0, True, True)]  # fmt: skip
    assert [(c.line.account, c.line.remark, c.supplier_number) for c in jr.coding_lines(read)] == [
        (f"{MAIN}.7410", "COURIER MARCH", "41001"), (f"{MAIN}.7200.01", "PAPER", "41001"),
        (f"{FLOOR}.7630", "LEGAL Q1", "41001")]  # fmt: skip
    assert any("2 vouchers with no payable line" in note for note in read.notes)
    assert jr.payable_left_out(read)
    payable = [gl(5001, f"{MAIN}.{TRADE}", -125.0, line=4.0), gl(5002, f"{MAIN}.{TRADE}", -800.0, line=2.0)]
    whole = jr.read_journal(flat(*rows, *payable), payable_objects=OBJECTS, tax_objects=(GST,))
    assert [(v.gross, v.balanced, v.payable_left_out) for v in whole.vouchers] == [(125.0, True, False),
                                                                                   (800.0, True, False)]  # fmt: skip
    assert not jr.payable_left_out(whole)


def test_a_voucher_whose_lines_add_up_to_nothing_does_not_say_the_payable_lines_are_in():
    """B-2740: without the payable lines, a voucher voided (its lines and the void's, one document) or one moving an
    amount between accounts still adds up to nothing. It says nothing of whether the export has its payable lines:
    the file is read as one without them, and no trade payable object is worked out of such a voucher."""
    rows = [gl(5001, f"{MAIN}.7410", 100.0), gl(5001, f"{MAIN}.{GST}", 5.0, line=2.0), gl(5002, f"{FLOOR}.7630", 800.0)]
    voided = [gl(5003, f"{MAIN}.7410", 250.0, supplier="41002"),
              gl(5003, f"{MAIN}.7410", -250.0, supplier="41002", date="2026-03-20", line=2.0)]  # fmt: skip
    moved = [gl(5004, f"{MAIN}.7410", 60.0), gl(5004, f"{FLOOR}.7630", -60.0, line=2.0)]
    for extra in (voided, moved, voided + moved):
        data = flat(*rows, *extra)
        read = jr.read_journal(data, payable_objects=OBJECTS, tax_objects=(GST,))
        assert jr.payable_left_out(read), extra
        assert jr.suggest_objects(data)[0] == jr.PayableObjects(()), extra
    whole = flat(*rows, gl(5001, f"{MAIN}.{TRADE}", -105.0, line=3.0), gl(5002, f"{MAIN}.{TRADE}", -800.0, line=2.0),
                 *voided)  # fmt: skip
    assert not jr.payable_left_out(jr.read_journal(whole, payable_objects=OBJECTS, tax_objects=(GST,)))
    assert not jr.payable_left_out(jr.read_journal(whole, payable_objects=jr.PayableObjects(()), tax_objects=()))


def test_an_export_with_its_posted_vouchers_payable_lines_has_them_however_many_are_not_posted_yet():
    """B-2751: past B-2740, an account ledger whose vouchers posted carry their trade payable line, among more not
    posted yet (no payable line until they are), was read as one without payable lines: no trade payable object
    was worked out, and the payable and tax lines were learned as AP's coding. An object closing two or more of the
    vouchers that add up to nothing, and most of them, says the payable lines are in."""
    rows = []
    for n in range(3):  # posted: the trade payable line JD Edwards adds
        supplier = f"4100{n + 1}"
        rows += [gl(5000 + n, f"{MAIN}.7410", 100.0, supplier=supplier),
                 gl(5000 + n, f"{MAIN}.{GST}", 5.0, supplier=supplier, line=2.0),
                 gl(5000 + n, f"{MAIN}.{TRADE}", -105.0, supplier=supplier, line=3.0)]  # fmt: skip
    for n in range(4):  # not posted yet: none
        rows += [gl(6000 + n, f"{MAIN}.7410", 200.0), gl(6000 + n, f"{MAIN}.{GST}", 10.0, line=2.0)]
    data = flat(*rows)
    assert not jr.payable_left_out(jr.read_journal(data, payable_objects=jr.PayableObjects(()), tax_objects=()))
    payable, tax, _why = jr.suggest_objects(data)
    assert (payable.trade, tax) == ((TRADE,), (GST,))
    read = jr.read_journal(data, payable_objects=payable, tax_objects=tax)
    assert {coding.line.object for coding in jr.coding_lines(read)} == {"7410"}


ACCOUNT_PARTS = [
    ("Business Unit", "Object Account", "Subsidiary"),
    ("Cost Center", "Obj Acct", "Sub"),
    ("Business Unit", "Obj Acct", "Sub"),
]


@pytest.mark.parametrize("parts", ACCOUNT_PARTS)
def test_the_account_may_be_its_business_unit_object_and_subsidiary(parts):
    """Without an account number, or with one in another format (a short account ID), the account is the line's
    business unit, object and subsidiary, by either of their titles."""
    head = [*FLAT_HEAD[:5], "Account Number", *parts, *FLAT_HEAD[6:]]
    row = gl(5001, "*00123456", 42.5, "TONER")
    row = [*row[:6], f"  {MAIN}", "7200", "01", *row[6:]]
    read = jr.read_journal(flat(row, head=head), payable_objects=OBJECTS, tax_objects=())
    assert [line.account for v in read.vouchers for line in v.lines] == [f"{MAIN}.7200.01"]
    without = [h for h in head if h != "Account Number"]
    read = jr.read_journal(flat(row[:5] + row[6:], head=without), payable_objects=OBJECTS, tax_objects=())
    assert [line.account for v in read.vouchers for line in v.lines] == [f"{MAIN}.7200.01"]


def test_every_companys_vouchers_are_kept_and_counted_by_company():
    rows = [
        gl(5001, f"{MAIN}.7410", 10.0),
        gl(5001, f"{MAIN}.7410", 20.0, company="06130"),
        gl(5003, f"{MAIN}.7410", 5),
    ]
    read = jr.read_journal(flat(*rows), payable_objects=OBJECTS, tax_objects=())
    assert [(v.company, v.gross) for v in read.vouchers] == [(COMPANY, 10.0), ("06130", 20.0), (COMPANY, 5.0)]
    assert "Vouchers by company: 06120 2, 06130 1." in read.notes


def test_the_tax_object_is_worked_out_of_a_table_without_its_payable_lines():
    rows = []
    for n in range(8):
        rows += [
            gl(6000 + n, f"{MAIN}.7410", 100.0 + 20 * n, line=1.0),
            gl(6000 + n, f"{MAIN}.{GST}", 5.0 + n, line=2.0),
        ]
    payable, tax, why = jr.suggest_objects(flat(*rows))
    assert payable.trade == () and tax == (GST,) and why[0].startswith("Trade payable: none is needed")


def test_the_account_ledger_as_a_table_reads_each_lines_subledger_its_type_and_its_units():
    """The build sheet's Subledger, Sub Type and Units (GLSBL, GLSBLT, GLU, D-268): what an account whose posting edit
    code is L or U was keyed with, learned with the coding; blank and None where the line has none."""
    head = [*FLAT_HEAD, "Subledger", "Sub Type", "Units"]
    rows = [
        [*gl(5001, f"{MAIN}.7410", 100.0, "JOB 77"), "  4500777", "w", "12.5"],
        [*gl(5001, f"{MAIN}.7200.01", 20.0, "PAPER", line=2.0), "", "", ""],
    ]
    read = jr.read_journal(flat(*rows, head=head), payable_objects=OBJECTS, tax_objects=())
    assert [(li.subledger, li.subledger_type, li.units) for v in read.vouchers for li in v.lines] == [
        ("4500777", "W", 12.5), ("", "", None)]  # fmt: skip


# --- What the past coding never learns from (HIS-GL-00) -------------------------------------------------------------

REVERSED_HEAD = [*FLAT_HEAD, "Reverse or Void"]


def test_a_voucher_voided_or_reversed_in_jd_edwards_teaches_nothing():
    """D-348 (HIS-GL-00): JD Edwards marks a voided voucher's G/L lines and their void V, an entry reversed on its own R
    (the lines' Reverse or Void, F0911 RE). They were read as coding: a void whose remark is not the voucher's, or a
    reversed entry, taught its account. A document with a line so marked is left out whole, whichever of its lines
    are marked (an older void marks only its reversal), and said."""
    void_day = "2026-03-20"
    rows = [
        [*gl(5001, f"{MAIN}.7410", 100.0, "COURIER MARCH"), ""],
        [*gl(5002, f"{FLOOR}.7630", 800.0, "LEGAL Q1"), "V"],
        [*gl(5002, f"{FLOOR}.7630", -800.0, "VOID", date=void_day, line=2.0), "v"],
        [*gl(5003, f"{MAIN}.7200.01", 20.0, "PAPER"), ""],
        [*gl(5003, f"{MAIN}.7200.01", -20.0, "VOID", date=void_day, line=2.0), "V"],
        [*gl(5004, f"{MAIN}.7410", 60.0, "ACCRUAL MARCH"), "R"],
    ]
    read = jr.read_journal(flat(*rows, head=REVERSED_HEAD), payable_objects=OBJECTS, tax_objects=())
    assert [v.row for v in read.vouchers] == [3] and read.totals.lines == 1
    assert [c.line.remark for c in jr.coding_lines(read)] == ["COURIER MARCH"]
    voids = "2 vouchers voided in JD Edwards (a line marked V) were left out: nothing is learned from them."
    assert voids in read.notes
    for title in ("Reverse or Void (R/V)", "GLRE", "F0911.GLRE"):
        head = [*FLAT_HEAD, title]
        read = jr.read_journal(flat(*rows, head=head), payable_objects=OBJECTS, tax_objects=())
        assert [v.row for v in read.vouchers] == [3], title
    # a file without the column: every voucher, as before (a void's lines, on their own G/L date, a voucher of
    # that date: B-3182)
    plain = jr.read_journal(flat(*(row[:-1] for row in rows)), payable_objects=OBJECTS, tax_objects=())
    assert sorted({v.document for v in plain.vouchers}) == ["5001", "5002", "5003", "5004"]
    assert len(plain.vouchers) == 6 and not any("voided" in note or "revers" in note for note in plain.notes)


def test_an_entry_jd_edwards_reverses_by_itself_is_left_out_and_never_called_a_void():
    """B-3103: in F0911's Reverse or Void, Oracle's guide gives V for a voided transaction and R for an entry JD Edwards
    reverses by itself on the first day of the next period (an accrual). The notes counted both as "voided or
    reversed": an accrual was called a void. Both are still left out of the learning, each counted and said apart;
    a document with a line of each is a void."""
    rows = [
        [*gl(6001, f"{MAIN}.7410", 100.0, "COURIER MARCH"), ""],
        [*gl(6002, f"{FLOOR}.7630", 800.0, "LEGAL Q1"), "V"],
        [*gl(6003, f"{MAIN}.7410", 60.0, "ACCRUAL MARCH"), "R"],
        [*gl(6004, f"{MAIN}.7410", 45.0, "ACCRUAL APRIL"), "r"],
        [*gl(6005, f"{MAIN}.7200.01", 20.0, "PAPER"), "R"],
        [*gl(6005, f"{MAIN}.7200.01", -20.0, "VOID", line=2.0), "V"],
    ]
    read = jr.read_journal(flat(*rows, head=REVERSED_HEAD), payable_objects=OBJECTS, tax_objects=())
    assert [c.line.remark for c in jr.coding_lines(read)] == ["COURIER MARCH"]
    voids = "2 vouchers voided in JD Edwards (a line marked V) were left out: nothing is learned from them."
    assert voids in read.notes
    assert ("2 entries JD Edwards reverses by itself in the next period (a line marked R, an accrual) were left out: "
            "nothing is learned from them.") in read.notes  # fmt: skip
    assert not any("voided or reversed" in note for note in read.notes)


def test_a_logged_vouchers_suspense_lines_typed_as_never_offered_are_never_suggested(store, monkeypatch):
    """D-348 (HIS-GL-00, a guard: it holds already): a logged voucher posts to a suspense account until redistributed
    to its expense; its suspense lines are in the past coding beside the expense's. Typed on the laptop as never
    offered (its object), the suspense is never suggested, however many of its lines the journal has: the supplier's
    expense is offered first. (Its lines still count in the supplier's shares: a person picks.)"""
    from dataclasses import replace

    from ap_coder.ai.offline_coder import code_from_capture
    from tests import books

    suspense, janitor = f"{books.MAIN}.1990", f"{books.MAIN}.7340.3307"
    monkeypatch.setitem(books.ACCOUNTS, "1990", ("Voucher Logging Suspense", (books.MAIN,)))
    books.load_chart(store)
    store.import_vendor_master([{"vendor_name": "Brightway Janitorial Ltd.", "erp_id": "740075", "status": "active"}],
                               by_erp_id=True)  # fmt: skip
    logged = [(740075, "BRIGHTWAY JANITORIAL LTD.", day, [(suspense, 250.0, "LOGGED"), (suspense, -250.0, "REDIST"),
                                                          (janitor, 250.0, f"{day:%b} cleaning")])
              for day in (books.dt.date(2025, month, 15) for month in range(1, 10))]  # fmt: skip
    books.load_journal(store, logged)

    def coded():
        capture = books.captured("Brightway Janitorial Ltd.", "Monthly janitorial service")
        line = code_from_capture(capture, store.reference_data(), store.feedback_rows(), store).coding.line_items[0]
        return f"{line.predicted_cost_center}.{line.predicted_gl_code}", [c["account"] for c in line.candidates]

    assert suspense in coded()[1]  # (not typed: offered beside the supplier's expense)
    settings = store.chart_settings()
    store.save_chart_settings(replace(settings, never_offered=(*settings.never_offered, "1990")))
    assert coded()[1] == [janitor]


def test_only_the_actual_amounts_ledger_aa_is_read():
    """B-3084: an account ledger pulled with every ledger has each foreign voucher's lines twice: in the actual
    amounts (AA, the company's currency) and in its own currency (CA), and an account kept in units has a units
    ledger (AU). The other ledgers' rows were read as more coding lines: a voucher of 100.00 in US dollars counted
    its account twice, its CA line in US dollars beside the AA one. Only AA (or a blank ledger type) is read; the
    others are said."""
    head = [*FLAT_HEAD, "Ledger Type"]
    rows = [[*gl(5001, f"{MAIN}.7410", 137.0, "COURIER MARCH"), "AA"],
            [*gl(5001, f"{MAIN}.7410", 100.0, "COURIER MARCH"), "CA"],
            [*gl(5002, f"{FLOOR}.7630", 800.0, "LEGAL Q1"), "aa"],
            [*gl(5002, f"{FLOOR}.7630", 3.0, "LEGAL Q1"), "AU"],
            [*gl(5003, f"{MAIN}.7200.01", 20.0, "PAPER"), ""]]  # fmt: skip
    read = jr.read_journal(flat(*rows, head=head), payable_objects=OBJECTS, tax_objects=())
    assert [(v.row, v.gross) for v in read.vouchers] == [(3, 137.0), (5, 800.0), (7, 20.0)]
    assert [len(v.lines) for v in read.vouchers] == [1, 1, 1]
    assert "2 lines of another ledger than the actual amounts (AA) were left out: AU 1, CA 1." in read.notes
    for title in ("LT", "GLLT", "F0911.GLLT"):
        read = jr.read_journal(flat(*rows, head=[*FLAT_HEAD, title]), payable_objects=OBJECTS, tax_objects=())
        assert read.totals.lines == 3, title


def _automatic(row, line, account, amount, reverse=""):
    """``row`` (a ``gl`` row) as JD Edwards' post writes its automatic entry: document type AE, the voucher's company
    and number, a line number of its own."""
    return [*row[:1], "AE", *row[2:4], line, account, "", amount, *row[8:12], reverse]


def test_jd_edwards_automatic_entries_are_left_out_and_said_whatever_their_place():
    """The post writes a voucher's payable and tax lines as automatic entries (document type AE, the voucher's company
    and number, J-90). Read as a document of their own, they were a second voucher of payable and tax lines; they
    are now left out, counted and said, and the rest reads as the same rows without them: the same vouchers, lines,
    voids and order of dates, wherever the automatic entries are in the file (B-3390)."""
    head = [*FLAT_HEAD, "Reverse or Void"]
    own = [[*gl(6101, f"{MAIN}.7410", 212.40, "COURIER APRIL"), ""],
           [*gl(6101, f"{FLOOR}.7630", 87.60, "LEGAL APRIL", line=2.0), ""],
           [*gl(6102, f"{MAIN}.7200", 40.00, "PAPER", date="2026-04-13"), "V"],
           [*gl(6102, f"{MAIN}.7200", -40.00, "PAPER", date="2026-04-13"), "V"]]  # fmt: skip
    auto = [
        _automatic(own[0], 1.0, f"{MAIN}.{TRADE}", -315.00),
        _automatic(own[0], 2.0, f"{MAIN}.{GST}", 15.00),
        _automatic(own[2], 1.0, f"{MAIN}.{TRADE}", -40.00, "V"),
        _automatic(own[2], 1.0, f"{MAIN}.{TRADE}", 40.0),
    ]

    def read(*rows):
        found = jr.read_journal(flat(*rows, head=head), payable_objects=OBJECTS, tax_objects=(GST,))
        vouchers = [dataclasses.replace(v, row=0, lines=tuple(dataclasses.replace(li, row=0) for li in v.lines))
                    for v in found.vouchers]  # fmt: skip
        return found, (vouchers, found.voided, found.totals.debit, found.totals.credit, found.day_first)

    plain, expected = read(*own)
    assert plain.automatic == 0 and not any("automatic" in note for note in plain.notes)
    for rows in ([*own, *auto], [*auto, *own], [own[0], auto[1], own[1], auto[0], *auto[2:], *own[2:]]):
        found, kept = read(*rows)
        assert kept == expected
        assert found.automatic == 4
        assert (
            "4 rows of JD Edwards' automatic entries (document type AE: the payable and tax lines the post "
            "adds) left out: nothing to learn from them."
        ) in found.notes, found.notes
    alone, _kept = read(auto[1])
    assert not alone.vouchers and not alone.voided and alone.automatic == 1
    assert (
        "1 row of JD Edwards' automatic entries (document type AE: the payable and tax lines the post adds) "
        "left out: nothing to learn from it."
    ) in alone.notes, alone.notes


RETAINAGE = "2190"


def test_a_retainage_payable_line_is_a_payable_line_never_learned_as_coding():
    """D-350: a subcontractor's progress billing posts what is held back (retainage) to a payable account of its own
    beside the trade payable. Its credit line was learned as AP's coding (a negative line on the retainage account).
    Named as the retainage payable object, it is a payable line as the trade one is: the supplier is owed both, and a
    voucher whose export left the payable lines out but kept the retainage one is still read as complete."""
    rows = [gl(5001, f"{MAIN}.5410", 1000.0, "DRAW 3"), gl(5001, f"{MAIN}.{GST}", 50.0, line=2.0),
            gl(5001, f"{MAIN}.{TRADE}", -950.0, line=3.0),
            gl(5001, f"{MAIN}.{RETAINAGE}", -100.0, line=4.0)]  # fmt: skip
    objects = jr.PayableObjects(trade=(TRADE,), intercompany=(INTERCO,), retainage=(RETAINAGE,))
    for kept in (rows, [row for row in rows if TRADE not in row[5]]):
        read = jr.read_journal(flat(*kept), payable_objects=objects, tax_objects=(GST,))
        (voucher,) = read.vouchers
        assert (voucher.gross, voucher.balanced, voucher.affiliate) == (1050.0, True, False), kept
        assert [c.line.account for c in jr.coding_lines(read)] == [f"{MAIN}.5410"], kept
        assert [line.kind for line in voucher.lines if line.object == RETAINAGE] == [jr.PAYABLE]
    assert not jr.payable_left_out(jr.read_journal(flat(*rows), payable_objects=objects, tax_objects=(GST,)))
    left_out = jr.read_journal(flat(*rows[:2], rows[3]), payable_objects=objects, tax_objects=(GST,))
    assert left_out.vouchers[0].payable_left_out and jr.payable_left_out(left_out)
    # not named: learned as before
    read = jr.read_journal(flat(*rows), payable_objects=OBJECTS, tax_objects=(GST,))
    assert [c.line.account for c in jr.coding_lines(read)] == [f"{MAIN}.5410", f"{MAIN}.{RETAINAGE}"]


def _ledger(*rows: str, numbered: bool = True) -> jr.Voucher:
    """One G/L document of the account ledger as a table (company 06120, ZP 6701, 2026-09-14), a row a line."""
    head = "Document Number,Doc Type,Doc Co,G/L Date," + ("Line Number," if numbered else "")
    data = (head + "Account Number,Amount,Remark,Supplier Number\n" + "\n".join(
        f"6701,ZP,{COMPANY},2026-09-14,{row},20001" for row in rows)).encode()  # fmt: skip
    return jr.read_journal(data, payable_objects=OBJECTS, tax_objects=(GST,)).vouchers[0]


def test_a_documents_lines_pulled_later_take_the_place_of_those_kept_of_their_number():
    """F0911's key within a document is its line number and extension (J-29): a later pull's lines replace those
    kept of their number (1.0 and 1 are one line), the others stay, and the document is worked out again from them.
    One whose lines would no longer balance where the kept did is kept as it was (None), and so is a copy of fewer
    lines that does not add up to nothing where a line has no number (kept by an older build) (B-3259)."""
    kept = _ledger(f"1,{MAIN}.7410,61.25,courier", f"2,{MAIN}.7200,14.10,paper", f"3,{MAIN}.{TRADE},-75.35,")
    assert [li.line_number for li in kept.lines] == ["1", "2", "3"]
    changed = _ledger(f"2.0,{MAIN}.7200,14.10,toner")
    merged = jr.merged_voucher(changed, kept.lines)
    assert merged is not None and [(li.line_number, li.remark) for li in merged.lines] == [
        ("1", "courier"), ("2", "toner"), ("3", "")]  # fmt: skip
    assert (merged.gross, merged.balanced, merged.document) == (75.35, True, "6701")
    assert jr.merged_voucher(_ledger(f"20,{MAIN}.7200,14.10,toner"), kept.lines) is None  # (line 2 written 20)
    older = [dataclasses.replace(li, line_number="") for li in kept.lines]
    assert jr.merged_voucher(changed, older) is None
    unnumbered = _ledger(f"{MAIN}.7410,61.25,courier", f"{MAIN}.{TRADE},-61.25,", numbered=False)
    assert jr.merged_voucher(unnumbered, older) is unnumbered  # (balances: the whole document)


def test_a_g_l_table_row_of_a_document_with_no_account_is_left_out_as_unreadable_not_skipped_as_a_total():
    """A G/L table row of a document whose account is blank, or a business unit alone, was skipped as a total row
    ("Skipped: 0 title or page header rows and 2 total rows."), though it is a line of a voucher: it is left out as a
    row that could not be read, named by its row; a row of neither account nor document is still a total row. What
    each read leaves out is counted (``left_out``, B-3486)."""
    rows = [
        gl(6101, f"{MAIN}.7410", 214.0, "COURIER APRIL"),
        gl(6101, "", 36.5, line=2.0),
        gl(6101, MAIN, 12.25, line=3.0),
        ["", "", "", "", "", "", "", 262.75, "", "", "", ""],
    ]
    read = jr.read_journal(flat(*rows), payable_objects=OBJECTS, tax_objects=(GST,))
    assert read.unreadable == (4, 5) and read.titles_totals == (1, 1) and read.left_out == 3, read  # (its title too)
    assert jr.unreadable_said(2, "row 4, 5") in read.notes and jr.skipped_said(1, 1) in read.notes, read.notes
