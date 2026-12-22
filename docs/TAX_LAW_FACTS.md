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
    `erp/jde_tax_areas.py` `ORDER`, on every run (B-3167). Which province charges which tax is read from the same
    table: whether JD Edwards posts a recovered tax itself (no GL account asked) is judged on the tax explanation
    codes of the provinces that charge it, the QST on Quebec's alone (`ops/doctor.py` `taxes_jde_posts`).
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
  MRDT, from 1 February 2023 to 31 January 2030. The PST and MRDT are left out of the GST's base, unless together
  they exceed 12%: in the City of Vancouver while the Major Events MRDT is in force (8% + 3% + 2.5% = 13.5%), the
  PST, the MRDT and the Major Events MRDT are subject to GST, which is charged on the price and those taxes
  (ETA s.154(2); the Taxes, Duties and Fees (GST/HST) Regulations, SOR/91-34, leave a provincial tax out of the
  GST's base only within that rate).
  - Sources: <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/publications/accommodation> (checked December
    2026: "The combined provincial tax on accommodation purchased in the City of Vancouver during the additional
    Major Events MRDT period exceeds 12%, so the PST, MRDT and the additional Major Events MRDT on that accommodation
    are subject to GST", with worked examples); <https://laws-lois.justice.gc.ca/eng/regulations/SOR-91-34/>
  - AP Coder: `coding/tax.py` `LAWFUL_OTHER_RATES` takes BC's 8% PST on accommodation (and 10% on liquor) without
    `TAX_RATE_NONSTANDARD`; the 8% only on a bill that is a stay (`ON_A_STAY`, `_lawful_other_rate`: its supplier or a
    line says so, or an MRDT line is beside it), on anything else it is said as a rate a point over BC's 7%. The MRDT,
    read as an OTHER tax line (the chat model is told to name it BC), is kept in the expense as any tax not recoverable,
    and is not said to be a foreign tax: on a supply in BC, a line named BC at 3% or less (5.5% while the Major Events
    MRDT is in force, on any BC supply: the city is not told apart), or one from a supplier in Canada at 3% or less
    beside the PST (`_bc_mrdt`, `MRDT_MOST`, `MAJOR_EVENTS`, B-3150, B-3176); a line named BC at a higher rate is said
    as a foreign tax. A GST on a BC bill's room and its PST at accommodation's 8% and MRDTs, when their rates add up to
    more than 12% on a bill dated while the Major Events MRDT is in force, is no wrong GST (`gst_on_bc_stay_taxes`,
    `GST_ON_BC_TAXES_OVER`, `tax_line_ways`; a PST at another rate, liquor's 10%, is not in the GST's base: B-3206), and
    the JD Edwards voucher sends the room and those taxes as the GST's taxable amount when the GST charged is their 5%
    (`stay_tax_bases`, with the lodging taxes of T-28 and T-29; `erp/jde_voucher.py` `_tax_amounts`), so the tax
    area's rate gives the GST charged. A GST on the room alone on such a bill is not said to be short (the city is not
    told apart). The review screen's Tax check takes the same rates and taxes as right (`web/invoice_totals.py`
    `tax_check`: `lawful_other_rate`, `stay_tax_name`, B-3242). On a bill with more than the stay (a meal), the
    stay's own taxes are on its lines and the GST on them too, the rest of the GST shared by the other lines' amounts
    (`stay_parts`, `tax_shares`, B-3245): the meals half, the GL lines and the pay items follow. A tax on the stay
    that no table names (an OTHER line) is taken the same way when the GST's printed taxable amount is its lines'
    and those taxes' to the cent, each on the lines its own taxable amount makes (`_unnamed_in_base`, B-3299), and
    that tax itself is on those lines too (`_unnamed_lines`, B-3311). A JD Edwards voucher of a BC stay at 8% on
    BC's GST and 7% area is held to key by hand (B-3302); its words name the area to key it on when JD Edwards' tax
    areas as loaded have exactly one of the GST and 8% in force that day whose description names BC or a stay
    (`erp/jde_voucher.py` `_area_of_rates`, B-3371). The fill never takes such an area for BC's own row (its rates add
    up to 13%, not BC's 12%).
- **T-26** · confirmed (Ontario and Quebec via search) · Some provinces charge a retail sales tax on insurance
  premiums, a provincial tax apart from the GST/HST (insurance is exempt from it) with no input tax credit, kept in
  the expense. Ontario charges 8% RST on premiums under taxable insurance contracts and on group insurance and benefit
  plans, the one RST left when the HST replaced it on 1 July 2010 (automobile and individual life insurance are not
  taxable). Newfoundland and Labrador charges 15% on premiums for risks in the province, brought back on 1 July 2016
  (automobile, personal property, life, accident and sickness insurance are exempt); it collects no HST on top.
  Manitoba and Saskatchewan charge their PST on some premiums at the general rate. Quebec's tax on insurance premiums
  is 9% (automobile insurance's 5% rate rose to 9% on 1 January 2015), and 9.975%, the QST's rate, on premiums paid
  after 31 December 2026 (Bill 99, 2025, chapter 27, assented to 28 October 2025); it is due when the premium is paid,
  so a premium billed in 2026 and paid in 2027 carries 9.975%. It is a tax apart from the QST (insurance is exempt
  from the QST) with no input tax refund. When Quebec's 9% was first in force was not found.
  - Sources: <https://www.ontario.ca/document/retail-sales-tax/insurance-and-benefits-plans> (via search);
    <https://www.gov.nl.ca/fin/faq/faq-retail-sales-tax-on-inspremiums> (checked December 2026: "A tax rate of 15% will
    be applied to the taxable premiums"); NL's 2016 budget, the 15% on property and casualty policies issued or
    renewed from 1 July 2016 (via search);
    <https://www.revenuquebec.ca/en/businesses/consumption-taxes/tax-on-insurance-premiums/> and Revenu Québec's
    notice of 9 April 2026, "Harmonization of the insurance premiums tax rate with the QST rate"
    (<https://www.revenuquebec.ca/en/press-room/tax-news/details/2026-04-09/harmonization-of-the-insurance-premiums-tax-rate-with-the-qst-rate/>;
    both refuse automated readers, read via search, December 2026); Lockton's alert of 1 September 2026, "Québec
    Increases Tax on Insurance Premiums" (9.0% to 9.975% on premiums paid on or after 1 January 2027, Bill 99);
    Beneva's tax-rate page (a payment received after 1 January 2027 is taxed at 9.975% even if invoiced in 2026); the
    2015 automobile rate: Quebec's Minister of Finance, 2 December 2014 (via search).
  - AP Coder: `data/insurance_premium_taxes.csv` holds Ontario's, Newfoundland and Labrador's and Quebec's rates with
    their dates (Quebec's from 2015, when every premium was at 9%). A PST line at that rate on lines that carry no GST
    or HST is told by that shape (`coding/tax.py` `_premium_shape`, B-3239): no tax not levied and no tax beside the
    HST's regime. On a bill for insurance (its supplier's name says insurer: insurance, insurer, underwriter; or each
    of those lines says insurance, premium, an insurance policy's words (its number, fee, term or renewal, a kind of
    policy, a policyholder: "policy" alone is not, B-3265), or what it covers: general liability, group benefits, a
    surety bond, errors and omissions) nothing is said (`premium_tax_rate`, `_a_premium`, `_premium_tax`, B-3200, B-3207);
    on any other a warning names the tax and asks a person to confirm it (TAX_PREMIUM_TO_CONFIRM). "Assurance" or
    "insured" in an English name alone is no insurer (a quality assurance lab, a mover); in French "assurance" is
    insurance, but not "assurance qualité" (Quebec's tax below takes it, in its rewrite and its check alike:
    `_QC_INSURER`). The review screen's Tax check shows that rate as the official one on a
    bill for insurance (`web/invoice_totals.py` `tax_check`), and on any other bill of that shape the rate to
    confirm, with no mark (`premium_shape_rate`, B-3253). The same rate on lines with the HST is said as before. On such
    a bill a QST line at Quebec's rate (on the invoice date, or of a change within 90 days after it, AP Coder's reach
    for a premium paid later) is Quebec's tax on premiums: made a PST line of Quebec, kept in the expense, never
    claimed as an input tax refund, its lines exempt from the QST, and said (QC_PREMIUM_TAX, B-3217; `tax.quebec_premium_tax`,
    run by `ai/pipeline.py` `finalise_coding`).
- **T-28** · confirmed · The City of Toronto's Municipal Accommodation Tax (MAT) on a transient stay is subject to
  the HST: the HST is charged on the room and the MAT (the city's own example: 100.00, MAT 6.00, HST 13.78, 13% of
  106.00). Its rate: 6% from 1 May 2023 (By-law 168-2023, up from 4%), 8.5% from 1 June 2025 to 31 July 2026, 6% on
  stays from 1 August 2026. (ETA s.154(2) and the Taxes, Duties and Fees (GST/HST) Regulations leave out of the
  consideration only the provincial taxes they name; the city's word is the source here.) Other Ontario
  municipalities set MATs of their own (by-law, Municipal Act, 2001, s.400.1); their rates were not checked.
  - Sources: <https://www.toronto.ca/services-payments/property-taxes-utilities/municipal-accommodation-tax/hotel-providers/>
    (checked December 2026: "The MAT is subject to HST", the sample calculation, and "Effective August 1, 2026, the
    temporary rate increase to 8.5 per cent ... ended"); the city's rates page (the 8.5% from 1 June 2025 to 31 July
    2026, via search); By-law 168-2023, <https://www.toronto.ca/legdocs/bylaws/2023/law0168.pdf> (6% from 1 May 2023,
    via search); <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-154.html>
  - AP Coder: `data/lodging_taxes.csv` holds Toronto's rates with their dates. On a supply in Ontario, on a bill that is
    a stay (its supplier or a line says so, in English or French, or the tax's own taxable amount is one set of some of
    the bill's lines: B-3331), an OTHER tax line at a rate in force on the invoice date (or up to 30 days before: a
    folio is dated when the stay ends) is that tax (`coding/tax.py` `lodging_tax`): no non-Canadian tax, kept in the
    expense; the HST charged on the room and it is no wrong HST (`stay_taxes_in_base`, `tax_line_ways`,
    `_lines_carry_each_tax`), and the JD Edwards voucher sends the room and the MAT as the HST's taxable amount
    (`stay_tax_bases`; `erp/jde_voucher.py` `_stay_tax_bases`). Not yet: another city's MAT (its rate unchecked) is said
    as a non-Canadian tax, as before; a row added to the table makes it known (Halifax's levy: T-32; Ottawa's: T-33).
- **T-29** · confirmed (via search) · Quebec's tax on lodging is 3.5% of the price of each night in the tourism
  regions that levy it (every region but Nunavik), standardised at 3.5% from 2016-2017 (Eeyou Istchee the last, from
  1 January 2017). An operator registered for the GST and the QST calculates both on the total of the price of the
  night, the tax on lodging and any goods or services supplied with it.
  - Sources: Revenu Québec, "Billing the 3.5% Tax on Lodging",
    <https://www.revenuquebec.ca/en/businesses/consumption-taxes/tax-on-lodging/calculating-and-collecting/billing-the-3-5-tax-on-lodging/>
    ("you must calculate these taxes on the total including the price of the overnight stay, the tax on lodging and
    the price of any property or services supplied along with the sleeping accommodation", with a worked example;
    refuses automated readers, read via search, December 2026); Quebec's Ministère des Finances information bulletins
    2016-8 and 2016-10 (the 3.5% rate and Eeyou Istchee from 1 January 2017, via search).
  - AP Coder: `data/lodging_taxes.csv`, from 1 January 2017; as T-28 (a folio in French, "Chambre", "nuitées", "3
    nuits", "séjour", is a stay: B-3331), with the GST and the QST charged on the room and the tax on lodging
    (`coding/tax.py` `lodging_tax`, `stay_taxes_in_base`, `stay_tax_bases`). Not yet: the flat 3.50 a unit billed when a
    room is supplied free is not told from a rate.
- **T-31** · confirmed for the rate; unverifiable for the GST · Alberta's tourism levy is 4% of the purchase price
  of accommodation booked before 1 April 2026 and 6% of that booked after 31 March 2026 (a stay contracted at a set
  price on or before 23 March 2026 stays at 4%): its rate follows the booking date, not the stay's or the bill's.
  Whether the GST is charged on the levy is not said there; Alberta's circulars (TL-1R7, TL-2R13, April 2026) could
  not be opened (open.alberta.ca refused automated readers), and the hotel association's sample folio, which charges
  none, is not a primary source.
  - Source: <https://www.alberta.ca/tourism-levy> (checked December 2026)
  - AP Coder: not in `data/lodging_taxes.csv` (its rows are a province's rate by the bill's dates, and whether the
    GST is on it is unconfirmed): an Alberta levy is said as a non-Canadian tax, as before, but goes on the lines its
    own taxable amount makes (`coding/tax.py` `_unnamed_lines`, B-3333), as any OTHER tax no table names does.
- **T-32** · confirmed · Halifax Regional Municipality's marketing levy is 3% of the purchase price of accommodation
  for a stay of up to 30 consecutive days (a room at 20.00 a day or less, and a student in a post-secondary
  institution's residence, exempt), from 1 October 2023 (By-law M-400, which repealed By-law H-400's 2%). Its
  purchase price does not include the GST/HST, and the HST is charged on the room and the levy (the municipality's
  own example: 200.00, levy 6.00, HST 15% 30.90, 15% of 206.00).
  - Sources: By-law M-400, Respecting Marketing Levy, as amended by M-401 and M-402 (s.2(e), s.3(1), s.4, s.19(1)),
    <https://www.halifax.ca/sites/default/files/documents/city-hall/legislation-by-laws/by-lawm-400.pdf>; the
    municipality's Marketing Levy page, <https://www.halifax.ca/business/doing-business-halifax/marketing-levy> (the
    rate, its start and the example; both read December 2026)
  - AP Coder: `data/lodging_taxes.csv`, from 1 October 2023, in the HST's base, as T-28 (`coding/tax.py`
    `lodging_tax`, `stay_taxes_in_base`, `stay_tax_bases`; B-3365). Not yet: H-400's 2% before it (its start not
    read), said as a non-Canadian tax, as before.
- **T-33** · confirmed for the rate; unverifiable for the HST · The City of Ottawa's municipal accommodation tax on a
  stay under 30 days is 4% from 1 January 2018 and 6% from 1 January 2026 (By-law 2026-08, amending By-law 2022-56,
  from 5%), on the room cost alone. When the 5% began is not on the city's pages read (a news report and a search
  of an older consolidation say 1 January 2024, By-law 2024-01), and neither page says whether the HST is charged on
  the tax; CRA's GST/HST Memorandum 3.5 puts in the consideration a levy "imposed under an Act of the legislature of
  a province" payable by the recipient unless it is prescribed, and does not speak of municipal taxes.
  - Sources: <https://ottawa.ca/en/living-ottawa/laws-licences-and-permits/laws/laws-z/municipal-accommodation-tax-law-no-2022-56>
    (6% from 1 January 2026); <https://ottawa.ca/en/city-hall/taxes/hotel-and-short-term-accommodation-tax> (4% from
    1 January 2018; the room cost alone); <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/3-5/application-gst-hst-other-taxes-duties-fees.html>
    (paragraphs 11, 16, 19 and 20; all read December 2026)
  - AP Coder: not in `data/lodging_taxes.csv` (whether the HST is on it is unconfirmed, and the 5%'s dates are not
    read): an Ottawa MAT is said as a non-Canadian tax, as before (B-3365).

## Input tax credits and refunds

- **T-05** · confirmed · The ITC on meals and entertainment is limited to 50% (ETA s.236): claimed in full and half
  paid back after the year, or half claimed each time. The full ITC is kept for amounts billed to a client and shown
  to it in writing, taxable benefits, up to six events a year open to all the staff of a place, fund-raisers, food
  sold in the ordinary course, and meals at a remote location or special work site. Québec limits ITRs the same way
  (QST Act s.457.1).
  - Sources: <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-236-20100101.html>;
    <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/8-2/general-restrictions-limitations.html>;
    <https://www.publicationsduquebec.gouv.qc.ca/fileadmin/produits_en_ligne/Fiscalite/pdf/T0_1A457_1T1R1BULB.pdf>
  - AP Coder: halves the tax of each line coded to a meals account (`coding/tax.py` `meals_parts`, `half_down`; D-90),
    the ITC report too (`coding/taxreturn.py`); which accounts are meals accounts is each company's (GL accounts & tax).
    A JD Edwards voucher all of meals on a meals tax area (`erp/jde_voucher.py` `_meals_area`, D-372) sends the share JD
    Edwards keeps (VLNRTA) as JD Edwards works it out, 50% of the pay item's whole tax rounded once (J-04, B-3172), a
    taxed service charge's included: with several meals lines a cent or two more is claimed in JD Edwards than the
    lines' halves added, never more than half the tax, and the ITC report claims what the voucher recovers
    (`coding/taxreturn.py` `_as_kept`, B-3244; sent in the batch files with a pay item a line, what those pay items have
    JD Edwards recover: B-3335). Not yet: the review screen's note (`coding/tax.py` `MEALS_NOTE`) does not name meals at
    a remote or special work site, whose tax is all claimable.
- **T-06** · contradicted in part · A voluntary tip is not paid for the supply and carries no GST/HST or QST. A
  gratuity the bill imposes or suggests (a service charge, a set percent for a large party) is part of the price and
  is taxable.
  - Sources: <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/notice340/questions-answers-about-gst-hst-tax-break-for-all-canadians.html>;
    <https://www.revenuquebec.ca/en/businesses/consumption-taxes/gsthst-and-qst/special-cases-gsthst-and-qst/food-services-sector-applying-the-gst-and-qst/tips-and-service-charges/>
    (via search)
  - AP Coder: a tip is told by the invoice it is on (`coding/tax.py` `tip_lines`, D-310) and takes none of the tax
    (`tax_shares`; `coding/taxmath.py`), nor is the QST self-assessed on it (T-30). Not yet: a gratuity the bill taxes (the tax printed is the rate on the lines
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

- **T-27** · confirmed · A supplier's credit note adjusts the tax of the original supply: where its consideration is
  reduced, what is refunded or credited is the portion of the tax that was calculated on the reduction (ETA
  s.232(2)), so at the rate the supply was taxed, whatever the credit's own date; where more tax was charged than was
  collectible, the excess is refunded or credited (s.232(1)), whatever rate that makes. The credit note is for the
  amount of the adjustment, refund or credit (s.232(3)).
  - Source: <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-232.html>
  - AP Coder: a JD Edwards credit's tax is not checked against its tax area's rate on its own date
    (`erp/jde_voucher.py` `_check_area_rate`, D-371): its rate is the original supply's, or none of an area's.
- **T-36** · confirmed (the QST number's shape via search) · A GST/HST registration number is a CRA program account:
  the business's nine-digit business number (one a business), the program identifier RT, and a four-digit reference
  number that tells apart the accounts of one type, so one business can hold RT0001, RT0002 and more (a branch or a
  division may also file its own returns, ETA s.239). Quebec's QST number is another number, issued by Revenu
  Québec: ten digits, TQ and four digits under the general system.
  - Sources: <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/business-registration/business-number-program-account/need-program-accounts.html>;
    <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-239.html>;
    <https://www.revenuquebec.ca/en/online-services/tools/application-programming-interface-api-used-to-validate-a-qst-registration-number/>
    (via search)
  - AP Coder: the same nine digits with other digits after RT are one business (`core/keys.py` `other_tax_account`,
    D-219): a warning, not a changed number (VENDOR_TAX_ACCOUNT_DIFFERS). No supplier in the list having the number
    printed, the one supplier in use with another account of its business gets the invoice, "likely"
    (`Store.suppliers_of_tax_number`). A QST number is never compared with a GST/HST number (`coding/vendors.py`
    `same_qst_number`).
- **T-35** · confirmed · From $100, an invoice backs an input tax credit with the name of the supplier *or the name
  under which it does business* and its registration number (Input Tax Credit Information Regulations s.3(b)(i)):
  a supplier may lawfully print its trade name, not the legal name a supplier list keeps.
  - Source: <https://laws-lois.justice.gc.ca/eng/regulations/SOR-91-45/section-3.html>
  - AP Coder: the GST/HST number printed names the supplier whose name is not printed (`capture/workflow.py`
    `apply_supplier_by_number`, B-2643); a trade name AP corrects to the supplier whose number the invoice prints is
    remembered, "likely" only (`Store.remember_vendor_alias`, D-409).
- **T-37** · confirmed · The input tax credit is the tax on the supply that became payable or was paid (Excise Tax Act
  s.169(1), A of the formula), and from $100 the invoice backing it shows the amount of tax paid or payable (Input Tax
  Credit Information Regulations s.3(b)(iii)(A)): the tax the supplier prints is the record, not the lines' rate times
  their base, which can differ by the supplier's rounding.
  - Sources: <https://laws-lois.justice.gc.ca/eng/acts/E-15/section-169.html>;
    <https://laws-lois.justice.gc.ca/eng/regulations/SOR-91-45/section-3.html>
  - AP Coder: the printed tax lines (`tax_lines`) are kept and keyed as printed; the lines' tax codes say which lines
    a tax is on and the Tax check compares them (D-64, B-700). With a chart of accounts the printed tax is corrected
    in one place, under the lines, the tax total following one tax line as it is typed (D-418).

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
  - AP Coder: self-assesses PST and QST only (`coding/taxreturn.py` `self_assessment_facts`), and only in a province
    that levies it on the day (`self_assessed_rates`, T-02): the Self-assessment report and the keying sheet's note
    of a PST to self-assess under code B ask it alike, so an HST province, Alberta or a territory gets neither.
- **T-30** · confirmed for the QST, BC and Manitoba; unverifiable for Saskatchewan · A gratuity is not taxed by the
  provincial sales taxes where it is not part of the price: BC charges no PST on mandatory gratuities, "because they
  do not form part of the purchase price paid by the customer", even one worked out on a bill of taxable beverages
  only (a voluntary tip, paid apart from the price, is not part of it either); Manitoba's RST: "Gratuities that are
  shown separately on the bill, or paid separately by the customer, are not regarded to be part of the selling
  price of the meal and are not taxable" (Bulletin RST 029, revised July 2026; Bulletin 062 says the same of
  personal services). Quebec's QST: a voluntary tip is not taxable, a service charge the bill imposes is (T-06).
  Saskatchewan's own word on tips was not found (its publications site refuses automated readers).
  - Sources: <https://www2.gov.bc.ca/gov/content/taxes/sales-taxes/pst/publications/food-beverage-service-providers-retail-liquor-sellers>
    (checked December 2026, again for B-3334); BC Bulletin PST 119 (the same, via search);
    <https://www.gov.mb.ca/finance/taxation/pubs/bulletins/029.pdf> (checked December 2026, again for B-3334);
    <https://www.gov.mb.ca/finance/taxation/pubs/bulletins/062.pdf>; T-06's sources for the QST.
  - AP Coder: a tip (`coding/tax.py` `tip_lines`: a gratuity the bill does not tax) is left out of what the QST, BC's
    PST and Manitoba's RST are due on and not charged (`TIPS_UNTAXED`, `untaxed_tips`): no PROVINCIAL_TAX_NOT_CHARGED on
    it, no self-assess row on the Tax check (`coding/taxmath.py`), not in the Self-assessment report's base
    (`coding/taxreturn.py` `self_assessed_base`, `untaxed_tip_lines`), so a JD Edwards code B voucher's PST base and its
    taxable amount agree (B-3191) and its accrued PST is put on no tip (`erp/jde_voucher.py` `_spread_accrued`). In
    Quebec a gratuity whose words say the bill imposed it (mandatory, automatic, party of 12, obligatoire) stays in the
    QST's base and is said as not charged (`IMPOSED_TIPS_TAXED`, B-3252); in BC and Manitoba a gratuity the bill taxes
    with the GST owes no PST either when it says tip or gratuity and is a whole 10 to 25% of the rest of its bill
    (`imposed_gratuities`: a taxed line that only says thank you stays in the base, B-3336), on the checks, the
    report and a code B voucher (`untaxed_tips`, `erp/jde_voucher.py` `pst_owed`, B-3334). The report, the voucher and
    the keying sheet judge a tip where it is supplied as the Tax check did when the invoice was coded: its ship-to,
    else the place of supply stored with the invoice (D-61), else the vendor's province (B-3805, D-438). Not yet:
    Saskatchewan's tips are still counted, as before; an imposed gratuity in Quebec whose words don't say so is taken
    as a tip; with a ship-to outside Canada printed, the Tax check and the report name our province, but the report
    still judges the tip in the vendor's, the voucher's province.
- **T-34** · confirmed · A supply bears no GST/HST when it is exempt (GST/HST does not apply: e.g. most services of
  financial institutions, music lessons, legal aid), zero-rated (taxable at 0%: e.g. basic groceries, prescription
  drugs), or made by a small supplier, one whose taxable supplies stay within $30,000 over four consecutive calendar
  quarters, which need not register and, not registered, charges none. JD Edwards' tax explanation code E (no tax
  worked out, JDE_E1_FACTS.md J-07) is none of these: it is a default the company gives a supplier (J-74), so that a
  supplier on E charges no tax is company practice, not law. A provincial sales tax is a law of its own: not charged,
  it is still self-assessed (T-09, T-10, T-12).
  - Sources: <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/gst-hst-businesses/charge-collect-type-supply.html>;
    <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/gst-hst-businesses/when-register-charge>
  - AP Coder: an invoice charging none is NO_TAX_CHARGED, a warning to confirm which it is (`coding/tax.py`
    `_nothing_charged`); with GL accounts & tax's switch on (off by default, D-407), from a supplier on a code
    beginning with E and where no PST or QST is due, it is information, and its lines are marked Exempt as it is read
    (`ai/pipeline.py` `_exempt_by_supplier`, D-410); in BC, Saskatchewan, Manitoba and Quebec nothing changes, and
    a line marked so as it was read goes back to "No tax charged" at the next check once the invoice is supplied
    there (`_exempt_marks_that_stand`, B-3670). A tax legend or cell that marks a line exempt from one tax only
    ("E = PST exempt") makes it exempt from that tax alone, the others it carries worked out from its amounts
    (`coding/line_tax.py` `_exempt_from`, B-3838); the PST of a vendor that does not collect it is still due on it
    (B-715), a person looks, and one that carries no tax is Exempt (B-3852), to check where the invoice adds up only
    by this closer reading (B-3890).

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
  The HST on a supply in Ontario at the GST's rate is T-25, held to key by hand.
- **T-25** · confirmed · In Ontario, Nova Scotia, New Brunswick, Newfoundland and Labrador and Prince Edward Island,
  the provincial part of the HST on qualifying printed books (and in Ontario on qualifying newspapers) is rebated at
  the point of sale: the supplier pays or credits it, so it collects only the 5% federal part of the HST. Any buyer,
  a business too, at any point in the distribution chain; one not credited at the till claims it from the CRA (Form
  GST189). So a tax at the GST's rate on a supply in an HST province can be lawful, the federal part alone.
  - Sources: <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/gi-065/point-sale-rebate-on-books.html>
    (GI-065, August 2014); <https://www.canada.ca/en/revenue-agency/services/forms-publications/publications/gi-060/harmonized-sales-tax-ontario-point-sale-rebate-on-newspapers.html>
    (GI-060, February 2010)
  - AP Coder: a JD Edwards voucher whose tax is the GST's rate in an HST province, however its line is called, is
    the GST alone: on the GST-only tax area when Settings has one, else held to key by hand (`TAX_RATE_BY_HAND`),
    its words naming the rebate and the ship-to (`erp/jde_voucher.py` `_check_area_rate`, B-3196). On meals it stays
    on the GST-only tax area, half its tax kept in the expense there (T-05), never the province's meals tax area at
    the HST's rate (`_meals_area`, B-3243). Beside goods at the
    province's HST on one invoice it is two pay items, held to key by hand, said as one province's HST with and
    without the rebate, the 5% pay item on the GST-only tax area (`_two_tax_areas`, B-3218). Not yet: the tax
    check does not tell which goods qualify, so it is said the same for a wrong tax charged.
- **T-38** · confirmed · A taxable supply bears one federal rate, by its place of supply (T-14): the GST at 5% where
  it is made in a non-participating province (Alberta, BC, Saskatchewan, Manitoba, Quebec, the territories), the HST
  at the province's rate (its federal part included) where it is made in a participating one (Ontario 13%, Nova
  Scotia 14%, New Brunswick, Newfoundland and Labrador and Prince Edward Island 15%); never both on one supply. The
  CRA's own rate table has one "GST/HST" rate per province: "GST/HST" (in French "TPS/TVH") names that one tax,
  whichever applies where the supply is made.
  - Sources: <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/gst-hst-businesses/charge-collect-place-supply.html>;
    <https://www.canada.ca/en/revenue-agency/services/tax/businesses/topics/gst-hst-businesses/charge-collect-which-rate/calculator.html>
  - AP Coder: a tax legend or a line's tax cell that says "GST/HST" or "TPS/TVH" codes the line with the one of the
    two the invoice charges; an invoice that charges both (lines for two provinces) leaves the line to its amounts,
    and one that charges neither marks it with an HST not charged, which the checks say (`coding/line_tax.py`
    `_federal`, B-3877).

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
    the GST/HST (or QST) gets `INTERCOMPANY_TAX_NOT_PAYABLE` (`coding/tax.py`), whose help says to ask the supplier
    for an invoice without the tax the election covers (D-384; the drafted email that asked for it is gone, D-417).
    Any other invoice from a company of the group is checked as any supplier's. The suppliers JD Edwards' supplier master marks as companies of the group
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
