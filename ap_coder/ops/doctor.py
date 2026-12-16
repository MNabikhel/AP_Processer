"""Environment and data readiness checks (``python -m ap_coder doctor``).

The printed report is designed to be pasted into a support chat: it reports
whether settings are present but never their values (no keys, no endpoint
URLs), and summarises reference data by counts and column names only.
"""

from __future__ import annotations

import importlib.metadata
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..ai import local_llm
from ..ai.extraction import ExtractionResult, build_credential
from ..ai.inference import CodingError, InvoiceCoder, ModelProfile
from ..ai.local_llm import check_server, resolve_provider
from ..coding.tax import TAX_TYPES
from ..core.config import NOT_FOUND, NOT_HERE, Settings, _on_this_network, left_out
from ..core.reference_data import ReferenceData
from ..core.schema import line_gl_codes, plan_code_enums
from ..core.tax_setup import TaxSetup
from .offline import internet_allowed

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"

# A tiny synthetic invoice used for the online Azure OpenAI dry run.
_DRY_RUN_INVOICE = """\
Doctor Test Supplies Ltd
INVOICE  No: DR-0001   Date: 2026-01-15   Currency: USD
<table><tr><th>#</th><th>Description</th><th>Qty</th><th>Unit</th><th>Amount</th></tr>
<tr><td>1</td><td>A4 copier paper, 5 reams</td><td>1</td><td>10.00</td><td>10.00</td></tr></table>
Subtotal 10.00  Tax 0.00  Total 10.00
"""


@dataclass
class Check:
    area: str
    status: str
    detail: str


def _version(pkg: str) -> str | None:
    try:
        return importlib.metadata.version(pkg)
    except importlib.metadata.PackageNotFoundError:
        return None


def _secrets(settings: Settings) -> list[str]:
    """Keys, endpoints, endpoint hostnames and resource names: none of these may appear in the report."""
    values: list[str] = []
    for endpoint in (settings.openai.endpoint, settings.document_intelligence.endpoint):
        if endpoint:
            values.append(endpoint.rstrip("/"))
            host = urlparse(endpoint if "//" in endpoint else f"https://{endpoint}").hostname or ""
            if host:
                values += [host, host.split(".")[0]]
    values += [k for k in (settings.openai.api_key, settings.document_intelligence.api_key) if k]
    if settings.llm.api_key and settings.llm.api_key != "lm-studio":
        values.append(settings.llm.api_key)
    # Longest first so a hostname is removed before its own resource-name prefix.
    return sorted({v for v in values if len(v) >= 4}, key=len, reverse=True)


def _scrub(message: str, settings: Settings) -> str:
    import re

    for secret in _secrets(settings):
        message = re.sub(re.escape(secret), "<redacted>", message, flags=re.IGNORECASE)
    message = " ".join(message.split())
    return message[:400]


# Packages every install needs, with what stops working without one (shown in the fix).
_PACKAGES = {
    "openai": "",  # the client for LM Studio's local server (Azure's packages are an optional extra, not checked)
    "pydantic": "",
    "openpyxl": "",
    "pymupdf": " (PDFs can't be read)",
    "pillow": " (photos and scanned images can't be read)",  # intake turns each picture into a PDF with it
    "fastapi": " (the dashboard can't start)",
    "uvicorn": " (the dashboard can't start)",
    "jinja2": " (the dashboard can't start)",
    "python-multipart": " (invoices can't be uploaded on the dashboard)",
    "pandas": " (the dashboard can't start)",
    "python-dotenv": " (settings can't be read)",
}
# Offline: packages come from the bundle's wheelhouse, never from the internet (pip install -e . needs PyPI).
_INSTALL_FIX = "run APProcessor.bat (Mac: APProcessor.command); it installs from the offline bundle"


def ap_coder_build() -> str:
    """``0.3.0, build 3dacb6f, 2026-10-21 20:14``: which AP Coder this is (every 0.2.0 looked the same before)."""
    from .. import __version__
    from ..core import paths

    label = paths.build_label(paths.install_identity(paths.PROJECT_DIR))
    return f"{__version__}, {label}" if label else __version__


def _python_check(version: tuple[int, ...]) -> tuple[str, str, str]:
    """3.11 or newer, as pyproject's requires-python, the launcher and the docs say (no upper bound; CI tests 3.11 to
    3.14)."""
    shown = ".".join(str(n) for n in version[:3])
    if tuple(version[:2]) >= (3, 11):
        return "python", PASS, f"{shown} (3.11 or newer)"
    return "python", FAIL, f"{shown} (need 3.11 or newer: run APProcessor, which makes .venv with a newer Python)"


def run_checks(
    settings: Settings,
    load_reference: Callable[[], ReferenceData],
    online: bool = False,
    llm_checks: bool = True,
    bundled: bool = False,
    erp_posts: frozenset[str] = frozenset(),
    tax: TaxSetup | None = None,
) -> list[Check]:
    """Every check, in order. ``llm_checks=False`` leaves out the two that ask LM Studio (the chat model and the page
    reader): the launcher's summary has its own lines for them, from one question to LM Studio. ``bundled``: the
    reference data is the sample bundled in data/, nothing imported yet (said on its lines, B-1194). ``erp_posts``:
    the recovered taxes JD Edwards posts itself from the pay item (``taxes_jde_posts``): they need no GL account.
    ``tax``: the Tax setup the tax lines tell instead of the bundled sample's (``bundled``): the data folder's own, or
    a mapping given on the command line; with none, those lines say they are the sample's."""
    checks: list[Check] = []

    def add(area: str, status: str, detail: str) -> None:
        checks.append(Check(area, status, detail))

    # --- Runtime -------------------------------------------------------------
    _runtime_checks(add)
    # --- Offline readiness (OCR models, data folder, local-only dashboard) ----------------------------
    _offline_checks(add)
    # --- Configuration ----------------------------------------------------------
    provider = _configuration_checks(settings, add, llm_checks)
    # --- Reference data -----------------------------------------------------------
    reference = _reference_checks(settings, load_reference, add, bundled, erp_posts, tax)

    # --- Live connectivity ------------------------------------------------------------
    if not online:
        add("DI connectivity", SKIP, "run with --online to test")
        add("AOAI connectivity", SKIP, "run with --online to test")
        if provider == "local":
            add("local dry run", SKIP, "run with --online to ask the local model for two lines' accounts")
        return checks
    _live_checks(settings, provider, reference, add)
    return checks


def _runtime_checks(add: Callable[[str, str, str], None]) -> None:
    """This build of AP Coder, the Python and the packages it needs."""
    add("AP Coder", PASS, ap_coder_build())
    add(*_python_check(sys.version_info))
    for pkg in _PACKAGES:
        v = _version(pkg)
        add(f"package {pkg}", PASS if v else FAIL, v or f"not installed{_PACKAGES[pkg]}: {_INSTALL_FIX}")
    v = _version("azure-ai-documentintelligence")  # optional: only a developer's extract (the reader needs none)
    add("package azure-ai-documentintelligence", PASS if v else SKIP,
        v or "not installed (optional: Azure Document Intelligence, when switched on, needs no package)")  # fmt: skip
    v = _version("pillow-heif")  # the ocr extra: without it an iPhone photo is refused, every other picture is read
    add(
        "package pillow-heif",
        PASS if v else WARN,
        v or f"not installed (iPhone photos, HEIC, can't be read): {_INSTALL_FIX}",
    )


def _offline_checks(add: Callable[[str, str, str], None]) -> None:
    """The OCR models, the data folder and what the dashboard listens on (the company server's own setup)."""
    from ..core.paths import private_dir
    from .offline import offline_checks
    from .service import doctor_checks, is_server_here

    # The company server (D-97): what it listens on and its own setup, not a laptop's "this computer only".
    server = is_server_here(private_dir())
    for area, status, detail in offline_checks():
        if not (server and area == "dashboard network"):
            add(area, status, detail)
    if server:
        from .health import server_rows

        for area, status, detail in [*doctor_checks(private_dir()), *server_rows(private_dir())]:
            add(area, status, detail)
    from ..core.paths import default_db_path, env_path
    from .safety import doctor_checks as place_checks

    # The data folder on a network share (the server: FAIL, a laptop: WARN), and the server's database (D-188).
    for area, status, detail in place_checks(private_dir(), env_path("AP_DB_PATH") or default_db_path(), server):
        add(area, status, detail)


def _configuration_checks(settings: Settings, add: Callable[[str, str, str], None], llm_checks: bool) -> str:
    """Azure (off in the offline build), the AI model and the engine's settings; the model's provider."""
    di, oai, eng = settings.document_intelligence, settings.openai, settings.engine
    for said in left_out():  # a .env value no setting can hold, left out so AP Coder starts
        add("settings file", WARN, said)
    if di.endpoint and internet_allowed():
        add("DI endpoint", PASS, "set")
        add("DI auth", PASS, "API key" if di.api_key else "Entra ID (DefaultAzureCredential)")
        add("DI model", PASS, di.model_id)
    elif di.endpoint:  # the offline build: set in the .env, but never used
        add("DI endpoint", SKIP, "set, but not used: the internet isn't allowed, so invoices are read on this computer")
    else:  # optional: without it every invoice is read on this computer
        add("DI endpoint", SKIP, "not set: invoices are read on this computer (PDF text, local OCR for scans)")
    provider = resolve_provider(settings)
    add("AI model", PASS, _provider_detail(provider))
    if provider != "azure":
        add("AOAI endpoint", SKIP, "not used (the offline build codes invoices on this computer)")
    else:
        add("AOAI endpoint", PASS, "set")
        add("AOAI auth", PASS, "API key" if oai.api_key else "Entra ID (DefaultAzureCredential)")
        api_ok = oai.api_version >= "2024-08-01"
        add("AOAI api version", PASS if api_ok else FAIL, f"{oai.api_version} (Structured Outputs needs >= 2024-08-01)")
        profile = ModelProfile.resolve(oai.model_name or oai.deployment, oai.supports_vision)
        add(
            "AOAI model",
            PASS if oai.model_name else WARN,
            f"deployment={oai.deployment}, model={oai.model_name or '(not set; inferred from deployment name)'}, "
            f"vision={profile.supports_vision}, reasoning={profile.reasoning}",
        )
        if eng.vision and not profile.supports_vision and provider == "azure":
            add("vision mode", WARN, "AP_VISION=true but the model is not vision-capable; images will be dropped")
    if llm_checks:
        add(*_local_check(settings, provider))
        add(*_page_reader_check(settings))
        for check in _server_checks(settings, provider):
            add(*check)
    add(
        "engine",
        PASS,
        f"vision={eng.vision}, constrain_codes={eng.constrain_codes}, review_threshold={eng.review_threshold}",
    )
    return provider


def _reference_checks(settings: Settings, load_reference: Callable[[], ReferenceData],
                      add: Callable[[str, str, str], None], bundled: bool,
                      erp_posts: frozenset[str] = frozenset(),
                      own_tax: TaxSetup | None = None) -> ReferenceData | None:  # fmt: skip
    """The GL accounts, cost centers, tax set-up, policy notes and the prompt they make; the reference data."""
    eng = settings.engine
    reference: ReferenceData | None = None
    try:
        reference = load_reference()
    except Exception as exc:  # report and continue with the remaining checks
        add("reference data", FAIL, _scrub(str(exc), settings))
    if reference is not None:
        cc_codes = reference.line_cost_centers()
        enums = plan_code_enums(line_gl_codes(reference), cc_codes)
        tables = [
            ("GL accounts", reference.chart_of_accounts),
            ("cost centers", reference.cost_centers),
        ]
        for label, table in tables:
            if table is None:
                add(label, PASS, "not configured (optional)")
                continue
            columns = ", ".join(table.rows[0].keys())
            detail = f"{len(table.rows)} active rows; columns: {columns}"
            status = PASS
            if len(table.rows[0]) < 2 or not any(v for r in table.rows for k, v in r.items() if k != table.key_column):
                status, detail = WARN, detail + " (add descriptions: the model needs words to match)"
            if eng.constrain_codes:
                enforced = enums[0] if table is reference.chart_of_accounts else enums[1]
                if enforced is None:
                    status = WARN
                    detail += "; too many codes for schema enums -> free-text codes + local validation"
                else:
                    detail += "; enforced as schema enum"
            if bundled:
                status, detail = WARN, f"not imported yet (bundled sample shown): {detail}"
            add(label, status, detail)

        known = set(reference.chart_of_accounts.codes)
        # Before GL accounts are imported, the data folder's own Tax setup where there is one (or the mapping given on
        # the command line), else the sample's, said
        tax = own_tax if bundled and own_tax is not None else reference.tax
        sample = " (bundled sample shown)" if bundled and own_tax is None else ""
        for tax_type in TAX_TYPES:
            t = tax.treatment(tax_type)
            if not t.needs_gl:
                status, detail = PASS, f"{t.treatment} (added to each expense line's GL)"
            elif not t.gl_code and tax_type in erp_posts:
                status, detail = PASS, (f"{t.treatment} on the voucher's pay item: JD Edwards posts it itself, no GL "
                                        "account needed")  # fmt: skip
            elif not t.gl_code:
                status, detail = WARN, f"{t.treatment} but no GL account mapped yet (invoices with it will error)"
            elif t.gl_code not in known:
                status, detail = FAIL, "mapped GL account is not in the GL accounts list"
            else:
                status, detail = PASS, f"{t.treatment} -> mapped GL account"
            add(f"tax {tax_type}", status, detail + sample)
        add("policy notes", PASS if reference.notes else WARN, f"{len(reference.notes)} rule(s)")

        coder = InvoiceCoder(settings, reference, client=object())
        prompt_tokens = len(coder.system_prompt) // 4
        status = PASS if prompt_tokens < 30_000 else WARN
        add(
            "prompt size",
            status,
            f"~{prompt_tokens:,} tokens of instructions + reference data per invoice "
            "(cached after the first call in a batch)",
        )
    return reference


def _live_checks(settings: Settings, provider: str, reference: ReferenceData | None,
                 add: Callable[[str, str, str], None]) -> None:  # fmt: skip
    """``--online``: Azure (only with the internet allowed) and a dry run of the model on two lines."""
    di, oai = settings.document_intelligence, settings.openai

    if di.endpoint and not internet_allowed():  # the offline build: Azure is never called
        add("DI connectivity", SKIP, "not tested: the internet isn't allowed, so invoices are read on this computer")
    elif di.endpoint:
        try:
            from .offline import import_azure

            admin_client = import_azure("azure.ai.documentintelligence").DocumentIntelligenceAdministrationClient
            admin = admin_client(di.endpoint, build_credential(di))
            model = admin.get_model(di.model_id)
            api = getattr(model, "api_version", None)
            add("DI connectivity", PASS, f"{di.model_id} available" + (f" (api {api})" if api else ""))
        except Exception as exc:
            add("DI connectivity", FAIL, f"{type(exc).__name__}: {_scrub(str(exc), settings)}")
    else:
        add("DI connectivity", SKIP, "endpoint not set")

    if provider == "local":
        if reference is not None and check_server(settings.llm).active:
            add(*_local_dry_run(settings, reference))
        else:
            add("local dry run", SKIP, "no model loaded or reference data missing")
    elif oai.endpoint and reference is not None:
        add(*_aoai_dry_run(settings, reference))
    else:
        add("AOAI connectivity", SKIP, "endpoint or reference data missing")


def taxes_jde_posts(store: Any) -> frozenset[str]:
    """The recovered taxes JD Edwards posts itself from the voucher's pay item (JD Edwards in use, the tax not coded
    to G/L lines): no sales-tax GL account of AP Coder's is posted to for them (B-2259, B-2315). Each tax is judged on
    the provinces that charge it, by the rate table (T-02: the GST in every province, the HST in the HST provinces,
    the PST in BC, Saskatchewan and Manitoba, the QST in Quebec): every code its vouchers there go with must recover
    it (J-07). A province's box with no tax area counts by its code: under V, C or B its vouchers are held for a
    person (``JDE_TAX_AREA``), none posted to an account of ours; under E or none the tax is ours to post. A tax no
    province charges (OTHER) is never JD Edwards', nor one the Tax setup posts to an expense account of its own (it
    stays in the G/L lines)."""
    from ..core.tax_setup import EXPENSE_SEPARATE, PROVINCES, TaxRateTable
    from ..erp import jde_settings
    from ..erp.jde_voucher import RECOVERABLE_BY_CODE

    if not jde_settings.in_use(store):
        return frozenset()
    settings = jde_settings.load(store)
    if settings.tax_on_gl:
        return frozenset()
    charged_in: dict[str, set[str]] = {}
    for rate in TaxRateTable.load().in_force():
        charged_in.setdefault(rate.tax_type, set()).update([rate.province] if rate.province else PROVINCES)
    separate = {tax for tax, t in store.tax_treatments().items() if t.treatment == EXPENSE_SEPARATE}
    return frozenset(
        tax for tax, provinces in charged_in.items()
        if tax not in separate and all(tax in RECOVERABLE_BY_CODE.get(code, frozenset())
               for province in provinces for code in _codes_charging(province, tax, settings))
    )  # fmt: skip


def _codes_charging(province: str, tax: str, settings: Any) -> list[str]:
    """The tax explanation codes the vouchers of a supply in ``province`` that charge ``tax`` go with
    (``jde_voucher._tax_area_code``): the tax map's, and for the GST or the HST charged in a PST province without
    its PST, the self-assessed code (the PST owed), V on the GST-only tax area, or the exempt code (none owed, on an
    area that holds the PST: the GST on its own G/L line, B-922)."""
    from ..erp.jde_settings import PST_PROVINCES, TaxArea
    from ..erp.jde_voucher import _holds_pst

    row = settings.tax_map.get(province) or TaxArea("", "")
    code = row.code.strip().upper()
    codes = [code]
    if province in PST_PROVINCES and tax in ("GST", "HST"):
        codes.append(settings.self_assessed_code.strip().upper())
        holds = _holds_pst(province, row.tax_area.strip(), settings, None)
        if settings.gst_only_area and holds:
            codes.append("V")
        elif code not in ("V", "C") or holds:
            codes.append(settings.exempt_code.strip().upper())
    return codes


def _keying_not_set_up(store: Any) -> str:
    """What to say of a laptop's data folder whose JD Edwards keying was never set up the department's way
    (``web.core.keying_to_set_up``) while JD Edwards is in question (its chart loaded, or JD Edwards in use): its
    database was made by a command or an earlier AP Coder, not by a start (``first_run``). Said with what sets it up
    there: the launcher's question (``older_folder_start``), the To review card (``screens_to_choose``) or Settings →
    About's Screens. "" when it is set up, or for a demo (scripts/demo.bat, AP_DEMO=1: the launcher asks nothing)."""
    from ..erp import jde_settings
    from ..web.core import ASK_SIMPLE, EVERYTHING, PILOT_SETUP, SCREENS, SIMPLE, keying_to_set_up
    from ..web.pages import PAGES

    if os.environ.get("AP_DEMO", "").strip() == "1" or not keying_to_set_up(store):
        return ""
    if not store.has_chart() and not jde_settings.in_use(store):
        return ""
    screens = store.get_setting(SCREENS)
    question = ASK_SIMPLE.split("?")[0] + "?"
    queue = next(page.title for page in PAGES if page.key == "review")
    ways = []
    if not store.get_setting(PILOT_SETUP) and screens in (None, "", SIMPLE):
        ways.append(f"start AP Coder from its launcher with someone at the window, and answer yes if it asks "
                    f"“{question}”")  # fmt: skip
    if not screens:
        ways.append(f"open {queue} and press “Use the simple screens” on its card")
    if screens == EVERYTHING:
        ways.append("in Settings → About, choose Simple under Screens and press Save")
    if not ways:
        ways.append("in Settings → About, choose Everything under Screens and press Save, then Simple and Save")
    return (
        "not set up on this data folder (a start sets it up on a new data folder only, and this one's database was "
        "made by a command or an earlier AP Coder): no keying sheet, the tax not keyed on the voucher's pay item. "
        "To set it up, " + ", or ".join(ways) + "."
    )


def _background_problems(store: Any) -> Check:
    """What went wrong while AP Coder worked with nobody watching, as the Problems card shows it (the problems log,
    ``core/problems.py``): how many, since when and the kinds' short names (the shared laptop's server with its exit
    code, kept for here), a warning at most. Here, not in the launcher's start window (``setup_checks``)."""
    from ..core.problems import KINDS
    from ..web.core import page_meta
    from .health import problems_shown

    found = sorted(problems_shown(store), key=lambda item: item["kind"])
    if not found:
        return Check("background problems", PASS, "nothing went wrong in the background")
    import datetime as dt

    try:  # (as /readyz reads it: a time written by hand or another build is left out, never copied into the report)
        since = f" since {dt.datetime.fromisoformat(min(item['first_at'] for item in found)):%Y-%m-%d %H:%M}"
    except (TypeError, ValueError):
        since = ""
    shorts = ", ".join(KINDS[item["kind"]].short + (f" (exit code {item['n']})" if item["kind"] == "share_stopped"
                                                    and item["n"] else "") for item in found)  # fmt: skip
    return Check("background problems", WARN, f"{len(found)} open{since}: {shorts}. The Problems card on "
                 f"{page_meta(store, 'review').title} says what to do.")  # fmt: skip


def store_checks(store: Any, server: bool) -> list[Check]:
    """What the database holds that the rest of the doctor can't see (B-1213): the accounts on the company server (none:
    nobody can log in), and its data folder's disk, newest backup and second backup folder (D-187); matching to JD
    Edwards' receipts with none loaded; what went wrong in the background (the problems log); the JD Edwards API (on,
    its password, the last test, the vouchers waiting) and the finance hub feed (on, its folder, the last run)."""
    from pathlib import Path

    from ..erp import jde_ais, jde_post, jde_settings
    from ..erp.hub.run import FOLDER, HubConfig, last_run

    checks: list[Check] = []
    if not server and store.get_setting("sign_in") == "laptop":  # (core/store/sign_in.py's words, D-243)
        checks.append(_laptop_sign_in(store))
    if not server and (said := _keying_not_set_up(store)):
        checks.append(Check("JD Edwards keying", WARN, said))
    if server:
        checks.append(_server_accounts(store))
        from .health import store_rows

        checks += [Check(*row) for row in store_rows(store)]
    from ..ai import verifier

    if paused := verifier.pause_notice(verifier.paused(store)):  # it gave no answer in time to reviews in a row
        checks.append(Check("AI reviewer", WARN, paused))
    checks.append(_background_problems(store))
    if jde_settings.receipts_none(store):
        checks.append(Check("JD Edwards receipts", WARN, jde_settings.receipts_none_said()))
    if jde_settings.po_none(store):
        checks.append(Check("JD Edwards purchase orders", WARN, jde_settings.po_none_said()))
    cfg = jde_ais.load(store)
    from ..web.core import page_meta  # (the page as the menu of this set-up names it, B-3630)

    exports = page_meta(store, "exports").title
    if not cfg.on:
        checks.append(Check("JD Edwards API", SKIP, f"off: JD Edwards gets the batch files ({exports})"))
    else:
        usable, state = jde_ais.status(cfg, exports)
        detail = state if usable else f"on, but: {state} (Settings → JD Edwards E1 → API connection)"
        checks.append(Check("JD Edwards API", PASS if usable else FAIL, detail))
        tested = jde_ais.last_test(store)
        if not tested:
            checks.append(Check("JD Edwards API test", WARN, "never tested: Settings → JD Edwards E1 → API connection "
                                "→ Test connection (or python -m ap_coder jde test)"))  # fmt: skip
        elif tested.get("ok"):
            checks.append(Check("JD Edwards API test", PASS, f"passed {tested.get('at', '')}".strip()))
        else:
            error = jde_ais.scrub(tested.get("error") or "", cfg.password)
            checks.append(Check("JD Edwards API test", WARN, f"failed {tested.get('at', '')}: {error}"))
        queue = jde_post.waiting(store)
        checks.append(Check("JD Edwards API queue", WARN if queue else PASS,
                            f"{len(queue)} voucher(s) waiting to be sent ({exports} → the batch → JD Edwards API)"
                            if queue else "nothing waiting"))  # fmt: skip
    hub = HubConfig.load(store)
    if not hub.enabled:
        checks.append(Check("finance hub feed", SKIP, "off"))
    else:
        where = hub.folder if hub.mode == FOLDER else hub.onelake_url
        if not where:
            checks.append(Check("finance hub feed", FAIL, f"on, but no {hub.mode} is set (Settings → Finance hub)"))
        elif hub.mode == FOLDER and not Path(where).is_dir():
            checks.append(Check("finance hub feed", WARN, f"on: the folder {where} can't be reached from here"))
        else:
            checks.append(Check("finance hub feed", PASS, f"on: {hub.mode} {where}"))
        last = last_run(store)
        if not last:
            checks.append(Check("finance hub last run", WARN, "never run: python -m ap_coder hub export"))
        else:
            ok = bool(last.get("ok"))
            checks.append(Check("finance hub last run", PASS if ok else WARN,
                                f"{last.get('at')}: {last.get('summary') or last.get('error') or ''}"))  # fmt: skip
    return checks


def azure_checks(store: Any, settings: Settings | None = None, online: bool = False) -> list[Check]:
    """Azure Document Intelligence, the optional reader (D-245), from its settings and its queue: off, ready, or its
    last failure. Nothing is sent; with ``online`` and it switched on, only its endpoint is asked for the model's
    description (no invoice)."""
    from ..ai import azure_check, di_http

    cfg = azure_check.load_settings(store, settings)
    area = azure_check.NAME
    if not cfg.enabled:
        return [Check(area, SKIP, "off: AP Coder reads every invoice on this computer (Settings → Reading)")]
    state, why = azure_check.status(cfg)
    if state != azure_check.READY:
        return [Check(area, FAIL, f"on, but nothing is sent: {why}")]
    counts = store.azure_check_counts()
    down = azure_check.outage_line(store)
    detail = (f"on: only {cfg.host} is contacted; {counts['waiting'] + counts['checking']} waiting, "
              f"{store.azure_pages_on()} of {cfg.daily_pages} pages today")  # fmt: skip
    checks = [Check(area, WARN if down else PASS, down or detail)]
    if online:
        try:
            info = di_http.DiClient(cfg.endpoint, cfg.api_key).model_info()
            api = info.get("apiVersion") or di_http.API_VERSION
            checks.append(Check(f"{area} connection", PASS, f"{di_http.MODEL} answers (API {api})"))
        except (di_http.DiError, ValueError, OSError) as exc:  # a key that can't be sent, a socket error: said
            checks.append(Check(f"{area} connection", FAIL, azure_check.scrub(str(exc), cfg)))
    return checks


def _server_accounts(store: Any) -> Check:
    """Whether people can log in to the company server (B-2525): an account, an active Admin whose password still
    logs in (not a temporary one past its 3 days), and the key that opens the authenticator codes once an app is set
    up."""
    from ..core import authenticator

    users = store.list_users()
    if not users and (problem := store.setup_code_problem()):
        return Check("server accounts", FAIL, f"no accounts yet, and {problem[0].lower()}{problem[1:]}")
    if not users:
        return Check("server accounts", FAIL, "no accounts yet: the first Admin signs in with the username admin and "
                     "the password admin, in a browser on this server (https://127.0.0.1:<port>, D-243), with the "
                     f"setup code {store.first_setup_code()}; or is added with python -m ap_coder users add --admin "
                     "<name>")  # fmt: skip
    admins = [u for u in users if "users" in u["permissions"] and u["active"]]  # who manages them (D-250)
    if not admins:
        return Check("server accounts", FAIL, f"{len(users)} account(s), but no active Admin: python -m ap_coder users "
                     "add --admin <name>")  # fmt: skip
    # without the key no code of an app set up is accepted; an app set up later makes a new key (``load_key``)
    locked = [u["username"] for u in users if u["active"] and u["totp_on"]]
    if locked and authenticator.load_key(store.path.parent) is None:
        missing = f"the sign-in codes' key ({authenticator.KEY_FILE} in the data folder) is missing or damaged"
        fix = "Put it back from a backup, or reset their apps: python -m ap_coder users reset-2fa <name>"
        if all(u["totp_on"] for u in admins):
            return Check("server accounts", FAIL, f"{missing}: no Admin can log in. {fix}")
        return Check("server accounts", WARN, f"{missing}: {', '.join(locked)} can't log in. {fix}")
    if all(u["must_change"] and store._temporary_expired(u) for u in admins):
        name = admins[0]["username"] if len(admins) == 1 else "<name>"
        return Check("server accounts", FAIL, f"no Admin can log in: the temporary password of "
                     f"{', '.join(u['username'] for u in admins)} has expired (it lasts 3 days): python -m ap_coder "
                     f"users reset {name}")  # fmt: skip
    return Check("server accounts", PASS, f"{len(users)} account(s), {len(admins)} active Admin(s)")


def _laptop_sign_in(store: Any) -> Check:
    """Whether a laptop's Admin can still sign in (D-243, B-2571), as ``_server_accounts`` asks of the server: the key
    that opens the authenticator codes, once the app is set up, and a temporary password not past its 3 days. The way
    back is the console's ``users reset-2fa`` (a temporary password, the app set up again)."""
    from ..core import authenticator

    admins = [u for u in store.list_users() if u["role"] == "admin" and u["active"]]
    if not admins:
        return Check("laptop sign-in", PASS, "on; no account yet: the first sign-in is admin / admin in a browser on "
                     "this computer")  # fmt: skip
    name = admins[0]["username"]
    fix = f"python -m ap_coder users reset-2fa {name} (a temporary password, the app set up again)"
    if all(u["totp_on"] for u in admins) and authenticator.load_key(store.path.parent) is None:
        return Check("laptop sign-in", FAIL, f"the sign-in codes' key ({authenticator.KEY_FILE} in the data folder) is "
                     f"missing or damaged: {name} can't sign in. Put it back from a backup, or {fix}")  # fmt: skip
    if all(u["must_change"] and store._temporary_expired(u) for u in admins):
        return Check("laptop sign-in", FAIL, f"the temporary password of {name} has expired (it lasts 3 days): "
                     f"{fix}")  # fmt: skip
    return Check("laptop sign-in", PASS, f"on, for {name}")


def _provider_detail(provider: str) -> str:
    if provider == "azure":
        return "Azure OpenAI (the internet is allowed: AP_ALLOW_INTERNET=1)"
    local = "local: read by the local readers, coded from AP's history and rules"
    if provider == "off":
        return f"{local} (the chat model is turned off for this run)"
    return f"{local}; the LM Studio chat model suggests accounts for new lines when it runs"


def _local_check(settings: Settings, provider: str) -> tuple[str, str, str]:
    """The local server's state: optional (a line nothing was learned for is left for AP without it), so never a
    failure. Its address is shown only when it is on this computer or network (keys never are)."""
    if provider == "azure":
        return "local model", SKIP, "not used (coding with Azure OpenAI)"
    if provider == "off":
        return "local model", SKIP, "the chat model is turned off for this run"
    status = check_server(settings.llm, use_cache=False)
    where = status.base_url if _on_this_network(urlparse(status.base_url).netloc) else "AP_LLM_BASE_URL"
    if status.active:
        sees = "yes" if status.vision else "no"
        override = {"on": " (forced on)", "off": " (turned off)"}.get(settings.llm.vision, "")
        return (
            "local model",
            PASS,
            f"{status.server} at {where}: {status.model}; can see pages: {sees}{override}; "
            f"{len(status.chat_models)} chat model(s) listed",
        )
    if status.reachable:
        return (
            "local model",
            WARN,
            f"{status.server_title} is running but no model is loaded",
        )
    if getattr(
        status, "refused", ""
    ):  # nothing asked: why, and what to set (the report names no address off this network)
        name = urlparse(status.base_url).netloc.rsplit("@", 1)[-1]
        said = local_llm.refused_said(status.refused, local_llm.address_setting(settings, status.base_url))
        return "local model", WARN, said.replace(name, "its address", 1) + " Meanwhile accounts come from AP's history."
    detail = (f"not running at {where} (optional: accounts come from AP's history meanwhile; LM Studio: Developer "
              "tab -> Start server)")  # fmt: skip
    return "local model", WARN, detail


def _page_reader_check(settings: Settings) -> tuple[str, str, str]:
    """The page reader (OvisOCR2, reading every page of every invoice as one more reader): found in LM Studio, and its
    self-test passed. Without it invoices are still read and wait for a person, so it is never a failure."""
    try:
        from ..ai.page_reader import reader_status
        from ..ai.page_worker import self_test_detail

        status = reader_status(settings, use_cache=False)
        if not status.usable:
            return "page reader", WARN, status.note or "OvisOCR2 isn't running in LM Studio"
        state, detail = self_test_detail(status.model)
    except Exception as exc:  # optional: a problem here never stops the doctor
        return "page reader", WARN, f"not checked ({type(exc).__name__})"
    found = f"{status.model} found in LM Studio ({status.state})"
    if state == "passed":
        return "page reader", PASS, f"{found}; self-test passed: it reads every page of every invoice"
    return "page reader", WARN, f"{found}; self-test {state}: {detail}"


def as_the_server(settings: Settings, data: Path) -> Settings:
    """``settings`` with the model servers' backups as the company server's dashboard has them, for the doctor run
    from a console there (D-180): server.json's (``service.serve_env``), and the breakers' state its processes share
    (AP_LLM_SLOTS_DIR, which only ``serve --server`` sets, in the data folder: set for this process)."""
    from dataclasses import replace

    from ..core.config import backup_url
    from .service import SettingsError, serve_env
    from .service import settings as server_settings

    os.environ.setdefault(local_llm.SLOTS_ENV, str(data / "llm"))
    try:
        given = serve_env(server_settings(data), data)
    except SettingsError:  # (its own line says why)
        return settings
    llm, pages = settings.llm, settings.page_reader
    if given.get("AP_LLM_BACKUP_URL"):
        llm = replace(llm, backup_url=backup_url(given["AP_LLM_BACKUP_URL"]))
    if given.get("AP_PAGE_READER_BACKUP_URL"):
        pages = replace(pages, backup_url=backup_url(given["AP_PAGE_READER_BACKUP_URL"]))
    return replace(settings, llm=llm, page_reader=pages)


def _server_checks(settings: Settings, provider: str) -> list[tuple[str, str, str]]:
    """With a backup model server (D-180): each server, primary and backup, asked a one-word question (which one the
    calls go to, how it answered), and where each breaker sends the calls. None without a backup: as before."""
    try:
        from ..ai.page_reader import failover_text, reader_failover, server_checks

        chat = local_llm.chat_failover(settings.llm) if provider == "local" else None
        pages = reader_failover(settings)
        if chat is None and pages is None:
            return []
        rows = []
        for check in server_checks(settings):
            if check.kind == local_llm.CHAT and chat is None or check.kind == local_llm.PAGES and pages is None:
                continue
            area = f"{'chat model' if check.kind == local_llm.CHAT else 'page reader'} server ({check.role})"
            where = check.base_url if _on_this_network(urlparse(check.base_url).netloc) else "its address"
            used = "; the calls go to it now" if check.in_use else ""
            rows.append((area, PASS if check.answered else WARN, f"{where}: {check.detail}{used}"))
        named = (("model server failover", chat),) if chat is pages else (("chat model failover", chat),
                                                                           ("page reader failover", pages))  # fmt: skip
        for name, breaker in named:  # (one machine with both models and one backup: one breaker)
            if breaker is not None:
                moved = breaker.state()["on"] == local_llm.BACKUP
                rows.append((name, WARN if moved else PASS, failover_text(breaker)))
        return rows
    except Exception as exc:  # optional: a problem here never stops the doctor
        return [("model servers", WARN, f"not checked ({type(exc).__name__})")]


def _aoai_dry_run(settings: Settings, reference: ReferenceData) -> tuple[str, str, str]:
    """Send one synthetic invoice to Azure OpenAI with the real prompt and schema (about one invoice's cost)."""
    area = "AOAI dry run"
    try:
        coder = InvoiceCoder(settings, reference)
        result = coder.code(
            ExtractionResult(source="doctor-dry-run.md", model_id="synthetic", content=_DRY_RUN_INVOICE)
        )
    except CodingError as exc:
        return area, WARN, f"reached the model but: {_scrub(str(exc), settings)}"
    except Exception as exc:
        hint = _aoai_hint(exc)
        return area, FAIL, f"{type(exc).__name__}: {_scrub(str(exc), settings)}{hint}"
    usage = result.usage
    return (
        area,
        PASS,
        f"strict schema accepted by {result.model}; prompt {usage.get('prompt_tokens', '?')} tokens, "
        f"completion {usage.get('completion_tokens', '?')} tokens",
    )


def _aoai_hint(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    hints = {
        401: " -> check AZURE_OPENAI_API_KEY / your Entra ID role (Cognitive Services OpenAI User)",
        403: " -> your identity lacks access, or a firewall/private endpoint blocks this network",
        404: " -> AZURE_OPENAI_DEPLOYMENT name is wrong or AZURE_OPENAI_API_VERSION is not supported",
        400: " -> the model version may not support Structured Outputs (gpt-4o needs 2024-08-06 or later)",
        429: " -> rate limited; quota is too low for testing or another job is running",
    }
    return hints.get(status, "") if isinstance(status, int) else ""


# What only a build that may use the internet (AP_ALLOW_INTERNET=1) has: Azure's endpoints and connections, the size of
# the prompt sent to Azure OpenAI, and its package. The offline build's report leaves them out (B-516).
CLOUD_AREAS = (
    "DI endpoint", "DI auth", "DI model", "DI connectivity", "AOAI endpoint", "AOAI auth", "AOAI api version",
    "AOAI model", "AOAI connectivity", "vision mode", "prompt size", "package azure-ai-documentintelligence",
)  # fmt: skip


def for_this_build(checks: list[Check]) -> list[Check]:
    """The checks as this build's report shows them: in the offline build without the cloud's (``CLOUD_AREAS``),
    the GL list without "schema enum" (Azure OpenAI's word for it), and the openai package named for what it does
    here (LM Studio's client)."""
    if internet_allowed():
        return checks
    out = []
    for c in checks:
        if c.area in CLOUD_AREAS:
            continue
        detail = c.detail.replace("; enforced as schema enum", "; codes limited to the list")
        detail = detail.replace(
            "; too many codes for schema enums -> free-text codes + local validation",
            "; too many codes to limit the AI to them: each is checked after it answers",
        )
        if c.area == "package openai" and c.status == PASS:
            detail += " (LM Studio's client)"
        out.append(Check(c.area, c.status, detail))
    return out


AIS_ADDRESS, AIS_AREA = "the AIS Server's address", "JD Edwards API"  # (its lines' areas begin so)


def _endpoints(settings: Settings, store: Any = None) -> list[tuple[str, str]]:
    """(address, what the report says instead) for each server AP Coder may contact: the model servers and their
    backups, Azure's endpoints, and with the database the AIS Server, the finance hub's OneLake and Azure Document
    Intelligence's endpoint as its check reads it."""
    llm, pages = settings.llm, settings.page_reader
    named = [(llm.base_url, "AP_LLM_BASE_URL"), (pages.base_url, "AP_PAGE_READER_BASE_URL"),
             (llm.backup_url, "AP_LLM_BACKUP_URL"), (pages.backup_url, "AP_PAGE_READER_BACKUP_URL"),
             (settings.document_intelligence.endpoint, "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT"),
             (settings.openai.endpoint, "AZURE_OPENAI_ENDPOINT")]  # fmt: skip
    if store is not None:
        from ..ai import azure_check
        from ..erp import jde_ais
        from ..erp.hub.run import HubConfig

        named += [(azure_check.load_settings(store, settings).endpoint, azure_check.ENDPOINT_ENV),
                  (jde_ais.load(store).base_url, AIS_ADDRESS),
                  (HubConfig.load(store).onelake_url, "(the address in Settings → Finance hub)")]  # fmt: skip
    return [(url.strip(), name) for url, name in named if url and url.strip()]


def without_addresses(checks: list[Check], settings: Settings, store: Any = None) -> list[Check]:
    """The checks with every server's address in their words (a URL, its host and port, a host off this computer)
    replaced by the setting it comes from: the report says "no secrets or endpoint URLs included", and is pasted
    into messages that leave the company."""
    import ipaddress
    import re

    def loopback(host: str) -> bool:
        try:
            return host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    swaps: list[tuple] = []  # (pattern, setting[, the areas of the lines it is replaced in])
    for url, name in _endpoints(settings, store):
        parts = urlparse(url if "//" in url else f"https://{url}")
        netloc, host = parts.netloc, parts.hostname or ""
        if not netloc:
            continue
        # The URL with whatever path follows it (its last full stop or colon left to the sentence), its host and
        # port, and a host that is not this computer's (as a whole name, never inside another). A host of one word
        # (a server named "server") alone is a word of the report's too ("Start server"): only its URL and host:port go.
        dotted = "." in host or ":" in host
        # An AIS Server named by an ordinary word (server, ais, jde) is never one in its lines' own words ("is the
        # AIS Server running", "check the AIS address", "python -m ap_coder jde test", "https://<server>:<port>")
        # nor in what replaced it, "the AIS Server's address" (B-3634).
        ais_word = name == AIS_ADDRESS and not dotted
        own = (r"(?<!AIS )(?<!ap_coder )(?<!<)", r"(?!\s+(?:Server|address)\b)(?!>)")
        before, after = own if ais_word else ("", "")
        swaps.append((re.compile(rf"\w+://{re.escape(netloc)}(?:[^\s,;)]*[^\s,;).:])?", re.IGNORECASE), name))
        for found in dict.fromkeys((netloc, netloc.rsplit("@", 1)[-1])):
            swaps.append((re.compile(rf"(?<![\w.-]){before}{re.escape(found)}(?![\w-]|\.\w){after}", re.IGNORECASE),
                          name))  # fmt: skip
        # The JD Edwards API lines name the AIS Server by its host alone, of one word too on a company network: in
        # them it is the address whatever it spells (B-3620), of three letters too (B-3634).
        if (dotted and len(host) >= 4 or ais_word and len(host) >= 3) and not loopback(host):
            alone = re.compile(rf"(?<![\w.-]){before}{re.escape(host)}(?![\w-]|\.\w){after}", re.IGNORECASE)
            swaps.append((alone, name) if dotted else (alone, name, AIS_AREA))
        # A one-word host the error that refuses it names, right before its own words, in any line (B-3644).
        if not dotted and not loopback(host):
            said = rf"(?<![\w.-]){re.escape(host)}(?= (?:{re.escape(NOT_FOUND)}|{re.escape(NOT_HERE)}))"
            swaps.append((re.compile(said, re.IGNORECASE), name))
    out = []
    for c in checks:
        detail = c.detail
        for pattern, name, *area in swaps:
            if not area or c.area.startswith(area[0]):
                detail = pattern.sub(name, detail)
        out.append(Check(c.area, c.status, detail))
    return out


def format_checks(checks: list[Check]) -> str:
    checks = for_this_build(checks)
    lines = ["## AP Coder doctor report (no secrets or endpoint URLs included)", ""]
    width = max(len(c.area) for c in checks)
    for c in checks:
        lines.append(f"[{c.status}] {c.area.ljust(width)}  {c.detail}")
    fails = sum(c.status == FAIL for c in checks)
    warns = sum(c.status == WARN for c in checks)
    lines += ["", f"{fails} failure(s), {warns} warning(s)"]
    return "\n".join(lines)


def as_json(checks: list[Check], source: str) -> str:
    """``doctor --json``: the checks of the report (``for_this_build``), each {"area", "status", "detail"}, for IT's
    tools; the same exit code (``exit_code``)."""
    import json

    from .. import __version__

    shown = for_this_build(checks)
    found = {"app": "ap-coder", "version": __version__, "reference_data_source": source,
             "checks": [{"area": c.area, "status": c.status, "detail": c.detail} for c in shown],
             "failures": sum(c.status == FAIL for c in shown),
             "warnings": sum(c.status == WARN for c in shown)}  # fmt: skip
    return json.dumps(found, indent=2)


def exit_code(checks: list[Check]) -> int:
    return 1 if any(c.status == FAIL for c in checks) else 0


def _local_dry_run(settings: Settings, reference: Any) -> tuple[str, str, str]:
    """What the pipeline asks a local model for: the accounts of lines nothing else could code (the invoice
    itself is read by the local reader). Two made-up lines, so it answers in seconds even on a laptop CPU."""
    import time

    from ..ai.inference import suggest_accounts

    lines = [(1, "Printer paper, letter size, 10 cases", 420.0), (2, "Courier delivery, same day", 35.0)]
    started = time.perf_counter()
    try:
        picks = suggest_accounts(InvoiceCoder(settings, reference), "Sample Office Supply Ltd.", lines)
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return "local dry run", WARN, f"reached the model but: {_scrub(str(exc), settings)}"
    took = time.perf_counter() - started
    if not picks:
        return "local dry run", WARN, f"the model answered in {took:.0f}s but gave no account from the chart"
    chosen = ", ".join(f"line {n} -> {gl}" for n, (gl, _, _) in sorted(picks.items()))
    return "local dry run", PASS, f"accounts from the chart in {took:.0f}s: {chosen}"
