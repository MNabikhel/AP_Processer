"""Outlook .msg emails and email triage: every email from the AP mailbox sorted, no invoice ever lost.

The triage cases here are written by hand, apart from the benchmark's generated emails (``bench triage``), and aim
at the mistakes that would lose an invoice: a bill that calls itself a statement, an invoice that mentions a quote,
a scan with nothing to read, a bank-detail change hidden in an invoice's footer."""

from __future__ import annotations

import json
import time
from email.message import EmailMessage
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import pytest

from ap_coder.bench.msgwriter import Attachment, Message, build_msg
from ap_coder.core.store import Store, load_sample_setup
from ap_coder.intake import inbox, triage
from ap_coder.intake.mailbox import (
    ATTACHED_CUT_OFF,
    PERSON_FOLDER,
    SIGNED_NOTHING,
    SMIME,
    STATEMENTS_FOLDER,
    read_eml,
    read_msg_mail,
    triage_log,
    unpack,
    unpack_folder,
)
from ap_coder.intake.msgfile import MsgError, read_msg
from tests.conftest import fill_from
from tests.pdfs import pdf_bytes as _pdf
from tests.webclient import client_for, follow, post

INVOICE = _pdf("Northwind Supplies", "INVOICE", "Invoice No. INV-4471", "Subtotal 100.00", "GST 5.00", "Total 105.00")
STATEMENT = _pdf("Northwind Supplies", "STATEMENT OF ACCOUNT", "Invoice INV-4471 105.00", "Invoice INV-4502 88.10",
                 "Invoice INV-4519 12.00", "Current 31-60 61-90 Over 90")  # fmt: skip
QUOTE = _pdf("Northwind Supplies", "QUOTATION", "Valid for 30 days", "Rebar 15M 40 1,200.00")
LOGO = b"\x89PNG\r\n\x1a\n" + b"0" * 4000


def _kind(subject: str, body: str, *docs: tuple[str, bytes]) -> triage.EmailTriage:
    return triage.classify_email(subject, body, [triage.document_for(n, c) for n, c in docs])


# --- .msg -------------------------------------------------------------------------------------------------------


def test_a_msg_email_is_read_like_an_eml(tmp_path):
    inner = Message(subject="Fwd: older invoice", body="see below", attachments=[Attachment("INV-0.pdf", INVOICE)])
    msg = Message(subject="Invoice INV-4471", sender_name="Northwind AR", sender_email="ar@northwind.example",
                  body="Please find our invoice attached.",
                  attachments=[Attachment("INV-4471.pdf", INVOICE),
                               Attachment("image001.png", LOGO, "image/png", "logo"),
                               Attachment("terms.docx", b"PK doc", "application/msword")],
                  attached_emails=[inner])  # fmt: skip
    mail = read_msg_mail(build_msg(msg))
    assert mail.subject == "Invoice INV-4471" and mail.sender == "Northwind AR <ar@northwind.example>"
    assert "invoice attached" in mail.body
    assert [n for n, _ in mail.found] == ["INV-4471.pdf", "INV-0.pdf"]  # the forwarded email's invoice too
    assert dict(mail.found)["INV-4471.pdf"] == INVOICE
    assert any("image001.png" in s and "logo" in s for s in mail.skipped)  # the signature logo
    assert any("terms.docx" in s for s in mail.skipped)

    path = tmp_path / "Invoice from Northwind.msg"
    path.write_bytes(build_msg(msg))
    result = unpack(path)
    assert [p.name for p in result.saved] == [
        "Invoice from Northwind - INV-4471.pdf",
        "Invoice from Northwind - INV-0.pdf",
    ]
    # terms.docx is not read: the email waits for a person, in case it is an invoice (B-140)
    assert (tmp_path / "emails" / PERSON_FOLDER / "Invoice from Northwind.msg").exists()
    assert result.triage.kind == triage.INVOICE and any("terms.docx" in r for r in result.triage.reasons)


def _signed_invoice_email() -> bytes:
    """The multipart/signed MIME entity of a signed email: its words and invoice, then the signature (made up)."""
    content = EmailMessage()
    content.set_content("Please find invoice INV-4471 attached.")
    content.add_attachment(INVOICE, maintype="application", subtype="pdf", filename="INV-4471.pdf")
    signed = MIMEMultipart("signed", protocol="application/pkcs7-signature", micalg="sha-256")
    signed.attach(content)
    sig = MIMEApplication(b"0\x82\x01\x00 made-up signature", "pkcs7-signature", name="smime.p7s")
    sig.add_header("Content-Disposition", "attachment", filename="smime.p7s")
    signed.attach(sig)
    return signed.as_bytes()


@pytest.mark.parametrize("name", ["SMIME.p7m", "SMIME.txt", ""])
def test_a_signed_msg_gives_its_invoice_as_the_same_eml_does(tmp_path, name):
    # Classic Outlook keeps a signed email (S/MIME, clear-signed) as one attachment of MIME type multipart/signed
    # holding the whole signed email, named SMIME.p7m, SMIME.txt or nothing ([MS-OXOSMIME] 2.1.3.1; B-3823).
    entity = _signed_invoice_email()
    eml = b"Subject: Invoice INV-4471\r\nFrom: ar@northwind.example\r\nMIME-Version: 1.0\r\n" + entity
    assert [n for n, _ in read_eml(eml).found] == ["INV-4471.pdf"]
    signed = Attachment(name, entity, "multipart/signed")
    msg = build_msg(Message(subject="Invoice INV-4471", sender_email="ar@northwind.example",
                            body="Please find invoice INV-4471 attached.", attachments=[signed]))  # fmt: skip
    mail = read_msg_mail(msg)
    assert [n for n, _ in mail.found] == ["INV-4471.pdf"] and dict(mail.found)["INV-4471.pdf"] == INVOICE
    assert mail.left_out == []  # the signature is skipped, as in the .eml
    (tmp_path / "Invoice INV-4471.msg").write_bytes(msg)
    result = unpack(tmp_path / "Invoice INV-4471.msg")
    assert [p.name for p in result.saved] == ["Invoice INV-4471 - INV-4471.pdf"]
    assert result.triage.kind == triage.INVOICE and not result.triage.left_out


@pytest.mark.parametrize("mime", ["application/pkcs7-mime", "application/x-pkcs7-mime", "application/octet-stream"])
def test_a_signed_or_encrypted_msg_that_cannot_be_opened_waits_for_a_person_saying_why(tmp_path, mime):
    # Signed in one piece (opaque) or encrypted: the email is inside a CMS file, smime.p7m, which is not MIME. An
    # attachment merely named smime.p7m is not opened as an email either, even when its bytes look like one.
    data = _signed_invoice_email() if mime == "application/octet-stream" else b"0\x82\x05\x00 made-up CMS data"
    msg = build_msg(Message(subject="Invoice INV-4471", sender_email="ar@northwind.example", body="Encrypted.",
                            attachments=[Attachment("smime.p7m", data, mime)]))  # fmt: skip
    mail = read_msg_mail(msg)
    assert mail.found == [] and mail.left_out == [f"smime.p7m {SMIME}"]
    (tmp_path / "Invoice INV-4471.msg").write_bytes(msg)
    result = unpack(tmp_path / "Invoice INV-4471.msg")
    assert result.saved == [] and (tmp_path / "emails" / PERSON_FOLDER / "Invoice INV-4471.msg").exists()
    assert any("signed or encrypted" in r and "added by hand" in r for r in result.triage.reasons)


def test_an_attachment_typed_multipart_signed_that_is_not_a_signed_email_is_kept_as_a_file_is(tmp_path):
    # Only bytes that are a signed email themselves (their own Content-Type multipart/signed, with a boundary) are
    # opened as one: a PDF so typed is still the invoice, and anything else so typed still waits for a person, never
    # read as an email with nothing attached (B-3831).
    def msg(*attachments):
        return build_msg(Message(subject="Invoice INV-4471", sender_email="ar@northwind.example",
                                 body="See attached.", attachments=list(attachments)))  # fmt: skip

    pdf = read_msg_mail(msg(Attachment("INV-4471.pdf", INVOICE, "multipart/signed")))
    assert [n for n, _ in pdf.found] == ["INV-4471.pdf"] and pdf.left_out == []
    headerless = _signed_invoice_email().split(b"\n\n", 1)[1]  # the signed email without its own headers
    for name, data in [("SMIME.p7m", headerless), ("SMIME.txt", b"\x00\x01 not an email"), ("", b"")]:
        mail = read_msg_mail(msg(Attachment(name, data, "multipart/signed")))
        assert mail.found == [] and mail.left_out == [f"{name or 'an unnamed attachment'} {SMIME}"], name
    (tmp_path / "Invoice INV-4471.msg").write_bytes(msg(Attachment("SMIME.p7m", headerless, "multipart/signed")))
    result = unpack(tmp_path / "Invoice INV-4471.msg")
    assert (tmp_path / "emails" / PERSON_FOLDER / "Invoice INV-4471.msg").exists()
    assert not any("has none attached" in r for r in result.triage.reasons), result.triage.reasons
    assert any("signed or encrypted" in r and "added by hand" in r for r in result.triage.reasons)


def test_a_signed_attachment_whose_header_cannot_be_read_does_not_make_the_msg_unreadable(tmp_path):
    # Its own Content-Type names a boundary in a character set Python cannot decode it from ("idna", "undefined"):
    # the attachment waits for a person, and the invoice beside it is still read, as before B-3823 (B-3846).
    for charset in ("idna", "undefined"):
        odd = f"Content-Type: multipart/signed; boundary*={charset}''abc\r\n\r\nmade up".encode()
        signed = Attachment("SMIME.p7m", odd, "multipart/signed")
        msg = build_msg(Message(subject="Invoice INV-4471", sender_email="ar@northwind.example", body="See attached.",
                                attachments=[Attachment("INV-4471.pdf", INVOICE), signed]))  # fmt: skip
        mail = read_msg_mail(msg)
        assert [n for n, _ in mail.found] == ["INV-4471.pdf"] and mail.left_out == [f"SMIME.p7m {SMIME}"], charset
        (tmp_path / f"{charset}.msg").write_bytes(msg)
        result = unpack(tmp_path / f"{charset}.msg")
        assert not result.error and [p.name for p in result.saved] == [f"{charset} - INV-4471.pdf"], result.error


def test_a_signed_msg_whose_signed_email_is_cut_off_waits_for_a_person_as_the_same_eml_does(tmp_path):
    # The attachment is the whole signed email: its end missing is the email's own, so the part of the invoice it holds
    # is not queued as if whole (B-2976), as the same email saved as .eml is not (B-3846).
    entity = _signed_invoice_email()
    entity = entity[: entity.index(b"smime.p7s")]  # cut before the signature, after the invoice
    eml = b"Subject: Invoice INV-4471\r\nFrom: ar@northwind.example\r\nMIME-Version: 1.0\r\n" + entity
    msg = build_msg(Message(subject="Invoice INV-4471", sender_email="ar@northwind.example", body="See attached.",
                            attachments=[Attachment("SMIME.p7m", entity, "multipart/signed")]))  # fmt: skip
    assert read_eml(eml).cut_off and read_msg_mail(msg).cut_off
    (tmp_path / "a.eml").write_bytes(eml)
    (tmp_path / "a.msg").write_bytes(msg)
    as_eml, as_msg = unpack(tmp_path / "a.eml"), unpack(tmp_path / "a.msg")
    assert as_msg.triage.left_out == as_eml.triage.left_out != []
    assert as_msg.triage.kind == as_eml.triage.kind
    person = tmp_path / "emails" / PERSON_FOLDER
    assert (person / "a.msg").exists() and (person / "a.eml").exists()


@pytest.mark.parametrize("outer", ["msg", "eml"])
def test_a_forwarded_msg_whose_signed_email_is_cut_off_waits_for_a_person(tmp_path, outer):
    # The signed .msg attached to another email: its signed email's end is missing and with it a second invoice, so a
    # person is told, never the first invoice queued and the email filed as done (B-3884).
    entity = _signed_invoice_email()
    entity = entity[: entity.rindex(b"\n--", 0, entity.index(b"smime.p7s"))]  # cut where a next part would start
    inner = build_msg(Message(subject="Invoice INV-4471", sender_email="ar@northwind.example", body="See attached.",
                              attachments=[Attachment("SMIME.p7m", entity, "multipart/signed")]))  # fmt: skip
    if outer == "msg":
        raw = build_msg(Message(subject="Fwd: Invoice INV-4471", sender_email="pm@acme.example", body="For AP.",
                                attachments=[Attachment("Invoice.msg", inner)]))  # fmt: skip
    else:
        email = EmailMessage()
        email["Subject"], email["From"] = "Fwd: Invoice INV-4471", "pm@acme.example"
        email.set_content("For AP.")
        email.add_attachment(inner, maintype="application", subtype="vnd.ms-outlook", filename="Invoice.msg")
        raw = email.as_bytes()
    (tmp_path / f"fwd.{outer}").write_bytes(raw)
    result = unpack(tmp_path / f"fwd.{outer}")
    assert [p.name for p in result.saved] == ["fwd - INV-4471.pdf"]
    assert result.triage.needs_person and (tmp_path / "emails" / PERSON_FOLDER / f"fwd.{outer}").exists()
    assert result.triage.left_out == [f"Invoice.msg {ATTACHED_CUT_OFF}"]


def test_a_signed_email_that_gives_no_invoice_still_waits_for_a_person_beside_another_attachment(tmp_path):
    # Read, but nothing came out of it (its parts can't be told apart, cut before its first part, words only): with an
    # invoice beside it the email was filed as done and nobody told, where before B-3823 a person was (B-3878).
    entity = _signed_invoice_email()
    head, rest = entity.split(b"\n\n", 1)
    no_parts = head + b"\n\n" + rest.replace(b"--=", b"--x")  # (its boundary line never comes)
    words = MIMEMultipart("signed", protocol="application/pkcs7-signature")
    words.attach(MIMEText("Invoice INV-4472: total 99.00, due in 30 days."))
    for i, data in enumerate([no_parts, head + b"\n\n", words.as_bytes()]):
        msg = build_msg(Message(subject="Invoice INV-4471", sender_email="ar@northwind.example", body="See attached.",
                                attachments=[Attachment("INV-4471.pdf", INVOICE),
                                             Attachment("smime.p7m", data, "multipart/signed")]))  # fmt: skip
        assert read_msg_mail(msg).left_out == [f"smime.p7m {SIGNED_NOTHING}"], i
        (tmp_path / f"{i}.msg").write_bytes(msg)
        result = unpack(tmp_path / f"{i}.msg")
        assert [p.name for p in result.saved] == [f"{i} - INV-4471.pdf"] and result.triage.needs_person
        assert (tmp_path / "emails" / PERSON_FOLDER / f"{i}.msg").exists()


def test_a_large_attachment_outside_the_mini_stream(tmp_path):
    big = INVOICE + b"%" + b"x" * 200_000  # read through the file's own sectors, not the mini stream
    assert (
        read_msg(build_msg(Message(subject="big", attachments=[Attachment("big.pdf", big)]))).attachments[0].data == big
    )


@pytest.mark.parametrize("damage", ["not an ole file", "truncated", "loop"])
def test_a_damaged_msg_is_filed_away_with_the_reason(tmp_path, damage):
    raw = bytearray(build_msg(Message(subject="x", attachments=[Attachment("a.pdf", INVOICE)])))
    if damage == "not an ole file":
        raw = bytearray(b"From: x\n\nnot an outlook file at all" * 30)
    elif damage == "truncated":
        raw = raw[:1500]
    else:  # the directory's sector chain points at itself
        first_dir = int.from_bytes(raw[0x30:0x34], "little")
        fat_sector = int.from_bytes(raw[0x4C:0x50], "little")
        off = (fat_sector + 1) * 512 + first_dir * 4
        raw[off : off + 4] = first_dir.to_bytes(4, "little")
    with pytest.raises(MsgError):
        read_msg(bytes(raw)) if damage != "loop" else _read_all(bytes(raw))
    (tmp_path / "odd.msg").write_bytes(bytes(raw))
    (result,) = unpack_folder(tmp_path, now=time.time() + 600)  # well after an unreadable email's wait (B-2997)
    assert (
        result.error.startswith("could not be read") and (tmp_path / "emails" / "could not read" / "odd.msg").exists()
    )


def _read_all(raw: bytes) -> None:
    read_msg(raw)
    raise MsgError("read")  # a loop that was cut short still reads as a damaged file in unpack


def _entries_named(raw: bytes, name: str) -> list[int]:
    """The offsets of the directory entries called ``name`` in a .msg made by ``build_msg``."""
    key, out, at = name.encode("utf-16-le") + b"\x00\x00", [], 0
    while (at := raw.find(key, at)) != -1:
        out.append(at)
        at += 1
    return out


def test_attachments_sharing_one_stream_cannot_fill_the_memory():
    """Each stream is checked against the file's size, but many attachments can point at the same big stream: a
    small .msg must not read as many times its size."""
    big = INVOICE + b"%" + b"x" * 40_000
    small = [Attachment(f"s{n}.pdf", b"%PDF-1.4 s") for n in range(10)]
    raw = bytearray(build_msg(Message(subject="x", attachments=[Attachment("big.pdf", big), *small])))
    offsets = _entries_named(bytes(raw), "__substg1.0_37010102")
    sizes = {off: int.from_bytes(raw[off + 120 : off + 128], "little") for off in offsets}
    target = max(sizes, key=sizes.get)
    for off in offsets:  # every attachment's data now points at the big one's sectors
        raw[off + 116 : off + 128] = raw[target + 116 : target + 128]
    with pytest.raises(MsgError):
        read_msg(bytes(raw))


def test_a_directory_walk_reads_each_entry_once():
    """Storages that all claim the same chain of children: each entry belongs to one storage, so the walk stays as
    large as the directory instead of growing with its square."""
    from ap_coder.bench.msgwriter import _Node, compound_file
    from ap_coder.intake.msgfile import CompoundFile

    n = 200
    raw = bytearray(compound_file([_Node(f"s{i}") for i in range(n)] + [_Node(f"t{i}", b"x") for i in range(n)]))
    index = {e.name: i for i, e in enumerate(CompoundFile(bytes(raw)).entries)}
    at = {name: _entries_named(bytes(raw), name)[0] for name in index if name[:1] in "st"}
    free = (0xFFFFFFFF).to_bytes(4, "little")
    for i in range(n):  # t0 -> t1 -> ... as left siblings; every storage's child is t0
        nxt = index[f"t{i + 1}"].to_bytes(4, "little") if i + 1 < n else free
        raw[at[f"t{i}"] + 68 : at[f"t{i}"] + 76] = nxt + free
        raw[at[f"s{i}"] + 76 : at[f"s{i}"] + 80] = index["t0"].to_bytes(4, "little")
    cf = CompoundFile(bytes(raw))
    assert sum(len(e.children) for e in cf.entries) <= len(cf.entries)


def _renumbered(raw: bytes) -> bytes:
    """The same .msg with its directory entries in reverse order (the root stays first): a storage now comes before
    the storage that holds it. The file format puts no order on entries, so this is still a valid file."""
    from ap_coder.intake.msgfile import CompoundFile

    cf, out = CompoundFile(raw), bytearray(raw)
    sectors, s = [], int.from_bytes(raw[0x30:0x34], "little")
    while s not in (0xFFFFFFFE, 0xFFFFFFFF):
        sectors.append(s)
        s = cf.fat[s]
    slots = [(sec + 1) * cf.sector + k * 128 for sec in sectors for k in range(cf.sector // 128)]
    order = [0, *range(len(cf.entries) - 1, 0, -1)]  # new position -> old index
    new_of = {old: new for new, old in enumerate(order)}
    for new, old in enumerate(order):
        entry = bytearray(raw[slots[old] : slots[old] + 128])
        links = [int.from_bytes(entry[at : at + 4], "little") for at in (68, 72, 76)]
        entry[68:80] = b"".join(new_of.get(x, x).to_bytes(4, "little") for x in links)
        out[slots[new] : slots[new] + 128] = entry
    return bytes(out)


def test_the_order_of_directory_entries_never_drops_an_attachment():
    inner = Message(subject="Fwd", body="older", attachments=[Attachment("INV-0.pdf", INVOICE)])
    msg = Message(subject="Invoices", body="attached", attachments=[Attachment("INV-1.pdf", INVOICE)],
                  attached_emails=[inner])  # fmt: skip
    out = read_msg(_renumbered(build_msg(msg)))
    assert [a.name for a in out.attachments] == ["INV-1.pdf", "INV-0.pdf"] and "older" in out.body


# --- triage: no invoice lost --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "subject, doc",
    [
        ("Invoice", _pdf("ACME", "INVOICE 991", "Quote reference Q-5521", "Total 1,200.00")),  # a quote mentioned
        ("Your hydro bill", _pdf("City Hydro", "Billing statement", "Previous balance 120.00", "Billing period Sep",
                                 "Usage 400 kWh", "Amount due 98.40")),  # a utility "statement" is a bill
        ("Statement", _pdf("Atlas", "Statement date 2026-09-30", "INVOICE 12", "Amount due 50.00")),
        ("Scan", b"%PDF-1.4 a scan with no text layer"),  # nothing to read: the queue, never set aside
        ("", _pdf("ACME", "FACTURE no 55", "Total 10,00 $")),
        ("Packing slip and invoice", _pdf("ACME", "INVOICE 77", "Packing slip enclosed", "Total 80.00")),
        ("Order confirmation", _pdf("ACME", "Order 4471 confirmed", "Total 1,200.00")),  # says nothing: the queue
    ],
    ids=["Invoice", "Your hydro bill", "Statement", "Scan", "no subject", "Packing slip and invoice",
         "Order confirmation"],  # by subject: a PDF's bytes hold a new random ID each run
)  # fmt: skip
def test_anything_that_may_be_an_invoice_goes_to_the_queue(subject, doc):
    t = _kind(subject, "", ("doc.pdf", doc))
    assert [d.kind for _, d in t.documents] in (["invoice"], ["credit_note"]) and t.kind in triage.QUEUE_KINDS


def test_a_picture_or_a_scan_named_statement_still_goes_to_the_queue():
    t = _kind("Statement", "", ("statement.pdf", b"%PDF-1.4 scan"), ("photo.jpg", b"\xff\xd8\xff" + b"0" * 20_000))
    assert [d.kind for _, d in t.documents] == ["invoice", "invoice"]


@pytest.mark.parametrize("title", ["AVOIR", "Facture d'avoir", "Credit Invoice", "Avis de crédit", "Credit Note",
                                   "Note de crédit", "Credit Memo"])  # fmt: skip
def test_triage_and_capture_know_the_same_credit_note_titles(title):
    """Email triage and capture read a document's title from one list: a title triage sends to the queue as a credit
    note is a credit for capture too (its amounts posted negative, and a person applies it)."""
    from ap_coder.capture.reader import _CREDIT_TITLE as capture_title
    from ap_coder.capture.reader import plain

    doc = triage.Document("doc.pdf", f"{title}\nNo 55\nTotal 10,00")
    assert triage.classify_document(doc).kind == triage.CREDIT
    assert capture_title.match(plain(title))


def test_a_credit_memo_a_statement_lists_or_avoir_in_a_sentence_is_no_credit_note_title():
    rows = ["2026-09-01  Invoice INV-1001  500.00", "2026-09-05  Credit Memo CM-1002  -50.00",
            "2026-09-20  Invoice INV-1010  250.00", "2026-10-02  Invoice INV-1022  125.00"]  # fmt: skip
    head = "Northwind Supply Ltd.\nSTATEMENT OF ACCOUNT\nStatement date: 2026-10-31\n"
    statement = triage.Document("statement.pdf", head + "\n".join(rows) + "\nBalance due: 825.00")
    assert triage.classify_document(statement).kind == triage.STATEMENT
    # Its columns read apart, the credit memo starts a line of its own.
    columns = triage.Document("statement.pdf", head + "\n".join(x for r in rows for x in r.split("  ")))
    assert triage.classify_document(columns).kind == triage.STATEMENT
    thanks = "Plomberie Côté inc.\nMerci de nous avoir choisi pour vos travaux!\nMontant à payer : 114,98 $"
    assert triage.classify_document(triage.Document("doc.pdf", thanks)).kind == triage.INVOICE
    titled = "Plomberie Côté inc.\nFACTURE\nMerci de nous avoir choisi!\nNo de facture : F-1001"
    assert triage.classify_document(triage.Document("doc.pdf", titled)).kind == triage.INVOICE
    # A credit note titled so, or named so, is one still, whatever it lists.
    assert triage.classify_document(triage.Document("cm.pdf", "Northwind\nCREDIT MEMO CM-1002\n" + rows[0])).kind == (
        triage.CREDIT
    )
    assert triage.classify_document(triage.Document("Credit memo 12.pdf", "Northwind\nTotal -50.00")).kind == (
        triage.CREDIT
    )


@pytest.mark.parametrize(
    "text",
    [
        "Northwind Supply Ltd.      CREDIT MEMO\nCredit # CM-1002\nReturn of goods shipped on packing slip PS-5521\n"
        "Total credit -56.50",
        "Northwind Supply Ltd.   CREDIT MEMO\nRMA 5521 - Purchase order 4410\nTotal -56.50",
        "Northwind Supply Ltd.   Credit Note\nRe: order confirmation 4410\nTotal -56.50",
        "Northwind Supply Ltd. | Credit Note No. CN-55 | 2026-10-01\nTotal -56.50",
        "Page 1 of 1 Credit Memo\nNorthwind\nAmount -56.50",
        "Fournisseur Inc. NOTE DE CRÉDIT No 55\nTotal -56,50",
    ],
)
def test_a_credit_title_on_a_line_with_other_words_is_still_a_credit_note(text):
    """B-2494 read a credit title only at the start of a line: one beside the supplier's name was lost, and with a
    packing slip or an order mentioned the credit note was kept out of the queue."""
    assert triage.classify_document(triage.Document("scan0001.pdf", text)).kind == triage.CREDIT


@pytest.mark.parametrize(
    "name, lines",
    [
        ("BL-2026-114.pdf", ["Brightline IT Consulting Inc.", "INVOICE", "Invoice No: BL-2026-114",
                             "Invoice Date: 2026-10-31", "Bill To: Madeup Constructors Inc., 410 Elm Street",
                             "Professional services per Statement of Work SOW-7, October 2026", "Subtotal 4,000.00",
                             "GST 200.00", "Total 4,200.00"]),
        ("BL-2026-115.pdf", ["Brightline IT Consulting Inc.", "INVOICE", "Invoice No: BL-2026-115",
                             "Invoice Date: 2026-10-31", "Invoice Period: October 1-31, 2026",
                             "Services per Statement of Work SOW-7", "Total 4,200.00"]),
        ("R1686061.pdf", ["Larkspur Tax Advisors", "Invoice", "Invoice # R1686061", "Inv. Date 2026-04-30",
                          "Financial statement audit - interim 1,200.00",
                          "Year-end engagement - progress bill 2 800.00",
                          "Year-end engagement - progress bill 2 800.00",
                          "Year-end engagement - progress bill 2 800.00", "Total 3,600.00"]),
        ("F-2026-88.pdf", ["Conseils Brightline inc.", "FACTURE", "No de facture : F-2026-88",
                           "Date de facture : 2026-10-31", "Facturé à : Constructions Madeup inc., 410 rue Elm",
                           "Services selon le relevé des heures ci-joint", "Total 4 830,00 $"]),
        ("Statement of Work SOW-7.pdf", ["Brightline IT Consulting Inc.", "INVOICE", "Invoice No: BL-2026-116",
                                         "Invoice Date: 2026-10-31", "Bill To: Madeup Constructors Inc., 410 Elm",
                                         "Total 4,200.00"]),
    ],
    ids=["statement of work", "invoice period", "financial statement audit", "releve des heures", "file name"],
)  # fmt: skip
def test_an_invoice_that_mentions_a_statement_is_still_an_invoice(name, lines, tmp_path):
    """B-2975: an invoice titled INVOICE whose lines mention a "Statement of Work", a "financial statement" or a
    "relevé des heures" (or whose file name does), with its number, date and Bill To lines naming an invoice or a bill
    beside a digit, was filed under statements/ and never reached the review queue, no person told."""
    doc = triage.document_for(name, _pdf(*lines))
    assert triage.classify_document(doc).kind == triage.INVOICE
    _eml(tmp_path / "inv.eml", "Invoice", "Please find our invoice attached.", (name, _pdf(*lines)))
    result = unpack(tmp_path / "inv.eml")
    assert [p.name for p in result.saved] == [f"inv - {name}"] and result.statements == []


def test_kinds_in_english_and_french():
    assert _kind("Statement", "", ("soa.pdf", STATEMENT)).kind == triage.STATEMENT
    assert (
        _kind(
            "Relevé", "", ("releve.pdf", _pdf("RELEVÉ DE COMPTE", "Facture 1 10", "Facture 2 20", "Facture 3 5"))
        ).kind
        == "statement"
    )
    assert _kind("Avoir", "", ("nc.pdf", _pdf("NOTE DE CRÉDIT", "No 55", "Total -10,00"))).kind == triage.CREDIT
    assert _kind("Credit memo", "", ("cm.pdf", _pdf("CREDIT MEMO 12", "Total -50.00"))).kind == triage.CREDIT
    assert _kind("Rappel de paiement", "Votre facture 123 est en souffrance.").kind == triage.REMINDER
    assert _kind("PAST DUE", "Invoice 4471 is 45 days overdue.").kind == triage.REMINDER
    assert _kind("Quote", "", ("q.pdf", QUOTE)).kind == triage.NOT_FOR_AP
    assert _kind("Soumission", "", ("s.pdf", _pdf("SOUMISSION", "Valide 30 jours"))).kind == triage.NOT_FOR_AP
    auto = _kind("Automatic reply: Invoice attached", "I am out of the office. > Please find the invoice attached.")
    assert auto.kind == triage.NOT_FOR_AP and "automatic reply" in auto.reasons[0]
    portal = _kind("Your invoice is ready", "View it online at https://portal.example/inv/4471")
    assert portal.kind == triage.NOT_FOR_AP and "has none attached" in portal.reasons[0] and portal.needs_person


@pytest.mark.parametrize(
    "subject, body, docs",
    [
        ("Change of banking information", "Please update your records with our new banking information.", ()),
        ("Mise à jour", "Veuillez noter nos nouvelles coordonnées bancaires pour les paiements futurs.", ()),
        ("Invoice 4471", "Invoice attached. Please note our bank details have changed.", (("i.pdf", INVOICE),)),
        ("Invoice 4471", "", (("i.pdf", _pdf("INVOICE 4471", "Total 10.00", "Please note our new bank details:",
                                             "Transit 12345 Account 7654321")),)),  # in the invoice's footer
        ("Letter", "", (("l.pdf", _pdf("Notice", "Changement de coordonnées bancaires", "Compte 123")),)),
    ],
)  # fmt: skip
def test_every_bank_detail_change_is_flagged(subject, body, docs):
    t = _kind(subject, body, *docs)
    assert t.possible_fraud and t.needs_person and "bank details" in " ".join(t.reasons)
    for doc, dec in t.documents:  # an invoice in such an email is still read
        if b"INVOICE" in dict(docs)[doc.name]:
            assert dec.kind == triage.INVOICE


# A vendor's letter that asks, only after a long first part, to pay into a new account.
LETTER = _pdf("Northwind Supplies", "Dear accounts payable team,",
              *["Thank you for the years of working together on your projects in the region and the"] * 10,
              "From the first of next month please note our new bank details:",
              "Transit 12345 Institution 004 Account 7654321")  # fmt: skip
VOID_CHEQUE = _pdf("Northwind Supplies", "VOID CHEQUE", "Transit 12345 Institution 004 Account 7654321")


@pytest.mark.parametrize(
    "subject, body, docs",
    [
        ("Invoice 4471 and our new bank details", "Invoice attached.", (("i.pdf", INVOICE),)),  # the subject only
        ("For your records", "Please see attached.", (("new_bank_details.pdf",
                                                        _pdf("Northwind Supplies", "Transit 12345 Account 7654321")),)),
        ("A letter from Northwind Supplies", "Please read the letter attached.", (("letter.pdf", LETTER),)),
        ("For your records", "Please see attached.", (("scan0001.pdf", VOID_CHEQUE),)),
    ],
    ids=["in the subject", "in the file name", "far down a letter", "a void cheque"],
)  # fmt: skip
def test_a_bank_detail_change_is_flagged_wherever_it_is_said(subject, body, docs):
    """Said only in the subject, the file name, past a letter's first lines, or shown by a void cheque: still possible
    fraud, and the attachment that asks it is held for a person, never read as an invoice."""
    t = _kind(subject, body, *docs)
    assert t.possible_fraud and t.needs_person and "bank details" in " ".join(t.reasons)
    for doc, dec in t.documents:
        assert dec.kind == (triage.INVOICE if doc.name == "i.pdf" else triage.BANK_CHANGE)  # an invoice is still read


def test_a_reminder_with_the_invoice_attached_sends_the_invoice_to_the_queue():
    t = _kind("PAST DUE: invoice 4471", "Copy attached.", ("inv.pdf", INVOICE))
    assert t.kind == triage.INVOICE and t.documents[0][1].kind == triage.INVOICE
    assert "duplicate check" in t.reasons[0] and not t.needs_person


def test_a_spreadsheet_is_a_statement_only_when_it_says_so():
    sheet = b"Invoice,Amount,Balance\nINV-1,10,10\nINV-2,20,30\n"
    assert _kind("Statement of account", "", ("soa.csv", sheet)).kind == triage.STATEMENT
    other = _kind("Price list", "", ("prices.csv", b"Item,Price\nRebar,10\n"))
    assert other.kind == triage.NOT_FOR_AP and other.needs_person


def test_a_french_statement_csv_saved_by_excel_on_windows_is_a_statement():
    """Excel's "CSV (séparateur : point-virgule)" on Windows is Windows-1252: read as an imported CSV is (B-3824)."""
    rows = "Relevé de compte;;\nFacture;Date;Solde\nF-1001;2026-01-05;114,98\nF-1010;2026-01-19;57,49\n"
    for encoding in ("utf-8", "cp1252"):
        t = _kind("Northgate inc. - janvier", "Voir la pièce jointe.", ("Northgate_2026-01.csv", rows.encode(encoding)))
        assert (encoding, t.kind) == (encoding, triage.STATEMENT)
    # A UTF-8 file cut in the middle of a character at the 8,000 bytes read is still read as UTF-8.
    cut = ("x" * 7999 + "é;Solde\n").encode()
    assert triage.sheet_text("soa.csv", cut).endswith("x") and "\u00c3" not in triage.sheet_text("soa.csv", cut)
    assert triage.sheet_text("soa.csv", "Relevé de compte\n".encode()) == "Relevé de compte\n"


def test_a_utf8_csv_with_one_windows_1252_byte_keeps_its_utf8_words():
    """A UTF-8 export with one Windows-1252 name pasted in is not read all as Windows-1252: its UTF-8 words still say
    it is a statement, or asks to change bank details, as before B-3824 (B-3837)."""
    pasted = "Montréal\n".encode("cp1252")
    statement = "Relevé de compte;;\nFacture;Date;Solde\nF-1001;2026-01-05;114,98\n".encode() + pasted
    t = _kind("Northgate inc. - janvier", "Voir la pièce jointe.", ("Northgate_2026-01.csv", statement))
    assert t.kind == triage.STATEMENT
    bank = "Fournisseur;Note\nNorthgate;Nouvelles coordonnées bancaires ci-jointes\n".encode() + pasted
    t = _kind("Northgate inc.", "Voir la pièce jointe.", ("Northgate.csv", bank))
    assert t.possible_fraud and t.kind == triage.BANK_CHANGE
    # each byte UTF-8 can't read is read as Windows-1252; one Windows-1252 leaves undefined is left unread, as before
    assert triage.sheet_text("n.csv", "é;".encode() + "è\n".encode("cp1252") + b"\x81") == "é;è\n\ufffd"


def test_a_spreadsheet_that_unzips_to_far_more_is_not_opened(monkeypatch):
    """A small .xlsx can hold hundreds of MB of XML that openpyxl reads in full: its sizes are checked first."""
    import io
    import zipfile

    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.append(["Statement of account"])
    good = io.BytesIO()
    wb.save(good)
    assert "Statement of account" in triage.sheet_text("soa.xlsx", good.getvalue())
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z, zipfile.ZipFile(good) as src:
        for item in src.infolist():
            if item.filename != "xl/sharedStrings.xml":
                z.writestr(item, src.read(item))
        with z.open("xl/sharedStrings.xml", "w") as fh:
            for _ in range(25):  # about 25 MB once unzipped, from under 100 KB
                fh.write(b"<si><t>a</t></si>" * 60_000)
    assert len(bomb.getvalue()) < 200_000
    opened: list[int] = []

    def load_workbook(*args, **kwargs):
        opened.append(1)
        raise ValueError("opened")

    monkeypatch.setattr(openpyxl, "load_workbook", load_workbook)
    assert triage.sheet_text("soa.xlsx", bomb.getvalue()) == "" and opened == []


# --- where unpack puts things -------------------------------------------------------------------------------------


def _eml(path, subject, body, *attachments):
    m = EmailMessage()
    m["Subject"], m["From"] = subject, "ar@vendor.example"
    m.set_content(body)
    for name, content in attachments:
        sub = "pdf" if name.endswith(".pdf") else "octet-stream"
        m.add_attachment(content, maintype="application", subtype=sub, filename=name)
    path.write_bytes(m.as_bytes())
    return path


def test_unpack_sorts_attachments_and_logs_each_email(tmp_path):
    _eml(tmp_path / "a.eml", "Invoice and slip", "attached", ("inv.pdf", INVOICE), ("slip.pdf", _pdf("PACKING SLIP")))
    _eml(tmp_path / "b.eml", "Statement", "attached", ("soa.pdf", STATEMENT))
    _eml(tmp_path / "c.eml", "New bank details", "We have changed banks: please update your records.")
    a, b, c = unpack_folder(tmp_path, now=time.time() + 60)
    assert [p.name for p in a.saved] == ["a - inv.pdf"] and [p.parent.name for p in a.held] == [PERSON_FOLDER]
    assert [p.parent.name for p in b.statements] == [STATEMENTS_FOLDER] and b.saved == []
    assert c.triage.kind == triage.BANK_CHANGE and (tmp_path / "emails" / PERSON_FOLDER / "c.eml").exists()
    assert (tmp_path / "emails" / "b.eml").exists()  # nothing for a person: filed as before
    log = triage_log(tmp_path)
    assert [e["kind"] for e in log] == ["bank_change", "statement", "invoice"]  # newest first
    slip = log[2]["documents"][1]
    assert (slip["name"], slip["kind"], slip["file"]) == (
        "slip.pdf",
        "not_for_ap",
        "emails/needs a person/a - slip.pdf",
    )
    (tmp_path / "emails" / "triage.jsonl").open("a", encoding="utf-8").write("not json\n")  # a damaged line is skipped
    assert len(triage_log(tmp_path)) == 3


def test_a_bank_detail_letter_is_held_for_a_person_and_never_sent_to_the_review_queue(tmp_path):
    _eml(tmp_path / "v.eml", "For your records", "Please see attached.", ("scan0001.pdf", VOID_CHEQUE),
         ("letter.pdf", LETTER))  # fmt: skip
    (v,) = unpack_folder(tmp_path, now=time.time() + 60)
    assert v.triage.kind == triage.BANK_CHANGE and v.triage.possible_fraud
    assert v.saved == [] and [p.name for p in v.held] == ["v - scan0001.pdf", "v - letter.pdf"]
    assert {p.parent.name for p in v.held} == {PERSON_FOLDER}
    assert (tmp_path / "emails" / PERSON_FOLDER / "v.eml").exists()


def test_what_a_person_does_with_an_email_set_aside(tmp_path):
    store = Store(tmp_path / "ap.db")
    folder = tmp_path / "invoices"
    folder.mkdir()
    _eml(folder / "q.eml", "Quote for your project", "see attached", ("quote.pdf", QUOTE))
    _eml(folder / "x.eml", "New bank account", "Please note our new bank details.")
    unpack_folder(folder, now=time.time() + 60)
    rows = inbox.needs_person(store, folder)
    assert [r["kind"] for r in rows] == ["bank_change", "not_for_ap"]  # possible fraud first
    quote = rows[1]
    assert quote["docs"][0]["there"] and inbox.file_of(folder, quote["id"], -1).name == "q.eml"
    assert inbox.file_of(folder, quote["id"], 5) is None and inbox.file_of(folder, "nope", 0) is None
    moved = inbox.to_queue(store, folder, quote["id"], 0, "clerk")  # it is an invoice after all
    assert moved.parent == folder and moved.read_bytes() == QUOTE
    assert inbox.to_queue(store, folder, quote["id"], 0) is None  # already moved
    assert inbox.mark_done(store, folder, quote["id"], "clerk") and not inbox.mark_done(store, folder, "nope")
    assert [r["kind"] for r in inbox.needs_person(store, folder)] == ["bank_change"]
    actions = [e["action"] for e in store.events()]
    assert "email_triage_done" in actions and "email_attachment_to_queue" in actions


def test_an_open_email_stays_in_needs_a_person_however_many_were_sorted_after_it(tmp_path):
    store = Store(tmp_path / "ap.db")
    bank = {"id": "fraud01", "kind": "bank_change", "possible_fraud": True, "needs_person": True, "documents": []}
    newer = [{"id": f"inv{n}", "kind": "invoice", "needs_person": False, "documents": []} for n in range(6000)]
    (tmp_path / "emails").mkdir()
    (tmp_path / "emails" / "triage.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in [bank, *newer]), encoding="utf-8"
    )
    assert [r["id"] for r in inbox.needs_person(store, tmp_path)] == ["fraud01"]
    assert inbox.mark_done(store, tmp_path, "fraud01")  # and a person can still mark it done
    assert inbox.needs_person(store, tmp_path) == []


def test_a_path_in_the_log_never_leaves_the_invoices_folder(tmp_path):
    folder = tmp_path / "invoices"
    (folder / "emails").mkdir(parents=True)
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")
    entry = {"id": "abc", "needs_person": True, "email": "../secret.txt", "documents": [{"file": "../secret.txt"}]}
    (folder / "emails" / "triage.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
    assert inbox.file_of(folder, "abc", -1) is None and inbox.file_of(folder, "abc", 0) is None


# --- the dashboard ------------------------------------------------------------------------------------------------


def test_the_process_page_lists_emails_that_need_a_person(tmp_path):
    store = Store(tmp_path / "private" / "ap_coder.db")
    load_sample_setup(store)
    client = client_for(store)
    from ap_coder.web.core import invoice_dir

    folder = invoice_dir(store)
    folder.mkdir(parents=True, exist_ok=True)
    _eml(folder / "bank.eml", "Updated bank details", "Please update our EFT details: new account number below.")
    _eml(folder / "soa.eml", "Statement", "attached", ("soa.csv", b"Statement of account\nInvoice,Amount\nINV-1,10\n"))
    for p in folder.glob("*.eml"):
        unpack(p, folder)
    page = client.get("/process").text
    assert "Emails that need a person" in page and "Bank-detail change (possible fraud)" in page
    (row,) = inbox.needs_person(store, folder)
    assert client.get(f"/process/inbox/{row['id']}/file/-1").status_code == 200
    assert client.get("/process/inbox/nope/file/0").status_code == 404
    assert "Marked as dealt with" in follow(client, post(client, f"/process/inbox/{row['id']}/done"))
    assert "Emails that need a person" not in client.get("/process").text
    statements = client.get("/statements").text
    assert "Statements received by email" in statements and "soa.csv" in statements
    (st,) = inbox.statements(store, folder)
    answer = post(client, f"/statements/emailed/{st['id']}/{st['n']}", {"vendor": ""})
    assert answer.status_code == 200 and "/statements?" in answer.json()["redirect"]


def test_a_pdf_filed_as_a_statement_is_said_on_the_process_page_and_can_be_read_as_an_invoice(tmp_path):
    """B-2975: a PDF triage filed under statements/ was said only on the Statements page, with Open and Done: the
    process page now counts the statements received by email (a link to them), and a PDF one can be sent to the
    review queue from the Statements page, as an email set aside for a person can."""
    store = Store(tmp_path / "private" / "ap_coder.db")
    load_sample_setup(store)
    client = client_for(store)
    from ap_coder.web.core import invoice_dir

    folder = invoice_dir(store)
    folder.mkdir(parents=True, exist_ok=True)
    _eml(folder / "soa.eml", "Statement", "attached", ("soa.pdf", STATEMENT))
    unpack(folder / "soa.eml", folder)
    page = client.get("/process").text
    assert "1 statement received by email" in page and 'href="/statements#emailed"' in page
    (st,) = inbox.statements(store, folder)
    assert f'action="/process/inbox/{st["id"]}/to-queue/{st["n"]}"' in client.get("/statements").text
    assert "is in the invoices folder" in follow(client, post(client, f"/process/inbox/{st['id']}/to-queue/{st['n']}"))
    assert (folder / "soa - soa.pdf").is_file() and inbox.statements(store, folder) == []
    assert "statement received by email" not in client.get("/process").text


def test_an_emailed_statement_keeps_the_open_items_choice(store, setup_demo_template):
    """D-242: the Reconcile button of a statement received by email carries the page's open-items choice (a hidden
    field), forwarded to the statement's page as an upload's is; unticked, none."""
    fill_from(store, setup_demo_template)  # vendors: the button is shown only with some
    client = client_for(store)
    from ap_coder.web.core import invoice_dir

    folder = invoice_dir(store)
    folder.mkdir(parents=True, exist_ok=True)
    _eml(folder / "soa.eml", "Statement", "attached", ("soa.csv", b"Invoice,Amount\nINV-1,10\n"))
    unpack(folder / "soa.eml", folder)
    (st,) = inbox.statements(store, folder)
    hidden = '<input type="hidden" name="open_items" value="1">'
    assert hidden in client.get("/statements?open_items=1").text
    assert 'type="hidden" name="open_items"' not in client.get("/statements").text
    ticked = post(client, f"/statements/emailed/{st['id']}/{st['n']}", {"vendor": "", "open_items": "1"})
    assert "open_items=1" in ticked.json()["redirect"]
    plain = post(client, f"/statements/emailed/{st['id']}/{st['n']}", {"vendor": ""})
    assert "open_items" not in plain.json()["redirect"]


def _sheet_bomb() -> bytes:
    """A small .xlsx (under 200 KB) whose shared strings unzip to about 25 MB, more than triage lets openpyxl read."""
    import io
    import zipfile

    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.append(["Invoice", "Amount"])
    good = io.BytesIO()
    wb.save(good)
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z, zipfile.ZipFile(good) as src:
        for item in src.infolist():
            if item.filename != "xl/sharedStrings.xml":
                z.writestr(item, src.read(item))
        with z.open("xl/sharedStrings.xml", "w") as fh:
            for _ in range(25):
                fh.write(b"<si><t>a</t></si>" * 60_000)
    return bomb.getvalue()


def test_every_reader_of_an_uploaded_sheet_checks_its_unzipped_sizes(tmp_path, monkeypatch):
    """W2-01: triage would not open a spreadsheet that unzips to far more (B-63), but the email was still filed as a
    statement and Reconcile on the Statements page handed it to pandas unchecked. Every sheet that is uploaded or
    emailed (a statement, the JDE GL map, AP line history, the JDE worksheet) is checked before a parser opens it."""
    import openpyxl
    import pandas as pd

    store = Store(tmp_path / "private" / "ap_coder.db")
    load_sample_setup(store)
    client = client_for(store)
    from ap_coder.web.core import invoice_dir

    folder = invoice_dir(store)
    folder.mkdir(parents=True, exist_ok=True)
    bomb = _sheet_bomb()
    _eml(folder / "soa.eml", "Statement of account", "Please find our statement attached.", ("soa.xlsx", bomb))
    unpack(folder / "soa.eml", folder)
    (st,) = inbox.statements(store, folder)
    opened: list[str] = []

    def refuse_to_open(*args, **kwargs):
        opened.append("opened")
        raise ValueError("opened")

    monkeypatch.setattr(pd, "read_excel", refuse_to_open)
    monkeypatch.setattr(openpyxl, "load_workbook", refuse_to_open)
    page = {"X-AP-Coder": "1"}
    answers = [
        post(client, f"/statements/emailed/{st['id']}/{st['n']}", {"vendor": ""}),
        client.post("/statements/upload", data={"vendor": ""}, files={"file": ("s.xlsx", bomb)}, headers=page),
        client.post("/settings/jde/gl-map/upload", files={"file": ("map.xlsx", bomb)}, headers=page),
        client.post("/learning/history/upload", files={"file": ("ap.xlsx", bomb)}, headers=page),
        client.post("/settings/jde/worksheet/upload", files={"file": ("answers.xlsx", bomb)}, headers=page),
    ]
    assert opened == []
    assert [a.status_code for a in answers] == [400] * 5, [a.text for a in answers]
    assert all("unzips to" in a.json()["error"] for a in answers), [a.json()["error"] for a in answers]


def test_an_emailed_statement_larger_than_an_upload_is_not_read(tmp_path, monkeypatch):
    """W2-01: the Statements page read an emailed statement whole, with no size cap; an upload is capped at 50 MB."""
    from ap_coder.web.pages import statements as statements_page

    store = Store(tmp_path / "private" / "ap_coder.db")
    load_sample_setup(store)
    client = client_for(store)
    from ap_coder.web.core import invoice_dir

    folder = invoice_dir(store)
    folder.mkdir(parents=True, exist_ok=True)
    _eml(folder / "soa.eml", "Statement", "attached", ("soa.csv", b"Statement of account\nInvoice,Amount\nINV-1,10\n"))
    unpack(folder / "soa.eml", folder)
    (st,) = inbox.statements(store, folder)
    monkeypatch.setattr(statements_page, "_MAX_BYTES", 10)
    answer = post(client, f"/statements/emailed/{st['id']}/{st['n']}", {"vendor": ""})
    assert answer.status_code == 400 and "larger than" in answer.json()["error"]
