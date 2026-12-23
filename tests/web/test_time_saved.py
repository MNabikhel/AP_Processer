"""The demo's Time saved page (/time-saved): by hand estimated, with AP Coder measured, in a demo only (D-440)."""

from __future__ import annotations

import re
import time

import pytest

from ap_coder.core.store import Store
from ap_coder.erp import time_saved
from ap_coder.erp.time_saved import Assumptions, by_hand, keyed, typing
from ap_coder.web.pages.time_saved import spell, spell_range
from tests.browser import browser_on, settle, wait_until
from tests.conftest import SAMPLES
from tests.webclient import client_for, follow, gt, post

DOC = {"vendor_name": "Maple Paper", "invoice_number": "A-1", "invoice_date": "2026-10-02", "payment_terms": "Net 30",
       "subtotal": 100.0, "grand_total": 105.0, "tax_lines": [{"tax_amount": 5.0}],
       "line_items": [{"description": "x" * 80, "amount": 60.0, "predicted_gl_code": "6000"},
                      {"description": "Toner", "amount": 40.0, "predicted_gl_code": "6000"}]}  # fmt: skip


@pytest.fixture
def demo(tmp_path, monkeypatch):
    folder = tmp_path / "APCoder-demo"
    monkeypatch.setenv("AP_DEMO", "1")
    monkeypatch.setenv("AP_PRIVATE_DIR", str(folder))
    store = Store(folder / "ap_coder.db")
    store.save_accounts("gl_accounts", [{"code": "6000", "description": "Office supplies"}])
    return store


def add(store: Store, meta: dict | None = None, **changes) -> int:
    return store.add_invoice(SAMPLES / "x.pdf", {**gt(), **changes}, {"requires_review": False},
                             meta=meta or {"timings_seconds": {"extraction": 2.0, "inference": 1.0}})  # fmt: skip


def test_what_a_clerk_would_key_is_counted_and_an_account_is_looked_up_once():
    count = keyed(DOC)
    # typed: 11 + 3 + 6, the date 8, the amounts 6 + 6 + 4, then the lines 30 + 5 + 5 + 5 + 4 + 4
    assert count == {"values": 13, "keys": 97 + 13, "lines": 2, "accounts": 1}
    a = Assumptions(key_seconds=1, field_seconds=10, account_seconds=100, math_seconds=1000)
    assert by_hand(count, a) == 110 + 130 + 100 + 1000
    assert typing(count, a) == 110 + 130  # the low end of the estimate: nothing of our own assumptions


def test_only_invoices_with_both_times_measured_are_compared(demo):
    timed = add(demo)
    unopened = add(demo, invoice_number="NOT-OPENED")
    ready_made = add(demo, {"demo": True, "timings_seconds": {"extraction": 4.5}}, invoice_number="READY-MADE")
    waiting = add(demo, invoice_number="WAITING")
    final = {**gt(), "invoice_date": "2026-01-31"}
    final["line_items"][0]["predicted_gl_code"] = "6999"
    demo.approve_invoice(timed, final, "Sam")
    demo.approve_invoice(unopened, gt(), "Sam")
    demo.approve_invoice(ready_made, gt(), "Sam")
    for invoice in (timed, ready_made, waiting):
        time_saved.add_open_time(demo, invoice, "1", 10.0)
    time_saved.add_open_time(demo, timed, "1", 30.0)  # the same visit, further on
    time_saved.add_open_time(demo, timed, "1", 20.0)  # one sent late
    time_saved.add_open_time(demo, timed, "2", 5.0)
    s = time_saved.compute(demo, Assumptions())
    assert [(r["id"], r["read"], r["open"], r["app"]) for r in s["rows"]] == [(timed, 3.0, 35.0, 38.0)]
    assert s["untimed"] == 2 and s["app"] == 38.0 and s["hand"] == s["rows"][0]["hand"] > 0
    changed = s["rows"][0]["changed"]
    assert (changed["accounts"], changed["others"]) == (1, 1) and changed["of_accounts"] == len(final["line_items"])


def test_an_invoice_approved_from_the_queue_is_left_out(demo):
    """B-4343: opened for 3 seconds, then approved with others from the queue, whose time nobody measures: it was
    compared as approved in 3 seconds."""
    invoice = add(demo)
    time_saved.add_open_time(demo, invoice, "1", 3.0)
    demo.approve_invoice(invoice, gt(), "Sam", bulk=True)
    s = time_saved.compute(demo, Assumptions())
    assert s["rows"] == [] and s["untimed"] == 1
    assert "approved from the queue" in client_for(demo).get("/time-saved").text


def test_the_page_says_so_with_nothing_approved_then_compares_and_its_assumptions_can_be_changed(demo):
    client = client_for(demo)
    assert "Nothing to compare yet" in client.get("/time-saved").text
    invoice = add(demo)
    assert 'id="time-open"' in client.get(f"/review/{invoice}").text
    assert post(client, f"/time-saved/open/{invoice}", {"visit": "7", "seconds": "39"}).status_code == 200
    demo.approve_invoice(invoice, gt(), "Sam")
    page = client.get("/time-saved").text
    assert "1 invoice took <b>42 seconds</b> with AP Coder" in page and "by our estimate" in page
    assert "not a forecast" in page and "made-up invoices" in page
    values = dict.fromkeys(time_saved.SOURCES, "0")
    page = follow(client, post(client, "/time-saved/assumptions", values))
    assert "about <b>0 seconds</b>" in page and "No time saved on this one" in page
    for wrong in ("", "-1", "nan", "inf", "3601", "x"):
        assert post(client, "/time-saved/assumptions", {**values, "key_seconds": wrong}).status_code == 400
    for wrong in ({"visit": "x", "seconds": "1"}, {"visit": "1", "seconds": "nan"}, {"visit": "1", "seconds": "-1"}):
        assert post(client, f"/time-saved/open/{invoice}", wrong).status_code == 400


def test_a_measured_time_is_never_said_as_less_than_it_was(demo):
    """B-4345: 42.4 seconds were said as "42 seconds", and two such invoices as less than they took together."""
    invoice = add(demo)
    time_saved.add_open_time(demo, invoice, "1", 39.4)
    demo.approve_invoice(invoice, gt(), "Sam")
    page = client_for(demo).get("/time-saved").text
    assert "1 invoice took <b>43 seconds</b> with AP Coder" in page
    assert "<b>43 seconds</b></div>" in page and "<b>43 seconds</b><div" in page and "on screen 40 seconds" in page


def test_the_page_says_how_much_of_a_long_break_counts_and_who_is_left_out(demo):
    """B-4346: "a longer break is not counted", when its first 5 minutes are; and of several invoices left out, "it
    was approved from the queue"."""
    client = client_for(demo)
    for number in ("Q-1", "Q-2"):
        demo.approve_invoice(add(demo, invoice_number=number), gt(), "Sam", bulk=True)
    page = client.get("/time-saved").text
    assert "2 approved invoices left out" in page and "because it was" not in page
    invoice = add(demo)
    time_saved.add_open_time(demo, invoice, "1", 10.0)
    demo.approve_invoice(invoice, gt(), "Sam")
    page = " ".join(client.get("/time-saved").text.split())
    assert "only the first 5 min count" in page and "a longer break is not counted" not in page
    assert "because it was" not in page


def test_the_estimate_is_a_range_and_the_saving_said_is_never_more_than_it_shows(demo):
    """D-443: the low end holds only the published seconds. With AP Coder slower than it, "no time saved" is said."""
    client = client_for(demo)
    invoice = add(demo)
    demo.approve_invoice(invoice, gt(), "Sam")
    keys = keyed(gt())["keys"]  # at a second a key and nothing else: the low end
    values = {"key_seconds": 1, "field_seconds": 0, "account_seconds": 0, "math_seconds": 60}
    post(client, "/time-saved/assumptions", values)
    said = spell_range(keys, keys + 60)
    assert " to " in said
    time_saved.add_open_time(demo, invoice, "1", keys - 23.0)  # 20 seconds under the low end, with 3 to read it
    page = client.get("/time-saved").text
    assert f"about <b>{said}</b>, by our estimate" in page and "About 20 seconds to 1 min 20 s less" in page
    time_saved.add_open_time(demo, invoice, "1", keys + 27.0)  # over the low end, 30 seconds under the high one
    assert "Between no time saved and about 30 seconds less" in client.get("/time-saved").text
    time_saved.add_open_time(demo, invoice, "1", keys + 100.0)
    assert "No time saved on this one" in client.get("/time-saved").text


def test_seconds_somebody_changed_are_not_called_published_and_no_saving_is_of_0_seconds(demo):
    """B-3974: with a key at 5 seconds the page still said the low end was "at published speeds"; and a saving under
    a second was said as "About 0 seconds to 1 min less"."""
    client = client_for(demo)
    invoice = add(demo)
    demo.approve_invoice(invoice, gt(), "Sam")
    keys = keyed(gt())["keys"]
    time_saved.add_open_time(demo, invoice, "1", 1)
    assert "at published speeds" in client.get("/time-saved").text
    changed = {"key_seconds": 1, "field_seconds": 0, "account_seconds": 0, "math_seconds": 60}
    post(client, "/time-saved/assumptions", changed)
    page = client.get("/time-saved").text
    assert "at published speeds" not in page and "at the seconds set below" in page
    time_saved.add_open_time(demo, invoice, "1", keys - 3.4)  # 0.4 seconds under the low end, with 3 to read it
    said = client.get("/time-saved").text
    assert "Between no time saved and about 1 min less" in said and "0 seconds to" not in said
    time_saved.add_open_time(demo, invoice, "1", keys + 56.6)  # 0.4 seconds under the high end
    assert "No time saved on this one" in client.get("/time-saved").text


def test_outside_a_demo_there_is_no_page_and_nobody_is_timed(demo, monkeypatch):
    invoice = add(demo)
    monkeypatch.delenv("AP_DEMO")
    client = client_for(demo)
    assert client.get("/time-saved").status_code == 404
    assert post(client, f"/time-saved/open/{invoice}", {"visit": "1", "seconds": "5"}).status_code == 404
    assert post(client, "/time-saved/assumptions", dict.fromkeys(time_saved.SOURCES, "0")).status_code == 404
    assert "time_open.js" not in client.get(f"/review/{invoice}").text
    assert "/time-saved" not in client.get("/exports").text
    assert demo.get_setting(time_saved.OPEN_SETTING) in (None, "")


def test_exports_links_to_it_once_a_batch_is_made(demo):
    client = client_for(demo)
    assert "/time-saved" not in client.get("/exports").text
    invoice = add(demo)
    demo.approve_invoice(invoice, gt(), "Sam")
    assert 'href="/time-saved"' in follow(client, post(client, "/exports/create", {"fmt": "xlsx", "ids": [invoice]}))


def test_times_in_words():
    assert [spell(s) for s in (1, 59.4, 59.6, 185)] == ["1 second", "59 seconds", "1 min", "3 min 5 s"]
    # an estimate to ten seconds, never rounded up: the invoices' add up to no less than their total
    assert [spell(s, True) for s in (0, 7, 42, 79, 119, 206, 229)] == [
        "0 seconds", "7 seconds", "40 seconds", "1 min 10 s", "1 min 50 s", "3 min 20 s", "3 min 40 s"]  # fmt: skip


def counted(store: Store, invoice: int) -> float:
    return sum(store.get_json(time_saved.OPEN_SETTING, {}).get(str(invoice), {}).values())


def look_away(page, seconds: int) -> None:
    """Another tab in front for ``seconds``, then this one again (said to the page: a headless one is never hidden)."""
    for hidden in ("true", "false"):
        page.evaluate(f"""() => {{
            Object.defineProperty(document, "hidden", {{ value: {hidden}, configurable: true }});
            document.dispatchEvent(new Event("visibilitychange"));
        }}""")
        if hidden == "true":
            page.clock.run_for(seconds * 1000)


def test_in_a_browser_a_known_time_is_the_time_shown(demo, chromium):
    """B-4340: 10 seconds of work, 2 minutes reading with no hand on the mouse, 30 seconds looking something up in
    another tab, 5 more: 165 seconds, and 3 to read it. The page said 1 min 18 s."""
    invoice = add(demo)
    client = client_for(demo)
    with browser_on(chromium, client.app) as (browser, base):
        page = browser.new_page()
        page.clock.install()
        page.goto(f"{base}/review/{invoice}")
        settle(page)
        page.clock.run_for(10_000)
        page.mouse.move(200, 200)
        page.clock.run_for(120_000)
        look_away(page, 30)
        page.clock.run_for(5_000)
        page.goto(f"{base}/exports")
        # (not settle: the page left sends its last time as it goes; Chromium never tells Playwright it was answered)
        wait_until(page, lambda: counted(demo, invoice) >= 165)
    demo.approve_invoice(invoice, gt(), "Sam")
    said = re.search(r"1 invoice took <b>(\d+) min(?: (\d+) s)?</b> with AP Coder", client.get("/time-saved").text)
    assert said and 168 <= int(said[1]) * 60 + int(said[2] or 0) <= 180


def test_in_a_browser_a_long_break_is_not_counted(demo, chromium):
    """Ten seconds of work, twenty minutes away, ten more: the break counts for its first five minutes only. A tab
    opened behind this one and not looked at counts nothing."""
    invoice, behind = add(demo), add(demo, invoice_number="BEHIND")
    with browser_on(chromium, client_for(demo).app) as (browser, base):
        page = browser.new_page()
        page.clock.install()
        page.goto(f"{base}/review/{invoice}")
        settle(page)
        page.clock.run_for(10_000)
        page.mouse.move(200, 200)
        page.clock.run_for(20 * 60_000)
        page.mouse.move(300, 300)
        page.clock.run_for(10_000)
        page.goto(f"{base}/exports")
        wait_until(page, lambda: counted(demo, invoice) >= 318)
        page.add_init_script('Object.defineProperty(document, "hidden", { value: true, configurable: true })')
        page.goto(f"{base}/review/{behind}")
        settle(page)
        page.clock.run_for(60_000)
        look_away(page, 60)
        page.clock.run_for(8_000)
        page.goto(f"{base}/exports")
        wait_until(page, lambda: counted(demo, behind) >= 8)
    assert 318 <= counted(demo, invoice) <= 330
    assert 8 <= counted(demo, behind) <= 20


def test_in_a_browser_an_invoice_left_while_it_loads_counts_once_the_person_is_back(demo, chromium):
    """B-4344: opened in front, then another tab at once, before the page's scripts ran: it was taken for a tab nobody
    had looked at, and the time until the person came back was left out."""
    invoice = add(demo)
    with browser_on(chromium, client_for(demo).app) as (browser, base):
        page = browser.new_page()  # (in front: the browser's own record says so; the page is told it is hidden)
        page.add_init_script('Object.defineProperty(document, "hidden", { value: true, configurable: true })')
        page.goto(f"{base}/review/{invoice}")
        settle(page)
        page.wait_for_timeout(6000)  # longer than a send is apart: what is counted from the return alone is under 5 s
        assert counted(demo, invoice) == 0
        page.evaluate("""() => {
            Object.defineProperty(document, "hidden", { value: false, configurable: true });
            document.dispatchEvent(new Event("visibilitychange"));
        }""")
        wait_until(page, lambda: counted(demo, invoice) > 0)
    assert counted(demo, invoice) >= 6


def test_in_a_browser_a_time_not_saved_is_sent_again(demo, chromium):
    """B-4341: a time AP Coder did not answer for was taken as saved: with nobody at the page after it, it was lost."""
    invoice = add(demo)
    with browser_on(chromium, client_for(demo).app) as (browser, base):
        page = browser.new_page()
        page.clock.install()
        page.route("**/time-saved/open/*", lambda route: route.fulfill(status=503, body="{}"))
        page.goto(f"{base}/review/{invoice}")
        settle(page)
        page.clock.run_for((time_saved.IDLE_SECONDS + 10) * 1000)
        settle(page)
        assert counted(demo, invoice) == 0
        page.unroute("**/time-saved/open/*")
        page.clock.run_for(10_000)
        wait_until(page, lambda: counted(demo, invoice) > 0)
    assert time_saved.IDLE_SECONDS - 1 <= counted(demo, invoice) <= time_saved.IDLE_SECONDS + 1


def test_in_a_browser_the_wait_for_the_page_is_counted(demo, chromium):
    """B-4342: the time began once the review screen was drawn, not when it was asked for."""
    invoice = add(demo)

    def slowly(route) -> None:
        time.sleep(3)
        route.continue_()

    with browser_on(chromium, client_for(demo).app) as (browser, base):
        page = browser.new_page()
        page.route(f"**/review/{invoice}", slowly)
        page.goto(f"{base}/review/{invoice}")
        page.goto(f"{base}/exports")
        wait_until(page, lambda: counted(demo, invoice) > 0)
    assert counted(demo, invoice) >= 3
