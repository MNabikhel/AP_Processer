"""Settings: how invoices are read, touchless processing, review behaviour, JD Edwards E1, the finance hub feed, the
data folder and its backups, and about this installation.

Each tab is a page of its own (``/settings/review``, ``/settings/reading``...), so a tab can be linked to and
Back works; ``/settings`` is the Review tab, what a pilot tester changes (B-506). The JD Edwards E1 tab shows only
once Settings → About's "Show JD Edwards settings" is on (``/settings/jde`` still opens, and says so). The Reading,
Automation, JD Edwards and Finance hub tabs are in their own modules (``settings_reading.py``,
``settings_automation.py``, ``settings_jde.py``, ``settings_hub.py``), included here.

Values that belong to the computer (review threshold, Azure endpoints...) are written to the ``.env`` with the same
functions as before (``ap_coder.core.envfile``) and applied to the running dashboard at once; values that belong to the
data (approval limit, exchange rates, backups...) are kept in the database's settings. Every change is logged.
"""

from __future__ import annotations

import datetime as dt
import math
import os
import platform
import re
from pathlib import Path
from typing import Any

import fastapi
from fastapi import Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from ap_coder import __version__
from ap_coder.ai import lessons
from ap_coder.coding import companies
from ap_coder.coding.tax import PROVINCE_NAMES
from ap_coder.coding.terms import DUE_FROM_INVOICE, DUE_FROM_SETTING, DUE_FROM_SUPPLIER
from ap_coder.core import paths, ui
from ap_coder.core.envfile import HIDDEN, hidden_character, one_line, read_env, write_env
from ap_coder.core.store import APPROVAL_CONTROLS, Store, backup_files, tiny_fx_rates, unread_fx_text
from ap_coder.core.store.backups import (
    BACKUP_AT,
    BACKUP_AT_DEFAULT,
    BACKUP_AT_OFF,
    BACKUP_HOURS_ENV,
    BACKUP_STATUS,
    backup_time,
    backup_window,
)
from ap_coder.core.store.sign_in import LAPTOPS, SIGN_IN
from ap_coder.web import identity
from ap_coder.web.core import (
    DEVELOPER_TOOLS,
    EVERYTHING,
    SCREENS,
    SHOW_JDE,
    SIMPLE,
    SIMPLE_HIDDEN_TABS,
    STALE_PAGE,
    data_dir,
    developer_env_on,
    developer_tools,
    done,
    get_settings,
    get_store,
    invoice_dir,
    jde_shown,
    one_connection,
    open_folder_here,
    page_router,
    page_version,
    posted_form,
    refuse,
    render,
    reviewer,
    server_mode,
    signs_in,
    simple_screens,
    use_simple,
)

router = page_router()  # each plain handler: one connection a request

# (key, label) in the order of the tab bar; /settings/<key> is each tab.
TABS: list[tuple[str, str]] = [
    ("review", "Review"),
    ("start", "Getting started"),  # the getting-started checklist, the welcome page's (D-427)
    ("reading", "Reading"),
    ("automation", "Automation"),
    ("jde", "JD Edwards E1"),
    ("data", "Data & backups"),
    ("about", "About"),
    ("hub", "Finance hub"),  # the feed for the finance hub on Microsoft Fabric, an Admin's (D-103)
]
TAB_KEYS = [key for key, _ in TABS]
RESTORE_WORD = "RESTORE"
BACKUP_WAIT = 5.0  # seconds Back up now waits for its backup before saying it goes on in the background (B-1553)


def tab_url(tab: str) -> str:
    return f"/settings/{tab}"


def shown_tabs(store: Store) -> list[tuple[str, str]]:
    """The tab bar: every tab but JD Edwards E1 while it is hidden (on a laptop: Excel and CSV exports only) and, in
    Simple screens, Automation and Finance hub."""
    left_out = SIMPLE_HIDDEN_TABS if simple_screens(store) else ()
    return [(key, label) for key, label in TABS if (key != "jde" or jde_shown(store)) and key not in left_out]


def render_tab(request: Request, tab: str, **context: Any) -> HTMLResponse:
    """The Settings page showing ``tab`` (its template is ``settings_<tab>.html``)."""
    return render(request, "settings.html", "settings", tab=tab, tabs=shown_tabs(get_store(request)), **context)


# --- The .env ------------------------------------------------------------------------------------------------------


def env_path() -> Path:
    """The .env being used, or where a new one goes (the data folder)."""
    return paths.env_target()


def save_env(store: Store, updates: dict[str, str]) -> list[str]:
    """Write changed values to the .env and apply them to this running dashboard (it reads its settings from the
    environment). Logged as ``settings_changed``; a reviewer name change records both names. Returns changed keys.
    Raises ValueError, in words, for a value with an invisible control character (nothing saved)."""
    current = read_env(env_path())
    updates = {k: one_line(v) for k, v in updates.items()}
    if any(hidden_character(v) for v in updates.values()):  # refused before anything is logged or written
        raise ValueError(f"Not saved: {HIDDEN}.")
    changed = {k: v for k, v in updates.items() if v != current.get(k, "")}
    if changed:
        detail: dict[str, object] = {"keys": sorted(changed)}
        if "AP_REVIEWER" in changed:  # a name change is recorded under the old name, with both names
            detail["reviewer"] = {"from": reviewer(), "to": changed["AP_REVIEWER"]}
        store.log_event("settings_changed", actor=reviewer(), detail=detail)
        write_env(env_path(), changed)
        os.environ.update(changed)
    return sorted(changed)


def saved_line(changed: list[str]) -> str:
    return f"Saved {ui.plural(len(changed), 'change')}." if changed else "Nothing changed."


# --- The tabs ------------------------------------------------------------------------------------------------------


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request) -> HTMLResponse:
    return render_tab(request, "review", **review_context(request))


@router.get("/settings/{tab}", response_class=HTMLResponse)
def settings_tab(request: Request, tab: str) -> HTMLResponse:
    if tab not in TAB_KEYS:
        raise HTTPException(status_code=404, detail="Settings has no such tab.")
    if tab == "reading":
        from ap_coder.web.pages.settings_reading import reading_context

        return render_tab(request, tab, **reading_context(request))
    if tab == "automation":
        from ap_coder.web.pages.settings_automation import automation_context

        return render_tab(request, tab, **automation_context(get_store(request)))
    if tab == "jde":
        from ap_coder.web.pages.settings_jde import jde_context

        return render_tab(request, tab, jde_hidden=not jde_shown(get_store(request)),
                          **jde_context(get_store(request), request.query_params))  # fmt: skip
    if tab == "review":
        return render_tab(request, tab, **review_context(request))
    if tab == "start":
        return render_tab(request, tab, **start_context(request))
    if tab == "hub":
        from ap_coder.web.pages.settings_hub import hub_context

        return render_tab(request, tab, **hub_context(request))
    if tab == "data":
        return render_tab(request, tab, **data_context(get_store(request), request.query_params.get("restore", ""),
                                                       server=server_mode(request)))  # fmt: skip
    return render_tab(request, tab, **about_context(get_store(request), server=server_mode(request)))


# --- Getting started -----------------------------------------------------------------------------------------------


def start_context(request: Request) -> dict[str, Any]:
    """Getting started (D-427): the checklist and its Next step, from the functions the review queue's welcome page
    uses (``process.first_steps``, ``next_step``, ``shown_setup``), so the two count the same rows (B-503)."""
    from ap_coder.web.pages.process import first_steps, next_step, shown_setup

    store = get_store(request)
    steps, done, needed = first_steps(store, get_settings(request), bool(sum(store.status_counts().values())))
    steps, coming, links = shown_setup(request, steps, next_step(steps, store))
    return {"steps": steps, "steps_done": done, "steps_needed": needed, "step_links": links, "next": coming,
            "where": tab_url("start")}  # fmt: skip


# --- Review --------------------------------------------------------------------------------------------------------


def review_version(request: Request) -> str:
    """The stamp of the values the Review tab shows (B-655)."""
    shown = review_context(request, stamped=False)
    return page_version({k: v for k, v in shown.items() if k not in ("provinces", "uses_cost_centers", "chart")})


def review_context(request: Request, stamped: bool = True) -> dict[str, Any]:
    settings, store = get_settings(request), get_store(request)
    env = read_env(env_path())
    name = paths.read_user_settings().get("reviewer") or env.get("AP_REVIEWER") or os.environ.get("AP_REVIEWER", "")
    colleague = identity.person()  # on the office network: their own name, changed on the Who are you? page
    return {
        "colleague": colleague is not None,
        "reviewer_name": colleague.name if colleague else str(name or ""),
        "threshold": round(float(settings.engine.review_threshold) * 100),
        "constrain": bool(settings.engine.constrain_codes),
        "approval_limit": store.approval_limit(),
        "poster_not_approver": store.poster_not_approver(),
        "terms_days": store.default_terms_days(),
        "due_from_supplier": store.due_from_supplier(),
        "fx_rates": store.get_setting("fx_rates"),
        "our_province": store.our_province(),
        "our_names": "\n".join(store.our_names()),
        "several_companies": companies.several(store),  # (a name may then name its company, D-267)
        # report 9's names: the company's own too, never read as a supplier, shown read-only (D-298)
        "company_names": [f"{c.code} {c.name}" for c in companies.companies(store).values() if c.name],
        "why_after": lessons.why_after(store),
        "why_surprise": lessons.asks_why(store),
        "site_provinces": store.get_setting("site_provinces"),
        "uses_cost_centers": bool(store.list_accounts("cost_centers")),
        "chart": store.account_pairs() is not None,  # (a line's cost center is its business unit then)
        "provinces": PROVINCE_NAMES,
        **({"version": review_version(request)} if stamped else {}),
    }


@router.post("/settings/review")
async def save_review(request: Request) -> JSONResponse:
    """The Review tab's one form, one Save (B-507): your name, approval and payment, where invoices are delivered to
    you, and (under Advanced) the AI's threshold, the GL list rule and when to ask why. A field the form didn't post
    is left as it is (read from the raw form: a field posted blank, a name cleared, is not one left out); the message
    says what was saved."""
    form = await posted_form(request)
    return await run_in_threadpool(_save_review, request, form)


@one_connection
def _save_review(request: Request, form: Any) -> JSONResponse:
    if form.get("version") is not None and str(form.get("version")) != review_version(request):
        return refuse(STALE_PAGE, 409)  # an old tab would save its old values over newer ones (B-655)

    def field(name: str) -> str | None:
        value = form.get(name)
        return None if value is None else str(value)

    reviewer_name, threshold, constrain = field("reviewer_name"), field("threshold"), field("constrain") or ""
    approval_limit, terms_days, fx_rates = field("approval_limit"), field("terms_days"), field("fx_rates")
    why_after, our_province, site_provinces = field("why_after"), field("our_province"), field("site_provinces")
    name_part = _review_part(request, reviewer_name, threshold, constrain)
    if isinstance(name_part, JSONResponse):
        return name_part
    approval_part = _approval_part(request, approval_limit, terms_days, fx_rates, why_after, field(DUE_FROM_SETTING))
    if isinstance(approval_part, JSONResponse):
        return approval_part
    supply_part = _supply_part(request, our_province, site_provinces, field("our_names"))
    if isinstance(supply_part, JSONResponse):
        return supply_part
    saved = name_part() + approval_part() + supply_part() + _duties_part(request, form) + _why_part(request, form)
    if saved:
        from ap_coder.web.pages.help import forget_setup_report

        forget_setup_report()
    return done(request, tab_url("review"), saved_text(saved))


# What each saved setting is called in the message after Save, and whether it applies to invoices read from now on.
SAVED_WORDS = {
    "reviewer": ("your name", False),
    "AP_REVIEW_THRESHOLD": ("the confidence threshold", True),
    "AP_CONSTRAIN_CODES": ("the GL account list rule", True),
    "approval_limit": ("the second-approval limit", False),
    "poster_not_approver": ("who may post to JD Edwards", False),
    "default_terms_days": ("the days to pay", False),
    DUE_FROM_SETTING: ("where the due date comes from", False),
    "fx_rates": ("the exchange rates", False),
    lessons.SETTING: ("when to ask why", False),
    lessons.ASK: ("whether to ask why", False),
    "our_province": ("your province", True),
    "site_provinces": ("the sites in other provinces", True),
    "our_names": ("the list of your company's names", True),
}


# Not a setting: the approval limit was raised, said after what was saved (B-1187).
LIMIT_RAISED = "approval_limit_raised"
LIMIT_RAISED_TEXT = ("Invoices already in AP Coder keep the strictest limit in force since they arrived: the higher "
                     "limit applies to invoices that come in from now on.")  # fmt: skip


def saved_text(changed: list[str]) -> str:
    """What was saved, in words (B-507): "Saved your name." / "Saved your province: invoices read from now on use
    it." / "Saved your name and your province; your province applies to invoices read from now on." / "Nothing
    changed." A raised approval limit (``LIMIT_RAISED``) says the invoices already in keep the strictest (B-970)."""
    if LIMIT_RAISED in changed:
        return f"{saved_text([key for key in changed if key != LIMIT_RAISED])} {LIMIT_RAISED_TEXT}"
    if not changed:
        return "Nothing changed."
    words = [SAVED_WORDS.get(key, (key, False)) for key in changed]

    def listed(names: list[str]) -> str:
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]

    later = [w for w, applies in words if applies]
    if not later:
        return f"Saved {listed([w for w, _ in words])}."
    if len(later) == len(words):
        return f"Saved {listed(later)}: invoices read from now on use {'it' if len(later) == 1 else 'them'}."
    apply = "applies" if len(later) == 1 else "apply"
    return f"Saved {listed([w for w, _ in words])}; {listed(later)} {apply} to invoices read from now on."


def _review_part(request: Request, reviewer_name: str | None, threshold: str | None, constrain: str) -> Any:
    """Your name, and the AI's threshold and GL list rule: a refusal, or what saves them (it returns the keys saved)."""
    settings, store = get_settings(request), get_store(request)
    percent = None
    if threshold is not None:
        try:
            percent = int(float(threshold))
        except (ValueError, OverflowError):  # int(float("1e309")) overflows
            return refuse("The confidence threshold must be a number from 50 to 99.")
        if not 50 <= percent <= 99:
            return refuse("The confidence threshold must be from 50% to 99%.")
    name = None if reviewer_name is None else identity.clean_name(reviewer_name)  # as the Who page cleans it (B-1531)
    if name is not None and identity.person() is not None:  # a colleague's name is never the owner's saved one
        if name and name != reviewer():
            if identity.person().user_id:  # server mode (D-97)
                return refuse("Your name is your account's: it is the one on every invoice you approve.")
            return refuse("Your name is the one this browser gave AP Coder: change it on the Who are you? page (/who).")
        name = reviewer()

    def save() -> list[str]:
        changed: list[str] = []
        if name and name != reviewer():  # logged under the old name, with both names
            rename = {"from": reviewer(), "to": name}
            store.log_event("settings_changed", actor=reviewer(), detail={"keys": ["reviewer"], "reviewer": rename})
            paths.write_user_settings(reviewer=name)
            changed.append("reviewer")
        elif name == "" and paths.read_user_settings().get("reviewer"):  # cleared: back to AP_REVIEWER or the login
            saved = reviewer()
            paths.write_user_settings(reviewer="")
            rename = {"from": saved, "to": reviewer()}
            store.log_event("settings_changed", actor=saved, detail={"keys": ["reviewer"], "reviewer": rename})
            changed.append("reviewer")
        found = identity.signed_in()
        if "reviewer" in changed and found is not None and identity.person() is None:  # a laptop's Admin (D-243)
            store.rename_user(found.user_id, reviewer())  # the account keeps the name on the approvals
        # Only what differs from the values in effect: a default is not written to the .env as a "change". The
        # GL list rule is a checkbox: with the threshold posted (the form), unticked means off.
        updates = {}
        if percent is not None:
            new_threshold = percent / 100
            if round(new_threshold, 2) != round(float(settings.engine.review_threshold), 2):
                updates["AP_REVIEW_THRESHOLD"] = f"{new_threshold:.2f}"
            on = constrain in ("1", "on", "true")
            if on != settings.engine.constrain_codes:
                updates["AP_CONSTRAIN_CODES"] = "true" if on else "false"
        return changed + save_env(store, updates)

    return save


def _duties_part(request: Request, form: Any) -> list[str]:
    """The server's separation of duties (D-109): "the person who posts to JD Edwards can't be one who approved",
    saved when the form shows it (a checkbox not ticked posts nothing)."""
    store = get_store(request)
    if not server_mode(request) or form.get("duties_shown") is None:
        return []
    on = str(form.get("poster_not_approver") or "") == "1"
    if on == store.poster_not_approver():
        return []
    store.set_setting("poster_not_approver", "1" if on else "0", actor=reviewer())
    store.log_event("settings_changed", actor=reviewer(), detail={"keys": ["poster_not_approver"]})
    return ["poster_not_approver"]


def _why_part(request: Request, form: Any) -> list[str]:
    """ "Ask why after a surprising correction" (D-218), saved when the form shows it (a checkbox not ticked posts
    nothing)."""
    store = get_store(request)
    if form.get("why_shown") is None:
        return []
    on = str(form.get(lessons.ASK) or "") == "1"
    if on == lessons.asks_why(store):
        return []
    store.set_setting(lessons.ASK, "1" if on else "0", actor=reviewer())
    store.log_event("settings_changed", actor=reviewer(), detail={"keys": [lessons.ASK]})
    return [lessons.ASK]


def _approval_part(
    request: Request, approval_limit: str | None, terms_days: str | None, fx_rates: str | None, why_after: str | None,
    due_from: str | None = None,
) -> Any:  # fmt: skip
    """Approval and payment: a refusal, or what saves them (it returns the keys saved)."""
    store = get_store(request)
    try:
        limit = None if approval_limit is None else round(float(approval_limit or 0), 2)
        days = None if terms_days is None else int(float(terms_days or 0))
        why = int(float(why_after)) if why_after and why_after.strip() else None
        if limit is not None and not math.isfinite(limit):  # "1e309" or "nan" posted directly
            raise ValueError(approval_limit)
    except (ValueError, OverflowError):  # int(float("1e309")) overflows
        return refuse("The approval limit and the days to pay must be numbers.")
    if limit is not None and limit < 0:
        return refuse("The approval limit can't be below 0 (0 = never a second approval).")
    if days is not None and not 0 <= days <= 180:
        return refuse("The days to pay must be from 0 to 180.")
    if why is not None and not 1 <= why <= 20:
        return refuse("Ask why after 1 to 20 corrections of the same thing.")
    tiny = tiny_fx_rates(fx_rates or "")
    if tiny:  # "USD=0" was saved and ignored; "USD=0.0001" let every USD invoice skip the second approval (B-971)
        return refuse(
            f"Exchange rates not saved: {', '.join(tiny)} is not a believable rate (the CAD for one unit "
            "can't be 0 or a tiny fraction of a cent). Check it and type it again, e.g. USD=1.37."
        )
    unread = unread_fx_text(fx_rates or "")
    if unread:  # saved as it was, a rate typed the wrong way round would be ignored without a word
        return refuse(f"Exchange rates not saved: “{unread}” can't be read. Write each one as a currency code, then "
                      "the CAD for one unit, e.g. USD=1.37, EUR=1.50.")  # fmt: skip

    def save() -> list[str]:
        changed = []
        if fx_rates is not None and fx_rates.strip() != store.get_setting("fx_rates"):
            store.set_setting("fx_rates", fx_rates.strip(), actor=reviewer())
            changed.append("fx_rates")
        if days is not None and days != store.default_terms_days():
            store.set_setting("default_terms_days", str(days), actor=reviewer())
            changed.append("default_terms_days")
        if due_from is not None:  # anything but the supplier's is the invoice's
            value = DUE_FROM_SUPPLIER if due_from.strip().lower() == DUE_FROM_SUPPLIER else DUE_FROM_INVOICE
            if value != (DUE_FROM_SUPPLIER if store.due_from_supplier() else DUE_FROM_INVOICE):
                store.set_setting(DUE_FROM_SETTING, value, actor=reviewer())
                changed.append(DUE_FROM_SETTING)
        if why is not None and why != lessons.why_after(store):
            store.set_setting(lessons.SETTING, str(why), actor=reviewer())
            changed.append(lessons.SETTING)
        before = store.approval_limit()
        if limit is not None and limit != before:
            store.set_setting("approval_limit", f"{limit:.2f}", actor=reviewer())
            changed.append("approval_limit")
        others = [key for key in changed if key not in APPROVAL_CONTROLS]  # those the store logs with old and new
        if others:
            store.log_event("settings_changed", actor=reviewer(), detail={"keys": others})
        if "approval_limit" in changed and before and (not limit or limit > before):
            changed.append(LIMIT_RAISED)
        return changed

    return save


def _supply_part(request: Request, our_province: str | None, site_provinces: str | None,
                 our_names: str | None = None) -> Any:  # fmt: skip
    """Where invoices are delivered to us (the place of supply of an invoice that prints no ship-to), and the
    company's own names (never an invoice's supplier, B-2642): a refusal, or what saves them (it returns the keys
    saved)."""
    store = get_store(request)
    names = None if our_names is None else "\n".join(n.strip() for n in our_names.splitlines() if n.strip())
    unknown = companies.unknown_variations(store, names or "")
    if unknown:  # a company mistyped would decide invoices for one JD Edwards may not have (B-2694)
        first = next(iter(companies.companies(store).values()))
        return refuse(f"Not saved: {', '.join(f'“{line}”' for line in unknown)} name no company of the companies "
                      "report (JD Edwards files, card 9). Write each name, = and the number of one of its companies, "
                      f"e.g. {first.name} = {first.code}.")  # fmt: skip
    province = None if our_province is None else our_province.strip().upper()
    if province and province not in PROVINCE_NAMES:
        return refuse("Choose a province from the list.")
    sites = None
    if site_provinces is not None:
        lines = [line.strip() for line in re.split(r"[\n,;]+", site_provinces) if line.strip()]
        bad = [line for line in lines if line.partition("=")[2].strip().upper() not in PROVINCE_NAMES
               or not line.partition("=")[0].strip()]  # fmt: skip
        if bad:
            return refuse(f"Not saved: “{bad[0]}” can't be read. Write one cost center per line, then = and its "
                          "province code, e.g. CC400=BC.")  # fmt: skip
        pairs = [(line.partition("=")[0].strip(), line.partition("=")[2].strip().upper()) for line in lines]
        sites = "\n".join(f"{code}={where}" for code, where in pairs)

    def save() -> list[str]:
        changed = []
        if province is not None and province != store.our_province():
            store.set_setting("our_province", province, actor=reviewer())
            changed.append("our_province")
        if sites is not None and sites != store.get_setting("site_provinces"):
            store.set_setting("site_provinces", sites, actor=reviewer())
            changed.append("site_provinces")
        if names is not None and names != "\n".join(store.our_names()):
            store.set_setting("our_names", names, actor=reviewer())
            changed.append("our_names")
        if changed:
            store.log_event("settings_changed", actor=reviewer(), detail={"keys": changed})
        return changed

    return save


# --- Data & backups ------------------------------------------------------------------------------------------------


def size_text(path: Path) -> str:
    size = path.stat().st_size if path.exists() else 0
    return f"{size / 1024 / 1024:.1f} MB" if size >= 1024 * 1024 else f"{size / 1024:.0f} KB"


def copy_status(store: Store) -> dict[str, str] | None:
    """The last copy to the second backup folder: {ok, when, what}, or None when there is none to show."""
    status = store.get_setting("backup_copy_status")
    if not (store.get_setting("backup_copy_dir") and status):
        return None
    state, _, rest = status.partition(" ")
    when, _, what = rest.partition(": ")
    return {"ok": "yes" if state == "ok" else "", "when": when.replace("T", " "), "what": what}


def backup_row(backup: Path, seen: dict[str, int | None]) -> dict[str, Any]:
    """One backup as the page lists it: when, what it holds, whether it was copied and whether all of it is there
    (each file there with its size: ``backup_files.check``; ``seen`` shared by the backups, which share their files)."""
    held = backup_files.check(backup, seen=seen)
    state = backup_files.state_words(held)
    copy = held.copy or {}
    return {
        "name": backup.name,
        "made": dt.datetime.fromtimestamp(backup.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
        "holds": backup_files.holds_words(backup, held),
        "state": state[:1].upper() + state[1:],
        "complete": held.complete,
        "copied": ("Copied" if copy.get("ok") else "Not copied") if copy else "",
        "copy_detail": f"{str(copy.get('when', '')).replace('T', ' ')}: {copy.get('what', '')}" if copy else "",
    }


def backup_failure(store: Store) -> str:
    """``<when>: <why>`` of the last backup, when it failed ("" once one works)."""
    status = store.get_setting(BACKUP_STATUS)
    when, _, what = status.partition(" ")[2].partition(": ")
    return f"{when.replace('T', ' ')}: {what}" if status else ""


def file_count(folder: Path) -> int:
    """What the invoices folder holds, hidden files and folders too, counted without a ``Path`` for each of 100,000
    files (D-162). 0 for a folder that can't be listed (a Windows permission, a share gone) or a file there, as
    ``Path.glob`` gave (B-1723)."""
    try:
        with os.scandir(folder) as entries:
            return sum(1 for _ in entries)
    except OSError:
        return 0


def data_context(store: Store, chosen: str = "", server: bool = False) -> dict[str, Any]:
    """``chosen``: the backup *Restore this state* was pressed for (``?restore=``): picked and shown in the restore
    form, which still asks for RESTORE typed. ``server``: the company server, where the second backup folder must
    be on another disk than the database (D-187; a laptop's OneDrive folder is on its own disk, and synced). The
    demo invoices are loaded and removed here and nowhere else (D-221): ``demo_blocked`` while there are invoices of
    your own and no demo, which would add made-up invoices to your numbers (D-137)."""
    from ap_coder.ops.demo import demo_available

    folder = invoice_dir(store)
    backups = store.list_backups()
    seen: dict[str, int | None] = {}
    kept = backup_files.kept_size(store.backup_dir()) + sum(b.stat().st_size for b in backups)
    invoices = sum(store.status_counts().values())
    return {
        "data_path": str(data_dir(store)),
        "user_path": str(paths.user_settings_path().parent),  # this user's own folder, as it is here (B-2102)
        "code_path": str(paths.PROJECT_DIR),  # the program's folder
        "db_size": size_text(store.path),
        "invoice_count": invoices,
        "demo_available": demo_available(),
        "demo_blocked": invoices > store.demo_count(),
        "file_count": file_count(folder) if folder.exists() else 0,
        "lesson_count": f"{store.metrics()['lines_reviewed']:,}",  # one definition: AP's own reviewed lines (B-532)
        "history_count": store.history_count(),  # past coding imported from the ERP, counted apart
        "backups": [backup_row(b, seen) for b in backups],
        "backups_size": backup_files.size_words(kept),
        "backup_failed": backup_failure(store),
        "backup_running": store.backup_in_progress(),
        "chosen": chosen if any(b.name == chosen for b in backups) else "",
        **backup_time_context(store),
        "copy_dir": store.get_setting("backup_copy_dir"),
        "copy_status": copy_status(store),
        "copy_same_disk": server and same_disk_warning(store),
        "restore_word": RESTORE_WORD,
    }


def backup_time_context(store: Store) -> dict[str, Any]:
    """The daily backup's set time as the page shows it (D-218): ``backup_at`` "HH:MM" ("" with none set),
    ``backup_at_chosen`` whether someone saved it (until then it is AP Coder's own, ``backup_at_default``: the
    company server's page does not show it as its time, B-2296), ``backup_hours`` IT's own hours when the server
    has them (AP_BACKUP_HOURS: they decide, the time is not used), ``backup_last`` the last one made at its time:
    {"at", "file", "why"}."""
    at = store.backup_at()
    hours = backup_window(os.environ.get(BACKUP_HOURS_ENV))
    return {"backup_at": f"{at[0]:02d}:{at[1]:02d}" if at else "", "backup_at_default": BACKUP_AT_DEFAULT,
            "backup_at_chosen": bool(store.get_setting(BACKUP_AT)),
            "backup_hours": f"{hours[0]}:00 to {hours[1] % 24}:00" if hours else "",
            "backup_last": store.last_timed_backup()}  # fmt: skip


def same_disk_warning(store: Store) -> str:
    """``health.SAME_DISK`` when the second backup folder is on the database's disk ("" when it isn't, isn't set,
    or doesn't answer in a couple of seconds: a share gone is said by its copy's status)."""
    from ap_coder.ops import health

    folder = store.get_setting("backup_copy_dir").strip()
    found = health.look_at_folder(folder, store.path.parent) if folder else {}
    return health.SAME_DISK if found.get("same_disk_as_data") else ""


def backup_path(store: Store, name: str) -> Path:
    """The backup called ``name`` in the backups folder (404 for any other name: never a path)."""
    for path in store.list_backups():
        if path.name == name:
            return path
    raise HTTPException(status_code=404, detail="No such backup.")


@router.post("/settings/data/open-folder")
def open_data_folder(request: Request) -> JSONResponse:
    return open_folder_here(request, data_dir(get_store(request)), "data folder")


def backup_in_background(request: Request, label: str) -> str:
    """A backup on the backups' thread (``app.DailyBackup.now``), waited for ``BACKUP_WAIT`` seconds: a first one
    copying every invoice file to a slow share goes on in the background, the page saying so (B-1553). "" when it
    was made in time, else what to say; raises OSError when it failed."""
    backups = request.app.state.daily_backup
    thread = backups.now(label, actor=reviewer())
    if thread is None:
        return "A backup is being made already: this page says when it is done."
    thread.join(BACKUP_WAIT)
    if thread.is_alive():
        return ("The backup is being made in the background (the first one copies every invoice file): this page says "
                "when it is done.")  # fmt: skip
    if isinstance(backups.outcome, OSError):
        raise backups.outcome
    return ""


@router.post("/settings/data/backup")
def backup_now(request: Request) -> JSONResponse:
    try:
        later = backup_in_background(request, "manual")
    except OSError as exc:
        return refuse(f"The backup could not be made: {exc}")
    made = request.app.state.daily_backup.outcome
    return done(request, tab_url("data"), later or f"Backed up to {made.name}.")


@router.post("/settings/data/backup-time")
def save_backup_time(request: Request, at: str = Form("")) -> JSONResponse:
    """The time of day the daily backup is made; empty: no set time, once a day when AP Coder starts."""
    store = get_store(request)
    at = at.strip()
    time = backup_time(at)
    if at and time is None:
        return refuse("Write the time as hours and minutes on the 24-hour clock, like 17:30 (or leave it empty).")
    value = f"{time[0]:02d}:{time[1]:02d}" if time else BACKUP_AT_OFF
    if value == store.get_setting(BACKUP_AT):  # (AP Coder's own time saved as it is: chosen from now on)
        return done(request, tab_url("data"), "Nothing changed.")
    store.save_backup_at(time, actor=reviewer())
    store.log_event("settings_changed", actor=reviewer(), detail={"keys": [BACKUP_AT]})
    if time is None:
        return done(request, tab_url("data"), "No set time: a backup is made once a day when AP Coder starts.")
    return done(request, tab_url("data"), f"A backup is made every day at {value} while AP Coder is running; when it "
                "is not, at its next start.")  # fmt: skip


@router.post("/settings/data/backup-copy")
def save_backup_copy(request: Request, folder: str = Form("")) -> JSONResponse:
    store = get_store(request)
    folder = folder.strip().strip('"')
    if folder == store.get_setting("backup_copy_dir"):
        return done(request, tab_url("data"), "Nothing changed.")
    from ap_coder.ops.service import folder_refusal

    refused = folder_refusal(folder, server=server_mode(request))  # before the folder is asked anything (D-109)
    if refused:
        return refuse(refused)
    try:  # a name the computer refuses (too long, a character it does not allow) is a folder that does not exist
        exists = Path(folder).expanduser().is_dir() if folder else True
    except (OSError, ValueError):
        exists = False
    if not exists:
        return refuse("That folder does not exist (or is not reachable from this computer).")
    if folder and Path(folder).expanduser().resolve() == store.backup_dir().resolve():
        return refuse("That is the local backups folder: choose a folder on OneDrive or a network drive.")
    store.set_setting("backup_copy_dir", folder, actor=reviewer())
    store.log_event("settings_changed", actor=reviewer(), detail={"keys": ["backup_copy_dir"]})
    said = "Backups will be copied there too." if folder else "Backups are kept on this computer only."
    if folder:  # a first copy straight away (backup_now copies it), on the backups' thread: every invoice file
        try:
            said += f" {backup_in_background(request, '')}".rstrip()
        except OSError as exc:
            said += f" The first backup could not be made: {exc}."
    return done(request, tab_url("data"), said)


@router.get("/settings/data/backups/{name}")
def download_backup(request: Request, name: str) -> FileResponse:
    path = backup_path(get_store(request), name)
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)


@router.post("/settings/data/restore")
def restore_backup(request: Request, name: str = Form(""), confirm: str = Form("")) -> JSONResponse:
    store = get_store(request)
    if confirm.strip().upper() != RESTORE_WORD:
        return refuse(f"Type {RESTORE_WORD} to confirm: nothing was restored.")
    if not name:
        return refuse("Choose a backup to restore.")
    try:
        path = backup_path(store, name)
    except HTTPException:
        return refuse("That backup is not in the backups folder any more.", status=404)
    had_copy_dir = bool(store.get_setting("backup_copy_dir").strip())
    try:
        # the server's, a laptop's own (D-243), a team's opened without sign-in (its accounts, unused meanwhile)
        keep = server_mode(request) or store.get_setting(SIGN_IN) in LAPTOPS or bool(store.user_count())
        restored = store.restore_state(path, keep_accounts=keep, actor=reviewer())  # (D-101; no load meanwhile: B-3432)
    except ValueError as exc:  # not an AP Coder backup: nothing was changed
        return refuse(f"Not restored: {exc}.")
    except OSError as exc:  # the safety copy of the current state could not be made (a full disk): nothing changed
        return refuse(f"Not restored: {exc}.")
    from ap_coder.web.pages.invoice_drafts import forget_all_drafts

    forget_all_drafts(request)  # edits made on the replaced invoices would open on the restored ones
    cleared = " The second backup folder was cleared: set it again below." if had_copy_dir else ""
    said = (f"Restored {name}. The files: {restored.files.words()}. The state before was saved as "
            f"{restored.safety.name}.{cleared}" + (f" {restored.loading}" if restored.loading else ""))  # fmt: skip
    if server_mode(request):  # every session ended, this one too: the accounts stayed as they were
        said += " The user accounts are as they were; everyone is logged out: log in again."
        return done(request, f"/login?next={tab_url('data')}", said)
    if signs_in(request):  # a laptop's Admin (D-243): their session ended too
        return done(request, f"/login?next={tab_url('data')}", said + " You are logged out: sign in again.")
    return done(request, tab_url("data"), said)


# --- About ---------------------------------------------------------------------------------------------------------


def build_version() -> str:
    """``build 3dacb6f, 2026-10-21 20:14``: which build this is (GitHub's ZIP, the offline bundle or a checkout), so
    two copies of the same version can be told apart ("" when nothing is known)."""
    return paths.build_label(paths.install_identity(paths.PROJECT_DIR))


def install_kind(folder: Path | None = None) -> str:
    """How the code ``folder`` (this one's: None) came, for what About says of updating it: "bundle" (the offline
    bundle: its bundle_manifest.json or wheelhouse folder, as the launcher tells it), "checkout" (git), else "zip"
    (GitHub's ZIP: the code alone, offered a newer tested build at a start, D-247)."""
    folder = folder or paths.PROJECT_DIR
    if (folder / "bundle_manifest.json").exists() or (folder / "wheelhouse").is_dir():
        return "bundle"
    return "checkout" if (folder / ".git").exists() else "zip"


def about_context(store: Store, server: bool = False) -> dict[str, Any]:
    build = build_version()
    return {
        # (a laptop shared with colleagues serves as the server but is updated as the laptop it is: ops/share.py
        # SHARED_ENV, docs/SERVER.md section 16; B-3611)
        "install": "server" if server and os.environ.get("AP_SHARED") != "1" else install_kind(),
        "about": [
            ("Version", __version__ + (f" · {build}" if build else ""), False),
            ("Code folder", str(paths.PROJECT_DIR), True),
            ("Data folder", str(data_dir(store)), True),
            ("Settings file", str(env_path()), True),
            ("Python", platform.python_version(), False),
            ("FastAPI", fastapi.__version__, False),
            ("Computer", f"{platform.system()} {platform.release()}", False),
        ],
        "show_jde": jde_shown(store),
        "simple": simple_screens(store),
        "developer_tools": developer_tools(store),
        "developer_env": developer_env_on(),
    }


@router.post("/settings/about/show")
def save_shown(request: Request, show_jde: str = Form(""), developer: str = Form(""),
               screens: str = Form("")) -> JSONResponse:  # fmt: skip
    """What is shown (D-52): the JD Edwards E1 settings and export, the developer tools, and the screens (Simple:
    the short menu; Everything: every page; not sent: as they are). Simple chosen on a laptop does what the queue's
    card does (``use_simple``): JD Edwards keying set up too when no JD Edwards settings were saved. Logged."""
    store = get_store(request)
    changed, keys, keyed = [], [], False
    if screens in (SIMPLE, EVERYTHING) and (screens == SIMPLE) != simple_screens(store):
        if screens == SIMPLE and not server_mode(request):
            keyed = use_simple(store, actor=reviewer())
        else:
            store.set_setting(SCREENS, screens, actor=reviewer())
        changed.append("Simple screens" if screens == SIMPLE else "every screen shown")
        if keyed:
            changed.append("JD Edwards keying set up (the keying sheet)")
        keys.append(SCREENS)
    elif screens == EVERYTHING and not store.get_setting(SCREENS):
        store.set_setting(SCREENS, screens, actor=reviewer())  # chosen here: the queue's card asks no more (D-221)
    # (keying just set up shows JD Edwards: the box, unticked when the page was drawn, does not hide it again)
    switches = [] if keyed else [(SHOW_JDE, show_jde, "JD Edwards settings", jde_shown(store))]
    if not developer_env_on():  # set by AP_DEVELOPER_TOOLS: shown as on, never stored (B-527)
        switches.append((DEVELOPER_TOOLS, developer, "developer tools", developer_tools(store)))
    for key, value, words, was in switches:
        on = value in ("1", "on", "true")
        if on != was:
            store.set_setting(key, "1" if on else "0", actor=reviewer())
            changed.append(f"{words} {'shown' if on else 'hidden'}")
            keys.append(key)
    if keys:  # only the switches that changed
        store.log_event("settings_changed", actor=reviewer(), detail={"keys": keys})
    return done(request, tab_url("about"), ("Saved: " + ", ".join(changed) + ".") if changed else "Nothing changed.")


@router.post("/settings/about/screens")
def choose_screens(request: Request, screens: str = Form("")) -> JSONResponse:
    """The answer to the queue page's card for a data folder an earlier AP Coder made (``core.screens_to_choose``,
    D-221): the Simple screens or every page, saved either way so the card is not shown again. Logged."""
    if screens not in (SIMPLE, EVERYTHING):
        return refuse("Choose the simple screens or every page.")
    store = get_store(request)
    keyed = False
    if screens == SIMPLE:
        keyed = use_simple(store, actor=reviewer())
    else:
        store.set_setting(SCREENS, screens, actor=reviewer())
    store.log_event("settings_changed", actor=reviewer(), detail={"keys": [SCREENS]})
    said = "Every page stays in the menu."
    if screens == SIMPLE:
        said = "The simple screens are on: the short menu" + (
            ", and JD Edwards keying is set up (the keying sheet)." if keyed else "."
        )
    return done(request, "/review", f"{said} To change it later: Settings → About → Screens.")


# The other tabs' routes (their modules import nothing from this one at import time but the helpers above).
def _include_tabs() -> None:
    from ap_coder.web.pages import settings_automation, settings_hub, settings_jde, settings_reading

    for module in (settings_reading, settings_automation, settings_jde, settings_hub):
        router.include_router(module.router)


_include_tabs()
