# Getting started: running the prototype on your enterprise data

**How we work together.** You run everything on your own computer, offline (or on a company server:
[SERVER.md](SERVER.md)): every invoice is read
on the laptop (the PDF's text or local OCR, and OvisOCR2 in LM Studio). Invoices, GL accounts, reviews
and the AI's memory stay in your **data folder**
(default `C:\Users\<you>\APCoder`, chosen during install), outside the code, so none of it can
be pushed to GitHub. The dashboard is a local web app on
your computer (`http://127.0.0.1:8501`, opened in your browser) and is not reachable from other machines (in
server mode, staff open it over HTTPS and log in). You only send two text reports to the company's AP Coder
developer, and you can read both before sending:

| You paste back | Produced by | Contains | Never contains |
|---|---|---|---|
| **Doctor report** | **Help → Report a problem** → *The setup report* → **Copy** (or `python -m ap_coder doctor --online`) | pass/fail of setup, package versions, row counts and column *names*, tax setup status | keys, endpoint URLs, codes, account names |
| **Share report** | **Help → Report a problem** → *The activity summary* → **Copy** (or `python -m ap_coder share-report`) | counts, confidence buckets, issue codes, accuracy %, token usage | vendor names, amounts, descriptions, file names, invoice numbers |

The pilot tester's one-page summary of this guide, to print, is [QUICK_START.md](QUICK_START.md); in the dashboard,
**Help → Quick start → Print**.
Invoices appear in the share report by their number in AP Coder: if the developer asks about `doc-07`, it is the
invoice AP Coder shows as #7 (`/review/7`). `python -m ap_coder share-report` also writes `share_report_key.csv` next
to the report, mapping them back to file names; it stays on your machine. On the page, the activity summary covers
the latest 500 invoices; the command covers them all.

---

## Step 1: LM Studio with OvisOCR2 (IT, one-off)

Every invoice is read the same way, with nothing to choose. Part of that is **OvisOCR2**, a small
page-reading model (about 1 GB) that reads every page of every invoice as a second reader. It runs in
[LM Studio](https://lmstudio.ai/) on the laptop.

1. **IT installs LM Studio** (0.4.8 or newer) with OvisOCR2 and the chat model already in it (**Gemma 4 12B**,
   QAT Q4_0, or **Qwen 3.5 9B**, Q4_K_M): the chat model reviews each invoice (the AI reviewer), reads its header
   from the page images and suggests GL accounts for lines nothing was learned for. AP Coder starts without LM
   Studio, but the pilot runs with it: without OvisOCR2 every invoice waits for a person. Nothing is downloaded on the laptop. The files and sizes are in [PILOT.md](PILOT.md#what-you-need); direct links and steps
   for Gemma 4 12B are in [LM_STUDIO.md](LM_STUDIO.md#using-gemma-4-12b-instead-of-qwen-35-9b-windows-laptop).
2. **Start the server:** open LM Studio, **Developer** tab → **Start server**.
3. **That's all.** When AP Coder starts, it finds OvisOCR2 on its own and runs its self-test by itself (it
   reads a sample invoice whose answers are known): 10 to 20 minutes on a laptop the first time.
   **Settings → Reading** shows whether LM Studio runs and the self-test's progress; **Check again** asks again
   after you start it. There is no model to pick and nothing to link.

LM Studio running is step 0 of the [Quick start](QUICK_START.md) and the first row of the welcome page's checklist.
AP Coder starts without LM Studio, but the pilot runs with it. Without it every invoice waits for a person: nothing
is checked by OvisOCR2 or the AI reviewer (the chat model reviews each invoice), and GL accounts are suggested only
from what AP approved before (a line unlike anything approved has
none). A banner on the **Add invoices** and **To review** pages says so.

## Step 2: Install (~10 min, one double-click)

AP Coder is an offline enterprise build: set up from the offline bundle, the laptop never connects to the internet,
not even to set up (see [PILOT.md](PILOT.md); a ZIP downloaded from GitHub instead downloads its packages and OCR
models once, the first time). IT gives you three things:

- **Python 3.11 or newer**, already installed (3.12 recommended: the offline bundle has packages for the
  Python versions it was built for). AP Coder uses the Python you have (`python3` or `python`) and never
  installs a second one. If there is none, ask IT to install Python 3.12 from python.org, with **"Add
  python.exe to PATH"** ticked on the first screen.
- **The offline bundle**, a ZIP such as `APProcessor-offline-<version>-<date>.zip` (on a USB stick or a
  share). It holds the code, every package (`wheelhouse/`) and the OCR models (`models/`).
- **LM Studio**, with OvisOCR2 and the chat model already in it (Step 1).

**Get the code.** Unzip the bundle to a folder that is **not** synced by OneDrive, e.g.
`C:\APCoder\app`.

**Install and start: one button.** Open that folder and **double-click `APProcessor.bat`** (macOS:
`APProcessor.command`; the first time right-click → *Open*). That is the only file you need, now and
every day after. The first time (a few minutes) it:

1. finds your Python (3.11 or newer) and makes AP Coder's own environment (`.venv`), once
2. installs the packages from the bundle's `wheelhouse/` folder, then on later starts only ones that
   are missing or too old
3. records the data folder, `C:\Users\<you>\APCoder`: outside the code folder and outside OneDrive.
   The database, invoices, outputs and your settings live there, so **every future version uses the
   same data**
4. copies the OCR models for scanned invoices from the bundle's `models/` folder, and puts one
   **AP Coder** shortcut on the desktop (it always opens the current version)
5. runs the self-check (the ten sample invoices, about 10 seconds) and prints a readiness summary:
   Python, packages, OCR, data folder, LM Studio, the page reader (OvisOCR2: found, and its self-test)
   and the self-check's OK/FAILED
6. opens the dashboard in your browser

Later double-clicks reuse all of it and start in seconds; double-clicking while AP Coder already runs
just opens it in the browser again.

**On a computer with internet: GitHub's ZIP, no bundle needed.** Download the code (**Code → Download ZIP**
on GitHub), unzip it to a folder that is not synced by OneDrive and double-click `APProcessor.bat`. Like
CloseDesk, its setup downloads the packages from PyPI and the OCR models once (with no Python, it offers to
install 3.12 with `winget`); everything else is the same, and AP Coder itself stays offline. `set
AP_ALLOW_INTERNET=0` in a terminal first forbids those downloads.

**The installer's questions.** There is one file to open per computer: `APProcessor.bat` (Mac:
`APProcessor.command`). Most people never need more. Add **`--installer`** to it and it runs the same
setup, plus a question for the data folder and the desktop shortcut, then a self-test and the setup check. It asks nothing about reading invoices or cloud services: the offline
build has nothing to set up. (Only a developer computer with `AP_ALLOW_INTERNET=1` is asked for Azure
details.)

**Running it again is always safe.** It installs packages only when something is missing (from
the bundle), and keeps your data folder, settings and shortcut. Nothing is duplicated. Options are typed
after the name in **`scripts\terminal.bat`** (double-click it, then type e.g.
`APProcessor.bat --installer --fresh-start`; Mac: `./APProcessor.command --installer --fresh-start` in Terminal):

| Option (after `--installer`) | What it does |
|---|---|
| `--fresh-start` | moves the database, invoices and outputs into a dated `backup-…` folder inside the data folder (the `.env` settings and `models/` are kept; what you set in the dashboard's Settings is in the database, so it moves too) |
| `--yes` | no questions; keeps current answers, and from GitHub's ZIP takes a newer tested version without asking (add `--no-update` to leave it) |
| `--no-update` | developers online only: don't check GitHub for a newer version (the offline build never does) |
| `--data-dir <folder>` | use a different data folder |
| `--no-shortcut` / `--no-start` | no desktop shortcut / don't offer to start the dashboard at the end |
| `--skip-tests` / `--reinstall` | skip the self-check / reinstall AP Coder itself even if unchanged |
| `--full-tests` | also run the whole test suite (many minutes; the self-check runs anyway when something changed) |
| `APProcessor.bat --check` | run the sample-invoice self-check again before starting |

To run AP Coder commands yourself (`doctor`, `share-report`, …), double-click **`scripts\terminal.bat`**
(in the `scripts` folder): it opens a command prompt in AP Coder's folder with everything ready, e.g.
`python -m ap_coder doctor`.

## Step 3: Check the setup (nothing to run)

Every double-click checks everything itself and prints it in the window before the dashboard opens: the
packages and OCR, the data folder, the chat model in LM Studio (it asks it a two-line test question, once per
model, on this laptop), OvisOCR2 and its self-test, and the GL accounts, tax mapping and settings. A problem is
one plain line there; AP Coder still starts. **Settings → Reading** in the dashboard shows the readers too.

Start LM Studio's server, with the chat model loaded, **before** you double-click, so the check covers it.

Only if something is wrong, or the company's AP Coder developer asks for it: **Help → Report a problem** in the
dashboard gives the same checks as a report to copy and paste into the chat (no keys, codes or invoice data). If the
dashboard won't open, `python -m ap_coder doctor --online` in `scripts\terminal.bat` gives it too.

## Step 4: Try the dashboard with the sample data (no enterprise data)

Start AP Coder from the **AP Coder** desktop shortcut (or `APProcessor.bat`). The dashboard opens in your
browser (it is served by AP Coder itself, on this computer only); keep the black window open while you use it
and close it to stop. If another program already uses
port 8501, AP Coder picks the next free one. While AP Coder imports or reads invoices, a Windows laptop does not
go to sleep by itself (the screen may still turn off); closing the lid still puts it to sleep.

**First, hide JD Edwards.** A new data folder on a laptop starts set up for keying vouchers into JD Edwards, so each
invoice needs its supplier's number (AN8) and a JD Edwards account for each line before it can be approved. The
sample GL accounts have no JD Edwards account (and the samples' made-up suppliers no number), so **Approve** stays
greyed out on every demo invoice and every sample. Before trying them, go to
**Settings** → **About**, untick *Show JD Edwards settings* and click *Save*. Your JD Edwards settings are kept:
tick it again to bring them back (the *--fresh-start* at the end of this step also starts the next folder set up for
JD Edwards again).

**The menu.** A new data folder on a laptop shows the Simple screens: **To review**, **Add invoices**,
**To key into JDE**, **Find an invoice**, **What was learned** and **Rules**, then under **Setup**
**GL accounts & tax**, **JD Edwards files**, **Suppliers**, **Activity** and **Settings**, and **Help**. The other
pages (**Insights**, **Spend**, **Month-end**, **Sales tax**, **Vendor statements**, **Purchase orders**,
**Manager confirmations**) and the *Automation* tab of Settings are in the Everything screens: **Settings** →
**About**, *Screens*: *Everything*, then *Save* (they are then under **More**). There, with JD Edwards hidden,
**To key into JDE** is called **Exports** and **Suppliers** **Vendors**; with it shown, **Vendor statements** is
called **Supplier statements**.

**Fastest: the demo.** In **Settings** → **Data & backups**, click **Load demo invoices**. Ten
sample invoices from across Canada arrive as if the AI had read them (eight to review, two already
approved), with a few realistic mistakes to correct, plus sample purchase orders and a vendor list.
Things to try:

- **To review** → open *Red River*: the **Matched to PO-…** card shows chairs billed but not yet received,
  and *Use the PO's coding* fixes the desk's GL account in one click.
- Open *Harbourview*: line 4 has no GL account; **Suggested GL accounts** offers one.
- Type `2/10 Net 30` in an invoice's *Payment terms*: the due date and the early-payment discount
  deadline update (a discount shows while its deadline is still ahead).
- The split button on a line (beside Delete), or *Split a line…* under the line grid, shares one line's cost
  across several GL accounts (or cost centers), by percentage or by dollar amount.
- On an invoice with something to ask (e.g. *Red River*), open **Ask the vendor** under the checks:
  the email is written for you (English, or French for a Quebec vendor).
- **Find an invoice**: type `northwind 0912` or an amount such as `18,017.85` in the quick search, or `>10000` in
  the filter over Total.
- The **Today** line above the queue lists what is past due, parked for follow-up and ready to export.
- Approve a few, then look at **To key into JDE** (export a batch, then *Approved PDFs*), **What was learned** and
  **Activity**. The duplicate payment audit is on **To key into JDE** (*Run the audit* for possible duplicate
  payments).
- **Rules** (under **More** in the Everything screens): add a rule such as *line contains "delivery" →
  6800*; open an invoice and *Apply the coding rules*. The page lists every change with **Undo**, and how many
  lines each rule coded.
- In the Everything screens, **Vendor statements** → pick Northwind and upload
  `data\sample_statement_northwind.csv`, then open *Ask the vendor for the missing invoices*.
- In the Everything screens, **Insights** and **Spend**; **Month-end** shows what to accrue; **Sales tax** totals
  the GST/HST and QST to claim back (set the dates to include the demo invoices, dated mid-2026). **Help** explains
  every check.
- *Remove demo invoices* in **Settings** → **Data & backups**, which says how many are loaded (tick *Yes, remove the
  demo invoices* first: the button stays greyed out until then), removes the demo invoices (and any batch
  exported from them), sample POs and the sample vendor list again, and the sample GL accounts and tax setup the
  demo loaded (a part of it you changed meanwhile is yours and stays).

**A made-up company with JD Edwards account strings.** To look at AP Coder as a department that codes each line to
one account string (`business unit.object.subsidiary`) uses it, before loading your own exports: in
`scripts\terminal.bat`, `set AP_PRIVATE_DIR=C:\APCoderDemo` (a new, empty folder), then `python -m ap_coder demo
--company` and `python -m ap_coder serve`. It loads an invented company's chart of accounts, business units,
supplier list, a year's Transaction Journal and voucher list as JD Edwards exports them (the files are kept in
the folder's `demo_company`, with the seven invoices it puts in the review queue), and sets JD Edwards up for
vouchers typed by hand. It only loads into a new database; delete the folder when you are done.

**Reading the samples for real:** first tick *Yes, remove the demo invoices* and click *Remove demo invoices* (in
**Settings** → **Data & backups**) if you loaded the demo (the same
sample files would otherwise be recognised as already processed), and hide JD Edwards as the start of this
step says if you haven't.

1. **GL accounts & tax** → *Use the sample GL accounts* (also after the demo: removing it took the sample setup
   away again).
2. Copy the sample PDFs from `samples\` into your invoices folder (**Add invoices** →
   *Open folder* shows it). `samples\README.md` lists what each one shows: HST, GST+PST,
   TPS/TVQ, GST only, a US invoice and a credit note.
3. **Add invoices** → *Process 10 files* (the button counts the files waiting; or copy only a few to start).
   *Upload invoices* and *Process N files* stay greyed out until GL accounts exist (step 1).
4. **To review** → open each invoice. Give each line a GL account in the grid (without LM Studio the lines start
   blank) and watch the checks and the GL distribution update. Approve, and look at **What was learned**.

These invoices are synthetic, so screenshots of this step are fine to share.

When you're done, close the AP Coder window, double-click **`scripts\terminal.bat`** and type
**`APProcessor.bat --installer --fresh-start`** so your real setup starts clean: the sample database, memory and invoices move to a backup folder, and your
settings file (`.env`: the LM Studio address and the like) stays. What you set in the dashboard's **Settings** while
trying it (approval limit, exchange rates, second backup folder, automation) was kept in that database: set it again in Step 5.

## Step 5: Your setup, in the dashboard

Open **GL accounts & tax**:

1. **GL accounts (cost codes):** *Load GL accounts from CSV or Excel*. Pick which column holds the code,
   which holds the description, and (optionally) a category column. You can also type categories
   in afterwards, delete codes you don't want AP to use, and download the list. Include your
   sales-tax receivable accounts (e.g. *GST/HST Recoverable*, *QST Recoverable*).
   Good descriptions matter: the AI matches invoice lines against them.
   To look around first, **Use the sample GL accounts**: they come without cost centers, so each line needs only
   a GL account (the pilot of [PILOT_PLAN.md](PILOT_PLAN.md) codes cost centers too).
2. **Cost centers:** optional (the pilot imports the company's). Leave empty if you don't code to cost centers;
   a list imported later makes each line need one.
3. **Sales tax accounts** (the tab on this page, not the **Sales tax** page of the Everything screens):
   - GST, HST and QST: *Recoverable*, and pick the receivable GL account for each.
   - PST and other taxes: *add to each expense line's GL* (they then need no account). Alternatively, choose a
     separate PST expense account.
   - Then **Save tax setup**.
4. **Coding policy:** plain-English rules, one per line, e.g. "Laptops under $2,500 go to 6010".
   This is your fastest tuning lever.
5. **Rules** (their own page): lines that must always go to one account (a vendor, words in the line, or
   both), whatever the AI says. Vendors your team always coded the same way are suggested.

Optional, any time later; for the pilot with JD Edwards ([PILOT_PLAN.md](PILOT_PLAN.md)), do the vendor master, the JD Edwards settings and
the past coding before the first invoices, in that order (the welcome page's *Next step* leads you through them):
AP Coder learns your coding from what you posted before, so the first invoices from each vendor are coded already.

- **Vendor master:** on **Suppliers**, import the ERP's vendor list. Exports then carry vendor IDs, and
  an invoice from a vendor that is not in the list is flagged.
- **Past coding:** on **What was learned**, *Teach from past coding* with the posted AP
  lines (vendor, description, GL, cost center) so the AI starts with your history.
- **Purchase orders:** on **Purchase orders** (in the Everything screens), import your open POs (one row per PO
  line, from the ERP; *Download a blank template* shows the columns). Include the quantity received to get
  three-way matching, and the open amount (optional, JD Edwards' AOPN) for what the review screen shows as left to expense on
  each PO line, and the currency (optional; without it a PO is taken as CAD) for a PO in USD or another currency:
  its month-end accrual is in it, and an invoice in another currency has its prices checked by you, not against the
  PO. Re-import the export regularly; a PO in the file replaces its earlier lines.
- **To key into JDE → Custom layout for your ERP:** if your ERP's import needs its own columns.
- **To key into JDE → Invoices already in JD Edwards:** the ERP's list of AP invoices (last 12 to 18 months), so a
  bill already entered there is caught, and the duplicate payment audit covers it.
- **Settings → Review:** your name (shown on approvals), the confidence threshold, an **approval
  limit** above which a second person must approve, the days to pay when an invoice shows no
  terms, and exchange rates to CAD if you are billed in other currencies.
- **Settings → Data & backups:** a **second backup folder** (OneDrive or network) for the daily backups (each holds
  the database and the invoice files, so that folder alone brings everything back on a new PC).

Then open **Help → Report a problem**, click **Copy** next to *The setup report* and **paste it** (or run
`python -m ap_coder doctor` in `scripts\terminal.bat`). From it I can see row counts, whether every tax type is
mapped, and the prompt size, but none of your codes or names.

## Step 6: Process a test set

Put **20–50 real invoices** in your invoices folder (**Add invoices** → *Open folder*), or
upload them on **Add invoices**. Invoices that came by email: save the email itself into the folder
(classic Outlook: drag it there, a `.msg`; Outlook on the web or new Outlook: *Download*, a `.eml`). Each email
is sorted: invoices to the review queue, statements to *Statements received by email* on **Supplier statements**
(in the Everything screens), the rest (a reminder, a quote, a bank-detail change) under *Emails that need a person*
on **Add invoices**. To have the AP mailbox do it, see
[MAILBOX_SETUP.md](MAILBOX_SETUP.md).
Aim for a representative mix:

- your top vendors by volume, and the ones AP often recodes
- several provinces: Ontario/Atlantic (HST), Quebec (GST + QST, French invoices), BC/SK/MB
  (GST + PST), Alberta/territories (GST only)
- out-of-province vendors (these often don't charge PST/QST, which may require self-assessment)
- multi-page invoices, scans/TIFFs, phone photos (iPhone HEIC too), credit notes, freight lines,
  discounts

Then click *Process N files* (or *Process N uploaded invoices* for the ones you uploaded). Each invoice lands on
**To review**.

## Step 7: Review in the dashboard (AP team)

For each invoice:

1. Compare the image with the extracted header, lines and tax lines. A field the readers agree on is
   *verified*; one they read differently is marked *Check* and boxed in amber on the page. The label of each
   field in the form says the same in words: Verified, Likely, Check or Failed check.
2. Read the checks. Red items, under **To fix before approving**, are errors, for example:
   - tax math wrong
   - QST charged on a GST-inclusive amount
   - totals don't add up
   - possible duplicate invoice

   Yellow items, under **Check before approving**, are warnings, for example a missing GST/HST number, PST not charged or a rate that
   differs from the official one for the province.
   Each check says what to do; **Help** lists them all.
3. Fix anything wrong in the grids. GL and cost-center cells are dropdowns of your own codes. Lines
   without a GL account get **suggestions**; an invoice quoting a PO shows the **PO match**. When
   the vendor has to fix something, **Ask the vendor** under the checks writes the email. While a line still
   needs a GL account or cost center, the note beside Approve says which: click it (or press G) to go to it.
4. Click **Approve & teach** (Ctrl+Enter). Each field you corrected is recorded for that vendor and
   updates its template; the confirmation says what was learned and how far the vendor is from touchless
   (e.g. *Learned from your 2 corrections (invoice number, due date). Acme Ltd: 14 invoices reviewed, about
   6 more invoices approved without a correction before this vendor can skip review.*). Invoices nobody needs to look at can be approved together with
   **Approve N** above the queue; those approvals don't count toward touchless.
5. Approved invoices wait on **To key into JDE**: export them as a batch for the ERP (Excel, CSV or your
   custom layout), with the **Approved PDFs** to attach if your ERP keeps invoice images.

Every approved line is stored as a lesson: *confirmed* if the AI was right, *corrected* if you
changed it. The next invoice from that vendor sees those lessons, and **What was learned**
tracks how often the AI is right. A line approved by mistake can be removed from the coding memory with
*Forget*. **What was learned → Supplier learning** is the training view, vendor by vendor: how often each field was
corrected and how far each vendor is from touchless.

**Touchless processing** (Settings → Automation, in the Everything screens) is off by default, so every invoice is approved by a
person. It stays off for the pilot, until the company's AI team has done its model-risk review (D-144);
meanwhile watch *Supplier learning*. Once allowed, an AP lead turns it on (with a confirmation, recorded in
the Activity log) when your regular vendors are close to the bar. A vendor then
goes touchless by itself once it has at least 20 reviewed invoices, header fields read right at least 99%
of the time with 95% confidence since its last correction (and at least 98% over its last 200 invoices), and
the last 10 without a correction: in practice about 20 to 30 invoices approved without a correction. *Supplier learning* shows each vendor's own number.
5% are still audited, and one correction suspends the vendor. Some invoices always go to a person (a
changed bank account or GST/HST number, a possible duplicate, a total above *Largest invoice approved
without a person*, 5,000.00 CAD by default, and others: Settings → Automation lists them). See
[PILOT.md](PILOT.md#touchless-processing-off-for-the-pilot-d-144).

## Step 8: Send the share report to the company's AP Coder developer

Open **Help → Report a problem**, click *Include them* under *The activity summary* (so it lists the GL codes),
then **Copy**, and **paste it**. It includes the review statistics and which GL codes get corrected to which
(e.g. `6000 -> 6010 x4`). That is what lets the developer improve the prompts and checks. Leave the codes out if account
codes may not leave the building; the percentages still come through. (The same report from a command prompt:
`python -m ap_coder share-report --include-codes` in `scripts\terminal.bat`.)

## Step 9: Iterate

When there are improvements, IT gives you a new offline bundle: see *Updating AP Coder* below. Your data
folder (database, memory, GL accounts and settings) is kept by every update. We repeat until the AI's coding
accuracy on the **What was learned** page holds at or above **90%**. That is the gate for
Phase 2.

### Updating AP Coder

Unzip the new version **anywhere** (a new folder, or over the old one: when Windows asks, choose *Replace the
files in the destination*; AP Coder may still be open) and
double-click its **`APProcessor.bat`** (Mac: `APProcessor.command`). It stops the old one, says what changed,
sets up only what is new, keeps your data and settings, and cleans up the old version once its self-check
passed. From GitHub's ZIP you rarely need to: each start asks GitHub for a newer tested version and, when there is
one, says what is new and asks *Update now? Your invoices and settings are kept (a backup is made first). [Y/n]*
(never the offline bundle; `--no-update` or `AP_UPDATE_CHECK=0` switches it off). The details:
[PILOT.md](PILOT.md#updating-ap-coder).

---

### If the developer needs to see a specific problem

Describe it in words, e.g. "doc-07: the freight line was merged into the line above" or "QST
flagged as wrong on a Quebec invoice that looks correct". If your policy allows, paste a
**hand-redacted** snippet of the *Extracted text* panel, with names and numbers changed. I'll
recreate the problem as a synthetic sample in `samples/` and test the fix against it.

### Command cheat sheet

Run these in `scripts\terminal.bat` as `python -m ap_coder <command>`.

| Command | What it does |
|---|---|
| `dashboard` | the review app (what the desktop shortcut and `APProcessor.bat` start) |
| `doctor [--online]` | setup check (with `--online`, also asks the chat model in LM Studio for two lines' accounts); safe to paste |
| `share-report [--include-codes]` | redacted summary; safe to paste |
| `demo [--remove]` | load or remove the demo invoices; `demo --company` makes a new data folder a made-up company's, coded to JD Edwards account strings |
| `watch [--every 60]` | keep processing new files dropped in the invoices folder; with `--once` it checks once (for Windows Task Scheduler: program `<AP Coder folder>\.venv\Scripts\python.exe`, arguments `-m ap_coder watch --once`, start in the AP Coder folder) |
| `process <files/folders>` | batch processing without the dashboard; results also appear in the review queue. Files already processed are skipped (`--force` to redo), so it is safe to run again after Ctrl+C |
| `labels` / `evaluate` | spreadsheet-based labelling and scoring (an alternative to reviewing in the dashboard) |
| `read-pages [--minutes 240]` | have OvisOCR2 read the invoices waiting for it, then stop (Task Scheduler overnight); `--test` runs its self-test again |
| `pilot-score --vouchers <F0411 export>` | the pilot's score: what AP Coder approved against what AP posted in JD Edwards (the parallel week, then the live weeks) |
| `jde test` / `jde sync` / `jde status` | the JD Edwards API connection, when IT has set it up ([JDE_E1.md](JDE_E1.md)) |
| `hub export` / `hub status` | the finance hub feed, when IT has switched it on ([FINANCE_HUB.md](FINANCE_HUB.md)) |
| `service`, `server-update`, `users` | the company server only (server mode): see [SERVER.md](SERVER.md) |

**A scheduled task after an update.** There is no command that follows the current version by itself: a task
names one folder's `.venv`. An update unzipped **over** the old folder keeps that path. One unzipped into a **new**
folder removes the old folder's `.venv` once it has checked itself, and the task then fails to start: open it in
Task Scheduler and change the program and *start in* folder to the new one. An update also stops a `watch` or
`read-pages` of the older version that is still running, so old code never reads invoices into your data.

### A manager confirms the coding (D-138)

In the Everything screens (the Simple ones leave it out), on the invoice, **Park** → *Or send it to the manager*:
their name and email → **Send to manager**. The invoice is parked, waiting for them. Download the request email it
offers (Outlook opens it as a draft, the invoice attached), send it, and when they reply, record the answer on the
same page (**Manager confirmations**), keeping their reply.
Confirmed or sent back, the invoice comes back to the review queue to approve as usual; the screen says if the
coding changed after it was confirmed. On a company server, a Manager account answers on screen instead.

On an invoice with a PO, the PO match says what is **left to expense** on each PO line and the whole PO after this
invoice (D-139): a guide, approving over it still works. **Find an invoice**'s *Next to act* column says who
each invoice is waiting for (D-140).

### Two people approving (second approval)

The second approval needs both people to use the same AP Coder database. The simplest set-up is one
AP PC that both sign in to with their own Windows accounts: put the code in a folder both can open
(e.g. `C:\APCoder\app`) and have each person run `APProcessor.bat --installer --data-dir C:\APCoder\data`
once (in `scripts\terminal.bat`). Each person sets *Your name* in Settings → Review; it is kept per Windows account.
One person at a time has AP Coder open: while the other's is still running (a switched user, not signed out), a
double-click says whose AP Coder is open and asks them to close it, instead of opening theirs under their name.
Keep the data folder on a local disk: the database must not live on a network share. To protect it
against a lost or broken PC, set *Also copy each backup to* in Settings → Data & backups to a OneDrive or
network folder: the daily backups go there, the database with the invoice files, saved emails and attachments it
needs (each day only the new files are copied; that is safe, only the live database must stay local). On a new PC,
install AP Coder, then either copy that folder's contents into the new data folder's `backups` folder and use
*Restore this state* in Settings → Data & backups, or run
`python -m ap_coder backup restore <backup name> --from "<that folder>"` in `scripts\terminal.bat` with AP Coder
closed (`backup list --from "<that folder>"` lists them). The `.env` is not in a backup: set its values again.
