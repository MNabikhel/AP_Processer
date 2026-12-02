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
  - Sources: <https://erpref.com/920/Table/Detail/F4008>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>
  - AP Coder: reads the areas on JD Edwards files (`erp/jde_settings.py` `TAX_AREA_ALIASES`, `tax_area_table`,
    D-266), `EFTJ` as the effective date and `EFDJ` as the expiry (B-3073; a row whose dates read the wrong way round
    takes the earlier as its effective date), and keeps every row of each area by its dates: the row in force on a day
    is the one compared (`area_in_force`, D-342). Not yet: item rows are not told apart from the area's.
- **J-02** · confirmed · An area's description is `TAXA`; F4008 has no `DL01`.
  - Source: <https://erpref.com/920/Table/Detail/F4008>
  - AP Coder: reads the title "Description" and the field `TAXA` (`erp/jde_settings.py` `TAX_AREA_ALIASES`, B-3073;
    `DL01` still read after it, as a pull may name it), and the build sheet's report 8 asks for `TATAXA`.
- **J-03** · confirmed · F4008 keeps rates as whole-number percents: 7 is 7%, never 0.07.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>
  - AP Coder: `erp/jde_settings.py` `tax_area_table` reads each rate as a percent; only a file whose every rate is
    under 1 (a sheet formatted as percents) is read as fractions, so an area under 1% reads right (B-3074).
- **J-04** · confirmed · A share of the tax that is not recoverable is set on line 3, 4 or 5 of the area with the
  "VAT Expense" option (`TT3` to `TT5`), its percent in that line's rate; valid with codes beginning C, B and V. For
  C and B it applies to the first rate only; for the others to the whole tax, booked against the first authority.
  For Canadian taxes the first line is always the GST part.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>;
    <https://sohigh99.github.io/dmseo/jde/docs/1413283.html> (a copy of Oracle's text, for `TT3`)
  - AP Coder: an area's rate is the sum of its rates but the lines 3 to 5 marked VAT Expense, read by their titles
    and `TT3` to `TT5` (`erp/jde_settings.py` `TAX_AREA_ALIASES`, `VAT_EXPENSE`, `tax_area_table`), whose rate is
    kept as the share not recoverable; the rate is compared with the province's taxes and the share said
    (`tax_areas_compared`, D-343). `TT4` and `TT5` are believed, not confirmed, so the build sheet does not ask for
    the three yet. What an area holds on a day, each rate line matched to the law's tax and a VAT Expense line left
    out: `erp/jde_tax_areas.py` `area_taxes` (D-367), its share kept as `AreaTaxes.kept`; a meals tax area is taken
    only with one rate line and a 50% share (D-372), never a two-tax area, and at the regular area's rate of the tax
    on the invoice date (else the voucher is held, B-3145); its share of the pay item's whole tax, worked out as JD
    Edwards multiplies it ("the system multiplies the nonrecoverable percent by the total tax"; no rounding is
    stated), is then sent as `VLNRTA` (J-37, B-3172). The areas
    loaded with one rate line and a 50% share are offered as meals areas on the tax areas card (D-383). Elsewhere the share is not applied to a voucher's tax.
- **J-05** · confirmed · Each authority of an area has a G/L offset (`GL01` to `GL05`) that picks AAI `PTyyyy`. Only
  code V uses the second and later offsets; code B needs a second one for the use tax; sales taxes ignore them.
  - Source: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/setting-up-tax-rate-areas.html>
  - AP Coder: reads no offsets; which accounts E1's tax lines post to is E1's own set-up.
- **J-63** · confirmed · A voucher's Service/Tax date (`DSVJ`, F0411Z1 `VLDSVJ`) is the date matched against the tax
  area's effective dates: the area's row in force on it gives the rates. Left blank, the G/L date is used.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/fields-required-for-processing-tax-information-on-batch-invoices.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaap/required-fields-for-processing-taxes.html>
  - AP Coder: sends the invoice date as `VLDSVJ` (`erp/jde_zfiles.py`), and the keying sheet shows it beside the tax
    area as the Service/Tax date to key (`erp/jde_keying.py` `Voucher.tax_date`), so an invoice dated before a rate
    change and keyed after it takes the rate of its own date (T-01). A tax at the area's rate of another date is held
    (check code JDE_TAX_RATE, D-371).

## Tax explanation codes (UDC 00/EX) and how a voucher's taxes post

- **J-06** · confirmed · Oracle's codes are V, V+, VT, U, UT, S, ST, B, BT, C, CT and E (AR is Property
  Management's), each with a fixed algorithm. A company's own code beginning B, C, E, S, U or V works as that
  letter's (V7 as V); any other letter works as a sales tax (S).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-explanation-codes.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/fields-required-for-processing-tax-information-on-batch-invoices.html>
  - AP Coder: balances V, C, B, E and blank (`erp/jde_voucher.py` `RECOVERABLE_BY_CODE`); a voucher with any other
    code, a company's own V7 included, is held (`JDE_TAX_AREA`), so an unknown code never posts.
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
    (`erp/jde_voucher.py` `_check_distribution`: `POSTING_UNBALANCED`); see J-31 to J-37 for each code.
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
    team on the settings worksheet (`erp/jde_worksheet.py` `info:blank_gross`, B-3178).
- **J-31** · confirmed · Code C (GST or HST plus a PST the supplier charged): the gross is goods + GST + PST and the
  tax amount GST + PST; E1 posts the GST through AAI `PTyyyy`, and the PST stays in the expense.
  - Source: <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm> (appendix C of a JD
    Edwards World guide, whose tax code table is E1 9.2's)
  - AP Coder: the same (`erp/jde_voucher.py` `RECOVERABLE_BY_CODE`, `_tax_amounts`).
- **J-32** · contradicted · Under code C, E1 does not add a G/L line for the PST: the distribution sent must add up to
  goods + PST. R04110ZA does not process a voucher out of balance unless its processing option allows it, and counts
  the tax when it works out what is to be distributed.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-explanation-codes.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15084/process_batch_vouchers.htm>
  - AP Coder: the distribution is the gross less the GST or HST, the PST inside it (`_check_distribution`).
- **J-33** · confirmed · Code B (GST or HST charged, PST self-assessed): the gross is goods + GST and the tax amount
  GST + use tax, the whole of both rates. The post credits the use tax to AAI PT (with the area as subsidiary),
  debits the GST to `PTyyyy` and credits the gross to AAI PC.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/vat-use-tax-b-voucher-entry.html>;
    <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm>
  - AP Coder: B is Settings' code for a self-assessed PST (`JdeSettings.self_assessed_code`, D-227). On an area that
    holds the PST, the tax amount sent is the GST and the use tax and the gross is sent with it (`erp/jde_voucher.py`
    `_accrued`, `erp/jde_zfiles.py` `voucher_rows`; the keying sheet's check line takes the use tax off). Whether
    R04110ZA or P0411 adds the use-tax distribution itself is the JDE team's proof-mode check; the keying sheet says
    what to do if it does. On a GST-only area (the prototype's) the tax amount is the GST alone (B-2343).
- **J-34** · contradicted · Under code B, E1 does not add the use tax to the expense when it posts: voucher entry puts
  goods + use tax on the G/L lines, and the post adds only the PT, `PTyyyy` and PC lines. A distribution of the goods
  alone leaves the voucher out of balance.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/vat-use-tax-b-voucher-entry.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/cross-product/9.2/eoatp/understanding-tax-explanation-codes.html>
  - AP Coder: a B voucher on an area that holds the PST has the goods and the use tax on its G/L lines, the use tax
    shared over the lines that owe it (`erp/jde_voucher.py` `_spread_accrued`, `_check_distribution`). Its
    Self-assessment report marks such a voucher as accrued by JD Edwards (`coding/taxreturn.py` `JDE_ACCRUES`,
    `erp/jde_voucher.py` `accrues_use_tax`), and with the AAIs loaded names the object of the AAI PT the post
    credits it to, the voucher's company's or else company 00000's (J-45), a note only (D-385).
- **J-35** · confirmed · Code U is Oracle's code for a Canadian PST the buyer self-assesses ("Use (PST in Canada)"):
  the gross is the goods, the tax amount the use tax, credited to AAI PT. Nothing in E1 limits U to US companies.
  - Sources: <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm>;
    <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/tax_explan_codes.htm>
  - AP Coder: U is the use tax code of a US company whose tax is keyed (`JdeSettings.use_tax_code`,
    `erp/jde_voucher.py` `us_keyed`, D-312, off by default), and of a Canadian supply charged nothing whose PST is
    owed on every line, when Settings gives its province a PST use tax area (`JdeSettings.pst_use_tax_areas`, none by
    default: the exempt code; `erp/jde_voucher.py` `_tax_area_code`, D-362). A tax map row with U is held.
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
    `JDE_TAX_AREA_MISMATCH`), as is another province's tax at the area's rate. A half tax on meals under V (J-37)
    passes only within the company's tolerance: a question for its JDE team.
- **J-39** · unverifiable · For the tax-only codes, E1 shares a tax amount out between an area's authorities in
  proportion to their rates. Oracle does not say it does so with a tax amount entered on a code that is not tax-only.
  - Source: <https://docs.oracle.com/cd/E59116_01/doc.94/e58755/ap_examples_tax_explain.htm>
  - AP Coder: a voucher whose only tax is the GST in a PST province is never sent with C on a GST + PST area: it goes
    with B (the PST owed on every line) or the exempt code with the GST on its own G/L line (B-922). On an area that
    holds no PST (one shared with other provinces) there is nothing to share it into: the tax map's code V or C is
    kept, the GST on the pay item (B-3128). Under V or C, a tax area that holds a tax the pay item doesn't carry, or
    none of one it carries, holds the voucher back (`erp/jde_voucher.py` `_check_area_fits`, check code
    JDE_TAX_AREA, B-3129; what an area holds: `erp/jde_tax_areas.py`, D-367); with a GST-only tax area set
    (`gst_only_area`, D-368), a pay item of the GST alone goes there with code V. A pay item one of whose taxes the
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
    turns its sign (`kept_gross`). Which code `VOD` holds, and how a changed gross is kept, are questions in the JDE
    worksheet (`erp/jde_worksheet.py`).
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
  `DCTO`, `KCOO`, `SFXO`, `LNID`, `NLIN`, `DOC`; F0901 `AID` (or business unit + object + subsidiary).
  - Sources: <https://erpref.com/920/Table/Detail/F0411>; <https://erpref.com/920/Table/Detail/F0911>;
    <https://erpref.com/920/Table/Detail/F43121>; <https://erpref.com/920/Table/Detail/F0901>
  - AP Coder: a voucher list's pay item is its company, type, document, pay item and extension, with its adjusting
    document type (`erp/registers.py`, B-3097); a PO is its number, type and company (D-267), and a PO line its number
    with the order suffix (`coding/po.py` `order_suffix`, B-3072), which a Voucher Match row carries and is mapped back
    by (`MatchRow.order_suffix`: the keying sheet's Sfx and F0411Z1T's `SFXO`, each only when a row has a suffix
    other than 000, B-3141); a receipt row of F43121 is kept by the table's
    whole key (`core/store/receipts.py`, a row loaded again replacing itself); a voucher of the G/L lines keeps its
    document number, so a void in a later file finds it (B-3107). `jde import` cuts a pull's chunks only where a
    voucher (F0411 `KCO`, `DCT`, `DOC`) or a G/L document (F0911 `KCO`, `DCT`, `DOC`, `DGJ`) ends, and refuses a table
    whose rows of one are not together (`ops/jde_import.py`, D-365); F43121's rows, each kept by the whole key,
    need no order and are cut anywhere.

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
- **J-28** · confirmed · F0911's ledger type `LT` (UDC 09/LT): AA the actual amounts, CA the foreign currency
  amounts, BA budgets. The AA row also holds the foreign amount (`GLACR`).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/ledger-type-and-lt.html>;
    <https://erpref.com/920/Table/Detail/F0911>
  - AP Coder: writes AA on F0911Z1 (J-17). The past coding reads the ledger type and only the AA rows (or a blank
    type); the others are counted and said, never learned (`erp/journal.py` `FLAT_ALIASES`, `ACTUAL`, B-3084).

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
    `HEADER_EDIT`); never blocks an account on its level.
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
- **J-48** · confirmed · F0030's record type `BKTP`: G a company's G/L bank account, V a supplier's bank account
  (others: C customer, B transit, D drafts).
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/understanding-bank-account-setup.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/localizations/9.2/eoajp/payor-and-payee-bank-account-information.html>
  - AP Coder: reads no F0030; the company's bank accounts are typed (`Store.bank_accounts`, the Bank accounts tab of
    `web/pages/accounts.py`, D-66).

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
    suppliers of the group (D-353) or one a person ticks; nothing is saved alone. PB is read and never offered:
    `VLGLBA` comes from Settings' bank accounts (`JdeSettings.bank_glba`, D-66), blank for PB. The payable, retainage
    payable and tax objects otherwise come from the past coding (`core/chart.py` `CONTROL_KEYS`, D-269, D-350).
    A sheet whose item column has a title any list may have (Item, Item Number, ITEM) and no sequence number is told
    as the AAIs only when its items are named as these are, two letters then letters or digits, and one of them is
    PC, PT or PB or begins with them (`import_specs.aai_list`, B-3157, B-3165: stock codes such as BOLT are not),
    every row read judged (a pull's CSV part: the rows of its first 64 KB, B-3174); under all six of the data
    dictionary's titles a query tool gives F0012 by default (Item Number and Company, F0012's key as erpref names
    it, Business Unit, Object Account, Subsidiary, Description) it is the AAIs whatever its rows (B-3174). The
    field's length is not checked against Oracle's (8 characters are allowed).
- **J-47** · company practice · How a company keys retainage pay items and intercompany vouchers is its own; Oracle
  documents RETN only as an example offset and PCRETN as the AAI.
  - Source: <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/creating_vouchers.htm>
  - AP Coder: a subcontract's retainage is keyed in Voucher Match and a release is held for a person
    (`erp/jde_retainage.py`, D-273); the intercompany and retainage payable objects are settings (`core/chart.py`
    `CONTROL_KEYS`; `erp/journal.py` `PayableObjects`, D-350), and which supplier is a company of the group a
    company's own codes (`Store.intercompany`, D-353). Such a supplier's vouchers go with Settings' intercompany terms
    code when one is set (`JdeSettings.intercompany_terms_code`, VLPTC and the keying sheet's Payment terms, D-377).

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
    `retainage_percent`, D-273), and the header's `HOLD` and `RETI` (`COLUMN_ALIASES`, D-345): an order on hold is
    warned on (PO_ON_HOLD); `RETI` switches no matching rule (`po.is_subcontract`: the order type and the percent,
    D-363), and Y with no percent loaded holds the order for a person (`po.retainage_unknown`, PO_RETAINAGE_UNKNOWN,
    D-360).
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
- **J-54** · confirmed · With formal receiving, a receipt writes a row to F43121 (match type 1) and a voucher another;
  a receipt row's open quantity and amount (`UOPN`, `AOPN`) say what is received and not yet vouchered. (Match types
  2, 3 and 4 are known from a community thread; Oracle's note on them needs a login.)
  - Sources: <https://docs.oracle.com/cd/E16582_01/doc.91/e15131/using_receipt_processing.htm>;
    <https://erpref.com/920/Table/Detail/F43121>
  - AP Coder: reads F43121's match type 1 rows as receipts and its type 4 rows as reversed receipts, taken off
    what their line received whatever their sign (unverifiable: from the community thread, so a wrong guess only
    flags a line as not received for a person to look at); other types are left out (`coding/receipts.py`). The
    3-way match takes a line's received quantity, or a dollar line's received amount, from its receipts when they
    are loaded (the amount, `AREC`, is in the company's own currency: only for an order in it), else the PO line's
    `UREC` (`coding/po.py` `received_of`). `UOPN` and `AOPN` are kept, not used yet; the open amounts still come from
    the PO lines' `AOPN`. The file is loaded on the JD Edwards files page's card 10, as a sheet of the one workbook,
    and by `jde import` (`ops/jde_import.py` `_load_receivers`).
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

## Fiscal patterns and companies (F0008, F0010)

- **J-61** · confirmed · Fiscal date patterns are in F0008: R is the regular pattern, of 14 periods, and A to N a
  company's own. A company whose pattern is left blank has R; a transaction's G/L date picks its period in it.
  - Sources: <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/understanding-fiscal-date-pattern-setup.html>;
    <https://docs.oracle.com/en/applications/jd-edwards/financials/9.2/eoaff/setting-up-a-company.html>
  - F0008 is keyed by the pattern (`DTPN`) and the day its fiscal year begins (`DFYJ`); `D01J` to `D12J` (to
    `D14J`) are the last days of its periods: <https://erpref.com/920/Table/Detail/F0008>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15108/a_table_mappings.htm>
  - AP Coder: the open period is typed as dates in Settings (`JdeSettings.open_from`, `open_to`, D-182; per company,
    D-301), so any pattern works. F0008 is read on the JD Edwards files page's card 12, as a sheet of the one workbook
    and by `jde import` (`coding/companies.py` `fiscal_table`, D-375); with the companies' pattern and A/P current
    period loaded (J-62), each company's open period is offered there, the first to the last day of that period,
    and set only when a person clicks it; a pattern left blank is read as R.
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
    public pages; a file without those columns gives no open period, never a guess): `open_periods`, D-375.
