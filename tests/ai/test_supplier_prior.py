"""The supplier prior (D-212): how a supplier's lines were coded last year and here, by account string."""

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ap_coder.ai import supplier_prior as sp
from ap_coder.ai.offline_coder import addressed_to, code_from_capture
from ap_coder.ai.supplier_prior import prior_for, rank, remark_shape
from ap_coder.bench.jde_invoices import printed_name
from ap_coder.capture.types import VERIFIED, FieldResult
from ap_coder.coding.remark import fill_remarks
from ap_coder.core.caches import size_of
from ap_coder.core.chart import split_account
from ap_coder.web import account_lines
from tests import books
from tests.books import FACILITIES, MAIN, approve, captured, load_chart, load_journal, monthly

JANITOR = f"{MAIN}.7340.3307"
CARPET = f"{MAIN}.7340.3313"
COURIER = f"{MAIN}.7420.4207"
OTTAWA = f"{FACILITIES}.7340.3313"


def _vendor(store, name, number=""):
    store.import_vendor_master([{"vendor_name": name, "erp_id": str(number), "status": "active"}], by_erp_id=True)


def test_a_database_with_no_journal_has_no_prior(store):
    load_chart(store)
    assert prior_for(store, "Brightway Janitorial Ltd.") is sp.EMPTY and not sp.EMPTY


@pytest.mark.parametrize(
    "remark, shape",
    [
        ("KT Jul.cellphone", "kt cellphone"),
        ("KT Aug.cellphone", "kt cellphone"),
        ("May janitorial 410 Elm", "janitorial 410 elm"),
        ("Q3 2026 audit fees", "audit fees"),
        ("INVOICE 884512 courier", "invoice courier"),
        ("Sept/24 lease 2-3-104", "lease 2-3-104"),
        ("", ""),
    ],
)
def test_a_remarks_shape_leaves_out_the_month_the_quarter_and_long_numbers(remark, shape):
    assert remark_shape(remark) == shape


def test_a_suppliers_lines_are_counted_by_account_string(store):
    load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    vouchers = monthly("00740075", "BRIGHTWAY JANITORIAL LTD.", JANITOR, "{month} janitorial 410 Elm", 9)
    vouchers += [(740075, "BRIGHTWAY JANITORIAL LTD.", dt.date(2025, 10, 3),
                  [(CARPET, 300, "carpet cleaning"), (f"{FACILITIES}.7340.3313", 200, "carpet cleaning")])]  # fmt: skip
    load_journal(store, vouchers)
    prior = prior_for(store, "Brightway Janitorial Ltd.")
    assert (prior.found_by, prior.supplier_number, prior.lines, prior.vouchers) == ("number", "740075", 11, 10)
    top = prior.accounts[0]
    assert (top.account, top.business_unit, top.code, top.lines, top.vouchers) == (JANITOR, MAIN, "7340.3307", 9, 9)
    assert round(top.share, 3) == round(9 / 11, 3) and top.last_date == "2025-09-15"
    assert [(r.shape, r.lines, r.example) for r in top.remarks] == [("janitorial 410 elm", 9, "Sep janitorial 410 Elm")]
    assert prior.one_line_share == 0.9  # nine of its ten vouchers have one coding line
    assert prior.units_of == {"7340.3307": (MAIN,), "7340.3313": (MAIN, FACILITIES)}
    assert prior.sure() is None  # 82% of its lines: not 90%
    assert prior_for(store, "Brightway Janitorial Ltd.") is prior  # kept until something changes


def test_a_supplier_number_the_journal_does_not_have_is_never_looked_up_by_name(store):
    """The vendor list says the vendor is supplier 555; the journal has the same name under 740075 only because the
    two read alike once cut: the number decides, and a whole-name twin is the one case that is added."""
    load_chart(store)
    _vendor(store, "RAPIDWAY COURIER CANADA LIMITED PARTNERSHIP", 555)
    load_journal(store, monthly(740075, "RAPIDWAY COURIER CANADA LI", COURIER, "courier charges", 4))
    prior = prior_for(store, "Rapidway Courier Canada Limited Partnership")
    assert not prior and prior.found_by == "" and prior.journal


def test_without_a_number_the_supplier_is_found_by_the_name_the_journal_prints(store):
    load_chart(store)
    load_journal(store, [
        *monthly(1001, "RAPIDWAY COURIER CANADA LT", COURIER, "courier charges", 3),  # cut at 26 characters
        *monthly(1002, "NORTHERN PAPER", JANITOR, "paper", 3),  # whole
        *monthly(1003, "OAK & EMBER STATIONERS INC", CARPET, "pens", 3),  # 26 characters, whole but for the dot
    ])  # fmt: skip
    cut = prior_for(store, "Rapidway Courier Canada Ltd.")
    assert (cut.found_by, cut.supplier_number, cut.supplier_name) == ("name", "1001", "RAPIDWAY COURIER CANADA LT")
    assert prior_for(store, "Northern Paper Ltd").supplier_number == "1002"  # legal forms aside
    assert prior_for(store, "Oak and Ember Stationers Inc.").supplier_number == "1003"  # "&" is "and"
    # False matches: a whole name that only starts the vendor's, a vendor's that only starts a cut one.
    assert not prior_for(store, "Northern Paper Recycling Inc.")
    assert not prior_for(store, "Rapidway Courier")
    assert not prior_for(store, "Rapidway Couriers of Canada Ltd.")


def test_two_suppliers_printed_with_the_same_26_characters_are_not_told_apart_by_name(store):
    load_chart(store)
    load_journal(store, [
        *monthly(2001, "ALDERBROOK OFFICE PRODUCTS", COURIER, "courier", 3),
        *monthly(2002, "ALDERBROOK OFFICE PRODUCTS", JANITOR, "cleaning", 3),
        *monthly(2003, "HEARTHSIDE BUILDING SERVIC", JANITOR, "cleaning", 3),
        *monthly(2004, "HEARTHSIDE BUILDING SERVIC", CARPET, "carpets", 3),
    ])  # fmt: skip
    cut = prior_for(store, "Hearthside Building Services East Ltd.")  # which of the two? Neither is taken.
    assert not cut and "2 suppliers of the past invoice coding print the start of this name (2003, 2004)" in cut.note
    # The same whole name under two numbers is one vendor in the vendor list: counted together, and said.
    whole = prior_for(store, "Alderbrook Office Products")
    assert whole.lines == 6 and {a.account for a in whole.accounts} == {COURIER, JANITOR} and whole.sure() is None
    assert whole.note == "2 supplier numbers of the past invoice coding go by this name (2001, 2002)"


INC_GST, LTD_GST = "123456782RT0001", "987654324RT0001"  # made up, both with a right check digit


def _two_of_one_name(store):
    """Two suppliers of the vendor list whose names read the same, each under a supplier number of its own (B-2161)."""
    store.import_vendor_master([
        {"vendor_name": "GREAT LAKES MECHANICAL INC.", "erp_id": "40212", "gst": INC_GST, "status": "active"},
        {"vendor_name": "GREAT LAKES MECHANICAL LIMITED", "erp_id": "40219", "gst": LTD_GST, "status": "active"},
    ], by_erp_id=True)  # fmt: skip


def _with_gst(capture, number):
    capture.fields["gst_hst_registration_number"] = FieldResult("gst_hst_registration_number", number, 0.99, VERIFIED)
    return capture


def test_a_supplier_the_vendor_list_tells_apart_by_its_number_gets_its_own_journal_lines_only(store):
    """B-3832, B-2161: whenever the vendor list gives numbers, the number is the supplier. 40212 has coding in the
    journal under the whole name; 40219, a second supplier the list keeps under the same name, has none. Its
    invoice, found by its GST/HST number, is not coded from 40212's lines (D-212's whole-name twin is a vendor of its
    own here)."""
    reference = load_chart(store)
    _two_of_one_name(store)
    load_journal(store, monthly(40212, "GREAT LAKES MECHANICAL INC", JANITOR, "{month} hvac maintenance", 6))
    limited = store.find_vendor("Great Lakes Mechanical Limited", LTD_GST)
    assert limited["erp_id"] == "40219"
    prior = prior_for(store, limited, always=True)
    assert (prior.supplier_number, prior.lines) == ("", 0)  # 40219 is not in the journal: nothing of 40212's
    capture = _with_gst(captured("Great Lakes Mechanical Limited", "Boiler repair"), LTD_GST)
    line = code_from_capture(capture, reference, store.feedback_rows(), store).coding.line_items[0]
    assert (line.decided_by or {}).get("source") != "supplier", line.reasoning_justification
    inc = prior_for(store, store.find_vendor("Great Lakes Mechanical Inc.", INC_GST), always=True)
    assert (inc.supplier_number, inc.lines, inc.found_by) == ("40212", 6, "number")  # its own, as before


def test_two_suppliers_of_one_name_and_one_gst_hst_number_still_count_together(store):
    """B-3865: two supplier numbers in use under one name with the same GST/HST number (one business set up
    twice) are not told apart by the invoice: ``find_vendor`` gives the first by its number in silence. Their lines
    are still counted together, as before, so the invoice of either is never coded alone from the first one's lines
    (it reads "Ltd.", the second one's name)."""
    reference = load_chart(store)
    store.import_vendor_master([
        {"vendor_name": "NORTHSTAR SIGNS INC", "erp_id": "80001", "gst": INC_GST, "status": "active"},
        {"vendor_name": "Northstar Signs Ltd.", "erp_id": "80002", "gst": INC_GST, "status": "active"},
    ], by_erp_id=True)  # fmt: skip
    load_journal(store, [*monthly(80001, "NORTHSTAR SIGNS INC", JANITOR, "{month} signs", 6),
                         *monthly(80002, "NORTHSTAR SIGNS", CARPET, "{month} signs", 6)])  # fmt: skip
    found = store.find_vendor("Northstar Signs Ltd.", INC_GST)
    assert found["erp_id"] == "80001"  # (the first, nothing on the invoice says which)
    assert prior_for(store, found, always=True).lines == 12
    capture = _with_gst(captured("Northstar Signs Ltd.", "Sign repair"), INC_GST)
    line = code_from_capture(capture, reference, store.feedback_rows(), store).coding.line_items[0]
    assert (line.decided_by or {}).get("source") != "supplier", line.reasoning_justification
    other = store.import_vendor_master([
        {"vendor_name": "Northstar Signs Ltd.", "erp_id": "80002", "gst": LTD_GST, "status": "active"},
    ], by_erp_id=True)  # fmt: skip
    assert other  # a GST/HST number of its own: the second supplier is told apart, its lines its own
    assert prior_for(store, store.find_vendor("Northstar Signs Inc", INC_GST), always=True).lines == 6


@pytest.mark.parametrize(
    ("first_gst", "second_gst", "printed"),
    [
        ("123456782RT0001", "123456782RT0002", "123456782"),  # two accounts of one business, the invoice's cut short
        ("123456782RT0001", "", "123456782RT0001"),  # the second one's number was never filled in
        ("123456782RT0001", "N/A", "123456782RT0001"),
    ],
)
def test_a_supplier_whose_gst_hst_number_does_not_tell_it_apart_is_not_coded_from_the_first_ones_lines(
    store, first_gst, second_gst, printed
):
    """B-3873: the invoice prints the second one's name, and its number is found under the first one, though it may
    be the second one's too: the lines of both count, as before, and the line is left for a person. When the first
    one has no line in the journal, the second one's are still not taken for its own (B-3832)."""
    reference = load_chart(store)
    store.import_vendor_master([
        {"vendor_name": "NORTHSTAR SIGNS INC", "erp_id": "80001", "gst": first_gst, "status": "active"},
        {"vendor_name": "Northstar Signs Ltd.", "erp_id": "80002", "gst": second_gst, "status": "active"},
    ], by_erp_id=True)  # fmt: skip
    second = monthly(80002, "NORTHSTAR SIGNS LTD", CARPET, "{month} signs", 6)
    load_journal(store, second)
    found = store.find_vendor("Northstar Signs Ltd.", printed)
    assert found["erp_id"] == "80001"
    assert prior_for(store, found, always=True).lines == 0
    load_journal(store, [*monthly(80001, "NORTHSTAR SIGNS INC", JANITOR, "{month} signs", 6), *second], "both.csv")
    assert prior_for(store, found, always=True).lines == 12
    capture = _with_gst(captured("Northstar Signs Ltd.", "Sign repair"), printed)
    line = code_from_capture(capture, reference, store.feedback_rows(), store).coding.line_items[0]
    assert line.predicted_gl_code == "UNASSIGNED", line.reasoning_justification


@pytest.mark.parametrize("units", [1, 2])
def test_a_name_several_suppliers_share_is_not_coded_alone_from_what_was_approved_for_the_first(store, tmp_path, units):
    """B-3873: nothing on the invoice says which of the two it is. The lines approved here for the first one are
    offered, and code nothing with no one picking: without the first one's journal lines beside them (which went to
    another account, or to the same one on another business unit) they looked like its one account."""
    reference = load_chart(store)
    _two_of_one_name(store)
    before = JANITOR if units == 1 else f"{FACILITIES}.7420.4207"
    load_journal(store, monthly(40212, "GREAT LAKES MECHANICAL INC", before, "{month} hvac", 6))
    for n in range(3):
        capture = _with_gst(captured("Great Lakes Mechanical Inc.", "Monthly service", number=f"A{n}"), INC_GST)
        approve(store, tmp_path, code_from_capture(capture, reference, store.feedback_rows(), store).coding, [COURIER])
    capture = captured("Great Lakes Mechanical", "Monthly service")
    line = code_from_capture(capture, reference, store.feedback_rows(), store).coding.line_items[0]
    assert line.predicted_gl_code == "UNASSIGNED", line.reasoning_justification
    assert COURIER in [c["account"] for c in line.candidates]  # (offered)


MECHANICAL = "GREAT LAKES MECHANICAL"


def _left_for_a_person(store, printed, rows, *journal):
    """An invoice printing ``MECHANICAL`` and the GST/HST number ``printed``, the vendor list's ``rows`` ((supplier
    number, GST/HST number, what else)) all going by the name, the journal of ``journal``: the line it is coded as."""
    reference = store.reference_data()
    listed = [{"vendor_name": f"{MECHANICAL} {form}", "erp_id": number, "gst": gst, "status": "active"}
              for form, (number, gst, _) in zip(("INC.", "LIMITED", "CORP"), rows, strict=False)]  # fmt: skip
    store.import_vendor_master(listed, by_erp_id=True)
    store.import_vendor_master([{**row, **more} for row, (_, _, more) in zip(listed, rows, strict=True)],
                               by_erp_id=True)  # (what a later export says of them: a hold)  # fmt: skip
    load_journal(store, [v for number, account in journal
                         for v in monthly(number, MECHANICAL, account, "{month} hvac", 6)])  # fmt: skip
    capture = _with_gst(captured("Great Lakes Mechanical Limited", "Boiler repair"), printed)
    line = code_from_capture(capture, reference, store.feedback_rows(), store).coding.line_items[0]
    assert line.predicted_gl_code == "UNASSIGNED", line.reasoning_justification


@pytest.mark.parametrize("second_gst", ["", "123456782RT0002"])
def test_a_supplier_known_by_its_approvals_alone_is_not_coded_by_them_when_its_twin_may_be_the_sender(
    store, tmp_path, second_gst
):
    """B-3894: the first of two suppliers of one name has lines approved here and none in the journal; the second,
    whose GST/HST number in the list does not tell it apart, has journal lines on another account. An invoice that may
    be either's was coded with no one picking from the first one's approvals."""
    reference = load_chart(store)
    rows = [("40212", INC_GST, {}), ("40219", second_gst, {})]
    store.import_vendor_master([{"vendor_name": f"{MECHANICAL} INC.", "erp_id": "40212", "gst": INC_GST}],
                               by_erp_id=True)  # fmt: skip
    for n in range(4):
        capture = _with_gst(captured("Great Lakes Mechanical Inc.", "Monthly service", number=f"A{n}"), INC_GST)
        approve(store, tmp_path, code_from_capture(capture, reference, store.feedback_rows(), store).coding, [COURIER])
    _left_for_a_person(store, "123456782", rows, (40219, CARPET))


@pytest.mark.parametrize(
    ("printed", "rows", "journal"),
    [
        # the second one's number in the list is no real one: it says nothing of who it is
        (INC_GST, [("40212", INC_GST, {}), ("40219", "000000000RT0001", {})], [(40212, JANITOR), (40219, CARPET)]),
        (INC_GST, [("40212", INC_GST, {}), ("40219", "123456789RT0001", {})], [(40212, JANITOR), (40219, CARPET)]),
        # the first found by the number is one JD Edwards stopped, the one in use has the same number
        (INC_GST, [("40050", LTD_GST, {}), ("40100", INC_GST, {"hold": "Y"}), ("40212", INC_GST, {})],
         [(40100, JANITOR), (40212, CARPET)]),
        # found by the number with no line of its own: another account of the business has some, a third one others
        ("123456782", [("40212", "123456782", {}), ("40219", "123456782RT0002", {}), ("40226", LTD_GST, {})],
         [(40219, COURIER), (40226, JANITOR)]),
        # a supplier number the list does not have may be an old one of either
        (INC_GST, [("40212", INC_GST, {}), ("40219", LTD_GST, {})], [(39999, CARPET), (40219, JANITOR)]),
        # the one that may have sent it has no line in the journal, the third one has
        (INC_GST, [("40212", INC_GST, {}), ("40219", "", {}), ("40226", LTD_GST, {})],
         [(40212, JANITOR), (40226, CARPET)]),
    ],
)  # fmt: skip
def test_suppliers_that_share_a_name_are_coded_alone_only_when_certain(store, printed, rows, journal):
    """B-3894: of suppliers that share a name, the lines of some left out made those of another look like the
    supplier's one account, though the invoice does not say for certain that it is that one's."""
    load_chart(store)
    _left_for_a_person(store, printed, rows, *journal)


def _two_of_one_name_each_in_the_journal(store):
    """The journal prints each of the two under its address book name, with its branch: no name of it reads as the
    vendor's, so each is found by its number alone."""
    reference = load_chart(store)
    _two_of_one_name(store)
    toronto = monthly(40212, "GREAT LAKES MECH - TORONTO", JANITOR, "{month} Toronto janitorial", 6)
    load_journal(store, [*toronto, *monthly(40219, "GREAT LAKES MECH - OTTAWA", OTTAWA, "{month} Ottawa carpets", 6)])
    return reference


def test_a_name_several_suppliers_share_alone_is_not_coded_from_the_first_ones_journal(store):
    """B-3833, B-2161: several supplier numbers in use go by the name and nothing on the invoice says which: none of
    them (``Store.find_vendor`` answers None), so no line is coded from the first one's journal lines either."""
    reference = _two_of_one_name_each_in_the_journal(store)
    assert store.find_vendor("Great Lakes Mechanical") is None
    prior = prior_for(store, "Great Lakes Mechanical", always=True)
    assert (prior.supplier_number, prior.lines) == ("", 0)
    assert prior.note == "2 suppliers of the vendor list go by this name (40212, 40219): pick one"
    capture = captured("Great Lakes Mechanical", "Monthly service")
    line = code_from_capture(capture, reference, store.feedback_rows(), store).coding.line_items[0]
    assert (line.decided_by or {}).get("source") != "supplier", line.reasoning_justification
    assert account_lines.supplier_accounts(store, reference, "Great Lakes Mechanical") == []


def test_the_remark_and_accounts_of_a_shared_name_are_those_of_the_supplier_its_gst_hst_number_is(store):
    """B-3833: the Limited's invoice, told apart by its GST/HST number, is coded from the Limited's lines; the remark,
    the posting edits and the Account box ask the prior by the name printed, so they are given the number too: the
    Limited's remark, never the Inc.'s found by the name."""
    reference = _two_of_one_name_each_in_the_journal(store)
    capture = _with_gst(captured("Great Lakes Mechanical Ltd.", "Carpet cleaning"), LTD_GST)
    coding = code_from_capture(capture, reference, store.feedback_rows(), store).coding
    line = coding.line_items[0]
    assert (line.predicted_cost_center, line.predicted_gl_code) == (FACILITIES, "7340.3313")  # the Limited's own
    fill_remarks(coding, store, reference)
    assert "Ottawa carpets" in line.remark, line.remark
    supplier = account_lines.supplier_accounts(store, reference, "Great Lakes Mechanical Ltd.", LTD_GST)
    assert [row[0] for row in supplier] == [OTTAWA]
    by_name = prior_for(store, "Great Lakes Mechanical Ltd.", gst_number=INC_GST)
    assert (by_name.supplier_number, by_name.lines) == ("40212", 6)  # the Inc.'s, by its own number


def test_a_line_approved_here_outweighs_the_journal_and_a_correction_more(store, tmp_path):
    """A journal line counts 1, a line approved as proposed 3, a line a person coded or changed 5."""
    reference = load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    load_journal(store, monthly(740075, "BRIGHTWAY JANITORIAL LTD.", JANITOR, "{month} janitorial", 4))
    before = prior_for(store, "Brightway Janitorial Ltd.")
    assert before.sure().account == JANITOR and before.weight == 4
    coding = code_from_capture(captured("Brightway Janitorial Ltd.", "Nightly office cleaning"), reference,
                               store.feedback_rows(), store).coding  # fmt: skip
    approve(store, tmp_path, coding, [CARPET])  # a person changes the account proposed
    after = prior_for(store, "Brightway Janitorial Ltd.")
    assert after is not before and [(a.account, a.weight) for a in after.accounts] == [(CARPET, 5.0), (JANITOR, 4.0)]
    assert after.latest_approved == CARPET and after.sure() is None and after.total_said() == (
        "5 lines (4 posted in JD Edwards, 1 approved here)")  # fmt: skip
    # Kept as proposed the next time: 3 more for that account.
    again = code_from_capture(captured("Brightway Janitorial Ltd.", "Nightly office cleaning", number="INV-2"),
                              reference, store.feedback_rows(), store).coding  # fmt: skip
    assert again.line_items[0].predicted_gl_code == "7340.3313"  # this vendor's own approval, as before
    approve(store, tmp_path, again, [CARPET])
    assert prior_for(store, "Brightway Janitorial Ltd.").accounts[0].weight == 8.0


def test_a_supplier_with_one_line_last_year_is_counted_in_the_singular(store):
    """ "1 line posted in JD Edwards" where the line left for a person said "this supplier's 1 lines" (B-2182)."""
    reference = load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    load_journal(store, monthly(740075, "BRIGHTWAY JANITORIAL LTD.", JANITOR, "{month} janitorial", 1))
    assert prior_for(store, "Brightway Janitorial Ltd.").total_said() == "1 line posted in JD Edwards"
    coding = code_from_capture(captured("Brightway Janitorial Ltd.", "Nightly office cleaning"), reference,
                               store.feedback_rows(), store).coding  # fmt: skip
    assert coding.line_items[0].reasoning_justification == (
        f"Only 1 of this supplier's 1 line posted in JD Edwards went to {JANITOR}: too few to code it alone: "
        "pick the account."
    )


def test_thirty_lines_of_history_are_not_sure_for_a_line_like_one_a_person_coded_elsewhere(store, tmp_path):
    """A line a person coded to another account is evidence about lines like it, which are no longer coded alone;
    a line worded otherwise still is, on the thirty lines of history (B-2252: it was left too)."""
    reference = load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    printed = "BRIGHTWAY JANITORIAL LTD."
    load_journal(store, [*monthly(740075, printed, JANITOR, "{month} janitorial", 12),
                         *monthly(740075, printed, JANITOR, "{month} janitorial", 12, year=2024),
                         *monthly(740075, printed, JANITOR, "{month} janitorial", 6, year=2023)])  # fmt: skip
    coding = code_from_capture(captured("Brightway Janitorial Ltd.", "Steam clean boardroom carpets"), reference,
                               store.feedback_rows(), store).coding  # fmt: skip
    # 30 of 30 lines, but the line names the "Carpet" of another account of the chart (B-2251: it was coded alone).
    assert coding.line_items[0].predicted_gl_code == "UNASSIGNED" and coding.line_items[0].reasoning_justification == (
        f"This supplier's lines usually go to {JANITOR}, but this line reads like Carpet & Window Cleaning "
        f"({CARPET}): check it.")  # fmt: skip
    approve(store, tmp_path, coding, [CARPET])
    prior = prior_for(store, "Brightway Janitorial Ltd.")
    # 2025's 12 lines count 1 each, 2024's 0.5 and 2023's 0.25 (D-251): 19.5 of 24.5 with the correction's 5
    assert prior.accounts[0].account == JANITOR and round(prior.accounts[0].share, 3) == round(19.5 / 24.5, 3)
    assert prior.sure() is None  # of all its lines: 80%, and the last line approved here went elsewhere
    alike = "Steam clean the lobby and stair carpets on two floors"
    assert prior.sure("Day porter service").account == JANITOR and prior.sure(alike) is None
    porter, carpets = code_from_capture(captured("Brightway Janitorial Ltd.", "Day porter service", alike,
                                                 number="INV-2"), reference, store.feedback_rows(),
                                        store).coding.line_items  # fmt: skip
    assert porter.predicted_gl_code == "7340.3307"
    assert porter.reasoning_justification == (
        "30 of this supplier's 31 lines (30 posted in JD Edwards, 1 approved here), recent lines counting more"
    )
    assert carpets.predicted_gl_code == "UNASSIGNED"
    assert [c["account"] for c in carpets.candidates[:2]] == [CARPET, JANITOR]


def test_rank_orders_by_share_and_words_and_says_why_with_the_counts(store):
    reference = load_chart(store)
    _vendor(store, "RAPIDWAY COURIER CANADA LTD.", 3001)
    load_journal(store, [
        *monthly(3001, "RAPIDWAY COURIER CANADA LT", COURIER, "{month} courier charges", 9),
        *monthly(3001, "RAPIDWAY COURIER CANADA LT", f"{MAIN}.7420.4213", "customs courier", 4),
        *monthly(3001, "RAPIDWAY COURIER CANADA LT", JANITOR, "mailroom cleaning", 2),
    ])  # fmt: skip
    prior = prior_for(store, "Rapidway Courier Canada Ltd.")
    plain = rank(prior, "Fuel surcharge", reference)  # no word says anything: the shares
    assert [c.account for c in plain] == [COURIER, f"{MAIN}.7420.4213", JANITOR]
    assert plain[0].reason == "9 of this supplier's 15 lines posted in JD Edwards" and plain[0].source == "supplier"
    assert (plain[0].lines, plain[0].of, round(plain[0].share, 2), plain[0].example) == (
        9,
        15,
        0.6,
        "Sep courier charges",
    )
    customs = rank(prior, "Customs brokerage - entry 77812", reference)
    assert customs[0].account == f"{MAIN}.7420.4213"
    assert customs[0].reason == "4 of this supplier's 15 lines posted in JD Edwards; 4 of its 4 “custom” lines"
    cleaning = rank(prior, "Cleaning of the mailroom", reference)
    assert cleaning[0].account == JANITOR and cleaning[0].reason == (
        "2 of this supplier's 15 lines posted in JD Edwards; 2 of its 2 “cleaning” lines; the word “cleaning” in "
        "the account's name")  # fmt: skip
    named = rank(prior, "Courier", reference)[0]
    assert named.account == COURIER and "the word “courier” in the account's name" in named.reason


def test_a_prior_is_small_and_kept_within_the_caches_bytes(store):
    load_chart(store)
    load_journal(store, [v for n in range(40) for v in monthly(5000 + n, f"SUPPLIER {n:02d} SERVICES", JANITOR,
                                                               "{month} janitorial", 6)])  # fmt: skip
    sizes = [size_of(prior_for(store, f"Supplier {n:02d} Services")) for n in range(40)]
    assert max(sizes) < 8_000  # (the made-up year's 950 suppliers: 4.6 KB each at the median, 5 MB in all)
    assert sp._KEPT.held <= sp._KEPT.most and len(sp._KEPT) >= 40


def test_the_journal_as_a_whole_is_read_once_however_many_priors_fill_the_cache(store, monkeypatch):
    """B-3286: on a large group's journal (2,000,000 lines, 50,000 suppliers) its names (12.6 MB), the words of its
    offices and the journal as a whole for a supplier it does not have are each bigger than the priors' cache, so each
    let the others go as it was kept and every prior asked read the journal again (an invoice opened in 90 s). They
    are kept apart from the priors now: here the priors' cache holds nothing for long, and the journal is read once
    all the same; a word of more suppliers' names than ``NAMED_MOST`` is kept as a word, without their shares."""
    load_chart(store)
    load_journal(store, [v for n in range(14) for v in monthly(6000 + n, f"BRAMBLE SUPPLY {n:02d}", JANITOR,
                                                               "{month} janitorial", 2)])  # fmt: skip
    monkeypatch.setattr(sp._KEPT, "most", 1)
    read = {"names": 0, "remarks": 0}
    names, remarks = store.journal_supplier_names, store.journal_remark_counts

    def counted(what, how):
        def ask():
            read[what] += 1
            return how()

        return ask

    monkeypatch.setattr(store, "journal_supplier_names", counted("names", names))
    monkeypatch.setattr(store, "journal_remark_counts", counted("remarks", remarks))
    for n in range(14):
        assert prior_for(store, f"Bramble Supply {n:02d}").accounts[0].account == JANITOR
    book = prior_for(store, "Thistle Supply").book
    assert prior_for(store, "Bramble Supply 03").accounts[0].account == JANITOR
    assert read == {"names": 1, "remarks": 1}  # (the names; the offices' words and the journal as a whole: one pass)
    assert "supply" in book.crowded and "supply" not in book.named and "supply" in book.by_letter["s"]


# The company server's other process: the backup restored and the right journal loaded there.
_RESTORE_AND_LOAD = """import sys
from pathlib import Path
from ap_coder.core.store import Store
from tests.books import IT, load_journal, monthly
store = Store(Path(sys.argv[1]))
store.restore_state(Path(sys.argv[2]))
load_journal(store, monthly("215", "CLEAN CO", f"{IT}.7510.5107", "{month} phones", 6, year=2026), name="d.csv")
"""


@pytest.mark.parametrize("where", ["here", "another process"])
def test_a_journal_loaded_after_a_restore_is_never_taken_for_the_one_the_restore_took_out(store, where):
    """B-2995: journal A loaded and backed up, the wrong journal C loaded and a supplier coded from it, the backup
    restored and the right journal D loaded: the count of the journal's changes was C's again, so C's account was
    still offered for the supplier (the journal's names and the journal as a whole too), by this process and by every
    one on the company server that had coded it, until a restart. D prints the supplier under another number: only
    the journal's names read again find it."""
    from ap_coder.core.store import Store

    load_chart(store)
    load_journal(store, monthly("100", "CLEAN CO", JANITOR, "{month} janitorial", 3), name="a.csv")
    backup = store.backup_now("manual")
    load_journal(store, monthly("100", "CLEAN CO", f"{FACILITIES}.7340.3313", "{month} carpets", 6, year=2026),
                 name="c.csv")  # fmt: skip
    assert prior_for(store, "CLEAN CO").accounts[0].account == f"{FACILITIES}.7340.3313"
    assert set(prior_for(store, "SPARKLE SUPPLY").book.units_of) == {"7340.3307", "7340.3313"}
    if where == "here":
        store.restore_state(backup)
        load_journal(Store(store.path), monthly("215", "CLEAN CO", f"{books.IT}.7510.5107", "{month} phones", 6,
                                                year=2026), name="d.csv")  # fmt: skip
    else:
        done = subprocess.run([sys.executable, "-c", _RESTORE_AND_LOAD, str(store.path), str(backup)],
                              capture_output=True, text=True, cwd=Path(__file__).resolve().parents[2])  # fmt: skip
        assert done.returncode == 0, done.stderr
    assert store.journal_stamp() == 2  # (the count it was with C)
    for each in (store, Store(store.path)):
        prior = prior_for(each, "CLEAN CO")
        assert [(a.account, round(a.share, 2)) for a in prior.accounts] == [(f"{books.IT}.7510.5107", 0.8),
                                                                            (JANITOR, 0.2)]  # fmt: skip
        assert set(prior_for(each, "SPARKLE SUPPLY").book.units_of) == {"7340.3307", "7510.5107"}


def _line_of(store, reference, vendor, text):
    return code_from_capture(captured(vendor, text), reference, store.feedback_rows(), store).coding.line_items[0]


def test_a_line_that_plainly_says_another_kind_of_thing_is_not_coded_to_the_suppliers_one_account(store):
    """B-2228: a supplier whose every line went to one account had ALL its lines coded there with no one picking,
    a lunch or a box of stationery on a courier's invoice too. The one account still codes a line whose words say
    nothing of any account (the supplier's own: a waybill, a surcharge); a line that reads as a meal, or like the
    name of another account, is left for a person with both accounts offered."""
    reference = load_chart(store)
    _vendor(store, "RAPIDWAY COURIER CANADA LTD.", 3001)
    load_journal(store, monthly(3001, "RAPIDWAY COURIER CANADA LT", COURIER, "{month} courier charges", 12))
    vendor = "Rapidway Courier Canada Ltd."
    for text in ("Ground shipment waybill 77812", "Fuel surcharge", "Courier charges March", "Desk to desk delivery"):
        line = _line_of(store, reference, vendor, text)
        assert f"{line.predicted_cost_center}.{line.predicted_gl_code}" == COURIER, text
        assert line.reasoning_justification.startswith("12 of this supplier's 12 lines posted in JD Edwards")
    lunch = _line_of(store, reference, vendor, "Working lunch for the project kickoff, 12 people")
    assert lunch.predicted_gl_code == "UNASSIGNED" and lunch.candidates[0]["account"] == COURIER
    assert lunch.reasoning_justification == (
        f"This supplier's lines usually go to {COURIER}, but this line reads like a meal: check it.")  # fmt: skip
    paper = _line_of(store, reference, vendor, "Stationery and desk supplies")
    stationery = f"{MAIN}.7410.4107"
    assert paper.predicted_gl_code == "UNASSIGNED"
    assert [c["account"] for c in paper.candidates[:2]] == [COURIER, stationery]
    assert paper.reasoning_justification == (
        f"This supplier's lines usually go to {COURIER}, but this line reads like Stationery & Desk Supplies "
        f"({stationery}): check it.")  # fmt: skip


def test_a_meal_on_the_invoice_of_a_supplier_of_meals_is_coded_to_its_one_account(store):
    """The guard is for another kind of thing: a caterer's lunch is its usual account's, as AP's remarks for it
    say."""
    reference = load_chart(store)
    _vendor(store, "HARVEST TABLE CATERING INC.", 5200)
    load_journal(store, monthly(5200, "HARVEST TABLE CATERING INC", f"{MAIN}.7410.4107", "{month} staff lunch", 12))
    line = _line_of(store, reference, "Harvest Table Catering Inc.", "Sandwich platters - board lunch")
    assert line.predicted_gl_code == "7410.4107"
    assert line.reasoning_justification.startswith("12 of this supplier's 12 lines posted in JD Edwards")


@pytest.mark.parametrize("remark", ["", "{month} 2025", "884501"])
def test_a_suppliers_one_account_with_no_words_in_its_remarks_still_codes_its_lines(store, remark):
    """A journal whose remarks for the supplier's one account are blank, a month or an invoice number gives the
    account no words to compare a line with: coding its next invoice raised a TypeError (one value to ``max``)."""
    reference = load_chart(store)
    _vendor(store, "RAPIDWAY COURIER", 555)
    load_journal(store, monthly(555, "RAPIDWAY COURIER", COURIER, remark, 6))
    line = _line_of(store, reference, "Rapidway Courier", "Courier waybill 77812")
    assert f"{line.predicted_cost_center}.{line.predicted_gl_code}" == COURIER


# --- the made-up company (``chart_company``): what a reviewer of its first day found --------------------------------


def _courier(chart_company):
    """(the name its invoices print, its one account) of the supplier whose eight lines posted in JD Edwards went to one
    account, Courier - Cross Border."""
    supplier = chart_company.invoices["one_line"][0].supplier
    return printed_name(supplier.name), supplier.accounts[0]


def _coded(chart_company, vendor, *texts, number="INV-1"):
    store = chart_company.store
    return code_from_capture(captured(vendor, *texts, number=number), store.reference_data(), store.feedback_rows(),
                             store).coding  # fmt: skip


def _account(line):
    return "" if line.predicted_gl_code == "UNASSIGNED" else f"{line.predicted_cost_center}.{line.predicted_gl_code}"


def test_a_line_that_names_another_account_of_the_chart_is_not_coded_to_the_suppliers_one_account(chart_company):
    """B-2251: a laptop, a hotel, a software subscription, consulting and a pizza on a courier's invoice arrived on
    the courier account with no one picking: a line was compared only with the few accounts already offered for it,
    and with a short list of meal words. A line that names another account of the chart, anywhere in it, is left
    with that account offered next; one whose words name no account is the supplier's own, as before."""
    vendor, courier = _courier(chart_company)
    reads_like = {
        "Dell Latitude 5540 laptop": "Laptops & Desktops",
        "Hotel accommodation 2 nights": "Hotels & Lodging",
        "Annual software subscription renewal": "Software Subscriptions",
        "Consulting services - October": "Management Consulting",
        "Pizza for staff meeting": "",
        "Refreshments for training day": "",
    }
    for line in _coded(chart_company, vendor, *reads_like).line_items:
        name = reads_like[line.description]
        assert _account(line) == "" and line.candidates[0]["account"] == courier, line.description
        if name:
            other = line.candidates[1]
            assert other["name"] == name and line.reasoning_justification == (
                f"This supplier's lines usually go to {courier}, but this line reads like {name} "
                f"({other['account']}): check it.")  # fmt: skip
        else:
            assert line.reasoning_justification == (
                f"This supplier's lines usually go to {courier}, but this line reads like a meal: check it."
            )
    # No account of this chart is named for a chair, interest or a golf tournament, and "ground" and "fuel" alone are
    # not "Ground Transport" or "Fleet Fuel": nothing says these are not the courier's, and they are coded.
    own = ("Courier service downtown", "Ground shipment waybill 77812", "Fuel surcharge", "Golf tournament tickets",
           "Ergonomic office chair", "Late payment interest")  # fmt: skip
    for line in _coded(chart_company, vendor, *own, number="INV-2").line_items:
        assert _account(line) == courier, line.description
        assert line.reasoning_justification.startswith("8 of this supplier's 8 lines posted in JD Edwards")


def test_a_line_alike_to_nothing_of_the_suppliers_account_and_to_another_accounts_name_is_left(chart_company):
    """B-2370: an insurance premium, a desk and a software licence on the courier's invoice were coded alone to its
    one account, with no finding: none of them says every word of another account's name, nor is half alike to one.
    A line alike to nothing known of the supplier's account that says a word of another offered account's name the
    supplier's has not, and is that alike to it, is left for a person with that account first."""
    vendor, courier = _courier(chart_company)
    kinds = {"Insurance premium - cargo policy": "Insurance", "Office furniture - desk": "Furniture",
             "Software licence renewal": "Software"}  # fmt: skip
    for line in _coded(chart_company, vendor, *kinds).line_items:
        assert _account(line) == "", line.description
        first = line.candidates[0]
        assert kinds[line.description] in first["name"], line.description
        assert courier in [c["account"] for c in line.candidates[1:4]], line.description
        assert line.reasoning_justification == (
            f"This supplier's lines usually go to {courier}, but this line reads like {first['name']} "
            f"({first['account']}): check it.")  # fmt: skip


def test_a_line_that_names_another_business_unit_is_not_coded_alone_to_the_suppliers_unit(chart_company):
    """B-2371: a supplier's lines all went to one account string, and a line naming another business unit that has
    the account, by its name or its number, or an invoice addressed to that unit, was still coded alone to the usual
    unit: what a line names was read only for lines left for a person. Such a line is left, that unit's account
    first; a line that names the usual unit, or none, is coded."""
    store = chart_company.store
    reference = store.reference_data()
    pairs = reference.pairs

    def another_unit(row):  # (the supplier's one account, another unit its name names that has the account)
        sure = prior_for(store, row).sure()
        unit, code = split_account(sure.account) if sure else ("", "")
        named = [bu for bu in pairs.bus_of(code) if bu != unit and bu in sp.units_named(reference, pairs.name_of(bu))]
        return (sure.account, named[0]) if named else None

    vendor, (usual, other) = next(
        (r["display_name"], found) for r in store.master_vendors() if (found := another_unit(r))
    )
    unit, code = split_account(usual)
    named, plain = f"{other}.{code}", prior_for(store, vendor).accounts[0].remarks[0].example
    texts = (f"{plain} - {pairs.name_of(other)}", f"{plain} cost centre {int(other)}")
    for line in _coded(chart_company, vendor, *texts).line_items:
        assert _account(line) == "" and line.candidates[0]["account"] == named, line.description
        assert line.reasoning_justification == (
            f"This supplier's lines usually go to {usual}, but the line names the business unit "
            f"{pairs.name_of(other)}: check it.")  # fmt: skip
    text = f"{vendor}\nShip to: Maple Ridge Holdings Ltd.\nAttn: {pairs.name_of(other)}\n410 Elm Street\n"
    read = captured(vendor, plain, f"{plain} cost centre {int(unit)}")
    addressed, own = code_from_capture(read, reference, store.feedback_rows(), store, text=text).coding.line_items
    assert _account(addressed) == "" and addressed.candidates[0]["account"] == named
    assert addressed.reasoning_justification == (
        f"This supplier's lines usually go to {usual}, but the invoice's ship-to, attention or job names the business "
        f"unit {pairs.name_of(other)}: check it.")  # fmt: skip
    assert _account(own) == usual  # (the line names the usual unit: the invoice's address is not read for it)
    assert _account(_coded(chart_company, vendor, plain).line_items[0]) == usual


def test_a_business_unit_whose_every_word_other_units_names_have_is_named_by_its_whole_name(store, monkeypatch):
    """B-2372: "Finance & Accounting" where four units are a Finance & Accounting (98 of the made-up year's 124 units
    are so) was never named by a line: only the words of a unit's name that few units' names have were read. A line
    with every word of such a unit's name names it, so a line of a supplier sure of one unit is not coded alone
    there; a unit whose whole name is part of another's named on the line is not named."""
    regions = {"0031061030": "Finance & Accounting", "0031061032": "Prairie Finance & Accounting",
               "0031061034": "Coastal Finance & Accounting", "0031061036": "Northern Finance & Accounting"}  # fmt: skip
    for code, name in regions.items():
        monkeypatch.setitem(books.UNITS, code, (name, "ACT"))
    monkeypatch.setitem(books.ACCOUNTS, "7420.4207", ("Courier - Domestic", (MAIN, FACILITIES, *regions)))
    reference = load_chart(store)
    assert sp.units_named(reference, "Courier charges - Finance & Accounting") == {"0031061030": 2}
    assert sp.units_named(reference, "Courier charges - Prairie Finance & Accounting") == {"0031061032": 1}
    _vendor(store, "RAPIDWAY COURIER CANADA LTD.", 3001)
    load_journal(store, monthly(3001, "RAPIDWAY COURIER CANADA LT", COURIER, "{month} courier charges", 12))
    line = _line_of(store, reference, "Rapidway Courier Canada Ltd.", "Courier charges - Finance & Accounting")
    assert line.predicted_gl_code == "UNASSIGNED" and line.candidates[0]["account"] == "0031061030.7420.4207"


def test_a_line_coded_by_hand_to_another_account_says_nothing_of_the_suppliers_ordinary_lines(chart_company, tmp_path):
    """B-2252: one lunch approved to Meals on the courier's invoice, and every later line of the supplier arrived
    empty ("69% / 31%: pick the account"), "Courier service airport" too: a person's pick weighs 5. It is evidence
    about lines like it: the courier lines are coded alone again, and the next lunch is not."""
    vendor, courier = _courier(chart_company)
    meals = next(a for a in chart_company.truth.suggestable() if a.description == "Meals - Travel").string
    lunch = "Working lunch for the project kickoff, 12 people"
    first = _coded(chart_company, vendor, "Courier service downtown", lunch)
    approve(chart_company.store, tmp_path, first, [courier, meals])
    prior = prior_for(chart_company.store, vendor)
    assert prior.shares() == "69% / 31%" and prior.sure() is None  # of all its lines, as before
    board = "Working lunch with the board, quarterly review"
    assert prior.sure("Courier service airport").account == courier and prior.sure(board) is None
    later = _coded(chart_company, vendor, "Courier service airport", "Ground shipment waybill 77812", board,
                   "Working lunch", "Team dinner", number="INV-2").line_items  # fmt: skip
    assert [_account(line) for line in later] == [courier, courier, "", meals, ""]
    assert later[0].reasoning_justification.startswith(
        "9 of this supplier's 10 lines (8 posted in JD Edwards, 2 approved here)"
    )
    # A lunch like the one approved: the supplier's two accounts, and the shares say why no one is sure.
    assert [c["account"] for c in later[2].candidates[:2]] == [meals, courier]
    assert later[2].reasoning_justification == (
        "This supplier's 10 lines (8 posted in JD Edwards, 2 approved here) went to 2 accounts: 69% / 31%: "
        "pick the account."
    )
    assert later[3].reasoning_justification.startswith("coded this way 1 time for similar lines from this vendor")
    # A meal worded otherwise: left as a meal, the meals account this supplier's lunch went to offered next.
    assert [c["account"] for c in later[4].candidates[:2]] == [courier, meals]
    assert later[4].reasoning_justification == (
        f"This supplier's lines usually go to {courier}, but this line reads like a meal: check it."
    )


def test_the_business_unit_a_line_names_puts_the_suppliers_account_on_it_first(chart_company):
    """B-2253: each line of the fifteen-line invoice names its business unit ("Smartphone device balance - IT - Data
    Centre"), and every line was offered the same five accounts in the same order, the one AP keys first on 1 line
    of 15 and among the five on 7. The supplier's account on the unit named is now first; no line is coded by it."""
    invoice, invoice_id = chart_company.invoices["fifteen_lines"]
    lines = chart_company.store.get_invoice(invoice_id)["ai_output"]["line_items"]
    keyed = [line.parts[0].account for line in invoice.lines]
    assert [line["candidates"][0]["account"] for line in lines] == keyed
    assert all(line["predicted_gl_code"] == "UNASSIGNED" for line in lines)
    unit = chart_company.store.reference_data().pairs.name_of(lines[0]["candidates"][0]["business_unit"])
    assert lines[0]["description"].endswith(f" - {unit}")
    assert lines[0]["candidates"][0]["reason"].startswith(f"the line names the business unit {unit}; ")


# --- the supplier billed to thirteen business units, and a supplier never seen (D-226) ----------------------------

NEW_SUPPLIER = "A new supplier: not in the past invoice coding: pick the account."


def _windrow(chart_company):
    """(the name its invoices print, its accounts) of the supplier of the fifteen-line invoice: one object.subsidiary
    on thirteen business units."""
    supplier = chart_company.invoices["fifteen_lines"][0].supplier
    return printed_name(supplier.name), list(supplier.accounts)


def _unit_name(chart_company, account):
    return chart_company.store.reference_data().pairs.name_of(split_account(account)[0])


def _named_by_name(chart_company, accounts):
    """The accounts whose business unit's name names that unit (``units_named``)."""
    reference = chart_company.store.reference_data()
    return [a for a in accounts if split_account(a)[0] in sp.units_named(reference, _unit_name(chart_company, a))]


def test_a_line_left_keeps_every_business_unit_the_supplier_used_its_account_on(chart_company):
    """B-2335: a line of the telephone supplier that names no business unit kept five of its thirteen accounts: a
    person keying another unit found it in no list of the line. It keeps all thirteen; still none is coded."""
    vendor, accounts = _windrow(chart_company)
    line = _coded(chart_company, vendor, "Smartphone device balance").line_items[0]
    assert _account(line) == "" and line.decided_by == {}
    assert sorted(c["account"] for c in line.candidates) == sorted(accounts)
    assert line.candidates[0]["account"] == prior_for(chart_company.store, vendor).accounts[0].account


def test_a_line_that_prints_a_business_units_number_puts_the_suppliers_account_on_it_first(chart_company):
    """B-2336: "Smartphone device balance - cost centre 21061016" (the unit's number, its leading zeros aside) was
    offered the most used unit's account first: only a unit's name was read. Its number names it too."""
    vendor, accounts = _windrow(chart_company)
    for account in (accounts[-1], accounts[-2]):
        unit = split_account(account)[0]
        line = _coded(chart_company, vendor, f"Smartphone device balance - cost centre {unit.lstrip('0')}")
        first = line.line_items[0].candidates[0]
        assert _account(line.line_items[0]) == "" and first["account"] == account
        assert first["reason"].startswith(f"the line names the business unit {_unit_name(chart_company, account)}; ")
    # A quantity is no unit's number.
    line = _coded(chart_company, vendor, "Wireless voice & data plan - 24 subscribers").line_items[0]
    assert not line.candidates[0]["reason"].startswith("the line names")


def test_the_invoices_ship_to_or_attention_line_puts_the_suppliers_account_on_the_unit_it_names_first(chart_company):
    """B-2337: an invoice printed "Ship to: ... Attn: <a department>", and each line that names no unit was offered
    the most used unit's account first. A line that names none goes by what the invoice is addressed to; a line
    that names its own unit keeps it; the bill-to (AP's own address) names nothing."""
    store = chart_company.store
    vendor, accounts = _windrow(chart_company)
    attention, own = _named_by_name(chart_company, accounts[1:])[:2]
    text = (
        f"{vendor}\nBill to: Maple Ridge Holdings Ltd.\nAttn: Accounts Payable\n410 Elm Street\n"
        f"Ship to: Maple Ridge Holdings Ltd.\nAttn: {_unit_name(chart_company, attention)}\n410 Elm Street\n"
    )
    read = captured(
        vendor, "Smartphone device balance", f"Roaming and airtime usage - {_unit_name(chart_company, own)}"
    )
    coding = code_from_capture(read, store.reference_data(), store.feedback_rows(), store, text=text).coding
    first, second = coding.line_items
    assert (_account(first), _account(second)) == ("", "")
    assert first.candidates[0]["account"] == attention and first.candidates[0]["reason"].startswith(
        f"the invoice's ship-to, attention or job names the business unit {_unit_name(chart_company, attention)}; "
    )
    assert second.candidates[0]["account"] == own
    assert addressed_to(text) == (f"Ship to: Maple Ridge Holdings Ltd.\nAttn: {_unit_name(chart_company, attention)}"
                                  "\n410 Elm Street")  # fmt: skip


def test_an_office_only_one_units_remarks_name_puts_the_suppliers_account_on_that_unit_first(chart_company):
    """B-2338: AP ends a remark with the office a purchase is for ("cell phones 77 Kingfisher"), and the supplier's
    lines for that office all went to one business unit, yet a line printing the office was offered the most used
    unit's account first. A word only one unit's remarks have, which the journal writes with every kind of purchase
    (an office, not a thing), names that unit; a word of what was bought does not."""
    store = chart_company.store
    vendor, accounts = _windrow(chart_company)
    office = accounts[-1]
    number, printed = store.find_vendor(vendor)["erp_id"], vendor.upper()[:26]
    others = [a.string for a in chart_company.truth.suggestable()][:8]
    load_journal(store, [
        (number, printed, dt.date(2025, 11, 3), [(office, 80, "cell phones 77 Kingfisher")]),
        (number, printed, dt.date(2025, 12, 3), [(office, 80, "cell phones 77 Kingfisher")]),
        (98815, "TERN OFFICE SERVICES", dt.date(2025, 12, 5), [(a, 10, "misc purchase 77 Kingfisher") for a in others]),
    ], name="more.csv")  # fmt: skip
    prior = prior_for(store, store.find_vendor(vendor))
    assert prior.unit_words.get("kingfisher") == split_account(office)[0] and "phone" not in prior.unit_words
    line = _coded(chart_company, vendor, "Smartphone device balance - 77 Kingfisher").line_items[0]
    assert _account(line) == "" and line.candidates[0]["account"] == office
    assert line.candidates[0]["reason"].startswith(
        f"the line says “kingfisher”, as AP's remarks for this supplier's lines on {_unit_name(chart_company, office)} "
        "alone did; "
    )


def test_a_new_suppliers_line_is_offered_the_accounts_the_journal_has_for_its_words_and_its_name(chart_company):
    """B-2339: a supplier in neither the supplier master nor last year's journal was offered only the accounts whose
    name has a word of the line: Courier - Domestic for "Customs courier - entry 4471", though the department's
    remarks say "customs courier" of Courier - Cross Border, and nothing for "Ground shipment waybill" from a
    courier, though the suppliers named "Courier" all went to postage and courier. Its lines are offered what the
    journal as a whole has for their words and for the vendor's name, saying so; none is coded."""
    store = chart_company.store
    _, cross_border = _courier(chart_company)
    domestic = f"{split_account(cross_border)[0]}.7420.4207"
    load_journal(store, [(98825, "NORTHGATE COURIER LTD.", dt.date(2025, 12, 1), [(domestic, 40, "waybills")]),
                         (98825, "NORTHGATE COURIER LTD.", dt.date(2025, 12, 8), [(domestic, 40, "waybills")])],
                 name="couriers.csv")  # fmt: skip
    lines = _coded(chart_company, "Blue Heron Courier Inc.", "Customs courier - entry 4471",
                   "Ground shipment waybill 77812", "Zeta quota x 3 - annual",
                   "SaaS seats x 3 - annual").line_items  # fmt: skip
    assert [_account(line) for line in lines] == ["", "", "", ""]
    assert all(line.reasoning_justification == NEW_SUPPLIER and not line.decided_by for line in lines)
    customs, ground, quota, saas = lines
    assert customs.candidates[0]["account"] == cross_border and customs.candidates[0]["source"] == "others"
    assert customs.candidates[0]["reason"].startswith("AP wrote “")
    assert {c["account"] for c in ground.candidates[:2]} == {cross_border, domestic}
    assert "suppliers named “courier” had lines on it in JD Edwards" in ground.candidates[0]["reason"]
    # Near no remark and no account's name: what suppliers named alike went to, by the name alone.
    assert {c["account"] for c in quota.candidates} == {cross_border, domestic}
    assert all(c["reason"].startswith("1 of the 2 suppliers named “courier”") for c in quota.candidates)
    # A line that reads as another kind of purchase: the accounts of that kind too, the likeliest first (B-3902).
    assert saas.candidates[0]["name"] == "Software Subscriptions"
    assert {c["account"] for c in saas.candidates} > {cross_border, domestic}


# --- Recent lines count more (D-251) ----------------------------------------------------------------------------


def test_a_journal_line_counts_less_each_year_older_than_the_latest_g_l_date():
    """Within 12 months of the latest G/L date of the journals loaded: 1; then half as much a year, never 0; a line
    whose date could not be read counts in full (``sp.age_weight``)."""
    latest = "2025-06-15"
    assert [sp.age_weight(day, latest) for day in ("2025-06-15", "2024-06-16", "2024-06-15", "2023-06-16",
                                                   "2023-06-15", "2015-01-01", "")] == [
        1.0, 1.0, 0.5, 0.5, 0.25, 0.5**10, 1.0]  # fmt: skip
    assert sp.age_weight("1990-01-01", latest) > 0 and sp.age_weight("2025-01-01", "") == 1.0


def test_a_supplier_recoded_in_the_newest_year_gets_its_new_account_while_older_lines_outnumber_it(store):
    """Twelve lines of 2023 to the janitorial account, six of 2025 to the carpet one: the carpet account is offered
    first, and the reason says recent lines count more (its 6 of 18 lines are fewer than the other's 12)."""
    reference = load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    printed = "BRIGHTWAY JANITORIAL LTD."
    load_journal(store, [*monthly(740075, printed, JANITOR, "{month} cleaning", 12, year=2023),
                         *monthly(740075, printed, CARPET, "{month} cleaning", 6, year=2025)])  # fmt: skip
    prior = prior_for(store, "Brightway Janitorial Ltd.")
    assert [(a.account, a.lines, a.weight) for a in prior.accounts] == [(CARPET, 6, 6.0), (JANITOR, 12, 4.5)]
    first = rank(prior, "Monthly cleaning", reference)[0]
    assert first.account == CARPET and first.reason.startswith(
        "6 of this supplier's 18 lines posted in JD Edwards, recent lines counting more;")  # fmt: skip
    assert prior.sure() is None  # 57% of the weight: a person picks
    coding = code_from_capture(captured("Brightway Janitorial Ltd.", "Monthly cleaning"), reference,
                               store.feedback_rows(), store).coding  # fmt: skip
    assert coding.line_items[0].reasoning_justification.startswith(
        "This supplier's 18 lines posted in JD Edwards went to 2 accounts: 57% / 43%, recent lines counting more"
    )


def test_a_supplier_recoded_long_after_its_old_lines_is_coded_to_its_new_account_saying_why(store):
    """Six lines of 2020 to one account, six of 2025 to another: 97% of the weight, coded with no one picking, and
    the line's why says the counts are of recent lines more."""
    from ap_coder.web.account_lines import why_words

    reference = load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    printed = "BRIGHTWAY JANITORIAL LTD."
    load_journal(store, [*monthly(740075, printed, JANITOR, "{month} cleaning", 6, year=2020),
                         *monthly(740075, printed, CARPET, "{month} cleaning", 6, year=2025)])  # fmt: skip
    line = code_from_capture(captured("Brightway Janitorial Ltd.", "Monthly cleaning"), reference,
                             store.feedback_rows(), store).coding.line_items[0]  # fmt: skip
    assert line.predicted_gl_code == "7340.3313"
    assert why_words(line.decided_by) == "this supplier's usual account: 6 of 12 past lines, recent lines counting more"


def test_a_supplier_seen_only_three_years_before_the_latest_date_still_gets_its_account(store):
    reference = load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    load_journal(
        store,
        [
            *monthly(740075, "BRIGHTWAY JANITORIAL LTD.", JANITOR, "{month} janitorial", 9, year=2022),
            *monthly(3001, "RAPIDWAY COURIER CANADA LT", COURIER, "{month} courier", 12, year=2025),
        ],
    )
    prior = prior_for(store, "Brightway Janitorial Ltd.")
    assert prior.sure().account == JANITOR and prior.accounts[0].share == 1.0
    line = code_from_capture(captured("Brightway Janitorial Ltd.", "Nightly office cleaning"), reference,
                             store.feedback_rows(), store).coding.line_items[0]  # fmt: skip
    assert line.predicted_gl_code == "7340.3307"
    assert line.reasoning_justification.startswith("9 of this supplier's 9 lines posted in JD Edwards;")  # no note


def test_two_accounts_of_the_same_weight_put_the_one_used_last_first(store):
    """Two lines of a year before the latest date (0.5 each) weigh as one of the latest year: the latest first."""
    load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    printed = "BRIGHTWAY JANITORIAL LTD."
    load_journal(store, [(740075, printed, dt.date(2024, 1, 15), [(JANITOR, 100, "cleaning")]),
                         (740075, printed, dt.date(2024, 1, 14), [(JANITOR, 100, "cleaning")]),
                         (740075, printed, dt.date(2025, 1, 15), [(CARPET, 100, "cleaning")])])  # fmt: skip
    prior = prior_for(store, "Brightway Janitorial Ltd.")
    assert [(a.account, a.weight) for a in prior.accounts] == [(CARPET, 1.0), (JANITOR, 1.0)]


def test_an_approval_here_counts_as_much_against_a_line_of_the_latest_year_and_more_against_older_ones(store, tmp_path):
    reference = load_chart(store)
    _vendor(store, "BRIGHTWAY JANITORIAL LTD.", 740075)
    printed = "BRIGHTWAY JANITORIAL LTD."
    load_journal(store, [*monthly(740075, printed, JANITOR, "{month} janitorial", 4, year=2023),
                         *monthly(740075, printed, JANITOR, "{month} janitorial", 4, year=2025)])  # fmt: skip
    coding = code_from_capture(captured("Brightway Janitorial Ltd.", "Nightly office cleaning"), reference,
                               store.feedback_rows(), store).coding  # fmt: skip
    approve(store, tmp_path, coding, [CARPET])
    after = prior_for(store, "Brightway Janitorial Ltd.")
    assert [(a.account, a.weight) for a in after.accounts] == [(CARPET, 5.0), (JANITOR, 4.0 + 4 * 0.25)]


# --- A voucher voided cancels out (D-258) -------------------------------------------------------------------------

BRIGHTWAY = "BRIGHTWAY JANITORIAL LTD."


def _miscoded(day, amount=250, remark="Oct cleaning"):
    return (740075, BRIGHTWAY, day, [(CARPET, amount, remark)])


def test_a_voucher_voided_and_its_void_count_for_nothing_toward_the_suppliers_accounts(store):
    """B-2632: a voucher coded to the carpet account, voided in JD Edwards, counted as two lines of it."""
    load_chart(store)
    _vendor(store, BRIGHTWAY, 740075)
    load_journal(store, [*monthly(740075, BRIGHTWAY, JANITOR, "{month} cleaning", 9),
                         _miscoded(dt.date(2025, 10, 2)), _miscoded(dt.date(2025, 10, 9), -250)])  # fmt: skip
    prior = prior_for(store, "Brightway Janitorial Ltd.")
    assert [(a.account, a.lines) for a in prior.accounts] == [(JANITOR, 9)] and prior.vouchers == 9
    assert prior.sure().account == JANITOR


def test_a_void_loaded_in_a_later_file_cancels_the_voucher_of_an_earlier_one(store):
    load_chart(store)
    _vendor(store, BRIGHTWAY, 740075)
    load_journal(store, [*monthly(740075, BRIGHTWAY, JANITOR, "{month} cleaning", 9), _miscoded(dt.date(2025, 10, 2))])
    assert [a.account for a in prior_for(store, "Brightway Janitorial Ltd.").accounts] == [JANITOR, CARPET]
    load_journal(store, [_miscoded(dt.date(2025, 11, 3), -250)], name="november.csv")
    assert [a.account for a in prior_for(store, "Brightway Janitorial Ltd.").accounts] == [JANITOR]


def test_a_credit_that_reverses_no_earlier_line_counts_as_before(store):
    """Another amount, another remark, or no line before it to reverse: a credit, kept as it was."""
    load_chart(store)
    _vendor(store, BRIGHTWAY, 740075)
    load_journal(
        store,
        [
            _miscoded(dt.date(2025, 3, 1), -250),
            _miscoded(dt.date(2025, 10, 2)),
            _miscoded(dt.date(2025, 10, 9), -40),
            _miscoded(dt.date(2025, 10, 10), -250, "credit"),
        ],
    )
    assert [(a.account, a.lines) for a in prior_for(store, "Brightway Janitorial Ltd.").accounts] == [(CARPET, 4)]


def test_two_voids_of_three_identical_lines_leave_one(store):
    load_chart(store)
    _vendor(store, BRIGHTWAY, 740075)
    days = [dt.date(2025, 10, d) for d in (1, 2, 3, 6, 7)]
    load_journal(store, [_miscoded(days[0]), _miscoded(days[1]), _miscoded(days[2]), _miscoded(days[3], -250),
                         _miscoded(days[4], -250)])  # fmt: skip
    prior = prior_for(store, "Brightway Janitorial Ltd.")
    assert [(a.account, a.lines, a.last_date) for a in prior.accounts] == [(CARPET, 1, "2025-10-01")]


# --- The companies in the pilot -------------------------------------------------------------------------------------


def test_the_past_coding_of_a_company_outside_the_pilot_is_kept_but_never_learned(store):
    """D-351: the past coding of every company is kept (D-266: what decides an invoice's company reads it), but with
    companies in the pilot named, a voucher of another company (one the pull should have left out) taught the
    supplier's accounts and shares, and the journal's remarks a new supplier is offered from. Only the pilot's
    companies' vouchers, and those with no company, are learned from; the prior follows the setting at once."""
    from dataclasses import replace

    from ap_coder.erp import journal as jr
    from ap_coder.ops import journal_cmd

    load_chart(store)
    _vendor(store, BRIGHTWAY, 740075)
    head = ["Document Number", "Doc Type", "Doc Co", "G/L Date", "Account Number", "Amount", "Remark",
            "Supplier Number", "Supplier Name"]  # fmt: skip
    rows = [[6000 + n, "PV", "310", f"2025-0{n + 1}-15", JANITOR, 100.0, "cleaning", 740075, BRIGHTWAY]
            for n in range(3)]  # fmt: skip
    rows += [[7000 + n, "PV", "00999", f"2025-0{n + 1}-20", CARPET, 100.0, "carpets", 740075, BRIGHTWAY]
             for n in range(5)]  # fmt: skip
    rows += [[8000, "PV", "", "2025-07-01", COURIER, 100.0, "parcels", 740075, BRIGHTWAY]]
    state, said = journal_cmd.load(store, jr.sheet_csv([head, *rows]), "gl.csv", trade=[], intercompany=[], tax=[])
    assert state == journal_cmd.DONE, said

    def learned():
        prior = prior_for(store, "Brightway Janitorial Ltd.")
        return [(a.account, a.lines) for a in prior.accounts]

    assert learned() == [(CARPET, 5), (JANITOR, 3), (COURIER, 1)]
    store.save_chart_settings(replace(store.chart_settings(), pilot=("00310",)))
    assert learned() == [(JANITOR, 3), (COURIER, 1)]
    remarks = {r["remark"] for r in store.journal_remarks()}
    assert remarks == {"cleaning", "parcels"} and len(store.journal_vouchers()) == 9
    assert store.supplier_companies("", "740075") == {"00310", "00999"}  # (the company decision reads every one)


def _book_said(book):
    """What a ``Book`` answers with, field by field (its index compared by what it holds)."""
    index = book.index
    return (index.entries, index.accounts, index.by_word, index.weight, book.lines, book.suppliers, book.examples,
            book.named, book.by_letter, book.units_of, book.crowded)  # fmt: skip


def _journal_reads(store, monkeypatch) -> dict[str, int]:
    read = {"names": 0, "remarks": 0}
    names, remarks = store.journal_supplier_names, store.journal_remark_counts

    def counted(what, how):
        def ask():
            read[what] += 1
            return how()

        return ask

    monkeypatch.setattr(store, "journal_supplier_names", counted("names", names))
    monkeypatch.setattr(store, "journal_remark_counts", counted("remarks", remarks))
    return read


def _fresh_process():
    sp._KEPT.clear()
    sp._WHOLE.clear()
    sp._BOOK.clear()
    sp._MADE.clear()


def test_what_is_learned_of_the_journal_as_a_whole_is_kept_and_a_new_process_reads_it_back(store, monkeypatch):
    """What the supplier prior reads of the journal as a whole (its names, its offices' words, its latest date, the
    journal as a whole for a supplier it does not have) is worked out once the past coding is loaded and kept in the
    database under the journal's stamp: a new process reads it back, the journal never read again (a large group's
    first invoice waited 16 to 116 s for it), and its answers are those worked out from the journal. Another journal
    loaded since moves the stamp: what was kept is never used, it is worked out again and kept (B-3306)."""
    load_chart(store)
    vouchers = [v for n in range(6) for v in monthly(6100 + n, f"BRAMBLE SUPPLY {n:02d}", JANITOR,
                                                     "{month} janitorial 410 Elm", 3)]  # fmt: skip
    load_journal(store, vouchers + monthly(6200, "COPPERLINE COURIER", COURIER, "courier charges", 4))
    _fresh_process()
    live = prior_for(store, "Bramble Supply 02")
    book = prior_for(store, "Thistle Paving").book
    assert live.accounts[0].account == JANITOR and book.index.entries
    assert sp.learn(store) is False  # (worked out and kept as it was asked)
    stamp = sp._stamp_text(store.prior_stamp("")[:3])
    assert store.learned_stamps() == dict.fromkeys((sp.NAMES, sp.OFFICES, sp.LATEST, sp.BOOK), stamp)
    _fresh_process()
    read = _journal_reads(store, monkeypatch)
    again = prior_for(store, "Bramble Supply 02")
    assert again == live and _book_said(prior_for(store, "Thistle Paving").book) == _book_said(book)
    assert prior_for(store, "Copperline Courier").accounts[0].account == COURIER
    assert read == {"names": 0, "remarks": 0}
    monkeypatch.undo()
    load_journal(store, monthly(6300, "THISTLE PAVING", CARPET, "{month} carpets", 5), name="more.csv")
    _fresh_process()
    read = _journal_reads(store, monkeypatch)
    assert prior_for(store, "Thistle Paving").accounts[0].account == CARPET
    assert read == {"names": 1, "remarks": 1}
    assert set(store.learned_stamps().values()) == {sp._stamp_text(store.prior_stamp("")[:3])} != {stamp}


def test_what_is_kept_of_the_journal_as_a_whole_is_worked_out_again_once_by_each_new_build(store, monkeypatch,
                                                                                          tmp_path):  # fmt: skip
    """What is kept of the journal as a whole was stamped by its form, the journal's stamp and nothing of the app: an
    update that changed how it is worked out without raising ``LEARNED_FORM`` read the old one back until the journal
    next changed. The app's build (ap_coder/BUILD, as a ZIP or the offline bundle fills it in) is now part of the
    stamp, so each new build works it out again once; a checkout without a build stamp keeps the stamp as it was
    (B-3326)."""
    from ap_coder.core import paths

    load_chart(store)
    load_journal(store, monthly(6500, "HAWTHORN JANITORIAL", JANITOR, "{month} janitorial 77 Birch", 4))
    journal_stamp = store.prior_stamp("")[:3]
    assert sp._stamp_text(journal_stamp) == json.dumps([sp.LEARNED_FORM, *journal_stamp])  # (no build stamp here)
    sp.learn(store)
    assert sp.learn(store) is False

    def built(commit: str) -> None:
        (tmp_path / commit / "ap_coder").mkdir(parents=True)
        (tmp_path / commit / "ap_coder" / "BUILD").write_text(f"{commit} 2026-11-30T09:15:00-05:00\n", encoding="utf-8")
        monkeypatch.setattr(paths, "PROJECT_DIR", tmp_path / commit)
        sp._build.cache_clear()  # (read once a process)

    built("4c1d2e7")
    _fresh_process()
    assert sp.learn(store) is True and sp.learn(store) is False  # (the new build: once)
    assert set(store.learned_stamps().values()) == {json.dumps([sp.LEARNED_FORM, *journal_stamp, "4c1d2e7"])}
    built("9e8f701")
    assert sp.learn(store) is True and sp.learn(store) is False
    monkeypatch.undo()
    sp._build.cache_clear()


def test_a_first_look_while_a_load_holds_the_write_lock_works_the_journal_out_once(store, monkeypatch):
    """While a load holds the database's write lock, what is worked out of the journal as a whole can't be kept: the
    first look worked the whole journal out again for each part it asked (its names, its offices' words, its latest
    date, the journal as a whole for a supplier it does not have), four times. It is worked out once and shared by the
    parts that look asks; once the lock is let go it is kept as before (B-3327)."""
    import sqlite3

    load_chart(store)
    load_journal(store, monthly(6600, "BIRCHWOOD SUPPLY", JANITOR, "{month} janitorial 12 Cedar", 4))
    _fresh_process()
    load = sqlite3.connect(store.path)  # (a load: the write lock held)
    load.execute("BEGIN IMMEDIATE")
    try:
        read = _journal_reads(store, monkeypatch)
        assert prior_for(store, "Birchwood Supply").accounts[0].account == JANITOR
        assert prior_for(store, "Gorsefield Paving").book.index.entries
        assert read == {"names": 1, "remarks": 1}, read
        assert not store.learned_stamps()
    finally:
        load.rollback()
        load.close()
    monkeypatch.undo()
    _fresh_process()
    read = _journal_reads(store, monkeypatch)
    assert prior_for(store, "Birchwood Supply").accounts[0].account == JANITOR
    assert read == {"names": 1, "remarks": 1} and len(store.learned_stamps()) == 4


def test_a_big_journals_book_and_its_names_are_kept_side_by_side(store, monkeypatch):
    """B-4251: the journal as a whole for a supplier it does not have (its book) passes the bytes the names and offices
    are kept within once the journal is big (200,000 lines: 54 MB): each let the other go, so all four were read back
    from the database for every invoice of a supplier the journal does not have. The book is kept apart; another
    journal loaded is read at once."""
    load_chart(store)
    load_journal(store, monthly(6400, "LARKSPUR SUPPLY", JANITOR, "{month} janitorial", 4))
    _fresh_process()
    size = sp._WHOLE.size
    monkeypatch.setattr(sp._WHOLE, "size", lambda kept: sp._WHOLE.most + 1 if isinstance(kept[1], sp.Book)
                        else size(kept))  # fmt: skip
    asked, whole = [], sp._whole
    monkeypatch.setattr(sp, "_whole", lambda s, stamp, what: asked.append(what) or whole(s, stamp, what))
    assert prior_for(store, "Fernhill Paving").book.index.entries
    assert sorted(asked) == sorted([sp.NAMES, sp.OFFICES, sp.LATEST, sp.BOOK])
    asked.clear()
    assert prior_for(store, "Thistle Paving").book.index.entries
    assert prior_for(store, "Copperline Courier").book.index.entries
    assert asked == []
    load_journal(store, monthly(6500, "THISTLE PAVING", CARPET, "{month} carpets", 5), name="more.csv")
    asked.clear()
    assert prior_for(store, "Copperline Courier").book.suppliers and prior_for(store, "Thistle Paving").accounts
    assert sorted(asked) == sorted([sp.NAMES, sp.OFFICES, sp.LATEST, sp.BOOK])


def test_what_the_caches_let_go_of_the_journal_as_a_whole_is_read_back_not_worked_out_again(store, monkeypatch):
    """A real journal's remarks vary far more than the made-up one's: its book and names pass the caches' bytes, so
    each let the other go and every invoice of a supplier the journal does not have read the whole journal again (104
    to 116 s). With nothing kept by the caches at all, the journal is read once: what they let go is read back from
    the database. And a supplier asked by name no longer works out the key of each of the journal's names cut at 26
    characters (50,000 of them: a second for each supplier asked): each is kept with the name (B-3308)."""
    load_chart(store)
    names = [f"LARKSPUR CONTRACTING SUPPLY {n:02d}" for n in range(10)]  # (cut at 26 characters in the journal)
    load_journal(store, [v for n, name in enumerate(names)
                         for v in monthly(6400 + n, name, JANITOR, f"{{month}} janitorial lot {n}", 2)])  # fmt: skip
    _fresh_process()
    monkeypatch.setattr(sp._KEPT, "most", 1)
    monkeypatch.setattr(sp._WHOLE, "most", 1)
    monkeypatch.setattr(sp._BOOK, "most", 1)
    read = _journal_reads(store, monkeypatch)
    keyed = []
    key = sp.vendor_key

    def counted(name):
        keyed.append(name)
        return key(name)

    monkeypatch.setattr(sp, "vendor_key", counted)
    for n in range(10):
        assert prior_for(store, f"Larkspur Contracting Supply {n:02d}").accounts[0].account == JANITOR
        assert prior_for(store, f"Fernhill Paving {n:02d}").book.index.entries
    assert read == {"names": 1, "remarks": 1}
    keyed.clear()
    for n in range(10):
        prior_for(store, f"Larkspur Contracting Supply {n:02d}")
        prior_for(store, f"Fernhill Paving {n:02d}")
    assert len(keyed) < 20 * 4, len(keyed)
