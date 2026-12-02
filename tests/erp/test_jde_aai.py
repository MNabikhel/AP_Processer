"""JD Edwards' AAIs (F0012, ``erp/jde_aai.py``): read by field name and by data-dictionary title, kept whole, and what
they offer for the objects of the lines JD Edwards adds to a voucher itself (J-46), never saved until a person clicks
(made-up items and objects; the offset ZIC made up; D-374)."""

from __future__ import annotations

import json

from ap_coder.coding import vendor_info
from ap_coder.coding.vendors import master_columns, master_rows
from ap_coder.core.headers import match_columns
from ap_coder.core.store import Store
from ap_coder.core.store.vendor_master import INTERCOMPANY_CLASSES_SETTING
from ap_coder.erp import import_specs, jde_aai
from ap_coder.web.files import jde_refusal

FIELDS = ["KGITEM", "KGCO", "KGMCU", "KGOBJ", "KGSUB", "KGDL01"]
TITLES = ["Item Number", "Company", "Business Unit", "Object Account", "Subsidiary", "Description"]
ROWS = [["PC", "00000", "", "4110", "", "Trade payables"], ["PCZIC", "00000", "", "4120", "", "Group payables"],
        ["PCRETN", "00000", "", "4130", "", "Retainage payables"], ["PTZGST", "00000", "", "2310", "", "GST"],
        ["PB", "00000", "1", "1110", "", "Bank"], ["PCZOT", "00000", "", "4140", "", "Other offset"]]  # fmt: skip


def _load(store: Store, headers: list[str] = FIELDS) -> None:
    records = [dict(zip(headers, row, strict=True)) for row in ROWS]
    table, left = jde_aai.aai_table(records, match_columns(headers, jde_aai.AAI_ALIASES))
    assert not left and len(table) == len(ROWS)
    store.set_setting(jde_aai.AAI_SETTING, json.dumps(table))


def _group_supplier(store: Store) -> None:
    """A supplier of the group carrying the offset ZIC (D-353), as the supplier master gives it."""
    head = ["Address Number", "Alpha Name", "Sch Typ", "G/L Offset", "Country"]
    values = [["10023", "MAPLE GROUP SERVICES LTD", "V", "ZIC", "CA"]]
    records = [dict(zip(head, row, strict=True)) for row in values]
    found = vendor_info.in_master(head)
    where = {"erp_id": 0, "vendor_name": 1, **{f: head.index(h) for f, h in found.items()}}
    info, _left = vendor_info.rows_of([tuple(row) for row in values], where)
    store.import_vendor_info(vendor_info.with_master(master_rows(records, master_columns(head)), info), info)
    store.set_setting(INTERCOMPANY_CLASSES_SETTING, "ZIC")


def test_the_aais_are_read_by_their_fields_and_their_data_dictionary_titles_and_told_as_f0012():
    for headers in (FIELDS, TITLES, [f[2:] for f in FIELDS]):
        assert set(match_columns(headers, jde_aai.AAI_ALIASES)) >= {"item", "company", "object", "business_unit"}
        assert import_specs.workbook_report(headers, ROWS) == "aai", headers
        assert import_specs.check(import_specs.SPECS["aai"], headers).ok
    records = [dict(zip(FIELDS, row, strict=True)) for row in [*ROWS, ["", "00000", "", "9", "", "no item"]]]
    table, left = jde_aai.aai_table(records, match_columns(FIELDS, jde_aai.AAI_ALIASES))
    assert left == 1 and table["00000 PCZIC"]["object"] == "4120"


def test_each_payable_and_tax_object_is_offered_and_nothing_is_saved_until_clicked(tmp_path):
    store = Store(tmp_path / "a.db")
    _load(store)
    offered = {(o.kind, o.object) for o in jde_aai.offers(store)}
    # (PCZIC is no offset of the group's until a supplier carries it or a person ticks it; PB is never offered)
    assert offered == {("trade", "4110"), ("retainage", "4130"), ("tax", "2310")}
    assert jde_aai.others(store) == {"ZIC": ["4120"], "ZOT": ["4140"]}
    _group_supplier(store)
    offered = {(o.kind, o.object) for o in jde_aai.offers(store)}
    assert offered == {("trade", "4110"), ("intercompany", "4120"), ("retainage", "4130"), ("tax", "2310")}
    assert jde_aai.others(store) == {"ZOT": ["4140"]} and "1110" not in str(jde_aai.offers(store))
    assert store.journal_objects() == {"trade": (), "intercompany": (), "retainage": (), "tax": ()}
    jde_aai.use(store, "trade", ["4110"])
    assert store.journal_objects()["trade"] == ("4110",)
    assert ("trade", "4110") not in {(o.kind, o.object) for o in jde_aai.offers(store)}
    jde_aai.use(store, "intercompany", ["4140"])  # (ZOT ticked by a person)
    assert store.journal_objects()["intercompany"] == ("4140",) and jde_aai.others(store) == {}


def test_a_sheet_titled_item_company_object_is_told_as_the_aais_only_when_its_items_look_like_aai_items():
    """A sheet whose item column has a title any list may have (Item, Item Number, ITEM) is the AAIs only when the
    items under it are as AAI items are named (J-46: PC, PCyyyy, PT, PB, two letters then letters or digits): an
    inventory list titled Item, Company, Object is no AAI table, and isn't refused on another page as one. Under
    the build sheet's own title (AAI Item, KGITEM) its items need not be seen (B-3157)."""
    stock = [["10023-A", "00001", "1410"], ["BOLT 3/8 IN", "00001", "1410"]]
    for headers in (["Item", "Company", "Object"], ["Item Number", "Company", "Object Account"]):
        assert import_specs.recognise(headers, stock) is None and import_specs.aai_list(headers) is False, headers
        assert import_specs.workbook_report(headers, stock) is None
        assert jde_refusal([headers, *stock]) == ""
    for headers in (TITLES, [f[2:] for f in FIELDS]):
        assert import_specs.recognise(headers, ROWS) == "aai" == import_specs.workbook_report(headers, ROWS), headers
    for headers in (["AAI Item", "Company", "Object Account"], FIELDS[:4]):
        assert import_specs.recognise(headers) == "aai", headers
    assert import_specs.recognise([*TITLES, "Sequence Number"]) == "aai"  # (F0012's own column beside them)


def test_f0012_under_the_query_tools_default_titles_is_the_aais_whatever_its_first_rows(tmp_path):
    """B-3174: F0012 exported under the query tool's default titles (Item Number, Company, Business Unit, Object
    Account, Subsidiary, Description), no sequence number, sorted so its first rows are families AP Coder doesn't read
    (GL, RC, SI), is the AAIs, as it was before B-3165: on a page's upload, in the workbook and in a pull's CSV part."""
    from ap_coder.ops import jde_import

    others = [[f"{family}{n}", "00001", "", f"{3000 + n}", "", "Other"] for family in ("GLG", "RC", "SI")
              for n in range(1, 6)]  # fmt: skip
    rows = [*others, ["PCZIC", "00001", "", "4120", "", "Group payables"]]
    first = rows[:9]
    assert import_specs.recognise(TITLES, first) == "aai" and import_specs.workbook_report(TITLES, first) == "aai"
    assert "AAIs" in jde_refusal([TITLES, *first])
    bare = ["Item", "Company", "Object"]
    lines = [",".join(bare), *(",".join([r[0], r[1], r[3]]) for r in rows)]
    folder = tmp_path
    (folder / "pull.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert jde_import._csv_part(folder / "pull.csv").key == "aai"  # (the whole item column read: PCZIC is the 16th)


def test_a_sheet_of_plain_stock_codes_titled_item_company_object_is_not_the_aais():
    """Stock codes of letters alone (BOLT, NUT) are shaped as AAI items are, so under the bare titles Item, Company,
    Object a sheet is the AAIs only when one of its items is of a family AP Coder reads (J-46: the payable PC, the
    taxes PT, the bank PB, and what follows them: PCRETN, PTyyyy); the AAIs' other items beside them change nothing
    (B-3165)."""
    stock = [["BOLT", "00001", "1410"], ["NUT", "00001", "1410"], ["WASHER", "00001", "1410"]]
    aais = [["GLG4", "00001", "", "3999"], ["PTZGST", "00001", "", "2310"], ["RC", "00001", "", "1210"]]
    for headers in (["Item", "Company", "Object"], ["Item Number", "Company", "Object Account"]):
        assert import_specs.aai_list(headers, stock) is False, headers
        assert import_specs.recognise(headers, stock) is None and import_specs.workbook_report(headers, stock) is None
        assert jde_refusal([headers, *stock]) == ""
    for headers in (["Item", "Company", "Business Unit", "Object"], TITLES[:4]):
        assert import_specs.recognise(headers, aais) == "aai", headers
        assert import_specs.recognise(headers, [row for row in aais if row[0] != "PTZGST"]) is None, headers
    assert import_specs.recognise(["AAI Item", "Company", "Object Account"], [r[:2] + r[3:] for r in stock]) == "aai"
