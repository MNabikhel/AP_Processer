# AP Coder: instructions for coding agents

For GitHub Copilot (its coding agent, and agent mode in VS Code) first, and for any other coding agent working here.
Short on purpose, and not a copy of `CLAUDE.md`: a copy would drift from it.

## Read first

1. **`CLAUDE.md`, before any change.** It is the map of the code ("Where things live") and the rules, for every agent,
   not only Claude; tests keep its map true (`tests/meta/test_claude_map.py`). Then the map of the package you work
   in: the docstring at the top of its `__init__.py`.
2. **`docs/HANDOFF.md`**: what AP Coder is, the connection points to the company's systems, the order of work. Its
   section *Moving into your company's repository* says where the work starts.
3. **The decisions** before changing something that looks odd: most odd things have a reason there
   (`docs/decisions.md`, then a file each in `docs/decisions/`; look one up with `grep -rnw "D-247" docs`).

When a doc and the code disagree, the code is right: fix the doc.

## The rules that matter most

- **No real JD Edwards data in the repository, a private one included.** Set-up may go in: column titles, table and
  field names, code formats, UDC values and the like. A row never does: no supplier, voucher, invoice, purchase
  order, bank account, person, amount or account of the company's chart. Tests use the made-up company
  (`ap_coder/bench/jde_company.py`, the fixture `chart_company`) and made-up invoices (`tests/pdfs.py`). The
  company's data stays in the data folder of the laptop or server (`ap_coder/core/paths.py`), never in git; every
  data-like file git tracks is listed on purpose in `tests/meta/data_files.txt`.
- **The public repository is upstream; a company's own repository pulls from it** (D-389). It takes each tested
  release (tag `v0.3.0-build.<commit>`) and gets every company value from the imports and Settings, never from a
  change to the code. A fix to shared code is made upstream, with made-up values, and comes back with the next
  release: `docs/HANDOFF.md`, *Pulling a release*.
- **Offline at run time.** Nothing connects to the internet unless `AP_ALLOW_INTERNET=1`; the few exceptions are
  named in `CLAUDE.md`. A new connection is off by default, switched on by an Admin, to one saved address, with a test
  in `tests/offline/` that it reaches nothing else.
- **A bug fix starts with a failing test.** Write a test of your own that reproduces it, see it fail, fix, see it
  pass, then write its entry: `python scripts/new_entry.py B 'what broke · severity · the test that keeps it fixed'`
  (in single quotes; words holding a ', or on Windows: `--file entry.txt`). A significant choice gets an entry too:
  `python scripts/new_entry.py D --file entry.md` (the format is at the top of `docs/decisions.md`). The script takes
  the next number; never renumber one.
- **`python scripts/check.py` passes before every commit.** Ruff, the tests of what changed and the rules that check
  the whole tree. Leave the whole suite to CI (`python -m pytest -q` alone takes about 15 minutes). Never skip or
  weaken a test to get green.
- **A claim that nothing changes is proven** (a refactor, a move, a clean-up, a speed-up):
  `python scripts/moved_same.py origin/main` finds every function again, the same, and
  `python scripts/same_behaviour.py` runs the same probes on `origin/main` and on your checkout and compares them byte
  for byte (its docstring says which probe proves which folder); then the tests.
- **Every merge to main is a release**: once CI passes on main, `.github/workflows/builds.yml` makes a tested build.
  Before a build is handed out to the laptops: `python scripts/release_proof.py --from OLD.zip --to NEW.zip` (Linux or
  a Mac, with `AP_ALLOW_INTERNET=1`; the two ZIPs downloaded from the company repository's releases): an older build
  installed and used, then updated, its data compared table by table.
- **Check the facts, then build.** A change resting on how JD Edwards, tax law, a file format or someone else's
  spec works lists its claims first and looks each up in `docs/JDE_E1_FACTS.md` or `docs/TAX_LAW_FACTS.md`, else
  in its primary source; it builds only on confirmed facts, and a company's own practice becomes a setting
  (`.claude/agents/developer.md`, *Facts first*; a large piece: a Claude Code lead session runs
  `.claude/workflows/check-then-build.js`; without one, do its facts step by hand).
- **Reviews** (a branch, a pull request) follow the checklist in `.claude/agents/reviewer.md`: every claim re-run,
  each new test failing on the parent commit, the launcher with older builds, Windows, server mode, CI.
- **Parallel branches** are merged with `python scripts/combine.py BRANCH...` (`--trial` says what would conflict):
  it settles the logs and gives a B- or D- number two branches both took anew.
- **Words people read** (the dashboard, its messages, the guides): plain English; "pilot tester" for the person
  running the pilot, never "manager"; who may do something said by what they may do, not by a role's name.
- **Every check code needs its help** in `ap_coder/ops/help.py`, and **every web route a rule** in
  `ap_coder/web/roles.py` (tests fail until they have one).

## JD Edwards through the ReportsNow MCP server

The ReportsNow MCP server reads the company's JD Edwards E1. Use it to learn E1's set-up, never to copy its data.

- **Read only.** Ask; never change anything in E1. A tool that would write, run a job or start an orchestration is
  not used.
- **Set-up and shapes, not rows.** Ask for what describes the data: the titles of tables and columns as E1 and
  ReportsNow show them, field lengths and formats (an address number's, an account's `BU.Object.Subsidiary`), UDC
  tables and their values, document types, tax areas, AAIs, processing options. Ask for counts and patterns ("how
  many", "in which formats") rather than records. When only a record shows a shape, ask for one or two, and write
  none of it down.
- **What goes into the repository:** the set-up and the shapes, as code, tests and docs. Never a row: not in a file,
  a test, a fixture, a commit message, a pull request, an issue or a log. A test that needs E1's shape gets it with
  made-up values, in the made-up company (`ap_coder/bench/jde_company.py`, `ap_coder/bench/jde_exports.py`,
  `ap_coder/bench/jde_invoices.py`).
- **The questions it answers:** the JD Edwards set-up questions and their intake, once the owner adds them, are
  under `docs/`. Until then: the JDE worksheet's questions (`ap_coder/erp/jde_worksheet.py`), `UNCONFIRMED` in
  `ap_coder/erp/jde.py`, the open questions in `docs/JDE_E1.md` and the "To confirm" list in
  `docs/JDE_ORCHESTRATIONS.md`. Say which answers came from E1, and which only the JDE team can give.

## Set up, run, check

```bash
python -m venv .venv                     # then activate it
pip install -e ".[ocr,dev,parallel]"
python -m ap_coder serve                 # the dashboard on http://127.0.0.1:8501
python scripts/check.py                  # before every commit
python scripts/screens.py /jde-files --data company   # a page as a person sees it, on the made-up company
```

Tests live in `tests/<folder>/test_<module>.py`, the folders mirroring `ap_coder/`; the fixtures are in
`tests/conftest.py`. They never need the internet, LM Studio or E1: stand-ins are in `tests/` and `scripts/ci/`.
