"""The import queue's two ends (D-168): the files that go in line (``core/store/imports.py``), and the reading of them
into the review queue.

* ``pick_up``: the invoices folder's files the pick-up hasn't read since they changed (``Store.unseen_files``: a look
  at each file's size and time), each read once for its SHA-256, which goes with it all the way to its invoice.
  ``list_folder`` is its look at the folder, which the import page shows too (kept for every process, D-176).
* ``Reader``: takes the queue's files one at a time a thread and reads each (``InvoicePipeline.process``). It is what
  each capture process of the company server runs (``web/server.py run_capture``), the dashboard's own import on a
  laptop, and the ``watch`` and ``process`` commands. While it reads, a heartbeat renews its files' leases; it takes
  nothing while the disk of the data folder has less than ``backups.BACKUP_RESERVE`` free (the file stays in the
  folder, in line), nor while a backup is being restored.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import logging
import os
import platform
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.store.folder import read_file
from ..core.store.imports import GONE, IMPORT_CLAIM, IMPORT_DONE, IMPORT_FAILED, IMPORT_LEASE_SECONDS, IMPORT_SKIPPED
from ..ops.awake import stay_awake
from .files import folder_names

log = logging.getLogger(__name__)

NO_ROOM = ("The disk of the data folder is nearly full: AP Coder reads no more invoices until there is room. The "
           "files wait in line in the invoices folder.")  # fmt: skip
RESTORING = "A backup is being restored: the invoices in line are read once it is done."
Read = tuple[str, int | None, int | None, str]  # (place, size, time in nanoseconds, SHA-256), as ``read_file``


def result_line(name: str, output: dict[str, Any], flagged: bool) -> dict[str, str]:
    """The line an import's card says of a file read: its vendor and invoice number ("Acme Supply Ltd, invoice
    A-1001: ready"), so three invoices of one vendor are three different lines (B-2100); the file's name where no
    number, or no vendor, was read."""
    vendor, number = str(output.get("vendor_name") or "").strip(), str(output.get("invoice_number") or "").strip()
    try:
        credit = float(output.get("grand_total") or 0) < 0
    except (TypeError, ValueError):
        credit = False
    numbered = f"{vendor or name}, {'credit note' if credit else 'invoice'} {number}"
    what = numbered if number else f"{vendor} ({name})" if vendor else name
    return {"text": f"{what}: {'needs attention' if flagged else 'ready'}", "tone": "warn" if flagged else "ok",
            "icon": "flag" if flagged else "check_circle"}  # fmt: skip


def owner_id(kind: str) -> str:
    """What the queue's rows name a reader by: its kind, computer, process and a token (a process number given again
    after a restart is another reader)."""
    return f"{kind}:{platform.node()}:{os.getpid()}:{secrets.token_hex(3)}"


def noted(path: Path, content: bytes) -> Read:
    """``read_file`` of a file just written from ``content`` (an upload), without reading it again."""
    seen = path.stat()
    return str(path.parent.resolve() / path.name), seen.st_size, seen.st_mtime_ns, hashlib.sha256(content).hexdigest()


@dataclass
class Listing:
    """One look at a folder (``list_folder``): its resolved place, when the look began (``time.time``), the folder's
    time read before it (nanoseconds), the invoice files new then (place, size, time in nanoseconds), the saved emails
    (name, size) and the names of the files of a kind not read, each sorted as ``folder_names`` sorts them; the seconds
    it took."""

    place: str
    began: float
    mtime_ns: int
    new: list[tuple[str, int, int]]
    emails: list[tuple[str, int]]
    others: list[str]
    took: float

    def keep(self, store: Any) -> None:
        """Kept for every process (``Store.keep_listing``, D-176): the import page of each shows it."""
        found = {"files": [[os.path.basename(place), size, at] for place, size, at in self.new],
                 "emails": [list(e) for e in self.emails], "others": self.others,
                 "took": round(self.took, 3)}  # fmt: skip
        store.keep_listing(self.place, self.began, self.mtime_ns, found)


def list_folder(store: Any, folder: Path) -> Listing:
    """``folder`` as it is now (``Listing``): its files by name (``folder_names``), each invoice file's and saved
    email's size and time looked at, none read; new, the invoice files the pick-up hasn't read since they changed,
    nor whose content is in AP Coder or in line (``Store.unseen_files``). Raises OSError."""
    folder = folder.resolve()
    began, mtime_ns = time.time(), os.stat(folder).st_mtime_ns  # (the time first: a change meanwhile shows later)
    names, emails, others = folder_names(folder)
    listed, mails = [], []
    for name in names:
        place = os.path.join(folder, name)
        try:
            seen = os.stat(place)
        except OSError:  # gone meanwhile
            continue
        listed.append((place, seen.st_size, seen.st_mtime_ns))
    for name in emails:
        with contextlib.suppress(OSError):
            mails.append((name, os.stat(os.path.join(folder, name)).st_size))
    new = store.unseen_files(listed, str(folder))
    new_files = [f for f in listed if f[0] in new]
    return Listing(str(folder), began, mtime_ns, new_files, mails, others, max(0.0, time.time() - began))


def pick_up(store: Any, folder: Path, settling: Callable[[Path], bool],
            listing: Listing | None = None) -> tuple[list[Read], list[Path], list[Path]]:  # fmt: skip
    """(what to put in line, the files that can't be read now, those still being written: ``settling``) of the
    invoices in ``folder``, as ``listing`` found them (default: ``list_folder`` now). Only a file the pick-up hasn't
    read since it changed, nor whose content is in AP Coder or in line, is read (the folder keeps every invoice ever
    processed: a year of them on the server). The listing is kept for the import page of every process (D-176), each
    file read with the size and time it was read at, as it goes in line (one written again meanwhile, B-1814)."""
    listing = listing or list_folder(store, folder)
    read, unreadable, saving = [], [], []
    for place, _, _ in listing.new:
        path = Path(place)
        try:
            if settling(path):
                saving.append(path)
                continue
            read.append(read_file(path))
        except OSError:  # open in another program, a cloud placeholder not downloaded: the next pick-up
            unreadable.append(path)
    as_read = {place: (size, at) for place, size, at, _ in read}
    listing.new = [(place, *as_read.get(place, (size, at))) for place, size, at in listing.new]
    listing.keep(store)
    return read, unreadable, saving


def has_room(folder: Path) -> bool:
    """Whether the disk of ``folder`` has ``backups.BACKUP_RESERVE`` free (the database and its backups need it more
    than one more invoice does). True when it can't be told."""
    from ..core.store.backups import BACKUP_RESERVE

    try:
        return shutil.disk_usage(folder).free >= BACKUP_RESERVE
    except OSError:
        return True


def requires_review(store: Any, reference: Any, result: Any) -> bool:
    """The checks' own flag (what the command line says); the dashboard says what its review queue says."""
    return bool(result.report and result.report.requires_review)


class Reader:
    """Reads the import queue's files into the review queue as ``owner`` (``owner_id``). ``settings``: the settings,
    or what gives them afresh (the .env read again); ``attention(store, reference, result)``: whether the line said
    of a file read is "needs attention"; ``on_result(row, result)``: told of each file read (the command line's
    outputs); ``pipeline()``: what reads them (default: an ``InvoicePipeline`` of the store's GL accounts, made
    afresh at each ``read_all``); ``paused``: why it last stopped taking files ("" when the queue was empty)."""

    def __init__(self, store: Any, settings: Any, owner: str, *, attention: Callable[..., bool] = requires_review,
                 cache_dir: str | Path | None = None, lease: float = IMPORT_LEASE_SECONDS,
                 on_result: Callable[[dict[str, Any], Any], None] | None = None,
                 pipeline: Callable[[], Any] | None = None) -> None:  # fmt: skip
        self.store, self.owner, self.attention, self.cache_dir, self.lease = store, owner, attention, cache_dir, lease
        self._settings = settings
        self.on_result = on_result
        self._make = pipeline
        self.paused = ""
        self._pipeline: Any = None
        self._lock = threading.Lock()
        self._under_way: set[int] = set()  # the files it reads now: the heartbeat renews only these (B-1767)
        self._under_way_lock = threading.Lock()

    def settings(self) -> Any:
        return self._settings() if callable(self._settings) else self._settings

    def read_all(self, stop: threading.Event | None = None, *, batch: int | None = None, workers: int = 1) -> int:
        """Read the files in line until none waits for this reader (``stop`` set: once the files under way are read).
        ``batch``: that batch's only; ``workers``: files read at once (threads, one pipeline). How many it read. With
        nothing in line it costs one query: no heartbeat, no pipeline (a capture process looks every second)."""
        stop = stop or threading.Event()
        first = self._next(batch)
        if first is None:
            return 0
        done = threading.Event()
        beat = threading.Thread(target=self._heartbeat, args=(done,), name="ap-coder-import-heartbeat", daemon=True)
        beat.start()
        counts: list[int] = []
        try:
            if workers <= 1:
                return self._loop(stop, batch, first)
            threads = [threading.Thread(target=contextvars.copy_context().run, name=f"ap-coder-import-{n + 1}",
                                        args=(self._counted, stop, batch, counts, first if n == 0 else None),
                                        daemon=True) for n in range(workers)]  # fmt: skip
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            return sum(counts)
        finally:
            done.set()
            beat.join()  # (no thread of it outlives the call)
            self._pipeline = None  # the GL accounts and settings read again next time

    def _counted(self, stop: threading.Event, batch: int | None, counts: list[int], first: Any) -> None:
        counts.append(self._loop(stop, batch, first))

    def _heartbeat(self, done: threading.Event) -> None:
        """Every lease/6 seconds: the files it reads now, and its ``reader:`` lease (a batch of its own stays its
        own). A file left "reading" by a read whose end could not be noted is not renewed: it is taken again."""
        while True:
            try:
                self.store.take_lease(f"reader:{self.owner}", self.owner, self.lease)
                with self._under_way_lock:
                    ids = sorted(self._under_way)
                if ids:
                    self.store.renew_imports(self.owner, self.lease, ids)
            except Exception:  # noqa: BLE001 - a busy database: renewed next time, well within the lease
                log.warning("the import queue's leases of %s were not renewed just now", self.owner, exc_info=True)
            if done.wait(self.lease / 6):
                try:
                    self.store.drop_lease(f"reader:{self.owner}", self.owner)
                except Exception:  # noqa: BLE001 - the database gone or busy just now: the lease runs out anyway
                    log.warning("the reader's lease of %s was not let go of", self.owner, exc_info=True)
                return

    def _next(self, batch: int | None) -> dict[str, Any] | None:
        """The next file this reader takes (None: none, or ``paused`` says why it takes none now)."""
        self.paused = "" if has_room(self.store.path.parent) else NO_ROOM
        if self.paused:  # (on the server, the system's log too: D-187)
            from ..ops import system_log

            system_log.report(system_log.DISK_FULL, f"AP Coder: {NO_ROOM}")
        if not self.paused and self.store.restoring():
            self.paused = RESTORING
        row = None if self.paused else self.store.claim_import(self.owner, self.lease, batch)
        if row is not None:
            with self._under_way_lock:
                self._under_way.add(row["id"])
        return row

    def _done_with(self, row: dict[str, Any], release: bool = False, error: str = "") -> None:
        """The file is no longer under way here (``release``: put back in line first, unread; ``error``: why)."""
        try:
            if release:
                self.store.release_imports(self.owner, row["id"], error=error)
        finally:
            with self._under_way_lock:
                self._under_way.discard(row["id"])

    def _loop(self, stop: threading.Event, batch: int | None, row: dict[str, Any] | None = None) -> int:
        read = 0
        while not stop.is_set():
            row = row or self._next(batch)
            if row is None:
                return read
            try:
                self.pipeline()
            except BaseException as exc:  # (the GL accounts open in Excel, say): the file goes back in line, unread
                why = (str(exc) or type(exc).__name__) if isinstance(exc, Exception) else ""  # (not a Ctrl+C)
                self._done_with(row, release=True, error=why)
                raise
            try:
                read += self._read(row)
            finally:
                self._done_with(row)
            row = None
        if row is not None:  # (stopped before it was read)
            self._done_with(row, release=True)
        return read

    def pipeline(self) -> Any:
        with self._lock:
            if self._pipeline is None and self._make is not None:
                self._pipeline = self._make()
            elif self._pipeline is None:
                from ..ai.pipeline import InvoicePipeline

                self._pipeline = InvoicePipeline(self.settings(), self.store.reference_data(), cache_dir=self.cache_dir,
                                                 store=self.store)  # fmt: skip
            return self._pipeline

    def _read(self, row: dict[str, Any]) -> int:
        """Read one file taken from the queue; 1 when it was read (0: gone meanwhile)."""
        from ..core.store import EVENT_ACTOR, EVENT_ORIGIN

        path, name = Path(row["path"]), row["name"]
        try:
            seen = os.stat(path)
        except OSError:  # removed or renamed since it came in: nothing to read
            gone = {"text": f"{name}: no longer in the invoices folder, so not read", "tone": "warn", "icon": "help"}
            self.store.finish_import(row["id"], self.owner, IMPORT_SKIPPED, error=GONE, line=gone)
            return 0
        same = (seen.st_size, seen.st_mtime_ns) == (row["size"], row["mtime_ns"])  # else written over: read again
        try:
            pipeline = self.pipeline()
            # Who brought it is who its invoice's events name (the signed-in person on the server, B-1106).
            context = contextvars.copy_context()
            context.run(EVENT_ACTOR.set, row["account"] or None)
            context.run(EVENT_ORIGIN.set, row["origin"] or None)
            context.run(IMPORT_CLAIM.set, (row["id"], self.owner))  # stored only while it is still this reader's
            with stay_awake():  # (a laptop on Windows is not put to sleep in the middle of a file)
                result = context.run(pipeline.process, path, sha256=row["sha256"] if same else None)
        except Exception as exc:  # noqa: BLE001 - the pipeline says what failed itself; never left in line to fail again
            log.exception("Could not read %s from the import queue", path)
            self.store.finish_import(row["id"], self.owner, IMPORT_FAILED, error=f"{type(exc).__name__}: {exc}",
                                     line={"text": f"{name}: {exc}", "tone": "err", "icon": "error"})  # fmt: skip
            return 1
        if result.ok:
            try:
                flagged = self.attention(self.store, getattr(pipeline, "reference", None), result)
            except Exception:  # noqa: BLE001 - only what the line says
                flagged = bool(result.report and result.report.requires_review)
            line = result_line(name, result.output or {}, flagged)
        else:
            why = str(result.error)
            line = {"text": why if why.startswith(name) else f"{name}: {why}", "tone": "err", "icon": "error"}
        self.store.finish_import(row["id"], self.owner, IMPORT_DONE if result.ok else IMPORT_FAILED,
                                 invoice_id=getattr(result, "invoice_id", None), line=line,
                                 error=result.error or "")  # fmt: skip
        if self.on_result is not None:
            self.on_result(row, result)
        return 1
