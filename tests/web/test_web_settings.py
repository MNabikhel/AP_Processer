"""Settings in the web dashboard: every tab renders (with LM Studio down, and with OvisOCR2 found), saving writes the
.env or the database and is logged, touchless processing needs "I understand", a restore needs RESTORE typed, the
self-test and Load call the page reader's own functions, and nothing from LM Studio or a reader is shown unescaped."""

from __future__ import annotations

import html
import io
import json
import os
import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from ap_coder.ai import page_reader, page_worker, reading
from ap_coder.ai.reading import ReaderLine, ReadingStatus
from ap_coder.core import paths
from ap_coder.core.config import Settings
from ap_coder.core.envfile import read_env
from ap_coder.erp import jde_settings
from ap_coder.ops import share
from ap_coder.web.app import create_app
from ap_coder.web.pages import settings as settings_page
from tests.stores import sample_setup_store  # noqa: F401  (the tests' store)
from tests.webclient import PAGE

MODEL = "ath-maas_ovisocr2"
TABS = ["reading", "automation", "review", "start", "jde", "data", "about", "hub"]


@pytest.fixture(autouse=True)
def env_file(tmp_path, monkeypatch):
    """A .env of the test's own, and the environment put back afterwards (saving settings writes os.environ)."""
    path = tmp_path / "private" / ".env"
    monkeypatch.setenv("AP_ENV_FILE", str(path))
    before = dict(os.environ)
    yield path
    os.environ.clear()
    os.environ.update(before)


def post(client, url, data=None, **kwargs):
    return client.post(url, data=data or {}, headers=PAGE, **kwargs)


def follow(client, response):
    """The page a POST's answer leads to (with its message)."""
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["ok"], answer
    return client.get(answer["redirect"]).text


def working(**changes) -> ReadingStatus:
    """Every reader working, OvisOCR2 found and trusted."""
    status = ReadingStatus(
        readers=[
            ReaderLine("PDF text layer", "ok", "reads a digital PDF's own text"),
            ReaderLine("OCR (two engines)", "warn", "one engine only: <b>run the launcher</b> again"),
            ReaderLine("Page reader (OvisOCR2)", "ok", "reads every page as a second reader"),
        ],
        page_reader_model=MODEL, page_reader_ready=True, self_test="passed",
        self_test_detail="read 9 of 9 fields right on 2026-10-10", queue=3, eta_minutes=12.0,
        figures_agree=0.97, figures_count=120, lm_studio=True,
    )  # fmt: skip
    for name, value in changes.items():
        setattr(status, name, value)
    return status


@pytest.fixture
def ovis_found(monkeypatch):
    """LM Studio answers and has OvisOCR2 (not loaded) and a chat model (loaded)."""
    monkeypatch.setattr(reading, "reading_status", lambda settings, store, use_cache=True: working())
    running = page_reader.ReaderStatus(reachable=True, lm_studio=True, model=MODEL, document_reader=True,
                                       state="downloaded", candidates=[MODEL])  # fmt: skip
    monkeypatch.setattr(page_reader, "reader_status", lambda settings, use_cache=True: running)
    models = [
        {"model": "qwen3.5-9b", "loaded": True, "context": 8192, "vision": False, "document_reader": False,
         "used_for": "GL suggestions"},
        {"model": MODEL, "loaded": False, "context": 0, "vision": True, "document_reader": True,
         "used_for": "Reads every page <second reader>"},
        {"model": "text-embedding-qwen3-embedding-0.6b", "loaded": False, "context": 0, "vision": False,
         "document_reader": False, "used_for": "", "embedding": True},
    ]  # fmt: skip
    monkeypatch.setattr(page_reader, "lm_studio_models", lambda settings, use_cache=True: models)


# --- Every tab ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("tab", TABS)
def test_every_tab_renders_with_lm_studio_down(client, tab):
    response = client.get(f"/settings/{tab}")
    assert response.status_code == 200, response.text
    text = response.text
    assert 'aria-current="page">' in text and "/settings/automation" in text  # the tab bar
    assert "Traceback" not in text


def test_settings_reading_says_lm_studio_is_down(client):
    text = html.unescape(client.get("/settings/reading").text)  # (Settings opens on Review: B-506)
    assert "How AP Coder reads every invoice" in text and "The page's own words." in text
    assert "PDF text layer" in text  # the readers table, from the real reading_status
    assert "No self-test: LM Studio isn't running" in text and "To start LM Studio on this computer" in text
    assert "LM Studio isn't answering" in text  # Models in LM Studio
    assert "On a new computer" in text
    assert 'id="self-test"' in text and "Run the self-test now" in text  # never run: not "again"
    assert "Run the self-test again" not in text
    # The button is disabled: there is no OvisOCR2 to test.
    button = text.split('action="/settings/reading/self-test"', 1)[1].split("</button>", 1)[0]
    assert " disabled" in button
    assert client.get("/settings/nope").status_code == 404


def test_reading_tab_with_ovisocr2_found(client, ovis_found):
    text = client.get("/settings/reading").text
    assert "Found in LM Studio" in text and MODEL in text
    assert "Self-test passed" in text and "read 9 of 9 fields right" in text
    assert "3 invoices waiting" in text and "about 12 minutes" in text
    assert "97% of figures" in text
    button = text.split('action="/settings/reading/self-test"', 1)[1].split("</button>", 1)[0]
    assert " disabled" not in button
    # Models in LM Studio: both listed, the one not loaded offered to Load.
    assert "qwen3.5-9b" in text and "yes, 8,192 tokens" in text and "document reader" in text
    load = text.split('action="/settings/reading/load-model"', 1)[1].split("</form>", 1)[0]
    assert f'<option value="{MODEL}">' in load and "qwen3.5-9b" not in load
    # The embedding model is listed as one AP Coder doesn't use, and never offered to load.
    row = text.split("<b>text-embedding-qwen3-embedding-0.6b</b>", 1)[1].split("</tr>", 1)[0]
    assert "not used (an embedding model)" in row
    assert "embedding" not in load
    # Text from LM Studio and the readers is escaped.
    assert "&lt;b&gt;run the launcher&lt;/b&gt;" in text and "<b>run the launcher</b>" not in text
    assert "&lt;second reader&gt;" in text


def test_reading_tab_when_the_status_cannot_be_worked_out(client, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(reading, "reading_status", broken)
    text = html.unescape(client.get("/settings/reading").text)
    assert "couldn't check the readers just now" in text
    assert "Models in LM Studio" in text


def test_reading_tab_leaves_a_slot_for_the_azure_check(client):
    template = (settings_page.__file__.rsplit("pages", 1)[0]) + "templates/settings_reading.html"
    with open(template, encoding="utf-8") as f:
        assert '{% include "partials/azure_check.html" ignore missing %}' in f.read()
    assert client.get("/settings/reading").status_code == 200  # renders without the partial


def test_check_again_asks_lm_studio_afresh(client, monkeypatch):
    forgot = []
    monkeypatch.setattr(page_reader, "forget_status", lambda: forgot.append(True))
    text = follow(client, post(client, "/settings/reading/check"))
    assert forgot and "Checked again just now" in text


# --- The self-test and Load ---------------------------------------------------------------------------------------


def test_run_the_self_test_again_starts_it_in_the_background(client, store, ovis_found, monkeypatch):
    calls = []
    monkeypatch.setattr(page_worker, "start_test", lambda settings, st, model: calls.append((st.path, model)) or True)
    text = follow(client, post(client, "/settings/reading/self-test"))
    assert calls == [(store.path, MODEL)]
    assert f"Self-test of {MODEL} started in the background" in text

    monkeypatch.setattr(page_worker, "start_test", lambda settings, st, model: False)
    answer = post(client, "/settings/reading/self-test").json()
    assert answer["ok"] and "already running" in answer["toast"]["text"]


def test_no_self_test_without_ovisocr2(client, monkeypatch):
    monkeypatch.setattr(page_worker, "start_test", lambda *a: pytest.fail("nothing to test"))
    response = post(client, "/settings/reading/self-test")
    assert response.status_code == 400 and "isn't in LM Studio" in response.json()["error"]


def test_the_page_polls_the_self_test_under_way(client, store, ovis_found, monkeypatch):
    assert client.get("/settings/reading/self-test").json() == {"state": "idle"}
    testing = {"model": MODEL, "started": "2026-10-11T09:41:00", "done": 1, "pages": 2}
    monkeypatch.setattr(page_worker, "test_under_way", lambda st: testing)
    snap = client.get("/settings/reading/self-test").json()
    assert snap == {"state": "running", "model": MODEL, "started": "09:41", "done": 1, "pages": 2}
    text = client.get("/settings/reading").text
    assert 'data-state="running"' in text and "1 of 2 pages read" in text
    button = text.split('action="/settings/reading/self-test"', 1)[1].split("</button>", 1)[0]
    assert " disabled" in button  # one test at a time


def test_load_calls_the_page_readers_load_model(client, monkeypatch):
    calls = []
    monkeypatch.setattr(page_reader, "load_model", lambda settings, model: calls.append(model) or "")
    text = follow(client, post(client, "/settings/reading/load-model", {"model": MODEL}))
    assert calls == [MODEL] and f"{MODEL} is loaded." in text

    monkeypatch.setattr(page_reader, "load_model", lambda settings, model: "LM Studio says: not enough memory")
    response = post(client, "/settings/reading/load-model", {"model": MODEL})
    assert response.status_code == 400 and response.json()["error"] == "LM Studio says: not enough memory"
    assert post(client, "/settings/reading/load-model", {"model": " "}).status_code == 400


def test_a_post_without_the_page_header_is_refused(client, monkeypatch):
    monkeypatch.setattr(page_reader, "load_model", lambda *a: pytest.fail("must not load"))
    assert client.post("/settings/reading/load-model", data={"model": MODEL}).status_code == 403


# --- Developer build: Azure ---------------------------------------------------------------------------------------


def test_cloud_services_only_in_a_developer_build(client, env_file, monkeypatch):
    assert "Developer: cloud services" not in client.get("/settings/reading").text
    data = {"di_endpoint": "https://x.cognitiveservices.azure.com/", "di_key": "secret-key-1234"}
    assert post(client, "/settings/reading/azure", data).status_code == 403
    assert not env_file.exists()

    monkeypatch.setenv("AP_ALLOW_INTERNET", "1")
    text = client.get("/settings/reading").text
    assert "Developer: cloud services" in text and "Save Azure settings" in text
    follow(client, post(client, "/settings/reading/azure", data))
    env = read_env(env_file)
    assert env["AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT"].startswith("https://x.cognitiveservices.azure.com")
    assert env["AZURE_DOCUMENT_INTELLIGENCE_KEY"] == "secret-key-1234"
    text = client.get("/settings/reading").text
    assert "secret-key-1234" not in text and "ending …1234" in text  # a key shows only its last 4 characters


# --- Automation ---------------------------------------------------------------------------------------------------


def test_automation_tab_shows_the_switch_the_bar_and_the_numbers(client):
    text = client.get("/settings/automation").text
    assert "Off: every invoice is reviewed by a person" in text
    assert "Turn on touchless processing…" in text and "I understand" in text
    assert "The bar every vendor must meet" in text and "Always a person" in text
    assert "Vendors skipping review" in text and "Skipped review, last 30 days" in text
    assert "Largest invoice approved without a person" in text


def test_touchless_needs_i_understand_and_is_logged(client, store):
    response = post(client, "/settings/automation/touchless", {"turn": "on"})
    assert response.status_code == 400 and "I understand" in response.json()["error"]
    assert not store.touchless_enabled()

    text = follow(client, post(client, "/settings/automation/touchless", {"turn": "on", "sure": "1"}))
    assert store.touchless_enabled()
    assert "Touchless processing is on" in text and "On: a vendor that meets the bar" in text
    events = store.events(actions=["touchless_on"])
    assert len(events) == 1 and events[0]["actor"]

    response = post(client, "/settings/automation/touchless", {"turn": "off"})
    assert response.status_code == 400 and store.touchless_enabled()  # turning off needs it ticked too
    text = follow(client, post(client, "/settings/automation/touchless", {"turn": "off", "sure": "1"}))
    assert not store.touchless_enabled() and "every invoice is reviewed" in text
    assert len(store.events(actions=["touchless_off"])) == 1


def test_touchless_limit_is_saved_and_checked(client, store):
    text = follow(client, post(client, "/settings/automation/limit", {"limit": "7500"}))
    assert store.touchless_limit() == 7500.0 and "Saved: 7,500.00 CAD." in text
    assert "Nothing changed." in follow(client, post(client, "/settings/automation/limit", {"limit": "7500.00"}))
    for bad in ("0", "-5", "lots"):
        assert post(client, "/settings/automation/limit", {"limit": bad}).status_code == 400
    assert store.touchless_limit() == 7500.0


# --- Review -------------------------------------------------------------------------------------------------------


def test_review_settings_are_written_to_the_env_and_logged(client, store, env_file):
    text = client.get("/settings/review").text
    assert "Advanced: how the AI decides" in text and 'name="threshold"' in text
    data = {"reviewer_name": "Dana Clerk", "threshold": "90"}  # constrain unticked
    text = follow(client, post(client, "/settings/review", data))
    saved = text.split("Saved ", 1)[1].split("</div>", 1)[0]  # what was saved, in words (B-507)
    assert all(w in saved for w in ("your name", "the confidence threshold", "the GL account list rule"))
    assert "apply to invoices read from now on" in saved
    env = read_env(env_file)
    assert env["AP_REVIEW_THRESHOLD"] == "0.90" and env["AP_CONSTRAIN_CODES"] == "false"
    assert os.environ["AP_REVIEW_THRESHOLD"] == "0.90"  # applied to the running dashboard
    assert paths.read_user_settings()["reviewer"] == "Dana Clerk"
    events = store.events(actions=["settings_changed"])
    assert any(e["detail"].get("reviewer", {}).get("to") == "Dana Clerk" for e in events)
    assert any("AP_REVIEW_THRESHOLD" in e["detail"].get("keys", []) for e in events)
    assert post(client, "/settings/review", {"threshold": "40"}).status_code == 400


def test_approval_settings_are_saved(client, store):
    data = {"approval_limit": "25000", "terms_days": "45", "fx_rates": "USD=1.37"}
    text = follow(client, post(client, "/settings/review", data))
    saved = html.unescape(text).split("Saved ", 1)[1].split("</div>", 1)[0]
    assert all(w in saved for w in ("the days to pay", "the exchange rates", "the second-approval limit"))
    assert store.approval_limit() == 25000.0 and store.default_terms_days() == 45
    assert store.get_setting("fx_rates") == "USD=1.37"
    assert "Nothing changed." in follow(client, post(client, "/settings/review", data))
    assert post(client, "/settings/review", {"terms_days": "400"}).status_code == 400
    assert post(client, "/settings/review", {"approval_limit": "-1"}).status_code == 400


# --- JD Edwards E1 ------------------------------------------------------------------------------------------------


def general_form(**changes) -> dict[str, str]:
    js = jde_settings.JdeSettings()
    form = {
        "company": js.company, "user": js.user, "batch_prefix": js.batch_prefix, "document_type": js.document_type,
        "domestic_currency": js.domestic_currency, "currencies": "CAD, USD", "amount_mode": js.amount_mode,
        "decimals": js.decimals, "account_mode": js.account_mode, "line_numbering": js.line_numbering,
        "gl_date": js.gl_date, "use_default_rule": "1", "bu_from_cost_center": "1", "send_due_date": "1",
        "send_po_reference": "1", "pay_status": "A", "po_document_type": "OP", "self_assessed_code": "B",
        "exempt_code": "E", "extras": "VLATFLG=, VLPSTE=",
    }  # fmt: skip
    form.update(changes)
    return form


def test_jde_tab_shows_every_part(client):
    text = client.get("/settings/jde").text
    for part in ("JD Edwards E1 vouchers", "GL accounts → BU.Object.Subsidiary", "Province → tax area",
                 "Supplier address numbers (AN8)", "Before the first live load"):  # fmt: skip
        assert part in text
    assert "<b>Company numbers</b>" in text  # the checklist's own Markdown
    assert "For the JD Edwards team" not in text  # every page shown: everything open, as before


def test_the_tax_areas_card_names_every_code_ap_coder_sends_the_use_tax_code_among_them(client):
    """B-3363: the card's legend named V, C, B and E but not U, the code a supply charged nothing whose PST is owed
    goes with on its province's PST use tax area (D-362, J-35)."""
    text = " ".join(client.get("/settings/jde").text.split())
    legend = text[text.index('id="tax-map"') :]
    legend = legend[: legend.index("</p>")]
    for code in ("V = ", "C = ", "B = ", "E = ", "U = "):
        assert code in legend, (code, legend)
    assert "PST use tax area" in legend[legend.index("U = ") :], legend
    # (U answered for a province's row of the worksheet: where it goes said, not "a code AP Coder does not know")
    from ap_coder.erp import jde_settings, jde_worksheet
    from tests.erp.test_jde_readiness import _answer, _sheet

    wb = _sheet()
    wb["Tax areas"]["E2"], wb["Tax areas"]["F2"] = "ZBCUSE", "U"
    (problem,) = jde_worksheet.read(_answer(wb), jde_settings.JdeSettings()).problems
    assert "U, the use tax code, goes with a PST province's use tax area" in problem, problem


def test_the_checklist_for_the_jde_team_names_the_use_tax_code_with_the_others():
    """B-3367: the page's "Confirm with your JDE team" checklist listed the explanation codes V, C, B and E, leaving
    out U, the use tax code AP Coder sends on a PST province's use tax area (D-362, J-35), as the card's legend did
    (B-3363)."""
    from ap_coder.web.pages.settings_jde import CHECKLIST

    codes = " ".join(CHECKLIST.split())
    codes = codes[codes.index("**Tax areas and explanation codes**") :].split(" - **")[0]
    assert "V, C, B, E" in codes and "U on a PST province's use tax area" in codes, codes


def test_in_simple_screens_the_jde_tab_shows_the_company_and_tax_areas_and_folds_the_rest(client, store):
    """D9: the worksheet, the AIS API, the F0411Z1 fields, the GL → BU mapping, the default BU and the tax areas were
    all open to a pilot tester who sets only the company and checks the tax areas."""
    from ap_coder.web import core

    store.set_setting(core.SCREENS, core.SIMPLE)
    store.set_setting(core.SHOW_JDE, "1")
    text = client.get("/settings/jde").text
    company, fold, tax = text.index('name="company"'), text.index('id="team-fields"'), text.index('id="tax-map"')
    team = text.index('id="jde-team"')
    assert company < fold < text.index('name="user"') < text.index('name="default_bu"') < tax < team
    for card in ('id="worksheet"', 'id="api"', 'id="gl-map"', 'id="terms"', 'id="an8"'):
        assert text.index(card) > team, card
    # still one form, every field in it: Save keeps what the fold holds
    assert text.count('action="/settings/jde"') == 1 and text.index('name="default_bu"') < text.index("Save JD Edwards")


def test_jde_general_settings_are_saved_and_checked(client, store):
    form = general_form(company="42", po_matched="1", currencies="cad;eur")
    text = follow(client, post(client, "/settings/jde", form))
    assert "JD Edwards settings saved." in text
    js = jde_settings.load(store)
    assert js.company == "42" and js.po_matched and js.currencies == ["CAD", "EUR"]
    assert not js.dist_tax_columns  # unticked
    response = post(client, "/settings/jde", general_form(company="ABC"))
    assert response.status_code == 400 and "Company (VLCO)" in response.json()["error"]
    assert jde_settings.load(store).company == "42"
    assert post(client, "/settings/jde", general_form(amount_mode="both")).status_code == 400


def test_jde_charges_not_on_the_purchase_order_are_held_until_an_account_is_chosen_for_them(client, store):
    """D-265: what a PO-matched voucher does with a charge its PO has no line for (freight, a fuel surcharge) is
    chosen under the PO-matched setting: held for a person (the default, as before), or each on a G/L line of its own
    on an account typed as JD Edwards writes it; a form without the choice keeps it."""
    text = client.get("/settings/jde").text
    assert "Charges not on the purchase order" in text
    assert f'name="po_charges" value="{jde_settings.CHARGES_HOLD}" checked' in text
    assert jde_settings.load(store).charge_account == ""
    gl = jde_settings.CHARGES_GL
    response = post(client, "/settings/jde", general_form(po_charges=gl, po_charge_account="freight in"))
    assert response.status_code == 400 and "business unit.object.subsidiary" in response.json()["error"]
    follow(client, post(client, "/settings/jde", general_form(po_charges=gl, po_charge_account="0021061010.7420.4207")))
    js = jde_settings.load(store)
    assert (js.po_charges, js.charge_account) == (gl, "0021061010.7420.4207")
    assert f'name="po_charges" value="{gl}" checked' in client.get("/settings/jde").text
    follow(client, post(client, "/settings/jde", general_form()))  # (no choice in the form: kept)
    assert jde_settings.load(store).charge_account == "0021061010.7420.4207"
    follow(client, post(client, "/settings/jde", general_form(po_charges=jde_settings.CHARGES_HOLD)))
    assert jde_settings.load(store).charge_account == ""  # held again
    assert post(client, "/settings/jde", general_form(po_charges="both")).status_code == 400


def test_jde_subcontract_progress_billings_are_off_until_ticked_and_their_tax_base_is_chosen(client, store):
    """D-273: a subcontract's progress billing is held for a person until "Subcontract progress billings" is ticked
    (the JD Edwards team confirms them first: the checklist asks); what Voucher Match works a retaining row's tax out
    on is chosen beside it (the whole amount matched by default), a form without the choice keeps it."""
    text = client.get("/settings/jde").text
    assert 'name="po_subcontracts" value="1">' in text
    assert "progress billings</b> (an order of a type in Order types of subcontracts (retainage)" in text  # (B-3467)
    assert f'name="retainage_tax" value="{jde_settings.RETAINAGE_TAX_WHOLE}" checked' in text
    assert not jde_settings.load(store).po_subcontracts
    net = jde_settings.RETAINAGE_TAX_NET
    follow(client, post(client, "/settings/jde", general_form(po_subcontracts="1", retainage_tax=net)))
    js = jde_settings.load(store)
    assert (js.po_subcontracts, js.retainage_tax) == (True, net)
    text = client.get("/settings/jde").text
    assert 'name="po_subcontracts" value="1" checked>' in text and f'value="{net}" checked' in text
    follow(client, post(client, "/settings/jde", general_form()))  # unticked; no choice in the form: kept
    js = jde_settings.load(store)
    assert (js.po_subcontracts, js.retainage_tax) == (False, net)
    assert post(client, "/settings/jde", general_form(retainage_tax="both")).status_code == 400


def test_the_tax_areas_card_calls_the_names_placeholders_only_while_they_are_the_ones_a_new_set_up_starts_with(
    client, store
):
    """The tax areas card said "The tax area names are placeholders" even after the company's own were saved (by
    hand, or with Use JD Edwards' tax areas). It says so only of the names still the ones a new set-up starts with
    (``jde_settings.default_tax_map``). B-3404."""

    def legend() -> str:
        card = client.get("/settings/jde").text.split('id="tax-map"', 1)[1]
        return card.split("Codes:", 1)[0]

    assert "The tax area names are placeholders" in legend()
    tax_map = jde_settings.load(store).tax_map
    provinces = list(tax_map)
    own = {"ON": "ZONH", "NB": "ZNBH", "NS": "ZNSH", "BC": "ZBCGP", "QC": "ZQCGQ"}
    areas = [own.get(p, "ZGST") if tax_map[p].tax_area else "" for p in provinces]
    table = {"province": provinces, "tax_area": areas, "code": [tax_map[p].code for p in provinces]}
    assert "Tax areas saved." in follow(client, post(client, "/settings/jde/tax-map", table))
    assert "placeholder" not in legend()
    left = provinces.index("NT")
    table["tax_area"][left] = tax_map["NT"].tax_area  # (one left as a new set-up has it)
    follow(client, post(client, "/settings/jde/tax-map", table))
    said = legend()
    assert "The tax area names are placeholders" not in said and "NT" in said and "placeholder" in said


def test_the_tax_areas_card_never_calls_an_area_of_jd_edwards_tax_areas_as_loaded_a_placeholder(client, store):
    """B-3577: the card called a province's area a placeholder whenever its name was the one a new set-up starts with,
    even when that name is one of JD Edwards' own tax areas as loaded (saved with Use JD Edwards' tax areas): such an
    area is the company's, no placeholder. Only the names JD Edwards' tax areas don't have are said to be."""
    import json

    from ap_coder.web.pages import settings_jde
    from tests.erp.test_jde_tax_areas import f4008

    def legend() -> str:
        card = client.get("/settings/jde").text.split('id="tax-map"', 1)[1]
        return card.split("Codes:", 1)[0]

    first = jde_settings.default_tax_map()
    loaded = [(first[p].tax_area, "2013-01-01", "", rates, 0)
              for p, rates in (("AB", [5]), ("ON", [13]), ("BC", [5, 7]), ("QC", [5, 9.975]))]  # fmt: skip
    store.set_setting(jde_settings.TAX_AREAS_SETTING, json.dumps(f4008(*loaded)))
    js = jde_settings.load(store)
    said = settings_jde.placeholder_areas(js, None)
    assert not {"AB", "ON", "BC", "QC"} & set(said) and {"SK", "MB", "NB", "NT"} <= set(said), said
    text = legend()
    assert "The tax area names are placeholders" not in text and "SK" in text, text
    assert not any(f"{p}," in text or f"{p} " in text for p in ("AB", "ON", "BC", "QC")), text


def test_the_checklist_for_the_jde_team_says_what_the_page_and_voucher_match_are_today(client, store):
    """B-3467: the page's "Before the first live load" checklist called the tax areas placeholders even once the
    company's own were saved (the card's own legend says so only of the provinces still on a new set-up's names,
    B-3404), said the subcontracts' progress billings were order type OS alone (B-3403: every type of Order types of
    subcontracts (retainage), and any order with a retainage percent), and named Voucher Match's processing options
    P0411's: Voucher Match is P4314, opened with Add from Match Voucher to Open Receipt's Supplier Ledger Inquiry
    (P0411), and its processing options are P4314's (J-134)."""

    def checklist() -> str:
        text = client.get("/settings/jde").text.split("Before the first live load", 1)[1].split("</section>", 1)[0]
        return " ".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())

    def areas_line() -> str:
        return checklist().split("Tax areas and explanation codes", 1)[1].split("Account mapping", 1)[0]

    said = checklist()
    assert "(order type OS, with a retainage percent" not in said, said
    assert "Order types of subcontracts (retainage)" in said and "any order with a retainage percent" in said, said
    match = said.split("Voucher Match", 1)[1].split("Subcontracts", 1)[0]
    assert "(P0411, typed" not in match and "P4314" in match and "Match Voucher to Open Receipt" in match, match
    assert "the names here are placeholders" in areas_line() and "V, C, B, E" in areas_line()
    tax_map = jde_settings.load(store).tax_map
    provinces = list(tax_map)
    own = {"ON": "ZONH", "NB": "ZNBH", "NS": "ZNSH", "BC": "ZBCGP", "QC": "ZQCGQ"}
    areas = [own.get(p, "ZGST") if tax_map[p].tax_area else "" for p in provinces]
    table = {"province": provinces, "tax_area": areas, "code": [tax_map[p].code for p in provinces]}
    assert "Tax areas saved." in follow(client, post(client, "/settings/jde/tax-map", table))
    assert "placeholder" not in areas_line() and "V, C, B, E" in areas_line(), areas_line()
    table["tax_area"][provinces.index("NT")] = tax_map["NT"].tax_area  # (one left as a new set-up has it)
    follow(client, post(client, "/settings/jde/tax-map", table))
    line = areas_line()
    assert "NT" in line and "placeholder" in line and "the names here are placeholders" not in line, line


def test_the_subcontract_label_names_its_order_types_and_no_receipts_names_the_receipts_card_by_title(client, store):
    """Subcontract progress billings said "(order type OS)" though it covers every order type of Order types of
    subcontracts and any order with a retainage percent (``po.is_subcontract``); with no receipt loaded, the message
    sent the reader to "(10. Receipts)", a card the page titles "10. Receipts (receivers)". B-3403."""
    from ap_coder.erp import import_specs

    text = client.get("/settings/jde").text
    label = text.split('name="po_subcontracts"', 1)[1].split("</label>", 1)[0]
    assert "(order type OS)" not in label
    assert "Order types of subcontracts" in label and "retainage percent" in label
    said = jde_settings.receipts_none_said()
    assert f"({import_specs.RECEIVERS.card})" in said and "(10. Receipts)" not in said
    follow(client, post(client, "/settings/jde", general_form(po_match_to=jde_settings.MATCH_RECEIPTS)))
    assert html.escape(said, quote=False) in client.get("/settings/jde").text.replace("&#39;", "'")


def test_jde_po_lines_or_receipts_is_chosen_under_po_matched_vouchers(client, store):
    """B-2668 (D-281): what an invoice on a purchase order is matched to in JD Edwards: its PO lines (2-way, the
    default: what was received not checked) or the receipts (3-way); a form without the choice keeps it."""
    text = client.get("/settings/jde").text
    assert "Match to" in text and f'name="po_match_to" value="{jde_settings.MATCH_PO_LINES}" checked' in text
    follow(client, post(client, "/settings/jde", general_form(po_match_to=jde_settings.MATCH_RECEIPTS)))
    assert jde_settings.load(store).po_match_to == jde_settings.MATCH_RECEIPTS
    follow(client, post(client, "/settings/jde", general_form()))  # (no choice in the form: kept)
    assert jde_settings.load(store).po_match_to == jde_settings.MATCH_RECEIPTS
    assert f'name="po_match_to" value="{jde_settings.MATCH_RECEIPTS}" checked' in client.get("/settings/jde").text
    assert post(client, "/settings/jde", general_form(po_match_to="both")).status_code == 400


def test_matching_to_receipts_with_no_receipt_loaded_is_said_on_the_settings_page(client, store):
    """Match to set to Receipts (3-way) while no receipt (F43121) has been loaded: the Settings page says so and what
    to do; with PO lines (2-way), or once a receipt is kept, it says nothing of it (B-3297)."""
    import pandas as pd
    from markupsafe import escape

    from ap_coder.coding import receipts

    said = str(escape(jde_settings.receipts_none_said()))
    assert said not in client.get("/settings/jde").text
    follow(client, post(client, "/settings/jde", general_form(po_match_to=jde_settings.MATCH_RECEIPTS)))
    assert said in client.get("/settings/jde").text
    receipts.load_receivers(store, pd.DataFrame([["1", 7610, "ZB", "00001", "000", "1.000", 1, "8930", 2]],
                                                columns=["PRMATC", "PRDOCO", "PRDCTO", "PRKCOO", "PRSFXO", "PRLNID",
                                                         "PRNLIN", "PRDOC", "PRUREC"]), "tester")  # fmt: skip
    assert said not in client.get("/settings/jde").text


def test_po_matched_vouchers_on_with_no_purchase_orders_loaded_is_said_on_the_settings_page(client, store):
    """PO-matched vouchers on while no purchase order has been loaded: every invoice a PO number is read on goes with
    no G/L lines, to be matched in JD Edwards by hand, so the Settings page says so beside the box, and what to do;
    off, or once an open PO line is kept, it says nothing of it (B-3654)."""
    from markupsafe import escape

    said = str(escape(jde_settings.po_none_said()))
    assert "PO-matched vouchers is on" in jde_settings.po_none_said()
    assert said not in client.get("/settings/jde").text
    follow(client, post(client, "/settings/jde", general_form(po_matched="1")))
    assert jde_settings.po_none(store)
    assert said in client.get("/settings/jde").text
    line = {"po_number": "41007", "vendor_name": "Northwind Supply", "line_number": 1, "description": "Gravel",
            "quantity": 3, "unit_price": 12.5, "amount": 37.5, "received_quantity": 0, "gl_code": "",
            "cost_center": "", "status": "open"}  # fmt: skip
    store.import_purchase_orders([line])
    assert not jde_settings.po_none(store)
    assert said not in client.get("/settings/jde").text


def test_the_guide_says_a_company_that_matches_no_vouchers_to_purchase_orders_leaves_po_matched_vouchers_off(client):
    """docs/JDE_E1.md's PO-matched vouchers part says what a company that matches no vouchers to purchase orders does:
    leaves the box off, and may untick sending the PO number on other vouchers, each named as the page labels it
    (D-408)."""
    from pathlib import Path

    guide = (Path(__file__).resolve().parents[2] / "docs" / "JDE_E1.md").read_text(encoding="utf-8")
    part = " ".join(guide.split("### PO-matched vouchers", 1)[1].split("\n### ", 1)[0].split())
    text = client.get("/settings/jde").text
    for name in ("po_matched", "send_po_reference"):
        label = " ".join(text.split(f'name="{name}"', 1)[1].split(">", 1)[1].split("</label>", 1)[0].split())
        assert label.split(":")[0].split(" (")[0] in part, (name, label)
    assert "matches no vouchers to purchase orders" in part and "leaves *PO-matched vouchers* off" in part


def test_jde_po_line_statuses_that_close_a_line_are_980_until_a_company_types_its_own(client, store):
    """D-344, gate PO-LIN-27: the last statuses that close a PO line are JD Edwards' 980 (cancelled) by default; a
    company types its own close and cancel statuses (made-up 985) beside it; a form without the field keeps them;
    anything but three digits is refused."""
    assert jde_settings.load(store).po_closed_statuses == ["980"]
    assert 'name="po_closed_statuses" value="980"' in client.get("/settings/jde").text
    follow(client, post(client, "/settings/jde", general_form(po_closed_statuses="980, 985;985")))
    assert jde_settings.load(store).po_closed_statuses == ["980", "985"]
    follow(client, post(client, "/settings/jde", general_form()))  # (no field in the form: kept)
    assert jde_settings.load(store).po_closed_statuses == ["980", "985"]
    assert post(client, "/settings/jde", general_form(po_closed_statuses="980, closed")).status_code == 400


def test_jde_po_line_statuses_that_close_a_line_emptied_are_jd_edwards_980_again(client, store):
    """B-3093: the field emptied (or a saved setup with none) is JD Edwards' cancelled status 980 again, the one the
    empty field shows, never no status at all: every cancelled PO line would be open to be matched."""
    follow(client, post(client, "/settings/jde", general_form(po_closed_statuses="985")))
    follow(client, post(client, "/settings/jde", general_form(po_closed_statuses="")))
    assert jde_settings.load(store).po_closed_statuses == ["980"]
    assert 'name="po_closed_statuses" value="980"' in client.get("/settings/jde").text
    assert jde_settings.JdeSettings.from_json('{"po_closed_statuses": []}').po_closed_statuses == ["980"]
    assert jde_settings.po_statuses(jde_settings.load(store)).closing == {"980"}


def test_the_statuses_typed_to_close_a_po_line_are_said_to_replace_980(client, store):
    """B-3148: the statuses typed in "PO line statuses that close a line" replace 980 (the field read alone: ``985``
    closes 985's lines and no longer 980's, J-55), but its help said "980 (cancelled) and your own", as if 980 always
    closed a line. The help says the typed statuses replace 980, so a company that cancels with 980 types it too."""
    import re

    follow(client, post(client, "/settings/jde", general_form(po_closed_statuses="985")))
    assert jde_settings.po_statuses(jde_settings.load(store)).closing == {"985"}
    page = client.get("/settings/jde").text
    (said,) = re.findall(r'name="po_closed_statuses"[^>]*>\s*<small class="muted">([^<]*)</small>', page)
    assert "replace 980" in said and "type 980 too" in said and "980 (cancelled) and your own" not in said, said


def test_jde_po_line_statuses_waiting_for_an_approval_are_none_until_a_company_types_its_own(client, store):
    """D-345: no PO line status waits for an approval by default (each company sets up its own); one typed (a made-up
    333) is kept, a form without the field keeps it, anything but three digits is refused."""
    assert jde_settings.load(store).po_approval_statuses == []
    assert 'name="po_approval_statuses" value=""' in client.get("/settings/jde").text
    follow(client, post(client, "/settings/jde", general_form(po_approval_statuses="333")))
    assert jde_settings.load(store).po_approval_statuses == ["333"]
    follow(client, post(client, "/settings/jde", general_form()))  # (no field in the form: kept)
    assert jde_settings.load(store).po_approval_statuses == ["333"]
    assert post(client, "/settings/jde", general_form(po_approval_statuses="3333")).status_code == 400


def test_jde_order_types_of_subcontracts_are_os_until_a_company_types_its_own(client, store):
    """The order types whose orders are subcontracts holding back retainage are JD Edwards' OS by default; a company
    types its own beside it (made-up ZB), kept upper case and once each; a form without the field keeps them; emptied
    (or a saved setup from before the setting) they are OS again; anything but a two-character code is
    refused (D-358)."""
    assert jde_settings.load(store).po_subcontract_types == ["OS"]
    assert jde_settings.JdeSettings.from_json('{"po_matched": true}').po_subcontract_types == ["OS"]
    assert 'name="po_subcontract_types" value="OS"' in client.get("/settings/jde").text
    follow(client, post(client, "/settings/jde", general_form(po_subcontract_types="os, zb;ZB")))
    assert jde_settings.load(store).po_subcontract_types == ["OS", "ZB"]
    assert jde_settings.subcontract_types(store) == {"OS", "ZB"}
    follow(client, post(client, "/settings/jde", general_form()))  # (no field in the form: kept)
    assert jde_settings.load(store).po_subcontract_types == ["OS", "ZB"]
    assert post(client, "/settings/jde", general_form(po_subcontract_types="OS, ZBX")).status_code == 400
    follow(client, post(client, "/settings/jde", general_form(po_subcontract_types="")))
    assert jde_settings.load(store).po_subcontract_types == ["OS"]


def test_jde_remarks_choice_is_saved_and_a_form_without_it_keeps_it(client, store):
    """D-210: what the vouchers' two remarks carry is chosen on the page; AP Coder's references until it is."""
    assert jde_settings.load(store).remarks == jde_settings.REMARKS_REFERENCE
    assert f'<option value="{jde_settings.REMARKS_REFERENCE}" selected>' in client.get("/settings/jde").text
    follow(client, post(client, "/settings/jde", general_form(remarks=jde_settings.REMARKS_TYPED)))
    assert jde_settings.load(store).remarks == jde_settings.REMARKS_TYPED
    assert f'<option value="{jde_settings.REMARKS_TYPED}" selected>' in client.get("/settings/jde").text
    assert post(client, "/settings/jde", general_form(remarks="both")).status_code == 400
    follow(client, post(client, "/settings/jde", general_form(company="7")))  # without the field: kept
    assert jde_settings.load(store).remarks == jde_settings.REMARKS_TYPED


def test_jde_open_period_and_the_apis_waits_are_saved_and_checked(client, store):
    """D-182: JD Edwards' open period (a G/L date before it moved or held) and the API's waits (a voucher's request,
    a posting run, a lost answer sent again) are set on the page; a form without them keeps them."""
    form = general_form(open_from="2026-11-01", open_to="", closed_period=jde_settings.CLOSED_HOLD,
                        voucher_timeout="180", post_minutes="90", resend_minutes="15")  # fmt: skip
    assert "JD Edwards settings saved." in follow(client, post(client, "/settings/jde", form))
    js = jde_settings.load(store)
    assert (js.open_from, js.open_to, js.closed_period) == ("2026-11-01", "", jde_settings.CLOSED_HOLD)
    assert (js.voucher_timeout, js.post_minutes, js.resend_minutes) == (180, 90, 15)
    page = client.get("/settings/jde").text
    assert 'name="open_from" value="2026-11-01"' in page and 'name="voucher_timeout" value="180"' in page
    for bad in ({"open_from": "1 Nov"}, {"closed_period": "later"}, {"voucher_timeout": "0"},
                {"open_from": "2026-11-01", "open_to": "2026-10-31"}):  # fmt: skip
        assert post(client, "/settings/jde", general_form(**bad)).status_code == 400, bad
    follow(client, post(client, "/settings/jde", general_form(company="7")))  # without the new fields: kept
    assert jde_settings.load(store).open_from == "2026-11-01" and jde_settings.load(store).voucher_timeout == 180
    # B-1880: a lost voucher is never sent again sooner than its own wait and a minute (JDE may still be making it)
    short = post(client, "/settings/jde", general_form(voucher_timeout="900", resend_minutes="10"))
    assert short.status_code == 400 and "at least 16 minutes" in short.text
    assert jde_settings.load(store).resend_minutes == 15


def test_jde_lists_every_bank_account_with_its_g_l_bank_account(client, store):
    """B-684: the VLGLBA mapping was one line of CODE=value pairs, where an account could be missed or typed in the
    wrong case; each active bank account now has its own box."""
    from ap_coder.coding import banks

    rows, _ = banks.clean_rows([{"code": "CAD-OP", "name": "Operating", "currency": "CAD"},
                                {"code": "USD-OP", "name": "US", "currency": "USD"}])  # fmt: skip
    store.save_bank_accounts(rows)
    text = client.get("/settings/jde").text
    assert 'name="bank_code" value="CAD-OP"' in text and 'name="bank_code" value="USD-OP"' in text
    form = general_form(bank_code=["CAD-OP", "USD-OP"], bank_glba=["00012345", ""])
    follow(client, post(client, "/settings/jde", form))
    assert jde_settings.load(store).bank_glba == {"CAD-OP": "00012345"}
    follow(client, post(client, "/settings/jde", general_form(company="7")))  # a form without the boxes keeps them
    assert jde_settings.load(store).bank_glba == {"CAD-OP": "00012345"}


def test_jde_settings_keep_each_companys_own_period_business_units_and_bank_accounts(client, store):
    """B-2833 (D-301): with several companies, the open period, the default and header business units and each bank
    account's VLGLBA were one for all of them. Each company's own are kept (a company left blank takes the values
    above), shown again, and a period ending before it starts is refused."""
    from ap_coder.bench import jde_group
    from ap_coder.coding import banks

    rows, _ = banks.clean_rows([{"code": "CAD-OP", "name": "Operating", "currency": "CAD"}])
    store.save_bank_accounts(rows)
    assert 'id="company-values"' not in client.get("/settings/jde").text  # (one company: no such table)
    store.set_setting("jde_companies", json.dumps({c[0]: {"name": c[1], "currency": c[2], "country": c[3]}
                                                   for c in jde_group.GROUP[:2]}))  # fmt: skip
    table = client.get("/settings/jde").text.split('id="company-values"', 1)[1].split("</table>", 1)[0]
    assert 'name="cv_company" value="00210"' in table and 'name="cv_glba_code" value="CAD-OP"' in table
    own = {"cv_company": ["00210", "00220"], "cv_open_from": ["2026-10-01", ""], "cv_open_to": ["2026-10-31", ""],
           "cv_default_bu": ["21000", ""], "cv_header_bu": ["21000", ""], "cv_glba_company": ["00210", "00220"],
           "cv_glba_code": ["CAD-OP", "CAD-OP"], "cv_glba": ["22222", ""]}  # fmt: skip
    follow(client, post(client, "/settings/jde", general_form(**own)))
    assert jde_settings.load(store).company_values == {"00210": {
        "open_from": "2026-10-01", "open_to": "2026-10-31", "default_bu": "21000", "header_bu": "21000",
        "bank_glba": {"CAD-OP": "22222"}}}  # fmt: skip
    table = client.get("/settings/jde").text.split('id="company-values"', 1)[1].split("</table>", 1)[0]
    assert 'value="2026-10-31"' in table and 'value="22222"' in table
    backwards = post(client, "/settings/jde", general_form(**{**own, "cv_open_to": ["2026-09-30", ""]}))
    assert backwards.status_code == 400 and "Company 00210's open period must end on or after its first day" in (
        backwards.text)  # fmt: skip
    follow(client, post(client, "/settings/jde", general_form(company="7")))  # a form without the table keeps it
    assert jde_settings.load(store).company_values["00210"]["default_bu"] == "21000"
    store.remove_bank_account("CAD-OP")  # a bank account no longer in use keeps its box, as in Settings' own list
    table = client.get("/settings/jde").text.split('id="company-values"', 1)[1].split("</table>", 1)[0]
    assert 'name="cv_glba_code" value="CAD-OP"' in table and 'value="22222"' in table


def test_a_companys_own_values_stay_on_the_page_while_kept_once_report_9_lists_one_company(client, store):
    """B-2937 (D-322): a company's own open period saved while report 9 listed several still keyed its vouchers once
    report 9 listed only one (or no longer that company), but the page no longer showed it: nothing there changed it.
    The companies' table stays while any company has values of its own, and emptied they are gone."""
    from ap_coder.bench import jde_group

    def listed(rows) -> str:
        return json.dumps({c[0]: {"name": c[1], "currency": c[2], "country": c[3]} for c in rows})

    store.set_setting("jde_companies", listed(jde_group.GROUP[:2]))
    own = {"cv_company": ["00210", "00220"], "cv_open_from": ["", "2026-10-01"], "cv_open_to": ["", "2026-10-31"],
           "cv_default_bu": ["", ""], "cv_header_bu": ["", ""]}  # fmt: skip
    follow(client, post(client, "/settings/jde", general_form(**own)))
    store.set_setting("jde_companies", listed(jde_group.GROUP[1:2]))  # report 9 again: 00220 alone
    table = client.get("/settings/jde").text.split('id="company-values"', 1)[1].split("</table>", 1)[0]
    assert 'name="cv_company" value="00220"' in table and 'value="2026-10-31"' in table
    final = {"vendor_name": "Prairie Supply Co.", "invoice_number": "A-1", "invoice_date": "2026-11-04",
             "company": "00220"}  # fmt: skip
    assert jde_settings.for_voucher(final, jde_settings.load(store)).open_to == "2026-10-31"  # (so it still keys)
    store.set_setting("jde_companies", listed(jde_group.GROUP[:1]))  # 00210 alone: 00220 is not listed any more
    table = client.get("/settings/jde").text.split('id="company-values"', 1)[1].split("</table>", 1)[0]
    assert 'name="cv_company" value="00220"' in table and 'value="2026-10-31"' in table
    cleared = {"cv_company": ["00210", "00220"], "cv_open_from": ["", ""], "cv_open_to": ["", ""],
               "cv_default_bu": ["", ""], "cv_header_bu": ["", ""]}  # fmt: skip
    follow(client, post(client, "/settings/jde", general_form(**cleared)))
    assert jde_settings.load(store).company_values == {}
    assert 'id="company-values"' not in client.get("/settings/jde").text


def test_jde_gl_mapping_tax_areas_and_address_numbers(client, store):
    rows = {"gl_code": ["6100", "", "6200"], "cost_center": ["", "", "OPS"], "bu": ["100", "", "200"],
            "obj": ["6100", "", ""], "sub": ["", "", ""], "sbl": ["", "", ""], "sblt": ["", "", ""]}  # fmt: skip
    text = follow(client, post(client, "/settings/jde/gl-map", rows))
    assert "2 mapping rows saved." in text  # the row without a GL code is dropped
    assert [(m.gl_code, m.cost_center, m.bu) for m in jde_settings.load(store).gl_map] == [
        ("6100", "", "100"),
        ("6200", "OPS", "200"),
    ]
    csv = b"GL code,Cost center,BU,Object\n6100,,999,6100\n7000,,300,7000\n"
    response = client.post("/settings/jde/gl-map/upload", files={"file": ("map.csv", io.BytesIO(csv), "text/csv")},
                           headers=PAGE)  # fmt: skip
    assert "2 mapping rows to load." in follow(client, response)  # shown first, nothing imported yet (D-234)
    token = response.json()["redirect"].split("gl_map=")[1].split("#")[0]
    loaded = follow(client, post(client, "/settings/jde/gl-map/import", {"token": token}))
    assert "Loaded: 1 added, 1 updated." in loaded  # (6100 was mapped: its row replaced)
    assert {m.gl_code: m.bu for m in jde_settings.load(store).gl_map} == {"6100": "999", "6200": "200", "7000": "300"}
    bad = client.post("/settings/jde/gl-map/upload", files={"file": ("map.txt", io.BytesIO(b"x"), "text/plain")},
                      headers=PAGE)  # fmt: skip
    assert bad.status_code == 400

    tax_map = jde_settings.load(store).tax_map
    provinces = list(tax_map)
    areas = ["on-hst-x" if p == "ON" else tax_map[p].tax_area for p in provinces]
    codes = [tax_map[p].code for p in provinces]
    table = {"province": provinces, "tax_area": areas, "code": codes}
    text = follow(client, post(client, "/settings/jde/tax-map", table))
    assert "Tax areas saved." in text and jde_settings.load(store).tax_map["ON"].tax_area == "ON-HST-X"
    codes[0] = "Z"
    assert post(client, "/settings/jde/tax-map", table).status_code == 400

    text = follow(client, post(client, "/settings/jde/an8", {"vendor": ["Northwind Supply", ""], "an8": ["4100", "9"]}))
    assert "Address numbers saved." in text
    assert list(jde_settings.load(store).an8_overrides.values()) == ["4100"]
    assert 'value="4100"' in client.get("/settings/jde").text


# --- Data & backups -----------------------------------------------------------------------------------------------


def test_data_tab_backup_now_and_download(client, store):
    text = client.get("/settings/data").text
    assert "Data folder" in text and "No backups yet" in text
    text = follow(client, post(client, "/settings/data/backup"))
    backups = store.list_backups()
    assert len(backups) == 1 and f"Backed up to {backups[0].name}." in text
    assert backups[0].name in text and "Restore a backup…" in text
    download = client.get(f"/settings/data/backups/{backups[0].name}")
    assert download.status_code == 200 and download.content == backups[0].read_bytes()
    assert client.get("/settings/data/backups/..%2Fap_coder.db").status_code == 404
    assert client.get("/settings/data/backups/nothing.db").status_code == 404


def test_the_data_tab_names_the_three_places_ap_coder_keeps_things(client, store, tmp_path, monkeypatch):
    """The owner asked why their user folder holds two AP Coder folders. On a laptop the Data tab names all three
    places: the data folder (everything AP Coder keeps), the program folder (each update puts the new one beside it)
    and this user's own notes and logs, in a hidden folder that must not be deleted (older versions read it)."""
    monkeypatch.setenv("AP_USER_SETTINGS", str(tmp_path / "home of sam" / ".ap_coder" / "settings.json"))
    words = " ".join(html.unescape(client.get("/settings/data").text).split())
    assert f"in one folder on this computer: <code>{settings_page.data_dir(store)}</code>." in words
    assert f"The program itself is in <code>{paths.PROJECT_DIR}</code> (each update puts the new one beside" in words
    assert f"in a hidden folder, <code>{tmp_path / 'home of sam' / '.ap_coder'}</code>: don't delete it." in words


def test_the_data_tab_counts_everything_in_the_invoices_folder(client, store):
    """The Invoices tile's files: every entry of the folder, hidden files and folders too, as ``glob("*")`` counted
    them before ``os.scandir`` (D-162)."""
    folder = settings_page.invoice_dir(store)
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("a.pdf", ".hidden"):
        (folder / name).write_bytes(b"x")
    for name in ("sub", ".kept"):
        (folder / name).mkdir()
    count = len(list(folder.glob("*")))
    assert count >= 4 and settings_page.file_count(folder) == count
    assert f"{count} files in invoices/" in client.get("/settings/data").text


def test_the_data_tab_counts_no_files_in_an_invoices_folder_it_cannot_list(client, store, monkeypatch):
    """``os.scandir`` raises for a folder that can't be listed (a Windows permission, a share gone) and for a file where
    the folder should be, where ``glob("*")`` found none: Settings → Data was a 500 error."""
    folder = settings_page.invoice_dir(store)
    folder.parent.mkdir(parents=True, exist_ok=True)
    if folder.is_dir():
        folder.rmdir()
    folder.write_bytes(b"a file, not the folder")
    response = client.get("/settings/data")
    assert response.status_code == 200 and "0 files in invoices/" in response.text
    folder.unlink()
    folder.mkdir()
    (folder / "a.pdf").write_bytes(b"x")
    scandir = os.scandir

    def denied(path="."):
        if not isinstance(path, int) and os.fspath(path) == os.fspath(folder):  # (rmtree lists by file descriptor)
            raise PermissionError(13, "Access is denied", os.fspath(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", denied)
    response = client.get("/settings/data")
    assert response.status_code == 200 and "0 files in invoices/" in response.text


def test_restore_needs_restore_typed(client, store):
    backup = store.backup_now("manual")
    store.set_setting("fx_rates", "USD=9.99")  # done after the backup: undone by the restore
    for typed in ("", "restor", "yes"):
        response = post(client, "/settings/data/restore", {"name": backup.name, "confirm": typed})
        assert response.status_code == 400 and "Type RESTORE" in response.json()["error"]
    assert store.get_setting("fx_rates") == "USD=9.99"  # nothing restored
    assert post(client, "/settings/data/restore", {"name": "other.db", "confirm": "RESTORE"}).status_code == 404

    text = follow(client, post(client, "/settings/data/restore", {"name": backup.name, "confirm": " restore "}))
    assert f"Restored {backup.name}." in text and "before-restore" in text
    assert store.get_setting("fx_rates") == ""
    assert store.events(actions=["backup_restored"])


def test_a_restore_on_the_data_tab_is_refused_while_a_load_of_jd_edwards_files_runs(client, store):
    """Settings → Data & backups' Restore while a load of JD Edwards' files holds the lock of one load at a time
    (D-399): refused in the lock's words, nothing restored; a backup made during that load says so once restored
    (B-3432)."""
    import threading

    from ap_coder.core import import_lock

    backup = store.backup_now("manual")
    store.set_setting("fx_rates", "USD=9.99")
    taken, done = threading.Event(), threading.Event()

    def load() -> None:
        with import_lock.held(store.path, "Jane Doe (jde import)"):
            taken.set()
            done.wait(20)

    thread = threading.Thread(target=load)
    thread.start()
    assert taken.wait(20)
    try:
        during = store.backup_now("manual")
        response = post(client, "/settings/data/restore", {"name": backup.name, "confirm": "RESTORE"})
        error = response.json()["error"]
        assert response.status_code == 400 and error.startswith("Not restored: Jane Doe (jde import) has been loading")
        assert store.get_setting("fx_rates") == "USD=9.99"
    finally:
        done.set()
        thread.join(20)
    text = follow(client, post(client, "/settings/data/restore", {"name": during.name, "confirm": "RESTORE"}))
    assert "was made while Jane Doe (jde import) was loading JD Edwards&#39; files" in text, text


def test_data_tab_says_what_each_backup_holds_and_restores_its_files(client, store, tmp_path, ground_truth):
    """Each backup says when, what it holds, whether it was copied and whether all of it is there; restoring it brings
    back the invoice files too (D-143)."""
    invoices = store.path.parent / "invoices"
    invoices.mkdir()
    (invoices / "a.pdf").write_bytes(b"%PDF-1.4 a")
    store.add_invoice(invoices / "a.pdf", ground_truth, {})
    share = tmp_path / "share"
    share.mkdir()
    store.set_setting("backup_copy_dir", str(share))
    backup = store.backup_now()
    text = client.get("/settings/data").text
    row = text.split(f'<td class="w">{backup.name}', 1)[1].split("</tr>", 1)[0]
    assert "1 invoice" in row and "1 file" in row and "Copied" in row and "Complete" in row
    assert f'href="/settings/data?restore={backup.name}#restore"' in row and "Restore this state" in row
    assert "every invoice file" in text  # the page says what a backup holds and what restoring does
    chosen = client.get(f"/settings/data?restore={backup.name}").text
    assert (
        f'<option value="{backup.name}" selected>' in chosen
        and '<details class="st-details st-danger" id="restore" open>' in chosen
    )

    (invoices / "a.pdf").unlink()
    (invoices / "b.pdf").write_bytes(b"%PDF-1.4 came in since")
    text = follow(client, post(client, "/settings/data/restore", {"name": backup.name, "confirm": "RESTORE"}))
    assert f"Restored {backup.name}." in text and "1 put back" in text and "1 file added or changed since" in text
    assert (invoices / "a.pdf").read_bytes() == b"%PDF-1.4 a" and not (invoices / "b.pdf").exists()

    sha = paths.file_sha256(invoices / "a.pdf")
    (store.backup_dir() / "files" / sha[:2] / sha).unlink()
    store.set_setting("backup_status", "failed 2026-11-03 09:00: No space left on device")
    text = client.get("/settings/data").text
    row = text.split(f'<td class="w">{backup.name}', 1)[1].split("</tr>", 1)[0]
    assert "1 file missing" in row
    assert "The last backup failed 2026-11-03 09:00: No space left on device" in text


def test_in_a_browser_restore_this_state_restores_that_backup_once_restore_is_typed(chromium, store):
    from tests.browser import browser_on, started_backup_done

    older = store.backup_now("manual")
    store.set_setting("fx_rates", "USD=9.99")  # done after the older backup: undone by restoring it
    store.backup_now("manual")
    s = Settings()
    app = create_app(replace(s, llm=replace(s.llm, provider="off")), store, start_reader=False)
    with browser_on(chromium, app) as (browser, base):
        started_backup_done(app)  # (B-3149: a restore while it runs is refused)
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/settings/data")
        page.locator("tr", has_text=older.name).get_by_text("Restore this state").click()
        page.wait_for_url("**restore=*")
        assert page.locator("#restore").get_attribute("open") is not None
        assert page.locator("select[name=name]").input_value() == older.name
        button = page.locator('form[data-restore] button[type="submit"]')
        assert button.is_disabled()
        page.fill("input[name=confirm]", "RESTORE")
        assert button.is_enabled()
        button.click()
        page.get_by_text(f"Restored {older.name}.").wait_for()
        page.close()
    assert errors == [] and store.get_setting("fx_rates") == ""


def test_in_a_browser_a_restore_is_waited_for_however_long_it_takes(chromium, store):
    """Every action gives up after five minutes ("didn't answer", D-161), but a restore runs whole in its request (a
    safety backup first, of a database that may be gigabytes): its form (data-long) is waited for however long it
    takes, and says what was restored. Back up now still gives up."""
    from tests.browser import browser_on, started_backup_done, wait_until

    backup = store.backup_now("manual")
    s = Settings()
    app = create_app(replace(s, llm=replace(s.llm, provider="off")), store, start_reader=False)
    held: list = []
    with browser_on(chromium, app) as (browser, base):
        started_backup_done(app)  # (B-3149: a restore while it runs is refused)
        page = browser.new_page()
        page.clock.install()
        page.route("**/settings/data/backup", lambda route: held.append(route))
        page.route("**/settings/data/restore", lambda route: held.append(route))
        page.goto(base + f"/settings/data?restore={backup.name}")
        page.click("button:has-text('Back up now')")
        wait_until(page, lambda: len(held) == 1)
        page.clock.run_for(5 * 60_000 + 1000)
        page.get_by_text("AP Coder didn't answer").wait_for()
        held.pop().abort()
        page.fill("input[name=confirm]", "RESTORE")
        page.click('form[data-restore] button[type="submit"]')
        wait_until(page, lambda: len(held) == 1)
        page.clock.run_for(5 * 60_000 + 1000)
        assert page.get_by_text("didn't answer").count() == 0
        page.clock.run_for(25 * 60_000)  # half an hour in all
        assert page.locator('form[data-restore] button[type="submit"]').inner_text() == "Restoring…"
        held.pop().continue_()
        page.get_by_text(f"Restored {backup.name}.").wait_for()


def _slow_files(monkeypatch):
    """The backups' files copied only once ``release`` is set: a first copy to a slow network share (B-1553)."""
    import threading

    from ap_coder.core.store import backup_files

    release, real = threading.Event(), backup_files.snapshot

    def slow(backup, data):
        assert release.wait(20)
        return real(backup, data)

    monkeypatch.setattr(backup_files, "snapshot", slow)
    return release


def test_the_daily_backup_never_holds_up_the_start_and_the_page_says_it_is_being_made(store, monkeypatch):
    """The start made the day's backup before the dashboard opened: the first one copying every invoice file to a
    network share held it up for minutes (B-1553)."""
    import time

    release = _slow_files(monkeypatch)
    s = Settings()
    app = create_app(replace(s, llm=replace(s.llm, provider="off")), store, start_reader=False)
    started = time.monotonic()
    with TestClient(app, base_url="http://localhost") as opened:
        assert time.monotonic() - started < 5 and opened.get("/healthz").status_code == 200  # open at once
        assert "A backup is being made" in opened.get("/settings/data").text
        release.set()
        app.state.daily_backup.thread.join(20)
        assert len(store.list_backups()) == 1 and "A backup is being made" not in opened.get("/settings/data").text


def test_back_up_now_goes_on_in_the_background_when_it_takes_long(client, store, monkeypatch):
    release = _slow_files(monkeypatch)
    monkeypatch.setattr(settings_page, "BACKUP_WAIT", 0.2)
    text = follow(client, post(client, "/settings/data/backup"))
    assert "being made in the background" in text and "A backup is being made" in text
    again = follow(client, post(client, "/settings/data/backup"))  # never two at once
    assert "A backup is being made already" in again
    release.set()
    client.app.state.daily_backup.thread.join(20)
    assert len(store.list_backups()) == 1 and store.events(actions=["backup_made"])


def test_back_up_now_says_a_database_error_instead_of_an_error_page(client, store, monkeypatch):
    """B-1564: only OSError was caught on the backups' thread; a busy database gave the page a 500."""
    import sqlite3

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "backup_now", locked)
    response = post(client, "/settings/data/backup")
    assert response.status_code == 400 and "database is locked" in response.json()["error"]


def test_second_backup_folder(client, store, tmp_path):
    response = post(client, "/settings/data/backup-copy", {"folder": str(tmp_path / "missing")})
    assert response.status_code == 400 and "does not exist" in response.json()["error"]
    store.backup_dir().mkdir(parents=True, exist_ok=True)
    response = post(client, "/settings/data/backup-copy", {"folder": str(store.backup_dir())})
    assert response.status_code == 400 and "local backups folder" in response.json()["error"]
    other = tmp_path / "onedrive"
    other.mkdir()
    text = follow(client, post(client, "/settings/data/backup-copy", {"folder": f'"{other}"'}))
    assert store.get_setting("backup_copy_dir") == str(other) and "copied there too" in text
    assert list(other.glob("ap_coder-*.db"))  # a first copy straight away


def test_the_restore_panel_says_before_the_confirmation_that_the_second_backup_folder_is_cleared(client, store,
                                                                                                 tmp_path):  # fmt: skip
    """B-2108: a restore clears the second backup folder, and only the console's restore said so: on the page the
    person confirmed without knowing, and (on the server, logged out by the restore) found the box empty, or did
    not look, the backups from then on kept on the same disk only."""

    def panel() -> str:
        return client.get("/settings/data").text.split('id="restore"', 1)[1].split("</details>", 1)[0]

    store.backup_now()
    assert "second backup folder" not in panel()  # none set: nothing to say
    share = tmp_path / "share"
    share.mkdir()
    store.set_setting("backup_copy_dir", str(share))
    text = panel()
    assert "A restore clears the second backup folder" in text and html.escape(str(share)) in text
    assert "Also copy each backup to" in text  # where to set it again
    assert text.index("A restore clears the second backup folder") < text.index("to confirm")


# --- About --------------------------------------------------------------------------------------------------------


def test_about_tab(client, env_file):
    from ap_coder import __version__

    text = client.get("/settings/about").text
    assert "About this installation" in text and __version__ in text
    assert str(env_file) in text and "FastAPI" in text


def test_the_settings_page_writes_the_env_ap_coder_reads(env_file):
    """The web page writes the .env AP Coder reads (AP_ENV_FILE, else the data folder's)."""
    assert settings_page.env_path() == env_file
    assert json.dumps(sorted(settings_page.TAB_KEYS)) == json.dumps(sorted(TABS))


def test_a_page_reader_testing_itself_is_shown_as_testing_not_needs_a_look():
    from types import SimpleNamespace

    from ap_coder.ai.reading import TESTING, WARN, ReaderLine
    from ap_coder.web.pages.settings_reading import reader_rows

    rows = reader_rows(SimpleNamespace(readers=[ReaderLine("Page reader (OvisOCR2)", TESTING, "Loaded and testing."),
                                                ReaderLine("Page reader (OvisOCR2)", WARN, "Failed.")]))  # fmt: skip
    assert (rows[0]["label"], rows[0]["tone"], rows[0]["icon"]) == ("Testing itself", "info", "hourglass_top")
    assert rows[1]["label"] == "Needs a look"


def test_where_invoices_are_delivered_to_us(client, store):
    from tests.web.test_web_invoice import PAGE as HEADERS

    page = client.get("/settings/review").text
    assert "Your province (where goods are delivered to you)" in page and 'name="our_province"' in page
    bad = client.post("/settings/review", data={"our_province": "XX"}, headers=HEADERS)
    assert bad.status_code == 400
    bad = client.post("/settings/review", data={"our_province": "BC", "site_provinces": "CC400 BC"},
                      headers=HEADERS)  # fmt: skip
    assert bad.status_code == 400 and "CC400 BC" in bad.json()["error"]
    ok = client.post("/settings/review", data={"our_province": "bc", "site_provinces": "CC400 = on\nCC500=AB"},
                     headers=HEADERS)  # fmt: skip
    assert ok.status_code == 200
    assert store.our_province() == "BC" and store.site_provinces() == {"CC400": "ON", "CC500": "AB"}
    assert "CC400=ON" in client.get("/settings/review").text  # (shown once set, even with no cost centers)


def test_the_ai_reviewer_settings(client, store):
    from ap_coder.ai import verifier
    from tests.web.test_web_invoice import PAGE as HEADERS

    page = client.get("/settings/reading").text
    assert 'id="reviewer"' in page and "AI reviewer" in page and 'name="rounds"' in page
    bad = client.post("/settings/reading/reviewer", data={"on": "1", "rounds": "50", "minutes": "5"}, headers=HEADERS)
    assert bad.status_code == 400
    ok = client.post("/settings/reading/reviewer", data={"rounds": "2", "minutes": "3.5"}, headers=HEADERS)
    assert ok.status_code == 200
    assert verifier.load_settings(store) == verifier.ReviewerSettings(False, 2, 3.5)  # unticked: off
    assert "Off: invoices are approved" in client.get("/settings/reading").text


def test_a_setting_typed_with_a_line_break_is_saved_as_one_line(store, tmp_path, monkeypatch):
    env = tmp_path / ".env"
    monkeypatch.setattr(settings_page, "env_path", lambda: env)
    monkeypatch.delenv("AP_LLM_MODEL", raising=False)
    assert settings_page.save_env(store, {"AP_LLM_MODEL": "gemma\r\nAP_ALLOW_INTERNET=1"}) == ["AP_LLM_MODEL"]
    assert read_env(env) == {"AP_LLM_MODEL": "gemma AP_ALLOW_INTERNET=1"}  # one setting, nothing smuggled in


def test_jde_the_accounts_ap_posts_to_are_set_on_the_page(client, store):
    """D-268, D-269: the posting edit codes AP may post to (L, U and X ticked by default, blank always; others typed)
    and the control accounts (from the past coding, shown; others typed with the accounts never offered), on Settings
    → JD Edwards E1, as ``chart settings`` sets them on the command line."""
    store.save_journal_objects(["2110"], ["2120"], ["2310"])
    text = client.get("/settings/jde").text
    card = text.split('id="posting"', 1)[1].split("</section>", 1)[0]
    assert 'name="code" value="L" checked' in card and 'name="code" value="U" checked' in card
    assert 'name="code" value="X" checked' in card  # (B-3077)
    assert "2110 · A/P trade payable" in card and "2120 · intercompany payable" in card and "2310 · sales tax" in card
    page = follow(client, post(client, "/settings/jde/posting", {"code": ["U"], "other_codes": "m",
                                                                "never_offered": "2150, *.7701"}))  # fmt: skip
    assert "The accounts AP posts to were saved." in page
    settings = store.chart_settings()
    assert settings.postable_codes == ("", "U", "M") and settings.never_offered == ("2150", "*.7701")
    assert settings.held_back == ("2150", "*.7701", "2110", "2120", "2310")
    follow(client, post(client, "/settings/jde/posting", {"never_offered": "2150"}))
    assert store.chart_settings().postable_codes == ("",)  # nothing ticked: blank only


def test_jde_a_posting_edit_code_not_decided_yet_is_listed_with_its_accounts_until_a_person_decides(client, store):
    """D-272: a code of the chart JD Edwards' own list does not have (Z) is closed and listed on the card with how
    many accounts have it; "Leave closed" decides it (it is then listed as decided, and may be opened again), or it is
    typed among the codes AP posts to. The companies in the pilot are set on the same card."""
    from ap_coder.core.chart import ChartRow

    store.import_chart(
        [
            ChartRow("0731066120", "", "", "Head Office", 3, "N"),
            *(ChartRow("0731066120", f"54{n}0", "", f"Cost {n}", 6, "Z" if n < 3 else "") for n in range(5)),
        ]
    )
    card = client.get("/settings/jde").text.split('id="posting"', 1)[1].split("</section>", 1)[0]
    assert "Codes found in the chart, not yet decided:" in card and "Z (3 accounts)" in card
    assert 'name="closed" value="Z">' in card
    follow(client, post(client, "/settings/jde/posting", {"code": ["L", "U"], "closed": ["Z"],
                                                          "pilot_companies": "210, 00310"}))  # fmt: skip
    settings = store.chart_settings()
    assert settings.closed_codes == ("Z",) and settings.pilot == ("00210", "00310") and settings.undecided(["Z"]) == []
    card = client.get("/settings/jde").text.split('id="posting"', 1)[1].split("</section>", 1)[0]
    assert "not yet decided" not in card and 'name="closed" value="Z" checked' in card and "Z decided closed" in card
    assert 'name="pilot_companies" value="00210, 00310"' in card
    assert store.account_pairs().status("0731066120", "5400") == "not_postable"
    follow(client, post(client, "/settings/jde/posting", {"code": ["L", "U"], "other_codes": "Z"}))
    settings = store.chart_settings()
    assert settings.postable_codes == ("", "L", "U", "Z") and settings.closed_codes == () and settings.pilot == ()
    assert store.account_pairs().status("0731066120", "5400") == "ok"


def test_jde_companies_in_the_pilot_typed_with_spaces_between_are_each_a_company(client, store):
    """B-3066: "210 220" in Companies in the pilot was kept as one company "210 220", no company's: every invoice was
    then held as not in the pilot. A company number holds no space, so a space parts two, as a comma does (the codes
    AP posts to are read so already)."""
    follow(client, post(client, "/settings/jde/posting", {"code": ["L", "U"], "pilot_companies": "210 00220  310"}))
    assert store.chart_settings().pilot == ("00210", "00220", "00310")
    card = client.get("/settings/jde").text.split('id="posting"', 1)[1].split("</section>", 1)[0]
    assert 'name="pilot_companies" value="00210, 00220, 00310"' in card


def test_jde_filling_the_usual_account_when_only_the_business_unit_is_unknown_is_off_until_ticked(client, store):
    """The chart setting to fill a supplier's usual account on a guessed business unit: off by default (an older
    database has no such row), on when ticked on the Accounts AP posts to card, off again when saved unticked."""
    assert store.chart_settings().fill_usual_account is False
    card = client.get("/settings/jde").text.split('id="posting"', 1)[1].split("</section>", 1)[0]
    assert 'name="fill_usual_account" value="on">' in card
    follow(client, post(client, "/settings/jde/posting", {"code": ["L", "U"], "fill_usual_account": "on"}))
    assert store.chart_settings().fill_usual_account is True
    card = client.get("/settings/jde").text.split('id="posting"', 1)[1].split("</section>", 1)[0]
    assert 'name="fill_usual_account" value="on" checked>' in card
    follow(client, post(client, "/settings/jde/posting", {"code": ["L", "U"]}))
    assert store.chart_settings().fill_usual_account is False


def test_settings_about_says_how_this_kind_of_install_is_updated(client, store, tmp_path, monkeypatch):
    """Settings → About said "unzip the new bundle (over this folder or anywhere) and double-click its APProcessor.bat"
    for every install. That is the offline bundle's way (docs/PILOT.md, Updating AP Coder); GitHub's ZIP is offered a
    newer tested build by its own window at a start, and a git checkout updates by git, a ZIP never unzipped over the
    folder it runs from (docs/HANDOFF.md); the company server by server-update (docs/SERVER.md). Each now says its own
    (B-3602)."""
    from tests.web.test_manager import _account, _as
    from tests.webclient import web_settings

    def about(folder) -> str:
        monkeypatch.setattr(paths, "PROJECT_DIR", folder)
        return _plain(client.get("/settings/about").text)

    def _plain(page: str) -> str:
        return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())

    bundle, zipped, checkout = (tmp_path / name for name in ("bundle", "zip", "checkout"))
    for folder in (bundle, zipped, checkout):
        folder.mkdir()
    (bundle / "bundle_manifest.json").write_text("{}", encoding="utf-8")
    (checkout / ".git").mkdir()
    said = about(bundle)
    assert "unzip the new offline bundle IT gives you (over this folder or anywhere)" in said, said
    said = about(zipped)
    assert "asks Update now?" in said and "Or unzip a newer GitHub ZIP yourself" in said, said
    assert "offline bundle" not in said.split("Updating:", 1)[1].split("Help:", 1)[0], said
    said = about(checkout)
    assert "a git checkout" in said and "never unzip a ZIP over this folder" in said, said
    assert "over this folder or anywhere" not in said, said

    server = TestClient(create_app(web_settings(), store, start_reader=False, server=True),
                        base_url="http://localhost", client=("10.0.0.5", 50000), follow_redirects=False)  # fmt: skip
    _admin, token = _account(store, "boss", "admin")
    said = _plain(server.get("/settings/about", headers=_as(token)).text)
    assert "server-update" in said and "APProcessor.bat" not in said, said


def test_settings_about_on_a_laptop_shared_with_colleagues_says_the_laptops_own_way_to_update(
    store, tmp_path, monkeypatch
):
    """A laptop shared with a few colleagues (``python -m ap_coder share``) serves AP Coder as the server, with sign-in
    (AP_SHARED=1), but is updated as the laptop it is: the offline bundle unzipped, or GitHub's ZIP's *Update now?* at
    a start (docs/SERVER.md section 16). B-3602 told its owner, the Admin, that "IT updates this server ... with
    python -m ap_coder server-update", the company server's way (B-3611)."""
    from tests.web.test_manager import _account, _as
    from tests.webclient import web_settings

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "bundle_manifest.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(paths, "PROJECT_DIR", bundle)
    monkeypatch.setenv(share.SHARED_ENV, "1")
    shared = TestClient(create_app(web_settings(), store, start_reader=False, server=True),
                        base_url="http://localhost", client=("10.0.0.5", 50000), follow_redirects=False)  # fmt: skip
    _admin, token = _account(store, "owner", "admin")
    said = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", shared.get("/settings/about", headers=_as(token)).text))
                    .split())  # fmt: skip
    assert "unzip the new offline bundle IT gives you" in said and "server-update" not in said, said


def test_the_reference_says_what_the_mark_share_gives_its_server_changes():
    """docs/REFERENCE.md's row for AP_SHARED, the mark ``share`` gives the server it starts, said only what a browser
    is told under a name the laptop does not know (B-3574); the code reads it in one more place, Settings → About's
    Updating paragraph, which then says the laptop's own way (B-3611), and the second OCR engine's repair sentence
    (ops/offline.py ppocrv5_repair), which Settings → Reading then says the laptop's way, not the server's (B-3751).
    The row names all three (B-3629, B-3761)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    readers = [p for p in sorted((root / "ap_coder").rglob("*.py")) if '"AP_SHARED"' in p.read_text(encoding="utf-8")]
    assert [p.relative_to(root).as_posix() for p in readers] == [
        "ap_coder/ops/offline.py", "ap_coder/ops/share.py", "ap_coder/web/pages/settings.py",
        "ap_coder/web/security.py"]  # fmt: skip
    reference = (root / "docs" / "REFERENCE.md").read_text(encoding="utf-8")
    row = next(line for line in reference.splitlines() if line.startswith("| `AP_SHARED` |"))
    assert "B-3574" in row and "Settings → About" in row and "B-3611" in row and "never set by hand" in row
    assert "Settings → Reading" in row and "second OCR engine" in row and "B-3751" in row


def test_the_gst_only_cards_blank_says_what_becomes_of_a_gst_only_invoice_on_each_kind_of_area(client):
    """B-3632: the card said a GST-only invoice with no GST-only tax area set "goes on its province's area, or is held
    when that area can't take it". On an area that holds the PST it is neither: it goes with the exempt code and the
    GST on a G/L line of its own, which needs the GST's GL account (or with the self-assessed code when every line
    owes the PST). Each sentence of the card is tried here on a made-up voucher."""
    from ap_coder.erp import jde, jde_voucher
    from tests.erp.test_jde_tax_areas import SUITE_F4008, coded, company, doc, f4008, line, tl

    text = " ".join(html.unescape(client.get("/settings/jde").text).split())
    card = text[text.index('id="gst-only"') :]
    card = card[: card.index("</p>")]
    assert "or is held when that area can't take it" not in card
    assert "on an HST province's area such an invoice is held, to key by hand" in card
    assert "Quebec's area it goes as it is, held to key by hand once JD Edwards' tax areas are loaded" in card
    assert "the exempt code, the GST on a G/L line of its own posted to the GST's GL account" in card
    assert "when every line owes the PST, with the self-assessed code" in card

    def voucher(prov, js, exempt=()):
        inv = coded(doc([line(1, 480.0, taxes=["GST"], exempt=list(exempt))], [tl("GST", "", 0.05, 480.0, 24.0)],
                        prov=prov))  # fmt: skip
        v = jde_voucher._prepare(inv, js, "10023")
        return v.tax_code, jde.validate([inv], js, lambda f: "10023").get(1, [])

    code, held = voucher("ON", company())
    assert code == "V" and held and "key this voucher by hand" in held[0]
    assert voucher("QC", company()) == ("V", [])
    loaded = company()
    loaded.tax_areas.update(f4008(*SUITE_F4008))
    code, held = voucher("QC", loaded)
    assert code == "V" and held and "key it by hand" in held[0]
    for bc in ("C", "B", "V"):
        js = company()
        js.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", bc)
        assert voucher("BC", js, exempt=["PST"]) == ("E", [])  # (the made-up company's GST has its GL account)
        assert voucher("BC", js) == ("B", [])


def test_the_gst_only_card_says_an_invoice_some_of_whose_lines_owe_the_pst_is_held(client):
    """B-3639: the card's words for a blank box (B-3632) read as if every invoice of the GST alone on an area that
    holds the PST went with the exempt code unless every line owes the PST. One with lines that owe it beside lines
    exempt from it goes with the self-assessed code and is held (JD Edwards would accrue the PST on every line,
    J-33), the box blank or filled, under each code its province may have: the card says so, tried here on a made-up
    voucher."""
    from ap_coder.erp import jde, jde_voucher
    from tests.erp.test_jde_tax_areas import coded, company, doc, line, tl

    text = " ".join(html.unescape(client.get("/settings/jde").text).split())
    card = text[text.index('id="gst-only"') :]
    card = card[: card.index("</p>")]
    assert ("with the self-assessed code (when only some lines owe it, the invoice is held, this box blank or not)"
            in card), card  # fmt: skip

    # 365.00 that owes the PST beside 95.00 exempt from it, the GST alone charged: 5% of 460.00 = 23.00
    lines = [line(1, 365.0, taxes=["GST"]), line(2, 95.0, taxes=["GST"], exempt=["PST"])]
    for code in ("C", "B", "V"):
        for gst_only in ("", "ZGST"):
            js = company(gst_only_area=gst_only)
            js.tax_map["BC"] = jde_settings.TaxArea("ZBCGP", code)
            inv = coded(doc(lines, [tl("GST", "", 0.05, 460.0, 23.0)], prov="BC"))
            v = jde_voucher._prepare(inv, js, "10023")
            held = jde.validate([inv], js, lambda f: "10023").get(1, [])
            assert (v.tax_code, v.tax_area) == ("B", "ZBCGP"), (code, gst_only)
            assert held and "PST is owed on some lines and not on others" in held[0], (code, gst_only, held)
