"""The remark of a G/L line (D-213): suggested from the supplier's usual one, fitted to JD Edwards' 30 characters,
never replaced once a person typed it, learned on approval. The suppliers are made up (``tests/books.py``)."""

import datetime as dt
import unicodedata

import pandas as pd
import pytest

from ap_coder.ai.offline_coder import code_from_capture
from ap_coder.ai.pipeline import finalise_coding
from ap_coder.ai.supplier_prior import prior_for, remark_shape
from ap_coder.coding import remark as rk
from ap_coder.coding.remark import REMARK_MOST, Period, fit, period_of, shortened, suggest_remark, with_period
from ap_coder.coding.review import coding_from_inputs
from ap_coder.coding.validation import validate_coding
from ap_coder.config import Settings
from ap_coder.core.schema import InvoiceCoding
from ap_coder.erp import jde_settings
from tests.books import FACILITIES, MAIN, approve, captured, load_chart, load_journal, monthly

JANITOR = f"{MAIN}.7340.3307"
CARPET = f"{MAIN}.7340.3313"
COURIER = f"{MAIN}.7420.4207"
CELL = f"{MAIN}.7510.5107"
BRIGHTWAY = "BRIGHTWAY JANITORIAL LTD."
MAY = {"invoice_date": "2026-05-20", "invoice_number": "BW-2291"}


def line(description="Cleaning", **more):
    return {"line_number": 1, "description": description, **more}


# --- 30 characters, never cut without saying ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, fitted, cut",
    [
        ("coffee supplies 3-1-204", "coffee supplies 3-1-204", False),
        ("x" * 30, "x" * 30, False),  # exactly 30: as it is
        ("janitorial services 410 Elm St", "janitorial services 410 Elm St", False),  # 30 with its spaces
        ("janitorial services 410 Elm St.", "janitorial services 410 Elm", True),  # 31: the whole words that fit
        ("abcdefghij abcdefghij abcdefgh k", "abcdefghij abcdefghij abcdefgh", True),  # the 31st is a space
        ("Supercalifragilisticexpialidocious", "Supercalifragilisticexpialidoc", True),  # one word: no word end
        ("  two\n lines  ", "two lines", False),
        ("Entretien ménager, 3e étage, mai", "Entretien ménager, 3e étage", True),
        ("é" * 30, "é" * 30, False),  # an accented letter is one character
        (unicodedata.normalize("NFD", "é" * 30), "é" * 30, False),  # however it was typed
        (None, "", False),
    ],
)
def test_a_remark_is_fitted_to_30_characters_at_a_word_end_and_says_when_it_was_shortened(text, fitted, cut):
    assert fit(text) == (fitted, cut) and len(fit(text)[0]) <= REMARK_MOST


@pytest.mark.parametrize(
    "description, remark",
    [
        ("Courier charges", "Courier charges"),  # it fits: as written, its small words too
        ("Coffee for the kitchen", "Coffee for the kitchen"),
        ("Monthly janitorial service for the head office building - May 2026", "Monthly janitorial service May"),
        ("Entretien ménager du bureau de Montréal pour février 2026", "Entretien ménager février"),
        ("Delivery of the parcels to your office, waybill 7781234567", "Delivery parcels office"),
        ("Overnight envelope to the north office", "Overnight envelope north"),
        ("Location mensuelle équipement de chantier lourd janv. 2026", "Location mensuelle janv."),  # (a month again)
        ("Entretien ménager des bureaux du siège social juil 2026", "Entretien ménager juil."),
        ("Loyer janv. 2026 pour les bureaux du siège social de Montréal", "Loyer janv. 2026 bureaux"),  # (once)
        ("Spirometer FEV1 2026 calibration service and annual maintenance visit", "Spirometer FEV1 2026"),  # no "FEV"
        ("Loyer janv-26 pour les bureaux du siège social de Montréal", "Loyer janv-26 bureaux"),  # (the month once)
        ("", ""),
    ],
)
def test_an_invoice_line_is_shortened_without_its_filler_words_and_keeps_its_month(description, remark):
    assert shortened(description) == remark and len(remark) <= REMARK_MOST


# --- The period put back -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "written, now",
    [
        ("Jul janitorial 410 Elm", "May janitorial 410 Elm"),
        ("KT Jul.cellphone", "KT May.cellphone"),
        ("JULY RENT", "MAY RENT"),
        ("August parking 3-1-204", "May parking 3-1-204"),
        ("juillet loyer", "mai loyer"),  # French stays French
        ("Loyer décembre", "Loyer mai"),
        ("Sept/25 lease 2-3-104", "May/26 lease 2-3-104"),
        ("Aug 2025 cleaning", "May 2026 cleaning"),
        ("Jul 25 rent", "May 26 rent"),  # the year it was written in: a year
        ("Jul 15 delivery", "May 15 delivery"),  # no year: left
        ("Q3 retainer", "Q2 retainer"),
        ("Q3 2025 audit fees", "Q2 2026 audit fees"),
        ("INV 778812 freight", "INV BW-2291 freight"),
        ("INVOICE#778812", "INVOICE#BW-2291"),
        ("invoice 410 Elm", "invoice 410 Elm"),  # an office, not an invoice number
        ("acct 0045123 hydro", "acct 0045123 hydro"),  # the supplier's account number: the same every time
        ("0045123 freight", "freight"),  # a long number nothing explains was that voucher's
        ("courier 2040 Alder", "courier 2040 Alder"),  # a street number is no year
        ("courier charges", "courier charges"),
    ],
)
def test_a_remark_gets_this_invoices_month_quarter_year_and_number_and_keeps_its_office(written, now):
    assert with_period(written, Period(2026, 5, 2), "BW-2291", written=2025) == now


@pytest.mark.parametrize(
    "usual, wanted",
    [
        ("cell 2025-11", "cell 2026-12"),
        ("phones 11/2025", "phones 12/2026"),
        ("phones 3/2025", "phones 12/2026"),
        ("hydro 2025-11-30", "hydro 2025-11-30"),  # a whole date: its month and day can't follow, nor its year
        ("hydro 30/11/2025", "hydro 30/11/2025"),
        ("unit 1990-11 rent", "unit 1990-11 rent"),  # no year it was written in: left
    ],
)
def test_a_remarks_month_written_as_a_number_follows_the_invoices_period(usual, wanted):
    """A December 2026 bill keyed "cell 2026-12", not "cell 2026-11" (the year moved, last voucher's month kept)."""
    invoice = {"invoice_date": "2027-01-04", "line_items": [{"description": "Mobile service December"}]}
    period = period_of(invoice["line_items"][0], invoice)
    assert period == Period(2026, 12, 4)
    assert with_period(usual, period, "", 2025) == wanted
    assert with_period("cell 2025-11", None, "", 2025) == "cell"  # no date: taken out, not kept stale


@pytest.mark.parametrize(
    "usual, wanted",
    [
        ("job 2025-07A", "job 2026-07A"),  # a job number: no month of it follows (its year does, as any year)
        ("lot 3-2025", "lot 3-2025"),  # one digit and a dash: a lot or a reference as likely as a month
        ("hydro 1-2025", "hydro 1-2025"),
        ("ref 2025/1", "ref 2025/1"),
        ("bin A-11/2025", "bin A-11/2026"),  # part of a longer code: no month of it either
    ],
)
def test_a_number_that_only_looks_like_a_month_and_year_is_not_given_this_invoices_month(usual, wanted):
    """B-2514: "job 2025-07A" became "job 2026-12A" and "lot 3-2025" "lot 12-2026"."""
    assert with_period(usual, Period(2026, 12, 4), "", 2025) == wanted


@pytest.mark.parametrize("number", ["INV-55123", "INV 55123", "inv#55123", "Invoice 55123"])
def test_the_invoice_number_put_in_a_remark_does_not_repeat_its_label(number):
    """The remark read "INV INV-55123": 8 of JD Edwards' 30 characters, "INV" twice."""
    remark = with_period("Dec 2025 cell INV 54001", Period(2026, 12, 4), number, 2026)
    assert remark == "Dec 2026 cell INV 55123" and len(remark) <= REMARK_MOST
    assert with_period("INV 54001 cell", Period(2026, 12, 4), "INVERNESS-1", 2026) == "INV INVERNESS-1 cell"


def test_a_remark_written_with_a_hyphen_after_inv_gets_the_new_invoice_number():
    """The remark "INV-54001 cell Jan" was suggested as "INV- cell Feb": the number taken out, none put back."""
    assert with_period("INV-54001 cell Jan", Period(2026, 2, 1), "55123", 2026) == "INV-55123 cell Feb"
    assert with_period("Inv-12345 rent Jan", Period(2026, 2, 1), "INV-99001", 2026) == "Inv-99001 rent Feb"
    assert with_period("INV - 54001 cell", Period(2026, 2, 1), "55123", 2026) == "INV - 55123 cell"
    assert with_period("INV-54001 cell", None, "", 2026) == "INV cell"  # no number read: no "INV-" left
    assert with_period("acct-1234567 hydro", Period(2026, 2, 1), "55123", 2026) == "acct-1234567 hydro"
    assert with_period("Contract-9876543 fee Jan", Period(2026, 2, 1), "", 2026) == "Contract-9876543 fee Feb"
    assert with_period("Customer - 12345678 hydro", Period(2026, 2, 1), "", 2026) == "Customer - 12345678 hydro"


@pytest.mark.parametrize("written", ["INV–", "INV—", "INV‑", "INV_", "INV/", "INV.-", "INV: -", "INV-No-"])
def test_a_remark_with_another_mark_after_inv_gets_the_new_invoice_number_too(written):
    """An en or em dash, a non-breaking hyphen, an underscore or a slash, or two marks, after INV (B-2542)."""
    assert with_period(f"{written}54001 cell Jan", Period(2026, 2, 1), "55123", 2026) == f"{written}55123 cell Feb"
    assert with_period(f"{written}54001 cell", None, "", 2026) in ("INV cell", "INV. cell", "INV: cell", "INV-No cell")


def test_with_no_date_the_month_is_taken_out_not_kept_stale():
    assert with_period("Loyer janv. bureau", None) == "Loyer bureau"  # (with its full stop)
    assert with_period("Jul janitorial 410 Elm", None, "", written=2025) == "janitorial 410 Elm"
    assert with_period("INV 778812 freight", None, "", written=2025) == "INV freight"


def test_every_month_put_back_is_one_the_shape_takes_out():
    for word in rk._MONTH_OF:  # (a French short month with its full stop: alone, "AVR" is no month)
        written = f"{word}." if rk._MONTH_OF[word][1] == "fr-short" else word
        assert remark_shape(f"{written} rent") == "rent", word
        assert with_period(f"{written} rent", Period(2026, 6, 2)).lower() in ("jun rent", "june rent", "juin rent")


@pytest.mark.parametrize(
    "written, period, now",
    [
        ("Hydro déc. 2025", (2026, 2, 1), "Hydro févr. 2026"),  # the Office québécois de la langue française's forms
        ("Loyer janv. 2026", (2026, 2, 1), "Loyer fevr. 2026"),  # no accent in the remark: none put back
        ("Loyer janv. 2026", (2026, 3, 1), "Loyer mars 2026"),  # mars, mai, juin and août have no short form
        ("Loyer janv 2026", (2026, 4, 2), "Loyer avr. 2026"),  # (its full stop: "AVR 2026" is no month, B-3872)
        ("Loyer janv 2026", (2026, 7, 3), "Loyer juill 2026"),  # no full stop: none put back
        ("Loyer avr. 2026", (2026, 12, 4), "Loyer déc. 2026"),  # (not "dec.": that is December in English)
        ("LOYER JANV. 2026", (2026, 7, 3), "LOYER JUILL. 2026"),
        ("Entretien Québec juil. 2026", (2026, 7, 3), "Entretien Québec juil. 2026"),  # its own month as written
        ("Entretien Québec fév. 2026", (2026, 1, 1), "Entretien Québec janv. 2026"),
        ("Navrant décor 2025", (2026, 2, 1), "Navrant décor 2026"),  # "avr" and "déc" inside a word: no month
        ("KT janv.cellphone", (2026, 3, 1), "KT mars cellphone"),  # no "marscellphone" (B-3822)
        ("Loyer janv.2026", (2026, 8, 3), "Loyer aout 2026"),
        ("Hydro déc", (2026, 1, 1), "Hydro janv."),  # (alone, "janv" is no month: "Gen AVR replacement")
        ("Hydro déc", (2026, 3, 1), "Hydro mars"),
        ("Hydro déc2025", (2026, 1, 1), "Hydro janv.2026"),  # ("janv2026", "janv 30": no month the next time)
        ("Hydro déc 30", (2026, 1, 1), "Hydro janv. 30"),
    ],
)
def test_a_french_month_written_short_gets_this_invoices_month_written_the_same_way(written, period, now):
    """Not the old month with this invoice's year ("Hydro déc. 2026" on a February 2026 invoice, B-3810)."""
    assert with_period(written, Period(*period), "", 2025 if "2025" in written else 2026) == now
    assert remark_shape(written) == remark_shape(now)
    longer = with_period("Entretien ménager Qc janv. 2026", Period(2026, 7, 3), "", 2026)
    assert (longer, fit(longer)) == ("Entretien ménager Qc juill. 2026", ("Entretien ménager Qc juill.", True))


def test_a_french_month_written_short_is_taken_out_of_the_remarks_shape():
    assert {remark_shape(f"Loyer {month} 2026") for month in ("janv.", "févr.", "fév.", "avr.", "juil.", "juill.",
                                                                "déc.", "JANV", "fevr")} == {"loyer"}  # fmt: skip
    assert remark_shape("Navrant décor") == "navrant decor"


@pytest.mark.parametrize(
    "written, now, shape",
    [
        ("Gen AVR replacement", "Gen AVR replacement", "gen avr replacement"),  # (a regulator, a receiver)
        ("Boardroom AVR-X2800H Jan 2026", "Boardroom AVR-X2800H Feb 2026", "boardroom avr-x2800h"),
        ("FEV1 service", "FEV1 service", "fev1 service"),
        ("Fév rent", "Fév rent", "fev rent"),
        ("JUIL ticket 4471", "JUIL ticket 4471", "juil ticket 4471"),
        ("AVR25 unit", "AVR25 unit", "avr25 unit"),  # (glued to its digits)
    ],
)
def test_a_french_short_month_with_neither_its_full_stop_nor_a_year_is_no_month(written, now, shape):
    """An "AVR" or "FEV1" in an English remark is a part's name, not April or February ("Gen FEVR replacement" on a
    February invoice, B-3822): the remark and its shape are as before B-3810."""
    assert with_period(written, Period(2026, 2, 1), "", 2026) == now
    assert remark_shape(written) == remark_shape(now) == shape


@pytest.mark.parametrize(
    "written, now, description, month",
    [
        ("Gen AVR 30 kVA", "Gen AVR 30 kVA", "Gen AVR 30 kVA", 7),  # 30: no year
        ("AVR 2000 regulator", "AVR 2000 regulator", "AVR 2000 regulator", 7),  # 2000: no year of the remark's
        ("Denon AVR-2012 receiver", "Denon AVR-2012 receiver", "Denon AVR-2012 receiver", 7),
        ("AVR25 unit", "AVR25 unit", "AVR25 unit", 7),  # glued to its digits: a part's name, as "FEV1" is
        ("FEV1 2026 kit", "FEV1 2026 kit", "FEV1 2026 kit", 7),
        ("Lot janv-12", "Lot janv-12", "Lot janv-12", 7),  # (2012)
        ("AVR 10/2026 units", "AVR 02/2026 units", "AVR 10/2026 units", 7),  # (10/2026 read as before)
        ("AVR 1/2026 units", "AVR 2/2026 units", "AVR 1/2026 units", 7),  # (1/2026: a month as a number, as before)
        ("Loyer janv 2026", "Loyer fevr 2026", "Location janv 2026", 1),  # a year: a month
        ("Loyer janv-26", "Loyer fevr-26", "Location janv-26", 1),
        ("Loyer avr. 30", "Loyer fevr. 30", "Loyer du 1er avr. au 30 avr. 2026", 4),  # its full stop: a month
    ],
)
def test_a_french_short_month_without_its_full_stop_is_one_only_before_a_year(written, now, description, month):
    """A year after a French month written short without its full stop is one of the remark's (and of the invoice's
    for a line), after a space or / ' -: not 2000 or 30, nor digits glued to it ("Gen AVR 30 kVA" on a February
    invoice was "Gen FEVR 30 kVA", and a line "FEV1 2026 kit" on a July invoice was read as February, B-3845)."""
    assert with_period(written, Period(2026, 2, 1), "", 2026) == now
    invoice = {"invoice_date": "2026-07-15", "line_items": [line(description)]}
    assert period_of(invoice["line_items"][0], invoice) == Period(2026, month, (month - 1) // 3 + 1)


@pytest.mark.parametrize(
    "written", ["Gen AVR 25 kVA", "Panel AVR-26 relay", "Denon AVR 2026", "AVR/25", "FEV 26 kit"],
)  # fmt: skip
def test_avr_and_fev_without_a_full_stop_are_no_month_whatever_follows(written):
    """B-3872: a regulator of 25 kVA or a relay "AVR-26" of a remark written in 2025 or 2026 was a month and its year
    ("Gen FEVR 26 kVA"), and an invoice line naming one made April the period of the whole invoice. Without their full
    stop these two are as before B-3810."""
    assert with_period(written, Period(2026, 2, 1), "", 2026) == written
    assert with_period(written, None, "", 2025) in (written, written.replace(" 2026", ""))  # (2026: a year)
    assert remark_shape(written).startswith(written.split()[0].lower())
    invoice = {"invoice_date": "2026-07-15", "line_items": [line(written), line("Monthly service")]}
    assert {period_of(li, invoice) for li in invoice["line_items"]} == {Period(2026, 7, 3)}
    long = f"{written} replacement for the emergency generator"
    assert "." not in shortened(long)


@pytest.mark.parametrize(
    "written, now, shape",
    [
        ("Replace gen AVR.", "Replace gen AVR.", "replace gen avr"),
        ("GEN AVR. REPLACEMENT", "GEN AVR. REPLACEMENT", "gen avr replacement"),
        ("GEN AVR. 30 KVA", "GEN AVR. 30 KVA", "gen avr 30 kva"),
        ("Gen AVR. 2026 service", "Gen AVR. 2026 service", "gen avr service"),
        ("LOYER AVR. 2026", "LOYER MAI 2026", "loyer"),  # before a year, all in capitals: a month
        ("Loyer avr.", "Loyer mai", "loyer"),
        ("Loyer Avr. 2026", "Loyer Mai 2026", "loyer"),
    ],
)
def test_avr_in_capitals_at_a_sentences_end_is_a_part_not_a_month(written, now, shape):
    """B-3888: "Replace gen AVR." became "Replace gen MAI" on a May invoice, and a line "Generator AVR. 2026 service" of
    a July invoice made April the period of every line."""
    assert with_period(written, Period(2026, 5, 2), "", 2026) == now
    assert remark_shape(written) == remark_shape(now) == shape
    invoice = {"invoice_date": "2026-07-15", "line_items": [line("Generator AVR. 2026 service"), line("Labour")]}
    assert {period_of(li, invoice) for li in invoice["line_items"]} == {Period(2026, 7, 3)}


def test_april_put_back_in_capitals_stays_a_month_the_next_time():
    """B-3888: "AVR." alone in capitals is a part's name, so April is written in full."""
    april = with_period("LOYER JANV.", Period(2026, 4, 2), "", 2026)
    assert (april, with_period(april, Period(2026, 5, 2), "", 2026)) == ("LOYER AVRIL", "LOYER MAI")


@pytest.mark.parametrize(
    "description, period",
    [
        ("Période: déc. 2025", (2025, 12, 4)),
        ("Loyer janv. 2025", (2025, 1, 1)),
        ("Électricité févr. 2026", (2026, 2, 1)),
        ("Location avr. 2026", (2026, 4, 2)),
        ("Location fév 2026", (2026, 2, 1)),
        ("Entretien juill. 2025", (2025, 7, 3)),
        ("Entretien avr. livraison", (2026, 1, 1)),  # a short month with no year, as in English: the invoice date's
        ("Navrant décor 2025", (2026, 1, 1)),
        ("Livraison du déc-30", (2026, 1, 1)),  # (a day or an amount, no year near: the invoice date's, B-3872)
        ("Loyer déc. 2050.00", (2026, 1, 1)),
    ],
)
def test_a_line_naming_a_french_month_written_short_is_for_that_month(description, period):
    invoice = {"invoice_date": "2026-01-10", "line_items": [line(description)]}
    assert period_of(invoice["line_items"][0], invoice) == period


@pytest.mark.parametrize(
    "description, others, date, period",
    [
        ("Janitorial service", [], "2026-05-20", (2026, 5, 2)),  # the invoice date
        ("Janitorial service April 2026", [], "2026-05-03", (2026, 4, 2)),  # the line names its month
        ("Service period Apr 1 - Apr 30, 2026", [], "2026-05-03", (2026, 4, 2)),
        ("Entretien de février", [], "2026-03-02", (2026, 2, 1)),
        ("December cleaning", [], "2026-01-05", (2025, 12, 4)),  # last year's
        ("Cell plan", ["Service for mai 2026"], "2026-06-02", (2026, 5, 2)),  # another line names the only one
        ("Cell plan", ["March 2026 plan", "April 2026 plan"], "2026-06-02", (2026, 6, 2)),  # two months: the date
        ("Q1 2026 retainer", [], "2026-04-10", (2026, 3, 1)),
        ("Late fees may apply", [], "2026-01-05", (2026, 1, 1)),  # "may" alone is no month
        ("Mar 12 delivery", [], "2026-05-20", (2026, 5, 2)),  # a short month with no year neither
    ],
)
def test_the_period_is_the_one_a_line_names_else_the_invoice_dates(description, others, date, period):
    invoice = {"invoice_date": date, "line_items": [line(description), *(line(text) for text in others)]}
    assert period_of(invoice["line_items"][0], invoice) == period
    assert period_of(line("Janitorial service"), {"invoice_date": None}) is None


@pytest.mark.parametrize(
    "description, date, period",
    [
        ("Q4 maintenance", "2026-01-10", (2025, 12, 4)),  # last year's, as "December" is
        ("Q3 audit fieldwork", "2026-01-10", (2025, 9, 3)),
        ("Q2 retainer", "2026-01-10", (2026, 6, 2)),
        ("Q1 retainer", "2026-12-15", (2027, 3, 1)),  # next year's
        ("Q4 retainer", "2026-11-02", (2026, 11, 4)),  # this one: the invoice's month
    ],
)
def test_a_quarter_with_no_year_is_the_one_nearest_the_invoice_date(description, date, period):
    """B-2373: "Q4" with no year on an invoice of 10 January 2026 was Q4 2026, eleven months ahead: a month with no
    year was put in the nearest year, a quarter in the invoice's."""
    invoice = {"invoice_date": date, "line_items": [line(description)]}
    assert period_of(invoice["line_items"][0], invoice) == period


# --- The rules ---------------------------------------------------------------------------------------------------


@pytest.fixture
def books(store):
    """A janitor paid monthly to one account ("Sep janitorial 410 Elm" the latest), a carpet cleaning once."""
    reference = load_chart(store)
    vouchers = monthly("00740075", BRIGHTWAY, JANITOR, "{month} janitorial 410 Elm", 9)
    vouchers += [(740075, BRIGHTWAY, dt.date(2025, 10, 3), [(CARPET, 300, "carpet cleaning 3-1-204")])]
    load_journal(store, vouchers)
    return store, reference, prior_for(store, "Brightway Janitorial Ltd.")


def test_a_the_suppliers_usual_remark_for_the_account_with_this_invoices_month(books):
    _, reference, prior = books
    assert suggest_remark(line("Cleaning"), MAY, prior, JANITOR, reference) == (
        "May janitorial 410 Elm",
        "this supplier's usual remark for this account, 9 of 9 times",
    )
    # the month the line names, not the invoice date's
    assert (
        suggest_remark(line("Cleaning for April 2026"), MAY, prior, JANITOR, reference)[0] == "Apr janitorial 410 Elm"
    )
    assert suggest_remark(line("Carpets"), MAY, prior, CARPET, reference) == (
        "carpet cleaning 3-1-204",
        "this supplier's usual remark for this account, the one time",
    )
    assert rk.suggested(line(), MAY, prior, JANITOR, reference).source == "supplier"


def test_a_the_commonest_shape_wins_in_its_latest_wording_and_a_line_with_no_unit_takes_the_codes(store):
    reference = load_chart(store)
    vouchers = monthly(5100, "NORTHLINE MOBILITY", CELL, "KT {month}.cellphone", 6)
    vouchers += [(5100, "NORTHLINE MOBILITY", dt.date(2025, 7, 2), [(CELL, 80, "INV 778812 handset")]),
                 (5100, "NORTHLINE MOBILITY", dt.date(2025, 8, 2), [(CELL, 80, "Q3 roaming")])]  # fmt: skip
    load_journal(store, vouchers)
    prior = prior_for(store, "Northline Mobility")
    assert suggest_remark(line("Plan"), MAY, prior, CELL, reference) == (
        "KT May.cellphone",
        "this supplier's usual remark for this account, 6 of 8 times",
    )
    assert suggest_remark(line("Plan"), MAY, prior, "7510.5107", reference)[0] == "KT May.cellphone"


def test_b_a_line_on_a_business_unit_new_to_the_supplier_never_takes_another_units_or_another_accounts_remark(store):
    """B-4300: a line on a job the supplier never worked on took the supplier's commonest remark whatever its account
    ("janitorial" for a courier's line), and one ending with another job's word ("courier charges Alder")."""
    reference = load_chart(store)
    load_journal(store, [
        *monthly(6400, "TWO TRADES LTD", COURIER, "courier charges", 4),
        *monthly(6400, "TWO TRADES LTD", JANITOR, "janitorial", 9),
        *monthly(6500, "TWO PLACE COURIER", COURIER, "courier charges Alder", 5),
        *monthly(6500, "TWO PLACE COURIER", f"{FACILITIES}.7340.3307", "janitorial", 2),
        *monthly(6600, "ANOTHER SUPPLIER", JANITOR, "janitorial Alder", 3),
        *monthly(6600, "ANOTHER SUPPLIER", CELL, "phones Alder", 3),
    ])  # fmt: skip
    there = f"{FACILITIES}.7420.4207"
    assert suggest_remark(line("Waybill 77"), MAY, prior_for(store, "Two Trades Ltd"), there, reference) == (
        "courier charges",
        "this supplier's usual remark for 7420.4207 on other business units, 4 of its 4 lines (none for this account "
        "yet)",
    )
    two = prior_for(store, "Two Place Courier")
    assert suggest_remark(line("Waybill 77"), MAY, two, COURIER, reference)[0] == "courier charges Alder"
    assert suggest_remark(line("Waybill 77"), MAY, two, there, reference) == ("Waybill 77", "from the invoice's line")


def test_b_an_account_with_no_remark_yet_takes_the_suppliers_one_shape_only_when_it_is_on_most_lines(books, store):
    _, reference, prior = books
    assert suggest_remark(line("Recycling pick-up"), MAY, prior, f"{FACILITIES}.7340.3307", reference) == (
        "May janitorial 410 Elm",
        "this supplier's usual remark, 9 of its 10 lines (none for this account yet)",
    )
    # A supplier with no usual shape: the invoice's own words.
    load_journal(store, [
        (6200, "CEDAR OFFICE SUPPLY", dt.date(2025, m, 5), [(f"{MAIN}.7410.4107", 50, remark)])
        for m, remark in enumerate(["copy paper", "toner 3-1-204", "pens", "desk lamp"], 1)
    ], name="second.csv")  # fmt: skip
    mixed = prior_for(store, "Cedar Office Supply")
    assert suggest_remark(line("Recycling pick-up"), MAY, mixed, COURIER, reference) == (
        "Recycling pick-up",
        "from the invoice's line",
    )
    # Two lines are too few to call a shape the usual one.
    load_journal(store, monthly(6300, "TWO LINE COURIER", COURIER, "courier charges", 2), name="third.csv")
    few = prior_for(store, "Two Line Courier")
    assert suggest_remark(line("Parcel"), MAY, few, CARPET, reference)[1] == "from the invoice's line"


def test_c_with_no_history_the_invoices_line_else_the_accounts_name(books):
    store, reference, _ = books
    nobody = prior_for(store, "Somebody New Inc.")
    assert not nobody
    for prior in (nobody, None):
        assert suggest_remark(line("Courier charges"), MAY, prior, COURIER, reference) == (
            "Courier charges",
            "from the invoice's line",
        )
    long = line("Monthly janitorial service for the head office building - May 2026")
    assert suggest_remark(long, MAY, None, JANITOR, reference) == (
        "Monthly janitorial service May",
        "from the invoice's line, shortened to 30 characters",
    )
    assert suggest_remark(line(""), MAY, None, JANITOR, reference) == ("Janitorial Contract", "the account's name")
    assert suggest_remark(line(""), MAY, None, "", reference) == ("", "")
    # A line with no account: the invoice's wording, whatever the supplier's history.
    assert suggest_remark(line("Extra clean-up"), MAY, books[2], "", reference)[1] == "from the invoice's line"


# --- Filling a coding's lines ------------------------------------------------------------------------------------


def _coding(store, reference, *descriptions, vendor="Brightway Janitorial Ltd."):
    return code_from_capture(captured(vendor, *descriptions), reference, [], store, text="").coding


def test_each_line_gets_its_accounts_remark_and_a_persons_is_never_replaced(books):
    store, reference, _ = books
    coding = _coding(store, reference, "Janitorial service", "Something else entirely")
    first, second = coding.line_items
    first.predicted_cost_center, first.predicted_gl_code = MAIN, "7340.3307"
    second.predicted_cost_center, second.predicted_gl_code = "UNASSIGNED", "UNASSIGNED"
    rk.fill_remarks(coding, store, reference)
    assert (first.remark, first.remark_from) == ("Jan janitorial 410 Elm", "supplier")  # (read on 2026-01-20)
    assert (second.remark, second.remark_from) == ("Something else entirely", "invoice")  # no account: its wording

    # The account changes: the suggestion follows it...
    first.predicted_gl_code = "7340.3313"
    rk.fill_remarks(coding, store, reference)
    assert (first.remark, first.remark_from) == ("carpet cleaning 3-1-204", "supplier")
    # ...unless a person typed the remark,
    first.remark, first.remark_from = "PM windows 3-1-204", "person"
    first.predicted_gl_code = "7340.3307"
    rk.fill_remarks(coding, store, reference)
    assert (first.remark, first.remark_from) == ("PM windows 3-1-204", "person")
    # a remark typed exactly as suggested is the suggestion, and a person's remark cleared stays empty (D-229).
    first.remark = "Jan janitorial 410 Elm"
    rk.fill_remarks(coding, store, reference)
    assert first.remark_from == "supplier"
    first.remark, first.remark_from = "", "person"
    rk.fill_remarks(coding, store, reference)
    assert (first.remark, first.remark_from) == ("", "person")


def test_an_install_with_no_chart_stores_its_invoices_as_before_unless_remarks_go_to_jd_edwards(
        store, reference, ground_truth):  # fmt: skip
    coding = InvoiceCoding.model_validate(ground_truth)
    before = coding.to_output()
    output, _ = finalise_coding(coding, reference, Settings(), store=store)
    assert output["line_items"] == before["line_items"] and not any("remark" in li for li in output["line_items"])
    # JD Edwards shown, its remarks still AP Coder's references: nothing either.
    store.set_setting(jde_settings.SHOW_SETTING, "1")
    jde_settings.save(store, jde_settings.JdeSettings())
    output, _ = finalise_coding(InvoiceCoding.model_validate(ground_truth), reference, Settings(), store=store)
    assert output["line_items"] == before["line_items"]
    # The remarks go as typed: each line gets one, from the invoice's line (no history).
    jde_settings.save(store, jde_settings.JdeSettings(remarks=jde_settings.REMARKS_TYPED))
    output, _ = finalise_coding(InvoiceCoding.model_validate(ground_truth), reference, Settings(), store=store)
    for li, was in zip(output["line_items"], before["line_items"], strict=True):
        assert li["remark"] == shortened(was["description"]) and li["remark_from"] == "invoice"
        assert {k: v for k, v in li.items() if k not in ("remark", "remark_from")} == was


def test_with_a_chart_an_invoice_read_gets_its_remarks(books):
    store, reference, _ = books
    coding = _coding(store, reference, "Janitorial service")
    output, _ = finalise_coding(coding, reference, Settings(), store=store)
    (li,) = output["line_items"]
    assert (li["predicted_gl_code"], li["remark"], li["remark_from"]) == (
        "7340.3307",
        "Jan janitorial 410 Elm",
        "supplier",
    )


# --- Too long for JD Edwards -------------------------------------------------------------------------------------


def test_a_remark_over_30_characters_is_a_finding_that_holds_only_where_remarks_are_typed(reference, ground_truth):
    ground_truth["line_items"][0].update(remark="coffee supplies for the 3rd floor kitchen", remark_from="person")
    ground_truth["line_items"][1].update(remark="x" * 30, remark_from="person")  # exactly 30: fine
    coding = InvoiceCoding.model_validate(ground_truth)
    found = [i for i in validate_coding(coding, reference).issues if i.code == "REMARK_LONG"]
    assert [(i.severity, i.line_number) for i in found] == [("warning", 1)]
    assert found[0].message == ("The remark has 41 characters and JD Edwards keeps 30: shorten it, or it is keyed as "
                                "“coffee supplies for the 3rd”")  # fmt: skip
    typed = [i for i in validate_coding(coding, reference, remarks_typed=True).issues if i.code == "REMARK_LONG"]
    assert [(i.severity, i.line_number) for i in typed] == [("error", 1)]
    assert coding.to_output()["line_items"][0]["remark"] == "coffee supplies for the 3rd floor kitchen"  # not cut


# --- The review screen's grid ------------------------------------------------------------------------------------

HEADER = ("vendor_name", "invoice_number", "invoice_date", "po_number", "payment_terms", "due_date", "currency",
          "supplier_province", "ship_to_province", "gst_hst_registration_number", "qst_registration_number",
          "original_invoice_number", "remit_bank_account", "subtotal", "tax_total", "grand_total")  # fmt: skip


def _rebuilt(ground_truth, proposed, **columns):
    lines = pd.DataFrame(ground_truth["line_items"])
    for name, values in columns.items():
        lines[name] = values
    coding, problems = coding_from_inputs({k: ground_truth[k] for k in HEADER}, lines,
                                          pd.DataFrame(ground_truth["tax_lines"]), proposed)  # fmt: skip
    assert not problems
    return [(li.remark, li.remark_from) for li in coding.line_items]


def test_the_grids_remark_is_a_persons_once_it_is_not_the_one_proposed(ground_truth):
    proposed = {**ground_truth, "line_items": [dict(li) for li in ground_truth["line_items"]]}
    proposed["line_items"][0].update(remark="May janitorial 410 Elm", remark_from="supplier")
    n = len(ground_truth["line_items"])
    rest = [("", "")] * (n - 1)
    # A grid with no remark column: each line keeps the remark it was proposed with.
    assert _rebuilt(ground_truth, proposed) == [("May janitorial 410 Elm", "supplier"), *rest]
    # Left as proposed, typed, cleared.
    assert _rebuilt(ground_truth, proposed, remark=["May janitorial 410 Elm"] + [""] * (n - 1))[0] == (
        "May janitorial 410 Elm",
        "supplier",
    )
    assert _rebuilt(ground_truth, proposed, remark=["  KT May.windows   3-1-204 "] + [None] * (n - 1)) == [
        ("KT May.windows 3-1-204", "person"),
        *rest,
    ]
    assert _rebuilt(ground_truth, proposed, remark=[""] * n) == [("", ""), *rest]
    # With where it is from beside it (the screen's draft), that is what it says.
    assert _rebuilt(ground_truth, proposed, remark=["May janitorial 410 Elm"] + [""] * (n - 1),
                    remark_from=["person"] + [""] * (n - 1))[0] == ("May janitorial 410 Elm", "person")  # fmt: skip
    assert rk.typed("x" * 40, {"remark": "old"}) == ("x" * 40, "person")  # kept whole: the check says it is long
    assert rk.typed(rk.CLEARED, {"remark": "old"}) == ("", "person")  # the box emptied: no remark, a person's (D-229)


# --- Learned on approval -----------------------------------------------------------------------------------------


def test_an_approved_remark_is_learned_and_a_typed_one_outweighs_last_years(books, tmp_path):
    """The journal has "courier charges" four times (each counts 1). AP types its own remark once (5): it is the
    supplier's remark for the account from then on, with the next invoice's month; approved as suggested (3) it
    counts again. A remark approved for another account does not move this one."""
    store, reference, _ = books
    vendor = "Rapidway Courier Inc."
    load_journal(store, monthly(8800, "RAPIDWAY COURIER INC.", COURIER, "courier charges", 4), name="courier.csv")

    def read(number, description="Overnight parcel"):
        coding = code_from_capture(captured(vendor, description, number=number), reference, [], store, text="").coding
        rk.fill_remarks(coding, store, reference)
        return coding

    first = read("RC-1")
    (li,) = first.line_items
    assert (li.predicted_gl_code, li.remark, li.remark_from) == ("7420.4207", "courier charges", "supplier")
    li.remark, li.remark_from = "KT Jan.parcels 3-1-204", "person"
    approve(store, tmp_path, first, [COURIER])
    assert [(r["final_remark"], r["remark_from"], r["lines"]) for r in store.approved_coding(
        "rapidway courier")["remarks"]] == [("KT Jan.parcels 3-1-204", "person", 1)]  # fmt: skip

    prior = prior_for(store, vendor)
    usual = prior.use(COURIER).remarks[0]
    assert (usual.shape, usual.lines, usual.example, usual.typed) == (
        "kt parcels 3-1-204", 1, "KT Jan.parcels 3-1-204", True)  # fmt: skip
    assert prior.use(COURIER).remarked == 5
    assert suggest_remark(line("Parcel"), MAY, prior, COURIER, reference) == (
        "KT May.parcels 3-1-204", "the remark AP typed for this supplier's account here, 1 of 5 times")  # fmt: skip

    second = read("RC-2")
    assert (second.line_items[0].remark, second.line_items[0].remark_from) == ("KT Jan.parcels 3-1-204", "supplier")
    approve(store, tmp_path, second, [COURIER])
    again = prior_for(store, vendor).use(COURIER)
    assert [(r.shape, r.lines) for r in again.remarks] == [("kt parcels 3-1-204", 2), ("courier charges", 4)]
    assert again.remarked == 6
    # the accounts are ranked by the journal's remarks as before: an approved remark is no word of the account's
    assert again.remark_keys == prior_for(store, vendor).use(COURIER).remark_keys == prior.use(COURIER).remark_keys


def _split(store, reference, vendor, first_account, second_account):
    """A one-line invoice of ``vendor`` split 60/40 over two accounts, as ``review.split_line`` leaves its parts."""
    coding = _coding(store, reference, "Parcel pick-up", "Parcel pick-up", vendor=vendor)
    for li, account, share in zip(coding.line_items, (first_account, second_account), ("60%", "40%"), strict=True):
        li.predicted_cost_center, li.predicted_gl_code = account.split(".", 1)
        li.description, li.reasoning_justification = f"Parcel pick-up ({share})", f"Split from line 1 ({share})."
    return coding


def test_the_parts_of_a_split_line_share_the_lines_remark_without_the_splits_mark(books):
    """B-2263: the second part of a split, on an account the supplier has no remark for, took the description with
    the split's mark ("Parcel pick-up (40%)") as its remark. It takes the remark the first part has, or the one
    suggested for its own account when there is one; a remark typed on it stays."""
    store, reference, _ = books
    load_journal(store, monthly(6300, "TWO LINE COURIER", COURIER, "courier charges", 2), name="third.csv")
    elsewhere = f"{FACILITIES}.7420.4207"
    coding = _split(store, reference, "Two Line Courier", COURIER, elsewhere)
    first, second = coding.line_items
    rk.fill_remarks(coding, store, reference)
    assert (first.remark, first.remark_from) == ("courier charges", "supplier")
    assert (second.remark, second.remark_from) == ("courier charges", "supplier")
    # Neither account has a remark: the line's own words, without "(60%)" and "(40%)".
    coding = _split(store, reference, "Nobody Known Ltd.", elsewhere, COURIER)
    rk.fill_remarks(coding, store, reference)
    assert [(li.remark, li.remark_from) for li in coding.line_items] == [("Parcel pick-up", "invoice")] * 2
    # The part's own account has a remark: that one. A remark a person typed on the part stays.
    coding = _split(store, reference, "Brightway Janitorial Ltd.", JANITOR, CARPET)
    rk.fill_remarks(coding, store, reference)
    assert [li.remark for li in coding.line_items] == ["Jan janitorial 410 Elm", "carpet cleaning 3-1-204"]
    coding = _split(store, reference, "Two Line Courier", COURIER, elsewhere)
    first, second = coding.line_items
    second.remark, second.remark_from = "parcels annex", "person"
    rk.fill_remarks(coding, store, reference)
    assert (second.remark, second.remark_from) == ("parcels annex", "person")
    # A remark typed on the first part is the line's: the second part, not typed, follows it.
    second.remark, second.remark_from = "", ""
    first.remark, first.remark_from = "KT parcels 3-1-204", "person"
    rk.fill_remarks(coding, store, reference)
    assert (second.remark, second.remark_from) == ("KT parcels 3-1-204", "invoice")


@pytest.mark.parametrize(
    ("typed_on", "typed", "next_on", "carried"),
    [
        ("2026-11-12", "courier nov 2026 waybill", "2026-12-10", "courier dec 2026 waybill"),
        ("2026-11-12", "courier nov 2026 waybill", "2026-11-26", "courier nov 2026 waybill"),  # the same month
        ("2026-12-10", "courier Dec 2026 waybill", "2027-01-14", "courier Jan 2027 waybill"),  # across a year end
        ("2026-12-10", "courier dec/26 waybill", "2027-01-14", "courier jan/27 waybill"),
        ("2026-12-10", "courier December waybill", "2027-01-14", "courier January waybill"),
    ],
)
def test_a_remark_typed_with_a_month_names_the_next_invoices_month(books, tmp_path, typed_on, typed, next_on, carried):
    """A remark a person typed once is the supplier's from then on: the month (and year) it names is the one of the
    invoice it is carried to, never the one it was typed in."""
    store, reference, _ = books
    vendor = "Rapidway Courier Inc."
    load_journal(store, monthly(8800, "RAPIDWAY COURIER INC.", COURIER, "courier charges", 4), name="courier.csv")

    def read(number, on):
        coding = code_from_capture(captured(vendor, "Overnight parcel", number=number), reference, [], store,
                                   text="").coding  # fmt: skip
        coding.invoice_date = dt.date.fromisoformat(on)
        rk.fill_remarks(coding, store, reference)
        return coding

    first = read("RC-1", typed_on)
    first.line_items[0].remark, first.line_items[0].remark_from = typed, "person"
    approve(store, tmp_path, first, [COURIER])
    (li,) = read("RC-2", next_on).line_items
    assert (li.remark, li.remark_from) == (carried, "supplier")


def test_a_database_made_before_gets_the_remark_columns(store):
    with store._conn() as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(feedback)")]
    assert columns[columns.index("final_remark") + 1] == "remark_from"  # (columns added since come after them)
