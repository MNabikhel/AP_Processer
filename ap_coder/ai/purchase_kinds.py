"""What kind of thing a line, an account's name or AP's remark is about: "Ground shipment waybill 77812" and "Courier -
Domestic" share no word, and are both courier and parcels.

``KINDS`` lists the kinds of purchase of a construction company and its offices, each with the words that say it, in
English and French, and ``kinds(words)`` gives the kinds a text's words (``line_match.keys``) say. It orders the
accounts offered to a person (``suggest.candidates``): a kind never codes a line with no one picking, nor holds one.

A row: ``the kind, as a person reads it | its words and phrases``, going on under it after two spaces. A phrase counts
when the text has every word of it, in any order; its words then say nothing by themselves ("fuel surcharge" is freight,
not fuel). A word may say several kinds. Left out: words that go with anything ("service", "fee", "monthly", "supply").
No company's own names or accounts.
"""

from __future__ import annotations

from collections.abc import Iterable

from .line_match import keys

KINDS = """
concrete | concrete, beton, cement, ciment, ready mix, readymix, grout, coulis, mortar, mortier, shotcrete, precast
rebar | rebar, reinforcing steel, armature, wire mesh, treillis
steel | steel, acier, beam, poutre, girder, metal deck, ironwork, joist, solive
lumber | lumber, plywood, bois, contreplaque, spruce, osb, timber, 2x4, 2x6, 2x10, framing, charpente
sand and gravel | gravel, gravier, aggregate, granulat, sand, sable, crushed stone, concasse, granular, backfill,
  remblai, topsoil
asphalt and paving | asphalt, asphalte, paving, pavage, bitumen, bitume
masonry | masonry, maconnerie, brick, brique
drywall | drywall, gypsum, gypse, joint compound, placoplatre
insulation | insulation, isolant, isolation, spray foam, rockwool, styrofoam, laine minerale
roofing and waterproofing | roofing, toiture, shingle, bardeau, waterproofing, impermeabilisation, geotextile
doors, windows and glass | door, porte, window, fenetre, glazing, vitrage, vitre, garage door
paint and sealants | paint, painting, peinture, primer, sealant, scellant, caulking, calfeutrage, adhesive, adhesif,
  epoxy
flooring | flooring, tile, tuile, ceramique, plancher, hardwood, vinyl plank, carpet tile
electrical work | electrical, electrique, electrician, electricien, wiring, conduit, breaker, disjoncteur,
  transformer, luminaire, light fixture, lighting, eclairage, ballast, receptacle
plumbing | plumbing, plomberie, plumber, plombier, pipe, tuyau, valve, faucet, robinet, water heater, chauffe eau,
  drain
heating and cooling | hvac, cvac, cvca, heating, chauffage, ventilation, furnace, fournaise, air conditioning,
  climatisation, rooftop, thermostat, boiler, chaudiere, chiller, ductwork, pleated filter, filter change, air filter,
  filtre air
fire protection | sprinkler, gicleur, fire alarm, alarme incendie, fire extinguisher, extincteur
hardware and small tools | bolt, boulon, screw, nail, clou, anchor, ancrage, fastener, hardware, quincaillerie, tool,
  outil, outillage, drill, perceuse, saw, scie, saw blade, grinder, meuleuse, wrench, hammer, marteau
welding | welding, weld, soudure, soudage, electrode, argon, acetylene, oxygene, oxygen, gas cylinder, bouteille gaz
equipment rental | equipment rental, equipment hire, location equipement, excavator, excavatrice, pelle hydraulique,
  backhoe, retrocaveuse, loader, chargeuse, skid steer, bulldozer, telehandler, forklift, chariot elevateur, boom
  lift, scissor lift, nacelle, generator, generatrice, compressor, compresseur, light tower, compactor, compacteur,
  tool rental, location outil, machinery, machinerie, heavy equipment
crane and hoisting | crane, grue, grutier, hoisting, rigging, levage, hoist
scaffolding and formwork | scaffold, scaffolding, echafaudage, shoring, etaiement, formwork, coffrage
site trailers, toilets and fencing | portable toilet, toilette chimique, toilette portative, site trailer, office
  trailer, roulotte, temporary fence, fencing, fence, cloture, hoarding, washroom trailer, temporary heat, chauffage
  temporaire, temporary power
waste and bins | waste, dechet, garbage, ordure, disposal, dumpster, landfill, tipping, debris, rebut, bin rental,
  location conteneur, conteneur, waste bin
shredding and recycling | shredding, shred, dechiquetage, recycling, recyclage, secure destruction, document
  destruction, destruction document, confidential paper, papier confidentiel, blue bin
demolition and abatement | demolition, abatement, asbestos, amiante, desamiantage
earthworks | excavation, earthwork, terrassement, grading, nivellement, trenching, piling, pieux, dewatering, fouille
snow and landscaping | landscaping, paysagement, paysager, lawn, gazon, snow, snow removal, neige, deneigement,
  deicing, salting, deglacage, sod
traffic control | traffic control, flagging, flagger, signaleur, signalisation routiere, barricade
equipment parts and repair | hydraulic, hydraulique, hose, boyau, bearing, roulement, gasket, undercarriage, cutting
  edge, grease, graisse, lubricant, lubrifiant, equipment part, equipment repair, reparation equipement, equipment
  maintenance, entretien equipement
subcontracts | subcontract, subcontractor, sous traitance, sous traitant, progress claim, progress billing, decompte
  progressif
holdback | holdback, retenue, retainage
labour | labourer, journalier, temporary labour, temp labour, day labour, general labour, main oeuvre, staffing,
  temporary staff, labour hire, personnel temporaire
engineering and design | engineering, ingenierie, engineer, ingenieur, geotechnical, geotechnique, architect,
  architecte, architectural, drafting, stamped drawing
land survey | land survey, surveyor, surveying, arpentage, arpenteur, topographic
testing and inspection | testing, laboratory, laboratoire, material testing, essai, compaction, core sample,
  inspection
permits | permit, permis, encroachment, development charge, building permit
freight and delivery | freight, fret, shipping, delivery, livraison, transport, trucking, camionnage, hauling,
  haulage, cartage, fuel surcharge, surcharge carburant, supplement carburant, delivery charge, handling, manutention,
  float move, expedition
courier and parcels | courier, waybill, messagerie, messenger, parcel, colis, connaissement, overnight letter, next
  day letter, overnight envelope, express letter, same day delivery
customs and duties | custom dutie, custom brokerage, custom broker, custom entry, custom clearance, custom courier,
  douane, import duty, dutie, dutie brokerage, courtage douane, cross border, international express, international
  courier, import dutie
postage | postage, postal, stamp, timbre, affranchissement, mailroom, frais poste, courrier, mail machine, meter
  refill, postage meter, bulk mail
fuel | fuel, gasoline, diesel, essence, carburant, unleaded, plomb, propane, fleet card, fuel card, carte essence, gas
  card, mazout
vehicle repair | tire, pneu, oil change, changement huile, vidange, brake, frein, vehicle maintenance, vehicle repair,
  entretien vehicule, reparation vehicule, truck repair, auto repair, windshield, pare brise, lube oil filter, wheel
  alignment
vehicle rental and local travel | car rental, vehicle rental, truck rental, location vehicule, location auto, location
  camion, taxi, mileage, kilometrage, kilometre, shuttle, navette, limousine, sedan, airport transfer, ground
  transport, compact vehicle, rideshare, toll road
parking | parking, stationnement, parkade, parking stall
air travel | airfare, flight, airline, avion, billet avion, economy fare, plane ticket, baggage, bagage, round trip,
  itinerary, aerien
hotels | hotel, lodging, accommodation, hebergement hotel, motel, room night, king room, queen room, guest room,
  nuitee, chambre, guest folio
meals | meal, repas, lunch, dinner, diner, dejeuner, souper, breakfast, restaurant, pizza, sandwich, dining, food,
  diem, tasting menu
catering | catering, traiteur, buffet, platter, pastry, hot lunch, lunch buffet, continental breakfast, coffee pastry
coffee and kitchen | coffee, cafe, espresso, kitchen, cuisine, bottled water, water cooler, eau embouteillee,
  refroidisseur eau, paper cup, dark roast, tea, sugar, dishwasher, creamer
stationery | stationery, papeterie, pen, stylo, pencil, crayon, file folder, chemise, binder, cartable, sticky note,
  envelope, enveloppe, stapler, agrafeuse, marker, office supply, fourniture bureau, desk supply, notepad
printer supplies | toner, cartridge, cartouche, ink, encre, copy paper, printer paper, multipurpose paper, papier
  copie, papier imprimante, printer, imprimante
furniture | furniture, meuble, mobilier, chair, chaise, standing desk, office desk, filing cabinet, file cabinet,
  lateral file, classeur, shelving, etagere, monitor arm, monitor mount, bookcase, fixture furniture, ameublement
safety and first aid | first aid, premier soin, safety, bandage, antiseptic, aed, defibrillator, defibrillateur,
  eyewash, glove, gant, hard hat, casque securite, harness, harnais, visibility vest, safety vest, ppe, respirator,
  safety glasse, lunette securite, steel toe, work boot, botte travail, fall protection, antichute, coverall
clothing | apparel, jacket, manteau, shirt, chemise travail, uniform, uniforme, vetement, embroidered, embroidery,
  broderie, toque, hoodie, workwear, clothing
copiers | copier, photocopier, photocopieur, copieur, multifunction, multifonction, overage, meter read, copy usage,
  copier usage, copie couleur
printing | printing, imprimerie, impression, business card, carte affaire, brochure, banner, banniere, flyer, poster,
  depliant, coil bound, blueprint, reprographic, printed, sided card
signs | sign, signage, suite plaque, door plaque, enseigne, wayfinding, lettering, lettrage, decal
newspapers and magazines | newspaper, magazine, journal, journaux, periodical, revue, news, digital edition, print
  access, news subscription, abonnement journal, abonnement revue
reference books | code book, handbook, manual, manuel, building code, code batiment, standard manual, reference
  material, textbook, hardcover, policy manual, practice manual
research databases | research database, database access, research platform, legal research, online research, online
  library, search credit, base donnee
storage | storage, entreposage, warehouse, entrepot, vault, retrieval, offsite storage, carton, file storage
scanning | scanning, numerisation, imaging, digitization, ocr, backfile, indexing, conversion batch
cell phones | cell, cell phone, cellphone, cellulaire, mobile phone, mobile plan, telephone mobile, smartphone,
  roaming, itinerance, airtime, data plan, sim card, handset, telephone intelligent, wireless voice, wireless plan
phone lines | phone line, ligne telephonique, sip, sip trunk, toll free, voip, landline, desk phone, business line,
  fax, fax line, telephonie, long distance, interurbain
conference calls | conference call, conference calling, conference bridge, audio bridge, webinar, webinaire, webcast,
  webdiffusion, virtual meeting, video conference, visioconference, teleconference
internet | internet, broadband, large bande, bandwidth, bande passante, static block, mbps, modem, haute vitesse,
  dedicated fibre, fibre optique
links between sites | wan, wan link, mpls, private line, backup link, secondary path, vpn
network equipment | network switch, poe switch, port switch, router, routeur, commutateur, access point, point acces,
  wifi access, wireless access, ceiling mount, patch cable, cat6, ethernet, firewall, pare feu, network gear
software | software, logiciel, saas, named user, user plan, user licence, term licence, platform licence, enterprise
  agreement, team plan, software licence, licence logiciel, software subscription, abonnement logiciel, licence
  renewal
software support | software maintenance, support renewal, support contract, support update, premier support, annual
  maintenance, maintenance agreement, maintenance renewal, software support, soutien logiciel, maintenance logiciel
cloud hosting | cloud, hosting, hebergement web, virtual machine, compute, egress, infonuagique, domain name, nom
  domaine, ssl certificate, reserved instance
computers | laptop, ordinateur, ordinateur portable, computer, desktop, ultrabook, notebook, tablet, tablette,
  docking, dock, docking station, station accueil
screens, keyboards and headsets | monitor, moniteur, ecran, display, keyboard, clavier, mouse, souris, headset,
  webcam, usb, adapter, adaptateur, peripheral, peripherique, charger, chargeur, hard drive, disque dur, wireless
  headset
computer repair | laptop repair, computer repair, screen replacement, lcd, lcd panel, motherboard, carte mere, bench
  fee, diagnostic, reparation ordinateur, warranty repair
IT support | managed, help desk, helpdesk, endpoint, remote monitoring, patching, soutien informatique, support
  technique
IT projects | consulting, migration project, statement work, developer, developpeur, implementation, integration,
  system analyst, project hour, consultant informatique, senior consultant
legal | legal, juridique, lawyer, avocat, attorney, solicitor, litigation, litige, notary, notaire, disbursement,
  debours, counsel, barrister, general matter, corporate file, law
employment law | employment, employment matter, employment agreement, termination, termination advice, workplace
  investigation, grievance, grief, severance
audit and accounting | audit, auditor, auditeur, verificateur, financial statement, etat financier, year end
  engagement, review engagement, mission examen, accounting, comptable, comptabilite, bookkeeping, tenue livre,
  interim audit
tax advice | tax advisory, tax advice, tax return, tax filing, corporate return, corporate tax, transfer pricing,
  declaration revenu, fiscalite, fiscaliste, claim assistance, tax compliance
consulting | consulting, consultant, conseil, conseiller, advisory, strategy, strategie, facilitated, facilitation,
  planning workshop, strategy session, management consulting
translation | translation, traduction, translator, traducteur, linguistic, linguistique, french version, version
  francaise, interpreter, interprete
surveys and studies | staff survey, market research, research, questionnaire, focus group, benchmark, study, etude
  marche, sondage, engagement survey
insurance | insurance, assurance, premium, coverage, insurance policy, policy premium, policy renewal, police
  assurance, prime assurance, policy term, underwriting
liability insurance | liability, responsabilite civile, umbrella, umbrella coverage, error omission, director officer,
  general liability
property insurance | content insurance, content coverage, course construction, property policy, tenant policy,
  building insurance, property insurance, builder risk, risque chantier
insurance brokers | broker, broker fee, courtier, courtier assurance, risk advisory, policy administration, placement
  renewal, insurance broker, brokerage fee
bonds | bond, surety, cautionnement, performance bond, bid bond
workers compensation | wcb, wsib, cnesst, worksafe, worker compensation, employer premium, employer assessment
recruiting | recruiting, recruitment, recrutement, placement, permanent placement, search fee, contingency search,
  headhunter, chasseur tete, successful hire, recruiter
job ads | job posting, job slot, job board, offre emploi, affichage poste, sponsored listing, career site, job advert,
  recruitment advertising
training | training, formation, course, seminar, seminaire, tuition, certification, enrolment, enrollment, elearning,
  online course, workshop, atelier, day workshop
memberships and dues | dues, cotisation, membership, adhesion, association, chapter, professional licence, practising
  licence, ordre professionnel
coaching and leadership | leadership, coaching, coach, executive coaching, mentoring, mentorat, leadership workshop,
  leadership program
staff events | staff event, holiday party, holiday reception, picnic, bbq, barbecue, bowling, team building, staff
  party, christma party, event employe, fete noel, social club
wellness | wellness, flu, flu clinic, vaccine, vaccin, immunization, yoga, gym, massage, mieux etre, bien etre,
  employee assistance, lunch learn
awards and gifts | award, recognition, reconnaissance, plaque, trophy, trophee, gift card, carte cadeau, gift, cadeau,
  milestone, engraved
rent | rent, loyer, base rent, minimum rent, lease, bail, lease payment, premise rent, office rent
shared building costs | cam, common area, additional rent, operating cost, loyer additionnel, frais exploitation,
  frais commun, realty tax
cleaning | janitorial, cleaning, nettoyage, conciergerie, custodial, janitor, cleaner, porter, menage, entretien
  menager, office cleaning, carpet cleaning, window cleaning
carpet and window cleaning | carpet, tapis, carpet cleaning, window cleaning, steam clean, glass washing, water
  extraction, pressure washing, lavage vitre, lavage pression, nettoyage tapis
alarms and security | alarm, alarme, security, access control, access card, controle acces, fob, cctv, camera,
  intrusion, guard, gardien, gardiennage, patrol, patrouille, locksmith, serrurier, security monitoring, alarm
  monitoring
electricity | electricity, electricite, kwh, hydro, power bill, energy charge, transmission charge, kilowatt
natural gas | natural gas, gaz naturel, gaz, gas, gas delivery, gas bill, commodity charge, heating fuel
water and sewer | sewer, egout, wastewater, aqueduc, water, drainage, stormwater
property tax | property tax, municipal assessment, assessment notice, tax levy, tax notice, taxe fonciere, taxe
  municipale, municipal tax
building repairs | repair, reparation, handyman, labour material, building maintenance, entretien batiment, leak,
  fuite, door closer, door repair, plumbing repair, light fixture
conferences | conference, conference registration, delegate, delegue, full conference, summit, sommet, symposium,
  congre, trade show, attendee, colloque, early bird
meeting rooms | meeting room, boardroom, salle reunion, ballroom, room rental, location salle, projector, projecteur,
  banquet hall, salle conference
retreats | retreat, offsite day, offsite meeting, lodge, group activity, planning retreat, strategy day, offsite
donations | donation, charity, charitable, fundraising, gala, pledge, charite, gift receipt, collecte fonds, annual
  campaign, bienfaisance, don charite
sponsorships | sponsorship, sponsor, commandite, commanditaire, event partner, team sponsorship, minor hockey,
  community rink
scholarships | scholarship, bursary, bourse, bourse etude, student award, entrance award
marketing | marketing, advertising, publicite, social media, website, site web, web design, graphic design,
  photography, photographe, promotional, promotionnel
bank charges | bank, bank charge, banque, bancaire, frais bancaire, wire transfer, wire fee, virement, cheque, account
  maintenance, overdraft, letter credit
card fees | merchant, merchant fee, chargeback, discount rate, terminal rental, card processing, marchand,
  interchange, terminal paiement
interest and penalties | interest, interet, late fee, finance charge, penalty, penalite, frais retard, late payment
moving | moving, demenagement, relocation, household good, transferee, furnished suite, storage transit, mover,
  demenageur, moving expense
paid ahead | prepaid, prepayment, paye avance, paid advance, paid upfront, multi year, prepaye
"""


def rows() -> dict[str, list[str]]:
    """{a kind: its words and phrases}, of ``KINDS``."""
    found = (row.partition(" | ") for row in KINDS.strip().replace("\n  ", " ").splitlines())
    return {kind: phrases.split(", ") for kind, _, phrases in found}


def _said_by() -> dict[str, tuple[tuple[frozenset[str], str], ...]]:
    """{a word: ((the words of a phrase it is in, the kind the phrase says), ...)}."""
    found: dict[str, list[tuple[frozenset[str], str]]] = {}
    for kind, phrases in rows().items():
        for phrase in phrases:
            words = keys(phrase)
            for word in words:
                found.setdefault(word, []).append((words, kind))
    return {word: tuple(dict.fromkeys(said)) for word, said in found.items()}


SAID_BY = _said_by()


def kinds(words: frozenset[str]) -> dict[str, tuple[str, ...]]:
    """{a kind of purchase: the words of ``words`` that say it, in order}, the whole phrases first: a word or phrase
    inside a longer one the text has says nothing by itself."""
    said = {found for word in words for found in SAID_BY.get(word, ()) if found[0] <= words}
    phrases = {phrase for phrase, _ in said}
    whole = {phrase for phrase in phrases if not any(phrase < other for other in phrases)}
    out: dict[str, set[str]] = {}
    for phrase, kind in said:
        if phrase in whole:
            out.setdefault(kind, set()).update(phrase)
    return {kind: tuple(sorted(found)) for kind, found in sorted(out.items())}


def kinds_of(texts: Iterable[frozenset[str]]) -> frozenset[str]:
    """The kinds any of ``texts`` (each its words) says."""
    return frozenset(kind for words in texts for kind in kinds(words))
