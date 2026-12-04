"""Help: getting started (in the Quick start's order), how every invoice is read, the AP routine, what every check
means and what to do about it (``ap_coder.ops.help.CHECKS``, grouped by what the tester does and folded, searchable by
word and area), questions, shortcuts, and for IT where the data is. The search and the area are in the address
(``/help?q=duplicate&area=Sales+tax``), so a filtered list can be linked to; the page also filters as you type. The
checks only the optional Azure check raises are left out unless it is on (or the internet is allowed), and the
developer changelog shows with the developer tools (B-514).

Report a problem draws at once; its setup report (the doctor, a few seconds: it looks at OCR) is fetched by the page
afterwards from ``/help/report/setup`` and kept a few minutes (B-520).
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import replace
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from ap_coder.core import paths
from ap_coder.erp import jde_settings
from ap_coder.ops import service
from ap_coder.ops.doctor import taxes_jde_posts
from ap_coder.ops.help import AREAS, CHECKS, CLOUD_CHECKS, ROUTINE, TO_DO, CheckHelp, faq, quick_start, whats_new
from ap_coder.ops.offline import internet_allowed, setup_contact
from ap_coder.ops.service import log_path as service_log
from ap_coder.web import minimd
from ap_coder.web.access import is_admin
from ap_coder.web.core import (
    can,
    data_dir,
    developer_tools,
    get_store,
    open_folder_here,
    our_words,
    page_meta,
    page_router,
    render,
    server_mode,
    short_path,
)
from ap_coder.web.pages import BY_KEY
from ap_coder.web.pages.settings_reading import azure_check_on, how_it_reads

router = page_router()  # each plain handler: one connection a request

SETUP_KEEP_SECONDS = 300  # the setup report is kept this long once made
_setup_cache: dict[str, tuple[float, str]] = {}
_setup_lock = threading.Lock()
# Each row's keys: [Key] is a key, anything else words between them ("[Ctrl] + wheel", "[H] or hold [Space]").
SHORTCUT_ROWS = [
    ("[Ctrl] + [Enter]", "Approve & teach the open invoice"),
    ("[Alt] + [→]", "Next invoice"),
    ("[Alt] + [←]", "Previous invoice"),
    ("[Alt] + [↑]", "Back to the queue"),
    # The page viewer on the review screen, worded as its own Shortcuts list (templates/invoice.html)
    ("[+] [−] [0] [9]", "Zoom the page in, out, to its width, all of it"),
    ("[Ctrl] + wheel", "Zoom where the pointer is (or pinch)"),
    ("[H] or hold [Space]", "Drag to move the page"),
    ("[R]", "Turn the page (on screen only)"),
    ("[PgUp] [PgDn]", "Previous or next page of the invoice (outside a text box)"),
    ("[Alt] + [PgUp] [PgDn]", "Previous or next page of the invoice, from anywhere"),
    # The review screen's menus and its last change (D-60), also in its own Shortcuts list
    ("[Shift] + [F10]", "More options for a field, a line or the page (or right-click)"),
    ("[Ctrl] + [Z]", "Undo the last change (a line deleted, a value cleared)"),
    (
        "[Ctrl] + [D] · [Alt] + [Enter] · [Alt] + [Delete]",
        "In a line: copy the coding above · insert a line below · delete it",
    ),
    ("[P]", "Park: opens Park, to say what it waits for"),
    ("[X]", "Reject: opens Reject, to say why (nothing is rejected until you press it)"),
]


def shortcut_keys(spec: str) -> list[dict[str, Any]]:
    """``"[Ctrl] + wheel"`` -> [{"key": True, "text": "Ctrl"}, {"key": False, "text": "+ wheel"}]."""
    parts = []
    for piece in re.split(r"(\[[^\]]+\])", spec):
        if piece.startswith("[") and piece.endswith("]"):
            parts.append({"key": True, "text": piece[1:-1]})
        elif piece.strip():
            parts.append({"key": False, "text": piece.strip()})
    return parts


# The review screen's G, shown with the invoice keys; kept out of SHORTCUT_ROWS, whose rows after the first four are
# the page viewer's, the menus', Undo's, Park's and Reject's (tests/web/test_web_help.py).
GO_TO_LINE = ("[G]", "Go to the line still to code")
SHORTCUTS = [(shortcut_keys(spec), what) for spec, what in [*SHORTCUT_ROWS[:4], GO_TO_LINE, *SHORTCUT_ROWS[4:]]]


def matching_checks(query: str = "", area: str | None = None, cloud: bool = True) -> list[tuple[str, CheckHelp]]:
    """The check catalog filtered by a search text (code, title, meaning or action) and an area; without ``cloud``,
    the checks only the Azure check raises are left out."""
    pattern = re.compile(re.escape(query.strip()), re.IGNORECASE) if query.strip() else None
    out = []
    for code, about in CHECKS.items():
        if area and about.area != area:
            continue
        if not cloud and code in CLOUD_CHECKS:
            continue
        if pattern and not pattern.search(" ".join((code, about.title, about.meaning, about.action))):
            continue
        out.append((code, about))
    return out


def changelog() -> Any:
    """docs/WHATS_NEW.md without its own title, as HTML ("" when the file isn't there)."""
    news = paths.PROJECT_DIR / "docs" / "WHATS_NEW.md"
    if not news.is_file():
        return ""
    text = news.read_text(encoding="utf-8")
    text = text.split("\n", 1)[1] if text.startswith("# ") else text
    return minimd.render(text, top=5)


LAPTOP_ONLY = "on the laptop"  # in a Quick start heading: its section is only for AP Coder on a laptop


def quick_start_doc(server: bool = False) -> Any:
    """docs/QUICK_START.md as HTML, without its own title ("" when the file isn't there). On the company server,
    without the sections for a laptop (their heading says "on the laptop"): its install, addresses and folders."""
    doc = paths.PROJECT_DIR / "docs" / "QUICK_START.md"
    if not doc.is_file():
        return ""
    text = doc.read_text(encoding="utf-8")
    text = text.split("\n", 1)[1] if text.startswith("# ") else text
    if server:
        parts = re.split(r"(?m)^(?=## )", text)
        text = "".join(p for p in parts if LAPTOP_ONLY not in p.split("\n", 1)[0])
    return minimd.render(text, top=1)  # "## Install" is a section of the page: h2


@router.get("/help/quick-start", response_class=HTMLResponse)
def quick_start_page(request: Request) -> HTMLResponse:
    """The pilot tester's one-page Quick start (docs/QUICK_START.md), to read or print."""
    return render(request, "help_quick_start.html", "help", doc=quick_start_doc(server_mode(request)))


def forget_setup_report() -> None:
    """The setup report is made again on its next use (after Check again or a setting saved)."""
    with _setup_lock:
        _setup_cache.clear()


def tax_all_posted(store: Any) -> bool:
    """Whether JD Edwards posts itself every tax the Tax setup would post to an account (``doctor.taxes_jde_posts``,
    which judges each tax on the provinces that charge it): only then does the Sales tax accounts tab need nothing."""
    posted = taxes_jde_posts(store)
    return bool(posted) and all(tax in posted for tax, t in store.tax_treatments().items() if t.needs_gl)


def setup_report(store: Any) -> str:
    """The doctor's report (``python -m ap_coder doctor``, offline, LM Studio's lines included): safe to paste. Kept
    ``SETUP_KEEP_SECONDS`` once made: it takes a few seconds (it looks at the OCR engines)."""
    key = str(store.path)
    with _setup_lock:
        kept = _setup_cache.get(key)
        if kept and time.monotonic() - kept[0] < SETUP_KEEP_SECONDS:
            return kept[1]
    report = _make_setup_report(store)
    with _setup_lock:
        _setup_cache[key] = (time.monotonic(), report)
    return report


def _make_setup_report(store: Any) -> str:
    from ap_coder.core.config import Settings
    from ap_coder.ops.cli import build_parser, doctor_checks, doctor_report

    args = build_parser().parse_args(["--db", str(store.path), "doctor"])
    try:
        # the doctor's own checks, LM Studio's and the page reader's lines included (B-1195, B-2526)
        return doctor_report(*doctor_checks(args, Settings.from_env()))
    except Exception as exc:  # noqa: BLE001 - the page that reports problems must not be one
        return f"## AP Coder doctor report\n\nThe checks could not run: {type(exc).__name__}: {exc}"


REPORT_INVOICES = 500  # the latest invoices Report a problem summarises (a year of them is no report to paste)


def activity_report(store: Any, include_codes: bool) -> str:
    """The share report (``python -m ap_coder share-report``) of the latest REPORT_INVOICES invoices (D-157): counts
    and accuracy, no vendor names, amounts or file names. An invoice is doc-<its number in AP Coder> (doc-07 is #7): a
    page view writes no key file (B-1606)."""
    from ap_coder.ops.share_report import build_share_report

    try:
        return build_share_report(data_dir(store) / "output", None, include_codes, db_path=store.path,
                                  latest=REPORT_INVOICES)  # fmt: skip
    except FileNotFoundError:
        return ""
    except Exception as exc:  # noqa: BLE001
        return f"## AP Coder run summary\n\nThe summary could not be made: {type(exc).__name__}: {exc}"


@router.get("/help/report/setup", response_class=PlainTextResponse)
def report_setup(request: Request) -> PlainTextResponse:
    """The setup report, fetched by Report a problem once the page is drawn (B-520)."""
    return PlainTextResponse(setup_report(get_store(request)), headers={"Cache-Control": "no-store"})


@router.get("/help/report", response_class=HTMLResponse)
def report_page(request: Request, codes: bool = False) -> HTMLResponse:
    """Report a problem: what to write, and the two reports to copy (no command line). The setup report comes after
    the page (``/help/report/setup``): the page opens at once."""
    store = get_store(request)
    logs = paths.user_settings_path().parent / "logs"
    shown = [logs / "launch.log", logs / "dashboard-errors.log"]
    admin_here = can(request, "/help/report/setup", "GET")  # an Admin's on the server (D-109)
    if server_mode(request):  # the service's log (D-100), where it is on the server: an Admin's (B-1407)
        shown = [service.log_path(data_dir(store))] if admin_here else []
    key = str(store.path)
    with _setup_lock:
        kept = _setup_cache.get(key)
    ready = kept[1] if kept and time.monotonic() - kept[0] < SETUP_KEEP_SECONDS else ""
    return render(
        request,
        "help_report.html",
        "help",
        title="Report a problem",
        setup=ready,
        setup_shown=admin_here,  # an Admin's on the server: versions, names (D-109)
        activity=activity_report(store, codes),
        report_invoices=REPORT_INVOICES,
        codes=codes,
        logs=[short_path(p) for p in shown],
        open_logs=not server_mode(request),  # (the server's screen is no one's: D-99)
    )


@router.post("/help/report/open-logs")
def open_logs(request: Request) -> JSONResponse:
    """This user's logs folder, in their hidden notes folder (``~/.ap_coder/logs``), opened in a window."""
    return open_folder_here(request, paths.user_settings_path().parent / "logs", "logs folder")


def _on_the_server(text: str) -> str:
    return setup_contact(text).replace("on this computer", "on the server")


def link(key: str) -> dict[str, str] | None:
    page = BY_KEY.get(key)
    return {"path": page.path, "title": page.title} if page else None


# Help's texts name pages by their former titles; every menu now names them as the Simple menu did (D-252).
FORMER_TITLES: dict[str, str] = {"Review queue": "review", "Import invoices": "process", "Invoice directory": "search",
                                 "Learning & accuracy": "learning", "Coding rules": "rules", "Exports": "exports",
                                 "Vendor statements": "statements"}  # fmt: skip


def menu_names(store: Any) -> Any:
    """What puts each page's name in Help's words as the menu shows it: "Invoice directory" is "Find an invoice",
    "Learning & accuracy" "What was learned" (``pages.PAGES``), and with JD Edwards' words "Exports" is "To key into
    JDE" (``core.page_meta``, B-2598) and a vendor a supplier (``core.our_words``, D-252)."""
    names = {old: page_meta(store, key).title for old, key in FORMER_TITLES.items()}
    names = {old: title for old, title in names.items() if title != old}
    say = our_words(store)
    if not names:
        return say
    pattern = re.compile(r"\b(" + "|".join(re.escape(name) for name in names) + r")\b")
    return lambda text: say(pattern.sub(lambda m: names[m.group(1)], text))


@router.get("/help", response_class=HTMLResponse)
def help_page(request: Request, q: str = "", area: str = "") -> HTMLResponse:
    store = get_store(request)
    area = area if area in AREAS else ""
    cloud = internet_allowed() or azure_check_on(store)
    checks = matching_checks(q, area or None, cloud)
    if server_mode(request):  # who to ask about the setup: an Admin; where it runs: the server (D-102)
        checks = [(code, replace(about, meaning=_on_the_server(about.meaning), action=_on_the_server(about.action)))
                  for code, about in checks]  # fmt: skip
    named = menu_names(store)
    jde = jde_settings.in_use(store)
    checks = [
        (code, replace(about, title=named(about.title), meaning=named(about.meaning), action=named(about.action)))
        for code, about in checks
    ]
    data = data_dir(store)
    groups = [
        {"area": a, "title": title, "checks": [(code, about) for code, about in checks if about.area == a]}
        for a, title in TO_DO.items()
    ]
    return render(
        request,
        "help.html",
        "help",
        news=changelog() if developer_tools(store) else "",
        whats_new=[named(item) for item in whats_new(jde)],
        quick_start=[
            (title, named(text), path)
            for title, text, path in quick_start(server_mode(request), jde, jde and tax_all_posted(store))
        ],
        how_it_reads=[(named(bold), named(rest)) for bold, rest in how_it_reads(server_mode(request))],
        routine=[(when, [(named(task), link(key)) for task, key in tasks]) for when, tasks in ROUTINE],
        area=area,
        q=q,
        checks=checks,
        groups=[g for g in groups if g["checks"]],
        open_groups=bool(q.strip() or area),
        check_total=len(matching_checks(cloud=cloud)),
        faq=[(named(question), named(answer)) for question, answer in faq(server_mode(request))],
        shortcuts=SHORTCUTS,
        where=[
            ("Database", short_path(store.path)),
            ("Backups", short_path(data / "backups")),
            ("Settings", "the Settings page (kept in the data folder)"),
            (
                "Logs, for IT",
                short_path(service_log(data))
                if server_mode(request)
                else short_path(paths.user_settings_path().parent / "logs"),
            ),  # on the server: the service host's log
        ]
        if is_admin(request)
        else [],  # the server's own paths: an Admin's only (D-99)
    )
