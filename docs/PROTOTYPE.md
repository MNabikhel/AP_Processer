# AP Coder: the prototype on one Windows laptop

For one person trying AP Coder on their own Windows 11 laptop, with their department's own JD Edwards exports. It
takes an afternoon. Nothing leaves the laptop: the invoices, the exports and the models all stay on it.

The other guides describe more than a prototype needs (a server, a mailbox, purchase orders). Start here, and open
them only when this page points to one.

## What it does

You drop supplier invoices (PDFs, scans, phone pictures) into AP Coder. For each one it:

1. reads the supplier, the invoice number, the dates, the amounts and every line;
2. codes each line to a JD Edwards account, `business unit.object.subsidiary`, that exists in your chart and can be
   posted to, and suggests the 30-character remark;
3. works out the tax on every line and checks that the invoice adds up;
4. shows you the invoice beside its lines, with a reason for anything it was not sure of;
5. after you approve, puts the voucher on a keying sheet (Excel) to key into JD Edwards, or in a batch file.

It learns from the voucher journal of past invoices (any period: the more history, the better) before the first
invoice, and from every approval after it.

## 1. Install (once, about 20 minutes)

1. **Python 3.11 or newer** (3.12 to 3.14 are tested) from python.org, with *Add python.exe to PATH* ticked.
   Nothing to do if the laptop has one.
2. **LM Studio** (0.4.8 or newer), with two models: a chat model (Gemma 4 12B) and the page reader (OvisOCR2).
   [LM_STUDIO.md](LM_STUDIO.md), "Using Gemma 4 12B", has the download links and the settings. On an 8 GB graphics
   card the two together spill a little into the computer's memory: slightly slower, nothing else.
3. **AP Coder:** unzip it to a folder OneDrive does not sync, for example `C:\APCoder\app`, and double-click
   `APProcessor.bat`. The first time it sets itself up, puts an *AP Coder* shortcut on the desktop and opens the
   dashboard in your browser. From GitHub's ZIP it downloads its packages and reading models once, and says so
   first; from the offline bundle it downloads nothing.

   The first double-click checks what is there: packages already good enough are kept, only missing ones are
   downloaded (about 230 MB). With another AP Coder installed it asks *Update it to ...? [Y/n]* first (No changes
   nothing); an older ZIP sets up nothing. A company network that blocks the downloads: it stops before setting
   anything up and says what to do (another network once, such as a phone's hotspot, or ask IT).

Every day after that: start LM Studio (*Developer* → *Start server*), then double-click *AP Coder*. Keep the black
window open: closing it stops AP Coder.

**Signing in.** The dashboard opens on *Log in* (D-243). The first time, type the username **admin** and the
password **admin**: it works only in a browser on this laptop, and only until you have chosen your own password.
AP Coder then asks for your name (filled in with the one on your approvals) and your own password (at least 12
characters, not "admin" and not your name), and sets up an authenticator app on your phone: scan the QR code, type
the 6-digit code it shows. After that you log in as **admin** with your password and a code from the app; left
unused for 8 hours, or after 12 hours in all, it asks again. A code refused again and again: check that the laptop's
clock and the phone's show the right time. Colleagues on other computers can't open it: to let them in, see
"Several people" at the end. A laptop that ran an earlier AP Coder asks for this sign-in too, at its first start
after the update: its invoices, approvals and settings are all kept.

If you can't sign in, **close AP Coder's black window first** (these commands apply when AP Coder starts again),
double-click `scripts\terminal.bat` in AP Coder's folder, type one of these, then double-click *AP Coder* again:

- forgot your password, lost or changed your phone: `python -m ap_coder users reset-2fa admin`. It shows a
  temporary password: log in as admin with it, choose your own again and set the app up again;
- no phone at hand at all: `python -m ap_coder users sign-in off`. AP Coder then opens without signing in, for
  whoever uses this laptop; `python -m ap_coder users sign-in on` turns it back on.

Going back to the older AP Coder (the version before this sign-in): it refuses this data folder at each start, as a
team's; it opens it only with `APProcessor.bat --without-sign-in`, typed at every start.

A new installation shows the short menu ("Simple screens"): **To review**, **Add invoices**, **To key into JDE**,
**Find an invoice**, **What was learned**, **Rules**, and under **Setup**: GL accounts & tax, JD Edwards files,
Suppliers, Activity, Settings; then Help. **Settings → About → Screens** (*Everything*) shows every page again.

AP Coder's commands (`python -m ap_coder ...`, in sections 2, 4 and 6) are typed in **`scripts\terminal.bat`**:
double-click it in AP Coder's folder for a command prompt there with AP Coder's own Python. A plain command prompt's
`python` is not AP Coder's and does not have its packages.

A laptop that ran an earlier AP Coder keeps its data folder (`%USERPROFILE%\APCoder`). The double-click sets it up
by itself, once, before the dashboard opens. With no invoices in it but the demo invoices: as a new installation,
the demo invoices removed, the short menu and the keying sheet, said in one line in the black window. With invoices
of your own, or GL accounts or a tax setup of your own: it asks *Use the short menu and set up JD Edwards keying (the
keying sheet)? [Y/n]* (Enter for yes); your invoices and settings are kept either way, and JD Edwards settings
already set up (anything but supplier numbers, terms codes, bank accounts or the worksheet's answers) are never
changed: then only the menu changes, asked as *Use the short menu?* when you have invoices of your own. A folder
where the simple screens were chosen before they set up keying is set up the same way. If the set-up cannot be
done, the black window says so in one line, AP Coder starts as it was, and the next double-click tries again.

Answered No, the first time you open **To review** a card says what is new and asks once: **Use the simple
screens** (which also sets up keying for JD Edwards) or **Keep every page**. Demo invoices still loaded: click
*Demo invoices loaded* at the foot of the menu (or **Remove the N demo invoices only** on that card); only the demo
invoices go, your own stay. As a last resort, to start clean: close AP Coder's black window, rename the data folder
(`%USERPROFILE%\APCoder` to `APCoder-old`: nothing is deleted), then double-click again (the window says the
folder is not there any more and a new, empty one is made).

## 2. Look around with a made-up company first (optional, 5 minutes)

To see the whole path before loading anything of your own, make a second data folder with a made-up company in it:

```
set AP_PRIVATE_DIR=C:\APCoder\try
python -m ap_coder demo --company
python -m ap_coder serve
```

Type these in `scripts\terminal.bat`. `demo --company` loads a made-up chart, suppliers, a year's journal and
seven invoices to review; `serve` opens them in the browser, without signing in (the data is made up), on the next
free port while your own AP Coder is open (the window says "AP Coder is running at ..."). When you are done, press
Ctrl+C in that window, close it (it still points at the made-up company) and delete `C:\APCoder\try`. Your own data
folder (`C:\Users\<you>\APCoder`) is never touched.

## 3. Load your JD Edwards files (once, about 15 minutes)

**Setup → JD Edwards files** takes five exports, and seven more if you have them, each exactly as JD Edwards gives it:
no column to rename, no row to delete. *What is loaded* ticks off what is loaded.

**All in one workbook.** If you query JD Edwards' tables in ReportsNow with the build sheet, put every report in one
Excel workbook, a sheet each (the sheet names do not matter), and drop it on **All your JD Edwards reports in one
workbook** at the top of the page. Each sheet is told by its column names (the build sheet's titles, or JD Edwards'
field names such as MCU, GMMCU or F0901.GMMCU) and shown first: the report it is, its rows (and how many of each
company), the columns found and any missing. A sheet that is none of the reports is listed and left alone; two
sheets of the business units with a company in both are both left out, said. The chart in several sheets loads as
one: every sheet read and checked, then put in place at once (a company split across sheets is loaded whole). A
ledger or past coding split into several sheets (by company or year) loads as one, an overlap counted once. The open
PO lines too: **Load all** closes each open order of their companies and order types that no part has (closed in JD
Edwards since); card 6 does only when you choose "The whole pull" (its preview says how many orders the
file doesn't list), as a pull too big for one file loads one part at a time; a refresh of only the lines changed since
your last pull is loaded there with "The lines changed since my last pull", each line merged into its order. **Load all** loads them in the order below, the companies, the fiscal date
patterns and the AAIs (cards 9, 12 and 11) first, so the past coding is read with the AAIs' tax objects (past
coding kept before them keeps its lines' kinds until it is loaded again);
each card's own upload stays for one file at a time. The same box takes a pull's CSV files chosen together (up to 24,
200 MB in all): each file is a row of the same table, the parts of one report load as one, and **Load all** loads them
as the folder command below does: it adds and updates, and closes no purchase order.

**The whole chart, every company's** (F0901 unfiltered: millions of rows, too big for a workbook): save the
ReportsNow query as tab-delimited text (*Unicode text* or UTF-8) and load it from `scripts\terminal.bat`:

```
python -m ap_coder chart import --chart "F0901 all companies.txt"
```

Split into several files, name each: `--chart "part 1.txt" --chart "part 2.txt"` (one load; a company in two
files is loaded with both, and is never refreshed from only one of them later). It says the rows read, accepted and
rejected (with why and the first rows of each reason), and each posting edit code with its accounts and whether AP
posts to it; the chart card shows the same. A refresh with far fewer accounts than now is refused, the chart left as
it was, unless you add `--anyway` (on the chart card: tick that it is what JD Edwards has now, then Load anyway). Every account is kept; only those AP posts to are offered (Settings → JD Edwards
E1 → Accounts AP posts to, where a code JD Edwards' own list does not have waits for you to decide, and where the
**companies in the pilot** are set: an invoice of another company is held).

**A pull in many files** (each report saved as CSV, a long one in parts of up to 10,000 rows such as
`F0911_00210_P01.csv`, `F0911_00210_P02.csv`): put them in one folder and load it from `scripts\terminal.bat`:

```
python -m ap_coder jde import "C:\JDE pull" --dry-run
python -m ap_coder jde import "C:\JDE pull"
```

A file of JD Edwards' supplier bank accounts (F0030) does not belong there: AP Coder loads no supplier bank accounts
from a file, and such a file is said by its column titles, nothing under them read. Uploaded on a page, a file holding
supplier bank accounts (a supplier list with bank columns too) is refused and nothing of it kept (B-3442). The first line only says what each file
is and how many rows it has; the second loads them, in the order below (the AAIs before the past coding, as Load
all), each as its card would. One load of JD Edwards' files runs at a time: while one runs (this command, or a card or Load all
on the JD Edwards files page), another is refused at once with who is loading and since when, nothing loaded, and is
simply run again once the first has finished (D-399). The parts of one report are one load, and a long report needs
no sorting: the rows of one voucher or G/L document may be in any of its files (a void or a retainage release in a
later part) and are put together before they are loaded, each voucher and document whole. Loading adds and updates
and never closes or deletes; when the folder is the whole pull, add `--mode replace` to close the purchase orders it
no longer lists and load the voucher list and the past coding afresh
(`--by-company`: the voucher list, the companies and the AAIs of the pull's companies only); a replace with fewer than half the vouchers kept
now is refused, saying both counts, until you add `--yes`. A report that fails is said, and the ones loaded
before it stay loaded. `--only vouchers journal` loads only those (`python -m ap_coder jde --help` lists them). Each
table's lines are printed as soon as it is loaded, and a table of many files or rows says it is being read as it
starts, so a first load of many minutes is seen to move; with `--json` those starts go to the error output and the
standard output is still the one JSON document.

**A refresh can be only the rows changed since the last pull** (each report filtered on its Date Updated, UPMJ, on
or after the last pull's date), loaded the same way, without `--mode replace`: a voucher is kept by its pay items and
a G/L document by its lines, so a pull holding one paid pay item of a voucher, or one changed line of a document,
changes only that pay item or line. The receipts and the suppliers are kept row by row too, the business units by
their code, the chart's accounts by their business unit, object and subsidiary, the PO lines by their order and
line number, the payment terms by their code, the tax areas by area and expiry date (an area's other dated rows
stay), the companies by company, the AAIs by item and company and the fiscal date patterns by pattern and year (a
refresh adds and updates them, and removes none; the load says how many changed, how many are new and how many
stayed). The cards of those five tables, and Load all of a workbook, take a file as the whole table: one listing
under half the rows loaded is refused with both counts (a card loads it with Replace them all the same ticked), so
load their refresh with `jde import`, or as CSV files by Load all: Load all of a pull's CSV files merges them by key,
as `jde import` does. **Pull the refresh of the PO lines by Date Updated
without a filter to open lines only**: a line closed or cancelled since is then in it, marked so (next status 999,
or a closing last status), and leaves its order; a refresh filtered to open lines can't show it, and only a whole
pull loaded with `--mode replace` takes it out. For the merge by row the voucher list must have the Pay Item and Pay
Item Extension columns (RPSFX, RPSFXE) and the G/L lines the Line Number and Line Extension (GLJELN, GLEXTL), as the
build sheet has them (a G/L pull without the line extension loads as before, its lines told by their number). Each load says the vouchers
whose gross and the documents whose lines it changed; look at them the day it happens. The first refresh after
updating from an AP Coder that kept neither (before B-3257) is a whole pull: what was kept before has no pay items or
line numbers to merge into. Such a pull can't show a row deleted in JD Edwards: pull the whole reports with
`--mode replace` from time to time (a month end).

**Pull through ReportsNow, not straight from the tables.** AP Coder expects each number as JD Edwards' screens show
it (a 5% tax rate as 5.000, PO line 1 as 1.000, $1,234.56 as 1234.56), as ReportsNow writes it with the build sheet.
A query straight on the tables writes them without their decimal point (5000, 1000, 123456). Met with such a file,
the card, Load all and `jde import` say so: tax rates all over 100 and line numbers all 1000 or more are read as
JD Edwards shows them; amounts are never changed, only warned on ("check one against JD Edwards before relying on
them"): export that report again through ReportsNow. More in docs/JDE_E1.md, *Pulling the tables*.

| # | File | What it gives AP Coder | From JD Edwards |
|---|---|---|---|
| 1 | Chart of accounts (Excel) | every account string a line may be coded to, and which can be posted to | account master |
| 2 | Business units (Excel) | their names, which are closed, and each one's tax rate/area (what JD Edwards offers a voucher on it) | business unit master, with its Tax Rate/Area column |
| 3 | Suppliers (Excel): two exports, loaded one after the other in either order | the supplier master's grid: supplier numbers, names, payment holds, and each one's tax rate/area and tax explanation code (what JD Edwards offers a voucher of it); the vendor information list: each supplier's tax ID, currency, payment terms, address and e-mail | supplier master; vendor information list |
| 4 | Past invoice coding (CSV, or Excel) | what each supplier's lines were coded to, and their remarks, of any period (the more history, the better the suggestions); several files add up | the Transaction Journal, saved as CSV; or the G/L lines of the vouchers (F0911) from ReportsNow: only your vouchers' own document types, posted, ledger type AA; leave out JD Edwards' automatic entries (document type AE, the payable and tax lines the post adds), and load the AAIs (card 11) first: without the post's tax lines, they are what tells a tax-account line keyed by hand from AP's coding (loaded after it, they change none of its lines: forget the past coding and load it again, or load the G/L lines again with `jde import --mode replace`) |
| 5 | Invoices already in JD Edwards: the voucher list (Excel) | the duplicate check, and the voucher and batch numbers; several files add up | supplier ledger inquiry, or F0411 from ReportsNow |
| 6 | Open purchase order lines (Excel) | the lines an invoice quoting a PO is matched to; a subcontract's retainage percent (Retainage %) for its progress billings | Work With Order Details, or F4311 from ReportsNow joined to its order header F4301 (order types OP and OS, and your company's own order types that invoices bill) |
| 7 | Payment terms (optional) | what each supplier's terms code means (N: Net 30), for the due date | F0014 from ReportsNow |
| 8 | Tax areas (optional) | JD Edwards' tax areas and rates, compared with the ones Settings gives each province | F4008 from ReportsNow |
| 10 | Receipts (optional) | what each PO line received, receipt by receipt, for an invoice matched to receipts (3-way); a file loaded again replaces its own receipts | F43121 from ReportsNow (match types 1 and 4), its whole key: match type, order number, type, company and suffix, line, number of lines, receipt document |
| 11 | AAIs (optional) | the payable and tax objects JD Edwards posts a voucher's own lines to, offered with one click each | F0012 from ReportsNow: item, company, business unit, object, subsidiary, description, every company's (00000's too) |
| 12 | Fiscal date patterns (optional) | with the companies' A/P current period, each company's open period, offered with one click | F0008 from ReportsNow: the pattern, the day its year begins, the last day of each period |

With box 6 loaded, tick **PO-matched vouchers** (Settings → JD Edwards E1) only if you key an invoice on a PO by
matching the PO or its receipts in JD Edwards (Voucher Match); left off, as it starts, each voucher is keyed with its
G/L lines, so check that each line is on its PO line's job (*Use the PO's coding* puts it there).

Each card says which report to export and how (**How to get it**), the columns it needs and the optional ones (the
other names each is read by under *What each column is*), and has **Download a blank template** with those column
names to compare with your export. The columns can be in any order. Choose (or drag in) the file and click **Check
the file**: the card shows the file first, nothing loaded yet: its rows, each column it needs found as which of
your headers or missing, its other columns and its first 5 rows. **Load** is offered only when every column it needs
is there; a file without one is not loaded (the card names the missing column), and a file that belongs on another
card says which. A newer chart or business unit list replaces the older one; a newer voucher list is added to the one
loaded, each pay item taking the place of its own (tick **Replace the list loaded now** for it to be the whole list);
a newer supplier list adds the new suppliers and updates the others, and what you changed by hand is kept (below).

Box 3 takes both supplier exports and tells them apart by their column names; the build sheet's suppliers report (the
supplier master with its address book) is both at once. Each row goes to the supplier of its
number, so loading one never removes what only the other gives. The vendor information list lists the suppliers of
every company (about 20,000): it is read in a few seconds, its last row of totals is left out, and the summary says
how many tax IDs are business numbers. A tax ID that is a word (CHARITABLE, GOVERNMENT) or another kind of number
(a foreign one) is kept as written and compared with nothing. A person's own number is never kept with a supplier:
the suppliers report's Person/Corporation Code keeps a business's tax IDs (a US EIN too) and drops a person's, and a
tax ID of nine digits alone with no code (the vendor information list has none), whatever its spaces and dashes, is
kept as none, a US EIN as well; the summary says how many. Until its **Load**, the file you chose waits whole in the
database, an hour at most, a person's number and an employee's row in it; once loaded, or its hour over, it is erased,
and no backup holds it ([KNOWN_LIMITS.md](KNOWN_LIMITS.md) item 15, which says what a data folder used with an earlier
build can still hold). To keep none of it even for that while, load the export's folder with `jde import` instead
([JDE_E1.md](JDE_E1.md)).
An employee (search type E) is never loaded, nor a row of the *Search types never taken* on the same card: X (JD
Edwards' ex-employees) unless you change it; add your company's own there, and the load says how many rows of each
type it left out. A supplier of one of the search types your company gives retired
suppliers, if it has any, is put on hold: type them in *Search types of retired suppliers* on the suppliers report's
card before you load it (kept for next time). JD Edwards' subledger inactive code I only stops a number being used as
a subledger, so it holds no one unless you tick *Hold suppliers whose subledger is inactive (code I)* there, for a
company that also uses it for suppliers no longer paid; either way it is shown on *What is loaded*.
The boxes beside it take the search types and G/L offset classes that mark the companies of the group, if any.

**See what is loaded.** Once a file is loaded, *What is loaded* at the top links to its rows: a table with a search
box, filters, a count and *Download ... (Excel)* (codes keep their leading zeros; the *CSV* beside it is for another
program, as Excel drops them from a CSV). In the chart, the business units and
the suppliers, **Change** beside a row lets you correct it: an account's description, whether it can be posted to
and its meals tick; a business unit's name and status; a supplier's name, hold, note, tax numbers and terms. What
you change is kept when you load a newer file (the page shows what the file says beside it), and every change is in
**Activity** with who made it. Past invoice coding and the vouchers are a record of what happened: you can look and
download, not change; forget the file to take them out.

Under the chart, **The chart's settings** has three boxes worth a look:

- *Accounts never offered*: subsidiaries reserved for something else, so they are never suggested;
- *Words in a name that retire a business unit or a supplier* (for example DO NOT USE);
- *Home business unit*: where a line goes when nothing says otherwise.

Then **Save the settings** under them. **Settings → JD Edwards E1 → Accounts AP posts to** says which posting edit
codes take an invoice line (blank, and L, U and X ticked: a line coded to an L account asks for its subledger and
type, one coded to a U account for its units, under the line, filled from the PO or the past coding when they can be;
one coded to an X account keeps no subledger) and
lists the control accounts the past coding gives (the payable and tax objects), never suggested; add any other there
(retainage payable, for example), or take them from the AAIs (below). Its last box, *Fill the supplier's usual
account when only the business unit is unknown*, is off: on, such a line arrives filled with the unit the line names,
else the first offered, marked "Business unit guessed: check it", never approved without a person (D-412).

What the files do not say, or say for you to choose, is offered on the page, each with one click:

- a chart does not say which accounts are meals accounts, so the top of the page has a **Meals accounts** line that
  names the accounts that read like meals; **Mark these ... as meals accounts** ticks them. Until one is ticked, the
  GST/HST of a meal is claimed in full, not by half;
- once the business units are loaded, **Use company ...** under them makes the company they belong to JD Edwards'
  company number, which every voucher and the keying sheet carry;
- once the AAIs are loaded (card 11), each payable and tax object they give is offered: **Use as A/P trade payable**
  (item PC), **retainage payable** (PCRETN), **sales tax** (PT and PTyyyy), and **intercompany payable** for the G/L
  offset your group's suppliers carry (the offset classes typed on card 3) or one you tick. The bank (PB) is never
  offered: the G/L bank account is in Settings;
- once the fiscal date patterns (card 12) and the companies with their pattern and A/P current period (card 9) are
  loaded, each company's open period (the first to the last day of its A/P period) is offered: **Use as its open
  period** sets it in Settings → JD Edwards E1. Companies with the same dates are one row (**Which companies** lists
  them): **Use for these N companies** sets each one's own. The A/P current period and the year it is of are read only under the
  titles JD Edwards' data dictionary gives them (Period Number - Accounts Payable, Date - Fiscal Year Begins - A/P);
  a file without them offers no company its own, and card 12 says which column is missing. With no company's A/P
  period loaded, card 12 offers each period of the patterns instead: **Use as the open period of every company** sets
  Settings' single open period, a company's own kept.

**Setup → GL accounts & tax → Sales tax accounts** needs nothing for keying by hand: a new installation is already
set the usual way, GST and HST *Recoverable*, PST and QST *Not recoverable: add to each expense line's GL*. The
GST/HST that is recovered goes on the voucher's pay item (tax explanation code V) and JD Edwards posts it itself, so
it needs no GL account here; PST or QST stays in the line's expense. A company registered for the QST (it recovers
the QST as input tax refunds) sets QST *Recoverable* here and saves, which the keying set-up then keeps, and gives
Quebec a tax area of its own that holds the GST and the QST (**Settings → JD Edwards E1 → tax areas**): on the
GST-only area other provinces share, a voucher carrying a QST is held, as JD Edwards would take it as GST. Then set
**Settings → Review → Your province** (where goods are delivered to you): the tax check uses it for an invoice that prints no ship-to or bill-to. In the
same card, type **Your company's names** (the legal name and any other name invoices are addressed to, one a line):
a name printed there is the customer, never read as the supplier. JD Edwards' companies, once loaded, count too and
are listed under the box: an invoice one of them sends another offers that company under the **Supplier** box, to pick.

**Keying with your company's own tax areas** (D-391). The set-up above is the simple one, the fallback for a company
with no tax areas loaded: one GST-only area for the provinces without the HST, code V, the PST and the QST in the
expense.
A company that keys with its own tax areas and explanation codes (V, C, B, U, E) sets them up from JD Edwards:

1. Load the tax areas first (card 8, F4008).
2. If the company is registered for the QST and claims it (input tax refunds), set QST *Recoverable* on **Setup → GL
   accounts & tax → Sales tax accounts** and **Save tax setup**. Later starts and updates keep it, and your areas.
3. On **Settings → JD Edwards E1**, the tax areas card, click **Use JD Edwards' tax areas**. The page puts in each
   box the one area of JD Edwards' that fits it (a province's taxes at their rates, the GST-only area, the meals
   areas, the PST use tax areas) and lists what it changes and what it left and why (none fits, or several do: one
   click beside the box puts one in). Nothing is saved yet.
4. Choose each province's code. The code that fits its area is offered beside it, one click: C for an area of the GST
   and a PST the supplier charged (the PST stays in the expense), V for the GST or the HST alone, and for the GST and
   the QST when the QST is recoverable. Then **Save the tax areas**.

Until step 4 is saved, an invoice whose province's area in Settings is not one of JD Edwards' tax areas is held on
the review screen with an error to fix first (not one to approve anyway or key by hand): do steps 3 and 4, then
check the invoice again.

The keying sheet then keys each voucher on the area and code of its province. Two made-up invoices, as it shows them:

- **British Columbia** (code C, a GST and PST area): two lines, 860.00 and 424.00, GST 5% 64.20 and PST 7% 89.88,
  total 1,438.08. Gross amount 1,438.08; tax amount 154.08 on a taxable amount of 1,284.00, which a note splits
  into 64.20 that JD Edwards recovers and 89.88 of PST inside the G/L lines; the G/L lines 920.20 and 453.68 (each
  with its PST); the check line 1,373.88 + 64.20 = 1,438.08.
- **Quebec** (code V, a GST and QST area, the QST recoverable): one line, 2,360.00, GST 5% 118.00 and QST 9.975%
  235.41, total 2,713.41. Gross amount 2,713.41; tax amount 353.41 on 2,360.00, all recovered; the G/L line
  2,360.00; the check line 2,360.00 + 353.41 = 2,713.41.

When JD Edwards' supplier master gives a supplier another tax area than the one keyed, the voucher's block says which
to key: Standard Voucher Entry fills in the supplier's own.

**Bank accounts (optional).** JD Edwards' voucher entry takes a G/L bank account. To have each voucher carry
one, type your bank accounts on **Setup → GL accounts & tax → Bank accounts**: the account as you key it in
JD Edwards, a description, its currency, and a tick on the default of each currency, then **Save bank accounts**.
*Remove* takes one off the list. Where people sign in, an Approver or an Admin does this; a Clerk sees the list and
picks from it. With no bank account entered, nothing changes and nothing asks for one.

## 4. See how it would have coded past invoices (5 minutes)

Before relying on it, score it against what was really keyed. Both commands are typed in `scripts\terminal.bat` (a
new window, not the made-up company's of section 2), run on this laptop only and change nothing in AP Coder; the
reports go to `pilot_score` in the data folder.

```
python -m ap_coder pilot-score --journal --hold-out 2
```

AP Coder forgets the journal's last 2 months, learns from the months before, codes the last 2 months' lines from
their supplier and remark alone, and compares with the account that was keyed. It says the answer, also the first
paragraph of `journal_score.md`, for example: "Of 1,149 lines keyed in November and December 2024 (785 vouchers), AP
Coder would have coded 227 by itself, all of them the way they were keyed; for another 734 the keyed account was
among its first three suggestions; 188 it would have left to a person without the keyed account among them."

The number to trust it by is *of those coded by itself, how many were right*: it should be close to all of them.

The second command scores real invoices: copy about 50 past PDFs into the invoices folder and process them (section
5, step 1; nobody needs to approve them), then give it JD Edwards' voucher list and journal of the same period:

```
python -m ap_coder pilot-score --proposed --vouchers HEADERS.xlsx --journal R09321.csv
```

Its answer starts "Of 50 invoices read by AP Coder here ...": how many it found in the voucher list and the journal,
and how what it proposed compares with what was keyed; `proposed_score.md` has each voucher. [PILOT.md](PILOT.md),
"How well would it have coded past invoices?", explains every figure of both.

## 5. A day with it

1. **Add invoices:** **Choose files**, then **Process uploaded invoices**; or copy them into the invoices folder
   (**Open folder** on the page opens it), where the page lists them, then **Process N files**. A page of text takes
   a few seconds; a scan or a phone picture takes longer (the page reader looks at each page).
2. **To review:** each row says in words the first thing to fix. Open one: the invoice is on the left, its lines
   on the right.
   - **Account:** one box a line holds the whole string. A line AP Coder is sure of arrives filled, with why
     ("this supplier's usual account: 14 of 15 past lines"). A line it is not sure of is left empty with up to
     three accounts offered: pick one, or type a number or a word of the account's name. A string the chart does not
     have is refused, never replaced. The Account box's list has every account kept for the line: for a supplier
     billed to many business units, each unit its lines went to, the one the line or the invoice's ship-to or "Attn:"
     names first; when nearly all its lines went to one object.subsidiary, why names it and says to pick the
     business unit. A supplier not in the past invoice coding is offered the accounts other suppliers' lines like it went to.
   - **Remark:** suggested from the supplier's past remarks, 30 characters at most, yours to change.
   - **Tax:** every line says which tax it carries and how much, each tax its own amount ("read" when the invoice
     prints it on the line). A line taxed differently from the rest is marked. A sum that does not match the invoice
     is marked under the lines and in the findings; it does not stop the approval by itself, so look before
     approving.
   - **Supplier and tax ID** (with the vendor information list loaded): picking a supplier fills its GST/HST
     number under *More details* when the invoice shows none; a number that was read or typed is never replaced.
     A number that belongs to one supplier of the list picks that supplier when the box is empty, and offers it
     with one click (*Use ...*) when another supplier is chosen. A number that differs from the chosen supplier's
     is an error: *Approve anyway* with a reason approves it, and the keying sheet then says on that voucher
     "Tax ID differs from the supplier list: confirm before paying". Where people sign in, such a voucher waits
     for a second approval by an Approver or an Admin before it can be exported. The same nine digits with other
     digits after RT (123456789 RT0002 for RT0001) is another GST/HST account of the same business: a warning
     only, with nothing to fix, no reason to give and no second approval.
   - **Bank account** (once a bank account is entered): shown in the header, set to the one this supplier was
     last paid from, else the default of the invoice's currency; pick another from the list. An invoice in a
     currency no bank account is in gets a warning and is not held.
   - **Approve** (Ctrl+Enter). An invoice whose accounts are all guesses asks for a reason first.
3. **To key into JDE:** **Export N invoices** puts the approved invoices on a **keying sheet** and downloads it in
   the same click (Excel; **Download it again** if you need another copy): one block a
   voucher, the header fields JD Edwards asks for (supplier number, invoice number, dates, currency, gross amount, tax
   explanation code, tax rate/area, tax amount, taxable amount, the pay status and business unit when Settings set
   them, and the G/L bank account once bank accounts are entered), then one row a line (account, amount, remark).
   Print it or keep it beside JD Edwards and key from it.
   An invoice that is not ready is listed with why and is not put on the sheet. One approved anyway as keyed by hand
   in JD Edwards (the review screen said it must be keyed by hand) is never put on a sheet or a batch, even once the
   settings change: it is in JD Edwards already. To send it from AP Coder after all, reopen it and approve it again.
   Under **Other formats and tools** the
   same page makes the JD Edwards batch files (*JD Edwards E1 (Z-tables)*), for when the JDE team can load one.

What AP Coder leaves to a person, always with a reason: a supplier it does not know, a line it cannot code with
confidence, an invoice whose numbers do not add up, two tax areas on one invoice, a possible duplicate, a document
that may not be an invoice, pages it could not read.

## 6. Backups, and where things are

- Your data (invoices, the database, daily backups) is in the data folder, `C:\Users\<you>\APCoder`. An update of
  AP Coder keeps it.
- A backup is made once a day, at 17:30 while AP Coder is open, or at its next start when it was closed then
  (**Settings → Data & backups** changes the time). That page also makes one (**Back up now**), lists them and
  restores one; a second folder (a network drive, a USB disk) can keep a copy. `python -m ap_coder backup now` makes
  one too.
- A restore clears the second backup folder: set it again on **Settings → Data & backups** after one.
- **Setup → Activity** lists who did what.
- `python -m ap_coder doctor` checks the installation and says what is missing in plain words.

## What a prototype does not do yet

- **Several people.** This page is one person on one laptop. The same laptop can serve a few colleagues with
  sign-in during working hours: `python -m ap_coder share` in `scripts\terminal.bat` checks what is missing, says each
  next step (the certificate, the firewall rule; your own account `admin` is its first Admin), then serves until you close its window;
  the day's backup is made at the time set on *Settings* → *Data & backups* (17:30 unless you change it), so leave
  the window open until then or press *Back up now* first. Two steps are not yours alone: the firewall rule needs
  administrator rights, and the Windows licence is IT's to confirm ([SERVER.md](SERVER.md), "From one person's
  laptop to a few people on the same laptop"). Once `share` has made your Admin account, the *AP Coder* shortcut
  never opens this data without sign-in: a double-click sets AP Coder up (an update too) and runs `share` in the
  same window, which serves until you close it.
- **Purchase orders, statements, month-end and the other pages** are hidden in Simple screens, not removed.
- **Posting into JD Edwards by itself.** Vouchers are keyed from the sheet, or loaded as a batch file by the JDE
  team.
- **Tax advice.** The tax rules follow the Tax setup; have your tax team look at the cases it flags.

Stuck? **Help** in the menu, [QUICK_START.md](QUICK_START.md), "When you are stuck", and
[KNOWN_LIMITS.md](KNOWN_LIMITS.md).
