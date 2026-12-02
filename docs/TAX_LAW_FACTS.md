# Canadian tax rules AP Coder relies on

The federal and provincial sales tax law behind AP Coder's tax checks, each rule with its public source and where the
code uses it. Before building on a tax rule, look it up here; one not here is checked against the CRA, Revenu Québec
or the province's act and bulletins first and added here, with that source, in the same change
(`.claude/agents/developer.md`, *Facts first*). What the checks do, for the people who read them:
[SALES_TAX.md](SALES_TAX.md). How JD Edwards posts the taxes: [JDE_E1_FACTS.md](JDE_E1_FACTS.md).

Each rule has an id (T-nn) that code, tests and log entries can cite, and a verdict:

- **confirmed**: a primary public source (the act, the regulations, the CRA's, Revenu Québec's or the province's own
  publications) says so.
- **contradicted**: a belief the sources show wrong, in whole or in part; the rule given is the true one.
- **company practice**: each company's own set-up or choice, not law. AP Coder takes it from a setting or a loaded
  table, never from code.
- **unverifiable**: no public source either way, or the primary source could not be read. Each says what is unknown
  and how AP Coder keeps a wrong guess harmless.

"AP Coder" says where the code uses the rule; "Not yet" says plainly what is not built. Paths are under `ap_coder/`.
Some sites refuse automated reading (revenuquebec.ca, ontario.ca/laws, publications.saskatchewan.ca): a rule that
rests on a search engine's extract of such a page says "(via search)". Checked December 2026. AP Coder is not tax
advice: a company's tax team has the last word.

## Rates

- **T-01** · confirmed · Nova Scotia's HST went from 15% to 14% (5% federal, 9% provincial) on 1 April 2025
  (SOR/2025-77). 15% applies where the consideration was paid or became due before 1 April 2025; 14% where it is paid
  or becomes due on or after it.
  - Sources: <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/notice342/nova-scotia-hst-rate-decrease-questions-answers-general-transitional-rules-personal-property-services.html>;
    <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/gst-hst-businesses/charge-collect-which-rate/calculator.html>;
    <https://news.novascotia.ca/en/2024/10/23/nova-scotias-hst-drop-2025>
  - AP Coder: the rate is looked up by the invoice date (`data/canada_tax_rates.csv`; `core/tax_setup.py`
    `TaxRateTable`, `rate_for`; `coding/tax.py` `_tax_line_rate`). A deposit paid before April 1 on a later invoice
    stays at 15% and gets a `TAX_RATE_NONSTANDARD` warning, which a person dismisses. The keying sheet says the
    Service/Tax date to key (the invoice date), as JD Edwards takes the tax area's rate on that date (J-63). A JD
    Edwards voucher dated after the change and charging 15% is held with words that say 15% was the rate until 31
    March 2025, to key by hand with the supply's Service/Tax date if the tax was due before (`erp/jde_voucher.py`
    `_check_area_rate`, check code JDE_TAX_RATE, D-371); a change more than a year from the invoice date is no
    transition (B-3139). On the review screen that hold is `TAX_RATE_BY_HAND`: the invoice is approved anyway with a
    reason (the deposit's date) and keyed by hand, so it is in the approved invoices' reports and the learning, never
    in a batch (B-3144).
- **T-02** · confirmed · The rates: GST 5% (AB, NT, NU, YT); BC 5% + 7% PST; MB 5% + 7% RST; SK 5% + 6% PST; QC 5%
  + 9.975% QST; HST 13% in ON, 14% in NS, 15% in NB, NL and PE. NB and NL went to 15% on 1 July 2016, PE on
  1 October 2016. No other general rate changed in 2024 to 2026. Saskatchewan's PST was 5%, the GST's rate, until
  22 March 2017 and is 6% from 23 March 2017.
  - Sources: <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/gst-hst-businesses/charge-collect-which-rate/calculator.html>;
    <https://www.canada.ca/content/canadasite/en/revenue-agency/services/forms-publications/publications/notice297/notice297-hst-rate-increases-new-brunswick-newfoundland-labrador-questions-answers-on-general-transitional-rules-personal-property-services>;
    Saskatchewan's 2017 budget: <https://www.saskatchewan.ca/~/media/news%20release%20backgrounders/2017/mar/fin%20-%20revenue%20tax%20backgrounder.pdf>
  - AP Coder: `data/canada_tax_rates.csv` holds them, with their dates. A company's own names for its tax areas (ZGST,
    ZONH) are company practice, read from its loaded F4008 with each row's dates, the row in force on a day compared
    with these rates (`erp/jde_settings.py` `tax_areas_compared`, D-342; JDE_E1_FACTS.md, J-01). A rate line two
    taxes of a province share on the day (Saskatchewan's 5% before 23 March 2017) is read as the GST, the first in
    `erp/jde_tax_areas.py` `ORDER`, on every run (B-3167).
- **T-03** · confirmed · From 14 December 2024 to 15 February 2025, restaurant and catered food and drinks (beer and
  wine within limits, no spirits) were zero-rated when paid for and provided in that window. Optional tips are not
  taxable; a mandatory one follows the supply.
  - Source: <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/notice340/questions-answers-about-gst-hst-tax-break-for-all-canadians.html>
  - AP Coder: not yet: a meals invoice of that window with no GST/HST gets `NO_TAX_CHARGED` (a warning) from
    `coding/tax.py` `_regime_of_the_place_of_supply`. It matters only for invoices of that period read again.
- **T-04** · confirmed · BC's 7% PST is unchanged in 2026. From 1 October 2026 residential landline, toll-free
  telephone and basic cable services are taxable. The extension of PST to accounting, architectural, engineering,
  geoscience, security and non-residential real estate services (some on 30% of the price) was paused on
  18 September 2026, with no new date.
  - Sources: <https://www2.gov.bc.ca/gov/content/taxes/tax-changes/whats-new/sales-taxes>;
    <https://news.gov.bc.ca/releases/2026PREM0034-001089>;
    <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/publications/notice-professional-services>
  - AP Coder: nothing to change now. If the extension resumes, a PST on part of a fee must come from data (the
    company's F4008 rows or a setting), never from code: `coding/tax.py` `_tax_line_rate` and `coding/line_tax.py`
    would call it a wrong rate.
- **T-21** · unverifiable · A company's tax area may hold a rate no statute gives. It is that company's set-up, and
  what it stands for is not public. The law's own figures are 50% of the tax on meals (T-05), BC's 7%, 8% and 10%
  (T-09, T-22), and for allowances the tax fractions (5/105 of a GST allowance; 9.975/109.975 for the QST).
  - Sources: <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/9-3/allowances.html>;
    <https://www.revenuquebec.ca/en/businesses/consumption-taxes/gsthst-and-qst/special-cases-gsthst-and-qst/expenses-incurred-by-employees-partners-and-volunteers/allowances/>
    (via search)
  - AP Coder: no such rate is in code. `TAX_RATE_NONSTANDARD` warns of any rate but the province's and
    `coding/tax.py` `LAWFUL_OTHER_RATES`, and always needs a person (`capture/supplier.py` `ALWAYS_A_PERSON`), so a
    company's own rate is never approved unseen. A share of an F4008 area's tax kept in the expense (its lines marked
    VAT Expense) is read apart and said, never added to the area's rate (D-343; JDE_E1_FACTS.md, J-04). Not yet: a
    rate the company's own F4008 area holds is not accepted as lawful.
- **T-22** · confirmed · BC charges 8% PST on short-term accommodation, and a Municipal and Regional District Tax of
  up to 3% in the places that take part ("The maximum MRDT rate is 3%"), a tax apart from PST: a line of its own on
  the bill, on a return of its own. The City of Vancouver adds a Major Events MRDT of 2.5% on top of the PST and the
  MRDT, from 1 February 2023 to 31 January 2030.
  - Source: <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/publications/accommodation> (checked December
    2026)
  - AP Coder: `coding/tax.py` `LAWFUL_OTHER_RATES` takes BC's 8% PST on accommodation (and 10% on liquor) without
    `TAX_RATE_NONSTANDARD`. The MRDT, read as an OTHER tax line (the chat model is told to name it BC), is kept in
    the expense as any tax not recoverable, and is not said to be a foreign tax: on a supply in BC, a line named BC
    at 3% or less (5.5% while the Major Events MRDT is in force, on any BC supply: the city is not told apart), or
    one from a supplier in Canada at 3% or less beside the PST (`_bc_mrdt`, `MRDT_MOST`, `MAJOR_EVENTS`, B-3150,
    B-3176); a line named BC at a higher rate is said as a foreign tax.

## Input tax credits and refunds

- **T-05** · confirmed · The ITC on meals and entertainment is limited to 50% (ETA s.236): claimed in full and half
  paid back after the year, or half claimed each time. The full ITC is kept for amounts billed to a client and shown
  to it in writing, taxable benefits, up to six events a year open to all the staff of a place, fund-raisers, food
  sold in the ordinary course, and meals at a remote location or special work site. Québec limits ITRs the same way
  (QST Act s.457.1).
  - Sources: <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-236-20100101.html>;
    <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/8-2/general-restrictions-limitations.html>;
    <https://www.publicationsduquebec.gouv.qc.ca/fileadmin/produits_en_ligne/Fiscalite/pdf/T0_1A457_1T1R1BULB.pdf>
  - AP Coder: halves the tax of each line coded to a meals account (`coding/tax.py` `meals_parts`, `half_down`;
    D-90), the ITC report too (`coding/taxreturn.py`); which accounts are meals accounts is each company's (GL accounts
    & tax). A JD Edwards voucher all of meals on a meals tax area (`erp/jde_voucher.py` `_meals_area`, D-372) sends the
    share JD Edwards keeps (VLNRTA) as JD Edwards works it out, 50% of the pay item's whole tax rounded once (J-04,
    B-3172), a taxed service charge's included: with several meals lines a cent or two more is claimed in JD Edwards
    than the lines' halves added, never more than half the tax. Not yet: the review screen's note (`coding/tax.py` `MEALS_NOTE`) does not name meals at a remote or
    special work site, whose tax is all claimable.
- **T-06** · contradicted in part · A voluntary tip is not paid for the supply and carries no GST/HST or QST. A
  gratuity the bill imposes or suggests (a service charge, a set percent for a large party) is part of the price and
  is taxable.
  - Sources: <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/notice340/questions-answers-about-gst-hst-tax-break-for-all-canadians.html>;
    <https://www.revenuquebec.ca/en/businesses/consumption-taxes/gsthst-and-qst/special-cases-gsthst-and-qst/food-services-sector-applying-the-gst-and-qst/tips-and-service-charges/>
    (via search)
  - AP Coder: a tip is told by the invoice it is on (`coding/tax.py` `tip_lines`, D-310) and takes none of the tax
    (`tax_shares`; `coding/taxmath.py`). Not yet: a gratuity the bill taxes (the tax printed is the rate on the lines
    with the gratuity, not without it) is still taken as an untaxed tip.
- **T-07** · confirmed (on a condition) · A QST registrant under the general system recovers the QST on what it buys
  for its commercial activities as input tax refunds; a supplier outside Québec registered under the specified
  (simplified) system gets none. The large businesses' ITR restrictions (road vehicles, their fuel, telephone,
  energy) ended on 1 January 2021. Whether a company recovers the QST is therefore company practice: its
  registration.
  - Sources: <https://www.revenuquebec.ca/en/businesses/consumption-taxes/gsthst-and-qst/itcs-and-itrs/> (via search);
    <https://www.revenuquebec.ca/en/businesses/consumption-taxes/gsthst-and-qst/special-cases-gsthst-and-qst/suppliers-outside-quebec/qst-registration-for-suppliers-outside-quebec/>
    (via search); <https://www.ey.com/en_ca/tax/tax-alerts/2021/tax-alert-2021-no-01>
  - AP Coder: a setting (GL accounts & tax → QST: recoverable by default, `core/tax_setup.py` `DEFAULT_TREATMENTS`;
    the department set-up keeps it in the expense, `erp/jde_prototype.py` `use_prototype`, D-210, unless a person saved
    the Tax setup on GL accounts & tax, whose QST treatment it keeps, D-373; `docs/PROTOTYPE.md` says a QST-registered
    company sets it recoverable and gives Quebec an area that holds the QST); ITRs are reported apart from ITCs
    (`coding/taxreturn.py` `GROUPS`). Not yet: one setting for every JD Edwards company.
- **T-08** · confirmed · PST has no input tax credit: a PST paid is a cost. The GST on a taxable supply is claimable
  whether or not PST applies (ETA s.169).
  - Sources: <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/publications/small-business-guide>;
    <https://laws-lois.justice.gc.ca/eng/acts/E-15/page-73.html>
  - AP Coder: PST is added to the expense lines by default (`core/tax_setup.py` `DEFAULT_TREATMENTS`).
- **T-24** · contradicted (minor) · The ITC documentary thresholds ($100 and $500, Input Tax Credit Information
  Regulations s.3, as amended by S.C. 2024, c.15, s.142, Bill C-59) are deemed in force on 20 April 2021, not
  21 April, and not by Budget 2021 itself.
  - Sources: <https://laws-lois.justice.gc.ca/eng/regulations/SOR-91-45/section-3.html>;
    <https://www.ey.com/en_ca/technical/tax/tax-alerts/2023/tax-alert-2023-no-52>
  - AP Coder: not yet: `coding/taxreturn.py` `DOCUMENT_THRESHOLD_FROM` is 2021-04-21, a day late. No effect today: an
    invoice of that week is past the four-year ITC window.

## Self-assessment

- **T-09** · confirmed · In BC, PST the supplier did not charge is self-assessed: on goods bought (PSTA s.37) and
  goods brought into BC (s.49), on the next PST return (boxes E and F). A real property contractor pays PST on the
  goods it installs, whatever the contract type (Bulletin PST 501; goods brought in: PST 310). BC's other lawful PST
  rates: 10% on liquor, 8% on accommodation (T-22).
  - Sources: <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/report-pay/pst-return-guide>;
    <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/charge-collect/pst-real-property-contractors/contractors-paying-pst>;
    <https://www2.gov.bc.ca/gov/content/taxes/tim/pst/parts/pt-2> (via search)
  - AP Coder: the Self-assessment report, line by line (`coding/taxreturn.py` `self_assessment`,
    `self_assessed_base`); a PST JD Edwards accrues itself (code B on an area that holds it, or code U on a PST use
    tax area, D-362) is marked so it is not booked twice (`JDE_ACCRUES`, B-716), its tax amount that same base at the
    same rate (`erp/jde_voucher.py` `_accrued`).
    Self-assessment does not depend on whether the GST was charged: which JD Edwards code carries it is a coding
    choice (JDE_E1_FACTS.md, J-33, J-35).
- **T-10** · confirmed (via search) · In Saskatchewan, PST not charged on what a business uses (equipment, services,
  supplies) is self-assessed on the regular return's "Net Tax on Consumption" line, at 6%.
  - Sources: <https://saskatchewan.ca/business/taxes-licensing-and-reporting/provincial-taxes-policies-and-bulletins/provincial-sales-tax/pay-pst-on-your-business-assets>;
    <https://publications.saskatchewan.ca/api/v1/products/7943/formats/11429/download>
  - AP Coder: as BC (`coding/tax.py` `SELF_ASSESS_LAW`, `coding/taxreturn.py` `self_assessed_base`).
- **T-11** · unverifiable (primary source unreachable) · Search extracts of Saskatchewan's PST-12 say services to
  real property are taxable on the whole contract price since 1 April 2017, and a contractor may buy the materials
  and subcontracted services of such a contract exempt under its PST vendor licence, not goods for its own use.
  - Sources: <https://publications.saskatchewan.ca/api/v1/products/7970/formats/11509/download>;
    <https://publications.saskatchewan.ca/api/v1/products/125014/formats/146070/download>
  - AP Coder: not built. The Self-assessment report would list a Saskatchewan subcontractor's invoice without PST as
    owing; it is a report a person books from, never posted by itself, so a wrong line is seen first. Confirm with
    PST-12 or the company's tax team before a setting is built.
- **T-12** · confirmed · Manitoba contractors pay RST on the materials and taxable services they install in real
  property, and self-remit it by the 20th of the next month when the vendor did not collect it. Mechanical and
  electrical systems stay goods: a supply-and-install contractor charges RST on the whole price, installation
  included. The rate is 7%.
  - Source: <https://www.gov.mb.ca/finance/taxation/pubs/bulletins/005.pdf>
  - AP Coder: calls Manitoba's PST RST (`coding/line_tax.py` `tax_name`) and self-assesses it as BC's
    (`coding/taxreturn.py` `self_assessed_base`). RST on such an invoice's installation labour is lawful.
- **T-13** · company practice · The law names no accounts. A tax not recovered is part of the cost of what was bought
  (IAS 16.16(a), IAS 2.11): the self-assessed PST is debited to the line's own cost and credited to a PST payable
  account that the return clears. Which payable account is each company's (in JD Edwards, its AAI PT set-up).
  - Sources: <https://www.ifrs.org/issued-standards/list-of-standards/ias-16-property-plant-and-equipment/>;
    <https://www.ifrs.org/content/dam/ifrs/meetings/2021/march/ifric/ap03-non-refundable-vat-on-lease-payments.pdf>
  - AP Coder: posts no self-assessment itself: `coding/tax.py` `build_gl_distribution` leaves it to the
    Self-assessment report, booked by journal entry, and a PST JD Edwards accrues is not booked again
    (`coding/taxreturn.py` `JDE_ACCRUES`); with JD Edwards' AAIs loaded, that note names AAI PT's object, where its
    post credits the use tax (J-33, J-46), a note only (D-385).
- **T-15** · confirmed · A registrant bringing goods or services into an HST province for use exclusively (90% or
  more) in its commercial activities does not self-assess the provincial part of the HST (ETA ss.220.05 to 220.08).
  - Sources: <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/notice266/draft-GST-HST-Technical-Information-Bulletin-Harmonized-Sales-Tax-Self-assessment-provincial-part-HST-respect-property-services-brought-into-participating-province.html>;
    <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/b-079/self-assessment-hst-on-supplies-brought-into-a-participating-province.html>
  - AP Coder: self-assesses PST and QST only (`coding/taxreturn.py` `self_assessment_facts`).

## Place of supply

- **T-14** · confirmed · Goods are supplied in the province they are delivered or made available in; services
  generally where the recipient's address is, as the supplier gets it in the normal course of business; services in
  relation to real property where the property is; freight at its destination. The QST follows the same idea. The
  rate is the place of supply's, and an HST charged where it is not payable cannot be claimed (ETA s.169).
  - Sources: <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/gst-hst-businesses/charge-collect-place-supply.html>;
    <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/3-3-3/place-supply-province-tangible-personal-property.html>;
    <https://www.revenuquebec.ca/en/businesses/consumption-taxes/gsthst-and-qst/basic-rules-for-applying-the-gsthst-and-qst/place-of-supply/>
    (via search)
  - AP Coder: `coding/tax.py` `supply_source` takes the ship-to printed, else the site cost center's province, else
    the company's, else the supplier's (D-61); `ITC_AT_RISK` says when a tax charged cannot be claimed. A JD Edwards
    voucher whose tax is another tax area's rate (an HST on a supply in Alberta) is held (check code JDE_TAX_RATE,
    D-371). Not yet: a general service (consulting, IT) billed to a head office but coded to a site in an HST province
    is checked by the site's province (`_hst_where_it_applies`), a warning a person may dismiss.

## Between companies, holdbacks and construction

- **T-16** · contradicted (as a default) · A supply between two companies carries no GST/HST only while they have an
  election under ETA s.156 in effect: closely related (90% or more of the voting shares) resident Canadian
  corporations or partnerships, registrants acquiring all or substantially all their property for commercial use,
  filed on form RC4616; never on real property sold. It covers GST/HST only: the QST has its own election
  (FP-4616-V), and PST none. Otherwise an intercompany supply is taxed as any other.
  - Sources: <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-156.html>;
    <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-128.html>;
    <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/14-5/election-nil-consideration.html>;
    <https://cpaquebec.ca/en/media-centre/news-and-publications/gst-qst-election-for-closely-related-persons>
  - AP Coder: the suppliers in an election with the company are lists on GL accounts & tax (ETA s.156's and the
    QST's, `Store.intercompany_elected`, D-354): one listed charging nothing gets no `NO_TAX_CHARGED`, one charging
    the GST/HST (or QST) gets `INTERCOMPANY_TAX_NOT_PAYABLE` (`coding/tax.py`), and the email to the supplier asks for
    an invoice without the tax the election covers (`coding/vendor_mail.py`, D-384). Any other invoice from a company of
    the group is checked as any supplier's. The suppliers JD Edwards' supplier master marks as companies of the group
    (`Store.intercompany`, D-353) are offered on that card to tick into a list, never put in one alone, since a
    company of the group may not have filed the election (`web/pages/accounts.py` `group_offered`, D-380).
- **T-17** · confirmed · Under a written construction contract (or an Act), the GST/HST on a holdback is payable on
  the earlier of the day it is paid and the day it becomes payable (ETA s.168(7)). Both billings are lawful: GST on
  the whole billing at once (the ITC claimable then), or GST on the billing less the holdback, the rest due on the
  release. A holdback no Act or written contract requires defers nothing. The QST has the same rule.
  - Sources: <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-168.html>;
    <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/19-1/real-property-gst-hst.html>
    (paragraphs 81 to 84)
  - AP Coder: accepts either base (`coding/tax.py` `_lines_carry_each_tax`; D-273, D-274); Settings → JD Edwards E1
    says which Voucher Match works out (`JdeSettings.retainage_tax`).
- **T-18** · contradicted (as a rule) · A holdback's release carries no tax only when the GST was billed on the whole
  draw. After a billing that took the holdback off before the GST, the release carries the deferred GST, payable and
  claimable then: coding that release exempt loses a lawful ITC.
  - Source: <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/19-1/real-property-gst-hst.html>
  - AP Coder: a holdback release is held for a person, never coded by rule (`erp/jde_retainage.py`).
- **T-19** · confirmed (the rules AP touches) · Prompt payment laws run from the owner's payment or the proper invoice
  given to the owner: Ontario (Construction Act Part I.1, since 1 October 2019: the owner pays within 28 days, a
  contractor its subcontractors within 7 days of being paid), Alberta (since 29 August 2022, the same 28 and 7
  days), federal construction work (since 9 December 2023), Saskatchewan (1 March 2022) and Manitoba (1 April 2025);
  others are passed but not in force.
  - Sources: <https://www.alberta.ca/prompt-payment-rules-for-construction-industry>;
    <https://laws-lois.justice.gc.ca/eng/acts/F-7.7/FullText.html>;
    <https://www.goodmans.ca/insights/article/Prompt_Payment_under_the_Construction_Act__The__Proper_Invoice__and_Strict_Payment_Deadlines>;
    <https://www.osler.com/en/insights/updates/canadian-prompt-payment-and-construction-law-reforms/>
  - AP Coder: these are not payment terms and are not built (AP sees neither the owner's payment nor its invoice);
    `coding/terms.py` keeps to the supplier's terms. AP Coder keeps when each invoice came in.
- **T-20** · confirmed · A business whose main income (over 50%) is construction reports its payments for
  construction services to each resident subcontractor paid over $500 in the year (not counting GST/HST) on T5018
  slips, due six months after the period; goods alone are not reported. In JD Edwards, R04614 selects the paid
  vouchers whose category code 07 is CT, Oracle's own value; a supplier's code 07 is the default when its vouchers
  are entered.
  - Sources: <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/payroll/completing-filing-information-returns/t5018-slip-statement-contract-payments.html>;
    <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/payroll/file-information-returns-slip-summaries/when-to-file.html>;
    <https://docs.oracle.com/cd/E16582_01/doc.91/e15084/wrkg_wth_t5018_forms_ca.htm>
  - AP Coder: no tax check. Its batch vouchers send no category code 07 (`erp/jde_zfiles.py` `HEADER_COLUMNS`);
    whether R04110ZA takes the supplier's for a batch voucher is unverified, and a question for the JDE team: if it
    does not, such vouchers would be left off the slips.

## AP Coder's own citations

- **T-23** · contradicted · BC's Bulletin PST 400 is *PST Refunds*. The self-assessment rules are PSTA s.37 and s.49,
  the PST return guide (boxes E and F), and Bulletins PST 310 (goods brought into BC) and PST 501 (contractors).
  - Sources: <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/exemptions/exemptions-documentation> (via
    search); <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/report-pay/pst-return-guide>
  - AP Coder: not yet: `coding/tax.py` `SELF_ASSESS_LAW` cites "Bulletin PST 400" in the messages people read.
