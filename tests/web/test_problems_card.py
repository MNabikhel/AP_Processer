"""The Problems card (``web/templates/_problems.html``, ``core.render``'s ``problems_shown``): what went wrong while
AP Coder worked on its own (``core/problems.py``), on To review, the welcome page and Add invoices; not drawn at all
when nothing is shown, so those pages are then as they were."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

import jinja2
import pytest
from markupsafe import escape

from ap_coder.core import problems
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.core.store import _base as store_base
from ap_coder.erp import jde_ais
from ap_coder.erp.hub import run as hub_run
from ap_coder.ops import doctor
from ap_coder.web import core
from tests.conftest import ROOT
from tests.web.test_server_wording_and_console import GOOD, client_as
from tests.webclient import add_clean, client_for, enrol

CARD_PAGES = ("/review", "/process")  # the welcome page is /review before there is an invoice
INCLUDE = '{% include "_problems.html" %}'
LEAD = (
    "What went wrong while AP Coder worked on its own. Each one goes away once it works again, or once that work is "
    "switched off."
)


@pytest.fixture
def queue(tmp_path) -> Store:
    """The sample setup with one invoice: /review is the queue (a data folder apart from ``store``'s)."""
    store = Store(tmp_path / "queue" / "private" / "ap_coder.db")
    load_sample_setup(store)
    add_clean(store)
    return store


def _card(page: str) -> str:
    found = re.search(r'<section class="card[^"]*" id="problems".*?</section>', page, re.S)
    assert found, "no Problems card"
    return found.group(0)


def _started(store: Store, kind: str, hours: int) -> None:
    """``kind``'s entry as if it had started ``hours`` ago (local time, as the store writes it)."""
    at = (dt.datetime.now() - dt.timedelta(hours=hours)).isoformat(timespec="seconds")
    with store._conn() as conn:
        conn.execute("UPDATE problems SET first_at = ? WHERE kind = ?", (at, kind))


def _switched(store: Store, kind: str, on: bool = True) -> None:
    """The work ``kind`` records switched on (or off) by its own setting: JD Edwards' API steps (reading for the
    nightly sync, vouchers for the queue), the finance hub on a schedule. Its entry is shown only while it is on."""
    if kind == "finance_hub":
        store.set_setting(hub_run.KEYS["enabled"], "1" if on else "0")
        store.set_setting(hub_run.KEYS["every_hours"], "24")
        return
    steps = {"jde_sync": {"step1": on}, "jde_queue": {"step2": on}, "jde_background": {"step1": on}}[kind]
    store.set_setting(jde_ais.SETTING_KEY, jde_ais.AisSettings(**steps).to_json())


@pytest.fixture
def before(monkeypatch):
    """The pages as the code drew them before the card: each template without its include of the card (the only
    change to them), switched on and off by the test."""

    def strip(on: bool) -> None:
        if not on:
            monkeypatch.setattr(core.templates.env, "loader", real)
            return
        names = ("review.html", "review_welcome.html", "process.html")
        texts = {name: real.get_source(core.templates.env, name)[0].replace(INCLUDE, "") for name in names}
        monkeypatch.setattr(core.templates.env, "loader", jinja2.ChoiceLoader([jinja2.DictLoader(texts), real]))

    real = core.templates.env.loader
    return strip


def test_two_problems_open_show_the_card_on_review_the_welcome_page_and_add_invoices(store, queue):
    for db in (store, queue):
        db.note_problem("backup", times=5)
        _started(db, "backup", 3)
        _switched(db, "jde_sync")
        problems.went_wrong(db, "jde_sync")
        shown = problems.shown(db)
        assert [i["kind"] for i in shown] == ["backup", "jde_sync"]
        client = client_for(db)
        for url in CARD_PAGES:
            page = client.get(url).text
            card = _card(page)
            assert page.count('id="problems"') == 1, url
            assert "<h4" in card and "Problems</h4>" in card and LEAD in card, url
            assert "2 problems" in card, url
            for item in shown:
                assert f"<b>{escape(item['title'])}</b>" in card and str(escape(item["todo"])) in card, url
            assert "Started 3 hours ago; failed 5 times so far." in card, url
            assert "Started just now; failed 1 time so far." in card, url
    assert "Welcome" in client_for(store).get("/review").text  # (the welcome page: no invoice yet)
    assert 'class="rq-kpis' in client_for(queue).get("/review").text  # (the queue)


def test_a_kind_several_processes_write_says_when_it_started_and_no_count(queue):
    queue.note_problem("import_queue", times=40)
    _started(queue, "import_queue", 2)
    card = _card(client_for(queue).get("/review").text)
    assert "Invoices waiting to be read could not be read." in card and "1 problem" in card
    assert "Started 2 hours ago." in card and "so far" not in card
    assert "Add invoices says why" in card  # (its {process})


def test_with_nothing_open_or_only_below_its_count_the_pages_are_as_before(store, queue, before):
    for db in (store, queue):
        client = client_for(db)
        for case in ("nothing", "below"):
            if case == "below":
                db.note_problem("import_queue", times=11)  # shown from its 12th
                db.note_problem("watch_files", times=2, n=4)  # from its 3rd
                db.note_problem("backup")
                problems.works_again(db, "backup")  # cleared
            for url in CARD_PAGES:
                now = client.get(url).text
                before(True)
                was = client.get(url).text
                before(False)
                assert 'id="problems"' not in now and now == was, (case, url)


def test_each_page_includes_the_card_on_a_line_it_already_had():
    """What the comparisons with ``before`` can't see: an include on a line of its own adds a newline to every page,
    in the page minus the include too. On a line the page already had, with nothing shown it is as it was."""
    for name in ("review.html", "review_welcome.html", "process.html"):
        source = core.templates.env.loader.get_source(core.templates.env, name)[0]
        lines = [line for line in source.splitlines() if INCLUDE in line]
        assert len(lines) == 1 and lines[0].replace(INCLUDE, "").strip(), name


def test_with_problems_open_a_page_is_its_page_before_and_the_card(queue, before):
    problems.went_wrong(queue, "backup")
    client = client_for(queue)
    for url in CARD_PAGES:
        now = client.get(url).text
        before(True)
        was = client.get(url).text
        before(False)
        assert now.replace(_card(now), "") == was, url


def test_an_entry_that_no_longer_applies_draws_no_card(queue, monkeypatch):
    queue.note_problem("backup")
    queue.note_problem("share_stopped", n=1)
    client = client_for(queue)
    assert "2 problems" in _card(client.get("/review").text)
    monkeypatch.setitem(problems._APPLIES, "backup", lambda store: False)  # its work switched off
    with queue._conn() as conn:  # the share's last stop 8 days ago (kept 7)
        conn.execute("UPDATE problems SET last_utc_at = ? WHERE kind = 'share_stopped'", (time.time() - 8 * 86400,))
    for url in CARD_PAGES:
        assert 'id="problems"' not in client.get(url).text, url


def test_the_pages_are_named_as_this_set_up_names_them(queue):
    _switched(queue, "jde_queue")
    queue.note_problem("jde_queue", times=problems.KINDS["jde_queue"].after, n=3)
    client = client_for(queue)
    assert "3 vouchers waiting for JD Edwards could not be sent" in _card(client.get("/review").text)
    assert "On Exports, open the batch" in _card(client.get("/review").text)
    queue.set_setting(core.SCREENS, core.SIMPLE)  # the short menu: JD Edwards' words
    assert "On To key into JDE, open the batch" in _card(client.get("/review").text)


def test_on_the_server_the_card_says_who_may_change_settings(queue):
    problems.went_wrong(queue, "backup")
    _switched(queue, "jde_sync")
    problems.went_wrong(queue, "jde_sync")
    server = _card(client_as(queue, "readonly").get("/review").text)
    assert "If you can&#39;t open Settings, tell someone who may change settings." in server
    assert "pilot tester" not in server
    assert 'href="/settings' not in server  # no link to a Settings tab the role can't open
    laptop = _card(client_for(queue).get("/review").text)
    assert "If you can&#39;t open Settings, tell the pilot tester." in laptop


def test_the_card_holds_no_text_of_the_failure(queue, tmp_path):
    secret = str(tmp_path / "Acme Supplies" / "INV-7731.pdf")
    try:
        raise OSError(f"[Errno 13] Permission denied: '{secret}'")
    except OSError:
        problems.went_wrong(queue, "backup")
    page = client_for(queue).get("/review").text
    assert "The daily backup was not made." in _card(page)
    assert "Acme" not in page and "INV-7731" not in page and "Permission denied" not in page


def test_a_start_this_build_does_not_write_neither_breaks_the_page_nor_reaches_it(queue):
    """An entry's start as another build or a hand may have left it: with a UTC offset (said in this computer's
    time), or not a time at all (its row shown without the line of when it started: no text of it on the page)."""
    problems.went_wrong(queue, "backup")
    _switched(queue, "jde_sync")
    problems.went_wrong(queue, "jde_sync")
    utc = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=3)).isoformat(timespec="seconds")
    with queue._conn() as conn:
        conn.execute("UPDATE problems SET first_at = ? WHERE kind = 'backup'", (utc,))
        conn.execute("UPDATE problems SET first_at = 'C:\\Acme Supplies\\INV-7731.pdf' WHERE kind = 'jde_sync'")
    client = client_for(queue)
    for url in CARD_PAGES:
        page = client.get(url)
        assert page.status_code == 200, url
        card = _card(page.text)
        assert "2 problems" in card and "The nightly JD Edwards sync did not finish." in card, url
        assert card.count("Started ") == 1 and "Started 3 hours ago; failed 1 time so far." in card, url
        assert "Acme" not in page.text and "INV-7731" not in page.text, url


def test_on_the_simple_screens_the_finance_hub_entry_says_how_to_see_its_tab(queue):
    """The Simple screens leave the Finance hub tab out of Settings (a new laptop's choice): the entry that sends a
    person there says how to show it; with every page shown it is as before."""
    queue.note_problem("finance_hub")
    _switched(queue, "finance_hub")
    way = "choose Everything under Settings → About → What is shown first"
    for screens, said in ((core.EVERYTHING, False), (core.SIMPLE, True)):
        queue.set_setting(core.SCREENS, screens)
        tabs = client_for(queue).get("/settings/data").text
        assert ('href="/settings/hub"' not in tabs) is said, screens
        card = _card(client_for(queue).get("/review").text)
        assert "Settings → Finance hub" in card and (way in card) is said, screens


@pytest.mark.parametrize("kind", ["jde_sync", "jde_queue", "jde_background", "finance_hub"])
def test_an_entry_whose_work_is_switched_off_is_on_no_card_doctor_line_or_readyz_until_it_is_on_again(queue, kind):
    """Its setting is the only thing that changes: off, the entry is shown nowhere; on, everywhere; off, gone."""
    queue.note_problem(kind, times=problems.KINDS[kind].after)
    for on in (False, True, False):
        _switched(queue, kind, on)
        client = client_for(queue)
        pages = [client.get(url).text for url in CARD_PAGES]
        line = next(c for c in doctor.store_checks(queue, server=False) if c.area == "background problems")
        ready = client.get("/readyz").json()["background_problems"]
        if on:
            title = str(escape(problems.shown(queue)[0]["title"]))
            assert all(title in _card(page) for page in pages), kind
            assert line.status == doctor.WARN and problems.KINDS[kind].short in line.detail, kind
            assert (ready["status"], ready["count"], ready["kinds"]) == ("warn", 1, [kind])
        else:
            assert not [page for page in pages if 'id="problems"' in page], kind
            assert line.status == doctor.PASS, kind
            assert (ready["status"], ready["count"], ready["kinds"]) == ("ok", 0, [])


def test_the_card_only_shows_it_has_no_button_and_adds_no_address(queue):
    problems.went_wrong(queue, "backup")
    client = client_for(queue)
    for url in CARD_PAGES:
        card = _card(client.get(url).text)
        assert "<form" not in card and "<button" not in card and "<a " not in card, url
    assert not [r.path for r in client.app.routes if "problem" in getattr(r, "path", "")]


def test_the_invoice_screen_and_help_show_no_card_and_no_reading_banner_moves(queue):
    problems.went_wrong(queue, "backup")
    client = client_for(queue)
    invoice_id = queue.list_invoices()[0]["id"]
    screen = client.get(f"/review/{invoice_id}").text
    assert 'id="problems"' not in screen and '<div class="banner' not in screen  # (B-467)
    assert 'id="problems"' not in client.get("/help").text
    assert '<div class="banner warn"' in client.get("/review").text  # (no LM Studio in tests: as before)


def test_a_page_with_problems_open_still_opens_one_database_connection(store, queue, before, monkeypatch):
    """As tests/web/test_web_review.py counts them: the card reads on the request's connection, so a page opens as
    many as it did before the card."""
    real = sqlite3.connect
    opened: list[str] = []

    def counting(*args, **kwargs):
        opened.append(str(args[0]))
        return real(*args, **kwargs)

    def connections(client, url: str) -> int:
        monkeypatch.setattr(store_base.sqlite3, "connect", counting)
        opened.clear()
        assert client.get(url).status_code == 200
        monkeypatch.setattr(store_base.sqlite3, "connect", real)
        return len(opened)

    for db in (store, queue):
        problems.went_wrong(db, "backup")
        client = client_for(db)
        for url in CARD_PAGES:
            assert 'id="problems"' in client.get(url).text
            now = connections(client, url)
            before(True)
            was = connections(client, url)
            before(False)
            assert now == was == 1, url


# --- In a process of its own, which loaded nothing but what that process loads --------------------------------------
# What says when a JD Edwards or finance hub entry still applies is given by the modules of that work
# (``problems.applies_while``); a process that never ran that work (a server's web worker, the doctor) gets it all
# the same. Each look is made once with that work switched off, then once with it on, by its settings only.
CONDITIONED = ["finance_hub", "jde_background", "jde_queue", "jde_sync"]
FRESH = """
import json, os, sys
from fastapi.testclient import TestClient
from ap_coder.core.store import Store

path = sys.argv[1]
data = os.path.dirname(path)


def worker():
    \"\"\"The app as a server's web worker builds it before it serves (uvicorn's factory), and a client of it.\"\"\"
    from ap_coder.web import server

    os.environ[server.WORKER_ENV] = json.dumps({"db": path, "address": "127.0.0.1", "insecure_http": False,
        "workers": 3, "secret": "00" * 32, "proxy": "", "certfile": "", "port": 8501, "token": "t", "data": data,
        "parent": os.getpid()})
    return TestClient(server.worker_app(), base_url="https://localhost", client=(sys.argv[2], 50000),
                      follow_redirects=False)


LOOK
off = look()
store = Store(path)
store.set_setting("jde_ais", json.dumps({"step1": True, "step2": True}))
store.set_setting("hub_enabled", "1")
store.set_setting("hub_every_hours", "24")
print(json.dumps([off, look()]))
"""


def in_a_fresh_process(store: Store, look: str, address: str = "127.0.0.1", server: bool = True) -> list:
    """``look`` (the source of a function ``look()`` that answers what one surface shows) run in a new Python process
    on ``store`` (``server``: in server mode, as a web worker is), with all that work off, then on: [off, on]. Each
    JD Edwards and finance hub entry is open beside the backup's, which no setting hides."""
    for kind in ("backup", *CONDITIONED):
        store.note_problem(kind, times=problems.KINDS[kind].after)
    env = {**os.environ, "AP_PRIVATE_DIR": str(store.path.parent), "AP_SERVER_MODE": "1" if server else "0"}
    done = subprocess.run([sys.executable, "-c", FRESH.replace("LOOK", look), str(store.path), address],
                          capture_output=True, text=True, env=env, cwd=ROOT, timeout=180)  # fmt: skip
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.splitlines()[-1])


def test_the_card_alone_gives_the_conditions_in_a_process_that_loaded_nothing_else(store):
    """``core.problems_shown`` with no page, no app and no module of that work loaded."""
    look = """
seen = []


def look():
    from types import SimpleNamespace
    from ap_coder.web import core

    seen.append([m for m in sys.modules if m.startswith(("ap_coder.erp", "ap_coder.web.pages.", "ap_coder.web.app"))])
    assert not seen[0], seen[0]
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    return sorted(i["kind"] for i in core.problems_shown(request, Store(path)))
"""
    assert in_a_fresh_process(store, look) == [["backup"], ["backup", *CONDITIONED]]


def test_a_server_web_workers_review_page_shows_only_what_applies(store):
    uid = store.add_user("reader", GOOD, role="readonly", display_name="Reader")
    with store._conn() as conn:
        conn.execute("UPDATE users SET must_change = 0 WHERE id = ?", (uid,))
    enrol(store, uid)
    look = f"""
def look():
    import re

    client = worker()
    from tests.webclient import sign_in  # (once the worker is built: it loads the dashboard's modules)

    assert sign_in(client, "reader", {GOOD!r}).status_code in (200, 303)
    return sorted(re.findall(r'id="problem-(\\w+)"', client.get("/review").text))
"""
    off, on = in_a_fresh_process(store, look, address="10.0.0.5")
    assert (off, on) == (["backup"], ["backup", *CONDITIONED])
