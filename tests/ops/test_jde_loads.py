"""``ops/jde_loads.py``: JD Edwards' voucher list merged into the vouchers kept a part at a time (``merge_vouchers``),
as the JD Edwards files page's card 5 and Load all merge it."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time

import pytest

from ap_coder.core import import_lock
from ap_coder.core.store import Store, register
from ap_coder.erp import registers
from ap_coder.ops import jde_loads

TITLES = ("Document Number", "Doc Type", "Doc Co", "Pay Item", "Pay Ext", "Supplier Number", "Supplier Number Desc",
          "Invoice Number", "Invoice Date", "G/L Date", "Gross Amount", "Curr Code", "Batch Number",
          "Void Flag")  # fmt: skip
COLUMNS = registers.voucher_columns(list(TITLES))


def _item(document: int, pay_item: int, gross: str, void: str = "") -> dict[str, str]:
    """A pay item of made-up voucher ``document`` (company 00001, type ZP, supplier 10023)."""
    values = (str(document), "ZP", "00001", f"{pay_item:03d}", "0", "10023", "MADE UP SUPPLY LTD", f"MU-{document}",
              "02/11/2026", "02/12/2026", gross, "CAD", "81022", void)  # fmt: skip
    return dict(zip(TITLES, values, strict=True))


def _list(first: int, count: int) -> list[dict[str, str]]:
    """``count`` made-up vouchers from ``first``, every third of two pay items and every seventh voided."""
    items = []
    for n in range(count):
        document = first + n
        items.append(_item(document, 1, f"{100 + n * 3}.25", "V" if n % 7 == 6 else ""))
        if n % 3 == 0:
            items.append(_item(document, 2, f"{40 + n}.10"))
    return items


def _kept(store: Store) -> list[tuple]:
    with sqlite3.connect(store.path) as conn:
        found = conn.execute("SELECT erp_key, total, items FROM erp_vouchers")
        return sorted((key, round(total, 2), json.loads(items or "[]")) for key, total, items in found)


def _refresh() -> list[dict[str, str]]:
    """The rows changed since: pay item 2 of three vouchers kept changed, one voucher voided, two new."""
    return [_item(810000, 2, "55.55"), _item(810009, 2, "61.40"), _item(810030, 2, "77.00"),
            _item(810004, 1, "112.25", "V"), *_list(810100, 2)]  # fmt: skip


def test_a_list_merged_a_part_at_a_time_gives_what_it_gives_in_one_go(tmp_path, monkeypatch):
    """A list of 40 made-up vouchers, then a refresh of the rows changed since (pay items of vouchers kept, a void,
    new ones), merged three vouchers at a time and all at once: the same vouchers kept, each the sum of all its pay
    items, the same words and the same vouchers said changed (B-3430)."""
    monkeypatch.setattr(jde_loads, "BETWEEN_HOLDS", 0)
    seen = []
    for at_once in (3, 10**6):
        store = Store(tmp_path / f"{at_once}.db")
        first = jde_loads.merge_vouchers(store, _list(810000, 40), COLUMNS, actor="test", at_once=at_once)
        again = jde_loads.merge_vouchers(store, _refresh(), COLUMNS, actor="test", at_once=at_once)
        seen.append((_kept(store), [(refusal, left, registers.vouchers_said(read), read["changed"])
                                    for refusal, left, read in (first, again)]))  # fmt: skip
    assert seen[0] == seen[1]
    kept, ((_r, _l, said, _c), (_r2, left, _s, changed)) = seen[0]
    assert "37 vouchers read from 54 pay items" in said and left == 1 and len(changed) == 3, (said, left, changed)
    assert dict((key, total) for key, total, _items in kept)["00001-ZP-810000"] == pytest.approx(100.25 + 55.55)


def test_a_merge_stopped_between_parts_and_loaded_again_is_one_clean_load(tmp_path, monkeypatch):
    """A merge that stops after its second part (the server stopped, say) keeps those two parts whole and nothing of
    the rest; the same list loaded again gives what one clean load gives, merging by key (B-3430)."""
    monkeypatch.setattr(jde_loads, "BETWEEN_HOLDS", 0)
    clean = Store(tmp_path / "clean.db")
    jde_loads.merge_vouchers(clean, _list(810000, 40), COLUMNS, actor="test", at_once=4)
    jde_loads.merge_vouchers(clean, _refresh(), COLUMNS, actor="test", at_once=4)
    store = Store(tmp_path / "stopped.db")
    jde_loads.merge_vouchers(store, _list(810000, 40), COLUMNS, actor="test", at_once=4)
    real, parts = registers.PayItems.rows, []

    def stops(self, keys, names, stored=None):
        parts.append(keys)
        if len(parts) == 3:
            raise KeyboardInterrupt
        return real(self, keys, names, stored)

    monkeypatch.setattr(registers.PayItems, "rows", stops)
    before = _kept(store)
    with pytest.raises(KeyboardInterrupt):
        jde_loads.merge_vouchers(store, [*_refresh(), *_list(810200, 9)], COLUMNS, actor="test", at_once=4)
    half = {key for key, _total, _items in _kept(store)} - {key for key, _total, _items in before}
    assert half == {"00001-ZP-810100", "00001-ZP-810101", "00001-ZP-810200", "00001-ZP-810201"}, half
    monkeypatch.setattr(registers.PayItems, "rows", real)
    jde_loads.merge_vouchers(store, [*_refresh(), *_list(810200, 9)], COLUMNS, actor="test", at_once=4)
    jde_loads.merge_vouchers(clean, _list(810200, 9), COLUMNS, actor="test", at_once=4)
    assert _kept(store) == _kept(clean)


def test_another_writer_waits_for_one_part_of_a_long_merge_not_the_whole_list(tmp_path, monkeypatch):
    """A long list merged into the vouchers kept held the write lock from the first read of the rows kept to the last
    write (B-3351): a colleague approving an invoice meanwhile waited for all of it, refused past SQLite's 30 s on a
    year's list. A writer that starts while the first part is merged now gets in once that part is written, before
    the third begins (B-3430)."""
    store = Store(tmp_path / "ap.db")
    jde_loads.merge_vouchers(store, _list(810000, 60), COLUMNS, actor="test", at_once=10**6)
    real, parts, got = registers.PayItems.rows, [], []

    def writer() -> None:
        conn = sqlite3.connect(store.path, timeout=20)
        conn.execute("BEGIN IMMEDIATE")
        got.append(len(parts))
        conn.rollback()
        conn.close()

    other = threading.Thread(target=writer)

    def slow(self, keys, names, stored=None):
        parts.append(keys)
        if len(parts) == 1:  # (the write lock held: the writer starts and waits)
            other.start()
            time.sleep(0.4)
        return real(self, keys, names, stored)

    monkeypatch.setattr(registers.PayItems, "rows", slow)
    jde_loads.merge_vouchers(store, _list(810000, 60), COLUMNS, actor="test", at_once=6)
    other.join(20)
    assert len(parts) == 10 and got and got[0] <= 2, (len(parts), got)


def test_two_merges_of_one_voucher_at_once_keep_both_changes_when_merged_by_parts(tmp_path, monkeypatch):
    """Two refreshes of one voucher merged at the same moment, the lock of one load at a time (D-399) set aside: the
    first pauses inside its part once it has read the rows kept, under the write lock, so the second waits and then
    merges into what the first wrote. Both changes stay: the void of pay item 2 and pay item 1's new gross (B-3351,
    with the merge by parts of B-3430)."""
    monkeypatch.setattr(import_lock, "held", lambda *_args, **_kwargs: contextlib.nullcontext())
    db = tmp_path / "ap.db"
    jde_loads.merge_vouchers(Store(db), [_item(820001, 1, "130.00"), _item(820001, 2, "70.00"),
                                         *_list(820100, 8)], COLUMNS, actor="test")  # fmt: skip
    real = register.RegisterMixin.erp_pay_items
    paused, go = threading.Event(), threading.Event()

    def slow(self, keys, lock=False):
        found = real(self, keys, lock)
        if threading.current_thread().name == "first" and "00001-ZP-820001" in keys:
            paused.set()
            go.wait(20)
        return found

    monkeypatch.setattr(register.RegisterMixin, "erp_pay_items", slow)
    first = [*_list(820100, 4), _item(820001, 1, "150.00")]
    one = threading.Thread(target=jde_loads.merge_vouchers, args=(Store(db), first, COLUMNS),
                           kwargs={"actor": "first", "at_once": 2}, name="first")  # fmt: skip
    one.start()
    assert paused.wait(20)
    two = threading.Thread(target=jde_loads.merge_vouchers, args=(Store(db), [_item(820001, 2, "70.00", "V")], COLUMNS),
                           kwargs={"actor": "second"}, name="second")  # fmt: skip
    two.start()
    two.join(1.0)
    go.set()
    one.join(30)
    two.join(30)
    kept = {key: total for key, total, _items in _kept(Store(db))}
    assert kept["00001-ZP-820001"] == pytest.approx(150.00), kept


def test_load_alls_voucher_sheet_is_merged_a_part_at_a_time(tmp_path, monkeypatch):
    """A workbook's voucher list sheet loaded by Load all is merged into the vouchers kept a part at a time, as card 5
    merges it: another writer waits for one part only, and the vouchers are those of one load in one go (B-3430)."""
    import io

    import openpyxl

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Vouchers"
    sheet.append(TITLES)
    for item in [*_list(830000, 25), *_refresh()]:
        sheet.append([item[title] for title in TITLES])
    content = io.BytesIO()
    book.save(content)
    real, parts = registers.PayItems.rows, []

    def counted(self, keys, names, stored=None):
        parts.append(len(keys))
        return real(self, keys, names, stored)

    monkeypatch.setattr(jde_loads, "MERGED_AT_ONCE", 4)
    monkeypatch.setattr(jde_loads, "BETWEEN_HOLDS", 0)
    monkeypatch.setattr(registers.PayItems, "rows", counted)
    store = Store(tmp_path / "parts.db")
    said = jde_loads._load_sheet(
        store, "vouchers", content.getvalue(), "book.xlsx", {"title": "Vouchers", "at": 0}, "test"
    )
    loaded = list(parts)  # (those of the sheet's load)
    whole = Store(tmp_path / "whole.db")
    jde_loads.merge_vouchers(whole, [*_list(830000, 25), *_refresh()], COLUMNS, actor="test", at_once=10**6)
    assert max(loaded) == 4 and len(loaded) > 3 and _kept(store) == _kept(whole), (loaded, said)


def test_a_list_holding_only_a_voided_pay_item_of_a_voucher_the_sync_kept_whole_is_merged_and_said(tmp_path):
    """A refresh holding only one pay item, voided, of a voucher the JD Edwards sync kept whole (no pay items kept),
    merged as the voucher list card, Load all and the Exports page merge it: the voucher was left as kept, but no
    part had a voucher to keep or take off, so the part's load wrote its refusal with words it had not the counts for
    and the page answered with an error (KeyError); a list holding only a voided voucher never kept failed the same
    way. The voucher is now left as kept and said, and a list with nothing to keep is refused in plain words, the
    list as it was (B-3469)."""
    from ap_coder.web.pages.exports import vouchers_left_said

    store = Store(tmp_path / "ap.db")
    store.import_jde_vouchers([{"key": "00001-ZP-840100", "vendor_name": "MADE UP SUPPLY LTD", "an8": "10023",
                                "invoice_number": "MU-840100", "invoice_date": "2026-02-11", "total": 386.45}],
                              seen=1)  # fmt: skip
    refusal, left, read = jde_loads.merge_vouchers(store, [_item(840100, 2, "0.00", "V")], COLUMNS, actor="test")
    assert (refusal, left, read["whole_left"]) == ("", 0, ["00001-ZP-840100"]), (refusal, read)
    assert [r["total"] for r in store.in_erp("MADE UP SUPPLY LTD", "MU-840100", 386.45)] == [386.45]
    said = vouchers_left_said(left, False, read)
    assert "left as kept, not taken off" in said and "840100" in said and "taken off the list" not in said, said

    empty = Store(tmp_path / "empty.db")
    refusal, left, read = jde_loads.merge_vouchers(empty, [_item(840200, 1, "0.00", "V")], COLUMNS, actor="test")
    assert refusal.startswith("No voucher of this list can be kept: nothing was loaded") and left == 0, refusal
    assert empty.erp_register_count() == 0


def test_a_workbook_sheet_of_g_l_lines_says_the_rows_the_reader_could_not_read(tmp_path):
    """A workbook's sheet of G/L lines loaded as Load all loads it, a row's amount not a number and another's document
    number blank: it said its lines kept and nothing of the two rows left out. They are said, counted, naming the
    workbook and its sheet (B-3485)."""
    import io

    import openpyxl

    book = openpyxl.Workbook()
    book.active.title = "GL lines"
    for row in (["Document Number", "Doc Type", "Doc Co", "G/L Date", "Account Number", "Amount", "Supplier Number"],
                ["5521", "ZP", "00001", "2026-10-06", "1110.6300", "143.20", "20001"],
                ["5521", "ZP", "00001", "2026-10-06", "1110.6420", "twelve", "20001"],
                ["5521", "ZP", "00001", "2026-10-06", "1000.4110", "-143.20", "20001"],
                ["", "ZP", "00001", "2026-10-06", "1110.6300", "18.05", "20001"]):  # fmt: skip
        book.active.append(row)
    content = io.BytesIO()
    book.save(content)
    said = jde_loads._load_sheet(Store(tmp_path / "ap.db"), "gl_lines", content.getvalue(), "pull.xlsx",
                                 {"title": "GL lines"}, actor="test")  # fmt: skip
    assert jde_loads.journal.unreadable_said(2, "in pull.xlsx (GL lines)") in said, said


def test_a_workbook_sheet_of_g_l_lines_says_the_documents_and_lines_the_reader_left_out(tmp_path):
    """A workbook's sheet of G/L lines loaded as Load all loads it, with a voided document and a line of another
    ledger: it said only its lines kept. What the reader left out is said in its words (B-3486)."""
    import io

    import openpyxl

    book = openpyxl.Workbook()
    book.active.title = "GL lines"
    head = ["Document Number", "Doc Type", "Doc Co", "G/L Date", "Account Number", "Amount", "Supplier Number",
            "Reverse or Void", "Ledger Type"]  # fmt: skip
    for row in (head,
                ["5531", "ZP", "00001", "2026-10-08", "1110.6300", "77.90", "20001", "", "AA"],
                ["5531", "ZP", "00001", "2026-10-08", "1000.4110", "-77.90", "20001", "", "AA"],
                ["5531", "ZP", "00001", "2026-10-08", "1110.6300", "70.00", "20001", "", "BA"],
                ["5532", "ZP", "00001", "2026-10-09", "1110.6420", "8.15", "20001", "V", "AA"],
                ["5532", "ZP", "00001", "2026-10-09", "1000.4110", "-8.15", "20001", "V", "AA"]):  # fmt: skip
        book.active.append(row)
    content = io.BytesIO()
    book.save(content)
    said = jde_loads._load_sheet(Store(tmp_path / "ap.db"), "gl_lines", content.getvalue(), "pull.xlsx",
                                 {"title": "GL lines"}, actor="test")  # fmt: skip
    reader = jde_loads.journal
    assert reader.voided_said(1) in said and reader.ledgers_said([("BA", 1)]) in said, said


def test_a_supplier_master_says_its_rows_with_no_supplier_name_left_out(tmp_path):
    """A supplier master whose row has no name: left out with nothing said, on the card and Load all. It is said
    (B-3490)."""
    import pandas as pd

    df = pd.DataFrame([{"Address Number": "20001", "Alpha Name": "RIDGEWAY SUPPLY", "Sch Typ": "V"},
                       {"Address Number": "20002", "Alpha Name": "", "Sch Typ": "V"},
                       {"Address Number": "10023", "Alpha Name": "NORTH BAY FREIGHT", "Sch Typ": "V"}])  # fmt: skip
    store = Store(tmp_path / "ap.db")
    said = jde_loads.load_supplier_master(store, df, "test")
    assert "Left out: 1 row with no supplier name." in said and store.master_vendor_count() == 2, said


def test_a_load_of_open_po_lines_counts_its_orders_under_a_label_of_orders():
    """The sentence "Open purchase order lines: 2 added, 5 updated (7 orders with 23 lines)." counted orders under a
    label of lines: a person read 2 lines added where 2 orders were. The label names what it counts (B-3558)."""
    from ap_coder.ops import jde_loads

    result = {"added": 2, "updated": 5, "orders": 7, "lines": 23, "closed": 1}
    said = jde_loads.orders_said(result, 23, 0, False, [])
    assert said == ["Open purchase orders: 2 added, 5 updated (7 orders with 23 lines); 1 order no longer in the file "
                    "closed."], said  # fmt: skip
