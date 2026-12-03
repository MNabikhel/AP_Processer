"""Amounts written as JD Edwards' tables keep them, without their decimal point (ap_coder/erp/jde_raw.py, J-67): a
file is warned on where it proves it, or with no proof where it is of some size and has no amount with cents; no
amount is ever changed. Every figure is made up."""

from __future__ import annotations

import pandas as pd

from ap_coder.coding import po as po_mod
from ap_coder.coding import receipts
from ap_coder.core.store import Store
from ap_coder.erp import jde_raw, registers
from ap_coder.ops import jde_loads

ORDER_TITLES = ["Order Number", "Or Ty", "Order Co", "Line Number", "Line Description", "Quantity Ordered",
                "Unit Cost", "Original Ordered Amount", "Amount To Receive"]  # fmt: skip


def _orders(*lines: tuple[str, int, str, str]) -> pd.DataFrame:
    """Lines of order 5120 OP 00001: (description, quantity, unit cost, amount), the amount still to receive too."""
    return pd.DataFrame([[5120, "OP", "00001", n, words, qty, cost, amount, amount]
                         for n, (words, qty, cost, amount) in enumerate(lines, 1)], columns=ORDER_TITLES)  # fmt: skip


def test_order_lines_whose_quantity_times_unit_cost_is_off_by_a_power_of_ten_are_warned_on_and_kept_as_written(
        tmp_path):  # fmt: skip
    """A pull of F4311 straight from the table (B-3233): 3 x 214.6000 (written 2146000) against 643.80 (written 64380)
    is off by a hundred on each line. The load and its preview say the amounts look written without their decimal
    point, and keep every amount as the file gives it; formatted lines, or one or two lines off, say nothing."""
    raw = _orders(("SIGN BLANKS", 3, "2146000", "64380"), ("POSTS 3M", 12, "448500", "53820"),
                  ("BOLTS M12", 200, "3150", "6300"))  # fmt: skip
    store = Store(tmp_path / "ap.db")
    said = jde_loads.load_orders(store, [raw])
    assert said[-1] == jde_raw.RAW_AMOUNTS, said
    lines = store.purchase_order("00001-OP-5120")["lines"]
    assert sorted(li["amount"] for li in lines) == [6300.0, 53820.0, 64380.0]  # (as written: never changed)
    formatted = _orders(("SIGN BLANKS", 3, "214.60", "643.80"), ("POSTS 3M", 12, "44.85", "538.20"),
                        ("BOLTS M12", 200, "0.315", "63.00"))  # fmt: skip
    assert jde_raw.RAW_AMOUNTS not in jde_loads.load_orders(store, [formatted])
    two_off = _orders(("SIGN BLANKS", 3, "2146000", "64380"), ("POSTS 3M", 12, "448500", "53820"))
    assert jde_raw.RAW_AMOUNTS not in jde_loads.load_orders(store, [two_off])


def test_with_no_proof_fifty_amounts_and_not_one_with_cents_are_warned_on():
    """The voucher list gives no quantity or unit cost to prove its amounts by (a voucher's gross against its taxable
    amount and tax adds up raw too): 50 gross amounts and not one with cents say the list looks raw; 49, or 50 with one
    amount with cents, say nothing (B-3233)."""
    titles = ["Document Number", "Doc Type", "Document Company", "Pay Item", "Address Number", "Invoice Number",
              "Gross Amount"]  # fmt: skip

    def said(amounts: list[str]) -> str:
        records = [dict(zip(titles, [70000 + n, "PV", "00001", "001", "10023", f"Z-{n}", amount], strict=True))
                   for n, amount in enumerate(amounts)]  # fmt: skip
        _rows, read = registers.vouchers_from_pay_items(records, registers.voucher_columns(titles), {})
        return registers.vouchers_said(read)

    whole = [str(12000 + 731 * n) for n in range(50)]
    assert said(whole).endswith(jde_raw.RAW_AMOUNTS)
    assert jde_raw.RAW_AMOUNTS not in said(whole[:49])
    assert jde_raw.RAW_AMOUNTS not in said([*whole[:49], "120.31"])


def test_receipts_and_g_l_lines_amounts_are_told_alike():
    """The receipts prove theirs by quantity times unit cost against the amount received; the G/L lines have no proof,
    so 50 lines with no cents say so (B-3233)."""
    columns = {"received_quantity": "q", "unit_price": "c", "received_amount": "a"}
    formatted = ((4, "86.25", "345"), (10, "12", "120"), (7, "5.5", "38.5"))
    raw = ((4, "862500", "34500"), (10, "120000", "12000"), (7, "55000", "3850"))
    for given, said in ((formatted, []), (raw, [jde_raw.RAW_AMOUNTS])):
        rows = [{"q": q, "c": c, "a": a} for q, c, a in given]
        assert jde_raw.Amounts.of(jde_raw.RECEIPTS).add_all(rows, columns).said() == said, given
    rows = [{"q": q, "c": c, "a": a} for q, c, a in (*raw, (2, "1", "2.5"))]  # (an amount with cents: not raw)
    assert jde_raw.Amounts.of(jde_raw.RECEIPTS).add_all(rows, columns).said() == []
    lines = [{"amount": 2500 + 17 * n} for n in range(50)]
    assert jde_raw.Amounts.of(jde_raw.GL_LINES).add_all(lines, {"amount": "amount"}).said() == [jde_raw.RAW_AMOUNTS]
    assert receipts.map_columns(["PRUREC", "PRPRRC", "PRAREC"]).keys() >= {"received_quantity", "unit_price",
                                                                           "received_amount"}  # fmt: skip
    assert po_mod.map_columns(ORDER_TITLES).keys() >= {"quantity", "unit_price", "amount", "open_amount"}


def test_lines_whose_quantity_times_unit_cost_is_their_amount_are_not_warned_on_for_having_no_cents(tmp_path):
    """Lump sums in whole dollars, each line's quantity times unit cost its amount, prove the file has its decimal
    point: 27 such lines (54 amounts, each line's amount to receive its amount again) say nothing. With nothing to
    prove them by, a line counts once however many of its amounts it gives: 27 lines of amounts alone say nothing, 50
    do (B-3247)."""
    store = Store(tmp_path / "ap.db")
    lumps = _orders(*((f"STAGE {n}", 1, str(3100 + 225 * n), str(3100 + 225 * n)) for n in range(27)))
    assert jde_raw.RAW_AMOUNTS not in jde_loads.load_orders(store, [lumps])
    alone = _orders(*((f"HAULING {n}", "", "", str(1450 + 35 * n)) for n in range(27)))
    assert jde_raw.RAW_AMOUNTS not in jde_loads.load_orders(store, [alone])
    alone = _orders(*((f"HAULING {n}", "", "", str(1450 + 35 * n)) for n in range(50)))
    assert jde_raw.RAW_AMOUNTS in jde_loads.load_orders(store, [alone])


def test_amounts_in_a_currency_with_no_decimals_are_never_warned_on_for_having_no_cents():
    """A yen amount has no cents, written with its decimal point or without (J-67: an amount is shown with its
    currency's decimals): 50 of them said the file looked written without its decimal point. A row whose amounts are
    in such a currency (its base currency, else its company's) is left out of the count, so a file of them says
    nothing, and a file of both is judged on the rows whose currency has cents (B-3258)."""
    yen = [{"amount": 18_000 + 250 * n, "company": "00007"} for n in range(60)]
    dollars = [{"amount": 2_500 + 17 * n, "company": "00001"} for n in range(50)]
    columns = {"amount": "amount", "company": "company"}
    currency = {"00007": "JPY", "00001": "CAD"}.get

    def said(rows, currency_of=currency):
        return jde_raw.Amounts.of(jde_raw.GL_LINES, currency_of).add_all(rows, columns).said()

    assert said(yen) == [] and said([*yen, *dollars[:49]]) == []
    assert said([*yen, *dollars]) == [jde_raw.RAW_AMOUNTS]
    assert said(yen, None) == [jde_raw.RAW_AMOUNTS]  # (no company's currency known: every row counts, as before)
    # an order's base currency is its own file's column, whatever its company's
    titles = [*ORDER_TITLES, "Base Curr"]
    orders = [[5120, "OP", "00007", n, "TIMBER", "", "", 30_000 + n, 30_000 + n, "JPY"] for n in range(1, 61)]
    found = po_mod.map_columns(titles)
    assert "base_currency" in found
    records = pd.DataFrame(orders, columns=titles).to_dict("records")
    assert jde_raw.Amounts.of(jde_raw.ORDERS).add_all(records, found).said() == []
    records = [{**r, "Base Curr": "CAD"} for r in records]
    assert jde_raw.Amounts.of(jde_raw.ORDERS).add_all(records, found).said() == [jde_raw.RAW_AMOUNTS]
