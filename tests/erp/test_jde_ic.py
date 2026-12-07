"""A voucher from a company of the group, as JD Edwards' supplier master marks it (D-353): its terms code, its G/L
offset class on the batch files, its progress billings' document type, and the closely related election's tax checks
from the invoice to the batch files (T-16). Made-up values only: suppliers 10023 (a trade supplier) and 20001 (a
company of the group, offset class ZIC), terms code IM."""

import datetime as dt

from ap_coder.coding import vendor_info
from ap_coder.coding.vendors import master_columns, master_rows
from ap_coder.core.store import Store
from ap_coder.core.store.vendor_master import INTERCOMPANY_CLASSES_SETTING
from ap_coder.erp import jde, jde_keying, jde_settings, jde_zfiles
from tests.erp.test_jde_gl_mode import coded, doc, line, tl
from tests.erp.test_jde_keying import blocks, field, said

GROUP, TRADE = "20001", "10023"
SUPPLIERS = {"Northgate Group Services Ltd": GROUP, "Prairie Office Supply Ltd.": TRADE}
ON_DAY = dt.date(2026, 5, 15)


def lookup(final):
    return SUPPLIERS.get(final["vendor_name"], "")


def invoice(vendor="Northgate Group Services Ltd", inv_id=1, **kw):
    """Alberta, one line of 1,240.00 and its GST, printed "Net 30"."""
    d = doc([line(1, 1240.0, "6010", ["GST"], desc="Shared services May", cc="CC100")],
            [tl("GST", "", 0.05, 1240.0, 62.0)], prov="AB", vendor_name=vendor, invoice_number=f"NG-{inv_id}",
            payment_terms="Net 30", **kw)  # fmt: skip
    return coded(d, inv_id=inv_id)


def settings(**kw):
    """Tax amounts on the pay item, the terms table giving Net 30 the code N30; the supplier master marks 20001."""
    js = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, default_bu="CORP",
                                  terms_codes={"Net 30": "N30"}, **kw)  # fmt: skip
    js.group_suppliers = {GROUP: "its G/L offset class ZIC"}
    return js


def header(inv, js, an8=GROUP):
    return jde_zfiles.voucher_rows(inv, an8, js, on=ON_DAY)[0][0]


def sheet(invoices, js):
    import io

    import openpyxl

    data, _name, _mime = jde_keying.build(invoices, js, lookup, batch=3, on=ON_DAY)
    return blocks(openpyxl.load_workbook(io.BytesIO(data))[jde_keying.SHEET])


def marked(store: Store, rows=((GROUP, "NORTHGATE GROUP SERVICES LTD", "V", "ZIC"),
                               (TRADE, "PRAIRIE OFFICE SUPPLY LTD", "V", ""))) -> None:  # fmt: skip
    """The supplier master as JD Edwards files load it (``vendor_info``), and offset class ZIC listed as the mark of
    the companies of the group (D-353)."""
    head = ["Address Number", "Alpha Name", "Sch Typ", "G/L Offset", "Country"]
    records = [dict(zip(head, [*row, "CA"], strict=True)) for row in rows]
    found = vendor_info.in_master(head)
    where = {"erp_id": 0, "vendor_name": 1, **{f: head.index(h) for f, h in found.items()}}
    info, _left = vendor_info.rows_of([(*row, "CA") for row in rows], where)
    store.import_vendor_info(vendor_info.with_master(master_rows(records, master_columns(head)), info), info)
    store.set_setting(INTERCOMPANY_CLASSES_SETTING, "ZIC")


# --- 1. The intercompany terms code -----------------------------------------------------------------------------------


def test_a_company_of_the_group_is_sent_with_the_intercompany_terms_code_whatever_its_invoice_prints():
    """J-47 (company practice), D-377: with ``intercompany_terms_code`` IM, a voucher of supplier 20001, which the
    supplier master marks a company of the group, goes with terms code IM (VLPTC), not N30, the code of the printed
    Net 30; the keying sheet's Payment terms is IM, and a note says why. A trade supplier keeps N30; so does 20001
    with the setting blank (as before)."""
    js = settings(intercompany_terms_code="IM")
    assert header(invoice(), js)["VLPTC"] == "IM"
    assert header(invoice("Prairie Office Supply Ltd."), js, TRADE)["VLPTC"] == "N30"
    assert header(invoice(), settings())["VLPTC"] == "N30"
    (group, trade) = sheet([invoice(), invoice("Prairie Office Supply Ltd.", inv_id=2)], js)
    assert field(group, "Payment terms").value == "IM" and field(trade, "Payment terms").value == "N30"
    assert said(group, "Note")[0] == (
        "Intercompany: the supplier master marks supplier 20001 a company of the group (its G/L offset class ZIC), so "
        "Payment terms is IM (Settings → JD Edwards E1), not Net 30's N30.")  # fmt: skip
    assert not any("Intercompany" in n for n in said(trade, "Note"))
    (before,) = sheet([invoice()], settings())
    assert field(before, "Payment terms").value == "N30" and not any("Intercompany" in n for n in said(before, "Note"))
    # A credit memo still goes with none (B-896); the dry run says where the code comes from
    credit = invoice(grand_total=-1302.0)
    assert header(credit, js)["VLPTC"] == ""
    report = jde.dry_run([invoice()], js, lookup, on=ON_DAY)
    assert report["vouchers"][0]["terms"] == (
        "payment terms Net 30 -> IM (a company of the group: the intercompany terms code)")  # fmt: skip


def test_the_companies_of_the_group_are_read_from_the_supplier_master_only_while_the_terms_code_is_set(tmp_path):
    """The settings carry the suppliers the master marks (``Store.intercompany_suppliers``) when an intercompany terms
    code is set, never saved with them; a code saved is read in capitals, three characters, and anything else as
    none (an older build's settings have none)."""
    store = Store(tmp_path / "ap.db")
    marked(store)
    assert jde_settings.load(store).group_suppliers == {}
    jde_settings.save(store, jde_settings.JdeSettings(intercompany_terms_code="IM"))
    loaded = jde_settings.load(store)
    assert loaded.group_suppliers == {GROUP: "its G/L offset class ZIC"}
    assert "group_suppliers" not in loaded.to_json() and '"intercompany_terms_code": "IM"' in loaded.to_json()
    assert jde_settings.JdeSettings.from_json('{"intercompany_terms_code": " im "}').intercompany_terms_code == "IM"
    assert jde_settings.JdeSettings.from_json('{"intercompany_terms_code": 7}').intercompany_terms_code == ""
    assert jde_settings.is_group_supplier(loaded, "020001") and not jde_settings.is_group_supplier(loaded, TRADE)


# --- 2. The supplier's own G/L offset class on the batch files --------------------------------------------------------


def files(invoices, js):
    out = jde_zfiles.export_batch(invoices, js, lookup, batch=3, on=ON_DAY)
    return {name: data.decode("utf-8").splitlines() for name, data in out.items()}


def test_with_send_gl_offset_each_voucher_carries_its_suppliers_own_offset_class_and_none_is_ever_typed(tmp_path):
    """J-45, D-378: with ``send_gl_offset`` on, F0411Z1 has a VLGLC column, each voucher its supplier's own G/L
    offset class as the supplier master loaded gives it (20001: ZIC), blank for a supplier with none (10023). Off (the
    default), there is no such column: the files are as before. The keying sheet says nothing of it (Standard Voucher
    Entry takes the supplier's own)."""
    store = Store(tmp_path / "ap.db")
    marked(store)
    assert jde_settings.load(store).gl_offsets == {}  # (off: not read)
    jde_settings.save(store, jde_settings.JdeSettings(send_gl_offset=True))
    js = jde_settings.load(store)
    assert js.gl_offsets == {GROUP: "ZIC"} and "gl_offsets" not in js.to_json()
    both = [invoice(), invoice("Prairie Office Supply Ltd.", inv_id=2)]
    on = settings(send_gl_offset=True)
    on.gl_offsets = js.gl_offsets
    head, *rows = files(both, on)[jde_zfiles.HEADER_FILE]
    column = head.split(",").index("VLGLC")
    assert [row.split(",")[column] for row in rows] == ["ZIC", ""]
    off = files(both, settings())
    assert "VLGLC" not in off[jde_zfiles.HEADER_FILE][0]
    assert {name: lines for name, lines in files(both, on).items() if name != jde_zfiles.HEADER_FILE} == {
        name: lines for name, lines in off.items() if name != jde_zfiles.HEADER_FILE}  # fmt: skip
    assert [r.split(",")[:column] + r.split(",")[column + 1:] for r in rows] == [r.split(",") for r in off[
        jde_zfiles.HEADER_FILE][1:]]  # fmt: skip
    sheet_on, sheet_off = sheet(both, on), sheet(both, settings())
    assert [[[c.value for c in r] for r in b] for b in sheet_on] == [[[c.value for c in r] for r in b]
                                                                    for b in sheet_off]  # fmt: skip


def test_with_send_gl_offset_a_vlglc_typed_in_the_extra_columns_never_takes_the_place_of_the_suppliers_own():
    """B-3143, D-378: the extra columns of PO-matched vouchers (Settings) are typed values, sent on every voucher; one
    typed VLGLC (blank, or a trade class) took the place of each supplier's own once ``send_gl_offset`` was ticked,
    so a company of the group's voucher went with the typed one. Ticked, VLGLC is the supplier's own, one column."""
    on = settings(send_gl_offset=True, po_matched=True, po_extra_columns={"VLGLC": "TRD", "VLPSTE": ""})
    on.gl_offsets = {GROUP: "ZIC"}
    head, *rows = files([invoice(), invoice("Prairie Office Supply Ltd.", inv_id=2)], on)[jde_zfiles.HEADER_FILE]
    names = head.split(",")
    assert names.count("VLGLC") == 1 and "VLPSTE" in names
    assert [row.split(",")[names.index("VLGLC")] for row in rows] == ["ZIC", ""]
    # Not ticked: the typed extra column is sent as before
    off = settings(po_matched=True, po_extra_columns={"VLGLC": "TRD"})
    head, *rows = files([invoice()], off)[jde_zfiles.HEADER_FILE]
    assert [row.split(",")[head.split(",").index("VLGLC")] for row in rows] == ["TRD"]


# --- 3. The progress billings' document type --------------------------------------------------------------------------


def progress(inv_id=5, holdback=0.0):
    """A subcontract's progress billing as read off its page (D-274): 7,360.00 of work this period, its GST."""
    from ap_coder.core.schema import PROGRESS_BILLING

    d = doc([line(1, 7360.0, "6010", ["GST"], desc="Work completed this period", cc="CC100")],
            [tl("GST", "", 0.05, 7360.0, 368.0)], prov="AB", vendor_name="Prairie Office Supply Ltd.",
            invoice_number=f"PB-{inv_id}", payment_terms="Net 30")  # fmt: skip
    inv = coded(d, inv_id=inv_id)
    inv["final_output"][PROGRESS_BILLING] = {"this_period": 7360.0, "holdback": holdback, "taxes": {"GST": 368.0},
                                             "amount_due": 7728.0 - holdback, "release": False,
                                             "adds_up": True}  # fmt: skip
    return inv


def test_a_progress_billing_goes_with_its_own_document_type_on_the_pay_item_and_the_g_l_lines_together():
    """J-13, J-14, J-20, D-379: with ``progress_document_type`` ZP, a subcontract's progress billing is sent as ZP in
    VLDCT and in each G/L line's VNDCT alike, and the keying sheet's Document type says ZP. A plain invoice stays PV, a
    credit takes the credit type, and with the setting blank (the default) the billing is PV as before."""
    js = settings(progress_document_type="ZP", credit_document_type="PD")
    heads, dists, _ = jde_zfiles.voucher_rows(progress(), TRADE, js, on=ON_DAY)
    assert {h["VLDCT"] for h in heads} == {d["VNDCT"] for d in dists} == {"ZP"}
    assert header(invoice("Prairie Office Supply Ltd."), js, TRADE)["VLDCT"] == "PV"
    assert header(invoice(grand_total=-1302.0), js, TRADE)["VLDCT"] == "PD"
    heads, dists, _ = jde_zfiles.voucher_rows(progress(), TRADE, settings(), on=ON_DAY)
    assert {h["VLDCT"] for h in heads} == {d["VNDCT"] for d in dists} == {"PV"}
    (billing,) = sheet([progress()], js)
    assert field(billing, "Document type").value == "ZP"
    (before,) = sheet([progress()], settings())
    assert "Document type" not in [c.value for row in before for c in row]
    # Read off the settings: capitals, two characters; a type of another length is refused like the document type
    assert jde_settings.JdeSettings.from_json('{"progress_document_type": "zp"}').progress_document_type == "ZP"
    assert jde_settings.settings_problems(jde_settings.JdeSettings(progress_document_type="Z")) == [
        "The progress billings' document type (VLDCT) must be 2 characters, or blank."]  # fmt: skip


def test_a_billing_keyed_on_a_subcontracts_rows_is_a_progress_billing_though_none_was_read_off_its_page():
    """D-379: an invoice whose kept voucher match keys a row of a subcontract (an order type of Settings'
    subcontracts, made-up ZB beside OS, or a line holding back a retainage percent) is a progress billing for its
    document type; a row of a plain order (made-up ZM) is not."""
    from dataclasses import asdict

    from ap_coder.coding.po import MatchRow
    from ap_coder.core.schema import VOUCHER_MATCH
    from ap_coder.erp import jde_voucher

    def kept(order_type, retainage=None):
        row = MatchRow(1, "Site work", "4500037", order_type, "00001", "1.000", None, "", 7360.0, "", None,
                       no_quantity=True, retainage=retainage)  # fmt: skip
        return {VOUCHER_MATCH: {"rows": [asdict(row)]}}

    js = settings(po_subcontract_types=["OS", "ZB"])
    assert [jde_voucher.is_progress_billing(kept(t), js) for t in ("OS", "ZB", "ZM")] == [True, True, False]
    assert jde_voucher.is_progress_billing(kept("ZM", 10.0), js)
    assert not jde_voucher.is_progress_billing({}, js)


# --- 4. The closely related election, from the invoice to the batch files (T-16) --------------------------------------


def test_a_company_of_the_group_in_the_election_charging_nothing_goes_exempt_with_its_terms_and_offset(tmp_path):
    """D-380: supplier 20001, which the supplier master marks a company of the group (offset class ZIC) and the
    election list has (T-16), bills 8,640.00 and charges nothing. Its checks say no NO_TAX_CHARGED (the supply is
    deemed made for nothing, ETA s.156(2)); approved, its voucher goes with the exempt code: tax 0.00 on 0.00 taxable,
    8,640.00 not taxable, the G/L line 8,640.00, terms code IM and offset class ZIC. Before it is in the list (the
    mark alone puts no supplier in the election): NO_TAX_CHARGED as before. In the list, charging GST 432.00:
    INTERCOMPANY_TAX_NOT_PAYABLE."""
    from ap_coder.ai.pipeline import finalise_coding
    from ap_coder.core.config import Settings
    from ap_coder.core.schema import InvoiceCoding
    from ap_coder.core.store import load_sample_setup

    store = Store(tmp_path / "ap.db")
    load_sample_setup(store)
    marked(store)
    jde_settings.save(store, jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, default_bu="CORP",
                                                      intercompany_terms_code="IM", send_gl_offset=True))  # fmt: skip

    def checked(taxes=()):
        d = doc([line(1, 8640.0, "5100", [t["tax_type"] for t in taxes])], list(taxes), prov="AB",
                vendor_name="Northgate Group Services Ltd", invoice_number="NG-48", payment_terms="Net 30")  # fmt: skip
        out, report = finalise_coding(InvoiceCoding.model_validate(d), store.reference_data(), Settings(), store=store)
        return out, {i.code for i in report.issues}

    assert "NO_TAX_CHARGED" in checked()[1]  # not in the election list
    assert "INTERCOMPANY_TAX_NOT_PAYABLE" not in checked([tl("GST", "", 0.05, 8640.0, 432.0)])[1]
    store.set_setting("intercompany_elected", GROUP)
    assert "INTERCOMPANY_TAX_NOT_PAYABLE" in checked([tl("GST", "", 0.05, 8640.0, 432.0)])[1]  # in it, charging GST
    out, codes = checked()
    assert "NO_TAX_CHARGED" not in codes  # in it, charging nothing
    invoice_id = store.add_invoice(tmp_path / "NG-48.pdf", out, {})
    store.approve_invoice(invoice_id, out, "Pat Tester")
    js, invoices = jde_settings.load(store), store.get_invoices([invoice_id])
    assert jde.validate(invoices, js, store.vendor_ids()) == {}
    sent = files(invoices, js)
    head, row = (r.split(",") for r in jde_zfiles.export_batch(invoices, js, store.vendor_ids(), batch=1, on=ON_DAY)[
        jde_zfiles.HEADER_FILE].decode("utf-8").splitlines())  # fmt: skip
    pay_item = dict(zip(head, row, strict=True))
    assert {k: pay_item[k] for k in ("VLAN8", "VLEXR1", "VLAG", "VLATXA", "VLATXN", "VLSTAM", "VLPTC", "VLGLC")} == {
        "VLAN8": GROUP, "VLEXR1": "E", "VLAG": "", "VLATXA": "0", "VLATXN": "864000", "VLSTAM": "0", "VLPTC": "IM",
        "VLGLC": "ZIC"}  # fmt: skip
    (dist,) = [dict(zip(sent[jde_zfiles.DIST_FILE][0].split(","), r.split(","), strict=True))
               for r in sent[jde_zfiles.DIST_FILE][1:]]  # fmt: skip
    assert dist["VNAA"] == "864000"


def test_ready_to_export_checks_each_invoice_with_the_supplier_masters_marks_as_a_batch_does(tmp_path, monkeypatch):
    """B-3160: Ready to export's rows (``exports.ready_problems``) were checked with JD Edwards' settings without the
    supplier master's marks (the companies of the group, each supplier's offset class), which a batch reads
    (``jde_settings.load``): what it held could differ from what the batch holds. Both check with the same settings
    now, and a mark changed is a new check."""
    from ap_coder.web.pages import exports

    store = Store(tmp_path / "ap.db")
    marked(store)
    jde_settings.save(store, jde_settings.JdeSettings(intercompany_terms_code="IM", send_gl_offset=True))
    seen = []
    checked = exports.jde_problems
    monkeypatch.setattr(exports, "jde_problems", lambda *a: seen.append(a[2]) or checked(*a))
    exports.ready_problems(store, [], files=True)
    exports.jde_check(store, [], files=True)
    marks = [(s.group_suppliers, s.gl_offsets) for s in seen]
    assert marks == [({GROUP: "its G/L offset class ZIC"}, {GROUP: "ZIC"})] * 2, marks
    store.set_setting(INTERCOMPANY_CLASSES_SETTING, "")
    exports.ready_problems(store, [], files=True)
    assert len(seen) == 3 and seen[-1].group_suppliers == {}


def test_a_company_of_the_group_keyed_with_the_intercompany_terms_code_sends_no_due_date_of_its_printed_terms():
    """B-3186: a voucher of a company of the group went with the intercompany terms code IM but with the due date of its
    printed terms (Net 30) on the batch files (VLDDJ) and the keying sheet, so JD Edwards used that date, not the one
    of IM (J-65: it works the due date out from the terms code only when none is given). With the intercompany code
    no due date is sent or keyed, whether worked out from the printed terms or printed; the review screen says JD
    Edwards works it out from that code. A trade supplier, the setting blank and a credit memo (no terms code, its
    own date: B-896) are as before."""
    from ap_coder.erp import jde_review

    js = settings(intercompany_terms_code="IM")
    for inv in (invoice(), invoice(due_date="2026-06-19")):  # (dated 2026-05-01: Net 30's due date 2026-05-31)
        assert (header(inv, js)["VLPTC"], header(inv, js)["VLDDJ"]) == ("IM", "")
        (group,) = sheet([inv], js)
        assert field(group, "Due date").value is None
        rows = {r["column"]: r["value"] for r in jde_review.voucher_view(inv["final_output"], js, GROUP)["rows"]}
        assert rows["VLDDJ"] == "Not sent: JD Edwards works it out from the intercompany terms code IM"
    trade = invoice("Prairie Office Supply Ltd.", inv_id=2)
    assert header(trade, js, TRADE)["VLDDJ"] == header(invoice(), settings())["VLDDJ"] == 126151  # (2026-05-31)
    (kept,) = sheet([trade], js)
    assert field(kept, "Due date").value == dt.datetime(2026, 5, 31)
    credit = invoice(grand_total=-1302.0)
    assert (header(credit, js)["VLPTC"], header(credit, js)["VLDDJ"]) == ("", 126121)  # (its own date, 2026-05-01)


def test_a_due_date_not_sent_with_the_intercompany_terms_code_is_not_held_for_its_year():
    """B-3209: a company of the group's voucher sends no due date with the intercompany terms code (B-3186), so a
    printed due date out of JD Edwards' years (1900 to 2899) is not checked: nothing of it is sent. A trade supplier's
    is held."""
    js = settings(intercompany_terms_code="IM")
    far = invoice(due_date="3026-06-19")  # (a misread year)
    assert jde.validate([far], js, lambda _final: GROUP) == {}
    assert header(far, js)["VLDDJ"] == ""
    trade = invoice("Prairie Office Supply Ltd.", inv_id=2, due_date="3026-06-19")
    (problems,) = jde.validate([trade], js, lambda _final: TRADE).values()
    assert any("outside what JD Edwards dates hold" in p for p in problems)


def test_with_the_suppliers_own_terms_a_company_of_the_groups_note_names_them_not_the_printed_terms():
    """B-3683: with the due date from the supplier's own terms (D-406), a voucher of a company of the group still goes
    with the intercompany terms code IM (D-377), but the keying sheet's note said it was IM "not the printed “Net
    30”", while without the intercompany code it would have gone with none, JD Edwards taking the supplier's own
    terms."""
    (group,) = sheet([invoice()], settings(intercompany_terms_code="IM", due_from_supplier=True))
    assert field(group, "Payment terms").value == "IM"
    assert said(group, "Note")[0] == (
        "Intercompany: the supplier master marks supplier 20001 a company of the group (its G/L offset class ZIC), so "
        "Payment terms is IM (Settings → JD Edwards E1), not the supplier's own terms.")  # fmt: skip
