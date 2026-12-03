"""The JD Edwards E1 settings that are each company's own in a group (D-301): the open G/L period, the default and
header business units, and the G/L bank account (VLGLBA) of each Pay from account. A company with none of its own,
and so one company, keeps Settings' single values, as before. And JD Edwards' tax areas (F4008) as card 8 reads them.
Every name and number is made up."""

import datetime as dt
from types import SimpleNamespace

from ap_coder.core.headers import match_columns
from ap_coder.core.store import Store
from ap_coder.erp import jde_accounts, jde_post, jde_settings, jde_voucher, jde_zfiles
from ap_coder.erp.jde_formats import julian
from ap_coder.ops import pilot_score
from tests.erp.test_jde import AB, _files, _invoice

OWN = "00210"  # a company of the group with values of its own
OTHER = "00310"  # one without


def _day(*ymd: int) -> str:
    return str(julian(dt.date(*ymd)))


def _group() -> jde_settings.JdeSettings:
    """Settings' single values (open from 1 September, no end; business unit HQ100; OPS-CAD paid from 11111), and
    company 00210's own (open in October only; business unit 21000; OPS-CAD paid from 22222)."""
    settings = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, bu_from_cost_center=False,
                                        default_bu="HQ100", header_bu="HQ100", bank_glba={"OPS-CAD": "11111"},
                                        open_from="2026-09-01")  # fmt: skip
    settings.company_values = {OWN: {"open_from": "2026-10-01", "open_to": "2026-10-31", "default_bu": "21000",
                                     "header_bu": "21000", "bank_glba": {"OPS-CAD": "22222"}}}  # fmt: skip
    return settings


def test_a_companys_own_values_key_its_voucher_and_another_company_takes_settings():
    """B-2833: with several companies the open period, the default and header business units and the bank account
    were one for all: a company whose period is October had its September invoice keyed in September, under another
    company's business unit and bank account."""
    settings = _group()
    own = _invoice(AB, 1, company=OWN, pay_from_account="OPS-CAD")  # (dated 30 September 2026)
    other = _invoice(AB, 2, company=OTHER, invoice_number="CCO-2", pay_from_account="OPS-CAD")
    files = _files([own, other], settings, on=dt.date(2026, 10, 5))
    heads = {h["VLCO"]: h for h in files[jde_zfiles.HEADER_FILE]}
    assert [heads[OWN][c] for c in ("VLMCU", "VLGLBA", "VLDGJ")] == ["21000", "22222", _day(2026, 10, 1)]
    assert [heads[OTHER][c] for c in ("VLMCU", "VLGLBA", "VLDGJ")] == ["HQ100", "11111", _day(2026, 9, 30)]
    units = {(row["VNCO"], row["VNANI"].split(".")[0]) for row in files[jde_zfiles.DIST_FILE]}
    assert units == {(OWN, "21000"), (OTHER, "HQ100")}
    late = jde_voucher._prepare(_invoice(AB, 3, company=OWN, invoice_date="2026-11-04"), settings, "10023")
    assert any("after the open period (it ends 2026-10-31" in p for p in late.problems)
    assert not jde_voucher._prepare(_invoice(AB, 4, company=OTHER, invoice_date="2026-11-04"), settings,
                                    "10023").problems  # fmt: skip
    # Posted through the API, a voucher's period is checked again, as its company's.
    store = SimpleNamespace(get_setting=lambda key, default=None: settings.to_json() if key == "jde_e1" else default)
    run = jde_post._Run(store, 2, None)
    november = _day(2026, 11, 4)
    assert "was closed since its dry run" in run.closed(store, {"pay_items": [{"VLCO": OWN, "VLDGJ": november}]})
    assert run.closed(store, {"pay_items": [{"VLCO": OTHER, "VLDGJ": november}]}) == ""
    # JD Edwards refusing one company's voucher as in a closed period holds that company's month, not another's.
    september = {"VLCO": OTHER, "VLDGJ": _day(2026, 9, 20)}
    run.refusal({"invoice_id": 5, "error": "Period is closed"}, {"pay_items": [{**september, "VLCO": OWN}]})
    assert "JD Edwards refused AP Coder #5's" in run.closed(store, {"pay_items": [{**september, "VLCO": OWN}]})
    assert run.closed(store, {"pay_items": [september]}) == ""


def test_one_company_and_a_company_without_its_own_keep_settings_single_values():
    """B-2833: a company with no values of its own is keyed with Settings' own object; saved and read again, the
    companies' values come back, and settings saved before them read as none."""
    settings = _group()
    assert jde_settings.of_company(settings, OTHER) is settings and jde_settings.of_company(settings, "") is settings
    assert jde_settings.of_company(jde_settings.JdeSettings(), "00001") == jde_settings.JdeSettings()
    again = jde_settings.JdeSettings.from_json(settings.to_json())
    assert again.company_values == settings.company_values
    assert jde_settings.JdeSettings.from_json('{"company": "00001"}').company_values == {}
    own = jde_settings.of_company(settings, "210")  # (the company as typed: zero-padded)
    assert (own.open_from, own.open_to, own.default_bu, own.header_bu) == ("2026-10-01", "2026-10-31", "21000", "21000")
    assert own.bank_glba == {"OPS-CAD": "22222"}
    assert jde_accounts._gl_index(own) is jde_accounts._gl_index(settings)  # (the mapping's index made once)
    only = jde_settings.JdeSettings(company_values={OWN: {"bank_glba": {"OPS-CAD": "22222"}}})
    assert "VLGLBA" in jde_zfiles.header_columns(only) and "VLGLBA" not in jde_zfiles.header_columns(
        jde_settings.JdeSettings())  # fmt: skip


def test_the_pilot_score_compares_each_invoice_on_its_companys_accounts(tmp_path):
    """B-2833: the pilot's score worked out the accounts AP Coder would send with Settings' default business unit, so
    every line of a company with its own was a difference."""
    store = Store(tmp_path / "t.db")
    for n, company in enumerate((OWN, OTHER), 1):
        final = _invoice(AB, n, company=company, invoice_number=f"CCO-{n}")["final_output"]
        store.approve_invoice(store.add_invoice(tmp_path / f"{n}.pdf", final, {}), final, "Pat Tester")
    units = {o.invoice_number: {line["account"][0] for line in o.lines if line["account"]}
             for o in pilot_score.our_invoices(store, _group())}  # fmt: skip
    assert units == {"CCO-1": {"21000"}, "CCO-2": {"HQ100"}}


# --- JD Edwards' tax areas (F4008, card 8) -------------------------------------------------------------------------


def _areas(head: list[str], *rows: tuple[str, ...]) -> tuple[dict, int]:
    records = [dict(zip(head, row, strict=True)) for row in rows]
    return jde_settings.tax_area_table(records, match_columns(head, jde_settings.TAX_AREA_ALIASES))


AREA_HEAD = ["Tax Rate/Area", "Description", "Tax Authority 1", "Tax Rate 1", "Tax Authority 2", "Tax Rate 2",
             "Effective Date", "Expired Date"]  # fmt: skip


def test_a_tax_areas_rows_by_date_are_kept_and_the_one_in_force_on_a_day_is_compared():
    """D-342: JD Edwards keeps a tax area's rate by date (F4008: a row each, with its effective and expired dates).
    Only the row in force the day the file was loaded was kept, its lines summed into one rate, so an area whose rate
    changed was compared as it stood that day. Every row is kept now, each with its lines' rates and authorities,
    and the one in force on a day is the one compared (``area_in_force``); an area saved before still reads."""
    table, left = _areas(AREA_HEAD,
                         ("ZZHST", "Made-up HST, before", "7001", "15", "", "", "2020-01-01", "2025-03-31"),
                         ("ZZHST", "Made-up HST", "7001", "14", "", "", "2025-04-01", "2040-12-31"),
                         ("ZZGP", "Made-up GST and PST", "7001", "5", "7002", "7", "", ""))  # fmt: skip
    assert left == 0 and table["ZZHST"]["description"] == "Made-up HST"
    in_force = jde_settings.area_in_force
    assert in_force(table["ZZHST"], dt.date(2025, 3, 15))["rate"] == 15.0
    assert in_force(table["ZZHST"], dt.date(2025, 4, 15))["rate"] == 14.0
    assert in_force(table["ZZHST"], dt.date(2019, 12, 31)) is None
    both = {"effective": "", "expired": "", "rate": 12.0, "rates": [5.0, 7.0], "authorities": ["7001", "7002"]}
    assert in_force(table["ZZGP"], dt.date(2026, 11, 1)) == both
    saved_before = {"description": "Saved before", "rate": 13.0}  # (a table saved before its rows were kept by date)
    assert in_force(saved_before, dt.date(2026, 11, 1))["rate"] == 13.0
    settings = jde_settings.JdeSettings(tax_map={"NS": jde_settings.TaxArea("ZZHST", "V")})
    for day in (dt.date(2025, 3, 15), dt.date(2025, 4, 15)):  # (Nova Scotia's HST: 15%, then 14% from April 2025)
        assert jde_settings.tax_areas_compared(table, settings, on=day) == []
    assert jde_settings.tax_areas_compared(table, settings, on=dt.date(2019, 6, 1)) == [
        "NS: the tax area ZZHST in Settings is not in force in JD Edwards on 2019-06-01: a voucher on it dated then "
        "is held to key by hand."]  # fmt: skip
    assert jde_settings.tax_areas_compared({"ZZHST": saved_before}, settings, on=dt.date(2026, 11, 1)) == [
        "NS: the tax area ZZHST adds up to 13% in JD Edwards, and NS's taxes to 14%."]  # fmt: skip


def test_a_tax_areas_dates_and_description_are_read_from_jd_edwards_own_fields():
    """B-3073: in F4008 the effective date is EFTJ and the expiry EFDJ (Oracle's data dictionary: Effective Date EFTJ,
    Expiration Date EFDJ), and the area's description TAXA. The reader had the two dates the other way round and took
    DL01 for the description, so a pull titled by JD Edwards' field names read every area as taking effect when it
    expires: none in force, and no description. Each is read from its own field now, and a row whose two dates read
    the wrong way round (a pull titled as the build sheet was) takes the earlier as its effective date."""
    on = dt.date(2026, 11, 1)
    table, left = _areas(["TATXA1", "TATAXA", "TATA1", "TATXR1", "TAEFTJ", "TAEFDJ"],
                         ("ZZGST", "Made-up GST", "7001", "5", "2020-01-01", "2040-12-31"))  # fmt: skip
    era = jde_settings.area_in_force(table["ZZGST"], on)
    assert left == 0 and table["ZZGST"]["description"] == "Made-up GST"
    assert era is not None and (era["effective"], era["expired"]) == ("2020-01-01", "2040-12-31")
    table, _ = _areas(["Tax Rate/Area", "Tax Rate 1", "Effective Date", "Expired Date"],
                      ("ZZGST", "5", "2040-12-31", "2020-01-01"))  # fmt: skip
    era = jde_settings.area_in_force(table["ZZGST"], on)
    assert era is not None and (era["effective"], era["expired"]) == ("2020-01-01", "2040-12-31")


def test_a_tax_areas_dates_are_read_by_their_columns_order_or_as_julian_and_one_that_does_not_read_is_said(tmp_path):
    """F4008's dates were read value by value with no order: written month first or day first with a day of the first
    12 (05/01/2018) they read as none, so the row was in force from any day and the later rate was the one in force
    months early; a pull of the table's own CYYDDD dates (J-01) read none at all, its rows merged into one. Each date
    column is read one way now, as the other readers read theirs (B-3156), JD Edwards' Julian dates are read, and a
    row whose date does not read is left out and said, never merged with another (B-3184)."""
    import pandas as pd

    from ap_coder.ops import jde_loads

    head = ["Tax Rate/Area", "Tax Rate 1", "Effective Date", "Expired Date"]
    month_first = [("ZONH", "11.5", "05/01/2018", "09/30/2027"), ("ZONH", "12.25", "10/01/2027", "12/31/2039")]
    day_first = [("ZONH", "11.5", "01/05/2018", "30/09/2027"), ("ZONH", "12.25", "01/10/2027", "31/12/2039")]
    julian_dates = [("ZONH", "11.5", "118121", "127273"), ("ZONH", "12.25", "127274", "139365")]
    for rows in (month_first, day_first, julian_dates):
        table, left = _areas(head, *rows)
        eras = [(era["effective"], era["expired"], era["rate"]) for era in table["ZONH"]["eras"]]
        assert left == 0 and eras == [("2018-05-01", "2027-09-30", 11.5), ("2027-10-01", "2039-12-31", 12.25)], rows
        assert jde_settings.area_in_force(table["ZONH"], dt.date(2026, 12, 2))["rate"] == 11.5
        assert jde_settings.area_in_force(table["ZONH"], dt.date(2027, 10, 1))["rate"] == 12.25
    # nothing tells the order (every day under 13), or a date that is none: those rows are left out, never merged
    two_ways = [("ZONH", "11.5", "05/01/2018", "09/01/2027"), ("ZONH", "12.25", "10/01/2027", "12/01/2039")]
    table, left = _areas(head, *two_ways)
    assert table == {} and left == 2
    store = Store(tmp_path / "ap.db")
    said = " ".join(jde_loads.load_table(store, "areas", pd.DataFrame(
        [*two_ways, ("ZGST", "5", "", "")], columns=head)))  # fmt: skip
    assert "1 tax area loaded, 2 rows left out" in said and "Effective Date (05/01/2018) read two ways" in said, said
    unread = [("ZONH", "11.5", "2018-05-01", "soon"), ("ZONH", "12.25", "2027-10-01", "2039-12-31")]
    table, left = _areas(head, *unread)
    assert left == 1 and [era["rate"] for era in table["ZONH"]["eras"]] == [12.25]
    said = " ".join(jde_loads.load_table(store, "areas", pd.DataFrame(unread, columns=head)))
    assert "1 row left out" in said and "Expired Date (soon) does not read as a date" in said, said


def test_a_tax_area_rate_under_one_percent_is_never_read_as_a_fraction():
    """B-3074: F4008 keeps a rate as a percent (5.000 is 5%), and a row whose lines added up to less than 1 was read
    as a fraction and multiplied by 100: an area of 0.5% read 50%. A file's rates are read as fractions now only when
    every rate it holds is under 1 (a sheet formatted as percents, .05 for 5%)."""
    on, head = dt.date(2026, 11, 1), ["Tax Rate/Area", "Tax Rate 1", "Tax Rate 2"]

    def read(*rows: tuple[str, ...]) -> dict[str, tuple[float, list[float]]]:
        table, _left = _areas(head, *rows)
        return {area: (era["rate"], era["rates"]) for area, row in table.items()
                if (era := jde_settings.area_in_force(row, on)) is not None}  # fmt: skip

    assert read(("ZZGST", "5", ""), ("ZZLOW", "0.5", ""), ("ZZTWO", "0.25", "0.25")) == {
        "ZZGST": (5.0, [5.0]), "ZZLOW": (0.5, [0.5]), "ZZTWO": (0.5, [0.25, 0.25])}  # fmt: skip
    assert read(("ZZGST", ".05", ""), ("ZZGP", ".05", ".07"), ("ZZNONE", "0", "")) == {
        "ZZGST": (5.0, [5.0]), "ZZGP": (12.0, [5.0, 7.0]), "ZZNONE": (0.0, [0.0])}  # fmt: skip


def test_a_tax_areas_vat_expense_lines_are_left_out_of_its_rate_and_their_share_is_said():
    """D-343 (the contract's TAX-ARE-08): a line 3 to 5 of a tax area marked VAT Expense holds the percent of its tax
    that is not recoverable (Oracle's P4008), not a rate of its own, and was added into the area's rate: an area of
    5% whose half is not recoverable read 55%. Such a line is left out of the rate now and kept as the area's share
    not recoverable, said where Settings gives the area to a province."""
    on = dt.date(2026, 11, 1)
    table, left = _areas(["Tax Rate/Area", "Tax Rate 1", "Tax Rate 3", "VAT Expense 3"],
                         ("XXXXXX", "5.000", "50.000", "R"), ("ZZGP", "5", "7", ""))  # fmt: skip
    assert left == 0 and jde_settings.area_in_force(table["XXXXXX"], on) == {
        "effective": "", "expired": "", "rate": 5.0, "rates": [5.0, 0.0, 50.0], "authorities": ["", "", ""],
        "not_recoverable": 50.0}  # fmt: skip
    assert jde_settings.area_in_force(table["ZZGP"], on)["rate"] == 12.0
    by_fields, _ = _areas(["TATXA1", "TATXR1", "TATXR4", "TATT4"], ("XXXXXX", ".05", ".5", "R"))
    assert jde_settings.area_in_force(by_fields["XXXXXX"], on)["rate"] == 5.0
    settings = jde_settings.JdeSettings(tax_map={"AB": jde_settings.TaxArea("XXXXXX", "V")})
    said = "AB: the tax area XXXXXX keeps 50% of its tax in the expense in JD Edwards (VAT Expense), not recovered."
    assert jde_settings.tax_areas_compared(table, settings, on=on) == [said]


def test_an_older_ap_coder_still_reads_each_tax_areas_rate_after_the_areas_are_kept_by_date():
    """B-3087: D-342 kept each tax area as its rows by date ({"description", "eras"}) under the same setting, and
    dropped the area's "rate" an older AP Coder reads (its ``tax_areas_compared``: ``row["rate"]`` of each area
    Settings names): gone back to an older build (docs/UPGRADING.md: it opens the database as it is), JD Edwards files
    failed whole (KeyError: 'rate'). Each area keeps its "rate" beside its rows now, as an older build had it: the
    rate of the row in force the day the file is loaded, else of its latest row; this build reads the rows by date."""
    rows = (("ZZHST", "Made-up HST, before", "7001", "15", "", "", "2020-01-01", "2025-03-31"),
            ("ZZHST", "Made-up HST", "7001", "14", "", "", "2025-04-01", "2040-12-31"),
            ("ZZGP", "Made-up GST and PST", "7001", "5", "7002", "7", "", ""),
            ("ZZOLD", "Made-up, expired", "7001", "8", "", "", "2010-01-01", "2012-12-31"))  # fmt: skip
    records = [dict(zip(AREA_HEAD, row, strict=True)) for row in rows]
    columns = match_columns(AREA_HEAD, jde_settings.TAX_AREA_ALIASES)
    table, _left = jde_settings.tax_area_table(records, columns, today=dt.date(2025, 3, 15))
    assert {area: row["rate"] for area, row in table.items()} == {"ZZHST": 15.0, "ZZGP": 12.0, "ZZOLD": 8.0}
    table, _left = jde_settings.tax_area_table(records, columns, today=dt.date(2026, 11, 1))
    assert {area: row["rate"] for area, row in table.items()} == {"ZZHST": 14.0, "ZZGP": 12.0, "ZZOLD": 8.0}
    assert jde_settings.area_in_force(table["ZZHST"], dt.date(2025, 3, 15))["rate"] == 15.0  # (the rows still read)


def test_tax_rates_written_without_their_decimal_point_are_read_with_three_decimals_and_said(tmp_path):
    """A pull straight from F4008 writes each rate as the table keeps it, without its decimal point (5000 for 5.000%,
    J-67): the rates were kept as 5000%, every area's rate check silently off and Settings saying an area adds up to
    5000%. A file whose every rate is above 100 (no percent is) is read with three decimals now and said so; one where
    only some are leaves those rows out and names them, never keeping a rate of 5000% (J-68, B-3224)."""
    import pandas as pd

    from ap_coder.ops import jde_loads

    on, head = dt.date(2026, 12, 2), ["Tax Rate/Area", "Tax Rate 1", "Tax Rate 2", "Effective Date", "Expired Date"]
    raw = [("ZGST", "5000", "0", "0", "0"), ("ZONH", "13000", "", "0", "0"), ("ZQCGQ", "5000", "9975", "0", "0")]
    table, left = _areas(head, *raw)
    rates = {area: jde_settings.area_in_force(row, on)["rates"] for area, row in table.items()}
    assert left == 0 and rates == {"ZGST": [5.0, 0.0], "ZONH": [13.0], "ZQCGQ": [5.0, 9.975]}, rates
    settings = jde_settings.JdeSettings(tax_map={"AB": jde_settings.TaxArea("ZGST", "V"),
                                                 "ON": jde_settings.TaxArea("ZONH", "V"),
                                                 "QC": jde_settings.TaxArea("ZQCGQ", "C")})  # fmt: skip
    assert jde_settings.tax_areas_compared(table, settings, on=on) == []
    assert jde_settings.raw_rates_said(table) == [jde_settings.RAW_RATES]
    store = Store(tmp_path / "ap.db")
    said = " ".join(jde_loads.load_table(store, "areas", pd.DataFrame(raw, columns=head)))
    assert "3 tax areas loaded." in said and jde_settings.RAW_RATES in said and "5000%" not in said, said
    assert "5000 as 5.000%" in jde_settings.RAW_RATES
    # only some rows written so: they read no way, so they are left out and named
    mixed = [("ZGST", "5", "", "0", "0"), ("ZONH", "13000", "", "0", "0"), ("ZBCGP", "5", "7000", "0", "0")]
    table, left = _areas(head, *mixed)
    assert set(table) == {"ZGST"} and left == 2 and jde_settings.raw_rates_said(table) == []
    said = " ".join(jde_loads.load_table(Store(tmp_path / "mixed.db"), "areas", pd.DataFrame(mixed, columns=head)))
    assert "1 tax area loaded, 2 rows left out" in said and "2 rows have a tax rate above 100 (ZONH, ZBCGP)" in said
    assert jde_settings.RAW_RATES not in said, said
    # a file read as before: no word of it
    table, _left = _areas(head, ("ZGST", "5.000", "", "0", "0"), ("ZONH", "13", "", "0", "0"))
    assert jde_settings.raw_rates_said(table) == []
    assert jde_loads.areas_unread(pd.DataFrame([("ZGST", "5.000", "", "0", "0")], columns=head)) == []


def test_a_row_left_out_for_another_reason_does_not_change_what_the_load_says_of_rates_without_their_decimal_point(
    tmp_path,
):  # fmt: skip
    """Rates written without their decimal point beside a row the table leaves out anyway (no tax area, or a date that
    does not read) carrying a rate as a percent: the table read the others with three decimals, but the load said
    their rows were left out and their rates not used. It says what the table did now (B-3248)."""
    import pandas as pd

    from ap_coder.ops import jde_loads

    head = ["Tax Rate/Area", "Tax Rate 1", "Effective Date", "Expired Date"]
    for odd in (("", "7", "0", "0"), ("ZNSH", "15", "sometime", "0")):
        rows = [("ZGST", "5000", "0", "0"), ("ZNBH", "15000", "0", "0"), odd]
        table, left = _areas(head, *rows)
        assert {a: r["rate"] for a, r in table.items()} == {"ZGST": 5.0, "ZNBH": 15.0} and left == 1, table
        said = " ".join(
            jde_loads.load_table(Store(tmp_path / f"{len(odd[0])}.db"), "areas", pd.DataFrame(rows, columns=head))
        )
        assert jde_settings.RAW_RATES in said and "rate above 100" not in said, said
