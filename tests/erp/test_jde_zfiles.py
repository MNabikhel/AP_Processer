"""The Z-files of a PO-matched voucher (``erp.jde_zfiles``, D-284): F0411Z1's PO and F0411Z1T's rows say what the
keying sheet keys (``jde_keying``, ``jde_match.keyed_match``)."""

import csv
import io
import zipfile

import openpyxl

from ap_coder.core.memory import vendor_key
from ap_coder.core.store import Store
from ap_coder.erp import jde_keying, jde_settings, jde_zfiles
from tests.erp.test_jde_keying import PROMO, po_invoice, promo_lookup

PO_MATCHED = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_GROSS, po_matched=True,
                                      an8_overrides={vendor_key(PROMO): "4471001"})  # fmt: skip


def _csv(data: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


def _approved(store: Store, final: dict, tmp_path) -> int:
    invoice_id = store.add_invoice(tmp_path / "118204.pdf", final, {})
    store.approve_invoice(invoice_id, final, "Pat Tester")
    return invoice_id


def test_a_po_matched_voucher_whose_lines_number_again_from_1_keys_each_line_on_its_own_po_line(tmp_path):
    """B-2920: F0411Z1T's LNID was looked up by the invoice line's number, so on an invoice that numbers its lines
    again from 1 (page 2), the cooler bags (line 1 of page 1) went to PO line 13.000, the setup's (line 1 of page 2):
    both rows named 13.000 while the keying sheet keys the bags on 12.000. Each line now takes the row of the voucher
    match made from it, as the sheet does, and a line with none (on no PO line, the match held) none."""
    from dataclasses import replace

    from ap_coder.web.pages.exports import jde_file
    from tests.coding.test_po import _jde_pos

    store = Store(tmp_path / "ap.db")
    _jde_pos(store)
    jde_settings.save(store, PO_MATCHED)
    final = po_invoice()["final_output"]
    for li, n in zip(final["line_items"], (1, 1, 2), strict=True):  # page 2 starts again at 1: the setup, the freight
        li["line_number"] = n
    invoice_id = _approved(store, final, tmp_path)
    batch = store.create_export_batch([invoice_id], jde_settings.FORMAT, actor="Pat Tester")
    with zipfile.ZipFile(io.BytesIO(jde_file(store, batch)[0])) as zf:
        sent = _csv(zf.read(jde_zfiles.MATCH_FILE))
    assert [(m["DSC1"], m["LNID"], m["UORG"], m["AEXP"]) for m in sent] == [
        ("CB-220 Non-Woven Lunch Cooler", "12.000", "100", "59900"),
        ("SETUP Lunch Cooler Setup", "13.000", "1", "5750"),
        ("Charges not in the line table", "14.000", "1", "3200")]  # fmt: skip
    invoices = store.get_invoices([invoice_id])
    matches = jde_keying.po_matches(store, invoices)
    (keyed,), held = jde_keying.vouchers(invoices, PO_MATCHED, promo_lookup, po_matches=matches)
    assert held == [] and [m.line for m in keyed.matches] == [m["LNID"] for m in sent]
    # The bags on no PO line (their row left out, the match held): none for them, the setup still on its own
    matched = matches[invoice_id]
    held_match = replace(matched, rows=matched.rows[1:], held=["line 1 matches no line of PO 40917"])
    _, _, rows = jde_zfiles.voucher_rows(invoices[0], "4471001", PO_MATCHED, matched=held_match)
    assert [m["LNID"] for m in rows] == ["", "13.000", "14.000"]


# --- A change order's line (order suffix 001) beside the order's own line of its number (B-3072, J-29) -------------

_SUFFIXED = ["Order Number", "Or Ty", "Order Co", "Order Suffix", "Supplier Name", "Line Number", "Line Description",
             "Quantity Ordered", "Unit Cost", "Original Ordered Amount", "Account Number"]  # fmt: skip
SUFFIX_SUPPLIER = "MADE-UP SUPPLY LTD"


def _suffixed_store(tmp_path, suffixes=("000", "001")):
    """Order 4500046 OP 00001: line 1.000 of the order itself (rebar) and, with suffix 001, line 1.000 of its change
    order (gravel), each its own line; then the order's line 2.000."""
    from ap_coder.coding.po import map_columns, rows_from_records

    store = Store(tmp_path / "ap.db")
    rows = [(suffixes[0], 1, "REBAR 15M", 100, 12.4, 1240.0), (suffixes[1], 1, "EXTRA GRAVEL", 50, 18.6, 930.0),
            ("000", 2, "SITE SUPERVISION", 10, 55.0, 550.0)]  # fmt: skip
    records = [dict(zip(_SUFFIXED, [4500046, "OP", "00001", sfx, SUFFIX_SUPPLIER, n, words, qty, cost, amount,
                                    "CC200.6010"], strict=True))
               for sfx, n, words, qty, cost, amount in rows]  # fmt: skip
    read, _ = rows_from_records(records, map_columns(_SUFFIXED))
    store.import_purchase_orders(read)
    return store


def _suffixed_invoice(inv_id=1):
    """Gravel of the change order's line, then rebar of the order's own line of the same number, and their GST."""
    from tests.erp.test_jde_gl_mode import coded, doc, line, tl

    lines = [line(1, 930.0, "6010", ["GST"], desc="EXTRA GRAVEL", cc="CC200"),
             line(2, 1240.0, "6010", ["GST"], desc="REBAR 15M", cc="CC200")]  # fmt: skip
    lines[0].update(quantity=50, unit_price=18.6)
    lines[1].update(quantity=100, unit_price=12.4)
    d = doc(lines, [tl("GST", "", 0.05, 2170.0, 108.5)], prov="AB", vendor_name=SUFFIX_SUPPLIER,
            invoice_number="MS-7", po_number="4500046")  # fmt: skip
    return coded(d, inv_id=inv_id)


SUFFIX_SETTINGS = jde_settings.JdeSettings(amount_mode=jde_settings.AMOUNT_TAX, po_matched=True,
                                           an8_overrides={vendor_key(SUFFIX_SUPPLIER): "10023"})  # fmt: skip


def test_a_kept_match_on_a_change_orders_line_is_counted_on_that_line_not_on_the_orders_own_of_its_number(tmp_path):
    """B-3141, B-3072 (J-29: SFXO is part of an order line's key): a kept voucher match was mapped back to the PO's
    lines by the line number alone (``po._by_erp_line``), so of order 4500046's line 1.000 and its change order's
    line 1.000 (suffix 001) one took the other's place: the rebar billed on the order's own line was counted on the
    change order's. Each row now carries its PO line's suffix, and is mapped by both."""
    from ap_coder.coding import po as po_mod
    from ap_coder.core.schema import VOUCHER_MATCH, InvoiceCoding

    store = _suffixed_store(tmp_path)
    inv = _suffixed_invoice()
    final = inv["final_output"]
    coding = InvoiceCoding.model_validate({k: v for k, v in final.items() if k != "gl_distribution"})
    matched = po_mod.voucher_match(po_mod.match_invoice(coding, store), "4500046")
    assert matched.held == [] and [(r.line, r.order_suffix) for r in matched.rows] == [("1.000", "001"),
                                                                                         ("1.000", "")]  # fmt: skip
    final[VOUCHER_MATCH] = po_mod.kept_match(matched)
    assert "order_suffix" not in final[VOUCHER_MATCH]["rows"][1]  # (the order's own: kept as before)
    invoice_id = store.add_invoice(tmp_path / "MS-7.pdf", final, {})
    store.approve_invoice(invoice_id, final, "Pat Tester")
    po = store.purchase_order("00001-OP-4500046")
    numbers = {li["description"]: li["line_number"] for li in po["lines"]}
    _at, keyed = store.approved_matches([invoice_id])[invoice_id]
    assert po_mod._keyed_lines(keyed, final["line_items"], po_mod._by_erp_line(po["lines"])) == [
        numbers["EXTRA GRAVEL"], numbers["REBAR 15M"]]  # fmt: skip
    assert [(r.line, r.order_suffix) for r in po_mod.kept_voucher_match(final).rows] == [("1.000", "001"),
                                                                                           ("1.000", "")]  # fmt: skip


def test_a_change_orders_row_says_its_suffix_on_the_keying_sheet_and_in_the_match_file_only_when_there_is_one(
        tmp_path):  # fmt: skip
    """B-3141: the keying sheet's Voucher Match block has a Sfx column when a row is a change order's (suffix 001;
    the order's own rows say 000), and F0411Z1T an SFXO column after KCOO (that file's layout is to be confirmed with
    the JDE team). An order whose lines are all its own (suffix 000) has neither: as before."""
    for suffixes, shown in ((("000", "001"), True), (("000", "000"), False)):
        (tmp_path / str(shown)).mkdir()
        store = _suffixed_store(tmp_path / str(shown), suffixes)
        inv = _suffixed_invoice()
        matches = jde_keying.po_matches(store, [inv])
        (keyed,), held = jde_keying.vouchers([inv], SUFFIX_SETTINGS, None, po_matches=matches)
        assert held == []
        columns = jde_keying.match_columns(keyed)
        files = jde_zfiles.export_batch([inv], SUFFIX_SETTINGS, None, batch=1, po_matches=matches)
        sent = _csv(files[jde_zfiles.MATCH_FILE])
        if shown:
            assert columns[:5] == ["Order Number", "Or Ty", "Order Co", "Sfx", "Line Number"]
            assert [(m.order_suffix, m.line) for m in keyed.matches if m.on_po] == [("001", "1.000"), ("", "1.000")]
            assert list(sent[0])[6:9] == ["KCOO", "SFXO", "LNID"]
            assert [(m["SFXO"], m["LNID"], m["DSC1"]) for m in sent] == [("001", "1.000", "EXTRA GRAVEL"),
                                                                         ("", "1.000", "REBAR 15M")]  # fmt: skip
            book = openpyxl.load_workbook(io.BytesIO(jde_keying.build_xlsx([keyed], [])))
            rows = [r[:5] for r in book[jde_keying.SHEET].iter_rows(values_only=True) if r[0] == "4500046"]
            assert rows == [("4500046", "OP", "00001", "001", "1.000"), ("4500046", "OP", "00001", "000", "1.000")]
        else:
            assert "Sfx" not in columns and list(sent[0]) == jde_zfiles.MATCH_COLUMNS


# --- The batch files' guards ---------------------------------------------------------------------------------------


def test_every_g_l_line_joins_a_pay_item_of_its_own_voucher_by_user_batch_and_transaction(tmp_path):
    """J-20: R04110ZA joins F0911Z1 to F0411Z1 on EDUS, EDBT and EDTN. Over a batch of three vouchers, sequential and
    one pay item a G/L line (match header), every G/L line's three keys are a pay item's, its own voucher's (by its
    invoice number), never another's; with one pay item a line its EDLN is that pay item's too. In separate account
    columns, VNAM (the account mode of the one-field account) is left blank."""
    from tests.erp.test_jde_keying import lookup, one_line, quebec, split
    from tests.erp.test_jde_keying import settings as keying_settings

    invoices = [one_line(), split(), quebec()]
    for numbering in (jde_settings.SEQUENTIAL, jde_settings.MATCH_HEADER):
        for mode in (jde_settings.ACCOUNT_ANI, jde_settings.ACCOUNT_COLUMNS):
            js = keying_settings(line_numbering=numbering, account_mode=mode)
            files = jde_zfiles.export_batch(invoices, js, lookup, batch=7)
            heads, dists = _csv(files[jde_zfiles.HEADER_FILE]), _csv(files[jde_zfiles.DIST_FILE])
            keys = {(h["VLEDUS"], h["VLEDBT"], h["VLEDTN"]): h["VLVINV"] for h in heads}
            assert len(keys) == 3 and len(dists) == 5
            assert all(keys.get((d["VNEDUS"], d["VNEDBT"], d["VNEDTN"])) == d["VNEXR"] for d in dists), numbering
            if numbering == jde_settings.MATCH_HEADER:
                items = {(h["VLEDTN"], h["VLEDLN"]) for h in heads}
                assert all((d["VNEDTN"], d["VNEDLN"]) in items for d in dists)
            assert {d["VNAM"] for d in dists} == ({"2"} if mode == jde_settings.ACCOUNT_ANI else {""})


def test_a_pay_status_of_paid_is_refused_as_the_batch_files_send_no_payment():
    """J-19, J-59, D-381: no edit of JD Edwards refuses a batch voucher sent as P (paid), but AP Coder sends no
    payment, so Settings' pay status P stops any export (``settings_problems``), whatever its case; A and H are
    sent."""
    said = ("Pay status (VLPST) can't be P (paid): AP Coder sends no payment, so a voucher is never loaded as paid. "
            "Use A (approved), or the status your vouchers wait for approval with.")  # fmt: skip
    for status in ("P", " p "):
        assert jde_settings.settings_problems(jde_settings.JdeSettings(pay_status=status)) == [said]
    assert [jde_settings.settings_problems(jde_settings.JdeSettings(pay_status=s)) for s in ("A", "H", "")] == [[]] * 3
