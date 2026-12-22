"""D-267: a purchase order is its number, order type and order company. The same number in two companies is two
orders whose lines never mix; an invoice quoting it bills the one of its supplier, else of its company, else none
(held for a person, never a guess)."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from ap_coder.coding.po import match_invoice, pick_order
from ap_coder.core.keys import order_key
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store
from ap_coder.core.store.learning import one_snapshot
from ap_coder.core.store.vendors import SKIP_WORDS_SETTING


def _line(number, company, supplier, description, price, order_type="OP", line=1, quantity=10):
    return {"po_number": number, "vendor_name": supplier, "supplier_number": "", "order_type": order_type,
            "order_company": company, "line_number": line, "erp_line": f"{line}.000", "description": description,
            "quantity": quantity, "unit_price": price, "amount": quantity * price, "received_quantity": None,
            "gl_code": "", "cost_center": "", "status": "open", "currency": "CAD"}  # fmt: skip


def _invoice(supplier, number, price, company="", quantity=2, invoice="INV-1"):
    return {"vendor_name": supplier, "invoice_number": invoice, "invoice_date": "2026-11-02", "po_number": number,
            "currency": "CAD", "subtotal": quantity * price, "tax_total": 0, "grand_total": quantity * price,
            "confidence_score": 0.9, "company": company,
            "line_items": [{"line_number": 1, "description": "Rebar 15M", "quantity": quantity, "unit_price": price,
                            "amount": quantity * price, "predicted_gl_code": "5100"}]}  # fmt: skip


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ap.db")
    s.import_purchase_orders([
        _line("4512", "100", "Lakeside Steel Ltd", "Rebar 15M", 12.0),
        _line("4512", "200", "Lakeside Steel Ltd", "Rebar 15M", 14.0),
        _line("4512", "200", "Lakeside Steel Ltd", "Tie wire", 3.0, line=2),
        _line("7001", "100", "Harbour Concrete Inc", "Ready mix", 150.0),
        _line("7001", "300", "Prairie Rentals Co", "Scissor lift", 900.0, quantity=1),
    ])  # fmt: skip
    return s


def test_the_same_po_number_in_two_companies_is_two_orders_whose_lines_never_mix(store):
    first, second = (
        store.purchase_order(order_key("4512", "OP", "100")),
        store.purchase_order(order_key("4512", "OP", "00200")),
    )
    assert (first["order_company"], second["order_company"]) == ("00100", "00200")
    assert [li["unit_price"] for li in first["lines"]] == [12.0]
    assert [li["description"] for li in second["lines"]] == ["Rebar 15M", "Tie wire"]
    assert [o["po_key"] for o in store.orders_numbered("4512")] == ["00100-OP-4512", "00200-OP-4512"]
    assert order_key("PO-4512") == "4512"  # a file naming no type or company: its number, as before


def test_an_invoice_bills_the_order_of_its_supplier_when_the_number_is_shared(store):
    match = match_invoice(InvoiceCoding.model_validate(_invoice("Prairie Rentals Co", "7001", 900.0, quantity=1)),
                          store)  # fmt: skip
    assert match.found and match.po["order_company"] == "00300"
    assert "PO_AMBIGUOUS" not in {f[1] for f in match.findings}


def test_one_supplier_with_the_number_in_two_companies_is_held_until_its_company_is_known(store):
    held = match_invoice(InvoiceCoding.model_validate(_invoice("Lakeside Steel Ltd", "4512", 14.0)), store)
    assert not held.found and held.po is None and len(held.orders) == 2
    assert [f[:2] for f in held.findings] == [("warning", "PO_AMBIGUOUS")]
    assert "company 00100 OP, Lakeside Steel Ltd; company 00200 OP" in held.findings[0][2]
    picked = match_invoice(InvoiceCoding.model_validate(_invoice("Lakeside Steel Ltd", "4512", 14.0, "200")), store)
    assert picked.found and picked.po["po_key"] == "00200-OP-4512"
    assert {f[1] for f in picked.findings} == {"PO_MATCHED"}


def test_an_invoice_of_another_company_than_its_orders_is_said_and_always_goes_to_a_person(store, tmp_path):
    """B-2686: an invoice given company 00100 (picked on the review screen, or decided by the supplier's history before
    the POs were loaded) quoting 7001, an order of Prairie Rentals Co alone, of company 00300, was matched to that
    order and nothing said: approved in bulk, its voucher keyed under 00100 naming an order of 00300."""
    from ap_coder.capture.supplier import ALWAYS_A_PERSON
    from ap_coder.ops.help import CHECKS

    picked = match_invoice(InvoiceCoding.model_validate(_invoice("Prairie Rentals Co", "7001", 900.0, "100",
                                                                 quantity=1)), store)  # fmt: skip
    assert picked.found and picked.po["order_company"] == "00300"
    found = {f[1]: f for f in picked.findings}
    assert found["PO_COMPANY_DIFFERS"][0] == "warning"
    assert found["PO_COMPANY_DIFFERS"][2] == ("PO 7001 is an order of company 00300, not of 00100, the company this "
                                              "invoice is for: check the company, or the PO number")  # fmt: skip
    assert "PO_COMPANY_DIFFERS" in ALWAYS_A_PERSON and CHECKS["PO_COMPANY_DIFFERS"].title == "PO of another company"
    same = match_invoice(InvoiceCoding.model_validate(_invoice("Prairie Rentals Co", "7001", 900.0, "300",
                                                               quantity=1)), store)  # fmt: skip
    assert "PO_COMPANY_DIFFERS" not in {f[1] for f in same.findings}  # (its own company's, or none decided)
    none = match_invoice(InvoiceCoding.model_validate(_invoice("Prairie Rentals Co", "7001", 900.0, quantity=1)), store)
    assert "PO_COMPANY_DIFFERS" not in {f[1] for f in none.findings}


def test_what_an_invoice_bills_counts_on_its_own_companys_order_only(store, tmp_path):
    store.add_invoice(tmp_path / "a.pdf", _invoice("Lakeside Steel Ltd", "4512", 14.0, "00200"), {})
    store.add_invoice(tmp_path / "b.pdf", _invoice("Lakeside Steel Ltd", "4512", 14.0, invoice="INV-2"), {})  # held
    store.add_invoice(tmp_path / "c.pdf", _invoice("Harbour Concrete Inc", "7001", 150.0, invoice="H-1"), {})
    billed = {p["po_key"]: (p["invoices"], p["billed"]) for p in store.purchase_orders()}
    assert billed["00200-OP-4512"] == (1, 28.0)
    assert billed["00100-OP-4512"] == (0, 0.0)
    assert billed["00100-OP-7001"] == (1, 300.0) and billed["00300-OP-7001"] == (0, 0.0)
    assert [r["invoice_number"] for r in store.po_invoices("00200-OP-4512")] == ["INV-1"]
    assert store.po_invoices("00100-OP-4512") == []
    rows, _, _ = store.billing_rows(["00200-OP-4512", "00100-OP-4512"], [])
    assert sorted(r[2] or "" for r in rows) == ["", "00200-OP-4512"] and None in [r[2] for r in rows]  # held: neither


def test_the_vendor_list_is_not_read_again_for_each_invoice_of_a_number_two_orders_share(store, tmp_path, monkeypatch):
    """B-4250: which invoices bill an order whose number another order has asks the vendor list's supplier numbers, and
    asked them inside a read of one moment, where nothing kept was taken: the whole list (25,000 vendors) was read and
    worked out again for every such invoice checked. What is kept is taken there while the list has not changed, and
    a change of the list is seen at the next invoice."""
    rows = [{"vendor_name": "Lakeside Steel Ltd", "erp_id": "20001"}]
    store.import_vendor_master(rows)
    store.add_invoice(tmp_path / "a.pdf", _invoice("Lakeside Steel Ltd", "4512", 14.0, "200", invoice="INV-9"), {})
    read, whole = [], Store._vendor_ids
    monkeypatch.setattr(Store, "_vendor_ids", lambda self, *words: read.append(1) or whole(self, *words))
    coding = InvoiceCoding.model_validate(_invoice("Lakeside Steel Ltd", "4512", 14.0, "200"))

    def check() -> int:
        read.clear()
        with store.session():
            assert match_invoice(coding, store).po["po_key"] == "00200-OP-4512"
        return len(read)

    assert check() == 1
    assert [check(), check()] == [0, 0]
    store.import_vendor_master([{"vendor_name": "Lakeside Steel Ltd", "erp_id": "20002"}])
    assert check() == 1 and store.vendor_ids()["lakeside steel"] == "20002"


def test_the_supplier_numbers_kept_answer_a_read_of_one_moment_only_while_the_vendor_list_is_as_it_was(store):
    """B-4250: inside a read of one moment, the numbers kept are taken only when made of the vendor list that read
    sees: one begun before a change goes on with the list as it was, one begun after it has the new number."""
    store.import_vendor_master([{"vendor_name": "Lakeside Steel Ltd", "erp_id": "20001"}])
    other = Store(store.path)
    with store.session(), store._conn() as conn:
        with one_snapshot(conn):
            assert store.vendor_ids(snapshot=True)["lakeside steel"] == "20001"
            with ThreadPoolExecutor(1) as pool:  # (another page's connection)
                pool.submit(other.import_vendor_master,
                            [{"vendor_name": "Lakeside Steel Ltd", "erp_id": "20002"}]).result()  # fmt: skip
                assert pool.submit(other.vendor_ids).result()["lakeside steel"] == "20002"  # (kept from now on)
            assert store.vendor_ids(snapshot=True)["lakeside steel"] == "20001"
        with one_snapshot(conn):
            assert store.vendor_ids(snapshot=True)["lakeside steel"] == "20002"


def test_a_word_that_marks_a_retired_supplier_saved_is_seen_by_the_supplier_numbers_kept(store):
    """B-4256: the supplier numbers find a name by the words that mark a retired supplier too, a setting apart from the
    vendor list: saved, the numbers kept still went by the words from before, and a read of one moment, which worked
    them out afresh, took them too (B-4250)."""
    store.import_vendor_master([{"vendor_name": "Lakeside Steel Ltd", "erp_id": "20001"}])
    number = {}
    for words in ("", "OLDNAME", ""):
        store.set_setting(SKIP_WORDS_SETTING, words)
        with store.session(), store._conn() as conn, one_snapshot(conn):
            inside = store.vendor_ids(snapshot=True).number_of("OLDNAME Lakeside Steel Ltd")
        number[words] = store.vendor_ids().number_of("OLDNAME Lakeside Steel Ltd")
        assert inside == number[words] == store._vendor_ids().number_of("OLDNAME Lakeside Steel Ltd")
    assert number == {"": "", "OLDNAME": "20001"}


def test_pick_order_never_guesses():
    a = {"po_key": "a", "vendor_key": "x", "supplier_number": "", "order_company": "00100"}
    b = {"po_key": "b", "vendor_key": "x", "supplier_number": "", "order_company": "00200"}
    c = {"po_key": "c", "vendor_key": "", "supplier_number": "04410", "order_company": "00300"}
    assert pick_order([a], "y") is a  # one order: it, whoever's (its supplier is checked as before)
    assert pick_order([a, b], "x") is None and pick_order([a, b], "y", company="100") is None
    assert pick_order([a, b], "x", company="100") is a
    assert pick_order([a, b, c], "z", "4410") is c  # by the supplier's number


def test_a_jd_edwards_po_kept_by_its_number_is_kept_again_under_its_company_and_type(tmp_path):
    db = Store(tmp_path / "old" / "ap.db").path
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DROP INDEX purchase_orders_number")
        conn.execute("ALTER TABLE purchase_orders DROP COLUMN number_key")
        conn.execute("INSERT INTO purchase_orders (po_key, po_number, updated_at, order_type, order_company) VALUES "
                     "('4512', 'PO-4512', '2026-11', 'OP', '00200'), ('81', '81', '2026-11', '', '')")  # fmt: skip
        conn.execute("INSERT INTO po_lines (po_key, line_number, description, quantity, unit_price, amount) VALUES "
                     "('4512', 1, 'Rebar', 2, 40, 80), ('81', 1, 'Toner', 1, 5, 5)")  # fmt: skip
        conn.execute("UPDATE settings SET value = '31' WHERE key = 'schema_version'")
    store = Store(db)
    assert [li["description"] for li in store.purchase_order("00200-OP-4512")["lines"]] == ["Rebar"]
    assert (
        store.purchase_order("4512")["po_key"] == "00200-OP-4512" and store.purchase_order("81")["number_key"] == "81"
    )
    assert [o["po_key"] for o in store.orders_numbered("4512")] == ["00200-OP-4512"]


def test_a_voucher_match_on_a_po_number_of_two_orders_says_so_not_that_it_is_not_loaded(store):
    """B-2664: a PO number that is two orders of one supplier, none of them the invoice's company, holds its
    voucher (no order is guessed), but the keying sheet and the review screen's voucher said "PO 4512 is not in the
    purchase orders loaded: load its open lines from JD Edwards", which it is, twice. It says which orders it is."""
    from ap_coder.coding.po import voucher_match

    held = match_invoice(InvoiceCoding.model_validate(_invoice("Lakeside Steel Ltd", "4512", 14.0, "00300")), store)
    assert voucher_match(held, "4512").held == [
        "PO 4512 is 2 purchase orders (company 00100 OP, Lakeside Steel Ltd; company 00200 OP, Lakeside Steel Ltd), "
        "none of them told by the invoice's supplier and company: pick the invoice's company, or match it in JD "
        "Edwards by hand"]  # fmt: skip


def test_a_po_kept_by_its_number_alone_and_loaded_again_with_its_company_and_type_is_one_order(tmp_path):
    """B-2665: a PO loaded from a file that named no order type or company is kept by its number (D-267). Loaded again
    from JD Edwards' export, with them, it was a second order of that number beside the first: every invoice quoting
    it was PO_AMBIGUOUS, matched to neither and billing neither. The order loaded with its company and type replaces
    the one kept by its number alone."""
    s = Store(tmp_path / "ap.db")
    s.import_purchase_orders([{**_line("4512", "", "Lakeside Steel Ltd", "Rebar 15M", 12.0), "order_type": "",
                               "erp_line": ""}])  # fmt: skip
    assert [o["po_key"] for o in s.orders_numbered("4512")] == ["4512"]
    counts = s.import_purchase_orders([_line("4512", "100", "Lakeside Steel Ltd", "Rebar 15M", 12.0)])
    assert [o["po_key"] for o in s.orders_numbered("4512")] == ["00100-OP-4512"] and counts["updated"] == 1
    match = match_invoice(InvoiceCoding.model_validate(_invoice("Lakeside Steel Ltd", "4512", 12.0)), s)
    assert match.found and {f[1] for f in match.findings} == {"PO_MATCHED"}
    # Another supplier's order of a number kept by it alone is another order: both kept
    s.import_purchase_orders([{**_line("7001", "", "Harbour Concrete Inc", "Ready mix", 150.0), "order_type": ""}])
    s.import_purchase_orders([_line("7001", "300", "Prairie Rentals Co", "Scissor lift", 900.0, quantity=1)])
    assert [o["po_key"] for o in s.orders_numbered("7001")] == ["00300-OP-7001", "7001"]
