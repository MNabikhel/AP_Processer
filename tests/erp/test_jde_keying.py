"""The JD Edwards keying sheet (D-210): a block per voucher to read while typing it into Standard Voucher Entry, its
cells' values and types, the check line and what is said under it, the printed pages, the "Not ready" sheet and the
Exports page's batches of it."""

import csv
import datetime as dt
import io

import openpyxl

from ap_coder.coding.tax import TaxTreatment
from ap_coder.core.memory import vendor_key
from ap_coder.erp import (
    exports,
    jde,
    jde_formats,
    jde_keying,
    jde_prototype,
    jde_review,
    jde_settings,
    jde_tax_areas,
    jde_zfiles,
)
from tests.conftest import copy_database
from tests.erp.test_jde import _setup
from tests.erp.test_jde_gl_mode import coded, doc, line, tl

HQ, IT = "0312005561", "07004410"  # two business units, each with its leading zero
NAMES = {"6420.2210": "Data lines", "0042": "Office supplies", "6431": "Courier"}
SUPPLIERS = {"Prairie Office Supply Ltd.": "40417", "Boreal Telecom Inc.": "5512", "Lakehead Courier Inc.": "600233",
             "Cascade Software LLC": "71008"}  # fmt: skip
ON_DAY = dt.date(2026, 10, 9)


def lookup(final):
    return SUPPLIERS.get(final["vendor_name"], "")


def settings(**kw):
    """Tax amounts on the pay item, Quebec on a GST-only tax area: the QST is not recovered."""
    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, terms_codes={"Net 30": "N30"}, **kw)
    js.tax_map["QC"] = jde_settings.TaxArea("GSTONLY", "V")
    return js


def one_line(inv_id=1, **kw):
    """Alberta, one line, GST."""
    d = doc([line(1, 240.0, "6420.2210", ["GST"], desc="Fibre line October", cc=HQ)],
            [tl("GST", "", 0.05, 240.0, 12.0)], prov="AB", vendor_name="Prairie Office Supply Ltd.",
            invoice_number="POS-3301", invoice_date="2026-10-02", payment_terms="Net 30", **kw)  # fmt: skip
    return coded(d, inv_id=inv_id)


def split(inv_id=2):
    """Ontario, three lines over two business units, HST; one object account has leading zeros and no subsidiary."""
    lines = [line(1, 100.0, "6420.2210", ["HST"], desc="Courier to the north office, three parcels overnight", cc=HQ),
             line(2, 200.0, "0042", ["HST"], desc="Toner", cc=HQ),
             line(3, 300.0, "6431", ["HST"], desc="Same-day courier", cc=IT)]  # fmt: skip
    d = doc(lines, [tl("HST", "ON", 0.13, 600.0, 78.0)], prov="ON", vendor_name="Lakehead Courier Inc.",
            invoice_number="LC-00918", invoice_date="2026-10-03")  # fmt: skip
    return coded(d, inv_id=inv_id)


def quebec(inv_id=3):
    """Quebec, the GST recovered and the QST left in the expense, with a PO number."""
    d = doc([line(1, 1240.0, "6420.2210", ["GST", "QST"], desc="Fibre line October", cc=IT)],
            [tl("GST", "", 0.05, 1240.0, 62.0), tl("QST", "QC", 0.09975, 1240.0, 123.69)], prov="QC",
            vendor_name="Boreal Telecom Inc.", invoice_number="BT-20417", invoice_date="2026-10-06",
            po_number="00052316")  # fmt: skip
    return coded(d, _setup(QST=TaxTreatment("QST", "expense_to_line")), inv_id)


def usd(inv_id=4):
    d = doc([line(1, 500.0, "6420.2210", desc="Licences", cc=HQ)], [], prov="ON", currency="USD",
            vendor_name="Cascade Software LLC", invoice_number="CS-77", invoice_date="2026-10-07")  # fmt: skip
    return coded(d, inv_id=inv_id)


def credit(inv_id=5):
    d = doc([line(1, -240.0, "6420.2210", ["GST"], desc="Credit for September", cc=HQ)],
            [tl("GST", "", 0.05, -240.0, -12.0)], prov="AB", vendor_name="Prairie Office Supply Ltd.",
            invoice_number="POS-CN-12", invoice_date="2026-10-08")  # fmt: skip
    return coded(d, inv_id=inv_id)


def unknown_supplier(inv_id=6):
    d = doc([line(1, 80.0, "6431", ["GST"], cc=HQ)], [tl("GST", "", 0.05, 80.0, 4.0)], prov="AB",
            vendor_name="Nobody Knows Ltd.", invoice_number="NK-1", invoice_date="2026-10-08")  # fmt: skip
    return coded(d, inv_id=inv_id)


def everything():
    return [one_line(), split(), quebec(), usd(), credit(), unknown_supplier()]


def workbook(invoices, js=None, **kw):
    data, name, mime = jde_keying.build(invoices, js or settings(), lookup, batch=7, gl_names=NAMES, on=ON_DAY, **kw)
    assert name == "ap_coder_jde_keying_7.xlsx" and mime.endswith("spreadsheetml.sheet")
    return openpyxl.load_workbook(io.BytesIO(data))


def blocks(ws):
    """The sheet's vouchers: each a list of rows of cells, split at the blank rows under the column names."""
    out, block = [], []
    for row in ws.iter_rows(min_row=2, max_col=4):
        if all(c.value is None for c in row):
            if block:
                out.append(block)
            block = []
        else:
            block.append(row)
    return out + ([block] if block else [])


def values(block):
    return [[c.value for c in row] for row in block]


def field(block, label):
    """The cell beside a pay item's label."""
    for row in block:
        for cell, beside in zip(row, row[1:], strict=False):
            if cell.value == label:
                return beside
    raise AssertionError(label)


LINES = 11  # a block's rows above its G/L lines: the title, nine rows of fields and "G/L distribution"


def lines_and_check(block):
    """The G/L lines and the check line of a block, as values."""
    rows = values(block)[LINES:]
    return rows[: [r[0] for r in rows].index("Check") + 1]


def said(block, label):
    """The warnings or notes under a block's check line, each as one text."""
    out: list[str] = []
    for row in values(block):
        if row[0] == label:
            out.append(row[1])
        elif out and row[0] is None and row[1]:
            out[-1] += " " + row[1]
    return out


def test_a_one_line_gst_voucher_is_a_block_of_the_pay_item_its_line_and_a_check():
    wb = workbook([one_line()])
    assert wb.sheetnames == [jde_keying.SHEET, jde_keying.NOT_READY]
    ws = wb[jde_keying.SHEET]
    assert [c.value for c in ws[1]] == ["Account number", "Account description", "Amount", "Explanation -Remark-"]
    (block,) = blocks(ws)
    assert values(block) == [
        ["Voucher 1 of 1", "AP Coder invoice 1", None, None],
        ["Supplier number", "40417", "Supplier name", "Prairie Office Supply Ltd."],
        ["Company", "00001", "Invoice number", "POS-3301"],
        ["Invoice date", dt.datetime(2026, 10, 2), "G/L date", dt.datetime(2026, 10, 2)],
        ["Currency", "CAD", "Gross amount", 252],
        ["Payment terms", "N30", "Remark", "Fibre line October"],
        ["Due date", dt.datetime(2026, 11, 1), "PO number", None],
        ["Tax explanation code", "V", "Tax rate/area", "AB-GST"],
        ["Service/Tax date", dt.datetime(2026, 10, 2), "(the tax area's rate on this date)", None],
        ["Tax amount", 12, "Taxable amount", 240],
        ["G/L distribution", None, None, None],
        [f"{HQ}.6420.2210", "Data lines", 240, "Fibre line October"],
        ["Check", "G/L lines + recovered tax = gross", 240, "240.00 + 12.00 = 252.00: balanced"],
    ]


def test_codes_are_text_cells_amounts_are_numbers_and_dates_are_dates():
    """A business unit, an object account, a PO number and a supplier number keep their leading zeros: each is a text
    cell (read back by its type), formatted as text so that typing in the cell keeps it one."""
    ws = workbook([one_line(), split(), quebec()])[jde_keying.SHEET]
    first, second, third = blocks(ws)
    po = field(third, "PO number")
    assert (po.value, po.data_type, po.number_format) == ("00052316", "s", "@")
    supplier = field(third, "Supplier number")
    assert (supplier.value, supplier.data_type, supplier.number_format) == ("5512", "s", "@")
    accounts = [row[0] for row in second[LINES : LINES + 3]]
    assert [a.value for a in accounts] == [f"{HQ}.6420.2210", f"{HQ}.0042", f"{IT}.6431"]
    assert all(a.data_type == "s" and a.number_format == "@" for a in accounts)
    assert field(third, "Tax explanation code").data_type == field(third, "Tax rate/area").data_type == "s"
    for label in ("Gross amount", "Taxable amount", "Tax amount"):
        cell = field(first, label)
        assert cell.data_type == "n" and cell.number_format == "#,##0.00", label
    amount = second[LINES][2]
    assert (amount.value, amount.data_type, amount.number_format) == (100, "n", "#,##0.00")
    for label in ("Invoice date", "G/L date"):
        cell = field(first, label)
        assert cell.is_date and cell.value == dt.datetime(2026, 10, 2) and cell.number_format == "yyyy-mm-dd"
    company = field(first, "Company")
    assert (company.value, company.data_type, company.number_format) == ("00001", "s", "@")


def test_a_voucher_split_across_two_business_units_has_a_line_each_with_its_remark_cut_at_a_word_end():
    (block,) = blocks(workbook([split()])[jde_keying.SHEET])
    assert lines_and_check(block) == [
        [f"{HQ}.6420.2210", "Data lines", 100, "Courier to the north office"],
        [f"{HQ}.0042", "Office supplies", 200, "Toner"],
        [f"{IT}.6431", "Courier", 300, "Same-day courier"],
        ["Check", "G/L lines + recovered tax = gross", 600, "600.00 + 78.00 = 678.00: balanced"],
    ]
    assert field(block, "Remark").value == "Courier to the north office"  # the first line's, at a word end (B-2617)
    assert (field(block, "Taxable amount").value, field(block, "Tax amount").value) == (600, 78)
    assert (field(block, "Tax explanation code").value, field(block, "Tax rate/area").value) == ("V", "ON-HST")


def test_a_line_without_a_remark_is_keyed_with_its_description_cut_at_a_word_end():
    """B-2617: a line with no remark of its own was keyed with its description cut at 30 characters mid-word
    ("Professional consulting servic"), on the sheet and in the batch files' explanation (VNEXA). It is cut at a word
    end within 30 (``remark.fit``)."""
    final = one_line()["final_output"]
    final["line_items"][0]["description"] = "Professional consulting services in October"
    invoice = coded({k: v for k, v in final.items() if k != "gl_distribution"})
    (block,) = blocks(workbook([invoice])[jde_keying.SHEET])
    assert lines_and_check(block)[0][3] == "Professional consulting"
    files = jde_zfiles.export_batch([invoice], settings(), lookup, batch=7, on=ON_DAY)
    (dist,) = csv.DictReader(io.StringIO(files[jde_zfiles.DIST_FILE].decode()))
    assert dist["VNEXA"] == "Professional consulting"


def test_a_line_with_a_remark_of_its_own_is_on_the_sheet_with_it():
    """D-213: the "Explanation -Remark-" column and the pay item's Remark carry the line's remark, fitted to 30
    characters at a word end; a line without one its description, at a word end too (B-2617)."""
    invoice = split()
    lines = invoice["final_output"]["line_items"]
    lines[0].update(remark="KT Oct.parcels 3-1-204", remark_from="person")
    lines[2].update(remark="same-day courier for the north office", remark_from="person")
    (block,) = blocks(workbook([invoice])[jde_keying.SHEET])
    assert [row[3] for row in lines_and_check(block)[:3]] == [
        "KT Oct.parcels 3-1-204", "Toner", "same-day courier for the north"]  # fmt: skip
    assert field(block, "Remark").value == "KT Oct.parcels 3-1-204"  # the first line's
    files = jde_zfiles.export_batch([invoice], settings(remarks=jde_settings.REMARKS_TYPED), lookup, batch=7, on=ON_DAY)
    dist = list(csv.DictReader(io.StringIO(files[jde_zfiles.DIST_FILE].decode())))
    assert [r["VNEXR"] for r in dist] == [row[3] for row in lines_and_check(block)[:3]]


def test_a_remark_the_person_cleared_is_keyed_empty_on_the_sheet_and_in_the_files():
    """B-2489: a remark the person emptied on purpose (D-229) was keyed as the line's description cut at 30 (the
    sheet's Explanation -Remark-, VNEXA and VNEXR): the line's remark was copied to its G/L line only when it had
    text, so ``line_remark`` never saw it was cleared."""
    invoice = one_line()
    invoice["final_output"]["line_items"][0].update(remark="", remark_from="person")
    (block,) = blocks(workbook([invoice])[jde_keying.SHEET])
    assert lines_and_check(block)[0][3] in ("", None)
    files = jde_zfiles.export_batch([invoice], settings(remarks=jde_settings.REMARKS_TYPED), lookup, batch=7, on=ON_DAY)
    (dist,) = csv.DictReader(io.StringIO(files[jde_zfiles.DIST_FILE].decode()))
    assert (dist["VNEXA"], dist["VNEXR"]) == ("", "")


def test_a_batch_made_earlier_is_checked_against_the_open_period_on_its_own_day():
    """B-2490: with the export day as the G/L date, a voucher's check asked the open period about today while the
    sheet and the files key the batch's day: a batch of 30 October rebuilt in November was ready with its G/L date
    30 October in a closed period, and with October still the open period it was "not ready" for today's date,
    which it would not key."""
    day = dt.date(2026, 10, 30)
    invoice = one_line()
    closed = settings(gl_date=jde_settings.GL_DATE_EXPORT, open_from="2026-11-01",
                      closed_period=jde_settings.CLOSED_HOLD)  # fmt: skip
    ready, held = jde_keying.vouchers([invoice], closed, lookup, on=day)
    assert not ready and "G/L date 2026-10-30 is in a closed period" in held[0].why[0]
    report = jde.dry_run([invoice], closed, lookup, on=day)
    assert not report["vouchers"] and "G/L date 2026-10-30 is in a closed period" in report["held"][0]["reasons"][0]

    october = settings(gl_date=jde_settings.GL_DATE_EXPORT, open_from="2026-10-01", open_to="2026-10-31")
    ready, held = jde_keying.vouchers([invoice], october, lookup, on=day)
    assert not held and ready[0].gl_date == day
    report = jde.dry_run([invoice], october, lookup, on=day)
    assert not report["held"] and report["vouchers"][0]["pay_items"][0]["dates"].startswith("invoice ")
    files = jde_zfiles.export_batch([invoice], october, lookup, batch=7, on=day)
    (header,) = csv.DictReader(io.StringIO(files[jde_zfiles.HEADER_FILE].decode()))
    assert header["VLDGJ"] == str(jde_formats.julian(day))


def test_quebec_with_the_qst_in_the_expense_shows_the_gst_on_the_pay_item_and_the_qst_in_the_line():
    (block,) = blocks(workbook([quebec()])[jde_keying.SHEET])
    assert (field(block, "Gross amount").value, field(block, "Taxable amount").value) == (1425.69, 1240)
    assert (field(block, "Tax amount").value, field(block, "Tax rate/area").value) == (62, "GSTONLY")
    assert lines_and_check(block) == [
        [f"{IT}.6420.2210", "Data lines", 1363.69, "Fibre line October"],  # 1,240.00 and its QST 123.69
        ["Check", "G/L lines + recovered tax = gross", 1363.69, "1,363.69 + 62.00 = 1,425.69: balanced"],
    ]


def test_a_usd_voucher_and_a_credit_note():
    foreign, minus = blocks(workbook([usd(), credit()])[jde_keying.SHEET])
    assert (field(foreign, "Currency").value, field(foreign, "Gross amount").value) == ("USD", 500)
    assert field(foreign, "Taxable amount").value is None and field(foreign, "Tax amount").value is None  # no tax
    assert field(foreign, "Tax explanation code").value == "E"
    assert lines_and_check(foreign)[-1][2:] == [500, "500.00 + 0.00 = 500.00: balanced"]
    assert (field(minus, "Gross amount").value, field(minus, "Taxable amount").value) == (-252, -240)
    assert field(minus, "Tax amount").value == -12 and field(minus, "Payment terms").value == "none (a credit)"
    assert field(minus, "Due date").value == dt.datetime(2026, 10, 8)  # a credit: its own date
    assert lines_and_check(minus) == [
        [f"{HQ}.6420.2210", "Data lines", -240, "Credit for September"],
        ["Check", "G/L lines + recovered tax = gross", -240, "-240.00 - 12.00 = -252.00: balanced"],
    ]


def meal(inv_id=7):
    """Alberta: a meal and a room, GST on both; half the GST on the meal is not claimed (D-90)."""
    from tests.erp.test_jde_gl_mode import _setup as with_meals

    lines = [line(1, 100.0, "6300", ["GST"], desc="Team lunch", cc=HQ),
             line(2, 100.0, "6431", ["GST"], desc="Room", cc=HQ)]  # fmt: skip
    d = doc(lines, [tl("GST", "", 0.05, 200.0, 10.0)], prov="AB", vendor_name="Prairie Office Supply Ltd.",
            invoice_number="POS-3340", invoice_date="2026-10-07")  # fmt: skip
    return coded(d, with_meals(meals=["6300"]), inv_id)


def with_pst(inv_id=8):
    """British Columbia: GST recovered, the PST in the expense line (code C)."""
    d = doc([line(1, 100.0, "6431", ["GST", "PST"], desc="Parcels", cc=HQ)],
            [tl("GST", "", 0.05, 100.0, 5.0), tl("PST", "BC", 0.07, 100.0, 7.0)], prov="BC",
            vendor_name="Lakehead Courier Inc.", invoice_number="LC-00950", invoice_date="2026-10-07",
            po_number="4500078813")  # fmt: skip
    return coded(d, inv_id=inv_id)


def test_what_a_person_would_have_to_work_out_is_said_under_the_voucher():
    """The meals' half and where it is, what the tax amount holds under code C, a tax that is not recovered, the
    currency the amounts are typed in and the rate, a PO number JD Edwards' field cannot hold."""
    rates = {"USD": 1.37}
    eaten, sales_tax, qc, foreign = blocks(
        workbook([meal(), with_pst(), quebec(), usd()], fx_rates=rates)[jde_keying.SHEET])  # fmt: skip
    assert (field(eaten, "Tax amount").value, field(eaten, "Taxable amount").value) == (7.5, 200)
    assert lines_and_check(eaten)[0][2] == 102.5 and said(eaten, "Warning") == []
    assert said(eaten, "Note") == [
        "Meals: half the tax on meals (2.50) is not claimed. It is inside G/L line 1, and the tax amount is the "
        "claimed part only: less than the area's rate on the taxable amount."
    ]
    assert (field(sales_tax, "Tax explanation code").value, field(sales_tax, "Tax amount").value) == ("C", 12)
    assert lines_and_check(sales_tax)[-1][3] == "107.00 + 5.00 = 112.00: balanced"
    assert said(sales_tax, "Note") == [
        "The tax amount 12.00 is 5.00 that JD Edwards recovers and 7.00 of PST that stays inside the G/L lines (code "
        "C: the tax area's sales tax).",
        "PO number 4500078813 is longer than the 8 characters JD Edwards' purchase order field holds: it cannot be "
        "typed there as it is.",
    ]
    assert said(qc, "Note") == [
        "The QST (123.69) is not recovered: it is inside the G/L lines, not in the tax or taxable amount."
    ]
    assert said(foreign, "Note") == [
        "USD voucher: type the amounts as shown, in USD (foreign entry), not in CAD. AP Coder's rate is 1.37 CAD for "
        "1 USD (Settings → Review; the batch file sends it): leave JD Edwards' own rate unless told to type one."
    ]
    (no_rate,) = blocks(workbook([usd()])[jde_keying.SHEET])
    assert said(no_rate, "Note")[0].endswith("not in CAD. JD Edwards takes the exchange rate from its own table.")
    # No row of a note is wider than the three columns beside its label, and a plain voucher has none.
    assert all(len(row[1]) <= jde_keying.NOTE_WIDTH for b in (eaten, sales_tax, qc, foreign) for row in values(b)
               if row[0] in ("Note", None) and row[1])  # fmt: skip
    (plain,) = blocks(workbook([one_line()])[jde_keying.SHEET])
    assert plain[-1][0].value == "Check"


def test_a_gst_the_tax_setup_does_not_recover_is_warned_of_on_the_voucher():
    """B-2150 on the sheet: the GST kept in the expense under code V goes with the exempt code and a warning."""
    d = {k: v for k, v in one_line()["final_output"].items() if k != "gl_distribution"}
    (block,) = blocks(workbook([coded(d, _setup(GST=TaxTreatment("GST", "expense_to_line")))])[jde_keying.SHEET])
    assert (field(block, "Tax explanation code").value, field(block, "Tax rate/area").value) == ("E", "AB-GST")
    assert field(block, "Tax amount").value is None and field(block, "Taxable amount").value is None
    assert lines_and_check(block)[-1][2:] == [252, "252.00 + 0.00 = 252.00: balanced"]
    assert said(block, "Warning") == [
        "The GST (12.00) is not recovered: GL accounts & tax keeps it in the expense, so the voucher claims no input "
        "tax credit for it. If that is not meant, set it to recoverable in GL accounts & tax (or ask the pilot "
        "tester), then save the invoice again."
    ]
    assert [row[0].font.bold for row in block if row[0].value == "Warning"] == [True]


def test_the_tax_coded_to_gl_accounts_is_a_line_of_its_own_and_no_tax_on_the_pay_item():
    """With JD Edwards' Amounts set to the tax on G/L lines (D-93), the sheet says the same as the batch files."""
    js = jde_settings.JdeSettings(default_bu="0000900")  # the tax account's business unit
    (block,) = blocks(workbook([one_line()], js)[jde_keying.SHEET])
    assert field(block, "Tax explanation code").value == "E" and field(block, "Tax rate/area").value is None
    assert field(block, "Taxable amount").value is None
    assert lines_and_check(block) == [
        [f"{HQ}.6420.2210", "Data lines", 240, "Fibre line October"],
        ["0000900.2310", None, 12, "GST 5% (recoverable)"],
        ["Check", "G/L lines + recovered tax = gross", 252, "252.00 + 0.00 = 252.00: balanced"],
    ]


def test_an_invoice_a_jde_check_holds_is_on_the_not_ready_sheet_with_why():
    wb = workbook(everything(), left_out={5: ["already posted to JD Edwards through the API"]})
    ready = blocks(wb[jde_keying.SHEET])
    assert [b[0][0].value for b in ready] == [f"Voucher {n} of 4" for n in (1, 2, 3, 4)]
    assert [b[0][1].value for b in ready] == [f"AP Coder invoice {n}" for n in (1, 2, 3, 4)]
    held = [[c.value for c in row] for row in wb[jde_keying.NOT_READY].iter_rows()]
    assert held[0] == ["AP Coder invoice", "Supplier number", "Supplier name", "Invoice number", "Invoice date",
                       "Gross amount", "Currency", "Why it is not ready"]  # fmt: skip
    assert held[1] == [5, "40417", "Prairie Office Supply Ltd.", "POS-CN-12", dt.datetime(2026, 10, 8), -252, "CAD",
                       "already posted to JD Edwards through the API"]  # fmt: skip
    assert held[2][:7] == [6, None, "Nobody Knows Ltd.", "NK-1", dt.datetime(2026, 10, 8), 84, "CAD"]
    assert "no JDE supplier number" in held[2][7]
    assert wb[jde_keying.NOT_READY]["B2"].data_type == "s"
    # Every invoice is on one sheet or the other: none is dropped.
    assert len(ready) + len(held) - 1 == len(everything())


def test_the_sheet_prints_with_its_column_names_on_each_page_and_no_voucher_cut_by_a_page():
    many = [one_line(n) for n in range(1, 9)] + [split(9), one_line(10)]
    ws = workbook(many)[jde_keying.SHEET]
    assert ws.freeze_panes == "A2" and ws.print_title_rows == "$1:$1"
    assert ws.page_setup.orientation == "portrait" and ws.sheet_properties.pageSetUpPr.fitToPage
    assert (ws.page_setup.fitToWidth, ws.page_setup.fitToHeight) == (1, 0)
    assert [ws.column_dimensions[c].width for c in "ABCD"] == jde_keying.WIDTHS
    breaks = [b.id for b in ws.row_breaks.brk]
    assert breaks  # ten vouchers do not fit a page
    starts = [block[0][0].row for block in blocks(ws)]
    assert all(row + 1 in starts for row in breaks)  # a page ends on the blank row above a voucher
    page_ends = [1, *breaks, ws.max_row]
    assert all(end - start <= jde_keying.ROWS_A_PAGE for start, end in zip(page_ends, page_ends[1:], strict=False))


def long_voucher(inv_id, count=130):
    """Alberta, 130 lines: more than a printed page holds."""
    lines = [line(n, 10.0, "6431", ["GST"], desc=f"Parcel {n}", cc=HQ) for n in range(1, count + 1)]
    taxes = [tl("GST", "", 0.05, 10.0 * count, 0.5 * count)]
    d = doc(lines, taxes, prov="AB", vendor_name="Lakehead Courier Inc.", invoice_number=f"LC-{inv_id:05}",
            invoice_date="2026-10-05")  # fmt: skip
    return coded(d, inv_id=inv_id)


def test_no_stretch_between_page_breaks_is_longer_than_a_page_whatever_the_vouchers():
    """B-2147: the count of rows on the printed page wrapped back to nothing without a page break being written
    (a voucher ending on the page's last rows), so the next vouchers ran on and a page ended inside one. A voucher
    that fits a page is never cut; one longer than a page is cut between G/L lines only, its fields said again."""
    many = [split(n) if n % 3 == 0 else one_line(n) for n in range(1, 40)]
    many += [long_voucher(40), one_line(41), split(42)]
    ws = workbook(many)[jde_keying.SHEET]
    breaks = sorted(b.id for b in ws.row_breaks.brk)
    page_ends = [1, *breaks, ws.max_row]
    assert max(end - start for start, end in zip(page_ends, page_ends[1:], strict=False)) <= jde_keying.ROWS_A_PAGE
    found = blocks(ws)
    assert len(found) == 42
    for block in found:
        first, last = block[0][0].row, block[-1][0].row
        inside = [b for b in breaks if first <= b < last]
        if block is not found[39]:
            assert not inside, block[0][0].value  # a voucher that fits a page is on one page
            continue
        assert len(inside) >= 3  # 130 lines: four pages or more
        rows = {row[0].row: row for row in block}
        for b in inside:  # each page ends on a G/L line and the next begins with the voucher's fields again
            assert rows[b][0].value == f"{HQ}.6431"
            assert [c.value for c in rows[b + 1][:2]] == ["Voucher 40 of 42, continued", "AP Coder invoice 40"]
            assert [c.value for c in rows[b + 2][:2]] == ["Supplier number", "600233"]
        assert [row[3].value for row in block if row[0].value == f"{HQ}.6431"] == [f"Parcel {n}" for n in range(1, 131)]
        assert [row[0].value for row in block].count("Check") == 1 and block[-1][0].value == "Check"
        assert [row[0].value for row in block].count("Voucher 40 of 42") == 1


def test_text_that_looks_like_a_formula_is_kept_as_text():
    final = {k: v for k, v in one_line()["final_output"].items() if k != "gl_distribution"}
    final["line_items"][0]["description"] = "+1 800 555 0100"
    inv = coded({**final, "vendor_name": "=HYPERLINK(1)"})
    data, _, _ = jde_keying.build([inv], settings(), lambda final: "40417", gl_names=NAMES)
    (block,) = blocks(openpyxl.load_workbook(io.BytesIO(data))[jde_keying.SHEET])
    name, remark = field(block, "Supplier name"), block[LINES][3]
    assert (name.value, name.data_type, name.quotePrefix) == ("=HYPERLINK(1)", "s", True)
    assert (remark.value, remark.data_type, remark.quotePrefix) == ("+1 800 555 0100", "s", True)


def test_the_same_invoices_give_the_same_sheet_every_time():
    def cells(wb):
        return [[(c.value, c.data_type, c.number_format) for c in row] for ws in wb for row in ws.iter_rows()]

    assert cells(workbook(everything())) == cells(workbook(everything()))
    # The G/L date of the export day is the batch's day, not the day the sheet is downloaded again.
    (block,) = blocks(workbook([one_line()], settings(gl_date=jde_settings.GL_DATE_EXPORT))[jde_keying.SHEET])
    assert field(block, "G/L date").value == dt.datetime(2026, 10, 9)


def test_the_sheet_and_the_batch_files_say_the_same():
    """The sheet's figures are the voucher's own: what the Z-files of the same invoices hold."""
    js = settings()
    invoices = [one_line(), split(), quebec(), usd(), credit()]
    files = jde_zfiles.export_batch(invoices, js, lookup, batch=7, on=ON_DAY)
    heads = list(csv.DictReader(io.StringIO(files[jde_zfiles.HEADER_FILE].decode())))
    dist = list(csv.DictReader(io.StringIO(files[jde_zfiles.DIST_FILE].decode())))
    ready, held = jde_keying.vouchers(invoices, js, lookup, gl_names=NAMES, on=ON_DAY)
    assert not held
    for v, head in zip(ready, heads, strict=True):
        cents = lambda x: str(round((x or 0) * 100))  # noqa: E731
        foreign = v.currency != "CAD"
        tax = (head["VLCTXA"], head["VLCTAM"]) if foreign else (head["VLATXA"], head["VLSTAM"])
        assert tax == (cents(v.taxable), cents(v.tax))
        assert (head["VLAN8"], head["VLVINV"], head["VLEXR1"], head["VLTXA1"]) == (
            v.supplier_number, v.invoice_number, v.tax_code, v.tax_area)  # fmt: skip
        assert head["VLDGJ"] == str(jde_formats.julian(v.gl_date)) and head["VLPO"] == v.po_number
    typed = [(li.account, cents(li.amount), li.remark) for v in ready for li in v.lines]
    assert typed == [(r["VNANI"], r["VNAA"] or r["VNACR"], r["VNEXA"]) for r in dist]


def demo(tmp_path, template):
    """The demo's two approved invoices on a copy of ``cost_centers_demo_template``, the first ready for JD Edwards
    and the second held back (its supplier number is not an address number); the dashboard on it."""
    from tests.webclient import client_for

    store = copy_database(template, tmp_path / "private" / "ap_coder.db")
    ready = store.unexported_approved()
    northwind, chinook = (next(i for i in ready if i["vendor_name"].startswith(name)) for name in ("North", "Chinook"))
    assert len(ready) == 2
    js = jde_settings.load(store)
    js.default_bu = "HQ"  # the tax account's business unit (the tax coded to G/L accounts: D-93)
    js.an8_overrides = {vendor_key(chinook["vendor_name"]): "C-41"}
    jde_settings.save(store, js)
    return store, client_for(store), northwind, chinook


def test_the_exports_page_offers_the_keying_sheet_and_downloads_it_for_a_batch(tmp_path, cost_centers_demo_template):
    from tests.webclient import follow, post

    store, client, northwind, chinook = demo(tmp_path, cost_centers_demo_template)
    page = client.get(f"/exports?fmt={jde_keying.FORMAT}").text
    assert "JD Edwards keying sheet</a>" in page and exports.FORMATS[jde_keying.FORMAT].split(":")[0] in page
    text = follow(client, post(client, "/exports/create", {"fmt": jde_keying.FORMAT, "ids": [northwind["id"]]}))
    (batch,) = store.export_batches()
    assert batch["format"] == jde_keying.FORMAT and store.batch_invoice_ids(batch["id"]) == [northwind["id"]]
    assert "Batch 1 created with 1 invoice. Download it below." in text and "not ready for JD Edwards" not in text
    assert "while typing each voucher into JD Edwards" in text and "Import this file into your ERP" not in text
    assert f"/exports/batches/{batch['id']}/download?fmt={jde_keying.FORMAT}" in text
    answer = client.get(f"/exports/batches/{batch['id']}/download?fmt={jde_keying.FORMAT}")
    assert answer.status_code == 200 and f"ap_coder_jde_keying_{batch['id']}.xlsx" in answer.headers[
        "content-disposition"]  # fmt: skip
    wb = openpyxl.load_workbook(io.BytesIO(answer.content))
    (block,) = blocks(wb[jde_keying.SHEET])
    assert field(block, "Supplier number").value == "10023"
    assert field(block, "Supplier name").value == northwind["vendor_name"]
    assert any(str(row[0].value).startswith("CC400.") and row[1].value for row in block)  # an account, described
    check = next(row for row in block if row[0].value == "Check")  # (a note under it: the terms have no code)
    assert check[3].value.endswith(": balanced")
    assert list(wb[jde_keying.NOT_READY].iter_rows(min_row=2, values_only=True)) == []


def test_only_invoices_ready_for_jd_edwards_go_on_a_keying_batch_and_the_page_says_which_are_not(
    tmp_path, cost_centers_demo_template
):
    """B-2148: a keying batch took every ticked invoice, one that cannot be typed too (it left Ready to export,
    marked exported, with only the workbook's second sheet to say so), and a batch with nothing to type could be
    made. As for a JD Edwards batch, the page lists what is not ready before the batch is made, each with why and
    its invoice to open; only the ready ones go on the batch, and a batch of nothing is refused."""
    from tests.webclient import follow, post

    store, client, northwind, chinook = demo(tmp_path, cost_centers_demo_template)
    page = client.get(f"/exports?fmt={jde_keying.FORMAT}").text
    assert "1 invoice cannot go to JD Edwards yet and is left out of the" in page
    assert "is not a JDE address number" in page and f'<a href="/review/{chinook["id"]}"' in page
    held_box = page.split(f'name="ids" value="{chinook["id"]}"', 1)[1].split(">", 1)[0]
    assert "disabled" in held_box and "Export 1 invoice" in page
    # The held one alone: no batch of nothing.
    answer = post(client, "/exports/create", {"fmt": jde_keying.FORMAT, "ids": [chinook["id"]]})
    assert (
        answer.status_code == 400 and "None of the ticked invoices can go to JD Edwards yet" in answer.json()["error"]
    )
    assert store.export_batches() == []
    # Both ticked (a page drawn before the supplier number went wrong): the ready one goes, the other stays.
    both = {"fmt": jde_keying.FORMAT, "ids": [northwind["id"], chinook["id"]]}
    text = follow(client, post(client, "/exports/create", both))
    (batch,) = store.export_batches()
    assert store.batch_invoice_ids(batch["id"]) == [northwind["id"]]
    assert [i["id"] for i in store.unexported_approved()] == [chinook["id"]]
    assert "Batch 1 created with 1 invoice." in text
    assert "1 ticked invoice is not ready for JD Edwards and stays in Ready to export" in text
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/exports/batches/{batch['id']}/download").content))
    assert len(blocks(wb[jde_keying.SHEET])) == 1 and wb[jde_keying.NOT_READY].max_row == 1


def test_an_invoice_on_a_keying_sheet_says_so_and_undoing_the_batch_puts_it_back(tmp_path, cost_centers_demo_template):
    """An invoice on a keying sheet is not in JD Edwards until someone types it: where its export is said, it is "on
    keying sheet 1", not "exported"; the batch is undone like any other."""
    from ap_coder.web.pages.review import exported_reason
    from ap_coder.web.pages.statements import ap_status
    from tests.webclient import follow, post

    store, client, northwind, chinook = demo(tmp_path, cost_centers_demo_template)
    follow(client, post(client, "/exports/create", {"fmt": jde_keying.FORMAT, "ids": [northwind["id"]]}))
    assert jde_keying.keying_batches(store) == {1}
    page = client.get(f"/review/{northwind['id']}").text
    assert "On keying sheet 1 (to type into JD Edwards)" in page and "Exported in batch" not in page
    inv = store.get_invoice(northwind["id"])
    assert exported_reason(store, inv) == "it is on keying sheet 1: undo the batch on the To key into JDE page first"
    answer = post(client, f"/review/{northwind['id']}/undo-approve")
    assert answer.status_code == 400 and "it is on keying sheet 1" in answer.json()["error"]
    line = type("Line", (), {"invoice_id": inv["id"], "ap_status": "approved"})()
    assert ap_status(line, {inv["id"]: inv}, {1}) == "On keying sheet 1"
    assert ap_status(line, {inv["id"]: inv}) == "Exported (batch 1)"
    exports_page = client.get("/exports?batch=1").text
    assert "On keying sheet" in exports_page
    # Undone: back in Ready to export, and no longer on a sheet.
    text = follow(client, post(client, "/exports/batches/1/undo"))
    assert "Batch 1 undone" in text
    assert northwind["id"] in [i["id"] for i in store.unexported_approved()]
    assert jde_keying.keying_batches(store) == set()
    assert "On keying sheet" not in client.get(f"/review/{northwind['id']}").text


def test_a_keying_batchs_sheet_downloaded_again_keeps_its_vouchers_once_they_are_in_the_erp_register(
    tmp_path, cost_centers_demo_template
):
    """B-2149: the vouchers typed from a keying sheet come back in the ERP's invoice register (the voucher list
    imported): the same batch's sheet then listed each as "Not ready: already in the ERP", with nothing to type.
    What was keyed is the batch's record: its own vouchers are not checked against the register, as a JD Edwards
    batch's are not."""
    from tests.webclient import follow, post

    store, client, northwind, chinook = demo(tmp_path, cost_centers_demo_template)
    follow(client, post(client, "/exports/create", {"fmt": jde_keying.FORMAT, "ids": [northwind["id"]]}))

    def sheet():
        wb = openpyxl.load_workbook(io.BytesIO(client.get("/exports/batches/1/download").content))
        return ([values(b) for b in blocks(wb[jde_keying.SHEET])],
                list(wb[jde_keying.NOT_READY].iter_rows(min_row=2, values_only=True)))  # fmt: skip

    first = sheet()
    assert len(first[0]) == 1 and first[1] == []
    final = store.get_invoice(northwind["id"])["final_output"]
    store.import_erp_register([{"vendor_name": final["vendor_name"], "invoice_number": final["invoice_number"],
                                "total": final["grand_total"]}])  # fmt: skip
    assert sheet() == first
    # Another batch (made as Excel) has no keying sheet: its invoices may be in the ERP by then (B-2619).
    follow(client, post(client, "/exports/batches/1/undo"))
    follow(client, post(client, "/exports/create", {"fmt": "xlsx", "ids": [northwind["id"]]}))
    assert client.get(f"/exports/batches/2/download?fmt={jde_keying.FORMAT}").status_code == 409


def test_a_batch_is_downloaded_again_only_in_its_own_format_or_as_the_excel_workbook(
    tmp_path, cost_centers_demo_template
):
    """B-2619: "Download again" offered every format for any batch, so a keying-sheet batch (typed by hand) could be
    downloaded as JD Edwards batch files and loaded too: each voucher in JD Edwards twice. A batch goes again in its
    own format, or as the Excel workbook, which people read and no loader takes; any other is refused."""
    from tests.webclient import PAGE, follow, post

    store, client, northwind, _ = demo(tmp_path, cost_centers_demo_template)
    follow(client, post(client, "/exports/create", {"fmt": jde_keying.FORMAT, "ids": [northwind["id"]]}))
    (batch,) = store.export_batches()
    page = client.get(f"/exports?batch={batch['id']}").text
    offered = page.split('name="bfmt"', 1)[1].split("</select>", 1)[0]
    assert f'value="{jde_keying.FORMAT}"' in offered and 'value="xlsx"' in offered
    assert f'value="{jde_settings.FORMAT}"' not in offered and 'value="csv"' not in offered
    assert 'value="custom"' not in offered
    for fmt in (jde_settings.FORMAT, "csv", "custom"):
        answer = client.post(f"/exports/batches/{batch['id']}/download?fmt={fmt}", headers=PAGE)
        assert answer.status_code == 409 and "twice" in answer.text, fmt
    assert client.get(f"/exports/batches/{batch['id']}/download?fmt=xlsx").status_code == 200
    assert client.get(f"/exports/batches/{batch['id']}/download?fmt={jde_keying.FORMAT}").status_code == 200
    # Asked for another format in the address, the page offers the batch's own
    page = client.get(f"/exports?batch={batch['id']}&bfmt={jde_settings.FORMAT}").text
    assert f'action="/exports/batches/{batch["id"]}/download?fmt={jde_settings.FORMAT}"' not in page


def test_the_keying_sheet_is_offered_only_where_jd_edwards_is_shown(store):
    from ap_coder.web.pages import exports as exports_page

    store.set_setting(jde_settings.SHOW_SETTING, "0")
    assert not {jde_settings.FORMAT, jde_keying.FORMAT} & set(exports_page.shown_formats(store))
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    assert {jde_settings.FORMAT, jde_keying.FORMAT} <= set(exports_page.shown_formats(store))


def test_a_jd_edwards_batch_has_no_keying_sheet_so_no_voucher_is_typed_too(tmp_path, monkeypatch):
    """A JD Edwards batch's vouchers are loaded from its files or posted through the API: it has no keying sheet,
    before its vouchers are posted or after, so none is typed too (B-2619; before, its sheet listed a voucher posted
    through the API as Not ready and the others to type, though the file may have been loaded, D-210)."""
    from ap_coder.erp import jde_ais, jde_sync
    from tests.erp.test_jde_post import batch_of
    from tests.fake_ais import PASSWORD, FakeAis
    from tests.webclient import client_for, post

    monkeypatch.setattr(jde_ais, "RETRY_PAUSE", 0)
    monkeypatch.setattr(jde_ais, "env_path", lambda: tmp_path / ".env")
    monkeypatch.setenv(jde_ais.PASSWORD_ENV, PASSWORD)
    jde_sync.forget_cache()
    with FakeAis() as ais:
        store, batch = batch_of(tmp_path, ais)
        client = client_for(store)
        assert client.get(f"/exports/batches/{batch}/download?fmt={jde_keying.FORMAT}").status_code == 409
        for step in ("dry-run", "post"):
            post(client, f"/exports/batches/{batch}/jde-api/{step}")
            assert client.app.state.jobs.get("jde-api").wait(30)
        assert client.get(f"/exports/batches/{batch}/download?fmt={jde_keying.FORMAT}").status_code == 409


def test_a_keying_sheet_batch_typed_with_code_b_counts_as_jd_edwards_accruing_the_pst(tmp_path):
    """B-2153: the Self-assessment report knew only a batch made as Z-files for one whose PST JD Edwards accrues
    itself (code B): a voucher typed from a keying sheet with code B was listed to book again by journal entry."""
    from ap_coder.coding import taxreturn
    from ap_coder.core.store import Store
    from tests.conftest import SAMPLES
    from tests.erp.test_jde import SK
    from tests.erp.test_jde import _invoice as sample

    store = Store(tmp_path / "private" / "ap_coder.db")
    final = sample(SK)["final_output"]  # Saskatchewan, the PST not charged: self-assessed
    final["tax_lines"] = [t for t in final["tax_lines"] if t["tax_type"] != "PST"]
    final["tax_total"] = sum(t["tax_amount"] for t in final["tax_lines"])
    final["grand_total"] = round(final["subtotal"] + final["tax_total"], 2)
    for li in final["line_items"]:
        li["taxes_applied"], li["tax_exempt"] = ["GST"], []
    ids = []
    for _ in range(2):
        ids.append(store.add_invoice(SAMPLES / f"{SK}.pdf", final, {"requires_review": True}))
        store.approve_invoice(ids[-1], final, "Pat Tester")
    jde_settings.save(store, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX))
    day = dt.date.fromisoformat(final["invoice_date"])
    before = taxreturn.setup_key(store)
    store.create_export_batch([ids[0]], jde_keying.FORMAT, actor="Pat Tester")
    assert taxreturn.setup_key(store) != before  # an answer kept for the page is worked out again
    notes = {s.invoice_id: s.note for s in taxreturn.self_assessment(store, day, day)}
    assert notes == {ids[0]: taxreturn.JDE_ACCRUES, ids[1]: taxreturn.JDE_WILL_ACCRUE}
    store.create_export_batch([ids[1]], "xlsx", actor="Pat Tester")  # an Excel batch: not in JD Edwards
    assert {s.invoice_id: s.note for s in taxreturn.self_assessment(store, day, day)}[ids[1]] == ""


def test_with_the_prototype_set_up_and_the_made_up_chart_a_one_line_gst_invoice_is_on_the_keying_sheet(tmp_path):
    """The department's way in one step (`jde_prototype.use_prototype`): JD Edwards shown, the tax on the pay item with
    code V and a tax rate/area, the QST not recovered, the account the line's own string. With a new data folder's
    defaults (tax coded to G/L lines, JD Edwards hidden) the same invoice was held back from the sheet."""
    from ap_coder.bench import jde_company, jde_exports
    from ap_coder.core.store import Store
    from ap_coder.ops import chart_cmd
    from ap_coder.web.pages import exports as exports_page

    store = Store(tmp_path / "private" / "ap_coder.db")
    books = tmp_path / "books"
    jde_exports.write_all(books)
    chart_cmd.import_files(store, books / jde_exports.CHART_FILE, books / jde_exports.UNITS_FILE)
    pairs = store.account_pairs()
    unit = pairs.business_units()[0]
    code = next(c for c in pairs.accounts_of(unit) if pairs.offered(unit, c) and "." in c)
    final = coded(doc([line(1, 240.0, code, ["GST"], desc="Fibre line October", cc=unit)],
                      [tl("GST", "", 0.05, 240.0, 12.0)], prov="AB", vendor_name="Prairie Office Supply Ltd.",
                      invoice_number="POS-3301", invoice_date="2026-10-02"))["final_output"]  # fmt: skip
    store.import_vendor_master([{"vendor_name": final["vendor_name"], "erp_id": "40417"}])
    inv = store.add_invoice(tmp_path / "a.pdf", final, {})
    store.approve_invoice(inv, final, "Jane")

    def sheet():
        batch = store.create_export_batch([inv], jde_keying.FORMAT)
        wb = openpyxl.load_workbook(io.BytesIO(exports_page.batch_file(store, batch, jde_keying.FORMAT)[0]))
        store.undo_export_batch(batch)
        return blocks(wb[jde_keying.SHEET]), list(wb[jde_keying.NOT_READY].iter_rows(min_row=2, values_only=True))

    assert not jde_settings.in_use(store) and not exports_page.shown_formats(store).count(jde_keying.FORMAT)
    ready, held = sheet()  # a new data folder: the tax on G/L lines, whose tax account has no business unit
    assert len(held) == 1 and "has no JDE account" in held[0][7]

    js = jde_prototype.use_prototype(store, actor="Setup")
    # the page that hands vouchers over opens on the keying sheet (B-2279), unless a format was chosen before
    assert store.get_setting("export_format") == jde_keying.FORMAT
    store.set_setting("export_format", "csv")
    jde_prototype.use_prototype(store, actor="Setup")
    assert store.get_setting("export_format") == "csv"
    assert jde_settings.load(store) == js == jde_prototype.prototype_settings() and jde_settings.in_use(store)
    assert jde_keying.FORMAT in exports_page.shown_formats(store)
    assert store.tax_treatments()["QST"].treatment == "expense_to_line"
    (block,), held = sheet()
    assert held == []
    assert (field(block, "Tax explanation code").value, field(block, "Tax rate/area").value) == (
        "V", jde_company.TAX_AREA)  # fmt: skip
    assert (field(block, "Taxable amount").value, field(block, "Tax amount").value) == (240, 12)
    assert lines_and_check(block) == [
        [f"{unit}.{code}", pairs.description(unit, code) or None, 240, "Fibre line October"],
        ["Check", "G/L lines + recovered tax = gross", 240, "240.00 + 12.00 = 252.00: balanced"],
    ]
    jde_settings.show(store, False)
    assert not jde_settings.in_use(store)


def test_a_warning_given_for_a_voucher_is_said_first_under_it_and_under_no_other():
    """A tax ID that differs from the supplier list's, approved by one person alone (D-219): said on that voucher."""
    note = "Tax ID differs from the supplier list: confirm before paying."
    ws = workbook([one_line(), split()], warned={1: [note]})[jde_keying.SHEET]
    first, second = blocks(ws)
    assert said(first, "Warning")[0] == note and note not in said(second, "Warning")


def test_the_header_block_carries_the_bank_account_once_bank_accounts_are_entered():
    """D-220: no bank account entered, the block is as it was; with one, each voucher says its G/L bank account as
    typed (the account's cash GL account, else its code), and a voucher with none says so."""
    plain = blocks(workbook([one_line()])[jde_keying.SHEET])[0]
    assert len(lines_and_check(plain)) and "G/L bank account" not in [row[0] for row in values(plain)]
    paid, other = one_line(), split()
    paid["final_output"]["pay_from_account"] = "CAD-OP"
    accounts = {"CAD-OP": {"code": "CAD-OP", "name": "Operating", "gl_account": "100.1110"},
                "100.1112.PAY": {"code": "100.1112.PAY", "name": "Payroll", "gl_account": ""}}  # fmt: skip
    first, second = blocks(workbook([paid, other], bank_accounts=accounts)[jde_keying.SHEET])
    assert (field(first, "G/L bank account").value, field(first, "Bank account").value) == ("100.1110", "Operating")
    assert field(first, "G/L bank account").number_format == "@"  # a text cell: typed as it is
    assert field(second, "G/L bank account").value is None
    assert any("No bank account is entered for CAD" in text for text in said(second, "Warning"))
    other["final_output"]["pay_from_account"] = "100.1112.PAY"
    _, second = blocks(workbook([paid, other], bank_accounts=accounts)[jde_keying.SHEET])
    assert field(second, "G/L bank account").value == "100.1112.PAY"  # no cash GL account: the code as keyed


def test_a_supplier_put_on_hold_after_approval_is_not_ready_for_jd_edwards(tmp_path, cost_centers_demo_template):
    """B-2340: an approved invoice whose supplier was put on hold since (in AP Coder's vendor list, or by a hold code
    in JD Edwards' supplier master) still went on a keying sheet or a JD Edwards batch as ready: only the API looked
    at the hold. It is now not ready, with the hold's reason, in both formats."""
    from ap_coder.web.pages.exports import jde_check
    from tests.webclient import post

    store, client, northwind, _chinook = demo(tmp_path, cost_centers_demo_template)
    vendor = store.get_vendor(store.get_invoice(northwind["id"])["vendor_key"])
    store.save_vendor(vendor["vendor_key"], vendor["display_name"], "on_hold", notes="bank details changed")
    for files in (True, False):
        why = jde_check(store, [northwind["id"]], files=files)[1][northwind["id"]]
        assert "is on hold in AP Coder's vendor list (bank details changed)" in " ".join(why)
    assert "on hold in AP Coder&#39;s vendor list" in client.get(f"/exports?fmt={jde_keying.FORMAT}").text
    answer = post(client, "/exports/create", {"fmt": jde_keying.FORMAT, "ids": [northwind["id"]]})
    assert answer.status_code == 400 and store.export_batches() == []
    # Off hold here, held by its hold payment code in JD Edwards' supplier master (by its supplier number).
    store.save_vendor(vendor["vendor_key"], vendor["display_name"], "active")
    store.import_vendor_master([{"vendor_name": vendor["display_name"], "erp_id": "10023", "hold": "Y"}],
                               by_erp_id=True)  # fmt: skip
    why = jde_check(store, [northwind["id"]])[1][northwind["id"]]
    assert "is on hold in JD Edwards (hold code Y" in " ".join(why)


def test_pst_to_self_assess_on_a_gst_only_tax_area_is_listed_and_said_on_the_voucher(tmp_path):
    """B-2343: a Saskatchewan supply charged the GST only is keyed with code B, which has JD Edwards accrue the PST
    only on a tax area that carries it; on the prototype's GST-only area (shared with Alberta) it accrues nothing, yet
    the Self-assessment report said "JD Edwards accrues this one (code B)", so nobody booked the PST. The report lists
    it to self-assess and the voucher says so; what is keyed is the same."""
    from ap_coder.coding import taxreturn
    from ap_coder.core.store import Store
    from tests.conftest import SAMPLES
    from tests.erp.test_jde import SK
    from tests.erp.test_jde import _invoice as jde_invoice

    store = Store(tmp_path / "private" / "ap_coder.db")
    final = jde_invoice(SK)["final_output"]
    final["tax_lines"] = [t for t in final["tax_lines"] if t["tax_type"] != "PST"]
    final["tax_total"] = sum(t["tax_amount"] for t in final["tax_lines"])
    final["grand_total"] = round(final["subtotal"] + final["tax_total"], 2)
    for li in final["line_items"]:
        li["taxes_applied"], li["tax_exempt"] = ["GST"], []
    final = coded({k: v for k, v in final.items() if k != "gl_distribution"})["final_output"]
    ids = []
    for _ in range(2):
        ids.append(store.add_invoice(SAMPLES / f"{SK}.pdf", final, {"requires_review": True}))
        store.approve_invoice(ids[-1], final, "Pat Tester")
    store.create_export_batch([ids[0]], jde_keying.FORMAT, actor="Pat Tester")
    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00210"))
    jde_settings.save(store, js)
    day = dt.date.fromisoformat(final["invoice_date"])
    items = {s.invoice_id: s for s in taxreturn.self_assessment(store, day, day)}
    assert [(items[i].tax_type, items[i].note) for i in ids] == [("PST", ""), ("PST", "")]
    (voucher,), held = jde_keying.vouchers([{"id": ids[0], "final_output": final}], js, lambda final: "40417")
    assert held == [] and (voucher.tax_code, voucher.tax_area) == ("B", "CDNGST")
    assert voucher.notes[-1].startswith(f"PST to self-assess: SK PST on {items[ids[0]].base:,.2f}. ")
    assert "CDNGST" in voucher.notes[-1] and "Self-assessment report" in voucher.notes[-1]


def test_a_credit_note_that_prints_payment_terms_is_keyed_with_none():
    """B-2344: the batch files send a credit memo with no terms code (B-896), but the keying sheet showed the terms it
    prints ("Net 30") to type. It says none, as the files send."""
    printed = credit()
    printed["final_output"]["payment_terms"] = "Net 30"
    (block,) = blocks(workbook([printed])[jde_keying.SHEET])
    assert field(block, "Payment terms").value == "none (a credit)"
    head = jde_zfiles.voucher_rows(printed, "40417", settings())[0][0]
    assert head["VLPTC"] == ""


def test_printed_terms_with_no_jd_edwards_code_are_never_put_in_the_payment_terms_field():
    """B-2618: printed terms the terms table has no code for ("2/10 Net 30") were shown in Payment terms, JD Edwards'
    3-character code, which they can't be typed in, while the batch files send it blank (the supplier's own terms).
    The field is blank, as the files send it, and a note gives the printed terms for the person to pick the code."""
    printed = one_line()
    printed["final_output"]["payment_terms"] = "2/10 Net 30"
    (block,) = blocks(workbook([printed])[jde_keying.SHEET])
    assert field(block, "Payment terms").value is None
    assert jde_zfiles.voucher_rows(printed, "40417", settings())[0][0]["VLPTC"] == ""
    (note,) = [n for n in said(block, "Note") if "2/10 Net 30" in n]
    assert "no JD Edwards code" in note and "blank" in note
    (plain,) = blocks(workbook([one_line()])[jde_keying.SHEET])  # terms with a code: the code, nothing said
    assert field(plain, "Payment terms").value == "N30" and not said(plain, "Note")


def test_the_note_on_printed_terms_without_a_code_says_the_due_date_keyed_is_used_as_given():
    """The note under a voucher whose printed terms have no JD Edwards code said JD Edwards takes the supplier's own
    terms, while the Due date keyed beside it is the invoice's, which JD Edwards uses as given (J-65): read as the
    supplier's terms giving the due date too. It names the date keyed; with none keyed, it is as before (B-3666)."""
    printed = one_line(due_date="2026-11-03")
    printed["final_output"]["payment_terms"] = "2/10 Net 30"
    (block,) = blocks(workbook([printed])[jde_keying.SHEET])
    assert field(block, "Due date").value == dt.datetime(2026, 11, 3)
    (note,) = [n for n in said(block, "Note") if "2/10 Net 30" in n]
    assert note == (
        "Payment terms “2/10 Net 30” are printed and have no JD Edwards code (Settings → JD Edwards E1): Payment terms "
        "is left blank, as the batch files send it, so JD Edwards takes the supplier's own terms; the Due date keyed, "
        "2026-11-03, is the invoice's, and JD Edwards uses it as given. Type their code if they differ."
    )
    (unsent,) = blocks(workbook([printed], settings(send_due_date=False))[jde_keying.SHEET])
    assert field(unsent, "Due date").value is None
    assert [n for n in said(unsent, "Note") if "2/10 Net 30" in n] == [
        "Payment terms “2/10 Net 30” are printed and have no JD Edwards code (Settings → JD Edwards E1): Payment terms "
        "is left blank, as the batch files send it, so JD Edwards takes the supplier's own terms. Type their code if "
        "they differ."
    ]


def test_with_the_suppliers_own_terms_the_sheet_leaves_terms_and_due_date_to_jd_edwards_and_says_what_was_printed():
    """D-406: with the due date from the supplier's own terms (Settings → Review), Payment terms and Due date are
    blank, as the batch files send them, and a note gives what the invoice printed; the amounts as before."""
    printed = one_line(due_date="2026-11-01")  # Net 30 printed, and its date
    (own,) = blocks(workbook([printed], settings(due_from_supplier=True))[jde_keying.SHEET])
    (as_before,) = blocks(workbook([printed])[jde_keying.SHEET])
    assert (field(own, "Payment terms").value, field(own, "Due date").value) == (None, None)
    assert field(as_before, "Payment terms").value == "N30"
    assert field(as_before, "Due date").value == dt.datetime(2026, 11, 1)
    assert said(own, "Note") == [
        "Payment terms and Due date are left blank, as the batch files send them: JD Edwards takes the supplier's "
        "own terms and works out the due date from them (Settings → Review). Printed: “Net 30”, due 2026-11-01."
    ]
    assert lines_and_check(own) == lines_and_check(as_before)
    assert field(own, "Gross amount").value == field(as_before, "Gross amount").value == 252
    head = jde_zfiles.voucher_rows(printed, "40417", settings(due_from_supplier=True))[0][0]
    assert (head["VLPTC"], head["VLDDJ"]) == ("", "")


def test_a_document_type_other_than_the_standard_voucher_is_on_the_sheet():
    """B-2621: the batch files send a credit note with the credit document type when one is set (Settings → JD Edwards
    E1), but the keying sheet did not say it: the credit was typed as a standard voucher (PV). The sheet gives the
    document type whenever it is not PV, as the files send it."""
    js = settings(credit_document_type="PD")
    ready, _ = jde_keying.vouchers([one_line(), credit()], js, lookup, on=ON_DAY)
    data = jde_keying.build_xlsx(ready, [])
    invoice, minus = blocks(openpyxl.load_workbook(io.BytesIO(data))[jde_keying.SHEET])
    assert field(minus, "Document type").value == "PD"
    assert "Document type" not in [c.value for row in invoice for c in row]  # PV, the standard voucher: not said
    assert jde_zfiles.voucher_rows(credit(), "40417", js)[0][0]["VLDCT"] == "PD"


def test_a_pay_status_and_a_header_business_unit_set_are_on_the_sheet_as_the_files_send_them():
    """B-2948: Settings' pay status (VLPST: H, held) and header business unit (VLMCU, also a company's own, D-301) go
    in the batch files but were not on the keying sheet: a voucher typed from it took JD Edwards' defaults (approved,
    so it could be paid; the company's own business unit) where the batch holds it. The sheet gives them on the pay
    item when they are set, as the files send them; the default pay status (A) and no business unit say nothing."""
    js = settings(pay_status="H", header_bu="0021061010", company="00210")
    (block,) = blocks(workbook([one_line()], js)[jde_keying.SHEET])
    (row,) = jde_zfiles.voucher_rows(one_line(), "40417", js)[0]
    assert (field(block, "Pay status").value, field(block, "Business unit").value) == ("H", "0021061010")
    assert (row["VLPST"], row["VLMCU"]) == ("H", "0021061010")
    own = settings(company="00210", company_values={"00210": {"header_bu": "0021099999"}})
    (block,) = blocks(workbook([one_line()], own)[jde_keying.SHEET])
    assert field(block, "Business unit").value == "0021099999" == jde_zfiles.voucher_rows(
        one_line(), "40417", own)[0][0]["VLMCU"]  # fmt: skip
    assert "Pay status" not in [c.value for row in block for c in row]  # (A, approved: JD Edwards' own default)
    (plain,) = blocks(workbook([one_line()])[jde_keying.SHEET])
    assert not {"Pay status", "Business unit"} & {c.value for row in plain for c in row}


def test_a_tax_area_of_another_province_than_the_tax_charged_is_held_at_its_rate_and_said_otherwise():
    """B-2345: the tax area follows the ship-to, while the tax charged can be another province's: an Alberta supplier
    charging the GST only on goods shipped to Ontario went to ONHST with 5% tax (and an Ontario supplier's HST on a
    supply in Alberta to the GST-only area) with nothing said, where JD Edwards works the tax out at the area's rate.
    Each is held (JDE_TAX_RATE, D-371, which replaces B-2345's "said, not held" for this case): ONHST's 13% is another
    tax area's rate; the GST's 5% in Ontario is the HST's federal part alone (B-3196, T-25), held to key by hand, with
    or without an area of that rate in Settings."""
    from ap_coder.ops.help import CHECKS

    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00210"))
    gst = coded(doc([line(1, 1000.0, "6420.2210", ["GST"], cc=HQ)], [tl("GST", "", 0.05, 1000.0, 50.0)],
                    prov="AB", ship_to_province="ON", vendor_name="Prairie Office Supply Ltd."))  # fmt: skip
    hst = coded(doc([line(1, 1000.0, "6420.2210", ["HST"], cc=HQ)], [tl("HST", "ON", 0.13, 1000.0, 130.0)],
                    prov="ON", ship_to_province="AB", vendor_name="Prairie Office Supply Ltd."), inv_id=2)  # fmt: skip
    ready, held = jde_keying.vouchers([gst, hst], js, lookup)
    assert ready == [] and [h.why[0][:58] for h in held] == [
        "the tax charged is 5% (50.00 on 1,000.00), the GST's rate:",
        "the tax charged is 13% (130.00 on 1,000.00): that is ONHST",
    ]
    for inv, code in ((gst, "TAX_RATE_BY_HAND"), (hst, "JDE_TAX_RATE")):
        found = [(sev, code) for sev, code, _m, _l in jde_review.voucher_findings(inv["final_output"], js, "40417")]
        assert found == [("error", code)]
    for province in [p for p, row in js.tax_map.items() if row.tax_area == "CDNGST"]:
        js.tax_map[province] = jde_settings.TaxArea("", "V")  # (no GST area left but Ontario's own)
    js.tax_map["ON"] = jde_settings.TaxArea("ONHST", "V")
    ready, held = jde_keying.vouchers([gst], js, lookup)
    assert ready == [] and held[0].why[0].startswith("the tax charged is 5% (50.00 on 1,000.00), the GST's rate: in "
                                                      "ON, where the HST is 13% (ONHST)")  # fmt: skip
    assert {"JDE_TAX_AREA_MISMATCH", "JDE_TAX_RATE"} <= set(CHECKS)
    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00210"))
    (plain,) = jde_keying.vouchers([one_line()], js, lookup)[0]  # Alberta's GST on a supply in Alberta: nothing said
    assert not any(n.startswith("Tax area") for n in plain.notes)
    assert jde_review.voucher_findings(one_line()["final_output"], js, "40417") == []


def test_the_gst_printed_as_hst_is_no_other_tax_for_the_tax_area():
    """B-2641: an Alberta supplier's 5% under "HST Tax" on goods and freight delivered in Alberta (656.50 + 32.00,
    34.43 of tax) was "JD Edwards may work the tax out at the area's rate and find it different": the GST area's 5%
    of 688.50 is the 34.43 charged. Nothing to say; the freight is a line of its own, taxed with the goods."""
    js = jde_prototype.prototype_settings(jde_settings.JdeSettings(company="00210"))
    inv = coded(doc([line(1, 656.5, "6420.2210", ["HST"], cc=HQ), line(2, 32.0, "6420.2210", ["HST"], cc=HQ)],
                    [tl("HST", "AB", 0.05, 688.5, 34.43)], prov="AB", ship_to_province="AB",
                    vendor_name="Prairie Office Supply Ltd."))  # fmt: skip
    (v,), held = jde_keying.vouchers([inv], js, lookup)
    assert held == [] and (v.tax_area, v.taxable, v.tax, v.gross) == ("CDNGST", 688.5, 34.43, 722.93)
    assert [li.amount for li in v.lines] == [656.5, 32.0]
    assert not any(n.startswith("Tax area") for n in v.notes)
    assert jde_review.voucher_findings(inv["final_output"], js, "40417") == []


# --- A PO-matched voucher: keyed in Voucher Match (D-264) ----------------------------------------------------------

PROMO = "Prairie Promo Supply Inc."


def po_invoice(inv_id=8, freight="Charges not in the line table", po_number="40917"):
    """The one-row invoice of ``tests.pdfs`` as read: 100 cooler bags, their setup and the freight, GST in Alberta,
    on the made-up JD Edwards PO 40917 (``tests.pdfs.ONE_ROW_PO_LINES``)."""
    bags = {
        **line(1, 599.0, "6420.2210", ["GST"], desc="CB-220 Non-Woven Lunch Cooler Bag, 2 colour", cc=HQ),
        "quantity": 100,
        "unit_price": 5.99,
    }
    lines = [bags, line(2, 57.5, "6420.2210", ["GST"], desc="SETUP Lunch Cooler Setup", cc=HQ),
             line(3, 32.0, "6420.2210", ["GST"], desc=freight, cc=HQ)]  # fmt: skip
    d = doc(lines, [tl("GST", "", 0.05, 688.5, 34.43)], prov="AB", vendor_name=PROMO, invoice_number="118204",
            invoice_date="2026-09-14", payment_terms="Net 30", po_number=po_number)  # fmt: skip
    return coded(d, inv_id=inv_id)


def po_store(tmp_path):
    from ap_coder.core.store import Store
    from tests.coding.test_po import _jde_pos

    store = Store(tmp_path / "ap.db")
    _jde_pos(store)
    return store


def promo_lookup(final):
    return "4471001" if final["vendor_name"] == PROMO else lookup(final)


def test_a_po_matched_voucher_is_keyed_as_voucher_match_rows_in_the_screens_order(tmp_path):
    """D-264: most of the pilot's invoices are matched to a JD Edwards purchase order, keyed in Voucher Match (P0411):
    a row for each PO line matched (the freight too), never a G/L distribution. The keying sheet had none to give: a
    PO-matched voucher said "JD Edwards distributes it from the receipts" and nothing more. Its rows now come in the
    screen's order, each from the PO line its invoice line bills (the order number, type and company, the line's own
    number, the quantity and amount matched, the unit, the PO line's account) with the tax and the remark; the header
    is as before, and an invoice with no PO in the same batch keeps its G/L lines."""
    store = po_store(tmp_path)
    js = settings(po_matched=True)
    invoices = [po_invoice(), one_line()]
    matches = jde_keying.po_matches(store, invoices)
    (matched, coded_to_gl), held = jde_keying.vouchers(invoices, js, promo_lookup, gl_names=NAMES, on=ON_DAY,
                                                       po_matches=matches)  # fmt: skip
    assert held == [] and matched.lines == [] and len(coded_to_gl.lines) == 1 and coded_to_gl.matches == []
    assert (matched.supplier_number, matched.gross, matched.tax, matched.taxable) == ("4471001", 722.93, 34.43, 688.5)
    area = matched.tax_area
    assert [vars(m) for m in matched.matches] == [
        {"order_number": "40917", "order_type": "OP", "order_company": "00210", "line": "12.000", "quantity": 100,
         "uom": "EA", "amount": 599.0, "account": "0312005561.6420.2210", "taxed": "Y", "tax_code": "V",
         "tax_area": area, "remark": "CB-220 Non-Woven Lunch Cooler", "on_po": True, "subledger": "",
         "subledger_type": "", "retainage": None, "retained": 0.0, "order_suffix": ""},
        {"order_number": "40917", "order_type": "OP", "order_company": "00210", "line": "13.000", "quantity": 1,
         "uom": "EA", "amount": 57.5, "account": "0312005561.6420.2210", "taxed": "Y", "tax_code": "V",
         "tax_area": area, "remark": "SETUP Lunch Cooler Setup", "on_po": True, "subledger": "",
         "subledger_type": "", "retainage": None, "retained": 0.0, "order_suffix": ""},
        {"order_number": "40917", "order_type": "OP", "order_company": "00210", "line": "14.000", "quantity": 1,
         "uom": "EA", "amount": 32.0, "account": "0312005561.6420.2210", "taxed": "Y", "tax_code": "V",
         "tax_area": area, "remark": "Charges not in the line table", "on_po": True, "subledger": "",
         "subledger_type": "", "retainage": None, "retained": 0.0, "order_suffix": ""},
    ]  # fmt: skip
    assert area and matched.balanced and jde_keying._check(matched) == "688.50 + 34.43 = 722.93: balanced"

    data, _, _ = jde_keying.build(invoices, js, promo_lookup, gl_names=NAMES, on=ON_DAY, po_matches=matches)
    book = openpyxl.load_workbook(io.BytesIO(data))
    rows = [list(r) for r in book["Keying sheet"].iter_rows(values_only=True)]
    at = rows.index(["Voucher match", *[None] * 11])
    assert rows[at + 1] == jde_keying.MATCH_COLUMNS
    assert rows[at + 2] == ["40917", "OP", "00210", "12.000", 100, "EA", 599, "0312005561.6420.2210", "Y", "V", area,
                            "CB-220 Non-Woven Lunch Cooler"]  # fmt: skip
    assert [r[3] for r in rows[at + 2 : at + 5]] == ["12.000", "13.000", "14.000"]
    assert rows[at + 5][:3] == ["Check", "Amounts matched + tax on the rows = gross", 688.5]
    assert ["Supplier number", "4471001", "Supplier name", PROMO] in [r[:4] for r in rows]
    assert ["G/L distribution", None, None, None] in [r[:4] for r in rows]  # the voucher with no PO: as before
    assert book["Keying sheet"].page_setup.orientation == "landscape"


def test_a_po_matched_voucher_whose_lines_number_again_from_1_keys_each_row_with_its_own_lines_remark_and_tax(tmp_path):
    """B-2922: the keying sheet's Voucher Match rows took their remark, subledger and share of the tax from the
    invoice line of their line's number, so on an invoice numbering its lines again from 1 (page 2) the cooler bags'
    row (12.000, line 1 of page 1) had the setup's remark (line 1 of page 2) and not the bags' subledger, and the
    setup's row, charged no GST, was taxed Y with the bags' GST. Each row now takes the line it was made from."""
    store = po_store(tmp_path)
    inv = po_invoice()
    bags, setup, freight = inv["final_output"]["line_items"]
    bags.update(remark="Trade fair cooler bags", subledger="1206", subledger_type="A")
    setup.update(line_number=1, taxes_applied=[], tax_status="exempt")
    freight["line_number"] = 2
    d = doc([bags, setup, freight], [tl("GST", "", 0.05, 631.0, 31.55)], prov="AB", vendor_name=PROMO,
            invoice_number="118204", invoice_date="2026-09-14", payment_terms="Net 30", po_number="40917")  # fmt: skip
    inv = coded(d, inv_id=8)
    (keyed,), held = jde_keying.vouchers([inv], settings(po_matched=True), promo_lookup, gl_names=NAMES, on=ON_DAY,
                                         po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
    assert held == [] and [(m.line, m.remark, m.subledger, m.subledger_type, m.taxed) for m in keyed.matches] == [
        ("12.000", "Trade fair cooler bags", "1206", "A", "Y"), ("13.000", "SETUP Lunch Cooler Setup", "", "", "N"),
        ("14.000", "Charges not in the line table", "", "", "Y")]  # fmt: skip
    assert keyed.balanced


def test_a_po_matched_voucher_with_a_line_on_no_po_line_is_not_ready_and_says_why(tmp_path):
    """D-264: no PO line is ever guessed. A line that matches none of the PO's, or a PO that is not loaded, holds the
    voucher on the "Not ready" sheet with why; without the PO-matched setting the same invoice is keyed with its G/L
    lines as before."""
    store = po_store(tmp_path)
    js = settings(po_matched=True)
    odd = po_invoice(9)
    odd["final_output"]["line_items"][1].update(description="Artwork proof", unit_price=45.0)
    invoices = [odd, po_invoice(10, po_number="40918")]
    ready, held = jde_keying.vouchers(invoices, js, promo_lookup, on=ON_DAY,
                                      po_matches=jde_keying.po_matches(store, invoices))  # fmt: skip
    assert ready == [] and [(h.invoice_id, h.why) for h in held] == [
        (9, ["line 2 “Artwork proof” matches no line of PO 40917 (none is guessed): correct the line or the PO "
             "number, or match it in JD Edwards by hand"]),
        (10, ["PO 40918 is not in the purchase orders loaded: load its open lines from JD Edwards (Purchase orders), "
              "then make the keying sheet again, or clear the PO number if the invoice is on no purchase "
              "order"])]  # fmt: skip
    (gl,), held = jde_keying.vouchers([odd], settings(), promo_lookup, on=ON_DAY,
                                      po_matches=jde_keying.po_matches(store, [odd]))  # fmt: skip
    assert held == [] and len(gl.lines) == 3 and gl.matches == []


def test_the_exports_page_keying_sheet_keys_a_po_matched_voucher_from_the_purchase_orders_loaded(tmp_path):
    """D-264: the Exports page's keying sheet (``exports.keying_file``) pairs a batch's PO-matched invoices with the
    purchase orders loaded, and says a quantity matched over what JD Edwards had open."""
    from ap_coder.web.pages.exports import keying_file

    store = po_store(tmp_path)
    js = settings(po_matched=True, an8_overrides={vendor_key(PROMO): "4471001"})
    jde_settings.save(store, js)
    inv = po_invoice()
    inv["final_output"]["line_items"][0].update(quantity=120, amount=718.8)
    final = {**inv["final_output"], "subtotal": 808.3, "tax_total": 40.42, "grand_total": 848.72,
             "tax_lines": [tl("GST", "", 0.05, 808.3, 40.42)]}  # fmt: skip
    invoice_id = store.add_invoice(tmp_path / "118204.pdf", final, {})
    store.approve_invoice(invoice_id, final, "Pat Tester")
    batch = store.create_export_batch([invoice_id], jde_keying.FORMAT, actor="Pat Tester")
    data, _, _ = keying_file(store, batch)
    rows = list(openpyxl.load_workbook(io.BytesIO(data))["Keying sheet"].iter_rows(values_only=True))
    assert ("40917", "OP", "00210", "12.000", 120, "EA", 718.8) in [r[:7] for r in rows]
    assert any(str(r[1] or "").startswith("Order 40917 line 12.000: 120 matched, but JD Edwards had 100 open")
               for r in rows if r[0] == "Warning")  # fmt: skip


def test_a_po_line_with_no_quantity_is_matched_by_its_amount_its_quantity_left_to_check(tmp_path):
    """D-264: JD Edwards' "Work With Order Details" grid gives each open line's amount to receive and no quantity: the
    line is matched by its amount. Quantity Matched is the quantity the invoice bills, or left empty when it bills
    none (the freight read as a charge with no quantity), and a note says to check it."""
    from ap_coder.bench import jde_exports
    from ap_coder.coding import po
    from ap_coder.core.store import Store
    from ap_coder.web.files import read_sheet
    from tests.pdfs import one_row_po_lines

    store = Store(tmp_path / "ap.db")
    sheet, _ = read_sheet("order_details.xlsx", jde_exports.order_details_xlsx(one_row_po_lines(), short=True))
    store.import_purchase_orders(po.rows_from_records(sheet.to_dict("records"), po.map_columns(list(sheet.columns)))[0])
    inv = po_invoice()
    inv["final_output"]["line_items"][2]["quantity"] = 0  # the freight: no quantity printed
    js = settings(po_matched=True)
    (v,), held = jde_keying.vouchers([inv], js, promo_lookup, on=ON_DAY,
                                     po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
    assert held == [] and [(m.line, m.quantity, m.uom, m.amount) for m in v.matches] == [
        ("12.000", 100, "", 599.0), ("13.000", 1, "", 57.5), ("14.000", None, "", 32.0)]  # fmt: skip
    assert v.notes[-1] == ("Order 40917 line 14.000 has no quantity in the purchase orders loaded: it is matched by "
                           "its amount (32.00) and Quantity Matched is left empty. Check the quantity JD Edwards "
                           "shows for it.")  # fmt: skip
    assert "Quantity Matched is the invoice's 100" in v.notes[-3]
    data = jde_keying.build_xlsx([v], [])
    rows = [list(r) for r in openpyxl.load_workbook(io.BytesIO(data))["Keying sheet"].iter_rows(values_only=True)]
    assert ["40917", "OP", "00210", "14.000", None, None, 32] == next(r[:7] for r in rows if r[3] == "14.000")
    view = jde_review.voucher_view(inv["final_output"], js, "4471001", match=po.voucher_match(
        po.match_invoice(_coding_of(inv), store, 8), "40917"))  # fmt: skip
    assert [m["quantity_text"] for m in view["match"]] == ["100", "1", "—"]
    from ap_coder.web.invoice_coding import po_section  # the review screen's PO match says how it is matched

    shown = po_section(store, _coding_of(inv), 8)
    assert [r["matched"] for r in shown["rows"]][2] == "32.00 matched (no quantity on the PO)"


def _coding_of(inv):
    from ap_coder.core.schema import InvoiceCoding

    return InvoiceCoding.model_validate({k: x for k, x in inv["final_output"].items() if k != "gl_distribution"})


def test_a_po_lines_own_tax_that_is_not_what_the_invoice_charges_is_said_and_the_row_keeps_the_invoices(tmp_path):
    """D-264, D-265: with the PO file's Tax Y/N, Tax Expl and Tax Rate/Area (the order details grid with its columns
    added), a PO line whose tax is not what the invoice charges on its line is said, with what to type: each row
    carries the invoice's own tax (the GST charged on all three lines, Alberta's area), as JD Edwards works the tax out
    of the rows and the voucher must add up to the gross. It took the PO line's (N on the setup, Ontario's HST area
    on the freight), so JD Edwards would have worked out 2.88 of GST less, and 4.16 of HST more, than charged."""
    from dataclasses import replace

    from ap_coder.bench import jde_exports
    from ap_coder.coding import po
    from ap_coder.core.store import Store
    from ap_coder.web.files import read_sheet
    from tests.pdfs import one_row_po_lines

    bags, setup, freight = one_row_po_lines()
    lines = [bags, replace(setup, tax_flag="N", tax_code="E", tax_area=""), replace(freight, tax_area="ONHST")]
    store = Store(tmp_path / "ap.db")
    sheet, _ = read_sheet("order_details.xlsx", jde_exports.order_details_xlsx(lines))
    store.import_purchase_orders(po.rows_from_records(sheet.to_dict("records"), po.map_columns(list(sheet.columns)))[0])
    inv = po_invoice()
    js = settings(po_matched=True)
    (v,), held = jde_keying.vouchers([inv], js, promo_lookup, on=ON_DAY,
                                     po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
    assert held == [] and v.tax_area == "AB-GST" and v.balanced
    assert [(m.quantity, m.uom, m.taxed, m.tax_code, m.tax_area) for m in v.matches] == [
        (100, "EA", "Y", "V", "AB-GST"), (1, "EA", "Y", "V", "AB-GST"), (1, "EA", "Y", "V", "AB-GST")]  # fmt: skip
    said = [n for n in v.notes if n.startswith("Order 40917 line")]
    assert said == [
        "Order 40917 line 12.000: JD Edwards has the PO line's tax as Y, V, CDNGST; type Y, V, AB-GST as on this row, "
        "which is what the invoice charges on it.",
        "Order 40917 line 13.000: JD Edwards has the PO line's tax as N, E, no tax area; type Y, V, AB-GST as on this "
        "row, which is what the invoice charges on it.",
        "Order 40917 line 14.000: JD Edwards has the PO line's tax as Y, V, ONHST; type Y, V, AB-GST as on this row, "
        "which is what the invoice charges on it.",
    ]


def test_a_credit_note_against_a_po_line_is_never_said_to_match_more_than_is_open(tmp_path):
    """B-2647: a credit note against a PO line JD Edwards had vouchered in full (0 open) was said to match "4 matched,
    but JD Edwards had 0 open": the quantity a credit gives back was held against what is open. A credit reduces what
    is matched; only an invoice can match more than is open."""
    from dataclasses import replace
    from decimal import Decimal

    from ap_coder.core.store import Store
    from tests.coding.test_po import _jde_pos
    from tests.pdfs import one_row_po_lines

    store = Store(tmp_path / "ap.db")
    bags, setup, freight = one_row_po_lines()
    _jde_pos(store, [replace(bags, vouchered=Decimal(100)), setup, freight])
    inv = po_invoice()
    final = inv["final_output"]
    final["line_items"] = [{**final["line_items"][0], "quantity": -4, "amount": -23.96}]
    final.update(subtotal=-23.96, tax_lines=[tl("GST", "", 0.05, -23.96, -1.2)], tax_total=-1.2, grand_total=-25.16)
    (v,), held = jde_keying.vouchers([inv], settings(po_matched=True), promo_lookup, on=ON_DAY,
                                     po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
    assert held == [] and [(m.line, m.quantity, m.amount) for m in v.matches] == [("12.000", -4, -23.96)]
    assert v.balanced and not any("open" in w for w in v.warnings), v.warnings


# --- The tax on a voucher match, and charges not on the PO (D-265) ------------------------------------------------


def case_vouchers(tmp_path, name, js, setup=None, lines=None, items=None, grid=False, changes=None):
    """The keying sheet's (vouchers, held) of the test set's case ``name`` (``bench.jde_po_vouchers``) as AP Coder
    reads it, its PO loaded (``lines``: other open lines; ``grid``: from the order details grid with its tax columns),
    coded with ``setup`` (the QST recovered by default); ``items``: {line number: changes to it}; ``changes``: to the
    invoice's fields."""
    from ap_coder.bench import jde_company, jde_exports, jde_po_vouchers
    from ap_coder.coding import po
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.store import Store
    from ap_coder.web.files import read_sheet

    case = next(c for c in jde_po_vouchers.cases(jde_company.build(1, "small", 2025)) if c.name == name)
    store = Store(tmp_path / "ap.db")
    lines = list(case.po_lines if lines is None else lines)
    data = jde_exports.order_details_xlsx(lines) if grid else jde_exports.open_po_lines_xlsx(lines)
    sheet, _ = read_sheet("po.xlsx", data)
    store.import_purchase_orders(po.rows_from_records(sheet.to_dict("records"), po.map_columns(list(sheet.columns)))[0])
    final = {**case.coding(), **(changes or {})}
    for n, change in (items or {}).items():
        final["line_items"][n - 1].update(change)
    final["gl_distribution"] = exports.build_gl_distribution(InvoiceCoding.model_validate(final), setup or _setup())
    inv = {"id": 1, "final_output": final}
    return jde_keying.vouchers([inv], js, lambda f: str(case.supplier.number), on=ON_DAY,
                               po_matches=jde_keying.po_matches(store, [inv], js.charge_account))  # fmt: skip


def test_a_charge_not_on_the_po_holds_the_voucher_unless_an_account_is_chosen_for_it(tmp_path):
    """D-265: freight and a fuel surcharge the PO has no line for hold the voucher, as any line on no PO line (no PO
    line is guessed), until Settings → JD Edwards E1's "Charges not on the purchase order" adds them: then each is a
    line of its own on the account chosen, with its tax, marked "Not on the PO" on the sheet, and the voucher adds up
    to the gross."""
    from ap_coder.bench.jde_po_vouchers import FREIGHT_IN, pilot_settings

    held_js = pilot_settings()
    held_js.po_charges = jde_settings.CHARGES_HOLD
    ready, held = case_vouchers(tmp_path / "a", "ab_freight_not_on_po", held_js)
    assert ready == [] and [w.split(" (none")[0] for w in held[0].why] == [
        "line 2 “Freight” matches no line of PO 41110",
        "line 3 “Fuel surcharge” matches no line of PO 41110",
    ]
    (v,), held = case_vouchers(tmp_path / "b", "ab_freight_not_on_po", pilot_settings())
    assert held == [] and v.balanced
    assert [(m.on_po, m.line, m.amount, m.account, m.taxed, m.tax_code, m.tax_area) for m in v.matches] == [
        (True, "1.000", 945.0, "0021061010.7410.4107", "Y", "V", "CDNGST"),
        (False, "", 38.0, FREIGHT_IN, "Y", "V", "CDNGST"),
        (False, "", 6.84, FREIGHT_IN, "Y", "V", "CDNGST"),
    ]
    assert jde_keying._check(v) == "989.84 + 49.49 = 1,039.33: balanced"
    assert any(n.startswith("Line 3 “Fuel surcharge” (6.84) is not on PO 41110: it is keyed as a G/L line of its own "
                            f"on {FREIGHT_IN}") for n in v.notes)  # fmt: skip
    rows = [list(r) for r in openpyxl.load_workbook(io.BytesIO(jde_keying.build_xlsx([v], [])))["Keying sheet"]
            .iter_rows(values_only=True)]  # fmt: skip
    assert [r[:8] for r in rows if r[0] == jde_keying.NOT_ON_PO] == [
        [jde_keying.NOT_ON_PO, None, None, None, None, None, 38, FREIGHT_IN],
        [jde_keying.NOT_ON_PO, None, None, None, None, None, 6.84, FREIGHT_IN],
    ]
    assert next(r for r in rows if r[0] == "Check")[1:3] == ["Amounts matched + tax on the rows = gross", 989.84]


def test_a_po_matched_voucher_the_sheet_would_hold_stays_in_ready_to_export_with_why(
    chart_company, chart_company_client, tmp_path
):
    """B-3044: with PO-matched vouchers on (nothing else changed), an approved invoice with freight and a fuel
    surcharge its PO has no line for was listed as ready for the keying sheet and went on its batch: "Batch 1 created
    with 2 invoices", Ready to export 0, the sheet "Voucher 1 of 1" and the invoice only on its "Not ready" sheet,
    counted as exported, so never keyed or paid. The keying sheet's own hold is now a reason the list gives: the
    invoice stays in Ready to export with why and only the other goes; loading its PO again with those lines makes it
    ready."""
    from dataclasses import replace
    from decimal import Decimal

    from ap_coder.ai.pipeline import InvoicePipeline
    from ap_coder.bench import jde_exports, jde_po_vouchers
    from tests.bench.test_jde_po_vouchers import load_pos
    from tests.review_page import ReviewPage
    from tests.webclient import follow, post, web_settings

    store, client = chart_company.store, chart_company_client
    js = jde_settings.load(store)
    js.po_matched = True  # Settings → JD Edwards E1 → PO-matched vouchers ("Charges not on the PO": hold the voucher)
    jde_settings.save(store, js)
    folder = tmp_path / "set"
    made = {case.name: case for case in jde_po_vouchers.write(folder, chart_company.truth)}
    load_pos(store, {jde_po_vouchers.OPEN_PO_FILE: (folder / jde_po_vouchers.OPEN_PO_FILE).read_bytes()})
    pipeline = InvoicePipeline(web_settings(), store.reference_data(), store=store)
    ids = []
    for name in ("ab_gst", "ab_freight_not_on_po"):
        page = ReviewPage(client, pipeline.process(folder / f"{name}.pdf").invoice_id)
        for n in range(1, len(page.lines) + 1):
            page.set_account(n, "0021061010.7410.4107")  # the PO's account
        assert page.approve()["ok"], name
        ids.append(page.id)
    paper, freight = ids
    page = client.get(f"/exports?fmt={jde_keying.FORMAT}").text
    assert "1 invoice cannot go to JD Edwards yet" in page and "Export 1 invoice" in page
    assert "line 2 “Freight” matches no line of PO 41110 (none is guessed)" in page
    assert "disabled" in page.split(f'name="ids" value="{freight}"', 1)[1].split(">", 1)[0]

    text = follow(client, post(client, "/exports/create", {"fmt": jde_keying.FORMAT, "ids": ids}))
    assert "Batch 1 created with 1 invoice." in text
    assert "1 ticked invoice is not ready for JD Edwards and stays in Ready to export" in text
    (batch,) = store.export_batches()
    assert store.batch_invoice_ids(batch["id"]) == [paper]
    assert [i["id"] for i in store.unexported_approved()] == [freight]
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/exports/batches/{batch['id']}/download").content))
    assert len(blocks(wb[jde_keying.SHEET])) == 1 and wb[jde_keying.NOT_READY].max_row == 1

    # Its PO loaded again with the freight and the surcharge on lines of their own: ready at once
    case = made["ab_freight_not_on_po"]
    (docking,) = case.po_lines
    charges = [replace(docking, line=Decimal(n), description=words, ordered=Decimal(1), unit_cost=Decimal(cost))
               for n, words, cost in ((2, "FREIGHT", "38.00"), (3, "FUEL SURCHARGE", "6.84"))]  # fmt: skip
    load_pos(store, {jde_po_vouchers.OPEN_PO_FILE: jde_exports.open_po_lines_xlsx([docking, *charges])})
    page = client.get(f"/exports?fmt={jde_keying.FORMAT}").text
    assert "cannot go to JD Edwards yet" not in page and "Export 1 invoice" in page


def test_a_line_charged_part_of_what_its_tax_area_holds_is_held_unless_its_po_line_has_an_area_of_its_own(tmp_path):
    """D-265: JD Edwards works out every tax its area holds on a row taxed Y: on BC's GST + PST area (code C), a line
    charged the GST and not the PST can't be keyed on it, and no area is guessed: the voucher is held with why. When
    the PO line has its own tax rate/area (the order details grid with its tax columns), its row takes that one, and
    it is said."""
    from dataclasses import replace

    from ap_coder.bench import jde_company, jde_po_vouchers

    js = jde_po_vouchers.area_settings()
    exempt = {2: {"taxes_applied": ["GST"], "tax_exempt": ["PST"]}}
    case = next(c for c in jde_po_vouchers.cases(jde_company.build(1, "small", 2025)) if c.name == "bc_gst_pst")
    vests = case.coding()["line_items"][1]["amount"]
    pst = round(480.0 * 0.07, 2)
    taxes = {"tax_lines": [tl("GST", "", 0.05, 915.0, 45.75), tl("PST", "BC", 0.07, 480.0, pst)],
             "tax_total": round(45.75 + pst, 2), "grand_total": round(915.0 + 45.75 + pst, 2)}  # fmt: skip

    def vouchers(where, lines=None, grid=False):
        return case_vouchers(tmp_path / where, "bc_gst_pst", js, lines=lines, items=exempt, grid=grid, changes=taxes)

    ready, held = vouchers("a")
    assert ready == [] and held[0].why == [
        "line 2 “Hi-vis safety vest, class 2” is charged the GST and not the PST, but tax area BC-GSTPST (code C) has "
        "JD Edwards work out both on its row: give its PO line a tax rate/area for the GST alone in JD Edwards and "
        "load the purchase orders again (with their Tax Rate/Area column), or key the voucher by hand"
    ]
    hats, own = case.po_lines
    (v,), held = vouchers("b", [replace(hats, tax_code="C", tax_area="BC-GSTPST"), replace(own, tax_area="BCGST")],
                          grid=True)  # fmt: skip
    assert held == [] and v.balanced and vests == 435.0
    assert [(m.taxed, m.tax_code, m.tax_area) for m in v.matches] == [("Y", "C", "BC-GSTPST"), ("Y", "V", "BCGST")]
    assert ("Order 41103 line 2.000 is charged the GST and not the PST: its row takes the PO line's own tax rate/area "
            "BCGST (code V). Check JD Edwards works out the GST alone on it.") in v.notes  # fmt: skip


def test_a_provincial_tax_jd_edwards_would_treat_otherwise_than_the_tax_setup_holds_the_voucher(tmp_path):
    """D-265: on a voucher match JD Edwards posts the tax its area holds as the code says: a QST the Tax setup recovers
    on a GST-only area (it would go nowhere), or one it keeps in the expense on Quebec's own area under code V (JD
    Edwards would recover it), holds the voucher with why and what to set; the QST kept in the expense on the GST-only
    area goes on a line of its own on the PO line's account (the test set's case)."""
    from ap_coder.bench.jde_po_vouchers import area_settings, pilot_settings

    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", pilot_settings())  # the QST recovered
    assert ready == [] and held[0].why == [
        "the QST is recovered (GL accounts & tax), but tax area CDNGST (code V) has JD Edwards work out GST on a "
        "voucher match, so the QST would go nowhere: give QC a tax area and code that hold it (Settings → JD Edwards "
        "E1 → tax areas), or key the voucher by hand"
    ]
    expensed = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", area_settings(), expensed)
    assert ready == [] and held[0].why == [
        "the QST is kept in the expense (GL accounts & tax), but tax area QC-GSTQST with code V has JD Edwards recover "
        "it on a voucher match: set it to recoverable, or give QC a code that keeps it in the expense (C), in "
        "Settings → JD Edwards E1 → tax areas"
    ]
    (v,), held = case_vouchers(tmp_path / "c", "qc_gst_qst", pilot_settings(), expensed)
    assert held == [] and v.balanced and [(m.on_po, m.amount, m.taxed) for m in v.matches][-1] == (False, 66.63, "N")


def quebec_area_loaded(area: str = "QC-GSTQST", rates: tuple = (5, 9.975)) -> jde_settings.JdeSettings:
    """A tax area for each province, Quebec's ``area`` under code V, which JD Edwards' tax areas as loaded say holds
    ``rates`` (the GST 5% and the QST 9.975% by default)."""
    from ap_coder.bench.jde_po_vouchers import area_settings
    from tests.erp.test_jde_tax_areas import f4008

    js = area_settings()
    js.tax_map["QC"] = jde_settings.TaxArea(area, "V")
    js.tax_areas = f4008((area, "2013-01-01", "", list(rates), 0))
    return js


def case_batch(tmp_path, name, js, setup=None):
    """The batch files' (F0411Z1 rows, match rows) of the test set's case ``name`` keyed as ``case_vouchers`` keys it,
    and what holds its voucher match from them (``jde_keying.match_problems``)."""
    from ap_coder.bench import jde_company, jde_po_vouchers
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.store import Store

    case_vouchers(tmp_path, name, js, setup)  # (its order loaded into the store kept at tmp_path)
    case = next(c for c in jde_po_vouchers.cases(jde_company.build(1, "small", 2025)) if c.name == name)
    store, final = Store(tmp_path / "ap.db"), case.coding()
    final["gl_distribution"] = exports.build_gl_distribution(InvoiceCoding.model_validate(final), setup or _setup())
    inv, an8 = {"id": 1, "final_output": final}, str(case.supplier.number)
    matches = jde_keying.po_matches(store, [inv], js.charge_account)
    headers, _dist, rows = jde_zfiles.voucher_rows(inv, an8, js, on=ON_DAY, matched=matches.get(1))
    return headers, rows, jde_keying.match_problems(store, [inv], js, lambda f: an8)


def test_quebecs_own_area_loaded_with_the_gst_and_the_qst_has_jd_edwards_work_out_both_on_a_voucher_match(tmp_path):
    """B-3522: with JD Edwards' tax areas loaded, whether an area holds the province's own provincial tax was asked as
    "PST" by name, which Quebec's area never holds (its tax is the QST): a PO-matched voucher on Quebec's own GST +
    QST area was read as if JD Edwards worked out the GST alone on its rows. With the QST recovered it was held for an
    untrue reason; kept in the expense, it went out balanced with the QST on a row of its own beside the rows JD
    Edwards works it out on. The area now holds the QST: recovered, ready, rows taxed Y with the area's code and tax
    area and the tax the GST and the QST (5 x 114.00 + 98.00 = 668.00: GST 33.40, QST 66.63); kept in the expense,
    held as it is with the tax areas not loaded; on a loaded GST-only area, the QST recovered is held, truly."""
    (v,), held = case_vouchers(tmp_path / "a", "qc_gst_qst", quebec_area_loaded())
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("V", "QC-GSTQST", 100.03)
    assert [(m.on_po, m.amount, m.taxed, m.tax_code, m.tax_area) for m in v.matches] == [
        (True, 570.0, "Y", "V", "QC-GSTQST"),
        (True, 98.0, "Y", "V", "QC-GSTQST"),
    ]
    assert jde_keying._check(v) == "668.00 + 100.03 = 768.03: balanced"
    (header,), rows, problems = case_batch(tmp_path / "a2", "qc_gst_qst", quebec_area_loaded())
    assert (header["VLEXR1"], header["VLTXA1"], header["VLSTAM"], problems) == ("V", "QC-GSTQST", 10003, {})
    assert [(r["LNID"], r["AEXP"]) for r in rows] == [("1.000", 57000), ("2.000", 9800)]

    expensed = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    kept = [
        "the QST is kept in the expense (GL accounts & tax), but tax area QC-GSTQST with code V has JD Edwards recover "
        "it on a voucher match: set it to recoverable, or give QC a code that keeps it in the expense (C), in "
        "Settings → JD Edwards E1 → tax areas"
    ]
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", quebec_area_loaded(), expensed)
    assert ready == [] and held[0].why == kept
    assert case_batch(tmp_path / "b2", "qc_gst_qst", quebec_area_loaded(), expensed)[2] == {1: kept}

    gst_only = [
        "the QST is recovered (GL accounts & tax), but tax area ZGST (code V) has JD Edwards work out GST on a voucher "
        "match, so the QST would go nowhere: give QC a tax area and code that hold it (Settings → JD Edwards E1 → tax "
        "areas), or key the voucher by hand"
    ]
    ready, held = case_vouchers(tmp_path / "c", "qc_gst_qst", quebec_area_loaded("ZGST", (5,)))
    assert ready == [] and held[0].why == gst_only
    assert case_batch(tmp_path / "c2", "qc_gst_qst", quebec_area_loaded("ZGST", (5,)))[2] == {1: gst_only}


def test_a_tax_recovered_that_the_code_keeps_in_the_expense_on_a_voucher_match_holds_it_as_its_twin_is(tmp_path):
    """On a voucher match JD Edwards works out the taxes its area holds as the code says (J-07): under C the GST is
    recovered and the area's other tax, Quebec's QST here, is the sales tax, in the expense. With the Tax setup
    recovering the QST the voucher went ready, the QST kept in the expense in JD Edwards while AP Coder claims it
    back, though the same invoice not matched to its order is held as unbalanced. It is held, with why and what to
    set; with the QST kept in the expense, ready as before (B-3530)."""
    js = quebec_area_loaded()
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "C")
    lost = [
        "the QST is recovered (GL accounts & tax), but tax area QC-GSTQST with code C has JD Edwards keep it in the "
        "expense on a voucher match: set it to kept in the expense, or give QC a code that recovers it (V), in "
        "Settings → JD Edwards E1 → tax areas"
    ]
    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", js)
    assert ready == [] and held[0].why == lost
    assert case_batch(tmp_path / "a2", "qc_gst_qst", js)[2] == {1: lost}
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", js, changes={"po_number": ""})
    assert ready == [] and held[0].why[0].startswith("unbalanced:")  # (its twin, not matched to its order)

    expensed = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    (v,), held = case_vouchers(tmp_path / "c", "qc_gst_qst", js, expensed)
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("C", "QC-GSTQST", 100.03)
    assert jde_keying._check(v) == "668.00 + 100.03 = 768.03: balanced"


def test_the_qst_charged_under_the_self_assessed_code_is_held_as_it_would_be_paid_twice(tmp_path):
    """Under code B JD Edwards accrues the area's second tax itself as a use tax (J-07, J-33). Quebec given code B on
    its own area holding the GST and the QST, the QST charged and kept in the expense: the voucher went ready, matched
    to its order or not, its QST in the gross paid to the supplier and accrued again by JD Edwards, where BC's PST
    charged under B is held as paid twice. It is held the same way, the voucher match and its twin alike, the keying
    sheet and the batch files (B-3543)."""
    js = quebec_area_loaded()
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "B")
    twice = [
        "the QST is charged, but with code B tax area QC-GSTQST has JD Edwards accrue the QST itself (self-assessed, "
        "J-33), so it would be paid twice: give QC a code that takes the QST as charged (V: recovered, or C: kept in "
        "the expense) in Settings → JD Edwards E1 → tax areas, or key the voucher by hand"
    ]
    expensed = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", js, expensed)
    assert ready == [] and held[0].why == twice
    assert case_batch(tmp_path / "a2", "qc_gst_qst", js, expensed)[2] == {1: twice}
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", js, expensed, changes={"po_number": ""})
    assert ready == [] and twice[0] in held[0].why  # (its twin, not matched to its order)
    js.tax_areas = {}  # (the tax areas not loaded: Quebec's own area holds the QST by the tax map's rule)
    ready, held = case_vouchers(tmp_path / "c", "qc_gst_qst", js, expensed, changes={"po_number": ""})
    assert ready == [] and twice[0] in held[0].why


def held_from_the_files(tmp_path, name, js, setup=None, items=None, changes=None):
    """What holds the test set's case ``name``, coded and changed as ``case_vouchers`` does it, from the batch files:
    (its voucher's own checks, ``jde.validate``; its voucher match's, ``jde_keying.match_problems``; the review
    screen's findings of it, ``jde_review.voucher_findings`` and, matched to its order, ``match_findings``)."""
    from ap_coder.bench import jde_company, jde_po_vouchers
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.store import Store

    case_vouchers(tmp_path, name, js, setup, items=items, changes=changes)  # (its order loaded into the store there)
    case = next(c for c in jde_po_vouchers.cases(jde_company.build(1, "small", 2025)) if c.name == name)
    final = {**case.coding(), **(changes or {})}
    for n, change in (items or {}).items():
        final["line_items"][n - 1].update(change)
    final["gl_distribution"] = exports.build_gl_distribution(InvoiceCoding.model_validate(final), setup or _setup())
    inv, an8, store = {"id": 1, "final_output": final}, str(case.supplier.number), Store(tmp_path / "ap.db")
    matched = jde_keying.po_matches(store, [inv], js.charge_account).get(1)
    screen = jde_review.voucher_findings(final, js, an8)
    return (jde.validate([inv], js, lambda f: an8, on=ON_DAY),
            jde_keying.match_problems(store, [inv], js, lambda f: an8),
            screen + (jde_review.match_findings(final, js, an8, matched) if matched else []))  # fmt: skip


def test_quebec_given_the_self_assessed_code_is_held_wherever_jd_edwards_would_accrue_the_qst(tmp_path):
    """Under code B JD Edwards accrues the area's second tax itself (J-33): on Quebec's own area, the QST. AP Coder
    works out no QST accrual (its accrual is the PST's; the Self-assessment report lists a QST not charged), so a
    Quebec voucher keyed with code B there is not the one JD Edwards works out, whatever it charges. The GST alone,
    not matched to its order, went ready with the GST as its whole tax amount and the goods alone on its G/L lines,
    while its PO-matched twin was held. Quebec's tax on insurance premiums charged alone (a PST of Quebec's, T-26),
    matched to its order, was let go by B-3543, its pay item under code B with the premium tax as its tax amount; its
    twin was held for a PST accrual of 0.00. All are held with the one reason, the keying sheet, the batch files and
    the review screen alike; on an area that holds the GST alone nothing is accrued, and it goes as before (B-3548).

    4 x 114.00 + 98.00 = 554.00: the GST 27.70 (gross 581.70); the premium tax at 9%, 49.86 (gross 603.86)."""
    js = quebec_area_loaded()
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "B")
    accrued = [
        "code B on tax area QC-GSTQST has JD Edwards accrue the QST itself (self-assessed, J-33), but AP Coder works "
        "out no QST accrual, so the tax amount and the G/L lines would not be the ones JD Edwards works out: give QC "
        "a code that accrues none (V or C) in Settings → JD Edwards E1 → tax areas, or key the voucher by hand"
    ]

    def billed(tax: str, rate: float, amount: float) -> tuple[dict, dict]:
        """Four of the first line and the second, charged ``tax`` alone: (the lines' changes, the invoice's)."""
        lines = {1: {"quantity": 4.0, "amount": 456.0, "taxes_applied": [tax]}, 2: {"taxes_applied": [tax]}}
        charged = {"tax_type": tax, "province": "" if tax == "GST" else "QC", "rate": rate, "taxable_amount": 554.0,
                   "tax_amount": amount}  # fmt: skip
        return lines, {"subtotal": 554.0, "tax_lines": [charged], "tax_total": amount,
                       "grand_total": round(554.0 + amount, 2)}  # fmt: skip

    lines, gst_alone = billed("GST", 0.05, 27.70)
    twin = {**gst_alone, "po_number": ""}
    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", js, items=lines, changes=twin)
    assert ready == [] and held[0].why == accrued  # (not matched to its order: it went ready, its tax 27.70)
    own, match, screen = held_from_the_files(tmp_path / "a2", "qc_gst_qst", js, items=lines, changes=twin)
    assert (own, match) == ({1: accrued}, {})
    assert [(code, said) for _s, code, said, _l in screen] == [("TAX_AREA_BY_HAND", f"JD Edwards: {accrued[0]}")]
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", js, items=lines, changes=gst_alone)
    assert ready == [] and accrued[0] in held[0].why  # (matched to its order: held before, for its lines' tax)

    lines, premium = billed("PST", 0.09, 49.86)
    ready, held = case_vouchers(tmp_path / "c", "qc_gst_qst", js, items=lines, changes=premium)
    assert ready == [] and held[0].why == accrued  # (matched to its order: B-3543 had let it go)
    assert held_from_the_files(tmp_path / "c2", "qc_gst_qst", js, items=lines, changes=premium)[1] == {1: accrued}
    twin = {**premium, "po_number": ""}
    ready, held = case_vouchers(tmp_path / "d", "qc_gst_qst", js, items=lines, changes=twin)
    assert ready == [] and held[0].why == accrued  # (its twin: said once, and of the QST)

    js.tax_areas = {}  # (the tax areas not loaded: Quebec's own area holds the QST by the tax map's rule)
    lines, gst_alone = billed("GST", 0.05, 27.70)
    twin = {**gst_alone, "po_number": ""}
    ready, held = case_vouchers(tmp_path / "e", "qc_gst_qst", js, items=lines, changes=twin)
    assert ready == [] and held[0].why == accrued

    js = quebec_area_loaded(rates=(5,))  # (Quebec's own area holding the GST alone: JD Edwards accrues nothing there)
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "B")
    (v,), held = case_vouchers(tmp_path / "f", "qc_gst_qst", js, items=lines, changes=twin)
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.accrued) == ("B", "QC-GSTQST", 27.70, 0.0)
    assert jde_keying._check(v) == "554.00 + 27.70 = 581.70: balanced"


def test_the_help_of_a_tax_area_keyed_by_hand_names_the_qst_jd_edwards_would_accrue_itself():
    """Quebec given the self-assessed code on an area that holds the QST is said as TAX_AREA_BY_HAND (JDE_TAX_AREA in
    the batch), whose help named no tax JD Edwards accrues itself and sent the person to a GST-only tax area or an
    area that holds the province's taxes, neither of which lets such a voucher go. Both name the case and its remedy,
    another code for Quebec (B-3548)."""
    from ap_coder.ops.help import CHECKS

    for code in ("TAX_AREA_BY_HAND", "JDE_TAX_AREA"):
        meaning, action = CHECKS[code].meaning, CHECKS[code].action
        assert "Quebec is given the self-assessed code (B) on an area that holds the QST" in meaning, code
        assert "a code that accrues none (V or C)" in action, code


def test_a_qst_charged_under_code_c_on_an_area_that_holds_none_holds_the_voucher_match_as_its_twin_is(tmp_path):
    """Under C the area's tax other than the GST is its sales tax, in the pay item's tax amount (J-07, J-31). A PST
    charged on an area that holds none holds the voucher match as its twin is (B-3241), but that check asked for "PST"
    by name: Quebec given code C on an area that holds the GST alone (as JD Edwards' tax areas as loaded say, or one
    shared with another province), the QST charged and kept in the expense, went ready matched to its order, its pay
    item's tax amount the GST and the QST (100.03) on an area that works out the GST alone (33.40), though the same
    invoice not matched to its order is held. It is held the same way, the keying sheet and the batch files alike;
    under V there the QST goes on a line of its own as before (B-3549)."""
    js = quebec_area_loaded("ZGST", (5,))
    js.tax_map["QC"] = jde_settings.TaxArea("ZGST", "C")
    none = [
        "tax area ZGST holds the GST only, but code C has the QST charged as the area's sales tax: give QC a tax area "
        "that holds it, or a code that keeps it in the expense (V), in Settings → JD Edwards E1 → tax areas, or key "
        "the voucher by hand"
    ]
    expensed = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", js, expensed)
    assert ready == [] and held[0].why == none
    assert case_batch(tmp_path / "a2", "qc_gst_qst", js, expensed)[2] == {1: none}
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", js, expensed, changes={"po_number": ""})
    assert ready == [] and held[0].why[0].startswith(  # (its twin, not matched to its order)
        "tax area ZGST holds the GST only, but this voucher's tax amount has the QST too"
    )
    js.tax_areas = {}  # (the tax areas not loaded: an area Alberta's supplies go to as well holds the GST alone)
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "V")
    ready, held = case_vouchers(tmp_path / "c", "qc_gst_qst", js, expensed)
    assert ready == [] and held[0].why == none

    js.tax_map["QC"] = jde_settings.TaxArea("ZGST", "V")
    (v,), held = case_vouchers(tmp_path / "d", "qc_gst_qst", js, expensed)
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("V", "ZGST", 33.40)
    assert [(m.on_po, m.amount, m.taxed) for m in v.matches][-1] == (False, 66.63, "N")
    assert jde_keying._check(v) == "734.63 + 33.40 = 768.03: balanced"


def test_quebec_is_held_for_a_qst_jd_edwards_would_accrue_only_under_a_code_that_works_as_b(tmp_path):
    """JD Edwards accrues an area's second tax under a code that works as Oracle's B, one beginning B (J-06, J-33),
    whatever Settings' code for a self-assessed PST is. With that code set to V (B not being used), Quebec's own area
    under V, the QST recovered, was held as if JD Edwards accrued the QST there (B-3543, B-3548): untrue under V, and
    no code to give instead. With it set to C, Quebec under C the same; and on an area that holds the GST alone,
    where the QST kept in the expense is then in the non-taxable amount and on a line of its own, the voucher match
    was held as if the QST were in its tax amount (B-3549), though its twin goes. All go as before; Quebec given B
    is held whatever that setting is (B-3550).

    5 x 114.00 + 98.00 = 668.00, the GST 33.40 and the QST 66.63: gross 768.03."""
    js = quebec_area_loaded()
    js.self_assessed_code = "V"
    (v,), held = case_vouchers(tmp_path / "a", "qc_gst_qst", js)
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.accrued) == ("V", "QC-GSTQST", 100.03, 0.0)
    assert jde_keying._check(v) == "668.00 + 100.03 = 768.03: balanced"
    assert held_from_the_files(tmp_path / "a2", "qc_gst_qst", js) == ({}, {}, [])
    (v,), held = case_vouchers(tmp_path / "b", "qc_gst_qst", js, changes={"po_number": ""})
    assert held == [] and (v.tax_code, v.tax, v.accrued) == ("V", 100.03, 0.0)  # (its twin)
    assert jde_keying._check(v) == "668.00 + 100.03 = 768.03: balanced"

    expensed = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    js.self_assessed_code = "C"
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "C")
    (v,), held = case_vouchers(tmp_path / "c", "qc_gst_qst", js, expensed)
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.accrued) == ("C", "QC-GSTQST", 100.03, 0.0)
    assert jde_keying._check(v) == "668.00 + 100.03 = 768.03: balanced"
    (v,), held = case_vouchers(tmp_path / "d", "qc_gst_qst", js, expensed, changes={"po_number": ""})
    assert held == [] and jde_keying._check(v) == "734.63 + 33.40 = 768.03: balanced"  # (its twin)

    gst_alone = quebec_area_loaded("ZGST", (5,))  # (an area JD Edwards' tax areas as loaded say holds the GST alone)
    gst_alone.self_assessed_code = "C"
    gst_alone.tax_map["QC"] = jde_settings.TaxArea("ZGST", "C")
    (v,), held = case_vouchers(tmp_path / "e", "qc_gst_qst", gst_alone, expensed)
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("C", "ZGST", 33.40)
    assert [(m.on_po, m.amount, m.taxed) for m in v.matches][-1] == (False, 66.63, "N")
    assert jde_keying._check(v) == "734.63 + 33.40 = 768.03: balanced"
    assert case_batch(tmp_path / "e2", "qc_gst_qst", gst_alone, expensed)[2] == {}
    (v,), held = case_vouchers(tmp_path / "f", "qc_gst_qst", gst_alone, expensed, changes={"po_number": ""})
    assert held == [] and (v.tax_code, v.tax) == ("C", 33.40)  # (its twin)

    js.self_assessed_code = "V"  # (Quebec given B all the same: JD Edwards accrues by the code, not by the setting)
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "B")
    twice = [
        "the QST is charged, but with code B tax area QC-GSTQST has JD Edwards accrue the QST itself (self-assessed, "
        "J-33), so it would be paid twice: give QC a code that takes the QST as charged (V: recovered, or C: kept in "
        "the expense) in Settings → JD Edwards E1 → tax areas, or key the voucher by hand"
    ]
    ready, held = case_vouchers(tmp_path / "g", "qc_gst_qst", js, expensed)
    assert ready == [] and held[0].why == twice
    assert case_batch(tmp_path / "g2", "qc_gst_qst", js, expensed)[2] == {1: twice}
    ready, held = case_vouchers(tmp_path / "h", "qc_gst_qst", js, expensed, changes={"po_number": ""})
    assert ready == [] and held[0].why == twice  # (its twin)


def test_a_qst_jd_edwards_would_accrue_holds_its_voucher_match_with_that_one_reason_whatever_the_tax_setup(tmp_path):
    """Quebec given code B on its own area holding the QST, the QST charged and recovered by the Tax setup, matched to
    its order: beside why it is held (JD Edwards would accrue the QST itself, so it would be paid twice: B-3543) the
    voucher match said the code "has JD Edwards keep it in the expense", and to set the QST to kept in the expense.
    Those are B-3530's words for code C: under B JD Edwards takes no QST charged at all, and the Tax setup changed so
    leaves the voucher held. It is held with the one reason, as its twin is, on the keying sheet, the batch files and
    the review screen; under C the reason is said as before (B-3551)."""
    js = quebec_area_loaded()
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "B")
    twice = [
        "the QST is charged, but with code B tax area QC-GSTQST has JD Edwards accrue the QST itself (self-assessed, "
        "J-33), so it would be paid twice: give QC a code that takes the QST as charged (V: recovered, or C: kept in "
        "the expense) in Settings → JD Edwards E1 → tax areas, or key the voucher by hand"
    ]
    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", js)  # (the QST recovered)
    assert ready == [] and held[0].why == twice
    own, match, screen = held_from_the_files(tmp_path / "a2", "qc_gst_qst", js)
    assert (own, match) == ({}, {1: twice})
    assert [(code, said) for _s, code, said, _l in screen] == [
        ("PO_VOUCHER_MATCH", f"JD Edwards' voucher match can't be keyed from the keying sheet: {twice[0]}")
    ]
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", js, changes={"po_number": ""})
    assert ready == [] and held[0].why == twice  # (its twin, not matched to its order)

    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "C")
    ready, held = case_vouchers(tmp_path / "c", "qc_gst_qst", js)
    assert ready == [] and held[0].why == [
        "the QST is recovered (GL accounts & tax), but tax area QC-GSTQST with code C has JD Edwards keep it in the "
        "expense on a voucher match: set it to kept in the expense, or give QC a code that recovers it (V), in "
        "Settings → JD Edwards E1 → tax areas"
    ]


def test_quebecs_premium_tax_under_a_blank_code_goes_whatever_the_code_for_a_self_assessed_pst_is(tmp_path):
    """JD Edwards accrues an area's second tax under a code beginning B (J-06, J-33), and a blank code is not one:
    AP Coder keys no tax with it. Quebec given a blank code on its own area, its tax on insurance premiums charged
    alone (a PST of Quebec's, T-26), matched to its order: with Settings' code for a self-assessed PST blank too, the
    voucher match was held, the blank code taken for the self-assessed one ("with code  tax area QC-GSTQST has JD
    Edwards accrue the PST itself"), though its twin went, and the voucher match too with that setting B. By the
    letter of its code (B-3550) it goes whatever that setting is: its rows not taxed, the premium tax on a line of
    its own, no tax on the pay item, on the keying sheet, the batch files and the review screen (B-3556).

    3 x 114.00 + 98.00 = 440.00; the premium tax at 9%, 39.60: gross 479.60."""
    lines = {1: {"quantity": 3.0, "amount": 342.0, "taxes_applied": ["PST"]}, 2: {"taxes_applied": ["PST"]}}
    charged = {"tax_type": "PST", "province": "QC", "rate": 0.09, "taxable_amount": 440.0, "tax_amount": 39.60}
    premium = {"subtotal": 440.0, "tax_lines": [charged], "tax_total": 39.60, "grand_total": 479.60}
    for n, setting in enumerate(("", "B", "V")):
        js = quebec_area_loaded()
        js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "")
        js.self_assessed_code = setting
        ready, held = case_vouchers(tmp_path / f"a{n}", "qc_gst_qst", js, items=lines, changes=premium)
        assert [h.why for h in held] == [], setting
        (v,) = ready
        assert (v.tax_code, v.tax_area, v.tax, v.accrued) == ("", "QC-GSTQST", None, 0.0), setting
        assert [(m.on_po, m.amount, m.taxed, m.tax_code) for m in v.matches] == [
            (True, 342.0, "N", ""), (True, 98.0, "N", ""), (False, 39.60, "N", "E"),
        ], setting  # fmt: skip
        assert jde_keying._check(v) == "479.60 + 0.00 = 479.60: balanced", setting
        files = held_from_the_files(tmp_path / f"b{n}", "qc_gst_qst", js, items=lines, changes=premium)
        assert files == ({}, {}, []), setting
        twin = {**premium, "po_number": ""}
        (v,), held = case_vouchers(tmp_path / f"c{n}", "qc_gst_qst", js, items=lines, changes=twin)
        assert held == [] and (v.tax_code, v.tax, v.accrued) == ("", None, 0.0), setting
        assert [line.amount for line in v.lines] == [372.78, 106.82], setting  # (the premium tax inside each line)


def billed_alike(lines: dict, charged: list[tuple[str, str, float, float]], subtotal: float) -> tuple[dict, dict]:
    """(the lines' changes, the invoice's) for ``lines`` {line number: (quantity, amount)} each charged every tax of
    ``charged`` [(tax, province, rate, tax amount)], on ``subtotal``."""
    taxes = [tax for tax, *_rest in charged]
    items = {n: {"quantity": q, "amount": amount, "taxes_applied": taxes} for n, (q, amount) in lines.items()}
    tax_lines = [{"tax_type": tax, "province": province, "rate": rate, "taxable_amount": subtotal, "tax_amount": amount}
                 for tax, province, rate, amount in charged]  # fmt: skip
    total = round(sum(amount for *_rest, amount in charged), 2)
    return items, {"subtotal": subtotal, "tax_lines": tax_lines, "tax_total": total,
                   "grand_total": round(subtotal + total, 2)}  # fmt: skip


def test_a_pst_charged_under_code_b_is_held_as_paid_twice_whatever_the_code_for_a_self_assessed_pst_is(tmp_path):
    """JD Edwards accrues an area's PST itself under a code beginning B (J-06, J-33), whatever Settings' code for a
    self-assessed PST is. With that setting V, C or blank and BC given B on its own area (which holds the PST), the PST
    charged went ready, matched to its order or not: paid to the supplier in the gross and accrued again by JD Edwards.
    Only that setting B held it (as paid twice on a voucher match, by the accrual's taxable amount on its twin). It is
    held as paid twice by the code's letter, the voucher match and its twin, the keying sheet and the batch files
    alike; with the setting B, as before (B-3578).

    15 x 24.00 + 30 x 14.50 = 795.00: the GST 39.75 and BC's PST 55.65, gross 890.40."""
    from ap_coder.bench.jde_po_vouchers import area_settings

    items, bill = billed_alike({1: (15.0, 360.0), 2: (30.0, 435.0)}, [("GST", "", 0.05, 39.75),
                                                                     ("PST", "BC", 0.07, 55.65)], 795.0)  # fmt: skip
    twice = [
        "the PST is charged, but with code B tax area BC-GSTPST has JD Edwards accrue the PST itself (self-assessed, "
        "J-33), so it would be paid twice: give BC a code that keeps the PST charged in the expense (C or V) in "
        "Settings → JD Edwards E1 → tax areas, or key the voucher by hand"
    ]
    for n, setting in enumerate(("V", "C", "", "B")):
        js = area_settings()
        js.tax_map["BC"] = jde_settings.TaxArea("BC-GSTPST", "B")
        js.self_assessed_code = setting
        ready, held = case_vouchers(tmp_path / f"a{n}", "bc_gst_pst", js, items=items, changes=bill)
        assert ready == [] and held[0].why == twice, setting
        own, match, _screen = held_from_the_files(tmp_path / f"b{n}", "bc_gst_pst", js, items=items, changes=bill)
        assert (own, match) == ({}, {1: twice}), setting
        twin = {**bill, "po_number": ""}
        ready, held = case_vouchers(tmp_path / f"c{n}", "bc_gst_pst", js, items=items, changes=twin)
        if setting == "B":  # (as before: by the accrual's taxable amount)
            assert ready == [] and held[0].why and held[0].why != twice
            continue
        assert ready == [] and held[0].why == twice, setting
        own, match, _screen = held_from_the_files(tmp_path / f"d{n}", "bc_gst_pst", js, items=items, changes=twin)
        assert (own, match) == ({1: twice}, {}), setting

    js = area_settings()  # (code C, as a set-up has it: goes as before)
    js.self_assessed_code = "V"
    (v,), held = case_vouchers(tmp_path / "e", "bc_gst_pst", js, items=items, changes=bill)
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("C", "BC-GSTPST", 95.40)


def test_a_provincial_tax_charged_under_code_b_on_an_area_that_holds_none_holds_the_voucher_match(tmp_path):
    """Under code B JD Edwards works out only the taxes the area holds, accruing its provincial tax itself (J-07,
    J-33); AP Coder keeps a provincial tax charged out of a B voucher's tax amount on an area that holds none only
    under Settings' code for a self-assessed PST. With that setting V, Quebec given B on an area that holds the GST
    alone, its QST charged and kept in the expense, matched to its order, went ready with the GST and the QST as its
    pay item's tax amount on an area of 5%, while JD Edwards works out the GST alone on its rows; its twin, not matched
    to its order, is held for that rate. BC's PST the same. The voucher match is held, with what to change; its twin
    as before, and with the setting B both go as before (B-3578).

    3 x 114.00 + 98.00 = 440.00: the GST 22.00 and the QST 43.89, gross 505.89."""
    items, bill = billed_alike({1: (3.0, 342.0)}, [("GST", "", 0.05, 22.00), ("QST", "QC", 0.09975, 43.89)], 440.0)
    expensed = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    js = quebec_area_loaded("ZGST", (5,))
    js.tax_map["QC"] = jde_settings.TaxArea("ZGST", "B")
    js.self_assessed_code = "V"
    gst_only = [
        "tax area ZGST holds the GST only, but with code B this voucher's tax amount has the QST charged too, "
        "Settings' code for a self-assessed PST being V, not B (under B JD Edwards works out only the taxes the area "
        "holds: J-07, J-33): give QC a code that keeps the QST in the expense (V) in Settings → JD Edwards E1 → tax "
        "areas, or set the code for a self-assessed PST to B there, or key the voucher by hand"
    ]
    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", js, expensed, items=items, changes=bill)
    assert ready == [] and held[0].why == gst_only
    assert case_batch_changed(tmp_path / "a2", "qc_gst_qst", js, expensed, items, bill) == {1: gst_only}
    twin = {**bill, "po_number": ""}
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", js, expensed, items=items, changes=twin)
    assert ready == [] and held[0].why[0].startswith("the tax on the pay item is 14.975%")  # (as before)

    js.self_assessed_code = "B"  # (as before: the QST on a line of its own, the GST alone the pay item's tax)
    (v,), held = case_vouchers(tmp_path / "c", "qc_gst_qst", js, expensed, items=items, changes=bill)
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("B", "ZGST", 22.0)
    assert jde_keying._check(v) == "483.89 + 22.00 = 505.89: balanced"

    items, bill = billed_alike({1: (15.0, 360.0), 2: (30.0, 435.0)}, [("GST", "", 0.05, 39.75),
                                                                     ("PST", "BC", 0.07, 55.65)], 795.0)  # fmt: skip
    js = quebec_area_loaded("ZGST", (5,))
    js.tax_map["BC"] = jde_settings.TaxArea("ZGST", "B")
    js.self_assessed_code = ""
    ready, held = case_vouchers(tmp_path / "d", "bc_gst_pst", js, items=items, changes=bill)
    assert ready == [] and held[0].why == [
        "tax area ZGST holds the GST only, but with code B this voucher's tax amount has the PST charged too, "
        "Settings' code for a self-assessed PST being blank, not B (under B JD Edwards works out only the taxes the "
        "area holds: J-07, J-33): give BC a code that keeps the PST in the expense (V) in Settings → JD Edwards E1 → "
        "tax areas, or set the code for a self-assessed PST to B there, or key the voucher by hand"
    ]


def test_a_pst_accrued_under_a_self_assessed_code_that_is_not_b_is_held(tmp_path):
    """JD Edwards accrues a PST itself only under a code beginning B (J-06, J-33). With Settings' code for a
    self-assessed PST V or C, BC's PST owed and not charged went ready keyed with that code and the PST accrued in its
    tax amount, which under V JD Edwards would take as GST recovered, and none accrued; and a voucher match under V
    said "Code V: JD Edwards accrues the PST not charged on the rows taxed Y itself", in Ontario too. The voucher is
    held, saying so; the untrue note is gone. With the setting B, as before (B-3578).

    15 x 24.00 + 30 x 14.50 = 795.00: the GST 39.75 alone charged; BC's PST owed on it, 55.65."""
    from ap_coder.bench.jde_po_vouchers import area_settings

    items, bill = billed_alike({1: (15.0, 360.0), 2: (30.0, 435.0)}, [("GST", "", 0.05, 39.75)], 795.0)
    twin = {**bill, "po_number": ""}
    for n, setting in enumerate(("V", "C")):
        js = area_settings()
        js.self_assessed_code = setting
        ready, held = case_vouchers(tmp_path / f"a{n}", "bc_gst_pst", js, items=items, changes=twin)
        assert ready == [] and held[0].why == [
            f"the PST owed and not charged would be accrued in this voucher's tax amount (55.65), code {setting} being "
            "Settings' code for a self-assessed PST, but JD Edwards accrues a PST itself only under a code beginning B "
            "(J-06, J-33), so it would accrue none. Set the code for a self-assessed PST to B in Settings → JD Edwards "
            "E1, or key the voucher by hand and book the PST from the Self-assessment report"
        ], setting
    js = area_settings()  # (the setting B: as before)
    (v,), held = case_vouchers(tmp_path / "b", "bc_gst_pst", js, items=items, changes=twin)
    assert held == [] and (v.tax_code, v.accrued) == ("B", 55.65)

    items, bill = billed_alike({1: (5.0, 445.0), 2: (2.0, 225.0)}, [("HST", "ON", 0.13, 87.10)], 670.0)
    js = area_settings()
    js.self_assessed_code = "V"
    (v,), held = case_vouchers(tmp_path / "c", "on_hst", js, items=items, changes=bill)
    assert held == [] and not [n for n in v.notes if "accrues the PST" in n], v.notes


def test_a_provincial_tax_charged_under_code_b_on_an_area_that_holds_none_holds_the_voucher_not_matched_too(tmp_path):
    """Under code B JD Edwards works out only the taxes the area holds (J-07, J-33). With Settings' code for a
    self-assessed PST V, C or blank, a provincial tax charged under B on an area that holds the GST alone stays in the
    pay item's tax amount: B-3578 held the voucher match for it and took the voucher not matched to its order as held
    for its rate. That rate is not asked of a credit, and is no area's when the tax charged is not the law's to the
    cent or is Quebec's tax on insurance premiums alone: those went ready, a tax in the tax amount the area doesn't
    hold. They are held in the voucher match's words, on the keying sheet, the batch files and the review screen; one
    held for its rate is held as before, and with the setting B all go as before (B-3609).

    A credit of 2 x 114.00 + 98.00 = 326.00: the GST 16.30 and the QST 32.52, gross 374.82.
    20 x 24.00 + 12 x 14.50 = 654.00: the GST 32.70 and BC's PST 45.78, charged a dollar over, 46.78.
    4 x 114.00 + 98.00 = 554.00: Quebec's tax on insurance premiums at 9%, 49.86."""

    def said(province: str, tax: str, setting: str) -> list[str]:
        return [
            f"tax area ZGST holds the GST only, but with code B this voucher's tax amount has the {tax} charged too, "
            f"Settings' code for a self-assessed PST being {setting}, not B (under B JD Edwards works out only the "
            f"taxes the area holds: J-07, J-33): give {province} a code that keeps the {tax} in the expense (V) in "
            "Settings → JD Edwards E1 → tax areas, or set the code for a self-assessed PST to B there, or key the "
            "voucher by hand"
        ]

    def under_b(province: str, setting: str) -> jde_settings.JdeSettings:
        js = quebec_area_loaded("ZGST", (5,))
        js.tax_map[province] = jde_settings.TaxArea("ZGST", "B")
        js.self_assessed_code = setting
        return js

    kept = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    gst_qst = [("GST", "", 0.05, -16.30), ("QST", "QC", 0.09975, -32.52)]
    items, bill = billed_alike({1: (-2.0, -228.0), 2: (-1.0, -98.0)}, gst_qst, -326.0)
    credit = {**bill, "po_number": ""}
    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", under_b("QC", "V"), kept, items=items, changes=credit)
    assert ready == [] and held[0].why == said("QC", "QST", "V")
    files = held_from_the_files(tmp_path / "a2", "qc_gst_qst", under_b("QC", "V"), kept, items=items, changes=credit)
    assert files[:2] == ({1: said("QC", "QST", "V")}, {})
    assert [code for _severity, code, _said, _line in files[2]] == ["TAX_AREA_BY_HAND"]
    # (what the hold says to do: Quebec given V keeps the QST in the lines, the GST alone the pay item's tax)
    js = under_b("QC", "V")
    js.tax_map["QC"] = jde_settings.TaxArea("ZGST", "V")
    (v,), held = case_vouchers(tmp_path / "a3", "qc_gst_qst", js, kept, items=items, changes=credit)
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.gross) == ("V", "ZGST", -16.30, -374.82)
    # (or the setting B, as before)
    (v,), held = case_vouchers(tmp_path / "a4", "qc_gst_qst", under_b("QC", "B"), kept, items=items, changes=credit)
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.gross) == ("B", "ZGST", -16.30, -374.82)

    lines = {1: (20.0, 480.0), 2: (12.0, 174.0)}
    items, bill = billed_alike(lines, [("GST", "", 0.05, 32.70), ("PST", "BC", 0.07, 46.78)], 654.0)
    over = {**bill, "po_number": ""}
    ready, held = case_vouchers(tmp_path / "b", "bc_gst_pst", under_b("BC", "C"), items=items, changes=over)
    assert ready == [] and held[0].why == said("BC", "PST", "C")
    items, bill = billed_alike(lines, [("GST", "", 0.05, 32.70), ("PST", "BC", 0.07, 45.78)], 654.0)
    exact = {**bill, "po_number": ""}  # (the PST to the cent: 12% on an area of 5%, held for that rate, as before)
    ready, held = case_vouchers(tmp_path / "b2", "bc_gst_pst", under_b("BC", "C"), items=items, changes=exact)
    assert ready == [] and len(held[0].why) == 1
    assert held[0].why[0].startswith("the tax charged is 12% (78.48 on 654.00)")

    lines = {1: {"quantity": 4.0, "amount": 456.0, "taxes_applied": ["PST"]}, 2: {"taxes_applied": ["PST"]}}
    charged = {"tax_type": "PST", "province": "QC", "rate": 0.09, "taxable_amount": 554.0, "tax_amount": 49.86}
    premium = {"subtotal": 554.0, "tax_lines": [charged], "tax_total": 49.86, "grand_total": 603.86, "po_number": ""}
    ready, held = case_vouchers(tmp_path / "c", "qc_gst_qst", under_b("QC", ""), items=lines, changes=premium)
    assert ready == [] and held[0].why == said("QC", "PST", "blank")
    (v,), held = case_vouchers(tmp_path / "c2", "qc_gst_qst", under_b("QC", "B"), items=lines, changes=premium)
    assert held == [] and (v.tax, v.gross) == (None, 603.86)  # (as before: the premium tax inside the lines)


def case_batch_changed(tmp_path, name, js, setup, items, changes):
    """What holds the test set's case ``name``, its lines and fields changed, from the batch files' voucher match."""
    return held_from_the_files(tmp_path, name, js, setup, items=items, changes=changes)[1]


def test_the_holds_and_notes_of_a_self_assessed_tax_name_the_tax_and_the_code_they_are_about(tmp_path):
    """B-3582: sentences that were untrue, each about the tax JD Edwards would accrue itself. Quebec's QST owed on
    some lines only was held as "PST is owed on some lines ..." and, under V (Settings' code for a self-assessed PST),
    as "with code B JD Edwards would accrue PST on every line". BC's code and that setting both blank, a PST charged
    on a voucher match: "with code  tax area ..." (a blank code accrues nothing). Quebec under B on an area that is
    not one of JD Edwards' tax areas as loaded, or has no row in force that day: "can't be told" (of the PST) beside
    "has JD Edwards accrue the QST". A ready Quebec voucher match under V with that setting V said "Code V: JD Edwards
    accrues the PST not charged"; one under B on a GST-only area, its QST charged, "PST to self-assess: QC PST". Each
    now says what is so, or nothing; what is held and what goes is as before.

    4 x 114.00 + 98.00 = 554.00, the second zero-rated: the GST 22.80 and the QST 45.49 on 456.00."""
    from ap_coder.bench.jde_po_vouchers import area_settings
    from tests.erp.test_jde_tax_areas import f4008

    items, bill = billed_alike({1: (4.0, 456.0)}, [("GST", "", 0.05, 22.80), ("QST", "QC", 0.09975, 45.49)], 554.0)
    for tax_line in bill["tax_lines"]:
        tax_line["taxable_amount"] = 456.0
    items[2] = {"taxes_applied": [], "tax_status": "zero_rated"}
    js = quebec_area_loaded()
    js.self_assessed_code = "V"
    mixed = [
        "QST is owed on some lines and not on others (exempt): code V is Settings' code for a self-assessed PST, "
        "which AP Coder keys only when every line owes it. Check the lines' tax codes, or send it with the tax coded "
        "to G/L accounts and book the QST from the Self-assessment report"
    ]
    ready, held = case_vouchers(tmp_path / "a", "qc_gst_qst", js, items=items, changes={**bill, "po_number": ""})
    assert ready == [] and held[0].why == mixed

    items, bill = billed_alike({1: (15.0, 360.0), 2: (30.0, 435.0)}, [("GST", "", 0.05, 39.75),
                                                                     ("PST", "BC", 0.07, 55.65)], 795.0)  # fmt: skip
    js = area_settings()
    js.tax_map["BC"] = jde_settings.TaxArea("BC-GSTPST", "")
    js.self_assessed_code = ""
    ready, held = case_vouchers(tmp_path / "b", "bc_gst_pst", js, items=items, changes=bill)
    assert ready == [] and held[0].why[-1] == (
        "the PST is charged, but BC's code is blank, and so is Settings' code for a self-assessed PST: AP Coder can't "
        "tell whether the PST is to be self-assessed. Give BC a code that keeps the PST charged in the expense (C or "
        "V) in Settings → JD Edwards E1 → tax areas, or set the code for a self-assessed PST (B), or key the voucher "
        "by hand"
    ), held[0].why

    twin = {"po_number": ""}
    js = quebec_area_loaded()
    js.tax_map["QC"] = jde_settings.TaxArea("ZQCXX", "B")
    ready, held = case_vouchers(tmp_path / "c", "qc_gst_qst", js, changes=twin)
    unknown = [
        "tax area ZQCXX (QC, Settings → JD Edwards E1 → tax areas) is not one of JD Edwards' tax areas as loaded, so "
        "JD Edwards would not take it. Fix the tax areas first: Settings → JD Edwards E1 → Use JD Edwards' tax areas, "
        "choose QC's area and code, then Save the tax areas (or ask the pilot tester); the invoice then goes as any "
        "other"
    ]
    assert ready == [] and held[0].why == unknown
    ready, held = case_vouchers(tmp_path / "c2", "qc_gst_qst", js)  # (matched to its order: no reason in its place)
    assert ready == [] and held[0].why == unknown
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "")
    js.self_assessed_code = ""  # (a blank code taken for Settings' blank one)
    items, bill = billed_alike({1: (4.0, 456.0)}, [("GST", "", 0.05, 22.80), ("QST", "QC", 0.09975, 45.49)], 554.0)
    for tax_line in bill["tax_lines"]:
        tax_line["taxable_amount"] = 456.0
    items[2] = {"taxes_applied": [], "tax_status": "zero_rated"}
    ready, held = case_vouchers(tmp_path / "c3", "qc_gst_qst", js, items=items, changes={**bill, **twin})
    assert ready == [] and held[0].why[0].startswith(
        "QST is owed on some lines and not on others (exempt): a blank code is, that setting blank too, Settings' "
        "code for a self-assessed PST, which AP Coder keys only when every line owes it."
    ), held[0].why
    js = quebec_area_loaded()
    js.tax_map["QC"] = jde_settings.TaxArea("ZQCXX", "B")
    js.tax_map["QC"] = jde_settings.TaxArea("QC-GSTQST", "B")
    js.tax_areas = f4008(("QC-GSTQST", "2013-01-01", "2026-06-30", [5, 9.975], 0))
    ready, held = case_vouchers(tmp_path / "d", "qc_gst_qst", js, changes=twin)
    assert ready == [] and held[0].why == [
        "tax area QC-GSTQST has no row in force on 2026-10-20 in JD Edwards' tax areas as loaded: JD Edwards takes "
        "the area's rates from the row in force on the Service/Tax date, so whether it accrues the QST with code B "
        "can't be told. Load the tax areas again, or key it by hand"
    ]

    js = quebec_area_loaded()
    js.self_assessed_code = "V"
    (v,), held = case_vouchers(tmp_path / "e", "qc_gst_qst", js)
    assert held == [] and not [n for n in v.notes if "accrues the PST" in n], v.notes

    kept = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    js = quebec_area_loaded("ZGST", (5,))
    js.tax_map["QC"] = jde_settings.TaxArea("ZGST", "B")
    (v,), held = case_vouchers(tmp_path / "f", "qc_gst_qst", js, kept, changes=twin)
    assert held == [] and not [n for n in v.notes if "to self-assess" in n], v.notes
    items, gst_alone = billed_alike({1: (4.0, 456.0)}, [("GST", "", 0.05, 27.70)], 554.0)
    (v,), held = case_vouchers(tmp_path / "g", "qc_gst_qst", js, kept, items=items, changes={**gst_alone, **twin})
    assert held == [] and v.notes[-1] == (
        "QST to self-assess: QC QST on 554.00. Tax area ZGST holds no QST, so code B has JD Edwards accrue none: "
        "book it from AP Coder's Self-assessment report, which lists it."
    ), v.notes
    items, premium = billed_alike({1: (4.0, 456.0), 2: (1.0, 98.0)}, [("PST", "QC", 0.09, 49.86)], 554.0)  # (T-26)
    (v,), held = case_vouchers(tmp_path / "h", "qc_gst_qst", js, kept, items=items, changes={**premium, **twin})
    assert held == [] and not [n for n in v.notes if "to self-assess" in n], v.notes


def test_a_province_with_no_pst_on_code_b_gets_no_note_to_self_assess_one():
    """B-3651: an Ontario invoice charged the HST, Ontario keyed under code B (Settings' code for a self-assessed
    PST) on an area JD Edwards' tax areas as loaded say holds the HST alone, said "PST to self-assess: ON PST on ...
    book it from AP Coder's Self-assessment report, which lists it": Ontario levies no PST (T-02) and the report lists
    nothing for it (T-15). The note is said only of a tax the report lists for that province; what is keyed is the
    same. A BC invoice charged the GST alone, under code B on the GST-only area, still gets it.

    320.00 + 185.00 = 505.00: the HST 13% is 65.65, the GST 5% 25.25."""
    from ap_coder.coding import taxreturn
    from tests.erp.test_jde_tax_areas import f4008

    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, company="00001", default_bu="HQ",
                                  terms_codes={"Net 30": "N30"}, self_assessed_code="B")  # fmt: skip
    js.tax_map.update(ON=jde_settings.TaxArea("ZONH", "B"), BC=jde_settings.TaxArea("ZGST", "B"))
    js.tax_areas = f4008(("ZGST", "2008-01-01", "", [5], 0), ("ZONH", "2010-07-01", "", [13], 0))
    lines = lambda t: [line(1, 320.0, taxes=[t], cc="HQ"), line(2, 185.0, taxes=[t], cc="HQ")]  # noqa: E731
    on = coded(doc(lines("HST"), [tl("HST", "ON", 0.13, 505.0, 65.65)], payment_terms="Net 30"))
    bc = coded(doc(lines("GST"), [tl("GST", "", 0.05, 505.0, 25.25)], prov="BC", payment_terms="Net 30"), inv_id=2)
    assert taxreturn.self_assessment_facts(on["final_output"])["base"]["PST"] == 505.0  # (owed nowhere but here)
    (v,), held = jde_keying.vouchers([on], js, lambda final: "10023")
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("B", "ZONH", 65.65)
    assert not [n for n in v.notes if "self-assess" in n], v.notes
    (v,), held = jde_keying.vouchers([bc], js, lambda final: "10023")
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("B", "ZGST", 25.25)
    assert v.notes[-1] == (
        "PST to self-assess: BC PST on 505.00. Tax area ZGST holds no PST, so code B has JD Edwards accrue none: book "
        "it from AP Coder's Self-assessment report, which lists it."
    ), v.notes


def test_jd_edwards_working_out_another_tax_than_the_invoice_charges_is_a_warning(tmp_path):
    """D-265: JD Edwards works the tax out of the rows at the area's rate: when the invoice charges another (here a
    dollar more GST than 5% of the lines), the sheet warns to check it, the voucher still adds up to the gross."""
    from ap_coder.bench.jde_po_vouchers import pilot_settings

    more = {"tax_lines": [tl("GST", "", 0.05, 785.8, 40.29)], "tax_total": 40.29, "grand_total": 826.09}
    (v,), held = case_vouchers(tmp_path, "ab_gst", pilot_settings(), changes=more)
    assert held == [] and v.balanced
    assert (
        "At tax area CDNGST's 5% (GST), JD Edwards works out 39.29 on the rows taxed Y, but the invoice charges "
        "40.29: check the tax JD Edwards shows against the invoice before saving the voucher."
    ) in v.warnings


def test_a_tax_keyed_on_a_line_of_its_own_carries_the_subledger_of_the_po_line_it_goes_with(tmp_path):
    """B-2661: BC's PST kept in the expense on the pilot's GST-only tax area is keyed on a G/L line of its own on the
    PO line's account (D-265). A PO line coded to an account whose posting edit code is L carries its subledger and
    type (D-268), and its rows had them, but the PST's line on that account had none: JD Edwards refuses a line on an
    L account without its subledger. It carries the PO line's, a line for each subledger."""
    from ap_coder.bench import jde_company, jde_exports, jde_po_vouchers
    from ap_coder.coding import po
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.store import Store
    from ap_coder.web.files import read_sheet

    case = next(c for c in jde_po_vouchers.cases(jde_company.build(1, "small", 2025)) if c.name == "bc_gst_pst")
    store = Store(tmp_path / "ap.db")
    sheet, _ = read_sheet("po.xlsx", jde_exports.open_po_lines_xlsx(case.po_lines))
    rows = po.rows_from_records(sheet.to_dict("records"), po.map_columns(list(sheet.columns)))[0]
    for row, subledger in zip(rows, ("00012345", "00067890"), strict=True):
        row.update(subledger=subledger, subledger_type="A")
    store.import_purchase_orders(rows)
    final = case.coding()
    final["gl_distribution"] = exports.build_gl_distribution(InvoiceCoding.model_validate(final), _setup())
    inv = {"id": 1, "final_output": final}
    js = jde_po_vouchers.pilot_settings()
    (v,), held = jde_keying.vouchers([inv], js, lambda f: str(case.supplier.number), on=ON_DAY,
                                     po_matches=jde_keying.po_matches(store, [inv], js.charge_account))  # fmt: skip
    assert held == [] and v.balanced
    assert [(m.on_po, m.amount, m.subledger, m.subledger_type) for m in v.matches] == [
        (True, 480.0, "00012345", "A"), (True, 435.0, "00067890", "A"),
        (False, 33.6, "00012345", "A"), (False, 30.45, "00067890", "A")]  # fmt: skip


def test_a_lines_subledger_and_units_are_keyed_on_the_sheet_as_the_batch_files_send_them():
    """B-3807: a G/L line with units (an account whose posting edit code is U) and no subledger of its own was keyed
    without the subledger the account mapping gives it, while F0911Z1 sends that subledger (D-268): the voucher typed
    from the sheet posted without it. Made-up: diesel on 6420 / CC100, mapped to BU 100, subledger 4471 type E (the
    truck). The line's own subledger and type when it has one, else the mapping's; its units either way."""
    truck = jde_settings.GlMap("6420", "CC100", "100", "6420", "", "4471", "E")
    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, default_bu="100", gl_map=[truck])
    mine = (("subledger", "00012345"), ("subledger_type", "A"))
    cases = {(): ("4471", "E", None), (("units", 1250),): ("4471", "E", 1250),
             mine: ("00012345", "A", None), (*mine, ("units", 1250)): ("00012345", "A", 1250)}  # fmt: skip
    for own, want in cases.items():
        fuel = {**line(1, 1562.50, gl="6420", taxes=["GST"]), **dict(own)}
        inv = coded(doc([fuel], [tl("GST", "", 0.05, 1562.50, 78.13)], prov="AB"))
        _, dists, _ = jde_zfiles.voucher_rows(inv, "10023", js)
        sent = [(d["VNSBL"], d["VNSBLT"], float(d["VNU"]) if d["VNU"] else None) for d in dists]
        (voucher,), held = jde_keying.vouchers([inv], js, lambda final: "10023")
        assert held == []
        assert [(li.subledger, li.subledger_type, li.units) for li in voucher.lines] == sent == [want], own


def test_a_us_companys_po_matched_voucher_keys_the_sales_tax_charged_on_lines_of_their_own(tmp_path):
    """B-2662: a company not checked for Canadian tax (a US one, D-267) has its voucher keyed with the exempt code,
    JD Edwards working out no tax, the tax kept as charged. Its voucher match rows are the lines before tax, so with
    the sales tax charged they never added up to the gross and every such voucher was held ("check the lines and the
    taxes against the invoice"). The tax charged goes on a G/L line of its own on each PO line's account, Tax N, as
    a tax JD Edwards does not work out does (D-265), and the voucher adds up to the gross."""
    from ap_coder.core.schema import COMPANY_TAX
    from ap_coder.core.store import Store
    from tests.erp.test_jde import USD, _invoice

    area = {COMPANY_TAX: {"tax_area": "WA-KING", "from": "PO 30981"}}
    inv = _invoice(USD, company="00310", po_number="30981", **area)
    final = inv["final_output"]
    store = Store(tmp_path / "ap.db")
    store.import_purchase_orders([
        {"po_number": "30981", "vendor_name": final["vendor_name"], "supplier_number": "71008", "order_type": "OP",
         "order_company": "00310", "line_number": li["line_number"], "erp_line": f"{li['line_number']}.000",
         "description": li["description"], "quantity": li["quantity"], "unit_price": li["unit_price"],
         "amount": li["amount"], "open_quantity": li["quantity"], "uom": "EA", "gl_code": "6420" if n < 2 else "1450",
         "cost_center": "3100", "status": "open", "currency": "USD"}
        for n, li in enumerate(final["line_items"])])  # fmt: skip
    js = settings(po_matched=True)
    js.company_currencies = {"00310": "USD"}
    (v,), held = jde_keying.vouchers([inv], js, lambda f: "71008", on=ON_DAY,
                                     po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
    assert held == [] and v.balanced, held
    assert [(m.on_po, m.amount, m.account, m.taxed, m.tax_code, m.tax_area) for m in v.matches] == [
        (True, 735.0, "3100.6420", "N", "E", "WA-KING"), (True, 3600.0, "3100.6420", "N", "E", "WA-KING"),
        (True, 2480.0, "3100.1450", "N", "E", "WA-KING"), (True, 45.0, "3100.1450", "N", "E", "WA-KING"),
        (False, 448.67, "3100.6420", "N", "E", ""), (False, 261.34, "3100.1450", "N", "E", "")]  # fmt: skip
    assert jde_keying._check(v) == "7,570.01 + 0.00 = 7,570.01: balanced"


def test_what_a_keying_sheet_matches_on_one_po_line_is_held_against_what_is_open_all_together(tmp_path):
    """B-2663: the quantity matched over what JD Edwards had open on a PO line was looked for row by row: an invoice
    billing a line's bags on two lines (60 and 60 of the 100 open) said twice "60 of the 100 open matched; the line
    stays open for 40" and warned of nothing, and so did two invoices of 60 each on one keying sheet; JD Edwards takes
    the first 60 and has 40 left for the rest. What a sheet matches on a PO line is added up, in its order."""
    store = po_store(tmp_path)
    js = settings(po_matched=True)

    def bags(inv_id, *quantities):
        inv = po_invoice(inv_id)
        final = inv["final_output"]
        first = final["line_items"][0]
        final["line_items"] = [{**first, "line_number": n, "quantity": q, "amount": round(q * 5.99, 2)}
                               for n, q in enumerate(quantities, 1)]  # fmt: skip
        subtotal = round(sum(li["amount"] for li in final["line_items"]), 2)
        tax = round(subtotal * 0.05, 2)
        final.update(invoice_number=f"1182{inv_id}", subtotal=subtotal, tax_lines=[tl("GST", "", 0.05, subtotal, tax)],
                     tax_total=tax, grand_total=round(subtotal + tax, 2))  # fmt: skip
        return inv

    def said(invoices):
        ready, held = jde_keying.vouchers(invoices, js, promo_lookup, on=ON_DAY,
                                          po_matches=jde_keying.po_matches(store, invoices))  # fmt: skip
        assert held == []
        return [([w for w in v.warnings if "open" in w], [n for n in v.notes if "open" in n]) for v in ready]

    assert said([bags(1, 60, 60)]) == [(["Order 40917 line 12.000: 120 matched, but JD Edwards had 100 open at "
                                         "the purchase orders' last load: it matches no more than is open."],
                                        [])]  # fmt: skip
    assert said([bags(1, 60), bags(2, 60)]) == [
        ([], ["Order 40917 line 12.000: 60 of the 100 open matched; the line stays open for 40 (do not close it in "
              "Voucher Match)."]),
        (["Order 40917 line 12.000: 60 matched, 120 with the 60 above on this sheet, but JD Edwards had 100 open at "
          "the purchase orders' last load: it matches no more than is open."], []),
    ]  # fmt: skip
    assert said([bags(1, 30), bags(2, 30)])[1] == ([], [
        "Order 40917 line 12.000: 30 of the 100 open matched, 60 with the 30 above on this sheet; the line stays open "
        "for 40 (do not close it in Voucher Match)."])  # fmt: skip


def test_a_voucher_match_the_keying_sheet_would_hold_is_a_check_before_approval(tmp_path):
    """B-2667: a PO-matched voucher's rows the keying sheet can't make for a reason no PO check gives (here a BC line
    charged the GST and not the PST on BC's GST + PST area, its PO line with no area of its own, D-265) were said only
    in the voucher block on the review screen: no check, so the invoice was approved, touchless too, and was then on
    the keying sheet's "Not ready" sheet (what D-75 says never happens). It is the check PO_VOUCHER_MATCH, a warning
    (keyed by hand, it is approved anyway); what a PO check says already (a line on no PO line) is not said twice."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.bench import jde_company, jde_exports, jde_po_vouchers
    from ap_coder.coding import po
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.store import Store
    from ap_coder.web.files import read_sheet

    case = next(c for c in jde_po_vouchers.cases(jde_company.build(1, "small", 2025)) if c.name == "bc_gst_pst")
    store = Store(tmp_path / "ap.db")
    sheet, _ = read_sheet("po.xlsx", jde_exports.open_po_lines_xlsx(case.po_lines))
    store.import_purchase_orders(po.rows_from_records(sheet.to_dict("records"), po.map_columns(list(sheet.columns)))[0])
    codes = {li["predicted_gl_code"] for li in case.coding()["line_items"]} | {"2310", "2320"}
    store.import_accounts("gl_accounts", [{"code": code} for code in sorted(codes)], "code", None)
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, jde_po_vouchers.area_settings())
    final = case.coding()
    final["line_items"][1].update(taxes_applied=["GST"], tax_exempt=["PST"])
    pst = round(480.0 * 0.07, 2)
    final.update(tax_lines=[tl("GST", "", 0.05, 915.0, 45.75), tl("PST", "BC", 0.07, 480.0, pst)],
                 tax_total=round(45.75 + pst, 2), grand_total=round(915.0 + 45.75 + pst, 2))  # fmt: skip

    def issues(coding):
        _, report = finalise_coding(InvoiceCoding.model_validate(coding), store.reference_data(), Settings(),
                                    store=store)  # fmt: skip
        return {i.code: (i.severity, i.message) for i in report.issues if i.code.startswith("PO_")}

    found = issues(final)
    assert found["PO_VOUCHER_MATCH"] == ("warning", (
        "JD Edwards' voucher match can't be keyed from the keying sheet: line 2 “Hi-vis safety vest, class 2” is "
        "charged the GST and not the PST, but tax area BC-GSTPST (code C) has JD Edwards work out both on its row: "
        "give its PO line a tax rate/area for the GST alone in JD Edwards and load the purchase orders again (with "
        "their Tax Rate/Area column), or key the voucher by hand"))  # fmt: skip
    odd = {**final, "line_items": [final["line_items"][0], {**final["line_items"][1], "description": "Artwork proof"}]}
    assert "PO_VOUCHER_MATCH" not in issues(odd) and "PO_LINE_NOT_ON_PO" in issues(odd)  # (said by the PO check)
    assert "PO_VOUCHER_MATCH" not in issues(case.coding())  # (keyed: nothing to say)


def test_a_goods_line_printed_with_no_quantity_matches_its_amount_at_the_po_lines_unit_cost(tmp_path):
    """B-2669 (D-283): an invoice line of goods printed with no quantity was matched with Quantity Matched 1 whatever
    its PO line, so 599.00 of the 100 bags at 5.99 open was keyed as 1 bag, and JD Edwards would leave 99 open on a
    line billed in full. Its amount at the PO line's unit cost is the quantity when that comes out whole (within the
    unit cost's tolerance, to the cent), said under the voucher; else it stays 1, and the sheet says to check it."""
    store = po_store(tmp_path)
    inv = po_invoice()
    final = inv["final_output"]
    final["line_items"][0]["quantity"] = 0  # 599.00 of bags, no quantity printed
    final["line_items"][1].update(quantity=0, amount=86.25)  # 1.5 setups' worth: no whole number of 57.50
    final.update(subtotal=717.25, tax_lines=[tl("GST", "", 0.05, 717.25, 35.86)], tax_total=35.86,
                 grand_total=753.11)  # fmt: skip
    (v,), held = jde_keying.vouchers([inv], settings(po_matched=True), promo_lookup, on=ON_DAY,
                                     po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
    assert held == [] and v.balanced
    assert [(m.line, m.quantity, m.amount) for m in v.matches] == [("12.000", 100, 599.0), ("13.000", 1, 86.25),
                                                                   ("14.000", 1, 32.0)]  # fmt: skip
    assert ("Order 40917 line 12.000: the invoice prints no quantity; Quantity Matched is 100, its amount (599.00) at "
            "the PO line's unit cost 5.99.") in v.notes  # fmt: skip
    assert ("Order 40917 line 13.000: the invoice prints no quantity and its amount (86.25) is no whole number of the "
            "PO line's unit cost 57.50: Quantity Matched is 1. Check the quantity JD Edwards shows for "
            "it.") in v.notes  # fmt: skip


def test_a_line_printed_with_no_quantity_on_a_po_line_costing_a_fraction_of_a_cent_matches_its_whole_count(tmp_path):
    """B-2910 (D-283): JD Edwards keeps a unit cost to 4 decimals. 45.00 of the 1,000 deck screws at 0.045, printed with
    no quantity, was matched as 1 and the line left open for 999: the price worked out (0.045) was rounded to the cent
    (0.04) before it was compared with the unit cost, whose tolerance below 5 cents is less than that rounding. The
    sheet also said the cost as 0.04."""
    from ap_coder.coding import po as po_mod
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.store import Store

    store = Store(tmp_path / "ap.db")
    store.import_purchase_orders([{"po_number": "4513", "vendor_name": "Northern Rebar Supply Ltd.",
                                   "supplier_number": "71120", "order_type": "OP", "order_company": "00210",
                                   "line_number": 1, "erp_line": "1.000", "description": "DECK SCREW #8 2IN",
                                   "quantity": 1000.0, "unit_price": 0.045, "amount": 45.0, "open_quantity": 1000.0,
                                   "uom": "EA", "gl_code": "5010", "cost_center": "1100", "status": "open",
                                   "currency": "CAD"}])  # fmt: skip

    def matched(amount):
        coding = InvoiceCoding.model_validate({
            "vendor_name": "Northern Rebar Supply Ltd.", "invoice_number": "NR-9", "invoice_date": "2026-10-02",
            "po_number": "4513", "currency": "CAD", "subtotal": amount, "tax_total": 0.0, "grand_total": amount,
            "confidence_score": 0.9,
            "line_items": [{"line_number": 1, "description": "DECK SCREW #8 2IN", "quantity": 0, "unit_price": 0,
                            "amount": amount, "predicted_gl_code": "5010",
                            "predicted_cost_center": "1100"}]})  # fmt: skip
        return po_mod.voucher_match(po_mod.match_invoice(coding, store), "4513")

    vm = matched(45.0)
    assert [(r.line, r.quantity, r.quantity_from) for r in vm.rows] == [("1.000", 1000.0, "amount")]
    warnings, notes = [], []
    jde_keying._match_said(vm, warnings, notes)
    assert warnings == [] and notes == ["Order 4513 line 1.000: the invoice prints no quantity; Quantity Matched is "
                                        "1,000, its amount (45.00) at the PO line's unit cost 0.045."]  # fmt: skip
    assert [(r.quantity, r.quantity_from) for r in matched(-45.0).rows] == [(-1000.0, "amount")]  # (a credit)
    assert po_mod.unprinted_quantity(42.5, 0.0085) == (5000.0, "amount")
    assert po_mod.unprinted_quantity(125.0, 0.0125) == (10000.0, "amount")
    assert po_mod.unprinted_quantity(86.25, 57.5) == (1.0, "one")  # (no whole number of it, as before)


def _approved_po_invoice(store, tmp_path, js):
    """``po_invoice`` approved as the review screen approves it (its output from ``finalise_coding``, JD Edwards in
    use with ``js``), on a keying sheet batch: (its id, the batch)."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings

    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, js)
    store.import_accounts("gl_accounts", [{"code": "6420.2210"}], "code", None)
    inv = po_invoice()
    invoice_id = store.add_invoice(tmp_path / "118204.pdf", inv["final_output"], {})
    output, _ = finalise_coding(_coding_of(inv), store.reference_data(), Settings(), store=store,
                                exclude_invoice_id=invoice_id)  # fmt: skip
    store.approve_invoice(invoice_id, output, "Pat Tester")
    return invoice_id, store.create_export_batch([invoice_id], jde_keying.FORMAT, actor="Pat Tester")


def test_a_keying_sheet_made_again_after_the_pos_are_loaded_again_keeps_the_rows_matched_at_approval(tmp_path):
    """B-2671 (D-284): a keying sheet downloaded again after the purchase orders were loaded again (the vouchers keyed,
    JD Edwards closed the bags' line and left it out of its open lines) made the approved invoice's voucher match
    afresh: its bags matched another line or none, the voucher "Not ready". What was matched at approval is kept with
    the invoice, and the sheet keys that each time."""
    from dataclasses import replace
    from decimal import Decimal

    from ap_coder.web.pages.exports import keying_file
    from tests.coding.test_po import _jde_pos
    from tests.pdfs import one_row_po_lines

    store = po_store(tmp_path)
    js = settings(po_matched=True, an8_overrides={vendor_key(PROMO): "4471001"})
    _, batch = _approved_po_invoice(store, tmp_path, js)

    def sheet():
        book = openpyxl.load_workbook(io.BytesIO(keying_file(store, batch)[0]))
        return [[list(r) for r in book[name].iter_rows(values_only=True)] for name in book.sheetnames]

    first = sheet()
    assert [r[3] for r in first[0] if r[0] == "40917"] == ["12.000", "13.000", "14.000"] and len(first[1]) == 1
    bags, setup, freight = one_row_po_lines()
    _jde_pos(store, [replace(bags, vouchered=Decimal(100), closed=True), setup, freight])
    assert sheet() == first


def test_a_kept_match_the_sheet_holds_for_its_po_lines_tax_area_is_ready_once_the_pos_are_loaded_again_with_it(
    tmp_path,
):
    """B-2911 (D-284): a BC line charged the GST and not the PST, its PO line with no tax rate/area of its own, holds
    the voucher match on the keying sheet, which says to give the PO line one in JD Edwards and load the purchase
    orders again with their Tax Rate/Area column. Approved over that warning, its rows were kept with the PO line's tax
    as it was at approval, so once that was done the sheet made again still said the same: Not ready for good. A kept
    row takes its PO line's tax (and its account, when it kept none) from the purchase orders loaded now; what it
    matches, its quantity and amount stay as kept."""
    from dataclasses import replace

    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.bench import jde_company, jde_exports, jde_po_vouchers
    from ap_coder.coding import po
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import VOUCHER_MATCH, InvoiceCoding
    from ap_coder.core.store import Store
    from ap_coder.web.files import read_sheet

    case = next(c for c in jde_po_vouchers.cases(jde_company.build(1, "small", 2025)) if c.name == "bc_gst_pst")
    store = Store(tmp_path / "ap.db")

    def load(data):
        sheet, _ = read_sheet("po.xlsx", data)
        store.import_purchase_orders(po.rows_from_records(sheet.to_dict("records"),
                                                          po.map_columns(list(sheet.columns)))[0])  # fmt: skip

    load(jde_exports.open_po_lines_xlsx(case.po_lines))  # (Open Order Inquiry's: no Tax Rate/Area column)
    codes = {li["predicted_gl_code"] for li in case.coding()["line_items"]} | {"2310", "2320"}
    store.import_accounts("gl_accounts", [{"code": code} for code in sorted(codes)], "code", None)
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    js = jde_po_vouchers.area_settings()
    final = case.coding()
    js.an8_overrides = {vendor_key(final["vendor_name"]): str(case.supplier.number)}
    jde_settings.save(store, js)
    final["line_items"][1].update(taxes_applied=["GST"], tax_exempt=["PST"])
    pst = round(480.0 * 0.07, 2)
    final.update(tax_lines=[tl("GST", "", 0.05, 915.0, 45.75), tl("PST", "BC", 0.07, 480.0, pst)],
                 tax_total=round(45.75 + pst, 2), grand_total=round(915.0 + 45.75 + pst, 2))  # fmt: skip
    invoice_id = store.add_invoice(tmp_path / "EWC-30918.pdf", final, {})
    output, report = finalise_coding(InvoiceCoding.model_validate(final), store.reference_data(), Settings(),
                                     store=store, exclude_invoice_id=invoice_id)  # fmt: skip
    assert "PO_VOUCHER_MATCH" in {i.code for i in report.issues} and VOUCHER_MATCH in output
    store.approve_invoice(invoice_id, output, "Pat Tester")  # (approved over the warning)
    store.create_export_batch([invoice_id], jde_keying.FORMAT, actor="Pat Tester")
    (inv,) = store.get_invoices([invoice_id])

    def sheet():
        return jde_keying.vouchers([inv], js, lambda _: str(case.supplier.number),
                                   po_matches=jde_keying.po_matches(store, [inv], js.charge_account))  # fmt: skip

    ready, (held,) = sheet()
    assert ready == [] and "load the purchase orders again (with their Tax Rate/Area column)" in held.why[0]
    hats, vests = case.po_lines  # what the sheet said: the vests' PO line given a GST-only area, loaded again
    load(jde_exports.order_details_xlsx([replace(hats, tax_code="C", tax_area="BC-GSTPST"),
                                         replace(vests, tax_area="BCGST")]))  # fmt: skip
    (v,), held = sheet()
    assert held == [] and v.balanced
    kept = output[VOUCHER_MATCH]["rows"]
    assert [(m.line, m.quantity, m.amount, m.taxed, m.tax_area) for m in v.matches] == [
        (kept[0]["line"], kept[0]["quantity"], kept[0]["amount"], "Y", "BC-GSTPST"),
        (kept[1]["line"], kept[1]["quantity"], kept[1]["amount"], "Y", "BCGST")]  # fmt: skip


def test_a_kept_subcontract_match_keys_its_retained_amounts_after_the_subcontract_is_loaded_again(tmp_path):
    """D-284 with D-273: a subcontract's progress billing ("Progress billing #3", 85,000: of its two lines only the
    concrete is open for as much, so it is matched by its amount) approved keeps its Voucher Match rows with what a
    subcontract's row needs: its line's retainage percent and the work billed on it before. Once JD Edwards has
    vouchered it and the subcontract is loaded again (the line no longer open for 85,000: made afresh, it would match
    no line, and the work before would count this billing), the keying sheet keys the rows matched at approval: each
    row's Retained Amount, the amount due now, the check line and what is said of the retainage, as they were."""
    from dataclasses import replace
    from decimal import Decimal

    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.bench import jde_exports
    from ap_coder.coding import po
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import PROGRESS_BILLING, VOUCHER_MATCH
    from ap_coder.core.store import Store
    from ap_coder.erp.import_specs import PURCHASE_ORDERS, check
    from ap_coder.web.files import read_sheet
    from ap_coder.web.pages.exports import keying_file
    from tests.coding.test_po import _subcontract_lines

    def load(lines):  # (report 6 of the build sheet, as the Purchase orders page reads it)
        sheet, _ = read_sheet("report6.xlsx", jde_exports.po_lines_report_xlsx(lines))
        found = check(PURCHASE_ORDERS, list(sheet.columns)).found
        store.import_purchase_orders(po.rows_from_records(sheet.to_dict("records"), found)[0])

    store = Store(tmp_path / "ap.db")
    site, concrete, *others = _subcontract_lines()  # (41201: site work 100,000; concrete 150,000, 60,000 vouchered)
    load([replace(site, vouchered=Decimal(20000)), concrete, *others])  # (80,000 and 90,000 open)
    supplier = "Westmeadow Building Services Inc."
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, settings(po_matched=True, po_subcontracts=True,
                                      an8_overrides={vendor_key(supplier): "541706"}))  # fmt: skip
    store.import_accounts("gl_accounts", [{"code": "6420.2210"}], "code", None)
    d = doc([line(1, 85000.0, "6420.2210", ["GST"], desc="Progress billing #3", cc=HQ)],
            [tl("GST", "", 0.05, 85000.0, 4250.0)], prov="AB", vendor_name=supplier, invoice_number="WBS-P-3",
            invoice_date="2026-10-31", payment_terms="Net 30", po_number="41201")  # fmt: skip
    inv = coded(d)
    invoice_id = store.add_invoice(tmp_path / "WBS-P-3.pdf", inv["final_output"], {})
    output, _ = finalise_coding(_coding_of(inv), store.reference_data(), Settings(), store=store,
                                exclude_invoice_id=invoice_id)  # fmt: skip
    output[PROGRESS_BILLING] = {"this_period": 85000.0, "previous": 60000.0, "to_date": 145000.0, "holdback": 8500.0,
                                "holdback_rate": 10.0, "taxes": {"GST": 4250.0}, "amount_due": 80750.0,
                                "release": False, "adds_up": True}  # (as read off its page)  # fmt: skip
    (kept,) = output[VOUCHER_MATCH]["rows"]
    assert (kept["order_type"], kept["line"], kept["amount"], kept["retainage"], kept["billed_before"]) == (
        "OS", "2.000", 85000.0, 10.0, 60000.0)  # fmt: skip
    store.approve_invoice(invoice_id, output, "Pat Tester")
    batch = store.create_export_batch([invoice_id], jde_keying.FORMAT, actor="Pat Tester")

    def sheet():
        book = openpyxl.load_workbook(io.BytesIO(keying_file(store, batch)[0]))
        return [[list(r) for r in book[name].iter_rows(values_only=True)] for name in book.sheetnames]

    first = sheet()
    keyed = first[0]
    assert len(first[1]) == 1 and not [r for r in keyed if r[0] == "Warning"]  # (ready; the work before as printed)
    header = next(r for r in keyed if r[0] == "Order Number")
    assert header[4:8] == ["Quantity Matched", "UM", "Amount Matched", jde_keying.RETAINED]
    (row,) = [r for r in keyed if r[0] == "41201"]
    assert row[:4] + row[6:8] == ["41201", "OS", "00210", "2.000", 85000, 8500]
    assert ["Retained (held back)", 8500, "Amount due now", 80750] in [r[:4] for r in keyed]
    assert any(str(r[3]).endswith("= 80,750.00: balanced") for r in keyed if r[0] == "Check")
    assert any(str(r[1]).startswith("Retainage: each row retains 10% of its amount matched") for r in keyed)
    # Vouchered in JD Edwards, the subcontract loaded again: its concrete open for 5,000 only
    load([replace(site, vouchered=Decimal(20000)), replace(concrete, vouchered=Decimal(145000)), *others])
    afresh = {k: v for k, v in output.items() if k != VOUCHER_MATCH}
    assert jde_keying.po_matches(store, [{"id": invoice_id, "final_output": afresh}])[invoice_id].held
    assert sheet() == first


def test_a_canadian_companys_po_matched_voucher_charged_another_tax_says_why_it_is_held(tmp_path):
    """B-2673: a Canadian company's PO-matched invoice charged a tax that is none of the GST, HST, PST and QST (a tax
    line of type OTHER: a foreign sales tax, a levy read as a tax) was held by the gross check, "the amounts matched
    (688.50) and the tax JD Edwards works out on them (34.43) add up to 722.93, not the gross 727.93: check the lines
    and the taxes against the invoice", though both were right: that tax is on no row and JD Edwards works out none of
    it. It is held for that, said."""
    store = po_store(tmp_path)
    inv = po_invoice()
    final = inv["final_output"]
    final["tax_lines"].append(tl("OTHER", "", 0.0, 688.5, 5.0))
    final.update(tax_total=39.43, grand_total=727.93)
    ready, held = jde_keying.vouchers([inv], settings(po_matched=True), promo_lookup, on=ON_DAY,
                                      po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
    assert ready == [] and held[0].why == [
        "the invoice charges 5.00 of a tax that is none of the GST, HST, PST and QST (a tax line of type OTHER): JD "
        "Edwards works out none of it on a voucher match and it is on no row. Correct the tax line if it is one of "
        "them, or key the voucher by hand"]  # fmt: skip


def test_a_billing_on_an_order_type_typed_as_a_subcontracts_is_a_progress_billing_without_a_percent():
    """Voucher Match's retainage takes an order as a subcontract by Settings' order types of subcontracts: JD Edwards'
    OS by default, a company's own typed beside it (made-up ZB). A billing on a ZB order whose lines have no retainage
    percent is nothing to retain by default; with ZB typed it is a subcontract's progress billing, held for a person
    while subcontract progress billings are off (D-358)."""
    from types import SimpleNamespace

    from ap_coder.coding.po import MatchRow
    from ap_coder.erp import jde_retainage

    row = MatchRow(1, "SITE WORK", "41201", "ZB", "00210", "1.000", None, "", 1000.0, "", None, no_quantity=True)
    voucher = SimpleNamespace(final={}, gross=105000)
    assert jde_retainage.retained(voucher, [row], settings(), 5000, 0.05, [0]).held == []
    held = jde_retainage.retained(voucher, [row], settings(po_subcontract_types=["OS", "ZB"]), 5000, 0.05, [0]).held
    assert len(held) == 1 and "order 41201 ZB" in held[0] and "subcontract progress billings are off" in held[0]


def test_an_order_flagged_for_retainage_with_no_percent_loaded_is_held_with_why(tmp_path):
    """PO-HDR-03: an order whose header's retainage flag is Y but whose retainage percent isn't loaded (none on any of
    its lines) is held on the keying sheet with why, never keyed with nothing held back, and warned on when the
    invoice is matched (PO_RETAINAGE_UNKNOWN); with its percent loaded it is neither (D-360)."""
    from ap_coder.capture.supplier import touchless_gates
    from ap_coder.coding import po as po_mod
    from tests.coding.test_po import _jde_pos

    store = po_store(tmp_path)
    rows = _jde_pos(store)
    store.import_purchase_orders([{**r, "retainage_flag": "Y"} for r in rows])
    inv = po_invoice()
    codes = {f[1]: f for f in po_mod.match_invoice(_coding_of(inv), store, 8).findings}
    assert codes["PO_RETAINAGE_UNKNOWN"][0] == "warning"
    assert "retainage percent isn't loaded" in codes["PO_RETAINAGE_UNKNOWN"][2]
    assert touchless_gates([{"code": "PO_RETAINAGE_UNKNOWN", "severity": "warning"}])  # (always a person)
    js = settings(po_matched=True)
    ready, held = jde_keying.vouchers([inv], js, promo_lookup, on=ON_DAY,
                                      po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
    assert ready == [] and len(held) == 1
    assert any("holds back retainage" in why and "key it by hand or load the percent" in why for why in held[0].why)
    store.import_purchase_orders([{**r, "retainage_flag": "Y", "retainage": 10.0} for r in rows])
    assert "PO_RETAINAGE_UNKNOWN" not in {f[1] for f in po_mod.match_invoice(_coding_of(inv), store, 8).findings}
    matched = jde_keying.po_matches(store, [inv])[8]
    assert not any("holds back retainage" in why for why in matched.held)


def test_an_order_type_typed_as_a_subcontracts_reaches_the_po_match_and_the_keying_sheets_notes(tmp_path):
    """Settings' order types of subcontracts are read where an invoice is matched and keyed, not only where they are
    asked: an order of a made-up type ZB whose lines have no quantity is matched by quantity, its keying sheet noting
    each line's missing quantity, until ZB is typed; then its lump sums are matched by their amount alone and the
    sheet says nothing of their quantity, as an OS order's (D-358)."""
    from ap_coder.coding import po as po_mod
    from ap_coder.core.store import Store
    from tests.coding.test_po import _jde_pos

    store = Store(tmp_path / "ap.db")
    rows = _jde_pos(Store(tmp_path / "read.db"))
    store.import_purchase_orders([{**r, "order_type": "ZB", "quantity": 0.0, "open_quantity": None,
                                   "amount_only": True} for r in rows])  # fmt: skip
    inv = po_invoice()
    js = settings(po_matched=True, po_subcontracts=True)

    def matched_and_noted(types):
        kept = jde_settings.load(store)
        kept.po_subcontract_types = js.po_subcontract_types = types
        jde_settings.save(store, kept)
        quantities = [m.matched_quantity for m in po_mod.match_invoice(_coding_of(inv), store, 8).lines]
        ready, held = jde_keying.vouchers([inv], js, promo_lookup, on=ON_DAY,
                                          po_matches=jde_keying.po_matches(store, [inv]))  # fmt: skip
        assert held == [] and len(ready) == 1
        return quantities, sum("has no quantity in the purchase orders loaded" in n for n in ready[0].notes)

    assert matched_and_noted(["OS"]) == ([100.0, 1.0, 1.0], 3)
    assert matched_and_noted(["OS", "ZB"]) == ([None, None, None], 0)


def test_a_credits_check_line_and_pst_notes_say_its_amounts_as_a_credits():
    """B-3147: a credit's check line printed "- -168.00" and "+ -120.00", and its notes "JD Edwards accrues -168.00 BC
    PST" and "PST -126.00 is owed and not charged (BC PST on -1,800.00)". Each operator now takes the amount's sign,
    and a credit's PST is said as what it takes back, its amounts without a minus sign."""
    from tests.erp.test_jde_tax_areas import company, keyed, prototype
    from tests.erp.test_jde_tax_posting import bc_gst_only, bc_nothing_charged

    accrued = keyed(bc_gst_only((-1500.0, -900.0)), company())
    assert jde_keying._check(accrued) == "-2,568.00 - 120.00 + 168.00 = -2,520.00: balanced"
    (note,) = [n for n in accrued.notes if n.startswith("Code B")]
    assert note.startswith("Code B: this credit takes back 168.00 of BC PST JD Edwards accrued (self-assessed)"), note
    owed = keyed(bc_nothing_charged((-1800.0,)), company())
    assert jde_keying._check(owed) == "-1,800.00 + 0.00 = -1,800.00: balanced"
    (note,) = [n for n in owed.notes if "PST" in n]
    assert note.startswith("PST 126.00 not charged comes off the PST owed (BC PST on a credit of 1,800.00)"), note
    none = keyed(bc_gst_only((-1500.0, -900.0)), prototype())  # (code B on an area that holds no PST)
    assert none.notes[0].startswith("PST self-assessed to take back: BC PST on a credit of 2,400.00. Tax area ZGST")
    sheet = " ".join([jde_keying._check(accrued), *accrued.notes, jde_keying._check(owed), *owed.notes, *none.notes])
    assert "- -" not in sheet and "+ -" not in sheet and "PST -" not in sheet and "on -" not in sheet
    invoice = keyed(bc_gst_only((1500.0, 900.0)), company())  # (an invoice: as before)
    assert jde_keying._check(invoice) == "2,568.00 + 120.00 - 168.00 = 2,520.00: balanced"
    assert any(n.startswith("Code B: JD Edwards accrues 168.00 BC PST (self-assessed)") for n in invoice.notes)


def test_a_kept_voucher_match_on_an_order_closed_or_a_line_gone_since_approval_is_held_from_a_new_batch(store):
    """B-3181: an invoice approved with its Voucher Match rows kept (D-284) was keyed, put in a new batch, as ready
    after a newer pull of the purchase orders closed its order, or left out the line it matches (closed or cancelled
    in JD Edwards since): JD Edwards' Voucher Match offers none of those lines, so the voucher was refused at keying.
    Ready to export and a new batch, of either format, now hold it with why, as an invoice matched afresh is held
    (PO_CLOSED); a batch made already still keys its kept rows (its own vouchers close the order)."""
    from ap_coder.coding import po
    from ap_coder.core.schema import VOUCHER_MATCH, InvoiceCoding
    from ap_coder.web.pages.exports import jde_problems
    from tests.erp import test_e1_readiness as readiness

    order = [(1, "Hex nuts", 40, 12.35), (2, "Washers", 25, 3.20)]

    def load(*numbers):
        store.import_purchase_orders([
            {"po_number": "4500052", "vendor_name": "Acme Ltd", "supplier_number": "10023", "order_type": "ZB",
             "order_company": "00001", "line_number": n, "erp_line": f"{n}.000", "description": desc, "quantity": qty,
             "unit_price": price, "amount": round(qty * price, 2), "open_quantity": qty, "uom": "EA",
             "gl_code": "6010", "cost_center": "HQ", "status": "open", "tax_flag": "Y", "tax_code": "V",
             "tax_area": "ZGST", "currency": "CAD"} for n, desc, qty, price in order if n in numbers])  # fmt: skip

    load(1, 2)
    nuts = {**line(1, 494.0, "6010", ["GST"], desc="Hex nuts"), "quantity": 40, "unit_price": 12.35}
    inv = readiness.invoice([nuts], [tl("GST", "", 0.05, 494.0, 24.70)], po_number="4500052")
    final = inv["final_output"]
    coding = InvoiceCoding.model_validate({k: x for k, x in final.items() if k != "gl_distribution"})
    matched = po.voucher_match(po.match_invoice(coding, store, 1), "4500052")
    final[VOUCHER_MATCH] = po.kept_match(matched)  # (approved: its rows kept)
    js = readiness.company(po_matched=True, an8_overrides={vendor_key("Acme Ltd"): "10023"})

    def held() -> dict[bool, list[str]]:
        return {files: [why for why in jde_problems(store, [inv], js, files).get(1, []) if "Voucher Match" in why]
                for files in (True, False)}  # fmt: skip

    assert held() == {True: [], False: []}
    (key,) = [o["po_key"] for o in store.orders_numbered(po.po_key("4500052"))]
    store.set_po_status(key, po.CLOSED)  # (a Load all that no longer has it closes it: D-344)
    closed = (
        "PO 4500052 is closed in the purchase orders loaded, so JD Edwards' Voucher Match offers none of its "
        "lines: ask the buyer whether it should be reopened, or whether the invoice bills another PO"
    )
    assert held() == {True: [closed], False: [closed]}
    matches = jde_keying.po_matches(store, [inv], js.charge_account)
    (v,), not_ready = jde_keying.vouchers([inv], js, lambda _: "10023", po_matches=matches)
    assert not_ready == [] and [(m.line, m.amount) for m in v.matches] == [("1.000", 494.0)]  # (a batch made: as kept)

    load(2)  # (open again, its line 1.000 closed or cancelled since: left out of the load)
    gone = ("PO 4500052 line 1.000 is no longer open in the purchase orders loaded (closed or cancelled in JD Edwards "
            "since the invoice was approved), so JD Edwards' Voucher Match doesn't offer it: ask the buyer, or "
            "reopen the invoice to match it again")  # fmt: skip
    assert held() == {True: [gone], False: [gone]}
    load(1, 2)
    assert held() == {True: [], False: []}


def test_a_kept_voucher_match_whose_po_line_holds_back_another_retainage_since_approval_is_held_from_a_new_batch(store):
    """B-3188: a kept voucher match (D-284) keys each row's retainage percent as it was at approval; a newer pull
    giving its PO line another percent (or one where it had none) left it ready, so the voucher retained what the line
    held back then and JD Edwards' Voucher Match another amount (with none kept: the holdback paid). Ready to export
    and a new batch now hold it with why, as they do an order whose retainage flag Y has no percent loaded; the same
    percent goes as before."""
    from ap_coder.coding import po
    from ap_coder.core.schema import VOUCHER_MATCH, InvoiceCoding
    from ap_coder.web.pages.exports import jde_problems
    from tests.erp import test_e1_readiness as readiness

    def load(flag: str = "", percent: float | None = None) -> None:
        store.import_purchase_orders([
            {"po_number": "4500061", "vendor_name": "Acme Ltd", "supplier_number": "10023", "order_type": "ZB",
             "order_company": "00001", "line_number": 1, "erp_line": "1.000", "description": "Rebar", "quantity": 16,
             "unit_price": 52.75, "amount": 844.0, "open_quantity": 16, "uom": "EA", "gl_code": "6010",
             "cost_center": "HQ", "status": "open", "tax_flag": "Y", "tax_code": "V", "tax_area": "ZGST",
             "currency": "CAD", "retainage_flag": flag, "retainage": percent}])  # fmt: skip

    rebar = {**line(1, 844.0, "6010", ["GST"], desc="Rebar"), "quantity": 16, "unit_price": 52.75}
    js = readiness.company(po_matched=True, an8_overrides={vendor_key("Acme Ltd"): "10023"})

    def approved() -> dict:
        inv = readiness.invoice([rebar], [tl("GST", "", 0.05, 844.0, 42.20)], po_number="4500061")
        final = inv["final_output"]
        coding = InvoiceCoding.model_validate({k: x for k, x in final.items() if k != "gl_distribution"})
        final[VOUCHER_MATCH] = po.kept_match(po.voucher_match(po.match_invoice(coding, store, 1), "4500061"))
        return inv

    def held(inv: dict) -> dict[bool, list[str]]:
        return {files: [why for why in jde_problems(store, [inv], js, files).get(1, []) if why.startswith("PO 4500061")]
                for files in (True, False)}  # fmt: skip

    load()
    inv = approved()  # (approved with no retainage on its line)
    assert held(inv) == {True: [], False: []}
    load("Y", 10.0)  # (a newer pull: the line now holds back 10%)
    other = ("PO 4500061 line 1.000 holds back 10% retainage in the purchase orders loaded, none when the invoice was "
             "approved, so JD Edwards' Voucher Match would retain another amount: reopen the invoice to match it "
             "again, or key it by hand")  # fmt: skip
    assert held(inv) == {True: [other], False: [other]}
    load("Y")  # (its flag Y with no percent loaded: PO_RETAINAGE_UNKNOWN's)
    unknown = po.retainage_unknown(store.purchase_order(store.orders_numbered(po.po_key("4500061"))[0]["po_key"]))
    assert unknown and held(inv) == {True: [unknown], False: [unknown]}
    load("Y", 10.0)
    kept_ten = approved()  # (approved with its 10% kept: the same percent loaded goes as before)
    assert held(kept_ten) == {True: [], False: []}
    load("Y", 5.0)
    assert held(kept_ten)[True] == [other.replace("10%", "5%").replace("none when", "not 10% as when")]


# --- What holds a PO-matched voucher: the same for Ready to export, a new batch, the dry run and the API -------------


def acme_order(store, number: str, lines, status: str = "open") -> None:
    """Made-up order ``number`` of supplier 10023 (Acme Ltd), one row a (line, description, quantity, unit price,
    open quantity) of ``lines``, its lines taxed Y on area ZGST, as the purchase orders loaded give them."""
    store.import_purchase_orders([
        {"po_number": number, "vendor_name": "Acme Ltd", "supplier_number": "10023", "order_type": "ZB",
         "order_company": "00001", "line_number": n, "erp_line": f"{n}.000", "description": desc, "quantity": qty,
         "unit_price": price, "amount": round(qty * price, 2), "open_quantity": opened, "uom": "EA",
         "gl_code": "6010", "cost_center": "HQ", "status": status, "tax_flag": "Y", "tax_code": "V",
         "tax_area": "ZGST", "currency": "CAD"} for n, desc, qty, price, opened in lines])  # fmt: skip


def approved_on_po(store, tmp_path, number: str, items: list[dict], taxes: list[dict], invoice_number: str) -> int:
    """An invoice of Acme Ltd quoting PO ``number``, approved as the review screen approves it: its voucher match kept
    with it when nothing holds it (D-284)."""
    from ap_coder.coding import po
    from ap_coder.core.schema import VOUCHER_MATCH, InvoiceCoding
    from tests.erp import test_e1_readiness as readiness

    final = readiness.invoice(items, taxes, po_number=number, invoice_number=invoice_number)["final_output"]
    coding = InvoiceCoding.model_validate({k: x for k, x in final.items() if k != "gl_distribution"})
    kept = po.kept_match(po.voucher_match(po.match_invoice(coding, store, None), number))
    if kept is not None:
        final[VOUCHER_MATCH] = kept
    inv_id = store.add_invoice(tmp_path / f"{invoice_number}.pdf", final, {})
    store.approve_invoice(inv_id, final, "Jane")
    return inv_id


def acme_settings(store, **kw) -> jde_settings.JdeSettings:
    """PO-matched vouchers on, Acme Ltd supplier 10023, saved as Settings → JD Edwards E1 keeps them."""
    from tests.erp import test_e1_readiness as readiness

    js = readiness.company(po_matched=True, an8_overrides={vendor_key("Acme Ltd"): "10023"}, **kw)
    jde_settings.save(store, js)
    return jde_settings.load(store)


def test_the_exports_pages_dry_run_holds_a_kept_voucher_match_on_an_order_closed_since_approval(store, tmp_path):
    """B-3222: the Exports page's dry run, sent to the JD Edwards team with a first batch, said it would load a
    voucher whose voucher match kept at approval is on an order closed since (B-3181): Ready to export and a new batch
    held it, the dry run listed it as loading, with its match row counted. It now holds what they hold, with the same
    reason."""
    from ap_coder.coding import po
    from ap_coder.web.pages import exports as exports_page
    from tests.webclient import client_for

    acme_settings(store)
    acme_order(store, "4500083", [(1, "Anchor bolts", 60, 4.85, 60)])
    bolts = {**line(1, 291.0, "6010", ["GST"], desc="Anchor bolts"), "quantity": 60, "unit_price": 4.85}
    inv_id = approved_on_po(store, tmp_path, "4500083", [bolts], [tl("GST", "", 0.05, 291.0, 14.55)], "AB-3307")
    client = client_for(store)
    assert f"WILL LOAD  AP Coder #{inv_id}" in client.get("/exports/jde/dry-run.txt").text

    (key,) = [o["po_key"] for o in store.orders_numbered(po.po_key("4500083"))]
    store.set_po_status(key, po.CLOSED)
    (why,) = exports_page.jde_problems(store, store.get_invoices([inv_id]), jde_settings.load(store), True)[inv_id]
    assert why.startswith("PO 4500083 is closed in the purchase orders loaded")
    text = client.get("/exports/jde/dry-run.txt").text
    assert "Will load: 0 voucher(s)" in text and "Held back: 1." in text and "F0411Z1T" not in text
    assert f"HELD BACK  AP Coder #{inv_id}" in text and f"  - {why}" in text


def test_a_voucher_match_the_keying_sheet_holds_is_held_from_the_batch_files_and_the_api_too(store, tmp_path):
    """B-3223: the keying sheet's own Voucher Match hold (a line on no PO line, a tax its PO line's area does not
    hold...) was applied to the sheet's ready list only: Ready to export for the batch files listed such a voucher as
    ready, a new batch of the files took it and wrote its rows to F0411Z1 and F0411Z1T, and the API sent them. One
    function (``jde_keying.match_problems``) now decides it for Ready to export, a new batch of either format, the
    Exports page's dry run, the files of a batch made before (left out, said in its README and dry run) and the API
    (refused), with the same reason in each place."""
    import zipfile

    from ap_coder.erp import jde_post
    from ap_coder.web.pages import exports as exports_page
    from tests.webclient import client_for

    js = acme_settings(store)
    acme_order(store, "4500091", [(1, "Crushed gravel", 12, 38.50, 12)])
    acme_order(store, "4500092", [(1, "Sand", 8, 21.25, 8)])
    gravel = {**line(1, 462.0, "6010", ["GST"], desc="Crushed gravel"), "quantity": 12, "unit_price": 38.50}
    haul = line(2, 75.0, "6010", ["GST"], desc="Haulage")
    held_id = approved_on_po(store, tmp_path, "4500091", [gravel, haul], [tl("GST", "", 0.05, 537.0, 26.85)],
                             "GR-5521")  # fmt: skip
    sand = {**line(1, 170.0, "6010", ["GST"], desc="Sand"), "quantity": 8, "unit_price": 21.25}
    ready_id = approved_on_po(store, tmp_path, "4500092", [sand], [tl("GST", "", 0.05, 170.0, 8.50)], "SD-1180")
    why = ("line 2 “Haulage” matches no line of PO 4500091 (none is guessed): correct the line or the PO number, or "
           "match it in JD Edwards by hand")  # fmt: skip
    invoices = store.get_invoices([held_id, ready_id])
    for files in (True, False):  # Ready to export and a new batch, the batch files' and the keying sheet's
        assert exports_page.jde_problems(store, invoices, js, files) == {held_id: [why]}
    dry = client_for(store).get("/exports/jde/dry-run.txt").text
    assert f"HELD BACK  AP Coder #{held_id}" in dry and f"  - {why}" in dry and "F0411Z1T.csv 1" in dry

    batch = store.create_export_batch([held_id, ready_id], jde_settings.FORMAT)  # (made before the hold was applied)
    data, _name, _kind = exports_page.jde_file(store, batch)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        matched = list(csv.DictReader(io.StringIO(zf.read("F0411Z1T.csv").decode("utf-8-sig"))))
        headers = list(csv.DictReader(io.StringIO(zf.read("F0411Z1.csv").decode("utf-8-sig"))))
        assert why in zf.read("README.txt").decode() and why in zf.read("DRY_RUN.txt").decode()
    assert [r["DOCO"] for r in matched] == ["4500092"] and [r["VLVINV"] for r in headers] == ["SD-1180"]
    found, problems, _invoices = jde_post.payloads(store, batch)
    assert list(found) == [ready_id] and problems[held_id] == [why]
    _ready, not_ready = jde_keying.vouchers(invoices, js, store.vendor_ids(),
                                            po_matches=jde_keying.po_matches(store, invoices))  # fmt: skip
    assert [(h.invoice_id, h.why) for h in not_ready] == [(held_id, [why])]  # (the sheet: as before)


def fence_posts(store, opened: float, received: float | None = None) -> None:
    """Made-up order 4500101: 30 fence posts at 14.20, ``opened`` of them open and ``received`` received."""
    store.import_purchase_orders([
        {"po_number": "4500101", "vendor_name": "Acme Ltd", "supplier_number": "10023", "order_type": "ZB",
         "order_company": "00001", "line_number": 1, "erp_line": "1.000", "description": "Fence posts", "quantity": 30,
         "unit_price": 14.20, "amount": 426.0, "open_quantity": opened, "received_quantity": received, "uom": "EA",
         "gl_code": "6010", "cost_center": "HQ", "status": "open", "tax_flag": "Y", "tax_code": "V",
         "tax_area": "ZGST", "currency": "CAD"}])  # fmt: skip


def twenty_posts(store, tmp_path) -> int:
    posts = {**line(1, 284.0, "6010", ["GST"], desc="Fence posts"), "quantity": 20, "unit_price": 14.20}
    return approved_on_po(store, tmp_path, "4500101", [posts], [tl("GST", "", 0.05, 284.0, 14.20)], "FP-2207")


def test_matched_to_receipts_a_quantity_beyond_what_its_po_line_received_is_warned_of_on_the_keying_sheet(
    store, tmp_path
):
    """B-3226: with Settings → JD Edwards E1 matching to receipts (3-way), the keying sheet keyed 20 posts on a line
    that had received 18 with nothing said under the voucher (only PO_NOT_RECEIVED before approval): JD Edwards' 3-way
    Voucher Match matches the receipt records (J-70). It is now a warning on the sheet, as a quantity over what is
    open is (B-2647); received in full, nothing is said; matched to PO lines (2-way), what was received is not read."""
    jde_settings.show(store)
    js = acme_settings(store, po_match_to=jde_settings.MATCH_RECEIPTS)
    fence_posts(store, 30, 18)
    invoices = store.get_invoices([twenty_posts(store, tmp_path)])

    def warned(settings) -> list[str]:
        (v,), not_ready = jde_keying.vouchers(invoices, settings, store.vendor_ids(),
                                              po_matches=jde_keying.po_matches(store, invoices))  # fmt: skip
        assert not_ready == []
        return [w for w in v.warnings if w.startswith("Order 4500101")]

    assert warned(js) == ["Order 4500101 line 1.000: 20 matched, but only 18 received in the purchase orders loaded: "
                          "matched to receipts, JD Edwards' Voucher Match matches no more than was received. Key the "
                          "18 received, or wait for the rest to be received."]  # fmt: skip
    fence_posts(store, 30, 20)
    assert warned(js) == []
    fence_posts(store, 30, 18)
    assert warned(acme_settings(store)) == []


def test_a_kept_voucher_match_on_a_po_line_vouchered_in_part_since_approval_is_held_from_a_new_batch(store, tmp_path):
    """B-3226: a voucher match kept at approval (D-284), matched to PO lines (2-way), keyed 20 posts after a newer
    pull of the purchase orders had 12 left open on the line (another voucher on it since): JD Edwards' Voucher Match
    matches no more than is open (J-70), and the sheet still said 20 of the 30 open. Ready to export and a new batch of
    either format now hold it with why, as a line closed since approval is (B-3181); a batch made already keys its
    kept rows as before. Matched to receipts (3-way) a receipt lowers what is open too, so it is not held for it."""
    from ap_coder.web.pages.exports import jde_problems

    js = acme_settings(store)
    fence_posts(store, 30)
    inv_id = twenty_posts(store, tmp_path)
    invoices = store.get_invoices([inv_id])

    def held(settings) -> dict[bool, list[str]]:
        return {files: jde_problems(store, invoices, settings, files).get(inv_id, []) for files in (True, False)}

    assert held(js) == {True: [], False: []}
    fence_posts(store, 12)
    less = ("PO 4500101 line 1.000 has 12 open in the purchase orders loaded, less than the 20 matched when the "
            "invoice was approved (vouchered in part since), so JD Edwards' Voucher Match matches no more than is "
            "open: reopen the invoice to match it again, or key it by hand")  # fmt: skip
    assert held(js) == {True: [less], False: [less]}
    (v,), _ = jde_keying.vouchers(invoices, js, store.vendor_ids(), po_matches=jde_keying.po_matches(store, invoices))
    assert [(m.line, m.quantity) for m in v.matches] == [("1.000", 20.0)]  # (a batch made: as kept)
    fence_posts(store, 20)
    assert held(js) == {True: [], False: []}
    fence_posts(store, 12, 30)
    jde_settings.show(store)
    assert held(acme_settings(store, po_match_to=jde_settings.MATCH_RECEIPTS)) == {True: [], False: []}


# --- The supplier's own tax area in JD Edwards (F0401, J-74) ----------------------------------------------------------


def test_a_supplier_whose_own_tax_area_differs_from_the_one_keyed_is_said_on_its_block_and_not_held():
    """D-388, J-74: Standard Voucher Entry offers the supplier master's tax rate/area (unless the business unit has
    one) and always its explanation code; AP Coder keys the area of the invoice's province from the tax map. When the
    supplier's own area differs, its block says so, a note only; nothing is said when they agree or it has none."""
    js = settings()
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "V")
    own = {"40417": "ZBCGP", "5512": "", "600233": "zonh "}

    def keyed(invoices, areas):
        offered = None if areas is None else jde_tax_areas.Offered(lambda an8: (areas(an8), ""))
        ready, held = jde_keying.vouchers(invoices, js, lookup, on=ON_DAY, offered=offered)
        assert held == []
        return {v.invoice_id: [n for n in v.notes if n.startswith("JD Edwards will offer")] for v in ready}

    js.tax_map["ON"] = jde_settings.TaxArea("ZONH", "V")
    said = keyed([one_line(), split(), quebec()], lambda an8: own.get(an8, ""))
    assert said == {1: ["JD Edwards will offer tax area ZBCGP (this supplier's, unless the business unit has one); "
                        "the tax map gives ZGST for AB: key what is below."],
                    2: [], 3: []}  # fmt: skip
    assert keyed([one_line()], None) == {1: []}  # (no supplier master loaded: nothing said)
    ws = workbook([one_line()], js, offered=jde_tax_areas.Offered(lambda an8: (own.get(an8, ""), "")))["Keying sheet"]
    assert any("JD Edwards will offer tax area ZBCGP" in n for n in said_notes(blocks(ws)[0]))


def test_the_note_names_the_business_units_area_or_the_suppliers_and_the_suppliers_code_only_when_they_differ():
    """J-74: Voucher Entry offers the business unit's tax area when it has one, else the supplier's, and always the
    supplier's explanation code. The keying sheet's note names what it will offer, whose each is, when either differs
    from what is keyed (the header business unit, Settings', is the voucher's); nothing when both agree. No hold
    (D-395)."""
    js = settings(header_bu="4100")
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "V")
    suppliers = {"40417": ("ZBCGP", "C")}

    def note(units, own=suppliers, known=True):
        offered = jde_tax_areas.Offered(lambda an8: own.get(an8, ("", "")), lambda bu: units.get(bu, ""), known)
        (v,), held = jde_keying.vouchers([one_line()], js, lookup, on=ON_DAY, offered=offered)
        assert held == []
        return [n for n in v.notes if n.startswith("JD Edwards will offer")]

    assert note({}) == ["JD Edwards will offer tax area ZBCGP (this supplier's) and tax explanation code C (this "
                        "supplier's); the tax map gives ZGST and code V for AB: key what is below."]  # fmt: skip
    assert note({"4100": "ZGST"}) == ["JD Edwards will offer tax explanation code C (this supplier's); the tax map "
                                      "gives code V for AB: key what is below."]  # fmt: skip
    assert note({"4100": "ZNSH"}, {"40417": ("ZGST", "V")}) == [
        "JD Edwards will offer tax area ZNSH (business unit 4100's); the tax map gives ZGST for AB: key what is below."
    ]
    assert note({"4100": "zgst "}, {"40417": ("ZBCGP", "v")}) == []  # (the unit's area and the code agree)
    assert note({}, {}) == []  # (the supplier not in the supplier master)
    # No business unit's area loaded (the units' file without its Tax Rate/Area column): whether the keyed unit has
    # one is not known, so the supplier's is not said to be what JD Edwards will offer for sure (B-3315).
    assert note({}, known=False) == [
        "JD Edwards will offer tax area ZBCGP (this supplier's, unless the business unit has one) and tax explanation "
        "code C (this supplier's); the tax map gives ZGST and code V for AB: key what is below."]  # fmt: skip


def test_the_note_does_not_say_the_suppliers_area_is_offered_for_sure_when_no_units_area_was_loaded(tmp_path):
    """Business units loaded from a file without the Tax Rate/Area column (F0006 TXA1, J-74) say nothing of the units'
    areas: the keying sheet's note names the supplier's area "unless the business unit has one"; once a units file
    with the column gives the keyed unit none, the supplier's is the one offered (B-3315)."""
    from ap_coder.core.store import Store
    from ap_coder.ops import chart_cmd

    store = Store(tmp_path / "ap.db")
    js = settings(header_bu="4100")
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "V")

    def units(*rows):
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        out = io.BytesIO()
        book.save(out)
        chart_cmd.import_files(store, units_source=out.getvalue())

    def note():
        own = jde_tax_areas.offered_by(store)
        offered = jde_tax_areas.Offered(lambda an8: ("ZBCGP", "V"), own.unit, own.units_known)
        (v,), _held = jde_keying.vouchers([one_line()], js, lookup, on=ON_DAY, offered=offered)
        return [n for n in v.notes if n.startswith("JD Edwards will offer")]

    units(["Business Unit", "Description", "Co"], ["4100", "Made-up yard", "00001"])
    assert note() == ["JD Edwards will offer tax area ZBCGP (this supplier's, unless the business unit has one); the "
                      "tax map gives ZGST for AB: key what is below."]  # fmt: skip
    units(["Business Unit", "Description", "Co", "Tax Rate/Area"], ["4100", "Made-up yard", "00001", ""],
          ["4200", "Made-up shop", "00001", "ZNSH"])  # fmt: skip
    assert note() == ["JD Edwards will offer tax area ZBCGP (this supplier's); the tax map gives ZGST for AB: key what "
                      "is below."]  # fmt: skip


def said_notes(block):
    return said(block, "Note")


def test_the_exports_page_keying_sheet_reads_each_suppliers_own_tax_area_from_the_supplier_master(tmp_path):
    """D-388, J-74: the Exports page's keying sheet takes each supplier's own tax area from the supplier master as
    loaded (the vendor information kept, F0401 TXA2)."""
    from ap_coder.coding import vendor_info
    from ap_coder.core.store import Store
    from ap_coder.web.pages.exports import keying_file

    store = Store(tmp_path / "ap.db")
    js = settings()
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "V")
    jde_settings.save(store, js)
    where = vendor_info.positions(["Internal Supplier Number", "Company Name", "Tax Rate/Area"])
    listed, _left = vendor_info.rows_of([("40417", "Prairie Office Supply Ltd.", "ZBCGP")], where)
    store.import_vendor_info(vendor_info.master_rows(listed), listed)
    final = one_line()["final_output"]
    invoice_id = store.add_invoice(tmp_path / "pos.pdf", final, {})
    store.approve_invoice(invoice_id, final, "Pat Tester")
    batch = store.create_export_batch([invoice_id], jde_keying.FORMAT, actor="Pat Tester")
    rows = list(openpyxl.load_workbook(io.BytesIO(keying_file(store, batch)[0]))["Keying sheet"].iter_rows(
        values_only=True))  # fmt: skip
    assert any(str(r[1] or "").startswith("JD Edwards will offer tax area ZBCGP (this supplier's") for r in rows)


def test_the_business_units_area_and_the_suppliers_code_are_kept_shown_and_named_on_the_keying_sheet(tmp_path):
    """J-74: the business unit master's tax rate/area (F0006 TXA1) and the supplier master's tax explanation code
    (F0401 EXR2) are kept with the units and the suppliers, shown on What is loaded, and the Exports page's keying
    sheet names what JD Edwards will offer from them when it is not what is keyed (D-395)."""
    import pandas as pd

    from ap_coder.core.store import Store
    from ap_coder.ops import chart_cmd
    from ap_coder.ops.jde_loads import load_supplier_master
    from ap_coder.web.pages.exports import keying_file

    store = Store(tmp_path / "ap.db")
    js = settings(header_bu="4100")
    js.tax_map["AB"] = jde_settings.TaxArea("ZGST", "V")
    jde_settings.save(store, js)
    book = openpyxl.Workbook()
    for row in (["Business Unit", "Description", "Co", "Tax Rate/Area"], ["4100", "Calgary yard", "00001", "znsh"],
                ["4200", "Red Deer yard", "00001", ""]):  # fmt: skip
        book.active.append(row)
    units = io.BytesIO()
    book.save(units)
    chart_cmd.import_files(store, units_source=units.getvalue())
    assert store.unit_tax_areas() == {"4100": "ZNSH"}
    master = pd.DataFrame([["40417", "Prairie Office Supply Ltd.", "", "N30", "ZBCGP", "c"]],
                          columns=["Address Number", "Alpha Name", "Hold Payment Code", "Payment Terms - A/P",
                                   "Tax Rate/Area", "Tax Expl"])  # fmt: skip
    load_supplier_master(store, master)
    info = store.vendor_info("40417") or {}
    assert (info["tax_area"], info["tax_code"]) == ("ZBCGP", "C")
    (unit,) = store.loaded_page("units", q="4100")["rows"]
    (supplier,) = store.loaded_page("suppliers", q="40417")["rows"]
    assert unit["tax_area"] == "ZNSH" and (supplier["tax_area"], supplier["tax_code"]) == ("ZBCGP", "C")
    final = one_line()["final_output"]
    invoice_id = store.add_invoice(tmp_path / "pos.pdf", final, {})
    store.approve_invoice(invoice_id, final, "Pat Tester")
    batch = store.create_export_batch([invoice_id], jde_keying.FORMAT, actor="Pat Tester")
    ws = openpyxl.load_workbook(io.BytesIO(keying_file(store, batch)[0]))["Keying sheet"]
    note = ("JD Edwards will offer tax area ZNSH (business unit 4100's) and tax explanation code C (this supplier's); "
            "the tax map gives ZGST and code V for AB: key what is below.")  # fmt: skip
    assert note in said_notes(blocks(ws)[0]), said_notes(blocks(ws)[0])


def test_the_known_limits_say_quebec_goes_on_the_gst_alone_until_the_tax_areas_are_loaded(tmp_path):
    """B-3583: with JD Edwards' tax areas not loaded, AP Coder can't tell whether Quebec's own area holds the QST, so a
    Quebec voucher not matched to its order under V, the QST kept in the expense, goes ready with the GST as its whole
    tax amount, which JD Edwards may share out between the area's two taxes (J-39); with them loaded it is held. That
    is a limit, written down in docs/KNOWN_LIMITS.md with what to do: load the tax areas first.

    3 x 114.00 + 98.00 = 440.00: the GST 22.00 and the QST 43.89, gross 505.89."""
    from pathlib import Path

    from ap_coder.bench.jde_po_vouchers import area_settings

    items, bill = billed_alike({1: (3.0, 342.0)}, [("GST", "", 0.05, 22.00), ("QST", "QC", 0.09975, 43.89)], 440.0)
    kept, twin = _setup(QST=TaxTreatment("QST", "expense_to_line")), {**bill, "po_number": ""}
    js = area_settings()  # (Quebec's own area under V, the tax areas not loaded)
    (v,), held = case_vouchers(tmp_path / "a", "qc_gst_qst", js, kept, items=items, changes=twin)
    assert held == [] and (v.tax_code, v.tax_area, v.tax) == ("V", "QC-GSTQST", 22.0)
    ready, held = case_vouchers(tmp_path / "b", "qc_gst_qst", quebec_area_loaded(), kept, items=items, changes=twin)
    assert ready == [] and "this voucher's tax amount is the GST only" in held[0].why[0]

    limits = " ".join((Path(__file__).resolve().parents[2] / "docs" / "KNOWN_LIMITS.md").read_text("utf-8").split())
    assert (
        "can't tell whether a province's own tax area holds its provincial tax as well as the GST. So a voucher not "
        "matched to its order whose tax amount is the GST alone goes ready on the province's GST + provincial tax "
        "area, with the GST as its whole tax amount: in Quebec under code V or C (the QST kept in the expense, or the "
        "GST alone charged)" in limits
    )
    assert "With the tax areas loaded it is held. Load JD Edwards' tax areas before the first invoice" in limits


def test_the_known_limits_say_a_pst_province_on_code_v_goes_on_the_gst_alone_until_the_tax_areas_are_loaded(tmp_path):
    """B-3635: as in Quebec (B-3583), with JD Edwards' tax areas not loaded a British Columbia voucher not matched to
    its order, BC on its own GST + PST area under V and the PST kept in the expense, goes ready with the GST as its
    whole tax amount; with them loaded it is held. docs/KNOWN_LIMITS.md item 16 names these provinces, and item 17
    the sales tax limits a pilot tester should know before keying (a credit note's rates, the code for a
    self-assessed PST set to C, the gross amount only, the Self-assessment report read by today's setting).

    15 x 24.00 + 22 x 14.50 = 679.00: the GST 33.95 and BC's PST 47.53, gross 760.48."""
    from pathlib import Path

    from ap_coder.bench.jde_po_vouchers import area_settings
    from tests.erp.test_jde_tax_areas import f4008

    items, bill = billed_alike({1: (15.0, 360.0), 2: (22.0, 319.0)}, [("GST", "", 0.05, 33.95),
                                                                     ("PST", "BC", 0.07, 47.53)], 679.0)  # fmt: skip
    kept, twin = _setup(PST=TaxTreatment("PST", "expense_to_line")), {**bill, "po_number": ""}
    js = area_settings()
    js.tax_map["BC"] = jde_settings.TaxArea("BC-GSTPST", "V")
    (v,), held = case_vouchers(tmp_path / "a", "bc_gst_pst", js, kept, items=items, changes=twin)
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.gross) == ("V", "BC-GSTPST", 33.95, 760.48)
    js.tax_areas = f4008(("BC-GSTPST", "2013-01-01", "", [5, 7], 0))
    ready, held = case_vouchers(tmp_path / "b", "bc_gst_pst", js, kept, items=items, changes=twin)
    assert ready == [] and "this voucher's tax amount is the GST only" in held[0].why[0]

    limits = " ".join((Path(__file__).resolve().parents[2] / "docs" / "KNOWN_LIMITS.md").read_text("utf-8").split())
    assert "**A province's tax area before JD Edwards' tax areas are loaded (Quebec, British Columbia" in limits
    assert "and in British Columbia, Saskatchewan and Manitoba under code V (the PST kept in the expense)" in limits
    assert "17. **Sales tax on a JD Edwards voucher: what to know before keying.**" in limits
    for words in (
        "A credit note's tax is not checked against its tax area's rates",
        'What works: "Code for self-assessed PST" back to B and the province on code C',
        'What works: Amounts on "Taxable / non-taxable / tax amounts" with Quebec on code V',
        'The Self-assessment report goes by "Code for self-assessed PST" as it is set now',
    ):
        assert words in limits, words


def test_the_known_limits_say_neither_a_credit_note_nor_a_voucher_match_is_held_for_its_tax_areas_rate(tmp_path):
    """B-3637: docs/KNOWN_LIMITS.md said "An invoice whose tax is not at its tax area's rates is held", which is so
    only of an invoice not matched to its order: matched to it, the same Ontario invoice at 13% on the GST-only tax
    area of 5% goes ready with no warning, as its credit note does (JD Edwards works the tax out on a voucher match's
    rows, J-74; docs/JDE_E1.md: a credit and a PO-matched voucher are never checked for the area's rate). The guide
    says so, and what to check on a voucher match.

    3 x 89.00 + 2 x 112.50 = 492.00: the HST 63.96, gross 555.96; with a QST of 49.08 kept in the expense, 605.04.
    The credit note, 2 x 89.00 + 2 x 112.50 = 403.00 back: the HST 52.39, gross 455.39; with a QST of 40.20, 495.59."""
    from pathlib import Path

    from ap_coder.bench.jde_po_vouchers import area_settings
    from tests.erp.test_jde_tax_areas import f4008

    def bills(sign: int, qst: float | None = None):
        first, second, hst = (3.0, 267.0, 63.96) if sign > 0 else (-2.0, -178.0, -52.39)
        charged = [("HST", "ON", 0.13, hst)] + ([("QST", "QC", 0.09975, qst)] if qst else [])
        lines = {1: (first, second), 2: (sign * 2.0, sign * 225.0)}
        items, bill = billed_alike(lines, charged, second + sign * 225.0)
        return items, {**bill, "payment_terms": "Net 30" if sign > 0 else ""}

    def keyed(folder: str, js, bill, setup=None, matched=False):
        items, changes = bill
        changes = changes if matched else {**changes, "po_number": ""}
        return case_vouchers(tmp_path / folder, "on_hst", js, setup, items=items, changes=changes)

    js = area_settings()  # (Ontario on the GST-only tax area, which JD Edwards' tax areas as loaded give 5%)
    js.tax_map["ON"], js.gst_only_area = jde_settings.TaxArea("ZGST", "V"), "ZGST"
    js.tax_areas = f4008(("ZGST", "2008-01-01", "", [5], 0))
    (v,), held = keyed("a", js, bills(-1))
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.gross) == ("V", "ZGST", -52.39, -455.39)
    ready, held = keyed("b", js, bills(1))
    assert ready == [] and "the tax on the pay item is 13% (63.96 on 492.00)" in held[0].why[0]
    assert "but tax area ZGST is 5%" in held[0].why[0]
    (v,), held = keyed("c", js, bills(1), matched=True)
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.gross) == ("V", "ZGST", 63.96, 555.96)
    assert v.warnings == [] and any("(code V, tax area ZGST): HST 63.96, recovered" in note for note in v.notes)

    kept = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    js = area_settings()  # (Ontario on its own area under code B, the code for a self-assessed PST another)
    js.tax_map["ON"], js.self_assessed_code = jde_settings.TaxArea("ON-HST", "B"), "V"
    js.tax_areas = f4008(("ON-HST", "2010-07-01", "", [13], 0))
    (v,), held = keyed("d", js, bills(-1, -40.20), kept)
    assert held == [] and (v.tax_code, v.tax_area, v.tax, v.gross) == ("B", "ON-HST", -92.59, -495.59)
    ready, held = keyed("e", js, bills(1, 49.08), kept)
    assert ready == [] and "the tax on the pay item is 22.976% (113.04 on 492.00)" in held[0].why[0]
    js.self_assessed_code = "B"  # (that setting B and the tax areas loaded: the QST stays in the lines)
    (v,), held = keyed("f", js, bills(-1, -40.20), kept)
    assert held == [] and (v.tax, v.gross) == (-52.39, -495.59)

    limits = " ".join((Path(__file__).resolve().parents[2] / "docs" / "KNOWN_LIMITS.md").read_text("utf-8").split())
    assert "An invoice whose tax is not at its tax area's rates is held" not in limits
    for words in (
        "A credit note's tax is not checked against its tax area's rates: it goes ready with its tax as printed.",
        "An Ontario credit note with the HST, Ontario on the GST-only tax area, went ready at 13% on an area of 5%.",
        "The same two invoices, not credits and not matched to their orders, were held for their rate",
        "An invoice matched to its order is not held for its rate either (JD Edwards works the tax out on a voucher "
        "match's rows, J-74): the first of the two, matched to its order, went ready at 13% on the area of 5%, with "
        "no warning.",
        "On a voucher match, check the tax JD Edwards shows against the invoice before saving the voucher",
    ):
        assert words in limits, words


def test_the_known_limits_say_which_of_the_two_ontario_invoices_not_credits_is_held_for_its_rate(tmp_path):
    """B-3650: docs/KNOWN_LIMITS.md said the two Ontario invoices of its credit notes, not credits and not matched to
    their orders, "were held for their rate". The first (the HST, Ontario on the GST-only tax area) is, on every
    choice of "Code for self-assessed PST", the tax areas loaded or not; the second (a QST too, kept in the expense,
    Ontario on code B) is held too, except with that setting B and the tax areas loaded: there it goes ready at 13%,
    the QST in its lines (under B JD Edwards works out only the taxes the area holds, J-33). The guide says so.

    4 x 75.00 + 5 x 36.40 = 482.00: the HST 62.66, gross 544.66; with a QST of 48.08 kept in the expense, 592.74,
    the lines 329.93 and 200.15."""
    from pathlib import Path

    from ap_coder.bench.jde_po_vouchers import area_settings
    from tests.erp.test_jde_tax_areas import f4008

    kept = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    folders = iter(range(100))

    def keyed(qst: bool, setting: str, loaded: bool):
        """(each ready voucher's code, area, tax, gross and lines; why it is held), not matched to its order."""
        charged = [("HST", "ON", 0.13, 62.66)] + ([("QST", "QC", 0.09975, 48.08)] if qst else [])
        items, bill = billed_alike({1: (4.0, 300.0), 2: (5.0, 182.0)}, charged, 482.0)
        js = area_settings()
        js.self_assessed_code = setting
        if qst:
            js.tax_map["ON"] = jde_settings.TaxArea("ON-HST", "B")
            js.tax_areas = f4008(("ON-HST", "2010-07-01", "", [13], 0)) if loaded else {}
        else:
            js.tax_map["ON"], js.gst_only_area = jde_settings.TaxArea("ZGST", "V"), "ZGST"
            js.tax_areas = f4008(("ZGST", "2008-01-01", "", [5], 0)) if loaded else {}
        folder = tmp_path / str(next(folders))
        ready, held = case_vouchers(folder, "on_hst", js, kept if qst else None, items=items,
                                    changes={**bill, "po_number": ""})  # fmt: skip
        return [(v.tax_code, v.tax_area, v.tax, v.gross, [line.amount for line in v.lines]) for v in ready], " ".join(
            w for h in held for w in h.why
        )

    for setting in ("B", "V", "C", ""):
        for loaded in (True, False):
            ready, why = keyed(False, setting, loaded)
            assert ready == [] and "the tax on the pay item is 13% (62.66 on 482.00)" in why, (setting, loaded)
            ready, why = keyed(True, setting, loaded)
            if setting == "B" and loaded:
                assert ready == [("B", "ON-HST", 62.66, 592.74, [329.93, 200.15])] and why == ""
            else:
                assert ready == [] and "the tax on the pay item is 22.975% (110.74 on 482.00)" in why, (setting, loaded)

    limits = " ".join((Path(__file__).resolve().parents[2] / "docs" / "KNOWN_LIMITS.md").read_text("utf-8").split())
    assert "Otherwise the same two invoices" not in limits
    assert (
        "The same two invoices, not credits and not matched to their orders, were held for their rate on every choice "
        "of that setting, the tax areas loaded or not, but for the second with that setting B and the tax areas "
        "loaded: it went ready at 13%, the QST in its lines."
    ) in limits


def test_the_known_limits_say_which_code_keys_a_pst_charged_while_the_code_for_a_self_assessed_pst_is_c_or_v(tmp_path):
    """B-3638: docs/KNOWN_LIMITS.md said that with Settings' code for a self-assessed PST C, neither C nor V makes a
    British Columbia invoice not matched to its order ready "once JD Edwards' tax areas are loaded": with a GST-only
    tax area chosen too, V does (the GST alone goes there, the PST in the expense: a voucher that is right). It left
    out that the province already on code C is held the same way, and that the setting V with the PST recovered is the
    same the other way round: neither C nor V, only the setting back to B with the province on V. The guide says each.

    12 x 24.00 + 18 x 14.50 = 549.00: the GST 27.45 and BC's PST 38.43, the two 65.88, gross 614.88."""
    from pathlib import Path

    from ap_coder.bench.jde_po_vouchers import area_settings
    from tests.erp.test_jde_tax_areas import f4008

    items, bill = billed_alike({1: (12.0, 288.0), 2: (18.0, 261.0)}, [("GST", "", 0.05, 27.45),
                                                                     ("PST", "BC", 0.07, 38.43)], 549.0)  # fmt: skip
    kept = _setup(PST=TaxTreatment("PST", "expense_to_line"))
    recovered = _setup(PST=TaxTreatment("PST", "recoverable", "2320"))
    folders = iter(range(100))

    def keyed(code: str, setting: str, setup, matched: bool, loaded: bool = False, gst_only: str = ""):
        """(each ready voucher's code, area, tax and gross; why it is held) with BC on ``code`` and that setting."""
        js = area_settings()
        js.tax_map["BC"], js.self_assessed_code = jde_settings.TaxArea("BC-GSTPST", code), setting
        js.gst_only_area = gst_only
        if loaded:
            js.tax_areas = f4008(("BC-GSTPST", "2013-01-01", "", [5, 7], 0), ("ZGST", "2008-01-01", "", [5], 0))
        changes = bill if matched else {**bill, "po_number": ""}
        folder = tmp_path / str(next(folders))
        ready, held = case_vouchers(folder, "bc_gst_pst", js, setup, items=items, changes=changes)
        return [(v.tax_code, v.tax_area, v.tax, v.gross) for v in ready], " ".join(w for h in held for w in h.why)

    twice, named = "so it would be paid twice", "give BC a code that keeps the PST charged in the expense (C or V)"
    for matched in (True, False):  # (the setting C, the PST kept in the expense, BC on code B: the two codes named)
        ready, why = keyed("B", "C", kept, matched)
        assert ready == [] and twice in why and named in why
    ready, why = keyed("C", "C", kept, True)  # (matched to its order: neither code)
    assert ready == [] and "with code C tax area BC-GSTPST has JD Edwards accrue the PST itself" in why and named in why
    ready, why = keyed("V", "C", kept, True)
    assert ready == [] and "with code V has JD Edwards recover it on a voucher match" in why
    assert keyed("C", "C", kept, False)[0] == []  # (not matched to its order: C is held too)
    assert keyed("C", "C", kept, False, loaded=True, gst_only="ZGST")[0] == []
    ready, why = keyed("V", "C", kept, False, loaded=True)  # (V: held with the tax areas loaded and no GST-only area)
    assert ready == [] and "this voucher's tax amount is the GST only" in why
    assert keyed("V", "C", kept, False, loaded=True, gst_only="ZGST")[0] == [("V", "ZGST", 27.45, 614.88)]
    assert keyed("V", "C", kept, False)[0] == [("V", "BC-GSTPST", 27.45, 614.88)]  # (not loaded: item 16's voucher)
    for matched in (True, False):
        assert keyed("B", "B", kept, matched)[0] == []  # (the setting back to B alone)
        assert keyed("C", "B", kept, matched)[0] == [("C", "BC-GSTPST", 65.88, 614.88)]  # (and BC on C: what works)
        for code in "BCV":  # (the setting V, the PST recovered: the same the other way round)
            assert keyed(code, "V", recovered, matched)[0] == [], code
        assert keyed("V", "B", recovered, matched)[0] == [("V", "BC-GSTPST", 65.88, 614.88)]

    limits = " ".join((Path(__file__).resolve().parents[2] / "docs" / "KNOWN_LIMITS.md").read_text("utf-8").split())
    assert "neither does for the invoice not matched to its order once JD Edwards' tax areas are loaded" not in limits
    for words in (
        "(under C it is held as paid twice, as it is with the province already on code C; under V because a voucher "
        "match would recover the PST)",
        "Not matched to its order, code C is held too, and code V makes it ready only on a GST-only tax area, once JD "
        "Edwards' tax areas are loaded and one is chosen: the GST alone is its tax amount, the PST in the expense "
        "(loaded with none chosen it is held; not loaded, it is item 16's voucher).",
        "Putting the setting back to B alone does not make it ready either.",
        'What works: "Code for self-assessed PST" back to B and the province on code C, or keying the voucher by hand.',
        "That setting V with the PST recovered (GL accounts & tax) is the same the other way round: neither C nor V "
        "makes the voucher ready, the setting back to B with the province on code V does",
    ):
        assert words in limits, words


def test_the_known_limits_say_what_holds_a_voucher_with_the_gross_amount_only_the_tax_areas_loaded_or_not(tmp_path):
    """B-3653: docs/KNOWN_LIMITS.md item 17 said that with Amounts on "Gross amount only", "Code for self-assessed
    PST" not B and Quebec on code B on a GST-only tax area, a Quebec invoice with the QST kept in the expense is held
    with "with code B this voucher's tax amount has the QST charged too". Since B-3652 that is so only with JD
    Edwards' tax areas not loaded: with them loaded it is held for its gross, of which JD Edwards would work out 5%,
    and the other sentence is not said beside it. Either way Quebec on code V, or that setting B, leads to the hold
    the guide names, tax amounts alone to one for the area's rate, and tax amounts with Quebec on code V is what
    works. The guide says each. Its first bullet's Ontario invoice at 13% on the GST-only area is, as it says, held
    with the tax areas loaded (a credit note and matched to its order too) and ready with them not loaded.

    7 x 114.00 + 98.00 = 896.00: the GST 44.80 and the QST 89.38, gross 1,030.18, of which 5% is 49.06.
    4 x 89.00 + 2 x 112.50 = 581.00: the HST 75.53, gross 656.53, of which 5% is 31.26."""
    from pathlib import Path

    from ap_coder.bench.jde_po_vouchers import area_settings
    from tests.erp.test_jde_tax_areas import f4008

    gross, amounts = jde_settings.AMOUNT_GROSS, jde_settings.AMOUNT_TAX
    kept = _setup(QST=TaxTreatment("QST", "expense_to_line"))
    folders = iter(range(100))

    def quebec(mode: str, code: str, setting: str, loaded: bool):
        """(each ready voucher's code, area and tax; why it is held): Quebec on ``code`` on the GST-only area."""
        items, bill = billed_alike({1: (7.0, 798.0)}, [("GST", "", 0.05, 44.80), ("QST", "QC", 0.09975, 89.38)], 896.0)
        js = quebec_area_loaded("ZGST", (5,))
        js.amount_mode, js.self_assessed_code, js.gst_only_area = mode, setting, "ZGST"
        js.tax_map["QC"] = jde_settings.TaxArea("ZGST", code)
        if not loaded:
            js.tax_areas = {}
        changes = {**bill, "po_number": ""}
        ready, held = case_vouchers(tmp_path / str(next(folders)), "qc_gst_qst", js, kept, items=items, changes=changes)
        return [(v.tax_code, v.tax_area, v.tax) for v in ready], " ".join(w for h in held for w in h.why)

    under_b = "tax area ZGST holds the GST only, but with code B this voucher's tax amount has the QST charged too"
    whole = (
        "the QST is left in the expense (GL accounts & tax): with the gross amount only JD Edwards works the tax out "
        "of the whole amount, that tax included. Code the tax to G/L accounts or send tax amounts"
    )
    works_out = "with the gross amount only, JD Edwards works out 5% tax for ZGST ({}), but the invoice charges {}."
    for setting in ("V", "C", ""):
        ready, why = quebec(gross, "B", setting, False)
        assert ready == [] and why.startswith(under_b), setting
        ready, why = quebec(gross, "B", setting, True)
        assert ready == [] and why.startswith(works_out.format("49.06", "134.18")) and under_b not in why, setting
    for loaded in (True, False):
        for code, setting in (("V", "V"), ("B", "B")):  # (Quebec on code V, or that setting B)
            ready, why = quebec(gross, code, setting, loaded)
            assert ready == [] and why.startswith(whole), (code, setting, loaded)
        ready, why = quebec(amounts, "B", "V", loaded)  # (tax amounts alone)
        assert ready == [] and why.startswith("the tax on the pay item is 14.975% (134.18 on 896.00)"), loaded
        assert quebec(amounts, "V", "V", loaded) == ([("V", "ZGST", 44.8)], ""), loaded  # (what works)

    def ontario(sign: int, matched: bool, loaded: bool):
        """The first bullet's Ontario invoice (``sign`` -1: its credit note), Ontario on the GST-only area."""
        lines = {1: (sign * 4.0, sign * 356.0), 2: (sign * 2.0, sign * 225.0)}
        items, bill = billed_alike(lines, [("HST", "ON", 0.13, sign * 75.53)], sign * 581.0)
        js = area_settings()
        js.amount_mode, js.gst_only_area = gross, "ZGST"
        js.tax_map["ON"] = jde_settings.TaxArea("ZGST", "V")
        js.tax_areas = f4008(("ZGST", "2008-01-01", "", [5], 0)) if loaded else {}
        changes = {**bill, "payment_terms": "Net 30" if sign > 0 else ""}
        changes = changes if matched else {**changes, "po_number": ""}
        ready, held = case_vouchers(tmp_path / str(next(folders)), "on_hst", js, items=items, changes=changes)
        return [(v.tax_code, v.tax_area, v.tax, v.gross) for v in ready], " ".join(w for h in held for w in h.why)

    for sign, matched in ((1, False), (-1, False), (1, True)):
        figures = ("31.26", "75.53") if sign > 0 else ("-31.26", "-75.53")
        ready, why = ontario(sign, matched, True)
        assert ready == [] and why.startswith(works_out.format(*figures)), (sign, matched)
        assert ontario(sign, matched, False) == ([("V", "ZGST", sign * 75.53, sign * 656.53)], ""), (sign, matched)

    limits = " ".join((Path(__file__).resolve().parents[2] / "docs" / "KNOWN_LIMITS.md").read_text("utf-8").split())
    assert "kept in the expense is held with \"with code B this voucher's tax amount" not in limits
    for words in (
        "Quebec on code B with a GST-only tax area: a Quebec invoice with the QST kept in the expense is held. With "
        "JD Edwards' tax areas not loaded, it is held with \"with code B this voucher's tax amount has the QST "
        'charged too", though with the gross amount only no tax amount is sent. With them loaded, it is held with '
        '"with the gross amount only, JD Edwards works out 5% tax for" its tax area, "but the invoice charges" the '
        "GST and the QST together (B-3652).",
        'Either way, Quebec on code V or that setting B leads to another hold: "with the gross amount only JD Edwards '
        'works the tax out of the whole amount, that tax included. Code the tax to G/L accounts or send tax amounts", '
        'and sending tax amounts alone to one for the tax area\'s rate ("the tax on the pay item is 14.975%").',
        'What works: Amounts on "Taxable / non-taxable / tax amounts" with Quebec on code V, or keying the voucher by '
        "hand",
        "With the gross amount only and JD Edwards' tax areas loaded, the first of the two is held, as a credit note "
        "and matched to its order too: JD Edwards would work 5% out of its gross (B-3652). With the tax areas not "
        "loaded it goes ready, the check taking the province's rate by law: load them, or send tax amounts.",
    ):
        assert words in limits, words
