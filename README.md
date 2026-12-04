# AP Coder

**An offline AI assistant for Accounts Payable.** It reads Canadian supplier invoices, codes each line to your
accounts (with a JD Edwards chart loaded: one account string, `business unit.object.subsidiary`), checks
GST/HST/PST/QST and the math, learns from every approval, and hands approved invoices to JD Edwards E1 or Excel.

[![CI](https://github.com/MNabikhel/AP_Processer/actions/workflows/ci.yml/badge.svg)](https://github.com/MNabikhel/AP_Processer/actions/workflows/ci.yml)

It runs on one laptop, or on one company server for the whole AP team. Every invoice is read on that machine, by
OCR and by small models in [LM Studio](https://lmstudio.ai/), and nothing leaves it unless an Admin switches on one
of the [exceptions](#what-leaves-the-laptop).

![The review queue: the invoices waiting, why each one needs a person, and the ones clean enough to approve together](docs/screenshots/review-queue.png)

## Where it stands

| | |
|---|---|
| **One department, one laptop** | Built: a prototype for one department on a Windows laptop, working from JD Edwards' own exports (the chart of accounts, the business units, the suppliers, the past invoice coding), with a keying sheet to type vouchers from. It scores itself against past invoices before anyone relies on it: [docs/PROTOTYPE.md](docs/PROTOTYPE.md). The same laptop can then serve a few colleagues, with logins (`python -m ap_coder share`). Not yet run on a company's real invoices. |
| **Laptop release** | Ready: checked end to end, the way a pilot tester uses it. Next: Phase 0 connects AP Coder to the company's inbox, sign-in and JD Edwards, then Phase 1, a live pilot with up to 10 people ([docs/PILOT_PLAN.md](docs/PILOT_PLAN.md)). |
| **Company server** | Built for Windows, Linux and macOS, with HTTPS, logins with a code from an authenticator app, and four roles; reviewed for security within the project and sized for 300 to 400 people, not yet reviewed by a company's IT security team. Not installed yet: [docs/SERVER.md](docs/SERVER.md). |
| **JD Edwards E1** | Approved invoices go out as a keying sheet (one block a voucher, to type from) or as JDE's standard batch files (F0411Z1/F0911Z1). The direct API connection is built and waits for the JDE team: [docs/JDE_E1.md](docs/JDE_E1.md). In the pilot they go in as pending batches that AP approves and posts in E1, so E1's batch approval keeps a person's final check. |
| **Finance AI Hub** | AP Coder's feed to Microsoft Fabric is built (off until an Admin turns it on): [docs/FINANCE_HUB.md](docs/FINANCE_HUB.md). |
| **Quality** | About 10,000 automated tests run on every change, on Windows and Linux; the install and the update are checked on clean Windows and Mac machines. Every bug fixed gets its own test ([docs/BUGS.md](docs/BUGS.md)). |

## What it does

1. **Reads every invoice on the machine:** PDFs, scans, phone photos and emails (`.eml`, `.msg`). Each value gets a
   confidence (*verified*, *likely*, *check*, *missing*) and is boxed on the page.
2. **Codes each line** to your GL accounts and cost centers: from what AP approved before, then fixed rules, then a
   local model for what is left. It can only pick codes from your chart. With a JD Edwards chart loaded, a line gets
   one account string that exists and can be posted to, the supplier's usual accounts are offered first (learned
   from the journal of past invoices on day one), and the 30-character remark is suggested. A line it is not sure of is left
   to a person, with the reason and its best candidates.
3. **Checks everything in code, not by AI:** totals, each line's tax and the rate for the province and date, the
   GST/HST number against the supplier list, duplicates (under another vendor name too, or already in the ERP),
   vendor fraud signals, the PO match and payment terms.
4. **A person reviews and approves.** Every correction is remembered for that vendor's next invoice; coding rules
   keep their history and can be undone; several files (the receipts of one claim) can be joined into one voucher. A vendor whose
   record proves it can go touchless, once an AP lead switches that on (off by default, and off for the pilot until
   the company's AI team has reviewed it).
5. **Exports** approved invoices to JD Edwards (batch files, or a keying sheet) or Excel/CSV, and covers the rest
   of the AP cycle: month-end
   accruals, the sales-tax claim, vendor statements, a duplicate payment audit and the audit trail.

```
invoice (PDF, scan, photo, email) ─► read on the machine: text layer or OCR, and OvisOCR2 ─► fields, boxed on the page
                                                                     │
   what AP approved before · fixed rules · the vendor list ──────────┤  local model, only for lines still uncoded
                                                                     ▼
            checks: totals · tax rates · QST base · duplicates · fraud signals · PO match
                                                                     │
                                                                     ▼
            review ─► approve ─► learning memory ─► JD Edwards E1 / Excel export
```

## Screens

| | |
|---|---|
| ![An invoice in review: the page with every value boxed, one account string a line, each line's tax, and the approve bar](docs/screenshots/invoice-review.png) | ![JD Edwards files: the chart of accounts, business units, suppliers, past invoice coding and vouchers, each loaded from JD Edwards' own export](docs/screenshots/jde-files.png) |
| ![To key into JDE: the approved invoices ready for a keying sheet or a batch file](docs/screenshots/keying-sheet.png) | ![What was learned: how often the coding is right, and what each approval taught](docs/screenshots/learning.png) |
| ![The invoice directory: every invoice in one table, filtered by any column](docs/screenshots/invoice-directory.png) | ![Sales tax: the GST/HST and QST to claim back for a period](docs/screenshots/sales-tax.png) |

The first five pictures are of a made-up company with the short menu a new laptop starts with (*Simple screens*);
the last two are of the demo invoices with every screen switched on (*Settings → About → Screens*).

**Want to look around?** Two ways, neither needs your own data:
- `python -m ap_coder demo --company` loads the made-up company: its JD Edwards exports and seven invoices to review.
- In **Settings** → **Data & backups**, **Load demo invoices** adds ten sample invoices from across Canada, with
  sample purchase orders and a vendor list. They are removed on the same page.

## Get started on a laptop

1. **Start LM Studio's server** with OvisOCR2 downloaded and a chat model loaded (Gemma 4 12B, or Qwen 3.5 9B):
   [docs/LM_STUDIO.md](docs/LM_STUDIO.md).
2. **Unzip AP Coder** to a folder OneDrive does not sync (for example `C:\APCoder\app`): a ZIP of the code (on GitHub:
   **Code → Download ZIP**), or the offline bundle IT gives you.
3. **Double-click `APProcessor.bat`** (Mac: `APProcessor.command`).

The first time, it sets up its own Python environment, the packages and the OCR models, and makes a desktop
shortcut. Each start then checks the setup and opens the dashboard in your browser, at `http://127.0.0.1:8501`:

```
AP Coder readiness:
  ✓ Python 3.12.10
  ✓ Packages: 15 needed, all in place: nothing to install
  ✓ OCR for scanned invoices
  ✓ Chat model: lmstudio-community/gemma-4-12B-it-QAT-GGUF loaded in LM Studio (can see pages)
  ✓ Page reader: ath-maas_ovisocr2 found, self-test passed (reads every page of every invoice)
  ✓ Setup checks: all 9 passed (GL accounts, tax mapping, coding rules, settings)
  ✓ Self-check OK: 10 of 10 sample invoices read right, and a scan with local OCR (9 s)
```

A problem is one plain line in that list, and AP Coder still starts. Keep the window open while you work; close it
to stop AP Coder. Your data lives outside the code (`~/APCoder`), so an update never touches it.

Next: real data step by step in [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md), or the one printable page in
[docs/QUICK_START.md](docs/QUICK_START.md) (also under Help → Quick start).

Trying it on one Windows laptop with your own JD Edwards exports (the chart of accounts, the journal of past invoices)?
[docs/PROTOTYPE.md](docs/PROTOTYPE.md) is the whole path on one page: install, load the five files, score it
against past invoices, a day with it.

## What leaves the laptop

Nothing, by default. The data stays in a local folder outside the code, the dashboard listens only on `127.0.0.1`,
and a test fails if any page tries to reach the internet. Only redacted reports (`doctor`, `share-report`) are
meant to be sent to anyone.

Each exception is off until someone switches it on, on purpose:

- **The Azure check** (*Settings → Reading*): a second opinion from your organisation's Azure resource on the
  invoices AP Coder isn't sure of.
- **The finance hub feed** (*Settings → Finance hub*): tables written to a shared folder Microsoft Fabric reads.
- **The JD Edwards API** (*Settings → JD Edwards E1*): your company's own JD Edwards server, on the internal network.
- **Server mode**: the dashboard on the office network, over HTTPS, with logins: a password, then a code from an
  authenticator app on the person's phone (D-146).

Every place the network could be touched: [docs/HOW_IT_RUNS.md](docs/HOW_IT_RUNS.md).

## Guides

| For | Read |
|---|---|
| The pilot tester | [PROTOTYPE.md](docs/PROTOTYPE.md) (one person, one Windows laptop, JD Edwards exports), [QUICK_START.md](docs/QUICK_START.md) (one page), [GETTING_STARTED.md](docs/GETTING_STARTED.md) (step by step), [PILOT_PLAN.md](docs/PILOT_PLAN.md) (Phase 0, then the pilot), [DEMO_RUN_SHEET.md](docs/DEMO_RUN_SHEET.md) (a live demo, with `scripts\demo.bat`), [KNOWN_LIMITS.md](docs/KNOWN_LIMITS.md) |
| IT, a laptop | [PILOT.md](docs/PILOT.md) (install, the offline bundle), [LM_STUDIO.md](docs/LM_STUDIO.md), [UPGRADING.md](docs/UPGRADING.md), [MAILBOX_SETUP.md](docs/MAILBOX_SETUP.md) |
| IT, the company server | [SERVER.md](docs/SERVER.md) |
| The JD Edwards team | [JDE_E1.md](docs/JDE_E1.md), [JDE_ORCHESTRATIONS.md](docs/JDE_ORCHESTRATIONS.md) |
| The data team | [FINANCE_HUB.md](docs/FINANCE_HUB.md) |
| Finance and tax | [SALES_TAX.md](docs/SALES_TAX.md), [CODING.md](docs/CODING.md) |
| A developer or AI agent taking it over | [HANDOFF.md](docs/HANDOFF.md) (start here), then [CLAUDE.md](CLAUDE.md); a move to PostgreSQL: [POSTGRES.md](docs/POSTGRES.md) |
| How it all works | [REFERENCE.md](docs/REFERENCE.md) (every feature, page and command), [HOW_IT_RUNS.md](docs/HOW_IT_RUNS.md), [CAPTURE_DESIGN.md](docs/CAPTURE_DESIGN.md), [WHATS_NEW.md](docs/WHATS_NEW.md) |

## For developers

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[ocr,dev,parallel]"
python -m ap_coder serve                              # the dashboard: http://127.0.0.1:8501
python -m ap_coder doctor --online                    # the setup check, as a report
python scripts/check.py                               # lint and the tests of what you changed
python -m pytest -q                                   # the default tests, ~15 min (the whole suite: -m "", ~37 min)
```

The code is in `ap_coder/`: `core` (the database and settings), `capture` (reading a document), `ai` (the pipeline
and the models), `coding` (tax and checks), `erp` (exports and reports), `intake` (pictures and emails), `ops`
(the command line and the doctor), `web` (the dashboard), `bench` (the accuracy benchmark). Coding agents start
from [CLAUDE.md](CLAUDE.md). Choices made along the way: [docs/decisions.md](docs/decisions.md); every bug fixed:
[docs/BUGS.md](docs/BUGS.md).
