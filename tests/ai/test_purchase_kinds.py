"""The kinds of purchase a text reads as (``purchase_kinds``)."""

import pytest

from ap_coder.ai.line_match import keys
from ap_coder.ai.purchase_kinds import KINDS, kinds, kinds_of, rows


def _kinds(text):
    return set(kinds(keys(text)))


@pytest.mark.parametrize(
    "text, said",
    [
        ("Ground shipment waybill 77812", {"courier and parcels"}),
        ("Fuel surcharge", {"freight and delivery"}),  # (a phrase: "fuel" alone says nothing in it)
        ("Diesel - carte 4471", {"fuel"}),
        ("Location excavatrice 3 jours", {"equipment rental"}),
        ("Béton 25 MPa", {"concrete"}),
        ("Armature 15M", {"rebar"}),
        ("Monthly service fee", set()),
        ("", set()),
    ],
)
def test_the_kinds_of_purchase_a_line_reads_as(text, said):
    assert _kinds(text) == said


def test_every_phrase_is_read_whole_and_every_kind_is_listed_once():
    """A phrase with a word a line's words leave out ("service call": "call") would say its kind of any "call"."""
    assert len(rows()) == KINDS.count(" | ")
    for kind, phrases in rows().items():
        for phrase in phrases:
            assert len(keys(phrase)) == len(phrase.split()), (kind, phrase)
            assert kind in _kinds(phrase), (kind, phrase)


def test_the_kinds_of_several_texts():
    assert kinds_of([keys("Toner"), keys("Waybill")]) == {"printer supplies", "courier and parcels"}
