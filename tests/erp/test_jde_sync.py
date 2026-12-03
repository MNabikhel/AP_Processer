"""JD Edwards API step 1 (ap_coder/erp/jde_sync.py, D-104) against the stand-in AIS server: suppliers, GL accounts,
business units, open POs and vouchers synced through the CSV imports' code, the report of what was added and changed,
the nightly timing, and the live "already in JD Edwards?" check with its cache and its fallback when JDE is down."""

from __future__ import annotations

import datetime as dt
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ap_coder.coding.vendors import vendor_findings
from ap_coder.core import caches, import_lock
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store
from ap_coder.erp import jde_ais, jde_settings, jde_sync
from tests.fake_ais import PASSWORD, FakeAis


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(jde_ais, "RETRY_PAUSE", 0)
    monkeypatch.setenv(jde_ais.PASSWORD_ENV, PASSWORD)
    jde_sync.forget_cache()
    yield
    jde_sync.forget_cache()


@pytest.fixture
def ais():
    with FakeAis() as fake:
        yield fake


def connect(store: Store, fake: FakeAis, **changes) -> None:
    store.set_setting(jde_ais.SETTING_KEY, fake.settings(**changes).to_json())


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "ap_coder.db")


def test_a_first_sync_fills_every_table_through_the_imports(store, ais):
    connect(store, ais)
    report = jde_sync.sync(store, actor="jane")
    assert report["ok"], report["errors"]
    acme = store.get_vendor("acme office supplies")
    assert acme["erp_id"] == "4001" and acme["expected_gst"] == "123456789RT0001" and acme["terms"] == "Net 30"
    assert acme["status"] == "active" and acme["province"] == "ON" and acme["erp_bank"] == "00012-003 …4567"
    courier = store.get_vendor("northern courier")
    assert courier["erp_hold"] == "Y" and courier["qst_number"] == "1234567890TQ0001"  # the hold code: on hold in JDE
    codes = {r["code"]: r["description"] for r in store.list_accounts("gl_accounts")}
    assert codes == {"6100": "Office supplies", "6200": "Courier and freight", "6200.01": "Courier - same day",
                     "1310": "GST/HST receivable"}  # the inactive 6999 left out  # fmt: skip
    mapped = jde_settings.load(store).gl_map
    assert [(m.gl_code, m.obj, m.sub) for m in mapped] == [("6200.01", "6200", "01")]
    assert {r["code"] for r in store.list_accounts("cost_centers")} == {"CC100", "CC200"}
    po = store.purchase_order("4512")
    assert po["vendor_name"] == "Acme Office Supplies Ltd." and len(po["lines"]) == 2
    assert [li["received_quantity"] for li in po["lines"]] == [10, 0] and po["lines"][0]["gl_code"] == "6100"
    assert store.in_erp("Acme Office Supplies Ltd.", "INV-7001", 113.0)
    parts = report["parts"]
    assert parts["suppliers"]["added"] == ["Acme Office Supplies Ltd.", "Northern Courier Inc."]
    assert parts["gl_accounts"]["not_postable"] == 1 and parts["purchase_orders"]["added"] == ["4512"]
    lines = jde_sync.report_lines(report)
    assert lines[0].startswith("Suppliers: 2 added, 0 changed") and any("1 not postable" in x for x in lines)
    assert store.events(actions=["jde_synced"])[0]["actor"] == "jane"


def test_accounts_ap_posts_to_and_a_business_unit_whose_budget_is_locked_are_synced(store, ais):
    """B-3079: the sync took only the accounts and business units whose posting edit code is blank (one list for
    F0901 and F0006), so JD Edwards' L, U and X accounts, which AP posts to (the chart's ``postable_codes``), and a
    job whose budget is locked (K, still posted to: ``chart.ACTIVE``) were left out as not postable. An account is
    taken as the chart's settings take it now (L and U wait for the chart, B-3088), and a business unit as the chart
    does; I and N are still left out."""
    edits = {"6300": "L", "6400": "U", "6500": "X", "6600": "N"}
    ais.data["gl_accounts"] += [{"account_id": f"0002{obj}", "business_unit": "CC100", "object": obj, "subsidiary": "",
                                 "description": f"Made-up {edit}", "posting_edit": edit, "level": "7"}
                                for obj, edit in edits.items()]  # fmt: skip
    ais.data["business_units"] += [{"business_unit": unit, "description": f"Job {edit}", "company": "00001",
                                    "type": "JB", "posting_edit": edit} for unit, edit in (("JB300", "K"),
                                                                                           ("JB400", "N"))]  # fmt: skip
    connect(store, ais)
    report = jde_sync.sync(store)
    assert report["ok"], report["errors"]
    codes = {r["code"] for r in store.list_accounts("gl_accounts")}
    assert "6500" in codes and not {"6300", "6400", "6600"} & codes  # (L and U: B-3088)
    assert {r["code"] for r in store.list_accounts("cost_centers")} == {"CC100", "CC200", "JB300"}
    parts = report["parts"]
    assert parts["gl_accounts"]["not_postable"] == 4 and parts["business_units"]["not_postable"] == 1  # (I, L, U, N)


def test_an_l_or_u_account_is_left_to_the_chart_as_the_sync_cannot_ask_for_its_subledger_or_units(store, ais):
    """B-3088: B-3079 took the accounts the chart's settings post to, L and U too. The sync writes the GL accounts
    only with no chart loaded (B-2092), and then AP Coder keeps no account's posting edit code: it never asks for an
    L account's subledger nor a U account's units (``posting_edits.needed``), so a line coded to one was approved with
    no finding and sent without them, and JD Edwards refuses it (where the account was not offered before). L and U
    accounts are left out of the sync, counted not postable, until the chart (report 1) is loaded; X (the subledger
    left blank) and blank accounts are taken."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings

    edits = {"6300": "L", "6400": "U", "6500": "X"}
    ais.data["gl_accounts"] += [{"account_id": f"0002{obj}", "business_unit": "CC100", "object": obj, "subsidiary": "",
                                 "description": f"Made-up {edit}", "posting_edit": edit, "level": "7"}
                                for obj, edit in edits.items()]  # fmt: skip
    connect(store, ais)
    report = jde_sync.sync(store)
    assert report["ok"] and not store.has_chart(), report["errors"]
    codes = {r["code"] for r in store.list_accounts("gl_accounts")}
    assert "6500" in codes and not {"6300", "6400"} & codes
    assert report["parts"]["gl_accounts"]["not_postable"] == 3  # (the inactive one, L and U)
    coding = InvoiceCoding.model_validate({
        "vendor_name": "Acme Office Supplies Ltd.", "invoice_number": "Z-1", "invoice_date": "2026-03-02",
        "currency": "CAD", "subtotal": 100.0, "tax_total": 5.0, "grand_total": 105.0, "confidence_score": 0.95,
        "ship_to_province": "ON", "tax_lines": [{"tax_type": "GST", "province": "", "rate": 0.05,
                                                 "taxable_amount": 100.0, "tax_amount": 5.0}],
        "line_items": [{"line_number": 1, "description": "Job costs", "quantity": 1, "unit_price": 100.0,
                        "amount": 100.0, "predicted_gl_code": "6300", "predicted_cost_center": "CC100"}]})  # fmt: skip
    _output, said = finalise_coding(coding, store.reference_data(), Settings(), store=store)
    assert "GL_UNKNOWN" in {i.code for i in said.issues}  # (held here, not refused by JD Edwards)


def test_an_s_account_made_postable_is_left_to_the_chart_as_an_l_account_is(store, ais):
    """B-3142: S takes a posting only with a subledger, as L does (J-21). Ticked as an account AP posts to, the sync
    took it with no chart, where its subledger is never asked for: it waits for the chart as L does (B-3088)."""
    from dataclasses import replace

    store.save_chart_settings(replace(store.chart_settings(), postable_codes=("", "L", "U", "X", "S")))
    ais.data["gl_accounts"] += [
        {
            "account_id": "00026350",
            "business_unit": "CC100",
            "object": "6350",
            "subsidiary": "",
            "description": "Made-up S",
            "posting_edit": "S",
            "level": "7",
        }
    ]
    connect(store, ais)
    report = jde_sync.sync(store)
    assert report["ok"] and "6350" not in {r["code"] for r in store.list_accounts("gl_accounts")}


def test_a_supplier_with_jd_edwards_usual_hold_code_n_is_not_on_hold(store, ais):
    """B-2081: JD Edwards' hold payment code is ``N`` for a supplier that is not held. The sync kept the code and any
    code that was not blank read as a hold: every supplier was on hold, every invoice an error."""
    ais.data["suppliers"][0]["hold_code"] = "N"
    connect(store, ais)
    assert jde_sync.sync(store)["ok"]
    assert [v["display_name"] for v in store.held_vendors()] == ["Northern Courier Inc."]
    assert store.get_vendor("acme office supplies")["erp_hold"] == ""
    found = {code for _, code, _ in vendor_findings(_coding(invoice_number="A-1"), store)}
    assert "VENDOR_ON_HOLD" not in found
    held = _coding(vendor_name="Northern Courier Inc.", invoice_number="A-2")
    said = [text for _, code, text in vendor_findings(held, store) if code == "VENDOR_ON_HOLD"]
    assert said and "hold payment code Y" in said[0]


def test_a_second_sync_reports_what_changed_and_closes_pos_no_longer_open(store, ais):
    connect(store, ais)
    store.import_accounts("gl_accounts", [{"code": "6100", "category": "Office"}], "code", None, "category")
    jde_sync.sync(store)
    ais.data["suppliers"][1]["hold_code"] = ""  # released in JDE
    ais.data["suppliers"][0]["bank_last4"] = "9999"
    ais.data["gl_accounts"][0]["description"] = "Office supplies and paper"
    ais.data["purchase_orders"][1]["received"] = 2
    report = jde_sync.sync(store)
    parts = report["parts"]
    assert parts["suppliers"]["added"] == []
    assert parts["suppliers"]["changed"] == ["Acme Office Supplies Ltd. (bank account)", "Northern Courier Inc. (hold)"]
    assert parts["gl_accounts"]["changed"] == ["6100 (description)"]
    assert parts["purchase_orders"]["changed"] == ["4512"]
    assert store.get_vendor("northern courier")["erp_hold"] == ""
    assert next(r for r in store.list_accounts("gl_accounts") if r["code"] == "6100")["category"] == "Office"  # kept
    ais.data["purchase_orders"] = []
    # every open PO at once: only when asked (D-105), and only a whole read says what JDE no longer lists (D-181)
    report = jde_sync.sync(store, allow_mass_close=True, full=True)
    assert (
        report["parts"]["purchase_orders"]["closed"] == ["4512"] and store.purchase_order("4512")["status"] == "closed"
    )


def test_off_sends_nothing(store, ais):
    connect(store, ais, step1=False, step2=False)
    with pytest.raises(jde_ais.AisOff):
        jde_sync.sync(store)
    connect(store, ais, step1=False, step2=True)  # step 2 alone does not read
    with pytest.raises(jde_ais.AisOff):
        jde_sync.sync(store)
    assert ais.calls == []


def test_jde_down_stops_the_sync_and_says_so(store, ais):
    connect(store, ais)
    jde_sync.sync(store)
    synced = jde_sync.state(store)["at"]
    ais.script("gl_accounts", 503, 503, 503)
    report = jde_sync.sync(store, parts=("suppliers", "gl_accounts", "business_units"))
    assert not report["ok"] and set(report["errors"]) == {"gl_accounts", "business_units"}
    assert report["errors"]["business_units"].startswith("not tried")
    assert jde_sync.state(store)["at"] == synced  # the last good sync stays the last good one
    assert any("GL accounts: not synced" in x for x in jde_sync.report_lines(report))


def test_the_nightly_sync_is_due_once_a_day_after_its_hour(store, ais, monkeypatch):
    connect(store, ais, sync_hour=2)
    night = dt.datetime(2026, 10, 25, 1, 30)
    assert not jde_sync.due(store, night)  # before 2 am
    assert jde_sync.due(store, night.replace(hour=3))
    monkeypatch.setattr(jde_sync, "_now", lambda: night.replace(hour=3))
    assert jde_sync.tick(store, night.replace(hour=3)) == ["synced"]
    assert not jde_sync.due(store, night.replace(hour=23))  # done today
    assert jde_sync.due(store, night + dt.timedelta(days=1, hours=2))


def _coding(**changes) -> InvoiceCoding:
    data = {"vendor_name": "Acme Office Supplies Ltd.", "invoice_number": "INV-7001", "invoice_date": "2026-10-01",
            "subtotal": 100.0, "tax_total": 13.0, "grand_total": 113.0, "currency": "CAD", "confidence_score": 0.9,
            "line_items": [], **changes}  # fmt: skip
    return InvoiceCoding.model_validate(data)


def test_the_live_check_finds_a_voucher_already_in_jde(store, ais):
    connect(store, ais)
    jde_sync.sync(store, parts=("suppliers",))
    found = jde_sync.live_findings(store, _coding())
    assert len(found) == 1 and found[0][1] == "DUPLICATE_IN_ERP"
    assert "already in JD Edwards: voucher 90001 PV dated 2026-09-02, total 113.00, paid" in found[0][2]
    assert jde_sync.live_findings(store, _coding(invoice_number="inv 7001"))  # the number written another way
    asked = len(ais.orchestration_calls("vouchers"))
    jde_sync.live_findings(store, _coding())
    assert len(ais.orchestration_calls("vouchers")) == asked  # cached
    assert jde_sync.live_findings(store, _coding(invoice_number="INV-7002")) == []
    assert jde_sync.live_findings(store, _coding(grand_total=-113.0)) == []  # a credit note isn't a duplicate
    codes = [c for _, c, _ in vendor_findings(_coding(), store)]
    assert "DUPLICATE_IN_ERP" in codes  # through the review screen's vendor checks


def test_a_supplier_without_an_an8_is_asked_by_the_invoice_number_as_printed(store, ais):
    """B-1607: for a supplier with no AN8 the live check asked JD Edwards for the invoice number as AP Coder compares
    it ("7001" for "INV-7001"), which the orchestration matches exactly: the voucher already there was never found."""
    connect(store, ais)  # no supplier sync: no AN8 for Acme
    found = jde_sync.live_findings(store, _coding())
    assert [c for _, c, _ in found] == ["DUPLICATE_IN_ERP"] and "voucher 90001 PV" in found[0][2]
    assert ais.orchestration_calls("vouchers")[0]["InvoiceNumber"] == "INV-7001"


def test_a_voucher_the_sync_put_in_the_register_is_said_with_its_voucher_number_and_paid(store, ais):
    """B-1217: once the nightly sync had put the voucher in the register, the review screen said only "already in the
    ERP (dated ...), total ...": the live check's voucher number and paid status were left out. JD Edwards' own answer
    is said instead, once."""
    connect(store, ais)
    jde_sync.sync(store)  # the register holds INV-7001 from the sync
    found = [m for _, c, m in vendor_findings(_coding(), store) if c == "DUPLICATE_IN_ERP"]
    assert len(found) == 1 and "voucher 90001 PV" in found[0] and "paid" in found[0], found


def test_the_live_check_degrades_when_jde_is_down(store, ais):
    connect(store, ais)
    jde_sync.sync(store)  # the register holds INV-7001 from the sync
    ais.stop()
    found = jde_sync.live_findings(store, _coding(invoice_number="INV-9999"))
    assert [c for _, c, _ in found] == ["JDE_NOT_REACHED"] and "last sync" in found[0][2]
    codes = [c for _, c, _ in vendor_findings(_coding(), store)]
    assert "DUPLICATE_IN_ERP" in codes and "JDE_NOT_REACHED" in codes  # the last sync's copy still catches it


def test_jde_down_the_register_is_checked_by_the_suppliers_number_too(store, ais):
    """B-1602: with JDE not reached the check fell back on the register by the invoice's vendor name only, while the
    sync files the vouchers under JDE's supplier name: an invoice whose name differs (found by its GST/HST number, a
    supplier renamed) passed as no duplicate. The register is also looked up under the names of its AN8."""
    connect(store, ais)
    jde_sync.sync(store)  # the register holds INV-7001 from the sync, under "Acme Office Supplies Ltd."
    ais.stop()
    coding = _coding(vendor_name="Acme Supplies Toronto", gst_hst_registration_number="123456789RT0001")
    found = {c: m for _, c, m in vendor_findings(coding, store)}
    assert "JDE_NOT_REACHED" in found
    assert "invoice INV-7001 from this vendor is already in the ERP (dated 2026-09-02)" in found["DUPLICATE_IN_ERP"]


def test_the_live_check_signs_in_once_for_many_checks_and_out_at_the_end(store, ais, monkeypatch):
    """B-1603: each live check signed in to AIS and out again (three requests where one does), hundreds of AIS
    sessions an hour from 300 people. One signed-in client per process for each database: its token is re-used (by
    several people at once too), asked again when it expired, and logged out when the settings change and at exit."""
    connect(store, ais)
    jde_sync.sync(store, parts=("suppliers",))
    monkeypatch.setattr(jde_sync, "CACHE_SECONDS", 0)  # every check asks JDE
    token, logout = ais.mapping["ais"]["token_path"], ais.mapping["ais"]["logout_path"]
    before = len(ais.calls)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: jde_sync.live_findings(store, _coding(invoice_number=f"Z-{i}")), range(100)))
    calls = [path for path, _ in ais.calls[before:]]
    assert (calls.count(token), calls.count(logout), len(calls)) == (1, 0, 101)
    ais.expire_tokens()
    assert jde_sync.live_findings(store, _coding())[0][1] == "DUPLICATE_IN_ERP"  # signed in again, once
    jde_sync.forget_cache()  # the settings saved, or the process stopping (atexit)
    calls = [path for path, _ in ais.calls[before:]]
    assert (calls.count(token), calls.count(logout)) == (2, 1) and not any(ais.tokens.values())


@pytest.mark.parametrize("kind", [jde_ais.UNREACHABLE, jde_ais.TIMEOUT, jde_ais.CERTIFICATE])
def test_jde_not_reached_the_live_check_looks_its_address_up_again(store, monkeypatch, kind):
    """B-1609: the live check's shared AIS client kept the address its name resolved to when it was made, for the life
    of the process: once JDE moved to another server (a failover, a new address in DNS) every check went on failing
    at the old one. A client that can't reach JDE is dropped: the next check looks the name up again."""
    answers = iter([["10.0.0.1"], ["10.0.0.2"]])  # the AIS name moved to another server after the first lookup
    monkeypatch.setattr(jde_ais, "_resolve", lambda host: next(answers))
    used = []

    def once(self, method, path, body, headers, timeout):
        used.append(self.address)
        raise jde_ais.AisError(kind, f"{self.address} can't be reached")

    monkeypatch.setattr(jde_ais.AisClient, "_once", once)
    cfg = jde_ais.AisSettings(base_url="https://ais.corp.example:9443", environment="JDV920", username="u", step1=True)
    store.set_setting(jde_ais.SETTING_KEY, cfg.to_json())
    for _ in range(2):
        assert [c for _, c, _ in jde_sync.live_findings(store, _coding())] == ["JDE_NOT_REACHED"]
        jde_sync._DOWN.clear()  # DOWN_SECONDS later: JDE is asked again
    assert used == ["10.0.0.1", "10.0.0.2"]


def test_the_live_checks_answers_are_let_go_once_too_old_and_within_their_bytes(store, ais, monkeypatch):
    """B-2025: each web worker kept every answer JD Edwards gave the live check, one for each supplier asked (each
    supplier's vouchers of the window, up to 40 pages of 500) and one for each invoice number of a supplier without an
    AN8, for the life of the process: an answer older than ``CACHE_SECONDS`` was asked again but never let go. A
    worker checking invoices all day kept growing (D-195). The old ones go as a new one is kept, and they are kept
    within their bytes too, the ones used longest ago going first."""
    connect(store, ais)  # no supplier sync: no AN8, each invoice number is an answer of its own
    monkeypatch.setattr(jde_sync, "CACHE_SECONDS", 0)  # every answer too old as soon as it is kept
    for i in range(30):
        jde_sync.live_findings(store, _coding(invoice_number=f"Z-{i}"))
    assert len(jde_sync._CACHE) == 1  # the latest (30 were kept)
    monkeypatch.setattr(jde_sync, "CACHE_SECONDS", 300.0)
    one = caches.size_of(next(iter(jde_sync._CACHE.values())))
    monkeypatch.setattr(jde_sync._CACHE, "most", 3 * one)
    for i in range(30, 40):
        jde_sync.live_findings(store, _coding(invoice_number=f"Z-{i}"))
    assert len(jde_sync._CACHE) == 3 and jde_sync._CACHE.held <= 3 * one
    asked = len(ais.orchestration_calls("vouchers"))
    jde_sync.live_findings(store, _coding(invoice_number="Z-39"))
    assert len(ais.orchestration_calls("vouchers")) == asked  # the latest kept, still answering


def test_the_live_check_is_off_with_step_1(store, ais):
    connect(store, ais, step1=False)
    assert jde_sync.live_findings(store, _coding()) == []
    vendor_findings(_coding(), store)
    assert ais.calls == []


def test_a_printed_bank_account_jde_does_not_pay_is_flagged(store, ais):
    connect(store, ais)
    jde_sync.sync(store, parts=("suppliers",))
    same = _coding(invoice_number="X-1", remit_bank_account="Transit 00012, Institution 003, Account 1234567")
    other = _coding(invoice_number="X-2", remit_bank_account="Transit 00099, Institution 001, Account 7654321")
    assert "VENDOR_BANK_NOT_JDE" not in [c for _, c, _ in vendor_findings(same, store)]
    found = [m for _, c, m in vendor_findings(other, store) if c == "VENDOR_BANK_NOT_JDE"]
    assert found and "…4321" in found[0] and "00012-003 …4567" in found[0]
    # approved only with "Approve anyway" and a reason, kept in the audit trail (D-141)
    assert [s for s, c, _ in vendor_findings(other, store) if c == "VENDOR_BANK_NOT_JDE"] == ["error"]


def test_the_sync_report_says_how_many_gl_descriptions_were_taken_from_jd_edwards(store, ais):
    """B-1210: ``jde sync`` writes JD Edwards' GL account descriptions over AP Coder's (kept so: JDE is the books)
    without saying so: the report says "N descriptions taken from JD Edwards"."""
    connect(store, ais)
    ours = [{"code": "6100", "description": "Paper and toner"}, {"code": "6200", "description": "Couriers"}]
    store.import_accounts("gl_accounts", ours, "code", "description")
    report = jde_sync.sync(store)
    assert {r["code"]: r["description"] for r in store.list_accounts("gl_accounts")}["6100"] == "Office supplies"
    line = next(x for x in jde_sync.report_lines(report) if x.startswith("GL accounts"))
    assert "2 descriptions taken from JD Edwards" in line, line


def test_with_a_chart_imported_the_sync_leaves_the_accounts_and_business_units_alone(store, ais):
    """B-2092: the GL accounts and cost centers are then what the chart gives (D-209). The sync wrote them itself: a
    code the chart lacks listed, a closed business unit a cost center again, until the next chart import took them
    out, and so on, the whole queue checked again at each turn."""
    from ap_coder.core import chart
    from tests import chart_files as cf

    def rows(read, headers, cells):
        return read(dict(zip(headers, row, strict=True)) for row in cells).rows

    store.import_business_units(rows(chart.bu_rows, cf.BU_HEADERS, cf.bu_cells()))
    store.import_chart(rows(chart.chart_rows, cf.CHART_HEADERS, cf.chart_cells()))
    lists = (store.list_accounts("gl_accounts"), store.list_accounts("cost_centers"))
    stamp, mapped = store.checks_stamp(), jde_settings.load(store).gl_map
    connect(store, ais)
    report = jde_sync.sync(store, actor="jane")
    assert report["ok"], report["errors"]
    assert (store.list_accounts("gl_accounts"), store.list_accounts("cost_centers")) == lists
    assert {r["code"] for r in lists[0]} == set(cf.GL_ACCOUNTS) and jde_settings.load(store).gl_map == mapped
    assert store.get_vendor("acme office supplies") and store.purchase_order("4512")  # the other parts as before
    said = jde_sync.report_lines(report)
    why = "not synced: the chart of accounts is imported from JD Edwards' export, which says which accounts exist"
    assert f"GL accounts: {why}" in said[1] and f"Business units: {why}" in said[2] and "chart import" in said[1]
    assert report["parts"]["gl_accounts"] == report["parts"]["business_units"] == {"chart": True}
    assert jde_sync.sync(store, parts=("gl_accounts", "business_units"))["ok"]
    assert store.account_pairs().status(cf.HOME, "5410") == chart.OK and stamp  # the pairs as they were


def test_a_synced_po_keeps_what_the_voucher_match_names(store, ais):
    """D-264: a PO synced from JD Edwards keeps its order type and company, its supplier's number and each line's own
    number as JD Edwards shows it (a split line 2.500 too, its AP Coder number 2500), for the voucher match."""
    ais.data["purchase_orders"].append({**ais.data["purchase_orders"][1], "key": "4512-OP-00001-2.5",
                                        "line_number": "2.500", "description": "Toner, cyan"})  # fmt: skip
    connect(store, ais)
    assert jde_sync.sync(store)["ok"]
    po = store.purchase_order("4512")
    assert (po["order_type"], po["order_company"], po["supplier_number"]) == ("OP", "00001", "4001")
    assert [(li["line_number"], li["erp_line"]) for li in po["lines"]] == [(1, "1.000"), (2, "2.000"),
                                                                          (2500, "2.500")]  # fmt: skip


def test_the_supplier_sync_keeps_no_persons_tax_number_and_takes_no_search_type_left_out(store, ais):
    """B-3110 (D-346, D-359): the supplier sync copied the Tax ID into the GST/HST number with no rule for a person's
    own number, and took every search type. It follows the supplier files' rules now: a tax ID of a supplier whose
    person/corporation code is not a business's is never kept, nor nine digits alone with no code (a person's number
    kept before is cleared, B-3109); a row of search type E or of the types never taken (X by default) is left out;
    a retired supplier's search type the company lists holds it (here the made-up ZR)."""
    from ap_coder.core.store.vendor_master import RETIRED_TYPES_SETTING

    base = {"tax_id_2": "", "terms_code": "N30", "terms": "Net 30", "hold_code": "", "bank_transit": "",
            "bank_last4": "", "province": "ON", "currency": "CAD"}  # fmt: skip
    ais.data["suppliers"][0].update(person_or_corporation="C", search_type="V")
    ais.data["suppliers"][1].update(person_or_corporation="C", search_type="V")
    ais.data["suppliers"] += [
        {**base, "an8": "4003", "name": "DOE, JANE", "tax_id": "046 454 286", "person_or_corporation": "P",
         "search_type": "V"},
        {**base, "an8": "4004", "name": "POE CONSULTING", "tax_id": "130692544", "person_or_corporation": "",
         "search_type": "V"},
        {**base, "an8": "4005", "name": "ROE, JIM", "tax_id": "", "person_or_corporation": "P", "search_type": "E"},
        {**base, "an8": "4006", "name": "LOE, ANN", "tax_id": "", "person_or_corporation": "P", "search_type": "X"},
        {**base, "an8": "4007", "name": "OLD PAVING LTD", "tax_id": "", "person_or_corporation": "C",
         "search_type": "ZR"},
    ]  # fmt: skip
    store.import_vendor_master([{"vendor_name": "DOE, JANE", "erp_id": "4003", "gst": "046454286"}], by_erp_id=True)
    store.set_setting(RETIRED_TYPES_SETTING, "ZR")
    connect(store, ais)
    report = jde_sync.sync(store)
    assert report["ok"], report["errors"]
    vendors = {v["erp_id"]: v for v in store.master_vendors()}
    assert sorted(vendors) == ["4001", "4002", "4003", "4004", "4007"]
    assert vendors["4001"]["expected_gst"] == "123456789RT0001"
    assert vendors["4003"]["expected_gst"] == "" and vendors["4004"]["expected_gst"] == ""
    assert vendors["4007"]["status"] == "on_hold" and vendors["4001"]["status"] == "active"


def test_the_supplier_sync_decides_which_number_has_the_name_by_jd_edwards_hold_now(tmp_path, ais):
    """The sync reads each supplier's hold payment code, so it says whether a supplier is stopped: of two numbers by
    one name, the one JD Edwards holds now gives the name to the one in use, as a supplier master load of the same
    would, and a hold lifted since the last sync is never taken for a stop. Before, the sync gave the import no hold
    and set the holds after it, so the name was decided by the hold kept from the last sync (B-3264)."""

    def kept(store):
        return {v["vendor_key"]: (v["erp_id"], v["erp_hold"]) for v in store.master_vendors()}

    acme = ais.data["suppliers"][0]
    for was, now in (("Y", ""), ("", "Y"), ("Y", "Y")):
        ais.data["suppliers"] = [{**acme, "hold_code": was}]
        store = Store(tmp_path / f"sync-{was}-{now}.db")
        connect(store, ais)
        assert jde_sync.sync(store)["ok"]
        listed = [{**acme, "hold_code": now}, {**acme, "an8": "4009", "hold_code": "", "bank_last4": ""}]
        fresh = Store(tmp_path / f"master-{was}-{now}.db")
        fresh.import_vendor_master([{"vendor_name": acme["name"], "erp_id": "4001", "hold": was}], by_erp_id=True)
        fresh.import_vendor_master([{"vendor_name": acme["name"], "erp_id": r["an8"], "hold": r["hold_code"]}
                                    for r in listed], by_erp_id=True)  # fmt: skip
        ais.data["suppliers"] = listed
        assert jde_sync.sync(store)["ok"]
        holder = "4009" if now else "4001"
        assert store.get_vendor("acme office supplies")["erp_id"] == holder, (was, now)
        assert kept(store) == kept(fresh), (was, now)


def test_a_sync_while_another_load_of_jde_files_runs_is_refused_and_the_nightly_one_waits_for_its_next_look(
        store, ais):  # fmt: skip
    """B-3427: the API's pull took no lock of one load at a time (D-399), so it could write the suppliers and orders
    a page's load or a scheduled ``jde import`` was writing."""
    connect(store, ais)
    holding, done, ran = threading.Event(), threading.Event(), []

    def other() -> None:
        with import_lock.held(store.path, "Pat Lee"):
            holding.set()
            done.wait(60)

    thread = threading.Thread(target=other)
    thread.start()
    try:
        assert holding.wait(10)
        with pytest.raises(import_lock.Busy, match="^Pat Lee has been loading JD Edwards' files since "):
            jde_sync.sync(store, actor="jane")
        at = dt.datetime.combine(dt.date.today(), dt.time(23, 30))
        ran = jde_sync.tick(store, now=at)  # (the nightly sync: not run, tried again at the next look)
        assert store.master_vendors() == [] and ais.calls == [] and jde_sync.due(store, at)
    finally:
        done.set()
        thread.join()
    assert ran == ["sync not run: another load of JD Edwards' files is under way"]
    assert jde_sync.sync(store, actor="jane")["ok"] and store.master_vendors()


def test_a_nightly_sync_whose_lock_file_cannot_be_opened_is_logged_with_why_never_said_to_be_another_load(
        store, ais, monkeypatch, caplog):  # fmt: skip
    """B-3435: the nightly sync took a lock file it could not open (``import_lock.Unlocked``) for another load under
    way, said nothing in the log, and so never ran again, quietly, while the file stayed so."""
    import logging

    connect(store, ais)

    def refused(path):
        raise import_lock.Unlocked(path, PermissionError(13, "Permission denied"))

    monkeypatch.setattr(import_lock, "_try", refused)
    at = dt.datetime.combine(dt.date.today(), dt.time(23, 30))
    with caplog.at_level(logging.WARNING, logger=jde_sync.log.name):
        ran = jde_sync.tick(store, now=at)
    why = str(import_lock.Unlocked(import_lock.lock_path(store.path), PermissionError(13, "Permission denied")))
    assert ran == [f"sync not run: {why}"] and ais.calls == [] and jde_sync.due(store, at)
    assert [r.getMessage() for r in caplog.records if r.name == jde_sync.log.name] == [
        f"the nightly JD Edwards sync did not run: {why}"]  # fmt: skip


def test_a_nightly_sync_not_run_because_a_backup_is_being_restored_is_logged_with_why(store, ais, monkeypatch, caplog):
    """A backup being restored holds the lock of one load at a time (B-3432): the nightly sync's look meanwhile does
    not run it, writes why in the log, naming the restore, and is tried again at the next look (B-3444)."""
    import logging

    from ap_coder.core.store import backup_files

    connect(store, ais)
    backup = store.backup_now("manual")
    at = dt.datetime.combine(dt.date.today(), dt.time(23, 30))
    files, ran = backup_files.restore_files, []

    def copying(*args, **kwargs):
        look = threading.Thread(target=lambda: ran.extend(jde_sync.tick(store, now=at)))
        look.start()
        look.join(20)
        return files(*args, **kwargs)

    monkeypatch.setattr(backup_files, "restore_files", copying)
    with caplog.at_level(logging.WARNING, logger=jde_sync.log.name):
        store.restore_state(backup, actor="Ann Roe")
    said = [r.getMessage() for r in caplog.records if r.name == jde_sync.log.name]
    assert len(ran) == 1 and ran[0].startswith("sync not run") and ais.calls == [], ran
    assert len(said) == 1 and said[0].startswith("the nightly JD Edwards sync did not run: "), said
    assert "Ann Roe has been restoring a backup since" in said[0], said  # (B-3452)
