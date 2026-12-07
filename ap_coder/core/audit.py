"""Audit trail: what changed between the AI's suggestion and what was approved, and how to show events.

The store records an event for everything that changes data (processing, approvals with the exact
field changes, rejections, deletions, GL and tax setup changes, forgotten lessons, exports,
restores). This module computes the approval differences and turns events into readable lines.
"""

from __future__ import annotations

import re
from typing import Any

from .keys import mask_account
from .memory import pair_lines

HEADER_LABELS = {
    "vendor_name": "vendor", "invoice_number": "invoice #", "invoice_date": "date", "po_number": "PO #",
    "payment_terms": "terms", "due_date": "due date",
    "currency": "currency",
    "supplier_province": "supplier province", "ship_to_province": "place of supply",
    "gst_hst_registration_number": "GST/HST #", "qst_registration_number": "QST #", "pst_registration_number": "PST #",
    "original_invoice_number": "invoice credited", "remit_bank_account": "bank account", "subtotal": "subtotal",
    "tax_total": "tax total", "grand_total": "total",
    "company": "company",  # which of JD Edwards' companies, with several (D-267, B-2688)
}  # fmt: skip
LINE_LABELS = {
    "predicted_gl_code": "GL", "predicted_cost_center": "cost center", "amount": "amount",
    "description": "description", "taxes_applied": "tax code",
}  # fmt: skip

# action -> (Material icon, tone, label)
ACTIONS = {
    "processed": ("document_scanner", "info", "Processed"),
    "import_run": ("move_to_inbox", "info", "Invoices imported"),
    "email_sorted": ("mark_email_read", "info", "Email sorted"),
    "email_bank_change": ("gpp_maybe", "err", "Bank-detail change (possible fraud)"),
    "email_triage_done": ("done_all", "ok", "Email dealt with"),
    "email_attachment_to_queue": ("move_to_inbox", "info", "Email attachment sent to the queue"),
    "failed": ("error", "err", "Could not be processed"),
    "approved": ("task_alt", "ok", "Approved"),
    "rejected": ("block", "gray", "Rejected"),
    "deleted": ("delete", "gray", "Deleted"),
    "joined": ("call_merge", "info", "Files joined into one voucher"),
    "separated": ("call_split", "info", "Made separate invoices again"),
    "exported": ("ios_share", "violet", "Exported"),
    "hub_export": ("cloud_upload", "violet", "Finance hub run"),  # (one that sent, or failed: B-3624)
    "accounts_imported": ("upload", "info", "Accounts imported"),
    "accounts_edited": ("edit", "info", "Accounts edited"),
    "changed_by_hand": ("edit_note", "info", "Changed by hand"),  # a row of JD Edwards' files loaded (D-221)
    "accounts_deleted": ("delete", "warn", "Accounts deleted"),
    "tax_setup_changed": ("percent", "info", "Tax setup changed"),
    "policy_changed": ("rule", "info", "Coding policy changed"),
    "rules_changed": ("rule_settings", "info", "Coding rules changed"),
    "lessons_forgotten": ("delete_sweep", "warn", "Lessons forgotten"),
    "settings_changed": ("settings", "info", "Settings changed"),
    "backup_made": ("backup", "info", "Backup made"),
    "backup_restored": ("settings_backup_restore", "warn", "Backup restored"),
    "files_moved": ("drive_file_move", "info", "Invoice files moved by the update"),
    "file_found": ("find_in_page", "info", "Invoice file found in its new place"),
    "vendor_updated": ("storefront", "info", "Vendor updated"),
    "vendor_added": ("add_business", "info", "Vendor added"),
    "vendors_deleted": ("delete", "warn", "Vendors deleted"),
    "verified": ("fact_check", "info", "AI reviewer checked it"),
    "verifier_corrected": ("auto_fix_high", "info", "AI reviewer corrected it"),
    "azure_checked": ("fact_check", "info", "Azure check done"),
    "azure_read_again": ("visibility", "info", "Read again with Azure's reading: proposal updated"),
    "azure_check_disagrees": ("gpp_maybe", "warn", "Azure check disagrees"),
    "lesson_explained": ("lightbulb", "info", "Lesson explained"),
    "lesson_one_off": ("event_busy", "info", "One-off: not learned from"),
    "lesson_retired": ("archive", "warn", "Lesson retired"),
    "lesson_restored": ("unarchive", "info", "Lesson restored"),
    "directory_preset_saved": ("bookmark_add", "info", "Directory view saved"),
    "directory_preset_deleted": ("bookmark_remove", "gray", "Directory view deleted"),
    "export_undone": ("undo", "warn", "Export undone"),
    # The JD Edwards API (D-104)
    "jde_api_tested": ("network_check", "info", "JD Edwards connection tested"),
    "jde_synced": ("sync", "info", "Synced from JD Edwards"),
    "jde_api_dry_run": ("fact_check", "info", "JD Edwards dry run"),
    "jde_api_approved": ("send", "info", "Vouchers approved for JD Edwards"),
    "jde_voucher_posted": ("cloud_done", "ok", "Posted to JD Edwards"),
    "jde_voucher_refused": ("cloud_off", "err", "Refused by JD Edwards"),
    "jde_voucher_mismatch": ("gpp_bad", "err", "JD Edwards holds another voucher under this key"),
    "jde_voucher_released": ("lock_open", "warn", "Voucher released after a check in JD Edwards"),
    "jde_file_downloaded": ("download", "info", "JD Edwards file downloaded"),
    "parked": ("pause_circle", "warn", "Parked"),
    "unparked": ("play_circle", "info", "Back in the queue"),
    "sent_to_manager": ("forward_to_inbox", "warn", "Sent to the manager"),
    "manager_confirmed": ("how_to_reg", "ok", "Manager confirmed the coding"),
    "manager_sent_back": ("undo", "warn", "Manager sent it back"),
    "manager_request_withdrawn": ("cancel_schedule_send", "info", "Manager request withdrawn"),
    "cost_center_manager_set": ("manage_accounts", "info", "Cost center manager set"),
    "user_cost_centers_set": ("manage_accounts", "info", "A manager's cost centers set"),
    "note": ("sticky_note_2", "violet", "Note"),
    "final_approved": ("how_to_reg", "ok", "Second approval"),
    "sent_back": ("undo", "warn", "Sent back"),
    "proposal_updated": ("visibility", "info", "Page reader read it: proposal updated"),
    "chat_coded_again": ("visibility", "info", "Chat model asked again: proposal updated"),
    "page_reader_tested": ("fact_check", "info", "Page reader tested"),
    "chat_model_tested": ("fact_check", "info", "Chat model tested"),
    "reopened": ("undo", "warn", "Reopened for correction"),
    "erp_register_imported": ("receipt_long", "info", "ERP invoice register imported"),
    "history_imported": ("history_edu", "info", "History imported"),
    "journal_imported": ("history_edu", "info", "JD Edwards journal loaded"),
    "journal_forgotten": ("delete_sweep", "warn", "JD Edwards journal forgotten"),
    "vendors_imported": ("storefront", "info", "Vendor master imported"),
    "pos_imported": ("shopping_cart", "info", "Purchase orders imported"),
    "receipts_imported": ("inventory", "info", "JD Edwards' receipts loaded"),
    "jde_table_loaded": ("table_view", "info", "JD Edwards' payment terms or tax areas loaded"),
    "po_status": ("shopping_cart", "info", "Purchase order updated"),
    "pos_deleted": ("remove_shopping_cart", "warn", "Purchase orders deleted"),
    "autonomy_on": ("bolt", "ok", "Autonomy turned on"),
    "autonomy_off": ("pan_tool", "gray", "Autonomy turned off"),
    "autonomy_suspended": ("gpp_maybe", "err", "Autonomy suspended"),
    "autonomy_held": ("pan_tool", "warn", "Vendor kept supervised"),
    "layout_reset": ("restart_alt", "warn", "Vendor's layout reset"),
    "autonomy_allowed": ("bolt", "info", "Vendor allowed to go touchless again"),
    "touchless_on": ("bolt", "ok", "Touchless processing turned on"),
    "touchless_off": ("pan_tool", "gray", "Touchless processing turned off"),
    # Server mode's accounts (D-97).
    "login": ("login", "info", "Logged in"),
    "login_failed": ("password", "warn", "Login didn't match"),
    "login_locked": ("lock_clock", "err", "Logins paused"),
    "downloaded": ("download", "info", "Downloaded"),
    "logout": ("logout", "gray", "Logged out"),
    "password_changed": ("key", "info", "Password changed"),
    "password_reset": ("lock_reset", "warn", "Password reset"),
    "user_added": ("person_add", "info", "User added"),
    "role_changed": ("manage_accounts", "warn", "Role changed"),
    "user_deactivated": ("person_off", "warn", "User turned off"),
    "user_activated": ("person", "info", "User turned back on"),
    "address_unlocked": ("lock_open", "info", "Address unpaused"),
    "authenticator_enrolled": ("verified_user", "info", "Authenticator app set up"),  # (D-146)
    "authenticator_reset": ("phonelink_erase", "warn", "Authenticator reset"),
    "sessions_ended": ("logout", "warn", "Signed out everywhere"),  # by an Admin (D-249)
    "role_created": ("badge", "info", "Role made"),  # the roles an Admin makes (D-250)
    "role_edited": ("badge", "warn", "Role changed"),
    "role_deleted": ("badge", "warn", "Role deleted"),
}


def _fmt(value: Any) -> str:
    if value is None or value == "":
        return "(blank)"
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) or "(none)"
    return str(value)


def _tax_signature(doc: dict[str, Any]) -> list[tuple]:
    return sorted(
        (t.get("tax_type"), t.get("province") or "", round(float(t.get("rate") or 0), 6),
         round(float(t.get("taxable_amount") or 0), 2), round(float(t.get("tax_amount") or 0), 2))
        for t in doc.get("tax_lines") or []
    )  # fmt: skip


_ACCOUNTS = ("predicted_gl_code", "predicted_cost_center")


def changed_since(
    prior: list[str] | None, line_number: Any, gl: str, cc: str, cost_centers: bool
) -> list[dict[str, str]]:
    """The changes of a line from ``prior``, its [GL account, cost center] approved before a reopen (the invoice's
    ``meta.reopened_coding``): none when nothing was approved there or nothing changed (B-1299, D-112)."""
    if not prior or prior[0] in ("", "UNASSIGNED"):
        return []
    pairs = [("GL", prior[0], gl)] + ([("cost center", prior[1] or "", cc or "")] if cost_centers else [])
    return [{"what": f"line {line_number} {label}", "before": before, "after": after, "since": "reopened"}
            for label, before, after in pairs if before != after]  # fmt: skip


def diff_coding(ai: dict[str, Any], final: dict[str, Any], cost_centers: bool = True) -> list[dict[str, str]]:
    """Every change a reviewer made: header fields, line fields, added/removed lines, tax lines. An account or cost
    center blank either way is no change, nor is any cost center when no cost center list is in use
    (``cost_centers`` False): the screen shows none to keep (D-86, B-1001)."""
    changes: list[dict[str, str]] = []
    for field, label in HEADER_LABELS.items():
        before, after = ai.get(field), final.get(field)
        if _fmt(before) != _fmt(after):
            if field == "remit_bank_account":  # the audit trail is downloadable: never the whole account
                before, after = (mask_account(v) if v else "" for v in (before, after))
            changes.append({"what": label, "before": _fmt(before), "after": _fmt(after)})
    ai_lines, final_lines = ai.get("line_items") or [], final.get("line_items") or []
    matched = set()
    for original, line in pair_lines(ai_lines, final_lines):
        n = line.get("line_number")
        if original is None:
            changes.append({"what": f"line {n} added", "before": "", "after": _line_summary(line)})
            continue
        matched.add(id(original))
        for field, label in LINE_LABELS.items():
            if field == "predicted_cost_center" and not cost_centers:
                continue
            before, after = original.get(field), line.get(field)
            if field in _ACCOUNTS:  # "UNASSIGNED" is the code's word for a blank (B-464)
                before, after = ("" if v in ("UNASSIGNED", None) else v for v in (before, after))
            if field == "taxes_applied":  # the line's tax code: its taxes, or why it carries none (D-64)
                from ..coding.line_tax import code_label, legacy_basis, tax_code_of

                before = code_label(tax_code_of(original, legacy_basis(ai_lines, ai.get("tax_lines") or [])))
                after = code_label(tax_code_of(line, legacy_basis(final_lines, final.get("tax_lines") or [])))
            if _fmt(before) != _fmt(after):
                changes.append({"what": f"line {n} {label}", "before": _fmt(before), "after": _fmt(after)})
        # A remark a person typed over the one suggested (one that followed its account is no change of theirs).
        if line.get("remark_from") == "person" and _fmt(original.get("remark")) != _fmt(line.get("remark")):
            changes.append({"what": f"line {n} remark", "before": _fmt(original.get("remark")),
                            "after": _fmt(line.get("remark"))})  # fmt: skip
        # A PST exemption inferred when the invoice was read, confirmed by the reviewer (who and when: the approval's
        # own event, B-715).
        from ..coding.line_tax import exemption_to_confirm

        inferred = exemption_to_confirm(original)
        if inferred and "exemption confirmed on review" in str(line.get("reasoning_justification") or ""):
            changes.append({"what": f"line {n} {inferred} exemption", "before": "inferred",
                            "after": "confirmed on review"})  # fmt: skip
    for original in ai_lines:
        if id(original) not in matched:
            changes.append(
                {"what": f"line {original.get('line_number')} removed", "before": _line_summary(original), "after": ""}
            )
    if _tax_signature(ai) != _tax_signature(final):
        changes.append({"what": "sales tax lines", "before": _tax_text(ai), "after": _tax_text(final)})
    return changes


def _line_summary(line: dict[str, Any]) -> str:
    return f"{line.get('description', '')[:40]} · {_fmt(line.get('amount'))} · GL {line.get('predicted_gl_code', '')}"


def _tax_text(doc: dict[str, Any]) -> str:
    return (
        "; ".join(
            f"{t.get('tax_type')} {float(t.get('rate') or 0) * 100:g}% = {float(t.get('tax_amount') or 0):,.2f}"
            for t in doc.get("tax_lines") or []
        )
        or "(none)"
    )


_TABLES = {"gl_accounts": "GL accounts", "cost_centers": "Cost centers", "bank_accounts": "Bank accounts",
           "chart_accounts": "Chart of accounts", "business_units": "Business units"}  # fmt: skip


def _table(d: dict[str, Any]) -> str:
    """The account list an event is about, as the app names it ("GL accounts", not gl_accounts)."""
    table = str(d.get("table", ""))
    return _TABLES.get(table, table)


# A setting's key (the store's, or the .env's) as the Settings pages name it (B-1000).
SETTING_LABELS = {
    "jde_e1": "JD Edwards E1 settings", "show_jde_settings": "Show JD Edwards settings",
    "show_developer_tools": "Show developer tools", "our_province": "Our province",
    "site_provinces": "Our sites' provinces", "approval_limit": "Second approval limit", "fx_rates": "Exchange rates",
    "default_terms_days": "Days to pay when no terms are printed", "why_after": "When to ask why",
    "due_date_from": "Due date and payment terms from",
    "why_surprise": "Ask why after a surprising correction",
    "touchless_limit": "Touchless limit", "touchless_processing": "Touchless processing",
    "export_layout": "Export layout", "verifier": "AI reviewer", "backup_copy_dir": "Backup copy folder",
    "backup_at": "When the daily backup is made",
    "policy_notes": "Policy notes", "reviewer": "Your name", "azure_check": "Azure check",
    "AP_REVIEWER": "Your name", "AP_REVIEW_THRESHOLD": "Review threshold",
    "AP_CONSTRAIN_CODES": "Only accounts from the list", "po_amount_tolerance": "PO amount tolerance",
}  # fmt: skip


def setting_label(key: str) -> str:
    """ "approval_limit" → "Second approval limit"; a key not listed in words ("AP_LM_STUDIO_URL" → "LM studio url")."""
    key = str(key or "")
    if key in SETTING_LABELS:
        return SETTING_LABELS[key]
    words = key.removeprefix("AP_").replace("_", " ").strip().lower()
    return words[:1].upper() + words[1:]


def second_reason(detail: dict[str, Any]) -> str:
    """Why a first approval waits for a second one, in plain words, from what the approval stored
    (``second_reason``, ``Store.second_approval_reason``): "over the approval limit of 15,000.00 CAD", or "no CAD
    exchange rate for USD (Settings → Review), so it needs one whatever its amount"."""
    stored = str(detail.get("second_reason") or "").strip()
    rate = re.match(r"no CAD rate for ([A-Za-z]+)", stored)
    if rate:
        currency = rate.group(1)
        return f"no CAD exchange rate for {currency} is set (Settings → Review), so it needs one whatever its amount"
    return stored or "over the approval limit"


def approved_over(detail: dict[str, Any], severity: str = "error") -> list[dict[str, Any]]:
    """The errors an approval went ahead over ("Approve anyway", D-75), each with its title in plain words, its line
    and the reason typed: [{"code", "title", "line", "reason"}]. ``severity`` "warning": the warnings a second approval
    went ahead over, new since the first (B-2695)."""
    from ..ops.help import help_for

    out = []
    for issue in detail.get("open_issues") or []:
        if issue.get("severity") != severity:
            continue
        code = str(issue.get("code") or "")
        found = help_for(code)
        title = found.title if found else code.replace("_", " ").capitalize()
        line = issue.get("line")
        out.append({"code": code, "title": f"{title} (line {line})" if line else title, "line": line,
                    "reason": str(issue.get("override_reason") or "").strip()})  # fmt: skip
    return out


def describe(event: dict[str, Any]) -> str:
    """One readable sentence for an event (plain text; escape before putting it in HTML)."""
    d = event.get("detail") or {}
    action = event["action"]
    for part in _DESCRIBERS:
        text = part(action, d)
        if text is not None:
            return text
    return ""


def _reading_text(action: str, d: dict[str, Any]) -> str | None:
    """Invoices read, and the mailbox's emails sorted. None for another action."""
    if action == "processed":
        flag = "needs attention" if d.get("requires_review") else "ready"
        conf = d.get("confidence")
        conf_text = f", confidence {conf:.0%}" if isinstance(conf, (int, float)) else ""
        return f"{d.get('file', '')} read and coded{conf_text} ({flag})" + (" · demo" if d.get("demo") else "")
    if action == "failed":
        return f"{d.get('file', '')}: {str(d.get('error', ''))[:160]}"
    if action in ("email_sorted", "email_bank_change"):
        parts = [f'{d.get("label", "")}: "{d.get("subject", "")}"']
        parts += [f"{d[k]} {w}" for k, w in (("to_queue", "to the review queue"), ("statements", "kept as statements"),
                                             ("set_aside", "set aside for a person")) if d.get(k)]  # fmt: skip
        return " · ".join(parts) + (f" ({'; '.join(d.get('reasons') or [])})" if action == "email_bank_change" else "")
    if action == "email_triage_done":
        return f'"{d.get("subject", "")}" ({d.get("kind", "")})'
    if action == "email_attachment_to_queue":
        return f"{d.get('file', '')} moved to the invoices folder to be read"
    if action == "import_run":  # one import of invoices (``record_import_run``)
        files = int(d.get("files") or 0) + int(d.get("skipped") or 0)  # (``files``: those read, B-3623)
        parts = [f"{int(d.get('ok') or 0)} read"]
        parts += [f"{int(d[k])} {w}" for k, w in (("failed", "could not be read"), ("skipped", "already in AP Coder"))
                  if d.get(k)]  # fmt: skip
        where = _IMPORT_FROM.get(str(d.get("source") or ""), "AP Coder")
        return f"{files} file{'' if files == 1 else 's'} from {where}: {', '.join(parts)}"
    if action == "hub_export":  # a finance hub run that sent something, or failed
        if not d.get("ok", True):
            return f"Not sent: {d.get('error') or 'the run failed'}"
        rows, files = int(d.get("rows") or 0), int(d.get("files") or 0)
        how = ", ".join(w for w in (str(d.get("format") or "").upper(), "in full" if d.get("full") else "") if w)
        said = f"{rows:,} row{'' if rows == 1 else 's'} in {files} file{'' if files == 1 else 's'}"
        return f"{said}{f' ({how})' if how else ''} to the finance hub"
    return None


_IMPORT_FROM = {"dashboard": "the dashboard", "process": "the command line", "watch": "the watched folder"}


def _review_text(action: str, d: dict[str, Any]) -> str | None:
    """An invoice approved, rejected, deleted or exported. None for another action."""
    if action == "approved":
        over = approved_over(d)
        prefix = ("Approved over: " + "; ".join(f"{o['title']}" + (f" ({o['reason']})" if o["reason"] else "")
                                                for o in over) + ". ") if over else ""  # fmt: skip
        if d.get("needs_second"):
            prefix += f"Second approval needed: {second_reason(d)}. "
        elif d.get("tax_id_differs"):  # one person on a laptop: nobody else to confirm it (D-219)
            prefix += f"Tax ID differs from the supplier list's ({d['tax_id_differs']}): confirm before paying. "
        return prefix + _approved_text(d)
    if action == "rejected":
        return f"reason: {d.get('reason') or 'none given'}" + (
            f" · vendor's layout {d['layout']}" if d.get("layout") else ""
        )
    if action == "deleted":
        return f"{d.get('vendor') or d.get('file', '')} {d.get('invoice_number') or ''}".strip()
    if action == "joined":
        took = [f"#{n}" for n in d.get("took") or []]
        return (f"{d.get('file', '')}: {', '.join(d.get('files') or [])} joined as "
                f"{JOINED_AS.get(d.get('kind'), 'one voucher')}"
                + (f" · invoice {' and '.join(took)}, read on {'its' if len(took) == 1 else 'their'} own before, "
                   f"{'is' if len(took) == 1 else 'are'} part of it now" if took else ""))  # fmt: skip
    if action == "separated":
        return (f"{d.get('file', '')} ({JOINED_AS.get(d.get('kind'), 'one voucher')}): "
                f"{', '.join(d.get('files') or [])} back in line, each read as an invoice of its own")  # fmt: skip
    if action == "exported":
        return f"in export batch {d.get('batch', '')}"
    if action == "export_undone":
        n = d.get("invoices", 0)
        return f"batch {d.get('batch', '')}: {n} invoice{'' if n == 1 else 's'} back in the ready-to-export list"
    return None


JOINED_AS = {"pages": "the pages of one invoice", "claim": "the receipts of one claim"}  # (``store.joined``'s kinds)
_SET_ASIDE = (("meals", "meals tick", "meals ticks"), ("categories", "category", "categories"),
              ("managers", "manager", "managers"))  # fmt: skip


def _chart_text(d: dict[str, Any]) -> str:
    """An import of the chart of accounts or the business units (D-209), or the two lists worked out again: what
    changed in the table, what joined and left each list, what a person had typed that was set aside or put back."""
    if d.get("unchanged"):  # (a file loaded again, the same as the one loaded: B-2439)
        return f"{_table(d)}: {d.get('rows', 0):,} rows loaded again, the same as before: nothing changed"
    moved = [d.get(what, 0) for what in ("added", "updated", "removed")]
    said = [f"{_table(d)}: {d.get('rows', 0):,} rows ({moved[0]:,} added, {moved[1]:,} changed, {moved[2]:,} removed)"
            if any(moved) else f"{_table(d)}: the GL accounts and cost centers worked out again"]  # fmt: skip
    for table, name in (("gl_accounts", "GL accounts"), ("cost_centers", "cost centers")):
        found = d.get(table) or {}
        words = (("added", "added"), ("updated", "changed"), ("removed", "left the list"))
        parts = [f"{found[what]:,} {word}" for what, word in words if found.get(what)]
        if parts:
            said.append(f"{name}: {', '.join(parts)}")
    for key, verb in (("set_aside", "set aside"), ("brought_back", "put back")):
        kinds = d.get(key) or {}
        parts = [f"{len(kinds[kind])} {one if len(kinds[kind]) == 1 else many}" for kind, one, many in _SET_ASIDE
                 if kinds.get(kind)]  # fmt: skip
        if parts:
            said.append(f"{verb}: {', '.join(parts)}")
    if d.get("by_hand"):
        said.append(f"kept as changed by hand: {', '.join(d['by_hand'][:8])}{' …' if len(d['by_hand']) > 8 else ''}")
    if d.get("anyway"):  # (loaded though it looked cut short, B-2832)
        said.append(f"loaded anyway: {d['anyway']}")
    return "; ".join(said)


# A row of what JD Edwards' files loaded changed by hand (``core/store/by_hand.py``, D-221): its fields in words.
_BY_HAND_FIELDS = {"posting_edit": "posting edit code", "meals": "meals account", "display_name": "name",
                   "expected_gst": "GST/HST number", "notes": "note", "status": "status", "terms": "payment terms",
                   "default_gl": "default GL account"}  # fmt: skip
_BY_HAND_VALUES = {True: "yes", False: "no", "": "(blank)", "on_hold": "on hold", "active": "not on hold"}


def _by_hand_text(d: dict[str, Any]) -> str:
    """A change made by hand: the row and each field before → after; or the suppliers whose changes were put back
    after the supplier list was loaded."""
    table = {"vendors": "Suppliers"}.get(str(d.get("table")), _table(d))
    if "kept" in d:
        names = [str(name) for name in d.get("kept") or []]
        return (f"{table}: {d.get('count', len(names)):,} kept as changed by hand where the file loaded says "
                f"otherwise: {', '.join(names[:8])}{' …' if d.get('count', len(names)) > 8 else ''}")  # fmt: skip

    def shown(field: str, value: Any) -> str:
        if isinstance(value, bool) or value == "" or (field == "status" and d.get("table") == "vendors"):
            return _BY_HAND_VALUES.get(value, str(value))
        return str(value)

    parts = [f"{_BY_HAND_FIELDS.get(field, field.replace('_', ' '))} {shown(field, c.get('from'))} → "
             f"{shown(field, c.get('to'))}" for field, c in (d.get("changes") or {}).items()]  # fmt: skip
    return f"{table} {d.get('row', '')}: {'; '.join(parts)}"


def _setup_text(action: str, d: dict[str, Any]) -> str | None:
    """The lists and settings changed: accounts, tax set-up, lessons, vendors. None for another action."""
    if action == "accounts_imported" and d.get("table") in ("chart_accounts", "business_units"):
        return _chart_text(d)
    if action == "changed_by_hand":
        return _by_hand_text(d)
    if action == "accounts_imported":
        return f"{_table(d)}: {d.get('added', 0)} added, {d.get('updated', 0)} updated" + (
            " (replaced the list)" if d.get("replace_all") else ""
        )
    if action in ("accounts_edited", "accounts_deleted"):
        codes = d.get("codes") or []
        return f"{_table(d)}: {', '.join(codes[:8])}{' …' if len(codes) > 8 else ''}"
    if action == "tax_setup_changed":
        return f"{d.get('tax_type')}: {d.get('treatment')}" + (f" → GL {d['gl_code']}" if d.get("gl_code") else "")
    if action == "lessons_forgotten":
        n = d.get("count", 0)
        return f"{n} lesson{'' if n == 1 else 's'}"
    if action == "settings_changed":
        rename = d.get("reviewer") or {}
        renamed = f" (reviewer name {rename.get('from')} → {rename.get('to')})" if rename else ""
        changes = "".join(f" ({setting_label(key)} {c.get('from') or '(none)'} → {c.get('to') or '(none)'})"
                          for key, c in (d.get("changes") or {}).items())  # fmt: skip
        return ", ".join(setting_label(k) for k in d.get("keys") or []) + renamed + changes
    if action == "vendor_updated":
        parts = []
        if "status" in d:
            parts.append("put on hold" if d["status"] == "on_hold" else "made active")
        if "expected_gst" in d:
            parts.append(f"expected GST/HST # {d['expected_gst'] or '(cleared)'}")
        if "notes" in d:
            parts.append("notes changed")
        return f"{d.get('vendor', '')}: {', '.join(parts)}"
    if action == "vendor_added":
        numbers = [f"{w} {d[k]}" for k, w in (("gst", "GST/HST #"), ("qst", "QST #"), ("pst", "PST #")) if d.get(k)]
        return f"{d.get('vendor', '')} added from the review screen" + (f" ({', '.join(numbers)})" if numbers else "")
    if action == "vendors_deleted":
        names = [str(n) for n in d.get("vendors") or []]
        return f"{', '.join(names[:8])}{' …' if len(names) > 8 else ''}" or "(none)"
    return None


def _check_text(action: str, d: dict[str, Any]) -> str | None:
    """The AI reviewer's and the Azure check's results, lessons explained, saved views. None for another action."""
    if action == "verified":
        rounds = f" in {d['rounds']} round(s)" if d.get("rounds") else ""
        return f"{d.get('status') or 'done'}{rounds}" + (
            f"; disputed: {', '.join(d['fields'])}" if d.get("fields") else ""
        )
    if action == "azure_checked":
        differ = d.get("differ") or []
        return f"{d.get('agreed', 0)} of {d.get('compared', 0)} field(s) agree" + (
            f"; differ: {', '.join(differ)}" if differ else ""
        )
    if action == "azure_check_disagrees":
        return "differ: " + (", ".join(d.get("fields") or []) or "(none)")
    if action == "lesson_explained":
        return f"why: {d.get('reason') or ''}"
    if action == "lesson_one_off":
        said = f"line {d.get('line', '?')}: {d.get('now') or '?'}, not {d.get('was') or '?'}"
        return said + (f" ({d['reason']})" if d.get("reason") else "")
    if action in ("lesson_retired", "lesson_restored"):
        return f"lesson {d.get('lesson', '?')}" + (" no longer used" if action == "lesson_retired" else " used again")
    if action in ("directory_preset_saved", "directory_preset_deleted"):
        return f'view "{d.get("name", "")}"'
    return None


def _queue_text(action: str, d: dict[str, Any]) -> str | None:
    """An invoice parked, sent to a manager and answered, a note, a second approval, sent back; None for another
    action."""
    if action == "parked":
        follow = f" · follow up {d['follow_up']}" if d.get("follow_up") else ""
        return f"waiting for: {d.get('reason') or 'no reason given'}{follow}"
    if action == "unparked":
        return "returned to the review queue"
    if action == "sent_to_manager":
        centers = ", ".join(d.get("cost_centers") or []) or "no cost center"
        return f"to {d.get('manager') or '?'} to confirm the cost allocation ({centers})"
    if action in ("manager_confirmed", "manager_sent_back"):
        how = " by email, recorded by AP" if d.get("via") == "email" else ""
        what = "confirmed the coding" if action == "manager_confirmed" else f"sent it back: {d.get('note') or ''}"
        return f"{d.get('manager') or '?'} {what}{how}"
    if action == "manager_request_withdrawn":
        return "brought back before the manager answered"
    if action == "user_cost_centers_set":
        return f"{d.get('username') or '?'} answers for {d.get('cost_centers') or 'no cost center'}"
    if action == "cost_center_manager_set":
        return f"{d.get('manager') or '?'} for {', '.join(d.get('cost_centers') or [])}"
    if action == "note":
        return str(d.get("text") or "")
    if action == "final_approved":  # the stored reason (B-1024); the warnings new since the first, approved anyway
        said = f"approved after {d.get('first_approver') or '?'} ({second_reason(d)})"
        over = approved_over(d, "warning")
        if over:
            many = "a warning" if len(over) == 1 else f"{len(over)} warnings"
            said += (f" · approved anyway over {many} new since the first approval "
                     f"({', '.join(o['title'] for o in over)}): “{over[0]['reason']}”")  # fmt: skip
        return said
    if action in ("sent_back", "reopened"):
        layout = f" · vendor's layout {d['layout']}" if d.get("layout") else ""  # what it taught, taken back (D-71)
        if "rejected" in d:  # a rejected invoice back in the queue: the rejection undone
            return f"rejection undone, back to the review queue · rejected for: {d['rejected'] or 'no reason given'}"
        return f"back to the review queue · reason: {d.get('reason') or 'none given'}{layout}"
    return None


def _import_text(action: str, d: dict[str, Any]) -> str | None:
    """The ERP's register, past coding, vendors and POs imported. None for another action."""
    if action == "erp_register_imported":
        return (
            "cleared" if d.get("cleared") else f"{d.get('rows', 0)} row(s) read; {d.get('total', 0)} invoice(s) known"
        )
    if action == "history_imported":
        return f"{d.get('added', 0)} past line(s) taught" + (f", {d['skipped']} skipped" if d.get("skipped") else "")
    if action == "journal_imported":
        return (f"{d.get('file', '')}: {d.get('vouchers', 0)} voucher(s), {d.get('coding_lines', 0)} coding line(s), "
                f"G/L dates {d.get('first_date', '')} to {d.get('last_date', '')}"
                + (f"; {d['already']} already there from another file" if d.get("already") else ""))  # fmt: skip
    if action == "journal_forgotten":
        return f"{', '.join(d.get('files') or [])}: {d.get('vouchers', 0)} voucher(s) removed"
    if action == "vendors_imported":
        return f"{d.get('added', 0)} vendor(s) added, {d.get('updated', 0)} updated"
    if action == "pos_imported":
        return f"{d.get('orders', 0)} PO(s), {d.get('lines', 0)} line(s): {d.get('added', 0)} new, " + (
            f"{d.get('updated', 0)} updated" + (" (replaced the list)" if d.get("replace_all") else "")
        )
    if action == "receipts_imported":
        return f"{d.get('rows', 0)} receipt row(s): {d.get('added', 0)} new, {d.get('updated', 0)} updated" + (
            " (replaced the receipts)" if d.get("replace") else ""
        )
    if action == "po_status":
        return f"{d.get('po', '')} {'closed' if d.get('status') == 'closed' else 'reopened'}"
    if action == "jde_table_loaded":
        return f"{str(d.get('table', '')).replace('_', ' ')}: {d.get('rows', 0)} row(s)"
    if action == "pos_deleted":
        pos = d.get("pos") or []
        return f"{', '.join(pos[:8])}{' …' if len(pos) > 8 else ''}"
    return None


def _learning_text(action: str, d: dict[str, Any]) -> str | None:
    """Touchless and a vendor's layout and autonomy; invoice files moved or found. None for another action."""
    if action in ("touchless_on", "touchless_off"):
        limit = d.get("limit")
        return (
            f"for every vendor; largest invoice without a person {float(limit):,.2f}" if limit else "for every vendor"
        )
    if action == "layout_reset":
        return f"{d.get('vendor') or d.get('key') or ''}: read as a new vendor until approvals teach its layout again"
    if action in ("autonomy_on", "autonomy_off", "autonomy_suspended", "autonomy_held", "autonomy_allowed"):
        text = str(d.get("supplier") or d.get("key") or "")
        if action == "autonomy_on" and d.get("audit_rate") is not None:
            text += f": touchless, {float(d['audit_rate']):.0%} audited"
        return text + (f" · {d['reason']}" if d.get("reason") else "")
    if action == "files_moved":
        copied = f"; {d['copied']} copied into the data folder" if d.get("copied") else ""
        left = f"; {len(d['not_moved'])} could not be copied (the old folder is kept)" if d.get("not_moved") else ""
        return f"{d.get('invoices', 0)} invoice(s) of {d.get('from', '?')} now point to the new place{copied}{left}"
    if action == "file_found":
        return f"{d.get('from', '?')} → {d.get('to', '?')}"
    return None


def _account_text(action: str, d: dict[str, Any]) -> str | None:
    """Server mode's accounts: logins, passwords, roles (D-97). None for another action."""
    if action in _ACCOUNT_WORDS:
        from .store.users import CODE_WHY, ROLE_LABELS, SETUP_CODE_WHY

        def role(key: Any) -> str:
            return ROLE_LABELS.get(str(key or ""), str(key or "?"))

        by = {"address": "30 tries that didn't match from one address",
              "account": "10 tries that didn't match for this username from anywhere within an hour"}.get(
            str(d.get("by")), "5 tries that didn't match for this username from one address")  # fmt: skip
        if action == "login_locked" and d.get("by") == "account":  # (D-109) a few minutes at first, from anywhere
            return f"{by} ({d.get('username') or 'an unknown account'}): logging in paused from new addresses"
        if action.startswith("role_") and action != "role_changed":  # a role made, changed or deleted (D-250)
            return _role_text(action, d)
        roles = {
            "role": d.get("role_name") or role(d.get("role")),
            "was": d.get("from_name") or role(d.get("from")),
            "now": d.get("to_name") or role(d.get("to")),
        }  # (a role made here: its name then, D-250)
        if d.get("account") == "unknown":  # the text typed is not kept (D-101)
            words = _ACCOUNT_WORDS["login_failed_unknown" if action == "login_failed" else action]
            return words.format(user="an unknown account", name="", by=by, address="?", **roles)
        if action == "login_failed" and d.get("why") == CODE_WHY:  # the second step (D-146)
            return f"a login as {d.get('username') or '?'}: the authenticator code didn't match"
        if action == "login_failed" and d.get("why") == SETUP_CODE_WHY:  # the server's first sign-in (D-243)
            return "the first sign-in: the setup code didn't match"
        if action == "address_unlocked" and d.get("username"):  # a username's pause there (B-1208)
            return f"logins as {d['username']} from {d.get('unpaused') or 'this server'} are no longer paused"
        return _ACCOUNT_WORDS[action].format(user=d.get("username") or "?", name=d.get("name") or "", by=by,
                                             address=d.get("unpaused") or "?", **roles)  # fmt: skip
    return None


def _jde_text(action: str, d: dict[str, Any]) -> str | None:
    """The JD Edwards API: tests, syncs, batches and vouchers. None for another action."""
    if action == "jde_api_tested":
        return "connected" if d.get("ok") else f"not connected ({d.get('kind') or 'error'})"
    if action == "jde_synced":
        parts = [f"{part.replace('_', ' ')}: {r.get('added', 0)} added, {r.get('changed', 0)} changed"
                 for part, r in d.items() if isinstance(r, dict)]  # fmt: skip
        failed = f"; not synced: {', '.join(d['errors'])}" if d.get("errors") else ""
        return ("; ".join(parts) or "nothing read") + failed
    if action in ("jde_api_dry_run", "jde_api_approved"):
        n = d.get("vouchers")
        return f"batch {d.get('batch', '')}" + (f": {n} voucher{'' if n == 1 else 's'}" if n is not None else "") + (
            " (checked here only: JD Edwards not reached)" if d.get("jde") is False else "") + (
            f" · its file was downloaded, not loaded: {d['not_loaded']}" if d.get("not_loaded") else "")  # fmt: skip
    if action == "jde_file_downloaded":
        return f"batch {d.get('batch', '')}"
    if action == "jde_voucher_mismatch":
        return f"batch {d.get('batch', '')}: JD Edwards' voucher {d.get('document', '')} is not this invoice"
    if action == "jde_voucher_released":
        return f"batch {d.get('batch', '')}: taken as not sent · {d.get('note', '')}"
    if action in ("jde_voucher_posted", "jde_voucher_refused"):
        voucher = f": voucher {d['voucher']}" if d.get("voucher") else ""
        return f"batch {d.get('batch', '')}{voucher}"
    return None


def _file_text(action: str, d: dict[str, Any]) -> str | None:
    """A download on the server, a backup made or restored. None for another action."""
    if action == "downloaded":  # on the server (D-109)
        return f"{d.get('file', '?')} ({d.get('path', '')})"
    if action in ("backup_made", "backup_restored"):
        return "".join([str(d.get("file", "")), *(f" · {d[k]}" for k in ("files", "note") if d.get(k))])
    return None


_DESCRIBERS = (
    _reading_text,
    _review_text,
    _setup_text,
    _check_text,
    _queue_text,
    _import_text,
    _learning_text,
    _account_text,
    _jde_text,
    _file_text,
)


_ACCOUNT_WORDS = {  # server mode's accounts (D-97): who, in plain words
    "login": "{user} logged in",
    "login_failed": "a login as {user} didn't match",
    "login_failed_unknown": "a login to an unknown account didn't match",
    "login_locked": "{by} ({user}): logging in paused there for 15 minutes",
    "logout": "{user} logged out",
    "password_changed": "{user} chose a new password (logged out everywhere else)",
    "password_reset": "{user} got a temporary password, to change at the next login (logged out everywhere)",
    "user_added": "{user} ({name}) can log in as {role}",
    "role_changed": "{user}: {was} → {now}",
    "user_deactivated": "{user} can no longer log in",
    "user_activated": "{user} can log in again",
    "address_unlocked": "logins from {address} are no longer paused",
    "authenticator_enrolled": "{user} set up their authenticator app: a code from it at every login",
    "authenticator_reset": "{user} sets their authenticator app up again at the next login (logged out everywhere)",
    "sessions_ended": "{user} was signed out on every computer and browser",
    "role_created": "",
    "role_edited": "",
    "role_deleted": "",
}


def _role_text(action: str, d: dict[str, Any]) -> str:
    """A role an Admin made, changed or deleted (D-250), with what it may do or what changed, in words."""
    from .permissions import PERMISSIONS

    def said(keys: Any) -> str:
        return ", ".join(PERMISSIONS[k][0] for k in keys or () if k in PERMISSIONS) or "nothing"

    name = d.get("name") or "?"
    if action == "role_created":
        return f"{name}: {said(d.get('permissions'))}"
    if action == "role_deleted":
        return f"{name} deleted"
    parts = [f"renamed from {d['was']}"] if d.get("was") else []
    parts += [f"may now: {said(d['added'])}"] if d.get("added") else []
    parts += [f"no longer: {said(d['removed'])}"] if d.get("removed") else []
    return f"{name}: {'; '.join(parts) or 'unchanged'}"


def _approved_text(d: dict[str, Any]) -> str:
    changes = d.get("changes") or []
    if not changes:
        bulk = " (bulk approval)" if d.get("bulk") else ""
        coded, lines = int(d.get("coded") or 0), int(d.get("lines") or 0)
        if coded:  # accounts the AI only guessed, kept: the reviewer's coding, not the AI's suggestion (B-475)
            rest = ", the others as the AI suggested" if coded < lines else ""
            return f"{lines} line(s): {coded} coded by the reviewer (the AI only guessed){rest}{bulk}"
        return f"{lines} line(s), all as the AI suggested{bulk}"

    def plain(value: Any) -> Any:  # the code's word for a blank account is not the reviewer's (B-464)
        return "blank" if value in ("UNASSIGNED", "", None) else value

    shown = "; ".join(f"{c['what']}: {plain(c['before'])} → {plain(c['after'])}" for c in changes[:4])
    more = f" (+{len(changes) - 4} more)" if len(changes) > 4 else ""
    return f"{len(changes)} change(s): {shown}{more}"
