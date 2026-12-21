# How AP Coder runs

The end-to-end map of what happens from the double-click to the dashboard, on Windows, macOS and Linux: which
Python is used, what is installed and from where, what an update does to an older install, what is written where,
and every place the network could be touched. For IT (what to install, where to look) and for developers (where
each step lives: `file:function`). Everything here is read from the code; when the two disagree, the code wins and
this file is wrong.

AP Coder is an **offline** build: nothing it runs connects to the internet unless a developer or the bundle builder
sets `AP_ALLOW_INTERNET=1` (`ap_coder/ops/offline.py:internet_allowed`). The exceptions, by design and each off by
default, are switched on by someone on purpose: the optional Azure Document Intelligence, the company's own resource
(an Admin's switch in Settings → Reading, D-245), the
finance hub feed (a shared folder; OneLake only with `AP_ALLOW_INTERNET=1`), the JD Edwards AIS connection (a named
internal system, D-104) and server mode, which listens on the network over HTTPS
([section 10](#10-the-network-every-place-and-its-gate)).
The setup is offline too from the offline bundle; from the code alone (GitHub's ZIP or a git checkout: no
`bundle_manifest.json`, `wheelhouse/` or `models/`) it downloads its packages and OCR models once, unless
`AP_ALLOW_INTERNET=0` (`scripts/launch.py:plain_download`); the dashboard it starts stays offline. Its launcher also
asks GitHub once a start for a newer tested release, and downloads one only when the person says yes (D-247,
[section 6](#6-update-and-takeover-from-an-older-install)).

Contents: [1 The files](#1-the-files-that-start-ap-coder) ·
[2 Flowchart](#2-the-launcher-at-a-glance) ·
[3 Finding Python](#3-finding-python) ·
[4 The .venv](#4-the-venv) ·
[5 Packages](#5-packages-the-wheelhouse-and-pip) ·
[6 Update and takeover](#6-update-and-takeover-from-an-older-install) ·
[7 Data, models, checks, shortcut](#7-data-folder-models-self-check-shortcut) ·
[8 The server](#8-the-server) ·
[9 Data folder and what is written where](#9-the-data-folder-and-everything-ap-coder-writes) ·
[10 Network](#10-the-network-every-place-and-its-gate) ·
[11 Per-OS notes and troubleshooting](#11-per-os-notes-and-troubleshooting) ·
[12 Compared with CloseDesk](#12-compared-with-closedesk) ·
[13 Bugs found in this pass](#13-bugs-and-inconsistencies-found-while-mapping)

## 1. The files that start AP Coder

| File | What it does |
| --- | --- |
| `APProcessor.bat` (Windows) | The double-click. Finds a Python, then runs `scripts\launch.py` with it. ASCII, CRLF, every path quoted (`tests/launcher/test_launcher_scripts.py`). |
| `APProcessor.command` (macOS; Linux from a terminal) | The same for bash 3.2 (macOS's `/bin/bash`). |
| `APProcessor.bat --installer` / `./APProcessor.command --installer` | The same setup plus the installer's questions (`scripts/install.py`; its options after `--installer`). Run over or beside an older version it does what the double-click does (stale files removed, old settings retired, older installs cleaned up after the self-check); run again with nothing changed it says *Nothing to update* in seconds. |
| `scripts\terminal.bat` (Windows) | A command prompt in AP Coder's folder (the one above `scripts\`) with `.venv\Scripts` first on `PATH` (no `activate.bat`, which hard-codes the folder the .venv was made in). |
| `scripts/launch.py` | Every step after Python is found (standard library only until the packages are installed). |
| `scripts/running.py` | Finds an AP Coder already running and stops an older one. |
| `scripts/upgrade.py` | Taking over from older installs: record, data move, file paths, stale files, clean-up. |
| `scripts/check_deps.py` | Which requirements in `pyproject.toml` are missing or too old. |
| `scripts/first_run.py` | `choose_data_dir` (used by the launcher); run alone it also copies the models. |
| `scripts/fetch_models.py` | Copies the OCR models from the bundle's `models/` into place (PP-OCRv4's come with RapidOCR). |
| `scripts/pilot_check.py` | The self-check: reads the ten sample invoices with no AI model and no Azure. |
| `scripts/build_offline_bundle.py` | IT, on a computer with internet: builds the offline ZIP (code, `wheelhouse/`, `models/`, `bundle_manifest.json`). |
| `ap_coder/ops/cli.py:cmd_serve` → `ap_coder/web/server.py:serve` | The dashboard server (`python -m ap_coder serve`). |

One file to open per computer: older versions also shipped `install.bat` / `install.sh`, `start.bat` / `start.sh`
and a top-level `terminal.bat`. Unzipped over such a folder, the new version removes them (`scripts/upgrade.py:prune_stale`),
and `scripts/upgrade.py:LAUNCHERS` still recognises a folder that has only them.

## 2. The launcher at a glance

```mermaid
flowchart TD
    A["Double-click APProcessor.bat / APProcessor.command"] --> B{".venv Python starts and<br/>launch.py --venv-ok says yes?"}
    B -- yes --> L
    B -- no --> C{"A Python 3.11 or newer<br/>(3.12 first)?"}
    C -- no --> X1["Says: too old / not installed, what to do<br/>pause, exit 1"]
    C -- yes --> L{"Take .ap_coder_launch.lock"}
    L -- "another start holds it" --> W["Wait for its dashboard and open it<br/>(an older one is stopped first)"]
    L -- taken --> N{"A newer install is the current one?"}
    N -- yes --> H["Hand over to the newest folder's launcher"]
    N -- no --> V{"Running inside .venv?"}
    V -- no --> BS["bootstrap: a Python the wheelhouse fits?<br/>reuse / create / remake .venv"] --> R
    V -- yes --> R["run(): inside .venv"]
    R --> T{"AP Coder already running?<br/>running.take_over"}
    T -- "same folder and version, or newer" --> O["Open it in the browser; start nothing"]
    T -- "older, or another folder" --> S["Stop it: POST /shutdown with its token,<br/>else end its process"] --> U
    T -- "nothing running" --> U["'Updated AP Coder from X to Y'<br/>remove files the old version left (manifest)"]
    U --> PK["Install only missing packages<br/>pip --no-index --find-links wheelhouse"]
    PK --> D["Settle the data folder, move legacy data,<br/>comment out retired .env keys"]
    D --> DB{"Database made by a newer AP Coder?"}
    DB -- yes --> X2["Stop: start the newer AP Coder"]
    DB -- no --> M["OCR models (once), record install,<br/>marker, desktop shortcut"]
    M --> SC{"First run, packages installed,<br/>an update, or --check?"}
    SC -- yes --> PC["Self-check: scripts/pilot_check.py"] --> CL
    SC -- no --> CL{"Older installs and the self-check passed?"}
    CL -- yes --> CU["Clean up the older installs"] --> SUM
    CL -- no --> SUM["Readiness summary"]
    SUM --> SV["python -m ap_coder serve --port N --no-browser"]
    SV --> BR["Browser opened once it prints 'AP Coder is running at'<br/>or answers /healthz"]
```

Two processes take part on a first run: the Python the double-click found runs *phase 1*
(`scripts/launch.py:bootstrap`: make `.venv`), then `.venv`'s Python runs *phase 2* (`scripts/launch.py:run`) with
`--venv=created|recreated|reused`. Phase 1 holds the lock for both (`AP_LAUNCH_LOCK_HELD` tells phase 2). Once
`.venv` works, the double-click starts phase 2 directly. Everything said by either phase also goes to
`~/.ap_coder/logs/launch.log` ([section 9](#9-the-data-folder-and-everything-ap-coder-writes)).

Options (`scripts/launch.py:parse`): `--check` (run the self-check again), `--no-start`, `--yes`, `--installer`;
anything else (`--port 8502`, `--address 0.0.0.0`) goes to the server. Environment: `AP_NO_PAUSE=1` (no "Press a
key" at the end, for automated runs), `AP_ALLOW_INTERNET=1` (developers), `BROWSER=none` (open no browser).

## 3. Finding Python

AP Coder runs on any CPython **3.11 or newer** (`scripts/launch.py:MINIMUM`; no upper bound). 3.12 is preferred,
then the other versions the offline bundle is built for (3.11, 3.13, 3.14), because the wheelhouse has packages
only for those. `pyproject.toml` says `>=3.11` too, and `ap_coder/ops/doctor.py` fails on an older one (D-55).
Python is never installed by the offline build.

### Windows: `APProcessor.bat`

1. `pushd "%~dp0"` (not `cd`: from a network share `\\server\share\AP Coder` it maps a drive letter first).
2. `PYTHON_MANAGER_AUTOMATIC_INSTALL=false`: asking the new Python install manager's `py` for a version that is not
   installed never downloads it.
3. **`.venv` first** (`:venvpython`): `.venv\Scripts\python.exe scripts\launch.py --venv-ok` must exit 0
   (`scripts/launch.py:venv_fits`: pip is there, and it is not the case that the bundle has no packages for this
   .venv's Python *and* AP Coder's core packages are missing *and* a Python the bundle fits is installed). Then that
   Python is used whatever version made it.
4. **`:findpython`**, first that is 3.11 or newer wins:
   `py -3.12`, `py -3.11`, `py -3.13`, `py -3.14`, `py -3`, `python`, `python3`, then
   `%LOCALAPPDATA%\Programs\Python\Python312|311|313|314\python.exe`, `%ProgramFiles%\Python312|...\python.exe`, then
   any `Python3*` folder in those two places.
5. **`:try`** asks each one `sys.exit(major*100 + minor)` with no window and no input (`<nul >nul 2>&1`): the exit
   code is the version (312). Anything below 200 or from 400 up is "not a Python": the py launcher's "no such
   version" code, and **the Microsoft Store alias** (`WindowsApps\python.exe` when Python is not installed), which,
   given arguments, prints a hint and exits 9009 instead of opening the Store. A Python older than 3.11 is
   remembered (`OLDPY`) so the message says *"Python 3.10 is installed, but AP Coder needs 3.11 or newer"*, not
   "not installed".
6. From the code alone (no `bundle_manifest.json`, `wheelhouse\` or `models\`), or with `AP_ALLOW_INTERNET=1`, and
   never with `AP_ALLOW_INTERNET=0`; `winget` present: `:installpython` offers `winget install Python.Python.3.12
   --scope user`, then searches again.
7. None: the message says to ask IT for Python 3.12 from python.org with *Add python.exe to PATH*; `:fail` pauses
   (unless `AP_NO_PAUSE`) and exits 1.

### macOS and Linux: `APProcessor.command`

1. `cd "$(dirname "$0")"`.
2. **`.venv` first**: `.venv/bin/python scripts/launch.py --venv-ok` (as on Windows).
3. **`candidates`**: `python3.12`, `python3.11`, `python3.13`, `python3.14`, `python3.15` … `python3.40`, `python3`,
   `python` on `PATH`; on a Mac also `/opt/homebrew/bin/…` (Homebrew, Apple silicon), `/usr/local/bin/…` (Homebrew
   on Intel, python.org's links) and `/Library/Frameworks/Python.framework/Versions/3.x/bin/` (python.org). A Finder
   double-click gets launchd's short `PATH` (`/usr/bin:/bin:…`), so these folders are listed explicitly.
4. **`find_python`**: each candidate is resolved (`command -v`), asked its version (`py_version`), deduplicated, and
   ranked (`rank`): 3.12, 3.11, 3.13, 3.14 in that order, then any newer 3.x; the best rank wins, the first found on
   a tie (so `python3` that is 3.12 beats `python3.14`). Older ones only feed the "too old" message.
5. **Apple's stand-in** `/usr/bin/python3` (without Xcode or the Command Line Tools it only opens an install
   dialog) is not even run unless `xcode-select -p` names a developer folder that has `usr/bin/python3`
   (`apple_python_ok`); asking `xcode-select` never opens a dialog.
6. None: says what to install (`brew install python@3.12` or python.org) and `stop`s (pause unless `AP_NO_PAUSE`).

The script is bash 3.2 (no associative arrays, `mapfile`, `${var,,}`, `&>>`…): `tests/launcher/test_launcher_scripts.py`
refuses every bash-4-only form and runs `bash -n` on it.

### Inside launch.py: a better Python than the one found

`scripts/launch.py:bootstrap` reads which Python versions the wheelhouse can serve on this computer
(`fitting_pythons`: from the compiled core wheels' tags, numpy, pandas, pyarrow, pymupdf, pillow, pydantic-core;
from `bundle_manifest.json`'s `targets` when there are none). If the Python found is not one of them and another
installed one is (`find_python`: `py -3.X` and the python.org folders on Windows; `python3.X` on `PATH`, Homebrew and
python.org on a Mac), it re-runs itself with that one (*"Python 3.14 has no packages in this offline bundle: using
Python 3.12"*).

## 4. The .venv

`scripts/launch.py:ensure_venv`:

* **reused** when `venv_works` (its Python starts and `import encodings, pip` works): nothing is reinstalled;
* **created** with `python -m venv .venv` the first time;
* **recreated** (deleted, then made again) when it is broken, or when `bootstrap` decides to *rebuild*: .venv was
  made with a Python the wheelhouse has no packages for, the Python running now is one it has, and `--venv-ok`
  says no. A .venv that can't be deleted stops with "close every AP Coder window, delete the .venv folder".
* Linux: Debian and Ubuntu's own Python can't make a .venv without the `python3.X-venv` package (no `ensurepip`);
  the hint then names it (`sudo apt install python3.12-venv`) instead of "reinstall Python".

What the .venv has been through is kept in `.venv/ap_coder_launcher.json` (`STATE`: `setup_done`, `fingerprint`,
`version`, `build`, `commit`, `port`, `self_check`, and the "tried once" marks `ocr_failed`,
`azure_failed`, `models_failed` (with `models_tries`: a failed download's starts today); it goes with the .venv when
that is remade. The fingerprint is `pyproject.toml` plus the build (`ap_coder/core/paths.py:build_stamp`: the
commit in `ap_coder/BUILD`, which GitHub's ZIP and the offline bundle fill in; a checkout's HEAD; else a hash of the
code), so a newer build of the same version is an update too.

## 5. Packages: the wheelhouse and pip

`scripts/launch.py:ensure_packages` → `_ensure_packages`, on every start:

1. **What is missing** (`missing_packages` → `scripts/check_deps.py:problem`, `self_problem`): each requirement of
   `pyproject.toml` (and the `ocr` extra) that is not installed or is older than asked, and whether `ap_coder`
   itself is installed (editable) *from this folder* (read from pip's `direct_url.json`, network shares included).
   Nothing missing: "Packages: N needed, all in place: nothing to install", nothing runs; else "3 of N missing:
   installing those", only those (never `--upgrade`: a package already good enough stays as it is, D-231).
2. **Where from** (`pip_source`): the offline bundle's `wheelhouse/` with `--no-index --find-links` (never the
   internet). Without one: PyPI from the code alone (`setup_online`, unless `AP_ALLOW_INTERNET=0`) or with
   `AP_ALLOW_INTERNET=1`; else (a bundle missing its wheelhouse) nowhere (`without_wheelhouse`: AP Coder still
   starts when its core packages are there, and says what is missing; core missing stops with "unzip the full
   offline bundle").
3. **The wheelhouse folder** (`wheelhouse_dir`): `wheelhouse/`, or the one folder of wheels inside it (a wheelhouse
   copied over another lands in `wheelhouse/wheelhouse`), else one **near-miss** name (`NEAR_MISS`: `.wheelhouse`,
   `wheelhouse (1)`, `Wheelhouse-old`, or `<bundle>/wheelhouse` of a bundle unzipped into this folder). Several
   near-misses: nothing is guessed; the start stops and names them.
4. **Does it fit** (`wheelhouse_misfit`): the core wheels' tags are compared with this Python's (`here_tags`, as pip
   judges them). A Windows wheelhouse on a Mac, or cp312 wheels for Python 3.14, stops with one plain sentence
   (which bundle or Python to use) instead of pip's long error. With `AP_ALLOW_INTERNET=1` it falls back to PyPI.
5. **pip** (`pip_install`): `python -m pip install --disable-pip-version-check --progress-bar off <source> …`, its
   "already satisfied" lines hidden. First install: `-e .[ocr]`, then `-e .` if the OCR add-on fails (AP Coder runs
   without OCR; not tried again until `pyproject.toml` changes: `ocr_failed`). Later: only the missing
   requirements. A full disk (`DISK_FULL`) is said as that, with the size of the older installs' .venv folders.
6. **The optional Azure check's packages** (`ensure_azure`): from the wheelhouse only, when it carries them; never
   from the internet, never a reason to stop.
7. **Registration** (`refresh_registration`): unzipped over an older version, `ap_coder` is registered again
   (`--no-deps -e .`) so the running server reports the new version.

## 6. Update and takeover from an older install

A new version is installed by unzipping its bundle **anywhere** (a new folder, or over the old one) and
double-clicking its `APProcessor`. Nothing is installed twice; the data is never opened by older code.

**The record** (`ap_coder/core/paths.py`): `~/.ap_coder/settings.json` (`AP_USER_SETTINGS` overrides) holds `data_dir`,
`installs` (each folder started: version, build, last run), `current`, `desktop_shortcut`, `shortcut_target`,
`data_move` (while a move runs) and the reviewer's name. Written whole to a `.part` file, then replaced
(`write_user_settings`).

**The notes folder** (`paths.label_notes_folder`, D-335): every version reads the record in `~/.ap_coder`, and its
`current` is what stops an older folder from opening newer data, so that folder never moves. After `write_marker`,
an ordinary laptop start (not the server, a demo or with `AP_USER_SETTINGS` set) writes `~/.ap_coder/README.txt`
(what the folder is, in fixed words naming no folder) when it is missing, then hides the folder in File Explorer on
Windows (`paths.hide_folder`: the folder's attribute alone, its others kept; its files are never hidden, so every
version still writes them whole). A README already there means it is never hidden again: a folder someone showed
again stays shown. The start that hid it says so in one line (not a new computer's first start, where it was never
seen). A failure is logged and never stops the start. To open the hidden folder, type `%USERPROFILE%\.ap_coder` in
File Explorer's address bar; Help → Report a problem's Open the logs folder opens its `logs`.

**Before anything** (`scripts/launch.py:installed_already`, phase 1, D-231): `scripts/upgrade.py:newer_install` —
when the current install is another folder holding a newer version (read from that folder's `pyproject.toml` and
`bundle_manifest.json`, not only the record), this older folder sets up and starts nothing: *AP Coder X is installed
in ...: use its shortcut* (the newer one is opened when it runs), and it puts itself on record so the newest cleans
it up. A database a newer AP Coder made stops it too (`database_too_new(early=True)`, sqlite alone). When the current
install is an older one (`older_install`), the window asks *Update it to Y? ... [Y/n]* before anything is stopped,
recorded or pointed here; No changes nothing. `--yes`, `AP_NO_PAUSE=1` or no terminal: no question, as before.

**A newer tested release** (`scripts/launch.py:offer_update`, `scripts/releases.py`, D-247): right after that, in
phase 1, AP Coder from GitHub's ZIP or a checkout asks GitHub's releases for the newest tested build (tag
`v<version>-build.<commit>`, made by `.github/workflows/builds.yml` once CI passed on main): the highest version, then
the latest commit time of its notes' build line, wherever GitHub lists it (one day's builds are listed by tag name, not
by time). Newer than this folder (a
higher version, or the same one committed later): said with its notes, then *Update now? Your invoices and
settings are kept (a backup is made first). [Y/n]*. Yes: its ZIP is
downloaded beside this folder, checked against its SHA256SUMS, unzipped into a new folder beside this one (a name that
would land outside it refuses the ZIP), and that folder's own `APProcessor` is run in this window
(`launch.handover`, this start's lock let go; `AP_UPDATE_FROM` tells it the takeover was said yes to), which takes over
as below. No: remembered for that release (`update_skipped` in the record; `--update` asks again). A failure is said
and this version starts.

**Already running** (`scripts/running.py:take_over`, at the start of `run`): candidate ports are the one asked for,
this folder's last, every install's last, 8501, and the one in `<data>/.ap_coder_server.json`. On each:

* **0.2+ server**: `GET http://127.0.0.1:<port>/healthz` (no proxy) answers `{"app": "ap-coder", version, folder,
  pid, port, user}` (`user`, the computer account running it, only to this computer). Another account's (a second
  Windows user sharing the folder): never opened (it works under that person's name) nor stopped; the start says
  whose it is and stops (`scripts/launch.py:someone_elses`). Same folder and version: opened, nothing started.
  Newer: opened, never stopped. Older, or another folder: `POST /shutdown` with `X-AP-Coder-Token` from the server file; if that fails, the process listening on
  the port (`port_owner`: `/proc` on Linux, `lsof` on a Mac, `Get-NetTCPConnection` on Windows) is ended, but only
  when its command line is AP Coder's (`is_ap_coder_process`).
* **0.1 Streamlit dashboard** (no `/healthz`): recognised by its font `/app/static/InterVariable.woff2`, stopped
  through its process (`streamlit run …ap_coder…dashboard.py`); its folder (from the command line) is remembered for
  the clean-up.
* **`watch` / `read-pages`** (`scripts/running.py:workers`): each leaves `<data>/.ap_coder_worker-<pid>.json` (pid,
  command, folder, version, build) while it runs (`ap_coder/ops/cli.py:running_note`). An older one, one from another
  folder, or this folder's of another build (a newer ZIP of the same version unzipped over it, as a dashboard's; a
  note without a build, by an AP Coder from before B-3825, counts as another build, B-3853; one build told two
  ways in a git checkout does not, `may_be_same_build`, B-3868) is stopped
  (`stop_worker`: as Ctrl+C, then ended; only a process whose command line is AP Coder's
  `watch` / `read-pages`) before the clean-up deletes the `.venv` it runs from: it would otherwise mark every new
  invoice failed. A note whose process is gone is removed.
* Can't be stopped: "close the old AP Coder window", waiting up to a minute, then the start stops (`blocked`).

**"Updated AP Coder from X to Y"** (`previous_install`): this folder's `.venv` state names another fingerprint,
version or build; or, in a new folder, the newest older install on record.

**Stale files** (`scripts/upgrade.py:prune_stale`): only when `bundle_manifest.json` lists the bundle's files and the
folder is not a git checkout. Files under `ap_coder/`, `scripts/`, `tests/`, `samples/`, `wheelhouse/`, `models/`
that the manifest does not list are deleted (a folder only when this bundle's own files for it are there), and AP
Coder's own top-level files it no longer ships (e.g. `streamlit_app.py`). Never `private/`, `data/`, `docs/`.

**The data folder** (`scripts/upgrade.py:settle_data_folder`, through `scripts/first_run.py:choose_data_dir`):
`AP_PRIVATE_DIR` as it is; else a move on record (`data_move`) is finished first; else the recorded folder; else
`~/APCoder` (or this folder's `private/` when it already holds data) is recorded. Data kept inside a code folder
(`<folder>/private`, AP Coder 0.1) is moved to `~/APCoder` (`move_data`: recorded while it runs, resumed by the next
start, a failure stops the start: AP Coder never runs on half the data), unless `~/APCoder` already holds other
data (then it stays, and that is said).

**The settings file** (`scripts/launch.py:settle_settings`): a `.env` or data left in the code folder moves to the
data folder (`upgrade.adopt_legacy`; when the data folder has its own, the old one goes whole to
`backups/from-<folder>-<date>/`); settings no longer read (`ap_coder/core/config.py:RETIRED_SETTINGS`: `AP_PAGE_READER`,
`AP_PAGE_READER_SCOPE`, `AP_LLM_PROVIDER`) are commented out with a note (`ap_coder/core/envfile.py:retire`).

**File paths** (`scripts/upgrade.py:repoint_files`): invoices record their file as an absolute path. Every path into
an older folder (its `private/` invoices, its `samples/` demo invoices) is pointed at the file's new place, or the
file is copied into `data/invoices/`, in one transaction after a backup (`_backed_up`:
`backups/ap_coder-<date>-before-update-file-paths.db`). While the database still needs a file it could not copy,
the older folder is kept.

**The backup before an update** (`scripts/launch.py:backup_before_update`, D-143, B-3572): a start that takes over
from an older AP Coder (a yes to *Update now?*, or `previous_install`: unzipped over or beside it) backs the database
and the data folder's files up (`backups/ap_coder-<date>-before-update-<version>.db`, `server_update.safety_copy`)
before anything opens them, whatever the database's version; the installer (`--installer`, `scripts/install.py`
`main`) too, before its checks open the database (it records this version, so no later start would); not
`server-update`'s set-up (it makes its own). One that can't be made stops the start, the database untouched.

**The database** (`ap_coder/core/store/_base.py:StoreCore._before_migrating`, `_migrate`): `settings.schema_version`
(now `SCHEMA_VERSION = 25`). Older: backed up first (`backups/ap_coder-<date>-before-update-from-schema-<n>.db`), then
migrated step by step. Newer: refused (`DatabaseTooNew`) and never opened. The launcher checks this before starting
the server (`scripts/launch.py:database_too_new`) and stops with "start the newer AP Coder".

**Clean-up** (`scripts/upgrade.py:clean_up`), only after the self-check passed: for each older install its data
moves out, its files are repointed, then the whole folder goes when `removable` allows (a bundle folder with
`APProcessor` and a manifest or `.ap_coder_install.json` marker, not a git checkout, not running — its launch lock
free —, holding nothing AP Coder did not put there: `user_files`). It is renamed first (`remove_folder`; fails at
once on Windows while a window still uses it) to `<name>.removing-<date>`, then deleted; what could not be deleted
is finished on a later start. A folder that must stay still loses its `.venv` and `models/`. The space freed is said.
A folder beside this one that was cleaned up that way and kept (nothing left to take: no `.venv`, `models/`, `.env`
or data) is not found again on later starts (`upgrade.left_to_clean`), so it is said once.

## 7. Data folder, models, self-check, shortcut

* **Data folder** (`scripts/launch.py:ensure_data_folder`): created with `invoices/`; the readiness line checks it is
  writable (`readiness`).
* **Database too new**: see above.
* **OCR models** (`scripts/launch.py:ensure_models` → `scripts/fetch_models.py:setup`): RapidOCR 3's models, PP-OCRv4
  (det, cls, rec: inside its package) and PP-OCRv5 (det, rec; the same cls), are copied from the bundle's `models/`
  into RapidOCR's package folder inside `.venv`, only when missing or damaged (SHA-256 checked at every
  start, as capture checks it, B-3738; `ap_coder/ops/offline.py:missing_models`). Never downloaded offline; a
  failure is said once and not retried until the bundle's `models/` folder changes (`models_attempt`). From the code
  alone each download is tried 3 times; a failure is said in plain words (the error in the log) and tried again at
  the next start, up to 3 starts a day (`models_due`). On any copy, OCR model files copied by hand into the data
  folder's `models/` (`fetch_models.copy_in_dir`: a network that blocks the model sites) are put in place first, each
  only if its SHA-256 is the pinned one (one that is not is named, to be copied again), nothing downloaded for them; a
  file copied there makes a failed try run again at the next start (`models_attempt`, D-432). A file that can't be
  read (held by another program, or still being copied in, on Windows) counts as missing and never stops the start;
  one in the data folder's `models/` is said and, offline, taken at the next start; with downloads allowed that same
  start downloads it, the closing line saying when a failed try runs again (B-3774).
  With downloads allowed, a model file in place but held by another program at a start counts as not there, so the launcher fetches it again (twice a start at
  most: from its site, then its mirror; on 3 starts a day at most) and goes on either way; a `.part` it cannot remove is
  left for the next try to overwrite, and never counts as the model (B-3759). Without the PP-OCRv5 models, scans are read
  by PP-OCRv4 alone (D-163); the readiness line is then a warning, and Settings → Reading and the doctor say the
  repair for this kind of install (`ap_coder/ops/offline.py:ppocrv5_repair`, D-430).
* **Table finder** (`ap_coder/ops/offline.py:table_finder_path`): RapidLayout's `yolov8n_layout_general6.onnx` is read in
  place from the bundle's `models/`, else `<data>/models/`, else `AP_TABLE_FINDER_MODEL`; SHA-256 checked; never
  copied or downloaded. Without it, line items are read as before.
* **Record and marker**: `paths.record_install` (this folder is current), `upgrade.write_marker`
  (`.ap_coder_install.json` in the code folder, not in a git checkout).
* **Desktop shortcut** (`scripts/launch.py:ensure_shortcut`): Windows, `AP Coder.lnk` to `APProcessor.bat` (written
  by PowerShell's `WScript.Shell`); Mac, `~/Desktop/AP Coder.command`, a two-line script that `exec`s the current
  install's `APProcessor.command` (only ever written over one of its own: `LAUNCHER_MARK`). Rewritten when the
  current install changes; one deleted or declined (`--installer --no-shortcut`) is not put back. Linux: none.
* **Self-check** (`scripts/launch.py:self_check` → `scripts/pilot_check.py`): on the first run, after packages were
  installed, after an update, with `--check`, or when older installs wait to be cleaned up and no self-check has run here yet. Reads the ten samples
  (no AI model, no Azure) and one as a scan with local OCR. A failure is said; AP Coder still starts; older installs
  are then kept.
* **Readiness summary** (`readiness`): Python, packages, OCR, data folder, LM Studio (`lm_studio_line`: asked for 1
  second, never started or installed), the page reader OvisOCR2 (`page_reader_line`), notes, shortcut, self-check.

## 8. The server

`scripts/launch.py:start_dashboard` starts `python -m ap_coder serve --port N --no-browser [options]` as a child:

* **Port**: `--port` when given, else the first from **8501** this computer can bind (`ap_coder/ops/offline.py:free_port`,
  which `python -m ap_coder serve` uses too: a bind test on the dashboard address, 50 tries, then one the system
  picks; on Windows without `SO_REUSEADDR`, which would let it take a port in use). The port is recorded in
  `.venv/ap_coder_launcher.json` so the next double-click finds it. `serve` on a port something already answers on
  says so and starts nothing (it never writes over a running server's file).
* **Address** (`ap_coder/ops/offline.py:dashboard_address`): `127.0.0.1`, unless `AP_DASHBOARD_ADDRESS` (or
  `--address`) says otherwise; listening beyond this computer prints a warning. On a laptop shared that way there
  are no passwords: a colleague gives their name once ("Who are you?", `ap_coder/web/identity.py`) and their changes
  are recorded under it, but only while the laptop's sign-in is off (D-243): with it on, its Admin signs in on the
  laptop itself (`ap_coder/web/identity.py` `Identity._laptop`, its database's `sign_in` setting), and other
  computers are refused. Logins with passwords and roles for a team are server mode's (below, and
  [SERVER.md](SERVER.md)).
* **Server** (`ap_coder/web/server.py:serve`): uvicorn in that process; a random token; the server file
  `<data>/.ap_coder_server.json` (`pid`, `port`, `folder`, `version`, `token`, `user`, `started`; mode 0600 on macOS/Linux),
  removed when it stops if it is still its own.
* **App** (`ap_coder/web/app.py:create_app`): `LocalOnly` middleware (`ap_coder/web/security.py`: a Host header
  that is not this computer is refused, against DNS rebinding; a POST must carry `X-AP-Coder: 1` and come from the
  same origin). `GET /healthz` (no secrets), `POST /shutdown` (loopback client and the token). At start-up
  (`lifespan`): `Store.auto_backup` (once a day, then at its set time: `app.DailyBackup`, D-218),
  the page reader's background thread, the Azure check's thread (does
  nothing while it is off) and the JD Edwards worker (`ap_coder/erp/jde_sync.py:Background`: every 5 minutes, the
  nightly sync when it is due, then the vouchers waiting in the queue, retried after 5, 15 and 60 minutes, then
  hourly; nothing while both are off). The finance hub feed runs on its schedule (`ap_coder/erp/hub/run.py:HubSchedule`:
  every 1, 4, 12 or 24 hours, or only by hand) from the pages served, like the daily backup: a dashboard nobody
  opens runs nothing, so a scheduled `python -m ap_coder hub export` covers that. What goes wrong in the daily backup,
  the JD Edwards worker, the finance hub feed, the review queue's re-check after a change of settings and each
  capture process's reading of the import queue while nobody watches is recorded in the problems log (section 9,
  `ap_coder/core/problems.py:went_wrong`), and cleared once the same work succeeds; the page reader's and the Azure
  check's threads record nothing there.
* **Static files** (D-161): the styles, scripts, fonts and logo are read once when `serve` starts
  (`ap_coder/web/core.py:read_static`) and answered from memory (`app.StaticFromMemory`). The pages link them at
  kept addresses (`core.static_url`: `/static/<build>/app.css`, the build a hash of the files' contents), which the
  browser keeps a year; an edit to any of them changes every address. A static file edited while `serve` runs is
  still answered as it was at the start: restart `serve` to see the edit.
* **Up?** The server checks its own `/healthz` directly, never through a proxy, and prints `AP Coder is running at
  http://127.0.0.1:N`. The launcher opens `http://127.0.0.1:N` (`scripts/launch.py:dashboard_url`, never
  `localhost`) when it sees that line or `/healthz` answers (`running.health`), once.
* **Browser** (`scripts/launch.py:open_browser`, `ap_coder/ops/offline.py:browser_wanted`): not with `BROWSER=none`, and
  not on a Linux computer with neither `DISPLAY` nor `WAYLAND_DISPLAY` (over SSH: Python would start a text browser
  in this window); then the address is said.
* **Stop**: close the window or press Ctrl+C (the launcher ends the child, killing it after 15 s); the launcher of a
  newer version uses `POST /shutdown`.
* **One at a time** (`take_lock`): `.ap_coder_launch.lock` in the code folder, an OS lock (`msvcrt.locking` on
  Windows, `flock` elsewhere), held by the start for as long as its dashboard runs and released by the OS if it
  crashes. A second double-click opens the running dashboard (`running_dashboard`), waits for one being set up (up
  to 30 minutes, `wait_for_other`), or stops an older one (`stop_older`). `--installer` refuses while AP Coder runs.

**Server mode** (a company server instead of a laptop, [SERVER.md](SERVER.md); `AP_SERVER_MODE=1`,
`python -m ap_coder serve --server`): the same app on every network card, with HTTPS (`--certfile`, `--keyfile`;
`ap_coder/web/server.py:tls_refusal` refuses to start without them unless `--insecure-http`, a first test only),
logins and five roles (`ap_coder/web/roles.py`), and no browser. It is not a Windows service: `python -m ap_coder
service install` registers a **scheduled task** that starts at boot under its own account and runs
`<data folder>\service\run.cmd`; that runs the service host (`ap_coder/ops/service.py:run_host`), which starts the
dashboard, starts it again when it stops, and writes what it says to `<data folder>\logs\service.log`. On a Mac it is
a **LaunchDaemon** (`ap_coder/ops/service_macos.py:daemon`, D-186): launchd runs the same host from the `current` link
beside the AP Coder folders, starts it again when it crashed or was killed, and leaves it stopped when it ended with 0
(SIGTERM or the `stopped` file). On Linux it is a **systemd unit** (`ap_coder/ops/service_linux.py:unit_text`, D-208):
systemd runs the same host from the same `current` link, and its `Restart=on-failure` starts it again or leaves it
stopped as launchd does. Updates are `python -m ap_coder server-update <bundle>` (`--back` to go back), not the
launcher.

  **Several processes on the server** (D-111; `serve --server --workers N`, which the service host passes from
  `server.json`'s `workers`, default `server.default_workers`: for the cores and the memory, D-153):
  `ap_coder/web/server.py:_serve_workers` first works out the reports' default views on a database that never had
  them, the port still closed (`server.prepare_reports`, `ap_coder/web/refresh.py:prepare`, D-204: no answer of any
  of `DEFAULTS`' names kept by any AP Coder and no Month-end billing facts, `refresh.served_before`; a restart or an
  update is served at once, its views worked out while it serves; in a process of its own,
  `server._prepare_reports`, started with "spawn", so the server's own keeps none of its memory; 200 s at most,
  `refresh.PREPARE_MOST`, looked at before each view, then 15 s more, `server.PREPARE_ENDS`, before that process is
  ended; one that fails or is ended is no reason not to serve; said in the window and `service.log`), then opens the
  port
  and runs uvicorn's own supervisor, which starts N web workers with "spawn" (Windows and Linux alike: each is a fresh
  Python, `worker_app` builds the app from `AP_SERVE_WORKER`, the port handed over, then the worker's memories before
  it serves: an invoice's and the queue's templates, the learning memory and its GL suggestions' index, the vendor
  list, the vendors' ERP IDs and on-hold numbers, the reading status, Learning's latest lessons, the queue's biggest
  vendors' lessons and invoices, each through the page's own function, 25 s at most, `server.warm_worker`, at every
  start, said in its `web-<n>.log`; the others serve meanwhile), and starts again a worker
  that stops. Beside them one **background process** (`serve --background-work`, `server.run_background`, started again
  when it stops, 5 s doubling to a minute) does what the laptop's dashboard does in its own process: the page
  reader and the AI reviewer, the Azure check, JD Edwards, the review queue checked again after a change of settings
  (`bulk.QueueRecheck`, D-155: in batches of 50 kept in one short write each, one process at a time by the
  `ephemeral` row `lease` "queue-recheck", let go of between two batches when AP Coder stops, and dropped at a
  laptop's start; the queue page shows the earlier checks meanwhile and says so), the long downloads (search to
  Excel and to CSV, the Activity CSV, the duplicates and accruals CSVs, the controls report (D-206):
  `web/pages/downloads.py`, D-169; the jobs in
  `report_jobs`, each its asker's, the files in `<data>/.cache/downloads/made/` for an hour), the reports' settled
  answers worked out again (`ap_coder/web/refresh.py:Refresher`, D-198: below), the daily
  backup and the finance hub's schedule (each minute instead of at each page), holding
  `<data>/.ap_coder_background.lock` (one per data folder). It stops when
  its input closes (the server stopping or ending). The workers share what they know through the database: jobs
  and their progress (`ephemeral` rows `job-running:<process>`, renewed each second), the queued imports' count, the
  hourly upload allowance, a temporary password on its way to its page (sealed with the key the workers hold in
  memory), the review screen's drafts (read afresh at each request), a restore under way (`<db>.restoring`: every
  worker answers everyone else 503 meanwhile, `web/maintenance.py`, D-188). Each
  worker writes `logs/access-<n>.log` and its own log, `logs/web-<n>.log` (`server.worker_log`, B-2065).
  `POST /shutdown` to any worker writes `<data>/.ap_coder_server.stop`: the
  server and every worker stop (25 s grace for requests under way, then ended). With `--workers 1` (and on a laptop
  always) everything runs in the one process, as before.

  **The import queue and the capture processes** (D-168, schema 26): an upload, the Process button's pick-up, a
  scheduled `watch`, `ap_coder process` and a Retry put their files in the import queue (`core/store/imports.py`:
  `import_batches`, `import_files`, `import_turns`), each file hashed once on its way in, and answer at once. Beside
  the background process, the server starts `server.capture_processes()` **capture processes** (`serve
  --capture-work`, `server.run_capture`; one per core but two, `AP_CAPTURE_PROCESSES`; started again as the
  background process is, stopped with it within 15 s, the file under way put back in line). Each takes a file at a
  time (BEGIN IMMEDIATE, a lease of 120 s on the database's clock renewed every 20 s; a file whose reader stopped
  twice is failed, with the reason, for Retry), a person's before a scheduled watch's and the people in turn
  (`import_turns`), and reads it with `intake.imports.Reader`; its OCR's threads are its share of the cores
  (`AP_OCR_THREADS`). No web worker reads an invoice. The Process page and `GET /process/status` show the queue's
  latest run (`process.import_status`). On a laptop (and `--workers 1`) the dashboard's own job "process" reads the
  queue, as it read its imports before, and takes up at its start what a restart left in line; `watch` reads what it
  put in line unless a capture process runs. An invoice arriving on the server asks the chat model for at most
  20 s, a chat slot included (`pipeline.ARRIVAL_SECONDS`, `AP_LLM_ARRIVAL_SECONDS`), and after two timeouts in a row
  not for 2 minutes (`pipeline.ArrivalBreaker`); the page reader's pass asks again. An invoice is stored only while its
  reader still holds its file (`IMPORT_CLAIM`, B-1762).

  **The page reader's and the AI reviewer's queues** (D-171; `core/store/page_queue.py`, `lessons.py`): taken a
  person's first ("Add it to OvisOCR2's queue", "Have it checked again"), then an invoice touchless processing waits
  on (`page_queue.TOUCHLESS_NEXT`, the reviewer's "held for touchless"), then the earliest due, then the oldest. A read
  or a review under way is renewed every minute by its reader (`page_worker.renewed`) and is in line again after 5
  minutes without (`READING_STALE_SECONDS`); one whose process is gone is put back at once. On the server each reader
  thread gives the AI reviewer a turn after each invoice it read (`BackgroundReader._round`); a laptop reviews once
  nothing is left to read, as before. The model's answers kept in `.cache/page_reader`, `model_reading` and
  `model_accounts` go after 30 days or past 512 MB each (`paths.prune_kept`).

  **What one worker runs at once** (D-153, server mode only): the app's lifespan caps anyio's thread pool at
  `app.worker_threads()` (4; `AP_WORKER_THREADS`, `server.json`'s `worker_threads`); the long routes of
  `web/core.py:HEAVY_ROUTES` (reports, exports, Report a problem, backups, LM Studio and JD Edwards buttons) run in a
  lane of their own (`core.run_heavy`: 2 at a time a worker, on threads beside the pool's, a 503 "busy" after 30 s in
  line). `server.Recycle` starts a worker afresh past its memory (`recycle_limits`) or requests: it stops taking
  connections, then uvicorn stops it gracefully (the requests under way given up to an hour, `RECYCLE_GRACE_SECONDS`)
  and its supervisor starts another (`_Supervisor` does not ask the ending one "alive?",
  `.ap_coder_worker_restart.pid`, for ten minutes at most, dropped once it has ended); one at a time
  (`.ap_coder_worker_restart.lock`, then until its replacement has built its memories and serves,
  `.ap_coder_worker_warming`, 85 s at most: B-2067), never while a job, a backup, waiting imports or the lane are busy. One that a
  request started after that look is waited for as the worker ends (its lifespan, `app.own_work_running`); a stop of
  the service still ends it at its deadline. The workers share one socket, and the first free one takes each new
  connection; a busy one (requests waiting for its threads or its lane) hands its connections back
  (`server.HandBack`, D-161): its answers say `Connection: close`, so the browser's next request goes to a free one.

  **What a worker keeps between requests** (D-159; on a laptop the one process the same way): answers whose work
  reads many rows and changes a few times a day, each kept by `Store.summary_memo` with a stamp read from the
  database before the work (the database's `summary_id`, a summary topic's generation, an event count, a count of
  changes the triggers keep in `settings` as `changes/<kind>`, and what was asked). A change by any process, or by
  plain SQL, moves the stamp, and the next request works the answer out again; nothing is kept from inside a write
  under way. The latest answer of each name is kept, 64 at most and within 88 MB (D-195). Kept so (sizes at
  100,000 invoices):
  * the vendor master's ERP IDs and its GST/HST numbers (`vendor_ids`, `master_by_tax_number`; `changes/vendors`,
    about 7 MB each), the vendors on hold (`held_vendors`; `changes/vendors`) and their approved numbers
    (`approved_numbers`; each one's own `changes/vendor/<key>`, D-174);
  * the review queue's facts (`Store.queue_facts`, what `bulk.queue_checks` reads of each invoice in review, from 50
    invoices asked; the findings in them decoded once for every invoice with the same, `bulk._FOUND`, D-165) and its
    lists' rows (`list_invoices` of review, parked, pending, which the invoice page's Previous and Next read in a
    view of the queue's own), kept by invoice and brought up to date from the summary's log of the queue's changes
    (`queue_changes`, `core/store/review_queue.py`, D-193): after a check, an approval or a park only the invoices
    changed are read again, and the lists' order (their ids alone) off an index in the same moment. In the queue's own
    order Previous and Next read its ids alone, off that index (D-179);
  * the vendors' payment terms the queue's rows are due by (`changes/vendors`, 2.7 MB), and the vendors whose
    regular invoice is late (the summary's `dates`, settled for 60 s after a change: the queue only shows them,
    D-164, D-165);
  * the counts by status (the summary's `status`): every page's rail and the queue's tabs take them up to 5 s
    behind a change (D-167); what decides with them (the queue is clear, the demo may load) counts exactly.

  Beside them, the GL suggestions (`ai/suggest.py`): the whole learning memory's index, built once per change of the
  lessons; for a vendor whose lessons go past the memory's cap, that index extended by them (`_with_past`), for 32
  vendors a process (`memory.PAST_KEPT`, `PAST_BYTES_KEPT`). It reads those older lessons by line
  (`memory.PastLines`, `Store._past_lines`): kept in each process for up to 4,096 vendors and about 64 MB
  (`PAST_LINES_KEPT`, `PAST_LINES_BYTES`), and in the database for every process (`past_lines`, JSON with the stamp
  they were worked out under), so a check of the review screen never reads them row by row (D-178). The rows
  themselves are read only when an invoice's reading asks for them (its examples, its history check, its tax codes),
  for 32 vendors and 60,000 of their lessons a process (`PAST_ROWS_KEPT`). An approval moves the memory's last
  lesson: the lines and the rows are carried forward, only the lessons the memory let go read (D-173); anything else
  reads them again, once for every process. And each memory's answers for 1,024 lines (`_Memory.said`, with the
  reference data they came from).

  Kept for the reports and long pages (D-162), with what each held at 100,000 invoices: every vendor's supplier
  learning record (Supplier learning, Settings → Automation; `changes/suppliers`), about 28 MB a worker, and the
  drawn vendors' field figures (0.1 MB); the readers' scorecard (`changes/readers`, a few KB); month-end's received,
  not invoiced PO lines for the period asked (`changes/purchase_orders` and the summary's generation, 0.2 MB); the
  duplicate audit's pairs, which its page and CSV share (`changes/register` and the generation, 1.7 MB); Spend's
  figures and currencies for the period, currency, categories and rates asked (the generation, 0.6 MB); each
  vendor's lesson counts (`changes/lessons`, 0.9 MB); the Lessons tab's rows (`changes/situations`, 1.1 MB);
  Activity's approvals (the generation, 148 bytes at 300,000 invoices) and the counts its controls tiles show (the
  generation and the events' count and newest id; 725 bytes whatever the period, where the whole report is 0.5 MB
  for 9 days and 18 MB for a year: D-206, B-2073). Any
  invoice written moves the summary's generation, so month-end, the audit and Spend are worked out again after each
  write (Spend and month-end's page, which only show them, at most every 30 s: D-166). Month-end, the audit, Spend,
  the recurring vendors and Insights are worked out once for every process (below).

  **Worked out once for every process** (D-169, D-175): the duplicate audit's pairs, Exports' JD Edwards check of
  the invoices ready to export (the generation, `changes/register`, `changes/vendors`, its settings, the day and the
  tax-rate file's stamp; 0.7 MB for the 1,122 ready at 300,000 invoices: D-206, B-2074), month-end's received, not
  invoiced lines (and each received PO's accruals, by the digest of what they come from, and what it reads of each
  invoice billing them, a row a vendor brought up to date from the vendors' change log: after a change only the
  invoices changed since are decoded again, D-177) and its invoices not in the ERP yet, Spend's figures and
  currencies, the recurring vendors (the queue's late pill, Vendors, Month-end), the Insights page's figures, what the
  Sales tax page shows (30 s) and the Learning page's coding accuracy figures and corrections (60 s, D-179) are kept
  by `Store.shared_answer` (`core/store/reports.py`) in the database's `report_answers` as JSON, with the stamp they
  were worked out under, read before the work as `summary_memo`'s; a
  process with none of them kept takes them from there while the stamp holds (0.01 s for the audit and 0.8 s for
  month-end's page in a second worker, at 100,000 invoices, instead of 6-7 s and 5-6 s in each one; Spend's 3 ms
  instead of 0.47 s at 20,000). Those a page only shows settle as before (D-164), by when their work began in
  whichever process did it, and for ten times as long as that work lasted when longer, 15 minutes at most
  (`ap_coder/core/store/reports.py:settle_for`, D-197: Spend's 20 s at 300,000 invoices settle for 200 s; the Vendors
  page's workload and totals settle by their own work alone, exact on a laptop). One process works an answer out while the others wait for it, and take it even when
  something changed meanwhile (it was worked out after they asked, B-1802); of those a page only shows, the others
  take the answer before meanwhile instead (this database's latest, D-179). One an older AP Coder wrote, over 16 MB,
  or worked out in a write under way is not kept for the others. On the company server a settled answer is never
  worked out again by a web worker that has one to show (D-198): once it no longer holds, the request takes the one
  kept (this database's, its format, up to `STALE_MOST`, 30 minutes, old) and leaves a want in `answer_wants`
  (`ap_coder/core/store/reports.py:ReportsMixin._meanwhile`); the background process's refresher (its `ephemeral`
  lease "answers/refresher", which the askers count on) works the wants out one at a time, oldest first, through
  `ap_coder/web/refresh.py:ANSWERS` (each answer's own caller, so its format, stamp and settle), and at its start
  those asked in the last day, then each page's default view, as the page itself picks it, Month-end's first
  (`refresh.py:DEFAULTS`, D-200; on a database that never had them, worked out before the server answered, D-204);
  from then on it keeps those and the latest question asked of each answer in the
  last day warm (`refresh.py:_Warm`: asked again once its answer is 15 minutes old, a cheap take while it holds), so
  the first person to open a report, in the morning too, takes a kept answer; a database restored while it runs gets
  its own start. A request with nothing to show (the first ask, another format after an update) works it out, or
  waits for the refresher's work under way, as before; so does one past the cap or with the refresher down. A page's
  GET waits for another thread's or process's work (the warm-up, another web worker, the refresher down or not) 2 s
  at most (`ap_coder/core/store/reports.py:ANSWER_BRIEF`, D-201), then answers at once
  (`ap_coder/web/app.py:being_worked_out`, marked `X-AP-Coder-Working`) with a page saying the report is being worked
  out, which asks again by itself every 5 s (a script's ask: 503 with Retry-After; the queue opens without its late
  pill; a vendor's details and the imports wait as before: `ap_coder/core/store/reports.py:as_anywhere`). A laptop
  works each out in the request, as before.

  **The invoices folder listed once for every process** (D-176): Add invoices on the server shows the folder's
  latest listing, kept in `folder_listings` (`core/store/folder.py`): a pick-up's (the Process button, a scheduled
  watch), or one a thread of whichever worker found it due made (`process.list_for_all`, the lease
  `folder-listing:<place>`: once the folder changed and the listing is 20 s old, or 45 s old whatever changed). Each
  view leaves out at once the files put in line or read since; a file saved in the folder shows within a minute. On a
  laptop each view lists the folder as before.

  The review screen's (D-160): its vendor list (`ap_coder/web/pages/invoice_lookups.py:vendor_list`, `summary_memo` on
  `changes/vendors`: its JSON, gzipped, version and index, about 21 MB for 19,000 vendors), which the screen fetches
  from `GET /review/vendors.json?v=<version>` (a laptop's browser keeps it; the server's answers behind the login are
  `no-store`, B-1070); and each vendor's invoices (`ap_coder/core/store/vendors.py:_keep_vendor_rows`, a cache of its
  own: the vendors asked most recently, at most 50,000 rows and 4,096 vendors, within 64 MB, one vendor up to half the
  rows, a bigger one read once a page; kept on the database's `summary_id`, and brought up to date from the vendors'
  change log the triggers keep, `vendor_changes`: only the invoices changed since are read again, D-174; the check
  reads them read-only, not a copy); and each PO of 1,000 invoices or more, its invoices with what their lines bill on
  its lines, for the match an open and a check make and the PO page (`ap_coder/coding/po.py:po_billing`, within 24 MB:
  which invoices quote it read off its index at each ask, the rest brought up to date from the same log, so only the
  invoices changed since are read and matched again; a smaller PO is read at each ask and the matches of its
  invoices' lines kept, within 6 MB, D-202). The page pictures are not kept in a server worker's memory: they are drawn once
  into the data folder's `.cache/pages/` (`ap_coder/web/document.py:_kept_png`), shared by all the workers.

  **Each cache within its bytes** (D-195): every cache a process keeps between requests is listed in
  `ap_coder/core/caches.py:CACHES` with the bytes it holds at most, a web worker's within `WORKER_CACHES_MOST`
  (1,050 MB, 0.7 of `WORKER_MB`'s 1,500 MB, with room for the requests under way); those whose entries grow with the
  database are a `Bounded` (each entry sized as it is kept, `size_of`; the ones used longest ago go first), and
  `tests/meta/test_caches.py` finds a new one not listed. On Linux the server's processes keep two malloc arenas
  (`ap_coder/web/server.py:fewer_malloc_arenas`: `mallopt`, and `MALLOC_ARENA_MAX` for the processes it starts;
  one IT set is left): by default each thread could make its own and keep what a request's peak freed there.
  Windows and macOS have their own allocators, and nothing is set there.

## 9. The data folder and everything AP Coder writes

Default data folder `~/APCoder` (`C:\Users\<you>\APCoder`); `AP_PRIVATE_DIR` overrides it, the record
(`data_dir`) chooses it otherwise (`ap_coder/core/paths.py:private_dir`). Keep it out of OneDrive (`doctor` warns: sync
can corrupt an open SQLite database).

| Where | What | Written by |
| --- | --- | --- |
| **Code folder** `.venv/` | AP Coder's own Python and packages; the OCR models inside RapidOCR's package | `launch.ensure_venv`, pip, `fetch_models` |
| `.venv/ap_coder_launcher.json` | the launcher's state (above) | `launch.save_state` |
| `.ap_coder_launch.lock` | the one-start-at-a-time lock (empty) | `launch.take_lock` |
| `.ap_coder_install.json` | marker: a folder the launcher set up (version, build), so a later version may remove it | `upgrade.write_marker` |
| `ap_coder.egg-info/`, `__pycache__/` | pip's editable install, Python's caches | pip, Python |
| (deleted) | files an older version left (`prune_stale`); `private/` and `.env` (moved to the data folder) | `upgrade` |
| **Data folder** `ap_coder.db` (`-wal`, `-shm`) | the database (`AP_DB_PATH` overrides) | `Store` |
| `invoices/`, `invoices/deleted/`, `invoices/from-<folder>/` | invoice files; deleted ones; files copied out of an older folder | dashboard, `upgrade.repoint_files` |
| `backups/ap_coder-YYYYMMDD-HHMMSS.db` | daily backup at its set time (Settings → Data & backups; at the next start when AP Coder was not running then), newest 14 kept (on the server also one a week for 8 weeks and one a month for 12: `backup_files.kept_dailies`, D-187); `-manual`; `-before-update-<version>`; `-before-update-from-schema-<n>`; `-before-update-file-paths` | `Store.auto_backup`, `backup_now`, `_before_migrating`, `upgrade._backed_up` |
| `backups/ap_coder-<stamp>.files.json` | each backup's list of files: each one's place in the data folder, size, time and SHA-256, and the database's size and SHA-256 | `backup_files.snapshot` |
| `backups/files/<2>/<sha256>` | the files of every backup, each content kept once, named by its SHA-256; one no backup kept lists is removed | `backup_files.snapshot`, `backup_files.prune` |
| `backups/set-aside-<stamp>/` | the files a restore found that were not there at that backup (moved here, never deleted) | `backup_files.restore_files` |
| `backups/.lock` | one backup, restore or update's put-back at a time (the operating system's lock) | `backup_files.exclusive` |
| `backups/from-<folder>-<date>/` | an older install's data when the data folder had its own | `upgrade.adopt_legacy` |
| `.env` | settings (Azure for developers, LM Studio address, reviewer…) | installer, Settings page, `adopt_legacy`, `envfile.retire` |
| `.ap_coder_server.json` | the running server: pid, port, folder, version, token, user (the computer account) | `web/server.write_server_file` |
| `.ap_coder_worker-<pid>.json` | a running `watch` or `read-pages`: pid, command, folder, version, build | `ops/cli.running_note` |
| `.ap_coder_pickup.lock` | one pick-up of new invoices at a time: a `watch` check, a dashboard import or `ap_coder process` (the operating system's lock) | `mailbox.pickup_lock` |
| `.ap_coder_share_stop` | mark (empty): `share --stop` asked the shared laptop's server to stop, so its window does not record it in the problems log as stopped by itself; taken away by that window once its server ends (only a mark newer than that server's start counts) | `ops/share.stop` (made), `share.serve` (`_stop_asked`: read and taken away) |
| `.cache/extraction/`, `.cache/page_reader/` | text read from each file, OvisOCR2's readings (by SHA-256) | capture, `page_reader` |
| `.cache/ocr/` | each scanned page's OCR, per engine, and each file's tables (by what was asked: the file's SHA-256, the page, how it is drawn, the engine and its models, the libraries' versions, D-170): a page is drawn and OCR'd once however often its invoice is read, by any process; at most 512 MB, the oldest removed first | `capture/layout.ocr_cache` (the pipeline) |
| `output/`, `share_report.md`, `share_report_key.csv`, `labels.xlsx` | command-line outputs | `ap_coder/ops/cli.py` |
| `backup-<date>/` | the data set aside by `install --fresh-start` | `install.fresh_start` |
| `models/` (optional) | the table finder model, if IT puts it there | IT |
| **`~/.ap_coder/settings.json`** | the record of installs and the data folder (section 6), and your name (per user) | `paths.write_user_settings` |
| **`~/.ap_coder/README.txt`** | what the folder is and not to delete it, written once; the folder is then hidden on Windows (section 6): type `%USERPROFILE%\.ap_coder` in File Explorer's address bar to open it | `paths.label_notes_folder` |
| **`~/.ap_coder/logs/launch.log`** | everything each start said, pip's lines and the dashboard's output; `launch.previous.log` past 1 MB | `launch.log` |
| **Desktop** `AP Coder.lnk` / `AP Coder.command` | the shortcut (Windows / Mac) | `launch.ensure_shortcut` |
| **Second backup folder** (Settings → Data & backups) | copies of the daily backups, kept by the same rule | `Store.copy_backup` |
| Next to an older install | `<folder>.removing-<date>` while it is deleted | `upgrade.remove_folder` |
| **Server mode only:** `server.json` | the server's settings (port, address, certificate, host names, proxy) | `service install`, `server-update` |
| `tls/` | the HTTPS certificate and its key, where IT puts them ([SERVER.md](SERVER.md)) | IT |
| `.cache/pages/<2>/` | the review screen's page pictures, drawn once for all the web workers: named by the file's SHA-256, the page, the scale, the dpi, the size cap and the drawing's version; at most 1 GB, the oldest written removed first; none written while the disk has less than the backups' reserve free (D-160) | `web/document.py` `_kept_png` |
| `service/run.cmd` (and the task's XML, `host.json`, `host.lock`, `stopped`) | what the scheduled task runs | `service install`, `server-update` |
| `service/update.json`, `update.lock`, `update-check/` | while `server-update` runs: the step it is at (acted on at the next start or update if it was cut short), its lock, the copy of the database it updates first (D-188) | `server-update` (`ops/update_recovery.py`) |
| `logs/service.log` | what the server said (rotating) | the service host |
| `finance_hub/` | the finance hub feed's own record of what was sent (`state.db`) | `hub export`, the schedule |

**Backups**: one a day when the dashboard starts (`Store.auto_backup`, 20 hours apart, 14 kept), each a whole state
(D-143): the database as one self-contained SQLite file (`journal_mode=DELETE`), its file list
`ap_coder-<stamp>.files.json`, and the files once per content in `backups/files/`; one before every schema
migration and before an update repoints file paths; manual ones from Settings; optionally copied to a second folder
(the same layout, so it restores on its own). Restore from Settings → Data & backups (or `python -m ap_coder backup
restore`): the files added since that backup are moved to `backups/set-aside-<stamp>/`.

**Problems** (the problems log): what went wrong while AP Coder worked with nobody watching is kept in the database's
`problems` table (`ap_coder/core/store/problems.py:ProblemsMixin`), one row a kind (`ap_coder/core/problems.py:KINDS`):
when it began, when it last failed, how many times, and one number (files, emails or vouchers; an exit code). It has no
column for text: every word a person reads of it is a fixed sentence of its kind. The background work records into it
from its own `except`, after its own handling (`ap_coder/core/problems.py:went_wrong`: at once the first time, then at
most once a minute a kind; never raising, logging at DEBUG at most, on a connection of its own that asks SQLite to wait
200 ms for another writer: about 0.2 s, longer on Windows, never a Store's 30 s), and clears it once the same work
succeeds (`ap_coder/core/problems.py:works_again`). Each kind,
where it is recorded and cleared: the daily backup (`ap_coder/web/app.py:DailyBackup`; any backup made clears it, by
hand too: `ap_coder/core/store/backups.py:_backup_now`); the nightly JD Edwards sync (`ap_coder/erp/jde_sync.py:tick`,
`ap_coder/erp/jde_sync.py:sync`, Sync now too), the vouchers the queue could not send (`ap_coder/erp/jde_sync.py:tick`)
and the JD Edwards worker that stopped (`ap_coder/erp/jde_sync.py:Background`); the finance hub feed
(`ap_coder/erp/hub/run.py:_record`, `ap_coder/erp/hub/run.py:HubSchedule`); the review queue's re-check
(`ap_coder/coding/bulk.py:QueueRecheck`); the import queue's reading, by the laptop's import job
(`ap_coder/web/pages/process.py:_read_here`, cleared a while after with `ap_coder/web/pages/process.py:_clear_later`)
and by each capture process (`ap_coder/web/server.py:_capture_loop`); a `watch` check's files and saved emails it could
not open and a check that stopped (`ap_coder/ops/cli.py:_new_reads`, `ap_coder/ops/cli.py:_check`,
`ap_coder/ops/cli.py:_watch`); and the shared laptop's server that stopped by itself (`ap_coder/ops/share.py:serve`).
What a person is shown of it is `ap_coder/core/problems.py:shown`, read by the Problems card, the doctor and `/readyz`
through `ap_coder/ops/health.py:problems_shown` and `ap_coder/ops/health.py:problems_summary`, which first load the
modules that say when a kind still applies (`ap_coder/ops/health.py:CONDITIONS`: JD Edwards' API steps, the finance
hub's schedule). No backup holds its rows and no restore brings them back
(`ap_coder/core/store/ephemeral.py:without_waiting`). It came within schema 32 (no new version): an older AP Coder opens
the database and leaves the table be, so an entry left open stays until this build runs that work again.

**Logs**: on a server, `<data folder>\logs\service.log`. On a laptop, `~/.ap_coder/logs/launch.log` holds every
start (a header line with the time, options, Python and folder;
then what the window showed, pip's lines and the dashboard's own output and warnings). A step that fails names it;
an unexpected error is one line in the window and its traceback in the log. It holds file paths and the dashboard's
messages, so it stays on the computer like the data. The dashboard's Activity page is the audit trail.

## 10. The network: every place and its gate

| # | Where (file:function) | What it contacts | Gate |
| --- | --- | --- | --- |
| 1 | `scripts/launch.py:pip_install` / `pip_source` | pip: the `wheelhouse/` folder (`--no-index`) | PyPI from the code alone (no bundle: `scripts/launch.py:setup_online`) or with `AP_ALLOW_INTERNET=1`; never with `AP_ALLOW_INTERNET=0`; the Azure extra never from PyPI |
| 2 | `APProcessor.bat:installpython` | winget (Python 3.12 from the internet) | from the code alone or with `AP_ALLOW_INTERNET=1`, never with `AP_ALLOW_INTERNET=0`; when no Python is found, and asked |
| 3 | `scripts/fetch_models.py:download` | www.modelscope.cn (OCR, table finder models); a model it fails to give (or far too slowly: over 3 minutes at its rate after 30 s), from its mirror: huggingface.co for an OCR model, github.com for the table finder (its author's own release; D-205, B-2077), kept only with its pinned SHA-256 | raises without `AP_ALLOW_INTERNET=1`; the launcher sets it for this step only from the code alone (`scripts/launch.py:ensure_models`, `setup_downloads`), never with `AP_ALLOW_INTERNET=0` |
| 4 | `scripts/install.py:update_code` | `git fetch` / `git pull` of a checkout | only with `AP_ALLOW_INTERNET=1` |
| 5 | `scripts/build_offline_bundle.py` | PyPI, modelscope, huggingface.co (the OCR models' mirror, D-205), github.com (the table finder's mirror, B-2077) | IT's online computer; sets the opt-in for itself |
| 6 | `scripts/running.py:health`, `ask_to_stop`, `legacy_dashboard` | `127.0.0.1:<port>` only | never through a proxy (`ProxyHandler({})`) |
| 7 | `ap_coder/web/server.py:_announce_when_up` | its own `/healthz` | direct, never through a proxy |
| 8 | `ap_coder/ai/local_llm.py:check_server`, `build_local_client`, `probe`; `ap_coder/ai/page_reader.py:_post_json`, `_client` | LM Studio / Ollama at `AP_LLM_BASE_URL` / `AP_PAGE_READER_BASE_URL` (default `127.0.0.1:1234`), and their backups `AP_LLM_BACKUP_URL` / `AP_PAGE_READER_BACKUP_URL` (D-180) | this computer or the office network (private address, bare or `.local`/`.lan` name) only; an internet address only with `AP_ALLOW_INTERNET=1` (`refused_address`); no proxy for a local one |
| 9 | `ap_coder/ai/extraction.py:DocumentExtractor` | Azure Document Intelligence as the reader | only with `AP_ALLOW_INTERNET=1` and an endpoint |
| 10 | `ap_coder/ai/inference.py:build_openai_client` | Azure OpenAI for coding | `local_llm.resolve_provider`: only with `AP_ALLOW_INTERNET=1` and an endpoint |
| 11 | `ap_coder/ops/doctor.py` (`--online`) | Azure OpenAI and the SDK's Document Intelligence; the switched-on Azure Document Intelligence's model description (`ap_coder/ops/doctor.py:azure_checks`, no invoice) | Azure OpenAI and the SDK only with `AP_ALLOW_INTERNET=1`; the model description only once an Admin switched Azure Document Intelligence on |
| 12 | `ap_coder/ai/di_http.py:DiClient` (used by `ap_coder/ai/azure_check.py:check_one` and `connection_test`) | the one Azure Document Intelligence endpoint in the `.env`: analyze, poll, delete, at API 2024-11-30 (every address checked by `endpoint_host` before a socket opens; no redirect, no proxy) | **an Admin's switch** in Settings → Reading (off by default), with its endpoint and key; not `AP_ALLOW_INTERNET` (by design, D-245); no Azure package needed |
| 13 | `ap_coder/web/security.py:host_allowed` | `socket.getfqdn()` (a DNS lookup of this computer's name) | only when listening on every network (`AP_DASHBOARD_ADDRESS=0.0.0.0`) and a request names a host |
| 14 | the dashboard itself | listens on `127.0.0.1:8501` | `AP_DASHBOARD_ADDRESS` opens it to the office network (inbound; a warning is printed) |
| 15 | RapidOCR's own model downloader | (would fetch models on first use) | never runs: the engine is given the model paths (`offline.ppocrv5_engine_params`) and used only when they are intact (`ppocrv5_ready`) |
| 16 | fonts, icons, scripts of the pages | — | served from the package (`/fonts`, `/static`); no CDN |
| 17 | `Store.copy_backup` | the second backup folder (may be a network share) | only when AP sets one in Settings |
| 18 | `ap_coder/erp/hub/run.py:export` | the finance hub feed: a shared folder, or OneLake (`ap_coder/erp/hub/onelake.py:push_allowed`) | off until an Admin turns it on (Settings → Finance hub); OneLake only with `AP_ALLOW_INTERNET=1` |
| 19 | `ap_coder/erp/jde_ais.py:internal_address` | the company's JD Edwards AIS Server, its saved address only | off until an Admin sets it up (Settings → JD Edwards E1); a named internal system (D-104): an address on the internet is refused unless `AP_ALLOW_INTERNET=1` |
| 20 | server mode (`ap_coder/web/server.py:serve`) | listens on every network card, over HTTPS (inbound) | only on a server set up for it (`AP_SERVER_MODE=1`, [SERVER.md](SERVER.md)) |
| 21 | `scripts/releases.py:newest`, `take` (from `scripts/launch.py:offer_update`) | api.github.com: one GET of the repository's releases (no identifier sent); once the person says yes, the release's ZIP and SHA256SUMS from github.com and the hosts it redirects to (objects / release-assets.githubusercontent.com), every redirect checked | only the launcher of the code alone, GitHub's ZIP or a checkout (`plain_download`: never the offline bundle, never with `AP_ALLOW_INTERNET=0`), not with `--no-update`, `AP_UPDATE_CHECK=0`, `--no-start`, server mode or a demo; 5 seconds at most; the download only after a yes to *Update now? Your invoices and settings are kept (a backup is made first). [Y/n]*, or started with `--yes`, which takes it without asking (`--no-update` leaves it; D-247) |
| 22 | `scripts/launch.py:index_problem` (from `unreachable_index`) | pypi.org: a HEAD of `https://pypi.org/simple/pip/` (no identifier sent) by each phase about to install from PyPI, so twice on a first setup (before `.venv` is made, then before pip runs), through this computer's proxy when it has one, so a network that blocks it is said before anything is installed (D-231, B-2376) | only when pip is about to install from PyPI: a first setup (or `.venv` made again, or a package missing, or the folder moved or renamed, to be registered in `.venv` again: at each start until it is, B-2381) of the code alone, GitHub's ZIP or a checkout, or with `AP_ALLOW_INTERNET=1` (`scripts/launch.py:setup_online`; then an offline bundle whose wheelhouse doesn't fit this computer, only before `.venv` is made: its second phase installs from PyPI without asking); never from the offline bundle otherwise, never with `AP_ALLOW_INTERNET=0`; 10 seconds at most; asked before the first-setup notice says what is downloaded (`scripts/launch.py:say_downloads`) |

Tests: `tests/offline/test_offline*.py`, `tests/offline/test_network_gates.py`, and a web test that fails if a page connects out.

## 11. Per-OS notes and troubleshooting

**Windows.** Any folder name works (spaces, `( )`, `&`, accents): every path in the .bat files is quoted, and they
are ASCII with CRLF (`.gitattributes: *.bat -text` keeps them so in a ZIP). A UNC share works through `pushd`.
`scripts\terminal.bat` gives a prompt where `python` is .venv's. Closing the window ends AP Coder (the server file may stay;
the next start ignores a server file whose port does not answer). PowerShell is used for the desktop folder, the
shortcut and finding an old dashboard's process; where it is blocked, the shortcut is "tried again next time" and an
old dashboard must be closed by hand.

**macOS.** The first time: right-click → *Open* (Gatekeeper; the bundle ZIP keeps the executable bit:
`build_offline_bundle` writes mode 755 for `.command`). Python from python.org or Homebrew; Apple's
`/usr/bin/python3` only with the developer tools. The desktop launcher is a `.command` script, not an alias.

**Linux.** Run `./APProcessor.command` from a terminal; file managers do not run `.command`
files. No desktop shortcut. Debian/Ubuntu need `python3.X-venv`. Without a desktop (SSH), no browser is opened: the
address is printed; forward the port (`ssh -L 8501:127.0.0.1:8501`) to use it from another computer.

| What you see | What it means / what to do |
| --- | --- |
| *Python 3.10 is installed, but AP Coder needs Python 3.11 or newer* | IT installs Python 3.12 next to it; double-click again. |
| *This package folder (wheelhouse) was built for …* | The bundle is for another OS or Python: use the right bundle, or install the Python it names. |
| *There are several package folders here, none named wheelhouse* | Keep the newest bundle's, rename it `wheelhouse`, delete the others. |
| *Installing the packages stopped: the disk is full* | Free about 1.5 GB (an older install's `.venv` can go). |
| *Could not create the .venv folder* (Linux) | `sudo apt install python3.X-venv`. |
| *Your database … was made by a newer AP Coder* | An older folder was started: use the newest (its folder is named). |
| *An older AP Coder is still running (port N)* | Close the old window; start again. |
| *AP Coder stopped on an unexpected error* | Start again; if it repeats, send `~/.ap_coder/logs/launch.log`. |
| The browser did not open | Open the address the window shows (`http://127.0.0.1:8501`); `BROWSER=none` or no desktop skips it. |

## 12. Compared with CloseDesk

CloseDesk (the sibling app, in its own `outlook-email` folder) starts with two short scripts, `CloseDesk.bat`
(52 lines) and `CloseDesk.command` (37 lines), which make `.venv`, `pip install -e ".[ocr]"` online, check
`scripts/check_deps.py`, and run `python -m controller_inbox run` (read the drop folder, write the digest, then
uvicorn on port 8765 in the same process).

| Step | CloseDesk | AP Coder | Verdict |
| --- | --- | --- | --- |
| Launcher logic | in the .bat / .command | thin .bat / .command, steps in `scripts/launch.py` | **Keep**: one tested implementation for three OSes |
| Python on Windows | `where py` → `py -3`, else `python`; version not checked | version-checked list, 3.12 first, Store alias and py install manager safe, "too old" said | **Keep** |
| Python on Mac/Linux | `python3 \|\| python` | ranked versions, Homebrew and python.org folders, Apple stub never run | **Keep** |
| Folder | `cd /d "%~dp0"` | `pushd "%~dp0"` (network shares) | **Keep** |
| .venv | made once if missing, never repaired | reused; remade when broken or for a Python the bundle lacks | **Keep** |
| Packages | online pip (also upgrades pip) | offline wheelhouse `--no-index`; fit checked first; only what is missing | **Keep** (offline is the requirement) |
| Update check each start | `scripts/check_deps.py` | the same idea, extended (extras, editable from this folder, registration) | **Same** |
| Optional add-ons | Camelot install tried on every start | OCR / Azure tried once per version | **Keep** |
| Data | `./data`, `./inbox`, `.env` in the code folder | one data folder outside the code, recorded | **Keep** |
| Updating | download the ZIP again, copy `data` and `inbox` by hand | unzip anywhere; takeover, data move, cleanup | **Keep** |
| Second double-click | uvicorn fails: port in use | lock; the running dashboard is opened | **Keep** |
| Older version running | — | stopped through `/shutdown` + token, or its process | **Keep** |
| Port | fixed 8765 (env setting) | 8501 or the next free one, recorded | **Keep** |
| Browser | opened after a fixed 1.5 s timer (may be before the server is up) | opened when the server says it is up | **Keep** |
| Host / origin guard, non-loopback warning | `LocalHostOnly`, warning | `LocalOnly` (modelled on it), warning | **Same** |
| Line endings | `.gitattributes: *.bat text eol=crlf` | `*.bat -text` (stored CRLF) | **Keep**, now with a test |
| Run log | a log per run (`data/overnight/<date>.md`, `scheduler.log`) | console only | **Adopted**: `~/.ap_coder/logs/launch.log` |
| Errors | "The message above says why", pause | one line + "What to do" + pause; a raw traceback for an unexpected error | **Adopted** the log: one plain line, traceback in the log |
| Unattended run | `scripts/overnight.bat` / `.sh` for Task Scheduler / cron | `python -m ap_coder watch` started by hand | **Recommend** (below) |
| Model server address | any URL, hosted gateways included | this computer or office network; internet only with the opt-in | **Keep** (offline build; enforced in this pass) |
| Desktop shortcut | none | Windows `.lnk`, Mac `.command` | **Keep** |
| Self-check, backups | none | `pilot_check.py`; daily DB backups | **Keep** |
| CI | pytest on three OSes | pytest, plus real launcher runs (offline bundle, update over 0.1) | **Keep** |

**Adopted in this pass** (each with a test that failed first): the launcher's log file and the plain report of an
unexpected error (`tests/launcher/test_launch_log.py`).

**Recommended, not done** (bigger than a small safe change):

* A scheduled, unattended reading run like CloseDesk's `overnight.bat`/`.sh` (a wrapper for Task Scheduler / cron
  around `watch --once`, logging to the data folder). It needs a lock shared with the dashboard's own reading so two
  never process the same invoice.
* A Linux `.desktop` launcher, and finding Python from pyenv / conda locations on macOS.
* `scripts/running.py` checks `127.0.0.1` only: a dashboard bound to one specific LAN address
  (`AP_DASHBOARD_ADDRESS=192.168.1.20`) is not found by a second double-click, which then waits for it. Use
  `0.0.0.0` to open it to the network.
* The page reader's cache follows `private_dir()` while the dashboard's follows the database's folder: with
  `AP_DB_PATH` elsewhere they split. One rule for both.

## 13. Bugs and inconsistencies found while mapping

Fixed, each with a test that failed first:

| Bug | Fix | Test |
| --- | --- | --- |
| `APProcessor.bat` echoed its own folder unquoted when `pushd` failed: in a folder named `R&D` cmd ran the rest as a command | quoted | `tests/launcher/test_launcher_scripts.py` |
| The server's own "is it up?" request went through the office proxy (`HTTP_PROXY`, Windows' setting): behind one, `python -m ap_coder serve` never printed its address nor opened the browser | direct opener | `tests/offline/test_network_gates.py` |
| `AP_LLM_BASE_URL` / `AP_PAGE_READER_BASE_URL` naming an internet host was contacted without `AP_ALLOW_INTERNET` (invoice text could leave the computer) | `local_llm.refused_address` gates all three ways out | `tests/offline/test_network_gates.py` |
| Linux without a desktop: `webbrowser` ran a text browser inside the AP Coder window and the launcher waited in it | `offline.browser_wanted` | `tests/launcher/test_browser_open.py` |
| Debian/Ubuntu Python without `python3.X-venv`: the hint said to reinstall Python from python.org | names the package | `tests/launcher/test_launch.py` |
| An unexpected exception printed a raw traceback under "The message above says what to do" | one plain line, traceback in the log | `tests/launcher/test_launch_log.py` |
| `terminal.bat` had no `setlocal`: run from an open prompt, it left `.venv` on that prompt's `PATH` (twice when run twice) | `setlocal` | `tests/launcher/test_launcher_scripts.py` |

Checked and found right: `APProcessor.command` uses only bash 3.2 forms; every .bat path is quoted otherwise, the
.bat files are ASCII and CRLF and never `cd` without `/d`; the Store alias and the py install manager never install
anything; the bundle keeps the launchers executable.

Documentation that did not match the code (corrected): `README.md` said the dashboard only ever listens on
`127.0.0.1` (`AP_DASHBOARD_ADDRESS` can open it) and that `AP_LLM_BASE_URL` takes any address;
`scripts/build_offline_bundle.py` said stale files are pruned under five folders (also `samples/`, and retired
top-level files) and that `models/` holds the OCR models only (also the table finder).
