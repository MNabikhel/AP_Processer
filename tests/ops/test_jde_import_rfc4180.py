"""A pull's CSV files as RFC 4180 writes them (``jde import``): a cell holding a comma, a doubled quote or a line break
(CR LF or LF) is quoted, the files UTF-8 with or without a byte order mark, one header row. Every reader of a pull (the
counting pass, the rows of a group apart put together through temporary files, the streamed voucher list, G/L lines,
PO lines, suppliers and chart, the dry run) keeps what the same pull with plain words keeps; a file cut short inside a
quoted cell is refused, nothing of its table kept (B-3380)."""

from __future__ import annotations

import csv
import io
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from ap_coder.bench import jde_company
from ap_coder.bench import jde_exports as made
from ap_coder.core.store import Store
from ap_coder.ops import jde_import

# The text columns of the reports (names, descriptions, remarks), each given one of these endings in turn: with the
# characters RFC 4180 quotes, and the same words without them.
TEXT = {"Account Description", "Job Name", "Alpha Name", "Address Line 1", "Supplier Number Desc", "Explanation",
        "Remark", "Supplier Name", "Line Description", "Description Line 2", "Description",
        "Payment Terms Description"}  # fmt: skip
QUOTED = [", and sons", ' the "big" one', " first\r\nsecond", " first\nsecond", ' x, "y"\r\n"z"']
PLAIN = [" and sons", " the big one", " first second", " first second", " x y z"]
TIMES = re.compile(r"(^|_)(at|on|when|time|seen|updated|loaded|imported)$")
COUNTERS = ("('changes/", "('masters_version'", "('rule_use_since'", "('register_search_step'")


@pytest.fixture(scope="module")
def truth():
    return jde_company.build(1, "small", 2024)


@pytest.fixture(scope="module")
def display_pull(tmp_path_factory, truth):
    folder = tmp_path_factory.mktemp("display") / "pull"
    made.pull_csvs(folder, truth, part_rows=60, display=True)
    return folder


def _rows(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8-sig", newline="") as opened:
        return list(csv.reader(opened))


def _write(path: Path, rows: list[list[str]], mark: bool) -> None:
    text = io.StringIO()
    csv.writer(text, lineterminator="\r\n").writerows(rows)  # (RFC 4180: quoted only where a cell needs it)
    path.write_bytes(text.getvalue().encode("utf-8-sig" if mark else "utf-8"))


def _pull(source: Path, folder: Path, endings: list[str], mark: bool) -> Path:
    """``source``'s pull with each text cell given the next of ``endings``, and the first row of the voucher list and
    of the G/L lines moved to the end of their last part (its voucher's or document's rows then apart: put together
    through temporary files)."""
    folder.mkdir()
    for path in sorted(source.iterdir()):
        rows = _rows(path)
        columns = [n for n, title in enumerate(rows[0]) if title in TEXT]
        given = 0
        for row in rows[1:]:
            for n in columns:
                if row[n].strip():
                    row[n] += endings[given % len(endings)]
                    given += 1
        _write(folder / path.name, rows, mark)
    for prefix in ("F0411", "F0911"):
        paths = sorted(folder.glob(f"{prefix}_*.csv"))
        first, last = _rows(paths[0]), _rows(paths[-1])
        _write(paths[0], [first[0], *first[2:]], mark)
        _write(paths[-1], [*last, first[1]], mark)
    return folder


def _load(folder: Path, db: Path, **options):
    parts, unknown = jde_import.discover([str(folder)])
    return jde_import.run(Store(db), parts, unknown=unknown, actor="test", chunk_rows=7, **options)


def _plain(value):
    """A stored value with the quoted characters and the line breaks taken out (in JSON too), as the plain pull's."""
    if not isinstance(value, str):
        return value
    value = re.sub(r"\\[rn]", " ", re.sub(r"\b[0-9a-f]{20,}\b", "<mark>", value)).replace("\\", "")
    return re.sub(r"\s+", " ", re.sub(r"[,\"]", "", value))


def _kept(db: Path) -> dict[str, list[str]]:
    """Every table's rows, each text without the quoted characters, sorted; not the times or counters of the loads,
    nor the full-text index (worked out of the same text)."""
    conn = sqlite3.connect(db)
    try:
        out = {}
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
            if table in {"events", "ephemeral", "leases", "sqlite_sequence", "learned_whole"} or table.startswith(
                "register_search"
            ):
                continue
            columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            kept = [c for c in columns if not TIMES.search(c) and c not in {"id", "file_id", "loaded_by"}]
            if not kept:
                continue
            rows = (repr(tuple(map(_plain, row))) for row in conn.execute(f"SELECT {', '.join(kept)} FROM {table}"))
            out[table] = sorted(row for row in rows if not row.startswith(COUNTERS))
        return out
    finally:
        conn.close()


def test_a_display_pull_whose_text_cells_hold_commas_quotes_and_line_breaks_keeps_what_plain_words_keep(
    tmp_path, display_pull
):
    quoted = _pull(display_pull, tmp_path / "quoted", QUOTED, mark=False)
    marked = _pull(display_pull, tmp_path / "marked", QUOTED, mark=True)
    plain = _pull(display_pull, tmp_path / "plain", PLAIN, mark=False)
    assert (
        b'"' in (quoted / "F0911_00210_P01.csv").read_bytes()
        and b"\xef\xbb\xbf" not in (quoted / "F0411_00210_P01.csv").read_bytes()[:3]
    )
    results = {name: _load(folder, tmp_path / f"{name}.db") for name, folder in
               (("quoted", quoted), ("marked", marked), ("plain", plain))}  # fmt: skip
    for result in results.values():
        assert result["ok"], result
        assert all(t["read"] == t["imported"] and not t["warnings"] for t in result["tables"].values()), result
    read = {name: {table: t["read"] for table, t in r["tables"].items()} for name, r in results.items()}
    assert read["quoted"] == read["marked"] == read["plain"]
    dry = _load(quoted, tmp_path / "dry.db", dry_run=True)
    assert {table: t["read"] for table, t in dry["tables"].items()} == read["plain"]
    kept = _kept(tmp_path / "plain.db")
    assert _kept(tmp_path / "quoted.db") == kept
    assert _kept(tmp_path / "marked.db") == kept


def test_a_part_cut_short_inside_a_quoted_cell_is_refused_and_nothing_of_its_table_is_kept(tmp_path, display_pull):
    folder = _pull(display_pull, tmp_path / "pull", QUOTED, mark=False)
    for path in folder.iterdir():  # (only the voucher list and the suppliers: the rest are not asked for)
        if not path.name.startswith(("F0411", "F0101")):
            path.unlink()
    last = sorted(folder.glob("F0411_*.csv"))[-1]
    data = last.read_bytes()
    cut = data.rindex(b"first\r\n") + len(b"first\r\n")  # (inside a quoted cell, just past its line break)
    last.write_bytes(data[:cut])
    result = _load(folder, tmp_path / "ap_coder.db")
    vouchers = result["tables"]["vouchers"]
    assert not result["ok"] and not vouchers["loaded"] and vouchers["imported"] == 0
    assert any(f"{last.name} ends inside a quoted cell" in line for line in vouchers["warnings"]), vouchers
    assert Store(tmp_path / "ap_coder.db").erp_register_count() == 0
    assert result["tables"]["suppliers"]["loaded"]  # (the other tables load as before)
    dry = _load(folder, tmp_path / "dry.db", dry_run=True)
    assert not dry["tables"]["vouchers"]["loaded"]
    shutil.rmtree(folder)


def test_each_date_of_a_display_pull_is_read_once_however_many_rows_carry_it(tmp_path, display_pull, monkeypatch):
    """A report writer's dates (month first) took the typed-date reader five tries each, on every row of the voucher
    list, the G/L lines and the receipts, though a pull has few dates: 17 to 32% more time than the same pull with
    ISO dates. Each date's text is read once a process now (B-3405), the stores the same."""
    from ap_coder.core import parsing

    real, read = parsing._typed_dates, []

    def counted(text):
        read.append(text)
        return real(text)

    monkeypatch.setattr(parsing, "_typed_dates", counted)
    texts = set()
    for path in display_pull.glob("F0[49]11_*.csv"):
        rows = _rows(path)
        for title in ("Invoice Date", "G/L Date", "Due Date"):
            if title in rows[0]:
                texts |= {row[rows[0].index(title)] for row in rows[1:]}
    result = _load(display_pull, tmp_path / "ap_coder.db", only=["vouchers", "journal"])
    assert result["ok"], result
    assert len(read) <= 4 * len(texts), (len(read), len(texts))
