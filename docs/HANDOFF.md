# Handoff: AP Coder to the company's own AI coding agent

**Read this first, then `CLAUDE.md`.** This file is the brief for an AI coding agent (GitHub Copilot first, D-340;
Claude Code or similar) that works on AP Coder inside the company it was built for, to connect it to the company's own
systems. The coding sessions that built AP Coder up to here can't be asked anything, and the analyst who ran them can
answer questions about intent and the plan, not recall every detail. Everything known is in this repository: this
file, `CLAUDE.md`, `docs/` (guides, decisions, bug log, their archives) and the commit messages. When this file and
the code disagree, the code is right; fix this file.

**The public repository stays the upstream home of the code** (D-389): the company's own repository is downstream of
it. It pulls each tested release, takes every company value from the imports and Settings (never from a change to the
shared code), and sends a fix to the shared code upstream, where it comes back with the next release.

Contents: moving into your company's repository (first) · 1 getting the code in · 2 what AP Coder is · 3 run and
test · 4 how the code is organised · 5 what is real and what is sample data · 6 the connection points, one by one ·
7 the company's information to gather · 8 the recommended order of work · 9 house rules · 10 known limits and open
questions · 11 glossary.

---

## Moving into your company's repository

AP Coder gets a copy in the company's private repository, where GitHub Copilot (its coding agent, and agent mode in
VS Code, with a ReportsNow MCP server connected to the company's JD Edwards E1) works on the company's side (D-340).
That copy is downstream of the public repository, which stays the upstream home of the code (D-389). Copilot reads
`.github/copilot-instructions.md` and `AGENTS.md`: both send it to `CLAUDE.md`, the map and the rules for every agent,
and to this file. Where only files can be moved, section 1 is the other way in.

**The owner's four decisions:**

1. **The public repository is upstream; the company's pulls from it** (D-389, replacing D-340's one home). The
   code is shared: every company value (its JD Edwards tables, tax areas and codes, accounts, suppliers, terms,
   addresses) comes in by the imports and Settings, kept in the laptop's data folder, never by a change to the code.
   A fix or a feature the company needs in the shared code is made upstream, with made-up values, and comes back
   with the next release (*Pulling a release*, below).
2. **The laptops run the offline bundle** (step 2 below): it never asks GitHub for a newer AP Coder and installs with
   nothing downloaded. Each new version is a new bundle, built from a tested commit of the company repository and
   handed out. No code change.
3. **CI is the company's to decide in its repository.** It is copied as it is (every job, on pull requests, after each
   merge to main and nightly); step 3 says what that costs on a private repository and what can be switched.
4. **Real E1 data never goes into the repository, a private one included.** E1's set-up may: column titles, code
   formats, UDC values and the like. The tests keep the made-up company (`ap_coder/bench/jde_company.py`); real data
   stays in the laptop's data folder (section 5). `AGENTS.md` says how Copilot reads E1 through ReportsNow within this
   rule.

**The steps:**

1. **Import the repository.** The company makes an empty private repository in its GitHub organisation (no README,
   licence or .gitignore) and switches its Actions off until the history is in (section 3: the first push runs every
   workflow, and `release.yml` would spend 60 to 90 minutes on Windows and make GitHub releases for the old tags).
   Then, on a computer that reaches both, every branch and tag is copied with its history (GitHub's *Import
   repository* page does the same):

   ```bash
   git clone --bare <the public repository's URL> AP_Processer.git
   cd AP_Processer.git
   git push --mirror <the company's repository URL>
   ```

   Switch Actions back on, and replace the README's CI badge and links, which point at the public repository (section
   8, step 1). Two constants name the public repository and stay as they are: `scripts/releases.py` `REPO`, for the
   update question of a GitHub ZIP (the offline bundle of step 2 never asks; give `scripts/release_proof.py` ZIPs,
   not tags), and
   `tests/times.py` `RAW` (give `python -m tests.times pull` the company repository's `test-times` branch as a folder,
   `--from file:///<folder>/`). *Done when* `git tag` lists the public repository's tags, CI is green on a first pull
   request, and `builds.yml` made a release after its merge.
2. **Hand the laptops the offline bundle, not GitHub's ZIP.** At each start, AP Coder from a GitHub ZIP or a checkout
   asks GitHub for a newer tested build (D-247), always of the repository `scripts/releases.py` names, the public one;
   it can't ask the company's: a private repository's releases answer only a signed-in request, and the launcher sends
   none (no token is kept on a laptop, and nothing about the computer or its person is sent). Left on, each start would
   ask a repository that gets nothing more, and would offer a build without the company's changes if one were ever
   published there. The offline bundle never asks, and its first start downloads nothing (its packages and OCR models
   are inside). **A line `AP_UPDATE_CHECK=0` in the data folder's `.env` does not switch the question off** (checked:
   the launcher reads it from its environment only, before anything reads the `.env`, `scripts/launch.py`
   `update_check_wanted`), so the bundle is the way.

   **Building and handing out a version:** on a computer with internet, from a commit of the company repository whose
   CI passed, `AP_ALLOW_INTERNET=1 python scripts/build_offline_bundle.py` (docs/PILOT.md, step B: Windows, Python 3.11
   to 3.14; `--dry-run` lists every address it downloads from, for the firewall), or let `release.yml` build it for a
   tag listed in `.github/release-tags.txt` (it also checks it on a Windows laptop with the real LM Studio). Before
   handing it out, `python scripts/release_proof.py --from OLD.zip --to NEW.zip` (Linux or a Mac,
   `AP_ALLOW_INTERNET=1`) proves the update keeps the data. The pilot tester unzips the new bundle beside the old
   folder and double-clicks its `APProcessor`: it takes over and keeps the data (docs/PILOT.md, *Updating AP Coder*).
   *Done when* each laptop runs from a bundle and its window never says "A newer AP Coder is available".
3. **CI costs money on a private repository: the company decides what to keep.** GitHub's standard runners are free
   for public repositories only; a private one's minutes are billed beyond the plan's included amount (GitHub's list prices in
   November 2026: Linux US$0.006, Windows $0.010 and macOS $0.062 a minute; included a month: $18 on Team, $300 on
   Enterprise Cloud). Measured on the public repository at the end of November 2026, every job's minutes added up: a
   pull request's run about 100 Linux and 165 Windows minutes (about $2.25, again at each push to it); a merge's run
   on main about 180 Linux, 275 Windows and 25 macOS minutes (about $5.40); the nightly about 250, 270 and 25 (about
   $5.75, so about $170 a month). `release.yml` (60 to 90 Windows minutes) and `pilot-size.yml` (about 45) run only
   when their files change. A private repository's Linux and Windows runners have 2 cores where a public one's have 4,
   so the same jobs take longer there: count on more minutes than these. Copilot's coding agent works in GitHub
   Actions too, and uses minutes (and Copilot premium requests) for each task; so does its code review. Who pays, the
   plan, and the Actions budget (where usage stops at the included amount, CI stops starting jobs once it is used up)
   are the company's to confirm. The switches, each a line or two in `.github/workflows/ci.yml`: the nightly's
   `schedule` (weekly instead of daily saves most of its cost); the macOS jobs (the pilot runs on Windows); the Python
   versions in the test matrix (the laptops' own first). Whatever is cut, keep the Windows jobs and the update jobs:
   they guard what the laptops run.
4. **Ownership, to confirm with the company:** the organisation that owns the repository, and its admins; who reviews
   and approves each pull request (branch protection on `main`, a `CODEOWNERS` file: section 9); who may publish
   releases and hand builds out; who pays for Actions and Copilot; the ReportsNow MCP server's account (read-only)
   and which E1 environment it reads (the test one, PY, is the safer); and what becomes of the public repository
   (it stays the upstream home: who in the company may open pull requests there, D-389).

### Pulling a release

Each merge to the public repository's `main` that passes CI is a tested build, tagged `v0.3.0-build.<commit>` (the
version, then the commit's short hash: `.github/workflows/builds.yml`, `scripts/releases.py`). The company's
repository takes one this way, never by copying files by hand:

```bash
git remote add upstream <the public repository's URL>     # once
git fetch upstream --tags
git switch -c take-build main
git merge v0.3.0-build.<commit>                           # the tag of the build to take
```

then a pull request into the company's `main`, its CI green, and a new offline bundle from that commit (step 2
above). `python scripts/release_proof.py --from OLD.zip --to NEW.zip` proves the update keeps the data. A merge that
conflicts is a sign the company changed shared code: move that change upstream rather than keep resolving it.

**When the company's repository came in as files only, or where it is built can't reach GitHub** (route B of section
1, or a network that blocks github.com), there is no shared history to fetch: take the release's files instead, and
let git find what changed. Each tested build's release (`v<version>-build.<commit>`) holds two files: the source ZIP
`AP_Processer-<version>-build.<commit>.zip` (made by `git archive` of that commit: one folder of that name, the files
in git and nothing else: no `.git`, no data folder, no `.env`; `ap_coder/BUILD` stamped with the commit and date) and
`SHA256SUMS` (the ZIP's SHA-256). On a computer that reaches GitHub, download both from the release's page and carry
them across; then, in the company's repository:

```bash
sha256sum -c SHA256SUMS                    # "OK" (Windows: Get-FileHash <zip> -Algorithm SHA256, compared by eye)
# Once: a branch that holds the public code alone, as last taken: from the first commit on route B (section 1's
# files), else from the tag or commit of the last release taken.
git branch upstream-files <that commit>
# Each release: lay its files over that branch in a folder of its own, never in the folder the app runs from.
git worktree add ../ap-upstream upstream-files
unzip -q AP_Processer-<version>-build.<commit>.zip -d ../ap-unzipped
cd ../ap-upstream
git rm -r -q .                             # the files in git only: what the release deleted goes too
cp -a ../ap-unzipped/AP_Processer-<version>-build.<commit>/. .
printf '$Format:%%h %%cI$\n' > ap_coder/BUILD   # the stamp goes back to its placeholder (section 1, route B)
git add -A -f                              # (-f: a file the release has that .gitignore names, a sample sheet)
git diff --cached --stat                   # review: this is the public repository's change, and only that
git commit -m "AP Coder <version> build <commit>, from its release ZIP (SHA256SUMS checked)"
cd - && git worktree remove ../ap-upstream && rm -rf ../ap-unzipped
git switch -c take-build main
git merge upstream-files                   # the company's own changes on main are kept; a conflict is shared code
```

then the pull request, CI and a new offline bundle as above. Review the merge's diff before the pull request: a file
the company changed and the release changed too comes out as a conflict (keep what is the company's own, below, and
send the rest upstream). **Never overwritten, never in the ZIP or in git:** the data folder (`private/` beside the code
or `~/APCoder`, section 5: the database, the imports, the invoices, the backups) and the `.env`; a ZIP is never
unzipped over the folder the app runs from, so neither is touched. `git status --ignored` in the company's checkout
lists them unchanged after the merge.

**What the company's repository may add of its own, and where:**

- Its values: in the laptop's data folder (`private/` or `~/APCoder`, never in git: `.gitignore` keeps it out) and its
  `.env` (docs/REFERENCE.md), through the imports (the JD Edwards files, the GL accounts, the suppliers) and Settings
  (tax areas and codes, terms codes, bank accounts, the companies in the pilot). Nothing of the company in the code.
- Its own files that change no shared code: its CI settings (`.github/workflows/`: the switches of step 3), a
  `CODEOWNERS`, its README's badge and links, its notes under a folder of its own.
- **A change to the shared code goes upstream**, as a pull request to the public repository with made-up values only
  (`ap_coder/bench/jde_company.py`'s company, tax areas such as `ZGST`), test first as section 9 says. Kept only in
  the company's repository, it has to be merged again at every release and drifts from the tests upstream. A fix
  urgent for the pilot may go in the company's repository first, marked as such, and is dropped when the release
  that has it is taken.

**The first work for Copilot**, each a pull request a person reviews, in this order:

1. **Answer the JD Edwards set-up questions from E1, through ReportsNow** (read-only, as `AGENTS.md` says): the JDE
   worksheet's questions (`ap_coder/erp/jde_worksheet.py`, 6.1), `UNCONFIRMED` in `ap_coder/erp/jde.py`, the open
   questions in `docs/JDE_E1.md` and the "To confirm" list in `docs/JDE_ORCHESTRATIONS.md`; and the set-up questions
   and their intake, once the owner adds them under `docs/`. The answers are set-up (titles, codes, formats), written
   where the questions are; what only the JDE team can answer is said so.
2. **Fix the imports' column names against the real titles, test first.** Each file the pilot tester loads
   (docs/PROTOTYPE.md section 3; the ReportsNow build sheet, `ap_coder/bench/jde_exports.py` `BUILD_SHEET`) is read
   through its spec (`ap_coder/erp/import_specs.py` `SPECS`) and `ap_coder/core/headers.py` `match_columns`. For each
   title E1 or ReportsNow really gives that is not recognised: a test with a made-up file carrying the real titles and
   made-up values fails, then the fix, then its entry (`python scripts/new_entry.py B '...'`). The fix is a change to
   the shared code: its pull request goes upstream (*Pulling a release*).
3. **Then the screens**: what the pilot tester sees with the company's set-up, page by page (`python scripts/screens.py
   PAGE --data company` shows a page as a person does, at a laptop's widths and a phone's).

---

## 1. Getting the code in

Where the company's repository is on GitHub, the section above is the way in. Where only files can be moved, the
handoff is four files. `docs/HANDOFF.md` inside the code is the master copy of this file; the loose
`HANDOFF.md` beside the others is the same file, for reading before anything is unpacked. Work in the folder that
holds the four files, and check them first: `sha256sum -c SHA256SUMS.txt` (Windows: `Get-FileHash <file> -Algorithm
SHA256`, compared by eye). The tag list `.github/release-tags.txt` in this copy stops at the release before this
one: a tag list can't name the commit it is in, so the lines for this handoff's tags were added in the next commit
of the original repository. The tags themselves are in the bundle.

| File | What it is | Use it when |
|---|---|---|
| `AP_Coder.bundle` | A git bundle: `main` with its whole history and the tags `v0.3.0-pilot1` to `v0.3.0-pilot9` (the laptop releases; pilot9 is the newest) and `v0.3.0-handoff9` (this handoff: pilot9 and these docs, the same commit; `v0.3.0-handoff1` to `-handoff8` were earlier ones) | Git is available: keeps every commit message, which explains why the code is as it is |
| `AP_Coder_source.zip` | The same files as `main`, no history | Only file transfers are allowed, or git isn't |
| `HANDOFF.md` | This file | Read first |
| `SHA256SUMS.txt` | The SHA-256 of the three files above | Check the transfer |

**Route A, the git bundle (preferred).** In the folder with the four files:

```bash
git clone -b main AP_Coder.bundle AP_Processer   # a normal repository (cloning checks the bundle); origin = the bundle
cd AP_Processer
git bundle verify ../AP_Coder.bundle             # "The bundle records a complete history" (works only inside a repository)
git tag                                          # v0.3.0-handoff1 to -handoff9, v0.3.0-pilot1 to -pilot9
git log --oneline | head                         # the latest commits
# Make the company's Git server the origin (an empty repository created there first):
git remote set-url origin <the company's repository URL>
git push -u origin main --tags
```

**Route B, the plain zip.** In the folder with the four files:

```bash
unzip AP_Coder_source.zip                        # makes AP_Processer/
cd AP_Processer
cat ap_coder/BUILD                               # the placeholder $Format:%h %cI$, or a commit and date if the zip
                                                 # came from git archive (then put the placeholder back, below)
git config user.name "<you>" && git config user.email "<you@company>"   # a fresh machine has none
git init -b main && git add -A && git commit -m "AP Coder at the handoff (v0.3.0-handoff9), no history"
git remote add origin <the company's repository URL> && git push -u origin main
```

`ap_coder/BUILD` is the build stamp: `git archive` and GitHub's ZIP write the commit into it, and the updater uses it
to tell builds apart (B-542). It must stay the placeholder in the repository; if it holds a commit and a date, put
the placeholder back before the first commit: `printf '$Format:%%h %%cI$\n' > ap_coder/BUILD`.
The decisions and bugs are written in full in `docs/` (and `docs/archive/`), so the reasons survive route B; the
commit messages don't. On route B, `doctor` and `/healthz` report the new commit, not the handoff's: the zip's
checksum (`SHA256SUMS.txt`) is what proves the files are the release's. Drop `.github/workflows/release.yml` (its
tag list names commits a route B repository doesn't have). A schema raised needs an old database for each release
(`tests/core/test_migrations.py` says when): list the release in `RELEASES` of `scripts/old_schemas.py` and run it; the
releases from before the handoff, whose history isn't there, keep the files they have.

**Python and packages.** Python 3.11 to 3.14 (3.12 recommended). With a package index reachable:
`python -m venv .venv`, activate it, `pip install -e ".[ocr,dev,parallel]"`. `pyproject.toml` asks only for minimum
versions; the exact set this release was tested with is `docs/tested-packages.txt` (`pip install -c
docs/tested-packages.txt -e ".[ocr,dev,parallel]"` when a newer package breaks something).
With no internet, use a wheelhouse. The person who handed this over may also have given you the laptop release's
offline install zip (`APProcessor-offline-0.3.0-<date>.zip` of the release `v0.3.0-pilot9`; Windows, Python
3.11–3.14): its `wheelhouse/` folder installs everything on Windows with `pip install --no-index --find-links <that
wheelhouse> -e ".[ocr,dev]"` (its wheels are Windows ones: a Linux agent or CI runner needs PyPI or a mirror).
Without it, build one on any computer with internet: `AP_ALLOW_INTERNET=1 python scripts/build_offline_bundle.py`
(Windows, Python 3.11–3.14, plus that computer; `--platform` and `--python` choose others; `--dry-run` lists every
address it downloads from, for the firewall). The same command makes the offline install zip for a laptop
(`docs/PILOT.md`) and the bundle for the pilot's AP Coder server (step 2 of section 8; `docs/SERVER.md`).

Then prove the copy works before changing anything (section 3): the default test tier passes,
`python scripts/pilot_check.py` says 10 of 10 sample invoices read right, `python -m ap_coder serve --port 8501
--no-browser` answers on http://127.0.0.1:8501/healthz. `python -m ap_coder doctor` then shows six warnings that are
expected on a fresh copy (the OCR and table-finder models not copied yet, LM Studio not running (two), and the
sample GL accounts and cost centers (two)); its "data folder" line names the folder it uses (see section 5). The
OCR models come with the offline bundle's `models/` folder (`python scripts/fetch_models.py` copies them from
there), or, with internet, `AP_ALLOW_INTERNET=1 python scripts/fetch_models.py` (add `--table-finder` for the table
model).

---

## 2. What AP Coder is

An accounts-payable app for Canadian invoices that runs **offline, on one laptop** (or on one company server for a
team). For each vendor invoice (PDF, scan, photo or saved email) it:

1. **reads** it on this computer: the PDF's text or local OCR, a rule reader, and a small vision model (OvisOCR2 in
   LM Studio) as a second reader; fields are cross-checked and each gets a confidence;
2. **codes** each line to a GL account (and cost center): first from what AP approved before for that vendor, then
   fixed rules and the vendor master's default, then a local chat model in LM Studio for lines nothing was learned
   for;
3. **checks** it: GST/HST/PST/QST by province and place of supply, the maths, duplicates (in AP Coder and in the
   ERP's register), the vendor master, PO matching, bank-detail changes, approval limits;
4. waits for a person on the **review screen** (the invoice beside what was read; correct, split a line, approve);
   **approving teaches it** that vendor's coding, so the next invoice arrives coded;
5. **exports** approved invoices in batches: Excel/CSV, a custom layout, or JD Edwards E1 batch vouchers
   (F0411Z1/F0911Z1), and, built but off, posts them through JD Edwards' AIS API.

Nothing connects to the internet at run time. It is a FastAPI web app on 127.0.0.1 (a server mode adds logins,
roles and HTTPS). Data lives in one SQLite database in a data folder outside the code. It is at pilot stage: built
and tested on synthetic and public sample invoices, not yet on the company's invoices or systems.

Status at the handoff (`v0.3.0-handoff9`: the laptop release `v0.3.0-pilot9` of 4 November 2026, the same commit,
with these handoff docs; the build stamp `doctor` and `/healthz` report is that commit's). Each pilot release was
checked by CI on Windows with the real LM Studio before it was tagged (`.github/workflows/release.yml`, D-129, D-130):

| Part | State |
|---|---|
| Laptop release | Ready. A demo run sheet (`docs/DEMO_RUN_SHEET.md`) and an offline install zip for Windows. The pilot itself runs on the server mode, after Phase 0 (section 8, `docs/PILOT_PLAN.md`) |
| Company server | Built, security-reviewed within the project (not yet by the company's IT security team: Phase 0), tested (HTTPS, logins, five roles, Windows service); not installed anywhere |
| JD Edwards E1 | Batch-voucher export built and tested; AIS API built against a stand-in; never run against a real E1 |
| Finance Hub | Feed to Microsoft Fabric built (off by default); not tried against a real workspace |
| Mailbox | Saved emails dropped in a folder; no direct mailbox connection by design |

---

## 3. Run and test

```bash
python -m ap_coder serve          # the dashboard on http://127.0.0.1:8501 or the next free port (--port N, --no-browser)
python -m ap_coder doctor         # what is set up and what is missing
python scripts/pilot_check.py     # reads the 10 sample invoices, compares with samples/ground_truth (no AI needed)
python scripts/check.py           # after a change: ruff on the changed files, then their tests (a minute or two)
python -m pytest -q               # the default test tier: all but the slow tests (about 10,000, about 15 minutes)
python -m pytest -q -m ""         # everything (about 11,000, about 37 min; browser tests, with Playwright: 13 min more)
ruff check ap_coder tests scripts && ruff format --check ap_coder tests scripts
```

- A plain `python -m pytest -q` runs the tests **serially**; `scripts/check.py` runs the tests it picks on up to 4
  cores when they take long (pytest-xdist, the `parallel` extra installed above; `AP_CHECK_WORKERS`, `--serial`).
  They never need the internet, LM Studio or Azure: stand-ins are in `tests/` (`fake_ais.py` for JD Edwards' AIS,
  `offline_guard.py`) and `scripts/ci/fake_lm_studio.py` (LM Studio).
- Test folders mirror the code: `tests/<core|coding|capture|ai|erp|intake|ops|web|bench>/`, plus `launcher/`
  (scripts/), `offline/` and `meta/` (CI, docs and code rules). Fixtures: `tests/conftest.py`; helpers
  `tests/webclient.py`, `tests/pdfs.py`, `tests/browser.py`.
- `tests/ops/test_demo_day.py` is the whole demo, import to Excel export: a good first test to read.
- Refactors are proven to change nothing with `python scripts/same_behaviour.py` (it compares probes on
  `origin/main` and your checkout; point `origin` at the company's repository first).
- Accuracy benchmarks: `python -m ap_coder.bench run|learn|lines|speed|coding|triage [--quick]`.

**CI** is mainly one GitHub Actions file, `.github/workflows/ci.yml` (on push to main and on pull requests): the
tests on Linux (Python 3.11–3.14) and Windows (3.11–3.14, the slow ones in 3 shards), lint and `pip-audit`, browser
tests (Chromium), the installer and the double-click launcher on Windows, GitHub's ZIP on Windows, the offline
bundle on Windows and macOS with the internet cut off (installed with an LM Studio stand-in, then the demo story),
updates from three older versions on Linux, macOS and Windows. A pull request runs a lean set (D-260): the suite on Linux 3.11 and 3.12 (D-334) and on Windows 3.12 and 3.14 (D-330), the Windows launcher jobs on 3.14, no Mac; main runs everything after each merge and nightly, and a build is released only once it passed. A second file, `.github/workflows/release.yml`, runs
only when it or `.github/release-tags.txt` changes: the release's offline zip on Windows with the real LM Studio
(models on the CPU: 60 to 90 minutes, once per pilot release: a later run reuses a passed check, D-130), then the
release tags (D-129). On another CI system (Azure DevOps, GitLab...), port at
least: the Linux and Windows tests, lint, and the Windows offline-bundle job (the closest thing to the pilot
tester's laptop). Three kinds of job need the repository's history: "Update from ..." (`git archive` of three old commits,
`scripts/ci/old_versions.py`), "The pilot tester's Mac ... updated from PR 8" (fetch depth 0) and "GitHub's ZIP on
Windows" (it makes its own commit and archives it: it needs no history); with route B, drop the first two. CI needs
Linux and Windows runners (macOS for the Mac jobs) and these hosts: `pypi.org` and `files.pythonhosted.org`
(packages, `pip-audit`'s advisories), Playwright's Chromium download (its CDN; for the browser tests:
`pip install playwright` then `python -m playwright install --with-deps chromium`, not in the dev extra), and the OCR
models' site (`www.modelscope.cn`) and their mirrors (`huggingface.co` for the OCR models, `github.com` for the table
finder, D-205: asked only for a model the site fails to give; `build_offline_bundle.py --dry-run` lists them all).
`release.yml` also needs
`lmstudio.ai` and `huggingface.co` (LM Studio and its models), the `gh` command, GitHub's artifacts API and a token
that may push tags and create releases. **Before the first push of the whole history, switch Actions off (or delete
`release.yml`)**: the first push runs every workflow, and `release.yml` would spend 60 to 90 minutes checking an old
release on Windows and create GitHub releases for its tags. Switch `ci.yml` on first; `release.yml` only once the
company cuts its own releases. The default test tier skips 4 tests on a fresh copy, as expected: pyarrow (2), the
table-finder model (1) and one Windows-only test.

---

## 4. How the code is organised

`CLAUDE.md` has the map; in short:

| Package | What |
|---|---|
| `ap_coder/core` | The database (`core/store/`, one part per subject; schema in `_base.py`), settings, paths, imports |
| `ap_coder/capture` | Reading a document: layout, the rule reader (`capture/reader/`), normalising amounts and dates, supplier learning |
| `ap_coder/ai` | One invoice start to end (`ai/pipeline.py`), LM Studio (`local_llm.py`), the page reader, the AI reviewer, the optional Azure check |
| `ap_coder/coding` | Checks: tax (`tax.py`, `taxmath.py`, `line_tax.py`, `taxreturn.py`), vendors, POs, terms, rules, banks, the line grid's edits (`review.py`: splitting) |
| `ap_coder/erp` | Exports (`exports.py`), JD Edwards (`jde.py` and its parts by subject, `jde_settings.py`, `jde_voucher.py`, `jde_zfiles.py`, `jde_review.py`… listed at its top; `jde_ais.py`, `jde_sync.py`, `jde_post.py`, `jde_worksheet.py`), reports, the Finance Hub (`erp/hub/`) |
| `ap_coder/intake` | Emails (.eml/.msg), triage, pictures to PDF, the "needs a person" inbox |
| `ap_coder/ops` | The command line (`python -m ap_coder ...`), doctor, Help's check catalogue, server service and update, users |
| `ap_coder/web` | The dashboard: one module a page in `web/pages/`, templates, static JS/CSS; roles in `web/roles.py` |
| `ap_coder/bench` | The accuracy benchmarks and their invoice generators |
| `scripts/` | The launcher (`launch.py`), installer, updater, offline bundle builder, CI helpers |

Starting points: `ai/pipeline.py` (`finalise_coding`), `core/schema.py`, `web/pages/invoice.py` (the review screen),
`coding/validation.py` (`validate_coding` gathers every check), `ops/help.py` (every check code's plain-English help).

---

## 5. What is real and what is sample data

- **In the repository (synthetic, safe to share):** `data/` (sample chart of accounts, cost centers, tax GL
  mapping, Canadian tax rates, vendor master, POs, bank accounts, coding policy) and `samples/` (10 synthetic invoices
  addressed to "Fabrikam Canada Ltd." with their answers in `samples/ground_truth/`, and `samples/demo_day/`).
  The made-up email domain `company-made-up.example` (in `bench/emails.py` and one test) is not a real address.
- **Never in the repository:** the company's data. It lives in the **data folder** (`core/paths.py` `private_dir`):
  `AP_PRIVATE_DIR` if set, else the folder the launcher or installer recorded in `~/.ap_coder/settings.json`
  (`~/APCoder` on a laptop install), else `private/` in the checkout (git-ignored): a developer checkout installed with
  pip uses `private/` only when no install was ever made on that computer. **On a computer where the launcher or
  installer ran (a laptop install), a checkout uses that install's data folder, which may hold the company's real
  invoices**: set `AP_PRIVATE_DIR=<checkout>/private` there before `serve`, `doctor`, `demo` or `process`, and check
  the folder `doctor`'s "data folder" line names. It holds `ap_coder.db`, `invoices/`, `emails/`, `backups/`, `logs/`,
  and a `.env` with any secrets (AIS password, Azure keys, the Finance Hub's client secret). `.gitignore` keeps
  `private/`, `.env*` and `*.xlsx` out of git. Keep it so: real invoices, vendor lists, GL charts or any
  other row of JD Edwards committed to git are a leak, in the company's private repository too; E1's set-up (column
  titles, code formats, UDC values) may go in (D-340).
- **What real data replaces:** the sample GL accounts, tax mapping, vendor master, POs and bank accounts are imported
  from the company's CSV or Excel files in the dashboard (section 6), or synced from JD Edwards (6.2). A company copy
  of `canada_tax_rates.csv` or `jde_orchestrations.json` in the data folder overrides the bundled one.

---

## 6. The connection points

Each says what it does now, how it's switched on, what it reads, what the company must supply, and where it lives.
Imports match column headers loosely (`core/headers.py` `match_columns`: case, accents and punctuation ignored, many
aliases each). Every import and setting page is Admin-only in server mode (`web/roles.py`).

### 6.1 JD Edwards E1 vouchers through batch files

- **What:** `erp/jde.py` builds a ZIP with `F0411Z1.csv` (pay items), `F0911Z1.csv` (G/L lines), `F0411Z1T.csv` (PO
  match lines, only for PO-matched vouchers), a README and `DRY_RUN.txt`, for E1's Voucher Batch Processor
  (R04110ZA). Keys: VLEDUS = the user setting, VLEDBT = prefix + batch number, VLEDTN = `APC` + invoice id. Julian
  dates; implied decimals by default; amount modes `gl` (default: AP Coder's own distribution including tax),
  `gross` and `tax`. Findings (JDE_NO_AN8, JDE_NO_ACCOUNT, JDE_UNBALANCED, JDE_TAX_AREA ...) show on the review screen
  before approval.
- **Switched on:** hidden on a laptop until Settings → About → *Show JD Edwards settings*; shown from the start in
  server mode. Then Settings → JD Edwards E1, and the Exports page's format *JD Edwards E1*. `GET
  /exports/jde/dry-run.txt` shows what would be sent without making anything.
- **Account mapping:** GL code (+ cost center) → BU.Object.Subsidiary (+ subledger), imported from CSV/Excel
  (headers: gl_code, cost_center, bu, obj, sub, sbl, sblt); else a default rule (BU = the line's cost center or a
  default BU, object = the GL code).
- **The company supplies** (the **JDE worksheet** asks all of it): Settings → JD Edwards E1 → **Download the
  worksheet** gives one Excel file with 55 questions, a yellow answer column, and sheets for tax areas, the account
  mapping (every GL account listed) and each supplier's address number (AN8). The JDE team fills it in; **Import the
  JDE team's answers** on the same page applies them and lists any it could not use. The questions: company, BUs, document types
  (voucher, credit note), the P0400047 version and whether it recalculates tax, Invoice Number Editing, batch
  prefix and user, amount mode, decimals, line numbering, account format, how the AAIs post each tax, the self-assessed
  and exempt tax codes, G/L date, due date, terms code, pay status, the PO path, currencies; the companies of the
  group's terms code, whether to send each supplier's own G/L offset class (VLGLC), the progress billings' document
  type; and how JD Edwards takes the tax, voids, pulls, retainage and receipts where AP Coder has a safe default
  (D-382).
  **Not in the worksheet:** payment terms → VLPTC codes (Settings → JD Edwards E1 → terms table), VLGLBA per bank
  account, and everything for the API (6.2).
- **Not confirmed with a real E1** (`jde.UNCONFIRMED`): the PO extra columns and the whole F0411Z1T layout (Oracle's
  table, J-139; AP Coder's columns), VNEDLN numbering, whether line numbers load as 1 or 1000, the tax area names, blank VLCRR,
  VLGLBA. The worksheet also asks (`info:` questions) whether code E with no tax area posts lines as sent and whether
  BUs are right-justified. `docs/JDE_E1.md` has the open questions.
- **Prove it:** the pilot's parallel week scores AP Coder's vouchers (written to E1's test environment, PY)
  against what AP posted in production:
  `python -m ap_coder pilot-score --vouchers F0411.xlsx [--distribution F0911.xlsx]` (writes `pilot_score/`).
- **A person's final check stays in E1:** in the pilot the vouchers go in as *pending* batches; under E1's batch
  approval (*Manager Approval of Input*) AP approves each batch and posts it in E1.
- **Code and tests:** `erp/jde.py` and the `erp/jde_<subject>.py` beside it (the settings, one voucher, the
  Z-files, the review screen: D-222), `erp/jde_worksheet.py`, `web/pages/settings_jde.py`, `web/pages/exports.py`;
  `tests/erp/test_jde*.py`, `tests/ops/test_laptop_walk_jde.py`, `tests/ops/test_pilot_score_jde.py`. Guide:
  `docs/JDE_E1.md`.

### 6.2 JD Edwards AIS API (read sync and voucher posting)

- **What:** `erp/jde_ais.py` (the client), `jde_sync.py` (step 1: read suppliers, accounts, business units, open
  POs, past vouchers, nightly and on demand), `jde_post.py` (step 2: post vouchers, dry run first, one at a time,
  idempotent by key `APC-<installation>-<invoice>-<batch>`, retried 5/15/60 minutes then hourly, looked up before any
  resend). Token or Basic auth over HTTPS to **one saved internal address** only (D-104: private, loopback or
  link-local addresses; no proxy, no redirects).
- **Switched on:** off by default. Settings → JD Edwards E1 → API connection: two switches, read (step 1) and post
  (step 2). Command line: `python -m ap_coder jde test|sync|status [--retry]`.
- **The company supplies:** **seven orchestrations the JDE team builds** (specified in `docs/JDE_ORCHESTRATIONS.md`):
  `APC_Suppliers_Read`, `APC_Accounts_Read`, `APC_BusinessUnits_Read`, `APC_OpenPOs_Read`, `APC_Vouchers_Read`,
  `APC_Voucher_Create` (PROOF and FINAL modes), `APC_Voucher_Status`; built and tested in PY in Phase 0 (section 8).
  In the pilot `APC_Voucher_Create` makes *pending* batches: E1's batch approval (*Manager Approval of Input*) keeps
  a person's final check, as AP approves and posts each batch in E1. Also the AIS address, environment (a test one
  first), a service user and role with the table and program security listed there, and the 22 "To confirm" points
  in that file. The password goes in the data folder's `.env` (`JDE_AIS_PASSWORD`), never in git.
- **Not done:** never run against a real AIS; the orchestrations don't exist yet (Phase 0 builds them);
  `ChangedSince` (what changed since the last read, D-181: four reads; the business units are read whole) is untried.
- **Code and tests:** the three modules, `web/pages/settings_jde.py`, `web/pages/exports.py` (the `jde-api` routes);
  `tests/erp/test_jde_ais*.py`, `test_jde_sync*.py`, `test_jde_post*.py`, `test_jde_api_web.py`; stand-in
  `tests/fake_ais.py`.

### 6.3 Vendor master

- **What:** the vendor list on the review screen and its checks: VENDOR_NOT_IN_MASTER, VENDOR_ON_HOLD, tax numbers
  changed, VENDOR_BANK_CHANGED (the printed bank account differs from this vendor's approved invoices: possible fraud),
  duplicates in the ERP.
- **Import:** Vendors page → upload CSV/Excel (Admin). Only the name is required; columns: vendor id (JDE's AN8),
  name, GST/HST number, QST, PST, province, terms, status/hold, default GL. Or synced from JD Edwards (6.2).
  E1's supplier master grid imports as it is exported, no column to pick: `Hold Payment Code` is the hold (`Y`, `1`,
  `2` hold, `N` does not; the codes are on the import's form), `Individual Tax ID` (free text) is not taken as the
  GST/HST number, and a name marked `DO NOT USE` / `DNU` / `*` is found by its real name and put on hold.
- **The company supplies:** E1's supplier export (AN8, alpha name, tax IDs, terms, hold code, province).
- **Code and tests:** `core/store/vendors.py`, `coding/vendors.py`; `tests/core/test_vendor_master.py`,
  `tests/coding/test_vendors.py`.

### 6.4 GL accounts, cost centers, coding policy and rules

- **What:** the codes the AI may use (`AP_CONSTRAIN_CODES`), a plain-English coding policy added to the model's
  prompt, fixed rules (vendor and/or words → GL and cost center), and an optional import of past ERP coding to teach
  the memory before the first approval.
- **Import:** GL accounts & tax page → upload CSV/Excel (code, description, optional category and a *meals* column
  for the 50% tax credit accounts); cost centers the same way. The laptop release runs without cost centers by
  default (D-53); the pilot codes them (its gate counts a line right with its GL account and cost center): with
  them, each line needs one. Learning & accuracy → *Teach from past coding* (vendor, description, gl_code, cost_center).
- **The company supplies:** the posting accounts AP uses (JDE object/subsidiary), the BUs as cost centers if lines
  are coded to them, which accounts are meals and entertainment, the coding policy's rules.
- **A line can be split** across several GL accounts (cost centers) by percentage or amount (D-126). **Job cost coding
  (job, cost code, cost type) is not built yet: to build in Phase 0** (about 3 to 4 weeks, D-145). Design it as a new
  line dimension mapped to E1's account (BU.Object.Subsidiary or subledger), learned like the GL account.
- **Code and tests:** `core/store/accounts.py`, `core/reference_data.py`, `coding/rules.py`;
  `tests/core/test_reference_data.py`, `tests/coding/test_rules.py`, `tests/coding/test_split.py`.

### 6.5 Tax setup

- **What:** GST/HST/PST/QST by province and place of supply (ship-to, else the cost center's or "your" province,
  else the supplier's), each tax `recoverable` (to its GL), `expense_to_line` or `expense_separate`; meals at 50%
  (D-90); self-assessment and input-tax-credit reports (Sales tax page).
- **Files:** `tax_gl_mapping.csv` (`tax_type,treatment,gl_code`), `canada_tax_rates.csv` (dated rows; a copy in the
  data folder overrides the bundled one). In the dashboard: GL accounts & tax → How each sales tax posts.
- **The company supplies:** the GST/HST and QST receivable accounts, how PST is treated, and in E1 the tax areas
  and AAIs (the worksheet's *Tax areas* sheet).
- **Code and tests:** `coding/tax.py`, `taxmath.py`, `line_tax.py`, `taxreturn.py`; `tests/coding/test_tax*.py`,
  `tests/erp/test_jde_tax_lines.py`. Guide: `docs/SALES_TAX.md`.

### 6.6 Purchase orders and the ERP invoice register

- **POs:** Purchase orders page → import (po_number and description required; vendor, line, quantity, unit price,
  amount, received quantity, GL, cost center, status). 2-way matching, 3-way when receipts are known (tolerances in
  `coding/po.py`). Or synced from E1 (`APC_OpenPOs_Read`).
- **ERP invoice register** (what is already in E1, for duplicates): Exports → *Invoices already in the ERP* → import
  (vendor, invoice number, total required). Or synced (`APC_Vouchers_Read`). E1's voucher list (Supplier Ledger
  Inquiry's grid, one row per pay item) is read as it is exported: the supplier by its number, a voucher's pay items
  added up, its document number and batch kept (`Store.erp_vouchers_of`).
- **PO-matched vouchers typed by hand** (D-264): JD Edwards' open order lines exported to Excel load on the
  Purchase orders page as they are (order type and company, each line's own number "12.000", unit, account); with
  *PO-matched vouchers* on, the keying sheet gives each invoice's Voucher Match rows (P4314), a row per PO line, the
  freight too. A line on no PO line is not ready, never guessed. Each row's tax is what the invoice charges on its
  line, and amounts matched + the tax JD Edwards works out on them = the gross under every tax area and code (D-265);
  a PST or QST the province's area does not hold goes on a line of its own on the PO line's account. Freight or a fee
  the PO has no line for is held, or added on an account (Settings → JD Edwards E1, *Charges not on the purchase
  order*). To try it: `python -m ap_coder.bench po-vouchers --out DIR` (thirteen made-up invoices, their PO files and
  the rows expected, `bench/jde_po_vouchers.py`). Matched to the PO lines (2-way, the default) or the receipts (3-way:
  what was received checked), *Match to* (D-281); two PO lines alike are shared out, never guessed (D-282); the rows
  matched at approval are kept with the invoice, and its sheet and Z-files key those (D-284).
- **Not confirmed:** E1's own receipt matching (P4314, F0411Z1T) for PO-matched vouchers: the Z-files' match rows
  name the PO's lines as the keying sheet does (D-284), in a layout still to confirm with the JD Edwards team.
- **Left to expense** (D-139): the review screen's PO match shows what is left on each PO line after the invoice, from
  the line's amount or, when the PO file has it, an *Open amount* column (E1's AOPN, as of the last import). The AIS
  sync's PO read (`APC_OpenPOs_Read`) doesn't ask for AOPN yet: add it there to keep it current.
- **A PO's currency** (B-2612): from the PO file's *Currency* column (E1's CRCD); without one a PO is taken as CAD.
  The AIS sync's PO read doesn't ask for CRCD yet either, so a synced PO is CAD: add it there for USD orders.

### 6.7 Bank accounts ("Pay from")

- Which company bank account pays an invoice: GL accounts & tax → Bank accounts → import (code, name, currency,
  institution, transit, account number, cash GL, default per currency). In the exports; in JD Edwards as VLGLBA only
  when mapped. The company supplies the codes, cash GLs and JDE short account IDs. `coding/banks.py`.

### 6.8 Mailbox intake

- **AP Coder never connects to a mailbox** (by design: no mailbox credentials in it). A company tool saves each
  email whole (.eml or .msg) into the data folder's `invoices/`; AP Coder sorts them (invoice, credit note,
  statement, payment reminder, bank-change request (flagged), not for AP), reads the invoices and sets the rest aside
  for a person. Picked up by *Import invoices → Process* or `python -m ap_coder watch [--every 60]` (a scheduled
  task). The recommended flow (Power Automate on the shared mailbox → a synced library → the folder) is in
  `docs/MAILBOX_SETUP.md`; it is set up in Phase 0 (D-145) and has not been tried here yet.
- **Code and tests:** `intake/`; `tests/intake/`.

### 6.9 Finance Hub feed (Microsoft Fabric)

- **What:** six tables (invoices, invoice_lines, approvals, activity, accuracy, workflow_runs; dictionary in
  `docs/FINANCE_HUB.md`) written incrementally. Option A (default): files in a folder laid out as a Fabric Open
  Mirroring landing zone (Parquet if `pyarrow` is installed, else CSV), for Fabric to pull. Option B: AP Coder pushes
  to OneLake (needs `AP_ALLOW_INTERNET=1`, an Entra app's client credentials, the Admin's opt-in). No PDFs, bank
  details or sign-in events leave.
- **Switched on:** off by default. Settings → Finance hub (Admin); `python -m ap_coder hub export [--full]
  [--dry-run]`. **The company supplies:** the share path (with write access for the service account) or the OneLake
  landing-zone URL and app registration; AP Coder's URL for links; the schedule.
- **Not done:** never tried against a real Fabric workspace; `pyarrow` is not a dependency (add it if Parquet is
  wanted); times are written without a time zone.

### 6.10 Server mode (one AP Coder for the team)

- **What:** `AP_SERVER_MODE=1`: logins (AP Coder's own accounts, with a code from an authenticator app at every
  login, D-146), five roles (Read-only, Clerk, Approver, Admin, and one that only confirms the coding sent to it, 6.13;
  enforced per route in `web/roles.py`), HTTPS with the company's certificate, an
  allowed-hosts list, a service (`python -m ap_coder service install ...`: a Windows scheduled task, a macOS
  LaunchDaemon, or on Linux `docs/SERVER.md` section 15), `server-update <bundle.zip> --sha256` with rollback. All in
  `docs/SERVER.md`, step by step for IT.
- **IT supplies:** for the pilot (Phase 1, up to 10 people), one machine that runs AP Coder and both AI models
  (`docs/SERVER.md` section 1, D-207): recommended, a Linux workstation with an NVIDIA graphics card of 16 GB or more,
  on Ubuntu LTS (AP Coder's Linux service, `docs/SERVER.md` section 15; 8 cores or more, 32 GB of memory); or a Mac
  mini with memory enough for AP Coder and both models together (32 GB, `docs/SERVER.md` section 14; FileVault waits
  to be unlocked after every restart); or a Windows Server virtual machine with a graphics card in a cloud region in
  the company's country, with a site-to-site link to the company network. AP Coder's own sizing doesn't know the
  models' memory: the pilot runs `--workers 4` and 2 to 3 capture processes (`docs/SERVER.md` section 1, *Memory on
  one machine*). A small Windows Server virtual machine for AP Coder with a model machine on the network stays
  possible, no longer the recommendation (a Windows PC would need Windows Server: Windows 11 Pro's licence restricts
  server use, `docs/SERVER.md` section 1). For Phase 2 (300 to 400 people, about 25,000 invoices a month), a Windows virtual machine with 32 vCPUs and
  64 GB of memory (`docs/SERVER.md` section 1), the models on a model machine of their own, the pilot's machine as its
  backup. On either: an SSD (200 GB for the pilot, about 1 TB for Phase 2), Python (the offline bundle's packages are
  for 3.11 to 3.14; 3.12 on Windows), a service account, a DNS name and a certificate for it, a firewall rule for the
  port. What was measured for that size: `docs/SCALE.md`.
- **Not done:** never installed anywhere (Phase 0 sets it up on the pilot's machine); the company's security review
  (and a penetration test if IT requires one) is in Phase 0, before production write access to JD Edwards; no single
  sign-on with the company's accounts.
- **Sign-in: built** (D-146, the user's call; single sign-on set aside for now). AP Coder's own accounts: an Admin
  adds each person (a temporary password shown once); at the first login they choose their own password, then set up
  any authenticator app (Microsoft Authenticator, Google Authenticator...) from a QR code; every login after is the
  password, then the app's 6-digit code (TOTP, standard library, offline). An Admin resets a lost phone's app on the
  Users page, with the password (a temporary one shown once); the console's `users reset-2fa` is the last Admin's
  way back. Each secret is kept sealed with the key
  file `authenticator.key` in the data folder, which the whole-state backups hold (SERVER.md section 9).
  **The company supplies:** each person's username and role, and phones with an authenticator app (any).
- **Entra ID sign-in, a possible later option.** Where it would go: the sign-in page and its steps,
  `web/pages/login.py`; who the person is on each request, `web/identity.py` (`Identity`); the accounts, their roles
  and sessions, `core/store/users.py`; what each role may do, `web/roles.py` (unchanged: map the company's groups to
  the roles). Entra ID signs in through Microsoft's cloud, so under the offline rule (CLAUDE.md) it would be an
  exception that needs a decision of its own, as the AIS Server had (D-104: a named system an Admin turns on, its one
  address only); an on-premises ADFS on the company network fits D-104 as it is.

### 6.11 LM Studio and the models

- **Chat model** (Gemma 4 12B, else Qwen 3.5 9B): GL suggestions for lines nothing was learned for, a header read
  from the page images, the AI reviewer. **Page reader:** OvisOCR2 (bartowski's GGUF, Q8_0), reads every page in the
  background after passing a self-test. Both through LM Studio's OpenAI-compatible server at
  `AP_LLM_BASE_URL` (default `http://127.0.0.1:1234/v1`); refused if it isn't on this computer or the office
  network. Chosen as `ai/local_llm.py` `pick_model` says. Setup: `docs/LM_STUDIO.md`.
- **For the pilot**, the models run on AP Coder's own machine (D-207): in the NVIDIA graphics card's memory on the
  recommended Linux workstation, in a Mac mini's shared memory, or on the cloud virtual machine's graphics card
  (without one, a page took 4.5 to 5.5 minutes on 4 vCPUs, `docs/SERVER.md` section 1). AP Coder finds LM Studio at
  its usual `http://127.0.0.1:1234/v1`; models on a machine of their own (the split layout, Phase 2) are reached at
  `AP_LLM_BASE_URL` and `AP_PAGE_READER_BASE_URL`. LM Studio's server log keeps the models' answers and the start
  and end of each request, so that machine holds invoice content: its disk encrypted, the logs deleted on a schedule
  (`docs/SERVER.md` section 8, point 7). LM Studio is started again when it stops and not updated by itself
  (`docs/SERVER.md` section 8, point 8; on a Mac, section 14). LM Studio's docs don't list Windows Server; the release check runs its headless
  server there for each pilot release.
- **Optional Azure Document Intelligence (D-245):** off by default; an Admin switches it on (Settings → Reading)
  with the company's own resource's endpoint and key, and it then reads invoices beside AP Coder's own readers.
  It contacts only that endpoint, over HTTPS on port 443, with no proxy: IT opens that one host in the egress
  firewall. Test connection reads the made-up sample and names the region when Azure's answer does.

### 6.12 Excel/CSV and custom exports

- Excel (sheets Invoices, GL lines, By GL account), CSV (one row per GL line), and a **custom layout** (any columns,
  date format, delimiter) for an ERP import that isn't JD Edwards. `erp/exports.py`, `erp/export_layout.py`.

### 6.13 Managers confirming the coding (D-138)

- **What:** *Send to manager* on the review screen parks the invoice waiting for the manager of its cost centers;
  their answer (confirmed, or sent back with what to change) brings it back to the review queue. Laptop: a
  ready-made `.eml` request and AP records the reply (kept in `emails/manager/`); server: a **Manager** role that
  answers on screen and sees only its own requests (`web/roles.py` `MANAGE`). Code: `core/store/managers.py`,
  `coding/manager_mail.py`, `web/pages/manager.py`.
- **Company choices to confirm:** which invoices need a manager (today AP decides each time; a rule by amount or
  cost center would be a next step), who manages each cost center (on the laptop remembered from the first request
  for each cost center, `cost_centers.manager_name`; on the server set on the users page; an import column for it
  is not built yet), and whether the email should be sent by the company's mail server instead of AP's own Outlook (it
  would be a named internal system under D-104).

---

## 7. The company's information to gather

**The data rule** (the company's AI team sets it before day one): you work on the code and on made-up invoices, on the
developer's managed computer, never on the pilot's machine or with its data. Anything that touches the company's data
(importing master data, a real invoice, a restore) is done by the company's people (IT, the JDE team, AP) from the
steps you prepare; a fault on a real invoice is reproduced on a made-up copy. The one use the developer may ask the AI
team for is the JD Edwards development environment; and, read-only through the ReportsNow MCP server, E1's
set-up, never its rows (D-340, `AGENTS.md`).

Nothing below is in the repository, and no row of it may be committed (E1's set-up may: D-340). Collect it inside the
company, keep it in the data folder or the company's own document store, and import it through the dashboard. The people
are named nowhere in the code: ask whoever handed this over to you for the pilot tester, the AP lead who decides, the
JDE / CNC contact, IT's contact for the pilot's machine and the server, and who owns the company's repository and CI.

| What | From | Goes to |
|---|---|---|
| Chart of accounts AP posts to; cost centers / BUs | Finance / JDE team | GL accounts & tax → import (6.4) |
| Tax receivable accounts; PST treatment | Tax / Finance | GL accounts & tax → How each sales tax posts (6.5) |
| Vendor master (AN8, name, tax IDs, terms, hold) | E1 supplier export | Vendors → import (6.3) |
| Open POs with receipts (if PO-matched) | E1 / Procurement | Purchase orders → import (6.6) |
| Invoices already in E1 (the last 12 to 18 months) | E1 voucher export | Exports → Invoices already in the ERP (6.6) |
| Posted AP lines of past invoices, any period (vendor, description, GL, cost center) | JDE team / AP | Learning & accuracy → Teach from past coding |
| Exchange rates (for invoices in other currencies; the approval limit uses them) | Treasury / AP lead | Settings → Review |
| A second backup folder (a network share) | IT | Settings → Data & backups → *Also copy each backup to* |
| Bank accounts that pay AP | Treasury | GL accounts & tax → Bank accounts (6.7) |
| The JDE worksheet's answers (55 questions, tax areas, account mapping, AN8s) | JDE team | Settings → JD Edwards E1 → Import the answers (6.1) |
| The payment terms code the companies of the group's vouchers take (up to 3 characters, as in F0014; blank: their own terms), and the G/L offset classes or search types that mark them in the supplier list | JDE team / AP lead | Settings → JD Edwards E1 → More fields → *Payment terms code of the companies of the group*; Setup → JD Edwards files, the supplier list's card (D-377, D-353) |
| Whether R04110ZA takes a blank VLGLC from the supplier master (no: tick the box, and each voucher carries its supplier's own offset class; nothing is typed) | JDE team (the worksheet asks) | Settings → JD Edwards E1 → More fields → *Send each supplier's own G/L offset class (VLGLC)* (D-378) |
| The document type Voucher Match (P4314) gives a subcontract's progress billing (2 characters; blank: the document type) | JDE team (the worksheet asks) | Settings → JD Edwards E1 → More fields → *Progress billing document type* (D-379) |
| Which companies of the group filed the closely related election with the company (ETA s.156, form RC4616; the QST's FP-4616-V) | Tax / AP lead | GL accounts & tax → Closely related election: type their numbers, or tick the companies of the group offered there (D-354, D-380) |
| Payment terms → E1 terms codes | JDE team | Settings → JD Edwards E1 → terms table |
| AIS address, environment, service user and role; the seven orchestrations | JDE / CNC team | Settings → API connection (6.2) |
| How emails reach the invoices folder | The developer builds the flow; IT / M365 admin gives its account access to the AP mailbox | `docs/MAILBOX_SETUP.md` (6.8) |
| Finance Hub landing zone or share | Data team | Settings → Finance hub (6.9) |
| The pilot's machine (recommended: a Linux workstation with an NVIDIA graphics card), certificate, service account, DNS name | IT | `docs/SERVER.md` section 1 (6.10) |
| Coding policy; meals accounts; approval limit | AP lead | GL accounts & tax → Coding policy; Settings → Review |
| The rule that says which invoices AP Coder owns in the pilot; today's touch time an invoice, timed | AP lead | `docs/PILOT_PLAN.md` |
| E1's vouchers for the parallel week (F0411, and F0911 for the distribution; the columns are in `docs/JDE_E1.md`) | JDE team | `python -m ap_coder pilot-score` (the pilot's parallel week) |
| If Azure Document Intelligence is wanted (optional, D-245): a resource of the company's own in Canada Central, tier S0 (F0 reads 2 pages and 4 MB only), its endpoint and key, the egress firewall rule for its one host (`<name>.cognitiveservices.azure.com`, 443, no proxy), the expected monthly pages and the company's price a 1,000 pages (list: about US$10) | IT, the AI team | Settings → Reading → Azure Document Intelligence (an Admin) |
| LM Studio and the models (a chat model: Gemma 4 12B or Qwen 3.5 9B; OvisOCR2's GGUF and vision file) | IT, from LM Studio's model catalogue | `docs/LM_STUDIO.md`, `docs/PILOT.md` "What you need" |
| The model register: each local model's publisher and licence (Gemma 4, Google, and Qwen 3.5, Alibaba's Qwen team, are published under Apache 2.0; OvisOCR2's from its model card; LM Studio has been free for work use since July 2025). They run offline: nothing is sent to their publishers | The AI team, before the security review (step 7) | `docs/LM_STUDIO.md` |

---

## 8. The recommended order of work

Phase 0 and Phase 1 (D-145; the checklist is `docs/PILOT_PLAN.md`): **Phase 0** connects AP Coder to the company's
systems, then **the pilot** (Phase 1) runs on them with up to 10 people, the pilot tester and AP clerks. Each step
ends with something a person can check. Don't start the next while the last one's tests are red. Dates move with the
approvals, not with the build.

**Phase 0: connect to the company**, in this order. It ends when the company's IT and the JDE team sign it off.

1. **Land the code.** Import it into the company's repository and add the public one as `upstream` (*Moving into
   your company's repository*, above; section 1 when only files can be moved), run the default test tier and
   `pilot_check.py`, get CI running in the company's system (section 3: the runners and hosts it needs). Replace the README's CI badge and links, which point
   at the original GitHub repository. *Done when* the tests are green on the company's CI and the dashboard opens.
2. **The pilot's machine in server mode.** One machine that runs AP Coder and both AI models (`docs/SERVER.md`
   section 1, D-207): recommended, a Linux workstation with an NVIDIA graphics card of 16 GB or more, on Ubuntu LTS
   (`docs/SERVER.md` section 15); or a Mac mini with 32 GB (`docs/SERVER.md` section 14); or a Windows Server
   virtual machine with a graphics card in a cloud region in the company's country. AP Coder runs `--workers 4` and
   2 to 3 capture processes there (`docs/SERVER.md` section 1, *Memory on one machine*); its disk is encrypted, LM
   Studio's logs deleted on a schedule and LM Studio started again when it stops (`docs/SERVER.md` section 8, points
   7 and 8). Never asleep, in a locked spot or the company's data centre, on a UPS, put on the company network by IT
   (a fixed address, the name staff type). IT gives it a burn-in week (a restart, a power cut, the services killed,
   as `docs/SERVER.md` section 14 does on a Mac; it measures how fast it reads too), then sets AP Coder up in server mode: the service, the first Admin, the users. Import the company's
   master data there (section 7), the vendors' AN8s included. *Done when* the pilot tester and the clerks log in from
   their browsers and a real invoice is read and coded.
3. **The AP inbox.** The developer builds the Power Automate flow of `docs/MAILBOX_SETUP.md` (D-147), and IT
   gives the flow's account access to the AP shared mailbox (AP Coder never holds the mailbox's password; on a Linux
   or Mac server the emails come through a file share it mounts at boot); schedule `python -m ap_coder watch`.
   *Done when* a week of AP's mailbox lands in the review queue with nothing lost.
4. **AP Coder's logins and authenticator codes for the pilot team** (built, D-146; 6.10). The first Admin, then an
   Admin adds the pilot tester and each clerk on *Users*; each signs in with the temporary password, chooses their
   own, and sets up an authenticator app on their phone. *Done when* every one of them has signed in with a code
   from their phone, and an Admin has reset one person's authenticator as a drill.
5. **JD Edwards read and write, in PY.** Send the JDE worksheet and import the answers (6.1). The JDE team builds the
   seven orchestrations of `docs/JDE_ORCHESTRATIONS.md` in E1's test environment (PY): read first (it replaces the
   CSV imports of step 2), then write with dry runs. Write means AP Coder creates *pending* voucher batches; under
   E1's batch approval (*Manager Approval of Input*) AP approves each batch and posts it in E1, so a person makes the
   final check. Resolve every point of `jde.UNCONFIRMED` and the "To confirm" list; the batch files stay as the
   fallback. *Done when* a test batch posts in PY exactly as AP would have keyed it.
6. **Job costing.** Build job, cost code and cost type on a line (6.4; about 3 to 4 weeks), each step a test first.
   *Done when* job lines are coded, learned and posted to PY.
7. **The security review (and a penetration test if IT requires one).** The company's IT security team reviews AP
   Coder (to OWASP ASVS Level 2); if it wants a firm to test it too, book it early, firms need weeks of notice. They
   are conditions for production write access only: read access and the work in PY go ahead meanwhile. *Done when*
   they are signed off, and with them Phase 0.

**The pilot** (Phase 1, `docs/PILOT_PLAN.md`):

8. **A parallel week, then four measured live weeks.** One rule decides which invoices AP Coder owns, so each is
   entered in one system only. In the parallel week AP Coder writes only into PY, scored with `pilot-score` against
   what AP posted in production. Then live: AP Coder creates pending batches and AP approves and posts them in E1,
   with no double keying. Rollback steps and their triggers are written down before going live; AP Coder's vouchers
   are reconciled before the first payment run that pays them. Touchless processing stays off (D-144). *Done when*
   the 5-part gate of `docs/PILOT_PLAN.md` is scored on live weeks 2 to 4 and the AP lead decides go or no-go.

Then, if it goes well, Phase 2: AP Coder for all of AP over about 12 months on a company server (6.10) that also becomes the
Finance AI Hub, where finance runs its local-model and other workflows beside AP Coder (and the company's approved
Claude where the AI team allows it); the whole company after that. And the Finance Hub feed (point the feed at the
landing zone; the data team builds the reports. *Done when* the hub shows AP Coder's invoices and accuracy).

Likely company-specific work to weigh along the way: the company's own approval workflow, and any invoice layouts
the parallel week shows it reads badly (each one: a test first, then the fix, see section 9).

---

## 9. House rules (they apply to you too)

From `CLAUDE.md`, with why:

- **Offline at run time.** Nothing connects to the internet unless `AP_ALLOW_INTERNET=1` (developers, the bundle
  builder). Internal systems (JD Edwards' AIS) only at their saved address on the company network (D-104). A new
  connection gets the same treatment: off by default, an Admin switches it on, one named address, a test in
  `tests/offline/` that it reaches nothing else.
- **No company data in the repository.** It lives in the data folder; keep `.gitignore` as it is.
- **A bug fix starts with a failing test**, then the fix, then its entry: `python scripts/new_entry.py B 'what broke ·
  severity · test'` (single quotes; words holding a ', or on Windows: `--file entry.txt`) takes the next number and
  writes `docs/bugs/B-NNNN.md` (D-328; the format at the top of `docs/BUGS.md`, which keeps B-1442 to B-2997, frozen).
  A suspicion that didn't reproduce is an `N-` note: `python scripts/new_entry.py N 'what was suspected · checked'`.
- **Significant choices get an entry too**, `docs/decisions/D-NNN.md` from `python scripts/new_entry.py D --file
  entry.md` (the format at the top of `docs/decisions.md`, lines of 120 characters at most), and are named in the pull
  request. Never renumber; a reversed decision is marked "replaced by D-NN". Read the decisions before changing
  something that looks odd: most odd things have a reason there (`docs/decisions.md` to D-327, then
  `docs/decisions/`; full texts of D-01 to D-124 in `docs/archive/decisions-2026-10.md`).
- **Plain English in what people read** (the dashboard, guides): "pilot tester" for the person running the pilot.
- **Every check code needs its help** in `ops/help.py` (`tests/ops/test_help.py` enforces it); **every web route
  needs a role rule** in `web/roles.py` (`tests/web/test_roles.py` fails until it has one).
- **Copilot and other coding agents** read `AGENTS.md` and `.github/copilot-instructions.md`: these rules in short,
  sending them to `CLAUDE.md` first. Keep them short (a test holds each under 150 lines) and true to `CLAUDE.md`.
- **Tests stay green and are never skipped to get green.** Run `python scripts/check.py` after each change; CI runs
  everything.
- One file to open per computer at the app folder's top (`APProcessor.bat`, `APProcessor.command`); a new top-level
  file must be added to `scripts/upgrade.py` `BUNDLE_TOP` (a test checks).

**How changes are governed in the company's copy.** An AI coding agent wrote most of this code and its tests, so the
tests prove the code agrees with the agent's reading of the rules, not that the rules are right for the company. Before
production:
- **Every change goes in through a pull request** that a named person on the company's AI team reviews and approves
  before it merges (branch protection on the default branch). Add a `CODEOWNERS` file naming that team for the parts
  that move money or controls: `coding/tax*.py`, `coding/taxreturn.py`, `coding/vendors.py`, `core/store/invoices.py`,
  `web/roles.py`, `web/access.py`, `web/pages/login.py`, `erp/jde*.py`, `coding/bulk.py` and the touchless gates,
  `ai/verifier.py`.
- **CI adds, beside the tests, ruff and `pip-audit` it already runs:** a static security scan, secret scanning on the
  repository, and a report of the dependencies' licences.
- **Tax's test cases signed off by the company's Tax team**, and the JD Edwards vouchers proven in E1's test
  environment (Phase 0) before production write access.
- **One independent review of the code by a person** before production write access (Phase 0), and the security review's
  findings fixed like bugs: a failing test first.

---

## 10. Known limits and open questions

`docs/KNOWN_LIMITS.md` (eleven points) and, for JD Edwards, the open questions in `docs/JDE_E1.md` and the "To confirm"
list in `docs/JDE_ORCHESTRATIONS.md`. In short: the server mode not set up anywhere yet (Phase 0 sets it up on the
pilot's machine, which also runs the models: recommended, a Linux workstation with an NVIDIA graphics card,
`docs/SERVER.md` sections 1 and 15); minutes a page without a graphics card (4.5 to 5.5 on 4 vCPUs), so the pilot's
machine needs one or Apple silicon; sample data until the company's is imported; JD Edwards never tried against a real
E1 (Phase 0 tests read and write in PY); the mailbox flow set up in Phase 0, no direct mailbox connection by design; AP
Coder's own logins with authenticator codes (D-146), no single sign-on with the company's accounts (Entra ID a possible
later option); accuracy measured on samples only; job cost coding to build in Phase 0; Python installed by IT; the
security review (and a penetration test if IT requires one) in Phase 0, before production write access; the pilot's size
(up to 10 people) measured on 4 vCPUs and 16 GB, and the capacity for 300 to 400 people on a 4-core test machine, the
real server's figures estimates until Phase 2 (`docs/SCALE.md`).

---

## 11. Glossary

| Term | Meaning |
|---|---|
| AN8 | JD Edwards' address number: the supplier's key in E1 |
| AIS | JD Edwards' Application Interface Services: its REST API, which runs orchestrations |
| BU.Object.Subsidiary | An E1 account: business unit, object account, subsidiary |
| R04110ZA | E1's Voucher Batch Processor, which loads F0411Z1/F0911Z1 into vouchers |
| ITC / ITR | Input tax credit (GST/HST) / input tax refund (QST): tax AP gets back |
| Place of supply | The province whose sales tax applies (where the goods or services are delivered) |
| OvisOCR2 | The small vision model that reads every page, in LM Studio |
| Touchless | An invoice approved without a person, for a vendor with a track record (off by default) |
| Parallel week | The pilot's first week: AP Coder writes only into E1's test environment (PY), scored with `pilot-score` against what AP posted in production |
| PY | E1's test environment |
| Data folder | Where the company's data lives, outside the code (`~/APCoder` on a laptop, `private/` in a checkout) |
| CloseDesk | The original builder's Outlook assistant, where the page reader idea and `ai/figures.py` came from; not part of AP Coder, nothing to install |
| Pilot tester | The person running the pilot |
