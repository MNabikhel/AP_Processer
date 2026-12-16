# JD Edwards EnterpriseOne (E1) export

AP Coder can hand approved invoices to JD Edwards E1 (9.1 / 9.2) as **batch vouchers**: the files that
E1's Voucher Batch Processor (**R04110ZA**, or the older R04110Z) reads from its two interface ("Z") tables:

| File | Z-table | One row per |
| --- | --- | --- |
| `F0411Z1.csv` | F0411Z1 (Voucher Transactions - Batch File) | voucher pay item |
| `F0911Z1.csv` | F0911Z1 (Journal Entry Transactions - Batch File) | G/L distribution line |
| `F0411Z1T.csv` | F0411Z1T (Voucher Match Automation; its columns here unconfirmed: see "PO-matched vouchers", J-139) | PO match line |

The code is in `ap_coder/erp/jde.py` and the `jde_<subject>.py` modules beside it (pure logic; the top of `jde.py`
says what each holds), the settings in `ap_coder/web/pages/settings_jde.py` (Settings → **JD Edwards E1**) and the
export on the To key into JDE page (ERP format **JD Edwards E1**).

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
   Load the answers back in the same card, *Questions for the JDE team*: choose the file, **Check the file** (AP
   Coder lists what it would change, and any answer it could not use: a value of the wrong form is reported, never
   guessed), then **Load N answers**. Answers to questions that are not settings (the P0400047 version, the
   duplicate edit, how the AAIs post tax ...) are kept with the settings and shown on the page.
2. **Supplier numbers**: each vendor's JDE address number (AN8) comes from the vendor master's ERP ID
   (Suppliers page → import the vendor master from E1). A vendor whose ERP ID is not its address number can
   be given one in Settings → JD Edwards E1 → *Supplier address numbers*. With JD Edwards on, an invoice whose
   vendor has no AN8 cannot be approved (D-75, D-112: never approved only to be held back at export); a vendor
   added with *Add new vendor…* on the review screen can be given its AN8 in that pop-up.
   **Accounts**: every line needs a business unit. Set a *Default BU* (the default rule), or map every GL account
   and the tax accounts (their lines carry no cost center): until then the export holds back every invoice posting
   to an unmapped account, and the Welcome checklist's *JD Edwards settings* step lists them.
3. **To key into JDE**: pick the invoices, choose *JD Edwards E1* (offered once *Show JD Edwards settings* is on), and
   export. Invoices that fail the checks
   (below) are listed with the reasons and are **left out of the batch**; they stay in *Ready to export*.
   Before exporting, **Dry run** (on To key into JDE, with *JD Edwards E1* chosen) downloads exactly what a batch of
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
5. If the load fails: To key into JDE → Past batches → **Undo this batch**, fix the cause, export again. Each invoice
   keeps its transaction number (VLEDTN = `APC` + AP Coder invoice number and its code) and gets a new batch
   number, so the Z-table keys never clash. A batch can be downloaded again at any time; it is rebuilt from the approved data
   with the current JD Edwards settings.

## Keying vouchers by hand from the keying sheet

Where vouchers are typed into JD Edwards by hand (Standard Voucher Entry) and not loaded as a batch, choose the ERP
format **JD Edwards keying sheet** on the To key into JDE page (`ap_coder/erp/jde_keying.py`, D-210).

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
  The area's rate is its row in force on the invoice date in JD Edwards' tax areas as loaded (under code B its PST
  left out, accrued on top), else the province's rates by law (B-3652).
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

**A company's own tax areas** (D-387): with JD Edwards' tax areas loaded (F4008, card 8), the tax areas card's
**Use JD Edwards' tax areas** puts in every box the one area that fits it: each province's (the area that holds its
taxes at their rates and nothing more; an area of a PST that fits BC's and MB's 7% alike only for the province its
description names, since JD Edwards credits a PST it accrues to the area's own authority, J-33; an area at a
province's HST rate, 15% fitting NB, NL and PE alike, for the province its description names alone, in English or
French or by its code, never for another, offered first beside that province's box, D-398), the GST-only, the meals and
the PST use tax areas; with hundreds loaded, the first eight that fit are offered beside each box and the rest counted
(B-3370), and card 8 lists them, 100 a page. It shows what it changes and leaves, with why, before anything is saved; the codes
stay the person's, the one that fits each area offered beside it (C for the GST and a PST not recovered, J-31; V for
the GST or the HST alone, and the GST and the QST when the QST is recoverable on GL accounts & tax, J-07). This is
the path of a company that keys with its own areas and codes; the simple set-up above (one GST-only area, the PST and
QST in the expense) is the fallback for one with no tax areas loaded. Standard Voucher Entry fills in the supplier's
own tax area and code from the supplier master (the business unit's area when it has one, J-74): when it gives
another area than the one keyed, the keying sheet's note says which to key (D-388). `python -m ap_coder.bench pilotday
--tax-setup own` rehearses a day on such a set-up. Until the areas are saved, a voucher on a tax map's area that is
not among JD Edwards' tax areas as loaded is held as an error to fix first (`JDE_TAX_AREA`: Use JD Edwards' tax
areas, choose the province's area and code, Save the tax areas), never approved anyway or keyed by hand: it is a
set-up step (B-3332, J-75). One on an area JD Edwards has with no row in force on the invoice date is held to key by
hand (`TAX_AREA_BY_HAND`, B-3305).

**The tax area must hold the taxes on the pay item** (B-3129): under V or C, a voucher is held back
(`JDE_TAX_AREA`) when its area holds a tax the pay item doesn't carry (the GST alone on an area that holds the QST or
the PST too: JD Edwards would share the tax amount out between them, J-39), or the pay item carries one the area
doesn't hold (a QST recovered on a GST-only area). What an area holds comes from JD Edwards' tax areas loaded on JD
Edwards files (F4008), else from the law and the tax map: an area shared by provinces holds the GST alone; one a single
province's supplies go to may be its GST-only area, so its PST or QST is checked only once F4008 is loaded (D-367).
Code B is never held for it: its area's extra tax is the PST JD Edwards accrues (J-33), and what it accrues is
checked below (*Code B on an area that holds the PST*). Code U is held for it (`JDE_TAX_AREA`, to key by hand) when
JD Edwards' tax areas are loaded and the province's PST use tax area holds anything but its PST alone at the law's
rate on the invoice date: the GST, alone or beside the PST, the PST at another rate, or an area not in them that day
(B-3183); without them loaded it goes as before. With a **GST-only tax
area** set on the tax areas card (D-368), a pay item of the GST alone goes there with code V instead of being held.
With JD Edwards' tax areas loaded, the card offers the areas that hold the GST alone, one click each into the box
(as it does the meals and PST use tax areas below; nothing is set until saved, D-383). On the review screen the hold
is `TAX_AREA_BY_HAND`: approved anyway with a reason (kept in the activity), as a holdback keyed by hand is, and keyed
in JD Edwards by hand; the keying sheet and the batch files still hold it (B-3144). An invoice approved anyway over
any hold to key by hand (`TAX_AREA_BY_HAND`, `TAX_RATE_BY_HAND`, `TAX_BASE_BY_HAND`, `HOLDBACK_BY_HAND`) stays out of
Ready to export, the keying sheet and the batch files whatever the settings become (a tax area put right, a GST-only
area set later), "approved on <date> as keyed by hand in JD Edwards: <the reason>; reopen it to send it from here":
it is in JD Edwards already. To send it from AP Coder after all, reopen it and approve it again (B-3330).

**JD Edwards' own tax tolerance** (its tax rules by company, P0022 / F0022, J-81): JD Edwards warns, or refuses, when
a voucher's tax amount differs from what it works out (the area's rate of the taxable amount) by more than the
company's warning or error percent or amount. What AP Coder hands over that can be a cent or more away from the area's
rate: a supplier's tax rounded otherwise, within the cent a tax line AP Coder allows (or a cent a line carrying it, a
tax rounded line by line, B-3203), and neither the area's rates added up nor each of its lines at its own rate
to the cent (B-3376), now said under the voucher on the keying sheet ("JD Edwards may warn that the tax is
not the area's: 61.74 against 61.73", B-3374); a meals voucher without a meals tax area, its tax the claimable half
(said: "less than the area's rate"); one at a rate no area has (said, `rate_said`); and, in the batch files with a pay
item a distribution line (Match header), each pay item's tax, shared out to the cent so the voucher's whole is the
supplier's (a cent off a pay item's own share is possible; whether the batch voucher processor applies the tolerance
is not stated). On a meals tax area the tax amount is the whole tax at the area's rate, and JD Edwards keeps its half.
A tax at another rate is held (below). AP Coder reads no tolerance and adds no setting for it: what JD Edwards accepts
is its own set-up.

**The tax must be the area's rate on the invoice date** (D-371, J-63, T-01, T-14): under V, C or B with tax amounts, the
pay item's whole tax (a meals' half counted in; under B the tax charged, before the PST accrued) is checked against its area's rate of the taxable amount on the invoice
date, a cent a tax line and one more of rounding, or a cent a line carrying the tax when that is more (a tax
rounded line by line, B-3203). A tax at the same area's rate before or after a rate change (Nova
Scotia's 15% on an invoice dated after 1 April 2025) is held (JDE_TAX_RATE) with words that say the rate was right
before the change: key it by hand with the Service/Tax date of the supply if the tax was due then, else ask the
supplier for a corrected invoice. On the review screen it is `TAX_RATE_BY_HAND`, approved anyway with a reason (a
deposit paid before the change, invoiced after it), never in a batch (B-3144). Only a change within a year of the invoice date counts so (B-3139): a rate of years
before is compared with the other areas, as below. A tax at the rate of another area of the tax map that holds the same taxes (13% HST
on goods delivered in Alberta or in British Columbia under code B) is held too: check
the ship-to, or ask for a corrected invoice. A rate no area has (part of a PST, an odd rate) is a warning on the review
screen (JDE_TAX_AREA_MISMATCH) and a note on the sheet, the voucher sent as charged. The GST's rate in an HST
province, however its line is called, is the HST's federal part alone (T-25: printed books and newspapers, whose
provincial part is rebated at the point of sale): on the GST-only tax area when one is set, else held to key by hand
(`TAX_RATE_BY_HAND`), its words naming the rebate and the ship-to (B-3196). Never checked: a credit, a
PO-matched voucher (Voucher Match says its rows' rate), codes U and E, a US company's voucher. With the gross amount
only, B-921's check holds it instead, a credit and a PO-matched voucher too: the tax charged against what JD Edwards
works out of the gross at the area's rate, the rate of the area as loaded from JD Edwards when its tax areas are
loaded (an Ontario invoice with the HST at 13%, Ontario on a GST-only area of 5%, is held), else the province's rate
by law, which can't tell that an area holds less: load the tax areas, or send tax amounts (B-3652).

**Each tax on the pay item needs its taxable amount** (J-08, B-3228): with tax amounts, a tax line whose taxable
amount was not read (0.00) would go as its tax on no taxable amount, which JD Edwards, working a tax out from the
taxable amount, takes only within its tax rules' tolerance (J-38). It is held (JDE_TAX_BASE): type the taxable amount
the invoice prints, or key it by hand; on the review screen it is `TAX_BASE_BY_HAND`, approved anyway with a reason.
Not with the gross amount only or the tax on G/L lines, nor on a PO-matched voucher.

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
(the prototype's), or one JD Edwards' tax areas as loaded say holds no PST, E1 accrues nothing, and the voucher is
keyed as before (B-2343, B-3185). Held to key by hand (`TAX_AREA_BY_HAND`): with JD Edwards' tax areas loaded, an area
whose PST rate on the invoice date is not the law's, as JD Edwards accrues at the area's rate (B-3212); and a PST owed
on another amount than the pay item's one taxable amount (a line owing the PST that carries no GST), as JD Edwards
works the GST and the PST out on that one amount (B-3191). A province's own PST charged under code B on such an area
would be paid to the supplier and accrued again: held, matched to its order or not (B-3261). Quebec given code B on
an area that holds the QST is held to key by hand whatever the invoice charges, matched to its order or not: JD
Edwards would accrue the QST there, AP Coder works out no QST accrual (a QST not charged is the Self-assessment
report's), and a QST the invoice charges would be paid twice (B-3543, B-3548). Its tax charged is checked against
its area's rate as under V and C (above, B-3189). With the tax coded to G/L accounts
there is no code B; a PO-matched voucher's tax is worked out by Voucher Match on its rows.

**Code U for a PST self-assessed** (D-362, J-35, J-36): give a PST province a tax area that holds its PST alone in
Settings → JD Edwards E1 → tax areas (*PST not charged: accrued by JD Edwards*), and a supply there charged nothing,
the PST owed on every line, goes with the use tax code on it: the gross and the taxable amount the goods, the tax
amount the PST, the G/L lines the goods and the PST, and the Self-assessment report says JD Edwards accrues it.
Example: BC, 4,120.00: VLAG 4,120.00, VLATXA 4,120.00, VLATXN 0.00, VLSTAM 288.40, F0911Z1 4,408.40; on the keying
sheet "4,408.40 + 0.00 - 288.40 = 4,120.00". With no area set (the default) it goes with the exempt code, as before,
and the keying sheet says the PST owed and not charged, to book from the Self-assessment report (B-3120). With JD
Edwards' tax areas loaded, a use tax area that holds anything but the province's PST alone at the law's rate holds
the voucher to key by hand (`TAX_AREA_BY_HAND`, B-3183), and the tax areas card says so beside the area (B-3210).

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

A company that matches no vouchers to purchase orders leaves *PO-matched vouchers* off (as it starts): every voucher
is then keyed with its G/L lines, and a PO number longer than 8 characters is only a warning, kept in AP Coder (D-87).
It may also untick *Send the PO number as a reference on other vouchers*, so that no number read as a PO reaches VLPO.
With the box on and no purchase order loaded, Settings → JD Edwards E1 and the doctor say so: every invoice a PO
number is read on would go with no G/L lines (B-3654). A PO number the chat model alone read, printed with no PO label
beside it or nowhere, is not taken (B-3659). Several companies in one AP Coder, some matching to purchase orders and
some not, share the one setting (D-408).

Typed by hand from the **keying sheet** instead (D-264, D-265), each PO-matched voucher has its Voucher Match rows
(P4314, opened with Add from Match Voucher to Open Receipt's Supplier Ledger Inquiry, P0411, J-134): a row per PO
line billed, the amount matched before tax, each row's Tax Y/N, explanation code and tax area from what the invoice
charges on its line. JD Edwards works the tax out of the rows, so the check line is *amounts
matched + the tax on the rows = gross*: code V recovers what the area holds, code C keeps the PST as the area's sales
tax, code B accrues the PST not charged on top, a line charged nothing is Tax N. A PST or QST kept in the expense
that the area does not hold (a GST-only area) is a line of its own on the PO line's account, Tax N; a charge the PO
has no line for (freight, a fuel surcharge) is held, or a line of its own on the account of *Charges not on the
purchase order*. A tax the Tax setup recovers that the code keeps in the expense (the QST under C) is held, as the
voucher not matched to its order is (B-3530); so is, under C, a PST (in Quebec the QST, when it is in the pay item's
tax amount) charged on an area that does not hold it, the area's sales tax under that code (B-3241, B-3549, B-3582). What can't be keyed so is on the "Not ready" sheet with why, and the same reason holds the voucher in
Ready to export, from a new batch of either format, in the dry run, out of the batch files of a batch made before and
from the API (`jde_keying.match_problems`, B-3223). An approved invoice's Voucher Match rows are kept with it (D-284);
a newer pull of the purchase orders that closes its order, no longer lists a line it matches, gives a line another
retainage percent, or (matched to PO lines) leaves a line less open than its rows match holds it from Ready to export
and a new batch with why: reopen the invoice to match it again, or key it by hand (B-3181, B-3188, B-3226). A batch
made already keys its kept rows as before. Matched to receipts, a row matching more than its PO line received is a
warning on the sheet (B-3226), as one over what is open is.

**Subcontracts' progress billings** (order type OS and your own typed in *Order types of subcontracts (retainage)*,
D-273, D-274; off until the JD Edwards team confirms them: *Subcontract progress billings* in Settings). Report 6 (F4311) is queried for JD Edwards' OP and OS and your
company's own order types that invoices bill, joined to its order header (F4301) for the retainage percent (*Retainage
%*, PHPCRT, Percent - Retainage; also read as PDPCRT, "Retention %", "Holdback %", PCRT; never the Retainage Rule
PDRTNR, a code), its retainage flag (*Retainage Flag*, PHRETI: JD Edwards only shows it, so it makes no order a
subcontract, D-363; a flagged order with no percent loaded is PO_RETAINAGE_UNKNOWN, its voucher held for a person)
and its hold code (*Order Hold*, PHHOLD: an order
on hold is PO_ON_HOLD). Card 6 closes the open orders of its file's companies and order types that the file doesn't
list only when you choose "The whole pull" (its preview says how many), as a pull too big for one file
(an export's row limit) loads one part at a time; "The lines changed since my last pull" merges a refresh's lines into
the orders kept by line, as `jde import`'s default does (B-3279). Load all of a workbook, with every part, closes them
(Load all of a pull's CSV files loads as `jde import`'s default does, and closes none); a line the file marks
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
  reason on the review screen (TAX_AREA_BY_HAND, TAX_RATE_BY_HAND, B-3144); a tax with no taxable amount
  (JDE_TAX_BASE, keyed by hand: TAX_BASE_BY_HAND, B-3228);
* **duplicates**: the same supplier (address number, or vendor name) and invoice number (compared the way
  people mean them: `INV-00123` = `#123`) twice in the batch, already in a live export batch, or in the
  imported ERP invoice register (To key into JDE → *Invoices already in the ERP*). A credit note does not duplicate
  the invoice it reverses. E1's own check, Invoice Number Editing (an Accounts Payable constant, not a processing
  option: H or I an error, Y or Z a warning, I and Z counting voided vouchers too, N no check; J-135), remains the
  last word.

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
| VLPTC | Payment terms code: a company of the group's, the intercompany terms code if set (D-377); else the printed terms' code in the payment terms table, else the default code (blank on a credit memo; blank with the due date from the supplier's own terms, D-406) | blank: the supplier's terms (D-91) |
| VLDDJ | Due date (Julian): printed or worked out; the invoice date for a credit | setting can leave it blank; blank with the due date from the supplier's own terms (D-406) |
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

**The due date from the supplier's own terms (D-406).** Settings → Review → *Due date and payment terms from* is *The
invoice* by default: everything above. Set it to *The supplier's own terms in the supplier list* when your AP keys
vouchers with the supplier master's terms whatever the invoice prints. Then a supplier's terms code, worked out
through the payment terms loaded (card 7), gives the due date and any early-payment discount AP Coder shows, keeps
and exports (the Excel/CSV *Due date* is the one kept at approval); the terms and due date read off the invoice stay
as read, and a note (TERMS_FROM_SUPPLIER, information only) says where they differ from the supplier's, or where
the supplier's code can't be worked out (then the printed date is shown, as before). A standard voucher goes with
VLPTC and VLDDJ blank, whatever the terms table, the default code and *Send the due date* say: JD Edwards works both
out from its own supplier master (J-65). A credit memo and a company of the group's code are as before. The keying
sheet leaves *Payment terms* and *Due date* blank with a note of what the invoice printed. Due dates already kept
are not worked out again when the setting changes: an invoice gets the new one when it is read again or approved.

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
- [ ] You have the batch's ZIP from AP Coder (To key into JDE → *JD Edwards E1*): `F0411Z1.csv`, `F0911Z1.csv`,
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
      - **Duplicate invoice check**: Invoice Number Editing in the Accounts Payable constants (a warning or an
        error, J-135; P0400047 has no option of its own on it), and whether R04110ZA applies it, so a voucher already
        entered by AP in the test environment is caught.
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
  R04110ZA (its processing options: tax recalculation, default G/L date, …), and Invoice Number Editing in the
  Accounts Payable constants (H, I, Y, Z or N: J-135).
* Tax areas and codes per province, and how the AAIs post GST, HST, QST and PST (the C and B codes in particular).
* Implied decimals or decimal points; gross only or taxable / tax; VNEDLN numbering; whether the line numbers
  VLEDLN / VNEDLN, written 1, 2, 3, load as written (E1 shows EDLN with display decimals: a direct table load
  may read 1 as 0.001 and need 1000, a table conversion does not).
* Account mapping and subledgers; whether BUs must be right-justified (E1 stores MCU right-aligned in 12
  characters; a database load may need the padding, a table conversion does it).
* Batch numbering and the user R04110ZA is run for; whether a batch should be limited in size.
* The PO path: vouchers matched to receipts (3-way) or to PO lines alone (2-way: no receipts), in E1 by hand, by a
  custom program reading the match file, or through an orchestration; the automation columns of the pay item; and how
  a reversed voucher match shows in F43121 (its row's match type changed, a reversing row, or both: J-54).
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
  tolerances and whether a voucher over them is a warning or an error; under code B, whether the PST is accrued at the
  area's own rate; the tax area and code Voucher Entry offers (the business unit's, else the supplier's: J-74) and
  whether AP keeps them; the Service/Tax date P0411 fills when it is left blank; with the gross left blank on a voucher of code
  V, C or E, whether R04110ZA adds the tax amount to the taxable and non-taxable amounts (J-08 names those two only).
* On a voucher matched to its order, where a charge that is not on the order goes (its account: the match file has
  none).
* Voided G/L rows (RE = V on the original and the reversal?) and the pulls (a large export's CSV parts need no order:
  a voucher's or a document's rows in several parts are put together, B-3272): whether a refresh by Date Updated holds
  every row of a changed voucher or document, and whether the Date Updated is set on every change of a row; the CSV
  files' date format and encoding; whether R09801 posts each pay item's A/P offset on its own G/L date; and whether
  they write numbers as E1 shows them (5.000, 1.000, 1234.56) or as the tables store them, without the decimal point
  (5000, 1000, 123456; *Pulling the tables*).
* Retainage and receipts: the order types besides OS that hold back retainage, and whether a header's retainage
  percent is always filled when its flag is Y; with receipts (3-way), a receipt reversal's signs and the received
  amounts (FREC); the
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
counted once). The G/L lines of the same months, pulled without JD Edwards' automatic entries (J-90), count each
voucher twice beside it, as the printed copy holds the payable and tax lines they leave out (J-137): each load,
`journal list` and the pages listing the journals say how many and in which printed file, to forget one or the other. Leave the file as it comes: the title rows, the page headers and the total rows are
expected, and the `Grand Total` row at the end is what the load is checked against.

**Load it.** Either way shows a summary first and writes nothing until asked:

* **What was learned → Coding accuracy → Teach from past coding**: choose the file and *Read the file*. A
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
  retired supplier (the Suppliers page).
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
                                                 [--dates month-first|day-first] [--wait MINUTES]
```

* **One load at a time** (D-399). A load of JD Edwards' files that writes (this command, `journal import`, `chart
  import`, each card's load and Load all on the JD Edwards files page, To key into JDE's voucher list, Learning's past coding,
  the Purchase orders and Suppliers pages' loads, `jde sync` and the nightly sync of the API, B-3427; To key into JDE's plain
  voucher-register upload, the GL accounts and cost centers upload, Learning's past-coding table, B-3438), and what
  forgets what a load reads (the Dates save, the past coding's forget, the register's clear), holds one lock for its whole run, the operating system's lock on `<database>.jde-import.lock` beside the database:
  another started meanwhile is refused at once ("… has been loading JD Edwards' files since 02:00. Try again when it
  has finished."), nothing of it loaded, the command with exit code 3 and `"busy"` in its `--json`; a scheduled task
  that should wait instead adds `--wait MINUTES`. The lock is released when its process ends however it ends (killed,
  its window closed, a restart), so it is never left behind. Who loads is told only while the load that wrote it
  holds the lock (it locks `<database>.jde-import.said` too while it does), else "Someone"; a lock file another
  program has open for a moment (an antivirus) is opened again for about two seconds before a load is refused in
  words naming it. A dry run takes none, and reading, reviewing and approving invoices never wait for it.
* **A restore and a load.** A backup is not restored while a load runs (refused in the same words, nothing changed),
  and a restore holds the same lock, so a load started meanwhile is refused ("… has been restoring a backup since …",
  B-3452). A backup made while a load runs holds the parts that load had written by then: restoring it says who was
  loading and since when, to load those files again (B-3432). The backups an update makes are not changed by this.
* **The database busy past the wait** (another program holding its write lock longer than AP Coder waits for it): the
  table being written is not loaded, nothing of it kept, said in plain words (B-3417), and the others go on. A
  set-up table's rows, its event and the order its dates showed are one write; a streamed table's rows are written as
  they load, so when only the order of its dates could not be kept after them, it is said as loaded with that said
  beside it (the same command again keeps it; on the JD Edwards files page, loading it again). `--dates` that cannot
  be kept stops the command before any table, nothing loaded (`"stopped"` in its `--json`). Each ends with exit code 1.
* **Refused before any file is read** (no file of a report it loads, a folder not found, `--by-company` without
  `--mode replace`, no file named): nothing loaded, exit code 2, said in words; with `--json`, as JSON of the same
  shape, its words in `"stopped"` (B-3580).

* **Telling the files.** Each file (each sheet of a workbook) is told by its column names; the JD Edwards table its name
  starts with (`F0901`, `F0006`, `F0014`, `F4008`, `F0010`, `F0008`, `F0012`, `F0101`, `F0411`, `F0911`, `F4311`,
  `F43121`) only breaks a tie or names one the columns don't, and it loads only with every column it needs. The parts
  of one table are one table, in the order of their names; a file that is a copy of another (the same content under
  another name) is loaded once and said (B-3133), and a `*` or `?` the shell left as typed (Windows' cmd) is expanded by
  the command (B-3134). A file of JD Edwards' bank accounts (F0030) left in the folder is said and never loaded
  (AP Coder loads no supplier bank accounts from a file, D-353, B-3407): a file whose name starts with F0030 (any
  case) is one whatever its columns, nothing of it read; else a CSV file by its column titles (under title lines too,
  nothing under them read), a workbook's sheet by its header row (B-3428, B-3431). Titles are a bank file's when they
  have an F0030 column (AYCBNK, AYBNK, AYTNST, AYIBAN, AYSWFT), a bank account number (Bank Account Number, Bank
  Account, CBNK...), or a routing number (Bank Transit Number, Transit, Routing Number, ABA, IBAN, SWIFT) beside an
  account number, unless they are a supplier list's (its name and number columns and one more only a supplier list
  has: its search type, hold, terms, tax ID...) or any other titles a report's reader recognises (the voucher list,
  the G/L lines, the open PO lines...). Such a report, widened with bank columns, is that report: loaded as without
  them, the bank columns never taken (no reader has a title of theirs) and said once not read, by its load and its
  dry run alike, the exit code the load's own (B-3429, B-3482). On the JD Edwards files page of several CSV files only
  the reports' are kept until Load all (B-3431). A supplier list uploaded on a page waits whole in the database until
  its Load, an hour at most, a person's tax number and an employee's row in it, and is erased when it goes; no backup
  holds it (docs/KNOWN_LIMITS.md item 15, N-258, D-405); this command keeps none of it. No page of JD Edwards' data
  keeps an upload holding supplier bank accounts (B-3442): on each card of the JD Edwards files page, Load all's
  workbook or CSV files, and the Suppliers, Purchase orders, GL accounts and cost centers, To key into JDE's list and Learning's
  past coding uploads, a file named for
  F0030, or whose column titles on any of its first rows (of any sheet) hold them (a bank file's, or a supplier list's
  widened with them), is refused in words saying what to do (take those columns out of the report, or load its folder
  with this command, which reads the file where it lies), nothing of it kept, not even until its load; among several CSV
  files, that file alone, said on its row and by Load all. The company's own bank accounts list (the Bank accounts tab
  of `/accounts`, its template's columns: a code, an account number and only that list's other columns) is no supplier
  bank file: it loads on that tab, and the JD Edwards files page says it is none of its reports. That tab and the
  Supplier statements page's upload refuse suppliers' bank accounts by their column titles alone (B-3462): JD Edwards' bank
  accounts by address (an address number beside a bank account number, by F0030's names or the form's titles) or a
  supplier list widened with bank columns, nothing of it kept; a file there is never refused for its name (F0030 holds
  the company's own G/L bank accounts too), and a statement printing the supplier's remit-to bank details loads.
  Only rows of column titles are looked at, never a row of data under them (B-3457).
  Tables: `companies fiscal aai chart units terms tax suppliers vouchers journal pos receivers`
  (`jde --help` names them).
* **Order.** As the workbook's Load all: companies, fiscal date patterns, AAIs, chart, business units, terms, tax
  areas, suppliers, vouchers, past coding, purchase orders, receipts. A table that fails is said with how much of it was loaded; the tables loaded before
  it stay loaded, and the rest are loaded.
* **Memory.** The voucher list (grouped by company, document type and document: J-29), the G/L lines (and their G/L
  date) and the supplier master (by number) are read a row at a time and loaded in chunks of `--chunk-rows` (5,000) at
  most, cut only where a group ends. The rows are read once first to count them and find the groups whose rows are
  apart: a pull split by company, period or part may put a voucher's later row (a void, a retainage release) in another
  file. Those groups' rows are put together through temporary files on disk and loaded after the rest, so each voucher
  and document is loaded whole, kept as the same rows sorted would be, with memory bounded as before. A voucher list
  without the pay item extension, or G/L lines without the line number (the rows' own key, J-29), is put together the
  same way, a voucher's rows in the order the pull gave them, and the load says that a later pull of a voucher or
  document then takes the place of the whole of it kept. Each chunk of G/L lines is a journal file of its own, "FILE (rows a-b)": loading the same pull again adds
  nothing, and a void in a later chunk, file or run takes the original out of the learning (B-3107), a chunk of voids
  alone too (B-3131). The purchase order lines of CSV files are loaded `--chunk-rows` rows of whole orders at a time,
  what is told of the whole pull told first (B-3310); a workbook's sheets of them are one load. The chart and the
  business units are read within the chart reader's bounds. The
  receipts (F43121) are kept by the table's whole key (J-29), a row loaded again replacing itself, so their rows need no
  order: they are loaded `--chunk-rows` at a time wherever the count falls.
* **Modes.** `upsert` (the default) adds and updates and never closes or deletes. `replace` makes the pull the whole of
  each table it has: the open orders of its companies and order types it no longer lists are closed (D-361), the voucher
  list is emptied first (with `--by-company`, only the vouchers of the pull's companies), every journal file is
  forgotten first; suppliers are refused (never deleted), and so are the G/L lines with `--by-company` (a journal file
  holds several companies' vouchers). The receipts: `upsert` adds and replaces by their key, `replace` clears them first
  (with `--by-company`, only those of the pull's orders' companies). The companies, fiscal date patterns, AAIs, payment
  terms and tax areas are merged by their table's key in the default mode and, with `replace`, take the place of
  those loaded, refused when the pull lists under half the rows loaded unless `--yes` (J-95); with `--by-company` the
  companies and the AAIs, the two that hold a company, replace only the rows of the pull's companies (each refused
  against its own rows), those of a company the pull does not hold staying, said with how many stayed and of how many
  companies (company 00000's default AAIs are a company like any other: replaced when the pull has them, else kept),
  while the other three, which hold none, are replaced whole; the chart is merged by account in the default mode (B-3278) and,
  with `replace`, loads as its card does: only the pull's companies' accounts are replaced, the others kept, and a
  company with under half its accounts is refused as cut short unless `--yes` (B-3304); the business units are
  merged by their code in the default mode and, with `replace`, each company's take the place of its own as their card
  does, refused when that leaves a company under half its units unless `--yes` (B-3270).
* **A refresh pulls only the rows changed since the last pull** (each table's Date Updated, `UPMJ`, on or after the
  last pull's date, J-71), loaded in the default mode: what is kept is merged with it by each row's own key, never
  replaced by a part. A table nothing changed in, its report's column titles and no row, is said so ("nothing changed
  since the last pull") and counts as loaded; with `--mode replace` it is refused, nothing emptied (B-3472). On a
  first load, nothing of the table kept yet, the chart, the business units and the set-up tables are refused instead,
  and the open PO lines and the receipts said as none to load (B-3480). The receipts and the suppliers are kept by row
  as well, the business units by their code
  (F0006's key, J-29: none removed, B-3270), the chart's accounts by their business unit, object and subsidiary
  (F0901's key, J-29: none removed, B-3278), the payment terms by code, the tax areas by area and expiry date (an
  area's other dated rows kept), the companies by company, the AAIs by item and company and the fiscal date patterns
  by pattern and the day the year begins (their tables' keys, J-95: none removed; the load says how many changed,
  how many are new and how many stayed; their cards and Load all of a workbook take a file as the whole table, so a
  refresh of them is loaded with `jde import`, or as CSV files by Load all: Load all of a pull's CSV files merges them
  by key, as `jde import` does), and the open PO lines by their order's company, number, type and suffix
  and their line number (F4311's key, J-29, B-3279): a refresh's line takes the place of its own line kept, the
  order's other lines stay, and a line it marks closed or cancelled (next status 999, or a closing last status in
  Settings) leaves its order, the order closed when none is left open; the order's hold code and retainage flag are
  the refresh's rows', and it stays waiting for an approval while a line kept is on it (B-3287). A line with no line
  number (the pull has no such column, or its cell is blank or not a number) has no key to merge by: an order the
  refresh gives keeps the refresh's own such lines, those kept before taken out (the load says how many), so a pull
  without line numbers can be loaded whole, not refreshed line by line (B-3508). Lines with no line number given for
  an order kept with numbered lines that they may be (the pull gives the order no line with a number, or gives some
  by number but not every line kept, none of which is without one) would leave those lines kept beside them, twice:
  such a refresh is refused for the whole table before any of it is written, a dry run saying so too, with how many
  orders and lines kept, and `--yes` does not load it; put the Line Number column back in the report and pull again,
  or load the whole pull with `--mode replace` (on the page: as the whole pull; Load all loads a workbook so)
  (B-3519). Joined to their
  header (F4301), pull the lines whose own Date Updated or whose header's is on or after the last pull: an order
  whose header alone changed (a hold put on or taken off, its retainage) then comes with every line, each merged by
  its key, the header's values taken, nothing doubled or counted as received again, and said as the header alone
  changed (J-85, B-3381). **Pull the refresh of the PO lines by Date Updated without a filter to
  open lines only**: one so filtered can't show a line closed since, which only a whole pull loaded with `replace`
  takes out. The voucher list by pay item (F0411's key: company, document type, document, pay item and pay
  item extension, J-29): a pull's pay items take the place of the same pay items kept, a new one is added, the others
  stay, and the voucher's gross is the sum of those kept, a void of one pay item taking that pay item out (B-3257).
  The G/L lines by line (F0911's key beside the document and its G/L date: the line number `JELN`, and `EXTL` when
  the pull has it): a document's lines pulled take the place of those kept of their number (B-3259). So the pull must
  hold the **pay item, pay item extension, line number and line extension columns** (the build sheet's `RPSFX`,
  `RPSFXE`, `GLJELN` and `GLEXTL`; a G/L pull without the line extension loads as before, its lines told by their
  number). The build sheet's G/L lines report pulls **only the vouchers' own document types, posted (Posted Code P),
  in the actual amounts' ledger (AA)**, and leaves out JD Edwards' automatic entries (document type AE: the payable
  and tax lines the post adds, J-90), which AP Coder leaves out, counted and said, if they come (B-3390). A row whose
  amount, account or document number can't be read is left out too, said once for the table under its warnings (in
  `--json` too) with the files it is in, and counted as skipped, not loaded (B-3485); so are the documents voided in
  JD Edwards (V) or that it reverses by itself next period (R), the lines of another ledger and total rows, each said once in
  the reader's words, the entries it reverses with their rows, so the rows said add up to those skipped (a void's
  rows count as loaded: they take its voucher out of the learning, B-3486, B-3513). Without the pay item extension a voucher list replaces each voucher it lists, as before; without the line
  number a document is never replaced by fewer lines that do not balance: it is kept as it was. Every load says what
  it changed of what was kept: the vouchers whose gross and the documents whose lines it changed, and those kept as
  they were, the first ten by document number (in `--json` too). A voucher kept by an older build, or by the JD
  Edwards sync, is taken whole from the first pull that lists it (the load counts such vouchers whose gross it
  changed and says a whole voucher list settles them; the duplicate check finds an invoice keyed again by supplier,
  number and sign, whatever the gross: B-3416; one such voucher a refresh shows only voided or adding up to nothing
  is left as kept, not taken off, counted and said, `kept_whole_left` in `--json`, until the sync reads it again or
  a whole pull is loaded with `--mode replace`, which takes it off when it really is voided: a pull merged into what
  is kept can't tell a whole voucher from the rows changed since), and a document kept without line numbers takes them
  from the first pull that lists all its lines (B-3266): make the first refresh after such an update a whole pull. A
  delta never shows a row deleted in JD Edwards (an unposted voucher, a pay item or a line deleted): only a
  `--mode replace` pull does (docs/KNOWN_LIMITS.md), so pull the whole tables and replace from time to time (a month
  end).
* **Dates that read two ways** (03/04/2026, J-73): each table's date columns keep the order their loads showed, and a
  pull that cannot tell (a refresh of days 1 to 12) reads them so, said ("as this table's earlier pulls showed", or
  "as chosen on the JD Edwards files page" when a person's choice gave the order kept, not a pull). A
  pull that shows the other order than the one kept is refused before anything of the table is written, both said (a
  file from another tool, or a mistake), unless `--yes`, which keeps its order. With nothing kept and nothing told,
  `--dates` (kept, as the Dates setting on the JD Edwards files page, whose loads follow the same rule, as do the
  To key into JDE page's voucher list and the What was learned page's past coding) decides; with
  neither, as before, said: the G/L lines month first, the voucher list's dates kept as written (B-3273), the
  receipts' dates kept as written, not read as dates, with what to do to load them again (B-3564).
* **What a replace refuses**, emptying nothing: a voucher list or G/L lines with no row (a query that found nothing,
  B-3124); and, since a CSV pull has no totals row for the page's cut-short guard to read (B-2434), a pull with fewer
  than half the vouchers (the G/L lines: documents; the receivers: rows) kept now for the companies it covers (of every
  company when the replace empties every company's: without `--by-company`, and the past coding always, B-3138), saying
  the two counts, unless `--yes` is given (D-369); and a purchase order pull that would close more open orders of its
  companies and order types than it lists (a part missing), saying how many it would close, unless `--yes` (B-3194);
  and a table whose numbered parts skip one (P01 and P03 without P02, or P02 without P01), naming the file missing,
  unless `--yes` (B-3214; the default mode loads it, saying so), or whose numbered parts are saved in two file types
  (P01.csv beside P02.xlsx, or one part saved as both), unless `--yes` (B-3503; the default mode loads them as one
  table, saying so); and G/L lines or a printed Transaction Journal some
  rows of which can't be read (an amount, account or document number), saying how many and in which files, unless
  `--yes`, which replaces the past coding without them (B-3495; the default mode loads the rest, saying so, as the
  JD Edwards files page's card does, which replaces nothing). G/L lines none of whose rows can be read are refused
  in either mode, as the page refuses such a file.
  The printed Transaction Journal has no document numbers, so the past coding is compared by its G/L lines' documents
  only. A replace that fails part way keeps nothing of that table: it is emptied and loaded in one transaction, and
  what was kept stays as it was (B-3192).
* **`--dry-run`** tells and counts every file and writes nothing (the database is opened only to compare a replace with
  what is kept, and only when it is up to date); a table the load would refuse before reading its rows one by one
  is said as not to be loaded, with the real run's words and counts (and how `--yes` loads it), in its text and under
  `--json`, exit code 1: any of the replace's refusals above, a set-up table, chart or business units file the load
  refuses as short, the suppliers with `--mode replace`, the past coding with `--by-company`, a file of no row
  of any other table with `--mode replace` (B-3484), and a vendor information list saved as CSV (B-3483). It
  reads the column titles and counts the rows but does not read each row, so a file whose rows are bad is refused by
  the load alone (docs/KNOWN_LIMITS.md). A report's bank columns are said as not read, in the load's own words; **`--json`** says `{ok, tables: {TABLE: {files, read, imported,
  skipped, warnings, changed, said}}, unknown, busy}`, and `stopped` too when the order of dates given with `--dates`
  could not be kept (why; nothing loaded, B-3440); `busy` is written every time, empty unless another load held the
  lock (who is loading) (`changed` only when the load changed what was kept: how many `vouchers`
  or `documents`, and `first`, their first document numbers; `said`, what the load says beside its counts and
  warnings, as printed: the rows that came twice, the advice for a file without its rows' key column, how its dates
  were read and why, the notes on raw numbers, a receivers file of vouchers' matches alone, B-3362). Exit code 0 when
  every table was loaded, 1 when one could not be (in a dry run: would not be), 2 when no file is a report it loads (or the options do not go
  together).
* **Its output read by a program that stops** (`| head -1`, `| more` quit early): a load stops printing and loads on
  to its end, its exit code its own; a dry run ends there with exit code 1; no traceback either way (B-3465).
* **Its window closed** ends the command, as any kill does (on Windows within 5 seconds; on Linux and macOS at once):
  the table a `--mode replace` was replacing keeps what was kept before it, and the tables it had replaced before it
  stay replaced; a default load keeps the tables and the chunks it had loaded. Run the same command again: it ends
  where a load never cut short ends. A `backup restore` whose window is closed ends too: the
  state before it was backed up first, and the next start says it did not finish; run it again (B-3524).
* A report the command does not load yet is added to `jde_import.REPORTS` (a key, its table's name, its file name
  prefixes, its loader) and its place in `ORDER`.

**Pulling the tables: the values AP Coder expects.** Make the pull through a report writer (ReportsNow with the build
sheet, or any tool that applies JD Edwards' data dictionary), so each number comes as E1's screens show it: a tax rate
of 5% as 5.000, PO line 1 as 1.000, $1,234.56 as 1234.56. A query straight on the tables gives the numbers as they are
stored, without their decimal point (5000, 1000, 123456: J-67); its dates as CYYDDD are read either way (J-01). What
AP Coder does when it meets stored values, on the card, its preview, Load all and `jde import` (its dry run too):

* **Tax rates** (F4008): a file whose every rate is above 100, which no percent is, is read with three decimals (5000
  as 5.000%) and says so (J-68, B-3224); where only some are, those rows are left out and their areas named. Each
  area is then compared with its province's taxes as before, which shows a wrong guess.
* **Line numbers** (F4311, F43121): a JD Edwards file whose every line number is a whole number of 1000 or more is
  read as E1 shows it (1000 as 1.000, 1010 as a line split off it, 1.010) and says so (J-69, B-3227, B-3256), so the keying
  sheet gives the line Voucher Match shows. An order with a line 1000 beside a line 1 is read as written.
* **Amounts** are never changed: one cannot be told from a whole-dollar amount. A file is warned on ("the amounts
  of this file look as if written without their decimal point...: check one against JD Edwards before relying on
  them") where it proves it, a PO line's or a receipt's quantity times its unit cost off its amount by a power of
  ten, or, for the voucher list and the G/L lines, where 50 amounts and not one has cents (`erp/jde_raw.py`,
  B-3233). Export them again through the report writer.
* **Percents** other than the tax rates: a retainage percent above 100 is not read and its order is named (B-3235);
  a payment terms discount of 20% or more is not worked out, and the terms card says so.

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
nothing is saved at load. PB is read and never offered (the G/L bank account is Settings', D-66). The past coding
kept keeps the kind each line was read with: AAIs loaded after a past coding read with no tax object change none of
its lines, and the same lines loaded again add nothing, so the AAIs' load says so when they name a tax object, and
the past coding is loaded again (forgotten and loaded again, or `jde import --mode replace`) to read its tax lines.

**Fiscal date patterns (F0008, D-375).** Card 12 reads each pattern's year (DTPN, DFYJ) and the last day of each of its
14 periods (D01J to D14J, J-61). The companies (card 9) keep their pattern (DTPN; blank is R) and the day their year
begins (DFYJ), and A/P's current period and the day its year begins (blank: the G/L's, J-62), read only under the titles
`coding/companies.py` `COMPANY_ALIASES` lists: their field names and data dictionary titles are not on Oracle's public
pages, so a file without them offers nothing, never a guess. With both loaded, card 12 offers each company's open
period, the first to the last day of its A/P current period, for Settings → JD Edwards E1's company values (D-301):
companies of the same pattern, year and A/P period (J-61: many share one) are one row, whose one click sets each one's
own (D-416). With no company's A/P current period loaded (no companies, or no such column), card 12 offers one pick
of the patterns' periods, each with its dates, for Settings' single open period (D-182, D-419), each company's own kept.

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
* **Step 2 (vouchers)**: on To key into JDE, a JD Edwards batch gets a *JD Edwards API* part: **Dry run through the API**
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
