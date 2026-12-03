"""``python -m ap_coder journal import FILE``, ``journal list`` and ``journal forget ID|all``: JD Edwards' Transaction
Journal loaded from the console, what was read and left out said in plain words first. The journals are a made-up
company's (``ap_coder.bench.jde_company``)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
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


def test_a_printed_journal_and_the_g_l_lines_of_the_same_months_are_said_counted_twice_until_one_is_forgotten(
    tmp_path, capsys
):
    """The printed Transaction Journal and the G/L lines (JD Edwards' automatic entries left out, J-90) of the same
    months, imported in either order: each voucher was counted twice with nothing said. The second import says it
    once, naming the printed file as `journal list` does and how to forget it; `journal list` says it while it holds;
    after `journal forget` of the printed file neither says it and the G/L lines' own vouchers are counted (B-3520)."""
    from tests.core.test_journal_store import _gl_posted, _printed_whole

    for order in ("printed first", "g/l first"):
        folder = tmp_path / order.replace("/", "")
        folder.mkdir()
        (folder / "R09321_sept.csv").write_bytes(_printed_whole())
        (folder / "F0911_sept.csv").write_bytes(_gl_posted())
        files = ["R09321_sept.csv", "F0911_sept.csv"][:: 1 if order == "printed first" else -1]
        outs = [_run(folder, capsys, "import", folder / name, "--trade", "4110", "--tax", "4220") for name in files]
        assert [code for code, _out, _err in outs] == [0, 0], outs
        printed_id = 1 if order == "printed first" else 2
        said = journal_cmd.TWICE.format(vouchers="2 vouchers", are="are", ids=printed_id,
                                        files=f"journal {printed_id}, R09321_sept.csv")  # fmt: skip
        assert said not in outs[0][1] and outs[1][1].count(said) == 1, outs[1][1]
        code, out, _err = _run(folder, capsys, "list")
        assert out.splitlines()[-1] == said and f"  {printed_id}: R09321_sept.csv," in out, out
        assert _run(folder, capsys, "forget", printed_id)[0] == 0
        code, out, _err = _run(folder, capsys, "list")
        assert "counted twice" not in out and _store(folder).journal_voucher_count() == 2, out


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


def test_g_l_lines_whose_amounts_have_no_cents_at_all_are_warned_on_and_kept_as_written(tmp_path):
    """The G/L lines pulled straight from F0911 (an amount of 1,234.56 written 123456, J-67): 60 lines and not one
    amount with cents say the amounts look written without their decimal point; nothing is changed, and a file with
    cents says nothing (B-3233)."""
    from ap_coder.erp import jde_raw

    store = Store(tmp_path / "ap.db")
    head = ("Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number,"
            "Supplier Name\n")  # fmt: skip

    def file(cents: str) -> bytes:
        lines = [f"{700 + n},PV,00001,2026-04-{1 + n % 28:02d},1,1001.5100,{31000 + 113 * n}{cents},gravel,10023,"
                 "Made-up Paving\n" for n in range(60)]  # fmt: skip
        return (head + "".join(lines)).encode()

    seen = journal_cmd.look(store, file(""), "gl.csv", trade="2110")
    assert jde_raw.RAW_AMOUNTS in seen.said, seen.said
    assert seen.journal.vouchers[0].lines[0].amount == 31000.0
    assert jde_raw.RAW_AMOUNTS not in journal_cmd.look(store, file(".25"), "gl.csv", trade="2110").said


def test_journal_import_of_g_l_lines_merges_by_line_number_and_reads_dates_in_the_order_kept(tmp_path, capsys):
    """``journal import`` of the G/L lines as a table kept each file as its own copy and read its dates month first
    whatever the order kept: a refresh of one line of a document kept the document twice, and 06/04/2026 read June
    though the earlier loads of the G/L lines read day first. It now loads as the JD Edwards files page's card does:
    merged by line when the file has the line number column (B-3293), its dates in the order kept, a file showing the
    other order refused, and the order it showed kept (B-3320)."""
    import json

    from ap_coder.ops import jde_dates

    head = "Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number\n"

    def gl(name, date, *lines):
        path = tmp_path / name
        path.write_text(head + "".join(f"8801,ZP,00001,{date},{n},{account},{amount},{remark},20001\n"
                                       for n, account, amount, remark in lines), encoding="utf-8")  # fmt: skip
        return path

    _store(tmp_path).set_setting(jde_dates.KEPT, json.dumps({"gl_lines": {"gl_date": jde_dates.DAY}}))
    whole = [(1, "1110.6300", "143.20", "fence posts"), (2, "1110.6420", "26.85", "wire"),
             (3, "1000.4110", "-170.05", "")]  # fmt: skip
    code, _out, err = _run(tmp_path, capsys, "import", gl("gl_first.csv", "06/04/2026", *whole))
    assert code == 0, err
    code, out, err = _run(tmp_path, capsys, "import", gl("gl_refresh.csv", "06/04/2026",
                                                         (2, "1110.6510", "26.85", "barbed wire")))  # fmt: skip
    assert code == 0, err + out
    (kept,) = _store(tmp_path).journal_vouchers()
    assert kept["gl_date"] == "2026-04-06" and kept["balanced"], kept
    assert [(li["account"], li["remark"]) for li in kept["lines"]] == [
        ("1110.6300", "fence posts"), ("1110.6510", "barbed wire"), ("1000.4110", "")]  # fmt: skip
    code, out, err = _run(tmp_path, capsys, "import", gl("gl_other.csv", "06/25/2026",
                                                         (1, "1110.6300", "143.20", "fence posts")))  # fmt: skip
    assert code == 1 and "Nothing of it was loaded" in out + err, out + err
    assert len(_store(tmp_path).journal_vouchers()) == 1


def test_what_is_worked_out_of_the_journal_as_a_whole_is_kept_with_each_load_and_each_file_forgotten(tmp_path, truth):
    """A journal loaded, or a file of it forgotten, has what the supplier prior reads of the journal as a whole
    worked out at once and kept under the journal's stamp, so the first invoice after it does not wait for it
    (B-3306)."""
    from ap_coder.ai import supplier_prior

    store = _store(tmp_path)
    outcome, _said = journal_cmd.load(store, _file(tmp_path, truth).read_bytes(), "R09321.csv")
    assert outcome == journal_cmd.DONE

    def stamps() -> set[str]:
        kept = store.learned_stamps()
        return {kept.get(what, "") for what in (supplier_prior.NAMES, supplier_prior.OFFICES, supplier_prior.LATEST,
                                                supplier_prior.BOOK)}  # fmt: skip

    now = {supplier_prior._stamp_text(store.prior_stamp("")[:3])}
    assert stamps() == now
    assert journal_cmd.forget(store, "all")[0]
    assert stamps() == {supplier_prior._stamp_text(store.prior_stamp("")[:3])} != now


def _pull_gl(folder, rows, *, chart=None):
    """``jde import`` of the made-up company's G/L lines ``rows`` (its payable lines left out, as a pull leaves them),
    with its chart and business units when ``chart`` (its ``pull_rows``) is given."""
    from ap_coder.ops import jde_import

    for key in ("chart", "units") if chart else ():
        jde_exports.write_pull(folder, key, chart[key], "00210")
    jde_exports.write_pull(folder, "gl_lines", rows, "00210")
    parts, unknown = jde_import.discover([str(folder)])
    return jde_import.run(_store(folder.parent), parts, unknown=unknown, actor="test")


def _new_with_gst(rows, count, first):
    """``count`` documents of the G/L lines ``rows`` with a GST line and another, as new vouchers numbered from
    ``first``."""
    fields = [name for name, _title in jde_exports.BUILD_SHEET["gl_lines"]]
    doc, account = fields.index("GLDOC"), fields.index("GLANI")
    documents: dict[str, list[list]] = {}
    for row in rows:
        documents.setdefault(str(row[doc]), []).append(list(row))
    taxed = [lines for lines in documents.values() if len(lines) > 1 and any(".2420" in str(r[account]) for r in lines)]
    return [[first + n if i == doc else cell for i, cell in enumerate(row)]
            for n, lines in enumerate(taxed[:count]) for row in lines]  # fmt: skip


def _kinds_on_2420(store, first, last):
    with store._conn() as conn:
        return {r[0] for r in conn.execute(
            "SELECT l.kind FROM journal_lines l JOIN journal_vouchers v ON v.id = l.voucher_id WHERE "
            "CAST(v.document AS INTEGER) BETWEEN ? AND ? AND l.object = '2420'", (first, last))}  # fmt: skip


def test_a_refresh_of_a_few_new_vouchers_keeps_their_gst_lines_as_tax_and_the_tax_object(tmp_path):
    """The made-up company's chart and G/L lines (payable lines left out) pulled whole, which tells the tax object
    2420 by its lines; then refreshes of 1, 3 and 12 new vouchers with GST lines. A refresh too small to tell the tax
    object by its own lines learned the GST lines as coding lines: the saved tax object is used whenever one is saved,
    so they stay tax lines, the tax object stays, and so does the tally of the accounts held back (B-3339)."""
    raw = jde_exports.pull_rows(jde_company.build(1, "small", 2024))
    store = _store(tmp_path)
    assert _pull_gl(tmp_path / "whole", raw["gl_lines"], chart=raw)["ok"]
    tax, tally = store.journal_objects()["tax"], chart_cmd.tally_lines(store)
    assert tax == ("2420",) and "never offered" in " ".join(tally), tally
    for count in (1, 3, 12):
        first = 700000 + count * 100
        new = _new_with_gst(raw["gl_lines"], count, first)
        assert len({row[0] for row in new}) == count
        assert _pull_gl(tmp_path / f"refresh {count}", new)["ok"]
        assert _kinds_on_2420(store, first, first + 99) == {"tax"}, count
        assert store.journal_objects()["tax"] == tax and chart_cmd.tally_lines(store) == tally, count


def test_a_tax_object_a_person_saved_is_kept_by_a_whole_pull_and_used_by_journal_import(tmp_path, capsys):
    """A tax object a person adds on the JD Edwards files page (the AAIs' card) is kept by a whole pull of the G/L
    lines, which tells only 2420 by its lines, as a trade payable object saved is kept; and ``journal import`` of a
    file of one new voucher reads its GST lines with the objects saved (B-3339)."""
    from ap_coder.erp import jde_aai

    raw = jde_exports.pull_rows(jde_company.build(1, "small", 2024))
    store = _store(tmp_path)
    assert _pull_gl(tmp_path / "whole", raw["gl_lines"])["ok"]
    jde_aai.use(store, "tax", ["2425"], actor="test")
    again = raw["gl_lines"] + _new_with_gst(raw["gl_lines"], 2, 710000)
    assert _pull_gl(tmp_path / "again", again)["ok"]
    assert store.journal_objects()["tax"] == ("2420", "2425")
    (path,) = jde_exports.write_pull(tmp_path / "one", "gl_lines", _new_with_gst(raw["gl_lines"], 1, 720000), "00210")
    code, out, err = _run(tmp_path, capsys, "import", path)
    assert code == 0, out + err
    assert _kinds_on_2420(store, 720000, 720000) == {"tax"} and store.journal_objects()["tax"] == ("2420", "2425")


def _on_another_tax_object(rows, every=2):
    """The G/L lines ``rows`` with the GST lines (object 2420) of every ``every``-th document on object 2430: a new
    tax's account."""
    fields = [name for name, _title in jde_exports.BUILD_SHEET["gl_lines"]]
    doc, account = fields.index("GLDOC"), fields.index("GLANI")
    return [[str(cell).replace(".2420", ".2430") if i == account and int(row[doc]) % every == 0 else cell
             for i, cell in enumerate(row)] for row in rows]  # fmt: skip


def test_a_whole_pull_whose_tax_lines_show_a_tax_object_not_saved_says_it_and_keeps_the_saved_list(tmp_path, capsys):
    """The made-up company's G/L lines pulled whole save the tax object 2420 its lines tell; then a whole pull with
    the GST lines of half the documents on 2430 (a new tax's account first appearing). The saved list is kept (B-3339),
    and nothing said 2430 was there: the load now names it, not saved, and where to add it (the AAIs card). A refresh
    of a few vouchers on it, too small to tell, says nothing; ``journal import`` of a whole file says it (B-3413)."""
    raw = jde_exports.pull_rows(jde_company.build(1, "small", 2024))
    store = _store(tmp_path)
    assert _pull_gl(tmp_path / "whole", raw["gl_lines"], chart=raw)["ok"]
    assert store.journal_objects()["tax"] == ("2420",)
    result = _pull_gl(tmp_path / "again", _on_another_tax_object(raw["gl_lines"]))
    said = " ".join(result["tables"]["journal"]["said"])
    assert result["ok"] and "2430" in said and "AAIs" in said and "not among the tax objects saved" in said, said
    assert store.journal_objects()["tax"] == ("2420",)
    few = _on_another_tax_object(_new_with_gst(raw["gl_lines"], 3, 730000), every=1)
    result = _pull_gl(tmp_path / "few", few)
    said = " ".join(result["tables"]["journal"]["said"])
    assert result["ok"] and "not among the tax objects saved" not in said, said
    (whole,) = jde_exports.write_pull(tmp_path / "one", "gl_lines", raw["gl_lines"], "00210")
    (moved,) = jde_exports.write_pull(tmp_path / "two", "gl_lines", _on_another_tax_object(raw["gl_lines"], 3),
                                      "00210")  # fmt: skip
    cli_db = tmp_path / "cli"
    cli_db.mkdir()
    assert _run(cli_db, capsys, "import", whole)[0] == 0
    code, out, err = _run(cli_db, capsys, "import", moved)
    assert code == 0 and "2430" in out and "not among the tax objects saved" in out, out + err
    assert _store(cli_db).journal_objects()["tax"] == ("2420",)


def test_a_tax_object_the_aais_name_that_is_not_saved_is_said_by_every_load(tmp_path):
    """The made-up company's G/L lines and AAIs pulled whole save the tax object 2420; AAIs loaded again with a second
    tax item (PT on 2435) left it unsaved and unsaid, its lines learned as coding. A load now names it, not saved, and
    where to add it (the AAIs card), a refresh of one voucher too; once added, nothing is said (B-3413)."""
    from ap_coder.erp import jde_aai

    raw = jde_exports.pull_rows(jde_company.build(1, "small", 2024))
    assert _posted_pull(tmp_path / "whole", raw)["ok"]
    store = Store(tmp_path / "whole.db")
    assert store.journal_objects()["tax"] == ("2420",)
    raw["aai"] = [*raw["aai"], ["PT", "00001", None, "2435", None, "Provincial tax paid", 5]]
    jde_exports.write_pull(tmp_path / "aais", "aai", raw["aai"], "00210")
    jde_exports.write_pull(tmp_path / "aais", "gl_lines", _new_with_gst(raw["gl_lines"], 1, 740000), "00210")
    from ap_coder.ops import jde_import

    parts, unknown = jde_import.discover([str(tmp_path / "aais")])
    result = jde_import.run(store, parts, unknown=unknown, actor="test")
    said = " ".join(result["tables"]["journal"]["said"])
    assert result["ok"] and "2435" in said and "AAIs" in said and "not among the tax objects saved" in said, said
    assert store.journal_objects()["tax"] == ("2420",)
    jde_aai.use(store, "tax", ["2435"], actor="test")
    jde_exports.write_pull(tmp_path / "next", "gl_lines", _new_with_gst(raw["gl_lines"], 1, 741000), "00210")
    parts, unknown = jde_import.discover([str(tmp_path / "next")])
    result = jde_import.run(store, parts, unknown=unknown, actor="test")
    assert result["ok"] and "not among the tax objects saved" not in json.dumps(result), result


def test_a_tax_object_a_file_shows_when_none_is_saved_is_said_without_empty_brackets(tmp_path, capsys, truth):
    """A journal's trade payable objects saved with no tax object (a first file too small to tell it); a later
    Transaction Journal whose lines show the tax object 2420 named it "not among the tax objects saved ()": the
    brackets now say none is (B-3434)."""
    assert _run(tmp_path, capsys, "import", _file(tmp_path, truth))[0] == 0
    store = _store(tmp_path)
    store.save_journal_objects(**{**store.journal_objects(), "tax": ()}, actor="test")
    other = tmp_path / "R09321_other.csv"
    other.write_bytes(jde_exports.journal_csv(jde_company.build(2, "small")))
    code, out, err = _run(tmp_path, capsys, "import", other)
    said = next((line for line in out.splitlines() if journal_cmd.NOT_SAVED in line), "")
    assert code == 0 and "2420" in said and "()" not in said and "(none is saved)" in said, out + err
    assert store.journal_objects()["tax"] == ()


def test_a_refresh_with_the_order_of_dates_kept_never_takes_a_document_on_the_swapped_date_for_its_own(tmp_path):
    """G/L lines pulled with a date that reads one way only (05/27/2026: month first, the order kept for the table),
    a document of 05/03/2026 among them; then a refresh of only its void's reversal, dated 03/05/2026. The refresh took
    the document kept on 3 May for the same voucher read the other way round and replaced it with the reversal. With
    the order kept, the date read the other way is never looked up (B-3341)."""
    from ap_coder.ops import jde_import

    head = "Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number\n"

    def pull(name, *rows):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "F0911_00001_P01.csv").write_text(head + "".join(f"{row}\n" for row in rows), encoding="utf-8")
        parts, unknown = jde_import.discover([str(folder)])
        return jde_import.run(_store(tmp_path), parts, unknown=unknown, actor="test")

    assert pull("whole", "5530,ZP,00001,05/03/2026,1,1110.6300,412.30,culvert pipe,10023",
                "5530,ZP,00001,05/03/2026,2,1000.4110,-412.30,,10023",
                "5531,ZP,00001,05/27/2026,1,1110.6420,96.75,gravel,20001",
                "5531,ZP,00001,05/27/2026,2,1000.4110,-96.75,,20001")["ok"]  # fmt: skip
    assert pull("refresh", "5530,ZP,00001,03/05/2026,1,1110.6300,-412.30,reversal,10023",
                "5530,ZP,00001,03/05/2026,2,1000.4110,412.30,,10023")["ok"]  # fmt: skip
    kept = {(v["gl_date"], tuple(li["amount"] for li in v["lines"]))
            for v in _store(tmp_path).journal_vouchers(supplier_number="10023")}  # fmt: skip
    assert kept == {("2026-05-03", (412.30, -412.30)), ("2026-03-05", (-412.30, 412.30))}, kept


def test_a_refresh_of_only_another_ledgers_rows_loads_nothing_and_is_no_failure(tmp_path):
    """A refresh of the G/L lines whose only changed rows are of another ledger than the actual amounts (CA, the
    foreign currency amounts, J-28) failed the table: "No voucher could be read from this file", and `jde import`
    ended with exit code 1. It now says the file has nothing to learn from and keeps nothing, as a file of only voided
    documents is loaded (B-3342)."""
    from ap_coder.ops import jde_import

    head = ("Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number,"
            "Ledger Type\n")  # fmt: skip

    def pull(name, *rows):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "F0911_00001_P01.csv").write_text(head + "".join(f"{row}\n" for row in rows), encoding="utf-8")
        parts, unknown = jde_import.discover([str(folder)])
        return jde_import.run(_store(tmp_path), parts, unknown=unknown, actor="test")

    assert pull("whole", "7712,ZP,00001,06/18/2026,1,1110.6300,318.45,hydrant parts,10023,AA",
                "7712,ZP,00001,06/18/2026,2,1000.4110,-318.45,,10023,AA",
                "7712,ZP,00001,06/18/2026,1,1110.6300,241.90,hydrant parts,10023,CA")["ok"]  # fmt: skip
    before = (_store(tmp_path).journal_vouchers(), len(_store(tmp_path).journal_files()))
    result = pull("refresh", "7712,ZP,00001,06/18/2026,1,1110.6300,241.90,hydrant valves,10023,CA")
    assert result["ok"], result
    said = " ".join(result["tables"]["journal"]["said"])
    assert "another ledger than the actual amounts" in said and "nothing was kept" in said, said
    assert (_store(tmp_path).journal_vouchers(), len(_store(tmp_path).journal_files())) == before


def test_a_file_of_only_jd_edwards_automatic_entries_keeps_nothing_and_says_why(tmp_path):
    """A G/L file (the past coding card, Load all's sheet, journal import) whose rows are all JD Edwards' automatic
    entries (document type AE: a voucher's payable and tax lines the post adds, J-90) was kept as a voucher of
    payable and tax lines. It now keeps nothing and says so, as a file of only another ledger's lines; one with
    vouchers beside them keeps the vouchers alone and says how many rows were left out (B-3390)."""
    from ap_coder.ops import jde_loads

    head = "Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number\n"
    vouchers = ("8841,ZP,00001,05/11/2026,1,1110.6300,264.10,culvert pipe,10023\n"
                "8841,ZP,00001,05/11/2026,2,1110.6410,73.55,culvert fittings,10023\n")  # fmt: skip
    automatic = ("8841,AE,00001,05/11/2026,1,1000.4110,-354.48,,10023\n"
                 "8841,AE,00001,05/11/2026,2,1000.4310,16.83,,10023\n")  # fmt: skip
    store = _store(tmp_path)
    outcome, said = journal_cmd.load(store, (head + automatic).encode(), "automatic.csv", actor="test")
    assert outcome == journal_cmd.DONE, said
    assert "every line of this file is one of JD Edwards' automatic entries (document type AE)" in said[-1], said
    assert ("2 rows of JD Edwards' automatic entries (document type AE: the payable and tax lines the post adds) "
            "left out: nothing to learn from them.") in said  # fmt: skip
    assert store.journal_vouchers() == [] and store.journal_files() == []
    outcome, said = journal_cmd.load(store, (head + automatic[:52] + vouchers + automatic[52:]).encode(), "both.csv",
                                     actor="test")  # fmt: skip
    assert outcome == journal_cmd.DONE, said
    kept = store.journal_vouchers()
    assert [(v["doc_type"], round(v["gross"], 2)) for v in kept] == [("ZP", 337.65)]
    import openpyxl

    book = openpyxl.Workbook()
    book.active.title = "GL lines"
    for line in (head + vouchers.replace("8841", "8842") + automatic.replace("8841", "8842")).splitlines():
        book.active.append(line.split(","))
    content = io.BytesIO()
    book.save(content)
    said = jde_loads._load_sheet(store, "gl_lines", content.getvalue(), "pull.xlsx", {"title": "GL lines"},
                                 actor="test")  # fmt: skip
    assert jde_loads.journal.automatic_said(2) in said, said


def test_a_refresh_says_its_changed_lines_take_the_place_of_theirs_and_the_others_stay(tmp_path):
    """A refresh of a G/L document's changed lines merges them into the document kept (B-3259), but the load said
    the vouchers "replace what was kept", as if the whole document had been replaced. It now says what happens: each
    line pulled takes the place of the line kept of its number, the others stay (B-3391)."""
    head = "Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number\n"
    rows = ["5520,ZP,00001,02/09/2026,1,1110.6300,418.20,gravel,10023",
            "5520,ZP,00001,02/09/2026,2,1110.6410,96.35,hauling,10023"]  # fmt: skip
    store = _store(tmp_path)
    for name, lines in (("whole.csv", rows), ("refresh.csv", [rows[1].replace("hauling", "hauling two loads")])):
        outcome, said = journal_cmd.load(store, (head + "\n".join(lines) + "\n").encode(), name, actor="test",
                                         once=True)  # fmt: skip
        assert outcome == journal_cmd.DONE, said
    assert (
        "1 voucher kept before has lines changed since: each line pulled takes the place of the line kept of "
        "its number, and its other lines stay (a voucher without line numbers is replaced whole)"
    ) in said[-1]
    assert "replaces what was kept" not in said[-1]
    with store._conn() as conn:
        lines = sorted(tuple(r) for r in conn.execute("SELECT remark, amount FROM journal_lines"))
    assert lines == [("gravel", 418.2), ("hauling two loads", 96.35)]
    assert "3 vouchers kept before have lines changed since" in journal_cmd.loaded_line(
        {"name": "x", "vouchers": 3, "lines": 6, "learned_lines": 6, "already": 0, "replaced": 3}
    )


def test_a_g_l_file_holding_a_row_key_twice_keeps_one_row_as_jde_import_does(tmp_path):
    """One G/L file holding a row twice under its own key (company, document type and number, G/L date, line number
    and extension, ledger: F0911's, J-29) kept both on the past coding card, Load all's sheet and journal import,
    the document's line counted twice, where `jde import` keeps one, the last read, and says how many came twice
    (B-3325). Each now keeps one through the same key and says the count; a row with no line number is kept each time,
    as before, and said (B-3398)."""
    import openpyxl

    from ap_coder.ops import jde_import, jde_loads

    head = "Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number\n"
    rows = ["3307,ZP,00001,08/21/2026,1,1110.6300,152.80,rebar ties,10023",
            "3307,ZP,00001,08/21/2026,2,1110.6410,47.15,delivery,10023",
            "3307,ZP,00001,08/21/2026,1,1110.6300,152.80,rebar ties,10023",
            "3308,ZP,00001,08/24/2026,,1110.6300,31.10,gloves,10023",
            "3308,ZP,00001,08/24/2026,,1110.6300,31.10,gloves,10023"]  # fmt: skip
    data = (head + "\n".join(rows) + "\n").encode()

    def kept(store):
        with store._conn() as conn:
            return sorted(tuple(r) for r in conn.execute(
                "SELECT v.document, l.line_number, l.amount, l.remark FROM journal_lines l "
                "JOIN journal_vouchers v ON v.id = l.voucher_id"))  # fmt: skip

    pulled = Store(tmp_path / "pull.db")
    (tmp_path / "pull").mkdir()
    (tmp_path / "pull" / "F0911_00001_P01.csv").write_bytes(data)
    parts, unknown = jde_import.discover([str(tmp_path / "pull")])
    assert jde_import.run(pulled, parts, unknown=unknown, actor="test")["ok"]
    expected = [("3307", "1", 152.8, "rebar ties"), ("3307", "2", 47.15, "delivery"),
                ("3308", "", 31.1, "gloves"), ("3308", "", 31.1, "gloves")]  # fmt: skip
    assert kept(pulled) == expected
    twice = jde_loads.journal.repeats_said(1)
    unnumbered = jde_loads.journal.unnumbered_said(2)
    assert twice.startswith("1 row repeats a row of the same key") and unnumbered.startswith("2 rows with no line")
    store = Store(tmp_path / "card.db")
    outcome, said = journal_cmd.load(store, data, "card.csv", actor="test", once=True)
    assert outcome == journal_cmd.DONE and twice in said and unnumbered in said, said
    assert kept(store) == expected
    book = openpyxl.Workbook()
    book.active.title = "GL lines"
    for line in [head, *rows]:
        book.active.append(line.strip().split(","))
    content = io.BytesIO()
    book.save(content)
    sheet = Store(tmp_path / "sheet.db")
    said = jde_loads._load_sheet(sheet, "gl_lines", content.getvalue(), "pull.xlsx", {"title": "GL lines"})
    assert twice in said and unnumbered in said, said
    assert kept(sheet) == expected


def _posted_pull(folder, raw, keys=("chart", "units", "aai", "gl_lines")):
    """``jde import`` of the made-up company's tables ``keys`` of ``raw`` (its ``pull_rows``)."""
    from ap_coder.ops import jde_import

    for key in keys:
        jde_exports.write_pull(folder, key, raw[key], "00210")
    parts, unknown = jde_import.discover([str(folder)])
    return jde_import.run(Store(folder.parent / f"{folder.name}.db"), parts, unknown=unknown, actor="test")


def _learned(store):
    """The past coding learned from (each coding line of a voucher counted), the kinds of the lines on the tax object
    2420 that are not the post's, the tax objects saved and the tally of the accounts held back."""
    with store._conn() as conn:
        coding = sorted(
            tuple(r)
            for r in conn.execute(
                "SELECT v.document, v.supplier_number, l.account, ROUND(l.amount, 2), l.remark FROM journal_lines l "
                "JOIN journal_vouchers v ON v.id = l.voucher_id WHERE v.counted = 1 AND l.kind = 'coding'"
            )
        )
        on_tax = {r[0] for r in conn.execute("SELECT l.kind FROM journal_lines l WHERE l.object = '2420'")}  # fmt: skip
    return coding, on_tax, store.journal_objects()["tax"], chart_cmd.tally_lines(store)


def test_a_g_l_pull_as_jd_edwards_posts_it_learns_what_the_made_up_shape_learns(tmp_path):
    """JD Edwards' G/L pull is the vouchers' distribution lines alone (the post writes the payable and tax lines as
    automatic entries, AE, J-90), a tax-account line keyed by hand on a voucher now and then; the made-up company's
    pull carried each voucher's tax lines under its own type, so the tax object was told by its lines. On the real
    shape, the AAIs in the same pull (or loaded before) name the tax object for the load, with no click, and it is
    saved: the coding learned, each supplier's GL suggestions, the tax object and the accounts held back are those of
    the made-up shape, and the tax line keyed by hand is a tax line, never offered as an expense account. Without the
    AAIs and no tax object saved, the load says what to do first (B-3400)."""
    from ap_coder.ai import supplier_prior

    truth = jde_company.build(1, "small", 2024)
    names = sorted({truth.supplier(v.supplier).name for v in truth.vouchers})
    seen = {}
    for shape in jde_exports.GL_SHAPES:
        raw = jde_exports.pull_rows(truth, gl_shape=shape)
        result = _posted_pull(tmp_path / shape, raw)
        assert result["ok"], result
        store = Store(tmp_path / f"{shape}.db")
        seen[shape] = (_learned(store), {name: supplier_prior.prior_for(store, name) for name in names})
    made_up = seen[jde_exports.GL_MADE_UP]
    assert made_up[0][1:3] == ({"tax"}, ("2420",)) and any(p.accounts for p in made_up[1].values())
    # (the one difference: a voucher whose coding lines carry no supplier number, the made-up company's "no address"
    # one, had it from its tax line; posted, that line is the post's, so it is kept without its supplier)
    lone = {v.document for v in truth.vouchers if v.oddity == "no_address"}
    their = {truth.supplier(v.supplier).name for v in truth.vouchers if v.document in lone}
    assert lone and their

    def without(learned):
        (coding, *rest), priors = learned
        coding = [(d, "" if d in {str(n) for n in lone} else s, *more) for d, s, *more in coding]
        return coding, *rest, {name: p for name, p in priors.items() if name not in their}

    for shape in (jde_exports.GL_POSTED, jde_exports.GL_POSTED_AE):
        assert without(seen[shape]) == without(made_up), shape
        for name in their:
            assert seen[shape][1][name].vouchers == made_up[1][name].vouchers - 1, name
    raw = jde_exports.pull_rows(truth, gl_shape=jde_exports.GL_POSTED)
    result = _posted_pull(tmp_path / "no aais", raw, keys=("chart", "units", "gl_lines"))
    said = result["tables"]["journal"]["said"]
    assert result["ok"] and journal_cmd.NO_TAX_OBJECT in said, said
    store = Store(tmp_path / "no aais.db")
    assert store.journal_objects()["tax"] == ()
    outcome, said = journal_cmd.load(store, (tmp_path / "no aais" / "F0911_00210_P01.csv").read_bytes(), "again.csv",
                                     actor="test")  # fmt: skip
    assert any(line.strip() == journal_cmd.NO_TAX_OBJECT for line in said), said


def test_refreshes_of_a_few_vouchers_as_jd_edwards_posts_them_keep_their_tax_line_and_the_tax_object(tmp_path):
    """The made-up company's G/L lines as JD Edwards posts them, the automatic entries in the pull, loaded whole with
    the AAIs; then refreshes of 1, 3 and 12 new vouchers, their automatic entries with them and the first a tax-account
    line keyed by hand: as on the made-up shape (B-3339), the tax line stays a tax line, the tax object stays, and so
    does the tally of the accounts held back; the automatic entries are left out (B-3400)."""
    raw = jde_exports.pull_rows(jde_company.build(1, "small", 2024), gl_shape=jde_exports.GL_POSTED_AE)
    assert _posted_pull(tmp_path / "whole", raw)["ok"]
    store = Store(tmp_path / "whole.db")
    tax, tally = store.journal_objects()["tax"], chart_cmd.tally_lines(store)
    assert tax == ("2420",) and "never offered" in " ".join(tally), tally
    fields = [name for name, _title in jde_exports.BUILD_SHEET["gl_lines"]]
    doc, account = fields.index("GLDOC"), fields.index("GLANI")
    documents: dict[str, list[list]] = {}
    for row in raw["gl_lines"]:
        documents.setdefault(str(row[doc]), []).append(list(row))
    taxed = [lines for lines in documents.values() if any(".2420" in str(r[account]) for r in lines)]
    for count in (1, 3, 12):
        first = 700000 + count * 100
        new = [[first + n if i == doc else cell for i, cell in enumerate(row)]
               for n, lines in enumerate(taxed[:count]) for row in lines]  # fmt: skip
        folder = tmp_path / f"refresh {count}"
        jde_exports.write_pull(folder, "gl_lines", new, "00210")
        from ap_coder.ops import jde_import

        parts, unknown = jde_import.discover([str(folder)])
        result = jde_import.run(store, parts, unknown=unknown, actor="test")
        assert result["ok"], result
        assert any("automatic entries" in line for line in result["tables"]["journal"]["said"]), result
        assert _kinds_on_2420(store, first, first + 99) == {"tax"}, count
        assert store.journal_objects()["tax"] == tax and chart_cmd.tally_lines(store) == tally, count


def test_once_the_past_coding_is_kept_with_no_tax_object_the_words_name_its_reload_and_the_reload_works(tmp_path):
    """The made-up company's G/L lines as JD Edwards posts them, loaded with no AAIs: no tax object is known, and the
    lines on 2420 are kept as coding. Loading the AAIs afterwards, or the same lines again, changes no line's kind, so
    every place that says so names what does: the pull's words, a journal load's, and the AAIs' load when they name a
    tax object. The G/L lines loaded again with --mode replace after the AAIs do read 2420 as tax (B-3422)."""
    import pandas as pd

    from ap_coder.ops import jde_import, jde_loads

    raw = jde_exports.pull_rows(jde_company.build(1, "small", 2024), gl_shape=jde_exports.GL_POSTED)
    result = _posted_pull(tmp_path / "no aais", raw, keys=("chart", "units", "gl_lines"))
    said = result["tables"]["journal"]["said"]
    assert result["ok"] and journal_cmd.NO_TAX_OBJECT in said and journal_cmd.KEPT_KIND in said, said
    store = Store(tmp_path / "no aais.db")
    assert _learned(store)[1] == {"coding"} and store.journal_objects()["tax"] == ()
    outcome, said = journal_cmd.load(store, (tmp_path / "no aais" / "F0911_00210_P01.csv").read_bytes(), "again.csv",
                                     actor="test")  # fmt: skip
    assert outcome == journal_cmd.SAME_FILE and journal_cmd.KEPT_KIND in said, said
    told = jde_loads.load_table(store, "aai", pd.DataFrame(raw["aai"], columns=_aai_columns()), actor="test")
    assert any(line.startswith(journal_cmd.AAI_KEPT.format(objects="object 2420")[:40]) for line in told), told
    assert "--mode replace" in " ".join(told) and _learned(store)[1] == {"coding"}
    jde_exports.write_pull(tmp_path / "again", "gl_lines", raw["gl_lines"], "00210")
    parts, unknown = jde_import.discover([str(tmp_path / "again")])
    result = jde_import.run(store, parts, unknown=unknown, mode="replace", yes=True, actor="test")
    assert result["ok"] and journal_cmd.KEPT_KIND not in json.dumps(result), result
    assert _learned(store)[1] == {"tax"} and store.journal_objects()["tax"] == ("2420",)
    # (a tax object known and the past coding read with it: the AAIs loaded again say nothing of a reload)
    told = jde_loads.load_table(store, "aai", pd.DataFrame(raw["aai"], columns=_aai_columns()), actor="test")
    assert "--mode replace" not in " ".join(told), told


def _aai_columns():
    return [title for _name, title in jde_exports.BUILD_SHEET["aai"]]


def test_a_load_whose_reader_is_gone_ends_quietly_with_its_own_exit_code(tmp_path, truth):
    """B-3475: the journal is loaded before a word is said; with its reader gone (``| head -1``, a console window
    closed) what it said ended in a BrokenPipeError traceback and exit code 1. It now ends quietly, with the load's own
    code."""
    from tests.ops.test_backup_cmd import _piped

    db = tmp_path / "ap_coder.db"
    code, _, errors = _piped(db, "journal", "import", str(_file(tmp_path, truth)), read=False)
    assert code == 0 and errors == "", (code, errors)
    assert Store(db).journal_voucher_count() == 120
