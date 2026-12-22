"""How the reading did (/reading-report): the approved invoices as read against what the person approved, on this
computer only, and the version to pass on, counts only (/reading-report/counts.txt). What is counted, and how:
``ap_coder/erp/reading_report.py``.

One person's own computer only: a company server answers 404. Nothing is sent: the person copies the counts or saves
them.
"""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from ap_coder.erp import reading_report
from ap_coder.erp.reading_report import FEWEST, LABELS, LEFT, MARKED, OUTCOMES, SILENT, counts_text, share
from ap_coder.web.core import get_store, page_router, render, server_mode
from ap_coder.web.files import download
from ap_coder.web.pages.time_saved import spell

router = page_router()  # each plain handler: one connection a request

TONES = {SILENT: "err", MARKED: "warn", LEFT: "gray"}


def _own_computer(request: Request) -> None:
    if server_mode(request):
        raise HTTPException(404, "There is no such page.")


@router.get("/reading-report", response_class=HTMLResponse)
def reading_report_page(request: Request) -> HTMLResponse:
    _own_computer(request)
    report = reading_report.compute(get_store(request))
    return render(request, "reading_report.html", "reading_report", title="How the reading did", r=report,
                  labels=LABELS, outcomes=OUTCOMES, tones=TONES, fewest=FEWEST, share=share, spell=spell,
                  silent=sum(count[SILENT] for count in report["fields"].values()),
                  text=counts_text(report))  # fmt: skip


@router.get("/reading-report/counts.txt")
def reading_report_counts(request: Request) -> Response:
    _own_computer(request)
    text = counts_text(reading_report.compute(get_store(request)))
    return download(text.encode("utf-8"), "ap_coder_reading_counts.txt", "text/plain; charset=utf-8")
