"""Settings → Reading: whether LM Studio runs (with Check again), OvisOCR2's self-test, the AI reviewer, and folded
under "For IT" how AP Coder reads every invoice, the same way each time, and how each reader is doing (B-506).

Nothing to choose here. Every invoice goes through the same readers (``ap_coder.ai.reading``); the tab shows each one's
state, the page reader's (OvisOCR2 in LM Studio) self-test (run again from here, its progress polled from
``GET /settings/reading/self-test``), its queue and record, the models LM Studio has (with Load) and a checklist for a
new computer. The Azure Document Intelligence check is a card of its own (``partials/azure_check.html``, built in
``pages/azure.py``); the Azure connection itself shows only in a developer build that may use the internet
(``AP_ALLOW_INTERNET=1``).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import functools
import json
import os
from pathlib import Path
from typing import Any

from fastapi import Form, Request
from fastapi.responses import JSONResponse

from ap_coder.ai import page_reader, page_worker, reading
from ap_coder.core import ui
from ap_coder.core.config import Settings, forget_resolved
from ap_coder.core.envfile import HIDDEN, clean_url, hidden_character, read_env
from ap_coder.core.store import Store
from ap_coder.ops.help import SERVER_LM_STUDIO
from ap_coder.ops.offline import internet_allowed
from ap_coder.web.core import (
    done,
    get_settings,
    get_store,
    jobs,
    local_url,
    message,
    page_router,
    reading_status_or_none,
    reference_or_none,
    refuse,
    reviewer,
    server_mode,
)
from ap_coder.web.jobs import Job
from ap_coder.web.pages import BY_KEY

router = page_router()  # each plain handler: one connection a request

URL = "/settings/reading"

# The same steps for every invoice, nothing to configure: (in bold, the rest).
HOW_IT_READS: tuple[tuple[str, str], ...] = (
    ("The page's own words.", " A digital PDF's text layer is read as it is; a scan or a photo is read by OCR on this "
     "computer, with two engines."),
    ("OvisOCR2 reads every page too,", " digital PDFs included, as a second reader that works on its own. It runs in "
     "LM Studio on this computer, in the background, and is trusted only after its self-test."),
    ("The rule reader, the supplier's template and the business checks", " (totals, tax, GST/HST number, vendor "
     "master, purchase order, duplicates, bank account) compare what the readers found. A field they agree on is "
     "verified; one they read differently is marked Check."),
    ("A person decides", " whenever a reader or a check is unsure. No invoice is approved without a person before "
     "OvisOCR2 has read it."),
)  # fmt: skip


def how_it_reads(server: bool = False) -> tuple[tuple[str, str], ...]:
    """``HOW_IT_READS``; on the company server, where all of it runs on the server (D-102)."""
    if not server:
        return HOW_IT_READS
    return tuple((bold, rest.replace("on this computer", "on the server")) for bold, rest in HOW_IT_READS)


READER_PILL = {
    "ok": ("Working", "ok", "check_circle"),
    "warn": ("Needs a look", "warn", "warning"),
    "testing": ("Testing itself", "info", "hourglass_top"),
    "waiting": ("Waiting for LM Studio", "info", "hourglass_empty"),  # not started yet: nothing is broken
    "off": ("Not working", "err", "error"),
    "optional": ("Not set up (optional)", "gray", "do_not_disturb_on"),  # nothing wrong: an optional part left out
}
SELF_TEST_PILL = {
    "passed": ("Self-test passed", "ok", "verified"),
    "failed": ("Self-test failed: not trusted", "err", "error"),
    "running": ("Self-test running", "info", "hourglass_top"),
    "pending": ("Self-test not run yet", "gray", "pending"),
    "no model": ("No self-test: OvisOCR2 isn't in LM Studio", "gray", "block"),
}
TEST_POLL_SECONDS = 5  # the page looks up the self-test's progress this often while it runs
FIRST_WAIT = "about 10–20 minutes on a laptop without a graphics card"  # before this computer has read a page
MODEL_FILES = (("ATH-MaaS_OvisOCR2-Q8_0.gguf", "813 MB"), ("mmproj-ATH-MaaS_OvisOCR2-f16.gguf", "205 MB"))
DI_MODELS = {
    "prebuilt-layout": "prebuilt-layout · text and tables (recommended)",
    "prebuilt-invoice": "prebuilt-invoice · also invoice fields, used as cross-checks",
}
DOCTOR_JOB = "settings-doctor"
SERVERS_KEY = "model_servers_checked"  # each model server's last check (D-180), as JSON: {"when", "checks": [...]}
BACKUPS = (("chat_backup", "AP_LLM_BACKUP_URL", "The chat model's backup server"),
           ("pages_backup", "AP_PAGE_READER_BACKUP_URL", "The page reader's backup server"))  # fmt: skip
KIND_LABELS = {"chat": "Chat model", "pages": "Page reader (OvisOCR2)"}


# --- What the tab shows ---------------------------------------------------------------------------------------------


def reader_rows(status: Any, server: bool = False) -> list[dict[str, str]]:
    """The readers of ``reading_status``: name, state pill (label, tone, icon), plain-English detail (``server``: as
    the company server is, where they all run)."""
    rows = []
    for line in status.readers:
        label, tone, icon = READER_PILL.get(line.state, ("Unknown", "gray", "help"))
        detail = line.detail.replace("on this computer", "on the server") if server else line.detail
        rows.append({"name": line.name, "label": label, "tone": tone, "icon": icon, "detail": detail})
    return rows


def ocr_note(status: Any, server: bool = False) -> dict[str, str] | None:
    """The OCR reader's state and detail when it needs a look or is off, said above the For IT fold where a person
    sees it (the readers table stays folded, B-506); None when OCR works."""
    row = next((r for r in reader_rows(status, server) if r["name"] == reading.OCR), None)
    if row is None or row["tone"] not in ("warn", "err"):
        return None
    return {"label": row["label"], "detail": row["detail"]}


def self_test_pill(status: Any, lm_studio_running: bool = True) -> tuple[str, str, str]:
    label, tone, icon = SELF_TEST_PILL.get(status.self_test, (status.self_test or "Unknown", "gray", "help"))
    if status.self_test == "no model" and not lm_studio_running:
        label = "No self-test: LM Studio isn't running"  # whether OvisOCR2 is in it can't be known yet
        if getattr(status, "refused", ""):
            label = "No self-test: LM Studio's address isn't contacted"
    return label, tone, icon


def queue_text(status: Any) -> tuple[str, str]:
    """(in bold, the rest): the invoices waiting for OvisOCR2 and how long they take, or that nothing waits (and
    the approved or rejected invoices it still reads to check itself, which nobody waits for: B-653)."""
    if not status.queue:
        closed = getattr(status, "queue_closed", 0) or 0
        if closed:
            still = ui.plural(closed, "approved or rejected invoice")
            return "", (f"No invoice to review waits for OvisOCR2. It still has {still} to read, to check its "
                        "reading against what AP approved: nothing waits for you.")  # fmt: skip
        return "", "Nothing waiting for OvisOCR2."
    eta = f" · {page_reader.duration(status.eta_minutes * 60)} to read them" if status.eta_minutes else ""
    return f"{ui.plural(status.queue, 'invoice')} waiting", f" for OvisOCR2{eta}."


def figures_text(status: Any) -> str:
    """On digital PDFs: how often OvisOCR2 read a figure as the PDF's own text has it ("" before it has read one)."""
    if status.figures_agree is None or not status.figures_count:
        return ""
    return (
        f"On digital PDFs, OvisOCR2 read {status.figures_agree:.0%} of figures the same as the PDF's own text "
        f"({status.figures_count:,} figures). The text layer is exact, so this is OvisOCR2's own accuracy."
    )


def test_detail(test: dict[str, Any]) -> str:
    right, total = test.get("fields_right", 0), test.get("fields_total", 0)
    minutes = (test.get("seconds") or 0) / 60
    when = (test.get("when") or "")[:16].replace("T", " ")
    return f"Read {right} of {total} fields right in {minutes:.1f} min · {when}"


def test_rows(test: dict[str, Any]) -> list[dict[str, Any]]:
    def text(value: object) -> str:
        return "" if value is None else str(value)

    return [
        {"field": text(r.get("field", "")), "expected": text(r.get("expected")), "read": text(r.get("read")),
         "match": bool(r.get("match"))}
        for r in test.get("rows") or []
    ]  # fmt: skip


@functools.cache
def test_page_count() -> int:
    """The pages of the test invoice the page reader reads (both pages of the sample: the totals are on the second)."""
    try:
        return max(1, page_reader._page_count(page_reader.TEST_SAMPLE.read_bytes(), True))
    except Exception:  # noqa: BLE001 - the sample missing or unreadable: the test itself says so
        return 2


def test_wait(settings: Settings, model: str) -> str:
    """How long the self-test should take on this computer ("about 3 minutes"), or what a laptop takes before this
    computer has read a page."""
    try:
        estimate = page_reader.page_seconds_estimate(settings, model=model)
    except Exception:  # noqa: BLE001 - no timings yet
        estimate = None
    if not estimate:
        return FIRST_WAIT
    return page_reader.duration(estimate * test_page_count())


test_wait.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def lm_studio_running(settings: Settings) -> bool:
    """LM Studio's server answers (cached briefly). False when it cannot be asked."""
    try:
        status = page_reader.reader_status(settings)
    except Exception:  # noqa: BLE001 - a status that can't be read is shown as not running
        return False
    return bool(status.reachable and status.lm_studio)


def chat_model(settings: Settings) -> tuple[bool, str]:
    """(ready, label) of the optional chat model that suggests GL accounts."""
    from ap_coder.ai.local_llm import provider_status

    try:
        status = provider_status(settings)
    except Exception:  # noqa: BLE001 - shown as not loaded
        return False, ""
    return status.ready, status.label if status.ready else ""


def setup_steps(
    status: Any, running: bool, chat: tuple[bool, str], *, server: bool = False
) -> list[tuple[str, str, str]]:
    """(state, step, detail) for a new computer, in order: "ok" when done, "todo" when it is next, "opt" optional.
    ``server``: the company server, where LM Studio runs on the server itself (D-102)."""
    found = bool(status.page_reader_model)
    if found:
        have = f"found: {status.page_reader_model}"
    elif not running:
        have = "start LM Studio first to check"
    else:
        have = "copy its two files into LM Studio's models folder (below)"
    test = {
        "passed": ("ok", "passed: OvisOCR2 is trusted"),
        "running": ("wait", "running now, by itself: you can use AP Coder meanwhile"),
        "pending": ("wait", "starts by itself in a moment"),
        "failed": ("bad", "failed: OvisOCR2 isn't trusted until it passes (Run the self-test again)"),
    }.get(status.self_test, ("todo", "runs by itself once OvisOCR2 is found"))
    ready, label = chat
    refused = getattr(status, "refused", "")  # its address isn't contacted: what to set, not "start it"
    return [
        ("ok" if running else "todo", "LM Studio is running",
         "its server answers" if running else refused.rstrip(".") if refused else SERVER_LM_STUDIO if server
         else "start LM Studio, then its server (Developer tab, Start server)"),
        ("ok" if found else "todo", "OvisOCR2 is in LM Studio", have),
        (test[0], "Self-test passed (automatic)", test[1]),
        ("ok" if ready else "opt", "Chat model for GL suggestions (optional)",
         label or "without one, lines are coded from what AP approved before"),
    ]  # fmt: skip


def models_folder() -> Path:
    """Where LM Studio keeps its models (its default: .lmstudio/models in the user's folder)."""
    return Path.home() / ".lmstudio" / "models"


def model_rows(settings: Settings) -> list[dict[str, Any]] | None:
    """Every model LM Studio has, as the table shows it; None when LM Studio isn't answering."""
    try:
        rows = page_reader.lm_studio_models(settings)
    except Exception:  # noqa: BLE001 - shown as not answering
        return None
    if rows is None:
        return None
    return [
        {
            "model": r["model"],
            "loaded": (f"yes, {r['context']:,} tokens" if r.get("context") else "yes") if r.get("loaded") else "no",
            "is_loaded": bool(r.get("loaded")),
            "reads": "document reader" if r.get("document_reader") else ("can see" if r.get("vision") else "no"),
            "document_reader": bool(r.get("document_reader")),
            "embedding": bool(r.get("embedding")),
            "used_for": r.get("used_for") or ("not used (an embedding model)" if r.get("embedding") else "—"),
        }
        for r in rows
    ]


def testing_snapshot(store: Store) -> dict[str, Any]:
    """The self-test under way on this computer, for the page's polling: {state: running | idle, ...}."""
    testing = page_worker.test_under_way(store)
    if not testing:
        return {"state": "idle"}
    return {
        "state": "running",
        "model": str(testing.get("model") or ""),
        "started": str(testing.get("started") or "")[11:16],
        "done": int(testing.get("done") or 0),
        "pages": int(testing.get("pages") or 0),
    }


def page_reader_context(settings: Settings, store: Store, status: Any, server: bool = False) -> dict[str, Any]:
    from ap_coder.ai.local_llm import LM_STUDIO_STEPS

    running = lm_studio_running(settings)
    chat = chat_model(settings)
    model = status.page_reader_model
    testing = testing_snapshot(store)
    test = page_worker.saved_test(store, model) if model else None
    same, seen = page_worker.figure_totals(store).get("scans", (0, 0))
    skipped = page_worker.skipped_totals(store)
    try:
        vlm = {row["reader"]: row for row in store.reader_scorecard()}.get("vlm")
    except Exception:  # noqa: BLE001 - the scorecard is a bonus line
        vlm = None
    return {
        "running": running,
        "refused": getattr(status, "refused", ""),  # its address isn't contacted: why, and what to set
        "model": model,
        "self_test": self_test_pill(status, running),
        "self_test_detail": status.self_test_detail,
        "testing": testing,
        "can_test": bool(model) and testing["state"] != "running" and status.self_test != "running",
        "tested": test is not None,  # the button says "again" only once there is a result
        "wait": test_wait(settings, model) if model else FIRST_WAIT,
        "test": test,
        "test_detail": test_detail(test) if test else "",
        "test_rows": test_rows(test) if test else [],
        "copy_folder": str(models_folder() / "bartowski" / "ATH-MaaS_OvisOCR2-GGUF"),
        "model_files": MODEL_FILES,
        "lm_studio_steps": LM_STUDIO_STEPS,
        "queue": queue_text(status),
        "figures": figures_text(status),
        "scans": (
            f"On scans and photos, OvisOCR2 and OCR read {same:,} of {seen:,} figures the same ({same / seen:.0%}); "
            "where they differ on a field, the field is marked Check."
            if seen
            else ""
        ),
        "skipped": (
            f"Left out as clean digital PDFs (their own text read in full by the rule reader, on the server): "
            f"{ui.plural(skipped['invoices'], 'invoice')}, {ui.plural(skipped['pages'], 'page')} OvisOCR2 did not "
            f"have to read. {settings.page_reader.skip_sample:.0%} of such invoices are read all the same, to keep "
            "its accuracy measured."
            if skipped["invoices"]
            else ""
        ),
        "scorecard": (
            f"Against what AP approved, OvisOCR2 agreed on {vlm['agreed']} of {vlm['fields']} fields "
            f"({vlm['rate']:.1%}), on {ui.plural(vlm.get('invoices', 0), 'invoice')}. "
            f"{BY_KEY['learning'].title} → Readers compares every reader."
            if vlm and vlm.get("fields")
            else ""
        ),
        "steps": setup_steps(status, running, chat, server=server),
        "chat": chat[1].split(" · ")[-1] if chat[0] else "",
    }


def _set_by_service(var: str, env: dict[str, str]) -> bool:
    """Whether ``var`` was given by the server's own settings (server.json), which win over the .env (D-180)."""
    given = (os.environ.get(var) or "").strip()
    return bool(given) and given != (env.get(var) or "").strip()


def servers_context(settings: Settings, store: Store) -> dict[str, Any]:
    """The model servers and their backups (D-180): the backup addresses' form, and with a backup each server's
    state (its models as last listed, how it answered the last Check again) and where its breaker sends the calls."""
    from ap_coder.ai import local_llm
    from ap_coder.web.pages.settings import env_path

    env = read_env(env_path())
    fields = []
    for name, var, label in BACKUPS:
        locked = _set_by_service(var, env)
        value = (os.environ.get(var) if locked else env.get(var)) or ""
        fields.append({"name": name, "label": label, "value": value.strip(), "locked": locked})
    breakers = {"chat": local_llm.chat_failover(settings.llm), "pages": page_reader.reader_failover(settings)}
    rows: list[dict[str, Any]] = []
    if any(breakers.values()):
        checked = store.get_json(SERVERS_KEY, {}) or {}
        asked = {(c.get("kind"), c.get("base_url")): c for c in checked.get("checks") or [] if isinstance(c, dict)}
        try:
            found = page_reader.server_checks(settings, ask=False)
        except Exception:  # noqa: BLE001 - shown as not checked
            found = []
        for check in found:
            if breakers.get(check.kind) is None:
                continue
            last = asked.get((check.kind, check.base_url)) or {}
            rows.append({"server": f"{KIND_LABELS.get(check.kind, check.kind)}, {check.role}",
                         "address": check.base_url, "in_use": check.in_use, "listed": check.detail,
                         "reachable": check.answered, "asked": last.get("detail") or "",
                         "answered": last.get("answered")})  # fmt: skip
    shared = breakers["chat"] is breakers["pages"]  # (one machine with both models and one backup: one breaker)
    notes = [page_reader.failover_text(b) for b in ([breakers["chat"]] if shared else breakers.values()) if b]
    return {"fields": fields, "rows": rows, "notes": notes, "checked": str((store.get_json(SERVERS_KEY, {}) or {})
            .get("when") or "") if rows else "", "untrusted": page_worker.chat_untrusted(settings, store)}  # fmt: skip


def check_servers(settings: Settings, store: Store) -> None:
    """Each model server and its backup asked a one-word question (``page_reader.server_checks``), kept for the page
    to show (``SERVERS_KEY``). Nothing without a backup."""
    from ap_coder.ai import local_llm

    if local_llm.chat_failover(settings.llm) is None and page_reader.reader_failover(settings) is None:
        return
    checks = [dataclasses.asdict(c) for c in page_reader.server_checks(settings, use_cache=False)]
    when = dt.datetime.now().isoformat(timespec="seconds")[11:19]
    store.set_setting(SERVERS_KEY, json.dumps({"when": when, "checks": checks}))


def secret_hint(value: str) -> str:
    return f"set (ending …{value[-4:]})" if len(value) > 8 else ("set" if value else "not set: signs in with az login")


def azure_context(settings: Settings, request: Request) -> dict[str, Any]:
    """The Azure connection (developer build only): values in use, keys only as a hint, the last test's result."""
    from ap_coder.web.pages.settings import env_path

    env = read_env(env_path())
    env.setdefault("AZURE_OPENAI_DEPLOYMENT", settings.openai.deployment or "")
    env.setdefault("AZURE_OPENAI_API_VERSION", settings.openai.api_version or "")
    env.setdefault("AZURE_DOCUMENT_INTELLIGENCE_MODEL", settings.document_intelligence.model_id or "")
    current = env.get("AZURE_DOCUMENT_INTELLIGENCE_MODEL") or "prebuilt-layout"
    models = dict(DI_MODELS) if current in DI_MODELS else {current: current, **DI_MODELS}
    return {
        "env": env,
        "env_file": str(env_path()),
        "di_models": models,
        "di_model": current,
        "di_key_hint": secret_hint(env.get("AZURE_DOCUMENT_INTELLIGENCE_KEY", "")),
        "aoai_key_hint": secret_hint(env.get("AZURE_OPENAI_API_KEY", "")),
        "doctor": jobs(request).get(DOCTOR_JOB).snapshot(),
    }


def azure_check_on(store: Any) -> bool:
    try:
        from ap_coder.ai import azure_check

        return azure_check.load_settings(store).enabled
    except Exception:  # noqa: BLE001 - its state can't be read: the card says so where it is shown
        return False


def reading_context(request: Request) -> dict[str, Any]:
    """Everything the Reading tab shows. Never raises over LM Studio: a status that can't be worked out is said."""
    settings, store = get_settings(request), get_store(request)
    status = reading_status_or_none(settings, store)
    context: dict[str, Any] = {
        "how_it_reads": how_it_reads(server_mode(request)),
        "status": status,
        "readers": reader_rows(status, server_mode(request)) if status is not None else [],
        "ocr_note": ocr_note(status, server_mode(request)) if status is not None else None,
        "models": model_rows(settings),
        "poll_seconds": TEST_POLL_SECONDS,
        "developer": internet_allowed(),
        # Azure Document Intelligence's card, for the Admin (Settings is theirs), in the offline build too: the
        # company's own resource is the one named cloud exception, off until they switch it on (D-245). The
        # developers' own cloud card stays where the internet is allowed (``developer``, B-516).
        "show_azure_check": True,
    }
    if status is not None:
        context["reader"] = page_reader_context(settings, store, status, server_mode(request))
    try:
        context["servers"] = servers_context(settings, store)
    except Exception:  # noqa: BLE001 - the backup servers' card is left out, never the page
        context["servers"] = None
    from ap_coder.ai import verifier

    context["ai_reviewer"] = verifier.load_settings(store)
    context["reviewer_paused"] = verifier.pause_notice(verifier.paused(store))
    context["reviewer_limits"] = {"rounds": verifier.MAX_ROUNDS, "minutes": verifier.MAX_MINUTES}
    if context["developer"]:
        context["azure"] = azure_context(settings, request)
    return context


# --- Actions --------------------------------------------------------------------------------------------------------


@router.post("/settings/reading/reviewer")
def save_reviewer(request: Request, on: str = Form(""), rounds: str = Form("3"), minutes: str = Form("5"),
                  scope: str = Form(""), resume: str = Form(""), thinking: str = Form("")) -> JSONResponse:  # fmt: skip
    """The AI reviewer: on or off, which invoices, how many rounds and how long an invoice at most, and whether it
    thinks first ("on", "off"; none: as it is). ``resume`` (its
    Try again, saving nothing) or any save lets it go on after it paused itself (``verifier.resume``)."""
    from ap_coder.ai import verifier

    if resume:
        back = ui.plural(verifier.resume(get_store(request)), "invoice")
        return done(request, URL + "#reviewer", f"The {verifier.NAME} goes on: {back} back in line.")
    try:
        n, m = int(float(rounds)), float(minutes)
    except (TypeError, ValueError, OverflowError):
        return refuse("Rounds and minutes must be numbers.")
    if not 1 <= n <= verifier.MAX_ROUNDS or not 0.5 <= m <= verifier.MAX_MINUTES:
        return refuse(f"Rounds from 1 to {verifier.MAX_ROUNDS}, minutes from 0.5 to {verifier.MAX_MINUTES:g}.")
    store = get_store(request)
    before = verifier.load_settings(store)
    after = verifier.save_settings(store, on=on in ("1", "on", "true"), rounds=n, minutes=m, actor=reviewer(),
                                   scope=scope or None, thinking={"on": True, "off": False}.get(thinking))  # fmt: skip
    changed = before != after
    if changed:
        store.log_event("settings_changed", actor=reviewer(), detail={"keys": ["verifier"]})
    said = "Saved." if changed else "Nothing changed."
    if verifier.paused(store):
        said += f" The {verifier.NAME} goes on: {ui.plural(verifier.resume(store), 'invoice')} back in line."
    else:
        verifier.resume(store)  # (its count of reviews in a row with no answer starts over)
    return done(request, URL + "#reviewer", said)


@router.post("/settings/reading/check")
def check_again(request: Request, back: str = Form(URL)) -> JSONResponse:
    """Ask LM Studio and the readers afresh (the page normally uses a short-lived cache); back to ``back`` (the
    welcome page's and Import invoices' checklist), a page of this dashboard, else Settings → Reading."""
    from ap_coder.ai.local_llm import forget_status
    from ap_coder.web.pages.help import forget_setup_report

    page_reader.forget_status()
    page_reader.forget_reader_failures()  # memory freed: a model that failed to load is tried again
    forget_status()
    forget_setup_report()  # Report a problem's setup report says what is true now
    forget_resolved()  # a server's name that resolved to nothing is looked up again (kept 10 s: B-3050)
    status = reading_status_or_none(get_settings(request), get_store(request), use_cache=False)
    try:
        check_servers(get_settings(request), get_store(request))  # each model server and its backup (D-180)
    except Exception:  # noqa: BLE001 - the servers' card says "not checked" then
        pass
    if status is not None and not status.lm_studio and getattr(status, "refused", ""):
        said, tone = f"Checked again just now: {status.refused}", "warn"
    elif status is not None and not status.lm_studio:
        said, tone = "Checked again just now: LM Studio still isn't running.", "warn"
    else:
        said, tone = "Checked again just now.", "info"
    return done(request, local_url(back, URL), said, tone=tone)


@router.post("/settings/reading/servers")
def save_servers(request: Request, chat_backup: str = Form(""), pages_backup: str = Form("")) -> JSONResponse:
    """The backup model servers (D-180), into the .env: on the company network only (the offline rule's checks, as
    the main address has them), never the main server itself. One the server's own settings (server.json) give is
    left as it is."""
    from ap_coder.ai import local_llm
    from ap_coder.core.config import backup_url
    from ap_coder.web.pages.settings import env_path, save_env, saved_line

    settings, env = get_settings(request), read_env(env_path())
    mains = {"AP_LLM_BACKUP_URL": settings.llm.base_url, "AP_PAGE_READER_BACKUP_URL": page_reader.reader_servers(
        settings)[0]}  # fmt: skip
    given = {"chat_backup": chat_backup, "pages_backup": pages_backup}
    updates = {}
    for name, var, label in BACKUPS:
        if hidden_character(given[name]):  # (a NUL in the .env stopped every page and every start)
            return refuse(f"{label}: {HIDDEN}.")
        if _set_by_service(var, env):
            continue
        url = backup_url(given[name])
        if url:
            refused = local_llm.refused_address(url)
            if refused:
                return refuse(f"{label}: {refused}.")
            if url.rstrip("/") == mains[var].rstrip("/"):
                return refuse(f"{label}: {url} is the main server itself. A backup is another computer.")
        updates[var] = url
    changed = save_env(get_store(request), updates)
    if changed:
        page_reader.forget_status()
    return done(request, URL + "#backup", saved_line(changed))


@router.post("/settings/reading/self-test")
def run_self_test(request: Request) -> JSONResponse:
    """Run the page reader's self-test again, in the background (``page_worker.start_test``)."""
    settings, store = get_settings(request), get_store(request)
    status = reading_status_or_none(settings, store)
    model = getattr(status, "page_reader_model", "") if status is not None else ""
    if not model:
        return refuse("OvisOCR2 isn't in LM Studio, so there is nothing to test. Press Check again once it is.")
    wait = test_wait(settings, model)
    if not page_worker.start_test(settings, store, model):
        return message("A self-test is already running: one at a time.", "info")
    return done(request, URL, f"Self-test of {model} started in the background ({wait}).")


@router.get("/settings/reading/self-test")
def self_test_status(request: Request) -> JSONResponse:
    """How far the self-test under way got (the Reading tab polls this while it runs)."""
    return JSONResponse(testing_snapshot(get_store(request)), headers={"Cache-Control": "no-store"})


@router.post("/settings/reading/load-model")
def load_model(request: Request, model: str = Form("")) -> JSONResponse:
    """Have LM Studio load ``model`` (``page_reader.load_model``: OvisOCR2 with the context a page needs)."""
    model = model.strip()
    if not model:
        return refuse("Choose a model to load.")
    page_reader.forget_reader_failures()  # asked now, not after the half hour a failure is kept
    problem = page_reader.load_model(get_settings(request), model)
    if problem:
        return refuse(problem)
    page_reader.forget_status()
    return done(request, URL, f"{model} is loaded.")


# --- Developer build: the Azure connection ----------------------------------------------------------------------------


@router.post("/settings/reading/azure")
def save_azure(
    request: Request,
    di_endpoint: str = Form(""),
    aoai_endpoint: str = Form(""),
    di_key: str = Form(""),
    aoai_key: str = Form(""),
    di_model: str = Form("prebuilt-layout"),
    deployment: str = Form(""),
    model_name: str = Form(""),
    api_version: str = Form(""),
    clear_keys: str = Form(""),
) -> JSONResponse:
    from ap_coder.web.pages.settings import save_env, saved_line

    if not internet_allowed():
        return refuse("Cloud services are only in a developer build that may use the internet.", status=403)
    updates = {
        "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT": clean_url(di_endpoint),
        "AZURE_OPENAI_ENDPOINT": clean_url(aoai_endpoint),
        "AZURE_DOCUMENT_INTELLIGENCE_MODEL": di_model.strip() or "prebuilt-layout",
        "AZURE_OPENAI_DEPLOYMENT": deployment.strip(),
        "AZURE_OPENAI_MODEL_NAME": model_name.strip(),
        "AZURE_OPENAI_API_VERSION": api_version.strip(),
    }
    if clear_keys:
        updates |= {"AZURE_DOCUMENT_INTELLIGENCE_KEY": "", "AZURE_OPENAI_API_KEY": ""}
    else:
        if di_key.strip():
            updates["AZURE_DOCUMENT_INTELLIGENCE_KEY"] = di_key.strip()
        if aoai_key.strip():
            updates["AZURE_OPENAI_API_KEY"] = aoai_key.strip()
    try:
        changed = save_env(get_store(request), updates)
    except ValueError as exc:  # an invisible control character pasted with a value
        return refuse(str(exc))
    return done(request, URL + "#azure", saved_line(changed))


@router.post("/settings/reading/azure-test")
def test_azure(request: Request) -> JSONResponse:
    """Send one tiny made-up invoice to each Azure service and check the rest (``doctor.run_checks``), as a job."""
    from ap_coder.ops.doctor import FAIL, PASS, WARN, run_checks, taxes_jde_posts

    if not internet_allowed():
        return refuse("Cloud services are only in a developer build that may use the internet.", status=403)
    settings, store = get_settings(request), get_store(request)

    def reference() -> Any:
        found = reference_or_none(store)
        if found is None:
            raise ValueError("no GL accounts imported yet (GL accounts & tax page)")
        return found

    def work(job: Job) -> dict[str, Any]:
        job.step(0, 1, "Talking to Azure… (up to a minute)")
        checks = run_checks(settings, reference, online=True, erp_posts=taxes_jde_posts(store))  # as the doctor
        order = {FAIL: 0, WARN: 1, PASS: 2}
        tone = {PASS: "ok", WARN: "warn", FAIL: "err"}
        return {
            "when": dt.datetime.now().strftime("%H:%M"),
            "fails": sum(c.status == FAIL for c in checks),
            "warns": sum(c.status == WARN for c in checks),
            "checks": [
                {"status": c.status, "tone": tone.get(c.status, "gray"), "area": c.area, "detail": c.detail}
                for c in sorted(checks, key=lambda c: order.get(c.status, 3))
            ],
        }

    if not jobs(request).get(DOCTOR_JOB).start(work, total=1):
        return message("The test is already running.", "info")
    return JSONResponse({"ok": True, "job": DOCTOR_JOB, "status": f"/jobs/{DOCTOR_JOB}"})
