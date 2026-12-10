"""How AP Coder reads every invoice, the same way each time, and how each reader is doing right now.

There is one way to read an invoice, with nothing to choose:

1. the PDF's own text layer where the page has one, local OCR (two engines) where it has not (scans, photos; a
   picture is made into a PDF when it comes in); the table finder finds the line table on each page, and its words
   are read as the line items;
2. the page reader, OvisOCR2 in LM Studio, reads every page of every invoice (digital PDFs too) as an independent
   second reader, found in LM Studio on its own and checked by its own self-test before it is trusted;
3. the rule reader, the supplier's learned template and the business checks (totals, tax, GST/HST number, vendor
   master, purchase order, duplicates, bank account);
4. no invoice is approved without a person before every reader has read it.

``reading_status`` is what the Settings page, the doctor and the banner on Add invoices and To review show
(``web/pages`` ``BANNER_PAGES``; not the invoice screen, B-467).
"""

from __future__ import annotations

import importlib.util
import logging
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

OK, WARN, OFF = "ok", "warn", "off"
TESTING = "testing"  # loaded and working, testing itself before it is trusted (nothing is wrong)
OPTIONAL = "optional"  # an optional part that is simply not set up here (nothing is wrong)
WAITING = "waiting"  # LM Studio isn't running: start it, then Check again (the first step of the Quick start)
START_LM_STUDIO = "Start LM Studio (Developer tab → Start server), then press Check again."

PDF_TEXT, OCR, TABLE_FINDER, PAGE_READER, RULES, TEMPLATES, CHECKS, GL_MODEL, REVIEWER = (
    "PDF text layer", "OCR (two engines)", "Table finder", "Page reader (OvisOCR2)", "Rule reader",
    "Supplier templates", "Business checks", "GL coding model", "AI reviewer",
)  # fmt: skip
AZURE_DI = "Azure Document Intelligence"  # the optional cloud reader, listed only while it is on (D-245)


CHECKS_DETAIL = ("Totals add up, tax at the official rate, GST/HST and QST numbers, vendor master, purchase order, "
                 "duplicates and bank account, on every invoice.")  # fmt: skip


@dataclass
class ReaderLine:
    """One row of "How AP Coder reads every invoice"."""

    name: str  # "PDF text layer", "OCR (two engines)", "Page reader (OvisOCR2)", "Rule reader", ...
    state: str  # OK | WARN | OFF
    detail: str  # plain English: what it does, or what is wrong and what to do


@dataclass
class ReadingStatus:
    readers: list[ReaderLine] = field(default_factory=list)
    page_reader_model: str = ""  # LM Studio key of OvisOCR2; "" when LM Studio has none
    page_reader_ready: bool = False  # found, LM Studio answers, and its self-test passed
    self_test: str = "no model"  # "passed" | "failed" | "running" | "pending" | "no model"
    self_test_detail: str = ""  # plain English: when it passed, what failed, how far along it is
    queue: int = 0  # invoices to review waiting for the page reader
    queue_closed: int = 0  # approved, rejected or exported invoices it still reads, to score itself (nobody waits)
    eta_minutes: float | None = None  # until the queue is read, when there is a measured page time
    figures_agree: float | None = None  # share of figures it read as the PDF's text layer has them (digital PDFs)
    figures_count: int = 0  # figures behind ``figures_agree``
    banner: str = ""  # a one-line warning at the top of Add invoices and To review ("" when all is well)
    lm_studio: bool = False  # LM Studio (or another local model server) answers
    refused: str = ""  # its address isn't contacted by this offline build: why, and what to set
    gl_model: str = ""  # the chat model that suggests GL accounts ("" when none answers)
    reviewer_paused: str = ""  # the AI reviewer paused itself: why, and what to do ("" while it goes on)

    def reader(self, name: str) -> ReaderLine | None:
        """The row named ``name`` (one of the names above), or None."""
        return next((line for line in self.readers if line.name == name), None)


def reading_status(settings: Any, store: Any, *, use_cache: bool = True) -> ReadingStatus:
    """Each reader's state now. Never raises: a reader that cannot be asked is shown as such. Quick: LM Studio is
    asked through the same short-lived cache as the rest of AP Coder (``use_cache=False`` asks it afresh)."""
    out = ReadingStatus()
    reader_line = _page_reader(settings, store, use_cache, out)
    out.readers = [
        ReaderLine(PDF_TEXT, OK, "Digital PDFs: the PDF's own text, exact, with each word's place on the page."),
        _safe(OCR, _ocr),
        _safe(TABLE_FINDER, _table_finder),
        reader_line,
        ReaderLine(RULES, OK, "Reads every field from labels, patterns and positions, in English and French."),
        _safe(TEMPLATES, lambda: _templates(store)),
        ReaderLine(CHECKS, OK, CHECKS_DETAIL),
        _safe(GL_MODEL, lambda: _gl_model(settings, use_cache, out)),
    ]
    out.readers.append(_safe(REVIEWER, lambda: _reviewer(store, out)))  # after the chat model's row
    try:
        azure = _azure_di(settings, store)
    except Exception as exc:  # noqa: BLE001 - not known to be on: no line, as while it is off
        log.debug("reading status: %s not checked (%s)", AZURE_DI, exc)
        azure = None
    if azure is not None:  # only once an Admin switched it on (D-245)
        out.readers.append(azure)
    _queue(settings, store, out)
    out.banner = _banner(out)
    return out


def _azure_di(settings: Any, store: Any) -> ReaderLine | None:
    """The optional cloud reader (D-245): None while it is off (nothing is sent: no line at all); otherwise whether
    it is reached, and when it isn't, that invoices are read on this computer."""
    from . import azure_check

    if store is None:
        return None
    cfg = azure_check.load_settings(store, settings)
    if not cfg.enabled:
        return None
    state, why = azure_check.status(cfg)
    if state != azure_check.READY:
        return ReaderLine(AZURE_DI, WARN, f"Switched on, but nothing is sent: {why}")
    down = azure_check.outage_line(store)
    if down:
        return ReaderLine(AZURE_DI, WARN, down)
    which = "every invoice" if cfg.mode == azure_check.ALL else "the invoices AP Coder is unsure of"
    return ReaderLine(AZURE_DI, OK, f"Reads {which} alongside AP Coder's own readers; only {cfg.host} is "
                                    "contacted.")  # fmt: skip


def _safe(name: str, make: Any) -> ReaderLine:
    try:
        return make()
    except Exception as exc:  # noqa: BLE001 - a status page never fails
        log.debug("reading status: %s not checked (%s)", name, exc)
        return ReaderLine(name, WARN, f"Not checked ({type(exc).__name__}).")


def _ocr() -> ReaderLine:
    """The two local OCR engines (PP-OCRv4 and PP-OCRv5), found without loading them."""
    from ..ops import offline

    v4 = offline.ppocrv4_installed()
    v5 = offline.ppocrv5_ready()  # as capture checks it: each file's SHA-256 (hashed once a file version)
    photos = "" if importlib.util.find_spec("pillow_heif") else " iPhone photos (HEIC) need the photo add-on too."
    if v4 and v5:
        return ReaderLine(OCR, WARN if photos else OK, "Scans and photos: two OCR models read each page on this "
                                                       f"computer, in seconds.{photos}")  # fmt: skip
    if v4:
        return ReaderLine(OCR, WARN, f"Scans and photos: one OCR model only. {offline.ppocrv5_repair()}{photos}")
    if v5:
        return ReaderLine(OCR, WARN, "Scans and photos: one OCR model only (the second comes with the offline "
                                     f"bundle's models folder: double-click APProcessor again).{photos}")  # fmt: skip
    return ReaderLine(OCR, OFF, "Not installed: scans and photos can't be read on this computer (digital PDFs can). "
                                "Double-click APProcessor again: it installs OCR.")  # fmt: skip


def _table_finder() -> ReaderLine:
    """The layout model that finds the line table on each page (capture/table_finder.py), found without loading it."""
    from ..ops import offline

    if not offline.onnxruntime_installed():
        return ReaderLine(TABLE_FINDER, OFF, "Not installed: it needs the OCR add-on (ONNX Runtime). Line items "
                                             "are read from the words under the column headings. Double-click "
                                             "APProcessor again.")  # fmt: skip
    if offline.table_finder_path() is None:
        if not offline.from_bundle():  # set up from the code alone: the model only comes with the offline bundle
            return ReaderLine(TABLE_FINDER, OPTIONAL, "Not set up: its model comes with the offline bundle's models "
                                                      f"folder ({offline.TABLE_FINDER_NAME}). Line items are read from "
                                                      "the words under the column headings.")  # fmt: skip
        return ReaderLine(TABLE_FINDER, WARN, "Missing: its model comes with the offline bundle's models folder "
                                              f"({offline.TABLE_FINDER_NAME}). Until it is there, line items are read "
                                              "from the words under the column headings, as before.")  # fmt: skip
    return ReaderLine(TABLE_FINDER, OK, "Finds the line table on every page (a small layout model, on this computer): "
                                        "line items are read from the words inside it, and compared with OvisOCR2's "
                                        "reading of the same table.")  # fmt: skip


def _templates(store: Any) -> ReaderLine:
    count = int(store.supplier_templates_count()) if store is not None else 0
    if not count:
        return ReaderLine(TEMPLATES, OK, "Learned from each supplier's approved invoices: none yet (learned once "
                                         "AP has approved a few of a supplier's invoices).")  # fmt: skip
    noun = "supplier has" if count == 1 else "suppliers have"
    return ReaderLine(TEMPLATES, OK, f"{count:,} {noun} a template learned from approved invoices: where each field "
                                     "is printed on their invoices.")  # fmt: skip


def _page_reader(settings: Any, store: Any, use_cache: bool, out: ReadingStatus) -> ReaderLine:
    """OvisOCR2: found in LM Studio, and its self-test. Fills the page reader's fields of ``out``."""
    try:
        from .page_reader import reader_status
        from .page_worker import self_test

        status = reader_status(settings, use_cache=use_cache)
        out.lm_studio = bool(status.reachable)
        out.refused = getattr(status, "refused", "")
        if not status.usable:
            out.self_test, out.self_test_detail = "no model", status.note or "OvisOCR2 isn't running in LM Studio."
            if out.refused:  # never asked: its address isn't on this computer or the office network
                return ReaderLine(PAGE_READER, WARN, f"{out.refused} Meanwhile invoices are read by OCR and wait "
                                                     "for a person.")  # fmt: skip
            if not status.reachable:  # nothing broken: LM Studio isn't started yet (B-510)
                said = f"Runs in LM Studio, which isn't running. {START_LM_STUDIO} Meanwhile invoices are read by OCR"
                return ReaderLine(PAGE_READER, WAITING, f"{said} and wait for a person.")
            return ReaderLine(PAGE_READER, OFF, f"{out.self_test_detail} Invoices are read by OCR alone and wait for a "
                                                "person.")  # fmt: skip
        out.page_reader_model = status.model
        out.self_test, out.self_test_detail = self_test(store, status.model) if store is not None else (
            "pending", "Not checked: no database.")  # fmt: skip
    except Exception as exc:  # noqa: BLE001 - a status page never fails
        log.debug("reading status: page reader not checked (%s)", exc)
        out.self_test, out.self_test_detail = "pending", f"Not checked ({type(exc).__name__})."
        return ReaderLine(PAGE_READER, WARN, out.self_test_detail)
    out.page_reader_ready = out.self_test == "passed"
    if out.page_reader_ready:
        return ReaderLine(PAGE_READER, OK, f"Reads every page of every invoice as a second reader, in the background. "
                                           f"{out.self_test_detail}")  # fmt: skip
    if out.self_test in ("pending", "running"):  # loaded and working: the first start's self-test, nothing wrong
        return ReaderLine(PAGE_READER, TESTING, f"Loaded in LM Studio and testing itself. {out.self_test_detail} You "
                                                "can use AP Coder meanwhile: invoices are read by OCR and wait for a "
                                                "person until it passes.")  # fmt: skip
    return ReaderLine(PAGE_READER, WARN, f"{out.self_test_detail} Until it passes, invoices wait for a person.")


def _gl_model(settings: Any, use_cache: bool, out: ReadingStatus) -> ReaderLine:
    """The LM Studio chat model that suggests accounts for lines AP's history doesn't cover (optional)."""
    from .local_llm import address_setting, check_server, refused_said, resolve_provider

    provider = resolve_provider(settings)
    if provider == "azure":
        out.gl_model = settings.openai.deployment
        return ReaderLine(GL_MODEL, OK, f"Azure OpenAI ({settings.openai.deployment}): the internet is allowed on "
                                        "this computer (AP_ALLOW_INTERNET).")  # fmt: skip
    if provider == "off":
        return ReaderLine(GL_MODEL, OPTIONAL, "Not asked: GL accounts come from AP's history and coding rules.")
    status = check_server(settings.llm, use_cache=use_cache)
    out.lm_studio = out.lm_studio or status.reachable
    if status.active:
        out.gl_model = status.model
        detail = f"{status.model} in {status.server}: suggests accounts for lines AP's history and rules don't cover."
        if {"on": True, "off": False}.get(settings.llm.vision, status.vision):
            detail += (" It can see pages, so it also reads each invoice's header from the page images (after the page "
                       "reader, in the background) as one more reader.")  # fmt: skip
        return ReaderLine(GL_MODEL, OK, detail)
    if getattr(status, "refused", ""):  # never asked: why, and what to set
        said = refused_said(status.refused, address_setting(settings, status.base_url))
        out.refused = out.refused or said
        return ReaderLine(GL_MODEL, WARN, f"{said} Meanwhile GL accounts come from AP's history and coding rules.")
    return ReaderLine(GL_MODEL, OPTIONAL, "Optional, not running: GL accounts come from AP's history and coding "
                                          "rules; a line nothing was learned for is left for AP to code.")  # fmt: skip


def _reviewer(store: Any, out: ReadingStatus) -> ReaderLine:
    """The AI reviewer (verifier.py): the chat model checks each invoice against its pages, in the background."""
    from . import verifier

    cfg = verifier.load_settings(store) if store is not None else verifier.ReviewerSettings()
    if not cfg.on:
        return ReaderLine(REVIEWER, OFF, "Off: invoices are approved by a person (or touchless) without it.")
    counts = store.verification_counts() if store is not None else {}
    waiting = counts.get("waiting", 0) + counts.get("verifying", 0)
    tally = ""
    if counts.get("done") or waiting or counts.get("failed"):
        tally = (
            f" So far: {counts.get('agreed', 0)} agreed, {counts.get('disagrees', 0)} read something "
            f"differently, {counts.get('unsure', 0)} not sure, {counts.get('failed', 0)} couldn't be checked; "
            f"{waiting} waiting."
        )
    way = "thinking first" if cfg.thinking else "answering at once (a person approves what it agrees with)"
    how = (f"Checks every invoice against its pages with the chat model, {way}, asked again until it is sure "
           f"(up to {cfg.rounds} rounds and {cfg.minutes:g} min an invoice); no invoice is approved without a person "
           "until it agrees.")  # fmt: skip
    if not out.gl_model and not out.lm_studio and out.refused:  # its address isn't contacted (said above)
        said = "Uses the chat model in LM Studio, whose address this offline build does not contact (see above)."
        return ReaderLine(REVIEWER, WARN, f"{said} Until then invoices wait for a person.{tally}")
    if not out.gl_model and not out.lm_studio:  # nothing broken: LM Studio isn't started yet (B-510)
        said = f"Uses the chat model in LM Studio, which isn't running. {START_LM_STUDIO}"
        return ReaderLine(REVIEWER, WAITING, f"{said} Until then invoices wait for a person.{tally}")
    if not out.gl_model:
        return ReaderLine(REVIEWER, WARN, f"{how} No chat model is running in LM Studio: load Gemma 4 12B; until "
                                          f"then invoices wait for a person.{tally}")  # fmt: skip
    out.reviewer_paused = verifier.pause_notice(verifier.paused(store))
    if out.reviewer_paused:  # it gave no answer in time to reviews in a row: said on the banner too
        return ReaderLine(REVIEWER, WARN, f"{out.reviewer_paused}{tally}")
    return ReaderLine(REVIEWER, OK, f"{how}{tally}")


def _queue(settings: Any, store: Any, out: ReadingStatus) -> None:
    if store is None:
        return
    try:
        from .page_worker import figure_totals, wait_seconds

        out.queue = int(store.page_reads_waiting(still_open=True))  # the invoices a person waits for (B-509)
        out.queue_closed = max(int(store.page_reads_waiting()) - out.queue, 0)  # said as such (B-653)
        seconds = wait_seconds(settings, store, out.page_reader_model) if out.page_reader_model else None
        out.eta_minutes = round(seconds / 60, 1) if seconds is not None else None
        same, seen = figure_totals(store).get("digital", (0, 0))
        out.figures_count = int(seen)
        out.figures_agree = round(same / seen, 4) if seen else None
    except Exception as exc:  # noqa: BLE001 - a status page never fails
        log.debug("reading status: queue not checked (%s)", exc)


def _banner(out: ReadingStatus) -> str:
    """One line for the top of Add invoices and To review (``web/pages`` ``BANNER_PAGES``) while the page reader
    isn't ready; once it is, while the AI reviewer is paused; "" when all is well."""
    if out.page_reader_ready:
        return out.reviewer_paused
    if out.self_test == "no model":
        if not out.lm_studio and out.refused:
            return f"{out.refused} Until then invoices are read by OCR only and wait for a person."
        if not out.lm_studio:
            return "LM Studio isn't running: invoices are read by OCR only and wait for a person."
        return "OvisOCR2 isn't running in LM Studio: invoices are read by OCR only and wait for a person."
    if out.self_test in ("pending", "running"):
        return ("OvisOCR2 is testing itself before it reads invoices (10 to 20 minutes the first time). You can use AP "
                "Coder meanwhile: invoices are read by OCR and wait for a person until it passes.")  # fmt: skip
    return "OvisOCR2 failed its self-test: invoices are read by OCR only and wait for a person (Settings → Reading)."
