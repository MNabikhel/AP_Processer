"""The live demo (scripts/demo.bat, scripts/demo.command, docs/DEMO_RUN_SHEET.md): one path on made-up invoices, ready
to give as the data folder opens. Nothing in it is prepared: the sample PDFs go through the import queue and are read,
coded and checked as any invoice is. What is made up is said on the page: the invoices, and the sample history (past
lines of the same suppliers, ``samples/live_demo_history.csv``) loaded where a company loads its own past coding, which
is where the suggested accounts come from.

``begin`` sets up a new demo data folder (``web.core.first_run``), ``write_samples`` writes the PDFs to read, dated in
the last few days, ``start_again`` puts the folder back as ``begin`` left it.
"""

from __future__ import annotations

import csv
import datetime as dt
import os
import re
from pathlib import Path
from typing import Any

from ..core.paths import PROJECT_DIR
from ..core.store import APPROVED, REVIEW, Store, load_sample_setup, load_sample_vendor_master

SAMPLES = PROJECT_DIR / "samples"
HISTORY_FILE = SAMPLES / "live_demo_history.csv"
SETTING = "live_demo"  # "1": this data folder is the live demo's
ACTOR = "the live demo"
START = "demo-start"  # the label of the backup of the folder as ``begin`` left it (``start_again``)
PROVINCE = "ON"  # the made-up buyer's (Fabrikam Canada Ltd., Mississauga)

# The sample invoices, each with how many days ago it is dated in the demo. The line to correct is PO-77120's monitor:
# nothing in the sample history is like it.
FIRST = {
    "pacific_BC_GST_PST_PO-77120": 6,
    "northwind_ON_HST_NW-2026-0912": 5,
    "chinook_AB_GST_CCO-26-10418": 4,
    "laurentides_QC_TPS_TVQ_SIL-4471": 7,
    "montroyal_QC_TPS_TVQ_ACMR-2026-1187": 3,
    "harbourview_NS_HST_HPS-2026-0347": 0,  # payable on receipt
    "prairie_SK_GST_PST_PNS-104882": 8,
    "redriver_MB_GST_RST_RRO-55821": 2,
}
NEXT = {"demo_day/pacific_BC_GST_PST_PO-77311": 0}  # the same supplier's next invoice, once PO-77120 is approved
CORRECTED, FOLLOWS = "PO-77120", "PO-77311"
# Two of the four pictures in samples/harder (D-450), offered once the path is done: chosen before any was read, the two
# hardest. Read as they are: the date is part of the picture.
HARDER = {"poor_scan_TW-6093.pdf": "a poor scan", "phone_photo_LV-3387.jpg": "a phone photo taken at an angle"}

_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
       "December")  # fmt: skip
_FR = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
       "décembre")  # fmt: skip
# The ways the samples print a date: 2026-10-05, September 30, 2026, 22 septembre 2026.
_DATE = re.compile(
    rf"(?P<iso>\d{{4}}-\d\d-\d\d)|(?P<en>{'|'.join(_EN)}) (?P<en_day>\d{{1,2}}), (?P<en_year>\d{{4}})"
    rf"|(?P<fr_day>\d{{1,2}}) (?P<fr>{'|'.join(_FR)}) (?P<fr_year>\d{{4}})"
)
# The lines that print the invoice's own dates; any other date on a page is part of what was sold, or of a rule.
_DATED_LINE = re.compile(r"(?i)^(?:invoice date|date|due date|échéance|date de facturation)\s*:")


def begin(store: Store) -> None:
    """A new data folder made the live demo's: the sample GL accounts, tax setup and vendor list, the sample history
    learned from, the short menu; then a backup of it, which ``start_again`` puts back."""
    from ..ai import history  # (not as every page's module loads: it brings the reports with it)

    load_sample_setup(store, cost_centers=False, actor=ACTOR)
    load_sample_vendor_master(store)
    with HISTORY_FILE.open(encoding="utf-8", newline="") as fh:
        records = list(csv.DictReader(fh))
    rows, _ = history.rows_from_records(records, history.map_columns(list(records[0])))
    store.import_history(rows, actor=ACTOR)
    store.set_setting("our_province", PROVINCE, actor=ACTOR)
    store.set_setting(SETTING, "1")
    store.backup_now(START)


def models_off(store: Store) -> bool:
    """Whether AP Coder asks no model of LM Studio's: in the live demo, so that it goes the same on every laptop;
    ``AP_DEMO_MODELS=1`` (the release check on a laptop with the models) asks them all the same."""
    return store.get_setting(SETTING) == "1" and os.environ.get("AP_DEMO_MODELS", "").strip() != "1"


def _date_of(found: re.Match[str]) -> dt.date:
    if found["iso"]:
        return dt.date.fromisoformat(found["iso"])
    if found["en"]:
        return dt.date(int(found["en_year"]), _EN.index(found["en"]) + 1, int(found["en_day"]))
    return dt.date(int(found["fr_year"]), _FR.index(found["fr"]) + 1, int(found["fr_day"]))


def _printed(date: dt.date, like: re.Match[str]) -> str:
    if like["iso"]:
        return date.isoformat()
    if like["en"]:
        return f"{_EN[date.month - 1]} {date.day}, {date.year}"
    return f"{date.day} {_FR[date.month - 1]} {date.year}"


def dated(pdf: Path, on: dt.date) -> bytes:
    """The sample ``pdf`` with its invoice date printed as ``on``, and its due date moved by as many days: the samples
    are dated 2026, and would all read as overdue. Everything else on its pages is as it was."""
    import pymupdf

    with pymupdf.open(pdf) as doc:
        page = doc[0]
        spans = [span for block in page.get_text("dict")["blocks"] for line in block.get("lines", ())
                 for span in line["spans"]]  # fmt: skip
        lines = [(span, found) for span in spans
                 if _DATED_LINE.match(span["text"]) and (found := _DATE.search(span["text"]))]  # fmt: skip
        moved = on - _date_of(lines[0][1])  # the invoice's date is printed before its due date
        for span, _ in lines:
            left, _, right, _ = span["bbox"]
            baseline = span["origin"][1]
            page.add_redact_annot(pymupdf.Rect(left, baseline - span["size"] / 2, right, baseline), fill=False)
        page.apply_redactions()
        for span, found in lines:
            text = _DATE.sub(_printed(_date_of(found) + moved, found), span["text"], count=1)
            page.insert_text(span["origin"], text, fontsize=span["size"], fontname="helv")
        return doc.tobytes(garbage=3, deflate=True, no_new_id=True)


def samples(which: dict[str, int], today: dt.date | None = None) -> list[tuple[str, bytes]]:
    """The invoices of ``which`` (``FIRST`` or ``NEXT``), each as (file name, PDF), dated in the days up to today."""
    today = today or dt.date.today()
    return [(f"{Path(stem).name}.pdf", dated(SAMPLES / f"{stem}.pdf", today - dt.timedelta(days=ago)))
            for stem, ago in which.items()]  # fmt: skip


def harder_samples() -> list[tuple[str, bytes]]:
    """The pictures of ``HARDER``, each as (file name, content)."""
    return [(name, (SAMPLES / "harder" / name).read_bytes()) for name in HARDER]


def harder_in(store: Store) -> list[dict[str, Any]]:
    """The invoices read from ``HARDER``, each with what its picture is (``paper``). A photo is a PDF once read."""
    paper = {Path(name).stem: what for name, what in HARDER.items()}
    return [{**i, "paper": paper[stem]} for i in store.list_invoices()
            if (stem := Path(i["file_name"]).stem) in paper]  # fmt: skip


def offers_harder(store: Store) -> bool:
    """Whether the two pictures can be added: only once the path is done and nothing is being read, so they never hold
    it up, once, and where a picture can be read at all."""
    from ..capture.layout import ocr_available

    return (step(store) == "done" and not harder_in(store) and not any(store.imports_open().values())
            and ocr_available())  # fmt: skip


def step(store: Store) -> str:
    """How far the demo is: "add" (the sample invoices are not in yet), "review" (the invoice to
    correct is not approved yet), "next" (the supplier's next invoice can be added), "check" (it is in, not approved
    yet) or "done"."""
    status = {i["invoice_number"]: i["status"] for i in store.list_invoices()}
    if CORRECTED not in status:
        return "add"
    if FOLLOWS in status:
        return "check" if status[FOLLOWS] == REVIEW else "done"
    return "next" if status[CORRECTED] == APPROVED else "review"


def start_again(store: Store, actor: str) -> None:
    """The demo as ``begin`` left it: its invoices, approvals, exports and what it learned gone (moved aside in the
    data folder's backups, as every restore does). ValueError when the starting point is not there any more."""
    first = sorted(store.backup_dir().glob(f"ap_coder-*-{START}.db"))
    if not first:
        raise ValueError("the demo's starting point is not in its backups folder: close AP Coder, delete the "
                         f"{store.path.parent.name} folder and start the demo again")  # fmt: skip
    store.restore_state(first[0], keep_accounts=True, actor=actor)
