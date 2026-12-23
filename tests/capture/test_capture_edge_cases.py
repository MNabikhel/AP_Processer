"""Capture edge cases found by a bug hunt: each test reproduces a wrong result the reader once gave."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from ap_coder.capture import analyze, build_layout
from ap_coder.capture.bridge import ai_values
from ap_coder.capture.supplier import AUTONOMOUS, confirmed_values, learn, should_auto_approve
from ap_coder.capture.types import VERIFIED
from tests.pdfs import text_pdf as _pdf

TODAY = dt.date(2026, 10, 9)


_ACME = [
    (60, 60, "Acme Supply Ltd."), (60, 75, "12 Main St, Calgary, AB T2P 1A1"),
    (60, 90, "GST Reg. No. 123456782 RT0001"),
    (380, 120, "Invoice No:"), (460, 120, "AC-1001"), (380, 135, "Invoice Date:"), (460, 135, "2026-09-14"),
    (60, 250, "Description"), (300, 250, "Qty"), (500, 250, "Amount"),
    (60, 265, "Toner cartridges"), (300, 265, "2"), (500, 265, "1,000.00"),
    (380, 500, "Subtotal"), (500, 500, "1,000.00"), (380, 515, "GST 5%"), (500, 515, "50.00"),
    (380, 530, "Total Due CAD"), (500, 530, "1,050.00"),
]  # fmt: skip
_ACME_TRUTH = {
    "vendor_name": "Acme Supply Ltd.", "invoice_number": "AC-1001", "invoice_date": "2026-09-14", "currency": "CAD",
    "gst_hst_registration_number": "123456782RT0001", "subtotal": 1000.0, "grand_total": 1050.0,
    "tax_lines": [{"tax_type": "GST", "tax_amount": 50.0}],
}  # fmt: skip


def test_an_amount_the_coding_has_differently_is_not_verified(tmp_path):
    """The coding (what an autonomous approval posts) says subtotal 1,450.00; the page prints 1,000.00. The
    page's value adding up must not make the field "verified" (and the invoice touchless) while the posted
    value differs from it."""
    pdf = _pdf(tmp_path, _ACME)
    layout = build_layout(pdf, ocr=False)
    template = None
    for _ in range(3):
        template = learn(template, layout, confirmed_values(_ACME_TRUTH))
    agree = analyze(pdf, ocr=False, ai_values=ai_values(_ACME_TRUTH), template=template, today=TODAY)
    assert should_auto_approve(AUTONOMOUS, agree, True)[0]  # the coding matches the page: touchless
    coding = {**_ACME_TRUTH, "subtotal": 1450.0}
    capture = analyze(pdf, ocr=False, ai_values=ai_values(coding), template=template, today=TODAY)
    assert capture.fields["subtotal"].status != VERIFIED
    assert not should_auto_approve(AUTONOMOUS, capture, True)[0]


def test_credit_marks_and_separator_dashes_around_amounts(tmp_path):
    """A "Cr" after an amount is a credit however it is cased; a dash between the amount and more words on
    the line ("$1,050.00 - Payable on receipt") is a separator, not a trailing minus."""
    from ap_coder.capture.normalize import find_amounts, parse_amount

    assert parse_amount("1,050.00 Cr") == -1050.0
    assert parse_amount("1,050.00 CR") == -1050.0
    assert parse_amount("1,050.00-") == -1050.0
    assert parse_amount("$1,050.00 - Payable on receipt") == 1050.0
    assert [v for v, _, _ in find_amounts("Period 2026-10 total 45.00")][-1] == 45.0
    assert -2026.0 not in [v for v, _, _ in find_amounts("Period 2026-10 total 45.00")]
    pdf = _pdf(tmp_path, [(60, 60, "Acme Supply Ltd."), (380, 500, "Subtotal"), (500, 500, "1,000.00"),
                          (380, 515, "GST 5%"), (500, 515, "50.00"),
                          (380, 530, "Total Due: $1,050.00 - Payable on receipt")])  # fmt: skip
    capture = analyze(pdf, ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0
    assert all(c["ok"] for c in capture.checks if c["code"] == "TOTALS_ADD_UP")


def _fake_ocr(monkeypatch) -> list:
    """OCR that records the page images it is given (and reads nothing): no model needed."""
    from ap_coder.capture import layout as layout_mod

    seen: list = []
    monkeypatch.delenv("AP_OCR_CACHE", raising=False)
    monkeypatch.setattr(layout_mod, "ocr_available", lambda: True)
    monkeypatch.setattr(layout_mod, "_engine", lambda name=None: lambda img: seen.append(img) or [])
    return seen


def test_a_multi_page_tiff_scan_is_read_page_by_page_at_its_own_resolution(tmp_path, monkeypatch):
    """A faxed or scanned invoice saved as one TIFF with a page per frame, at 200 dpi: every page is read
    (the totals are often on the last), and at the resolution it was scanned at, not shrunk to 72 dpi."""
    from PIL import Image

    seen = _fake_ocr(monkeypatch)
    pages = [Image.new("RGB", (1700, 2200), "white") for _ in range(2)]
    path = tmp_path / "scan.tif"
    pages[0].save(path, save_all=True, append_images=pages[1:], dpi=(200, 200))
    layout = build_layout(path)
    assert [p.number for p in layout.pages] == [1, 2]
    assert [img.shape[:2] for img in seen] == [(2200, 1700), (2200, 1700)]


def test_a_transparent_png_is_read_on_white_paper(tmp_path, monkeypatch):
    """A PNG with a transparent background (an export, a screenshot): its transparent pixels are paper, not
    black, or the black text disappears into a black page."""
    from PIL import Image, ImageDraw

    seen = _fake_ocr(monkeypatch)
    img = Image.new("RGBA", (400, 300), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((20, 20), "Total 1,050.00", fill=(0, 0, 0, 255))
    path = tmp_path / "invoice.png"
    img.save(path)
    build_layout(path)
    assert tuple(seen[0][150, 200]) == (255, 255, 255)  # the background
    assert seen[0].min() < 50  # the text is still dark


def _unicode_pdf(tmp_path: Path, lines: list[tuple[float, float, str]], name: str) -> Path:
    """A PDF whose text layer holds exactly these characters (a Unicode font, so accents and leaders survive)."""
    import pymupdf

    font = pymupdf.Font("cjk")
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for x, y, text in lines:
        writer = pymupdf.TextWriter(page.rect)
        writer.append((x, y), text, font=font, fontsize=10)
        writer.write_text(page)
    path = tmp_path / name
    doc.save(path)
    return path


def test_accents_stored_decomposed_in_the_text_layer(tmp_path):
    """Some PDF producers store "é" as "e" + a combining accent: the labels must still point at their values."""
    import unicodedata

    lines = [(60, 60, "Acme Supply Ltd."), (300, 120, "Numéro de facture: 12345"),
             (300, 135, "Date de facturation: 2026-09-14")]  # fmt: skip
    pdf = _unicode_pdf(tmp_path, [(x, y, unicodedata.normalize("NFD", t)) for x, y, t in lines], "nfd.pdf")
    import pymupdf

    with pymupdf.open(pdf) as doc:
        assert "é" in doc[0].get_text()  # the text layer really is decomposed
    capture = analyze(pdf, ocr=False, today=TODAY)
    assert capture.fields["invoice_number"].value == "12345"


def test_an_amount_after_ellipsis_leaders_keeps_its_place(tmp_path):
    """Word turns "..." into "…": "Total………… 1,050.00". The amount's span must stay on the printed text
    (compatibility forms such as "…" -> "..." change the length), or the total is lost."""
    from ap_coder.capture.normalize import find_amounts

    text = "Total………………… 1,050.00"
    assert [(v, text[a:b].strip()) for v, a, b in find_amounts(text)] == [(1050.0, "1,050.00")]
    pdf = _unicode_pdf(tmp_path, [(60, 60, "Acme Supply Ltd."), (300, 530, text)], "leaders.pdf")
    assert analyze(pdf, ocr=False, today=TODAY).fields["grand_total"].value == 1050.0


def _credit_memo(title: str, total_label: str, amounts: tuple[str, str, str, str]) -> list[tuple[float, float, str]]:
    line, sub, gst, total = amounts
    return [
        (60, 60, "Acme Supply Ltd."), (60, 75, "12 Main St, Calgary, AB T2P 1A1"), (400, 60, title),
        (380, 100, "Credit Memo No: CM-2045"), (380, 115, "Date: 2026-09-20"), (380, 130, "Original Invoice: AC-0998"),
        (60, 200, "Description"), (300, 200, "Qty"), (500, 200, "Amount"),
        (60, 215, "Returned toner cartridges"), (300, 215, "2"), (500, 215, line),
        (380, 500, "Subtotal"), (500, 500, sub), (380, 515, "GST 5%"), (500, 515, gst),
        (380, 530, total_label), (500, 530, total),
    ]  # fmt: skip


_POSITIVE = ("1,000.00", "1,000.00", "50.00", "1,050.00")


def test_a_credit_memo_printed_with_positive_amounts_is_a_credit(tmp_path):
    """Many suppliers print a credit memo's amounts without a sign, under a "CREDIT MEMO" title. AP Coder
    posts credits as negative amounts: read as printed, the credit would be posted as an invoice to pay."""
    for i, (title, label) in enumerate([("CREDIT MEMO", "Total Credit"), ("NOTE DE CRÉDIT", "Montant crédité")]):
        pdf = _unicode_pdf(tmp_path, _credit_memo(title, label, _POSITIVE), f"cm{i}.pdf")
        capture = analyze(pdf, ocr=False, today=TODAY)
        got = {f: capture.fields[f].value for f in ("subtotal", "gst_amount", "grand_total")}
        assert got == {"subtotal": -1000.0, "gst_amount": -50.0, "grand_total": -1050.0}, title
        assert [li.amount for li in capture.line_items] == [-1000.0]
        assert all(c["ok"] for c in capture.checks if c["code"] in ("TOTALS_ADD_UP", "LINES_ADD_UP"))
    # Printed with its signs, a credit memo is read as printed; an invoice stays positive.
    signed = ("-1,000.00", "-1,000.00", "-50.00", "-1,050.00")
    capture = analyze(_pdf(tmp_path, _credit_memo("CREDIT MEMO", "Total Credit", signed), "signed.pdf"), ocr=False,
                      today=TODAY)  # fmt: skip
    assert capture.fields["grand_total"].value == -1050.0 and capture.line_items[0].amount == -1000.0
    invoice = [(x, y, "INVOICE" if t == "CREDIT MEMO" else t) for x, y, t in _credit_memo("CREDIT MEMO", "Total Due",
               _POSITIVE) if not t.startswith(("Credit Memo No", "Original"))]  # fmt: skip
    capture = analyze(_pdf(tmp_path, invoice, "invoice.pdf"), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0


def test_a_learned_template_reads_a_positive_credit_memo_as_a_credit(tmp_path):
    from ap_coder.capture.supplier import apply_template

    truth = {"vendor_name": "Acme Supply Ltd.", "subtotal": -1000.0, "grand_total": -1050.0,
             "tax_lines": [{"tax_type": "GST", "tax_amount": -50.0}]}  # fmt: skip
    layout = build_layout(_pdf(tmp_path, _credit_memo("CREDIT MEMO", "Total Credit", _POSITIVE)), ocr=False)
    read = apply_template(learn(None, layout, confirmed_values(truth)), layout)
    assert read["grand_total"][0].value == -1050.0 and read["subtotal"][0].value == -1000.0


def _sign(capture) -> list[str]:
    from ap_coder.capture.bridge import review_issues

    return [words for severity, code, words in review_issues(capture, "CAD") if code == "SIGN_TO_CONFIRM"]


def _totals(capture) -> tuple:
    return tuple(capture.fields[f].value for f in ("subtotal", "gst_amount", "grand_total"))


_RETURNED = ("310.00", "310.00", "15.50", "325.50")


def _titled(title: str) -> list[tuple[float, float, str]]:
    """A credit under ``title`` alone: its number under a label that says nothing of a credit."""
    return [(x, y, "Document No: CR-2045" if t.startswith("Credit Memo No") else t)
            for x, y, t in _credit_memo(title, "Total", _RETURNED)]  # fmt: skip


def test_an_invoice_with_an_empty_credit_memo_number_field_stays_an_invoice(tmp_path):
    """B-3663: an invoice's form with a "Credit memo no.:" field left "N/A", "-" or blank was read as a credit: its
    subtotal, tax, total and line all turned negative, with nothing said. A credit's number field with no number is no
    clue."""
    for i, blank in enumerate(["N/A", "-", ""]):
        cells = [(x, y, "INVOICE" if t == "CREDIT MEMO" else t) for x, y, t in _credit_memo("CREDIT MEMO", "Total Due",
                 _RETURNED) if not t.startswith(("Credit Memo No", "Original"))]  # fmt: skip
        cells += [(380, 100, "Invoice No: AC-1040"), (380, 145, "Credit memo no.:"), (470, 145, blank)]
        capture = analyze(_pdf(tmp_path, [c for c in cells if c[2]], f"blank{i}.pdf"), ocr=False, today=TODAY)
        assert _totals(capture) == (310.0, 15.5, 325.5), blank
        assert not capture.credit_note and not _sign(capture)


@pytest.mark.parametrize("title", ["CREDIT MEMO:", "CREDIT NOTE #", "CREDIT MEMO NO.:"])
def test_a_credit_whose_number_is_on_the_line_below_its_title_stays_a_credit(title, tmp_path):
    """A credit titled "CREDIT MEMO:" with its number printed on the line below, its amounts without signs: the title
    is the clue, its number field blank only on its own row. With no invoice title on the page it is a credit, as
    before; only an invoice's form with such a field blank is no credit (B-3663)."""
    cells = [*_titled(title), (400, 74, "CM-5512")]
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert _totals(capture) == (-310.0, -15.5, -325.5) and capture.credit_note
    assert not _sign(capture)


def test_a_page_titled_both_invoice_and_credit_is_read_as_printed_for_a_person(tmp_path):
    """An INVOICE that also carries a credit memo's number, or a total labelled "Total credit": one clue against the
    other never turns the signs round. Read as printed, and SIGN_TO_CONFIRM sends it to a person (B-3663)."""
    from ap_coder.capture.supplier import touchless_gates
    from ap_coder.coding.bulk import AFTER_PROCESSING
    from ap_coder.ops.help import CHECKS

    assert "SIGN_TO_CONFIRM" in AFTER_PROCESSING and "SIGN_TO_CONFIRM" in CHECKS  # kept when checked again

    base = [(x, y, "INVOICE" if t == "CREDIT MEMO" else t) for x, y, t in _credit_memo("CREDIT MEMO", "Total Due",
            _RETURNED) if not t.startswith(("Credit Memo No", "Original"))]  # fmt: skip
    numbered = [*base, (380, 100, "Credit Memo No: CM-3381")]
    credit_total = [(x, y, "Total credit" if t == "Total Due" else t) for x, y, t in base]
    for i, cells in enumerate([numbered, credit_total]):
        capture = analyze(_pdf(tmp_path, cells, f"both{i}.pdf"), ocr=False, today=TODAY)
        assert _totals(capture) == (310.0, 15.5, 325.5) and not capture.credit_note
        (said,) = _sign(capture)
        assert "both an invoice and a credit" in said
        gates = touchless_gates([{"code": "SIGN_TO_CONFIRM", "severity": "warning"}], grand_total=325.5)
        assert any("credit" in g for g in gates)


@pytest.mark.parametrize("title", ["CREDIT", "CREDIT ADJUSTMENT", "Credit Notice", "RETURN CREDIT"])
def test_a_credit_title_the_reader_does_not_know_is_read_as_printed_for_a_person(title, tmp_path):
    """A credit printed with positive amounts under a title AP Coder does not know was read as an invoice to pay, with
    no finding. It is not turned negative on that one word: SIGN_TO_CONFIRM sends it to a person."""
    capture = analyze(_pdf(tmp_path, _titled(title)), ocr=False, today=TODAY)
    assert _totals(capture) == (310.0, 15.5, 325.5) and not capture.credit_note
    (said,) = _sign(capture)
    assert title in said


@pytest.mark.parametrize("title", ["TAX CREDIT NOTE", "RETURN CREDIT MEMO", "CREDIT MEMO / NOTE DE CRÉDIT"])
def test_a_title_ending_credit_note_or_memo_is_a_credit(title, tmp_path):
    """ "TAX CREDIT NOTE" and "RETURN CREDIT MEMO" (a credit title after a word or two) printed without signs were
    read as invoices to pay."""
    capture = analyze(_unicode_pdf(tmp_path, _titled(title), "t.pdf"), ocr=False, today=TODAY)
    assert _totals(capture) == (-310.0, -15.5, -325.5) and capture.credit_note
    assert not _sign(capture)


@pytest.mark.parametrize("title", [
    "C R E D I T  N O T E", "C R E D I T   M E M O", "N O T E  D E  C R E D I T", "A V O I R",
])  # fmt: skip
def test_a_credit_title_set_with_its_letters_apart_is_a_credit(title, tmp_path):
    """B-3900: a title whose letters are set wide apart, as a designed template sets it, comes out of the PDF as single
    letters: the credit was read as an invoice to pay, with nothing said."""
    capture = analyze(_pdf(tmp_path, _titled(title)), ocr=False, today=TODAY)
    assert _totals(capture) == (-310.0, -15.5, -325.5) and capture.credit_note
    first, *rest = title.split("  ")  # its words further apart: cells of their own on the row
    apart = [(400, 60, first), *((500 + 60 * i, 60, w.strip()) for i, w in enumerate(rest))]
    capture = analyze(_pdf(tmp_path, [*_titled(""), *apart], "apart.pdf"), ocr=False, today=TODAY)
    assert _totals(capture) == (-310.0, -15.5, -325.5) and capture.credit_note


@pytest.mark.parametrize("title", [
    "VENDOR CREDIT", "Supplier Credit", "CREDIT STATEMENT", "CREDIT-NOTE", "INVOICE - CREDIT", "FACTURE CREDIT",
    "BON DE CREDIT", "NOTE CREDIT", "REFUND", "REFUND NOTE", "REMBOURSEMENT", "D'AVOIR",
])  # fmt: skip
def test_more_titles_that_may_say_credit_are_for_a_person(title, tmp_path):
    """B-3900: a credit under one of these titles was read as an invoice to pay, with nothing said of its sign."""
    capture = analyze(_pdf(tmp_path, _titled(title)), ocr=False, today=TODAY)
    assert _totals(capture) == (310.0, 15.5, 325.5) and not capture.credit_note
    (said,) = _sign(capture)
    assert title in said


@pytest.mark.parametrize("title", [
    "Kestrel Industrial Ltd. CREDIT NOTE", "ORIGINAL CREDIT NOTE", "*** CREDIT MEMO ***",
])  # fmt: skip
def test_a_large_line_ending_in_a_credits_title_is_for_a_person(title, tmp_path):
    """B-3900: a supplier's name and the title beside it in one large type are read as one line, which no title
    matched: a credit read as an invoice to pay. The same words in small print ("Refer to credit memo") say nothing."""
    cells = [c for c in _titled("") if c[2]]
    capture = analyze(_pdf(tmp_path, [*cells, (60, 40, title, 18)]), ocr=False, today=TODAY)
    assert _totals(capture) == (310.0, 15.5, 325.5) and _sign(capture)
    small = analyze(_pdf(tmp_path, [*cells, (60, 40, "Refer to credit memo")], "small.pdf"), ocr=False, today=TODAY)
    assert _totals(small) == (310.0, 15.5, 325.5) and not _sign(small)


@pytest.mark.parametrize("line", ["Refund", "Supplier credit", "Remboursement", "Invoice credit"])
def test_an_invoices_own_refund_line_says_nothing_of_its_sign(line, tmp_path):
    """B-3900: a line of an ordinary invoice near the top of its page ("Refund" at -50.00) is no title."""
    cells = [c for c in _ACME if c[1] not in (250, 265)] + [
        (60, 180, "Description"), (300, 180, "Qty"), (500, 180, "Amount"), (60, 195, "Toner cartridges"),
        (300, 195, "2"), (500, 195, "1,050.00"), (60, 210, line), (300, 210, "1"), (500, 210, "-50.00"),
    ]  # fmt: skip
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note and not _sign(capture)


@pytest.mark.parametrize("words", [
    "Supplier credit terms: net 30", "Refund policy: 30 days", "No refund", "Refund:", "Credit application",
])  # fmt: skip
def test_words_of_credit_and_refund_on_an_invoice_are_no_title(words, tmp_path):
    """B-3900's titles are whole lines: a policy, a condition or a field's label near the top raises nothing."""
    capture = analyze(_pdf(tmp_path, [*_ACME, (400, 60, "INVOICE"), (60, 150, words)]), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note and not _sign(capture)


def test_credit_words_on_an_invoice_say_nothing_of_its_sign(tmp_path):
    """ "Credit card payments accepted", "Net 30 on approved credit" and a "Less credit memo" line keep an invoice an
    invoice, and say nothing."""
    cells = [*_ACME, (60, 105, "Credit card payments accepted"), (60, 150, "Terms: Net 30 on approved credit")]
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note and not _sign(capture)


def _written(cells: list[tuple[float, float, str]], *top: str) -> list[str]:
    """What the page reader writes of a page of ``cells``, ``top`` first: a line each, the line table as a table."""
    table = "<table>" + "".join("<tr>" + "".join(f"<td>{t}</td>" for _, y, t in cells if y == row) + "</tr>"
                                for row in (200, 215)) + "</table>"  # fmt: skip
    head = [t for _, y, t in cells if y < 200]
    return ["\n\n".join([*top, *head, table, *(t for _, y, t in cells if y > 215)])]


def test_a_credit_title_only_the_page_reader_reads_sends_the_sign_to_a_person(tmp_path):
    """A credit whose title is drawn as a picture (or lost by OCR) reads as an invoice to pay. The page reader's
    transcription holds the title: the sign goes to a person with the reason, and no amount is turned round on it
    (B-3905)."""
    untitled = [c for c in _titled("") if c[2]]
    pdf = _pdf(tmp_path, untitled)
    assert not _sign(analyze(pdf, ocr=False, today=TODAY))
    for title in ("CREDIT NOTE", "NOTE DE CRÉDIT", "Credit Memo No: CR-2045"):
        capture = analyze(pdf, ocr=False, today=TODAY, page_text=_written(untitled, title))
        (said,) = _sign(capture)
        assert title in said and "page reader" in said and not capture.credit_note
    for titles in (["INVOICE"], []):  # an invoice's title, or none: nothing to confirm
        assert not _sign(analyze(pdf, ocr=False, today=TODAY, page_text=_written(untitled, *titles)))


@pytest.mark.parametrize("words", ["Please apply this credit note to your account.", "Keep our CREDIT NOTE on file",
                                   "A credit note cannot be paid out in cash"])  # fmt: skip
def test_a_credits_picture_title_is_told_though_a_sentence_speaks_of_a_credit_note(words, tmp_path):
    """A credit whose title is a picture often says "credit note" in a sentence lower down. Those words are not the
    title: the one only the page reader reads still sends the sign to a person (B-3923)."""
    cells = [*(c for c in _titled("") if c[2]), (60, 700, words)]
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY, page_text=_written(cells, "CREDIT NOTE"))
    (said,) = _sign(capture)
    assert "CREDIT NOTE" in said and not capture.credit_note
    assert not _sign(analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY, page_text=_written(cells)))


def test_a_credit_the_page_reader_titles_an_invoice_sends_the_sign_to_a_person(tmp_path):
    """The other way: read as a credit by the page's words, its amounts negative, titled INVOICE by the page reader. A
    transcription titled a credit too, or with no title, leaves the credit as it was."""
    cells = _titled("CREDIT NOTE")
    pdf, body = _pdf(tmp_path, cells), [c for c in cells if c[2] != "CREDIT NOTE"]
    capture = analyze(pdf, ocr=False, today=TODAY, page_text=_written(body, "INVOICE"))
    (said,) = _sign(capture)
    assert "INVOICE" in said and capture.credit_note and _totals(capture) == (-310.0, -15.5, -325.5)
    for titles in (["CREDIT NOTE"], ["CREDIT NOTE", "INVOICE"], []):
        assert not _sign(analyze(pdf, ocr=False, today=TODAY, page_text=_written(body, *titles)))


def test_credit_words_the_page_prints_are_judged_where_they_are_printed(tmp_path):
    """An invoice's form with "Credit memo no.:" left "N/A", or a way to pay "CREDIT": a transcription writes them on
    lines of their own, but the page's words hold them already, so they say nothing new of the sign."""
    base = [(x, y, "INVOICE" if t == "CREDIT MEMO" else t) for x, y, t in _credit_memo("CREDIT MEMO", "Total Due",
            _RETURNED) if not t.startswith(("Credit Memo No", "Original"))]  # fmt: skip
    for extra in ([(380, 145, "Credit memo no.:"), (470, 145, "N/A")],
                  [(60, 145, "CASH"), (120, 145, "CHEQUE"), (200, 145, "CREDIT")]):  # fmt: skip
        cells = sorted([*base, *extra], key=lambda c: (c[1], c[0]))
        capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY, page_text=_written(cells))
        assert not _sign(capture) and _totals(capture) == (310.0, 15.5, 325.5)


@pytest.mark.parametrize("title", ["CREDIT MEMO", "CREDIT NOTE"])
@pytest.mark.parametrize("label", ["Invoice #:", "Invoice:", "Invoice #"])
def test_a_credit_naming_the_invoice_it_credits_stays_a_credit(title, label, tmp_path):
    """A credit memo printed without signs names the invoice it credits in a field of its own ("Invoice #:" with the
    number in the cell beside it): that label is no invoice's title, so the page is not titled both, and its amounts
    stay negative with nothing to confirm (B-3677)."""
    cells = [(x, y, t) for x, y, t in _credit_memo(title, "Total", _RETURNED) if not t.startswith("Original")]
    capture = analyze(_pdf(tmp_path, [*cells, (380, 130, label), (470, 130, "LK-0998")]), ocr=False, today=TODAY)
    assert _totals(capture) == (-310.0, -15.5, -325.5) and capture.credit_note
    assert not _sign(capture)


@pytest.mark.parametrize("words", ["Refer to credit memo", "Request a credit memo", "Previous credit memo",
                                   "Against credit note"])  # fmt: skip
def test_words_ending_in_credit_memo_on_an_invoice_do_not_turn_its_sign(words, tmp_path):
    """A line at the top of an invoice that ends in "credit memo" but is no title ("Refer to credit memo") is one clue
    alone: the invoice's amounts stay as printed (B-3677)."""
    capture = analyze(_pdf(tmp_path, [*_ACME, (60, 150, words)]), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note


@pytest.mark.parametrize("cells", [[(60, 150, "Payment method:"), (200, 150, "Credit")],
                                   [(60, 150, "Terms:"), (60, 165, "CREDIT")]])  # fmt: skip
def test_credit_as_the_value_of_a_field_says_nothing_of_the_sign(cells, tmp_path):
    """ "Credit" printed as a field's value ("Payment method: Credit", "Terms:" over "CREDIT") is no title: no
    SIGN_TO_CONFIRM on every invoice of a supplier paid on credit (B-3677)."""
    capture = analyze(_pdf(tmp_path, [*_ACME, *cells]), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note and not _sign(capture)


@pytest.mark.parametrize("headings", [("Invoice", "Date", "Customer PO"), ("Invoice", "Invoice Date", "Amount")])
def test_a_credit_whose_reference_table_has_an_invoice_column_stays_a_credit(headings, tmp_path):
    """A credit memo printed without signs that lists the invoice it credits in a small table at its top, its first
    column headed "Invoice" beside "Date" and "Customer PO": that heading is no invoice's title, so the page is not
    titled both, and its amounts stay negative with nothing to confirm (B-3682)."""
    cells = [(x, y, t) for x, y, t in _credit_memo("CREDIT MEMO", "Total", _RETURNED) if not t.startswith("Original")]
    table = [(60, 150, headings[0]), (160, 150, headings[1]), (260, 150, headings[2]),
             (60, 163, "AC-0998"), (160, 163, "2026-09-01"), (260, 163, "PO-4471")]  # fmt: skip
    capture = analyze(_pdf(tmp_path, [*cells, *table]), ocr=False, today=TODAY)
    assert _totals(capture) == (-310.0, -15.5, -325.5) and capture.credit_note
    assert not _sign(capture)


@pytest.mark.parametrize("cells", [
    [(380, 145, "Invoice"), (445, 145, "QV-3310")],
    [(60, 150, "Invoice"), (60, 163, "QV-3310")],
    [(60, 150, "Invoice"), (160, 150, "Inv. Date"), (260, 150, "Reason"),
     (60, 163, "QV-3310"), (160, 163, "2026-08-27"), (260, 163, "Wrong size")],
    [(60, 150, "Invoice"), (160, 150, "Customer No."), (60, 163, "QV-3310"), (160, 163, "K-204")],
    [(60, 150, "Invoice"), (160, 150, "Customer No.")],
    [(60, 150, "Invoice"), (160, 150, "Reason"), (60, 163, "QV-3310"), (160, 163, "Damaged")],
    [(60, 150, "Sales Invoice"), (160, 150, "Reason")],
])  # fmt: skip
def test_a_credit_naming_its_invoice_in_a_cell_or_column_stays_a_credit(cells, tmp_path):
    """A credit memo printed without signs, under its own title and number, that names the invoice it credits: in the
    cell beside "Invoice", under "Invoice" in one box, or in a small table headed "Invoice | Reason", "Invoice |
    Customer No.", "Sales Invoice | Reason". "Invoice" there has its number beside or under it, or a column's heading
    beside it: no invoice's title, so the page is not titled both, and its amounts stay negative with nothing to
    confirm (B-3689)."""
    memo = [(x, y, t) for x, y, t in _credit_memo("CREDIT MEMO", "Total", _RETURNED) if not t.startswith("Original")]
    capture = analyze(_pdf(tmp_path, [*memo, *cells]), ocr=False, today=TODAY)
    assert _totals(capture) == (-310.0, -15.5, -325.5) and capture.credit_note
    assert not _sign(capture)


def test_an_invoice_title_over_its_number_field_is_still_a_title(tmp_path):
    """An INVOICE title beside the company's name on its row, with "Invoice No: ..." just under it, is still the
    page's title: with a credit memo's number on the page too, it is read as printed for a person (B-3663, B-3689)."""
    base = [(x, y, "INVOICE" if t == "CREDIT MEMO" else t) for x, y, t in _credit_memo("CREDIT MEMO", "Total Due",
            _RETURNED) if not t.startswith(("Credit Memo No", "Original", "Date"))]  # fmt: skip
    cells = [*base, (400, 74, "Invoice No: AC-1162"), (380, 115, "Credit Memo No: CM-4410")]
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert _totals(capture) == (310.0, 15.5, 325.5) and not capture.credit_note
    (said,) = _sign(capture)
    assert "both an invoice and a credit" in said


@pytest.mark.parametrize("beside", ["2026-11-12", "11/12/2026", "1/2", "Nov-12-2026"])
def test_an_invoice_title_with_a_date_or_page_beside_it_is_still_a_title(beside, tmp_path):
    """An INVOICE title with the date or the page ("1/2") printed beside it on its row is still the page's title: a
    date or a page is no document's number, so with a credit memo's number on the page too it is read as printed for
    a person, never turned negative on that one clue (B-3663, B-3700)."""
    base = [(x, y, "INVOICE" if t == "CREDIT MEMO" else t) for x, y, t in _credit_memo("CREDIT MEMO", "Total Due",
            _RETURNED) if not t.startswith(("Credit Memo No", "Original"))]  # fmt: skip
    cells = [*base, (470, 60, beside), (380, 145, "Credit Memo No: CM-5127")]
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert _totals(capture) == (310.0, 15.5, 325.5) and not capture.credit_note
    (said,) = _sign(capture)
    assert "both an invoice and a credit" in said


@pytest.mark.parametrize("ways", [("CASH", "CHEQUE", "CREDIT"), ("CASH", "CHARGE", "CREDIT", "ON ACCOUNT")])
def test_credit_as_a_way_to_pay_on_an_invoice_form_says_nothing_of_the_sign(ways, tmp_path):
    """ "CREDIT" printed as one of the ways to pay on an invoice's form, beside "CASH" and "CHEQUE" on its row, is no
    title: no SIGN_TO_CONFIRM on every invoice of a supplier whose form prints it (B-3682)."""
    cells = [*_ACME, *((60 + 80 * i, 150, w) for i, w in enumerate(ways))]
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note and not _sign(capture)


@pytest.mark.parametrize("heading", ["Credit", "CREDIT"])
def test_a_credit_column_of_an_invoices_line_table_says_nothing_of_the_sign(heading, tmp_path):
    """An invoice's line table headed "Description | Qty | Credit | Amount" near the top of the page: "Credit" is a
    column's heading beside the others on its row, no title, so no SIGN_TO_CONFIRM on every invoice of that supplier
    (B-3686)."""
    cells = [*_ACME, (420, 250, heading)]
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note and not _sign(capture)
    # A field's label beside a title ("Date:") is no column's heading: the credit-like title is still for a person.
    capture = analyze(_pdf(tmp_path, [*_titled("CREDIT ADJUSTMENT"), (545, 60, "Date:")], "dated.pdf"), ocr=False,
                      today=TODAY)  # fmt: skip
    assert _totals(capture) == (310.0, 15.5, 325.5) and _sign(capture)


@pytest.mark.parametrize("titled", [True, False])
@pytest.mark.parametrize("headings", [
    ("Item", "Unit Price", "Credit", "Total"),
    ("Item #", "Price", "Credit", "Extended"), ("Part", "Credit", "Net"),
])  # fmt: skip
def test_a_credit_column_among_any_headings_says_nothing_of_the_sign(headings, titled, tmp_path):
    """An invoice's line table near the top of its page headed "Item | Unit Price | Credit | Total" or "Part | Credit
    | Net": "Credit" on a row of other cells is a table's heading whatever the others are called, no title, so no
    SIGN_TO_CONFIRM on every invoice of that supplier, with or without an INVOICE title (B-3686, B-3690)."""
    cells = [c for c in _ACME if c[1] != 250] + [(60 + 110 * i, 250, h) for i, h in enumerate(headings)]
    cells += [(400, 60, "INVOICE")] if titled else []
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note and not _sign(capture)


def test_credit_beside_its_label_without_a_colon_says_nothing_of_the_sign(tmp_path):
    """ "Paid by | Credit" on a TAX INVOICE: "Credit" is the value of the field labelled just left of it, though its
    label has no ":", no title (B-3677, B-3690)."""
    cells = [*_ACME, (400, 60, "TAX INVOICE"), (60, 150, "Paid by"), (125, 150, "Credit")]
    capture = analyze(_pdf(tmp_path, cells), ocr=False, today=TODAY)
    assert capture.fields["grand_total"].value == 1050.0 and not capture.credit_note and not _sign(capture)
    # A credit-like title with the company's name far left of it on its row is still for a person (B-3663).
    capture = analyze(_pdf(tmp_path, _titled("CREDIT ADJUSTMENT"), "adjusted.pdf"), ocr=False, today=TODAY)
    assert _totals(capture) == (310.0, 15.5, 325.5) and _sign(capture)


def test_a_canadian_supplier_billing_in_usd_keeps_03_04_ambiguous(tmp_path):
    """A Toronto supplier billing in US dollars may well print 03/04/2026 day first: the currency alone does
    not make it March 4 (that is for a supplier with a US address), so it is settled like any other 03/04."""
    lines = [(60, 60, "Maple Tech Ltd."), (60, 75, "12 Main St, Toronto, ON M5V 1A1"),
             (380, 100, "Invoice No: MT-1001"), (380, 115, "Invoice Date: 03/04/2026"), (380, 500, "Subtotal"),
             (500, 500, "1,000.00"), (380, 530, "Total USD"), (500, 530, "1,000.00")]  # fmt: skip
    capture = analyze(_pdf(tmp_path, lines), ocr=False, today=dt.date(2026, 4, 9))
    fr = capture.fields["invoice_date"]
    assert fr.value == "2026-04-03" and fr.status != VERIFIED  # received on April 9: April 3, not March 4
    us = [(x, y, t.replace("12 Main St, Toronto, ON M5V 1A1", "500 Pine St, Seattle, WA 98101")) for x, y, t in lines]
    assert analyze(_pdf(tmp_path, us, "us.pdf"), ocr=False, today=dt.date(2026, 4, 9)).fields["invoice_date"].value \
        == "2026-03-04"  # fmt: skip


def test_a_template_does_not_read_the_gst_registration_number_as_the_gst(tmp_path):
    """The template learned "GST" beside the GST amount. On a two-page invoice from the same supplier, the
    first page has no GST row, only "GST Reg. No. 123456782 RT0001": that number is not a GST of $123 million."""
    from ap_coder.capture.supplier import apply_template

    layout = build_layout(_pdf(tmp_path, _ACME), ocr=False)
    template = None
    for _ in range(3):
        template = learn(template, layout, confirmed_values(_ACME_TRUTH))
    head = [line for line in _ACME if line[1] < 300]
    tail = [(380, 500, "Subtotal"), (500, 500, "1,000.00"), (380, 515, "GST 5%"), (500, 515, "50.00"),
            (380, 530, "Total Due CAD"), (500, 530, "1,050.00")]  # fmt: skip
    import pymupdf

    doc = pymupdf.open()
    for lines in (head, tail):
        page = doc.new_page(width=612, height=792)
        for x, y, text in lines:
            page.insert_text((x, y), text, fontsize=10)
    doc.save(tmp_path / "two.pdf")
    read = apply_template(template, build_layout(tmp_path / "two.pdf", ocr=False))
    assert all(abs(r.value) < 1_000_000 for r in read.get("gst_amount", [])), read.get("gst_amount")


_MAPLE = [(50, 60, "Maple Supply Inc."), (50, 75, "100 King St W, Toronto, ON M5H 1A1"),
          (380, 60, "Invoice No.: INV-1001"), (380, 75, "Invoice Date: 2026-04-03")]  # fmt: skip


def test_a_spaced_dash_or_a_run_of_dashes_before_an_amount_is_a_separator():
    """A total printed "Total - $113.00" is 113.00, not a credit: a minus sign touches its number or its currency
    sign. Credits printed with a sign, parentheses, a trailing minus or CR stay credits."""
    from ap_coder.capture.normalize import find_amounts, parse_amount

    for text in ("Total - $113.00", "Total – 113.00", "Invoice Total: -- 113.00", "Total ---------- 113.00"):
        assert [v for v, _, _ in find_amounts(text)] == [113.0], text
    assert parse_amount("Amount Due – $1,234.56") == 1234.56
    for text in ("-113.00", "-$113.00", "$-113.00", "(113.00)", "113.00-", "113.00 CR", "Total: -113.00"):
        assert parse_amount(text) == -113.0, text


def test_totals_printed_after_a_spaced_dash_are_positive(tmp_path):
    lines = _MAPLE + [(50, 230, "Description"), (300, 230, "Qty"), (500, 230, "Amount"), (50, 250, "Widgets"),
                      (300, 250, "10"), (500, 250, "100.00"), (380, 320, "Subtotal - $100.00"),
                      (380, 335, "HST 13% - $13.00"), (380, 350, "Total - $113.00")]  # fmt: skip
    capture = analyze(_pdf(tmp_path, lines), ocr=False, today=TODAY)
    assert capture.fields["subtotal"].value == 100.0
    assert capture.fields["hst_amount"].value == 13.0
    assert capture.fields["grand_total"].value == 113.0


def _credit_note(title: str, label: str) -> list[tuple[float, float, str]]:
    return [(50, 60, "Imprimerie Beauce Inc."), (50, 75, "195 boul. des Laurentides, Levis (QC) G2Y 6K1"),
            (380, 50, title), (50, 180, "Date"), (250, 180, label), (50, 195, "2026-04-02"), (250, 195, "FA2627383"),
            (50, 230, "Description"), (500, 230, "Montant"), (50, 250, "Cable Cat6"), (500, 250, "-100,00"),
            (380, 320, "Sous-total"), (500, 320, "-100,00"), (380, 335, "TPS 5 %"), (500, 335, "-5,00"),
            (380, 350, "Total"), (500, 350, "-105,00")]  # fmt: skip


def test_a_credit_note_is_numbered_by_its_title_not_by_the_invoice_it_credits(tmp_path):
    """A title "Note de crédit 051527-CR" over "Facture originale n° FA2627383": the credit note's own number is
    its title's, and the original invoice's number is no candidate for it (also in English)."""
    cases = [("Note de crédit 051527-CR", "Facture originale n°", "051527-CR"),
             ("Note de crédit 051527-CR", "Facture d'origine", "051527-CR"),
             ("CREDIT NOTE CN-0042", "Original Invoice No.", "CN-0042"),
             ("CREDIT NOTE CN-0042", "Applies to Invoice #", "CN-0042"),
             ("CREDIT NOTE CN-0042", "Ref. Invoice #", "CN-0042")]  # fmt: skip
    for i, (title, label, number) in enumerate(cases):
        capture = analyze(_pdf(tmp_path, _credit_note(title, label), f"cn{i}.pdf"), ocr=False, today=TODAY)
        fr = capture.fields["invoice_number"]
        assert fr.value == number, (title, label, fr.value)
        assert not any("FA2627383" in f"{k} {v}" for k, v in fr.sources.items()), fr.sources


def test_the_currency_the_amounts_are_in_wins_over_one_named_in_a_note():
    """A note "All amounts in USD. Exchange rate 1 USD = 1.37 CAD": US dollars. Several codes and nothing to tell
    which is the invoice's: a code is given, but not as sure (the reviewer checks it)."""
    from ap_coder.capture.normalize import currency_evidence

    assert currency_evidence("Total 113.00\nAll amounts in USD. Exchange rate 1 USD = 1.37 CAD") == ("USD", 0.8)
    assert currency_evidence("Total Due USD 1,050.00\nUS customers pay in USD; others in CAD")[0] == "USD"
    assert currency_evidence("Total 1,050.00 CAD") == ("CAD", 0.8)
    assert currency_evidence("We accept CAD and USD")[1] < 0.8


def test_a_usd_invoice_that_mentions_cad_reads_usd(tmp_path):
    lines = _MAPLE + [(380, 320, "Subtotal"), (500, 320, "100.00"), (380, 350, "Total"), (500, 350, "100.00"),
                      (50, 400, "All amounts in USD. Exchange rate 1 USD = 1.37 CAD")]  # fmt: skip
    assert analyze(_pdf(tmp_path, lines), ocr=False, today=TODAY).fields["currency"].value == "USD"
    several = _MAPLE + [(380, 350, "Total"), (500, 350, "100.00"), (50, 400, "We accept CAD and USD")]
    fr = analyze(_pdf(tmp_path, several, "several.pdf"), ocr=False, today=TODAY).fields["currency"]
    assert fr.status == "check"


def test_an_ambiguous_date_the_coding_agrees_with_is_not_verified(tmp_path):
    """03/04/2026 with nothing on the page to settle it: the AI's coding choosing the same order (or the day
    the invoice arrived choosing it) does not make it verified."""
    lines = [(50, 60, "Maple Supply Inc."), (50, 75, "100 King St W, Toronto, ON M5H 1A1"),
             (380, 60, "Invoice No.: INV-1001"), (380, 75, "Invoice Date: 03/04/2026"),
             (380, 320, "Subtotal"), (500, 320, "100.00"), (380, 335, "HST 13%"), (500, 335, "13.00"),
             (380, 350, "Total"), (500, 350, "113.00")]  # fmt: skip
    pdf = _pdf(tmp_path, lines)
    ai = {"invoice_date": "2026-04-03", "invoice_number": "INV-1001", "subtotal": 100.0, "grand_total": 113.0}
    for today in (None, dt.date(2026, 4, 20)):
        fr = analyze(pdf, ocr=False, ai_values=ai, today=today).fields["invoice_date"]
        assert fr.value == "2026-04-03" and fr.status != VERIFIED, (today, fr.status, fr.confidence)
    # Settled on the page (a due date printed 25/04/2026: day first), the agreement verifies it as before.
    settled = [*lines, (380, 90, "Due Date: 25/04/2026")]
    ai["due_date"] = "2026-04-25"
    fr = analyze(_pdf(tmp_path, settled, "settled.pdf"), ocr=False, ai_values=ai, today=None).fields["invoice_date"]
    assert fr.value == "2026-04-03" and fr.status == VERIFIED


def _table(rows: list[tuple[float, float, str]], heads=((280, "Qty"), (380, "Unit Price"))):
    head = [(50, 230, "Description"), *((x, 230, t) for x, t in heads), (500, 230, "Amount")]
    return _MAPLE + head + rows


def test_unit_prices_to_three_decimals_are_not_thousands(tmp_path):
    """Diesel 1,000 L at 1.459 = 1,459.00 and fasteners 200 at 0.125 = 25.00: "0.125" is never 125, and
    "1.459" reads as the price that makes the line's amount."""
    from ap_coder.capture.normalize import parse_amount

    assert parse_amount("0.125") == 0.125 and parse_amount("0,125") == 0.125
    rows = [(50, 250, "Diesel (L)"), (280, 250, "1,000"), (380, 250, "1.459"), (500, 250, "1,459.00"),
            (50, 265, "Fasteners"), (280, 265, "200"), (380, 265, "0.125"), (500, 265, "25.00"),
            (380, 320, "Subtotal"), (500, 320, "1,484.00"), (380, 350, "Total"), (500, 350, "1,484.00")]  # fmt: skip
    capture = analyze(_pdf(tmp_path, _table(rows)), ocr=False, today=TODAY)
    got = [(li.quantity, li.unit_price, li.amount) for li in capture.line_items]
    assert got == [(1000.0, 1.459, 1459.0), (200.0, 0.125, 25.0)], got


def test_space_thousands_with_a_decimal_point_are_one_amount(tmp_path):
    """A space between the thousands and a decimal point ("1 050.00") is one amount on a totals line and as a single
    value: a text PDF's "Subtotal 1 000.00 / GST 50.00 / Total Due 1 050.00" is not read 0 + 50 = 50."""
    from ap_coder.capture import read_fields
    from ap_coder.capture.normalize import find_amounts, parse_amount

    singles = {"1 234.56": 1234.56, "$1 234.56": 1234.56, "CAD 1 234.56": 1234.56, "1 234": 1234.0,
               "1 234.56 $": 1234.56, "12 345.67": 12345.67, "1 234 567.89": 1234567.89}  # fmt: skip
    for text, value in singles.items():
        assert parse_amount(text) == value, text
    assert [v for v, _, _ in find_amounts("Total Due 1 050.00")] == [1050.0]
    assert [v for v, _, _ in find_amounts("Subtotal 1 100.00 GST 55.00")] == [1100.0, 55.0]  # a label: never split
    assert [v for v, _, _ in find_amounts("Total 1 234")] == [1234.0]
    assert [v for v, _, _ in find_amounts("1 050.00")] == [1050.0]  # nothing on the line it adds up to
    spans = [(a, b) for _, a, b in find_amounts("Bolts 3 250.00 750.00")]
    assert [("Bolts 3 250.00 750.00")[a:b].strip() for a, b in spans] == ["3", "250.00", "750.00"]
    lines = [(60, 60, "Acme Supply Ltd."), (380, 500, "Subtotal"), (500, 500, "1 000.00"), (380, 515, "GST 5%"),
             (500, 515, "50.00"), (380, 530, "Total Due"), (500, 530, "1 050.00")]  # fmt: skip
    fields = read_fields(build_layout(_pdf(tmp_path, lines), ocr=False))
    got = {f: (c[0].value if c else None) for f, c in fields.items()}
    assert (got["subtotal"], got["gst_amount"], got["grand_total"]) == (1000.0, 50.0, 1050.0)


def test_a_quantity_beside_its_price_is_not_one_spaced_thousand(tmp_path):
    """A row's "10 100.00" (quantity 10 set close to its price 100.00) is not 10,100; "1 234,56" and "1 234 567" are
    still French thousands, and a French "3 250,00" quantity and price is told apart by the line's amount."""
    from ap_coder.capture.normalize import find_amounts, parse_amount

    assert [v for v, _, _ in find_amounts("Widgets 10 100.00 1,000.00")] == [10.0, 100.0, 1000.0]
    assert [v for v, _, _ in find_amounts("Bolts 3 250.00 750.00")] == [3.0, 250.0, 750.0]
    assert [v for v, _, _ in find_amounts("10 100")] == [10.0, 100.0]  # whole numbers: a quantity and a price
    assert parse_amount("1 234,56 $") == 1234.56 and parse_amount("1 234 567") == 1234567.0
    rows = [(50, 250, "Widgets"), (330, 250, "10"), (345, 250, "100.00"), (500, 250, "1,000.00"),
            (380, 320, "Subtotal"), (500, 320, "1,000.00"), (380, 350, "Total"), (500, 350, "1,000.00")]  # fmt: skip
    capture = analyze(_pdf(tmp_path, _table(rows, ((330, "Qty"), (420, "Unit Price")))), ocr=False, today=TODAY)
    assert [(li.quantity, li.unit_price, li.amount) for li in capture.line_items] == [(10.0, 100.0, 1000.0)]
    fr_rows = [(50, 250, "Boulons"), (330, 250, "3"), (343, 250, "250,00"), (500, 250, "750,00"),
               (380, 320, "Sous-total"), (500, 320, "750,00"), (380, 350, "Total"), (500, 350, "750,00")]  # fmt: skip
    heads = ((330, "Qté"), (420, "Prix unitaire"))
    capture = analyze(_pdf(tmp_path, _table(fr_rows, heads), "fr.pdf"), ocr=False, today=TODAY)
    assert [(li.quantity, li.unit_price, li.amount) for li in capture.line_items] == [(3.0, 250.0, 750.0)]


def test_column_headings_set_close_together_keep_their_own_columns(tmp_path):
    """Headings "Qty" and "Unit Price" 13 points apart read as one segment: each heading still has its own column, so
    the quantity is read under "Qty" (10), not the unit price (100.00)."""
    rows = [(50, 250, "Widgets"), (330, 250, "10"), (360, 250, "100.00"), (500, 250, "1,000.00"),
            (50, 265, "Bolts"), (330, 265, "3"), (360, 265, "250.00"), (500, 265, "750.00"),
            (380, 320, "Subtotal"), (500, 320, "1,750.00"), (380, 350, "Total"), (500, 350, "1,750.00")]  # fmt: skip
    capture = analyze(_pdf(tmp_path, _table(rows, ((330, "Qty"), (360, "Unit Price")))), ocr=False, today=TODAY)
    got = [(li.quantity, li.unit_price, li.amount) for li in capture.line_items]
    assert got == [(10.0, 100.0, 1000.0), (3.0, 250.0, 750.0)], got


# --- Read from a page reader's transcription, as on a digital PDF (the same text as the page reader's) -------------

SAMPLES = Path(__file__).resolve().parents[2] / "samples"


def _read(text: str):
    """``text`` read as one page, by the rules and by the page reader (the same text, as on a digital PDF)."""
    from ap_coder.capture.transcript import layout_from_transcript

    return analyze(Path("x.md"), layout=layout_from_transcript([text]), tables=False, second_read=False,
                   today=dt.date(2026, 10, 16), page_text=[text])  # fmt: skip


_AVOIR = """Agence Créative Mont-Royal inc.
4200 boul. Saint-Laurent, bureau 600, Montréal (QC) H2W 2R2
No TPS : 812345676 RT0001    No TVQ : 1218765432 TQ0001

# {title}

Facture no : AV-2026-0042
Date de facturation : 28 septembre 2026

Facturer à : Fabrikam Canada Ltée, Service du marketing
1000 rue De La Gauchetière O., bureau 2400, Montréal (QC) H3B 4W5

<table>
<tr><th>#</th><th>Description</th><th>Qté</th><th>Prix unitaire</th><th>Montant</th></tr>
<tr><td>1</td><td>Crédit - conception graphique non livrée</td><td>1</td><td>2 100,00</td><td>2 100,00</td></tr>
</table>

<table>
<tr><td>Sous-total</td><td>2 100,00 $</td></tr>
<tr><td>TPS 5 %</td><td>105,00 $</td></tr>
<tr><td>TVQ 9,975 %</td><td>209,48 $</td></tr>
<tr><td>Total à créditer</td><td>2 414,48 $</td></tr>
</table>
"""


def test_a_french_avoir_printed_positive_is_a_credit_and_needs_a_person():
    """A French credit note titled "AVOIR" (or "Facture d'avoir", "Credit Invoice") printed with positive amounts is
    a credit, as a "CREDIT NOTE" is: read as printed, it was approved without a person as an invoice to pay."""
    for title in ("AVOIR", "FACTURE D'AVOIR", "CREDIT INVOICE"):
        capture = _read(_AVOIR.format(title=title))
        got = {f: capture.fields[f].value for f in ("subtotal", "gst_amount", "qst_amount", "grand_total")}
        assert got == {"subtotal": -2100.0, "gst_amount": -105.0, "qst_amount": -209.48, "grand_total": -2414.48}, title
        assert capture.credit_note, title
        assert should_auto_approve(AUTONOMOUS, capture, True, []) == (False, "always a person: it is a credit note")
    assert not _read(_AVOIR.format(title="FACTURE")).credit_note


def test_canadian_dollars_stated_in_words_win_over_a_code_in_a_payment_note():
    """ "All prices in Canadian dollars" settles the currency; "Payments in USD accepted" (or a USD wire account)
    says how the supplier may be paid, not what it bills in. Read as USD, the invoice was approved without a person."""
    from ap_coder.capture.normalize import currency_evidence

    note = "All prices in Canadian dollars. Payments in USD accepted at the bank's posted rate."
    assert currency_evidence(f"Total $1,000.00\n{note}")[0] == "CAD"
    assert currency_evidence("Total $1,000.00\nMontants en dollars canadiens.")[0] == "CAD"
    assert currency_evidence("Total $1,000.00\nAll amounts in US dollars")[0] == "USD"
    assert currency_evidence("Total $1,000.00\nUSD cheques accepted at par")[1] < 0.8  # a guess, not verified
    assert currency_evidence("Total $1,000.00\nWire to: Bank of Nova Scotia, USD account 4455")[1] < 0.8
    text = (
        (SAMPLES / "harbourview_NS_HST_HPS-2026-0347.md")
        .read_text(encoding="utf-8")
        .replace("Total Due (CAD)", "Total Due")
    )
    capture = _read(text.replace("Payable on receipt.", f"Payable on receipt.\n{note}"))
    assert capture.fields["currency"].value == "CAD"


def test_a_currency_in_words_in_a_payment_note_is_not_a_statement():
    """ "Payments in US dollars accepted" says how the supplier may be paid, as "Payments in USD accepted" does: the
    code printed on the total ("CAD 1,050.00") decides. Read as a statement, a Canadian invoice was read as USD."""
    from ap_coder.capture.normalize import currency_evidence

    for note in ("Payments in US dollars accepted.", "Paiements en dollars américains acceptés.",
                 "We accept payment in U.S. dollars", "Remit in Canadian dollars or US dollars"):  # fmt: skip
        assert currency_evidence(f"Total Due CAD 1,050.00\n{note}") == ("CAD", 0.8), note
    assert currency_evidence("Total Due $1,050.00\nAll amounts in US dollars. Remit to Box 12.") == ("USD", 0.8)


def test_a_registration_number_read_only_in_the_bill_to_block_is_not_verified():
    """The customer's GST/HST number printed in the "Client:" block, and no number of the supplier's: a valid check
    digit shows the number is well formed, not whose it is. Verified, input tax credits were claimed on it."""
    text = (SAMPLES / "harbourview_NS_HST_HPS-2026-0347.md").read_text(encoding="utf-8")
    text = text.replace("HST Registration No. 356201848 RT0001\n", "")
    capture = _read(text.replace("Attn: Controller\n", "Attn: Controller\nGST/HST No. 123456782 RT0001\n"))
    gst = capture.fields["gst_hst_registration_number"]
    assert gst.status != VERIFIED and any("bill-to" in r for r in gst.reasons), (gst.status, gst.reasons)
    assert not should_auto_approve(AUTONOMOUS, capture, True, [])[0]
    # The supplier's own number at the top is still verified.
    assert _read((SAMPLES / "harbourview_NS_HST_HPS-2026-0347.md").read_text(encoding="utf-8")).fields[
        "gst_hst_registration_number"].status == VERIFIED  # fmt: skip


def test_a_french_quantity_in_one_space_group_is_read_whole():
    """ "2 500" exemplaires at 0,84 make 2 100,00: the quantity is 2500, not 2 (and "6 000" mots at 0,22 are 6000).
    The amounts were right, so nothing failed, and the offline coder posted quantities 2 and 6."""
    from ap_coder.capture.reader import read_line_items
    from ap_coder.capture.tables import _qty_and_price
    from ap_coder.capture.transcript import layout_from_transcript

    text = (SAMPLES / "montroyal_QC_TPS_TVQ_ACMR-2026-1187.md").read_text(encoding="utf-8")
    page1 = text.split("<!-- PageBreak -->")[0]
    got = [(li.quantity, li.unit_price, li.amount) for li in read_line_items(layout_from_transcript([page1]))]
    assert got == [(24.0, 95.0, 2280.0), (2500.0, 0.84, 2100.0), (1.0, 3500.0, 3500.0), (6000.0, 0.22, 1320.0)], got
    assert _qty_and_price("2 500", "0,84", 2100.0) == (2500.0, 0.84)
    assert _qty_and_price("10", "100,00", 1000.0) == (10.0, 100.0)


_POSITIVE_CREDIT_NOTE = """Northwind IT Solutions Inc.
200 Bay Street, Suite 1500, Toronto, ON M5J 2J2
GST/HST Reg. No: 123456782 RT0001

# CREDIT NOTE

Credit Note No: CN-2026-0047
Credit Date: September 28, 2026
Original Invoice: NW-2026-0912

<table>
<tr><th>#</th><th>Description</th><th>Qty</th><th>Unit Price</th><th>Amount</th></tr>
<tr><td>1</td><td>Return of one Dell Latitude 7450 laptop</td><td>1</td><td>1,450.00</td><td>1,450.00</td></tr>
<tr><td>2</td><td>Consulting hours not delivered</td><td>4</td><td>150.00</td><td>600.00</td></tr>
<tr><td>3</td><td>Restocking fee</td><td>1</td><td>-50.00</td><td>-50.00</td></tr>
</table>

<table>
<tr><td>Subtotal</td><td>$2,000.00</td></tr>
<tr><td>HST 13% (ON)</td><td>$260.00</td></tr>
<tr><td>Total Credit (CAD)</td><td>$2,260.00</td></tr>
</table>
"""


def test_a_credit_note_printed_positive_with_one_negative_adjustment_is_still_a_credit():
    """A CREDIT NOTE printed without signs but with a "Restocking fee -50.00" line: the fee's sign is the fee's, not
    the document's. The credit's own subtotal and total are printed positive, so the credit is read negative."""
    capture = _read(_POSITIVE_CREDIT_NOTE)
    got = {f: capture.fields[f].value for f in ("subtotal", "hst_amount", "grand_total")}
    assert got == {"subtotal": -2000.0, "hst_amount": -260.0, "grand_total": -2260.0}, got
    assert [li.amount for li in capture.line_items] == [-1450.0, -600.0, 50.0]  # the fee lowers the credit
    assert not [c["code"] for c in capture.checks if not c["ok"] and c["code"] in ("TOTALS_ADD_UP", "TAX_RATE")]


def test_a_zero_or_a_total_lookalike_does_not_vote_on_a_credit_notes_sign():
    """A CREDIT NOTE printed positive that also prints "Balance Due $0.00" (nothing left to pay) is still a credit:
    a zero has no sign, and a line that only looks like a total ("Previous Balance") is not the credit's own."""
    from ap_coder.capture.reader import credit_printed_positive
    from ap_coder.capture.transcript import layout_from_transcript

    total = "<tr><td>Total Credit (CAD)</td><td>$2,260.00</td></tr>"
    for extra in ("<tr><td>Balance Due</td><td>$0.00</td></tr>", "<tr><td>Amount Due</td><td>0.00</td></tr>",
                  "<tr><td>Previous Balance</td><td>-1,200.00</td></tr>"):  # fmt: skip
        text = _POSITIVE_CREDIT_NOTE.replace(total, total + "\n" + extra)
        assert credit_printed_positive(layout_from_transcript([text])), extra
        got = {f: _read(text).fields[f].value for f in ("subtotal", "hst_amount", "grand_total")}
        assert got == {"subtotal": -2000.0, "hst_amount": -260.0, "grand_total": -2260.0}, (extra, got)


def test_a_field_that_failed_a_check_does_not_show_its_measured_confidence():
    """A total that does not add up is marked down (x0.3); the calibration's measure of its evidence pattern, which
    does not record the failure, must not put it back up (it showed 0.918 beside "check failed")."""
    text = (
        (SAMPLES / "harbourview_NS_HST_HPS-2026-0347.md")
        .read_text(encoding="utf-8")
        .replace("$10,960.53", "$10,990.53")
    )
    total = _read(text).fields["grand_total"]
    assert total.status == "check" and any(r.startswith("check failed") for r in total.reasons)
    assert total.confidence <= 0.3, total.confidence


def test_a_price_to_four_decimals_with_four_digits_before_the_point_is_one_number():
    """ "1234.5678" is 1234.5678, not 1234.56 and a stray 78; "1.3023" stays a price to four decimals."""
    from ap_coder.capture.normalize import find_amounts, parse_amount

    assert parse_amount("1234.5678") == 1234.5678
    assert [v for v, _, _ in find_amounts("Fuel 1234.5678 L")] == [1234.5678]
    assert parse_amount("1.3023") == 1.3023 and parse_amount("1,234.56") == 1234.56


def test_a_grouped_amount_to_four_decimals_is_one_number():
    """ "12,345.6789", "1.234,5678" and "1 234.5678" are each one number, not a number to three decimals and a stray
    digit, or a 1 and a price; a quantity set close to a four-decimal price still splits when it is one."""
    from ap_coder.capture.normalize import find_amounts, parse_amount

    for text, value in (("12,345.6789", 12345.6789), ("1.234,5678", 1234.5678), ("1 234.5678", 1234.5678),
                        ("1'234.5678", 1234.5678), ("1,234,567.1234", 1234567.1234)):  # fmt: skip
        assert parse_amount(text) == value, text
        assert [v for v, _, _ in find_amounts(f"Fuel {text} L")] == [value], text
    assert [v for v, _, _ in find_amounts("Bolts 2 250.5000 501.00")] == [2, 250.5, 501.0]
    assert parse_amount("1,234.56") == 1234.56 and parse_amount("1.3023") == 1.3023


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("All prices are in US funds.", "USD"),
        ("Amounts shown in U.S. funds", "USD"),
        ("Payable in US funds", "USD"),
        ("All amounts in Canadian funds", "CAD"),
        ("Prices quoted in American funds", "USD"),
        ("Montants en fonds américains", "USD"),
        ("Prix en fonds canadiens", "CAD"),
    ],
)
def test_a_currency_said_as_funds_is_read(line, expected):
    """B-1517: "All prices are in US funds" (a common way to say it in Canada) was not read: a USD invoice was taken
    as CAD, with only an information note."""
    from ap_coder.capture.normalize import find_currency

    assert find_currency(f"Widget 100.00\n{line}\nTotal $113.00") == expected


def test_terms_that_differ_by_end_of_month_months_or_prox_are_other_terms():
    """B-1519: terms were compared by their digits alone: "Net 30" and "Net 30 EOM" (due 11 days apart), "Net 1" and
    "Net 1 month" were the same terms, so two readers that disagreed fused to Verified and AP's correction from one to
    the other was scored as no correction."""
    from ap_coder.capture.normalize import terms_key
    from ap_coder.capture.supplier import outcome_rows

    assert terms_key("Net 30") == terms_key("30 days") == terms_key("NET 30 jours") == "terms:30"  # as before
    assert terms_key("2% 10, Net 30") == terms_key("2/10 net 30")
    assert terms_key("Net 30") != terms_key("Net 30 EOM")
    assert terms_key("Net 1") != terms_key("Net 1 month")
    assert terms_key("Net 30") != terms_key("Net 10 prox")
    rows = outcome_rows({"payment_terms": "Net 30"}, {"payment_terms": "Net 30 EOM"})
    assert [r["correct"] for r in rows if r["field"] == "payment_terms"] == [False]


def test_a_total_in_another_currency_for_reference_never_makes_it_that_currency():
    """B-2630: "Total in USD: 98.21 (for reference only)" on an invoice otherwise in Canadian dollars (no code printed
    elsewhere) was read as US dollars, likely, from the code on that total's line. A total given for reference or
    information ("à titre indicatif") is not the invoice's: Canadian dollars, or not sure (the reviewer checks it)."""
    from ap_coder.capture.normalize import currency_evidence

    for note in ("Total in USD: 98.21 (for reference only)", "Total USD 98.21 - for information only",
                 "Total en USD : 98,21 $ (à titre indicatif)"):  # fmt: skip
        found = currency_evidence(f"Northwind Supply Ltd.\nSubtotal 125.00\nGST 6.25\nTotal 131.25\n{note}")
        assert found is None or found[0] == "CAD" or found[1] < 0.8, (note, found)
    assert currency_evidence("Total 131.25 CAD\nTotal in USD: 98.21 (for reference only)") == ("CAD", 0.8)


def _currency_to_confirm(tmp_path, total: str, *notes, coded: str = "USD", tax: bool = True) -> tuple:
    """(currency read, total read, what CURRENCY_TO_CONFIRM says of an invoice coded in ``coded``)."""
    from ap_coder.capture.bridge import review_issues

    amount = "1,130.00" if tax else "1,000.00"
    pdf = _pdf(tmp_path, [
        (50, 60, "Lakeshore Print Shop Inc."), (50, 76, "14 King St W, Hamilton, ON L8P 1A1"),
        (400, 60, "INVOICE"), (400, 76, "Invoice #: LP-3301"), (400, 92, "Date: 2026-04-15"),
        (50, 160, "Description"), (330, 160, "Qty"), (400, 160, "Unit Price"), (500, 160, "Amount"),
        (50, 178, "Business cards"), (330, 178, "2"), (400, 178, "500.00"), (500, 178, "1,000.00"),
        (380, 260, "Subtotal"), (500, 260, "1,000.00"),
        *([(380, 276, "HST 13%"), (500, 276, "130.00")] if tax else []),
        (380, 292, total), (500, 292, amount), *notes,
    ])  # fmt: skip
    capture = analyze(pdf, ocr=False, today=dt.date(2026, 10, 20), tables=False)
    said = [(level, words) for level, code, words in review_issues(capture, coded) if code == "CURRENCY_TO_CONFIRM"]
    return capture.fields["currency"].value, capture.fields["grand_total"].value, said


@pytest.mark.parametrize("total", ["Total CAD", "Total"])
@pytest.mark.parametrize("notes", [[(150, 320, "Amount in USD (for reference only): 824.82")],
                                   [(150, 320, "Amounts in USD for information only: 824.82")],
                                   [(150, 320, "Montant en USD à titre indicatif : 824,82")],
                                   [(150, 320, "Amount in US dollars, approx., at today's rate 824.82")],
                                   [(150, 320, "Amount in USD (for reference only)"), (500, 320, "824.82")],
                                   ])  # fmt: skip
def test_a_currency_the_invoices_own_amounts_contradict_goes_to_a_person(tmp_path, total, notes):
    """B-3875: a Canadian invoice of 1,130.00 giving its amount in US dollars too was read as 1,130.00 US dollars, sure,
    and nobody was told. The page's own amounts contradict it (the total's code, or the US amount that is not the
    total), so a person confirms the currency: a warning, till the coding's currency is another."""
    currency, amount, said = _currency_to_confirm(tmp_path, total, *notes)
    assert (currency, amount) == ("USD", 1130.0) and [severity for severity, _ in said] == ["warning"], said
    assert ("marked CAD" if total == "Total CAD" else "824.82") in said[0][1], said
    assert _currency_to_confirm(tmp_path, total, *notes, coded="CAD")[2] == []


def test_a_total_marked_with_another_currency_than_the_page_states_goes_to_a_person(tmp_path):
    _, _, said = _currency_to_confirm(tmp_path, "Total CAD", (50, 128, "All amounts in USD"))
    assert said and "the total of 1,130.00 is marked CAD" in said[0][1], said


@pytest.mark.parametrize("notes", [
    [(50, 128, "All amounts in USD")],
    [(50, 128, "Amount in USD: 1,000.00")],
    [(50, 128, "All amounts in USD (1 USD = 1.37 CAD)")],
    [(50, 128, "All amounts in USD | For reference: PO 4471")],
    [(50, 128, "Currency: USD"), (380, 320, "Total CAD"), (500, 320, "1,370.00")],
    [(50, 128, "All amounts in USD"), (150, 320, "Amount in CAD (for reference only): 1,370.00")],
])  # fmt: skip
def test_a_us_dollar_invoice_its_amounts_agree_with_is_not_questioned(tmp_path, notes):
    currency, amount, said = _currency_to_confirm(tmp_path, "Total", *notes, tax=False)
    assert (currency, amount, said) == ("USD", 1000.0, [])


@pytest.mark.parametrize("notes", [
    [(50, 128, "All amounts in CAD"), (380, 308, "Deposit received"), (500, 308, "-500.00"),
     (330, 324, "Balance due in Canadian dollars"), (500, 324, "630.00")],
    [(50, 128, "All amounts in CAD"), (50, 330, "Contract price in CAD: 1,695.00")],
    [(50, 128, "All prices in Canadian dollars. Minimum order $1,400.00")],
    [(50, 128, "Tous les prix sont en dollars canadiens."),
     (50, 330, "Prix du contrat en dollars canadiens : 1 695,00")],
    [(330, 308, "Balance due in Canadian dollars"), (500, 308, "1,017.00")],  # less a 10% holdback
])  # fmt: skip
def test_another_amount_in_the_invoices_own_currency_is_not_questioned(tmp_path, notes):
    """B-3885: a balance after a deposit or a holdback, a contract's price or a minimum order in the invoice's own
    currency is no sign of another: a warning on each would teach a person to pass over it."""
    currency, amount, said = _currency_to_confirm(tmp_path, "Total", *notes, coded="CAD")
    assert (currency, amount, said) == ("CAD", 1130.0, [])


@pytest.mark.parametrize("total, notes, words", [
    *[("Total", [(150, 320, note)], "824.82") for note in (
        "Amount in USD, approx. equivalent: 824.82", "AMOUNT IN USD, APPROX. EQUIVALENT: 824.82",
        "Amount in US dollars incl. tax: 824.82", "Montant en USD (taxes incl. et frais) : 824,82")],
    *[("Total", [(150, 320, "Amount in USD: 824.82"), (150, 336, note)], "824.82") for note in (
        "Amounts in USD are for reference only.", "The amount in USD is given for information",
        "All amounts in USD are for reference only", "Amounts in USD converted at 1.3700")],
    ("Total", [(150, 320, "Amount in USD (for reference only)"), (500, 320, "US$824.82")], "824.82"),
    ("Total", [(150, 320, "Amount in USD (for reference only): 1,316.45")], "1,316.45"),  # a euro invoice's
    ("Please pay CAD", [(50, 128, "All amounts in USD")], "marked CAD"),
    ("Net à payer (CAD)", [(150, 320, "Montant en USD à titre indicatif : 824,82")], "marked CAD"),
    ("Net payable CAD", [(50, 128, "Currency: USD")], "marked CAD"),
])  # fmt: skip
def test_a_contradiction_said_in_other_words_still_goes_to_a_person(tmp_path, total, notes, words):
    """B-3897: the amount after an abbreviation's full stop ("approx. equivalent: 824.82") was not found, a second
    sentence on that same US amount counted as the invoice's own currency, and a total's label the check did not know
    ("Please pay CAD") was no label: 1,130.00 Canadian dollars were read as US dollars and nobody was told."""
    currency, amount, said = _currency_to_confirm(tmp_path, total, *notes)
    assert (currency, amount) == ("USD", 1130.0) and [severity for severity, _ in said] == ["warning"], said
    assert words in said[0][1], said


@pytest.mark.parametrize("stated", ["Currency: USD   Terms: Net 30", "All prices in US dollars, freight extra",
                                    "Prices in USD"])  # fmt: skip
def test_a_currency_the_page_states_is_not_questioned_for_another_amount_in_it(tmp_path, stated):
    notes = [(50, 128, stated), (50, 330, "Contract price in US dollars: 1,300.00"),
             (50, 346, "Deposit in US dollars: 700.00")]  # fmt: skip
    assert _currency_to_confirm(tmp_path, "Total", *notes, tax=False) == ("USD", 1000.0, [])


@pytest.mark.parametrize(
    ("label", "amount", "warned"),
    [
        ("TOTAL INVOICE AMOUNT PAYABLE", "345.30", True),
        ("Total amount due", "345.30", True),
        ("CAD equivalent, amount due", "345.30", False),
        ("Total amount due", "250.00", False),
    ],
)
def test_an_amount_to_pay_in_another_currency_than_the_total_read_is_to_confirm(tmp_path, label, amount, warned):
    """B-3910: a broker's invoice with its lines and "TOTAL USD US$ 250.00" in US dollars, then "TOTAL INVOICE AMOUNT
    PAYABLE | CAD | 345.30": the total was verified at 250.00 USD and nothing said the page asks for Canadian
    dollars."""
    code = "CAD" if amount == "345.30" else "USD"
    items = [
        (50, 60, "Lakeshore Customs Brokers Inc."), (400, 60, "INVOICE"), (400, 76, "Invoice #: LP-3301"),
        (400, 92, "Date: 2026-04-15"), (400, 108, "Currency: USD"), (50, 160, "Description"), (500, 160, "Amount"),
        (50, 178, "Customs clearance"), (500, 178, "250.00"), (380, 260, "Subtotal"), (500, 260, "US$ 250.00"),
        (380, 276, "TOTAL USD"), (500, 276, "US$ 250.00"), (50, 300, "Exchange rate: 1 USD = 1.3812 CAD"),
        (50, 330, label), (420, 330, code), (500, 330, amount),
    ]  # fmt: skip
    r = analyze(_pdf(tmp_path, items), ocr=False, today=dt.date(2026, 10, 20), tables=False)
    assert (r.fields["currency"].value, r.fields["grand_total"].value) == ("USD", 250.0)
    assert any(c["code"] == "CURRENCY_OF_TOTAL" for c in r.checks) == warned


@pytest.mark.parametrize("note", ["USD cheques: PO Box 14", "Wire USD: 004-10202"])
def test_a_note_beside_the_total_is_not_its_currency(tmp_path, note):
    """B-3885: the total's label and amount in one run of text, and a note on its row in the left column naming the
    currency the supplier also takes: the note is not the total's label."""
    items = [
        (50, 60, "Lakeshore Print Shop Inc."), (400, 60, "INVOICE"), (400, 76, "Invoice #: LP-3301"),
        (400, 92, "Date: 2026-04-15"), (50, 128, "All amounts in CAD"), (50, 160, "Description"), (500, 160, "Amount"),
        (50, 178, "Business cards"), (500, 178, "1,000.00"), (380, 260, "Subtotal"), (500, 260, "1,000.00"),
        (380, 276, "HST 13%"), (500, 276, "130.00"), (440, 292, "Total $1,130.00"),
    ]  # fmt: skip
    for left, warned in (([(50, 292, note)], False), ([], False), ([(400, 292, "USD")], True)):
        r = analyze(_pdf(tmp_path, [*items, *left]), ocr=False, today=dt.date(2026, 10, 20), tables=False)
        assert (r.fields["currency"].value, r.fields["grand_total"].value) == ("CAD", 1130.0)
        assert any(c["code"] == "CURRENCY_OF_TOTAL" for c in r.checks) == warned, left


@pytest.mark.parametrize("note", ["Thank you for your business", "Amount in USD (for reference only): 82.48"])
def test_an_invoice_whose_currency_is_to_confirm_is_not_bulk_approved(tmp_path, store, note):
    from ap_coder.ai.pipeline import InvoicePipeline
    from ap_coder.coding.bulk import bulk_approve
    from ap_coder.core.store import load_sample_setup
    from tests.webclient import web_settings

    def page(number: str, date: str, amounts: tuple[str, str, str], note: str):
        return _pdf(tmp_path, [
            (50, 60, "Lakeshore Print Shop Inc."), (50, 76, "14 King St W, Hamilton, ON L8P 1A1"), (400, 60, "INVOICE"),
            (400, 76, f"Invoice #: {number}"), (400, 92, f"Date: {date}"), (50, 110, "GST/HST No. 123456782 RT0001"),
            (50, 160, "Description"), (500, 160, "Amount"), (50, 178, "Business cards"), (500, 178, amounts[0]),
            (380, 260, "Subtotal"), (500, 260, amounts[0]), (380, 276, "HST 13%"), (500, 276, amounts[1]),
            (380, 292, "Total"), (500, 292, amounts[2]), (150, 330, note),
        ], f"{number}.pdf")  # fmt: skip

    load_sample_setup(store, cost_centers=False)
    pipe = InvoicePipeline(web_settings(), store.reference_data(), store=store)
    first = pipe.process(page("LP-3300", "2026-09-04", ("90.00", "11.70", "101.70"), "Thank you"))
    coding = store.get_invoice(first.invoice_id)["ai_output"]
    for line in coding["line_items"]:
        line["predicted_gl_code"] = "6000"
    store.approve_invoice(first.invoice_id, coding, "Ann")
    later = pipe.process(page("LP-3301", "2026-10-05", ("100.00", "13.00", "113.00"), note)).invoice_id
    found = {i["code"]: i["severity"] for i in store.get_invoice(later)["validation"]["issues"]}
    done = bulk_approve(store, store.reference_data(), web_settings(), [later], "Bob")
    if note.startswith("Thank"):
        assert "CURRENCY_TO_CONFIRM" not in found and done["approved"] == [later], (found, done)
    else:
        assert found["CURRENCY_TO_CONFIRM"] == "warning" and done["approved"] == [], (found, done)


_CEDAR = [(50, 60, "Cedar Ridge Aggregates Ltd."), (50, 75, "41 Quarry Rd, Kamloops, BC V2C 1A4"),
          (380, 60, "Invoice #: CR-30417"), (380, 75, "Invoice Date: 2026-05-12"),
          (380, 320, "Subtotal"), (500, 320, "240.00"), (380, 335, "GST 5%"), (500, 335, "12.00"),
          (380, 350, "Total"), (500, 350, "252.00")]  # fmt: skip


def test_a_po_number_the_chat_model_alone_read_with_no_po_label_beside_it_does_not_fill_the_field(tmp_path):
    """The chat model's PO number filled an empty PO field wherever its value was printed, or when it was printed
    nowhere: a "Ref/Order" or sales order number, or an invented one, became the PO (and, with PO-matched vouchers
    on, a voucher with no G/L lines). Printed with no PO label beside or above any copy, or nowhere, it is left as a
    rival in the reasons, the field empty; beside its own label it fills as before (B-3659)."""
    from ap_coder.capture.types import MISSING

    def po(name, lines, model):
        return analyze(_pdf(tmp_path, _CEDAR + lines, name), ocr=False, ai_values={"po_number": model},
                       today=TODAY).fields["po_number"]  # fmt: skip

    for name, lines, model in (("ref.pdf", [(380, 90, "Ref/Order: KT55120Q")], "KT55120Q"),
                               ("sales.pdf", [(380, 90, "Sales Order: SO-44120")], "SO-44120"),
                               ("nowhere.pdf", [], "ZX-7781")):  # fmt: skip
        fr = po(name, lines, model)
        assert fr.status == MISSING and fr.value is None, (name, fr)
        assert any(model in why for why in fr.reasons), (name, fr.reasons)
    for name, lines, model in (("po.pdf", [(380, 90, "P.O. #: 77120345")], "77120345"),
                               ("yours.pdf", [(380, 90, "Your Order #: JOB-88")], "JOB-88")):  # fmt: skip
        fr = po(name, lines, model)
        assert fr.value == model and fr.status != MISSING, (name, fr)


def test_the_chat_models_date_beside_a_billing_period_still_fills_an_empty_date_but_its_account_number_does_not(
    tmp_path,
):
    """The chat model's date printed beside a billing period's label fills an empty date as it did (B-3659), to be
    checked; its invoice number printed beside an account label no longer fills the field (B-3659's rule for the PO
    number, now for the invoice number too: B-3731)."""
    from ap_coder.capture.types import MISSING, VERIFIED

    lines = [(50, 60, "Cedar Ridge Aggregates Ltd."), (50, 75, "41 Quarry Rd, Kamloops, BC V2C 1A4"),
             (380, 60, "Account Number: 6612447002"), (380, 75, "Billing Period: 2026-04-01"),
             (380, 320, "Subtotal"), (500, 320, "240.00"), (380, 335, "GST 5%"), (500, 335, "12.00"),
             (380, 350, "Total"), (500, 350, "252.00")]  # fmt: skip
    fields = analyze(_pdf(tmp_path, lines), ocr=False, ai_values={"invoice_number": "6612447002",
                     "invoice_date": "2026-04-01"}, today=TODAY).fields  # fmt: skip
    assert fields["invoice_number"].value is None and fields["invoice_number"].status == MISSING
    assert fields["invoice_date"].value == "2026-04-01", fields["invoice_date"]
    assert fields["invoice_date"].status != VERIFIED, fields["invoice_date"]


_LARCH = [(50, 60, "Larch Falls Hydro Ltd."), (50, 75, "9 Weir St, Nelson, BC V1L 2B3"),
          (380, 75, "Statement Date: 2026-07-03"),
          (380, 320, "Subtotal"), (500, 320, "180.00"), (380, 335, "GST 5%"), (500, 335, "9.00"),
          (380, 350, "Total"), (500, 350, "189.00")]  # fmt: skip


def test_an_invoice_number_the_chat_model_read_beside_an_account_or_order_label_does_not_fill_the_field(tmp_path):
    """A bill that prints no invoice number: the chat model's account or order number filled the field (to check
    only), so the duplicate check worked on a number every month's bill shares. Printed right after a label an
    invoice number never follows, on its line or as the header over it, and beside no invoice-number label, it is
    left as a rival, its reason naming the label as printed; the field stays empty for a person to type (B-3731)."""
    from ap_coder.capture.types import MISSING, NOT_TAKEN

    for name, line, model, label in (
        ("account.pdf", [(380, 60, "Account Number: 5530-2718-44")], "5530-2718-44", "Account Number"),
        ("order.pdf", [(380, 60, "Order #: KX7730915")], "KX7730915", "Order"),
        ("grid.pdf", [(380, 40, "CUSTOMER NO."), (380, 55, "5530271844")], "5530271844", "CUSTOMER NO"),
    ):
        fr = analyze(_pdf(tmp_path, _LARCH + line, name), ocr=False, ai_values={"invoice_number": model},
                     today=TODAY).fields["invoice_number"]  # fmt: skip
        assert fr.value is None and fr.status == MISSING, (name, fr)
        held = [why for why in fr.reasons if why.endswith(NOT_TAKEN)]
        assert held and model in held[0] and label in held[0], (name, fr.reasons)


def test_an_invoice_number_the_chat_model_read_printed_nowhere_does_not_fill_the_field(tmp_path):
    """A number the chat model put together (an account number, the month and the service, run into one) and the
    page prints nowhere filled an empty invoice number: it is said in the reasons only (B-3731)."""
    from ap_coder.capture.types import MISSING, NOT_TAKEN

    model = "5530271844-202607-HYDRO-SERVICE"
    fr = analyze(_pdf(tmp_path, _LARCH), ocr=False, ai_values={"invoice_number": model},
                 today=TODAY).fields["invoice_number"]  # fmt: skip
    assert fr.value is None and fr.status == MISSING, fr
    assert any(model in why and "nowhere" in why and why.endswith(NOT_TAKEN) for why in fr.reasons), fr.reasons


def test_an_invoice_number_the_chat_model_read_beside_its_own_label_or_none_still_fills_the_field(tmp_path):
    """Only a number printed after another field's label, or nowhere, waits: one printed with no label at all, and
    one after an invoice label on a line the rule reader reads nothing on, fill an empty field as before (B-3731)."""
    for name, line, model in (("bare.pdf", [(380, 60, "55120")], "55120"),
                              ("inline.pdf", [(50, 110, "Ship Via: Truck Invoice: LF-55120")], "LF-55120"),
                              ("both.pdf", [(380, 40, "Order/Invoice #: 55121")], "55121")):  # fmt: skip
        fr = analyze(_pdf(tmp_path, _LARCH + line, name), ocr=False, ai_values={"invoice_number": model},
                     today=TODAY).fields["invoice_number"]  # fmt: skip
        assert fr.value == model, (name, fr)


def test_an_invoice_number_the_chat_model_read_after_a_label_joining_invoice_and_account_fills_the_field(tmp_path):
    """A label that names the invoice and the account at once ("Invoice/Account No", "Invoice / Customer #") ends with
    a label an invoice number never follows, so the number after it, the rule reader reading none, was left out as an
    account number: the label names the invoice too, so it fills an empty field as before (B-3739). A PO number after
    "PO/Sales Order" is still a sales order's (B-3679)."""
    from ap_coder.capture.locate import OTHER_LABEL, OWN_LABEL, labels_beside
    from ap_coder.capture.types import MISSING

    for name, line, model in (("ia.pdf", "Invoice/Account No: 66410", "66410"),
                              ("ic.pdf", "Invoice / Customer #: 66411", "66411")):  # fmt: skip
        pdf = _pdf(tmp_path, _LARCH + [(380, 40, line)], name)
        assert [b.kind for b in labels_beside(build_layout(pdf, ocr=False), "invoice_number", model)] == [OWN_LABEL]
        fr = analyze(pdf, ocr=False, ai_values={"invoice_number": model}, today=TODAY).fields["invoice_number"]
        assert fr.value == model and fr.status != MISSING, (name, fr)
    pdf = _pdf(tmp_path, _LARCH + [(380, 40, "Invoice Date/Account #: 6641077")], "da.pdf")
    assert [b.kind for b in labels_beside(build_layout(pdf, ocr=False), "invoice_number", "6641077")] == [OTHER_LABEL]
    pdf = _pdf(tmp_path, _LARCH + [(380, 40, "PO/Sales Order: SO-66412")], "ps.pdf")
    assert [b.kind for b in labels_beside(build_layout(pdf, ocr=False), "po_number", "SO-66412")] == [OTHER_LABEL]


def _as_scanned(pdf: Path):
    """``pdf``'s layout as if OCR had read its words off a scan."""
    layout = build_layout(pdf, ocr=False)
    for word in layout.words():
        word.source = "ocr"
    layout.source = "ocr"
    return layout


def test_an_invoice_number_the_chat_model_read_that_ocr_misread_by_a_lookalike_character_fills_the_field(tmp_path):
    """On a scan, the chat model read the number right where OCR read a letter for a digit ("72O18", "lnv0lce
    Nunber"): the copy was not found on the page, so the box was left empty as for a number printed nowhere. It now
    fills it to check, never verified, as a copy found as read; one beside an account's label is still not taken, and
    on a page with its own text nothing changes (B-3743)."""
    from ap_coder.capture.types import CHECK, MISSING, NOT_TAKEN

    for name, line, model in (("o.pdf", "lnv0lce Nunber 72O18", "72018"), ("l.pdf", "72l21", "72121"),
                              ("b.pdf", "72B23", "72823")):  # fmt: skip
        pdf = _pdf(tmp_path, _LARCH + [(380, 40, line)], name)
        fr = analyze(pdf, layout=_as_scanned(pdf), ai_values={"invoice_number": model}, today=TODAY,
                     second_read=False, tables=False).fields["invoice_number"]  # fmt: skip
        assert fr.value == model and fr.status == CHECK, (name, fr)
        fr = analyze(pdf, ocr=False, ai_values={"invoice_number": model}, today=TODAY).fields["invoice_number"]
        assert fr.value is None and fr.status == MISSING, (name, fr)
        assert any("nowhere" in why and why.endswith(NOT_TAKEN) for why in fr.reasons), fr.reasons
    pdf = _pdf(tmp_path, _LARCH + [(380, 40, "Account Number 44lOO23")], "a.pdf")
    fr = analyze(pdf, layout=_as_scanned(pdf), ai_values={"invoice_number": "4410023"}, today=TODAY,
                 second_read=False, tables=False).fields["invoice_number"]  # fmt: skip
    assert fr.value is None and fr.status == MISSING, fr
    assert any("Account Number" in why and why.endswith(NOT_TAKEN) for why in fr.reasons), fr.reasons


def test_a_scans_number_with_another_digit_is_no_misread_copy_of_the_chat_models(tmp_path):
    """OCR reads a letter for a digit, never one digit for another: "81053" printed on a scan is no copy of the chat
    model's 81035, though 3 and 5 are both lookalikes of S. The number stays out of the empty box, as one printed
    nowhere; "81O35" is still a copy (B-3753)."""
    from ap_coder.capture.types import CHECK, MISSING

    for printed, status in (("81053", MISSING), ("81O35", CHECK)):
        pdf = _pdf(tmp_path, _LARCH + [(380, 40, printed)], printed + ".pdf")
        fr = analyze(pdf, layout=_as_scanned(pdf), ai_values={"invoice_number": "81035"}, today=TODAY,
                     second_read=False, tables=False).fields["invoice_number"]  # fmt: skip
        assert fr.status == status, (printed, fr)


def test_an_invoice_number_the_chat_model_read_not_found_on_a_scan_is_not_said_to_be_printed_nowhere(tmp_path):
    """A number not found in a scan's text may be printed there, misread by OCR: the reason said "printed nowhere on
    the page", untrue of a scan; it now says it was not found in the scan's text (B-3743)."""
    from ap_coder.capture.types import MISSING, NOT_TAKEN

    pdf = _pdf(tmp_path, _LARCH + [(380, 40, "7Z0I9")], "two.pdf")
    fr = analyze(pdf, layout=_as_scanned(pdf), ai_values={"invoice_number": "72319"}, today=TODAY,
                 second_read=False, tables=False).fields["invoice_number"]  # fmt: skip
    assert fr.value is None and fr.status == MISSING, fr
    why = next(why for why in fr.reasons if "72319" in why)
    assert "nowhere" not in why and "scan" in why and why.endswith(NOT_TAKEN), why


def test_which_label_is_printed_beside_each_copy_of_a_value_and_whether_it_is_printed_at_all(tmp_path):
    """``locate.labels_beside``: each copy of the value with the field's own label beside or above it, one of the
    labels the field's value never follows (``DISTRACTORS``), or none; no copy at all when it is printed nowhere."""
    from ap_coder.capture.locate import NO_LABEL, OTHER_LABEL, OWN_LABEL, labels_beside

    lines = [*_CEDAR, (380, 90, "Sales Order: SO-44120"), (380, 105, "P.O. #: 77120345"),
             (50, 400, "Thank you for order SO-44120"), (50, 415, "Ref/Order: KT55120Q")]  # fmt: skip
    layout = build_layout(_pdf(tmp_path, lines), ocr=False)
    sales = labels_beside(layout, "po_number", "SO-44120")
    assert sorted(b.kind for b in sales) == sorted([OTHER_LABEL, NO_LABEL]), sales
    assert any(b.kind == OTHER_LABEL and b.label.lower().startswith("sales order") for b in sales), sales
    assert [b.kind for b in labels_beside(layout, "po_number", "77120345")] == [OWN_LABEL]
    assert [b.kind for b in labels_beside(layout, "po_number", "KT55120Q")] == [NO_LABEL]
    assert labels_beside(layout, "po_number", "ZX-7781") == []


def test_a_po_number_the_chat_model_alone_read_right_after_a_po_label_inside_a_line_fills_the_field(tmp_path):
    """A PO label inside a line set one space apart ("Ship Via: Truck PO: 77120345", "Job/PO: 77120345") is no label
    the rule reader finds, so only the chat model reads the number: printed right after a PO label, it fills the
    field as it did before PO numbers waited for their label; one after "Sales Order" on such a line still does not
    (B-3679)."""
    from ap_coder.capture.locate import OTHER_LABEL, OWN_LABEL, labels_beside
    from ap_coder.capture.types import MISSING

    for name, line in (("via.pdf", "Ship Via: Truck PO: 77120345"), ("job.pdf", "Job/PO: 77120345")):
        pdf = _pdf(tmp_path, [*_CEDAR, (50, 110, line)], name)
        assert analyze(pdf, ocr=False, today=TODAY).fields["po_number"].value is None, name  # (the rules: none)
        assert [b.kind for b in labels_beside(build_layout(pdf, ocr=False), "po_number", "77120345")] == [OWN_LABEL]
        fr = analyze(pdf, ocr=False, ai_values={"po_number": "77120345"}, today=TODAY).fields["po_number"]
        assert fr.value == "77120345" and fr.status != MISSING, (name, fr)
    pdf = _pdf(tmp_path, [*_CEDAR, (50, 110, "Ship Via: Truck Sales Order: SO-44120")], "sales_mid.pdf")
    assert [b.kind for b in labels_beside(build_layout(pdf, ocr=False), "po_number", "SO-44120")] == [OTHER_LABEL]
    fr = analyze(pdf, ocr=False, ai_values={"po_number": "SO-44120"}, today=TODAY).fields["po_number"]
    assert fr.status == MISSING and fr.value is None, fr


def test_a_po_number_the_chat_model_alone_read_under_another_label_is_not_taken_below_a_po_line(tmp_path):
    """Labels set one under another ("P.O. Number: 77120345", then "Sales Order: SO-44120"): the PO line just above
    the sales order's number counted as its label, so the chat model's sales order number was taken over the PO the
    rule reader read beside its label. A copy printed right after a label of its own line is that label's: the
    model's number stays a rival (B-3679)."""
    from ap_coder.capture.locate import NO_LABEL, OTHER_LABEL, labels_beside

    for name, line, model, kind in (("sales_below.pdf", "Sales Order: SO-44120", "SO-44120", OTHER_LABEL),
                                    ("ref_below.pdf", "Ref/Order: KT55120Q", "KT55120Q", NO_LABEL)):  # fmt: skip
        pdf = _pdf(tmp_path, [*_CEDAR, (380, 90, "P.O. Number: 77120345"), (380, 105, line)], name)
        assert [b.kind for b in labels_beside(build_layout(pdf, ocr=False), "po_number", model)] == [kind], name
        fr = analyze(pdf, ocr=False, ai_values={"po_number": model}, today=TODAY).fields["po_number"]
        assert fr.value == "77120345", (name, fr)


def test_a_po_number_the_chat_model_read_and_was_not_taken_sends_the_invoice_to_a_person(tmp_path):
    """The chat model's PO number printed beside no PO label is not taken (B-3659), but the field left empty read as
    one not printed on the invoice, so an autonomous supplier's invoice every other field of which was verified went
    through with no person, where the model's PO had held it for one: whether it is a PO is a person's call. With no
    PO read by any reader it goes through as before (B-3680)."""
    pdf = _pdf(tmp_path, [*_CEDAR, (50, 90, "GST/HST No. 123456782 RT0001"), (380, 90, "Ref/Order: KT55120Q")])
    agreed = {"vendor_name": "Cedar Ridge Aggregates Ltd.", "invoice_number": "CR-30417", "invoice_date": "2026-05-12",
              "subtotal": 240.0, "grand_total": 252.0, "gst_hst_registration_number": "123456782RT0001"}  # fmt: skip
    assert should_auto_approve(AUTONOMOUS, analyze(pdf, ocr=False, ai_values=agreed, today=TODAY), True)[0]
    capture = analyze(pdf, ocr=False, ai_values={**agreed, "po_number": "KT55120Q"}, today=TODAY)
    assert capture.fields["po_number"].value is None, capture.fields["po_number"]
    ok, why = should_auto_approve(AUTONOMOUS, capture, True)
    assert not ok and "po number" in why and "KT55120Q" in why, why


_BIRCH = [(50, 60, "Birchwood Septic Services Inc."), (50, 75, "7 Marsh Ln, Orillia, ON L3V 1A1"),
          (380, 60, "Invoice #: BW-7730"),
          (380, 320, "Subtotal"), (500, 320, "300.00"), (380, 335, "HST 13%"), (500, 335, "39.00"),
          (380, 350, "Total"), (500, 350, "339.00")]  # fmt: skip


def test_a_date_the_chat_model_read_beside_a_service_or_period_label_comes_after_a_weakly_labelled_date(tmp_path):
    """The chat model's date printed after a service date's or a billing period's label beat the rule reader's date
    under a weak invoice-date label ("Date:", "Dated", "Statement Date"): the service or period date became the invoice
    date (to check), and with it the due date. Printed only after such labels, it now comes after any reading under
    an invoice-date label, and the reasons say where the chat model read it (B-3732)."""
    from ap_coder.capture.types import VERIFIED

    for name, lines, model, label, printed in (
        ("service.pdf", [(380, 75, "Service Date: 2026-05-11"), (380, 90, "Date: 2026-06-01")],
         "2026-05-11", "Service Date", "2026-06-01"),
        ("period.pdf", [(380, 75, "Period: 2026-05-01 - 2026-05-31"), (380, 90, "Dated: 2026-06-03")],
         "2026-05-31", "Period", "2026-06-03"),
        ("statement.pdf", [(380, 75, "Statement Date: 2026-06-02"),
                           (380, 90, "Billing Period: 2026-05-01 to 2026-05-31")],
         "2026-05-01", "Billing Period", "2026-06-02"),
    ):  # fmt: skip
        fr = analyze(_pdf(tmp_path, _BIRCH + lines, name), ocr=False, ai_values={"invoice_date": model},
                     today=TODAY).fields["invoice_date"]  # fmt: skip
        assert fr.value == printed and fr.status != VERIFIED, (name, fr)
        assert any(model in why and label in why for why in fr.reasons), (name, fr.reasons)


def test_a_date_the_chat_model_alone_read_beside_a_period_label_fills_an_empty_date_to_check(tmp_path):
    """With no other date read, the chat model's date printed after a billing period's label still fills the field (else
    the day it was read is put there, B-459), never verified, its reason naming the label; one printed under an
    invoice-date label is taken as before (B-3732)."""
    from ap_coder.capture.types import CHECK

    pdf = _pdf(tmp_path, _BIRCH + [(380, 75, "Billing Period: 2026-05-01 to 2026-05-31")], "only.pdf")
    fr = analyze(pdf, ocr=False, ai_values={"invoice_date": "2026-05-01"}, today=TODAY).fields["invoice_date"]
    assert fr.value == "2026-05-01" and fr.status == CHECK, fr
    assert any("Billing Period" in why for why in fr.reasons), fr.reasons
    pdf = _pdf(
        tmp_path, _BIRCH + [(380, 75, "Invoice Date: 2026-06-01"), (380, 90, "Service Date: 2026-05-11")], "i.pdf"
    )
    fr = analyze(pdf, ocr=False, ai_values={"invoice_date": "2026-06-01"}, today=TODAY).fields["invoice_date"]
    assert fr.value == "2026-06-01" and not any("Service Date" in why for why in fr.reasons), fr


def test_an_invoice_number_the_chat_model_read_glued_to_an_account_or_order_label_does_not_fill_the_field(tmp_path):
    """OCR often glues a label to the number after it ("Account#5520317"), and an order's label may end with its own
    number word ("Order No 61402"): the label was looked for only before the word that holds the copy, and "Order No"
    was no label an invoice number never follows, so an account's or an order's number filled the empty box. A label
    glued in front of the copy counts as the label beside it, the exact copy and OCR's lookalike copy alike; the
    number glued to its own label, or to none, still fills the box (B-3764)."""
    from ap_coder.capture.types import MISSING, NOT_TAKEN

    def number(line, model, scanned):
        pdf = _pdf(tmp_path, _LARCH + [(380, 40, line)], "glued.pdf")
        layout = _as_scanned(pdf) if scanned else build_layout(pdf, ocr=False)
        return analyze(pdf, layout=layout, ai_values={"invoice_number": model}, today=TODAY, second_read=False,
                       tables=False).fields["invoice_number"]  # fmt: skip

    for line, model, label, scanned in (
        ("Account#552O317", "5520317", "Account#", True),
        ("AccountNo:552O317", "5520317", "AccountNo", True),
        ("Customer#552O317", "5520317", "Customer#", True),
        ("Account#5520317", "5520317", "Account#", True),
        ("Account#5520317", "5520317", "Account#", False),
        ("Order No 6l4O2", "61402", "Order No", True),
        ("Order Number 6l4O2", "61402", "Order Number", True),
        ("Order No 61402", "61402", "Order No", False),
        ("Order # 61402", "61402", "Order", False),
        ("Sales Order No 61402", "61402", "Order No", False),
        ("PO#61402", "61402", "PO", False),
    ):
        fr = number(line, model, scanned)
        assert fr.value is None and fr.status == MISSING, (line, scanned, fr)
        assert any(label in why and why.endswith(NOT_TAKEN) for why in fr.reasons), (line, fr.reasons)
    for line, model, scanned in (
        ("Invoice#83019", "83019", True),
        ("Invoice#83019", "83019", False),
        ("InvoiceNo:83O19", "83019", True),
        ("Inv#83019", "83019", True),
        ("Facture#83019", "83019", True),
        ("Facture#83019", "83019", False),
        ("Invoice/Account No 83019", "83019", False),
        ("83019", "83019", False),
        ("83O19", "83019", True),
    ):
        fr = number(line, model, scanned)  # the rule reader's reading of "InvoiceNo:83O19" still comes first
        assert fr.value is not None and fr.status != MISSING, (line, scanned, fr)
        assert not any(why.endswith(NOT_TAKEN) for why in fr.reasons), (line, scanned, fr.reasons)


def test_an_invoice_number_the_chat_model_read_after_a_po_label_ending_with_its_number_word_does_not_fill_the_field(
    tmp_path,
):
    """A PO's label may end with its number word ("PO No 61402", "P.O. No. 61402", "PO Number 61402"), which the bare
    "PO" an invoice number never follows ends before, so the order's number filled the empty invoice number box, as
    "Order No" did before B-3764. Such a label is one an invoice number never follows; "Invoice/PO No 83019" and a
    number glued to its own label still fill it (B-3768)."""
    from ap_coder.capture.types import MISSING, NOT_TAKEN

    def number(line, model, scanned):
        pdf = _pdf(tmp_path, _LARCH + [(380, 40, line)], "po.pdf")
        layout = _as_scanned(pdf) if scanned else build_layout(pdf, ocr=False)
        return analyze(pdf, layout=layout, ai_values={"invoice_number": model}, today=TODAY, second_read=False,
                       tables=False).fields["invoice_number"]  # fmt: skip

    for line, model, scanned in (("PO No 61402", "61402", False), ("P.O. No. 61402", "61402", False),
                                 ("PO Number 61402", "61402", False), ("PO No 6l4O2", "61402", True),
                                 ("P.O. Nº 61402", "61402", False)):  # fmt: skip
        fr = number(line, model, scanned)
        assert fr.value is None and fr.status == MISSING, (line, scanned, fr)
        assert any("not taken" in why and why.endswith(NOT_TAKEN) for why in fr.reasons), (line, fr.reasons)
    for line, model, scanned in (("Invoice/PO No 83019", "83019", False), ("Invoice#83019", "83019", True)):
        fr = number(line, model, scanned)
        assert fr.value is not None and fr.status != MISSING, (line, scanned, fr)
