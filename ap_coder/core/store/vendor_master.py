"""The vendor master as the ERP gives it: its import (``import_vendor_master``, a file's rows or a page of the JD
Edwards sync), what its rows say (JD Edwards' hold payment codes, ``hold_code``; a name marked as retired,
``name_marker``; a person listed "LAST, FIRST M.", ``person_name``), the vendor a name is when none is kept under it
as written (``_vendor_named_otherwise``, for ``find_vendor``), and what the rest reads of the master: its vendors,
their ERP IDs (``vendor_ids``), the one a GST/HST number belongs to; and JD Edwards' vendor information list, the
second supplier export, kept by supplier number beside the vendors (``import_vendor_info``, ``vendor_info``, D-219).
The vendor list itself (a vendor's own row, its invoices, the Vendors page) is ``vendors``, which keeps every name of
this part importable from there too."""

from __future__ import annotations

import bisect
import json
import re
from typing import Any

from ..chart import markers as _markers  # (how a skip word is found in a name: the chart's, for both, D-209)
from ..keys import BUSINESS_NUMBER, norm_tax_number, other_tax_account, same_tax_number
from ..memory import _LEGAL_SUFFIXES, _normalise, vendor_key
from ._base import _clean_code, _in_list, _now
from .dialect import ROWID, like
from .summary import fetch_rows

# JD Edwards' hold payment codes that put a supplier on hold (a setting; the Vendors page's import shows it). "N", its
# usual value, and blank never do (B-2081). "Y" and "1" hold payments and stop new vouchers, "2" holds payments only;
# another code a company uses ("0") holds once it is listed.
HOLD_CODES_SETTING = "jde_hold_codes"
HOLD_CODES = "Y, 1, 2"
NEVER_HOLD = ("", "N")
# JD Edwards' "2": the supplier's payments are held, its vouchers still entered. AP Coder codes and keys vouchers and
# pays nothing, so the invoice goes on with a warning (VENDOR_PAYMENTS_HELD), not held as one of ``Y`` or ``1`` is
# (B-2157).
PAYMENTS_ONLY = ("2",)
# The search types of JD Edwards' address book (UDC 01/ST) a company gives its retired suppliers, each held (D-352): a
# setting, none by default (each company has its own codes).
RETIRED_TYPES_SETTING = "jde_retired_search_types"
# JD Edwards' subledger inactive code I (F0101's SBLI) stops the number being used as a G/L subledger, not its
# payments: a supplier at I is held only for a company that uses the code so, this setting on ("1"; off by default).
SUBLEDGER_HOLD_SETTING = "jde_hold_subledger_inactive"
INACTIVE = "inactive"  # the note of a supplier held for it: MARKED.format(INACTIVE)
# The search types (UDC 01/ST) never taken as suppliers beside the employees' E, which never is (D-349): a setting,
# X (JD Edwards' ex-employees) until the company lists its own, or none.
NEVER_TYPES_SETTING = "jde_never_search_types"
NEVER_TAKEN = ("X",)
# Where a list was loaded, kept in its event (``vendors_imported``): JD Edwards files' card 3 (the other pages: none).
JDE_FILES = "jde_files"
# What JD Edwards' vendor information list says of a supplier, kept by its number (``vendor_info``, D-219).
INFO_COLUMNS = ("tax_id", "tax_id_norm", "currency", "terms", "address1", "address2", "address3", "address4", "city",
                "state", "country", "postal_code", "email", "business_unit", "business_unit_name",
                "tax_area", "search_type", "gl_class", "pay_instrument", "subledger_inactive", "tax_code")  # fmt: skip
# The companies of the group among the suppliers (D-353): JD Edwards' supplier master marks one by its G/L offset
# class (F0401's APC) or its search type (UDC 01/ST), each company's own codes: settings, none by default.
INTERCOMPANY_TYPES_SETTING = "jde_intercompany_search_types"
INTERCOMPANY_CLASSES_SETTING = "jde_intercompany_classes"


def stops_vouchers(code: Any) -> bool:
    """Whether a hold payment code a vendor keeps (``vendors.erp_hold``) stops the vendor's invoices and vouchers:
    any but blank and the codes that hold payments only."""
    return bool(code) and str(code).strip().upper() not in PAYMENTS_ONLY


def other_holds(rows: list[dict[str, Any]], holding: list[str]) -> dict[str, int]:
    """{a hold payment code of an import's rows that is neither "N", blank nor one that holds: how many suppliers
    have it}: what the import says it did not treat as a hold (B-2159)."""
    counted: dict[str, int] = {}
    for row in rows:
        code = str(row.get("hold") or "").strip().upper()
        if code not in NEVER_HOLD and not hold_code(code, holding):
            counted[code] = counted.get(code, 0) + 1
    return counted


def holds_as_listed(conn: Any, holding: list[str]) -> None:
    """A hold payment code a vendor keeps that the list does not name (any more) is no hold: blanked on every vendor,
    whichever of them an import or a sync lists (B-2158)."""
    codes = sorted({code.upper() for code in holding} - set(NEVER_HOLD))
    conn.execute(f"UPDATE vendors SET erp_hold = '' WHERE erp_hold != '' AND NOT {_in_list('UPPER(TRIM(erp_hold))')}",
                 (json.dumps(codes),))  # fmt: skip


def listed(text: Any) -> list[str]:
    """A setting's list as its items, in the order written: "Y, 1, 2" is ["Y", "1", "2"]."""
    return [item.strip() for item in str(text or "").split(",") if item.strip()]


def hold_code(code: Any, holding: list[str]) -> str:
    """JD Edwards' hold payment code as a vendor keeps it (``vendors.erp_hold``): the code when it is one of
    ``holding`` (``Store.hold_codes``), "" when it is not a hold ("N", blank, a code not listed). The one place that
    says what a code means: whatever reads ``erp_hold`` reads a hold (B-2081)."""
    code = str(code or "").strip().upper()
    return code if code not in NEVER_HOLD and code in {c.upper() for c in holding} else ""


# A supplier whose name the ERP marks as retired (the words: the setting ``skip_words``, ``Store.skip_words``, whose
# default is ``vendors.SKIP_WORDS``; STAR in the list: a star before or after the name marks one too).
STAR = "*"
MARKED = "marked {} in the supplier master"  # the note of a vendor on hold for its marker (B-2083)
MARKED_LIKE = MARKED.format("%")
_WAS_MARKED = like("vendors.notes")  # (with MARKED_LIKE) a vendor whose note is a marker's: on hold for it


def name_marker(name: Any, words: list[str]) -> tuple[str, str]:
    """(the name without it, the marker) of a name the ERP marks as retired: one of ``words`` (``Store.skip_words``)
    in any case and spacing ("NORTHERN PAPER CO  DO NOT USE", "DNU - Old Print Shop"), or, with STAR among them, a
    star before or after the name ("*LAKESIDE CATERING"); the name as it is and "" for any other. The marker is not
    part of the vendor's key: the supplier is found by its real name, and stopped (B-2083)."""
    text = str(name or "")
    for said, pattern in _markers(words):
        found = pattern.search(text)
        if found:
            return f"{text[: found.start()]} {text[found.end() :]}".strip(), said
    plain = text.strip()
    if STAR in words and (plain.startswith(STAR) or plain.endswith(STAR)):
        return plain.strip("* "), STAR
    return text, ""


# Words no person's name has: a name with one of them is a company's, however it is written.
_COMPANY_WORDS = _LEGAL_SUFFIXES | {
    "of", "the", "for", "group", "groupe", "service", "services", "associates", "associes", "partners", "holdings",
    "enterprises", "entreprises", "city", "ville", "town", "university", "club", "association", "foundation",
}  # fmt: skip
_NOT_IN_A_NAME = re.compile(r"[\d&/@+#]")
Person = tuple[tuple[str, ...], str, tuple[str, ...]]  # (the surname's words, the first name, middle names or initials)


def person_name(name: Any) -> Person | None:
    """A person's name written as an ERP lists people, "LAST, FIRST M." ("DOE, JANE Q." is (("doe",), "jane",
    ("q",))); None for any other name. Only a name with exactly one comma, no digit and no company word is read so:
    "Smith, Brown & Co" and "Toronto, City of" are companies."""
    text = str(name or "")
    if text.count(",") != 1 or _NOT_IN_A_NAME.search(text):
        return None
    last, given = (tuple(_normalise(part).split()) for part in text.split(","))
    if not (1 <= len(last) <= 3 and 1 <= len(given) <= 3) or _COMPANY_WORDS & {*last, *given}:
        return None
    return last, given[0], given[1:]


def _plain_words(name: Any) -> tuple[str, ...]:
    """The words of a name written in the usual order ("Jane Q. Doe") when it could be a person's: 2 to 6 words, no
    comma, digit or company word; () otherwise."""
    text = str(name or "")
    words = tuple(_normalise(text).split())
    if "," in text or _NOT_IN_A_NAME.search(text) or not 2 <= len(words) <= 6 or _COMPANY_WORDS & set(words):
        return ()
    return words


def _same_middles(a: tuple[str, ...], b: tuple[str, ...], exactly: bool = False) -> bool:
    """Whether two people's middle names can be one person's: either gives none ("Jane Doe" for "DOE, JANE Q."), or
    each is the other's or its initial ("q" for "quinn"). "Q." and "R." are two people. ``exactly``: as many, too."""
    if not a or not b:
        return not exactly or a == b
    return len(a) == len(b) and all(x.startswith(y) or y.startswith(x) for x, y in zip(a, b, strict=True))


def same_person(person: Person, other: Any, exactly: bool = False) -> bool:
    """Whether ``other`` (a name as printed or as a vendor's, in either order) names ``person``: the same surname and
    first name, and middle names that can be the same (``_same_middles``). A different first name is another person,
    whatever the surname."""
    last, first, middles = person
    theirs = person_name(other)
    if theirs:
        return theirs[:2] == (last, first) and _same_middles(theirs[2], middles, exactly)
    words = _plain_words(other)
    cut = len(words) - len(last)
    return cut >= 1 and words[0] == first and words[cut:] == last and _same_middles(words[1:cut], middles, exactly)


def _distinct(first: dict[str, Any], row: dict[str, Any]) -> bool:
    """Whether two vendor master rows whose names read the same are two suppliers: each has an ERP ID of its own. The
    supplier's number is the identity whenever the list gives numbers (B-2161: before, each also needed its own
    GST/HST number, B-930, which JD Edwards' list does not give). A list with no numbers cannot tell them apart: the
    same supplier set up twice, merged, as before."""
    a, b = str(first.get("erp_id") or "").strip(), str(row.get("erp_id") or "").strip()
    return bool(a and b) and a != b


def same_number(a: Any, b: Any) -> bool:
    """Whether two supplier numbers are the same, leading zeros and spaces aside ("0410002" and 410002)."""
    a, b = str(a or "").strip().lstrip("0"), str(b or "").strip().lstrip("0")
    return bool(a) and a == b


def erp_stopped(vendor: dict[str, Any]) -> bool:
    """Whether the ERP itself stops a vendor of the list: its name was marked as retired (its note is the marker's),
    or its hold payment code stops vouchers. AP's own hold is not the ERP's: such a vendor is still one in use."""
    return bool(re.fullmatch(MARKED.format(".+"), vendor.get("notes") or "")) or stops_vouchers(vendor.get("erp_hold"))


def sharing(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The vendors in use that share one name, each under a supplier number of its own, among the vendors of that
    name (the one under the name's key and its "#<ERP ID>" ones), by number; [] when the name is one supplier's. The
    number is the identity: the name alone does not say which of them an invoice is from (B-2161)."""
    live = {str(r["erp_id"]).strip(): r for r in rows if str(r.get("erp_id") or "").strip() and not erp_stopped(r)}
    return [live[number] for number in sorted(live)] if len(live) > 1 else []


def with_number(vendor: dict[str, Any]) -> str:
    """A vendor's name with its supplier number, as the review screen offers one of several by a name and as an
    invoice keeps the pick: "LAKESIDE CATERING LTD #2004"."""
    return f"{vendor['display_name']} #{str(vendor['erp_id']).strip()}"


_NUMBERED = re.compile(r"\s*(.*?\S)\s*#\s*(\d{1,12})\s*")


def without_number(name: str) -> str:
    """A vendor's name without the supplier number one of several suppliers of a name is picked with (``with_number``:
    "LAKESIDE CATERING LTD #2004" is "LAKESIDE CATERING LTD"); any other name as it is. What a supplier's name is
    compared with the company's own names by (B-2794)."""
    numbered = _NUMBERED.fullmatch(name)
    return numbered.group(1) if numbered else name


def named_otherwise(name: str, words: list[str], like: Any) -> dict[str, Any] | None:
    """The vendor of a name no vendor is kept under as it is written: the ONE rule the checks (``find_vendor``) and
    the exports' supplier number (``VendorIds.number_of``) both follow (B-2162). ``like(key, more)``: the vendors
    under a key and its "#<ERP ID>" ones (``more``: every key starting with it as a word), each with its
    ``vendor_key``, ``display_name`` and ``erp_id``.

    * A name with a supplier number ("LAKESIDE CATERING LTD #2004", a pick among the suppliers of one name) is the
      vendor of that name holding that number (B-2161).
    * A name with a retired supplier's marker (picked as the master shows it: "NORTHERN PAPER CO  DO NOT USE") is the
      supplier kept under the name without it, the one shown under that very name first (B-2083).
    * A person's name is the one vendor that person is, written the other way round or without a middle initial:
      "Jane Q. Doe" and "Jane Doe" for "DOE, JANE Q.", "Doe, Jane Q." for "Jane Q. Doe" (``same_person``); none when
      two vendors could be, and never a company's name for a person's or the reverse."""
    numbered = _NUMBERED.fullmatch(name)
    if numbered and (key := vendor_key(name_marker(numbered.group(1), words)[0])):
        return next((r for r in like(key, False) if same_number(r["erp_id"], numbered.group(2))), None)
    plain, marker = name_marker(name, words)
    if marker and (key := vendor_key(plain)):
        rows = like(key, False)
        shown = [r for r in rows if vendor_key(r["display_name"]) == vendor_key(name)]
        if found := (shown or [r for r in rows if r["vendor_key"] == key]):
            return found[0]
    asked = person_name(plain)
    if asked:  # "DOE, JANE Q.": the vendors "LAST, FIRST …" and the ones starting with the first name
        starts = [" ".join((*asked[0], asked[1])), asked[1]]
    else:  # "Jane Q. Doe": the vendors "LAST, FIRST …", for each way its last words can be the surname
        given = _plain_words(plain)
        starts = [" ".join((*given[cut:], given[0])) for cut in range(max(1, len(given) - 3), len(given))]

    def fits(row: dict[str, Any], exactly: bool = False) -> bool:
        theirs = name_marker(row["display_name"], words)[0]
        if asked:
            return same_person(asked, theirs, exactly)
        person = person_name(theirs)
        return person is not None and same_person(person, plain, exactly)

    rows = [row for start in starts for row in like(start, True) if fits(row)]
    found = list({row["vendor_key"]: row for row in rows}.values())
    if len(found) > 1:  # "DOE, JANE" and "DOE, JANE Q." for "Jane Doe": the one written with as much
        found = [row for row in found if fits(row, exactly=True)]
    return found[0] if len(found) == 1 else None


class VendorIds(dict):  # type: ignore[type-arg]
    """``Store.vendor_ids()``: {vendor key: ERP ID}, and the "gst:" keys, as a plain dict gave them; and the supplier
    number of a name with no key of its own (``number_of``), by the rule the checks find its vendor by
    (``named_otherwise``), from every vendor of the list as it was read."""

    def __init__(self, ids: dict[str, str], vendors: list[dict[str, Any]], words: list[str]) -> None:
        super().__init__(ids)
        self._vendors = {v["vendor_key"]: v for v in vendors}
        self._keys = sorted(self._vendors)
        self._words = words

    def _like(self, key: str, more: bool) -> list[dict[str, Any]]:
        first, last = (f"{key} ", f"{key}!") if more else (f"{key} #", f"{key} $")
        found = [self._vendors[key]] if key in self._vendors else []
        at = bisect.bisect_left(self._keys, first)
        while at < len(self._keys) and self._keys[at] < last:
            found.append(self._vendors[self._keys[at]])
            at += 1
        return found

    def number_of(self, name: Any) -> str:
        """The supplier number of the vendor a name is by ``named_otherwise``; "" when it is no vendor's."""
        found = named_otherwise(str(name or ""), self._words, self._like)
        return str((found or {}).get("erp_id") or "").strip()


def _master_rows_as_kept(rows: list[dict[str, Any]], holding: list[str], words: list[str], retired: list[str],
                        subledger: bool = False) -> list[dict[str, Any]]:  # fmt: skip
    """Each row of a vendor master import (a copy) as it is kept: ``key``, its name's key without a retired supplier's
    marker; ``marked``, the note of a marked one, which is on hold (B-2083), or of one JD Edwards has as inactive (a
    search type of ``retired``: D-352; with ``subledger``, its ``inactive`` subledger code too); ``unsaid``, a row
    whose file has no column to say it is active (``search_type`` None while the company lists ``retired`` ones, or
    with ``subledger`` ``inactive`` None), which leaves a vendor held as inactive so (B-3098); ``hold``, JD Edwards'
    hold payment code when it is one that holds (B-2082)."""
    kept = []
    for row in rows:
        plain, marker = name_marker(row["vendor_name"], words)
        code, kind = row.get("inactive"), row.get("search_type")
        inactive = not marker and ((subledger and bool(code)) or (kind is not None and str(kind).upper() in retired))
        unsaid = not marker and not inactive and ((subledger and code is None) or (bool(retired) and kind is None))
        row = {**row, "key": vendor_key(plain) or vendor_key(row["vendor_name"]), "unsaid": unsaid,
               "marked": MARKED.format(marker or INACTIVE) if marker or inactive else ""}  # fmt: skip
        if marker or inactive:
            row["status"], row["status_given"] = "on_hold", True
        if row.get("hold") is not None:
            row["hold"] = hold_code(row["hold"], holding)
        kept.append(row)
    return kept


def _clear_dropped(conn: Any, key: str, dropped: set[str]) -> None:
    """Clear the tax numbers of the vendor ``key`` whose digits are those of a number its load dropped as a person's
    (``dropped``): one an earlier build kept (D-346). A different number, learned from an invoice, stays."""
    sql = "SELECT expected_gst, qst_number, pst_number FROM vendors WHERE vendor_key = ?"
    row = conn.execute(sql, (key,)).fetchone()
    for column in ("expected_gst", "qst_number", "pst_number"):
        if row and re.sub(r"\D", "", row[column] or "") in dropped:
            conn.execute(f"UPDATE vendors SET {column} = '' WHERE vendor_key = ?", (key,))


def _as_written(key: str, row: dict[str, Any], existing: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """(the note, the status) a vendor of an import is written with: its marker's note and its own status; and for
    a number split off a vendor AP has on hold (a new "<key> #<ERP ID>" whose name's vendor is held, by AP's own
    hold: not the ERP's), that vendor's note and hold, which AP put on the name (B-2161)."""
    marked, status = row.get("marked") or "", row.get("status") or "active"
    first = existing.get(key.partition(" #")[0]) if " #" in key and key not in existing else None
    if first and first["status"] == "on_hold" and not marked and not erp_stopped(first):
        return first["notes"] or "", "on_hold"
    return marked, status


def _stopped(row: dict[str, Any]) -> bool:
    """Whether the ERP itself stops this supplier of an import: marked as retired, or its hold payment code holds."""
    return bool(row.get("marked") or row.get("hold"))


def _kept_stops(rows: list[dict[str, Any]], known: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows of an import by ERP ID whose file can't say their supplier is in use (no hold column; ``unsaid``) that
    take the stop their number's vendor was kept with (its hold payment code; held as inactive): such a list never
    says a supplier the ERP stopped is in use, so it never takes the name for it, whatever its row order (B-3098,
    B-3254). Each is changed in place."""
    kept = {str(v.get("erp_id") or "").strip(): v for v in known.values()}
    filled = []
    for row in rows:
        vendor = kept.get(str(row.get("erp_id") or "").strip())
        if not vendor:
            continue
        if row.get("hold") is None and vendor.get("hold"):
            row["hold"] = vendor["hold"]
            filled.append(row)
        elif row.get("unsaid") and not row["marked"] and vendor.get("marked") == MARKED.format(INACTIVE):
            row.update(marked=vendor["marked"], status="on_hold", status_given=True)
            filled.append(row)
    return filled


def _retired_twin(first: dict[str, Any], row: dict[str, Any]) -> bool:
    """Whether ``row`` is a supplier the ERP stops (``_stopped``) by the name of one in use (``first``), under an ERP
    ID of its own: two vendors, the stopped one the second, never merged into the one in use, which would be held for
    it (B-2083)."""
    ident = str(row.get("erp_id") or "").strip()
    return bool(_stopped(row) and not _stopped(first) and ident and ident != str(first.get("erp_id") or "").strip())


class VendorMasterMixin:
    # --- The vendor master's import -----------------------------------------------------------------------

    def import_vendor_master(
        self, rows: list[dict[str, Any]], actor: str | None = None, only_new: bool = False, by_erp_id: bool = False,
        log: bool = True, where: str = "",
    ) -> dict[str, Any]:  # fmt: skip
        """Import the ERP's vendor list (``vendors.master_rows`` output). Each vendor is matched by name;
        what the file gives (ERP ID, GST/HST #, terms, default GL, status) replaces what was there; what
        it has no column for is kept.
        Rows whose names normalise to the same vendor are merged (on hold if any of them is) and reported
        in ``duplicates``: often the same supplier set up twice in the ERP. With ``only_new``, vendors
        already in the list are left alone (``inserted`` lists the new ones). ``by_erp_id`` (the JD Edwards sync,
        which brings the list a page or a night's changes at a time, D-181): the vendors already there count as rows
        before these, so a row goes to the vendor of its name holding its ERP ID ("Acme", or "Acme #4002" the second
        of two, B-930) and another ERP ID's row of that name is merged into that vendor or is the second vendor, as
        in one file. ``log``: the import's event (the sync logs one for all its pages); ``where``: the page it was
        loaded on, kept in the event (``JDE_FILES``), so Vendors says where its vendors came from (B-2476).
        A supplier whose name the ERP marks as retired ("… DO NOT USE", ``name_marker``) is kept under its name
        without the marker, on hold, with a note that says so; when the list has a supplier of that name in use too,
        that one is the vendor of the name and the retired one is kept under its ERP ID (B-2083).
        The supplier's number is the identity when the list gives numbers (B-2161): two rows of one name with two
        ERP IDs are two vendors, the first under the name's key, the others under "<key> #<ERP ID>"; ``shared``
        lists the names several numbers in use go by, each "<ERP ID> <name>". A vendor already there under the
        name keeps its key and everything AP set on it; a number split off a vendor AP holds is held with it."""
        added = updated = 0
        now = _now()
        holding = self.hold_codes()
        merged, names = self._master_rows_merged(rows, by_erp_id)
        duplicates = [n for n in names.values() if len(n) > 1]
        inserted: list[str] = []
        with self._conn() as conn:
            existing = {r["vendor_key"]: dict(r) for r in conn.execute("SELECT vendor_key, status, notes, erp_id "
                                                                      "FROM vendors")}  # fmt: skip
            before = dict(existing)  # the vendors there before this import
            for key, row in merged.items():
                if only_new and key in existing:
                    continue
                marked, status = _as_written(key, row, before)
                given = bool(row.get("status_given"))
                was = before.get(key) or {}
                ident, held_id = (str(v.get("erp_id") or "").strip() for v in (row, was))
                moved = bool(ident and held_id and ident != held_id)  # (the name taken by another number)
                if not marked and row.get("unsaid") and was.get("notes") == MARKED.format(INACTIVE) and not moved:
                    # held as inactive, by a file that said so: one that can't say it is active leaves it (B-3098)
                    marked, status, given = was["notes"], "on_hold" if status == "on_hold" else was["status"], True
                # A marked supplier shows the master's name, on hold with its note (AP's own note is kept); one no
                # longer marked there (its note is still the marker's) is active again under the master's name.
                conn.execute(
                    f"""INSERT INTO vendors (vendor_key, display_name, status, expected_gst, notes, updated_at, erp_id,
                       terms, default_gl, in_master, qst_number, pst_number, province, erp_hold)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                       ON CONFLICT(vendor_key) DO UPDATE SET
                       display_name = CASE WHEN excluded.notes != '' OR {_WAS_MARKED}
                                      THEN excluded.display_name ELSE vendors.display_name END,
                       notes = CASE WHEN excluded.notes != '' AND vendors.notes = '' THEN excluded.notes
                               WHEN excluded.notes = '' AND {_WAS_MARKED} THEN '' ELSE vendors.notes END,
                       erp_hold = CASE WHEN ? THEN excluded.erp_hold ELSE vendors.erp_hold END,
                       qst_number = CASE WHEN excluded.qst_number != '' THEN excluded.qst_number
                                    ELSE vendors.qst_number END,
                       pst_number = CASE WHEN excluded.pst_number != '' THEN excluded.pst_number
                                    ELSE vendors.pst_number END,
                       province = CASE WHEN excluded.province != '' THEN excluded.province ELSE vendors.province END,
                       erp_id = CASE WHEN ? THEN excluded.erp_id ELSE vendors.erp_id END,
                       terms = CASE WHEN ? THEN excluded.terms ELSE vendors.terms END,
                       default_gl = CASE WHEN ? THEN excluded.default_gl ELSE vendors.default_gl END,
                       in_master = 1, updated_at = excluded.updated_at,
                       expected_gst = CASE WHEN excluded.expected_gst != '' THEN excluded.expected_gst
                                      ELSE vendors.expected_gst END,
                       status = CASE WHEN ? THEN excluded.status WHEN {_WAS_MARKED} THEN 'active'
                                ELSE vendors.status END""",
                    (key, row["vendor_name"], status, row.get("gst") or "", marked, now,
                     row.get("erp_id") or "", row.get("terms") or "", _clean_code(row.get("default_gl")),
                     row.get("qst") or "", row.get("pst") or "", row.get("province") or "", row.get("hold") or "",
                     MARKED_LIKE, MARKED_LIKE,
                     *(row.get(f) is not None for f in ("hold", "erp_id", "terms", "default_gl")),
                     given, MARKED_LIKE),
                )  # fmt: skip
                if dropped := set(str(row.get("dropped") or "").split()):
                    _clear_dropped(conn, key, dropped)
                if (folds := row.get("folds")) and folds != key and folds in existing:
                    # the number taking the name was kept under "<key> #<ERP ID>": one vendor now, the ERP's stop
                    # it was kept with gone (this import has it in use), AP's own hold and notes kept (B-3221)
                    conn.execute(f"UPDATE vendors SET erp_hold = '', status = CASE WHEN {_WAS_MARKED} THEN 'active' "
                                 f"ELSE status END, notes = CASE WHEN {_WAS_MARKED} THEN '' ELSE notes END "
                                 "WHERE vendor_key = ?", (MARKED_LIKE, MARKED_LIKE, folds))  # fmt: skip
                    self._merge_vendor_rows(conn, existing.pop(folds)["vendor_key"], key)
                if key in existing:
                    updated += 1
                else:
                    added += 1
                    inserted.append(key)
                    existing[key] = {"vendor_key": key, "status": status, "notes": marked, "erp_id": row.get("erp_id")}
                # the same supplier as an earlier version kept it, active, under a key with the marker in it: folded
                # into this one, its note kept, so the name as the master shows it is stopped too (B-2163)
                old = existing.get(vendor_key(row["vendor_name"])) if row.get("marked") else None
                if old and old["vendor_key"] != key and str(old["erp_id"] or "") in ("", str(row.get("erp_id") or "")):
                    self._merge_vendor_rows(conn, existing.pop(old["vendor_key"])["vendor_key"], key)
            holds_as_listed(conn, holding)
            if log:
                self._log(conn, "vendors_imported", actor=actor, detail={
                    "added": added, "updated": updated, "duplicates": len(duplicates),
                    **({"where": where} if where else {}),
                })  # fmt: skip
        bases = sorted({key.partition(" #")[0] for key in merged if " #" in key})
        shared = [[f"{v['erp_id']} {v['display_name']}" for v in found] for base in bases
                  if (found := sharing(self._vendors_like(base)))]  # fmt: skip
        return {"added": added, "updated": updated, "duplicates": duplicates, "inserted": inserted,
                "other_holds": other_holds(rows, holding), "shared": shared}  # fmt: skip

    def _master_rows_merged(
        self, rows: list[dict[str, Any]], by_erp_id: bool
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
        """({the key each vendor of an import is kept under: its row, the rows of one vendor merged}, {key: the names
        merged under it}): ``import_vendor_master``'s rules, before anything is written."""
        merged: dict[str, dict[str, Any]] = {}
        names: dict[str, list[str]] = {}
        words = self.supplier_markers()
        rows = _master_rows_as_kept(rows, self.hold_codes(), words, self.retired_search_types(),
                                    self.holds_subledger_inactive())  # fmt: skip
        known = self._master_rows_named(rows, words) if by_erp_id else {}
        if known and (filled := _kept_stops(rows, known)):
            known.update(self._master_rows_named(filled, words))  # (the other numbers of their names too)
        # the suppliers in use first: of two by one name, the one the ERP does not stop is the vendor of the name
        # (B-2083)
        rows.sort(key=_stopped)
        # whether the ERP stops each supplier number of this import: it decides over what a vendor there was kept
        # with, so a supplier stopped since it was first loaded gives up the name (B-3221)
        live: dict[str, bool] = {}
        for row in rows:
            if ident := str(row.get("erp_id") or "").strip():
                live[ident] = live.get(ident, False) or _stopped(row)
        for row in rows:
            key = row["key"]
            if not key:
                continue
            if known and key not in merged:
                key = self._earlier_row(key, row, known, merged, names, live)
            first = merged.get(key)
            if first is not None and (_distinct(first, row) or _retired_twin(first, row)):
                # Two suppliers whose names read the same, each with its own ERP ID: two vendors, the second kept
                # under its ERP ID, not merged into the first (B-930, B-2161). So is a retired supplier by the name
                # of one in use (B-2083).
                key = f"{key} #{row['erp_id'].strip()}"
                if key not in merged:
                    merged[key] = dict(row)
                    continue
            names.setdefault(key, []).append(row["vendor_name"])
            if key in merged:
                first = merged[key]
                if first.get("kept") and same_number(first.get("erp_id"), row.get("erp_id")):
                    del first["kept"]
                    # the file's own row of a number put in first as kept (``_earlier_row``): its hold column says
                    # the hold, and it is one supplier, as when its row comes first (B-3275)
                    names[key] = [row["vendor_name"]]
                    first["hold"] = first.get("hold") if row.get("hold") is None else row["hold"]
                if row.get("status") == "on_hold":
                    first["status"], first["status_given"] = "on_hold", True
                for field in ("erp_id", "gst", "terms", "default_gl", "qst", "pst", "province", "hold", "marked"):
                    first[field] = first.get(field) or row.get(field) or first.get(field)
                first["dropped"] = " ".join(filter(None, (first.get("dropped"), row.get("dropped"))))
                first["unsaid"] = first.get("unsaid") and row.get("unsaid")  # (one row that says it decides)
            else:
                merged[key] = dict(row)
        return merged, names

    def _master_rows_named(self, rows: list[dict[str, Any]], words: list[str]) -> dict[str, dict[str, Any]]:
        """The vendors already there under these rows' names, or a second one's ("<name> #<ERP ID>"), as rows of the
        import (``_master_rows_as_kept``'s), by key; each with the hold payment code it keeps and the note of one
        marked, so one the ERP stops gives the name to a row in use of a later part of the list (B-2083)."""
        keys, stopped = set(), set()
        for row in rows:
            if key := row["key"]:
                keys |= {key, f"{key} #{str(row.get('erp_id') or '').strip()}"}
                if _stopped(row):
                    stopped.add(key)
        columns = ("SELECT vendor_key, display_name, erp_id, expected_gst, terms, default_gl, qst_number, pst_number, "
                   "province, erp_hold, notes FROM vendors WHERE ")  # fmt: skip
        with self._conn() as conn:
            found = fetch_rows(conn, columns + _in_list("vendor_key"), (json.dumps(sorted(keys)),))
            # a stopped row's name: every number kept under it, one of which may be in use (B-3221)
            for key in sorted(stopped):
                found += fetch_rows(conn, columns + "vendor_key >= ? AND vendor_key < ?", (f"{key} #", f"{key} $"))
            found = list({r["vendor_key"]: r for r in found}.values())
        there = [{"vendor_name": r["display_name"], "erp_id": r["erp_id"], "gst": r["expected_gst"],
                  "terms": r["terms"], "default_gl": r["default_gl"], "qst": r["qst_number"],
                  "pst": r["pst_number"], "province": r["province"]} for r in found]  # fmt: skip
        named = {}
        for r, row in zip(found, _master_rows_as_kept(there, [], words, []), strict=True):
            if r["erp_hold"]:
                row["hold"] = r["erp_hold"]
            if not row["marked"] and re.fullmatch(MARKED.format(".+"), r["notes"] or ""):
                row["marked"] = r["notes"]
            named[r["vendor_key"]] = row
        return named

    @staticmethod
    def _earlier_row(key: str, row: dict[str, Any], known: dict[str, dict[str, Any]],
                     merged: dict[str, dict[str, Any]], names: dict[str, list[str]],
                     live: dict[str, bool]) -> str:  # fmt: skip
        """``by_erp_id``: the key of the vendor already there that ``row`` is (its name's, holding its ERP ID, or the
        second one's of its name), else ``key``; a vendor there of that name with another ERP ID is put in ``merged``
        as an earlier row (its own values kept when the row is merged into it). Of two suppliers by one name, the one
        the ERP does not stop is the vendor of the name, whatever was loaded before (B-2083, B-3180, B-3221): one there
        the ERP stops (marked, or held by its hold payment code; ``live``, this import's word on each number, else as
        it was kept) gives the name to a row in use and is put under its own ERP ID, taking its hold with it (B-3202);
        and a row that stops the vendor of the name gives the name to a number in use kept under "<key> #<ERP ID>".
        The vendor under the name keeps its key, so what AP learned under the name stays with it; the number taking
        the name has its own "<key> #<ERP ID>" row folded in (``folds``), so no number is kept twice."""
        erp_id = str(row.get("erp_id") or "").strip()
        twin = f"{key} #{erp_id}"
        there = known.get(key)
        theirs = str((there or {}).get("erp_id") or "").strip()

        def stops(vendor: dict[str, Any]) -> bool:
            ident = str(vendor.get("erp_id") or "").strip()
            return live[ident] if ident in live else _stopped(vendor)

        if there and erp_id and theirs == erp_id:
            if _stopped(row):  # stopped now: a number of the name in use takes it
                for other, vendor in known.items():
                    ident = str(vendor.get("erp_id") or "").strip()
                    if other.startswith(f"{key} #") and ident and ident != erp_id and not stops(vendor):
                        merged[key] = {**vendor, "hold": vendor.get("hold") or "", "folds": other, "kept": True}
                        names[key] = [vendor["vendor_name"]]
                        return twin
            return key
        if there and theirs and erp_id:
            if not _stopped(row) and stops(there):
                merged[f"{key} #{theirs}"] = {**there, "kept": True}
                if row.get("hold") is None:  # (a list with no hold column: the held one's hold goes with it)
                    row["hold"] = ""
                if twin in known:
                    row["folds"] = twin
                return key
            if str((known.get(twin) or {}).get("erp_id") or "").strip() == erp_id:
                return twin
            merged[key] = {**there, "kept": True}
            names[key] = [there["vendor_name"]]
        elif erp_id and str((known.get(twin) or {}).get("erp_id") or "").strip() == erp_id:
            return twin
        return key

    # --- JD Edwards' vendor information list (D-219) --------------------------------------------------------

    def import_vendor_info(self, rows: list[dict[str, Any]], info: list[dict[str, Any]],
                           actor: str | None = None) -> dict[str, Any]:  # fmt: skip
        """Load JD Edwards' vendor information list: ``rows``, its suppliers as the vendor master's import takes
        them (``coding/vendor_info.master_rows``), each going to the vendor of its name holding its number
        (``by_erp_id``), which keeps its hold code, its status and everything AP set on it; and ``info``, what the
        list says of each supplier, kept by supplier number (``INFO_COLUMNS``): each column its rows carry (the
        columns its file has, ``vendor_info.rows_of``) replaces the older list's, and one they don't keeps what an
        earlier list gave, so a supplier file without the address never blanks the other's (B-3081). All kept, or
        none. Returns what ``import_vendor_master`` does."""
        now = _now()
        given = [c for c in INFO_COLUMNS if info and c in info[0]]
        columns = ", ".join(("erp_id", *given, "updated_at"))
        marks = ", ".join("?" * (len(given) + 2))  # (at most INFO_COLUMNS and two: a row's columns, not a list of ids)
        newer = ", ".join(f"{c} = excluded.{c}" for c in (*given, "updated_at"))
        upsert = (f"INSERT INTO vendor_info ({columns}) VALUES ({marks}) "
                  f"ON CONFLICT(erp_id) DO UPDATE SET {newer}")  # fmt: skip
        with self.transaction():
            result = self.import_vendor_master(rows, actor=actor, by_erp_id=True, log=False)
            with self._conn() as conn:
                conn.executemany(upsert, [(str(r["erp_id"]).strip(), *(str(r.get(c) or "") for c in given), now)
                                          for r in info])  # fmt: skip
                self._log(conn, "vendors_imported", actor=actor, detail={
                    "added": result["added"], "updated": result["updated"], "duplicates": len(result["duplicates"]),
                    "list": "vendor information", "tax_ids": sum(1 for r in info if r.get("tax_id")),
                    "where": JDE_FILES,
                })  # fmt: skip
        return result

    def vendor_info(self, erp_id: Any) -> dict[str, Any] | None:
        """What the vendor information list says of the supplier of this number (its tax ID as written, ``tax_id``,
        and as compared, ``tax_id_norm``; currency, terms, address, e-mail); None when it does not list it."""
        ident = str(erp_id or "").strip()
        if not ident:
            return None
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM vendor_info WHERE erp_id = ?", (ident,)).fetchone()
        return dict(row) if row else None

    def intercompany_codes(self) -> tuple[list[str], list[str]]:
        """(the search types, the G/L offset classes) that mark a supplier a company of the group, upper case: the
        settings' (``INTERCOMPANY_TYPES_SETTING``, ``INTERCOMPANY_CLASSES_SETTING``), none unless listed."""
        types, classes = (listed(self.get_setting(key)) for key in (INTERCOMPANY_TYPES_SETTING,
                                                                     INTERCOMPANY_CLASSES_SETTING))  # fmt: skip
        return [code.upper() for code in types], [code.upper() for code in classes]

    def intercompany(self, erp_id: Any) -> str:
        """Why JD Edwards' supplier master makes the supplier of this number a company of the group (D-353): "its G/L
        offset class ZZIC" or "its search type Q9", as ``intercompany_codes`` list them; "" when they don't, or the
        supplier has no vendor information."""
        info = self.vendor_info(erp_id)
        if not info:
            return ""
        types, classes = self.intercompany_codes()
        if info["gl_class"] in classes:
            return f"its G/L offset class {info['gl_class']}"
        return f"its search type {info['search_type']}" if info["search_type"] in types else ""

    def intercompany_classes(self) -> list[str]:
        """The G/L offset classes the suppliers of the group carry (``intercompany``: by their class or their search
        type), each once, sorted; [] with none listed or none loaded."""
        types, classes = self.intercompany_codes()
        if not types and not classes:
            return []
        with self._conn() as conn:
            rows = conn.execute(f"SELECT DISTINCT gl_class FROM vendor_info WHERE gl_class != '' AND "
                                f"({_in_list('gl_class')} OR {_in_list('search_type')})",
                                (json.dumps(classes), json.dumps(types))).fetchall()  # fmt: skip
        return sorted(row[0] for row in rows)

    def intercompany_suppliers(self) -> dict[str, str]:
        """{supplier number: why} of every supplier JD Edwards' supplier master makes a company of the group, as
        ``intercompany`` says it ("its G/L offset class ZZIC"); {} while no code is listed."""
        types, classes = self.intercompany_codes()
        if not types and not classes:
            return {}
        with self._conn() as conn:
            found = conn.execute(
                f"SELECT erp_id, gl_class, search_type FROM vendor_info WHERE {_in_list('gl_class')} "
                f"OR {_in_list('search_type')}",
                (json.dumps(classes), json.dumps(types)),
            ).fetchall()
        return {r["erp_id"]: f"its G/L offset class {r['gl_class']}" if r["gl_class"] in classes
                else f"its search type {r['search_type']}" for r in found}  # fmt: skip

    def supplier_offsets(self) -> dict[str, str]:
        """{supplier number: its G/L offset class} of every supplier the vendor information list gives one (F0401
        APC, J-45)."""
        with self._conn() as conn:
            found = conn.execute("SELECT erp_id, gl_class FROM vendor_info WHERE gl_class != ''").fetchall()
        return {r["erp_id"]: r["gl_class"] for r in found}

    def vendor_info_count(self, tax_ids: bool = False) -> int:
        """How many suppliers have vendor information kept; ``tax_ids``: none until a file gave one a tax ID, as a
        lean suppliers report's country, state and tax area alone are no vendor information list (B-3099)."""
        given = " WHERE EXISTS (SELECT 1 FROM vendor_info WHERE tax_id != '')" if tax_ids else ""
        with self._conn() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM vendor_info" + given).fetchone()[0])

    # --- What the rest reads of the master ----------------------------------------------------------------

    def has_vendor_master(self) -> bool:
        with self._conn() as conn:
            return conn.execute("SELECT 1 FROM vendors WHERE in_master = 1 LIMIT 1").fetchone() is not None

    def master_vendor_count(self) -> int:
        with self._conn() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM vendors WHERE in_master = 1").fetchone()[0])

    def master_vendors(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM vendors WHERE in_master = 1")]

    def master_vendor_ids(self) -> list[tuple[str, str]]:
        """(vendor key, ERP ID) of each vendor of the vendor master: what Import invoices' setup step counts, at every
        view (``master_vendors``' every column of 20,000 vendors took 0.23 s, D-166)."""
        with self._conn() as conn:
            return [tuple(r) for r in conn.execute("SELECT vendor_key, erp_id FROM vendors WHERE in_master = 1")]

    def master_vendors_of(self, keys: set[str], ids: set[str]) -> dict[str, dict[str, Any]]:
        """The vendor master's vendors of these keys or ERP IDs, by key: what the JD Edwards sync reports changed."""
        sql = (
            "SELECT vendor_key, display_name, erp_id, expected_gst, terms, status, qst_number, pst_number, province, "
            "erp_bank, erp_hold FROM vendors WHERE in_master = 1 AND {} IN (SELECT value FROM json_each(?))"
        )
        found: dict[str, dict[str, Any]] = {}
        with self._conn() as conn:
            for column, values in (("vendor_key", keys), ("erp_id", ids)):
                for r in conn.execute(sql.format(column), (json.dumps(sorted(values)),)):
                    found[r["vendor_key"]] = dict(r)
        return found

    def retired_search_types(self) -> list[str]:
        """The search types of the company's retired suppliers (``RETIRED_TYPES_SETTING``), upper case; none unless
        listed."""
        return [code.upper() for code in listed(self.get_setting(RETIRED_TYPES_SETTING))]

    def never_search_types(self) -> list[str]:
        """The search types never taken as suppliers beside E (``NEVER_TYPES_SETTING``), upper case: ``NEVER_TAKEN``
        (X) unless the company listed others, or none."""
        return [code.upper() for code in listed(self.get_setting(NEVER_TYPES_SETTING, ", ".join(NEVER_TAKEN)))]

    def holds_subledger_inactive(self) -> bool:
        """Whether a supplier at subledger inactive code I is held (``SUBLEDGER_HOLD_SETTING``): off unless set."""
        return self.get_setting(SUBLEDGER_HOLD_SETTING) == "1"

    def hold_codes(self) -> list[str]:
        """JD Edwards' hold payment codes that put a supplier on hold (HOLD_CODES unless the setting lists others)."""
        return listed(self.get_setting(HOLD_CODES_SETTING)) or listed(HOLD_CODES)

    def set_erp_bank_and_hold(self, values: dict[str, tuple[str, str]]) -> None:
        """{ERP ID: (the bank account JDE pays on, JDE's hold code)} on the vendor master's vendors of those IDs (kept
        apart from AP's own hold, D-105): only where either changed. The hold code is kept when it is one that holds
        (``hold_code``), blank otherwise; and a code no vendor should keep any more goes (``holds_as_listed``)."""
        holding = self.hold_codes()
        kept = [(bank, hold_code(hold, holding), erp_id) for erp_id, (bank, hold) in values.items()]
        with self._conn() as conn:
            conn.executemany("UPDATE vendors SET erp_bank = ?1, erp_hold = ?2 WHERE erp_id = ?3 AND in_master = 1 AND "
                             "(erp_bank != ?1 OR erp_hold != ?2)", kept)  # fmt: skip
            holds_as_listed(conn, holding)

    def vendor_ids(self, snapshot: bool = False) -> dict[str, str]:
        """{vendor_key: ERP vendor ID} from the vendor master, plus {"gst:<number>": ERP vendor ID} so an
        invoice whose vendor name differs but whose GST/HST number matches still gets its ID. Kept in each process
        until the vendor list changes (``changes/vendors``, D-159), or the words that mark a retired supplier, a setting
        apart from it (B-4256): each check asks it twice. Shared: read it, don't change it. ``snapshot``: asked inside a
        read of one moment (``summary_memo``, B-4250)."""
        words = self.supplier_markers()
        return self.summary_memo("vendor_ids", lambda: self._vendor_ids(words), topic="", changes="vendors",
                                 asked=tuple(words), snapshot=snapshot)  # fmt: skip

    def _vendor_ids(self, words: list[str] | None = None) -> dict[str, str]:
        with self._conn() as conn:
            vendors = fetch_rows(conn, "SELECT vendor_key, display_name, erp_id, expected_gst, notes, erp_hold "
                                       "FROM vendors")  # fmt: skip
        rows = [(v["vendor_key"], v["erp_id"], v["expected_gst"]) for v in vendors if v["erp_id"]]
        ids = {r[0]: r[1] for r in rows}
        by_tax: dict[str, set[str]] = {}
        for r in rows:
            number = norm_tax_number(r[2])
            if sum(c.isdigit() for c in number) >= 9:
                by_tax.setdefault(f"gst:{number}", set()).add(r[1])
                if number[:9].isdigit():  # bn: the master keeps only the Business Number; bnx: the full account
                    by_tax.setdefault(f"{'bn' if len(number) == 9 else 'bnx'}:{number[:9]}", set()).add(r[1])
        # A GST/HST number several supplier numbers share (a business's remit-to or branch suppliers) says none of
        # them: the name does (B-2341).
        ids.update({tax: next(iter(found)) for tax, found in by_tax.items() if len(found) == 1})
        # A name several supplier numbers in use go by gives none of them: only the name with its number does
        # (``VendorIds.number_of``, B-2161).
        named: dict[str, list[dict[str, Any]]] = {}
        for v in vendors:
            named.setdefault(v["vendor_key"].partition(" #")[0], []).append(v)
        for key, group in named.items():
            if len(group) > 1 and sharing(group):
                ids.pop(key, None)
        return VendorIds(ids, vendors, self.supplier_markers() if words is None else words)

    def vendors_sharing(self, name: str | None) -> list[dict[str, Any]]:
        """The vendors in use that share the name an invoice prints, each under a supplier number of its own, by
        number; [] when the name is one vendor's or none's (``sharing``, B-2161)."""
        key = vendor_key(name or "")
        return sharing(self._vendors_like(key)) if key else []

    def master_by_tax_number(self, number: Any, accounts: bool = False) -> list[dict[str, Any]]:
        """The vendor master's vendors whose GST/HST number is the registration ``number`` is (``same_tax_number``),
        in the list's order: for an invoice not found by name. ``accounts``: those whose number is another GST/HST
        account of its business instead (``other_tax_account``). Only those vendors are read, found by the master's
        numbers kept in each process until the vendor list changes (``changes/vendors``, D-159)."""
        text = norm_tax_number(number)
        if not text:
            return []
        exact, business = self.summary_memo("master_numbers", self._master_numbers, topic="", changes="vendors")
        found = {*exact.get(text, ()), *(business.get(text[:9], ()) if BUSINESS_NUMBER.fullmatch(text) else ())}
        if not found:
            return []
        with self._conn() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM vendors WHERE rowid IN (SELECT value FROM json_each(?)) AND in_master = 1 "
                "ORDER BY rowid", (json.dumps(sorted(found)),),
            )]  # fmt: skip
        same = other_tax_account if accounts else same_tax_number
        return [r for r in rows if same(r["expected_gst"], number)]

    def suppliers_of_tax_number(self, number: Any) -> list[dict[str, Any]]:
        """The suppliers in use of the vendor master whose GST/HST number ``number`` is (``same_tax_number``); when
        the master has no vendor with it, those with another GST/HST account of its business (a branch's RT0002 for
        the master's RT0001: ``other_tax_account``, T-36). [] when it is no number."""
        if sum(c.isdigit() for c in norm_tax_number(number)) < 9:
            return []
        found = self.master_by_tax_number(number) or self.master_by_tax_number(number, accounts=True)
        return [v for v in found if not erp_stopped(v)]

    def supplier_of_tax_number(self, number: Any) -> dict[str, Any] | None:
        """The ONE supplier in use of the vendor master whose GST/HST number ``number`` is (a business number with
        or without its program account, ``same_tax_number``); None when it is no number, no supplier's, or several
        suppliers': a number like that picks none (D-219)."""
        if sum(c.isdigit() for c in norm_tax_number(number)) < 9:
            return None
        found = [v for v in self.master_by_tax_number(number) if not erp_stopped(v)]
        return found[0] if len(found) == 1 else None

    def tax_id_differs(self, coding: dict[str, Any]) -> str:
        """The vendor master's GST/HST number of the supplier an invoice is coded to, when the invoice shows another
        one ("" when they are the same or two GST/HST accounts of one business, or either has none): what
        ``VENDOR_TAX_NUMBER_CHANGED`` says of the vendor list, asked of the stored coding (the approval, the keying
        sheet: D-219)."""
        printed = coding.get("gst_hst_registration_number")
        vendor = self.find_vendor(coding.get("vendor_name"), printed)  # (a method of ``vendors``' part)
        listed = str((vendor or {}).get("expected_gst") or "").strip()
        if not vendor or not vendor.get("in_master") or not norm_tax_number(listed) or not norm_tax_number(printed):
            return ""
        return "" if same_tax_number(printed, listed) or other_tax_account(printed, listed) else listed

    def _master_numbers(self) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
        """({a GST/HST number as compared: the rowids of the master's vendors with it}, {a 9-digit Business Number:
        the rowids of those whose number is it, with or without its RT suffix}): every vendor ``same_tax_number``
        could match is in one of them."""
        with self._conn() as conn:
            rows = conn.execute("SELECT rowid, expected_gst FROM vendors WHERE in_master = 1 AND expected_gst != ''")
            exact: dict[str, list[int]] = {}
            business: dict[str, list[int]] = {}
            for rowid, gst in rows:
                text = norm_tax_number(gst)
                if text:
                    exact.setdefault(text, []).append(rowid)
                    if BUSINESS_NUMBER.fullmatch(text):
                        business.setdefault(text[:9], []).append(rowid)
        return exact, business

    # --- The vendor a name is when none is kept under it as written -----------------------------------------

    def _vendors_like(self, key: str, more: bool = False) -> list[dict[str, Any]]:
        """The vendors under ``key`` and its second ones' ("<key> #<ERP ID>"); ``more``: every key starting with it
        as a word. A seek in the vendor key's index (B-1582), in the order they were kept."""
        with self._conn() as conn:
            return fetch_rows(conn, "SELECT * FROM vendors WHERE vendor_key = ? OR (vendor_key >= ? AND vendor_key "
                              f"< ?) ORDER BY {ROWID}", (key, f"{key} " if more else f"{key} #",
                                                         f"{key}!" if more else f"{key} $"))  # fmt: skip

    def suppliers_starting(self, word: str, most: int = 3) -> list[dict[str, Any]]:
        """The suppliers in use of the vendor master whose name's key starts with ``word`` as a whole word, in the
        key's order: at most ``most`` of them; [] when more do. A seek in the vendor key's index, reading at most
        ``most`` + 1 rows (B-1582)."""
        if not word:
            return []
        with self._conn() as conn:
            # (from the word itself up to before "<word>!": the word, and the word and a space, the keys in order)
            rows = fetch_rows(conn, "SELECT * FROM vendors WHERE vendor_key >= ? AND vendor_key < ? AND in_master = 1 "
                              "ORDER BY vendor_key LIMIT ?", (word, f"{word}!", most + 1))  # fmt: skip
        return [] if len(rows) > most else [r for r in rows if not erp_stopped(r)]

    def _vendor_named_otherwise(self, name: str) -> dict[str, Any] | None:
        """The vendor of a name no vendor is kept under as it is written (``named_otherwise``: a name with its
        supplier number, a retired supplier's marker, a person written the other way round), read from the list."""
        return named_otherwise(name, self.supplier_markers(), self._vendors_like)
