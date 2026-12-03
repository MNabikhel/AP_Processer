"""Column headers compared as people read them, in English and French."""

from __future__ import annotations

import functools
import re
import unicodedata
from typing import Any

# Letters Unicode does not decompose, and "N°" (numéro), which reads "No".
_SPELLED = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE", "ß": "ss", "°": "o"})


def header_key(value: Any) -> str:
    """A column header as a plain key: accents folded, then only letters and digits, lower case ("Numéro de
    facture" -> "numerodefacture", "Reçu" -> "recu", "N° TPS" -> "notps"). Without the folding, an accented letter
    was dropped ("Reçu" -> "rcu") and a French header never matched its alias (B-657). Each text folded once a
    process, the latest ``KEYS_KEPT`` kept: ``match_columns`` asks every alias of every field again for each file
    and row it looks at (a pull's 380 parts were 2,600,000 headers folded)."""
    return _folded(str(value or ""))


KEYS_KEPT = 16_384


@functools.lru_cache(maxsize=KEYS_KEPT)
def _folded(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.translate(_SPELLED))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]", "", text)


def jde_names(table: str, prefix: str, *items: str) -> tuple[str, ...]:
    """The titles a column of one of JD Edwards' tables has in a query tool (ReportsNow, D-266): each data item as is
    ("MCU"), with the table's prefix ("GMMCU") and with the table too ("F0901.GMMCU", read as "f0901gmmcu")."""
    return tuple(name for item in items for name in (item, prefix + item, f"{table}.{prefix}{item}"))


def match_columns(headers: list[str], aliases: dict[str, Any]) -> dict[str, str]:
    """{field: the file's column} for each field whose name or an alias is one of ``headers`` (compared as
    ``header_key``); a column is used for one field only, the first field listed that names it."""
    found: dict[str, str] = {}
    keyed = {header_key(h): h for h in headers}
    for target, names in aliases.items():
        for alias in (target, *names):
            column = keyed.get(header_key(alias))
            if column is not None and column not in found.values():
                found[target] = column
                break
    return found
