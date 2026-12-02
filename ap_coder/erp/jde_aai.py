"""JD Edwards' automatic accounting instructions (F0012, the AAIs): loaded on the JD Edwards files page's card 11, as a
sheet of the one workbook and by ``jde import``, kept whole in a setting (``AAI_SETTING``) as the tax areas are, a
newer file replacing them; and what they offer, never set alone.

Oracle names the items (J-46): PC the trade payable (a blank G/L offset), PCyyyy the payable of G/L offset yyyy
(J-45), PCRETN the retainage payable, PT and PTyyyy the taxes, PB the bank. The objects of the lines JD Edwards adds
to a voucher itself (``core/chart.CONTROL_KEYS``, D-269, D-350) are offered from them, each with one click by a
person (``offers``), never saved alone: the trade payable (PC), an intercompany payable for each G/L offset the
suppliers of the group carry (``Store.intercompany_classes``, D-353: which offset a company gives them is its own,
J-45) or that a person ticks (``others``), the retainage payable (PCRETN) and the tax objects (PT, PTyyyy). PB is read
and never offered: the G/L bank account comes from Settings (D-66). A click adds the object to those saved
(``Store.save_journal_objects``), the others kept.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ..core.headers import jde_names
from ..core.keys import company_code

AAI_SETTING = "jde_aais"  # F0012 as loaded: {"<company> <item>": {"company", "item", "business_unit", "object", ...}}


def _kg(*items: str) -> tuple[str, ...]:
    return jde_names("F0012", "KG", *items)


# F0012's columns: the build sheet's titles, the data dictionary's, the fields. Its key is the item and the company
# (and the sequence: 9.2's own index).
AAI_ALIASES: dict[str, tuple[str, ...]] = {
    "item": ("AAI Item", "Item Number", *_kg("ITEM")),
    "company": ("Company", *_kg("CO")),
    "business_unit": ("Business Unit", *_kg("MCU")),
    "object": ("Object Account", *_kg("OBJ")),
    "subsidiary": ("Subsidiary", *_kg("SUB")),
    "description": ("Description", *_kg("DL01")),
    "sequence": ("Sequence Number", *_kg("SEQN")),
}  # fmt: skip
AAI_NEEDS = ("item", "company", "object")

# What each offer fills (``Store.save_journal_objects``' lists, ``core/chart.CONTROL_KEYS``), in its words.
TRADE, INTERCOMPANY, RETAINAGE, TAX = "trade", "intercompany", "retainage", "tax"
KINDS = {TRADE: "A/P trade payable", INTERCOMPANY: "intercompany payable", RETAINAGE: "retainage payable",
         TAX: "sales tax"}  # fmt: skip
PAYABLE, RETAINAGE_ITEM, TAXES, BANK = "PC", "PCRETN", "PT", "PB"  # Oracle's item names (J-46)


def _text(value: Any) -> str:
    if value is None or (isinstance(value, float) and value != value):
        return ""
    text = str(value).strip()
    return text[:-2] if re.fullmatch(r"\d+\.0", text) else text


def aai_table(records: list[dict[str, Any]], columns: dict[str, str]) -> tuple[dict[str, dict[str, str]], int]:
    """({"<company> <item>": {"company", "item", "business_unit", "object", "subsidiary", "description"}}, rows left
    out) of F0012's rows (``columns``: {field: the file's column}). A row with no item or company is left out; a row
    of an item and company given again: the later one."""
    table: dict[str, dict[str, str]] = {}
    if not set(AAI_NEEDS) <= set(columns):  # (an item and a company alone give no account)
        return table, len(records)
    left = 0
    for record in records:
        cell = {field: _text(record.get(header)) for field, header in columns.items()}
        item, company = cell.get("item", "").upper(), company_code(cell.get("company", ""))
        if not item or not company:
            left += any(cell.values())
            continue
        table[f"{company} {item}"] = {"company": company, "item": item, "business_unit": cell.get("business_unit", ""),
                                      "object": cell.get("object", ""), "subsidiary": cell.get("subsidiary", ""),
                                      "description": cell.get("description", "")}  # fmt: skip
    return table, left


def loaded(store: Any) -> list[dict[str, str]]:
    """The AAIs as loaded (card 11), by company and item; [] when none are."""
    try:
        table = json.loads(store.get_setting(AAI_SETTING) or "{}")
    except ValueError:
        return []
    rows = [row for row in table.values() if isinstance(row, dict)] if isinstance(table, dict) else []
    return sorted(rows, key=lambda row: (str(row.get("company", "")), str(row.get("item", ""))))


def kind_of(item: str, classes: set[str]) -> str:
    """What an AAI item's object is offered as ("" none): PC the trade payable, PCRETN the retainage payable, PCyyyy
    of an offset in ``classes`` an intercompany payable, PT and PTyyyy a tax object; PB (the bank) and the other
    PCyyyy never."""
    if item == PAYABLE:
        return TRADE
    if item == RETAINAGE_ITEM:
        return RETAINAGE
    if item.startswith(PAYABLE) and item[len(PAYABLE) :] in classes:
        return INTERCOMPANY
    return TAX if item.startswith(TAXES) else ""


@dataclass(frozen=True)
class Offer:
    """An object the AAIs give for one of the lists (``kind``) that it is not on yet, and the items giving it
    ("PC of company 00000")."""

    kind: str
    object: str
    items: tuple[str, ...]

    @property
    def words(self) -> str:
        return KINDS[self.kind]


def _of(row: dict[str, Any]) -> str:
    return f"{row['item']} of company {row['company']}"


def offers(store: Any, rows: list[dict[str, Any]] | None = None) -> list[Offer]:
    """The objects the AAIs loaded offer (``kind_of``), each not saved already for its list, in the order of
    ``KINDS``; the intercompany ones for the offsets the suppliers of the group carry (``Store.intercompany_classes``).
    Nothing is saved here."""
    rows = loaded(store) if rows is None else rows
    classes, saved = set(store.intercompany_classes()), store.journal_objects()
    found: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        kind, obj = kind_of(str(row.get("item", "")), classes), str(row.get("object") or "").strip()
        if kind and obj and obj not in saved[kind]:
            found.setdefault((kind, obj), []).append(_of(row))
    order = list(KINDS)
    ranked = sorted(found.items(), key=lambda pair: (order.index(pair[0][0]), pair[0][1]))
    return [Offer(kind, obj, tuple(items)) for (kind, obj), items in ranked]


def others(store: Any, rows: list[dict[str, Any]] | None = None) -> dict[str, list[str]]:
    """{G/L offset: its objects} of the PCyyyy items that are neither the retainage payable nor an offset of the
    suppliers of the group: a person may tick one as a company of the group's, its object then saved as an
    intercompany payable (``intercompany_of``)."""
    rows = loaded(store) if rows is None else rows
    classes, saved = set(store.intercompany_classes()), store.journal_objects()[INTERCOMPANY]
    out: dict[str, list[str]] = {}
    for row in rows:
        item, obj = str(row.get("item", "")), str(row.get("object") or "").strip()
        offset = item[len(PAYABLE) :]
        if item.startswith(PAYABLE) and offset and item != RETAINAGE_ITEM and offset not in classes and obj and (
                obj not in saved):  # fmt: skip
            out.setdefault(offset, [])
            if obj not in out[offset]:
                out[offset].append(obj)
    return dict(sorted(out.items()))


def use(store: Any, kind: str, objects: list[str], actor: str | None = None) -> list[str]:
    """Add ``objects`` to the list ``kind`` of the objects saved (``Store.save_journal_objects``), the rest kept; the
    settings' keys that changed."""
    saved = store.journal_objects()
    wanted = {name: list(values) for name, values in saved.items()}
    wanted[kind] += [obj for obj in objects if obj not in wanted[kind]]
    return store.save_journal_objects(**wanted, actor=actor)
