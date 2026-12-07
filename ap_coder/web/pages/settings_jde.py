"""Settings → JD Edwards E1: company, batch, amount and account formats, the GL → BU.Object.Subsidiary mapping, the
province → tax area table, the payment terms → terms code table (D-91), PO-matched vouchers and supplier address
numbers. Saved with ``ap_coder.erp.jde_settings.save`` (logged), checked with ``jde_settings.settings_problems``. The
**API connection** card (D-104: the AIS address, environment, user, password kept in the .env, step 1 and step 2, Test
connection, Sync now) is ``ap_coder.erp.jde_ais`` / ``jde_sync``; an Admin's, like the rest of the tab.

The editable tables (GL mapping, address numbers) are rows of inputs posted as lists (``gl_code``, ``bu``... one value
per row); a row without a GL code (or vendor) is dropped, which is how a row is removed without JavaScript.

The GL map's file and the JDE team's worksheet are uploaded, then shown before anything is kept (``?gl_map=`` and
``?worksheet=``: each column of its spec found as which header or missing, its first rows and, for the worksheet, the
answers it would apply: ``erp/import_specs``, D-234), then imported; neither is imported without its needed columns.
"""

from __future__ import annotations

import datetime as dt
import io
import math
import re
from typing import Any

from fastapi import File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from ap_coder.coding import companies
from ap_coder.coding.tax import OUTSIDE_CANADA, PROVINCES, province_label
from ap_coder.coding.terms import terms_key
from ap_coder.core import chart, ui
from ap_coder.core.memory import vendor_key
from ap_coder.core.store import Store
from ap_coder.core.tax_setup import RECOVERABLE
from ap_coder.erp import (
    import_specs,
    jde_accounts,
    jde_ais,
    jde_settings,
    jde_sync,
    jde_tax_areas,
    jde_voucher,
    jde_worksheet,
)
from ap_coder.erp.import_specs import GL_MAP, JDE_WORKSHEET
from ap_coder.intake import triage
from ap_coder.web import minimd
from ap_coder.web.core import (
    done,
    flash_message,
    get_store,
    jobs,
    one_connection,
    page_meta,
    page_router,
    posted_form,
    refuse,
    reviewer,
)
from ap_coder.web.files import (
    GONE,
    NO_ROWS,
    XLSX,
    SheetError,
    download,
    drop_upload,
    first_rows,
    get_upload,
    jde_refusal,
    keep_upload,
    read_upload,
    receive_sheet,
)

router = page_router()  # each plain handler: one connection a request

URL = "/settings/jde"

CHECKLIST = """\
Confirm with your JDE team before the first live load:

- **Company numbers** (VLCO / VNCO / VLPKCO) and the business units the vouchers and lines go to.
- **Document type** (PV, or a custom one for imported vouchers) and the **P0400047 version** R04110ZA uses
  (its processing options decide defaults, tax recalculation and edits).
- **Tax areas and explanation codes** per province ({areas}): V, C, B, E, and U on a PST province's use tax area,
  and how Accounts Payable's tax AAIs post GST, HST, QST and PST (PT followed by each authority's G/L offset for a
  voucher's GST, HST and QST; PT alone for a use tax, codes U and B).
- **Account mapping**: AP Coder GL code (+ cost center) → BU.Object.Subsidiary, and subledgers if used.
- **Batch numbering** (VLEDBT): the prefix and the user ID R04110ZA is run for.
- **Amounts**: implied decimals or a decimal point; the tax coded to G/L accounts, gross only or taxable / tax
  amounts. With the tax coded to G/L accounts: does R04110ZA, with code E and no tax area, post our G/L lines as
  sent (the tax lines to the tax accounts) and work out no tax of its own?
- **Line numbering** (VNEDLN): sequential, or matching the pay item line (VLEDLN).
- **Invoice Number Editing** (a constant of the Accounts Payable constants, not a processing option): H (a hard
  error, voided vouchers left out), I (a hard error, voided vouchers counted), Y (a warning, voided vouchers left
  out), Z (a warning, voided vouchers counted) or N (no check); and whether R04110ZA applies it to the batch's
  vouchers. AP Coder checks supplier + invoice number too, but E1 should be the last word.
- **The PO match path**: whether PO-matched vouchers come in through the Z-tables at all, and the columns of
  the match file (marked *unconfirmed*).
- **Voucher Match** (P4314, where the keying sheet's rows are typed: opened with Add from Match Voucher to Open
  Receipt's Supplier Ledger Inquiry, P0411): that P4314's processing options allow a line on no order (its New Order
  Line tab's Order Line Entry: a charge not on the purchase order, a PST or QST its tax area does not hold); whether
  the tax worked out on the rows may be typed over when it is a cent off the invoice's; the tax area and code for a
  line charged part of what its area holds (GST only on a GST + PST area).
- **Subcontracts' progress billings** (an order of a type in Order types of subcontracts (retainage), or any order
  with a retainage percent: kept off until these are confirmed): your subcontract order types (OS, others?); the
  retainage percent's column in the open PO lines (the order header's PHPCRT, Percent - Retainage, F4301 joined to
  report 6 of the build sheet); that Voucher Match takes each row's Retained Amount beside its amount matched, the
  voucher's gross the work and its tax, the supplier paid it less the retained; its Retainage tab's Taxes option (the
  GST on the work with the holdback in it, as most Canadian billings charge it, or on it less the holdback, its tax
  deferred to the release); and how a holdback release is keyed (held for a person for now).
"""


def checklist(placeholders: list[str]) -> str:
    """``CHECKLIST`` as the page shows it: its tax areas called placeholders only of the provinces whose area is still
    the name a new set-up starts with (``placeholder_areas``, the tax areas card's own rule: B-3404, B-3467)."""
    if len(placeholders) == len(PROVINCES):
        areas = "the names here are placeholders"
    elif placeholders:
        areas = f"the tax areas of {', '.join(placeholders)} are still the placeholders a new set-up starts with"
    else:
        areas = "the tax areas saved here"
    return CHECKLIST.format(areas=areas)


# (field, label, max characters, help) of the voucher header and the "More fields" group.
HEADER_FIELDS = [
    (
        "company",
        "Company (VLCO)",
        5,
        "Up to 5 digits; zero-padded. The default: with several companies (JD Edwards "
        "files, card 9) each invoice is keyed under its own.",
    ),
    ("user", "User ID (VLEDUS)", 10, "The user R04110ZA is run for."),
    ("batch_prefix", "Batch prefix (VLEDBT)", 9, "Batch number = prefix + AP Coder batch."),
    ("document_type", "Document type (VLDCT)", 2, "PV, or blank."),
    ("domestic_currency", "Domestic currency", 3, ""),
]
MORE_FIELDS = [
    ("pay_status", "Pay status (VLPST)", 1, ""),
    ("header_bu", "Header business unit (VLMCU)", 12, ""),
    ("credit_document_type", "Credit note document type", 2, "Blank: the document type above, with negative amounts."),
    (
        "progress_document_type",
        "Progress billing document type",
        2,
        "A subcontract's progress billing. Blank: the document type above.",
    ),
    ("po_document_type", "PO document type (VLPDCT)", 2, ""),
    ("po_company", "PO company (VLPKCO)", 5, "Blank: the company."),
    ("self_assessed_code", "Code for self-assessed PST", 2, ""),
    ("exempt_code", "Code when no tax is charged", 2, ""),
    (
        "intercompany_terms_code",
        "Payment terms code of the companies of the group (VLPTC)",
        3,
        "Blank: their terms as any supplier's. The suppliers the supplier master marks (JD Edwards files) go with it.",
    ),
]
UPPER = {"document_type", "domestic_currency", "credit_document_type", "po_document_type", "self_assessed_code",
         "exempt_code", "intercompany_terms_code", "progress_document_type"}  # fmt: skip
# (field, label, choices, help) of the radio groups.
CHOICES = [
    ("amount_mode", "Amounts", jde_settings.AMOUNT_MODES,
     "Tax coded to G/L accounts: your tax accounts are in GL accounts & tax, each mapped below like any account; the "
     "tax areas are not used. Otherwise gross or tax amounts, never both: E1 rejects a voucher with both."),
    ("decimals", "Amount format", jde_settings.DECIMAL_MODES, ""),
    ("account_mode", "Account", jde_settings.ACCOUNT_MODES, ""),
    ("line_numbering", "Line numbering (VNEDLN) · unconfirmed", jde_settings.LINE_NUMBERING,
     "Oracle's notes say VNEDLN must match VLEDLN; most loads number the lines 1, 2, 3 under pay item 1."),
]  # fmt: skip
TOGGLES = ["po_matched", "use_default_rule", "bu_from_cost_center", "send_due_date", "send_po_reference",
           "dist_tax_columns", "po_subcontracts", "send_gl_offset"]  # fmt: skip
GL_COLUMNS = [("gl_code", "GL code", 0), ("cost_center", "Cost center", 0), ("bu", "BU", 12), ("obj", "Object", 6),
              ("sub", "Subsidiary", 8), ("sbl", "Subledger", 8), ("sblt", "Subledger type", 1)]  # fmt: skip
TAX_CODES = ["V", "C", "B", "E", ""]


# The query of the page that fills the tax areas card from JD Edwards' tax areas, for the person to save or not
FILL_QUERY = ("tax_areas", "jde")


def filled_areas(store: Store, js: jde_settings.JdeSettings) -> jde_tax_areas.AreasFilled | None:
    """The tax areas card filled from JD Edwards' tax areas as loaded ("Use JD Edwards' tax areas"), shown with what
    it changes and leaves, saved only by Save the tax areas; None with no tax areas loaded."""
    if not js.tax_areas:
        return None
    qst = store.tax_treatments()["QST"].treatment == RECOVERABLE
    return jde_tax_areas.filled_from_jde(js, qst)


def placeholder_areas(js: jde_settings.JdeSettings, fill: jde_tax_areas.AreasFilled | None) -> list[str]:
    """The provinces whose tax area in the boxes (``fill``'s when it fills one) is still the name a new set-up starts
    with (``jde_settings.default_tax_map``): only they are said to be placeholders (B-3404); never one of JD Edwards'
    tax areas as loaded, which is the company's own (B-3577)."""
    first = jde_settings.default_tax_map()
    shown = {p: fill.tax_map.get(p, area.tax_area) if fill else area.tax_area for p, area in js.tax_map.items()}
    return [p for p in PROVINCES if p in shown and p in first and shown[p] == first[p].tax_area
            and shown[p].strip().upper() not in js.tax_areas]  # fmt: skip


def area_offers(js: jde_settings.JdeSettings) -> dict[str, Any]:
    """The areas of JD Edwards' tax areas as loaded offered beside each box of the tax areas card: a province's and
    its PST use box's, its own first and never another province's (``jde_tax_areas.own_first``)."""
    on = dt.date.today()
    eras = jde_tax_areas.in_force(js, on)  # (each area's dates read once for both: B-3531)
    offers = jde_tax_areas.offered_areas(js, on, eras=eras)
    offers["use"] = jde_tax_areas.own_first(offers["use"], js)
    return {**offers, "province": jde_tax_areas.own_first(jde_tax_areas.province_offers(js, on, eras=eras), js)}


ELSEWHERE_SAVED = ("{where}: {area}'s description in JD Edwards' tax areas names {named}, not {province}: JD Edwards "
                   "credits the tax to the area's own authorities, so check it is {province}'s.")  # fmt: skip


def named_elsewhere_said(was: jde_settings.JdeSettings, new: jde_settings.JdeSettings) -> list[str]:
    """A line for each province's box and PST use box saved with another area than before whose description names
    other provinces only (``jde_tax_areas.named_elsewhere``, by the tax areas loaded, read with ``was``): a warning,
    never a refusal."""
    boxes = [(p, p, was.tax_map[p].tax_area if p in was.tax_map else "", area.tax_area)
             for p, area in new.tax_map.items()]  # fmt: skip
    boxes += [(p, f"{p} PST use tax area", was.pst_use_tax_areas.get(p, ""), area)
              for p, area in new.pst_use_tax_areas.items()]  # fmt: skip
    said = []
    for province, where, before, area in boxes:
        if area and area != before and (named := jde_tax_areas.named_elsewhere(area, province, was)):
            said.append(ELSEWHERE_SAVED.format(where=where, area=area, named=" and ".join(named), province=province))
    return said


def jde_context(store: Store, query: Any = None) -> dict[str, Any]:
    js = jde_settings.load(store)
    query = query or {}
    fill = filled_areas(store, js) if query.get(FILL_QUERY[0]) == FILL_QUERY[1] else None
    names = {v["vendor_key"]: v["display_name"] for v in store.master_vendors()}
    order = [*PROVINCES, OUTSIDE_CANADA]
    return {
        "js": js,
        "header_fields": HEADER_FIELDS,
        "more_fields": MORE_FIELDS,
        "choices": CHOICES,
        "gl_dates": jde_settings.GL_DATES,
        "closed_periods": jde_settings.CLOSED_PERIODS,
        "remarks": jde_settings.REMARKS,
        "po_charges": jde_settings.PO_CHARGES,
        "retainage_taxes": jde_settings.RETAINAGE_TAXES,
        "po_match_to": jde_settings.PO_MATCH_TO,
        "receipts_none": jde_settings.receipts_none_said() if jde_settings.receipts_none(store) else "",
        "po_none": jde_settings.po_none_said() if jde_settings.po_none(store) else "",
        "currencies": ", ".join(js.currencies),
        "po_closed_statuses": ", ".join(js.po_closed_statuses),
        "po_approval_statuses": ", ".join(js.po_approval_statuses),
        "po_subcontract_types": ", ".join(js.po_subcontract_types),
        "extras": ", ".join(f"{k}={v}" for k, v in js.po_extra_columns.items()),
        "bank_rows": bank_rows(store, js),
        "gl_columns": GL_COLUMNS,
        "gl_rows": [vars(m) for m in js.gl_map],
        "tax_rows": [
            {
                "province": p,
                "shown": "—" if p == OUTSIDE_CANADA else p,
                "name": province_label(p),
                "tax_area": fill.tax_map.get(p, js.tax_map[p].tax_area) if fill else js.tax_map[p].tax_area,
                "code": js.tax_map[p].code,
            }
            for p in order
            if p in js.tax_map
        ],
        "tax_codes": TAX_CODES,
        "tax_placeholders": placeholder_areas(js, fill),
        "provinces_count": len(PROVINCES),
        # the areas of JD Edwards' tax areas as loaded that can be each setting below: offered, never set alone
        # (each province's own first, never another's: the split the fill uses)
        "area_offers": area_offers(js),
        "offers_shown": jde_tax_areas.SHOWN,  # (the first few beside a box, the others counted: B-3370)
        "fill": fill,  # "Use JD Edwards' tax areas": the boxes filled, not saved
        "fill_query": "=".join(FILL_QUERY),
        "gst_only_value": fill.gst_only if fill else js.gst_only_area,
        "use_rows": [
            {
                "province": p,
                "name": province_label(p),
                "tax_area": (fill.use if fill else js.pst_use_tax_areas).get(p, ""),
            }
            for p in jde_settings.PST_PROVINCES
        ],
        # The meals' tax areas (D-372): Quebec's meals never go on one (two taxes on its area, J-04)
        "meals_rows": [
            {"province": p, "name": province_label(p), "tax_area": (fill.meals if fill else js.meals_areas).get(p, "")}
            for p in PROVINCES
            if p != "QC"
        ],
        "company_rows": company_rows(store, js),
        "company_values": company_values(store, js),
        "us_tax": us_tax_context(store, js),
        "an8_rows": [{"vendor": names.get(k, k), "an8": a} for k, a in js.an8_overrides.items()],
        # The payment terms table (D-91): the examples, pre-filled and not in use, until the pilot tester saves it.
        "terms_examples": not js.terms_codes,
        "terms_rows": [
            {"terms": k, "code": c} for k, c in (js.terms_codes or jde_settings.EXAMPLE_TERMS_CODES).items()
        ],
        "checklist": minimd.render(checklist(placeholder_areas(js, fill))),
        "worksheet_labels": {**jde_worksheet.RETIRED, **{q.id: q.question for q in jde_worksheet.QUESTIONS}},
        "api": api_context(store),
        "gl_map_spec": GL_MAP,
        "worksheet_spec": JDE_WORKSHEET,
        "gl_map_look": _gl_map_look(query.get("gl_map")) if query.get("gl_map") else None,
        "worksheet_look": _worksheet_look(js, query.get("worksheet")) if query.get("worksheet") else None,
        "posting": posting_context(store),
    }


# The posting edit codes the page offers as tick boxes, what each requires (D-268); any other is typed.
POSTING_CODES = (("L", "a subledger and its type are required on the line"),
                 ("U", "units are required on the line"),
                 ("X", "the line's subledger is left blank"))  # fmt: skip


def posting_context(store: Store) -> dict[str, Any]:
    """The accounts AP posts to (D-268, D-269, D-272): the posting edit codes it may post to besides blank (the ticked
    ones and the others), the codes of the chart no setting decides and JD Edwards' list does not have (each with its
    accounts: closed until a person decides), those decided never to post to, the control accounts the past coding
    gives (each object and what it is), the patterns never offered a person typed, and the companies in the pilot
    (with report 9's, to pick from)."""
    settings = store.chart_settings()
    ticked = [code for code, _ in POSTING_CODES]
    counts = store.chart_edit_counts() if store.has_chart() else {}
    return {"codes": POSTING_CODES, "ticked": [c for c in settings.postable_codes if c in ticked],
            "others": ", ".join(c for c in settings.postable_codes if c and c not in ticked),
            "undecided": [{"code": c, "accounts": counts[c]} for c in settings.undecided(counts)],
            "closed": [{"code": c, "accounts": counts.get(c, 0)} for c in settings.closed_codes],
            "control": [{"object": obj, "said": said} for obj, said in settings.control],
            "never_offered": ", ".join(settings.never_offered), "chart": store.has_chart(),
            "pilot": ", ".join(settings.pilot), "fill_usual": settings.fill_usual_account,
            "companies": [{"code": c.code, "name": c.name} for c in companies.companies(store).values()]}  # fmt: skip


def company_rows(store: Store, js: jde_settings.JdeSettings) -> list[dict[str, str]]:
    """With several of JD Edwards' companies (D-267): each with its Canadian tax checks as worked out from report 9
    and why ("CA and CAD", "currency USD", "no country"), and Settings' choice ("auto", "on" or "off"); [] with one."""
    table = companies.companies(store)
    if len(table) < 2:
        return []
    rows = []
    for code, c in table.items():
        checked, why = companies.worked_out(c)
        rows.append({"code": code, "name": c.name, "currency": c.currency or "—", "country": c.country or "—",
                     "worked_out": f"{'checked' if checked else 'not checked'} ({why})",
                     "choice": js.company_tax.get(code, companies.AUTO)})  # fmt: skip
    return rows


def us_tax_context(store: Store, js: jde_settings.JdeSettings) -> dict[str, Any]:
    """The US sales and use tax card (D-312): how every US company's tax is keyed, each company not checked for
    Canadian tax with why and its own choice ("" as for every one), the sales and use tax codes and the use tax rates
    as typed ("AREA = rate", a line each); no ``rows`` with one company or none of them US."""
    table = companies.companies(store)
    rows = []
    for code, c in table.items() if len(table) > 1 else ():
        checked, why = companies.canadian(store, code)
        if not checked:
            rows.append({"code": code, "name": c.name, "why": why, "choice": js.company_us_tax.get(code, "")})
    rates = "\n".join(f"{area} = {rate:g}" for area, rate in sorted(js.use_tax_rates.items()))
    return {"rows": rows, "modes": jde_settings.US_TAX, "choice": js.us_tax, "sales_code": js.sales_tax_code,
            "use_code": js.use_tax_code, "rates": rates}  # fmt: skip


NOT_LISTED = "(not in report 9 now)"  # a company with values of its own report 9 no longer lists


def company_values(store: Store, js: jde_settings.JdeSettings) -> list[dict[str, Any]]:
    """With several of JD Edwards' companies (D-301): each with its own open period, default and header business units
    and, for each bank account in use, its G/L bank account (VLGLBA), then any code mapped that is no longer one, as
    kept ("" where it takes Settings' value); [] with one, unless a company has values of its own: they key its
    vouchers, so they stay shown, a company report 9 no longer lists too (D-322)."""
    table = {code: c.name for code, c in companies.companies(store).items()}
    if len(table) < 2 and not js.company_values:
        return []
    table.update({code: NOT_LISTED for code in js.company_values if code not in table})
    accounts = bank_rows(store, jde_settings.JdeSettings())  # (each bank account in use, none mapped)
    rows = []
    for code, name in table.items():
        own = js.company_values.get(code, {})
        mapped = {k.upper(): v for k, v in (own.get("bank_glba") or {}).items()}
        banks = [{"code": a["code"], "glba": mapped.pop(a["code"].upper(), "")} for a in accounts]
        banks += [{"code": k, "glba": v} for k, v in mapped.items()]
        rows.append({"code": code, "name": name, **{k: own.get(k, "") for k in jde_settings.COMPANY_OWN},
                     "banks": banks})  # fmt: skip
    return rows


def _company_values(form: Any) -> dict[str, dict[str, Any]] | str:
    """The companies' own values posted (``company_values``' table), as ``JdeSettings.company_values`` keeps them; the
    problem in words when a date or a business unit can't be one."""
    given: dict[str, dict[str, Any]] = {}
    columns = {name: form.getlist(f"cv_{name}") for name in jde_settings.COMPANY_OWN}
    for i, code in enumerate(str(c).strip() for c in form.getlist("cv_company")):
        own = {name: str(values[i] if i < len(values) else "").strip() for name, values in columns.items()}
        for name, said in (("open_from", "first day"), ("open_to", "last day")):
            try:
                own[name] = dt.date.fromisoformat(own[name]).isoformat() if own[name] else ""
            except ValueError:
                return f"Give company {code}'s open period's {said} as a date (YYYY-MM-DD), or leave it blank."
        if any(len(own[name]) > 12 for name in ("default_bu", "header_bu")):
            return f"Company {code}'s business units are 12 characters at most."
        given[code] = own
    for company, bank, glba in zip(form.getlist("cv_glba_company"), form.getlist("cv_glba_code"),
                                   form.getlist("cv_glba"), strict=False):  # fmt: skip
        given.setdefault(str(company).strip(), {}).setdefault("bank_glba", {})[str(bank).strip()] = str(glba).strip()
    return jde_settings.clean_company_values(given)


def api_context(store: Store) -> dict[str, Any]:
    """What the API connection card shows (never the password)."""
    cfg = jde_ais.load(store)
    usable, note = jde_ais.status(cfg, page_meta(store, "exports").title)
    synced = jde_sync.state(store)
    own, copy_path = jde_ais.mapping_paths()
    return {
        "cfg": cfg, "usable": usable, "note": note, "auth_modes": jde_ais.AUTH_MODES,
        "tested": jde_ais.last_test(store),
        "synced_at": str(synced.get("at") or "")[:16].replace("T", " "),
        "tried_at": str(synced.get("tried") or "")[:16].replace("T", " "),
        "report": jde_sync.report_lines(synced.get("report") or {}), "mapping": str(copy_path or own),
        "mapping_copy": copy_path is not None,
    }  # fmt: skip


def bank_rows(store: Store, js: jde_settings.JdeSettings) -> list[dict[str, str]]:
    """Each bank account in use, with its G/L bank account (VLGLBA), then any code mapped that is no longer one."""
    from ap_coder.coding import banks

    mapped = {k.upper(): v for k, v in js.bank_glba.items()}
    rows = [{"code": a["code"], "label": banks.label(a), "glba": mapped.pop(a["code"].upper(), "")}
            for a in store.bank_accounts(active_only=True)]  # fmt: skip
    rows += [{"code": c, "label": f"{c} (not one of your bank accounts in use)", "glba": v} for c, v in mapped.items()]
    return rows


def copy(js: jde_settings.JdeSettings) -> jde_settings.JdeSettings:
    return jde_settings.JdeSettings.from_json(js.to_json())


@router.post("/settings/jde")
async def save_general(request: Request) -> JSONResponse:
    form = await posted_form(request)
    return await run_in_threadpool(_save_general, request, form)


@one_connection
def _save_general(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)

    def text(name: str) -> str:
        return str(form.get(name) or "").strip()

    new = copy(jde_settings.load(store))
    for name, _, _, _ in HEADER_FIELDS + MORE_FIELDS:
        setattr(new, name, text(name).upper() if name in UPPER else text(name))
    new.currencies = [c.strip().upper() for c in text("currencies").replace(";", ",").split(",") if c.strip()]
    for name, label, choices, _ in CHOICES:
        value = text(name)
        if value not in choices:
            return refuse(f"Choose one of the options for {label}.")
        setattr(new, name, value)
    if text("gl_date") not in jde_settings.GL_DATES:
        return refuse("Choose the G/L date.")
    new.gl_date = text("gl_date")
    # The open period and the API's waits (D-182): a form without them keeps them.
    for name, label in (("open_from", "the open period's first day"), ("open_to", "the open period's last day")):
        if name in form:
            try:
                setattr(new, name, dt.date.fromisoformat(text(name)).isoformat() if text(name) else "")
            except ValueError:
                return refuse(f"Give {label} as a date (YYYY-MM-DD), or leave it blank.")
    if "closed_period" in form:
        if text("closed_period") not in jde_settings.CLOSED_PERIODS:
            return refuse("Choose what is done with a G/L date in a closed period.")
        new.closed_period = text("closed_period")
    if "po_charges" in form:  # a PO-matched voucher's charge not on the PO (D-265)
        if text("po_charges") not in jde_settings.PO_CHARGES:
            return refuse("Choose what is done with a charge not on the purchase order.")
        account = text("po_charge_account")
        parts = account.split(".")
        if text("po_charges") == jde_settings.CHARGES_GL and not (
            2 <= len(parts) <= 3 and all(parts) and " " not in account
            and len(parts[0]) <= chart.BU_MOST and len(parts[1]) <= chart.OBJECT_MOST
            and len(parts[-1]) <= (chart.SUBSIDIARY_MOST if len(parts) == 3 else chart.OBJECT_MOST)
        ):  # fmt: skip
            return refuse("Give the account charges not on the purchase order go to as JD Edwards writes it: business "
                          "unit.object.subsidiary, e.g. 0021061010.7420.4207.")  # fmt: skip
        new.po_charges, new.po_charge_account = text("po_charges"), account
    if "retainage_tax" in form:  # a subcontract's progress billing's tax base (D-273)
        if text("retainage_tax") not in jde_settings.RETAINAGE_TAXES:
            return refuse("Choose what Voucher Match works a subcontract row's tax out on.")
        new.retainage_tax = text("retainage_tax")
    if "po_match_to" in form:  # 2-way or 3-way (D-281)
        if text("po_match_to") not in jde_settings.PO_MATCH_TO:
            return refuse("Choose what an invoice on a purchase order is matched to.")
        new.po_match_to = text("po_match_to")
    # A company's own PO line statuses: that close a line (gate PO-LIN-27), that wait for an approval (PO_ON_HOLD)
    for name in ("po_closed_statuses", "po_approval_statuses"):
        if name in form:
            if any(not re.fullmatch(r"\d{3}", w) for w in re.split(r"[\s,;]+", text(name)) if w):
                return refuse("Give each PO line status as JD Edwards writes it, three digits (980), separated by "
                              "commas.")  # fmt: skip
            # (emptied: its default, JD Edwards' 980 for the closing ones, B-3093)
            setattr(new, name, jde_settings.line_statuses(text(name)) or getattr(jde_settings.JdeSettings(), name))
    if "po_subcontract_types" in form:  # the order types of subcontracts, holding back retainage (OS: JD Edwards')
        if any(not re.fullmatch(r"[A-Za-z0-9]{2}", w) for w in re.split(r"[\s,;]+", text("po_subcontract_types")) if w):
            return refuse("Give each order type of subcontracts as JD Edwards writes it, two characters (OS), "
                          "separated by commas.")  # fmt: skip
        # (emptied: JD Edwards' OS again)
        new.po_subcontract_types = jde_settings.order_types(text("po_subcontract_types")) or [jde_settings.SUBCONTRACT]
    if "remarks" in form:  # (D-210)
        if text("remarks") not in jde_settings.REMARKS:
            return refuse("Choose what the remarks carry.")
        new.remarks = text("remarks")
    waits = (("voucher_timeout", "a voucher's wait", 1, 900), ("post_minutes", "a posting run's time", 1, 1440),
             ("resend_minutes", "the wait before sending a lost one again", 0, 1440))  # fmt: skip
    for name, label, low, high in waits:
        if name in form:
            try:
                value = float(text(name))
            except ValueError:
                value = -1.0
            if not low <= value <= high:
                return refuse(f"Give {label} as a number from {low} to {high}.")
            setattr(new, name, value)
    least = new.voucher_timeout + jde_settings.RESEND_MARGIN  # JD Edwards may still be making a voucher (D-182)
    if ("resend_minutes" in form or "voucher_timeout" in form) and new.resend_minutes * 60 < least:
        return refuse(f"Give the wait before sending a lost one again as at least {least / 60:g} minutes: a "
                      f"voucher's wait ({new.voucher_timeout:g} seconds) and {jde_settings.RESEND_MARGIN:g} seconds "
                      "more, as JD Edwards may still be making it then.")  # fmt: skip
    for name in TOGGLES:
        setattr(new, name, str(form.get(name) or "") in ("1", "on", "true"))
    new.default_bu = text("default_bu")
    pairs = {}
    for part in text("extras").split(","):
        name, _, value = part.partition("=")
        if name.strip():
            pairs[name.strip().upper()] = value.strip()
    new.po_extra_columns = pairs
    if form.getlist("bank_code"):  # one box per bank account (B-684); a form without them keeps the mapping
        codes, values = form.getlist("bank_code"), form.getlist("bank_glba")
        new.bank_glba = {str(c).strip().upper(): str(values[i] if i < len(values) else "").strip()
                         for i, c in enumerate(codes)
                         if str(c).strip() and str(values[i] if i < len(values) else "").strip()}  # fmt: skip
    if form.getlist("cv_company"):  # each company's own (D-301); a form without the table keeps them
        own = _company_values(form)
        if isinstance(own, str):
            return refuse(own)
        new.company_values = own
    problems = jde_settings.settings_problems(new)
    if problems:
        return refuse(" ".join(problems))
    changed = jde_settings.save(store, new, actor=reviewer())
    return done(request, URL, "JD Edwards settings saved." if changed else "Nothing changed.")


@router.post("/settings/jde/gl-map")
async def save_gl_map(request: Request) -> JSONResponse:
    form = await posted_form(request)
    return await run_in_threadpool(_save_gl_map, request, form)


@one_connection
def _save_gl_map(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    columns = {name: [str(v).strip() for v in form.getlist(name)] for name, _, _ in GL_COLUMNS}
    count = len(columns["gl_code"])
    if any(len(values) != count for values in columns.values()):
        return refuse("The mapping table arrived incomplete: reload the page and try again.")
    rows = [jde_settings.GlMap(**{name: columns[name][i] for name in columns}) for i in range(count)]
    new = copy(jde_settings.load(store))
    new.gl_map = [r for r in rows if r.gl_code]
    changed = jde_settings.save(store, new, actor=reviewer())
    return done(request, URL + "#gl-map",
                f"{ui.plural(len(new.gl_map), 'mapping row')} saved." if changed else "Nothing changed.")  # fmt: skip


# --- The GL map's file: uploaded, shown, imported ------------------------------------------------------------------


def _gl_map_read(token: str) -> tuple[dict[str, Any], list[jde_accounts.GlMap]]:
    """The uploaded GL map as the page shows it, nothing kept (its name, rows, header check, first rows and why it is
    not imported: "" when it can be) and the mapping rows it gives. ``SheetError`` when the upload is gone."""
    upload, df, _sheets = read_upload(token)
    columns = [str(c) for c in df.columns]
    check = import_specs.check(GL_MAP, columns)
    rows = jde_accounts.gl_map_from_records(df.to_dict("records")) if check.ok else []
    # (JD Edwards' own reports: on JD Edwards files only, B-2463)
    problem = jde_refusal(first_rows(df)) or check.problem() or ("" if len(df) else NO_ROWS)
    if not problem and not rows:
        problem = "No row has a GL code: nothing would be imported."
    head = [columns, *df.head(import_specs.PREVIEW_ROWS).values.tolist()]
    look = {"token": token, "name": upload.name, "count": len(df), "spec": GL_MAP, "check": check, "kept": len(rows),
            "problem": problem, "sample": import_specs.preview(head, 0, check.found.values())}  # fmt: skip
    return look, rows


def _gl_map_look(token: str) -> dict[str, Any]:
    try:
        return _gl_map_read(token)[0]
    except SheetError as exc:
        return {"problem": str(exc)}


@router.post("/settings/jde/gl-map/upload")
async def upload_gl_map(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    """Keep the uploaded mapping for the page to show (an hour, ``files.keep_upload``): nothing is imported yet."""
    if not (file.filename or "").lower().endswith((".csv", ".xlsx", ".xls")):
        return refuse("Upload a CSV or Excel file (GL code, Cost center, BU, Object, Subsidiary).")
    token, problem = await receive_sheet(file)  # never read whole, however large (B-1401)
    if problem:
        return refuse(problem)
    return done(request, f"{URL}?gl_map={token}#gl-map")


@router.post("/settings/jde/gl-map/import")
async def import_gl_map(request: Request, token: str = Form(""), replace: str = Form("")) -> JSONResponse:
    return await run_in_threadpool(_import_gl_map, request, token, replace)


@one_connection
def _import_gl_map(request: Request, token: str, replace: str) -> JSONResponse:
    store = get_store(request)
    try:
        look, rows = _gl_map_read(token)
    except SheetError as exc:  # already a whole sentence
        return refuse(str(exc))
    if look["problem"]:  # (a file without its GL code column: never imported)
        return refuse(look["problem"])
    new = copy(jde_settings.load(store))
    kept = [] if replace in ("1", "on", "true") else new.gl_map
    keys = {(r.gl_code.upper(), r.cost_center.upper()) for r in rows}
    new.gl_map = [m for m in kept if (m.gl_code.upper(), m.cost_center.upper()) not in keys] + rows
    jde_settings.save(store, new, actor=reviewer())
    drop_upload(token)
    updated = len(keys & {(m.gl_code.upper(), m.cost_center.upper()) for m in kept})
    return done(request, URL + "#gl-map", f"Loaded: {len(rows) - updated} added, {updated} updated.")


@router.post("/settings/jde/tax-map")
async def save_tax_map(request: Request) -> JSONResponse:
    form = await posted_form(request)
    return await run_in_threadpool(_save_tax_map, request, form)


@one_connection
def _save_tax_map(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    new = copy(jde_settings.load(store))
    provinces = [str(p) for p in form.getlist("province")]
    areas = [str(a).strip().upper() for a in form.getlist("tax_area")]
    codes = [str(c).strip().upper() for c in form.getlist("code")]
    if not (len(provinces) == len(areas) == len(codes)):
        return refuse("The tax area table arrived incomplete: reload the page and try again.")
    for province, area, code in zip(provinces, areas, codes, strict=True):
        if province not in new.tax_map:
            continue
        if code not in TAX_CODES:
            return refuse(f"The code for {province} must be V, C, B, E or blank (U, the use tax code, goes with a "
                          "PST province's use tax area: PST not charged, on this card).")  # fmt: skip
        new.tax_map[province] = jde_settings.TaxArea(area[:10], code)
    # The PST use tax areas (code U, D-362): a PST province's area that holds its PST alone, or blank.
    uses = [str(p) for p in form.getlist("use_province")]
    use_areas = [str(a) for a in form.getlist("use_area")]
    if len(uses) != len(use_areas):
        return refuse("The tax area table arrived incomplete: reload the page and try again.")
    if uses:
        new.pst_use_tax_areas = jde_settings.use_tax_areas(dict(zip(uses, use_areas, strict=True)))
    meals = [str(p) for p in form.getlist("meals_province")]  # the meals' tax areas (D-372)
    meals_areas = [str(a) for a in form.getlist("meals_area")]
    if len(meals) != len(meals_areas):
        return refuse("The tax area table arrived incomplete: reload the page and try again.")
    if meals:
        new.meals_areas = jde_settings.province_areas(dict(zip(meals, meals_areas, strict=True)), PROVINCES)
    if "gst_only_area" in form:  # the GST-only tax area (D-368)
        new.gst_only_area = jde_settings.area_name(str(form.get("gst_only_area") or ""))
    # With several companies (D-267): each one's Canadian tax checks, as worked out or turned on or off.
    chosen = dict(zip([str(c) for c in form.getlist("company")], [str(c) for c in form.getlist("company_tax")],
                      strict=False))  # fmt: skip
    if chosen:
        new.company_tax = {code: choice for code, choice in chosen.items() if choice in (companies.ON, companies.OFF)}
    elsewhere = named_elsewhere_said(jde_settings.load(store), new)
    changed = jde_settings.save(store, new, actor=reviewer())
    if not changed:
        return done(request, URL + "#tax-map", "Nothing changed.")
    return done(request, URL + "#tax-map", "Tax areas saved.", *(flash_message(w, "warn") for w in elsewhere))


@router.post("/settings/jde/us-tax")
async def save_us_tax(request: Request) -> JSONResponse:
    """The US sales and use tax card (D-312): how a US company's tax is keyed, for every one and each its own; the
    sales and use tax explanation codes (one or two letters or digits, none of the Canadian taxes' codes, not the
    same); the use tax rates, "tax area = rate" a line (a percent under 100)."""
    form = await posted_form(request)
    return await run_in_threadpool(_save_us_tax, request, form)


_RATE_LINE = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*[=:]?\s*(\d{1,2}(?:[.,]\d{1,4})?)\s*%?\s*")


@one_connection
def _save_us_tax(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    new = copy(jde_settings.load(store))
    chosen = str(form.get("us_tax") or "").strip()
    if chosen not in jde_settings.US_TAX:
        return refuse("Choose how a US company's tax is keyed.")
    own = dict(zip([str(c).strip() for c in form.getlist("us_company")],
                   [str(c).strip() for c in form.getlist("us_company_tax")], strict=False))  # fmt: skip
    if any(choice not in ("", *jde_settings.US_TAX) for choice in own.values()):
        return refuse("Choose how each company's tax is keyed.")
    codes = {}
    for name, what in (("sales_tax_code", "sales tax"), ("use_tax_code", "use tax")):
        code = str(form.get(name) or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{1,2}", code) or code in TAX_CODES:
            return refuse(f"Give the {what} explanation code as JD Edwards has it: one or two letters or digits, not "
                          "V, C, B or E (the Canadian taxes' codes).")  # fmt: skip
        codes[name] = code
    if codes["sales_tax_code"] == codes["use_tax_code"]:
        return refuse("The sales tax and the use tax codes must differ.")
    rates: dict[str, float] = {}
    for line in str(form.get("use_tax_rates") or "").splitlines():
        if not line.strip():
            continue
        found = _RATE_LINE.fullmatch(line)
        if not found:
            return refuse(f"“{line.strip()}” is no tax area and rate: write one a line, the tax area then its rate "
                          "in percent, e.g. WA-SPOKANE = 9.1.")  # fmt: skip
        if len(found.group(1)) > 10:
            return refuse(f"Tax area {found.group(1).upper()} is longer than JD Edwards' 10 characters (VLTXA1).")
        rates[found.group(1).upper()] = float(found.group(2).replace(",", "."))
    new.us_tax, new.sales_tax_code, new.use_tax_code = chosen, codes["sales_tax_code"], codes["use_tax_code"]
    new.company_us_tax = {companies.company_code(c): v for c, v in own.items() if v and companies.company_code(c)}
    new.use_tax_rates = jde_settings.clean_rates(rates)
    changed = jde_settings.save(store, new, actor=reviewer())
    return done(request, URL + "#us-tax", "US sales and use tax saved." if changed else "Nothing changed.")


@router.post("/settings/jde/terms")
async def save_terms(request: Request) -> JSONResponse:
    """The payment terms table (D-91): each row's terms are kept by what they mean ("30 days" and "N30" are "Net 30"),
    so two rows meaning the same are refused, as are terms AP Coder can't read; a row without terms or a code is
    dropped. ``default_terms_code``: the code for terms not in the table (blank: E1 takes the supplier's own)."""
    form = await posted_form(request)
    return await run_in_threadpool(_save_terms, request, form)


@one_connection
def _save_terms(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    terms = [str(t).strip() for t in form.getlist("terms")]
    codes = [str(c).strip().upper() for c in form.getlist("terms_code")]
    if len(terms) != len(codes):
        return refuse("The payment terms table arrived incomplete: reload the page and try again.")
    table: dict[str, str] = {}
    for printed, code in zip(terms, codes, strict=True):
        if not printed or not code:
            continue
        key = terms_key(printed)
        if not key:
            return refuse(f"“{printed}” are not payment terms AP Coder reads: type them as on an invoice, e.g. Net 30 "
                          "or 2/10 Net 30.")  # fmt: skip
        if key in table:
            return refuse(f"Two rows mean {key}: keep one.")
        if len(code) > jde_voucher.PTC_WIDTH:
            return refuse(f"The code for {key} must be {jde_voucher.PTC_WIDTH} characters or fewer (VLPTC).")
        table[key] = code
    default = str(form.get("default_terms_code") or "").strip().upper()
    if len(default) > jde_voucher.PTC_WIDTH:
        return refuse(f"The default code must be {jde_voucher.PTC_WIDTH} characters or fewer (VLPTC).")
    new = copy(jde_settings.load(store))
    new.terms_codes, new.payment_terms_code = table, default
    changed = jde_settings.save(store, new, actor=reviewer())
    return done(request, URL + "#terms",
                f"{ui.plural(len(table), 'payment terms row')} saved." if changed else "Nothing changed.")  # fmt: skip


@router.post("/settings/jde/an8")
async def save_an8(request: Request) -> JSONResponse:
    form = await posted_form(request)
    return await run_in_threadpool(_save_an8, request, form)


@one_connection
def _save_an8(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)
    vendors = [str(v).strip() for v in form.getlist("vendor")]
    numbers = [str(a).strip() for a in form.getlist("an8")]
    if len(vendors) != len(numbers):
        return refuse("The address number table arrived incomplete: reload the page and try again.")
    new = copy(jde_settings.load(store))
    new.an8_overrides = {vendor_key(v): a[:8] for v, a in zip(vendors, numbers, strict=True) if vendor_key(v) and a}
    changed = jde_settings.save(store, new, actor=reviewer())
    return done(request, URL + "#an8", "Address numbers saved." if changed else "Nothing changed.")


@router.post(URL + "/posting")
def save_posting(request: Request, code: list[str] = Form([]), other_codes: str = Form(""),  # noqa: B008
                 never_offered: str = Form(""), closed: list[str] = Form([]),  # noqa: B008
                 pilot_companies: str = Form(""), fill_usual_account: str = Form("")) -> JSONResponse:  # fmt: skip
    """The posting edit codes AP may post to besides blank (L, U and X ticked by default, D-268; others typed), those
    decided never to post to (``closed``: ticked "Leave closed", D-272), the control accounts and others never offered
    (D-269), the companies in the pilot (D-272) and whether a line whose business unit alone is unknown is filled as
    a guess (``ChartSettings.fill_usual_account``, off unless ticked): the chart's settings, as ``chart settings``
    saves them on the command line, the change kept in the activity log."""
    store = get_store(request)
    codes = [c for c in (*code, *other_codes.replace(",", " ").split()) if c.strip()]
    closed_codes = [c.strip().upper() for c in closed if c.strip() and c.strip().upper() not in
                    {x.upper() for x in codes}]  # fmt: skip
    typed = {"postable_codes": ", ".join(codes) or chart.BLANK_ONLY, "never_offered": never_offered,
             "closed_codes": ", ".join(closed_codes), "pilot_companies": pilot_companies,
             "fill_usual_account": "on" if fill_usual_account == "on" else "off"}  # fmt: skip
    wanted = chart.ChartSettings.read({**store.chart_settings().saved(), **typed})
    try:
        changed = store.save_chart_settings(wanted, actor=reviewer())
    except ValueError as exc:
        return refuse(f"Not saved: {exc}")
    return done(request, URL + "#posting", "The accounts AP posts to were saved." if changed else "Nothing changed.")


# --- The worksheet for the JDE team -----------------------------------------------------------------------------


@router.get("/settings/jde/worksheet.xlsx")
def jde_worksheet_download(request: Request) -> Response:
    """Every question AP Coder needs the JDE team to answer, what it uses now, and a column for the answers."""
    store = get_store(request)
    js, lookup = jde_settings.load(store), store.vendor_ids()
    data = jde_worksheet.build(
        js, store.list_accounts("gl_accounts"), store.vendor_summaries(),
        lambda name: jde_accounts.resolve_an8({"vendor_name": name}, lookup, js),
    )  # fmt: skip
    return download(data, "AP Coder - questions for the JDE team.xlsx", XLSX)


WORKSHEET_MOST = 10_000_000  # bytes: AP Coder's worksheet is some 30 KB


def _worksheet_head(content: bytes) -> tuple[list[list[str]], str]:
    """(the worksheet's Questions sheet, its rows as text; "") or ([], why it cannot be read): a workbook that unzips
    to too much is not opened (W2-01), nor one that is not AP Coder's worksheet."""
    import openpyxl

    if triage.sheet_unzips_too_big(content):
        return [], jde_worksheet.TOO_LARGE
    try:
        book = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception:  # noqa: BLE001 - not an Excel file, or damaged
        return [], jde_worksheet.NOT_A_WORKBOOK if content else jde_worksheet.EMPTY_FILE
    try:
        if "Questions" not in book.sheetnames:
            return [], "This is not AP Coder's JDE worksheet (it has no Questions sheet)."
        cells = book["Questions"].iter_rows(values_only=True)
        rows = [["" if c is None else str(c).strip() for c in row] for row in cells]
    finally:
        book.close()
    return rows, ""


def _worksheet_read(js: jde_settings.JdeSettings, token: str) -> tuple[dict[str, Any], Any]:
    """The uploaded worksheet as the page shows it, nothing applied (its header check, first rows, the answers it
    would apply and the ones it cannot use; why it is not imported, "" when it can be), and ``jde_worksheet.read``'s
    result (None when it is not read)."""
    upload = get_upload(token)
    if upload is None:
        return {"problem": GONE}, None
    rows, problem = _worksheet_head(upload.content)
    check = import_specs.check(JDE_WORKSHEET, rows[0] if rows else [])
    look = {"token": token, "name": upload.name, "count": max(len(rows) - 1, 0), "spec": JDE_WORKSHEET,
            "check": check if rows else None, "problem": problem or check.problem(),
            "sample": import_specs.preview(rows, 0, check.found.values()) if rows else None}  # fmt: skip
    if look["problem"]:
        return look, None
    result = jde_worksheet.read(upload.content, js)
    return {**look, "changes": result.changes, "unused": result.problems}, result


def _worksheet_look(js: jde_settings.JdeSettings, token: str) -> dict[str, Any]:
    return _worksheet_read(js, token)[0]


@router.post("/settings/jde/worksheet/upload")
async def jde_worksheet_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    """Keep the JDE team's worksheet for the page to show what it would apply (an hour): nothing is applied yet."""
    content = await file.read(WORKSHEET_MOST + 1)
    if len(content) > WORKSHEET_MOST:
        return refuse("This file is larger than 10 MB: it is not AP Coder's worksheet.")
    problem = (await run_in_threadpool(_worksheet_head, content))[1]
    if problem:
        return refuse(problem)
    token = keep_upload(file.filename or "worksheet.xlsx", content)
    return done(request, f"{URL}?worksheet={token}#worksheet")


@router.post("/settings/jde/worksheet")
async def jde_worksheet_import(request: Request, token: str = Form("")) -> JSONResponse:
    """Apply the JDE team's answers; say what changed and what could not be used."""
    return await run_in_threadpool(_jde_worksheet_import, request, token)


@one_connection
def _jde_worksheet_import(request: Request, token: str) -> JSONResponse:
    store = get_store(request)
    look, result = _worksheet_read(jde_settings.load(store), token)
    if result is None:  # (gone, or without its ID or answer column: never applied)
        return refuse(look["problem"])
    if not result.changes and result.problems:
        return refuse(" ".join(result.problems[:5]))
    if result.changes:
        jde_settings.save(store, result.settings, reviewer())
    drop_upload(token)
    from ap_coder.web.core import flash_message

    head = (f"{ui.plural(len(result.changes), 'answer')} applied from the JDE team's worksheet." if result.changes
            else "Nothing new in the worksheet.")  # fmt: skip
    messages = [flash_message(head, "ok", result.changes[:40])]
    if result.problems:
        messages.append(flash_message("Not used (fix them in the worksheet and import it again):", "warn",
                                      result.problems[:40]))  # fmt: skip
    return done(request, URL, *messages)


# --- The API connection (D-104) ---------------------------------------------------------------------------------

API_URL = URL + "#api"
SYNC_JOB = "jde-sync"


@router.post("/settings/jde/api")
async def save_api(request: Request) -> JSONResponse:
    """Save the AIS connection; the password only when one is typed (it goes to the .env, never the database)."""
    form = await posted_form(request)
    return await run_in_threadpool(_save_api, request, form)


@one_connection
def _save_api(request: Request, form: Any) -> JSONResponse:
    store = get_store(request)

    def text(name: str) -> str:
        return str(form.get(name) or "").strip()

    def number(name: str, default: float, low: float = 0, high: float = 1e6) -> float:
        try:
            value = float(text(name) or default)
        except ValueError:
            raise ValueError(f"The {name.replace('_', ' ')} must be a number.") from None
        if not (math.isfinite(value) and low <= value <= high):  # "1e309" is infinity: never an hour (B-1535)
            raise ValueError(f"The {name.replace('_', ' ')} must be a number from {low:g} to {high:g}.")
        return value

    try:
        timeout = number("timeout", jde_ais.DEFAULT_TIMEOUT)
        if not 1 <= timeout <= 300:
            raise ValueError("The timeout is a number of seconds from 1 to 300.")
        changed = jde_ais.save(
            store, base_url=text("base_url"), environment=text("environment").upper(), role=text("role"),
            username=text("username"), password=str(form.get("password") or ""),
            forget_password=bool(form.get("forget_password")), device_name=text("device_name"),
            auth_mode=text("auth_mode") or jde_ais.TOKEN, ca_file=text("ca_file"), timeout=timeout,
            step1=bool(form.get("step1")), step2=bool(form.get("step2")), sync_hour=int(number("sync_hour", 2, 0, 23)),
            company=text("company"), po_order_type=text("po_order_type").upper(),
            voucher_days=int(number("voucher_days", 730, 1, 3650)), shared_network=bool(form.get("shared_network")),
            actor=reviewer(),
        )  # fmt: skip
    except ValueError as exc:
        return refuse(str(exc))
    jde_sync.forget_cache()
    _, note = jde_ais.status(jde_ais.load(store), page_meta(store, "exports").title)
    return done(request, API_URL, f"API connection saved ({', '.join(changed)}). {note}" if changed
                else "Nothing changed.")  # fmt: skip


@router.post("/settings/jde/api/test")
def test_api(request: Request) -> JSONResponse:
    """Test connection: AIS's version, a sign-in and a logout. Only once a step is on: off, nothing is sent."""
    store = get_store(request)
    if not jde_ais.load(store).on:
        return refuse(str(jde_ais.AisOff()) + " Switch step 1 or step 2 on (and save) to test the connection.")
    found = jde_ais.connection_test(store, actor=reviewer())
    if found.get("ok"):
        return done(request, API_URL, found["summary"])
    return refuse(found.get("error") or "The connection test failed.")


@router.post("/settings/jde/api/sync")
def sync_api(request: Request, full: str = Form("")) -> JSONResponse:
    """Sync now: suppliers, GL accounts, business units, open POs and vouchers from JD Edwards (step 1), what changed
    since the last sync, or with ``full`` (Read everything again) every one of them (D-181), in the background; the
    page reloads with the report."""
    store = get_store(request)
    if not jde_ais.load(store).step1:
        return refuse("Step 1 (reading from JD Edwards) is off: switch it on and save first.")
    actor = reviewer()

    def work(job: Any) -> dict[str, Any]:
        job.step(0, 1, "Reading everything from JD Edwards…" if full else "Reading from JD Edwards…")
        report = jde_sync.sync(store, actor=actor, full=bool(full))
        tone = "ok" if report["ok"] else "warn"
        return {
            "messages": [
                {"text": "Synced from JD Edwards." if report["ok"] else "The sync did not finish.", "tone": tone},
                *({"text": line, "tone": "info"} for line in jde_sync.report_lines(report)),
            ]
        }

    if not jobs(request).get(SYNC_JOB).start(work, total=1, note="Syncing from JD Edwards"):
        return refuse("A sync is running already.", status=409)
    return JSONResponse({"ok": True, "job": SYNC_JOB, "status": f"/jobs/{SYNC_JOB}"})
