# What's new

Everything below was added after the first version (pull request #1). The fastest way to see it all is
the demo: start AP Coder and, in **Settings** → **Data & backups**, click **Load demo invoices** (no Azure needed). The
[Getting started guide](GETTING_STARTED.md#step-4-try-the-dashboard-with-the-sample-data-no-enterprise-data)
has a short tour, and the [pilot plan](PILOT_PLAN.md) connects AP Coder to the company first (Phase 0), then
runs a parallel week and four measured live weeks to a decision.

Your existing data is safe. On first start the database upgrades itself (schema version 20), and a
backup of AP Coder (the database and the invoice files) is made automatically once a day (the newest 14 are
kept).

## A company's name the supplier never billed is asked, not taken (D-431)

- **With several JD Edwards companies, an invoice that names one company of the group while its supplier has only
  ever billed others is held to pick the company** ("Pick the company"), the finding naming both: the company named
  on the invoice and the ones this supplier has billed. Before, the name on the page decided alone, so an invoice
  addressed to the head office went to its books though the supplier had only billed a sister company. A name the
  supplier has billed before (in JD Edwards, or here: a company you picked on an invoice of it, then approved), or
  any name for a supplier with no history yet, still decides; its PO still decides first; a company you pick is kept.

## "P/O" read as a PO label (B-3735)

- **A PO number printed after "P/O #", "P/O No." or "P/O:" now fills the PO number box**, as one after "PO #" or
  "P.O." does; "P/O Box" in an address is still never a PO number.

## The chat model told what an invoice number and date are not (B-3734)

- **The chat model is now told that the invoice number is never the account, customer or order number, and the
  invoice date never a billing or service period's date or the due date.** The header it read from an invoice's
  pages before is read again with these words when the invoice is read again.

## More invoice numbers and dates read on a bill's header (B-3733)

- **A header line such as "Account: … Invoice: … Date: …", and a header row such as "ACCOUNT NUMBER  BILL DATE"
  with the values under it, now give the invoice number and the date** printed under their own labels, where the
  boxes were left to the chat model's reading before.

## A service or billing period's date is no invoice date (B-3732)

- **The invoice date printed under an invoice-date label, even a plain "Date:", now wins over the date the chat model
  read beside "Service Date", "Billing Period" or "Due Date"**, and the date's reasons say where the chat model read
  its date. When it is the only date read, it still fills the box, marked to check.

## An account or order number is no invoice number (B-3731)

- **On a bill that prints no invoice number, the Invoice number box stays empty** instead of holding the account,
  customer or order number the chat model read there, and the finding asks you to type it; the box's reasons name
  the label the number was printed beside. A number the chat model gives that the page prints nowhere is not put
  in the box either. One printed after a label that names the invoice too ("Invoice/Account No") still fills it,
  to check (B-3739).

## The second OCR engine put back with no internet (D-430, D-432)

- **When scans are read by one OCR engine, Settings → Reading, the doctor and the launcher's window say so plainly,
  and what puts the second one back on this copy**: unzip the offline bundle again; allow the model sites; or, on a
  network that blocks them, copy its two files into the `models` folder of AP Coder's data folder and start AP Coder
  again: each is put in place if it is the right file, with nothing downloaded. The launcher's line is a warning now,
  and a damaged file no longer shows as two engines.

## The Supplier box on a phone (B-3736)

- **On a phone, the review screen's Supplier box has its line to itself again**, the invoice number under it: half as
  wide, its Add new supplier button lay over the box's label.

## "Supplier" in the findings too (D-429)

- **With JD Edwards' words, the review screen and the queue say "supplier" in the checks' findings of fixed words**
  (a supplier with no AN8, a tax number that differs from the supplier list's, a possible duplicate...) and in the
  notes under the tax number boxes, as the rest of those pages do. A finding that quotes something (a hold note, a
  line's description, what the AI reviewer read on the page, a name) is shown exactly as its check wrote it, its
  quoted words never changed; an invoice or tax number a finding quotes is shown whole too, whatever words it holds. What is written to a file keeps the checks' own words.

## The supplier's tax numbers in view (D-428)

- **On the review screen with a chart of accounts, the line under the Supplier box names the tax numbers the
  supplier list holds for it** ("GST/HST ... · QST ... · PST ...", each only when it holds one): the boxes they fill
  are folded under More details.

## The line in hand shown on the page (B-3701)

- **On the review screen with a chart of accounts, a click on a line (its number, or around its boxes) shows it on
  the invoice's page**, as the cursor in one of its boxes does; it stays outlined while you work in that line, and a
  line not found on the page says so.

## The review screen's sections named (D-424)

- **With a chart of accounts, the invoice card and the lines card each have a one-line head** ("Invoice", "Lines",
  the place of supply on the lines' head), with more room between the two cards than inside them.

## The place of supply above the lines (D-421)

- **On the review screen with a chart of accounts, the province is picked above the lines**, always in view: it sets
  the taxes each line's Tax box offers and the voucher's tax area. The findings about another province's tax lead
  there.

## The printed tax corrected in one place (D-418)

- **The review screen with a chart of accounts has no "Tax as printed" card.** The tax the invoice prints is in the
  tax sentence under the lines; **Correct the printed tax** opens its rows there. With one tax line, it and the Tax
  total follow each other as you type.

## Accounts filtered, OCR said where you look, pages as wide as the screen (D-415, B-3696, D-420)

- **GL accounts & tax.** Above the GL accounts and the cost centers: a search box and one list of the categories,
  most used first, in place of a pill for each; Save still saves the whole list.
- **Settings → Reading.** The name of the model in use is no longer greyed out, and OCR that needs a look (one engine
  only, or none) is said right under the LM Studio card (B-3696).
- **Wide screens.** Every page now fills the window; text and fields stay no wider than on a 1920 screen (D-420).

## Suppliers (D-417, D-423)

- **No more drafted emails to suppliers.** "Ask the vendor" is gone from the review screen, the supplier's details
  and Statements; each check still says what to ask the supplier for.
- **Each supplier has its own page.** Click a supplier on Suppliers: its page shows what JD Edwards keeps of it, the
  coding learned, its tax numbers and bank account history, all its invoices, and its controls. *Back to suppliers*
  returns to the list as you left it.

## JD Edwards files and To key into JDE (D-416, D-419, B-3699, D-422)

- **JD Edwards files, card 12:** companies with the same fiscal date pattern, year and A/P period are one row with
  one button, "Use for these N companies", which sets each one's own open period. With no company's A/P period
  loaded, card 12 offers each period of the patterns: "Use as the open period of every company".
- **To key into JDE:** the list of invoices already in JD Edwards says it is loaded for the duplicate check, not a
  batch to key (B-3699). Its card shows, when asked, every invoice not yet exported that JD Edwards already holds,
  with its documents and company (D-422).

## Add invoices (D-425, D-426, D-427)

- **A run's card clears itself.** When every file of a run went to the review queue, its summary is shown once, as
  the run ends, and is gone the next time Add invoices opens. A run that left something to look at keeps its card
  until the next run, and links each file that could not be read and the Failed / rejected tab.
- **View uploads** lists the batches brought in, newest first: when, from where, who, and what became of each file,
  with a link to its invoice. Uploads are now kept 90 days (a week before); every import is also in Activity.
- **The setup checklist is in Settings → Getting started.** Add invoices keeps its status, its Next step and a link
  to the checklist while something is left to do; the welcome page shows it as before until the first invoice.

## A line whose business unit alone is unknown says so (B-3655, B-3657, D-412)

- **"Pick the business unit".** When nearly all of a supplier's past lines went to one object.subsidiary over several
  business units, a line left blank says so, with the units' shares, instead of "went to 13 accounts". The chat model
  is told which business unit the line names. Settings → JD Edwards E1 → Accounts AP posts to can fill such a line
  with the supplier's usual account as a guess to check (off unless you tick it).

## A supplier on an exempt tax explanation code in JD Edwards (D-407, D-410, D-411)

- **GL accounts & tax has a switch, off by default:** a supplier on code E in JD Edwards' supplier master charges no
  tax. On, its invoices charging none have their lines marked Exempt and "No tax charged" said as information, where
  no PST or QST is due; a person still approves them. One that charges tax is noted on the review screen.

## A PO number only where the invoice prints one (D-408)

- **PO-matched vouchers on with no purchase order loaded is said** on Settings → JD Edwards E1 and by the doctor; a
  company that matches no vouchers to purchase orders leaves the box off. A PO number the chat model alone read,
  printed with no PO label beside it, is no longer taken.

## The due date from the supplier's own terms, if you choose (D-406)

- **Settings → Review → Due date and payment terms from.** *The invoice* (as before) or *The supplier's own terms in
  the supplier list*: then the supplier's JD Edwards terms code, worked out through the payment terms loaded, gives
  the due date and any discount, a JD Edwards voucher goes with no terms code and no due date (JD Edwards works them
  out from its supplier master), and a note says where the invoice printed something else.

## Totals, credits and statements read as printed (B-3656, B-3663, B-3667, B-3668)

- **A total not read says so**, never worked out from the lines; "Please remit" is a total. **A credit's sign is never
  turned on one clue against another**: a page titled both invoice and credit, or by a credit title AP Coder does not
  know, is read as printed with a warning, *Credit or invoice: sign to confirm*, always for a person. **A statement's
  new charges are its total**, the earlier balance left out and named in a warning. **"S/H" below the subtotal** that
  is also a row adds up.

## The AI reviewer pauses when the computer is too slow for it, and can answer at once (D-413, D-414)

- **After three reviews in a row get no answer in its minutes, the AI reviewer pauses** and says so on Settings →
  Reading, the review queue and Add invoices; invoices wait for a person meanwhile, and **Try again** lets it go on.
  Under *For IT* it can be set to answer at once, without thinking first, for a computer with a small graphics card:
  an invoice it agrees with then still goes to a person.

## The supplier an invoice is filed under, when it prints a trade name

- **Another GST/HST account of the same business.** An invoice printing RT0002 when the supplier list keeps the
  supplier with RT0001 (the same nine-digit business number) is that supplier's, proposed for a person to check.
- **One GST/HST number, several supplier numbers.** The postal code printed (not the bill-to's) or the e-mail domain,
  when the vendor information list has it for one of them only, picks that supplier with its number, always for a
  person to confirm (*Supplier picked by its address*); otherwise the finding lists every supplier with the number.
- **A trade name corrected once is known next time** when the invoice printed the supplier's own GST/HST number
  (D-409): proposed as that supplier, never approved without a person on the name alone. An invoice under the trade
  name that prints no GST/HST number of the supplier's says *Supplier by its trade name*: a person checks it, it is
  never approved in bulk.
- **Your company's name with more words** ("... (Canada) Inc.") is never read as the supplier either, unless the
  supplier list has a supplier of that name.
- **Not in the vendor master** names up to three suppliers whose name starts with the name's first word, for you to
  look at; none is put in the box.

## Your user folder shows only the data folder (D-335)

- **AP Coder's own notes folder is hidden, and says what it is.** `C:\Users\<you>\.ap_coder` (where your data folder
  is, which AP Coder is the current one, your name, the logs) is hidden in File Explorer and holds a README.txt; nothing
  moved. Settings → Data & backups names all three places, and Help → Report a problem opens the logs folder.

## Totals printed as one row; the supplier by its GST/HST number; your company is never the supplier (D-262)

- **Totals printed as a table of one row are read.** "Line-Item Total | Freight Amount | GST Tax | HST Tax | Sub
  Total | ... | Amount Due" over one row of amounts: each amount is read under its label, an empty cell is nothing.
  The freight is a line of its own, taxed with the goods, as JD Edwards gets it.
- **5% printed as "HST" where only GST is charged** (an Alberta supplier's invoice) is one warning that says it is
  the GST under another name, claimable as GST: no longer an error to approve anyway. GST and HST both charged
  there is still an error: the GST charged twice.
- **The GST/HST number names the supplier.** When the number printed is one supplier's in the supplier list and
  the page names none of the list's suppliers, that supplier is proposed; a name that is another supplier's is
  marked to check, with both names.
- **Your company's names** (Settings → Review, one a line) are never read as the supplier: the supplier is the one
  whose GST/HST number is printed, or left for you to fill.

## The second approval checks again; voided vouchers cancel out (D-257, D-258)

- **The second approval checks the invoice again.** What changed since the first approval (the supplier put on
  hold, the same invoice found in JD Edwards or the ERP register, a duplicate approved, the period closed) stops the
  *Final approval* and says what to fix: send the invoice back to the review queue to fix it there. Warnings, and
  errors the first approver approved anyway with a reason, don't stop it.
- **A voided voucher no longer counts twice in the past invoice coding.** A voucher voided in JD Edwards and its
  void (the same lines, negative) cancel out, in one file or across files, so a miscoded voucher that was voided
  says nothing of the supplier's accounts. A credit that reverses no earlier line counts as before.

## Purchase orders keep their currency (B-2612)

- **A USD purchase order is accrued in USD.** The PO import reads an optional *Currency* column: month-end's
  received, not invoiced lines of a USD order are in USD, in their own column, never added to the CAD ones. A PO
  without a currency is CAD, as before; on a schedule with other currencies its lines say "CAD assumed".
- **Prices are compared with a PO in its own currency only.** An invoice in another currency than its PO has its
  quantities matched as before, and says its prices and amounts were not compared (*PO in another currency*).

## Imports show the columns they need; "Past invoice coding" (D-248)

- **The columns a file needs, first.** Each import panel shows the columns a file must have; the optional ones are
  folded under *More columns it can use (optional)*, each with what it gives. A file you check keeps its needed
  columns in sight and says how many of the optional ones it has; the column picker folds them too.
- **"Last year's coding" is now "Past invoice coding".** The Transaction Journal was never limited to a year: load
  any period, the more history the better the suggestions. The suggestions now say "lines posted in JD Edwards".

## Azure Document Intelligence as an optional reader (D-245)

- **Off by default, as before.** AP Coder reads every invoice on this computer and needs nothing from the internet.
- **Switched on by an Admin** (Settings → Reading → Azure Document Intelligence) with your company's own resource's
  endpoint and key, Azure now reads alongside AP Coder's own readers: where they agree, a field is surer (often
  verified at once); where they differ, a person checks it, with both readings named; a field AP Coder missed is
  filled in, but at most *likely*. Choose which invoices: only those AP Coder is unsure of (recommended), or every
  invoice, to compare the two.
- **Only that one address is contacted**, and only with an invoice's pages (its first four and its last, 200 pages a
  day by default). Azure's copy of the reading is deleted as soon as it is read. No Azure package is needed.
- **If Azure can't be reached**, AP Coder carries on with its own readers and says so on the card and in the reading
  status; it tries again later.

## Sign-in on the laptop too, and the first sign-in with admin / admin (D-243)

- **The laptop asks for a sign-in** (D-243): at its first start after this update, AP Coder opens on *Log in*. The
  first time, type the username **admin** and the password **admin** in a browser on the laptop itself: AP Coder
  asks for your name (filled in with the one on your approvals) and your own password, then sets up an
  authenticator app on your phone (a QR code, then a 6-digit code). After that: admin, your password and a code;
  left unused for 8 hours, or after 12 hours in all, it asks again. Your invoices, approvals, drafts and settings are all kept, and your
  approvals keep your name. Other computers can no longer open the laptop's AP Coder by giving a name ("Who are
  you?"): to let colleagues in, use `python -m ap_coder share`.
- **Forgot your password, or no phone at hand?** Close AP Coder's black window first, then in
  `scripts\terminal.bat`: `python -m ap_coder users reset-2fa admin` (a temporary password to log in with, then
  your own password and the app set up again), or `python -m ap_coder users sign-in off` to open without signing in
  (`users sign-in on` turns it back on); then start AP Coder again. `APProcessor.bat --without-sign-in` skips it for
  one start.
- **Going back to the older version**: it refuses this data folder at each start, as a team's; it opens it only with
  `APProcessor.bat --without-sign-in`, at every start.
- **A new company server's first Admin** may sign in the same way, with admin / admin in a browser on the server
  itself (never from another computer, nor through a proxy), and the one-time setup code the server's window, its
  service log and `python -m ap_coder doctor` show; `users add --admin` at the console still works. A
  server or shared laptop that already has accounts is unchanged.
- The made-up company (`demo --company`) opens without signing in.

## Controls on held vendors, whole-state backups, Phase 0 then a live pilot, sign-in codes (D-142 to D-146)

- **Only an Approver lifts a hold** (D-142): on a company server a Clerk can put a vendor on hold but not take it
  off, and can't approve a held vendor's invoice moved to another vendor (or to a new one under a near-identical
  name, or showing the held vendor's GST/HST number or bank account), on screen or in bulk. An Approver can, with a
  reason kept in the audit trail. The laptop is unchanged.
- **Every backup is a whole state** (D-143): the database and every invoice PDF, picture, saved email and statement
  it needs, also in the second backup folder (a network share), stored once and checked by fingerprint. *Settings*
  → *Data & backups* shows what each backup holds and has **Restore this state**; restoring first backs up the state
  it replaces, and files added since are set aside, never deleted. IT has `python -m ap_coder backup
  now|list|check|restore`, also onto a new computer from the share alone. The day's backup runs in the background.
- **Touchless stays off** until the company's AI team has reviewed it (D-144).
- **The pilot plan** (D-145): Phase 0 connects AP Coder to the company (its repository, the pilot computer, the AP
  inbox, the pilot team's logins, JD Edwards read and write in the test environment, job costing, a security
  review), then a live pilot with a small AP team ([PILOT_PLAN.md](PILOT_PLAN.md)).
- **A code from your phone at every login on the server** (D-146): after the password, AP Coder asks for the 6-digit
  code of an authenticator app (Microsoft Authenticator, Google Authenticator or any other). At the first login,
  after choosing their own password, each person scans a QR code to set the app up. An Admin resets a lost phone's
  app on *Users*, with a new temporary password; the console's `users reset-2fa` is the last Admin's. It works offline, and after a restore or on a
  new server. Single sign-on with the company's accounts is set aside for now. The laptop is unchanged.

## Managers confirm the coding, what's left on a PO, who acts next (D-138 to D-141)

- **Send to manager** (D-138): on the review screen (under Park), AP can ask the manager of the invoice's cost centers to confirm
  how it is coded. On the laptop, AP Coder makes the request email (Outlook opens it as a draft, the invoice
  attached) and AP records the reply, kept with the invoice; on a company server, a **Manager** account answers on
  screen and sees only what was sent to it. Either answer brings the invoice back to the review queue; approving
  works as before. The screen says if the coding changed after it was confirmed.
- **Left to expense on a PO** (D-139): the PO match shows, line by line and for the whole PO, what is left after
  this invoice (from an *Open amount* column in the PO file, when it has one). Over is shown, never blocked.
- **Next to act** (D-140): the Invoice directory says who each invoice waits for: AP, a manager, a second approver,
  or no one.
- **Changed vendor details need a reason** (D-141): new bank details on an invoice, or a GST/HST, QST or PST number
  that differs from the vendor's, are approved only with **Approve anyway** and how the change was confirmed, kept
  in the audit trail. A vendor on hold can't be approved until the hold is lifted (B-1544).

## The pilot releases (D-115 to D-137)

Newest first; each pilot release's own notes are on its GitHub release page, and every fix is a line in
[BUGS.md](BUGS.md) (B-1442 on).

- **It learns from your corrections on the reading side too** (D-119 to D-122): a field you corrected is read
  right on the vendor's next invoice, a vendor's line descriptions as you approved them are known again, this
  works without the chat model, and a vendor reaches hands-free sooner, on an honest bar.
- **Split a line by percentage or by dollar amount** (D-126), from the line's own button.
- **The demo runs on a data folder of its own** (`scripts\demo.bat`, D-127), and its invoices are offered only
  while you have none of your own (D-137).
- **LM Studio is asked for what a 16 GB laptop holds** (D-117), measured on the real models.
- **Approvals and JD Edwards:** a currency changed from the one read off the invoice can't take it under the
  second-approval limit (D-132); with JD Edwards' G/L date set to the export day, an invoice exported after a
  month end is accrued for that month, not missed (D-133); a batch goes to JD Edwards one way only, its ZIP or the
  API, never both (D-134).
- **Safer in a browser** (D-135): another page on the company's domain can't download a JD Edwards ZIP or act
  in your name from your browser.
- **Fixes from the pilot tester's walk and the reviews:** among them, scans with a scanner's text layer are read
  as the scans they are, a report's title row above the column names is skipped on import, and alike-named
  vendors (*Inc.* and *Limited*) keep their own lessons, terms and Pay-from account.

## Fixes, safer server mode and faster pages (D-108 to D-112)

What changes for the pilot tester:

- **Faster lists, reports and search (D-110).** AP Coder keeps a short summary of each invoice, so the review queue,
  the Invoice directory, the quick search and reports such as Month-end, Sales tax, Vendors and Insights open quickly
  even with a year of invoices. The first start after the update builds it (the database moves to schema version 19,
  backed up first): about a minute on a large database, seconds on a pilot's.
- **Fixes from end-to-end tests (D-108).** A line whose cost center is still to pick goes out with a blank cost
  center (never "UNASSIGNED"); `process` and `watch` on the command line read invoices only once the GL accounts are
  imported, as the dashboard does; `python -m ap_coder doctor` also checks what the database holds.
- **Learning & accuracy tells the AI's work from AP's (D-112).** An invoice where AP only filled in what the AI left
  blank (no coding model, or a cost center it could not pick) is counted on its own, neither "approved as coded" nor
  "corrected", on Insights, Learning and Activity; without the coding model, Coding accuracy shows "—" instead of 0%.
  A line changed after **Reopen for correction** counts as a correction of what was approved before, and is taught.
- **JD Edwards, clearer (D-112).** With JD Edwards settings on, each vendor needs its address number (AN8): *Add new
  vendor…* on the review screen takes it, and the check says where else to add it (Settings → JD Edwards E1 →
  Supplier address numbers). The Welcome checklist ticks *JD Edwards settings* only once the export would work (a
  Default BU, or every account it needs mapped, tax accounts included), and the export's *Why not* list names an
  unmapped account once, with its lines.
- **Smaller things.** `watch --once` says it checks once and how many files were still being copied; an upload of
  emails counts each one ("2 emails: 1 invoice processed, 1 sent to Emails that need a person"); Exports shows both
  approvers of an invoice approved twice; Activity counts a person who saved their name once.
- **On the company server only (D-109, D-111).** A second security review (stricter limits on uploads and folders,
  lockouts, an option that the person posting to JD Edwards is not the one who approved, safer sessions and HTTPS) and
  several web workers so ~50 people can work at once. Nothing changes on a laptop.

## AP Coder on a company server, each person with their own account (D-97 to D-102)

For a team, AP Coder can now run on one company Windows Server instead of a laptop (off by default: the laptop pilot
is unchanged). Staff open it from their browsers over **HTTPS** and **log in**; each person has their own account and
one of **four roles** (Read-only, Clerk, Approver, Admin), and a page offers only what their role may use. It runs as a
**scheduled task** that starts at boot (`python -m ap_coder service install`), not a Windows service, and updates
with a way back (`python -m ap_coder server-update <bundle>`, `--back`). People are added with
`python -m ap_coder users add`. For IT: [SERVER.md](SERVER.md).

## Posting vouchers to JD Edwards through the API (D-104, D-105)

Besides the Z-file batch, AP Coder can talk to the company's JD Edwards AIS Server (off until an Admin sets it up in
Settings → JD Edwards E1 → API connection). Every night it reads suppliers, GL accounts, business units, open POs and
vouchers from JD Edwards; while an invoice is reviewed it asks whether it is already a voucher. On Exports, a JD
Edwards batch gets **Dry run through the API**, then **Post to JD Edwards** (an Approver or Admin). A voucher is
never posted twice: each carries the key `APC-<installation id>-<invoice>-<batch>`, and one that did not reach JD
Edwards is tried again after 5, 15 and 60 minutes, then hourly. The connection goes only to the company's own server
(a named internal system). Setup: [JDE_E1.md](JDE_E1.md#through-the-api-ais-server-d-104); the orchestrations for the
JDE team: [JDE_ORCHESTRATIONS.md](JDE_ORCHESTRATIONS.md).

## A feed for the finance hub on Microsoft Fabric (off until an Admin turns it on, D-103)

Settings → Finance hub sends six tables (invoices, their lines, approvals, the Activity log, accuracy and runs) to the
company's finance hub, only what changed each time: to a shared folder Fabric reads (laid out for Fabric Open
Mirroring, with a read-only SQLite copy for the on-premises gateway), or straight to OneLake where the internet is
allowed. The invoices' PDFs stay in AP Coder. The tables are described in [FINANCE_HUB.md](FINANCE_HUB.md); from the
command line: `python -m ap_coder hub export [--full] [--dry-run]`.

## Smaller changes

- **Two confidence numbers (D-89).** The review screen's header shows the **Reading** (how sure the header is) and
  the **Coding** (how sure the lines' GL accounts, cost centers and tax codes are) side by side, where one bar was.
  The queue's order, the review threshold and bulk approval use the lower of the two.
- **Meals and entertainment at 50% (D-90).** Tick *Meals & entertainment (50% tax credit)* on a GL account (GL
  accounts & tax → GL accounts): on lines coded to it, half the GST/HST and QST is claimed and the other half goes to
  the expense, in the exports, JD Edwards and the sales-tax report.
- **Payment terms to JD Edwards (D-91).** Settings → JD Edwards E1 has a small table from the printed terms ("Net 30",
  "2/10 Net 30") to your company's payment terms code (VLPTC). Nothing is sent until the table is saved.
- **Scoring the pilot against JD Edwards (D-92).** `python -m ap_coder pilot-score --vouchers F0411.xlsx
  [--distribution F0911.xlsx]` compares what AP Coder approved with what AP posted in JD Edwards; Insights shows the
  headline figures ([JDE_E1.md](JDE_E1.md)).
- **For developers (D-106).** Coding work on AP Coder runs as the `developer` agent (`.claude/agents/developer.md`),
  which carries only the tools that work needs.

## Colleagues on the office network each approve in their own name

When AP Coder is shared on the office network (`AP_DASHBOARD_ADDRESS=0.0.0.0`), a colleague opening it from another
computer gives their name once, on a "Who are you?" page. Their approvals and changes are recorded in that name and
with their computer's address, their unsaved edits on the review screen are their own, and they can give the second
approval of an invoice someone else approved first. On the computer running AP Coder nothing changes.

## A bug sweep (72 bugs fixed)

A review of every part of AP Coder, section by section, each finding reproduced, given a test, then fixed. The log, one line
per bug with the test that keeps it fixed, is [docs/BUGS.md](BUGS.md) (older ones in docs/archive). What you may notice:

- **Nothing is approved without a person when it shouldn't be:** the AI reviewer must agree with every field and line
  (not only the last one it was asked about), its draft thinking is never taken as its answer, and its hold and the Azure
  check's hold both count; a French "AVOIR" or a "Credit Invoice" printed positive is a credit note; a customer's GST
  number printed in the bill-to block is not taken as the supplier's; "Payments in USD accepted" on a Canadian invoice
  doesn't make it USD; an invoice reopened during a check keeps AP's corrections.
- **Tax:** a rate row added to the rate table wins over the old one left open; self-assessment uses the same place of
  supply as the tax checks; "Net 1 month" is a month, not a day; "1/2% 10" is half a percent; the GST/HST number is
  needed on invoices from $100 (since 2021); French legal forms (Ltée, Limitée, s.e.c.) match their vendor.
- **Exports:** a JD Edwards batch downloads again with the same vouchers; Z-files hold the text as it is; a formula in a
  vendor name never reaches the JD Edwards worksheet; month-end doesn't accrue a resent copy twice.
- **Emails and files:** crafted .msg, .eml and .xlsx files can't fill the memory; long names in other alphabets fit;
  a file stamped in the future is picked up; the self-check fails when Pillow or the OCR models are missing or damaged.
- **Screens:** pop-ups stay inside a phone's screen; Enter on Cancel cancels; the review screen stays readable when the
  computer is in dark mode; big pages ask the database far less often.

## The invoice directory

- **Find an invoice is now the Invoice directory**: every invoice in one table, like JD Edwards' query by example. Each
  column has a filter box: `north` (contains), `north*` (starts with), `*0912`, `=TELUS` (exactly), `!credit` (not);
  amounts `>1000`, `100..250`; dates `2026-09` (the month), `>2026-09-01`, `2026-07..2026-09`; GL account `6*` (a line
  coded to it); `!*` for "none" (no PO, not exported). A filter it can't read says what to type instead.
- **Sort by any heading** (click again for the other way), **100 rows a page**.
- **Choose the columns and their order**: vendor, invoice #, dates, PO, currency, subtotal, tax, total, status, GL
  accounts, approved by and on, second approver, export batch, received, file, AP Coder #, where it stands. Drag them
  (or use the arrows) in **Columns**.
- **Save a layout by name** (columns, filters and sort) in **Layouts**; one can open first. A layout is also an address
  you can bookmark.
- **Export what you see**: the filtered rows (all pages), with the columns shown in their order, to Excel or CSV.
- The quick search (vendor, invoice or PO number, amount) still finds a vendor's invoice on the phone, in the ERP
  register too; each row's button opens it, brings a parked one back, or downloads the approved PDF.

## Lessons from AP's corrections, and "why?"

- **Every correction is remembered for its situation.** A situation is a vendor, a kind of document (invoice or credit
  note) and a field, or a kind of line ("lines like 'Mobility services'"). Each approval quietly counts, for each one,
  whether AP Coder's value was right or corrected, and the value AP chose. Nothing is asked.
- **After a surprising correction, AP Coder asks why** (D-218). When you change an account it had coded by itself,
  or had offered first, the next page asks once, the approval already made: "Why 7340 and not 7420 for 'Working
  lunch'?", with a short box, one-click reasons and Skip. The reason is kept with that lesson (What was learned →
  Lessons); "One-off: don't learn from it" keeps the line out of the coding memory. Settings → Review turns it off.
- **When the same correction keeps coming back, AP Coder asks why.** The third time the same field is corrected on
  the same vendor (Settings → Review, "Ask AP for the reason once the same correction has been made this many times"), approving opens one short question
  before saving: "Why is your value the right one?". The answer is kept with the lesson; **Skip for now** saves
  without it and asks again next time. The question comes back only if the corrections keep coming.
- **The AI reads the lessons, with AP's reasons.** The AI reviewer and the GL suggestions are given the lessons for
  the invoice's vendor as short plain sentences ("Northwind invoices: AP corrects the invoice number (read as
  'ACCT 2', AP chose '2-2026'), 3 times. AP's reason: the account number, then the year.").
- **The reviewer sees them too.** The review screen shows "Learned from AP for this vendor"; the Learning page has a
  **Lessons** tab to read every lesson, write or change its reason, and retire one that no longer applies.

## The AI reviewer

- **The chat model checks every invoice against its pages, as a clerk would before posting it.** Gemma 4 12B in LM
  Studio is shown the page images and everything AP Coder proposes: the header, each line and its GL account, the
  taxes, the vendor from the vendor list, and the math worked out again. It thinks first (its thinking is on for this,
  and only this), and answers for each field and line, and whether it is sure.
- **Asked again until it is sure.** What it disputed (or everything, when it was not confident) goes back to it with
  its own reasons, up to 3 rounds and 5 minutes an invoice (Settings → Reading, "AI reviewer"). Then: it **agrees**;
  or it **reads a field differently** twice in a row (the field is marked Check, the warning says what it read); or it
  is **not sure** (a warning sends it to a person). It never changes a value: a person decides.
- **No invoice is approved without a person until it agrees.** An invoice touchless processing would approve waits for
  it, then is approved once it agrees (if the supplier is still touchless and within the limits).
- **In the background, after OvisOCR2**, in the same line, so the two never load LM Studio at once. The review screen
  says what it found (or that it waits), with "Have the AI reviewer check it again"; Settings → Reading shows its row
  and how many it agreed with. Turn it off there if you need to.

## The review screen (vendor list, sales tax, picking words on the page)

- **The vendor comes from the vendor list.** Start typing in the Vendor field to pick it from the vendor list (the
  vendor master imported from JD Edwards); under the field AP Coder says whether it is in the list, with its ERP ID,
  or which vendor the printed GST/HST number belongs to. With a vendor master, a vendor not in it needs a person
  (an error, "Approve anyway" to override). **Add new vendor…** adds a vendor that is really new, with its GST/HST,
  QST and PST numbers and province; its invoices need a person until it is set up in JD Edwards and the vendor list
  is imported again (it then becomes a vendor like any other).
- **QST and PST numbers are checked against the vendor.** Vendors keep a QST number, a PST number (BC PST, Manitoba
  RST, Saskatchewan PST) and a province (Vendors page, or columns of the vendor master file). The number printed on
  an invoice is compared with the vendor's, like the GST/HST number already was, from the first invoice. The reader
  now reads a PST/RST number printed after its label.
- **Place of supply fills itself in.** Sales tax follows where the goods are delivered to you, not where the vendor
  is or ships from (a vendor in Ontario shipping from BC to your site in BC charges GST and BC PST). Set your province
  (and any sites in other provinces, by cost center) in Settings → Review; an invoice that prints no ship-to then
  uses it. The review screen shows one line, "Place of supply: BC · your province", with Change. See
  [Sales tax](SALES_TAX.md).
- **Math, line by line.** Under the tax lines: the lines add up to the subtotal; each tax is its rate on the lines
  ticked with it (PST on some lines only, QST before GST); subtotal + tax = total. The approve bar says "Math: All
  adds up" or the differences.
- **Drag a box on the page.** Drag across words on the invoice page to fill a field, a line item's description,
  amount, quantity or unit price, or to add a new line from them; in "Teach a field", dragging picks every word in
  the box. Any page of a multi-page invoice.
- **A line item and its row light up together.** Point at a row of the line grid and its outline on the page lights
  up (and the other way round); clicking into a row shows it on its page.

## The pilot tester's first session

- **"differs" next to a reader that agreed.** Hovering a field listed each reader's reading as it is printed
  ("Oct 1, 2026") and called it "differs" from the value (2026-10-01), although the readers agreed. The page now
  says which readers agree; only a reader that read something else is "differs", with what it read.
- **Testing itself is not "Needs a look".** While OvisOCR2 tests itself (10 to 20 minutes the first time),
  Settings → Reading shows "Testing itself" with an hourglass, and the checklist and Setup card say so calmly.
- **No name tags on the invoice page.** The boxes stay; a field's name and readings show when you hover it.
- **"Process invoices" is now "Import invoices"**: the page to bring invoices in by hand (the review queue is the
  work list). Same address.

## Gemma 4 12B as the chat model

- **Gemma 4 12B (Google) works in place of Qwen 3.5 9B.** Load it in LM Studio and AP Coder uses it for GL
  suggestions and the header check from page images; nothing to set. With nothing loaded, AP Coder now asks LM
  Studio for Gemma 4 12B first, then Qwen 3.5 9B. If Gemma's thinking is ever on, its thought channel is never read
  as the answer. Download links and steps: [LM_STUDIO.md](LM_STUDIO.md#using-gemma-4-12b-instead-of-qwen-35-9b-windows-laptop).
  It has not yet been measured against Qwen on AP's invoices: compare the two on the same invoices before deciding.
- **A clearer first session.** While OvisOCR2 tests itself (10 to 20 minutes the first time) the banner says
  plainly that AP Coder can be used meanwhile, in a calm colour, and the Setup card says "testing itself" (or
  "failed its self-test") instead of "not running yet". The demo invoices come first on an empty review queue, and
  the Process page offers the sample GL accounts when none are imported. The screens no longer show
  commands to type; the self-test button says "now" until it has run once. The double-click asks LM Studio once
  for the chat model instead of three times and is quieter on later starts.
- **The double-click checks everything, every time.** Its summary now has what `doctor --online` had: the chat
  model AP Coder will use (and whether it is only downloaded, not loaded), a two-line test question to it (once per
  model; again after a failure, a model switch or `--check`; it never holds up the start), and the GL accounts, tax
  mapping and settings. The doctor is only a report to paste when something is wrong.
- **Set up straight from GitHub, like CloseDesk.** Unzip GitHub's ZIP and double-click `APProcessor.bat`
  (Mac: `APProcessor.command`): its setup now downloads the packages and OCR models once, and offers Python 3.12
  with `winget` when there is none. No bundle to build first. AP Coder itself still never goes online, and the
  offline bundle (for a laptop with no internet) never downloads anything. `AP_ALLOW_INTERNET=0` forbids it.

## Earlier: ready for the AP mailbox and JD Edwards

**For AP**

- **Emails from classic Outlook.** An email dragged from classic desktop Outlook into the invoices folder (a
  `.msg` file) is read like a saved `.eml`: its invoices are taken out, signature logos left out, and emails
  forwarded inside it opened too. Nothing new to install.
- **Every email is sorted.** Each email is now one of: invoice, credit note, statement, payment reminder,
  bank-detail change, or not for AP (a quote, a purchase order, a packing slip, remittance advice, an
  out-of-office reply, a newsletter, an email that only links to an invoice online), in English or French.
  Only invoices and credit notes reach the review queue. Statements go to **Statements → Statements received by
  email** (a spreadsheet is reconciled in one click). Everything else waits under **Process invoices → Emails
  that need a person**, with the reason, a button to open the email and each attachment, *Read as invoice* if it
  is one after all, and *Dealt with*.
- **Bank-detail changes are flagged as possible fraud**, in red at the top of that list and in the Activity log,
  whether the change is in the email, in an attached letter, or in the footer of an invoice (which is still read).
- **No invoice is held back by the sorting.** A document is kept out of the review queue only when it says
  plainly what else it is and does not call itself an invoice; a scan or a photo with nothing to read, or a bill
  that calls itself a "statement", goes to the queue. On 2,000 made-up emails (five seeds, half of them `.msg`):
  **0 invoices lost**, every bank-detail change flagged, no quote or statement in the queue
  (`python -m ap_coder.bench triage`). The emails are made up by the same team as the rules, so the tests also
  include hand-written traps; real mail will find new cases, which go to the review queue or to a person.

**For IT**

- **[MAILBOX_SETUP.md](MAILBOX_SETUP.md)**: getting the AP mailbox's emails into AP Coder's folder (Power Automate,
  a mail-saving tool the company already has, or AP staff dragging emails) while AP Coder itself never connects to the
  mailbox or the internet.

**For the JDE team**

- **A worksheet with every question AP Coder needs answered** before the first load: Settings → JD Edwards E1 →
  *Download the worksheet*. Company, document types, R04110ZA's version and its duplicate edit, amounts, line
  numbering, dates, the PO path, currencies, the tax areas, the account mapping (every GL account listed) and each
  vendor's address number, with what AP Coder uses now. *Import the JDE team's answers* applies them and lists what
  changed and anything it could not use.
- **Dry run**: Exports → *Dry run* (with JD Edwards E1 chosen) shows exactly what a batch of the ready invoices
  would load, row by row, with the proof that each voucher balances, and every reason an invoice is held back.
  Every JD Edwards ZIP now carries the same report as `DRY_RUN.txt`. A line nobody coded is held back with
  "a line has no GL account: code it in the review screen".

## Earlier: the dashboard is a local web app

**For everyone**

- **The dashboard is AP Coder's own web app now**, hosted the same way as CloseDesk: a small server on this
  computer (`http://127.0.0.1:8501`) that opens in your usual browser. Every page is there, in the same places:
  Process, the Review queue and each invoice's review screen, Find an invoice, Exports, Month-end, Sales tax,
  Vendor statements, Vendors, Purchase orders, GL accounts & tax, Learning & accuracy, Spend, Insights,
  Activity, Settings (with the optional Azure check card) and Help. Pages open faster, each has its own address
  (bookmark a page, or open an invoice in a second tab), and nothing is loaded from the internet.
- **Updates take over by themselves.** Double-clicking a new version stops the running dashboard cleanly (an
  older AP Coder 0.1 dashboard too), moves your data if it has to, and opens the new one.
- The Streamlit dashboard and the public web demo built on it are retired: AP Coder no longer installs
  Streamlit.
- **Better GL coding with no chat model.** A line is matched with what AP approved before even when it is worded
  differently (shortened words, plurals, word order, French or English), other vendors' lines for the same item
  count when they agree, a vendor's usual account is learned, and the latest decision wins when AP changes how it
  codes something. An account is filled in only when the evidence is strong; a weak match (an account's name,
  the vendor master's default) is shown under *Suggested GL accounts* instead (with the chat model loaded it is
  filled in, but such an invoice is never approved without a person). On the new benchmark more lines
  get an account and 99.5% of them are right (95-98% before). Coding stays fast with years of ERP history.
  Details: [CODING.md](CODING.md).
- **The math is proven on every invoice.** Subtotal (or, when none is printed, the lines) plus charges and taxes
  must make the total, and the tax rates are checked; approval without a person now also needs the totals proven.
- **Qwen checks the page too.** When the chat model in LM Studio can see pages (Qwen 3.5), it reads each
  invoice's header from the page image in the page reader's pass, as one more independent reader: a field it
  reads differently goes to a person. Still offline, once per file, in the background.
- **More invoice lines found** (100% on the benchmark's new digital invoices and scans, from 96-98%): column
  headings in two languages or run together, amounts as OCR reads them, and where the table ends.
- **More invoices go through without a person** once their supplier has earned it: on the benchmark, 86% of
  those suppliers' later invoices instead of 66%, still with no wrong field. Nothing changes about who qualifies.
- **Scans and PDFs read better**: a partnership's name ("... LP"), "ltée", labels in header grids (also two
  bilingual labels printed as one line), specks OCR reads as periods, "Payable on receipt", French "1er octobre",
  "PO -20203" and "GST/HST @58" as OCR prints them, and a name whose accented first letter one OCR engine missed;
  also a product called "Shipping cartons" (no longer taken for the freight), "2%10,.Net45", "Net·30", OCR's 号 for
  a percent sign, a street number after a logo's initials "PO", and a date that reads both ways no longer taken as
  dated after the day it arrived.
- **Phone photos of an invoice read like scans.** A photo of a page lying on a desk is flattened the way a scanner
  app does it (the page cut out and squared up, its tilt and the angle it was taken at undone) when it comes in; the
  photo as taken is kept in `originals/`. On a stress test, every value of 36 photographed invoices was read right
  (91% of the values before, with some wrong ones shown as likely).
- **Pages scanned sideways or upside down are read upright and shown upright.** Before, almost nothing on such a
  page was read right (about a fifth of the values), and some wrong totals were shown as verified; now 98% are.
  The scan as it came is kept in `originals/`.
- **A page scanned too coarsely is checked by a person.** Below about 140 dpi (an old fax at 100 dpi), nothing is
  shown as verified or likely: every value is read and waits for a person to confirm it. A fax at 200 dpi reads
  like a scan.
- **Faster**: a digital PDF is read, checked and coded in about half the time, a scan in about 7 s instead of
  11 s and again in about 2 s instead of 8 s when the page reader's text arrives (its OCR is kept in the data
  folder), and coding stays quick with years of ERP history (0.13 s instead of 3.2 s with 30,000 past lines).
- **One file to open per computer:** `APProcessor.bat` on Windows, `APProcessor.command` on a Mac. The old
  `install.bat`, `install.sh`, `start.bat` and `start.sh` are gone, and so is the top-level `terminal.bat`.
  An update removes them from an older folder by itself.

**For IT**

- `python -m ap_coder serve` runs the dashboard (`dashboard` is the same command); `GET /healthz` says which AP
  Coder answers, and the launcher stops it with `POST /shutdown` and a token kept in the data folder.
- The installer's questions (data folder, Azure settings, shortcut) are `APProcessor.bat --installer` (Mac:
  `./APProcessor.command --installer`), with the same options as before (`--yes`, `--fresh-start`, ...). The
  command prompt for AP Coder's commands is `scripts\terminal.bat`.

## Earlier: pictures become PDFs, and line items read with a table finder

**For AP clerks**

- **Every invoice is a PDF.** A photo or a scanned picture (JPEG, PNG, iPhone HEIC, TIFF with every page,
  BMP) that is uploaded, dropped in the invoices folder or attached to an email is made into a PDF before it
  is read: turned upright, at the resolution it was taken, a JPEG kept as it is. The invoice is stored, shown
  and stamped as that PDF; the picture is kept as it came in, in an `originals` folder beside it (the review
  screen says so). The same photo sent twice is still found as the same invoice.
- **Line items from the table on the page.** A small layout model, the *table finder*, finds the line
  table on each page (scans, photos and digital PDFs alike), and the line items are read from the words
  inside it: a note or a remittance box printed beside the rows no longer runs into the descriptions. A
  tilted scan's rows are straightened before they are read, and a table whose column headings OCR can't
  read is read by its amount column. On the benchmark, line items read right (amount and description) went
  from 29% to 98% on scans and from 98.2% to 99.7% on digital PDFs, with header fields read exactly as well as
  before ([details](CAPTURE_DESIGN.md#pictures-become-pdfs-and-line-items-read-with-the-table-finder)).
- **Line items checked by two readers** (`LINE_ITEMS_AGREE`). Once OvisOCR2 has read the invoice, its
  reading of the table is compared row by row with the page's (amount, quantity and description). Lines
  both read the same are marked so; when they differ, the invoice says which line and goes to a person.
  The review screen says where each line came from.

**For IT**

- The table finder's model (`yolov8n_layout_general6.onnx`, 12 MB, Apache-2.0) comes in the offline
  bundle's `models/` folder with its SHA-256, like the OCR models; AP Coder never downloads it. Without it,
  line items are read as before and *Settings → Reading* shows the *Table finder* row as missing.

## Earlier: one way to read every invoice, and touchless processing

**For AP clerks**

- **Every invoice is read the same way.** A digital PDF, a scan or a phone photo (iPhone HEIC too): the
  PDF's own text or OCR, then OvisOCR2 reads every page again as a second reader. A field the readers agree
  on is *verified*; one they read differently is marked *Check*.
- **A new check: hidden text differs from the page** (`TEXT_LAYER_MATCHES_PAGE`). On a digital PDF, the
  text a computer reads is compared with what is printed. An edited PDF that says another total than its
  page shows goes to a person.
- **No invoice is approved without a person before OvisOCR2 has read it.** A banner on the Process and
  Review pages says when OvisOCR2 isn't running or is still testing itself.
- **Approve & teach says what it learned**, e.g. *Learned from your 2 corrections (invoice number, due
  date). Acme Ltd: 14 invoices reviewed, about 6 more clean invoices to go touchless.* Each corrected
  field is recorded for that vendor and updates its template.

**For AP leads**

- **Touchless processing: one switch** in the new *Settings → Automation* tab, off by default, turned on
  with a confirmation (recorded in the Activity log). With it on, a vendor goes touchless by itself once it
  meets one fixed bar: at least 20 reviewed invoices, header fields at least 99% right with 95%
  confidence over its last 200, and the last 10 without a correction (usually about 30 to 40 clean invoices).
  5% of touchless invoices are still audited; one correction, or a touchless invoice reopened, suspends
  the vendor until it has a fresh clean streak.
- **Always a person:** a changed bank account or GST/HST number, any sign of a duplicate, an unusual
  amount, a vendor not in the vendor master or on hold, a credit note, a total above *Largest invoice
  approved without a person* (5,000.00 CAD by default) or above the second-approval limit, and an invoice
  OvisOCR2 has not read yet.
- **Learning & accuracy → Supplier learning** is now the training view, vendor by vendor: what was
  corrected, how far each vendor is from touchless, and *Keep supervised* for a vendor that should always
  go to a person. Bulk approvals nobody opened don't count toward the bar.
- *Settings → Automation* shows the touchless rate of the last 30 days and the errors found in touchless
  invoices. Our advice: leave it off for the first weeks of the pilot and watch *Supplier learning*.

**For IT**

- **Nothing to configure.** IT installs LM Studio with OvisOCR2 (and, optionally, the chat model) and
  starts its server. AP Coder finds OvisOCR2 on its own and runs its self-test by itself (10 to 20 minutes
  on a laptop the first time). There is no *Test the page reader* step any more; *Run the self-test again*
  is in *Settings → Reading*.
- **Settings tabs are now** Reading, Automation, Review, JD Edwards E1, Data & backups and About. *Settings
  → Reading* replaces the *AI model* and *Page reader* tabs: how every invoice is read, each reader's
  state, OvisOCR2's self-test and queue, and the models in LM Studio with **Load**.
- **Settings removed:** `AP_PAGE_READER`, `AP_PAGE_READER_SCOPE`, `AP_LLM_PROVIDER`, `AP_VISION`,
  `AP_LLM_VISION` and the model pickers. An older `.env` that still has them does no harm.
- **Azure is for developers only** (`AP_ALLOW_INTERNET=1`). The offline installer asks no cloud questions.
- **Any Python 3.11 or newer.** APProcessor.bat and APProcessor.command no longer stop at 3.13: a Mac with
  only Python 3.14 (as `python3` or `python`) is used. The offline bundle's versions still come first (3.12,
  3.11, 3.13, 3.14). A Python that is too old is named (*Python 3.10 is installed, but AP Coder needs Python
  3.11 or newer*) instead of *not installed*; a Python the bundle was not built for gets the command that
  builds one for it.
- The database upgrades itself on first start; your data is kept.

## Highlights

- **New: the page reader, a second reader for every invoice.** A small page-reading model (OvisOCR2 in LM
  Studio, about 1 GB) reads every page of every invoice on its own in the background. Where it and the
  PDF's text or OCR agree, a field can be verified; where they differ, it is marked Check, and every figure
  on the page is compared between the two. It is found and self-tested on its own (*Settings → Reading*). Every approval
  now scores each reader (*Learning & accuracy → Readers*), tunes the confidence labels to your own
  invoices, and can be exported as training data. See [CAPTURE_DESIGN.md](CAPTURE_DESIGN.md#the-page-reader-a-vision-model-as-a-second-reader).
- **New: invoice capture with the highlighted page.** Every field boxed on the invoice in its
  confidence colour, teach-by-click, a measured confidence per field, and **supplier autonomy**:
  with touchless processing on, suppliers whose invoices AP has confirmed at 99%+ go touchless, with an
  audit sample. See
  [CAPTURE_DESIGN.md](CAPTURE_DESIGN.md) for how it works and the benchmark results.
- **New: JD Edwards E1 export** (F0411Z1/F0911Z1 Z-files), see [JDE_E1.md](JDE_E1.md).

- **Catch it before it is paid:** purchase-order matching, vendor master checks, duplicate and
  bank-account-change signals, credit notes matched to their invoice, second approval above a limit.
- **Less typing:** fixed coding rules, GL suggestions, bulk approval, *Ask the vendor* emails written
  for you, invoices taken straight out of saved emails.
- **The rest of the cycle:** exports in your ERP's layout with approved PDFs, vendor statements,
  month-end accruals, the sales-tax claim (ITCs/ITRs) and PST/QST self-assessment.
- **Know where you stand:** *Find an invoice*, the *Today* line, spend analysis, the duplicate
  payment audit, the controls report and the business case.
- **A public demo on the web:** the dashboard with made-up invoices, nothing to install, for anyone
  with the link (retired with the Streamlit dashboard: load the demo invoices on your own dashboard instead).

## Safety

Text from invoices and uploaded files can no longer run as a formula when a download is opened in
Excel, cannot turn into a link on screen, and an uploaded file cannot be saved outside the invoices
folder.

## Review faster

- **Every check explains itself.** Each finding on the review screen says what to do about it, and
  the new **Help** page lists every check, in plain English, with a search.
- **GL suggestions.** Lines the AI could not code get up to three one-click GL accounts, from how
  similar lines were coded before (this vendor, then others) and from your account descriptions.
- **Bulk approval.** *Approve N clean…* approves, in one go, the invoices with no error, no warning
  and enough confidence. Each one is re-checked at that moment; anything no longer clean stays for a
  person.
- **Ask the vendor.** When an invoice needs something from the vendor (a missing GST/HST number,
  amounts that don't add up, a price above the PO, proof of delivery), the review screen drafts the
  email in English or French, ready to copy or open in your email program. Internal fraud checks
  are never mentioned.
- **Split a line** across GL accounts or cost centers by percentage (shared costs).
- **Reopen for correction.** An approved invoice not exported yet (or one rejected by mistake) goes
  back to the queue with its coding kept; what it taught is withdrawn until it is approved again.
- **Park and notes.** *Park*, a button of the review screen, sets aside an invoice waiting for
  information, with a follow-up date (the **Parked** tab); **Notes** on each invoice keep the team informed.
- **Fixed coding rules.** GL accounts & tax → *Fixed rules*: a vendor, words a line contains, or
  both → a GL account (and cost center), whatever the AI says. The review screen shows which lines a
  rule changed; vendors always coded to one account are suggested as rules.
- **Teach from past coding.** Import last year's posted AP lines from the ERP (Learning page) so the AI
  knows how each vendor is coded from the first invoice. Past lines never count in the accuracy
  figures.
- **Due dates.** The AI now reads payment terms and printed due dates (English and French). Queue
  cards show *Overdue*, *Due in 3d* and early-payment discount deadlines (*2% off until Oct 15*), and
  the queue can be sorted by due date.
- **Find an invoice** (for a vendor on the phone): one search box for vendor, invoice or PO number
  (however it is written) and amount; each match says where the invoice is and when it is due.
- **Today** line above the queue: past due, due soon, parked to follow up, waiting for your second
  approval, ready to export, regular invoices that are late.
- **Stays fast** with a year of invoices: tested with 3,000. The queue shows 50 at a time.

## Catch more before it is paid

- **Credit notes matched.** The AI reads which invoice a credit note credits; the review screen
  names that invoice (in AP Coder or the ERP register), or says it was not found, and warns when the
  credit is larger than the invoice.
- **Purchase orders (2- and 3-way match).** Import open POs from the ERP (CSV or Excel, columns
  recognised automatically). An invoice quoting a PO is matched line by line: price above the PO,
  more billed than ordered or received (counting earlier invoices and credit notes), lines not on
  the PO, PO total exceeded, closed POs, POs for another vendor. *Use the PO's coding* applies the
  PO's GL accounts and cost centers in one click.
- **Vendor master from the ERP.** Import the vendor list (CSV or Excel): exports carry each vendor's
  ERP ID, an invoice from a vendor that is not in the list is flagged (by name or GST/HST number),
  the vendor's payment terms set the due date when the invoice shows none, and its default GL
  account is suggested for uncoded lines.
- **Vendor fraud and duplicate signals:** vendor on hold, changed GST/HST number (a classic fake
  invoice sign), a different bank account to pay into than on the vendor's earlier invoices (the most
  common payment fraud; only the last 4 digits are ever shown), amount far above the vendor's usual,
  same amount under a new invoice number, the same bill under another vendor name, a bill already in
  the ERP (import the ERP's invoice list on the Exports page), first invoice from a vendor. The
  **Vendors** page holds the controls (hold, expected GST/HST number, notes).
- **Second approval.** Above an approval limit (Settings → Review), an approved invoice waits for a
  second person (another name and another computer login) before it can be exported, or is sent
  back to the queue with the first approver's corrections kept. For two people to approve, they use
  the same AP Coder, e.g. on a shared AP PC, each signed in to Windows as themselves (the database
  must stay on a local disk, not a network share; a shared server version is a Phase 2 item). See
  [Two people approving](GETTING_STARTED.md#two-people-approving-second-approval) to set it up.

## The rest of the AP cycle

- **Exports:** approved invoices go to the ERP in batches, as an Excel workbook (invoices, GL lines,
  totals by GL), a CSV of GL lines, or a **custom CSV** laid out the way your ERP's import expects
  (columns, headers, fixed text, date format, separators). Each invoice goes out once; a batch can be
  downloaded again or undone if the import failed. **Approved PDFs**: each invoice with an APPROVED
  stamp (who, when, batch) and a coding page, to attach in the ERP: per invoice, or a ZIP per batch.
- **Vendor statements:** upload a vendor's statement of account and see what matches, what differs,
  what you never received and what is not on their statement, with the email asking for copies of
  the missing invoices ready to send.
- **Month-end:** the accruals schedule: goods received but not invoiced (from POs), invoices not in
  the ERP yet, and regular bills that have not arrived; totals by GL; CSV.
- **Sales tax:** the GST/HST input tax credits and QST input tax refunds to claim for a period
  (by invoice date, credit notes deducted), by tax and rate, and the claims to check before filing:
  an invoice of $100 or more ($30 before April 21, 2021) without a valid registration number, tax in a foreign currency. CSV.
  Also the **PST / QST possibly to self-assess**: approved invoices for a supply in BC, SK, MB or
  Quebec where the vendor charged none, with an estimate at the official rate.
- **Vendors that make work** (Vendors page): how often each vendor's invoices arrive with something
  only the vendor can fix, the usual problems, and how often AP corrects the coding.
- **Recurring vendors:** the Vendors page lists who bills monthly, quarterly..., their next expected
  invoice, and which are late.
- **Folder watcher:** `python -m ap_coder watch` processes new files dropped in the invoices folder
  (from a scanner, a mail rule or Windows Task Scheduler with `--once`).
- **Invoices by email:** drop a saved email (`.eml`: Outlook on the web or new Outlook → *Download*)
  in the invoices folder, or upload it: its PDF and image attachments are processed (signature logos
  left out) and the email is kept in `invoices/emails`.

## Know what happened

- **Spend:** where the money goes, by month (coloured by GL category), GL account, vendor and cost
  center, net of recoverable tax. *All invoice data (Excel)* gives every invoice, line and GL posting as
  Excel tables for pivot tables or Power BI.
- **Activity:** an audit trail of everything that changes data, with every change a reviewer made
  to the AI's coding; filterable and downloadable.
- **Duplicate payment audit** (Activity page): bills that may have been approved or posted twice,
  across AP Coder and the ERP invoice register: invoice numbers one keystroke apart, the same bill
  under two vendor names, the same amount days apart. CSV.
- **Controls report** (on the Activity page) for internal audit: approvals that overrode an error,
  approvals made while a fraud or PO signal was showing, second approvals, setup changes, approvals
  per person; one HTML page to download.
- **Insights:** how much goes straight through, hours saved, Azure cost per invoice from the real
  token usage, a monthly projection and the duplicate invoices stopped, with a one-page business case
  to share (totals only); AP operations: queue ageing, days to approve, approvals after the due date,
  discounts approved in time.

## Setup and safety

- **Settings page:** how invoices are read, review behaviour, approval limit, default
  payment days, backups (make, download, restore, and a **second backup folder** such as OneDrive so
  a lost computer does not lose the database), **exchange rates to CAD** for estimates (Spend can show
  every currency in CAD; Sales tax estimates foreign-currency claims). Your name is kept per Windows user.
- **Your own tax-rate table:** a `canada_tax_rates.csv` in the data folder overrides the shipped
  rates and survives updates.
- **Demo mode** with sample invoices, purchase orders and a vendor list (plus a sample vendor
  statement in `data/` to upload); removing it leaves your own data untouched.
- **Ten sample invoices** with their correct answers: every Canadian tax regime (HST, GST+PST,
  TPS/TVQ, GST only), a two-page French invoice, a US invoice and a credit note.
- **CI:** every change is tested on Windows and Linux, including the real installer on Windows.
- **Offline setup fixes:** the installer no longer writes the example Azure endpoints into your `.env`,
  and an `.env` that still has them (`<your-resource>`) is read as "no Azure", so nothing tries to reach
  Azure. The doctor checks every package the app needs (without `pymupdf` no PDF can be read), says to
  run `APProcessor.bat` (the offline bundle) instead of `pip install`, shows the Python range the launcher
  uses (3.11 to 3.13), and skips the local model when AI coding is turned off. `terminal.bat` (now
  `scripts\terminal.bat`) still works after the AP Coder folder is moved. The setup steps now say that IT installs LM Studio and its models.
