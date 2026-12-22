"""How the reading did (/reading-report, D-452): made-up invoices with a mistake of each kind planted in what was read,
and every count checked; the version to pass on holds nothing of any invoice."""

from __future__ import annotations

import copy
import re

import pytest

from ap_coder.ai.offline_coder import GUESSED
from ap_coder.core.memory import AUTONOMOUS_REVIEWER
from ap_coder.core.store import REVIEW, Store
from ap_coder.erp import reading_report, time_saved
from ap_coder.erp.reading_report import ACCEPTED, ASKS, ASKS_ACCOUNT, LEFT, MARKED, SILENT, counts_text
from ap_coder.ops.help import CHECKS
from ap_coder.web.pages import reading_report as pages
from tests.browser import browser_on, settle
from tests.ops.test_live_demo import OWN, _add, _codes, _upload, demo, folder  # noqa: F401 - fixtures
from tests.pdfs import pdf_bytes
from tests.web.test_web_invoice import form_of
from tests.webclient import PAGE, client_for, gt

PACIFIC = "pacific_BC_GST_PST_PO-77120"  # GST and PST, three lines
CAPTURED = ("vendor_name", "invoice_number", "invoice_date", "subtotal", "gst_amount", "pst_amount", "grand_total")


def approve(store: Store, number: int, *, check=(), failed=(), missing=(), issues=(), reviewer="Sam", bulk=False,
            file="mine.pdf", meta=None, final=None, **read) -> int:  # fmt: skip
    """One made-up invoice: what was right, approved as ``final`` changes it, and read with the mistakes of ``read``."""
    right = gt(PACIFIC, invoice_number=f"MINE-{number}", **(final or {}))
    wrong = {**copy.deepcopy(right), **read}
    iid = store.add_invoice(file, wrong, {"requires_review": True, "issues": list(issues)},
                            meta=meta or {"timings_seconds": {"extraction": 1.5, "inference": 0.5}})  # fmt: skip
    fields = {}
    for name in CAPTURED:
        status = (
            "check"
            if name in check
            else "missing"
            if name in missing
            else "likely"
            if name == "subtotal"
            else "verified"
        )
        fields[name] = {"field": name, "value": wrong.get(name), "confidence": 0.9, "status": status,
                        "reasons": ["check failed: TOTALS_ADD_UP"] if name in failed else []}  # fmt: skip
    store.save_capture(iid, {"fields": fields})
    store.approve_invoice(iid, right, reviewer, bulk=bulk)
    return iid


def lines(**changes) -> list[dict]:
    """The sample's three lines as read, with ``changes`` made: {"two": {column: value}}."""
    rows = copy.deepcopy(gt(PACIFIC)["line_items"])
    for name, change in changes.items():
        rows[("one", "two", "three").index(name)].update(change)
    return rows


def taxes(gst: float) -> list[dict]:
    rows = copy.deepcopy(gt(PACIFIC)["tax_lines"])
    rows[0]["tax_amount"] = gst
    return rows


def warning(code: str, line: int | None = None, severity: str = "warning") -> dict:
    return {"severity": severity, "code": code, "line_number": line, "message": code}


@pytest.fixture
def planted(store):
    """Eleven invoices: one read right, then for each value a mistake shown as sure, one marked for checking and one
    left blank, each where it can happen."""
    ids = [approve(store, 1)]
    ids.append(approve(store, 2, vendor_name="Pacfic Orifice", invoice_number="M1NE-Z", invoice_date="2026-05-10",
                       subtotal=2762.0, tax_lines=taxes(163.3), grand_total=3035.12,
                       line_items=lines(two={"predicted_gl_code": "6000"})))  # fmt: skip
    ids.append(approve(store, 3, check=("vendor_name", "invoice_date", "gst_amount"),
                       failed=("subtotal", "grand_total"), issues=[warning("HISTORY_CONFLICT", 1)],
                       vendor_name="Pacfic Orifice", invoice_date="2026-05-10",
                       subtotal=2762.0, tax_lines=taxes(163.3), grand_total=3035.12,
                       line_items=lines(one={"predicted_gl_code": "6999"},
                                        two={"predicted_gl_code": "6000",
                                             "reasoning_justification": GUESSED[0]})))  # fmt: skip
    ids.append(approve(store, 4, missing=("grand_total",), vendor_name="", invoice_number="", invoice_date="",
                       grand_total=0.0, line_items=lines(two={"predicted_gl_code": "UNASSIGNED"})))  # fmt: skip
    # a check says one of the amounts is wrong: every one of them was marked
    ids.append(approve(store, 5, issues=[warning("TOTAL_MISMATCH", severity="error")], subtotal=2762.0))
    # a note about a supplier not in the vendor list, or one that is only information, does not mark the name read
    ids.append(approve(store, 6, issues=[warning("VENDOR_NOT_IN_MASTER"), warning("MISSING_VENDOR", severity="info")],
                       vendor_name="Pacfic Orifice"))  # fmt: skip
    # tax the reading missed with nothing said; and tax read by the wrong name
    ids.append(approve(store, 7, tax_lines=[], line_items=lines()[:2]))
    ids.append(approve(store, 8, tax_lines=[{**t, "tax_type": {"GST": "HST"}.get(t["tax_type"], t["tax_type"])}
                                            for t in taxes(136.3)],
                       line_items=[*lines(one={"amount": 980.0}), {**lines()[0], "line_number": 4}]))  # fmt: skip
    # written another way, and marked but right: accepted
    ids.append(approve(store, 9, vendor_name="PACIFIC OFFICE SUPPLY", invoice_number="mine 9", check=CAPTURED))
    ids += [approve(store, 10), approve(store, 11)]
    # not counted: nobody opened them, or they are samples
    approve(store, 12, bulk=True, subtotal=1.0)
    approve(store, 13, reviewer=AUTONOMOUS_REVIEWER, subtotal=1.0)
    approve(store, 14, meta={"demo": True}, subtotal=1.0)
    approve(store, 15, file=f"{PACIFIC}_2.pdf", subtotal=1.0)
    store.add_invoice("waiting.pdf", gt(PACIFIC, invoice_number="MINE-16"), {"requires_review": True})
    time_saved.add_open_time(store, ids[0], "1", 40.0)
    time_saved.add_open_time(store, ids[1], "1", 50.4)
    return store, ids


def test_every_planted_mistake_is_counted_once_as_what_it_is(planted):
    store, ids = planted
    r = reading_report.compute(store)

    def counts(silent, marked, left, accepted):
        return {SILENT: silent, MARKED: marked, LEFT: left, ACCEPTED: accepted}

    assert r["invoices"] == 11
    assert r["fields"] == {
        "vendor_name": counts(2, 1, 1, 7),
        "invoice_number": counts(1, 0, 1, 9),
        "invoice_date": counts(1, 1, 1, 8),
        "subtotal": counts(1, 2, 0, 8),
        "taxes": counts(3, 1, 0, 7),
        "grand_total": counts(1, 1, 1, 8),
        "account": counts(1, 2, 1, 28),  # 33 lines approved, one of them added by the person
    }
    assert r["lines"] == {"added": 1, "removed": 1, "amounts": 1}
    assert r["read"] == (22.0, 11) and r["screen"] == (90.4, 2)
    assert r["left_out"] == {"samples": 2, "unopened": 2}
    kinds = [c["outcome"] for c in r["corrections"]]
    assert kinds == [SILENT] * 10 + [MARKED] * 8 + [LEFT] * 5  # the silent ones first
    first = r["corrections"][0]
    assert (first["id"], first["read"], first["approved"]) == (ids[1], "Pacfic Orifice", "Pacific Office Supply Ltd.")
    assert {"GST 163.30, PST 190.82", "no tax", "HST 136.30, PST 190.82"} == {
        c["read"] for c in r["corrections"] if c["name"] == "taxes"}  # fmt: skip


def test_the_page_lists_the_silent_ones_first_and_says_accepted_is_not_proven(planted):
    store, _ = planted
    page = client_for(store).get("/reading-report").text
    assert "11 approved invoices: <b>10 values</b> corrected though shown as sure" in page
    assert "Accepted is not proven right." in page and "too few" not in page
    order = re.findall(r'data-outcome="(\w+)"', page)
    assert len(order) == 23 and order == sorted(order, key=[SILENT, MARKED, LEFT].index)
    assert "2 made-up sample invoices, and 2 invoices approved without anybody opening them" in page
    assert "63%" in page  # 7 suppliers of 11, rounded down
    assert "Reading: 22.0 seconds in all for 11 invoices" in page and "1 min 30 s in all for 2 invoices" in page


def test_the_version_to_pass_on_is_all_on_the_page_and_holds_nothing_of_an_invoice(planted):
    store, _ = planted
    client = client_for(store)
    saved = client.get("/reading-report/counts.txt")
    assert "attachment" in saved.headers["content-disposition"]
    box = re.search(r'(?s)<textarea id="reading-counts"[^>]*>(.*?)</textarea>', client.get("/reading-report").text)[1]
    assert box == saved.text == counts_text(reading_report.compute(store))
    # every row is one of these, whatever the invoices: fixed words, and a count, a share or seconds
    assert "Supplier\n  Corrected, shown as sure: 2\n" in saved.text and "Accepted as read: 7 (63%)" in saved.text
    allowed = [r"AP Coder: how the reading did on \d+ approved invoices?", r"Counts only\.", "",
               "Supplier|Invoice number|Invoice date|Subtotal|Taxes|Total|Account of each line|Lines of the invoices",
               r"  (Corrected, shown as sure|Corrected, marked to check"
               r"|Left blank, filled in|Added by the person|Removed by the person"
               r"|With another amount): \d+",
               r"  Accepted as read: \d+ \(\d+%\)",
               r"(Reading time|Time on the review screen): \d+\.\d seconds in all, \d+ timed",
               r"Accepted means that nobody corrected it\. It does not prove that it is right\."]  # fmt: skip
    for row in saved.text.splitlines():
        assert any(re.fullmatch(pattern, row) for pattern in allowed), row
    for private in ("Pacific", "Orifice", "MINE", "mine", "2026", "6000", "6010", ".pdf", "3053", "2726", "Sam", "GST"):
        assert private not in saved.text, private


@pytest.mark.parametrize("n", [9, 10])
def test_no_percentage_is_given_for_fewer_than_ten_invoices(store, n):
    for number in range(n):
        approve(store, number)
    page = client_for(store).get("/reading-report").text
    text = counts_text(reading_report.compute(store))
    assert ("(100%)" in text) == (">100%<" in page) == (n == 10)
    assert ("too few for a percentage" in page) == ("too few for a percentage" in text) == (n == 9)


def test_nothing_approved_yet_and_a_company_server(store, monkeypatch):
    client = client_for(store)
    page = client.get("/reading-report").text
    assert "No invoices of your own yet" in page and "reading-counts" not in page
    assert "/reading-report" in client.get("/help/report").text
    monkeypatch.setattr(pages, "server_mode", lambda request: True)
    assert client.get("/reading-report").status_code == client.get("/reading-report/counts.txt").status_code == 404


def test_every_check_that_marks_a_value_is_one_ap_coder_has():
    assert set(ASKS) | ASKS_ACCOUNT <= set(CHECKS)


def test_an_invoice_of_ones_own_read_corrected_and_approved_on_the_screen(demo):  # noqa: F811
    """The whole way: a PDF really read, one value and one account put in on its screen, then approved."""
    app, client, store = demo
    _add(app, client)
    sample, _ = _codes(store, "NW-2026-0912")
    assert client.post(f"/review/{sample}/approve", data=form_of(store, sample), headers=PAGE).json()["ok"]
    assert "/reading-report" not in client.get("/exports").text  # samples only
    _upload(app, client, ("mine.pdf", pdf_bytes(*OWN)))
    (invoice,) = (i["id"] for i in store.list_invoices(REVIEW) if i["invoice_number"] == "MF-2041")

    def coded(rows):
        return [{**row, "predicted_gl_code": "6000"} for row in rows]

    form = {**form_of(store, invoice, coded), "invoice_number": "MF-2047"}
    bar = client.post(f"/review/{invoice}/check", data=form, headers=PAGE).json()["sections"]["bar"]
    form |= {"override": re.search(r'name="override" value="(\w+)"', bar)[1], "override_reason": "trying it"}
    assert client.post(f"/review/{invoice}/approve", data=form, headers=PAGE).json()["ok"]
    assert "/reading-report" in client.get("/exports").text
    r = reading_report.compute(store)
    assert (r["invoices"], r["left_out"]["samples"], r["read"][1]) == (1, 1, 1)
    assert [(c["label"], c["read"], c["approved"], c["outcome"]) for c in r["corrections"]] == [
        ("Invoice number", "MF-2041", "MF-2047", SILENT), ("Account of line", "", "6000", LEFT)]  # fmt: skip
    accepted = {name for name, count in r["fields"].items() if count[ACCEPTED] == 1}
    assert accepted == {"vendor_name", "invoice_date", "subtotal", "taxes", "grand_total"}


@pytest.mark.slow
def test_in_a_browser_the_report_fits_a_phone_and_copy_selects_the_counts(planted, chromium):
    store, _ = planted
    with browser_on(chromium, client_for(store).app) as (browser, url):
        page = browser.new_context().new_page()
        for width in (1366, 390):
            page.set_viewport_size({"width": width, "height": 800})
            page.goto(f"{url}/reading-report")
            settle(page)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            boxes = "[...document.querySelectorAll('.table-wrap')].filter(b => b.scrollWidth > b.clientWidth).length"
            assert page.evaluate(boxes) == 0, width  # no column past the edge
            whole = "(b => b.scrollHeight <= b.clientHeight + 2)(document.getElementById('reading-counts'))"
            assert width == 390 or page.evaluate(whole)  # what is passed on is all in sight
        page.click("[data-copy-from=reading-counts]")
        chosen = "(b => b.value.slice(b.selectionStart, b.selectionEnd))(document.getElementById('reading-counts'))"
        assert page.evaluate(chosen) == counts_text(reading_report.compute(store))
