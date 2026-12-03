"""A purchase order whose header alone changed (its hold code, retainage percent or retainage flag on F4301): a refresh
of the PO lines joined to their header and pulled by either table's Date Updated brings every line of the order again
(J-85). Merged by line (B-3279), on ``jde import`` and card 6's "lines changed since my last pull": the header's new
values are the order's, nothing is doubled, what changed is said, and a line in it only for its header is not counted
as received again."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from ap_coder.coding.po import match_invoice
from ap_coder.core.schema import InvoiceCoding
from ap_coder.core.store import Store
from ap_coder.ops import jde_import
from tests.webclient import PAGE, client_for, follow

# A report writer's display of F4311 joined to F4301 (made-up order 6120 of company 00001, three lines).
TITLES = ["Order Number", "Or Ty", "Order Co", "Order Suffix", "Line Number", "Supplier Name", "Line Description",
          "Quantity Ordered", "Quantity Received", "Unit Cost", "Original Ordered Amount", "Amount To Receive",
          "Last Status", "Next Status", "Retainage %", "Order Hold", "Retainage Flag"]  # fmt: skip
LINES = [("1.000", "CULVERT PIPE 600MM", "8.0000", "3.0000", "412.5000", "3300.00", "2062.50"),
         ("2.000", "GEOTEXTILE ROLL", "5.0000", "5.0000", "96.4000", "482.00", ".00"),
         ("3.000", "RIPRAP CLASS 2", "40.0000", ".0000", "31.1500", "1246.00", "1246.00")]  # fmt: skip
KEY = "00001-ZB-6120"


def _pull(folder: Path, retainage: str, hold: str, flag: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow(TITLES)
    for line, words, ordered, received, cost, amount, left in LINES:
        writer.writerow(["6120", "ZB", "00001", "000", line, "MADE-UP CIVIL SUPPLY", words, ordered, received, cost,
                         amount, left, "220", "400", retainage, hold, flag])  # fmt: skip
    path = folder / "F4311_00001_P01.csv"
    path.write_bytes(text.getvalue().encode("utf-8"))
    return path


def _import(store: Store, folder: Path) -> dict:
    parts, unknown = jde_import.discover([str(folder)])
    result = jde_import.run(store, parts, unknown=unknown, actor="test")
    assert result["ok"], result
    return result["tables"]["pos"]


def _bill(store: Store) -> set[str]:
    """The codes of a made-up invoice billing line 1 of the order (two pipes)."""
    coding = InvoiceCoding.model_validate({
        "vendor_name": "MADE-UP CIVIL SUPPLY", "invoice_number": "C-77", "invoice_date": "2026-11-20",
        "po_number": "6120", "currency": "CAD", "subtotal": 825.0, "tax_total": 41.25, "grand_total": 866.25,
        "confidence_score": 0.9,
        "line_items": [{"line_number": 1, "description": "CULVERT PIPE 600MM", "quantity": 2, "unit_price": 412.5,
                        "amount": 825.0, "predicted_gl_code": "", "predicted_cost_center": ""}]})  # fmt: skip
    return {f[1] for f in match_invoice(coding, store).findings}


def _kept(store: Store) -> tuple[str, str, list[tuple]]:
    po = store.purchase_order(KEY)
    lines = [(li["description"], li["quantity"], li["received_quantity"], li["open_amount"], li["retainage"])
             for li in po["lines"]]  # fmt: skip
    return po["hold_code"], po["retainage_flag"], lines


def test_a_refresh_of_an_order_whose_header_alone_changed_takes_its_hold_and_retainage_and_doubles_nothing(tmp_path):
    store = Store(tmp_path / "ap.db")
    _pull(tmp_path / "whole", ".05", "", "Y")
    _import(store, tmp_path / "whole")
    hold, flag, lines = _kept(store)
    assert (hold, flag) == ("", "Y") and [li[4] for li in lines] == [5.0, 5.0, 5.0]
    received = [li[2] for li in lines]
    assert "PO_ON_HOLD" not in _bill(store)

    _pull(tmp_path / "held", ".075", "XH", "Y")  # (put on hold, its retainage raised: every line again)
    said = _import(store, tmp_path / "held")
    hold, flag, lines = _kept(store)
    assert hold == "XH" and [li[4] for li in lines] == [7.5, 7.5, 7.5] and len(lines) == 3
    assert [li[2] for li in lines] == received  # (the same received quantities: never added again)
    assert "PO_ON_HOLD" in _bill(store)
    assert any("0 added, 3 changed, 0 closed, of 1 order kept" in line for line in said["said"]), said["said"]

    _pull(tmp_path / "lifted", ".075", "", "Y")  # (the hold taken off alone: no line's values change)
    said = _import(store, tmp_path / "lifted")
    hold, _flag, after = _kept(store)
    assert hold == "" and after == lines and "PO_ON_HOLD" not in _bill(store)
    assert any("the header alone of 1 order kept changed" in line for line in said["said"]), said
    assert said["changed"] == {"orders": 1, "lines": 0, "first": [KEY]}, said

    again = _import(store, tmp_path / "lifted")  # (the same refresh again: nothing changed, nothing said changed)
    assert "changed" not in again and _kept(store)[2] == lines
    assert not any("changed" in line and "of 1 order kept" in line for line in again["said"]), again["said"]
    assert store.open_po_count() == 1 and len(store.purchase_order(KEY)["lines"]) == 3


def test_card_6s_lines_changed_since_my_last_pull_takes_a_header_only_change_the_same_way(tmp_path):
    store = Store(tmp_path / "private" / "ap_coder.db")
    client = client_for(store)

    def load(path: Path, pull: str) -> str:
        answer = client.post("/jde-files/orders/upload-table", files={"file": (path.name, path.read_bytes())},
                             headers=PAGE)  # fmt: skip
        assert answer.status_code == 200, answer.text
        token = re.search(r"orders=([^&#]+)", answer.json()["redirect"]).group(1)
        return follow(client, client.post("/jde-files/orders/load-table", data={"token": token, "pull": pull},
                                          headers=PAGE))  # fmt: skip

    load(_pull(tmp_path / "whole", ".05", "", "Y"), "")
    received = [li[2] for li in _kept(store)[2]]
    load(_pull(tmp_path / "held", ".05", "XH", "Y"), "changed")
    hold, _flag, lines = _kept(store)
    assert hold == "XH" and len(lines) == 3 and [li[2] for li in lines] == received
    assert "PO_ON_HOLD" in _bill(store)
    page = load(_pull(tmp_path / "lifted", ".05", "", "N"), "changed")
    assert _kept(store)[:2] == ("", "N") and "PO_ON_HOLD" not in _bill(store)
    assert "the header alone of 1 order kept changed" in page
