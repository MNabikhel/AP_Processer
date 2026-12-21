"""JD Edwards files (ap_coder/web/pages/jde_files.py): the made-up company's five exports loaded through the page,
each summary shown and the data really kept; a wrong file in a box answers with the importer's plain words."""

from __future__ import annotations

import csv
import io
import json
import random
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

import openpyxl
import pytest
from markupsafe import escape

from ap_coder.bench import jde_exports as made
from ap_coder.coding import vendor_info
from ap_coder.core.reference_data import reads_like_meals
from ap_coder.erp import import_specs, jde_prototype, jde_settings
from ap_coder.ops import chart_cmd, cli, journal_cmd
from ap_coder.web import files, roles
from ap_coder.web.app import create_app
from ap_coder.web.core import SHOW_JDE
from ap_coder.web.pages import jde_files
from tests import chart_files as cf
from tests.conftest import _template, fill_from
from tests.webclient import PAGE, client_for, follow, web_settings

ROUTES = ["/jde-files/chart/upload", "/jde-files/chart/load", "/jde-files/units/upload", "/jde-files/units/load",
          "/jde-files/chart/settings", "/jde-files/suppliers/upload",
          "/jde-files/suppliers/load", "/jde-files/journal/upload", "/jde-files/journal/load",
          "/jde-files/journal/forget", "/jde-files/vouchers/upload", "/jde-files/vouchers/load",
          "/jde-files/meals", "/jde-files/company"]  # fmt: skip


@pytest.fixture(scope="module")
def exports(tmp_path_factory):
    folder = tmp_path_factory.mktemp("jde")
    made.write_all(folder, size="small")
    return folder


def _send(client, path: str, folder, name: str, as_name: str = ""):
    return client.post(path, files={"file": (as_name or name, (folder / name).read_bytes())}, headers=PAGE)


def _token(answer) -> str:
    assert answer.status_code == 200, answer.text
    return re.search(r"(?:chart|units|suppliers|journal|vouchers)=([^&#]+)", answer.json()["redirect"]).group(1)


def _accounts(store) -> int:
    return len([row for row in store.chart_accounts() if not row.is_header])


def _upload_and_load(client, card: str, name: str, data: bytes, whole: bool = False):
    """A chart or business unit file sent, shown, then loaded (``whole``: starting over, D-267): the page after."""
    token = _token(client.post(f"/jde-files/{card}/upload", files={"file": (name, data)}, headers=PAGE))
    form = {"token": token, **({"whole": "1"} if whole else {})}
    return follow(client, client.post(f"/jde-files/{card}/load", data=form, headers=PAGE))


def _load_chart(client, exports) -> None:
    for card, name in (("chart", made.CHART_FILE), ("units", made.UNITS_FILE)):
        _upload_and_load(client, card, name, (exports / name).read_bytes())


@pytest.fixture(scope="module")
def charted(exports, tmp_path_factory):
    """A database with the chart and the business units loaded through the page (``_load_chart`` on a new one), made
    once: a test that only starts from them copies it into its own (``fill_from``)."""
    return _template(tmp_path_factory, "charted", lambda store: _load_chart(client_for(store), exports))


def test_the_page_starts_with_nothing_loaded_and_says_the_order(client):
    page = client.get("/jde-files").text
    assert page.count("Not yet") == 10 and "Loaded</span>" not in page  # the checklist's five lines, and each card
    assert page.count("Optional") >= 6  # (and the three D-266 added, which a company may not have)
    assert str(escape(jde_files.ORDER)) in page
    for card in ("chart", "units", "suppliers", "journal", "vouchers", "orders", "terms", "areas", "companies",
                 "receivers", "aai", "fiscal"):  # fmt: skip
        assert f'<section class="card stack" id="{card}">' in page and f'href="#{card}"' in page
    assert page.count('type="file"') == 13  # (the workbook's, at the top: D-266; the companies', D-267; receipts';
    # the AAIs'; the fiscal date patterns')


def test_the_chart_and_the_business_units_load_and_say_what_was_read(client, store, exports):
    page = _upload_and_load(client, "chart", made.CHART_FILE, (exports / made.CHART_FILE).read_bytes())
    said = page.split('id="chart-said"', 1)[1].split("</div></div>", 1)[0]
    assert "Chart of accounts" in said and "Accounts a line may be coded to" in said
    assert _accounts(store) > 0 and f"{_accounts(store):,} accounts</b>" in page and "last loaded" in page
    assert 'id="chart-tally"' in page and "jde import merges a pull into the chart by account" in page
    page = _upload_and_load(client, "units", made.UNITS_FILE, (exports / made.UNITS_FILE).read_bytes())
    assert "Business units" in page.split('id="units-said"', 1)[1].split("</div></div>", 1)[0]
    assert store.business_units() and f"{len(store.business_units()):,} business units</b>" in page
    assert page.count("Not yet") == 6  # three files still to load


def test_the_charts_settings_are_saved_from_the_page(client, store, charted):
    fill_from(store, charted)
    home = store.business_units()[0].code
    form = {**store.chart_settings().saved(), "never_offered": "*.7701", "home_business_unit": home}
    page = follow(client, client.post("/jde-files/chart/settings", data=form, headers=PAGE))
    assert store.chart_settings().never_offered == ("*.7701",) and store.chart_settings().home_business_unit == home
    assert "settings were saved." in page and 'value="*.7701"' in page
    refused = client.post("/jde-files/chart/settings", data={**form, "home_business_unit": "NOPE"}, headers=PAGE)
    assert refused.status_code == 400 and "There is no business unit NOPE" in refused.text
    assert store.chart_settings().home_business_unit == home


@pytest.mark.parametrize("column, field", [("P E", "posting edit code"), ("Subsidiary", "subsidiary")])
def test_a_chart_without_a_column_it_needs_is_shown_and_never_loaded_and_one_loaded_so_elsewhere_says_so(
        column, field, client, store, tmp_path):  # fmt: skip
    """A grid exported without its posting edit column loaded with every account postable, one without its
    Subsidiary column with most accounts left out, and neither with a word about the column (B-2271, B-2272). The
    page has no "Load it anyway" (D-234): the file is shown, the column named, and nothing loads it; the command
    line's --anyway still can, and the page then says so every time."""
    grid = cf.write_chart(tmp_path / "grid.xlsx", without=(column,)).read_bytes()
    page = client.get("/jde-files").text
    assert 'name="anyway"' not in page.split('id="journal"', 1)[0] and "Load it anyway" not in page
    token = _token(client.post("/jde-files/chart/upload", files={"file": ("grid.xlsx", grid)}, headers=PAGE))
    summary = client.get(f"/jde-files?chart={token}").text.split('id="chart-summary"', 1)[1].split("</section>")[0]
    why = f"Not loaded: this file has no “{column}” ({field}) column, which JD Edwards&#39; account master export"
    assert "grid.xlsx" in summary and why in summary and f"missing: “{column}”" in summary
    assert "It looks like" not in summary  # (a chart missing a column, not the business units)
    assert "/jde-files/chart/load" in summary and "accounts</button>" not in summary  # Cancel only
    refused = client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and str(escape(refused.json()["error"])) in summary
    assert store.chart_accounts() == [] and "Loaded</span>" not in client.get("/jde-files").text
    chart_cmd.import_files(store, chart_source=grid, anyway=True)  # (the command line's --anyway)
    page = client.get("/jde-files").text
    assert "Loaded without" in page.split('id="chart-tally"', 1)[1].split("</ul>", 1)[0]
    assert "Loaded without a column it needs" in page.split('id="checklist"', 1)[1].split("</section>", 1)[0]
    whole = cf.write_chart(tmp_path / "chart.xlsx").read_bytes()
    page = _upload_and_load(client, "chart", "chart.xlsx", whole)
    assert "Loaded without" not in page and store.chart_without() == ()


def _meals(store) -> set[str]:
    return {row["code"] for row in store.list_accounts("gl_accounts") if row["meals"]}


def test_the_meals_accounts_are_named_and_ticked_with_one_click_and_a_newer_chart_keeps_them(client, store, exports):
    """With a chart loaded no account was a meals account and nothing said to tick one, so a lunch coded to "Meals -
    Travel" put the whole GST on the pay item (B-2277)."""
    assert 'id="meals-accounts"' not in client.get("/jde-files").text  # (no chart: no row)
    _load_chart(client, exports)
    names = {row["code"]: row["description"] for row in store.list_accounts("gl_accounts")}
    like = sorted(code for code, name in names.items() if reads_like_meals(name))
    assert {names[code] for code in like} >= {"Meals - Travel", "Working Lunches", "Client Hospitality",
                                              "Catering - Meetings"}  # fmt: skip
    others = ("Airfare", "Hotels & Lodging", "Meeting Room Rental", "Recovery-Meals & Hospi", "Meals billed to clients")
    assert not any(reads_like_meals(name) for name in others)
    row = client.get("/jde-files").text.split('id="meals-accounts"', 1)[1].split("</dd>", 1)[0]
    assert "None is ticked" in row and all(f"{code} {escape(names[code])}" in row for code in like)
    assert f"Mark these {len(like)} as meals accounts (half their GST/HST is claimable)" in row
    assert 'href="/accounts?tab=gl"' in row and _meals(store) == set()  # nothing is ticked without the click
    page = follow(client, client.post("/jde-files/meals", data={"code": like}, headers=PAGE))
    assert _meals(store) == set(like) and store.reference_data().tax.meals_gl_codes == frozenset(like)
    assert store.events(actions=["accounts_edited"])[0]["detail"]["codes"] == like
    row = page.split('id="meals-accounts"', 1)[1].split("</dd>", 1)[0]
    assert f"{len(like)} accounts ticked" in row and "Mark these" not in row and 'href="/accounts?tab=gl"' in row
    _load_chart(client, exports)  # a newer export of the chart keeps the ticks (B-2090)
    assert _meals(store) == set(like)
    refused = client.post("/jde-files/meals", data={"code": ["NOPE"]}, headers=PAGE)
    assert refused.status_code == 400 and _meals(store) == set(like)


def test_the_one_company_of_the_business_units_is_offered_as_jd_edwards_company(client, store, exports, tmp_path):
    """JD Edwards' company number stayed 00001 until set by hand in Settings, and the keying sheet printed it
    (B-2278): offered with one click when every business unit loaded belongs to one company, never to several."""
    assert jde_settings.load(store).company == "00001" and "/jde-files/company" not in client.get("/jde-files").text
    several = [(code, name, "00002" if n else company, kind, status)
               for n, (code, name, company, kind, status) in enumerate(cf.UNITS)]  # fmt: skip
    units = cf.write_business_units(tmp_path / "bu.xlsx", several).read_bytes()
    page = _upload_and_load(client, "units", "bu.xlsx", units)
    assert "/jde-files/company" not in page
    refused = client.post("/jde-files/company", headers=PAGE)
    assert refused.status_code == 400 and jde_settings.load(store).company == "00001"
    _load_chart(client, exports)  # (the other companies' business units kept: D-267)
    assert {unit.company for unit in store.business_units()} == {"00002", "00210", "07310"}
    _upload_and_load(client, "units", made.UNITS_FILE, (exports / made.UNITS_FILE).read_bytes(), whole=True)
    (company,) = {unit.company for unit in store.business_units()}
    page = client.get("/jde-files").text
    assert company != "00001" and f"Use company {company} (the one your business units belong to)" in page
    assert jde_settings.load(store).company == "00001"  # not without the click
    page = follow(client, client.post("/jde-files/company", headers=PAGE))
    assert jde_settings.load(store).company == company and "/jde-files/company" not in page
    assert f"company number is now {company}" in page.split('id="units-said"', 1)[1].split("</div></div>", 1)[0]


def test_the_suppliers_are_shown_before_they_are_loaded(client, store, exports):
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.SUPPLIERS_FILE))
    page = client.get(f"/jde-files?suppliers={token}").text
    summary = page.split('id="suppliers-summary"', 1)[1].split("</section>", 1)[0]
    assert (
        made.SUPPLIERS_FILE in summary
        and "this file is not loaded yet" in summary
        and "as</span> “Alpha Name”" in summary
    )
    assert (
        re.search(r"Load [\d,]+ suppliers?</button>", summary) and "/vendors?file=" not in summary
    )  # (no picker for it: B-2406)
    assert store.master_vendors() == []
    page = follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
    count = len(store.master_vendors())
    assert count > 0 and f"Suppliers: {count:,} added, 0 updated." in page
    assert f"{count:,} suppliers</b>" in page and 'href="/vendors"' in page


def test_suppliers_without_their_number_column_are_refused_with_the_columns_name(client, store, exports):
    """A supplier master exported without "Address Number" said "40 added" with no supplier number read: the number
    is the supplier's identity, so the list is not loaded without it (B-2275)."""
    sheet = openpyxl.load_workbook(exports / made.SUPPLIERS_FILE).active
    sheet.delete_cols(made.SUPPLIERS_HEADER.index("Address Number") + 1)
    grid = io.BytesIO()
    sheet.parent.save(grid)
    answer = client.post("/jde-files/suppliers/upload", files={"file": ("grid.xlsx", grid.getvalue())}, headers=PAGE)
    token = _token(answer)
    summary = client.get(f"/jde-files?suppliers={token}").text.split('id="suppliers-summary"', 1)[1]
    summary = summary.split("</section>", 1)[0]
    assert "no “Address Number” (supplier number) column, which JD Edwards&#39; supplier master" in summary
    assert "suppliers</button>" not in summary and "Add the column to the grid in JD Edwards" in summary
    refused = client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and refused.json()["error"].startswith("Not loaded: this file has no “Address")
    assert store.master_vendors() == []


def _summary(client, token: str) -> str:
    page = client.get(f"/jde-files?suppliers={token}").text
    return page.split('id="suppliers-summary"', 1)[1].split("</section>", 1)[0]


def test_the_vendor_information_list_is_told_by_its_columns_and_shown_before_it_is_loaded(client, store, exports):
    """The same box takes the second supplier export (D-219): its summary first, nothing kept; then its tax IDs,
    terms and addresses, each on the supplier of its number."""
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.VENDOR_INFO_FILE))
    summary = _summary(client, token)
    assert made.VENDOR_INFO_FILE in summary and "this file is not loaded yet" in summary
    assert "55 suppliers to load: 0 already in the supplier list by their number" in summary
    assert "Left out: 1 row of totals at the end." in summary and "Tax ID: " in summary and "Currency: CAD" in summary
    assert '<b>Tax ID</b> <span class="muted">as</span> “Tax ID”' in summary
    assert '<b>Business unit number</b> <span class="muted">as</span> “Business Unit”' in summary  # (B-2480)
    assert (
        re.search(r"Load [\d,]+ suppliers?</button>", summary) and "/vendors?file=" not in summary
    )  # its columns are not picked
    assert store.master_vendors() == [] and store.vendor_info_count() == 0
    page = follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
    assert "Suppliers: 55 added, 0 updated, from the vendor information list." in page
    assert len(store.master_vendors()) == store.vendor_info_count() == 55
    assert "The vendor information list is loaded for 55 suppliers" in page
    info = store.vendor_info("900071")  # (its "#814402719": nine digits alone, no code to say whose, D-346)
    assert info["tax_id"] == "" and info["country"] == "US" and info["currency"] == "USD"
    assert store.vendor_info("900001")["tax_id"] == "70412 9930 RT0001"  # a business number, as written
    gone = client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE)
    assert gone.status_code == 400 and gone.json()["error"] == jde_files.LOADED  # loaded once


def test_each_supplier_file_keeps_what_only_the_other_gives(client, store, exports):
    for name in (made.SUPPLIERS_FILE, made.VENDOR_INFO_FILE, made.SUPPLIERS_FILE):
        token = _token(_send(client, "/jde-files/suppliers/upload", exports, name))
        if name == made.VENDOR_INFO_FILE:  # the master's 40 are known by their number
            assert "55 suppliers to load: 40 already in the supplier list by their number" in _summary(client, token)
        page = follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
    assert "Suppliers: 0 added, 40 updated." in page
    vendors = store.master_vendors()
    assert len(vendors) == len({v["erp_id"] for v in vendors}) == 55
    listed = vendor_info.read((exports / made.VENDOR_INFO_FILE).read_bytes(), made.VENDOR_INFO_FILE)["rows"]
    assert sum(1 for v in vendors if v["erp_hold"]) > 0
    assert sum(1 for v in vendors if v["expected_gst"]) == sum(1 for row in listed if row["gst"]) >= 20
    assert store.vendor_info_count() == 55


def test_a_suppliers_report_without_the_address_or_e_mail_keeps_what_the_other_list_gave(client, store, exports):
    """B-3081: the vendor information list loaded, then a suppliers report with the tax ID and currency only: its
    columns replace the list's, and the address, e-mail, terms and business unit it has no column for are kept, as the
    card says ("loading one never removes what only the other gives"); they were blanked. A list without the tax area
    keeps the one the report gave."""
    kept = ("address1", "address2", "city", "state", "country", "postal_code", "email", "terms", "business_unit",
            "business_unit_name")  # fmt: skip
    listed = vendor_info.read((exports / made.VENDOR_INFO_FILE).read_bytes(), made.VENDOR_INFO_FILE)["rows"]
    one = next(row for row in listed if all(row[c] for c in ("tax_id", *kept)))
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.VENDOR_INFO_FILE))
    follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
    before = store.vendor_info(one["erp_id"])
    head = ["Address Number", "Alpha Name", "Hold Payment Code", "Tax ID", "Cur Cod", "Tax Rate/Area"]
    report = [head, [one["erp_id"], one["vendor_name"], "N", "704129930RT0002", "USD", "ZZHST"]]
    _upload_and_load(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    after = store.vendor_info(one["erp_id"])
    assert (after["tax_id"], after["tax_id_norm"], after["currency"], after["tax_area"]) == (
        "704129930RT0002", "704129930rt0002", "USD", "ZZHST")  # fmt: skip
    assert {c: after[c] for c in kept} == {c: before[c] for c in kept}
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.VENDOR_INFO_FILE))
    follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
    assert store.vendor_info(one["erp_id"])["tax_area"] == "ZZHST"  # (the list has no tax area column)


def test_a_lean_suppliers_report_loads_each_suppliers_country_state_and_tax_area(client, store):
    """B-3083: the contract's lean suppliers report (no tax ID, street or e-mail: the gate SUP-MST-03) loads each
    supplier's country, state and tax area with its hold and terms, and says so; they were dropped without a word, so
    a US company's voucher had no supplier tax area (D-267)."""
    head = ["Address Number", "Alpha Name", "Hold Payment Code", "Payment Terms - A/P", "Tax Rate/Area", "State",
            "Country"]  # fmt: skip
    report = [head, ["41001", "ACME LTD", "N", "N30", "ZZGST", "BC", "CA"],
              ["41002", "CASCADE BEARING INC", "Y", "N30", "ZZUSE", "WA", "US"]]  # fmt: skip
    _token_, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert "Tax ID:" not in summary and "Currency:" not in summary  # (nothing said of what it has no column for)
    page = _upload_and_load(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert "Suppliers: 2 added, 0 updated, each with its payment hold" in page and "Tax IDs kept" not in page
    assert "province or state, country and tax area" in page
    info = {n: store.vendor_info(n) for n in ("41001", "41002")}
    assert [(i["state"], i["country"], i["tax_area"], i["terms"]) for i in info.values()] == [
        ("BC", "CA", "ZZGST", "N30"), ("WA", "US", "ZZUSE", "N30")]  # fmt: skip
    vendors = {v["erp_id"]: v for v in store.master_vendors()}
    assert vendors["41001"]["province"] == "BC" and vendors["41002"]["erp_hold"] == "Y"


def test_an_employee_in_a_suppliers_report_is_left_out_and_said(client, store):
    """D-349: a suppliers report with a row of search type E (an employee): the card says it is left out before
    anything is kept, and its load keeps nothing of the employee, neither supplier nor vendor information."""
    head = ["Address Number", "Alpha Name", "Sch Typ", "Hold Payment Code", "Tax ID", "Country"]
    report = [head, ["41001", "ACME LTD", "V", "N", "123456789RT0001", "CA"],
              ["41002", "DOE, JANE", "E", "N", "", "CA"], ["41003", "ROE PAVING", "Q9", "N", "", "CA"]]  # fmt: skip
    _token_, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert "3 rows read: 2 suppliers to load, 1 row of search type E (employees) left out" in summary
    page = _upload_and_load(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert "Left out: 1 row of search type E (employees): AP Coder takes no employees." in page
    assert sorted(v["erp_id"] for v in store.master_vendors()) == ["41001", "41003"]
    assert store.vendor_info("41002") is None and store.vendor_info("41003") is not None


# A made-up supplier list with what its load leaves out: a person's tax number (code P) and an employee's row, both
# markers of no real number or name (the person's nine digits fail the check digit of a social insurance number).
_PERSON_TAX, _EMPLOYEE = "904417726", "FENWRIGHTMARK, TESSA"
_WITH_PEOPLE = (
    "Address Number,Alpha Name,Tax ID,Sch Typ,Person/Corporation Code,Hold Payment Code,Country\r\n"
    "41001,ACME LTD,123456789RT0001,V,C,N,CA\r\n"
    f'41002,"QUILL, ODESSA",{_PERSON_TAX},V,P,N,CA\r\n'
    f'41003,"{_EMPLOYEE}",,E,P,N,CA\r\n'
    + "".join(f"{41100 + n},SUPPLIER {n} LTD,,V,C,N,CA\r\n" for n in range(200))  # (a list larger than a page: 4 KB)
).encode()


def _holds(path, *markers: str | bytes) -> list[bool]:
    """Whether the database at ``path`` (its write-ahead log and shared memory file too) holds each marker's bytes
    (anywhere: a live row or the file's free space)."""
    from tests.core.test_store_ephemeral import readable

    blob = b"".join(readable(p) for p in (path, *(path.with_name(path.name + e) for e in ("-wal", "-shm")))
                    if p.exists())  # fmt: skip
    return [(m.encode() if isinstance(m, str) else m) in blob for m in markers]


def _waiting(store, marker: str) -> int:
    """The rows of what waits a short while (``ephemeral``) whose value holds ``marker``."""
    with store._conn() as conn:
        found = conn.execute("SELECT count(*) FROM ephemeral WHERE instr(value, ?) > 0", (marker.encode(),))
        return found.fetchone()[0]


def test_a_supplier_list_uploaded_on_the_page_waits_whole_until_its_load_which_erases_it(client, store):
    """N-258 (docs/KNOWN_LIMITS.md item 15): a supplier list uploaded on the suppliers card waits whole in the database
    (its table of what waits a short while) until its Load, a person's tax number and an employee's row in it; a
    backup made meanwhile holds none of it (B-3537), and the Load works after it. The Load keeps neither and erases the
    upload: none of its bytes are left in the database file or its log, with another connection open that reads
    meanwhile (B-3535), nor in a backup made after."""
    other = sqlite3.connect(store.path)
    try:
        answer = client.post("/jde-files/suppliers/upload", files={"file": ("F0101_00001_P01.csv", _WITH_PEOPLE)},
                             headers=PAGE)  # fmt: skip
        token = _token(answer)
        assert _waiting(store, _PERSON_TAX) == _waiting(store, _EMPLOYEE) == 1
        assert _holds(store.path, _PERSON_TAX, _EMPLOYEE) == [True, True]
        assert _holds(store.backup_now("manual"), _PERSON_TAX, _EMPLOYEE) == [False, False]
        other.execute("SELECT count(*) FROM ephemeral").fetchone()
        follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
        kept = {v["erp_id"]: v for v in store.master_vendors()}
        assert "41003" not in kept and kept["41002"]["expected_gst"] == ""
        assert _waiting(store, _PERSON_TAX) == _waiting(store, _EMPLOYEE) == 0
        assert _holds(store.path, _PERSON_TAX, _EMPLOYEE) == [False, False]
        assert _holds(store.backup_now("after"), _PERSON_TAX, _EMPLOYEE) == [False, False]
    finally:
        other.close()


def test_a_supplier_workbook_loaded_on_the_page_leaves_none_of_its_bytes(client, store):
    """As a CSV file: a workbook waits as it came (a ZIP), and its Load leaves none of the stored file's bytes in the
    database file or its log, another connection open meanwhile (B-3535)."""
    rows = [["Address Number", "Alpha Name", "Tax ID", "Sch Typ", "Person/Corporation Code"],
            ["41001", "ACME LTD", "123456789RT0001", "V", "C"], ["41002", "QUILL ODESSA", _PERSON_TAX, "V", "P"],
            *[[str(41100 + n), f"SUPPLIER {n} LTD", "", "V", "C"] for n in range(300)]]  # fmt: skip
    workbook = _book(("Sheet1", rows))
    pieces = [workbook[n : n + 48] for n in range(100, len(workbook) - 48, len(workbook) // 6)]
    other = sqlite3.connect(store.path)
    try:
        token = _token(client.post("/jde-files/suppliers/upload", files={"file": ("suppliers.xlsx", workbook)},
                                   headers=PAGE))  # fmt: skip
        assert all(_holds(store.path, *pieces))
        other.execute("SELECT count(*) FROM ephemeral").fetchone()
        follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
        assert "41002" in {v["erp_id"] for v in store.master_vendors()}
        assert not any(_holds(store.path, *pieces))
    finally:
        other.close()


def _expired(store) -> None:
    """What waits holding the person's tax number, its hour over."""
    with store._conn() as conn:
        conn.execute(
            "UPDATE ephemeral SET expires_at = ? WHERE instr(value, ?) > 0", (time.time() - 1, _PERSON_TAX.encode())
        )


def test_an_upload_never_loaded_is_erased_once_its_hour_is_over_at_the_next_look_or_a_restart(client, store):
    """N-258: an upload never loaded, its hour over, nothing else uploaded and its card not opened, is removed and
    erased at the dashboard's next look (``DailyBackup.check(look=True)``: every 30 seconds, by the laptop's watch or
    the server's background process) and as AP Coder starts again; never while a Load of an uploaded file holds its
    lease (``jde_files.LOADING``): the look after it does (B-3536)."""
    from fastapi.testclient import TestClient

    from ap_coder.web.app import DailyBackup

    send = {"file": ("F0101_00001_P01.csv", _WITH_PEOPLE)}
    _token(client.post("/jde-files/suppliers/upload", files=send, headers=PAGE))
    _expired(store)
    assert _waiting(store, _PERSON_TAX) == 1
    DailyBackup(store).check(look=True)
    assert _waiting(store, _PERSON_TAX) == 0 and _holds(store.path, _PERSON_TAX) == [False]
    _token(client.post("/jde-files/suppliers/upload", files=send, headers=PAGE))
    _expired(store)
    with TestClient(create_app(web_settings(), store, start_reader=False, background=False)):  # (started again)
        assert _waiting(store, _PERSON_TAX) == 0 and _holds(store.path, _PERSON_TAX) == [False]
    _token(client.post("/jde-files/suppliers/upload", files=send, headers=PAGE))
    _expired(store)
    assert store.take_lease(jde_files.LOADING + "made-up", "a load", 600)
    DailyBackup(store).check(look=True)
    assert _waiting(store, _PERSON_TAX) == 1
    store.drop_lease(jde_files.LOADING + "made-up", "a load")
    DailyBackup(store).check(look=True)
    assert _waiting(store, _PERSON_TAX) == 0 and _holds(store.path, _PERSON_TAX) == [False]


def test_the_start_and_the_look_wait_for_no_other_write_to_remove_an_upload_past_its_hour(client, store):
    """B-3538: another connection's write under way (a load from the console, another web worker's) neither holds up
    the dashboard's start nor the look for SQLite's 30 seconds: what is past its time is left to the next look, which
    removes and erases it once the write is done."""
    from fastapi.testclient import TestClient

    from ap_coder.web.app import DailyBackup

    _token(client.post("/jde-files/suppliers/upload", files={"file": ("F0101_00001_P01.csv", _WITH_PEOPLE)},
                       headers=PAGE))  # fmt: skip
    _expired(store)
    writer = sqlite3.connect(store.path, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        began = time.monotonic()
        with TestClient(create_app(web_settings(), store, start_reader=False, background=False)):  # (started again)
            started = time.monotonic() - began
            DailyBackup(store).check(look=True)
            looked = time.monotonic() - began - started
            assert _waiting(store, _PERSON_TAX) == 1
            writer.rollback()  # (the write done before the dashboard stops: its stop writes too)
        assert started < 10 and looked < 10, (started, looked)
    finally:
        writer.close()
    DailyBackup(store).check(look=True)
    assert _waiting(store, _PERSON_TAX) == 0 and _holds(store.path, _PERSON_TAX) == [False]


def test_a_laptops_start_still_waits_for_another_write_and_the_known_limits_say_what_a_person_sees(store, monkeypatch):
    """B-3538 took one wait out of the dashboard's start (what is past its time), not every one: a laptop's start
    drops its last re-check lease (``start_background_work``), which waits for another connection's write as any
    write does, and with that write held past SQLite's wait the start fails ("database is locked"). Whether the start
    should give way is the owner's to decide; until then docs/KNOWN_LIMITS.md says what a person sees and does
    (B-3547)."""
    from types import SimpleNamespace

    from ap_coder.ai import azure_check, page_worker
    from ap_coder.coding import bulk
    from ap_coder.erp import jde_sync
    from ap_coder.web import app as web_app

    stub = SimpleNamespace(stop=lambda: None)
    stub.start = lambda: stub
    for module, name in ((page_worker, "start_background"), (azure_check, "start_background"),
                         (jde_sync, "Background"), (bulk, "QueueRecheck")):  # fmt: skip
        monkeypatch.setattr(module, name, lambda *args, **kwargs: stub)
    monkeypatch.delenv("AP_SERVER_MODE", raising=False)
    writer = sqlite3.connect(store.path, isolation_level=None)
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))
    try:
        writer.execute("BEGIN IMMEDIATE")  # (another window's load, writing past the wait)
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            web_app.start_background_work(web_settings, store)
    finally:
        writer.close()
    monkeypatch.undo()
    limits = " ".join((Path(__file__).resolve().parents[2] / "docs" / "KNOWN_LIMITS.md").read_text("utf-8").split())
    assert (
        'does not open: after about 30 seconds its window says "sqlite3.OperationalError: database is locked" '
        'and "Application startup failed. Exiting."'
    ) in limits
    assert "Wait until that load has ended, then start AP Coder again" in limits


def test_an_upload_past_its_hour_is_deleted_by_anything_else_kept_a_short_while(client, store):
    """B-3532, N-258: an upload never loaded, its hour over, is deleted by anything else kept a short while, not only
    another upload: here the message shown after a change saved on another page (``keep_ephemeral`` removes every
    row past its hour), and erased (B-3535), as the guides say."""
    send = {"file": ("F0101_00001_P01.csv", _WITH_PEOPLE)}
    _token(client.post("/jde-files/suppliers/upload", files=send, headers=PAGE))
    _expired(store)
    assert client.post("/accounts/policy", data={"notes": "made up"}, headers=PAGE).status_code == 200
    assert _waiting(store, _PERSON_TAX) == 0 and _holds(store.path, _PERSON_TAX) == [False]
    docs = Path(__file__).resolve().parents[2] / "docs"
    words = " ".join((docs / "KNOWN_LIMITS.md").read_text(encoding="utf-8").split())
    assert "a change is saved on any page" in words


def _upload_sentences(guide: str) -> str:
    """The guide's words from the first that names a supplier list uploaded on a page to the end of that paragraph."""
    text = (Path(__file__).resolve().parents[2] / "docs" / guide).read_text(encoding="utf-8")
    at = re.search(r"(supplier list uploaded on a page|the file you chose waits)", " ".join(text.split()))
    assert at, guide
    words = " ".join(text.split())[at.start() :]
    return words[: words.find("jde import") + 200]


@pytest.mark.parametrize("guide", ["KNOWN_LIMITS.md", "PROTOTYPE.md", "JDE_E1.md"])
def test_the_guides_say_a_waiting_upload_is_erased_when_it_goes_and_no_backup_holds_it(guide):
    """N-258: each guide's words on a supplier list uploaded on a page say it waits until its Load, an hour at most,
    is erased when it goes (B-3535, B-3536), no backup holding it (B-3537); never that its bytes stay after it, nor
    that a backup made meanwhile holds it (D-405). docs/KNOWN_LIMITS.md says too what a data folder used with an earlier
    build can still hold, and what clears it."""
    words = _upload_sentences(guide)
    assert "an hour at most" in words and "erased" in words and "no backup holds it" in words.lower()
    assert "can stay" not in words and "stay in the database file" not in words
    assert "made while it waits holds it" not in words and "meanwhile holds it" not in words
    if guide == "KNOWN_LIMITS.md":
        assert "earlier build" in words and "VACUUM" in words
        # (a reader in the way keeps the page as it was in the file itself until a look after it ends, B-3539)
        assert "at the first look after it ends" in words and "at once or, a report being read" in words
        # (a backup cut part way with no warning leaves its unfinished copy, which holds what waited, B-3552)
        assert ".db.part" in words and "no backup, nothing lists or restores it" in words


def test_every_page_that_takes_a_supplier_list_keeps_it_whole_until_its_load(client, store):
    """N-258: the suppliers card (a CSV as it came, a workbook as its ZIP), Load all of CSV files (in a ZIP of its
    own) and the Vendors page's supplier master each keep the uploaded file whole until its Load."""
    as_rows = [line.split(",") for line in _WITH_PEOPLE.decode().replace('"QUILL, ODESSA"', "QUILL ODESSA")
               .replace(f'"{_EMPLOYEE}"', _EMPLOYEE.replace(",", "")).splitlines()]  # fmt: skip
    workbook = _book(("Sheet1", as_rows))
    _token(client.post("/jde-files/suppliers/upload", files={"file": ("suppliers.xlsx", workbook)}, headers=PAGE))
    with store._conn() as conn:
        kept = [bytes(v) for (v,) in conn.execute("SELECT value FROM ephemeral WHERE kind LIKE 'upload:%'")]
    assert [v.partition(b"\0")[2] for v in kept] == [workbook]
    answer = client.post("/jde-files/workbook/upload", files=[("file", ("F0101_00001_P01.csv", _WITH_PEOPLE))],
                         headers=PAGE)  # fmt: skip
    assert answer.status_code == 200, answer.text
    with store._conn() as conn:
        kept = [bytes(v).partition(b"\0") for (v,) in conn.execute("SELECT value FROM ephemeral WHERE kind LIKE "
                                                                     "'upload:%' ORDER BY rowid")]  # fmt: skip
    name, _, packed = kept[-1]
    with zipfile.ZipFile(io.BytesIO(packed)) as book:
        assert name == b"pull.zip" and book.read("F0101_00001_P01.csv") == _WITH_PEOPLE
    vendors = client.post("/vendors/master/upload", files={"file": ("suppliers.csv", _WITH_PEOPLE)}, headers=PAGE)
    assert vendors.status_code == 200, vendors.text
    assert _waiting(store, _PERSON_TAX) == _waiting(store, _EMPLOYEE) == 1  # (the Vendors page's, the CSV as it came)


def test_the_folder_command_keeps_nothing_a_supplier_list_leaves_out(tmp_path, store):
    """N-258: ``jde import`` reads the supplier list where it lies: neither the person's tax number nor the employee's
    row is anywhere in the database file after it."""
    folder = tmp_path / "pull"
    folder.mkdir()
    (folder / "F0101_00001_P01.csv").write_bytes(_WITH_PEOPLE)
    assert cli.main(["--db", str(store.path), "jde", "import", str(folder)]) == 0
    kept = {v["erp_id"]: v for v in store.master_vendors()}
    assert "41003" not in kept and kept["41002"]["expected_gst"] == ""
    assert _holds(store.path, _PERSON_TAX, _EMPLOYEE) == [False, False]


def test_the_vendor_information_list_waits_as_read_with_its_first_rows_and_the_digits_it_drops(client, store):
    """N-258: the vendor information list uploaded on the suppliers card waits as read until its Load: its first rows
    as they are in the file (an employee's among them) and the digits of each tax number it drops as a person's, kept
    for the load to clear a number an earlier build kept (``vendor_info.rows_of``); the employee's row is not among
    the rows it would load."""
    head = made.VENDOR_INFO_HEADER
    at = {name: head.index(name) for name in ("Internal Supplier Number", "Company Name", "Tax ID", "Sch Typ")}

    def row(number: str, name: str, tax: str, kind: str) -> list[str]:
        cells = [""] * len(head)
        for key, value in zip(at, (number, name, tax, kind), strict=True):
            cells[at[key]] = value
        return cells

    rows = [head, row("41001", "ACME LTD", "123456789RT0001", "V"), row("41003", _EMPLOYEE, "", "E"),
            *[row(str(41010 + n), f"SUPPLIER {n} LTD", "", "V") for n in range(8)],
            row("41002", "QUILL, ODESSA", _PERSON_TAX, "V")]  # fmt: skip
    _token(client.post("/jde-files/suppliers/upload", files={"file": ("vendor_info.xlsx", _book(("Sheet1", rows)))},
                       headers=PAGE))  # fmt: skip
    with store._conn() as conn:
        (value,) = conn.execute("SELECT value FROM ephemeral WHERE kind = ?", (jde_files.INFO_KIND,)).fetchone()
    read = json.loads(value)
    assert any(_EMPLOYEE in cells for cells in read["head"])
    assert {r["erp_id"]: r["dropped"] for r in read["rows"] if r.get("dropped")} == {"41002": _PERSON_TAX}
    assert "41003" not in {r["erp_id"] for r in read["rows"]}


def test_the_search_types_of_retired_suppliers_are_typed_on_the_card_and_hold_them(client, store):
    """D-352: a suppliers report shown on card 3 offers the search types of the company's retired suppliers (none by
    default; here the made-up ZX); typed and loaded, they are kept for the next load, and hold those suppliers as the
    subledger inactive code I does with its box ticked; the load says how many it held."""
    head = ["Address Number", "Alpha Name", "Sch Typ", "Subledger Inactive Code", "Hold Payment Code"]
    report = [head, ["41001", "ACME LTD", "V", "I", "N"], ["41002", "ROE PAVING", "ZX", "", "N"],
              ["41003", "POE INC", "V", "", "N"]]  # fmt: skip
    token, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="retired_types" value=""' in summary
    form = {"token": token, "rules": "1", "retired_types": "zx ", "hold_inactive": "1"}
    page = follow(client, client.post("/jde-files/suppliers/load", data=form, headers=PAGE))
    assert store.retired_search_types() == ["ZX"]
    assert "Held: 2 suppliers JD Edwards has as inactive" in page
    vendors = {v["erp_id"]: v["status"] for v in store.master_vendors()}
    assert vendors == {"41001": "on_hold", "41002": "on_hold", "41003": "active"}
    _token_, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="retired_types" value="ZX"' in summary


def test_the_companies_of_the_group_are_marked_by_the_codes_typed_on_the_card(client, store):
    """D-353: a suppliers report shown on card 3 offers the search types and G/L offset classes that mark the companies
    of the group (none by default; here the made-up Q9 and ZZIC); typed and loaded, they are kept, the load says how
    many suppliers they mark, and each supplier's class, payment instrument and search type are seen on What is
    loaded."""
    head = ["Address Number", "Alpha Name", "Sch Typ", "G/L Offset", "Payment Instrument", "Hold Payment Code"]
    report = [head, ["41001", "MAPLE GROUP SERVICES LTD", "V", "ZZIC", "T", "N"],
              ["41002", "ROE HOLDINGS", "Q9", "", "C", "N"], ["41003", "ACME LTD", "V", "", "", "N"]]  # fmt: skip
    token, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="group_types" value=""' in summary and 'name="group_classes" value=""' in summary
    form = {"token": token, "group_types": "q9", "group_classes": "zzic, ZZJV"}
    page = follow(client, client.post("/jde-files/suppliers/load", data=form, headers=PAGE))
    assert store.intercompany_codes() == (["Q9"], ["ZZIC", "ZZJV"])
    assert "Companies of the group: 2 suppliers, by their search type or G/L offset class." in page
    assert [store.intercompany(n) for n in ("41001", "41002", "41003")] == [
        "its G/L offset class ZZIC", "its search type Q9", ""]  # fmt: skip
    labels = {column.key: column.label for column in store.loaded_columns("suppliers")}
    assert (labels["search_type"], labels["gl_class"], labels["pay_instrument"]) == (
        "Search type", "G/L offset class", "Payment instrument")  # fmt: skip
    _token_, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="group_types" value="Q9"' in summary and 'name="group_classes" value="ZZIC, ZZJV"' in summary


def test_a_suppliers_reports_vendor_information_columns_are_never_said_to_be_unused(client, store):
    """B-3086: a suppliers report shown on card 3 said its vendor information columns (the currency, country,
    person/corporation code, G/L offset class, payment instrument...) were "not used", though its load reads them: a
    pilot tester could leave them out of the pull. Only a column nothing reads is said so."""
    head = ["Address Number", "Alpha Name", "Tax ID", "Cur Cod", "Country", "Person/Corporation Code", "G/L Offset",
            "Payment Instrument", "Long Address"]  # fmt: skip
    report = [head, ["41001", "ACME LTD", "123456789RT0001", "CAD", "CA", "C", "", "T", "PO BOX 7"]]
    _token_, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    unused = summary.split('class="muted imp-unused">', 1)[1].split("</p>", 1)[0]
    assert "1 other column of the file is not used:" in unused and "Long Address" in unused
    assert not any(title in unused for title in head[3:-1])


def _terms_book() -> bytes:
    return made._book(
        [
            (
                "Sheet1",
                made._titles("payment_terms"),
                made._rows_of("payment_terms", [{"PNPTC": "N", "PNPTD": "Net 30", "PNNDTP": 30}]),
                None,
            )
        ]
    )


def test_the_long_list_goes_to_the_reader_of_long_exports_and_so_does_the_supplier_master(
        client, store, exports, monkeypatch):  # fmt: skip
    """20,000 suppliers' sheet unzips to more than the 20 MB a sheet of any other upload may: the list is read a row
    at a time, as the chart is, and so is the supplier master (a long report of a pull, D-366); the payment terms
    keep the limit."""
    monkeypatch.setattr(files.triage, "sheet_unzips_too_big", lambda content: True)
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.VENDOR_INFO_FILE))
    assert "55 suppliers to load" in _summary(client, token)
    assert _send(client, "/jde-files/suppliers/upload", exports, made.SUPPLIERS_FILE).status_code == 200
    refused = client.post("/jde-files/terms/upload-table", files={"file": ("terms.xlsx", _terms_book())}, headers=PAGE)
    assert refused.status_code == 400 and refused.json()["error"] == files.TOO_BIG_UNZIPPED


def test_a_po_g_l_or_supplier_workbook_over_pandas_cap_is_read_a_row_at_a_time_not_refused(monkeypatch):
    """A year's open PO lines, G/L lines, supplier master or receivers as .xlsx unzips to more than the 20 MB pandas
    may open (a made-up 30 MB): read a row at a time within the chart reader's bounds, as the voucher list is
    (B-2433), not refused as TOO_BIG_UNZIPPED; another workbook that large still is."""
    from ap_coder.bench import jde_company

    truth = jde_company.build(1, "small", 2024)
    monkeypatch.setattr(files.triage, "sheet_unzips_too_big", lambda content: True)
    rows = made.pull_rows(truth)
    for key in ("purchase_orders", "gl_lines", "supplier_master", "receivers"):
        book = made._book([("Sheet1", made._titles(key), rows[key], None)])
        df, _names = files.read_sheet(f"{key}.xlsx", book, specs=[import_specs.SPECS[key]])
        assert len(df) == len(rows[key]) and list(df.columns) == made._titles(key), key
    other = made._book([("Sheet1", ["Code", "Words"], [["A", "a"]], None)])
    with pytest.raises(files.SheetError, match="too large"):
        files.read_sheet("other.xlsx", other)


def test_two_suppliers_of_one_name_keep_their_own_numbers_when_a_list_comes_in_another_order(client, store):
    """Loaded sorted by number, then again sorted by name: the vendor under the name took the other supplier's
    number, with the hold and everything AP had set on it, and a third vendor was made (B-2298)."""
    from tests.jde_exports import supplier, supplier_master

    rows = [supplier(410001, "PRAIRIE LIFT SERVICES LTD"), supplier(410077, "PRAIRIE LIFT SERVICES LTD"),
            supplier(410090, "QUARRY ROAD SIGNS INC")]  # fmt: skip
    for order in (rows, rows[::-1]):
        answer = client.post("/jde-files/suppliers/upload", files={"file": ("grid.xlsx", supplier_master(order))},
                             headers=PAGE)  # fmt: skip
        follow(client, client.post("/jde-files/suppliers/load", data={"token": _token(answer)}, headers=PAGE))
        vendors = {v["vendor_key"]: v["erp_id"] for v in store.master_vendors()}
        assert vendors == {"prairie lift services": "410001", "prairie lift services #410077": "410077",
                           "quarry road signs": "410090"}  # fmt: skip


def test_a_journal_saved_as_unicode_text_is_read_as_the_csv_is(client, store, exports, charted):
    """Excel's "Unicode Text" (UTF-16 with its mark, tabs between the cells) said "No voucher could be read from this
    file" with no reason (B-2276)."""
    fill_from(store, charted)
    saved = (exports / made.JOURNAL_FILE).read_bytes()
    text = io.StringIO()
    csv.writer(text, delimiter="\t", lineterminator="\r\n").writerows(csv.reader(io.StringIO(saved.decode("utf-8"))))
    for name, data in (("tabs.txt", text.getvalue().encode("utf-16")), ("commas.csv", saved.decode().encode("utf-16"))):
        seen = journal_cmd.look(store, data, name)
        assert seen.state == journal_cmd.READY, (name, seen.problem)
        assert seen.journal.vouchers == journal_cmd.look(store, saved, "saved.csv").journal.vouchers, name
    assert 'accept=".csv,.txt,.xlsx"' in client.get("/jde-files").text  # (and the G/L lines as a workbook, D-266)
    upload = client.post("/jde-files/journal/upload", files={"file": ("tabs.txt", data)}, headers=PAGE)
    page = follow(client, client.post("/jde-files/journal/load", data={"token": _token(upload)}, headers=PAGE))
    (loaded,) = store.journal_files()
    assert loaded["vouchers"] == len(seen.journal.vouchers) > 0 and "Loaded commas.csv" not in page


def test_the_journal_is_shown_then_loaded_and_can_be_forgotten(client, store, exports, charted):
    fill_from(store, charted)
    token = _token(_send(client, "/jde-files/journal/upload", exports, made.JOURNAL_FILE))
    page = client.get(f"/jde-files?journal={token}").text
    summary = page.split('id="journal-summary"', 1)[1].split("</section>", 1)[0]
    assert "JD Edwards&#39; Transaction Journal (R09321)" in summary and "Load this journal" in summary
    assert store.journal_files() == []
    page = follow(client, client.post("/jde-files/journal/load", data={"token": token}, headers=PAGE))
    (loaded,) = store.journal_files()
    assert loaded["vouchers"] > 0 and f"Loaded {made.JOURNAL_FILE}: " in page.split('id="journal-said"', 1)[1]
    assert "1 journal</b>" in page and "/jde-files/journal/forget" in page
    page = follow(client, client.post("/jde-files/journal/forget", data={"file_id": loaded["id"]}, headers=PAGE))
    assert store.journal_files() == [] and f"Forgot {made.JOURNAL_FILE}" in page


def test_the_voucher_list_is_shown_then_loaded(client, store, exports):
    token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
    page = client.get(f"/jde-files?vouchers={token}").text
    summary = page.split('id="vouchers-summary"', 1)[1].split("</section>", 1)[0]
    assert "JD Edwards&#39; voucher list: " in summary and re.search(r"Load [\d,]+ vouchers?</button>", summary)
    assert store.erp_register_count() == 0
    page = follow(client, client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE))
    count = store.erp_register_count()
    assert count > 0 and f"{count:,} vouchers of JD Edwards known now." in page
    assert f"{count:,} vouchers</b>" in page and 'href="/exports#register"' in page


def test_a_wrong_file_in_a_box_is_refused_in_plain_words(client, store, exports):
    for card in ("chart", "units"):
        path = f"/jde-files/{card}/upload"
        token = _token(_send(client, path, exports, made.SUPPLIERS_FILE))  # shown, with the card it goes on
        summary = client.get(f"/jde-files?{card}={token}").text.split(f'id="{card}-summary"', 1)[1]
        assert "It looks like JD Edwards&#39; supplier master export: load it under 3. Suppliers." in summary, card
        wrong = client.post(f"/jde-files/{card}/load", data={"token": token}, headers=PAGE)
        assert wrong.status_code == 400 and wrong.json()["error"].startswith("Not loaded: this file has no "), card
        other = _send(client, path, exports, made.JOURNAL_FILE)  # (named with its card: B-2412)
        assert other.status_code == 400 and other.json()["error"] == import_specs.elsewhere("journal"), path
        other = client.post(path, files={"file": ("chart.csv", b"Business Unit,Object\n1,2\n")}, headers=PAGE)
        assert other.status_code == 400 and other.json()["error"] == jde_files.NOT_XLSX, path
        broken = client.post(path, files={"file": ("chart.xlsx", b"not a workbook")}, headers=PAGE)
        assert broken.status_code == 400 and "is not an Excel workbook" in broken.json()["error"], path
    token = _token(_send(client, "/jde-files/units/upload", exports, made.CHART_FILE))  # every column of the units
    summary = client.get(f"/jde-files?units={token}").text.split('id="units-summary"', 1)[1].split("</section>")[0]
    assert (
        "this file is JD Edwards&#39; account master export (the chart of accounts), not JD Edwards&#39; business "
        "unit master export: load it under 1. Chart of accounts."
        in summary
        and "Load these" not in summary
    )
    gone = client.post("/jde-files/chart/load", data={"token": "nothing"}, headers=PAGE)
    assert gone.status_code == 400 and gone.json()["error"] == jde_files.GONE
    assert store.chart_accounts() == [] and store.business_units() == []

    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.UNITS_FILE))
    page = client.get(f"/jde-files?suppliers={token}").text
    assert "It looks like JD Edwards&#39; business unit master export: load it under 2. Business units." in page
    wrong = client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE)
    assert wrong.status_code == 400 and "load it under 2. Business units." in wrong.json()["error"]
    gone = client.post("/jde-files/suppliers/load", data={"token": "nothing"}, headers=PAGE)
    assert gone.status_code == 400 and gone.json()["error"] == files.GONE
    assert store.master_vendors() == []

    wrong = _send(client, "/jde-files/journal/upload", exports, made.SUPPLIERS_FILE)
    assert wrong.status_code == 400 and wrong.json()["error"] == journal_cmd.NOT_A_JOURNAL + (
        " It looks like JD Edwards' supplier master export: load it under 3. Suppliers."
    )
    gone = client.post("/jde-files/journal/load", data={"token": "nothing"}, headers=PAGE)
    assert gone.status_code == 400 and gone.json()["error"] == files.GONE  # (one message for it: B-2416)

    token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.SUPPLIERS_FILE))
    page = client.get(f"/jde-files?vouchers={token}").text
    assert "voucher list (the supplier ledger inquiry" in page and "load it under 3. Suppliers." in page
    assert "vouchers</button>" not in page
    wrong = client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE)
    assert wrong.status_code == 400 and "It looks like JD Edwards' supplier master" in wrong.json()["error"]
    other = client.post("/jde-files/vouchers/upload", files={"file": ("list.csv", b"Vendor,Invoice,Total\nA,1,2\n")},
                        headers=PAGE)  # fmt: skip
    page = client.get(f"/jde-files?vouchers={_token(other)}").text  # (no picker for it on Exports: B-2406)
    assert "this file has no “Document Number” (document number)" in page and "/exports?register=" not in page
    broken = client.post("/jde-files/vouchers/upload", files={"file": ("list.xlsx", b"not a workbook")}, headers=PAGE)
    assert broken.status_code == 400 and store.erp_register_count() == 0


def test_the_chart_is_bound_by_its_readers_own_limit_and_no_other_upload_is_loosened(client, store, exports,
                                                                                      monkeypatch):  # fmt: skip
    """A chart's sheet unzips to about 104 MB, over the 20 MB a sheet of any other upload may (``files.read_excel``):
    the chart and the business units go to their reader as they come; the other boxes keep the limit (but for the
    long reports, read within the chart reader's own: B-2433, D-366)."""
    monkeypatch.setattr(files.triage, "sheet_unzips_too_big", lambda content: True)
    _load_chart(client, exports)
    assert _accounts(store) > 0 and store.business_units()
    refused = client.post("/jde-files/terms/upload-table", files={"file": ("terms.xlsx", _terms_book())}, headers=PAGE)
    assert refused.status_code == 400 and refused.json()["error"] == files.TOO_BIG_UNZIPPED


def test_on_the_server_anyone_from_a_clerk_sees_the_page_and_only_an_admin_loads(store):
    app = create_app(web_settings(), store, start_reader=False, server=True)
    assert roles.can(app, "clerk", "GET", "/jde-files") and not roles.can(app, "readonly", "GET", "/jde-files")
    for path in ROUTES:
        assert roles.can(app, "admin", "POST", path), path
        assert not any(roles.can(app, role, "POST", path) for role in ("readonly", "clerk", "approver")), path


# --- Look first: each card's report, its columns and template, the file shown before it is loaded (D-234) -----------


def _shuffled(data: bytes, drop: str = "") -> bytes:
    """The export with its columns in another order (and without the column headed ``drop``)."""
    sheet = openpyxl.load_workbook(io.BytesIO(data)).active
    rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    order = [i for i in range(len(rows[0])) if rows[0][i] != drop]
    random.Random(3).shuffle(order)
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append([row[i] if i < len(row) else None for i in order])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_each_card_says_its_report_its_columns_and_gives_a_blank_template(client):
    page = client.get("/jde-files").text
    for key in import_specs.JDE_REPORTS:
        spec = import_specs.SPECS[key]
        card = page.split(f'id="cols-{key}"', 1)[1].split("</details>", 1)[0]
        assert all(f'<span class="imp-chip need" title="{escape(c.label)}">{escape(c.header)}</span>' in card
                   for c in spec.required), key  # fmt: skip
        assert all(f">{escape(c.header)}</span>" in card or f">{escape(c.header)} (" in card for c in spec.optional), (
            key
        )
        assert str(escape(spec.source)) in page and f'href="/jde-files/template/{key}" download' in page, key
        answer = client.get(f"/jde-files/template/{key}")
        assert answer.status_code == 200 and "attachment" in answer.headers["content-disposition"], key
        if key == "journal":
            assert answer.headers["content-type"].startswith("text/csv") and b"Account Number" in answer.content
        else:
            header = next(openpyxl.load_workbook(io.BytesIO(answer.content)).active.iter_rows(values_only=True))
            assert list(header) == [c.header for c in spec.columns], key
    for other in ("purchase_orders", "jde_worksheet", "nothing"):
        assert client.get(f"/jde-files/template/{other}").status_code == 404, other


def test_the_chart_is_shown_first_its_columns_in_any_order_and_loaded_only_on_load(client, store, exports):
    whole = (exports / made.CHART_FILE).read_bytes()
    token = _token(client.post("/jde-files/chart/upload", files={"file": ("mixed.xlsx", _shuffled(whole))},
                               headers=PAGE))  # fmt: skip
    page = client.get(f"/jde-files?chart={token}").text
    summary = page.split('id="chart-summary"', 1)[1].split("</section>", 1)[0]
    rows = len(list(openpyxl.load_workbook(io.BytesIO(whole)).active.iter_rows())) - 1
    assert f"<b>mixed.xlsx</b> · {rows:,} rows · this file is not loaded yet." in summary
    assert "every column it needs is here." in summary and 'role="alert"' not in summary
    for header in ("Business Unit", "Object Account", "Subsidiary", "P E", "Account Description", "L D"):
        assert f'<span class="muted">as</span> “{header}”' in summary, header
    assert "103 other columns of the file are not used:" in summary  # (its Company column is: D-267)
    offered = re.search(r"Load ([\d,]+) accounts</button>", summary)
    assert summary.count("<tr>") == 1 + 5 and offered
    assert store.chart_accounts() == []
    assert "Choose the file" not in page.split('id="chart"', 1)[1].split("</section>")[0]
    page = follow(client, client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE))
    assert _accounts(store) > 0 and 'id="chart-said"' in page and 'id="chart-summary"' not in page
    assert offered.group(1) == f"{_accounts(store):,}"  # the accounts it loads, not its rows
    gone = client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE)
    assert gone.status_code == 400 and gone.json()["error"] == jde_files.LOADED  # loaded once


def test_a_file_without_a_column_is_named_and_another_report_is_sent_to_its_card(client, store, exports):
    """No "load it anyway": a file is the report with every column it needs, or it is not loaded; dropped on the
    wrong card, it says which card it goes on."""
    whole = (exports / made.CHART_FILE).read_bytes()
    cut = _shuffled(whole, "Object Account")
    token = _token(client.post("/jde-files/chart/upload", files={"file": ("cut.xlsx", cut)}, headers=PAGE))
    summary = client.get(f"/jde-files?chart={token}").text.split('id="chart-summary"', 1)[1].split("</section>")[0]
    assert "Not loaded: this file has no “Object Account” (object account) column" in summary
    assert 'role="alert"' in summary and "missing: “Object Account”" in summary
    assert "accounts</button>" not in summary
    checklist = client.get(f"/jde-files?chart={token}").text.split('id="checklist"', 1)[1].split("</section>")[0]
    assert "The file chosen cannot be loaded" in checklist
    token = _token(_send(client, "/jde-files/chart/upload", exports, made.HEADERS_FILE))
    summary = client.get(f"/jde-files?chart={token}").text.split('id="chart-summary"', 1)[1].split("</section>")[0]
    assert (
        "It looks like JD Edwards&#39; voucher list (the supplier ledger inquiry&#39;s grid): load it under 5. "
        "Invoices already in JD Edwards."
    ) in summary
    refused = client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and "load it under 5. Invoices already in JD Edwards." in refused.json()["error"]
    assert store.chart_accounts() == []


def test_the_supplier_master_and_the_voucher_list_show_their_columns_and_first_rows(client, exports):
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.SUPPLIERS_FILE))
    summary = client.get(f"/jde-files?suppliers={token}").text.split('id="suppliers-summary"', 1)[1]
    assert "JD Edwards&#39; supplier master export: every column it needs is here." in summary
    assert "“Address Number”" in summary and "not in this file (optional)" in summary
    assert "Individual Tax ID" in summary.split("not used:", 1)[1].split("</p>", 1)[0]
    token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
    summary = client.get(f"/jde-files?vouchers={token}").text.split('id="vouchers-summary"', 1)[1]
    assert '<th scope="col">Gross Amount</th>' in summary and re.search(r"Load [\d,]+ vouchers?</button>", summary)


def test_in_a_browser_a_shuffled_chart_is_shown_then_loaded_and_one_without_a_column_is_refused(
    chromium, store, exports, tmp_path
):
    from tests.browser import browser_on

    whole = (exports / made.CHART_FILE).read_bytes()
    (tmp_path / "mixed.xlsx").write_bytes(_shuffled(whole))
    (tmp_path / "no_pe.xlsx").write_bytes(_shuffled(whole, "P E"))
    with browser_on(chromium, create_app(web_settings(), store, start_reader=False)) as (browser, base):
        errors: list[str] = []
        for width in (1366, 683, 390):
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/jde-files")
            box = page.locator("#chart input[type=file]")
            box.set_input_files(str(tmp_path / "no_pe.xlsx"))
            assert "no_pe.xlsx" in page.locator("#chart [data-imp-chosen]").inner_text()
            page.locator("#chart .imp-upload button[type=submit]").click()
            page.wait_for_selector("#chart-summary")
            verdict = page.locator("#chart-summary [role=alert]").inner_text()
            assert "this file has no “P E” (posting edit code) column" in verdict, width
            assert page.locator("#chart-summary button.primary").count() == 0
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            page.locator("#chart-summary a", has_text="Choose another file").click()
            page.wait_for_selector("#chart input[type=file]", state="attached")
            page.locator("#chart input[type=file]").set_input_files(str(tmp_path / "mixed.xlsx"))
            page.locator("#chart .imp-upload button[type=submit]").click()
            page.wait_for_selector("#chart-summary")
            assert "every column it needs is here." in page.locator("#chart-summary").inner_text()
            assert page.locator("#chart-summary .imp-check li.ok").count() == 7  # (and its Company column: D-267)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            if width == 390:
                assert store.chart_accounts() == []
                page.locator("#chart-summary button.primary").click()
                page.wait_for_selector("#chart-said")
                said = page.locator("#chart-said").inner_text()  # what was done, then the next file to load
                assert "accounts on" in said and "Next: 2. Business units" in said
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.close()
        assert errors == [] and _accounts(store) > 0


def test_a_column_name_a_report_has_twice_says_which_and_dates_show_as_dates(client, store, exports):
    """B-2426: the journal's columns read "Number … Number" and the vendor information list's "Business Unit,
    Business Unit", its preview "Document type as “Number”" and "Supplier number as “Number”"; the voucher list's
    first rows showed its dates as "2024-01-11 00:00:00", and the vendor information list labelled its address lines
    "Address2", "Address3"."""
    page = client.get("/jde-files").text
    journal = page.split('id="cols-journal"', 1)[1].split("</details>", 1)[0]
    assert ">Number (document type)</span>" in journal and ">Number (supplier number)</span>" in journal
    info = page.split('id="cols-vendor_info"', 1)[1].split("</details>", 1)[0]
    assert (
        ">Business Unit (business unit number)</span>" in info and ">Business Unit (business unit name)</span>" in info
    )
    assert "Address2" not in info and "<b>Address line 2</b>" in info
    token = _token(_send(client, "/jde-files/journal/upload", exports, made.JOURNAL_FILE))
    summary = client.get(f"/jde-files?journal={token}").text.split('id="journal-summary"', 1)[1]
    assert (
        '<b>Document type</b> <span class="muted">as</span> “Number” <span class="muted">(the 1st of 2 by that name)'
        in summary
    )
    assert (
        '<b>Supplier number</b> <span class="muted">as</span> “Number” <span class="muted">(the 2nd of 2 by that name)'
        in summary
    )
    token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
    summary = client.get(f"/jde-files?vouchers={token}").text.split('id="vouchers-summary"', 1)[1]
    assert " 00:00:00" not in summary and re.search(r"<td>2024-\d\d-\d\d</td>", summary)


# --- The right report with every column it needs, or nothing (the pilot tester's rule) ------------------------------


def _grid(data: bytes) -> list[list]:
    return [list(row) for row in openpyxl.load_workbook(io.BytesIO(data)).active.iter_rows(values_only=True)]


def _book(*sheets: tuple[str, list[list]]) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title, rows in sheets:
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _without(rows: list[list], header: str) -> list[list]:
    at = rows[0].index(header)
    return [[cell for i, cell in enumerate(row) if i != at] for row in rows]


def _look_of(client, card: str, name: str, data: bytes) -> tuple[str, str]:
    """(the token, the card's summary as the page shows it) of a file uploaded on ``card``."""
    token = _token(client.post(f"/jde-files/{card}/upload", files={"file": (name, data)}, headers=PAGE))
    page = client.get(f"/jde-files?{card}={token}").text
    return token, page.split(f'id="{card}-summary"', 1)[1].split("</section>", 1)[0]


def test_a_journal_without_its_remark_column_is_refused_naming_it_not_read_by_position(client, store, exports):
    """B-2407: with the Remark column removed the card said "The file has no header row", offered Load and read the
    file by the report's positions: supplier numbers became names, no remark was kept."""
    rows = list(csv.reader(io.StringIO((exports / made.JOURNAL_FILE).read_text("utf-8-sig"))))
    at = next(i for i, row in enumerate(rows) if "Remark" in [cell.strip() for cell in row])
    remark = [cell.strip() for cell in rows[at]].index("Remark")
    cut = [[cell for i, cell in enumerate(row) if i != remark] for row in rows]
    text = io.StringIO()
    csv.writer(text, lineterminator="\r\n").writerows(cut)
    token = _token(_send_bytes(client, "/jde-files/journal/upload", "journal.csv", text.getvalue().encode()))
    summary = client.get(f"/jde-files?journal={token}").text.split('id="journal-summary"', 1)[1]
    summary = summary.split("</section>", 1)[0]
    assert "no header row" not in summary and "“Remark”" in summary and 'role="alert"' in summary
    refused = client.post("/jde-files/journal/load", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and "no “Remark” column" in refused.json()["error"]
    assert store.journal_files() == []


def _send_bytes(client, path: str, name: str, data: bytes):
    return client.post(path, files={"file": (name, data)}, headers=PAGE)


def test_a_needed_column_named_twice_is_refused_naming_it(client, store, exports):
    """B-2408: a junk column named as a needed one, before it, was the one read: the chart was replaced by its 179
    rows on business unit "ZZZ", and every supplier was named "ZZZ"."""
    rows = _grid((exports / made.CHART_FILE).read_bytes())
    doubled = [["Business Unit" if i == 0 else "ZZZ", *row] for i, row in enumerate(rows)]
    token, summary = _look_of(client, "chart", "chart.xlsx", _book(("Sheet1", doubled)))
    assert "more than one column named “Business Unit”" in summary and 'role="alert"' in summary
    refused = client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and "“Business Unit”" in refused.json()["error"]
    assert store.chart_accounts() == []
    rows = _grid((exports / made.SUPPLIERS_FILE).read_bytes())
    doubled = [["Alpha Name" if i == 0 else "ZZZ", *row] for i, row in enumerate(rows)]
    token, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", doubled)))
    assert "more than one column named “Alpha Name”" in summary
    refused = client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and "“Alpha Name”" in refused.json()["error"]
    assert store.master_vendors() == []
    token, summary = _look_of(
        client, "suppliers", made.VENDOR_INFO_FILE, (exports / made.VENDOR_INFO_FILE).read_bytes()
    )
    assert 'role="alert"' not in summary  # (the list's own two "Business Unit" columns: read both)


def test_a_vendor_information_list_with_a_needed_column_named_twice_is_not_loaded(client, store, exports):
    """B-2462: the vendor information list with a junk "Company Name" column before its own was refused on its card,
    but its Load checked only that rows were read: a POST of the token loaded every supplier as "ZZZ"."""
    rows = _grid((exports / made.VENDOR_INFO_FILE).read_bytes())
    at = next(i for i, row in enumerate(rows) if "Company Name" in [str(cell).strip() for cell in row])
    doubled = [["Company Name" if i == at else "ZZZ" if i > at else "", *row] for i, row in enumerate(rows)]
    token, summary = _look_of(client, "suppliers", "info.xlsx", _book(("Sheet1", doubled)))
    assert "more than one column named “Company Name”" in summary and 'role="alert"' in summary
    refused = client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and "“Company Name”" in refused.json()["error"]
    assert store.master_vendors() == []


def test_the_vendor_information_list_without_a_column_is_judged_as_itself(client, store, exports):
    """B-2410: the vendor information list without its Tax ID column was judged as the supplier master: the message
    named Alpha Name and Address Number, columns the list never has."""
    rows = _without(_grid((exports / made.VENDOR_INFO_FILE).read_bytes()), "Tax ID")
    token, summary = _look_of(client, "suppliers", "info.xlsx", _book(("Sheet1", rows)))
    assert "“Tax ID”" in summary and "vendor information list" in summary
    assert "Alpha Name" not in summary.split('role="alert"', 1)[1].split("</div>", 1)[0]
    refused = client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE)
    assert refused.status_code == 400 and "“Tax ID”" in refused.json()["error"]
    assert store.master_vendors() == []


def test_title_rows_with_a_print_date_above_the_column_names_are_read_on_every_card(client, store, exports):
    """B-2411: two cells on a title row (the report's title and its print date) above the column names: cards 1 and
    2 read the file, cards 3 and 5 refused it as missing every column."""
    titled = [["MAPLE RIDGE HOLDINGS LTD."], ["Supplier Master", None, None, "11/12/2026"], []]
    for card, name, then in (("suppliers", made.SUPPLIERS_FILE, lambda: len(store.master_vendors()) == 40),
                             ("suppliers", made.VENDOR_INFO_FILE, lambda: store.vendor_info_count() == 55),
                             ("vouchers", made.HEADERS_FILE, lambda: store.erp_register_count() > 0)):  # fmt: skip
        rows = [*titled, *_grid((exports / name).read_bytes())]
        token, summary = _look_of(client, card, name, _book(("Sheet1", rows)))
        assert 'role="alert"' not in summary, name
        follow(client, client.post(f"/jde-files/{card}/load", data={"token": token}, headers=PAGE))
        assert then(), name


def test_the_journal_dropped_on_another_card_is_named_with_its_card(client, store, exports):
    """B-2412: the Transaction Journal (CSV) dropped on cards 1, 2, 3 and 5 said "upload .xlsx" or "could not be read
    as a spreadsheet"."""
    for card in ("chart", "units", "suppliers", "vouchers"):
        answer = _send(client, f"/jde-files/{card}/upload", exports, made.JOURNAL_FILE)
        assert answer.status_code == 400, card
        said = answer.json()["error"]
        assert "Transaction Journal" in said and "under 4. Past invoice coding" in said, card


def test_the_journal_saved_as_a_workbook_is_told_to_be_saved_as_csv(client, store, exports):
    """B-2413: the journal saved as .xlsx on its own card was "not a Transaction Journal ... It looks like JD
    Edwards' Transaction Journal ...: load it under 4"."""
    rows = list(csv.reader(io.StringIO((exports / made.JOURNAL_FILE).read_text("utf-8-sig"))))
    answer = _send_bytes(client, "/jde-files/journal/upload", "journal.xlsx", _book(("Sheet1", rows)))
    assert answer.status_code == 400 and answer.json()["error"] == jde_files.JOURNAL_XLSX
    assert "not a Transaction Journal" not in jde_files.JOURNAL_XLSX and "CSV" in jde_files.JOURNAL_XLSX


def test_a_report_on_a_workbooks_second_sheet_is_read_there_or_the_sheet_is_named(client, store, exports):
    """B-2414: the report on the workbook's second sheet (a notes sheet first) was refused as missing its columns,
    with no word of sheets."""
    notes = ("Notes", [["Exported by", "me"]])
    rows = _grid((exports / made.CHART_FILE).read_bytes())
    token, summary = _look_of(client, "chart", "chart.xlsx", _book(notes, ("Data", rows)))
    assert "first sheet (“Notes”)" in summary and "sheet “Data”" in summary
    assert store.chart_accounts() == []
    rows = _grid((exports / made.VENDOR_INFO_FILE).read_bytes())
    answer = _send_bytes(client, "/jde-files/suppliers/upload", "info.xlsx", _book(notes, ("Data", rows)))
    summary = client.get(f"/jde-files?suppliers={_token(answer)}").text.split('id="suppliers-summary"', 1)[1]
    assert "sheet “Data”" in summary.split("</section>", 1)[0]
    rows = _grid((exports / made.HEADERS_FILE).read_bytes())
    token, summary = _look_of(client, "vouchers", "vouchers.xlsx", _book(notes, ("Data", rows)))
    assert 'role="alert"' not in summary
    follow(client, client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE))
    assert store.erp_register_count() > 0


def test_a_vouchers_own_grid_says_what_it_is_and_the_grid_the_card_wants(client, store, exports):
    """B-2415: a voucher's G/L distribution, pay items or payment history on cards 3 and 5 was told to "add the
    columns to the grid"."""
    for grid in ("gl_distribution", "pay_items", "payment_history"):
        name = f"voucher_split_{grid}.xlsx"
        for card in ("suppliers", "vouchers"):
            token, summary = _look_of(client, card, name, (exports / name).read_bytes())
            said = summary.split('role="alert"', 1)[1].split("</div>", 1)[0]
            assert str(escape(import_specs.VOUCHER_GRIDS[grid])) in said and "Supplier Ledger Inquiry" in said, name
            assert "Add the column" not in said, name
            refused = client.post(f"/jde-files/{card}/load", data={"token": token}, headers=PAGE)
            assert refused.status_code == 400 and "Supplier Ledger Inquiry" in refused.json()["error"], name
    assert store.master_vendors() == [] and store.erp_register_count() == 0


def test_an_upload_gone_says_so_in_one_way_and_a_second_load_says_it_was_loaded(client, store, exports):
    """B-2416: "That upload has expired" here and "That upload is no longer here" there; a second Load after one
    that worked said it had expired."""
    for card in ("chart", "suppliers", "journal", "vouchers"):
        gone = client.post(f"/jde-files/{card}/load", data={"token": "nothing"}, headers=PAGE)
        assert gone.status_code == 400 and gone.json()["error"] == files.GONE, card
        page = client.get(f"/jde-files?{card}=nothing").text
        assert "That upload is no longer here" in page and "expired" not in page, card
    _load_chart(client, exports)
    for card, name in (("suppliers", made.SUPPLIERS_FILE), ("journal", made.JOURNAL_FILE),
                       ("vouchers", made.HEADERS_FILE), ("chart", made.CHART_FILE)):  # fmt: skip
        token = _token(_send(client, f"/jde-files/{card}/upload", exports, name))
        follow(client, client.post(f"/jde-files/{card}/load", data={"token": token}, headers=PAGE))
        again = client.post(f"/jde-files/{card}/load", data={"token": token}, headers=PAGE)
        assert again.status_code == 400 and again.json()["error"] == jde_files.LOADED, card


def test_an_empty_file_is_said_to_be_empty(client, store):
    """B-2417: a 0-byte .xlsx was "not an Excel workbook", an empty workbook "add the columns to the grid"."""
    empty_book = _book(("Sheet1", []))
    for card in ("chart", "units", "suppliers", "vouchers"):
        nothing = _send_bytes(client, f"/jde-files/{card}/upload", "export.xlsx", b"")
        assert nothing.status_code == 400 and nothing.json()["error"] == files.EMPTY, card
        answer = _send_bytes(client, f"/jde-files/{card}/upload", "export.xlsx", empty_book)
        said = answer.json()["error"] if answer.status_code == 400 else client.get(
            f"/jde-files?{card}={_token(answer)}").text  # fmt: skip
        assert str(escape(files.EMPTY)) in said or files.EMPTY in said, card
        assert "Add the column" not in said, card
    nothing = _send_bytes(client, "/jde-files/journal/upload", "journal.csv", b"")
    assert nothing.status_code == 400 and nothing.json()["error"] == files.EMPTY


def test_a_supplier_master_with_no_rows_or_no_number_column_has_no_way_round_to_vendors(client, store, exports):
    """B-2406: the supplier master without its Address Number column (or the voucher list without Gross Amount) was
    offered "Pick the columns on Vendors" ("Exports"), where it went in: 40 vendors with no number. A header-only
    supplier master added "Another ERP's supplier list is loaded on Vendors"."""
    rows = _grid((exports / made.SUPPLIERS_FILE).read_bytes())
    for data in (_book(("Sheet1", _without(rows, "Address Number"))), _book(("Sheet1", rows[:1]))):
        _token_, summary = _look_of(client, "suppliers", "suppliers.xlsx", data)
        assert "/vendors?file=" not in summary and "Another ERP" not in summary
    rows = _grid((exports / made.HEADERS_FILE).read_bytes())
    _token_, summary = _look_of(client, "vouchers", "vouchers.xlsx", _book(("Sheet1", _without(rows, "Gross Amount"))))
    assert "/exports?register=" not in summary and "“Gross Amount”" in summary


def _card_of(client, card: str, token: str) -> str:
    return client.get(f"/jde-files?{card}={token}").text.split(f'id="{card}-summary"', 1)[1].split("</section>")[0]


def test_each_load_button_says_what_it_loads_and_what_that_replaces_or_adds_to(client, store, exports, charted):
    """B-2421: with a chart loaded, "Load 250 rows as the chart" (its 250 rows were 230 accounts, and that it
    replaces the chart whole was under a closed "What the chart holds"); "Load these business units" with no count;
    a supplier master loaded again, "40 suppliers to load", not saying they are updated, none added or removed."""
    fill_from(store, charted)
    accounts, units = _accounts(store), len(store.business_units())
    card = _card_of(client, "chart", _token(_send(client, "/jde-files/chart/upload", exports, made.CHART_FILE)))
    assert f"Load {accounts:,} accounts</button>" in card
    assert (
        f"Replaces the accounts of the companies in this file (its Company column) among the {accounts:,} "
        "accounts loaded now, the other companies&#39; kept"
    ) in card  # (D-267)
    card = _card_of(client, "units", _token(_send(client, "/jde-files/units/upload", exports, made.UNITS_FILE)))
    assert f"Load {units:,} business units</button>" in card and f"among the {units:,} business units loaded" in card
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.SUPPLIERS_FILE))
    assert "Updates the" not in _card_of(client, "suppliers", token)  # (nothing loaded yet: nothing to update)
    follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
    suppliers = len(store.master_vendors())
    card = _card_of(client, "suppliers", _token(_send(client, "/jde-files/suppliers/upload", exports,
                                                      made.SUPPLIERS_FILE)))  # fmt: skip
    assert f"Load {suppliers:,} suppliers</button>" in card
    assert f"Updates the {suppliers:,} suppliers loaded already and adds 0: no supplier is removed." in card
    token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
    follow(client, client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE))
    card = _card_of(client, "vouchers", _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE)))
    assert f"Replace the list loaded now, {store.erp_register_count():,} vouchers (otherwise" in card


def test_a_load_says_what_it_did_in_one_line_then_the_next_file_and_the_meals_accounts_on_its_card(
        client, store, exports):  # fmt: skip
    """B-2424: a chart's load said "230 accounts" and "250 added" in one list of a dozen lines, the business units'
    repeated "GL accounts: 117 now (0 added…)", and nothing said what to load next; the meals accounts to tick were
    at the top of the page, off screen once the page went to the card."""
    page = _upload_and_load(client, "chart", made.CHART_FILE, (exports / made.CHART_FILE).read_bytes())
    said = page.split('id="chart-said"', 1)[1].split("</div></div>", 1)[0]
    head = said.split('class="imp-done-head"><b>', 1)[1].split("</b>", 1)[0]
    assert head.startswith("Read ") and f"{_accounts(store):,} accounts" in head
    assert 'Next: <a href="#units">2. Business units</a>' in said and "<details" in said and " rows added" in said
    card = page.split('id="chart"', 1)[1].split("</section>", 1)[0]
    gl, cc = len(store.list_accounts("gl_accounts")), len(store.list_accounts("cost_centers"))
    assert 'id="meals-accounts"' in card and f"lists {gl:,} GL accounts" in card and f"{cc:,} cost centers" in card
    assert 'id="meals-accounts"' not in page.split('id="checklist"', 1)[1].split("</section>", 1)[0]
    assert "No meals account ticked yet" in page.split('id="checklist"', 1)[1].split("</section>", 1)[0]
    page = _upload_and_load(client, "units", made.UNITS_FILE, (exports / made.UNITS_FILE).read_bytes())
    said = page.split('id="units-said"', 1)[1].split("</div></div>", 1)[0]
    assert 'Next: <a href="#suppliers">3. Suppliers</a>' in said
    assert "GL accounts:" not in said.split("<details", 1)[0]  # (folded with the rest)


def test_the_journal_is_summed_up_in_three_lines_with_the_rest_folded_and_its_count_said(
    client, store, exports, charted
):
    """B-2422 and B-2427: the journal's preview was some twenty lines ("Object 2110 closes 103 of 119 vouchers that
    balance…") with Load far below them and no count of what was read; "add up to the Grand Total: debits 383,307.80
    and credits 383,423.04" read as a contradiction; and a journal loaded already said "nothing is loaded yet" beside
    "This file is loaded already"."""
    fill_from(store, charted)
    token = _token(_send(client, "/jde-files/journal/upload", exports, made.JOURNAL_FILE))
    summary = client.get(f"/jde-files?journal={token}").text.split('id="journal-summary"', 1)[1].split("</section>")[0]
    seen = journal_cmd.look(store, (exports / made.JOURNAL_FILE).read_bytes(), made.JOURNAL_FILE)
    lines, vouchers = seen.journal.totals.lines, seen.journal.totals.vouchers
    assert (
        f"<b>{made.JOURNAL_FILE}</b> · {lines:,} lines on {vouchers:,} vouchers · this file is not loaded yet."
        in summary
    )
    brief = summary.split('id="journal-brief">', 1)[1].split("</ul>", 1)[0]
    assert brief.count("<li>") == 3 and "matching the report&#39;s Grand Total" in brief and "To learn from: " in brief
    folded = summary.split("<details", 1)[1].split("</details>", 1)[0]
    assert "Object 2110 closes" in folded and "Object 2110 closes" not in summary.split("<details", 1)[0]
    assert "add up to the report" not in summary and "No row is missing" in folded
    assert summary.index("Load this journal") < summary.index("<details")
    follow(client, client.post("/jde-files/journal/load", data={"token": token}, headers=PAGE))
    token = _token(_send(client, "/jde-files/journal/upload", exports, made.JOURNAL_FILE))
    summary = client.get(f"/jde-files?journal={token}").text.split('id="journal-summary"', 1)[1].split("</section>")[0]
    assert "This file is loaded already" in summary and "not loaded yet" not in summary
    assert f"{lines:,} lines on {vouchers:,} vouchers · loaded already." in summary


def test_the_cards_say_what_each_way_of_loading_does_not_that_a_newer_file_replaces_the_chart_whole(
    client, store, charted
):
    """The chart card said "A newer export replaces the chart whole." under what the chart holds, though its own load
    replaces only the companies a file has and jde import merges a pull by account (B-3278, B-3304); the business
    units, the G/L lines and the voucher list said less than their loads do (B-3270, B-3259, B-3257). B-3401."""
    fill_from(store, charted)
    page = client.get("/jde-files").text
    holds = page.split("What the chart holds", 1)[1].split('id="chart-tally"', 1)[0]
    assert "replaces the chart whole" not in holds
    assert "on this card, or a workbook by Load all, replaces the accounts of the companies it has" in holds
    assert "jde import merges a pull into the chart by account" in holds and "--mode replace" in holds
    units = page.split('id="units"', 1)[1].split("</section>", 1)[0]
    assert "jde import merges a pull into them by their code" in units
    assert "jde import" in import_specs.CHART.more and "by account" in import_specs.CHART.more
    assert "by their code" in import_specs.UNITS.more and "jde import" in import_specs.UNITS.more
    assert "A second file adds to the first" not in import_specs.GL_LINES.more
    assert "line number" in import_specs.GL_LINES.more
    assert "pay item" in import_specs.VOUCHERS.more and "Replace" in import_specs.VOUCHERS.more
    for spec in (
        import_specs.PAYMENT_TERMS,
        import_specs.TAX_AREAS,
        import_specs.COMPANIES,
        import_specs.AAIS,
        import_specs.FISCAL,
    ):  # (each still taken whole from its file, every way it is loaded)
        assert "whole" in spec.more, spec.key


def test_each_reports_card_is_named_as_the_page_numbers_it():
    """(A message sends a file to its card by ``ImportSpec.card``: the page's own number and title.)"""
    for n, (card, (title, keys)) in enumerate(jde_files.CARDS.items(), start=1):
        for key in keys:
            assert import_specs.SPECS[key].card == f"{n}. {title}", (card, key)


def test_one_name_for_the_voucher_list_and_one_word_for_the_last_button_on_every_import(client, store):
    """B-2425: the voucher list was "Vouchers already in JD Edwards" (Load, "Replace the list loaded now") on JD
    Edwards files, "Invoices already in the ERP" (Import, "Replace the invoices already imported") on Exports and
    "bills" on the page of what is loaded; the last button was Load, Import, Apply or Teach by page. JD Edwards' words
    on both pages: "Invoices already in JD Edwards" ("your ERP" on Exports for another system's list)."""
    store.set_setting(SHOW_JDE, "0")  # (another system's list on Exports)
    assert "Invoices already in your ERP" in client.get("/exports").text
    store.set_setting(SHOW_JDE, "1")
    assert "5. Invoices already in JD Edwards" in client.get("/jde-files").text
    assert "Invoices already in JD Edwards" in client.get("/exports").text
    loaded = client.get("/jde-files/loaded/vouchers").text
    assert "Invoices already in JD Edwards" in loaded and "Vouchers already" not in loaded and " bills" not in loaded
    for path in ("/jde-files", "/accounts?tab=gl", "/accounts?tab=bank", "/vendors", "/purchase-orders", "/exports",
                 "/learning?teach=1", "/settings/jde"):  # fmt: skip
        page = client.get(path).text
        assert "click Load." in page and not re.search(r"click (Import|Teach|Apply)\b", page), path


# --- The voucher list: read once, as the chart's reader reads a long export, loaded as on Exports -------------------


def _vouchers_page(client, items, name: str = "vouchers.xlsx", cut: bool = False) -> str:
    """The token of a voucher list of these pay items uploaded on card 5 (its totals row left off: ``cut``)."""
    from tests.jde_exports import voucher_headers

    data = voucher_headers(items)
    if cut:
        data = _book(("Sheet1", _grid(data)[:-1]))
    return _token(_send_bytes(client, "/jde-files/vouchers/upload", name, data))


def test_a_years_voucher_list_too_large_for_a_spreadsheet_is_read_as_the_charts_reader_reads_it(
        client, store, exports, monkeypatch):  # fmt: skip
    """B-2433: a year's voucher list as .xlsx (22,137 pay items: 46.7 MB unzipped) was refused on card 5 and on
    Exports by the 20 MB a sheet of any other upload may unzip to, as "it may be damaged"; as CSV it loaded in 3 s.
    It is read a row at a time within the chart reader's own bounds (``core/chart_file``); a file over any bound is
    "too large", told to be saved as CSV, never "damaged"."""
    monkeypatch.setattr(files.triage, "sheet_unzips_too_big", lambda content: True)
    token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
    assert "JD Edwards&#39; voucher list: " in _card_of(client, "vouchers", token)
    page = follow(client, client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE))
    assert store.erp_register_count() > 0 and "vouchers of JD Edwards known now." in page
    sent = _send(client, "/exports/register/upload", exports, made.HEADERS_FILE)
    assert sent.status_code == 200 and "JD Edwards&#39; voucher list: " in client.get(sent.json()["redirect"]).text
    assert "too large" in files.TOO_BIG_UNZIPPED and "CSV" in files.TOO_BIG_UNZIPPED
    assert "damaged" not in files.TOO_BIG_UNZIPPED + files.TOO_BIG
    terms = _terms_book()  # (no long export, D-366: 20 MB)
    refused = client.post("/jde-files/terms/upload-table", files={"file": ("terms.xlsx", terms)}, headers=PAGE)
    assert refused.status_code == 400 and refused.json()["error"] == files.TOO_BIG_UNZIPPED
    monkeypatch.setattr(jde_files.chart_file, "SHEET_MOST", 1000)  # over the chart reader's bound too
    refused = _send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE)
    assert refused.status_code == 400 and refused.json()["error"] == files.TOO_BIG_UNZIPPED


def test_the_voucher_cards_merge_goes_a_part_at_a_time_and_loaded_again_changes_nothing(
        client, store, exports, monkeypatch):  # fmt: skip
    """Card 5's voucher list merged into the vouchers kept a few vouchers at a time, each part read, merged and
    written in one transaction (another writer waits for one part only); the same list loaded again keeps the same
    vouchers (B-3430)."""
    from ap_coder.erp import registers
    from ap_coder.ops import jde_loads

    real, parts = registers.PayItems.rows, []

    def counted(self, keys, names, stored=None):
        parts.append(len(keys))
        return real(self, keys, names, stored)

    monkeypatch.setattr(jde_loads, "MERGED_AT_ONCE", 9)
    monkeypatch.setattr(jde_loads, "BETWEEN_HOLDS", 0)
    monkeypatch.setattr(registers.PayItems, "rows", counted)
    seen = []
    for _again in range(3):
        token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
        parts.clear()  # (its look on upload reads it whole, writing nothing)
        page = follow(client, client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE))
        seen.append((store.erp_register_count(), sorted((b["number_key"], b["total"]) for b in store.erp_register())))
        assert f"{seen[-1][0]:,} vouchers of JD Edwards known now." in page
    assert len(parts) > 4 and max(parts) == 9 and seen[0] == seen[1] == seen[2] and seen[0][0] > 9, parts


def _exports_vouchers(client, exports) -> object:
    """JD Edwards' voucher list uploaded on Exports and loaded into "Invoices already in your ERP": the page."""
    sent = _send(client, "/exports/register/upload", exports, made.HEADERS_FILE)
    register = re.search(r"register=([^&#]+)", sent.json()["redirect"]).group(1)
    return client.post("/exports/register/import", data={"file": register}, headers=PAGE)


def test_exports_voucher_list_is_merged_a_part_at_a_time_as_the_card_merges_it(client, store, exports, monkeypatch):
    """Exports' "Invoices already in your ERP" upload of JD Edwards' voucher list merged the whole list in one
    transaction, so a colleague approving meanwhile waited for all of it. It now merges a few vouchers at a time,
    each part read, merged and written in one transaction, as card 5 and Load all do: another writer waits for one
    part, the vouchers kept are those of the list merged in one go, loaded again they change nothing, and a load
    stopped between parts and loaded again is one clean load (B-3448)."""
    from ap_coder.erp import registers
    from ap_coder.ops import jde_loads

    real, parts = registers.PayItems.rows, []

    def counted(self, keys, names, stored=None):
        parts.append(len(keys))
        if stop[0] and parts.count(9) == stop[0]:  # (the upload's look reads the list whole)
            raise RuntimeError("stopped")  # (as the server stopped between two parts)
        if other and parts.count(9) == 1 and len(keys) == 9:  # (the write lock held: the writer starts and waits)
            other[0].start()
            time.sleep(0.4)
        return real(self, keys, names, stored)

    def writer() -> None:
        conn = sqlite3.connect(store.path, timeout=20)
        conn.execute("BEGIN IMMEDIATE")
        got.append(parts.count(9))
        conn.rollback()
        conn.close()

    def kept():
        return sorted((b["number_key"], b["total"], b["vendor_name"]) for b in store.erp_register())

    monkeypatch.setattr(jde_loads, "BETWEEN_HOLDS", 0)
    monkeypatch.setattr(registers.PayItems, "rows", counted)
    stop, other = [0], []
    monkeypatch.setattr(jde_loads, "MERGED_AT_ONCE", 10**6)
    follow(client, _exports_vouchers(client, exports))
    in_one_go = kept()
    store.clear_erp_register(actor="test")
    monkeypatch.setattr(jde_loads, "MERGED_AT_ONCE", 9)
    stop[0] = 3  # (the third part of the next load)
    assert _exports_vouchers(client, exports).status_code == 400  # (said loaded only in part: B-3450)
    assert len(kept()) == 18 < len(in_one_go), parts
    stop[0] = 0
    seen, got = [], []
    for again in range(2):
        parts.clear()
        if not again:  # (a colleague's write meanwhile gets in once the first part is written)
            other = [threading.Thread(target=writer)]
            monkeypatch.setattr(jde_loads, "BETWEEN_HOLDS", 0.15)
        follow(client, _exports_vouchers(client, exports))
        if other:
            other[0].join(20)
            other.clear()
            monkeypatch.setattr(jde_loads, "BETWEEN_HOLDS", 0)
        seen.append(kept())
        assert len(parts) > 4 and max(parts[1:]) == 9, parts  # (the first: the upload's look, the list whole)
    assert got and got[0] <= 2, (got, parts)
    assert seen[0] == seen[1] == in_one_go and len(in_one_go) > 9


@pytest.mark.parametrize("failure", ["busy", "error"])
def test_a_voucher_list_merge_that_fails_partway_says_what_is_kept_and_that_loading_it_again_finishes_it(
        client, store, exports, monkeypatch, failure):  # fmt: skip
    """A voucher list merged a part at a time that fails partway (the database busy past its wait, or another error)
    keeps the parts before; card 5, Load all and Exports showed only the error ("nothing was saved", or "Something
    went wrong"). Each now says the list was loaded only in part, how many of its vouchers are kept, and that the same
    file loaded again finishes it without changing them twice; it does (B-3450)."""
    import html
    import sqlite3

    from ap_coder.erp import registers
    from ap_coder.ops import jde_loads

    real, parts, fail = registers.PayItems.rows, [], [False]

    def failing(self, keys, names, stored=None):
        parts.append(len(keys))
        if fail[0] and parts.count(7) == 3:  # (the third part; the upload's look reads the list whole)
            raise sqlite3.OperationalError("database is locked") if failure == "busy" else RuntimeError("made to fail")
        return real(self, keys, names, stored)

    def kept():
        return sorted((b["number_key"], b["total"]) for b in store.erp_register())

    def card(token=""):
        token = token or _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
        return token, client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE)

    def on_exports(token=""):
        if not token:
            sent = _send(client, "/exports/register/upload", exports, made.HEADERS_FILE)
            token = re.search(r"register=([^&#]+)", sent.json()["redirect"]).group(1)
        return token, client.post("/exports/register/import", data={"file": token}, headers=PAGE)

    def load_all(_token=""):
        sent = client.post("/jde-files/workbook/upload", files={"file": ("book.xlsx", (exports / made.HEADERS_FILE)
                                                                         .read_bytes())}, headers=PAGE)  # fmt: skip
        token = re.search(r"workbook=([^&#]+)", sent.json()["redirect"]).group(1)
        return "", client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE)

    monkeypatch.setattr(jde_loads, "BETWEEN_HOLDS", 0)
    monkeypatch.setattr(registers.PayItems, "rows", failing)
    follow(client, card()[1])
    clean = kept()
    monkeypatch.setattr(jde_loads, "MERGED_AT_ONCE", 7)
    for load in (card, on_exports, load_all):
        store.clear_erp_register(actor="test")
        parts.clear()
        fail[0] = True
        token, answer = load()
        said = answer.json().get("error") if answer.status_code == 400 else html.unescape(follow(client, answer))
        assert len(kept()) == 14 < len(clean), (load.__name__, len(kept()))
        assert f"loaded only in part: {'the database was busy' if failure == 'busy' else 'an error stopped it'}" in said
        assert f"Its first 14 of {len(clean)} vouchers are merged and kept; the rest are not loaded yet. Load the " \
               "same file again to finish" in said, (load.__name__, said)  # fmt: skip
        fail[0] = False
        follow(client, load(token)[1])
        assert kept() == clean, load.__name__


def test_replace_is_refused_for_a_voucher_list_that_may_be_cut_short(client, store):
    """B-2434: Replace ticked on card 5 with a list whose totals row is missing (or not the sum of its rows) took the
    list loaded from 20,000 vouchers to 18,193, while its words said a voucher it does not show is never taken off.
    Replace is refused for such a list, saying why, on card 5 and on Exports; loaded without Replace, it adds."""
    from tests.jde_exports import sample_pay_items, voucher_headers

    page = follow(client, client.post("/jde-files/vouchers/load", data={"token": _vouchers_page(
        client, sample_pay_items())}, headers=PAGE))  # fmt: skip
    before = store.erp_register_count()
    assert before == 5, page
    token = _vouchers_page(client, sample_pay_items()[:2], cut=True)
    refused = client.post("/jde-files/vouchers/load", data={"token": token, "replace": "1"}, headers=PAGE)
    assert refused.status_code == 400 and "cut short" in refused.json()["error"] and store.erp_register_count() == 5
    cut = _book(("Sheet1", _grid(voucher_headers(sample_pay_items()[:2]))[:-1]))
    sent = client.post("/exports/register/upload", files={"file": ("v.xlsx", cut)}, headers=PAGE)
    register = re.search(r"register=([^&#]+)", sent.json()["redirect"]).group(1)
    refused = client.post("/exports/register/import", data={"file": register, "replace": "1"}, headers=PAGE)
    assert refused.status_code == 400 and "cut short" in refused.json()["error"] and store.erp_register_count() == 5
    follow(client, client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE))
    assert store.erp_register_count() == 5  # (its two vouchers were there already)


def test_card_5_takes_off_a_voided_voucher_as_exports_does(client, store):
    """B-2435: card 5 never took off the list a voucher a later list shows at 0.00 (voided in JD Edwards); Exports
    did with the same file, and also offered to take off what a whole, unfiltered list no longer shows. Both pages
    load a voucher list by the same function, with the same words."""
    from tests.jde_exports import pay_item, sample_pay_items

    follow(client, client.post("/jde-files/vouchers/load", data={"token": _vouchers_page(client, sample_pay_items())},
                               headers=PAGE))  # fmt: skip
    assert store.in_erp("Maple Leaf Coffee Services Inc.", "INV-0042", 214.2)
    void = pay_item(700101, "001", 0.00, 410001, "MAPLE LEAF COFFEE SERVICES INC.", "INV-0042")
    later = [void, *sample_pay_items()[1:4], *sample_pay_items()[5:7]]
    page = follow(client, client.post("/jde-files/vouchers/load", data={"token": _vouchers_page(client, later)},
                                      headers=PAGE))  # fmt: skip
    assert store.in_erp("Maple Leaf Coffee Services Inc.", "INV-0042", 214.2) == []
    assert "1 voucher an earlier list gave is voided or no longer in JD Edwards by this one: taken off" in page
    assert store.in_erp("Maple Leaf Coffee Services Inc.", "ML-3318", 642.90)  # not shown: still there
    whole = {"token": _vouchers_page(client, later), "whole": "1"}
    follow(client, client.post("/jde-files/vouchers/load", data=whole, headers=PAGE))
    assert store.in_erp("Maple Leaf Coffee Services Inc.", "ML-3318", 642.90) == []


def test_card_5_reads_its_file_once_at_the_upload(client, store, exports, monkeypatch):
    """B-2441: card 5's summary read the uploaded voucher list again at every view of the page (1.2 to 3 s a view;
    a year's list as .xlsx, 8 s). What was read is kept with the upload, as the other cards keep theirs, and the
    load reads nothing again."""
    token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
    first = _card_of(client, "vouchers", token)

    def never(*_args, **_kwargs):
        raise AssertionError("the file was read again")

    monkeypatch.setattr(files, "read_sheet", never)
    assert _card_of(client, "vouchers", token) == first and "JD Edwards&#39; voucher list: " in first
    follow(client, client.post("/jde-files/vouchers/load", data={"token": token}, headers=PAGE))
    assert store.erp_register_count() > 0


def test_card_5_offers_whole_list_as_exports_does(client, store, exports):
    """B-2464: card 5's load takes off the vouchers of the period a whole list no longer shows when told the grid was
    not filtered (``whole``), as Exports' does, but the card had no box to say so: the list could only be added."""
    token = _token(_send(client, "/jde-files/vouchers/upload", exports, made.HEADERS_FILE))
    card = _card_of(client, "vouchers", token)
    sent = _send(client, "/exports/register/upload", exports, made.HEADERS_FILE)
    register = client.get(sent.json()["redirect"]).text
    label = re.search(r'<input type="checkbox" name="whole" value="1">([^<]+)</label>', register).group(1)
    assert label.strip().startswith("This list is every voucher of the period it covers")
    assert f'<input type="checkbox" name="whole" value="1">{label}</label>' in card


def test_a_file_being_loaded_shows_no_load_button(client, store, exports, monkeypatch):
    """B-2465: while a chart or business unit file was being loaded (``looks.<card>.loading``, B-2437) its card
    showed it as before, with its Load button; Load then said only that it was being loaded. The card says the file
    is being loaded and offers no Load."""
    monkeypatch.setattr(jde_files, "_being_loaded", lambda token: True)
    for card, name in (("chart", made.CHART_FILE), ("units", made.UNITS_FILE)):
        shown = _card_of(client, card, _token(_send(client, f"/jde-files/{card}/upload", exports, name)))
        assert "is being loaded now" in shown and f'data-load="{card}"' not in shown, card


def test_an_upload_gone_says_how_long_and_how_many_are_kept(client):
    """B-2466: JD Edwards files and Learning said an upload gone was gone "(uploads are kept for an hour)", where
    every other page says an upload is kept for an hour and only the person's last 24 (``files.GONE``)."""
    for url in ("/jde-files?chart=gone", "/learning?history=gone"):
        page = client.get(url).text
        assert "(uploads are kept for an hour)" not in page and "only your last 24" in page, url


def test_a_worksheet_too_large_is_called_too_large_not_damaged(client, monkeypatch):
    """B-2467: the JDE team's worksheet that unzips to more than any workbook may was refused as "may be damaged",
    on its upload and by its reader. It is called too large, and told to be downloaded again."""
    from ap_coder.erp import jde_worksheet

    monkeypatch.setattr(files.triage, "sheet_unzips_too_big", lambda content: True)
    refused = client.post("/settings/jde/worksheet/upload", files={"file": ("w.xlsx", b"PK")}, headers=PAGE)
    said = [refused.json()["error"], *jde_worksheet.read(b"PK", jde_settings.JdeSettings()).problems]
    assert refused.status_code == 400 and said[0] == said[1], said
    assert "too large" in said[0] and "damaged" not in said[0]


def test_exports_reads_a_voucher_list_once_at_the_upload(client, store, exports, monkeypatch):
    """B-2468: Exports read an uploaded voucher list again at every view of the page and at its import (a year's
    list as .xlsx, 8 s each), where card 5 keeps what was read with the upload (B-2441). Exports keeps it too."""
    sent = _send(client, "/exports/register/upload", exports, made.HEADERS_FILE)
    first = client.get(sent.json()["redirect"]).text.split('id="register"', 1)[1]

    def never(*_args, **_kwargs):
        raise AssertionError("the file was read again")

    monkeypatch.setattr(files, "read_sheet", never)
    again = client.get(sent.json()["redirect"]).text.split('id="register"', 1)[1]
    assert again == first and "JD Edwards&#39; voucher list: " in first
    token = re.search(r"register=([^&#]+)", sent.json()["redirect"]).group(1)
    follow(client, client.post("/exports/register/import", data={"file": token}, headers=PAGE))
    assert store.erp_register_count() > 0


# --- Review passes 3 and 4: headings, names and what a box says while it works --------------------------------------


def _levels(html: str) -> list[int]:
    """The levels of the headings of the page's content, in order."""
    return [int(n) for n in re.findall(r"<h([1-6])[ >]", html.split('id="main"', 1)[1])]


def test_the_headings_go_down_one_level_at_a_time(client, store, exports):
    """B-2447: the page's headings went from its title (h1) to the cards' (h4) and the file shown's "Columns" and
    "Its first rows" (h5). The cards are h2, the parts under them h3."""
    for card, name in (("chart", made.CHART_FILE), ("suppliers", made.SUPPLIERS_FILE)):
        page = client.get(f"/jde-files?{card}={_token(_send(client, f'/jde-files/{card}/upload', exports, name))}").text
        levels = _levels(page)
        assert levels[0] == 1 and all(b <= a + 1 for a, b in zip(levels, levels[1:], strict=False)), levels
        assert '<h2 id="chart-title">1. Chart of accounts</h2>' in page and '<h3 class="imp-sub">Columns</h3>' in page


def test_each_more_is_named_after_what_it_is_about(client):
    """B-2448: five toggles on the page were each called "More": a screen reader's list of them said "More" five
    times. Each names its report."""
    names = re.findall(r'<details class="imp-more"><summary>([^<]*)</summary>', client.get("/jde-files").text)
    more = [name for name in names if name.startswith("More")]
    assert "More" not in names and len(more) == 12 and len(set(more)) == 12, names  # (D-266's three, D-267's, D-364's,
    # the AAIs', the fiscal date patterns')
    assert "More about chart of accounts" in more and "More about invoices already in JD Edwards" in more


def test_a_file_shown_says_this_file_is_not_loaded_yet_beside_what_is_loaded_now(client, store, exports, charted):
    """B-2457: the chart shown said "14,000 rows · nothing is loaded yet." above "Replaces the 13,870 accounts loaded
    now": it says this file is not loaded yet."""
    fill_from(store, charted)
    card = _card_of(client, "chart", _token(_send(client, "/jde-files/chart/upload", exports, made.CHART_FILE)))
    assert "rows · this file is not loaded yet." in card and "nothing is loaded yet" not in card
    assert "Replaces the" in card


def test_the_vendor_information_list_says_what_its_load_does(client, store, exports):
    """B-2459: the vendor information list's preview had no line saying what Load would do, where the supplier
    master's says it updates the suppliers loaded and removes none."""
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.SUPPLIERS_FILE))
    follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
    card = _card_of(client, "suppliers", _token(_send(client, "/jde-files/suppliers/upload", exports,
                                                      made.VENDOR_INFO_FILE)))  # fmt: skip
    then = card.split('id="suppliers-then"', 1)[1].split("</p>", 1)[0]
    assert re.search(r"Updates the [\d,]+ suppliers? loaded already and adds [\d,]+: no supplier is removed\.", then)
    assert "Each keeps its payment hold; its tax ID, currency, terms and address are taken from this list." in then


def test_in_a_browser_the_chart_box_says_it_is_reading_and_how_long_it_takes(chromium, store, exports):
    """B-2460: a real-size chart takes 15 to 19 s to read, and the box showed only "Reading the chart…" on its
    button. The button says how long it takes, and the box what file it reads, the seconds gone by and how long a
    real-size chart takes; it is said once to a screen reader, not each second."""
    from tests.browser import browser_on

    with browser_on(chromium, create_app(web_settings(), store, start_reader=False)) as (browser, base):
        page = browser.new_page(viewport={"width": 683, "height": 400})
        held = []
        page.route("**/jde-files/chart/upload", lambda route: held.append(route))
        page.goto(base + "/jde-files")
        page.locator("#chart input[type=file]").set_input_files(str(exports / made.CHART_FILE))
        page.locator("#chart .imp-upload button[type=submit]").click()
        page.wait_for_selector("#chart .imp-drop.working")
        said = page.locator("#chart [data-imp-chosen]").inner_text()
        assert f"Reading {made.CHART_FILE}… A chart of some 14,000 accounts takes 10 to 20 seconds" in said, said
        assert "10 to 20 seconds" in page.locator("#chart .imp-upload button[type=submit]").inner_text()
        assert page.locator("#chart form.imp-upload[aria-busy]").count() == 1
        page.wait_for_function("/\\d+ s$/.test(document.querySelector('#chart .imp-seconds').textContent)")
        assert page.locator("#chart .imp-seconds").get_attribute("aria-hidden") == "true"
        held[0].continue_()
        page.wait_for_selector("#chart-summary")
        page.close()


def test_on_windows_the_dashboard_keeps_pythons_own_switch_interval(store, monkeypatch):
    """B-2481: on Windows the dashboard's threads taking turns every half millisecond (D-237) left requests of three
    people's load unanswered and made a chat call's failover take twice its limit; there Python's own is kept."""
    import sys

    from ap_coder.web import app as web_app

    before = sys.getswitchinterval()
    try:
        sys.setswitchinterval(0.005)
        monkeypatch.setattr(sys, "platform", "win32")
        web_app.create_app(store)
        assert sys.getswitchinterval() == 0.005
    finally:
        monkeypatch.undo()
        sys.setswitchinterval(before)


def test_the_page_counts_the_chart_and_never_reads_its_rows(client, store, charted, monkeypatch):
    """B-2436: opening JD Edwards files while a chart was being loaded took 11 to 13 s: the page read the chart's
    20,000 rows one at a time only to count them, and after each row it waited for the load, reading its workbook on
    another thread, to let go of Python's lock (5 ms at a time: not the database, which the load writes to only
    once it has read the file). The page counts them in one query, and the dashboard's threads take turns every
    half millisecond (0.3 s for the page during a load)."""
    import sys

    from ap_coder.web import app as web_app

    if sys.platform != "win32":  # not on Windows (B-2481)
        assert sys.getswitchinterval() == web_app.SWITCH_INTERVAL <= 0.0005  # (set by create_app)
    fill_from(store, charted)
    accounts, units = _accounts(store), len({row.bu for row in store.chart_accounts()})
    vendors = len(store.master_vendors())

    def never(*_args):
        raise AssertionError("every row read")

    monkeypatch.setattr(type(store), "chart_accounts", never)
    monkeypatch.setattr(type(store), "master_vendors", never)
    page = client.get("/jde-files").text
    assert f"{accounts:,} accounts</b>" in page and f"On {units:,} business units" in page and vendors == 0


def test_a_file_being_loaded_says_so_and_is_not_loaded_twice(client, store, exports, charted, monkeypatch):
    """B-2437: the page opened again during a chart's Load showed the file as before, Load offered; Load then said
    the file was loaded already, with the counts from before. While a file is loaded its card says so, and a second
    Load of it is refused."""
    import threading

    from fastapi.testclient import TestClient

    from ap_coder.web.core import using_store

    fill_from(store, charted)
    token = _token(_send(client, "/jde-files/chart/upload", exports, made.CHART_FILE))
    reading, go_on = threading.Event(), threading.Event()
    real = chart_cmd.import_files

    def importing(*args, **kwargs):
        reading.set()
        assert go_on.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(jde_files.chart_cmd, "import_files", importing)
    first = {}
    loading = threading.Thread(target=lambda: first.setdefault("answer", client.post(
        "/jde-files/chart/load", data={"token": token}, headers=PAGE)))  # fmt: skip
    loading.start()
    try:
        assert reading.wait(30)
        other = TestClient(client.app, base_url="http://localhost")
        with using_store(store):  # (the card's words for it are the page's: ``looks.chart.loading``)
            look = jde_files.page_context(store, {"chart": token})["looks"]["chart"]
        again = other.post("/jde-files/chart/load", data={"token": token}, headers=PAGE)
    finally:
        go_on.set()
        loading.join(30)
    assert first["answer"].status_code == 200 and again.status_code == 400
    assert again.json()["error"] == jde_files.BEING_LOADED and look["loading"]
    again = client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE)
    assert again.json()["error"] == jde_files.LOADED  # (done: loaded already)


def test_the_charts_load_says_how_many_gl_accounts_it_removes_or_changes(client, store, exports, charted):
    """B-2438: a chart loaded after a GL list was imported on GL accounts & tax took off the GL accounts only that
    list had (9990, 9991) and put the chart's description back over one typed there, said only under "8 more
    lines". The chart's preview counts the GL accounts its load removes and changes (``gl_replaced``)."""
    from ap_coder.web.core import using_store

    fill_from(store, charted)
    first = store.list_accounts("gl_accounts")[0]
    store.import_accounts("gl_accounts", [{"c": "9990", "d": "Suspense"}, {"c": "9991", "d": "Clearing"},
                                          {"c": first["code"], "d": "Typed here"}], "c", "d")  # fmt: skip
    token = _token(_send(client, "/jde-files/chart/upload", exports, made.CHART_FILE))
    with using_store(store):
        replaced = jde_files.page_context(store, {"chart": token})["gl_replaced"]
        assert jde_files.page_context(store, {})["gl_replaced"] is None
    assert (replaced["removed"], replaced["changed"]) == (2, 1)
    follow(client, client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE))
    listed = {r["code"]: r["description"] for r in store.list_accounts("gl_accounts")}
    assert "9990" not in listed and "9991" not in listed and listed[first["code"]] == first["description"]


def test_a_one_company_charts_preview_counts_only_the_gl_accounts_its_load_removes(client, store):
    """B-2746: a chart file with a Company column replaces that company's accounts alone, the others' kept (D-267),
    but its preview counted every GL account the file lacked as removed: "Replaces 3 of the GL accounts on GL
    accounts & tax" for a refresh of one company that removed none. The other companies' accounts kept count."""
    from ap_coder.web.core import using_store

    head = ["Business Unit", "Object Account", "Subsidiary", "Account Description", "L D", "Posting Edit", "Company"]
    other = [
        ["200", None, None, "Bridge B", 3, "N", "00200"],
        *[["200", obj, None, said, 7, None, "00200"] for obj, said in (("6100", "Rent"), ("6200", "Fuel"))],
    ]
    first = [
        ["100", None, None, "Tower A", 3, "N", "00100"],
        *[["100", obj, None, said, 7, None, "00100"] for obj, said in (("5410", "Tools"), ("5450", "Freight"))],
    ]
    token, _ = _look_of(client, "chart", "chart.xlsx", _book(("Sheet1", [head, *first, *other])))
    follow(client, client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE))
    assert [r["code"] for r in store.list_accounts("gl_accounts")] == ["5410", "5450", "6100", "6200"]
    for rows, removed in ((first, 0), (first[:2], 1)):  # (the company's file again; then without its 5450)
        token, summary = _look_of(client, "chart", "chart_00100.xlsx", _book(("Sheet1", [head, *rows])))
        with using_store(store):
            assert jde_files.page_context(store, {"chart": token})["gl_replaced"]["removed"] == removed
        assert ("Replaces 1 of the GL accounts" in client.get(f"/jde-files?chart={token}").text) == bool(removed)
    follow(client, client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE))
    assert [r["code"] for r in store.list_accounts("gl_accounts")] == ["5410", "6100", "6200"]


def test_loading_the_same_chart_or_units_again_is_recorded(client, store, exports, charted):
    """B-2439: the chart or the business units loaded again from the same file recorded nothing: "last loaded" kept
    the first time and Activity showed no load. A load is recorded even when it changes nothing (and nothing else
    is worked out again)."""
    fill_from(store, charted)
    version = store.chart_version()
    _load_chart(client, exports)
    events = store.events(actions=["accounts_imported"])
    assert [e["detail"]["table"] for e in events] == ["business_units", "chart_accounts"] * 2
    assert events[0]["detail"]["unchanged"] and "unchanged" not in events[3]["detail"]
    assert store.chart_version() == version
    from ap_coder.core import audit
    from ap_coder.web.core import using_store

    assert "loaded again, the same as before: nothing changed" in audit.describe(events[1])
    with using_store(store):
        last = jde_files.page_context(store, {})["last"]["chart"]["when"]
    assert last == str(events[1]["created_at"]).replace("T", " ")[:16]


def test_getting_started_is_not_ticked_while_the_business_units_offer_another_company(client, store, exports):
    """B-2440: Getting started ticked "JD Edwards settings ✓ company 00001" while card 2 offered "Use company
    00210", the one company of the business units loaded: every voucher would have gone out under 00001. The step
    is to do until that company is used (or another set)."""
    from ap_coder.web.core import SHOW_JDE, using_store
    from ap_coder.web.pages.process import JDE_STEP, pilot_steps

    store.set_setting(SHOW_JDE, "1")
    jde_settings.save(store, jde_settings.JdeSettings(use_default_rule=True, default_bu="1"), actor="pat")
    _load_chart(client, exports)
    (company,) = {unit.company for unit in store.business_units()}

    def step():
        with using_store(store):
            return next(s for s in pilot_steps(store) if s[1] == JDE_STEP)

    state, text = step()[0], step()[2]
    assert state == "todo" and company in text and "JD Edwards files" in text, text
    follow(client, client.post("/jde-files/company", headers=PAGE))
    assert step()[0] == "ok"


def test_vendors_says_its_suppliers_came_from_jd_edwards_files_and_warns_before_a_list_on_top(client, store, exports):
    """B-2476: after the suppliers were loaded on JD Edwards files, Vendors said "55 vendors in the vendor master ·
    Imported from the ERP" with no link there, and its own import added another list on top without a word, where GL
    accounts & tax warns first."""
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.SUPPLIERS_FILE))
    follow(client, client.post("/jde-files/suppliers/load", data={"token": token}, headers=PAGE))
    count = store.master_vendor_count()
    page = re.sub(r"\s+", " ", client.get("/vendors").text)
    said = page.split('id="from-jde"', 1)[1].split("</p>", 1)[0]
    assert f"The {count:,} vendors in the vendor master were loaded on" in said
    assert '<a href="/jde-files#suppliers">JD Edwards files</a>' in said
    assert "Imported from the ERP" not in page
    grid = io.BytesIO()
    book = openpyxl.Workbook()
    book.active.append(["Vendor Name", "Vendor ID"])
    book.active.append(["Another Supply Ltd", "99001"])
    book.save(grid)
    answer = client.post("/vendors/master/upload", files={"file": ("vendors.xlsx", grid.getvalue())}, headers=PAGE)
    form = client.get(answer.json()["redirect"]).text.split('id="pick-vendor_master"', 1)[1].split("</form>", 1)[0]
    form = re.sub(r"\s+", " ", form)
    assert f"The suppliers loaded on JD Edwards files give the {count:,} vendors in the vendor master now" in form
    assert "a list loaded here is added on top of them" in form


def test_getting_started_never_ticks_the_company_a_new_installation_starts_with(tmp_path, exports):
    """B-2478: on a fresh install Getting started ticked "JD Edwards settings ✓ company 00001, 0 accounts mapped",
    then turned it to to-do once the business units were loaded (another company): a step went backwards. The
    company a new installation starts with is to do until a person saves settings of their own or the business units
    loaded are that company."""
    from ap_coder.core.chart import BuRow
    from ap_coder.web.core import first_run, using_store
    from ap_coder.web.pages.process import JDE_STEP, pilot_steps
    from tests.webclient import client_for

    store = first_run(tmp_path / "private" / "ap_coder.db", server=False)

    def step():
        with using_store(store):
            return next(s for s in pilot_steps(store) if s[1] == JDE_STEP)

    state, _, text = step()
    assert state == "todo" and "company 00001" in text and "JD Edwards files" in text, text
    client = client_for(store)
    _load_chart(client, exports)
    assert step()[0] == "todo"
    follow(client, client.post("/jde-files/company", headers=PAGE))  # the company of the business units, used
    assert step()[0] == "ok"
    with using_store(store):  # (a company really numbered 00001: its business units say so)
        store.import_business_units([BuRow(unit.code, unit.name, "00001", unit.type, unit.status)
                                     for unit in store.business_units()])  # fmt: skip
        jde_settings.save(store, jde_prototype.prototype_settings())
    assert step()[0] == "ok"


# Each card's file of the made-up company, in the order they are loaded.
EVERY_FILE = (
    ("chart", made.CHART_FILE),
    ("units", made.UNITS_FILE),
    ("suppliers", made.SUPPLIERS_FILE),
    ("suppliers", made.VENDOR_INFO_FILE),
    ("journal", made.JOURNAL_FILE),
    ("vouchers", made.HEADERS_FILE),
)


def test_each_cards_check_lands_on_the_file_shown_so_its_load_is_in_view(client, exports):
    """B-2479: after Check, the page landed on the card's top, so on a laptop (1366 x 768, 911 x 600) the vendor
    information list's Load (card 3) and the voucher list's (card 5) were below the fold. Every card's Check lands on
    the file it shows (``#<card>-summary``): its verdict and its Load."""
    for card, name in EVERY_FILE:
        answer = _send(client, f"/jde-files/{card}/upload", exports, name)
        assert answer.status_code == 200, answer.text
        address = answer.json()["redirect"]
        assert address.endswith(f"#{card}-summary"), (name, address)
        assert f'id="{card}-summary"' in client.get(address).text, name
        follow(client, client.post(f"/jde-files/{card}/load", data={"token": _token(answer)}, headers=PAGE))


def test_in_a_browser_each_cards_load_is_in_view_after_check_on_a_laptop(chromium, store, exports, tmp_path):
    """B-2479, in a browser: at 1366 x 768 and 911 x 600, after each card's Check the Load button is on screen."""
    from ap_coder.core.store import Store
    from tests.browser import browser_on

    for width, height in ((1366, 768), (911, 600)):  # (each on a database of its own: nothing loaded yet)
        empty = Store(tmp_path / f"{width}.db")
        with browser_on(chromium, create_app(web_settings(), empty, start_reader=False)) as (browser, base):
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(base + "/jde-files")
            for card, name in EVERY_FILE:
                page.locator(f"#{card} input[type=file]").set_input_files(str(exports / name))
                page.locator(f"#{card} .imp-upload button[type=submit]").click()
                page.wait_for_selector(f"#{card}-summary")
                page.wait_for_load_state("load")
                page.wait_for_timeout(300)  # (the page takes the focus to what it shows: imports.js)
                load = page.locator(f"#{card}-summary button[data-load]")
                assert load.count() == 1, page.locator(f"#{card}-summary").inner_text()
                box = load.bounding_box()
                assert box and 0 <= box["y"] and box["y"] + box["height"] <= height, (width, name, box)
                load.click()
                page.wait_for_selector(f"#{card}-said")
            page.close()


def test_the_vendor_information_lists_two_business_unit_columns_say_number_and_name(client, exports):
    """B-2480: the vendor information list's two "Business Unit" chips read "Business Unit (the 1st of that name)"
    and "Business Unit (business unit name)": the first is the business unit's number, and says so. The columns read
    are the same: the first by that name the number, the second the name."""
    from ap_coder.coding import vendor_info

    info = client.get("/jde-files").text.split('id="cols-vendor_info"', 1)[1].split("</details>", 1)[0]
    assert ">Business Unit (business unit number)</span>" in info and "(the 1st of that name)" not in info
    assert ">Business Unit (business unit name)</span>" in info
    assert vendor_info.positions(["Internal Supplier Number", "Business Unit", "Tax ID", "Business Unit"]) == {
        "erp_id": 0, "business_unit": 1, "tax_id": 2, "business_unit_name": 3}  # fmt: skip
    token = _token(_send(client, "/jde-files/suppliers/upload", exports, made.VENDOR_INFO_FILE))
    summary = _summary(client, token)
    assert '<b>Business unit number</b> <span class="muted">as</span> “Business Unit”' in summary


def _cut_short(client, store, tmp_path) -> str:
    """The whole made-up chart loaded, then a file of its first five accounts uploaded: its token."""
    _upload_and_load(client, "chart", "chart.xlsx", cf.write_chart(tmp_path / "chart.xlsx").read_bytes())
    short = cf.write_chart(tmp_path / "short.xlsx", cf.CHART[:6]).read_bytes()
    return _token(client.post("/jde-files/chart/upload", files={"file": ("short.xlsx", short)}, headers=PAGE))


def test_a_chart_that_looks_cut_short_is_refused_with_what_it_holds_and_loaded_anyway_from_the_card(
        client, store, tmp_path):  # fmt: skip
    """B-2832: a chart refused as cut short (D-272) only said to import it again with the command line's --anyway. The
    card now says why, shows what the file holds, and offers Load anyway; loaded so, the activity log says it."""
    token = _cut_short(client, store, tmp_path)
    before = _accounts(store)
    page = follow(client, client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE))
    card = page.split('id="chart-refused"', 1)[1].split("</form>", 1)[0]
    assert "less than half the accounts loaded now of company 07310 (5 accounts, " in card
    assert "--anyway" not in card and "python -m" not in card
    assert "Read 6 rows of the chart: 6 accepted (5 accounts on 1 business unit), 0 rejected." in card
    assert 'name="anyway" value="1"' in card and "Load anyway</button>" in card
    assert _accounts(store) == before and before > 10
    page = follow(client, client.post("/jde-files/chart/load", data={"token": token, "anyway": "1"}, headers=PAGE))
    assert _accounts(store) == 5 and 'id="chart-refused"' not in page
    (event,) = [e for e in store.events() if e["action"] == "accounts_imported" and e["detail"].get("anyway")]
    assert event["detail"]["anyway"].startswith("the file has less than half the accounts loaded now of company 07310")
    assert "loaded anyway: the file has less than half the accounts" in client.get("/activity").text


def test_only_someone_who_may_change_the_settings_loads_a_chart_anyway(store, tmp_path):
    """B-2832: on the server, a role that loads JD Edwards' files but may not change the settings is told who can load
    a chart that looks cut short, and its Load anyway is refused."""
    from tests.web.test_server_ux import client_as

    loader = client_as(store, store.add_role("Chart loader", ["view", "code", "setup"]))
    token = _cut_short(loader, store, tmp_path)
    before = _accounts(store)
    page = follow(loader, loader.post("/jde-files/chart/load", data={"token": token}, headers=PAGE))
    card = page.split('id="chart-refused"', 1)[1].split("</section>", 1)[0]
    assert "Load anyway</button>" not in card and "Someone who may change the settings can load it anyway" in card
    refused = loader.post("/jde-files/chart/load", data={"token": token, "anyway": "1"}, headers=PAGE)
    assert refused.status_code == 403 and _accounts(store) == before


def test_a_chart_cut_short_says_on_the_page_what_a_person_can_do_there_and_one_account_singular(
        client, store, tmp_path):  # fmt: skip
    """A chart cut short said "(1 accounts, 5 now)", and Load all of a workbook showed the command line's refusal: "If
    that is what JD Edwards has now, import it again with --anyway (python -m ap_coder chart import)." Load all now
    says to load the whole chart, or to load it on the chart's own card, which offers Load anyway; the card says one
    account singular; the command line keeps its own words (B-3526)."""
    import html

    from ap_coder.core.store.chart import ChartCutShort

    _upload_and_load(client, "chart", "chart.xlsx", cf.write_chart(tmp_path / "chart.xlsx").read_bytes())
    before = _accounts(store)
    one = cf.write_chart(tmp_path / "one.xlsx", cf.CHART[:2]).read_bytes()
    answer = client.post("/jde-files/workbook/upload", files={"file": ("one.xlsx", one)}, headers=PAGE)
    book = re.search(r"workbook=([^&#]+)", answer.json()["redirect"]).group(1)
    page = html.unescape(follow(client, client.post("/jde-files/workbook/load", data={"token": book}, headers=PAGE)))
    said = page.split('id="workbook-said"', 1)[1].split("</details>", 1)[0]
    assert "(1 account, " in said and "1 accounts" not in said, said
    assert "--anyway" not in said and "python -m" not in said, said
    assert "on its own card (1. Chart of accounts)" in said and "Load anyway" in said, said
    assert _accounts(store) == before
    token = _token(client.post("/jde-files/chart/upload", files={"file": ("one.xlsx", one)}, headers=PAGE))
    page = follow(client, client.post("/jde-files/chart/load", data={"token": token}, headers=PAGE))
    card = page.split('id="chart-refused"', 1)[1].split("</form>", 1)[0]
    assert "(1 account, " in card and "--anyway" not in card and "Load anyway</button>" in card, card
    with pytest.raises(ChartCutShort) as refused:  # (the command line's own words, as before)
        chart_cmd.import_files(store, charts=[(one, "", "one.xlsx")])
    assert str(refused.value).endswith("import it again with --anyway (python -m ap_coder chart import).")


def test_a_lean_suppliers_report_does_not_say_the_tax_ids_are_loaded(client, store):
    """B-3099: after the contract's lean suppliers report (no tax ID column: B-3083 keeps its country, state and tax
    area), card 3 said the vendor information list was loaded and a supplier picked fills its tax ID, and its checklist
    no longer asked for the list, though no tax ID was loaded. It still asks, until a file gives the tax IDs."""
    head = ["Address Number", "Alpha Name", "Hold Payment Code", "Payment Terms - A/P", "Tax Rate/Area", "State",
            "Country"]  # fmt: skip
    report = [head, ["41001", "ACME LTD", "N", "N30", "ZZGST", "BC", "CA"]]
    page = _upload_and_load(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert store.vendor_info("41001")["tax_area"] == "ZZGST"
    assert "The vendor information list is not loaded yet" in page
    assert "The vendor information list is still to load" in page
    report = [["Address Number", "Alpha Name", "Tax ID", "Country"], ["41001", "ACME LTD", "123456789RT0001", "CA"]]
    page = _upload_and_load(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert "The vendor information list is loaded for 1 supplier" in page
    assert "The vendor information list is still to load" not in page


def test_a_suppliers_report_whose_vendor_information_is_its_codes_says_what_it_gave(client, store):
    """B-3100: a suppliers report whose vendor information is the G/L offset class and payment instrument alone (D-353:
    no tax ID, address, country or terms) said "each with its payment hold and its ;", naming nothing it gave."""
    head = ["Address Number", "Alpha Name", "G/L Offset", "Payment Instrument", "Hold Payment Code"]
    report = [head, ["41001", "ACME LTD", "ZZIC", "T", "N"]]
    page = _upload_and_load(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert "each with its payment hold and its G/L offset class and payment instrument; what the file" in page
    assert (store.vendor_info("41001")["gl_class"], store.vendor_info("41001")["pay_instrument"]) == ("ZZIC", "T")


def test_a_supplier_whose_subledger_is_inactive_is_held_only_with_the_box_ticked(client, store):
    """D-356: JD Edwards' subledger inactive code I is no payment hold: card 3's load form offers "Hold suppliers whose
    subledger is inactive (code I)", not ticked; loaded so, the supplier is active, the load says the code was not
    taken as a hold, and the code is seen on What is loaded. Ticked, it is kept for the next load and holds it."""
    head = ["Address Number", "Alpha Name", "Sch Typ", "Subledger Inactive Code", "Hold Payment Code", "Country"]
    report = [head, ["41001", "ACME LTD", "V", "I", "N", "CA"], ["41002", "POE INC", "V", "", "N", "CA"]]
    token, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="hold_inactive" value="1">' in summary  # (not ticked)
    assert 'name="rules" value="1"' in summary
    form = {"token": token, "rules": "1"}
    page = follow(client, client.post("/jde-files/suppliers/load", data=form, headers=PAGE))
    assert "Held:" not in page
    assert "Subledger inactive (code I): 1 supplier, not held" in page
    assert {v["erp_id"]: v["status"] for v in store.master_vendors()} == {"41001": "active", "41002": "active"}
    assert store.vendor_info("41001")["subledger_inactive"] == "I"
    labels = {column.key: column.label for column in store.loaded_columns("suppliers")}
    assert labels["subledger_inactive"] == "Subledger inactive code"
    token, _summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    form = {"token": token, "rules": "1", "hold_inactive": "1"}
    page = follow(client, client.post("/jde-files/suppliers/load", data=form, headers=PAGE))
    assert store.holds_subledger_inactive() and "Held: 1 supplier JD Edwards has as inactive" in page
    assert {v["erp_id"]: v["status"] for v in store.master_vendors()} == {"41001": "on_hold", "41002": "active"}
    _token_, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="hold_inactive" value="1" checked>' in summary


def test_the_codes_typed_on_the_suppliers_form_are_cleared_by_emptying_their_boxes(client, store):
    """B-3108: the search types of retired suppliers emptied on card 3's load form were kept: an empty box is
    sent as no value at all, which read as a form without the box, so a company could never take them off again."""
    from ap_coder.core.store.vendor_master import RETIRED_TYPES_SETTING

    store.set_setting(RETIRED_TYPES_SETTING, "ZR")
    head = ["Address Number", "Alpha Name", "Sch Typ", "Hold Payment Code"]
    report = [head, ["41001", "ACME LTD", "ZR", "N"]]
    token, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="retired_types" value="ZR"' in summary
    form = {"token": token, "rules": "1", "retired_types": "", "group_types": "", "group_classes": ""}
    follow(client, client.post("/jde-files/suppliers/load", data=form, headers=PAGE))
    assert store.retired_search_types() == []
    assert {v["erp_id"]: v["status"] for v in store.master_vendors()} == {"41001": "active"}


def test_the_search_types_never_taken_are_typed_on_the_suppliers_form(client, store):
    """D-359: D-349's employees (E) are never loaded, and the search types never taken beside them are a setting on
    card 3's load form, X (JD Edwards' ex-employees) by default: kept for the next load, a company's own added (here
    the made-up ZH), or none; the load says how many rows of each type it left out."""
    head = ["Address Number", "Alpha Name", "Sch Typ", "Hold Payment Code"]
    report = [head, ["41001", "ACME LTD", "V", "N"], ["41002", "DOE, JANE", "E", "N"], ["41003", "ROE, JIM", "X", "N"],
              ["41004", "ROE PAVING", "ZH", "N"]]  # fmt: skip
    token, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="never_types" value="X"' in summary
    assert "1 row of search type E (employees) left out: AP Coder takes no employees, 1 row of search type X" in summary
    form = {"token": token, "rules": "1", "never_types": "X"}
    page = follow(client, client.post("/jde-files/suppliers/load", data=form, headers=PAGE))
    assert "Left out: 1 row of search type E (employees): AP Coder takes no employees." in page
    assert "Left out: 1 row of search type X, never taken." in page
    assert sorted(v["erp_id"] for v in store.master_vendors()) == ["41001", "41004"]
    token, _summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    form = {"token": token, "rules": "1", "never_types": "x, zh"}
    follow(client, client.post("/jde-files/suppliers/load", data=form, headers=PAGE))
    assert store.never_search_types() == ["X", "ZH"]
    token, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="never_types" value="X, ZH"' in summary
    follow(client, client.post("/jde-files/suppliers/load", data={"token": token, "rules": "1"}, headers=PAGE))
    assert store.never_search_types() == []
    assert sorted(v["erp_id"] for v in store.master_vendors()) == ["41001", "41003", "41004"]


def test_emptying_the_search_types_never_taken_on_the_first_load_takes_every_type_but_e(client, store):
    """B-3113 (D-359): on a first load (the setting never saved) the box shows X; emptied, the load takes the X rows
    too, as the box says ("Left blank: none but E"), not X still left out because nothing was saved."""
    head = ["Address Number", "Alpha Name", "Sch Typ", "Hold Payment Code"]
    report = [head, ["41001", "ACME LTD", "V", "N"], ["41002", "DOE, JANE", "E", "N"], ["41003", "ROE, JIM", "X", "N"]]
    token, summary = _look_of(client, "suppliers", "suppliers.xlsx", _book(("Sheet1", report)))
    assert 'name="never_types" value="X"' in summary
    follow(client, client.post("/jde-files/suppliers/load", data={"token": token, "rules": "1"}, headers=PAGE))
    assert store.never_search_types() == []
    assert sorted(v["erp_id"] for v in store.master_vendors()) == ["41001", "41003"]


def test_card_5_asks_before_loading_a_voucher_list_read_mostly_as_voided(client, store):
    """B-3104 read any mark in the Void Flag as a void: an export writing N for "not voided" read as voiding every
    voucher it lists, and card 5 loaded it as it loads any list. More than half of its vouchers read as voided, the
    card's preview says so first and its Load button asks before anything is loaded."""
    from tests.jde_exports import VOUCHER_HEAD, pay_item, voucher_headers

    head = [*VOUCHER_HEAD, "Void Flag"]
    courier = (410002, "QUICKSHIP COURIER CANADA LTD")
    items = [{**pay_item(820060 + n, "001", 100.00, *courier, f"XX-125{n:02d}"), "Void Flag": mark}
             for n, mark in enumerate("YYYN")]  # fmt: skip
    token = _token(_send_bytes(client, "/jde-files/vouchers/upload", "vouchers.xlsx", voucher_headers(items, head)))
    card = _card_of(client, "vouchers", token)
    doubt = "3 of 4 vouchers read as voided: check the Void Flag column of the export."
    assert f'data-confirm="{doubt} Load it anyway?"' in card and f"<li>{doubt} JD Edwards&#39; voucher list" in card
    items = [{**item, "Void Flag": "N"} for item in items]
    token = _token(_send_bytes(client, "/jde-files/vouchers/upload", "vouchers.xlsx", voucher_headers(items, head)))
    assert "data-confirm" not in _card_of(client, "vouchers", token)


def test_tax_rates_without_their_decimal_point_are_said_on_the_preview_the_load_and_the_card(client):
    """A pull of F4008 with its rates as the table keeps them (5000 for 5%, J-67): the preview, the load and the tax
    areas card say they were read with three decimals, and no area adds up to 5000% (B-3224)."""
    data = b"Tax Rate/Area,Tax Rate 1,Effective Date,Expired Date\nZGST,5000,0,0\nZONH,13000,0,0\n"
    answer = client.post("/jde-files/areas/upload-table", files={"file": ("F4008.csv", data)}, headers=PAGE)
    assert answer.status_code == 200, answer.text
    token = re.search(r"areas=([^&#]+)", answer.json()["redirect"]).group(1)
    shown = client.get(f"/jde-files?areas={token}").text
    said = str(escape(jde_settings.RAW_RATES))
    assert "2 tax areas to load" in shown and said in shown and "5000%" not in shown
    page = follow(client, client.post("/jde-files/areas/load-table", data={"token": token}, headers=PAGE))
    card = page.split('id="areas-said"', 1)[1].split("</ul>", 1)[0]
    assert said in card and "5000%" not in page, card
    assert jde_files.tax_areas_of(client.app.state.store)["ZGST"]["eras"][0]["rates"] == [5.0]


def test_a_pull_of_open_po_lines_as_the_table_keeps_them_is_said_on_its_preview(client):
    """Open PO lines pulled straight from F4311 (line 1.000 written 1000, a unit cost of 4 decimals and an amount of 2
    without their decimal point, J-67): the preview says the line numbers were read as JD Edwards shows them and that
    the amounts look written without their decimal point (B-3227, B-3233)."""
    from ap_coder.coding import po
    from ap_coder.erp import jde_raw

    data = (b"PDDOCO,PDDCTO,PDKCOO,PDLNID,PDDSC1,PDUORG,PDPRRC,PDAEXP,PDAOPN\n"
            b"6905,OP,00001,1000,TRAFFIC CONES,40,192500,77000,77000\n"
            b"6905,OP,00001,2000,BARRICADE LIGHTS,6,415000,24900,24900\n"
            b"6905,OP,00001,3000,SANDBAGS,150,12500,18750,18750\n")  # fmt: skip
    answer = client.post("/jde-files/orders/upload-table", files={"file": ("F4311.csv", data)}, headers=PAGE)
    assert answer.status_code == 200, answer.text
    token = re.search(r"orders=([^&#]+)", answer.json()["redirect"]).group(1)
    shown = client.get(f"/jde-files?orders={token}").text
    assert str(escape(po.RAW_LINES)) in shown and str(escape(jde_raw.RAW_AMOUNTS)) in shown


def test_a_business_unit_file_that_would_leave_a_company_under_half_its_units_says_so_and_is_loaded_anyway(
        client, store, tmp_path):  # fmt: skip
    """A file of business units replaces its companies' units (D-267): one of only a few of them, a refresh of the
    units changed since, took the place of all the others, and no account was left to code to on them. The card now
    says before the load how many units it removes; a load leaving a company under half its units is refused as cut
    short, as a chart is, and loaded only by Load anyway (B-3270)."""
    _upload_and_load(client, "units", "units.xlsx", cf.write_business_units(tmp_path / "units.xlsx").read_bytes())
    _upload_and_load(client, "chart", "chart.xlsx", cf.write_chart(tmp_path / "chart.xlsx").read_bytes())
    before = store.business_units()
    some = cf.write_business_units(tmp_path / "some.xlsx", cf.UNITS[:3]).read_bytes()
    token = _token(client.post("/jde-files/units/upload", files={"file": ("some.xlsx", some)}, headers=PAGE))
    assert "It removes 6 business units of theirs that this file does not have" in _card_of(client, "units", token)
    page = follow(client, client.post("/jde-files/units/load", data={"token": token}, headers=PAGE))
    card = page.split('id="units-refused"', 1)[1].split("</form>", 1)[0]
    assert "would leave company 07310 3 of its 9 business units: less than half" in card
    assert "--anyway" not in card and "Load anyway</button>" in card and store.business_units() == before
    follow(client, client.post("/jde-files/units/load", data={"token": token, "anyway": "1"}, headers=PAGE))
    assert len(store.business_units()) == 3


def test_a_receivers_file_of_voucher_matches_alone_is_said_on_its_preview_and_load_not_refused(client, store):
    """A company matching vouchers to PO lines without receipts has receivers rows of match types 2 and 3 only: the
    card's preview and its load say what the file is and that no receipt is needed, as a normal outcome; nothing is
    kept (B-3297)."""
    from ap_coder.coding import receipts

    data = (b"Match Type,Order Number,Or Ty,Order Co,Order Suffix,Line Number,Number of Lines,Receipt Document,"
            b"Quantity Received,Amount Received,Receipt Date\n2,7520,ZB,00001,000,1.000,0,5611,5,61.25,\n"
            b"3,7520,ZB,00001,000,1.000,0,5604,2,24.50,\n")  # fmt: skip
    answer = client.post("/jde-files/receivers/upload-table", files={"file": ("F43121.csv", data)}, headers=PAGE)
    assert answer.status_code == 200, answer.text
    token = re.search(r"receivers=([^&#]+)", answer.json()["redirect"]).group(1)
    shown = client.get(f"/jde-files?receivers={token}").text.split('id="receivers-summary"', 1)[1]
    shown = shown.split("</section>", 1)[0]
    assert str(escape(receipts.matched_only(2, loaded=False))) in shown and 'role="alert"' not in shown, shown
    page = follow(client, client.post("/jde-files/receivers/load-table", data={"token": token}, headers=PAGE))
    assert str(escape(receipts.matched_only(2))) in page and store.receipt_count() == 0


def test_a_receivers_file_of_voucher_matches_alone_is_not_said_to_need_no_receipts_with_receipts_kept(client, store):
    """With a receipt kept (a company that receives), a receivers file of match types 2 and 3 alone is still a normal
    outcome on the card's preview, but it is not said that JD Edwards matches without receipts (B-3314)."""
    import pandas as pd

    from ap_coder.coding import receipts

    receipts.load_receivers(store, pd.DataFrame([["1", 7530, "ZB", "00001", "000", "1.000", 1, "8950", 2]],
                                                columns=["PRMATC", "PRDOCO", "PRDCTO", "PRKCOO", "PRSFXO", "PRLNID",
                                                         "PRNLIN", "PRDOC", "PRUREC"]), "tester")  # fmt: skip
    data = (b"Match Type,Order Number,Or Ty,Order Co,Order Suffix,Line Number,Number of Lines,Receipt Document,"
            b"Quantity Received,Amount Received,Receipt Date\n2,7530,ZB,00001,000,1.000,0,5631,2,22.00,\n")  # fmt: skip
    answer = client.post("/jde-files/receivers/upload-table", files={"file": ("F43121.csv", data)}, headers=PAGE)
    token = re.search(r"receivers=([^&#]+)", answer.json()["redirect"]).group(1)
    shown = client.get(f"/jde-files?receivers={token}").text.split('id="receivers-summary"', 1)[1]
    shown = shown.split("</section>", 1)[0]
    assert str(escape(receipts.matched_only(1, loaded=False, receiving=True))) in shown, shown
    assert "without receipts" not in shown and 'role="alert"' not in shown, shown


_GL_TABLE = ("Document Number,Doc Type,Doc Co,G/L Date,{number}Account Number,Amount,Remark,Supplier Number,"
             "Supplier Name\n")  # fmt: skip


def _gl_lines(rows: list[tuple[int, str, str, str]], numbered: bool = True) -> bytes:
    """The G/L lines of document 7301 (made up) as a CSV table, a row a line (number, account, amount, remark)."""
    head = _GL_TABLE.format(number="Line Number," if numbered else "")
    body = "".join(f"7301,ZP,00001,2026-08-21,{f'{n},' if numbered else ''}{account},{amount},{remark},20001,"
                   "HARBOUR TARP CO\n" for n, account, amount, remark in rows)  # fmt: skip
    return (head + body).encode("utf-8")


def _load_gl(client, name: str, data: bytes) -> str:
    token = _token(_send_bytes(client, "/jde-files/journal/upload", name, data))
    page = client.get(f"/jde-files?journal={token}").text
    follow(client, client.post("/jde-files/journal/load", data={"token": token}, headers=PAGE))
    return page


def test_the_g_l_lines_card_merges_a_later_upload_of_some_lines_of_a_document_by_their_line_number(client, store):
    """A document's G/L lines uploaded on the card, then a refresh of one of its lines (changed since, J-71) in
    another upload: each upload was kept as its own copy, the document learned twice, once as a single line that
    does not balance. With the line number column the refresh is merged by line into what is kept, as jde import and
    Load all merge it (B-3259, B-3272), the card saying so before it loads; a file without the line number keeps the
    copy of its own, said too (B-3293)."""
    whole = [(1, "1110.6300", "212.50", "tarps"), (2, "1110.6420", "37.80", "rope"), (3, "1000.4110", "-250.30", "")]
    _load_gl(client, "gl_first.csv", _gl_lines(whole))
    page = _load_gl(client, "gl_refresh.csv", _gl_lines([(2, "1110.6510", "37.80", "nylon rope")]))
    then = page.split('id="journal-then"', 1)[1].split("</p>", 1)[0]
    assert "merged by their line number" in then, then
    (kept,) = store.journal_vouchers()
    assert kept["balanced"] and kept["gross"] == 250.30, kept
    assert [(li["account"], li["amount"], li["remark"]) for li in kept["lines"]] == [
        ("1110.6300", 212.50, "tarps"), ("1110.6510", 37.80, "nylon rope"), ("1000.4110", -250.30, "")]  # fmt: skip
    # (the card's link to Learning, to change the payable or tax objects: loaded there, merged the same way)
    token = _token(_send_bytes(client, "/jde-files/journal/upload", "gl_again.csv",
                               _gl_lines([(1, "1110.6300", "212.50", "canvas tarps")])))  # fmt: skip
    follow(client, client.post("/learning/journal/load", data={"token": token}, headers=PAGE))
    (kept,) = store.journal_vouchers()
    assert [li["remark"] for li in kept["lines"]] == ["canvas tarps", "nylon rope", ""], kept
    token = _token(_send_bytes(client, "/jde-files/journal/upload", "gl_plain.csv",
                               _gl_lines([r[1:] and (0, *r[1:]) for r in whole], numbered=False)))  # fmt: skip
    then = client.get(f"/jde-files?journal={token}").text.split('id="journal-then"', 1)[1].split("</p>", 1)[0]
    assert "no line number column" in then and "kept with this file" in then, then


def _orders_kept(store) -> dict[str, list]:
    """The purchase orders and their lines kept, row for row (not when each was written)."""
    import sqlite3

    out = {}
    with sqlite3.connect(store.path) as conn:
        conn.row_factory = sqlite3.Row
        for table in ("purchase_orders", "po_lines", "po_receipts"):
            rows = [
                {k: r[k] for k in r.keys() if not k.endswith("_at")} for r in conn.execute(f"SELECT * FROM {table}")
            ]
            out[table] = sorted(rows, key=repr)
    return out


def test_each_of_the_open_po_cards_three_choices_does_what_jde_imports_matching_mode_does(tmp_path):
    """Card 6's three choices over HTTP, each against ``jde import`` on the same orders, row for row: the lines
    changed since (merged by line, a line marked closed leaving its order) as ``jde import``'s default; the whole
    pull (the open orders of its companies and order types it does not list closed) as ``--mode replace``; some
    orders, whole (each order listed takes the file's lines, the others as they were) as ``--mode replace`` on the
    orders it lists, the others left as they were."""
    import dataclasses

    from ap_coder.bench import jde_company
    from ap_coder.core.keys import order_key
    from ap_coder.core.store import Store
    from ap_coder.ops import jde_import
    from tests.webclient import client_for

    truth = jde_company.build(1, "small", 2024)
    lines = made.open_po_lines(truth)
    orders = sorted({li.order for li in lines})
    changed = next(o for o in orders if sum(li.order == o for li in lines) > 2)
    one, two, *rest = [li for li in lines if li.order == changed]
    unchanged = next(o for o in orders if o != changed)
    refresh = [dataclasses.replace(one, description="Crushed stone - revised"), dataclasses.replace(two, closed=True),
               *[li for li in lines if li.order == unchanged]]  # fmt: skip

    def pull(folder, given):
        made.write_pull(folder, "purchase_orders", made.pull_rows(truth, given)["purchase_orders"], "00210")
        return folder

    base, delta = pull(tmp_path / "base", lines), pull(tmp_path / "delta", refresh)
    (data,) = [p.read_bytes() for p in delta.glob("*.csv")]
    listed = {order_key(li.order, li.order_type, li.company) for li in (one, refresh[-1])}
    for choice, mode in (("changed", "upsert"), ("whole", "replace"), ("", "replace")):
        web, cli = Store(tmp_path / f"web{choice}.db"), Store(tmp_path / f"cli{choice}.db")
        for store in (web, cli):
            assert jde_import.run(store, jde_import.discover([str(base)])[0], actor="test")["ok"]
        before = _orders_kept(web)
        client = client_for(web)
        answer = client.post("/jde-files/orders/upload-table", files={"file": ("F4311.csv", data)}, headers=PAGE)
        token = re.search(r"orders=([^&#]+)", answer.json()["redirect"]).group(1)
        follow(client, client.post("/jde-files/orders/load-table", headers=PAGE,
                                   data={"token": token, "pull": choice, "close_anyway": "1"}))  # fmt: skip
        assert jde_import.run(cli, jde_import.discover([str(delta)])[0], mode=mode, yes=True, actor="test")["ok"]
        got, wanted = _orders_kept(web), _orders_kept(cli)
        if choice:
            assert got == wanted, choice
            continue
        for table, rows in got.items():  # (some orders, whole: those listed as a replace, the others as they were)
            mine = [r for r in rows if r["po_key"] in listed]
            assert mine == [r for r in wanted[table] if r["po_key"] in listed], table
            assert [r for r in rows if r["po_key"] not in listed] == [
                r for r in before[table] if r["po_key"] not in listed
            ]
    kept = Store(tmp_path / "webchanged.db").purchase_order(order_key(one.order, one.order_type, one.company))
    assert "Crushed stone - revised" in {li["description"] for li in kept["lines"]}


def test_the_g_l_lines_card_counts_documents_that_say_the_same_in_two_uploads_once_each(client, store):
    """Two G/L documents with the same type, company, G/L date, supplier and lines, uploaded on the card one after the
    other (two equal invoices, the second pulled later): the second was kept and not counted, the card saying "0 in no
    other file" of its upload. Each is counted once, as in one upload (B-3507)."""

    def document(number: int) -> bytes:
        rows = [(1, "1110.6300", "84.25", "tarp clips"), (2, "1000.4110", "-84.25", "")]
        return _gl_lines(rows).replace(b"7301,", f"{number},".encode())

    _load_gl(client, "gl_one.csv", document(7321))
    _load_gl(client, "gl_two.csv", document(7322))
    assert store.journal_voucher_count() == 2
    assert [f["counted"] for f in store.journal_files()] == [1, 1]
    assert "in no other file" not in client.get("/jde-files").text


def test_the_card_and_learning_say_a_printed_journal_and_the_g_l_lines_of_the_same_months_count_twice(tmp_path):
    """The printed Transaction Journal and the G/L lines of the same months (JD Edwards' automatic entries left out,
    J-90), loaded on the card or on the Learning page in either order, counted each voucher twice with nothing said.
    The second load says it, and the JD Edwards files page and Learning, which list the journals loaded, say it
    while it holds; once the printed journal is forgotten neither says it and the G/L lines' own are counted
    (B-3520)."""
    from ap_coder.core.store import Store
    from tests.core.test_journal_store import _gl_posted, _printed_whole
    from tests.webclient import client_for

    printed, gl = ("R09321_sept.csv", _printed_whole()), ("F0911_sept.csv", _gl_posted())
    for where, first, second in (("/jde-files", printed, gl), ("/learning", gl, printed)):
        store = Store(tmp_path / f"{where.strip('/')}.db")
        store.save_journal_objects(trade=["4110"], tax=["4220"])  # (as JD Edwards' AAIs name them)
        client = client_for(store)
        pages = []
        for name, data in (first, second):
            token = _token(_send_bytes(client, "/jde-files/journal/upload", name, data))
            pages.append(follow(client, client.post(f"{where}/journal/load", data={"token": token}, headers=PAGE)))
        (printed_id,) = [f["id"] for f in store.journal_files() if f["name"] == "R09321_sept.csv"]
        said = str(escape(journal_cmd.TWICE.format(vouchers="2 vouchers", are="are", ids=printed_id,
                                                   files=f"journal {printed_id}, R09321_sept.csv")))  # fmt: skip
        assert said not in pages[0] and pages[1].count(said) == 2, where  # (by the load, and above the list)
        for page in ("/jde-files", "/learning"):
            assert said in client.get(page).text, (where, page)
        follow(client, client.post(f"{where}/journal/forget", data={"file_id": printed_id}, headers=PAGE))
        for page in ("/jde-files", "/learning"):
            assert "counted twice" not in client.get(page).text, (where, page)
        assert store.journal_voucher_count() == 2


def test_the_open_po_card_and_load_all_given_the_same_lines_with_no_line_number_again_add_nothing(tmp_path):
    """Open PO lines with no JD Edwards line number (blank, 'x') loaded twice by card 6, as the lines changed since
    (merged by line) and as the whole pull (each order's lines replaced), and by Load all of a workbook (the whole
    pull): the second load leaves the lines the first kept, none added beside them (B-3508)."""
    from ap_coder.core.store import Store
    from tests.webclient import client_for

    rows = [["Order Number", "Or Ty", "Order Co", "Line Number", "Supplier Name", "Line Description",
             "Quantity Ordered", "Unit Cost", "Original Ordered Amount", "Last Status", "Next Status"],
            ["7420", "ZB", "00001", "", "SOUTHWIND", "CONCRETE MIX", "14", "8.35", "116.90", "220", "400"],
            ["7420", "ZB", "00001", "x", "SOUTHWIND", "REBAR", "9", "11.20", "100.80", "220", "400"],
            ["7421", "ZB", "00001", "", "SOUTHWIND", "FORM OIL", "2", "26.45", "52.90", "220", "400"]]  # fmt: skip
    text = io.StringIO()
    csv.writer(text, lineterminator="\r\n").writerows(rows)
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    saved = io.BytesIO()
    book.save(saved)
    for choice in ("changed", "whole"):
        store = Store(tmp_path / f"{choice}.db")
        client = client_for(store)
        kept = []
        for _ in range(2):
            answer = client.post("/jde-files/orders/upload-table", files={"file": ("F4311.csv", text.getvalue())},
                                 headers=PAGE)  # fmt: skip
            token = re.search(r"orders=([^&#]+)", answer.json()["redirect"]).group(1)
            follow(client, client.post("/jde-files/orders/load-table", headers=PAGE,
                                       data={"token": token, "pull": choice}))  # fmt: skip
            kept.append(_orders_kept(store))
        assert len(kept[0]["po_lines"]) == 3 and kept[1] == kept[0], choice
    store = Store(tmp_path / "workbook.db")
    client = client_for(store)
    kept = []
    for _ in range(2):
        answer = client.post("/jde-files/workbook/upload", files={"file": ("reports.xlsx", saved.getvalue())},
                             headers=PAGE)  # fmt: skip
        token = re.search(r"workbook=([^&#]+)", answer.json()["redirect"]).group(1)
        follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
        kept.append(_orders_kept(store))
    assert len(kept[0]["po_lines"]) == 3 and kept[1] == kept[0]


def test_open_po_lines_without_line_numbers_for_orders_kept_with_them_are_refused_as_a_refresh_not_kept_twice(
        tmp_path):  # fmt: skip
    """Open PO lines kept with their JD Edwards line numbers, then given without them: card 6 told they are the lines
    changed since merged them by line, and with no line number to merge by kept every line twice. It refuses them in
    the page's words, nothing kept changed; told they are the whole pull, the card makes each order's lines the ones
    given, once, and so does Load all of a workbook without the Line Number column (B-3519)."""
    from ap_coder.core.store import Store
    from tests.webclient import client_for

    titles = ["Order Number", "Or Ty", "Order Co", "Line Number", "Supplier Name", "Line Description",
              "Quantity Ordered", "Unit Cost", "Original Ordered Amount", "Last Status", "Next Status"]  # fmt: skip
    lines = [("7460", "1.000", "LUMBER 2X4", "24", "4.85", "116.40"),
             ("7460", "2.000", "PLYWOOD", "6", "38.20", "229.20"),
             ("7460", "3.000", "NAILS", "3", "12.95", "38.85"),
             ("7461", "1.000", "CAULK", "5", "6.40", "32.00")]  # fmt: skip
    once = [("00001-ZB-7460", "LUMBER 2X4", "", 116.4), ("00001-ZB-7460", "NAILS", "", 38.85),
            ("00001-ZB-7460", "PLYWOOD", "", 229.2), ("00001-ZB-7461", "CAULK", "", 32.0)]  # fmt: skip

    def table(numbered: bool) -> list[list[str]]:
        return [titles, *[[order, "ZB", "00001", number if numbered else "", "SOUTHWIND", *rest, "220", "400"]
                          for order, number, *rest in lines]]  # fmt: skip

    def text(rows: list[list[str]]) -> str:
        out = io.StringIO()
        csv.writer(out, lineterminator="\r\n").writerows(rows)
        return out.getvalue()

    def card(client, rows: list[list[str]], choice: str):
        answer = client.post("/jde-files/orders/upload-table", files={"file": ("F4311.csv", text(rows))},
                             headers=PAGE)  # fmt: skip
        token = re.search(r"orders=([^&#]+)", answer.json()["redirect"]).group(1)
        return client.post("/jde-files/orders/load-table", headers=PAGE, data={"token": token, "pull": choice})

    def lines_kept(store) -> list[tuple]:
        return sorted((r["po_key"], r["description"], r["erp_line"], r["amount"]) for r in
                      _orders_kept(store)["po_lines"])  # fmt: skip

    for choice in ("changed", "whole"):
        store = Store(tmp_path / f"{choice}.db")
        client = client_for(store)
        follow(client, card(client, table(True), "whole"))
        before = _orders_kept(store)
        assert len(before["po_lines"]) == 4 and all(r["erp_line"] for r in before["po_lines"]), before
        answer = card(client, table(False), choice)
        if choice == "changed":
            assert answer.status_code == 400 and answer.json()["error"] == (
                "Open PO lines with no JD Edwards line number were given for 2 orders kept with line numbers "
                "(00001-ZB-7460, 00001-ZB-7461): such lines can't be merged by line, so the 4 lines kept that they "
                "may be would stay beside them, kept twice. Nothing of the open PO lines was loaded. Put the Line "
                "Number column back in the report and pull it again, or load this file as the whole pull, which "
                "makes each order's lines the ones it lists."
            ), answer.text
            assert _orders_kept(store) == before
            continue
        follow(client, answer)
        assert lines_kept(store) == once
    store = Store(tmp_path / "workbook.db")
    client = client_for(store)
    follow(client, card(client, table(True), "whole"))
    book = openpyxl.Workbook()
    for row in table(False):
        book.active.append([cell for i, cell in enumerate(row) if i != 3])  # (no Line Number column)
    saved = io.BytesIO()
    book.save(saved)
    answer = client.post("/jde-files/workbook/upload", files={"file": ("reports.xlsx", saved.getvalue())},
                         headers=PAGE)  # fmt: skip
    token = re.search(r"workbook=([^&#]+)", answer.json()["redirect"]).group(1)
    follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert lines_kept(store) == once
