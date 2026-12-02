"""``python -m ap_coder journal import FILE``, ``journal list`` and ``journal forget ID|all``: JD Edwards' Transaction
Journal loaded from the console, what was read and left out said in plain words first. The journals are a made-up
company's (``ap_coder.bench.jde_company``)."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import time
from dataclasses import replace

import pytest

from ap_coder.bench import jde_company, jde_exports
from ap_coder.core.store import Store
from ap_coder.ops import chart_cmd, cli, journal_cmd

AT = jde_exports.JOURNAL_POSITIONS


@pytest.fixture(scope="module")
def truth():
    return jde_company.build(1, "small")


def _file(tmp_path, truth, name="R09321.csv"):
    path = tmp_path / name
    path.write_bytes(jde_exports.journal_csv(truth))
    return path


def _run(tmp_path, capsys, *args):
    code = cli.main(["--db", str(tmp_path / "ap_coder.db"), "journal", *(str(a) for a in args)])
    said = capsys.readouterr()
    return code, said.out, said.err


def _store(tmp_path):
    return Store(tmp_path / "ap_coder.db")


def test_the_small_journal_is_loaded_and_what_was_read_is_said(tmp_path, capsys, truth):
    code, out, err = _run(tmp_path, capsys, "import", _file(tmp_path, truth))
    assert code == 0 and err == ""
    assert out.splitlines() == [
        "R09321.csv: JD Edwards' Transaction Journal (R09321).",
        "Read: 120 vouchers with 405 lines, G/L dates 2024-01-15 to 2024-12-30.",
        "The lines by kind: 195 coding (what AP chose), 129 payable and 81 tax (what JD Edwards added).",
        "Skipped: 7 title or page header rows and 2 total rows.",
        "16 vouchers with an intercompany payable line (an affiliate's).",
        "1 voucher with a negative amount (a credit).",
        "1 voucher where the debits and the credits are not the same amount (kept and marked): row 12 (740075 "
        "WINDROW WIRELESS CORP.).",
        "1 voucher with a line that has an amount in both the debit and the credit column (kept and marked): row 12.",
        "No row is missing: the lines read match the report's Grand Total row (debits 383,307.80 and credits "
        "383,423.04, as the report prints them).",
        "The payable and tax lines are JD Edwards' own, not AP's coding. They are told by their object:",
        "  The trade payable object: 2110 (worked out from this file).",
        "    Object 2110 closes 103 of 119 vouchers that balance (its lines alone are the other side of the coding "
        "lines).",
        "  The intercompany payable object: 2150 (worked out from this file).",
        "    Object 2150 closes 16 of the 16 vouchers that 2110 is not on, for 2 suppliers with no voucher that 2110 "
        "closes. An affiliate's vouchers are kept but not learned from; if this is a second trade payable object, "
        "move it.",
        "  The tax object: 2420 (worked out from this file).",
        "    Object 2420 is on 71 vouchers and is 5% of the rest of the voucher on 71 of them.",
        "Learned from: 154 coding lines on 103 vouchers.",
        "Kept but not learned from: 16 affiliates' vouchers and 1 voucher that does not balance.",
        "Suppliers: 35 with coding lines that are learned from. The vendor master has no supplier number (ERP ID) "
        "yet, so they could not be looked up in it: import JD Edwards' supplier master as well.",
        "Accounts: 75 account strings on the coding lines that are learned from. No chart of accounts is imported, "
        "so they were not checked against one.",
        "Loaded R09321.csv: 120 vouchers and 405 lines kept, 154 coding lines to learn from.",
    ]
    store = _store(tmp_path)
    (listed,) = store.journal_files()
    assert (listed["name"], listed["vouchers"], listed["counted"], listed["loaded_by"]) == (
        "R09321.csv", 120, 120, journal_cmd.ACTOR)  # fmt: skip
    assert listed["objects"] == {"trade": ["2110"], "intercompany": ["2150"], "retainage": [], "tax": ["2420"]}
    # Exactly what the truth holds, and the objects kept for the next journal.
    assert len(store.journal_vouchers()) == len(truth.vouchers)
    assert store.journal_objects() == {"trade": ("2110",), "intercompany": ("2150",), "retainage": (), "tax": ("2420",)}
    assert {e["actor"] for e in store.events(actions=["journal_imported"])} == {journal_cmd.ACTOR}


def test_the_same_file_again_adds_nothing_and_says_so(tmp_path, capsys, truth):
    path = _file(tmp_path, truth)
    assert _run(tmp_path, capsys, "import", path)[0] == 0
    store = _store(tmp_path)
    before = (store.journal_stamp(), store.events_stamp(), store.journal_files())
    code, out, _ = _run(tmp_path, capsys, "import", path)
    assert code == 0 and "This file is loaded already (" in out and "there is nothing to add" in out
    assert "by the console (journal import)" in out and "To load it again" in out and "Loaded R09321" not in out
    assert "The trade payable object: 2110 (as saved with the last journal loaded)." in out
    assert "there already from a file loaded before" not in out
    assert (store.journal_stamp(), store.events_stamp(), store.journal_files()) == before


def test_a_file_loaded_when_it_read_otherwise_says_so_and_reads_as_now_once_forgotten(tmp_path, truth):
    """B-2543: a journal printed day first, loaded before its dates were read so, is the same file by its bytes;
    loading it again says it reads otherwise now (it was "nothing to add"), and how to keep it as it reads."""
    data, store = jde_exports.journal_csv(truth), _store(tmp_path)
    now = journal_cmd.look(store, data, "R09321.csv").journal
    first = replace(now.vouchers[0], gl_date="2024-03-04")  # as an older reader read 03/04/2024
    store.import_journal(replace(now, vouchers=(first, *now.vouchers[1:])), source_name="R09321.csv",
                         source_hash=hashlib.sha256(data).hexdigest())  # fmt: skip
    state, said = journal_cmd.load(store, data, "R09321.csv")
    assert state == journal_cmd.SAME_FILE and said[-1].startswith("This file is loaded already (")
    assert said[-1].endswith(", but 1 voucher of it reads otherwise now: AP Coder reads such files better than "
                             "when it was loaded. Forget it and load it again to learn from it as it reads "
                             "now.")  # fmt: skip
    store.forget_journal(store.journal_files()[0]["id"])
    assert journal_cmd.load(store, data, "R09321.csv")[0] == journal_cmd.DONE
    assert min(v["gl_date"] for v in store.journal_vouchers()) == "2024-01-15"
    assert journal_cmd.load(store, data, "R09321.csv")[1][-1].endswith("forget it first.")  # as it reads: nothing new


def _day_first(data: bytes) -> bytes:
    """A journal file as JD Edwards prints it day first: 1/15/2024 as 15/1/2024."""
    text = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", r"\2/\1/\3", data.decode("utf-8-sig"))
    return text.encode("utf-8-sig")


def test_a_file_overlapping_one_loaded_when_its_dates_read_otherwise_says_to_load_that_one_again(tmp_path, truth):
    """B-2543: a journal printed day first, loaded before its dates were read so, kept 03/04/2024 as 4 March; another
    file with the same vouchers read them as 3 April, other vouchers by their date, counted twice without a word."""
    first = _day_first(jde_exports.journal_csv(replace(truth, vouchers=truth.vouchers[:80])))
    second = _day_first(jde_exports.journal_csv(replace(truth, vouchers=truth.vouchers[40:])))
    store = _store(tmp_path)
    now = journal_cmd.look(store, first, "to August.csv").journal
    two_ways = [i for i, v in enumerate(now.vouchers) if int(v.gl_date[8:]) <= 12 and v.gl_date[5:7] != v.gl_date[8:]]
    old = [
        replace(v, gl_date=f"{v.gl_date[:5]}{v.gl_date[8:]}-{v.gl_date[5:7]}") if i in two_ways else v
        for i, v in enumerate(now.vouchers)
    ]  # as an older reader read them: month first
    store.import_journal(replace(now, vouchers=tuple(old)), source_name="to August.csv",
                         source_hash=hashlib.sha256(first).hexdigest())  # fmt: skip
    seen = journal_cmd.look(store, second, "from May.csv")
    n, at = sum(1 for i in two_ways if i >= 40), store.journal_files()[0]["id"]
    assert n and (f'"to August.csv" (journal {at}), loaded before this version of AP Coder, read {n} of these '
                  "vouchers' dates otherwise: forget it and load it again first") in seen.brief[2]  # fmt: skip
    assert (f"{n} vouchers of this file are there already from a journal loaded before this version of AP Coder, "
            "which read their G/L dates the other way round (month first), so they would be counted twice. Forget "
            f'"to August.csv" (journal {at}) and load it again, then load this file.') in seen.said  # fmt: skip
    assert not any("this version" in line for line in journal_cmd.look(Store(tmp_path / "b.db"), second, "b").said)


def test_a_voucher_recurring_on_the_swapped_date_of_one_loaded_now_is_not_said_read_otherwise(tmp_path, truth):
    """B-2543: a supplier's same voucher on 3 April and on 4 March, in a day-first journal loaded by this version,
    was said in an overlapping file to be there from a journal that read its dates otherwise, and to forget it and
    load it again, which changed nothing: a database holding a voucher under its own date is as this version reads."""
    import datetime as dt

    at = next(i for i in range(40, 80) if truth.vouchers[i].gl_date.day <= 12
              and truth.vouchers[i].gl_date.day != truth.vouchers[i].gl_date.month)  # fmt: skip
    date = truth.vouchers[at].gl_date
    again = replace(truth.vouchers[at], gl_date=dt.date(date.year, date.day, date.month))
    first = _day_first(jde_exports.journal_csv(replace(truth, vouchers=(*truth.vouchers[:80], again))))
    second = _day_first(jde_exports.journal_csv(replace(truth, vouchers=(*truth.vouchers[40:], again))))
    store = _store(tmp_path)
    assert journal_cmd.load(store, first, "to August.csv")[0] == journal_cmd.DONE
    seen = journal_cmd.look(store, second, "from May.csv")
    assert "41 vouchers of this file are there already from a file loaded before" in " ".join(seen.said)
    assert not any("this version" in line for line in (*seen.said, *seen.brief))


def test_a_journal_loaded_by_this_version_is_never_said_to_read_its_dates_otherwise(tmp_path, truth):
    """B-2543: a day-first journal loaded by this version with a voucher on 4 March, and another file with the same
    supplier, lines and amounts on 3 April only, was said to overlap a journal loaded before this version, which read
    its dates otherwise: each loaded file now keeps how its dates were read, and only one that does not say is."""
    import datetime as dt

    at = next(i for i in range(40, 80) if truth.vouchers[i].gl_date.day <= 12
              and truth.vouchers[i].gl_date.day != truth.vouchers[i].gl_date.month)  # fmt: skip
    date = truth.vouchers[at].gl_date
    again = replace(truth.vouchers[at], gl_date=dt.date(date.year, date.day, date.month))
    first = _day_first(jde_exports.journal_csv(replace(truth, vouchers=truth.vouchers[:80])))
    second = _day_first(jde_exports.journal_csv(replace(truth, vouchers=(*truth.vouchers[80:90], again))))
    store = _store(tmp_path)
    assert journal_cmd.load(store, first, "to August.csv")[0] == journal_cmd.DONE
    assert store.journal_files()[0]["dates_read"] == "day first"
    seen = journal_cmd.look(store, second, "from May.csv")
    assert not any("this version" in line for line in (*seen.said, *seen.brief))


def test_a_month_first_journal_does_not_count_the_files_loaded_before(tmp_path, truth, monkeypatch):
    """B-2543: only a journal read day first can overlap one loaded before that read its dates otherwise, so a month
    first one does not list the files loaded (a count of each one's vouchers) again to look: once, for the same
    file loaded already."""
    store = _store(tmp_path)
    data = jde_exports.journal_csv(truth)
    assert journal_cmd.load(store, data, "R09321.csv")[0] == journal_cmd.DONE
    listed, files = [], store.journal_files

    def counted():
        listed.append(1)
        return files()

    monkeypatch.setattr(store, "journal_files", counted)
    seen = journal_cmd.look(store, jde_exports.journal_csv(replace(truth, vouchers=truth.vouchers[:40])), "May.csv")
    assert not seen.journal.day_first
    assert len(listed) == 1
    assert not any("this version" in line for line in (*seen.said, *seen.brief))


def test_two_files_that_overlap_say_how_many_vouchers_were_there(tmp_path, capsys, truth):
    first = _file(tmp_path, replace(truth, vouchers=truth.vouchers[:80]), "to August.csv")
    second = _file(tmp_path, replace(truth, vouchers=truth.vouchers[40:]), "from May.csv")
    assert _run(tmp_path, capsys, "import", first)[0] == 0
    code, out, _ = _run(tmp_path, capsys, "import", second)
    assert code == 0
    assert ("40 vouchers of this file are there already from a file loaded before: kept with this file too, never "
            "counted twice.") in out  # fmt: skip
    assert out.splitlines()[-1].endswith("; 40 vouchers already there from another file (they are not counted twice).")
    assert len(_store(tmp_path).journal_vouchers()) == 120
    code, out, _ = _run(tmp_path, capsys, "list")
    lines = out.splitlines()
    assert code == 0 and lines[0] == "2 journals loaded:"
    may, august = truth.vouchers[40].gl_date.isoformat(), truth.vouchers[79].gl_date.isoformat()
    assert lines[1].startswith(f"  2: from May.csv, G/L dates {may} to 2024-12-30, 80 vouchers (40 of them in no "
                               "other file), ")  # fmt: skip
    assert lines[2].startswith(f"  1: to August.csv, G/L dates 2024-01-15 to {august}, 80 vouchers, ")
    assert lines[2].endswith(" by the console (journal import).") and " coding lines to learn from, loaded 20" in out


def test_forget_one_journal_or_all(tmp_path, capsys, truth):
    assert _run(tmp_path, capsys, "list") == (0, "No journal is loaded.\n", "")
    _run(tmp_path, capsys, "import", _file(tmp_path, replace(truth, vouchers=truth.vouchers[:80]), "a.csv"))
    _run(tmp_path, capsys, "import", _file(tmp_path, replace(truth, vouchers=truth.vouchers[40:]), "b.csv"))
    code, out, err = _run(tmp_path, capsys, "forget", "7")
    assert (code, out) == (1, "") and "There is no journal numbered 7" in err
    assert _run(tmp_path, capsys, "forget")[0] == 2
    assert _run(tmp_path, capsys, "forget", "1") == (0, "Forgot a.csv: 80 vouchers removed.\n", "")
    store = _store(tmp_path)
    assert len(store.journal_vouchers()) == 80  # b.csv's own: nothing of it went with a.csv
    assert {e["actor"] for e in store.events(actions=["journal_forgotten"])} == {journal_cmd.ACTOR}
    assert _run(tmp_path, capsys, "forget", "all") == (0, "Forgot every journal: 80 vouchers removed.\n", "")
    assert store.journal_files() == [] and store.journal_vouchers() == []


def test_a_control_total_that_differs_stops_the_load_unless_asked_to_go_on(tmp_path, capsys, truth):
    rows = jde_exports.journal_rows(truth)
    rows[-1][AT["debit"]] = "383307.90"
    text = io.StringIO(newline="")
    csv.writer(text, lineterminator="\r\n").writerows(rows)
    path = tmp_path / "cut.csv"
    path.write_bytes(text.getvalue().encode("utf-8-sig"))
    code, out, _ = _run(tmp_path, capsys, "import", path)
    assert code == 1
    assert "Warning: the lines read do not add up to the report's Grand Total." in out
    assert out.splitlines()[-2] == (
        "Not loaded: The lines read do not add up to the report's Grand Total, so rows are missing or were misread. "
        "Pull the report again; or load it anyway, knowing it is not whole.")  # fmt: skip
    assert out.splitlines()[-1] == "To load it anyway, add --anyway."
    store = _store(tmp_path)
    assert store.journal_files() == [] and store.journal_objects()["trade"] == () and store.events() == []
    code, out, _ = _run(tmp_path, capsys, "import", path, "--dry-run")
    assert code == 0 and out.splitlines()[-1] == "Nothing was loaded (--dry-run)." and store.journal_files() == []
    code, out, _ = _run(tmp_path, capsys, "import", path, "--anyway")
    assert code == 0 and out.splitlines()[-1].startswith("Loaded cut.csv: 120 vouchers")
    assert store.journal_files()[0]["control_total_differs"] is True


def test_the_objects_given_are_the_ones_used(tmp_path, capsys, truth):
    path = _file(tmp_path, truth)
    code, out, _ = _run(tmp_path, capsys, "import", path, "--trade", "2110,2150", "--intercompany", "--dry-run")
    assert code == 0 and "  The trade payable objects: 2110, 2150 (as given)." in out
    assert "  The intercompany payable objects: none (as given)." in out
    assert "  The tax object: 2420 (worked out from this file)." in out
    assert "Learned from: 194 coding lines on 119 vouchers." in out and "affiliate" not in out
    assert _store(tmp_path).journal_files() == []  # (--dry-run)
    # An object no line has: JD Edwards' own lines would be learned as AP's coding, so nothing is loaded.
    code, out, _ = _run(tmp_path, capsys, "import", path, "--trade", "9999")
    assert code == 1 and out.splitlines()[-1] == (
        "Not loaded: No line of this file has a trade payable object (9999), so JD Edwards' own lines would be "
        "taken for AP's coding. Name the trade payable object.")  # fmt: skip
    assert _store(tmp_path).journal_files() == []
    code, out, _ = _run(tmp_path, capsys, "import", path, "--trade", "2110", "--intercompany", "2150", "--tax")
    assert code == 0 and "  The tax objects: none (as given)." in out
    store = _store(tmp_path)
    assert store.journal_objects() == {"trade": ("2110",), "intercompany": ("2150",), "retainage": (), "tax": ()}
    assert store.journal_files()[0]["tax_lines"] == 0 and store.journal_files()[0]["coding_lines"] == 195 + 81


def test_gl_lines_without_payable_lines_holding_a_voided_voucher_are_loaded(tmp_path, truth):
    """B-2740: a voucher voided, its lines and the void's under one document, adds up to nothing in the build
    sheet's G/L lines (no payable lines). The file is loaded all the same, and the void's lines cancel out."""
    from ap_coder.erp import journal as jr

    head = jde_exports._titles("gl_lines")
    rows = [[cell[0] if isinstance(cell, tuple) else cell for cell in row]
            for row in jde_exports._master_gl_lines(replace(truth, vouchers=truth.vouchers[:30]), 1)]  # fmt: skip
    supplier = truth.supplier(truth.vouchers[0].supplier)
    account = f"{truth.company.main_business_unit}.7410"
    voided = (("2024-03-02", 975.25), ("2024-04-02", -975.25))  # the voucher, then its void
    rows += [[9001, "PV", truth.company.number, date, n, account, "", amount, supplier.name, "VOIDED",
              supplier.number, supplier.name, "", None, "CAD", None, None, None]
             for n, (date, amount) in enumerate(voided, start=1)]  # fmt: skip
    data = jr.sheet_csv([head, *rows])
    store = _store(tmp_path)
    state, said = journal_cmd.load(store, data, "2024.csv")
    assert state == journal_cmd.DONE, said
    assert not [line for line in store.journal_lines_for(str(supplier.number)) if line["remark"] == "VOIDED"]


def test_gl_lines_without_payable_lines_keep_the_saved_payable_objects(tmp_path, capsys, truth):
    """B-2749: the build sheet's G/L lines, their payable lines left out, have no line to say the payable objects by,
    so none was worked out of them; loading them saved that none over the trade and intercompany payable objects the
    Transaction Journal had given (2110, 2150): the control accounts were offered and coded to again, unwarned
    (D-269). The saved payable objects stay; the tax object is the file's."""
    assert _run(tmp_path, capsys, "import", _file(tmp_path, truth))[0] == 0
    store = _store(tmp_path)
    assert store.journal_objects() == {"trade": ("2110",), "intercompany": ("2150",), "retainage": (), "tax": ("2420",)}
    control = store.chart_settings().control
    state, said = journal_cmd.load(store, _gl_lines(tmp_path, truth, "2024.csv").read_bytes(), "2024.csv")
    assert state == journal_cmd.DONE, said
    assert store.journal_objects() == {"trade": ("2110",), "intercompany": ("2150",), "retainage": (), "tax": ("2420",)}
    assert store.chart_settings().control == control


def test_saved_objects_of_another_company_are_passed_over_for_the_files_own(tmp_path, capsys, truth):
    assert _run(tmp_path, capsys, "import", _file(tmp_path, truth))[0] == 0
    other = jde_exports.journal_csv(truth).replace(b".2110,", b".2188,").replace(b"00210", b"00530")
    path = tmp_path / "other company.csv"
    path.write_bytes(other)
    code, out, _ = _run(tmp_path, capsys, "import", path)
    assert code == 0 and "  The trade payable object: 2188 (worked out from this file)." in out
    assert _store(tmp_path).journal_objects()["trade"] == ("2188",)


def test_the_tax_setups_recoverable_account_is_the_tax_object(tmp_path, capsys, truth):
    store = _store(tmp_path)
    store.set_tax_treatment("GST", "recoverable", "2420.10")
    store.set_tax_treatment("PST", "expense_separate", "7510")  # an expense account of the journal: not a tax line
    code, out, _ = _run(tmp_path, capsys, "import", _file(tmp_path, truth), "--dry-run")
    assert code == 0 and "  The tax object: 2420 (worked out from this file)." in out
    assert "    Object 2420 is a GL account of the tax setup; it is on 81 lines." in out
    assert "7510" not in out


def test_suppliers_and_accounts_are_looked_up_in_the_vendor_master_and_the_chart(tmp_path, capsys, truth):
    used = sorted({line.account for v in truth.vouchers for line in v.lines})
    gone, held = used[5], used[9]
    accounts = [replace(a, posting_edit="I") if a.string == held else a for a in truth.accounts if a.string != gone]
    changed = replace(truth, accounts=accounts)
    store = _store(tmp_path)
    chart_cmd.import_files(store, jde_exports.chart_xlsx(changed), jde_exports.business_units_xlsx(changed))
    learned = [v for v in truth.vouchers if truth.supplier(v.supplier).kind != "affiliate"
               and v.oddity != "unbalanced"]  # fmt: skip
    numbers = sorted({str(v.supplier) for v in learned})
    missing = numbers[:7]
    store.import_vendor_master([{"vendor_name": truth.supplier(int(n)).name, "erp_id": "00" + n}
                                for n in numbers[7:]])  # fmt: skip
    code, out, _ = _run(tmp_path, capsys, "import", _file(tmp_path, truth))
    assert code == 0
    names = [f"{n} {truth.supplier(int(n)).name[:26].strip()}" for n in missing]
    assert (f"Suppliers: {len(numbers)} with coding lines that are learned from. 7 of them are not in the vendor "
            f"master, by supplier number (its ERP ID): {', '.join(names[:5])} and 2 more. Their lines are kept "
            "under the number.") in out  # fmt: skip
    assert "Accounts: 75 account strings on the coding lines that are learned from." in out
    assert f"  1 not in the chart: {gone}." in out and f"  1 may not be posted to: {held}." in out
    # With every supplier in the vendor master and the chart whole, both say so.
    store.import_vendor_master([{"vendor_name": truth.supplier(int(n)).name, "erp_id": n} for n in missing])
    chart_cmd.import_files(store, jde_exports.chart_xlsx(truth), jde_exports.business_units_xlsx(truth))
    _run(tmp_path, capsys, "forget", "all")
    code, out, _ = _run(tmp_path, capsys, "import", _file(tmp_path, truth))
    assert code == 0 and "All are in the vendor master, by supplier number (its ERP ID)." in out
    assert "All are in the chart of accounts and may be posted to." in out


def test_a_file_that_is_no_journal_is_refused_and_nothing_is_written(tmp_path, capsys):
    table = tmp_path / "lines.csv"
    table.write_text("Vendor,Description,GL\nAcme,Paper,6000\n", encoding="utf-8")
    code, out, _ = _run(tmp_path, capsys, "import", table)
    assert code == 1 and out == f"Not loaded: {journal_cmd.NOT_A_JOURNAL}\n"
    code, _, err = _run(tmp_path, capsys, "import", tmp_path / "missing.csv")
    assert code == 1 and "There is no file" in err and "Nothing was loaded." in err
    code, _, err = _run(tmp_path, capsys, "import")
    assert code == 2 and "journal import FILE" in err
    headed = tmp_path / "headed.csv"  # the report's header and totals, not one voucher
    headed.write_bytes(jde_exports.journal_csv(replace(jde_company.build(1, "small"), vouchers=[])))
    code, out, _ = _run(tmp_path, capsys, "import", headed, "--trade", "2110")
    assert code == 1 and out.splitlines()[-1] == "Not loaded: No voucher could be read from this file."
    assert _store(tmp_path).journal_files() == [] and _store(tmp_path).events() == []


def test_a_year_of_vouchers_from_the_console(tmp_path, capsys):
    truth = jde_company.build(1, "year")
    path = _file(tmp_path, truth)
    started = time.perf_counter()
    code, out, _ = _run(tmp_path, capsys, "import", path)
    took = time.perf_counter() - started
    print(
        f"\na year's journal ({len(truth.vouchers):,} vouchers) looked at and loaded from the console in {took:.2f} s"
    )
    assert code == 0 and took < 30
    assert "Read: 5,500 vouchers with 18,707 lines, G/L dates 2024-01-01 to 2024-12-31." in out
    assert "  The trade payable object: 2110 (worked out from this file)." in out
    assert "  The intercompany payable object: 2150 (worked out from this file)." in out
    assert "  The tax object: 2420 (worked out from this file)." in out
    assert out.splitlines()[-1] == ("Loaded R09321.csv: 5,500 vouchers and 18,707 lines kept, 7,332 coding lines to "
                                    "learn from.")  # fmt: skip
    store = _store(tmp_path)
    assert len(store.journal_suppliers()) == len({v.supplier for v in truth.vouchers})


def test_a_journal_saved_again_through_excel_is_refused_in_plain_words(tmp_path, capsys, truth):
    """B-2346: opened and saved in Excel, an account cell with one dot reads as a number, so "0021061010.2110" becomes
    "21061010.211": the trade payable object was worked out as 211 and the vouchers loaded as if whole. A business
    unit or object cut short of the chart's codes, or of the file's own, refuses the file; the file as JD Edwards
    wrote it loads."""
    rows = jde_exports.journal_rows(truth)
    cut = 0
    for row in rows:
        cell = row[AT["account"]] if len(row) > AT["account"] else ""
        if cell.count(".") == 1 and cell.replace(".", "").strip().isdigit():
            row[AT["account"]], cut = repr(float(cell)).removesuffix(".0"), cut + 1
    assert cut
    text = io.StringIO(newline="")
    csv.writer(text, lineterminator="\r\n").writerows(rows)
    path = tmp_path / "saved.csv"
    path.write_bytes(text.getvalue().encode("utf-8-sig"))
    words = "this file was saved through Excel and lost its leading zeros: export it again from JD Edwards"
    for chart in (False, True):
        if chart:
            chart_cmd.import_files(_store(tmp_path), jde_exports.chart_xlsx(truth),
                                   jde_exports.business_units_xlsx(truth))  # fmt: skip
        code, out, _ = _run(tmp_path, capsys, "import", path)
        assert code == 1 and out.splitlines()[-1].startswith("Not loaded: This file was saved through Excel"), out
        assert words.lower() in out.lower() and _store(tmp_path).journal_files() == []
    code, out, _ = _run(tmp_path, capsys, "import", _file(tmp_path, truth))
    assert code == 0 and out.splitlines()[-1].startswith("Loaded R09321.csv")


@pytest.mark.parametrize("held", ["a company outside the pilot", "closed"])
def test_a_journal_of_business_units_shorter_than_those_offered_is_not_taken_as_saved_through_excel(tmp_path, held):
    """B-2745: a line whose business unit is shorter than every one of the chart's, with no subsidiary, is taken as
    cut short by Excel; the chart's were those offered alone, so with the pilot's jobs longer than another company's
    business units (or the short ones closed), a file as JD Edwards wrote it was refused. Every business unit of the
    chart counts."""
    from ap_coder.core.chart import BuRow, ChartRow

    units = [(co, bu) for co, bus in (("00100", range(1001, 1006)), ("00200", range(20000001, 20000006)))
             for bu in map(str, bus)]  # fmt: skip
    store = Store(tmp_path / "ap.db")
    store.import_business_units([BuRow(bu, f"Job {bu}", co, "JB", "N" if held == "closed" and co == "00100" else "")
                                 for co, bu in units])  # fmt: skip
    store.import_chart([ChartRow(bu, obj, "", said, 7, "", "", co) for co, bu in units
                        for obj, said in (("5100", "Labour"), ("2110", "AP trade"))])  # fmt: skip
    if held != "closed":
        store.save_chart_settings(replace(store.chart_settings(), pilot=("00200",)))
    head = ("Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number,"
            "Supplier Name\n")  # fmt: skip
    lines = [f"{500 + n},PV,{co},2026-03-0{n + 1},{line},{bu}.{obj},{amount},labour,4001,Acme Supply\n"
             for n, (co, bu) in enumerate((("00100", "1001"), ("00200", "20000001")))
             for line, obj, amount in ((1, "5100", "100.00"), (2, "2110", "-100.00"))]  # fmt: skip
    seen = journal_cmd.look(store, (head + "".join(lines)).encode(), "gl.csv", trade="2110")
    assert seen.state == journal_cmd.READY, seen.problem


def _gl_lines(tmp_path, truth, name):
    """The vouchers' G/L lines as the build sheet's query exports them, saved as CSV (D-266): no payable lines."""
    from ap_coder.erp import journal as jr

    rows = [[cell[0] if isinstance(cell, tuple) else cell for cell in row]
            for row in jde_exports._master_gl_lines(truth, 1) + jde_exports._master_gl_lines(truth, 2)]  # fmt: skip
    path = tmp_path / name
    path.write_bytes(jr.sheet_csv([jde_exports._titles("gl_lines"), *rows]))
    return path


def test_the_vouchers_gl_lines_as_a_table_are_loaded_and_split_files_add_up(tmp_path, capsys, truth):
    """D-266: the account ledger queried in ReportsNow, without the payable lines, is learned from as the
    Transaction Journal is (its GST lines told by their share); a second file of the same vouchers adds nothing
    twice, and one of other vouchers adds them."""
    first = _gl_lines(tmp_path, replace(truth, vouchers=truth.vouchers[:80]), "2024 a.csv")
    code, out, err = _run(tmp_path, capsys, "import", first)
    assert code == 0 and err == "", out
    lines = out.splitlines()
    assert lines[0] == "2024 a.csv: the G/L lines of JD Edwards' vouchers (F0911)."
    assert "the export left out the payable lines JD Edwards adds" in out and "Vouchers by company: 00210 80." in out
    assert f"The tax object: {truth.company.gst_object} (worked out from this file)." in out
    learned = sum(1 for v in truth.vouchers[:80] if not v.oddity for _line in v.lines)
    assert _store(tmp_path).journal_files()[0]["learned_lines"] >= learned
    second = _gl_lines(tmp_path, replace(truth, vouchers=truth.vouchers[40:]), "2024 b.csv")
    code, out, _ = _run(tmp_path, capsys, "import", second)
    assert code == 0 and "40 vouchers of this file are there already" in out
    assert len(_store(tmp_path).journal_vouchers()) == 120


def test_the_retainage_payable_object_given_is_saved_held_back_and_kept_for_the_next_journal(tmp_path, capsys, truth):
    """D-350: the retainage payable object (a control account, D-269, beside the trade and intercompany payable): given
    once, it is read as a payable line, saved, held back from the accounts offered, and the next journal is read with
    it. None given and none saved: nothing is said of it (it is never worked out from a file)."""
    path = _file(tmp_path, truth)
    code, out, _ = _run(tmp_path, capsys, "import", path, "--dry-run")
    assert code == 0 and "retainage" not in out
    code, out, _ = _run(tmp_path, capsys, "import", path, "--retainage", "2190")
    assert code == 0 and "  The retainage payable object: 2190 (as given)." in out
    store = _store(tmp_path)
    assert store.journal_objects()["retainage"] == ("2190",)
    assert ("2190", "retainage payable") in store.chart_settings().control
    other = tmp_path / "next year.csv"
    other.write_bytes(jde_exports.journal_csv(truth).replace(b"00210", b"00530"))
    code, out, _ = _run(tmp_path, capsys, "import", other)
    assert code == 0 and "  The retainage payable object: 2190 (as saved with the last journal loaded)." in out
    assert _store(tmp_path).journal_objects()["retainage"] == ("2190",)
