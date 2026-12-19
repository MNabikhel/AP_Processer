"""``python -m ap_coder journal import FILE``, ``journal list`` and ``journal forget ID|all``: the past invoice coding
loaded from JD Edwards' Transaction Journal (report R09321 saved as CSV), from the console.

A journal is looked at first and loaded second. ``look`` reads a file's bytes and says, in plain words and writing
nothing: the period, the vouchers, the coding lines, the payable and tax lines left out (which objects were taken
for them, and why), the affiliates' vouchers and those that do not balance (kept, not learned from), the suppliers
the vendor master does not have, the account strings the chart of accounts does not have or does not let be posted
to, and the control total. ``load`` does the same and then keeps the journal (``Store.import_journal``), unless
something stands in the way: the lines read not adding up to the report's own total stops it unless it is asked to
go on anyway. The Learning page's "Teach from past coding" calls the same two with an upload's bytes.

The payable and tax objects are a company's own account numbers. They are, in this order: the ones given (the
command's options, the page's boxes); the ones saved when the last journal was loaded; the ones worked out from the
file itself (``erp/journal.suggest_objects``).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..ai import supplier_prior
from ..core import chart, import_lock
from ..core.store import Store, loaded
from ..core.store.journal import supplier_key, voucher_identity
from ..core.tax_setup import RECOVERABLE
from ..core.ui import plural
from ..erp import jde_aai, jde_raw, jde_settings
from ..erp import journal as jr
from . import jde_dates
from .console import write_line

ACTOR = "the console (journal import)"
SHOWN = 5  # the suppliers or accounts a line names before "and N more"
# What a look at a file finds (``Look.state``) and what a load did (``load``'s first value).
READY, DIFFERS, SAME_FILE, REFUSED, DONE = "ready", "differs", "same_file", "refused", "done"
# (a pull's chunk of rows its reader left out alone, as they could not be read, are of an entry reversed by itself or
# are totals: nothing kept, no voucher to refuse it for; its rows said by the pull's load, ``jde import``)
NOTHING_KEPT = "nothing_kept"
# (what a load gives its caller's ``result`` of what the reader left out, for it to say, and the rows of the vouchers
# it kept with no G/L date: B-3390, B-3325, B-3485, B-3486, B-3501; and its G/L dates left unread as they may be
# written year first: B-3797)
LEFT = (
    "automatic",
    "repeated",
    "unnumbered",
    "unreadable",
    "voided",
    "reversing",
    "reversing_rows",
    "ledgers",
    "titles_totals",
    "left_out",
    "undated",
    "year_first",
)
NAMES = {"trade": "trade payable", "intercompany": "intercompany payable", "retainage": "retainage payable",
         "tax": "tax"}  # fmt: skip
GUESSED = ("trade", "intercompany", "tax")  # the kinds worked out from a file when not given or saved
ORIGINS = {"given": "as given", "saved": "as saved with the last journal loaded",
           "aai": "as JD Edwards' AAIs name them (PT)", "guessed": "worked out from this file"}  # fmt: skip
# (no tax object given, saved, named by the AAIs or told by the lines: a G/L pull of the distribution lines alone, J-90)
NO_TAX_OBJECT = ("No tax object is known, so a tax-account line keyed by hand among the vouchers' lines would be "
                 "learned as coding: load JD Edwards' AAIs (F0012, the JD Edwards files page's card 11, or in the same "
                 "pull) first, or name the tax object.")  # fmt: skip
# (said once the past coding is kept with no tax object: the AAIs loaded after it, or the same lines loaded again,
# change no line's kind, ``Store.save_journal_objects``; the lines loaded again in place of those kept do: B-3422)
RELOAD = "load the past coding again: the G/L lines with jde import --mode replace, or forget it and load it again"
KEPT_KIND = ("The past coding kept keeps the kind each of its lines was read with: loading the AAIs now, or the same "
             f"lines again, changes none of them. Once a tax object is known, {RELOAD}.")  # fmt: skip
AAI_KEPT = ("JD Edwards' AAIs name tax {objects} (item PT), but the past coding loaded before was read with no tax "
            f"object and its lines keep the kind they were read with: {RELOAD}, for a tax-account line keyed by hand "
            "to be told from AP's coding.")  # fmt: skip
# (the vouchers of a printed journal the G/L lines loaded hold too: the printed copy has JD Edwards' payable and tax
# lines, which a pull of the G/L lines leaves out, J-90, so they do not say the same and both are counted)
TWICE_SAID = " counted twice: in the printed Transaction Journal ("
TWICE = ("{vouchers} {are}" + TWICE_SAID + "{files}) and in the G/L lines loaded. "
         "The printed copy holds the payable and tax lines JD Edwards' post adds, which a pull of the G/L lines leaves "
         "out, so the two copies do not say the same and both are learned from. Keep one of the two for those months: "
         "forget the printed journal (Forget beside it in the list of journals loaded, or python -m ap_coder journal "
         "forget {ids}).")  # fmt: skip
# (a tax object the AAIs or the lines show that the saved list lacks: never added by a load itself, said, B-3413)
NOT_SAVED = "not among the tax objects saved"
AAI_NOT_SAVED = ("JD Edwards' AAIs name tax {objects} (item PT), {not_saved} ({saved}): a line on {it} is "
                 f"learned as coding. If {{it_is}}, add {{it}} with Use as {jde_aai.KINDS[jde_aai.TAX]} on the JD "
                 "Edwards files page's AAIs card (card 11).")  # fmt: skip
LINES_NOT_SAVED = ("The lines of this file show tax {objects}, {not_saved} ({saved}): {its} lines are learned as "
                   "coding. If {it_is}, load JD Edwards' AAIs that name {it} (the JD Edwards files page's card 11) "
                   "and add {it} there, or name every tax object with the file.")  # fmt: skip
NOT_A_JOURNAL = ("This file is not a Transaction Journal (report R09321) saved as CSV: its first cell is not R09321 "
                 "and it has no header row with Account Number and Remark. Nor is it the G/L lines of the vouchers "
                 "(F0911) as a table: it has no Document Number, Amount and Supplier Number columns with the "
                 "account.")  # fmt: skip
OTHER_LEDGERS = ("Nothing to learn from: every line of this file is of another ledger than the actual amounts (AA), "
                 "and nothing was kept.")  # fmt: skip
# (a file of only JD Edwards' automatic entries, J-90: or of them and another ledger's lines)
AUTOMATIC_ONLY = ("Nothing to learn from: every line of this file is one of JD Edwards' automatic entries (document "
                  f"type {jr.AUTOMATIC}){{ledgers}}, and nothing was kept.")  # fmt: skip
STATUS_WORDS = {chart.NOT_IN_CHART: "not in the chart", chart.NOT_POSTABLE: "may not be posted to",
                chart.BU_INACTIVE: "on a business unit that is not active",
                chart.RESERVED: "never offered"}  # fmt: skip


@dataclass(frozen=True)
class Look:
    """A journal file as it would be loaded, nothing written. ``state``: ``READY``; ``DIFFERS`` (the lines read do
    not add up to the report's total: loaded only when asked to anyway); ``SAME_FILE`` (this very file is loaded
    already); ``REFUSED``. ``problem`` says why it is not ``READY``, in plain words."""

    name: str
    hash: str  # the SHA-256 of the file's bytes
    journal: jr.Journal | None  # None: the file could not be read as a journal
    objects: dict[str, tuple[str, ...]]  # {"trade", "intercompany", "retainage", "tax"}: the objects it was read with
    said: tuple[str, ...]  # the summary, a line each (none when the file could not be read: ``problem`` says it)
    state: str
    problem: str = ""
    brief: tuple[str, ...] = ()  # the summary in three lines: what was read, what is learned, what to check


@dataclass
class Masters:
    """What a journal is compared with of the vendor master and the chart (``look``): the vendor master's supplier
    numbers (as ``supplier_key`` compares them) and the chart's business units and objects (``Store.chart_codes``),
    read again only when the vendor list or the chart changed since (its count of changes, ``chart_version``). A
    pull's G/L lines loaded in many chunks share one (``jde import``): a large group's 50,000 suppliers and chart of
    1,000,000 rows read once a run, not three times a chunk, a refresh of either in the same run still seen."""

    store: Store | None = None
    stamp: tuple[str, int] | None = None
    _known: frozenset[str] | None = None
    _codes: tuple[Any, Any] | None = None

    def of(self, store: Store) -> Masters:
        """These, of ``store`` as it is now (each read when first asked)."""
        stamp = (store.get_setting("changes/vendors"), store.chart_version())
        if stamp != self.stamp or store is not self.store:
            self.store, self.stamp, self._known, self._codes = store, stamp, None, None
        return self

    @property
    def known(self) -> frozenset[str]:
        if self._known is None:
            assert self.store is not None
            self._known = frozenset(
                key for _, erp_id in self.store.master_vendor_ids() if (key := supplier_key(erp_id))
            )
        return self._known

    @property
    def codes(self) -> tuple[Any, Any]:
        if self._codes is None:
            assert self.store is not None
            self._codes = self.store.chart_codes() if self.store.has_chart() else ((), ())
        return self._codes


def _first(items: list[str]) -> str:
    more = len(items) - SHOWN
    return ", ".join(items[:SHOWN]) + (f" and {more:,} more" if more > 0 else "")


def objects_of(value: Any) -> tuple[str, ...]:
    """Object accounts as given, a list or a text ("2110, 2115": commas, semicolons or spaces between): each once,
    in order."""
    parts = [value] if isinstance(value, str) else list(value)
    return tuple(dict.fromkeys(o for part in parts for o in str(part).replace(",", " ").replace(";", " ").split()))


def _objects(store: Store, data: bytes | jr.Journal, given: dict[str, Any],
             saved: dict[str, tuple[str, ...]]) -> tuple[dict[str, tuple[str, ...]], list[str]]:  # fmt: skip
    """The payable and tax objects to read the file with, and what to say of where each came from: given, saved
    with the last journal loaded (``saved``; empty: none is), or worked out from the file (``data``: its bytes, or a
    whole pull's lines, ``jr.unmarked``; then with why). The tax ones saved are taken whenever there are any, a
    trade payable one saved or not (B-3339); with none saved, those JD Edwards' AAIs loaded name (``aai_tax``), so a
    pull of the distribution lines alone, with almost no tax line to tell them by, has them (B-3400). The retainage
    payable ones are never worked out: given, else the ones saved whatever the file, and said only when there are any
    or they were given. None known for the tax lines: said (``NO_TAX_OBJECT``)."""
    found: dict[str, tuple[str, ...]] = {}
    origin = {}
    for name in NAMES:
        if given.get(name) is not None:
            found[name], origin[name] = objects_of(given[name]), "given"
        elif name not in GUESSED:
            found[name], origin[name] = store.journal_objects()[name], "saved"
        elif name == "tax" and not saved["tax"] and (named := aai_tax(store)):
            found[name], origin[name] = named, "aai"
        elif saved["trade"] or (name == "tax" and saved["tax"]):
            found[name], origin[name] = saved[name], "saved"
    why: tuple[str, ...] = ()
    seen = None  # (the tax objects the file's lines show)
    if len(found) < len(NAMES):
        payable, seen, why = jr.suggest_objects(data, _mapped(store))
        guessed = {"trade": payable.trade, "intercompany": payable.intercompany, "tax": seen}
        for name in GUESSED:
            if name not in found:
                found[name], origin[name] = guessed[name], "guessed"
    said = ["The payable and tax lines are JD Edwards' own, not AP's coding. They are told by their object:"]
    for name, words in NAMES.items():
        if name not in GUESSED and not found[name] and origin[name] != "given":
            continue
        objects = ", ".join(found[name]) or "none"
        said.append(f"  The {words} {'object' if len(found[name]) == 1 else 'objects'}: {objects} "
                    f"({ORIGINS[origin[name]]}).")  # fmt: skip
        if origin[name] == "guessed":  # ("Trade payable: object 2110 closes..." without its first words)
            reasons = [line.partition(": ")[2] for line in why if line.lower().startswith(words)]
            said += [f"    {reason[:1].upper()}{reason[1:]}" for reason in reasons]
    if not found["tax"] and origin["tax"] != "given":
        said.append(f"  {NO_TAX_OBJECT}")
    if origin["tax"] == "saved":  # (the file's own lines worked out too: none of a file too small to tell)
        seen = jr.suggest_objects(data, _mapped(store))[1] if seen is None else seen
        said += [f"  {line}" for line in not_saved(found["tax"], aai_tax(store), seen)]
    return found, said


def _mapped(store: Store) -> list[str]:
    """The objects of the tax setup's GL accounts of recoverable tax (``jr.suggest_objects``' ``tax_setup_objects``)."""
    return [chart.split_code(t.gl_code)[0] for t in store.tax_treatments().values()
            if t.gl_code and t.treatment == RECOVERABLE]  # fmt: skip


def not_saved(saved: Sequence[str], named: Sequence[str], seen: Sequence[str]) -> list[str]:
    """What to say of the tax objects the AAIs name (``named``) and a file's lines show (``seen``) that the saved
    list (``saved``) lacks: a load never adds one by itself (B-3339), so a new tax's account is said, with where to
    add it; nothing when none is missing."""
    shown = ", ".join(saved) or "none is saved"
    said = []
    for words, objects in ((AAI_NOT_SAVED, [o for o in named if o not in saved]),
                           (LINES_NOT_SAVED, [o for o in seen if o not in saved and o not in named])):  # fmt: skip
        if objects:
            one = len(objects) == 1
            said.append(words.format(objects=f"{'object' if one else 'objects'} {', '.join(objects)}",
                                     not_saved=NOT_SAVED, saved=shown, its="its" if one else "their",
                                     it="it" if one else "them",
                                     it_is="it is a tax account" if one else "they are tax accounts"))  # fmt: skip
    return said


def kept_without_tax(store: Store) -> bool:
    """Whether past coding is kept while no tax object is saved: its lines were read with none (``KEPT_KIND``)."""
    return not store.journal_objects()["tax"] and bool(store.journal_files())


def aai_tax(store: Store) -> tuple[str, ...]:
    """The tax objects JD Edwards' AAIs loaded name (items PT and PTyyyy, J-46: ``jde_aai.kind_of``), each once, in
    the order of the AAIs; () when none is loaded."""
    named = (str(row.get("object") or "").strip() for row in jde_aai.loaded(store)
             if jde_aai.kind_of(str(row.get("item", "")), set()) == jde_aai.TAX)  # fmt: skip
    return tuple(dict.fromkeys(obj for obj in named if obj))


def _read(store: Store, data: bytes, given: dict[str, Any], gl_dates: Sequence[str] | None = None,
          pull: tuple[dict[str, tuple[str, ...]], list[str]] | None = None, day_first: bool | None = None,
          ) -> tuple[jr.Journal, dict[str, tuple[str, ...]], list[str]]:  # fmt: skip
    """The journal read with its objects (``_objects``); ``gl_dates``, ``day_first``: ``read_journal``'s. Saved
    objects none of which is on a line of this file (the last journal was another company's) are passed over for those
    worked out from the file, but of a file with its payable lines left out (``_otherwise``). ``pull``: the objects
    of a whole pull and what is said of them (``pull_objects``), for a chunk of it."""
    use = store.journal_objects()
    while True:
        objects, taken = pull or _objects(store, data, given, use)
        payable = jr.PayableObjects(objects["trade"], objects["intercompany"], objects["retainage"])
        journal = jr.read_journal(data, payable_objects=payable, tax_objects=objects["tax"], gl_dates=gl_dates,
                                  day_first=day_first)  # fmt: skip
        if pull or _trade_lines(journal, objects) or given.get("trade") is not None or not use["trade"]:
            return journal, objects, taken
        use = _otherwise(journal, use)


def _otherwise(journal: jr.Journal, saved: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """The saved objects to read a file with again when none of the trade payable ones saved is on a line of it: none
    (the last journal was another company's); of a file with its payable lines left out, which has no line to judge
    them by, only the payable ones worked out, the tax ones saved kept (B-3339)."""
    if jr.payable_left_out(journal):
        return {**saved, "trade": (), "intercompany": ()}
    return dict.fromkeys(NAMES, ())


def pull_objects(store: Store, chunks: Iterable[bytes]) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    """The payable and tax objects of a pull's G/L lines loaded in chunks, and what is said of them: decided once for
    the whole pull as ``_read`` decides them for one file (saved, else worked out from all its lines), so a line is of
    the same kind whatever the chunk it is in (B-3255)."""
    whole = jr.unmarked(chunks)
    use = store.journal_objects()
    while True:
        objects, taken = _objects(store, whole, {}, use)
        if not use["trade"] or any(line.object in objects["trade"] for v in whole.vouchers for line in v.lines):
            return objects, taken
        use = _otherwise(whole, use)


def _trade_lines(journal: jr.Journal, objects: dict[str, tuple[str, ...]]) -> int:
    """How many lines of the journal are a trade payable object's."""
    return sum(1 for voucher in journal.vouchers for line in voucher.lines
               if line.kind == jr.PAYABLE and line.object in objects["trade"])  # fmt: skip


def _suppliers_said(store: Store, lines: list[jr.CodingLine], masters: Masters) -> str:
    names = {supplier_key(line.supplier_number): f"{line.supplier_number} {line.supplier_name}".strip()
             for line in lines}  # fmt: skip
    unnumbered = names.pop("", None)
    said = f"Suppliers: {len(names):,} with coding lines that are learned from"
    said += " (and vouchers with no supplier number)." if unnumbered is not None else "."
    known = masters.known
    if not known:
        return (f"{said} The vendor master has no supplier number (ERP ID) yet, so they could not be looked up in "
                "it: import JD Edwards' supplier master as well.")  # fmt: skip
    missing = [names[key] for key in sorted(names) if key not in known]
    if not missing:
        return f"{said} All are in the vendor master, by supplier number (its ERP ID)."
    return (f"{said} {len(missing):,} of them {'is' if len(missing) == 1 else 'are'} not in the vendor master, by "
            f"supplier number (its ERP ID): {_first(missing)}. Their lines are kept under the number.")  # fmt: skip


def _accounts_said(store: Store, lines: list[jr.CodingLine]) -> list[str]:
    accounts = sorted({line.line.account for line in lines})
    said = f"Accounts: {plural(len(accounts), 'account string')} on the coding lines that are learned from."
    pairs = store.account_pairs()
    if pairs is None:
        return [f"{said} No chart of accounts is imported, so they were not checked against one."]
    by_status: dict[str, list[str]] = {}
    for account in accounts:
        status = pairs.status(*chart.split_account(account))
        if status != chart.OK:
            by_status.setdefault(status, []).append(account)
    if not by_status:
        return [f"{said} All are in the chart of accounts and may be posted to."]
    return [said] + [f"  {len(found):,} {STATUS_WORDS[status]}: {_first(found)}."
                     for status, found in by_status.items()]  # fmt: skip


def _kept_said(
    store: Store,
    journal: jr.Journal,
    learned: list[jr.CodingLine],
    same_file: bool,
    otherwise: tuple[int, list[str]] | None,
) -> list[str]:
    vouchers = {line.voucher_row for line in learned}
    affiliates = sum(1 for v in journal.vouchers if v.affiliate)
    unbalanced = sum(1 for v in journal.vouchers if not v.balanced and not v.affiliate)
    said = [f"Learned from: {plural(len(learned), 'coding line')} on {plural(len(vouchers), 'voucher')}."]
    parts = [plural(affiliates, "affiliate's voucher", "affiliates' vouchers")] if affiliates else []
    if unbalanced:
        parts.append(f"{plural(unbalanced, 'voucher')} that {'does' if unbalanced == 1 else 'do'} not balance")
    if parts:
        said.append(f"Kept but not learned from: {' and '.join(parts)}.")
    already = 0 if same_file else store.journal_already(journal)
    if already:
        said.append(f"{plural(already, 'voucher')} of this file {'is' if already == 1 else 'are'} there already "
                    "from a file loaded before: kept with this file too, never counted twice.")  # fmt: skip
    if otherwise:
        count, files = otherwise
        one, them = count == 1, len(files) == 1
        said.append(f"{plural(count, 'voucher')} of this file {'is' if one else 'are'} there already from "
                    f"{'a journal' if them else 'journals'} loaded before this version of AP Coder, which read "
                    f"{'its G/L date' if one else 'their G/L dates'} the other way round (month first), so "
                    f"{'it' if one else 'they'} would be counted twice. Forget {' and '.join(files)} and load "
                    f"{'it' if them else 'them'} again, then load this file.")  # fmt: skip
    return said


def _dated_otherwise(store: Store, journal: jr.Journal) -> tuple[int, list[str]] | None:
    """(how many, the files: '"name" (journal id)') of a journal's vouchers read day first that are there already,
    counted, with their G/L date read month first (03/04/2024 as 4 March), from a journal loaded before a file kept
    how its dates were read (``dates_read``, B-2543), when every date was read month first: these would be counted
    twice. A voucher there under its own date too is not one (the same voucher on 4 March and on 3 April). None when
    there is none."""
    if not journal.day_first:
        return None
    names = {f["id"]: f["name"] for f in store.journal_files() if not f["dates_read"]}
    if not names:
        return None
    pairs = []
    for voucher in journal.vouchers:
        year, month, day = (voucher.gl_date or "--").split("-")
        if day and int(day) <= 12 and day != month:
            swapped = replace(voucher, gl_date=f"{year}-{day}-{month}")
            pairs.append((voucher_identity(voucher), voucher_identity(swapped)))
    held = store.journal_holding(identity for pair in pairs for identity in pair) if pairs else {}
    found = [held[swapped] for own, swapped in pairs if own not in held and held.get(swapped) in names]
    if not found:
        return None
    return len(found), [f'"{names[file_id]}" (journal {file_id})' for file_id in sorted(set(found))]


def _brief(
    store: Store,
    journal: jr.Journal,
    learned: list[jr.CodingLine],
    otherwise: tuple[int, list[str]] | None,
    masters: Masters,
) -> tuple[str, ...]:
    """The summary in three lines, for a page to show above the rest: what was read (and whether it matches the
    report's own total), what will be learned from, and what to check (``said`` has each in full)."""
    totals = journal.totals
    read = (f"Read {plural(totals.vouchers, 'voucher')} with {plural(totals.lines, 'line')}, G/L dates "
            f"{totals.first_date} to {totals.last_date}")  # fmt: skip
    if journal.flat:
        read += "."
    elif totals.file_debit is None:
        read += ": the file has no Grand Total row to check them against."
    elif totals.differ:
        read += ": they do not add up to the report's Grand Total."
    else:
        read += ", matching the report's Grand Total."
    suppliers = {supplier_key(line.supplier_number) for line in learned} - {""}
    learn = (f"To learn from: {plural(len(learned), 'coding line')} on "
             f"{plural(len({line.voucher_row for line in learned}), 'voucher')}, of "
             f"{plural(len(suppliers), 'supplier')}." if learned
             else "Nothing to learn from: no line of AP's coding was read.")  # fmt: skip
    check = []
    unbalanced = sum(1 for v in journal.vouchers if not v.balanced and not v.affiliate)
    if unbalanced:
        check.append(f"{plural(unbalanced, 'voucher')} that {'does' if unbalanced == 1 else 'do'} not balance "
                     "(kept, not learned from)")  # fmt: skip
    if otherwise:
        count, files = otherwise
        check.append(f"{' and '.join(files)}, loaded before this version of AP Coder, read {count} of these "
                     f"vouchers' dates otherwise: forget {'it' if len(files) == 1 else 'them'} and load "
                     f"{'it' if len(files) == 1 else 'them'} again first, or they are counted twice")  # fmt: skip
    known = masters.known
    if learned and not known:
        check.append("no supplier master is loaded to look the suppliers up in")
    elif missing := len(suppliers - known):
        check.append(f"{plural(missing, 'supplier')} not in the vendor master")
    pairs = store.account_pairs()
    if learned and pairs is None:
        check.append("no chart of accounts is loaded to check the accounts against")
    elif pairs is not None:
        wrong = sum(1 for account in {line.line.account for line in learned}
                    if pairs.status(*chart.split_account(account)) != chart.OK)  # fmt: skip
        if wrong:
            check.append(f"{plural(wrong, 'account')} not in the chart, or not offered for coding")
    said = (f"To check: {'; '.join(check)}." if check
            else "Nothing to check: every supplier and every account is known.")  # fmt: skip
    return read, learn, said


def _state(store: Store, digest: str, journal: jr.Journal, objects: dict[str, tuple[str, ...]],
           masters: Masters) -> tuple[str, str]:  # fmt: skip
    """(``Look.state``, ``Look.problem``) of a journal as read."""
    before = next((f for f in store.journal_files() if f["hash"] == digest), None)
    if before is not None:
        who = f" by {before['loaded_by']}" if before["loaded_by"] else ""
        if otherwise := store.journal_read_otherwise(before["id"], journal):
            return SAME_FILE, (f"This file is loaded already ({before['loaded_at'][:10]}{who}), but "
                               f"{plural(otherwise, 'voucher')} of it {'reads' if otherwise == 1 else 'read'} "
                               "otherwise now: AP Coder reads such files better than when it was loaded. Forget it "
                               "and load it again to learn from it as it reads now.")  # fmt: skip
        return SAME_FILE, (f"This file is loaded already ({before['loaded_at'][:10]}{who}): there is nothing to "
                           "add. To load it again, with other objects for instance, forget it first.")  # fmt: skip
    if not journal.vouchers and not journal.voided and not journal.other_ledgers and not journal.automatic:
        return REFUSED, "No voucher could be read from this file."
    if not journal.vouchers:  # (only documents voided in JD Edwards: their voids are kept, B-3107; or another
        # ledger's lines alone, a refresh's: nothing kept, B-3342; or JD Edwards' automatic entries alone, J-90)
        return READY, ""
    units, chart_objects = masters.codes
    cut = jr.cut_by_excel(journal, units, chart_objects)
    if cut:  # saved again through Excel, which reads "0021061010.2110" as a number (B-2346)
        return REFUSED, ("This file was saved through Excel and lost its leading zeros: export it again from JD "
                         "Edwards and load that file without opening it in Excel. "
                         f"{plural(len(cut), 'account')} cut short: {_first(cut)}.")  # fmt: skip
    if not _trade_lines(journal, objects) and not jr.payable_left_out(journal):
        named = f" ({', '.join(objects['trade'])})" if objects["trade"] else ""
        return REFUSED, (f"No line of this file has a trade payable object{named}, so JD Edwards' own lines would be "
                         "taken for AP's coding. Name the trade payable object.")  # fmt: skip
    if journal.totals.differ:
        return DIFFERS, ("The lines read do not add up to the report's Grand Total, so rows are missing or were "
                         "misread. Pull the report again; or load it anyway, knowing it is not whole.")  # fmt: skip
    return READY, ""


def look(store: Store, data: bytes, name: str, *, trade: Any = None, intercompany: Any = None,
         tax: Any = None, retainage: Any = None, gl_dates: Sequence[str] | None = None,
         pull: tuple[dict[str, tuple[str, ...]], list[str]] | None = None, day_first: bool | None = None,
         masters: Masters | None = None, told: bool = True) -> Look:  # fmt: skip
    """What loading the journal file ``data`` (its bytes; ``name``: the file's name) would do, nothing written.
    ``trade``, ``intercompany``, ``tax``, ``retainage``: the objects of the payable and tax lines, each a list
    (empty: none) or None to take the saved ones or, with none saved, those worked out from the file (the
    retainage payable ones never are). ``gl_dates``: the G/L dates its order is told from, a whole pull's for a chunk
    of it (``read_journal``'s, B-3187), ``day_first`` the order kept or chosen for dates nothing in it tells
    (``ops/jde_dates``); ``pull``: the objects decided for the whole pull (``pull_objects``); ``masters``: what it is
    compared with of the vendor master and the chart, shared by a pull's chunks (``Masters``; read now if none).
    ``told`` False: a pull's chunk, whose summary nobody reads (``jde import`` says each chunk's load in a line): what
    it says of its vouchers kept, amounts, suppliers and accounts is not worked out, only its first line (each chunk
    asked the chart of every account on its lines, twice)."""
    digest = hashlib.sha256(data).hexdigest()
    none: dict[str, tuple[str, ...]] = dict.fromkeys(NAMES, ())
    if not jr.looks_like_journal(data) and not jr.is_gl_lines(data):
        return Look(name, digest, None, none, (), REFUSED, NOT_A_JOURNAL)
    try:
        given = {"trade": trade, "intercompany": intercompany, "tax": tax, "retainage": retainage}
        journal, objects, taken = _read(store, data, given, gl_dates, pull, day_first)
    except ValueError as exc:
        return Look(name, digest, None, none, (), REFUSED, str(exc))
    learned = jr.coding_lines(journal)
    masters = (masters or Masters()).of(store)
    state, problem = _state(store, digest, journal, objects, masters)
    what = (
        "the G/L lines of JD Edwards' vouchers (F0911)" if journal.flat else "JD Edwards' Transaction Journal (R09321)"
    )
    if not told:
        return Look(name, digest, journal, objects, (f"{name}: {what}.",), state, problem)
    otherwise = None if state == SAME_FILE else _dated_otherwise(store, journal)
    said = [f"{name}: {what}.", *journal.notes, *taken,
            *_kept_said(store, journal, learned, state == SAME_FILE, otherwise)]  # fmt: skip
    if journal.flat:  # (a pull's amounts written without their decimal point, J-67: said, never changed)
        lines = ({"amount": line.amount, "company": voucher.company} for voucher in journal.vouchers
                 for line in voucher.lines)  # fmt: skip
        amounts = jde_raw.Amounts.of(jde_raw.GL_LINES, jde_settings.currencies_of(store))
        said += amounts.add_all(lines, {"amount": "amount", "company": "company"}).said()
    if learned:
        said += [_suppliers_said(store, learned, masters), *_accounts_said(store, learned)]
    brief = _brief(store, journal, learned, otherwise, masters)
    return Look(name, digest, journal, objects, tuple(said), state, problem, brief)


@import_lock.loading
def load(store: Store, data: bytes, name: str, *, trade: Any = None, intercompany: Any = None, tax: Any = None,
         retainage: Any = None, anyway: bool = False, actor: str | None = None, once: bool = False,
         gl_dates: Sequence[str] | None = None, pull: tuple[dict[str, tuple[str, ...]], list[str]] | None = None,
         result: dict[str, Any] | None = None, day_first: bool | None = None,
         masters: Masters | None = None, learn: bool = True, told: bool = True) -> tuple[str, list[str]]:  # fmt: skip
    """Look at the journal file ``data`` (``look``) and keep it. Returns (what was done, what to say, a line each:
    the summary, then what was done or why nothing was). What was done: ``DONE`` (loaded); ``SAME_FILE`` (this very
    file is loaded already: nothing to do); ``DIFFERS`` (not loaded: the lines read do not add up to the report's
    total, and ``anyway`` was not given); ``REFUSED`` (not loaded, for the reason said); ``NOTHING_KEPT`` (``told``
    False: a pull's chunk of rows left out alone, ``result`` what was left out). The objects a journal was loaded with
    are saved for the next one; of a file with its payable lines left out, which has no line to say them
    by, the payable objects saved stay unless given (B-2749), and of one with no tax line (a refresh's few lines) the
    tax objects (B-3337). ``once``: a pull's chunk (``Store.import_journal``'s,
    B-3175), each voucher kept once, its lines merged into those kept of it (``jr.merged_voucher``, B-3259);
    ``gl_dates``: the pull's G/L dates its order is told from, ``day_first``, ``pull`` its objects (``look``'s);
    ``result``: given what the store's load returned (``Store.import_journal``'s), when it loaded, and what the reader
    left out, of this very file loaded before too (B-3504); ``masters``,
    ``told``: ``look``'s. Once loaded, what is worked out of the journal as a whole is worked out again and kept
    (``learned``), but for a pull's chunk (``once``) or with ``learn`` False: its caller does it once."""
    seen = look(store, data, name, trade=trade, intercompany=intercompany, tax=tax, retainage=retainage,
                gl_dates=gl_dates, pull=pull, day_first=day_first, masters=masters, told=told)  # fmt: skip
    said = list(seen.said)
    if seen.state == SAME_FILE:
        if result is not None and seen.journal is not None:  # (what it left out, as the first load said: B-3504)
            result |= {key: getattr(seen.journal, key) for key in LEFT}
        return SAME_FILE, [*said, *_kept_kind(store, said), seen.problem]
    if not told and seen.state == REFUSED and seen.journal is not None and not seen.journal.vouchers:
        if seen.journal.left_out:  # (a pull's chunk of rows left out alone: B-3485, B-3486)
            if result is not None:
                result |= {key: getattr(seen.journal, key) for key in LEFT}
            return NOTHING_KEPT, [*said, f"Not loaded: {seen.problem}"]  # (the pull's when no chunk kept any, B-3495)
    if seen.journal is None or seen.state == REFUSED or (seen.state == DIFFERS and not anyway):
        return seen.state, [*said, f"Not loaded: {seen.problem}"]
    if result is not None:  # (its rows of JD Edwards' automatic entries left out, J-90; of a key twice, B-3325; and
        # the others it left out)
        result |= {key: getattr(seen.journal, key) for key in LEFT}
    if not seen.journal.vouchers and not seen.journal.voided:
        if not seen.journal.automatic:
            return DONE, [*said, OTHER_LEDGERS]
        ledgers = " or of another ledger than the actual amounts (AA)" if seen.journal.other_ledgers else ""
        return DONE, [*said, AUTOMATIC_ONLY.format(ledgers=ledgers)]

    def merge(voucher: jr.Voucher, kept: list[dict[str, Any]]) -> jr.Voucher | None:
        return jr.merged_voucher(voucher, [jr.Line(**line) for line in kept], seen.objects["intercompany"],
                                 seen.objects["retainage"])  # fmt: skip

    try:
        loaded = store.import_journal(seen.journal, source_name=name, source_hash=seen.hash, actor=actor,
                                      objects=seen.objects,
                                      dates_read="day first" if seen.journal.day_first else "month first",
                                      once=once, merge=merge if once else None)  # fmt: skip
    except ValueError as exc:
        return REFUSED, [*said, f"Not loaded: {exc}"]
    if result is not None:
        result.update(loaded)
    if seen.journal.vouchers:  # (only voids: no line to tell the payable and tax objects by)
        objects = seen.objects
        if jr.payable_left_out(seen.journal):
            saved = store.journal_objects()
            objects = {**objects, **{kind: saved[kind] for kind, given in (("trade", trade),
                                                                          ("intercompany", intercompany))
                                     if given is None}}  # fmt: skip
        if tax is None and not any(line.kind == jr.TAX for v in seen.journal.vouchers for line in v.lines):
            # (no line to say it by: a refresh's; or the AAIs', used for it with none saved, kept: B-3400)
            objects = {**objects, "tax": store.journal_objects()["tax"] or aai_tax(store)}
        store.save_journal_objects(**objects, actor=actor)
    if learn and not once:
        learned(store)
    return DONE, [*said, *_kept_kind(store, said), loaded_line(loaded)]


def _kept_kind(store: Store, said: list[str]) -> list[str]:
    """``KEPT_KIND`` when a load said ``NO_TAX_OBJECT`` and past coding is kept with no tax object saved."""
    return [KEPT_KIND] if f"  {NO_TAX_OBJECT}" in said and kept_without_tax(store) else []


def learned(store: Store) -> None:
    """What is worked out of the past coding as a whole, worked out again and kept in the database for every process
    once it changed (a load, a refresh, a file forgotten): what the supplier prior reads of it
    (``supplier_prior.learn``) and What is loaded's counts of its lines (``Store.loaded_counts``), so the first look
    after it costs what the next one does."""
    supplier_prior.learn(store)
    store.loaded_counts(loaded.JOURNAL)


def loaded_line(result: dict[str, Any]) -> str:
    """What a load did, in one sentence (``Store.import_journal``'s result)."""
    said = (f"Loaded {result['name']}: {plural(result['vouchers'], 'voucher')} and "
            f"{plural(result['lines'], 'line')} kept, {plural(result['learned_lines'], 'coding line')} to learn "
            "from")  # fmt: skip
    if result["already"]:
        said += (f"; {plural(result['already'], 'voucher')} already there from another file "
                 f"({'it is' if result['already'] == 1 else 'they are'} not counted twice)")  # fmt: skip
    if result.get("kept_before"):  # (a pull's chunk, B-3175)
        said += (f"; {plural(result['kept_before'], 'voucher')} kept from an earlier load with the same lines: not "
                 "stored again")  # fmt: skip
    if result.get("replaced"):  # (its lines merged into those kept by their number, B-3259)
        one = result["replaced"] == 1
        said += (f"; {plural(result['replaced'], 'voucher')} kept before {'has' if one else 'have'} lines changed "
                 f"since: each line pulled takes the place of the line kept of its number, and "
                 f"{'its' if one else 'their'} other lines stay (a voucher without line numbers is replaced "
                 "whole)")  # fmt: skip
    if result.get("kept_as_was"):  # (B-3259)
        one = result["kept_as_was"] == 1
        said += (f"; {plural(result['kept_as_was'], 'voucher')} with fewer lines than kept that "
                 f"{'does' if one else 'do'} not add up to nothing, or whose lines would no longer balance with "
                 f"those kept, not taken: what was kept is as it was")  # fmt: skip
    if result.get("unlearned"):  # (B-3107)
        one = result["unlearned"] == 1
        said += (f"; {plural(result['unlearned'], 'voucher')} kept from an earlier file {'is' if one else 'are'} "
                 f"voided in this one: {'it is' if one else 'they are'} no longer learned from")  # fmt: skip
    if result.get("voided_before"):
        one = result["voided_before"] == 1
        said += (f"; {plural(result['voided_before'], 'voucher')} voided in a file loaded before: "
                 f"{'it is' if one else 'they are'} not learned from")  # fmt: skip
    return said + "."


def twice_said(store: Store, said: Sequence[str] = ()) -> list[str]:
    """``said`` and ``TWICE`` of the printed journals whose vouchers the G/L lines loaded hold too, each counted
    twice (``Store.journal_printed_twice``), in place of a ``TWICE`` said before (a table of two reports, said once);
    nothing more when there are none."""
    said = [line for line in said if TWICE_SAID not in line]
    files = store.journal_printed_twice()
    if not files:
        return said
    count = sum(f["twice"] for f in files)
    named = "; ".join(f"journal {f['id']}, {f['name']}" + (f": {f['twice']:,}" if len(files) > 1 else "")
                      for f in files)  # fmt: skip
    return [*said, TWICE.format(vouchers=plural(count, "voucher"), are="is" if count == 1 else "are", files=named,
                                ids=", then ".join(str(f["id"]) for f in files))]  # fmt: skip


def listed(store: Store) -> list[str]:
    """The journals loaded, a line each, then ``twice_said``."""
    files = store.journal_files()
    if not files:
        return ["No journal is loaded."]
    said = [f"{plural(len(files), 'journal')} loaded:"]
    for f in files:
        counted = "" if f["counted"] == f["vouchers"] else f" ({f['counted']:,} of them in no other file)"
        said.append(f"  {f['id']}: {f['name']}, G/L dates {f['first_date']} to {f['last_date']}, "
                    f"{plural(f['vouchers'], 'voucher')}{counted}, {plural(f['learned_lines'], 'coding line')} "
                    f"to learn from, loaded {f['loaded_at'].replace('T', ' ')[:16]}"
                    f"{' by ' + f['loaded_by'] if f['loaded_by'] else ''}.")  # fmt: skip
    return said + twice_said(store)


@import_lock.loading
def forget(store: Store, which: str, actor: str | None = None) -> tuple[bool, str]:
    """Forget the journal file numbered ``which`` (``listed``), or every one for "all": (done or not, what to say).
    What is worked out of the journal as a whole is then worked out again and kept (``learned``). Holds the lock of
    the loads, which read what it removes (D-399)."""
    if which.strip().lower() == "all":
        removed = store.forget_journals(actor=actor)
        learned(store)
        return True, f"Forgot every journal: {plural(removed, 'voucher')} removed."
    found = next((f for f in store.journal_files() if str(f["id"]) == which.strip()), None)
    if found is None:
        return False, f"There is no journal numbered {which}. `journal list` shows the ones loaded."
    removed = store.forget_journal(found["id"], actor=actor)
    learned(store)
    return True, f"Forgot {found['name']}: {plural(removed, 'voucher')} removed."


def add_parser(sub: Any) -> None:
    p = sub.add_parser("journal", help="Past invoice coding from JD Edwards' Transaction Journal (R09321 saved as "
                       "CSV): import, list, forget")  # fmt: skip
    p.add_argument("action", choices=["import", "list", "forget"])
    p.add_argument("target", nargs="?", default=None, metavar="FILE|ID|all",
                   help="import: the journal's CSV file; forget: a journal's number (journal list), or "
                   "all")  # fmt: skip
    for name, words in NAMES.items():
        otherwise = "worked out from the file" if name in GUESSED else "none"
        p.add_argument(f"--{name}", nargs="*", default=None, metavar="OBJ",
                       help=f"import: the {words} object accounts (their lines are not AP's coding). Left out: the "
                       f"ones saved with the last journal, else {otherwise}")  # fmt: skip
    p.add_argument("--anyway", action="store_true",
                   help="import: load the file though its lines do not add up to the report's Grand Total")  # fmt: skip
    p.add_argument("--dry-run", action="store_true", help="import: say what would be loaded, and load nothing")


def _import(args: argparse.Namespace, store: Store) -> int:
    if not args.target:
        print("Name the journal's file: journal import FILE.", file=sys.stderr)
        return 2
    path = Path(args.target)
    if not path.is_file():
        print(f"There is no file {path}. Nothing was loaded.", file=sys.stderr)
        return 1
    given = {name: getattr(args, name) for name in NAMES}
    data = path.read_bytes()
    # (the G/L lines as a table: their dates in the order kept, a file showing the other refused, B-3273, B-3303)
    read = jde_dates.look_csv(store, "gl_lines", data)
    if read.refused:
        print(read.refused + jde_dates.ELSEWHERE_ANYWAY, file=sys.stderr)
        return 1
    day_first = read.given("gl_date")
    if args.dry_run:
        seen = look(store, data, path.name, **given, day_first=day_first)
        state, said = seen.state, [*seen.said, *([seen.problem] if seen.problem else []), *read.said]
        said.append("Nothing was loaded (--dry-run).")
    else:  # (with their line numbers: merged by line into the documents kept, as the page's card does, B-3293)
        state, said = load(store, data, path.name, **given, anyway=args.anyway, actor=ACTOR, day_first=day_first,
                           once=jr.numbered_lines(data))  # fmt: skip
        if state == DIFFERS:
            said.append("To load it anyway, add --anyway.")
        elif state == DONE:
            jde_dates.keep(store, read)
            said += read.said + twice_said(store)
    for line in said:
        write_line(line)
    return 1 if state == REFUSED or (state == DIFFERS and not args.dry_run) else 0


def main(args: argparse.Namespace) -> int:
    store = Store(args.db)
    if args.action == "import":
        return _import(args, store)
    if args.action == "list":
        for line in listed(store):
            print(line)
        return 0
    if not args.target:
        print("Name the journal to forget: its number (journal list), or all.", file=sys.stderr)
        return 2
    done, said = forget(store, args.target, actor=ACTOR)
    print(said, file=sys.stdout if done else sys.stderr)
    return 0 if done else 1
