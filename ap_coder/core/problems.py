"""The problems log: what went wrong while AP Coder worked with nobody watching (a loop in the background, a scheduled
watch, the shared laptop's server), kept so a person sees it, and gone once it works again or that work is switched
off (D-435). Its table is the store's ``problems`` (``core/store/problems.py``); each kind's words are here (``KINDS``).

* ``went_wrong(store, kind, n=0)``: called from a loop's ``except`` (or where it found something it could not do),
  after its own handling. ``works_again(store, kind)``: called where the same work succeeds. ``store`` is a ``Store``
  or the path of its database file (a process that has no Store: only a database of this version there is written
  to, never made, brought up to date or waited for 30 s as a Store would).
* **No text is ever written:** there is no parameter for one and the table has no column for one. ``kind`` must be a
  key of ``KINDS`` (anything else is ignored), ``n`` a whole number (anything else is kept as 0). Every word a person
  reads is a sentence below, filled in with ``n``, a time and a page's name.
* **It never adds a failure to the one it records:** it never raises, logs at DEBUG at most (the kind and the
  exception's class, never its text), does nothing while a backup is being restored, and asks SQLite to wait
  ``BRIEF_WAIT_MS`` for another writer (about 0.2 s, longer on Windows; never a Store's 30 s), on a connection of its
  own (``Store.note_problem``): so a failure inside a caller's transaction that has already written is not written
  then (that transaction holds the only write lock): it is counted here and written with the next write allowed, if
  one comes.
* **At most one write a minute a kind** (``WRITE_EVERY``): the first failure is written at once, those after it are
  counted here and written with the next one allowed. ``works_again`` writes only when this process wrote the kind,
  or a look (once a minute at most) finds it open; it also lets the next failure be written at once (a kind several
  processes write: once nothing is open, cleared here or by another process).
* **Shown** (``shown``, ``summary``: the Problems card, the doctor and ``/readyz``) once a kind failed ``after`` times
  in a row, while it still applies: no longer than ``kept_days`` after its last failure for work that may simply not
  be run any more, and only while the condition the module owning its setting gave it holds (``applies_while``:
  ``core`` reads no layer above it, ``tests/meta/test_core_imports.py``).
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ui import plural

log = logging.getLogger(__name__)

WRITE_EVERY = 60.0  # seconds: a kind is written at most this often by one process
QUIET_SECONDS = 120  # a kind several processes write is cleared only once none failed for this long
# The pages a sentence names, as a set-up that renamed none calls them (``shown``'s ``pages``: the set-up's own).
PAGES = {"exports": "Exports", "process": "Add invoices", "review": "To review"}
_INT64 = 2**63


@dataclass(frozen=True)
class Kind:
    """What a kind of problem says: ``title`` (what went wrong), ``todo`` (what it means and what to do), ``short``
    (its name in the doctor's line). Their ``{n <word>}`` is ``n`` with the word ("3 files"); ``{exports}``,
    ``{process}``: a page's name. ``after``: failures in a row before it is shown; ``shared``: written by several
    processes (cleared after QUIET_SECONDS with none); ``kept_days``: not shown once its last failure is older (0:
    while it is open)."""

    title: str
    todo: str
    short: str
    after: int = 1
    shared: bool = False
    kept_days: float = 0


_TELL = "If you can't open Settings, tell the pilot tester."
KINDS: dict[str, Kind] = {
    "jde_sync": Kind(
        "The nightly JD Edwards sync did not finish.",
        "What AP Coder knows from JD Edwards stays as of the last sync that finished. Settings → JD Edwards E1 → API "
        f"connection says why: press Test connection, then Sync now. {_TELL}",
        "the nightly JD Edwards sync",
    ),
    "jde_queue": Kind(
        "{n voucher} waiting for JD Edwards could not be sent.",
        "On {exports}, open the batch: the message beside each voucher, or Dry run through the API, says what stops "
        "it: its supplier on hold in JD Edwards, its G/L period closed, or a batch that could not be made. A voucher "
        "changed meanwhile (sent from elsewhere, its batch undone, or its JD Edwards file downloaded) needs nothing "
        "more.",
        "vouchers for JD Edwards",
        after=2,  # (the queue's second run in a row that skipped any: a skip gone at the next run is never shown)
    ),
    "jde_background": Kind(
        "AP Coder's background work with JD Edwards stopped before it finished.",
        "The nightly sync and the vouchers waiting for JD Edwards wait meanwhile, and AP Coder tries again every few "
        "minutes. If this stays, tell the pilot tester (Help → Report a problem gathers what helps).",
        "the background work with JD Edwards",
    ),
    "watch_files": Kind(
        "{n file} in the folder AP Coder watches could not be opened, check after check.",
        "They are most likely open in another program, or not yet downloaded by OneDrive. Close them or let them "
        "download; the next check reads them.",
        "files in the watched folder",
        after=3,
        kept_days=2,
    ),
    "watch": Kind(
        "The folder check stopped before it finished.",
        "No new invoice is read from the folder until a check finishes. A file its command names (the GL accounts "
        "given with --coa, for example) open in Excel stops it. If it keeps stopping, run python -m ap_coder watch "
        "--once to see why, or tell the pilot tester.",
        "the folder check",
        after=2,
        kept_days=2,
    ),
    "emails_locked": Kind(
        "{n saved email} in the folder AP Coder watches could not be opened, check after check.",
        "They are most likely open in Outlook or another program. Close them; the next check sorts them.",
        "saved emails in the watched folder",
        after=3,
        kept_days=2,
    ),
    "backup": Kind(
        "The daily backup was not made.",
        "Until one is made, nothing since the last backup can be restored. On Settings → Data & backups, press Back "
        f"up now: it makes one, or says why it can't. {_TELL}",
        "the daily backup",
    ),
    "finance_hub": Kind(
        "The finance hub feed did not run.",
        "The finance hub has nothing new from AP Coder since its last run. Settings → Finance hub shows that run and "
        f"why it failed; the next one is tried on its schedule. {_TELL}",
        "the finance hub feed",
    ),
    "queue_recheck": Kind(
        "The review queue could not be checked again after a change of settings.",
        "The checks shown on the invoices waiting are the earlier ones meanwhile. AP Coder tries again every few "
        "seconds; if this stays, tell the pilot tester (Help → Report a problem gathers what helps).",
        "the review queue's re-check",
        after=12,  # (about a minute, at one look every 5 s)
    ),
    "import_queue": Kind(
        "Invoices waiting to be read could not be read.",
        "They wait in line meanwhile, and AP Coder keeps trying. {process} says why.",
        "the import queue",
        after=12,
        shared=True,
    ),
    "share_stopped": Kind(
        "The shared AP Coder stopped by itself: colleagues could not sign in until it was started again.",
        "If it isn't running now, a double-click on the AP Coder shortcut shares it again (or python -m ap_coder "
        "share). If it keeps stopping, tell the pilot tester.",
        "the shared AP Coder",
        kept_days=7,
    ),
}


@dataclass
class _Mark:
    """What this process knows of a kind on a database: when it last wrote it (``_clock``), the failures counted since
    (``held``), whether it wrote it open, and when ``works_again`` last looked."""

    written: float | None = None
    held: int = 0
    opened: bool = False
    looked: float | None = None


_MARKS: dict[tuple[str, str], _Mark] = {}
_MARKS_LOCK = threading.Lock()
# The condition a kind is shown under, given by the module that owns the setting it depends on (``applies_while``).
_APPLIES: dict[str, Callable[[Any], bool]] = {}
_clock = time.monotonic


def applies_while(kind: str, condition: Callable[[Any], bool]) -> None:
    """``kind`` is shown only while ``condition(store)`` is true (the work it records is switched on): given once, at
    the top level of the module that owns that setting (a later one replaces it), which ``ops/health.py`` lists in
    ``CONDITIONS``: the card, the doctor and /readyz load those before they show anything. A condition that raises
    shows it. Raises ValueError for a kind not in KINDS."""
    if kind not in KINDS:
        raise ValueError(f"not a kind of problem: {kind!r}")
    _APPLIES[kind] = condition


def went_wrong(store: Any, kind: str, n: int = 0) -> None:
    """A failure of ``kind`` (with ``n``: files, emails or vouchers; an exit code), written at once the first time
    and then at most once every WRITE_EVERY seconds with the failures counted meanwhile. Never raises."""
    try:
        if not _known(kind):
            log.debug("problems log: a kind it does not know, left out")
            return
        n = _whole(n)
        key = _key(store, kind)
        with _MARKS_LOCK:
            mark = _MARKS.setdefault(key, _Mark())
            mark.held += 1
            now = _clock()
            if mark.written is not None and now - mark.written < WRITE_EVERY:
                return
            times, mark.held, mark.written = mark.held, 0, now
        try:
            _write(store, lambda s: s.note_problem(kind, times, n))
        except Exception:
            with _MARKS_LOCK:
                mark.held += times  # (written with the next write allowed)
            raise
        mark.opened = True
    except Exception as exc:  # noqa: BLE001 - the problems log never adds a failure to the one it records
        log.debug("problems log: %s not written (%s)", kind, type(exc).__name__)


def works_again(store: Any, kind: str) -> None:
    """The work ``kind`` records succeeded: its open entry cleared (a shared kind's once none failed for
    QUIET_SECONDS), and its next failure written at once (a shared kind's only once nothing is open, cleared here or by
    another process: until then its failures are still counted, and written once a minute). With nothing open it
    writes nothing, and reads at most once every WRITE_EVERY seconds. Never raises."""
    try:
        if not _known(kind):
            return
        key = _key(store, kind)
        shared = KINDS[kind].shared
        with _MARKS_LOCK:
            mark = _MARKS.setdefault(key, _Mark())
            if not shared:
                mark.held, mark.written = 0, None
            now = _clock()
            if not mark.opened and mark.looked is not None and now - mark.looked < WRITE_EVERY:
                return
            mark.opened, mark.looked = False, now
        quiet = QUIET_SECONDS if shared else 0
        # Its failures counted here are dropped once nothing is open (cleared here or by another process), kept only
        # while a shared kind is still too recent to clear.
        if _write(store, lambda s: not s.problem_open(kind) or s.clear_problem(kind, quiet_seconds=quiet)):
            with _MARKS_LOCK:
                mark.held, mark.written = 0, None
    except Exception as exc:  # noqa: BLE001 - the problems log never adds a failure to the one it records
        log.debug("problems log: %s not cleared (%s)", kind, type(exc).__name__)


def shown(store: Any, pages: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """What a person is shown, the oldest first: {kind, title, todo, short, n, times, first_at, last_at} of each open
    entry past its ``after`` that still applies, its words filled in with ``n`` and ``pages`` (the set-up's names of
    the pages, by PAGES' keys; "the pilot tester" is left for the caller to say as its set-up does). [] when the
    table can't be read. Never raises."""
    try:
        rows = store.open_problems()
    except Exception as exc:  # noqa: BLE001 - a page, the doctor or /readyz is never broken by the problems log
        log.debug("problems log: not read (%s)", type(exc).__name__)
        return []
    names = {**PAGES, **(pages or {})}
    out = []
    for row in rows:
        try:
            item = _item(store, row, names)
        except Exception as exc:  # noqa: BLE001 - a row it can't put into words (by hand, another build) is left out
            log.debug("problems log: an entry left out (%s)", type(exc).__name__)
            continue
        if item is not None:
            out.append(item)
    return out


def _item(store: Any, row: Mapping[str, Any], names: Mapping[str, str]) -> dict[str, Any] | None:
    """``row`` as ``shown`` gives it, None when it is not shown."""
    kind = KINDS.get(row["kind"])
    times = int(row["times"])
    if kind is None or times < kind.after or not _applies(store, row, kind):
        return None
    n = int(row["n"])
    words = {name: _words(getattr(kind, name), n, names) for name in ("title", "todo", "short")}
    return {"kind": row["kind"], **words, "n": n, "times": times, "first_at": str(row["first_at"]),
            "last_at": str(row["last_at"])}  # fmt: skip


def summary(store: Any) -> dict[str, Any]:
    """{count, since (the oldest shown entry's ``first_at``, '' with none), kinds (sorted)}: for ``/readyz`` and the
    doctor. Never raises."""
    items = shown(store)
    return {"count": len(items), "since": min((i["first_at"] for i in items), default=""),
            "kinds": sorted(i["kind"] for i in items)}  # fmt: skip


def _known(kind: Any) -> bool:
    """A key of KINDS, and a plain ``str`` (a subclass may compare equal to one and be written in its place)."""
    return type(kind) is str and kind in KINDS


def _whole(n: Any) -> int:
    """``n`` as a whole number the table can hold, else 0 (a bool, a text, a fraction)."""
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    if isinstance(n, bool) or not isinstance(n, int):
        return 0
    n = int.__int__(n)  # its value as a plain int: a subclass's own __conform__ would put its text in the table
    return n if -_INT64 <= n < _INT64 else 0


def _key(store: Any, kind: str) -> tuple[str, str]:
    path = store.path if hasattr(store, "path") else Path(store)
    return os.path.abspath(path), kind


def _write(store: Any, work: Callable[[Any], Any]) -> Any:
    """``work(store)``'s answer, but never while a backup is being restored (None); ``store`` a path: only if it is a
    file there, and on no Store of it (``ProblemsAt``: a Store would make, migrate or wait 30 s on it)."""
    if not hasattr(store, "path"):
        if not Path(store).is_file():
            return None
        from .store.problems import ProblemsAt  # (here, not at the top: a part of the store may call this module)

        store = ProblemsAt(store)
    return None if store.restoring() else work(store)


def _applies(store: Any, row: Mapping[str, Any], kind: Kind) -> bool:
    if kind.kept_days and time.time() - float(row["last_utc_at"]) > kind.kept_days * 86400:
        return False
    condition = _APPLIES.get(row["kind"])
    try:
        return condition is None or bool(condition(store))
    except Exception as exc:  # noqa: BLE001 - one condition that fails shows its entry rather than hide it
        log.debug("problems log: %s's condition not known (%s)", row["kind"], type(exc).__name__)
        return True


def _words(text: str, n: int, pages: Mapping[str, str]) -> str:
    text = re.sub(r"\{n ([^}]+)\}", lambda m: plural(n, m.group(1)), text)
    return re.sub(r"\{(\w+)\}", lambda m: pages.get(m.group(1), m.group(0)), text)
