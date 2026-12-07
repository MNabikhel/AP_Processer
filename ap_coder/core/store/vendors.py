"""The vendor list: the vendors added on the review screen, how an invoice's vendor is found among those whose names
read alike (``find_vendor``, ``vendor_key_for``), each vendor's invoices and terms, the Vendors page's summaries, and
where we are (``our_province``, ``site_provinces``). The vendor master imported from the ERP
(``import_vendor_master``) and what its rows say (hold codes, retired names, people) are ``vendor_master``'s; its
names in use are importable from here as before."""

from __future__ import annotations

import bisect
import json
import re
import sqlite3
import threading
from types import MappingProxyType
from typing import Any

from ...coding.terms import JDE_TERMS_SETTING, jde_meaning, jde_table_of
from ..caches import MB, Bounded, size_of
from ..chart import SKIP_WORDS_SAVED as SKIP_WORDS  # noqa: F401  (the default as the setting holds it)
from ..chart import SKIP_WORDS_SETTING  # noqa: F401  (imported from here by the Vendors page)
from ..keys import ADDED_HERE, norm_tax_number, other_tax_account, same_tax_number
from ..memory import vendor_key
from ..tax_setup import ELECTED_QST_SETTING, ELECTED_SETTING, supplier_number
from ._base import (
    _ACTIVE_IN,
    ACTIVE_STATUSES,
    FAILED,
    _in_list,
    _now,
)
from .capture import capture_lookup
from .dialect import begin_write
from .learning import one_snapshot
from .reports import OWN_WORK
from .summary import fetch_rows
from .vendor_master import (  # noqa: F401  (the names this module had before the vendor master was its own part)
    HOLD_CODES_SETTING,
    PAYMENTS_ONLY,
    STAR,
    listed,
    name_marker,
    person_name,
    sharing,
    with_number,
)

# An invoice's coding as approved, else as read (a blank one counts as none), for json_extract: no invoice's whole AI
# output is parsed for a few fields.
_DOC = "COALESCE(NULLIF(NULLIF(final_output, 'null'), '{}'), NULLIF(ai_output, 'null'), '{}')"

# Each vendor's invoices (``vendor_invoices``), kept in this process for the vendors asked most recently (D-160): at
# most VENDOR_ROWS_KEPT rows in all (about 1 KB a row: 50 MB), one vendor up to half of them (a year's biggest vendor
# has about 23,000), and VENDOR_KEYS_KEPT vendors (each name typed on the review screen is asked for, most with no
# invoices), the rows held counted as they are kept and dropped, and within VENDOR_ROWS_MOST bytes (D-195). Each with
# its stamp: (the database's ``summary_id``, the last change of the vendors' change log the rows hold, D-174, and the
# vendor's count of changes then, B-1811).
VENDOR_ROWS_KEPT = 50_000
VENDOR_KEYS_KEPT = 4_096
VENDOR_ROWS_MOST = 64 * MB
_VENDOR_ROWS = Bounded("vendors' invoices", VENDOR_ROWS_MOST, size=lambda kept: size_of(kept[1]))
_VENDOR_ROWS_HELD = 0
_VENDOR_ROWS_LOCK = threading.Lock()
VENDORS_SETTLE = OWN_WORK  # the Vendors page's counts and spend: behind a change by ten times their work (B-2044)
TOTALS_FORMAT = "vendor-totals-1"  # their format as kept for every process (``shared_answer``, D-198)


# The words an ERP's names carry for "retired: do not use": the default, the setting's name and how a word is found
# in a name are ``core/chart.py``'s, the one definition for a supplier and a business unit of the chart of accounts
# alike (D-209): commas between the words, and saved blank they are none. A supplier is also marked by a star before
# or after its name (``STAR``): while the setting is as it comes, and once it is saved only if the list has the star,
# a word of it like the others (``Store.supplier_markers``, B-2160; the chart finds no word in a star).


def _keep_vendor_rows(key: tuple[str, str], stamp: tuple[Any, int, int], rows: list[Any]) -> None:
    """``rows`` kept as the newest; the vendors asked longest ago go while over either cap. A vendor of more rows than
    half the cap is not kept (what was kept of it goes): the other half stays for the others (B-1721)."""
    global _VENDOR_ROWS_HELD
    with _VENDOR_ROWS_LOCK:
        before = _VENDOR_ROWS.pop(key, None)
        _VENDOR_ROWS_HELD -= len(before[1]) if before else 0
        if len(rows) > VENDOR_ROWS_KEPT // 2:
            return
        _VENDOR_ROWS[key] = (stamp, rows)  # (the ones used longest ago go past VENDOR_ROWS_MOST)
        _VENDOR_ROWS_HELD = sum(len(kept[1]) for kept in _VENDOR_ROWS.values())
        while _VENDOR_ROWS_HELD > VENDOR_ROWS_KEPT or len(_VENDOR_ROWS) > VENDOR_KEYS_KEPT:
            _, (_, dropped) = _VENDOR_ROWS.popitem(last=False)
            _VENDOR_ROWS_HELD -= len(dropped)


def _vendor_invoice_rows(conn: sqlite3.Connection, key: str, ids: list[int] | None) -> list[dict[str, Any]]:
    """``Store._vendor_invoices`` on ``conn``."""
    doc = _DOC
    fields = ", ".join(
        f"json_extract({doc}, '$.{field}') AS {name}"
        for field, name in (
            ("gst_hst_registration_number", "gst_hst_number"), ("qst_registration_number", "qst_number"),
            ("pst_registration_number", "pst_number"), ("remit_bank_account", "bank_account"),
            ("original_invoice_number", "original_invoice_number"),
        )
    )  # fmt: skip
    some = "" if ids is None else f" AND {_in_list('id')}"
    rows = [
        dict(r)
        for r in conn.execute(
            f"""SELECT id, status, export_batch, vendor_name, invoice_number, invoice_date, currency,
                      grand_total, created_at, reviewed_at, {fields}
               FROM invoices WHERE vendor_key = ?{some} ORDER BY id DESC""",
            (key,) if ids is None else (key, json.dumps(ids)),
        )
    ]
    for r in rows:
        for name in ("gst_hst_number", "qst_number", "pst_number", "bank_account", "original_invoice_number"):
            r[name] = r[name] or ""
    return rows


def _read_only(rows: list[dict[str, Any]]) -> list[Any]:
    """Rows as kept for every caller: each read-only (``MappingProxyType``), so none changes another's."""
    return [MappingProxyType(r) for r in rows]


def _newest_first(row: Any) -> int:
    """A vendor's invoice's place in ``vendor_invoices``' order (the newest first)."""
    return -row["id"]


def alike_names(printed: str, name: str) -> bool:
    """Whether ``name`` (what AP approved) can be what ``printed`` (what was read) misreads: the same letters but a few
    ("N0rthwind Supp1y" for "Northwind Supply"), or the one's words all in the other ("NORTHWIND" for "Northwind Supply
    Ltd."). The customer's name read as the vendor's, or another vendor's, is not (D-119)."""
    from difflib import SequenceMatcher

    a, b = vendor_key(printed or ""), vendor_key(name or "")
    if not a or not b or a == b:
        return False
    if SequenceMatcher(None, a.replace(" ", ""), b.replace(" ", "")).ratio() >= 0.75:
        return True
    wa, wb = set(a.split()), set(b.split())
    return min(len(wa), len(wb)) >= 1 and (wa <= wb or wb <= wa) and len("".join(wa & wb)) >= 4


# A trade name AP corrected (an alias unlike its vendor's name, D-409) is kept as a setting of its own,
# ``trade_name/<the name's key>``: its approvals as a JSON list, the newest first. Never in ``vendor_aliases``: an
# older build reads every row there as a name of the vendor, and vouches for it (B-3695). Its newest approvals kept
# (withdrawing the newest leaves the one before it), and at most so many trade names, the oldest going first.
TRADE_NAME = "trade_name/"
TRADE_KEPT = 2
TRADE_NAMES_KEPT = 1000
_TRADE_NAMES = (TRADE_NAME, TRADE_NAME[:-1] + chr(ord("/") + 1))  # every key starting "trade_name/", in order


def _rows_of(value: Any) -> list[dict[str, Any]]:
    try:
        rows = json.loads(value) if value else []
    except ValueError:
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _trade_rows(conn: Any, key: str) -> list[dict[str, Any]]:
    """The approvals that gave the name ``key`` a vendor of a name unlike it, the newest first ([] when none)."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (TRADE_NAME + key,)).fetchone()
    return _rows_of(row[0] if row else "")


def _keep_trade_rows(conn: Any, key: str, rows: list[dict[str, Any]]) -> None:
    if rows:
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = "
                     "excluded.value", (TRADE_NAME + key, json.dumps(rows[:TRADE_KEPT])))  # fmt: skip
    else:
        conn.execute("DELETE FROM settings WHERE key = ?", (TRADE_NAME + key,))


def _all_trade_rows(conn: Any) -> list[tuple[str, list[dict[str, Any]]]]:
    """(setting, its approvals) of every trade name kept."""
    found = conn.execute("SELECT key, value FROM settings WHERE key >= ? AND key < ?", _TRADE_NAMES).fetchall()
    return [(k, _rows_of(v)) for k, v in found]


def _fewer_trade_names(conn: Any, key: str) -> None:
    """The oldest trade names gone, past ``TRADE_NAMES_KEPT``, never ``key``'s (the one just kept)."""
    kept = _all_trade_rows(conn)
    if len(kept) > TRADE_NAMES_KEPT:
        kept.sort(key=lambda kr: (kr[0] == TRADE_NAME + key, str(kr[1][0].get("at") or "") if kr[1] else ""))
        gone = [k for k, _ in kept[: len(kept) - TRADE_NAMES_KEPT]]
        conn.execute(f"DELETE FROM settings WHERE {_in_list('key')}", (json.dumps(gone),))


def forget_trade_names(conn: Any, invoice_id: int) -> None:
    """The trade names an invoice's approval taught, withdrawn with it (``_forget_learning``)."""
    for setting, rows in _all_trade_rows(conn):
        if any(r.get("invoice_id") == invoice_id for r in rows):
            left = [r for r in rows if r.get("invoice_id") != invoice_id]
            _keep_trade_rows(conn, setting[len(TRADE_NAME) :], left)


def _alias_of(rows: list[dict[str, Any]], key: str, gst_number: Any) -> dict[str, Any] | None:
    """``vendor_alias`` of the approvals ``rows`` of the name ``key``, the newest first."""
    if not rows or vendor_key(rows[0]["vendor_name"]) == key:
        return None
    target = vendor_key(rows[0]["vendor_name"])
    confirmed = 0
    for r in rows:
        if vendor_key(r["vendor_name"]) != target:
            break
        confirmed += 1
    number, known = str(gst_number or "").strip(), str(rows[0]["gst_number"] or "")
    if number and known and not same_tax_number(number, known):
        return None
    return {"vendor_name": rows[0]["vendor_name"], "gst_number": known, "printed": rows[0]["printed"],
            "confirmed": confirmed}  # fmt: skip


class VendorsMixin:
    # --- A vendor name read wrong the same way, as AP corrected it (D-119) -------------------------------------------

    def remember_vendor_alias(self, printed: str, vendor_name: str, gst_number: Any = "", *,
                              invoice_id: int | None = None, read_number: Any = "") -> bool:  # fmt: skip
        """An approval that corrected the vendor name read (``printed``) to ``vendor_name``: the next invoice that reads
        so is that vendor's (``vendor_alias``). With ``vendor_name`` the name read itself (kept as read), a name AP
        corrected before is no longer taken for another. Kept with the approval (``invoice_id``): withdrawn with it.
        False when nothing was remembered: the names do not look alike, unless the GST/HST number the invoice was
        read with (``read_number``; none given for a name printed that is the company's own) is that vendor's own
        (``_numbered_alias``: a trade name, T-35, kept apart: ``TRADE_NAME``)."""
        key = vendor_key(printed or "")
        same = key == vendor_key(vendor_name or "")
        unlike = not same and not alike_names(printed, vendor_name)
        if not key or not vendor_name or (unlike and not self._numbered_alias(vendor_name, read_number)):
            return False
        row = {"printed": str(printed).strip(), "vendor_name": str(vendor_name).strip(),
               "gst_number": str(gst_number or "").strip(), "invoice_id": invoice_id, "at": _now()}  # fmt: skip
        with self._conn() as conn:
            begin_write(conn)  # the trade name's approvals read and written in one go
            traded = _trade_rows(conn, key)
            listed = conn.execute("SELECT 1 FROM vendor_aliases WHERE alias_key = ? LIMIT 1", (key,)).fetchone()
            if same and not traded and listed is None:
                return False  # a name approved as read, and never corrected: nothing to undo
            if unlike or (same and traded):  # a trade name, or one AP now keeps as read
                others = [r for r in traded if invoice_id is None or r.get("invoice_id") != invoice_id]
                _keep_trade_rows(conn, key, [row, *others])
                if not traded:
                    _fewer_trade_names(conn, key)
            if unlike or (same and listed is None):
                return True
            if invoice_id is not None:
                conn.execute("DELETE FROM vendor_aliases WHERE invoice_id = ? AND alias_key = ?", (invoice_id, key))
            conn.execute(
                "INSERT INTO vendor_aliases (alias_key, printed, vendor_name, gst_number, invoice_id, at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, row["printed"], row["vendor_name"], row["gst_number"], invoice_id, row["at"]),
            )
        return True

    def _numbered_alias(self, vendor_name: str, read_number: Any) -> bool:
        """Whether a name unlike the vendor's may still be remembered for it: the GST/HST number read on the invoice
        is the vendor's own in the vendor list (the same registration, or another account of its business number:
        T-36)."""
        if sum(c.isdigit() for c in norm_tax_number(read_number)) < 9:
            return False
        listed = str((self.find_vendor(vendor_name, read_number) or {}).get("expected_gst") or "")
        return same_tax_number(read_number, listed) or other_tax_account(read_number, listed)

    def vendor_alias(self, name: str | None, gst_number: Any = None, *, trade_names: bool = True
                     ) -> dict[str, Any] | None:  # fmt: skip
        """The vendor an invoice whose vendor name reads ``name`` is, as AP corrected that name on an earlier invoice:
        {"vendor_name", "gst_number", "printed", "confirmed": approvals that said so since it was last approved
        otherwise}. None when AP never corrected this name, when its last approval kept it as read, or when the invoice
        shows a GST/HST number that is not that vendor's. ``trade_names``: a trade name AP corrected too (D-409)."""
        key = vendor_key(name or "")
        if not key:
            return None
        with self._conn() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM vendor_aliases WHERE alias_key = ? ORDER BY id DESC LIMIT 50", (key,))]  # fmt: skip
            traded = _trade_rows(conn, key) if trade_names else []
            # A trade name that is a listed vendor's own name: that vendor's, unless the invoice prints the number
            # the trade name was taught with (B-3703).
            named = bool(traded) and conn.execute(
                "SELECT 1 FROM vendors WHERE vendor_key = ? OR (vendor_key >= ? AND vendor_key < ?) LIMIT 1",
                (key, f"{key} #", f"{key} $")).fetchone() is not None  # fmt: skip
        alias = _alias_of(rows, key, gst_number)
        if alias:
            return alias
        alias = _alias_of(traded, key, gst_number)
        known = (alias or {}).get("gst_number")
        if alias and named and not (same_tax_number(gst_number, known) or other_tax_account(gst_number, known)):
            return None
        return alias

    def _aliased(self, name: str | None, gst_number: Any = None, *, trade_names: bool = False) -> str | None:
        """The vendor name ``name`` reads as, AP corrected (``vendor_alias``; ``trade_names``: a trade name too), when
        no vendor goes by ``name`` itself; None otherwise."""
        key = vendor_key(name or "")
        if not key:
            return None
        with self._conn() as conn:
            if conn.execute("SELECT 1 FROM vendor_aliases WHERE alias_key = ? LIMIT 1", (key,)).fetchone() is None and (
                not trade_names or not _trade_rows(conn, key)
            ):
                return None  # the usual case: one look, no other
            if conn.execute("SELECT 1 FROM vendors WHERE vendor_key = ?", (key,)).fetchone() is not None:
                return None  # a vendor of that very name
        alias = self.vendor_alias(name, gst_number, trade_names=trade_names)
        return alias["vendor_name"] if alias else None

    # --- Vendors ----------------------------------------------------------------------------------------

    def get_vendor(self, key: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM vendors WHERE vendor_key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def held_vendors(self) -> list[dict[str, Any]]:
        """The vendors on hold, here or in JD Edwards: kept in each process until the vendor list changes
        (``changes/vendors``, D-159), not read out of 20,000 vendors at each check (D-174). Each caller gets rows of
        its own."""
        kept = self.summary_memo("held_vendors", self._held_vendors, topic="", changes="vendors")
        return [dict(r) for r in kept]

    def _held_vendors(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            # (a hold payment code that holds the payments only stops no invoice: ``stops_vouchers``, B-2157)
            return fetch_rows(conn, "SELECT * FROM vendors WHERE status = 'on_hold' OR (COALESCE(erp_hold, '') != '' "
                              f"AND NOT {_in_list('erp_hold')})", (json.dumps(list(PAYMENTS_ONLY)),))  # fmt: skip

    def find_vendor(self, name: str | None, gst_number: Any = None, erp_id: Any = None) -> dict[str, Any] | None:
        """The vendor list's row for an invoice's vendor: among the vendors whose names read as this one (the vendor
        master keeps a second one under "<name> #<ERP ID>", B-930), the one with the invoice's GST/HST number, else
        its ERP ID, else the one under the name itself (B-1021). None when no vendor goes by this name. One vendor by
        the name (the usual case): that vendor, whatever number the invoice shows (the checks then say it differs)."""
        key = vendor_key(name or "")
        if not key:
            return None
        aliased = self._aliased(name, gst_number)
        # A name AP corrected to this vendor's (D-119); a trade name (D-409) never: the vendor list would then
        # confirm the vendor by it (B-3692).
        if aliased and alike_names(name or "", aliased):
            name, key = aliased, vendor_key(aliased)
        with self._conn() as conn:
            # The keys starting "<key> #" are those from "<key> #" up to "<key> $": a seek in the vendor key's index,
            # not a read of the whole list (B-1582); in the order they were kept, as before.
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM vendors WHERE vendor_key = ? OR (vendor_key >= ? AND vendor_key < ?) ORDER BY rowid",
                (key, f"{key} #", f"{key} $"),
            )]  # fmt: skip
        own = next((r for r in rows if r["vendor_key"] == key), None)
        if not rows:  # no vendor under the name as written: its supplier without a marker, or the person it names
            return self._vendor_named_otherwise(name or "")
        if len(rows) < 2:
            return own
        number = norm_tax_number(gst_number)
        if sum(c.isdigit() for c in number) >= 9:
            found = [r for r in rows if r.get("expected_gst") and same_tax_number(r["expected_gst"], number)]
            if found:
                return own if own in found else found[0]
        ident = str(erp_id or "").strip()
        if ident:
            found = [r for r in rows if str(r.get("erp_id") or "").strip() == ident]
            if found:
                return own if own in found else found[0]
        # several supplier numbers in use go by the name, and nothing on the invoice says which: none of them, never
        # the first in silence (the review screen asks; a name picked there carries its number, B-2161)
        return None if sharing(rows) else own

    def skip_words(self) -> list[str]:
        """The words that mark a retired supplier in the ERP's names (SKIP_WORDS unless the setting lists others;
        saved blank they are none, as the chart reads the same setting)."""
        return listed(self.get_setting(SKIP_WORDS_SETTING, SKIP_WORDS))

    def supplier_markers(self) -> list[str]:
        """What marks a retired supplier in its name (``name_marker``): the skip words, and STAR for a star before or
        after the name. The star marks while the setting is as it comes; once the list is saved (the vendor master's
        import form), only if it has the star: taken off the list, a star marks nothing (B-2160)."""
        saved = self.get_setting(SKIP_WORDS_SETTING, "\0")  # (a default no saved list can be)
        return [*listed(SKIP_WORDS), STAR] if saved == "\0" else listed(saved)

    def vendor_key_for(self, name: str | None, gst_number: Any = None) -> str:
        """The vendor an invoice is filed under (its history, its lessons, its terms, its checks): the vendor list's
        vendor of its name and GST/HST number (``find_vendor``: two suppliers whose names read the same are two
        vendors, the second kept as "<name> #<supplier number>", B-1021), else the vendor of a name AP corrected
        (D-119), else ``vendor_key`` of the name. ``vendor_key`` alone is a name's key, for matching names."""
        key = vendor_key(name or "")
        if not key:
            return ""
        found = self.find_vendor(name, gst_number)
        if found:
            return found["vendor_key"]
        # a name AP corrected, of a vendor not in the list (D-119), or a trade name (D-409)
        aliased = self._aliased(name, gst_number, trade_names=True)
        return vendor_key(aliased) if aliased else key

    def save_vendor(
        self, key: str, display_name: str, status: str = "active", expected_gst: str = "", notes: str = "",
        actor: str | None = None, qst_number: str | None = None, pst_number: str | None = None,
        province: str | None = None,
    ) -> None:  # fmt: skip
        """Add or change a vendor. QST, PST and province left None keep what the vendor has."""
        if status not in ("active", "on_hold"):
            raise ValueError(f"unknown vendor status {status!r}")
        before = self.get_vendor(key) or {}
        values = {"status": status, "expected_gst": expected_gst.strip(), "notes": notes.strip()}
        extra = {"qst_number": qst_number, "pst_number": pst_number, "province": province}
        values.update({k: str(v).strip().upper() if k == "province" else str(v).strip()
                       for k, v in extra.items() if v is not None})  # fmt: skip
        keep = {k: before.get(k) or "" for k in extra if extra[k] is None}
        row = {**keep, **values}
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO vendors (vendor_key, display_name, status, expected_gst, notes, updated_at, qst_number,
                   pst_number, province)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(vendor_key) DO UPDATE SET
                   display_name = excluded.display_name, status = excluded.status,
                   expected_gst = excluded.expected_gst, notes = excluded.notes, updated_at = excluded.updated_at,
                   qst_number = excluded.qst_number, pst_number = excluded.pst_number, province = excluded.province""",
                (key, display_name, status, values["expected_gst"], values["notes"], _now(), row["qst_number"],
                 row["pst_number"], row["province"]),
            )  # fmt: skip
            changed = {k: v for k, v in values.items() if before.get(k, "active" if k == "status" else "") != v}
            if changed:
                # A vendor's note is in a check's words only while it is on hold, or added from the review screen
                # (VENDOR_ON_HOLD, VENDOR_ADDED_HERE): another one's changes no check (D-155).
                said = status == "on_hold" or before.get("erp_hold") or before.get("in_master") == ADDED_HERE
                self._log(conn, "vendor_updated", actor=actor, detail={"vendor": display_name, **changed},
                          checked=not before or set(changed) != {"notes"} or bool(said))  # fmt: skip

    def our_province(self) -> str:
        """Where invoices are delivered to us when they print no ship-to (Settings → Review), "" if not set."""
        return self.get_setting("our_province").strip().upper()

    def our_names(self) -> list[str]:
        """The company's own names, as suppliers print them in the bill-to (Settings → Review, one a line): the
        customer's, never an invoice's supplier (B-2642)."""
        return [name.strip() for name in self.get_setting("our_names").splitlines() if name.strip()]

    def intercompany_elected(self, qst: bool = False) -> frozenset[str]:
        """The supplier numbers in a closely related election with us (GL accounts & tax, one a line, T-16): ETA
        s.156's, or with ``qst`` the QST's own (form FP-4616-V); as JD Edwards' numbers ("020001" is 20001)."""
        text = self.get_setting(ELECTED_QST_SETTING if qst else ELECTED_SETTING)
        return frozenset(supplier_number(line) for line in text.splitlines() if line.strip())

    def site_provinces(self) -> dict[str, str]:
        """{cost center: province} for sites in other provinces than ours (Settings → Review: "CC400=BC" per line)."""
        out: dict[str, str] = {}
        for line in re.split(r"[\n,;]+", self.get_setting("site_provinces")):
            code, sep, province = line.partition("=")
            if sep and code.strip() and province.strip():
                out[code.strip()] = province.strip().upper()
        return out

    def vendor_choices(self) -> list[dict[str, Any]]:
        """The vendors a reviewer picks from on the review screen: the vendor master's and the ones added there; with
        no vendor master, every vendor with an approved invoice too. Sorted by name. One of several suppliers in use
        under one name is named with its number ("LAKESIDE CATERING LTD #2004"): the pick an invoice keeps."""
        with self._conn() as conn:
            rows = fetch_rows(conn, "SELECT * FROM vendors WHERE in_master IN (1, 2)")
            if not any(r["in_master"] == 1 for r in rows):
                known = {r["vendor_key"] for r in rows}
                # the tax numbers AP gave such a vendor on the Vendors page come along (the review screen fills them)
                own = {r["vendor_key"]: r for r in fetch_rows(conn, "SELECT * FROM vendors WHERE in_master = 0")}
                for r in self.summary_memo("approved_vendors", self._approved_vendors, "approved_vendors"):
                    if r["vendor_key"] not in known:
                        numbers = {c: own.get(r["vendor_key"], {}).get(c) or ""
                                   for c in ("expected_gst", "qst_number", "pst_number")}  # fmt: skip
                        rows.append({"vendor_key": r["vendor_key"], "display_name": r["name"], "in_master": 0,
                                     **numbers})  # fmt: skip
        named: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            named.setdefault(str(r["vendor_key"]).partition(" #")[0], []).append(r)
        for group in named.values():  # the suppliers of one name are offered each with its number (B-2161)
            for r in sharing(group) if len(group) > 1 else ():
                r["display_name"] = with_number(r)
        return sorted(rows, key=lambda r: str(r.get("display_name") or "").lower())

    def _approved_vendors(self) -> list[dict[str, Any]]:
        """Every vendor with an approved invoice, its name (``vendor_choices``)."""
        with self._conn() as conn:
            self._summary_fresh(conn)
            return fetch_rows(conn, "SELECT vendor_key, MAX(vendor_name) name FROM invoice_summary WHERE status = "
                                    "'approved' AND vendor_key != '' GROUP BY vendor_key")  # fmt: skip

    def add_vendor_here(
        self, name: str, *, gst: str = "", qst: str = "", pst: str = "", province: str = "", actor: str | None = None,
        invoice_id: int | None = None,
    ) -> str:  # fmt: skip
        """A new vendor added to the vendor list from the review screen (``vendors.ADDED_HERE``): every invoice from
        it needs a person until it is in the vendor master imported from the ERP. Returns its key. A vendor already
        in the list is refused (ValueError). One AP gave tax numbers on the Vendors page keeps those the dialog left
        blank; the ones it replaces are in the event."""
        key = vendor_key(name)
        if not key:
            raise ValueError("Type the vendor's name.")
        before = self.get_vendor(key) or {}
        if before.get("in_master"):
            raise ValueError(f"{before.get('display_name') or name} is already in the vendor list: pick it.")
        note = f"Added by {actor or 'a reviewer'} on {_now()[:10]}"
        note += f" from invoice #{invoice_id}." if invoice_id else "."
        notes = "\n".join(n for n in (note, str(before.get("notes") or "").strip()) if n)
        given = {"gst": gst.strip(), "qst": qst.strip(), "pst": pst.strip(), "province": province.strip().upper()}
        old = {k: str(before.get(c) or "") for k, c in (("gst", "expected_gst"), ("qst", "qst_number"),
                                                        ("pst", "pst_number"), ("province", "province"))}  # fmt: skip
        numbers = {k: given[k] or old[k] for k in given}  # left blank, AP's own numbers stay (B-2549)
        replaced = {k: old[k] for k in given if old[k] and numbers[k] != old[k]}
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO vendors (vendor_key, display_name, status, expected_gst, notes, updated_at, qst_number,
                   pst_number, province, in_master) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 2)
                   ON CONFLICT(vendor_key) DO UPDATE SET display_name = excluded.display_name,
                   expected_gst = excluded.expected_gst, notes = excluded.notes, updated_at = excluded.updated_at,
                   qst_number = excluded.qst_number, pst_number = excluded.pst_number, province = excluded.province,
                   in_master = 2""",
                (key, name.strip(), before.get("status") or "active", numbers["gst"], notes, _now(), numbers["qst"],
                 numbers["pst"], numbers["province"]),
            )  # fmt: skip
            self._log(conn, "vendor_added", invoice_id=invoice_id, actor=actor, detail={
                "vendor": name.strip(), **numbers, **({"replaced": replaced} if replaced else {})})  # fmt: skip
        return key

    def delete_vendors(self, keys: list[str], actor: str | None = None) -> int:
        """Remove vendors from the vendor list (e.g. the demo's sample vendor master), logged: an on-hold vendor
        removed lifts its hold."""
        where, params = _in_list("vendor_key"), (json.dumps(list(keys)),)
        with self._conn() as conn:
            names = [r[0] or r[1] for r in conn.execute(f"SELECT display_name, vendor_key FROM vendors WHERE {where}",
                                                         params)]  # fmt: skip
            count = conn.execute(f"DELETE FROM vendors WHERE {where}", params).rowcount
            if count:
                self._log(conn, "vendors_deleted", actor=actor, detail={"vendors": names})
            return count

    def all_vendor_terms(self) -> dict[str, str]:
        """{vendor_key: payment terms} for every vendor that has terms in the vendor master (``vendor_terms``)."""
        with self._conn() as conn:
            rows = conn.execute("SELECT vendor_key, terms FROM vendors WHERE terms != '' OR in_master = 1").fetchall()
        table = self.jde_terms_table()
        return {r[0]: said for r in rows if (said := jde_meaning(r[1], table))}

    def vendor_terms(self, key: str) -> str:
        """The vendor master's payment terms for this vendor ('' if none): a JD Edwards terms code as the words it
        stands for once its terms table is loaded (``terms.jde_meaning``, D-266); a supplier of the master with no
        code, the table's blank code's (B-3075)."""
        if not key:
            return ""
        with self._conn() as conn:
            row = conn.execute("SELECT terms, in_master FROM vendors WHERE vendor_key = ?", (key,)).fetchone()
        return jde_meaning(row[0], self.jde_terms_table()) if row and (row[0] or row[1]) else ""

    def jde_terms_table(self) -> dict[str, dict[str, Any]]:
        """JD Edwards' payment terms table as loaded on JD Edwards files ({} when none is)."""
        return jde_table_of(self.get_setting(JDE_TERMS_SETTING))

    def vendor_invoices(self, key: str, shared: bool = False) -> list[dict[str, Any]]:
        """This vendor's invoices (newest first) with the GST/HST number and bank account each one carried: the vendor
        checks and the tax-number notes both ask, at every check of the review screen. Kept in this process for each
        vendor (``_keep_vendor_rows``, D-160) on the same database (its ``summary_id``), and brought up to date from the
        vendors' change log (``vendor_changes``, kept by triggers: an invoice of its added or deleted, or a column
        listed here changed, whoever changed it), read with the stamp in one statement: only the invoices changed since
        are read again (D-174), all of them once the log no longer holds every change since (``VENDOR_CHANGES_KEPT``).
        A vendor too big to keep is read once in a page's session (``_session_memo``, B-1721). Inside a write under way
        they are read afresh and not kept: it may yet be undone. Each caller gets rows of its own; ``shared``: the rows
        kept, read-only (a check reads 23,000 of them, twice)."""
        kept = (str(self.path), key)
        with _VENDOR_ROWS_LOCK:
            hit = _VENDOR_ROWS.get(kept)
        rows = None
        with self._conn() as conn:
            if conn.in_transaction:
                return self._vendor_invoices(key, conn=conn)
            with one_snapshot(conn):  # (the log and the invoices it names read in one moment, B-1812)
                summary_id, first, last, count, logged, changed = conn.execute(
                    "SELECT (SELECT value FROM settings WHERE key = 'summary_id'), (SELECT MIN(seq) FROM "
                    "vendor_changes), (SELECT MAX(seq) FROM vendor_changes), (SELECT COALESCE(CAST(value AS INTEGER), "
                    "0) FROM settings WHERE key = 'changes/vendor/' || ?2), (SELECT COUNT(*) FROM vendor_changes WHERE "
                    "seq > ?1 AND vendor_key = ?2), (SELECT json_group_array(DISTINCT invoice_id) FROM vendor_changes "
                    "WHERE seq > ?1 AND vendor_key = ?2)",
                    (hit[0][1] if hit else None, key),
                ).fetchone()  # fmt: skip  (``seq > NULL``: none, when none is kept)
                stamp = (summary_id, last or 0, count or 0)
                # Every change since logged: the log still holds them all, and the vendor's count of changes (which
                # an older AP Coder's triggers keep too, writing no log) moved by as many (B-1811).
                if hit is not None and hit[0][0] == summary_id and hit[0][1] >= (first or 1) - 1 and (
                        stamp[2] - hit[0][2] == logged):  # fmt: skip
                    ids = json.loads(changed)
                    rows = self._vendor_rows_changed(key, hit[1], ids, conn) if ids else hit[1]
        if rows is None:
            rows = self._session_memo(("vendor_invoices", key, stamp), lambda: _read_only(self._vendor_invoices(key)),
                                      shared=True)  # fmt: skip
        if hit is not None and hit[0] == stamp:
            with _VENDOR_ROWS_LOCK:
                if kept in _VENDOR_ROWS:
                    _VENDOR_ROWS.move_to_end(kept)
        else:
            _keep_vendor_rows(kept, stamp, rows)
        return rows if shared else [r.copy() for r in rows]

    def _vendor_rows_changed(self, key: str, rows: list[Any], ids: list[int], conn: sqlite3.Connection) -> list[Any]:
        """``rows``, this vendor's invoices as kept (newest first), with the invoices ``ids`` read again (on ``conn``,
        in the moment the log was read): each changed, added, deleted, or moved to or from this vendor. A copy: the
        rows kept may be another caller's meanwhile."""
        fresh = _read_only(self._vendor_invoices(key, ids, conn=conn))
        rows = list(rows)
        for invoice_id in ids:  # found by its place in the order, not by looking at each row
            at = bisect.bisect_left(rows, -invoice_id, key=_newest_first)
            if at < len(rows) and rows[at]["id"] == invoice_id:
                del rows[at]
        for row in fresh:
            bisect.insort(rows, row, key=_newest_first)
        return rows

    def approved_numbers(self, keys: list[str]) -> dict[str, list[tuple[Any, Any]]]:
        """{vendor key: [(the GST/HST number, the bank account) its approved invoices carried, each pair once, the
        latest first]}, for the vendors ``keys`` (the vendors on hold: ``coding.vendors.held_vendor``), in one read; ""
        for one not carried. Kept in each process until an invoice of one of them changes (their counts,
        ``changes/vendor/<key>``, read first; not any approval of any vendor's, D-174) or other vendors are asked:
        each check asks it twice. Each caller gets lists of its own."""
        asked = tuple(keys)
        with self._conn() as conn:
            counts = tuple(tuple(r) for r in conn.execute(
                "SELECT key, value FROM settings WHERE key IN (SELECT 'changes/vendor/' || value FROM json_each(?)) "
                "ORDER BY key", (json.dumps(asked),),
            ))  # fmt: skip
        kept = self.summary_memo("approved_numbers", lambda: self._approved_numbers(list(asked)), topic="",
                                 asked=(asked, counts))  # fmt: skip
        return {key: list(numbers) for key, numbers in kept.items()}

    def _approved_numbers(self, keys: list[str]) -> dict[str, list[tuple[Any, Any]]]:
        with self._conn() as conn:  # (``+status``: by the vendors' index, not every approved invoice's)
            rows = conn.execute(
                f"SELECT vendor_key, json_extract({_DOC}, '$.gst_hst_registration_number'), json_extract({_DOC}, "
                "'$.remit_bank_account') FROM invoices WHERE vendor_key IN (SELECT value FROM json_each(?)) AND "
                "+status = 'approved' ORDER BY id DESC", (json.dumps(keys),)
            ).fetchall()  # fmt: skip
        out: dict[str, dict[tuple[Any, Any], None]] = {}
        for key, gst, bank in rows:
            out.setdefault(key, {})[(gst or "", bank or "")] = None
        return {key: list(numbers) for key, numbers in out.items()}

    def _vendor_invoices(self, key: str, ids: list[int] | None = None, *,
                         conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:  # fmt: skip
        """``vendor_invoices`` read from the invoices; with ``ids``, only those of them still this vendor's (on
        ``conn``, when given)."""
        if conn is None:
            with self._conn() as own:
                return _vendor_invoice_rows(own, key, ids)
        return _vendor_invoice_rows(conn, key, ids)

    def vendor_invoice_dates(self) -> list[dict[str, Any]]:
        """Vendor, date and total of every invoice in review or approved (for ``recurring.detect``), read for the work
        and kept nowhere: what is kept is its answer, once for every process (``recurring.detected``, D-175), not these
        rows in each worker that worked it out (about 140 MB at 300,000 invoices, B-1803)."""
        return self._vendor_invoice_dates()

    def _vendor_invoice_dates(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            self._summary_fresh(conn)
            return fetch_rows(
                conn,
                "SELECT vendor_key, vendor_name, invoice_date, grand_total, currency FROM invoice_summary "
                "WHERE vendor_key != '' AND +status IN " + _ACTIVE_IN + " ORDER BY id",  # as the invoices are kept
                ACTIVE_STATUSES,
            )

    def _vendor_totals(self) -> tuple[list[dict[str, Any]], dict[str, dict[str, float]]]:
        """(each vendor's invoice counts and dates, {vendor: {currency: approved spend}}): the invoices' part of
        ``vendor_summaries``, from the invoices' summary."""
        with self._conn() as conn:
            self._summary_fresh(conn)
            rows = fetch_rows(
                conn,
                """SELECT vendor_key, MAX(vendor_name) vendor_name, COUNT(*) invoices,
                              SUM(status = 'approved') approved, SUM(status = 'review') to_review,
                              SUM(CASE WHEN status = 'approved' AND COALESCE(NULLIF(currency, ''), 'CAD') = 'CAD'
                                       THEN grand_total ELSE 0 END) spend_cad,
                              MIN(invoice_date) first_invoice, MAX(invoice_date) last_invoice,
                              MIN(created_at) first_seen
                       FROM invoice_summary WHERE vendor_key != '' AND status != 'failed' GROUP BY vendor_key""",
            )
            spend: dict[str, dict[str, float]] = {}
            for r in fetch_rows(
                conn,
                """SELECT vendor_key, COALESCE(NULLIF(UPPER(TRIM(currency)), ''), 'CAD') currency,
                          SUM(grand_total) total
                   FROM invoice_summary WHERE vendor_key != '' AND status = 'approved' GROUP BY vendor_key, 2""",
            ):
                spend.setdefault(r["vendor_key"], {})[r["currency"]] = round(r["total"] or 0, 2)
        return rows, spend

    def has_other_vendors(self, key: str) -> bool:
        """Whether another vendor has an invoice that did not fail. ``vendor_key > ''`` leaves out what ``!= ''`` did
        (no vendor: NULL or ''), and seeks the vendor index, where ``!=`` read the invoices until it found one
        (B-3039)."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM invoices WHERE vendor_key > '' AND vendor_key != ? AND status != ? LIMIT 1",
                (key, FAILED),
            ).fetchone()
        return row is not None

    def vendor_summaries(self, settled: bool = False) -> list[dict[str, Any]]:
        """One row per vendor seen on an invoice: counts, spend and dates (read again once an invoice changed), AI
        accuracy and AP's settings. ``settled``: for the Vendors page, which only shows them, the counts, spend and
        dates up to ``VENDORS_SETTLE`` seconds (or ten times their work) behind a change (D-197), one answer for every
        process, on the company server worked out again by its background process (D-198); the vendor list's own
        fields are read afresh either way."""
        if settled and self.background_answers:
            totals, spend = self.shared_answer("vendor_totals", self._vendor_totals, version=TOTALS_FORMAT,
                                               decode=tuple, settle=VENDORS_SETTLE, again=[])  # fmt: skip
        else:  # (a laptop's, settled too, kept in the process: written nowhere, B-2048)
            totals, spend = self.summary_memo("vendor_totals", self._vendor_totals,
                                              settle=VENDORS_SETTLE if settled else 0.0)  # fmt: skip
        rows = [dict(r) for r in totals]
        lessons = self.summary_memo("vendor_lessons", self._vendor_lessons, topic="", changes="lessons")  # (D-162)
        with self._conn() as conn:  # of the vendor list, only these vendors' rows (not all the vendor master's)
            listed = (json.dumps([r["vendor_key"] for r in rows]),)
            masters = {r["vendor_key"]: dict(r) for r in conn.execute(
                f"SELECT * FROM vendors WHERE {_in_list('vendor_key')}", listed)}  # fmt: skip
        rates = self.fx_rates()
        for r in rows:
            # Per currency: dollars and euros do not add up, and a USD-only vendor did not spend 0.00 CAD.
            r["spend"] = dict(sorted(spend.get(r["vendor_key"], {}).items()))
            # In CAD at the Settings rates (for sorting; a currency without a rate counts at face value).
            r["spend_in_cad"] = round(sum(t * rates.get(c, 1.0) for c, t in r["spend"].items()), 2)
            fb = lessons.get(r["vendor_key"]) or {}
            r["lessons"] = fb.get("lessons", 0)
            r["accuracy"] = (fb["accepted"] / fb["lines"]) if fb.get("lines") else None
            master = masters.get(r["vendor_key"]) or {}
            r["status"] = master.get("status", "active")
            r["expected_gst"] = master.get("expected_gst", "")
            for field in ("qst_number", "pst_number", "province", "erp_hold"):  # erp_hold: JD Edwards' own hold
                r[field] = master.get(field) or ""
            r["notes"] = master.get("notes", "")
            for field in ("erp_id", "terms", "default_gl"):
                r[field] = master.get(field) or ""
            r["in_master"] = master.get("in_master") == 1
            r["added_here"] = master.get("in_master") == 2
            r["has_record"] = bool(master)  # in the vendor list, added here or set up by AP (on hold, notes)
        return sorted(rows, key=lambda r: -r["spend_in_cad"])

    def _vendor_lessons(self) -> dict[str, dict[str, Any]]:
        """{vendor: its lessons, the lines AP reviewed and those it confirmed}: ``vendor_summaries``' part of the
        coding memory, kept until a lesson changes (``changes/lessons``)."""
        with self._conn() as conn:
            return {
                r["vendor_key"]: dict(r)
                for r in conn.execute(
                    """SELECT vendor_key, COUNT(*) lessons, SUM(outcome NOT IN ('history', 'coded', 'bulk')) lines,
                              SUM(outcome = 'accepted') accepted FROM feedback GROUP BY vendor_key"""
                )
            }

    def vendor_name_checks(self, ids: list[int]) -> dict[int, str]:
        """{invoice id: how sure the capture is of its vendor name} ("verified", "likely", "check", "missing"), in
        one query; an invoice with no capture is left out (the review queue's "check" mark, B-471)."""
        if not ids:
            return {}
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT invoice_id, {capture_lookup('$.fields.vendor_name.status', 'name_status')} "
                f"FROM invoice_capture WHERE {_in_list('invoice_id')}",
                (json.dumps([int(i) for i in ids]),),
            ).fetchall()
        return {int(r[0]): str(r[1] or "") for r in rows}

    def vendor_gl_usage(self, key: str) -> list[dict[str, Any]]:
        """GL accounts reviewers used for this vendor's lines, most used first."""
        with self._conn() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    """SELECT final_gl gl_code, COUNT(*) lines, SUM(outcome = 'corrected') corrected FROM feedback
                       WHERE vendor_key = ? GROUP BY final_gl ORDER BY lines DESC""",
                    (key,),
                )
            ]

    @staticmethod
    def _merge_vendor_rows(conn: sqlite3.Connection, old: str, key: str) -> None:
        """The vendor list row under ``old`` folded into the one under ``key`` (the same vendor under today's rules),
        then removed: on hold if either is (a row left under a key no invoice gives any more would quietly lift the
        hold), both rows' notes kept, a field blank in one filled from the other."""
        kept = conn.execute("SELECT * FROM vendors WHERE vendor_key = ?", (key,)).fetchone()
        gone = conn.execute("SELECT * FROM vendors WHERE vendor_key = ?", (old,)).fetchone()
        if kept is None or gone is None:
            return
        values: dict[str, Any] = {}
        for column in kept.keys():
            if column in ("vendor_key", "updated_at"):
                continue
            a, b = kept[column], gone[column]
            if column == "status":
                values[column] = "on_hold" if "on_hold" in (a, b) else a
            elif column == "notes":
                values[column] = "; ".join(dict.fromkeys(n for n in (a, b) if n))
            elif column == "in_master":
                values[column] = max(a or 0, b or 0)
            else:
                values[column] = a if a not in (None, "") else b
        assignments = ", ".join(f"{column} = ?" for column in values)
        conn.execute(f"UPDATE vendors SET {assignments}, updated_at = ? WHERE vendor_key = ?",
                     (*values.values(), _now(), key))  # fmt: skip
        conn.execute("DELETE FROM vendors WHERE vendor_key = ?", (old,))
        from .accounts import count_masters_change

        count_masters_change(conn)
