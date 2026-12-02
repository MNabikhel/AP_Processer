# JD Edwards EnterpriseOne (E1) export

AP Coder can hand approved invoices to JD Edwards E1 (9.1 / 9.2) as **batch vouchers**: the files that
E1's Voucher Batch Processor (**R04110ZA**, or the older R04110Z) reads from its two interface ("Z") tables:

| File | Z-table | One row per |
| --- | --- | --- |
| `F0411Z1.csv` | F0411Z1 (Voucher Transactions - Batch File) | voucher pay item |
| `F0911Z1.csv` | F0911Z1 (Journal Entry Transactions - Batch File) | G/L distribution line |
| `F0411Z1T.csv` | *(not a standard table: see "PO-matched vouchers")* | PO match line |

The code is in `ap_coder/erp/jde.py` and the `jde_<subject>.py` modules beside it (pure logic; the top of `jde.py`
says what each holds), the settings in `ap_coder/web/pages/settings_jde.py` (Settings → **JD Edwards E1**) and the
export on the Exports page (ERP format **JD Edwards E1**).

## Using it

On a laptop, exports go to Excel and CSV, so the JD Edwards E1 tab and export format are hidden until **Settings →
About → Show JD Edwards settings** is ticked (D-52); on the company server they are shown from the start (D-102). A database already set up for JD Edwards (its settings saved, or a JD
Edwards batch made) has it turned on by itself when it is updated: nothing is taken away.

1. **Settings → JD Edwards E1** (once *Show JD Edwards settings* is on): company, user ID, batch prefix, document type, the amount and account
   formats, the GL → BU.Object.Subsidiary mapping (a table, or import a CSV / Excel file), the province →
   tax area table and, if used, PO-matched vouchers. Go through the *Confirm with your JDE team* checklist.

   Quicker: **Download the worksheet** there and send it to the JDE team (`jde_worksheet.py`). It is one Excel
   file with every question below, what AP Coder uses now and a yellow column for each answer, plus sheets for
   the tax areas, the account mapping (every GL account already listed) and each vendor's address number.
   **Import the JDE team's answers** back on the same page: AP Coder applies them, lists what changed, and lists
   any answer it could not use (a value of the wrong form is reported, never guessed). Answers to questions that
   are not settings (the P0400047 version, the duplicate edit, how the AAIs post tax ...) are kept with the
   settings and shown on the page.
2. **Supplier numbers**: each vendor's JDE address number (AN8) comes from the vendor master's ERP ID
   (Vendors page → import the vendor master from E1). A vendor whose ERP ID is not its address number can
   be given one in Settings → JD Edwards E1 → *Supplier address numbers*. With JD Edwards on, an invoice whose
   vendor has no AN8 cannot be approved (D-75, D-112: never approved only to be held back at export); a vendor
   added with *Add new vendor…* on the review screen can be given its AN8 in that pop-up.
   **Accounts**: every line needs a business unit. Set a *Default BU* (the default rule), or map every GL account
   and the tax accounts (their lines carry no cost center): until then the export holds back every invoice posting
   to an unmapped account, and the Welcome checklist's *JD Edwards settings* step lists them.
3. **Exports**: pick the invoices, choose *JD Edwards E1* (offered once *Show JD Edwards settings* is on), and
   export. Invoices that fail the checks
   (below) are listed with the reasons and are **left out of the batch**; they stay in *Ready to export*.
   Before exporting, **Dry run** (on Exports, with *JD Edwards E1* chosen) downloads exactly what a batch of
   the ready invoices would load, without making one (`jde.dry_run`): for each voucher its supplier (AN8), tax
   area and code, each F0411Z1 pay item (document type, gross and tax, the Julian dates), each F0911Z1 line
   (account, amount, text) and the proof that it balances (distribution = gross - the tax E1 posts); for each
   invoice held back, every reason. Send it to the JDE team with the first test batch.
4. Download the ZIP: `F0411Z1.csv`, `F0911Z1.csv` (and `F0411Z1T.csv` for PO-matched vouchers), a
   `README.txt` with the batch number, counts, totals and the loading steps, and `DRY_RUN.txt` (the dry run of
   that batch: what each row is, and what was left out and why):
   1. Load each CSV into its Z-table (database import tool, or a table conversion). The header row holds
      the table's column names.
   2. Run **R04110ZA in proof mode** for the batch (VLEDBT) and user (VLEDUS); read the report and the
      errors in the batch voucher revisions (P0411Z1 / Work Center).
   3. Run **R04110ZA in final mode**; post the voucher batch as usual.
5. If the load fails: Exports → Past batches → **Undo this batch**, fix the cause, export again. Each invoice
   keeps its transaction number (VLEDTN = `APC` + AP Coder invoice number and its code) and gets a new batch
   number, so the Z-table keys never clash. A batch can be downloaded again at any time; it is rebuilt from the approved data
   with the current JD Edwards settings.

## Keying vouchers by hand from the keying sheet

Where vouchers are typed into JD Edwards by hand (Standard Voucher Entry) and not loaded as a batch, choose the ERP
format **JD Edwards keying sheet** on the Exports page (`ap_coder/erp/jde_keying.py`, D-210).

1. **Ready to export** lists, as for the Z-files, the invoices that cannot go to JD Edwards yet, each with why and
   its invoice to open (the same checks as the batch files, below): they are not ticked and stay there. Only the
   ready ones go on the batch; a batch of none is refused.
2. The batch's download is an Excel workbook to read, or print, while typing: one block per voucher on the sheet
   *Keying sheet*. Its invoices then read **On keying sheet 12** where an exported one reads "Exported in batch 12":
   they are in JD Edwards once someone has typed them.
3. To change an invoice on a sheet, **Undo this batch** (Past batches): its invoices go back to Ready to export.
4. Downloaded again, the sheet holds the same vouchers, also once they are back in the ERP's invoice register (the
   voucher list imported): a batch's own vouchers are not "already in the ERP". The sheet *Not ready* stays empty
   for such a batch unless the settings changed since; it lists, with why, the invoices of a batch made in **another**
   format whose keying sheet is asked for (Past batches → format), and the vouchers JD Edwards already has through
   the API, never to be typed too.

There is no CSV of the sheet: a spreadsheet opening one reads `0312005561.0042` as a number and `00052316` as
52316, and the house way for a CSV (text as it is, for a loader; an apostrophe only against formulas) cannot keep
a code text. The workbook does.

**The settings for it in one step.** `jde_prototype.use_prototype(store)` (`ap_coder/erp/jde_prototype.py`, for a
first-run step and tests) sets a data folder up as a department that types its vouchers and recovers the GST/HST only:
Amounts = tax amounts, code V and a tax rate/area for each province (placeholders an Admin replaces in *Province → tax
area*: `CDNGST`, a GST-only area, for AB, BC, MB, SK, QC and the territories; `ONHST`, `NBHST`, `NLHST`, `NSHST`,
`PEHST` for the HST provinces), the remarks as typed, the default account rule (no mapping rows), *Show JD Edwards
settings* on, and the QST set to *not recoverable: add to the expense line*. A new data folder's own defaults are the
tax coded to G/L lines and JD Edwards hidden.

The sheet says what the JD Edwards settings say, like the batch files: with *Amounts* = **Taxable / non-taxable / tax
amounts** the tax is on the pay item (the tax explanation code and tax rate/area of the province, the tax and taxable
amounts) and the G/L lines are net of it; with **Tax coded to G/L accounts** each recoverable tax is a G/L line of
its own and the pay item has no tax. It is always one pay item per voucher, whatever *Line numbering* says.

A block follows the screen's order: the header, the pay item, the G/L distribution.

| On the sheet | What it is | Where it is typed |
| --- | --- | --- |
| Supplier number, Supplier name | the vendor's address number (AN8) and its name, to check | *Supplier Number* |
| Company | Settings → JD Edwards E1 | *Company* |
| Invoice number | as printed | *Invoice Number* |
| Invoice date, G/L date | real dates; the G/L date as Settings → JD Edwards E1 sets it | *Invoice Date*, *G/L Date* |
| Currency | the invoice's; a note under a foreign voucher says to type its amounts in that currency, and the rate | the currency, before the amounts |
| Gross amount | the invoice total, in the invoice's currency | the pay item's *Gross Amount* |
| Payment terms | the JD Edwards terms code when the terms table has one (a company of the group's: the intercompany terms code, with a note, D-377), else the terms as printed | *Pymt Terms* |
| Remark | the first line's remark | the pay item's *Remark* |
| Due date | printed or worked out from the printed terms; blank: JD Edwards works it out | *Due Date* |
| PO number | as text, with its leading zeros; a note says when it is longer than the field's 8 characters | the purchase order, on the G/L distribution |
| Tax explanation code, Tax rate/area | from the province of supply (*Province → tax area*) | *Tax Ex*, *Tax Rate/Area* |
| Service/Tax date | the invoice date, as the batch files send it (VLDSVJ): JD Edwards takes the tax area's rate in force on it, the G/L date's when it is left blank (J-63) | *Service/Tax Date* |
| Tax amount, Taxable amount | the tax on the pay item: what JD Edwards posts or is told (the notes say what it holds) | *Tax Amount*, *Taxable Amount* |
| Document type | only when it is not PV: Settings' document type, a credit's, or a subcontract's progress billing's (D-379) | *Document Type* |
| Pay status, Business unit | only when set, as the batch files send them (VLPST, VLMCU): Settings → JD Edwards E1's pay status when it is not A (approved), and the header business unit (a company's own, D-301) | the pay item's *Pay Status*, *Business Unit* |
| Account number | `BU.Object.Subsidiary`, typed as it is, without padding | G/L Distribution: *Account Number* |
| Account description | the GL account's name in AP Coder, to compare with what JD Edwards shows | not typed |
| Amount | the line's amount net of the tax JD Edwards posts; a tax left in the expense is inside it | *Amount* |
| Explanation -Remark- | the line's remark: its description, cut at 30 characters | *Explanation -Remark-* |
| Check | G/L lines + recovered tax = gross, and the lines' total | not typed: JD Edwards' amount to distribute |
| Warning | a GST or HST that GL accounts & tax does not recover (also a finding on the review screen) | not typed: check it first |
| Note | what would otherwise be worked out: a provincial tax not recovered and where it is; under code C, how much of the tax amount JD Edwards recovers and how much is the sales tax inside the lines; the half of the tax on meals that is not claimed and the line it is in (on a meals tax area: the half JD Edwards keeps itself); a tax at a rate no tax area has; a foreign voucher's currency and rate; a PO number too long | not typed |

Every code is a text cell (a business unit `0312005561`, an object `0042`, a PO `00052316` keep their zeros), amounts
are numbers with two decimals and dates are dates. Printed, the sheet is upright, the column names on each page. A
voucher that fits a page is never cut by one; a voucher longer than a page is cut between G/L lines only, each
further page under its title ("Voucher 7 of 31, continued") and fields again.

**A tax that is not recovered** (the QST of a company that claims the GST only): set it to *Not recoverable: add to
the expense line* in GL accounts & tax, and give the province a GST-only tax area with code V. The pay item then
carries the GST alone (taxable amount = the base, tax amount = the GST) and the G/L line holds the expense with its
QST: gross = G/L lines + GST. **To confirm with the JDE team:** whether the tax left in the expense is entered as the
pay item's non-taxable amount (what the batch files send in VLATXN: gross - taxable - tax), or the taxable amount is
simply left at the base and JD Edwards works the rest out. When **no** tax is left on the pay item (the GST set to
not recoverable too) the voucher goes with the exempt code, as one that charges no tax, and is warned of. Under
**code C** the tax amount is the GST and the provincial tax together: right for a tax area that holds the
provincial tax as a sales tax (BC, SK, MB); a Quebec area on code C must hold the QST so, or use code V with a
GST-only area as above. A company registered for the QST keeps it *Recoverable* (the department's set-up keeps a QST
treatment saved on GL accounts & tax, D-373) and gives Quebec an area that holds the GST and the QST.

## How the mapping works

### Formats

* **Dates** are E1 "Julian" dates **CYYDDD**: C = century (0 = 1900s, 1 = 2000s), YY = year, DDD = day of
  the year. 2026-10-09 → `126282`; 2024-12-31 → `124366`; 1999-12-31 → `099365` (written `99365`).
* **Amounts** use **implied decimals** by default ($5.50 → `550`; -$2,316.50 → `-231650`), rounded half away
  from zero. Setting *Amount format* switches to a decimal point (`5.50`). Currencies without decimals (JPY,
  KRW, …) are written in whole units. *Your JDE team must confirm which their load expects.*
* **Text** is cut to the column size (VLVINV 25, VLRMK / VNEXA / VNEXR 30), on one line, and written as it is:
  the Z-files are for a database loader, not Excel, so there is no spreadsheet apostrophe (it would be loaded
  into the table and the invoice number would no longer match). Do not open them in Excel to edit them. Files
  are UTF-8 without a byte-order mark.

### Tax coded to G/L accounts, gross amount or tax amounts (one way at a time)

E1 rejects a pay item whose gross amount and taxable / non-taxable / tax amounts disagree (codes B and U excepted:
their gross leaves out the use tax E1 accrues, J-08), so the setting *Amounts* chooses one of three ways (D-93):

* **Tax coded to G/L accounts** (the default for a new setup; a saved setup keeps its mode): AP Coder codes the
  tax itself, as an AP team that posts GST/HST to a GST receivable account and the other taxes to their own
  accounts does, and E1 computes none.
  * **F0911Z1** is AP Coder's stored GL distribution, line for line: the recoverable GST/HST and QST each on its own
    line to its tax account (GL accounts & tax), mapped to BU.Object.Subsidiary like any account (a tax line has no
    cost center: its business unit is the mapping's, or the default BU); a non-recoverable tax (seller-charged PST)
    and the half of the tax on meals not claimable stay in the expense lines. A tax account with no JDE account is
    held back with the usual *no JDE account* message.
  * **F0411Z1**: VLAG (VLACR) = the gross, VLATXA / VLATXN / VLSTAM blank, **VLTXA1 blank, VLEXR1 = E** (the code
    *when no tax is charged*): the voucher balances to the gross. Confirm with your JDE administrator that R04110ZA,
    with code E and no tax area, posts the G/L lines as sent (or whether VLEXR1 should be blank).
  * No tax area is asked, nor the meals rule of the gross mode (the claim is the tax line's own amount). In *match
    header* numbering each G/L line, tax lines included, is its own pay item with its own amount.
  * A **PO-matched** voucher with tax is held back: E1 takes its G/L lines from the receipts and posts no tax of its
    own, so the tax would go nowhere. Meals on a PO-matched voucher are held back too, as in the other modes.
  * **Self-assessed PST** is never accrued by E1 here (no code B): book it from AP Coder's Self-assessment report.
* **Gross only**: VLAG (or VLACR in a foreign currency). E1 calculates the tax from the tax area
  and explanation code. An invoice is held back when E1 would work out another tax than the one charged
  (JDE_GROSS_TAX, B-921): a line exempt or zero-rated, or tax charged at another rate than the area's on the gross.
* **Taxable / non-taxable / tax**: VLATXA (taxable), VLATXN (non-taxable = gross - taxable - tax) and
  VLSTAM (all Canadian tax charged); VLAG is blank (VLCTXA / VLCTXN / VLCTAM in a foreign currency, VLACR blank): E1
  works the gross out of them (J-08). A voucher whose PST E1 accrues (code B on an area that holds the PST, code U)
  sends VLAG too, as its three amounts no longer add up to the gross (below).
  E1 keeps the tax printed on the invoice. Under code V a tax the Tax setup leaves in the expense (the QST not
  recovered) is not in VLATXA / VLSTAM: it is in the G/L lines and so in VLATXN (D-210).

### Tax areas and explanation codes

The place of supply (the ship-to; with none printed, the province of the cost center the lines are coded to or your province from Settings → Review; only then the supplier province) picks the tax area (VLTXA1) and explanation
code (VLEXR1). The defaults are editable; **the tax area names are placeholders** for the customer's own
F4008 tax areas:

| Province | Tax area | Code | Distribution (F0911Z1) |
| --- | --- | --- | --- |
| ON, NB, NL, NS, PE (HST) | `ON-HST`, `NS-HST`, … | V | gross - HST |
| QC (GST + QST) | `QC-GSTQST` | V | gross - GST - QST |
| QC, the QST not recovered (Tax setup: added to the expense line) | your GST-only area | V | gross - GST (the QST stays in the expense lines, D-210) |
| BC, SK, MB (GST + seller-charged PST) | `BC-GSTPST`, … | C | gross - GST (the PST stays in the expense lines) |
| AB, NT, NU, YT (GST) | `AB-GST`, … | V | gross - GST |
| BC, SK, MB with no PST charged, every line owing it | same area | B (self-assessed PST) | gross - GST + the PST E1 accrues (J-34) |
| BC, SK, MB with no PST charged, every line PST-exempt | same area | E | gross (the GST on its own G/L line) |
| BC, SK, MB with no PST charged, every line PST-exempt, on an area that holds no PST (one shared with other provinces, B-3128) | same area | the map's V or C | gross - GST |
| The GST alone where the area holds more (BC, SK, MB every line PST-exempt; QC, the QST not due or kept in the expense, once F4008 says its area holds the QST; an HST province), a GST-only tax area set (D-368) | the GST-only tax area | V | gross - GST |
| BC, SK, MB with nothing charged, every line owing the PST, a use tax area set (D-362) | the province's use tax area | U (use tax) | gross + the PST E1 accrues (J-36) |
| An invoice all of meals (GST or HST alone), a meals tax area set for the province and loaded from F4008 with one rate line and 50% VAT Expense (D-372) | the meals tax area | V | gross - the half claimed (the other half, VLNRTA, inside the lines) |
| No tax charged | same area | E (exempt) | gross |
| Outside Canada | blank | blank | gross (a US sales tax is part of the expense lines) |

**The tax area must hold the taxes on the pay item** (B-3129): under V or C, a voucher is held back
(`JDE_TAX_AREA`) when its area holds a tax the pay item doesn't carry (the GST alone on an area that holds the QST or
the PST too: JD Edwards would share the tax amount out between them, J-39), or the pay item carries one the area
doesn't hold (a QST recovered on a GST-only area). What an area holds comes from JD Edwards' tax areas loaded on JD
Edwards files (F4008), else from the law and the tax map: an area shared by provinces holds the GST alone; one a single
province's supplies go to may be its GST-only area, so its PST or QST is checked only once F4008 is loaded (D-367).
Codes B and U are never held for it: their area's extra tax is the PST JD Edwards accrues. With a **GST-only tax
area** set on the tax areas card (D-368), a pay item of the GST alone goes there with code V instead of being held.
With JD Edwards' tax areas loaded, the card offers the areas that hold the GST alone, one click each into the box
(as it does the meals and PST use tax areas below; nothing is set until saved, D-383). On the review screen the hold
is `TAX_AREA_BY_HAND`: approved anyway with a reason (kept in the activity), as a holdback keyed by hand is, and keyed
in JD Edwards by hand; the keying sheet and the batch files still hold it (B-3144).

**The tax must be the area's rate on the invoice date** (D-371, J-63, T-01, T-14): under V or C with tax amounts, the
pay item's whole tax (a meals' half counted in) is checked against its area's rate of the taxable amount on the invoice
date, a cent a tax line and one more of rounding. A tax at the same area's rate before or after a rate change (Nova
Scotia's 15% on an invoice dated after 1 April 2025) is held (JDE_TAX_RATE) with words that say the rate was right
before the change: key it by hand with the Service/Tax date of the supply if the tax was due then, else ask the
supplier for a corrected invoice. On the review screen it is `TAX_RATE_BY_HAND`, approved anyway with a reason (a
deposit paid before the change, invoiced after it), never in a batch (B-3144). Only a change within a year of the invoice date counts so (B-3139): a rate of years
before is compared with the other areas, as below. A tax at the rate of another area of the tax map that holds the same taxes (13% HST
on goods delivered in Alberta, the GST alone on goods delivered in Ontario with no GST-only area set) is held too: check
the ship-to, or ask for a corrected invoice. A rate no area has (part of a PST, an odd rate) is a warning on the review
screen (JDE_TAX_AREA_MISMATCH) and a note on the sheet, the voucher sent as charged. Never checked: a credit, a
PO-matched voucher (Voucher Match says its rows' rate), codes B, U and E, a US company's voucher. With the gross amount
only, B-921's check holds it instead.

**Meals on a tax area that keeps half** (D-372, J-04, J-37, T-05): give a province a meals tax area in Settings → JD
Edwards E1 → tax areas (*Meals: a tax area that keeps half the tax*), one JD Edwards' tax areas (F4008, loaded on JD
Edwards files) hold with a single rate line and a VAT Expense line of 50%. An invoice whose every taxed line is a
meals line, its tax the GST or the HST alone, under code V, goes there: the tax amount is all the tax, VLNRTA (VLFNRT
in a foreign currency) 50% of the pay item's whole tax rounded once, as JD Edwards works it out (J-04: the half cent
rounded up, AP Coder's guess, since Oracle's page does not say how it rounds), the G/L lines the goods and that half:
each meals line its own half, the largest the cent or two the lines' halves added differ by (B-3172). Example: AB, 320.00
of meals + GST 16.00 on a meals area: VLATXA 320.00, VLATXN 0.00, VLSTAM 16.00, VLNRTA 8.00, F0911Z1 328.00; on the
keying sheet the meals area, tax 16.00, "328.00 + 8.00 = 336.00". A voluntary tip is in the non-taxable amount; a
service charge the bill taxes is a meals line, its half in VLNRTA. A mixed invoice, Quebec's meals (two taxes on the
area), the setting blank, or the area not loaded with that share: the half stays in the lines and the tax amount is
the claimable half, as before. The VLNRTA and VLFNRT columns are in the batch files only with the setting. The meals
area's rate of the tax on the invoice date must be the regular area's: one left at a rate before a change holds the
voucher (JDE_TAX_RATE, B-3145), rather than have JD Edwards work the tax out at the old rate.

A line marked **Exempt** or **Zero-rated** (its tax code, D-64) says so line by line in *match header* mode: its pay
item carries the exempt code (Settings → JD Edwards, default E) in VLEXR1, with no tax on it, and so does its G/L
line's VNEXR1 when the distribution's tax columns are on. The other lines keep the invoice's code. With one pay item
(*sequential*), the invoice's code is used for all of it, as before.

**Self-assessed PST** (a PST due and not charged by the vendor) is not in the voucher, unless E1 accrues it (code B on
an area that holds the PST, code U on a PST use tax area: both below): book it from AP Coder's **Self-assessment**
report (Month-end) by journal entry. An invoice whose explanation code already has E1 accrue the
use tax (B, the self-assessed code) must not be booked again from that report, or the PST is accrued twice: the dry
run says so on such a voucher, and once exported the Self-assessment report marks it "JD Edwards accrues this one
(its tax explanation code): don't book it again from this report". Code B accrues the PST on the whole voucher, so it
is used only when every line owes the PST: an invoice with some lines PST-exempt and others not is held back (B-922).
A voucher keyed with the exempt code whose PST is owed and not charged says so on the keying sheet, with the amount to
book from that report (B-3120).

**Code B on an area that holds the PST** (Oracle's B, J-33, J-34): the tax amount (VLSTAM) is the GST and the PST E1
accrues, the gross (VLAG, sent: the three amounts no longer add up to it, J-08) the goods and the GST, and the G/L
lines the goods and the PST, shared over the lines that owe it by their net amounts. The PST is the Self-assessment
report's: its rate on what the report says it is owed on. Example: BC, 2,360.00 + GST 118.00: VLAG 2,478.00, VLATXA
2,360.00, VLATXN 0.00, VLSTAM 283.20, F0911Z1 2,525.20; on the keying sheet "2,525.20 + 118.00 - 165.20 = 2,478.00".
With one pay item a line (*match header*), each pay item takes its line's share. On a GST-only area shared by provinces
(the prototype's) E1 accrues nothing, and the voucher is keyed as before (B-2343). With the tax coded to G/L accounts
there is no code B; a PO-matched voucher's tax is worked out by Voucher Match on its rows.

**Code U for a PST self-assessed** (D-362, J-35, J-36): give a PST province a tax area that holds its PST alone in
Settings → JD Edwards E1 → tax areas (*PST not charged: accrued by JD Edwards*), and a supply there charged nothing,
the PST owed on every line, goes with the use tax code on it: the gross and the taxable amount the goods, the tax
amount the PST, the G/L lines the goods and the PST, and the Self-assessment report says JD Edwards accrues it.
Example: BC, 4,120.00: VLAG 4,120.00, VLATXA 4,120.00, VLATXN 0.00, VLSTAM 288.40, F0911Z1 4,408.40; on the keying
sheet "4,408.40 + 0.00 - 288.40 = 4,120.00". With no area set (the default) it goes with the exempt code, as before,
and the keying sheet says the PST owed and not charged, to book from the Self-assessment report (B-3120).

### Why the distribution balances (and when it does not)

The explanation code decides which part of the tax E1 posts by itself (through the tax AAIs) and which
part must already be in the G/L distribution:

* **V** (VAT): all the tax is recoverable and posted by E1 → distribution = gross - tax.
* **C** (VAT + sales tax): GST/HST posted by E1, PST expensed → distribution = gross - GST/HST, PST inside.
* **B** (VAT + use tax): GST/HST posted by E1, the PST accrued by E1 → distribution = gross - GST/HST + the PST
  accrued (on an area that holds the PST; on a GST-only area E1 accrues none: gross - GST/HST).
* **U** (use tax, a PST self-assessed with nothing charged, D-362): the PST accrued by E1 → distribution = gross + the
  PST accrued.
* **E** / blank: no tax handling → distribution = gross.

AP Coder's own GL distribution has the same structure: recoverable taxes (Tax setup → *Recoverable*) are
separate lines, non-recoverable taxes are added to the expense lines or to their own expense line. The
F0911Z1 lines are **AP Coder's distribution without the recoverable-tax lines**, and the check is

    sum(F0911Z1 amounts) = gross - (tax charged of the types the code recovers) + (the PST E1 accrues)

A difference means AP Coder's Tax setup and the E1 code disagree (e.g. PST set up as recoverable but the
province uses code C): E1 would post the PST twice or not at all, so the invoice is left out with an
*unbalanced* message until one of them is fixed. We check against the gross minus the tax the code
recovers, rather than against the gross itself, because under V / C / B E1 adds the recoverable tax line
itself; balancing to the gross would post that tax twice.

**Code V and a tax left in the expense (D-210).** Code V has E1 post every tax on the pay item as recoverable. A
tax the Tax setup does not recover (*add to the expense line*, or its own expense account: the QST of a company
that claims the GST only) is therefore left off the pay item: VLATXA and VLSTAM hold the recovered taxes alone, the
other tax stays in the G/L lines and in VLATXN, and the check is still gross = distribution + the tax E1 posts. The
province's tax area must then be one with the recovered taxes only (a GST-only area for Quebec). With the gross
amount only E1 would work the GST out of an amount that holds the QST, so such an invoice is held back
(JDE_GROSS_TAX): send tax amounts, or code the tax to G/L accounts. Codes C and B are as before: the provincial tax
is the area's sales tax, in VLSTAM. The other way round is still held as *unbalanced*: a tax the Tax setup recovers
under a code that leaves it in the expense.

### Accounts: GL code → BU.Object.Subsidiary

Each distribution line's GL code (and cost center) is looked up in the mapping table:

1. a row with the same GL code **and** cost center;
2. else a row with the GL code and a blank cost center;
3. else the **default rule** (if on): BU = the line's cost center (or the *Default BU* when the line has none,
   or always when "BU = the line's cost center" is off), Object = the GL code, Subsidiary blank. **A GL code
   with a dot is split** (D-209): `6420.2210` is object `6420`, subsidiary `2210`, so a chart whose accounts are
   `object.subsidiary` needs no mapping row for each.

A row with a blank BU or object is completed by the default rule, so a mapping can change just the object.
A line that finds no account is *unmapped*: the invoice is left out. With *Account* = one field, AP Coder
writes VNAM = `2` and VNANI = `BU.OBJ.SUB` (`CC400.6010`, `100.6010.01`); with separate columns it writes
VNMCU, VNOBJ, VNSUB. A CSV / Excel mapping is imported with the columns *GL code, Cost center, BU, Object,
Subsidiary* (and optionally *Subledger, Subledger type*).

### Line numbering

Oracle's notes say the F0911Z1 line number (VNEDLN) must match the F0411Z1 line (VLEDLN); most loads
number the G/L lines 1, 2, 3 under pay item 1. The setting *Line numbering* offers both:

* **Sequential** (default): one pay item (VLEDLN = 1) and the G/L lines numbered 1, 2, 3, ….
* **Match header**: one pay item **per G/L line**, with VLEDLN = VNEDLN = 1, 2, 3, …. Each pay item's gross
  is its line plus its share of the recoverable tax (split by net amount, to the cent; the pay items add up
  to the invoice). Use it when the E1 edits insist on matching numbers.

### Currencies

The domestic currency (default CAD) gives VLCRRM = `D`; any other currency gives VLCRRM = `F`, VLCRCD = the
currency and the amounts in the foreign columns (VLACR, and VNACR on the lines; VLAG / VNAA blank: E1
converts them). VLCRR is the rate from Settings → Review → *Exchange rates* when there is one, else blank
(E1 then uses its exchange-rate table for the G/L date). Those rates are CAD per unit: with a domestic currency
other than CAD, VLCRR is the rate across CAD (USD books, a CAD invoice at USD 1.37: 0.729927), and blank without
a rate for the domestic currency. A currency not in *Currencies set up in E1* blocks the invoice.

### Credit notes

Credit notes are vouchers with negative amounts (VLAG, VNAA). Their due date is the invoice date. An
optional *Credit note document type* replaces VLDCT / VNDCT for them.

### PO-matched vouchers

With *PO-matched vouchers* on, an invoice with a PO number is written as a pay item **without F0911Z1
lines**, to be matched to the PO receipts in E1 (the match supplies the accounts). The F0411Z1 rows carry
VLPO, VLPDCT (`OP`) and VLPKCO, plus the configurable **extra columns** (default `VLATFLG`, `VLPSTE`, blank
values) for the customer's matching automation. A third file, `F0411Z1T.csv`, lists the invoice lines to
match. **Both the extra columns and the match file are unconfirmed**: E1's standard Z-file upload does not
match receipts by itself, so the JDE team must say how they want PO invoices (a custom match program, P4314
by hand, or an orchestration; see below). Invoices without a PO still get their G/L lines.

Typed by hand from the **keying sheet** instead (D-264, D-265), each PO-matched voucher has its Voucher Match rows
(P0411): a row per PO line billed, the amount matched before tax, each row's Tax Y/N, explanation code and tax area
from what the invoice charges on its line. JD Edwards works the tax out of the rows, so the check line is *amounts
matched + the tax on the rows = gross*: code V recovers what the area holds, code C keeps the PST as the area's sales
tax, code B accrues the PST not charged on top, a line charged nothing is Tax N. A PST or QST kept in the expense
that the area does not hold (a GST-only area) is a line of its own on the PO line's account, Tax N; a charge the PO
has no line for (freight, a fuel surcharge) is held, or a line of its own on the account of *Charges not on the
purchase order*. What can't be keyed so is on the "Not ready" sheet with why.

**Subcontracts' progress billings** (order type OS and your own typed in *Order types of subcontracts (retainage)*,
D-273, D-274; off until the JD Edwards team confirms them: *Subcontract progress billings* in Settings). Report 6 (F4311) is queried for JD Edwards' OP and OS and your
company's own order types that invoices bill, joined to its order header (F4301) for the retainage percent (*Retainage
%*, PHPCRT, Percent - Retainage; also read as PDPCRT, "Retention %", "Holdback %", PCRT; never the Retainage Rule
PDRTNR, a code), its retainage flag (*Retainage Flag*, PHRETI: JD Edwards only shows it, so it makes no order a
subcontract, D-363; a flagged order with no percent loaded is PO_RETAINAGE_UNKNOWN, its voucher held for a person)
and its hold code (*Order Hold*, PHHOLD: an order
on hold is PO_ON_HOLD). Card 6 closes the open orders of its file's companies and order types that the file doesn't
list only when you tick "This file is the whole pull" (its preview says how many), as a pull too big for one file
(an export's row limit) loads one part at a time. Load all, with every part, closes them; a line the file marks
closed (next status 999) or cancelled is closed either way (D-344).
A progress billing (a G702-style application for payment, or an invoice with "Less
holdback 10%" under its subtotal) is read for its work this period, before and to date, its holdback and its amount
due; its line bills the subcontract's line it resembles, else the only one open for its amount (a lump sum, matched
by amount: Quantity Matched empty). Each row's **Retained Amount** is the holdback the invoice prints (its line's
percent of the amount matched when they agree; a holdback other than the subcontract's percent is warned, with what
the subcontract's would retain), and the check line is *amounts matched − retained + the tax on the rows = the amount
due*. The tax is worked out on the whole amount matched (the holdback in it, as most Canadian billings charge the
GST) or on it less the retained, as Voucher Match's Retainage tab says (*Tax on a subcontract row that retains a
holdback*); a billing charged the other way is held, so is a **holdback release** (it pays out a retainage JD Edwards
releases itself) and any billing holding back while the setting is off. The work billed before is compared with
what JD Edwards had vouchered on the lines (and AP Coder's invoices not in it yet): said when they differ. A billing
holding something back on a standard voucher (PO-matched vouchers off, or no PO) is never keyed at its total before
the holdback, which would pay the supplier the holdback too: the review screen says it is keyed by hand
(`HOLDBACK_BY_HAND`, approved only anyway, with a reason) and the keying sheet and batch files hold it (B-2945, D-323).
The batch files can't carry a Retained Amount yet (F0411Z1T has none until the JD Edwards team confirms how): a
PO-matched billing that holds something back is held from them, their dry run and the API ("retains 4,500.00: the
batch files can't carry the Retained Amount yet …: key it from the keying sheet"), and keyed from the keying sheet
with its Retained Amount (B-2950).

**Receipts (3-way, D-281).** With *Match to* set to receipts, what a PO line received is checked: from JD Edwards'
receivers (F43121) when they are loaded, else the order line's Quantity Received (PDUREC). A query of F43121 gives
its match type (MATC), order (DOCO, DCTO, KCOO, SFXO), line (LNID), number of lines (NLIN), receipt document (DOC,
DCT, KCO), quantity and amount received (UREC, AREC), what is open (UOPN, AOPN), the date received (RCDJ), the
supplier's invoice (VINV), the unit cost (PRRC), the currency (CRCD) and the date updated (UPMJ), titled by field or
by the data dictionary. Rows of match type 1 are receipts, type 4 reversed receipts taken off their line; the
others (a voucher's match) are left out. Each row is kept by F43121's key (J-29), so loading a pull again replaces
its rows, and a file lacking a field of the key (MATC, DOCO, DCTO, KCOO, SFXO, LNID, NLIN, DOC) is refused (B-3125).
A change order's receipts (suffix 001) count only for its own lines. A line ordered by amount (no quantity, or a
quantity of 1 its receipts give by amount) is compared by the amount received, within the *amount tolerance* of the
Purchase orders page (1.00 by default; it is also how far a line's amount may be above its quantity at the PO price,
beside 2%); AREC is in the company's own currency, so on an order in another currency such a line is checked by the
order line's Quantity Received as before. They are loaded on **Setup → JD Edwards files**, card 10 (*Receipts*: check
the file, then Load; a receipt loaded again replaces itself, the others are kept), as a sheet of the one workbook
(Load all, after the PO lines), and by `jde import` (`F43121_*.csv`, table `receivers`); the loader is
`coding/receipts.py` `load_receivers`.

**A change order's lines (B-3141).** A line of an order is its order suffix (SFXO) and its line number (J-29): a
change order's line 1.000 (suffix 001) is another line than the order's own line 1.000 (suffix 000). Each Voucher
Match row keeps its PO line's suffix, and an approved invoice's kept match is counted on that very line. The keying
sheet's Voucher Match block has a **Sfx** column after Order Co (`001` for the change order's rows, `000` for the
order's own) and F0411Z1T an SFXO column after KCOO, each only when a row of the voucher (of the batch) is a change
order's: an order of its own lines alone is keyed as before.

### PO numbers longer than 8 characters

VLPO holds 8 characters, and vendors often print longer POs (`4500078813`, `MNT-2026-028`). Sent as a
reference (*Send the PO number as a reference*, not PO-matched), such a PO does not hold the invoice back
and the clerk does not change what is printed: the voucher goes out with VLPO, VLPDCT and VLPKCO blank, the
PO is kept in AP Coder (the invoice, its exports and reports), and VLRMK reads `AP Coder #<id> PO <number>`
when that fits in its 30 characters. The review screen warns: "JD Edwards' PO field holds 8 characters: this
PO number is kept in AP Coder and not sent". With *PO-matched vouchers* on, the PO is E1's order number the
voucher is matched to, so one longer than 8 still holds the invoice back (D-87), unless it matched an order ("PO#
41105" for order 41105): VLPO then sends the order's number, as the keying sheet keys it, and that is what must fit
(B-2921, B-2951).

## Checks before export (`jde.validate`)

Blocking problems, per invoice:

* no supplier address number (AN8), or one that is not digits (up to 8);
* invoice number missing or longer than 25 characters; with *PO-matched vouchers* on, a PO number longer
  than 8 (E1's order number can't be one; see *PO numbers longer than 8 characters*);
* no invoice date;
* a distribution line whose GL code (+ cost center) has no JDE account, or an account too long (BU 12,
  object 6, subsidiary 8);
* the GL distribution does not add up to the invoice total, or is *unbalanced* for the tax code (above);
* the GST/HST charged at two rates (lines supplied in two provinces: GST on some, HST on others, or the HST at 13% and 15%):
  a pay item has one tax area, so it is two pay items; held (JDE_TAX_AREA), the reason spelling out each pay item to
  key by hand (tax area, taxable and tax amounts, its lines). Two provinces of one federal rate (Alberta and British
  Columbia) cannot be told from the lines and are not held (B-2152);
* currency not set up; province unknown while Canadian tax was charged; a tax code AP Coder cannot balance;
* a tax area that doesn't hold the pay item's taxes (JDE_TAX_AREA, B-3129), or a tax at the rate of the same area on
  another date or of another area (JDE_TAX_RATE, D-371); the first two are keyed by hand, approved anyway with a
  reason on the review screen (TAX_AREA_BY_HAND, TAX_RATE_BY_HAND, B-3144);
* **duplicates**: the same supplier (address number, or vendor name) and invoice number (compared the way
  people mean them: `INV-00123` = `#123`) twice in the batch, already in a live export batch, or in the
  imported ERP invoice register (Exports → *Invoices already in the ERP*). A credit note does not duplicate
  the invoice it reverses. E1's own duplicate-invoice edit (processing option: H = error, I = warning)
  remains the last word.

Settings problems (company not 5 digits, user ID missing or over 10 characters, batch prefix over 9, a
document type that is not 2 characters, a domestic currency that is not a 3-letter code) stop the whole export.

## F0411Z1: voucher pay items

| Column | Value | Notes |
| --- | --- | --- |
| VLEDUS | User ID (setting, ≤10) | key |
| VLEDBT | Batch prefix + AP Coder batch number, then `-` and a 4-character code of the batch as room allows (≤15, D-182) | key; one per export batch |
| VLEDTN | `APC` + AP Coder invoice number, `-` and an 8-character code of the invoice (≤22, D-182) | key; unique per invoice, in any data folder and after a restore |
| VLEDLN | 1 (or 1, 2, 3 … in *match header* mode) | key |
| VLEDSP | `0` | not yet processed |
| VLEDTC | `A` | add |
| VLEDTR | `V` | voucher |
| VLDCT | Document type (default `PV`; credit note type if set; a subcontract's progress billing's type if set, D-379) | blank lets E1 default it |
| VLCO | Company, zero-padded to 5 | |
| VLMCU | Header business unit (setting) | optional |
| VLAN8 | Supplier address number | vendor master ERP ID / override |
| VLVINV | Invoice number (≤25) | |
| VLDIVJ | Invoice date (Julian) | |
| VLDGJ | G/L date: invoice date (default) or the export day | |
| VLDSVJ | Tax date = invoice date | |
| VLAG | Gross amount | *gross* mode, domestic; with tax amounts, only on a voucher whose PST E1 accrues (B, U) |
| VLATXA | Taxable amount | *tax amounts* mode, domestic |
| VLATXN | Non-taxable amount | *tax amounts* mode, domestic |
| VLSTAM | Tax amount (all Canadian tax charged) | *tax amounts* mode, domestic |
| VLNRTA | The share of the tax not recoverable: on a meals tax area, 50% of the pay item's whole tax (D-372, B-3172) | only with meals tax areas set; domestic |
| VLTXA1 | Tax area | province table |
| VLEXR1 | Tax explanation code (V, C, B, U, E) | province table / self-assessed / use tax area / exempt |
| VLCRRM | `D` domestic, `F` foreign | |
| VLCRCD | Currency code | |
| VLCRR | Exchange rate | only when set in AP Coder |
| VLACR | Foreign gross amount | *gross* mode, foreign; with tax amounts, as VLAG |
| VLCTXA | Foreign taxable amount | *tax amounts* mode, foreign |
| VLCTXN | Foreign non-taxable amount | *tax amounts* mode, foreign |
| VLCTAM | Foreign tax amount | *tax amounts* mode, foreign |
| VLFNRT | Foreign share not recoverable (as VLNRTA) | only with meals tax areas set; foreign |
| VLPTC | Payment terms code: a company of the group's, the intercompany terms code if set (D-377); else the printed terms' code in the payment terms table, else the default code (blank on a credit memo) | blank: the supplier's terms (D-91) |
| VLDDJ | Due date (Julian): printed or worked out; the invoice date for a credit | setting can leave it blank |
| VLPST | Pay status (default `A`) | |
| VLPO | PO number (≤8): a PO-matched voucher's, its order's number as the purchase orders loaded give it (as the keying sheet keys it, not as typed: `40917` for `PO-40917`, B-2921); else as typed | as a reference, or for PO-matched vouchers; blank when the PO is longer (D-87) |
| VLPDCT | PO document type: a PO-matched voucher's, its order's as the purchase orders loaded give it (as the keying sheet keys it, D-284); else Settings' (default `OP`) | with VLPO |
| VLPKCO | PO company: likewise its order's; else Settings' (default: the company) | with VLPO |
| VLRMK | `AP Coder #<id>`, or with *Remarks* = as typed by hand the first line's remark (D-210); plus `PO <number>` for a PO too long for VLPO when it fits in 30 characters | remark |
| VLGLBA | G/L bank account of the invoice's *Pay from* account | **unconfirmed**; only when mapped (below) |
| VLGLC | The supplier's own G/L offset class, as the supplier list loaded on JD Edwards files gives it (F0401 APC); blank when it gives none, and a VLGLC typed in the extra columns is left out (D-378, B-3143) | only with *Send each supplier's own G/L offset class* ticked |
| *extra* | e.g. VLATFLG, VLPSTE | **unconfirmed**; only in PO-matched mode |

**VLGLBA (G/L bank account).** Each approved invoice records *Pay from*, the company bank account that pays it
(GL accounts & tax → Bank accounts, D-66). E1 keeps the bank account of a voucher in GLBA as its *short account ID*,
which AP Coder does not know, so the column is a mapped setting: Settings → JD Edwards E1 → *G/L bank account (VLGLBA)
per Pay from account*, one box for each bank account in use (the code's case does not matter). With every box blank
(the default) F0411Z1 has no VLGLBA column and E1 takes the bank from the AAI PB, as before. Once any box is filled, a
voucher whose account has none gets a blank VLGLBA, and the dry run and the batch's README.txt list it to check before
loading (B-684). The bank account's own cash GL is *not* used as a default: it maps to BU.Object.Subsidiary (as the
distribution lines are written), which is not the short account ID GLBA holds, and a wrong bank is worse than E1's
default. Confirm with the JDE team whether R04110ZA keeps a VLGLBA it is given.

**A group of companies (D-301).** With report 9's companies loaded (two or more), Settings → JD Edwards E1 has a card
*Each company's own*: a row per company for its open G/L period, its Default BU, its header business unit (VLMCU)
and its VLGLBA for each bank account. An invoice is keyed with its company's own values; a box left blank takes the
single value above, so a company with none of its own, and a one-company setup, is keyed as before. A company's open
period is both days together (either day given, the other blank means no start or no end).

**VLPTC (payment terms).** Settings → JD Edwards E1 → *Payment terms → JD Edwards code* maps the terms printed on an
invoice to the company's payment terms code (P0014 / F0014, up to 3 characters), by what the terms mean, as AP Coder
reads them (`coding/terms.py`): "Net 30", "30 days", "N30" and "Payable dans les 30 jours" are all *Net 30*;
"2/10 Net 30" and "2% 10 days, net 30" are *2/10 Net 30*; EOM, prox and "Due on receipt" have rows of their own. A
second field gives a default code for terms not in the table. The voucher gets the table's code, else the default,
else a blank VLPTC (E1 takes the supplier's own terms from the supplier master, as before). The table opens with
example rows (Net 30 → N30, 2/10 Net 30 → 210…) that are *not used until the pilot tester saves the table*: check
each against your JD Edwards codes first. Once the table has rows and no default is set, an invoice whose terms
have no code gets a note on the review screen (JDE_TERMS_NO_CODE: "Payment terms 2/10 Net 45 have no JD Edwards
code…"), which holds nothing back, bulk approval included; terms AP Coder can't read are said by TERMS_NOT_FOUND
instead. A credit memo is sent with a blank VLPTC, as its due date is not sent: a code can carry a discount (2/10
Net 30) that E1 would work out on the credit. Confirm with the JDE administrator whether your credit memos should
carry a terms code instead. The review screen's voucher
block and the note under *Payment terms* show the code sent, and the dry run lists each voucher's
`payment terms Net 30 -> N30`. Whether VLDDJ (the due date, sent by default) or VLPTC wins when both are given is
up to R04110ZA's processing options: confirm it with the JDE team.

**The companies of the group (D-377, D-378).** JD Edwards files' supplier list marks the companies of the group by
the G/L offset classes or search types typed on its card (D-353). Two settings act on the mark, each blank or off by
default (the files as before):

* *Payment terms code of the companies of the group* (Settings → JD Edwards E1 → More fields): type the code your
  intercompany vouchers take in F0014 (up to 3 characters). A marked supplier's voucher goes with it whatever its
  invoice prints, a credit memo still with none; the keying sheet's Payment terms is that code, with a note saying
  why and what the printed terms would have given. Blank: their terms as any supplier's.
* *Send each supplier's own G/L offset class (VLGLC)* (More fields): tick it only once the JD Edwards team says
  R04110ZA does not take a blank VLGLC from the supplier master (the worksheet asks). Each voucher then carries its
  supplier's own class (`ZIC` for a made-up company of the group), blank for a supplier with none: never a value
  typed in Settings. The keying sheet types none: Standard Voucher Entry takes the supplier's own.

Whether the GST/HST is due between two companies of the group is the closely related election's (GL accounts & tax →
Closely related election, T-16): the marked suppliers are offered there to tick, never put in the list alone (D-380).

**A subcontract's progress billing (D-379).** *Progress billing document type* (More fields; blank: the document
type) is the type Voucher Match gives a subcontract's progress billing (P4314's processing option, J-13): an invoice
read as a progress billing, or whose kept voucher match keys a row of a subcontract, goes with it in VLDCT and every
G/L line's VNDCT, and the keying sheet's Document type says it. A credit takes the credit note type first.

**Pay status (D-381).** Any status but P: AP Coder sends no payment, so a voucher loaded as paid would never be paid.
Settings refuse P, which stops every export.

**A supplier's own terms code (F0014, D-302).** With JD Edwards' payment terms loaded (JD Edwards files, card 7), a
supplier's code counts as JD Edwards works it out, for an invoice that prints no terms AP Coder reads: its discount
and net days; a fixed due date (*Due Date*, PNDDJ) alone; a proximate date (*Prox Date Month* and *Day*, PNPXDM and
PNPXDD) of a day of the next month (month 1) or of the invoice's month (month 0: a day that has come by the invoice
date is the next month's), with a discount from the invoice date or not, or the end of the invoice's month (month 0,
day 31) without one (B-3076); and split payments (*Number of Split Payments* and *Days To Pay Aging*, PNNSP and
PNDTPA): the due date is the first's, the review screen lists each. A blank code is the terms of a supplier with no
code of its own (B-3075). Any other rule (a proximate date of a later month, a fixed date with net days or a
discount, a proximate date with net days, two rules together, a date that isn't one) and a code not in the table (an
advanced payment term, F00141 and its due date rules F00142, which AP Coder does not read) is said, never guessed:
the invoice is due by the days to pay in Settings → Review and says "JD Edwards terms code X: rule not supported
(...), check the due date" (JDE_TERMS_UNSUPPORTED). The card and its load list each code as it is worked out. These
due dates are AP Coder's own (the review queue, the discounts, overdue): VLDDJ is still sent only from what the
invoice prints.

## F0911Z1: G/L distribution lines

| Column | Value | Notes |
| --- | --- | --- |
| VNEDUS, VNEDBT, VNEDTN | as the pay item | keys |
| VNEDLN | 1, 2, 3 … | see *Line numbering* (**unconfirmed**) |
| VNEDSP, VNEDTC, VNEDTR | `0`, `A`, `V` | as the pay item |
| VNCO | Company | |
| VNDGJ | G/L date (Julian) | as the pay item |
| VNDCT | Document type | as the pay item, always (a progress billing's too: J-20) |
| VNAM | `2` | account format BU.Obj.Sub (one-field mode) |
| VNANI | `BU.OBJ.SUB` | one-field mode |
| VNMCU, VNOBJ, VNSUB | BU, object, subsidiary | separate-columns mode |
| VNSBL, VNSBLT | Subledger, subledger type | the line's own when its account's posting edit code is L, or S once AP may post to S (from the PO line, the past coding or typed, D-268, B-3142), else optional, from the mapping row |
| VNU | Units | the line's own when its account's posting edit code is U (the line's quantity, or typed, D-268); else blank |
| VNLT | `AA` | actual amounts ledger |
| VNAA | Amount | domestic |
| VNCRCD | Currency code | |
| VNACR | Foreign amount | foreign currency |
| VNEXA | Line description (≤30) | |
| VNEXR | Invoice number (≤30), or with *Remarks* = as typed by hand the line's remark (≤30, D-210) | remark: *Explanation -Remark-* on E1's G/L distribution |
| VNTXA1, VNEXR1 | Tax area and code | optional (setting) |

## F0411Z1T: PO match lines (unconfirmed)

EDUS, EDBT, EDTN, EDLN (the pay item), DOCO (PO number), DCTO (PO type), KCOO (PO company), SFXO (the PO line's
order suffix: only in a batch with a change order's row, its suffix not 000; blank on the order's own rows, B-3141),
LNID, LITM (blank: AP
Coder does not know the item number), DSC1 (description), UORG (quantity) and PRRC (unit price) written with a
decimal point, AEXP (amount, in the amount format), CRCD (currency) and SBL, SBLT (the line's subledger and its type,
D-268; blank for most lines). A row for each invoice line: DOCO, DCTO and KCOO as VLPO, VLPDCT and VLPKCO (the
order's number, type and company as the keying sheet keys them, D-284), and LNID the own number of the PO line the
keying sheet matches it to (D-264), as JD Edwards shows it, with its decimal point like UORG and PRRC (`12.000`; E1
stores it as 12000), blank for a line on no PO line (a charge keyed on an account of its own, D-265). When the PO's
lines are not loaded (no match to give), DOCO is the PO as typed, DCTO and KCOO Settings' and LNID the invoice's line
number (1, 2, 3: *not* a PO line), as before.

## Test import checklist (for the pilot tester's IT)

For the pilot's parallel week (D-145) the batches go to a **JDE test environment first** (PY, or a CRP with a
copy of production's setup), never to production. Production write access comes after the company's security
review (and a penetration test if IT requires one); there AP Coder's batches go in pending, and AP approves and posts each one in E1, so
E1's batch approval keeps a person's final check. One page for the person at IT who loads them; tick each box and
send the answers in the last step back to the pilot tester. Where E1 is set up its own way at your company, your
JDE administrator's word wins over this page.

**Before the first batch**

- [ ] The test environment has the company, the suppliers (address numbers, AN8) and the accounts (BU.Object.Sub)
      the batch uses. A supplier or account missing there fails the load, not AP Coder.
- [ ] The pilot tester has filled Settings → JD Edwards E1 with your answers (or imported your worksheet).
- [ ] You have the batch's ZIP from AP Coder (Exports → *JD Edwards E1*): `F0411Z1.csv`, `F0911Z1.csv`,
      `README.txt` (batch number VLEDBT, user VLEDUS, voucher count and totals) and `DRY_RUN.txt` (each voucher's
      pay items and G/L lines, and why any invoice was left out).

**1. Load the Z-file batch**

- [ ] Load `F0411Z1.csv` into **F0411Z1** (voucher pay items) and `F0911Z1.csv` into **F0911Z1** (G/L lines) of the
      test environment's business data, with a table conversion or your database's import tool. The header row
      holds the tables' column names; each row is new (VLEDTC/VNEDTC = A), unprocessed (VLEDSP/VNEDSP = 0).
- [ ] Amounts and line numbers as the README says: implied decimals (5.50 written 550) or a decimal point, and the
      line numbers VLEDLN/VNEDLN as written (a direct table load may need 1000 for line 1; confirm with your JDE
      administrator). Business units may need right-justifying in 12 characters on a direct database load.
- [ ] Count the rows loaded: they must equal the README's counts for F0411Z1 and F0911Z1.
- [ ] With the tax coded to G/L accounts (D-93): R04110ZA with code E and no tax area posts our G/L lines as sent
      (the tax lines to the tax accounts, nothing worked out again): confirm with your JDE administrator.

**2. Run the Voucher Batch Processor, R04110ZA**

- [ ] Run **R04110ZA** for the batch's user and batch number (data selection on VLEDUS and VLEDBT), with a version
      copied for the pilot (for example from ZJDE0001; confirm with your JDE administrator which version to use).
- [ ] Its processing options to check before running (the tab names differ between releases: confirm with your JDE
      administrator):
      - **Mode: proof first.** Run in proof mode, read the report, then run the same version in final mode.
      - **The G/L date**: AP Coder sends VLDGJ/VNDGJ (the invoice date, or the export day, per Settings → JD
        Edwards E1); check the version keeps the date it is given, and that the test environment's period for that
        date is open.
      - **Tax**: whether the version (and the Voucher Master Business Function version it calls, P0400047) works the
        tax out again from the tax area and explanation code (VLTXA1, VLEXR1) or keeps the amounts sent. AP Coder
        sends the gross only, or the taxable and tax amounts (the gross with them only under codes B and U, whose
        gross leaves out the use tax: see "Tax coded to G/L accounts, gross amount or tax amounts").
      - **Duplicate invoice check**: the P0400047 version's duplicate-invoice edit (a warning or an error), so a
        voucher already entered by AP in the test environment is caught.
      - **Batch approval and purge**: whether the batch is created approved or pending, and whether processed
        Z-rows are purged (keep them for the first tests: you compare them below).
- [ ] Final mode marks each Z-row processed (VLEDSP = 1). A row left at 0 has an error.

**3. Compare after the run**

- [ ] **Vouchers created**: as many as the README says, one per AP Coder invoice; each voucher's supplier (AN8) and
      invoice number (VINV) as in `DRY_RUN.txt`.
- [ ] **The batch total**: the voucher batch's total in Review Vouchers / batch review (P0011) equals the README's
      total for each currency.
- [ ] **The tax**: each voucher's tax amount, tax area and explanation code against `DRY_RUN.txt`; a difference of
      a cent or more means E1 worked the tax out differently: say which vouchers.
- [ ] **The account distribution**: each voucher's G/L lines (account BU.Obj.Sub and amount) against `F0911Z1.csv`;
      recoverable GST/HST/QST is posted by E1 from its tax rules (AAIs), so those lines are E1's own (with the tax
      coded to G/L accounts they are in `F0911Z1.csv` like the others).
- [ ] **Error messages**: every message of the R04110ZA report and of the Employee Work Center (P01131) for the
      batch, and any row still unprocessed in Batch Voucher Revisions (P0411Z1).

**4. Report back to us**

Send the pilot tester, who passes it on to the company's AP Coder developer (no supplier names or amounts needed):

- the batch number, the R04110ZA version and mode, and whether proof and final ran clean;
- vouchers created against the README's count; the batch total against the README's; the vouchers whose tax or
  account distribution differed, by AP Coder number (VLEDTN = APC + the AP Coder invoice number);
- each error message as E1 wrote it (the text, not a screenshot of the whole screen), with its voucher;
- your answers to anything above marked "confirm with your JDE administrator".

Then, for the pilot's score (`pilot-score`), export the vouchers of the same days: in the parallel week from
production, what AP posted (AP Coder's own are in the test environment); in the live weeks, what AP posted after
review: **F0411** with RPAN8, RPVINV, RPDIVJ, RPAG, RPSTAM, RPCRCD, RPDDJ,
RPDOC, RPDCT, RPKCO, RPSFX, RPSFXE, RPDCTA, RPVOD (RPTXA1 and RPEXR1 if you can; RPACR and RPCTAM when there are
foreign-currency vouchers) and **F0911** with GLDOC, GLDCT, GLKCO, GLANI (or GLMCU, GLOBJ, GLSUB), GLAA, GLEXA, GLLT (GLACR for foreign
currency). Keep RPDOC and RPSFX: without them a voucher entered twice, or a credit memo with the invoice's number,
can only be told apart by its date and sign, and the report says so. RPSFXE, RPDCTA and RPVOD tell a voucher
voided or changed after posting, read as *Invoices already in JD Edwards* reads them (D-347); a list without RPSFXE
whose rows adjust or repeat a pay item says so when it is loaded (B-3151). Without RPACR and RPCTAM a foreign voucher's
gross and tax are in CAD and are not compared. CSV or Excel (a large export as CSV: an Excel file over 20 MB once
unzipped is not opened); E1's Julian dates (0 for no date) and implied decimals are read as they are (add
`--implied-decimals` for amounts without a decimal point). The pilot tester runs, where AP Coder runs (the pilot
computer, or the company server):

```
python -m ap_coder pilot-score --vouchers F0411.xlsx --distribution F0911.xlsx
```

It writes `pilot_score.md` and `pilot_score_differences.csv` into the data folder's `pilot_score` folder; these
stay in the data folder. Insights shows the headline figures.

## Open questions for the JDE team

Every question here is in the worksheet (Settings → JD Edwards E1 → *Download the worksheet*, with *Show JD Edwards
settings* on in Settings → About); a test checks that each one stays covered.

* Company numbers, the business units for the header (VLMCU) and lines, and the PO company.
* Document type for imported vouchers (PV or a custom one), credit notes, and the **P0400047 version** run by
  R04110ZA (its processing options: tax recalculation, duplicate-invoice edit H/I, default G/L date, …).
* Tax areas and codes per province, and how the AAIs post GST, HST, QST and PST (the C and B codes in particular).
* Implied decimals or decimal points; gross only or taxable / tax; VNEDLN numbering; whether the line numbers
  VLEDLN / VNEDLN, written 1, 2, 3, load as written (E1 shows EDLN with display decimals: a direct table load
  may read 1 as 0.001 and need 1000, a table conversion does not).
* Account mapping and subledgers; whether BUs must be right-justified (E1 stores MCU right-aligned in 12
  characters; a database load may need the padding, a table conversion does it).
* Batch numbering and the user R04110ZA is run for; whether a batch should be limited in size.
* The PO path: matched in E1 by hand, by a custom program reading the match file, or through an orchestration;
  the automation columns of the pay item.
* Exchange rates: E1's table (VLCRR blank) or AP Coder's.
* Vouchers revised after posting, for the voucher list (D-347): whether a voucher's own A/P ledger row (F0411) keeps
  its old gross when the gross is changed, the PE row holding the change, or takes the new gross (Oracle's guide
  says which for a void only: the own row goes to 0.00); and which code the Void Flag (RPVOD) holds on a void.
  Until then a changed gross is the rows added up, unless that gives the bill the other sign than its own row; a
  Void Flag of N, 0, NO, FALSE or blank is no void and any other mark is one, and a list whose vouchers read mostly
  as voided says so before it loads (B-3115). With RPVOD in the list, rows of a pay item adding up to 0.00 are no
  void by themselves (a gross cut to half reads so too): only the flag or an own row at 0.00 void it (B-3116).
* How R04110ZA and P0411 take the tax (D-382): one voucher each of code C, B and U in proof mode, with the G/L lines
  as AP Coder sends them, balanced with no tax line added; a tax amount typed on a tax area that holds two taxes,
  shared out or not; a meals area's share not recoverable (VLNRTA) kept or worked out again; the Tax Rules (P0022)
  tolerances; the Service/Tax date P0411 fills when it is left blank; with the gross left blank on a voucher of code
  V, C or E, whether R04110ZA adds the tax amount to the taxable and non-taxable amounts (J-08 names those two only).
* On a voucher matched to its order, where a charge that is not on the order goes (its account: the match file has
  none).
* Voided G/L rows (RE = V on the original and the reversal?) and the pulls: whether a large export's CSV parts are
  sorted by the table's key, their size and their names.
* Retainage and receipts: the order types besides OS that hold back retainage, and whether a header's retainage
  percent is always filled when its flag is Y; a receipt reversal's signs and the received amounts (FREC); the
  receipt report's titles; and the type Voucher Match gives a subcontract's progress billing (*Progress billing
  document type*, D-379).
* The supplier master: whether R04110ZA takes a blank VLGLC from F0401 (*Send each supplier's own G/L offset class*,
  D-378); whether it takes category code 07 from the supplier, so batch vouchers reach the T5018 report; the payment
  terms code of the companies of the group (D-377); proximate terms of month 0 after their day; whether the
  suppliers' orchestration returns the person/corporation code and the search type.

## Past invoice coding: the Transaction Journal (R09321)

How AP coded each supplier before is in JD Edwards already. AP Coder reads it from report **R09321, "Transaction
Journal"**, and keeps it apart from what it learns from approved invoices (`ap_coder/erp/journal.py` reads the file,
`ap_coder/core/store/journal.py` keeps it).

**Pull it.** Run R09321 for **every document type of your vouchers** (UDC 00/DV: **PV**, and the others AP enters
vouchers under, such as debit memos PD, manual vouchers PM, recurring PR, logged PL, a PO's voucher match OV, and any
code of your own), the **company**, and the G/L dates to learn from, and save the report **as CSV**. Any period is read, and nothing limits it to a year: the more history, the better the
suggestions (a year is about 25,000 lines; two journals of different years can both be loaded, a voucher in both
counted once). Leave the file as it comes: the title rows, the page headers and the total rows are
expected, and the `Grand Total` row at the end is what the load is checked against.

**Load it.** Either way shows a summary first and writes nothing until asked:

* **Learning & accuracy → Coding accuracy → Teach from past coding**: choose the file and *Read the file*. A
  journal is recognised by itself; check the summary and the three boxes of object accounts, then **Load this
  journal**. Each journal loaded is listed there (file, G/L dates, vouchers, who, when) with **Forget**. On the
  company server this is an Admin's.
* The console: `python -m ap_coder journal import FILE` (`--dry-run`: the summary only), `journal list`,
  `journal forget ID` or `journal forget all`.

**What is left out, and why.** A voucher in the journal has the lines AP typed and the lines JD Edwards added.
Only AP's are coding:

* The **payable lines** (trade payable, intercompany payable) and the **tax line** (GST clearing) are JD Edwards'
  own. They are told by their **object account**, which is a company's own number, so AP Coder works the objects
  out from the file and says why (the object that alone closes most vouchers is the trade payable one, and so on).
  Correct them in the boxes, or with `--trade`, `--intercompany` and `--tax`; they are saved for the next journal.
* The **retainage payable** object (what a subcontract's billing holds back, owed later) is never worked out from
  the file: name it in its box or with `--retainage`. Its lines are then payable lines too, never learned as
  coding; it is saved for the next journal and never offered on an invoice (D-350).
* A voucher with an **intercompany payable line** (an affiliate's) and a voucher whose **debits and credits
  differ** are kept and marked, and not learned from.
* A file whose lines **do not add up to its Grand Total** has rows missing: it is not loaded unless asked
  (`--anyway`, or the tick on the page).

The summary also names the suppliers that are not in the vendor master (matched by supplier number, the vendor
master's ERP ID: import the supplier master first) and, with a chart of accounts imported, the account strings that
are not in it or may not be posted to. The same file loaded twice adds nothing. Two files that cover some of the
same months count each voucher once, and forgetting one of them takes nothing from the other.

## Loading the chart of accounts and the business units

A company that types one account string for each line, `business unit.object.subsidiary`, loads its chart from JD
Edwards' own exports (D-209). AP Coder then knows which account exists on which business unit and which may be posted
to, and checks each line's pair: *Account not on this business unit*, *Account does not take postings*, *Business unit
not active*, *Account not offered for invoices* (Help lists them). Without a chart nothing changes.

**Pull the two exports** in JD Edwards, each from its grid with *Export to Excel*, every column, and use the file as it
comes (do not open and save it in between: a code like `0042` would become the number 42, and such a file is refused):

- the **account master** for the company, all business units (about 110 columns: `Business Unit`, `Object Account`,
  `Subsidiary`, `Account Description`, `L D`, `P E`...);
- the **business unit master** (about 67 columns: `Job Number`, `Job Name`, `Co`, `BU Ty`, `Job Sts`...).

**Import them** from `scripts\terminal.bat` (the business units alone, the chart alone, or both):

```
python -m ap_coder chart import --chart "Account master.xlsx" --business-units "Business units.xlsx"
```

A chart of 15,000 rows takes 10 to 20 seconds. **The summary says** how many business units and accounts were read and
how many may be posted to (posting edit code blank; the others are counted by their code), the rows left out and why,
how many GL accounts and cost centers there are now, what left the two lists, and how many accounts a line may be
coded to. The GL accounts and cost centers are worked out from the chart: an account is listed when it may be posted
to on an active business unit, with the title account above it as its category. Importing again replaces the chart;
the same file again changes nothing (and puts right a list changed by hand). JD Edwards exports only the columns
the grid shows: a chart without its posting edit column ("P E") or its Subsidiary column is not imported, and the
message names the column to add to the grid; `--anyway` imports it as it is (without "P E" every account is offered),
and the summary says so each time until a whole export is imported.

**The whole group's chart, unfiltered** (F0901 of every company, millions of rows, D-272): save the ReportsNow query
as text, tab-delimited (*Unicode text* or UTF-8, .txt or .tsv; CSV works too) and import it from disk, where it is
read a row at a time:

```
python -m ap_coder chart import --chart "F0901 all companies.txt"
```

A chart split across several files (by company range, or a company too big for one) is **one import**, every file
named: `--chart "F0901 part 1.txt" --chart "F0901 part 2.txt"`. The files are read and checked in full into a table of
their own while the dashboard keeps working, then put in place of the chart in one go; a company in two files is
loaded with both. A company loaded from several files is never refreshed from fewer of them (that would drop the
other file's accounts): the import is refused, saying which files it came from, unless `--anyway`. So is a refresh
with less than half the accounts a company has now (a filtered or cut-short export), and a file with no account at
all; the chart is then left as it was. On the JD Edwards files page the chart card then says why and what the file
holds, and someone who may change the settings can tick that it is what JD Edwards has now and click **Load anyway**
(a file with no account, never); Activity keeps that it was (D-300). Every account is kept (its description, and why a line may not use it); only
those whose posting edit code AP posts to are offered (Settings → JD Edwards E1 → Accounts AP posts to: blank, L, U
and X by default, B-3077). **The summary** says the rows read, accepted and rejected (each reason with its first rows: a row whose
cells do not line up with the column names, a blank row, an account given twice...), the accounts by company, and
each posting edit code with its accounts and whether AP posts to it. A code JD Edwards' own list does not have is
*not yet decided*: closed, and listed on the Accounts AP posts to card until someone decides it. The same summary is
on the JD Edwards files page's chart card (What the chart holds). 3,500,000 rows (about 260 MB) load in a few minutes:
see D-272 for the numbers.

- **Business units missing from the business units report** are never offered; a line coded to one is an error,
  approved only with Approve anyway and a reason.
- **Companies in the pilot** (the same card): with companies named, an invoice of another company is held (no
  approval passes it), and only their accounts are offered. Empty: every company.

- A GL account's meals tick, a category typed for it and a cost center's manager stay. When an import no longer has
  the account or the business unit, they are **set aside**, said in the summary, and put back when a later import has
  it again.
- *To set right* in the summary: a tax type or a bank account still pointing at a GL account that is gone (choose its
  account on GL accounts & tax).
- With a chart imported, the API sync (below) leaves the GL accounts and business units alone: the chart says which
  exist.

**The chart's settings** (shown by `python -m ap_coder chart settings`, each changed by naming it; `""` clears one):

```
python -m ap_coder chart settings --never-offered "*.7701, 4110" --home-business-unit 0880133142
```

- `--never-offered`: accounts that exist and may be posted to but are never suggested or listed, with commas between:
  `*.7701` (that subsidiary of any object), `4110` (that object, whatever its subsidiary), `0880133142.*.*` (a whole
  business unit). A line coded to one by hand is flagged for a person to confirm.
- `--postable`: posting edit codes AP may post to besides blank (ask the JD Edwards team before adding one).
- `--skip-words`: a business unit whose name carries one (DO NOT USE, DNU) is never offered; the same words mark a
  retired supplier (the Vendors page).
- `--home-business-unit`: where a line is suggested to go when nothing says otherwise.

`python -m ap_coder chart show` says what is imported, the settings, and what is held back and why; `chart rebuild`
works the GL accounts and cost centers out again from the chart as it is.

## Loading a pull from the command line (`jde import`, D-365)

A pull of JD Edwards' tables (the build sheet's reports saved as CSV, a long one in parts of up to 10,000 rows, and
workbooks) is loaded in one go from the console or a scheduled task, each report through the loader its card on the
JD Edwards files page uses (`ap_coder/ops/jde_loads.py`), nothing of the API used:

```
python -m ap_coder jde import FOLDER_OR_FILES... [--only TABLE...] [--mode upsert|replace] [--by-company]
                                                 [--yes] [--dry-run] [--json] [--chunk-rows N]
```

* **Telling the files.** Each file (each sheet of a workbook) is told by its column names; the JD Edwards table its name
  starts with (`F0901`, `F0006`, `F0014`, `F4008`, `F0010`, `F0008`, `F0012`, `F0101`, `F0411`, `F0911`, `F4311`,
  `F43121`) only breaks a tie or names one the columns don't, and it loads only with every column it needs. The parts
  of one table are one table, in the order of their names; a file that is a copy of another (the same content under
  another name) is loaded once and said (B-3133), and a `*` or `?` the shell left as typed (Windows' cmd) is expanded by
  the command (B-3134). Tables: `companies fiscal aai chart units terms tax suppliers vouchers journal pos receivers`
  (`jde --help` names them).
* **Order.** As the workbook's Load all: companies, fiscal date patterns, AAIs, chart, business units, terms, tax
  areas, suppliers, vouchers, past coding, purchase orders, receipts. A table that fails is said with how much of it was loaded; the tables loaded before
  it stay loaded, and the rest are loaded.
* **Memory.** The voucher list (grouped by company, document type and document: J-29), the G/L lines (and their G/L
  date) and the supplier master (by number) are read a row at a time and loaded in chunks of `--chunk-rows` (5,000) at
  most, cut only where a group ends. The rows are read once first to count them and see that each group's rows are
  together: a group whose rows come again further on refuses that table before anything of it is written ("sort the pull
  by ..."). Each chunk of G/L lines is a journal file of its own, "FILE (rows a-b)": loading the same pull again adds
  nothing, and a void in a later chunk, file or run takes the original out of the learning (B-3107), a chunk of voids
  alone too (B-3131). The purchase order lines are one load across their files (an order's lines replace its own), so
  they take memory as their lines; the chart and the business units are read within the chart reader's bounds. The
  receipts (F43121) are kept by the table's whole key (J-29), a row loaded again replacing itself, so their rows need no
  order: they are loaded `--chunk-rows` at a time wherever the count falls.
* **Modes.** `upsert` (the default) adds and updates and never closes or deletes. `replace` makes the pull the whole of
  each table it has: the open orders of its companies and order types it no longer lists are closed (D-361), the voucher
  list is emptied first (with `--by-company`, only the vouchers of the pull's companies), every journal file is
  forgotten first; suppliers are refused (never deleted), and so are the G/L lines with `--by-company` (a journal file
  holds several companies' vouchers). The receipts: `upsert` adds and replaces by their key, `replace` clears them first
  (with `--by-company`, only those of the pull's orders' companies). The companies, fiscal date patterns, AAIs, payment
  terms and tax areas are replaced whole either way; the chart and the business units load as their cards do.
* **What a replace refuses**, emptying nothing: a voucher list or G/L lines with no row (a query that found nothing,
  B-3124); and, since a CSV pull has no totals row for the page's cut-short guard to read (B-2434), a pull with fewer
  than half the vouchers (the G/L lines: documents; the receivers: rows) kept now for the companies it covers (of every
  company when the replace empties every company's: without `--by-company`, and the past coding always, B-3138), saying
  the two counts, unless `--yes` is given (D-369). The printed Transaction Journal has no document numbers, so the past
  coding is compared by its G/L lines' documents only.
* **`--dry-run`** tells and counts every file and writes nothing (the database is opened only to compare a replace with
  what is kept, and only when it is up to date); **`--json`** says `{ok, tables: {TABLE: {files, read, imported,
  skipped, warnings}}, unknown}`. Exit code 0 when every table was loaded, 1 when one could not be, 2 when no file is a
  report it loads (or the options do not go together).
* A report the command does not load yet is added to `jde_import.REPORTS` (a key, its table's name, its file name
  prefixes, its loader) and its place in `ORDER`.

The same CSV files chosen together on **Setup → JD Edwards files**, in the box of the one workbook (up to 24 files, 200
MB in all), are shown a row a file and loaded by Load all through this command's own `discover` and `run`, upsert
(D-376).

The made-up company's pull: `python -m ap_coder.bench.jde_exports OUT --pull [--part-rows N]`.

## Is it ready? The readiness tests and the rehearsal

`tests/erp/test_e1_readiness.py` checks the whole data layer end to end on made-up data: every way a voucher's taxes
are keyed (codes V, C, B, U and E, a share not recoverable, the GST-only and meals tax areas, a rate before a change,
a PO-matched voucher, a subcontract's progress billing, a credit, a foreign voucher, a company of the group) over the
keying sheet and the batch files to the cent, each code's amounts held to Oracle's identities apart from the figures;
each kind of row the importers must keep or leave out; and a pull in parts loaded by `jde import` (a second pull of new
and changed rows and a void, a replace by company, a dry run, the memory bound).

The rehearsal (D-386) runs the pilot tester's day on the made-up group (`bench/pilot_day.py`) with its whole set of
tables (history at volume beside its books, so the voucher list, the G/L lines, the open PO lines and the receipts
each run past 10,000 rows; the receipts, AAIs and fiscal date pattern too), loaded once from the master workbook as the
guide has it and once by `jde import` from CSV parts, so the two can be compared invoice by invoice and cell by cell:

```
python -m ap_coder.bench pilotday --quick --whole-set --load pull [--part-rows 10000] [--po-keying gl]
python -m ap_coder.bench pilotday --quick --whole-set
```

The report (`pilot_day.md`) gives each table's rows and parts, the import's time and peak memory, the scorecard and
every miss; `keying_sheet.xlsx` is the batch's keying sheet. A small version of it is a test (marked slow).

### The AAIs and the fiscal date patterns (cards 11 and 12)

**AAIs (F0012, D-374).** Card 11 reads the item, company, business unit, object, subsidiary and description (KGITEM,
KGCO, KGMCU, KGOBJ, KGSUB, KGDL01; or their titles) and keeps them whole. Oracle names the items (J-46): PC the trade
payable, PCyyyy the payable of G/L offset yyyy (J-45), PCRETN the retainage payable, PT and PTyyyy the taxes, PB the
bank. The card offers each object, one click each, for the lists of the lines JD Edwards adds to a voucher itself
(`core/chart.CONTROL_KEYS`, D-269, D-350): PC's as A/P trade payable, PCRETN's as retainage payable, PT's and PTyyyy's
as sales tax, and PCyyyy's as intercompany payable for the offsets the suppliers of the group carry (card 3's G/L offset
classes and search types, D-353) or one a person ticks. A click adds the object to the list saved, the others kept;
nothing is saved at load. PB is read and never offered (the G/L bank account is Settings', D-66).

**Fiscal date patterns (F0008, D-375).** Card 12 reads each pattern's year (DTPN, DFYJ) and the last day of each of its
14 periods (D01J to D14J, J-61). The companies (card 9) keep their pattern (DTPN; blank is R) and the day their year
begins (DFYJ), and A/P's current period and the day its year begins (blank: the G/L's, J-62), read only under the titles
`coding/companies.py` `COMPANY_ALIASES` lists: their field names and data dictionary titles are not on Oracle's public
pages, so a file without them offers nothing, never a guess. With both loaded, card 12 offers each company's open
period, the first to the last day of its A/P current period, for Settings → JD Edwards E1's company values (D-301), one
click each.

## Through the API (AIS Server, D-104)

Option 2 of the ways below is built, off until an Admin switches it on: **Settings → JD Edwards E1 → API
connection** (the AIS address, environment, role, AP Coder's JDE user and its password, kept in the data folder's
.env, never in the database). The JDE team builds the orchestrations from **docs/JDE_ORCHESTRATIONS.md**; their names,
inputs and outputs are in `ap_coder/erp/jde_orchestrations.json`.

* **Step 1 (read)**: suppliers, GL accounts, business units, open POs and the AP ledger's vouchers come from JDE
  every night while AP Coder runs, or with *Sync now* (or `python -m ap_coder jde sync`), through the same imports
  as the CSV files; the report says what was added and changed. Each night reads what changed since the last sync
  (and every voucher of the last 31 days); once a week, or with *Read everything again* (`jde sync --full`),
  everything, which alone shows what JDE closed, deleted or voided (D-181). Every page is written as it comes, so a
  sync that stopped goes on from there, and nobody approving waits on it. While an invoice is reviewed, JDE is asked whether
  it is already a voucher (*Already in the ERP*, with its voucher number and whether it is paid); JDE down, the
  check uses the last sync's vouchers and says so (*JD Edwards not asked*). A supplier's bank account in JDE (its
  last four digits) is compared with the one printed on the invoice (*Not the bank account JD Edwards pays*).
* **Step 2 (vouchers)**: on Exports, a JD Edwards batch gets a *JD Edwards API* part: **Dry run through the API**
  (a Clerk or more: the same rows as the files, checked here and by JDE's proof mode, nothing posted), then **Post
  to JD Edwards** (an Approver or Admin). Each invoice keeps JDE's voucher number, or JDE's own error; a voucher that
  could not reach JDE waits in a queue that is tried again after 5, 15 and 60 minutes, then hourly (or *Try again
  now*, `python -m ap_coder jde status --retry`). A voucher is never posted twice: the key
  `APC-<installation id>-<invoice>-<batch>` is asked for
  before anything is sent again, the batch can't be undone once one of its vouchers is in JDE, and its ZIP of files
  leaves the posted vouchers out. The files stay the fallback at any time. A batch's ZIP downloaded is recorded (who,
  when: on the batch and in Activity); posting that batch through the API afterwards asks for a tick that the file was
  not loaded into JDE and what was checked (kept with the go-ahead), and its vouchers waiting in the queue wait for
  that go-ahead instead (D-134).
* `python -m ap_coder jde test` tests the connection; `jde status` shows the settings, the last test and sync, and
  the vouchers waiting.

## Later: direct integration

The files are the first step. Three ways to skip them, in order of preference for volume:

1. **Insert into the Z-tables, then R04110ZA on a schedule** (recommended for high volume). AP Coder (or a
   small service next to it) inserts the same rows straight into F0411Z1 / F0911Z1 through a database account
   limited to those tables, and a scheduled R04110ZA job (proof, then final, e.g. every hour) creates the
   vouchers. The mapping and checks in `jde.py` and its modules stay the same; only the transport changes. Errors
   come back through the Z-tables (VLEDSP stays 0) and the job report.
2. **AIS / Orchestrator**: one REST call per invoice to an E1 orchestration, e.g. the delivered
   **JDE_ORCH_04_Add_Supplier_Invoice** (Accounts Payable orchestrations), or a **custom orchestration** that
   calls the voucher entry form (P0411 / P051111) or R04110ZA. Real-time answers (voucher number or the error)
   for each invoice; best for moderate volume and PO-matched invoices, since an orchestration can drive the
   receipts match (P4314).
3. **Business services (BSSV)**: the published business service **AccountsPayableManager (JP040000)**,
   operation **processVoucher**, a SOAP web service that creates a voucher with its G/L distribution. Fine
   where BSSV is already deployed; Oracle's direction is AIS / Orchestrator.
