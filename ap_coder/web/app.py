"""The dashboard's web app: ``create_app`` builds it, ``ap_coder/web/server.py`` runs it (``python -m ap_coder serve``).

Every page is a module of ``ap_coder/web/pages`` listed in ``pages.PAGES`` (or ``pages.MORE_MODULES``). Besides the
pages:

* ``GET /healthz``: {"ok", "app", "version", "build", "folder", "pid", "port", "server_mode"} for the launcher (no
  secrets); to this computer, also "user" (the account running it) and "data" (the data folder it serves); to another
  computer, or past the server's own console, only {"ok", "app"}.
* ``GET /readyz``: for IT's monitor (D-187, ``ops/health.py``): 200 when ready, 503 when not, with what was checked;
  on the server only to its console and the monitors server.json names.
* ``POST /shutdown``: stops the server cleanly; only from this computer, with the token ``serve`` wrote to the
  data folder's ``.ap_coder_server.json`` (header ``X-AP-Coder-Token``).
* ``GET /jobs/<name>``: how far a background job got (``ap_coder/web/jobs.py``).
* ``/static`` (this package's CSS and scripts), ``/fonts`` (Inter, the icons), ``/assets`` (logo): from memory
  (``StaticFromMemory``, D-161).
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import email.utils
import getpass
import hmac
import importlib
import inspect
import logging
import os
import secrets
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import anyio
import anyio.to_thread
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from ap_coder import __version__
from ap_coder.core import envfile, import_lock, paths, problems
from ap_coder.core.config import Settings, process_var
from ap_coder.core.store import Store, default_db_path, reports
from ap_coder.core.store.sign_in import LAPTOP, LAPTOP_IDLE_SECONDS, SIGN_IN
from ap_coder.ops import health, live_demo, offline
from ap_coder.web import core, identity, roles
from ap_coder.web.errors import FriendlyErrors
from ap_coder.web.identity import THIS_COMPUTER, Identity, from_this_computer, is_this_computer
from ap_coder.web.jobs import Jobs
from ap_coder.web.pages import MORE_MODULES, PAGES
from ap_coder.web.security import TOKEN_HEADER, AccessLog, LocalOnly, SecurityHeaders, allowed_hosts

CODE_FOLDER = core.WEB_DIR.parent.parent  # the folder holding ap_coder/ (the launcher checks it is its own)
# How long a thread may hold Python's lock while another waits for it (B-2436; Python's default: 5 ms). A page reads
# the database a row at a time, letting go of the lock for each row, then waits for it: while a chart was being read
# on another thread (10 to 20 s of Python), JD Edwards files took 11 to 13 s to open. Half a millisecond: 0.3 s, and
# the load no slower. Not on Windows (B-2481): there, with threads taking turns that often, the server under three
# people's load left requests unanswered and a chat call's failover took twice its limit; Python's 5 ms is kept.
SWITCH_INTERVAL = 0.0005
# FastAPI's own OpenTelemetry (from FastAPI 0.142, on by default), switched off: the dashboard is offline and uses none
# of it, so no request runs its code (an opentelemetry-api release that broke it answered every request 500) and no
# exporter is added from an OTEL_ environment variable (B-3709). An older FastAPI has no such argument.
NO_TELEMETRY = {"tracing": False, "metrics": False, "logs": False, "auto_configure": False}


def os_user() -> str:
    """The computer account running this server ("" when it can't be told): two Windows accounts may share one AP
    Coder folder and data folder, and the launcher opens only its own person's (scripts/running.py)."""
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - no login name available (unusual service accounts)
        return ""


class CheckedStaticFiles(StaticFiles):
    """The dashboard's scripts and styles at their plain addresses (a page an older AP Coder drew, a bookmark), which
    the browser checks again on every use (``Cache-Control: no-cache``): left to guess, a browser keeps running its
    old copy for weeks after an update. An unchanged file answers 304 to its ETag, so the check costs nothing. The
    pages link them at their kept addresses (``core.static_url``), answered from memory (``StaticFromMemory``)."""

    async def get_response(self, path: str, scope: Any) -> Any:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = core.CHECKED
        return response


class StaticFromMemory:
    """ASGI middleware: a GET or HEAD of a static file answered from memory (``core.read_static``), on the event loop:
    no thread, no session (D-161). StaticFiles read each on one of a web worker's few threads, behind the pages. It
    sits after the Host check, with the security headers and the access log, before the session, the errors page and
    the backup check. At its plain address, the same status, headers and 304s as StaticFiles; at its kept address
    (``core.static_url``), kept a year; at another build's, as it is now, checked again on every use. What memory
    doesn't answer (a POST, a file that isn't there, a Range: the file at its plain address) goes on to the StaticFiles
    mounts."""

    def __init__(self, app: Any, static: core.Static | None = None) -> None:
        self.app, self.static = app, core.read_static() if static is None else static

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        found = self.static.find(scope["path"]) if scope["type"] == "http" else None
        if found is None or scope["method"] not in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return
        plain, found = found
        asked: dict[bytes, bytes] = {}
        for name, value in scope["headers"]:
            asked.setdefault(name.lower(), value)  # (the first of a header given twice, as Starlette reads it)
        if b"range" in asked:
            await self.app({**scope, "path": plain}, receive, send)
            return
        if _not_modified(found, asked):
            await send({"type": "http.response.start", "status": 304, "headers": list(found.same)})
            await send({"type": "http.response.body", "body": b""})
            return
        await send({"type": "http.response.start", "status": 200, "headers": list(found.headers)})
        await send({"type": "http.response.body", "body": b"" if scope["method"] == "HEAD" else found.body})


def _not_modified(found: core.StaticFile, asked: dict[bytes, bytes]) -> bool:
    """As StaticFiles: If-None-Match names the ETag (or is *); without it, If-Modified-Since is not before the file's
    time."""
    if match := asked.get(b"if-none-match", b"").decode("latin-1"):
        return match.strip() == "*" or found.etag in [tag.strip().removeprefix("W/") for tag in match.split(",")]
    since = email.utils.parsedate(asked.get(b"if-modified-since", b"").decode("latin-1"))
    return since is not None and since >= email.utils.parsedate(found.modified)


class DailyBackup:
    """The automatic backup while the dashboard keeps running (B-660): the start makes the day's backup (``start``,
    in the lifespan); after that, a request at least ``every`` seconds after the last check checks again. Each runs on
    a thread of its own, so neither the start nor a page waits for it: the first one after an update copies every
    invoice file, minutes to a slow network share (B-1553). ``auto_backup`` keeps its rules: once a day, the newest
    14 kept. ``now``: one asked for on Settings, on the same thread (never two at once). With a time of day set
    (Settings → Data & backups, ``Store.backup_at``, D-218) a check as the clock passes it makes the day's backup
    then; ``watch`` checks every half minute with no page asked for, and reads the time set (a check for a page
    asked for never reads the database). A time saved while AP Coder runs that has already passed today is followed
    at that look, not at the next hourly check (B-2295). ``clock``, ``monotonic``: the time, for a test to set."""

    def __init__(self, store: Store, every: float = 3600, clock: Callable[[], dt.datetime] = dt.datetime.now,
                 monotonic: Callable[[], float] = time.monotonic) -> None:  # fmt: skip
        self.store, self.every, self.clock, self.monotonic = store, every, clock, monotonic
        self.last = monotonic()  # the start's own backup is ``start``'s
        self.began = clock()  # (a set time that comes before the watch first reads it is still this day's)
        self.thread: threading.Thread | None = None
        self.outcome: Path | Exception | None = None  # what the last one asked for (``now``) gave
        self.at: tuple[int, int] | None = None  # the set time as last read, and when it comes next
        self.next_at: dt.datetime | None = None
        self._read: float | None = None  # when the set time was last read (``monotonic``)
        self._halt = threading.Event()
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            self._spawn(lambda: self._run(started=True))

    def check(self, look: bool = False) -> None:
        """``look``: a check of the clock's own (``watch``, the server's background process), which may read the
        time set; one made for a page asked for goes by the time as last read. Each look first removes and erases what
        waits a short while past its time (``forget_expired``)."""
        if look:
            forget_expired(self.store)
        now = self.monotonic()
        with self._lock:
            if self.thread is not None and self.thread.is_alive():
                return
            if now - self.last < self.every and not self._time_came(now, look):
                return
            self.last = now
            self._spawn(self._run)

    def _time_came(self, now: float, look: bool) -> bool:
        """Whether the clock passed the backup's set time since the last check. With ``look`` the time is read
        again once a minute: one saved on Settings, in this process or another, is followed without a restart. A
        time saved that the clock showed more lately than the one before it (moved earlier, to one already passed
        today) has come: the check is made now, and ``auto_backup`` makes the day's backup when none was made since."""
        wall = self.clock()
        if look and (self._read is None or now - self._read >= 60):
            first, self._read = self._read is None, now
            try:
                at = self.store.backup_at()
            except Exception:  # noqa: BLE001 - a busy database: the time as last read
                at = self.at
            if at != self.at:
                from ap_coder.core.store.backups import backup_due, next_backup_due

                came = not first and at is not None and (
                    self.at is None or backup_due(wall, at) > backup_due(wall, self.at))  # fmt: skip
                self.at = at
                self.next_at = next_backup_due(self.began if first else wall, at) if at else None
                if came:
                    return True
        if self.at is None or self.next_at is None or wall < self.next_at:
            return False
        from ap_coder.core.store.backups import next_backup_due

        self.next_at = next_backup_due(wall, self.at)
        return True

    def watch(self, every: float = 30.0) -> None:
        """``check`` every ``every`` seconds on a thread of its own, until ``stop``: on a laptop left open the set
        time comes with no page asked for (the server's background process checks in its own loop)."""
        self._halt.clear()

        def look() -> None:
            while not self._halt.wait(every):
                self.check(look=True)

        threading.Thread(target=look, name="ap-coder-backup-clock", daemon=True).start()

    def stop(self) -> None:
        self._halt.set()

    def now(self, label: str = "manual", actor: str | None = None) -> threading.Thread | None:
        """``Store.backup_now(label)`` on the backups' thread (its result in ``outcome``); None while one runs."""
        with self._lock:
            if self.thread is not None and self.thread.is_alive():
                return None

            def made() -> None:
                try:
                    self.outcome = self.store.backup_now(label, actor=actor)
                except Exception as exc:  # noqa: BLE001 - said on the page (a busy database too: B-1564), never a 500
                    self.outcome = exc if isinstance(exc, OSError) else OSError(str(exc))

            self.outcome = None
            return self._spawn(made)

    def _spawn(self, target: Callable[[], None]) -> threading.Thread:
        self.thread = threading.Thread(target=target, name="ap-coder-daily-backup", daemon=True)
        self.thread.start()
        return self.thread

    def _run(self, started: bool = False) -> None:
        from ap_coder.core.store.backups import BACKUP_HOURS_ENV, backup_window

        before = _whole_dailies(self.store)
        try:
            self.store.auto_backup(window=backup_window(os.environ.get(BACKUP_HOURS_ENV)), now=self.clock(),
                                   at=self.store.backup_at(), started=started)  # fmt: skip
        except Exception:  # noqa: BLE001 - a backup problem must never reach a page
            logging.getLogger(__name__).warning("the daily backup was not made", exc_info=True)
            if not _made_since(self.store, before):  # (made, then an old one not deleted: no "not made" to show)
                problems.went_wrong(self.store, "backup")  # (cleared by any backup made: ``Store.backup_now``)


def _whole_dailies(store: Store) -> set[str] | None:
    """The names of the whole daily backups (their list of files beside them) now; None when they can't be read
    (whatever stops it: this look is the problems log's own, and never stops the backup it is made around)."""
    from ap_coder.core.store.backup_files import list_path
    from ap_coder.core.store.backups import DAILY

    try:
        return {b.name for b in store.list_backups() if DAILY.fullmatch(b.stem) and list_path(b).is_file()}
    except Exception:  # noqa: BLE001 - the problems log never adds a failure to the one it records
        return None


def _made_since(store: Store, before: set[str] | None) -> bool:
    """Whether a whole daily backup is there now that was not in ``before`` (``_whole_dailies`` as the run began): by
    name, never by the time in it, so one named ahead of the clock (made while it was ahead, kept as the newest) is
    not taken for one made now. False when either can't be read."""
    now = _whole_dailies(store)
    return before is not None and now is not None and bool(now - before)


def forget_expired(store: Store) -> None:
    """What waits a short while past its time (an upload never loaded, its hour over) removed and erased
    (``Store.forget_expired``), unless a Load of an uploaded file is under way (its lease, ``jde_files.LOADING``: the
    next look removes it): as the dashboard starts, and at each look of ``DailyBackup`` (every 30 seconds). A problem
    is logged, never raised: a busy database is looked at again 30 seconds later."""
    from ap_coder.web.pages.jde_files import LOADING

    try:
        store.forget_expired(unless_lease=LOADING)
    except Exception:  # noqa: BLE001 - never stops the start or the backup's clock
        logging.getLogger(__name__).warning("what waits a short while past its time was not removed", exc_info=True)


class BackupCheck:
    """ASGI middleware: each HTTP request lets ``DailyBackup`` check whether a day has passed, and the finance hub's
    schedule (``erp/hub/run.py`` ``HubSchedule``) whether a run is due (each returns at once)."""

    def __init__(self, app: Any, backup: DailyBackup, also: tuple[Any, ...] = ()) -> None:
        self.app, self.backup, self.also = app, backup, also

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            self.backup.check()
            for scheduled in self.also:
                scheduled.check()
        await self.app(scope, receive, send)


# How many requests a web worker of the company server runs at once (D-153): each one under way holds what it read
# (about 110 MB on average), and one Python process works on one at a time anyway (the GIL), so anyio's 40 threads
# multiplied the memory, not the pages answered (16 people at once: 1.9-2.15 GB a worker with 40, 1.33 GB with 4, the
# same work done). The others wait their turn. A laptop keeps anyio's default.
THREADS_ENV = "AP_WORKER_THREADS"
WORKER_THREADS = 4
# A report being worked out (D-201): its page asks again this many seconds later (a script: Retry-After); the answer
# carries WORKING_HEADER, so it is told apart from the report served (B-2062)
WORKING_AGAIN = 5
WORKING = "This report is being worked out just now. Ask again in a few seconds."
WORKING_HEADER = "X-AP-Coder-Working"


def worker_threads() -> int:
    """AP_WORKER_THREADS (server.json's ``worker_threads``), else WORKER_THREADS; from 1 to 40."""
    try:
        return min(40, max(1, int((os.environ.get(THREADS_ENV) or "").strip() or WORKER_THREADS)))
    except ValueError:
        return WORKER_THREADS  # a typo never stops the server


def default_store() -> Store:
    """The database the dashboard uses: AP_DB_PATH, else the data folder's ap_coder.db."""
    return Store(paths.env_path("AP_DB_PATH") or default_db_path())


class EnvSettings:
    """The settings from the .env and the environment, read again only when either changed (the .env's time and
    size, the environment's values): every request asks for them, and the Settings page saves to the .env.

    A value the environment took from the .env (when AP Coder started, or saved here since) gives way to the .env's
    new one: with several web workers (D-111) another worker saved it there, and only its own environment had it
    (B-1404). A value the environment was given otherwise (the service's own) still wins, as ``Settings.from_env``
    has it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: tuple[Any, Settings] | None = None
        self._file: tuple[tuple[Any, ...], dict[str, str]] | None = None  # the .env's stamp and values, last read

    @staticmethod
    def _stamp() -> tuple[Any, ...]:
        chosen = os.environ.get("AP_ENV_FILE")
        path = Path(chosen) if chosen else paths.env_file()
        try:
            seen = path.stat() if path is not None else None
        except OSError:
            seen = None
        file = (str(path), seen.st_mtime_ns, seen.st_size) if seen is not None else (str(path), None, None)
        return (*file, frozenset(os.environ.items()))

    def _follow_the_file(self) -> None:
        """Take out of the environment each value the .env gave it that the .env no longer has (B-1404)."""
        stamp = self._stamp()[:3]
        if self._file is not None and self._file[0] == stamp:
            return
        path = Path(stamp[0]) if stamp[1] is not None else None
        values = envfile.read_env(path) if path else {}  # (as ``config.load_env_file`` reads it in)
        now = {name: value for name, value in values.items() if not process_var(name)}
        for name, value in (self._file[1] if self._file is not None else {}).items():
            if os.environ.get(name) == value and now.get(name) != value:
                del os.environ[name]  # Settings.from_env puts the .env's new value in its place
        self._file = (stamp, now)

    def __call__(self) -> Settings:
        with self._lock:
            if self._kept is not None and self._kept[0] == self._stamp():
                return self._kept[1]
            self._follow_the_file()
            read = Settings.from_env(os.environ.get("AP_ENV_FILE"))
            self._kept = (self._stamp(), read)  # after reading: the .env's values are in the environment now
            return read


def own_work_running(state: Any) -> bool:
    """Whether something this process runs on a thread of its own would end with it: a job, a backup (a web worker
    of the server waits for them before it ends: ``server.Recycle``). Imports waiting their turn are in the database
    (D-168): nothing of theirs ends with it."""
    backup = getattr(state.daily_backup, "thread", None)
    return state.jobs.running_here() or (backup is not None and backup.is_alive())


def start_background_work(settings_factory: Callable[[], Settings], store: Store) -> tuple[Any, ...]:
    """The work the dashboard does on its own: the page reader and the AI reviewer (``page_worker``), the optional
    Azure check, the JD Edwards API's nightly sync and voucher queue, the review queue checked again after a change
    of settings, and on the company server the bulk approvals (``jobs.BulkRunner``, D-185), the long downloads
    (``pages/downloads.py``, D-169) and the settled answers worked out again (``refresh.Refresher``, D-198). In the
    dashboard's own process (the laptop), or, with several web workers, in the server's background process only
    (``server.run_background``, D-111)."""
    from ap_coder.ai import azure_check, page_worker
    from ap_coder.coding.bulk import RECHECK_LEASE, QueueRecheck
    from ap_coder.erp import jde_sync

    reader = None  # (the live demo asks no model)
    if not live_demo.models_off(store):
        reader = page_worker.start_background(settings_factory, lambda: store, cache_dir=core.cache_dir(store))
    # The optional Azure check (Settings → Reading): it does nothing while it is off, the default.
    azure = azure_check.start_background(settings_factory, lambda: store)
    # The JD Edwards API's nightly sync and voucher queue (D-104): nothing while both its steps are off.
    jde = jde_sync.Background(lambda: store).start()
    # The queue's checks against today's settings (D-155): a few small queries every few seconds while none changed.
    # A laptop's own re-check lease left is its last start's, stopped as it checked: the queue would wait for it.
    if not offline.server_mode():
        store.drop_lease(RECHECK_LEASE, None)
    recheck = QueueRecheck(settings_factory, lambda: store).start()
    if not offline.server_mode():
        return reader, azure, jde, recheck
    from ap_coder.web.jobs import BulkRunner
    from ap_coder.web.pages.downloads import Runner
    from ap_coder.web.refresh import Refresher

    bulk = BulkRunner(settings_factory, lambda: store).start()
    # (the background process's own Store too, which no create_app sets: what its refresher works out is kept for
    # every process, the Vendors page's totals as the others, B-2050)
    store.background_answers = True
    return reader, azure, jde, recheck, bulk, Runner(lambda: store).start(), Refresher(lambda: store).start()


def _without_models(settings_factory: Callable[[], Settings]) -> Callable[[], Settings]:
    """The settings with no chat model asked: the live demo's (``ops/live_demo.py``)."""

    def without() -> Settings:
        settings = settings_factory()
        return dataclasses.replace(settings, llm=dataclasses.replace(settings.llm, provider="off"))

    return without


def create_app(settings: Settings | None = None, store: Store | None = None, *, address: str = "127.0.0.1",
               start_reader: bool = True, server: bool | None = None, insecure_http: bool = False,
               background: bool = True, processes: int = 1, secret: bytes | None = None,
               sign_in: bool | None = None) -> FastAPI:  # fmt: skip
    """The dashboard. ``settings``: fixed settings (tests); by default the .env is read again for every page, so a
    change on the Settings page applies at once. ``store``: the database (default: ``default_store``). ``address``:
    what the server listens on (the Host check allows it). ``start_reader``: start the page reader's background
    thread (OvisOCR2) when the app starts (tests replace ``page_worker.start_background`` with a no-op).
    ``server``: server mode, people log in and their role says what they may do (D-97; default ``AP_SERVER_MODE``).
    ``insecure_http``: the server's ``--insecure-http`` (a first test): its session cookie is then not Secure and it
    sends no HSTS; otherwise both, whatever scheme a request reports (D-101). ``background``: this process does the
    background work (the reader, the daily backup, the hub's schedule...); ``processes``: how many web workers serve
    this database (the company server, D-111), which then share their jobs and the rest through the database;
    ``secret``: the key those workers share (else one made at this start). ``sign_in``: on a laptop, whether its Admin
    signs in (D-243): by default as its database's setting says; False, not at this start (``--without-sign-in``)."""
    if sys.platform != "win32":
        sys.setswitchinterval(SWITCH_INTERVAL)
    store = store or default_store()
    server = offline.server_mode() if server is None else bool(server)
    if server:  # how long a login lasts: server.json's, or 30 minutes unused and 12 hours (D-109)
        from ap_coder.ops.service import session_limits

        store.session_idle, store.session_absolute = session_limits(paths.private_dir())
    laptop = not server and sign_in is not False and store.get_setting(SIGN_IN) == LAPTOP
    if laptop:  # its owner's working day, not the server's 30 minutes
        store.session_idle = LAPTOP_IDLE_SECONDS
    settings_factory: Callable[[], Settings] = (lambda: settings) if settings is not None else EnvSettings()
    if settings is None and live_demo.models_off(store):
        settings_factory = _without_models(settings_factory)
    lifespan = _lifespan(store, settings_factory, server=server, background=background, start_reader=start_reader)
    off = {"telemetry": dict(NO_TELEMETRY)} if "telemetry" in inspect.signature(FastAPI).parameters else {}
    app = FastAPI(title="AP Coder", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan, **off)
    _set_state(app, store, settings_factory, server=server, processes=processes, insecure_http=insecure_http,
               secret=secret)  # fmt: skip
    app.state.sign_in = server or laptop  # people sign in (pages/login.py): the server, or a laptop's Admin
    _add_middleware(app, store, address=address, server=server, background=background,
                    insecure_http=insecure_http, laptop=laptop)  # fmt: skip
    _add_pages(app)
    _add_status_routes(app, address=address, server=server)
    _add_error_pages(app)
    return app


def _lifespan(store: Store, settings_factory: Callable[[], Settings], *, server: bool, background: bool,
              start_reader: bool) -> Callable[[FastAPI], contextlib.AbstractAsyncContextManager[None]]:  # fmt: skip
    """What the dashboard does as it starts (its background work) and as it stops (the work waited for)."""

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        forget_expired(store)  # (an upload past its hour left by the last run: erased, B-3536)
        if server:  # this event loop's thread pool: the plain handlers, sessions looked up, files sent
            anyio.to_thread.current_default_thread_limiter().total_tokens = worker_threads()
        if background:  # once a day, when the dashboard starts, on its own thread: it never holds up the start
            app.state.daily_backup.start()
            app.state.daily_backup.watch()  # and at its set time, a page asked for or not (D-218)
        if start_reader and background:
            (app.state.reader, app.state.azure_checker, app.state.jde_worker, app.state.queue_recheck,
             *made) = start_background_work(settings_factory, store)  # fmt: skip
            app.state.bulk_runner, app.state.downloads, app.state.answers = made if made else (None, None, None)
        if background and app.state.processes == 1:  # files left in the import queue by the last run (D-168)
            from ap_coder.web.pages import process

            process.resume(app)
            if not server:  # a laptop's bulk approvals its last run left go on (D-185)
                from ap_coder.web.jobs import resume_bulk

                resume_bulk(store, settings_factory)
        yield
        app.state.daily_backup.stop()
        if app.state.processes == 1:  # the dashboard's own import: the file under way back in line (B-1766)
            from ap_coder.web.pages import process

            process.stop_reading(app)
        for name in ("reader", "azure_checker", "jde_worker", "queue_recheck", "downloads", "bulk_runner", "answers"):
            worker = getattr(app.state, name, None)
            if worker is not None:
                worker.stop()
        if app.state.processes == 1:  # its own bulk approval: put back in line after the invoice under way (D-185)
            from ap_coder.coding.bulk import RECHECK_STOP_SECONDS
            from ap_coder.web import jobs

            here, ends = jobs.stop_here(store), time.monotonic() + RECHECK_STOP_SECONDS
            while here is not None and here.is_alive() and time.monotonic() < ends:
                await anyio.sleep(0.05)
        if app.state.queue_recheck is not None:  # it ends between two batches, letting go of its lease
            from ap_coder.coding.bulk import RECHECK_STOP_SECONDS

            ends = time.monotonic() + RECHECK_STOP_SECONDS
            while app.state.queue_recheck.thread.is_alive() and time.monotonic() < ends:
                await anyio.sleep(0.05)
            # (the bulk approvals under way: the invoice being approved is done, the rest put back in line, D-185)
            while app.state.bulk_runner is not None and app.state.bulk_runner.thread.is_alive() and (
                    time.monotonic() < ends):  # fmt: skip
                await anyio.sleep(0.05)
        # One of the server's web workers: its connections are closed now, so no request starts more. What one
        # started after Recycle looked (a JD Edwards send, a backup, imports) ends with the process: it is waited for.
        # A stop of the service still ends the worker at its deadline (server.py, join_all).
        while app.state.processes > 1 and own_work_running(app.state):
            await anyio.sleep(0.2)

    return lifespan


def _set_state(app: FastAPI, store: Store, settings_factory: Callable[[], Settings], *, server: bool, processes: int,
               insecure_http: bool, secret: bytes | None) -> None:  # fmt: skip
    """What the pages and the background work find on ``app.state``."""
    app.state.store = store
    app.state.settings_factory = settings_factory
    app.state.processes = max(1, int(processes))  # web workers serving this database (D-111)
    app.state.jobs = Jobs(store if app.state.processes > 1 else None)
    app.state.import_stop = threading.Event()  # set as the dashboard stops: its own import takes no more files
    app.state.reader = None
    app.state.azure_checker = None  # the Azure check's thread (ap_coder/ai/azure_check.py), started with the reader
    app.state.jde_worker = None  # the JD Edwards API's nightly sync and queue (ap_coder/erp/jde_sync.py), likewise
    app.state.queue_recheck = None  # the review queue checked again after a change of settings (coding/bulk.py)
    app.state.downloads = None  # the server's long downloads (ap_coder/web/pages/downloads.py), likewise
    app.state.bulk_runner = None  # the server's bulk approvals (ap_coder/web/jobs.py), likewise
    app.state.answers = None  # the server's settled answers worked out again (ap_coder/web/refresh.py), likewise
    # On the company server a settled answer that no longer holds is worked out again by the background process
    # (its refresher, while it runs), never by a request that has one to show (D-198); a laptop works it out.
    store.background_answers = server
    app.state.port = None  # set by server.serve
    app.state.shutdown_token = None  # set by server.serve; without it /shutdown refuses
    app.state.server = None  # the uvicorn.Server, set by server.serve
    app.state.proxy = None  # the reverse proxy's address (--proxy), set by server.serve
    app.state.certfile = None  # the HTTPS certificate served (/readyz, the Admin's banner), set by server.serve
    app.state.insecure_http = bool(insecure_http)
    # A colleague on the office network says who they are once (web/identity.py); LocalOnly, added last, runs first.
    # Made at each start (a cookie from another start is refused); the same in every web worker of one start.
    app.state.identity_secret = secret or secrets.token_bytes(32)
    app.state.stop_file = None  # with several web workers: where /shutdown asks the server to stop (server.py)
    app.state.daily_backup = DailyBackup(store)
    from ap_coder.erp.hub.run import HubSchedule

    app.state.hub_schedule = HubSchedule(store)  # the finance hub feed, off until an Admin turns it on (D-103)
    app.state.server_mode = server  # accounts and roles (web/identity.py, web/roles.py)


def _add_middleware(app: FastAPI, store: Store, *, address: str, server: bool, background: bool,
                    insecure_http: bool, laptop: bool = False) -> None:  # fmt: skip
    """The checks every request goes through, the last added running first."""
    if background:  # after the security checks: only for pages served (else the background process does it)
        app.add_middleware(BackupCheck, backup=app.state.daily_backup, also=(app.state.hub_schedule,))
    app.add_middleware(FriendlyErrors)  # an error no page expected is drawn as a page, with the menu
    app.add_middleware(Identity, secret=app.state.identity_secret, address=address, server=server, laptop=laptop)
    app.add_middleware(core.StoreContext, store=store)  # messages and uploads kept in this database (D-99)
    app.add_middleware(StaticFromMemory)  # after the Host check, before the session (D-161)
    if server:  # a restore under way: everyone else is told so, before anything reads the database (D-188)
        from ap_coder.web.maintenance import Maintenance

        app.add_middleware(Maintenance, db=store.path)
    app.add_middleware(
        LocalOnly, address=address, extra=allowed_hosts(), server=server
    )  # + the server's names (AP_ALLOWED_HOSTS)
    # Outermost: a refusal carries the headers too.
    app.add_middleware(SecurityHeaders, server=server, hsts=server and not insecure_http)
    if server:  # every request in logs/access.log, and each download in the audit trail (D-109)
        app.add_middleware(AccessLog, folder=store.path.parent / "logs", store=store, shared=app.state.processes > 1)


def _add_pages(app: FastAPI) -> None:
    """The static files, every page's routes, and the home page."""
    app.mount("/static", CheckedStaticFiles(directory=str(core.STATIC_DIR)), name="static")
    app.mount("/fonts", StaticFiles(directory=str(core.FONTS_DIR)), name="fonts")
    app.mount("/assets", StaticFiles(directory=str(core.ASSETS_DIR)), name="assets")

    # The extra modules first: their fixed paths (/settings/azure-check) are matched before a page's catch-all
    # (/settings/{tab}), which would otherwise answer them with "no such tab".
    for module in MORE_MODULES:
        app.include_router(importlib.import_module(f"ap_coder.web.pages.{module}").router)
    for page in PAGES:
        app.include_router(importlib.import_module(f"ap_coder.web.pages.{page.module}").router)

    @app.get("/", include_in_schema=False)
    def home(request: Request) -> RedirectResponse:
        from ap_coder.core.permissions import CONFIRM, VIEW  # a Manager opens its own requests (D-138)

        me = identity.person()
        if me is None or VIEW in me.granted:
            return RedirectResponse(PAGES[0].path, status_code=307)
        if CONFIRM in me.granted:
            return RedirectResponse("/manager", status_code=307)
        # A role made without the invoices (D-250): the first page of the menu it may open, else the Admin panel.
        paths = [*(p.path for p in PAGES), "/admin", "/account/password"]
        return RedirectResponse(next(p for p in paths if core.can(request, p, "GET")), status_code=307)


def _add_status_routes(app: FastAPI, *, address: str, server: bool) -> None:
    """/healthz, /readyz, /shutdown and /jobs/{name}: what the launcher, monitors and pages ask of the server."""
    build = paths.build_stamp(CODE_FOLDER)["commit"]  # the code this server runs (the launcher compares it)
    network = str(address or "").strip().strip("[]").lower() not in THIS_COMPUTER  # shared on the office network

    console_only = server  # the server: /healthz tells only its own console where it runs (D-101)
    data = str(paths.private_dir().resolve())  # the data folder it serves (its server file is there)

    @app.get("/healthz")
    def healthz(request: Request) -> dict[str, Any]:
        client = request.client.host if request.client else ""
        if console_only and not is_this_computer(client):
            # The server: by the client's own address (after --proxy), not the one listened on: behind IIS on the same
            # server AP Coder listens on 127.0.0.1, and everyone arrives through it (D-101).
            return {"ok": True, "app": "ap-coder"}
        if network and not from_this_computer(request.scope):
            return {"ok": True, "app": "ap-coder"}  # another computer: only that it is up (B-979)
        server = request.scope.get("server") or (None, None)
        found = {
            "ok": True,
            "app": "ap-coder",
            "version": __version__,
            "build": build,
            "folder": str(CODE_FOLDER),
            "pid": os.getpid(),
            "port": request.app.state.port or server[1],
            "server_mode": console_only,  # the team's, with sign-in: never joined by a laptop-mode start (D-211)
        }
        if is_this_computer(request.client.host if request.client else ""):  # (never said to the network)
            found["user"] = os_user()  # another account's double-click must not open this one (B-168)
            found["data"] = data  # nor one serving another data folder (the guide's made-up company: B-2350)
        return found

    readiness = health.Kept()  # one answer every few seconds in this process, however many monitors ask

    @app.get("/readyz")
    def readyz(request: Request) -> JSONResponse:
        """IT's monitor or a load balancer (D-187): 200 when ready, 503 when not, and what was checked
        (``ops/health.py``). On the server only to its console and the monitors server.json names; on a laptop as
        /healthz, another computer told only whether it is ready."""
        state, no_store = request.app.state, {"Cache-Control": "no-store"}
        client = request.client.host if request.client else ""
        if server and not health.monitor_allowed(client, request.headers, proxy=state.proxy):
            return JSONResponse({"ok": False, "error": health.NOT_A_MONITOR}, status_code=403, headers=no_store)
        found = readiness.get(lambda: health.readiness(
            state.store, state.settings_factory(), server=server, processes=state.processes,
            certfile=state.certfile, insecure_http=state.insecure_http))  # fmt: skip
        if not server and network and not from_this_computer(request.scope):
            found = {"ready": found["ready"], "app": "ap-coder"}
        return JSONResponse(found, status_code=200 if found["ready"] else 503, headers=no_store)

    @app.post("/shutdown")
    def shutdown(request: Request) -> JSONResponse:
        token = request.app.state.shutdown_token
        given = request.headers.get(TOKEN_HEADER) or ""
        if not is_this_computer(request.client.host if request.client else "") or not token:
            raise HTTPException(status_code=403, detail="AP Coder only stops from this computer.")
        if not hmac.compare_digest(given.encode(), str(token).encode()):
            raise HTTPException(status_code=403, detail="Wrong or missing X-AP-Coder-Token.")
        server = request.app.state.server
        if server is not None:
            server.should_exit = True  # uvicorn finishes this answer, runs the shutdown (the reader stops), exits
        elif request.app.state.stop_file is not None:  # one of several web workers: the server stops them all
            request.app.state.stop_file.write_text(str(token), encoding="utf-8")
        return JSONResponse({"ok": True, "stopping": True})

    @app.get("/jobs/{name}")
    def job_status(name: str, request: Request, only: str = "") -> JSONResponse:
        registry = core.jobs(request)
        me = identity.person()
        if server and me is not None and not roles.allowed(me.granted, roles.JOB_NEEDS.get(name, roles.ADMIN)):
            raise HTTPException(status_code=404, detail="No such job.")  # (as if there were none: D-109)
        if name == "process":  # the imports' progress is the import queue's, the same in every web worker (D-168)
            from ap_coder.web.pages.process import import_status

            snapshot = import_status(core.get_store(request), core.get_settings(request))
        elif not registry.known(name):
            raise HTTPException(status_code=404, detail="No such job.")
        else:
            snapshot = registry.get(name).snapshot()
        if only:  # a page following the job asks for what it shows (app.js watchJob): its state and these
            snapshot = {key: value for key, value in snapshot.items() if key == "state" or key in only.split(",")}
        return JSONResponse(snapshot, headers={"Cache-Control": "no-store"})


def _add_error_pages(app: FastAPI) -> None:
    """Errors drawn as a page (or JSON for a script), in plain words."""

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Any:
        wants_page = request.method == "GET" and "text/html" in request.headers.get("accept", "")
        if not wants_page:
            return JSONResponse({"ok": False, "error": str(exc.detail)}, status_code=exc.status_code)
        title = "Busy" if exc.status_code in (409, 503) else "Not found"  # (503: the long routes' lane, core.run_heavy)
        # busy: asked again by itself, as the "being worked out" page it may have been drawn again from (B-2061)
        again = WORKING_AGAIN if exc.detail == core.BUSY else 0
        # the page frame reads the database: on a threadpool thread, never holding up the other requests
        return await run_in_threadpool(core.render, request, "error.html", "", status_code=exc.status_code,
                                       title=title, code=exc.status_code, detail=str(exc.detail),
                                       again=again)  # fmt: skip

    @app.exception_handler(RequestValidationError)
    async def unreadable(request: Request, exc: RequestValidationError) -> Any:
        # An address or form with a value AP Coder can't read (a typed ?limit=x, a field left out): plain words, as
        # every other error, never FastAPI's raw JSON (B-1534).
        detail = "That address or form has a value AP Coder can't read. Go back and try again."
        wants_page = request.method == "GET" and "text/html" in request.headers.get("accept", "")
        if not wants_page:
            return JSONResponse({"ok": False, "error": detail}, status_code=422)
        return await run_in_threadpool(core.render, request, "error.html", "", status_code=422, title="Not understood",
                                       code=422, detail=detail)  # fmt: skip

    @app.exception_handler(reports.Working)
    async def being_worked_out(request: Request, exc: reports.Working) -> Any:
        # A report asked with nothing kept to show yet while another works it out (the server's first start, D-201):
        # said at once, the page asking again by itself (no script: the Content-Security-Policy allows it); marked
        # apart from a page served, for the access log's readers and bench load (B-2062)
        if not (request.method == "GET" and "text/html" in request.headers.get("accept", "")):
            return JSONResponse({"ok": False, "error": WORKING, "working": True}, status_code=503,
                                headers={"Retry-After": str(WORKING_AGAIN), "Cache-Control": "no-store",
                                         WORKING_HEADER: "1"})  # fmt: skip
        page = next((p.key for p in PAGES if p.path == request.url.path), "")
        answer = await run_in_threadpool(core.render, request, "working.html", page, again=WORKING_AGAIN,
                                         **({} if page else {"title": "Being worked out"}))  # fmt: skip
        answer.headers[WORKING_HEADER] = "1"
        return answer

    @app.exception_handler(import_lock.Busy)
    async def loading_elsewhere(request: Request, exc: import_lock.Busy) -> Any:
        # Another load of JD Edwards' files holds the lock (the command line, another card, Load all): who and since
        # when, in plain words; nothing was loaded and the upload is kept to load again (D-399)
        return await http_error(request, StarletteHTTPException(409, str(exc)))

    @app.exception_handler(OverflowError)
    async def too_large(request: Request, exc: OverflowError) -> Any:
        # A number from the address or a form beyond what SQLite keeps (2**63): no invoice or lesson has it.
        if "SQLite" not in str(exc):
            raise exc
        return await http_error(request, StarletteHTTPException(404, "Nothing in AP Coder has that number."))
