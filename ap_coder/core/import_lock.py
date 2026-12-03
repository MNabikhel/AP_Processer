"""One load of JD Edwards' files at a time on a database (D-399): ``jde import``, ``journal import``, ``chart import``,
each card's load and Load all on the JD Edwards files page, Exports' voucher list and Learning's past coding, the
Purchase orders and Vendors pages' loads, the API's sync (``jde sync``, the nightly one), Exports' plain voucher
register, the GL accounts and cost centers upload, Learning's past-coding table, and what forgets what a load reads
(the JD Edwards files page's Dates save, the past coding's forget, the register's clear). A person's edit of one
record takes no lock (the store's transaction keeps it whole). Each holds the lock for its whole run
(``held``, or ``loading`` on the loader); a second one started meanwhile is refused at once with who holds it and since
when (``Busy``), and changes nothing, unless it was told to wait (``waiting``: ``jde import --wait MINUTES``). A dry
run takes no lock. Reading, reviewing and approving invoices never take it.

The lock is the operating system's own, on a file beside the database (``<database>.jde-import.lock``):
``msvcrt.locking`` of its first byte on Windows, ``flock`` elsewhere, unlocked before the file is closed. The
operating system releases it when the process holding it ends, however it ends (killed, its console closed, a
restart), so it is never left behind; the file
itself stays (another program, an antivirus, may have it open: it is never deleted). Who holds it and since when are
written after that first byte, where another process can read them on Windows too, and told only while the load that
wrote them holds the lock: it locks a second file (``<database>.jde-import.said``) once its note is written, until it
lets go, so a note left by a load killed part way (its file read-only since) is never told for a holder that could not
write its own, who is then "Someone" (``holder``). Every web worker and the
background process of a server open the same file, so the lock holds across them; within one process a second thread
is refused as another process is, and the thread holding it may take it again (Load all, then each sheet's loader).
A lock file that can't be written (read-only, made by another account) is locked through a handle opened for reading,
who holds it not written; one that can't be opened at all is opened again for about two seconds (an antivirus or an
indexer may have it open for a moment, sharing it with no one, on Windows), then, like a locking call that fails for
any reason but these, refuses the load naming the file (``Unlocked``). Only a folder whose file system says it has
no locks loads without one, and only ``flock`` says so (ENOLCK, ENOTSUP: Linux or macOS on a network share, which
docs/SERVER.md rules out): Microsoft's ``_locking``, which ``msvcrt.locking`` calls, names only EACCES and EDEADLOCK
(the bytes locked already) and EBADF and EINVAL, so on Windows a folder whose file system can't lock never loads
without the lock: it is refused naming the file (or, answering EACCES, told someone is loading).
With PostgreSQL (docs/POSTGRES.md, not built) the database is the server's: the lock would be the session's
``pg_try_advisory_lock(<key>)``, which the server releases when the connection ends, and this file is not used.
"""

from __future__ import annotations

import errno
import functools
import inspect
import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SUFFIX = ".jde-import.lock"
SAID = ".jde-import.said"  # the file the holder that wrote its note locks while it holds the lock
OPEN_SECONDS, OPEN_POLL = 2.0, 0.1  # how long, and how often, a lock file that can't be opened is opened again
POLL_SECONDS = 1.0  # how often a load told to wait tries the lock again
EXIT = 3  # a command refused because another load holds the lock (0 loaded, 1 not loaded, 2 nothing to load)
SOMEONE = "Someone"
BUSY = "{who} has been loading JD Edwards' files since {since}. Try again when it has finished."
# What a holder may say it is doing in its note (``held``'s ``doing``): nothing, a load (and so in an older build's
# note, or one with a word this build does not know); RESTORE, a backup being restored (B-3452); UPDATE, the server
# update backing up, updating and switching the database to another version (B-3481).
RESTORE = "restore"
UPDATE = "update"
RESTORING = "{who} has been restoring a backup since {since}. Try again when it has finished."
UPDATING = "{who} has been switching AP Coder to another version since {since}. Try again when it has finished."
UNLOCKED = ("AP Coder could not open or lock {path} ({why}), the file that keeps loads of JD Edwards' files one at a "
            "time: another program may have it open (an antivirus scan, a backup), or the account AP Coder runs as "
            "may not be allowed to read it. Nothing was loaded. Load again in a minute; if this is said again, close "
            "the program that has the file open, or let the account AP Coder runs as read and write it (or delete it "
            "while nothing loads).")  # fmt: skip
# How the operating system says another process holds the lock (flock: EWOULDBLOCK; msvcrt: EACCES or EDEADLK), and
# that this folder's file system has no locks (a load then goes ahead without one: flock's alone, msvcrt.locking never
# gives these); any other error refuses the load.
_TAKEN = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK, None}
_NO_LOCKS = {errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP}
_WINDOWS = os.name == "nt"


class Busy(Exception):
    """Another load of JD Edwards' files (or a restore: ``doing``) holds the lock: ``str()`` says who, what and since
    when, in plain words."""

    doing = ""

    def __init__(self, who: str, since: float, doing: str = "") -> None:
        self.who, self.since, self.doing = who, since, doing
        said = {RESTORE: RESTORING, UPDATE: UPDATING}.get(doing, BUSY)
        super().__init__(said.format(who=_capital(who), since=_when(since)))


class Unlocked(Busy):
    """The lock file can be neither opened nor locked (not by another load): ``str()`` names it and why."""

    def __init__(self, path: Path, why: OSError) -> None:
        self.who, self.since, self.path, self.why = "", 0.0, path, why.strerror or str(why)
        Exception.__init__(self, UNLOCKED.format(path=path, why=self.why))


class _Hold:
    def __init__(self, handle: Any, writable: bool, thread: int, doing: str = "") -> None:
        self.handle, self.writable, self.thread, self.depth, self.doing = handle, writable, thread, 1, doing
        self.said: Any = None  # the open file locked while the note written is this hold's (``_note``)


_holds: dict[str, _Hold] = {}  # each lock this process holds, by the lock file's path
_guard = threading.Lock()
_local = threading.local()  # .wait: the seconds a load in this thread waits for the lock (``waiting``)


def lock_path(database: str | Path) -> Path:
    db = Path(database)
    return db.with_name(db.name + SUFFIX)


def _said_path(lock: str | Path) -> Path:
    lock = Path(lock)
    return lock.with_name(lock.name[: -len(SUFFIX)] + SAID)


def _capital(who: str) -> str:
    who = (who or SOMEONE).strip() or SOMEONE
    return who[0].upper() + who[1:]


def _when(since: float) -> str:
    if not since:
        return "a moment ago"
    at = time.localtime(since)
    return time.strftime("%H:%M" if at[:3] == time.localtime()[:3] else "%Y-%m-%d %H:%M", at)


def _try(path: Path) -> tuple[Any, bool, bool]:
    """(the open file holding the lock, whether it is open for writing, True), (None, False, True) when the file
    system has no locks (a load then goes ahead without one), or (None, False, False) when another process holds it.
    A file that can't be written (read-only, another account's) is locked through a handle opened for reading, no
    note of who written; ``Unlocked`` when it can't be opened either, or the locking call fails for another reason."""
    handle, writable = _open(path)
    try:
        _lock(handle)
    except OSError as exc:
        handle.close()
        if exc.errno not in _TAKEN | _NO_LOCKS:
            raise Unlocked(path, exc) from exc
        return None, False, exc.errno in _NO_LOCKS
    return handle, writable, True


def _open(path: Path) -> tuple[Any, bool]:
    """The lock file open for writing, else for reading; opened again for ``OPEN_SECONDS`` when it can be opened
    neither way (another program may have it open for a moment), then ``Unlocked``."""
    deadline = time.monotonic() + OPEN_SECONDS
    while True:
        try:
            return open(path, "a+b"), True  # noqa: SIM115 - kept open on purpose: the lock lasts as long as it
        except OSError:
            try:
                return open(path, "rb"), False  # noqa: SIM115
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise Unlocked(path, exc) from exc
        time.sleep(OPEN_POLL)


def _lock(handle: Any) -> None:
    """The operating system's lock on the first byte of ``handle``'s file, not waiting: OSError when it can't."""
    if _WINDOWS:
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle: Any) -> None:
    """Let go of the lock before its file is closed: a lock left to the close is released when the system gets to it,
    which on Windows "depends upon available system resources" (Microsoft's LockFile), so a load started straight
    after could be refused."""
    try:
        if _WINDOWS:
            import msvcrt

            handle.seek(0)  # (the byte locked)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass  # (the close lets go of it all the same)


def _note(handle: Any, who: str, doing: str = "") -> Any:
    """Who holds the lock and since when (and what it does, when it is not a load), after its first byte (the one
    locked), then the note's own file locked to say it is this hold's: that file open (kept so until the lock is let
    go), or None when the note could not be written or that file not locked (who holds it is then not told). Never a
    reason to stop."""
    try:
        handle.truncate(0)  # (before anything: a note left by a load killed part way is gone, or nothing is said)
        record = {"who": who, "since": time.time(), "pid": os.getpid(), **({"doing": doing} if doing else {})}
        handle.write(b"\n" + json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")
        handle.flush()
        said = open(_said_path(handle.name), "a+b")  # noqa: SIM115 - kept open while the lock is held
    except OSError:
        return None
    for _ in range(5):  # (a refused load's look at it, ``_told``, holds it for a moment)
        try:
            _lock(said)
            return said
        except OSError:
            time.sleep(0.02)
    said.close()
    return None


def _told(lock: Path) -> bool:
    """Whether the note in ``lock`` is the holder's own: its note's file is locked (by the holder that wrote it)."""
    try:
        with open(_said_path(lock), "rb") as said:
            try:
                _lock(said)
            except OSError as exc:
                return exc.errno in _TAKEN
            _unlock(said)  # (free: the note was left by a load gone, or never written by this one)
            return False
    except OSError:
        return False


def holder(database: str | Path) -> tuple[str, float]:
    """(who, since) of the load holding the lock, as it wrote them; ("", 0) when not said, or said by a load gone."""
    return holding(database)[:2]


def holding(database: str | Path) -> tuple[str, float, str]:
    """(who, since, what it does: "" a load, else ``RESTORE`` or ``UPDATE``) of the holder of the lock, as it wrote
    them; ("", 0, "") when not said, or said by a load gone."""
    if not _told(lock_path(database)):
        return "", 0.0, ""
    try:
        with open(lock_path(database), "rb", buffering=0) as f:
            f.seek(1)  # (past the locked byte)
            lines = f.readall().decode("utf-8", "replace").splitlines()
        record = json.loads(next(line for line in reversed(lines) if line.strip()))
        doing = record.get("doing") if record.get("doing") in (RESTORE, UPDATE) else ""
        return str(record.get("who") or ""), float(record.get("since") or 0), doing
    except (OSError, ValueError, StopIteration, AttributeError, TypeError):
        return "", 0.0, ""


@contextmanager
def waiting(minutes: float) -> Iterator[None]:
    """Inside, a load in this thread waits up to ``minutes`` for the lock before it is refused."""
    before = getattr(_local, "wait", 0.0)
    _local.wait = max(0.0, float(minutes or 0)) * 60
    try:
        yield
    finally:
        _local.wait = before


@contextmanager
def held(database: str | Path, who: str | None = None, doing: str = "") -> Iterator[None]:
    """The lock on ``database``'s loads for the block, or ``Busy`` at once (after ``waiting``'s minutes) when another
    load holds it. ``doing``: what its note says the holder does, "" a load, ``RESTORE`` a restore, ``UPDATE`` the
    server update."""
    path = lock_path(database)
    key, me = str(path.resolve()), threading.get_ident()
    deadline = time.monotonic() + getattr(_local, "wait", 0.0)
    while True:
        with _guard:
            hold = _holds.get(key)
            if hold is not None and hold.thread == me:
                hold.depth += 1
                break
            if hold is None:
                path.parent.mkdir(parents=True, exist_ok=True)
                handle, writable, free = _try(path)
                if free:
                    hold = _holds[key] = _Hold(handle, writable, me, doing)
                    if writable:
                        hold.said = _note(handle, who or SOMEONE, doing)
                    break
        if time.monotonic() >= deadline:
            told = holding(database)
            if told == ("", 0.0, "") and (mine := _holds.get(key)) is not None:  # (held in this process, untold)
                told = ("", 0.0, mine.doing)
            raise Busy(*told)
        time.sleep(POLL_SECONDS)
    try:
        yield
    finally:
        with _guard:
            hold.depth -= 1
            if hold.depth == 0:
                _holds.pop(key, None)
                if hold.handle is not None:
                    try:
                        if hold.writable:
                            hold.handle.truncate(0)  # (no holder said once it lets go)
                    except OSError:
                        pass
                    if hold.said is not None:
                        _unlock(hold.said)
                        hold.said.close()
                    _unlock(hold.handle)
                    hold.handle.close()


def loading(func: Callable[..., Any] | None = None, *, store_of: Callable[..., Any] | None = None,
            who_of: Callable[..., str] | None = None) -> Any:  # fmt: skip
    """A loader that holds the lock while it runs: on the database of its ``store`` argument (else ``store_of(*args,
    **kwargs)``), said held by its ``actor`` (else ``who_of(...)``). None for a store, or ``dry_run`` true: no lock."""

    def wrap(f: Callable[..., Any]) -> Callable[..., Any]:
        signature = inspect.signature(f)

        @functools.wraps(f)
        def inner(*args: Any, **kwargs: Any) -> Any:
            given = signature.bind_partial(*args, **kwargs).arguments
            store = store_of(*args, **kwargs) if store_of else given.get("store")
            if store is None or getattr(store, "path", None) is None or given.get("dry_run"):
                return f(*args, **kwargs)
            actor = signature.parameters.get("actor")
            default = actor.default if actor is not None and actor.default is not inspect.Parameter.empty else None
            who = who_of(*args, **kwargs) if who_of else given.get("actor", default)
            with held(store.path, str(who or "") or None):
                return f(*args, **kwargs)

        return inner

    return wrap(func) if func is not None else wrap
