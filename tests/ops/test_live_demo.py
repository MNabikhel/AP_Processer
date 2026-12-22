"""The live demo (ap_coder/ops/live_demo.py, scripts/demo.bat, docs/DEMO_RUN_SHEET.md): a new demo folder opens ready,
its sample PDFs are really read, one line is corrected, the supplier's next invoice comes out right, the export is
Excel, and the demo starts again; an ordinary data folder has none of it."""

from __future__ import annotations

import csv
import datetime as dt
import io
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ap_coder.core.store import APPROVED, REVIEW
from ap_coder.ops import live_demo
from ap_coder.web.app import create_app
from ap_coder.web.core import first_run
from tests.conftest import ROOT
from tests.web.test_web_invoice import form_of
from tests.webclient import PAGE


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("AP_PRIVATE_DIR", str(tmp_path / "APCoder-demo"))
    monkeypatch.setenv("AP_USER_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("AP_REVIEWER", "Demo reviewer")
    monkeypatch.delenv("AP_DEMO_MODELS", raising=False)
    return tmp_path / "APCoder-demo" / "ap_coder.db"


@pytest.fixture
def demo(folder, monkeypatch):
    monkeypatch.setenv("AP_DEMO", "1")
    store = first_run(folder, server=False)
    app = create_app(store=store, start_reader=False)  # its own settings, as demo.bat's start has them
    return app, TestClient(app, base_url="http://localhost"), store


def _menu(page: str) -> list[str]:
    return re.findall(r'class="nav-link[^"]*" title="([^"]+)"', page)


def _add(app, client):
    answer = client.post("/demo/samples", headers=PAGE).json()
    assert answer["ok"], answer
    assert app.state.jobs.get("process").wait(120)


def _codes(store, number):
    found = next(i for i in store.list_invoices() if i["invoice_number"] == number)
    return found["id"], [li["predicted_gl_code"] for li in store.get_invoice(found["id"])["ai_output"]["line_items"]]


def test_a_new_demo_folder_opens_on_its_one_path_with_nothing_to_set_up(demo):
    _, client, store = demo
    start = client.get("/")
    assert start.url.path == "/process" and "Add the sample invoices" in start.text
    assert _menu(start.text) == ["To review", "Add invoices", "Exports"]
    assert "Demo reviewer" in start.text and "made-up data" in start.text
    for hidden in ("JD Edwards", "Purchase orders", "LM Studio", "Getting started", "Invoices folder"):
        assert hidden not in start.text, hidden
    lines = len(list(csv.DictReader(live_demo.HISTORY_FILE.open(encoding="utf-8"))))
    assert store.history_count() == lines and f"sample history of {lines} past invoice lines" in start.text
    assert not store.has_invoices()  # nothing is there before it is read


def test_the_run_sheet_from_the_sample_invoices_to_excel_and_back_to_the_beginning(demo):
    openpyxl = pytest.importorskip("openpyxl")
    app, client, store = demo
    _add(app, client)
    waiting = store.list_invoices(REVIEW)
    assert len(waiting) == len(live_demo.FIRST) == 8
    for invoice in waiting:  # read from the PDF, never from an answer kept with it: the local reader coded it
        kept = store.get_invoice(invoice["id"])
        assert kept["meta"]["inference"]["model"] == "local reader (no AI model)" and not kept["meta"].get("demo")
    queue = client.get("/review").text
    assert (
        "Ready · 6" in queue and "Needs attention · 2" in queue and "Overdue" not in queue and "past due" not in queue
    )

    # the monitor has no account; picked and approved, the supplier's next invoice has it
    pacific, codes = _codes(store, "PO-77120")
    assert codes == ["6000", "UNASSIGNED", "6000"]
    assert client.post("/demo/samples", headers=PAGE).json().get("ok") is not True  # not before it is approved

    def corrected(rows):
        rows[1]["predicted_gl_code"] = "6010"
        return rows

    assert client.post(f"/review/{pacific}/approve", data=form_of(store, pacific, corrected), headers=PAGE).json()["ok"]
    assert "Add its next invoice" in client.get("/process").text
    _add(app, client)
    second, codes = _codes(store, "PO-77311")
    assert codes == ["6000", "6000", "6010"]
    assert client.post(f"/review/{second}/approve", data=form_of(store, second), headers=PAGE).json()["ok"]

    page = client.get("/exports").text
    assert "Excel workbook" in page and "JD Edwards" not in page
    made = client.post("/exports/create", data={"fmt": "xlsx", "ids": [str(pacific), str(second)]}, headers=PAGE).json()
    batch = re.search(r"batch=(\d+)", made["redirect"]).group(1)
    book = openpyxl.load_workbook(io.BytesIO(client.get(f"/exports/batches/{batch}/download?fmt=xlsx").content))
    assert {r[0]: r[3] for r in book["By GL account"].iter_rows(min_row=2, values_only=True) if r[0]} == {
        "2310": 247.9, "6000": 3192.88, "6010": 2112.18}  # fmt: skip

    # twice over, the same demo again
    for _ in range(2):
        assert client.post("/demo/restart", headers=PAGE).json()["ok"]
        assert not store.has_invoices() and not store.export_batches() and store.history_count() == 33
        assert not list((store.path.parent / "invoices").glob("*.pdf"))
        assert "Add the sample invoices" in client.get("/").text
        _add(app, client)
        assert _codes(store, "PO-77120")[1] == ["6000", "UNASSIGNED", "6000"]


def test_the_demos_pages_show_no_figure_from_three_lines_and_no_setup_of_the_enterprise_parts(demo):
    """B-3936, seen giving the demo: "Coding accuracy 100.0%" right after a line had to be filled in, "about 10 minutes
    of review" (a rule of thumb) beside a measured time, a Reading tools button about LM Studio, exports for "the ERP"."""
    app, client, store = demo
    _add(app, client)
    pacific, _ = _codes(store, "PO-77120")
    invoice = client.get(f"/review/{pacific}").text
    assert "Line 2: no GL account yet" in invoice  # (the page itself, not an error)
    assert "Reading tools" not in invoice and "LM Studio" not in invoice and "JD Edwards" not in invoice

    def coded(rows):
        rows[1]["predicted_gl_code"] = "6010"
        return rows

    assert client.post(f"/review/{pacific}/approve", data=form_of(store, pacific, coded), headers=PAGE).json()["ok"]
    queue = client.get("/review").text
    assert "7 invoices waiting" in queue and "Approved today" in queue
    for hidden in ("Coding accuracy", "Coding memory", "of review", "AI model"):
        assert hidden not in queue, hidden
    made = client.post("/exports/create", data={"fmt": "xlsx", "ids": [str(pacific)]}, headers=PAGE).json()
    exports = client.get(made["redirect"]).text
    assert "ERP" not in re.sub(r"(?s)<!--.*?-->", "", exports)
    assert 0 < exports.index("See the time saved") < exports.index('id="ready"')  # on the first screen, not below it


def test_the_sample_dates_move_to_this_week_and_nothing_else_changes():
    import pymupdf

    def words(pdf: bytes) -> list[str]:
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            return sorted(line.strip() for page in doc for line in page.get_text().splitlines())

    today = dt.date(2027, 3, 9)
    for which in (live_demo.FIRST, live_demo.NEXT):
        for (stem, ago), (_, pdf) in zip(which.items(), live_demo.samples(which, today), strict=True):
            before, after = words((live_demo.SAMPLES / f"{stem}.pdf").read_bytes()), words(pdf)
            new = [line for line in after if line not in before]
            gone = [line for line in before if line not in after]
            assert len(new) == len(gone) in (1, 2) and len(before) == len(after), (stem, new, gone)
            on = today - dt.timedelta(days=ago)
            assert any(on.isoformat() in line or f"{on.day}, 2027" in line or f"{on.day} mars 2027" in line
                       for line in new), (stem, new)  # fmt: skip


def test_the_demo_asks_no_model_unless_told_to(demo, monkeypatch):
    app, _, store = demo
    assert app.state.settings_factory().llm.provider == "off"
    monkeypatch.setenv("AP_DEMO_MODELS", "1")
    assert not live_demo.models_off(store)
    assert create_app(store=store, start_reader=False).state.settings_factory().llm.provider == "auto"


def test_an_ordinary_new_folder_has_nothing_of_the_demo(folder, monkeypatch):
    monkeypatch.delenv("AP_DEMO", raising=False)
    store = first_run(folder, server=False)
    client = TestClient(create_app(store=store, start_reader=False), base_url="http://localhost")
    page = client.get("/process").text
    assert "live-demo" not in page and "Start the demo again" not in page and "JD Edwards files" in _menu(page)
    assert not store.list_accounts("gl_accounts") and not store.history_count()
    assert "to the ERP in batches" in client.get("/exports").text
    for address in ("/demo/samples", "/demo/restart"):
        assert client.post(address, headers=PAGE).json().get("ok") is not True
    assert not store.list_invoices(APPROVED) and not store.has_invoices()


def test_both_launchers_start_the_demo_and_the_run_sheet_names_what_is_on_the_screen():
    bat = (ROOT / "scripts" / "demo.bat").read_text(encoding="ascii")
    command = (ROOT / "scripts" / "demo.command").read_text(encoding="ascii")
    for text in (bat, command):
        for name in ("AP_PRIVATE_DIR", "AP_DEMO", "AP_USER_SETTINGS", "AP_REVIEWER", "APCoder-demo", "Demo reviewer"):
            assert name in text, name
    sheet = (ROOT / "docs" / "DEMO_RUN_SHEET.md").read_text(encoding="utf-8")
    pages = "".join(p.read_text(encoding="utf-8") for p in Path(ROOT / "ap_coder" / "web" / "templates").glob("*.html"))
    for label in ("Add the sample invoices", "Go to the review queue", "Approve & teach", "Add its next invoice",
                  "See the time saved", "Start the demo again"):  # fmt: skip
        assert f"**{label}**" in sheet and label in pages.replace("&amp;", "&"), label
    assert len(sheet.splitlines()) <= 50 and "JD Edwards" not in sheet


@pytest.mark.skipif(os.name == "nt", reason="scripts/demo.command is the Mac's and Linux's; Windows has demo.bat")
def test_the_mac_and_linux_launcher_starts_ap_coder_on_the_demos_own_folder(tmp_path):
    app = tmp_path / "AP Coder"
    (app / "scripts").mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "demo.command", app / "scripts" / "demo.command")
    says = '#!/bin/bash\necho "$AP_DEMO|$AP_PRIVATE_DIR|$AP_REVIEWER|$1"\n'
    (app / "APProcessor.command").write_text(says, encoding="utf-8")
    (app / "APProcessor.command").chmod(0o755)
    home = tmp_path / "home"
    (home / ".ap_coder").mkdir(parents=True)
    (home / ".ap_coder" / "settings.json").write_text('{"reviewer": "Sam"}', encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "AP_REVIEWER"} | {"HOME": str(home)}
    done = subprocess.run(
        [str(app / "scripts" / "demo.command"), "--no-start"], env=env, capture_output=True, text=True
    )
    assert done.stdout.strip() == f"1|{home}/APCoder-demo|Demo reviewer|--no-start", done.stderr
    assert (home / ".ap_coder" / "demo_settings.json").read_text(encoding="utf-8") == '{"reviewer": "Sam"}'
