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
        assert import_specs.workbook_report(headers) == "aai", headers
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
