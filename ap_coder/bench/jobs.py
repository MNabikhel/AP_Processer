"""Finding the job: how often the business unit an invoice is for is the one offered first, by what the page says of it
(``python -m ap_coder.bench jobs [--per 6] [--seed 1]``).

A made-up builder: ``JOBS`` jobs, each a business unit of its own with a number and a name, every cost on them by
object.subsidiary (the cost code). Its suppliers were each coded to a few jobs last year (the journal), and this year
bill for one of those or, half the time, for a job they never worked on. Each invoice is a PDF read by the app's own
reader and coded with no AI model. ``CASES``: what each page prints of the job; some print a number
that is not the job's, or a job that is closed: naming a job there with a reason from the page is the worst outcome.
The cases marked ``held`` were written before the code they measure, and never looked at while it was: read their
figures apart.

One of them cannot be told: the supplier's own number under a bare "Job #" that is, by chance, one of the jobs'.

Counted for each line left for a person, over the accounts it keeps (``LineItem.candidates``): the right business
unit first; among the first three; nothing offered; a wrong one first, its reason saying the page (or the order) names
it, and of those the ones said for certain (its reason does not say what to check).
Lines coded with no one picking are counted too: finding the job never codes a line.
"""

from __future__ import annotations

import random
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import coding_journal, jde_company
from .jde_company import Account, BusinessUnit, CodingLine, Supplier, Truth
from .jde_invoices import _page

JOBS = 60
CLOSED = 6  # of them, the last: closed in the business units report
PLACES = ("Alder Creek", "Quarry Hill", "Dunmore", "Lakeshore", "Ferry Point", "Birchwood", "Stonegate", "Miller Flats",
          "Harrow", "Saltmarsh", "Copper Ridge", "Tamarack")  # fmt: skip
WORKS = ("Interchange", "Pumphouse", "Library", "Water Main", "Arena")
COSTS = (("5110", "03100", "Concrete Supply", "Ready mix concrete 30 MPa"),
         ("5110", "03200", "Reinforcing Steel", "Rebar 15M cut and bent"),
         ("5210", "01540", "Equipment Rentals", "Excavator rental weekly"),
         ("5210", "01560", "Temporary Fencing", "Fence panel rental"),
         ("5310", "31230", "Trucking & Haulage", "Tandem truck haul gravel"),
         ("5410", "26050", "Electrical Work", "Temporary power hookup"))  # fmt: skip
SELLERS = ("Ironbark", "Redfern", "Kettle", "Windrow", "Marlowe", "Sable", "Thistle", "Orchard", "Granary", "Pinnock",
           "Bellwether", "Cordwood", "Juniper", "Lantern", "Mossbank", "Osprey")  # fmt: skip
# A reason that says so and what to check: the number may be the supplier's own, several jobs are named.
CHECK = re.compile(r"\bcheck (?:it is not|which)\b")
PEOPLE = ("Whitlock", "Farrow", "Okonjo", "Lindqvist", "Pelletier", "Dragan")
# A reason that says the page, or the order, names the business unit (not how the supplier was coded before).
SAID = re.compile(r"\bnames\b|\bsays “|\bprints\b|\bis for\b", re.I)

Row = tuple[float, float, str]


@dataclass(frozen=True)
class Shown:
    """What a case prints of the job, on the page of ``_invoice``."""

    rows: tuple[Row, ...] = ()
    line: str = ""  # said on the invoice's line, after its description
    right: tuple[str, ...] | None = None  # the units that are right to offer; None: the invoice's own
    order: tuple[str, ...] = ()  # the jobs of the lines of the loaded order the page quotes
    ship: tuple[str, ...] = ("Maple Ridge Holdings Ltd.", "1200 Main Street", "Calgary, AB T2P 1J9")


@dataclass(frozen=True)
class Case:
    name: str
    shows: Callable[[Job, Job, random.Random], Shown]  # (the invoice's job, another open one, the draw)
    held: bool = False


@dataclass(frozen=True)
class Job:
    unit: str
    name: str
    person: str

    @property
    def number(self) -> str:
        return self.unit.lstrip("0")


def _right(*rows: str) -> tuple[Row, ...]:
    return tuple((350.0, 132.0 + 14 * n, text) for n, text in enumerate(rows))


def _grid(titles: tuple[str, ...], values: tuple[str, ...]) -> tuple[Row, ...]:
    """A row of titles with their values under them, above the lines."""
    return (*((50.0 + 130 * n, 262.0, text) for n, text in enumerate(titles)),
            *((50.0 + 130 * n, 276.0, text) for n, text in enumerate(values)))  # fmt: skip


def _dashed(number: str, by: str = "-") -> str:
    return f"{number[:2]}{by}{number[2:]}"


COMPANY = "Maple Ridge Holdings Ltd."
CASES = (
    Case("Job # and the number", lambda j, o, r: Shown(_right(f"Job #: {j.number}"))),
    Case("Project No., dashed", lambda j, o, r: Shown(_right(f"Project No.: {_dashed(j.number)}"))),
    Case("Job Number, leading zeros", lambda j, o, r: Shown(_right(f"Job Number: 000{j.number}"))),
    Case("Contract and number", lambda j, o, r: Shown(_right(f"Contract: {j.number}"))),
    Case("JOB NO. over its value", lambda j, o, r: Shown(_grid(("JOB NO.", "TERMS", "SHIP VIA"),
                                                              (j.number, "Net 30", "Our truck")))),
    Case("Job number on the line", lambda j, o, r: Shown(line=f" - job {j.number}")),
    Case("Project name labelled", lambda j, o, r: Shown(_right(f"Project: {j.name}"))),
    Case("Ship to the project's name", lambda j, o, r: Shown(ship=(COMPANY, j.name, "88 Site Road",
                                                                  "Calgary, AB T2P 1J9"))),
    Case("Only a loaded PO", lambda j, o, r: Shown(_right("P.O. No.: {po}"), order=(j.unit,))),
    Case("A loaded PO for two jobs", lambda j, o, r: Shown(_right("P.O. No.: {po}"), order=(j.unit, o.unit),
                                                           right=(j.unit, o.unit))),
    Case("Ordered by, a name in AP's remarks", lambda j, o, r: Shown(_right(f"Ordered by: {j.person}"))),
    Case("Two jobs on the page", lambda j, o, r: Shown(_right(f"Job #: {j.number}", f"Job #: {o.number}"),
                                                       right=(j.unit, o.unit))),
    Case("Nothing of the job", lambda j, o, r: Shown()),
    Case("The supplier's own job number", lambda j, o, r: Shown(_right(f"Our Job No.: {o.number}"))),
    Case("The supplier's own order number", lambda j, o, r: Shown(_right(f"Our Order #: {o.number}"))),
    Case("The supplier's own number as Job #", lambda j, o, r: Shown(_right(f"Job #: {o.number}"))),
    Case("A phone number like a job", lambda j, o, r: Shown(_right(f"Site phone: 403-{o.number[:3]}-{o.number}"))),
    Case("A closed job", lambda j, o, r: Shown(_right("Job #: {closed}"))),
    # --- held back: written with the others, before the code measured -----------------------------------------------
    Case("Site No., spaced", lambda j, o, r: Shown(_right(f"Site No. {_dashed(j.number, ' ')}")), held=True),
    Case("Customer Job, number and name", lambda j, o, r: Shown(_right(f"Customer Job: {j.number} {j.name}")),
         held=True),
    Case("PROJECT # over its value, last", lambda j, o, r: Shown(_grid(("TERMS", "SALESPERSON", "PROJECT #"),
                                                                      ("Net 30", "K. Singh", _dashed(j.number)))),
         held=True),
    Case("Job with a cost code", lambda j, o, r: Shown(_right(f"Job: {j.number}-03200")), held=True),
    Case("N° de projet", lambda j, o, r: Shown(_right(f"N° de projet : {j.number}")), held=True),
    Case("Chantier and the name", lambda j, o, r: Shown(_right(f"Chantier : {j.name}")), held=True),
    Case("Re: and the name in capitals", lambda j, o, r: Shown(((50.0, 262.0, f"RE: {j.name.upper()}"),)), held=True),
    Case("Job # in the PO box", lambda j, o, r: Shown(_right(f"Customer PO: {j.number}")), held=True),
    Case("Job # and a PO of another job", lambda j, o, r: Shown(_right(f"Job #: {j.number}", "PO #: {po}"),
                                                               order=(o.unit,), right=(j.unit, o.unit)), held=True),
    Case("The supplier's work order", lambda j, o, r: Shown(_right(f"Work Order: {o.number}", f"Ticket {o.number}")),
         held=True),
    Case("A PO box and an account number", lambda j, o, r: Shown(
        _right(f"PO Box {o.number}", f"Customer No.: {o.number}")), held=True),
    Case("A contract that is no job", lambda j, o, r: Shown(_right("Contract No.: 2026-77", "Project: Phase 2")),
         held=True),
    Case("A closed job's name", lambda j, o, r: Shown(_right("Project: {closed_name}")), held=True),
)  # fmt: skip


@dataclass
class Books:
    truth: Truth
    jobs: list[Job]
    closed: list[Job]
    used: dict[int, list[Job]] = field(default_factory=dict)  # a supplier's jobs last year
    codes: dict[int, list[int]] = field(default_factory=dict)  # and its costs (places in ``COSTS``)


def books(seed: int = 1) -> Books:
    """The builder's books: its jobs, their accounts, its suppliers and last year's vouchers."""
    rng = random.Random(f"jobs:{seed}")
    base = jde_company.build(seed, "small")
    numbers = rng.sample(range(23100, 24990), JOBS)
    names = [f"{place} {work}" for place in PLACES for work in WORKS]
    rng.shuffle(names)
    jobs = [Job(("00" if n % 3 == 0 else "") + str(number), names[n], PEOPLE[n % len(PEOPLE)])
            for n, number in enumerate(numbers)]  # fmt: skip
    opened, closed = jobs[:-CLOSED], jobs[-CLOSED:]
    units = [BusinessUnit(j.unit, j.name, "5", "JB", "INA" if j in closed else "ACT", j.unit) for j in jobs]
    accounts = [Account(j.unit, obj, sub, name, 8, "", f"{n:04d}{k}") for n, j in enumerate(jobs)
                for k, (obj, sub, name, _) in enumerate(COSTS)]  # fmt: skip
    out = Books(base, opened, closed)
    plain = [v for v in base.vouchers if len(v.lines) == 1 and not v.oddity and v.currency == "CAD" and v.net > 0]
    suppliers, vouchers = [], []
    for n, word in enumerate(SELLERS):
        number = 700100 + n
        costs = rng.sample(range(len(COSTS)), 1 if n % 2 else 2)
        # one job of each foreman at most, so a name in the remarks is one job's
        out.used[number] = list({j.person: j for j in rng.sample(opened, 5)}.values())
        out.codes[number] = costs
        strings = tuple(f"{j.unit}.{COSTS[c][0]}.{COSTS[c][1]}" for j in out.used[number] for c in costs)
        suppliers.append(Supplier(number, f"{word.upper()} SUPPLY LTD.", "trade", taxed=True, accounts=strings))
        for string in strings:
            job = next(j for j in jobs if string.startswith(f"{j.unit}."))
            cost = next(c for c in COSTS if string.endswith(f"{c[0]}.{c[1]}"))
            for _ in range(rng.choice((2, 3, 4))):
                made = plain[len(vouchers) % len(plain)]
                line = CodingLine(string, made.lines[0].amount, f"{cost[2].split()[0]} {job.person}"[:30])
                vouchers.append(replace(made, document=900000 + len(vouchers), supplier=number, lines=(line,),
                                        business_unit=job.unit, purchase_order=""))  # fmt: skip
    vouchers.sort(key=lambda v: v.gl_date)
    out.truth = Truth(base.company, [*base.business_units, *units], [*base.accounts, *accounts],
                      [*base.suppliers, *suppliers], vouchers)  # fmt: skip
    return out


def _invoice(supplier: Supplier, number: str, shown: Shown, cost: str) -> bytes:
    """One page: the supplier, its invoice's number and date, the address shipped to, one line, the GST, the total."""
    name = supplier.name.title().replace("Ltd.", "Ltd.")
    rows: list[Row] = [
        (50, 76, "410 Foundry Road, Calgary, AB T2G 0A1"), (50, 90, "Tel: 403-555-0142"),
        (350, 76, f"Invoice No.: {number}"), (350, 90, "Invoice Date: 2025-02-14"), (350, 104, "Terms: Net 30"),
        (50, 132, "Bill To:"), (50, 146, COMPANY), (50, 160, "1200 Main Street"), (50, 174, "Calgary, AB T2P 1J9"),
        (50, 192, "Ship To:"), *((50, 206 + 13 * n, text) for n, text in enumerate(shown.ship)),
        (50, 310, "Description"), (330, 310, "Qty"), (400, 310, "Unit Price"), (500, 310, "Amount"),
        (50, 328, f"{cost}{shown.line}"), (330, 328, "4"), (400, 328, "250.00"), (500, 328, "1,000.00"),
        (400, 400, "Subtotal"), (500, 400, "1,000.00"), (400, 414, "GST 5%"), (500, 414, "50.00"),
        (400, 428, "Total"), (500, 428, "1,050.00"), (50, 470, "GST Registration No. 123456782 RT0001"),
    ]  # fmt: skip
    return _page(*rows, *shown.rows, title=(50, 56, name))


def _filled(shown: Shown, **words: str) -> Shown:
    def put(text: str) -> str:
        for key, value in words.items():
            text = text.replace(f"{{{key}}}", value)
        return text

    return replace(shown, rows=tuple((x, y, put(text)) for x, y, text in shown.rows))


def simulate(per: int = 6, seed: int = 1, shown: Callable[..., None] | None = None) -> list[dict[str, Any]]:
    """Each case's invoices (``per`` a case), read and coded: a dict a line. ``shown``: called with each invoice's
    text, coding and row (to look at one)."""
    from ap_coder.ai.offline_coder import build_layout, code_from_capture, read_invoice
    from ap_coder.ai.supplier_prior import prior_for
    from ap_coder.coding.remark import suggest_remark
    from ap_coder.core.reference_data import UNASSIGNED
    from ap_coder.core.store import Store

    made = books(seed)
    out: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = Store(Path(tmp) / "jobs.db")
        coding_journal.load_books(store, made.truth, made.truth.vouchers)
        reference = store.reference_data()
        sellers = [made.truth.supplier(number) for number in made.used]
        for c, case in enumerate(CASES):
            rng = random.Random(f"jobs:{seed}:{case.name}")
            for n in range(per):
                seller = sellers[(c * 5 + n) % len(sellers)]
                mine = made.used[seller.number]
                known = n % 2 == 0 or "remarks" in case.name  # else a job the supplier never worked on
                job = rng.choice(mine if known else [j for j in made.jobs if j not in mine])
                other = rng.choice([j for j in made.jobs if j is not job])
                cost = COSTS[rng.choice(made.codes[seller.number])]
                gone, order = rng.choice(made.closed), f"45{c:02d}{n:02d}"
                page = _filled(case.shows(job, other, rng), po=order, closed=gone.number, closed_name=gone.name)
                if page.order:
                    store.import_purchase_orders([
                        {"po_number": order, "vendor_name": seller.name, "vendor_id": str(seller.number),
                         "line_number": k, "description": cost[3], "quantity": 4, "unit_price": 250.0,
                         "amount": 1000.0, "gl_code": f"{cost[0]}.{cost[1]}", "cost_center": unit, "status": "open"}
                        for k, unit in enumerate(page.order, 1)])  # fmt: skip
                path = Path(tmp) / f"{c}_{n}.pdf"
                path.write_bytes(_invoice(seller, f"INV-{c:02d}{n:02d}7", page, cost[3]))
                layout = build_layout(path)
                capture, _key, _profile = read_invoice(path, store, layout)
                coding = code_from_capture(capture, reference, store.feedback_rows(), store, layout.text(),
                                           layout).coding  # fmt: skip
                line = coding.line_items[0]
                remark, _why = suggest_remark(line, coding, prior_for(store, seller.name, always=True),
                                              f"{job.unit}.{cost[0]}.{cost[1]}", reference)  # fmt: skip
                right = page.right or (job.unit,)
                units = [str(k.get("business_unit")) for k in line.candidates]
                first = line.candidates[0] if line.candidates else {}
                row = {"case": case.name, "held": case.held, "known": known, "right": right, "units": units,
                       "coded": "" if line.predicted_gl_code == UNASSIGNED
                       else f"{line.predicted_cost_center}.{line.predicted_gl_code}",
                       "why": str(first.get("reason") or ""), "left": line.reasoning_justification,
                       "remark": remark, "remark_wrong": any(p in remark for p in PEOPLE if p != job.person),
                       "closed": [j.unit for j in made.closed if j.unit in units]}  # fmt: skip
                out.append(row)
                if shown is not None:
                    shown(layout.text(), coding, row)
    return out


def count(rows: list[dict[str, Any]]) -> Counter[str]:
    """The figures of ``rows``: of the lines left for a person, by the accounts offered."""
    found: Counter[str] = Counter(invoices=len(rows))
    for row in rows:
        units, right = row["units"], row["right"]
        if row["coded"]:
            found["coded"] += 1
            continue
        found["first"] += units[:1] != [] and units[0] in right
        found["three"] += any(u in right for u in units[:3])
        found["nothing"] += not units
        found["wrong said"] += bool(units) and units[0] not in right and bool(SAID.search(row["why"]))
        found["certain"] += (bool(units) and units[0] not in right and bool(SAID.search(row["why"]))
                             and not CHECK.search(row["why"]))  # fmt: skip
        found["closed"] += bool(row["closed"])
    return found


def table(rows: list[dict[str, Any]]) -> str:
    names = list(dict.fromkeys(row["case"] for row in rows))
    groups = [(name, [r for r in rows if r["case"] == name]) for name in names]
    groups += [("ALL, written with the code in mind", [r for r in rows if not r["held"]]),
               ("ALL, held back", [r for r in rows if r["held"]])]  # fmt: skip
    lines = ["| what the page says | invoices | right first | in the first 3 | nothing | wrong first, said named | "
             "of them for certain | coded alone |", "|---|---:|---:|---:|---:|---:|---:|---:|"]  # fmt: skip
    for name, mine in (g for g in groups if g[1]):
        c = count(mine)
        lines.append(f"| {name} | {c['invoices']} | {c['first']} | {c['three']} | {c['nothing']} | {c['wrong said']} "
                     f"| {c['certain']} | {c['coded']} |")  # fmt: skip
    return "\n".join(lines)


def add_parser(sub: Any) -> None:
    p = sub.add_parser("jobs", help="finding the job (business unit) an invoice is for, by what its page says of it")
    p.add_argument("--per", type=int, default=6, help="invoices a case (default 6)")
    p.add_argument("--seed", type=int, default=1, help="random seed; the same seed gives the same books and invoices")
    p.set_defaults(run=run_command)


def run_command(a: Any) -> int:
    rows = simulate(a.per, a.seed)
    print(table(rows))
    for what, mine in (("a job the supplier was coded to", [r for r in rows if r["known"]]),
                       ("a job new to the supplier", [r for r in rows if not r["known"]])):  # fmt: skip
        wrong = sum(r["remark_wrong"] for r in mine)
        print(f"remark, once coded to {what}: names another job's foreman on {wrong} of {len(mine)}")
    return 0
