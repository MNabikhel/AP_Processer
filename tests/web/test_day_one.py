"""Day one of a pilot: what a pilot tester meets first (the queue's Ready, the line grid, the vendor note, the
second approval, the export's supplier numbers, the Reading tab, one "approved as coded", the import list, the first
steps and the words of the docs)."""

from __future__ import annotations

import copy
import datetime as dt
import importlib
import json
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ap_coder.core.config import Settings
from ap_coder.core.reference_data import UNASSIGNED
from ap_coder.core.store import REVIEW, Store, load_sample_setup
from ap_coder.web.app import create_app
from ap_coder.web.pages import MORE_MODULES, PAGES
from tests.stores import demo_store  # noqa: F401  (the tests' store)
from tests.webclient import PAGE, REVIEW_SCREEN

# Every page module imported now, before `me` patches web/core.py: a module imported while it is patched would keep
# the patched `reviewer` it imports by name, for the tests of the files that run after this one.
for _module in [*MORE_MODULES, *(p.module for p in PAGES if p.module)]:
    importlib.import_module(f"ap_coder.web.pages.{_module}")


@pytest.fixture(scope="module")
def demo_db(cost_centers_demo_template):
    """The demo invoices and the sample cost centers (the demo has none: D-53), made once a run (tests/conftest.py)."""
    return cost_centers_demo_template


@pytest.fixture(autouse=True)
def me(monkeypatch):
    """A fixed reviewer and login (not this computer's)."""
    for module in ("ap_coder.web.core", *REVIEW_SCREEN, "ap_coder.web.pages.review"):
        monkeypatch.setattr(f"{module}.reviewer", lambda: "Jordan Lee", raising=False)
        monkeypatch.setattr(f"{module}.login", lambda: "jlee", raising=False)


def check(client: TestClient, invoice_id: int) -> dict:
    response = client.post(f"/review/{invoice_id}/check", data={}, headers=PAGE)
    assert response.status_code == 200, response.text
    return response.json()


def without_cost_centers(store: Store) -> int:
    """A clean demo invoice with every line's cost center left blank, as the coder leaves them on the sample setup:
    no check error, confidence above the threshold."""
    inv = store.get_invoice(next(i for i in store.list_invoices(REVIEW) if not i["requires_review"])["id"])
    output = copy.deepcopy(inv["ai_output"])
    for li in output["line_items"]:
        li["predicted_cost_center"] = UNASSIGNED
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET ai_output = ? WHERE id = ?", (json.dumps(output), inv["id"]))
    return inv["id"]


# --- 1. Ready means approvable ---------------------------------------------------------------------------------------


def test_the_queue_never_calls_ready_an_invoice_whose_review_screen_blocks_approval(client, store, tmp_path):
    invoice_id = without_cost_centers(store)
    queue = client.get("/review").text
    at = queue.index(f'href="/review/{invoice_id}"')
    row = queue[queue.rindex("<li", 0, at) : queue.index("</li>", at)]
    assert 'class="rq-row attn"' in row and "Ready" not in row
    assert "Pick a cost center for" in row
    # each row's link carries the view it is in (B-1592)
    assert f'href="/review/{invoice_id}?show=ready"' not in client.get("/review?show=ready").text
    assert f'href="/review/{invoice_id}?show=attention"' in client.get("/review?show=attention").text
    assert check(client, invoice_id)["allow"] is False  # the review screen: Approve disabled


def test_every_invoice_the_queue_calls_ready_can_be_approved_on_its_screen(client, store, tmp_path):
    without_cost_centers(store)
    ready = client.get("/review?show=ready").text
    for inv in store.list_invoices(REVIEW):
        if f'href="/review/{inv["id"]}?show=ready"' in ready:  # the row's link carries the view (B-1592)
            assert check(client, inv["id"])["allow"], inv["vendor_name"]


def test_the_queue_decodes_each_invoices_coding_once_not_on_every_load(store, monkeypatch):
    """B-210: /review decoded the coding and checks of every waiting invoice on each load (0.23 s became 0.57 s at
    5,000 waiting). What the lines need is worked out in the invoices' summary when an invoice changes (D-155): a load
    reads no invoice's coding or checks, and a changed invoice is asked again."""
    from ap_coder.web.core import reference_or_none
    from ap_coder.web.pages.review import attention

    reference, pending = reference_or_none(store), store.list_invoices(REVIEW)
    first = attention(store, reference, pending, 0.85)

    def no_reading(*_a, **_k):
        raise AssertionError("read the invoice again")

    with monkeypatch.context() as m:
        for name in ("invoice_columns", "get_invoice", "get_invoices"):
            m.setattr(store, name, no_reading)
        assert attention(store, reference, pending, 0.85) == first  # nothing changed: no invoice read
    invoice_id = without_cost_centers(store)  # its stored coding changed: asked again
    assert (
        invoice_id not in first and "Pick a cost center for" in attention(store, reference, pending, 0.85)[invoice_id]
    )


# --- 2. Apply a cost center to every line without one ----------------------------------------------------------------


def test_apply_to_all_lines_codes_only_the_lines_that_have_none(client, store):
    from tests.web.test_web_invoice import form_of

    invoice_id = without_cost_centers(store)
    reference = store.reference_data()
    cc, other = reference.cost_centers.codes[:2]
    form = form_of(store, invoice_id, lambda rows: [{**r, "predicted_cost_center": other} if i == 0 else r
                                                    for i, r in enumerate(rows)])  # fmt: skip
    answer = client.post(f"/review/{invoice_id}/fill-lines", data={**form, "fill_cc": cc}, headers=PAGE).json()
    assert answer["ok"], answer
    n = len(store.get_invoice(invoice_id)["ai_output"]["line_items"])
    assert f"Cost center {cc} set on {n - 1} line" in answer["toast"]["text"]
    lines = answer["lines"]
    assert lines.count(f'<option value="{cc}" selected') == n - 1
    assert lines.count(f'<option value="{other}" selected') == 1
    assert check(client, invoice_id)["allow"]  # every line has its cost center now: Approve is open


def test_apply_to_all_lines_refuses_a_code_not_in_the_lists(client, store):
    from tests.web.test_web_invoice import form_of

    invoice_id = without_cost_centers(store)
    form = form_of(store, invoice_id)
    refused = client.post(f"/review/{invoice_id}/fill-lines", data={**form, "fill_cc": "NOPE"}, headers=PAGE).json()
    assert not refused["ok"] and "not in your cost center list" in refused["error"]
    nothing = client.post(f"/review/{invoice_id}/fill-lines", data=form, headers=PAGE).json()
    assert not nothing["ok"] and "Pick a GL account or a cost center" in nothing["error"]


def test_a_vendors_one_usual_cost_center_is_offered_for_its_lines(client, store):
    from ap_coder.web import invoice_grid

    reference = store.reference_data()
    cc, other = reference.cost_centers.codes[:2]
    first, second = (store.get_invoice(i["id"]) for i in store.list_invoices(REVIEW)[:2])
    vendor = first["ai_output"]["vendor_name"]
    approved = copy.deepcopy(first["ai_output"])
    for li in approved["line_items"]:
        li["predicted_cost_center"] = cc
    store.approve_invoice(first["id"], approved, "Jordan Lee")
    assert invoice_grid.usual_cost_center(store, reference, vendor) == cc

    output = copy.deepcopy(second["ai_output"])  # another invoice of the same vendor, its cost centers left blank
    output["vendor_name"] = vendor
    for li in output["line_items"]:
        li["predicted_cost_center"] = UNASSIGNED
    with store._conn() as conn:
        conn.execute("UPDATE invoices SET ai_output = ? WHERE id = ?", (json.dumps(output), second["id"]))
    page = client.get(f"/review/{second['id']}").text
    start = page.index("data-fill-cc")
    assert f'<option value="{cc}" selected' in page[start : page.index("</select>", start)]
    assert f"used cost center {cc}" in page

    # One past line on another cost center: there is no single usual one any more.
    line = {**output["line_items"][0], "predicted_cost_center": other}
    store.approve_invoice(second["id"], {**output, "line_items": [line]}, "Jordan Lee")
    assert invoice_grid.usual_cost_center(store, reference, vendor) == ""


# --- 4. The second approval on one laptop -----------------------------------------------------------------------


def test_the_second_approval_says_how_to_give_it_when_one_login_cannot(client, store):
    from ap_coder.core.store import PENDING

    store.set_setting("approval_limit", "1")
    inv = store.list_invoices(REVIEW)[0]
    store.approve_invoice(inv["id"], store.get_invoice(inv["id"])["ai_output"], "Jordan Lee", login="jlee")
    assert store.get_invoice(inv["id"])["status"] == PENDING

    for page in (client.get(f"/review/{inv['id']}").text, client.get("/review?tab=second").text):
        assert "share this laptop with them" in page and "account of their own" in page and "Send back" in page
    settings = client.get("/settings/review").text
    assert "share this laptop with them" in settings and "account of their own" in settings  # (B-2600)
    # The control itself is unchanged: the first approver still can't give it.
    answer = client.post(f"/review/{inv['id']}/final-approve", headers=PAGE).json()
    assert store.get_invoice(inv["id"])["status"] == PENDING and "Not done" in client.get(answer["redirect"]).text


# --- 5. JD Edwards: a missing supplier number links to where it is set ---------------------------------------------


def test_an_export_held_back_for_a_supplier_number_links_to_the_address_numbers(client, store):
    cascade = next(i for i in store.list_invoices(REVIEW) if "Cascade" in (i["vendor_name"] or ""))  # no ERP ID
    store.approve_invoice(cascade["id"], store.get_invoice(cascade["id"])["ai_output"], "Jordan Lee")
    page = client.get("/exports?fmt=jde").text
    assert "no JDE supplier number (AN8)" in page
    held = page[page.index("cannot go to JD Edwards yet") :]
    assert 'href="/settings/jde#an8"' in held and "Supplier address numbers" in held
    assert 'id="an8"' in client.get("/settings/jde").text


# --- 6. Settings → Reading: no cloud card offline, optional parts in grey ---------------------------------------


def test_the_reading_tab_shows_azure_document_intelligence_to_the_admin_not_the_developer_cloud_card(
    client, monkeypatch
):
    """D-245: the Admin finds Azure Document Intelligence's card (off) under Settings → Reading in the offline build
    too; the developers' cloud services card stays where the internet is allowed (B-516)."""
    reading = client.get("/settings/reading").text
    assert 'id="azure-check"' in reading and "Off — AP Coder works fully offline without it." in reading
    assert 'id="azure"' not in reading  # the developers' Azure OpenAI / Document Intelligence settings
    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")  # a developer's computer
    assert 'id="azure-check"' in client.get("/settings/reading").text


def test_optional_readers_not_set_up_are_grey_not_red(client, monkeypatch):
    from ap_coder.ai import reading
    from ap_coder.ops import offline
    from ap_coder.web.pages.settings_reading import reader_rows

    monkeypatch.setattr(offline, "onnxruntime_installed", lambda: True)
    monkeypatch.setattr(offline, "table_finder_path", lambda: None)
    monkeypatch.setattr(offline, "from_bundle", lambda: False)  # set up from the code alone, no models folder
    assert reading._table_finder().state == reading.OPTIONAL
    monkeypatch.setattr(offline, "from_bundle", lambda: True)  # the bundle should have brought it: a real problem
    assert reading._table_finder().state == reading.WARN

    status = reading.reading_status(Settings(), None)  # no chat model running in LM Studio
    gl = status.reader("GL coding model")
    assert gl.state == reading.OPTIONAL
    row = next(r for r in reader_rows(status) if r["name"] == "GL coding model")
    assert (row["label"], row["tone"]) == ("Not set up (optional)", "gray")


# --- 7. One "approved as coded" --------------------------------------------------------------------------------------


def test_a_change_is_a_value_the_reviewer_changed_or_a_line_added_not_a_blank_filled_in():
    from ap_coder.erp.insights import corrected

    filled = {"detail": {"changes": [{"what": "line 1 cost center", "before": "UNASSIGNED", "after": "100"},
                                     {"what": "PO number", "before": "", "after": "PO-1"}]}}  # fmt: skip
    added = {"detail": {"changes": [{"what": "line 4 added", "before": "", "after": "Freight · 12.00"}]}}
    fixed = {"detail": {"changes": [{"what": "line 1 GL account", "before": "6010", "after": "1510"}]}}
    assert not corrected(filled) and corrected(added) and corrected(fixed)


def test_insights_learning_activity_and_the_queue_count_approved_as_coded_alike(client, store):
    from ap_coder.erp.insights import approved_as_coded

    pending = [store.get_invoice(i["id"]) for i in store.list_invoices(REVIEW)[:4]]
    cc = store.reference_data().cost_centers.codes[0]
    for n, inv in enumerate(pending):
        output = copy.deepcopy(inv["ai_output"])
        for li in output["line_items"]:  # every one: a cost center filled in where the coder left none
            if li.get("predicted_cost_center") in ("", None, UNASSIGNED):
                li["predicted_cost_center"] = cc
        if n == 0:  # one: a GL account the coder chose, changed
            coded = next(li for li in output["line_items"] if li["predicted_gl_code"] not in ("", UNASSIGNED))
            coded["predicted_gl_code"] = next(c for c in ("6000", "6010") if c != coded["predicted_gl_code"])
        store.approve_invoice(inv["id"], output, "Jordan Lee")
    clean, total = approved_as_coded(store)
    assert total >= 4 and clean <= total - 1
    shown = f"{clean} of {total}"
    from ap_coder.web.pages import insights as insights_page

    insights_page.MIN_APPROVALS, kept = 0, insights_page.MIN_APPROVALS  # (its figures show from 20 approvals: B-515)
    try:
        insights = client.get("/insights").text
    finally:
        insights_page.MIN_APPROVALS = kept
    learning = client.get("/learning").text
    activity = client.get("/activity").text
    for page in (insights, learning):
        assert "Approved as coded" in page and shown in page
    assert "Approved without edits" not in learning and "with reviewer changes" not in activity
    events = store.events(actions=["approved"], limit=1000)
    assert f"{len(events) - (total - clean)} approved as coded, {total - clean} corrected" in activity

    accuracy = store.metrics()["line_accuracy"]  # the same figure, written the same way, on the queue and Learning
    assert f"{accuracy:.1%}" in client.get("/review").text and f"{accuracy:.1%}" in learning


def test_activity_counts_each_invoices_standing_approval_once_as_insights_does(client, store):
    """An approval taken back (reopened, or sent back from the second approval) and given again is one invoice
    approved, not two approvals; one taken back and not given again is none."""
    from ap_coder.erp.insights import approved_as_coded

    pending = [store.get_invoice(i["id"]) for i in store.list_invoices(REVIEW)[:3]]
    for inv in pending:
        store.approve_invoice(inv["id"], inv["ai_output"], "Jordan Lee")
    again, back = pending[0], pending[1]
    store.reopen(again["id"], "Jordan Lee", "a second look")
    store.approve_invoice(again["id"], again["ai_output"], "Jordan Lee")
    store.reopen(back["id"], "Jordan Lee", "wrong vendor")
    clean, total = approved_as_coded(store)
    activity = client.get("/activity").text
    assert f"{clean} approved as coded, {total - clean} corrected" in activity
    assert (
        "approvals:" not in activity
        and f'Invoices approved</div><div class="value">{total}</div>' in activity.replace("'", '"')
    )


def test_the_bulk_banner_says_why_a_ready_invoice_is_left_out(client, store):
    """The demo queue: three Ready, two that look clean; the third is a credit note, which a person applies."""
    from ap_coder.coding.bulk import clean_candidates

    page = client.get("/review").text
    bar = page.split('class="rq-bulk-bar"')[1].split("</details>")[0]
    assert "Ready · 3" in page and f"{len(clean_candidates(store))} invoices look clean" in bar
    assert "1 credit note left for a person" in bar


# --- 9. First run: your name ----------------------------------------------------------------------------------------


def test_the_first_steps_ask_for_your_name_until_it_is_given(tmp_path, monkeypatch):
    from ap_coder.core import paths
    from ap_coder.web.pages.process import setup_steps

    monkeypatch.delenv("AP_REVIEWER", raising=False)
    empty = Store(tmp_path / "empty" / "ap_coder.db")
    fresh = TestClient(create_app(replace(Settings(), llm=replace(Settings().llm, provider="off")), empty,
                                  start_reader=False), base_url="http://localhost")  # fmt: skip
    steps = {label: (state, detail) for state, label, detail in setup_steps(empty, Settings())}
    assert steps["Your name"][0] == "todo" and "Settings → Review" in steps["Your name"][1]
    for page in (fresh.get("/review").text, fresh.get("/settings/start").text):  # the welcome page and the tab
        assert "Your name" in page and 'href="/settings/review"' in page

    paths.write_user_settings(reviewer="Pat Clerk")
    steps = {label: (state, detail) for state, label, detail in setup_steps(empty, Settings())}
    assert steps["Your name"] == ("ok", "Pat Clerk")


# --- 10. Words: the guide's buttons, the first download --------------------------------------------------------------


def test_the_welcome_page_and_getting_started_count_the_same_setup_steps(tmp_path):
    import re

    empty = Store(tmp_path / "empty" / "ap_coder.db")
    fresh = TestClient(create_app(replace(Settings(), llm=replace(Settings().llm, provider="off")), empty,
                                  start_reader=False), base_url="http://localhost")  # fmt: skip
    for setup in (lambda: None, lambda: load_sample_setup(empty)):
        setup()
        welcome = re.search(r"aria-label='(\d+)/(\d+)'", fresh.get("/review").text).groups()
        start = re.search(r"(\d+) of (\d+) done", fresh.get("/settings/start").text).groups()  # (D-427)
        assert welcome == start


def test_the_getting_started_guide_names_the_sample_button_as_the_app_does():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    guide = (root / "docs" / "GETTING_STARTED.md").read_text(encoding="utf-8")
    accounts = (root / "ap_coder" / "web" / "templates" / "accounts.html").read_text(encoding="utf-8")
    assert "Load sample setup" not in guide
    assert "*Use the sample GL accounts*" in guide and ">Use the sample GL accounts</button>" in accounts


def test_the_getting_started_guide_says_how_a_new_laptop_folder_approves_the_samples(tmp_path):
    """On a new laptop folder (set up for JD Edwards keying) no sample could be approved: its made-up suppliers have
    no supplier number and the sample GL accounts no JD Edwards account, and the guide's samples steps never said so.
    It says to untick Settings → About's "Show JD Edwards settings" first: with that done, a sample is approved
    (B-3555)."""
    from pathlib import Path

    from ap_coder.web.core import first_run
    from tests.web.test_web_invoice import form_of
    from tests.webclient import add_clean, client_for, post

    root = Path(__file__).resolve().parents[2]
    guide = (root / "docs" / "GETTING_STARTED.md").read_text(encoding="utf-8")
    about = (root / "ap_coder" / "web" / "templates" / "settings_about.html").read_text(encoding="utf-8")
    step = guide.split("## Step 4", 1)[1].split("**Fastest: the demo.**", 1)[0]  # said before the demo (B-3587)
    samples = guide.split("**Reading the samples for real:**", 1)[1].split("\n1. ", 1)[0]
    assert "**Settings** → **About**, untick *Show JD Edwards settings*" in step and "tick it again" in step
    assert "hide JD Edwards as the start of this step says" in " ".join(samples.split())
    assert "Show JD Edwards settings (a Settings tab" in about and 'name="show_jde"' in about

    store = first_run(tmp_path / "new" / "ap_coder.db", server=False)
    client = client_for(store)
    assert post(client, "/accounts/sample").json()["ok"]
    invoice_id = add_clean(store)
    refused = post(client, f"/review/{invoice_id}/approve", form_of(store, invoice_id)).json()
    assert not refused["ok"] and "no supplier number (AN8)" in refused["error"]
    assert post(client, "/settings/about/show", {"screens": "simple"}).json()["ok"]  # the box unticked, saved
    assert post(client, f"/review/{invoice_id}/approve", form_of(store, invoice_id)).json()["ok"]


def test_the_getting_started_guide_hides_jd_edwards_before_the_demo_it_says_to_approve_too(tmp_path):
    """The guide's Step 4 says to approve a few demo invoices before it reaches the samples, but said to untick Show JD
    Edwards settings only at the samples: on a new laptop folder no demo invoice could be approved either (its sample
    GL accounts have no JD Edwards account). The step says it before the demo; with that done, a demo invoice is
    approved (B-3587)."""
    from pathlib import Path

    from ap_coder.web.core import first_run
    from tests.web.test_web_invoice import form_of
    from tests.webclient import client_for, post

    guide = (Path(__file__).resolve().parents[2] / "docs" / "GETTING_STARTED.md").read_text(encoding="utf-8")
    before = guide.split("## Step 4", 1)[1].split("**Fastest: the demo.**", 1)[0]
    assert "**Settings** → **About**, untick *Show JD Edwards settings*" in before and "tick it again" in before

    store = first_run(tmp_path / "new" / "ap_coder.db", server=False)
    client = client_for(store)
    assert post(client, "/demo/load").json()["ok"]
    waiting = [i for i in store.list_invoices() if i["file_name"] == "northwind_ON_HST_CN-2026-0047.pdf"]
    assert len(waiting) == 1 and waiting[0]["status"] == REVIEW
    invoice_id = waiting[0]["id"]
    refused = post(client, f"/review/{invoice_id}/approve", form_of(store, invoice_id)).json()
    assert not refused["ok"] and "no JDE account (BU.Object.Subsidiary)" in refused["error"]
    assert post(client, "/settings/about/show", {"screens": "simple"}).json()["ok"]  # the box unticked, saved
    assert post(client, f"/review/{invoice_id}/approve", form_of(store, invoice_id)).json()["ok"]


# The guides a person follows, and how they name a page: in bold or italics, alone (**To review**) or as the start of
# a path (**Settings** → **About**, *Settings → Reading*).
GUIDES = ("README.md", "docs/GETTING_STARTED.md", "docs/QUICK_START.md", "docs/PROTOTYPE.md", "docs/PILOT.md",
          "docs/PILOT_PLAN.md", "docs/JDE_E1.md", "docs/SERVER.md", "docs/UPGRADING.md", "docs/HOW_IT_RUNS.md",
          "docs/KNOWN_LIMITS.md", "docs/MAILBOX_SETUP.md", "docs/LM_STUDIO.md")  # fmt: skip
EMPHASIS = re.compile(r"(?<![*\w])(\*\*?)(?!\s)([^*\n]+?)(?<!\s)\1(?![*\w])")
# Names the menu had for a page, before the page was renamed.
FORMER_PAGES = ("Review queue", "Import invoices", "Process invoices", "Invoice directory", "Learning & accuracy",
                "Coding rules")  # fmt: skip
# What a path in the guides starts with that is not a page of the menu: another program's screens, a button or field
# on a page, and the Admin panel (drawn by base.html, not from PAGES).
NOT_PAGES = {"Code", "Customize installation", "Developer", "My Models", "Models in LM Studio", "Properties",
             "More info", "Advanced", "System Settings", "General", "Windows Defender Firewall", "Park", "Province",
             "Load GL accounts from CSV or Excel", "CSV, one row per GL line", "Admin", "Users"}  # fmt: skip


def guide_prose(name: str) -> str:
    from tests.conftest import ROOT
    from tests.meta.test_doc_links import prose

    return prose((ROOT / name).read_text(encoding="utf-8"))


def menu_names() -> set[str]:
    from ap_coder.web.pages import JDE_TITLES

    return {p.title for p in PAGES} | set(JDE_TITLES.values()) | {"More", "Setup"}


def test_the_guides_name_no_page_by_a_name_the_menu_no_longer_has():
    """docs/GETTING_STARTED.md and other guides still sent the pilot tester to the Review queue, Import invoices,
    Learning & accuracy, the Invoice directory and Coding rules, names the menu no longer shows (B-3593)."""
    found = [(guide, old) for guide in GUIDES for old in FORMER_PAGES if old in guide_prose(guide)]
    assert not found, found


# The guides followed on a new laptop data folder or with JD Edwards shown, where the menu speaks JD Edwards' words in
# both sets of screens (D-252). Getting Started has its own tests below.
JDE_WORDS_GUIDES = ("docs/QUICK_START.md", "docs/PROTOTYPE.md", "docs/PILOT.md", "docs/PILOT_PLAN.md",
                    "docs/JDE_E1.md", "docs/MAILBOX_SETUP.md")  # fmt: skip


def test_the_guides_followed_in_jd_edwards_words_name_each_page_as_that_menu_does(tmp_path):
    """docs/JDE_E1.md, the pilot's guides and the mailbox guide sent people to Exports, the Vendors page and the
    Statements page, where a new laptop folder's menu says To key into JDE, Suppliers and Supplier statements: the
    other tests let a title through that the menu shows only with JD Edwards hidden in the Everything screens. Such a
    title is said only where the guide says so, and "the ... page" names a page of that menu (B-3598)."""
    from ap_coder.web.core import first_run, page_meta

    store = first_run(tmp_path / "new" / "ap_coder.db", server=False)
    menu = {page_meta(store, p.key).title for p in PAGES}
    hidden = {p.title for p in PAGES} - menu  # what the menu says only with JD Edwards hidden
    assert "To key into JDE" in menu and "Exports" in hidden
    wrong = []
    for guide in JDE_WORDS_GUIDES:
        for paragraph in re.split(r"\n\s*\n|\n- |\n\d+\. |\n\|", guide_prose(guide)):
            if "JD Edwards hidden" in paragraph:
                continue
            wrong += [(guide, name) for name in hidden if re.search(rf"\b{re.escape(name)}\b", paragraph)]
            named = re.finditer(r"\bthe\s+([A-Z][\w&]*(?:\s[\w&]+){0,2}?)\s+pages?\b", paragraph)
            wrong += [(guide, m.group(1)) for m in named if " ".join(m.group(1).split()) not in menu]
    assert not wrong, wrong


def test_every_path_in_the_guides_starts_at_a_page_the_menu_has():
    """A path the guides give (**Settings** → **About**) starts at a page of the menu, under one of its names (the
    whole menu's, or JD Edwards' words: D-252): a page renamed fails here until the guides say its new name. A path
    that starts elsewhere (another program, a button) is in ``NOT_PAGES`` (B-3593)."""
    menu, wrong = menu_names(), []
    for guide in GUIDES:
        text = guide_prose(guide)
        for m in EMPHASIS.finditer(text):
            inner, before, after = m.group(2), text[: m.start()].rstrip(), text[m.end() :]
            if before.endswith("→") or not (" → " in inner or after.startswith(" →")):
                continue  # not a path, or not its start
            head = inner.split(" → ")[0]
            if head not in menu and head not in NOT_PAGES:
                wrong.append((guide, head))
    assert not wrong, wrong


def test_getting_started_names_each_page_as_a_new_laptop_folder_shows_it(tmp_path):
    """Getting Started is followed on a new laptop data folder: the Simple screens, in JD Edwards' words. Each page it
    names in bold is in that folder's menu under that name, with Show JD Edwards settings ticked (as made) and
    unticked (as Step 4 says); a page only the Everything screens show is said so in the same paragraph (B-3593)."""
    from ap_coder.web.core import first_run, rail
    from tests.webclient import client_for, post

    store = first_run(tmp_path / "new" / "ap_coder.db", server=False)
    shown = []
    for screens in ({}, {"screens": "simple"}):  # as made, then with Show JD Edwards settings unticked
        if screens:
            assert post(client_for(store), "/settings/about/show", screens).json()["ok"]
        shown.append({item["page"].title for group in rail(store).values() for item in group} | {"Setup"})
    assert shown[0] == shown[1]
    menu, missing = menu_names(), []
    for paragraph in re.split(r"\n\s*\n|\n- |\n\d+\. ", guide_prose("docs/GETTING_STARTED.md")):
        for m in EMPHASIS.finditer(paragraph):
            for name in m.group(2).split(" → ")[:1]:
                if name in menu and name not in shown[0] and "Everything" not in paragraph:
                    missing.append(name)
    assert not missing, missing


def test_the_pages_name_no_page_by_a_name_the_menu_no_longer_has(client):
    """The app's own words sent people to Learning & accuracy, the Invoice directory, the Review queue and Coding
    rules after the menu renamed them: a template's words, a link, a message a page shows. No template, script or
    string of the dashboard's code (its docstrings aside) names a page by a former name; each says the page's title
    through the code (``page_title`` in a template). Help puts its own texts in the menu's names (``menu_names``,
    B-3597)."""
    import ast
    import html

    from tests.conftest import ROOT

    web, found = ROOT / "ap_coder" / "web", []
    for path in sorted((web / "templates").glob("*.html")):
        text = re.sub(r"\{#.*?#\}|<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.S)
        found += [(path.name, old) for old in FORMER_PAGES if old in html.unescape(text)]
    for path in sorted((web / "static" / "js").glob("*.js")):
        text = re.sub(r"/\*.*?\*/|^\s*//.*$", "", path.read_text(encoding="utf-8"), flags=re.S | re.M)
        found += [(path.name, old) for old in FORMER_PAGES if old in text]
    for path in sorted(web.rglob("*.py")):
        tree, skip = ast.parse(path.read_text(encoding="utf-8")), set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
                skip.add(id(body[0].value))  # a docstring
            if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "FORMER_TITLES":
                skip |= {id(n) for n in ast.walk(node)}  # Help's map of the former names to the menu's
        strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                   and id(n) not in skip]  # fmt: skip
        found += [(path.name, old) for old in FORMER_PAGES for s in strings if old in s]
    assert not found, found

    about = html.unescape(client.get("/settings/about").text)
    assert "Show developer tools (What was learned → Readers" in about


# Pages a text names that are not in the menu: the Admin panel's Users and a person's own password page (server mode),
# and AP Coder's pages as a whole ("Use the AP Coder page for this").
OFF_THE_MENU = {"Users", "Your password", "AP Coder"}
# The four set-ups of the menu: the Simple or the Everything screens, JD Edwards shown ("1") or hidden ("0").
SETUPS = [(screens, shown) for screens in ("simple", "everything") for shown in ("1", "0")]


def set_up(store: Store, screens: str, shown: str) -> set[str]:
    """``store`` put in one set-up; the titles its menu gives the pages (``page_meta``)."""
    from ap_coder.web.core import SCREENS, SHOW_JDE, page_meta

    store.set_setting(SCREENS, screens)
    store.set_setting(SHOW_JDE, shown)
    return {page_meta(store, p.key).title for p in PAGES}


# Short names texts gave pages, which no menu has (B-3630, B-3641).
SHORT_NAMES = {"Learning", "Statements"}


def pages_named(text: str, titles: set[str], menu: set[str]) -> list[str]:
    """The pages ``text`` names by one of ``titles``: "on Exports", "the Vendors page", "Exports →", "(Exports)"; and
    "the ... page" of a name not in ``menu``."""
    found = []
    for title in titles:
        name = re.escape(title)
        on = (rf"\b(?:on|to|from|in|at|under|the|see|open)\s+{name}\b|\b{name}\s+(?:page|tab)s?\b|\b{name}\s*→"
              rf"|→\s*{name}\b|\({name}\)")  # fmt: skip
        found += [title] if re.search(on, text) else []
    named = re.finditer(r"\bthe\s+([A-Z][\w&]*(?:\s[\w&]+){0,2}?)\s+pages?\b", text)
    return found + [m.group(1) for m in named if " ".join(m.group(1).split()) not in menu | OFF_THE_MENU]


def dashboard_texts() -> list[tuple[str, str]]:
    """Every text the dashboard's code holds that a page may show: each template's words and links (an expression
    ``{{ ... }}`` said "…", its quoted strings kept), each script's, each string of its Python (docstrings aside), and
    of the Python that writes the doctor's lines, the Activity's, the exports' and their files' (B-3641)."""
    import ast
    import html

    from tests.conftest import ROOT

    web, texts = ROOT / "ap_coder" / "web", []
    paths = {p.path: p for p in PAGES}
    for path in sorted((web / "templates").glob("*.html")):
        text = re.sub(r"\{#.*?#\}|<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.S)
        texts += [(path.name, m.group(2)) for m in re.finditer(r"(['\"])(.*?)\1", " ".join(
            re.findall(r"\{[{%].*?[%}]\}", text, flags=re.S)))]  # fmt: skip
        text = html.unescape(re.sub(r"\{\{.*?\}\}", " … ", re.sub(r"\{%.*?%\}", "\n", text, flags=re.S), flags=re.S))
        texts.append((path.name, re.sub(r"<[^>]+>", " ", text)))
        for m in re.finditer(r"<a\b[^>]*href=\"(/[\w-]*)[^\"]*\"[^>]*>(.*?)</a>", text, flags=re.S):
            said = re.sub(r"<span class=\"ms\"[^>]*>.*?</span>|<[^>]+>", " ", m.group(2), flags=re.S)
            if m.group(1) in paths:  # a link to a page: its words (each branch's) name it
                texts += [(path.name, f"on {' '.join(words.split())}") for words in said.split("\n")]
    for path in sorted((web / "static" / "js").glob("*.js")):
        texts.append(
            (path.name, re.sub(r"/\*.*?\*/|^\s*//.*$", "", path.read_text(encoding="utf-8"), flags=re.S | re.M))
        )
    code = ROOT / "ap_coder"
    for path in sorted([*web.rglob("*.py"), *(code / "erp").rglob("*.py"), code / "ops" / "doctor.py",
                        code / "core" / "audit.py"]):  # fmt: skip
        tree, skip = ast.parse(path.read_text(encoding="utf-8")), set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
                skip.add(id(body[0].value))  # a docstring
        texts += [(path.name, n.value) for n in ast.walk(tree)
                  if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip]  # fmt: skip
    return texts


def test_the_pages_name_each_page_as_the_menu_of_their_set_up_does(client, store):
    """The app named the export, suppliers and statements pages Exports, Vendors and Statements whatever the set-up:
    the review queue's button, "undo the batch on the Exports page", the JD Edwards files page, Find an invoice, the
    audit link, Settings → JD Edwards E1, and the check hints of the review screen ("lift the hold on the Vendors
    page"), where a new laptop folder's menu, and any with JD Edwards shown, says To key into JDE and Suppliers. In
    each of the four set-ups, no template, no message a page shows and no hint of the review screen names a page by a
    title that set-up's menu does not show: a template says it through ``page_title``, Python through ``page_meta``
    and the hints through Help's ``menu_names`` (B-3608)."""
    import html

    from ap_coder.coding.validation import WARNING, Issue
    from ap_coder.core.memory import vendor_key
    from ap_coder.ops.help import CHECKS
    from ap_coder.web.invoice_findings import checks_details
    from ap_coder.web.pages.help import menu_names

    menus = {setup: set_up(store, *setup) for setup in SETUPS}
    every = set.union(*menus.values())
    always = set.intersection(*menus.values())
    wrong = []
    for name, text in dashboard_texts():  # a template's words are shown in every set-up
        wrong += [(name, title) for menu in menus.values()
                  for title in pages_named(text, (every - menu) | SHORT_NAMES, always)]  # fmt: skip

    report = SimpleNamespace(requires_review=False, adjusted_confidence=0.97, review_threshold=0.85, checks={},
                             issues=[Issue(WARNING, code, "a finding") for code in CHECKS])  # fmt: skip
    held = store.list_invoices(REVIEW)[0]
    store.save_vendor(vendor_key(held["vendor_name"]), held["vendor_name"], "on_hold")
    for setup in SETUPS:
        menu = set_up(store, *setup)
        hints = " ".join(d["hint"] for d in checks_details(report, menu_names(store)))
        shown = [html.unescape(client.get(path).text) for path in ("/review", f"/review/{held['id']}", "/activity")]
        assert "lift the hold on the" in shown[1]
        wrong += [(setup, title) for text in (hints, *shown) for title in pages_named(text, every - menu, menu)]
    assert not wrong, sorted(set(wrong), key=str)


# Words that named a page by a name no menu has, or not every set-up's (B-3630): (the words, the name)
PAGE_WORDS = (("the Learning page", "Learning"), ("is on Learning", "Learning"),
              ("statements to Statements", "Statements"), ("batch files (Exports)", "Exports"))  # fmt: skip


def test_help_the_jde_files_page_and_the_setup_report_name_no_page_by_a_word_no_menu_has(client, store):
    """Help said "(the Learning page)" of the past invoice coding (a check hint, on the review screen too) and
    "statements to Statements", the JD Edwards files page "What was learned from it is on Learning", and the setup
    report on Help → Report a problem "JD Edwards gets the batch files (Exports)" where the menu says To key into JDE:
    names no menu has, or not in that set-up, which Help's renaming (``menu_names``) did not cover. Each is said as
    the menu of the set-up in force names the page (B-3630)."""
    import html

    from ap_coder.coding.validation import WARNING, Issue
    from ap_coder.web.invoice_findings import checks_details
    from ap_coder.web.pages.help import menu_names

    report = SimpleNamespace(requires_review=False, adjusted_confidence=0.97, review_threshold=0.85, checks={},
                             issues=[Issue(WARNING, "ACCOUNT_CONTROL", "a finding")])  # fmt: skip
    wrong = []
    for setup in SETUPS:
        menu = set_up(store, *setup)
        hints = " ".join(d["hint"] for d in checks_details(report, menu_names(store)))
        pages = ("/help", "/jde-files", "/help/report/setup", "/help/report")
        for path, text in [("hint", hints), *((p, html.unescape(client.get(p).text)) for p in pages)]:
            text = " ".join(re.sub(r"<[^>]+>", " ", text).split())
            for said, title in PAGE_WORDS:
                if title not in menu and said in text:
                    wrong.append((setup, path, said))
    assert not wrong, wrong


def test_the_jde_settings_files_doctor_batch_emails_and_hub_name_learning_and_exports_as_the_menu_does(
    client, store, monkeypatch
):
    """Settings → JD Edwards E1 said "change them on Learning" and "(Learning)" of the control accounts and "JD
    Edwards gets the batch files (Exports)" on its API card, the JD Edwards files page "Change the payable or tax
    objects on Learning" and "Learning lists the objects saved", the doctor "(Exports → the batch → JD Edwards API)",
    a JD Edwards batch's README.txt "Exports → Past batches → Undo this batch", an email's line and the Activity "to
    Statements", and the finance hub's data dictionary "as on Learning & accuracy": names no menu has, or not with
    JD Edwards shown, where it says What was learned and To key into JDE. In each of the four set-ups each names the
    page as that set-up's menu does (the Activity says "kept as statements"); without JD Edwards the export page's
    sentences read as before (B-3641)."""
    import html
    import io
    import zipfile

    from ap_coder.core.audit import describe
    from ap_coder.erp import jde_ais, jde_post, jde_settings
    from ap_coder.erp.hub.tables import TABLES
    from ap_coder.ops.doctor import store_checks
    from ap_coder.web.core import page_meta
    from ap_coder.web.pages.exports import jde_file
    from ap_coder.web.pages.process import email_line
    from tests.web.test_web_jde_workbook import _aai_csv, _card, _token
    from tests.webclient import follow

    rows = [["PC", f"0000{n}", "", f"412{n}", "", "Trade", str(n + 1)] for n in range(len(SETUPS))]
    _card(client, "aai", "aai/upload-table", "aai/load-table", _aai_csv(rows), "F0012.csv")
    lines = ("Document Number,Doc Type,Doc Co,G/L Date,Line Number,Account Number,Amount,Remark,Supplier Number,"
             "Supplier Name\r\n5302,ZP,00001,2026-08-11,1,1110.6300,96.40,gravel,20001,STONEBANK GRAVEL\r\n"
             "5302,ZP,00001,2026-08-11,2,1000.4120,-96.40,,20001,STONEBANK GRAVEL\r\n")  # fmt: skip
    answer = client.post("/jde-files/journal/upload", files={"file": ("gl.csv", lines.encode())}, headers=PAGE)
    journal = _token(answer, "journal")
    held = store.list_invoices(REVIEW)[0]
    store.approve_invoice(held["id"], store.get_invoice(held["id"])["ai_output"], "Jane")
    batch = store.create_export_batch([held["id"]], jde_settings.FORMAT)
    monkeypatch.setattr(jde_post, "waiting", lambda _store: [{"invoice_id": held["id"]}])
    mail = SimpleNamespace(error="", triage=None, saved=[], statements=["s.pdf"], held=[], skipped=[], email="a.eml")
    sorted_mail = {"action": "email_sorted", "detail": {"label": "Statement", "subject": "June", "statements": 1}}
    hub = " ".join(c.meaning for table in TABLES.values() for c in table.columns)
    every, wrong, said = set.union(*(set_up(store, *setup) for setup in SETUPS)), [], {}
    for n, setup in enumerate(SETUPS):
        menu = set_up(store, *setup)
        learning, exports = page_meta(store, "learning").title, page_meta(store, "exports").title
        texts = [client.get(path).text for path in ("/settings/jde", f"/jde-files?journal={journal}")]
        texts.append(follow(client, client.post("/jde-files/aai/use", data={"kind": "trade", "object": f"412{n}"},
                                                headers=PAGE)))  # fmt: skip
        texts.append(client.get("/settings/jde").text)  # (a payable object saved: the control accounts listed)
        store.set_setting(jde_ais.SETTING_KEY, json.dumps({"base_url": "https://jde.example.local:9300", "step2": 1}))
        texts += [check.detail for check in store_checks(store, False) if check.area.startswith("JD Edwards API")]
        store.set_setting(jde_ais.SETTING_KEY, "")
        texts.append(zipfile.ZipFile(io.BytesIO(jde_file(store, batch)[0])).read("README.txt").decode())
        texts += [email_line(mail, statements=page_meta(store, "statements").title)[0], describe(sorted_mail), hub]
        texts = [" ".join(re.sub(r"<[^>]+>", " ", html.unescape(text)).split()) for text in texts]
        wrong += [(setup, title) for text in texts for title in pages_named(text, SHORT_NAMES | (every - menu), menu)]
        assert f"change them on {learning}" in texts[3] and f"{learning} lists the objects saved" in texts[2]
        assert f"Change the payable or tax objects on {learning}" in texts[1]
        assert "1 kept as statements" in texts[-2] and f"as on {learning}." in texts[-1]
        said[setup] = [next(t for t in texts if phrase in t) for phrase in ("batch files (", "to be sent (",
                                                                             "If the load fails")]  # fmt: skip
        assert all(exports in text for text in said[setup]), said[setup]
    plain = said[("everything", "0")]
    assert "Off: AP Coder connects to nothing. JD Edwards gets the batch files (Exports), as before." in plain[0]
    assert "1 voucher(s) waiting to be sent (Exports → the batch → JD Edwards API)" in plain[1]
    assert "in AP Coder, Exports → Past batches → Undo this batch, fix, and export again." in plain[2]
    assert not wrong, sorted(set(wrong), key=str)


def test_getting_started_lists_the_menu_of_a_new_laptop_folder(tmp_path):
    """Getting Started's paragraph *The menu.* lists a new laptop folder's menu in its order, then every other page as
    one of the Everything screens: a page renamed or added fails here until the guide says its name. The tests above
    caught a renamed page only where a path starts at it (a renamed Find an invoice or Rules passed, B-3595)."""
    from ap_coder.web.core import first_run, rail
    from ap_coder.web.pages import SIMPLE_KEYS

    groups = rail(first_run(tmp_path / "new" / "ap_coder.db", server=False))
    menu = [*(i["page"].title for i in groups["main"]), "Setup", *(i["page"].title for i in groups["setup"])]
    menu += [i["page"].title for i in groups["more"] + groups["pinned"]]
    paragraph = next(p for p in re.split(r"\n\s*\n", guide_prose("docs/GETTING_STARTED.md")) if "**The menu.**" in p)
    simple, others = re.split(r"The other\s+pages", paragraph, maxsplit=1)
    assert [m.group(2) for m in EMPHASIS.finditer(simple)] == ["The menu.", *menu]
    named = [m.group(2) for m in EMPHASIS.finditer(others.partition(")")[0])]
    assert sorted(named) == sorted(p.title for p in PAGES if p.key not in SIMPLE_KEYS)


def test_the_getting_started_guide_says_the_samples_need_the_sample_gl_accounts_again_once_the_demo_is_removed(
    tmp_path,
):
    """Getting Started's Step 4 said that removing the demo keeps the sample GL accounts and tax setup, and that the
    samples' first step (Use the sample GL accounts) may be skipped after the demo; but removing the demo puts back
    the setup it loaded (B-146), so a new laptop folder has no GL accounts again and Process stays greyed out
    (B-3626)."""
    from pathlib import Path

    from ap_coder.web.core import first_run
    from tests.webclient import client_for, post

    guide = (Path(__file__).resolve().parents[2] / "docs" / "GETTING_STARTED.md").read_text(encoding="utf-8")
    step = " ".join(guide.split("## Step 4", 1)[1].split("## Step 5", 1)[0].split())
    store = first_run(tmp_path / "new" / "ap_coder.db", server=False)
    client = client_for(store)
    assert post(client, "/demo/load").json()["ok"] and store.list_accounts("gl_accounts")
    assert post(client, "/demo/remove", {"sure": "1"}).json()["ok"]
    assert store.list_accounts("gl_accounts") == []  # the sample setup the demo loaded went with it
    assert "skip this if you tried the demo" not in step and "The sample GL accounts and tax setup stay" not in step
    assert "*Use the sample GL accounts* (also after the demo" in step
    assert post(client, "/accounts/sample").json()["ok"]  # what the guide's first step does: then the samples are read


def test_a_batch_just_made_offers_download_not_download_again(client, store):
    inv = store.list_invoices(REVIEW)[0]
    store.approve_invoice(inv["id"], store.get_invoice(inv["id"])["ai_output"], "Jordan Lee")
    answer = client.post("/exports/create", data={"fmt": "csv", "ids": [inv["id"]]}, headers=PAGE).json()
    page = client.get(answer["redirect"]).text
    assert "Download it below" in page and "Download again" not in page
    from urllib.parse import parse_qs, urlsplit

    batch = parse_qs(urlsplit(answer["redirect"]).query)["made"][0]
    assert "Download again" in client.get("/exports", params={"batch": batch}).text  # picked later, from the list


def test_serve_with_no_browser_does_not_say_it_opens_in_your_browser(monkeypatch, capsys, tmp_path):
    from ap_coder.ops import cli
    from ap_coder.web import server

    monkeypatch.setattr(server, "serve", lambda host, port, **kwargs: 0)
    db = str(tmp_path / "private" / "ap_coder.db")
    assert cli.cmd_serve(cli.build_parser().parse_args(["--db", db, "serve", "--no-browser", "--port", "8642"])) == 0
    said = capsys.readouterr().err
    assert "http://127.0.0.1:8642" in said and "opens in your browser" not in said and "Ctrl+C" in said
    cli.cmd_serve(cli.build_parser().parse_args(["--db", db, "serve", "--port", "8642"]))
    assert "opens in your browser" in capsys.readouterr().err


def test_the_approved_today_tile_says_how_many_wait_for_a_second_approval():
    """ "Approved today 2 … 1 approved in all" puzzled the pilot tester: one of the two waited for its second
    approval. The tile still counts this reviewer's approvals today, and says how many of them wait."""
    from ap_coder.web.pages.review import kpis

    class FakeStore:
        def line_metrics(self):
            return {"line_accuracy": None, "lines_corrected": 0, "lines_reviewed": 0}

    import ap_coder.web.pages.review as review_page

    original = review_page.approved_today
    review_page.approved_today = lambda store: 2
    try:
        mine = {"id": 2, "reviewer": review_page.reviewer(), "reviewed_at": dt.datetime.now().isoformat()}
        tile = kpis(FakeStore(), [], [], awaiting=[mine, {"id": 3, "reviewer": "Someone else"}])[1]
    finally:
        review_page.approved_today = original
    assert tile["value"] == "2"
    assert "1 waits for a second approval" in tile["sub"]  # of mine today, not someone else's
    assert "1 fully approved" in tile["sub"]  # as the Approved tab lists them (plain words: B-517, B-1006)


def test_a_dry_run_with_nothing_to_load_has_no_stray_dash():
    """ "Will load: 0 voucher(s), -." read oddly when every invoice was held back: it now says "nothing to load"."""
    from ap_coder.erp.jde import dry_run_text

    held = {"id": 1, "vendor": "Harbourview", "number": "HPS-1", "date": "2026-09-01", "reasons": ["no AN8"]}
    report = {"batch": 1, "user": "AP", "company": "00001", "blocking": [], "totals": {}, "vouchers": [],
              "held": [held], "files": {}}  # fmt: skip
    first = next(line for line in dry_run_text(report).splitlines() if line.startswith("Will load"))
    assert first == "Will load: 0 voucher(s), nothing to load. Held back: 1."


def test_the_queue_counts_a_line_to_code_once_not_also_as_a_warning():
    """B-1530: "Pick a GL account for 4 lines; 5 warnings to look at" for an invoice whose screen shows one warning:
    each line without an account (GL_UNASSIGNED, CC_UNASSIGNED) was counted again among the warnings."""
    from ap_coder.coding.bulk import queue_facts
    from ap_coder.web.pages.review import _to_fix

    lines = [{"line_number": n, "predicted_gl_code": UNASSIGNED, "predicted_cost_center": ""} for n in (1, 2, 3, 4)]
    issues = [{"severity": "warning", "code": "GL_UNASSIGNED", "line_number": n} for n in (1, 2, 3, 4)]
    issues.append({"severity": "warning", "code": "TAX_NON_CANADIAN"})
    facts = queue_facts({"status": REVIEW, "validation": {"issues": issues}, "meta": None, "final_output": None,
                         "ai_output": {"line_items": lines}, "vendor_name": ""})  # fmt: skip
    to_pick, errors, warned = _to_fix({**facts, "found": issues}, False)
    assert "Pick a GL account for" in to_pick and errors == 0 and warned == 1
