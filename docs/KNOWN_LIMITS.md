# Known limits of the laptop prototype

What this version does not do yet, or has not been tried on. Each is a next step, not a surprise in a demo. The plan
that turns them into decisions: [PILOT_PLAN.md](PILOT_PLAN.md) (Phase 0 connects AP Coder to the company, then the
pilot, Phase 1, with up to 10 people).

1. **On a laptop, one person at a time.** The central server version (logins, roles, HTTPS, a Windows or macOS service:
   [SERVER.md](SERVER.md); on Linux, its section 15) is built and tested but not set up anywhere yet: Phase 0 sets it
   up for the pilot, on one machine that also runs the AI models (recommended: a Linux workstation with an NVIDIA
   graphics card of 16 GB or more; the alternatives, a Mac mini or a cloud virtual machine with a graphics card:
   [SERVER.md](SERVER.md) section 1). AP Coder's part was measured on 4 vCPUs and 16 GB for up to 10 people. People
   sign in with AP Coder's own accounts and a code from an authenticator app on their phone (D-146); single sign-on
   with the company's accounts (Entra ID) is not built, a possible later option.
2. **Speed without a graphics card.** OvisOCR2 reads a page in a few minutes on a laptop processor, in the
   background; the chat model takes 1 to 6 minutes for an invoice whose lines it must code. A line learned from an
   approval needs no model. On a server's 4 vCPUs a page took 4.4 to 5.5 minutes and a chat answer 1.8 to 8.6 (the
   release check, [SERVER.md](SERVER.md) section 1): a pilot reading 50 to 60 invoices a day needs a graphics card
   (or Apple silicon) on the machine that runs the models. A graphics card is many times faster (estimated). The
   pilot machine's own speed is not measured yet: Phase 0's burn-in measures it.
3. **Sample data only.** Made-up GL accounts, cost centers, vendors and purchase orders, for the demo. A company's
   own GL accounts, cost centers, vendor master, tax accounts and POs are imported from CSV or Excel.
4. **JD Edwards E1 not tried against a real E1.** The batch-voucher files (F0411Z1 / F0911Z1 for R04110ZA) and the
   AIS connection are built and tested here, hidden until switched on; E1's own values (company, document type,
   account mapping, tax areas) come from the JDE team through the worksheet ([JDE_E1.md](JDE_E1.md)). Phase 0 tests
   read and write in E1's test environment (PY). Write creates pending voucher batches: AP approves and posts each in
   E1, so E1's batch approval keeps a person's final check.
5. **No direct mailbox connection.** Invoices come in by upload, or as saved emails (.eml, .msg) and files that a
   company tool drops in the invoices folder ([MAILBOX_SETUP.md](MAILBOX_SETUP.md)): the Power Automate flow for the
   AP inbox is set up in Phase 0.
6. **Accuracy measured on samples, not on a company's invoices.** Every invoice waits for a person: touchless
   processing is off until the company's AI team has done its model-risk review (D-144).
7. **Coding is a GL account (and cost center) per line.** A line can be split across several accounts, by
   percentage or amount; job cost coding (job, cost code, cost type) is not built yet: it is built in Phase 0.
8. **Scans and photos** are read by local OCR and OvisOCR2; handwriting and very poor scans need a person.
    - The chat model's invoice number is found on a scan where OCR read letters for its digits: O for 0; l, L, I or i
      for 1; S for 3 or 5; B for 8; and "rn" for an m; as many as there are, while one digit at least is still read as
      a digit and the number has four characters or more. Any other misread (Z for 2, G for 6, one digit for another),
      every digit read as a letter, or a number OCR split into more than three words, is not found, so the chat model's
      reading is not put in the box: type it from the box's reasons, which say that it was not found in the text OCR
      read off the scan and what the chat model read (B-3743, B-3753). After a weak label ("Ref", "Reference No",
      "No."), the chat model's number can stand in the box in place of the rule reader's misread one, marked Check
      either way.
    - On a scan, as on a digital PDF, take a row set one space apart that an account's, a customer's, an order's, a
      PO's or a date's label starts ("Account No 5806 Invoice 58215 Due Date ...", "Customer # ACME Invoice ...").
      The invoice number, the invoice date and the due date after the first label are read only while every word
      before them is a label AP Coder knows ("Invoice", "Due Date", "Terms", "Amount Due 231.00"), that label's value,
      a number, a date or punctuation. After any other word on that row they are left for the chat model or a person,
      as before this reading was added: a payment, a credit, a fee, a name, a weekday or the "le" before a date ("le 3
      août 2026"), "Solde dû", "Amount Payable", "Page 1 of 2", the "to" of a service period (B-3772, B-3773, B-3775
      to B-3777). An account's, a customer's or an order's value is one word: a number, or a code of letters and
      digits ("CUST-00412", "ACCT5806") or of letters only when a label AP Coder knows follows it (B-3778). A
      payment's or a credit's word glued to a digit in the account number's place counts as such a code: in
      "Customer # Paid38 Due Date ..." or "Customer # Credit2 Invoice ..." the date or number after it is read. It is
      marked Likely, never Verified, and Check when the chat model reads another: look at it, as it may be an earlier
      bill's (B-3782). Also left for the chat model or a person: a code holding a date, a number with a point or a comma, or
      digits set apart as theirs are ("Order No SO-2026-07-15", "Customer # C20417.01", "Account No B-512-40-7781"),
      so that a payment's date or a credit's amount glued to a word ("Paid2026-07-03", "CR38.60") is never taken for
      a code (B-3786); a code with three letters or more after its digits ("Account # 5806-THB", "Order No
      58215-REV"), a code in two words ("QC-AB12", "AB 5806", "Acme Ltd"), a code with no label right after it, and
      what follows a bilingual label the tables do not know as an account's ("Account Number / Numéro de compte");
      "Account No / No de compte" and "Customer # / No de client" are read (B-3779).
9. **Python 3.11 or newer must be installed** on the laptop (IT installs it); the offline bundle brings everything
   else and never downloads anything.
10. **Not yet reviewed by a company's IT security team.** It runs offline by design: it opens nothing to the
    network and sends nothing out ([HOW_IT_RUNS.md](HOW_IT_RUNS.md)). The review (and a penetration test if IT requires
    one) is in Phase 0, before AP Coder gets production write access to JD Edwards.
11. **Sized for 300 to 400 people on a test machine, not yet on the real server.** AP Coder was made ready for 300 to
    400 people and about 25,000 invoices a month and measured on a 4-core test machine with 100 simulated people
    ([SCALE.md](SCALE.md)): every page target is met on 100,000 invoices and on 300,000 (a year) over an hour (half the
    pages within 0.10 s, 95% within 0.65 s, 99% within 2.0 s). In a 300,000-invoice database's first 10 minutes (once in
    its life), the slowest 1% is at the edge of 3 s (2.2 and 3.2 s in two runs). The 32-vCPU server's figures are
    estimates until Phase 2 measures them there. It is one server with one SQLite database, backed up every day: no
    standby server (a move to PostgreSQL, for that, is prepared but not done: [POSTGRES.md](POSTGRES.md)).
12. **What a pull of JD Edwards' files (`jde import`) cannot tell**, and what to do about each:
    - A first pull whose dates cannot show their order (no day after the 12th), with no Dates choice made, reads them
      month first, and a voucher kept under its day and month swapped is not put right by a later pull (B-3187):
      choose the order before the first pull (Dates on the JD Edwards files page, or `jde import --dates`; later
      pulls follow what the earlier ones showed, B-3273), or export dates as year-month-day.
    - A G/L document on two G/L dates that an older build kept whole is kept twice until its first date is pulled
      again (B-3182): pull a window that holds that first date once.
    - A chart CSV saved with semicolons that has a title line above its column names is refused (B-3205): take the
      title line out, or save it with commas.
    - An account's category is the title account (posting edit N) above it in its business unit, in the text order
      of object and subsidiary (digits before letters); a business unit whose rows a file gives in another order is
      read in that order (B-3433). A JD Edwards whose database sorts letters before digits (IBM i's EBCDIC, J-111),
      with object accounts that mix them in one business unit, may show an account under another title: only the
      category, a hint to the suggestions, can differ.
    - A missing last part of a pull cannot be seen (B-3214), and files numbered without a part marker such as `_P01`
      (by month or by company: `2026 03`, `co 3`) are not checked for a missing one at all: before a
      `--mode replace`, check that the pull's files are all there.
    - A pull of only the rows changed since the last one (by Date Updated) can't show a row deleted in JD Edwards: an
      unposted voucher, a pay item or a G/L line deleted stays as it was kept, and so does a change JD Edwards made
      without stamping the row's Date Updated (J-71). Only a `--mode replace` pull of the whole table shows them: run
      one from time to time (a month end). A voucher list without the pay item extension, or G/L lines without the
      line number, can't be merged by row: the load says what it changed or kept as it was (B-3257, B-3259). G/L
      lines without the line number are replaced a document whole by `jde import`; loaded on the JD Edwards files
      page (its card or Load all), on the Learning page or with `journal import`, a document whose lines changed
      since an earlier file is kept beside the copy that file kept, and both are learned from, until the earlier
      file is forgotten (`journal forget`) or the G/L lines are loaded whole with `--mode replace`: pull the line
      number with the G/L lines (the build sheet lists it). A
      business unit deleted in JD Edwards stays until a `--mode replace` pull, or the page's load, of its company's
      whole list (B-3270), and so does an account deleted from the chart, or one a refresh's row now leaves out (a
      model account), until such a load of the chart (B-3278); a title account added or renamed by a refresh names the accounts
      under it that the refresh does not hold only after such a load (B-3288). A PO line deleted in JD Edwards stays
      on its order, and so does a line closed since when the refresh of the PO lines is filtered to open lines only:
      only a whole pull loaded with `--mode replace` (or the page's card ticked as the whole pull, or Load all of a
      workbook; Load all of a pull's CSV files adds and updates, as the command's default does) takes
      it out (B-3279); a refresh that gives only some of an order's lines with no line number leaves the order
      without the others, the load saying how many it took out (B-3508); one whose lines with no line number may
      be lines kept with a number is refused whole, as they would be kept twice, and is loaded as the whole pull
      (B-3519). An order kept with lines both with and without a line number, given some of its numbered lines
      and others without a number, can still keep a line twice: once with its number as kept, once without as
      given. Two rows of one order with no line
      number that say the same in every cell are kept as two lines, so one line given twice by overlapping files
      or pages is kept twice, with nothing said (a row with its line number is kept once, as last read, and
      said): pull the line number with the open PO lines (the build sheet lists it).
      A voucher the JD Edwards sync kept whole that is in fact voided whole, first seen voided in a
      refresh, stays on the list of invoices already in JD Edwards until the next sync or a whole voucher list loaded
      with Replace (B-3458, B-3470).
    - A G/L document kept on a date a later pull does not list it on stays: a pull is never taken as whole between
      its first and last date (a pull of only the rows changed since is not, B-3260). So a voucher deleted and keyed
      again under the same number on another G/L date is kept on both dates in the past coding until a
      `--mode replace` pull of the G/L lines.
    - A dry run (`jde import --dry-run`) reads each file's column titles and counts its rows; it does not read each
      row, so it stays quick and writes nothing. A file whose titles are right but whose rows are bad (a date or an
      amount that is not one) is told as "would be loaded": the load leaves out the rows it cannot read, and can
      refuse the table when it reads none of a file or of a chunk. With `--mode replace` it then keeps nothing of that table; in the
      default mode a table loaded a chunk at a time keeps the chunks loaded before, and says how many rows. A
      `--mode replace` of the G/L lines or of the printed Transaction Journal with any row that cannot be read is
      refused unless `--yes` is given (B-3495), where its dry run said "would be loaded".
    - Two G/L documents with the same document type, company, G/L date, supplier and lines (account, amount and
      remark), such as two equal invoices of a supplier on one day, are two vouchers, each counted once whatever
      chunks, parts or pulls hold them (D-404). The printed Transaction Journal has no document number, so beside it
      a voucher is known by what it says alone. It holds the payable and tax lines JD Edwards' post adds, which a pull
      of the G/L lines leaves out (automatic entries, J-90), so a voucher's printed copy and its G/L copy do not say
      the same and both are counted: the printed journal and the G/L lines of the same months count each voucher
      twice. Each load of the past coding, `journal list` and the pages that list the journals loaded say how many
      and in which printed file (B-3520): keep one or the other for those months (`journal forget` the printed
      journal, or Forget beside it). The number said can be fewer than the vouchers counted twice: a G/L document
      is told only when its lines are all among a printed voucher's of the same supplier, the printed copy's other
      lines JD Edwards' own, so one whose coding lines have no supplier number is not told (its printed copy has
      one), and of a G/L pull holding only part of the vouchers' coding (one filtered by business unit or account)
      beside their printed copies, a document is told only where its voucher's other lines are on objects no G/L
      document has AP's coding on, though each such voucher is counted twice all the same; and the sentence is
      worked out each time it is asked for, a fraction of a second for a year's vouchers that
      all overlap, longer at a large group's size, on each load of the past coding and each opening of the pages
      that list the journals, while it holds. Only copies that say the same are counted once, in the file holding
      the most of them: a printed copy and two G/L documents with the same lines, the two in two files, count one.
    - A row given twice in one pull of the receipts, the suppliers, the payment terms or the tax areas is merged
      into one and counted as loaded both times: there the load's "loaded" counts rows taken, not rows kept, and
      the payment terms and the tax areas say nothing of the repeat (the voucher list, the G/L lines and the
      open PO lines count such a row as skipped and say it).
    - A row kept with a cell that is not a number or a date is loaded with nothing said, as each reader of the
      table (the page's card, Load all, `jde import` and its dry run) reads it its own way. On an open PO line, a
      quantity, unit cost or amount that is not a number is read as blank and worked out from the other two. With
      the amount and one other unreadable, the line is kept with a quantity of 1 or a unit cost of 0, as a rule lower
      than JD Edwards', so an invoice matched to it is warned of (PO_QTY_OVER, PO_PRICE_OVER) rather than let
      through; with the quantity and the unit cost unreadable, it is kept as a line of its amount alone. On a receipt, a
      quantity or amount that is not a number leaves that receipt out of what its line received (the PO file's
      quantity received is taken when no receipt of the line gives one): a receipt so left out shows less received
      and the invoice is warned of (PO_NOT_RECEIVED), but a reversal so left out shows more. A supplier whose address
      number is blank or not a number is kept under its name, and an invoice of it is held from the JD Edwards
      voucher until its number is set (JDE_NO_AN8, JDE_BAD_AN8). A fiscal period end that is not a date leaves that
      period and the next with no dates, so a company whose A/P current period is one of them is offered no open
      period on Settings → JD Edwards E1. In each case check the cell in JD Edwards' export and pull the table again.
    - Of the tables that leave rows out, only the G/L lines and the printed Transaction Journal refuse a
      `--mode replace` with rows that cannot be read (B-3495). The others (the voucher list, open PO lines, the chart,
      business units, the set-up tables, the receivers) say the rows they leave out and load without them, some for
      a rule rather than a cell that cannot be read (the voucher list's vouchers in another currency, or adjusted
      only): read what the load says before relying on a replace of them.
    - The rows of a voided G/L document count as loaded, as they take its voucher out of the learning (B-3107), though
      the reader's words say such vouchers were left out. A G/L row with a document number and no account is said as
      a row that could not be read, where it was skipped as a total row before: a report that prints subtotal rows
      carrying a document number shows them under that reason. Neither is kept as coding either way.
    - A report told only by the rows under its titles (the AAIs pulled under bare titles such as Item, Company,
      Object) that also carries a bank account column is left out as JD Edwards' bank accounts file (F0030): no byte
      under titles that may be a bank file's is read, so its rows can't tell it apart (B-3482). Pull it without that
      column.
    - One load of JD Edwards' data at a time (D-399) covers every bulk load and clear, not a person's edit of one
      record (a purchase order's status, a vendor's field, a GL account typed in): such an edit is never refused
      while a load runs; the store's own transaction keeps it whole, and a load that writes the same row afterwards
      replaces it, as a later load would. The put-back that recovers a server update cut short (a power cut) takes no
      lock of a load of JD Edwards' files: it is not refused while one runs, as the update and going back are (B-3461).
    - On a laptop, AP Coder started while a load in another window (`jde import` from the command line) holds the
      database for more than 30 seconds does not open: after about 30 seconds its window says "sqlite3.OperationalError:
      database is locked" and "Application startup failed. Exiting.", then "AP Coder stopped on its own", and no
      browser opens. A load that holds it for less only makes the start that much slower. Wait until that load has
      ended, then start AP Coder again (B-3538, B-3547).
13. **Going back to an older build can drop newer JD Edwards settings.** After an update, a rollback to the older
    build and any save of the JD Edwards settings there (Settings → JD Edwards E1, a supplier added with its JD
    Edwards address number on the review screen, or the company number taken on Setup → JD Edwards files), the
    settings that build does not know are not saved: the update again shows them at their defaults. After a
    rollback, leave those unsaved if you can; if one was saved, set those settings again on Settings → JD Edwards E1
    once the newer build is back.
    - With Settings → Review's due date from the supplier's own terms, an approved invoice keeps the due date those
      terms give. The older build sends that date to JD Edwards as the invoice's own (its batch files and keying
      sheet), where this build sends none, or the printed terms' once the choice is back on the invoice (B-3691).
      Before a rollback, send the approved invoices' vouchers; or after it, reopen those invoices and approve them
      again there.
    - With GL accounts & tax's switch for suppliers on an exempt code on, the lines of an invoice that charges no tax
      are marked Exempt as it is read, where no provincial tax is due; this build takes the mark back if the invoice
      is then moved to British Columbia, Saskatchewan, Manitoba or Quebec. The older build keeps it, as if a person
      had picked Exempt: the PST, RST or QST not charged is left off the Tax check and the Self-assessment report,
      and the warning asks to confirm an exemption nobody picked. After a rollback, read again the invoices still in
      the queue that were read with the switch on, or set their lines back to "No tax charged".
14. **A pay item a G/L line** (Settings → JD Edwards E1, line numbering Match header), in the batch files:
    - On a meals tax area, each pay item keeps half of its own tax in the expense, as JD Edwards would for that pay
      item, so the files' G/L lines can add up to a cent more or less than the one pay item the keying sheet keys.
      The ITC report follows what was sent: for an invoice exported in the batch files with a pay item a line, the
      files' pay items; on the keying sheet, or not exported yet, the one pay item (B-3335). It reads the line
      numbering set now: changed after a batch was sent, that batch's claim follows the new setting.
    - A voucher with a line so small that its share of the tax rounds to nothing is held from the batch files: key it
      from the keying sheet, as one pay item.
15. **Uploads, settings and restores that leave a person to check.**
    - The Bank accounts tab of GL accounts and cost centers, and the Statements page, refuse in the words for
      suppliers' accounts an export of JD Edwards' bank accounts table that holds only the company's own G/L bank
      accounts but still carries the address number column beside the bank account number: load the tab's own
      template, or the file without that column (B-3462).
    - The look for supplier bank accounts in an upload knows column titles in English and JD Edwards' data items: a
      bank account number titled in another language is not recognised, and a file in titles no reader knows, with a
      title line above them as wide as they are, is read at that line, its bank columns under it not seen (B-3460,
      B-3464).
    - A supplier list uploaded on a page (the JD Edwards files page's suppliers card or Load all, the Vendors page's
      supplier master) waits whole in the database file (`ap_coder.db`, its table of what waits a short while) until
      its Load, an hour at most, with a person's tax number and an employee's row in it, which the Load leaves out: a
      workbook as its ZIP, Load all's CSV files in a ZIP of their own, the vendor information list as read (its first
      rows as in the file, and the digits of each tax number it drops). It is erased when it goes (D-405): at its
      Load, or its hour over, within 30 seconds or as AP Coder starts again (sooner when anything else is kept a short
      while: another upload, the message shown after a change is saved on any page; later while another load writes),
      never while its Load runs; overwritten in the file and its write-ahead log at once or, a report being read at
      that moment, at the first look after it ends, every 30 seconds (B-3535, B-3536, B-3538, B-3539). No backup
      holds it: a backup or an update's safety copy made while it waits leaves it out, and it waits on for its Load
      (B-3537). A backup cut part way with no warning (the power lost, AP Coder ended in Task Manager) can leave
      its unfinished copy in the backups folder, `ap_coder-<time>-<label>.db.part`, holding what waited at that
      moment: it is no backup, nothing lists or restores it, and the first backup made a day or more later deletes
      it; delete it by hand sooner (B-3552). What remains: a data folder into which a supplier list was uploaded on
      a page with an earlier build than this one can still hold its bytes in the free space of `ap_coder.db`, and in
      the backups made with that build and since (a backup copies the file's free space). Only SQLite's VACUUM
      clears the file (a year's data: under a second, with as much free disk space again as the file and its log);
      AP Coder never runs it by itself.
      `jde import` reads the files where they lie: none of it is in the database after (N-258).
    - The Vendors page's supplier master import tells an employee's row (search type E) only by the column picked as
      Search type, which the page picks for JD Edwards' *Sch Typ* by itself: a person who picks only the name and the
      number loads every row of the file as a supplier, employees too (D-349). Leave Search type as the page guesses
      it, or load the report on the JD Edwards files page.
    - A province's tax area saved before this build, or typed, whose description names another province is warned of
      on Settings → JD Edwards E1 only when its box is changed and saved, not when the page is opened (B-3459).
    - A console restore (`backup restore`) over a database that cannot be opened moves it to `backups/damaged-<date>`
      before it finds out whether the backup can be read: when both are damaged, an empty database is left in place
      and the damaged one is in the backups folder, nothing deleted (B-2389, B-3475).
16. **A province's tax area before JD Edwards' tax areas are loaded (Quebec, British Columbia, Saskatchewan,
    Manitoba).** With the Tax setup alone (JD Edwards' tax areas not loaded on the JD Edwards files page), AP Coder
    can't tell whether a province's own tax area holds its provincial tax as well as the GST. So a voucher not
    matched to its order whose tax amount is the GST alone goes ready on the province's GST + provincial tax area,
    with the GST as its whole tax amount: in Quebec under code V or C (the QST kept in the expense, or the GST alone
    charged), and in British Columbia, Saskatchewan and Manitoba under code V (the PST kept in the expense). A credit
    note goes the same way. JD Edwards may share that amount out between the area's two taxes, losing part of the
    credit (J-39). With the tax areas loaded it is held. Load JD Edwards' tax areas before the first invoice from
    these provinces, and choose a GST-only tax area (B-3583, B-3635).
17. **Sales tax on a JD Edwards voucher: what to know before keying.**
    - This is with tax amounts (Settings → JD Edwards E1 → Amounts), as the pilot sends them; the gross amount
      only is said last. A credit note's tax is not checked against its tax area's rates: it goes ready with its tax
      as printed. An
      Ontario credit note with the HST, Ontario on the GST-only tax area, went ready at 13% on an area of 5%. An
      Ontario credit note that also carried a QST (the QST kept in the expense), Ontario on code B, went ready with
      the QST in the voucher's tax amount though Ontario's area holds no QST (J-33), on every choice of "Code for
      self-assessed PST"; only with that setting B and JD Edwards' tax areas loaded did the QST stay in the lines.
      The same two invoices, not credits and not matched to their orders, were held for their rate on every choice
      of that setting, the tax areas loaded or not, but for the second with that setting B and the tax areas loaded:
      it went ready at 13%, the QST in its lines. An invoice matched to its order is not held for its rate either
      (JD Edwards works the tax out on a voucher match's rows, J-74): the first of the two, matched to its order,
      went ready at 13% on the area of 5%, with no warning. Read a credit note's taxes on the review screen before
      approving it: each tax its province's, at the rate of the tax area it goes on. On a voucher match, check the
      tax JD Edwards shows against the invoice before saving the voucher (B-3635, B-3637, B-3650). With the gross
      amount only and JD Edwards' tax areas loaded, the first of the two is held, as a credit note and matched to
      its order too: JD Edwards would work 5% out of its gross (B-3652). With the tax areas not loaded it goes ready,
      the check taking the province's rate by law: load them, or send tax amounts.
    - Settings → JD Edwards E1 "Code for self-assessed PST" set to C. British Columbia, Saskatchewan or Manitoba on
      code B, the PST charged and kept in the expense (GL accounts & tax): the voucher is held with "give BC a code
      that keeps the PST charged in the expense (C or V)". Matched to its order, neither code then makes it ready
      (under C it is held as paid twice, as it is with the province already on code C; under V because a voucher
      match would recover the PST). Not matched to its order, code C is held too, and code V makes it ready only on
      a GST-only tax area, once JD Edwards' tax areas are loaded and one is chosen: the GST alone is its tax amount,
      the PST in the expense (loaded with none chosen it is held; not loaded, it is item 16's voucher). Putting the
      setting back to B alone does not make it ready either. What works: "Code for self-assessed PST" back to B and
      the province on code C, or keying the voucher by hand. That setting V with the PST recovered (GL accounts &
      tax) is the same the other way round: neither C nor V makes the voucher ready, the setting back to B with the
      province on code V does (B-3578, J-33, B-3635, B-3638).
    - Settings → JD Edwards E1 → Amounts on "Gross amount only", "Code for self-assessed PST" not B (V, say), and
      Quebec on code B with a GST-only tax area: a Quebec invoice with the QST kept in the expense is held. With JD
      Edwards' tax areas not loaded, it is held with "with code B this voucher's tax amount has the QST charged
      too", though with the gross amount only no tax amount is sent. With them loaded, it is held with "with the
      gross amount only, JD Edwards works out 5% tax for" its tax area, "but the invoice charges" the GST and the
      QST together (B-3652). Either way, Quebec on code V or that setting B leads to another hold: "with the gross
      amount only JD Edwards works the tax out of the whole amount, that tax included. Code the tax to G/L accounts
      or send tax amounts", and sending tax amounts alone to one for the tax area's rate ("the tax on the pay item
      is 14.975%"). What works: Amounts on "Taxable / non-taxable / tax amounts" with Quebec on code V, or keying
      the voucher by hand (B-3609, J-08, B-3635, B-3653).
    - The Self-assessment report goes by "Code for self-assessed PST" as it is set now, not by the code a voucher
      was exported with. A British Columbia invoice charging the GST alone, exported with that setting B, is listed
      with "JD Edwards accrues this one (its tax explanation code): don't book it again from this report"; after the
      setting is changed to V, the same month's report lists its PST to book and its tile counts it, so it would be
      booked as well as accrued (J-33). Changed the other way, a PST that was to be booked is said to be JD Edwards'
      and leaves the tile. Set it once, before the first export; if it must change, book the past months from the
      report first (B-3613, B-3635).
