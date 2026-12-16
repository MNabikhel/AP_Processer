import contextlib
import functools
import json
import math
import os
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ap_coder.core.config import Settings
from ap_coder.core.reference_data import load_reference_data

# --- SQLite without disk syncs, in the test process only ---------------------------------------------------------

_sqlite_connect = sqlite3.connect


def _connect_without_syncing(*args, **kwargs):
    """Every SQLite connection the tests open skips the disk sync (``PRAGMA synchronous=OFF``). No test can see what a
    power cut would keep, and the syncs were half of the Windows run: a new database makes 53, the demo 215, the suite
    about 236,000 (strace), several milliseconds each on Windows. Processes a test starts (``python -m ap_coder
    serve``) sync as the app always does."""
    conn = _sqlite_connect(*args, **kwargs)
    try:
        conn.execute("PRAGMA synchronous=OFF")
    except sqlite3.DatabaseError:
        pass  # a damaged file: the app's own first query says so, as it would have
    return conn


sqlite3.connect = _connect_without_syncing

# --- Windows' clock before Python 3.13, on any computer: AP_TEST_OLD_WINDOWS_CLOCK=1 --------------------------------

OLD_WINDOWS_CLOCK = os.environ.get("AP_TEST_OLD_WINDOWS_CLOCK") == "1"
_precise_time = time.time


def _old_windows_time() -> float:
    """``time.time()`` as Windows gives it before Python 3.13: in steps of 1/64 s (15.625 ms), so a file written just
    now has a time a few milliseconds after it (B-2997, found only on CI's Windows 3.12). Files' own times stay
    precise, and so does ``time.time_ns()``: tests stamp a file "now" with it, as precise as a file system's own."""
    return math.floor(_precise_time() * 64) / 64


if OLD_WINDOWS_CLOCK:  # for the whole run, in the test process only (as the SQLite syncs above)
    time.time = _old_windows_time


OLD_CLOCK_SAID = "clock: time.time() in steps of 1/64 s, as on Windows before Python 3.13 (AP_TEST_OLD_WINDOWS_CLOCK=1)"


def pytest_report_header(config):
    return OLD_CLOCK_SAID if OLD_WINDOWS_CLOCK else None


def pytest_terminal_summary(terminalreporter):
    if OLD_WINDOWS_CLOCK and terminalreporter.verbosity < 0:  # (-q shows no header: said at the end instead)
        terminalreporter.write_line(OLD_CLOCK_SAID)


def _import_the_pages() -> None:
    """Every page module, imported once before any test (B-581). ``create_app`` imports them the first time it runs;
    inside a test whose ``me`` fixture had patched ``web.core.reviewer``, ``from ap_coder.web.core import reviewer``
    would copy the patched one into the page for the rest of the run."""
    import importlib

    from ap_coder.web.pages import MORE_MODULES, PAGES

    for name in {*(p.module for p in PAGES), *MORE_MODULES}:
        importlib.import_module(f"ap_coder.web.pages.{name}")


_import_the_pages()

ROOT = Path(__file__).resolve().parent.parent
# The tests live in folders (D-116): a test file directly in tests/ is an older version's, left when a newer GitHub
# ZIP was unzipped over it (only the offline bundle prunes what it no longer ships), never run (B-1411).
collect_ignore_glob = ["test_*.py"]
_SLOW = {
    line.strip()
    for line in (Path(__file__).parent / "slow_tests.txt").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.startswith("#")
}


def pytest_addoption(parser):
    parser.addoption("--shard", default="", metavar="K/N", help="run only the K-th of N groups of test files (CI)")


def pytest_collection_modifyitems(config, items):
    """The slow tests (a browser, or measured slow: tests/slow_tests.txt) are marked ``slow``: the default run
    leaves them out (pyproject.toml), ``python -m pytest -m ""`` and CI run everything. ``--shard K/N`` keeps the
    K-th of N groups of whole test files (see :func:`_shard`)."""
    for item in items:
        base = item.nodeid.split("[", 1)[0]
        if base in _SLOW or "in_a_browser" in item.name:
            item.add_marker(pytest.mark.slow)
    if config.getoption("shard"):
        fast = "not slow" in (config.getoption("markexpr") or "")  # the fast tier: its parts weigh no slow test
        keep = _shard(items, config.getoption("shard"), fast, tuple(config.getoption("deselect") or ()))
        config.hook.pytest_deselected(items=[item for item in items if item not in keep])
        items[:] = [item for item in items if item in keep]


def _shard(items, spec: str, fast: bool = False, left_out: tuple[str, ...] = ()) -> set:
    """CI splits each run over parallel jobs: whole files (their fixtures set up once) go to N groups of about equal
    time, the heaviest first into the lightest group. A file's time is the one measured in tests/test_times.json for
    the tests this run runs (all of them, or with ``fast`` those not slow; on Windows tests/test_times_windows.json's
    first: CI measures both every night, ``python -m tests.times pull`` brings them in), else its slow tests at
    ``SLOW_SECONDS`` each plus the rest at ``FAST_SECONDS``. Tests the run leaves out (``fast``: the slow ones;
    ``left_out``: --deselect's) weigh nothing. Rough, but every test lands in exactly one group."""
    k, n = (int(part) for part in spec.split("/"))
    if not 1 <= k <= n:
        raise pytest.UsageError(f"--shard {spec}: K must be 1 to N")
    weight: dict[str, float] = {}
    for item in items:
        path = item.nodeid.split("::", 1)[0]
        slow = item.get_closest_marker("slow") is not None
        run = not (fast and slow) and not (left_out and item.nodeid.startswith(left_out))
        weight[path] = weight.get(path, 0.0) + (SLOW_SECONDS if slow else FAST_SECONDS) * run
    weight.update({path: _TIMES[path][fast] for path in weight if path in _TIMES and weight[path]})
    groups = [0.0] * n
    mine = set()
    for path in sorted(weight, key=lambda p: (-weight[p], p)):
        group = groups.index(min(groups))
        groups[group] += weight[path]
        if group == k - 1:
            mine.add(path)
    return {item for item in items if item.nodeid.split("::", 1)[0] in mine}


SLOW_SECONDS, FAST_SECONDS = 2.0, 0.05  # rough per-test times for _shard (tests/slow_tests.txt: over 0.5 s)
_TIMES_FILE = Path(__file__).parent / "test_times.json"
_WINDOWS_TIMES_FILE = Path(__file__).parent / "test_times_windows.json"


def _times_for(platform: str) -> dict[str, list[float]]:
    """The files' times _shard weighs them by: Ubuntu's (tests/test_times.json), on Windows its own over them
    (tests/test_times_windows.json: two to three times as long, the scans read there, D-339); CI measures both."""
    found: dict[str, list[float]] = {}
    for file in (_TIMES_FILE, *([_WINDOWS_TIMES_FILE] if platform == "win32" else [])):
        found.update(json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {})
    return found


_TIMES = _times_for(sys.platform)


def next_second() -> None:
    """Until the clock's second changes: the events' times are to the second, so what a test does next is in a later
    second than what it did before (B-970: a change in the invoice's own second counts as in force when it came in).
    Half a second on average, where a fixed sleep took 1.1."""
    start = int(time.time())
    while int(time.time()) == start:
        time.sleep(0.01)


def until(condition, seconds: float = 10.0) -> bool:
    """Whether ``condition()`` comes true within ``seconds``: a test waiting for another thread or process to get
    somewhere waits for that, not a fixed time (too short on a busy machine, too long on a quick one). (For a page in a
    browser: ``tests/browser.py``'s ``wait_until``.)"""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


DATA = ROOT / "data"
SAMPLES = ROOT / "samples"
SAMPLE_STEM = "northwind_ON_HST_NW-2026-0912"


def _isolate(monkeypatch, folder: Path) -> None:
    monkeypatch.setenv("AP_PRIVATE_DIR", str(folder / "private"))
    monkeypatch.setenv("AP_USER_SETTINGS", str(folder / "user_settings.json"))  # not the real ~/.ap_coder
    monkeypatch.delenv("AP_ALLOW_INTERNET", raising=False)  # the offline default, even in an online CI job
    monkeypatch.delenv("AP_LAUNCH_LOCK_HELD", raising=False)
    monkeypatch.setenv("AP_UPDATE_CHECK", "0")  # no launcher asks GitHub for a release (tests/launcher/test_releases)


def _clear_reading_memory() -> None:
    from ap_coder.capture import layout, table_finder
    from ap_coder.core import store

    table_finder._found.clear()
    layout._pruned.clear()
    layout._PICTURES.clear()
    store._FEEDBACK.clear()
    store._base._VENDOR_LESSONS.clear()
    store._base._PAST_MEMORY.clear()


def _no_local_model(monkeypatch) -> None:
    from ap_coder.ai import local_llm

    def refused(url, api_key, timeout):
        raise ConnectionRefusedError(f"no local model in tests ({url})")

    monkeypatch.setattr(local_llm, "_fetch_json", refused)
    local_llm.forget_status()
    local_llm._mode_by_model.clear()


@pytest.fixture(autouse=True)
def isolated_private_dir(monkeypatch, tmp_path):
    """Never let a test touch the real private/ folder (database, invoices, outputs), nor leave a variable behind for
    the tests after it: a .env file read (``Settings.from_env``) writes os.environ (B-1410)."""
    before = dict(os.environ)
    _isolate(monkeypatch, tmp_path)
    yield
    for name in set(os.environ) - set(before):
        del os.environ[name]
    for name, value in before.items():
        if os.environ.get(name) != value:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def backups_need_no_spare_room():
    """A backup starts only when the copy and 512 MB more fit on the disk (B-1670): a test's backup of a small
    database must not fail because the computer running the tests is short of room. The test of that rule sets it.
    A patch of its own, which a test's ``monkeypatch.undo()`` leaves in place."""
    from ap_coder.core.store import backups

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backups, "BACKUP_RESERVE", 0)
        yield


@pytest.fixture(autouse=True)
def fresh_reading_memory():
    """The tables found per file and the learning memory are remembered for the life of the process: each test
    starts with none."""
    from ap_coder.capture import table_finder
    from ap_coder.core import store

    _clear_reading_memory()
    yield
    table_finder._found.clear()
    store._FEEDBACK.clear()
    store._base._VENDOR_LESSONS.clear()
    store._base._PAST_MEMORY.clear()


@pytest.fixture(autouse=True)
def no_dashboard_page_reader(monkeypatch):
    """The dashboard's own page-reader thread runs for the life of the process: started by a test that opens the
    dashboard, it would run on in later tests and act on their fakes (a self-test counted twice). Tests that need a
    reader thread start their own BackgroundReader and stop it."""
    from ap_coder.ai import page_worker

    monkeypatch.setattr(page_worker, "start_background", lambda *args, **kwargs: None)
    from ap_coder.ai import azure_check  # the Azure check's thread likewise (it is off unless a test turns it on)

    monkeypatch.setattr(azure_check, "start_background", lambda *args, **kwargs: None)


BACKUP_LEFT_WAIT = 30.0  # seconds: a slow runner's backup of a test's small database is done well within it


@pytest.fixture(autouse=True)
def no_backup_left_running():
    """A dashboard a test opens (its start: TestClient's ``with``, ``tests/browser.py`` ``served``) makes its own
    backup as it starts, on a thread that outlives the test (``web/app.py`` ``DailyBackup``). The whole process has
    one backup lock (``backup_files.exclusive``): a later test's backup or restore was refused (Busy) while it ran
    (B-3155). Each test ends once every such backup is done, and fails if one is not within ``BACKUP_LEFT_WAIT``."""
    import threading

    yield
    left = [t for t in threading.enumerate() if t.name == "ap-coder-daily-backup" and t.is_alive()]
    ends = time.monotonic() + BACKUP_LEFT_WAIT
    for thread in left:
        thread.join(max(0.0, ends - time.monotonic()))
    assert not [t for t in left if t.is_alive()], "a backup the test's dashboard started was still being made"


def stop_later_looks() -> int:
    """Each look the laptop's import job left for later (``web/pages/process.py`` ``_clear_later``: a timer of 181 s
    that clears the problems log's ``import_queue``) stopped: how many were. Else it would open its test's database
    in whichever test that worker runs then, and count as a connection where a test counts them."""
    import threading

    left = [t for t in threading.enumerate() if t.name == "ap-coder-clear-later" and isinstance(t, threading.Timer)]
    left = [t for t in left if not t.finished.is_set()]
    for timer in left:
        timer.cancel()
    return len(left)


@pytest.fixture(autouse=True)
def no_later_look_left():
    """Every test ends with no look of the import job left for later running (``stop_later_looks``)."""
    yield
    stop_later_looks()


@pytest.fixture(autouse=True)
def no_system_log(monkeypatch):
    """Never write to this computer's Event Log or syslog (server mode tells it of failures, D-187): what would be
    told is in ``told`` (kind, text, warning) instead, and each test starts with nothing told yet."""
    from ap_coder.ops import health, system_log

    told: list[tuple[int, str, bool]] = []
    monkeypatch.setattr(system_log, "_send", lambda kind, text, warning: told.append((kind, text, warning)))
    system_log.forget()
    health.forget()
    yield told
    system_log.forget()


@pytest.fixture(autouse=True)
def no_local_model(monkeypatch):
    """Never ask a real LM Studio on this computer: every test sees no local model unless it starts a fake one
    (tests/ai/test_local_llm.py restores the real fetch for that)."""
    from ap_coder.ai import local_llm

    _no_local_model(monkeypatch)
    yield
    local_llm.forget_status()


@pytest.fixture(autouse=True)
def cheap_password_hashes(monkeypatch):
    """Passwords are hashed at scrypt's cost 2**4 in the test process, not the app's 2**14 (about 35 ms a hash, over
    1,300 hashes a run): a hash is checked at the cost written in it, so signing in works the same. Processes a test
    starts (``python -m ap_coder serve``) hash at the app's cost; tests/core/test_users.py checks that cost."""
    from ap_coder.core.store import users

    monkeypatch.setattr(users, "SCRYPT_N", 2**4)


@pytest.fixture
def store(tmp_path):
    """A new database in the test's own data folder (a test file may define a ``store`` of its own)."""
    from ap_coder.core.store import Store

    return Store(tmp_path / "private" / "ap_coder.db")


@pytest.fixture
def client(store):
    """The dashboard on ``store``, as this computer's browser opens it (``tests/webclient.py``, ``client_for``)."""
    from tests.webclient import client_for

    return client_for(store)


# --- Databases made once per run, copied for each test -----------------------------------------------------------
# Loading the demo reads, codes and captures ten PDFs (1.5 s, several on Windows); the sample setup imports four
# lists. Each is made once per run here and copied for a test (a few milliseconds): every test still has a database
# of its own.


@contextlib.contextmanager
def isolated(folder: Path):
    """What every test runs in (the autouse fixtures above), for work done outside a test: the run's database
    templates, a module's own. Made under no test's patches and none of its leftovers (B-581)."""
    from ap_coder.ai import local_llm

    with pytest.MonkeyPatch.context() as mp:
        _isolate(mp, folder)
        _no_local_model(mp)
        _clear_reading_memory()
        try:
            yield mp
        finally:
            _clear_reading_memory()
            local_llm.forget_status()


def _template(tmp_path_factory, name: str, *steps) -> Path:
    from ap_coder.core.store import Store

    folder = tmp_path_factory.mktemp(f"template-{name}")
    with isolated(folder):
        store = Store(folder / "private" / "ap_coder.db")
        for step in steps:
            step(store)
    return store.path


def _sample_setup(store) -> None:
    from ap_coder.core.store import load_sample_setup

    load_sample_setup(store)


def _sample_cost_centers(store) -> None:
    from ap_coder.core.store import load_sample_cost_centers

    load_sample_cost_centers(store)


def _demo(store) -> None:
    from ap_coder.ops.demo import load_demo

    load_demo(store, Settings())


@pytest.fixture(scope="session")
def demo_template(tmp_path_factory) -> Path:
    """A database with the demo loaded (``load_demo`` on a new one)."""
    return _template(tmp_path_factory, "demo", _demo)


@pytest.fixture(scope="session")
def setup_demo_template(tmp_path_factory) -> Path:
    """A database with the sample setup (``load_sample_setup``), then the demo."""
    return _template(tmp_path_factory, "setup-demo", _sample_setup, _demo)


@pytest.fixture(scope="session")
def cost_centers_demo_template(tmp_path_factory) -> Path:
    """A database with the sample cost centers (``load_sample_cost_centers``; the demo has none: D-53), then the
    demo."""
    return _template(tmp_path_factory, "cost-centers-demo", _sample_cost_centers, _demo)


@pytest.fixture(scope="session")
def chart_company_template(tmp_path_factory) -> SimpleNamespace:
    """A made-up company that codes each line to a JD Edwards account string (``ops.demo.load_company`` on a new
    database, with no chat model): its chart of accounts, business units, supplier master, last year's journal and
    voucher list imported, JD Edwards set the way a department that types its vouchers keys them, and seven invoices
    read into the review queue by the pipeline. ``path``: the database; ``truth``: the company's books
    (``bench.jde_company.Truth``); ``invoices``: {name: (the invoice with what AP should key, its id)}, the names
    ``bench.jde_invoices.NAMED``; ``folder``: the exports and the invoices as files."""
    made: dict = {}

    def load(store) -> None:
        from ap_coder.ops.demo import load_company
        from tests.webclient import web_settings

        made.update(load_company(store, web_settings()))

    path = _template(tmp_path_factory, "chart-company", load)
    return SimpleNamespace(path=path, folder=path.parent / "demo_company", truth=made["truth"],
                           invoices=made["invoices"])  # fmt: skip


@pytest.fixture
def chart_company(chart_company_template, tmp_path) -> SimpleNamespace:
    """The made-up company in a database of the test's own (a copy of ``chart_company_template``, with its ``truth``,
    ``invoices`` and ``folder``): ``store``."""
    store = copy_database(chart_company_template.path, tmp_path / "private" / "ap_coder.db")
    return SimpleNamespace(**{**vars(chart_company_template), "store": store})


@pytest.fixture
def chart_company_client(chart_company):
    """The dashboard on the made-up company's database (``chart_company.store``), as this computer's browser opens
    it."""
    from tests.webclient import client_for

    return client_for(chart_company.store)


@pytest.fixture
def demo_db(demo_template):
    """The demo invoices, made once a run: what a test file's ``store`` copies (tests/stores.py ``demo_store``). A
    file may make it another template (the cost centers' demo)."""
    return demo_template


def hold_the_clock(monkeypatch, *modules):
    """One clock, its day too, for every render a test compares with another a moment apart: the ``dt`` of each module
    named held at this moment, which it returns, so a day's end passing between two renders moves neither (B-3792)."""
    import datetime as dt

    at = dt.datetime.now()

    class Held(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return at

    class Today(dt.date):
        @classmethod
        def today(cls):
            return at.date()

    clock = SimpleNamespace(**{**vars(dt), "datetime": Held, "date": Today})
    for module in modules:
        monkeypatch.setattr(module, "dt", clock)
    return at


def copy_database(template: Path, target: Path):
    """A Store at ``target`` holding a copy of ``template`` (one of the fixtures above)."""
    from ap_coder.core.store import Store

    target.parent.mkdir(parents=True, exist_ok=True)
    _copy(template, target)
    return Store(target)


def fill_from(store, template: Path):
    """``store``, a database with no invoices yet (new, or holding only what the template's first steps put in it),
    now holds a copy of ``template``: what those steps would have given it. A dashboard or a client made on it before
    needs nothing new: neither writes to the database."""
    assert not store.list_invoices(), "fill_from takes a database without invoices"
    _copy(template, store.path)
    return store


def _copy(template: Path, target: Path) -> None:
    source, copy = sqlite3.connect(template), sqlite3.connect(target)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()


# --- New databases copied from one made as the run starts, in the test process only (D-336) -----------------------
# A new Store makes the schema and runs every migration on it (35-40 ms), and the tests make about one for every two
# tests. In the test process a Store on a path where nothing is yet starts from a copy of one new database made the
# real way when the run starts (so always of this version's schema), with a summary_id and a rule_use_since of its own
# as a new database writes them; then it starts as on any database already up to date (8 ms in all). A test of how a
# new database is made marks itself ``real_new_database`` (or makes it inside ``with real_new_databases():``).
# tests/meta/test_new_databases.py checks a copy is what the real way makes. The app, and the processes a test
# starts, always make a new database the real way.

_NEW_DATABASE: dict = {"off": False}  # "path": the run's new database; "pid": this process; "init": the real way


def pytest_configure(config):
    config.addinivalue_line("markers", "real_new_database: a new database is made the real way, not copied")


def pytest_sessionstart(session):
    import tempfile
    import threading

    from ap_coder.core.store import Store, _base

    folder = Path(tempfile.mkdtemp(prefix="ap-coder-new-database-"))
    with isolated(folder):
        made = Store(folder / "ap_coder.db").path
    _NEW_DATABASE.update(path=made, pid=os.getpid(), init=_base.StoreCore.__init__, lock=threading.Lock())
    _base.StoreCore.__init__ = _new_store


def pytest_sessionfinish(session):
    import shutil

    from ap_coder.core.store import _base

    if "init" in _NEW_DATABASE:
        _base.StoreCore.__init__ = _NEW_DATABASE.pop("init")
        shutil.rmtree(_NEW_DATABASE["path"].parent, ignore_errors=True)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item, nextitem):
    with real_new_databases() if item.get_closest_marker("real_new_database") else contextlib.nullcontext():
        return (yield)


@contextlib.contextmanager
def real_new_databases():
    """Inside the block, a new database is made the real way (all of this process's threads)."""
    was, _NEW_DATABASE["off"] = _NEW_DATABASE["off"], True
    try:
        yield
    finally:
        _NEW_DATABASE["off"] = was


def _new_store(self, path=None):
    """``StoreCore.__init__`` in the test process: where nothing is at ``path`` yet (no database, nor its journal or
    write-ahead log left), it first gets a copy of the run's new database."""
    if path is not None and not _NEW_DATABASE["off"] and _NEW_DATABASE["pid"] == os.getpid():
        with _NEW_DATABASE["lock"]:
            if not any(os.path.lexists(f"{path}{end}") for end in ("", "-journal", "-wal", "-shm")):
                _copy_new_database(Path(path))
    _NEW_DATABASE["init"](self, path)


def _copy_new_database(target: Path) -> None:
    """The run's new database, with an id and a first day of its own, put at ``target`` whole and only if nothing is
    there yet (``os.link``: a process making it meanwhile keeps its own). When it can't be, nothing is put there and
    the real way makes the database (and says what is wrong, as it always did)."""
    import uuid

    from ap_coder.core.store import migrations

    made = _NEW_DATABASE["path"].with_name(f"copy-{uuid.uuid4().hex}.db")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with (contextlib.closing(_connect_without_syncing(_NEW_DATABASE["path"])) as source,
              contextlib.closing(_connect_without_syncing(made)) as copy):  # fmt: skip
            source.backup(copy)
            with copy:  # as a new database writes them (summary.py, migrations.py)
                copy.execute("UPDATE settings SET value = ? WHERE key = 'summary_id'", (uuid.uuid4().hex,))
                copy.execute("UPDATE settings SET value = ? WHERE key = 'rule_use_since'", (migrations._now(),))
        os.link(made, target)
    except (OSError, sqlite3.Error):
        pass
    finally:
        for end in ("", "-journal", "-wal", "-shm"):
            with contextlib.suppress(OSError):
                os.unlink(f"{made}{end}")


@pytest.fixture
def offline_guard():
    """This computer with no network: any connection or name lookup but 127.0.0.1 / ::1 / localhost is refused and
    recorded in ``offline_guard.attempts`` (tests/offline_guard.py; ``subprocess_env`` puts it in a subprocess)."""
    from . import offline_guard as guard

    guard.attempts.clear()
    guard.install()
    try:
        yield guard
    finally:
        guard.uninstall()
        guard.attempts.clear()


@pytest.fixture
def reference():
    return load_reference_data(
        DATA / "chart_of_accounts.csv",
        DATA / "cost_centers.csv",
        DATA / "tax_gl_mapping.csv",
        DATA / "coding_policy.md",
    )


@pytest.fixture
def settings():
    return Settings()


@pytest.fixture
def ground_truth():
    return json.loads((SAMPLES / "ground_truth" / f"{SAMPLE_STEM}.json").read_text(encoding="utf-8"))


@pytest.fixture
def sample_markdown_path():
    return SAMPLES / f"{SAMPLE_STEM}.md"


def make_completion(content, finish_reason="stop", refusal=None, model="gpt-4o-2024-11-20"):
    return SimpleNamespace(
        model=model,
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=content, refusal=refusal),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=1000,
            completion_tokens=200,
            total_tokens=1200,
            prompt_tokens_details=SimpleNamespace(cached_tokens=512),
        ),
    )


class FakeOpenAI:
    """Records chat.completions.create calls and replays queued responses."""

    def __init__(self, *responses):
        self.calls = []
        self._responses = list(responses)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


class FakeDIClient:
    def __init__(self, raw):
        self.raw = raw
        self.calls = []

    def begin_analyze_document(self, model_id, body, **kwargs):
        self.calls.append({"model_id": model_id, "body": body, **kwargs})
        raw = self.raw
        return SimpleNamespace(result=lambda: SimpleNamespace(as_dict=lambda: raw))


class _FewVariables:
    """A connection that refuses a statement with more than ``limit`` bound variables, as an older SQLite build does
    (Python 3.10 has no ``Connection.setlimit`` to lower the real limit)."""

    def __init__(self, conn, limit):
        self._conn, self._limit = conn, limit

    def _check(self, sql, params):
        import sqlite3

        count = len(params) if isinstance(params, (list, tuple)) else len(params or {})
        if sql.count("?") > self._limit or count > self._limit:
            raise sqlite3.OperationalError("too many SQL variables")

    def execute(self, sql, params=()):
        self._check(sql, params)
        return self._conn.execute(sql, params)

    def executemany(self, sql, seq):
        rows = list(seq)
        for params in rows:
            self._check(sql, params)
        return self._conn.executemany(sql, rows)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, *exc):
        return self._conn.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __setattr__(self, name, value):
        if name in ("_conn", "_limit"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._conn, name, value)


@pytest.fixture
def few_sql_variables(monkeypatch):
    """Every Store connection takes at most 999 bound variables (an older SQLite build's limit)."""
    import sqlite3

    from ap_coder.core.store import Store

    opened = Store._open

    def low_limit(self):
        conn = opened(self)
        if hasattr(conn, "setlimit"):  # Python 3.11+: the real limit
            conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
            return conn
        return _FewVariables(conn, 999)

    monkeypatch.setattr(Store, "_open", low_limit)


BROWSER_ROOTS = ["/opt/pw-browsers"]  # a Chromium installed outside Playwright's own folder (this cloud image)


@functools.cache
def chromium_path() -> str | None:
    """A Chromium for the browser tests, found once per run. A test asks before it starts Playwright, never inside a
    ``with sync_playwright()`` block: the lookup may start a Playwright of its own, and a second one can't start there
    (B-127, B-3723; ``tests/meta/test_ci_workflow.py`` holds tests to it). One under PLAYWRIGHT_BROWSERS_PATH or
    /opt/pw-browsers, else the one Playwright installed (``python -m playwright install chromium``). None when there
    is none: the browser tests skip, unless ``AP_REQUIRE_BROWSER=1`` (CI's browser job), where they fail so they can't
    pass by not running."""
    import importlib.util
    import os

    found = None
    if importlib.util.find_spec("playwright") is not None:
        for root in (os.environ.get("PLAYWRIGHT_BROWSERS_PATH"), *BROWSER_ROOTS):
            for pattern in ("chromium-*/chrome-linux*/chrome", "chromium/chrome-linux*/chrome"):
                hits = sorted(Path(root).glob(pattern)) if root else []
                if hits and not found:
                    found = str(hits[-1])
        if not found:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                path = p.chromium.executable_path
            found = path if path and Path(path).is_file() else None
    if found is None and os.environ.get("AP_REQUIRE_BROWSER") == "1":
        pytest.fail("AP_REQUIRE_BROWSER=1 but no Chromium for Playwright was found")
    return found


@pytest.fixture(scope="module")
def chromium():
    """One Chromium for the test file (tests/browser.py, ``browser_on``), launched after its path is looked up (B-127).
    The browser tests skip without one, unless ``AP_REQUIRE_BROWSER=1`` (``chromium_path``). Its pages' requests are
    counted (tests/browser.py ``Counted``: ``settle`` waits for them)."""
    path = chromium_path()
    if path is None:
        pytest.skip("Playwright with Chromium isn't installed")
    from playwright.sync_api import sync_playwright

    from tests.browser import Counted

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=path, args=["--no-proxy-server"])
        try:
            yield Counted(browser)
        finally:
            browser.close()
