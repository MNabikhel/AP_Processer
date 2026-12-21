"""Invoices attached to saved emails (.eml)."""

import time
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

import pytest

from ap_coder.intake.mailbox import (
    CUT_OFF_SECONDS,
    MAX_FORWARD_DEPTH,
    emails_in,
    read_eml,
    safe_name,
    unpack,
    unpack_folder,
)


def _email(subject="Invoice INV-1"):
    m = EmailMessage()
    m["Subject"] = subject
    m["From"] = "billing@vendor.example"
    m.set_content("Please find our invoice attached.")
    m.add_alternative("<p>Please find our invoice attached. <img src='cid:logo'></p>", subtype="html")
    m.get_payload()[1].add_related(b"\x89PNG" + b"0" * 40_000, maintype="image", subtype="png", cid="<logo>")
    m.add_attachment(b"%PDF-1.4 invoice", maintype="application", subtype="pdf", filename="INV-1.pdf")
    m.add_attachment(b"tiny", maintype="image", subtype="png", filename="icon.png")
    m.add_attachment(b"x" * 30_000, maintype="image", subtype="jpeg", filename="photo of receipt.jpg")
    m.add_attachment(b"doc", maintype="application", subtype="msword", filename="terms.docx")
    return m


def test_invoice_attachments_only():
    m = _email()
    inner = EmailMessage()
    inner["Subject"] = "Fwd"
    inner.set_content("forwarded")
    inner.add_attachment(b"%PDF-1.4 forwarded", maintype="application", subtype="pdf", filename="INV-0.pdf")
    m.add_attachment(inner)  # an email forwarded as an attachment
    mail = read_eml(m.as_bytes())
    subject, found, skipped = mail.subject, mail.found, mail.skipped
    assert subject == "Invoice INV-1"
    assert [name for name, _ in found] == ["INV-1.pdf", "photo of receipt.jpg", "INV-0.pdf"]
    assert dict(found)["INV-1.pdf"] == b"%PDF-1.4 invoice"
    assert any("icon.png" in s for s in skipped) and any("terms.docx" in s for s in skipped)
    assert not any("logo" in name for name, _ in found)  # the signature picture


def test_a_hidden_file_named_like_an_email_is_never_unpacked_whatever_the_python(tmp_path):
    """B-1758: a hidden file named like a saved email (a Mac's "._mail.eml" beside "mail.eml" on a shared drive, or
    "..eml") was unpacked as an email, though hidden files are never invoices nor mentioned; and which of them counted
    depended on the Python (3.14 reads the suffix of a name of leading dots another way). They are passed over now, as
    the invoices folder's other hidden files are."""
    for name in ("mail.eml", "._mail.eml", ".x.eml", "..eml", ".eml", "Note.MSG", ".hidden.msg"):
        (tmp_path / name).write_bytes(_email().as_bytes())
    assert {p.name for p in emails_in(tmp_path)} == {"mail.eml", "Note.MSG"}  # (Windows sorts paths without case)


def test_unpack_saves_attachments_and_files_the_email(tmp_path):
    (tmp_path / "Invoice from Northwind.eml").write_bytes(_email().as_bytes())
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert [p.name for p in emails_in(tmp_path)] == ["Invoice from Northwind.eml"]
    assert unpack_folder(tmp_path) == []  # just written: it may still be being copied
    (result,) = unpack_folder(tmp_path, now=time.time() + 60)
    assert [p.name for p in result.saved] == [
        "Invoice from Northwind - INV-1.pdf", "Invoice from Northwind - photo of receipt.jpg",
    ]  # fmt: skip
    assert (tmp_path / "Invoice from Northwind - INV-1.pdf").read_bytes() == b"%PDF-1.4 invoice"
    # terms.docx is not read: the email waits for a person, in case it is an invoice (B-140)
    assert (
        emails_in(tmp_path) == [] and (tmp_path / "emails" / "needs a person" / "Invoice from Northwind.eml").exists()
    )
    # The same email again: the same files, nothing new written, the email kept under another name.
    (tmp_path / "Invoice from Northwind.eml").write_bytes(_email().as_bytes())
    (again,) = unpack_folder(tmp_path, now=time.time() + 60)
    assert [p.name for p in again.saved] == [p.name for p in result.saved]
    assert (tmp_path / "emails" / "needs a person" / "Invoice from Northwind_1.eml").exists()


def test_unsafe_attachment_names_stay_in_the_folder(tmp_path):
    m = EmailMessage()
    m["Subject"] = "x"
    m.set_content("x")
    m.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="..\\..\\evil:name.pdf")
    path = tmp_path / "a.eml"
    path.write_bytes(m.as_bytes())
    result = unpack(path)
    (saved,) = result.saved
    assert saved.parent == tmp_path and saved.name == "a - evil_name.pdf"


def test_an_email_without_invoices(tmp_path):
    m = EmailMessage()
    m["Subject"] = "Hello"
    m.set_content("no attachment")
    path = tmp_path / "hello.eml"
    path.write_bytes(m.as_bytes())
    result = unpack(path)  # nothing for AP in it: it waits for a person, with the reason
    assert result.saved == [] and (tmp_path / "emails" / "needs a person" / "hello.eml").exists()
    assert result.triage.kind == "not_for_ap" and result.triage.needs_person


def test_attachment_types_by_content_not_only_by_name():
    m = EmailMessage()
    m["Subject"] = "x"
    m.set_content("x")
    m.add_attachment(b"%PDF-1.4 a", maintype="application", subtype="pdf", filename="Invoice No. 12345")
    m.add_attachment(b"%PDF-1.7 b", maintype="application", subtype="octet-stream", filename="scan")
    m.add_attachment(b"not a pdf at all", maintype="application", subtype="pdf", filename="fake.pdf")
    m.add_attachment(b"\x89PNG" + b"0" * 400_000, maintype="image", subtype="png", filename="photo.png",
                     cid="<photo1>", disposition="inline")  # fmt: skip
    mail = read_eml(m.as_bytes())
    found, skipped = mail.found, mail.skipped
    assert [n for n, _ in found] == ["Invoice No. 12345.pdf", "scan.pdf", "photo.png"]  # a big inline photo is kept
    assert any("fake.pdf" in s and "not one" in s for s in skipped)


def nested_email(depth: int) -> bytes:
    """An invoice inside ``depth`` emails forwarded inside each other."""
    msg = 'Content-Type: application/pdf\nContent-Disposition: attachment; filename="inv.pdf"\n\n%PDF-1.4 x'
    for n in range(depth):
        msg = f"Content-Type: message/rfc822\n\nSubject: Fwd {n}\nMIME-Version: 1.0\n" + msg
    return ("From: a@b.example\nSubject: deep\nMIME-Version: 1.0\n" + msg).encode()


def test_forwarded_emails_are_opened_only_so_deep():
    assert read_eml(nested_email(3)).found == [("inv.pdf", b"%PDF-1.4 x")]
    mail = read_eml(nested_email(MAX_FORWARD_DEPTH + 1))
    assert mail.found == [] and any("levels deep" in s for s in mail.skipped)


def test_an_email_that_cannot_be_read_is_filed_away_and_the_others_unpacked(tmp_path):
    """~1000 emails forwarded inside each other raised RecursionError (only OSError was caught): the email stayed in
    the folder and stopped every later check, also for the good emails next to it."""
    (tmp_path / "a deep.eml").write_bytes(nested_email(1000))
    (tmp_path / "b good.eml").write_bytes(_email().as_bytes())
    (tmp_path / "c huge.eml").write_bytes(b"x" * 3_000_000)
    _stamped_just_after_the_clock(tmp_path)  # as Windows' coarser clock can give them (B-2997)
    later = time.time() + 10 * CUT_OFF_SECONDS  # a pick-up well after an unreadable email's wait (B-2997)
    with patch("ap_coder.intake.mailbox.MAX_EMAIL_BYTES", 2_000_000):  # a smaller limit than the real one, for the test
        deep, good, huge = unpack_folder(tmp_path, now=later)
    assert deep.error.startswith("could not be read") and "forwarded inside each other" in deep.error
    assert "larger than" in huge.error and good.error == "" and len(good.saved) == 2
    assert {p.name for p in (tmp_path / "emails" / "could not read").iterdir()} == {"a deep.eml", "c huge.eml"}
    assert emails_in(tmp_path) == [] and unpack_folder(tmp_path, now=later) == []  # nothing left to fail again


def _stamped_just_after_the_clock(folder):
    """Each file's time a few milliseconds after ``time.time()``, as Windows' coarser clock (Python 3.12) gives a file
    just written: a pick-up "a minute later" by the clock is then a little under a minute after it (B-2997)."""
    import os

    ahead = time.time() + 0.02
    for path in folder.iterdir():
        os.utime(path, (ahead, ahead))


def test_any_other_error_in_one_email_is_filed_away_too(tmp_path):
    (tmp_path / "odd.eml").write_bytes(_email().as_bytes())
    _stamped_just_after_the_clock(tmp_path)
    with patch("ap_coder.intake.mailbox.read_eml", side_effect=LookupError("unknown encoding")):
        (odd,) = unpack_folder(tmp_path, now=time.time() + 10 * CUT_OFF_SECONDS)
    assert odd.error == "could not be read: it is damaged (LookupError)"
    assert (tmp_path / "emails" / "could not read" / "odd.eml").exists()


def test_long_attachment_names_are_shortened_keeping_the_extension():
    assert safe_name("a" * 300 + ".pdf") == "a" * 76 + ".pdf"
    cjk = safe_name("发票" * 45 + ".pdf")
    assert cjk.endswith(".pdf") and len(cjk.encode()) <= 200


def test_a_long_chinese_email_and_attachment_name_still_fit_one_file_name(tmp_path):
    """Each part was capped, but "<email name> - <attachment name>" was not: 259 bytes, over the 255 a Mac or Linux
    file name may hold, so the email was retried on every check and its invoice never saved."""
    m = EmailMessage()
    m["Subject"] = "发票"
    m.set_content("x")
    m.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="发票" * 28 + ".pdf")
    path = tmp_path / ("供应商" * 14 + ".eml")
    path.write_bytes(m.as_bytes())
    (saved,) = unpack(path).saved
    assert saved.exists() and saved.suffix == ".pdf" and len(saved.name.encode()) <= 200


def test_an_email_that_cannot_be_moved_is_logged_once(tmp_path):
    """An email open in Outlook stays in the folder and is sorted again at the next check: it is logged once it has
    moved, not once per check."""
    from ap_coder.core.store import Store
    from ap_coder.intake import inbox
    from ap_coder.intake.mailbox import triage_log

    store = Store(tmp_path / "a.db")
    path = tmp_path / "locked.eml"
    path.write_bytes(_email().as_bytes())
    with patch("pathlib.Path.replace", side_effect=PermissionError("open in Outlook")):
        for _ in range(3):
            result = unpack(path)
            inbox.log_sorted(store, result)
    assert path.exists() and len(result.saved) == 2 and triage_log(tmp_path) == [] and store.events() == []
    result = unpack(path)  # closed in Outlook: it moves, and is logged
    inbox.log_sorted(store, result)
    assert not path.exists() and len(triage_log(tmp_path)) == 1 and len(store.events()) == 1


def test_an_email_stamped_in_the_future_is_unpacked(tmp_path):
    """Its time ahead of the clock (a ZIP made in a time zone ahead, a scanner's fast clock): not "still copying"."""
    import os

    path = tmp_path / "ahead.eml"
    path.write_bytes(_email().as_bytes())
    os.utime(path, (time.time() + 3600, time.time() + 3600))
    (result,) = unpack_folder(tmp_path)
    assert len(result.saved) == 2


def test_an_email_of_thousands_of_tiny_parts_is_refused_before_it_is_parsed():
    """Parsing costs about 86 µs a part, all before the 500-part cap: 100 MB of tiny parts would take minutes."""
    import pytest

    from ap_coder.intake.mailbox import UnreadableEmail, read_eml

    parts = "".join("--b\nContent-Type: text/plain\n\nx\n" for _ in range(6000))
    raw = f'From: a@b.example\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="b"\n\n{parts}--b--\n'
    with patch("email.message_from_bytes", side_effect=AssertionError("parsed")), pytest.raises(UnreadableEmail):
        read_eml(raw.encode())


def test_an_email_forwarded_inside_itself_a_thousand_times_is_refused_before_it_is_parsed():
    """B-128: the parser recurses once a forwarded layer, so the old guard (catch RecursionError) let Python reach its
    recursion limit; an object freed at that depth then failed in its own clean-up (CI, Python 3.13)."""
    import pytest

    from ap_coder.mailbox import UnreadableEmail, read_eml

    raw = "From: a@b.example\nMIME-Version: 1.0\n"
    for _ in range(1000):
        raw += "Content-Type: message/rfc822\n\nFrom: a@b.example\nMIME-Version: 1.0\n"
    raw += "Content-Type: text/plain\n\nhi\n"
    with patch("email.message_from_bytes", side_effect=AssertionError("parsed")), pytest.raises(UnreadableEmail):
        read_eml(raw.encode())


def _three_invoices() -> bytes:
    from tests.pdfs import pdf_bytes

    m = EmailMessage()
    m["Subject"], m["From"] = "Invoices for October", "ar@northwind.example"
    m.set_content("Please find our three invoices attached.")
    for n in (1, 2, 3):
        m.add_attachment(pdf_bytes("Northwind Supplies", "INVOICE", f"Invoice No. INV-44{n}", "Total 105.00"),
                         maintype="application", subtype="pdf", filename=f"INV-44{n}.pdf")  # fmt: skip
    return m.as_bytes()


def test_a_saved_email_still_being_copied_is_left_for_later_never_filed_as_done(tmp_path):
    """B-2976: an email whose copy stalled past SETTLE_SECONDS (a slow network share) was unpacked as far as it was
    written and moved to emails/ as sorted: the invoices after the cut were never read, and nothing said so. One whose
    end is missing (no closing MIME boundary), changed in the last minute, waits for the next pick-up; one cut off for
    longer is unpacked and waits for a person; one still growing as it is read waits too."""
    import os

    from ap_coder.bench.msgwriter import Attachment, Message, build_msg

    raw = _three_invoices()
    path = tmp_path / "Invoices for October.eml"
    path.write_bytes(raw[: raw.rfind(b"\n--", 0, raw.index(b"INV-442.pdf"))])  # copied up to the second invoice
    stalled = time.time() - 10
    os.utime(path, (stalled, stalled))
    assert unpack_folder(tmp_path) == [] and emails_in(tmp_path) == [path]
    assert not list(tmp_path.glob("*.pdf"))  # nothing taken out of it yet
    path.write_bytes(raw)  # the copy finished
    os.utime(path, (stalled, stalled))
    (whole,) = unpack_folder(tmp_path)
    assert [p.name for p in whole.saved] == [f"Invoices for October - INV-44{n}.pdf" for n in (1, 2, 3)]
    assert not whole.triage.needs_person

    cut = tmp_path / "cut.eml"  # cut off for good (a copy that died): read as far as it goes, and a person told
    cut.write_bytes(raw[: len(raw) // 2])
    (half,) = unpack_folder(tmp_path, now=time.time() + 120)
    assert half.triage.needs_person and "end of the email" in " ".join(half.triage.reasons)
    assert (tmp_path / "emails" / "needs a person" / "cut.eml").exists()

    msg = tmp_path / "Invoices.msg"  # an Outlook email cut off reads as damaged: it waits as well
    msg.write_bytes(build_msg(Message(subject="Invoices", attachments=[Attachment("INV-441.pdf", raw[:4000])]))[:3000])
    os.utime(msg, (stalled, stalled))
    assert unpack_folder(tmp_path) == [] and emails_in(tmp_path) == [msg]
    (damaged,) = unpack_folder(tmp_path, now=time.time() + 120)
    assert damaged.error.startswith("could not be read")

    growing = tmp_path / "growing.eml"
    growing.write_bytes(raw)
    os.utime(growing, (stalled, stalled))
    real = Path.read_bytes

    def read_while_written(self):
        data = real(self)
        if self == growing:
            with open(self, "ab") as fh:
                fh.write(b"more")
        return data

    with patch("pathlib.Path.read_bytes", read_while_written):
        assert unpack_folder(tmp_path) == [] and emails_in(tmp_path) == [growing]


def test_given_a_list_unpack_folder_collects_the_emails_it_could_not_open_and_returns_what_it_did_without(tmp_path):
    """The folder watcher's problems log counts the saved emails that stay locked (open in Outlook): ``locked`` gets
    each one skipped on an OSError; one still being saved is not locked, and what is returned is as without it."""
    from ap_coder.intake import mailbox

    for name in ("good.eml", "locked.msg", "saving.eml", "damaged.eml"):
        (tmp_path / name).write_bytes(_email().as_bytes())

    def unpack(path, folder=None, now=None):
        if path.name == "locked.msg":
            raise PermissionError(13, "The process cannot access the file", str(path))
        if path.name == "saving.eml":
            raise mailbox.StillBeingSaved(f"{path.name} is still being saved")
        if path.name == "damaged.eml":
            raise ValueError("not an email")
        return mailbox.Unpacked(path.name, "Invoice INV-1")

    later, locked = time.time() + 60, []
    with patch.object(mailbox, "unpack", unpack), patch.object(mailbox, "_unreadable", lambda p, f, e: p.name):
        without = unpack_folder(tmp_path, now=later)
        assert unpack_folder(tmp_path, now=later, locked=locked) == without
        assert unpack_folder(tmp_path, now=later, locked=None) == without
    assert without == ["damaged.eml", mailbox.Unpacked("good.eml", "Invoice INV-1")]
    assert locked == [tmp_path / "locked.msg"]


def _photo() -> bytes:
    """A phone's photo of an invoice (a JPEG, about 60 KB: no logo)."""
    import io

    from PIL import Image, ImageDraw

    page = Image.new("RGB", (1200, 1600), "white")
    draw = ImageDraw.Draw(page)
    for y in range(80, 1500, 40):
        draw.text((80, y), f"Northgate Supply Ltd  INVOICE NG-4521  line {y}  12.50", fill="black")
    out = io.BytesIO()
    page.save(out, "JPEG", quality=90)
    return out.getvalue()


def test_a_photo_named_as_a_pdf_in_an_email_goes_to_the_review_queue_as_in_the_invoices_folder(tmp_path):
    """A photo of an invoice emailed under a ".pdf" name was left out as "named as a PDF but is not one", not saved
    beside the email, and the email waited for a person, though the same file dropped in the folder is read as the
    picture it is (B-260). It is kept under its real kind, so it goes to the review queue (B-3848)."""
    photo = _photo()
    assert len(photo) > 15_000
    m = EmailMessage()
    m["Subject"] = "Invoice NG-4521"
    m["From"] = "ar@northgate.example"
    m.set_content("Please find invoice NG-4521 attached.")
    m.add_attachment(photo, maintype="application", subtype="pdf", filename="NG-4521.pdf")
    (tmp_path / "Invoice NG-4521.eml").write_bytes(m.as_bytes())
    result = unpack(tmp_path / "Invoice NG-4521.eml")
    assert result.skipped == [] and result.held == []
    assert [p.name for p in result.saved] == ["Invoice NG-4521 - NG-4521.jpg"]
    assert result.saved[0].parent == tmp_path and result.saved[0].read_bytes() == photo
    assert not result.triage.needs_person and (tmp_path / "emails" / "Invoice NG-4521.eml").exists()


def test_each_kind_of_picture_named_as_a_pdf_is_kept_as_what_it_is_and_small_ones_web_pages_and_text_are_not():
    """B-3848: a picture of each kind AP Coder reads, sent with a ".pdf" name, is kept under its own
    extension; a scan (TIFF) however small, but a small or inline one of another kind is left out for a person
    (B-3880), as is a web page or text with a ".pdf" name."""
    pad = b"0" * 40_000
    pictures = {"jpg": b"\xff\xd8\xff\xe0" + pad, "png": b"\x89PNG\r\n\x1a\n" + pad, "tif": b"II*\x00" + pad,
                "bmp": b"BM" + bytes(12) + (40).to_bytes(4, "little") + pad, "gif": b"GIF89a" + pad,
                "webp": b"RIFF\x00\x00\x00\x00WEBPVP8 " + pad, "heic": b"\x00\x00\x00\x18ftypheic" + pad}  # fmt: skip
    m = EmailMessage()
    m["Subject"] = "Invoices"
    m.set_content("Attached.")
    for kind, content in pictures.items():
        m.add_attachment(content, maintype="application", subtype="pdf", filename=f"scan {kind}.pdf")
    m.add_attachment(b"\x89PNG\r\n\x1a\n" + b"0" * 400, maintype="image", subtype="png", filename="logo.pdf")
    m.add_attachment(b"\xff\xd8\xff\xe0" + pad, maintype="image", subtype="jpeg", filename="sign.pdf",
                     cid="<sign>", disposition="inline")  # fmt: skip
    m.add_attachment(b"II*\x00" + b"0" * 400, maintype="application", subtype="pdf", filename="fax.pdf")
    m.add_attachment(b"<!DOCTYPE html><html><body>Sign in</body></html>", maintype="application", subtype="pdf",
                     filename="portal.pdf")  # fmt: skip
    m.add_attachment(b"Invoice INV-1 total 12.50", maintype="application", subtype="pdf", filename="notes.pdf")
    mail = read_eml(m.as_bytes())
    assert [n for n, _ in mail.found] == [f"scan {kind}.{kind}" for kind in pictures] + ["fax.tif"]
    assert mail.skipped == [
        "logo.pdf (named as a PDF but is not one)",
        "sign.pdf (named as a PDF but is not one)",
        "portal.pdf (named as a PDF but is not one)",
        "notes.pdf (named as a PDF but is not one)",
    ]


def test_text_named_as_a_pdf_that_starts_with_bm_is_still_left_out_for_a_person_not_taken_for_a_bmp_logo():
    """B-3848 kept a picture named as a PDF by its first bytes; a BMP's are only "BM", which starts many a text
    ("BM-77 remittance"), so a short text named .pdf was left out as a logo with no person told, a long one saved as a
    picture no reader opens. Only a BMP with its own header after "BM" is a picture (B-3858)."""
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(out, "BMP")
    m = EmailMessage()
    m["Subject"] = "Invoice INV-77"
    m.set_content("Attached.")
    m.add_attachment(b"%PDF-1.4 invoice", maintype="application", subtype="pdf", filename="INV-77.pdf")
    m.add_attachment(b"BM-77 remittance: invoice INV-77", maintype="application", subtype="pdf", filename="note.pdf")
    m.add_attachment(b"BM shipment 78: INV-78 " * 1000, maintype="application", subtype="pdf", filename="78.pdf")
    m.add_attachment(out.getvalue(), maintype="application", subtype="pdf", filename="scan.pdf")
    mail = read_eml(m.as_bytes())
    assert [n for n, _ in mail.found] == ["INV-77.pdf", "scan.bmp"]
    assert mail.skipped == ["note.pdf (named as a PDF but is not one)", "78.pdf (named as a PDF but is not one)"]
    assert mail.left_out == mail.skipped  # the email waits for a person, as before B-3848


@pytest.mark.parametrize("inline", [False, True])
def test_a_small_picture_named_as_a_pdf_is_left_out_for_a_person_not_taken_for_a_logo(tmp_path, inline):
    """B-3880: a small scan of an invoice (black and white: 5 KB) or an inline photo of one, sent as "INV-78.pdf"
    beside another invoice, was left out as a logo with nobody told, where before B-3848 the email waited for a person.
    No logo is named .pdf."""
    import io

    from PIL import Image, ImageDraw

    page = Image.new("1", (1700, 2200), 1)
    ImageDraw.Draw(page).text((80, 80), "INVOICE INV-78  TOTAL 50.00", fill=0)
    out = io.BytesIO()
    page.save(out, "PNG")
    content = _photo() if inline else out.getvalue()
    assert (len(content) > 15_000) == inline
    m = EmailMessage()
    m["Subject"] = "Invoices"
    m.set_content("Attached.")
    m.add_attachment(b"%PDF-1.4 invoice", maintype="application", subtype="pdf", filename="INV-77.pdf")
    as_inline = {"cid": "<page>", "disposition": "inline"} if inline else {}
    m.add_attachment(content, maintype="application", subtype="pdf", filename="INV-78.pdf", **as_inline)
    (tmp_path / "two.eml").write_bytes(m.as_bytes())
    result = unpack(tmp_path / "two.eml")
    assert [p.name for p in result.saved] == ["two - INV-77.pdf"]
    assert result.triage.left_out == ["INV-78.pdf (named as a PDF but is not one)"] and result.triage.needs_person
