"""Purchase orders: import open POs from the ERP; invoices quoting a PO are matched against it.

* ``GET /purchase-orders?q=&status=open|closed|all&po=<key>&shown=``: the list, ``POS_SHOWN`` at a time ("Show more",
  D-162), and one PO's lines with what was ordered, received and billed, and the invoices on it.
* Import: upload (``POST /purchase-orders/upload``), see it and check the columns (``?file=``: its spec,
  ``import_specs.PURCHASE_ORDERS``), import; the blank template (``GET /imports/template/purchase_orders``; the .csv
  one B-2474 took off the page still answers: ``GET /purchase-orders/template.csv``) and the sample POs that go with
  the sample invoices.
* A PO is closed / reopened or deleted (with a confirmation) by POST.
* The amount tolerance (``POST /purchase-orders/tolerance``): the dollars a line's amount may be above its quantity at
  the PO price, beside 2%, and a dollar line's billed above what JD Edwards' receipts say it received
  (``po.amount_tolerance``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from fastapi import File as FileParam
from fastapi import Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ap_coder.coding import po as po_mod
from ap_coder.core import import_lock, ui
from ap_coder.core.safe import parse_amount
from ap_coder.core.store import Store, load_sample_purchase_orders
from ap_coder.erp import jde_settings
from ap_coder.erp.import_specs import PURCHASE_ORDERS
from ap_coder.web.core import (
    done,
    flash_message,
    get_store,
    message,
    one_connection,
    page_router,
    posted_form,
    refuse,
    render,
    reviewer,
    shown_count,
)
from ap_coder.web.files import (
    NO_ROWS,
    SheetError,
    download,
    drop_upload,
    first_rows,
    jde_refusal,
    pick_refusal,
    picked_columns,
    read_upload,
    receive_sheet,
    spec_sheet,
    unpicked,
)

router = page_router()  # each plain handler: one connection a request

STATUS_FILTERS = {"open": "Open", "closed": "Closed", "all": "All"}
POS_SHOWN = 200  # the POs listed at first, and how many more each time ("Show more")


def over_billed(p: dict[str, Any]) -> bool:
    return bool(p["total"]) and p["billed"] > p["total"] * (1 + po_mod.TOTAL_TOLERANCE) + 0.01


def status_pill(p: dict[str, Any]) -> tuple[str, str, str]:
    if p["status"] == po_mod.CLOSED:
        return ("Closed", "gray", "lock")
    if over_billed(p):
        return ("Over-billed", "err", "error")
    if p["total"] and p["billed"] >= p["total"] - 0.01:
        return ("Fully billed", "ok", "check")
    if p["billed"]:
        return ("Partly billed", "info", "hourglass_bottom")
    return ("Open", "violet", "shopping_cart")


def by_currency(pos: list[dict[str, Any]], amount: Callable[[dict[str, Any]], float], hint: str) -> tuple[str, str]:
    """(a tile's figure, its hint) of ``amount`` of each PO, added up in each PO's currency (none: CAD), never across
    them (B-2613): CAD's as before; another currency's said after the hint."""
    sums: dict[str, float] = {}
    for p in pos:
        sums[p["currency"] or "CAD"] = sums.get(p["currency"] or "CAD", 0.0) + amount(p)
    main = "CAD" if "CAD" in sums or not sums else sorted(sums)[0]
    others = " · ".join(f"{ui.money(t)} {c}" for c, t in sorted(sums.items()) if c != main)
    figure = ui.money(sums.get(main, 0.0)) + ("" if main == "CAD" else f" {main}")
    return figure, hint + (f" · plus {others}" if others else "")


def qty(value: float | None) -> str:
    return "—" if value is None else po_mod._qty(value)


def missing_columns(chosen: dict[str, str]) -> list[str]:
    """The needed fields without a column: the PO number, the description and one of the quantity, unit price or
    amount (``import_specs.PURCHASE_ORDERS``)."""
    return unpicked(PURCHASE_ORDERS, chosen)


def po_detail(store: Store, p: dict[str, Any]) -> dict[str, Any] | None:
    """One PO's lines (ordered, received, billed, flags) and the invoices quoting it."""
    full = store.purchase_order(p["po_key"])
    if full is None:
        return None
    billing = po_mod.po_billing(store, p["po_key"], full)
    invoices = billing.rows
    matched: dict[Any, tuple[int, ...]] = {}
    billed = billing.billed(full, invoices, matched=matched)
    billed_amount = billing.billed(full, invoices, amounts=True, matched=matched)
    # (a line billed by amount with what the ERP has open on it: against that, the invoices not exported yet, D-280)
    waiting = billing.billed(full, [i for i in invoices if i["export_batch"] is None], amounts=True, matched=matched)
    received = po_mod._receipts_checked(store)  # (2-way: what was received not checked, D-281)
    receipts = store.receipts_of(full) if received else {}  # (JD Edwards' receipts of its lines, when loaded)
    domestic = po_mod.own_currency(store, full) if receipts else True
    lines = []
    for li in full["lines"]:
        coding = " · ".join(x for x in (li["gl_code"], li["cost_center"]) if x)
        if li.get("amount_only"):  # services / lump sums: amounts, not quantities
            by_open = li.get("open_amount") is not None
            done_amount = (waiting if by_open else billed_amount).get(li["line_number"], 0.0)
            li = {**li, "amount": li["open_amount"]} if by_open else li
            over = done_amount > li["amount"] * (1 + po_mod.TOTAL_TOLERANCE) + 0.01
            flag = (
                ("Over-billed", "err", "")
                if over
                else ("Billed", "ok", "check")
                if done_amount >= li["amount"] - 0.01
                else None
            )
            lines.append(
                {
                    "n": li["line_number"],
                    "description": li["description"],
                    "ordered": "amount open" if by_open else "amount",
                    "received": "—",
                    "billed": ui.money(done_amount) + (" not exported yet" if by_open else ""),
                    "unit_price": "—",
                    "amount": li["amount"],
                    "coding": coding,
                    "flag": flag,
                }
            )
            continue
        done_qty = billed.get(li["line_number"], 0.0)
        over = done_qty > li["quantity"] + 1e-6
        got = po_mod.received_of(li, receipts, domestic)[0] if received else li["received_quantity"]
        unreceived = received and got is not None and done_qty > got + 1e-6
        flag = (
            ("Over-billed", "err", "")
            if over
            else ("Not received", "warn", "")
            if unreceived
            else ("Billed", "ok", "check")
            if done_qty >= li["quantity"] - 1e-6
            else None
        )
        lines.append(
            {
                "n": li["line_number"],
                "description": li["description"],
                "ordered": qty(li["quantity"]),
                "received": qty(got),
                "billed": qty(done_qty),
                "unit_price": ui.money(li["unit_price"]),
                "amount": li["amount"],
                "coding": coding,
                "flag": flag,
            }
        )
    pills = {"approved": ("Approved", "ok", "check"), "pending_approval": ("Second approval", "violet", "")}
    return {
        "po": p,
        "pill": status_pill(p),
        "lines": lines,
        "total": full["total"],
        "invoices": [
            {
                **i,
                "pill": pills.get(i["status"], ("In queue", "info", "inbox")),
                "subtotal": i["coding"].get("subtotal"),
            }
            for i in invoices
        ],
        "closed": p["status"] == po_mod.CLOSED,
        "label": po_mod.po_label(p["po_number"]),
    }


@router.get("/purchase-orders", response_class=HTMLResponse)
def purchase_orders_page(
    request: Request, q: str = "", status: str = "open", po: str = "", file: str = "", sheet: str = "",
    rows: str = Query("", alias="shown"),
) -> HTMLResponse:  # fmt: skip
    store = get_store(request)
    status = status if status in STATUS_FILTERS else "open"
    count = shown_count(rows, POS_SHOWN)
    pos = store.purchase_orders()
    shown = [
        p
        for p in pos
        if (status == "all" or p["status"] == status)
        and (not q or re.search(re.escape(q), f"{p['po_number']} {p['vendor_name']}", re.IGNORECASE))
    ]
    open_pos = [p for p in pos if p["status"] == po_mod.OPEN]
    over = [p for p in pos if over_billed(p)]
    tiles = [
        ("Open POs", len(open_pos), f"{len(pos)} in total"),
        ("Still to be invoiced", *by_currency(open_pos, lambda p: max(p["remaining"], 0), "on open POs")),
        (
            "Invoiced against POs",
            *by_currency(pos, lambda p: p["billed"], ui.plural(sum(p["invoices"] for p in pos), "invoice")),
        ),
        ("Over-billed", len(over), "invoices exceed the PO total" if over else "none"),
    ]

    imp, imp_error = None, ""
    if file:
        try:
            upload, df, sheets = read_upload(file, sheet or None, [PURCHASE_ORDERS])
            imp = spec_sheet(file, upload, df, sheets, sheet, PURCHASE_ORDERS)
        except SheetError as exc:
            imp_error = str(exc)

    chosen_po = next((p for p in shown if p["po_key"] == po), None) or next((p for p in pos if p["po_key"] == po), None)
    chosen_po = chosen_po or (shown[0] if shown else None)
    keep = {"q": q, "status": status, **({"shown": count} if count > POS_SHOWN else {})}
    return render(
        request,
        "purchase_orders.html",
        "purchase_orders",
        pos=pos,
        shown=[
            {
                **p,
                "pill": status_pill(p),
                "fraction": (p["billed"] / p["total"]) if p["total"] else None,
                "bar": round(100 * max(0.0, min(p["billed"] / p["total"], 1.0))) if p["total"] else 0,
            }
            for p in shown[:count]
        ],
        shown_total=len(shown),
        rows=count,
        step=POS_SHOWN,
        more_query=urlencode({**keep, "shown": count + POS_SHOWN}),
        tiles=tiles,
        q=q,
        status=status,
        statuses=STATUS_FILTERS,
        list_query=urlencode(keep),
        in_review=any(p["in_review"] for p in shown[:count]),
        detail=po_detail(store, chosen_po) if chosen_po else None,
        imp=imp,
        imp_error=imp_error,
        spec=PURCHASE_ORDERS,
        tolerance=f"{po_mod.amount_tolerance(store):.2f}",
    )


@router.get("/purchase-orders/template.csv")
def template_csv() -> Response:
    return download(po_mod.template_csv(), "purchase_orders_template.csv", "text/csv")


@router.post("/purchase-orders/upload")
async def po_upload(request: Request, file: UploadFile = FileParam(...)) -> JSONResponse:  # noqa: B008
    token, problem = await receive_sheet(file)
    if problem:
        return refuse(problem)
    return done(request, f"/purchase-orders?file={token}#import")


@router.post("/purchase-orders/import")
async def po_import(request: Request) -> JSONResponse:
    """One row per PO line; a PO in the file replaces its lines (a fresh export also updates what was received)."""
    form = await posted_form(request)
    return await run_in_threadpool(_po_import, request, form)


@one_connection
@import_lock.loading(store_of=lambda request, *_a, **_k: get_store(request), who_of=lambda *_a, **_k: reviewer())
def _po_import(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    token, sheet = str(form.get("file") or ""), str(form.get("sheet") or "")
    try:
        _upload, df, _sheets = read_upload(token, sheet or None, [PURCHASE_ORDERS])
    except SheetError as exc:
        return refuse(str(exc))
    if refusal := jde_refusal(first_rows(df)):  # (JD Edwards' own reports: on JD Edwards files only, B-2463)
        return refuse(refusal)
    if df.empty:
        return refuse(NO_ROWS)
    chosen = picked_columns(form, po_mod.COLUMN_ALIASES, list(df.columns), {})
    if refusal := pick_refusal(PURCHASE_ORDERS, chosen):
        return refuse(refusal)
    # (an order with no base currency: its company's, PO-LIN-30; the PO line statuses typed in Settings: B-3094; as on
    # JD Edwards files)
    statuses = jde_settings.po_statuses(jde_settings.load(store))
    rows, skipped = po_mod.rows_from_records(df.to_dict("records"), chosen, jde_settings.currencies_of(store), statuses)
    if not rows:  # "Replace" would delete every PO (B-1406)
        return refuse(f"No row has a PO number and a description in the columns picked ({skipped} skipped): nothing "
                      "was loaded, the purchase orders are as they were.")  # fmt: skip
    # (a line closed in the ERP while its PO is open is left out: no invoice is matched to it, D-264)
    result = store.import_purchase_orders(po_mod.open_lines(rows), replace_all=bool(form.get("replace")),
                                          actor=reviewer())  # fmt: skip
    drop_upload(token)
    text = (
        f"Loaded: {result['added']} added, {result['updated']} updated "
        f"({ui.plural(result['orders'], 'PO')} with {ui.plural(result['lines'], 'line')})"
        + (f", {ui.plural(skipped, 'row')} skipped (no PO number or description, or a text line)." if skipped else ".")
    )
    return done(request, "/purchase-orders", flash_message(text, "ok", icon="shopping_cart"))


@router.post("/purchase-orders/tolerance")
def po_tolerance(request: Request, tolerance: str = Form("")) -> JSONResponse:
    """The amount tolerance in dollars, 0 or more (``po.TOLERANCE_SETTING``)."""
    store = get_store(request)
    value = parse_amount(tolerance)
    if value is None or not math.isfinite(value) or value < 0:
        return refuse(f"Type the tolerance in dollars, 0 or more (it is {po_mod.amount_tolerance(store):.2f}).")
    before, now = f"{po_mod.amount_tolerance(store):.2f}", f"{value:.2f}"
    store.set_setting(po_mod.TOLERANCE_SETTING, now)
    store.log_event(
        "settings_changed",
        actor=reviewer(),
        detail={"keys": [po_mod.TOLERANCE_SETTING], "changes": {po_mod.TOLERANCE_SETTING: {"from": before, "to": now}}},
    )
    return done(request, "/purchase-orders#tolerance",
                flash_message(f"PO amount tolerance: ${now}.", "ok", icon="tune"))  # fmt: skip


@router.post("/purchase-orders/sample")
def po_sample(request: Request) -> JSONResponse:
    """The sample POs that go with the sample invoices (only before any PO is imported)."""
    store = get_store(request)
    if store.has_purchase_orders():
        return message("You already have purchase orders: the samples are only for an empty list.", "info")
    keys = load_sample_purchase_orders(store)
    return done(
        request,
        "/purchase-orders",
        flash_message(f"Loaded {len(keys)} sample purchase orders.", "ok", icon="shopping_cart"),
    )


def _known(store: Store, key: str) -> dict[str, Any] | None:
    return next((p for p in store.purchase_orders() if p["po_key"] == key), None)


@router.post("/purchase-orders/status")
def po_toggle(request: Request, key: str = Form(...)) -> JSONResponse:
    """Close an open PO (no more invoices expected on it), or reopen a closed one."""
    store = get_store(request)
    p = _known(store, key)
    if p is None:
        return refuse("That purchase order is not in AP Coder.", 404)
    closed = p["status"] == po_mod.CLOSED
    store.set_po_status(key, po_mod.OPEN if closed else po_mod.CLOSED, actor=reviewer())
    url = "/purchase-orders?" + urlencode({"status": "all", "po": key}) + "#po"  # keep this PO in view
    return done(
        request,
        url,
        flash_message(
            f"{po_mod.po_label(p['po_number'])} {'reopened' if closed else 'closed'}.", "ok", icon="shopping_cart"
        ),
    )


@router.post("/purchase-orders/delete")
def po_delete(request: Request, key: str = Form(...)) -> JSONResponse:
    """Delete a PO from the list (invoices are not affected)."""
    store = get_store(request)
    p = _known(store, key)
    if p is None:
        return refuse("That purchase order is not in AP Coder.", 404)
    store.delete_purchase_orders([key], actor=reviewer())
    return done(
        request, "/purchase-orders", flash_message(f"{po_mod.po_label(p['po_number'])} deleted.", "ok", icon="delete")
    )
