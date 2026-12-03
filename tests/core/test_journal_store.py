"""Last year's coding kept by the store (``core/store/journal.py``): JD Edwards' Transaction Journal as the reader
read it, every voucher and line in tables of their own, a file at a time. The journals are a made-up company's
(``ap_coder.bench.jde_company``), checked against the truth they were written from."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import sqlite3
import time
from dataclasses import replace
from decimal import Decimal

import pytest

from ap_coder.bench import jde_company, jde_exports
from ap_coder.core.store import Store
from ap_coder.core.store import journal as part
from ap_coder.erp import journal as jr
from ap_coder.ops import journal_cmd

AT = jde_exports.JOURNAL_POSITIONS


@pytest.fixture(scope="module")
def truth():
    return jde_company.build(1, "small")


def _read(truth, data=None):
    """(the journal as read with the company's own objects, its file's bytes)."""
    company = truth.company
    data = jde_exports.journal_csv(truth) if data is None else data
    objects = jr.PayableObjects((company.payable_object,), (company.intercompany_object,))
    return jr.read_journal(data, payable_objects=objects, tax_objects=(company.gst_object,)), data


def _load(store, truth, name="journal.csv", data=None, actor="pat"):
    journal, data = _read(truth, data)
    return store.import_journal(journal, source_name=name, source_hash=hashlib.sha256(data).hexdigest(), actor=actor)


def _csv(rows):
    text = io.StringIO(newline="")
    csv.writer(text, lineterminator="\r\n").writerows(rows)
    return text.getvalue().encode("utf-8-sig")


def _said(vouchers):
    """Vouchers as the store gives them, without what tells one load from another."""
    return [{k: v for k, v in voucher.items() if k not in ("id", "file_id", "row")}
            | {"lines": [{k: v for k, v in line.items() if k != "row"} for line in voucher["lines"]]}
            for voucher in vouchers]  # fmt: skip


def test_a_database_with_no_journal_has_the_tables_empty(store):
    assert store.journal_files() == [] and store.journal_vouchers() == [] and store.journal_suppliers() == []
    assert store.journal_lines_for("740075") == [] and store.journal_stamp() == 0
    assert store.journal_objects() == {"trade": (), "intercompany": (), "retainage": (), "tax": ()}
    assert store.forget_journal(1) == 0 and store.forget_journals() == 0
    assert store.events(actions=["journal_imported", "journal_forgotten"]) == [] and store.journal_stamp() == 0


def test_the_kinds_are_the_readers(store):
    assert (part.CODING, part.PAYABLE, part.TAX) == (jr.CODING, jr.PAYABLE, jr.TAX)


def test_the_small_journal_is_kept_as_the_truth_has_it(store, truth):
    kinds = {number: truth.supplier(number).kind for number in {v.supplier for v in truth.vouchers}}
    affiliates = [v for v in truth.vouchers if kinds[v.supplier] == "affiliate"]
    odd = [v for v in truth.vouchers if v.oddity == "unbalanced"]
    learned = [v for v in truth.vouchers if v not in affiliates and v not in odd]
    result = _load(store, truth)
    assert result == {
        "file_id": 1, "name": "journal.csv", "loaded": True, "first_date": "2024-01-15", "last_date": "2024-12-30",
        "vouchers": len(truth.vouchers), "lines": 405, "coding_lines": sum(len(v.lines) for v in truth.vouchers),
        "payable_lines": sum(len(v.pay_items) for v in truth.vouchers),
        "tax_lines": sum(1 for v in truth.vouchers for item in v.pay_items if item.tax),
        "affiliates": len(affiliates), "unbalanced": len(odd),
        "credits": sum(1 for v in truth.vouchers if v.oddity == "negative"),
        "learned_vouchers": len(learned), "learned_lines": sum(len(v.lines) for v in learned),
        "added": len(truth.vouchers), "already": 0, "unlearned": 0, "voided_before": 0, "skipped": {},
    }  # fmt: skip
    assert (result["vouchers"], result["coding_lines"], result["affiliates"], result["unbalanced"]) == (120, 195, 16, 1)
    kept = store.journal_vouchers()
    assert len(kept) == len(truth.vouchers)
    for got, voucher in zip(kept, truth.vouchers, strict=True):  # the file's order: by G/L date
        supplier = truth.supplier(voucher.supplier)
        assert (got["doc_type"], got["company"], got["gl_date"]) == ("PV", "00210", voucher.gl_date.isoformat())
        assert (got["supplier_number"], got["supplier_name"]) == (str(supplier.number), supplier.name[:26].strip())
        assert got["affiliate"] is (supplier.kind == "affiliate")
        assert got["balanced"] is (voucher.oddity != "unbalanced") and got["both_columns"] is not got["balanced"]
        assert got["credit"] is (voucher.oddity == "negative")
        coding = [line for line in got["lines"] if line["kind"] == "coding"]
        sign = -1 if voucher.oddity == "unbalanced" else 1  # (printed as credits on the voucher that does not balance)
        assert [(line["account"], line["amount"], line["remark"]) for line in coding] == [
            (line.account, sign * float(line.amount), line.remark[:30]) for line in voucher.lines]  # fmt: skip
        assert got["coding_lines"] == len(voucher.lines) and [line["n"] for line in got["lines"]] == list(
            range(1, len(got["lines"]) + 1))  # fmt: skip
        if got["balanced"]:
            assert got["gross"] == float(voucher.gross) and got["tax"] == float(voucher.tax)
        own = [line for line in got["lines"] if line["kind"] != "coding"]
        payable = "2150" if got["affiliate"] else "2110"
        assert {line["object"] for line in own} <= {payable, "2420"}
        assert [line["kind"] for line in own if line["object"] == payable] == ["payable"] * len(voucher.pay_items)
        assert sum(line["kind"] == "tax" for line in own) == sum(1 for item in voucher.pay_items if item.tax)
    line = kept[0]["lines"][0]
    assert line["account"] == f"{line['business_unit']}.{line['object']}" + (
        f".{line['subsidiary']}" if line["subsidiary"] else "")  # fmt: skip
    assert line["description"] == truth.account(line["account"]).description[:24]


def test_the_file_is_listed_with_who_when_and_what_it_holds(store, truth):
    journal, data = _read(truth)
    digest = hashlib.sha256(data).hexdigest()
    objects = {"trade": ["2110"], "intercompany": ["2150"], "retainage": [], "tax": ["2420"]}
    store.import_journal(journal, source_name="R09321 2024.csv", source_hash=digest, actor="pat", objects=objects,
                         dates_read="month first")  # fmt: skip
    (listed,) = store.journal_files()
    assert listed["loaded_at"][:4].isdigit() and len(listed["loaded_at"]) == 19
    assert {k: v for k, v in listed.items() if k != "loaded_at"} == {
        "id": 1, "name": "R09321 2024.csv", "hash": digest, "loaded_by": "pat", "first_date": "2024-01-15",
        "last_date": "2024-12-30", "vouchers": 120, "counted": 120, "lines": 405, "coding_lines": 195,
        "payable_lines": 129, "tax_lines": 81, "affiliates": 16, "unbalanced": 1, "credits": 1,
        "learned_vouchers": 103, "learned_lines": 154, "objects": objects, "control_total_differs": False,
        "dates_read": "month first",
    }  # fmt: skip
    (event,) = store.events(actions=["journal_imported"])
    assert event["actor"] == "pat" and event["detail"] == {
        "file": "R09321 2024.csv", "file_id": 1, "first_date": "2024-01-15", "last_date": "2024-12-30",
        "vouchers": 120, "added": 120, "already": 0, "coding_lines": 195}  # fmt: skip
    assert store.journal_stamp() == 1


def test_the_same_file_again_adds_nothing(store, truth):
    first = _load(store, truth)
    before = (store.journal_stamp(), store.events_stamp(), store.journal_vouchers(), store.journal_files())
    again = _load(store, truth, name="the same, renamed.csv", actor="sam")
    assert again == {**first, "name": "the same, renamed.csv", "loaded": False, "added": 0, "already": 120,
                     "skipped": {part.SAME_FILE: 120}}  # fmt: skip
    assert (store.journal_stamp(), store.events_stamp(), store.journal_vouchers(), store.journal_files()) == before


@pytest.fixture(scope="module")
def whole(truth, tmp_path_factory):
    """The whole journal's vouchers as a store that loaded it in one file gives them."""
    store = Store(tmp_path_factory.mktemp("whole") / "ap_coder.db")
    _load(store, truth)
    return _said(store.journal_vouchers())


def test_two_files_that_overlap_count_a_voucher_once(store, truth, whole):
    first = _load(store, replace(truth, vouchers=truth.vouchers[:80]), "first.csv")
    assert (first["vouchers"], first["added"], first["already"], first["skipped"]) == (80, 80, 0, {})
    journal, _ = _read(replace(truth, vouchers=truth.vouchers[40:]))
    assert store.journal_already(journal) == 40  # known before it is loaded, nothing written
    second = _load(store, replace(truth, vouchers=truth.vouchers[40:]), "second.csv")
    assert (second["vouchers"], second["added"], second["already"]) == (80, 40, 40)
    assert second["skipped"] == {part.IN_ANOTHER_FILE: 40}
    assert _said(store.journal_vouchers()) == whole  # the year, each voucher once
    assert [(f["name"], f["vouchers"], f["counted"]) for f in store.journal_files()] == [
        ("second.csv", 80, 40), ("first.csv", 80, 80)]  # fmt: skip
    assert store.events(actions=["journal_imported"])[0]["detail"]["already"] == 40
    supplier = str(truth.vouchers[50].supplier)  # in both files
    lines = store.journal_lines_for(supplier, kinds=("coding", "payable", "tax"), include_affiliates=True,
                                    include_unbalanced=True)  # fmt: skip
    assert len(lines) == sum(len(v["lines"]) for v in whole if v["supplier_number"] == supplier)
    # The first file forgotten: what the second also holds is counted from the second, nothing of it is lost.
    stamp = store.journal_stamp()
    assert store.forget_journal(first["file_id"], actor="pat") == 80
    assert _said(store.journal_vouchers()) == whole[40:] and store.journal_stamp() == stamp + 1
    assert [(f["name"], f["counted"]) for f in store.journal_files()] == [("second.csv", 80)]
    (event,) = store.events(actions=["journal_forgotten"])
    assert event["actor"] == "pat" and event["detail"] == {"files": ["first.csv"], "vouchers": 80}
    assert store.forget_journal(first["file_id"]) == 0 and store.forget_journal(second["file_id"]) == 80
    assert store.journal_vouchers() == [] and store.journal_files() == [] and store.journal_suppliers() == []


def test_two_vouchers_alike_in_one_file_are_two_vouchers(store, truth):
    twin = truth.vouchers[3]
    twice = replace(truth, vouchers=[*truth.vouchers[:4], twin, *truth.vouchers[4:10]])
    result = _load(store, twice, "twice.csv")
    assert (result["vouchers"], result["added"], result["already"]) == (11, 11, 0)
    once = _load(store, replace(truth, vouchers=truth.vouchers[2:6]), "once.csv")
    assert (once["vouchers"], once["added"], once["already"]) == (4, 0, 4)  # the file with both keeps counting
    assert len(store.journal_vouchers()) == 11
    store.forget_journal(result["file_id"])
    assert len(store.journal_vouchers()) == 4


def test_forgetting_every_journal_empties_the_tables(store, truth):
    _load(store, replace(truth, vouchers=truth.vouchers[:30]), "a.csv")
    _load(store, replace(truth, vouchers=truth.vouchers[30:60]), "b.csv")
    assert store.forget_journals(actor="pat") == 60
    assert store.journal_files() == [] and store.journal_vouchers() == []
    assert store.journal_lines_for(str(truth.vouchers[0].supplier)) == []
    assert store.events(actions=["journal_forgotten"])[0]["detail"] == {"files": ["a.csv", "b.csv"], "vouchers": 60}
    assert store.journal_stamp() == 3 and store.forget_journals() == 0 and store.journal_stamp() == 3


def test_a_supplier_number_keeps_its_leading_zeros_and_is_found_with_or_without(store, truth):
    number = str(truth.vouchers[0].supplier)
    rows = jde_exports.journal_rows(truth)
    for row in rows:
        if len(row) > AT["supplier_number"] and row[AT["supplier_number"]] == number and "." in row[AT["account"]]:
            row[AT["supplier_number"]] = "00" + number
    _load(store, truth, data=_csv(rows))
    kept = store.journal_vouchers(supplier_number=number)
    assert kept and {v["supplier_number"] for v in kept} == {"00" + number}
    assert store.journal_vouchers(supplier_number="00" + number) == kept
    lines = store.journal_lines_for(number)
    assert lines and lines == store.journal_lines_for(f" 0000{number} ")
    assert {line["supplier_number"] for line in lines} == {"00" + number}
    assert "00" + number in {s["supplier_number"] for s in store.journal_suppliers()}
    assert part.supplier_key("00740075") == part.supplier_key(" 740075 ") == "740075"
    assert (part.supplier_key("000"), part.supplier_key(""), part.supplier_key(None)) == ("0", "", "")


def test_a_suppliers_lines_are_its_coding_by_date_with_what_the_voucher_says(store, truth):
    _load(store, truth)
    busiest = max({v.supplier for v in truth.vouchers}, key=lambda n: sum(v.supplier == n for v in truth.vouchers))
    own = [v for v in truth.vouchers if v.supplier == busiest]
    good = [v for v in own if v.oddity != "unbalanced"]
    lines = store.journal_lines_for(str(busiest))
    assert [(line["gl_date"], line["account"], line["amount"], line["remark"]) for line in lines] == [
        (v.gl_date.isoformat(), line.account, float(line.amount), line.remark[:30]) for v in good for line in v.lines
    ]
    assert {line["kind"] for line in lines} == {"coding"} and len(good) < len(own)  # one of its vouchers is left out
    by_voucher: dict[int, int] = {}
    for line in lines:
        by_voucher[line["voucher_id"]] = by_voucher.get(line["voucher_id"], 0) + 1
        assert (line["affiliate"], line["balanced"], line["company"], line["doc_type"]) == (False, True, "00210", "PV")
        assert set(line) == {"voucher_id", "n", "gl_date", "company", "doc_type", "supplier_number", "supplier_name",
                             "account", "business_unit", "object", "subsidiary", "description", "amount", "remark",
                             "kind", "subledger", "subledger_type", "units", "voucher_coding_lines", "affiliate",
                             "credit", "balanced"}  # fmt: skip
    assert all(line["voucher_coding_lines"] == by_voucher[line["voucher_id"]] for line in lines)
    everything = store.journal_lines_for(str(busiest), include_unbalanced=True)
    assert len(everything) == sum(len(v.lines) for v in own)
    own_lines = store.journal_lines_for(str(busiest), kinds=("payable", "tax"))
    assert {line["kind"] for line in own_lines} == {"payable", "tax"} and {line["object"] for line in own_lines} == {
        "2110", "2420"}  # fmt: skip
    # An affiliate's coding is there to be asked for, not given otherwise.
    affiliate = next(v.supplier for v in truth.vouchers if truth.supplier(v.supplier).kind == "affiliate")
    assert store.journal_lines_for(str(affiliate)) == []
    assert all(line["affiliate"] for line in store.journal_lines_for(str(affiliate), include_affiliates=True))
    assert store.journal_lines_for("999999999") == []


def _void(voucher, days=6):
    """The voucher voided in JD Edwards: each of its lines again, negative, a few days later (the report prints no
    document number to tie the two)."""
    lines = tuple(replace(line, amount=-line.amount) for line in voucher.lines)
    items = tuple(replace(i, gross=-i.gross, taxable=-i.taxable, tax=-i.tax) for i in voucher.pay_items)
    return replace(voucher, gl_date=voucher.gl_date + dt.timedelta(days=days), lines=lines, pay_items=items)


@pytest.mark.parametrize("files", [1, 2])
def test_a_voided_voucher_and_its_void_count_for_nothing_in_one_file_or_across_two(store, truth, files):
    """D-258: a miscoded voucher voided counted as two lines to the wrong account. Its negative lines cancel the
    lines they reverse (the same account string, amount and remark), in the same file or one loaded after; the made-up
    company's credits, which reverse nothing, stay as they were."""
    busiest = max({v.supplier for v in truth.vouchers}, key=lambda n: sum(v.supplier == n for v in truth.vouchers))
    before = store.journal_lines_for(str(busiest))  # (empty: nothing loaded yet)
    voided = next(v for v in truth.vouchers if v.supplier == busiest and not v.oddity and len(v.lines) > 1)
    void = _void(voided)
    if files == 1:
        _load(store, replace(truth, vouchers=sorted([*truth.vouchers, void], key=lambda v: v.gl_date)))
    else:
        _load(store, truth)
        before = store.journal_lines_for(str(busiest))
        _load(store, replace(truth, vouchers=[void]), name="voids.csv")
    lines = store.journal_lines_for(str(busiest))
    kept = [v for v in truth.vouchers if v.supplier == busiest and v.oddity != "unbalanced" and v is not voided]
    assert [(line["gl_date"], line["account"], line["amount"]) for line in lines] == [
        (v.gl_date.isoformat(), line.account, float(line.amount)) for v in kept for line in v.lines
    ]
    assert files == 1 or len(before) == len(lines) + len(voided.lines)
    credits = [v for v in truth.vouchers if v.oddity == "negative"]
    assert credits and all(
        any(line["amount"] == float(c.lines[0].amount) for line in store.journal_lines_for(str(c.supplier)))
        for c in credits
    )
    # The journal as a whole (what a supplier it does not have is offered from) counts them as the supplier's do.
    assert sum(r["lines"] for r in store.journal_remarks() if r["supplier_key"] == str(busiest)) == len(lines)


def test_the_suppliers_and_the_vouchers_of_a_period(store, truth):
    _load(store, truth)
    suppliers = store.journal_suppliers()
    numbers = {v.supplier for v in truth.vouchers}
    assert {s["supplier_number"] for s in suppliers} == {str(n) for n in numbers}
    assert [s["vouchers"] for s in suppliers] == sorted((s["vouchers"] for s in suppliers), reverse=True)
    for s in suppliers:
        own = [v for v in truth.vouchers if str(v.supplier) == s["supplier_number"]]
        supplier = truth.supplier(own[0].supplier)
        learned = [] if supplier.kind == "affiliate" else [v for v in own if v.oddity != "unbalanced"]
        assert (s["supplier_name"], s["vouchers"]) == (supplier.name[:26].strip(), len(own))
        assert s["affiliate_vouchers"] == (len(own) if supplier.kind == "affiliate" else 0)
        assert s["coding_lines"] == sum(len(v.lines) for v in learned)
        assert s["accounts"] == len({line.account for v in learned for line in v.lines})
        assert (s["first_date"], s["last_date"]) == (own[0].gl_date.isoformat(), own[-1].gl_date.isoformat())
    march = store.journal_vouchers("2024-03-01", "2024-03-31")
    assert len(march) == sum(1 for v in truth.vouchers if v.gl_date.month == 3) > 0
    assert [v["gl_date"] for v in march] == sorted(v["gl_date"] for v in march)
    assert len(store.journal_vouchers(start="2024-07-01")) == sum(1 for v in truth.vouchers if v.gl_date.month >= 7)
    one = store.journal_vouchers("2024-01-01", "2024-06-30", supplier_number=suppliers[0]["supplier_number"])
    assert one and {v["supplier_number"] for v in one} == {suppliers[0]["supplier_number"]}
    assert all(v["gl_date"] <= "2024-06-30" for v in one)


def test_a_journal_whose_control_total_differs_is_kept_and_marked_so(store, truth):
    rows = jde_exports.journal_rows(truth)
    rows[-1][AT["debit"]] = "1.00"
    journal, data = _read(truth, _csv(rows))
    assert journal.totals.differ
    store.import_journal(journal, source_name="cut.csv", source_hash=hashlib.sha256(data).hexdigest())
    assert store.journal_files()[0]["control_total_differs"] is True  # (the command is what refuses it)


def test_a_journal_with_no_voucher_is_refused_and_nothing_is_written(store, truth):
    journal, data = _read(replace(truth, vouchers=[]))
    with pytest.raises(ValueError, match="no voucher"):
        store.import_journal(journal, source_name="empty.csv", source_hash=hashlib.sha256(data).hexdigest())
    assert store.journal_files() == [] and store.journal_stamp() == 0 and store.events() == []


def test_a_load_that_stopped_half_way_is_never_read_and_the_file_loads_again(store, truth, monkeypatch):
    monkeypatch.setattr(part, "VOUCHERS_A_WRITE", 50)
    wrote = part.JournalMixin._write_journal_vouchers
    calls = []

    def stops(conn, file_id, vouchers):
        calls.append(len(vouchers))
        if len(calls) == 2:
            raise OSError("the disk is full")
        wrote(conn, file_id, vouchers)

    monkeypatch.setattr(part.JournalMixin, "_write_journal_vouchers", staticmethod(stops))
    with pytest.raises(OSError):
        _load(store, truth)
    # The first 50 vouchers were written, in a transaction of their own: none is counted, listed or read.
    assert calls == [50, 50] and store.journal_files() == [] and store.journal_vouchers() == []
    assert store.journal_suppliers() == [] and store.journal_stamp() == 0 and _rows(store) == (1, 50)
    monkeypatch.setattr(part.JournalMixin, "_write_journal_vouchers", staticmethod(wrote))
    # Another file loaded soon after leaves it be (it may still be under way); the file itself replaces it.
    other = _load(store, replace(truth, vouchers=truth.vouchers[:10]), "other.csv")
    assert other["added"] == 10 and _rows(store) == (2, 60)
    result = _load(store, truth)
    assert (result["loaded"], result["added"], result["already"]) == (True, 110, 10)
    assert len(store.journal_vouchers()) == 120 and len(store.journal_files()) == 2 and _rows(store) == (2, 130)


def _rows(store):
    """(the files' rows, the vouchers' rows) in the tables, counted or not."""
    with store._conn() as conn:
        return tuple(conn.execute(f"SELECT COUNT(*) FROM journal_{table}").fetchone()[0]
                     for table in ("files", "vouchers"))  # fmt: skip


def test_what_an_old_stopped_load_left_is_removed_at_the_next_load(store, truth, monkeypatch):
    wrote = part.JournalMixin._write_journal_vouchers

    def stops(conn, file_id, vouchers):
        wrote(conn, file_id, vouchers[:5])
        conn.commit()
        raise OSError("the computer stopped")

    monkeypatch.setattr(part.JournalMixin, "_write_journal_vouchers", staticmethod(stops))
    with pytest.raises(OSError):
        _load(store, replace(truth, vouchers=truth.vouchers[:20]), "stopped.csv")
    monkeypatch.setattr(part.JournalMixin, "_write_journal_vouchers", staticmethod(wrote))
    assert _rows(store) == (1, 5) and store.journal_vouchers() == []
    monkeypatch.setattr(part, "STOPPED_AFTER", -part.STOPPED_AFTER)  # (as if it had begun over an hour ago)
    assert _load(store, truth)["added"] == 120
    assert _rows(store) == (1, 120) and len(store.journal_lines_for(str(truth.vouchers[0].supplier))) > 0
    with store._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM journal_lines WHERE voucher_id NOT IN (SELECT id FROM "
                            "journal_vouchers)").fetchone()[0] == 0  # fmt: skip


def test_the_same_file_loaded_twice_at_the_same_moment_is_kept_once(store, truth, monkeypatch):
    monkeypatch.setattr(part, "VOUCHERS_A_WRITE", 50)
    wrote = part.JournalMixin._write_journal_vouchers
    calls = []

    def meanwhile(conn, file_id, vouchers):
        calls.append(file_id)
        if len(calls) == 2:  # between two of the first load's writes, the same file is loaded whole
            assert _load(store, truth, actor="sam")["added"] == 120
        wrote(conn, file_id, vouchers)

    monkeypatch.setattr(part.JournalMixin, "_write_journal_vouchers", staticmethod(meanwhile))
    with pytest.raises(ValueError, match="loaded a second time at the same moment"):
        _load(store, truth, actor="pat")
    (kept,) = store.journal_files()
    assert (kept["loaded_by"], kept["vouchers"], kept["counted"]) == ("sam", 120, 120) and _rows(store) == (1, 120)
    assert len(store.journal_vouchers()) == 120 and len(store.events(actions=["journal_imported"])) == 1


def test_a_caller_may_keep_the_whole_load_in_one_transaction(store, truth):
    with pytest.raises(RuntimeError), store.transaction():
        _load(store, truth)
        raise RuntimeError("the caller changes its mind")
    assert store.journal_files() == [] and store.journal_vouchers() == [] and store.journal_stamp() == 0


def test_the_objects_are_plain_settings(store):
    assert store.save_journal_objects(["2110", " 2115 "], ["2150"], ["2420"], actor="pat") == [
        "journal_payable_trade", "journal_payable_intercompany", "journal_tax_objects"]  # fmt: skip
    assert store.journal_objects() == {"trade": ("2110", "2115"), "intercompany": ("2150",), "retainage": (),
                                       "tax": ("2420",)}  # fmt: skip
    assert store.get_setting("journal_payable_trade") == "2110, 2115"
    assert store.get_setting("journal_payable_intercompany") == "2150"
    assert store.get_setting("journal_tax_objects") == "2420"
    assert store.events(actions=["settings_changed"])[0]["detail"]["keys"] == [
        "journal_payable_trade", "journal_payable_intercompany", "journal_tax_objects"]  # fmt: skip
    before = store.events_stamp()
    assert store.save_journal_objects(["2110", "2115"], ["2150"], ["2420"]) == [] and store.events_stamp() == before
    assert store.save_journal_objects(["2110"], [], ["2420"]) == ["journal_payable_trade",
                                                                    "journal_payable_intercompany"]  # fmt: skip
    assert store.journal_objects() == {"trade": ("2110",), "intercompany": (), "retainage": (), "tax": ("2420",)}
    assert store.journal_stamp() == 0  # (the journals loaded keep the kinds they were read with)


def test_the_same_voucher_is_known_whatever_objects_it_was_read_with(truth):
    journal, data = _read(truth)
    unmarked = jr.read_journal(data, payable_objects=jr.PayableObjects(()), tax_objects=())
    assert [part.voucher_identity(v) for v in journal.vouchers] == [
        part.voucher_identity(v) for v in unmarked.vouchers]  # fmt: skip
    assert len({part.voucher_identity(v) for v in journal.vouchers}) == len(journal.vouchers)


def test_a_year_of_vouchers_is_loaded_in_short_writes_and_read_fast(store):
    truth = jde_company.build(1, "year")
    journal, data = _read(truth)
    digest = hashlib.sha256(data).hexdigest()
    started = time.perf_counter()
    result = store.import_journal(journal, source_name="year.csv", source_hash=digest, actor="pat")
    took = time.perf_counter() - started
    print(f"\na year's journal ({result['vouchers']:,} vouchers, {result['lines']:,} lines) loaded in {took:.2f} s")
    assert (result["vouchers"], result["added"], result["already"]) == (5500, 5500, 0)
    assert result["lines"] == sum(len(v.lines) + len(v.pay_items) + sum(1 for i in v.pay_items if i.tax)
                                  for v in truth.vouchers)  # fmt: skip
    assert result["coding_lines"] == sum(len(v.lines) for v in truth.vouchers)
    assert took < 10  # (about 0.3 s on a developer's machine)
    started = time.perf_counter()
    suppliers = store.journal_suppliers()
    lines = store.journal_lines_for(suppliers[0]["supplier_number"])
    read = time.perf_counter() - started
    assert len(suppliers) == len({v.supplier for v in truth.vouchers}) and lines and read < 2
    started = time.perf_counter()
    assert store.import_journal(journal, source_name="year.csv", source_hash=digest)["loaded"] is False
    assert time.perf_counter() - started < 1
    assert store.forget_journal(result["file_id"]) == 5500 and store.journal_vouchers() == []


def test_a_void_in_a_later_file_takes_the_original_out_of_the_learning_in_either_order(store):
    """B-3107: the G/L lines arrive month by month. January's file holds a voucher; February's holds its lines marked
    V (voided in JD Edwards), which that file leaves out (D-348), but January's copy stayed learned: the document
    number was never kept. A file's voided documents (company, type, number) take a voucher of that key kept from
    another file out of the learning, whichever is loaded first, and the load says so; forgetting the file of the
    void brings the voucher back."""
    from tests.erp.test_journal import FLOOR, MAIN, OBJECTS, REVERSED_HEAD, flat, gl

    january = flat([*gl(7001, f"{MAIN}.7410", 100.0, "COURIER JAN"), ""],
                   [*gl(7002, f"{FLOOR}.7630", 800.0, "LEGAL JAN"), ""], head=REVERSED_HEAD)  # fmt: skip
    later = "2026-04-02"
    february = flat([*gl(7002, f"{FLOOR}.7630", 800.0, "LEGAL JAN"), "V"],
                    [*gl(7002, f"{FLOOR}.7630", -800.0, "VOID", date=later, line=2.0), "V"],
                    [*gl(7003, f"{MAIN}.7410", 90.0, "COURIER FEB", date=later), ""], head=REVERSED_HEAD)  # fmt: skip

    def load(data, name):
        journal = jr.read_journal(data, payable_objects=OBJECTS, tax_objects=())
        return store.import_journal(journal, source_name=name, source_hash=hashlib.sha256(data).hexdigest())

    def learned():
        return sorted(line["remark"] for line in store.journal_lines_for("41001"))

    first, second = load(january, "january.csv"), load(february, "february.csv")
    assert learned() == ["COURIER FEB", "COURIER JAN"]
    assert (second["unlearned"], second["added"], second["already"]) == (1, 1, 0)
    assert "1 voucher kept from an earlier file is voided in this one" in journal_cmd.loaded_line(second)
    store.forget_journal(second["file_id"])
    assert learned() == ["COURIER JAN", "LEGAL JAN"]
    store.forget_journal(first["file_id"])
    # the other way round: the void first, then the file of the original
    load(february, "february.csv")
    later = load(january, "january.csv")
    assert learned() == ["COURIER FEB", "COURIER JAN"]
    assert (later["voided_before"], later["added"], later["already"]) == (1, 1, 0)
    assert "1 voucher voided in a file loaded before" in journal_cmd.loaded_line(later)


def test_a_void_in_a_later_file_finds_the_original_however_its_company_and_number_are_written(store):
    """B-3107 matched a void in a later file with its original on the raw text of company, document type and number:
    a file giving the company as 1 and the number as 0007002 never found the original another file gave as 00001
    and 7002, which stayed learned. The company is compared as ``company_code`` writes it and the number without its
    leading zeros or spaces, in either order of loading."""
    from tests.erp.test_journal import FLOOR, MAIN, OBJECTS, REVERSED_HEAD, flat, gl

    january = flat([*gl(7002, f"{FLOOR}.7630", 800.0, "LEGAL JAN", company="00001"), ""],
                   [*gl(7003, f"{MAIN}.7410", 90.0, "COURIER JAN", company="00002"), ""],
                   head=REVERSED_HEAD)  # fmt: skip
    february = flat([*gl("0007002", f"{FLOOR}.7630", -800.0, "VOID", company="1", date="2026-04-02"), "V"],
                    [*gl(" 7003", f"{MAIN}.7410", -90.0, "VOID", company="1", date="2026-04-02"), "V"],
                    [*gl(7004, f"{MAIN}.7410", 70.0, "COURIER FEB", company="1", date="2026-04-02"), ""],
                    head=REVERSED_HEAD)  # fmt: skip

    def load(data, name):
        journal = jr.read_journal(data, payable_objects=OBJECTS, tax_objects=())
        return store.import_journal(journal, source_name=name, source_hash=hashlib.sha256(data).hexdigest())

    def learned():
        return sorted(line["remark"] for line in store.journal_lines_for("41001"))

    first, second = load(january, "january.csv"), load(february, "february.csv")
    assert learned() == ["COURIER FEB", "COURIER JAN"] and second["unlearned"] == 1  # (7003: company 2's)
    store.forget_journal(second["file_id"])
    store.forget_journal(first["file_id"])
    load(february, "february.csv")
    later = load(january, "january.csv")
    assert learned() == ["COURIER FEB", "COURIER JAN"] and later["voided_before"] == 1


def test_a_void_finds_an_original_an_older_build_kept_with_its_leading_zeros_in_either_order(store):
    """B-3119 keeps a document number without its leading zeros, but an older AP Coder kept it as its file wrote it
    (0007002): a void in a later file written the same way, which that build found, no longer found the original, nor
    did an original loaded after a void an older build kept so. Opening the data strips them from what was kept
    (B-3121)."""
    import sqlite3
    from contextlib import closing

    from tests.erp.test_journal import FLOOR, MAIN, OBJECTS, REVERSED_HEAD, flat, gl

    january = flat([*gl("0007002", f"{FLOOR}.7630", 800.0, "LEGAL JAN", company="00001"), ""],
                   [*gl(7003, f"{MAIN}.7410", 90.0, "COURIER JAN", company="00001"), ""],
                   head=REVERSED_HEAD)  # fmt: skip
    february = flat([*gl("0007002", f"{FLOOR}.7630", -800.0, "VOID", company="00001", date="2026-04-02"), "V"],
                    [*gl(7004, f"{MAIN}.7410", 70.0, "COURIER FEB", company="00001", date="2026-04-02"), ""],
                    head=REVERSED_HEAD)  # fmt: skip

    def load(on, data, name):
        journal = jr.read_journal(data, payable_objects=OBJECTS, tax_objects=())
        return on.import_journal(journal, source_name=name, source_hash=hashlib.sha256(data).hexdigest())

    def as_an_older_build_kept_it():
        with closing(sqlite3.connect(store.path)) as conn, conn:
            for table in ("journal_vouchers", "journal_voids"):
                conn.execute(f"UPDATE {table} SET document = '000' || document WHERE document = '7002'")  # noqa: S608

    def learned(on):
        return sorted(line["remark"] for line in on.journal_lines_for("41001"))

    first = load(store, january, "january.csv")
    as_an_older_build_kept_it()
    second = load(Store(store.path), february, "february.csv")
    assert learned(store) == ["COURIER FEB", "COURIER JAN"] and second["unlearned"] == 1
    store.forget_journal(second["file_id"])
    store.forget_journal(first["file_id"])
    load(store, february, "february.csv")
    as_an_older_build_kept_it()
    later = load(Store(store.path), january, "january.csv")
    assert learned(store) == ["COURIER FEB", "COURIER JAN"] and later["voided_before"] == 1
    assert Store(store.path).journal_lines_for("41001")  # (then opening it again finds nothing to strip)


def test_the_journals_remarks_are_counted_without_holding_every_line(store):
    """A large group's journal (2,000,000 G/L lines a year) is counted by supplier, account and remark without every
    line held at once (B-3281): here 24,000 coding lines of 400 suppliers, each to two accounts with three remarks,
    come to 2,400 rows, read a few MB at most (a void cancelling the line it reverses:
    ``test_a_voided_voucher_and_its_void_count_for_nothing_in_one_file_or_across_two``)."""
    import tracemalloc

    from tests.books import MAIN, load_journal

    accounts = (f"{MAIN}.7340.3307", f"{MAIN}.7420.4207")
    vouchers = [(70_000 + k, f"SUPPLIER {k:03d} LTD", dt.date(2025, 1 + n % 12, 1 + n % 28),
                 [(accounts[j % 2], 40 + n, ("site", "freight", "tools")[(n + j) % 3]) for j in range(3)])
                for k in range(400) for n in range(20)]  # fmt: skip
    load_journal(store, vouchers)
    count = lines = site = 0
    tracemalloc.start()
    try:
        for row in store.journal_remarks():  # (as the supplier prior reads it, a row at a time)
            count, lines = count + 1, lines + row["lines"]
            if (row["supplier_key"], row["remark"], row["object"]) == ("70000", "site", "7340"):
                site = row["lines"]
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert (count, lines, site) == (2_400, 24_000, 14)
    assert peak < 6 * 2**20, f"{peak / 2**20:.1f} MB"


def test_a_file_finished_counts_only_the_vouchers_it_may_change_not_every_voucher_kept(store):
    """A file finished counted every voucher of the past coding twice (before and after its vouchers were counted), a
    whole table read for each of a large pull's 200 chunks, so the load grew faster than its rows; it counts the
    vouchers of its own identities and of the documents it voids alone, and says what it added as before (B-3322)."""
    from tests.books import MAIN, load_journal, monthly

    first = load_journal(store, monthly(7700, "BRAMBLE SUPPLY", f"{MAIN}.7340.3307", "{month} janitorial", 6))
    seen: list[str] = []
    with store.session(), store._conn() as conn:
        conn.set_trace_callback(seen.append)
        again = load_journal(store, monthly(7700, "BRAMBLE SUPPLY", f"{MAIN}.7340.3307", "{month} janitorial", 8),
                             name="later.csv")  # fmt: skip
        conn.set_trace_callback(None)
    whole = [sql for sql in seen if "COUNT(*) FROM journal_vouchers WHERE counted = 1" in sql and "file_id" not in sql]
    assert not whole, whole
    assert (first["vouchers"], again["vouchers"], store.journal_voucher_count()) == (6, 8, 8)
    assert (first["added"], again["added"], again["already"]) == (6, 2, 6)


def test_a_refresh_stopped_before_its_merged_copies_are_written_loses_no_kept_line(tmp_path, monkeypatch):
    """A document of three G/L lines kept, then a refresh of only its second line changed, merged by line number
    into what is kept. The kept copy was taken out in the load's first transaction and its merged copy written in a
    later one: a refresh stopped between them (a database error, a closed console) lost the lines only the kept copy
    had, for good, and loading the same refresh again kept the one line as the whole document. The kept copy is now
    taken out in the transaction that finishes the load (B-3340)."""
    store = Store(tmp_path / "ap.db")
    head = "Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number\n"

    def gl(*lines) -> bytes:
        return (head + "".join(f"4417,ZP,00001,2026-05-19,{n},{account},{amount},{remark},10023\n"
                               for n, account, amount, remark in lines)).encode()  # fmt: skip

    def load(data: bytes, name: str) -> str:
        return journal_cmd.load(store, data, name, once=True)[0]

    first = [(1, "1110.6300", "212.40", "fence posts"), (2, "1110.6420", "38.15", "wire"),
             (3, "1000.4110", "-250.55", "")]  # fmt: skip
    assert load(gl(*first), "first.csv") == journal_cmd.DONE
    refresh = gl((2, "1110.6510", "38.15", "barbed wire"))

    def stopped(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(Store, "_write_journal_vouchers", staticmethod(stopped))
        with pytest.raises(sqlite3.OperationalError):
            load(refresh, "refresh.csv")
    wanted = [("1110.6300", 212.40, "fence posts"), ("1110.6420", 38.15, "wire"), ("1000.4110", -250.55, "")]
    (kept,) = store.journal_vouchers()
    assert [(li["account"], li["amount"], li["remark"]) for li in kept["lines"]] == wanted
    assert load(refresh, "refresh.csv") == journal_cmd.DONE
    (kept,) = store.journal_vouchers()
    wanted[1] = ("1110.6510", 38.15, "barbed wire")
    assert [(li["account"], li["amount"], li["remark"]) for li in kept["lines"]] == wanted


# --- G/L documents that say the same: two equal invoices of one supplier keyed one after the other ----------------

_SAME_HEAD = ("Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number,"
              "Reverse or Void\n")  # fmt: skip


def _same(*numbers, company="00001", doc_type="ZP", remark="gravel", void="") -> bytes:
    """The G/L lines of documents that say the same (made up): each a cost of 146.30 to 1110.6300 and its payable,
    supplier 10023, G/L date 2026-06-11; ``void`` "V": voided in JD Edwards."""
    return (_SAME_HEAD + "".join(f"{n},{doc_type},{company},2026-06-11,1,1110.6300,146.30,{remark},10023,{void}\n"
                                 f"{n},{doc_type},{company},2026-06-11,2,1000.4110,-146.30,,10023,{void}\n"
                                 for n in numbers)).encode()  # fmt: skip


def _pulled(store, data: bytes, name: str, once: bool = True) -> dict:
    """``data`` loaded as a pull's chunk is (``once``) or as the Learning page loads a file: the store's result."""
    result: dict = {}
    assert journal_cmd.load(store, data, name, once=once, result=result)[0] == journal_cmd.DONE
    return result


def _printed(store, data: bytes, name: str) -> dict:
    """The same vouchers as the printed Transaction Journal has them, without their document numbers."""
    journal = jr.read_journal(data, payable_objects=jr.PayableObjects(trade=("4110",)), tax_objects=())
    journal = replace(journal, vouchers=tuple(replace(v, document="") for v in journal.vouchers))
    return store.import_journal(journal, source_name=name, source_hash=hashlib.sha256(name.encode()).hexdigest())


def _counted(store) -> list[tuple[str, str]]:
    """The vouchers counted, each (its file's name, its document number: '' for a printed copy), in order."""
    with store._conn() as conn:
        return sorted(
            tuple(r)
            for r in conn.execute(
                "SELECT f.name, v.document FROM journal_vouchers v JOIN "
                "journal_files f ON f.id = v.file_id WHERE v.counted = 1"
            )
        )


def test_g_l_documents_that_say_the_same_are_each_counted_once_in_one_file_two_or_three(tmp_path):
    """Two G/L documents of one supplier with the same type, company, G/L date and lines (two equal invoices keyed
    one after the other) are two vouchers: F0911's key is the document (J-29). Loaded in one file both were counted;
    in two files (a pull's chunks, its numbered parts, two pulls) one was, the other waited uncounted, so what the
    past coding learned and how many vouchers the load said it added depended on where a chunk ended. Each document
    is counted once wherever the files cut, whichever is loaded first (B-3507, D-404)."""
    cuts = {"one file": [[5101, 5102]], "two files": [[5101], [5102]], "three": [[5101], [5102], [5103]],
            "two then one": [[5101, 5102], [5103]], "one then two": [[5101], [5102, 5103]]}  # fmt: skip
    for how, files in cuts.items():
        store = Store(tmp_path / f"{how}.db")
        results = [_pulled(store, _same(*numbers), f"chunk {n}.csv") for n, numbers in enumerate(files, 1)]
        every = sorted(str(number) for numbers in files for number in numbers)
        assert sorted(document for _name, document in _counted(store)) == every, how
        assert store.journal_voucher_count() == len(every) == sum(f["counted"] for f in store.journal_files()), how
        assert len(store.journal_vouchers(supplier_number="10023")) == len(every), how
        assert [(r["added"], r["already"]) for r in results] == [(len(n), 0) for n in files], how
        assert not any("already there" in journal_cmd.loaded_line(r) for r in results), how
        identity = part.voucher_identity(jr.read_journal(_same(5101), payable_objects=jr.PayableObjects(trade=()),
                                                         tax_objects=()).vouchers[0])  # fmt: skip
        assert store.journal_holding([identity]) == {identity: results[0]["file_id"]}, how  # (the earliest file)


def test_g_l_documents_that_say_the_same_beside_the_printed_journal_count_each_voucher_once(tmp_path):
    """The printed Transaction Journal has no document number: its copy of a voucher is known by what it says only.
    With the G/L lines of the same months, each voucher is still counted once: the copies of the file that holds the
    most of them, and of G/L documents only one copy of each document."""
    store = Store(tmp_path / "printed first.db")
    _printed(store, _same(5101, 5102), "printed.csv")
    results = [_pulled(store, _same(5101), "chunk 1.csv"), _pulled(store, _same(5102), "chunk 2.csv")]
    assert _counted(store) == [("printed.csv", ""), ("printed.csv", "")]
    assert [(r["added"], r["already"]) for r in results] == [(0, 1), (0, 1)]
    store = Store(tmp_path / "g/l first.db")
    _pulled(store, _same(5101), "chunk 1.csv")
    _pulled(store, _same(5102), "chunk 2.csv")
    later = _printed(store, _same(5101, 5102), "printed.csv")
    assert _counted(store) == [("printed.csv", ""), ("printed.csv", "")]
    assert (later["added"], later["already"]) == (0, 2)
    store = Store(tmp_path / "one chunk.db")
    _printed(store, _same(5101), "printed.csv")
    _pulled(store, _same(5101, 5102), "chunk 1.csv")
    assert _counted(store) == [("chunk 1.csv", "5101"), ("chunk 1.csv", "5102")]


def test_a_printed_journal_of_one_voucher_loaded_before_two_g_l_documents_that_say_the_same_counts_it_once(tmp_path):
    """A printed journal holding ONE such voucher, then the G/L lines of two documents that say the same in two
    files: one voucher is counted, the printed copy. Nothing tells which of the two documents the printed copy is,
    or whether the printed journal's period held the other at all; counting a document beside it could count one
    voucher twice, so the copies of the file holding the most of them (here all hold one: the earliest) are counted,
    as before. Loaded in one G/L file, the two documents are counted and the printed copy is not."""
    store = Store(tmp_path / "ap.db")
    _printed(store, _same(5101), "printed.csv")
    _pulled(store, _same(5101), "chunk 1.csv")
    _pulled(store, _same(5102), "chunk 2.csv")
    assert _counted(store) == [("printed.csv", "")]


_PRINTED_HEAD = (
    "R09321,,,,,,,,MADE-UP CO.,,,,,,,,,,10/02/2026,08:15:00\r\n"
    "Number,  Co, G/L Date,                       Account Number,,,,               Description,,      Debit "
    "Amount,,     Credit Amount,,             Remark,, Number,                   Name\r\n"
)


def _printed_whole(month: int = 9) -> bytes:
    """Two vouchers of supplier 20001 (made up) as the printed Transaction Journal has them: AP's coding, and the GST
    (1000.4220) and payable (1000.4110) lines JD Edwards' post adds."""
    return (_PRINTED_HEAD
            + f"ZP,00001,{month}/16/2026,  1110.6300,,,,Supplies,,318.62,,,,Sept gravel,,20001,RIDGEWAY\r\n"
            ",,,  1000.4220,,,,GST,,15.93,,,,Sept gravel,,20001,RIDGEWAY\r\n"
            ",,,  1000.4110,,,,Trade Payables,,,,334.55,,Sept gravel,,20001,RIDGEWAY\r\n"
            f"ZP,00001,{month}/23/2026,  1110.6420,,,,Freight,,47.10,,,,Sept freight,,20001,RIDGEWAY\r\n"
            ",,,  1110.6300,,,,Supplies,,85.00,,,,Sept gravel,,20001,RIDGEWAY\r\n"
            ",,,  1000.4220,,,,GST,,6.61,,,,Sept freight,,20001,RIDGEWAY\r\n"
            ",,,  1000.4110,,,,Trade Payables,,,,138.71,,Sept freight,,20001,RIDGEWAY\r\n").encode()  # fmt: skip


def _gl_posted(month: int = 9, numbers: tuple[int, int] = (8601, 8602), whole: bool = False, tax_keyed: bool = False,
               void: str = "") -> bytes:  # fmt: skip
    """The same two vouchers as a pull of the G/L lines has them: AP's coding alone, JD Edwards' automatic entries
    (the GST and payable lines) left out (J-90); ``whole``: with them, as the printed copy has them; ``tax_keyed``: the
    first with its GST line keyed by hand among its own; ``void`` "V": voided in JD Edwards."""
    first, second = numbers
    rows = [(first, 16, "1110.6300", "318.62", "Sept gravel"), (second, 23, "1110.6420", "47.10", "Sept freight"),
            (second, 23, "1110.6300", "85.00", "Sept gravel")]  # fmt: skip
    if whole or tax_keyed:
        rows.insert(1, (first, 16, "1000.4220", "15.93", "Sept gravel"))
    if whole:
        rows[2:2] = [(first, 16, "1000.4110", "-334.55", "Sept gravel")]
        rows += [(second, 23, "1000.4220", "6.61", "Sept freight"), (second, 23, "1000.4110", "-138.71",
                                                                     "Sept freight")]  # fmt: skip
    body = "".join(f"{n},ZP,00001,2026-{month:02d}-{day},{line},{account},{amount},{remark},20001,{void}\n"
                   for line, (n, day, account, amount, remark) in enumerate(rows, 1))  # fmt: skip
    return (_SAME_HEAD + body).encode()


def _keep(store, data: bytes, name: str, tax: tuple[str, ...] = ("4220",)) -> dict:
    """``data`` read with trade payable object 4110 and these tax objects, and kept: the store's result."""
    journal = jr.read_journal(data, payable_objects=jr.PayableObjects(trade=("4110",)), tax_objects=tax)
    return store.import_journal(journal, source_name=name, source_hash=hashlib.sha256(data).hexdigest())


def test_a_printed_journal_and_the_g_l_lines_of_the_same_vouchers_are_told_as_counted_twice_until_one_is_forgotten(
    tmp_path,
):
    """The printed Transaction Journal holds the payable and tax lines JD Edwards' post adds; a pull of the G/L lines
    leaves them out (J-90). So a voucher's two copies do not say the same and both are counted: the same months
    loaded both ways counted each voucher twice, with nothing to tell. The store now names the printed files whose
    vouchers a G/L document is a copy of, by AP's coding (a G/L document's lines all among the printed copy's, the
    others JD Edwards' own, whether or not a tax object was known), in either order, until the printed file is
    forgotten (B-3520)."""
    for order in ("printed first", "g/l first", "tax keyed by hand", "no tax object known"):
        store = Store(tmp_path / f"{order}.db")
        unknown = () if order == "no tax object known" else ("4220",)
        printed = {"name": "R09321_sept.csv", "data": _printed_whole(), "tax": unknown}
        gl = {"name": "F0911_sept.csv", "data": _gl_posted(tax_keyed=order == "tax keyed by hand"),
              "tax": () if order == "tax keyed by hand" else unknown}  # fmt: skip
        first, second = (printed, gl) if order == "printed first" else (gl, printed)
        kept = {f["name"]: _keep(store, f["data"], f["name"], f["tax"]) for f in (first, second)}
        assert store.journal_voucher_count() == 4, order  # (both copies counted: unchanged)
        assert store.journal_printed_twice() == [
            {"id": kept["R09321_sept.csv"]["file_id"], "name": "R09321_sept.csv", "twice": 2}
        ], order
        store.forget_journal(kept["R09321_sept.csv"]["file_id"])
        assert store.journal_printed_twice() == [] and store.journal_voucher_count() == 2, order


def test_a_printed_journal_beside_g_l_lines_is_not_told_as_counted_twice_where_each_voucher_counts_once(tmp_path):
    """Not told: the printed journal alone, the G/L lines alone, two G/L documents that say the same (two vouchers,
    D-404), a printed journal and G/L lines of other months, a printed copy and a G/L copy that say the same (counted
    once already), and G/L copies voided in JD Edwards (not counted); nor a G/L document whose lines differ from a
    printed voucher's coding."""
    cases = {
        "printed alone": [("p.csv", _printed_whole())],
        "g/l alone": [("g.csv", _gl_posted())],
        "two g/l documents that say the same": [("g.csv", _gl_posted()), ("h.csv", _gl_posted(numbers=(8611, 8612)))],
        "other months": [("p.csv", _printed_whole(month=9)), ("g.csv", _gl_posted(month=10))],
        "saying the same": [("p.csv", _printed_whole()), ("g.csv", _gl_posted(whole=True))],
        "g/l voided": [("p.csv", _printed_whole()), ("g.csv", _gl_posted()), ("v.csv", _gl_posted(void="V"))],
    }
    for case, files in cases.items():
        store = Store(tmp_path / f"{case}.db")
        for name, data in files:
            _keep(store, data, name)
        assert store.journal_printed_twice() == [], case
    assert store.journal_voucher_count() == 2  # (the printed copies, the G/L ones voided)
    store = Store(tmp_path / "some lines.db")  # (a G/L document holding only some of a printed voucher's coding)
    printed = _keep(store, _printed_whole(), "p.csv")
    _keep(store, _gl_posted().replace(b"8602,ZP,00001,2026-09-23,3,1110.6300,85.00", b"8602,ZP,00001,2026-09-23,3,"
                                      b"1110.6300,58.00"), "g.csv")  # fmt: skip
    assert store.journal_printed_twice() == [{"id": printed["file_id"], "name": "p.csv", "twice": 1}]


def _printed_day(*vouchers: list[tuple[str, str, str]]) -> bytes:
    """Vouchers of supplier 20001 on 2026-10-14 (made up) as the printed Transaction Journal has them: each its coding
    lines (account, amount, remark), then the GST at 5% (1000.4220) and payable (1000.4110) JD Edwards' post adds."""
    rows = []
    for lines in vouchers:
        cost = sum(Decimal(amount) for _account, amount, _remark in lines)
        gst, remark = (cost * Decimal("0.05")).quantize(Decimal("0.01")), lines[0][2]
        for n, (account, amount, said) in enumerate(lines):
            head = "ZP,00001,10/14/2026" if n == 0 else ",,"
            rows.append(f"{head},  {account},,,,Cost,,{amount},,,,{said},,20001,RIDGEWAY\r\n")
        rows += [f",,,  1000.4220,,,,GST,,{gst},,,,{remark},,20001,RIDGEWAY\r\n",
                 f",,,  1000.4110,,,,Trade Payables,,,,{cost + gst},,{remark},,20001,RIDGEWAY\r\n"]  # fmt: skip
    return (_PRINTED_HEAD + "".join(rows)).encode()


def _gl_day(*documents: list[tuple[str, str, str]]) -> bytes:
    """The same supplier's G/L documents of that day, numbered from 8701, AP's coding alone (J-90)."""
    body = "".join(f"{8701 + d},ZP,00001,2026-10-14,{n},{account},{amount},{remark},20001,\n"
                   for d, lines in enumerate(documents)
                   for n, (account, amount, remark) in enumerate(lines, 1))  # fmt: skip
    return (_SAME_HEAD + body).encode()


def test_each_g_l_document_is_told_as_the_copy_of_one_printed_voucher_holding_all_its_coding(tmp_path):
    """A supplier's vouchers of one day, printed and in the G/L lines: each G/L document is the copy of one printed
    voucher, and only of one whose coding it holds all of. Two equal invoices printed beside one G/L document are one
    voucher counted twice, not two; a document holding some of a voucher's coding is the copy of the voucher whose
    coding it is, not of the larger one it is among (B-3520)."""
    gravel, freight = ("1110.6300", "142.80", "Oct gravel"), ("1110.6420", "36.25", "Oct freight")
    cases = {
        "two equal invoices printed, one of them in the G/L lines": ([[gravel], [gravel]], [[gravel]], 1),
        "one voucher's coding among another's": ([[gravel, freight], [gravel]], [[gravel], [gravel, freight]], 2),
    }
    for case, (printed, documents, twice) in cases.items():
        store = Store(tmp_path / f"{len(printed)}{len(documents[-1])}.db")
        kept = _keep(store, _printed_day(*printed), "R09321_oct.csv")
        _keep(store, _gl_day(*documents), "F0911_oct.csv")
        assert store.journal_voucher_count() == len(printed) + len(documents), case  # (counted as before)
        told = [{"id": kept["file_id"], "name": "R09321_oct.csv", "twice": twice}]
        assert store.journal_printed_twice() == told, case


def test_the_same_g_l_document_in_two_files_is_still_counted_once(tmp_path):
    """The same document (its number, type and company) with the same lines in two files, as the Learning page keeps
    a file's own copy, is one voucher: counted once, beside a document of another number that says the same."""
    for first, second, wanted in (([5101], [5101], ["5101"]), ([5101, 5102], [5101], ["5101", "5102"]),
                                  ([5101], [5101, 5102], ["5101", "5102"]),
                                  ([5101, 5102], [5101, 5103], ["5101", "5102", "5103"])):  # fmt: skip
        store = Store(tmp_path / f"{first}{second}.db")
        _pulled(store, _same(*first), "a.csv", once=False)
        _pulled(store, _same(*second) + b"\n", "b.csv", once=False)  # (other bytes: another file)
        assert sorted(document for _name, document in _counted(store)) == wanted, (first, second)


def test_a_g_l_document_voided_takes_out_only_itself_not_another_document_that_says_the_same(tmp_path):
    """A document voided in JD Edwards (its lines marked V in another file) is not counted, whichever file came first;
    a document of another number that says the same stays counted (each judged alone), and forgetting the file of
    the void counts the voided one again."""
    store = Store(tmp_path / "void later.db")
    _pulled(store, _same(5101), "chunk 1.csv")
    _pulled(store, _same(5102), "chunk 2.csv")
    void = _pulled(store, _same(5101, void="V"), "voids.csv")
    assert _counted(store) == [("chunk 2.csv", "5102")] and void["unlearned"] == 1
    store.forget_journal(void["file_id"])
    assert _counted(store) == [("chunk 1.csv", "5101"), ("chunk 2.csv", "5102")]
    store = Store(tmp_path / "void first.db")
    _pulled(store, _same(5101, void="V"), "voids.csv")
    first, second = _pulled(store, _same(5101), "chunk 1.csv"), _pulled(store, _same(5102), "chunk 2.csv")
    assert _counted(store) == [("chunk 2.csv", "5102")]
    assert (first["voided_before"], first["added"], second["added"], second["already"]) == (1, 0, 1, 0)


def test_a_refresh_of_one_g_l_document_leaves_another_that_said_the_same_counted(tmp_path):
    """A refresh changes a line of one of two documents that said the same: the refreshed one is counted as it is
    now and the other stays counted. A printed copy that said what the document said before the refresh stays
    uncounted, as before: it may be that document's own copy, and counting it would count the voucher twice."""
    store = Store(tmp_path / "ap.db")
    _pulled(store, _same(5101), "chunk 1.csv")
    _pulled(store, _same(5102), "chunk 2.csv")
    _pulled(store, _SAME_HEAD.encode() + b"5101,ZP,00001,2026-06-11,1,1110.6300,146.30,crushed gravel,10023,\n",
            "refresh.csv")  # fmt: skip
    assert _counted(store) == [("chunk 2.csv", "5102"), ("refresh.csv", "5101")]
    store = Store(tmp_path / "printed.db")
    _pulled(store, _same(5101), "chunk 1.csv")
    _printed(store, _same(5101), "printed.csv")
    assert _counted(store) == [("chunk 1.csv", "5101")]
    _pulled(store, _same(5101, remark="crushed gravel"), "refresh.csv")
    assert _counted(store) == [("refresh.csv", "5101")]


def test_g_l_documents_that_say_the_same_are_counted_from_the_files_left_when_one_is_forgotten(tmp_path):
    store = Store(tmp_path / "ap.db")
    first = _pulled(store, _same(5101, 5102), "a.csv", once=False)
    _pulled(store, _same(5101, 5103), "b.csv", once=False)
    assert sorted(document for _name, document in _counted(store)) == ["5101", "5102", "5103"]
    store.forget_journal(first["file_id"])
    assert _counted(store) == [("b.csv", "5101"), ("b.csv", "5103")]
    store.forget_journals()
    assert _counted(store) == [] and store.journal_voucher_count() == 0


def test_a_half_written_file_counts_none_of_its_documents_and_takes_none_from_the_others(tmp_path, monkeypatch):
    store = Store(tmp_path / "ap.db")
    _pulled(store, _same(5101), "chunk 1.csv")

    def stops(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(Store, "_finish_file", stops)
        with pytest.raises(sqlite3.OperationalError):
            _pulled(store, _same(5102, 5104), "chunk 2.csv")
    _pulled(store, _same(5103), "chunk 3.csv")
    assert _counted(store) == [("chunk 1.csv", "5101"), ("chunk 3.csv", "5103")]


def test_a_g_l_document_is_one_however_its_company_is_written_and_another_of_another_type_or_company(tmp_path):
    store = Store(tmp_path / "ap.db")
    _pulled(store, _same(5101, company="00210"), "a.csv")
    _pulled(store, _same(5101, company="210"), "b.csv")
    assert store.journal_voucher_count() == 1
    _pulled(store, _same(5101, company="00211"), "c.csv")
    _pulled(store, _same(5101, doc_type="PV", company="00210"), "d.csv")
    assert store.journal_voucher_count() == 3


def test_no_g_l_document_waits_uncounted_beside_another_that_says_the_same_however_the_files_cut(tmp_path):
    """Documents that say the same dealt into files at random, some in two files (overlapping pulls), some voided, a
    printed journal among them or not: no G/L document that is not voided is left uncounted while a copy of another
    document that says the same is counted (what ``jde import`` said of such documents, B-3499, never holds now), none
    is counted twice, and without a printed copy counted every document not voided is counted (B-3507)."""
    import random

    waiting = """SELECT v.document FROM journal_vouchers v WHERE v.counted = 0 AND v.document != '' AND NOT EXISTS
        (SELECT 1 FROM journal_voids x WHERE x.document = v.document) AND NOT EXISTS (SELECT 1 FROM journal_vouchers o
        WHERE o.document = v.document AND o.counted = 1) AND EXISTS (SELECT 1 FROM journal_vouchers w WHERE
        w.identity = v.identity AND w.counted = 1 AND w.document != '')"""
    numbers = list(range(5201, 5209))
    for seed in range(16):
        draw = random.Random(seed)
        store = Store(tmp_path / f"{seed}.db")
        voided = set(draw.sample(numbers, 2))
        dealt = numbers + draw.sample(numbers, 2)
        draw.shuffle(dealt)
        cuts = sorted(draw.sample(range(1, len(dealt)), 3))
        files = [sorted(set(dealt[a:b])) for a, b in zip([0, *cuts], [*cuts, len(dealt)], strict=True)]
        printed = seed % 3 == 0
        for n, chunk in enumerate(files):
            if printed and n == 1:
                _printed(store, _same(*numbers[: draw.randint(1, 4)]), "printed.csv")
            _pulled(store, _same(*chunk), f"chunk {n}.csv", once=draw.random() < 0.5)
        _pulled(store, _same(*sorted(voided), void="V"), "voids.csv")
        documents = [document for _name, document in _counted(store) if document]
        assert len(documents) == len(set(documents)), (seed, documents)
        with store._conn() as conn:
            assert conn.execute(waiting).fetchall() == [], seed
        if not any(name == "printed.csv" for name, _document in _counted(store)):
            assert sorted(map(int, documents)) == sorted(set(numbers) - voided), (seed, documents)


def test_what_a_file_would_find_there_already_is_what_its_load_keeps_and_does_not_count_again(tmp_path):
    """A preview of a file (``journal_already``: the Learning page's and the card's "there already") counted a
    document as there when another document that says the same was counted; it counts a document read as there by
    its own document, or by a printed copy, and equals what the load then says it kept without counting again
    (B-3507)."""

    def read(data, printed=False):
        journal = jr.read_journal(data, payable_objects=jr.PayableObjects(trade=("4110",)), tax_objects=())
        if not printed:
            return journal
        return replace(journal, vouchers=tuple(replace(v, document="") for v in journal.vouchers))

    cases = [([[5101]], [5102], False, 0), ([[5101]], [5101, 5102], False, 1), ([[5101], [5102]], [5103], False, 0),
             ([[5101], [5102]], [5101, 5102, 5103], False, 2), ([[5101], [5102]], [5101, 5102], True, 2),
             ([["printed"]], [5101, 5102], False, 1), ([["printed"]], [5101], False, 1)]  # fmt: skip
    for n, (kept, then, printed, there) in enumerate(cases):
        store = Store(tmp_path / f"{n}.db")
        for k, numbers in enumerate(kept):
            if numbers == ["printed"]:
                _printed(store, _same(5101), "kept printed.csv")
            else:
                _pulled(store, _same(*numbers), f"kept {k}.csv", once=False)
        data = _same(*then)
        assert store.journal_already(read(data, printed)) == there, (kept, then, printed)
        loaded = _printed(store, data, "read.csv") if printed else _pulled(store, data, "read.csv", once=False)
        assert loaded["already"] == there, (kept, then, printed)


def test_a_database_loaded_before_counts_its_g_l_documents_that_say_the_same_once_each_when_opened(tmp_path):
    """A database loaded before G/L documents that say the same were each counted holds the second of each such pair
    kept in another file uncounted. Opening it counts every voucher again once, moving the journal's stamp (what a
    caller worked out from the past coding is worked out again); it runs once, and opening it again writes nothing
    (B-3507). A printed copy a refresh left beside the document it said the same as before stays uncounted, as it
    was: it may be that document's own copy."""
    from contextlib import closing

    store = Store(tmp_path / "ap.db")
    _pulled(store, _same(5101), "chunk 1.csv")
    _pulled(store, _same(5102), "chunk 2.csv")
    _pulled(store, _same(5103, remark="sand"), "chunk 3.csv")
    _printed(store, _same(5104, remark="silt"), "printed.csv")
    _pulled(store, _same(5104, remark="silt"), "chunk 4.csv")
    _pulled(store, _same(5104, remark="fine silt"), "refresh.csv")
    assert ("printed.csv", "") in _counted(store)
    _pulled(store, _same(5105, remark="clay"), "chunk 5.csv")
    _printed(store, _same(5105, remark="clay"), "printed 2.csv")
    _pulled(store, _same(5105, remark="red clay"), "refresh 2.csv")
    assert ("printed 2.csv", "") not in _counted(store)
    with closing(sqlite3.connect(store.path)) as conn, conn:  # (as the rule before left it)
        conn.execute("UPDATE journal_vouchers SET counted = 0 WHERE document = '5102'")
        conn.execute("DELETE FROM settings WHERE key = ?", (part.COUNTING_KEY,))
    stamp = store.journal_stamp()
    opened = Store(store.path)
    assert _counted(opened) == [("chunk 1.csv", "5101"), ("chunk 2.csv", "5102"), ("chunk 3.csv", "5103"),
                                ("printed.csv", ""), ("refresh 2.csv", "5105"), ("refresh.csv", "5104")]  # fmt: skip
    assert opened.journal_stamp() == stamp + 1
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("UPDATE journal_vouchers SET counted = 0 WHERE document = '5102'")
    again = Store(store.path)
    assert ("chunk 2.csv", "5102") not in _counted(again) and again.journal_stamp() == stamp + 1


def test_opening_a_database_loaded_before_keeps_counted_a_g_l_document_beside_a_printed_copy_a_refresh_left(tmp_path):
    """A printed journal of one voucher, then two G/L documents that say the same in one chunk (counted from it, the
    printed copy not), then a refresh changing one of them: the other document stays counted, as the load left it.
    Opening that database the first time after the change recounted the G/L copies by the rule while leaving the
    printed copy as it was, so the other document was counted by nothing: a voucher learned from before was lost.
    An identity whose copies the rule counts are the printed journal's is left as it was (B-3511)."""
    from contextlib import closing

    store = Store(tmp_path / "ap.db")
    _printed(store, _same(5101), "printed.csv")
    _pulled(store, _same(5101, 5102), "chunk 1.csv")
    _pulled(store, _same(5101, remark="crushed gravel"), "refresh.csv")
    loaded = _counted(store)
    assert loaded == [("chunk 1.csv", "5102"), ("refresh.csv", "5101")]
    with closing(sqlite3.connect(store.path)) as conn, conn:  # (as a database the rule before counted)
        conn.execute("DELETE FROM settings WHERE key = ?", (part.COUNTING_KEY,))
    stamp = store.journal_stamp()
    opened = Store(store.path)
    assert _counted(opened) == loaded and opened.journal_voucher_count() == 2
    assert opened.journal_stamp() == stamp
