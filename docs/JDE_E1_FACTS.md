# JD Edwards E1 facts AP Coder relies on

How Oracle JD Edwards EnterpriseOne 9.2 behaves, where AP Coder depends on it, checked against Oracle's public
documentation. Before building on how E1 works, look the fact up here; one not here is checked against its source
first and added here, with that source, in the same change (`.claude/agents/developer.md`, *Facts first*). The tax law
beside it: [TAX_LAW_FACTS.md](TAX_LAW_FACTS.md). How AP Coder keys a voucher: [JDE_E1.md](JDE_E1.md).

Each fact has an id (J-nn) that code, tests and log entries can cite, and a verdict:

- **confirmed**: Oracle's documentation (or E1 9.2's table layout) says so.
- **contradicted**: a common belief that Oracle's documentation shows wrong; the fact given is the true one.
- **company practice**: each company's own choice (its UDC values, AAI items, codes, habits), not a rule of E1. AP
  Coder takes it from a setting or a loaded table, never from code. The examples here are made up (a tax area ZGST
  or ZONH, an intercompany offset ZIC, a terms code ZP, supplier 10023).
- **unverifiable**: no public source either way (often behind a My Oracle Support login). Each says what is unknown
  and how AP Coder keeps a wrong guess harmless.

"AP Coder" says where the code uses the fact; "Not yet" says plainly where it doesn't follow it. Paths are under
`ap_coder/`. The sources are Oracle's 9.2 guides on docs.oracle.com (other releases' guides where their text is the
same), and the 9.2 table layouts on erpref.com (a third party: column names and keys only). Checked December 2026.

## Tax areas (F4008)

- **J-01** · confirmed · F4008 keeps several rows per tax area, each for a range of dates: `EFTJ` is a row's
  effective date and `EFDJ` its expiry date. Its key is the area (`TXA1`), the item number (`ITM`) and the expiry
  date, so a row with an item number is that item's own rate, not the area's.
  The table keeps both as JD Edwards' "Julian" date, CYYDDD: C added to 19 gives the century, YY the year in it, DDD
  the day of the year (117001 is 1 January 2017).
  - Sources: <https://erpref.com/920/Table/Detail/F4008>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>;
    <https://docs.oracle.com/cd/E26228_01/doc.93/e21961/julian_date_conv.htm> (the CYYDDD form)
  - AP Coder: reads the areas on JD Edwards files (`erp/jde_settings.py` `TAX_AREA_ALIASES`, `tax_area_table`,
    D-266), `EFTJ` as the effective date and `EFDJ` as the expiry (B-3073; a row whose dates read the wrong way round
    takes the earlier as its effective date), and keeps every row of each area by its dates: the row in force on a day
    is the one compared (`area_in_force`, D-342). Each date column is read one way, its CYYDDD dates as such, else
    the order its dates show (B-3156); a row with a date that does not read is left out and said (B-3184). Not yet:
    item rows are not told apart from the area's.
- **J-02** · confirmed · An area's description is `TAXA`; F4008 has no `DL01`.
  - Source: <https://erpref.com/920/Table/Detail/F4008>
  - AP Coder: reads the title "Description" and the field `TAXA` (`erp/jde_settings.py` `TAX_AREA_ALIASES`, B-3073;
    `DL01` still read after it, as a pull may name it), and the build sheet's report 8 asks for `TATAXA`.
- **J-03** · confirmed · F4008 keeps rates as whole-number percents: 7 is 7%, never 0.07.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>
  - AP Coder: `erp/jde_settings.py` `tax_area_table` reads each rate as a percent; only a file whose every rate is
    under 1 (a sheet formatted as percents) is read as fractions, so an area under 1% reads right (B-3074), and only
    one whose every rate is above 100 as written without its decimal point (J-67, J-68).
- **J-67** · confirmed · E1 keeps a number without its decimal point: a data item's *file decimals* are "the number
  of stored positions to the right of the decimal", and an amount is kept with none, shown with its currency's
  decimals (2 for the Canadian dollar). So a query straight on a table gives the stored whole number (an amount of
  1,234.56 as 123456, a 5.000% rate as 5000 if the rate has three file decimals); E1's own screens and a report
  writer that applies the data dictionary show the decimal point. Raising a quantity's display decimals from 0 to 2
  turns a stored 1 into 100, shown 1.00.
  - Sources: <https://docs.oracle.com/cd/E24705_01/doc.91/e24237/define_item.htm> (File Decimals; "All amount
    fields should be entered as 15 bytes, 0 decimals"; Display Decimals by currency);
    <https://docs.oracle.com/en/applications/jd-edwards/supply-chain-manufacturing/9.2/eoapd/understanding-quantity-decimal-conversion.html>
  - AP Coder: expects a report writer's formatted values. Met with raw tax rates (J-68) or PO and receipt line
    numbers (J-69), it tells them and reads them with their decimals, said. An amount cannot be told from a
    whole-dollar one by itself, so none is ever changed: a file whose amounts look raw is warned on, on its load, its
    preview and `jde import` (its dry run too), where the file proves it (a PO line's or a receipt's quantity times
    its unit cost off its amount by a power of ten) or, with no proof (the voucher list, the G/L lines), where 50
    amounts and not one has cents (`erp/jde_raw.py`, B-3233); rows in a currency shown with no decimals (the yen:
    the same whole number either way), by an order's base currency or the row's company's, are not counted
    (B-3258). Dates are read as CYYDDD (J-01). A report writer's own display (company practice: no leading zero
    under 1, `.00`, a PO line `.999`, a G/L line `1.0`, dates month first and empty when unset) reads as the plain
    values do, and so does a file Excel saved again (thousands separators, YYYY-MM-DD); the made-up exporter writes
    it (`bench/jde_exports.py` `DISPLAY_DECIMALS`) and the readiness checks load it beside the plain one (B-3271).
- **J-68** · unverifiable · How many file decimals F4008's rates (`TXR1` to `TXR5`) have is not on Oracle's public
  pages; three is believed (a rate is entered as 9.975 for Quebec's QST, and Oracle's sample shows none finer).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>
    (rates entered as whole-number percents, J-03); none found for the decimals.
  - AP Coder: only a file whose every rate is above 100, which no percent is (J-03), is read as written without its
    decimal point, with three decimals (`erp/jde_settings.py` `RATE_DECIMALS`, `tax_area_rates_said`), and the
    load, its preview and the tax areas card say so; where only some rates are above 100, those rows are left out
    and named (B-3224). A wrong guess shows at once: each province's area is compared with its taxes (`tax_areas_compared`).
- **J-04** · confirmed · A share of the tax that is not recoverable is set on line 3, 4 or 5 of the area with the
  "VAT Expense" option (`TT3` to `TT5`), its percent in that line's rate; valid with codes beginning C, B and V. For
  C and B it applies to the first rate only; for the others to the whole tax, booked against the first authority.
  For Canadian taxes the first line is always the GST part.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>;
    <https://sohigh99.github.io/dmseo/jde/docs/1413283.html> (a copy of Oracle's text, for `TT3`)
  - AP Coder: an area's rate is the sum of its rates but the lines 3 to 5 marked VAT Expense, read by their titles
    and `TT3` to `TT5` (`erp/jde_settings.py` `TAX_AREA_ALIASES`, `VAT_EXPENSE`, `tax_area_table`), whose rate is
    kept as the share not recoverable; the rate is compared with the province's taxes and the share said
    (`tax_areas_compared`, D-343). The flag columns of all five lines are taken (`TT1` to `TT5` and "VAT Expense 1"
    to "5"; the import spec, its blank template and the build sheet ask for them, a company's exports carrying all
    five): a mark on line 1 or 2 is J-80's. What an area holds on a day, each rate line matched to the law's tax and a VAT Expense line left
    out: `erp/jde_tax_areas.py` `area_taxes` (D-367), its share kept as `AreaTaxes.kept`; a meals tax area is taken
    only with one rate line and a 50% share (D-372), never a two-tax area, and at the regular area's rate of the tax
    on the invoice date (else the voucher is held, B-3145); its share of the pay item's whole tax, worked out as JD
    Edwards multiplies it ("the system multiplies the nonrecoverable percent by the total tax"; no rounding is
    stated; AP Coder rounds it once to the currency's smallest unit, half away from zero, B-3204), is then sent as
    `VLNRTA` (J-37, B-3172). The areas
    loaded with one rate line and a 50% share are offered as meals areas on the tax areas card (D-383). Elsewhere the share is not applied to a voucher's tax.
    An area of one line at half the GST's (or the HST's) rate with no line marked VAT Expense, a company's own way to
    recover half the tax on meals, is no meals area and no province's: never offered or put in; typed into a meals
    box, the card says so and the meals go as without one; typed into a province's row or the GST-only box, the card
    says so and a voucher on it is held, saying what the area is whatever the code (`jde_tax_areas.half_rate`, B-3372,
    B-3423).
- **J-80** · confirmed (lines 3 to 5 only, values R and blank) / unverifiable (a mark on line 1 or 2, or another
  value) · P4008's VAT Expense option "is available only for the third, fourth, fifth tax authorities (lines 3 through
  5)"; a compound tax (tax on a tax) is another option and data item (Compound Tax, `TC2`, line 2 only). JD Edwards
  World's guide gives the field's values: R, not recoverable, and blank, recoverable. Oracle's E1 pages say nothing of
  a mark on line 1 or 2 (the form does not allow it) nor of any other value, so what such a mark in an export means is
  not known.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>
    (lines 3 through 5; Compound Tax on line 2); <https://sohigh99.github.io/dmseo/jde/docs/1413283.html> (a copy of
    Oracle's text: data items TT3 and TC2); <https://docs.oracle.com/cd/E26228_01/doc.93/e21545/tax_rates_area.htm>
    (JD Edwards World A9.3: "R – Not recoverable", "Blank – Recoverable", lines 3 through 5)
  - AP Coder: reads R, Y and 1 on lines 3 to 5 as marked (J-04). An area whose row has a mark on line 1 or 2, or a
    mark other than R, Y, 1 or blank on any line, is kept with that mark (`erp/jde_settings.py` `tax_area_table`,
    "unread"), never offered or put in on the tax areas card, said on the load and on the card as one AP Coder can't
    read (`jde_tax_areas.areas_compared`), and a voucher on it is held to key by hand (`erp/jde_voucher.py`
    `_check_marked_area`, B-3373): never read as a full tax. The JD Edwards team's worksheet asks whether the export
    ever writes such a value (`info:tax_area_marks`, B-3425).
- **J-05** · confirmed · Each authority of an area has a G/L offset (`GL01` to `GL05`) that picks AAI `PTyyyy`. Only
  code V uses the second and later offsets; code B needs a second one for the use tax; sales taxes ignore them.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>
  - AP Coder: reads no offsets; which accounts E1's tax lines post to is E1's own set-up. Since each area's tax goes
    to its own authorities, the tax areas card's one-click buttons beside a province's boxes are its own areas first and
    never one holding a PST, the QST or an HST whose description names another province only (a GST-only area is,
    its one authority the same); such an area typed is saved with a warning (B-3459). A tax E1 posts so from the
    voucher's pay item is asked no account of AP Coder's (`erp/jde_review.py` `taxes_e1_posts`, B-2259), and the
    review screen's Rates and GL accounts says it is "posted by JD Edwards" (B-3603), when the Tax setup recovers it:
    one kept in the expense or on its own account says so there, whatever the voucher's code (B-3615). The Tax rows
    of the GL posting preview and the spend bar above it ask the same rule, so the three say one thing
    (`web/invoice_totals.py` `distribution`, `spend_split`, B-3631), as does the GL posting card of an invoice's
    read-only page once it is approved or rejected (B-3640).
- **J-63** · confirmed · A voucher's Service/Tax date (`DSVJ`, F0411Z1 `VLDSVJ`) is the date matched against the tax
  area's effective dates: the area's row in force on it gives the rates. Left blank, the G/L date is used.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/fields-required-for-processing-tax-information-on-batch-invoices.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields-for-processing-taxes.html>
  - AP Coder: sends the invoice date as `VLDSVJ` (`erp/jde_zfiles.py`), and the keying sheet shows it beside the tax
    area as the Service/Tax date to key (`erp/jde_keying.py` `Voucher.tax_date`), so an invoice dated before a rate
    change and keyed after it takes the rate of its own date (T-01). A tax at the area's rate of another date is held
    (check code JDE_TAX_RATE, D-371). A row in force holding a rate no tax has that day, whose total is not the law's
    total of the taxes worked out on it, is held to key by hand (`erp/jde_voucher.py` `_check_unread_area`, B-3329).

- **J-75** · confirmed · A batch voucher's tax rate/area (`VLTXA1`) must be "a value that exists in the F4008
  table"; the area's rates are those of its row in force on the Service/Tax date (J-63), so an area F4008 does not
  hold, or holds with no row in force that day, gives the voucher no rates.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields-for-processing-taxes.html>
  - AP Coder: with JD Edwards' tax areas loaded, a voucher on an area that is not among them is held as an error to
    fix in Settings first (JDE_TAX_AREA: Use JD Edwards' tax areas, choose the province's area and code, save; never
    approved anyway, B-3332), and one on an area with no row in force on the invoice date is held to key by hand
    (`erp/jde_voucher.py` `_area_known`, B-3305), never keyed on the law's rates in its place; Settings' tax areas
    card says so of the tax map's row (`jde_settings.tax_areas_compared`).
    With no tax areas loaded, the law's rates stand in for them, as before.

## Tax explanation codes (UDC 00/EX) and how a voucher's taxes post

- **J-06** · confirmed · Oracle's codes are V, V+, VT, U, UT, S, ST, B, BT, C, CT and E (AR is Property
  Management's), each with a fixed algorithm. A company's own code beginning B, C, E, S, U or V works as that
  letter's (V7 as V); any other letter works as a sales tax (S).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-explanation-codes.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/fields-required-for-processing-tax-information-on-batch-invoices.html>
  - AP Coder: balances V, C, B, E and blank (`erp/jde_voucher.py` `RECOVERABLE_BY_CODE`), and U on a PST
    province's use tax area (J-35); a voucher with any other code, a company's own V7 included, or U on a province's
    tax area, is held (`JDE_TAX_AREA`), so an unknown code never posts. Settings' tax areas card names each (B-3363).
- **J-07** · confirmed · What each code puts in the gross and in the G/L distribution (F0911Z1):

  | Code | Gross | G/L distribution |
  |---|---|---|
  | S | goods + sales tax | goods + sales tax |
  | U | goods | goods + use tax |
  | V, V+ | goods + VAT | goods |
  | B | goods + VAT | goods + use tax |
  | C | goods + VAT + sales tax | goods + sales tax |
  | E | goods | goods |

  The tax-only codes (ST, UT, VT, BT, CT) are the same less the goods. For Canada, VAT is the GST or HST (and QST
  under V), the sales tax a PST the supplier charged, the use tax a PST the buyer self-assesses.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-explanation-codes.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15153/taxinfo_on_order_transactns.htm>
  - AP Coder: holds a voucher whose distribution is not the gross less the tax its code posts
    (`erp/jde_voucher.py` `_check_distribution`: `POSTING_UNBALANCED`); see J-31 to J-37 for each code. A recovered
    tax needs no GL account of AP Coder's only when every code its vouchers go with posts it, in each province that
    charges it (T-02): the doctor, Getting started and the Sales tax accounts tab ask `ops/doctor.py`
    `taxes_jde_posts`.
- **J-08** · confirmed · On F0411Z1, a blank tax amount (`VLSTAM`) has E1 work the tax out from the taxable amount,
  the code and the area. For S, V, C and E the taxable, non-taxable and tax amounts add up to the gross; for U and B
  the gross leaves the use tax out (J-33, J-35). A blank gross (`VLAG`) has E1 work it out from the taxable and
  non-taxable amounts, the three amounts adding up to it ("If you leave the Gross Amount field (AG) blank, the system
  calculates the gross amount based on the taxable (ATXA) and nontaxable (ATXN) amounts"; the sentence names those two
  only, the sum rule above puts the tax amount in the gross too: a V voucher in proof mode shows it). Oracle's page
  says nothing of the foreign columns (`VLACR`, `VLCTXA`, `VLCTXN`, `VLCTAM`): that they work alike is believed, not confirmed.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/fields-required-for-processing-tax-information-on-batch-invoices.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15153/taxinfo_on_order_transactns.htm>
  - AP Coder: Settings → JD Edwards E1 → Amounts: the gross only (E1 works the tax out), tax amounts, or the tax on
    G/L lines (`erp/jde_settings.py` `AMOUNT_GROSS`, `AMOUNT_TAX`, `AMOUNT_GL`, D-93). With tax amounts the gross is
    left blank (`VLACR` too in a foreign currency), but for a voucher whose PST E1 accrues (B, U), whose gross is sent
    (`erp/jde_zfiles.py` `voucher_rows`); `erp/jde.py` `_gross_of` reads a blank gross as the three amounts added up.
    Every way a voucher's taxes are keyed is checked against these identities by the readiness tests
    (tests/erp/test_e1_readiness.py). Whether R04110ZA puts the tax amount in a blank gross is asked of the JD Edwards
    team on the settings worksheet (`erp/jde_worksheet.py` `info:blank_gross`, B-3178). With the gross only, a tax
    charged other than what E1 works out of the gross is held (`erp/jde_voucher.py` `_gross_problems`, B-921): at
    the rates of the area's row in force on the invoice date (J-63) when JD Edwards' tax areas are loaded, under B
    its PST left out (J-33), else the province's by law (B-3652). With tax amounts, a tax on
    the pay item whose tax line has no taxable amount (not read, or 0.00) is held to key by hand, as it would go as a
    tax on no taxable amount (`erp/jde_voucher.py` `_check_taxable`, TAX_BASE_BY_HAND on the review screen). With a
    pay item a G/L line, each pay item's tax amount is its own line's, a tax kept in the expense that is not the pay
    item's in its non-taxable amount; a voucher whose lines can't be shared so is held from the batch files
    (`erp/jde_zfiles.py` `_kept_on_item`, `split_held`, B-3263, B-3269). Its taxable amount is its own line's base,
    what the lines' bases don't account for (a tax billed as a line of its own inside the GST's base, a cent or yen
    of rounding) on the lines with room for it: each pay item's three amounts are of one sign and add up to what one
    pay item sends; a voucher whose taxable amount can't be shared so is held from the batch files too
    (`_line_pay_items`, `_taxable_shares`, B-3274). The GST or HST whose taxable amount that is goes on the pay items
    by their taxable amounts, so each pay item's tax is the rate on its own taxable amount (J-38, B-3284; a voucher
    with meals keeps its own shares).
- **J-31** · confirmed · Code C (GST or HST plus a PST the supplier charged): the gross is goods + GST + PST and the
  tax amount GST + PST; E1 posts the GST through AAI `PTyyyy`, and the PST stays in the expense.
  - Source: <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm> (appendix C of a JD
    Edwards World guide, whose tax code table is E1 9.2's)
  - AP Coder: the same (`erp/jde_voucher.py` `RECOVERABLE_BY_CODE`, `_tax_amounts`). With JD Edwards' tax areas
    loaded, the tax areas card's "Use JD Edwards' tax areas" offers C beside a province whose box holds an area of the
    GST and its PST, V beside one whose box keeps a GST-only area (its PST in the expense), one click, never set
    (`erp/jde_tax_areas.py` `filled_from_jde`, D-387, B-3280).
- **J-32** · contradicted · Under code C, E1 does not add a G/L line for the PST: the distribution sent must add up to
  goods + PST. R04110ZA does not process a voucher out of balance unless its processing option allows it, and counts
  the tax when it works out what is to be distributed.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-explanation-codes.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15084/process_batch_vouchers.htm>
  - AP Coder: the distribution is the gross less the GST or HST, the PST inside it (`_check_distribution`). A pay
    item with no GST or HST charged (a PST alone) goes with the exempt code, the PST in the G/L lines (B-3201).
- **J-33** · confirmed · Code B (GST or HST charged, PST self-assessed): the gross is goods + GST and the tax amount
  GST + use tax, the whole of both rates. The post credits the use tax to AAI PT (with the area as subsidiary),
  debits the GST to `PTyyyy` and credits the gross to AAI PC.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/vat-use-tax-b-voucher-entry.html>;
    <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm>
  - AP Coder: B is Settings' code for a self-assessed PST (`JdeSettings.self_assessed_code`, D-227). On an area that
    holds the PST, the tax amount sent is the GST and the use tax and the gross is sent with it (`erp/jde_voucher.py`
    `_accrued`, `erp/jde_zfiles.py` `voucher_rows`; the keying sheet's check line takes the use tax off). Whether
    R04110ZA or P0411 adds the use-tax distribution itself is the JDE team's proof-mode check; the keying sheet says
    what to do if it does. On a GST-only area (the prototype's) the tax amount is the GST alone (B-2343): a tax
    charged that code B doesn't recover (a QST on a supply in BC, T-14) stays in the G/L lines and the non-taxable
    amount, as under V (`jde_voucher._tax_amounts`); on an area that holds the PST such a voucher is held, its tax
    not the area's rate (JDE_TAX_RATE). The province's own tax charged under B on an area that holds it (the PST, or
    Quebec's QST given B) would be paid to the supplier and accrued again: held, matched to its order or not
    (`jde_voucher.paid_twice`, B-3543), by the letter of the voucher's code (B) whatever Settings' code for a
    self-assessed PST is (`jde_voucher.b_by_letter`, B-3578); with that setting another (blank, V or C) a
    provincial tax charged under B on an area that holds none stays in the pay item's tax amount, so a voucher match
    is held for it, and its twin too when not held already for its rate (a credit, a tax that is no area's rate:
    `jde_voucher._check_under_b`, B-3609), and a PST owed and not charged that AP Coder would accrue
    under that setting's V or C, where JD Edwards accrues none, is held (`jde_voucher.accrued_not_b`, B-3578). AP
    Coder works out the PST's accrual only: Quebec
    given B on an area that
    holds the QST, where JD Edwards would accrue the QST as the area's second tax, is held to key by hand whatever
    the invoice charges (the GST alone, Quebec's tax on insurance premiums), matched to its order or not
    (`jde_voucher.qst_accrued`, B-3548), by the letter of its voucher's code (one beginning B, J-06) whatever
    Settings' code for a self-assessed PST is: where that is V or C, Quebec under it goes as V or C has it
    (`accrues_qst`, B-3550), and where it is blank Quebec under a blank code goes as with any other setting, a
    blank code not being one that begins with B (B-3556; J-74 for the code JD Edwards offers from the supplier
    when none is keyed); a QST not charged stays the Self-assessment report's. With JD
    Edwards' tax areas loaded, whether an area holds the PST is what its row in force on the invoice date holds, so a
    province's own area they say holds the GST alone accrues none, and the Self-assessment report lists the PST
    (`jde_voucher._code_b`, B-3185); an area they have with no row in force that day is held to key by hand (J-63,
    B-3241). A Voucher Match's rows ask the same question of the area (`jde_voucher._holds_pst`,
    `jde_match.row_taxes`, B-3241). Both rates are worked out on the one taxable amount, so a voucher whose PST is
    owed on another amount (a line without the GST that owes the PST) is held to key by hand, both amounts said
    (`jde_voucher._check_accrued_base`, B-3191). With the tax areas loaded, an area whose PST rate on the invoice date
    is not the law's is held to key by hand, both rates said: JD Edwards would accrue the PST at the area's rate,
    AP Coder works it out at the law's (`jde_voucher._check_accrued_rate`, B-3212).
- **J-34** · contradicted · Under code B, E1 does not add the use tax to the expense when it posts: voucher entry puts
  goods + use tax on the G/L lines, and the post adds only the PT, `PTyyyy` and PC lines. A distribution of the goods
  alone leaves the voucher out of balance.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/vat-use-tax-b-voucher-entry.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-explanation-codes.html>
  - AP Coder: a B voucher on an area that holds the PST has the goods and the use tax on its G/L lines, the use tax
    shared over the lines that owe it (`erp/jde_voucher.py` `_spread_accrued`, `_check_distribution`). Its
    Self-assessment report marks such a voucher as accrued by JD Edwards (`coding/taxreturn.py` `JDE_ACCRUES`,
    `erp/jde_voucher.py` `jde_accrues`: by the letter of its code, never under Settings' code for a self-assessed
    PST when that is V or C, where JD Edwards accrues none, B-3613), and with the AAIs loaded names the object of
    the AAI PT the post
    credits it to, the voucher's company's or else company 00000's (J-45), a note only (D-385).
- **J-35** · confirmed · Code U is Oracle's code for a Canadian PST the buyer self-assesses ("Use (PST in Canada)"):
  the gross is the goods, the tax amount the use tax, credited to AAI PT. Nothing in E1 limits U to US companies.
  - Sources: <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm>;
    <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/tax_explan_codes.htm>
  - AP Coder: U is the use tax code of a US company whose tax is keyed (`JdeSettings.use_tax_code`,
    `erp/jde_voucher.py` `us_keyed`, D-312, off by default), and of a Canadian supply charged nothing whose PST is
    owed on every line, when Settings gives its province a PST use tax area (`JdeSettings.pst_use_tax_areas`, none by
    default: the exempt code; `erp/jde_voucher.py` `_tax_area_code`, D-362). A tax map row with U is held. With JD
    Edwards' tax areas loaded, the use tax area must hold the province's PST alone at its rate on the invoice date,
    else the voucher is held to key by hand (`_check_use_area`, check code JDE_TAX_AREA, B-3183).
- **J-36** · contradicted · Under code U too, the G/L lines carry goods + use tax; the post credits the use tax to AAI
  PT and the gross to PC, and adds nothing to the expense.
  - Sources: <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-explanation-codes.html>
  - AP Coder: a US company's use tax voucher (D-312) sends the goods as its distribution and the tax amount for E1 to
    work out. D-312 holds it for a person and lists it among what the JDE team confirms first. A Canadian U voucher
    (D-362) sends the goods and the use tax as its G/L lines, the use tax as its tax amount and the gross
    (`erp/jde_voucher.py` `_accrued`, `_spread_accrued`).
- **J-37** · confirmed · Under code V with a share not recoverable: the gross is goods + the whole tax, the tax amount
  the whole tax, `VLNRTA` the share not recoverable (`VLFNRT` in a foreign currency), and the G/L lines goods + that
  share; E1 posts the rest to `PTyyyy`. Under C and B the G/L lines are goods + PST + the share of the GST. Whether
  R04110ZA fills `NRTA` from the area when `VLNRTA` is blank is unverifiable.
  - Sources: <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/optional-fields.html>
  - AP Coder: on meals (D-90) the tax amount is the half claimable and the other half stays in the G/L lines and the
    non-taxable amount, which balances under V (`erp/jde_voucher.py` `sent_tax`); with the gross only, or on a
    PO-matched voucher, a meals voucher is held (`MEALS_GROSS`, `MEALS_PO`). With a meals tax area set for the
    province (`meals_areas`, D-372), an invoice all of meals on an area F4008 loads with one rate line and 50% VAT
    Expense goes there with the whole tax as its tax amount and 50% of each pay item's whole tax as `VLNRTA` (`VLFNRT`
    in a foreign currency), rounded once, the half cent up (J-04; Oracle does not say how it rounds, so the keying
    sheet says so), its G/L lines the goods and that share, the cent or two it differs from the meals lines' halves
    added on the largest line (`erp/jde_voucher.py` `_meals_area`, `area_half`, B-3172; `erp/jde_zfiles.py`
    `NRTA_COLUMNS`, sent only with the setting). R04110ZA filling `NRTA` itself stays unverifiable: it is sent.
- **J-38** · company practice · Whether E1 accepts a tax amount other than the one it works out depends on each
  company's tax rules (P0022): a variance within its tolerance passes, a larger one is a warning or an error. The
  tolerance applies to VAT only; company 00000's rules are the fallback.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-rules-by-company.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/tolerance-rules.html>
  - AP Coder: checks the tax charged against the province's rates itself. With tax amounts under V or C, the pay
    item's whole tax is checked against its area's rate on the invoice date: at the same area's rate before or after a
    change, or another tax map area's, the voucher is held (`erp/jde_voucher.py` `_check_area_rate`, check code
    JDE_TAX_RATE, D-371); at a rate no area has it is a warning (`erp/jde_review.py` `area_mismatch`:
    `JDE_TAX_AREA_MISMATCH`), as is another province's tax at the area's rate, unless the tax check takes each tax
    at its rate as right (BC's PST at 8% on a stay, T-22): then it is held to key by hand (`_lawful_rates`,
    TAX_RATE_BY_HAND, B-3302). A half tax on meals under V (J-37)
    passes only within the company's tolerance: a question for its JDE team. With a pay item a G/L line, each pay
    item's GST or HST is shared by the pay items' taxable amounts, so no pay item's tax is off the rate on its own
    taxable amount by more than the invoice's rounding (`erp/jde_zfiles.py` `_line_pay_items`, B-3284).
- **J-39** · unverifiable · For the tax-only codes, E1 shares a tax amount out between an area's authorities in
  proportion to their rates. Oracle does not say it does so with a tax amount entered on a code that is not tax-only.
  - Source: <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm>
  - AP Coder: a voucher whose only tax is the GST in a PST province is never sent with C on a GST + PST area: it goes
    with B (the PST owed on every line) or the exempt code with the GST on its own G/L line (B-922). On an area that
    holds no PST (one shared with other provinces) there is nothing to share it into: the tax map's code V or C is
    kept, the GST on the pay item (B-3128); with JD Edwards' tax areas loaded, whether an area holds the PST is what
    its row in force on the invoice date holds, for a voucher and its Voucher Match rows alike (B-3241); Quebec's area
    is asked for the QST, its own provincial tax, which under V is VAT JD Edwards works out on the rows (J-07,
    B-3522). On a voucher
    match under C, a PST charged on an area that holds none is held, as the voucher not matched to its order is
    (in Quebec the QST too, when it is in the pay item's tax amount: the area's sales tax there under C, B-3549,
    B-3550), and
    so is a tax the Tax setup recovers that the code keeps in the expense (the QST under C, B-3530).
    Under V or C, a tax area that holds a tax the pay item doesn't carry, or
    none of one it carries, holds the voucher back (`erp/jde_voucher.py` `_check_area_fits`, check code
    JDE_TAX_AREA, B-3129; what an area holds: `erp/jde_tax_areas.py`, D-367); with a GST-only tax area set
    (`gst_only_area`, D-368), a pay item of the GST alone goes there with code V. "Use JD Edwards' tax areas" says
    so when it leaves Quebec on an area of the GST and the QST under V, the QST kept in the expense and that box
    blank (`erp/jde_tax_areas.py` `_quebec_held`, B-3575). A pay item one of whose taxes the
    area holds is charged on part of its taxable amount only (BC's PST on some lines under C) is held to key by hand
    (`erp/jde_voucher.py` `_check_one_base`, B-3173): with a tax amount JD Edwards works each tax of the area out on
    the one taxable amount (J-08); a tax kept in the expense on an area that doesn't hold it is never held for it.
    The keying sheet keys a voucher as one pay item, so one split into a pay item a line in the batch files is held
    too. Code B is the open case (J-33).

## Vouchers (F0411), voids and each table's key

- **J-09** · confirmed · F0411's pay item extension is `SFXE` (`RPSFXE`); F0411 has no `SFE`. On F0411Z1, `VLSFXE`
  is left blank unless the tax constant "Balance G/L distribution by pay item and tax" is on.
  - Sources: <https://erpref.com/920/Table/Detail/F0411>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/optional-fields.html>
  - AP Coder: the voucher list's pay item extension (`erp/registers.py` `VOUCHER_ALIASES`) is read by its grid
    title and by `SFXE` (`SFE` still read after it), and the build sheet asks for `RPSFXE` (B-3082).
- **J-10** · confirmed · F0411 has `VOD`, `GLC`, `TXA1`, `EXR1`, `PYE`, `PYIN`, `PTC`, `RMK`, `NRTA`, `FNRT`, `PO`,
  `PDCT`, `PKCO`, `SFXO` and `LNID`.
  - Source: <https://erpref.com/920/Table/Detail/F0411>
  - AP Coder: the voucher list reads the document, its type, company, pay item and its extension, supplier, invoice
    number and dates, gross, foreign amount, currency and batch, and the void flag and adjusting document type
    (`erp/registers.py` `VOUCHER_ALIASES`, D-347).
- **J-11** · confirmed · `VOD` is set when a voucher is voided, and `DCTA` (adjusting document type) when a processed
  voucher is changed or voided; a change to a posted voucher's amount, or its void, adds a row of matching type PE.
  Oracle does not say which value `VOD` takes: any non-blank value is a void.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/optional-fields.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/matching-document-type-codes.html>
  - AP Coder: the voucher list and `pilot-score` (B-3106) read `VOD`, `DCTA` and the pay item extension
    (`erp/registers.py` `VOUCHER_ALIASES`, `voided_pay_items`, D-347, B-3105): a void flag of N, 0, NO, FALSE or blank
    is no void, any other mark is one, and a file whose vouchers read mostly as voided says so and card 5 asks before
    loading it (B-3115). With the flag column, a pay item is voided by its flag or by Oracle's void shape (own row 0.00
    beside a PE row), never by its rows adding up to 0.00 alone; without it, rows adding up to 0.00 are a void too
    (B-3116). A row with a pay item extension is the voucher's own at extension 0 and a PE row above it, whatever its
    `DCTA`; without one, `DCTA` tells (`adjusting`, B-3097, B-3117). A changed gross is its rows added up unless that
    turns its sign (`kept_gross`). A voucher of only PE rows, its own row neither listed nor kept (a voided voucher's
    PE row alone in a later pull of the rows changed since, J-71), is no bill (`ADJUSTED_ONLY`, B-3343). Which code
    `VOD` holds, and how a changed gross is kept, are questions in the JDE worksheet (`erp/jde_worksheet.py`).
- **J-12** · confirmed · Oracle's voucher document types are PV (a supplier's invoice), PD (debit memo), PR
  (recurring), PM (manual, with its payment) and PL (logged), kept in UDC 00/DV; they are not hard-coded, and a
  company may change and add to them.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/voucher-document-type-codes.html>
  - AP Coder: the voucher's type is a setting (`JdeSettings.document_type`, PV by default; `credit_document_type`,
    blank: the same type with negative amounts). The keying sheet says a type other than PV (`erp/jde_keying.py`
    `STANDARD_TYPE`). The voucher list and the past coding read every type a file has, and the past coding's card asks
    for every voucher document type of UDC 00/DV (B-3085).
- **J-13** · confirmed · A voucher from Procurement's voucher match begins with O (for example OV); which type it gets
  is a processing option of P4314 (Voucher Match), so each company's choice.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/redistributing-a-purchase-order-voucher.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/creating_vouchers.htm>
  - AP Coder: a PO-matched invoice is keyed in Voucher Match (D-264), which gives it its type; the past coding's card
    asks for every voucher type, a voucher match's included (B-3085). A subcontract's progress billing goes with
    Settings' `progress_document_type` when one is set, in `VLDCT` and `VNDCT` alike and on the keying sheet
    (`erp/jde_zfiles.py` `_doc_type`, D-379); the JDE worksheet asks which type Voucher Match gives them.
- **J-134** · confirmed · Voucher Match is P4314: a person opens Match Voucher to Open Receipt (menu G43A15), whose
  Supplier Ledger Inquiry form (W0411G, of P0411) opens the Voucher Match form (W4314A) with Add, and there matches
  the receipts or order lines. The processing options that decide the matching are P4314's (P0411 has its own, set
  beside them), among them the New Order Line tab's, which let a person add order lines during the match (Order Line
  Entry) and give them their line type and statuses.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/forms-used-to-create-vouchers.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/creating-vouchers.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/understanding-voucher-creation.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/setting-processing-options-for-voucher-match-p4314.html>
  - AP Coder: the keying sheet's PO-matched rows are typed in Voucher Match (`erp/jde_keying.py`, `erp/jde_match.py`,
    D-264); Settings → JD Edwards E1's checklist asks the JD Edwards team about P4314's processing options, a line on
    no order among them (`web/pages/settings_jde.py` `CHECKLIST`), as the JDE worksheet does (`erp/jde_worksheet.py`).
- **J-14** · company practice · A voucher type not among Oracle's 00/DV values (ZV, say) is one a company defined
  itself, and means what that company says.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/voucher-document-type-codes.html>
  - AP Coder: hard-codes none (J-12).
- **J-15** · company practice · Oracle predefines only the first letters P, R, T, I, O, J and S of document types; a
  company's other voucher types are its own. A type sent in `VLDCT` must be in both 00/DT and 00/DV.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/order-type.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/optional-fields.html>
  - AP Coder: as J-12.
- **J-29** · confirmed · The keys of E1 9.2's tables: F0411 `DOC`, `DCT`, `KCO`, `SFX`, `SFXE`; F4311 `DOCO`,
  `DCTO`, `KCOO`, `SFXO`, `LNID`; F0911 `DCT`, `DOC`, `KCO`, `DGJ`, `JELN`, `LT`, `EXTL`; F43121 `MATC`, `DOCO`,
  `DCTO`, `KCOO`, `SFXO`, `LNID`, `NLIN`, `DOC`; F0901 `AID` (or business unit + object + subsidiary, each order of
  them a unique index); F0006 `MCU` (the business unit, primary and unique). A company
  (`CO`, `KCO`, `KCOO`) holds 5 characters (company 00001); a data item whose display rule is `*RAZ` is shown
  right-adjusted with zeros before it, while an export or a spreadsheet may write the same company as 1.
  - Sources: <https://erpref.com/920/Table/Detail/F0411>; <https://erpref.com/920/Table/Detail/F0911>;
    <https://erpref.com/920/Table/Detail/F43121>; <https://erpref.com/920/Table/Detail/F0901>;
    <https://erpref.com/920/Table/Detail/F0006>;
    <https://docs.oracle.com/cd/E24705_01/doc.91/e24223/field_sizes.htm> (the sizes);
    <https://docs.oracle.com/cd/E24705_01/doc.91/e24237/define_item.htm> (`*RAZ`)
  - AP Coder: a company is kept and compared as five characters, a number zero-padded (`core/keys.py`
    `company_code`): 1 and 00001 are one company in every key, the voucher register's included (B-3211).
  - AP Coder: a voucher list's pay item is its company, type, document, pay item and extension, with its adjusting
    document type (`erp/registers.py`, B-3097); a PO is its number, type and company (D-267), and a PO line its number
    with the order suffix (`coding/po.py` `order_suffix`, B-3072), which a Voucher Match row carries and is mapped back
    by (`MatchRow.order_suffix`: the keying sheet's Sfx and F0411Z1T's `SFXO`, each only when a row has a suffix
    other than 000, B-3141); a receipt row of F43121 is kept by the table's
    whole key (`core/store/receipts.py`, a row loaded again replacing itself); a voucher of the G/L lines is the
    lines of one G/L document (`KCO`, `DCT`, `DOC` and `DGJ`: a pay item added later on another G/L date is a voucher
    of its own, which a later pull holding that date replaces alone, B-3182) and keeps its document number, so a void
    in a later file finds it (B-3107); two documents that say the same (type, company, G/L date, supplier and lines)
    are two vouchers, each counted once whatever files or chunks hold them (D-404, B-3507).
    `jde import` cuts a pull's chunks only where a
    voucher (F0411 `KCO`, `DCT`, `DOC`) or a G/L document (F0911 `KCO`, `DCT`, `DOC`, `DGJ`) ends (D-365); rows of
    one that are apart in the pull (in two files) are put together before they are loaded (`ops/jde_import.py`
    `_chunks`, B-3272), a file without the rows' own key within it (`SFXE`, `JELN`) too, said, as a later pull of
    such a file replaces a voucher or document whole; F43121's rows, each kept by the whole key, need no order and are cut anywhere.
  - AP Coder: a voucher of the register is its company, type and document (`KCO`, `DCT`, `DOC`) whether a pull or
    the JD Edwards sync gave it, so one voucher read both ways is one: the sync's read gives one row a voucher, its
    `Key` with the pay item too, used only for a row without the three (`erp/jde_sync.py` `voucher_rows`, B-3353).
    A row of one pull whose own key comes again (overlapping files or pages: F0411's `SFX`, `SFXE`; F0911's `JELN`,
    `EXTL` and `LT`, so a foreign voucher's CA rows are never taken for its AA rows, J-28; F4311's `SFXO`, `LNID`) is
    kept once, as last read, and the load says how many (`ops/jde_import.py` `_row_key`, `_once`).
- **J-66** · confirmed · A voucher's G/L date is a key field that can't be changed, posted or not: an unposted
  voucher whose G/L date is wrong is deleted and entered again, a posted one voided and entered again (the Company and
  G/L Offset fields become key fields once it is posted too).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/revising-unposted-vouchers.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/revising-posted-vouchers.html>
  - AP Coder: `jde import` keeps a G/L document by its G/L date and merges a later pull's lines into the copy kept
    on the same date (B-3259). Only when the order of dates is unknown (none kept or given, none of the pull's dates
    tells it) is a copy kept on the date read the other way round looked up, and then taken for the same voucher only
    with the same lines or when its file read its dates the other way (an older build's that kept no order: merged
    into, B-3344); one read the same way is never merged into nor replaced: a void's reversal on the swapped date
    (J-76) is another voucher (B-3341); a copy kept twice under both readings is taken out of the past coding (`Store.forget_moved`,
    `ops/jde_import.py` `_forget_moved`, B-3229), and with the order known no date is read the other way round. A date the pull does not list a document on is never taken out: a pull of only the rows
    changed since (J-71) says nothing of it, so a voucher deleted and keyed again under its number on another date is
    kept on both (B-3260).

- **J-71** · confirmed (that every change of a row sets it: unverifiable) · Every E1 table carries audit trail columns
  of its own row, the Date - Updated (`UPMJ`) and Time - Last Updated (`UPMT`) among them. A row of F0411 is one pay
  item (its key ends with `SFX`, `SFXE`) and a row of F0911 one G/L line (`JELN`, `EXTL`: J-29), so a pull of the rows
  whose `UPMJ` is on or after the last pull's date holds a voucher's or a document's changed rows only: one pay item
  of a voucher of three, some lines of a document; a row deleted is in no such pull. Oracle's pages do not say which
  programs set `UPMJ`; My Oracle Support notes report processes that leave it as it was.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/development-tools/9.2.x/eottd/creating-audit-trail-information.html>
    (the audit trail columns); <https://erpref.com/920/Table/Detail/F0411>; <https://erpref.com/920/Table/Detail/F0911>
    (the keys); <https://support.oracle.com/knowledge/JD%20Edwards%20EnterpriseOne/3049840_1.html> (a process
    leaving `UPMJ` and `UPMT` unchanged)
  - AP Coder: a load that adds to what is kept merges a voucher list into it by pay item (`Store.erp_pay_items`,
    `erp/registers.py` `merged_items`, B-3257) and `jde import` its G/L lines by line number (`erp/journal.py`
    `merged_voucher`, B-3259; without the line number column, a document is never replaced by fewer lines that do not
    balance), so a pull of only the rows changed since keeps each voucher and document whole; each load says the
    vouchers whose gross and the documents whose lines it changed. `jde import`'s default mode merges the business
    units by their code (F0006's key, J-29), none removed (B-3270); a load that makes a file its companies' whole
    list (`--mode replace`, the page's card, Load all of a workbook) is refused when it would leave a company under
    half its units, unless confirmed; and the chart's accounts by their business unit, object and subsidiary (F0901's key, J-29), none
    removed, only the GL accounts and cost centers of the accounts it holds worked out again (B-3278); the cut-short
    guard stays for a load that makes a file its companies' whole chart (`--mode replace`, with or without
    `--by-company`: the other companies' accounts kept, each company against its own, loaded all the same with
    `--yes`, B-3304); and the open PO lines by F4311's key (J-29), each line
    taking the place of its own on its order kept, the order's other lines kept, one the pull marks closed or
    cancelled taken out (B-3279); a line with no line number has no such key, so an order the pull gives keeps the
    pull's own lines without one, not those kept before (B-3508), and a pull whose lines without one may be lines
    kept with one (an order kept with numbered lines given without the column, or its cells blank) is refused whole,
    as they would be kept twice: such a pull is loaded whole (B-3519).
    A pull of only the open lines changed since cannot show a line closed since: the
    refresh of the PO lines is pulled without an open-only filter, and a whole pull with `--mode replace` closes what
    it no longer lists. Whether every change of a row sets `UPMJ` is a question in the JDE worksheet
    (`erp/jde_worksheet.py`, B-3364).
- **J-95** · confirmed (the keys) · The set-up tables' primary keys (each table's index 1, Primary/Unique): F4008 the
  tax area (`TXA1`), the item number (`ITM`) and the expiry date (`EFDJ`), so an area with several dated rows keeps one
  row for each expiry date; F0014 the payment terms code (`PTC`); F0010 the company (`CO`); F0012 the item (`ITEM`)
  and the company (`CO`); F0008 the fiscal date pattern (`DTPN`) and the day its fiscal year begins (`DFYJ`), with
  the obsolete fiscal quarter (`FQ`). A pull of one of them filtered on its Date Updated (J-71) holds only its rows
  changed since, never one deleted.
  - Sources: <https://erpref.com/920/Table/Detail/F4008>; <https://erpref.com/920/Table/Detail/F0014>;
    <https://erpref.com/920/Table/Detail/F0010>; <https://erpref.com/920/Table/Detail/F0012>;
    <https://erpref.com/920/Table/Detail/F0008>
  - AP Coder: `jde import`'s default mode merges a pull of the payment terms, tax areas, companies, AAIs or fiscal
    date patterns into the table loaded by these keys (`ops/jde_loads.py` `load_table`, B-3414): a row it holds takes
    the place of the kept row of its key, a new key is added, every other kept row stays, and the load says how many
    changed, how many are new and how many stayed. A tax area's rows by their expiry date (`erp/jde_settings.py`
    `merged_area`; item rows are not told apart, J-01). F0008's rows are kept by the pattern and the day the year
    begins: the obsolete quarter is not read, and a whole load keeps one row of the two the same. A load that takes
    the place of the table loaded (`--mode replace`, the table's card, Load all of a workbook) is refused when the
    file lists under half the rows loaded, with both counts, unless `--yes` (the card: Replace them all the same; Load
    all: never); Load all of a pull's CSV files merges them by key, as `jde import`'s default does.
    With `--by-company`, the two tables keyed by company (F0010, F0012) replace only the rows of the pull's
    companies, each against its own rows kept, the other companies' rows kept (company 00000's AAIs too, J-62, unless
    the pull has them); the three without a company are replaced whole.
- **J-72** · confirmed · A voucher's pay items are paid and changed one by one: the pay status is checked "on every pay
  item" (paid when it has no open amount, held or approved when it has one), a manual payment selects the pay items
  it pays, and splitting a voucher (P0411S) makes new pay items of a posted or unposted one. So a payment changes the
  row of the pay item it pays, not the voucher's other pay items.
  - Sources: <https://docs.oracle.com/cd/E16582_01/doc.91/e15084/verify_data_integrty_fr_ap.htm> (the pay status
    test); <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/selecting-pay-items-for-a-manual-payment.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/splitting-vouchers.html>
  - AP Coder: a voucher's gross is the sum of its pay items kept, whichever pull gave each (J-71); a pay item's
    payment does not change it.
- **J-73** · confirmed (the order a company's exports use: company practice) · E1 shows a date in the format of the
  user's profile (User Profile Revisions, P0092): Date Format DME, DMY, EMD, MDE, MDY or YMD, blank for the
  workstation's own, and its own Date Separator Character. So a report's or a grid's dates are written day first or
  month first as the person who ran it is set up, and a file whose every date falls on days 1 to 12 (03/04/2026)
  does not say which. Three of the formats write a two-digit year, DMY (DDMMYY), MDY (MMDDYY) and YMD (YYMMDD); DME,
  MDE and EMD a four-digit one. So a date with a two-digit year may be written year first: YMD's 26/03/05 is 5 March
  2026, which reads day first too, as 26 March 2005.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/localizations/9.2/eoaat/setting-up-user-display-preferences.html>
  - AP Coder: each table's date columns keep the order their loads showed, and a later pull that cannot tell reads
    them so; one that shows the other order is refused, said; with nothing kept, the person's choice (the JD Edwards
    files page's Dates, `jde import --dates`), else as before (`ops/jde_dates.py`, B-3273); the Exports page's voucher
    list and the Learning page's past coding follow it too, and a load says where the order came from: a pull that
    showed it, or a person's choice and where it was made. G/L dates with a two-digit year that read year first and
    would be further apart read with the year last, one of them in a year after next, are read with the year last and
    said, with how to export four-digit years (`erp/journal.py` `_year_first`, B-3797, B-3882). Not yet: a file whose
    dates are as far apart either way (one day's pull), or none of them in a year after next read with the year last
    (a month of days 1 to 27; from 2030, any), is read so with nothing said.

## The G/L (F0911): voids, reversals and ledgers

- **J-27** · contradicted · F0911's Reverse or Void field (`GLRE`; `VNRE` on F0911Z1) is not "R for voided": R asks
  for an automatic reversing entry on the first day of the next period (accruals), and V marks a void. Since 9.1 E1
  writes V on the voided originating documents; R890911V fills it in on older ones.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaga/populate-f0911-void-column-report-r890911v.html>;
    <https://docs.oracle.com/cd/E26228_01/doc.93/e21488/ch_revise_post_vouch.htm>
  - AP Coder: reads `GLRE` in the G/L lines (`erp/journal.py` `FLAT_ALIASES`, D-348): a document with a line marked V
    (a void) or R (a reversing entry) is left out of the learning whole, each counted and said apart (`_read_flat`,
    B-3103); each file keeps the documents it voids, so the original leaves the learning whichever file is loaded
    first, its company and number compared however each file writes them (`core/store/journal.py`, B-3107, B-3119,
    B-3121). A file without the column is told by its amounts, as before: a voucher whose accounts' lines add up to
    nothing with its void's is not learned from (`_voided`, `without_voids`, D-258).
- **J-76** · confirmed · A posted voucher is voided by deleting it in AR and AP Journal Entries, optionally under
  another G/L date (another period): F0911 gets a reversing entry to the same G/L accounts as the original, on the
  void's G/L date; F0411 keeps the original with its gross and open amount zero, paid, and adds a PE row of the
  opposite gross on the void's G/L date. Which document number the reversing F0911 lines carry is not said.
  - Source: <https://docs.oracle.com/cd/E26228_01/doc.93/e21488/ch_revise_post_vouch.htm> (9.3, "Voiding a Posted
    Voucher")
  - AP Coder: the made-up group at a large group's size (`bench/jde_exports.py` `_volume_voucher`, `--size volume`)
    voids 1% of its vouchers: their G/L lines marked V (J-27) and reversed under the same document on a G/L date 20
    days later, at most the year's last day, one of that day on the next (never a row of the same key, J-29)
    (the document's number: a guess, harmless, as a document with a line marked V is left out of the
    learning whole), their pay items flagged V (J-11) with nothing open, the gross kept rather than zeroed beside a PE
    row: the shape the app reads by its flag.
- **J-28** · confirmed · F0911's ledger type `LT` (UDC 09/LT): AA the actual amounts, CA the foreign currency
  amounts, BA budgets. The AA row also holds the foreign amount (`GLACR`).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/ledger-type-and-lt.html>;
    <https://erpref.com/920/Table/Detail/F0911>
  - AP Coder: writes AA on F0911Z1 (J-17). The past coding reads the ledger type and only the AA rows (or a blank
    type); the others are counted and said, never learned (`erp/journal.py` `FLAT_ALIASES`, `ACTUAL`, B-3084). A
    file or a pull's chunk with only other ledgers' rows (a refresh of a foreign voucher's CA rows) keeps nothing and
    says so, no failure (`ops/journal_cmd.py` `OTHER_LEDGERS`, B-3342).
- **J-90** · confirmed (that a company cannot give them another type: unverifiable) · When a voucher batch is posted,
  the post writes the voucher's offsets itself as automatic entries: "The document type is AE (automatic entry) and
  includes intercompany settlements and automatic offsetting entries for A/P and A/R"; the payable offset's account
  is found by AAI item PC (J-46), and "if the voucher includes taxes, the system generates an automatic offset ...
  except that the account description is from the AAI item PT". The offset document's number follows the offset
  method in the A/P constants: "If you post in detail (Offset Method Y), an offset document is created for each
  document number. When you post ... in batch (Offset Method B), the document number corresponds to the batch
  number." F0911's key holds the document type (`DCT`) beside the company, number, G/L date, line number, line
  extension and ledger type (J-29), so an AE document's lines never collide with the voucher's own; `ICUT` is the
  batch type (V: vouchers). A live system's data, posted in detail, showed the payable and tax offsets under AE with
  the voucher's own company and document number and a line-number sequence of their own from 1.0, and under the
  voucher's own type almost only distribution lines, a tax-account line keyed by hand among them now and then.
  Oracle names no setting that gives the post's offsets another document type (unlike the voucher types of UDC
  00/DV, which "are not hard-coded"); its General Accounting guide also says the post writes AE in the line extension
  (`EXTL`) of the records it creates, which nothing here relies on.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/posting-vouchers.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/human-capital/9.2/eoapy/posting-payroll-vouchers-to-the-general-ledger-1.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/3-creates-automatic-entries.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/voucher-document-type-codes.html>;
    <https://erpref.com/920/Table/Detail/F0911>
  - AP Coder: the past coding leaves every row of document type AE out (`erp/journal.py` `AUTOMATIC`, a constant:
    the type is Oracle's own), counted and said ("N rows of JD Edwards' automatic entries ... left out: nothing to
    learn from them"): `jde import` and its dry run before the rows are chunked, so the stores are those of the same
    pull without them wherever they are (`ops/jde_import.py` `_rows`); the past coding card, its preview, Load all,
    `journal import` and the Learning page's upload as they read the file. A file or chunk of only such rows keeps
    nothing and says so, no failure (`ops/journal_cmd.py` `AUTOMATIC_ONLY`). A company whose post wrote them under
    another type would have them learned as payable and tax documents, as before (B-3390). Beside the printed
    Transaction Journal of the same months, which prints them (J-137), a voucher's G/L copy so pulled does not say
    what its printed copy says, and both are counted: every load of the past coding, `journal list` and the pages
    listing the journals say how many, in which printed file (`Store.journal_printed_twice`, B-3520).
- **J-137** · confirmed · The Transaction Journal (R09321) "prints the debit and credit amounts that make up balanced
  entries for invoices and vouchers. It uses the logic in the post program to print the original journal entry and
  the corresponding offsets for the JD Edwards EnterpriseOne Accounts Receivable and JD Edwards EnterpriseOne Accounts
  Payable systems, and for taxes"; several offsets of one entry print as one amount (as offset method S); only the AA
  ledger, no intercompany settlements. So a voucher's printed copy holds the payable and tax offsets the post writes
  as automatic entries (J-90), which a pull of the G/L lines without them leaves out.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaga/r09321-transaction-journal.html>
  - AP Coder: the reader tells the printed copy's payable and tax lines by their objects (`erp/journal.py`); a G/L
    document whose lines are all among a printed voucher's, its other lines payable or tax ones, is the same voucher
    counted twice, said on each load and while it holds (`Store.journal_printed_twice`, B-3520). The count is not
    changed: a printed copy and a G/L copy are one voucher only when they say the same (`voucher_identity`, D-404).
- **J-91** · confirmed · F0911's posted code (`GLPOST`): blank unposted; on an F0911 transaction P is posted (on
  other tables P means the post tried and failed, D posted).
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/posted-code-and-pc-posted-code.html>
  - AP Coder: the build sheet's G/L lines report asks for the posted rows (Posted Code P) of the vouchers' own
    document types in the AA ledger (`bench/jde_exports.py` `BUILD_SHEET_FILTERS`, D-401); the past coding does not
    read the column.

## The batch tables (F0411Z1, F0911Z1) and R04110ZA

- **J-16** · confirmed · F0411Z1 has `VLGLC`, `VLNRTA`, `VLFNRT`, `VLPYIN`, `VLPYE`, `VLVOD` and `VLSFXE`; F0911Z1
  has `VNCRRM`, `VNCRR`, `VNCRCD`, `VNACR`, `VNRE` and `VNGLC`. `VLGLC` with the company picks the payable account
  (AAI `PCyyyy`); a blank `VLPYIN` takes the supplier's (F0401); `VLPYE` must be in F0101.
  - Sources: <https://erpref.com/920/Table/Detail/F0411Z1>; <https://erpref.com/920/Table/Detail/F0911Z1>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/optional-fields.html>
  - AP Coder: sends none of them by default (`erp/jde_zfiles.py` `HEADER_COLUMNS`, `DIST_COLUMNS`); `VLNRTA` and
    `VLFNRT` only with the meals' tax areas (D-372), and `VLGLC` only with Settings' `send_gl_offset` (off by
    default), each voucher's supplier's own G/L offset class as the supplier master loaded gives it, never a typed
    value (`header_columns`, D-378). Whether R04110ZA takes a blank `VLGLC` from F0401 is not on Oracle's batch pages:
    a question in the JDE worksheet (`erp/jde_worksheet.py`), which decides the setting.
- **J-17** · contradicted · R04110ZA does not need the rate mode and rate on foreign G/L lines: it fills F0911Z1's
  `VNCRCD`, `VNCRRM` and `VNCRR` from F0411Z1. A foreign amount goes in `VNACR`, and `VNLT` is AA or blank, never CA.
  The header's `VLCRRM` takes D, F or 3.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoamp/multicurrency-fields-required-for-f0911z1.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoamp/multicurrency-fields-required-in-the-f0411z1-table.html>
  - AP Coder: writes `VNACR` for a foreign voucher, `VNLT` AA and `VNCRCD` (`erp/jde_zfiles.py`).
- **J-18** · confirmed · `VLVINV` holds 25 characters and is not validated; `VLRMK` holds 30. (`VNEXR`'s length was
  not on the pages read.)
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/optional-fields.html>
  - AP Coder: holds a longer invoice number (`JDE_INVOICE_NUMBER_LONG`), cuts text to its width
    (`erp/jde_zfiles.py` `TEXT_WIDTHS`, which cuts `VNEXR` at 30 too) and writes 30-character remarks
    (`erp/jde_remarks.py` `REMARK_WIDTH`, `coding/remark.py`).
- **J-19** · company practice · `VLPST` must be in UDC 00/PS, and a blank one takes the P0400047 version's default;
  R04110ZA makes payment records only when payment details are sent. No edit of E1 refuses a batch voucher sent as
  P (paid): keeping to approved or held codes is the sender's own rule.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/optional-fields.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/understanding-batch-voucher-processing.html>
  - AP Coder: sends Settings' pay status (`JdeSettings.pay_status`, A by default; a question in the JDE worksheet)
    and no payment details; P is refused as a setting, which stops any export (`settings_problems`, D-381).
- **J-20** · confirmed · F0411Z1 and F0911Z1 are joined on `EDUS`, `EDBT` and `EDTN` (F0411Z1's key adds `EDLN`), and
  F0911Z1's required fields must match F0411Z1's (its `DCT` too). A voucher out of balance is not processed unless
  R04110ZA's "Allow out of balance" option says so.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields-1.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15084/process_batch_vouchers.htm>
  - AP Coder: writes the same keys on both (`erp/jde_zfiles.py`; a test holds every G/L line to its own voucher's
    pay item over a batch, D-381), the document type of both from one place (`_doc_type`, D-379), and holds a voucher
    that does not balance (`erp/jde_voucher.py` `_check_distribution`).
- **J-22** · unverifiable · `VLMCU` is 12 characters and `VNEDLN` a number of 7; Oracle's public pages do not say
  whether a business unit must be right-justified or whether line 1 is written 1 or 1000 (three decimals).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields-1.html>
  - AP Coder: writes lines 1, 2, 3 and business units as given; both are questions in the JDE worksheet
    (`erp/jde_worksheet.py`; docs/JDE_E1.md, *Open questions for the JDE team*). A wrong guess shows in R04110ZA's
    report on the first test batch, before anything posts.
- **J-135** · confirmed · E1's check for an invoice number entered twice is Invoice Number Editing, a constant of the
  Accounts Payable constants (kept in F0009, General Constants), not a processing option. Its values: **H**: a hard
  error, voided vouchers left out; **I**: a hard error, voided vouchers counted; **Y**: a warning, voided vouchers
  left out; **Z**: a warning, voided vouchers counted; **N**: no check. (H lets the invoice number of a voided voucher
  be used again; I does not.) Voucher entry accepts a duplicate, warns of it or refuses it as the constants are set,
  and two blank invoice numbers are duplicates. Neither the Voucher Entry MBF's processing options (P0400047: Defaults,
  Date Edits, Currency, Manual Payments, Purchasing, Logging, Interop, Workflow) nor R04110ZA's (Select, Process,
  Messages, Defaults, Versions, Batch Approval, Auto Post) has an option of its own on duplicate invoice numbers: not
  found on any of their pages. R04110ZA's Messages tab has Suppress Warning: a warning never stops a voucher from
  processing, and the option set to 1 sends no warning to the employee work center (every error goes there all the
  same). So where R04110ZA applies a Y or Z, a duplicate in a batch is processed, said at most as a warning.
  - Unverifiable: whether R04110ZA applies the constant to a batch's vouchers; no public page says. The JDE worksheet
    asks the JD Edwards team.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/understanding-accounts-payable-constants.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/setting-processing-options-for-voucher-entry-mbf-p0400047.html>
    (its tabs' pages follow it: defaults-3, date-edits, currency, manual-payments-1, purchasing-1, logging-2, interop,
    voucherapprvworkflow-xml); <https://docs.oracle.com/cd/E16582_01/doc.91/e15084/process_ap_vouchers.htm> (the
    Invoice Number field, and P0400047's tabs); <https://docs.oracle.com/cd/E16582_01/doc.91/e15084/process_batch_vouchers.htm>
    (R04110ZA's tabs, and its Messages tab's Suppress Warning)
  - AP Coder: no code reads or acts on the constant. AP Coder's own check of supplier + invoice number holds a
    duplicate from a batch (`erp/jde.py` `validate`), and E1's check is the last word. Settings → JD Edwards E1's
    checklist (`web/pages/settings_jde.py` `CHECKLIST`) and the worksheet's question `info:duplicate_edit`
    (`erp/jde_worksheet.py`) ask which value is set, giving each value's meaning, and whether R04110ZA applies it
    (B-3476).
- **J-139** · confirmed · F0411Z1T (Voucher Transactions Batch Upload - Voucher Match Automation) is Oracle's own
  table, of the voucher match automation process: its driver, R4304010, selects the F0411Z1 rows and matches them to
  receipts (F43121) or order lines (F4311), and F0411Z1T holds each one's item information and match status (`STAVM`,
  blank when the row is written). `EDUS`, `EDBT`, `EDTN` and `EDLN` are required, each as on its F0411Z1 row; the
  item (`ITM`, `LITM` or `CITM`) only when the supplier's matching asks for it. E1 fills it by its standard import
  alone (or a company's scanning software or own programs). Its primary key adds `DOCO`, `DCTO`, `KCOO`, `SFXO`,
  `LNID`, `NLIN` and `DOC` to those four.
  - Unverifiable: the table's other columns (`DSC1`, `UORG`, `PRRC`, `AEXP`, `CRCD`, `SBL`, `SBLT` were not on the
    pages read), and whether the company matches PO vouchers this way at all.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/mapping-fields-in-the-voucher-transactions-batch-upload-voucher.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/populate-the-voucher-transaction-batch-upload-voucher-match.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/understanding-the-voucher-match-automation-process-1.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/understanding-validations-and-requirements-for-matching.html>;
    <https://erpref.com/920/Table/Detail/F0411Z1T> (the key)
  - AP Coder: writes `F0411Z1T.csv` with columns of its own choosing (`erp/jde_zfiles.py` `MATCH_COLUMNS`), a row
    for each invoice line, `LITM` blank and no `STAVM`; the whole file stays unconfirmed (`erp/jde.py`
    `UNCONFIRMED`) until the JD Edwards team says how they match PO vouchers.

## Posting edit codes, level of detail, business units (F0901, F0006)

- **J-21** · confirmed · An account's posting edit code L, or S, needs a subledger and its type on every
  transaction; X needs them blank.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/posting-edit-code.html>
  - AP Coder: a line on an L account carries its subledger and type, one on a U account its units
    (`coding/posting_edits.py` `needed`, D-268), and a line on an X account none, even one typed (`fill`, B-3077).
    A line on an S account, once AP may post to S, needs a subledger as an L account's does (B-3142).
- **J-24** · confirmed · Code X takes postings, with the subledger blank.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/posting-edit-code.html>
  - AP Coder: knows X (`core/chart.py` `KNOWN_EDITS`); AP posts to blank, L, U and X by default (`POSTABLE`, B-3077),
    each a choice in Settings → JD Edwards E1 → Accounts AP posts to (D-272); the JD Edwards API sync takes X
    accounts too (B-3079, B-3088).
- **J-25** · confirmed · Oracle's posting edit codes (UDC H00/PE for accounts, 00/PF for jobs): blank takes all
  postings, B budget ledgers only, I inactive, L a subledger required, M machine-generated only, N no postings, S a
  subledger required (summarized), U units required, X the subledger blank; K and P are business units'.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/posting-edit-code.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/project-management/9.2/eoajc/pe-posting-edit-posting-edit-code.html>
  - AP Coder: the same list (`core/chart.py` `KNOWN_EDITS`).
- **J-26** · contradicted · S is not a code that refuses postings: it takes postings with a subledger and its type,
  posted in summary. Whatever a company's description of a code says, E1 posts by Oracle's meaning of it.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/posting-edit-code.html>
  - AP Coder: S is not posted to by default; a company that wants it closed leaves it so. Once a person adds S, a line
    on an S account is asked for its subledger and type as an L account's is (`coding/posting_edits.py`, B-3142), and
    the JD Edwards sync leaves S accounts to the chart as it does L (B-3088).
- **J-30** · company practice · A code a company adds to H00/PE beyond Oracle's list means what that company says;
  Oracle does not document what the post does with it.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/posting-edit-code.html>
  - AP Coder: a code it does not know is closed to posting until a person decides (`core/chart.py` `ChartSettings`,
    `undecided`, D-272).
- **J-40** · company practice · The level of detail (`LDA`) sets how accounts roll up in reports: 1 is the company, 2
  the business unit, 3 to 9 object accounts (8 and 9 kept for Job Cost's posting accounts). Whether an account takes
  postings is its posting edit code's (N: none). Treating some levels as titles only is a company's own choice.
  - Sources: <https://docs.oracle.com/cd/E26228_01/doc.93/e21540/ovrvw_acct_setup.htm>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15109/create_chart_of_accnts.htm>
  - AP Coder: uses the level only to name each account's category from the title above it (`core/chart.py`
    `HEADER_EDIT`); never blocks an account on its level. An account its file gives no title above (a refresh of
    accounts changed since, B-3288; a chart in parts whose title is in an earlier part, B-3350) takes the nearest
    title of its business unit in object and subsidiary order, the order Oracle displays accounts in (section 7.2.9 of
    the second source); that titles roll up in that order is not said there (unverifiable), so only an account with no
    title otherwise is given one, and a category only steers suggestions, never money. A business unit whose rows a
    file gives out of that order, or in more than one run (a report writer's pull has no order of its own), takes no
    title from the file's order: all its accounts are named in that order (`core/chart.py` `RowOrder`, B-3433); so
    does every business unit a refresh's file touches, named over the chart as the refresh leaves it (B-3445).
- **J-111** · confirmed (the sort) / unverifiable (JD Edwards' own order) · On IBM i, DB2's default sort sequence
  (system value `QSRTSEQ`) is `*HEX`: "No sort sequence table is used. The hexadecimal values of the characters are
  used to determine the sort sequence." In EBCDIC (CCSID 37) the letters (`A` is X'C1') come before the digits
  (X'F0' to X'F9'), so there an object account with a letter sorts before an all-digit one; in ASCII and UTF-8 (and
  so in AP Coder's text order) the digits come first. Which order JD Edwards' own account lists follow on each
  platform is not on Oracle's public pages.
  - Sources: <https://www.ibm.com/support/knowledgecenter/ssw_ibm_i_74/rzakz/rzakzqsrtseq.htm>;
    <https://public.dhe.ibm.com/software/globalization/gcoc/attachments/CP00037.pdf>
  - AP Coder: names a business unit's titles in text order of object and subsidiary (J-40). A business unit whose
    object accounts mix letters and digits, on a system that lists them letters first, could see an account under
    another title than JD Edwards shows: only its category (a suggestion's hint) can differ, never its account or
    money (docs/KNOWN_LIMITS.md).
- **J-41** · confirmed · F0901's `FMOD`: M a model account, C a consolidated one, blank neither; set by the system.
  - Source: <https://docs.oracle.com/cd/E16582_01/doc.91/e15109/create_chart_of_accnts.htm>
  - AP Coder: reads `FMOD` when the chart has it (`core/chart.py` `MODEL`, `CONSOLIDATED`): an account flagged M or C
    is left out of the chart, never offered, and counted apart (B-3078, B-3111); a chart without the column reads as
    before.
- **J-42** · confirmed · F0006's posting edit code (`PECC`): blank and K take postings (K: the budget locked), N
  takes none, P takes none and the job may be purged.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/posting-edit-code.html>
  - AP Coder: blank, ACT and K are open (`core/chart.py` `ACTIVE`, D-290), in the JD Edwards API sync too (B-3079).
- **J-43** · confirmed · Oracle's subledger types (UDC 00/ST) are A (address book), C (business unit), E (equipment),
  I (item), W (work order) and S (structured); X, Y and Z are each company's, checked against no table, their format
  set by the first letter of Description 02 (A, N or C).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/additional-subledger-types.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaga/subledger-type-codes-00-st.html>
  - AP Coder: keeps a subledger (8 characters) and its type (1) as given (`coding/posting_edits.py`
    `SUBLEDGER_MOST`, `TYPE_MOST`); checks neither against a table.
- **J-138** · confirmed · An account number is business unit.object.subsidiary (business unit.object without a
  subsidiary): the business unit "designates the accounting entity to charge", the object "is required for
  transaction entry", the subsidiary is optional. An object.subsidiary alone is not an account.
  - Sources: <https://docs.oracle.com/cd/E16582_01/doc.91/e15109/undrstnd_the_chart_of_accts.htm> (6.1, 6.2);
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/business-unit-object-subsidiary-format.html>
  - AP Coder: a line is never filled with an object.subsidiary alone (`core/chart.py` `split_account` reads its first
    part as the business unit, and the voucher holds a line without a whole account). A supplier whose lines nearly
    all went to one object.subsidiary over several business units is said so, the business unit left to pick
    (`supplier_prior.Prior.one_code`, B-3655); filling it with a guessed business unit is a setting, off by default (D-412).

## Suppliers (F0101, F0401) and banks (F0030)

- **J-44** · company practice · Search types (UDC 01/ST) are each company's own. Oracle's examples are E (employees),
  X (former employees), V (suppliers), C (customers), P (prospects), M (mailing lists), TAX (tax authorities) and O
  (companies). F0101's `SBLI` (Subledger Inactive Code) stops an address being used as a G/L subledger; it is not a
  payment hold.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/human-capital/9.2/eoahf/search-type.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoaab/address-book.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/inactivating-an-address-book-record-from-use-as-a-subledger.html>
  - AP Coder: reads the search type (`coding/vendors.py` `SEARCH_TYPE`): E is never taken as a supplier
    (`EMPLOYEES`, D-349), nor the types typed as never taken, X by default (`Store.never_search_types`, D-359); the
    types typed for retired suppliers hold them (`Store.retired_search_types`, D-352), and those typed for the
    companies of the group mark them (`Store.intercompany`, D-353). `SBLI` is read and kept (`SUBLEDGER_INACTIVE`),
    and holds a supplier only when a company ticks that it should (`Store.holds_subledger_inactive`, off by default,
    D-356). A payment hold is F0401's `HDPY` (`MASTER_ALIASES`).
- **J-45** · confirmed · The supplier's G/L offset (F0401 `APC`) is the voucher's offset unless keyed otherwise, and
  picks AAI `PCyyyy`: the company's, else company 00000's, else an error. Which offset a company gives its
  intercompany suppliers (ZIC, say) is its own.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/g-l-offset-general-ledger-offset.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/understanding-accounts-payable-aais.html>;
    <https://erpref.com/920/Table/Detail/F0401>
  - AP Coder: reads and keeps each supplier's `APC` (`coding/vendor_info.py` `IN_MASTER`), and a class a company
    types for its companies of the group marks those suppliers (`Store.intercompany`, D-353). The keying sheet types
    no G/L offset: Standard Voucher Entry takes the supplier's. The batch files send none by default; with
    `send_gl_offset` (D-378) `VLGLC` is the supplier's own `APC`, blank when it has none (J-16). The mark gives a
    company of the group's vouchers Settings' intercompany terms code (D-377) and is offered to the closely related
    election lists (T-16). The AAIs' `PCyyyy` of the classes those suppliers carry (`Store.intercompany_classes`) are
    offered as intercompany payable objects, one click each (D-374, J-46).
- **J-64** · confirmed · F0101's person/corporation code (`TAXC`, the Additional 1 tab of Address Book Revisions;
  UDC H00/TA) says whose the address's tax ID is. For U.S. entities: blank or C a corporate entity, P an individual,
  N a non-corporate entity; for others: 1 an individual, 2 a corporate entity, 3 both an individual and a corporate
  entity, 4 a non-corporate entity, 5 a customs authority. 1099 reporting takes only P and N. A company may add codes
  of its own to H00/TA (company practice: what one means is that company's).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoaab/additional-1.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoayp/setting-up-person-corporation-code.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/localizations/9.2/eoaed/record-identification-type-codes-h00-ta.html>
  - AP Coder: reads the code from a supplier export and the vendor information list (`coding/vendor_info.py`
    `COLUMNS["person_or_corporation"]`, F0101 `TAXC`); a supplier whose code is not a business's (`BUSINESS_CODES`:
    C, N, 2, 4, 5) keeps neither tax ID, so a person's own number (P, 1, 3, or a code the company added) is never
    kept (`kept_tax_id`, D-346), the supplier master's Tax ID read the same way (`coding/vendors.py` `master_rows`)
    and the JD Edwards sync too (`erp/jde_sync.py`). Blank is a corporate entity to JD Edwards, but an address book
    often leaves it blank for people: nine digits alone with a blank code are kept as none (D-346).
- **J-74** · confirmed · Voucher entry takes a voucher's tax rate/area from its business unit (F0006 `TXA1`) when it
  has one, else from the supplier (F0401 `TXA2`), and its tax explanation code always from the supplier (F0401 `EXR2`),
  "regardless of whether it uses the tax rate/area from the business unit"; the person may override both. A
  purchase order takes both from the supplier (the area from the ship-to instead by a processing option); a PO line's
  Tax Y/N must be Y "for the system to calculate taxes on the voucher", and a purchase order with code V or C changes
  how Voucher Match applies the tax; tax information may also be entered on each row of Voucher Match (W4314A). A
  batch voucher (R04110Z) with no area or code takes F0006's or F0401's unless a processing option bypasses them.
  That each Voucher Match row starts from its PO line's own area and code is not said in so many words (believed).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-default-values-for-taxes.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/tax-rate-area-and-tax-explanation-code-defaults.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-information-for-purchase-orders-and-sales.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15153/taxinfo_on_order_transactns.htm> (the PO line's Tax Y/N,
    Voucher Match's detail area)
  - AP Coder: keys the area and code Settings give the invoice's province of supply (the tax map, D-210), not the
    supplier's. It keeps the supplier master's `TXA2` and `EXR2` (`coding/vendor_info.py` `IN_MASTER`) and the
    business unit master's `TXA1` (`core/chart.py` `BU_ALIASES`), shown on What is loaded; the keying sheet says under
    a voucher what JD Edwards will offer when it is not what is keyed: the area of the header business unit keyed,
    else the supplier's, and the supplier's code, whose each is, a note and no hold (`erp/jde_tax_areas.py`
    `offered_said`, D-388, D-395); a PO-matched voucher's rows carry each PO line's own tax (F4311 `TX`, `EXR1`, `TXA1`) and
    a row keyed otherwise says so (`erp/jde_match.py` `keyed_match`). Which business unit Voucher Entry takes the area
    from (the header's or a distribution line's) is not on Oracle's pages: the note takes the header business unit
    keyed, and with none keyed, or no business unit's area loaded (B-3315), says the supplier's area "unless the
    business unit has one" (unverifiable: a note only). The build sheet asks for all three (`bench/jde_exports.py`
    `BUILD_SHEET`: the business units' `MCTXA1`, the supplier master's `A6TXA2` and `A6EXR2`). Whether AP keeps what
    Voucher Entry offers is a question in the JDE worksheet (`erp/jde_worksheet.py`, B-3364). With GL accounts &
    tax's switch on (off by default, D-407), a supplier whose `EXR2` begins with E (J-06) is taken as charging no
    tax on an invoice that charges none: NO_TAX_CHARGED is information and its lines Exempt where no PST or QST is due
    (D-410, TAX_LAW_FACTS.md T-34); the voucher is keyed as before.
- **J-48** · confirmed · F0030's record type `BKTP`: G a company's G/L bank account, V a supplier's bank account
  (others: C customer, B transit, D drafts).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/understanding-bank-account-setup.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/localizations/9.2/eoajp/payor-and-payee-bank-account-information.html>
  - Its columns carry the prefix AY (`AYAN8` the address number, `AYBKTP`, `AYTNST` the bank transit number); the
    account number is the data item `CBNK`, beside `IBAN` and `SWFT`; Set Up Bank Accounts By Address (W0030AA)
    titles them Address Number, Bank Transit Number, Bank Account Number, Control Digit, SWIFT Code and IBAN.
    Sources: <https://docs.oracle.com/en/applications/jd-edwards/localizations/9.2/eoauk/bank-accounts-by-address.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15109/set_up_bank_accnts.htm>
  - AP Coder: loads no supplier bank accounts from a file (with the JD Edwards API sync switched on by an Admin, the
    sync keeps a supplier's transit number and last four digits, D-104); the company's bank accounts are typed
    (`Store.bank_accounts`, the Bank accounts tab of `web/pages/accounts.py`, D-66). A file of F0030 left among a
    pull's files is told by its name (F0030 first, J-110, nothing of it read: `ops/jde_import.py` `bank_named`), a
    CSV file by the line of its column titles (`bank_titles`, looked for under title lines as a report's are, B-3428),
    a workbook's sheet by its header row (`ops/jde_loads.py` `survey`), both as `erp/import_specs.py` `bank_header`
    tells them (B-3431: an F0030 column, a bank account number, or a routing number beside an account number; a
    supplier list widened with bank columns stays the supplier list, B-3429, as any report whose titles its reader
    recognises stays that report, the bank columns said not read, B-3482), and said, nothing under the titles read nor kept
    (B-3407). On the pages that take JD Edwards' data an upload so named, or whose titles hold supplier bank
    accounts (a supplier list widened with them too), is refused, nothing of it kept (`web/files.py` `bank_refusal`,
    B-3442); the company's own list of bank accounts (`import_specs.own_banks`) is never taken for one. The Bank
    accounts tab and the Statements upload refuse suppliers' bank accounts by their column titles alone
    (`import_specs.supplier_banks`, B-3462: `AYAN8` or "Address Number" beside a bank account number, or a supplier
    list widened with bank columns), never a file for its F0030 name: F0030 holds the company's own G/L bank
    accounts too (record type G). Only rows of column titles are looked at (B-3457), and a title naming a bank
    account number in other words ("Supplier Bank Account Number", "(CBNK)" after it) is one, never a G/L bank
    account (B-3460).
- **J-108** · confirmed · F0030's bank account number is found under two column names: `AYBNK` in Oracle's own example
  of the rows Bank Accounts by Address writes (`AYBKTP | AYTNST | AYBNK | AYAN8 | AYDL01`), and `AYCBNK` by the data
  item `CBNK`, which Oracle names the bank account number of F0030 (the processing option of P0030A, "Customer Bank
  Account Number (CBNK)"; Oracle Support's "Bank Account Number Field (F0030 CBNK)", Doc ID 2096126.1).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/localizations/9.2/eoauk/bank-accounts-by-address.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15109/set_up_bank_accnts.htm>;
    <https://support.oracle.com/knowledge/JD%20Edwards%20EnterpriseOne/2096126_1.html>
  - AP Coder: both are a bank file's titles (`import_specs.BANK_COLUMNS`), with `CBNK` alone, and "Bank Account Number
    (CBNK)" read without its bracketed data item (`import_specs.bank_key`, B-3460).
- **J-109** · confirmed · F0030's Bank Transit Number is the routing number of the bank: "the number assigned to a
  particular bank by the Federal Reserve to facilitate the clearing of funds" (Oracle's field help); its SWIFT Code
  field is the beneficiary's "SWIFT address or routing/transit number". A routing number, under that title or the
  banks' own ("Routing Number", "ABA", "Transit"), is a bank file's column.
  - Source: <https://docs.oracle.com/cd/E16582_01/doc.91/e15109/set_up_bank_accnts.htm>
  - AP Coder: `import_specs.BANK_ROUTE`, a bank file's title beside an account number (B-3431).
- **J-110** · confirmed (the table) / company practice (the file's name) · F0030 is the Bank Transit Master table,
  where the bank account programs "update and store bank account information". That a pull's file is named by its
  table first is not Oracle's (the page names no export file): it is how a pull's files are named for AP Coder (the
  pull guide's names, read by `jde_import._by_name`), so a file whose name starts with F0030 is taken for the bank
  accounts whatever its columns. A wrong guess only leaves a file unloaded and says so.
  - Source: <https://docs.oracle.com/cd/E16582_01/doc.91/e15109/set_up_bank_accnts.htm>
  - AP Coder: `jde_import.bank_named` (B-3431): the name wins over a supplier list's titles.

## AAIs (F0012)

- **J-46** · confirmed · AAI item names are fixed by Oracle: PC and `PCyyyy` the payable (trade) account, PB the bank,
  PT and `PTyyyy` the taxes, PCRETN the retainage payable. A blank `VLGLBA` takes PB. A G/L offset of RETN is
  Oracle's example for retainage. Which tax items and accounts a company sets up is its own.
  - Sources: <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/creating_vouchers.htm>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/understanding-accounts-payable-aais.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields.html>
  - Sources (F0012's key, the item and the company): <https://erpref.com/920/Table/Detail/F0012>
  - AP Coder: reads F0012 on the JD Edwards files page's card 11, as a sheet of the one workbook and by `jde import`
    (`erp/jde_aai.py`, D-374), and offers, one click each, PC's object as the trade payable, PCRETN's as the
    retainage payable, PT's and PTyyyy's as tax objects and PCyyyy's as an intercompany payable for an offset of the
    suppliers of the group (D-353) or one a person ticks; nothing else is saved alone. With no tax object saved, a
    load of the past coding reads its tax lines by the objects of PT and PTyyyy, without a click, and saves them: a
    G/L pull of the distribution lines alone (J-90) has almost no tax line to tell them by (`ops/journal_cmd.py`
    `aai_tax`; a tax object saved, a person's own, is never replaced; none known at all: the load says to load the
    AAIs first, `NO_TAX_OBJECT`). Once a list is saved, a load never adds to it by itself: a PT object of the AAIs,
    or one the file's own lines show (too few lines tell none), that the list lacks is named in the load's notes with
    where to add it (`journal_cmd.not_saved`, B-3413). The guide (docs/PROTOTYPE.md) and the past coding card say
    to load the AAIs before the past coding, Load all and `jde import` load them first, and a load that knows no tax
    object links to their card (B-3419). PB is read and never offered:
    `VLGLBA` comes from Settings' bank accounts (`JdeSettings.bank_glba`, D-66), blank for PB. The payable, retainage
    payable and tax objects otherwise come from the past coding (`core/chart.py` `CONTROL_KEYS`, D-269, D-350).
    A sheet whose item column has a title any list may have (Item, Item Number, ITEM) and no sequence number is told
    as the AAIs only when its items are named as these are, two letters then letters or digits, and one of them is
    PC, PT or PB or begins with them (`import_specs.aai_list`, B-3157, B-3165: stock codes such as BOLT are not),
    every row read judged (a pull's CSV part: the rows of its first 64 KB, B-3174); under all six of the data
    dictionary's titles a query tool gives F0012 by default (Item Number and Company, F0012's key as erpref names
    it, Business Unit, Object Account, Subsidiary, Description) it is the AAIs whatever its rows (B-3174). The
    field's length is not checked against Oracle's (8 characters are allowed).
- **J-136** · confirmed · The tax AAIs are one item a system: PT, with the tax area's G/L offset after it (`PTyyyy`),
  is Accounts Payable's; RT is Accounts Receivable's; GT is General Accounting's, used when a journal entry with tax
  is entered (not when it is posted). A voucher's GST, HST or QST posts through `PTyyyy`, the G/L offset of its
  authority in the tax area: for VAT and Canadian GST `PTyyyy` is the only valid offset (J-05), and a `PTyyyy` not
  set up, for the company or for 00000, is an error when the voucher is processed; a use tax (codes U and B) always
  through PT with no offset, to PT's account with the voucher's tax area as its subsidiary when that account exists,
  else to PT's account itself (J-33). Each item is the company's own, else company 00000's.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/aai-hierarchy.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/vat-tax-aais-for-the-accounts-payable-accounts-receivable-and.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/tax-aai-pt-for-the-accounts-payable-and-procurement-systems.html>
  - AP Coder: sends vouchers, never a journal entry with tax, so GT has no part in what it sends. The AAIs it reads
    are PC, `PCyyyy`, PCRETN, PT, `PTyyyy` and PB (J-46, `erp/jde_aai.py`), never RT or GT. Settings → JD Edwards
    E1's checklist (`web/pages/settings_jde.py` `CHECKLIST`) and the worksheet's question `info:aai`
    (`erp/jde_worksheet.py`) ask how PT and `PTyyyy` post each tax (B-3477).
- **J-47** · company practice · How a company keys retainage pay items and intercompany vouchers is its own; Oracle
  documents RETN only as an example offset and PCRETN as the AAI.
  - Source: <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/creating_vouchers.htm>
  - AP Coder: a subcontract's retainage is keyed in Voucher Match and a release is held for a person
    (`erp/jde_retainage.py`, D-273); the intercompany and retainage payable objects are settings (`core/chart.py`
    `CONTROL_KEYS`; `erp/journal.py` `PayableObjects`, D-350), and which supplier is a company of the group a
    company's own codes (`Store.intercompany`, D-353). Such a supplier's vouchers go with Settings' intercompany terms
    code when one is set (`JdeSettings.intercompany_terms_code`, VLPTC and the keying sheet's Payment terms, D-377),
    and no due date, JD Edwards working it out from the code (J-65).

## Purchase orders (F4301, F4311, F43121, F40205)

- **J-23** · confirmed · F0411's `PO` is 8 characters of text, not validated; F4311's order number `DOCO` is a
  number. Whether a PO number is zero-padded in `PO` is not stated (unverifiable).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/optional-fields.html>;
    <https://erpref.com/920/Table/Detail/F4311>
  - AP Coder: never sends a longer one (`erp/jde_voucher.py` `PO_WIDTH`, D-87), and compares PO numbers with their
    leading zeros dropped (`core/keys.py` `po_key`), so padding does not matter.
- **J-49** · confirmed · The retainage percent (`PCRT`, a fraction: .10 is 10%), the retainage indicator (`RETI`,
  shown only, it changes nothing) and the hold code (`HOLD`) are on the order header F4301; F4311 has no `PCRT`.
  - Sources: <https://erpref.com/920/Table/Detail/F4301>; <https://erpref.com/920/Table/Detail/F4311>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoasu/entering-supplier-details.html>
  - AP Coder: reads `PCRT` from the header or a line file, a fraction under 1 as its percent (`coding/po.py`
    `retainage_percent`, D-273; one above 100, which no percent is, as a pull of the table may write it without its
    decimal point, J-67, is not read and the load names its order: its file decimals are not on Oracle's public pages,
    so it is never read by a guess), and the header's `HOLD` and `RETI` (`COLUMN_ALIASES`, D-345): an order on hold is
    warned on (PO_ON_HOLD); `RETI` switches no matching rule (`po.is_subcontract`: the order type and the percent,
    D-363), and Y with no percent loaded holds the order for a person (`po.retainage_unknown`, PO_RETAINAGE_UNKNOWN,
    D-360).
- **J-85** · confirmed (whether a change to the header stamps its lines: unverifiable) · The order header (F4301, keyed
  by order company, number, type and suffix) holds the order's Hold Code (UDC 42/HC), Retainage % and Payment Terms,
  entered on the Order Header; each table keeps its own Date Updated (J-71). Oracle's public pages do not say whether
  changing a header field (a hold put on or taken off) changes the Date Updated of the order's lines in F4311.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/order-header.html>;
    <https://erpref.com/920/Table/Detail/F4301> (the key); <https://erpref.com/920/Table/Detail/F4311>
  - AP Coder: reads the hold code, retainage percent and flag from the header joined to each line (J-49), not the
    order's payment terms (a voucher's terms are its supplier's). A refresh of the PO lines joined to their header and
    pulled by either table's Date Updated brings every line of an order whose header alone changed: merged by line
    (B-3279), the order takes the header's new hold code, flag and percent (PO_ON_HOLD put on and lifted on the next
    invoice), nothing doubled, a line's received quantity its own and never added to, and the load says the header
    alone changed (B-3381). A pull filtered by F4311's Date Updated alone would miss such a change until the next whole
    pull, so docs/JDE_E1.md asks for the lines whose own or whose header's Date Updated is on or after the last pull.
- **J-50** · confirmed · Oracle's order types include OP (purchase order), OS (subcontract), OB (blanket), OR
  (requisition) and OQ (quote); every order type is in UDC 00/DT.
  - Sources: <https://docs.oracle.com/cd/E16582_01/doc.91/e15149/set_up_subc_mgmnt.htm>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/processing_special_orders.htm>
  - AP Coder: a subcontract's order types are a setting, OS by default (`JdeSettings.po_subcontract_types`,
    `coding/po.py` `SUBCONTRACT`, D-358); a PO is its number, type and company (D-267); the voucher's PO type is a
    setting (`JdeSettings.po_document_type`, OP by default); the build sheet's open PO lines ask for OP and OS and
    the company's own (`bench/jde_exports.py` `BUILD_SHEET_ORDER_TYPES`, D-357).
- **J-51** · company practice · Order types beyond Oracle's are each company's own.
  - Source: <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/processing_special_orders.htm>
  - AP Coder: takes every order type a PO file has (D-267, D-357); a company's own subcontract types are typed in
    Settings (`JdeSettings.po_subcontract_types`, D-358).
- **J-52** · confirmed · Line type T is text only. Line types are each company's (F40205), with a Text Line flag
  (`LFTXYN`) and an A/P Interface flag (`LFAPI`).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/line-type.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/defining-order-line-types.html>
  - AP Coder: reads the line type and leaves a line of type T out of an order's lines, counted as skipped
    (`coding/po.py` `TEXT_LINE`, `_order_line`, B-3070). Not yet: a company's own text line types (F40205's
    `LFTXYN`) are not known.
- **J-53** · unverifiable · Oracle's public pages do not say whether F4311 may hold a row with order number 0.
  - Source: none found.
  - AP Coder: leaves a row of order number 0, or of order type "*", out as no order's line, counted as skipped
    (`coding/po.py` `PLACEHOLDER`, `_order_line`, B-3070); an order numbered 0 is no invoice's PO, so this is harmless.
- **J-54** · confirmed (match types 1, 2 and 3; type 4, and how E1 writes a reversed receipt: unverifiable) ·
  F43121's Type - Match Record Type (`MATC`) says what a row is: 1 a receipt (no voucher yet), 2 a voucher's match,
  3 a voucher's match reversed, 4 a receipt reversed; types 3 and 4 are audit records only. With formal receiving
  (three-way) a receipt writes a row and the voucher matched to it another; with informal receiving (two-way) only
  the voucher writes one, so a company that matches vouchers to PO lines without receipts has rows of types 2 and 3
  alone. A receipt row's open quantity and amount (`UOPN`, `AOPN`) say what is received and not yet vouchered, and a
  receipt can be reversed only once no voucher is matched to it. The table's primary key is `MATC`, `DOCO`, `DCTO`,
  `KCOO`, `SFXO`, `LNID`, `NLIN`, `DOC` (unique: J-29), so a line's several voucher matches (number of lines 0)
  differ by their voucher's document. Oracle's E1 pages name types 2 ("created by voucher match") and 3 ("reversed
  by voucher match") for the receiver's non-billable companion table F43127. Type 4, and that reversing a receipt
  turns the receipt's own row into type 4 (its key's match type changed), are in Oracle's JD Edwards World guide;
  for E1 only users quote its data dictionary (some posts swap 3 and 4), and none of Oracle's public E1 pages says
  whether a reversed receipt is written as that row changed or as a new row (a higher number of lines, a negative
  quantity and amount).
  - Sources: <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/using_receipt_processing.htm> (formal and
    informal receiving, reversing a receipt); <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/retention-2.html>
    (match types 2 and 3); <https://docs.oracle.com/cd/E26228_01/doc.93/e21561/enter_receipts.htm> (JD Edwards
    World A9.3: the four types, a reversed receipt's row); <https://erpref.com/920/Table/Detail/F43121> (the key);
    <https://www.jdelist.com/community/threads/f43121-column-prmatc-what-do-the-values-stand-for.9792/> (users
    quoting E1's data dictionary)
  - AP Coder: keeps F43121's rows of types 1 and 4 by the table's whole key, a row pulled again (by Date Updated)
    taking the place of the one kept; a row of type 2 or 3 is never counted as received (`coding/receipts.py`).
    What a line received is its type 1 rows as signed less its type 4 rows whatever their sign
    (`core/store/receipts.py` `_NET`), so a reversal written as a new row of either type with a negative quantity
    nets to nothing, and so does a receipt's row turned into type 4 when the receipt was kept from an earlier pull
    (both keys kept); in a first pull of that row alone, or a replace of the receipts, it is taken off, so a line is
    counted as received less, never more, and is held for a person to look at (unverifiable either way: no guess
    counts goods as received that were not). A receivers file of types 2 and 3 alone is said as what it is, not
    refused: a company matching to PO lines needs no receipts and keeps Settings' Match to on PO lines (with
    receipts kept it is not told so, B-3314); nothing is loaded or emptied, on the JD Edwards files page's card 10,
    Load all and `jde import` (its dry run too, B-3297). Matched to receipts with none
    loaded, the Settings page and `doctor` say so (`erp/jde_settings.py` `receipts_none`). The 3-way match takes a
    line's received quantity, or a dollar line's received amount, from its receipts when they are loaded (the
    amount, `AREC`, is in the company's own currency: only for an order in it), else the PO line's `UREC`
    (`coding/po.py` `received_of`). `UOPN` and `AOPN` are kept, not used yet; the open amounts still come from the
    PO lines' `AOPN`. The JDE worksheet asks whether vouchers are matched to receipts or PO lines (Match to) and how a
    reversed voucher match is written (`erp/jde_worksheet.py`, B-3364).
  - Observed (one live system's data, not Oracle's statement): in a large sample of reversed voucher matches, every one
    was the match's own row with its match type changed from 2 to 3 in place, no reversing row written; credit memos'
    matches (negative amounts) alike. AP Coder keeps no row of type 2 or 3 either way, so a match reversed in place
    between two pulls is never counted, for a company that receives too; a receipt's own row turned from 1 to 4 in
    place on a later pull nets the receipt out, both keys kept (`coding/receipts.py` `VOUCHER_MATCHES`; a refresh of
    each is pinned by the receipts' tests).
- **J-70** · confirmed · A purchase order line's Quantity Open is "the original quantity for the order detail line,
  plus or minus any changes to that quantity, minus all quantities shipped, received, and vouchered to date". With
  the two-way match a voucher is made from the order detail line; with the three-way match (formal receipts) from
  the receipt records it is matched to, which leave open whatever part of a receipt the invoice does not bill.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/supply-chain-manufacturing/9.2/eoamm/quantity-open.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/understanding-voucher-creation.html>
  - AP Coder: matched to PO lines (2-way), a voucher match kept at approval whose PO line has less open since than
    it matches (vouchered in part since) is held from Ready to export and a new batch (`coding/po.py`
    `kept_not_offered`; matched to receipts a receipt lowers the open quantity too, so not then). Matched to
    receipts (3-way), the keying sheet warns of a row matching more than its PO line received (`po.received_now`,
    `erp/jde_keying.py` `_match_said`), as it warns of one over what is open. Not yet: matched to receipts, the
    sheet still compares a row with the line's open quantity too, which a receipt has lowered.
- **J-55** · company practice · Order statuses are each company's order activity rules (UDC 40/AT); Oracle's sample
  ends at 999, "Complete - Ready to Purge".
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoapr/understanding-order-activity-rules.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoasr/activity-status-codes-40-at.html>
  - AP Coder: a line whose next status is 999 is closed, as is one whose last status is one that closes a line:
    the statuses typed in Settings, 980 (cancelled) by default, which the statuses typed replace (980 typed too
    when it closes lines there, B-3148) (`coding/po.py` `JDE_CLOSED`, `Statuses`; `JdeSettings.po_closed_statuses`,
    D-344; emptied, it is 980 again, B-3093). The next
    statuses of an order waiting for an approval are typed there too, none by default
    (`JdeSettings.po_approval_statuses`, PO_ON_HOLD, D-345). 980 is not on Oracle's public page (unverifiable).
- **J-56** · confirmed · F4311 has foreign currency columns: `CRCD`, `BCRC`, `FRRC`, `FEA`, `FAP`, `FREC`, `FUC`.
  - Source: <https://erpref.com/920/Table/Detail/F4311>
  - AP Coder: reads `CRCD`, `BCRC`, `FRRC`, `FEA` and `FAP` (`coding/po.py` `COLUMN_ALIASES`, D-264, B-3071); an
    order with no base currency takes its company's (`erp/jde_settings.py` `currencies_of`, D-341), and a foreign
    amount the file lacks is worked out in the order's currency (B-3080).

- **J-69** · unverifiable · E1 shows an order line number (`LNID`, of F4311 and F43121) with three decimals (line 1
  is 1.000; a line split off line 1.00 is 1.01, the next 1.02, as Oracle's Line Splits page shows); how many file
  decimals the data item has is not on Oracle's public pages, though users on Oracle's own forum describe it as six
  digits with three decimals, so line 1 is kept as 1000 and its split line as 1010 (J-67).
  - Sources: <https://community.oracle.com/mosc/discussion/4198050/fetch-fails-if-line-id-greater-than-999> (a
    user's thread, behind Oracle's support login);
    <https://docs.oracle.com/en/applications/jd-edwards/supply-management/9.2/eoasr/line-splits.html> (a split
    line's number).
  - AP Coder: keys a PO line as E1 shows it, three decimals (`coding/po.py` `_erp_line`). Only a JD Edwards file
    (open PO lines, receipts) whose every line number is a whole number of at least 1000 (1000, a split line's 1010)
    written with no decimal point (a table's stored value never has one, J-67: "1000.000" is line 1000.000 as E1
    shows it, B-3276) is read as written without its decimal point (`LINE_DECIMALS`, `raw_lines`, `raw_line`, B-3256), on the cards,
    Load all and `jde import` (each file whole, its CSV parts and chunks together), and said (`RAW_LINES`); an order
    with a line 1000 beside a line 1 (a formatted file of an order of a thousand lines) is read as written, and so is
    another ERP's file. So the keying sheet's line to key in Voucher Match is E1's own (1.000), and a file
    written either way names each line alike (B-3227). A line number that is not above 0 (a negative one) is taken as none, as one that
    is not a number is: each such line kept in its own place, an invoice matched to it held for its line number
    (B-3509; that E1 never writes one is not on Oracle's public pages, so taken as none it does no harm).

## Tax rules (F0022)

- **J-81** · confirmed (the fields and their meaning) / unverifiable (which value is compared, and the batch voucher
  processor) · JD Edwards' tax rules by company (P0022, table F0022) hold, for the A/P system among others, a tolerance
  with a warning and an error limit, each a percent ("the maximum percent of change that you can make to the tax
  amount on an invoice, voucher, or journal entry before the system issues a warning message", entered as a whole
  number, 5.00 for 5%) or an amount (the % and Amt options). A change between the warning and the error limit is a
  warning; beyond the error limit the change is not allowed. The limits apply only to explanation codes V, B and C;
  for the others "the system issues a warning regardless of the change". A company with no rules of its own takes
  company 00000's. Oracle's page does not say the change is measured from the tax the system works out (the area's
  rate of the taxable amount), though that is what a change to the tax amount means; nor whether the batch voucher
  processor (R04110ZA) applies it.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rules.html>
  - AP Coder: reads no tax rules and has no setting for them. A voucher whose tax is within AP Coder's own rounding
    allowance (B-3203) but not the area's rate of the taxable amount to the cent, its rates added up nor each line's
    rounded on its own (B-3376), is said on the keying sheet as one JD Edwards may warn of, with both amounts (`erp/jde_voucher.py` `_check_area_rate` `area_off`, `erp/jde_keying.py`,
    B-3374): the tax keyed and what the area works out (under code B with the PST accrued, at the area's whole rate),
    nothing on a meals voucher without a meals tax area, whose meals note says why (B-3421); a tax at another rate is held (D-371) or said (`rate_said`). What each output can carry: docs/JDE_E1.md,
    "JD Edwards' own tax tolerance".

## Payment terms (F0014) and other UDCs

- **J-57** · confirmed · A blank payment terms code is a valid row of F0014, meant for the commonest term. A discount
  is a fraction (.02 is 2%). `PXDM` and `PXDD` give a proximate date (month 1, day 15: the 15th of next month).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/setting-up-standard-payment-terms-1.html>;
    <https://erpref.com/920/Table/Detail/F0014>
  - AP Coder: reads the discount fraction as its percent and the proximate rules (`coding/terms.py` `jde_table`,
    D-302), a discount with a proximate day and a day of the invoice's own month too (B-3076). The blank code's row is
    kept, the terms of a supplier of the master with no code of its own (`BLANK_CODE`, B-3075).
- **J-58** · company practice · Each company's terms codes (ZP, say) and their rules are its own, in F0014. Oracle
  documents the fields, not how every combination of them falls due.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/setting-up-standard-payment-terms-1.html>
  - AP Coder: reads the codes from the loaded F0014 (`coding/terms.py` `jde_table`, D-266); a rule it does not work
    out is said, never guessed (`jde_unsupported`).
- **J-59** · company practice · Pay statuses (UDC 00/PS): Oracle's are A (approved), H (held for approval), P (paid),
  R (retainage) and % (withholding); others are a company's own.
  - Source: <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/creating_vouchers.htm>
  - AP Coder: sends Settings' pay status (J-19).
- **J-60** · company practice · Payment instruments (UDC 00/PY) are each company's; Oracle's examples are C (check)
  and T (electronic funds transfer).
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/supply-chain-manufacturing/9.2/eoaso/payment-instrument.html>
  - AP Coder: reads and keeps each supplier's `PYIN` (`coding/vendor_info.py` `IN_MASTER`, D-353), and sends none: a
    blank `VLPYIN` takes the supplier's (J-16).
- **J-65** · confirmed · A voucher's due date left blank is worked out from its invoice date and its payment terms
  code (with no code, the supplier's terms in its supplier master: the payment terms of its Supplier Master Revision,
  F0401 `TRAP`, Payment Terms - A/P); one given is used as given (a discount due date entered by hand, the net due
  date `DDJ` is given the same date). On the batch file,
  `VLDDJ` (and the discount due date `VLDDNJ`) is to be left blank when `VLPTC` is completed: the voucher's processing
  works it out from the code.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/entering-standard-vouchers.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields-for-processing-discounts.html>
  - AP Coder: sends and keys the due date printed or worked out from the printed terms (B-924; none when it would
    be a guess), unless Settings send none; with the intercompany terms code (J-47, D-377) none, so JD Edwards works
    it out from that code (`erp/jde_voucher.py` `due_sent`, B-3186). With the due date from the supplier's own terms
    (Settings → Review, D-406) a standard voucher sends neither `VLPTC` nor `VLDDJ`, so JD Edwards works both out
    from the supplier master; AP Coder's own due date is the supplier's code worked out through the loaded F0014
    (`coding/terms.py` `payment`; `erp/jde_voucher.py` `TERMS_SUPPLIER`). Which terms a company keys, the printed or
    the supplier's, is company practice: a setting, the invoice's by default.

## Fiscal patterns and companies (F0008, F0010)

- **J-61** · confirmed · Fiscal date patterns are in F0008: R is the regular pattern, of 14 periods, and A to N a
  company's own. A company whose pattern is left blank has R; a transaction's G/L date picks its period in it. One
  pattern serves many companies: "If your companies all use the same fiscal date pattern, set up the fiscal date
  pattern once and then assign it to all companies" (Oracle, *Understanding Fiscal Date Pattern Setup*).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/understanding-fiscal-date-pattern-setup.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/setting-up-a-company.html>
  - F0008 is keyed by the pattern (`DTPN`) and the day its fiscal year begins (`DFYJ`); `D01J` to `D12J` (to
    `D14J`) are the last days of its periods: <https://erpref.com/920/Table/Detail/F0008>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15108/a_table_mappings.htm>
  - AP Coder: the open period is typed as dates in Settings (`JdeSettings.open_from`, `open_to`, D-182; per company,
    D-301), so any pattern works. F0008 is read on the JD Edwards files page's card 12, as a sheet of the one workbook
    and by `jde import` (`coding/companies.py` `fiscal_table`, D-375); with the companies' pattern and A/P current
    period loaded (J-62), each company's open period is offered there, the first to the last day of that period,
    and set only when a person clicks it; a pattern left blank is read as R. Companies of the same pattern, year and
    A/P period are offered as one row, its click setting each one's own open period (`period_groups`, D-416).
- **J-62** · confirmed · F0010 is keyed by company (`CO`). Company 00000 holds default values (dates, AAIs) and never
  takes a transaction. A company's current period (1 to 14) sets when E1 warns of a date before or after it (PBCO,
  PACO); AP and AR have current periods of their own beside the G/L's.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/setting-up-a-company.html>;
    <https://erpref.com/920/Table/Detail/F0010>
  - A/P's fiscal year, left blank, is the one General Accounting's begins (Oracle, *Setting Up a Company*, above).
  - AP Coder: reads each company's name and currency (`coding/companies.py` `COMPANY_ALIASES`, D-267), never company
    00000 as an invoice's (`DEFAULT_COMPANY`); an order with no base currency takes its company's (D-341). It reads
    the fiscal date pattern (`DTPN`) and the day the G/L's year begins (`DFYJ`), and A/P's current period and the day
    its year begins by title only (unverifiable: their field names and data dictionary titles are not on Oracle's
    public pages; a file without those columns gives no open period, never a guess): `open_periods`, D-375. With
    none loaded, a person picks one period of the patterns for every company (`pattern_periods`, D-419).
