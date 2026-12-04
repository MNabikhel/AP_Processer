"""How dates that read two ways (03/04/2024) of JD Edwards' tables are read (ap_coder/ops/jde_dates.py): the order a
table's earlier pulls showed, kept and used by a refresh that cannot tell; a pull showing the other order refused
before anything is written; the person's choice (``jde import --dates``, the JD Edwards files page's Dates) when
nothing is kept or told; with neither, as before, said. Made-up data: the made-up company's pull with its dates moved
to days that tell (the 25th) or do not (the 4th). B-3273, J-73."""

from __future__ import annotations

import csv
import datetime as dt
import re
from typing import Any

import pytest

from ap_coder.bench import jde_company
from ap_coder.bench import jde_exports as made
from ap_coder.core.store import Store
from ap_coder.ops import jde_dates, jde_import

DATES = {"vouchers": ("RPDIVJ", "RPDGJ", "RPDDJ"), "gl_lines": ("GLDGJ",)}
TELLS, TWO_WAYS = dt.datetime(2024, 3, 25), dt.datetime(2024, 3, 4)  # (25 March tells the order; 4 March does not)


@pytest.fixture(scope="module")
def pull():
    """The made-up company's voucher list and G/L lines, its documents in two groups: those of a first pull and those
    of a refresh."""
    rows = made.pull_rows(jde_company.build(1, "small", 2024))
    documents = list(dict.fromkeys(str(r[0]) for r in rows["vouchers"]))
    return rows, set(documents[:12]), set(documents[12:20])


def write(folder, pull, which: str, day: dt.datetime, day_first: bool = False) -> None:
    """The documents ``which`` ("first" or "refresh") of the pull, every date of them on ``day``, written as a report
    writer displays them (month first), or day first."""
    rows, first, refresh = pull
    documents = first if which == "first" else refresh
    for key, fields in DATES.items():
        at = [f for f, _title in made.BUILD_SHEET[key]]
        table = []
        for row in rows[key]:
            if str(row[0]) in documents:
                row = list(row)
                for name in fields:
                    row[at.index(name)] = day
                table.append(row)
        for path in made.write_pull(folder, key, table, "00210", display=True):
            if day_first:
                text = path.read_bytes().decode("utf-8-sig")
                path.write_bytes(re.sub(r"\b(\d\d)/(\d\d)/(\d{4})\b", r"\2/\1/\3", text).encode("utf-8-sig"))


def run(store: Store, folder, **options: Any) -> dict[str, Any]:
    parts, unknown = jde_import.discover([str(folder)])
    return jde_import.run(store, parts, unknown=unknown, actor="test", **options)


def dates_of(store: Store, documents: set[str]) -> set[tuple[str, ...]]:
    """The G/L date of the past coding's vouchers, and the invoice and G/L dates of the voucher list's, of
    ``documents``."""
    with store._conn() as conn:
        listed = {tuple(r) for r in conn.execute("SELECT 'list', document, invoice_date, gl_date FROM erp_vouchers")}
        coded = {tuple(r) for r in conn.execute("SELECT 'coding', document, gl_date FROM journal_vouchers")}
    return {r for r in listed | coded if r[1] in documents}


def said(result: dict[str, Any]) -> str:
    return " ".join(line for t in result["tables"].values() for line in t["said"] + t["warnings"])


@pytest.mark.parametrize("day_first", [False, True], ids=["month-first", "day-first"])
def test_a_refresh_of_days_1_to_12_reads_its_dates_as_the_tables_earlier_pull_showed(tmp_path, pull, day_first):
    """A first pull whose dates show their order (25 March), then a refresh whose every date reads two ways (4 March,
    03/04/2024 or 04/03/2024): the refresh reads them in the order the first showed, said, every date kept as a date
    (the voucher list's too, never as text)."""
    write(tmp_path / "first", pull, "first", TELLS, day_first)
    write(tmp_path / "refresh", pull, "refresh", TWO_WAYS, day_first)
    store = Store(tmp_path / "ap.db")
    assert run(store, tmp_path / "first")["ok"]
    assert jde_dates.kept(store)["gl_lines"] == {"gl_date": day_first}
    result = run(store, tmp_path / "refresh")
    assert result["ok"], result
    refresh = pull[2]
    day = "2024-03-04"
    assert dates_of(store, refresh) == {("coding", d, day) for d in refresh} | {("list", d, day, day) for d in refresh}
    order = "day first" if day_first else "month first"
    assert f"read {order}, as this table's earlier pulls showed" in said(result)


def test_a_pull_showing_the_other_order_than_the_one_kept_is_refused_unless_told_to_load_it(tmp_path, pull):
    """Kept month first, a pull whose dates show day first (25/03/2024) is refused before anything of it is written,
    both orders said; with ``yes`` it loads and its order is kept."""
    write(tmp_path / "first", pull, "first", TELLS)
    write(tmp_path / "other", pull, "refresh", TELLS, day_first=True)
    store = Store(tmp_path / "ap.db")
    assert run(store, tmp_path / "first")["ok"]
    result = run(store, tmp_path / "other")
    assert not result["ok"] and not dates_of(store, pull[2])
    for table in ("vouchers", "journal"):
        assert not result["tables"][table]["loaded"] and not result["tables"][table]["imported"]
    words = said(result)
    assert "show day first (25/03/2024)" in words and "read them month first" in words and "--yes" in words
    assert run(store, tmp_path / "other", yes=True)["ok"]
    assert dates_of(store, pull[2]) and jde_dates.kept(store)["vouchers"]["gl_date"] is True


def test_with_nothing_kept_or_told_the_persons_choice_reads_them_and_is_kept_else_as_before(tmp_path, pull):
    """A first pull that cannot tell: with ``--dates day-first`` its dates read day first and the choice is kept, a
    later database's load reads by it too; with no choice, as before: the G/L lines month first, the voucher list's
    dates kept as written, said."""
    write(tmp_path / "refresh", pull, "refresh", TWO_WAYS, day_first=True)  # (04/03/2024: 4 March, day first)
    refresh = pull[2]
    before = Store(tmp_path / "before.db")
    result = run(before, tmp_path / "refresh")
    assert result["ok"] and not jde_dates.kept(before)
    assert dates_of(before, refresh) == ({("coding", d, "2024-04-03") for d in refresh}
                                         | {("list", d, "04/03/2024", "04/03/2024") for d in refresh})  # fmt: skip
    assert "were read month first, as before" in said(result) and "were kept as written, as before" in said(result)

    db = tmp_path / "ap.db"
    Store(db)
    assert jde_import.main(str(db), [str(tmp_path / "refresh")], dates="day-first") == 0
    store = Store(db)
    assert store.get_setting(jde_dates.CHOICE) == "day first"
    day = "2024-03-04"
    assert dates_of(store, refresh) == {("coding", d, day) for d in refresh} | {("list", d, day, day) for d in refresh}
    again = Store(tmp_path / "again.db")
    again.set_setting(jde_dates.CHOICE, "day first")
    assert "as chosen" in said(run(again, tmp_path / "refresh"))
    assert dates_of(again, refresh) == dates_of(store, refresh)


def test_dates_given_on_the_command_line_never_overrule_the_order_a_tables_earlier_pull_showed(tmp_path, pull):
    """A first pull showing month first (03/25/2024), then a refresh of days 1 to 12 loaded with ``--dates
    day-first``: the refresh reads month first, as the table's earlier pull showed, and keeps that order; the choice is
    saved for a table no pull has shown yet (B-3282)."""
    write(tmp_path / "first", pull, "first", TELLS)
    write(tmp_path / "refresh", pull, "refresh", TWO_WAYS)  # (03/04/2024: 4 March, month first)
    db = tmp_path / "ap.db"
    assert jde_import.main(str(db), [str(tmp_path / "first")]) == 0
    assert jde_import.main(str(db), [str(tmp_path / "refresh")], dates="day-first") == 0
    store = Store(db)
    refresh, day = pull[2], "2024-03-04"
    assert dates_of(store, refresh) == {("coding", d, day) for d in refresh} | {("list", d, day, day) for d in refresh}
    assert jde_dates.kept(store)["gl_lines"] == {"gl_date": False} and jde_dates.choice(store) is True


def test_a_dry_run_reads_the_dates_as_the_load_would_and_writes_nothing(tmp_path, pull, capsys):
    """Kept day first by a first pull: ``--dry-run`` of a refresh of days 1 to 12 says its dates read day first, as
    the table's earlier pulls showed, and of a pull showing month first that it would be refused, as the load says;
    the database is not changed (B-3283)."""
    import hashlib

    write(tmp_path / "first", pull, "first", TELLS, day_first=True)
    write(tmp_path / "refresh", pull, "refresh", TWO_WAYS, day_first=True)
    write(tmp_path / "other", pull, "refresh", TELLS)
    db = tmp_path / "ap.db"
    assert jde_import.main(str(db), [str(tmp_path / "first")]) == 0
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    capsys.readouterr()
    assert jde_import.main(str(db), [str(tmp_path / "refresh")], dry_run=True) == 0
    assert "read day first, as this table's earlier pulls showed" in capsys.readouterr().out
    assert jde_import.main(str(db), [str(tmp_path / "other")], dry_run=True) == 1
    assert "show month first (03/25/2024)" in capsys.readouterr().out
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_what_is_kept_is_read_back_whatever_an_older_build_or_a_person_saved():
    """An order kept or chosen is read back only as one of the two orders, of the tables with dates: anything else
    saved (an older build's, typed by hand) is no order."""

    class Saved(dict):
        def get_setting(self, key: str) -> str:
            return self.get(key, "")

    kept = '{"vouchers": {"gl_date": "day first", "invoice_date": "sideways"}, "chart": {"x": "month first"}, '
    saved = Saved({jde_dates.KEPT: kept + '"gl_lines": "month first"}', jde_dates.CHOICE: "sideways"})
    assert jde_dates.kept(saved) == {"vouchers": {"gl_date": True}}
    assert jde_dates.choice(saved) is None
    assert jde_dates.kept(Saved({jde_dates.KEPT: "not json"})) == {} and jde_dates.kept(Saved()) == {}


def test_the_files_page_saves_the_choice_and_forgets_the_orders_kept(client, store):
    from tests.webclient import PAGE, follow

    store.set_setting(jde_dates.KEPT, '{"vouchers": {"gl_date": "month first"}}')
    assert "Earlier loads showed: The voucher list: month first" in client.get("/jde-files").text
    page = follow(client, client.post("/jde-files/dates", data={"order": "day first"}, headers=PAGE))
    assert jde_dates.choice(store) is True and jde_dates.kept(store) == {}
    assert "No load has shown it yet." in page and '<option value="day first" selected>' in page
    answer = client.post("/jde-files/dates", data={"order": "sideways"}, headers=PAGE)
    assert answer.status_code != 200 or not answer.json().get("ok", True)


def test_the_workbooks_load_all_refuses_a_sheet_whose_dates_show_the_other_order_than_the_one_kept(client, store):
    """The master workbook with its dates as text, month first (as a report writer displays them), loaded with
    Load all where the voucher list's dates were kept as day first: its voucher list's sheets are refused, saying how
    to load them; its other sheets load."""
    from tests.webclient import PAGE, follow

    truth = jde_company.build(1, "small", 2024)
    store.set_setting(jde_dates.KEPT, '{"vouchers": {"invoice_date": "day first", "gl_date": "day first"}}')
    answer = client.post("/jde-files/workbook/upload", files={"file": (made.MASTER_FILE, made.master_workbook_xlsx(
        truth, display=True))}, headers=PAGE)  # fmt: skip
    token = re.search(r"workbook=([^&#]+)", answer.json()["redirect"]).group(1)
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    assert "Ledger Jan-Jun, Ledger Jul-Dec (" in page and "show month first" in page and "Dates on this page" in page
    assert not store.erp_register_count() and store.journal_vouchers()


def test_load_all_of_two_voucher_list_sheets_refused_for_their_dates_says_the_pages_way_not_the_command_lines(
    client, store
):
    """The master workbook's two ledger sheets (the voucher list, loaded as one table by Load all, B-3272) with their
    dates month first where the voucher list's were kept day first: refused naming both sheets, with how to load them
    from this page (its Dates setting), never the command line's --yes, which a person on the page cannot give
    (B-3291)."""
    from tests.webclient import PAGE, follow

    truth = jde_company.build(1, "small", 2024)
    store.set_setting(jde_dates.KEPT, '{"vouchers": {"invoice_date": "day first", "gl_date": "day first"}}')
    answer = client.post("/jde-files/workbook/upload", files={"file": (made.MASTER_FILE, made.master_workbook_xlsx(
        truth, display=True))}, headers=PAGE)  # fmt: skip
    token = re.search(r"workbook=([^&#]+)", answer.json()["redirect"]).group(1)
    page = follow(client, client.post("/jde-files/workbook/load", data={"token": token}, headers=PAGE))
    (refused,) = re.findall(r"Ledger Jan-Jun, Ledger Jul-Dec \([^<]*", page)
    assert "show month first" in refused and jde_dates.PAGE_ANYWAY.strip() in refused, refused
    assert "--yes" not in refused
    assert not store.erp_register_count() and store.journal_vouchers()


def test_the_load_says_an_order_came_from_a_choice_not_from_earlier_pulls_that_never_showed_it(tmp_path, pull):
    """A first pull that cannot tell, read day first as chosen on the JD Edwards files page: its order is kept, and
    a later refresh that cannot tell said "as this table's earlier pulls showed", which none did. The load now says
    where the order came from: the page's choice, jde import --dates, or a pull that showed it (B-3273, B-3303)."""
    write(tmp_path / "refresh", pull, "refresh", TWO_WAYS, day_first=True)
    write(tmp_path / "first", pull, "first", TWO_WAYS, day_first=True)
    write(tmp_path / "tells", pull, "first", TELLS, day_first=True)
    store = Store(tmp_path / "ap.db")
    jde_dates.choose(store, True, forget=True)  # (the page's Dates)
    first = said(run(store, tmp_path / "first"))
    assert "read day first, as chosen on the JD Edwards files page" in first, first
    again = said(run(store, tmp_path / "refresh"))
    assert "as chosen on the JD Edwards files page" in again and "earlier pulls showed" not in again, again
    assert run(store, tmp_path / "tells")["ok"]  # (a pull that shows day first: now the earlier pulls showed it)
    assert "read day first, as this table's earlier pulls showed" in said(run(store, tmp_path / "refresh"))
    db = tmp_path / "command.db"
    Store(db)
    assert jde_import.main(str(db), [str(tmp_path / "first")], dates="day-first") == 0
    words = said(run(Store(db), tmp_path / "refresh"))
    assert "read day first, as chosen with jde import --dates" in words, words


def _upload(client, path: str, name: str, data: bytes, kind: str) -> str:
    from tests.webclient import PAGE

    answer = client.post(path, files={"file": (name, data)}, headers=PAGE)
    assert answer.status_code == 200, answer.text
    return re.search(rf"{kind}=([^&#]+)", answer.json()["redirect"]).group(1)


def test_the_exports_and_learning_loads_and_the_cards_preview_read_dates_in_the_order_kept(client, store, tmp_path,
                                                                                         pull):  # fmt: skip
    """Kept day first, a voucher list and G/L lines whose every date reads two ways (04/03/2024): the Exports page's
    voucher list upload kept them as written and the Learning page's load of the G/L lines read them month first,
    whatever the order kept, and card 5's preview read its list so too. Each now reads them as the table's earlier
    pulls showed, said, and a file showing the other order is refused with how to load it (B-3273's rule, B-3303)."""
    from tests.webclient import PAGE, follow

    store.set_setting(jde_dates.KEPT, '{"vouchers": {"invoice_date": "day first", "gl_date": "day first"}, '
                                      '"gl_lines": {"gl_date": "day first"}}')  # fmt: skip
    write(tmp_path / "refresh", pull, "refresh", TWO_WAYS, day_first=True)
    write(tmp_path / "other", pull, "refresh", TELLS)  # (03/25/2024: month first)
    (vouchers,) = (tmp_path / "refresh").glob("F0411_*.csv")
    (lines,) = (tmp_path / "refresh").glob("F0911_*.csv")
    (other,) = (tmp_path / "other").glob("F0411_*.csv")
    token = _upload(client, "/jde-files/vouchers/upload", "list.csv", vouchers.read_bytes(), "vouchers")
    preview = client.get(f"/jde-files?vouchers={token}").text
    assert "read day first, as this table&#39;s earlier pulls showed" in preview
    refused = client.post("/exports/register/import", headers=PAGE, data={"file": _upload(
        client, "/exports/register/upload", "list.csv", other.read_bytes(), "register")})  # fmt: skip
    assert refused.status_code == 400 and "on the JD Edwards files page" in refused.text, refused.text
    assert not store.erp_register_count()
    page = follow(client, client.post("/exports/register/import", headers=PAGE, data={"file": _upload(
        client, "/exports/register/upload", "list.csv", vouchers.read_bytes(), "register")}))  # fmt: skip
    assert "read day first, as this table&#39;s earlier pulls showed" in page
    token = _upload(client, "/jde-files/journal/upload", "lines.csv", lines.read_bytes(), "journal")
    page = follow(client, client.post("/learning/journal/load", data={"token": token}, headers=PAGE))
    refresh, day = pull[2], "2024-03-04"
    assert dates_of(store, refresh) == {("coding", d, day) for d in refresh} | {("list", d, day, day) for d in refresh}


def test_the_order_of_dates_is_told_in_the_pass_that_counts_the_rows_not_in_one_more(tmp_path, pull, monkeypatch):
    """The voucher list's and the G/L lines' order of dates is told in the first pass over their rows, the one that
    counts them and finds the documents apart, not in a pass of its own before it (the G/L lines were read four
    times); what is loaded and said is the same. A pull whose dates show the other order than the one kept is still
    refused for its dates, nothing of it written, also when a file without the line number has its documents out
    of order (put together since B-3298; B-3301)."""
    write(tmp_path / "first", pull, "first", TELLS, day_first=True)
    write(tmp_path / "refresh", pull, "refresh", TWO_WAYS, day_first=True)
    reads: dict[str, int] = {}  # (the rows read of each table)
    rows = jde_import.Run.rows

    def counted(self, parts, raw=False):
        for row in rows(self, parts, raw):
            reads[parts[0].key] = reads.get(parts[0].key, 0) + 1
            yield row

    monkeypatch.setattr(jde_import.Run, "rows", counted)
    store = Store(tmp_path / "ap.db")
    assert run(store, tmp_path / "first")["ok"]
    reads.clear()
    result = run(store, tmp_path / "refresh")
    assert result["ok"], result
    tables = {"vouchers": "vouchers", "gl_lines": "journal"}
    passes = {key: reads[key] // result["tables"][table]["read"] for key, table in tables.items()}
    assert passes == {"vouchers": 2, "gl_lines": 3}, reads
    day = "2024-03-04"
    assert dates_of(store, pull[2]) == ({("coding", d, day) for d in pull[2]}
                                        | {("list", d, day, day) for d in pull[2]})  # fmt: skip
    assert "read day first, as this table's earlier pulls showed" in said(result)
    folder = tmp_path / "unsorted"
    write(folder, pull, "refresh", TELLS)  # (month first: the other order)
    for path in folder.glob("F0911_*.csv"):  # (without the line number, its documents shuffled)
        lines = path.read_bytes().decode("utf-8-sig").splitlines()
        titles = lines[0].split(",")
        drop = titles.index("Line Number")
        kept = [",".join(c for n, c in enumerate(line.split(",")) if n != drop) for line in lines]
        path.write_bytes("\r\n".join([kept[0], *reversed(kept[1:])]).encode("utf-8-sig"))
    before = dates_of(store, pull[2])
    refused = run(store, folder, only=["journal"])
    words = said(refused)
    assert not refused["ok"] and "show month first" in words and "come again" not in words, words
    assert dates_of(store, pull[2]) == before


@pytest.mark.parametrize(
    "name, rows",
    [
        (
            "F4008_00001_P01.csv",
            [
                ["Tax Rate/Area", "Description", "Tax Authority 1", "Tax Rate 1", "Effective Date", "Expired Date"],
                ["ZGST", "Made-up GST", "9001", "5.000", "02/03/2027", "11/10/2040"],
            ],
        ),
        (
            "F0008_00001_P01.csv",
            [
                ["Date Pattern", "Fiscal Year Begins", "Period 1 End", "Period 2 End"],
                ["R", "01/05/2027", "02/05/2027", "03/05/2027"],
            ],
        ),
        (
            "F0010_00001_P01.csv",
            [
                ["Company", "Company Name", "Currency Code", "Country", "Date Pattern", "Fiscal Year Begins"],
                ["00001", "Made-up Holdings", "CAD", "CA", "R", "05/01/2027"],
            ],
        ),
    ],
)
def test_a_set_up_table_whose_dates_read_two_ways_never_says_they_were_read_as_before(tmp_path, name, rows):
    """The tax areas, the fiscal date patterns and the companies with dates that read two ways (no day after the 12th),
    no order kept or chosen: none of their readers guesses such a date (the tax areas and the fiscal date patterns say
    so and ask for the file again; the companies keep no day), yet the load also said "Dates that read two ways (...)
    were read as before", as the receipts did (B-3564). Each table now says it once, and never "read as before"
    (B-3621)."""
    folder = tmp_path / "pull"
    folder.mkdir()
    with (folder / name).open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)
    lines = jde_import.report_lines(run(Store(tmp_path / "ap.db"), folder))
    assert sum("read two ways" in line for line in lines) == 1, lines
    assert not any("read as before" in line for line in lines), lines
