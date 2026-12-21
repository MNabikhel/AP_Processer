"""The page reader's queue: invoices waiting for OvisOCR2 to read their pages.

Reading a page with a vision model takes minutes on a laptop without a graphics card, so it never holds up
*Import invoices*: every invoice (digital PDFs, scans and photos alike) is read and checked at once with the PDF's
text or OCR, queued, and the page reader reads it in the background (a thread of the dashboard, or
``python -m ap_coder read-pages``). Its reading is then folded into the invoice as one more independent reader, while
AP hasn't touched the invoice yet; once someone has edited or decided it, nothing in it is changed. Until it has read
an invoice, that invoice is never approved without a person.

Before OvisOCR2 reads any invoice it passes a self-test on an invoice whose answers are known (``self_test_if_due``),
run on its own the first time a model is found, and again a day after a failure (or when a person asks). A chat model
other than the one AP Coder first ran with (swapped in LM Studio, or the backup server's own) reads the same invoice's
header before it is trusted for touchless approval (``chat_test_if_due``, D-180).
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import logging
import os
import secrets
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.config import Settings
from ..core.paths import pid_alive as _pid_alive  # (its name here: web/server.py and the tests use it)
from ..ops.awake import stay_awake
from .extraction import TEXT_EXTENSIONS

log = logging.getLogger(__name__)

IDLE_SECONDS = 30.0  # nothing waiting: look again after this long
OFF_SECONDS = 60.0  # page reader not ready: look again after this long
# The self-tests of the page reader, one per model, as JSON: {"models": {model: test}}. An older AP Coder kept only
# the last test there, as the test itself: read as that model's.
TEST_KEY = "page_reader_test"
RETEST_HOURS = 24.0  # a model that failed its self-test is tested again on its own after this long
RETEST_UNREAD_HOURS = 1.0  # ... or after this long when the test read nothing (LM Studio stopped, not enough memory)
TEST_PAGES = 2  # the test invoice's pages
TESTING_KEY = "page_reader_testing"  # the test under way, as JSON: model, started, updated, pid, pages done (else "")
# Another process's test whose mark was not renewed for this long is gone: it is renewed at each page (minutes), and a
# process id is used again by another program later (the token in READER_ID can't be checked from another process).
TEST_STALE_HOURS = 1.0
FIGURES_KEY = "page_reader_figures"  # running totals of figures compared: {"digital": [same, figures], "scans": ...}
MAX_TRIES = 3  # reads cut off by the model server before an invoice leaves the queue as failed
# The chat model's self-tests (D-180), as JSON: {"first": the chat model AP Coder first ran with, "models": {model:
# test}}. Any other chat model decides nothing touchless (the AI reviewer's agreement, an approval after a reading)
# until it read the self-test's invoice right.
CHAT_TEST_KEY = "chat_model_test"
BLANK_WORDS = 3  # a page OCR finds fewer words on than this is blank: the page reader isn't shown it


def _process_started(pid: int) -> str:
    """When the process with this id started, as the system notes it ("" when there is none, or it can't be told):
    a process id used again by another program later has another start."""
    try:
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ""
            try:
                times = [ctypes.c_ulonglong() for _ in range(4)]  # created, exited, kernel and user time
                if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                    return ""
                return str(times[0].value)
            finally:
                kernel32.CloseHandle(handle)
        stat = Path(f"/proc/{pid}/stat")
        if stat.parent.parent.joinpath("self").exists():  # Linux: clock ticks since start-up, after the name
            return stat.read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()[19]
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
        return "_".join(out.stdout.split())  # macOS: "Tue_Oct_20_09:15:02_2026"
    except (OSError, IndexError, ValueError, subprocess.SubprocessError):
        return ""


# This process, as it marks the invoice it reads (``store.next_page_read``): its id, a token of its own and when it
# started, so a process id used again by another program later is not taken for it.
READER_ID = f"{os.getpid()}:{secrets.token_hex(4)}:{_process_started(os.getpid())}"
_READING: set[str] = set()  # the marks of this process's readings under way (one per reader thread, D-111)
_READING_LOCK = threading.Lock()


def reader_mark(slot: int) -> str:
    """The mark of this process's reader thread ``slot``: READER_ID for the first (as before), then the same with
    ``.<slot>`` after its token (``reader_alive`` reads the process id and its start the same way)."""
    if not slot:
        return READER_ID
    pid, token, started = READER_ID.split(":", 2)
    return f"{pid}:{token}.{slot}:{started}"


@contextlib.contextmanager
def reading_as(mark: str) -> Iterator[str]:
    """While a reading or a review marked ``mark`` is under way: another reader thread of this process, putting
    interrupted reads back in line meanwhile, leaves it alone."""
    with _READING_LOCK:
        _READING.add(mark)
    try:
        yield mark
    finally:
        with _READING_LOCK:
            _READING.discard(mark)


@contextlib.contextmanager
def renewed(renew: Callable[[], bool]) -> Iterator[threading.Event]:
    """While a read or a review under way runs: ``renew()`` (its queue row marked afresh, ``Store.renew_page_read``)
    every READING_RENEW_SECONDS on a thread of its own, so another reader takes it again only once this one has
    stopped renewing it (its process paused or gone, D-171). Gives what is set once it is no longer this reader's
    (taken by another meanwhile: the read stops, B-1770). Never raises."""
    from ..core.store import page_queue

    done, lost = threading.Event(), threading.Event()

    def beat() -> None:
        while not done.wait(page_queue.READING_RENEW_SECONDS):
            try:
                if not renew():
                    lost.set()
                    return  # no longer this reader's (put back in line, taken by another): nothing to renew
            except Exception as exc:  # noqa: BLE001 - a busy database: renewed next time, well within the stale time
                log.info("page reader: a read under way was not renewed just now (%s)", exc)

    threading.Thread(target=beat, name="ap-coder-reading-heartbeat", daemon=True).start()
    try:
        yield lost
    finally:
        done.set()


def saved_tests(store: Any) -> dict[str, dict[str, Any]]:
    """Every model's last test of the page reader on the invoice whose answers are known: {model: test}."""
    saved = store.get_json(TEST_KEY, {})
    if isinstance(saved.get("models"), dict):
        return {str(m): t for m, t in saved["models"].items() if isinstance(t, dict)}
    return {str(saved["model"]): saved} if saved.get("model") else {}  # the single test of an older AP Coder


def saved_test(store: Any, model: str | None = None) -> dict[str, Any] | None:
    """``model``'s last test, or None when it was never tested. Without a model: the latest test of any model."""
    tests = saved_tests(store)
    if model is not None:
        return tests.get(model)
    return max(tests.values(), key=lambda t: str(t.get("when") or ""), default=None)


def save_test(store: Any, record: dict[str, Any]) -> None:
    """Keep a test's result as its model's (the other models' tests are kept: testing one never undoes another's)."""
    tests = saved_tests(store)
    tests[str(record.get("model") or "")] = record
    store.set_setting(TEST_KEY, json.dumps({"models": tests}))


def confirmed(store: Any, model: str) -> bool:
    """Whether ``model`` is trusted to read invoices: it passed its self-test. A model that was never tested (or
    failed its last test) reads nothing; its readings are folded into invoices only once it passed."""
    test = saved_test(store, model) if model else None
    return bool(test and test.get("ok"))


def _test_age_hours(test: dict[str, Any], now: dt.datetime | None = None) -> float | None:
    """How long ago the test was run, in hours (None when it doesn't say)."""
    try:
        when = dt.datetime.fromisoformat(str(test.get("when") or ""))
    except ValueError:
        return None
    return ((now or dt.datetime.now()) - when).total_seconds() / 3600


def self_test_due(store: Any, model: str, now: dt.datetime | None = None) -> bool:
    """Whether ``model``'s self-test should run on its own now: it was never tested, or it failed its last test a day
    ago or more (an hour, when that test read nothing: LM Studio was stopped or short of memory). A model that passed
    is not tested again; a failure is not retried in a loop. A person can run it again at any time (``start_test``)."""
    if not model:
        return False
    test = saved_test(store, model)
    if test is None:
        return True
    if test.get("ok"):
        return False
    age = _test_age_hours(test, now)
    if age is None:
        return True
    unread = not test.get("fields_total")
    return age >= (RETEST_UNREAD_HOURS if unread else RETEST_HOURS)


def self_test(store: Any, model: str, now: dt.datetime | None = None) -> tuple[str, str]:
    """(state, plain-English detail) of ``model``'s self-test: "passed", "failed", "running", "pending" (it runs on
    its own before the first invoice is read), or "no model" (no ``model``)."""
    from .page_reader import reader_name

    if not model:
        return "no model", "OvisOCR2 isn't running in LM Studio, so there is nothing to test."
    name = reader_name(model)
    try:
        testing = test_under_way(store)
        test = saved_test(store, model)
    except Exception as exc:  # noqa: BLE001 - a locked database: said so, never raised
        return "pending", f"Not checked ({type(exc).__name__})."
    if testing and testing.get("model") == model:
        done, pages = int(testing.get("done") or 0), int(testing.get("pages") or 0)
        where = f" (page {done + 1} of {pages})" if pages else ""
        return "running", f"{name} is reading the test invoice now{where}; it reads waiting invoices once it passes."
    if test is None:
        return "pending", (f"{name} reads a test invoice whose answers are known before it reads any invoice: the "
                           "test starts on its own.")  # fmt: skip
    right, total = int(test.get("fields_right") or 0), int(test.get("fields_total") or 0)
    when = str(test.get("when") or "")[:16].replace("T", " ")
    score = f"{right} of {total} fields right" if total else "nothing read"
    if test.get("ok"):
        return "passed", f"{name} passed its self-test on {when or 'an earlier day'} ({score})."
    problem = str(test.get("problem") or "").strip()
    age = _test_age_hours(test, now)
    wait = RETEST_UNREAD_HOURS if not total else RETEST_HOURS
    again = "now" if age is None or age >= wait else f"in about {max(1, round(wait - age))} hour(s)"
    detail = f"{name} failed its self-test on {when or 'an earlier day'} ({score})"
    detail += f": {problem.rstrip('.')}." if problem else "."
    return "failed", f"{detail} It is tested again on its own {again}, or when a person runs it again."


def _dashboard_store(db_path: Path | None = None) -> Any:
    """The database the dashboard uses, opened only when it exists (None otherwise)."""
    from ..core import paths
    from ..core.store import Store

    db = Path(db_path or paths.env_path("AP_DB_PATH") or paths.default_db_path())
    return Store(db) if db.exists() else None


def self_test_detail(model: str, db_path: Path | None = None) -> tuple[str, str]:
    """``self_test`` in the database the dashboard uses (for the doctor and the launcher): "pending" when there is
    no database yet (the test runs on its own once AP Coder is open). Never raises."""
    try:
        store = _dashboard_store(db_path)
        if store is None:
            return ("pending", "it runs on its own once AP Coder is open") if model else self_test(None, "")
        return self_test(store, model)
    except Exception as exc:  # noqa: BLE001 - a locked or damaged database
        return "pending", f"not checked ({type(exc).__name__})"


def wants_reading(path: Path) -> bool:
    """Whether a newly processed invoice goes to the page reader: every invoice but a text file (.md, .txt), which
    has no page to look at. Digital PDFs too: the page as printed is checked against the text hidden in the PDF."""
    return Path(path).suffix.lower() not in TEXT_EXTENSIONS


SKIPPED_KEY = "page_reader_skipped"  # {"invoices": n, "pages": n} left out as clean digital PDFs (D-111)
SKIP_TEXT = ("not read: a digital PDF whose own text the rule reader read in full (every field verified, the "
             "totals add up), on the company server (AP_PAGE_READER_SKIP_CLEAN). Add it to OvisOCR2's queue to have "
             "it read")  # fmt: skip


def skip_reason(settings: Settings, capture: Any, autonomy: dict[str, Any] | None, path: Path) -> str:
    """Why OvisOCR2 need not read this new invoice ("" when it reads it, as it reads every invoice by default). Only
    with ``skip_clean`` (the company server's default), and only an invoice that goes to a person anyway: every page
    a PDF's own text (exact), none left out, the rule reader's header fields all found and verified, the totals
    proven, no check failed, and its supplier not touchless (a touchless supplier's invoices are read by every reader
    before any is approved without a person, D-111 keeps that). One in ``skip_sample`` is read all the same
    (chosen by the file's content), so OvisOCR2's accuracy on digital PDFs stays measured."""
    from ..capture.supplier import AUTONOMOUS, REQUIRED_FIELDS
    from ..capture.workflow import audit_pick

    reader = settings.page_reader
    if not reader.skip_clean or capture is None or (autonomy or {}).get("state") == AUTONOMOUS:
        return ""
    if capture.layout_source != "text" or capture.pages_left_out or not capture.page_count:
        return ""
    fields = capture.fields or {}
    if any(fields.get(name) is None or fields[name].status != "verified" for name in REQUIRED_FIELDS):
        return ""
    checks = capture.checks or []
    if any(not c.get("ok", True) for c in checks) or not any(
        c.get("code") == "TOTALS_ADD_UP" and c.get("ok") for c in checks
    ):
        return ""
    if audit_pick(path, reader.skip_sample):
        return ""
    return SKIP_TEXT


def skipped_totals(store: Any) -> dict[str, int]:
    """{"invoices", "pages"} OvisOCR2 left out as clean digital PDFs so far (D-111)."""
    found = store.get_json(SKIPPED_KEY, {})
    try:
        return {"invoices": int(found.get("invoices") or 0), "pages": int(found.get("pages") or 0)}
    except (ValueError, TypeError):
        return {"invoices": 0, "pages": 0}


def skip_new_invoice(store: Any, invoice_id: int, pages: int, why: str) -> bool:
    """Leave a new invoice out of OvisOCR2's queue, saying why, and count it. Never raises."""
    try:
        if not store.skip_page_read(invoice_id, "new invoice", why):
            return False
        totals = skipped_totals(store)
        store.set_setting(SKIPPED_KEY, json.dumps({"invoices": totals["invoices"] + 1,
                                                   "pages": totals["pages"] + max(0, pages)}))  # fmt: skip
        return True
    except Exception as exc:  # noqa: BLE001 - the queue is an extra: processing must not fail over it
        log.warning("invoice %s: not left out of the page reader's queue (%s)", invoice_id, exc)
        return False


def queue_new_invoice(store: Any, invoice_id: int | None, path: Path, touchless: bool = False) -> bool:
    """Queue a just-processed invoice for the page reader (every invoice but a text file). ``touchless``: its supplier
    is touchless and only the page reader's reading is awaited to approve it: read before the others but those a
    person asked for (``page_queue.TOUCHLESS_NEXT``, D-171). Never raises."""
    from ..core.store.page_queue import TOUCHLESS_NEXT

    if not invoice_id or store is None or not wants_reading(path):
        return False
    try:
        store.queue_page_read(invoice_id, TOUCHLESS_NEXT if touchless else "new invoice")
        return True
    except Exception as exc:  # the queue is an extra: processing must not fail over it
        log.warning("invoice %s: not queued for the page reader (%s)", invoice_id, exc)
        return False


def agreement(capture: Any) -> dict[str, Any]:
    """How the page reader's reading compares with what the invoice shows, field by field, as capture's fusion
    decided it: ``agree`` (the value shown is the page reader's too), ``differ`` (it read something else, or capture
    marked the field Check because it and another reader of the page read it differently), ``only`` (only it found
    the value).

    A field's ``sources`` name the readers whose readings make up the value shown (the page reader's as "vlm", as
    the text it was read from, "@ 13% 202.97" say, which is no value to compare) and the other values read
    ("other:<value>": the readers behind it). Capture's reasons say when the page reader and another reader of the
    page disagreed."""
    out: dict[str, Any] = {"agree": [], "differ": [], "only": []}
    if capture is None:
        return out
    for name, result in (capture.fields or {}).items():
        sources = result.sources or {}
        if result.value in (None, ""):
            continue
        others = [str(readers) for source, readers in sources.items() if source.startswith("other:")]
        read_otherwise = any("vlm" in {r.strip() for r in readers.split(",")} for readers in others)
        reasons = getattr(result, "reasons", None) or []
        disagreed = any(str(reason).startswith("the page reader read ") for reason in reasons)
        if "vlm" in sources and not disagreed:
            readers = {s for s in sources if not s.startswith("other:") and s != "computed"}
            out["only" if readers == {"vlm"} else "agree"].append(name)
        elif disagreed or read_otherwise:
            out["differ"].append(name)
    return out


def record_figures(store: Any, layout_source: str, comparison: Any) -> None:
    """Add one reading's figures to the running totals. On digital PDFs ("text": their own text is exact) the share
    read the same is the page reader's accuracy, measured on every invoice it reads; on scans it is how often it
    and OCR agree."""
    total = max(comparison.figures, comparison.first_figures)
    if not total:
        return
    totals = store.get_json(FIGURES_KEY, {})
    kind = "digital" if layout_source == "text" else "scans"
    same, seen = totals.get(kind) or [0, 0]
    totals[kind] = [same + comparison.confirmed, seen + total]
    store.set_setting(FIGURES_KEY, json.dumps(totals))


def figure_totals(store: Any) -> dict[str, tuple[int, int]]:
    """{"digital" | "scans": (figures read the same, figures compared)} so far."""
    totals = store.get_json(FIGURES_KEY, {})
    try:
        return {k: (int(v[0]), int(v[1])) for k, v in totals.items() if isinstance(v, list) and len(v) == 2}
    except (ValueError, TypeError):
        return {}


@dataclass
class ReadOutcome:
    invoice_id: int
    status: str  # done | failed | skipped | postponed
    model: str = ""
    pages: int = 0
    seconds: float = 0.0
    updated: bool = False  # the invoice's proposal now includes the page reader's reading
    auto_approved: bool = False
    message: str = ""
    summary: dict[str, Any] = field(default_factory=dict)
    again: bool = False  # back in line to be read at once: its server's calls moved to the backup (D-180)


def ready(settings: Settings, store: Any) -> tuple[str, str]:
    """(model, why not): the model that reads pages now, or why nothing can be read yet."""
    from . import page_reader

    status = page_reader.reader_status(settings)
    if not status.usable:
        return "", status.note or "OvisOCR2 isn't running in LM Studio"
    if not confirmed(store, status.model):
        return "", self_test(store, status.model)[1].rstrip(".")
    if not store.has_reference():
        try:
            reference_data(store)
        except Exception as exc:  # noqa: BLE001 - no GL accounts anywhere: said plainly, the queue waits
            return "", f"no GL accounts to code with: import them on the GL Accounts page ({exc})"
    return status.model, ""


def reference_data(store: Any) -> Any:
    """The GL accounts, cost centers, tax set-up and policy the invoice is coded with again once its pages are read:
    from the same place ``python -m ap_coder process`` takes them, so an invoice processed from the command line is
    read the same way. The dashboard's database when GL accounts were imported there, else AP_REFERENCE_DIR, the
    data folder's reference folder, or the bundled sample data."""
    if store.has_reference():
        return store.reference_data()
    import argparse

    from ..ops.cli import _load_reference

    blank = argparse.Namespace(coa=None, cost_centers=None, tax_mapping=None, policy=None, db=str(store.path))
    return _load_reference(blank)


def blank_pages(settings: Settings, path: Path) -> tuple[set[int], int]:
    """(the pages, from 1, that OCR or the PDF's text finds (almost) no words on, the pages looked at). A blank page
    isn't shown to the page reader, which makes something up on one. None looked at when OCR isn't installed (a
    scan can't be told from a blank page then) or the file can't be read here. OCR takes seconds a page, the page
    reader minutes. A page OCR failed on (``DocLayout.not_read``) isn't blank: it is shown to the page reader."""
    from ..capture import layout as capture_layout
    from ..core.paths import private_dir

    if not capture_layout.ocr_available():
        return set(), 0
    try:
        with capture_layout.ocr_cache(private_dir() / ".cache" / "ocr"):  # the OCR kept on arrival (B-1344)
            doc = capture_layout.build_layout(path, max_pages=settings.page_reader.max_pages)
    except Exception as exc:  # noqa: BLE001 - the page reader reads every page then, as before
        log.info("%s: pages not checked for blanks (%s)", path.name, exc)
        return set(), 0
    if doc.source == "none":
        return set(), 0
    found = [page for page in doc.pages if page.number not in doc.not_read]  # OCR read them (or the PDF's text)
    return {page.number for page in found if len(page.words) < BLANK_WORDS}, len(doc.pages)


def decided(inv: dict[str, Any]) -> str:
    """Why the page reader leaves this invoice alone, or "": AP has already approved, rejected, parked or edited it,
    and nothing in such an invoice is changed, so reading its pages would only take minutes for nothing."""
    from ..core.store import REVIEW

    if inv.get("status") != REVIEW:
        return f"not read: the invoice is already {inv.get('status') or 'dealt with'}, so nothing in it would change"
    if inv.get("final_output") or inv.get("reviewer") or inv.get("edits"):
        return "not read: the invoice was already edited or decided, so nothing in it would change"
    return ""


class _BetweenPages:
    """A ``should_stop`` for ``page_reader.read_document`` that is heeded between pages only: a page under way is
    finished. The reader asks once before it starts, then once as each page starts (right after ``on_page``) and
    again and again while the page is read; only the first question after ``on_page`` (or before the first page)
    is passed on."""

    def __init__(self, should_stop: Callable[[], bool]) -> None:
        self._should_stop = should_stop
        self._between = True

    def on_page(self, page: int, total: int) -> None:
        self._between = True

    def __call__(self) -> bool:
        if not self._between:
            return False  # a page is being read: it is finished first
        self._between = False
        return bool(self._should_stop())


def read_one(settings: Settings, store: Any, *, cache_dir: Path | None = None, invoice_id: int | None = None,
             should_stop: Callable[[], bool] | None = None, finish_page: bool = False,
             reader: str = "") -> ReadOutcome | None:  # fmt: skip
    """Read the next waiting invoice (or ``invoice_id``) with the page reader and fold the reading in. None when
    nothing is waiting or nothing can be read yet (the queue is left as it is).

    ``should_stop``: when it says stop, the reading stops and the invoice keeps its place in line ("postponed"; the
    pages already read are kept on disk and not read again). ``finish_page``: it is asked between pages only, so a
    page under way is finished first.

    A reading cut off by the model server (LM Studio stopped, the model unloaded, no answer in time) is the server's
    trouble, not the invoice's: it waits in line again ("postponed"), and only after MAX_TRIES such reads does it
    leave the queue as failed. Interrupted (Ctrl+C, the app closing), the invoice goes back in line at once.
    ``reader``: the mark of the reader thread (``reader_mark``; default this process's READER_ID)."""
    with reading_as(reader or READER_ID) as mark:
        return _read_one(settings, store, cache_dir, invoice_id, should_stop, finish_page, mark)


def _read_one(settings: Settings, store: Any, cache_dir: Path | None, invoice_id: int | None,
              should_stop: Callable[[], bool] | None, finish_page: bool, mark: str) -> ReadOutcome | None:  # fmt: skip
    if store.restoring():  # AP is restoring a backup: nothing is taken from a database being replaced
        return None
    model, why = ready(settings, store)
    if not model:
        log.debug("page reader idle: %s", why)
        return None
    row = store.next_page_read(invoice_id, reader=mark)
    if not row:
        return None
    iid = int(row["invoice_id"])
    try:
        # Its heartbeat while it is read (D-171), a laptop on Windows not put to sleep meanwhile (ops/awake.py).
        with stay_awake(), renewed(lambda: store.renew_page_read(iid, mark)) as lost:
            # Taken by another meanwhile (this reader paused past the stale time): it stops (B-1770).
            stop = lost.is_set if should_stop is None else (lambda: lost.is_set() or should_stop())
            return _read_taken(settings, store, row, model, cache_dir, stop, finish_page)
    except Exception as exc:  # noqa: BLE001 - a bug here must not leave the invoice marked as being read for hours
        log.exception("page reader: invoice %s could not be read", iid)
        message = f"{type(exc).__name__}: {exc}"
        store.finish_page_read(iid, "failed", model, 0, 0.0, message, reader=mark)
        return ReadOutcome(iid, "failed", model, message=message)
    except BaseException:  # Ctrl+C, the app closing: back in line, to be read again
        store.finish_page_read(iid, "waiting", model, 0, 0.0, "interrupted before it was read: it is read again",
                               reader=mark)  # fmt: skip
        raise


_QUEUE_STATE = {"skipped": "skipped", "postponed": "waiting", "failed": "failed"}  # outcome → its queue row's


def _end(store: Any, row: dict[str, Any], status: str, model: str, message: str, pages: int = 0,
         seconds: float = 0.0, **kw: Any) -> ReadOutcome:  # fmt: skip
    """A reading of the queue's ``row`` over without a result (``status``: skipped, postponed or failed): its queue
    row says why, while it is still its reader's (B-1770), and so does the outcome."""
    iid = int(row["invoice_id"])
    store.finish_page_read(iid, _QUEUE_STATE[status], model, pages, seconds, message, reader=row["reader"], **kw)
    return ReadOutcome(iid, status, model, pages, seconds, message=message)


def _taken_over(iid: int, model: str) -> ReadOutcome:
    """Another reader took the invoice while this one read it (this one paused past READING_STALE_SECONDS: a VM saved):
    that one's reading is the one folded in, this one's is dropped (B-1770)."""
    message = "not applied: another reader took it over while this one was paused"
    log.info("page reader: invoice %s %s", iid, message)
    return ReadOutcome(iid, "skipped", model, message=message)


def _postpone_or_fail(store: Any, row: dict[str, Any], model: str, pages: int, seconds: float,
                      problem: str, moved: bool = False) -> ReadOutcome:  # fmt: skip
    """A reading the model server cut off: back in line, or failed once it has been cut off MAX_TRIES times.
    ``moved``: its server's breaker moved the calls to the backup meanwhile (D-180): back in line to be read there at
    once, the try not counted (the server failed, not the reading)."""
    from . import page_reader

    page_reader.forget_status()  # the next round asks the server again (it may well be stopped)
    if moved:
        outcome = _end(store, row, "postponed", model, f"{problem}: read again at once on the backup server", pages,
                       seconds)  # fmt: skip
        outcome.again = True
        return outcome
    tries = int(row.get("tries") or 0) + 1
    if tries >= MAX_TRIES:
        message = (f"the model server cut the reading off {tries} times ({problem}); read it again from the invoice "
                   "(Add it to OvisOCR2's queue) once LM Studio is running with the model loaded")  # fmt: skip
        return _end(store, row, "failed", model, message, pages, seconds, tries=tries)
    message = f"{problem}: read again later (try {tries} of {MAX_TRIES})"
    return _end(store, row, "postponed", model, message, pages, seconds, tries=tries)


def _read_taken(settings: Settings, store: Any, row: dict[str, Any], model: str, cache_dir: Path | None,
                should_stop: Callable[[], bool] | None, finish_page: bool) -> ReadOutcome:  # fmt: skip
    """``read_one`` on the invoice it took from the queue (marked as being read)."""
    from ..capture.transcript import made_up
    from ..capture.workflow import AUTONOMOUS_REVIEWER, has_draft
    from . import page_reader
    from .figures import compare_figures, first_pages
    from .pipeline import InvoicePipeline
    from .pipeline import _meta as pipeline_meta

    iid = int(row["invoice_id"])
    inv = store.get_invoice(iid)
    identity = store.row_identity(iid)  # its reading is written onto this invoice only (a restore may come between)
    path = Path((inv or {}).get("source_path") or "")
    if inv is None or not path.exists():
        return _end(store, row, "skipped", model, "the invoice or its file is gone")
    why_not = decided(inv)
    if why_not:
        return _end(store, row, "skipped", model, why_not)
    problem = page_reader.load_reader(settings, model)
    if problem:  # not enough memory, most often: it stays in the queue, asked again later
        return _end(store, row, "postponed", model, problem)
    blank, checked = blank_pages(settings, path)
    if checked and len(blank) >= checked:
        message = "not read: OCR found no words on its pages, so there is nothing for the page reader to read"
        return _end(store, row, "skipped", model, message)
    t0 = time.perf_counter()
    stop, on_page = should_stop, None
    if should_stop is not None and finish_page:
        stop = _BetweenPages(should_stop)
        on_page = stop.on_page
    extra = {"blank_pages": blank} if blank else {}
    breaker, began = page_reader.reader_failover(settings), time.time()

    def moved() -> bool:  # the calls left the server this reading began on (D-180)
        return breaker is not None and breaker.left_since() > began

    try:
        reading = page_reader.read_document(settings, path, model=model, on_page=on_page, should_stop=stop, **extra)
    except page_reader.PageReaderError as exc:  # the server failed, the page was blank, the model looped twice
        message = f"{type(exc).__name__}: {exc}"
        if exc.temporary:
            return _postpone_or_fail(store, row, model, 0, time.perf_counter() - t0, str(exc), moved())
        store.finish_page_read(iid, "failed", model, 0, time.perf_counter() - t0, message, reader=row["reader"])
        return ReadOutcome(iid, "failed", model, message=message)
    if not store.renew_page_read(iid, row["reader"]):  # another took it meanwhile: it reads it (B-1770)
        return _taken_over(iid, model)
    seconds = sum(reading.seconds) if reading.seconds else time.perf_counter() - t0
    if reading.stopped:  # asked to stop (time is up, the app is closing): it keeps its place in line
        message = f"stopped after {len(reading.pages)} of {reading.page_count or '?'} page(s): read again later"
        return _end(store, row, "postponed", model, message, len(reading.pages), seconds)
    # A page OCR found blank, or one the model wrote only a page number or a pangram for, is read as blank: nothing
    # on it is taken from the page reader alone. One OCR found words on was not read by the page reader at all.
    not_read = sum(1 for number, text in enumerate(reading.pages, start=1) if number not in blank and made_up(text))
    reading.pages = ["" if number in blank or made_up(text) else text
                     for number, text in enumerate(reading.pages, start=1)]  # fmt: skip
    if reading.error and reading.temporary:  # LM Studio stopped, the model unloaded: read again later
        return _postpone_or_fail(store, row, model, len(reading.pages), seconds, reading.error, moved())
    if not reading.complete or not any(p.strip() for p in reading.pages):  # only a reading of every page is used
        message = reading.error or (
            "the page reader found nothing to read"
            if len(reading.pages) >= reading.page_count
            else f"the page reader read {len(reading.pages)} of {reading.page_count} page(s)"
        )
        return _end(store, row, "failed", model, message, len(reading.pages), seconds)

    if store.restoring() or store.row_identity(iid) != identity:
        return _restored(iid, model)
    pipeline = InvoicePipeline(settings, reference_data(store), cache_dir=cache_dir, store=store)
    # The invoice is in the store already: its own row isn't a duplicate of it, nor counted in its vendor's history.
    result = pipeline.process(path, page_text=reading.pages, save=False, invoice_id=iid,
                              pages_read=len(reading.pages) - not_read)  # fmt: skip
    if result.error or result.output is None or result.report is None:
        message = result.error or "the invoice could not be read again"
        return _end(store, row, "failed", model, message, len(reading.pages), seconds)
    if store.restoring() or store.row_identity(iid) != identity:
        return _restored(iid, model)
    if not store.renew_page_read(iid, row["reader"]):  # still its own (five minutes more): folded in once (B-1770)
        return _taken_over(iid, model)
    summary = agreement(result.capture)
    # Only the pages the page reader read (at most AP_PAGE_READER_MAX_PAGES) are compared with OCR's.
    first = first_pages(result.extraction.content if result.extraction else "", len(reading.pages))
    figures = compare_figures(first, "\n\n".join(reading.pages))
    layout_source = result.capture.layout_source if result.capture is not None else ""
    if not reading.cached:  # a page read again from the cache is not counted twice
        record_figures(store, layout_source, figures)
    meta = pipeline_meta(result)
    meta["page_reader"] = {"model": model, "pages": len(reading.pages), "seconds": round(seconds, 1),
                           "cached": reading.cached, "at": dt.datetime.now().isoformat(timespec="seconds"),
                           "figures": figures.to_dict(), **{k: sorted(v) for k, v in summary.items()},
                           **({"chat_model": result.header_model} if result.header_model else {})}  # fmt: skip
    capture = result.capture.to_dict() if result.capture is not None else None
    updated = store.replace_proposal(iid, result.output, result.report.to_dict(), capture, meta, expect=identity)
    outcome = ReadOutcome(iid, "done", model, len(reading.pages), seconds, updated, summary=summary)
    # A person's unapproved corrections on it (a draft, D-86): the reading replaces the proposal, but nothing is
    # approved over their work (B-953); nor while the chat model that read its header too isn't trusted (D-180).
    untrusted = chat_trust(store, result.header_model) if updated and result.autonomy.get("auto") else ""
    if updated and result.autonomy.get("auto") and not untrusted and not has_draft(store, iid):
        try:
            store.approve_invoice(iid, result.output, AUTONOMOUS_REVIEWER, login="ap-coder")
            outcome.auto_approved = True
        except (KeyError, ValueError) as exc:  # approved or rejected meanwhile
            log.info("invoice %s: not approved automatically (%s)", iid, exc)
    if updated and untrusted:
        outcome.message = f"the proposal now includes the page reader's reading; not approved: {untrusted}"
    else:
        outcome.message = (
            "the proposal now includes the page reader's reading"
            if updated
            else "not applied: the invoice was already edited or decided, so nothing in it changed"
        )
    store.finish_page_read(iid, "done", model, len(reading.pages), seconds, "" if updated else outcome.message,
                           reader=row["reader"])  # fmt: skip
    return outcome


def _restored(iid: int, model: str) -> ReadOutcome:
    """The database was restored while the invoice was read: the reading is dropped and the queue left as the backup
    has it (an invoice waiting there is read again)."""
    message = "not applied: a backup was restored while it was read"
    log.info("page reader: invoice %s %s", iid, message)
    return ReadOutcome(iid, "skipped", model, message=message)


def chat_again(settings: Settings, store: Any, *, cache_dir: Path | None = None) -> ReadOutcome | None:
    """An invoice whose arrival put off the chat model's accounts (D-168) and that no page read will ask again for (a
    text file; one in line while the page reader can't read: ``Store.take_chat_deferred``) coded again, the chat model
    asked with no arrival limit as the page reader's pass asks, into its proposal while nobody has worked on it nor
    has it open, and approved as touchless processing would have (B-1765). None when none waits. A revision of the
    invoice (``chat_coded_again``): a review screen open on it (a laptop keeps nothing of who has it open) is out of
    date, says so, and saves nothing over it, as after Azure's reading again (B-3040)."""
    from ..capture.workflow import AUTONOMOUS_REVIEWER, has_draft
    from .pipeline import InvoicePipeline
    from .pipeline import _meta as pipeline_meta

    if store.restoring():
        return None
    iid = store.take_chat_deferred()
    if iid is None and not ready(settings, store)[0]:
        iid = store.take_chat_deferred(in_line_too=True)
    if iid is None:
        return None
    inv = store.get_invoice(iid)
    identity = store.row_identity(iid)
    path = Path((inv or {}).get("source_path") or "")
    if inv is None or not path.exists():
        return ReadOutcome(iid, "skipped", message="the invoice or its file is gone")
    pipeline = InvoicePipeline(settings, reference_data(store), cache_dir=cache_dir, store=store)
    pipeline.arrival_seconds = 0.0  # no arrival limit: AP_LLM_TIMEOUT_SECONDS, as the page reader's pass asks
    result = pipeline.process(path, save=False, invoice_id=iid)
    if result.error or result.output is None or result.report is None:
        return ReadOutcome(iid, "failed", message=result.error or "the invoice could not be coded again")
    if store.restoring() or store.row_identity(iid) != identity:
        return _restored(iid, "")
    capture = result.capture.to_dict() if result.capture is not None else None
    updated = store.replace_proposal(iid, result.output, result.report.to_dict(), capture, pipeline_meta(result),
                                     expect=identity, unless_in_use=True, action="chat_coded_again")  # fmt: skip
    # opened, or a draft kept, while the model was asked: asked again once it is free (B-3042)
    again = not updated and store.give_back_chat_deferred(iid, expect=identity)
    outcome = ReadOutcome(iid, "done", updated=updated, message="the chat model asked again" if updated else
                          "not applied yet: someone has it open or keeps a draft of it" if again else
                          "not applied: the invoice was already edited or decided")  # fmt: skip
    untrusted = chat_trust(store, result.header_model) if updated and result.autonomy.get("auto") else ""
    if untrusted:
        outcome.message += f"; not approved without a person: {untrusted}"
    if updated and result.autonomy.get("auto") and not untrusted and not has_draft(store, iid):
        try:
            store.approve_invoice(iid, result.output, AUTONOMOUS_REVIEWER, login="ap-coder")
            outcome.auto_approved = True
        except (KeyError, ValueError) as exc:  # approved or rejected meanwhile
            log.info("invoice %s: not approved automatically (%s)", iid, exc)
    return outcome


def run_queue(settings: Settings, store: Any, *, minutes: float = 30.0, cache_dir: Path | None = None,
              on_result: Callable[[ReadOutcome], None] | None = None) -> list[ReadOutcome]:  # fmt: skip
    """Read waiting invoices until the queue is empty or ``minutes`` have passed (a page under way is finished; an
    invoice whose pages aren't all read by then keeps its place in line, its pages read so far kept). For
    ``python -m ap_coder read-pages`` and a scheduled overnight run."""
    release_interrupted(store)
    deadline = time.monotonic() + minutes * 60
    done: list[ReadOutcome] = []
    while time.monotonic() < deadline:
        outcome = read_one(settings, store, cache_dir=cache_dir, should_stop=lambda: time.monotonic() > deadline,
                           finish_page=True)  # fmt: skip
        if outcome is None or outcome.status == "postponed":
            if outcome is not None and on_result:
                on_result(outcome)
            break
        done.append(outcome)
        if on_result:
            on_result(outcome)
    return done


# --- Who is reading: an invoice whose reader is gone goes back in line -------------------------------------------


def reader_alive(reader: str) -> bool:
    """Whether the process that marked an invoice as being read (``READER_ID``) is still reading it. A mark of this
    process's stands while one of its reader threads reads under it (``reading_as``), else it is left over (a
    reading cut short); another process's mark stands while that process runs (``read-pages`` beside the dashboard)
    and has the start the mark noted (another start: the process id is now another program's)."""
    pid, _, rest = (reader or "").partition(":")
    started = rest.partition(":")[2]  # "" in a mark of an older AP Coder: judged by its process id alone
    try:
        number = int(pid)
    except ValueError:
        return False  # marked by an older AP Coder, or not at all
    if number == os.getpid():
        with _READING_LOCK:
            return reader in _READING
    if not _pid_alive(number):
        return False
    now = _process_started(number) if started else ""
    return not now or now == started  # another start: its process id is now another program's


def release_interrupted(store: Any) -> int:
    """Put back in line the invoices marked as being read by a process that was closed or killed part way (the
    dashboard stopped, Ctrl+C on read-pages, the computer restarted): they are read again at once, not after
    hours. Called between readings only. Never raises."""
    try:
        released = store.release_page_reads(reader_alive) + store.release_verifications(reader_alive)
    except Exception as exc:  # noqa: BLE001 - a locked database: the stale-read rule still frees them later
        log.info("page reader: interrupted reads not checked (%s)", exc)
        return 0
    if released:
        log.info("page reader: %d interrupted read(s) or review(s) put back in line", released)
    return released


class BackgroundReader(threading.Thread):
    """Reads waiting invoices one at a time while the dashboard runs. Settings are read again each round, so a
    change in LM Studio (OvisOCR2 downloaded, loaded) is found without a restart. Before the first invoice it runs
    OvisOCR2's self-test on its own when that model has none that passed (``self_test_if_due``). While the page
    reader is tested it waits: two readings at once would each take twice as long.

    With ``llm_parallel`` above 1 (D-111) it starts that many readers in all, each taking the next invoice in line
    (the queue's claim is one row changed, so no two take the same one) under a mark of its own (``reader_mark``);
    only the first runs the self-test. The number is read when it starts (a change applies at the next start).

    The AI reviewer shares each reader's thread, so the two never ask the model server at once. On a laptop it
    reviews when the page reader has nothing to read, as before (one LM Studio there may hold one model at a time). On
    the company server it takes every other turn while both have work (D-171): under a backlog of pages, the invoices
    read are reviewed meanwhile, and touchless processing approves those it waited on, instead of all after the
    backlog."""

    def __init__(self, settings_factory: Callable[[], Settings], store_factory: Callable[[], Any],
                 cache_dir: Path | None = None, slot: int = 0) -> None:  # fmt: skip
        super().__init__(name=f"ap-coder-page-reader{'-' + str(slot) if slot else ''}", daemon=True)
        self.slot, self.mark = slot, reader_mark(slot)
        self.helpers: list[BackgroundReader] = []  # the other readers (the first reader's, with llm_parallel)
        self._settings_factory = settings_factory
        self._store_factory = store_factory
        self._store: Any = None  # the store, built at the first round (a Store() runs the schema and its upgrade)
        self._cache_dir = cache_dir
        self._halt = threading.Event()
        self.last: ReadOutcome | None = None
        self.last_test: dict[str, Any] | None = None  # the self-test it ran on its own, when it ran one
        self._reviews_next = False  # the company server: the AI reviewer's turn, the page reader having read (D-171)

    def stop(self) -> None:
        self._halt.set()
        for helper in self.helpers:
            helper.stop()

    def join(self, timeout: float | None = None) -> None:
        deadline = None if timeout is None else time.monotonic() + timeout
        super().join(timeout)
        for helper in self.helpers:
            helper.join(None if deadline is None else max(0.0, deadline - time.monotonic()))

    def _ask_again(self, settings: Settings, store: Any) -> bool:
        """With nothing to read: the chat model asked again for an invoice whose arrival put it off and that no page
        read will ask for (``chat_again``, B-1765). Whether there was one."""
        try:
            outcome = chat_again(settings, store, cache_dir=self._cache_dir)
        except Exception:  # noqa: BLE001 - an extra, as the reviewer is: never the page reader's undoing
            log.exception("asking the chat model again failed")
            return False
        if outcome is None:
            return False
        log.info("chat model asked again: invoice %s %s (%s)", outcome.invoice_id, outcome.status, outcome.message)
        return True

    def _review_one(self, settings: Settings, store: Any) -> float | None:
        """The AI reviewer reviews the next invoice in line (verifier.py), here in the same thread so the two never
        ask LM Studio at once. The pause before the next round; None when nothing waits for it."""
        from . import verifier

        try:
            # With OvisOCR2 running, an invoice it hasn't read yet waits: it is reviewed as the page reader leaves it.
            after = bool(ready(settings, store)[0])
            mark = {"reader": self.mark} if self.slot else {}  # (the first reader marks with READER_ID, as before)
            outcome = verifier.verify_one(settings, store, after_page_reader=after, **mark)
        except Exception:  # noqa: BLE001 - the reviewer is an extra: never the page reader's undoing
            log.exception("AI reviewer round failed")
            return OFF_SECONDS
        if outcome is None:
            return None
        log.info("AI reviewer: invoice %s %s (%s round(s), %.0f s)", outcome.invoice_id, outcome.status,
                 outcome.rounds, outcome.seconds)  # fmt: skip
        return OFF_SECONDS if outcome.status == "postponed" and not outcome.again else 0.0

    def run(self) -> None:
        if not self.slot:
            try:
                parallel = int(self._settings_factory().llm.parallel)
            except Exception:  # noqa: BLE001 - one reader, as before
                parallel = 1
            for slot in range(1, max(1, parallel)):
                helper = BackgroundReader(self._settings_factory, self._store_factory, self._cache_dir, slot)
                self.helpers.append(helper)
                helper.start()
        settings: Settings | None = None
        while not self._halt.is_set():
            pause = IDLE_SECONDS
            try:
                settings = self._settings_factory()
                store = self._store = self._store or self._store_factory()  # built once, then reused
                release_interrupted(store)  # between readings: a mark of this process's is left over too
                if test_under_way(store):
                    pause = IDLE_SECONDS
                else:
                    tested = self_test_if_due(settings, store) if not self.slot else None
                    if tested is None and not self.slot:  # the chat model's own, once it is another (D-180)
                        tested = chat_test_if_due(settings, store)
                    if tested is not None:  # the test took the round; reading starts next round when it passed
                        self.last_test = tested
                        pause = 0.0 if tested.get("ok") else OFF_SECONDS
                    else:
                        pause = self._round(settings, store)
            except Exception:  # never let the thread die: the next round tries again
                log.exception("page reader round failed")
                pause = OFF_SECONDS
            self._pause(pause, settings)

    def _pause(self, seconds: float, settings: Settings | None) -> None:
        """Wait ``seconds`` before the next round, or until a model server's breaker moved the calls to its backup
        (D-180): what failed on the primary is read or reviewed again on the backup at once."""
        from . import local_llm, page_reader

        breakers = []
        if settings is not None and seconds > 1:
            breakers = [b for b in (page_reader.reader_failover(settings), local_llm.chat_failover(settings.llm)) if b]
        if not breakers:
            self._halt.wait(seconds)
            return
        left = [b.left_since() for b in breakers]
        deadline = time.monotonic() + seconds
        while not self._halt.wait(min(1.0, max(0.0, deadline - time.monotonic()))):
            if time.monotonic() >= deadline or [b.left_since() for b in breakers] != left:
                return

    def _round(self, settings: Settings, store: Any) -> float:
        """One invoice read, or reviewed: on the company server the AI reviewer's turn after each one read, while it
        has one (D-171); else the page reader's, the reviewer's when it has nothing. The pause before the next: none
        after the reviewer's turn, even when the chat model didn't answer (the page reader reads on meanwhile)."""
        from ..ops.offline import server_mode

        reviews_next, self._reviews_next = self._reviews_next, False
        if reviews_next and self._review_one(settings, store) is not None:
            return 0.0
        outcome = read_one(settings, store, cache_dir=self._cache_dir, should_stop=self._halt.is_set,
                           **({"reader": self.mark} if self.slot else {}))  # fmt: skip
        if outcome is None:
            if self._ask_again(settings, store):  # an arrival's accounts no page read asks again for (B-1765)
                return 0.0
            pause = self._review_one(settings, store)
            return IDLE_SECONDS if pause is None else pause
        self.last = outcome
        log.info("page reader: invoice %s %s (%s page(s), %.0f s)", outcome.invoice_id, outcome.status,
                 outcome.pages, outcome.seconds)  # fmt: skip
        if outcome.status == "postponed":
            return 0.0 if outcome.again else OFF_SECONDS
        self._reviews_next = server_mode()
        return 0.0


_background: BackgroundReader | None = None
_background_lock = threading.Lock()


def start_background(settings_factory: Callable[[], Settings], store_factory: Callable[[], Any],
                     cache_dir: Path | None = None) -> BackgroundReader:  # fmt: skip
    """The dashboard's page-reader thread, started once per process."""
    global _background
    with _background_lock:
        if _background is None or not _background.is_alive():
            _background = BackgroundReader(settings_factory, store_factory, cache_dir)
            _background.start()
        return _background


# --- Testing the page reader, in the background -----------------------------------------------------------------
# The test reads the two pages of a sample invoice: 4 to 20 minutes on a laptop CPU. It runs in a thread of its own,
# so closing the browser or leaving the page loses nothing: its result is kept as its model's when it finishes. One
# test at a time, on this computer: the one under way is noted in the database (TESTING_KEY) with its process, so
# a second one (another browser tab, read-pages --test) waits, and the page shows its progress.

_test_lock = threading.Lock()
_testing_here = threading.Event()  # this process is testing the page reader now


def test_under_way(store: Any) -> dict[str, Any] | None:
    """The test of the page reader under way on this computer: {model, started, updated, pid, pages, done}, or
    None. A test whose process is gone (the dashboard was closed during it), or whose mark was not renewed for
    ``TEST_STALE_HOURS`` (its process id now another program's), is not under way."""
    testing = store.get_json(TESTING_KEY)
    if not isinstance(testing, dict):
        return None
    if testing.get("reader") == READER_ID:  # this process's: under way until its test ends
        return testing if _testing_here.is_set() else None
    if not reader_alive(str(testing.get("reader") or "")):
        return None
    try:
        noted = dt.datetime.fromisoformat(str(testing.get("updated") or testing.get("started")))
    except ValueError:
        return None  # no time noted: nothing says it is still under way
    return testing if dt.datetime.now() - noted < dt.timedelta(hours=TEST_STALE_HOURS) else None


test_under_way.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def _test_record(result: Any, model: str) -> dict[str, Any]:
    record = dataclasses.asdict(result)
    record["model"] = record.get("model") or model
    record["when"] = record.get("when") or dt.datetime.now().isoformat(timespec="minutes")
    return record


def run_test(settings: Settings, store: Any, model: str,
             on_page: Callable[[int, int], None] | None = None) -> dict[str, Any] | None:  # fmt: skip
    """Test ``model`` on the test invoice here and now (``read-pages --test``), noted as under way meanwhile, and
    keep the result as its model's. None when another test is under way."""
    with _test_lock:
        if test_under_way(store):
            return None
        _testing_here.set()
        started = _mark_test(store, model, 0, 0)
    return _test(settings, store, model, started, on_page)


run_test.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def start_test(settings: Settings, store: Any, model: str) -> bool:
    """Test ``model`` on the test invoice in a thread of its own; the result is kept as its model's when it
    finishes, whatever the browser does meanwhile. False when a test is already under way (only one at a time)."""
    with _test_lock:
        if test_under_way(store):
            return False
        _testing_here.set()
        started = _mark_test(store, model, 0, 0)
        threading.Thread(target=_test, args=(settings, store, model, started, None), daemon=True,
                         name="ap-coder-page-reader-test").start()  # fmt: skip
    return True


start_test.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def self_test_if_due(settings: Settings, store: Any,
                     on_page: Callable[[int, int], None] | None = None) -> dict[str, Any] | None:  # fmt: skip
    """Run OvisOCR2's self-test here and now when it is due (``self_test_due``: LM Studio has the model and it has no
    test that passed, never tested or failed a day ago), and keep the result as its model's. None when no test was
    run: no model, it passed already, a failure is too recent to try again, or another test is under way."""
    from . import page_reader

    status = page_reader.reader_status(settings)
    if not status.usable or not self_test_due(store, status.model):
        return None
    log.info("page reader: %s has no self-test that passed; testing it before reading invoices", status.model)
    return run_test(settings, store, status.model, on_page)


# --- The chat model's self-test (D-180) -----------------------------------------------------------------------------
# The chat model decides touchless approvals too: the AI reviewer's agreement approves an invoice held for it, and its
# reading of a header is one of the readers that must agree. It is trusted when it is the chat model AP Coder first
# ran with, or once it read the page reader's test invoice right: the header of the same scanned pages, compared with
# the same answers by the same rule (``page_reader._verdict``). A model LM Studio swapped in, or the backup server's
# own, is tested on its own (``chat_test_if_due``, in the first reader's round); until it passed, the AI reviewer
# waits and nothing is approved without a person after a reading.


def chat_tests(store: Any) -> dict[str, Any]:
    """{"first": the chat model AP Coder first ran with ("" before any), "models": {model: its last test}}."""
    saved = store.get_json(CHAT_TEST_KEY, {})
    saved = saved if isinstance(saved, dict) else {}
    models = saved.get("models") if isinstance(saved.get("models"), dict) else {}
    return {"first": str(saved.get("first") or ""),
            "models": {str(m): t for m, t in models.items() if isinstance(t, dict)}}  # fmt: skip


def chat_trust(store: Any, model: str) -> str:
    """Why the chat model ``model`` isn't trusted for touchless approval, in plain words ("" when it is, and with no
    model). The first one ever asked here is noted as the one AP Coder was qualified with."""
    if not model:
        return ""
    tests = chat_tests(store)
    if not tests["first"]:
        store.set_setting(CHAT_TEST_KEY, json.dumps({**tests, "first": model}))
        return ""
    test = tests["models"].get(model)
    if model == tests["first"] or (test and test.get("ok")):
        return ""
    head = f"the chat model is now {model}, not {tests['first']}, which AP Coder was qualified with"
    if test is None:
        return f"{head}: it is trusted once it reads the self-test's invoice right (it does so on its own)"
    when = str(test.get("when") or "")[:16].replace("T", " ")
    problem = str(test.get("problem") or "").strip().rstrip(".")
    return f"{head}: it failed its self-test on {when}" + (f" ({problem})" if problem else "")


def chat_model_in_use(settings: Settings) -> str:
    """The chat model AP Coder asks now, on the server in use ("" when none answers)."""
    from . import local_llm

    if local_llm.resolve_provider(settings) != "local":
        return ""
    llm = local_llm.serving_llm(settings.llm)
    return llm.model or local_llm.check_server(llm).model


def chat_sees_pages(settings: Settings, model: str) -> bool:
    """Whether ``model``, the chat model in use, can see pages. One that can't reads no header, reviews nothing and
    its accounts always go to a person: it decides nothing touchless, so it is neither kept back nor tested."""
    from . import local_llm

    llm = local_llm.serving_llm(settings.llm)
    return local_llm.sees_pages(llm, local_llm.check_server(llm), model)


def chat_untrusted(settings: Settings, store: Any) -> str:
    """``chat_trust`` of the chat model in use: why nothing it took part in is approved without a person now ("" for
    one that can't see pages: ``chat_sees_pages``)."""
    try:
        model = chat_model_in_use(settings)
        why = chat_trust(store, model)  # (the first one asked is noted, whichever it is)
        return why if why and chat_sees_pages(settings, model) else ""
    except Exception as exc:  # noqa: BLE001 - not known: nothing approved on it this time
        return f"the chat model's self-test couldn't be looked up ({type(exc).__name__})"


def header_untrusted(store: Any, meta: dict[str, Any] | None) -> str:
    """``chat_trust`` of the chat model that read the invoice's header from its pages in the page reader's pass (its
    ``meta``): why a check agreeing approves nothing without a person yet ("" when none read it, or it is trusted)."""
    return chat_trust(store, str(((meta or {}).get("page_reader") or {}).get("chat_model") or ""))


def chat_test_due(store: Any, model: str, now: dt.datetime | None = None) -> bool:
    """Whether ``model``'s self-test runs on its own now: it isn't trusted, and was never tested, or failed its last
    test a day ago or more (an hour, when the test read nothing)."""
    if not model or not chat_trust(store, model):
        return False
    test = chat_tests(store)["models"].get(model)
    age = None if test is None else _test_age_hours(test, now)
    if test is None or age is None:
        return True
    return age >= (RETEST_UNREAD_HOURS if not test.get("fields_total") else RETEST_HOURS)


def test_chat_model(settings: Settings, store: Any) -> dict[str, Any]:
    """The chat model in use reads the page reader's test invoice (``page_reader.test_pages``: the same scanned pages)
    as it reads every invoice's header (``inference.read_header``), compared with its answers by the page reader's
    rule. Never raises for a server problem: the record says it."""
    import types

    from . import page_reader
    from .imaging import PageImage
    from .inference import CodingError, InvoiceCoder, read_header

    record: dict[str, Any] = {"model": "", "ok": False, "seconds": 0.0, "rows": [], "fields_right": 0,
                              "fields_total": 0, "when": dt.datetime.now().isoformat(timespec="minutes"),
                              "problem": "", "server": ""}  # fmt: skip
    started = time.monotonic()
    try:
        coder = InvoiceCoder(settings, reference_data(store), provider="local")
        record["model"] = coder._prepare_local()
        record["server"] = coder._llm().base_url
        if not coder.profile.supports_vision:
            record["problem"] = f"{record['model']} can't see pages, so it can't read the test invoice"
            return record
        truth = json.loads(page_reader.TEST_TRUTH.read_text(encoding="utf-8"))
        pages = page_reader.test_pages(page_reader.OVIS)
        values = read_header(coder, [PageImage(n, "image/png", png) for n, png in enumerate(pages, start=1)])
    except (CodingError, OSError, ValueError) as exc:
        record.update(seconds=round(time.monotonic() - started, 1), problem=f"The test stopped: {exc}")
        return record
    rows = page_reader._compare(truth, {k: [types.SimpleNamespace(value=v)] for k, v in values.items()})
    ok, verdict = page_reader._verdict(rows)
    record.update(ok=ok, rows=rows, fields_right=sum(1 for r in rows if r["match"]), fields_total=len(rows),
                  problem=verdict, seconds=round(time.monotonic() - started, 1))  # fmt: skip
    return record


test_chat_model.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def chat_test_if_due(settings: Settings, store: Any) -> dict[str, Any] | None:
    """Test the chat model in use here and now when it is due (``chat_test_due``), and keep the result as its model's.
    None when no test was run."""
    model = chat_model_in_use(settings)
    if not chat_test_due(store, model) or not chat_sees_pages(settings, model):
        return None
    log.info("chat model: %s is not the one AP Coder was qualified with; testing it on the test invoice", model)
    record = test_chat_model(settings, store)
    record["model"] = record["model"] or model
    tests = chat_tests(store)
    tests["models"][record["model"]] = record
    store.set_setting(CHAT_TEST_KEY, json.dumps(tests))
    store.log_event("chat_model_tested", detail={k: record.get(k) for k in
                    ("model", "ok", "fields_right", "fields_total", "seconds", "server")})  # fmt: skip
    return record


def page_seconds(settings: Settings, model: str = "") -> float | None:
    """How long OvisOCR2 takes a page on this computer (invoices and self-tests read so far), or None before the
    first page."""
    from . import page_reader

    return page_reader.page_seconds_estimate(settings, model=model or None)


def wait_seconds(settings: Settings, store: Any, model: str = "", invoice_id: int | None = None) -> float | None:
    """About how long until the page reader has read the whole queue (or, with ``invoice_id``, that invoice): the
    rounds of its ``llm_parallel`` readers to read them (those ahead of it, then itself) times the pages an invoice has
    had so far, times the time a page takes on this computer, plus the self-test's pages while it hasn't passed. None
    before a page time is measured, or when ``invoice_id`` isn't waiting."""
    seconds = page_seconds(settings, model)
    if seconds is None:
        return None
    readers = max(1, int(settings.llm.parallel or 1))  # each reads one invoice at a time (``BackgroundReader``)
    try:
        if invoice_id is not None:
            read = store.page_read(invoice_id) or {}
            if read.get("status") not in ("waiting", "reading"):
                return None
            invoices = store.page_reads_ahead(invoice_id) // readers + 1  # its round: those ahead, then itself
        else:
            invoices = -(-store.page_reads_waiting() // readers)  # the rounds to read them all
        pages = store.page_read_pages_average() or 1.0
        test_pages = 0 if not model or confirmed(store, model) else TEST_PAGES
    except Exception as exc:  # noqa: BLE001 - an estimate is a courtesy
        log.debug("page reader: no estimate (%s)", exc)
        return None
    return round((invoices * pages + test_pages) * seconds, 1)


def _mark_test(store: Any, model: str, done: int, pages: int, started: str = "") -> str:
    now = dt.datetime.now().isoformat(timespec="seconds")
    started = started or now
    store.set_setting(TESTING_KEY, json.dumps({"model": model, "started": started, "updated": now, "pid": os.getpid(),
                                               "reader": READER_ID, "done": done, "pages": pages}))  # fmt: skip
    return started


def _test(settings: Settings, store: Any, model: str, started: str,
          on_page: Callable[[int, int], None] | None) -> dict[str, Any]:  # fmt: skip
    """The test itself: read, compare, keep the result (as its model's) and clear the mark. Never raises for a
    reading problem; the mark is cleared whatever happens."""
    from . import page_reader

    def progress(number: int, total: int) -> None:
        try:
            _mark_test(store, model, number - 1, total, started)
        except Exception as exc:  # noqa: BLE001 - the progress shown is a courtesy
            log.debug("page reader test: progress not noted (%s)", exc)
        if on_page:
            on_page(number, total)

    try:
        try:
            with stay_awake():  # (10 to 20 minutes on a laptop: Windows would put it to sleep meanwhile)
                result = page_reader.test_reader(settings, model=model, on_page=progress)
            record = _test_record(result, model)
        except Exception as exc:  # noqa: BLE001 - a bug must not lose the test silently
            log.exception("page reader test failed")
            record = {"model": model, "ok": False, "seconds": 0.0, "rows": [], "fields_right": 0, "fields_total": 0,
                      "when": dt.datetime.now().isoformat(timespec="minutes"),
                      "problem": f"The test stopped: {type(exc).__name__}: {exc}"}  # fmt: skip
        save_test(store, record)
        store.log_event("page_reader_tested", detail={k: record.get(k) for k in
                        ("model", "ok", "fields_right", "fields_total", "seconds")})  # fmt: skip
        return record
    finally:
        _testing_here.clear()
        try:
            store.set_setting(TESTING_KEY, "")
        except Exception as exc:  # noqa: BLE001 - a mark left behind is ignored once this process is gone
            log.warning("page reader test: couldn't clear the mark (%s)", exc)
