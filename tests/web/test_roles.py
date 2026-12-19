"""Every route of the dashboard × every role, in server mode (web/roles.py, D-98).

The routes are walked from the app itself, so a route added without a rule in ``roles.RULES`` fails here (and is
closed to all but an Admin until it gets one). Each request goes through the real ``Identity`` middleware with a real
session; what it lets through reaches a stub instead of the page, so nothing is changed, deleted or started."""

from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from ap_coder.core.store import Store
from ap_coder.core.store.users import ROLES
from ap_coder.web import roles
from ap_coder.web.app import create_app
from ap_coder.web.identity import SESSION_COOKIE, Identity
from tests.ai.test_lessons import client_store  # noqa: F401 - the fixture
from tests.webclient import PAGE, enrol, web_settings

GOOD = "correct horse battery"


def app_routes(app) -> list[tuple[str, str]]:
    found = []
    for route in roles.leaf_routes(app.routes):
        if isinstance(route, APIRoute):
            found += [(method, route.path) for method in sorted(route.methods)]
    return found


def concrete(path: str) -> str:
    """An address the route answers: each {parameter} as 1."""
    return re.sub(r"\{[^}]+\}", "1", path)


class Probe:
    """The Identity middleware of server mode in front of a stub: "passed" when it lets the request through."""

    def __init__(self, app) -> None:
        self.app = app

        async def passed(scope, receive, send):
            await PlainTextResponse("passed")(scope, receive, send)

        self.guard = Identity(passed, secret=b"test", server=True)

    async def __call__(self, scope, receive, send):
        scope["app"] = self.app
        await self.guard(scope, receive, send)


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    store = Store(tmp_path_factory.mktemp("roles") / "ap_coder.db")
    app = create_app(web_settings(), store, start_reader=False, server=True)
    tokens = {}
    for role in ROLES:
        uid = store.add_user(f"the.{role}", GOOD, role=role)
        with store._conn() as conn:
            conn.execute("UPDATE users SET must_change = 0 WHERE id = ?", (uid,))
        enrol(store, uid)  # its authenticator app set up (D-146)
        tokens[role] = store.start_session(uid)
    client = TestClient(Probe(app), base_url="http://localhost", client=("10.0.0.5", 50000), follow_redirects=False)
    return app, tokens, client


def test_every_route_has_a_rule_and_every_rule_a_route(setup):
    app, _, _ = setup
    routes = set(app_routes(app))
    assert sorted(routes - set(roles.RULES)) == [], "a route without a rule in web/roles.py RULES"
    assert sorted(set(roles.RULES) - routes) == [], "a rule in web/roles.py RULES for a route that is gone"


def test_a_route_without_a_rule_needs_an_admin(setup, tmp_path):
    app = create_app(web_settings(), Store(tmp_path / "a.db"), start_reader=False, server=True)
    app.add_api_route("/brand-new", lambda: {"ok": True}, methods=["GET", "POST"])
    for method in ("GET", "POST"):
        scope = {"type": "http", "method": method, "path": "/brand-new", "root_path": "", "query_string": b"",
                 "headers": []}  # fmt: skip
        assert roles.need_for(app, scope) == roles.ADMIN
    assert roles.need_for(app, {**scope, "path": "/no/such/page"}) == roles.ADMIN
    assert not roles.allowed("approver", roles.ADMIN) and roles.allowed("admin", roles.ADMIN)


@pytest.mark.parametrize("role", [None, *ROLES])
def test_every_route_for_every_role(setup, role):
    app, tokens, client = setup
    wrong: list[str] = []
    for method, path in app_routes(app):
        need = roles.RULES[(method, path)]
        url = concrete(path)
        scope = {"type": "http", "method": method, "path": url, "root_path": "", "query_string": b"", "headers": []}
        if roles.need_for(app, scope) != need:  # the address must land on its own route's rule
            wrong.append(f"{method} {url}: lands on another route's rule")
            continue
        headers = {**PAGE, "Accept": "text/html"}
        if role is not None:
            headers["Cookie"] = f"{SESSION_COOKIE}={tokens[role]}"
        answer = client.request(method, url, headers=headers)
        if need == roles.OPEN or (role is not None and roles.allowed(role, need)):
            ok = answer.status_code == 200 and answer.text == ("" if method == "HEAD" else "passed")
        elif role is None:
            ok = answer.status_code == (303 if method == "GET" else 401)
            ok = ok and (method != "GET" or answer.headers["location"].startswith("/login?next="))
        else:
            ok = answer.status_code == 403
        if not ok:
            wrong.append(f"{method} {url} ({need}): {answer.status_code}")
    assert wrong == []


@pytest.mark.parametrize("role", ROLES)
def test_the_error_page_sends_each_role_to_a_page_it_may_open(setup, role):
    """B-2111: a Manager's "Not allowed" page offered *Go to the review queue*, which a Manager can't open (another
    refusal); the rail counted a Manager's approvals, who gives none; and the Users page's list of the roles left
    the Manager out."""
    app, tokens, _ = setup
    client = TestClient(app, base_url="http://localhost", client=("10.0.0.5", 50000), follow_redirects=False)
    headers = {"Accept": "text/html", "Cookie": f"{SESSION_COOKIE}={tokens[role]}"}
    page = client.get("/no-such-page", headers=headers)
    assert page.status_code == (404 if role == "admin" else 403)
    offered = re.findall(r'<a class="btn" href="([^"]+)"', page.text.split('<div class="row center">', 1)[1])
    assert offered and all(roles.can(app, role, "GET", href) for href in offered), offered
    assert ("approved today" in page.text) == (role != "manager")
    if role == "admin":
        listed = client.get("/admin/users", headers=headers).text.split("<h4>The roles</h4>", 1)[1]
        assert re.findall(r"<li><b>([^<]+)</b>", listed) == ["Read-only", "Clerk", "Approver", "Admin", "Manager"]


def test_what_each_role_may_do(setup):
    """The table as the plan put it, independently of how RULES is written."""
    app, _, _ = setup

    def may(role, route):
        method, _, path = route.partition(" ")
        return roles.can(app, role, method, path)

    for route in app_routes(app):  # Read-only changes nothing (its own password and logout aside)
        if route[0] != "GET" and route[1] not in (
            "/logout",
            "/account/password",
            "/account/sessions/end-others",
            "/login",
            "/login/new-password",  # a login's own steps before its session (D-146)
            "/login/authenticator",
            "/login/code",
            "/login/first",  # the first sign-in's own password (D-243)
            "/who",
            "/shutdown",
        ):
            assert not may("readonly", f"{route[0]} {concrete(route[1])}"), route
        assert may("admin", f"{route[0]} {concrete(route[1])}"), route
    for route in (
        "GET /review",
        "GET /review/1",
        "GET /review/1/page/1.png",
        "GET /review/vendors.json",  # as the screen it is fetched for (D-160)
        "GET /review/accounts.json",  # as the screen too (D-214)
        "GET /exports",
        "GET /help",
        "GET /insights",
        "GET /spend",
        "GET /activity",
        "GET /month-end",
        "GET /account/password",
    ):
        assert may("readonly", route), route
    for route in (
        "POST /process/upload",
        "POST /review/1/approve",
        "POST /review/1/check",
        "POST /review/1/park",
        "POST /review/1/reject",
        "POST /review/1/reopen",
        "POST /review/1/undo-approve",
        "POST /review/bulk-approve",
        "POST /exports/create",
        "GET /exports/batches/1/download",
        "POST /exports/batches/1/download",
        "POST /vendors/save",
        "GET /vendors/larchmont%20rentals%20%23C%2F7",  # a vendor's own page (its key quoted whole), as the list
        "GET /process",
        "GET /rules",  # the fixed coding rules: anyone who reviews invoices changes and undoes them (D-217)
        "POST /rules",
        "POST /rules/add",
        "POST /rules/undo",
    ):
        assert may("clerk", route) and not may("readonly", route), route
    for route in ("POST /review/1/final-approve",):
        assert may("approver", route) and not may("clerk", route), route
    for route in (
        "GET /settings",
        "POST /settings/review",
        "GET /admin/users",
        "POST /admin/users/add",
        "POST /settings/jde",
        "POST /accounts/gl_accounts/import",
        "POST /vendors/master/import",
        "POST /accounts/tax",
        "POST /accounts/intercompany",
        "POST /settings/data/backup",
        "POST /settings/data/restore",
        "POST /review/1/delete",
        "POST /settings/azure-check",
        "POST /learning/memory/forget",
        "POST /learning/history/forget",
        "POST /learning/journal/load",
        "POST /learning/journal/forget",
        "POST /learning/journal/as-table",
        "GET /settings/data/backups/x.db",
    ):
        assert may("admin", route) and not may("approver", route), route


def test_the_why_question_is_answered_by_the_person_who_approved_and_nobody_else(client_store):  # noqa: F811
    """B-2291: any Clerk could answer "one-off" for another person's approval and so forget what it taught, which
    Learning's Forget keeps for an Admin. The answer is the approver's own; an Admin forgets the house way."""
    from ap_coder.ai import lessons
    from tests.ai.test_why_question import _asked, _recode
    from tests.web.test_web_invoice import form_of

    _, store, ids = client_store
    app = create_app(web_settings(), store, start_reader=False, server=True)
    client = TestClient(app, base_url="http://localhost", client=("10.0.0.5", 50000), follow_redirects=False)
    who = {}
    for name, role in (("ann", "clerk"), ("bob", "clerk"), ("cy", "approver"), ("dee", "admin"), ("eve", "readonly")):
        uid = store.add_user(name, GOOD, role=role, display_name=name.title(), must_change=False)
        enrol(store, uid)
        who[name] = {**PAGE, "Cookie": f"{SESSION_COOKIE}={store.start_session(uid)}"}
    done = client.post(f"/review/{ids[0]}/approve", data=form_of(store, ids[0], _recode), headers=who["ann"]).json()
    url, key = _asked(client.get(done["redirect"], headers=who["ann"]).text).groups()
    line = store.why_asked(ids[0])["line_number"]

    def taught():
        rows = [r["id"] for r in store.feedback_rows() if r["invoice_id"] == ids[0] and r["line_number"] == line]
        return rows, store.lesson(key)["corrected"], store.lesson(key)["explanation"] or ""

    before = taught()
    assert before[0] and before[1:] == (1, "")
    for name in ("bob", "cy", "dee", "eve"):
        for answer in ({"reason": lessons.ONE_OFF}, {"answer": f"{name} says so"}, {"reason": lessons.KIND}):
            refused = client.post(url, data={"situation": key, **answer}, headers=who[name])
            assert refused.status_code == 403, (name, answer, refused.text)
            if name != "eve":  # (a Read-only account is stopped before the page, in the role's own words)
                assert refused.json()["error"] == ("That question was asked of Ann, who approved this invoice: only "
                                                   "Ann can answer it. Nothing was changed.")  # fmt: skip
            assert taught() == before and store.events(ids[0], ["lesson_one_off", "lesson_explained"]) == []
    # Forget stays an Admin's, on Learning; and the question is still Ann's to answer.
    forget = {"ids": [str(i) for i in before[0]]}
    assert client.post("/learning/memory/forget", data=forget, headers=who["bob"]).status_code == 403
    assert client.post(url, data={"situation": key, "answer": "staff meals"}, headers=who["ann"]).json()["ok"]
    assert store.lesson(key)["explanation"] == "staff meals"
    assert client.post("/learning/memory/forget", data=forget, headers=who["dee"]).status_code in (200, 303)
    assert taught()[0] == []


def test_use_jd_edwards_tax_areas_keeps_the_settings_pages_rule_and_its_save_the_tax_maps(setup):
    """D-387: "Use JD Edwards' tax areas" is the JD Edwards settings page with a query, so it needs what the page
    needs; what it fills is saved only by Save the tax areas, under that route's own rule (and its request check,
    which the route keeps as it was)."""
    from ap_coder.web.pages.settings_jde import FILL_QUERY

    app, tokens, client = setup
    query = "=".join(FILL_QUERY).encode()
    scope = {"type": "http", "method": "GET", "path": "/settings/jde", "root_path": "", "query_string": query,
             "headers": []}  # fmt: skip
    assert roles.need_for(app, scope) == roles.RULES[("GET", "/settings/{tab}")]
    need = roles.RULES[("POST", "/settings/jde/tax-map")]
    for role in ROLES:
        cookie = {"Cookie": f"{SESSION_COOKIE}={tokens[role]}"}
        shown = client.get(f"/settings/jde?{query.decode()}", headers={**PAGE, "Accept": "text/html", **cookie})
        assert shown.status_code == (200 if roles.allowed(role, roles.RULES[("GET", "/settings/{tab}")]) else 403)
        saved = client.post("/settings/jde/tax-map", headers={**PAGE, **cookie})
        assert saved.status_code == (200 if roles.allowed(role, need) else 403), role


def test_approving_and_exporting_each_need_their_own_permission(tmp_path):
    """A role made on the Admin panel that reviews and codes invoices but was not given "Approve invoices" can't
    approve one (alone or in bulk), and one not given "Make export batches" can't export or download a batch: each is
    its own permission, never what coding gives. The built-in Clerk has all three, so only a role made with some of
    them shows it; neither gives the second approval. (Its own data: the roles it makes would show on the module's
    Users page.)"""
    store = Store(tmp_path / "ap_coder.db")
    app = create_app(web_settings(), store, start_reader=False, server=True)
    client = TestClient(Probe(app), base_url="http://localhost", client=("10.0.0.5", 50000), follow_redirects=False)
    approving = ("POST /review/1/approve", "POST /review/bulk-approve", "POST /review/1/undo-approve")
    exporting = ("POST /exports/create", "GET /exports/batches/1/download", "POST /exports/batches/1/download",
                 "GET /exports/batches/1/approved-pdfs.zip", "GET /exports/jde/dry-run.txt")  # fmt: skip
    made = {"Codes only": ["view", "import", "code"], "Codes and approves": ["view", "code", "approve"],
            "Codes and exports": ["view", "code", "export"]}  # fmt: skip
    wrong = []
    for name, permissions in made.items():
        uid = store.add_user(f"the.{name.split()[-1]}", GOOD, role=store.add_role(name, permissions), must_change=False)
        enrol(store, uid)
        headers = {**PAGE, "Accept": "text/html", "Cookie": f"{SESSION_COOKIE}={store.start_session(uid)}"}
        for route in (*approving, *exporting, "POST /review/1/final-approve"):
            may = (route in approving and "approve" in permissions) or (route in exporting and "export" in permissions)
            method, _, url = route.partition(" ")
            if client.request(method, url, headers=headers).status_code != (200 if may else 403):
                wrong.append(f"{name}: {route}")
    assert wrong == []
