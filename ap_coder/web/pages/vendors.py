"""Vendors: every supplier seen on an invoice, its spend and AI accuracy, and AP's controls.

* ``GET /vendors?view=all|hold|new&q=&sort=&shown=``: the list, ``VENDORS_SHOWN`` at a time ("Show more", D-162);
  the old ``&open=<vendor key>`` goes to the vendor's own page.
* ``GET /vendors/<vendor key>?back=&page=``: a vendor's own page (D-423), from what is kept of it: what the vendor
  master and JD Edwards' vendor information list say, the GL accounts used and the past invoice coding's accounts, the
  GST/HST numbers and bank accounts its invoices carried (the history, masked), its invoices (``INVOICES_SHOWN`` a
  page, each with the account it is paid from), the controls (hold, expected GST/HST number, notes). ``back``: the
  list's address to go back to (only the list's, ``list_address``).
* The ERP's vendor master: upload (``POST /vendors/master/upload``), see it and check the columns (``?file=``: its spec,
  ``import_specs.VENDOR_MASTER``), import.
"""

from __future__ import annotations

import contextlib
import datetime as dt
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ap_coder.ai.supplier_prior import account_name, prior_for
from ap_coder.coding.tax import OUTSIDE_CANADA, PROVINCE_NAMES
from ap_coder.coding.vendors import (
    ACTIVE,
    MASTER_ALIASES,
    ON_HOLD,
    bank_branch,
    mask_account,
    master_rows,
    norm_tax_number,
    same_bank_account,
    vendor_number_problems,
)
from ap_coder.core import import_lock, ui
from ap_coder.core.store import Store, fold_text, reports
from ap_coder.core.store.vendor_master import JDE_FILES, PAYMENTS_ONLY, stops_vouchers
from ap_coder.core.store.vendors import HOLD_CODES_SETTING, SKIP_WORDS_SETTING, listed
from ap_coder.erp import recurring
from ap_coder.erp.import_specs import VENDOR_MASTER
from ap_coder.erp.insights import vendor_workload
from ap_coder.ops.help import help_for
from ap_coder.web.access import may_lift_hold
from ap_coder.web.core import (
    done,
    flash_message,
    get_store,
    jde_words,
    one_connection,
    our_words,
    page_router,
    posted_form,
    reference_or_none,
    refuse,
    render,
    reviewer,
    shown_count,
)
from ap_coder.web.files import (
    NO_ROWS,
    SheetError,
    drop_upload,
    first_rows,
    jde_refusal,
    pick_refusal,
    picked_columns,
    read_upload,
    receive_sheet,
    spec_sheet,
)
from ap_coder.web.invoice_grid import gl_name

router = page_router()  # each plain handler: one connection a request
LIFT_HOLD = "Only someone who may lift holds takes a vendor off hold."
# what the hold is matched by
HELD_NUMBERS = "Only someone who may lift holds changes the tax numbers of a vendor on hold."

SORTS = {
    "spend": "Spend: high to low",
    "invoices": "Most invoices",
    "newest": "Newest first",
    "accuracy": "Lowest AI accuracy",
    "name": "Name A–Z",
}
VIEWS = {"all": "All", "hold": "On hold", "new": "New"}
VENDORS_SHOWN = 200  # the vendors listed at first, and how many more each time ("Show more")
INVOICES_SHOWN = 50  # a vendor's invoices on its own page, newest first, this many a page
TARGET = 0.9  # the AI accuracy shown in green from here


def sort_vendors(rows: list[dict[str, Any]], order: str) -> list[dict[str, Any]]:
    if order == "invoices":
        return sorted(rows, key=lambda r: -r["invoices"])
    if order == "newest":
        return sorted(rows, key=lambda r: r["first_seen"] or "", reverse=True)
    if order == "accuracy":
        return sorted(rows, key=lambda r: (r["accuracy"] is None, r["accuracy"] or 0))
    if order == "name":
        return sorted(rows, key=lambda r: fold_text(r["vendor_name"] or ""))  # (Éclair before Zed)
    return sorted(rows, key=lambda r: -r["spend_in_cad"])


def spend_items(v: dict[str, Any]) -> list[tuple[str, float]]:
    """Approved spend per currency: a USD-only vendor never shows 0.00 CAD."""
    return [(c, t) for c, t in (v.get("spend") or {}).items() if t]


def history(
    invoices: list[dict[str, Any]], field: str, same: Any, show: Any, apart: Any = None
) -> list[dict[str, Any]]:
    """The values ``field`` took on a vendor's invoices, oldest first: each with the first and last invoice date it
    was seen on and how many invoices carried it (a change of bank account or GST/HST number stands out). Two
    values ``same`` tells apart but shown alike (two accounts ending in the same 4 digits) also show ``apart``'s
    text (their bank and branch numbers), or, when that is alike too, that the number is another."""
    out: list[dict[str, Any]] = []
    for inv in sorted(invoices, key=lambda i: (i.get("invoice_date") or "", i["id"])):
        value = inv.get(field) or ""
        if not value:
            continue
        entry = next((e for e in out if same(e["raw"], value)), None)
        when = inv.get("invoice_date") or (inv.get("created_at") or "")[:10]
        if entry is None:
            out.append({"raw": value, "shown": show(value), "first": when, "last": when, "invoices": 1})
        else:
            entry["last"] = when or entry["last"]
            entry["invoices"] += 1
    for e in out:
        twins = [o for o in out if o["shown"] == e["shown"]]
        if apart is not None and len(twins) > 1:
            extra = apart(e["raw"])
            if extra and sum(apart(o["raw"]) == extra for o in twins) == 1:
                e["shown_apart"] = f"{e['shown']}, bank and branch {extra}"
            elif twins[0] is not e:
                e["shown_apart"] = f"{e['shown']}, another account number"
    for e in out:
        e["shown"] = e.pop("shown_apart", e["shown"])
        del e["raw"]  # never the whole bank account on the page
    return out


def same_bank(a: Any, b: Any) -> bool:
    """One account, however written (``same_bank_account``, never only its last 4 digits); details without a number
    go together."""
    return same_bank_account(a, b) or mask_account(a) == mask_account(b) == "(none)"


def list_address(back: str) -> str:
    """The vendor list's address to go back to: ``back`` when it is the list's (``/vendors?...``), never another
    site's (``//...``, ``https:...``) nor another page's; else the list."""
    return back if back.startswith("/vendors?") else "/vendors"


def vendor_url(key: str, back: str = "") -> str:
    """A vendor's own page: its key quoted whole (a supplier number may hold a "/" or a "#", B-930), with the list's
    address to go back to when it is the list's (``list_address``)."""
    url = "/vendors/" + quote(key, safe="")
    return url + ("?" + urlencode({"back": back}) if back.startswith("/vendors?") else "")


# What the vendor master and JD Edwards' vendor information list keep of a vendor, as their imports name it (J-45, J-58,
# J-60, J-74): only the rows that hold a value are shown, and never the tax ID (J-64)
INFO_ROWS = (("currency", "Currency"), ("tax_area", "Tax rate/area"), ("tax_code", "Tax explanation code"),
             ("gl_class", "G/L offset class"), ("pay_instrument", "Payment instrument"), ("search_type", "Search type"),
             ("subledger_inactive", "Subledger inactive"), ("email", "E-mail"))  # fmt: skip
ADDRESS = ("address1", "address2", "address3", "address4", "city", "state", "postal_code", "country")


def master_said(store: Store, v: dict[str, Any]) -> list[tuple[str, str]]:
    """(label, value) of what the vendor master and the vendor information list say of ``v``, the empty left out."""
    info = store.vendor_info(v["erp_id"]) or {}
    unit = " ".join(str(info.get(c) or "").strip() for c in ("business_unit", "business_unit_name")).strip()
    rows = [
        ("Supplier number", v["erp_id"]),
        ("Payment terms", v["terms"] or info.get("terms") or ""),
        ("Payment hold", v["erp_hold"]),
        ("Default GL account", v["default_gl"]),
        *((label, info.get(column) or "") for column, label in INFO_ROWS),
        ("Business unit", unit),
        ("Address", ", ".join(str(info.get(c) or "").strip() for c in ADDRESS if str(info.get(c) or "").strip())),
    ]
    return [(label, str(value).strip()) for label, value in rows if str(value or "").strip()]  # fmt: skip


def past_coding(store: Store, v: dict[str, Any], reference: Any) -> dict[str, Any] | None:
    """How the vendor's lines went with a past invoice coding loaded (``supplier_prior``, D-212), worded as the review
    screen words it: the lines counted and each account's share; None with no past invoice coding loaded."""
    prior = prior_for(store, v)
    if not prior.journal:
        return None
    if not prior:
        return {"said": "Not in the past invoice coding" + (f" ({prior.note})." if prior.note else "."), "rows": []}
    n = len(prior.accounts)
    went = f"{n} accounts" if n > 1 else "1 account"
    rows = [{"account": u.account, "name": account_name(reference, u.business_unit, u.code) if reference else "",
             "lines": u.lines, "share": f"{100 * u.share:.0f}%", "last": u.last_date}
            for u in prior.accounts]  # fmt: skip
    return {"said": f"This supplier's {prior.total_said()} went to {went}{prior.weighed}:", "rows": rows}


def vendor_detail(store: Store, v: dict[str, Any], page: int = 1) -> dict[str, Any]:
    """Everything shown on the vendor's own page, from what is kept of it; ``page``: its invoices' (past the last:
    the last)."""
    key = v["vendor_key"]
    invoices = store.vendor_invoices(key)
    reference = reference_or_none(store)
    numbers = sorted({i["gst_hst_number"] for i in invoices if i["gst_hst_number"]})
    pages = max(1, -(-len(invoices) // INVOICES_SHOWN))
    page = min(max(page, 1), pages)
    shown = invoices[(page - 1) * INVOICES_SHOWN : page * INVOICES_SHOWN]
    # the company's own bank account each voucher is paid from (D-66), in one query, not one an invoice (B-10)
    paid = {inv["id"]: (inv.get("final_output") or {}).get("pay_from_account") or ""
            for inv in store.get_invoices([i["id"] for i in shown])}  # fmt: skip
    return {
        "v": v,
        "has_master": store.has_vendor_master(),
        "master": master_said(store, v),
        "usage": [{**u, "name": gl_name(reference, u["gl_code"])} for u in store.vendor_gl_usage(key)],
        "past": past_coding(store, v, reference),
        "numbers": numbers,
        "invoices": [
            {
                **i,
                "pill": ui.STATUS_PILLS.get(i["status"], (i["status"], "gray", "")),
                "pay_from": paid.get(i["id"], ""),
            }
            for i in shown
        ],  # fmt: skip
        "count": len(invoices),
        "page": page,
        "pages": pages,
        "first": (page - 1) * INVOICES_SHOWN + 1,
        "tax_history": history(invoices, "gst_hst_number", lambda a, b: norm_tax_number(a) == norm_tax_number(b), str),
        "bank_history": history(invoices, "bank_account", same_bank, mask_account, apart=bank_branch),
        "number_problems": vendor_number_problems(v),
    }


def recurring_rows(store: Store) -> tuple[list[Any], list[Any]]:
    found = recurring.detected(store)
    return found, [r for r in found if r.status == recurring.LATE]


def workload_rows(store: Store) -> list[dict[str, Any]]:
    rows = []
    for v in vendor_workload(store)[:10]:
        problems = ", ".join((help_for(c).title if help_for(c) else c) for c in v["top_codes"]) or "—"
        rows.append({**v, "problems": problems})
    return rows


@router.get("/vendors", response_class=HTMLResponse)
def vendors_page(
    request: Request,
    view: str = "all",
    q: str = "",
    sort: str = "spend",
    opened: str = Query("", alias="open"),
    file: str = "",
    sheet: str = "",
    setup: str = "",
    rows: str = Query("", alias="shown"),
) -> HTMLResponse:
    if opened:  # the old address of a vendor's details (a bookmark, the activity log's): its own page now
        rest = [(k, v) for k, v in request.query_params.multi_items() if k not in ("open", "lang")]
        return RedirectResponse(vendor_url(opened, "/vendors?" + urlencode(rest) if rest else ""), 303)
    store = get_store(request)
    view = view if view in VIEWS else "all"
    count = shown_count(rows, VENDORS_SHOWN)
    sort = sort if sort in SORTS else "spend"
    # The vendor master's import is never replaced by "being worked out": its answers are waited for as anywhere
    # (B-2060); the vendor list alone may say so (D-201)
    anywhere = reports.as_anywhere if setup or file else contextlib.nullcontext
    with anywhere():
        vendors = store.vendor_summaries(settled=True)  # (only shown: D-197)
    month_ago = (dt.datetime.now() - dt.timedelta(days=30)).isoformat()
    new = [v for v in vendors if (v["first_seen"] or "") >= month_ago]
    on_hold = [v for v in vendors if v["status"] == ON_HOLD or stops_vouchers(v.get("erp_hold"))]  # or in JDE
    shown = on_hold if view == "hold" else new if view == "new" else vendors
    if q.strip():
        shown = [v for v in shown if fold_text(q.strip()) in fold_text(v["vendor_name"] or "")]  # accent-blind
    shown = sort_vendors(shown, sort)

    tiles = []
    if vendors:
        top = vendors[0]  # the most spend, in CAD at the Settings exchange rates
        top_spend = sorted(((t, c) for c, t in (top.get("spend") or {}).items() if t), reverse=True)
        others = ", ".join(c for _, c in top_spend[1:])
        tiles = [
            (our_words(store)("Vendors"), len(vendors), f"{sum(v['invoices'] for v in vendors)} invoices"),
            ("New this month", len(new), "first invoice in 30 days"),
            ("On hold", len(on_hold), "invoices from them can't be approved without an override"),
            (
                "Top spend",
                f"{ui.money(top_spend[0][0])} {top_spend[0][1]}" if top_spend else "—",
                ((top["vendor_name"] or "") + (f" · also in {others}" if others else ""))
                if top_spend
                else "no approved spend yet",
            ),
        ]

    # The vendor master waiting for its columns (each of its reader's: B-2400)
    master, master_error = None, ""
    if file:
        try:
            upload, df, sheets = read_upload(file, sheet or None)
            master = spec_sheet(file, upload, df, sheets, sheet, VENDOR_MASTER, accept=VENDOR_JDE)
            master |= {
                "hold_codes": ", ".join(store.hold_codes()),
                "skip_words": ", ".join(store.supplier_markers()),
                "hold_codes_label": HOLD_CODES_LABEL,
            }
        except SheetError as exc:
            master_error = str(exc)

    with anywhere():
        found, late = recurring_rows(store) if vendors else ([], [])
        workload = workload_rows(store) if vendors else []
    keep = {"view": view, "q": q, "sort": sort, **({"shown": count} if count > VENDORS_SHOWN else {})}
    return render(
        request,
        "vendors.html",
        "vendors",
        vendors=vendors,
        tiles=tiles,
        shown=shown[:count],
        shown_total=len(shown),
        rows=count,
        step=VENDORS_SHOWN,
        more_query=urlencode({**keep, "shown": count + VENDORS_SHOWN}),
        view=view,
        views=VIEWS,
        q=q,
        sort=sort,
        sorts=SORTS,
        keep=keep,
        list_query=urlencode(keep),
        back="/vendors?" + urlencode(keep),  # where a vendor's own page goes back to
        vendor_url=vendor_url,
        has_master=store.has_vendor_master(),
        master_count=0 if vendors else len(store.master_vendors()),  # imported, no invoice yet (B-1008)
        from_jde=master_from_jde(store),
        spend_items=spend_items,
        target=TARGET,
        master=master,
        setup=bool(setup),  # from Getting started: the vendor master's import open
        master_error=master_error,
        vendor_spec=VENDOR_MASTER,
        on_hold=ON_HOLD,
        payments_only=PAYMENTS_ONLY,  # JD Edwards' hold payment codes that hold payments, not vouchers
        recurring=found,
        late=late,
        late_total=sum(r.typical_total for r in late),
        recurring_late=recurring.LATE,
        recurring_soon=recurring.DUE_SOON,
        workload=workload,
        number_problems=vendor_number_problems,
    )


@router.post("/vendors/save")
def save_vendor(
    request: Request,
    key: str = Form(...),
    status: str = Form(ACTIVE),
    expected_gst: str = Form(""),
    qst_number: str = Form(""),
    pst_number: str = Form(""),
    province: str = Form(""),
    notes: str = Form(""),
    back: str = Form(""),
) -> JSONResponse:
    """The vendor's controls: on hold (every new invoice needs an override to approve), the GST/HST, QST and PST
    numbers its invoices must show, its province, notes."""
    store = get_store(request)
    vendor = next((v for v in store.vendor_summaries() if v["vendor_key"] == key), None)
    if vendor is None:
        return refuse("That vendor is not in AP Coder.", 404)
    if status not in (ACTIVE, ON_HOLD):
        return refuse("Choose Active or On hold.")
    if vendor["status"] == ON_HOLD and status == ACTIVE and not may_lift_hold(request):
        return refuse(LIFT_HOLD, 403)
    typed = {"expected_gst": expected_gst, "qst_number": qst_number, "pst_number": pst_number}
    held = vendor["status"] == ON_HOLD or stops_vouchers(vendor.get("erp_hold"))
    changed = any(v.strip() != (vendor.get(k) or "").strip() for k, v in typed.items())
    if held and changed and not may_lift_hold(request):
        return refuse(HELD_NUMBERS, 403)  # cleared, the hold would no longer catch an invoice showing them (B-1554)
    if province and province not in PROVINCE_NAMES and province != OUTSIDE_CANADA:
        return refuse("Choose a province from the list.")
    name = vendor["vendor_name"] or ""
    store.save_vendor(key, name, status, expected_gst, notes, actor=reviewer(), qst_number=qst_number,
                      pst_number=pst_number, province=province)  # fmt: skip
    url = vendor_url(key, back)  # back on its own page, the way back to the list kept
    return done(request, url, flash_message(f"Saved {name.rstrip('.')}.", "ok", icon="storefront"))


@router.post("/vendors/master/upload")
async def master_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    token, problem = await receive_sheet(file, accept=VENDOR_JDE)
    if problem:
        return refuse(problem)
    return done(request, f"/vendors?file={token}#import")


@router.post("/vendors/master/import")
async def master_import(request: Request) -> JSONResponse:
    """Import the ERP's vendor list: matched by name; ERP ID, GST/HST number, terms, status and default GL."""
    form = await posted_form(request)
    return await run_in_threadpool(_master_import, request, form)  # a large company's list: 20,000 vendors


# JD Edwards' own report the vendor list's import reads, with every column it needs (any other: JD Edwards files only,
# and the vendor information list on its card 3: B-2406)
VENDOR_JDE = ("supplier_master",)
SHARED_NAMED = 200  # the names several supplier numbers share that an import's note lists
HOLD_CODES_LABEL = "Hold payment codes that put a supplier on hold"  # the import form's field, as its notes name it


def save_import_rules(store: Store, form: Any) -> None:
    """The import's own rules as typed on its form, kept for the next import and the JD Edwards sync: the hold payment
    codes that put a supplier on hold (left blank: as they were), and the words that mark a retired supplier (left
    blank: none, for the chart of accounts too, which reads the same setting)."""
    codes = ", ".join(code.upper() for code in listed(form.get("hold_codes")))
    if codes and codes != ", ".join(store.hold_codes()):
        store.set_setting(HOLD_CODES_SETTING, codes, actor=reviewer())
    words = form.get("skip_words")
    if words is not None and listed(words) != store.supplier_markers():
        store.set_setting(SKIP_WORDS_SETTING, ", ".join(listed(words)), actor=reviewer())


@one_connection
@import_lock.loading(store_of=lambda request, *_a, **_k: get_store(request), who_of=lambda *_a, **_k: reviewer())
def _master_import(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    token, sheet = str(form.get("file") or ""), str(form.get("sheet") or "")
    try:
        _upload, df, _sheets = read_upload(token, sheet or None)
    except SheetError as exc:
        return refuse(str(exc))
    if refusal := jde_refusal(first_rows(df), VENDOR_JDE):
        return refuse(refusal)
    if df.empty:
        return refuse(NO_ROWS)
    chosen = picked_columns(form, MASTER_ALIASES, list(df.columns), {})
    if refusal := pick_refusal(VENDOR_MASTER, chosen):
        return refuse(refusal)
    save_import_rules(store, form)
    result = store.import_vendor_master(master_rows(df.to_dict("records"), chosen, store.never_search_types()),
                                        actor=reviewer())  # fmt: skip
    drop_upload(token)
    return done(request, "/vendors", *import_notes(result))


def master_from_jde(store: Store) -> dict[str, Any] | None:
    """The vendor master loaded on JD Edwards files (its events say where, B-2476): how many vendors it has, and
    whether a list loaded elsewhere (this page, the sync, the sample) added to it; None when none was loaded there."""
    wheres = {event["detail"].get("where", "") for event in store.events(actions=["vendors_imported"])}
    if JDE_FILES not in wheres:
        return None
    return {"count": store.master_vendor_count(), "others": bool(wheres - {JDE_FILES})}


def import_notes(result: dict[str, Any]) -> list[Any]:
    """What an import of the vendor master says: how many, the names merged, and the hold payment codes it did not
    treat as a hold."""
    notes = [flash_message(f"Loaded: {result['added']} added, {result['updated']} updated.", "ok", icon="storefront")]
    dupes = result["duplicates"]
    if dupes:
        notes.append(
            flash_message(
                f"{ui.plural(len(dupes), 'vendor')} {'appears' if len(dupes) == 1 else 'appear'} more than once in the "
                "file under similar names, with no supplier number to tell them apart (merged here; one on hold keeps "
                "the vendor on hold). Often the same supplier set up twice in the ERP:",
                "warn",
                [" / ".join(n) for n in dupes[:8]],
            )
        )
    shared = result.get("shared") or []
    if shared:
        notes.append(flash_message(
            f"{ui.plural(len(shared), 'name')} {'is' if len(shared) == 1 else 'are each'} shared by more than one "
            "supplier number. Each number is kept as a vendor of its own; an invoice that prints such a name is asked "
            "which one on the review screen, where each is offered with its number:",
            "warn", [" / ".join(group) for group in shared[:SHARED_NAMED]]))  # fmt: skip
    for code, count in sorted(result.get("other_holds", {}).items()):
        notes.append(flash_message(
            f"{ui.plural(count, 'supplier')} with hold payment code {code}: not treated as a hold. Add it under "
            f"“{HOLD_CODES_LABEL}” and import again if it is one.", "warn"))  # fmt: skip
    return notes


# After every other /vendors/... route: ``{key:path}`` takes any GET under /vendors/ (a supplier number may hold a
# "/"), so a GET page added under /vendors/ must come before it.
@router.get("/vendors/{key:path}", response_class=HTMLResponse)
def vendor_page(request: Request, key: str, back: str = "", page: str = "") -> HTMLResponse:
    """A vendor's own page (``vendor_detail``), its controls saving back to it; a vendor AP Coder does not have: the
    page says so (404), with the way back. ``/vendors/`` is the list, as before this page."""
    if not key:  # (the list's address typed with a slash at its end: no supplier has an empty key)
        query = request.url.query
        return RedirectResponse("/vendors" + (f"?{query}" if query else ""), 307)
    store = get_store(request)
    back = list_address(back)
    # never replaced by "being worked out": its answers are waited for as anywhere (B-2060)
    with reports.as_anywhere():
        v = next((v for v in store.vendor_summaries(settled=True) if v["vendor_key"] == key), None)
        if v is None:  # (one whose first invoice came after the totals settled: read exactly)
            v = next((v for v in store.vendor_summaries() if v["vendor_key"] == key), None)
        detail = vendor_detail(store, v, int(page) if page.isdigit() else 1) if v is not None else None
    if detail is None:
        return render(request, "vendors_one.html", "vendors", 404, detail=None, back=back)
    here = vendor_url(key, back)
    return render(
        request,
        "vendors_one.html",
        "vendors",
        detail=detail,
        back=back,
        here=here,
        page_url=lambda n: here + ("&" if "?" in here else "?") + urlencode({"page": n}),
        in_jde=jde_words(store),
        statuses={ACTIVE: "Active", ON_HOLD: "On hold"},
        provinces={**PROVINCE_NAMES, OUTSIDE_CANADA: "Outside Canada"},
        on_hold=ON_HOLD,
        payments_only=PAYMENTS_ONLY,
        may_lift_hold=may_lift_hold(request),
        lift_hold=LIFT_HOLD,
        held_numbers=HELD_NUMBERS,
        number_problems=vendor_number_problems,
    )
