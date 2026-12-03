"""Amounts written as JD Edwards' tables keep them, without their decimal point (J-67): told, never changed (B-3233).

A pull straight from the tables, not through a report writer, writes 1,234.56 as 123456 in a two-decimal currency.
One amount cannot be told from a whole-dollar amount by itself, so nothing here changes an amount or refuses a file:
a file is said to look so (``RAW_AMOUNTS``) where it proves it, or, with no proof, where it is of some size and has no
amount with cents at all. The loads, their previews and ``jde import`` (its dry run too) say it (``Amounts``).

* The proof: a line's quantity times its unit cost against its amount, of the open PO lines (F4311's quantity
  ordered, unit cost and extended amount) and of the receipts (quantity and amount received, unit cost). Written raw,
  each is a whole number of its own decimals (an amount two, a unit cost more), so the product is off its amount by a
  power of ten; formatted, they agree. ``PROVEN`` lines off so, and more of them than agree, prove it.
* With no such proof: ``WHOLE`` rows with an amount that is not 0, and not one amount with cents. A voucher's gross
  against its taxable amount and tax, or a document's G/L lines against its voucher, prove nothing: written raw, all
  of them are, and they add up as before. Even if seven real amounts in ten were whole dollars, 50 of them with no
  cents would come by chance less than once in fifty million files (0.7 ** 50); a file of fewer says nothing. A row
  counts once, however many amounts it gives (a PO line's amount to receive is often its amount again), and a file
  one of whose lines its proof shows written with its decimal point is never warned on so (B-3247).
* A row whose amounts are in a currency with no decimals (the yen: its amounts are whole however written, J-67) is
  left out of that count: its base currency's (an order's own column), else its company's (``currency_of``); a file
  of them says nothing, and one of both is judged on the rows whose currency has cents (B-3258).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..coding.tax import currency_places
from ..core.safe import parse_amount

RAW_AMOUNTS = ("The amounts of this file look as if written without their decimal point (as a pull straight from JD "
               "Edwards' tables writes them, 123456 for 1,234.56): check one against JD Edwards before relying on "
               "them. Nothing was changed.")  # fmt: skip
PROVEN = 3  # lines whose quantity times unit cost is off their amount by a power of ten (one or two: a keying slip)
WHOLE = 50  # rows with an amount, and not one amount with cents, that say so with no proof
_AGREE = 0.005  # (a product within half a percent, or a cent, of its amount agrees with it)

# The amount fields, the proof (quantity, unit cost, amount) and the company and base currency fields (the currency
# of the amounts read: the company's, J-28, D-264) of each file read, by its reader's own fields: the open PO lines'
# (``coding/po.py``), the receipts' (``coding/receipts.py``), the voucher list's (``registers``), the G/L lines'
# (``journal.FLAT_ALIASES``).
ORDERS = (("amount", "open_amount"), ("quantity", "unit_price", "amount"), "order_company", "base_currency")
RECEIPTS = (("received_amount", "open_amount"), ("received_quantity", "unit_price", "received_amount"), "order_company")
VOUCHERS = (("gross",), None, "company")
GL_LINES = (("amount",), None, "company")


def _number(value: Any) -> float | None:
    number = parse_amount(value) if value is not None and str(value).strip() else None
    return number if number is not None and math.isfinite(number) and number else None


@dataclass
class Amounts:
    """What a file's rows (``add``, any number of chunks) say of its amounts: ``said``."""

    fields: tuple[str, ...]
    proof: tuple[str, str, str] | None = None
    company: str = ""  # the field of a row's company, and of its base currency ("": none)
    base: str = ""
    currency_of: Callable[[Any], str] | None = None  # a company's own currency ("": not known)
    whole: int = 0  # rows with an amount not 0, none with cents
    cents: bool = False  # an amount with cents seen
    agree: int = 0  # lines whose quantity times unit cost is their amount
    off: int = 0  # lines whose quantity times unit cost is off their amount by a power of ten

    @classmethod
    def of(cls, kind: tuple[Any, ...], currency_of: Callable[[Any], str] | None = None) -> Amounts:
        return cls(*kind, currency_of=currency_of)

    def _currency(self, row: Mapping[str, Any], columns: Mapping[str, str]) -> str:
        """The currency of a row's amounts: its base currency's column, else its company's ("": not known)."""
        if self.base in columns and (base := str(row.get(columns[self.base]) or "").strip()):
            return base
        if self.currency_of is not None and self.company in columns:
            return self.currency_of(str(row.get(columns[self.company]) or "").strip()) or ""
        return ""

    def add(self, row: Mapping[str, Any], columns: Mapping[str, str]) -> None:
        """Count a row (``{header: cell}``) under ``columns`` ({field: header})."""
        if not self.cents and currency_places(self._currency(row, columns)):  # (the yen's: whole anyway, B-3258)
            given = [a for f in self.fields if f in columns and (a := _number(row.get(columns[f]))) is not None]
            self.cents = any(round(abs(amount) * 100) % 100 for amount in given)
            self.whole += bool(given) and not self.cents  # (a row once, however many amounts it gives)
        if self.proof and all(f in columns for f in self.proof):
            quantity, cost, amount = (_number(row.get(columns[f])) for f in self.proof)
            if quantity is None or cost is None or amount is None:
                return
            product = quantity * cost
            if abs(product - amount) <= max(0.01, abs(amount) * _AGREE):
                self.agree += 1
            elif (tens := round(math.log10(abs(amount / product)))) and abs(amount / product / 10**tens - 1) <= _AGREE:
                self.off += 1

    def add_all(self, rows: Any, columns: Mapping[str, str]) -> Amounts:
        for row in rows:
            self.add(row, columns)
        return self

    @property
    def raw(self) -> bool:
        """Whether the amounts look written without their decimal point: none with cents, and proven, or ``WHOLE``
        rows of them where no line's proof agrees (an amount with cents is never written so)."""
        proven = self.off >= PROVEN and self.off > self.agree
        return not self.cents and (proven or (not self.agree and self.whole >= WHOLE))

    def said(self) -> list[str]:
        return [RAW_AMOUNTS] if self.raw else []
