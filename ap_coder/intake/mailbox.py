"""Invoices that arrive by email: take the attachments out of saved emails and sort them (``triage``).

An email saved as .eml (Outlook on the web and new Outlook: *Download*; most mail programs: *Save as*) or as .msg
(classic Outlook: drag the email to a folder, or *Save As*) dropped in the invoices folder, or uploaded, is sorted
by ``triage.classify_email``; each attachment goes where it belongs, named "<email name> - <attachment name>":

* invoices and credit notes: next to the email, so they are read into the review queue;
* statements of account: ``statements/`` (the Statements page lists them);
* anything else (a quote, a reminder with nothing attached, a bank-detail change letter ...):
  ``emails/needs a person/``, with the email itself.

The email moves to ``emails/`` (or ``emails/needs a person/``) so it is unpacked once, and each decision is
added to ``emails/triage.jsonl`` (``triage_log``): what the email was, and why.

Signature logos and other small inline pictures are left out: an image referenced from the email's own
text (a Content-ID) or smaller than ``MIN_IMAGE_BYTES`` is not an invoice, nor is Exchange's ATT00001.htm, a calendar
invite or Outlook's winmail.dat next to the invoice. Any other attachment left out (a zip, a Word file, one that
cannot be read) makes the email wait for a person, with the reason (``Mail.left_out``). An email attached as a file
(.eml, .msg) is opened like a forwarded one, as is a signed email saved from classic Outlook (S/MIME). One
encrypted, or signed in one piece (smime.p7m), cannot be opened: it waits for a person, saying so. A picture sent with
a PDF's name (a phone's photo) is kept as the picture it is, as in the invoices folder.

An email that cannot be read (damaged, far too large, or emails forwarded inside each other hundreds of
times) moves to ``emails/could not read`` with the reason, so it never stops the other files. One still being copied
is left for a later pick-up: its size changing as it is read, or its end missing (or unreadable) and changed in the
last ``CUT_OFF_SECONDS``; one still cut off after that is read as far as it goes and waits for a person.
"""

from __future__ import annotations

import base64
import binascii
import email
import email.errors
import email.parser
import email.policy
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path

from ..ai.extraction import DOCUMENT_EXTENSIONS
from ..capture.layout import IMAGE_EXTENSIONS
from ..core.paths import try_lock
from . import triage
from .files import EMAIL_EXTENSIONS, folder_names  # noqa: F401  (EMAIL_EXTENSIONS: imported from here too)
from .msgfile import MsgError, html_to_text, read_msg
from .pictures import kind_of_head

MIN_IMAGE_BYTES = 15_000
MAX_LOGO_BYTES = 150_000  # an inline picture larger than this is a photo of an invoice, not a signature logo
SETTLE_SECONDS = 5  # an email changed more recently may still be being copied
CUT_OFF_SECONDS = 60  # an email changed this recently whose end is missing (or can't be read) is still being copied
MAX_EMAIL_BYTES = 100_000_000  # larger than any mail server sends: not read
MAX_FORWARD_DEPTH = 20  # emails forwarded inside forwarded emails: deeper ones are not opened
MAX_PARTS = 500  # attachments and text parts read from one email
MAX_BOUNDARY_LINES = 5_000  # lines starting "--" (each part has one): an email with more is not parsed at all
LOGO = "(a small or inline picture, e.g. a logo)"
SIGNATURE = "(a digital signature or contact card)"
SMIME = "(a signed or encrypted email, S/MIME, that AP Coder cannot open)"
SIGNED_NOTHING = "(a signed email, S/MIME, in which AP Coder found no invoice)"
NO_INVOICE = "(the email's own text or a calendar invite)"
CUT_OFF = "the end of the email (missing: it was cut off, or still being copied, when it was read)"
ATTACHED_CUT_OFF = "(an attached email whose end is missing: what it held there was not read)"
OUTLOOK_FORMATTING = "(Outlook's formatting, winmail.dat)"  # it holds the attachments when nothing else came
_NO_INVOICE_TYPES = {"text/plain", "text/html", "text/calendar", "application/ics"}
_NO_INVOICE_SUFFIXES = {".txt", ".htm", ".html", ".ics"}
_FOOTER = re.compile(r"att\d+", re.IGNORECASE)  # Exchange's ATT00001.htm / .txt: the email's text after an attachment
_INVOICE_NUMBER = re.compile(r"(?<![a-z])inv[\s_#.-]*\d", re.IGNORECASE)  # a name such as "INV-4471", "inv_4471"
_TNEF_TYPES = {"application/ms-tnef", "application/vnd.ms-tnef"}
_PKCS7_TYPES = {"application/pkcs7-mime", "application/x-pkcs7-mime"}  # an email signed in one piece, or encrypted
_SIGNATURE_TYPES = {"application/pkcs7-signature", "application/x-pkcs7-signature", "application/pgp-signature",
                    "application/pgp-keys", "text/vcard", "text/x-vcard"}  # fmt: skip
_SIGNATURE_SUFFIXES = {".p7s", ".asc", ".sig", ".vcf"}
DONE_FOLDER = "emails"
UNREADABLE_FOLDER = "could not read"  # inside DONE_FOLDER
PERSON_FOLDER = "needs a person"  # inside DONE_FOLDER: emails and attachments a person must look at
STATEMENTS_FOLDER = "statements"  # in the invoices folder: statements of account taken out of emails
TRIAGE_LOG = "triage.jsonl"  # inside DONE_FOLDER: one line per email sorted
PICKUP_LOCK = ".ap_coder_pickup.lock"  # in the data folder, beside the database: held by the pick-up reading (B-1587)
PICKUP_WAIT = 2.0  # seconds between looks at the pick-up lock while another pick-up holds it
_MAGIC = {b"%PDF": ".pdf", b"\xff\xd8\xff": ".jpg", b"\x89PNG": ".png", b"II*\x00": ".tif", b"MM\x00*": ".tif",
          b"BM": ".bmp"}  # fmt: skip
_TYPES = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png", "image/tiff": ".tif",
          "image/bmp": ".bmp", "image/heic": ".heic", "image/heif": ".heif"}  # fmt: skip


@dataclass
class Unpacked:
    email: str
    subject: str
    saved: list[Path] = field(default_factory=list)  # invoices and credit notes: to the review queue
    skipped: list[str] = field(default_factory=list)  # attachments that are not invoices (and why)
    error: str = ""  # why the email could not be read at all (it was moved to emails/could not read)
    statements: list[Path] = field(default_factory=list)  # statements of account (statements/)
    held: list[Path] = field(default_factory=list)  # attachments a person must look at (emails/needs a person/)
    triage: triage.EmailTriage | None = None
    left_in_place: bool = False  # it could not be moved (open in another program): sorted again, and logged, later
    repeated: int = 0  # of ``saved``, the attachments the same as one before them: one invoice, read once


@dataclass
class Mail:
    """What AP Coder takes from one email: its words and the attachments it may keep."""

    subject: str = ""
    sender: str = ""
    body: str = ""
    found: list[tuple[str, bytes]] = field(default_factory=list)  # PDFs and pictures
    sheets: list[tuple[str, bytes]] = field(default_factory=list)  # CSV and Excel (a statement, maybe)
    skipped: list[str] = field(default_factory=list)
    cut_off: bool = False  # its end is missing (no closing MIME boundary): copied or sent only in part

    @property
    def left_out(self) -> list[str]:
        """The attachments left out that may be an invoice (all but logos, signatures, the email's own text and
        calendar invites; Outlook's winmail.dat only when nothing else came, as it then holds the attachments): a
        person must look."""
        kept = bool(self.found or self.sheets)
        return [
            s for s in self.skipped
            if not s.endswith((LOGO, SIGNATURE, NO_INVOICE)) and not (kept and s.endswith(OUTLOOK_FORMATTING))
        ]  # fmt: skip

    def add(self, inner: Mail) -> None:
        """Add what an email attached to this one holds (its words, its attachments)."""
        self.found += inner.found
        self.sheets += inner.sheets
        self.skipped += inner.skipped
        if inner.body and len(self.body) < 200_000:
            self.body = f"{self.body}\n\n{inner.body}"[:200_000]


@dataclass
class _Opened:
    """The emails attached to one email, opened so far: each is parsed again, so their sum is bounded too."""

    bytes: int = 0
    lines: int = 0


class UnreadableEmail(ValueError):
    """An email AP Coder will not open; the message says why in plain words."""


class StillBeingSaved(OSError):
    """A saved email still being copied (its size changing as it is read, or its end missing and changed in the last
    ``CUT_OFF_SECONDS``): left where it is, for the next pick-up (B-2976)."""


# Names Windows keeps for devices, whatever the extension ("CON.pdf", "nul.tar.gz" open the device, not a file).
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])", re.IGNORECASE)


def safe_name(name: str) -> str:
    """A file name safe to save on Windows: no folders or reserved characters, at most 80 characters
    (and 200 bytes, for names in Chinese, Japanese or emoji), the extension kept; a device's name ("CON.pdf",
    "aux") gets an underscore before it (B-980)."""
    name = re.split(r"[\\/]", name)[-1]  # the file name only, whichever separator the sender's system used
    name = re.sub(r'[:*?"<>|\x00-\x1f]', "_", name).strip(" .")
    if len(name) > 80 or len(name.encode()) > 200:  # short enough for Windows paths; the extension is kept
        suffix = Path(name).suffix[:10]
        stem = name[: 80 - len(suffix)]
        while len((stem + suffix).encode()) > 200:
            stem = stem[:-1]
        name = stem.rstrip(" .") + suffix
    if _RESERVED.fullmatch(name.split(".", 1)[0].rstrip(" ")):
        name = "_" + name
    return name or "attachment"


def _kind(name: str, content_type: str, content: bytes) -> str:
    """The file type of an attachment: its name's extension when it is a known one, else its declared type,
    else what its first bytes say ("Invoice No. 12345" sent as application/pdf is still a PDF)."""
    suffix = Path(name).suffix.lower()
    if suffix in DOCUMENT_EXTENSIONS:
        return ".jpg" if suffix == ".jpeg" else suffix
    if content_type in _TYPES:
        return _TYPES[content_type]
    head = content.lstrip()[:8]
    return next((kind for magic, kind in _MAGIC.items() if head.startswith(magic)), "")


def _keep(mail: Mail, name: str, content_type: str, content: bytes, inline: bool) -> None:
    """Add one attachment to ``mail``: a PDF or a picture to ``found``, a spreadsheet to ``sheets``, the rest (and
    signature logos) to ``skipped`` with the reason."""
    label = name or "an unnamed attachment"
    if content_type in _SIGNATURE_TYPES or Path(name).suffix.lower() in _SIGNATURE_SUFFIXES:
        mail.skipped.append(f"{label} {SIGNATURE}")
        return
    if Path(name).suffix.lower() in triage.SHEET_EXTENSIONS:
        mail.sheets.append((safe_name(name), content))
        return
    suffix = _kind(name, content_type, content)
    if not suffix:
        mail.skipped.append(f"{label} {_not_read(name, content_type, content)}")
        return
    not_pdf = suffix == ".pdf" and not content.lstrip()[:1024].startswith(b"%PDF") and b"%PDF" not in content[:1024]
    if not_pdf:
        suffix = _picture_kind(content)  # a picture named as a PDF (a phone's photo): kept as what it is (B-3848)
    # A TIFF is a scan or a fax, never a logo: a page in black and white is often under MIN_IMAGE_BYTES.
    small = len(content) < MIN_IMAGE_BYTES or (inline and len(content) < MAX_LOGO_BYTES)
    small = small and suffix not in (".pdf", ".tif", ".tiff")
    if not_pdf and (small or not suffix):  # (no logo is named .pdf: a small picture so named is said too, B-3880)
        mail.skipped.append(f"{label} (named as a PDF but is not one)")
        return
    if small:
        mail.skipped.append(f"{label} {LOGO}")
        return
    safe = safe_name(name or f"attachment{suffix}")
    if Path(safe).suffix.lower() != suffix:  # keep a type the invoices folder picks up
        safe = f"{safe if Path(safe).suffix.lower() not in DOCUMENT_EXTENSIONS else Path(safe).stem}{suffix}"
    mail.found.append((safe, content))


# The sizes of a BMP's own header after its "BM" (Pillow's BmpImagePlugin reads these, no other)
_BMP_HEADERS = {12, 40, 52, 56, 64, 108, 124}


def _picture_kind(content: bytes) -> str:
    """The extension of the picture ``content`` is, whatever its name says, else "". "BM" alone starts many a text
    ("BM-77 remittance"): a BMP is one only with its own header after it (B-3858)."""
    kind = kind_of_head(content[:1024])
    if kind == ".bmp" and int.from_bytes(content[14:18], "little") not in _BMP_HEADERS:
        return ""
    return kind if kind in IMAGE_EXTENSIONS else ""


def _not_read(name: str, content_type: str, content: bytes = b"") -> str:
    """Why an attachment that is not a PDF, a picture or a spreadsheet is left out. Exchange's ATT00001.htm (a
    footer), a calendar invite and winmail.dat hold no invoice of their own, nor does a text or HTML file whose name
    and words name none; one named as an invoice, by an invoice number ("INV-4471.html") or whose words name an
    invoice may be one (B-2977), as may anything else (a zip, a Word or XML file ...)."""
    ext = Path(name).suffix.lower()
    if content_type in _TNEF_TYPES or name.lower() == "winmail.dat":
        return OUTLOOK_FORMATTING
    # Not MIME (nothing in it can be read without opening it), or typed as a signed email but not one (a .msg's).
    if content_type in _PKCS7_TYPES or content_type == "multipart/signed" or ext == ".p7m":
        return SMIME
    plain = ext in _NO_INVOICE_SUFFIXES or (not ext and content_type in _NO_INVOICE_TYPES)
    if plain and not _may_be_invoice(name, content_type, content):
        return NO_INVOICE
    return "(not a PDF or image)"


def _may_be_invoice(name: str, content_type: str, content: bytes) -> bool:
    """An HTML or text attachment that may be an invoice: named as one or by an invoice number, or its words naming an
    invoice; never Exchange's footer (ATT00001.htm) or a calendar invite."""
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    calendar = ext == ".ics" or content_type in ("text/calendar", "application/ics")
    if calendar or _FOOTER.fullmatch(stem):
        return False
    if triage.mentions_invoice(stem) or _INVOICE_NUMBER.search(stem):
        return True
    words = content[: triage.MAX_TEXT * 10].decode("utf-8", "replace")
    html = content_type == "text/html" or ext in (".htm", ".html")
    return triage.mentions_invoice((html_to_text(words) if html else words)[: triage.MAX_TEXT])


def _email_kind(name: str, content_type: str) -> str:
    """The kind of email an attachment is (".eml" or ".msg": an email forwarded as an attachment), else ""."""
    suffix = Path(name).suffix.lower()
    if suffix == ".msg" or content_type in ("application/vnd.ms-outlook", "application/x-msg"):
        return ".msg"
    return ".eml" if suffix == ".eml" or content_type == "message/rfc822" else ""


def _signed_email(content_type: str, content: bytes) -> bool:
    """A signed email classic Outlook keeps as one attachment: typed multipart/signed, its bytes the whole signed
    email, their own Content-Type multipart/signed with a boundary ([MS-OXOSMIME] 2.1.3.1). Anything else so typed (a
    PDF, the email's parts without its headers) is kept as a file is, never read as an email with nothing in it
    (B-3831)."""
    if content_type != "multipart/signed":
        return False
    head = email.parser.BytesHeaderParser().parsebytes(content[:65_536])
    try:
        return head.get_content_type() == "multipart/signed" and bool(head.get_boundary())
    except Exception:  # noqa: BLE001 - a boundary in a character set Python can't decode ("idna"): not opened (B-3846)
        return False


def _open_attached(mail: Mail, name: str, kind: str, content: bytes, depth: int, opened: _Opened) -> Mail | None:
    """Add the email attached to ``mail`` as a file (``kind`` .eml or .msg) as a forwarded email is: no deeper
    than ``MAX_FORWARD_DEPTH``, and all of them together no larger than one email may be. The email read (None: not
    opened)."""
    label = name or f"an attached email{kind}"
    if depth >= MAX_FORWARD_DEPTH:
        mail.skipped.append(f"emails forwarded more than {MAX_FORWARD_DEPTH} levels deep (not opened)")
        return None
    opened.bytes += len(content)
    opened.lines += content.count(b"\n--")
    if opened.bytes > MAX_EMAIL_BYTES or opened.lines > MAX_BOUNDARY_LINES:
        mail.skipped.append(f"{label} (not opened: the emails attached to this one are too large together)")
        return None
    try:
        inner = (read_msg_mail if kind == ".msg" else read_eml)(content, depth + 1, opened)
    except Exception as exc:  # noqa: BLE001 - one damaged attached email: the rest of this one is still read
        why = str(exc) if isinstance(exc, UnreadableEmail) else f"it is damaged ({type(exc).__name__})"
        mail.skipped.append(f"{label} (an attached email that could not be read: {why})")
        return None
    mail.add(inner)
    if kind == ".msg" and inner.cut_off:  # (its signed email's end: this email's own is there, B-3884)
        mail.skipped.append(f"{label} {ATTACHED_CUT_OFF}")
    return inner


def _in_base64(part: EmailMessage) -> bool:
    """An email forwarded as message/rfc822 in base64: the parser reads it as an email with no headers whose text is
    the base64, so it is decoded and opened like an attached .eml file."""
    cte = str(part.get("Content-Transfer-Encoding") or "").strip().lower()
    return part.get_content_type() == "message/rfc822" and cte == "base64"


def _base64_email(part: EmailMessage) -> bytes | None:
    """The bytes of an email forwarded in base64 (``_in_base64``), else None."""
    if not _in_base64(part):
        return None
    payload = part.get_payload()
    inner = payload[0] if isinstance(payload, list) and payload else payload
    text = inner.get_payload() if isinstance(inner, EmailMessage) else inner
    if not isinstance(text, str):
        text = inner.as_string() if isinstance(inner, EmailMessage) else ""
    try:
        return base64.b64decode(text.encode("ascii", "ignore"))  # line breaks and stray characters are skipped
    except (binascii.Error, ValueError):
        return b""


def read_msg_mail(raw: bytes, depth: int = 0, opened: _Opened | None = None) -> Mail:
    """The subject, sender, text and attachments of an Outlook .msg email (emails attached to it opened too)."""
    opened = opened or _Opened()
    if len(raw) > MAX_EMAIL_BYTES:
        raise UnreadableEmail(f"the email is larger than {MAX_EMAIL_BYTES // 1_000_000} MB")
    try:
        msg = read_msg(raw)
    except MsgError as exc:
        raise UnreadableEmail(str(exc)) from None
    mail = Mail(msg.subject, msg.sender, msg.body, skipped=list(msg.skipped))
    for a in msg.attachments:
        # A signed email from classic Outlook: one attachment, the whole multipart/signed email, its MIME type saying so
        # whatever its name ([MS-OXOSMIME] 2.1.3.1); read as the same email saved as .eml is (the signature skipped).
        signed = _signed_email(a.content_type, a.data)
        kind = ".eml" if signed else _email_kind(a.name, a.content_type)
        if kind:
            inner = _open_attached(mail, a.name, kind, a.data, depth, opened)
            # That attachment is this email itself: its end missing is this email's, as in the same .eml (B-3846).
            if signed and inner is not None:
                mail.cut_off |= inner.cut_off
                # Nothing came out of it: a person looks, as when it was not opened (damaged, or words only: B-3878).
                if not (inner.found or inner.sheets or inner.left_out or inner.cut_off):
                    mail.skipped.append(f"{a.name or 'an unnamed attachment'} {SIGNED_NOTHING}")
        else:
            _keep(mail, a.name, a.content_type, a.data, inline=a.inline)
    return mail


def read_eml(raw: bytes, depth: int = 0, opened: _Opened | None = None) -> Mail:
    """The subject, sender, text and attachments of an .eml email (emails forwarded as attachments opened too).
    ``depth``: how many emails this one is attached inside (an attached .eml or .msg file is parsed again)."""
    opened = opened or _Opened()
    if len(raw) > MAX_EMAIL_BYTES:
        raise UnreadableEmail(f"the email is larger than {MAX_EMAIL_BYTES // 1_000_000} MB")
    if raw.count(b"\n--") > MAX_BOUNDARY_LINES:  # parsing is the slow part: thousands of parts are refused before it
        raise UnreadableEmail(f"it has more than {MAX_BOUNDARY_LINES} parts")
    if raw.lower().count(b"message/rfc822") > MAX_PARTS:  # the parser recurses once a forwarded email (B-128)
        raise UnreadableEmail("it holds too many emails forwarded inside each other")
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    except RecursionError:  # last resort only: at this depth even clean-up code fails (B-128)
        raise UnreadableEmail("it holds too many emails forwarded inside each other") from None
    assert isinstance(msg, EmailMessage)
    mail = Mail(str(msg.get("Subject") or ""), str(msg.get("From") or ""))
    skipped = mail.skipped
    texts: list[str] = []

    def parts(message: EmailMessage) -> list[tuple[EmailMessage, int]]:
        """Every part of the email and how deep it is, also inside emails forwarded as attachments (message/rfc822),
        without going deeper than ``MAX_FORWARD_DEPTH`` or past ``MAX_PARTS`` (a loop, not recursion)."""
        out: list[tuple[EmailMessage, int]] = []
        stack: list[tuple[EmailMessage, int]] = [(message, depth)]
        while stack and len(out) < MAX_PARTS:
            part, level = stack.pop()
            out.append((part, level))
            if not part.is_multipart() or _in_base64(part):  # base64: opened from its bytes in walk()
                continue
            if part.get_content_type() == "message/rfc822":
                if level >= MAX_FORWARD_DEPTH:
                    skipped.append(f"emails forwarded more than {MAX_FORWARD_DEPTH} levels deep (not opened)")
                    continue
                level += 1
            children = part.get_payload()
            stack.extend((child, level) for child in reversed(children if isinstance(children, list) else []))
        if stack:
            skipped.append(f"everything after the first {MAX_PARTS} parts of the email (not opened)")
        return out

    def walk(message: EmailMessage) -> None:
        for part, level in parts(message):
            name = part.get_filename() or ""
            encoded = _base64_email(part)
            if encoded is not None:
                _open_attached(mail, name, ".eml", encoded, level, opened)
                continue
            if part.is_multipart():
                continue
            kind = _email_kind(name, part.get_content_type())
            if kind or part.get_content_maintype() == "message":  # an email attached as a file
                try:
                    content = part.get_payload(decode=True) or b""
                except Exception:  # noqa: BLE001 - a damaged attachment
                    skipped.append(f"{name or 'an attached email'} (could not be read)")
                    continue
                if part.get_content_type() in ("message/rfc822", "message/global") or kind:
                    _open_attached(mail, name, kind or ".eml", content, level, opened)
                continue  # a delivery report and the like: nothing for AP
            if part.get_content_maintype() == "multipart":
                continue
            if part.get_content_maintype() == "text" and not name:  # the email's own words (for triage)
                if sum(len(t) for t in texts) < 200_000:
                    try:
                        text = part.get_content()
                    except Exception:  # noqa: BLE001 - an unknown charset: the words are not needed
                        continue
                    texts.append(html_to_text(text) if part.get_content_subtype() == "html" else str(text))
                continue
            try:
                content = part.get_payload(decode=True) or b""
            except Exception:  # a damaged attachment
                skipped.append(f"{name or 'an unnamed attachment'} (could not be read)")
                continue
            inline = bool(part.get("Content-ID")) and part.get_content_disposition() != "attachment"
            _keep(mail, name, part.get_content_type(), content, inline)

    walk(msg)
    mail.body = "\n\n".join(t for t in [*texts, mail.body] if t.strip())[:200_000]  # its own words, then attached
    # Any cut takes away the closing boundary of the email's outer part, the last line of a whole one (B-2976).
    mail.cut_off = any(isinstance(d, email.errors.CloseBoundaryNotFoundDefect) for d in msg.defects)
    return mail


def _move_to(path: Path, done: Path) -> Path:
    """Move the email into ``done`` under a name not taken yet (its new path); left in place if it cannot be
    moved."""
    done.mkdir(parents=True, exist_ok=True)
    target = done / path.name
    n = 1
    while target.exists():
        target = done / f"{path.stem}_{n}{path.suffix}"
        n += 1
    try:
        path.replace(target)
    except OSError:
        return path  # left in place (e.g. open in another program): unpacking again writes no file twice
    return target


def _unreadable(path: Path, folder: Path, exc: Exception) -> Unpacked:
    """File away an email that cannot be read, so it is not tried again on every check, and say why."""
    why = str(exc) if isinstance(exc, UnreadableEmail) else f"it is damaged ({type(exc).__name__})"
    _move_to(path, folder / DONE_FOLDER / UNREADABLE_FOLDER)
    return Unpacked(path.name, "", error=f"could not be read: {why}")


def read_mail(path: Path, raw: bytes) -> Mail:
    return read_msg_mail(raw) if path.suffix.lower() == ".msg" else read_eml(raw)


def _joined(stem: str, name: str, n: int = 0) -> str:
    """The file name "<email name> - <name>" (with "_<n>" before the extension when ``n``), at most 200 bytes like
    ``safe_name``: each part fits, but the two together can be over the 255 bytes a Mac or Linux file name holds
    (Chinese, emoji)."""
    base, suffix, tag = Path(name).stem, Path(name).suffix, f"_{n}" if n else ""
    while len(f"{stem} - {base}{tag}{suffix}".encode()) > 200 and base:
        base = base[:-1].rstrip(" .")
    return f"{stem} - {base}{tag}{suffix}"


def _save(folder: Path, stem: str, name: str, content: bytes) -> Path:
    """Write an attachment as "<email name> - <name>" in ``folder``; the same file already there is not written
    twice, a different one under that name gets a number."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / _joined(stem, name)
    n = 1
    while target.exists() and target.read_bytes() != content:
        target = folder / _joined(stem, name, n)
        n += 1
    if not target.exists():
        target.write_bytes(content)
    return target


def _record(folder: Path, mail: Mail, email_file: Path, result: Unpacked, files: list[Path]) -> None:
    """Add this email's triage to ``emails/triage.jsonl`` (paths relative to the invoices folder)."""
    t = result.triage
    assert t is not None
    rel = lambda p: p.relative_to(folder).as_posix() if p.is_relative_to(folder) else p.name  # noqa: E731
    entry = {
        "id": hashlib.sha1(f"{email_file.name}|{time.time_ns()}".encode()).hexdigest()[:12],
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "email": rel(email_file),
        "subject": mail.subject[:300],
        "sender": mail.sender[:200],
        "kind": t.kind,
        "label": t.label,
        "possible_fraud": t.possible_fraud,
        "needs_person": t.needs_person,
        "reasons": t.reasons[:20],
        "documents": [
            {"name": doc.name, "kind": dec.kind, "reason": dec.reason, "file": rel(f)}
            for (doc, dec), f in zip(t.documents, files, strict=True)
        ],  # fmt: skip
        "skipped": result.skipped[:50],
    }
    log = folder / DONE_FOLDER / TRIAGE_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def unpack(path: Path, folder: Path | None = None, now: float | None = None) -> Unpacked:
    """Sort the email at ``path`` (``triage``) and save each attachment where it belongs in ``folder`` (default:
    its own folder): invoices and credit notes next to it, statements in ``statements/``, the rest with the email in
    ``emails/needs a person/``. The email then moves to ``emails/`` (or ``emails/needs a person/``) and the decision
    is added to ``emails/triage.jsonl``. A file with the same name and content is not written twice. An email that
    cannot be read moves to ``emails/could not read`` and ``error`` says why; an OSError (the file locked or removed
    meanwhile, or ``StillBeingSaved``) is raised, so the next check tries again. ``now``: the time of a pick-up of the
    folder, which leaves an email cut off or unreadable changed in the last ``CUT_OFF_SECONDS`` for later (a copy that
    stalled); one cut off for longer is read as far as it goes, and waits for a person (B-2976)."""
    folder = folder or path.parent
    seen = path.stat()
    raw = path.read_bytes()
    if len(raw) != seen.st_size or path.stat().st_size != seen.st_size:  # still growing as it was read
        raise StillBeingSaved(f"{path.name} is still being saved")
    copying = now is not None and abs(now - seen.st_mtime) < CUT_OFF_SECONDS
    try:
        mail = read_mail(path, raw)
        if mail.cut_off:
            mail.skipped.append(CUT_OFF)  # said, so the email waits for a person
        docs = [triage.document_for(name, content) for name, content in [*mail.found, *mail.sheets]]
        sorted_mail = triage.classify_email(mail.subject, mail.body, docs, mail.left_out)
    except Exception as exc:  # noqa: BLE001 - one bad email must never stop the others
        if copying:  # a copy not finished reads as damaged (an Outlook .msg): read whole at a later pick-up
            raise StillBeingSaved(f"{path.name} can't be read yet: it may still be being saved") from exc
        return _unreadable(path, folder, exc)
    if mail.cut_off and copying:
        raise StillBeingSaved(f"{path.name} ends before its last part: it is still being saved")
    result = Unpacked(path.name, mail.subject, skipped=mail.skipped, triage=sorted_mail)
    stem = safe_name(path.stem)[:40].rstrip(" .")
    person = folder / DONE_FOLDER / PERSON_FOLDER
    placed: list[tuple[str, Path]] = []
    queued: set[bytes] = set()
    for (name, content), (_doc, dec) in zip([*mail.found, *mail.sheets], sorted_mail.documents, strict=True):
        if dec.kind in triage.QUEUE_KINDS:
            placed.append(("saved", _save(folder, stem, name, content)))
            result.repeated += content in queued
            queued.add(content)
        elif dec.kind == triage.STATEMENT:
            placed.append(("statements", _save(folder / STATEMENTS_FOLDER, stem, name, content)))
        else:
            placed.append(("held", _save(person, stem, name, content)))
    for where, p in placed:
        getattr(result, where).append(p)
    done = person if sorted_mail.needs_person else folder / DONE_FOLDER
    email_file = _move_to(path, done)
    if email_file == path:  # still here: the next check sorts it again, so it is logged once it has moved
        result.left_in_place = True
        return result
    try:
        _record(folder, mail, email_file, result, [p for _, p in placed])
    except OSError:
        pass  # the log is a convenience: the files are where they belong either way
    return result


def triage_log(folder: Path, limit: int = 500, keep: Callable[[dict], bool] | None = None) -> list[dict]:
    """The emails sorted in ``folder`` (newest first), from ``emails/triage.jsonl``; a damaged line is skipped.

    Without ``keep``, only the end of the log is read (the most recent emails). With ``keep``, the whole log is
    read and ``limit`` counts only the entries ``keep`` accepts, so an older entry that is still open is found."""
    log = folder / DONE_FOLDER / TRIAGE_LOG
    try:
        with log.open("rb") as fh:
            if keep is None:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - 4_000_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("id") and (keep is None or keep(entry)):
            out.append(entry)
        if len(out) >= limit:
            break
    return out


def emails_in(folder: Path) -> list[Path]:
    """The saved emails in ``folder``, as ``files.folder_names`` lists them (a hidden file is never one, B-1758)."""
    if not folder.is_dir():
        return []
    return [folder / name for name in folder_names(folder)[1]]


def unpack_folder(folder: Path, now: float | None = None, locked: list[Path] | None = None) -> list[Unpacked]:
    """Unpack every saved email in ``folder`` that has finished copying (unchanged for ``SETTLE_SECONDS``, and whole:
    ``unpack``'s ``now``). One email that cannot be read is filed away with the reason; it never stops the others.
    ``locked`` (a list) gets each email that could not be opened (one still being saved is not)."""
    now = time.time() if now is None else now
    out = []
    for path in emails_in(folder):
        try:
            if abs(now - path.stat().st_mtime) < SETTLE_SECONDS:  # (a time far ahead of the clock is not "now")
                continue  # still being written: the next check picks it up
            out.append(unpack(path, folder, now))
        except OSError as exc:
            if locked is not None and not isinstance(exc, StillBeingSaved):
                locked.append(path)
            continue  # locked, removed or still being saved meanwhile: the next check picks it up
        except Exception as exc:  # noqa: BLE001 - anything else about this one email: file it away, go on
            out.append(_unreadable(path, folder, exc))
    return out


def pickup_lock(data: Path) -> object | None:
    """The one pick-up of new invoices at a time into the database of the data folder ``data`` (B-1587): a scheduled
    ``watch`` and the dashboard's imports (its Process button, uploads) each hold it while they unpack the saved
    emails and read new files into the review queue, and once they hold it check that a file is not stored yet.
    Without it, two pick-ups both listed a new file as not stored and both stored it. The operating system's lock
    (``paths.try_lock``: kept while the returned file is open, released when a process ends, crashed or not); None
    while another pick-up holds it."""
    return try_lock(data / PICKUP_LOCK)


def wait_for_pickup(data: Path, waiting: Callable[[], None], most: float | None = None) -> object | None:
    """``pickup_lock``, once the pick-up holding it has finished: ``waiting()`` says so first when one holds it. For
    a person's import (the dashboard's, ``ap_coder process``): what was listed before is then checked again.
    ``most``: the seconds it waits at most (then None; the Process button's request, B-1771), else as long as it
    takes."""
    lock = pickup_lock(data)
    if lock is None:
        waiting()
    ends = None if most is None else time.monotonic() + most
    while lock is None:
        if ends is not None and time.monotonic() >= ends:
            return None
        time.sleep(PICKUP_WAIT if ends is None else 0.2)
        lock = pickup_lock(data)
    return lock
