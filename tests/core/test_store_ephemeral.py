"""What the dashboard keeps for a short while (core/store/ephemeral.py): who has an invoice open on its review screen
(D-184); what waits erased when it goes."""

from __future__ import annotations

import random
import sqlite3
import time

import pytest

from ap_coder.core.store import Store, dialect


def test_an_invoice_open_is_written_once_a_renewal_and_forgotten_after_its_time(tmp_path):
    store = Store(tmp_path / "ap.db")
    assert store.keep_open(7, "ann", "Ann Lee", ttl=120, renew=45)
    assert store.keep_open(7, "bo", "Bo Chen", ttl=120, renew=45)
    assert store.open_by() == {7: {"ann": "Ann Lee", "bo": "Bo Chen"}}  # the first to open it first
    assert store.open_by(7) == store.open_by() and store.open_by(8) == {}
    with store._conn() as conn:  # nothing written by a renewal sooner than 45 s after the last
        before = conn.execute("SELECT total_changes()").fetchone()[0]
        assert not store.keep_open(7, "ann", "Ann Lee", ttl=120, renew=45)
        assert conn.execute("SELECT total_changes()").fetchone()[0] == before
    with store._conn() as conn:  # renewed 50 s ago: written again
        conn.execute("UPDATE ephemeral SET expires_at = expires_at - 50 WHERE token = 'ann'")
    assert store.keep_open(7, "ann", "Ann Lee", ttl=120, renew=45)
    with store._conn() as conn:  # Bo's tab closed two minutes ago: gone
        conn.execute("UPDATE ephemeral SET expires_at = expires_at - 121 WHERE token = 'bo'")
    assert store.open_by() == {7: {"ann": "Ann Lee"}}


def test_an_invoice_open_lasts_by_the_databases_clock_not_the_computers(tmp_path, monkeypatch):
    """As B-1770: the computer's clock moved an hour (or a process paused) leaves who has it open as it is."""
    store = Store(tmp_path / "ap.db")
    store.keep_open(7, "ann", "Ann Lee", ttl=120, renew=45)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 3600)
    assert store.open_by() == {7: {"ann": "Ann Lee"}}
    assert not store.keep_open(7, "ann", "Ann Lee", ttl=120, renew=45)  # and not renewed: written a moment ago


# --- What waits a short while is erased when it goes --------------------------------------------------------------
# A made-up marker of no real number or name, in a CSV's rows as a supplier list's upload waits (web/files.py).
_MARK = b"QZ-ERASE-MARK-5508"


def _csv(size: int) -> bytes:
    """A made-up supplier list of about ``size`` bytes, the marker on every row, as an upload waits: name, NUL, file."""
    row = b"41001,ACME LTD," + _MARK + b",V,C\r\n"
    head = b"suppliers.csv\0Address Number,Alpha Name,Tax ID,Sch Typ,Person/Corporation Code\r\n"
    return head + row * max(1, size // len(row))


def readable(path) -> bytes:
    """``path``'s bytes; of a shared memory file (``-shm``) all but bytes 120 to 135, SQLite's locks, which Windows
    refuses to read while a connection holds them (they hold no row)."""
    with open(path, "rb") as file:
        if not path.name.endswith("-shm"):
            return file.read()
        head = file.read(120)
        file.seek(136)
        return head + file.read()


def _where(path, marker: bytes = _MARK) -> list[str]:
    """Which of the database file, its write-ahead log and its shared memory file hold ``marker``'s bytes."""
    found = [path.with_name(path.name + end) for end in ("", "-wal", "-shm")]
    return [p.name for p in found if p.exists() and marker in readable(p)]


def _reading(path):
    """Another connection open on the database, as a dashboard worker's, that has read it."""
    other = sqlite3.connect(path)
    other.execute("SELECT count(*) FROM ephemeral").fetchone()
    return other


def _gone_by(store, way: str) -> None:
    """The upload ``_csv`` kept, then removed one of the ways what waits goes."""
    kind = "upload:"
    token = store.keep_ephemeral(kind, _csv(300), 3600, keep=2)
    if way == "loaded":  # (its Load: drop_upload)
        store.drop_ephemeral(kind, token, any_of=True)
    elif way == "taken":
        assert store.ephemeral(kind, token, take=True) is not None
    elif way == "oldest":  # (the person's last ``keep`` kept)
        store.keep_ephemeral(kind, b"other.csv\0a", 3600, keep=2)
        store.keep_ephemeral(kind, b"other.csv\0b", 3600, keep=2)
    elif way == "replaced":  # (kept again under its token)
        store.keep_ephemeral(kind, b"other.csv\0a", 3600, token=token)
    elif way == "expired":  # (its hour over, removed as another is kept)
        with store._conn() as conn:
            conn.execute("UPDATE ephemeral SET expires_at = ? WHERE token = ?", (time.time() - 1, token))
        store.keep_ephemeral("flash", b"[]", 60)
    assert _MARK not in (store.ephemeral(kind, token, any_of=True) or b"")


@pytest.mark.parametrize("way", ["loaded", "taken", "oldest", "replaced", "expired"])
def test_what_waits_is_erased_from_the_file_and_its_log_when_it_goes(tmp_path, way):
    """Each way an upload stops waiting overwrites it, and none of its bytes are left in the database file, its
    write-ahead log or its shared memory file, with another connection open that reads meanwhile (B-3535)."""
    store = Store(tmp_path / "ap.db")
    other = _reading(store.path)
    try:
        with store._conn() as conn:
            assert dialect.journal_mode(conn) == "wal"
        _gone_by(store, way)
        other.execute("SELECT count(*) FROM ephemeral").fetchone()
        assert _where(store.path) == []
    finally:
        other.close()


def test_a_large_upload_is_erased_from_the_file_and_its_log_when_its_load_drops_it(tmp_path):
    """An upload of 20 MB, most of it on pages of its own: those pages are overwritten too (B-3535)."""
    store = Store(tmp_path / "ap.db")
    other = _reading(store.path)
    try:
        token = store.keep_ephemeral("upload:", _csv(20 * 1024 * 1024), 3600, keep=24)
        assert _where(store.path)
        store.drop_ephemeral("upload:", token, any_of=True)
        assert _where(store.path) == []
    finally:
        other.close()


def test_what_a_reader_keeps_in_the_log_is_erased_at_the_next_look_once_it_has_read(tmp_path):
    """A reader of an older moment keeps the log from being emptied when an upload goes: its bytes stay until that
    reader is done and the next look (``forget_expired``) empties it (B-3535)."""
    store = Store(tmp_path / "ap.db")
    token = store.keep_ephemeral("upload:", _csv(300), 3600)
    other = _reading(store.path)
    try:
        other.execute("BEGIN")
        other.execute("SELECT count(*) FROM ephemeral").fetchone()  # (its moment: before the upload went)
        store.drop_ephemeral("upload:", token, any_of=True)
        assert _where(store.path)
        assert store.forget_expired() == 0 and _where(store.path)  # (still in the way)
        other.rollback()
        assert store.forget_expired() == 0 and _where(store.path) == []
    finally:
        other.close()


def test_an_upload_moved_about_by_the_other_short_lived_rows_leaves_no_copy_when_it_goes(tmp_path):
    """The other short-lived rows (who has an invoice open, a heartbeat, a lease) written and removed beside uploads
    move the uploads' rows from page to page: no copy of one is left behind once it goes (B-3535)."""
    rnd = random.Random(5)
    store, tokens = Store(tmp_path / "ap.db"), []
    for _ in range(400):
        pick = rnd.random()
        if pick < 0.3:
            tokens.append(store.keep_ephemeral("upload:", _csv(rnd.choice([200, 1500, 3000, 30000])), 3600, keep=24))
        elif pick < 0.5:
            store.keep_open(rnd.randrange(50), f"p{rnd.randrange(9)}", "Name " * rnd.randrange(1, 60), 120, 0)
        elif pick < 0.6:
            store.beat(f"process {rnd.randrange(30)}")
        elif pick < 0.75:
            store.take_lease(f"lease {rnd.randrange(40)}", "o" * rnd.randrange(1, 300), 600)
        elif pick < 0.85:
            store.drop_lease(f"lease {rnd.randrange(40)}", None)
        elif tokens:
            store.drop_ephemeral("upload:", tokens.pop(rnd.randrange(len(tokens))), any_of=True)
    for token in tokens:
        store.drop_ephemeral("upload:", token, any_of=True)
    assert _where(store.path) == []
