# GitHub Copilot in AP Coder

**Read `CLAUDE.md` before any change.** It is the map of the code and the rules for every agent, not only Claude:
where each thing lives, the rules, the commands. Then the map of the package you work in (the docstring at the top of
its `__init__.py`). `AGENTS.md` has these rules in more detail, and how to use the ReportsNow MCP server;
`docs/HANDOFF.md` has the company's systems and the order of work. When a doc and the code disagree, the code is
right: fix the doc.

The rules that matter most:

- **No real JD Edwards data in the repository, private as it is.** Set-up may go in (column titles, code formats, UDC
  values); rows never (suppliers, vouchers, invoices, purchase orders, bank details, people, amounts, the chart of
  accounts). Tests use the made-up company, `ap_coder/bench/jde_company.py`; real data stays in the data folder.
- **The public repository is upstream** (D-389): a company's own pulls each tested release; a company value comes
  in by an import or a Setting, never by a change to the code; a fix to shared code is made upstream, with made-up
  values (`docs/HANDOFF.md`, *Pulling a release*).
- **The ReportsNow MCP server is read-only for you.** Ask E1 for its set-up and the shapes of its data (titles,
  formats, UDC values, counts), never for rows to keep; nothing it returns about a record goes into a file, a test, a
  commit message, a pull request or an issue. The JD Edwards set-up questions and their intake, once the owner adds
  them, are under `docs/`.
- **Offline at run time.** Nothing connects to the internet unless `AP_ALLOW_INTERNET=1` (the exceptions are in
  `CLAUDE.md`).
- **A bug fix starts with a failing test** of your own, then the fix, then its entry:
  `python scripts/new_entry.py B 'what broke · severity · the test that keeps it fixed'`; a significant choice:
  `python scripts/new_entry.py D --file entry.md`.
- **`python scripts/check.py` passes before every commit.** Leave the whole suite to CI. Never skip or weaken a test.
- **A claim that nothing changes is proven** with `python scripts/moved_same.py origin/main` and
  `python scripts/same_behaviour.py`, plus the tests.
- **Every merge to main is a release** (`.github/workflows/builds.yml`). Before a build is handed out:
  `python scripts/release_proof.py --from OLD.zip --to NEW.zip`.
- **Check the facts, then build.** Claims about JD Edwards, tax law or someone else's spec are looked up in
  `docs/JDE_E1_FACTS.md` or `docs/TAX_LAW_FACTS.md` (else their primary source) before building on them.
- **Reviews follow `.claude/agents/reviewer.md`'s checklist.** Parallel branches are merged with
  `python scripts/combine.py BRANCH...`.
- **Plain English in what people read**; "pilot tester" for the person running the pilot, never "manager". See a page
  as a person does with `python scripts/screens.py PAGE --data company`.
- **Every check code needs its help** in `ap_coder/ops/help.py`, and every web route a rule in `ap_coder/web/roles.py`.
