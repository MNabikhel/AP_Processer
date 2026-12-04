# Pilot plan: connect first, then a live pilot

The plan in phases (D-145). **Phase 0** connects AP Coder to the company's systems: its inbox, its
sign-in and JD Edwards. **Phase 1** is the pilot: up to 10 people, the pilot tester and AP clerks, process real
invoices end to end, and after four measured weeks a 5-part gate decides whether it goes on. If it does, **Phase 2**
takes AP Coder to 300 to 400 people (the end of this page). Dates move with the approvals: the build is not what
holds it up. If approvals slip, the pilot moves later.

A person approves every invoice throughout: **touchless processing stays off** for the pilot and until
the company's AI team has done its model-risk review (D-144).

## Phase 0: connect to the company

Each item ends with something a person can check. The company's IT and the JDE team sign Phase 0 off.

- [ ] **The code goes into the company's own repository** ([HANDOFF.md](HANDOFF.md) section 1), and its tests
      run green there.
- [ ] **The pilot's machine** (D-207): AP Coder runs in server mode, as it is, on one machine that also runs both AI
      models (OvisOCR2 and the chat model, in LM Studio) ([SERVER.md](SERVER.md) section 1, with what was measured).
      **Recommended: a Linux workstation with an NVIDIA graphics card of 16 GB or more, on Ubuntu LTS**, AP Coder as a
      Linux service (section 15): no server licences or user licences, the models in the card's own memory, its disk
      unlocked by the machine's TPM at boot so it starts again by itself, and IT's usual Linux tools and SSH. **The
      alternatives:** a Mac mini with memory enough for AP Coder and both models together (32 GB), as a macOS
      service (a LaunchDaemon: section 14), which after every restart, a power cut included, waits until someone
      unlocks FileVault; or a Windows Server virtual machine with a graphics card in a cloud region in the company's
      country, nothing to buy, with a site-to-site link to the company network for the staff, JD Edwards and the AP
      inbox's flow (ask for the cloud's quota for a graphics card first). A small Windows Server virtual machine for
      AP Coder with a model machine on the network stays possible (section 1), no longer the recommendation. On one
      machine AP Coder runs `--workers 4` and 2 to 3 capture processes, the configuration measured for 10 people: its
      own sizing doesn't know the models' memory (section 1, *Memory on one machine*). Whichever machine: never asleep
      and back after a power cut (on a UPS, in a locked spot), put on the company network by IT (a fixed address, the
      name staff type), its disk encrypted (LM Studio's log holds invoice content: section 8, point 7), LM Studio
      started again when it stops (section 8, point 8; on a Mac, section 14), and a burn-in week (as in section 14),
      which also measures how fast it reads. The pilot tester and the clerks log in from their browsers, each with
      their own account (section 10).
- [ ] **The AP inbox:** a Power Automate flow saves the AP mailbox's emails into AP Coder's invoices folder
      ([MAILBOX_SETUP.md](MAILBOX_SETUP.md); on a Linux or Mac server through a file share it mounts at boot).
      AP Coder never holds the mailbox's password. Check *Emails that
      need a person* on Add invoices each day.
- [ ] **Set up AP Coder's logins and authenticator codes for the pilot team** (D-146): an Admin adds the pilot
      tester and each clerk on *Users*; each signs in with the temporary password, chooses their own password and
      sets up an authenticator app on their phone (Microsoft Authenticator, Google Authenticator or any other), then
      signs in with a code from it every time ([SERVER.md](SERVER.md) section 10). Single sign-on with the
      company's accounts (Entra ID) is set aside for now ([HANDOFF.md](HANDOFF.md) 6.10).
- [ ] **JD Edwards read and write** through the 7 orchestrations of [JDE_ORCHESTRATIONS.md](JDE_ORCHESTRATIONS.md),
      built by the JDE team and tested in E1's test environment (PY). *Read* brings in the suppliers, accounts,
      business units, open POs and past vouchers. *Write* means AP Coder creates **pending** voucher batches: under
      E1's batch approval (*Manager Approval of Input*), AP approves each batch and posts it in E1, so a person
      always makes the final check in E1. Fill in the JDE worksheet first ([JDE_E1.md](JDE_E1.md)).
- [ ] **Job costing** (job, cost code, cost type on a line): built in AP Coder, about 3 to 4 weeks of work.
- [ ] **The company's master data:** the GL accounts and cost centers, how each sales tax posts, the vendor list
      with each vendor's address number (AN8), open POs, bank accounts, and the posted AP lines of past invoices
      (*What was learned → Teach from past coding*), so each vendor is coded from its first invoice. Imported on
      the pilot's machine as soon as it is set up, before job costing ([HANDOFF.md](HANDOFF.md) section 8, step 2).
- [ ] **A security review** by the company's IT security team (to OWASP ASVS Level 2), and **a penetration test if
      IT requires one.** They are needed before AP Coder gets *production* write access only: read access and the
      work in PY go ahead meanwhile. If IT wants a penetration test, book it early: firms need weeks of notice.

## Phase 1: the pilot

Up to 10 people, the pilot tester and AP clerks, on real invoices from the AP inbox.

### Before the parallel week

- [ ] **One rule decides which invoices AP Coder owns**, so each invoice is entered in one system only. Write it
      down and give it to every clerk.
- [ ] **Time today's work:** the AP touch time an invoice, timed before the pilot (the gate's baseline).
- [ ] **Rollback steps** and what triggers them are written down before going live: how AP goes back to keying in
      E1, and what happens to the batches AP Coder made.
- [ ] Leave **Settings → Automation** (touchless processing) off (D-144).

### The parallel week

- [ ] AP Coder writes **only into PY**; AP keeps posting in production as today.
- [ ] Score the week with `python -m ap_coder pilot-score` against what AP posted in production (F0411, and F0911
      for the distribution: the JDE team exports them; the columns are in [JDE_E1.md](JDE_E1.md)).
- [ ] Fix what the score shows before going live.

### Live: four measured weeks

- [ ] For the invoices it owns, AP Coder creates pending voucher batches in E1; AP approves and posts each batch
      in E1. Nobody keys them twice.
- [ ] Reconcile AP Coder's vouchers before the first payment run that pays them, and check the daily control
      totals tie.
- [ ] Each week the pilot tester blind re-codes about 50 invoices (codes them without seeing AP Coder's coding),
      for the gate's missed errors.
- [ ] Each Friday: **What was learned** (the coding as proposed) and **Insights**.
- [ ] Mid-way: an interim report.
- [ ] After week 4: the gate, scored on live weeks 2 to 4, then the go/no-go.

Excel and CSV exports stay on the **To key into JDE** page (**Exports** in the Everything screens with JD Edwards hidden) for
anyone who doesn't use JD Edwards.

## The go/no-go gate

It is scored on live weeks 2–4, on at least 800 invoices from at least 80 vendors, with no vendor over 5% of the
sample:

1. **Coding:** at least 90% of repeat-vendor lines and at least 85% of all lines right, as AP Coder proposed them
   before review. A right line has the GL account and cost center, plus job, cost code and cost type on job lines.
   Also: at least 97% of vouchers posted exactly as AP Coder created them (after AP's review in AP Coder), and errors
   that both reviews missed at 2% or less (the pilot tester blind re-codes about 50 invoices a week).
2. **First-time match:** at least 60% of invoices need no change; the target is 70%.
3. **Time:** AP touch time is at least 2 minutes an invoice below a baseline timed before the pilot, and the lower
   bound of that saving stays above the break-even of the proposal's base case.
4. **Exceptions:** 15% or less (the market average is 18.4%, Ardent); technical failures 2% or less.
5. **Controls (any failure stops the pilot):** zero duplicate vouchers, zero vouchers to the wrong supplier, daily
   control totals that tie, every batch approved in JD Edwards before posting.

## What to bring to the decision

| Measure | Where | Good sign |
| --- | --- | --- |
| Coding as proposed, fields and vouchers as posted | `pilot-score` report (`pilot_score.md`), Insights | the gate's 1 met |
| Approved as coded | Insights | at least 60% need no change (the gate's 2) |
| Minutes per invoice | Insights (assumptions), the timed baseline | at least 2 minutes saved (the gate's 3) |
| Exceptions and technical failures | counted by the pilot tester (the review queue, Activity) | within the gate's 4 |
| Duplicates stopped, fraud signals | Insights, Activity | any caught is money kept; no duplicate voucher |
| Controls | Activity → controls report, E1's batch approvals | every batch approved in JD Edwards before posting |
| Discounts taken in time | Insights → AP operations | more than before |
| Days to approve | Insights → AP operations | shorter than before |

If the pilot goes well, **Phase 2** takes AP Coder to all of AP over about 12 months: 300 to 400 people and about 25,000
invoices a month, on one company server (a Windows virtual machine with 32 vCPUs and 64 GB of memory,
[SERVER.md](SERVER.md) section 1) that also hosts the Finance AI Hub (finance's local-model and other workflows). The
AI models run on a model machine of their own on the network, with the pilot's machine as its backup (D-180).
The whole company comes after that. What AP Coder was made ready for at that size, and how it was measured:
[SCALE.md](SCALE.md).
