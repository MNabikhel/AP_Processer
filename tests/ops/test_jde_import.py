"""``python -m ap_coder jde import``: a pull of JD Edwards' tables, many CSV files of at most 10,000 rows each (one
table in several parts), loaded in one go as the JD Edwards files page loads each report (``ops/jde_import``), on
the made-up company's pulls (``bench/jde_exports.pull_csvs``)."""

from __future__ import annotations

import contextlib
import csv
import dataclasses
import datetime as dt
import hashlib
import io
import itertools
import json
import sqlite3
import time
import tracemalloc
from pathlib import Path

import pytest

from ap_coder.bench import jde_company
from ap_coder.bench import jde_exports as made
from ap_coder.coding import receipts
from ap_coder.core.store import Store
from ap_coder.erp import import_specs, jde_settings
from ap_coder.ops import chart_cmd, cli, jde_dates, jde_import, jde_loads, journal_cmd


@pytest.fixture(scope="module")
def truth():
    return jde_company.build(1, "small", 2024)


@pytest.fixture
def pull(tmp_path, truth):
    """The made-up company's pull: every report, the ledger and the G/L lines in parts of 60 rows (a voucher's rows
    cut across two files where the count falls)."""
    folder = tmp_path / "pull"
    made.pull_csvs(folder, truth, part_rows=60)
    return folder


def _run(store, *paths, **options):
    parts, unknown = jde_import.discover([str(p) for p in paths])
    return jde_import.run(store, parts, unknown=unknown, actor="test", **options)


def _counts(store: Store) -> dict[str, int]:
    return {"accounts": len(store.chart_accounts()), "units": len(store.business_units()),
            "suppliers": store.master_vendor_count(), "register": store.erp_register_count(),
            "journal": len(store.journal_vouchers()), "orders": store.open_po_count(),
            "terms": len(store.jde_terms_table())}  # fmt: skip


def _cli(*argv: str, db: Path) -> tuple[int, str]:
    out = io.StringIO()
    import contextlib

    with contextlib.redirect_stdout(out):
        code = cli.main(["--db", str(db), "jde", "import", *argv])
    return code, out.getvalue()


def _rewrite(path: Path, change) -> None:
    """A pull's CSV file with each data row passed through ``change`` (a row: {title: cell}; None drops it)."""
    rows = list(csv.DictReader(io.StringIO(path.read_bytes().decode("utf-8-sig"))))
    titles = list(rows[0]) if rows else []
    text = io.StringIO()
    writer = csv.DictWriter(text, titles, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(row for row in map(change, rows) if row is not None)
    path.write_bytes(text.getvalue().encode("utf-8-sig"))


def test_a_pull_in_parts_loads_as_the_workbooks_load_all_does(tmp_path, truth, pull):
    assert len(list(pull.glob("F0911_*_P*.csv"))) > 1 and len(list(pull.glob("F0411_*_P*.csv"))) > 1
    store = Store(tmp_path / "cli.db")
    result = _run(store, pull)
    assert result["ok"], result
    # the workbook's Load all on the same reports, into another database
    book = Store(tmp_path / "book.db")
    content = made.master_workbook_xlsx(truth)
    sheets = [s for s in jde_loads.survey(content, made.MASTER_FILE)["sheets"] if s["key"]]
    for key in jde_loads.ORDER:
        mine = [s for s in sheets if s["key"] == key]
        if key == "purchase_orders":
            jde_loads.load_orders(book, [jde_loads._frame(content, made.MASTER_FILE, s) for s in mine], True)
            continue
        for sheet in mine:
            jde_loads._load_sheet(book, key, content, made.MASTER_FILE, sheet)
    assert _counts(store) == _counts(book) and all(_counts(store).values()), _counts(store)
    assert len(store.journal_vouchers()) == len(truth.vouchers)  # (no voucher split by a part's end, none twice)
    assert result["tables"]["journal"]["read"] == sum(1 for _ in made.pull_rows(truth)["gl_lines"])


def test_the_same_pull_again_adds_nothing(tmp_path, pull):
    store = Store(tmp_path / "ap.db")
    _run(store, pull)
    before = _counts(store)
    again = _run(store, pull)
    assert again["ok"] and _counts(store) == before


def test_a_dry_run_writes_nothing_and_counts_each_tables_rows(tmp_path, truth, pull):
    db = tmp_path / "ap.db"
    Store(db)
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    code, out = _cli(str(pull), "--dry-run", "--json", db=db)
    assert code == 0, out
    said = json.loads(out)
    rows = made.pull_rows(truth)
    assert said["ok"] and said["tables"]["vouchers"]["read"] == len(rows["vouchers"])
    assert said["tables"]["journal"]["read"] == len(rows["gl_lines"]) and said["tables"]["journal"]["imported"] == 0
    assert sorted(said["tables"]) == ["aai", "chart", "fiscal", "journal", "pos", "receivers", "suppliers", "tax",
                                      "terms", "units", "vouchers"]  # fmt: skip
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest and not Store(db).erp_register_count()


def _orders_pull(folder: Path, truth, lines) -> Path:
    made.write_pull(folder, "purchase_orders", made.pull_rows(truth, lines)["purchase_orders"], "00210")
    return folder


def test_upsert_of_a_delta_po_pull_keeps_an_order_it_does_not_list_open_and_replace_closes_it(tmp_path, truth):
    store = Store(tmp_path / "ap.db")
    lines = made.open_po_lines(truth)
    orders = sorted({li.order for li in lines})
    _run(store, _orders_pull(tmp_path / "all", truth, lines))
    assert store.open_po_count() == len(orders)
    delta = _orders_pull(tmp_path / "delta", truth, [li for li in lines if li.order != orders[0]])
    assert _run(store, delta)["ok"] and store.open_po_count() == len(orders)  # (a delta pull closes nothing)
    assert _run(store, delta, mode="replace")["ok"] and store.open_po_count() == len(orders) - 1


def test_the_guides_say_a_refresh_pulls_the_po_lines_by_date_updated_without_an_open_only_filter(tmp_path, truth):
    """A pull of one line of an order changed since keeps the order's other lines (B-3279, superseding B-3267's
    "pull the PO lines whole"), and the guides say how a refresh pulls the PO lines: by Date Updated, without a filter
    to open lines only, since a line closed since is otherwise in no refresh."""
    from ap_coder.coding.po import po_key
    from tests.conftest import ROOT

    store = Store(tmp_path / "ap.db")
    lines = made.open_po_lines(truth)
    order = next(o for o in sorted({li.order for li in lines}) if sum(li.order == o for li in lines) > 1)
    _run(store, _orders_pull(tmp_path / "all", truth, lines))
    one = [li for li in lines if li.order == order][-1]
    assert _run(store, _orders_pull(tmp_path / "one", truth, [one]))["ok"]
    assert len(store.purchase_order(po_key(order))["lines"]) == sum(li.order == order for li in lines)
    for guide in ("docs/PROTOTYPE.md", "docs/JDE_E1.md"):
        text = " ".join((ROOT / guide).read_text(encoding="utf-8").split())
        assert "refresh of the voucher list and the G/L lines" not in text and "pull those whole" not in text, guide
        assert "Pull the refresh of the PO lines by Date Updated without a filter to open lines only" in text, guide


def test_suppliers_are_never_deleted_so_replace_refuses_them(tmp_path, pull):
    store = Store(tmp_path / "ap.db")
    result = _run(store, *pull.glob("F0101_*.csv"), mode="replace")
    assert not result["ok"] and not store.master_vendor_count()
    assert "never deleted" in " ".join(result["tables"]["suppliers"]["warnings"])


def _companies(store: Store) -> set[str]:
    return {company for bill in store.erp_register(companies=True) for company in bill["companies"]}


def test_replace_by_company_keeps_another_companys_vouchers(tmp_path, truth):
    store = Store(tmp_path / "ap.db")
    rows = made.pull_rows(truth)["vouchers"]
    (other,) = made.write_pull(tmp_path / "other", "vouchers", rows[:40], "00211")
    _rewrite(other, lambda row: {**row, "Doc Co": "00211"})
    made.write_pull(tmp_path / "first", "vouchers", rows, "00210", part_rows=100)
    assert _run(store, tmp_path / "other")["ok"] and _run(store, tmp_path / "first")["ok"]
    whole = store.erp_register_count()
    made.write_pull(tmp_path / "later", "vouchers", rows[:60], "00210")
    assert _run(store, tmp_path / "later", mode="replace", by_company=True, yes=True)["ok"]  # (under half: yes)
    assert _companies(store) == {"00210", "00211"} and store.erp_register_count() < whole
    kept = {bill["invoice_number"] for bill in store.erp_register(companies=True) if "00211" in bill["companies"]}
    assert len(kept) == len({row[7] for row in rows[:40]})  # (company 00211's vouchers all there)
    assert _run(store, tmp_path / "later", mode="replace", yes=True)["ok"] and _companies(store) == {"00210"}


def _without(path: Path, column: str) -> Path:
    """A pull's CSV file without one of its columns."""
    cells = list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8-sig"))))
    at = cells[0].index(column)
    text = io.StringIO()
    csv.writer(text, lineterminator="\r\n").writerows([*row[:at], *row[at + 1 :]] for row in cells)
    path.write_bytes(text.getvalue().encode("utf-8-sig"))
    return path


def _unsorted(rows: list[list]) -> list[list]:
    """The G/L lines with one line of a voucher of several moved to the end: its voucher seen again later."""
    doc = next(row[0] for n, row in enumerate(rows) if rows[n + 1][0] == row[0])
    at = next(n for n, row in enumerate(rows) if row[0] == doc)
    return [*rows[:at], *rows[at + 1 :], rows[at]]


def test_an_unsorted_gl_pull_without_line_numbers_is_put_together_and_loaded(tmp_path, truth):
    """G/L lines without their line number, a document's line moved to the end: its lines put together and loaded,
    not refused with "sort the pull by ..." as before (B-3272, B-3298)."""
    store = Store(tmp_path / "ap.db")
    for path in made.write_pull(tmp_path / "gl", "gl_lines", _unsorted(made.pull_rows(truth)["gl_lines"]), "00210"):
        _without(path, "Line Number")
    result = _run(store, tmp_path / "gl")
    said = " ".join(result["tables"]["journal"]["warnings"])
    assert result["ok"] and "sort the pull by" not in said.lower() and store.journal_files(), said


def _other_order(store: Store) -> None:
    """The G/L lines' dates kept as read day first, so a pull written month first (display, its 25th of a month
    telling) is refused before anything of it is written (B-3273): a table that fails."""
    store.set_setting(jde_dates.KEPT, json.dumps({"gl_lines": {"gl_date": jde_dates.DAY}}))


def test_a_failure_part_way_leaves_the_tables_loaded_before_it_and_says_so(tmp_path, truth, pull):
    for path in pull.glob("F0911_*.csv"):
        path.unlink()
    made.write_pull(pull, "gl_lines", made.pull_rows(truth)["gl_lines"], "00210", display=True)
    store = Store(tmp_path / "ap.db")
    _other_order(store)
    code, out = _cli(str(pull), db=tmp_path / "ap.db")
    assert code == 1 and store.master_vendor_count() and store.erp_register_count() and not store.journal_files()
    assert "journal: not loaded" in out.lower() and "loaded before it stay loaded" in out, out


def test_a_second_pull_of_only_new_and_changed_rows_loses_nothing_and_doubles_nothing(tmp_path, truth):
    """The second run's folder: the vouchers of the last two months only, and a void of one of January's vouchers in
    its G/L lines: the void takes the original out of the learning (B-3107's path), nothing else changes."""
    rows = made.pull_rows(truth)
    head = {title: n for n, title in enumerate(made._titles("gl_lines"))}
    store = Store(tmp_path / "ap.db")
    early = [v for v in truth.vouchers if v.gl_date.month <= 10]
    docs = {str(v.document) for v in early}
    made.write_pull(tmp_path / "one", "gl_lines", [r for r in rows["gl_lines"] if str(r[0]) in docs], "00210")
    made.write_pull(tmp_path / "one", "vouchers", [r for r in rows["vouchers"] if str(r[0]) in docs], "00210")
    assert _run(store, tmp_path / "one")["ok"]
    assert len(store.journal_vouchers()) == len(early)
    voided = str(early[0].document)
    late = [r for r in rows["gl_lines"] if str(r[0]) not in docs]
    void = [[*r[: head["Reverse or Void"]], "V", *r[head["Reverse or Void"] + 1 :]]
            for r in rows["gl_lines"] if str(r[0]) == voided]  # fmt: skip
    made.write_pull(tmp_path / "two", "gl_lines", [*late, *void], "00210")
    made.write_pull(tmp_path / "two", "vouchers", [r for r in rows["vouchers"] if str(r[0]) not in docs], "00210")
    second = _run(store, tmp_path / "two")
    assert second["ok"], second
    assert len(store.journal_vouchers()) == len(truth.vouchers) - 1  # (the voided one no longer learned from)
    assert store.erp_register_count() == len({(v.supplier, v.invoice_number) for v in truth.vouchers if v.gross})
    assert _run(store, tmp_path / "two")["ok"] and len(store.journal_vouchers()) == len(truth.vouchers) - 1


def _stored(store: Store) -> int:
    """Every voucher the past coding's tables hold, counted or not (a copy kept from another file too)."""
    with store._conn() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM journal_vouchers").fetchone()[0])


def test_a_rolling_pull_stores_a_voucher_kept_before_once_and_replaces_one_whose_lines_changed(tmp_path, truth):
    """B-3175: a daily pull of a rolling window (months 1 to 8, then 5 to 12) stores a voucher kept from the first
    pull once, said, and one whose lines changed since (a remark) replaces what was kept, said; a void still
    un-learns its original (B-3107). The Learning page's own load of a file keeps the copy, as before."""
    rows = made.pull_rows(truth)
    head = {title: n for n, title in enumerate(made._titles("gl_lines"))}
    month = {str(v.document): v.gl_date.month for v in truth.vouchers}
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "one", "gl_lines", [r for r in rows["gl_lines"] if month[str(r[0])] <= 8], "00210")
    assert _run(store, tmp_path / "one")["ok"]
    first = sum(1 for m in month.values() if m <= 8)
    assert _stored(store) == len(store.journal_vouchers()) == first
    changed = next(d for d, m in month.items() if m == 6)
    voided = next(d for d, m in sorted(month.items()) if m == 7)
    late = [[*r[: head["Remark"]], "changed since", *r[head["Remark"] + 1 :]] if str(r[0]) == changed else r
            for r in rows["gl_lines"] if month[str(r[0])] >= 5]  # fmt: skip
    late = [[*r[: head["Reverse or Void"]], "V", *r[head["Reverse or Void"] + 1 :]] if str(r[0]) == voided else r
            for r in late]  # fmt: skip
    made.write_pull(tmp_path / "two", "gl_lines", late, "00210")
    second = _run(store, tmp_path / "two")
    assert second["ok"], second
    kept_before = sum(1 for m in month.values() if 5 <= m <= 8) - 2  # (the one changed and the one voided aside)
    said = json.dumps(second)
    assert f"{kept_before} vouchers kept from an earlier load with the same lines: not stored again" in said, said
    assert "1 voucher kept before has lines changed since" in said, said
    assert _stored(store) == len(month)  # each voucher once (the voided one kept, no longer counted)
    assert len(store.journal_vouchers()) == len(month) - 1
    with store._conn() as conn:
        remarks = {r[0] for r in conn.execute("SELECT l.remark FROM journal_lines l JOIN journal_vouchers v ON "
                                              "v.id = l.voucher_id WHERE v.document = ?", (changed,))}  # fmt: skip
    assert remarks == {"changed since"}


_TWO_DATES = "Document Number,Doc Type,Doc Co,G/L Date,Account Number,Amount,Supplier Number,Supplier Name\n"


def _lines_by_date(store: Store) -> dict[str, list[float]]:
    with store._conn() as conn:
        rows = conn.execute("SELECT v.gl_date, l.amount FROM journal_lines l JOIN journal_vouchers v ON "
                            "v.id = l.voucher_id ORDER BY v.gl_date, l.amount")  # fmt: skip
        found: dict[str, list[float]] = {}
        for gl_date, amount in rows:
            found.setdefault(gl_date, []).append(amount)
    return found


def test_a_document_with_lines_on_two_gl_dates_keeps_them_all_across_chunks_and_pulls(tmp_path):
    """A G/L document is its company, type, number and G/L date (F0911's key): a document with lines on two G/L dates
    (a pay item added later) is kept as one voucher a date. Cut between its dates by a chunk, or pulled again by a
    window holding only its later date, it keeps every line; a later pull's lines of a date replace only that date's
    (B-3182)."""
    first = ["7104,ZP,00001,2026-05-04,1110.6300,312.40,20001,RIDGEWAY", "7104,ZP,00001,2026-05-04,1000.4110,-312.40,"
             "20001,RIDGEWAY", "7104,ZP,00001,2026-05-27,1110.6420,48.15,20001,RIDGEWAY",
             "7104,ZP,00001,2026-05-27,1000.4110,-48.15,20001,RIDGEWAY"]  # fmt: skip
    (tmp_path / "one").mkdir()
    (tmp_path / "one" / "F0911_a.csv").write_text(_TWO_DATES + "\n".join(first) + "\n", encoding="utf-8")
    store = Store(tmp_path / "ap.db")
    assert _run(store, tmp_path / "one", chunk_rows=2)["ok"]
    both = {"2026-05-04": [-312.40, 312.40], "2026-05-27": [-48.15, 48.15]}
    assert _lines_by_date(store) == both
    assert len(store.journal_vouchers()) == 2
    # a window from 10 May on holds the later date's lines only: the earlier ones stay
    (tmp_path / "two").mkdir()
    (tmp_path / "two" / "F0911_b.csv").write_text(_TWO_DATES + "\n".join(first[2:]) + "\n", encoding="utf-8")
    second = _run(store, tmp_path / "two")
    assert second["ok"] and "replaces what was kept" not in json.dumps(second), second
    assert _lines_by_date(store) == both
    # the later date's lines changed in JD Edwards: they replace that date's, the earlier date's stay
    changed = [first[2].replace("48.15", "51.90"), first[3].replace("48.15", "51.90")]
    (tmp_path / "three").mkdir()
    (tmp_path / "three" / "F0911_c.csv").write_text(_TWO_DATES + "\n".join(changed) + "\n", encoding="utf-8")
    assert "1 voucher kept before has lines changed since" in json.dumps(_run(store, tmp_path / "three"))
    assert _lines_by_date(store) == {"2026-05-04": [-312.40, 312.40], "2026-05-27": [-51.90, 51.90]}


def test_a_date_that_reads_two_ways_is_read_one_way_across_the_chunks_of_a_pull(tmp_path):
    """The G/L lines and the voucher list decided how a date reads two ways (04/02/2026) chunk by chunk: a chunk
    with no day after the 12th read it month first while the pull's other chunk wrote 17/03/2026, so one pull read
    the same date two ways and a pull loaded again rewrote a voucher's G/L date. The order is decided once for the
    whole pull, over all its parts, as the receipts' (B-3187); a later pull that cannot tell, reading a voucher kept
    before with its day and month the other way round, does not store it again."""
    gl_rows = ["6201,ZP,00001,17/03/2026,1110.6300,84.20,20001,RIDGEWAY", "6201,ZP,00001,17/03/2026,1000.4110,-84.20,"
               "20001,RIDGEWAY", "6202,ZP,00001,04/02/2026,1110.6300,19.75,20001,RIDGEWAY",
               "6202,ZP,00001,04/02/2026,1000.4110,-19.75,20001,RIDGEWAY"]  # fmt: skip
    (tmp_path / "gl").mkdir()
    (tmp_path / "gl" / "F0911_a.csv").write_text(_TWO_DATES + "\n".join(gl_rows[:2]) + "\n", encoding="utf-8")
    (tmp_path / "gl" / "F0911_b.csv").write_text(_TWO_DATES + "\n".join(gl_rows[2:]) + "\n", encoding="utf-8")
    store = Store(tmp_path / "ap.db")
    assert _run(store, tmp_path / "gl", chunk_rows=2)["ok"]
    assert sorted(v["gl_date"] for v in store.journal_vouchers()) == ["2026-02-04", "2026-03-17"]
    # a later pull of that voucher alone cannot tell (read month first): the voucher kept is not stored again
    (tmp_path / "again").mkdir()
    (tmp_path / "again" / "F0911_c.csv").write_text(_TWO_DATES + "\n".join(gl_rows[:1:-1]) + "\n", encoding="utf-8")
    again = _run(store, tmp_path / "again")
    assert "1 voucher kept from an earlier load with the same lines: not stored again" in json.dumps(again), again
    assert _stored(store) == 2
    assert sorted(v["gl_date"] for v in store.journal_vouchers()) == ["2026-02-04", "2026-03-17"]
    head = ("Document Number,Doc Type,Doc Co,Pay Item,Pay Ext,Supplier Number,Supplier Number Desc,Invoice Number,"
            "Invoice Date,G/L Date,Gross Amount\n")  # fmt: skip
    (tmp_path / "list").mkdir()
    for name, row in (
        ("F0411_a.csv", "8301,ZP,00001,001,000,20001,RIDGEWAY,RF-118,17/03/2026,18/03/2026,84.20"),
        ("F0411_b.csv", "8302,ZP,00001,001,000,20001,RIDGEWAY,RF-131,04/02/2026,05/02/2026,19.75"),
    ):
        (tmp_path / "list" / name).write_text(head + row + "\n", encoding="utf-8")
    assert _run(store, tmp_path / "list", chunk_rows=1)["ok"]
    with store._conn() as conn:
        dates = conn.execute("SELECT invoice_date, gl_date FROM erp_vouchers ORDER BY erp_key").fetchall()
    assert [tuple(d) for d in dates] == [("2026-03-17", "2026-03-18"), ("2026-02-04", "2026-02-05")]


def test_a_table_another_lane_adds_is_loaded_in_its_place(tmp_path, truth, pull, monkeypatch):
    """The importer's registry: a report added (receivers, AAIs, fiscal patterns are their own changes) is told by
    its file's name, loaded in its place in the order, its parts streamed to its loader."""
    seen = []

    def load(run, table, parts):
        seen.append((table, [p.name for p in parts]))
        return len(run.frame(parts)), ["loaded"]

    monkeypatch.setitem(jde_import.REPORTS, "notes", jde_import.Report("notes", "notes", ("F9999",), load))
    monkeypatch.setattr(jde_import, "ORDER", (*jde_import.ORDER, "notes"))
    (pull / "F9999_00210_P01.csv").write_text("Note,Who\nfirst,me\n", encoding="utf-8")
    result = _run(Store(tmp_path / "ap.db"), pull, only=["notes"])
    assert result["ok"] and seen == [("notes", ["F9999_00210_P01.csv"])] and list(result["tables"]) == ["notes"]


def test_a_file_that_is_none_of_the_reports_is_said_and_nothing_found_is_exit_code_2(tmp_path):
    (tmp_path / "notes.csv").write_text("Note,Who\nfirst,me\n", encoding="utf-8")
    code, out = _cli(str(tmp_path / "notes.csv"), db=tmp_path / "ap.db")
    assert code == 2 and "notes.csv" in out and "none of JD Edwards' reports" in out


def test_with_json_each_refusal_that_ends_with_exit_code_2_is_json(tmp_path):
    """With --json, whose help says JSON is the only output on standard output, the refusals that end with exit code
    2 (a folder that is not there, no file of a report the command loads, --by-company without --mode replace, no
    file named) wrote plain words: a scheduled task's parser stopped on them. Each is now JSON of the shape the busy
    and dates refusals have, its words in "stopped"; without --json the words are as before (B-3580)."""
    (tmp_path / "notes.csv").write_text("Note,Who\nfirst,me\n", encoding="utf-8")
    db = tmp_path / "ap.db"
    for given, words in (([str(tmp_path / "no-such-pull")], "nothing was loaded"),
                         ([str(tmp_path / "notes.csv")], "nothing was loaded"),
                         ([str(tmp_path), "--by-company"], "--by-company goes with --mode replace"),
                         ([], "Name the pull's files or its folder")):  # fmt: skip
        code, plain = _cli(*given, db=db)
        assert code == 2 and words in plain and not plain.lstrip().startswith("{"), plain
        code, out = _cli(*given, "--json", db=db)
        said = json.loads(out)
        assert code == 2 and said["ok"] is False and said["tables"] == {} and said["busy"] == "", out
        assert words in said["stopped"] and set(said) == {"ok", "tables", "unknown", "busy", "stopped"}, out
        if given and given[0].endswith(("no-such-pull", "notes.csv")):
            assert said["unknown"] and Path(given[0]).name in said["unknown"][0], out


@pytest.mark.slow
def test_a_60000_row_gl_file_loads_in_chunks_of_at_most_5000_rows_with_memory_bounded(tmp_path, monkeypatch):
    """A made-up F0911 of 10,000 vouchers of 6 lines each in one CSV file: loaded chunk by chunk, each chunk cut where
    a voucher ends, never the whole file in memory: tracemalloc's peak under 30 MB while it loads (about 14 MB), where
    its rows alone read whole take over 80 MB. About 15 s."""
    titles = made._titles("gl_lines")
    path = tmp_path / "F0911_00210_P01.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out, lineterminator="\r\n")
        writer.writerow(titles)
        for doc in range(10_000):
            for line in range(1, 7):
                amount = "-500.00" if line == 6 else "100.00"
                writer.writerow({"Document Number": 300000 + doc, "Doc Type": "PV", "Doc Co": "00210",
                                 "G/L Date": f"2024-{doc % 12 + 1:02d}-15", "Line Number": line,
                                 "Account Number": f"0021061010.71{line}0", "Account Description": "Supplies",
                                 "Amount": amount, "Explanation": f"SUPPLIER {doc % 300}",
                                 "Remark": f"supplies {doc}", "Supplier Number": 400000 + doc % 300,
                                 "Supplier Name": f"SUPPLIER {doc % 300}", "Invoice Number": f"INV-{doc}",
                                 "Curr Code": "CAD", "Ledger Type": "AA"}.get(t, "") for t in titles)  # fmt: skip
    sizes = []
    load = jde_import.journal_cmd.load

    def counted(store, data, name, **kwargs):
        sizes.append(data.count(b"\n") - 1)
        return load(store, data, name, **kwargs)

    monkeypatch.setattr(jde_import.journal_cmd, "load", counted)
    learned = []  # (what is worked out of the journal as a whole once it is loaded: measured apart, B-3306)
    monkeypatch.setattr(jde_import.journal_cmd, "learned", learned.append)
    store = Store(tmp_path / "ap.db")
    started = time.monotonic()
    tracemalloc.start()
    try:
        result = _run(store, path, chunk_rows=5_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result["ok"], result
    assert learned == [store]
    assert sum(sizes) == 60_000 and max(sizes) <= 5_000 and all(size % 6 == 0 for size in sizes), sizes
    assert len(store.journal_vouchers()) == 10_000
    assert peak < 30 * 2**20, f"{peak / 2**20:.1f} MB in {time.monotonic() - started:.0f} s"


def test_the_commands_help_names_every_table_and_its_parser_needs_no_pandas():
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    shown = cli.build_parser()._subparsers._group_actions[0].choices["jde"].format_help()
    assert all(table in " ".join(shown.split()) for table in jde_import.tables())
    code = "import sys; from ap_coder.ops import cli; cli.build_parser(); print('pandas' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"  # (the other commands start as quickly as before)


def test_the_import_flags_help_says_what_the_import_does_today():
    """B-3362: --chunk-rows said the open PO lines were one load (their CSV parts are loaded an order at a time since
    B-3310, the receipts in chunks too), --by-company named the vouchers alone (the receipts are emptied by company
    too), and --yes left out a replace with a numbered part missing (B-3214); --json names its keys, said among them."""
    actions = cli.build_parser()._subparsers._group_actions[0].choices["jde"]._option_string_actions
    said = {flag: " ".join(actions[flag].help.split()) for flag in ("--chunk-rows", "--by-company", "--yes", "--json")}
    assert "one load" not in said["--chunk-rows"] and "the open PO lines and the receipts" in said["--chunk-rows"]
    assert "vouchers and receipts" in said["--by-company"] and "chart" in said["--by-company"]
    assert "numbered parts skip one" in said["--yes"], said["--yes"]
    assert all(key in said["--json"] for key in ("files", "read", "imported", "skipped", "warnings", "changed", "said"))


def test_the_json_flags_help_names_every_key_the_command_writes():
    """B-3466: --json's help left out "stopped", written when the order of dates --dates gives could not be kept, and
    said "busy" came when refused, while it is always written (empty when not). Every key ``main`` writes, at the top
    and of each table, is read from its code, so a key added later cannot be left out of the help."""
    import ast
    import inspect
    import re
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(jde_import.main)))
    tops = {key.value for node in ast.walk(tree) if isinstance(node, ast.Dict) for key in node.keys
            if isinstance(key, ast.Constant)}  # fmt: skip
    of_tables = {item.value for node in ast.walk(tree) if isinstance(node, ast.Tuple) for item in node.elts
                 if isinstance(item, ast.Constant) and isinstance(item.value, str)}  # fmt: skip
    assert {"ok", "tables", "unknown", "busy", "stopped"} <= tops and {"files", "said", "changed"} <= of_tables
    actions = cli.build_parser()._subparsers._group_actions[0].choices["jde"]._option_string_actions
    shown = " ".join(actions["--json"].help.split())
    assert [key for key in sorted(tops | of_tables) if not re.search(rf"\b{key}\b", shown)] == [], shown
    assert re.search(r"\bbusy \([^)]*else empty\)", shown), shown  # (written every time)


def test_replace_with_a_pull_of_no_voucher_or_g_l_rows_is_refused_emptying_nothing(tmp_path, truth):
    """A header-only F0411 or F0911 (a query that found nothing) with --mode replace: refused, as the page refuses a
    Replace that would keep no voucher (B-1405, B-3124), the voucher list and the past coding as they were."""
    rows = made.pull_rows(truth)
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "full", "vouchers", rows["vouchers"], "00210")
    made.write_pull(tmp_path / "full", "gl_lines", rows["gl_lines"], "00210")
    assert _run(store, tmp_path / "full")["ok"]
    register, learned = store.erp_register_count(), len(store.journal_vouchers())
    made.write_pull(tmp_path / "empty", "vouchers", [], "00210")
    made.write_pull(tmp_path / "empty", "gl_lines", [], "00210")
    result = _run(store, tmp_path / "empty", mode="replace")
    assert not result["ok"] and not result["tables"]["vouchers"]["loaded"] and not result["tables"]["journal"]["loaded"]
    assert store.erp_register_count() == register and len(store.journal_vouchers()) == learned
    said = " ".join(result["tables"]["vouchers"]["warnings"] + result["tables"]["journal"]["warnings"])
    assert said.count("as it was") == 2, said


def test_a_windows_1252_file_whose_first_accent_is_past_its_first_64_kb_keeps_its_accents(tmp_path, truth):
    """A supplier master saved as Windows-1252 (Excel's "CSV" on Windows), its rows plain ASCII until a Quebec
    supplier's name near its end: read as Windows-1252, as the page reads the whole file, not as UTF-8 with every
    accent a replacement character (B-3126)."""
    titles = made._titles("supplier_master")
    first = [made._csv_cell(cell) for cell in made.pull_rows(truth)["supplier_master"][0]]
    rows = [[f"{50000 + n}", f"SUPPLIER NUMBER {n}", *first[2:]] for n in range(3_000)]
    rows[-1][1] = "Société Générale Électrique"
    text = io.StringIO()
    csv.writer(text, lineterminator="\r\n").writerows([titles, *rows])
    content = text.getvalue().encode("cp1252")
    assert max(content[: jde_import.HEAD_BYTES]) < 128 and len(content) > 2 * jde_import.HEAD_BYTES
    (tmp_path / "F0101_00210_P01.csv").write_bytes(content)
    store = Store(tmp_path / "ap.db")
    assert _run(store, tmp_path / "F0101_00210_P01.csv")["ok"]
    (name,) = [v["display_name"] for v in store.master_vendors() if v.get("erp_id") == "52999"]
    assert name == "Société Générale Électrique"


def test_parts_named_in_any_order_or_twice_or_numbered_without_zeros_load_in_their_names_order(tmp_path, truth):
    """The parts of one table, a voucher cut across two of them: named on the command line last first, the folder
    named too (each part twice), or numbered P1 to P14: loaded in the order of their names, each once (B-3127), not
    refused as a pull out of order."""
    parts = made.write_pull(tmp_path / "pull", "gl_lines", made.pull_rows(truth)["gl_lines"], "00210", part_rows=30)
    assert len(parts) >= 10
    store = Store(tmp_path / "ap.db")
    result = _run(store, *reversed(parts), tmp_path / "pull")
    assert result["ok"], result["tables"]["journal"]["warnings"]
    assert len(store.journal_vouchers()) == len(truth.vouchers)
    assert result["tables"]["journal"]["read"] == sum(1 for _ in made.pull_rows(truth)["gl_lines"])
    for n, part in enumerate(parts, 1):
        part.rename(part.with_name(f"F0911_00210_P{n}.csv"))
    other = Store(tmp_path / "other.db")
    assert _run(other, tmp_path / "pull")["ok"] and len(other.journal_vouchers()) == len(truth.vouchers)


def test_a_chunk_of_only_voided_documents_loads_its_voids_and_the_table_carries_on(tmp_path, truth):
    """A G/L pull whose first chunk holds only the rows of a document voided in JD Edwards (marked V), the vouchers of
    a second chunk after it: the void chunk takes its original out of the learning (B-3107), not refused as a file
    with no voucher, and the next chunk is loaded too (B-3131)."""
    rows = made.pull_rows(truth)["gl_lines"]
    head = {title: n for n, title in enumerate(made._titles("gl_lines"))}
    early = [v for v in truth.vouchers if v.gl_date.month <= 10]
    docs = {str(v.document) for v in early}
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "one", "gl_lines", [r for r in rows if str(r[0]) in docs], "00210")
    assert _run(store, tmp_path / "one")["ok"]
    voided = str(early[0].document)
    at = head["Reverse or Void"]
    void = [[*r[:at], "V", *r[at + 1 :]] for r in rows if str(r[0]) == voided]
    late = [r for r in rows if str(r[0]) not in docs]
    made.write_pull(tmp_path / "two", "gl_lines", [*void, *late], "00210")
    result = _run(store, tmp_path / "two", chunk_rows=len(void))
    assert result["ok"], result["tables"]["journal"]["warnings"]
    assert len(store.journal_vouchers()) == len(truth.vouchers) - 1  # (the voided one no longer learned from)


def test_a_table_of_two_reports_one_failing_says_which_report_was_not_loaded(tmp_path, truth):
    """The past coding as JD Edwards' Transaction Journal (R09321, loaded) and as G/L lines (F0911 with its dates
    showing the other order than the one kept: refused); the suppliers as the vendor information list (loaded) and a
    supplier master lacking its address numbers (refused): the text says of each table which report loaded and which
    did not, as the JSON and the exit code do (B-3132)."""
    (tmp_path / "pull").mkdir()
    (tmp_path / "pull" / "R09321_00210.csv").write_bytes(made.journal_csv(truth))
    made.write_pull(tmp_path / "pull", "gl_lines", made.pull_rows(truth)["gl_lines"], "00210", display=True)
    _other_order(Store(tmp_path / "ap.db"))
    (tmp_path / "pull" / made.VENDOR_INFO_FILE).write_bytes(made.vendor_info_xlsx(truth))
    suppliers = made.pull_rows(truth)["supplier_master"]
    for path in made.write_pull(tmp_path / "pull", "supplier_master", suppliers, "00210"):
        _without(path, "Address Number")
    code, out = _cli(str(tmp_path / "pull"), db=tmp_path / "ap.db")
    (journal,) = [line for line in out.splitlines() if line.startswith("journal")]
    (suppliers,) = [line for line in out.splitlines() if line.startswith("suppliers")]
    loaded, refused = journal.rsplit("; ", 1)
    assert code == 1 and "R09321" in loaded and "F0911" in refused and refused.endswith("not loaded."), out
    loaded, refused = suppliers.rsplit("; ", 1)
    assert "vendor information" in loaded and "supplier master" in refused and refused.endswith("not loaded."), out


def test_replace_with_a_pull_of_under_half_the_vouchers_kept_is_refused_unless_yes(tmp_path, truth):
    """A replace whose pull has fewer than half the vouchers (or G/L documents) now kept for its companies (a part of
    the pull missing: a CSV pull has no totals row for the page's cut-short guard, B-2434, to read) is refused before
    anything is emptied, the two counts said, in a dry run too; with --yes it replaces them (D-369)."""
    rows = made.pull_rows(truth)
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "full", "vouchers", rows["vouchers"], "00210")
    made.write_pull(tmp_path / "full", "gl_lines", rows["gl_lines"], "00210")
    assert _run(store, tmp_path / "full")["ok"]
    register, learned = store.erp_register_count(), len(store.journal_vouchers())
    few = {str(v.document) for v in truth.vouchers[:10]}
    made.write_pull(tmp_path / "few", "vouchers", [r for r in rows["vouchers"] if str(r[0]) in few], "00210")
    made.write_pull(tmp_path / "few", "gl_lines", [r for r in rows["gl_lines"] if str(r[0]) in few], "00210")
    for dry in ((), ("--dry-run",)):
        code, out = _cli(str(tmp_path / "few"), "--mode", "replace", *dry, db=tmp_path / "ap.db")
        assert code == 1 and out.count("--yes") == 2 and f"{learned:,}" in out and "10 " in out, out
        assert store.erp_register_count() == register and len(store.journal_vouchers()) == learned
    code, out = _cli(str(tmp_path / "few"), "--mode", "replace", "--yes", db=tmp_path / "ap.db")
    assert code == 0 and len(store.journal_vouchers()) == 10 and store.erp_register_count() < register, out


def test_a_copy_of_a_part_under_another_name_is_loaded_once_and_said(tmp_path, truth):
    """A part copied beside itself under another name ("F0911_00210_P01 - Copy.csv", the same bytes): told by its
    content, loaded once and said to be a copy, not refused as a pull out of order with advice to sort it (B-3133)."""
    parts = made.write_pull(tmp_path / "pull", "gl_lines", made.pull_rows(truth)["gl_lines"], "00210", part_rows=60)
    copy = parts[0].with_name(f"{parts[0].stem} - Copy.csv")
    copy.write_bytes(parts[0].read_bytes())
    store = Store(tmp_path / "ap.db")
    code, out = _cli(str(tmp_path / "pull"), db=tmp_path / "ap.db")
    assert code == 0 and len(store.journal_vouchers()) == len(truth.vouchers), out
    assert any(copy.name in line and parts[0].name in line and "copy" in line for line in out.splitlines()), out


def test_a_path_with_wildcards_the_shell_left_as_they_are_is_expanded_by_the_command(tmp_path, truth):
    """Windows' cmd hands "pull\\F0911_*.csv" and "F0411_00210_P0?.csv" to the command as they are typed: the command
    expands them itself, as a Unix shell would, not "not found" (B-3134)."""
    rows = made.pull_rows(truth)
    made.write_pull(tmp_path / "pull", "gl_lines", rows["gl_lines"], "00210", part_rows=60)
    made.write_pull(tmp_path / "pull", "vouchers", rows["vouchers"], "00210", part_rows=60)
    store = Store(tmp_path / "ap.db")
    code, out = _cli(str(tmp_path / "pull" / "F0911_*.csv"), str(tmp_path / "pull" / "F0411_00210_P0?.csv"),
                     db=tmp_path / "ap.db")  # fmt: skip
    assert code == 0 and "not found" not in out, out
    assert len(store.journal_vouchers()) == len(truth.vouchers) and store.erp_register_count(), out


def test_the_only_options_help_lists_the_tables_of_the_registry(monkeypatch):
    """A report added to the importer's registry (receivers, AAIs, fiscal patterns are their own changes) is named
    in --only's help without anyone writing it there, and the parser is still built without the loaders (B-3135)."""
    monkeypatch.setitem(jde_import.REPORTS, "notes", jde_import.Report("notes", "notes", ("F9999",), None))
    monkeypatch.setattr(jde_import, "ORDER", (*jde_import.ORDER, "notes"))
    shown = cli.build_parser()._subparsers._group_actions[0].choices["jde"].format_help()
    assert "notes" in " ".join(shown.split()) and all(table in " ".join(shown.split()) for table in jde_import.tables())


def _receipts(store: Store, company: str | None = None) -> int:
    return store.receipt_count(None if company is None else [company])


def test_the_receivers_of_a_pull_load_by_their_key_replace_and_replace_by_company(tmp_path, truth, pull):
    """JD Edwards' receivers (F43121) in a pull: loaded in their place, each receipt kept by the table's key (J-29),
    so the same pull again adds none; another company's receipts stay through a replace by company and go with a
    replace of the whole table; a replace of under half the receipts kept is refused unless --yes (D-369)."""
    rows = made.pull_rows(truth)["receivers"]
    assert len(rows) >= 4 and len(list(pull.glob("F43121_*.csv"))) >= 1
    store = Store(tmp_path / "ap.db")
    result = _run(store, pull)
    assert result["ok"] and result["tables"]["receivers"]["read"] == len(rows) == _receipts(store), result
    order = store.purchase_order(str(rows[0][1]))
    assert order is not None and store.receipts_of(order)
    assert _run(store, pull, only=["receivers"])["ok"] and _receipts(store) == len(rows)
    (other,) = made.write_pull(tmp_path / "other", "receivers", rows, "00211")
    _rewrite(other, lambda row: {**row, "Order Company": "00211", "Doc Company": "00211"})
    assert _run(store, tmp_path / "other")["ok"] and _receipts(store, "00211") == len(rows)
    made.write_pull(tmp_path / "less", "receivers", rows[: len(rows) // 2 + 1], "00210")
    assert _run(store, tmp_path / "less", mode="replace", by_company=True)["ok"]
    assert _receipts(store, "00210") == len(rows) // 2 + 1 and _receipts(store, "00211") == len(rows)
    made.write_pull(tmp_path / "one", "receivers", rows[:1], "00210")
    refused = _run(store, tmp_path / "one", mode="replace")
    assert not refused["ok"] and "--yes" in " ".join(refused["tables"]["receivers"]["warnings"])
    assert _run(store, tmp_path / "one", mode="replace", yes=True)["ok"] and _receipts(store) == 1


def test_the_parser_needs_no_pandas_when_argparse_checks_each_help_as_it_is_added():
    """Python 3.14's argparse expands each argument's help as it is added (``ArgumentParser._check_help``), not only
    when the help is shown: building the parser there must not load the importer and pandas either (B-3137)."""
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    code = ("import argparse, sys\n"
            "added = argparse._ActionsContainer.add_argument\n"
            "def add(self, *args, **kwargs):  # (as Python 3.14's add_argument does)\n"
            "    action = added(self, *args, **kwargs)\n"
            "    if action.help and hasattr(self, '_get_formatter'):\n"
            "        self._get_formatter()._expand_help(action)\n"
            "    return action\n"
            "argparse._ActionsContainer.add_argument = add\n"
            "from ap_coder.ops import cli\n"
            "cli.build_parser()\n"
            "print('pandas' in sys.modules, 'ap_coder.ops.jde_import' in sys.modules)\n")  # fmt: skip
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False False"


def test_a_replace_that_empties_every_company_is_compared_with_every_companys_vouchers(tmp_path, truth):
    """A replace without --by-company empties the voucher list (and the past coding, never by company) of every
    company: a pull missing a whole company's files (F0411_00211_*.csv not copied) is refused unless --yes, compared
    with every company's vouchers kept, not only with the pull's company's; with --by-company it replaces that
    company's alone and goes ahead (D-369, B-3138)."""
    store = Store(tmp_path / "ap.db")
    rows = made.pull_rows(truth)
    (other,) = made.write_pull(tmp_path / "other", "vouchers", rows["vouchers"], "00211")
    _rewrite(other, lambda row: {**row, "Doc Co": "00211"})
    (lines,) = made.write_pull(
        tmp_path / "other", "gl_lines", rows["gl_lines"], "00211", part_rows=len(rows["gl_lines"])
    )
    _rewrite(lines, lambda row: {**row, "Doc Co": "00211"})
    few = {str(v.document) for v in truth.vouchers[:40]}
    made.write_pull(tmp_path / "mine", "vouchers", [r for r in rows["vouchers"] if str(r[0]) in few], "00210")
    made.write_pull(tmp_path / "mine", "gl_lines", [r for r in rows["gl_lines"] if str(r[0]) in few], "00210")
    assert _run(store, tmp_path / "other")["ok"] and _run(store, tmp_path / "mine")["ok"]
    register, learned = store.erp_register_count(), len(store.journal_vouchers())
    refused = _run(store, tmp_path / "mine", mode="replace")
    assert not refused["ok"] and store.erp_register_count() == register and len(store.journal_vouchers()) == learned
    for table in ("vouchers", "journal"):
        assert "every company" in " ".join(refused["tables"][table]["warnings"]), refused["tables"][table]
    assert _run(store, tmp_path / "mine", only=["vouchers"], mode="replace", by_company=True)["ok"]
    assert _companies(store) == {"00210", "00211"}


def test_a_receipts_date_column_is_read_one_way_across_the_chunks_of_a_pull(tmp_path, truth):
    """Receipt dates written month/day/year, loaded a row at a time: the first rows' dates (10/02/2026) read two ways
    alone and only the last row's (10/23/2026) tells the order; every row is read month first all the same, as the
    whole column is, never one chunk's way (B-3156)."""
    rows = made.pull_rows(truth)["receivers"]
    (part,) = made.write_pull(tmp_path / "pull", "receivers", rows, "00210")
    count = len(rows)
    days = iter([*range(2, 2 + count - 1), 23])
    _rewrite(part, lambda row: {**row, "Receipt Date": f"10/{next(days):02d}/2026"})
    store = Store(tmp_path / "ap.db")
    result = _run(store, tmp_path / "pull", chunk_rows=1)
    assert result["ok"], result
    with store._conn() as conn:
        kept = sorted(r[0] for r in conn.execute("SELECT received_on FROM po_receipts").fetchall())
    assert kept == sorted([*(f"2026-10-{d:02d}" for d in range(2, 2 + count - 1)), "2026-10-23"])


def test_a_replace_that_fails_part_way_keeps_what_was_kept_and_says_so(tmp_path, truth, monkeypatch):
    """A replace that stops part way (a chunk that cannot be read, receipts that cannot be kept) leaves the
    voucher list, the past coding and the receipts as they were, and says nothing of it was kept (B-3192)."""
    rows = made.pull_rows(truth)
    store = Store(tmp_path / "ap.db")
    for key in ("vouchers", "gl_lines", "receivers"):
        made.write_pull(tmp_path / "full", key, rows[key], "00210")
    assert _run(store, tmp_path / "full")["ok"]
    register, learned, received = store.erp_register_count(), store.journal_voucher_count(None), _receipts(store)
    assert register and learned and received
    made.write_pull(tmp_path / "bad", "vouchers", rows["vouchers"], "00210")
    read = jde_loads.jde_vouchers
    calls = iter(range(1_000))  # (the voucher list's fourth chunk cannot be read)
    monkeypatch.setattr(jde_loads, "jde_vouchers", lambda *a: None if next(calls) == 3 else read(*a))
    made.write_pull(tmp_path / "bad", "gl_lines", rows["gl_lines"], "00210")
    load = jde_import.journal_cmd.load
    loads = iter(range(1_000))  # (the G/L lines' fourth chunk refused; one of rows that can't be read alone is not)

    def refused(*a, **k):
        return (jde_import.journal_cmd.REFUSED, ["Not loaded: made up."]) if next(loads) == 3 else load(*a, **k)

    monkeypatch.setattr(jde_import.journal_cmd, "load", refused)
    made.write_pull(tmp_path / "bad", "receivers", rows["receivers"], "00210")
    keep = Store.import_receipts
    chunks = iter(range(1_000))  # (the receivers' first chunk cannot be kept, after the receipts were emptied)

    def import_receipts(self, *a, **k):
        if next(chunks) == 0:
            raise OSError("disk I/O error")
        return keep(self, *a, **k)

    monkeypatch.setattr(Store, "import_receipts", import_receipts)
    result = _run(store, tmp_path / "bad", mode="replace", yes=True, chunk_rows=10)
    assert not result["ok"]
    assert store.erp_register_count() == register and store.journal_voucher_count(None) == learned
    assert _receipts(store) == received
    for table in ("vouchers", "journal", "receivers"):
        said = " ".join(result["tables"][table]["warnings"])
        assert "stay loaded" not in said and "as it was" in said and not result["tables"][table]["imported"], said


def test_a_replace_that_would_close_more_open_orders_than_it_lists_is_refused_unless_yes(tmp_path, truth):
    """A purchase order pull with a part missing would close every open order of that part: a replace that would
    close more open orders than it lists is refused before anything is closed, the count said, in a dry run too;
    with --yes it closes them. One that closes fewer goes ahead and says how many it closes (B-3194)."""
    lines = made.open_po_lines(truth)
    orders = sorted({li.order for li in lines})
    store = Store(tmp_path / "ap.db")
    assert _run(store, _orders_pull(tmp_path / "all", truth, lines))["ok"] and store.open_po_count() == len(orders)
    one = _orders_pull(tmp_path / "one", truth, [li for li in lines if li.order == orders[0]])
    gone = len(orders) - 1
    for dry in ((), ("--dry-run",)):
        code, out = _cli(str(one), "--mode", "replace", *dry, db=tmp_path / "ap.db")
        assert code == 1 and "--yes" in out and f"close {gone} open orders" in out, out
        assert store.open_po_count() == len(orders)
    some = _orders_pull(tmp_path / "some", truth, [li for li in lines if li.order != orders[0]])
    code, out = _cli(str(some), "--mode", "replace", "--dry-run", db=tmp_path / "ap.db")
    assert code == 0 and "would close 1 open order " in out and store.open_po_count() == len(orders), out
    code, out = _cli(str(one), "--mode", "replace", "--yes", db=tmp_path / "ap.db")
    assert code == 0 and store.open_po_count() == 1, out


def test_a_chart_saved_with_semicolons_loads_as_its_dry_run_says(tmp_path, truth):
    """A chart part saved by Excel with a semicolon list separator (French (Canada) Windows): the dry run says it
    would be loaded, and the real run loads every account of it, as the comma file does (B-3199)."""
    rows = made.pull_rows(truth)
    (path,) = made.write_pull(tmp_path / "pull", "chart", rows["chart"], "00210")
    comma = Store(tmp_path / "comma.db")
    assert _run(comma, tmp_path / "pull")["ok"] and comma.chart_accounts()
    text = list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8-sig"))))
    out = io.StringIO()
    csv.writer(out, delimiter=";", lineterminator="\r\n").writerows(text)
    path.write_bytes(out.getvalue().encode("cp1252"))
    code, said = _cli(str(tmp_path / "pull"), "--dry-run", db=tmp_path / "ap.db")
    assert code == 0 and "would be loaded" in said, said
    code, said = _cli(str(tmp_path / "pull"), db=tmp_path / "ap.db")
    assert code == 0 and Store(tmp_path / "ap.db").chart_accounts() == comma.chart_accounts(), said


def test_a_pull_with_a_numbered_part_missing_is_refused_by_a_replace_and_said_by_an_upsert(tmp_path, truth):
    """A purchase order pull of parts P01 to P03 with P02 not copied: a replace closed that part's open orders when it
    closed fewer than it listed. A gap in a table's numbered parts is now named: a replace is refused before anything
    is closed, in a dry run too, unless --yes; the default mode loads the parts it has and says which one is missing
    (B-3214)."""
    lines = made.open_po_lines(truth)
    lines = [li for li in lines if [x.order for x in lines].index(li.order) + 3 > lines.index(li)]  # 3 lines an order
    rows = made.pull_rows(truth, lines)["purchase_orders"]
    files = made.write_pull(tmp_path / "pull", "purchase_orders", rows, "00210", part_rows=3)  # an order a part
    assert [f.name for f in files] == [f"F4311_00210_P0{n}.csv" for n in (1, 2, 3)]
    store = Store(tmp_path / "ap.db")
    assert _run(store, tmp_path / "pull")["ok"]
    every = store.open_po_count()
    files[1].unlink()
    for dry in ((), ("--dry-run",)):
        code, out = _cli(str(tmp_path / "pull"), "--mode", "replace", *dry, db=tmp_path / "ap.db")
        assert code == 1 and "F4311_00210_P02.csv is missing" in out and "--yes" in out, out
        assert store.open_po_count() == every
    code, out = _cli(str(tmp_path / "pull"), db=tmp_path / "ap.db")
    assert code == 0 and "F4311_00210_P02.csv is missing" in out and store.open_po_count() == every, out
    code, out = _cli(str(tmp_path / "pull"), "--mode", "replace", "--yes", db=tmp_path / "ap.db")
    assert code == 0 and "F4311_00210_P02.csv is missing" in out and store.open_po_count() < every, out
    # a last part missing cannot be told from a pull that ends there: nothing is said
    files[2].unlink()
    code, out = _cli(str(tmp_path / "pull"), "--dry-run", db=tmp_path / "ap.db")
    assert code == 0 and "missing" not in out, out


def test_a_pull_whose_first_part_is_missing_is_refused_by_a_replace(tmp_path, truth):
    """A purchase order pull of parts P01 to P03 with P01 not copied: no gap between the parts left, so a replace
    closed P01's open orders. Parts named with a part marker (P, part) are numbered from 1: a run starting above it
    is missing its first part, alone too (P02 only); numbers with no marker (a month's) may start anywhere (B-3219)."""
    lines = made.open_po_lines(truth)
    lines = [li for li in lines if [x.order for x in lines].index(li.order) + 3 > lines.index(li)]  # 3 lines an order
    rows = made.pull_rows(truth, lines)["purchase_orders"]
    files = made.write_pull(tmp_path / "pull", "purchase_orders", rows, "00210", part_rows=3)  # an order a part
    store = Store(tmp_path / "ap.db")
    assert _run(store, tmp_path / "pull")["ok"]
    every = store.open_po_count()
    files[0].unlink()
    for dry in ((), ("--dry-run",)):
        code, out = _cli(str(tmp_path / "pull"), "--mode", "replace", *dry, db=tmp_path / "ap.db")
        assert code == 1 and "F4311_00210_P01.csv is missing" in out and "--yes" in out, out
        assert store.open_po_count() == every
    files[1].unlink()  # P03 alone
    code, out = _cli(str(tmp_path / "pull"), "--dry-run", db=tmp_path / "ap.db")
    assert code == 0 and "F4311_00210_P01.csv and F4311_00210_P02.csv are missing" in out, out
    files[2].rename(files[2].with_name("F4311_00210_2026-03.csv"))  # no part marker: a month's may start at 03
    code, out = _cli(str(tmp_path / "pull"), "--dry-run", db=tmp_path / "ap.db")
    assert code == 0 and "missing" not in out, out


def _kept(store: Store) -> tuple[list[tuple], list[tuple]]:
    """The voucher list's vouchers (key, total) and the past coding's (document, G/L date, its lines, their sum)."""
    with store._conn() as conn:
        listed = sorted(tuple(r) for r in conn.execute("SELECT erp_key, ROUND(total, 2) FROM erp_vouchers"))
        coded = sorted(tuple(r) for r in conn.execute(
            "SELECT v.document, v.gl_date, COUNT(*), ROUND(SUM(l.amount), 2) FROM journal_vouchers v "
            "JOIN journal_lines l ON l.voucher_id = v.id GROUP BY v.id"))  # fmt: skip
    return listed, coded


def test_a_voucher_cut_across_workbook_parts_is_read_whole_as_across_csv_parts(tmp_path, truth):
    """The voucher list and the G/L lines in parts of 60 rows (a voucher's rows cut across two parts where the count
    falls), each part a workbook, or every other part a workbook and the rest CSV: the parts are one table, as the
    same pull in CSV parts is. Before, each workbook was loaded on its own: a voucher's gross was its last part's pay
    items, a G/L document two half-vouchers (B-3225)."""
    import openpyxl

    rows = made.pull_rows(truth)
    store = Store(tmp_path / "csv.db")
    assert _run(store, made.pull_csvs(tmp_path / "csv", truth, part_rows=60) and tmp_path / "csv")["ok"]
    expected = _kept(store)
    assert all(expected)
    for every in (1, 2):
        folder = tmp_path / f"book{every}"
        made.pull_csvs(folder, truth, part_rows=60)
        for key in ("vouchers", "gl_lines"):
            for n, start in enumerate(range(0, len(rows[key]), 60)):
                path = folder / f"{made.PULL_TABLES[key]}_00210_P{n + 1:02d}.csv"
                if n % every:
                    continue
                book = openpyxl.Workbook()
                sheet = book.active
                sheet.append(made._titles(key))
                for row in rows[key][start : start + 60]:
                    sheet.append([cell[0] if isinstance(cell, tuple) else cell for cell in row])
                book.save(path.with_suffix(".xlsx"))
                path.unlink()
        assert len(list(folder.glob("F0411_*.xlsx"))) > 1 and len(list(folder.glob("F0911_*.xlsx"))) > 1
        loaded = Store(tmp_path / f"book{every}.db")
        result = _run(loaded, folder)
        assert result["ok"], result
        assert _kept(loaded) == expected, every
        assert result["tables"]["vouchers"]["read"] == len(rows["vouchers"])


def _gl_pull(folder: Path, rows: list[str]) -> Path:
    folder.mkdir()
    (folder / "F0911_a.csv").write_text(_TWO_DATES + "\n".join(rows) + "\n", encoding="utf-8")
    return folder


def _documents(store: Store) -> list[tuple]:
    with store._conn() as conn:
        return sorted(tuple(r) for r in conn.execute(
            "SELECT v.document, v.gl_date, ROUND(SUM(l.amount * (l.amount > 0)), 2) FROM journal_vouchers v "
            "JOIN journal_lines l ON l.voucher_id = v.id GROUP BY v.id"))  # fmt: skip


def test_a_document_on_a_date_a_pull_does_not_list_stays_and_one_read_the_other_way_round_is_kept_once(tmp_path):
    """A G/L date can't be changed in JD Edwards (J-66). A document read the other way round by a pull that can't
    tell its dates' order, its lines changed, was kept twice: it is kept once, on the date as read now (B-3229). A
    document a pull lists on another date than one it is kept on (a voucher deleted and keyed again under its number,
    or a pay item added later) keeps both: a pull of only the rows changed since says nothing of the date it does not
    list (J-71), so that date is never taken out, even between the pull's first and last date (B-3260)."""
    line = "{doc},ZP,00001,{day},{account},{amount},20001,RIDGEWAY"

    def voucher(doc, day, amount, account="1110.6300"):
        return [line.format(doc=doc, day=day, account=account, amount=amount),
                line.format(doc=doc, day=day, account="1000.4110", amount=f"-{amount}")]  # fmt: skip

    store = Store(tmp_path / "ap.db")
    first = [*voucher(6201, "2026-08-03", "214.60"), *voucher(6203, "2026-07-29", "75.25"),
             *voucher(6203, "2026-08-26", "19.80", "1110.6420"), *voucher(6202, "2026-08-14", "88.10")]  # fmt: skip
    assert _run(store, _gl_pull(tmp_path / "one", first))["ok"]
    # 6201 keyed again on 11 August; 6203's later pay item alone, its first date before this pull's first
    second = [*voucher(6202, "2026-08-01", "41.00"), *voucher(6201, "2026-08-11", "214.60"),
              *voucher(6203, "2026-08-26", "19.80", "1110.6420")]  # fmt: skip
    result = _run(store, _gl_pull(tmp_path / "two", second))
    assert result["ok"], result
    kept = [("6201", "2026-08-03", 214.6), ("6201", "2026-08-11", 214.6), ("6202", "2026-08-01", 41.0),
            ("6202", "2026-08-14", 88.1), ("6203", "2026-07-29", 75.25), ("6203", "2026-08-26", 19.8)]  # fmt: skip
    assert _documents(store) == kept, _documents(store)
    assert "taken out of the past coding" not in json.dumps(result), result
    # a date read day first by the pull that told it, then by one that can't tell, its lines changed: read day first
    # as the earlier pull showed (B-3273)
    store = Store(tmp_path / "swap.db")
    told = [*voucher(6301, "04/03/2026", "130.00"), *voucher(6302, "25/03/2026", "12.40")]
    first = _gl_pull(tmp_path / "three", told)
    assert _run(store, first)["ok"]
    assert ("6301", "2026-03-04", 130.0) in _documents(store)
    later = _gl_pull(tmp_path / "four", voucher(6301, "04/03/2026", "136.50"))
    assert _run(store, later)["ok"]
    assert [d for d in _documents(store) if d[0] == "6301"] == [("6301", "2026-03-04", 136.5)], _documents(store)
    # a database that kept no order (an older build's): the pull that can't tell reads month first, and the copy read
    # the other way round is kept once
    store = Store(tmp_path / "older.db")
    assert _run(store, first)["ok"]
    store.set_setting(jde_dates.KEPT, "{}")
    assert _run(store, later)["ok"]
    assert [d for d in _documents(store) if d[0] == "6301"] == [("6301", "2026-04-03", 136.5)], _documents(store)


def test_vouchers_the_list_leaves_out_are_counted_and_said_by_reason(tmp_path, truth):
    """A voucher list some of whose vouchers have no invoice number, and some rows no document number: `jde import`
    said every row was loaded and nothing of what it left out. Its rows left out are counted as skipped, in the JSON
    too, and said with their reason, as the page says them (B-3231)."""
    rows = made.pull_rows(truth)["vouchers"]
    titles = made._titles("vouchers")
    number, document = titles.index("Invoice Number"), titles.index("Document Number")
    documents = list(dict.fromkeys(str(row[document]) for row in rows))
    blank = set(documents[2:5])  # three vouchers with no invoice number
    gone = set(documents[9:11])  # two vouchers' rows with no document number
    spoiled = [[*r[:number], "", *r[number + 1 :]] if str(r[document]) in blank else list(r) for r in rows]
    spoiled = [[*r[:document], "", *r[document + 1 :]] if str(r[document]) in gone else r for r in spoiled]
    items = sum(1 for r in rows if str(r[document]) in blank)
    lost = sum(1 for r in rows if str(r[document]) in gone)
    made.write_pull(tmp_path / "pull", "vouchers", spoiled, "00210", part_rows=40)
    db = tmp_path / "ap.db"
    code, out = _cli(str(tmp_path / "pull"), "--json", "--chunk-rows", "15", db=db)
    said = json.loads(out)["tables"]["vouchers"]
    assert code == 0 and said["read"] == len(rows), said
    assert said["skipped"] == items + lost and said["imported"] == len(rows) - items - lost, said
    left = " ".join(said["warnings"])
    assert f"3 vouchers with no invoice number ({items} pay items)" in left, left
    assert f"{lost} rows with no document number" in left, left
    _code, text = _cli(str(tmp_path / "pull"), db=db)
    assert f"{len(rows) - items - lost:,} loaded" in text and "with no invoice number" in text, text


def test_receivers_with_no_receipt_say_nothing_was_loaded_and_nothing_else(tmp_path):
    """A receivers pull of voucher matches alone (match type 2) loaded by default: it said "nothing was loaded" and,
    in the same line, that its rows "were loaded before it stopped, and stay loaded". Only the rows kept as receipts
    count as loaded (B-3232)."""
    head = ("Match Type,Order Number,Or Ty,Order Co,Order Suffix,Line Number,Number of Lines,Receipt Document,"
            "Quantity Received,Amount Received,Receipt Date\n")  # fmt: skip
    (tmp_path / "one").mkdir()
    (tmp_path / "one" / "F43121_a.csv").write_text(head + "1,7310,ZB,00001,000,1.000,1,8810,4,182.40,2026-10-05\n",
                                                   encoding="utf-8")  # fmt: skip
    store = Store(tmp_path / "ap.db")
    assert _run(store, tmp_path / "one")["ok"] and _receipts(store) == 1
    (tmp_path / "two").mkdir()
    (tmp_path / "two" / "F43121_b.csv").write_text(head + "2,7310,ZB,00001,000,1.000,1,6620,4,182.40,2026-10-09\n"
                                                   "2,7311,ZB,00001,000,1.000,1,6621,2,57.10,2026-10-09\n",
                                                   encoding="utf-8")  # fmt: skip
    for chunk in (1, 5000):
        result = _run(store, tmp_path / "two", chunk_rows=chunk)
        said = result["tables"]["receivers"]
        assert result["ok"] and not said["warnings"] and "stay loaded" not in " ".join(said["said"]), said
        assert said["said"][0] == receipts.matched_only(2, receiving=True), said
        assert (said["imported"], said["skipped"]) == (0, 2) and _receipts(store) == 1


def test_a_receivers_pull_of_voucher_matches_alone_is_a_table_with_nothing_to_load(tmp_path):
    """A company matching vouchers to PO lines without receipts pulls F43121 with rows of match types 2 and 3 only
    (number of lines 0, no receipt date): ``jde import``, its dry run and a replace say what the file is and that no
    receipt is needed, as a normal outcome: exit 0, the JSON of a table with nothing loaded, the receipts kept as they
    were (a replace empties nothing, B-3297)."""
    head = ("Match Type,Order Number,Or Ty,Order Co,Order Suffix,Line Number,Number of Lines,Receipt Document,"
            "Quantity Received,Amount Received,Receipt Date,Date Updated\n")  # fmt: skip
    (tmp_path / "kept").mkdir()
    (tmp_path / "kept" / "F43121_a.csv").write_text(head + "1,7420,ZB,00001,000,1.000,1,8840,3,96.30,10/15/2026,"
                                                    "10/15/2026\n", encoding="utf-8")  # fmt: skip
    db = tmp_path / "ap.db"
    (tmp_path / "pull").mkdir()
    (tmp_path / "pull" / "F43121_b.csv").write_text(
        head + "2,7420,ZB,00001,000,1.000,0,5531,3,96.30,,10/16/2026\n2,7421,ZB,00001,000,2.000,0,5531,1,410.00,,"
        "10/16/2026\n3,7421,ZB,00001,000,1.000,0,5502,4,62.00,,10/19/2026\n", encoding="utf-8")  # fmt: skip
    for args in ((), ("--dry-run",)):  # (no receipt ever kept: JD Edwards here matches without receipts)
        code, out = _cli(str(tmp_path / "pull"), *args, db=db)
        assert code == 0 and receipts.matched_only(3, loaded=not args) in out and _receipts(Store(db)) == 0, out
    assert _run(Store(db), tmp_path / "kept")["ok"] and _receipts(Store(db)) == 1
    for mode in ("upsert", "replace"):
        code, out = _cli(str(tmp_path / "pull"), "--mode", mode, "--json", db=db)
        shown = json.loads(out)["tables"]["receivers"]
        assert code == 0 and json.loads(out)["ok"], out
        assert (shown["read"], shown["imported"], shown["skipped"], shown["warnings"]) == (3, 0, 3, []), shown
        assert _receipts(Store(db)) == 1
    code, out = _cli(str(tmp_path / "pull"), db=db)
    assert code == 0 and "receivers: 1 file, 3 rows read, 0 loaded." in out, out
    assert receipts.matched_only(3, receiving=True) in out, out  # (a receipt kept: no advice to match without them)
    code, out = _cli(str(tmp_path / "pull"), "--dry-run", db=db)
    assert code == 0 and "would be loaded" in out and receipts.matched_only(3, False, True) in out, out
    import openpyxl  # (the same rows as a workbook's sheet, as Load all loads it)

    book = openpyxl.Workbook()
    for line in (tmp_path / "pull" / "F43121_b.csv").read_text(encoding="utf-8").splitlines():
        book.active.append(line.split(","))
    (tmp_path / "book").mkdir()
    book.save(tmp_path / "book" / "F43121.xlsx")
    result = _run(Store(db), tmp_path / "book", mode="replace")
    assert result["ok"] and result["tables"]["receivers"]["said"][:1] == [receipts.matched_only(3, receiving=True)]
    assert _receipts(Store(db)) == 1
    (said,) = jde_loads._load_sheet(Store(db), "receivers", (tmp_path / "book" / "F43121.xlsx").read_bytes(),
                                    "F43121.xlsx", jde_loads.survey((tmp_path / "book" / "F43121.xlsx").read_bytes(),
                                                                    "F43121.xlsx")["sheets"][0], "test")  # fmt: skip
    assert said == receipts.matched_only(3, receiving=True)


def test_tax_rates_without_their_decimal_point_are_said_by_the_dry_run_and_the_load(tmp_path):
    """A pull of F4008 writing each rate as the table keeps it (5000 for 5%, J-67): ``jde import``'s dry run says the
    rates will be read with three decimals, and its load says they were and keeps 5% (B-3224)."""
    from ap_coder.erp import jde_settings

    folder = tmp_path / "pull"
    folder.mkdir()
    (folder / "F4008.csv").write_text("TATXA1,TATXR1,TAEFTJ,TAEFDJ\nZGST,5000,0,0\nZONH,13000,0,0\n", encoding="utf-8")
    store = Store(tmp_path / "ap.db")
    dry = jde_import.report_lines(_run(store, folder, dry_run=True), dry_run=True)
    assert any(jde_settings.RAW_RATES in line for line in dry) and not store.get_setting(jde_settings.TAX_AREAS_SETTING)
    done = jde_import.report_lines(_run(store, folder))
    assert any(jde_settings.RAW_RATES in line for line in done), done
    assert json.loads(store.get_setting(jde_settings.TAX_AREAS_SETTING))["ZONH"]["eras"][0]["rate"] == 13.0


def test_line_numbers_without_their_decimal_point_are_read_whole_across_chunks_and_said_by_the_dry_run(tmp_path):
    """A pull of F4311 and F43121 writing each line number as the table keeps it (1000 for line 1.000, J-69): the dry
    run says they will be read as JD Edwards shows them, and the receipts, loaded a few rows at a time, are read so
    in every chunk, whatever lines a chunk holds (B-3227)."""
    from ap_coder.coding import po

    folder = tmp_path / "pull"
    folder.mkdir()
    (folder / "F4311.csv").write_text(
        "PDDOCO,PDDCTO,PDKCOO,PDLNID,PDDSC1,PDUORG,PDPRRC,PDAEXP,PDAOPN\n"
        "6610,OP,00001,1000,FENCE POSTS,12,18.40,220.80,220.80\n6610,OP,00001,2000,GATE HINGES,3,7.15,21.45,21.45\n",
        encoding="utf-8")  # fmt: skip
    (folder / "F43121.csv").write_text(
        "PRMATC,PRDOCO,PRDCTO,PRKCOO,PRSFXO,PRLNID,PRNLIN,PRDOC,PRDCT,PRKCO,PRUREC,PRAREC\n"
        "1,6610,OP,00001,000,1000,1,8801,OV,00001,12,220.80\n1,6610,OP,00001,000,2000,1,8802,OV,00001,3,21.45\n",
        encoding="utf-8")  # fmt: skip
    store = Store(tmp_path / "ap.db")
    dry = _run(store, folder, dry_run=True)
    for table in ("pos", "receivers"):
        assert po.RAW_LINES in dry["tables"][table]["said"], dry["tables"][table]
    done = _run(store, folder, chunk_rows=1)
    assert done["ok"] and po.RAW_LINES in done["tables"]["receivers"]["said"], done
    assert po.RAW_LINES in done["tables"]["pos"]["said"]
    order = store.purchase_order("00001-OP-6610")
    assert sorted(li["erp_line"] for li in order["lines"]) == ["1.000", "2.000"]
    assert store.receipts_of(order) == {("", "1.000"): (12.0, 220.8), ("", "2.000"): (3.0, 21.45)}


def test_amounts_without_their_decimal_point_are_warned_on_by_the_dry_run_and_the_load_never_changed(tmp_path):
    """A voucher list pulled straight from F0411 (gross 1,234.56 written 123456, J-67) gives no proof of it, but 60
    gross amounts and not one with cents do: the dry run and the load, a chunk at a time, say so once, and every gross
    is kept as written (B-3233)."""
    from ap_coder.erp import jde_raw

    folder = tmp_path / "pull"
    folder.mkdir()
    rows = "".join(f"00001,PV,{81000 + n},001,10023,MADE-UP PAVING,Q-{n},{40000 + 917 * n},2026-11-{1 + n % 28:02d}\n"
                   for n in range(60))  # fmt: skip
    (folder / "F0411.csv").write_text("RPKCO,RPDCT,RPDOC,RPSFX,RPAN8,RPALPH,RPVINV,RPAG,RPDGJ\n" + rows,
                                      encoding="utf-8")  # fmt: skip
    store = Store(tmp_path / "ap.db")
    dry = _run(store, folder, dry_run=True)
    assert dry["tables"]["vouchers"]["said"].count(jde_raw.RAW_AMOUNTS) == 1, dry["tables"]["vouchers"]
    done = _run(store, folder, chunk_rows=7)
    assert done["ok"] and done["tables"]["vouchers"]["said"].count(jde_raw.RAW_AMOUNTS) == 1, done
    assert store.erp_register_count() == 60


_PAY_ITEMS = "RPKCO,RPDCT,RPDOC,RPSFX,RPSFXE,RPAN8,RPALPH,RPVINV,RPAG,RPDGJ,RPVOD\n"


def _items_pull(folder: Path, rows: list[str], header: str = _PAY_ITEMS) -> Path:
    folder.mkdir()
    (folder / "F0411_a.csv").write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return folder


def _grosses(store: Store) -> dict[str, float]:
    with store._conn() as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT erp_key, total FROM erp_vouchers ORDER BY erp_key")}


def test_a_pull_of_only_the_pay_items_changed_since_merges_them_into_the_vouchers_kept(tmp_path):
    """A refresh pulled by Date Updated holds only the rows that changed (J-71): one pay item of a voucher of three
    (paid, J-72), one pay item of another voided alone. Each voucher kept took the gross of the pay items the pull
    listed: 1,000.25 became 412.50, and the void of one pay item took its whole voucher off. Kept by pay item now
    (F0411's key, J-29), a voucher's gross is the sum of its pay items kept, a void of one pay item takes that pay item
    out, a voucher voided whole leaves; the load says the vouchers whose gross it changed, and the same pull again
    changes nothing (B-3257)."""
    row = "00001,ZP,{doc},{item},{ext},20001,RIDGEWAY SUPPLY,{invoice},{gross},2026-10-{day},{void}"

    def item(doc, number, gross, invoice, day="06", ext=0, void=""):
        return row.format(doc=doc, item=number, ext=ext, invoice=invoice, gross=gross, day=day, void=void)

    whole = [item(7401, "001", "412.50", "RW-88"), item(7401, "002", "412.50", "RW-88"),
             item(7401, "003", "175.25", "RW-88"), item(7402, "001", "60.00", "RW-91", "09"),
             item(7402, "002", "15.10", "RW-91", "09"), item(7403, "001", "250.00", "RW-95", "13")]  # fmt: skip
    store = Store(tmp_path / "ap.db")
    assert _run(store, _items_pull(tmp_path / "whole", whole))["ok"]
    assert _grosses(store) == {"00001-ZP-7401": 1000.25, "00001-ZP-7402": 75.10, "00001-ZP-7403": 250.00}
    delta = [item(7401, "002", "412.50", "RW-88"), item(7402, "002", "0.00", "RW-91", "09", void="V"),
             item(7403, "001", "0.00", "RW-95", "13", void="V"), item(7404, "001", "99.99", "RW-97", "20")]  # fmt: skip
    result = _run(store, _items_pull(tmp_path / "delta", delta))
    assert result["ok"], result
    final = {"00001-ZP-7401": 1000.25, "00001-ZP-7402": 60.00, "00001-ZP-7404": 99.99}
    assert _grosses(store) == final
    assert store.in_erp("RIDGEWAY SUPPLY", "RW-88", 1000.25) and not store.in_erp("RIDGEWAY SUPPLY", "RW-95", 250.0)
    said = " ".join(result["tables"]["vouchers"]["said"])
    assert "1 voucher kept before changed its gross: 7402." in said, said
    assert result["tables"]["vouchers"]["changed"] == {"vouchers": 1, "first": ["7402"]}
    other = tmp_path / "other.db"
    assert _run(Store(other), tmp_path / "whole")["ok"]
    code, out = _cli(str(tmp_path / "delta"), "--json", db=other)
    assert code == 0 and json.loads(out)["tables"]["vouchers"]["changed"] == {"vouchers": 1, "first": ["7402"]}
    again = _run(store, tmp_path / "delta")
    assert again["ok"] and _grosses(store) == final
    assert "changed its gross" not in " ".join(again["tables"]["vouchers"]["said"]), again
    # a whole pull of the same final state keeps the same register
    fresh = Store(tmp_path / "fresh.db")
    final_rows = [item(7401, "001", "412.50", "RW-88"), item(7401, "002", "412.50", "RW-88"),
                  item(7401, "003", "175.25", "RW-88"), item(7402, "001", "60.00", "RW-91", "09"),
                  item(7402, "002", "0.00", "RW-91", "09", void="V"), item(7404, "001", "99.99", "RW-97",
                                                                            "20")]  # fmt: skip
    assert _run(fresh, _items_pull(tmp_path / "final", final_rows))["ok"] and _grosses(fresh) == final

    def bills(kept: Store) -> list[tuple]:
        return sorted((b["invoice_number"], b["total"], b["copies"]) for b in kept.erp_register())

    assert bills(fresh) == bills(store)


def test_a_refresh_of_some_pay_items_of_a_voucher_the_sync_kept_whole_says_so_and_the_duplicate_check_still_finds_it(
    tmp_path,
):
    """The JD Edwards API's sync keeps a voucher whole, with no pay item (830.40); a refresh pulled by Date Updated
    holds one of its pay items (215.15). With no rows kept to merge into, the voucher takes the refresh's gross until
    a whole pull, which AP Coder cannot tell from a voucher whose gross changed. The duplicate check still finds the
    invoice keyed again at the sync's gross (a bill is found by supplier, number and sign), and the load now says how
    many such vouchers it met and that a whole voucher list settles them; a later refresh, merged into the rows now
    kept, and a whole pull say nothing of it (B-3416)."""
    row = "00001,ZP,7601,{item},0,20001,RIDGEWAY SUPPLY,RW-60,{gross},2026-10-08,"
    store = Store(tmp_path / "ap.db")
    synced = {"key": "00001-ZP-7601", "vendor_name": "RIDGEWAY SUPPLY", "an8": "20001", "invoice_number": "RW-60",
              "invoice_date": "2026-10-08", "total": 830.40}  # fmt: skip
    store.import_jde_vouchers([synced], seen=1)
    result = _run(store, _items_pull(tmp_path / "delta", [row.format(item="002", gross="215.15")]))
    assert result["ok"] and _grosses(store) == {"00001-ZP-7601": 215.15}, result
    assert [r["total"] for r in store.in_erp("RIDGEWAY SUPPLY", "RW-60", 830.40)] == [215.15]
    said = " ".join(result["tables"]["vouchers"]["said"])
    assert "1 voucher kept whole before, with no pay items" in said and "whole voucher list" in said, said
    again = _run(store, _items_pull(tmp_path / "again", [row.format(item="002", gross="215.20")]))
    assert again["ok"] and "kept whole before" not in " ".join(again["tables"]["vouchers"]["said"]), again
    whole = [row.format(item="001", gross="615.25"), row.format(item="002", gross="215.20")]
    result = _run(store, _items_pull(tmp_path / "whole", whole))
    assert result["ok"] and _grosses(store) == {"00001-ZP-7601": 830.45}
    assert "kept whole before" not in " ".join(result["tables"]["vouchers"]["said"]), result


def test_a_refresh_of_one_voided_pay_item_of_a_voucher_the_sync_kept_whole_leaves_it_as_the_sync_kept_it(tmp_path):
    """The JD Edwards sync keeps a voucher whole (431.60 + 128.95 + 52.25 = 612.80); a refresh pulled by Date Updated
    holds only pay item 002, voided. With no rows kept to merge into, the voucher read as voided and the load took it
    off the register, saying a voucher was voided, while its two other pay items are alive in JD Edwards: the
    duplicate check stopped finding the invoice. It is now left as the sync kept it, counted and said (a whole voucher
    list settles it), in --json too; so after a whole pull and a sync at another gross. A whole list that replaces
    the register still takes off a voucher voided whole (B-3458)."""
    row = "00001,ZP,7720,{item},0,20001,RIDGEWAY SUPPLY,RW-72,{gross},2026-10-14,{void}"
    whole = [row.format(item="001", gross="431.60", void=""), row.format(item="002", gross="128.95", void=""),
             row.format(item="003", gross="52.25", void="")]  # fmt: skip
    voided = [row.format(item="002", gross="0.00", void="V")]
    synced = {"key": "00001-ZP-7720", "vendor_name": "RIDGEWAY SUPPLY", "an8": "20001", "invoice_number": "RW-72",
              "invoice_date": "2026-10-14", "total": 612.80}  # fmt: skip
    db = tmp_path / "ap.db"
    store = Store(db)
    store.import_jde_vouchers([synced], seen=1)
    code, out = _cli(str(_items_pull(tmp_path / "delta", voided)), "--json", db=db)
    said = json.loads(out)["tables"]["vouchers"]
    assert code == 0 and _grosses(store) == {"00001-ZP-7720": 612.80}, said
    assert [r["total"] for r in store.in_erp("RIDGEWAY SUPPLY", "RW-72", 612.80)] == [612.80]
    text = " ".join(said["said"])
    assert "taken off (voided)" not in text and "1 voucher kept whole before, with no pay items" in text, text
    assert "left as kept, not taken off" in text and "whole voucher list" in text, text
    assert said["changed"]["kept_whole_left"] == 1, said

    other = Store(tmp_path / "other.db")
    assert _run(other, _items_pull(tmp_path / "whole", whole))["ok"]
    other.import_jde_vouchers([{**synced, "total": 560.55}], seen=2)  # (changed in JD Edwards: the rows kept go)
    result = _run(other, _items_pull(tmp_path / "again", voided))
    assert result["ok"] and _grosses(other) == {"00001-ZP-7720": 560.55}, result
    assert [r["total"] for r in other.in_erp("RIDGEWAY SUPPLY", "RW-72", 612.80)] == [560.55]
    assert "left as kept, not taken off" in " ".join(result["tables"]["vouchers"]["said"]), result

    gone = [row.format(item=n, gross="0.00", void="V") for n in ("001", "002", "003")]
    kept = ["00001,ZP,7721,001,0,20001,RIDGEWAY SUPPLY,RW-73,18.40,2026-10-14,"]
    result = _run(other, _items_pull(tmp_path / "replaced", gone + kept), mode="replace", yes=True)
    assert result["ok"] and _grosses(other) == {"00001-ZP-7721": 18.40}, result


def test_a_voucher_the_sync_kept_whole_left_as_kept_is_said_to_be_settled_by_replace_or_the_sync(tmp_path):
    """A voucher the JD Edwards sync kept whole, met by a pull merged into what is kept that lists all its pay items
    voided, is left as kept (B-3458): a merged pull can't tell a whole voucher from the rows changed since. The load
    said it stayed "until a whole voucher list is loaded", which had just been done; it now names what settles it:
    the sync reading it again, or a whole voucher list loaded with Replace, which takes it off (B-3470)."""
    row = "00001,ZP,7730,{item},0,20001,RIDGEWAY SUPPLY,RW-81,0.00,2026-10-20,V"
    synced = {"key": "00001-ZP-7730", "vendor_name": "RIDGEWAY SUPPLY", "an8": "20001", "invoice_number": "RW-81",
              "invoice_date": "2026-10-20", "total": 274.35}  # fmt: skip
    store = Store(tmp_path / "ap.db")
    store.import_jde_vouchers([synced], seen=1)
    voided = [row.format(item=n) for n in ("001", "002")]
    result = _run(store, _items_pull(tmp_path / "pull", voided))
    text = " ".join(result["tables"]["vouchers"]["said"])
    assert result["ok"] and _grosses(store) == {"00001-ZP-7730": 274.35}, result
    assert "left as kept, not taken off" in text and "until a whole voucher list is loaded" not in text, text
    assert "the JD Edwards sync reads it again or a whole voucher list is loaded with Replace" in text, text

    kept = ["00001,ZP,7731,001,0,20001,RIDGEWAY SUPPLY,RW-82,41.70,2026-10-20,"]
    result = _run(store, _items_pull(tmp_path / "replaced", voided + kept), mode="replace", yes=True)
    assert result["ok"] and _grosses(store) == {"00001-ZP-7731": 41.70}, result


def test_a_voucher_list_with_no_pay_item_extension_replaces_and_says_the_grosses_it_changed(tmp_path):
    """Without the pay item extension (F0411 SFXE) a pay item's own row can't be told from a row adjusting it, so a
    pull can't be merged into what is kept: each voucher it lists is replaced as before, and the load says how many
    vouchers kept before changed their gross, naming them (B-3257)."""
    header = "RPKCO,RPDCT,RPDOC,RPSFX,RPAN8,RPALPH,RPVINV,RPAG,RPDGJ\n"
    row = "00001,ZP,{doc},{item},20001,RIDGEWAY SUPPLY,RW-{doc},{gross},2026-10-06"
    store = Store(tmp_path / "ap.db")
    whole = [row.format(doc=7501, item="001", gross="40.00"), row.format(doc=7501, item="002", gross="2.75")]
    assert _run(store, _items_pull(tmp_path / "whole", whole, header))["ok"]
    result = _run(store, _items_pull(tmp_path / "delta", [row.format(doc=7501, item="002", gross="2.75")], header))
    assert result["ok"] and _grosses(store) == {"00001-ZP-7501": 2.75}
    said = " ".join(result["tables"]["vouchers"]["said"])
    assert "1 voucher kept before changed its gross: 7501." in said, said


_NUMBERED = ("Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number,"
             "Supplier Name\n")  # fmt: skip


def _numbered_pull(folder: Path, rows: list[str], header: str = _NUMBERED) -> Path:
    folder.mkdir()
    (folder / "F0911_a.csv").write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return folder


def _coding(store: Store) -> list[tuple]:
    """The past coding kept, document by document: its G/L date, supplier, gross, whether it balances, its lines."""
    return sorted((v["gl_date"], v["supplier_number"], v["gross"], v["balanced"], v["coding_lines"],
                   sorted((li["account"], li["amount"], li["remark"], li["kind"]) for li in v["lines"]))
                  for v in store.journal_vouchers())  # fmt: skip


def test_a_pull_of_only_the_lines_changed_since_merges_them_into_the_documents_kept(tmp_path):
    """A refresh pulled by Date Updated holds only the G/L lines that changed (J-71): one line of a document of four.
    The document kept was replaced by that one line, its three others lost from the learning. With the line number
    (F0911's key beside the document and its G/L date: JELN, EXTL, J-29), the lines listed take the place of those
    kept of their number and the others stay: the past coding is what a whole pull of the same final state keeps, the
    load says the documents whose lines it changed, and the same lines again change nothing (B-3259)."""
    line = "{doc},ZP,00001,2026-09-14,{n},{account},{amount},{remark},20001,RIDGEWAY SUPPLY"

    def doc(number, *lines):
        return [line.format(doc=number, n=n, account=a, amount=amount, remark=remark)
                for n, (a, amount, remark) in enumerate(lines, 1)]  # fmt: skip

    first = [("1110.6300", "300.00", "shop rags"), ("1110.6420", "120.40", "safety vests"),
             ("1110.6300", "45.15", "gloves"), ("1000.4110", "-465.55", "")]  # fmt: skip
    other = [("1110.6510", "88.00", "propane"), ("1000.4110", "-88.00", "")]
    store = Store(tmp_path / "ap.db")
    assert _run(store, _numbered_pull(tmp_path / "whole", [*doc(6401, *first), *doc(6402, *other)]))["ok"]
    # (its supplier number is on the document's other lines only)
    changed = line.format(doc=6401, n=2, account="1110.6420", amount="120.40", remark="hi-vis vests")
    changed = changed.replace(",20001,RIDGEWAY SUPPLY", ",,")
    result = _run(store, _numbered_pull(tmp_path / "delta", [changed]))
    assert result["ok"], result
    final = [first[0], ("1110.6420", "120.40", "hi-vis vests"), *first[2:]]
    fresh = Store(tmp_path / "fresh.db")
    assert _run(fresh, _numbered_pull(tmp_path / "final", [*doc(6401, *final), *doc(6402, *other)]))["ok"]
    assert _coding(store) == _coding(fresh), _coding(store)
    assert result["tables"]["journal"]["changed"] == {"documents": 1, "first": ["6401"]}, result
    assert "1 document kept before changed its lines: 6401." in result["tables"]["journal"]["said"], result
    copy = tmp_path / "delta again"
    copy.mkdir()
    (copy / "F0911_b.csv").write_text(
        _NUMBERED + changed + "\r\n", encoding="utf-8", newline=""
    )  # (another file, same lines)
    again = _run(store, copy)
    assert again["ok"] and _coding(store) == _coding(fresh) and "changed" not in again["tables"]["journal"], again
    assert len(store.journal_vouchers()) == 2


def test_a_document_kept_without_its_line_numbers_takes_them_from_a_pull_of_the_same_lines(tmp_path):
    """A document an older AP Coder kept has no line numbers (``journal_lines.line_number`` blank). A later pull of
    the same lines with the line number column was taken as the same voucher and not stored again, so the numbers
    never came in and every pull of only some of its lines after it was kept out, the load saying to add the line
    number the pull had. The same lines with their numbers now take the place of the copy kept, said as no change,
    and the next pull of one changed line is merged into them (B-3266)."""
    line = "{doc},ZP,00001,2026-10-05,{n},{account},{amount},{remark},20001,RIDGEWAY SUPPLY"
    lines = [("1110.6300", "61.25", "drill bits"), ("1110.6420", "18.40", "ear plugs"),
             ("1000.4110", "-79.65", "")]  # fmt: skip
    whole = [line.format(doc=6701, n=n, account=a, amount=amount, remark=remark)
             for n, (a, amount, remark) in enumerate(lines, 1)]  # fmt: skip
    store = Store(tmp_path / "ap.db")
    assert _run(store, _numbered_pull(tmp_path / "whole", whole))["ok"]
    with store._conn() as conn:  # (as an older AP Coder kept it: no line numbers)
        conn.execute("UPDATE journal_lines SET line_number = '', line_ext = ''")
    other = [line.format(doc=6702, n=1, account="1110.6510", amount="33.00", remark="propane"),
             line.format(doc=6702, n=2, account="1000.4110", amount="-33.00", remark="")]  # fmt: skip
    again = _run(store, _numbered_pull(tmp_path / "again", [*whole, *other]))  # (a later pull, the same lines)
    assert again["ok"] and "changed" not in again["tables"]["journal"], again
    with store._conn() as conn:
        numbers = conn.execute("SELECT l.line_number FROM journal_lines l JOIN journal_vouchers v ON v.id = "
                               "l.voucher_id WHERE v.document = '6701'").fetchall()  # fmt: skip
    assert sorted(r[0] for r in numbers) == ["1", "2", "3"]
    changed = line.format(doc=6701, n=2, account="1110.6420", amount="18.40", remark="foam ear plugs")
    result = _run(store, _numbered_pull(tmp_path / "delta", [changed]))
    assert result["ok"] and result["tables"]["journal"]["changed"] == {"documents": 1, "first": ["6701"]}, result
    assert sorted(li["remark"] for v in store.journal_vouchers() if v["gross"] == 79.65 for li in v["lines"]) == [
        "", "drill bits", "foam ear plugs"]  # fmt: skip


def test_without_the_line_number_a_document_is_never_replaced_by_fewer_lines_that_do_not_balance(tmp_path):
    """A pull with no line number column can't tell which lines of a document it holds: a copy with fewer lines than
    the document kept that does not balance (one line changed since) is kept out and the document kept as it was, the
    load saying how many; a whole copy that balances still replaces it (B-3259)."""
    line = "{doc},ZP,00001,2026-09-14,{account},{amount},20001,RIDGEWAY SUPPLY"
    header = "Document Number,Doc Type,Doc Co,G/L Date,Account Number,Amount,Supplier Number,Supplier Name\n"
    whole = [line.format(doc=6501, account="1110.6300", amount="72.80"),
             line.format(doc=6501, account="1110.6420", amount="19.95"),
             line.format(doc=6501, account="1000.4110", amount="-92.75")]  # fmt: skip
    store = Store(tmp_path / "ap.db")
    assert _run(store, _numbered_pull(tmp_path / "whole", whole, header))["ok"]
    kept = _coding(store)
    result = _run(store, _numbered_pull(tmp_path / "delta", [line.format(doc=6501, account="1110.6420",
                                                                         amount="21.95")], header))  # fmt: skip
    assert result["ok"] and _coding(store) == kept, _coding(store)
    said = " ".join(result["tables"]["journal"]["said"])
    assert "1 document kept before was kept as it was" in said, said
    fixed = [whole[0], line.format(doc=6501, account="1110.6420", amount="21.95"),
             line.format(doc=6501, account="1000.4110", amount="-94.75")]  # fmt: skip
    assert _run(store, _numbered_pull(tmp_path / "again", fixed, header))["ok"]
    assert [v["gross"] for v in store.journal_vouchers()] == [94.75]


def test_a_pull_of_the_rows_changed_since_never_takes_out_a_documents_lines_on_a_date_it_is_silent_about(tmp_path):
    """A pull by Date Updated is not whole between its first and last G/L date (J-71): a changed line of a document on
    one date says nothing of the same document's lines on another date inside that range, which JD Edwards never
    moved (a G/L date can't be changed, J-66). Those lines were taken out of the past coding as no longer there
    (B-3229); a pull now takes a document's date out only for the same rows read the other way
    round (B-3187, B-3260)."""
    line = "{doc},ZP,00001,{day},{n},{account},{amount},{remark},20001,RIDGEWAY SUPPLY"

    def doc(number, day, *lines):
        return [line.format(doc=number, day=day, n=n, account=a, amount=amount, remark=remark)
                for n, (a, amount, remark) in enumerate(lines, 1)]  # fmt: skip

    later = [("1110.6420", "33.60", "boots"), ("1000.4110", "-33.60", "")]
    whole = [*doc(6602, "2026-08-02", ("1110.6510", "41.00", "propane"), ("1000.4110", "-41.00", "")),
             *doc(6601, "2026-08-04", ("1110.6300", "214.60", "rags"), ("1000.4110", "-214.60", "")),
             *doc(6601, "2026-08-19", *later),
             *doc(6603, "2026-08-27", ("1110.6300", "19.80", "gloves"), ("1000.4110", "-19.80", ""))]  # fmt: skip
    store = Store(tmp_path / "ap.db")
    assert _run(store, _numbered_pull(tmp_path / "whole", whole))["ok"]
    delta = [line.format(doc=6602, day="2026-08-02", n=1, account="1110.6510", amount="41.00", remark="propane tank"),
             line.format(doc=6601, day="2026-08-19", n=1, account="1110.6420", amount="33.60", remark="safety boots"),
             line.format(doc=6603, day="2026-08-27", n=1, account="1110.6300", amount="19.80",
                         remark="work gloves")]  # fmt: skip
    result = _run(store, _numbered_pull(tmp_path / "delta", delta))
    assert result["ok"], result
    kept = [("6601", "2026-08-04", 214.6), ("6601", "2026-08-19", 33.6), ("6602", "2026-08-02", 41.0),
            ("6603", "2026-08-27", 19.8)]  # fmt: skip
    assert _documents(store) == kept, _documents(store)
    assert "no longer there" not in json.dumps(result), result


def test_a_refresh_that_cannot_tell_its_dates_order_merges_a_line_into_a_document_an_older_build_read_the_other_way(
    tmp_path,
):
    """A database an older build kept no order of dates in: a whole pull read day first (21/05/2026 told it) keeps a
    document of 06/05/2026 on 6 May; a refresh of one changed line of it, whose dates tell nothing, reads month first,
    as before, so the document's date the other way round. That copy is the document kept, read by its file the other
    way: the line is merged into it, as before (B-3259). It was stored beside it as another voucher and the copy kept
    then taken out as read the other way round, so the document lost every line the refresh did not hold (B-3344)."""
    line = "{doc},ZP,00001,{day},{n},{account},{amount},{remark},20001,RIDGEWAY SUPPLY"
    whole = [line.format(doc=6411, day="06/05/2026", n=1, account="1110.6300", amount="128.40", remark="tarps"),
             line.format(doc=6411, day="06/05/2026", n=2, account="1110.6420", amount="57.25", remark="rope"),
             line.format(doc=6411, day="06/05/2026", n=3, account="1000.4110", amount="-185.65", remark=""),
             line.format(doc=6412, day="21/05/2026", n=1, account="1110.6510", amount="16.90", remark="fuses"),
             line.format(doc=6412, day="21/05/2026", n=2, account="1000.4110", amount="-16.90", remark="")]  # fmt: skip
    store = Store(tmp_path / "ap.db")
    assert _run(store, _numbered_pull(tmp_path / "whole", whole))["ok"]
    store.set_setting(jde_dates.KEPT, "{}")  # (an older build kept no order)
    changed = line.format(doc=6411, day="06/05/2026", n=2, account="1110.6430", amount="57.25", remark="nylon rope")
    result = _run(store, _numbered_pull(tmp_path / "refresh", [changed]))
    assert result["ok"], result
    kept = [(v["gl_date"], [(li["account"], li["amount"]) for li in v["lines"]])
            for v in store.journal_vouchers(supplier_number="20001")
            if all(li["account"] != "1110.6510" for li in v["lines"])]  # fmt: skip
    assert [lines for _day, lines in kept] == [[("1110.6300", 128.40), ("1110.6430", 57.25),
                                                ("1000.4110", -185.65)]], kept  # fmt: skip


def test_a_refresh_that_cannot_tell_its_dates_order_keeps_a_reversal_read_the_same_way_on_the_swapped_date(tmp_path):
    """A database an older build kept no order of dates in: a whole pull read month first (05/22/2026 told it) keeps a
    document of 05/03/2026 on 3 May and its void's reversal of 03/05/2026 on 5 March, both read month first. A
    refresh of one changed line of the voucher, whose dates tell nothing, reads month first too. The reversal on 5
    March was taken out as the same rows read the other way round (B-3229), though its file read its date the same
    way as the refresh: it is another entry, and stays, as a refresh's merge already keeps it apart (B-3412)."""
    line = "{doc},ZP,00001,{day},{n},{account},{amount},{remark},20001,RIDGEWAY SUPPLY"
    whole = [line.format(doc=7140, day="05/03/2026", n=1, account="1110.6300", amount="263.15", remark="hose"),
             line.format(doc=7140, day="05/03/2026", n=2, account="1000.4110", amount="-263.15", remark=""),
             line.format(doc=7140, day="03/05/2026", n=1, account="1110.6300", amount="-263.15", remark="reversal"),
             line.format(doc=7140, day="03/05/2026", n=2, account="1000.4110", amount="263.15", remark=""),
             line.format(doc=7141, day="05/22/2026", n=1, account="1110.6510", amount="48.70", remark="clamps"),
             line.format(doc=7141, day="05/22/2026", n=2, account="1000.4110", amount="-48.70", remark="")]  # fmt: skip
    store = Store(tmp_path / "ap.db")
    assert _run(store, _numbered_pull(tmp_path / "whole", whole))["ok"]
    store.set_setting(jde_dates.KEPT, "{}")  # (an older build kept no order)
    changed = line.format(doc=7140, day="05/03/2026", n=1, account="1110.6300", amount="263.15", remark="fire hose")
    result = _run(store, _numbered_pull(tmp_path / "refresh", [changed]))
    assert result["ok"], result
    kept = sorted((v["gl_date"], [li["remark"] for li in v["lines"]]) for v in store.journal_vouchers()
                  if v["gl_date"] != "2026-05-22")  # fmt: skip
    assert kept == [("2026-03-05", ["reversal", ""]), ("2026-05-03", ["fire hose", ""])], kept
    assert "taken out of the past coding" not in json.dumps(result), result


def test_files_numbered_without_a_part_marker_are_not_checked_for_a_gap(tmp_path, truth):
    """A purchase order pull in files numbered by month or by company with no part marker ('2026 01' and '2026 03',
    'co 1' and 'co 3'): their numbers need not run one after another, so nothing is said missing and a replace of them
    needs no --yes. Before, any trailing number below 1000 was taken for a part's (B-3249)."""
    lines = made.open_po_lines(truth)
    lines = [li for li in lines if [x.order for x in lines].index(li.order) + 3 > lines.index(li)]  # 3 lines an order
    rows = made.pull_rows(truth, lines)["purchase_orders"]
    files = made.write_pull(tmp_path / "pull", "purchase_orders", rows, "00210", part_rows=3)
    store = Store(tmp_path / "ap.db")
    assert _run(store, tmp_path / "pull")["ok"]
    for names in (("F4311 2026 01.csv", "F4311 2026 04.csv"), ("F4311 co 1.csv", "F4311 co 3.csv")):
        files = [f.rename(f.with_name(name)) for f, name in zip(files, names, strict=False)]
        for extra in sorted((tmp_path / "pull").iterdir()):
            if extra not in files:
                extra.unlink()
        code, out = _cli(str(tmp_path / "pull"), "--mode", "replace", db=tmp_path / "ap.db")
        assert code == 0 and "missing" not in out, out


def test_a_g_l_line_s_kind_is_the_same_whatever_the_chunk_size(tmp_path, truth, monkeypatch):
    """The made-up company's G/L lines, its payable lines left out, loaded in chunks of 7 rows and of 5,000: the tax
    object was worked out from each chunk's own lines, so a chunk of a few vouchers found none and its tax lines were
    kept as AP's coding (every one in chunks of 7). The payable and tax objects are now worked out once for the whole
    pull, so each line is of the same kind whatever the chunk; a pull too large to read whole for them, from the
    same documents picked across it whatever the chunk (B-3255)."""
    folder = tmp_path / "pull"
    made.pull_csvs(folder, truth, part_rows=60)
    gl = [p for p in folder.iterdir() if p.name.startswith(made.PULL_TABLES["gl_lines"])]
    kinds = {}
    for sample in (jde_import.OBJECT_SAMPLE_ROWS, 100):
        monkeypatch.setattr(jde_import, "OBJECT_SAMPLE_ROWS", sample)
        for chunk in (7, 5_000):
            store = Store(tmp_path / f"chunk{chunk}-{sample}.db")
            assert _run(store, *gl, chunk_rows=chunk)["ok"]
            with store._conn() as conn:
                kinds[sample, chunk] = sorted(tuple(r) for r in conn.execute(
                    "SELECT v.document, l.account, ROUND(l.amount, 2), l.kind FROM journal_lines l "
                    "JOIN journal_vouchers v ON v.id = l.voucher_id"))  # fmt: skip
            assert store.journal_objects()["tax"], (sample, chunk)
    assert len({tuple(found) for found in kinds.values()}) == 1 and any(row[3] == "tax" for row in kinds[100, 7])


def test_a_refresh_of_g_l_lines_with_no_tax_line_keeps_the_tax_object_learned(tmp_path, truth):
    """The made-up company's G/L lines, its payable lines left out, then a refresh of one coding line changed since
    (its remark). The refresh has no tax line to tell the tax object by, so none was worked out of it, and that none
    was saved over the 2420 the whole pull gave: the sales tax control account was offered again until the next whole
    pull, unlike a database loaded once with the same final rows. The tax object saved stays (B-3337)."""
    rows = made.pull_rows(truth)["gl_lines"]
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "whole", "gl_lines", rows, "00210")
    assert _run(store, tmp_path / "whole")["ok"]
    objects, control = store.journal_objects(), store.chart_settings().control
    assert objects["tax"] == ("2420",) and ("2420", "sales tax") in control
    fields = [name for name, _title in made.BUILD_SHEET["gl_lines"]]
    line = list(next(r for r in rows if ".2420" not in str(r[fields.index("GLANI")])))
    line[fields.index("GLEXR")] = "CHANGED SINCE THE LAST PULL"
    made.write_pull(tmp_path / "refresh", "gl_lines", [line], "00210")
    result = _run(store, tmp_path / "refresh")
    assert result["ok"] and result["tables"]["journal"]["changed"]["first"] == [str(line[0])], result
    assert store.journal_objects() == objects and store.chart_settings().control == control


def _whole_state(store: Store) -> dict[str, list[tuple]]:
    """Everything a load of the voucher list and the G/L lines keeps, row for row: each voucher with its gross, dates,
    batch and pay items; each bill; each G/L document with its figures and its lines in their order."""
    with store._conn() as conn:
        return {"vouchers": [tuple(r) for r in conn.execute(
                    "SELECT erp_key, vendor_key, number_key, ROUND(total, 2), invoice_date, document, batch, currency, "
                    "gl_date, items FROM erp_vouchers ORDER BY erp_key")],
                "bills": [tuple(r) for r in conn.execute(
                    "SELECT vendor_key, number_key, ROUND(total, 2), invoice_number, copies FROM erp_invoices "
                    "ORDER BY 1, 2, 3")],
                "documents": [tuple(r) for r in conn.execute(
                    "SELECT v.document, v.gl_date, v.supplier_number, ROUND(v.gross, 2), ROUND(v.tax, 2), "
                    "v.balanced, v.coding_lines, v.identity, v.counted, (SELECT group_concat(l.account || '|' || "
                    "ROUND(l.amount, 2) || '|' || l.kind || '|' || l.line_number, ';') FROM (SELECT * FROM "
                    "journal_lines WHERE voucher_id = v.id ORDER BY n) l) FROM journal_vouchers v "
                    "ORDER BY v.document, v.gl_date")]}  # fmt: skip


# A pull's tables by the key of their rows (J-29), their fields as the build sheet names them: a refresh's row takes
# the place of the row of its key, as JD Edwards' table holds one row a key.
_ROW_KEYS = {"chart": ("GMMCU", "GMOBJ", "GMSUB"), "units": ("MCMCU",), "supplier_master": ("ABAN8",),
             "vouchers": ("RPKCO", "RPDCT", "RPDOC", "RPSFX", "RPSFXE"),
             "gl_lines": ("GLKCO", "GLDCT", "GLDOC", "GLDGJ", "GLJELN", "GLLT"),
             "purchase_orders": ("PDKCOO", "PDDCTO", "PDDOCO", "PDSFXO", "PDLNID")}  # fmt: skip


class _Tables:
    """The rows of a made-up company's JD Edwards tables as they are now, a refresh's rows put in by their key."""

    def __init__(self, rows: dict[str, list[list]]) -> None:
        self.fields = {key: [name for name, _title in made.BUILD_SHEET[key]] for key in _ROW_KEYS}
        self.rows = {key: {} for key in _ROW_KEYS}
        for key in _ROW_KEYS:
            self.put(key, rows[key])

    def at(self, key: str, field: str) -> int:
        return self.fields[key].index(field)

    def value(self, key: str, row: list, field: str) -> str:
        """A cell's value (a cell may be its value and its number format)."""
        cell = row[self.at(key, field)]
        return str(cell[0] if isinstance(cell, tuple) else cell).strip()

    def put(self, key: str, rows: list[list]) -> None:
        for row in rows:
            self.rows[key][tuple(self.value(key, row, f) for f in _ROW_KEYS[key])] = list(row)

    def changed(self, key: str, rows: list[list], **values) -> list[list]:
        """``rows`` with ``values`` ({field: value}) in their place."""
        return [[values.get(field, cell) for field, cell in zip(self.fields[key], row, strict=True)] for row in rows]

    def write(self, folder: Path, rows: dict[str, list[list]] | None = None) -> Path:
        """``rows`` (else every table whole) as a pull writes them: parts of 40 rows, the chart in one."""
        for key, written in (rows or {key: list(self.rows[key].values()) for key in _ROW_KEYS}).items():
            if written:
                made.write_pull(folder, key, written, "00210", part_rows=100_000 if key == "chart" else 40)
        return folder


def _month_end(store: Store, folder: Path) -> None:
    """A month-end load of every table: a replace of each, the suppliers added and updated (never replaced)."""
    assert _run(store, folder, only=["suppliers"], chunk_rows=25)["ok"]
    result = _run(store, folder, only=["chart", "units", "vouchers", "journal", "pos"], mode="replace", yes=True,
                  chunk_rows=25)  # fmt: skip
    assert result["ok"], result


def _kept_all(store: Store) -> dict:
    """What the loads keep that a person or the coding sees: the vouchers and bills, the past coding learned from
    with its lines' kinds, the open orders and their lines, the chart, the saved objects and the accounts' tally."""
    from ap_coder.ops import chart_cmd

    state = _whole_state(store)
    with store._conn() as conn:
        state |= {name: sorted(tuple(r) for r in conn.execute(sql)) for name, sql in (
            ("orders", "SELECT po_key, vendor_key, status, order_type, order_company FROM purchase_orders"),
            ("po_lines", "SELECT * FROM po_lines"), ("chart", "SELECT * FROM chart_accounts"),
            ("units", "SELECT * FROM business_units"))}  # fmt: skip
    state["documents"] = [row for row in state["documents"] if row[8]]  # (those counted: the learning's)
    return {**state, "objects": store.journal_objects(), "tally": chart_cmd.tally_lines(store)}


def _journal_files(store: Store) -> list[tuple]:
    with store._conn() as conn:
        return [tuple(r) for r in conn.execute("SELECT name, hash, vouchers, lines FROM journal_files ORDER BY id")]


def test_jd_edwards_automatic_entries_in_a_g_l_pull_are_left_out_wherever_they_are(tmp_path, truth):
    """A G/L pull that holds JD Edwards' automatic entries (document type AE: each voucher's payable line the post
    adds, under the voucher's company and number with line numbers of their own, J-90) kept each voucher's as a
    second document of payable lines. They are now left out before the rows are chunked, counted and said, in the dry
    run too: the stores are those of the same pull without them, whether the entries follow each voucher or come in a
    file of their own after the rest, and a refresh of such rows alone keeps nothing and is no failure (B-3390)."""
    fields = [name for name, _title in made.BUILD_SHEET["gl_lines"]]
    at = {name: fields.index(name) for name in ("GLDOC", "GLDCT", "GLJELN", "GLANI", "GLAA", "GLEXR")}
    rows = made.pull_rows(truth)["gl_lines"]
    by_document: dict[str, list[list]] = {}
    for row in rows:
        by_document.setdefault(str(row[at["GLDOC"]]), []).append(row)
    automatic = {}
    for document, lines in by_document.items():
        entry = list(lines[0])
        unit = str(entry[at["GLANI"]]).split(".")[0]
        entry[at["GLDCT"]], entry[at["GLJELN"]], entry[at["GLANI"]] = "AE", 1.0, f"{unit}.2110"
        entry[at["GLAA"]], entry[at["GLEXR"]] = -round(sum(float(li[at["GLAA"]]) for li in lines), 2), ""
        automatic[document] = [entry]
    entries = sum(len(e) for e in automatic.values())
    stores = {}
    for name, written in (("without", {"P": rows}),
                          ("after each", {"P": [r for d, lines in by_document.items() for r in
                                                [*lines, *automatic[d]]]}),
                          ("apart", {"P": rows, "Q": [r for e in automatic.values() for r in e]})):  # fmt: skip
        folder = tmp_path / name
        for prefix, rows_of in written.items():
            for path in made.write_pull(tmp_path / f"{name} {prefix}", "gl_lines", rows_of, "00210", part_rows=70):
                folder.mkdir(exist_ok=True)
                path.rename(folder / path.name.replace("00210_P", f"00210_{prefix}"))
        dry = _run(None, folder, dry_run=True)["tables"]["journal"]
        store = Store(tmp_path / f"{name}.db")
        result = _run(store, folder, chunk_rows=40)
        assert result["ok"], result
        said = result["tables"]["journal"]["said"]
        assert (
            (jde_import.journal.automatic_said(entries) in said)
            == (name != "without")
            == (jde_import.journal.automatic_said(entries) in dry["said"])
        ), (said, dry)
        files = [(n.rpartition(" (")[2], h) for n, h, *_ in _journal_files(store)]  # (its rows, its bytes)
        stores[name] = (_kept_all(store), files if name != "apart" else [])
    assert stores["after each"][0] == stores["without"][0] == stores["apart"][0]
    assert stores["after each"][1] == stores["without"][1]  # (the same chunks, of the same rows and bytes)
    store = Store(tmp_path / "without.db")
    made.write_pull(tmp_path / "refresh", "gl_lines", next(iter(automatic.values())), "00210")
    result = _run(store, tmp_path / "refresh")
    assert result["ok"], result
    assert jde_import.journal.automatic_said(1) in result["tables"]["journal"]["said"]
    assert _kept_all(store) == stores["without"][0]


def test_the_rows_read_of_a_g_l_pull_count_jd_edwards_automatic_entries_left_out_as_read_and_skipped(tmp_path, truth):
    """A G/L pull of 1 voucher line and 1 automatic entry (document type AE, J-90) a voucher said "1 row read, 1
    loaded" beside "1 row of JD Edwards' automatic entries ... left out": a person reading the files' rows found more
    than were read. Rows read are now every row of the files, those left out counted as skipped (as B-3486 counts the
    other rows the reader leaves out), in the dry run too; what is kept is as it was (B-3390, B-3562)."""
    fields = [name for name, _title in made.BUILD_SHEET["gl_lines"]]
    at = {name: fields.index(name) for name in ("GLDOC", "GLDCT", "GLJELN", "GLANI", "GLAA", "GLEXR")}
    rows = made.pull_rows(truth)["gl_lines"]
    with_entries = []
    for document in dict.fromkeys(str(row[at["GLDOC"]]) for row in rows):
        lines = [row for row in rows if str(row[at["GLDOC"]]) == document]
        entry = list(lines[0])
        entry[at["GLDCT"]], entry[at["GLJELN"]] = "AE", 1.0
        entry[at["GLANI"]] = str(entry[at["GLANI"]]).split(".")[0] + ".2110"
        entry[at["GLAA"]], entry[at["GLEXR"]] = -round(sum(float(li[at["GLAA"]]) for li in lines), 2), ""
        with_entries += [*lines, entry]
    entries = len(with_entries) - len(rows)
    folder = tmp_path / "pull"
    made.write_pull(folder, "gl_lines", with_entries, "00210")
    plain = tmp_path / "plain"
    made.write_pull(plain, "gl_lines", rows, "00210")
    kept = _run(Store(tmp_path / "plain.db"), plain)["tables"]["journal"]
    dry = _run(None, folder, dry_run=True)["tables"]["journal"]
    store = Store(tmp_path / "ap.db")
    result = _run(store, folder)
    table = result["tables"]["journal"]
    assert result["ok"] and table["read"] == len(with_entries) == dry["read"], (table, dry)
    assert table["imported"] == kept["imported"] and table["skipped"] == kept["skipped"] + entries, (table, kept)
    assert table["read"] == table["imported"] + table["skipped"], table
    line = jde_import.table_lines("journal", table)[0]
    assert f"{len(with_entries):,} rows read, {kept['imported']:,} loaded." in line, line
    assert jde_import.journal.automatic_said(entries) in table["said"], table["said"]


def test_a_month_end_replace_then_refreshes_by_date_updated_keep_what_one_whole_load_of_each_day_keeps(tmp_path, truth):
    """Every table loaded with --mode replace at month end, then three refreshes of only the rows changed since (new
    vouchers with GST lines, a pay item paid, a remark changed and a PO line partly received; a voucher voided whole
    and a PO line closed; a line added to a document kept, a gross changed after posting, and the voided voucher's
    PE row and one of its G/L lines alone again), then the replace again: after each, what is kept is what one load
    of that day's tables whole keeps (B-3339, B-3343)."""
    tables = _Tables(made.pull_rows(truth))
    value = tables.value
    store = Store(tmp_path / "ap.db")

    def same_as_whole(step: str) -> None:
        whole = Store(tmp_path / f"{step} whole.db")
        assert _run(whole, tables.write(tmp_path / f"{step} whole"), chunk_rows=25)["ok"]
        assert _kept_all(store) == _kept_all(whole), step

    def refresh(step: str, **rows: list[list]) -> None:
        for key, changed in rows.items():
            tables.put(key, changed)
        result = _run(store, tables.write(tmp_path / step, rows), chunk_rows=25)
        assert result["ok"], result
        same_as_whole(step)

    _month_end(store, tables.write(tmp_path / "month end"))
    same_as_whole("month end")
    lines: dict[str, list[list]] = {}
    for row in tables.rows["gl_lines"].values():
        lines.setdefault(value("gl_lines", row, "GLDOC"), []).append(row)
    items: dict[str, list[list]] = {}
    for row in tables.rows["vouchers"].values():
        items.setdefault(value("vouchers", row, "RPDOC"), []).append(row)
    taxed = [doc for doc in items if any(".2420" in value("gl_lines", r, "GLANI") for r in lines.get(doc, ()))]
    orders = list(tables.rows["purchase_orders"].values())
    ch = tables.changed
    refresh("refresh 1",
            gl_lines=[*ch("gl_lines", lines[taxed[0]], GLDOC=918101, GLEXR="NEW VOUCHER ONE"),
                      *ch("gl_lines", lines[taxed[1]], GLDOC=918102, GLEXR="NEW VOUCHER TWO"),
                      *ch("gl_lines", lines[taxed[2]][:1], GLEXR="REMARK CHANGED SINCE")],
            vouchers=[*ch("vouchers", items[taxed[0]], RPDOC=918101), *ch("vouchers", items[taxed[1]], RPDOC=918102),
                      *ch("vouchers", items[taxed[3]][:1], RPPST="P", RPAAP=0)],
            purchase_orders=ch("purchase_orders", orders[:1], PDUREC=1))  # fmt: skip
    voided = taxed[4]
    gross = float(value("vouchers", items[voided][0], "RPAG"))
    void_pe = ch("vouchers", items[voided][:1], RPSFXE=1, RPDCTA="PE", RPAG=-gross, RPAAP=0)
    refresh("refresh 2", gl_lines=ch("gl_lines", lines[voided], GLRE="V"),
            vouchers=[*ch("vouchers", items[voided], RPVOD="V", RPAAP=0), *void_pe],
            purchase_orders=ch("purchase_orders", orders[1:2], PDNXTR="999", PDLTTR="999"))  # fmt: skip
    added = taxed[5]
    last = max(float(value("gl_lines", row, "GLJELN")) for row in lines[added])
    refresh("refresh 3", gl_lines=[*ch("gl_lines", lines[added][:1], GLJELN=last + 1, GLAA=17.45, GLEXR="LINE ADDED"),
                                   *ch("gl_lines", lines[voided][:1], GLRE="V", GLEXR="CHANGED AFTER THE VOID")],
            vouchers=[*ch("vouchers", items[taxed[6]][:1], RPSFXE=1, RPDCTA="PE", RPAG=-21.50),
                      *ch("vouchers", void_pe, RPPST="P")])  # fmt: skip
    _month_end(store, tables.write(tmp_path / "month end again"))
    same_as_whole("month end again")


@pytest.mark.slow
def test_a_large_groups_month_end_replace_then_refreshes_keep_what_one_whole_load_of_each_day_keeps(tmp_path):
    """The made-up group at a small share of a large group's size (its voids too), its tables loaded with --mode
    replace at month end, then three refreshes of only the rows changed since (``volume_refresh``: pay items paid,
    remarks changed, the chart's, business units' and open PO lines' rows changed), then the replace again: after
    each, what is kept is what one load of that day's tables whole keeps (B-3339, B-3340)."""
    volume = jde_company.VOLUME.scaled(0.002)
    titles = {key: [title for _field, title in made.BUILD_SHEET[key]] for key in _ROW_KEYS}
    keys = {key: [titles[key][[f for f, _t in made.BUILD_SHEET[key]].index(f)] for f in fields]
            for key, fields in _ROW_KEYS.items()}  # fmt: skip
    tables: dict[str, dict[tuple, list[str]]] = {key: {} for key in _ROW_KEYS}

    def take(folder: Path) -> Path:
        """``folder``'s CSV parts of these tables put into ``tables`` by their rows' keys; the folder, of those."""
        for key in _ROW_KEYS:
            for path in sorted(folder.glob(f"{made.PULL_TABLES[key]}_*.csv")):
                for row in csv.DictReader(io.StringIO(path.read_bytes().decode("utf-8-sig"))):
                    tables[key][tuple(row[t].strip() for t in keys[key])] = [row[t] for t in titles[key]]
        for path in folder.glob("*.csv"):
            if not any(path.name.startswith(made.PULL_TABLES[key] + "_") for key in _ROW_KEYS):
                path.unlink()
        return folder

    def whole(step: str) -> Path:
        folder = tmp_path / f"{step} whole"
        folder.mkdir()
        for key in _ROW_KEYS:
            text = io.StringIO()
            writer = csv.writer(text, lineterminator="\r\n")
            writer.writerows([titles[key], *tables[key].values()])
            (folder / f"{made.PULL_TABLES[key]}_ALL_P01.csv").write_bytes(text.getvalue().encode("utf-8-sig"))
        return folder

    def same_as_whole(step: str) -> None:
        loaded = Store(tmp_path / f"{step} whole.db")
        assert _run(loaded, whole(step))["ok"]
        assert _kept_all(store) == _kept_all(loaded), step

    store = Store(tmp_path / "ap.db")
    made.volume_pull(tmp_path / "pull", volume)
    _month_end(store, take(tmp_path / "pull"))
    same_as_whole("month end")
    for seed in (1, 2, 3):
        made.volume_refresh(tmp_path / f"refresh {seed}", volume, seed=seed, share=0.02, masters=True)
        result = _run(store, take(tmp_path / f"refresh {seed}"))
        assert result["ok"], result
        same_as_whole(f"refresh {seed}")
    _month_end(store, whole("month end again"))
    same_as_whole("again")


def _scattered(rows: list[list], files: int, seed: int) -> list[list[list]]:
    """A table's rows shuffled and dealt into ``files`` files, as a pull split by company, period or part may put a
    voucher's later row (a void, a retainage release) in another file than its first."""
    import random

    shuffled = list(rows)
    random.Random(seed).shuffle(shuffled)
    return [shuffled[n::files] for n in range(files)]


def test_a_documents_rows_in_several_files_load_as_the_same_rows_sorted_and_whole(tmp_path, truth):
    """The voucher list and the G/L lines with their rows shuffled across five files (a voucher's pay items and a
    document's lines apart, in other files), loaded in chunks of 9 rows: kept row for row as the same rows loaded
    sorted and in one chunk, nothing said changed and no voucher counted twice. Before, the first group seen again
    refused the whole table ("sort the pull by ...", B-3272)."""
    rows = made.pull_rows(truth)
    whole = Store(tmp_path / "whole.db")
    for key in ("vouchers", "gl_lines"):
        made.write_pull(tmp_path / "sorted", key, rows[key], "00210", part_rows=100_000)
    assert _run(whole, tmp_path / "sorted", chunk_rows=100_000)["ok"]
    expected = _whole_state(whole)
    assert all(expected.values())
    for seed in (3, 11):
        folder = tmp_path / f"shuffled{seed}"
        for key in ("vouchers", "gl_lines"):
            for n, part in enumerate(_scattered(rows[key], 5, seed), 1):
                (written,) = made.write_pull(folder, key, part, "00210", part_rows=100_000)
                written.rename(written.with_name(f"{made.PULL_TABLES[key]}_period{n:02d}.csv"))
        store = Store(tmp_path / f"shuffled{seed}.db")
        result = _run(store, folder, chunk_rows=9)
        assert result["ok"], result
        assert _whole_state(store) == expected, seed
        said = json.dumps(result)
        assert "changed" not in said and "kept before" not in said, said
        vouchers = len({(r[0], r[2]) for r in rows["vouchers"]})
        assert f"{vouchers:,} vouchers kept" in " ".join(result["tables"]["vouchers"]["said"]), result


def test_a_pull_without_the_row_key_column_whose_rows_are_apart_loads_as_the_same_rows_sorted_and_says_so(
    tmp_path, truth
):
    """A voucher list without the pay item extension, or G/L lines without the line number, a voucher's rows dealt
    into two files: refused before ("sort the pull by ..."), though putting a group's rows together needs only the
    group's own columns. Now kept as the same rows sorted in one file are, the load saying that without the column a
    later pull takes the place of a voucher or document whole (B-3257, B-3259's rule for such a file; B-3298)."""
    rows = made.pull_rows(truth)
    for key, column, table, words in (
        ("vouchers", "Pay Ext", "vouchers", "has no pay item extension column"),
        ("gl_lines", "Line Number", "journal", "has no line number column"),
    ):
        whole = Store(tmp_path / f"{key} sorted.db")
        for written in made.write_pull(tmp_path / f"{key} sorted", key, rows[key], "00210", part_rows=100_000):
            _without(written, column)
        assert _run(whole, tmp_path / f"{key} sorted")["ok"]
        folder = tmp_path / key
        for n, part in enumerate(_scattered(rows[key], 2, 5), 1):
            (written,) = made.write_pull(folder, key, part, "00210", part_rows=100_000)
            _without(written, column).rename(written.with_name(f"{made.PULL_TABLES[key]}_period{n:02d}.csv"))
        store = Store(tmp_path / f"{key}.db")
        result = _run(store, folder, chunk_rows=9)
        said = " ".join(result["tables"][table]["said"])
        assert result["ok"], result["tables"][table]["warnings"]
        assert words in said and "whole" in said, said
        if key == "vouchers":
            assert _whole_state(store)["vouchers"] == _whole_state(whole)["vouchers"] != []
        else:  # (a document's lines in the order the pull gave them: without their numbers, no other to keep)

            def documents(kept):
                return [(*d[:-1], sorted(d[-1].split(";"))) for d in _whole_state(kept)["documents"]]

            assert documents(store) == documents(whole) != []


def test_a_voucher_list_without_the_company_or_type_column_whose_rows_are_apart_loads_as_the_same_rows_sorted(
    tmp_path, truth
):
    """A voucher list of one company pulled without the document company (or the document type) column, its pay
    item and extension there, a voucher's rows in two files: put together and kept as the same rows sorted, as with
    those columns. Before, it was refused saying it had no pay item extension column, which it had (B-3285)."""
    rows = made.pull_rows(truth)["vouchers"]
    for column in ("Doc Co", "Doc Type"):
        whole = Store(tmp_path / f"whole {column}.db")
        for written in made.write_pull(tmp_path / f"sorted {column}", "vouchers", rows, "00210", part_rows=100_000):
            _without(written, column)
        assert _run(whole, tmp_path / f"sorted {column}")["ok"]
        folder = tmp_path / f"apart {column}"
        for n, part in enumerate(_scattered(rows, 3, 2), 1):
            (written,) = made.write_pull(folder, "vouchers", part, "00210", part_rows=100_000)
            _without(written, column).rename(written.with_name(f"F0411_period{n:02d}.csv"))
        store = Store(tmp_path / f"apart {column}.db")
        result = _run(store, folder, chunk_rows=9)
        assert result["ok"], result["tables"]["vouchers"]["warnings"]
        assert _whole_state(store)["vouchers"] == _whole_state(whole)["vouchers"] != [], column


def test_a_replace_of_a_voucher_whose_rows_are_in_two_files_clears_once_and_a_failure_undoes_it_all(
    tmp_path, truth, monkeypatch
):
    """A replace (and one by company) of a pull with a voucher's pay items in two files: the list is cleared once,
    before the first chunk, so the voucher keeps every pay item; one that fails at its last chunk keeps what was kept
    as it was (B-3192, B-3272)."""
    rows = made.pull_rows(truth)["vouchers"]
    split = next(r[0] for n, r in enumerate(rows[1:], 1) if rows[n - 1][0] == r[0])  # (a voucher of two pay items)
    later = [next(r for r in reversed(rows) if r[0] == split)]
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "before", "vouchers", rows, "00210")
    assert _run(store, tmp_path / "before")["ok"]
    before = _whole_state(store)["vouchers"]
    folder = tmp_path / "split"
    folder.mkdir()
    for n, part in enumerate((later, [r for r in rows if r is not later[0]]), 1):  # (its last pay item read first)
        (written,) = made.write_pull(tmp_path / f"p{n}", "vouchers", part, "00210")
        written.rename(folder / f"F0411_period{n:02d}.csv")
    for by_company in (False, True):
        assert _run(store, folder, mode="replace", by_company=by_company, chunk_rows=7)["ok"]
        assert _whole_state(store)["vouchers"] == before, by_company
    load = jde_loads.load_vouchers

    def cut_off(store, vouchers, *args, **named):  # (the voucher's chunk, the last: its rows put together)
        if any(v["document"] == str(split) for v in vouchers):
            raise ValueError("cut off")
        return load(store, vouchers, *args, **named)

    monkeypatch.setattr(jde_loads, "load_vouchers", cut_off)
    result = _run(store, folder, mode="replace", chunk_rows=7)
    assert not result["ok"] and _whole_state(store)["vouchers"] == before
    assert "as it was" in " ".join(result["tables"]["vouchers"]["warnings"])


def test_a_suppliers_rows_apart_in_two_files_load_as_the_same_rows_together(tmp_path, truth):
    """The supplier master with a supplier's number listed twice, its second row (on hold) in another file after
    other suppliers: kept as the same rows side by side in one file are, never refused (B-3272)."""
    rows = made.pull_rows(truth)["supplier_master"]
    hold = made._titles("supplier_master").index("Hold Payment Code")
    again = [*rows[0][:hold], "Y", *rows[0][hold + 1 :]]
    made.write_pull(tmp_path / "together", "supplier_master", [rows[0], again, *rows[1:]], "00210")
    together = Store(tmp_path / "together.db")
    assert _run(together, tmp_path / "together")["ok"]
    folder = tmp_path / "apart"
    folder.mkdir()
    for n, part in enumerate((rows, [again]), 1):
        (written,) = made.write_pull(tmp_path / f"part{n}", "supplier_master", part, "00210")
        written.rename(folder / f"F0101_period{n:02d}.csv")
    apart = Store(tmp_path / "apart.db")
    result = _run(apart, folder, chunk_rows=5)
    assert result["ok"], result

    def kept(store: Store) -> list[tuple]:
        return sorted((v["vendor_key"], v["erp_id"], v["erp_hold"], v["status"]) for v in store.master_vendors())

    assert kept(apart) == kept(together) and any(v[2] == "Y" for v in kept(apart))


def test_a_refresh_of_one_receipt_row_replaces_that_row_alone_by_its_own_key(tmp_path, truth):
    """Receipts pulled by date updated: a refresh holding one receipt row changed since (fewer units received) and a
    second row of the same receipt and order line (its own receipt line number) replaces that row by F43121's key
    (J-29: the order's key, its line, the receipt's line number and document), adds the other, and leaves every other
    receipt as it was."""
    rows = made.pull_rows(truth)["receivers"]
    titles = made._titles("receivers")
    at = {title: n for n, title in enumerate(titles)}
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "first", "receivers", rows, "00210")
    assert _run(store, tmp_path / "first")["ok"]

    def kept() -> dict[tuple, tuple]:
        with store._conn() as conn:
            return {tuple(r)[:4]: tuple(r)[4:] for r in conn.execute(
                "SELECT number_key, erp_line, line_count, document, received_quantity, ROUND(received_amount, 2) "
                "FROM po_receipts")}  # fmt: skip

    before = kept()
    changed = list(rows[0])
    changed[at["Quantity Received"]], changed[at["Amount Received"]] = 2.0, 412.54
    second = list(rows[0])
    second[at["Number of Lines"]], second[at["Quantity Received"]], second[at["Amount Received"]] = 2, 1.0, 206.27
    made.write_pull(tmp_path / "refresh", "receivers", [changed, second], "00210")
    result = _run(store, tmp_path / "refresh")
    assert result["ok"] and "1 added, 1 updated" in " ".join(result["tables"]["receivers"]["said"]), result
    after = kept()
    first = next(k for k in before if k[0] == str(rows[0][at["Order Number"]]) and k[2] == "1"
                 and k[3] == str(rows[0][at["Receipt Document"]]))  # fmt: skip
    assert after[first] == (2.0, 412.54) and after[(*first[:2], "2", first[3])] == (1.0, 206.27)
    assert {k: v for k, v in after.items() if k[:2] != first[:2]} == {k: v for k, v in before.items()
                                                                      if k[:2] != first[:2]}  # fmt: skip
    order = {"po_number": str(rows[0][at["Order Number"]]), "order_type": rows[0][at["Order Type"]],
             "order_company": rows[0][at["Order Company"]]}  # fmt: skip
    assert store.receipts_of(order)[("", first[1])] == (3.0, 618.81)  # (the line's two receipt rows)


def _units_and_chart(folder: Path, truth, units: list[list] | None = None) -> Path:
    rows = made.pull_rows(truth)
    made.write_pull(folder, "units", rows["units"] if units is None else units, "00210")
    if units is None:
        made.write_pull(folder, "chart", rows["chart"], "00210")
    return folder


def test_a_refresh_of_some_business_units_merges_them_by_code_and_removes_none(tmp_path, truth):
    """A refresh of the business units changed since (J-71) holds a few units of a company: the default mode adds and
    updates them by their code and removes none, so every account stays postable (it took the place of the company's
    other units, B-3270); the same refresh again changes nothing, and a refresh that is the whole list again equals a
    whole load. What it changed is said, the first few in --json."""
    store = Store(tmp_path / "ap.db")
    assert _run(store, _units_and_chart(tmp_path / "whole", truth))["ok"]
    units, pairs = {u.code: u for u in store.business_units()}, len(store.account_pairs() or ())
    assert len(units) > 4 and pairs
    rows = made.pull_rows(truth)["units"]
    renamed = [rows[3][0], "Yard Office North", *rows[3][2:]]
    added = ["     0099901", "New Depot", *rows[3][2:]]
    result = _run(store, _units_and_chart(tmp_path / "refresh", truth, [renamed, added]))
    assert result["ok"], result
    kept = {u.code: u for u in store.business_units()}
    assert len(kept) == len(units) + 1 and kept["0099901"].name == "New Depot"
    assert kept[renamed[0].strip()].name == "Yard Office North"
    assert {c: u for c, u in kept.items() if c not in ("0099901", renamed[0].strip())} == {
        c: u for c, u in units.items() if c != renamed[0].strip()}  # fmt: skip
    assert len(store.account_pairs() or ()) == pairs
    said = result["tables"]["units"]
    assert said["changed"] == {"units": 2, "first": sorted(["0099901", renamed[0].strip()])}
    assert any("1 added, 1 changed, 0 removed" in line for line in said["said"]), said["said"]
    again = _run(store, tmp_path / "refresh")
    assert again["ok"] and "changed" not in again["tables"]["units"] and store.business_units() == list(kept.values())
    whole = Store(tmp_path / "whole.db")
    final = [renamed if r[0] == renamed[0] else r for r in rows] + [added]
    _run(whole, _units_and_chart(tmp_path / "final", truth, final))
    _run(store, tmp_path / "final")
    assert store.business_units() == whole.business_units()


def test_a_replace_of_business_units_leaving_a_company_under_half_its_units_is_refused_unless_yes(tmp_path, truth):
    """``--mode replace`` makes the pull the whole list of its companies' units (D-267): one that would leave a company
    under half the units it has now looks cut short, and is refused, nothing changed, unless --yes (B-3270)."""
    store = Store(tmp_path / "ap.db")
    _run(store, _units_and_chart(tmp_path / "whole", truth))
    units = store.business_units()
    some = _units_and_chart(tmp_path / "some", truth, made.pull_rows(truth)["units"][:3])
    refused = _run(store, some, mode="replace")
    assert not refused["ok"] and store.business_units() == units
    assert "--yes" in " ".join(refused["tables"]["units"]["warnings"])
    assert _run(store, some, mode="replace", yes=True)["ok"] and len(store.business_units()) == 3


def _chart_pull(folder: Path, rows: list[list]) -> Path:
    made.write_pull(folder, "chart", rows, "00210")
    return folder


def test_a_refresh_of_some_chart_accounts_merges_them_by_their_account_and_removes_none(tmp_path, truth):
    """A refresh of the chart's accounts changed since (J-71) holds a few of them: the default mode adds and updates
    each by its business unit, object and subsidiary (F0901's key, J-29), removing none, each judged postable by what
    its row now says (it was refused as cut short, and the chart could only be pulled whole, B-3278). The same
    refresh again changes nothing, a refresh that is the whole chart again equals a whole load, and ``--mode replace``
    still refuses a chart that looks cut short. What it changed is said, the first few in --json."""
    from ap_coder.core.chart import NOT_POSTABLE, OK

    rows = made.pull_rows(truth)["chart"]
    store = Store(tmp_path / "ap.db")
    assert _run(store, _units_and_chart(tmp_path / "whole", truth))["ok"]
    kept = {(r.bu, r.object, r.subsidiary): r for r in store.chart_accounts()}
    pairs = store.account_pairs()
    assert pairs is not None
    renamed = next(r for r in rows if r[2] and not r[3] and pairs.status(r[1].strip(), r[2]) == OK)
    unit, objects = renamed[1].strip(), {r[2] for r in rows if r[1] == renamed[1]}
    closed = [*renamed[:4], "Travel - closed", renamed[5], "N", *renamed[7:]]
    added = [renamed[0], renamed[1], "6999", "41", "Field Supplies", "7", None, "49000001", "CAD", None]
    assert "6999" not in objects
    result = _run(store, _chart_pull(tmp_path / "refresh", [closed, added]))
    assert result["ok"], result
    now = {(r.bu, r.object, r.subsidiary): r for r in store.chart_accounts()}
    assert len(now) == len(kept) + 1 and now[(unit, renamed[2], "")].description == "Travel - closed"
    assert {k: r for k, r in now.items() if k[1] not in (renamed[2], "6999") or k[0] != unit} == {
        k: r for k, r in kept.items() if k[1] != renamed[2] or k[0] != unit}  # fmt: skip
    pairs = store.account_pairs()
    assert pairs.status(unit, renamed[2]) == NOT_POSTABLE and pairs.status(unit, "6999.41") == OK
    said = result["tables"]["chart"]
    assert said["changed"] == {"accounts": 2, "first": [f"{unit}.{renamed[2]}", f"{unit}.6999.41"]}
    assert any("1 row added, 1 changed, 0 removed" in line for line in said["said"]), said["said"]
    again = _run(store, tmp_path / "refresh")
    assert again["ok"] and "changed" not in again["tables"]["chart"] and store.chart_accounts() == list(now.values())
    refused = _run(store, tmp_path / "refresh", mode="replace")
    assert not refused["ok"] and "cut short" in " ".join(refused["tables"]["chart"]["warnings"])
    final = [closed if r is renamed else r for r in rows] + [added]
    whole = Store(tmp_path / "whole.db")
    _run(whole, _units_and_chart(tmp_path / "w", truth), only=["units"])
    _run(whole, _chart_pull(tmp_path / "final", final))
    _run(store, tmp_path / "final")
    assert store.chart_accounts() == whole.chart_accounts() and store.chart_lists() == whole.chart_lists()


def _other_company(row: list) -> list:
    """A chart row of the made-up company as company 00211's: its business unit's first digit 9 (another unit)."""
    unit = str(row[1]).strip()
    return ["00211", unit and "9" + unit[1:], *row[2:]]


def test_a_chart_replaced_by_company_replaces_only_the_companies_the_pull_holds(tmp_path, truth):
    """``jde import --mode replace --by-company`` with a pull of one company's chart (in parts): that company's
    accounts are the pull's, an account it no longer lists gone from what a line may be coded to, and the other
    company's accounts kept. Each company has its own cut-short guard: a pull with less than half one company's
    accounts is refused naming that company, nothing changed, and ``--yes`` loads it, as the command's other
    replaces (it named ``chart import --anyway``, another command, which --yes did not pass, B-3304)."""
    from ap_coder.core.chart import NOT_IN_CHART, OK

    rows = made.pull_rows(truth)["chart"]
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "both", "chart", rows, "00210")
    made.write_pull(tmp_path / "both", "chart", [_other_company(r) for r in rows], "00211")
    assert _run(store, tmp_path / "both")["ok"]
    others = [r for r in store.chart_accounts() if r.company == "00211"]
    pairs = store.account_pairs()
    gone = next(r for r in rows if r[2] and not r[3] and pairs.status(r[1].strip(), r[2]) == OK)
    added = [gone[0], gone[1], "6998", "", "Site Fencing", "7", None, "49000002", "CAD", None]
    pull = [r for r in rows if r is not gone] + [added]
    made.write_pull(tmp_path / "one", "chart", pull, "00210", part_rows=len(pull) // 3 + 1)
    result = _run(store, tmp_path / "one", mode="replace", by_company=True)
    assert result["ok"], result
    assert [r for r in store.chart_accounts() if r.company == "00211"] == others
    pairs = store.account_pairs()
    assert pairs.status(gone[1].strip(), gone[2]) == NOT_IN_CHART and pairs.status(gone[1].strip(), "6998") == OK
    assert pairs.status(_other_company(gone)[1], gone[2]) == OK
    before = store.chart_accounts()
    short = [r for r in pull if r[2]][: len(pull) // 3]
    made.write_pull(tmp_path / "short", "chart", short, "00210")
    made.write_pull(tmp_path / "short", "chart", [_other_company(r) for r in rows], "00211")
    refused = _run(store, tmp_path / "short", mode="replace", by_company=True)
    warning = " ".join(refused["tables"]["chart"]["warnings"])
    assert not refused["ok"] and "of company 00210" in warning and "00211" not in warning, warning
    assert "--yes" in warning and "--anyway" not in warning and store.chart_accounts() == before
    assert _run(store, tmp_path / "short", mode="replace", by_company=True, yes=True)["ok"]
    assert sum(r.company == "00210" and r.object != "" for r in store.chart_accounts()) == len(short)
    assert [r for r in store.chart_accounts() if r.company == "00211"] == others


def test_the_help_of_yes_names_the_chart_it_loads_when_it_looks_cut_short():
    """``jde import --yes`` loads a chart replaced by company that looks cut short (B-3304): its help says so beside
    the other replaces it lets through (B-3316)."""
    import argparse

    jde = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices["jde"]
    (yes,) = [a for a in jde._actions if "--yes" in a.option_strings]
    assert "accounts of a company in the chart" in " ".join(yes.help.split()), yes.help


def test_the_help_of_yes_names_the_set_up_tables_a_short_replace_of_which_it_loads(tmp_path, truth):
    """``jde import --mode replace`` refuses payment terms, tax areas, companies, AAIs or fiscal date patterns listing
    under half of those loaded unless ``--yes`` (J-95, B-3414), and the refusal names --yes; the help of --yes, which
    lists what it lets through, left them out (B-3456)."""
    import argparse

    jde = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices["jde"]
    (yes,) = [a for a in jde._actions if "--yes" in a.option_strings]
    said = " ".join(yes.help.split())
    assert "payment terms, tax areas, companies, AAIs or fiscal date patterns" in said, said
    rows = made.pull_rows(truth)
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "full", "payment_terms", rows["payment_terms"], "00001")
    assert _run(store, tmp_path / "full")["ok"]
    made.write_pull(tmp_path / "short", "payment_terms", rows["payment_terms"][:1], "00001")
    assert not _run(store, tmp_path / "short", mode="replace")["ok"]
    assert _run(store, tmp_path / "short", mode="replace", yes=True)["ok"]
    assert len(store.jde_terms_table()) == 1


def test_the_help_of_yes_and_the_guide_name_every_refusal_that_says_give_yes():
    """``jde import``'s refusals that say "give --yes" (every string of ``jde_import`` saying so, and the dates' own),
    each named by the help of --yes and by docs/JDE_E1.md, no more and no fewer: the help left out a replace of the
    past coding some rows of which cannot be read (B-3495) and numbered parts in two file types (B-3503), the guide
    the second. (B-3514)"""
    import argparse
    import ast
    import inspect

    from ap_coder.ops import jde_dates

    # (a refusal's own words -> how the help names it, how the guide names it)
    named = {
        "could not be read (the account, the amount or the voucher": ("some rows of which cannot be read",
                                                                       "rows of which can't be read"),
        "fewer than half, so a part of the pull may be missing": ("fewer than half the vouchers, documents or receipts",
                                                                  "fewer than half the vouchers"),
        "and the chart was left as it was": ("under half the accounts of a company in the chart",
                                             "under half its accounts is refused as cut short unless `--yes`"),
        "Pull the whole report": ("payment terms, tax areas, companies, AAIs or fiscal date patterns",
                                  "refused when the pull lists under half the rows loaded unless `--yes`"),
        "would close {closed}": ("close more open purchase orders than it lists", "would close more open orders"),
        "Copy the missing file in with the others, or give": ("numbered parts skip one", "numbered parts skip one"),
        "Save the parts alike and load them again": ("saved in two file types", "saved in two file types"),
        "Copy the missing file in with the others and save": ("numbered parts skip one", "saved in two file types"),
        "Check that every file of the pull is there, or give --yes to load": ("under half its business units",
                                                                              "under half its units unless `--yes`"),
        "Check the file, or give --yes": ("other order (day or month first)", "unless `--yes`, which keeps its order"),
    }  # fmt: skip
    strings = [node.value for node in ast.walk(ast.parse(inspect.getsource(jde_import)))
               if isinstance(node, ast.Constant) and isinstance(node.value, str)]  # fmt: skip
    texts = [text for text in strings if "ive --yes" in text]
    texts.append(jde_dates.CLI_ANYWAY)
    for text in texts:
        assert [fragment for fragment in named if fragment in text], f"a refusal the help may not name: {text}"
    assert len(texts) == len(named), texts
    jde = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices["jde"]
    (yes,) = [a for a in jde._actions if "--yes" in a.option_strings]
    helped = " ".join(yes.help.split())
    guide = " ".join((Path(__file__).resolve().parents[2] / "docs" / "JDE_E1.md").read_text(encoding="utf-8").split())
    for help_said, guide_said in named.values():
        assert help_said in helped, (help_said, helped)
        assert guide_said in guide, guide_said


def test_the_help_of_yes_names_the_companies_a_pull_covers_apart_from_the_companies_table():
    """The help of --yes said "kept now for its companies, payment terms, tax areas, companies, AAIs or fiscal date
    patterns listing under half": "companies" twice, the companies a pull covers read as the first of the set-up
    tables. Each refusal is now its own clause, the companies a pull covers named so (B-3528)."""
    import argparse

    jde = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices["jde"]
    (yes,) = [a for a in jde._actions if "--yes" in a.option_strings]
    helped = " ".join(yes.help.split())
    assert "for its companies, payment terms" not in helped, helped
    assert "kept now for the companies it covers; a file of the payment terms, tax areas, companies, AAIs or" in helped


_PO = [name for name, _title in made.BUILD_SHEET["purchase_orders"]]


def _po_line(row: list, **cells) -> list:
    """A PO line's row of the pull with some cells changed (by their JD Edwards column)."""
    out = list(row)
    for name, value in cells.items():
        out[_PO.index(name)] = value
    return out


def _order_kept(store: Store, key: str) -> tuple[dict, list[tuple]]:
    po = store.purchase_order(key)
    head = {k: v for k, v in po.items() if k not in ("lines", "updated_at", "total")}
    return head, [tuple(v for k, v in line.items() if k != "po_key") for line in po["lines"]]


def test_a_refresh_of_some_lines_of_an_order_merges_them_by_line_and_keeps_the_others(tmp_path, truth):
    """A refresh of the PO lines changed since (J-71) holds some lines of an order: the default mode merges each by
    its order's company, number, type and suffix and its line number (F4311's key, J-29), so the order's other lines
    stay as they were (they took the place of them all: an order of three lines left with one, its total with it,
    B-3279); a line the refresh marks closed (next status 999) leaves, a new line is added. The same refresh again
    changes nothing, and a refresh that is every line again equals a whole load. What it changed is said."""
    from ap_coder.coding.po import po_key

    rows = made.pull_rows(truth)["purchase_orders"]
    numbers = [r[0] for r in rows]
    order = next(n for n in numbers if numbers.count(n) >= 3)
    mine = [r for r in rows if r[0] == order]
    key = f"{mine[0][2]}-{mine[0][1]}-{po_key(str(order))}"
    store = Store(tmp_path / "ap.db")
    assert _run(store, _orders_pull(tmp_path / "all", truth, made.open_po_lines(truth)))["ok"]
    head, lines = _order_kept(store, key)
    assert len(lines) == len(mine) and head["status"] == "open"
    received = _po_line(mine[0], PDUREC=mine[0][_PO.index("PDUORG")], PDUOPN=0, PDAOPN=0)
    closed = _po_line(mine[1], PDNXTR="999", PDLTTR="999")
    added = _po_line(mine[0], PDLNID=(9.0, "0.000"), PDDSC1="SAFETY GLOVES", PDUORG=12.0, PDUOPN=12.0, PDUREC=0.0,
                     PDPRRC=(7.25, "#,##0.0000"), PDAEXP=87.0, PDAOPN=87.0)  # fmt: skip
    refresh = tmp_path / "refresh"
    made.write_pull(refresh, "purchase_orders", [received, closed, added], "00210")
    result = _run(store, refresh)
    assert result["ok"], result
    po = store.purchase_order(key)
    assert [li["description"] for li in po["lines"]][-1] == "SAFETY GLOVES" and len(po["lines"]) == len(mine)
    assert po["lines"][0]["open_quantity"] == 0.0 and _order_kept(store, key)[1][1:-1] == lines[2:]
    amount = _PO.index("PDAEXP")
    expected = sum(r[amount][0] if isinstance(r[amount], tuple) else r[amount] for r in [mine[0], *mine[2:], added])
    assert po["total"] == round(expected, 2)
    said = result["tables"]["pos"]
    assert said["changed"] == {"orders": 1, "lines": 3, "first": [key]}, said
    assert any("1 added, 1 changed, 1 closed" in line for line in said["said"]), said["said"]
    merged = _order_kept(store, key)
    again = _run(store, refresh)
    assert again["ok"] and "changed" not in again["tables"]["pos"] and _order_kept(store, key) == merged
    assert store.purchase_order(key)["updated_at"] == po["updated_at"]
    final = [received if r is mine[0] else closed if r is mine[1] else r for r in rows] + [added]
    whole = Store(tmp_path / "whole.db")
    made.write_pull(tmp_path / "final", "purchase_orders", final, "00210")
    _run(whole, tmp_path / "final", mode="replace")
    _run(store, tmp_path / "final")
    assert _order_kept(store, key) == _order_kept(whole, key)
    assert store.open_po_count() == whole.open_po_count()


def test_a_refresh_that_closes_every_line_of_an_order_closes_the_order(tmp_path, truth):
    """Every line of an order closed since (next status 999), in a refresh: the order is closed, as a whole pull of
    them closes it (B-3279); the other orders stay open."""
    from ap_coder.coding.po import po_key

    rows = made.pull_rows(truth)["purchase_orders"]
    order = rows[0][0]
    store = Store(tmp_path / "ap.db")
    _run(store, _orders_pull(tmp_path / "all", truth, made.open_po_lines(truth)))
    opened = store.open_po_count()
    made.write_pull(tmp_path / "refresh", "purchase_orders",
                    [_po_line(r, PDNXTR="999") for r in rows if r[0] == order], "00210")  # fmt: skip
    assert _run(store, tmp_path / "refresh")["ok"]
    po = store.purchase_order(f"{rows[0][2]}-{rows[0][1]}-{po_key(str(order))}")
    assert po["status"] == "closed" and len(po["lines"]) == sum(r[0] == order for r in rows)
    assert store.open_po_count() == opened - 1


def test_a_refresh_in_the_display_format_closes_the_lines_closed_cancelled_or_vouchered_since(tmp_path, truth):
    """A refresh of the PO lines by Date Updated alone (no open-only filter), written as a report writer displays it
    (amounts with 2 decimals and no zero before the point, quantities with 4, line numbers with 3: B-3271): a line
    closed, one cancelled (last status 980) and one fully vouchered since each arrive with next status 999 and an open
    amount of ".00"; each takes the place of the open line kept by its key (B-3279) and is closed, the order's other
    line kept open (N-256)."""
    from ap_coder.coding.po import po_key

    rows = made.pull_rows(truth)["purchase_orders"]
    numbers = [r[0] for r in rows]
    order = next(n for n in numbers if numbers.count(n) >= 4)
    mine = [r for r in rows if r[0] == order]
    key = f"{mine[0][2]}-{mine[0][1]}-{po_key(str(order))}"
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "all", "purchase_orders", rows, "00210", display=True)
    assert _run(store, tmp_path / "all")["ok"]
    _head, lines = _order_kept(store, key)
    assert len(lines) == len(mine)
    ordered = _PO.index("PDUORG")
    gone = [_po_line(mine[0], PDNXTR="999", PDUOPN=0.0, PDAOPN=0.0),
            _po_line(mine[1], PDLTTR="980", PDNXTR="999", PDUOPN=0.0, PDAOPN=0.0),
            _po_line(mine[2], PDNXTR="999", PDUOPN=0.0, PDAOPN=0.0, PDUREC=mine[2][ordered])]  # fmt: skip
    (part,) = made.write_pull(tmp_path / "refresh", "purchase_orders", gone, "00210", display=True)
    written = part.read_text(encoding="utf-8-sig")
    assert ",.00," in written and ",.0000," in written and ",999," in written, written
    result = _run(store, tmp_path / "refresh")
    assert result["ok"], result
    assert any("3 closed" in line for line in result["tables"]["pos"]["said"]), result["tables"]["pos"]["said"]
    po = store.purchase_order(key)
    assert po["status"] == "open" and [li["description"] for li in po["lines"]] == [
        r[_PO.index("PDDSC1")] for r in mine[3:]]  # fmt: skip


def test_a_refresh_of_another_line_of_an_order_keeps_it_waiting_for_an_approval(tmp_path, truth):
    """An order one line of which waits for an approval (its next status one Settings names) is warned on. A refresh
    of another of its lines, not waiting, keeps the order waiting: the line that waits is still on it, as a whole pull
    of the same lines says (the refresh made it not waiting, and the warning went, B-3287)."""
    from ap_coder.coding.po import po_key
    from ap_coder.erp import jde_settings

    rows = made.pull_rows(truth)["purchase_orders"]
    numbers = [r[0] for r in rows]
    order = next(n for n in numbers if numbers.count(n) >= 2)
    mine = [r for r in rows if r[0] == order]
    key = f"{mine[0][2]}-{mine[0][1]}-{po_key(str(order))}"
    waiting = [_po_line(r, PDNXTR="333") if r is mine[0] else r for r in rows]
    refresh = _po_line(mine[1], PDAOPN=1.25)
    stores = {}
    for name, pulls in (("refreshed", [(waiting, "upsert"), ([refresh], "upsert")]),
                        ("whole", [([refresh if r is mine[1] else r for r in waiting], "replace")])):  # fmt: skip
        store = stores[name] = Store(tmp_path / f"{name}.db")
        settings = jde_settings.load(store)
        settings.po_approval_statuses = ["333"]
        jde_settings.save(store, settings)
        for n, (pull, mode) in enumerate(pulls):
            made.write_pull(tmp_path / f"{name}{n}", "purchase_orders", pull, "00210")
            assert _run(store, tmp_path / f"{name}{n}", mode=mode)["ok"]
    assert stores["whole"].purchase_order(key)["approval_status"] == "333"
    assert stores["refreshed"].purchase_order(key)["approval_status"] == "333"


def _titled_chart(airfare: str, more: bool = False) -> list[list]:
    """A made-up chart of three business units, each with its header and a title account (posting edit N) over the
    expense accounts that follow it; ``more``: a new account under the first unit's title."""
    rows = []
    for n, unit in enumerate(("4101", "4102", "4103")):
        rows += [["00210", unit, None, None, f"Depot {unit}", "1", None, str(700 + n), "CAD", None],
                 ["00210", unit, "7000", None, "TRAVEL COSTS", "4", "N", str(710 + n), "CAD", None]]  # fmt: skip
        if unit == "4101":
            rows.append(["00210", unit, "7110", None, airfare, "6", None, "720", "CAD", None])
            if more:
                rows.append(["00210", unit, "7130", None, "Taxis", "6", None, "722", "CAD", None])
        if unit == "4102":
            rows.append(["00210", unit, "7120", None, "Lodging", "6", None, "721", "CAD", None])
    return rows


def test_a_refresh_of_a_chart_account_keeps_the_title_account_above_it(tmp_path):
    """A refresh by Date Updated holds an account changed or added since without the title account above it (posting
    edit N, a lower level of detail): the account keeps the title it has in the chart (it lost it, and the GL account
    list its category, B-3288), so the chart and its lists are what a whole load of the same chart gives."""
    store, whole = Store(tmp_path / "ap.db"), Store(tmp_path / "whole.db")
    assert _run(store, _chart_pull(tmp_path / "all", _titled_chart("Airfare")), mode="replace")["ok"]
    assert store.chart_lists()[0]["7110"] == ("Airfare", "TRAVEL COSTS")
    final = _titled_chart("Airfare and rail", more=True)
    refresh = [r for r in final if r[2] in ("7110", "7130")]
    assert _run(store, _chart_pull(tmp_path / "refresh", refresh))["ok"]
    assert _run(whole, _chart_pull(tmp_path / "final", final), mode="replace")["ok"]
    assert store.chart_lists()[0]["7110"] == ("Airfare and rail", "TRAVEL COSTS")
    assert store.chart_lists()[0]["7130"] == ("Taxis", "TRAVEL COSTS")
    assert store.chart_accounts() == whole.chart_accounts() and store.chart_lists() == whole.chart_lists()
    again = _run(store, tmp_path / "refresh")
    assert again["ok"] and "changed" not in again["tables"]["chart"], again["tables"]["chart"]


def test_a_refresh_holding_a_title_but_not_the_title_between_it_and_an_account_keeps_the_charts_title(tmp_path):
    """A refresh in account order holds a title account (posting edit N, a lower level of detail) and an account two
    titles below it, but not the title between them that the chart keeps: the account took the refresh file's title
    (the one before it in the file), not the one above it in the chart. Every business unit a refresh touches is now
    named in the order of object and subsidiary over the chart as the refresh leaves it: the chart and its lists are
    what a whole load of the same chart gives (B-3445)."""
    chart = [["00210", "4301", None, None, "Yard 4301", "1", None, "800", "CAD", None],
             ["00210", "4301", "6000", None, "SITE COSTS", "3", "N", "801", "CAD", None],
             ["00210", "4301", "6100", None, "SITE UPKEEP", "4", "N", "802", "CAD", None],
             ["00210", "4301", "6150", None, "Snow removal", "6", None, "803", "CAD", None],
             ["00210", "4301", "6200", None, "Fencing", "6", None, "804", "CAD", None]]  # fmt: skip
    store, whole = Store(tmp_path / "ap.db"), Store(tmp_path / "whole.db")
    assert _run(store, _chart_pull(tmp_path / "all", chart), mode="replace")["ok"]
    assert store.chart_lists()[0]["6150"] == ("Snow removal", "SITE UPKEEP")
    final = [*chart[:3], [*chart[3][:4], "Snow and ice removal", *chart[3][5:]], chart[4]]
    assert _run(store, _chart_pull(tmp_path / "refresh", [final[1], final[3]]))["ok"]
    assert _run(whole, _chart_pull(tmp_path / "final", final), mode="replace")["ok"]
    assert store.chart_lists()[0]["6150"] == ("Snow and ice removal", "SITE UPKEEP")
    assert store.chart_accounts() == whole.chart_accounts() and store.chart_lists() == whole.chart_lists()


def _three_company_chart(truth) -> dict[str, list[list]]:
    """The made-up chart as three companies' charts, each on business units of its own (a letter before the first
    company's), by company."""
    rows = made.pull_rows(truth)["chart"]
    return {company: [[company, f"{mark}{r[1].strip()}", *r[2:]] for r in rows]
            for company, mark in (("00210", ""), ("00220", "B"), ("00230", "C"))}  # fmt: skip


def _cut_in_parts(folder: Path, by_company: dict[str, list[list]], size: int, alone: tuple[int, int]) -> Path:
    """Each company's rows cut every ``size`` rows (so a part begins inside a business unit), the first company's
    rows ``alone`` (start, end) a part of their own, written as files whose name order takes a part of each company
    in turn (one company's parts between another's)."""
    cut = {}
    for company, rows in by_company.items():
        edges = sorted({0, len(rows), *range(size, len(rows), size), *(alone if company == "00210" else ())})
        cut[company] = [rows[a:b] for a, b in itertools.pairwise(edges)]
    n = 0
    for k in range(max(len(parts) for parts in cut.values())):
        for company, parts in cut.items():
            if k < len(parts):
                n += 1
                (written,) = made.write_pull(folder / "out", "chart", parts[k], company, part_rows=100_000)
                written.rename(folder / f"F0901_part{n:03d}.csv")
    return folder


def test_a_chart_in_parts_loaded_as_a_replace_keeps_the_title_account_of_an_account_whose_title_is_in_an_earlier_part(
    tmp_path, truth
):
    """A chart pulled in parts and loaded with --mode replace (by company or not): each part is read with the title
    accounts of its own rows only, so an account whose title account (posting edit N) is in an earlier part, or in
    another company's part before it, was loaded without its category (B-3288 put it back for a refresh only). Three
    companies in 40-row parts taken in turn, one part only title accounts, now load the categories of one whole file:
    the chart, its lists and the pairs asked of it the same (B-3350)."""
    charts = _three_company_chart(truth)
    first = charts["00210"]
    start = next(i for i, r in enumerate(first) if r[2] and r[6] == "N" and first[i + 1][2] and first[i + 1][6] == "N")
    end = next(i for i in range(start, len(first)) if not (first[i][2] and first[i][6] == "N"))
    after = first[end]  # (the first account after the part of title accounts only: its title is in that part)
    assert end - start >= 2 and after[1] == first[start][1] and int(after[5]) > int(first[end - 1][5])
    every = [r for rows in charts.values() for r in rows]
    whole = Store(tmp_path / "whole.db")
    assert _run(whole, _chart_pull(tmp_path / "one", every), mode="replace")["ok"]
    parts = _cut_in_parts(tmp_path / "parts", charts, 40, (start, end))
    plain, by_company = Store(tmp_path / "plain.db"), Store(tmp_path / "by_company.db")
    assert _run(plain, parts, mode="replace")["ok"]
    assert _run(by_company, _chart_pull(tmp_path / "before", every), mode="replace")["ok"]
    two = _cut_in_parts(tmp_path / "two", {c: rows for c, rows in charts.items() if c != "00230"}, 40, (start, end))
    loaded = _run(by_company, two, mode="replace", by_company=True)
    assert loaded["ok"], loaded
    kept = {(r.bu, r.object, r.subsidiary): r.category for r in whole.chart_accounts()}
    assert kept[(after[1].strip(), after[2], after[3] or "")] == first[end - 1][4]
    for store in (plain, by_company):
        assert store.chart_accounts() == whole.chart_accounts()
        assert store.chart_lists() == whole.chart_lists()
        pairs, wanted = store.account_pairs(), whole.account_pairs()
        assert pairs.tally() == wanted.tally() and pairs.offered_codes() == wanted.offered_codes()


def _shuffled_parts(folder: Path, rows: list[list], parts: int) -> Path:
    """``rows`` cut in ``parts`` files of a pull, each written under its rows' first company."""
    size = -(-len(rows) // parts)
    for n in range(parts):
        (written,) = made.write_pull(folder / "out", "chart", rows[n * size : (n + 1) * size], "00210",
                                     part_rows=100_000)  # fmt: skip
        written.rename(folder / f"F0901_part{n + 1:03d}.csv")
    return folder


def test_a_chart_whose_rows_are_not_in_account_order_loads_the_categories_of_the_same_chart_in_order(tmp_path, truth):
    """A report writer's pull of the chart has no order of its own: a business unit's rows shuffled took, as their
    category, the title account (posting edit N) that came before them in the file, not the one above them by object
    and subsidiary, so the GL account list the suggestions read named the wrong category. Three companies' charts
    shuffled in one file (a first load and the card's), in parts (a replace), one company's again by company, and a
    refresh of some business units' rows shuffled now give the chart, its lists and its pairs of the same rows in
    order (B-3433)."""
    import random

    charts = _three_company_chart(truth)
    every = [r for rows in charts.values() for r in rows]
    whole = Store(tmp_path / "whole.db")
    assert _run(whole, _chart_pull(tmp_path / "one", every), mode="replace")["ok"]
    shuffled = list(every)
    random.Random(11).shuffle(shuffled)
    first, card = Store(tmp_path / "first.db"), Store(tmp_path / "card.db")
    assert _run(first, _chart_pull(tmp_path / "shuffled", shuffled))["ok"]
    import openpyxl

    book = openpyxl.Workbook()
    with (tmp_path / "shuffled" / "F0901_00210_P01.csv").open(encoding="utf-8-sig", newline="") as text:
        for row in csv.reader(text):
            book.active.append(row)
    sheet = io.BytesIO()
    book.save(sheet)
    chart_cmd.import_files(card, charts=[(sheet.getvalue(), "", "chart.xlsx")], actor="test")  # (as the card loads it)
    in_parts = Store(tmp_path / "parts.db")
    assert _run(in_parts, _shuffled_parts(tmp_path / "parts", shuffled, 7), mode="replace")["ok"]
    by_company, refreshed = Store(tmp_path / "by_company.db"), Store(tmp_path / "refreshed.db")
    for store in (by_company, refreshed):
        assert _run(store, _chart_pull(tmp_path / f"{store.path.stem} before", every), mode="replace")["ok"]
    company = list(charts["00220"])
    random.Random(12).shuffle(company)
    made.write_pull(tmp_path / "company", "chart", company, "00220")
    assert _run(by_company, tmp_path / "company", mode="replace", by_company=True)["ok"]
    units = {r[1] for r in every[:60]}
    refresh = [r for r in shuffled if r[1] in units]
    assert _run(refreshed, _chart_pull(tmp_path / "refresh", refresh))["ok"]
    wanted = whole.account_pairs()
    for store in (first, card, in_parts, by_company, refreshed):
        assert store.chart_accounts() == whole.chart_accounts(), store.path.name
        assert store.chart_lists() == whole.chart_lists(), store.path.name
        assert store.account_pairs().offered_codes() == wanted.offered_codes(), store.path.name


def test_a_temporary_folder_of_rows_put_together_left_on_windows_is_removed_at_the_next_import_or_upload(
    tmp_path, truth, monkeypatch
):
    """The rows of a voucher apart in a pull are put together through a temporary folder (B-3272); on Windows a file
    of it still held by another program (an antivirus) left the folder, with a company's rows in it, for good. AP
    Coder's own folders older than the longest load are now deleted when the next import, or the page's next upload,
    starts (B-3238's sweep); a folder of another program, or one in use, stays (B-3300)."""
    import os
    import tempfile

    from ap_coder.web.pages import jde_workbook

    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    real = tempfile.TemporaryDirectory._rmtree

    def held(name, ignore_errors=False, *args, **kwargs):  # (a file still held: the folder stays)
        if not ignore_errors:
            raise PermissionError(32, "The process cannot access the file because it is being used by another process")

    monkeypatch.setattr(tempfile.TemporaryDirectory, "_rmtree", staticmethod(held))
    folder = tmp_path / "apart"
    for n, part in enumerate(_scattered(made.pull_rows(truth)["vouchers"], 2, 7), 1):
        (written,) = made.write_pull(folder, "vouchers", part, "00210", part_rows=100_000)
        written.rename(written.with_name(f"F0411_period{n:02d}.csv"))
    assert _run(Store(tmp_path / "ap.db"), folder, chunk_rows=9)["ok"]
    (left,) = temp.iterdir()
    assert left.name.startswith("ap-coder-pull-") and any(left.iterdir()), left
    monkeypatch.setattr(tempfile.TemporaryDirectory, "_rmtree", staticmethod(real))
    other, busy = temp / "someone_elses", temp / "ap-coder-pull-busy"
    other.mkdir()
    long_ago = time.time() - 2 * jde_import.LEFT_FOR
    for path in (left, other):
        os.utime(path, (long_ago, long_ago))
    busy.mkdir()
    sorted_pull = tmp_path / "sorted"
    made.write_pull(sorted_pull, "payment_terms", made.pull_rows(truth)["payment_terms"], "00210")
    assert _run(Store(tmp_path / "ap.db"), sorted_pull)["ok"]
    assert sorted(p.name for p in temp.iterdir()) == ["ap-coder-pull-busy", "someone_elses"]
    os.utime(busy, (long_ago, long_ago))
    jde_workbook._tidy()  # (the page's next upload or Load all)
    assert sorted(p.name for p in temp.iterdir()) == ["someone_elses"]


def test_a_temporary_folder_still_in_use_is_kept_by_the_sweep_however_old_its_date(tmp_path, truth, monkeypatch):
    """A temporary folder's date is set when it is made; a load of a large table can take longer than the hour the
    sweep waits, and a second import or upload started meanwhile deleted the running import's folder, its read-back
    then failing. A folder in use now has its date kept fresh while it is in use, so the sweep, made to run with the
    folder looking an hour and more old, leaves it and the import loads (B-3317)."""
    import os
    import tempfile

    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setattr(jde_import, "FRESH_EVERY", 0.02, raising=False)
    long_ago = time.time() - 2 * jde_import.LEFT_FOR
    cut, swept = jde_import._cut, []

    def meanwhile(folder: Path) -> None:  # (the folder made to look old, then a second import's sweep)
        os.utime(folder, (long_ago, long_ago))
        for _ in range(200):
            if folder.stat().st_mtime > long_ago + 60:
                break
            time.sleep(0.01)
        jde_import.tidy()
        swept.append(folder.exists())

    def slow_cut(run, group, rows_in):
        for n, chunk in enumerate(cut(run, group, rows_in)):
            if n == 0 and not swept and (held := list(temp.glob(f"{jde_import.PULL_TEMP}*"))):
                meanwhile(held[0])
            yield chunk

    monkeypatch.setattr(jde_import, "_cut", slow_cut)
    folder = tmp_path / "apart"
    rows = made.pull_rows(truth)["gl_lines"]
    for n, part in enumerate(_scattered(rows, 2, 11), 1):
        (written,) = made.write_pull(folder, "gl_lines", part, "00210", part_rows=100_000)
        written.rename(written.with_name(f"F0911_period{n:02d}.csv"))
    whole = Store(tmp_path / "whole.db")
    assert _run(whole, made.write_pull(tmp_path / "sorted", "gl_lines", rows, "00210")[0].parent)["ok"]
    store = Store(tmp_path / "ap.db")
    result = _run(store, folder, chunk_rows=9)
    assert swept == [True] and result["ok"], (swept, result["tables"])
    assert _kept(store) == _kept(whole) and _kept(store)[1]
    with jde_import.in_use(jde_import.PAGE_TEMP) as page:  # (the page's folder of an upload's files: the same)
        meanwhile(Path(page))
    assert swept == [True, True] and not list(temp.iterdir())


def test_a_gl_pull_without_line_numbers_whose_overlapping_files_repeat_a_row_says_how_many_repeat(tmp_path, truth):
    """G/L lines without the line number in two files that overlap: the second holds again every line of a document
    of the first. Its rows are apart in the pull, put together and loaded (B-3298), so each repeat became a second
    line and the document no longer balances, nothing said. The load now says how many rows repeat another of their
    document exactly and that the line number column would tell a repeat from a second line; nothing is refused or
    dropped (B-3318)."""
    rows = made.pull_rows(truth)["gl_lines"]
    doc = next(row[0] for n, row in enumerate(rows) if rows[n + 1][0] == row[0])
    again = [row for row in rows if row[0] == doc]
    half = len(rows) // 2
    folder = tmp_path / "overlap"
    for n, part in enumerate((rows[:half], [*again, *rows[half:]]), 1):
        (written,) = made.write_pull(folder, "gl_lines", part, "00210", part_rows=100_000)
        _without(written, "Line Number").rename(written.with_name(f"F0911_period{n:02d}.csv"))
    store = Store(tmp_path / "ap.db")
    result = _run(store, folder, chunk_rows=9)
    table = result["tables"]["journal"]
    said = " ".join(table["warnings"])
    assert result["ok"] and table["read"] == len(rows) + len(again), table
    assert f"{len(again)} rows of documents put together repeat another row of their document exactly" in said, said
    assert "The line number column (F0911 JELN) would tell a repeat from a second line" in said, said
    (kept,) = [d for d in _kept(store)[1] if d[0] == str(doc)]  # (each repeat a line of its own: nothing dropped)
    amount = [name for name, _title in made.BUILD_SHEET["gl_lines"]].index("GLAA")
    assert kept[2:] == (2 * len(again), round(2 * sum(row[amount] for row in again), 2)), kept
    sorted_ = tmp_path / "sorted"
    for written in made.write_pull(sorted_, "gl_lines", rows, "00210", part_rows=100_000):
        _without(written, "Line Number")
    plain = _run(Store(tmp_path / "plain.db"), sorted_)["tables"]["journal"]
    assert "repeat" not in " ".join(plain["warnings"] + plain["said"]), plain


@pytest.mark.parametrize("dry_run", [False, True])
def test_what_a_table_kept_of_its_documents_is_let_go_before_the_next_table_is_read(store, pull, monkeypatch,
                                                                                    dry_run):  # fmt: skip
    """B-3289: a large group's whole pull in one run (a scheduled task's): the voucher list's and the G/L lines'
    documents, their G/L dates and their order kept while each loads (221,000 documents) were still held while the
    open PO lines, read whole, loaded after them: 1,112 MB at the peak. Each table's are let go once the next table
    is read, in a dry run too (the open PO lines' own first pass aside: B-3310)."""
    held = []
    lines_said = jde_import._lines_said

    def at_the_orders(run, key, parts):
        if key == "purchase_orders":
            held.append((dict(run.groups), dict(run.dated), dict(run.dates), set(run.checked) - {key}))
        return lines_said(run, key, parts)

    load_orders = jde_import.REPORTS["purchase_orders"].load

    def loading_orders(run, table, parts):
        held.append((dict(run.groups), dict(run.dated), dict(run.dates), set(run.checked) - {"purchase_orders"}))
        return load_orders(run, table, parts)

    monkeypatch.setattr(jde_import, "_lines_said", at_the_orders)
    monkeypatch.setitem(jde_import.REPORTS, "purchase_orders",
                        jde_import.Report("purchase_orders", "pos", ("F4311",), loading_orders))  # fmt: skip
    result = _run(store, pull, dry_run=dry_run)
    assert result["ok"], result
    assert held == [({}, {}, {}, set())]


def test_the_g_l_lines_chunks_read_the_vendor_master_and_the_chart_once_a_run_and_again_when_either_changes(
    tmp_path, truth, pull, monkeypatch
):
    """The G/L lines loaded in many chunks compare each with the vendor master's supplier numbers and the chart's
    codes read once for the run, not twice and once a chunk (a large group's 50,000 suppliers and 1,000,000 chart
    rows read again for each of 200 chunks); what is said is the same. What they are compared with is read again
    once either changes, so a refresh of the masters in the same run is seen (B-3296)."""
    from ap_coder.ops import journal_cmd

    whole = Store(tmp_path / "whole.db")
    for table in ("chart", "suppliers"):
        assert _run(whole, pull, only=[table])["ok"]
    expected = _run(whole, pull, only=["journal"], chunk_rows=40)
    reads = {"suppliers": 0, "chart": 0}
    ids, codes = Store.master_vendor_ids, Store.chart_codes

    def counted_ids(self):
        reads["suppliers"] += 1
        return ids(self)

    def counted_codes(self):
        reads["chart"] += 1
        return codes(self)

    monkeypatch.setattr(Store, "master_vendor_ids", counted_ids)
    monkeypatch.setattr(Store, "chart_codes", counted_codes)
    store = Store(tmp_path / "ap.db")
    for table in ("chart", "suppliers"):
        assert _run(store, pull, only=[table])["ok"]
    reads.update(suppliers=0, chart=0)
    result = _run(store, pull, only=["journal"], chunk_rows=40)
    assert result["ok"], result
    assert result["tables"]["journal"]["said"] == expected["tables"]["journal"]["said"]
    assert len([line for line in result["tables"]["journal"]["said"] if "(rows " in line]) > 5
    assert reads == {"suppliers": 0, "chart": 1}  # (what a chunk says of its suppliers is not worked out: B-3312)
    masters = journal_cmd.Masters().of(store)
    assert "10023" not in masters.known
    store.import_vendor_master([{"vendor_name": "Quillfeather Paving Ltd", "erp_id": "10023"}], actor="test")
    assert "10023" in masters.of(store).known


def test_a_pull_of_many_parts_is_discovered_folding_each_column_name_once(tmp_path, truth):
    """``discover`` tells each of a pull's parts by its column names, comparing every alias of every field with each
    file's names and the rows under them: a pull's parts share their names, so each text is folded once a process,
    not again for every part (380 parts: 2,600,000 folded, 7 s of each run; B-3301)."""
    from ap_coder.core import headers

    made.pull_csvs(tmp_path / "pull", truth, part_rows=20)
    headers._folded.cache_clear()
    parts, _unknown = jde_import.discover([str(tmp_path / "pull")])
    assert len(parts) > 40
    found = headers._folded.cache_info()
    assert found.misses * 20 < found.hits, found


def test_a_pull_keeps_what_the_past_coding_and_the_chart_give_as_wholes_once_loaded(tmp_path, pull):
    """Once a pull is loaded, what the supplier prior reads of the past coding as a whole and the chart's codes and
    business units offered are worked out once and kept in the database under their stamps, so the first invoice
    after the load opens as the next ones do; a dry run keeps nothing (B-3306)."""
    from ap_coder.ai import supplier_prior
    from ap_coder.core.store import chart_index

    store = Store(tmp_path / "ap.db")
    assert _run(store, pull, dry_run=True)["ok"] and not store.learned_stamps()
    assert _run(store, pull)["ok"]
    kept = store.learned_stamps()
    journal = supplier_prior._stamp_text(store.prior_stamp("")[:3])
    assert {kept[what] for what in (supplier_prior.NAMES, supplier_prior.OFFICES, supplier_prior.LATEST,
                                    supplier_prior.BOOK)} == {journal}  # fmt: skip
    assert chart_index.OFFERED in kept
    fresh = chart_index.IndexedPairs(store, store.account_pairs().settings)
    offered = (fresh.offered_codes(), tuple(fresh.business_units()))
    with store._conn() as conn:
        assert chart_index._offered_kept(conn, kept[chart_index.OFFERED]) == offered


def _orders_state(store: Store) -> list[tuple]:
    """Every order kept with its lines, as the store has them (their times of update aside)."""
    out = []
    with store._conn() as conn:
        keys = [row[0] for row in conn.execute("SELECT po_key FROM purchase_orders ORDER BY po_key")]
    for key in keys:
        head, lines = _order_kept(store, key)
        out.append((key, tuple(sorted(head.items())), tuple(lines)))
    return out


@pytest.mark.parametrize("mode", ["upsert", "replace"])
def test_the_open_po_lines_load_an_order_at_a_time_kept_as_the_same_lines_read_whole(tmp_path, truth, monkeypatch,
                                                                                   mode):  # fmt: skip
    """The open PO lines of a pull's CSV parts were read whole, every line held at once (a large group's 200,000:
    881 MB, the peak of a whole run). They are read an order at a time now, as the voucher list is: the store is given
    a chunk of whole orders at a time, never more than the chunk's rows, an order's lines apart in two files put
    together; their line numbers written without their decimal point are told from the whole pull (B-3227, B-3256).
    What is kept and said is what the same lines loaded whole give, in both modes: a replace closes the open orders it
    no longer lists, once, from the whole pull (D-344; B-3310)."""
    rows = made.pull_rows(truth)["purchase_orders"]
    line = _PO.index("PDLNID")
    raw = [_po_line(r, PDDOCO=r[0] + 1000 * k, PDLNID=str(int(float(r[line][0] if isinstance(r[line], tuple)
                                                                    else r[line]) * 1000)))
           for k in range(4) for r in rows]  # (four times the orders, each line 1000 for 1.000)  # fmt: skip
    gone = _po_line(rows[0], PDDOCO="990001")  # (an open order only kept before: a replace closes it)
    whole, streamed = Store(tmp_path / "whole.db"), Store(tmp_path / "streamed.db")
    for store in (whole, streamed):
        made.write_pull(tmp_path / f"before {store.path.stem}", "purchase_orders", [gone, *raw[:4]], "00210")
        assert _run(store, tmp_path / f"before {store.path.stem}")["ok"]
    sheet = made._book([("Sheet1", made._titles("purchase_orders"), raw, None)])  # (a workbook: read whole, as before)
    (tmp_path / "book").mkdir()
    (tmp_path / "book" / "F4311_orders.xlsx").write_bytes(sheet)
    expected = _run(whole, tmp_path / "book", mode=mode, yes=True)
    assert expected["ok"], expected
    folder = tmp_path / "parts"
    for n, part in enumerate(_scattered(raw, 3, 7), 1):
        (written,) = made.write_pull(tmp_path / f"p{n}", "purchase_orders", part, "00210", part_rows=100_000)
        folder.mkdir(exist_ok=True)
        written.rename(folder / f"F4311_period{n:02d}.csv")
    given: list[int] = []
    load = Store.import_purchase_orders

    def counted(self, rows, *args, **named):
        given.append(len(rows))
        return load(self, rows, *args, **named)

    monkeypatch.setattr(Store, "import_purchase_orders", counted)
    result = _run(streamed, folder, mode=mode, yes=True, chunk_rows=7)
    assert result["ok"], result
    assert len(given) > 3 and max(given) <= 7 + 4, given  # (a chunk's whole orders: 7 rows, or one longer order)
    assert _orders_state(streamed) == _orders_state(whole)
    assert result["tables"]["pos"]["said"] == expected["tables"]["pos"]["said"]
    assert any("without their decimal point" in line for line in result["tables"]["pos"]["said"])
    assert (streamed.purchase_order("00210-OP-990001")["status"] == "closed") == (mode == "replace")


def test_open_po_lines_that_stop_part_way_after_some_orders_were_written_are_recorded_as_a_change_of_the_pos(
    tmp_path, truth, monkeypatch
):
    """The open PO lines of a pull's CSV parts load an order at a time, each chunk kept as it is written. One that
    stopped after a chunk was written (a part that can't be read again) kept those orders without recording their
    load: no "Purchase orders imported" in Activity, and the count of changes to the POs that the queue's checks are
    kept under left as it was, so they went on reading the POs as before the load. What was written is recorded
    (B-3324)."""
    made.write_pull(tmp_path / "pull", "purchase_orders", made.pull_rows(truth)["purchase_orders"], "00210")
    store = Store(tmp_path / "x.db")
    read = jde_loads.order_rows
    calls: list[int] = []

    def stops(*args, **named):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("the second part could not be read again")
        return read(*args, **named)

    monkeypatch.setattr(jde_loads, "order_rows", stops)
    result = _run(store, tmp_path / "pull", chunk_rows=7)
    assert not result["ok"] and store.open_po_count() > 0
    assert store.get_setting("masters_version")
    (event,) = store.events(actions=["pos_imported"])
    assert event["detail"]["orders"] == store.open_po_count()


def test_a_pull_chunk_of_g_l_lines_asks_the_chart_nothing_of_its_accounts_and_says_its_load_as_before(
    tmp_path, truth, pull, monkeypatch
):
    """Each chunk of a pull's G/L lines worked out what a page shows of a journal file (its vouchers kept before, its
    amounts, its suppliers in the vendor master, its accounts' status in the chart, twice), which nobody reads of a
    chunk: a large group's chart was asked a million times, the load slower the larger the chart (282 s for
    2,000,000 lines, 51 s for 600,000). It is not worked out for a chunk now; what each says is the same (B-3312)."""
    from ap_coder.core.store.chart_index import IndexedPairs

    whole = Store(tmp_path / "whole.db")
    for table in ("chart", "suppliers"):
        assert _run(whole, pull, only=[table])["ok"]
    expected = _run(whole, pull, only=["journal"], chunk_rows=40)
    asked = []
    status = IndexedPairs.status

    def counted(self, *args):
        asked.append(args)
        return status(self, *args)

    monkeypatch.setattr(IndexedPairs, "status", counted)
    store = Store(tmp_path / "ap.db")
    for table in ("chart", "suppliers"):
        assert _run(store, pull, only=[table])["ok"]
    asked.clear()
    result = _run(store, pull, only=["journal"], chunk_rows=40)
    assert result["ok"] and result["tables"]["journal"] == expected["tables"]["journal"]
    assert not asked


def _pages(folder: Path, key: str, table: str, pages: list[list]) -> Path:
    """A table's rows as the pages of a pull, one file each (``F0911_page01.csv``, ...)."""
    for n, page in enumerate(pages, 1):
        (written,) = made.write_pull(folder / f"p{n}", key, page, "00210", part_rows=100_000)
        folder.mkdir(exist_ok=True)
        written.rename(folder / f"{table}_page{n:02d}.csv")
    return folder


def _first_of_several(rows: list[list]) -> tuple[int, int]:
    """Where the rows of the first document of several rows start and end in a table's rows."""
    first = next(n for n, row in enumerate(rows) if rows[n + 1][:3] == row[:3])
    return first, first + sum(row[:3] == rows[first][:3] for row in rows)


def test_g_l_lines_two_overlapping_pages_give_twice_are_one_line_each_and_another_ledgers_kept_apart(tmp_path, truth):
    """A pull in pages of 10,000 rows whose two pages overlap gives some G/L lines twice, each with its own key (the
    document, its G/L date, line number and ledger type: F0911's, J-29): the document was kept with those lines twice
    and nothing said. Each is one line now, the last read, and the load says how many rows repeated. A foreign
    voucher's lines of the foreign currency ledger (CA) under the same line numbers are never taken for repeats of the
    actual amounts' (AA), and are left out as before (J-28), the document kept as its rows read once (B-3325)."""
    rows = made.pull_rows(truth)["gl_lines"]
    names = [name for name, _title in made.BUILD_SHEET["gl_lines"]]
    ledger, amount = names.index("GLLT"), names.index("GLAA")
    first, end = _first_of_several(rows)
    foreign = [
        [*row[:amount], round(row[amount] * 0.75, 2), *row[amount + 1 : ledger], "CA"] for row in rows[first:end]
    ]
    clean = Store(tmp_path / "clean.db")
    assert _run(clean, _pages(tmp_path / "clean", "gl_lines", "F0911", [rows]))["ok"]
    store = Store(tmp_path / "ap.db")
    pages = [[*rows[:end], *foreign], rows[first:]]  # (the second page starts again at the document's first line)
    result = _run(store, _pages(tmp_path / "pull", "gl_lines", "F0911", pages), chunk_rows=9)
    table = result["tables"]["journal"]
    words = " ".join(table["said"] + table["warnings"])
    assert result["ok"] and table["read"] == len(rows) + 2 * (end - first), table
    assert _kept(store) == _kept(clean)
    assert f"{end - first} rows repeat a row of the same key read before" in words, words  # (not the CA rows)


def test_one_g_l_row_given_twice_is_said_in_the_singular(tmp_path, truth):
    """One G/L row given again by an overlapping page was said as "1 row repeat a row" (B-3325's count); one row
    repeats a row now, and two rows repeat one (B-3391)."""
    rows = made.pull_rows(truth)["gl_lines"]
    store = Store(tmp_path / "ap.db")
    result = _run(store, _pages(tmp_path / "pull", "gl_lines", "F0911", [rows[:9], rows[8:]]))
    said = " ".join(result["tables"]["journal"]["said"])
    assert result["ok"] and "1 row repeats a row of the same key read before" in said, said


def test_a_voucher_list_pay_item_given_twice_by_overlapping_pages_is_one_the_last_read(tmp_path, truth):
    """The voucher list's pages overlapping: a pay item given twice by its own key (company, type, document, pay item
    and extension: F0411's, J-29) was counted once, the first read kept, nothing said. The last read is kept now, as a
    later pull's row would be, and the load says how many rows repeated (B-3325)."""
    rows = made.pull_rows(truth)["vouchers"]
    names = [name for name, _title in made.BUILD_SHEET["vouchers"]]
    gross = names.index("RPAG")
    first, end = _first_of_several(rows)
    later = [list(row) for row in rows[first:]]
    later[0][gross] = round(later[0][gross] + 12.34, 2)  # (changed between the two pages' reads)
    store = Store(tmp_path / "ap.db")
    result = _run(store, _pages(tmp_path / "pull", "vouchers", "F0411", [rows[:end], later]), chunk_rows=9)
    table = result["tables"]["vouchers"]
    assert result["ok"] and table["read"] == len(rows) + end - first, table
    expected = round(sum(row[gross] for row in rows[first:end]) + 12.34, 2)
    key = f"{rows[first][2]}-{rows[first][1]}-{rows[first][0]}"
    assert dict(_kept(store)[0])[key] == expected, _kept(store)[0]
    assert f"{end - first} rows repeat a row of the same key read before" in " ".join(table["said"]), table


def test_open_po_lines_given_twice_by_overlapping_pages_are_one_line_each_said(tmp_path, truth):
    """The open PO lines' pages overlapping: a line given twice by its own key (order, type, company, suffix and line
    number: F4311's, J-29) is one line of its order, the last read, and the load says how many rows repeated
    (B-3325)."""
    rows = made.pull_rows(truth)["purchase_orders"]
    first, end = _first_of_several(rows)
    clean = Store(tmp_path / "clean.db")
    assert _run(clean, _pages(tmp_path / "clean", "purchase_orders", "F4311", [rows]))["ok"]
    store = Store(tmp_path / "ap.db")
    result = _run(store, _pages(tmp_path / "pull", "purchase_orders", "F4311", [rows[:end], rows[first:]]),
                  chunk_rows=3)  # fmt: skip
    table = result["tables"]["pos"]
    assert result["ok"], table
    assert _orders_state(store) == _orders_state(clean)
    assert f"{end - first} rows repeat a row of the same key read before" in " ".join(table["said"]), table


def test_rows_whose_own_pay_item_or_line_number_is_blank_are_never_taken_for_repeats(tmp_path, truth):
    """A row's own key within its group starts with its pay item (F0411) or line number (F4311); its extension or the
    order's suffix alone is not a key. Rows of one voucher with the pay item blank, or of one order with the line
    number blank, were taken for repeats of each other by their extension or suffix alone and all but the last
    dropped, said as repeats: the voucher's gross came out as one pay item's, the order lost its other lines. They
    are each kept, as before overlapping pages were told apart, and nothing is said of repeats (B-3338)."""
    said = []
    vouchers = made.pull_rows(truth)["vouchers"]
    names = [name for name, _title in made.BUILD_SHEET["vouchers"]]
    item, gross = names.index("RPSFX"), names.index("RPAG")
    first, end = _first_of_several(vouchers)
    blank = [[*row[:item], "", *row[item + 1 :]] if first <= n < end else row for n, row in enumerate(vouchers)]
    store = Store(tmp_path / "vouchers.db")
    result = _run(store, _pages(tmp_path / "vouchers", "vouchers", "F0411", [blank]))
    said += result["tables"]["vouchers"]["said"]
    key = f"{vouchers[first][2]}-{vouchers[first][1]}-{vouchers[first][0]}"
    assert result["ok"] and dict(_kept(store)[0])[key] == round(sum(row[gross] for row in vouchers[first:end]), 2)

    lines = made.pull_rows(truth)["purchase_orders"]
    names = [name for name, _title in made.BUILD_SHEET["purchase_orders"]]
    number = names.index("PDLNID")
    first, end = _first_of_several(lines)
    blank = [[*row[:number], "", *row[number + 1 :]] if first <= n < end else row for n, row in enumerate(lines)]
    store = Store(tmp_path / "orders.db")
    result = _run(store, _pages(tmp_path / "orders", "purchase_orders", "F4311", [blank]), chunk_rows=3)
    said += result["tables"]["pos"]["said"]
    with store._conn() as conn:
        kept = conn.execute("SELECT COUNT(*) FROM po_lines").fetchone()[0]
    assert result["ok"] and kept == len(lines), (kept, len(lines))
    assert not [text for text in said if "repeat" in text], said


def _voucher_rows(folder: Path, rows: list[tuple[str, str, str]]) -> Path:
    """A voucher list of one made-up voucher (company 00210, PV 700412, supplier 10023): (pay item, gross, void
    flag) a row."""
    titles = made.report("vouchers", [], True)[0]
    folder.mkdir(parents=True)
    with (folder / "F0411_00210_P01.csv").open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(titles)
        for item, gross, void in rows:
            row = dict.fromkeys(titles, "")
            row.update({"Doc Co": "00210", "Doc Type": "PV", "Document Number": "700412", "Pay Item": item,
                        "Pay Ext": "0", "Supplier Number": "10023", "Supplier Number Desc": "MADE UP SUPPLY LTD",
                        "Invoice Number": "MU-5531", "Invoice Date": "03/09/2026", "G/L Date": "03/10/2026",
                        "Due Date": "04/08/2026", "Gross Amount": gross, "Open Amount": gross, "Curr Code": "CAD",
                        "Batch Number": "61207", "Void Flag": void})  # fmt: skip
            writer.writerow([row[t] for t in titles])
    return folder


def _two_loads_at_once(monkeypatch, owner, name: str, db: Path, first: Path, second: Path,
                       lock: bool = False) -> dict[str, dict]:  # fmt: skip
    """``first`` loaded in a thread that pauses once it has read what is kept (``owner.name``), ``second`` loaded
    meanwhile in a thread of its own (its own connection), then the first let go: each one's result (``Busy`` when
    refused). Unless ``lock``, the lock of one load at a time (D-399) is set aside here, so that what keeps both
    changes is the store's own write lock (B-3351)."""
    import contextlib
    import threading

    from ap_coder.core import import_lock

    if not lock:
        monkeypatch.setattr(import_lock, "held", lambda *_args, **_kwargs: contextlib.nullcontext())
    real = getattr(owner, name)
    paused, go, out = threading.Event(), threading.Event(), {}

    def slow(*args, **kwargs):
        found = real(*args, **kwargs)
        if threading.current_thread().name == "first":
            paused.set()
            go.wait(20)
        return found

    monkeypatch.setattr(owner, name, staticmethod(slow) if isinstance(owner.__dict__[name], staticmethod) else slow)

    def load(which: str, folder: Path) -> None:
        try:
            out[which] = _run(Store(db), folder)
        except import_lock.Busy as exc:
            out[which] = exc

    one = threading.Thread(target=load, args=("first", first), name="first")
    one.start()
    assert paused.wait(20)
    two = threading.Thread(target=load, args=("second", second), name="second")
    two.start()
    two.join(1.0)  # (it may run to its end while the first is paused, or wait for the first's write)
    go.set()
    one.join(30)
    two.join(30)
    return out


def test_two_voucher_list_refreshes_loaded_at_once_keep_both_their_pay_item_changes(tmp_path, monkeypatch):
    """Two refreshes of one voucher loaded at the same moment (the page's Load all and a scheduled jde import): each
    merged the voucher's pay items kept, read outside the transaction that wrote it, so the one that wrote last put
    back the pay item the other had changed: a void lost, the gross wrong in the duplicate check. The read of the
    pay items kept and the write are now one transaction (B-3351)."""
    from ap_coder.core.store import register

    db = tmp_path / "ap.db"
    base = _voucher_rows(tmp_path / "base", [("001", "120.00", ""), ("002", "240.00", ""), ("003", "360.00", "")])
    assert _run(Store(db), base)["ok"]
    first = _voucher_rows(tmp_path / "first", [("001", "180.00", "")])  # (pay item 1's gross changed)
    second = _voucher_rows(tmp_path / "second", [("003", "360.00", "V")])  # (pay item 3 voided)
    out = _two_loads_at_once(monkeypatch, register.RegisterMixin, "erp_pay_items", db, first, second)
    assert out["first"]["ok"] and out["second"]["ok"], out
    ((bill,),) = [Store(db).erp_register()]
    assert bill["total"] == pytest.approx(420.00), bill  # (180.00 + 240.00, pay item 3 voided)


def test_two_voucher_list_refreshes_at_once_with_the_lock_load_one_and_refuse_the_other_until_it_is_done(
    tmp_path, monkeypatch
):
    """With the lock of one load at a time in place as well as the store's own write lock (D-399, B-3351), of two
    refreshes of one voucher started at the same moment one loads and the other is refused, saying who is loading,
    and changes nothing; run again afterwards, it loads, and both changes are kept."""
    from ap_coder.core import import_lock
    from ap_coder.core.store import register

    db = tmp_path / "ap.db"
    base = _voucher_rows(tmp_path / "base", [("001", "130.00", ""), ("002", "250.00", ""), ("003", "370.00", "")])
    assert _run(Store(db), base)["ok"]
    first = _voucher_rows(tmp_path / "first", [("001", "190.00", "")])  # (pay item 1's gross changed)
    second = _voucher_rows(tmp_path / "second", [("003", "370.00", "V")])  # (pay item 3 voided)
    out = _two_loads_at_once(monkeypatch, register.RegisterMixin, "erp_pay_items", db, first, second, lock=True)
    assert out["first"]["ok"], out
    assert isinstance(out["second"], import_lock.Busy) and "Test has been loading" in str(out["second"]), out
    ((bill,),) = [Store(db).erp_register()]
    assert bill["total"] == pytest.approx(810.00), bill  # (190.00 + 250.00 + 370.00: the void not loaded)
    assert _run(Store(db), second)["ok"]
    ((bill,),) = [Store(db).erp_register()]
    assert bill["total"] == pytest.approx(440.00), bill  # (190.00 + 250.00, pay item 3 voided)


def test_two_po_line_refreshes_of_one_order_loaded_at_once_keep_both_their_line_changes(tmp_path, truth, monkeypatch):
    """Two refreshes of different lines of one order loaded at the same moment: each merged the order's lines kept,
    read before its transaction took the write lock, so the one that wrote last put back the line the other had
    changed. The order's lines kept are now read under the write lock (B-3351)."""
    import dataclasses

    from ap_coder.coding.po import po_key
    from ap_coder.core.store import purchasing

    db = tmp_path / "ap.db"
    lines = made.open_po_lines(truth)
    order = next(o for o in sorted({li.order for li in lines}) if sum(li.order == o for li in lines) > 1)
    one, two = [li for li in lines if li.order == order][:2]
    assert _run(Store(db), _orders_pull(tmp_path / "all", truth, lines))["ok"]
    first = _orders_pull(tmp_path / "first", truth, [dataclasses.replace(one, description="Gravel - first change")])
    second = _orders_pull(tmp_path / "second", truth, [dataclasses.replace(two, description="Rebar - second change")])
    out = _two_loads_at_once(monkeypatch, purchasing.PurchasingMixin, "_merged_lines", db, first, second)
    assert out["first"]["ok"] and out["second"]["ok"], out
    described = {li["description"] for li in Store(db).purchase_order(po_key(order))["lines"]}
    assert {"Gravel - first change", "Rebar - second change"} <= described, described


def test_the_guides_say_a_long_report_needs_no_sorting_and_a_voucher_list_card_adds_to_the_list(tmp_path, truth):
    """The guide said to sort a long report or have it refused whole, and that a newer voucher list on its card
    replaces the older one: the rows of a voucher apart in a pull are put together (B-3272, B-3298), and the card adds
    a list to the one loaded unless Replace is ticked. A voucher's rows in two parts, a part of another voucher
    between, load; the guides say what the code does (B-3352)."""
    from tests.conftest import ROOT

    rows = made.pull_rows(truth)["vouchers"]
    several = next(r[:3] for r in rows if sum(o[:3] == r[:3] for o in rows) > 1)  # (a voucher of several pay items)
    first = [r for r in rows if r[:3] != several or r is next(o for o in rows if o[:3] == several)]
    later = [r for r in rows if r[:3] == several and r not in first]
    for n, part in enumerate((first, later), 1):
        (written,) = made.write_pull(tmp_path / "out", "vouchers", part, "00210", part_rows=100_000)
        (tmp_path / "pull").mkdir(exist_ok=True)
        written.rename(tmp_path / "pull" / f"F0411_part{n}.csv")
    whole = Store(tmp_path / "whole.db")
    made.write_pull(tmp_path / "one", "vouchers", rows, "00210", part_rows=100_000)
    assert _run(whole, tmp_path / "one")["ok"]
    store = Store(tmp_path / "ap.db")
    assert _run(store, tmp_path / "pull")["ok"]
    assert sorted(store.erp_register(), key=repr) == sorted(whole.erp_register(), key=repr)
    guide = " ".join((ROOT / "docs/PROTOTYPE.md").read_text(encoding="utf-8").split())
    assert "or it is refused, nothing of it loaded" not in guide and "a long report needs no sorting" in guide
    assert "voucher list replaces the older one" not in guide and "newer voucher list is added to the one" in guide
    reference = " ".join((ROOT / "docs/JDE_E1.md").read_text(encoding="utf-8").split())
    assert "sorted by the table's key" not in reference and "their rows need no order" in reference


def _synced(store: Store, gross: str, key: str = "00210-PV-700412-001") -> None:
    """The JD Edwards sync's read of the made-up voucher of ``_voucher_rows``: one row for the whole voucher, its
    ``Key`` as the read orchestration gives it (company, type, document and pay item)."""
    from ap_coder.erp import jde_sync

    found = [{"key": key, "company": "00210", "doc_type": "PV", "document": "700412", "an8": "10023",
              "supplier_name": "MADE UP SUPPLY LTD", "invoice_number": "MU-5531", "invoice_date": "2026-03-09",
              "gross": gross}]  # fmt: skip
    store.import_jde_vouchers(jde_sync.voucher_rows(found, {}), seen=time.time_ns() // 1_000_000)


def test_a_voucher_the_sync_keeps_whole_and_a_pull_by_pay_item_are_one_voucher_in_either_order(tmp_path):
    """The JD Edwards sync kept a voucher under its read's Key (company, type, document and pay item), a pull under
    the voucher's own (company, type, document: J-29), so the same voucher read both ways was two: its bill counted
    as entered twice in the duplicate audit, or two bills once a refresh changed a pay item. And the sync's whole
    voucher written over a pull's took its pay items away, so a later refresh of one pay item made the voucher that
    pay item alone. Now both keep it by its own key, a voucher kept under the read's Key moves to it, and the sync
    keeps the pay items kept while the gross they add up to is its own (B-3353)."""
    pay_items = [("001", "275.40", ""), ("002", "318.60", "")]  # (594.00)
    for first in ("sync", "pull"):
        store = Store(tmp_path / f"{first}.db")
        if first == "sync":
            _synced(store, "594.00")
            assert _run(store, _voucher_rows(tmp_path / f"{first}_whole", pay_items))["ok"]
        else:
            assert _run(store, _voucher_rows(tmp_path / f"{first}_whole", pay_items))["ok"]
            _synced(store, "594.00")
        ((bill,),) = [store.erp_register()]
        assert (bill["total"], bill["copies"], store.erp_register_repeats()) == (594.00, 1, 0), first
        assert len(store.in_erp("MADE UP SUPPLY LTD", "MU-5531", 594.00, "10023")) == 1
        assert _run(store, _voucher_rows(tmp_path / f"{first}_refresh", [("002", "402.15", "")]))["ok"]
        ((bill,),) = [store.erp_register()]
        assert (bill["total"], bill["copies"]) == (pytest.approx(677.55), 1), first  # (275.40 + 402.15)
    kept = Store(tmp_path / "kept.db")  # (kept under the read's Key by the build before, then a pull of it)
    before = {"key": "00210-PV-700412-001", "vendor_name": "MADE UP SUPPLY LTD", "an8": "10023",
              "invoice_number": "MU-5531", "invoice_date": "2026-03-09", "total": 594.00}  # fmt: skip
    kept.import_jde_vouchers([before], seen=1)
    assert _run(kept, _voucher_rows(tmp_path / "kept_whole", pay_items))["ok"]
    ((bill,),) = [kept.erp_register()]
    assert (bill["total"], bill["copies"], kept.erp_register_repeats()) == (594.00, 1, 0)


def test_a_nul_or_a_lone_carriage_return_inside_a_quoted_field_reads_the_same_put_together_as_in_one_file(
    tmp_path, monkeypatch
):
    """A pull whose vouchers' rows are apart (each voucher's second pay item in a later file) is put together through
    temporary CSV files (B-3272); a NUL or a lone carriage return inside a quoted field of it is written there and
    read back as it was (the csv module reads a NUL since Python 3.11, and quotes a field holding a carriage return),
    so the pull loads as the same rows in one file do, nothing refused."""
    titles = made.report("vouchers", [], True)[0]

    def row(document: str, item: str, gross: str, name: str, number: str) -> list[str]:
        cells = dict.fromkeys(titles, "")
        cells.update({"Doc Co": "00210", "Doc Type": "PV", "Document Number": document, "Pay Item": item,
                      "Pay Ext": "0", "Supplier Number": "10023", "Supplier Number Desc": name,
                      "Invoice Number": number, "Invoice Date": "07/21/2026", "G/L Date": "07/22/2026",
                      "Gross Amount": gross, "Open Amount": gross, "Curr Code": "CAD"})  # fmt: skip
        return [cells[t] for t in titles]

    first = [row("700731", "001", "212.40", "MADE UP\x00 SUPPLY LTD", "MU-7731"),
             row("700732", "001", "48.15", "MADE UP SUPPLY\r LTD", "MU-77\r32")]  # fmt: skip
    later = [row("700731", "002", "31.60", "MADE UP\x00 SUPPLY LTD", "MU-7731"),
             row("700732", "002", "6.85", "MADE UP SUPPLY\r LTD", "MU-77\r32")]  # fmt: skip

    def pull(folder: Path, parts: list[list[list[str]]]) -> Path:
        folder.mkdir()
        for n, rows in enumerate(parts, 1):
            with (folder / f"F0411_00210_P{n:02d}.csv").open("w", encoding="utf-8-sig", newline="") as out:
                writer = csv.writer(out, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
                writer.writerow(titles)
                writer.writerows(rows)
        return folder

    real, used = jde_import.in_use, []

    def in_use(prefix):  # (the temporary files of the rows put together)
        used.append(prefix)
        return real(prefix)

    monkeypatch.setattr(jde_import, "in_use", in_use)
    apart, whole = Store(tmp_path / "apart.db"), Store(tmp_path / "whole.db")
    loaded = _run(apart, pull(tmp_path / "apart", [first, later]))
    assert loaded["ok"] and not loaded["tables"]["vouchers"]["warnings"] and used, loaded
    assert _run(whole, pull(tmp_path / "whole", [[first[0], later[0], first[1], later[1]]]))["ok"]
    bills = sorted((b["vendor_name"], b["invoice_number"], b["total"]) for b in apart.erp_register())
    assert bills == sorted((b["vendor_name"], b["invoice_number"], b["total"]) for b in whole.erp_register())
    assert bills == [("MADE UP\x00 SUPPLY LTD", "MU-7731", 244.0), ("MADE UP SUPPLY\r LTD", "MU-77\r32", 55.0)]


def test_json_says_what_each_load_said_under_said_beside_the_keys_it_had(tmp_path, truth):
    """B-3362: ``jde import --json`` kept only files, read, imported, skipped, warnings and changed, so an agent or a
    scheduled task reading it never saw what a load says beside them: here a receivers pull of vouchers' matches alone
    (B-3297), and a voucher list whose overlapping pages give rows twice (B-3325). They are under ``said`` now, as
    printed, every key of before as it was."""
    head = ("Match Type,Order Number,Or Ty,Order Co,Order Suffix,Line Number,Number of Lines,Receipt Document,"
            "Quantity Received,Amount Received,Receipt Date,Date Updated\n")  # fmt: skip
    (tmp_path / "matches").mkdir()
    (tmp_path / "matches" / "F43121_c.csv").write_text(head + "2,6150,ZB,00001,000,1.000,0,4417,2,88.40,,11/12/2026\n"
                                                       "3,6151,ZB,00001,000,2.000,0,4418,5,47.25,,11/13/2026\n",
                                                       encoding="utf-8")  # fmt: skip
    rows = made.pull_rows(truth)["vouchers"]
    first, end = _first_of_several(rows)
    _pages(tmp_path / "twice", "vouchers", "F0411", [rows[:end], rows[first:]])
    for name, table, words in (("matches", "receivers", receipts.matched_only(2, receiving=False)),
                               ("twice", "vouchers", f"{end - first} rows repeat a row of the same key")):  # fmt: skip
        Store(tmp_path / f"{name}.db"), Store(tmp_path / f"{name}-printed.db")
        code, out = _cli(str(tmp_path / name), "--json", db=tmp_path / f"{name}.db")
        shown = json.loads(out)["tables"][table]
        assert code == 0 and list(shown)[:5] == ["files", "read", "imported", "skipped", "warnings"], shown
        assert list(shown)[-1] == "said" and any(line.startswith(words) for line in shown["said"]), shown
        printed = _cli(str(tmp_path / name), db=tmp_path / f"{name}-printed.db")[1]  # (the same load, printed)
        assert all(line in printed for line in shown["said"]), (shown, printed)


def test_a_long_import_says_each_table_as_it_is_done_and_a_large_tables_start(tmp_path, truth, monkeypatch, capsys):
    """``jde import`` printed nothing until the whole run had ended: at a large group's size minutes of an empty
    window. Each table's lines are now printed once it is done (before the next table loads), and a line as a table
    of many files starts, flushed; the lines printed are those of before, in their order, so a scheduled task reading
    the last lines sees what it saw. With --json the standard output is still one JSON document, the starts on
    standard error. B-3406."""
    from dataclasses import replace

    folder = tmp_path / "pull"
    made.pull_csvs(folder, truth, part_rows=60)
    monkeypatch.setattr(jde_import, "PROGRESS_FILES", 3)  # (the made-up pull's G/L lines and vouchers: many parts)
    seen: dict[str, str] = {}
    results: list[dict] = []
    receivers = jde_import.REPORTS["receivers"]

    def watched(run, table, parts):  # (what was printed when the last table began to load)
        seen["before"] = capsys.readouterr().out
        return receivers.load(run, table, parts)

    def kept(*args, **kwargs):
        results.append(real(*args, **kwargs))
        return results[-1]

    real = jde_import.run
    monkeypatch.setattr(jde_import, "run", kept)
    monkeypatch.setitem(jde_import.REPORTS, "receivers", replace(receivers, load=watched))
    for dry in (False, True):
        seen.clear()
        assert cli.main(["--db", str(tmp_path / "text.db"), "jde", "import", str(folder),
                         *(["--dry-run"] if dry else [])]) == 0  # fmt: skip
        out = seen.get("before", "") + capsys.readouterr().out
        lines = jde_import.report_lines(results[-1], dry)
        starts = [line for line in out.splitlines() if line.endswith("...")]
        files = len(list(folder.glob("F0911*")))
        assert any(line.startswith(f"journal: reading {files} files") for line in starts), starts
        assert [line for line in out.splitlines() if line not in starts] == lines
        if not dry:  # (every table before the receipts was printed before they loaded)
            done = [line for line in lines if not line.startswith(("receivers", "  ", "Not loaded"))]
            assert done and all(line in seen["before"] for line in done), seen["before"]
    monkeypatch.setitem(jde_import.REPORTS, "receivers", receivers)  # (its reading of what was printed let go)
    assert cli.main(["--db", str(tmp_path / "json.db"), "jde", "import", str(folder), "--json"]) == 0
    printed = capsys.readouterr()
    assert json.loads(printed.out)["ok"] is True and "reading" in printed.err and "loaded" not in printed.err


class _Counted:
    """A file opened for reading, counting the bytes read of it (``read_bank_titles``)."""

    def __init__(self, opened, seen: list[int]) -> None:
        self.opened, self.seen = opened, seen

    def read(self, size=-1):
        data = self.opened.read(size)
        self.seen[0] += len(data)
        return data

    def readinto(self, buffer):
        n = self.opened.readinto(buffer)
        self.seen[0] += n or 0
        return n

    def __getattr__(self, name):
        return getattr(self.opened, name)

    def __iter__(self):
        return (self.seen.__setitem__(0, self.seen[0] + len(line)) or line for line in self.opened)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.opened.close()


def test_a_supplier_bank_accounts_file_in_the_pull_is_told_by_its_column_titles_alone_and_not_read(
    tmp_path, truth, monkeypatch
):
    """AP Coder keeps no supplier bank accounts and never reads JD Edwards' bank table (F0030, D-353). Such a file left
    in the pull folder was "none of JD Edwards' reports", as any unknown file, read like one. It is now told by its
    column titles alone (F0030's own column names, or the bank account and transit number as Oracle's form titles
    them), said plainly in the load, the dry run and --json, never an error, and nothing of it is read past the line
    of its titles: each file's second line would stop a CSV reader (a quote never closed, longer than its limit).
    B-3407."""
    folder = tmp_path / "pull"
    made.pull_csvs(folder, truth, part_rows=60)
    row = '"' + "7" * 200_000 + "\r\n"
    heads = {"F0030_00210.csv": "AYAN8,AYBKTP,AYTNST,AYCBNK,AYDL01\r\n",
             "supplier banks.csv": "Supplier bank accounts\r\nAddress Number;Bank Transit Number;Bank Account "
                                   "Number\r\n"}  # fmt: skip
    for name, head in heads.items():
        (folder / name).write_bytes((head + row).encode("utf-8"))
    banks = {folder / name for name in heads}
    read = {path: [0] for path in banks}
    real = Path.open

    def counted(self, *args, **kwargs):
        opened = real(self, *args, **kwargs)
        return _Counted(opened, read[self.resolve()]) if self.resolve() in read else opened

    monkeypatch.setattr(Path, "open", counted)
    words = "holds supplier bank accounts (F0030): AP Coder loads no supplier bank accounts from a file. Nothing " \
            "under its column titles was read, and it was not kept. Keep it out of this folder."  # fmt: skip

    def imported(*argv: str, db: str) -> tuple[int, str]:
        for seen in read.values():
            seen[0] = 0
        answer = _cli(*argv, db=tmp_path / db)
        for path in banks:  # (of each, its titles' lines alone: none of the row under them)
            assert read[path][0] <= len(heads[path.name].encode("utf-8")), (path.name, read[path][0])
        return answer

    said = {f"Not loaded: {name} {words}" for name in heads}
    for dry in (True, False):
        code, printed = imported(str(folder), *(["--dry-run"] if dry else []), db="text.db")
        assert code == 0 and said <= set(printed.splitlines()), printed
    code, printed = imported(str(folder), "--json", db="json.db")
    assert code == 0 and {f"{name} {words}" for name in heads} <= set(json.loads(printed)["unknown"])
    assert imported(str(folder / "F0030_00210.csv"), db="alone.db") == (
        2, f"Not loaded: F0030_00210.csv {words}\nNo file is one of JD Edwards' reports this command loads: nothing "
        "was loaded.\n")  # fmt: skip
    assert read[folder / "F0030_00210.csv"][0] == 0  # (told by its name, not a byte of it read: B-3431)


def _setup_rows(areas: int, terms: int, companies: int) -> dict[str, list[list]]:
    """Made-up set-up tables, a row each as the build sheet lists its fields: ``areas`` GST-only tax areas (ZA001...)
    and ZNSH with two dated rows, ``terms`` terms codes, ``companies`` companies with their payable and tax AAIs,
    and the regular fiscal date pattern of two years."""

    def row(key: str, **cells) -> list:
        return [cells.get(field, "") for field, _title in made.BUILD_SHEET[key]]

    ends = [f"2025-{m:02d}-28" for m in range(1, 13)]
    return {
        "tax_areas": [*(row("tax_areas", TATXA1=f"ZA{n:03d}", TATAXA=f"Made-up area {n}", TATA1="9001", TATXR1="5",
                            TAEFTJ="2013-04-01", TAEFDJ="2040-12-31") for n in range(1, areas + 1)),
                      row("tax_areas", TATXA1="ZNSH", TATAXA="Nova Scotia HST", TATA1="9002", TATXR1="15",
                          TAEFTJ="2013-04-01", TAEFDJ="2025-03-31"),
                      row("tax_areas", TATXA1="ZNSH", TATAXA="Nova Scotia HST", TATA1="9002", TATXR1="14",
                          TAEFTJ="2025-04-01", TAEFDJ="2040-12-31")],
        "payment_terms": [row("payment_terms", PNPTC=f"T{n:02d}", PNPTD=f"Net {n}", PNDCP="0", PNDCD="0",
                              PNNDTP=str(n)) for n in range(1, terms + 1)],
        "companies": [row("companies", CCCO=f"{n:05d}", CCNAME=f"Made-up Company {n}", CCCRCD="CAD", ALCTR="CA")
                      for n in range(1, companies + 1)],
        "aai": [row("aai", KGITEM=item, KGCO=f"{n:05d}", KGMCU="100", KGOBJ=obj, KGDL01=words)
                for n in range(1, companies + 1) for item, obj, words in (("PC", "2110", "Payable"),
                                                                          ("PT", "2420", "GST paid"))],
        "fiscal": [row("fiscal", CDDTPN="R", CDDFYJ=f"{year}-01-01",
                       **{f"CDD{m:02d}J": e.replace("2025", str(year)) for m, e in enumerate(ends, 1)})
                   for year in (2025, 2026)],
    }  # fmt: skip


def _setup_pull(folder: Path, rows: dict[str, list[list]]) -> Path:
    for key, written in rows.items():
        made.write_pull(folder, key, written, "00001")
    return folder


_SETUP = {"payment_terms": "terms", "tax_areas": "areas", "companies": "companies", "aai": "aai", "fiscal": "fiscal"}


def _setup_kept(store: Store) -> dict[str, dict]:
    return {card: json.loads(store.get_setting(jde_loads.TABLE_SETTING[card]) or "{}") for card in _SETUP.values()}


def test_a_refresh_of_the_set_up_tables_merges_them_by_their_key_and_keeps_every_other_row(tmp_path):
    """jde import loaded the payment terms, tax areas, companies, AAIs and fiscal date patterns whole in either mode:
    a refresh of the rows changed since (each report filtered on its Date Updated) took the place of all of them, so
    a day one tax area changed left that area alone loaded and every other area's voucher held. The default mode now
    merges each by its table's key (J-95): a row the refresh holds takes the place of its own, a new one is added
    (a tax area's new dated row beside its others), every other row stays, and what is kept is what a whole pull of
    the same final state keeps; the load says how many changed, how many are new and how many stayed (B-3414)."""
    rows = _setup_rows(areas=40, terms=10, companies=4)
    store = Store(tmp_path / "ap.db")
    assert _run(store, _setup_pull(tmp_path / "whole", rows))["ok"]
    assert len(_setup_kept(store)["areas"]) == 41
    settings = jde_settings.load(store)  # (each province on an area of its own, none of them in the refresh)
    tax_map = {p: jde_settings.TaxArea(f"ZA{n:03d}", a.code) for n, (p, a) in enumerate(settings.tax_map.items(), 10)}
    jde_settings.save(store, dataclasses.replace(settings, tax_map=tax_map), "test")
    fields = {key: [f for f, _t in made.BUILD_SHEET[key]] for key in rows}

    def changed(key: str, row: list, **cells) -> list:
        return [cells.get(f, cell) for f, cell in zip(fields[key], row, strict=True)]

    areas, terms, aai = rows["tax_areas"], rows["payment_terms"], rows["aai"]
    new_era = changed("tax_areas", areas[-1], TATXR1="13", TAEFTJ="2041-01-01", TAEFDJ="2045-12-31")
    refresh = {
        "tax_areas": [changed("tax_areas", areas[6], TATXR1="6"), new_era,
                      changed("tax_areas", areas[0], TATXA1="ZA041", TATAXA="Made-up area 41")],
        "payment_terms": [changed("payment_terms", terms[2], PNNDTP="33"),
                          changed("payment_terms", terms[0], PNPTC="IM", PNPTD="Intercompany")],
        "companies": [changed("companies", rows["companies"][1], CCNAME="Made-up Company Two Renamed")],
        "aai": [changed("aai", aai[0], KGITEM="PCRETN", KGOBJ="2115", KGDL01="Retainage payable")],
        "fiscal": [changed("fiscal", rows["fiscal"][1], CDD12J="2026-12-31")],
    }  # fmt: skip
    result = _run(store, _setup_pull(tmp_path / "refresh", refresh))
    assert result["ok"], result
    said = result["tables"]["tax"]["said"]
    assert said[0].startswith("Tax areas: 3 tax areas read and merged into those loaded: 2 changed, 1 new, the other "
                              "39 as they were."), said  # fmt: skip
    assert not [line for line in said if "is not one of JD Edwards' tax areas" in line], said
    final = {key: list(rows[key]) for key in rows}
    final["tax_areas"] = [*(refresh["tax_areas"][0] if r is areas[6] else r for r in areas), new_era,
                          refresh["tax_areas"][2]]  # fmt: skip
    final["payment_terms"] = [refresh["payment_terms"][0] if r is terms[2] else r for r in terms]
    final["payment_terms"].append(refresh["payment_terms"][1])
    final["companies"][1] = refresh["companies"][0]
    final["aai"].append(refresh["aai"][0])
    final["fiscal"][1] = refresh["fiscal"][0]
    whole = Store(tmp_path / "whole.db")
    assert _run(whole, _setup_pull(tmp_path / "final", final))["ok"]
    assert _setup_kept(store) == _setup_kept(whole)
    assert [era["rate"] for era in _setup_kept(store)["areas"]["ZNSH"]["eras"]] == [15.0, 14.0, 13.0]
    assert _run(store, tmp_path / "refresh")["ok"] and _setup_kept(store) == _setup_kept(whole)  # (again: no change)


def test_a_refresh_whose_files_have_no_row_changes_nothing_and_ends_with_exit_code_0(tmp_path, truth, pull):
    """A refresh pulls each table's rows changed since the last pull (Date Updated, J-71): on a night a table did not
    change, its report writes the column titles and no row. jde import loaded the voucher list, the G/L lines and the
    suppliers so (nothing changed), but refused every other table ("No tax area of this file can be read") and ended
    with exit code 1, though its dry run said each would be loaded: a false alarm on most nights. In the default mode a
    table whose files have no row is now said as having nothing changed, and loaded; with --mode replace it is still
    refused, nothing emptied (B-3124, B-3472)."""
    db = tmp_path / "ap.db"
    assert _cli(str(pull), db=db)[0] == 0
    store = Store(db)
    before = _counts(store)
    refresh = tmp_path / "refresh"
    for key in made.pull_rows(truth):
        made.write_pull(refresh, key, [], truth.company.number)
    code, said = _cli(str(refresh), "--dry-run", db=db)
    assert code == 0, (said["warnings"], said["said"])
    code, said = _cli(str(refresh), db=db)
    assert code == 0, (said["warnings"], said["said"])
    told = [key for key in made.pull_rows(truth) if key in jde_import.NO_ROW_REFUSED]  # (the others load it so)
    taken = [key for key in made.pull_rows(truth) if key in jde_import.NO_ROW_TAKEN]  # (said so too)
    assert len(told) == 8 and len(taken) == 3, (told, taken)
    assert "not loaded" not in said and said.count(jde_import.NO_ROW_CHANGED) == len(told) + len(taken), said
    assert _counts(store) == before
    code, said = _cli(str(refresh), "--mode", "replace", db=db)
    assert code == 1 and "not loaded" in said and _counts(store) == before


def _under(said: str, table: str) -> list[str]:
    """The lines ``jde import`` printed under ``table``'s own line, up to the next table's."""
    lines = said.splitlines()
    start = next(n for n, line in enumerate(lines) if line.startswith(f"{table}: "))
    return [line.strip() for line in itertools.takewhile(lambda line: line.startswith(" "), lines[start + 1 :])]


def test_a_supplier_voucher_or_gl_lines_file_of_no_row_is_said_as_the_other_tables_say_it(tmp_path, truth, pull):
    """A refresh's supplier list, voucher list and G/L lines of column titles alone were loaded as nothing (nothing
    added, nothing removed: the suppliers are never replaced, an upsert never closes or deletes) but printed
    "suppliers: 1 file, 0 rows read, 0 loaded." with no line under it, where every other table of titles only says
    "nothing changed since the last pull, nothing to load". They now say it too, and a first load of such a file,
    nothing of its table kept yet, says there was none to load (B-3601)."""
    db = tmp_path / "ap.db"
    refresh = tmp_path / "refresh"
    for key in ("supplier_master", "vouchers", "gl_lines"):
        made.write_pull(refresh, key, [], truth.company.number)
    code, said = _cli(str(refresh), db=tmp_path / "first.db")
    assert code == 0, said
    for table in ("suppliers", "vouchers", "journal"):
        assert jde_import.NO_ROW_NONE in _under(said, table), said
    assert _cli(str(pull), db=db)[0] == 0
    for dry in (("--dry-run",), ()):
        code, said = _cli(str(refresh), *dry, db=db)
        assert code == 0, said
        for table in ("suppliers", "vouchers", "journal"):
            assert jde_import.NO_ROW_CHANGED in _under(said, table), said


def test_a_g_l_lines_file_of_jd_edwards_automatic_entries_alone_is_not_said_to_have_no_row(tmp_path, truth, pull):
    """A G/L lines file whose rows are all JD Edwards' automatic entries (document type AE, J-90) has rows, all left
    out: "journal: 1 file, 2 rows read, 0 loaded." and the line that says they were left out. B-3601 said under them
    "Its files have no row under their column names" too, in the load and the dry run, which the file contradicts. It
    is said only of a file with no row at all (B-3610)."""
    fields = [name for name, _title in made.BUILD_SHEET["gl_lines"]]
    at = {name: fields.index(name) for name in ("GLDCT", "GLJELN", "GLANI")}
    entries = [list(row) for row in made.pull_rows(truth)["gl_lines"][:2]]
    for entry in entries:
        entry[at["GLDCT"]], entry[at["GLJELN"]] = "AE", 1.0
        entry[at["GLANI"]] = f"{str(entry[at['GLANI']]).split('.')[0]}.2110"
    made.write_pull(tmp_path / "refresh", "gl_lines", entries, truth.company.number)
    db = tmp_path / "ap.db"
    assert _cli(str(pull), db=db)[0] == 0
    for dry in (("--dry-run",), ()):
        code, said = _cli(str(tmp_path / "refresh"), *dry, db=db)
        assert code == 0, said
        under = _under(said, "journal")
        assert jde_import.journal.automatic_said(2) in under, said
        assert jde_import.NO_ROW_CHANGED not in under and jde_import.NO_ROW_NONE not in under, said


def test_a_first_load_of_a_table_whose_files_have_no_row_is_not_said_as_nothing_changed(tmp_path, truth):
    """B-3472 said a file of column titles and no row "nothing changed since the last pull" and loaded it, exit code
    0, on a first load too: a chart and a tax areas report of no row, nothing kept before them, were taken as loaded
    with no last pull to have changed since. Such a table is refused again, as before B-3472, its dry run the same; the
    open PO lines and the receipts, which a company may have none of yet, are said as none to load. Once a table holds
    rows, a refresh of no row is nothing changed (B-3480)."""
    db = tmp_path / "ap.db"
    first = tmp_path / "first"
    for key, rows in made.pull_rows(truth).items():
        made.write_pull(first, key, [] if key in ("chart", "tax_areas", "receivers") else rows, truth.company.number)
    for dry in (("--dry-run",), ()):
        code, said = _cli(str(first), *dry, db=db)
        assert code == 1 and jde_import.NO_ROW_CHANGED not in said, said
        assert "chart: not loaded" in said and "tax: not loaded" in said and "receivers: not" not in said, said
        assert said.count(jde_import.NO_ROW_NONE) == 1, said
    store = Store(db)
    assert not store.has_chart() and not jde_loads.kept_table(store, "areas")

    full = tmp_path / "full"
    for key in ("chart", "tax_areas"):
        made.write_pull(full, key, made.pull_rows(truth)[key], truth.company.number)
    assert _cli(str(full), db=db)[0] == 0
    refresh = tmp_path / "refresh"
    for key in ("chart", "tax_areas"):
        made.write_pull(refresh, key, [], truth.company.number)
    code, said = _cli(str(refresh), db=db)
    assert code == 0 and said.count(jde_import.NO_ROW_CHANGED) == 2, said


def test_a_replace_of_a_set_up_table_by_under_half_of_it_is_refused_with_both_counts_unless_yes(tmp_path):
    """--mode replace still makes a pull the whole of each set-up table, but one of under half the rows kept (a part
    of the report, or a refresh loaded as a whole pull) is refused with both counts, nothing changed, unless --yes
    (the chart's guard, B-3304; J-95, B-3414)."""
    rows = _setup_rows(areas=40, terms=10, companies=4)
    store = Store(tmp_path / "ap.db")
    assert _run(store, _setup_pull(tmp_path / "whole", rows))["ok"]
    before = _setup_kept(store)
    part = _setup_pull(
        tmp_path / "part", {"tax_areas": rows["tax_areas"][:5], "payment_terms": rows["payment_terms"][:6]}
    )
    result = _run(store, part, mode="replace")
    assert not result["ok"] and _setup_kept(store)["areas"] == before["areas"]
    warned = " ".join(result["tables"]["tax"]["warnings"])
    assert "This file lists 5 tax areas, fewer than half of the 41 loaded now" in warned, warned
    assert jde_import.TABLE_SHORT in warned and result["tables"]["terms"]["loaded"]  # (6 of 10: not under half)
    assert _run(store, part, mode="replace", yes=True)["ok"]
    assert sorted(_setup_kept(store)["areas"]) == [f"ZA{n:03d}" for n in range(1, 6)]


def test_a_replace_by_company_of_the_companies_and_aais_keeps_the_rows_of_the_companies_it_does_not_hold(tmp_path):
    """--mode replace --by-company replaced the whole companies table and the whole AAIs table: a pull of two
    companies of three silently dropped the third company's row and its AAIs. Now, as for the chart, only the pull's
    companies' rows are replaced (an AAI the pull no longer lists for them taken out), the rows of the companies it
    does not hold stay (the defaults of company 00000 too, unless the pull has them), and the load says how many
    stayed of how many companies; each company of the pull is compared with its own rows kept. A table with no
    company column is replaced whole as before, and without --by-company the pull is the whole table (J-95, B-3437)."""
    rows = _setup_rows(areas=3, terms=3, companies=3)
    fields = [f for f, _t in made.BUILD_SHEET["aai"]]
    defaults = [
        dict(zip(fields, ["PC", "00000", "100", "2100", "", "Default payable", "1"], strict=True)),
        dict(zip(fields, ["PT", "00000", "100", "2400", "", "Default tax", "2"], strict=True)),
    ]
    rows["aai"] += [[d[f] for f in fields] for d in defaults]
    rows["aai"].append([{"KGITEM": "PCRETN", "KGCO": "00003", "KGOBJ": "2115"}.get(f, "") for f in fields])
    store = Store(tmp_path / "ap.db")
    assert _run(store, _setup_pull(tmp_path / "whole", rows))["ok"]
    assert len(_setup_kept(store)["aai"]) == 9
    two = {"companies": rows["companies"][:2],  # (company 00001 without its PT AAI now; 00003 and 00000 not pulled)
           "aai": [r for r in rows["aai"] if r[1] in ("00001", "00002") and r[:2] != ["PT", "00001"]],
           "tax_areas": rows["tax_areas"][:3]}  # fmt: skip
    result = _run(store, _setup_pull(tmp_path / "two", two), mode="replace", by_company=True)
    assert result["ok"], result
    kept = _setup_kept(store)
    assert sorted(kept["companies"]) == ["00001", "00002", "00003"]
    assert sorted(kept["aai"]) == ["00000 PC", "00000 PT", "00001 PC", "00002 PC", "00002 PT", "00003 PC",
                                   "00003 PCRETN", "00003 PT"]  # fmt: skip
    said = result["tables"]["aai"]["said"]
    assert ("AAIs: 3 AAIs loaded in place of those of companies 00001 and 00002; the other 5 AAIs, of 2 companies "
            "this pull does not hold, stay as they were.") in said, said  # fmt: skip
    assert result["tables"]["companies"]["said"][0] == ("Companies: 2 companies loaded in place of those of companies "
                                                        "00001 and 00002; the other company, which this pull does not "
                                                        "hold, stays as it was."), result  # fmt: skip
    assert sorted(kept["areas"]) == ["ZA001", "ZA002", "ZA003"]  # (no company column: replaced whole)
    with_defaults = {"aai": [[d[f] for f in fields] for d in defaults[:1]]}  # (company 00000's own rows pulled)
    assert _run(store, _setup_pull(tmp_path / "defaults", with_defaults), mode="replace", by_company=True)["ok"]
    assert sorted(_setup_kept(store)["aai"]) == ["00000 PC", "00001 PC", "00002 PC", "00002 PT", "00003 PC",
                                                 "00003 PCRETN", "00003 PT"]  # fmt: skip
    short = {"aai": [r for r in rows["aai"] if r[:2] == ["PC", "00003"]] + [rows["aai"][0]]}
    result = _run(store, _setup_pull(tmp_path / "short", short), mode="replace", by_company=True)  # (00003: 1 of 3)
    warned = " ".join(result["tables"]["aai"]["warnings"])
    assert not result["ok"] and "This file lists 1 AAI of company 00003, fewer than half of the 3 loaded now" in warned
    assert jde_import.TABLE_SHORT in warned and len(_setup_kept(store)["aai"]) == 7
    assert _run(store, _setup_pull(tmp_path / "two", two), mode="replace", yes=True)["ok"]  # (without --by-company)
    assert sorted(_setup_kept(store)["companies"]) == ["00001", "00002"]
    assert sorted(_setup_kept(store)["aai"]) == ["00001 PC", "00002 PC", "00002 PT"]


def test_a_dry_run_of_a_replace_says_what_the_real_run_refuses_of_a_short_set_up_table_chart_or_units(tmp_path, truth):
    """A dry run of --mode replace said 'would be loaded' of a payment terms file of under half the codes loaded, a
    chart of under half a company's accounts and a business units file leaving a company under half its units, which
    the real run refuses (the voucher list's and the PO lines' guards were checked in a dry run, these not). The dry
    run now says the real run's refusal, both counts and that --yes loads it, in its text and under --json, with the
    real run's exit code, and still writes nothing (B-3439)."""
    db = tmp_path / "ap.db"
    rows = _setup_rows(areas=3, terms=8, companies=2)
    store = Store(db)
    assert _run(store, _units_and_chart(tmp_path / "whole", truth))["ok"]
    assert _run(store, _setup_pull(tmp_path / "setup", rows))["ok"]
    pulled = made.pull_rows(truth)
    part = _units_and_chart(tmp_path / "part", truth, pulled["units"][:3])
    _chart_pull(part, [r for r in pulled["chart"] if r[2]][:5])
    _setup_pull(part, {"payment_terms": rows["payment_terms"][:3]})
    before = (store.chart_accounts(), store.business_units(), _setup_kept(store))
    code, out = _cli(str(part), "--mode", "replace", "--dry-run", db=db)
    jcode, dry = _cli(str(part), "--mode", "replace", "--dry-run", "--json", db=db)
    assert (store.chart_accounts(), store.business_units(), _setup_kept(store)) == before
    rcode, real = _cli(str(part), "--mode", "replace", "--json", db=db)
    assert (store.chart_accounts(), store.business_units(), _setup_kept(store)) == before
    dry, real = json.loads(dry)["tables"], json.loads(real)["tables"]
    assert code == jcode == rcode == 1, out
    for table, words in (("terms", "This file lists 3 terms codes, fewer than half of the 8 loaded now"),
                         ("chart", "give --yes to load it all the same"),
                         ("units", "give --yes to load it")):  # fmt: skip
        assert any(words in line for line in real[table]["warnings"]), real[table]
        assert dry[table]["warnings"] == real[table]["warnings"], (dry[table], real[table])
        line = next(line for line in out.splitlines() if line.startswith(f"{table}: 1 file, "))
        assert line.endswith("; would not be loaded."), out
        assert all(line in out for line in real[table]["warnings"]), out
    assert jde_import.TABLE_SHORT in " ".join(dry["terms"]["warnings"])
    code, out = _cli(str(part), "--mode", "replace", "--dry-run", "--yes", db=db)
    assert code == 0 and "would not be loaded" not in out, out


def _dry_and_real(folder: Path, db: Path, *argv: str) -> tuple[str, dict, dict]:
    """A dry run of ``folder`` (its text and its --json) and then its load (--json), each of exit code 1, the database's
    bytes unchanged by the dry run: (the dry run's text, its tables, the load's tables)."""
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    code, out = _cli(str(folder), *argv, "--dry-run", db=db)
    jcode, dry = _cli(str(folder), *argv, "--dry-run", "--json", db=db)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest
    rcode, real = _cli(str(folder), *argv, "--json", db=db)
    assert code == jcode == rcode == 1, out
    return out, json.loads(dry)["tables"], json.loads(real)["tables"]


def _refused_alike(out: str, dry: dict, real: dict, table: str, words: str) -> None:
    """``table`` refused in a dry run's text and --json in the words its load refuses it in."""
    said = f"{table}: not loaded. {words}"
    assert said in real[table]["warnings"], real[table]
    assert dry[table]["warnings"] == [said] and said in out, (dry[table], out)
    line = next(line for line in out.splitlines() if line.startswith(f"{table}: "))
    assert line.endswith("; would not be loaded."), out


def test_a_dry_run_refuses_the_suppliers_and_the_past_coding_its_replace_refuses_by_its_options_alone(tmp_path, pull):
    """'--mode replace --dry-run' said the suppliers would be loaded, and with --by-company the past coding too, where
    the load refuses both by the command's options alone. The dry run now refuses them in the load's own words, in its
    text and under --json, with exit code 1, writing nothing; the other tables are told as before, and a dry run in
    the default mode loads them all (B-3483)."""
    db = tmp_path / "ap.db"
    store = Store(db)
    assert _run(store, pull, only=["suppliers", "journal"])["ok"]
    replace = ("--mode", "replace")
    for argv, table, words in ((replace, "suppliers", jde_import.SUPPLIERS_KEPT),
                               ((*replace, "--by-company"), "journal", jde_import.JOURNAL_BY_COMPANY)):  # fmt: skip
        out, dry, real = _dry_and_real(pull, db, "--only", table, *argv)
        _refused_alike(out, dry, real, table, words)
        result = _run(None, pull, only=[table], mode="replace", by_company="--by-company" in argv, dry_run=True)
        assert not result["ok"] and result["tables"][table]["failed"], result
    code, out = _cli(str(pull), "--mode", "replace", "--dry-run", db=db)
    told = {line.split(":")[0]: line for line in out.splitlines() if line[:1] != " " and ": " in line}
    assert code == 1 and told["suppliers"].endswith("would not be loaded."), out
    assert all(line.endswith("; would be loaded.") for table, line in told.items() if table != "suppliers"), out
    code, out = _cli(str(pull), "--dry-run", db=db)
    assert code == 0 and "would not be loaded" not in out, out


def test_a_dry_run_refuses_a_vendor_information_list_saved_as_csv_and_its_load_writes_nothing_of_it(tmp_path, truth):
    """A vendor information list saved as CSV beside its workbook: the dry run said the suppliers would be loaded, and
    the load wrote the workbook's suppliers before refusing the CSV. Both now refuse the table in the same words before
    anything of it is written, exit code 1 (B-3483)."""
    from openpyxl import load_workbook

    folder = tmp_path / "pull"
    folder.mkdir()
    (folder / made.VENDOR_INFO_FILE).write_bytes(made.vendor_info_xlsx(truth))
    sheet = load_workbook(io.BytesIO(made.vendor_info_xlsx(truth)), read_only=True).worksheets[0]
    text = io.StringIO()
    csv.writer(text, lineterminator="\r\n").writerows(["" if c is None else c for c in row]
                                                     for row in sheet.iter_rows(values_only=True))  # fmt: skip
    (folder / "vendor_info.csv").write_bytes(text.getvalue().encode("utf-8-sig"))
    db = tmp_path / "ap.db"
    Store(db)
    out, dry, real = _dry_and_real(folder, db)
    _refused_alike(out, dry, real, "suppliers", jde_import.VENDOR_INFO_BOOK)
    assert Store(db).master_vendor_count() == 0 and real["suppliers"]["imported"] == 0, real


def test_a_dry_run_of_a_replace_refuses_a_voucher_list_past_coding_or_receivers_file_of_no_row(tmp_path, truth):
    """A replace of the voucher list, the past coding or the receipts by files of column titles alone is refused by
    the load, as it would empty them; the dry run said they would be loaded. It now refuses each in the load's words,
    exit code 1, nothing written (B-3483)."""
    folder = tmp_path / "empty"
    for key in ("vouchers", "gl_lines", "receivers"):
        made.write_pull(folder, key, [], "00210")
    db = tmp_path / "ap.db"
    Store(db)
    out, dry, real = _dry_and_real(folder, db, "--mode", "replace")
    for table, what in (("vouchers", "voucher list"), ("journal", "past coding"), ("receivers", "receipts")):
        _refused_alike(out, dry, real, table, jde_import.NOTHING_TO_REPLACE.format(what=what))
    code, out = _cli(str(folder), "--dry-run", db=db)
    assert code == 0 and "would not be loaded" not in out, out


@pytest.mark.parametrize("yes", [(), ("--yes",)])
def test_a_dry_run_of_a_replace_refuses_a_set_up_table_chart_units_or_open_po_lines_file_of_no_row(tmp_path, pull, yes):
    """A replace by files of column titles alone of the companies, a set-up table, the chart, the business units or the
    open PO lines: the load refuses each (no row to load in the place of what is kept, --yes or not), where the dry
    run said the companies, units and PO lines would be loaded (exit code 0), and with --yes every one of them; without
    it, the set-up tables and the chart as short, in words the load does not say. Both now refuse each in one set of
    words, exit code 1, nothing written (B-3484)."""
    db = tmp_path / "ap.db"
    assert _run(Store(db), pull)["ok"]
    folder = tmp_path / "empty"
    keys = ("companies", "fiscal", "aai", "chart", "units", "payment_terms", "tax_areas", "purchase_orders")
    for key in keys:
        made.write_pull(folder, key, [], "00210")
    out, dry, real = _dry_and_real(folder, db, "--mode", "replace", *yes)
    assert len(real) == len(keys), real
    for key in keys:
        table = jde_import.REPORTS[key].table
        words = f"{table}: not loaded. {jde_import.NO_ROW_REPLACE.format(what=jde_import.NO_ROW_REFUSED[key])}"
        assert real[table]["warnings"] == dry[table]["warnings"] == [words], (real[table], dry[table])
        line = next(line for line in out.splitlines() if line.startswith(f"{table}: "))
        assert line.endswith("; would not be loaded.") and f"  {words}" in out.splitlines(), out


def test_a_voided_vouchers_adjusting_row_alone_is_said_as_left_out_in_the_text_and_under_json(tmp_path):
    """A refresh holding a voided voucher's PE row alone leaves it out (B-3343), as the voucher list card says; jde
    import named none of it, as its reason was not among those it lists as left out. It now says it, in its text and
    under --json, and counts that row as not loaded (B-3415)."""
    header = _PAY_ITEMS.replace("RPVOD", "RPVOD,RPDCTA")
    row = "00001,ZP,{doc},001,{ext},20001,RIDGEWAY SUPPLY,RW-{doc},{gross},2026-10-14,{void},{dcta}"
    whole = [row.format(doc=7611, ext=0, gross="0.00", void="V", dcta=""),
             row.format(doc=7611, ext=1, gross="-318.40", void="", dcta="PE"),
             row.format(doc=7612, ext=0, gross="84.15", void="", dcta="")]  # fmt: skip
    db = tmp_path / "ap.db"
    assert _run(Store(db), _items_pull(tmp_path / "whole", whole, header))["ok"]
    _items_pull(tmp_path / "delta", whole[1:2], header)
    left = f"Left out: 1 voucher {jde_import.registers.ADJUSTED_ONLY} (1 pay item)."
    code, out = _cli(str(tmp_path / "delta"), db=db)
    assert code == 0 and left in out, out
    code, out = _cli(str(tmp_path / "delta"), "--json", db=db)
    said = json.loads(out)["tables"]["vouchers"]
    assert code == 0 and left in said["warnings"] and said["imported"] == 0, said
    assert _grosses(Store(db)) == {"00001-ZP-7612": 84.15}


def test_a_database_busy_past_the_wait_fails_the_table_in_plain_words_and_changes_nothing_of_it(tmp_path, monkeypatch):
    """Another program holding the database's write lock past the wait (the busy timeout) ended jde import with
    SQLite's "database is locked" and a traceback. That table is now not loaded, said in plain words; nothing of it
    is changed (the store is as it was), the other tables go on, and the exit code is a failed table's (B-3417)."""
    import sqlite3

    rows = _setup_rows(areas=6, terms=4, companies=2)
    db = tmp_path / "ap.db"
    assert _run(Store(db), _setup_pull(tmp_path / "whole", {k: rows[k] for k in ("payment_terms", "tax_areas")}))["ok"]
    before = _setup_kept(Store(db))
    fields = [f for f, _t in made.BUILD_SHEET["payment_terms"]]
    term = [("41" if f == "PNNDTP" else cell) for f, cell in zip(fields, rows["payment_terms"][0], strict=True)]
    refresh = _setup_pull(tmp_path / "refresh", {"payment_terms": [term]})
    holder = sqlite3.connect(db)
    holder.execute("BEGIN IMMEDIATE")  # (another program writing: the lock held past the wait)
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))
    try:
        code, out = _cli(str(refresh), db=db)
    finally:
        holder.rollback()
        holder.close()
    assert code == 1, out
    assert jde_import.BUSY in out and "database is locked" not in out and "Traceback" not in out, out
    assert _setup_kept(Store(db)) == before
    code, out = _cli(str(refresh), db=db)
    assert code == 0 and _setup_kept(Store(db))["terms"]["T01"]["net_days"] == 41, out


def test_a_bank_accounts_file_under_title_lines_one_holding_a_comma_is_still_told_and_nothing_under_its_titles_read(
    tmp_path, monkeypatch
):
    """B-3428: the bank file's titles were looked for on the first line of more than one cell only, so a title line
    holding a comma above them hid them, and the file was read whole as an unknown one."""
    folder = tmp_path / "pull"
    folder.mkdir()
    head = ("Bank accounts by address, as of 30 November 2026\r\nPrinted by the made-up company\r\n"
            "Address Number,Bank Transit Number,Bank Account Number,Control Digit\r\n")  # fmt: skip
    path = folder / "accounts by address.csv"
    path.write_bytes((head + '10023,"00417-221,40817226,3\r\n').encode("utf-8"))
    seen = [0]
    real = Path.open

    def counted(self, *args, **kwargs):
        opened = real(self, *args, **kwargs)
        return _Counted(opened, seen) if self.resolve() == path.resolve() else opened

    monkeypatch.setattr(Path, "open", counted)
    parts, said = jde_import.discover([str(folder)])
    assert parts == [] and said == [jde_import.BANK_FILE.format(name=path.name)]
    assert seen[0] <= len(head.encode("utf-8")), seen[0]  # (its title lines and titles only)


def test_a_workbook_sheet_of_bank_accounts_is_told_by_its_header_row_and_none_of_it_loaded(tmp_path, truth):
    """B-3428: a workbook's sheet of JD Edwards' bank accounts was "none of the reports" under F0030's own names, and
    under its form's titles below a title row it was read as whatever its columns matched."""
    import openpyxl

    book = openpyxl.Workbook()
    book.active.title = "Banks"
    for row in (["Bank accounts by address, as of 30 November 2026"], ["Address Number", "Bank Transit Number",
                "Bank Account Number", "Control Digit"], ["10023", "00417-221", "40817226", "3"]):  # fmt: skip
        book.active.append(row)
    terms = book.create_sheet("Terms")
    for line in made._titles("payment_terms"), *made.pull_rows(truth)["payment_terms"]:
        terms.append([made._csv_cell(cell) for cell in line])
    (tmp_path / "book").mkdir()
    book.save(tmp_path / "book" / "pull.xlsx")
    alone = openpyxl.Workbook()
    for row in (["AYAN8", "AYBKTP", "AYTNST", "AYBNK"], ["20001", "V", "00417-221", "40817226"]):
        alone.active.append(row)
    alone.save(tmp_path / "book" / "banks.xlsx")
    store = Store(tmp_path / "ap.db")
    result = _run(store, tmp_path / "book")
    assert result["ok"] and set(store.jde_terms_table()) == {code for code, *_rest in made.TERMS_TABLE}
    assert result["unknown"] == [f"banks.xlsx (Sheet): {jde_import.BANK_SHEET}",
                                 f"pull.xlsx (Banks): {jde_import.BANK_SHEET}"]  # fmt: skip
    assert "none of it was loaded or kept" in jde_import.BANK_SHEET and "opened" not in jde_import.BANK_SHEET
    assert not [p for p in tmp_path.glob("ap.db*") if b"40817226" in p.read_bytes()]  # (the database, its log)


def test_a_supplier_list_widened_with_bank_columns_is_loaded_as_the_supplier_list_its_bank_columns_never_taken(
    tmp_path, truth
):
    """B-3429: a supplier pull someone widened with bank columns was called a bank file and not loaded at all. It is
    the supplier list: loaded as without them, the bank columns never taken (no title of theirs is an alias of the
    supplier list's readers) and said not read; a bank file with a name and number column stays a bank file."""
    from ap_coder.coding import vendor_info
    from ap_coder.coding.vendors import MASTER_ALIASES
    from ap_coder.core.headers import header_key

    bank_titles = import_specs.BANK_COLUMNS | import_specs.BANK_NUMBER | import_specs.BANK_ROUTE
    aliases = [*MASTER_ALIASES.items(), *vendor_info.IN_MASTER.items(), *vendor_info.COLUMNS.items()]
    taken = {header_key(name) for field, names in aliases for name in (field, *([names] if isinstance(names, str)
                                                                                 else names))}  # fmt: skip
    assert not bank_titles & taken
    folder, plain = tmp_path / "pull", tmp_path / "plain"
    made.pull_csvs(folder, truth, part_rows=60)
    made.pull_csvs(plain, truth, part_rows=60)
    (suppliers,) = folder.glob("F0101_*.csv")
    lines = suppliers.read_bytes().decode("utf-8-sig").splitlines()
    wide = [lines[0] + ",Bank Transit Number,Bank Account Number",
            *(f"{line},00417-221,{40817226 + n}" for n, line in enumerate(lines[1:]))]  # fmt: skip
    suppliers.write_bytes("\r\n".join([*wide, ""]).encode("utf-8-sig"))
    assert import_specs.bank_header(suppliers.read_text(encoding="utf-8-sig").splitlines()[0].split(",")) is False
    code, printed = _cli(str(folder), "--chunk-rows", "10", db=tmp_path / "wide.db")  # (said once, not a chunk)
    assert code == 0 and _counts(Store(tmp_path / "wide.db")) == _counts(_store_of(tmp_path / "plain.db", plain))
    not_read = ("Not read: the columns Bank Transit Number and Bank Account Number (bank accounts): AP Coder loads no "
                "supplier bank accounts from a file.")  # fmt: skip
    assert printed.count(not_read) == 1, printed
    kept = b"".join(path.read_bytes() for path in tmp_path.glob("wide.db*"))
    assert b"40817226" not in kept and b"00417-221" not in kept
    grid = ["Address Number", "Alpha Name", "Bank Transit Number", "Bank Account Number", "Control Digit"]
    assert import_specs.bank_header(grid)  # (a name and a number beside the bank's columns: not a supplier list)


def test_a_supplier_list_widened_with_a_bank_account_number_under_another_title_says_it_not_read(tmp_path, truth):
    """B-3460: the command line says a supplier list's bank account number under a title other than Oracle's own
    ("Supplier Bank Account Number") is not read, as the pages refuse it, and takes nothing of it."""
    folder = tmp_path / "pull"
    made.pull_csvs(folder, truth, part_rows=60)
    (suppliers,) = folder.glob("F0101_*.csv")
    lines = suppliers.read_bytes().decode("utf-8-sig").splitlines()
    wide = [lines[0] + ",Supplier Bank Account Number", *(f"{line},{55193007 + n}" for n, line in enumerate(lines[1:]))]
    suppliers.write_bytes("\r\n".join([*wide, ""]).encode("utf-8-sig"))
    code, printed = _cli(str(folder), db=tmp_path / "wide.db")
    assert code == 0 and printed.count("Not read: the column Supplier Bank Account Number (bank accounts)") == 1
    assert b"55193007" not in b"".join(path.read_bytes() for path in tmp_path.glob("wide.db*"))


def test_a_dry_run_says_the_bank_columns_of_a_supplier_list_its_load_leaves_unread(tmp_path, truth):
    """B-3463: a dry run of a supplier list widened with bank columns said only that it would be loaded, while its load
    says the bank columns are not read: the dry run says the load's own sentence, in its text and under --json,
    writing nothing."""
    folder = tmp_path / "pull"
    made.pull_csvs(folder, truth, part_rows=60)
    (suppliers,) = folder.glob("F0101_*.csv")
    lines = suppliers.read_bytes().decode("utf-8-sig").splitlines()
    wide = [lines[0] + ",Bank Transit Number,Bank Account Number",
            *(f"{line},00612-305,{71204419 + n}" for n, line in enumerate(lines[1:]))]  # fmt: skip
    suppliers.write_bytes("\r\n".join([*wide, ""]).encode("utf-8-sig"))
    not_read = ("Not read: the columns Bank Transit Number and Bank Account Number (bank accounts): AP Coder loads no "
                "supplier bank accounts from a file.")  # fmt: skip
    db = tmp_path / "ap.db"
    Store(db)
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    code, printed = _cli(str(folder), "--dry-run", "--only", "suppliers", db=db)
    assert code == 0 and printed.count(not_read) == 1, printed
    code, out = _cli(str(folder), "--dry-run", "--json", "--only", "suppliers", db=db)
    assert code == 0 and json.loads(out)["tables"]["suppliers"]["said"] == [not_read], out
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest and not Store(db).master_vendor_count()
    code, loaded = _cli(str(folder), "--only", "suppliers", db=tmp_path / "real.db")  # (the load's own words)
    assert code == 0 and loaded.count(not_read) == 1, loaded


def test_a_file_in_titles_no_report_has_is_told_a_bank_file_by_its_titles_never_by_a_description_under_them(tmp_path):
    """B-3468: the command line looked at each of a CSV file's first lines for a bank file's titles until a report's
    titles, so a business unit file in titles no report has ("Dept", "Desc") with a unit described "Bank account
    reconciliation" was said to hold supplier bank accounts (F0030), not what it lacks; its titles are the line the
    pages take for them (a title line passed only for a line naming more columns), and a bank file under such titles
    is still told."""
    units = tmp_path / "pull" / "F0006_00001.csv"
    units.parent.mkdir()
    units.write_bytes(b"Business units\r\nDept,Desc\r\nADMIN,Bank account reconciliation\r\nSHOP,Shop floor\r\n")
    coded = tmp_path / "coded.csv"
    coded.write_bytes(b"Code,Desc\r\n1010,Bank account fees\r\n")
    banks = tmp_path / "banks.csv"
    banks.write_bytes(b"Made-up Co.,supplier banks\r\nVendor,Bank Transit Number,Bank Account Number\r\n"
                      b"Made-up Supply,00012-004,55120398\r\n")  # fmt: skip
    assert not jde_import.bank_titles(units) and not jde_import.bank_titles(coded)
    assert jde_import.bank_titles(banks)
    code, printed = _cli(str(units.parent), "--dry-run", db=tmp_path / "units.db")
    assert "supplier bank accounts" not in printed and "Job Number" in printed, printed
    import openpyxl

    book = openpyxl.Workbook()
    sheets = {"Units": [["Dept", "Desc"], ["ADMIN", "Bank account reconciliation"], ["SHOP", "Shop floor"]],
              "Codes": [["Code", "Desc"], ["1010", "Bank account fees"]],
              "Banks": [["Made-up Co.", "supplier banks"], ["Vendor", "Bank Transit Number", "Bank Account Number"],
                        ["Made-up Supply", "00012-004", "55120398"]]}  # fmt: skip
    for n, (title, rows) in enumerate(sheets.items()):
        sheet = book.active if n == 0 else book.create_sheet()
        sheet.title = title
        for row in rows:
            sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    surveyed = {
        sheet["title"]: sheet.get("bank", False) for sheet in jde_loads.survey(out.getvalue(), "pull.xlsx")["sheets"]
    }
    assert surveyed == {"Units": False, "Codes": False, "Banks": True}, surveyed


def _store_of(db: Path, folder: Path) -> Store:
    assert _cli(str(folder), db=db)[0] == 0
    return Store(db)


@pytest.mark.parametrize(("name", "titles"), [
    ("F0030_00210.csv", "Address Number,Record Type,Transit Number,Account Number,Description"),
    ("f0030 by address.csv", "Address Number,Alpha Name,Sch Typ,Payment Terms - A/P,Hold Payment Code"),
    ("bank_accounts.csv", "Address Number,Alpha Name,Bank Account Number,Routing Number,Description"),
    ("banks.csv", "Address Number,Bank Account Number,Control Digit,Bank Type"),
    ("accounts.csv", "Address Number,Record Type,Transit Number,Account Number"),
    ("payees.csv", "Address Number;ABA;Account No"),
    ("by address.csv", "Address Number,Alpha Name,Bank Transit Number,Bank Account Number,Control Digit,Description"),
])  # fmt: skip
def test_a_bank_accounts_file_is_told_by_its_name_or_its_titles_in_their_usual_spellings_and_never_loaded(
    tmp_path, name, titles
):
    """B-3431: a bank file was told only by the exact few titles of F0030's own names and its form, so one titled a
    little otherwise was read whole, and under a supplier list's titles loaded as the supplier list. A name starting
    with F0030 makes it one whatever its columns (the name wins over a supplier list's titles)."""
    folder = tmp_path / "pull"
    folder.mkdir()
    (folder / name).write_bytes(f"{titles}\r\n10023,Made-up Supply,00417-221,40817226,3\r\n".encode())
    store = Store(tmp_path / "ap.db")
    result = _run(store, folder)
    assert result["unknown"] == [jde_import.BANK_FILE.format(name=name)] and store.master_vendor_count() == 0


def test_a_workbook_named_for_the_bank_table_or_with_a_sheet_under_routing_titles_is_never_loaded(tmp_path):
    import openpyxl

    (tmp_path / "book").mkdir()
    supplier_like = ["Address Number", "Alpha Name", "Sch Typ", "Payment Terms - A/P"]
    routed = ["Address Number", "Alpha Name", "Bank Account Number", "Routing Number"]
    for name, titles in (("F0030_00210.xlsx", supplier_like), ("grid.xlsx", routed)):
        book = openpyxl.Workbook()
        book.active.title = "Rows"
        for row in titles, ["10023", "Made-up Supply", "40817226", "00417-221"]:
            book.active.append(row)
        book.save(tmp_path / "book" / name)
    store = Store(tmp_path / "ap.db")
    result = _run(store, tmp_path / "book")
    assert result["unknown"] == [jde_import.BANK_FILE.format(name="F0030_00210.xlsx"),
                                 f"grid.xlsx (Rows): {jde_import.BANK_SHEET}"]  # fmt: skip
    assert store.master_vendor_count() == 0


def _lock_taken_before(monkeypatch, db: Path, owner, name: str, when=lambda *a, **k: True):
    """Another program takes the database's write lock just before ``owner.name`` runs (when ``when`` of its
    arguments), and lets it go once it has run; the wait for a lock shortened. The lock is taken only if it is free
    then: none is held while this run's own write is open."""
    import sqlite3

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))
    holder = connect(db, timeout=0, check_same_thread=False)
    original = getattr(owner, name)
    taken = []

    def another_program_writes(*args, **kwargs):
        took = False
        if when(*args, **kwargs):
            try:
                holder.execute("BEGIN IMMEDIATE")
                took = True
                taken.append(name)
            except sqlite3.OperationalError:  # (this run's own write holds it)
                pass
        try:
            return original(*args, **kwargs)
        finally:
            if took:
                holder.rollback()

    monkeypatch.setattr(owner, name, another_program_writes)
    return holder, taken


def test_a_database_busy_between_a_set_up_tables_rows_and_its_event_never_shows_the_saved_table_as_not_loaded(
        tmp_path, monkeypatch):  # fmt: skip
    """A refresh of a set-up table saved its rows and then, in a write of its own, its event: another program taking
    the lock between them made the event wait past the busy timeout, and jde import said the table was not loaded,
    nothing of it kept, though its rows were saved. Its rows, its setting and its event are now one write: the table
    is loaded with its event, or not at all (B-3440)."""
    rows = _setup_rows(areas=3, terms=4, companies=1)
    db = tmp_path / "ap.db"
    assert _run(Store(db), _setup_pull(tmp_path / "whole", {"payment_terms": rows["payment_terms"]}))["ok"]
    fields = [f for f, _t in made.BUILD_SHEET["payment_terms"]]
    term = [("37" if f == "PNNDTP" else cell) for f, cell in zip(fields, rows["payment_terms"][1], strict=True)]
    refresh = _setup_pull(tmp_path / "refresh", {"payment_terms": [term]})
    holder, taken = _lock_taken_before(monkeypatch, db, Store, "log_event",
                                       lambda self, event, **k: event == jde_loads.TABLE_EVENT)  # fmt: skip
    try:
        code, out = _cli(str(refresh), db=db)
    finally:
        holder.close()
    loaded = _setup_kept(Store(db))["terms"]["T02"]["net_days"] == 37
    assert loaded == ("terms: 1 file, 1 row read, 1 loaded." in out), out
    assert code == 0 and loaded and not taken, out
    with Store(db)._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE action = ?", (jde_loads.TABLE_EVENT,)).fetchone()[0] == 2


def test_a_database_busy_as_the_order_of_a_tables_dates_is_kept_ends_in_plain_words_never_a_traceback(
        tmp_path, monkeypatch):  # fmt: skip
    """Another program taking the lock once a table's rows were saved, as the order its dates showed was being kept,
    or before anything was loaded, as --dates was being kept, ended jde import with a traceback. It now ends in plain
    words with exit code 1: the table whose rows were saved is said as loaded, with what was not kept and that the
    same command again finishes it; --dates said as not kept, nothing loaded (B-3440)."""
    import sqlite3

    rows = ["00001,ZP,7701,001,0,20001,RIDGEWAY SUPPLY,RW-7701,412.30,14/10/2026,",
            "00001,ZP,7702,001,0,20001,RIDGEWAY SUPPLY,RW-7702,96.05,23/10/2026,"]  # fmt: skip
    db = tmp_path / "ap.db"
    Store(db)
    pull = _items_pull(tmp_path / "pull", rows)
    holder, taken = _lock_taken_before(monkeypatch, db, jde_import.jde_dates, "keep")
    try:
        code, out = _cli(str(pull), db=db)
        jcode, said = _cli(str(pull), "--json", db=db)
    finally:
        holder.close()
    assert taken == ["keep", "keep"] and "Traceback" not in out and "database is locked" not in out, out
    assert code == jcode == 1 and "vouchers: 1 file, 2 rows read, 2 loaded." in out, out
    assert jde_import.DATES_BUSY in out and jde_import.DATES_BUSY in json.loads(said)["tables"]["vouchers"]["warnings"]
    assert _grosses(Store(db)) == {"00001-ZP-7701": 412.3, "00001-ZP-7702": 96.05}
    monkeypatch.undo()
    code, out = _cli(str(pull), db=db)
    assert code == 0 and jde_import.DATES_BUSY not in out, out
    assert jde_dates.kept(Store(db)).get("vouchers"), out
    holder = sqlite3.connect(db)
    holder.execute("BEGIN IMMEDIATE")  # (held from the start: --dates is kept before any table)
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))
    try:
        code, out = _cli(str(pull), "--dates", "month-first", db=db)
    finally:
        holder.rollback()
        holder.close()
    assert code == 1 and "Traceback" not in out and jde_import.BUSY_FIRST in out, out


def _piped(*argv: str, db: Path, read: bool = True) -> tuple[int, str, str]:
    """The command run with its output read by a program that stops after the first line (``| head -1``; ``read``
    False: that reads nothing, gone before the command writes): (its exit code, that line, what it said on standard
    error). Its standard error goes to a file, read once it ends: a pipe read after its output would leave a child that
    said more than a Windows pipe holds (4,096 bytes) there first waiting on it for ever (B-3505)."""
    import os
    import subprocess
    import sys
    import tempfile

    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(root)}
    with (
        tempfile.TemporaryFile() as said,
        subprocess.Popen(
            [sys.executable, "-m", "ap_coder", "--db", str(db), "jde", "import", *argv],
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=said,
        ) as running,
    ):
        first = running.stdout.readline().decode() if read else ""
        running.stdout.close()  # (the reader gone)
        code = running.wait(timeout=300)
        said.seek(0)
        errors = said.read().decode()
    return code, first, errors


def test_a_load_whose_reader_stops_reading_loads_to_its_end_with_no_traceback(tmp_path, truth, pull):
    """B-3465: with its output piped to a program that stopped reading (``| head -1``, ``| more`` quit early), the
    next line printed raised BrokenPipeError: the command ended in a traceback with exit code 1 and the load stopped
    part way. It now stops printing and loads on to its end, its exit code the load's own."""
    code, first, errors = _piped(str(pull), db=tmp_path / "piped.db")
    assert first.startswith("fiscal: ") and code == 0, (code, first, errors)
    assert errors == "", errors  # (no traceback, nor Python's own "Exception ignored" at exit)
    assert _counts(Store(tmp_path / "piped.db")) == _counts(_store_of(tmp_path / "whole.db", pull))


def test_a_dry_run_whose_reader_stops_reading_ends_quietly(tmp_path, pull):
    """B-3465: a dry run writes nothing, so with its reader gone it ends there, with no traceback."""
    code, first, errors = _piped(str(pull), "--dry-run", db=tmp_path / "ap.db")
    assert first.startswith("fiscal: ") and errors == "" and code == 1, (code, first, errors)


def test_a_dry_run_whose_json_no_one_reads_ends_as_its_text_does(tmp_path, pull):
    """B-3474: a dry run whose reader was gone as its last words were written, its JSON under --json, ended with its
    usual exit code (0), while one whose reader went as a table was said ended with 1, as docs/JDE_E1.md says of
    both: it ends with 1, wherever its reader went, with no traceback."""
    code, _, errors = _piped(str(pull), "--dry-run", "--json", db=tmp_path / "ap.db", read=False)
    assert code == 1 and errors == "", (code, errors)
    code, _, errors = _piped(str(pull), "--json", db=tmp_path / "ap.db", read=False)  # (a load: its own code)
    assert code == 0 and errors == "" and Store(tmp_path / "ap.db").master_vendor_count(), (code, errors)


def _hung_up(*argv: str, db: Path, at: int) -> tuple[int, str]:
    """``jde import ARGV`` sent SIGHUP, as closing its terminal window does, as it starts writing its ``at``-th chunk
    of the G/L lines (``journal_cmd.load``): (its exit code, what it said on standard error)."""
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    code = (  # (SIGHUP as a terminal's command has it, whatever this run inherited: nohup ignores it, B-3540)
        "import os, signal, sys\n"
        "signal.signal(signal.SIGHUP, signal.SIG_DFL)\n"
        "from ap_coder.ops import cli, journal_cmd\n"
        "load, calls = journal_cmd.load, []\n"
        "def hung_up(*args, **options):\n"
        "    calls.append(1)\n"
        f"    if len(calls) == {at}:\n"
        "        os.kill(os.getpid(), signal.SIGHUP)\n"
        "    return load(*args, **options)\n"
        "journal_cmd.load = hung_up\n"
        "sys.exit(cli.main(sys.argv[1:]))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(root)}
    command = [sys.executable, "-c", code, "--db", str(db), "jde", "import", *argv]
    done = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=300)
    return done.returncode, done.stderr


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGHUP"), reason="Windows has no SIGHUP: closing a console "
                    "window there sends CTRL_CLOSE_EVENT, which ends the process within 5 seconds (Microsoft's "
                    "HandlerRoutine), and a test cannot close a console window")  # fmt: skip
def test_a_load_whose_window_is_closed_ends_keeping_what_a_kill_keeps(tmp_path, pull):
    """B-3524: a load whose terminal window is closed (SIGHUP) ends there, as a kill does, whatever docs/JDE_E1.md
    and B-3465 said: no traceback of its own; a replace cut short keeps what was kept before it, a default load the
    chunks it had written; the same command run again ends where a clean load ends."""
    import signal

    only = ("--only", "journal", "--chunk-rows", "50")
    store = _store_of(tmp_path / "ap.db", pull)
    before = _journal_files(store)
    code, errors = _hung_up(str(pull), *only, "--mode", "replace", "--yes", db=store.path, at=3)
    assert code == -signal.SIGHUP and "Traceback" not in errors, (code, errors)
    assert _journal_files(store) == before
    clean = Store(tmp_path / "clean.db")
    assert _cli(str(pull), *only, db=clean.path)[0] == 0
    cut = Store(tmp_path / "cut.db")
    code, errors = _hung_up(str(pull), *only, db=cut.path, at=3)
    assert code == -signal.SIGHUP and "Traceback" not in errors, (code, errors)
    assert _journal_files(cut) == _journal_files(clean)[:2]  # (the two chunks written before it ended)
    assert _cli(str(pull), *only, db=cut.path)[0] == 0
    assert _journal_files(cut) == _journal_files(clean) and _counts(cut) == _counts(clean)
    guide = (Path(__file__).resolve().parents[2] / "docs" / "JDE_E1.md").read_text(encoding="utf-8")
    assert "a console window closed)" not in guide and "**Its window closed** ends the command" in guide


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGHUP"), reason="Windows has no SIGHUP: closing a console "
                    "window there sends CTRL_CLOSE_EVENT, which ends the process within 5 seconds (Microsoft's "
                    "HandlerRoutine), and a test cannot close a console window")  # fmt: skip
def test_a_replace_of_several_tables_whose_window_is_closed_keeps_the_tables_it_had_replaced(tmp_path, pull):
    """A `--mode replace` of the chart and the G/L lines whose window is closed while it replaces the G/L lines: the
    G/L lines are kept as before it, but the chart it had replaced first stays replaced. docs/JDE_E1.md said a replace
    cut so "keeps what was kept before it", as if nothing of it were done. It now says the table it was replacing
    keeps what was kept before, and the tables replaced before it stay replaced (B-3542)."""
    import signal

    store = _store_of(tmp_path / "ap.db", pull)
    accounts, before = len(store.chart_accounts()), _journal_files(store)
    chart = next(pull.glob("F0901_*"))
    rows = chart.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    chart.write_text("".join(rows[:-1]), encoding="utf-8-sig")  # (an account fewer: told apart once replaced)
    only = ("--only", "chart", "journal", "--chunk-rows", "50", "--mode", "replace", "--yes")
    code, errors = _hung_up(str(pull), *only, db=store.path, at=3)
    assert code == -signal.SIGHUP and "Traceback" not in errors, (code, errors)
    assert _journal_files(store) == before and len(store.chart_accounts()) == accounts - 1
    guide = " ".join((Path(__file__).resolve().parents[2] / "docs" / "JDE_E1.md").read_text(encoding="utf-8").split())
    assert "a `--mode replace` keeps what was kept before it," not in guide, "the guide says nothing of it was done"
    assert "the tables it had replaced before it stay replaced" in guide


def test_only_a_write_to_a_stream_whose_reader_is_gone_is_let_go():
    """B-3465: a write whose reader is gone (EPIPE; on Windows EINVAL) is let go, the load going on; any other error of
    a write, a full disk, is raised as before."""
    import errno

    from ap_coder.ops.console import write_line

    class Stream(io.StringIO):
        def __init__(self, error: OSError) -> None:
            super().__init__()
            self.error = error

        def write(self, text: str) -> int:
            raise self.error

    assert write_line("tax: 1 file, 3 rows read, 3 loaded.", io.StringIO())
    assert not write_line("tax", Stream(BrokenPipeError(errno.EPIPE, "gone")))
    assert not write_line("tax", Stream(OSError(errno.EINVAL, "Invalid argument")))
    with pytest.raises(OSError, match="No space"):
        write_line("tax", Stream(OSError(errno.ENOSPC, "No space left on device")))
    progress = jde_import.Progress(dry_run=True, lines=False)
    with pytest.raises(jde_import.ReaderGone), pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.stderr", Stream(BrokenPipeError(errno.EPIPE, "gone")))
        progress._say("journal: reading 12 files (40 MB)...")


def test_a_first_load_says_the_accounts_a_line_may_be_coded_to_as_they_are_once_the_past_coding_is_loaded(
    tmp_path, truth
):
    """B-3471: a first load said "Accounts a line may be coded to: N" with the chart and the business units, before the
    G/L lines loaded; their control accounts then held one more back, so the same pull loaded again said one fewer.
    The load now says the count as it is at its end beside the past coding's lines when it differs, the chart's and
    the business units' lines as they were."""
    folder = tmp_path / "pull"
    made.pull_csvs(folder, truth, part_rows=60, gl_shape=made.GL_POSTED_AE)
    db = tmp_path / "ap.db"
    code, printed = _cli(str(folder), db=db)
    final = chart_cmd.tally_lines(Store(db))
    lines = [line.strip() for line in printed.splitlines()]
    first = next(line for line in lines if line.startswith("Accounts a line may be coded to: "))
    assert code == 0 and first != final[0], (first, final)  # (the chart's count, before the G/L lines)
    now = final[0].replace(chart_cmd.CODED_TO, jde_import.TALLY_NOW, 1)
    assert lines.count(now) == 1 and lines.index(now) > lines.index(first), printed
    journal = printed.split("\njournal: ", 1)[1]
    assert now in journal and all(line.strip() in journal for line in final[1:]), journal
    code, again = _cli(str(folder), db=db)  # (loaded again: the chart's own count says the same)
    assert code == 0 and final[0] in again and now not in again, again


def test_a_load_of_the_chart_alone_says_the_count_once_as_before(tmp_path, pull):
    """B-3471: with no past coding in the run, the count is said with the chart alone, as before."""
    code, printed = _cli(str(pull), "--only", "chart", db=tmp_path / "ap.db")
    assert code == 0 and printed.count(chart_cmd.CODED_TO) == 1 and jde_import.TALLY_NOW not in printed, printed


def _rows_kept(db: Path) -> dict[str, list[tuple]]:
    """Every row the loads keep of a pull's reports, by table, without the times they were kept or seen at (nor the
    past coding's files, kept by their content's digest, nor what is worked out of them and kept by a token)."""
    import sqlite3

    kept: dict[str, list[tuple]] = {}
    with contextlib.closing(sqlite3.connect(db)) as opened:
        for (table,) in opened.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
            if table in ("settings", "events", "sqlite_sequence", "journal_files", "learned_whole"):
                continue
            if "search" in table:
                continue
            columns = [row[1] for row in opened.execute(f'PRAGMA table_info("{table}")')
                       if not row[1].endswith(("_at", "_on", "seen")) and row[1] not in ("at", "id")]  # fmt: skip
            named = ", ".join(f'"{column}"' for column in columns) or "1"
            kept[table] = sorted(map(repr, opened.execute(f'SELECT {named} FROM "{table}"')))
    return kept


WIDENED = {"the voucher list": ("vouchers", "Vendor Bank Account"),
           "the G/L lines": ("gl_lines", "Bank Account Number"),
           "the open purchase order lines": ("purchase_orders", "Supplier Bank Account Number")}  # fmt: skip


@pytest.mark.parametrize("what", list(WIDENED))
def test_a_report_widened_with_a_bank_account_column_is_loaded_as_that_report_the_column_said_not_read(
    tmp_path, truth, what
):
    """B-3482: a voucher list, the G/L lines or the open PO lines widened with a supplier bank account column was left
    out whole as a bank file, in words naming a table it is not ("holds supplier bank accounts (F0030) ... Keep it out
    of this folder"), and the run still ended with exit code 0. It is that report: loaded as without the column, the
    column said once not read, in the dry run too, and its numbers kept nowhere; a file no report recognises under a
    bank file's titles, or named for F0030, is still the bank file."""
    key, title = WIDENED[what]
    folder, plain = tmp_path / "pull", tmp_path / "plain"
    widened = made.pull_csvs(folder, truth, part_rows=60)[key]
    made.pull_csvs(plain, truth, part_rows=60)
    for n, path in enumerate(widened):
        lines = path.read_bytes().decode("utf-8-sig").splitlines()
        wide = [f"{lines[0]},{title}", *(f"{line},{68031950 + 1000 * n + k}" for k, line in enumerate(lines[1:]))]
        path.write_bytes("\r\n".join([*wide, ""]).encode("utf-8-sig"))
    not_read = f"Not read: the column {title} (bank accounts): AP Coder loads no supplier bank accounts from a file."
    table = jde_import.REPORTS[key].table
    db = tmp_path / "dry.db"
    Store(db)
    code, printed = _cli(str(folder), "--dry-run", db=db)
    assert code == 0 and printed.count(not_read) == 1 and "F0030" not in printed, printed
    code, out = _cli(str(folder), "--dry-run", "--json", db=db)
    assert code == 0 and json.loads(out)["tables"][table]["said"].count(not_read) == 1, out
    code, printed = _cli(str(folder), "--chunk-rows", "25", db=tmp_path / "wide.db")
    assert code == 0 and printed.count(not_read) == 1 and "F0030" not in printed, printed
    code, out = _cli(str(folder), "--json", db=tmp_path / "json.db")
    assert code == 0 and json.loads(out)["tables"][table]["said"].count(not_read) == 1, out
    assert _cli(str(plain), "--chunk-rows", "25", db=tmp_path / "plain.db")[0] == 0
    assert _rows_kept(tmp_path / "wide.db") == _rows_kept(tmp_path / "plain.db")
    assert b"68031950" not in b"".join(path.read_bytes() for path in tmp_path.glob("wide.db*"))
    banks = folder / "supplier banks.csv"
    banks.write_bytes(b"Made-up Co.,supplier banks\r\nAddress Number,Bank Transit Number,Bank Account Number\r\n"
                      b"20001,00012-004,68031950\r\n")  # fmt: skip
    (folder / "F0030_00001.csv").write_bytes(b"Address Number,Alpha Name\r\n20001,Made-up Supply\r\n")
    parts, said = jde_import.discover([str(folder)])
    assert {part.key for part in parts if part.path in widened} == {key}
    assert said == [jde_import.BANK_FILE.format(name="F0030_00001.csv"),
                    jde_import.BANK_FILE.format(name="supplier banks.csv")]  # fmt: skip


def test_a_workbook_sheet_of_a_report_widened_with_a_bank_account_column_is_loaded_the_column_said_not_read(
    tmp_path, truth
):
    """B-3482: a workbook's sheet of the payment terms widened with a bank account number was left out as a bank file
    ("holds supplier bank accounts (F0030) ... Take it out of the workbook"): it is the payment terms, loaded, the
    column said not read."""
    import openpyxl

    book = openpyxl.Workbook()
    book.active.title = "Terms"
    book.active.append([*made._titles("payment_terms"), "Bank Account Number"])
    for n, line in enumerate(made.pull_rows(truth)["payment_terms"]):
        book.active.append([*(made._csv_cell(cell) for cell in line), str(59310427 + n)])
    (tmp_path / "book").mkdir()
    book.save(tmp_path / "book" / "pull.xlsx")
    code, printed = _cli(str(tmp_path / "book"), db=tmp_path / "ap.db")
    not_read = "Not read: the column Bank Account Number (bank accounts): AP Coder loads no supplier bank accounts"
    assert code == 0 and printed.count(not_read) == 1 and "F0030" not in printed, printed
    assert set(Store(tmp_path / "ap.db").jde_terms_table()) == {code for code, *_rest in made.TERMS_TABLE}
    assert b"59310427" not in b"".join(path.read_bytes() for path in tmp_path.glob("ap.db*"))


_GL_HEAD = ["Document Number", "Doc Type", "Doc Co", "G/L Date", "Line Number", "Account Number", "Amount",
            "Supplier Number", "Supplier Name", "Reverse or Void", "Ledger Type"]  # fmt: skip


def _gl_rows(first: int, count: int) -> list[list[str]]:
    """``count`` made-up vouchers of two lines each (a cost and its payable), document numbers from ``first``."""
    rows = []
    for n in range(count):
        amount = f"{61.25 + 7 * n:.2f}"
        day = f"2026-09-{n + 3:02d}"
        rows += [
            [str(first + n), "ZP", "00001", day, "1", "1110.6300", amount, "20001", "RIDGEWAY", "", "AA"],
            [str(first + n), "ZP", "00001", day, "2", "1000.4110", f"-{amount}", "20001", "RIDGEWAY", "", "AA"],
        ]
    return rows


def _gl_parts(folder: Path, parts: list[list[list[str]]], sheet: int | None = None) -> Path:
    """The G/L lines in numbered parts, each a CSV file (``sheet``: that part a workbook's sheet instead)."""
    import openpyxl

    folder.mkdir()
    for n, rows in enumerate(parts, 1):
        path = folder / f"F0911_00001_P{n:02d}.csv"
        if n == sheet:
            book = openpyxl.Workbook()
            for row in [_GL_HEAD, *rows]:
                book.active.append(row)
            book.save(path.with_suffix(".xlsx"))
            continue
        with path.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle, lineterminator="\r\n").writerows([_GL_HEAD, *rows])
    return folder


def test_g_l_rows_the_reader_could_not_read_are_said_once_for_the_table_and_not_counted_as_loaded(tmp_path):
    """A G/L pull with rows whose amount is not a number or whose document number is blank, in both parts and
    several chunks: `jde import` said every row was loaded ("12 rows read, 12 loaded") and nothing of the rows the
    reader left out, which only the JD Edwards files page's card said. They are said once for the table, counted
    over its chunks and parts, in the reader's words and naming its files, under the warnings in --json, and counted
    as skipped, not loaded; a row with a G/L date that is not one is kept, as the reader keeps it. A chunk of such
    rows alone keeps nothing and the load goes on (B-3485)."""
    good = [_gl_rows(7101, 3), _gl_rows(7104, 3)]
    bad = [[list(row) for row in rows] for rows in good]
    bad[0][2][6] = "n/a"  # (7102's cost)
    bad[0][4][3] = "notadate"  # (7103's cost: kept, its voucher undated)
    bad[1][2][6] = "abc"  # (7105's cost)
    bad[1][5][0] = ""  # (7106's payable line: no document)
    left = "3 rows left out, because the account, the amount or the voucher it belongs to could not be read"
    for sheet in (None, 2):
        folder = _gl_parts(tmp_path / f"bad {sheet}", bad, sheet)
        code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", "3", "--json",
                         db=tmp_path / f"bad {sheet}.db")  # fmt: skip
        said = json.loads(out)["tables"]["journal"]
        assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (12, 9, 3), said
        warned = [line for line in said["warnings"] if left in line]
        last = "F0911_00001_P02.xlsx (Sheet)" if sheet else "F0911_00001_P02.csv"
        assert warned == [f"{left}: in F0911_00001_P01.csv to {last}."], said
        code, text = _cli(str(folder), "--only", "journal", "--chunk-rows", "3",
                          db=tmp_path / f"text {sheet}.db")  # fmt: skip
        assert code == 0 and "journal: 2 files, 12 rows read, 9 loaded." in text and text.count(left) == 1, text
    code, out = _cli(str(_gl_parts(tmp_path / "good", good)), "--only", "journal", "--chunk-rows", "3", "--json",
                     db=tmp_path / "good.db")  # fmt: skip
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (12, 12, 0), said
    assert not said["warnings"] and "left out" not in out, said


def test_rows_of_a_printed_transaction_journal_the_reader_could_not_read_are_said_with_their_file_and_rows(tmp_path):
    """The Transaction Journal (R09321) saved as CSV, each file read whole, a line with no amount and no Grand Total
    row to show it: `jde import` said only that the file was loaded. The row left out is said with its file and its
    row in that file, as the reader numbers it (B-3485)."""
    head = (
        "R09321,,,,,,,,MADE-UP CO.,,,,,,,,,,10/02/2026,08:15:00\r\n"
        "Number,  Co, G/L Date,                       Account Number,,,,               Description,,      Debit "
        "Amount,,     Credit Amount,,             Remark,, Number,                   Name\r\n"
    )
    lines = (
        "ZP,00001,9/14/2026,  1110.6300,,,,Supplies,,84.15,,,,Sept supplies,,20001,RIDGEWAY\r\n"
        ",,,  1000.4110,,,,Trade Payables,,,,84.15,,Sept supplies,,20001,RIDGEWAY\r\n"
        "ZP,00001,9/21/2026,  1110.6300,,,,Supplies,,40.30,,,,Sept toner,,20001,RIDGEWAY\r\n"
        ",,,  1110.6420,,,,Freight,,,,,,Sept toner,,20001,RIDGEWAY\r\n"
        ",,,  1000.4110,,,,Trade Payables,,,,40.30,,Sept toner,,20001,RIDGEWAY\r\n"
    )
    (tmp_path / "pull").mkdir()
    (tmp_path / "pull" / "R09321_00001.csv").write_text(head + lines, encoding="utf-8", newline="")  # (B-3506)
    code, out = _cli(str(tmp_path / "pull"), "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    left = ("1 row left out, because the account, the amount or the voucher it belongs to could not be read: in "
            "R09321_00001.csv, row 6.")  # fmt: skip
    assert code == 0 and said["warnings"] == [left], said


def test_g_l_rows_and_documents_the_reader_leaves_out_are_said_once_for_the_table_and_not_counted_as_loaded(tmp_path):
    """A G/L pull in two parts and chunks of a few rows holding a document voided in JD Edwards (V), one JD Edwards
    reverses by itself next period (R), lines of another ledger than the actual amounts, a line with no account and a
    total row: `jde import` said every row was loaded and nothing of what the reader left out, and a chunk of the
    reversed document alone failed the table. Each is said once for the table, in the reader's words, counted over
    its chunks; the rows left out are not counted as loaded (a void's are: it takes its voucher out of the learning),
    and the load goes on (B-3486)."""
    first, second = _gl_rows(7201, 4), _gl_rows(7205, 4)
    for row in first[2:4]:  # (7202 voided)
        row[9] = "V"
    for row in second[4:6]:  # (7207 reversed by itself)
        row[9] = "R"
    first.insert(5, ["7203", "ZP", "00001", "2026-09-05", "3", "1110.6300", "12.00", "20001", "RIDGEWAY", "", "BA"])
    second.insert(1, ["7205", "ZP", "00001", "2026-09-03", "3", "1110.6300", "9.40", "20001", "RIDGEWAY", "", "BA"])
    second.insert(3, ["7206", "ZP", "00001", "2026-09-04", "3", "1110.6300", "5.10", "20001", "RIDGEWAY", "", "BU"])
    first[0][5] = ""  # (7201's cost: no account)
    second.append(["", "", "", "", "", "", "1204.75", "", "", "", ""])  # (a total row)
    folder = _gl_parts(tmp_path / "pull", [first, second])
    code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", "2", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 0, (said["warnings"], said["said"])
    # (left out: 7207's two rows, three of other ledgers, the one with no account and the total row)
    assert (said["read"], said["imported"], said["skipped"]) == (20, 13, 7), said
    assert said["warnings"] == [
        "1 row left out, because the account, the amount or the voucher it belongs to could not be read: in "
        "F0911_00001_P01.csv to F0911_00001_P02.csv."
    ], said
    reader = jde_import.journal
    for line in (
        reader.voided_said(1),
        reader.reversing_said(1, 2),
        reader.ledgers_said([("BA", 2), ("BU", 1)]),
        reader.skipped_said(0, 1),
    ):
        assert said["said"].count(line) == 1, (line, said["said"])


def test_the_rows_of_entries_jd_edwards_reverses_by_itself_are_said_so_the_rows_left_out_add_up(tmp_path):
    """G/L lines holding two entries JD Edwards reverses by itself next period (R), cut across chunks, and a total
    row: the load counted their rows as skipped but said the entries alone ("2 entries ... were left out"), so the
    rows read did not add up to the rows loaded and the rows said left out. Their rows are said too (B-3513)."""
    first, second = _gl_rows(7321, 3), _gl_rows(7324, 3)
    for row in first[2:4] + second[0:2]:  # (7322 and 7324 reversed by themselves)
        row[9] = "R"
    second.append(["", "", "", "", "", "", "418.30", "", "", "", ""])  # (a total row)
    folder = _gl_parts(tmp_path / "pull", [first, second])
    code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", "3", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (13, 8, 5), said
    reversing = (
        "2 entries JD Edwards reverses by itself in the next period (a line marked R, an accrual; 4 rows) were left "
        "out: nothing is learned from them."
    )
    assert said["said"].count(reversing) == 1 and jde_import.journal.skipped_said(0, 1) in said["said"], said


def test_open_po_lines_skipped_for_no_po_number_are_not_counted_as_loaded(tmp_path, truth):
    """An open PO lines pull, as CSV parts and as a workbook's sheet, some of its rows with no order number: the load
    said them skipped ("3 rows skipped (no PO number ...)") but counted every row as loaded ("N rows read, N loaded").
    The rows skipped are counted as skipped, not loaded, as the receipts' are (B-3232, B-3487)."""
    import openpyxl

    rows = made.pull_rows(truth)["purchase_orders"]
    titles = made._titles("purchase_orders")
    at = titles.index("Order Number")
    spoiled = [[*row[:at], "", *row[at + 1 :]] if n in (1, 4, 6) else list(row) for n, row in enumerate(rows)]
    made.write_pull(tmp_path / "csv", "purchase_orders", spoiled, "00001", part_rows=5)
    (tmp_path / "book").mkdir()
    book = openpyxl.Workbook()
    for row in [titles, *spoiled]:
        book.active.append([made._csv_cell(cell) for cell in row])
    book.save(tmp_path / "book" / "F4311_00001.xlsx")
    for folder in ("csv", "book"):
        code, out = _cli(str(tmp_path / folder), "--json", "--chunk-rows", "4", db=tmp_path / f"{folder}.db")
        said = json.loads(out)["tables"]["pos"]
        assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (len(rows), len(rows) - 3, 3), said
        assert "3 rows skipped (no PO number" in " ".join(said["said"]), said


def test_open_po_lines_given_twice_by_overlapping_parts_are_counted_once_as_loaded(tmp_path, truth):
    """Open PO lines whose parts overlap, two lines given twice with their line numbers: the load kept each once and
    said so ("2 rows repeat a row of the same key ... each was kept once"), but counted every row read as loaded, where
    the voucher list and the G/L lines count such rows as skipped. They are counted as skipped (B-3515)."""
    rows = made.pull_rows(truth)["purchase_orders"]
    made.write_pull(tmp_path / "pull", "purchase_orders", [*rows, rows[0], rows[2]], "00001", part_rows=5)
    code, out = _cli(str(tmp_path / "pull"), "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["pos"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (len(rows) + 2, len(rows), 2), said
    assert any(line.startswith("2 rows repeat a row of the same key") for line in said["said"]), said
    with Store(tmp_path / "ap.db")._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM po_lines").fetchone()[0] == len(rows)


def test_chart_rows_the_load_rejects_are_not_counted_as_loaded(tmp_path, truth):
    """A chart pull some of whose account rows have no business unit: the load said them rejected ("2 rejected") but
    counted every row as loaded. The rows rejected are counted as skipped, not loaded (B-3488)."""
    rows = made.pull_rows(truth)["chart"]
    titles = made._titles("chart")
    unit, obj = titles.index("Business Unit"), titles.index("Object Account")
    accounts = [n for n, row in enumerate(rows) if made._csv_cell(row[obj])][:2]
    spoiled = [[*row[:unit], "", *row[unit + 1 :]] if n in accounts else list(row) for n, row in enumerate(rows)]
    made.write_pull(tmp_path / "pull", "chart", spoiled, "00001")
    code, out = _cli(str(tmp_path / "pull"), "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["chart"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (len(rows), len(rows) - 2, 2), said
    assert "2 rejected" in " ".join(said["said"]), said


def test_business_units_the_load_leaves_out_are_not_counted_as_loaded(tmp_path, truth):
    """A business units pull, three of its rows with no business unit: the load said them left out ("Left out (rows
    with no business unit): 3") but counted every row as loaded. They are counted as skipped, not loaded (B-3489)."""
    rows = made.pull_rows(truth)["units"]
    at = made._titles("units").index("Job Number")
    spoiled = [[*row[:at], "", *row[at + 1 :]] if n in (2, 5, 7) else list(row) for n, row in enumerate(rows)]
    made.write_pull(tmp_path / "pull", "units", spoiled, "00001")
    code, out = _cli(str(tmp_path / "pull"), "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["units"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (len(rows), len(rows) - 3, 3), said
    assert "Left out (rows with no business unit): 3." in " ".join(said["said"]), said


def test_supplier_rows_with_no_name_or_of_employees_are_said_and_not_counted_as_loaded(tmp_path, truth):
    """A supplier master pull, three of its rows with no name and two an employee's (search type E): the rows with no
    name were left out with nothing said, and both counted as loaded ("N rows read, N loaded"). The rows with no name
    are said, as the employees' are, and the rows left out counted as skipped, not loaded (B-3490)."""
    rows = made.pull_rows(truth)["supplier_master"]
    titles = made._titles("supplier_master")
    name, kind = titles.index("Alpha Name"), titles.index("Sch Typ")
    spoiled = [list(row) for row in rows]
    for n in (1, 6, 9):
        spoiled[n][name] = ""
    for n in (3, 11):
        spoiled[n][kind] = "E"
    made.write_pull(tmp_path / "pull", "supplier_master", spoiled, "00001", part_rows=8)
    code, out = _cli(str(tmp_path / "pull"), "--json", "--chunk-rows", "5", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["suppliers"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (len(rows), len(rows) - 5, 5), said
    assert Store(tmp_path / "ap.db").master_vendor_count() == len(rows) - 5
    told = " ".join(said["said"])
    assert "Left out: 3 rows with no supplier name." in told and told.count("with no supplier name") == 1, told
    assert "Left out: 2 rows of search type E (employees)" in told and told.count("search type E") == 1, told


def test_set_up_table_rows_the_load_leaves_out_are_not_counted_as_loaded(tmp_path, truth):
    """The payment terms and the tax areas, a row of each with a number that is not one: the load said it left out
    ("1 row left out (...)") but counted every row as loaded. It is counted as skipped, not loaded (B-3491)."""
    for key, table, column in (("payment_terms", "terms", "Net Days to Pay"), ("tax_areas", "tax", "Tax Rate 1")):
        rows = made.pull_rows(truth)[key]
        at = made._titles(key).index(column)
        spoiled = [[*row[:at], "n/a", *row[at + 1 :]] if n == 1 else list(row) for n, row in enumerate(rows)]
        made.write_pull(tmp_path / key, key, spoiled, "00001")
        code, out = _cli(str(tmp_path / key), "--json", db=tmp_path / f"{key}.db")
        said = json.loads(out)["tables"][table]
        assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (len(rows), len(rows) - 1, 1), said
        assert "1 row left out" in " ".join(said["said"]), said


def test_vendor_information_list_rows_left_out_are_said_and_not_counted_as_loaded(tmp_path, truth):
    """The vendor information list, two of its rows with no name and one with no supplier number, loaded by `jde
    import` (and Load all): it said only the suppliers added and updated, and counted every row as loaded, its
    totals row too; the page's card said the rows left out. They are said in the card's words and counted as
    skipped, not loaded (B-3492)."""
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(made.vendor_info_xlsx(truth)))
    sheet = book.worksheets[0]
    rows = sheet.max_row - 1
    for row in (3, 8):
        sheet.cell(row, 2).value = None
    sheet.cell(5, 1).value = None
    (tmp_path / "pull").mkdir()
    book.save(tmp_path / "pull" / made.VENDOR_INFO_FILE)
    code, out = _cli(str(tmp_path / "pull"), "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["suppliers"]
    # (and the list's own totals row at its end)
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (rows, rows - 4, 4), said
    left = "Left out: 1 row of totals at the end; 1 row without a supplier number; 2 rows without a name."
    assert left in said["said"], said


def test_receivers_sheet_rows_skipped_are_not_counted_as_loaded(tmp_path):
    """The receivers as a workbook's sheet, a row with no order number: the load said it skipped but counted it as
    loaded, where the same rows as CSV count only the receipts kept (B-3232). The sheet's are counted the same way
    (B-3493)."""
    import openpyxl

    book = openpyxl.Workbook()
    for row in (["Match Type", "Order Number", "Or Ty", "Order Co", "Order Suffix", "Line Number", "Number of Lines",
                 "Receipt Document", "Quantity Received", "Amount Received", "Receipt Date"],
                ["1", "7410", "ZB", "00001", "000", "1.000", "1", "8910", "3", "96.60", "2026-10-14"],
                ["1", "", "ZB", "00001", "000", "2.000", "1", "8911", "1", "14.25", "2026-10-14"],
                ["1", "7411", "ZB", "00001", "000", "1.000", "1", "8912", "5", "230.00", "2026-10-15"]):  # fmt: skip
        book.active.append(row)
    (tmp_path / "pull").mkdir()
    book.save(tmp_path / "pull" / "F43121_00001.xlsx")
    code, out = _cli(str(tmp_path / "pull"), "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["receivers"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (3, 2, 1), said
    assert "1 row skipped" in " ".join(said["said"]), said


def test_a_replace_by_files_of_no_row_is_refused_in_words_right_for_every_table(tmp_path, truth):
    """The refusal of a replace by files of column titles alone said of the receipts "nothing was loaded, the receipts
    is as it was". It says, for every table it names, that what was kept is as it was (B-3494)."""
    folder = tmp_path / "empty"
    made.write_pull(folder, "receivers", [], "00210")
    code, out = _cli(str(folder), "--mode", "replace", db=tmp_path / "ap.db")
    assert code == 1 and "would empty the receipts: nothing was loaded, and what was kept is as it was." in out, out
    for what in set(jde_import.EMPTIED.values()):
        assert f"the {what} is as it was" not in jde_import.NOTHING_TO_REPLACE.format(what=what)


def _journal_rows(db: Path) -> list[list[tuple]]:
    """Every row of the past coding's tables, as kept: what a refused load must leave as it was, row for row."""
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return [conn.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()  # noqa: S608
                for name in ("journal_files", "journal_vouchers", "journal_lines", "journal_voids")]  # fmt: skip


def test_a_g_l_pull_none_of_whose_rows_can_be_read_is_refused_and_forgets_nothing(tmp_path):
    """A G/L pull whose every amount is not a number (a column filled in wrong, say), in chunks: before B-3485 it was
    refused ("No voucher could be read"), exit code 1. Each chunk of such rows alone then kept nothing and the load
    went on, so the pull ended with exit code 0, "0 loaded", and with --mode replace forgot all the past coding kept.
    It is refused again, as the reader refuses it, in both modes, and what was kept is as it was (B-3495)."""
    db = tmp_path / "ap.db"
    code, out = _cli(str(_gl_parts(tmp_path / "good", [_gl_rows(7301, 3)])), "--only", "journal", db=db)
    assert code == 0, out
    before = _journal_rows(db)
    rows = _gl_rows(7401, 6)
    bad = [rows[:6], rows[6:]]
    for rows in bad:
        for row in rows:
            row[6] = "abc"
    folder = _gl_parts(tmp_path / "bad", bad)
    for mode in ("upsert", "replace"):
        code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", "4", "--mode", mode, "--json", db=db)
        said = json.loads(out)["tables"]["journal"]
        assert code == 1 and said["imported"] == 0, (mode, said)
        assert any("No voucher could be read" in line for line in said["warnings"]), (mode, said)
        assert _journal_rows(db) == before, mode


def test_a_refusal_in_the_readers_own_words_says_not_loaded_once_under_its_table(tmp_path, truth):
    """A table refused for a reason whose own words begin "Not loaded:" (the past coding's reader, the chart's and the
    business units' cut-short guards: a card says them alone) was said under the table's label as "journal: not
    loaded. Not loaded: No voucher could be read from this file.", in the text and under --json. It is said once
    (B-3516)."""
    db = tmp_path / "ap.db"
    rows = _gl_rows(7611, 4)
    for row in rows:
        row[6] = "n/a"
    folder = _gl_parts(tmp_path / "gl", [rows[:5], rows[5:]])
    once = "journal: not loaded. No voucher could be read from this file."
    for mode in ("upsert", "replace"):
        code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", "3", "--mode", mode, db=db)
        assert code == 1 and out.splitlines() == [once], (mode, out)
        code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", "3", "--mode", mode, "--json", db=db)
        said = json.loads(out)["tables"]["journal"]
        assert code == 1 and said["warnings"] == [once] and said["said"] == [], (mode, said)
    printed = tmp_path / "printed"
    printed.mkdir()
    (printed / "R09321_00001.csv").write_text(
        "R09321,,,,,,,,MADE-UP CO.,,,,,,,,,,11/03/2026,09:40:00\r\n"
        "Number,  Co, G/L Date,                       Account Number,,,,               Description,,      Debit "
        "Amount,,     Credit Amount,,             Remark,, Number,                   Name\r\n",
        encoding="utf-8",
        newline="",
    )
    code, out = _cli(str(printed), "--json", db=db)
    assert code == 1 and json.loads(out)["tables"]["journal"]["warnings"] == [once], out
    store = Store(db)
    assert _run(store, _units_and_chart(tmp_path / "whole", truth))["ok"]
    pulled = made.pull_rows(truth)
    part = _units_and_chart(tmp_path / "part", truth, pulled["units"][:3])
    _chart_pull(part, [r for r in pulled["chart"] if r[2]][:5])
    code, out = _cli(str(part), "--mode", "replace", db=db)
    tables = json.loads(_cli(str(part), "--mode", "replace", "--json", db=db)[1])["tables"]
    assert code == 1 and "Not loaded" not in out, out
    for table, words in (("chart", "The file has less than half the accounts loaded now of company 00210"),
                         ("units", "Loading this file in place of the business units kept would leave")):  # fmt: skip
        warnings = tables[table]["warnings"]
        assert [line for line in out.splitlines() if line.startswith(f"{table}: not loaded.")] == warnings, out
        assert warnings[0].startswith(f"{table}: not loaded. {words}"), warnings


def test_a_replace_of_g_l_lines_with_rows_that_cannot_be_read_is_refused_unless_yes(tmp_path):
    """`jde import --mode replace` of G/L lines some of whose rows hold an amount that is not a number or no document
    number: it forgot all the past coding kept and kept only the rows it could read, exit code 0, though "with --mode
    replace a table is loaded whole or not at all". It is refused, the past coding kept row for row, saying how many
    rows could not be read, why, where, and that --yes loads the rest; with --yes it loads, the rows said as in the
    default mode. The printed Transaction Journal too (B-3495)."""
    db = tmp_path / "ap.db"
    code, out = _cli(str(_gl_parts(tmp_path / "good", [_gl_rows(7501, 4)])), "--only", "journal", db=db)
    assert code == 0, out
    before = _journal_rows(db)
    rows = _gl_rows(7501, 6)
    bad = [rows[:6], rows[6:]]
    bad[0][1][6] = "n/a"  # (7501's payable line)
    bad[1][4][0] = ""  # (7506's cost: no document)
    folder = _gl_parts(tmp_path / "bad", bad)
    left = "2 rows of it could not be read (the account, the amount or the voucher it belongs to), in "
    for chunk in ("3", "100"):
        code, out = _cli(str(folder), "--only", "journal", "--mode", "replace", "--chunk-rows", chunk, "--json", db=db)
        said = json.loads(out)["tables"]["journal"]
        assert code == 1 and said["imported"] == 0, said
        assert said["warnings"] == [
            f"journal: not loaded. {left}F0911_00001_P01.csv to F0911_00001_P02.csv. Give --yes to replace the past "
            f"coding without them. {jde_import.UNDONE}"
        ], said
        assert _journal_rows(db) == before
    code, out = _cli(str(folder), "--only", "journal", "--mode", "replace", "--chunk-rows", "3", "--yes", "--json",
                     db=db)  # fmt: skip
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (12, 10, 2), said
    assert said["warnings"] == [
        "2 rows left out, because the account, the amount or the voucher it belongs to could not be read: in "
        "F0911_00001_P01.csv to F0911_00001_P02.csv."
    ], said
    kept = Store(db).journal_vouchers()
    assert (len(kept), sum(len(voucher["lines"]) for voucher in kept)) == (6, 10), kept
    head = (
        "R09321,,,,,,,,MADE-UP CO.,,,,,,,,,,10/02/2026,08:15:00\r\n"
        "Number,  Co, G/L Date,                       Account Number,,,,               Description,,      Debit "
        "Amount,,     Credit Amount,,             Remark,, Number,                   Name\r\n"
        "ZP,00001,9/14/2026,  1110.6300,,,,Supplies,,73.40,,,,Sept supplies,,20001,RIDGEWAY\r\n"
        ",,,  1110.6420,,,,Freight,,,,,,Sept supplies,,20001,RIDGEWAY\r\n"
        ",,,  1000.4110,,,,Trade Payables,,,,73.40,,Sept supplies,,20001,RIDGEWAY\r\n"
    )
    (tmp_path / "printed").mkdir()
    (tmp_path / "printed" / "R09321_00001.csv").write_text(head, encoding="utf-8", newline="")  # (B-3506)
    before = _journal_rows(db)
    code, out = _cli(str(tmp_path / "printed"), "--mode", "replace", "--json", db=db)
    said = json.loads(out)["tables"]["journal"]
    assert code == 1 and said["warnings"] == [
        f"journal: not loaded. 1 row of it could not be read (the account, the amount or the voucher it belongs to), "
        f"in R09321_00001.csv, row 4. Give --yes to replace the past coding without them. {jde_import.UNDONE}"
    ], said
    assert _journal_rows(db) == before


def test_vouchers_with_no_g_l_date_that_could_be_read_are_said_once_for_the_table(tmp_path):
    """G/L lines in two parts and chunks of a few rows, two vouchers' G/L dates not dates, and a printed Transaction
    Journal with one: each voucher is kept, as the reader keeps it, and the JD Edwards files page's card says them,
    but `jde import` said only "loaded". It says them once for the table, in the reader's words, naming the files of
    a pull's chunks (their rows numbered their own way) and a printed file's rows; a good pull says nothing of it
    (B-3501)."""
    good = [_gl_rows(8901, 3), _gl_rows(8904, 3)]
    bad = [[list(row) for row in rows] for rows in good]
    for row in (bad[0][2], bad[0][3], bad[1][4], bad[1][5]):  # (8902 and 8906)
        row[3] = "2026-13-40"
    code, out = _cli(str(_gl_parts(tmp_path / "bad", bad)), "--only", "journal", "--chunk-rows", "3", "--json",
                     db=tmp_path / "bad.db")  # fmt: skip
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (12, 12, 0), said
    assert said["warnings"] == [
        "2 vouchers with no G/L date that could be read: in F0911_00001_P01.csv to F0911_00001_P02.csv."
    ], said
    with contextlib.closing(sqlite3.connect(tmp_path / "bad.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM journal_vouchers WHERE gl_date = ''").fetchone()[0] == 2
    code, text = _cli(str(_gl_parts(tmp_path / "text", bad)), "--only", "journal", "--chunk-rows", "3",
                      db=tmp_path / "text.db")  # fmt: skip
    assert code == 0 and text.count("with no G/L date") == 1, text
    code, out = _cli(str(_gl_parts(tmp_path / "good", good)), "--only", "journal", "--chunk-rows", "3", "--json",
                     db=tmp_path / "good.db")  # fmt: skip
    assert code == 0 and "with no G/L date" not in out, out
    (tmp_path / "printed").mkdir()
    (tmp_path / "printed" / "R09321_00001.csv").write_text(
        "R09321,,,,,,,,MADE-UP CO.,,,,,,,,,,10/02/2026,08:15:00\r\n"
        "Number,  Co, G/L Date,                       Account Number,,,,               Description,,      Debit "
        "Amount,,     Credit Amount,,             Remark,, Number,                   Name\r\n"
        "ZP,00001,10/07/2026,  1110.6300,,,,Supplies,,18.90,,,,Oct pens,,20001,SOUTHWIND\r\n"
        ",,,  1000.4110,,,,Trade Payables,,,,18.90,,Oct pens,,20001,SOUTHWIND\r\n"
        "ZP,00001,13/45/2026,  1110.6300,,,,Supplies,,52.70,,,,Oct paper,,20001,SOUTHWIND\r\n"
        ",,,  1000.4110,,,,Trade Payables,,,,52.70,,Oct paper,,20001,SOUTHWIND\r\n",
        encoding="utf-8",
        newline="",  # (the same bytes on every system: B-3506)
    )
    code, out = _cli(str(tmp_path / "printed"), "--json", db=tmp_path / "printed.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and said["warnings"] == [
        "1 voucher with no G/L date that could be read: in R09321_00001.csv, row 5."
    ], said


def test_g_l_dates_that_may_be_written_year_first_are_said_by_jde_import(tmp_path, monkeypatch):
    """G/L lines exported with a Date Format of YMD (26/03/05: 5 March 2026, J-73) read with the year last, and the
    reader says so and how to export four-digit years (B-3797). `jde import`, the pull's way in, says it once for the
    table, of a pull in parts and chunks and of a printed journal; a pull printed day first says nothing of it
    (B-3844). A later pull of some of the same rows, whose own dates do not look written year first, keeps no
    document twice (B-3882)."""
    from ap_coder.erp import journal

    monkeypatch.setattr(journal, "_today", lambda: dt.date(2026, 12, 19))
    days = ("26/03/05", "26/03/20", "26/04/30")
    rows = _gl_rows(8901, 3)
    for n, row in enumerate(rows):
        row[3] = days[n // 2]
    code, out = _cli(str(_gl_parts(tmp_path / "ymd", [rows[:4], rows[4:]])), "--only", "journal", "--chunk-rows",
                     "2", "--json", db=tmp_path / "ymd.db")  # fmt: skip
    warnings = json.loads(out)["tables"]["journal"]["warnings"]
    year_first = [w for w in warnings if "may be written year first" in w]
    assert code == 0 and len(year_first) == 1, warnings
    assert "26/03/05: 5 March 2026 or 26 March 2005" in year_first[0] and "four-digit years" in year_first[0]
    assert "counted twice" in year_first[0]
    since = _gl_rows(8904, 1)
    for row in since:
        row[3] = "26/12/18"
    code, out = _cli(str(_gl_parts(tmp_path / "since", [rows[:2] + since])), "--only", "journal", "--json",
                     db=tmp_path / "ymd.db")  # fmt: skip
    with contextlib.closing(sqlite3.connect(tmp_path / "ymd.db")) as conn:
        kept = conn.execute("SELECT gl_date FROM journal_vouchers WHERE counted = 1 ORDER BY gl_date").fetchall()
    assert code == 0 and kept == [("2005-03-26",), ("2018-12-26",), ("2020-03-26",), ("2030-04-26",)]
    (tmp_path / "printed").mkdir()
    (tmp_path / "printed" / "R09321_00001.csv").write_text(
        "R09321,,,,,,,,MADE-UP CO.,,,,,,,,,,10/02/2026,08:15:00\r\n"
        "Number,  Co, G/L Date,                       Account Number,,,,               Description,,      Debit "
        "Amount,,     Credit Amount,,             Remark,, Number,                   Name\r\n"
        "ZP,00001,26/03/05,  1110.6300,,,,Supplies,,18.90,,,,Mar pens,,20001,SOUTHWIND\r\n"
        ",,,  1000.4110,,,,Trade Payables,,,,18.90,,Mar pens,,20001,SOUTHWIND\r\n"
        "ZP,00001,26/04/30,  1110.6300,,,,Supplies,,52.70,,,,Apr paper,,20001,SOUTHWIND\r\n"
        ",,,  1000.4110,,,,Trade Payables,,,,52.70,,Apr paper,,20001,SOUTHWIND\r\n",
        encoding="utf-8",
        newline="",  # (the same bytes on every system: B-3506)
    )
    code, out = _cli(str(tmp_path / "printed"), "--json", db=tmp_path / "printed.db")
    warnings = json.loads(out)["tables"]["journal"]["warnings"]
    year_first = [w for w in warnings if "may be written year first" in w]
    assert code == 0 and len(year_first) == 1 and "26/03/05: 5 March 2026 or 26 March 2005" in year_first[0], warnings
    for n, row in enumerate(rows):
        row[3] = ("05/03/26", "20/03/26", "30/04/26")[n // 2]
    code, out = _cli(str(_gl_parts(tmp_path / "dmy", [rows])), "--only", "journal", "--json", db=tmp_path / "dmy.db")
    assert code == 0 and "year first" not in out, out


def test_open_po_lines_whose_line_number_is_not_a_number_are_not_taken_for_repeats_of_each_other(tmp_path):
    """An open PO lines pull holding two lines of one order whose line number is not a number ('x'): `jde import`
    took the second for a repeat of the first ("rows repeat a row of the same key ... each kept once") and lost it,
    where the JD Edwards files page's card keeps both. Such a row is never a repeat, as one with no line number is
    not: both are kept, each with no JD Edwards line number (an invoice matched to it is held, saying so), and nothing
    is said of a repeat (B-3502)."""
    titles = ["Order Number", "Or Ty", "Order Co", "Order Suffix", "Line Number", "Supplier Name", "Line Description",
              "Quantity Ordered", "Unit Cost", "Original Ordered Amount", "Last Status", "Next Status"]  # fmt: skip
    lines = [("x", "SAND BAGS", "30", "4.15", "124.50"), ("x", "STAKES", "12", "2.40", "28.80"),
             ("3.000", "TARP 10X12", "2", "17.95", "35.90")]  # fmt: skip
    (tmp_path / "pull").mkdir()
    with (tmp_path / "pull" / "F4311_00001_P01.csv").open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\r\n").writerows(
            [titles, *[["7340", "ZB", "00001", "000", *line[:2], line[1], *line[2:], "220", "400"] for line in lines]]
        )
    code, out = _cli(str(tmp_path / "pull"), "--only", "pos", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["pos"]
    assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (3, 3, 0), said
    assert not any("repeat" in line for line in said["said"] + said["warnings"]), said
    with contextlib.closing(sqlite3.connect(tmp_path / "ap.db")) as conn:
        kept = sorted(conn.execute("SELECT description, erp_line, amount FROM po_lines").fetchall())
    assert kept == [("SAND BAGS", "", 124.5), ("STAKES", "", 28.8), ("TARP 10X12", "3.000", 35.9)], kept


_PO_TITLES = ["Order Number", "Or Ty", "Order Co", "Order Suffix", "Line Number", "Supplier Name", "Line Description",
              "Quantity Ordered", "Unit Cost", "Original Ordered Amount", "Last Status", "Next Status"]  # fmt: skip


def _po_parts(folder: Path, parts: list[list[tuple]], numbered: bool = True) -> Path:
    """Open PO lines of supplier SOUTHWIND, company 00001, in numbered parts, each line (order, order type, line number,
    description, quantity, unit cost, amount); ``numbered``: with the Line Number column, else without it."""
    titles = _PO_TITLES if numbered else [t for t in _PO_TITLES if t != "Line Number"]
    folder.mkdir()
    for n, lines in enumerate(parts, 1):
        rows = [[order, kind, "00001", "000", line, "SOUTHWIND", *rest, "220", "400"]
                for order, kind, line, *rest in lines]  # fmt: skip
        with (folder / f"F4311_00001_P{n:02}.csv").open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle, lineterminator="\r\n").writerows(
                [titles, *[row if numbered else row[:4] + row[5:] for row in rows]]
            )
    return folder


def _po_load(folder: Path, db: Path, *more: str) -> dict:
    code, out = _cli(str(folder), "--only", "pos", "--json", *more, db=db)
    assert code == 0, out
    return json.loads(out)["tables"]["pos"]


_UNNUMBERED = [[("7410", "ZB", "", "SAND BAGS", "30", "4.15", "124.50"), ("7410", "ZB", "x", "STAKES", "12", "2.40",
                                                                          "28.80"),
                ("7411", "ZB", "", "ROPE", "50", "0.85", "42.50"), ("7411", "ZB", "", "GLOVES", "6", "3.25", "19.50")],
               [("7410", "ZB", "x", "TARP 10X12", "2", "17.95", "35.90"),
                ("7412", "ZM", "", "SHOVEL", "3", "21.40", "64.20")]]  # fmt: skip


@pytest.mark.parametrize("numbered", [False, True], ids=["no line number column", "blank or x"])
def test_the_same_pull_of_po_lines_with_no_line_number_loaded_again_changes_nothing(tmp_path, numbered):
    """A pull of open PO lines with no JD Edwards line number (no such column, or its cells blank or 'x'), order 7410
    split across its two parts, loaded again: each load added every such line of each order again beside those kept
    (a line kept has AP Coder's number, one given none, so none was ever the other), the orders growing at every
    scheduled load. The same pull again, in chunks or whole, three times, leaves the same lines and says nothing
    added or changed; a default load ends where a replace of it ends; what each says adds up (B-3508)."""
    folder = _po_parts(tmp_path / "pull", _UNNUMBERED, numbered)
    db = tmp_path / "ap.db"
    first = _po_load(folder, db, "--chunk-rows", "2")
    assert (first["read"], first["imported"], first["skipped"]) == (6, 6, 0) and "changed" not in first, first
    assert first["said"] == ["Open purchase order lines: 6 lines of 3 orders merged by line into the orders kept (none "
                             "of the lines kept changed; 3 orders new)."], first  # fmt: skip
    kept = _orders_state(Store(db))
    assert [len(lines) for _key, _head, lines in kept] == [3, 2, 1], kept
    for chunk in ("2", "2", "1000"):
        again = _po_load(folder, db, "--chunk-rows", chunk)
        assert (again["read"], again["imported"], again["skipped"]) == (6, 6, 0) and "changed" not in again, again
        assert again["said"] == ["Open purchase order lines: 6 lines of 3 orders merged by line into the orders kept "
                                 "(none of the lines kept changed; 0 orders new)."], again  # fmt: skip
        assert _orders_state(Store(db)) == kept, chunk
    _po_load(folder, tmp_path / "whole.db", "--mode", "replace")
    assert _orders_state(Store(tmp_path / "whole.db")) == kept


def test_a_refresh_of_po_lines_kept_with_no_line_number_takes_them_out_of_the_orders_it_gives(tmp_path):
    """Lines kept with no JD Edwards line number cannot be merged by line (F4311's key ends with the line number):
    an order the refresh gives keeps the refresh's own such lines, not those kept beside them. Lines kept unnumbered
    given again with their numbers leave the numbered lines alone; an order of both kinds has its numbered lines
    merged by line (one changed, one not given kept) and its unnumbered as given; an order not given is untouched.
    What the load says is what changed, the lines taken out said with how such a pull is loaded (B-3508)."""
    db = tmp_path / "ap.db"
    mixed = [("7413", "ZB", "1.000", "PAINT", "4", "12.60", "50.40"), ("7413", "ZB", "", "BRUSH", "5", "3.10", "15.50"),
             ("7413", "ZB", "2.000", "ROLLER", "2", "6.75", "13.50")]  # fmt: skip
    _po_load(_po_parts(tmp_path / "first", [_UNNUMBERED[0][:3] + _UNNUMBERED[1][:1] + mixed]), db)
    before = {key: lines for key, _head, lines in _orders_state(Store(db))}
    numbered = [("7410", "ZB", f"{n}.000", *line[3:]) for n, line in enumerate(_UNNUMBERED[0][:2] + _UNNUMBERED[1][:1],
                                                                               1)]  # fmt: skip
    refresh = [*numbered, ("7413", "ZB", "1.000", "PAINT", "6", "12.60", "75.60"),
               ("7413", "ZB", "", "BRUSH", "8", "3.10", "24.80")]  # fmt: skip
    said = _po_load(_po_parts(tmp_path / "refresh", [refresh]), db)
    store = Store(db)
    lines = {key: [(li["description"], li["erp_line"], li["amount"]) for li in store.purchase_order(key)["lines"]]
             for key in ("00001-ZB-7410", "00001-ZB-7411", "00001-ZB-7413")}  # fmt: skip
    assert lines == {
        "00001-ZB-7410": [("SAND BAGS", "1.000", 124.5), ("STAKES", "2.000", 28.8), ("TARP 10X12", "3.000", 35.9)],
        "00001-ZB-7411": [("ROPE", "", 42.5)],
        "00001-ZB-7413": [("PAINT", "1.000", 75.6), ("BRUSH", "", 24.8), ("ROLLER", "2.000", 13.5)],
    }, lines
    assert {key: lines for key, _head, lines in _orders_state(store)}["00001-ZB-7411"] == before["00001-ZB-7411"]
    assert said["changed"] == {"orders": 2, "lines": 8, "first": ["00001-ZB-7410", "00001-ZB-7413"]}, said
    assert said["said"][0] == (
        "Open purchase order lines: 5 lines of 2 orders merged by line into the orders kept (3 added, 2 changed, 0 "
        "closed, 3 with no JD Edwards line number taken out, of 2 orders kept; 0 orders new)."
    ), said
    assert jde_loads.UNNUMBERED_TAKEN in said["said"], said
    # It names the whole load both ways, the command's and the page's (B-3512).
    assert "--mode replace" in jde_loads.UNNUMBERED_TAKEN and "as the whole pull" in jde_loads.UNNUMBERED_TAKEN
    again = _po_load(tmp_path / "refresh", db)
    assert "changed" not in again and jde_loads.UNNUMBERED_TAKEN not in again["said"], again


def test_open_po_lines_whose_line_number_is_negative_are_each_kept_with_no_line_number(tmp_path):
    """Two lines of one order with a negative line number ('-2' twice): `jde import` and card 6 kept one, the other
    lost with nothing said and counted as loaded. JD Edwards' line numbers are never negative (one under 1, '.250', is
    one): such a line has no JD Edwards line number, as one whose cell is 'x', each kept in its own place (B-3509)."""
    import pandas as pd

    lines = [("7430", "ZB", "-2", "CHAIN 3/8", "20", "5.65", "113.00"), ("7430", "ZB", "-2", "HOOKS", "4", "9.10",
                                                                        "36.40"),
             ("7430", "ZB", ".250", "SHACKLES", "6", "4.35", "26.10"), ("7430", "ZB", "2.000", "WIRE ROPE", "1",
                                                                         "48.75", "48.75")]  # fmt: skip
    wanted = [("CHAIN 3/8", "", 113.0), ("HOOKS", "", 36.4), ("SHACKLES", "0.250", 26.1), ("WIRE ROPE", "2.000", 48.75)]
    said = _po_load(_po_parts(tmp_path / "pull", [lines]), tmp_path / "ap.db")
    assert (said["read"], said["imported"], said["skipped"]) == (4, 4, 0), said
    card = Store(tmp_path / "card.db")
    frame = pd.read_csv(tmp_path / "pull" / "F4311_00001_P01.csv", dtype=str, keep_default_na=False)
    jde_loads.load_orders(card, [frame], actor="test")
    for store in (Store(tmp_path / "ap.db"), card):
        kept = store.purchase_order("00001-ZB-7430")["lines"]
        assert sorted((li["description"], li["erp_line"], li["amount"]) for li in kept) == wanted, kept
        assert all(li["line_number"] > 0 for li in kept), kept


_NUMBERED_PO = [("7450", "ZB", "1.000", "FENCE POST", "8", "11.25", "90.00"),
             ("7450", "ZB", "2.000", "POST CAP", "8", "1.85", "14.80"),
             ("7450", "ZB", "3.000", "WIRE MESH", "3", "27.40", "82.20"),
             ("7451", "ZB", "1.000", "GRAVEL BAG", "20", "6.35", "127.00"),
             ("7451", "ZB", "2.000", "EDGING", "10", "4.60", "46.00"),
             ("7452", "ZM", "1.000", "PAVER", "40", "2.15", "86.00"),
             ("7452", "ZM", "2.000", "SAND", "6", "9.90", "59.40")]  # fmt: skip


def _po_tables(db: Path) -> tuple[list, list]:
    """The purchase orders and their lines kept, row for row, their times of update too."""
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return (conn.execute("SELECT * FROM purchase_orders ORDER BY po_key").fetchall(),
                conn.execute("SELECT * FROM po_lines ORDER BY po_key, line_number").fetchall())  # fmt: skip


@pytest.mark.parametrize("numbered", [False, True], ids=["no line number column", "line numbers blank"])
def test_a_refresh_without_line_numbers_of_orders_kept_with_them_is_refused_not_kept_twice(tmp_path, numbered):
    """Open PO lines kept with their JD Edwards line numbers, then the same lines given without them (the column
    dropped from the report, or its cells blank) in the default mode: each line given has no key to merge by (F4311's
    key ends with the line number, J-29), so every line kept was carried over beside them, 7 lines kept as 14 and each
    order's amount doubled, said as "7 added, 7 changed". The refresh is refused for the whole table before a chunk
    is written, even when its first chunk is a new order that is fine, saying how many orders and lines and what to
    do, in the text, under --json and in a dry run, the lines kept row for row as they were; --yes does not load it;
    the whole pull loaded with --mode replace holds each line given once (B-3519)."""
    db = tmp_path / "ap.db"
    _po_load(_po_parts(tmp_path / "numbered", [_NUMBERED_PO]), db)
    before = _po_tables(db)
    assert len(before[1]) == 7 and round(sum(row[5] for row in before[1]), 2) == 505.40, before
    blank = [(order, kind, "", *rest) for order, kind, _line, *rest in _NUMBERED_PO]
    new = [("7449", "ZB", "", "TROWEL", "2", "8.45", "16.90"), ("7449", "ZB", "", "GLOVES", "4", "3.75", "15.00")]
    folder = _po_parts(tmp_path / "given", [new + blank[:3], blank[3:]], numbered)
    refused = (
        "pos: not loaded. Open PO lines with no JD Edwards line number were given for 3 orders kept with line numbers "
        "(00001-ZB-7450, 00001-ZB-7451, 00001-ZM-7452): such lines can't be merged by line, so the 7 lines kept that "
        "they may be would stay beside them, kept twice. Nothing of the open PO lines was loaded. Put the Line Number "
        "column back in the report and pull it again, or load the whole pull with --mode replace, which makes each "
        "order's lines the ones it lists (--yes doesn't load it: the lines would be kept twice)."
    )
    for more in ([], ["--yes"], ["--dry-run"]):
        code, out = _cli(str(folder), "--only", "pos", "--chunk-rows", "2", "--json", *more, db=db)
        said = json.loads(out)["tables"]["pos"]
        assert code == 1 and said["warnings"] == [refused] and said["imported"] == 0, (more, said)
        assert _po_tables(db) == before, more
    code, out = _cli(str(folder), "--only", "pos", "--chunk-rows", "2", db=db)
    assert code == 1 and refused in out, out
    assert _po_tables(db) == before
    said = _po_load(folder, db, "--mode", "replace")
    assert said["said"][0] == "Open purchase orders: 1 added, 3 updated (4 orders with 9 lines).", said
    lines = _po_tables(db)[1]
    assert len(lines) == 9 and not any(row[11] for row in lines), lines  # (erp_line: none)
    assert round(sum(row[5] for row in lines), 2) == 537.30, lines


def test_a_refresh_of_an_order_kept_numbered_giving_a_line_with_no_number_is_refused_when_it_may_be_one_kept(
        tmp_path):  # fmt: skip
    """An order kept with numbered lines, given by a refresh one numbered line and one without a number: the line
    without one may be a line kept the refresh does not give by number, which would then be kept twice, so the
    refresh is refused. Given every line kept by its number beside one without a number, nothing kept can be that
    one: it is loaded, added once, and the same refresh again changes nothing (B-3519)."""
    db = tmp_path / "ap.db"
    _po_load(_po_parts(tmp_path / "numbered", [_NUMBERED_PO]), db)
    before = _po_tables(db)
    some = [("7450", "ZB", "1.000", "FENCE POST", "10", "11.25", "112.50"),
            ("7450", "ZB", "", "POST CAP", "8", "1.85", "14.80")]  # fmt: skip
    code, out = _cli(str(_po_parts(tmp_path / "some", [some])), "--only", "pos", "--json", db=db)
    said = json.loads(out)["tables"]["pos"]
    assert code == 1 and said["warnings"][0].startswith(
        "pos: not loaded. Open PO lines with no JD Edwards line number were given for 1 order kept with line numbers "
        "(00001-ZB-7450): such lines can't be merged by line, so the 2 lines kept that they may be would stay beside "
        "them, kept twice."
    ), said
    assert _po_tables(db) == before
    every = [some[0], *_NUMBERED_PO[1:3], ("7450", "ZB", "", "GATE LATCH", "2", "7.80", "15.60")]
    folder = _po_parts(tmp_path / "every", [every])
    _po_load(folder, db)
    _po_load(folder, db)
    kept = Store(db).purchase_order("00001-ZB-7450")["lines"]
    assert sorted((li["description"], li["erp_line"], li["amount"]) for li in kept) == [
        ("FENCE POST", "1.000", 112.5), ("GATE LATCH", "", 15.6), ("POST CAP", "2.000", 14.8),
        ("WIRE MESH", "3.000", 82.2)], kept  # fmt: skip


def test_invoices_matched_to_numbered_po_lines_keep_their_match_after_a_refused_refresh(tmp_path):
    """An approved invoice whose voucher match keys lines 1.000 and 2.000 of an order kept with line numbers: a
    refresh of the order without line numbers is refused, so both rows of its match still find their PO line, the
    order's total as it was (B-3519)."""
    from ap_coder.coding import po as po_mod
    from ap_coder.core.schema import VOUCHER_MATCH, InvoiceCoding
    from tests.erp.test_jde_gl_mode import coded, doc, line, tl

    db = tmp_path / "ap.db"
    _po_load(_po_parts(tmp_path / "numbered", [_NUMBERED_PO]), db)
    store = Store(db)
    lines = [line(1, 90.0, desc="FENCE POST"), line(2, 14.8, desc="POST CAP")]
    lines[0].update(quantity=8, unit_price=11.25)
    lines[1].update(quantity=8, unit_price=1.85)
    final = coded(doc(lines, [tl("GST", "", 0.05, 104.8, 5.24)], prov="AB", vendor_name="SOUTHWIND",
                      invoice_number="SW-310", po_number="7450"))["final_output"]  # fmt: skip
    coding = InvoiceCoding.model_validate({k: v for k, v in final.items() if k != "gl_distribution"})
    matched = po_mod.voucher_match(po_mod.match_invoice(coding, store), "7450")
    assert matched.held == [] and [r.line for r in matched.rows] == ["1.000", "2.000"], matched
    final[VOUCHER_MATCH] = po_mod.kept_match(matched)
    invoice_id = store.add_invoice(tmp_path / "SW-310.pdf", final, {})
    store.approve_invoice(invoice_id, final, "Pat Tester")

    def keyed() -> tuple[list, float]:
        po = store.purchase_order("00001-ZB-7450")
        found = po_mod._keyed_lines(store.approved_matches([invoice_id])[invoice_id][1], final["line_items"],
                                    po_mod._by_erp_line(po["lines"]))  # fmt: skip
        return found, round(sum(li["amount"] for li in po["lines"]), 2)

    was = keyed()
    assert len([n for n in was[0] if n is not None]) == 2 and was[1] == 187.0, was
    blank = [(order, kind, "", *rest) for order, kind, _line, *rest in _NUMBERED_PO[:3]]
    code, _out = _cli(str(_po_parts(tmp_path / "given", [blank], numbered=False)), "--only", "pos", db=db)
    assert code == 1 and keyed() == was


def test_numbered_parts_of_one_table_in_two_file_types_are_said_so_not_as_a_part_missing(tmp_path):
    """G/L lines in two numbered parts, the first a CSV file and the second a workbook: `jde import` said
    "F0911_00001_P01.xlsx is missing" (the parts were told apart by file type), and a replace was refused for it. A
    replace is still refused without --yes, and the default mode still loads them as one table, but the words say
    what is so: the parts are of two file types, to be saved alike; a part truly missing is still named (B-3503)."""
    folder = _gl_parts(tmp_path / "pull", [_gl_rows(8601, 2), _gl_rows(8611, 2)], sheet=2)
    mixed = ("F0911_00001_P01.csv to F0911_00001_P02.xlsx are numbered parts of one table in two file types (.csv "
             "and .xlsx): save them alike, all CSV files or all workbooks.")  # fmt: skip
    code, out = _cli(str(folder), "--only", "journal", "--mode", "replace", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 1 and said["imported"] == 0 and "is missing" not in out, said
    assert said["warnings"] == [f"journal: not loaded. {mixed}{jde_import.MIXED_REFUSED}"], said
    code, out = _cli(str(folder), "--only", "journal", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and said["imported"] == 8 and said["warnings"] == [mixed], said
    code, out = _cli(str(folder), "--only", "journal", "--mode", "replace", "--yes", "--json", db=tmp_path / "ap.db")
    assert code == 0 and json.loads(out)["tables"]["journal"]["imported"] == 8, out
    with (folder / "F0911_00001_P03.csv").open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\r\n").writerows([_GL_HEAD, *_gl_rows(8621, 2)])
    (folder / "F0911_00001_P01.csv").rename(folder / "F0911_00001_P04.csv")
    code, out = _cli(str(folder), "--only", "journal", "--dry-run", db=tmp_path / "ap.db")
    assert "F0911_00001_P01.csv is missing" in out and "two file types" in out, out
    # (the same part saved as both types beside the others, P01.csv and P01.xlsx beside P02.csv: a replace of them was
    # loaded before, as two runs of parts each with none missing; it is refused now without --yes, as parts of two
    # types are)
    twice = _gl_parts(tmp_path / "twice", [_gl_rows(8661, 2), _gl_rows(8671, 2)])
    import openpyxl

    book = openpyxl.Workbook()
    for row in [_GL_HEAD, *_gl_rows(8661, 2)]:
        book.active.append(row)
    book.save(twice / "F0911_00001_P01.xlsx")
    code, out = _cli(str(twice), "--only", "journal", "--mode", "replace", "--json", db=tmp_path / "twice.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 1 and said["imported"] == 0, said
    assert said["warnings"] == [
        "journal: not loaded. F0911_00001_P01.xlsx to F0911_00001_P02.csv are numbered parts of one table in two file "
        f"types (.csv and .xlsx): save them alike, all CSV files or all workbooks.{jde_import.MIXED_REFUSED}"
    ], said
    code, out = _cli(str(twice), "--only", "journal", "--mode", "replace", "--yes", "--json", db=tmp_path / "twice.db")
    assert code == 0 and json.loads(out)["tables"]["journal"]["imported"] == 8, out


def test_numbered_parts_whose_file_types_differ_only_in_capitals_are_one_file_type(tmp_path):
    """G/L lines in parts P01.csv and P02.CSV (renamed by hand, where Windows makes nothing of the capitals): both are
    CSV files, but `jde import` said they were "in two file types (.CSV and .csv)" and refused a replace of them
    without --yes. They are one type: loaded with nothing said, a replace too; a part missing among them is named
    with the file type most parts are written with (B-3523)."""
    folder = _gl_parts(tmp_path / "pull", [_gl_rows(8701, 2), _gl_rows(8711, 2)])
    (folder / "F0911_00001_P02.csv").rename(folder / "F0911_00001_P02.CSV")
    code, out = _cli(str(folder), "--only", "journal", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and said["imported"] == 8 and said["warnings"] == [], said
    code, out = _cli(str(folder), "--only", "journal", "--mode", "replace", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and said["imported"] == 8 and said["warnings"] == [], said
    with (folder / "F0911_00001_P04.CSV").open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\r\n").writerows([_GL_HEAD, *_gl_rows(8721, 2)])
    code, out = _cli(str(folder), "--only", "journal", "--dry-run", db=tmp_path / "ap.db")
    assert "F0911_00001_P03.CSV is missing" in out and "two file types" not in out, out


def test_numbered_parts_whose_names_differ_only_in_capitals_are_one_run_of_parts(tmp_path):
    """G/L lines in parts p01.csv and P02.csv (one renamed by hand, where Windows makes nothing of the capitals): both
    loaded, yet `jde import` said "F0911_00001_P01.csv is missing: the pull's other parts are numbered 02." of the part
    it had just read, and refused a replace of them without --yes. They are one run of parts: loaded with nothing
    said, a replace too; a part truly missing among them is still named (B-3541)."""
    folder = _gl_parts(tmp_path / "pull", [_gl_rows(8731, 2), _gl_rows(8741, 2)])
    (folder / "F0911_00001_P01.csv").rename(folder / "F0911_00001_p01.csv")
    code, out = _cli(str(folder), "--only", "journal", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and said["imported"] == 8 and said["warnings"] == [], said
    code, out = _cli(str(folder), "--only", "journal", "--mode", "replace", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 0 and said["imported"] == 8 and said["warnings"] == [], said
    with (folder / "F0911_00001_P04.csv").open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\r\n").writerows([_GL_HEAD, *_gl_rows(8751, 2)])
    code, out = _cli(str(folder), "--only", "journal", "--dry-run", db=tmp_path / "ap.db")
    assert "P03.csv is missing: the pull's other parts are numbered 01, 02 and 04." in out, out
    assert "P01.csv is missing" not in out and "P02.csv is missing" not in out, out


def test_a_replace_refused_for_a_part_missing_and_parts_of_two_file_types_says_what_was_done_once(tmp_path):
    """G/L lines in parts P01.csv, P02.xlsx and P04.csv: a replace is refused for both reasons, each said, but "With
    --mode replace nothing of it was emptied or loaded" was said twice, once after each. It is said once, then what
    to do of both (B-3510)."""
    folder = _gl_parts(tmp_path / "pull", [_gl_rows(8631, 2), _gl_rows(8641, 2), _gl_rows(8651, 2)], sheet=2)
    (folder / "F0911_00001_P03.csv").rename(folder / "F0911_00001_P04.csv")
    code, out = _cli(str(folder), "--only", "journal", "--mode", "replace", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert code == 1 and said["imported"] == 0, said
    assert said["warnings"] == [
        "journal: not loaded. F0911_00001_P03.csv is missing: the pull's other parts are numbered 01, 02 and 04. "
        "F0911_00001_P01.csv to F0911_00001_P04.csv are numbered parts of one table in two file types (.csv and "
        ".xlsx): save them alike, all CSV files or all workbooks. With --mode replace nothing of it was emptied or "
        "loaded. Copy the missing file in with the others and save the parts alike, then load them again, or give "
        "--yes to replace it all the same."
    ], said


def test_the_same_pull_of_g_l_rows_left_out_loaded_again_counts_what_it_loaded_the_first_time(tmp_path):
    """A G/L pull with rows that cannot be read and rows of another ledger, in chunks, loaded twice: the second load
    counted every row of the chunks it had loaded before as loaded (12 of 12, where the first said 8), as it read no
    reason for them. A chunk loaded before counts and says the rows its reader leaves out as the first load did; the
    past coding is as it was (B-3504)."""
    rows = [_gl_rows(8701, 3), _gl_rows(8704, 3)]
    rows[0][1][6] = "abc"  # (8701's payable line)
    rows[1][3][0] = ""  # (8705's payable line: no document)
    rows[1].insert(2, ["8705", "ZP", "00001", "2026-09-04", "3", "1110.6300", "6.10", "20001", "RIDGEWAY", "", "BA"])
    rows[1].insert(5, ["8706", "ZP", "00001", "2026-09-05", "3", "1110.6300", "2.75", "20001", "RIDGEWAY", "", "BU"])
    folder = _gl_parts(tmp_path / "pull", rows)
    first = json.loads(_cli(str(folder), "--only", "journal", "--chunk-rows", "3", "--json",
                            db=tmp_path / "ap.db")[1])["tables"]["journal"]  # fmt: skip
    assert (first["read"], first["imported"], first["skipped"]) == (14, 10, 4), first
    kept = _journal_rows(tmp_path / "ap.db")
    again = json.loads(_cli(str(folder), "--only", "journal", "--chunk-rows", "3", "--json",
                            db=tmp_path / "ap.db")[1])["tables"]["journal"]  # fmt: skip
    assert (again["read"], again["imported"], again["skipped"]) == (14, 10, 4), again
    assert again["warnings"] == first["warnings"], again
    assert jde_import.journal.ledgers_said([("BA", 1), ("BU", 1)]) in again["said"], again
    assert _journal_rows(tmp_path / "ap.db") == kept


def test_the_rows_of_chunks_loaded_before_are_counted_as_the_loads_line_counts_them(tmp_path):
    """The same G/L file loaded again, two of its rows unreadable: its line said "8 rows read, 6 loaded" (as the first
    load, B-3504) and under it "8 rows of chunks loaded before: nothing added.", the rows read, beside 6 loaded. The
    rows of chunks loaded before are counted as the line counts the rows loaded; a first load says no such line
    (B-3517). They are said in the guides' words, loaded before by an earlier load of the same pull (B-3562)."""
    rows = _gl_rows(8801, 4)
    rows[1][6] = "abc"  # (8801's payable line)
    rows[6][0] = ""  # (8804's cost: no document)
    folder = _gl_parts(tmp_path / "pull", [rows])
    first = _cli(str(folder), "--only", "journal", "--chunk-rows", "3", db=tmp_path / "ap.db")[1].splitlines()
    assert first[0] == "journal: 1 file, 8 rows read, 6 loaded." and not any("loaded before" in x for x in first), first
    code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", "3", db=tmp_path / "ap.db")
    lines = out.splitlines()
    assert code == 0 and lines[0] == "journal: 1 file, 8 rows read, 6 loaded.", out
    assert "  6 rows loaded before, by an earlier load of the same pull: nothing added." in lines, out
    code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", "3", "--json", db=tmp_path / "ap.db")
    said = json.loads(out)["tables"]["journal"]
    assert (said["read"], said["imported"]) == (8, 6), said
    assert "6 rows loaded before, by an earlier load of the same pull: nothing added." in said["said"], said


def _saying_the_same(numbers: list[int], day: str, amount: str) -> list[list[str]]:
    """G/L lines of documents that say the same (made up): each a cost and its payable, supplier 20001, on ``day``."""
    rows = []
    for number in numbers:
        rows += [
            [str(number), "ZP", "00001", day, "1", "1110.6300", amount, "20001", "RIDGEWAY", "", "AA"],
            [str(number), "ZP", "00001", day, "2", "1000.4110", f"-{amount}", "20001", "RIDGEWAY", "", "AA"],
        ]
    return rows


def _documents_counted(db: Path) -> list[str]:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return sorted(r[0] for r in conn.execute("SELECT document FROM journal_vouchers WHERE counted = 1"))


def test_a_printed_journal_and_the_g_l_lines_of_the_same_months_are_said_counted_twice_once_for_the_table(tmp_path):
    """The printed Transaction Journal and the G/L lines of the same months (JD Edwards' automatic entries left out,
    J-90) count each voucher twice: jde import said nothing of it. It says it once among the table's warnings (text
    and --json), whether both come in one pull or the printed journal was imported before or after; a pull of the
    G/L lines alone says nothing of it (B-3520)."""
    from tests.core.test_journal_store import _gl_posted, _printed_whole

    def folder(name: str, printed: bool = True, gl: bool = True) -> str:
        (tmp_path / name).mkdir()
        if printed:
            (tmp_path / name / "R09321_00001.csv").write_bytes(_printed_whole())
        if gl:
            (tmp_path / name / "F0911_00001_P01.csv").write_bytes(_gl_posted())
        return str(tmp_path / name)

    def said(printed_id: int) -> str:
        return journal_cmd.TWICE.format(vouchers="2 vouchers", are="are", files=f"journal {printed_id}, "
                                        "R09321_00001.csv", ids=printed_id)  # fmt: skip

    for order in ("one pull", "printed first", "g/l first"):
        db = tmp_path / f"{order.replace('/', '')}.db"
        Store(db).save_journal_objects(trade=["4110"], tax=["4220"])  # (as JD Edwards' AAIs name them)
        if order == "one pull":
            code, out = _cli(folder("both"), "--only", "journal", "--json", db=db)
            printed_id = 1
        else:
            first, second = ("printed", "gl") if order == "printed first" else ("gl", "printed")
            if not (tmp_path / first).exists():
                folder(first, printed=first == "printed", gl=first == "gl")
                folder(second, printed=second == "printed", gl=second == "gl")
            code, out = _cli(str(tmp_path / first), "--only", "journal", "--json", db=db)
            assert "counted twice" not in out, out
            code, out = _cli(str(tmp_path / second), "--only", "journal", "--json", db=db)
            printed_id = 1 if order == "printed first" else 2
        warnings = json.loads(out)["tables"]["journal"]["warnings"]
        assert code == 0 and warnings.count(said(printed_id)) == 1, warnings
    code, out = _cli(str(tmp_path / "both"), "--only", "journal", "--json", db=tmp_path / "one pull.db")
    warnings = json.loads(out)["tables"]["journal"]["warnings"]  # (both reports again: each finds it, said once)
    assert code == 0 and warnings.count(said(1)) == 1, warnings
    code, text = _cli(folder("text"), "--only", "journal", db=tmp_path / "text.db")
    assert code == 0 and text.count("counted twice") == 1, text


def _learned_of_ridgeway(db: Path) -> tuple:
    """What the suggestions for supplier 20001 weigh (``supplier_prior.prior_for``): its accounts with their lines
    and vouchers, and its vouchers."""
    from ap_coder.ai import supplier_prior

    prior = supplier_prior.prior_for(Store(db), {"display_name": "RIDGEWAY", "erp_id": "20001"})
    return prior.vouchers, [(u.account, u.lines, u.vouchers) for u in prior.accounts]


def test_g_l_documents_that_say_the_same_are_counted_once_each_whatever_the_chunks_and_parts(tmp_path):
    """A pull of G/L lines with two documents that say the same (type, company, G/L date, supplier and lines) and
    three that say the same, each set cut across the pull's two numbered parts: at --chunk-rows 2 or 4 only one of
    each set was counted and learned from, at 100 more, and the load said the others were "already there from another
    file". Every document is counted once whatever the chunks and parts, the suggestions for the supplier weigh them
    all, the same pull again and a replace change nothing, the dry run says what the load does, and a later refresh
    of one of them with a changed line changes that one alone (B-3507)."""
    first = (_saying_the_same([8901], "2026-09-21", "318.45") + _saying_the_same([8903, 8904], "2026-09-24", "92.10")
             + _gl_rows(8911, 1))  # fmt: skip
    second = (_saying_the_same([8902], "2026-09-21", "318.45") + _saying_the_same([8905], "2026-09-24", "92.10")
              + _gl_rows(8912, 1))  # fmt: skip
    folder = _gl_parts(tmp_path / "pull", [first, second])
    every = ["8901", "8902", "8903", "8904", "8905", "8911", "8912"]
    learned = {}
    for chunk in ("2", "4", "100"):
        db = tmp_path / f"{chunk}.db"
        code, dry = _cli(str(folder), "--only", "journal", "--chunk-rows", chunk, "--dry-run", "--json", db=db)
        code, out = _cli(str(folder), "--only", "journal", "--chunk-rows", chunk, "--json", db=db)
        said = json.loads(out)["tables"]["journal"]
        assert code == 0 and (said["read"], said["imported"], said["skipped"]) == (14, 14, 0), said
        assert json.loads(dry)["tables"]["journal"]["read"] == said["read"], dry
        assert not any("already there" in line for line in said["said"]), said
        assert _documents_counted(db) == every, chunk
        assert sum(f["counted"] for f in Store(db).journal_files()) == 7 == Store(db).journal_voucher_count()
        learned[chunk] = _learned_of_ridgeway(db)
        kept = _journal_rows(db)
        code, again = _cli(str(folder), "--only", "journal", "--chunk-rows", chunk, "--json", db=db)
        assert (
            "14 rows loaded before, by an earlier load of the same pull: nothing added."
            in json.loads(again)["tables"]["journal"]["said"]
        )
        assert _journal_rows(db) == kept, chunk
        code, text = _cli(str(folder), "--only", "journal", "--chunk-rows", chunk, "--mode", "replace", db=db)
        assert code == 0 and "already there" not in text and _documents_counted(db) == every, text
    assert learned["2"] == learned["4"] == learned["100"] and learned["2"][0] == 7, learned
    db = tmp_path / "2.db"
    refresh = [["8904", "ZP", "00001", "2026-09-24", "1", "1110.6420", "92.10", "20001", "RIDGEWAY", "", "AA"]]
    code, out = _cli(str(_gl_parts(tmp_path / "refresh", [refresh])), "--only", "journal", db=db)
    assert code == 0 and "1 document kept before changed its lines: 8904." in out, out
    assert _documents_counted(db) == every
    with contextlib.closing(sqlite3.connect(db)) as conn:
        accounts = conn.execute("SELECT v.document, l.account FROM journal_vouchers v JOIN journal_lines l ON "
                                "l.voucher_id = v.id WHERE l.n = 1 AND v.document IN ('8903', '8904', '8905') "
                                "ORDER BY v.document").fetchall()  # fmt: skip
    assert accounts == [("8903", "1110.6300"), ("8904", "1110.6420"), ("8905", "1110.6300")], accounts
