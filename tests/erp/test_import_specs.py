"""What each import takes (ap_coder/erp/import_specs.py, D-234): each spec's required columns are exactly what its
reader refuses a file without, its columns are found by its reader in any order, a file is told apart from the other
reports, and each template is a file its reader takes."""

from __future__ import annotations

import csv
import io
import random
from pathlib import Path

import openpyxl
import pytest

from ap_coder.ai import history
from ap_coder.bench import jde_exports as made
from ap_coder.coding import banks, companies, po, receipts, terms, vendor_info
from ap_coder.coding.vendors import master_columns, master_rows
from ap_coder.core import chart, chart_file
from ap_coder.core.headers import match_columns
from ap_coder.erp import import_specs as specs
from ap_coder.erp import jde_aai, jde_accounts, jde_settings, jde_worksheet, journal, registers, statements
from ap_coder.erp.import_specs import SPECS


@pytest.fixture(scope="module")
def exports(tmp_path_factory):
    folder = tmp_path_factory.mktemp("jde")
    made.write_all(folder, size="small")
    return folder


def _xlsx(rows: list[list[str]], sheet: str = "Sheet1") -> bytes:
    book = openpyxl.Workbook()
    book.active.title = sheet
    for row in rows:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# A value each field reads as a good row's (any other field: "x").
VALUES = {
    "business_unit": "1000", "object": "6010", "subsidiary": "01", "posting_edit": "", "lod": "7", "code": "1000",
    "vendor_name": "ACME LTD", "erp_id": "410001", "tax_id": "123456789RT0001", "account": "0021061010.7510.5107",
    "debit": "10.00", "credit": "", "document": "1001", "pay_item": "001", "an8": "410001", "gross": "10.00",
    "invoice_number": "INV-1", "total": "10.00", "po_number": "PO1", "quantity": "1", "number": "INV-1",
    "amount": "10.00", "gl_code": "6010", "currency": "CAD", "id": "company", "answer": "00210",
    "supplier": "410001", "net_days": "30", "area": "ON-HST", "rate1": "13", "begins": "2025-04-01",
    "end1": "2025-04-30",
}  # fmt: skip


def _row(spec, fields) -> list[str]:
    return [VALUES.get(f, "x") for f in fields]


def _records(spec, fields) -> list[dict[str, str]]:
    return [dict(zip([spec.column(f).header for f in fields], _row(spec, fields), strict=True))]


def _journal_file(spec, fields) -> bytes:
    """A journal with the header of ``fields`` (each at its report position) and a voucher line under it."""
    width = max(journal.POSITIONS.values()) + 1
    head, line = [""] * width, [""] * width
    for f in fields:
        head[journal.POSITIONS[f]] = spec.column(f).header
        line[journal.POSITIONS[f]] = VALUES.get(f, "x")
    line[journal.POSITIONS["doc_type"]] = "PV"
    text = io.StringIO()
    csv.writer(text).writerows([["Transaction Journal"], head, line])
    return text.getvalue().encode("utf-8")


def _gl_lines_take(spec, fields) -> bool:
    """The account ledger as a table (D-266): read as one, with a voucher line."""
    data = journal.sheet_csv([[spec.column(f).header for f in fields], _row(spec, fields)])
    if not journal.is_gl_lines(data):
        return False
    read = journal.read_journal(data, payable_objects=journal.PayableObjects(()), tax_objects=())
    return bool(read.vouchers)


def _table_takes(aliases, reader):
    def takes(spec, fields) -> bool:
        headers = [spec.column(f).header for f in fields]
        return bool(reader(_records(spec, fields), match_columns(headers, aliases))[0])

    return takes


def _chart_takes(spec, fields) -> bool:
    try:
        reader = chart_file.read_chart if spec.key == "chart" else chart_file.read_business_units
        reader(_xlsx([[spec.column(f).header for f in fields], _row(spec, fields)]))
    except chart.ChartError:
        return False
    return True


def _worksheet_takes(spec, fields) -> bool:
    data = _xlsx([[spec.column(f).header for f in fields], _row(spec, fields)], sheet="Questions")
    return bool(jde_worksheet.read(data, jde_settings.JdeSettings()).changes)


def _po_takes(spec, fields) -> bool:
    from ap_coder.web.pages.purchase_orders import missing_columns

    return not missing_columns(po.map_columns([spec.column(f).header for f in fields]))


def _statement_takes(spec, fields) -> bool:
    from ap_coder.web.pages.statements import mapping_ready

    return mapping_ready(statements.map_columns([spec.column(f).header for f in fields]))


def _accounts_take(spec, fields) -> bool:
    """The page refuses an import without a code column (``files.pick_refusal``); its choices start as its spec's."""
    from ap_coder.web.files import pick_refusal
    from ap_coder.web.pages import accounts

    table = accounts.SPECS[spec.key]
    return not pick_refusal(table, table.find([spec.column(f).header for f in fields]))


def _bank_takes(spec, fields) -> bool:
    found = banks.columns_for([spec.column(f).header for f in fields])
    rows = [{f: record[header] for f, header in found.items()} for record in _records(spec, fields)]
    return bool(banks.clean_rows(rows)[0])


# Each spec's reader, as its page or the command line calls it: whether it takes a file of these fields' columns.
READERS = {
    "chart": _chart_takes,
    "units": _chart_takes,
    # (the page's own rule since B-2275: the number is the supplier's identity; master_rows needs the name)
    "supplier_master": lambda s, f: bool(master_rows(_records(s, f), master_columns([s.column(x).header for x in f])))
    and "erp_id" in master_columns([s.column(x).header for x in f]),
    "vendor_info": lambda s, f: vendor_info.read(_xlsx([[s.column(x).header for x in f], _row(s, f)]), "v.xlsx")
    is not None,
    "journal": lambda s, f: journal.looks_like_journal(_journal_file(s, f)),
    "gl_lines": _gl_lines_take,
    "payment_terms": _table_takes(terms.JDE_TERMS_ALIASES, terms.jde_table),
    "tax_areas": _table_takes(jde_settings.TAX_AREA_ALIASES, jde_settings.tax_area_table),
    "companies": _table_takes(companies.COMPANY_ALIASES, companies.company_table),
    "vouchers": lambda s, f: bool(registers.voucher_columns([s.column(x).header for x in f])),
    "gl_accounts": _accounts_take,
    "cost_centers": _accounts_take,
    "bank_accounts": _bank_takes,
    "vendor_master": lambda s, f: bool(master_rows(_records(s, f), master_columns([s.column(x).header for x in f]))),
    "purchase_orders": _po_takes,
    "receivers": lambda s, f: not receipts.missing(receipts.map_columns([s.column(x).header for x in f])),
    "aai": _table_takes(jde_aai.AAI_ALIASES, jde_aai.aai_table),
    "fiscal": _table_takes(companies.FISCAL_ALIASES, companies.fiscal_table),
    "statements": _statement_takes,
    "erp_register": lambda s, f: bool(registers.rows_from_records(
        _records(s, f), registers.map_columns([s.column(x).header for x in f]))[0]),
    "past_coding": lambda s, f: bool(history.rows_from_records(
        _records(s, f), history.map_columns([s.column(x).header for x in f]))[0]),
    "gl_map": lambda s, f: bool(jde_accounts.gl_map_from_records(_records(s, f))),
    "jde_worksheet": _worksheet_takes,
}  # fmt: skip


def test_every_import_has_a_spec_and_a_reader_to_prove_it_by():
    assert set(READERS) == set(SPECS)
    for spec in SPECS.values():
        assert spec.title and spec.purpose and spec.source and spec.report and spec.file_types and spec.required


@pytest.mark.parametrize("key", list(SPECS))
def test_the_required_columns_are_exactly_what_the_reader_refuses_a_file_without(key):
    spec, takes = SPECS[key], READERS[key]
    needed = [c.field for c in spec.required] + list(spec.one_of[:1])
    assert takes(spec, needed), "a file with only the required columns is taken"
    assert specs.check(spec, [spec.column(f).header for f in needed]).ok
    for left_out in needed:
        if left_out in spec.one_of:
            continue
        fewer = [f for f in needed if f != left_out]
        assert not takes(spec, fewer), f"a file without {left_out} is refused"
        missing = specs.check(spec, [spec.column(f).header for f in fewer]).missing
        assert spec.column(left_out) in missing and (key == "journal" or len(missing) == 1)  # (journal: its header)
    if spec.one_of:  # none of them: refused
        fewer = [c.field for c in spec.required]
        assert not takes(spec, fewer) and specs.check(spec, [spec.column(f).header for f in fewer]).none_of


@pytest.mark.parametrize("key", list(SPECS))
def test_every_column_is_found_by_its_header_and_each_other_name_the_reader_reads(key):
    """(The journal's columns are told by where they are on its header: its template's test.)"""
    spec = SPECS[key]
    if key == "journal":
        return
    found = specs.check(spec, [c.header for c in spec.columns]).found
    assert set(found) == {c.field for c in spec.columns}
    for c in spec.columns:
        others = [o.header for o in spec.required if o is not c]
        for name in c.others if spec.key not in ("gl_accounts", "cost_centers") else ():
            assert c.field in spec.find([name]) or c.field in spec.find([name, *others]), (c.field, name)


def test_the_specs_are_the_readers_own_tables():
    assert {c.field for c in SPECS["chart"].required} == {*chart.CHART_NEEDS, *chart.CHART_WANTS}
    assert [c.field for c in SPECS["chart"].columns if not c.required] == ["description", "lod", "company", "model"]
    assert {c.field for c in SPECS["vouchers"].required} == set(registers.VOUCHER_REQUIRED)
    assert {c.field for c in SPECS["vendor_info"].required} == set(vendor_info.NEEDS)
    assert {c.field for c in SPECS["purchase_orders"].required} == set(po.REQUIRED_COLUMNS)
    assert {c.field for c in SPECS["past_coding"].required} == set(history.REQUIRED)
    assert {c.field for c in SPECS["erp_register"].required} == set(registers.REQUIRED)
    for key, aliases in (("chart", chart.CHART_ALIASES), ("units", chart.BU_ALIASES), ("vouchers",
                         registers.VOUCHER_ALIASES), ("bank_accounts", banks.ALIASES), ("gl_map",
                         jde_accounts.GL_MAP_ALIASES)):  # fmt: skip
        assert {c.field: c.names for c in SPECS[key].columns} == {f: tuple(n) for f, n in aliases.items()}, key


@pytest.mark.parametrize("headers, found", [
    (["GL Code", "Account Name", "Group"], {"code": "GL Code", "description": "Account Name", "category": "Group"}),
    (["Object Account", "Account Description", "Account Type", "Meals"],
     {"code": "Object Account", "description": "Account Description", "category": "Account Type", "meals": "Meals"}),
])  # fmt: skip
def test_the_accounts_guess_is_the_same_whatever_the_order_of_the_columns(headers, found):
    """("Account Name" came first: it was taken for the code, the description left to guess.)"""
    for order in (headers, headers[::-1], [*headers[1:], headers[0]]):
        assert SPECS["gl_accounts"].find(order) == found, order
        assert SPECS["cost_centers"].find(order) == {f: h for f, h in found.items() if f != "meals"}, order


def _sheet(path) -> list[list[str]]:
    return [["" if v is None else str(v) for v in row] for row in chart_file.read_rows(path.read_bytes())]


@pytest.mark.parametrize("name, key", [(made.CHART_FILE, "chart"), (made.UNITS_FILE, "units"),
                                       (made.SUPPLIERS_FILE, "supplier_master"), (made.VENDOR_INFO_FILE, "vendor_info"),
                                       (made.HEADERS_FILE, "vouchers")])  # fmt: skip
def test_each_export_of_jd_edwards_is_told_by_its_columns(name, key, exports):
    rows = _sheet(exports / name)
    assert specs.identify(rows[0]).key == key and specs.check(SPECS[key], rows[0]).ok
    titled = [["Account Master"], [], *rows[:8]]  # a grid's title rows above its names (B-2273)
    assert specs.header_row(titled, [SPECS[k] for k in specs.JDE_REPORTS]) == 2


def test_a_chart_with_its_columns_in_another_order_is_read_the_same(exports, tmp_path):
    """The bench's chart export with its 110 columns shuffled: the same columns found, the same accounts read."""
    rows = _sheet(exports / made.CHART_FILE)
    order = list(range(len(rows[0])))
    random.Random(7).shuffle(order)
    shuffled = [[row[i] if i < len(row) else "" for i in order] for row in rows]
    first, again = specs.check(SPECS["chart"], rows[0]), specs.check(SPECS["chart"], shuffled[0])
    assert again.ok and again.found == first.found and set(again.unused) == set(first.unused)
    upper = [h.upper() for h in shuffled[0]]  # (and in capitals)
    assert specs.check(SPECS["chart"], upper).found == {f: h.upper() for f, h in first.found.items()}
    assert chart_file.read_chart(_xlsx(shuffled)).rows == chart_file.read_chart(exports / made.CHART_FILE).rows


def test_a_missing_column_is_named_with_its_report_and_another_report_with_its_card():
    chart_spec = SPECS["chart"]
    without = [c.header for c in chart_spec.columns if c.field != "posting_edit"]
    said = specs.check(chart_spec, without).problem()
    assert said.startswith("Not loaded: this file has no “P E” (posting edit code) column, which JD Edwards' account")
    assert "export it to Excel again" in said
    vouchers = [c.header for c in SPECS["vouchers"].columns]
    other = specs.identify(vouchers)
    assert other.key == "vouchers"
    said = specs.check(chart_spec, vouchers).problem(other, "5. Vouchers")
    assert "columns, which JD Edwards' account master" in said and said.endswith(
        "It looks like JD Edwards' voucher list (the supplier ledger inquiry's grid): load it under 5. Vouchers."
    )
    assert specs.identify(without) is None  # a chart missing a column, not the business units (which it has)
    units = specs.check(SPECS["units"], [c.header for c in chart_spec.columns])
    assert units.ok and units.problem(SPECS["chart"], "1. Chart").startswith("Not loaded: this file is JD Edwards' "
                                                                             "account master")  # fmt: skip


def test_the_journal_is_told_by_its_header_and_its_first_lines_are_shown(exports):
    rows, at = specs.journal_head((exports / made.JOURNAL_FILE).read_bytes())
    result = specs.check(SPECS["journal"], rows[at])
    assert result.ok and set(result.found) == set(journal.POSITIONS)
    shown = specs.journal_lines(rows, at)
    assert shown["headers"][:4] == ["Document type", "Company", "G/L date", "Account number"]
    assert len(shown["rows"]) == specs.PREVIEW_ROWS and all("." in row[3] for row in shown["rows"])


@pytest.mark.parametrize("key", [k for k, s in SPECS.items() if not s.no_template])
def test_each_template_is_a_file_its_reader_takes(key):
    spec = SPECS[key]
    data, name, kind = specs.template(spec)
    if key == "journal":
        assert name.endswith(".csv") and kind == "text/csv" and journal.looks_like_journal(data)
        rows, at = specs.journal_head(data)
        assert journal._positions(rows)[0] == journal.POSITIONS and specs.check(spec, rows[at]).ok
        return
    assert name.endswith("_template.xlsx")
    (header,) = _sheet_of(data)
    assert header == [c.header for c in spec.columns] and specs.check(spec, header).ok
    if key in ("chart", "units"):
        _chart_takes(spec, [c.field for c in spec.columns])
    if key == "vendor_info":
        assert vendor_info.read(data, name) is not None


def test_the_worksheet_has_no_blank_template_and_says_why():
    with pytest.raises(ValueError, match="download it on this page"):
        specs.template(SPECS["jde_worksheet"])


def _sheet_of(data: bytes) -> list[list[str]]:
    return [["" if v is None else str(v) for v in row] for row in chart_file.read_rows(data)]


def test_a_needed_column_whose_header_is_there_twice_is_refused_naming_it(exports):
    """B-2408: the first of two columns named as a needed one was read, whichever it was (a junk "Business Unit"
    before the chart's own: every account on business unit "ZZZ")."""
    headers = _sheet(exports / made.CHART_FILE)[0]
    doubled = specs.check(SPECS["chart"], ["Business Unit", *headers])
    assert not doubled.ok and [c.field for c in doubled.twice] == ["business_unit"]
    assert "more than one column named “Business Unit”" in doubled.problem()
    master = _sheet(exports / made.SUPPLIERS_FILE)[0]
    mangled = specs.check(SPECS["supplier_master"], [*master, "Alpha Name.1"])  # (as pandas names the second)
    assert [c.field for c in mangled.twice] == ["vendor_name"] and "“Alpha Name”" in mangled.problem()
    info = specs.check(SPECS["vendor_info"], _sheet(exports / made.VENDOR_INFO_FILE)[0])
    assert info.ok and not info.twice  # (the list's own two "Business Unit" columns, both read)


def test_jd_edwards_reports_are_told_by_their_own_headers_and_other_lists_are_not(exports):
    """B-2404: what a page of any ERP's lists refuses as JD Edwards' (``recognise``), with a column missing too;
    never a list of another system with a name, a number, a code or a business unit."""
    for name, key in ((made.CHART_FILE, "chart"), (made.UNITS_FILE, "units"), (made.SUPPLIERS_FILE, "supplier_master"),
                      (made.VENDOR_INFO_FILE, "vendor_info"), (made.HEADERS_FILE, "vouchers"),
                      ("voucher_split_gl_distribution.xlsx", "gl_distribution"),
                      ("voucher_split_pay_items.xlsx", "pay_items"),
                      ("voucher_split_payment_history.xlsx", "payment_history")):  # fmt: skip
        headers = _sheet(exports / name)[0]
        assert specs.recognise(headers) == key, name
        needed = SPECS[key].required[0].header if key in SPECS else headers[0]
        assert specs.recognise([h for h in headers if h != needed]) == key, (name, needed)
    for key in ("gl_accounts", "cost_centers", "bank_accounts", "vendor_master", "purchase_orders", "statements",
                "erp_register", "past_coding", "gl_map"):  # fmt: skip
        assert specs.recognise([c.header for c in SPECS[key].columns]) is None, key
    for headers in (["Code", "Name"], ["Cost Center", "Description"], ["Vendor Name", "Vendor ID", "Tax ID"],
                    ["Business Unit", "Object Account", "Subsidiary", "GL Code"],
                    ["Document Number", "Supplier Number", "Gross Amount", "Invoice Number"]):  # fmt: skip
        assert specs.recognise(headers) is None, headers
    assert specs.recognise(["Alpha Name", "Address Number"]) == "supplier_master"  # (every column it needs)


# --- The build sheet's reports, queried in ReportsNow (D-266) --------------------------------------------------------

TABLES = {"GM": "F0901", "MC": "F0006", "AB": "F0101", "A6": "F0401", "AL": "F0116", "EA": "F01151", "RP": "F0411",
          "GL": "F0911", "PD": "F4311", "PH": "F4301", "PN": "F0014", "TA": "F4008", "CC": "F0010",
          "PR": "F43121", "KG": "F0012", "CD": "F0008"}  # fmt: skip


@pytest.mark.parametrize("key", list(made.BUILD_SHEET))
def test_each_report_of_the_build_sheet_is_told_by_its_titles_and_its_fields(key):
    """Each report titled as the build sheet says, or by its JD Edwards fields (with their table's prefix, alone, or
    with the table too), is that report with every column it needs, never another."""
    fields = [field for field, _title in made.BUILD_SHEET[key]]
    for headers in ([title for _field, title in made.BUILD_SHEET[key]], fields, [f[2:] for f in fields],
                    [f"{TABLES[f[:2]]}.{f}" for f in fields]):  # fmt: skip
        assert specs.workbook_report(headers) == key, headers
        assert specs.check(SPECS[key], headers).ok, headers
        if key != "gl_lines":  # (its titles are no grid's: told on the JD Edwards files page only)
            assert specs.recognise(headers) == (None if key == "purchase_orders" else key), headers


def test_the_data_dictionarys_names_are_read_too():
    """ReportsNow's default titles are JD Edwards' data dictionary's descriptions."""
    assert specs.workbook_report(["Business Unit", "Description", "Company", "Business Unit Type",
                                  "Posting Edit - Business Unit"]) == "units"  # fmt: skip
    assert specs.workbook_report(["Payment Terms Code", "Description - Payment Terms", "Discount %",
                                  "Days - Net Days to Pay"]) == "payment_terms"  # fmt: skip
    found = specs.check(SPECS["chart"], ["Business Unit", "Object Account", "Subsidiary", "Description",
                                         "Account Level of Detail", "Posting Edit"]).found  # fmt: skip
    assert set(found) == {"business_unit", "object", "subsidiary", "description", "lod", "posting_edit"}


# The fields not read under their data dictionary's title, though they are under the build sheet's: the document
# type's "Document Type" (a grid's column of the type's name, beside "Doc Type"), the adjusting one's likewise, and the
# account's bare "Description".
NOT_BY_ITS_DD_TITLE = {("vouchers", "RPDCT"), ("vouchers", "RPDCTA"), ("gl_lines", "GLDCT"), ("gl_lines", "GMDL01")}


def _dd_titles(key: str) -> list[str]:
    """The data dictionary's title of each field of a report; one not known (``made.NO_DD_TITLE``: F0008's periods)
    keeps the build sheet's."""
    return [made.DD_TITLES.get(field, title) for field, title in made.BUILD_SHEET[key]]


def test_only_the_fiscal_periods_have_no_data_dictionary_title():
    untitled = {field for fields in made.BUILD_SHEET.values() for field, _title in fields}
    untitled -= set(made.DD_TITLES)
    assert untitled == set(made.NO_DD_TITLE)


@pytest.mark.parametrize("key", list(made.BUILD_SHEET))
def test_each_report_titled_by_the_data_dictionary_is_read_as_under_the_build_sheets_titles(key):
    """B-3067: a sheet titled as ReportsNow titles its columns, by JD Edwards' data dictionary ("Address Book Number",
    "Name - Alpha", "Document (Voucher, Invoice, etc.)", "Document (Order No, Invoice, etc.)"), was refused or not
    recognised; it is its report, each column read as the same field as under the build sheet's title, and so is
    the build sheet's row with any one column titled the other way."""
    spec, titles, dd = SPECS[key], [title for _field, title in made.BUILD_SHEET[key]], _dd_titles(key)
    found = specs.check(spec, dd)
    assert specs.workbook_report(dd) == key and found.ok, (dd, found.problem())
    by_build = {title: field for field, title in specs.check(spec, titles).found.items()}
    by_dd = {title: field for field, title in found.found.items()}
    for (jde, title), dd_title in zip(made.BUILD_SHEET[key], dd, strict=True):
        if title in by_build and (key, jde) not in NOT_BY_ITS_DD_TITLE:
            assert by_dd.get(dd_title) == by_build[title], (jde, dd_title)
    for at in range(len(titles)):
        for headers in ([*titles[:at], dd[at], *titles[at + 1 :]], [*dd[:at], titles[at], *dd[at + 1 :]]):
            assert specs.workbook_report(headers) == key and specs.check(spec, headers).ok, headers


def test_a_data_dictionary_title_of_two_reports_is_each_ones_own_field_and_tells_neither():
    """B-3067: "Address Book Number" is the supplier of the suppliers (F0101), the ledger (F0411), the G/L lines
    (F0911) and the PO lines (F4311), and a business unit's address (F0006); "Name - Alpha" the supplier's name in
    each; "Document (Voucher, Invoice, etc.)" the ledger's and the G/L lines' document: each is read as its report's
    own field, and a sheet with them is still its own report, never the suppliers."""
    shared = {"supplier_master": {"erp_id": "Address Book Number", "vendor_name": "Name - Alpha"},
              "vouchers": {"an8": "Address Book Number", "supplier_name": "Name - Alpha",
                           "document": "Document (Voucher, Invoice, etc.)"},
              "gl_lines": {"supplier": "Address Book Number", "name": "Name - Alpha",
                           "document": "Document (Voucher, Invoice, etc.)"},
              "purchase_orders": {"supplier_number": "Address Book Number", "vendor_name": "Name - Alpha",
                                  "po_number": "Document (Order No, Invoice, etc.)"}}  # fmt: skip
    for key, fields in shared.items():
        found = specs.check(SPECS[key], _dd_titles(key)).found
        assert {field: found.get(field) for field in fields} == fields, key
    # each report's needed columns alone, with the supplier's number and name: that report
    for key, headers in (
        ("vouchers", ["Document (Voucher, Invoice, etc.)", "Document Pay Item", "Address Book Number", "Name - Alpha",
                      "Supplier Invoice Number", "Amount - Gross"]),
        ("gl_lines", ["Document (Voucher, Invoice, etc.)", "Account Number - Input (Mode Unknown)", "Amount",
                      "Address Book Number", "Name - Alpha"]),
        ("units", [*_dd_titles("units"), "Address Book Number"]),  # (the business unit's address, MCAN8)
        ("supplier_master", ["Address Book Number", "Name - Alpha"]),
    ):  # fmt: skip
        assert specs.workbook_report(headers) == key and specs.check(SPECS[key], headers).ok, headers
    # the ledger and the G/L lines are never each other, by the document they share
    assert specs.workbook_report(_dd_titles("vouchers")) == specs.recognise(_dd_titles("vouchers")) == "vouchers"
    assert specs.recognise(_dd_titles("gl_lines")) is None  # (told by its reader: ``journal.flat_header``)
    assert specs.recognise(_dd_titles("purchase_orders")) is None and specs.order_lines(_dd_titles("purchase_orders"))


def test_the_screen_exports_are_still_told_apart(exports):
    """The grids the pilot tester exports from JD Edwards' screens are the same reports as before, in the master
    workbook too; the order details grid is the open PO lines."""
    for name, key in ((made.CHART_FILE, "chart"), (made.UNITS_FILE, "units"), (made.SUPPLIERS_FILE, "supplier_master"),
                      (made.VENDOR_INFO_FILE, "vendor_info"), (made.HEADERS_FILE, "vouchers"),
                      ("voucher_split_gl_distribution.xlsx", "gl_distribution")):  # fmt: skip
        assert specs.workbook_report(_sheet(exports / name)[0]) == key, name
    assert specs.workbook_report(made.ORDER_DETAILS_HEADER) == "purchase_orders"
    assert specs.workbook_report(made.OPEN_PO_HEADER) == "purchase_orders"
    assert specs.workbook_report(["Vendor Name", "Vendor ID", "Tax ID"]) is None
    assert specs.workbook_report(["Document Number", "Supplier Number", "Account Number", "Gross Amount"]) is None


def test_the_gl_lines_card_says_every_companys_lines_are_kept_as_they_are():
    """B-2747: the past coding (G/L lines) card said "Lines of another company than JD Edwards' company in Settings
    are left out", and its Company column "lines of another company are left out": none is (D-266), every company's
    vouchers are kept, each with its company."""
    head = ["Document Number", "Doc Type", "Doc Co", "G/L Date", "Account Number", "Amount", "Supplier Number"]
    rows = [[5001, "PV", "00100", "2026-03-04", "1001.5410", 10.0, 41001],
            [5002, "PV", "00200", "2026-03-04", "2001.5410", 20.0, 41001]]  # fmt: skip
    read = journal.read_journal(journal.sheet_csv([head, *rows]), payable_objects=journal.PayableObjects(()),
                                tax_objects=())  # fmt: skip
    assert sorted(v.company for v in read.vouchers) == ["00100", "00200"]
    spec = SPECS["gl_lines"]
    words = f"{spec.more} {next(c.about for c in spec.columns if c.field == 'company')}"
    assert "left out" not in words.replace("payable lines JD Edwards adds may be left out", "")
    assert "Every company's lines are kept" in spec.more


def test_the_past_coding_is_pulled_for_every_document_type_of_the_vouchers():
    """B-3085: card 4 (and docs/JDE_E1.md) said to run R09321 "for document type PV": the past coding of the vouchers of
    the other types (debit memos, manual and recurring vouchers, a PO's voucher match) was never pulled, so a
    supplier billed through its POs had none. It is run for every voucher type the company uses (UDC 00/DV), and
    both readers keep every type, the company's own codes too."""
    source = SPECS["journal"].source
    assert "document type PV" not in source and all(code in source for code in ("00/DV", "PV", "PD", "OV"))
    guide = (Path(__file__).resolve().parents[2] / "docs" / "JDE_E1.md").read_text(encoding="utf-8")
    assert "Run R09321 for document type **PV** (vouchers)" not in guide and "00/DV" in guide
    kinds = ("PV", "PD", "PM", "PR", "PL", "OV", "ZV")  # (ZV: a made-up code of a company's own)
    head = ["Document Number", "Doc Type", "Doc Co", "Pay Item", "Supplier Number", "Supplier Number Desc",
            "Invoice Number", "Gross Amount"]  # fmt: skip
    rows = [dict(zip(head, [7001, kind, "00123", "001", 41001, "NORTHERN COURIER", f"XX-{n}", 10.0], strict=True))
            for n, kind in enumerate(kinds)]  # fmt: skip
    read = registers.vouchers_from_pay_items(rows, registers.voucher_columns(head), {})[0]
    assert [r["key"] for r in read] == [f"00123-{kind}-7001" for kind in kinds]
    lines = [[7001, kind, "00123", "2026-03-04", "1001.5410", 10.0, 41001] for kind in kinds]
    gl_head = ["Document Number", "Doc Type", "Doc Co", "G/L Date", "Account Number", "Amount", "Supplier Number"]
    journal_read = journal.read_journal(journal.sheet_csv([gl_head, *lines]),
                                        payable_objects=journal.PayableObjects(()), tax_objects=())  # fmt: skip
    assert [v.doc_type for v in journal_read.vouchers] == list(kinds)


def test_the_void_flag_column_says_which_marks_are_no_void():
    """B-3115 reads a Void Flag of N, 0, NO, FALSE or a blank as "not voided", but card 5's column help still said
    any mark in it voids the pay item: a pilot tester reading it would take an export writing N as one emptying the
    register. It names the marks that are no void (B-3123)."""
    about = SPECS["vouchers"].column("void_flag").about
    assert "any mark" not in about and all(mark in about for mark in ("N", "0", "NO", "FALSE", "blank"))


def test_a_report_widened_with_a_bank_account_column_is_that_report_and_only_titles_no_report_has_a_bank_files():
    """B-3482: a row of titles a report's reader recognises (the voucher list, the G/L lines, the open PO lines...)
    with a supplier bank account column beside them was taken for JD Edwards' bank accounts (F0030) by the command
    line: it is that report, its bank column still said (``bank_columns``) and taken by no reader; titles no report
    has are a bank file's, as before."""
    for key, title in (("vouchers", "Vendor Bank Account"), ("gl_lines", "Bank Account Number"),
                       ("purchase_orders", "Supplier Bank Account Number"), ("payment_terms", "EFT Account Number"),
                       ("chart", "Bank Account Number (CBNK)")):  # fmt: skip
        row = [*made._titles(key), title]
        assert specs.workbook_report(row) == specs.workbook_report(made._titles(key)) is not None, key
        assert not specs.bank_header(row) and specs.bank_columns(row) == [title], key
    for row in (["AYAN8", "AYBKTP", "AYTNST", "AYCBNK"],
                ["Address Number", "Bank Transit Number", "Bank Account Number", "Control Digit"],
                ["Vendor", "Bank Transit Number", "Bank Account Number"]):  # fmt: skip
        assert specs.workbook_report(row) is None and specs.bank_header(row), row
