"""D-267: the chart asked in the database (``core/store/chart_index.IndexedPairs``) answers every question exactly as
the chart held in memory (``core/chart.AccountPairs``) does, never holding it whole; the Account box searches it."""

import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ap_coder.core import chart
from ap_coder.core.chart import AccountPairs, ChartSettings
from ap_coder.core.store import Store, chart_index
from ap_coder.core.store.chart_index import IndexedPairs
from tests import chart_files as cf
from tests.core.test_chart import _chart, _units
from tests.core.test_chart_store import _loaded

SETTINGS = (ChartSettings(), ChartSettings(never_offered=("*.7701", "0731066150.*.*"), postable_codes=("", "M")),
            ChartSettings(skip_words=("annex",), never_offered=("5410",)),
            # The companies in the pilot, and report 9 (D-272): the made-up chart's company 07310 in it, or not.
            ChartSettings(pilot=("07310",)), ChartSettings(pilot=("00999",)), ChartSettings(companies=("00999",)),
            ChartSettings(companies=("07310", "00999")))  # fmt: skip


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    store = Store(tmp_path_factory.mktemp("index") / "ap.db")
    store.import_business_units(_units().rows)
    store.import_chart(_chart().rows)
    return store


@pytest.mark.parametrize("settings", SETTINGS)
def test_the_chart_asked_in_the_database_answers_as_the_chart_in_memory(loaded, settings):
    memory = AccountPairs(_chart().rows, _units().rows, settings)
    indexed = IndexedPairs(loaded, settings)
    units = sorted({r.bu for r in _chart().rows} | {u.code for u in _units().rows} | {"nowhere", " 0731066120"})
    codes = sorted({r.code for r in _chart().rows if r.object} | {"9999", "5410.9999", ""})
    for bu in units:
        for code in codes:
            for ask in ("status", "why_reserved", "offered", "description", "posting_edit"):
                assert getattr(indexed, ask)(bu, code) == getattr(memory, ask)(bu, code), (ask, bu, code)
        for ask in ("accounts_of", "has_business_unit", "has_accounts", "name_of", "company_of"):
            assert getattr(indexed, ask)(bu) == getattr(memory, ask)(bu), (ask, bu)
    for code in codes:
        assert indexed.bus_of(code) == memory.bus_of(code) and indexed.has_code(code) == memory.has_code(code), code
    assert indexed.offered_codes() == memory.offered_codes()
    assert indexed.business_units() == memory.business_units()
    assert (indexed.closed_units(), indexed.skipped_units()) == (memory.closed_units(), memory.skipped_units())
    assert indexed.unlisted_units(5) == memory.unlisted_units(5) == [cf.UNLISTED]
    assert (len(indexed), indexed.tally()) == (len(memory), memory.tally())
    assert indexed.units_of("07310") == memory.units_of("07310")


def test_the_store_asks_the_database_and_the_account_box_searches_it(loaded):
    pairs = loaded.account_pairs()
    assert isinstance(pairs, IndexedPairs)
    found = pairs.search("5410")
    assert found and all(row[0].split(".")[1] == "5410" for row in found)
    assert [row[0] for row in pairs.search("coffee")] == [f"{cf.HOME}.5410.2210"]
    assert pairs.search(f"{cf.HOME} stationery") == [[f"{cf.HOME}.5410", "Stationery and Paper",
                                                       "Head Office General"]]  # fmt: skip
    assert pairs.search("") == [] and pairs.search(f"{cf.CLOSED} 5410") == []  # (a closed unit's: never offered)
    assert pairs.search("5410", units=frozenset({cf.OTHER})) == [[f"{cf.OTHER}.5410", "Stationery and Paper",
                                                                   pairs.name_of(cf.OTHER)]]  # fmt: skip


def test_the_business_units_of_a_code_are_read_once_until_the_chart_changes(tmp_path, monkeypatch):
    """B-4254: where a GL code is offered was read and checked, business unit by business unit (1,000 of them), again
    for each account proposed on each line of each invoice. It is kept as each account asked is, with the reference
    data: another chart, a business unit closed or another setting gives another answer at once."""
    store = Store(tmp_path / "ap.db")
    store.import_business_units(_units().rows)
    store.import_chart(_chart().rows)
    pairs, asked, reader = store.account_pairs(), [], IndexedPairs._reader
    monkeypatch.setattr(IndexedPairs, "_reader", lambda self: asked.append(1) or reader(self))
    on = pairs.bus_of("5410")
    assert len(on) > 1 and asked
    asked.clear()
    assert pairs.bus_of("5410") == pairs.bus_of(" 5410 ") == on and not asked
    assert pairs.bus_of("9999") == () and asked  # (another code: asked)

    store.import_business_units([replace(u, status="N") if u.code == on[0] else u for u in _units().rows])
    assert store.account_pairs().bus_of("5410") == on[1:]
    store.save_chart_settings(ChartSettings(never_offered=("5410",)))
    assert store.account_pairs().bus_of("5410") == ()
    store.save_chart_settings(ChartSettings())
    store.import_chart([r for r in _chart().rows if r.bu != on[1]])
    assert on[1] not in store.account_pairs().bus_of("5410")


def test_the_business_units_of_a_code_read_inside_a_write_are_its_own_and_never_kept(loaded):
    """B-4257: inside a write under way, a code's business units are read as that write leaves them, and what it reads
    is never kept: undone, the shared chart would go on answering what was never saved."""
    pairs = loaded.account_pairs()
    first, second = sorted(code for code in pairs.offered_codes() if pairs.bus_of(code))[:2]
    pairs = IndexedPairs(loaded, pairs.settings)
    on = {first: pairs.bus_of(first)}  # (kept before the write; the second is first asked inside it)
    with pytest.raises(ZeroDivisionError), loaded.session(), loaded._conn() as conn:
        conn.execute("DELETE FROM chart_accounts WHERE object != ''")
        assert pairs.bus_of(first) == pairs.bus_of(second) == ()
        raise ZeroDivisionError
    assert pairs.bus_of(first) == on[first] and pairs.bus_of(second) == IndexedPairs(loaded).bus_of(second) != ()


def test_the_business_units_of_codes_kept_stay_within_their_bound(loaded, monkeypatch):
    pairs = IndexedPairs(loaded)
    codes = sorted(pairs.offered_codes())
    monkeypatch.setattr(chart_index, "UNITS_KEPT", 5)
    first = [pairs.bus_of(code) for code in codes]
    assert 0 < sum(len(on) + 1 for on in pairs._on.values()) <= 5 and codes[-1] in pairs._on
    assert [pairs.bus_of(code) for code in codes] == first


@pytest.mark.parametrize("settings", SETTINGS)
def test_the_two_lists_are_worked_out_by_sqlite_as_from_the_rows(loaded, settings):
    from ap_coder.core import chart
    from ap_coder.core.store.chart import _lists

    with loaded._conn() as conn:
        assert _lists(conn, settings) == chart.account_lists(_chart().rows, _units().rows, settings)


def test_a_search_finds_the_accounts_offered_past_a_thousand_that_are_not(tmp_path):
    """B-2652: the Account box's search read the first 1,000 accounts matching the words (50 x 20) and kept those
    offered: a group's chart is half accounts AP does not post to (titles, budget, inactive), so a word they share
    found nothing offered past them. What may be posted to is asked of SQLite with the words."""
    from ap_coder.core.chart import ChartRow

    store = Store(tmp_path / "ap.db")
    titles = [ChartRow(f"1{n:05d}", "5110", "", "Widget costs", 5, "N") for n in range(1100)]
    store.import_chart([*titles, ChartRow("200000", "5110", "", "Widget costs", 6, "")])
    assert [row[0] for row in store.account_pairs().search("widget")] == ["200000.5110"]


HELD = {  # 1,100 jobs whose account 5110.9 is held back, each way (their units, the setting), then one open job
    "closed": ({"status": "N"}, {}),
    "named to be skipped": ({"name": "Job DO NOT USE"}, {"skip_words": ("do not use",)}),
    "never offered": ({}, {"never_offered": ("1*.5110.*",)}),
    "a control object": ({}, {"control": (("5110.9", "trade payable"),)}),
    "not in the pilot": ({"company": "00100"}, {"pilot": ("00200",)}),
    "not in report 9": ({"company": "00100"}, {"companies": ("00200",)}),
    "not in the business units report": ({"listed": False}, {}),
}


@pytest.mark.parametrize("held", HELD)
def test_a_search_finds_the_open_accounts_past_a_thousand_held_back(tmp_path, held):
    """B-2741: past B-2652, the search still read the first 1,000 accounts that may be posted to and dropped those of
    a closed business unit, one named to be skipped, one not in the business units report, a company held back or an
    account never offered: old jobs (low numbers) closed, a cost code or a word found nothing on the open jobs. Every
    rule is asked of SQLite with the words."""
    from ap_coder.core.chart import BuRow, ChartRow

    unit, settings = HELD[held]
    rows = []
    units = [BuRow("200000", "Job open Calgary", "00200", "JB", "")]
    for n in range(1100):
        bu = f"1{n:05d}"
        rows += [ChartRow(bu, "", "", unit.get("name", f"Job {n} Calgary"), 3, "", "", "00100"),
                 ChartRow(bu, "5110", "9", "Widget labour", 8, "", "", unit.get("company", "00200"))]  # fmt: skip
        if unit.get("listed", True):
            units.append(BuRow(bu, unit.get("name", f"Job {n} Calgary"), unit.get("company", "00200"), "JB",
                               unit.get("status", "")))  # fmt: skip
    rows += [ChartRow("200000", "", "", "Job open Calgary", 3, "", "", "00200"),
             ChartRow("200000", "5110", "", "Widget labour", 7, "", "", "00200")]  # fmt: skip
    store = Store(tmp_path / "ap.db")
    store.import_business_units(units)
    store.import_chart(rows)
    pairs = IndexedPairs(store, ChartSettings(**settings))
    assert pairs.status("200000", "5110") == chart.OK and pairs.status("100005", "5110.9") != chart.OK
    for typed in ("widget", "5110", "labour", "calgary", "5110 calgary"):
        assert [row[0] for row in pairs.search(typed)] == ["200000.5110"], typed
    assert [row[0] for row in pairs.search("5110", units=frozenset({"100003", "200000"}))] == ["200000.5110"]


def test_a_search_by_a_business_units_name_finds_one_companys_past_500_of_the_group(tmp_path):
    """B-2742: a word of a business unit's name was looked for in the first 500 business units of the whole group
    named so, before one company's or the pilot's were kept: a common word ("yard") found none of a company whose
    business units sort after the others'."""
    from ap_coder.core.chart import BuRow, ChartRow

    units = [BuRow(f"{100000 + n}", f"Calgary yard {n}", "00100", "JB", "") for n in range(600)]
    units += [BuRow(f"{200000 + n}", f"Calgary yard {n}", "00200", "JB", "") for n in range(30)]
    store = Store(tmp_path / "ap.db")
    store.import_business_units(units)
    store.import_chart([ChartRow(u.code, "5100", "", "Fuel", 7, "", "", u.company) for u in units])
    pairs = store.account_pairs()
    for typed in ("calgary", "yard", "calgary 5100"):
        assert len(pairs.search(typed, pairs.units_of("00200"))) == 30, typed
        assert len(IndexedPairs(store, ChartSettings(pilot=("00200",))).search(typed)) == 30, typed


def _accented(tmp_path):
    """A business unit and two accounts named in French, with their accents."""
    from ap_coder.core.chart import BuRow, ChartRow

    store = Store(tmp_path / "ap.db")
    store.import_business_units([BuRow("100200", "Bureau de Québec", "00100", "JB", "")])
    store.import_chart([ChartRow("100200", "6420", "", "Entretien électrique", 7, "", "", "00100"),
                        ChartRow("100200", "6430", "", "Électricité", 7, "", "", "00100")])  # fmt: skip
    return store.account_pairs()


def test_a_search_ignores_accents_and_the_case_of_any_letter(tmp_path):
    """B-3812: the Account box's search of a chart searched as typed compared A to Z alone without their case:
    "electrique" or "électricité" found nothing of "Entretien électrique" or "Électricité", "quebec" nothing on the
    business unit "Bureau de Québec", as the same box's search in the browser (a small chart) does."""
    pairs = _accented(tmp_path)
    assert isinstance(pairs, IndexedPairs)
    for typed in ("electrique", "ÉLECTRIQUE", "entretien électrique"):
        assert [row[0] for row in pairs.search(typed)] == ["100200.6420"], typed
    for typed in ("électricité", "ELECTRICITE", "Électricité"):
        assert [row[0] for row in pairs.search(typed)] == ["100200.6430"], typed
    for typed in ("quebec", "QUÉBEC", "québec élec"):
        assert [row[0] for row in pairs.search(typed)] == ["100200.6420", "100200.6430"], typed
    assert [row[0] for row in pairs.search("quebec 6430")] == ["100200.6430"]
    assert pairs.search("montreal") == []


def test_a_search_word_of_nothing_but_accent_marks_is_left_out(tmp_path):
    """B-3812: a word of accent marks alone folds to nothing: it is left out, as a space is (B-2555), not looked for."""
    pairs = _accented(tmp_path)
    assert [row[0] for row in pairs.search("entretien \u0301")] == ["100200.6420"]
    assert [row[0] for row in pairs.search("\u00a8 entretien")] == ["100200.6420"]
    assert pairs.search("\u0301") == [] and pairs.search("\u00a8 \u0301") == []


def test_a_search_word_that_folds_to_digits_is_still_looked_for_in_the_description(tmp_path):
    """B-3821: past B-3812 a word was taken for an account's code by its folded letters, "\u00bd" folding to "1\u20442":
    "\u00bd" was looked for at the start of the business unit, object and subsidiary and found nothing of "Tuyau
    \u00bd pouce", which it found before."""
    from ap_coder.core.chart import BuRow, ChartRow

    store = Store(tmp_path / "ap.db")
    store.import_business_units([BuRow("100200", "Bureau de Qu\u00e9bec", "00100", "JB", "")])
    store.import_chart([ChartRow("100200", "6440", "", "Tuyau \u00bd pouce", 7, "", "", "00100"),
                        ChartRow("100200", "6450", "", "Tuyau 1 pouce", 7, "", "", "00100")])  # fmt: skip
    pairs = store.account_pairs()
    assert isinstance(pairs, IndexedPairs)
    for typed in ("\u00bd", "tuyau \u00bd", "\u00bd POUCE", "quebec \u00bd"):
        assert [row[0] for row in pairs.search(typed)] == ["100200.6440"], typed
    assert [row[0] for row in pairs.search("6440 \u00bd")] == ["100200.6440"]


def test_a_search_folds_the_business_units_names_once_not_for_each_word_typed(tmp_path, monkeypatch):
    """B-3850: past B-3812 each word typed folded every business unit's name again (``fold_text``), at each
    keystroke: on a made-up chart of 30,000 business units named in French, six words took 1.3 s (0.16 s before
    B-3812). The names are folded once, kept with the rest read once of the business units."""
    from ap_coder.core.chart import BuRow, ChartRow
    from ap_coder.core.store import chart_index

    store = Store(tmp_path / "ap.db")
    units = [BuRow(f"{100200 + i}", f"Chantier L\u00e9vis {i}", "00100", "JB", "") for i in range(40)]
    store.import_business_units(units)
    store.import_chart([ChartRow(u.code, "6420", "", "Entretien \u00e9lectrique", 7, "", "", "00100") for u in units])
    pairs = store.account_pairs()
    assert isinstance(pairs, IndexedPairs)
    names = {u.name for u in units}
    folded: list[str] = []

    def counted(value):
        if value in names:
            folded.append(value)
        return real(value)

    real = chart_index.fold_text
    monkeypatch.setattr(chart_index, "fold_text", counted)
    for typed in ("chantier levis electrique", "l\u00e9vis 1002 entretien", "levis"):
        assert pairs.search(typed, most=1000), typed
    assert [row[0] for row in pairs.search("levis 100212 entretien")] == ["100212.6420"]
    assert len(folded) <= len(names), f"{len(folded)} names folded for {len(names)} business units"


def test_a_search_folds_a_description_once_not_on_each_business_unit_that_has_it(tmp_path, monkeypatch):
    """B-3874: past B-3812 a search that finds nothing folded every description with an accent, one on each business
    unit: ten times the time on a made-up chart of 100,000 accounts named in French. Each is folded once."""
    from ap_coder.core.chart import BuRow, ChartRow
    from ap_coder.core.store import _base

    store = Store(tmp_path / "ap.db")
    units = [BuRow(f"{100200 + i}", f"Yard {i}", "00100", "JB", "") for i in range(40)]
    store.import_business_units(units)
    store.import_chart([ChartRow(u.code, "6420", "", "Remblai \u00e9tanche", 7, "", "", "00100") for u in units])
    pairs = store.account_pairs()
    assert isinstance(pairs, IndexedPairs)
    folded: list[str] = []

    def counted(form, text):
        folded.append(text)
        return unicodedata.normalize(form, text)

    monkeypatch.setattr(_base, "unicodedata", SimpleNamespace(normalize=counted, combining=unicodedata.combining))
    assert pairs.search("zzzz") == []
    assert len(pairs.search("etanche", most=1000)) == 40
    assert folded == ["Remblai \u00e9tanche"]


def test_a_business_units_report_with_its_companies_unpadded_gives_each_companys_units(tmp_path):
    """B-2743: report 2 saved through Excel reads its Co as 100, kept so; the business units of company 00100 were
    asked by the stored company as it is, so none was found and the Account box searched every company's."""
    from ap_coder.core.chart import BuRow, ChartRow

    units = [BuRow("1001", "Tower A", "100", "JB", ""), BuRow("2001", "Bridge B", "200", "JB", "")]
    store = Store(tmp_path / "ap.db")
    store.import_business_units(units)
    store.import_chart([ChartRow("1001", "5410", "", "Tools", 7, "", "", "00100"),
                        ChartRow("2001", "5410", "", "Tools", 7, "", "", "00200")])  # fmt: skip
    pairs = store.account_pairs()
    assert isinstance(pairs, IndexedPairs) and pairs.company_of("1001") == "00100"
    assert pairs.units_of("00100") == pairs.units_of("100") == frozenset({"1001"})
    assert pairs.units_of("00100") == AccountPairs([], units).units_of("00100")
    assert [row[0] for row in pairs.search("5410", pairs.units_of("00100"))] == ["1001.5410"]


def _opened(monkeypatch) -> list[sqlite3.Connection]:
    """Every connection a Store opens from now on."""
    made: list[sqlite3.Connection] = []
    real = Store._open

    def recorded(self, *args, **kwargs):
        made.append(real(self, *args, **kwargs))
        return made[-1]

    monkeypatch.setattr(Store, "_open", recorded)
    return made


def _closed(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError as exc:
        return "closed" in str(exc)  # (not "created in a thread": one of another thread's, still open)
    return False


@contextmanager
def _asked_on_another_thread(pairs):
    """``pairs`` asked on a thread of its own, which stays alive (as a web worker's does) until the block ends."""
    asked, done = threading.Event(), threading.Event()

    def ask() -> None:
        len(pairs)  # (asked of the database every time)
        asked.set()
        done.wait(10)

    worker = threading.Thread(target=ask)
    worker.start()
    assert asked.wait(10)
    try:
        yield
    finally:
        done.set()
        worker.join()


def test_a_closed_chart_holds_no_connection_open_on_any_thread(loaded, monkeypatch):
    """Windows refuses to remove or replace a database file a connection holds (the benchmark's temporary folder:
    WinError 32): ``close`` closes the connection each thread opened, one asking now once its question is answered,
    and a question asked after opens one again."""
    made = _opened(monkeypatch)
    pairs = IndexedPairs(loaded)
    assert pairs.status(cf.HOME, "5410") == chart.OK
    with _asked_on_another_thread(pairs):
        assert len(made) == 2 and not any(_closed(c) for c in made)
        pairs.close()
        assert all(_closed(c) for c in made)
    assert len(pairs) > 0 and len(made) == 3  # (opened again)
    with pairs._reader() as conn:
        pairs.close()
        assert conn.execute("SELECT 1").fetchone()[0] == 1  # (the question under way is answered)
    assert _closed(conn) and all(_closed(c) for c in made)


def test_reference_data_built_again_closes_the_old_charts_connections(store, monkeypatch):
    _loaded(store)
    made = _opened(monkeypatch)
    pairs = store.reference_data().pairs
    assert pairs.status(cf.HOME, "5410.7701") == chart.OK
    with _asked_on_another_thread(pairs):
        asked = [c for c in made if not _closed(c)]
        assert len(asked) == 2
        store.set_setting("never_offered", "*.7701")
        again = store.reference_data().pairs
        assert again is not pairs and again.status(cf.HOME, "5410.7701") == chart.RESERVED
        assert all(_closed(c) for c in asked)


def test_a_restore_closes_the_charts_connections_asked_on_two_threads(store, monkeypatch):
    _loaded(store)
    before = store.account_pairs().status(cf.UNLISTED, "5470")
    backup = store.backup_now("manual")
    store.import_chart(_chart([r for r in cf.CHART if r[0] != cf.UNLISTED]).rows)
    made = _opened(monkeypatch)
    pairs = store.account_pairs()
    assert pairs.status(cf.UNLISTED, "5470") == chart.NOT_IN_CHART
    with _asked_on_another_thread(pairs):
        asked = [c for c in made if not _closed(c)]
        assert len(asked) == 2
        store.restore_from(backup)
        assert all(_closed(c) for c in asked)
    assert store.account_pairs().status(cf.UNLISTED, "5470") == before != chart.NOT_IN_CHART


def test_the_codes_and_units_offered_are_kept_for_the_next_process_until_the_chart_or_its_settings_change(
    tmp_path, monkeypatch
):
    """What every check asks of the whole chart, the GL codes and the business units offered (a scan of a large
    group's 1,000,000 rows: 4 s at a process's first invoice), is kept in the database under the chart's mark and
    its settings: the next process reads it back. A chart loaded since, or other settings, work it out again
    (B-3306)."""
    store = Store(tmp_path / "ap.db")
    store.import_business_units(_units().rows)
    store.import_chart(_chart().rows)
    settings = ChartSettings(skip_words=("annex",))
    first = IndexedPairs(store, settings)
    offered = (first.offered_codes(), first.business_units())
    worked: list[int] = []
    read = IndexedPairs._offered_read

    def counted(self):
        worked.append(1)
        return read(self)

    monkeypatch.setattr(IndexedPairs, "_offered_read", counted)
    again = IndexedPairs(store, settings)
    assert (again.offered_codes(), again.business_units()) == offered and not worked
    other = IndexedPairs(store, ChartSettings())
    assert other.offered_codes() == AccountPairs(_chart().rows, _units().rows, ChartSettings()).offered_codes()
    assert len(worked) == 1
    rows = [r for r in _chart().rows if r.object != "5410"]
    store.import_chart(rows)
    after = IndexedPairs(store, settings)
    assert after.business_units() == AccountPairs(rows, _units().rows, settings).business_units()
    assert after.offered_codes() == AccountPairs(rows, _units().rows, settings).offered_codes() != offered[0]
    assert len(worked) == 2
