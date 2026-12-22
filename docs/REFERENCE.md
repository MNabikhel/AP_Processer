# AP Coder: the full reference

Everything AP Coder does, page by page and command by command. The short version is the
[README](../README.md); how it is set up and run: [PILOT.md](PILOT.md), [SERVER.md](SERVER.md) and
[HOW_IT_RUNS.md](HOW_IT_RUNS.md).

## What it does, in detail

1. **Reads the invoice on the laptop.** AP Coder uses the PDF's text layer, or local OCR (RapidOCR
   PP-OCRv4, with a PP-OCRv5 second read) for scans and photos. It reads the header, every line, and every
   GST, HST, PST and QST line. Each field gets a measured confidence (*verified*, *likely*, *check* or
   *missing*) and is boxed on the page. The **page reader** (OvisOCR2, a small page-reading model in LM
   Studio) reads every page of every invoice again on its own, in the background, as an independent second
   reader.
2. **Codes each line** to your GL accounts and cost centers. It tries, in order:
   - what AP approved before for that vendor (shortened words, plurals, French or English allowed for);
   - what AP approved for the same item from other vendors, when they agree;
   - the vendor's usual account, once all of its lines went to one account;
   - the local model, only for what is left;
   - then the fixed rules set by AP, applied last, so they always win.

   It can only pick codes from your chart, never invent one. A weak match (the vendor master's default account,
   an account's name) is offered on the review screen, not used on its own. Measured without any AI model in
   [docs/CODING.md](CODING.md): 99.5% of the accounts it fills in are right.
3. **Checks everything in code, not by AI:**
   - totals reconcile;
   - tax = taxable amount × the official rate for the province and date, the right regime, and the QST base;
   - registration numbers;
   - duplicates (also under another vendor name, or already in the ERP), and vendor fraud signals
     (unknown or held vendor, changed GST number or bank account);
   - credit notes, the PO match (price, quantity ordered and received), payment terms and discounts;
   - agreement with past decisions.
4. **Builds the GL distribution.** The posting lines add up to the amount payable to the cent. Recoverable
   GST/HST and QST go to their own accounts; non-recoverable PST is spread over the expense lines.
5. **Review and learning.** AP reviews, corrects and approves. Every approval is remembered and used for that
   vendor's next invoice and trains that vendor's template. With touchless processing turned on, a vendor
   whose own invoices prove at least 99% accurate is approved without a person (see below).
6. **The rest of the AP cycle:**
   - ERP export batches, including JD Edwards E1 F0411Z1/F0911Z1 Z-files;
   - the *Invoice directory* for vendor calls and lookups (filter any column, sort, export), and vendor emails
     drafted for you;
   - second approval above a limit;
   - vendor statement reconciliation and month-end accruals;
   - the sales-tax claim, spend analysis and a duplicate payment audit;
   - the audit trail with a controls report;
   - the business case, built from the pilot's own numbers.

```
invoice (PDF, scan, photo, .eml/.msg) ─► local reader: text layer or OCR ─► fields + confidence, boxed on the page
        └─► page reader (OvisOCR2, every page, in the background) ─► agrees: verified · differs: check
                                                                     │
   fixed rules · vendor history · vendor master · account names ─────┤  local model (LM Studio),
                                                                     │  only for lines still uncoded
                                                                     ▼
            checks: totals · tax math · province rates · QST base · duplicates · fraud · PO match
                                                                     │
                                                                     ▼
            GL distribution ─► review dashboard ─► approve ─► learning memory ─► ERP / JDE E1 export
```

## The AI reviewer

The chat model in LM Studio reviews every invoice before it can be approved without a person: it looks at the
page images and the values AP Coder settled on, and an invoice it disagrees with goes to a person with its reason.
It is also asked whether the document is an invoice or a credit note, and told where on the page two readers differ
(the field and its place, never what either one read), so that it looks there first.
It is on by default (*Settings → Reading*); with no chat model running, invoices wait for a person. A value it
only disputes is never changed: a person decides. When an invoice's amounts don't add up, or its supplier is unsure,
it is asked what is wrong; a correction it gives (a freight charge the reading missed, a tax, the total, the
supplier) is put in only when each amount is printed on the page and the invoice then adds up (a supplier only one
in the supplier list), marked "AI reviewer", and the invoice still goes to a person (`VERIFIER_CORRECTED`, D-263).
Its settings: on or off, which invoices it reviews, and under *For IT* its rounds, its minutes an invoice and how it
answers: thinking first (recommended), or at once, for a computer with a small graphics card, when an invoice it
agrees with still goes to a person (`VERIFIER_NO_THINKING`, D-414). After three reviews in a row the chat model gave
no answer to in its minutes, it pauses itself and says so on Settings → Reading, the review queue and Add invoices;
invoices wait for a person meanwhile, and **Try again** there lets it go on (D-413).
Models and settings: [docs/LM_STUDIO.md](LM_STUDIO.md).

## The finance hub feed

Off by default. Once an Admin turns it on (*Settings → Finance hub*), AP Coder sends six tables (invoices, their
lines, approvals, the Activity log, accuracy and runs) to the company's finance hub on Microsoft Fabric on a
schedule, only what changed: to a shared folder Fabric reads, or to OneLake where the internet is allowed. The
invoice files and vendors' bank details stay in AP Coder. Tables, schedule and setup:
[docs/FINANCE_HUB.md](FINANCE_HUB.md).

## Posting to JD Edwards through the API

Besides the Z-file batch, AP Coder can post approved vouchers to JD Edwards E1 through its AIS server (the
orchestrations in [docs/JDE_ORCHESTRATIONS.md](JDE_ORCHESTRATIONS.md)). Off until an Admin sets it up
(*Settings → JD Edwards E1 → API connection*). Each voucher carries a key (`APC-<installation id>-<invoice>-<batch>`), so a retry never posts it
twice; a voucher that did not reach JD Edwards is tried again after 5, 15 and 60 minutes, then hourly. Turning
JD Edwards on also adds the JD Edwards checks on every invoice. Setup: [docs/JDE_E1.md](JDE_E1.md).

## Server mode

For a team, AP Coder can run on a company server instead of one laptop: HTTPS, logins and five roles, each person
with their own account. It runs as a service (`python -m ap_coder service`: a scheduled task on Windows, a
LaunchDaemon on a Mac, a systemd unit on Linux) and updates with `python -m ap_coder server-update`. Setup and questions: [docs/SERVER.md](SERVER.md).

## How every invoice is read

One way for every invoice, with nothing to configure. A digital PDF, a scan and a phone photo (iPhone HEIC
too) go through the same steps:

- **Every invoice becomes a PDF.** A photo or scan (JPG, PNG, HEIC, TIFF) is turned into a PDF when it
  arrives; the original is kept next to it, and a photo sent twice is still caught as a duplicate.
- **Several files, one voucher.** The pages of one invoice scanned or photographed one by one, or the receipts
  of one expense claim: tick them on the Add invoices page and say which. They are joined into one PDF in the
  order shown and read as one (a claim: each receipt on its own, then one voucher of their lines, each with its
  own receipt's tax); the files are kept and listed on the invoice, and can be made separate invoices again
  while it is in review (D-216).
- **The page's own words.** A digital PDF's text layer is read as it is; a scan or a photo is read by OCR on
  the laptop, with two engines (tilted scans are straightened first).
- **The table finder** (a small layout model, as in CloseDesk, in the offline bundle) finds the line-item
  table on each page, so line items are read from the table alone.
- **OvisOCR2 reads every page too**, digital PDFs included, as an independent second reader. It runs in LM
  Studio, in the background, and is trusted only after its self-test, which runs on its own.
- **The rule reader, the supplier's template and the business checks** (totals, tax, GST/HST number, vendor
  master, PO, duplicates, bank account) compare what the readers found. A field they agree on is
  *verified*; one they read differently is marked *Check*. Line items must agree between the table reading
  and OvisOCR2 (`LINE_ITEMS_AGREE`), or the invoice goes to a person.
- **Hidden text is checked against the page.** On a digital PDF, the text layer is compared with what
  OvisOCR2 sees printed (`TEXT_LAYER_MATCHES_PAGE`). A PDF whose hidden text gives another total than its
  page shows is flagged.
- **A person decides** whenever a reader or a check is unsure. No invoice is approved without a person
  before OvisOCR2 has read it.

*Settings → Reading* shows each reader's state, OvisOCR2's self-test (*Run the self-test again*), its queue,
how often it agrees with the PDF's own figures, and the models in LM Studio. When OCR needs a look (one engine
only, or not installed), it says so right under the LM Studio card, not only in the readers table under *For IT*.

## Touchless processing

Touchless processing is **off** until an AP lead turns it on (*Settings → Automation*, with a confirmation,
recorded in the Activity log). Until then every invoice is approved by a person, and each approval keeps
training its vendor.

- **One switch, one bar.** With the switch on, a vendor goes touchless by itself once it meets the same
  fixed bar as every other vendor: at least 20 reviewed invoices, header fields read right at least 99% of
  the time with 95% confidence since its last correction and at least 98% over its last 200 invoices, and
  the last 10 without a correction. With about 13 header fields an invoice, that usually takes about 20 to
  30 clean invoices.
- **Checked as it goes.** 5% of touchless invoices still go to a person. One correction, or a touchless
  invoice reopened, suspends the vendor until the invoices since show 99% again (about 21 clean ones). An AP lead can *Keep supervised*
  any vendor (*Learning & accuracy → Supplier learning*).
- **Always a person**, whatever the vendor's record: a changed bank account or GST/HST number, any sign of
  a duplicate, an unusual amount, a vendor not in the vendor master or on hold, a credit note, a total
  above the *Largest invoice approved without a person* (5,000.00 CAD by default) or above the
  second-approval limit, an invoice OvisOCR2 has not read yet, and any failed check.
- **Clerks train it.** *Approve & teach* records each corrected field for that vendor and updates its
  template; the confirmation says what was learned and how far the vendor is from touchless. Bulk
  approvals nobody opened don't count toward the bar.

This follows how the AP automation industry does it: one pipeline that uses the text layer when there is
one and OCR otherwise (ABBYY, Google Document AI); agreement between independent readers as the strongest
confidence signal; calibrated confidence per field, with a document touchless only when every field passes
(Rossum); business rules that can block (Rossum, Stampli) and invoices that always need a person
(Stampli); learning per vendor from corrections (ABBYY, Vic.ai); and a random audit sample (AWS Augmented
AI). The numbers to watch are the touchless rate and the error rate of touchless invoices (*Settings →
Automation*): Ardent Partners puts the average touchless rate at 32.6%, and best in class at about 49%.

## Run it by hand (developers)

In an offline bundle, the launcher, the installer and `scripts/fetch_models.py` never go online: packages only
from the bundle's `wheelhouse/` (`pip --no-index`), OCR models only from its `models/`, no `git` update, no
`winget` Python. From the code alone (GitHub's ZIP or a git checkout: no `bundle_manifest.json`, `wheelhouse/`
or `models/`) the launcher's setup downloads what is missing, once, like CloseDesk: packages from PyPI, the
PP-OCRv5 models and the table finder from www.modelscope.cn (or, if that fails, their mirrors: huggingface.co for
the OCR models, github.com for the table finder, D-205), and APProcessor.bat
offers Python 3.12 with `winget`; the dashboard it starts stays offline. `AP_ALLOW_INTERNET=0` forbids those
downloads. **`AP_ALLOW_INTERNET=1`**
(`set AP_ALLOW_INTERNET=1` in cmd, `export AP_ALLOW_INTERNET=1` in bash) also lets `APProcessor.bat
--installer` update a git checkout and the app use a server or Azure on the internet. `scripts/build_offline_bundle.py` sets it for itself (building the
bundle is the one step that downloads). CI's online jobs set it; its offline-bundle job runs without it.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[ocr,dev,parallel]"
python -m ap_coder doctor --online   # the same checks as a start, as a report to paste (troubleshooting)
python -m ap_coder serve             # the dashboard: http://127.0.0.1:8501 (or the next free port)
python scripts/pilot_check.py        # reads the ten samples offline and compares them with their answers
```

### LM Studio settings

Every invoice is coded the same way, with nothing to choose: the header, lines and taxes come from the local
readers, each line's GL account from what AP approved before and the coding rules, and the chat model in LM
Studio (found on its own: the chat model loaded, by AP Coder or CloseDesk, else Gemma 4 12B when it is
downloaded, else Qwen 3.5 9B, never just the first model on LM Studio's list; never OvisOCR2 or an embedding model)
suggests an account for a line nothing was learned for, and reviews each invoice. When LM Studio isn't running, that
line is left for AP and the invoice waits for a person.

**Settings → Reading** shows what was found: each reader's state (the GL coding model among them, e.g.
*qwen3.5-9b in LM Studio*), with a **Check again** button, and *Models in LM Studio* with **Load**.

Qwen 3.5 is asked not to think (`reasoning_effort: "none"`, which LM Studio honours from 0.4.8 on). Replies
are still read when they come wrapped in `<think>` blocks or code fences, or when the answer is left in the
model's reasoning. If the model spends its whole budget thinking, AP Coder reports a plain error instead of
coding nothing silently. Speed and model advice are in [docs/PILOT.md](PILOT.md).

| Setting | Default | |
| --- | --- | --- |
| `AP_LLM_BASE_URL` | `http://127.0.0.1:1234/v1` | any address LM Studio shows; Ollama: `http://127.0.0.1:11434/v1`. On this computer or the office network only: a server on the internet is never asked (developers: `AP_ALLOW_INTERNET=1`) |
| `AP_LLM_MODEL` | empty | empty = the chat model LM Studio has (never an embedding model or OvisOCR2) |
| `AP_LLM_BACKUP_URL` | empty | a second model server with the same models (D-180): the calls go there while the first doesn't answer, and back once it answers well again. The page reader's too, unless `AP_PAGE_READER_BASE_URL` gives it a server of its own (then `AP_PAGE_READER_BACKUP_URL`). On the office network only, as `AP_LLM_BASE_URL`; *Settings → Reading → For IT*, or server.json's `llm_backup_url` / `page_reader_backup_url` |
| `AP_LLM_VISION` | `auto` | whether the chat model also reads each invoice's header from the page images: `auto` when the loaded model can see pages; `on` or `off` to force it |
| `AP_LLM_MAX_PROMPT_CHARS` | `24000` | invoice text sent; a longer one keeps its start and end |
| `AP_LLM_TIMEOUT_SECONDS`, `AP_LLM_MAX_TOKENS` | `600`, `4096` | a laptop without a graphics card is slow |

**Azure is for developers only, but for one reader.** This build never connects to the internet. The exception
(D-245): Azure Document Intelligence, the company's own resource, may be switched on by an Admin (Settings →
Reading) as one more reader beside AP Coder's own; it contacts only its saved endpoint. Otherwise Azure Document
Intelligence and Azure OpenAI are used only when the internet is allowed (`AP_ALLOW_INTERNET=1`) and they are set in
*Settings → Reading → Developer: cloud services* (shown only then); those services then do the reading and
coding instead (`AP_VISION` and `AP_VISION_MAX_PAGES`, default off and 5: whether Azure OpenAI is sent the page
images, and how many). They use strict Structured Outputs, and every check after coding is the same. The offline
installer asks no cloud questions. There is nothing else to choose: the older settings `AP_PAGE_READER`,
`AP_PAGE_READER_SCOPE` and `AP_LLM_PROVIDER` are no longer needed.

### Settings for developers, the benchmark and the server's own processes

No page sets these and a pilot needs none of them; each is read from the environment or the .env. A test
(`tests/ops/test_config_and_cli.py`) checks that every setting the code reads is named in a guide.

| Setting | Who it is for | What it does |
| --- | --- | --- |
| `AP_PAGE_READER_MODEL` | developers | names the model that reads pages instead of finding OvisOCR2 by itself (one that can see pictures; a general model reads pages only when named here). Remove the line to go back to the automatic choice |
| `AP_DEVELOPER_TOOLS` | developers | `1` shows the developers' pages on this computer (Learning → Readers, the training data, What's new for developers), as the switch on Settings → About does; shown as on there, never saved |
| `AP_ENV_FILE` | the dashboard, set by `--env-file` | the .env the dashboard reads again for every page; else the data folder's, then the current folder's, then the project's |
| `AP_DEMO` | `scripts/demo.bat`, `scripts/demo.command` | `1` with `AP_PRIVATE_DIR` naming a folder of its own: the live demo (`docs/DEMO_RUN_SHEET.md`). A new folder opens ready to give, without signing in (never the laptop's own folder), and has the Time saved page (/time-saved, with the time each invoice was open on the review screen: recorded in a demo only) |
| `AP_MY_INVOICES` | `scripts/my_invoices.bat`, `scripts/my_invoices.command` | `1` makes the demo's launcher use the folder `APCoder-my-invoices` instead of `APCoder-demo`, to try invoices of your own ([PILOT.md](PILOT.md#try-ten-of-your-own-invoices)) |
| `AP_DEMO_MODELS` | the release check | `1`: the live demo asks LM Studio's models too; it asks none by default, so it goes the same on every laptop |
| `AP_READ_PAGES` | the benchmark, developers | how many pages of a file are read on this computer (default 60: the first ones and the last five) |
| `AP_OCR_ENGINE` | the benchmark | forces the OCR engine (`ppocrv4` or `ppocrv5`); default: PP-OCRv4 when its models are there |
| `AP_OCR_CACHE` | the benchmark | a folder where each scan's OCR reading is kept between runs (never pruned) |
| `AP_STACK_DUMP_SECONDS` | the benchmark | every that many seconds, the background process's threads written to `logs/background-stacks.log` (unset: never) |
| `AP_FAILOVER_SHARED` | the benchmark | `0`: each of the server's processes keeps its own record of which model server answers (D-180), to measure what sharing it gives |
| `AP_LLM_SLOTS_DIR` | the company server, set by `serve --server` | the folder of the model servers' slot locks and failover state its processes share (D-111); never set by hand |
| `AP_SHARED` | a laptop shared with colleagues, set by `share` | `1` for the server `share` starts: a browser that reached it under a name it does not know is told the share's own way to add the name, not the service's (B-3574), Settings → About says how the laptop is updated, not the server's way (B-3611), and Settings → Reading says the laptop's way to put the second OCR engine back, not the server's next server-update (B-3751); never set by hand |
| `AP_CAPTURE_NUMBER` | the company server, set for each capture process | which capture process it is, for its log (D-168); never set by hand |
| `AZURE_DOCUMENT_INTELLIGENCE_LOCALE`, `AZURE_DOCUMENT_INTELLIGENCE_PAGES` | developers (`AP_ALLOW_INTERNET=1`) | the cloud reading's language hint and the pages sent (`1-3`; default all) |
| `AZURE_OPENAI_TEMPERATURE`, `AZURE_OPENAI_SEED`, `AZURE_OPENAI_REASONING_EFFORT` | developers (`AP_ALLOW_INTERNET=1`) | the cloud coding's sampling: 0 (`none` sends none), 42, the reasoning effort (unset: the model's own) |
| `AZURE_OPENAI_MAX_OUTPUT_TOKENS`, `AZURE_OPENAI_TIMEOUT_SECONDS`, `AZURE_OPENAI_MAX_RETRIES` | developers (`AP_ALLOW_INTERNET=1`) | the cloud coding's answer length, wait and retries: 8000, 120, 5 |
| `AZURE_OPENAI_SUPPORTS_VISION` | developers (`AP_ALLOW_INTERNET=1`) | whether the deployment can be sent page images (unset: worked out from the model) |

### Page reader: OvisOCR2 reads every invoice as a second reader

OCR misreads digits on phone photos and poor scans. The page reader, OvisOCR2, is a small vision model that
reads the page image on its own and writes out its text and tables, on every page of every invoice: digital
PDFs, scans and photos (iPhone HEIC photos too). AP Coder reads that with the same rule reader and compares it
with the PDF's text or OCR, field by field:

- both read the same value: the field can be *verified* (two independent readers agree, and the checks pass);
- they read different values: the field is marked *check* for AP;
- only the page reader found it: *likely* at best;
- on a digital PDF, the page as printed is checked against the text hidden in the PDF
  (`TEXT_LAYER_MATCHES_PAGE`): an edited PDF whose text says another total than its page shows is flagged.

**Nothing to set up.** OvisOCR2 is in LM Studio already (installed by IT with the chat model: the *bartowski*
build at **Q8_0**, about 1 GB) and AP Coder finds it on its own, on the same LM Studio as the chat model, and
has LM Studio load it when there is a page to read. Nothing is downloaded: AP Coder never connects to the
internet. Before it reads any invoice it tests itself on a scan of a sample invoice whose answers are known
(10 to 20 minutes on a laptop, once per model), on its own, with no button to press; a failed test is tried
again a day later, or with *Run the self-test again* in *Settings → Reading*. No other model reads pages instead: without OvisOCR2 the invoices are read by the PDF's text and
OCR alone, they wait for a person, and a banner on the Import invoices and Review pages says so.

It reads in the background while the dashboard is open (or overnight: `python -m ap_coder read-pages
--minutes 240`) and never holds up *Import invoices*. An invoice is in the review queue at once, read by the
PDF's text or OCR; its fields update when the page reader is done, unless AP has started editing it. No invoice
is approved without a person before the page reader has read it.

**Measured** on 9 real scans with known answers ([details](CAPTURE_DESIGN.md#measured-with-ovisocr2)):
OCR alone read 87 of 91 header fields right and verified 41; with the page reader, 91 of 91 right and 81
verified, line items 56 of 56 (31 with OCR alone), and no wrong value verified. A page takes minutes on a laptop
CPU, so it reads in the background.

**Building confidence for touchless processing.** Every approval scores each reader (OCR, the page reader,
the supplier's template, the AI) against what AP approved. *Learning & accuracy → Readers* shows each
reader's record, field by field. The same approvals tune the confidence labels to your own invoices (local
calibration, on top of the benchmark). *Export training data* packs the approved invoices (page images and
the approved fields) to fine-tune a vision model on them later.

## Dashboard

The dashboard is a local web app, hosted the same way as CloseDesk: a small FastAPI server (run by uvicorn) on
this computer, at `http://127.0.0.1:8501`, opened in your usual browser. Nothing is installed in the browser and
nothing is served to the network: it listens on `127.0.0.1` only (set `AP_DASHBOARD_ADDRESS=0.0.0.0` to let
colleagues on the office network open it; each of them gives their name once, on a "Who are you?" page, and their
approvals and changes are recorded in that name and with their computer's address, while the laptop's sign-in is
off: with it on, its Admin signs in, at the laptop only, D-243), refuses requests addressed to
any other name, and only its own pages can change anything. The launcher starts it (`python -m ap_coder serve`), opens the browser once it answers, and
on the next double-click finds it through `GET /healthz` and opens it instead of starting a second copy. An update
stops the running one cleanly (`POST /shutdown`, with a token only this computer's data folder holds) before the new
version takes over. Fonts, icons and scripts all come from the app; nothing is loaded from the internet.

The left rail shows the seven pages a pilot tester uses every day (Review queue, Import invoices, Invoice directory,
Exports, GL accounts & tax, then Settings and Help, always on screen); the others are folded under **More**, which
opens by itself on one of its pages and otherwise stays as the browser left it. The first column below is the
page's breadcrumb. Each page has its own address, so a page (or an invoice, `/review/<id>`) can be bookmarked or
opened in a second tab.

| Rail section | Page | What it does |
|---|---|---|
| Work | **Review queue** | Today's work, the queue (filter, search and sort in the address), bulk approval of clean invoices, and the Second approval, Parked, Approved and Failed / rejected tabs. Each invoice opens its **review screen** (`/review/<id>`): the invoice image beside the editable header (incl. PO #, payment terms, due date, the tax numbers, which the vendor list fills when none is printed, and *Pay from*, the company bank account that pays it; the vendor's bank details as printed are shown read-only for the fraud check); live **Checks**, each with what to do; the line grid (GL account and cost center dropdowns of your codes); tax lines with a tax-check table; the **PO match**; **GL suggestions** for lines the AI could not code; *Split a line* across GL accounts / cost centers, by percentage or amount (a split button on each line); a GL posting preview. *Approve & teach*, *Reject*, *Delete*. The queue shows due dates and discount deadlines, can be sorted by due date, and clean invoices can be approved in bulk. A **Second approval** tab holds invoices over the approval limit; *Park* sets aside an invoice waiting for information (**Parked** tab); **Notes** keep the team informed. |
| Work | **Import invoices** | Upload files or saved emails (`.eml`, or `.msg` from classic Outlook), or process new files dropped into the data folder's `invoices/` (or run `watch`). Each email is **sorted** (invoice, credit note, statement, payment reminder, bank-detail change, not for AP): only invoices and credit notes reach the review queue, and *Emails that need a person* lists the rest, bank-detail changes first as possible fraud. Getting the AP mailbox's emails there: [docs/MAILBOX_SETUP.md](MAILBOX_SETUP.md). |
| Work | **Invoice directory** | Every invoice in one table, like JD Edwards' query by example: a filter box over each column (vendor, invoice and PO number, dates, amounts, status, GL account, approver, export batch; `north*`, `>1000`, `2026-07..2026-09`), sort by any heading, 100 a page, the columns chosen and ordered, layouts saved by name (one opens first), and the filtered rows exported to Excel or CSV. Each row says where the invoice is (in review, parked and why, approved by whom, exported in which batch, rejected); the quick search finds a vendor's invoice by number or amount, in the ERP register too. |
| Close & compliance | **Exports** | Approved invoices go to the ERP in batches (Excel, CSV, or a **custom CSV layout** matching your ERP's import); each invoice once; any batch can be downloaded again or undone; **approved PDFs** (stamp and coding page) per batch. Import the ERP's invoice register to catch bills already entered there. |
| Close & compliance | **Month-end** | The accruals schedule: received not invoiced (from POs), invoices not in the ERP yet, expected recurring invoices; by GL; CSV. |
| Close & compliance | **Sales tax** | GST/HST (ITCs) and QST (ITRs) to claim back for a period, by tax and rate, with the claims to check before filing (no valid registration number on the invoice, foreign currency); PST / QST possibly to self-assess; CSV. |
| Close & compliance | **Vendor statements** | Upload a vendor's statement of account: matched, amount differs, not received, not on the statement; a workbook or CSV of it. |
| Master data | **Vendors** | Import the **vendor master** from the ERP (vendor IDs in exports, unknown vendors flagged, vendor terms, default GL); spend, AI accuracy and controls per vendor (hold, expected GST/HST number, notes); recurring vendors and late invoices. Each vendor opens its own page (`/vendors/<its key>`): what the vendor master and JD Edwards' vendor information list keep of it, the coding learned and, with the past invoice coding loaded, its accounts' shares, the tax numbers and bank account its invoices carried (the last 4 digits), all its invoices with the account each is paid from, and its controls. |
| Master data | **Purchase orders** | Import open POs (one row per line, received quantities optional); what has been invoiced against each; close, reopen, delete. |
| Master data | **GL accounts & tax** | Import GL accounts (cost codes) from CSV/Excel by choosing the **code**, **description** and **category** columns; edit, categorise, delete. Optional cost centers. Tax treatments and GLs. Coding policy. **Bank accounts** (optional): your company's own accounts (code, name, currency, cash GL, a default per currency), imported from CSV/Excel or typed in, only their last 4 digits ever shown; each invoice's *Pay from* is picked from them and exported. |
| Master data | **Coding rules** | Lines that always go to one account (a vendor and/or words → GL account and cost center; with a chart of accounts loaded, one account string `business unit.object.subsidiary`, refused when the chart does not have it or it takes no postings), with rules suggested from past coding. Anyone who reviews invoices changes them (on the company server a Clerk and above). **History**: every rule added, changed or removed, who and when, each with **Undo** (it asks first when the rule changed again since). Each rule says how many lines on how many invoices it coded, with a link to those invoices in the directory (D-217). |
| Analytics | **Learning & accuracy** | AI accuracy against the 90% target, weekly trend, per-vendor accuracy, most common corrections, and the coding memory itself (every line AP confirmed, corrected or coded; *Forget* a wrong one), and the **Lessons** tab (a correction AP keeps making, with AP's reason). *Teach from past coding* imports posted AP lines of any period from the ERP. *Supplier learning* is the per-vendor training view: what each vendor's invoices taught, how often a field was corrected, how far it is from touchless, and *Keep supervised*. *Readers* scores each reader (OCR, page reader, template, AI) against AP's approvals and exports the training data. |
| Analytics | **Spend** | Spend by month (by GL category), top GL accounts, vendors and cost centers, net of recoverable tax; **all invoice data as Excel** (invoices, lines, GL posting) for pivot tables or Power BI (on the company server made in the background, then downloaded: D-156). |
| Analytics | **Insights** | From 20 approvals on: straight-through rate, hours saved, a monthly projection; AP operations (queue ageing, days to approve, discounts approved in time); a one-page business case to download. |
| Analytics | **Activity** | The audit trail (who did what, with every change to the AI's coding), filterable, CSV; the **controls report** for internal audit; a link to the **duplicate payment audit**, which is on Exports (number typos, same bill under two vendor names, same amount days apart, also against the ERP register). |
| System | **Settings** | Opens on **Review:** one form, one Save: your name (per Windows user), your province, your company's names (never read as an invoice's supplier), approval limit, default payment days, exchange rates, and under *Advanced* the review threshold, only-my-GL-codes and when to ask why (after the same correction made several times, and after a surprising one: D-218). **Reading:** whether LM Studio runs (with **Check again**), OvisOCR2's self-test and queue, the AI reviewer; under *For IT* how every invoice is read, each reader's state and the models in LM Studio with **Load**. **Automation:** the touchless switch (off for the pilot and until the company's AI team has reviewed it, D-144), the largest invoice approved without a person, the bar every vendor must meet, what always goes to a person, touchless rate and errors found. **Data & backups** (backups and restore, the time of day the daily backup is made, an optional second backup folder, e.g. OneDrive), **About** (what is shown: *Show JD Edwards settings* adds the **JD Edwards E1** tab, its export format and the JD Edwards checks on every invoice, *Show developer tools* adds Learning → Readers and the training data; folders for IT), **Finance hub** (the feed for the finance hub, off by default: [docs/FINANCE_HUB.md](FINANCE_HUB.md)). Seven tabs in all, with JD Edwards E1 shown. The optional Azure Document Intelligence reader (D-245) has a card of its own under Reading (*/settings/azure-check*), the Admin's, in the offline build too (off until they switch it on). |
| System | **Help** | Quick start, every check explained, questions, shortcuts. |

## Canadian sales tax

Rates live in [`data/canada_tax_rates.csv`](../data/canada_tax_rates.csv) with effective dates. For
example, Nova Scotia HST was 15% until 2025-03-31 and 14% from 2025-04-01. When a rate changes,
put a copy of that file in your data folder (`canada_tax_rates.csv`) and edit the copy: it is used
instead of the shipped one and survives updates.

| Check | Severity |
|---|---|
| Tax amount ≠ taxable amount × rate (±1¢ per line of vendor rounding) | error |
| Tax type not levied in that province (e.g. PST in Ontario) | error |
| QST calculated on the GST-inclusive amount | error |
| Tax lines don't add up to the tax total | error |
| Tax type charged but no GL mapped in Tax setup | error |
| Rate differs from the official rate for the province and invoice date | warning |
| Wrong regime for the place of supply (e.g. GST only in an HST province) | warning |
| PST/QST not charged where expected (self-assessment may be required) | warning |
| Lines marked as taxable don't add up to the taxable amount | warning |
| GST/HST or QST registration number malformed, or missing from $100 ($30 before 20 April 2021) (needed for ITC/ITR) | warning |
| GST/HST (or QST) charged by a supplier in a closely related election with you (ETA s.156; GL accounts & tax) | warning |

Posting treatment per tax type is configured in the dashboard:
- *Recoverable* posts to its own GL account. This is the default for GST, HST and QST.
- *Add to each expense line's GL* allocates the tax pro rata across the lines it applies to. This is
  the default for PST.
- *Separate expense GL* posts it to one account of your choice.

## Learning from reviewers

This is a memory of your team's decisions. No model is retrained.

- **On approval**, each line is stored with the AI's suggestion, the final coding, the reviewer,
  and whether the reviewer *confirmed* or *corrected* it.
- **On the next invoice**, the vendor is recognised in the document. That vendor's past decisions,
  plus similar lines from other vendors, are added to the prompt; corrections are marked as
  explicit overrides. A correction therefore takes effect immediately.
- **Reinforcement:** if the AI agrees with an established pattern for that vendor, the dashboard
  says so. If it disagrees, the line is flagged `HISTORY_CONFLICT`.
- **Accuracy** (lines confirmed ÷ lines reviewed) is tracked overall, weekly and per vendor.

## Commands

| Command | Purpose |
|---|---|
| `serve [--port] [--host] [--no-browser]` | The dashboard: a local web app on `127.0.0.1` (default port 8501, or the next free one), opened in the browser. `dashboard` is the same command. Server mode: `--server`, with `--certfile` and `--keyfile` (HTTPS), `--proxy` (a reverse proxy's address) or `--insecure-http` (a first test only); see [docs/SERVER.md](SERVER.md). |
| `service install\|remove\|start\|stop\|status` | The company server: run AP Coder as a scheduled task on Windows (not a Windows service), a LaunchDaemon on a Mac, a systemd unit on Linux. |
| `share [--stop] [--allow-folder FOLDER]` | One laptop serving a few colleagues, with sign-in: checks what is missing (the certificate, the first Admin, the firewall rule) and says the next step, makes what needs no administrator rights, then serves until its window is closed or `share --stop`. `--allow-folder`: a folder Admins may choose for the backups' second copy (also while it is being shared: followed with no restart). See [docs/SERVER.md](SERVER.md), section 16. |
| `server-update [bundle] [--back]` | The company server: install a new offline bundle, or go back to the previous version. |
| `users add\|list\|reset\|reset-2fa\|deactivate\|activate\|role` | Server mode: the people who log in, and their roles (`reset-2fa`: forget a person's authenticator app, a phone lost or replaced). |
| `backup now\|list\|check\|restore [name] [--from FOLDER] [--yes]` | Backups of the database and the invoice files: make one now, list them, check that every file of one (or of each) is there and undamaged, restore one. `--from`: the backups in another folder (the second backup folder on a network share). See [docs/SERVER.md](SERVER.md). |
| `jde test\|sync\|status [--retry]` | The JD Edwards API connection (AIS): test it, sync the master data (what changed since the last sync; `--full` everything, as once a week), show the vouchers waiting (and send them now). See [docs/JDE_E1.md](JDE_E1.md). |
| `chart import\|settings\|show\|rebuild [--chart FILE ...] [--business-units FILE] [--anyway]` | The chart of accounts and the business units from JD Edwards' own exports (.xlsx, as they come) or a query's text (.csv, or tab-delimited .txt/.tsv, UTF-8 or UTF-16, streamed from disk; several `--chart` files are one import, read in full before one swap: D-272): import them, so that each line's account is checked on its business unit (`--anyway`: a chart exported without its posting edit or Subsidiary column, or a refresh that looks cut short, refused otherwise); `settings` shows and changes the accounts never offered, the posting edit codes AP may post to, the skip words and the home business unit; `show` says what is imported; `rebuild` works the GL accounts and cost centers out again from the chart. See [docs/JDE_E1.md](JDE_E1.md). |
| `hub export\|status [--full] [--dry-run]` | The finance hub feed: send what changed, or show how the last run went. See [docs/FINANCE_HUB.md](FINANCE_HUB.md). |
| `pilot-score --vouchers FILE [--distribution FILE]` | The pilot's score: what AP Coder approved against what AP posted in JD Edwards (the parallel week against production, the live weeks against what AP posted after review). |
| `pilot-score --journal [FILE] [--hold-out N]` | How AP Coder would have coded past vouchers: the last N months (default 2) of the Transaction Journal held out and coded from the months before, in a temporary database ([PILOT.md](PILOT.md#how-well-would-it-have-coded-past-invoices)). |
| `pilot-score --proposed --vouchers FILE [--journal FILE]` | What AP Coder proposed for the invoices here, in review or approved, against the vouchers keyed for them: the voucher list and the journal, compared by account, then line by line in the pilot gate's words (coded alone, right when coded alone, your account among the first three; the same table opens `pilot-score --journal`'s report). |
| `demo [--remove]` | Load (or remove) the demo invoices and sample POs; no Azure needed. |
| `watch [folder] [--every 60] [--once]` | Keep processing new files dropped in the invoices folder (scanner, mail rule, Task Scheduler). |
| `doctor [--online]` | Setup, reference-data and tax-mapping check, and Azure Document Intelligence's state (off, on, not reached); with `--online`, also the LM Studio dry run and, while Azure Document Intelligence is on, its model's description from its endpoint (no invoice sent; Azure OpenAI only with `AP_ALLOW_INTERNET=1`). No secrets or URLs in the output. |
| `read-pages [--minutes 60] [--invoice ID] [--test]` | Read the invoices waiting for the page reader, then stop (Task Scheduler overnight); `--test` runs its self-test again. |
| `export-training [--out PATH] [--since DATE]` | ZIP of approved invoices (page images and approved fields) to train a vision model on; stays local. |
| `process <files/dirs…>` | Batch pipeline. Results go to `<data folder>/output` **and** the dashboard queue (`--no-db` to skip). Uses the learning memory. Skips files already processed (`--force` to redo). |
| `share-report [--include-codes]` | Redacted summary of the dashboard database (or an output folder): no vendor names, amounts, descriptions or file names. |
| `extract <files/dirs…>` | Document Intelligence only; writes `.extraction.md` and raw `.di.json`. |
| `labels` / `evaluate` | Spreadsheet-based ground truth and scoring, as an alternative to dashboard review. |
| `schema` | Developers: prints the strict JSON Schema a cloud build (`AP_ALLOW_INTERNET=1`) sends to Azure OpenAI. The offline build sends nothing. |

Reference data comes from the dashboard database once GL accounts are imported. For command-line
use without the dashboard, CSV files are looked up in this order: `AP_REFERENCE_DIR`, then
`<data folder>/reference/`, then the samples in `data/`. Individual files can be given with `--coa`,
`--cost-centers`, `--tax-mapping` and `--policy`; with the dashboard database, the last three apply on top
of it (`''` leaves one out).

**Data folder.** The database, invoices, outputs and the `.env` live in one folder: the
`AP_PRIVATE_DIR` environment variable if set, else the folder chosen in the installer (recorded in
`~/.ap_coder/settings.json`), else `private/` inside the project. The `.env` is read from the data
folder first, then the current folder, then the project folder.

CSV files may be saved as "CSV UTF-8" or plain "CSV" from Excel; both encodings are read.

## Output

Each invoice produces the original target fields plus the Canadian tax fields, and a computed
`gl_distribution` (abbreviated here; this is the BC sample):

```json
{
  "vendor_name": "Pacific Office Supply Ltd.",
  "invoice_number": "PO-77120",
  "invoice_date": "2026-10-05",
  "currency": "CAD",
  "supplier_province": "BC",
  "ship_to_province": "BC",
  "gst_hst_registration_number": "555666777 RT0001",
  "qst_registration_number": "",
  "subtotal": 2726.0,
  "tax_lines": [
    {"tax_type": "GST", "province": "", "rate": 0.05, "taxable_amount": 2726.0, "tax_amount": 136.3},
    {"tax_type": "PST", "province": "BC", "rate": 0.07, "taxable_amount": 2726.0, "tax_amount": 190.82}
  ],
  "tax_total": 327.12,
  "grand_total": 3053.12,
  "confidence_score": 0.93,
  "line_items": [
    {
      "line_number": 2,
      "description": "Dell 27\" monitor P2725H (G, P)",
      "quantity": 4, "unit_price": 329.0, "amount": 1316.0,
      "predicted_gl_code": "6010",
      "predicted_cost_center": "CC400",
      "taxes_applied": ["GST", "PST"],
      "reasoning_justification": "Monitors below the capitalisation threshold; GST 5% + BC PST 7%."
    }
  ],
  "gl_distribution": [
    {"kind": "expense", "line_number": 2, "gl_code": "6010", "cost_center": "CC400",
     "net_amount": 1316.0, "non_recoverable_tax": 92.12, "amount": 1408.12, "description": "Dell 27\" monitor P2725H (G, P)"},
    {"kind": "tax", "line_number": null, "gl_code": "2310", "cost_center": "",
     "net_amount": 0.0, "non_recoverable_tax": 0.0, "amount": 136.3, "description": "GST 5% (recoverable)"}
  ]
}
```

## Design decisions

- **Local first.** The reader, the checks, the GL distribution and the learning run on the laptop with no
  AI at all. A model only fills accounts nothing else could code, so a small local model is enough, and a
  slow or missing model never stops an invoice from being read and checked.
- **Structured Outputs, natively enforced.** The schema (`ap_coder/core/schema.py`) follows strict-mode
  rules: closed objects, all properties required. A Pydantic mirror re-validates values (dates,
  provinces, tax types, rate ranges). If that fails, the model gets one repair round-trip.
- **Codes cannot be invented.** Your GL codes (excluding the tax accounts) and cost centers are
  embedded in the schema as `enum`s, plus an `UNASSIGNED` escape hatch. Very large charts fall
  back to free text plus local validation (`AP_CONSTRAIN_CODES`).
- **The AI reads; code does the arithmetic.** The model copies tax lines exactly as printed.
  Rates, regimes and amounts are verified in Python, and the GL distribution is computed in
  Python. An invoice whose posting does not equal the amount payable to the cent is flagged
  (`POSTING_UNBALANCED`) before it can be approved without an override.
- **Model-agnostic and ready for vision.** With Azure, capabilities are inferred from
  `AZURE_OPENAI_MODEL_NAME`:
  - reasoning models get `reasoning_effort` instead of `temperature`/`seed`
  - `--vision` sends page images to models that can read them
- **Prompt-cache friendly.** Instructions and reference data form a stable system prompt. History
  and the document go in the user message.
- **Cheap iteration (Azure).** Document Intelligence results are cached by file hash, so re-runs only pay
  for the LLM.
- **Enterprise auth.** Without keys, both services use Entra ID (`DefaultAzureCredential`). The
  SDK retries 429 and 5xx responses with backoff.

## Invoice capture and supplier autonomy

Next to the AI coder, AP Coder reads every invoice itself and shows *where* each value is printed
(design and benchmark: [docs/CAPTURE_DESIGN.md](CAPTURE_DESIGN.md)):

- **Several readers per field:** the PDF's text layer or OCR (RapidOCR, local: `pip install -e .[ocr]`), a rule reader
  (labels in English and French, header grids, totals blocks), the supplier's learned template, OvisOCR2's
  reading of the page image, and the AI's (and, for developers, Document Intelligence's) answers located
  back on the page.
- **Checks a misread cannot pass:** subtotal + charges + taxes = total, official tax rates, GST/HST
  check digit, vendor master, due date = invoice date + terms.
- **A confidence per field, measured on a benchmark** of thousands of random invoices with known
  answers (`python -m ap_coder.bench run`), shown as *verified*, *likely*, *check* or *missing*.
- **The review screen** shows the invoice page with every field boxed in its status colour. Click
  a field to find it on the page; *Teach a field* lets AP click the words that hold a value, and
  the supplier's template learns it on approval.
- **Autonomy per supplier:** with touchless processing on (*Settings → Automation*), a supplier whose own
  confirmed invoices show at least 99% field accuracy (lower confidence bound, at least 20 invoices, the
  last 10 clean) goes touchless by itself. Its invoices are then approved without a person only when every
  printed field is *verified*, every check passes and nothing on the *Always a person* list applies; 5%
  are still audited, and one correction suspends it (*Learning & accuracy → Supplier learning*; see
  [Touchless processing](#touchless-processing)).
- **JD Edwards EnterpriseOne:** approved invoices export as F0411Z1/F0911Z1 Z-file batches for
  R04110ZA ([docs/JDE_E1.md](JDE_E1.md)).

## Project layout

```
ap_coder/            the package: its map is CLAUDE.md's "Where things live", then each package's __init__.py docstring
data/                sample GL accounts, cost centers, tax rates and mapping, coding policy, POs, a statement
samples/             10 synthetic invoices (ON, QC, BC, AB, MB, NS, SK, US, a credit note) + ground truth
scripts/             launch.py (the launcher: set up, start the dashboard, open the running one), running.py (finds
                     and stops a running AP Coder), upgrade.py (updates over an older install), first_run.py,
                     check_deps.py, fetch_models.py (launcher steps), pilot_check.py, build_offline_bundle.py,
                     sample invoice generator; ci/old_versions.py (installs each older version and checks the
                     update over it); ci/perf_timing.py (a stopwatch, not a test, run by hand before and after a
                     speed-up: times /review, an invoice's page, a bulk approval and find_by_hash on a made-up
                     database of about 3,000 invoices; --invoices, --bulk, --repeat); release_proof.py (a release's update test in one command, Linux or a Mac:
                     an older build unzipped and used, "Update now?" answered in its window, the data compared
                     table by table; --from OLD --to NEW, each a release tag or a ZIP; AP_ALLOW_INTERNET=1)
APProcessor.bat      the one-click launcher (Mac/Linux: APProcessor.command)
docs/                PILOT.md (offline pilot), GETTING_STARTED.md (step by step on enterprise data), QUICK_START.md
                     (the pilot tester's one printable page), HOW_IT_RUNS.md
                     (launcher, update, server, files, network), UPGRADING.md (from each older version),
                     WHATS_NEW.md, PILOT_PLAN.md, CODING.md (GL coding without an AI model), SALES_TAX.md
                     (place of supply, taxes per line, the math), SERVER.md (a company server, for IT),
                     FINANCE_HUB.md (the hub feed), JDE_E1.md (JD Edwards: Z-files and the API),
                     JDE_ORCHESTRATIONS.md (the AIS orchestrations), LM_STUDIO.md (models and settings),
                     MAILBOX_SETUP.md (the AP mailbox), CAPTURE_DESIGN.md (how invoices are read, measured),
                     screenshots/
private/             git-ignored: default data folder when the installer is not used
tests/               offline test suite (Azure clients and LM Studio mocked)
```

Check a change with `python scripts/check.py` (ruff on the changed files, then their tests: a minute or two).
`pytest` runs all but the slow tests: about 10,000 tests in about 15 minutes. `pytest -m ""` runs everything, as CI does:
about 11,000 tests in about 37 minutes, the browser tests skipping as they do without Playwright and Chromium; with them
they run too, about 13 minutes more (CI runs them in a job of their own). Both serially on a quiet 4-core machine
(November 2026: the sums of tests/test_times.json, which CI measures every night: `python -m tests.times pull`, D-339,
brings them in); beside other runs on the same cores, about one and a half times that. CI splits the whole suite
across its machines: a pull request's checks take about 23 minutes, main's after a merge about 35. A branch with no pull
request yet: `gh workflow run ci.yml --ref BRANCH -f scope="as a pull request"` runs a pull request's jobs; without
`-f`, all of main's (D-451). Lint with `ruff check ap_coder tests scripts && ruff format --check ap_coder tests scripts`.

## Phase 2 hooks (beyond the pilot)

Built since: **a shared dashboard with sign-in** (server mode: HTTPS, logins and five roles,
[docs/SERVER.md](SERVER.md)), **posting to the ERP** (the JD Edwards AIS API, [docs/JDE_E1.md](JDE_E1.md))
and **reporting tables** (the finance hub feed for Microsoft Fabric, [docs/FINANCE_HUB.md](FINANCE_HUB.md)).
Still ideas:

- **Ingestion:** Logic Apps / Power Automate → Blob Storage → a Service Bus message → a worker
  calling `InvoicePipeline.process()`. Locally, `watch` already processes a shared folder.
- **Throughput:** Service Bus absorbs month-end spikes. Set worker concurrency to the Azure OpenAI
  tokens-per-minute quota.
- **Human-in-the-loop at scale:** the store's invoice, feedback and metrics tables map directly to
  Dataverse, for a Power Apps version of the review screen, or Entra ID sign-in in place of server mode's own
  logins.
