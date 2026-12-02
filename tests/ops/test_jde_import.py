"""``python -m ap_coder jde import``: a pull of JD Edwards' tables, many CSV files of at most 10,000 rows each (one
table in several parts), loaded in one go as the JD Edwards files page loads each report (``ops/jde_import``), on
the made-up company's pulls (``bench/jde_exports.pull_csvs``)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import time
import tracemalloc
from pathlib import Path

import pytest

from ap_coder.bench import jde_company
from ap_coder.bench import jde_exports as made
from ap_coder.core.store import Store
from ap_coder.ops import cli, jde_import, jde_loads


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


def _unsorted(rows: list[list]) -> list[list]:
    """The G/L lines with one line of a voucher of several moved to the end: its voucher seen again later."""
    doc = next(row[0] for n, row in enumerate(rows) if rows[n + 1][0] == row[0])
    at = next(n for n, row in enumerate(rows) if row[0] == doc)
    return [*rows[:at], *rows[at + 1 :], rows[at]]


def test_an_unsorted_gl_pull_is_refused_with_the_sort_message_and_nothing_of_it_loaded(tmp_path, truth):
    store = Store(tmp_path / "ap.db")
    made.write_pull(tmp_path / "gl", "gl_lines", _unsorted(made.pull_rows(truth)["gl_lines"]), "00210")
    result = _run(store, tmp_path / "gl")
    said = " ".join(result["tables"]["journal"]["warnings"])
    assert not result["ok"] and "sort the pull by" in said.lower() and not store.journal_files(), said


def test_a_failure_part_way_leaves_the_tables_loaded_before_it_and_says_so(tmp_path, truth, pull):
    for path in pull.glob("F0911_*.csv"):
        path.unlink()
    made.write_pull(pull, "gl_lines", _unsorted(made.pull_rows(truth)["gl_lines"]), "00210")
    store = Store(tmp_path / "ap.db")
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
    assert "1 voucher whose lines changed since replaces what was kept" in said, said
    assert _stored(store) == len(month)  # each voucher once (the voided one kept, no longer counted)
    assert len(store.journal_vouchers()) == len(month) - 1
    with store._conn() as conn:
        remarks = {r[0] for r in conn.execute("SELECT l.remark FROM journal_lines l JOIN journal_vouchers v ON "
                                              "v.id = l.voucher_id WHERE v.document = ?", (changed,))}  # fmt: skip
    assert remarks == {"changed since"}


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
    store = Store(tmp_path / "ap.db")
    started = time.monotonic()
    tracemalloc.start()
    try:
        result = _run(store, path, chunk_rows=5_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result["ok"], result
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
    """The past coding as JD Edwards' Transaction Journal (R09321, loaded) and as G/L lines (F0911, out of order:
    refused); the suppliers as the vendor information list (loaded) and a supplier master lacking its address numbers
    (refused): the text says of each table which report loaded and which did not, as the JSON and the exit code do
    (B-3132)."""
    (tmp_path / "pull").mkdir()
    (tmp_path / "pull" / "R09321_00210.csv").write_bytes(made.journal_csv(truth))
    made.write_pull(tmp_path / "pull", "gl_lines", _unsorted(made.pull_rows(truth)["gl_lines"]), "00210")
    (tmp_path / "pull" / made.VENDOR_INFO_FILE).write_bytes(made.vendor_info_xlsx(truth))
    suppliers = made.pull_rows(truth)["supplier_master"]
    made.write_pull(tmp_path / "pull", "supplier_master", [*suppliers, suppliers[0]], "00210")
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
