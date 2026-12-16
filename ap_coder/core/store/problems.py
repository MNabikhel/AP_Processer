"""The problems log's table (``problems``, ``_base.PROBLEMS``): what went wrong while AP Coder worked with nobody
watching, one row a kind (``core/problems.py``, which alone writes it, keeps the kinds and their words).

* **Repeats grouped:** a failure of a kind whose row is open adds its count to ``times`` and sets ``last_at`` and
  ``n``, keeping ``first_at``; one whose row was cleared starts it over.
* **Times:** ``first_at``, ``last_at`` and ``cleared_at`` are local time, as ``_now`` writes every other row's and the
  pages show them (``ui.time_ago``). ``last_utc_at`` is the last failure in seconds since 1970 on the database's clock
  (UTC, ``dialect.NOW_SECONDS``, as B-1770's leases): a kind's quiet time is compared by it, so the hour the clocks go
  back in the autumn neither clears an entry early nor keeps it an hour late.
* **On a connection of its own** (``_on_its_own``), never the caller's session or transaction: a failure noted inside
  work that is then undone is kept, and none of that work is committed with it. SQLite is asked to wait
  ``BRIEF_WAIT_MS`` (200 ms) for another writer: about 0.2 s, and longer on Windows (about 0.45 s on CI with the
  journal one file, where SQLite on Windows tries the lock taken on the way to reading up to three times), never a
  Store's 30 s. Then it raises ``sqlite3.OperationalError`` and keeps nothing (inside a caller's transaction that has
  already written, that is always so). It never makes a database file.
* **Without a Store** (``ProblemsAt``: a process that has none): only on a database of this version, never made,
  brought up to date or waited for 30 s, as a Store would.
* **In no backup:** ``ephemeral.without_waiting`` deletes the rows from every backup's copy and a restore's.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ._base import _RESTORING, _RESTORING_LOCK, BRIEF_WAIT_MS, SCHEMA_VERSION, _now
from .backups import restore_under_way
from .dialect import NOW_SECONDS, begin_write
from .peek import read_only_uri

_COLUMNS = "kind, first_at, last_at, last_utc_at, times, n"
_NOTE = (
    f"INSERT INTO problems (kind, first_at, last_at, last_utc_at, times, n, cleared_at) "
    f"VALUES (?, ?, ?, {NOW_SECONDS}, ?, ?, '') ON CONFLICT(kind) DO UPDATE SET "
    "first_at = CASE WHEN problems.cleared_at = '' THEN problems.first_at ELSE excluded.first_at END, "
    "times = CASE WHEN problems.cleared_at = '' THEN problems.times + excluded.times ELSE excluded.times END, "
    "last_at = excluded.last_at, last_utc_at = excluded.last_utc_at, n = excluded.n, cleared_at = ''"
)
_OPEN = "kind = ? AND cleared_at = ''"
_QUIET = f" AND last_utc_at < {NOW_SECONDS} - ?"  # (its last failure more than ? seconds ago)


class ProblemsMixin:
    def _on_its_own(self) -> sqlite3.Connection:
        """A connection of the problems log's own to this database, on which SQLite is asked to wait BRIEF_WAIT_MS for
        another writer (set as it opens, for all on it: see above), opened read-write only if the file is there
        (``mode=rw``; a network path named as ``peek.read_only_uri`` does, B-2569)."""
        conn = sqlite3.connect(read_only_uri(self.path.resolve(), "mode=rw"), uri=True, timeout=BRIEF_WAIT_MS / 1000)
        conn.row_factory = sqlite3.Row
        return conn

    def note_problem(self, kind: str, times: int = 1, n: int = 0) -> None:
        """``times`` failures of ``kind`` (a key of ``core/problems.py`` ``KINDS``), ``n`` its own number: added to
        its open row, or its row started over. Raises ``sqlite3.Error`` when it could not be written."""
        conn = self._on_its_own()
        try:
            begin_write(conn)
            now = _now()
            conn.execute(_NOTE, (kind, now, now, times, n))
            conn.commit()
        finally:
            conn.close()

    def clear_problem(self, kind: str, quiet_seconds: float = 0) -> bool:
        """``kind``'s open row cleared, if its last failure is more than ``quiet_seconds`` old: whether it was. With
        nothing to clear it reads and writes nothing (no write lock taken)."""
        where, args = (_OPEN + _QUIET, (kind, quiet_seconds)) if quiet_seconds else (_OPEN, (kind,))
        conn = self._on_its_own()
        try:
            if conn.execute(f"SELECT 1 FROM problems WHERE {where}", args).fetchone() is None:
                return False
            begin_write(conn)
            cleared = conn.execute(f"UPDATE problems SET cleared_at = ? WHERE {where}", (_now(), *args))
            conn.commit()
            return cleared.rowcount > 0
        finally:
            conn.close()

    def problem_open(self, kind: str) -> bool:
        """``kind`` has an open row (read on the problems log's own connection)."""
        conn = self._on_its_own()
        try:
            return conn.execute(f"SELECT 1 FROM problems WHERE {_OPEN}", (kind,)).fetchone() is not None
        finally:
            conn.close()

    def open_problems(self) -> list[dict[str, Any]]:
        """The open rows, the oldest first (read as any other call, on the request's connection when it has one):
        {kind, first_at, last_at, last_utc_at, times, n}."""
        with self._conn() as conn:  # type: ignore[attr-defined]
            rows = conn.execute(f"SELECT {_COLUMNS} FROM problems WHERE cleared_at = '' ORDER BY first_at, kind")
            return [dict(r) for r in rows]


class ProblemsAt(ProblemsMixin):
    """The problems log's part of the database file at ``path``, for a process that has no Store
    (``core/problems.py``'s path form). A Store would make a database in an empty file, bring an older one up to date
    (backing it up first) and wait 30 s for the lock: this opens only its own connection, and goes on only with a
    database of this SCHEMA_VERSION (else ``sqlite3.DatabaseError``); ``open_problems`` is a Store's."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _on_its_own(self) -> sqlite3.Connection:
        conn = super()._on_its_own()
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = 'schema_version'").fetchone()
            if row is None or str(row[0]) != str(SCHEMA_VERSION):
                raise sqlite3.DatabaseError("not a database of this version")
        except BaseException:
            conn.close()
            raise
        return conn

    def restoring(self) -> bool:
        """A backup is being restored into it, in this process or another (``Store.restoring``)."""
        with _RESTORING_LOCK:
            if str(self.path.resolve()) in _RESTORING:
                return True
        return restore_under_way(self.path) is not None
