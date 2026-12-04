"""Audit trail: every change to data is recorded with who did it, and approvals record exactly what changed."""

import copy

from ap_coder.core.audit import describe, diff_coding
from ap_coder.core.store import Store


def test_approval_records_every_reviewer_change(tmp_path, ground_truth):
    store = Store(tmp_path / "ap.db")
    invoice_id = store.add_invoice(tmp_path / "x.pdf", ground_truth, {"requires_review": True})
    final = copy.deepcopy(ground_truth)
    final["vendor_name"] = "Northwind IT Solutions Incorporated"
    final["line_items"][1]["predicted_gl_code"] = "6010"
    final["line_items"].append({**final["line_items"][0], "line_number": 6, "description": "Eco fee", "amount": 5.0})
    store.approve_invoice(invoice_id, final, "jane")
    approved = store.events(invoice_id, actions=["approved"])[0]
    assert approved["actor"] == "jane"
    whats = [c["what"] for c in approved["detail"]["changes"]]
    assert whats == ["vendor", "line 2 GL", "line 6 added"]
    assert "line 2 GL: 1500 → 6010" in describe(approved)
    assert [e["action"] for e in store.events(invoice_id)] == ["approved", "processed"]


def test_approval_records_the_company_a_person_picked_or_changed(tmp_path, ground_truth):
    """B-2688: with several JD Edwards companies (D-267), the company a person picked on the review screen for an
    invoice nothing decided, or changed from the one AP Coder decided, was not among the approval's changes: the audit
    trail never said under which company's books someone put the bill, nor who changed it."""
    store = Store(tmp_path / "ap.db")
    invoice_id = store.add_invoice(tmp_path / "x.pdf", {**ground_truth, "company": "00310"}, {"requires_review": True})
    store.approve_invoice(invoice_id, {**copy.deepcopy(ground_truth), "company": "00220"}, "jane")
    approved = store.events(invoice_id, actions=["approved"])[0]
    assert {"what": "company", "before": "00310", "after": "00220"} in approved["detail"]["changes"]
    assert "company: 00310 → 00220" in describe(approved)


def test_rejections_deletions_and_setup_changes_are_logged(tmp_path, ground_truth):
    store = Store(tmp_path / "ap.db")
    a = store.add_invoice(tmp_path / "a.pdf", ground_truth, {})
    b = store.add_invoice(tmp_path / "b.pdf", None, None, error="boom")
    store.reject_invoice(a, "jane", "not ours")
    store.delete_invoice(b, actor="sam")
    store.import_accounts("gl_accounts", [{"c": "6000", "d": "Office"}], "c", "d", actor="jane")
    store.save_accounts("gl_accounts", [{"code": "6000", "description": "Office supplies", "category": ""}],
                        actor="jane")  # fmt: skip
    store.set_tax_treatment("HST", "recoverable", "2310", actor="jane")
    store.set_tax_treatment("HST", "recoverable", "2310", actor="jane")  # no change, no event
    store.set_setting("policy_notes", "- Laptops to 6010", actor="jane")
    actions = [e["action"] for e in reversed(store.events())]
    assert actions == ["processed", "failed", "rejected", "deleted", "accounts_imported", "accounts_edited",
                       "tax_setup_changed", "policy_changed"]  # fmt: skip
    deleted = store.events(b, actions=["deleted"])[0]
    assert deleted["actor"] == "sam" and deleted["detail"]["file"] == "b.pdf"
    assert describe(store.events(a, actions=["rejected"])[0]) == "reason: not ours"


def test_diff_spots_removed_lines_and_tax_changes(ground_truth):
    final = copy.deepcopy(ground_truth)
    del final["line_items"][4]
    final["tax_lines"][0]["tax_amount"] = 2000.0
    whats = [c["what"] for c in diff_coding(ground_truth, final)]
    assert "line 5 removed" in whats and "sales tax lines" in whats
    assert diff_coding(ground_truth, copy.deepcopy(ground_truth)) == []


def _logged_actions() -> set[str]:
    """Every event action the code logs, read from the source: the literal (or a module's constant, wherever it is
    defined, or the values of a local ``action``) given to ``_log`` / ``log_event``, and the update script's own
    insert. Any constant counts, not only one named ``..._ACTION``: ``import_run`` and ``hub_export`` were missed
    (B-3567)."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    paths = [*(root / "ap_coder").rglob("*.py"), root / "scripts" / "upgrade.py"]
    constants: dict[str, str] = {}  # NAME = "value", and NAME, OTHER = "value", "other", at the top of a module
    for path in paths:
        text = path.read_text(encoding="utf-8")
        constants |= dict(re.findall(r'^([A-Z][A-Z0-9_]*) = "(\w+)"', text, re.M))
        for names, values in re.findall(r'^([A-Z][A-Z0-9_]*(?:, [A-Z][A-Z0-9_]*)+) = ("\w+"(?:, "\w+")+)$', text, re.M):
            if names.count(",") == values.count(","):
                constants |= dict(zip(names.split(", "), re.findall(r'"(\w+)"', values), strict=True))
    found: set[str] = set()
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for arg in re.findall(r"(?:\b_log\(conn,|\blog_event\()\s*([^,()]+)", text):
            found |= set(re.findall(r'"(\w+)"', arg))
            found |= {constants[n] for n in re.findall(r"\b[A-Z][A-Z0-9_]*\b", arg) if n in constants}
            if arg.strip() == "action":
                found |= set(re.findall(r'\baction = "(\w+)"', text))
                for values in re.findall(r"\baction = \{([^}]*)\}", text):
                    found |= set(re.findall(r'"(\w+)"', values))
        found |= set(re.findall(r'\("(\w+)", UPDATE_ACTOR', text))
    return found


def test_every_logged_action_has_a_label_and_a_description():
    from ap_coder.core.audit import ACTIONS

    logged = _logged_actions()
    assert {"vendor_added", "lesson_retired", "lesson_restored", "autonomy_held", "autonomy_on", "email_sorted",
            "files_moved", "vendors_deleted"} <= logged  # fmt: skip
    assert sorted(logged - set(ACTIONS)) == []
    from ap_coder.web.pages.activity import GROUPS  # and every one can be found by the Activity page's filters

    assert sorted(set(ACTIONS) - {a for actions in GROUPS.values() for a in actions}) == []
    details = {
        "vendor_added": {"vendor": "Acme", "gst": "123456789RT0001"}, "verified": {"status": "agreed", "rounds": 2},
        "azure_checked": {"compared": 5, "agreed": 4, "differ": ["total"]},
        "azure_check_disagrees": {"fields": ["total", "date"]}, "lesson_explained": {"reason": "Rent is 6200"},
        "lesson_retired": {"lesson": 3}, "lesson_restored": {"lesson": 3}, "directory_preset_saved": {"name": "Q3"},
        "directory_preset_deleted": {"name": "Q3"}, "vendors_deleted": {"vendors": ["acme"]},
    }  # fmt: skip
    for action, detail in details.items():
        assert describe({"action": action, "detail": detail}), action


def test_no_events_asked_for_gives_none(tmp_path):
    """B-1676: ``find_events(limit=0)`` asked SQLite for a batch of none and then read the last of no rows
    (IndexError); with a search (``matches``) it gave one event. None asked for is none given."""
    store = Store(tmp_path / "ap.db")
    for n in range(3):
        store.log_event("settings_changed", actor=f"ann{n}")
    assert list(store.find_events(limit=0)) == []
    assert list(store.find_events(limit=0, matches=lambda e: True)) == []
    assert [e["actor"] for e in store.find_events(limit=2)] == ["ann2", "ann1"]


def test_an_import_of_invoices_counts_the_files_already_in_ap_coder_among_its_files_on_the_activity_page(tmp_path):
    """An import's ``files`` are the files read (the finance hub's ``items``), those already in AP Coder apart: a
    second import of the same three files, one of them damaged, showed "1 file from the command line: 0 read, 1 could
    not be read, 2 already in AP Coder", which does not add up. The files said are all of them (B-3623)."""
    from ap_coder.core.store import Store
    from ap_coder.web.pages.activity import timeline_items

    store = Store(tmp_path / "ap_coder.db")
    store.record_import_run("process", files=1, ok=0, failed=1, skipped=2, actor="Pat Tester")
    (imported,) = timeline_items(store.events(actions=["import_run"]))
    assert imported["text"] == "3 files from the command line: 0 read, 1 could not be read, 2 already in AP Coder"


def test_a_finance_hub_run_that_sent_nothing_is_never_titled_sent_on_the_activity_page(tmp_path):
    """A finance hub run that failed showed "Finance hub feed sent" over "Not sent: Choose the folder ..." on the
    Activity page: one label for every run. The label is now true of a run that sent and of one that did not
    (B-3624)."""
    from ap_coder.core.store import Store
    from ap_coder.web.pages.activity import timeline_items

    store = Store(tmp_path / "ap_coder.db")
    store.log_event("hub_export", actor="AP Coder", detail={"mode": "folder", "rows": 0, "files": 0, "ok": False,
                                                            "error": "the folder can't be written to"})  # fmt: skip
    (failed,) = timeline_items(store.events(actions=["hub_export"]))
    assert failed["text"].startswith("Not sent") and "sent" not in failed["title"].lower(), failed


def test_an_import_of_invoices_and_a_finance_hub_run_show_a_label_and_a_sentence_on_the_activity_page(tmp_path):
    """They showed as their raw names, "import_run" and "hub_export", with a grey circle and no sentence (B-3567)."""
    from ap_coder.core.store import Store
    from ap_coder.web.pages.activity import timeline_items

    store = Store(tmp_path / "ap_coder.db")
    store.record_import_run("dashboard", files=5, ok=4, failed=1, skipped=1, seconds=8.25, actor="Pat Tester")
    store.log_event("hub_export", actor="AP Coder", detail={"mode": "folder", "format": "csv", "full": False,
                                                            "rows": 1234, "files": 3, "ok": True})  # fmt: skip
    store.log_event("hub_export", actor="AP Coder", detail={"mode": "folder", "rows": 0, "files": 0, "ok": False,
                                                            "error": "the folder can't be written to"})  # fmt: skip
    failed, sent, imported = timeline_items(store.events(actions=["import_run", "hub_export"]))
    assert imported["title"] == "Invoices imported" and imported["icon"] != "circle"
    assert imported["text"] == "6 files from the dashboard: 4 read, 1 could not be read, 1 already in AP Coder"
    assert sent["title"] == "Finance hub run" and sent["text"] == "1,234 rows in 3 files (CSV) to the finance hub"
    assert failed["text"] == "Not sent: the folder can't be written to"
