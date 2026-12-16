"""What the dashboard keeps for a short while: a message waiting for the page an action leads to, a spreadsheet
waiting for its columns to be picked (D-99). In the database, so a restart of the server (an update, the service
restarted) does not lose them; each has an expiry and is gone after it, or once it is used."""

from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path

from . import dialect
from .dialect import NOW_SECONDS

_COLUMNS = "(kind, token, value, created_at, expires_at)"
# The database's clock (B-1770) in seconds since 1970, as ``time.time()`` the other rows keep theirs.
_DB_NOW = NOW_SECONDS
_OPEN = "kind >= 'open:' AND kind < 'open;'"  # every invoice's "open:<id>" rows, off the primary key


def _kinds(kind: str, any_of: bool) -> tuple[str, tuple[str, ...]]:
    """The rows of ``kind``, or with ``any_of`` of every kind starting with it (it ends in ":"), off the primary
    key."""
    if not any_of:
        return "kind = ?", (kind,)
    return "kind >= ? AND kind < ?", (kind, kind[:-1] + chr(ord(kind[-1]) + 1))


def without_waiting(conn: sqlite3.Connection) -> None:
    """What waits a short while (``ephemeral``: an upload until its Load, a message for the next page, a lease)
    deleted from the copy on ``conn`` and overwritten (``dialect.overwrite_deleted``): never part of a backup (B-3537).
    The problems log too (``problems``: what went wrong on the computer that ran, so a restore never shows it as now).
    Before the copy counts as made (core/store/backups.py); a database without a table is left as it is."""
    tables = dialect.table_names(conn)
    for table in (t for t in ("ephemeral", "problems") if t in tables):
        dialect.overwrite_deleted(conn)
        with conn:
            conn.execute(f"DELETE FROM {table}")


def forget_waiting(path: Path) -> None:
    """``without_waiting`` on the database file ``path`` (a copy: no AP Coder code opens it)."""
    conn = sqlite3.connect(path, timeout=30)
    try:
        without_waiting(conn)
    finally:
        conn.close()


class EphemeralMixin:
    # --- Kept for a short while ---------------------------------------------------------------------------------

    def keep_ephemeral(self, kind: str, value: bytes, ttl: float, keep: int | None = None,
                       token: str | None = None) -> str:  # fmt: skip
        """Keep ``value`` under a new one-off token for ``ttl`` seconds; at most ``keep`` of this ``kind`` (the oldest
        go first). Expired ones of every kind are removed now. ``token``: kept under this one (a token another kind
        gave: what became of that upload), replacing what this kind kept under it."""
        given, token = token, token or secrets.token_urlsafe(12)
        now = time.time()
        with self._conn() as conn:
            gone = conn.execute("DELETE FROM ephemeral WHERE expires_at < ?", (now,)).rowcount
            if keep is not None:
                gone += conn.execute(
                    "DELETE FROM ephemeral WHERE kind = ? AND token NOT IN (SELECT token FROM ephemeral WHERE kind = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?)",
                    (kind, kind, max(keep - 1, 0)),
                ).rowcount
            if given:
                gone += conn.execute("DELETE FROM ephemeral WHERE kind = ? AND token = ?", (kind, token)).rowcount
            conn.execute("INSERT INTO ephemeral (kind, token, value, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                         (kind, token, value, now, now + ttl))  # fmt: skip
        if gone:
            self._empty_log()
        return token

    def ephemeral(self, kind: str, token: str | None, *, take: bool = False, any_of: bool = False) -> bytes | None:
        """What is kept under ``token`` (None when there is nothing, or it expired); ``take``: forgotten once read.
        ``any_of``: ``kind`` is the start of the kinds it may be kept under, ending in ":" (each person's uploads,
        B-2432)."""
        if not token:
            return None
        where, params = _kinds(kind, any_of)
        gone = 0
        with self._conn() as conn:
            row = conn.execute(f"SELECT value, expires_at FROM ephemeral WHERE {where} AND token = ?",
                               (*params, token)).fetchone()  # fmt: skip
            if row is not None and (take or row["expires_at"] < time.time()):
                gone = conn.execute(f"DELETE FROM ephemeral WHERE {where} AND token = ?", (*params, token)).rowcount
        if gone:
            self._empty_log()
        if row is None or row["expires_at"] < time.time():
            return None
        return bytes(row["value"])

    def drop_ephemeral(self, kind: str, token: str | None, *, any_of: bool = False) -> None:
        where, params = _kinds(kind, any_of)
        with self._conn() as conn:
            gone = conn.execute(f"DELETE FROM ephemeral WHERE {where} AND token = ?", (*params, token or "")).rowcount
        if gone:
            self._empty_log()

    def forget_expired(self, unless_lease: str = "") -> int:
        """What waits a short while, its time over, removed (``keep_ephemeral`` removes it only as another is kept),
        and the write-ahead log emptied of what this and earlier removals overwrote (``_empty_log``): as the dashboard
        starts and every 30 seconds after (web/app.py ``forget_expired``). Nothing is removed while a lease whose name
        starts with ``unless_lease`` is held (a Load under way: what it uploaded is left to it), nor while another
        connection writes (waiting for it would hold up the dashboard's start, B-3538): the next look removes it.
        Returns how many rows went."""
        now, gone = time.time(), 0
        with self._conn() as conn:
            due = conn.execute("SELECT 1 FROM ephemeral WHERE expires_at < ? LIMIT 1", (now,)).fetchone()
            held = None
            if unless_lease:  # (every lease named so, off the primary key)
                upto = unless_lease[:-1] + chr(ord(unless_lease[-1]) + 1)
                held = conn.execute("SELECT 1 FROM ephemeral WHERE kind = 'lease' AND token >= ? AND token < ? AND "
                                    "expires_at >= ? LIMIT 1", (unless_lease, upto, now)).fetchone()  # fmt: skip
            if due and not held:
                waits = dialect.busy_timeout(conn)
                dialect.set_busy_timeout(conn, 0)
                try:
                    gone = conn.execute("DELETE FROM ephemeral WHERE expires_at < ?", (now,)).rowcount
                except sqlite3.OperationalError as exc:
                    if not dialect.busy(exc):
                        raise
                finally:
                    dialect.set_busy_timeout(conn, waits)
        self._empty_log()
        return gone

    def _empty_log(self) -> bool:
        """What was deleted above (overwritten in the database file: ``dialect.settle``) out of the write-ahead log
        too, where SQLite keeps the pages as they were until it writes the log over (``dialect.empty_log``): at once
        when no other connection is in the way, else (False) at the next ``forget_expired``, or as the last
        connection closes. Not inside a transaction under way (one this call joined): its own end comes first."""
        with self._conn() as conn:
            if conn.in_transaction:
                return False
            try:
                return dialect.empty_log(conn)
            except sqlite3.OperationalError as exc:  # (another connection's checkpoint under way: as one in the way)
                if not dialect.busy(exc):
                    raise
                return False

    # --- A dashboard job seen by every web worker of the company server (D-111) -------------------------------------
    # One row per job name: "job-running:<owner>" while a worker runs it (renewed every second, gone after ``stale``
    # seconds without renewal: that worker stopped), then "job" with its last snapshot (kept ``keep`` seconds).

    def claim_job(self, name: str, owner: str, snapshot: bytes, stale: float) -> bool:
        """Mark job ``name`` as run by ``owner``; False (nothing changed) while another worker runs it."""
        now = time.time()
        with self._conn() as conn:
            conn.execute("DELETE FROM ephemeral WHERE token = ? AND (kind = 'job' OR (kind LIKE 'job-running:%' AND "
                         "expires_at < ?))", (name, now))  # fmt: skip
            done = conn.execute(
                "INSERT INTO ephemeral (kind, token, value, created_at, expires_at) SELECT ?, ?, ?, ?, ? WHERE NOT "
                "EXISTS (SELECT 1 FROM ephemeral WHERE token = ? AND kind LIKE 'job-running:%')",
                (f"job-running:{owner}", name, snapshot, now, now + stale, name),
            )
            return done.rowcount == 1

    def renew_job(self, name: str, owner: str, snapshot: bytes, stale: float) -> None:
        now = time.time()
        with self._conn() as conn:
            conn.execute("UPDATE ephemeral SET value = ?, expires_at = ? WHERE kind = ? AND token = ?",
                         (snapshot, now + stale, f"job-running:{owner}", name))  # fmt: skip

    def finish_job(self, name: str, owner: str, snapshot: bytes, keep: float) -> None:
        now = time.time()
        with self._conn() as conn:
            conn.execute("DELETE FROM ephemeral WHERE token = ? AND kind IN (?, 'job')", (name, f"job-running:{owner}"))
            conn.execute(f"INSERT INTO ephemeral {_COLUMNS} VALUES ('job', ?, ?, ?, ?)",
                         (name, snapshot, now, now + keep))  # fmt: skip

    def job_row(self, name: str) -> tuple[str, bytes] | None:
        """(owner, snapshot) of the worker running job ``name``, ("", snapshot) once it finished; None: never run."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT kind, value FROM ephemeral WHERE token = ? AND expires_at >= ? AND (kind = 'job' OR kind LIKE "
                "'job-running:%') ORDER BY kind DESC",
                (name, time.time()),
            ).fetchall()
        if not rows:
            return None
        kind, value = rows[0]["kind"], bytes(rows[0]["value"])
        return kind.partition(":")[2], value

    # --- A lease: one process at a time does a piece of work, across the server's processes (D-155) -----------------
    # One row "lease" under the work's name, its owner as value, gone after ``seconds`` without renewal (that process
    # stopped).

    def take_lease(self, name: str, owner: str, seconds: float) -> bool:
        """Hold lease ``name`` for ``owner`` (again, if it is already its own) for ``seconds``; False while another
        owner holds it."""
        now = time.time()
        with self._conn() as conn:
            conn.execute("DELETE FROM ephemeral WHERE kind = 'lease' AND token = ? AND (expires_at < ? OR value = ?)",
                         (name, now, owner.encode()))  # fmt: skip
            done = conn.execute("INSERT OR IGNORE INTO ephemeral (kind, token, value, created_at, expires_at) VALUES "
                                "('lease', ?, ?, ?, ?)", (name, owner.encode(), now, now + seconds))  # fmt: skip
            return done.rowcount == 1

    def renew_lease(self, name: str, owner: str, seconds: float) -> bool:
        """``seconds`` more of lease ``name``; False when ``owner`` no longer holds it."""
        with self._conn() as conn:
            done = conn.execute("UPDATE ephemeral SET expires_at = ? WHERE kind = 'lease' AND token = ? AND value = ?",
                                (time.time() + seconds, name, owner.encode()))  # fmt: skip
            return done.rowcount == 1

    def drop_lease(self, name: str, owner: str | None) -> None:
        """Let go of lease ``name`` held by ``owner``; None: whoever holds it (one a process that stopped left)."""
        with self._conn() as conn:
            if owner is None:
                conn.execute("DELETE FROM ephemeral WHERE kind = 'lease' AND token = ?", (name,))
                return
            conn.execute("DELETE FROM ephemeral WHERE kind = 'lease' AND token = ? AND value = ?",
                         (name, owner.encode()))  # fmt: skip

    # --- Who has an invoice open on its review screen, on the server (D-184) ---------------------------------------
    # One row per invoice and person: kind "open:<invoice id>", the person's key as token, the name shown as value.
    # The screen's poll renews it; gone ``ttl`` seconds after the last renewal (a tab closed or hidden).

    def keep_open(self, invoice_id: int, person: str, name: str, ttl: float, renew: float) -> bool:
        """``person`` (``name``) has invoice ``invoice_id`` open, for ``ttl`` seconds more. Written only when it was
        last written ``renew`` seconds ago or more, or under another name: else nothing is (True when it is)."""
        kind = f"open:{invoice_id}"
        with self._conn() as conn:
            row = conn.execute(f"SELECT value, expires_at - {_DB_NOW} AS left FROM ephemeral WHERE kind = ? AND "
                               "token = ?", (kind, person)).fetchone()  # fmt: skip
            if row is not None and bytes(row["value"]) == name.encode() and row["left"] > ttl - renew:
                return False
            conn.execute(f"DELETE FROM ephemeral WHERE {_OPEN} AND expires_at < {_DB_NOW}")
            conn.execute(f"INSERT INTO ephemeral {_COLUMNS} VALUES (?, ?, ?, {_DB_NOW}, {_DB_NOW} + ?) ON CONFLICT"
                         "(kind, token) DO UPDATE SET value = excluded.value, expires_at = excluded.expires_at",
                         (kind, person, name.encode(), ttl))  # fmt: skip
        return True

    def open_by(self, invoice_id: int | None = None) -> dict[int, dict[str, str]]:
        """Who has which invoice open now (``keep_open``): {invoice id: {person: name}}, the first to open it first;
        one invoice's, or every one's."""
        where, params = ("kind = ?", (f"open:{invoice_id}",)) if invoice_id is not None else (_OPEN, ())
        with self._conn() as conn:
            rows = conn.execute(f"SELECT kind, token, value FROM ephemeral WHERE {where} AND expires_at > {_DB_NOW} "
                                "ORDER BY created_at", params).fetchall()  # fmt: skip
        found: dict[int, dict[str, str]] = {}
        for r in rows:
            found.setdefault(int(r["kind"][5:]), {})[r["token"]] = bytes(r["value"]).decode("utf-8", "replace")
        return found

    # --- A heartbeat: a process says it is alive, the others read how long ago (D-187) ------------------------------
    # One row "heartbeat" under the process's name (the server's background process: ``ops/health.py``), its time the
    # last beat; kept a day (older, it is as good as none).

    def beat(self, name: str) -> None:
        now = time.time()
        with self._conn() as conn:
            conn.execute(f"INSERT OR REPLACE INTO ephemeral {_COLUMNS} VALUES ('heartbeat', ?, ?, ?, ?)",
                         (name, b"", now, now + 86400))  # fmt: skip

    def heartbeat_age(self, name: str) -> float | None:
        """Seconds since ``name``'s last heartbeat (None: none within a day)."""
        with self._conn() as conn:
            row = conn.execute("SELECT created_at FROM ephemeral WHERE kind = 'heartbeat' AND token = ? AND "
                               "expires_at >= ?", (name, time.time())).fetchone()  # fmt: skip
        return max(0.0, time.time() - float(row[0])) if row else None

    # --- What each account uploaded in the last hour, on the server (D-109, kept here since D-111) -------------------

    def take_upload_allowance(self, account: str, size: int, window: float, most: int, most_bytes: int) -> bool:
        """Count an upload of ``size`` bytes for ``account`` when it stays within ``most`` uploads and ``most_bytes``
        in ``window`` seconds (True), else nothing is counted (False). One transaction: every web worker counts the
        same uploads."""
        now = time.time()
        kind, token = f"upload-allowance:{account}", secrets.token_urlsafe(8)
        with self._conn() as conn:
            conn.execute("DELETE FROM ephemeral WHERE kind = ? AND expires_at < ?", (kind, now))
            conn.execute("INSERT INTO ephemeral (kind, token, value, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                         (kind, token, str(size).encode(), now, now + window))  # fmt: skip
            count, total = conn.execute("SELECT COUNT(*), SUM(CAST(CAST(value AS TEXT) AS INTEGER)) FROM ephemeral "
                                        "WHERE kind = ?", (kind,)).fetchone()  # fmt: skip
            if count > most or (total or 0) > most_bytes:
                conn.execute("DELETE FROM ephemeral WHERE kind = ? AND token = ?", (kind, token))
                return False
        return True
