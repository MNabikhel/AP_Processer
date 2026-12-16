"""Local SQLite store behind the dashboard (``ap_coder.db`` in the data folder, ``paths.private_dir``).

Holds everything AP Coder needs to run without any enterprise data
leaving the machine:

* GL accounts ("cost codes") and optional cost centers, imported by the user
  with their own choice of code / description / category columns.
* Tax setup: how each tax type (GST, HST, PST, QST) is posted and to which GL.
* Coding policy notes.
* Processed invoices with the AI output, the reviewer's final version and the
  validation report.
* Feedback: one row per approved invoice line, recording whether the reviewer
  accepted or corrected the AI's coding. This is the learning memory.

One class, ``Store``, built from a part per subject (D-69): ``_base`` (the schema, migrations, connections, shared
helpers), ``accounts`` (GL accounts, cost centers, the audit trail ``events``, bank accounts, tax setup, the settings
table ``get_setting`` / ``set_setting``), ``invoices``
(saving, approving ``approve_invoice``, the second approval ``final_approve``), ``register`` (the ERP's invoice
register, JD Edwards' vouchers in it, D-181), ``purchasing`` (POs), ``receipts`` (JD Edwards' receipts of PO lines),
``export_batches`` (export batches), ``capture`` (supplier learning,
touchless, reader scores, the Azure check's queue), ``page_queue`` (the page reader's queue, D-171), ``lessons``
(lessons and the AI reviewer's queue), ``vendors`` (the vendor list) and ``vendor_master`` (the ERP's vendor master: its
import, hold codes, retired names, people), ``backups`` (and ``backup_files``: the invoice files and others a backup
holds, D-143; the copies server-update makes of a database file without opening a Store on it, D-189), ``learning`` (the
feedback memory, metrics), ``ephemeral`` (messages and uploads kept for a short while), ``samples``, ``users`` (server
mode's accounts, sessions and login attempts, D-97), ``roles`` (the roles an Admin makes, and a person's role, D-250)
and ``sign_in`` (a login's steps before its session, D-146; the first sign-in, D-243; what the Admin panel shows of the
sessions, D-249), ``hub`` (what the finance hub feed reads, D-103, and its own SQLite files: what it sent, the gateway's
copy, D-189), ``postings`` (the JD Edwards postings: the table's reads and writes, D-189, and their ledger kept across a
restore, D-105), ``summary`` (the invoices' summary the lists, the search and the reports read, D-110), ``review_queue``
(the review queue's lists and facts, kept in each process and followed by the summary's log of the queue's changes,
D-193), ``managers`` (a manager confirming an invoice's cost allocation, D-138), ``suppliers`` (every supplier's record
at once, for the pages that list them, D-157), ``folder`` (what the pick-up read of the invoices folder's files, D-155),
``imports`` (the import queue: the files waiting to be read, D-168), ``reports`` (the big answers worked out once for
every process of the company server, and the downloads its background process makes, D-169), ``bulk_jobs`` (bulk
approvals as jobs, D-185), ``transaction`` (several calls kept in one transaction by a caller, D-189), ``chart`` (the
chart of accounts and the business units as JD Edwards exports them, and the GL accounts and cost centers worked out
from them, D-209), ``journal`` (past invoice coding as JD Edwards' Transaction Journal has it: its vouchers and lines,
kept apart from the feedback memory), ``prior`` (what the supplier prior reads of the journal's names, the vendor list
and a vendor's approved lines, counted, D-212), ``rules`` (the fixed coding rules, the history of their changes and the
lines each coded, D-217), ``joined`` (the files a person joined into one voucher, D-216), ``loaded`` (what is loaded of
JD Edwards' files, read a page at a time) and ``by_hand`` (what a person changed by hand in it, kept across the next
load, D-221), ``fx`` (the exchange rates AP sets, for the second-approval limit), ``old_readings`` (the invoices read
before D-89, scored again once), ``problems`` (the problems log's table: what went wrong while AP Coder worked with
nobody watching, one row a kind, written by ``core/problems.py``) and ``peek`` (a data folder's database read without a
Store, which would migrate it: the launcher's first look). A test that patches a module-level name (``_now``,
``json``...) patches it in the part that uses it.

Every SQL statement AP Coder runs is in this folder (D-189: ``tests/meta/test_sql_in_store.py``; the benchmark's
tools excepted), so moving to another database changes this folder only.
"""

from ._base import (  # noqa: F401  (what other modules import from here, and every name the one module had:
    # tests/fixtures/store_api.txt)
    _ACTIVE_IN,
    _AZURE_IN_LINE,
    _FEEDBACK,
    _FEEDBACK_LOCK,
    _FX_RATE,
    _HEADER_FIELDS,
    _IN_LINE,
    _LOOK_AGAIN_SECONDS,
    _NOT_FOUND,
    _RESTORING,
    _RESTORING_LOCK,
    _SCHEMA,
    _VERIFY_IN_LINE,
    ACCOUNT_TABLES,
    ACTIVE_STATUSES,
    APPROVAL_CONTROLS,
    APPROVED,
    AZURE_CHECKING,
    AZURE_DONE,
    AZURE_FAILED,
    AZURE_SKIPPED,
    AZURE_WAITING,
    DEFAULT_TOUCHLESS_LIMIT,
    EVENT_ORIGIN,
    FAILED,
    FEEDBACK_READ,
    PAGE_DONE,
    PAGE_FAILED,
    PAGE_READING,
    PAGE_SKIPPED,
    PAGE_WAITING,
    PARKED,
    PENDING,
    REJECTED,
    REVIEW,
    SCHEMA_VERSION,
    STALE_READING_HOURS,
    TOUCHLESS_LIMIT_SETTING,
    TOUCHLESS_SETTING,
    VERIFY_DONE,
    VERIFY_FAILED,
    VERIFY_RUNNING,
    VERIFY_SKIPPED,
    VERIFY_WAITING,
    ApprovedAgain,
    DatabaseTooNew,
    NestedWrite,
    StoreCore,
    _clean_code,
    _due,
    _Held,
    _held_connections,
    _in_list,
    _iso_week,
    _norm_number,
    _now,
    _same_row,
    _sessions,
    _stale_before,
    _tax_signature,
    coded_blanks,
    database_schema,
    default_db_path,
    fold_text,
    line_guessed,
    nothing_proposed,
    parse_fx_rates,
    private_dir,
    sqlite3,
    suggestion_kept,
    tiny_fx_rates,
    unread_fx_text,
)
from .accounts import EVENT_ACTOR, AccountsMixin  # noqa: F401  (EVENT_ACTOR: for web/identity.py)
from .backups import BackupsMixin
from .bulk_jobs import BulkJobsMixin
from .by_hand import ByHandMixin
from .capture import CaptureMixin
from .chart import ChartMixin
from .ephemeral import EphemeralMixin
from .export_batches import ExportBatchesMixin
from .folder import FolderMixin
from .hub import HubMixin
from .imports import ImportsMixin
from .invoices import TAX_ID_DIFFERS, TAX_ID_NOTE, InvoicesMixin  # noqa: F401  (the two: what other modules import)
from .joined import JoinedMixin
from .journal import JournalMixin
from .learning import LearningMixin
from .lessons import LessonsMixin
from .loaded import LoadedMixin
from .managers import ManagersMixin
from .page_queue import PageQueueMixin
from .postings import PostingsMixin
from .prior import PriorMixin
from .problems import ProblemsMixin
from .purchasing import PurchasingMixin
from .receipts import ReceiptsMixin
from .register import RegisterMixin
from .reports import ReportsMixin
from .review_queue import ReviewQueueMixin
from .roles import RolesMixin
from .rules import RulesMixin
from .sign_in import SignInMixin
from .summary import SummaryMixin
from .suppliers import SuppliersMixin
from .transaction import TransactionMixin
from .users import UsersMixin
from .vendor_master import VendorMasterMixin
from .vendors import VendorsMixin


class Store(
    SummaryMixin,  # first: its ``_migrate`` and ``_conn`` keep the summary in step with StoreCore's (D-110)
    StoreCore,
    ReviewQueueMixin,
    AccountsMixin,
    InvoicesMixin,
    RegisterMixin,
    PurchasingMixin,
    ReceiptsMixin,
    ExportBatchesMixin,
    CaptureMixin,
    PageQueueMixin,
    SuppliersMixin,
    LessonsMixin,
    VendorsMixin,
    VendorMasterMixin,
    BackupsMixin,
    LearningMixin,
    EphemeralMixin,
    UsersMixin,
    RolesMixin,
    SignInMixin,
    HubMixin,
    ManagersMixin,
    FolderMixin,
    ImportsMixin,
    ReportsMixin,
    BulkJobsMixin,
    PostingsMixin,
    TransactionMixin,
    ChartMixin,
    JournalMixin,
    PriorMixin,
    JoinedMixin,
    RulesMixin,
    LoadedMixin,
    ByHandMixin,
    ProblemsMixin,
):
    """The local SQLite database: one class, its parts in this folder by subject (see the module list above)."""

    def import_vendor_master(self, rows, *how, **named):  # type: ignore[no-untyped-def]
        """The vendor master's import (``VendorMasterMixin.import_vendor_master``, whose arguments and result these
        are), then what a person changed by hand on a supplier put back where the import replaced it (``by_hand``,
        D-221), in one transaction: whoever imports (a file on either page, the JD Edwards sync). The result's
        ``by_hand`` names the suppliers put back. The one method written here: the two parts meet in it, and
        neither is changed for the other."""
        before = self._supplier_edits_held()
        if not before:  # nobody changed a supplier by hand: the import as it is
            return super().import_vendor_master(rows, *how, **named)
        with self.transaction():
            result = super().import_vendor_master(rows, *how, **named)
            result["by_hand"] = self._supplier_edits_put_back(before, named.get("actor", how[0] if how else None))
        return result


from .samples import (  # noqa: E402,F401
    SAMPLE_DATA_DIR,
    load_sample_cost_centers,
    load_sample_purchase_orders,
    load_sample_setup,
    load_sample_vendor_master,
)
