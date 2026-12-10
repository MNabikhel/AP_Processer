# AP Coder

An offline accounts-payable app for Canadian invoices, on one laptop (or a company server: docs/SERVER.md): it reads
each PDF or picture locally, codes the GL accounts and cost centers, checks GST/HST/PST/QST and the math, learns from
what AP approves, and exports approved invoices to JD Edwards E1 or Excel/CSV. People review on a local dashboard
(FastAPI) at 127.0.0.1 (or a company server: docs/SERVER.md).

This codebase is yours: what it's for and how it's built are your call, and you'll keep building on it.

A company's own repository is downstream of this one (D-389): it pulls each tested release; its values come by
imports and Settings, never by a change to the code. Working there? Start with `docs/HANDOFF.md`.

Code: `ap_coder/` (`core` store and settings, `ai` pipeline and models, `coding` tax and checks, `erp` exports and
reports, `intake` pictures and emails, `ops` command line and doctor, `capture` document reading, `web` the dashboard,
`bench` the accuracy benchmark). `scripts/`: launcher, installer, update, offline bundle. `tests/`: pytest. `docs/`:
guides, the bug log (BUGS.md), decisions (decisions.md; new entries: docs/bugs/, docs/decisions/) and the owner's to-do
list (TODO.md), their older entries in full in `docs/archive/`. Search the code to find things; the code is the
reference.

## Where things live
A package's map is its `__init__.py` docstring: read it before searching.
- One invoice, start to end: `ai/pipeline.py` (`finalise_coding`); the schema: `core/schema.py`. Reading: the rule
  reader `capture/reader/` (parts: labels, values, spatial, patterns, totals, line_items, entry: `read_fields`); the
  vision model `ai/page_reader.py` (its queue `page_worker.py`); their merged result `ai/reading.py`; the plain text
  `capture/transcript.py`. The local chat model (LM Studio): found `ai/local_llm.py`, asked `ai/inference.py`; with
  none, `ai/offline_coder.py`. The AI reviewer (checks the whole invoice in the background) `ai/verifier.py`; its
  corrections the math confirms, for an invoice with a problem `ai/corrections.py`.
- Touchless (approved with no person): `capture/workflow.py` (`autonomy_decision`), what always needs a person
  `capture/supplier.py` (`touchless_gates`). Learning from approvals: `core/memory.py` (`vendor_key`: a name's key; the
  vendor an invoice is filed under: `Store.vendor_key_for`), GL suggestions `ai/suggest.py`, AP's corrections
  `ai/lessons.py`. Purchase orders: matching `coding/po.py`, kept in `core/store/purchasing.py`.
- The database (`Store`): `core/store/`, one part per subject; its schema `_base.py` (`SCHEMA_VERSION`), an older one
  updated `migrations.py`; SQL only in the store, SQLite's own behind `dialect.py`. Settings
  `core/config.py` (the .env; the data's own: `Store.get_setting`), the data folder `core/paths.py`, the dashboard's
  HTML pieces `core/ui.py`, the command line `ops/cli.py` (`build_parser`). Who the reviewer is: `web/identity.py`.
  Server mode: `web/roles.py` (each route's permission rule: `tests/web/test_roles.py`), the permissions
  and built-in roles `core/permissions.py` (access frozen in `tests/web/test_role_permissions.py`), the Admin
  panel `web/pages/admin.py`, `web/access.py`, `web/pages/login.py`; service and updates `ops/service.py`,
  `ops/server_update.py`; the owner's laptop serving colleagues `ops/share.py`; the pilot tester's guide walked
  `scripts/ci/first_day.py` (Windows CI `windows-first-day`). How it starts, updates and touches the
  network: `docs/HOW_IT_RUNS.md`; the problems log `core/problems.py` (`core/store/problems.py`).
- With a JD Edwards chart of accounts loaded (the one-laptop guide: `docs/PROTOTYPE.md`): a line's account string
  `business unit.object.subsidiary` is joined and split only in `core/chart.py` (`AccountPairs`: which pairs exist and
  can be posted to), answered from the database, never held in memory (`core/store/chart_index.py`); the chart's tables
  `core/store/chart.py`, its reader `core/chart_file.py`; the past invoice coding (journal) `erp/journal.py` +
  `core/store/journal.py`, the suggestions from it `ai/supplier_prior.py`; the 30-character remark `coding/remark.py`;
  each line's taxes `coding/taxmath.py` (`invoice_taxes`); the review row with one Account box `web/account_lines.py`;
  the uploads `web/pages/jde_files.py` (all in one workbook `web/pages/jde_workbook.py`; the pilot tester's ReportsNow
  build sheet `bench/jde_exports.py` `BUILD_SHEET`), their loaders `ops/jde_loads.py`; a pull of many CSV parts from
  the command line `ops/jde_import.py` (`jde import`, its `REPORTS`); a made-up company for tests
  `bench/jde_company.py`, `jde_exports.py` (`pull_csvs`), `jde_invoices.py` (fixture `chart_company`).
- What is loaded of JD Edwards' files, row by row, and what a person changed by hand in it: `core/store/loaded.py`,
  `core/store/by_hand.py`, `web/pages/jde_loaded.py`. The vendor information list (the second supplier export):
  `coding/vendor_info.py`, kept by supplier number in `core/store/vendor_master.py`. The bank account on the voucher:
  `Store.bank_accounts`, the Bank accounts tab of `web/pages/accounts.py`.
- JD Edwards E1 vouchers: `erp/jde*.py` (their order in `erp/__init__.py`); why a voucher is held from a batch:
  `erp/jde.py` `validate` (`jde_voucher.py` `_prepare`); the batch files `jde_zfiles.py`, the keying sheet
  `jde_keying.py`, PO-matched rows `jde_match.py`; the AIS API `jde_ais.py`, `jde_sync.py`, `jde_post.py`; all of it
  end to end `tests/erp/test_e1_readiness.py`.
- Checks (findings with a code): `coding/validation.py` (`validate_coding` gathers them), payment terms
  `coding/terms.py`, tax `coding/tax.py` (`check_taxes`, `place_of_supply`), the Tax check `coding/taxmath.py`, line tax
  codes `coding/line_tax.py`, ITCs and self-assessment `coding/taxreturn.py`, vendors `coding/vendors.py`, which JD
  Edwards company an invoice is for `coding/companies.py`. Every check code needs a `CheckHelp` in `ops/help.py`
  (`tests/ops/test_help.py`).
- Exports: `erp/exports.py` (Excel/CSV), Finance Hub `erp/hub/`. Reports: the rest of `erp/`.
- Imports: one spec each of the columns a file needs, from its reader's own tables (`erp/import_specs.py` `SPECS`:
  `check`, `identify`, `recognise`); uploads, reading and the column picker `web/files.py`; what a page shows of a file
  `templates/_import.html`, `static/imports.css`, `static/js/imports.js`.
- The review screen: `web/invoice_view.py` (`analyse` puts its subjects' modules together, listed in
  `ap_coder/web/__init__.py`); its routes `web/pages/invoice.py` + `pages/invoice_<subject>.py`, on one router;
  `web/templates/invoice.html`, `web/static/js/invoice.js` (the form), `invoice_viewer.js` (the PDF beside it). Other
  pages: `web/pages/<page>.py` + `web/templates/<page>.html`; the review queue `web/pages/review.py` (`coding/review.py`
  is the line grid's edits; bulk approval `coding/bulk.py`). A page module's `router = page_router()` (`web/core.py`):
  each plain handler shares one database connection a request.
- Amounts and dates: `capture/normalize.py` for what is read off an invoice, `core/safe.py` / `core/csvio.py` for
  imported files; column headers: `core/headers.py` (`match_columns`).
- Tests: `tests/<folder>/test_<module>.py`, the folders mirroring `ap_coder/` (`core`, `coding`, `capture`, `ai`, `erp`,
  `intake`, `ops`, `web`, `bench`) plus `launcher` (scripts/), `offline` and `meta` (CI, docs, code rules); fixtures
  `tests/conftest.py` (`store`, `client`, `reference`, `ground_truth`, the demo templates); helpers `tests/webclient.py`
  (`client_for`, `add_clean`), `tests/pdfs.py`, `tests/scripts.py`, `tests/browser.py`.

## Rules
- Fully offline at run time: nothing connects to the internet unless `AP_ALLOW_INTERNET=1` (developers, the bundle
  builder). Two exceptions, both the launcher's, only from GitHub's ZIP or a checkout (never the offline bundle,
  never with `AP_ALLOW_INTERNET=0`): the first setup downloads packages and OCR models once, saying so first (D-94);
  and each start asks GitHub's releases for a newer tested build, downloading it only on a yes (or `--yes`) to
  "Update now?" (D-247; `--no-update` or `AP_UPDATE_CHECK=0` switch it off). Azure Document Intelligence, the
  company's own resource, may be enabled by an Admin: only its saved endpoint (D-245). A named internal system may be
  enabled by an Admin: JD Edwards' AIS Server, only its saved address on the company network (D-104).
- No company data in the repo: the data folder (`private/` or `~/APCoder`) and `.env` are git-ignored.
- User-facing wording: "pilot tester" for the person running the pilot, never "manager". Plain English.
- A bug fix starts with a failing test, then the fix, then its entry; a significant choice too: a file each, numbered
  by `python scripts/new_entry.py B|D|N 'text'` (with a ' or on Windows: `--file F`; D-328; format: top of each log).

## Working here in few steps
- Coding work (a fix, a feature, a test, a question about the code) runs best as the `developer` agent
  (`.claude/agents/developer.md`): `claude --agent developer`, or `subagent_type: "developer"` when an agent starts
  one. It carries only the developer tools, so a task costs about 40% fewer tokens than a general session,
  two thirds fewer in a cloud one (D-106).
- A review (a branch, a pull request) runs as the `reviewer` agent (`.claude/agents/reviewer.md`, `subagent_type:
  "reviewer"`, D-338); a release's real update test: `python scripts/release_proof.py --from TAG --to TAG`.
- Check the facts, then build (D-355): a change resting on how JD Edwards, tax law or someone else's spec works looks
  its claims up in `docs/JDE_E1_FACTS.md` / `docs/TAX_LAW_FACTS.md` (else their primary source) first; a large one
  runs the saved workflow `.claude/workflows/check-then-build.js`.
Every step re-reads the whole conversation, so fewer, fuller steps cost less:
- Put independent lookups in one command (several `grep -n` / `sed -n A,Bp` joined with `;`), and read the lines
  around a match rather than whole files.
- Make the change, then check once with `python scripts/check.py`; don't wait on the whole suite (CI runs it).
- Search code with `grep -rn --include=*.py PATTERN ap_coder tests scripts` (skips `__pycache__`; never `.`:
  `.claude/worktrees/` holds other checkouts). `docs/archive/` (bugs B-01 to B-1441 and decisions in full) is skipped
  by ripgrep and the Grep tool (`.ignore`): look a number up (or D-34) with
  `grep -rnw "B-1234" docs`: the logs, the archive and the entry files.
- A refactor, clean-up or speed-up is proven to change nothing with `python scripts/same_behaviour.py` (probes on
  origin/main and this checkout, compared; D-124), plus the tests.
- Merge parallel branches: `python scripts/combine.py BRANCH... [--onto REF]` (D-325; --trial: what conflicts).
- See a page as a person does: `python scripts/screens.py /jde-files --data company` saves full-page pictures at
  1366, 911, 683 and 390 px (laptop zoom, phone) and prints what is past the right edge.
- Bench runs (`python -m ap_coder.bench run|learn|lines|speed|coding|triage`): add `--quick` to check a change in
  under a minute or two (sizes in `bench/__main__.py` `QUICK`). Scans (OCR) set the time of a full run: `learn` 20 x 50
  at `--scanned 0.1` takes ~40 min, `lines` 6 x 8 at `--scanned 1` ~6 min, `run --n 60` ~2.5 min.

## Run and test
- Set up: `python -m venv .venv`, activate it, `pip install -e ".[ocr,dev,parallel]"` (or double-click `APProcessor.bat` / `APProcessor.command`).
- Run: `python -m ap_coder serve` (http://127.0.0.1:8501); `python -m ap_coder doctor`; `python scripts/pilot_check.py`.
- Check a change: `python scripts/check.py`: ruff, the tests of the changed files and functions (on 4 cores) and the
  whole tree's rules (D-329); a module no test is picked for fails it. A page, its words, `docs/PROTOTYPE.md` or the
  launcher changed: it walks the first day too; `--fast`, `--serial`, `--no-walk`.
- Test: `python -m pytest -q`: all but slow tests, about 9,000 in 15 min serially; `-m ""`: all 10,000 in 37 min on 4
  quiet cores, the browser tests skipping (with Chromium, 13 min more), 1.5 times that beside other runs
  (docs/REFERENCE.md; in the background: timeout 7,200,000 ms). CI (Ubuntu 3.11 and 3.12, Windows 3.12 and 3.14; every
  Python and the Mac jobs on main after a merge and nightly, D-334): a pull request about 23 min, main 35. Leave it to
  CI.
- Lint: `ruff check ap_coder tests scripts` and `ruff format --check ap_coder tests scripts`.
