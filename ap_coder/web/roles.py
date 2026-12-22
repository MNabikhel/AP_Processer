"""Who may do what in server mode (D-98, D-250): one table from each route to the permission it needs, read by the
``Identity`` middleware (web/identity.py) before any page runs.

A role is a set of permissions (``core/permissions.py``, where each is described): the five built in, fixed, and the
ones an Admin makes on the Admin panel's Roles page (``core/store/roles.py``). The built-in roles give exactly what
they gave when they were a ladder of minimum roles (``tests/web/test_role_permissions.py`` compares every route with
the table kept from before):

* **Read-only**: view, activity. Looks at the review queue, the invoices and their pages, the reports, the list of
  exports, Help, Insights, Spend, the Activity log and their own account. Changes nothing.
* **Clerk**: also import, code, approve, export. Imports invoices, reviews and checks them, gives the first approval,
  parks, rejects, reopens, undoes their own approval, approves in bulk, makes export batches and downloads them, puts
  vendors on hold and keeps their notes (taking a vendor off hold is an Approver's, D-142: ``access.may_lift_hold``),
  and adds, changes, removes and undoes the fixed coding rules (each change kept in their history, D-217).
* **Approver**: also final_approve, post, controls. Gives the second approval (over the approval limit) or sends the
  invoice back, gives the go-ahead to post vouchers to JD Edwards through the API (D-104; a Clerk may run its dry
  run), takes a vendor off hold, and adds, changes and removes the company's bank accounts (D-220).
* **Admin**: also setup, undo, settings, users: everything else: Settings, the people who log in and the roles, JD
  Edwards setup (the API connection and its sync too), the account lists and tax setup, imports of the vendor master
  and the like, backups and restore, deleting, the Azure check, the learning memory's resets, the finance hub feed.
* **Manager** (``MANAGER_ROLE``, D-138): confirm, nothing else. It opens the requests sent to it to confirm an
  invoice's cost allocation (``MANAGE`` routes, ``web/pages/manager.py``, each checking the request is its own), its
  own account. A role with code opens those routes too (every request), to send, record an answer given by email, or
  withdraw.

``OPEN`` routes answer anyone (the login page and its steps before a session, ``/healthz``, the styles and
scripts; ``/readyz`` and ``/shutdown`` check who asks themselves); ``SIGNED_IN`` ones anyone
logged in, also while they must still choose a new password (logging out, changing it). A route not in ``RULES``
needs every permission an Admin has (``ADMIN``): a route added without a rule is closed, and
``tests/web/test_roles.py`` fails until it gets one. Hiding a button a role can't use is only for the eye; this table
is what is enforced.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from starlette.routing import Match

from ap_coder.core.permissions import (
    ACTIVITY,
    APPROVE,
    BUILT_IN,
    CODE,
    CONFIRM,
    CONTROLS,
    EXPORT,
    FINAL,
    IMPORT,
    POST,
    SETTINGS,
    SETUP,
    UNDO,
    USERS,
    VIEW,
)
from ap_coder.core.permissions import ADMIN as ADMIN_ROLE
from ap_coder.core.permissions import MANAGER as MANAGER_ROLE  # noqa: F401  (named in the docstring)

OPEN, SIGNED_IN, ADMIN = "open", "signed in", "admin"  # ADMIN: every permission an Admin has (a route without a rule)
MANAGE = "manage"  # a Manager's own requests (confirm), or anyone who reviews invoices (code, D-138)
MOUNTS_OPEN = ("/static", "/fonts", "/assets")  # the styles, scripts, fonts and logo: anyone (the login page too)


def _rules(need: str, *routes: str) -> dict[tuple[str, str], str]:
    found: dict[tuple[str, str], str] = {}
    for route in routes:
        method, _, path = route.partition(" ")
        found[(method, path)] = need
    return found


RULES: dict[tuple[str, str], str] = {
    **_rules(
        OPEN,
        "GET /login", "HEAD /login", "POST /login", "GET /healthz",
        "GET /readyz",  # checked by the route itself: the server's console, or a monitor server.json names (D-187)
        "GET /who", "POST /who",  # in server mode: /who sends to /login, and its POST is refused (pages/who.py)
        "POST /shutdown",  # checked by the route itself: from the server's own console, with the launcher's token
        # A login's steps after the password (D-146): no session yet, each checks the login half way is at its step.
        "GET /login/new-password", "POST /login/new-password", "GET /login/authenticator",
        "POST /login/authenticator", "GET /login/code", "POST /login/code",
        # The first sign-in (D-243): admin / admin typed on the computer running AP Coder, its own password chosen.
        "GET /login/first", "POST /login/first",
    ),
    **_rules(
        SIGNED_IN,
        "GET /logout", "POST /logout", "GET /account/password", "POST /account/password",
        "POST /account/sessions/end-others", "GET /",
    ),
    **_rules(
        VIEW,
        # The review queue and the invoices, their pages and approved copies.
        "GET /review", "GET /review/{invoice_id:int}", "GET /review/{invoice_id:int}/page/{number:int}.png",
        "GET /review/{invoice_id:int}/words", "GET /review/{invoice_id:int}/reader",
        "GET /review/{invoice_id:int}/approved.pdf",
        "GET /review/vendors.json",  # the vendor list the screen picks from (no bank details in it, D-160)
        "GET /review/accounts.json",  # the chart's accounts the Account boxes pick from (D-214)
        "GET /search", "GET /search/export.csv", "GET /search/export.xlsx", "GET /search/{invoice_id:int}/approved.pdf",
        # The exports list, the reports and their downloads.
        "GET /exports", "GET /exports/duplicates.csv",
        "GET /month-end", "GET /month-end/accruals.csv", "GET /month-end/accruals.xlsx",
        "GET /sales-tax", "GET /sales-tax/claims.csv", "GET /sales-tax/self-assessment.csv",
        "GET /statements", "GET /statements/reconciliation.csv", "GET /statements/reconciliation.xlsx",
        "GET /spend", "GET /spend/data.xlsx",
        "GET /insights", "GET /insights/business-case",
        "GET /help", "GET /help/quick-start", "GET /help/report",
        "GET /jobs/{name}",  # how far a job got: the job's own permission besides (JOB_NEEDS)
        # How far a download made by the server's background process got (D-169): the asker's own, asked by its route.
        "GET /downloads/{job_id:int}",
    ),
    **_rules(
        ACTIVITY,
        "GET /activity", "GET /activity/events.csv", "GET /activity/controls-report",
    ),
    **_rules(
        MANAGE,
        # A manager confirming an invoice's cost allocation (D-138): each route checks the request is theirs.
        "GET /manager", "GET /manager/{request_id:int}", "GET /manager/{request_id:int}/page/{number:int}.png",
        "POST /manager/{request_id:int}/answer",
    ),
    **_rules(
        IMPORT,
        # Bringing invoices in, several files that are one voucher (D-216), the emails' files, a failed one again.
        "GET /process", "POST /process/upload", "POST /process/folder", "GET /process/status",
        "POST /process/voucher",
        "GET /process/uploads",  # View uploads: the batches brought in, everyone's (D-426)
        "GET /process/inbox/{entry_id}/file/{n}", "POST /process/inbox/{entry_id}/to-queue/{n}",
        "POST /process/inbox/{entry_id}/done", "POST /review/{invoice_id}/retry",
        # Statements compared.
        "POST /statements/upload", "POST /statements/emailed/{entry_id}/{n}",
    ),
    **_rules(
        CODE,
        # The review screen: edits, checks, park, reject, reopen; making joined files separate invoices again (D-216).
        "POST /review/{invoice_id:int}/separate",
        "POST /review/{invoice_id:int}/vendor", "POST /review/{invoice_id:int}/check",
        "POST /review/{invoice_id:int}/why",
        "POST /review/{invoice_id:int}/park", "POST /review/{invoice_id:int}/reject",
        "POST /review/{invoice_id:int}/note", "POST /review/{invoice_id:int}/teach",
        "POST /review/{invoice_id:int}/split", "POST /review/{invoice_id:int}/apply-rules",
        "POST /review/{invoice_id:int}/po-coding", "POST /review/{invoice_id:int}/suggestion",
        "POST /review/{invoice_id:int}/fill-lines", "POST /review/{invoice_id:int}/read-pages",
        "POST /review/{invoice_id:int}/review-again", "POST /review/{invoice_id:int}/start-over",
        "POST /review/{invoice_id:int}/resume", "POST /review/{invoice_id:int}/restore",
        # Sending an invoice to its manager, the request email, an answer given by email, withdrawing (D-138).
        "POST /review/{invoice_id:int}/manager", "GET /manager/{request_id:int}/email.eml",
        "POST /manager/{request_id:int}/record", "POST /manager/{request_id:int}/withdraw",
        "GET /manager/{request_id:int}/reply",  # the reply kept with an answer given by email (B-1552)
        "POST /review/{invoice_id:int}/correct",
        # The queue: reopen, back from parked; the directory's saved views.
        "POST /review/{invoice_id}/reopen", "POST /review/{invoice_id}/unpark",
        "POST /search/{invoice_id:int}/unpark",
        "POST /search/presets", "POST /search/presets/default", "POST /search/presets/delete",  # their saved views
        # Vendors' hold and notes (off hold: controls, D-142), the setup's pages, what was learned.
        "GET /vendors", "POST /vendors/save",
        "GET /vendors/{key:path}",  # a vendor's own page: as the list
        "GET /accounts", "GET /accounts/{table}.csv", "GET /accounts/bank/template.csv",
        "GET /jde-files",  # what is loaded of JD Edwards' exports (loading them: setup)
        "GET /jde-files/template/{key}",  # a blank template of a report's columns (D-234)
        "GET /imports/template/{key}",  # the same, of any import of the app
        # The rows of what is loaded, and their Excel and CSV (D-221): whoever opens the page; changing a row is setup.
        "GET /jde-files/loaded/{what}", "GET /jde-files/loaded/{what}.csv", "GET /jde-files/loaded/{what}.xlsx",
        "GET /purchase-orders", "GET /purchase-orders/template.csv",
        "GET /learning", "POST /learning/lessons/explain",
        # The fixed coding rules: anyone who reviews invoices adds, changes, removes and undoes them; every change is
        # kept with who made it (D-217).
        "GET /rules", "POST /rules", "POST /rules/add", "POST /rules/undo",
    ),
    **_rules(
        APPROVE,
        # The first approval, undoing one's own, bulk approval and how far one's own got (D-185).
        "POST /review/{invoice_id:int}/approve", "POST /review/{invoice_id:int}/undo-approve",
        "POST /review/bulk-approve", "GET /review/bulk", "GET /review/bulk/status",
    ),
    **_rules(
        EXPORT,
        # Export batches and their downloads.
        "POST /exports/create", "GET /exports/batches/{batch:int}/download",
        "POST /exports/batches/{batch:int}/download",  # the JD Edwards ZIP: its download is recorded (D-135)
        "GET /exports/batches/{batch:int}/approved-pdfs.zip", "GET /exports/jde/dry-run.txt",
        "POST /exports/batches/{batch:int}/jde-api/dry-run",  # the JDE API's dry run: nothing posted (D-104)
        "POST /spend/data",  # the Spend data workbook made in the background, for everyone (D-156)
    ),
    **_rules(
        FINAL,
        "POST /review/{invoice_id}/final-approve", "POST /review/{invoice_id}/send-back",
    ),
    **_rules(
        POST,
        # The go-ahead to post vouchers to JD Edwards through the API, and its queue (D-104).
        "POST /exports/batches/{batch:int}/jde-api/post", "POST /exports/jde-api/retry",
    ),
    **_rules(
        CONTROLS,
        # Our bank accounts typed in, changed and removed: the AP manager's, as an Admin's (D-220). A Clerk sees them
        # and picks one on an invoice; importing a file of them is setup.
        "POST /accounts/bank/save", "POST /accounts/bank/remove",
    ),
    **_rules(
        UNDO,
        "POST /review/{invoice_id}/delete", "POST /exports/batches/{batch:int}/undo",
        "POST /exports/batches/{batch:int}/jde-api/release",  # a voucher checked in JD Edwards, released (D-107)
    ),
    **_rules(
        SETUP,
        "POST /review/sample-gl",
        "POST /exports/register/upload", "POST /exports/register/import", "POST /exports/register/clear",
        "POST /accounts/sample", "POST /accounts/bank/upload", "POST /accounts/bank/import",
        "POST /accounts/{table}/upload", "POST /accounts/{table}/import", "POST /accounts/{table}/save",
        "POST /accounts/tax", "POST /accounts/intercompany", "POST /accounts/policy",
        "POST /vendors/master/upload", "POST /vendors/master/import",
        "POST /purchase-orders/upload", "POST /purchase-orders/import", "POST /purchase-orders/sample",
        "POST /purchase-orders/status", "POST /purchase-orders/delete", "POST /purchase-orders/tolerance",
        "POST /learning/lessons/retire", "POST /learning/suppliers/hold", "POST /learning/suppliers/allow",
        "POST /learning/suppliers/reset-layout", "POST /learning/memory/forget", "POST /learning/history/upload",
        "POST /learning/history/teach", "POST /learning/history/forget", "GET /learning/training.zip",
        # JD Edwards' journal: as the past coding
        "POST /learning/journal/load", "POST /learning/journal/forget", "POST /learning/journal/as-table",
        # JD Edwards files: the chart, the business units, the suppliers, the journal and the voucher list loaded
        "POST /jde-files/chart/upload", "POST /jde-files/chart/load", "POST /jde-files/units/upload",
        "POST /jde-files/units/load", "POST /jde-files/chart/settings",
        "POST /jde-files/suppliers/upload", "POST /jde-files/suppliers/load",
        "POST /jde-files/journal/upload", "POST /jde-files/journal/load", "POST /jde-files/journal/forget",
        "POST /jde-files/vouchers/upload", "POST /jde-files/vouchers/load",
        "POST /jde-files/{card}/upload-table", "POST /jde-files/{card}/load-table",  # PO lines, terms, tax areas
        "POST /jde-files/workbook/upload", "POST /jde-files/workbook/load",  # every report in one workbook (D-266)
        "POST /jde-files/meals", "POST /jde-files/company",
        "POST /jde-files/dates",  # how dates that read two ways are read when a file does not show it
        "POST /jde-files/aai/use", "POST /jde-files/aai/intercompany",  # an object the AAIs offer, by a click
        "POST /jde-files/fiscal/use",  # a company's open period its fiscal date pattern offers, by a click
        "POST /jde-files/loaded/{what}/edit",  # a row of the chart, the business units or the suppliers, by hand
    ),
    **_rules(
        SETTINGS,
        "POST /process/open-folder", "POST /demo/load", "POST /demo/remove",
        "POST /demo/samples", "POST /demo/harder", "POST /demo/restart",  # the live demo's: refused anywhere else
        "POST /exports/layout", "POST /exports/layout/preview",
        "POST /insights/assumptions",
        # A demo's only (D-440): 404 on a server, whoever asks
        "GET /time-saved", "POST /time-saved/assumptions", "POST /time-saved/open/{invoice_id:int}",
        "GET /reading-report", "GET /reading-report/counts.txt",  # 404 on a server too (D-452)
        "GET /settings", "GET /settings/{tab}", "GET /settings/azure-check", "POST /settings/azure-check",
        "POST /settings/azure-check/test", "POST /settings/review",
        "POST /settings/data/open-folder", "POST /help/report/open-logs", "POST /settings/data/backup",
        "POST /settings/data/backup-copy", "GET /settings/data/backups/{name}", "POST /settings/data/restore",
        "POST /settings/data/backup-time",
        "POST /settings/about/show",
        "POST /settings/about/screens",  # the queue's card of an older laptop data folder; never shown here (D-221)
        "POST /settings/reading/reviewer", "POST /settings/reading/check",
        "POST /settings/reading/self-test", "GET /settings/reading/self-test", "POST /settings/reading/load-model",
        "POST /settings/reading/azure", "POST /settings/reading/azure-test", "POST /settings/automation/touchless",
        "POST /settings/reading/servers",  # the backup model servers (D-180)
        "POST /settings/automation/limit", "POST /settings/jde", "POST /settings/jde/gl-map",
        "POST /settings/jde/gl-map/upload", "POST /settings/jde/gl-map/import", "POST /settings/jde/tax-map",
        "POST /settings/jde/us-tax",
        "POST /settings/jde/terms", "POST /settings/jde/an8", "POST /settings/jde/posting",
        "GET /settings/jde/worksheet.xlsx",
        "POST /settings/jde/worksheet/upload", "POST /settings/jde/worksheet",
        "POST /settings/jde/api", "POST /settings/jde/api/test", "POST /settings/jde/api/sync",  # D-104
        "POST /settings/hub", "POST /settings/hub/run",  # the finance hub feed (D-103)
        "GET /help/report/setup",  # the server's versions, settings and names (D-109)
    ),
    **_rules(
        USERS,
        "GET /admin/users", "POST /admin/users/add", "POST /admin/users/{user_id:int}/reset",
        "POST /admin/users/{user_id:int}/role", "POST /admin/users/{user_id:int}/deactivate",
        "POST /admin/users/{user_id:int}/cost-centers",
        "POST /admin/users/{user_id:int}/activate", "POST /admin/users/addresses/unlock",
        "POST /admin/users/{user_id:int}/reset-authenticator",  # set up again at the next login (D-146)
        "POST /admin/users/usernames/unlock",
        # The Admin panel (D-249): its overview, a person's page, signing someone out everywhere, the sign-in.
        "GET /admin", "GET /admin/users/{user_id:int}", "POST /admin/users/{user_id:int}/sign-out",
        "GET /admin/sign-in",
        # Its roles (D-250): the list, a new one (from a copy), one role, made, saved, deleted.
        "GET /admin/roles", "GET /admin/roles/new", "GET /admin/roles/{key}", "POST /admin/roles/add",
        "POST /admin/roles/{key}/save", "POST /admin/roles/{key}/delete",
    ),
}  # fmt: skip

# What seeing a job's progress needs (GET /jobs/{name}): the permission that may start it (D-109), or use what it
# makes (the Spend workbook, D-156). Any other job: every permission an Admin has.
JOB_NEEDS = {"process": VIEW, "jde-api": EXPORT, "jde-sync": SETTINGS, "settings-doctor": SETTINGS,
             "azure-test": SETTINGS, "spend-data": VIEW}  # fmt: skip


def granted(who: str | Iterable[str] | None) -> frozenset[str] | None:
    """The permissions of ``who``: a set of them as it is, a built-in role's by its key; None for nobody, or a role
    key that is not a built-in one (a role made by an Admin comes with its permissions: ``Person.granted``)."""
    if who is None:
        return None
    if isinstance(who, str):
        return BUILT_IN.get(who)
    return frozenset(who)


def allowed(who: str | Iterable[str] | None, need: str) -> bool:
    """Whether someone with the permissions ``who`` (or a built-in role's key) may use a route that needs ``need``."""
    if need == OPEN:
        return True
    have = granted(who)
    if have is None:
        return False
    if need == SIGNED_IN:
        return True
    if need == MANAGE:
        return CONFIRM in have or CODE in have
    if need == ADMIN:
        return BUILT_IN[ADMIN_ROLE] <= have
    return need in have


def leaf_routes(routes: Any) -> list[Any]:
    """Every route of an app or router, routers included in it opened up, in the order requests are matched."""
    found: list[Any] = []
    for route in routes:
        inner = getattr(route, "original_router", None)  # FastAPI's include_router
        found.extend(leaf_routes(inner.routes) if inner is not None else [route])
    return found


def route_key(route: Any, method: str) -> tuple[str, str]:
    return (method, getattr(route, "path", ""))


def need_for(app: Any, scope: dict[str, Any]) -> str:
    """What the request needs: the rule of the route that answers it (a HEAD as its GET), ``OPEN`` for the styles
    and scripts, ``ADMIN`` for anything without a rule or no route at all."""
    method = str(scope.get("method") or "GET").upper()
    method = "GET" if method == "HEAD" else method
    probe = {**scope, "method": method}
    routes = getattr(app.state, "_leaf_routes", None) if app is not None else None
    if routes is None:
        routes = leaf_routes(getattr(app, "routes", []) or [])
        if app is not None:
            app.state._leaf_routes = routes
    for route in routes:
        try:
            match, _ = route.matches(probe)
        except Exception:  # noqa: BLE001 - a route that can't say: not this one
            continue
        if match == Match.FULL:
            path = getattr(route, "path", "")
            if not hasattr(route, "methods") and path in MOUNTS_OPEN:  # a Mount
                return OPEN
            return RULES.get(route_key(route, method), ADMIN)
    return ADMIN


NEEDS_KEPT = 4096  # (method, path) needs ``can`` remembers per app: the rail's, the buttons', each invoice opened


def can(app: Any, who: str | Iterable[str] | None, method: str, path: str) -> bool:
    """Whether ``who`` (permissions, or a built-in role) may send ``method`` to ``path`` (for the pages, to hide what
    can't be used). What the path needs is remembered per app: a page asks it for every rail entry and button it
    draws, and each answer walks the routes."""
    key = (method.upper(), path)
    kept = getattr(app.state, "_needs", None)
    if kept is None or len(kept) > NEEDS_KEPT:
        kept = app.state._needs = {}
    if key not in kept:
        scope = {"type": "http", "method": key[0], "path": path, "root_path": "", "query_string": b"", "headers": []}
        kept[key] = need_for(app, scope)
    return allowed(who, kept[key])
