"""Time saved (/time-saved): the demo's before and after, reached from Exports once a batch is made. The figures and
what each rests on: ``ap_coder/erp/time_saved.py``.

Only in a demo (``shown``): anywhere else the page and its POSTs answer 404, and the review screen times nobody.
"""

from __future__ import annotations

import math
from dataclasses import fields
from typing import Any

from fastapi import Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

from ap_coder.core import ui
from ap_coder.erp import time_saved
from ap_coder.erp.time_saved import SOURCES, Assumptions
from ap_coder.ops.safety import demo_folder
from ap_coder.web.core import data_dir, done, get_store, one_connection, page_router, posted_form, refuse, render
from ap_coder.web.core import server_mode as on_server

router = page_router()  # each plain handler: one connection a request

MOST_SECONDS = 3600.0  # an assumption is at most an hour
DAY_SECONDS = 86400.0  # a visit to the review screen, at most a day


def shown(request: Request) -> bool:
    """Whether this is a demo (scripts/demo.bat: AP_DEMO=1 and a data folder of its own), never a company server."""
    return not on_server(request) and demo_folder(data_dir(get_store(request)))


def _demo_only(request: Request) -> None:
    if not shown(request):
        raise HTTPException(404, "There is no such page.")


def spell(seconds: float, about: bool = False) -> str:
    """A time in words: "42 seconds", "3 min 5 s"; ``about`` (an estimate): to ten seconds, never rounded up."""
    whole = int(seconds) if about else round(seconds)
    if about and whole >= 10:
        whole -= whole % 10
    minutes, rest = divmod(int(whole), 60)
    if not minutes:
        return ui.plural(rest, "second")
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def measured(seconds: float) -> str:
    """A measured time in words, to the next whole second: never said as less than it was (D-447)."""
    return spell(math.ceil(round(seconds, 3)))  # (round: the sum of the reading's parts is no whole second more)


def spell_range(low: float, high: float) -> str:
    """An estimate from ``low`` to ``high`` seconds in words: "1 min to 1 min 40 s"; one time when both read alike."""
    first, last = spell(low, True), spell(high, True)
    return first if first == last else f"{first} to {last}"


@router.get("/time-saved", response_class=HTMLResponse)
def time_saved_page(request: Request) -> HTMLResponse:
    _demo_only(request)
    store = get_store(request)
    a = Assumptions.load(store)
    boxes = [{"name": name, "label": label, "source": source, "value": getattr(a, name)}
             for name, (label, source) in SOURCES.items()]  # fmt: skip
    return render(request, "time_saved.html", "time_saved", title="Time saved", s=time_saved.compute(store, a),
                  boxes=boxes, changed=a != Assumptions(), spell=spell, spell_range=spell_range, measured=measured,
                  idle=time_saved.IDLE_SECONDS, text_keys=time_saved.TEXT_KEYS)  # fmt: skip


@router.post("/time-saved/assumptions")
async def save_assumptions(request: Request) -> JSONResponse:
    form = await posted_form(request)
    return await run_in_threadpool(_save_assumptions, request, form)


@one_connection
def _save_assumptions(request: Request, form: Any) -> JSONResponse:
    _demo_only(request)
    values = {}
    for f in fields(Assumptions):
        try:
            values[f.name] = float(str(form.get(f.name) or "").strip())
        except ValueError:
            values[f.name] = math.nan
        if not 0 <= values[f.name] <= MOST_SECONDS:  # (nor "nan")
            return refuse(f"{SOURCES[f.name][0]}: enter a number of seconds from 0 to {MOST_SECONDS:g}.")
    Assumptions(**values).save(get_store(request))
    return done(request, "/time-saved", "Assumptions saved: the estimate is worked out again.")


@router.post("/time-saved/open/{invoice_id:int}")
def add_open_time(request: Request, invoice_id: int, visit: str = Form(""), seconds: float = Form(0)) -> JSONResponse:
    """How long the review screen of an invoice has been open so far, in this visit (static/js/time_open.js)."""
    _demo_only(request)
    store = get_store(request)
    if not visit.isdigit() or not 0 <= seconds <= DAY_SECONDS or store.get_invoice(invoice_id) is None:
        return refuse("Not a time on the review screen.")
    time_saved.add_open_time(store, invoice_id, visit, seconds)
    return JSONResponse({"ok": True})
