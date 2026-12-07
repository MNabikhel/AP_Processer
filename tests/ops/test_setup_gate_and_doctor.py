"""The fixes from an end-to-end review (B-1211 on): the UNASSIGNED cost center in the ERP files, the command line's
setup gate, the doctor in server mode, the Exports buttons for Read-only, the Learning page's headline and the hub's
activity."""

from __future__ import annotations

import re

from ap_coder.erp import exports, jde, jde_accounts, jde_settings, jde_zfiles
from tests.conftest import copy_database
from tests.erp.test_jde import AN8, ON, _files, _invoice


def _unassigned_cost_centers(stem=ON):
    inv = _invoice(stem)
    for li in inv["final_output"]["line_items"]:
        li["predicted_cost_center"] = "UNASSIGNED"
    for e in inv["final_output"]["gl_distribution"]:
        if e.get("cost_center"):
            e["cost_center"] = "UNASSIGNED"
    return inv


def test_an_unassigned_cost_center_is_blank_in_every_erp_file():
    """B-1211: the literal "UNASSIGNED" went into the CSV/Excel/Custom files' Cost center column and into JD Edwards as
    the business unit (UNASSIGNED.1500), even with a default business unit set."""
    inv = _unassigned_cost_centers()
    rows = exports.line_rows([inv])
    assert rows and {r["cost_center"] for r in rows} == {""}
    settings = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, default_bu="100")
    assert jde.validate([inv], settings, AN8) == {}
    lines = _files([inv], settings)[jde_zfiles.DIST_FILE]
    assert lines and all(r["VNANI"].startswith("100.") for r in lines), [r["VNANI"] for r in lines]
    assert jde_accounts.account_for("1500", "UNASSIGNED", settings).bu == "100"
    # Without a default business unit the line is held back, never sent with UNASSIGNED.
    assert jde_accounts.account_for("1500", "UNASSIGNED", jde_settings.JdeSettings()) is None


def _cli_args(tmp_path, *args):
    return ["--env-file", str(tmp_path / "none.env"), "--db", str(tmp_path / "a.db"), *args]


def test_process_and_watch_refuse_until_the_gl_accounts_are_imported(tmp_path, monkeypatch, capsys):
    """B-1212: `process` and `watch --once` read and queued invoices on a fresh data folder, coded against the bundled
    sample GL accounts, while the dashboard refuses until the GL accounts are imported; the queued invoices then could
    not be checked ("Import your GL accounts first")."""
    import os
    import shutil

    from ap_coder.core.store import Store, load_sample_setup
    from ap_coder.ops import cli
    from tests.conftest import SAMPLES

    for key in [k for k in os.environ if k.startswith(("AZURE_", "AP_LLM_"))]:
        monkeypatch.delenv(key)
    folder = tmp_path / "in"
    folder.mkdir()
    shutil.copy(SAMPLES / f"{ON}.md", folder / "a.md")
    os.utime(folder / "a.md", (1_700_000_000, 1_700_000_000))
    out = ["-o", str(tmp_path / "out"), "--cache-dir", ""]
    assert cli.main(_cli_args(tmp_path, "process", str(folder), *out)) == 2
    assert "import your GL accounts" in capsys.readouterr().err
    assert cli.main(_cli_args(tmp_path, "watch", str(folder), "--once", "--cache-dir", "")) == 1
    assert "import your GL accounts" in capsys.readouterr().err
    assert Store(tmp_path / "a.db").list_invoices() == []
    load_sample_setup(Store(tmp_path / "a.db"))  # the sample setup (the demo) is a setup: it reads
    assert cli.main(_cli_args(tmp_path, "process", str(folder), *out)) == 0
    assert len(Store(tmp_path / "a.db").list_invoices()) == 1


def test_the_doctor_checks_the_server_accounts_the_jd_edwards_api_and_the_hub_feed(tmp_path, monkeypatch, capsys):
    """B-1213: with AP_SERVER_MODE=1 and no accounts the doctor said 0 failures (nobody can log in), and it had no line
    for the JD Edwards API (on, password, last test, vouchers waiting) nor the finance hub feed (on, folder, last
    run)."""
    import json

    from ap_coder.core.store import Store
    from ap_coder.erp import jde_ais
    from ap_coder.ops import cli, offline

    data = tmp_path / "data"
    data.mkdir()
    db = data / "ap_coder.db"
    store = Store(db)
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    monkeypatch.setenv(offline.SERVER_ENV, "1")
    monkeypatch.delenv(jde_ais.PASSWORD_ENV, raising=False)
    args = ["--env-file", str(tmp_path / "none.env"), "--db", str(db), "doctor"]
    assert cli.main(args) == 1
    out = capsys.readouterr().out
    assert "[FAIL] server accounts" in out and "python -m ap_coder users add --admin <name>" in out
    assert "username admin and the password admin, in a browser on this server" in out  # the first sign-in (D-243)
    assert f"setup code {store.first_setup_code()}" in out  # (made by the doctor when the server has none yet)
    assert "[SKIP] JD Edwards API" in out and "[SKIP] finance hub feed" in out

    store.add_user("jsmith", "a long enough password 1", role="admin")
    store.set_setting(jde_ais.SETTING_KEY, json.dumps({"base_url": "https://jde.company.local:9300", "step2": True}))
    store.set_setting("hub_enabled", "on")
    store.set_setting("hub_folder", str(tmp_path / "nowhere"))
    assert cli.main(args) == 1
    out = capsys.readouterr().out
    assert "[PASS] server accounts" in out and "1 account" in out
    assert "[FAIL] JD Edwards API" in out and "No password saved" in out
    assert "JD Edwards API test" in out and "never tested" in out
    assert "[PASS] JD Edwards API queue" in out and "nothing waiting" in out
    assert "finance hub feed" in out and "nowhere" in out and "never run" in out


def test_read_only_is_not_offered_the_export_batch_downloads(tmp_path, setup_demo_template):
    """B-1214: the Exports page showed "Download again" and "Approved PDFs (ZIP)" to Read-only: both are refused
    (403)."""
    from fastapi.testclient import TestClient

    from ap_coder.web.app import create_app
    from tests.web.test_server_role_pages import GOOD
    from tests.webclient import enrol, sign_in, web_settings

    store = copy_database(setup_demo_template, tmp_path / "private" / "ap_coder.db")  # sample setup, then the demo
    batch = store.create_export_batch([i["id"] for i in store.list_invoices("approved")][:1], "xlsx")
    app = create_app(web_settings(), store, start_reader=False, server=True)
    uid = store.add_user("viewer", GOOD, role="readonly")
    with store._conn() as conn:
        conn.execute("UPDATE users SET must_change = 0 WHERE id = ?", (uid,))
    enrol(store, uid)  # (D-146)
    client = TestClient(app, base_url="https://localhost", client=("10.0.0.5", 50000), follow_redirects=False)
    assert sign_in(client, "viewer", GOOD).status_code == 200
    page = client.get(f"/exports?batch={batch}", headers={"Accept": "text/html"}).text
    assert f"/exports/batches/{batch}/download" not in page and "approved-pdfs.zip" not in page
    assert client.get(f"/exports/batches/{batch}/download").status_code == 403


def test_the_learning_headline_says_which_approvals_only_had_blanks_filled_in(tmp_path, ground_truth):
    """B-1215: Learning said "Approved as coded 100%, 2 of 2 needed no change" when AP had filled in every GL account
    the AI left UNASSIGNED on one of them (the same page lists those lines as "coded by AP"). Its line says how many
    only had blanks filled in by AP, which are not in the figure (D-112)."""
    import copy
    import re

    from ap_coder.core.store import Store
    from ap_coder.erp import insights
    from ap_coder.web.pages.learning import coding_context

    store = Store(tmp_path / "ap.db")
    a = store.add_invoice(tmp_path / "a.pdf", ground_truth, {"requires_review": True})
    blank = copy.deepcopy({**ground_truth, "invoice_number": "X-2"})
    for li in blank["line_items"]:
        li["predicted_gl_code"] = "UNASSIGNED"
    b = store.add_invoice(tmp_path / "b.pdf", blank, {"requires_review": True})
    store.approve_invoice(a, ground_truth, "jane")
    store.approve_invoice(b, {**ground_truth, "invoice_number": "X-2"}, "jane")
    assert insights.approved_as_coded(store) == (1, 2)  # D-112: filling in a blank is neither as coded nor corrected
    tiles = " ".join(str(t) for t in coding_context(store, "")["tiles"])
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", tiles))
    assert "2 of 2 needed no change" not in text
    assert "1 of 2 needed no change, 1 only had blanks filled in by AP" in text
    page = insights.compute(store)
    assert (page["approved_clean"], page["approved_filled"]) == (1, 1)


def test_the_hub_leaves_out_ap_s_reasons_and_tests_and_sample_setups_say_who(tmp_path, monkeypatch):
    """B-1216: the finance hub's `activity` sent AP's reason for a lesson (lesson_explained) in detail_json, although
    FINANCE_HUB.md leaves the learning memory's lessons out; jde_api_tested and the sample setup's accounts_imported
    were recorded without who did it."""
    import json

    from ap_coder.core.store import Store, load_sample_setup
    from ap_coder.erp import jde_ais
    from ap_coder.erp.hub import tables
    from tests.fake_ais import PASSWORD, FakeAis

    store = Store(tmp_path / "ap_coder.db")
    store.log_event("lesson_explained", actor="jane", detail={"situation": "acme|gl", "reason": "Rent goes to 6100"})
    (row,) = [r for r in tables.activity(store, tables.Context()) if r["action"] == "lesson_explained"]
    assert row["actor"] == "jane" and "Rent goes to 6100" not in row["detail_json"]
    assert "acme|gl" not in row["detail_json"]

    load_sample_setup(store, cost_centers=False, actor="jane")
    assert {e["actor"] for e in store.events(actions=["accounts_imported"])} == {"jane"}
    with FakeAis() as ais:
        store.set_setting(jde_ais.SETTING_KEY, ais.settings().to_json())
        monkeypatch.setenv(jde_ais.PASSWORD_ENV, PASSWORD)
        assert jde_ais.connection_test(store, actor="jane")["ok"]
    (tested,) = store.events(actions=["jde_api_tested"])
    assert tested["actor"] == "jane", json.dumps(tested)


def test_the_doctor_asks_no_gst_account_of_a_laptop_that_keys_the_gst_on_the_pay_item(tmp_path, monkeypatch, capsys):
    """B-2315: on a laptop's new data folder (JD Edwards' keying set up, docs/PROTOTYPE.md) the doctor warned "tax GST
    recoverable but no GL account mapped yet (invoices with it will error)": the GST/HST goes on the voucher's pay item
    and JD Edwards posts it itself, so no GL account is asked for and no invoice errors (B-2259)."""
    from ap_coder.bench import jde_exports
    from ap_coder.erp import jde_settings
    from ap_coder.ops import chart_cmd, cli
    from ap_coder.web.core import first_run

    data = tmp_path / "data"
    data.mkdir()
    db = data / "ap_coder.db"
    store = first_run(db, server=False)
    jde_exports.write_all(tmp_path / "jde")  # the made-up company's chart and business units, loaded as on the page
    chart_cmd.import_files(store, tmp_path / "jde" / jde_exports.CHART_FILE, tmp_path / "jde" / jde_exports.UNITS_FILE)
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    args = ["--env-file", str(tmp_path / "none.env"), "--db", str(db), "doctor"]
    cli.main(args)
    out = capsys.readouterr().out
    for tax in ("GST", "HST"):
        line = next(line for line in out.splitlines() if line.startswith("[") and f"tax {tax} " in line)
        assert line.startswith("[PASS]") and "JD Edwards posts it" in line and "will error" not in line, line

    settings = jde_settings.load(store)  # the tax coded to G/L lines: then the account is needed, as before
    settings.amount_mode = jde_settings.AMOUNT_GL
    jde_settings.save(store, settings)
    cli.main(args)
    assert "[WARN] tax GST" in capsys.readouterr().out


def _server_accounts(store):
    from ap_coder.ops.doctor import store_checks

    return next(c for c in store_checks(store, server=True) if c.area == "server accounts")


def test_the_doctor_fails_a_server_whose_authenticator_key_is_gone(store):
    """B-2525: "server accounts PASS" while every authenticator code is refused: the key that opens them is gone."""
    from ap_coder.core import authenticator
    from ap_coder.ops.doctor import FAIL, PASS
    from tests.webclient import enrol

    uid = store.add_user("boss", "a long admin password 1", role="admin", must_change=False)
    enrol(store, uid)
    assert _server_accounts(store).status == PASS
    (store.path.parent / authenticator.KEY_FILE).unlink()
    line = _server_accounts(store)
    assert line.status == FAIL and authenticator.KEY_FILE in line.detail, line


def test_with_the_key_gone_the_doctor_counts_only_the_active_accounts_with_an_app(store):
    """B-2525: with the key gone, the doctor said "nobody can log in" though an Admin without an app still can (a new
    key is made when they set one up): an account turned off counted, and one active Clerk with an app was all."""
    from ap_coder.core import authenticator
    from ap_coder.ops.doctor import FAIL, PASS, WARN
    from tests.webclient import enrol

    boss = store.add_user("boss", "a long admin password 1", role="admin", must_change=False)
    for name in ("carl", "dana"):
        enrol(store, store.add_user(name, "a long clerk password 1", role="clerk", must_change=False))
    store.deactivate_user(store.find_user("carl")["id"])
    store.deactivate_user(store.find_user("dana")["id"])
    (store.path.parent / authenticator.KEY_FILE).unlink()
    assert _server_accounts(store).status == PASS  # the two with an app are turned off
    with store._conn() as conn:
        conn.execute("UPDATE users SET active = 1 WHERE username = 'dana'")
    line = _server_accounts(store)
    assert line.status == WARN and "dana" in line.detail and "carl" not in line.detail and "boss" not in line.detail
    with store._conn() as conn:  # the Admin's app set up too: no Admin can log in
        conn.execute("UPDATE users SET totp_on = 1 WHERE id = ?", (boss,))
    line = _server_accounts(store)
    assert line.status == FAIL and authenticator.KEY_FILE in line.detail, line


def test_the_doctor_fails_a_server_whose_only_admin_can_no_longer_log_in(store, monkeypatch):
    """B-2525: "server accounts PASS" while the only Admin's temporary password is past its 3 days."""
    import time

    from ap_coder.core.store import users
    from ap_coder.ops.doctor import FAIL, PASS

    boss = store.add_user("boss", "a long admin password 1", role="admin")  # as `users add --admin`: temporary
    store.add_user("carl", "a long clerk password 1", role="clerk", must_change=False)
    with store._conn() as conn:  # signed in before (B-2533: a first Admin's lasts until then)
        conn.execute("UPDATE users SET last_login = '2026-11-01T09:00:00' WHERE id = ?", (boss,))
    assert _server_accounts(store).status == PASS
    later = time.time() + users.TEMPORARY_SECONDS + 60
    monkeypatch.setattr(users.time, "time", lambda: later)
    line = _server_accounts(store)
    assert line.status == FAIL and "python -m ap_coder users reset boss" in line.detail, line


def test_the_web_setup_report_says_what_the_doctor_says_of_the_taxes_jde_posts(tmp_path, monkeypatch, capsys):
    """B-2526: Help → Report a problem's setup report still warned "tax GST ... no GL account mapped yet (invoices with
    it will error)" where `python -m ap_coder doctor` passes it: the page made its own report, without what JD Edwards
    posts itself and without the database's own lines."""
    from ap_coder.bench import jde_exports
    from ap_coder.ops import chart_cmd, cli
    from ap_coder.web.core import first_run
    from ap_coder.web.pages import help as help_page

    data = tmp_path / "data"
    data.mkdir()
    db = data / "ap_coder.db"
    store = first_run(db, server=False)
    jde_exports.write_all(tmp_path / "jde")
    chart_cmd.import_files(store, tmp_path / "jde" / jde_exports.CHART_FILE, tmp_path / "jde" / jde_exports.UNITS_FILE)
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    monkeypatch.setenv("AP_ENV_FILE", str(tmp_path / "none.env"))
    cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(db), "doctor"])
    doctor = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[")]
    help_page.forget_setup_report()
    report = help_page.setup_report(store)
    gst = next(line for line in report.splitlines() if "tax GST " in line)
    assert "will error" not in gst and "JD Edwards posts it" in gst, gst
    assert "finance hub feed" in report and "reference data source:" in report

    def areas(lines):
        return [re.split(r"\s{2,}", line, maxsplit=1)[0].split("] ", 1)[1] for line in lines if line.startswith("[")]

    assert areas(report.splitlines()) == areas(doctor)  # the same checks, in the same order


def test_the_doctor_says_when_a_laptops_admin_can_no_longer_sign_in(store, monkeypatch):
    """B-2571: on a laptop that signs in (D-243), the doctor said nothing of its Admin's account: the codes' key gone
    (every code refused) or the temporary password past its 3 days (after `users reset-2fa`) passed unseen, as the
    server's did before B-2525."""
    import time

    from ap_coder.core import authenticator
    from ap_coder.core.store import users
    from ap_coder.core.store.sign_in import LAPTOP, SIGN_IN
    from ap_coder.ops.doctor import FAIL, PASS, store_checks
    from tests.webclient import enrol

    def line():
        return next(c for c in store_checks(store, server=False) if c.area == "laptop sign-in")

    store.set_setting(SIGN_IN, LAPTOP)
    assert line().status == PASS and "admin / admin" in line().detail  # no account yet: the first sign-in
    pat = store.add_user("pat", "a long admin password 1", role="admin", must_change=False)
    enrol(store, pat)
    assert line().status == PASS
    (store.path.parent / authenticator.KEY_FILE).unlink()
    said = line()
    assert said.status == FAIL and authenticator.KEY_FILE in said.detail and "users reset-2fa pat" in said.detail
    store.reset_authenticator(pat, actor="the server console")  # a temporary password, the app to set up again
    with store._conn() as conn:
        conn.execute("UPDATE users SET last_login = '2026-11-01T09:00:00' WHERE id = ?", (pat,))
    assert line().status == PASS
    later = time.time() + users.TEMPORARY_SECONDS + 60
    monkeypatch.setattr(users.time, "time", lambda: later)
    said = line()
    assert said.status == FAIL and "users reset-2fa pat" in said.detail and "3 days" in said.detail, said


def test_the_doctor_says_when_vouchers_are_matched_to_receipts_and_no_receipt_is_loaded(store):
    """Settings → JD Edwards E1 → Match to set to Receipts (3-way) and no receipt (F43121) ever loaded: the doctor
    warns, saying what to do; matched to PO lines (2-way), or with a receipt kept, it says nothing of it (B-3297)."""
    import pandas as pd

    from ap_coder.coding import receipts
    from ap_coder.erp import jde_settings
    from ap_coder.ops.doctor import WARN, store_checks

    def line():
        return [c for c in store_checks(store, server=False) if c.area == "JD Edwards receipts"]

    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, jde_settings.JdeSettings(po_matched=True))
    assert line() == []
    jde_settings.save(store, jde_settings.JdeSettings(po_matched=True, po_match_to=jde_settings.MATCH_RECEIPTS))
    (said,) = line()
    assert said.status == WARN and said.detail == jde_settings.receipts_none_said()
    receipts.load_receivers(store, pd.DataFrame([["1", 7610, "ZB", "00001", "000", "1.000", 1, "8930", 2]],
                                                columns=["PRMATC", "PRDOCO", "PRDCTO", "PRKCOO", "PRSFXO", "PRLNID",
                                                         "PRNLIN", "PRDOC", "PRUREC"]), "tester")  # fmt: skip
    assert line() == []


def test_the_doctor_says_when_po_matched_vouchers_is_on_and_no_purchase_order_is_loaded(store):
    """Settings → JD Edwards E1 → PO-matched vouchers on and no purchase order ever loaded: the doctor warns, saying
    what to do, as it does for receipts; off, or with an open PO line kept, it says nothing of it (B-3654)."""
    from ap_coder.erp import jde_settings
    from ap_coder.ops.doctor import WARN, store_checks

    def line():
        return [c for c in store_checks(store, server=False) if c.area == "JD Edwards purchase orders"]

    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, jde_settings.JdeSettings())
    assert line() == []
    jde_settings.save(store, jde_settings.JdeSettings(po_matched=True))
    (said,) = line()
    assert said.status == WARN and said.detail == jde_settings.po_none_said()
    order_line = {"po_number": "41007", "vendor_name": "Northwind Supply", "line_number": 1, "description": "Gravel",
            "quantity": 3, "unit_price": 12.5, "amount": 37.5, "received_quantity": 0, "gl_code": "",
            "cost_center": "", "status": "open"}  # fmt: skip
    store.import_purchase_orders([order_line])
    assert line() == []


def test_the_doctor_starts_on_a_env_holding_a_null_character_and_says_which_line_to_fix(
    tmp_path, monkeypatch, capsys, caplog
):
    """A NUL in one .env value stopped the doctor (and every start) with "embedded null byte"; it now runs, and its
    settings file line says which setting was left out and what to do (B-3561)."""
    from ap_coder.core import config
    from ap_coder.ops import cli

    env = tmp_path / "with-null.env"
    env.write_bytes(b"AP_PAGE_READER_BACKUP_URL=http://10.4.4.4\x00:8081/v1\n")
    monkeypatch.delenv("AP_PAGE_READER_BACKUP_URL", raising=False)
    monkeypatch.setattr(config, "_LEFT_OUT", {})
    monkeypatch.setenv("AP_PRIVATE_DIR", str(tmp_path / "data"))
    with caplog.at_level("WARNING", logger="ap_coder.core.config"):
        cli.main(["--env-file", str(env), "--db", str(tmp_path / "data" / "ap_coder.db"), "doctor"])
    out = capsys.readouterr().out
    assert "[WARN] settings file" in out and "AP_PAGE_READER_BACKUP_URL" in out
    assert "left out" in out and "Settings" in out
    said = [r for r in caplog.records if "AP_PAGE_READER_BACKUP_URL" in r.getMessage()]
    assert len(said) == 1  # the start says it once too (a warning: the window shows it)


def test_no_line_of_the_doctor_report_holds_an_endpoint_address(tmp_path, monkeypatch, capsys):
    """The report begins "no secrets or endpoint URLs included", but its page reader line printed the model server's
    address, the JD Edwards API and Azure lines their host and the finance hub line its OneLake address. Every
    address AP Coder may contact is named by its setting instead, on every line, printed or as JSON (B-3579)."""
    import json

    from ap_coder.ai import azure_check
    from ap_coder.core.store import Store
    from ap_coder.erp import jde_ais
    from ap_coder.ops import cli

    data = tmp_path / "data"
    data.mkdir()
    db = data / "ap_coder.db"
    store = Store(db)
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    monkeypatch.setenv("AP_ALLOW_INTERNET", "0")
    addresses = {"AP_LLM_BASE_URL": "http://127.0.0.1:9/v1",  # (nothing listens there: answered at once)
                 "AP_PAGE_READER_BASE_URL": "http://8.8.8.8:4321/v1",  # (refused by this build: never contacted)
                 "AP_LLM_BACKUP_URL": "http://lmstudio.example.com:4322/v1",
                 azure_check.ENDPOINT_ENV: "https://zzmadeupreader.cognitiveservices.azure.com/"}  # fmt: skip
    for name, url in addresses.items():
        monkeypatch.setenv(name, url)
    monkeypatch.setenv(azure_check.KEY_ENV, "made-up-key-0001")
    monkeypatch.setenv(jde_ais.PASSWORD_ENV, "made-up-password")
    store.set_setting(jde_ais.SETTING_KEY, json.dumps({"base_url": "https://e1ais.example.org:9300", "step1": True}))
    store.set_setting(jde_ais.SETTING_KEY + "_tested",
                      json.dumps({"ok": False, "at": "2026-11-30 09:15",
                                  "error": "https://e1ais.example.org:9300/jderest/v3 did not answer"}))  # fmt: skip
    store.set_setting(azure_check.ENABLED_KEY, "on")
    for key, value in (("hub_enabled", "on"), ("hub_mode", "onelake"),
                       ("hub_onelake_url", "https://onelake.dfs.fabric.microsoft.com/zzworkspace/zzlake")):  # fmt: skip
        store.set_setting(key, value)
    hosts = ("127.0.0.1:9", "8.8.8.8", "lmstudio.example.com", "zzmadeupreader", "e1ais.example.org", "zzworkspace")
    args = ["--env-file", str(tmp_path / "none.env"), "--db", str(db), "doctor"]
    cli.main(args)
    report = capsys.readouterr().out
    assert report.startswith("## AP Coder doctor report (no secrets or endpoint URLs included)")
    lines = {line.split("] ", 1)[1].split("  ", 1)[0]: line for line in report.splitlines() if line.startswith("[")}
    for area in ("local model", "page reader", "JD Edwards API", "JD Edwards API test", "finance hub feed",
                 azure_check.NAME):  # fmt: skip
        assert area in lines, report
    assert [line for line in report.splitlines() if any(h in line for h in hosts)] == [], report
    assert "AP_PAGE_READER_BASE_URL" in lines["page reader"] and "AP_LLM_BASE_URL" in lines["local model"]
    cli.main([*args, "--json"])
    shown = capsys.readouterr().out
    assert json.loads(shown)["checks"] and not [h for h in hosts if h in shown]


def test_a_model_server_named_by_a_plain_word_leaves_that_word_in_the_report(tmp_path, monkeypatch):
    """A model server on the office network may be named by one word (http://server:1234/v1, http://model:1234/v1):
    its address is said as its setting, but the same word elsewhere in the report ("Start server", "model files") is
    a word, not an address, and stays as written (B-3596)."""
    from ap_coder.core.config import Settings
    from ap_coder.ops.doctor import PASS, WARN, Check, without_addresses

    monkeypatch.setenv("AP_LLM_BASE_URL", "http://server:1234/v1")
    monkeypatch.setenv("AP_LLM_BACKUP_URL", "http://model:4322/v1")
    settings = Settings.from_env(tmp_path / "none.env")
    checks = [Check("local model", WARN, "not running at http://server:1234/v1 (optional: accounts come from AP's "
                    "history meanwhile; LM Studio: Developer tab -> Start server)"),
              Check("chat model server (backup)", WARN, "model:4322: not answering"),
              Check("OCR PP-OCRv5", PASS, "3 model files present")]  # fmt: skip
    said = [c.detail for c in without_addresses(checks, settings)]
    assert said == ["not running at AP_LLM_BASE_URL (optional: accounts come from AP's history meanwhile; LM Studio: "
                    "Developer tab -> Start server)", "AP_LLM_BACKUP_URL: not answering",
                    "3 model files present"]  # fmt: skip


def test_a_model_server_named_by_one_word_is_not_named_in_the_line_that_says_it_cannot_be_found(tmp_path,
                                                                                              monkeypatch):  # fmt: skip
    """A model or page-reader server named by one word that this computer cannot find, or finds off the office
    network, was named by that word in the doctor's report ("not answering: zqbak can't be found on the network"),
    printed, as JSON and in Help -> Report a problem, though it begins "no endpoint URLs included". That word goes as
    the setting where the error names it, in every line; elsewhere a one-word host is a word of the report and stays
    as written (B-3596, B-3644)."""
    import ipaddress
    import json

    import pytest

    from ap_coder.core import config
    from ap_coder.core.config import Settings
    from ap_coder.ops.doctor import PASS, WARN, Check, as_json, format_checks, without_addresses

    servers = {"AP_LLM_BASE_URL": "zqchat", "AP_LLM_BACKUP_URL": "zqbak", "AP_PAGE_READER_BASE_URL": "server",
               "AP_PAGE_READER_BACKUP_URL": "model"}  # fmt: skip
    for name, host in servers.items():
        monkeypatch.setenv(name, f"http://{host}:4317/v1")
    settings = Settings.from_env(tmp_path / "none.env")
    errors = []
    for found in ([], [ipaddress.ip_address("8.8.4.4")]):  # (none, then one off the office network)
        monkeypatch.setattr(config, "_resolved", lambda name, found=found: found)
        for host in servers.values():
            with pytest.raises(OSError) as raised:
                config.pinned_addresses(f"{host}:4317")
            errors.append(str(raised.value))
    assert (
        "zqbak can't be found on the network" in errors
        and "model is not on this computer or the office network" in errors
    )
    areas = ["local model", "chat model server (backup)", "page reader", "page reader server (backup)"] * 2
    ordinary = [Check("local model", WARN, "not running (LM Studio: Developer tab -> Start server)"),
                Check("OCR PP-OCRv5", PASS, "3 model files present")]  # fmt: skip
    checks = [Check(area, WARN, f"not answering: {why}") for area, why in zip(areas, errors, strict=True)] + ordinary
    shown = without_addresses(checks, settings)
    names = [*servers] * 2
    assert [c.detail for c in shown[:8]] == [f"not answering: {name} {why.split(' ', 1)[1]}"
                                             for name, why in zip(names, errors, strict=True)]  # fmt: skip
    assert [c.detail for c in shown[8:]] == [c.detail for c in ordinary]
    report, as_said = format_checks(shown), json.loads(as_json(shown, "test"))
    for host in ("zqchat", "zqbak"):
        assert host not in report and host not in json.dumps(as_said), host


# The tax accounts of the vouchers built below, one a tax, so where each tax goes can be told from its account.
TAX_ACCOUNTS = {"GST": "2311", "HST": "2312", "PST": "2313", "QST": "2320"}
# (province, its lines' amounts, taxes charged on them, lines exempt from the PST): made-up figures, each tax the
# province's rate (T-02) of the lines.
INVOICES = [
    ("AB", [420.0], [("GST", 0.05, 21.0)], False),
    ("BC", [380.0], [("GST", 0.05, 19.0), ("PST", 0.07, 26.6)], False),
    ("BC", [250.0], [("GST", 0.05, 12.5)], False),  # the PST owed, not charged: self-assessed
    ("BC", [640.0], [("GST", 0.05, 32.0)], True),  # a service the PST does not apply to
    ("SK", [200.0], [("GST", 0.05, 10.0), ("PST", 0.06, 12.0)], False),
    ("MB", [300.0], [("GST", 0.05, 15.0), ("PST", 0.07, 21.0)], False),
    ("QC", [500.0], [("GST", 0.05, 25.0), ("QST", 0.09975, 49.88)], False),
    ("ON", [900.0], [("HST", 0.13, 117.0)], False),
    ("NB", [260.0], [("HST", 0.15, 39.0)], False),
]


def _keyed_jde(store, changes=(), gst_only="", on_gl=False):
    """JD Edwards keying the department's way (every province on code V) with ``changes`` to its tax map, each
    (province, tax area, code), and the GST-only tax area ``gst_only``; the tax on G/L lines with ``on_gl``."""
    from ap_coder.erp import jde_prototype

    settings = jde_prototype.prototype_settings(jde_settings.load(store))
    settings.default_bu = "CORP"
    settings.gst_only_area = gst_only
    for province, area, code in changes:
        settings.tax_map[province] = jde_settings.TaxArea(area, code)
    if on_gl:
        settings.amount_mode = jde_settings.AMOUNT_GL
    jde_settings.save(store, settings)
    jde_settings.show(store, True)
    return jde_settings.load(store)


def _on_our_accounts(settings):
    """The taxes some voucher of ``INVOICES`` posts to a tax account of AP Coder's, on the batch files and on the
    keying sheet alike (each recoverable, with its own account); the vouchers held back post nothing."""
    from ap_coder.coding.tax import TaxRateTable, TaxSetup, TaxTreatment, build_gl_distribution
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.tax_setup import RECOVERABLE
    from ap_coder.erp import jde_keying
    from tests.erp.test_jde_gl_mode import doc, line, tl

    setup = TaxSetup(TaxRateTable.load(), {t: TaxTreatment(t, RECOVERABLE, gl) for t, gl in TAX_ACCOUNTS.items()})
    taxes_of = {gl: t for t, gl in TAX_ACCOUNTS.items()}
    found = set()
    for n, (province, amounts, taxes, exempt) in enumerate(INVOICES, 1):
        charged = [t for t, _rate, _amount in taxes]
        lines = [line(i, a, taxes=charged, exempt=["PST"] if exempt else None) for i, a in enumerate(amounts, 1)]
        final = doc(lines, [tl(t, province, rate, sum(amounts), amount) for t, rate, amount in taxes], prov=province)
        final["gl_distribution"] = build_gl_distribution(InvoiceCoding.model_validate(final), setup)
        inv = {"id": n, "final_output": final}
        if jde.validate([inv], settings, lambda f: "10023").get(n):
            continue
        _headers, dist, _ = jde_zfiles.voucher_rows(inv, "10023", settings)
        batch = {taxes_of[r["VNANI"].split(".")[1]] for r in dist if r["VNANI"].split(".")[1] in taxes_of}
        ready, _held = jde_keying.vouchers([inv], settings, lambda f: "10023")
        keyed = {taxes_of[li.account.split(".")[1]] for v in ready for li in v.lines
                 if li.account.split(".")[1] in taxes_of}  # fmt: skip
        assert batch == keyed, (province, batch, keyed)
        found |= batch
    return found


def test_each_tax_jd_edwards_posts_is_judged_on_the_codes_of_the_provinces_that_charge_it(store):
    """B-3605: the taxes JD Edwards posts itself were those every province's tax explanation code recovers: one
    province on code C (a GST+PST area) dropped the QST, which Quebec keys on V, so the doctor, Getting started and
    the Sales tax accounts tab asked a QST account no voucher posts to. Each tax is judged on the provinces that
    charge it (T-02): the QST on Quebec's code, the PST on BC's, Saskatchewan's and Manitoba's, the HST on the HST
    provinces', the GST on every province's, with the GST alone on a PST province's own area going to the exempt code
    (B-922). None is said to need no account while a voucher posts it to one of AP Coder's: proved on vouchers built
    for each case."""
    from ap_coder.core.tax_setup import EXPENSE_SEPARATE
    from ap_coder.ops.doctor import taxes_jde_posts

    every = {"GST", "HST", "PST", "QST"}
    cases = [
        ("every province on V", (), "", every),
        ("BC on C, the GST-only area set", [("BC", "ZBCGP", "C")], "ZGST", every - {"PST"}),
        ("BC on C, no GST-only area", [("BC", "ZBCGP", "C")], "", {"HST", "QST"}),
        ("BC on V on its own area", [("BC", "ZBCGP", "V")], "ZGST", every),
        ("BC on V on its own area, no GST-only area", [("BC", "ZBCGP", "V")], "", every - {"GST"}),
        ("Quebec on C", [("QC", "ZQCGQ", "C")], "ZGST", every - {"QST"}),
        ("Quebec on B", [("QC", "ZQCGQ", "B")], "ZGST", every - {"QST"}),
        ("Quebec's box empty, on V: its vouchers held", [("QC", "", "V")], "", every),
        ("New Brunswick with no area and no code", [("NB", "", "")], "", {"PST", "QST"}),
    ]
    for name, changes, gst_only, posts in cases:
        settings = _keyed_jde(store, changes, gst_only)
        assert taxes_jde_posts(store) == posts, name
        assert not taxes_jde_posts(store) & _on_our_accounts(settings), name
    settings = _keyed_jde(store, [("BC", "ZBCGP", "C")])
    assert "GST" in _on_our_accounts(settings)  # (the GST alone, no PST owed: the exempt code, its own G/L line)
    store.set_tax_treatment("QST", EXPENSE_SEPARATE, "")  # kept in an expense account of its own: in the G/L lines
    assert taxes_jde_posts(store) == {"HST"}
    _keyed_jde(store, [("BC", "ZBCGP", "C")], "", on_gl=True)
    assert taxes_jde_posts(store) == frozenset()  # the tax on G/L lines: each on its account
    jde_settings.show(store, False)
    assert taxes_jde_posts(store) == frozenset()  # JD Edwards not in use


def test_before_gl_accounts_are_imported_the_doctors_tax_lines_are_the_data_folders_own_tax_setup(
    tmp_path, monkeypatch, capsys
):
    """B-3606: until GL accounts were imported, the doctor's tax lines told the bundled sample's tax mapping as if it
    were the data folder's: on a laptop's new data folder, whose QST is added to the expense line and whose GST goes
    on the voucher's pay item, "[PASS] tax QST recoverable -> mapped GL account". They are the folder's own Tax setup
    now; with no database yet, they say they are the bundled sample's, as the GL accounts line does."""
    from ap_coder.ops import cli
    from ap_coder.web.core import first_run

    def tax_lines(db):
        cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(db), "doctor"])
        out = capsys.readouterr().out.splitlines()
        return {line.split()[2]: re.split(r"\s{2,}", line, maxsplit=1)[1] for line in out
                if line.startswith("[") and line.split()[1] == "tax"}  # fmt: skip

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    monkeypatch.delenv("AP_REFERENCE_DIR", raising=False)
    db = data / "ap_coder.db"
    sample = tax_lines(db)  # no database yet: the bundled sample's, said so
    assert sample["QST"] == "recoverable -> mapped GL account (bundled sample shown)", sample
    first_run(db, server=False)
    own = tax_lines(db)
    assert own["QST"] == "expense_to_line (added to each expense line's GL)", own
    assert own["GST"] == own["HST"] == ("recoverable on the voucher's pay item: JD Edwards posts it itself, no GL "
                                        "account needed")  # fmt: skip


def test_a_tax_mapping_given_to_the_doctor_is_the_one_its_tax_lines_tell_before_gl_accounts_are_imported(
    tmp_path, monkeypatch, capsys
):
    """B-3614: once the doctor's tax lines told the data folder's own Tax setup before GL accounts are imported
    (B-3606), `doctor --tax-mapping FILE` there told the folder's own in place of the file given, and with no database
    yet said the file's lines were the "bundled sample shown". A mapping given on the command line is the one checked,
    as with GL accounts imported, and is no sample."""
    from ap_coder.ops import cli
    from ap_coder.web.core import first_run

    given = tmp_path / "my_tax_mapping.csv"
    given.write_text("tax_type,treatment,gl_code\nGST,recoverable,2310\nHST,expense_to_line,\n"
                     "QST,expense_separate,2320\n", encoding="utf-8")  # fmt: skip

    def tax_lines(db, *more):
        cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(db), "doctor", *more])
        out = capsys.readouterr().out.splitlines()
        return {line.split()[2]: re.split(r"\s{2,}", line, maxsplit=1)[1] for line in out
                if line.startswith("[") and line.split()[1] == "tax"}  # fmt: skip

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AP_PRIVATE_DIR", str(data))
    monkeypatch.delenv("AP_REFERENCE_DIR", raising=False)
    db = data / "ap_coder.db"
    in_the_line = "expense_to_line (added to each expense line's GL)"
    the_files = {"GST": "recoverable -> mapped GL account", "HST": in_the_line, "PST": in_the_line,
                 "QST": "expense_separate -> mapped GL account", "OTHER": in_the_line}  # fmt: skip
    assert tax_lines(db, "--tax-mapping", str(given)) == the_files  # no database yet: the file's, no sample's
    first_run(db, server=False)  # a new laptop folder: its own QST is added to the expense line, its HST recovered
    assert tax_lines(db, "--tax-mapping", str(given)) == the_files
    assert tax_lines(db)["QST"] == in_the_line  # (with no file given, the folder's own: B-3606)


def test_the_doctor_says_when_a_laptops_jd_edwards_keying_was_never_set_up(tmp_path, monkeypatch, capsys):
    """B-3607: a laptop's data folder whose database a command made first (`jde import`, `process`, `backup now`)
    never got the department's set-up a start makes (the keying sheet, the tax on the voucher's pay item): with JD
    Edwards' files loaded the doctor said only that the GST, HST and QST had no GL account. It says so on a line of
    its own now, with the launcher's question and the To review card that set it up; never on the company server, for
    a demo, or on a folder set up already (its report as before)."""
    from ap_coder.bench import jde_exports
    from ap_coder.core.store import Store
    from ap_coder.ops import chart_cmd, cli
    from ap_coder.ops.doctor import store_checks
    from ap_coder.web.core import ASK_SIMPLE, EVERYTHING, PILOT_SETUP, SCREENS, SIMPLE, first_run

    monkeypatch.delenv("AP_DEMO", raising=False)
    jde_exports.write_all(tmp_path / "jde")

    def folder(name, started=False, loaded=True):
        data = tmp_path / name
        data.mkdir()
        store = first_run(data / "ap_coder.db", server=False) if started else Store(data / "ap_coder.db")
        if loaded:
            chart_cmd.import_files(store, tmp_path / "jde" / jde_exports.CHART_FILE,
                                   tmp_path / "jde" / jde_exports.UNITS_FILE)  # fmt: skip
        return store

    def keying(store, server=False):
        return [c for c in store_checks(store, server) if c.area == "JD Edwards keying"]

    made = folder("made")  # a command made it, then JD Edwards' chart was loaded
    (line,) = keying(made)
    question = ASK_SIMPLE.split("?")[0] + "?"
    assert line.status == "WARN" and "not set up" in line.detail, line
    assert f"answer yes if it asks “{question}”" in line.detail and "“Use the simple screens”" in line.detail, line
    assert "To review" in line.detail
    assert keying(made, server=True) == []  # the company server: an Admin's set-up
    monkeypatch.setenv("AP_DEMO", "1")
    assert keying(made) == []  # a demo
    monkeypatch.delenv("AP_DEMO")
    made.set_setting(SCREENS, EVERYTHING)  # every page chosen: the card and the launcher ask no more
    (line,) = keying(made)
    assert "Settings → About" in line.detail and "Simple" in line.detail and "launcher" not in line.detail, line
    made.set_setting(SCREENS, SIMPLE)
    made.set_setting(PILOT_SETUP, "declined")
    (line,) = keying(made)
    assert "Everything" in line.detail and "then Simple" in line.detail, line
    assert keying(folder("unloaded", loaded=False)) == []  # nothing of JD Edwards: the Excel export's folder
    shown = folder("shown", loaded=False)
    shown.set_setting("show_jde_settings", "1")  # JD Edwards in question (Settings → About), nothing loaded yet
    assert len(keying(shown)) == 1
    started = folder("started", started=True)  # a new laptop folder started once: set up, said as before
    assert keying(started) == []
    monkeypatch.setenv("AP_PRIVATE_DIR", str(tmp_path / "made"))
    cli.main(["--env-file", str(tmp_path / "none.env"), "--db", str(made.path), "doctor"])
    assert "[WARN] JD Edwards keying" in capsys.readouterr().out


def test_an_ais_server_named_by_one_word_is_named_by_its_setting_in_the_jd_edwards_lines(tmp_path, monkeypatch):
    """The JD Edwards API lines name the AIS Server by its host alone ("only jdeais01 is contacted", "jdeais01 can't be
    reached"), and a server on the company network is often named by one word: that word is its address there and
    goes as the setting, while the same word in another line (a model server's "model") stays a word (B-3620)."""
    import json

    from ap_coder.core.config import Settings
    from ap_coder.core.store import Store
    from ap_coder.erp import jde_ais
    from ap_coder.ops.doctor import PASS, WARN, Check, without_addresses

    store = Store(tmp_path / "ap_coder.db")
    store.set_setting(jde_ais.SETTING_KEY, json.dumps({"base_url": "https://jdeais01:9300", "step1": True}))
    monkeypatch.setenv("AP_LLM_BASE_URL", "http://model:1234/v1")
    settings = Settings.from_env(tmp_path / "none.env")
    checks = [Check("JD Edwards API", PASS, "On, step 1 (reading): only jdeais01 is contacted."),
              Check("JD Edwards API test", WARN, "failed 2026-10-02 08:00: JDEAIS01 can't be reached: is the AIS "
                    "Server running"),
              Check("local model", WARN, "no model loaded at model:1234"),
              Check("OCR PP-OCRv5", PASS, "3 model files present")]  # fmt: skip
    said = [c.detail for c in without_addresses(checks, settings, store)]
    assert said == ["On, step 1 (reading): only the AIS Server's address is contacted.",
                    "failed 2026-10-02 08:00: the AIS Server's address can't be reached: is the AIS Server running",
                    "no model loaded at AP_LLM_BASE_URL", "3 model files present"]  # fmt: skip


def test_an_ais_server_named_by_an_ordinary_word_leaves_the_jd_edwards_lines_own_words(tmp_path, monkeypatch):
    """An AIS Server named by an ordinary word (server, ais, jde) is replaced in the JD Edwards API lines, but never
    inside their own words ("is the AIS Server running", "check the AIS address", "python -m ap_coder jde test") nor
    inside the words that replaced it ("the AIS Server's address"), and a three-letter name goes too (B-3634)."""
    import json

    from ap_coder.core.config import Settings
    from ap_coder.core.store import Store
    from ap_coder.erp import jde_ais
    from ap_coder.ops.doctor import PASS, WARN, Check, without_addresses

    monkeypatch.delenv("AP_LLM_BASE_URL", raising=False)
    settings = Settings.from_env(tmp_path / "none.env")
    running = "is the AIS Server running, and is this computer on the company network or VPN?"
    never = "never tested: Settings → JD Edwards E1 → API connection → Test connection (or python -m ap_coder jde test)"
    for at, url in enumerate(["https://server:9300", "https://server", "https://ais:9300", "https://jde:9300"]):
        host = url.split("//")[1].split(":")[0]
        store = Store(tmp_path / f"{at}.db")
        store.set_setting(jde_ais.SETTING_KEY, json.dumps({"base_url": url, "step1": True}))
        checks = [Check("JD Edwards API", PASS, f"On, step 1 (reading): only {host} is contacted."),
                  Check("JD Edwards API test", WARN, f"failed 2026-11-03 10:15: {host} can't be reached "
                        f"(TimeoutError): {running}"),
                  Check("JD Edwards API test", WARN, f"{host} answered with a redirect (302), which AP Coder never "
                        "follows: check the AIS address."),
                  Check("JD Edwards API test", WARN, never)]  # fmt: skip
        said = [c.detail for c in without_addresses(checks, settings, store)]
        assert said == ["On, step 1 (reading): only the AIS Server's address is contacted.",
                        f"failed 2026-11-03 10:15: the AIS Server's address can't be reached (TimeoutError): {running}",
                        "the AIS Server's address answered with a redirect (302), which AP Coder never follows: check "
                        "the AIS address.", never], url  # fmt: skip
