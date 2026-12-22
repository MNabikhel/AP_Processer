"""The job (business unit) an invoice's page names, offered first and never coded (D-480): ``ai/job_signs.py``."""

from dataclasses import replace

import pytest

from ap_coder.ai import offline_coder
from ap_coder.ai.job_signs import page_signs
from ap_coder.ai.offline_coder import code_from_capture
from ap_coder.bench import jobs
from ap_coder.capture.types import VERIFIED, Box, DocLayout, FieldResult, Line, PageLayout
from ap_coder.core.chart import BuRow, ChartRow
from ap_coder.core.store import Store
from tests.books import MAIN, captured, load_journal, monthly

ALDER, QUARRY, DUNMORE, SHUT, MILL = "24118", "0024131", "24205", "23107", "2411"
UNITS = {ALDER: ("Alder Creek Interchange", "ACT"), QUARRY: ("Quarry Hill Library", "ACT"),
         DUNMORE: ("Dunmore Arena", "ACT"), SHUT: ("Stonegate Pumphouse", "INA"), MILL: ("Old Mill Repairs", "ACT"),
         MAIN: ("Head Office", "ACT"), "24300": ("DO NOT USE - Harrow", "ACT")}  # fmt: skip
CONCRETE, HAULAGE, POWER = "5110.03100", "5310.31230", "5410.26050"
VENDOR = "Ironbark Supply Ltd."


@pytest.fixture
def builder(store):
    """A chart of jobs, each with concrete and haulage on it, and a supplier coded to Dunmore and Quarry Hill last
    year, the foreman's name in the remarks (another supplier's too: a name, not a thing bought)."""
    store.import_business_units([BuRow(code, name, "00310", "JB", status) for code, (name, status) in UNITS.items()])
    store.import_chart([row for code in UNITS for row in (
        ChartRow(code, "5110", "03100", "Concrete Supply", 8),
        ChartRow(code, "5310", "31230", "Haulage", 8), ChartRow(code, "5410", "26050", "Electrical", 8))]
        + [ChartRow(ALDER, "5990", "02000", "Vault Survey", 8)])  # fmt: skip
    store.import_vendor_master([{"vendor_name": VENDOR, "erp_id": "7001", "status": "active"}], by_erp_id=True)
    load_journal(store, [*monthly(7001, VENDOR, f"{DUNMORE}.{CONCRETE}", "concrete Farrow", 6),
                         *monthly(7001, VENDOR, f"{QUARRY}.{CONCRETE}", "concrete Okonjo", 4),
                         *monthly(7002, "WINDROW HAULAGE", f"{QUARRY}.{HAULAGE}", "gravel Okonjo", 3),
                         *monthly(7003, "SABLE ELECTRIC", f"{QUARRY}.{POWER}", "hookup Okonjo", 3)])  # fmt: skip
    return store


def _coded(store, text, *lines, po="", layout=None):
    read = captured(VENDOR, *(lines or ("Ready mix 30 MPa",)))
    if po:
        read.fields["po_number"] = FieldResult("po_number", po, 0.99, VERIFIED)
    return code_from_capture(
        read, store.reference_data(), store.feedback_rows(), store, text=text, layout=layout
    ).coding


def _units(line):
    return [c["business_unit"] for c in line.candidates]


@pytest.mark.parametrize("printed", [
    "Job #: 24118", "Project No. 24-118", "Job Number: 00024118", "Contract: 24 118", "Your Job No.: 24118",
    "Job: 24118-03100", "N° de projet : 24118", "Project: Alder Creek Interchange", "RE: ALDER CREEK INTERCHANGE",
])  # fmt: skip
def test_a_job_the_page_names_is_offered_first_though_the_supplier_never_worked_there(builder, printed):
    line = _coded(builder, f"{VENDOR}\n{printed}\n").line_items[0]
    first = line.candidates[0]
    assert first["account"] == f"{ALDER}.{CONCRETE}" and "Alder Creek Interchange" in first["reason"]
    assert _units(line)[1:3] == [DUNMORE, QUARRY]  # the supplier's own stay, after it
    assert line.predicted_gl_code == "UNASSIGNED" and not line.decided_by


@pytest.mark.parametrize("printed", [
    "Tel: 403-241-24118", "Customer No.: 24118", "Work Order: 24118", "PO Box 24118", "Our Order #: 24118",
    "Date du projet : 24118", "Adresse du chantier : 24118 rue Principale",
    "Job site: 24118 Range Road 12", "Project total: 24,118.00", "Contract: 241.18", "Project management 24118",
])  # fmt: skip
def test_a_number_that_is_not_said_to_be_a_job_is_never_read_as_one(builder, printed):
    plain = _coded(builder, f"{VENDOR}\n").line_items[0]
    assert _coded(builder, f"{VENDOR}\n{printed}\n").line_items[0].candidates == plain.candidates


@pytest.mark.parametrize("printed", ["Job #: 24118\nJob #: 24131", "Job #: 24118 / 24131", "Jobs: 24118, 24131",
                                     "Job # 24118 & 24131"])  # fmt: skip
def test_two_jobs_on_a_page_are_both_offered_neither_with_certainty(builder, printed):
    line = _coded(builder, f"{VENDOR}\n{printed}\n").line_items[0]
    assert set(_units(line)[:2]) == {ALDER, QUARRY}
    for c in line.candidates[:2]:
        assert "names 2 business units, " in c["reason"] and "check which" in c["reason"] and c["guess"]


def test_a_closed_job_is_said_closed_and_never_offered_nor_one_marked_do_not_use(builder):
    line = _coded(builder, f"{VENDOR}\nJob #: {SHUT}\n").line_items[0]
    assert SHUT not in _units(line) and line.reasoning_justification.endswith(
        "“Job #: 23107” is the number of business unit 23107 Stonegate Pumphouse, which is closed.")  # fmt: skip
    line = _coded(builder, f"{VENDOR}\nProject: Stonegate Pumphouse\n").line_items[0]
    assert SHUT not in _units(line) and "which is closed" in line.reasoning_justification
    line = _coded(builder, f"{VENDOR}\nJob #: {SHUT}\nJob #: {ALDER}\n").line_items[0]  # an open one beside it
    assert _units(line)[0] == ALDER and "which is closed" in line.reasoning_justification
    assert "24300" not in _units(_coded(builder, f"{VENDOR}\nJob #: 24300\n").line_items[0])


def test_a_number_that_may_be_the_suppliers_own_is_never_offered_first(builder):
    """Under the supplier's own label, or a short number on a job it never worked on: offered after its usual ones."""
    for printed, unit in (("Our Job No.: 24118", ALDER), ("Vendor Job #: 24118", ALDER), ("Job #: 2411", MILL)):
        line = _coded(builder, f"{VENDOR}\n{printed}\n").line_items[0]
        assert _units(line)[0] == DUNMORE and unit in _units(line)
        assert "supplier's own number" in next(c for c in line.candidates if c["business_unit"] == unit)["reason"]
    named = _coded(builder, f"{VENDOR}\nJob #: 2411 Old Mill Repairs\n").line_items[0]
    assert _units(named)[0] == MILL  # (its name beside it: ours)


def test_a_job_only_a_number_says_is_never_said_for_certain(builder):
    """A supplier prints its own number as "Job #" too: one that is by chance a job of ours says to check it, whether
    the supplier worked there or not, and names the job its lines went to most when that is another."""
    often = "its lines went most often to 24205 Dunmore Arena"
    for number, never in ((QUARRY, False), (ALDER, True)):
        for text, line in ((f"{VENDOR}\nJob #: {number}\n", "Ready mix"), (VENDOR, f"Ready mix - job # {number}")):
            first = _coded(builder, text, line).line_items[0].candidates[0]
            assert first["business_unit"] == number and first["guess"]
            assert "check it is not the supplier's own number" in first["reason"] and often in first["reason"]
            assert ("no line of this supplier went there before" in first["reason"]) is never
    usual = _coded(builder, f"{VENDOR}\nJob #: {DUNMORE}\n").line_items[0].candidates[0]
    assert "check it is not" in usual["reason"] and "most often" not in usual["reason"]
    # its name beside it, or in the ship-to, says it too: nothing to check
    for text in (f"Job #: {ALDER} Alder Creek Interchange\n", f"Job #: {ALDER}\nShip To:\nAlder Creek Interchange\n"):
        first = _coded(builder, f"{VENDOR}\n{text}").line_items[0].candidates[0]
        assert first["business_unit"] == ALDER and "check it" not in first["reason"] and "guess" not in first
    first = _coded(builder, VENDOR, po=ALDER).line_items[0].candidates[0]
    assert first["business_unit"] == ALDER and "check it is not an order's number" in first["reason"]


def test_a_job_with_a_letter_after_its_number_and_a_number_beside_another_jobs_name(builder):
    units = {**UNITS, "24118A": ("Alder Phase Two", "ACT")}
    builder.import_business_units([BuRow(code, name, "00310", "JB", status) for code, (name, status) in units.items()])
    builder.import_chart([ChartRow(code, obj, sub, "Concrete Supply", 8) for code in units
                          for obj, _, sub in (c.partition(".") for c in (CONCRETE, HAULAGE, POWER))])  # fmt: skip
    for printed, named in (("Job: 24118-A", {"24118A", ALDER}), ("Job #: 24118A", {"24118A"}),
                           ("Job #: 24118 Quarry Hill Library", {ALDER, QUARRY})):  # fmt: skip
        found = page_signs(printed, None, builder.reference_data()).named
        assert {s.unit for s in found} == named, printed


def test_a_job_past_the_accounts_worked_out_is_not_said_new_to_the_supplier(builder, monkeypatch):
    monkeypatch.setattr(offline_coder, "OFFERED", 1)
    first = _coded(builder, f"{VENDOR}\nJob #: {QUARRY}\n").line_items[0].candidates[0]
    assert first["business_unit"] == QUARRY and "went there before" not in first["reason"]


def test_a_long_run_of_numbers_after_a_label_is_no_job(builder):
    reference = builder.reference_data()
    assert not page_signs("Job # 24118" + " 1" * 40, None, reference).named


def test_the_loaded_order_the_page_quotes_offers_its_jobs_another_suppliers_order_nothing(builder):
    def order(number, vendor, *units):
        builder.import_purchase_orders([
            {"po_number": number, "vendor_name": vendor, "line_number": n, "description": "Ready mix", "quantity": 1,
             "unit_price": 100.0, "amount": 100.0, "gl_code": CONCRETE, "cost_center": unit, "status": "open"}
            for n, unit in enumerate(units, 1)])  # fmt: skip

    order("45001", VENDOR, ALDER)
    order("45002", "Redfern Supply Ltd.", ALDER)
    order("45003", VENDOR, ALDER, MILL)
    line = _coded(builder, VENDOR, po="45001").line_items[0]
    assert line.candidates[0]["account"] == f"{ALDER}.{CONCRETE}" and "PO 45001 is for" in line.candidates[0]["reason"]
    assert ALDER not in _units(_coded(builder, VENDOR, po="45002").line_items[0])
    assert set(_units(_coded(builder, VENDOR, po="45003").line_items[0])[:2]) == {ALDER, MILL}
    line = _coded(builder, f"{VENDOR}\nJob #: {DUNMORE}", po="45001").line_items[0]  # the page and the order differ
    assert set(_units(line)[:2]) == {ALDER, DUNMORE} and "check which" in line.candidates[0]["reason"]


def test_who_ordered_puts_the_job_of_that_name_in_aps_remarks_first(builder):
    line = _coded(builder, f"{VENDOR}\nOrdered by: T. Okonjo\n").line_items[0]
    assert _units(line)[0] == QUARRY and "says “okonjo”" in line.candidates[0]["reason"]


def test_a_line_goes_by_the_job_it_names_itself(builder):
    text = f"{VENDOR}\nJob #: {DUNMORE}\n"
    one, two = _coded(builder, text, "Ready mix - job 24118", "Ready mix 30 MPa").line_items
    assert _units(one)[0] == ALDER and _units(two)[0] == DUNMORE


def test_a_new_job_gets_the_suppliers_own_account_never_one_whose_name_shares_a_word_with_the_line(builder):
    """A line saying "vault" on a job new to the concrete supplier: an account only that job has, its name a word
    match alone ("Vault Survey"), went before the supplier's own object.subsidiary there."""
    for text, line in ((f"{VENDOR}\nJob #: {ALDER}\n", "Mix for the vault"),
                       (VENDOR, "Mix for the vault - Alder Creek Interchange")):  # fmt: skip
        offered = _coded(builder, text, line).line_items[0].candidates
        assert offered[0]["account"] == f"{ALDER}.{CONCRETE}"


def test_a_table_with_a_job_on_each_line_names_them_all(builder):
    """The value under a column's title is read, and with a second job further down neither is said alone."""

    def at(x, y, text):
        return Line([], Box(1, x, y, x + 6 * len(text), y + 10), text)

    lines = [at(50, 100, "Description"), at(300, 100, "Job No."), at(450, 100, "Amount"), at(50, 116, "Ready mix"),
             at(300, 116, "24118"), at(450, 116, "100.00"), at(50, 132, "Rebar"), at(300, 132, "24131")]  # fmt: skip
    reference = builder.reference_data()

    def named(rows):
        return [s.unit for s in page_signs("", DocLayout([PageLayout(1, 612, 792, [], rows)], "text"), reference).named]

    assert named(lines) == [ALDER, QUARRY] and named(lines[:6]) == [ALDER]


@pytest.mark.parametrize("fill", [False, True])
def test_no_line_is_coded_or_filled_otherwise_by_what_the_page_names(monkeypatch, fill):
    """The signs order what a person is offered: the account a line is given with no one picking, the guess a setting
    fills, what the chat model chooses among and everything else of the coding are as without them."""
    if fill:
        kept = Store.chart_settings
        monkeypatch.setattr(Store, "chart_settings", lambda self: replace(kept(self), fill_usual_account=True))
    results, code = [], offline_coder.code_from_capture

    def coded(*a, **k):
        results.append(code(*a, **k))
        return results[-1]

    monkeypatch.setattr(offline_coder, "code_from_capture", coded)
    jobs.simulate(1)
    with_signs, results = results, []
    monkeypatch.setattr(offline_coder, "offer", lambda kept, *_: kept)
    monkeypatch.setattr(offline_coder, "_job_signs", lambda *_: offline_coder.Signs())
    jobs.simulate(1)
    assert len(with_signs) == len(results) == len(jobs.CASES)
    changed = filled = 0
    for ours, plain in zip(with_signs, results, strict=True):
        assert ours.hints == plain.hints and ours.offered == plain.offered
        a, b = ours.coding.model_dump(mode="json"), plain.coding.model_dump(mode="json")
        for one, two in zip(a["line_items"], b["line_items"], strict=True):
            changed += one.pop("candidates", []) != two.pop("candidates", [])
            filled += two["predicted_gl_code"] != "UNASSIGNED"
            assert one.pop("reasoning_justification").startswith(two.pop("reasoning_justification"))
        assert a == b
    assert changed > 10 and bool(filled) == fill


def test_the_checks_and_what_is_approved_with_no_person_are_as_without_the_signs(chart_company, tmp_path, monkeypatch):
    """An invoice of the made-up company naming another business unit after "Job #:", through the whole pipeline with
    touchless on: the same account, checks, status and touchless answer, the offers alone differing."""
    from ap_coder.ai import pipeline
    from ap_coder.bench.jde_invoices import _page
    from tests.conftest import copy_database
    from tests.webclient import web_settings

    truth, pairs = chart_company.truth, chart_company.store.reference_data().pairs
    several = chart_company.invoices["fifteen_lines"][0].supplier  # (one code on several business units: left)
    usual = chart_company.invoices["one_line"][0].supplier  # (one account: coded with no one picking)
    pages = {}
    for supplier in (several, usual):
        unit, _, code = supplier.accounts[0].partition(".")
        other = next(u for u in (*reversed(pairs.bus_of(code)), *pairs.business_units()) if u != unit)
        rows = [(50, 90, "Calgary, AB T2G 0A1"), (350, 76, "Invoice No.: INV-77120"), (350, 90, "Date: 2026-12-14"),
                (350, 118, f"Job #: {other}"), (50, 310, "Description"), (330, 310, "Qty"), (400, 310, "Unit Price"),
                (500, 310, "Amount"), (50, 328, truth.account(supplier.accounts[0]).description), (330, 328, "1"),
                (400, 328, "250.00"), (500, 328, "250.00"), (400, 400, "Subtotal"), (500, 400, "250.00"),
                (400, 414, "GST 5%"), (500, 414, "12.50"), (400, 428, "Total"), (500, 428, "262.50")]  # fmt: skip
        pages[supplier.number] = (other, _page(*rows, title=(50, 56, supplier.name.title())))

    def through(name):
        store = copy_database(chart_company.path, tmp_path / name / "private" / "ap_coder.db")
        store.set_touchless(True, "test")
        asked, decide = [], pipeline.autonomy_decision
        monkeypatch.setattr(pipeline, "autonomy_decision", lambda *a, **k: asked.append(decide(*a, **k)) or asked[-1])
        out = {}
        for number, (_, page) in pages.items():
            path = tmp_path / name / f"{number}.pdf"
            path.write_bytes(page)
            done = pipeline.InvoicePipeline(web_settings(), store.reference_data(), store=store).process(path)
            out[number] = store.get_invoice(done.invoice_id)
        monkeypatch.setattr(pipeline, "autonomy_decision", decide)
        return out, asked

    ours, decided = through("with")
    monkeypatch.setattr(offline_coder, "_job_signs", lambda *_: offline_coder.Signs())
    monkeypatch.setattr(offline_coder, "offer", lambda kept, *_: kept)
    plain, decided_plain = through("without")
    assert decided == decided_plain and len(decided) == 2
    offers = {}
    for number, row in ours.items():
        a, b = row["ai_output"], plain[number]["ai_output"]
        offers[number] = [li.pop("candidates", []) for li in a["line_items"]]
        for li in b["line_items"]:
            li.pop("candidates", None)
        assert a == b and row["status"] == plain[number]["status"]
        checks, checks_plain = ({**r["validation"], "source": ""} for r in (row, plain[number]))  # (each its own file)
        assert checks == checks_plain
    assert offers[several.number][0][0]["business_unit"] == pages[several.number][0]
    coded = ours[usual.number]["ai_output"]["line_items"][0]
    assert f"{coded['predicted_cost_center']}.{coded['predicted_gl_code']}" == usual.accounts[0]
