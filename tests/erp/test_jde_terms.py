"""Payment terms → the JD Edwards payment terms code (VLPTC, D-91): the terms' meaning is the key, so "Net 30",
"30 days" and "N30" are one row; a default code for terms not in the table; a check when terms have no code."""

from __future__ import annotations

import json

import pytest

from ap_coder.coding.terms import parse_terms, terms_key, terms_label
from ap_coder.core.store import Store
from ap_coder.erp import jde, jde_review, jde_settings, jde_voucher, jde_zfiles
from tests.erp.test_jde import AN8, ON, _files, _invoice


@pytest.mark.parametrize(
    ("printed", "key"),
    [
        ("Net 30", "Net 30"),
        ("30 days", "Net 30"),
        ("N30", "Net 30"),
        ("net 30 days from invoice", "Net 30"),
        ("2/10 Net 30", "2/10 Net 30"),
        ("2% 10 days, net 30", "2/10 Net 30"),
        ("2/10 n45", "2/10 Net 45"),
        ("Net 30 EOM", "Net 30 EOM"),
        ("Due on receipt", "Due on receipt"),
        ("Payable dans les 30 jours", "Net 30"),
        ("Net 1 month", "Net 1 month"),
        ("Net 10 prox", "Net 10th prox"),
        ("As agreed", ""),
        ("", ""),
    ],
)
def test_terms_are_keyed_by_what_they_mean(printed, key):
    assert terms_key(printed) == key
    if key:  # the key reads back as the same terms: the settings table can be typed in any of the ways
        assert parse_terms(key) == parse_terms(printed)
        assert terms_label(parse_terms(key)) == key


def test_the_code_is_looked_up_by_meaning_then_the_default():
    settings = jde_settings.JdeSettings(
        amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30", "2/10 Net 30": "210"}
    )
    assert jde_voucher.terms_code({"payment_terms": "30 days"}, settings) == ("N30", "Net 30", jde_voucher.TERMS_TABLE)
    assert jde_voucher.terms_code({"payment_terms": "2% 10, net 30"}, settings) == (
        "210",
        "2/10 Net 30",
        jde_voucher.TERMS_TABLE,
    )
    assert jde_voucher.terms_code({"payment_terms": "Net 45"}, settings) == ("", "Net 45", "")
    settings.payment_terms_code = "Z"
    assert jde_voucher.terms_code({"payment_terms": "Net 45"}, settings) == ("Z", "Net 45", jde_voucher.TERMS_DEFAULT)
    assert jde_voucher.terms_code({"payment_terms": ""}, settings) == ("Z", "", jde_voucher.TERMS_DEFAULT)


def test_vlptc_is_filled_from_the_table():
    inv = _invoice(ON)  # "Net 30"
    head = _files(
        [inv], jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"})
    )[jde_zfiles.HEADER_FILE][0]
    assert head["VLPTC"] == "N30"
    head = _files(
        [inv],
        jde_settings.JdeSettings(
            amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 45": "N45"}, payment_terms_code="DFT"
        ),
    )[jde_zfiles.HEADER_FILE][0]
    assert head["VLPTC"] == "DFT"
    assert (
        _files([inv], jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS))[jde_zfiles.HEADER_FILE][0][
            "VLPTC"
        ]
        == ""
    )  # no table: E1 takes the supplier's


def _terms_findings(final, settings):
    return [f for f in jde_review.voucher_findings(final, settings, "10023") if f[1] == "JDE_TERMS_NO_CODE"]


def test_terms_without_a_code_are_a_note_once_the_table_is_in_use():
    """A note, not a warning: a blank VLPTC has E1 take the supplier's own terms, so it holds back no bulk approval
    (B-896)."""
    from ap_coder.coding.bulk import needs_a_person

    final = _invoice(ON, payment_terms="2/10 Net 45")["final_output"]
    (finding,) = _terms_findings(
        final, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"})
    )
    assert finding[0] == "info" and not needs_a_person(finding[0], finding[1])
    assert finding[2] == ("Payment terms 2/10 Net 45 have no JD Edwards code: add it in Settings → JD Edwards E1 "
                          "(or ask the pilot tester)")  # fmt: skip
    assert not _terms_findings(
        final,
        jde_settings.JdeSettings(
            amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"}, payment_terms_code="Z"
        ),
    )
    assert not _terms_findings(
        final, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"2/10 Net 45": "245"})
    )
    assert not _terms_findings(
        final, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS)
    )  # no table: E1 takes the supplier's own terms, as before
    unread = _invoice(ON, payment_terms="As agreed")["final_output"]
    assert not _terms_findings(
        unread, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"})
    )  # TERMS_NOT_FOUND says it
    # not held back from a batch: a warning only
    table = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"})
    assert jde.validate([_invoice(ON, payment_terms="2/10 Net 45")], table, AN8) == {}


def test_a_credit_memo_is_sent_without_a_terms_code():
    """A terms code can carry a discount (2/10 Net 30): on a credit memo E1 would work one out on the credit. VLPTC is
    left blank on a credit memo, and nothing asks for its code (B-896)."""
    from tests.erp.test_jde import CREDIT

    settings = jde_settings.JdeSettings(
        amount_mode=jde_settings.AMOUNT_GROSS,
        terms_codes={"Net 30": "N30", "2/10 Net 30": "210"},
        payment_terms_code="DFT",
    )
    inv = _invoice(CREDIT, 3, payment_terms="2/10 Net 30")
    assert _files([inv], settings)[jde_zfiles.HEADER_FILE][0]["VLPTC"] == ""
    assert not _terms_findings(
        inv["final_output"],
        jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"}),
    )
    view = jde_review.voucher_view(inv["final_output"], settings, "10023")
    assert next(r for r in view["rows"] if r["column"] == "VLPTC")["value"] == (
        "Not sent (a credit): JD Edwards takes no terms code on a credit memo"
    )
    assert "payment terms 2/10 Net 30 -> none (a credit memo is sent without a terms code)" in jde.dry_run_text(
        jde.dry_run([inv], settings, AN8)
    )


def test_the_voucher_block_shows_the_code_beside_the_terms():
    final = _invoice(ON)["final_output"]

    def row(settings):
        view = jde_review.voucher_view(final, settings, "10023")
        return next(r for r in view["rows"] if r["column"] == "VLPTC")["value"], view

    value, view = row(jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"}))
    assert value == "N30 (Net 30)" and view["terms_code"] == "N30" and view["terms_sent"]
    value, _ = row(
        jde_settings.JdeSettings(
            amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 45": "N45"}, payment_terms_code="DFT"
        )
    )
    assert value == "DFT (the default for terms not in the table)"
    value, _ = row(jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 45": "N45"}))
    assert value == "Not sent: no code for Net 30, JD Edwards uses the supplier's own terms"
    value, view = row(jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS))
    assert value == "Not sent: JD Edwards uses the supplier's own terms" and not view["terms_sent"]


def test_the_dry_run_shows_each_vouchers_terms_code():
    invoices = [_invoice(ON), _invoice(ON, inv_id=2, invoice_number="X-2", payment_terms="Net 60")]
    report = jde.dry_run(
        invoices, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"}), AN8
    )
    text = jde.dry_run_text(report)
    assert "payment terms Net 30 -> N30" in text
    assert "payment terms Net 60 -> none (no code: JD Edwards uses the supplier's own terms)" in text
    assert "WARNING: payment terms Net 60 have no JD Edwards code" in text


def test_the_settings_table_round_trip(tmp_path):
    from tests.webclient import client_for, follow, post

    store = Store(tmp_path / "t.db")
    client = client_for(store)
    page = client.get("/settings/jde").text
    assert "Payment terms → JD Edwards code" in page
    assert "Examples: check each code against your JD Edwards payment terms" in page  # pre-filled, not in use yet
    assert 'value="N30"' in page and jde_settings.load(store).terms_codes == {}
    form = {"terms": ["30 days", "2% 10 net 30", "N30", "", "As agreed"], "terms_code": ["n30", "210", "X", "Y", ""],
            "default_terms_code": "z"}  # fmt: skip
    answer = post(client, "/settings/jde/terms", form)
    assert answer.status_code == 400 and "Net 30" in answer.text  # the same meaning twice
    form["terms"][2], form["terms_code"][2] = "net 60", "n60"  # a row with no terms, or no code, is dropped
    follow(client, post(client, "/settings/jde/terms", form))
    saved = jde_settings.load(store)
    assert saved.terms_codes == {"Net 30": "N30", "2/10 Net 30": "210", "Net 60": "N60"}
    assert saved.payment_terms_code == "Z"
    page = client.get("/settings/jde").text
    assert "Examples: check" not in page and 'value="2/10 Net 30"' in page and 'value="Z"' in page
    assert json.loads(store.get_setting(jde_settings.SETTING_KEY))["terms_codes"]["Net 60"] == "N60"
    unknown = {"terms": ["sometime"], "terms_code": ["S"], "default_terms_code": ""}
    answer = post(client, "/settings/jde/terms", unknown)
    assert answer.status_code == 400 and "sometime" in answer.text


def test_the_review_screen_shows_the_code_beside_the_terms(tmp_path):
    from ap_coder.core.store import load_sample_setup
    from tests.webclient import add_clean, client_for

    store = Store(tmp_path / "t.db")
    load_sample_setup(store)
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(
        store, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, terms_codes={"Net 30": "N30"})
    )
    page = client_for(store).get(f"/review/{add_clean(store, ON)}").text
    assert "Sent to JD Edwards as code N30" in page  # under the Payment terms box
    block = page.split('aria-label="JD Edwards voucher"')[1]
    assert "N30 (Net 30)" in block and "Not sent" not in block.split("VLCRCD")[0]


def test_with_the_suppliers_own_terms_a_voucher_sends_neither_a_terms_code_nor_a_due_date(tmp_path):
    """D-406: with the due date from the supplier's own terms (Settings → Review), a standard voucher goes with VLPTC
    and VLDDJ blank, so JD Edwards works both out from its supplier master (J-65), whatever the terms table, the
    default code and "Send the due date" say; a credit memo and the intercompany code as before; the amounts as
    before; the saved JD Edwards settings unchanged."""
    import datetime as dt

    from ap_coder.erp.jde_formats import julian
    from tests.erp.test_jde import CREDIT

    base = {"amount_mode": jde_settings.AMOUNT_GROSS, "terms_codes": {"Net 30": "N30"}, "payment_terms_code": "ZP"}
    printed = jde_settings.JdeSettings(**base)
    own = jde_settings.JdeSettings(**base, due_from_supplier=True)
    inv = _invoice(ON)  # Net 30 printed, due 2026-10-14
    sent, left = _files([inv], printed), _files([inv], own)
    head, blank = sent[jde_zfiles.HEADER_FILE][0], left[jde_zfiles.HEADER_FILE][0]
    assert (head["VLPTC"], head["VLDDJ"]) == ("N30", str(julian(dt.date(2026, 10, 14))))
    assert (blank["VLPTC"], blank["VLDDJ"]) == ("", "")
    assert jde_voucher.due_sent(inv["final_output"], own, "10023") is None  # (so pilot-score compares none, B-933)
    assert {k: v for k, v in head.items() if k not in ("VLPTC", "VLDDJ")} == {
        k: v for k, v in blank.items() if k not in ("VLPTC", "VLDDJ")}  # fmt: skip
    assert sent[jde_zfiles.DIST_FILE] == left[jde_zfiles.DIST_FILE]
    no_code = _invoice(ON, payment_terms="Net 60")["final_output"]
    table = {"amount_mode": jde_settings.AMOUNT_GROSS, "terms_codes": {"Net 30": "N30"}}
    assert _terms_findings(no_code, jde_settings.JdeSettings(**table))
    assert not _terms_findings(no_code, jde_settings.JdeSettings(**table, due_from_supplier=True))
    credit = _invoice(CREDIT, 3)
    for js in (printed, own):  # a credit memo: no code, its invoice date (B-896)
        row = _files([credit], js)[jde_zfiles.HEADER_FILE][0]
        assert (row["VLPTC"], row["VLDDJ"]) == ("", str(julian(dt.date(2026, 9, 28))))
    group = {"intercompany_terms_code": "IM", "group_suppliers": {"10023": "a company of the group"}}
    for flag in (False, True):  # the intercompany code (D-377): its code, no due date
        row = _files([inv], jde_settings.JdeSettings(**base, **group, due_from_supplier=flag))
        assert (row[jde_zfiles.HEADER_FILE][0]["VLPTC"], row[jde_zfiles.HEADER_FILE][0]["VLDDJ"]) == ("IM", "")
    view = jde_review.voucher_view(inv["final_output"], own, "10023")
    rows = {r["column"]: r["value"] for r in view["rows"]}
    assert rows["VLPTC"] == "Not sent: JD Edwards uses the supplier's own terms (Settings → Review)"
    assert rows["VLDDJ"] == "Not sent: JD Edwards works it out from the supplier's own terms (Settings → Review)"
    assert "payment terms Net 30 -> none (Settings → Review: JD Edwards uses the supplier's own terms)" in (
        jde.dry_run_text(jde.dry_run([inv], own, AN8)))  # fmt: skip
    assert own.to_json() == printed.to_json()  # never saved with the JD Edwards settings
    store = Store(tmp_path / "a.db")
    assert not jde_settings.load(store).due_from_supplier
    store.set_setting("due_date_from", "supplier")
    assert jde_settings.load(store).due_from_supplier


def test_a_due_date_kept_from_the_suppliers_terms_is_never_sent_once_the_choice_is_back_on_the_invoice(tmp_path):
    """An invoice approved with the due date from the supplier's own terms (D-406) keeps that date for the queue and
    the exports; with the choice put back to the invoice, its voucher sends and keys the date its printed terms give,
    not the kept one, and the keying sheet's note names that date. Under the supplier's terms: neither sent (B-3691)."""
    import dataclasses
    import datetime as dt

    from ap_coder.erp import jde_keying
    from ap_coder.erp.jde_formats import julian

    store = Store(tmp_path / "t.db")
    final = _invoice(ON, due_date="")["final_output"]  # dated 2026-09-14, "Net 30" printed: 2026-10-14
    store.import_vendor_master([{"vendor_name": final["vendor_name"], "erp_id": "10023", "terms": "Net 60",
                                 "gst": final["gst_hst_registration_number"], "status": "active"}])  # fmt: skip
    store.set_setting("due_date_from", "supplier")
    iid = store.add_invoice(tmp_path / "a.pdf", final, {})
    store.approve_invoice(iid, final, "Pat Tester")
    inv = store.get_invoice(iid)
    assert inv["due_date"] == "2026-11-13"  # the supplier's Net 60, kept for the queue and the exports

    def sent():
        settings = dataclasses.replace(jde_settings.load(store), amount_mode=jde_settings.AMOUNT_GROSS)
        head = _files([inv], settings)[jde_zfiles.HEADER_FILE][0]
        ready, held = jde_keying.vouchers([inv], settings, AN8, on=dt.date(2026, 9, 20))
        assert not held
        return head["VLPTC"], head["VLDDJ"], ready[0].due, " ".join(ready[0].notes)

    code, vlddj, keyed, _ = sent()
    assert (code, vlddj, keyed) == ("", "", None)  # as D-406 built it
    store.set_setting("due_date_from", "invoice")
    code, vlddj, keyed, notes = sent()
    assert (code, vlddj, keyed) == ("", str(julian(dt.date(2026, 10, 14))), dt.date(2026, 10, 14))
    assert "the Due date keyed, 2026-10-14, is the invoice's" in notes
    assert store.get_invoice(iid)["due_date"] == "2026-11-13"  # (the kept date itself stays)


def test_a_due_date_kept_under_the_invoices_terms_is_sent_as_before(tmp_path):
    """With the due date from the invoice, the date kept at approval goes to JD Edwards as before, even one an older
    build worked out otherwise from the same printed terms; an invoice approved under the supplier's terms, then
    reopened and approved again under the invoice's, keeps and sends the printed terms' date."""
    import dataclasses
    import datetime as dt

    from ap_coder.erp.jde_formats import julian

    store = Store(tmp_path / "t.db")
    final = _invoice(ON, due_date="")["final_output"]  # dated 2026-09-14, "Net 30" printed: 2026-10-14
    store.import_vendor_master([{"vendor_name": final["vendor_name"], "erp_id": "10023", "terms": "Net 60",
                                 "gst": final["gst_hst_registration_number"], "status": "active"}])  # fmt: skip
    store.set_setting("due_date_from", "supplier")
    iid = store.add_invoice(tmp_path / "a.pdf", final, {})
    store.approve_invoice(iid, final, "Pat Tester")
    store.set_setting("due_date_from", "invoice")
    store.reopen(iid, "Pat Tester")
    store.approve_invoice(iid, final, "Pat Tester")
    inv = store.get_invoice(iid)
    assert inv["due_date"] == "2026-10-14" and "due_from_supplier" not in inv["meta"]
    settings = dataclasses.replace(jde_settings.load(store), amount_mode=jde_settings.AMOUNT_GROSS)
    assert _files([inv], settings)[jde_zfiles.HEADER_FILE][0]["VLDDJ"] == str(julian(dt.date(2026, 10, 14)))
    older = {**inv, "due_date": "2026-09-15"}  # as an older reading of the printed terms kept it
    assert jde_voucher.due_sent(final, settings, "10023", older) == dt.date(2026, 9, 15)
