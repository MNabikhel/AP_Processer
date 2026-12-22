"""python -m ap_coder.bench run --n 300 --seed 1 --scanned 0.3 [--out bench_out] [--workers 4]
python -m ap_coder.bench generate --n 300 --seed 1 --scanned 0.3 [--out bench_out]
python -m ap_coder.bench calibrate RUN_DIR [RUN_DIR ...]
python -m ap_coder.bench learn --suppliers 30 --invoices 40 [--scanned 0.0]
python -m ap_coder.bench speed --n 20 --scanned 0.5 [--history 30000]
python -m ap_coder.bench coding --vendors 30 --invoices 30 --seed 1 [--out bench_coding] [--realistic] [--ai]
python -m ap_coder.bench coding --journal [--quick] [--seed 1]   (coding from last year's journal: coding_journal.py)
python -m ap_coder.bench triage --n 300 --seed 1 [--msg-share 0.4] [--out bench_triage]
python -m ap_coder.bench load --users 10 --duration 60 --workers 2 [--data DIR] [--baseline FILE] (bench/load.py)
python -m ap_coder.bench fake-model --port 1234 [--latency 8-20] [--slots 2] [--hang-rate 0.1] [--down-after 50]
python -m ap_coder.bench day --n 1250 --scanned 0.5 [--latency 8-20] [--slots 2] [--time-scale 0.05] [--drill kill]
python -m ap_coder.bench seed --out DIR --invoices 12000 [--register 600000] [--replace]
python -m ap_coder.bench volume --data DIR [--out bench_volume] [--roles admin,clerk]
python -m ap_coder.bench adversarial [--quick] [--repeats 3] [--obedient]   (text addressed to software: adversarial.py)
python -m ap_coder.bench po-vouchers --out DIR   (PO-matched invoices for JD Edwards' Voucher Match: jde_po_vouchers.py)
python -m ap_coder.bench pilotday [--quick] [--seed 1] [--scanned 0.1] [--po-keying gl]   (the pilot day: pilot_day.py)
    [--whole-set] [--load pull] [--part-rows 10000]   (the group's whole set of tables; loaded by jde import)
    [--tax-setup own]   (on the company's own tax areas and codes, the QST recovered: D-390)
python -m ap_coder.bench reviewer-trial [--quick] [--seed 1] [--stand-in]   (the AI reviewer's instructions tried
    on made-up invoices with planted errors, against the laptop's chat model: reviewer_trial.py)

--quick on run, learn, lines, speed, coding and triage: a small run to check a change (sizes in ``QUICK``)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from ap_coder.bench.harness import READERS, _pct, default_workers, prepare_cases, run

# ``--quick``: the sizes of a run that checks a change in a minute or so (what each took on a 4-core laptop); scans
# (OCR) are what make the full runs long.
QUICK = {
    "run": {"n": 24, "scanned": 0.15, "took": "~1 min"},
    "learn": {"suppliers": 4, "invoices": 30, "took": "~20 s; each reaches autonomy"},
    "lines": {"suppliers": 3, "invoices": 5, "scanned": 0.5, "took": "~80 s"},
    "speed": {"n": 4, "took": "~30 s"},
    "coding": {"vendors": 8, "invoices": 12, "took": "~5 s"},
    "triage": {"n": 60, "took": "~10 s"},
}


def _add_parts(sub: Any) -> Any:
    """The commands of the bench's parts, each its own module's (``add_parser``); the load test's module."""
    from ap_coder.bench import (
        adversarial,
        coding_journal,
        companies_speed,
        di_compare,
        jde_po_vouchers,
        jobs,
        load,
        pilot_day,
        reviewer_trial,
        seed,
        volume,
    )

    parts = (load, seed, volume, coding_journal, di_compare, adversarial, jde_po_vouchers, companies_speed, pilot_day,
             reviewer_trial, jobs)  # fmt: skip
    for part in parts:
        part.add_parser(sub)
    return load


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m ap_coder.bench", description="Invoice capture accuracy benchmark")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--n", type=int, default=300, help="number of invoices (default 300)")
        sp.add_argument("--seed", type=int, default=1, help="random seed; the same seed gives the same invoices")
        sp.add_argument("--scanned", type=float, default=0.3, help="share of invoices made as scans (default 0.3)")
        sp.add_argument("--out", default="bench_out", help="output folder (default bench_out)")
        sp.add_argument("--workers", type=int, default=default_workers(), help="processes (OCR is ~2 s a page)")
        sp.add_argument("--regen", action="store_true", help="regenerate the invoices even if they match")

    r = sub.add_parser("run", help="generate invoices, read them, write report.json/report.md/failures.jsonl")
    common(r)
    r.add_argument(
        "--reader",
        choices=READERS,
        default="auto",
        help="capture: ap_coder.capture.analyze; stub: the harness's naive reader; auto: capture if available",
    )
    g = sub.add_parser("generate", help="only write the invoices and their truth")
    common(g)
    c = sub.add_parser("calibrate", help="fit capture's confidence table from finished runs (their evidence.jsonl)")
    c.add_argument("runs", nargs="+", help="output folders of earlier `run` commands")
    c.add_argument("--dest", default=None, help="where to write the table (default: ap_coder/capture/calibration.json)")
    lp = sub.add_parser("learn", help="supplier learning: each supplier's invoices read in order as AP approves them")
    lp.add_argument("--suppliers", type=int, default=20, help="number of suppliers (default 20)")
    lp.add_argument("--invoices", type=int, default=40, help="invoices per supplier (default 40)")
    lp.add_argument("--seed", type=int, default=1, help="random seed; the same seed gives the same suppliers")
    lp.add_argument("--scanned", type=float, default=0.0, help="share of invoices that arrive as scans (default 0)")
    lp.add_argument("--out", default="bench_learn", help="output folder (default bench_learn)")
    lp.add_argument("--workers", type=int, default=default_workers(), help="processes (one supplier each)")
    lp.add_argument(
        "--no-vendor-master", action="store_true", help="suppliers are not in the vendor master (no name/GST check)"
    )
    lp.add_argument(
        "--ignore-check",
        action="append",
        default=[],
        metavar="CODE",
        help="what-if: a failed check with this code (e.g. LINES_ADD_UP) does not hold an invoice back",
    )
    lp.add_argument(
        "--wrong-approval",
        type=int,
        default=0,
        metavar="N",
        help="on each supplier's invoice N the clerk teaches the wrong words, then it is withdrawn",
    )
    lp.add_argument(
        "--withdraw-after",
        type=int,
        default=0,
        metavar="K",
        help="with --wrong-approval: withdrawn once K more invoices were approved (default 0: before the next one)",
    )
    lp.add_argument(
        "--bulk",
        type=float,
        default=0.0,
        metavar="SHARE",
        help="share of invoices AP approves in bulk, untouched, when bulk approval takes them (default 0)",
    )
    lp.add_argument(
        "--ap-knows",
        type=float,
        default=0.0,
        metavar="SHARE",
        help="share of suppliers whose terms (and for some, US dollars) AP sets, the invoices not printing them",
    )
    lnp = sub.add_parser("lines", help="line items: each supplier's invoices read in order, AP correcting each line")
    lnp.add_argument("--suppliers", type=int, default=20, help="number of suppliers (default 20)")
    lnp.add_argument("--invoices", type=int, default=12, help="invoices per supplier (default 12)")
    lnp.add_argument("--seed", type=int, default=1, help="random seed; the same seed gives the same suppliers")
    lnp.add_argument("--scanned", type=float, default=1.0, help="share of invoices that arrive as scans (default 1)")
    lnp.add_argument("--out", default="bench_lines", help="output folder (default bench_lines)")
    lnp.add_argument("--workers", type=int, default=default_workers(), help="processes (one supplier each)")
    lnp.add_argument("--no-memory", action="store_true", help="what-if: lines shown as read every time (before D-120)")
    sp = sub.add_parser("speed", help="seconds per invoice through the app's pipeline on this computer")
    sp.add_argument("--n", type=int, default=20, help="number of invoices (default 20)")
    sp.add_argument("--seed", type=int, default=1, help="random seed; the same seed gives the same invoices")
    sp.add_argument("--scanned", type=float, default=0.5, help="share of invoices made as scans (default 0.5)")
    sp.add_argument("--history", type=int, default=0, help="approved lines taught to the learning memory first")
    sp.add_argument("--out", default="bench_speed", help="output folder (default bench_speed)")
    cp = sub.add_parser("coding", help="GL coding with no AI model: lines coded from AP's approvals as they come in")
    cp.add_argument("--vendors", type=int, default=30, help="number of vendors (default 30)")
    cp.add_argument("--invoices", type=int, default=30, help="invoices per vendor (default 30)")
    cp.add_argument("--seed", type=int, default=1, help="random seed; the same seed gives the same company")
    cp.add_argument("--out", default="bench_coding", help="output folder (default bench_coding)")
    cp.add_argument(
        "--realistic",
        action="store_true",
        help="all of the four below: 2%% mistakes, history for 40%% of vendors, guesses, a split account",
    )
    cp.add_argument("--mistakes", type=float, default=None, help="share of lines AP approves with a wrong account")
    cp.add_argument("--history", type=float, default=None, help="share of vendors with ERP history imported first")
    cp.add_argument("--guesses", action="store_true", help="kept chat-model guesses on the lines left blank")
    cp.add_argument("--split", action="store_true", help="one item coded to two accounts by its quantity")
    cp.add_argument(
        "--ai",
        action="store_true",
        help="the chat model running in LM Studio suggests the lines left blank: its real accuracy",
    )
    tp = sub.add_parser("triage", help="email triage: made-up emails of every kind sorted as the dashboard does")
    tp.add_argument("--n", type=int, default=300, help="number of emails (default 300)")
    tp.add_argument("--seed", type=int, default=1, help="random seed; the same seed gives the same emails")
    tp.add_argument("--msg-share", type=float, default=0.4, help="share saved as Outlook .msg (default 0.4)")
    tp.add_argument("--out", default="bench_triage", help="output folder (default bench_triage)")
    from ap_coder.bench import day, fake_model  # the server-day bench and its stand-in model server

    fake_model.add_arguments(sub.add_parser("fake-model", help="a stand-in LM Studio with delays, slots and failures"))
    day.add_arguments(sub.add_parser("day", help="a morning's drop of invoices through a real server, timed"))
    parsers = {"run": r, "learn": lp, "lines": lnp, "speed": sp, "coding": cp, "triage": tp}
    for name, sizes in QUICK.items():
        took = sizes["took"]
        parsers[name].add_argument("--quick", action="store_true", help=f"a small run to check a change ({took})")
    load = _add_parts(sub)
    a = p.parse_args(argv)
    if a.cmd == "load":
        return load.main_load(a)
    if getattr(a, "run", None) is not None:
        return a.run(a)
    if getattr(a, "quick", False):  # smaller sizes, unless given (also as the default value: B-1724)
        args = sys.argv[1:] if argv is None else argv
        given = [arg.split("=", 1)[0] for arg in args if arg.startswith("--") and arg != "--"]
        for key, value in QUICK[a.cmd].items():
            if key != "took" and not any(f"--{key}".startswith(option) for option in given):  # (or abbreviated)
                setattr(a, key, value)
    if a.cmd == "fake-model":
        return fake_model.run_command(a)
    if a.cmd == "day":
        return day.run_command(a)

    if a.cmd == "triage":
        from ap_coder.bench.emails import run_triage

        o = run_triage(a.n, a.seed, a.out, a.msg_share)["summary"]["overall"]
        print(f"{o['emails']} emails: invoices lost {o['invoices_lost']}, kind right {100 * o['kind_right']:.1f}%, "
              f"routes right {100 * (o['routes_right'] or 0):.1f}%, bank changes flagged {o['fraud_flagged']}, "
              f"non-invoices into the queue {o['into_queue_wrongly']}")  # fmt: skip
        print(f"report: {Path(a.out) / 'report.md'}")
        return 0

    if a.cmd == "lines":
        from ap_coder.bench.lines import run_lines

        s = run_lines(a.suppliers, a.invoices, a.seed, a.scanned, a.out, a.workers, a.no_memory)["summary"]
        print(f"{s['lines']} lines: descriptions right {100 * (s['descriptions_right'] or 0):.1f}%, corrected before "
              f"and right next time {100 * (s['corrected_before_right'] or 0):.1f}% of {s['corrected_before']}, "
              f"GL right on items coded before {100 * (s['known_items_gl_right'] or 0):.1f}%")  # fmt: skip
        print(f"report: {Path(a.out) / 'lines.md'}")
        return 0

    if a.cmd == "speed":
        from ap_coder.bench.speed import run_speed

        report = run_speed(a.n, a.seed, a.scanned, a.out, a.history)
        for kind, steps in report["seconds"].items():
            if steps["arrival"]["n"]:
                print(f"{kind}: {steps['arrival']['median']:.2f} s per invoice on arrival (median), "
                      f"{steps['page_reader']['median'] or 0:.2f} s in the page reader's pass")  # fmt: skip
        print(f"report: {Path(a.out) / 'speed.md'}")
        return 0

    if a.cmd == "coding":
        import dataclasses

        from ap_coder.bench.coding import REALISTIC, Realism, run_coding

        realism = REALISTIC if a.realistic else Realism()
        changes = {"mistakes": a.mistakes, "history": a.history, "guesses": a.guesses or None,
                   "split": a.split or None}  # fmt: skip
        realism = dataclasses.replace(realism, **{k: v for k, v in changes.items() if v is not None})
        if realism.history and not realism.history_noise and not a.realistic:
            realism = dataclasses.replace(realism, history_noise=REALISTIC.history_noise)
        coder = None
        if a.ai:
            from ap_coder.ai.inference import CodingError
            from ap_coder.bench.coding import ai_coder

            try:
                coder = ai_coder()
            except CodingError as exc:
                print(f"--ai needs the chat model running in LM Studio: {exc}", file=sys.stderr)
                return 1
        report = run_coding(a.vendors, a.invoices, a.seed, a.out, realism, coder)
        s = report["summary"]
        o, first = s["overall"], s["first_or_later"]

        print(
            f"{a.vendors} vendors x {a.invoices} invoices, {o['lines']} lines: accuracy {_pct(o['accuracy'])}, "
            f"precision {_pct(o['precision'])} ({o['wrong']} wrong), coverage {_pct(o['coverage'])}; first invoice "
            f"from a vendor {_pct(first.get('first invoice', {}).get('accuracy'))}, later "
            f"{_pct(first.get('later invoices', {}).get('accuracy'))}"
        )
        tc, ls = s.get("tax_codes") or {}, s.get("lessons") or {}
        print(f"tax codes: precision {_pct(tc.get('precision'))} ({tc.get('wrong', 0)} wrong), coverage "
              f"{_pct(tc.get('coverage'))}, {tc.get('learned', 0)} learned; line lessons the AI reads on "
              f"{ls.get('shown', 0)} lines ({ls.get('wrong', 0)} wrong), screen hints on {ls.get('screen', 0)} "
              f"lines ({ls.get('screen_wrong', 0)} wrong)")  # fmt: skip
        cm = s.get("chat_model") or {}
        if cm.get("asked"):
            print(f"chat model {report['config'].get('model', '')}: {cm['right']} right of {cm['answered']} answered "
                  f"({cm['asked']} lines asked), precision {_pct(cm['precision'])}; on a vendor's first invoice "
                  f"{_pct(cm['first invoice']['precision'])}")  # fmt: skip
        print(f"report: {Path(a.out) / 'report.md'}")
        return 0

    if a.cmd == "calibrate":
        from ap_coder.bench.harness import fit_calibration

        table = fit_calibration(a.runs, a.dest)
        ev = table["evidence"]
        print(f"{len(ev)} evidence patterns from {sum(v[0] for v in ev.values())} values")
        return 0

    if a.cmd == "learn":
        from ap_coder.bench.learning import run_learning

        report = run_learning(
            a.suppliers,
            a.invoices,
            a.seed,
            a.scanned,
            a.out,
            a.workers,
            vendor_master=not a.no_vendor_master,
            ignore_checks=tuple(a.ignore_check),
            wrong_at=a.wrong_approval,
            withdraw_after=a.withdraw_after,
            bulk=a.bulk,
            ap_knows_share=a.ap_knows,
        )
        au, b = report["summary"]["autonomy"], report["summary"]["buckets"]
        first, last = next(iter(b.values())), list(b.values())[-1]
        print(
            f"{report['summary']['suppliers']} suppliers x {a.invoices} invoices: field accuracy "
            f"{100 * (first['accuracy'] or 0):.1f}% on the first invoice, {100 * (last['accuracy'] or 0):.1f}% "
            f"from #{list(b)[-1]}; {au['suppliers_ready']} suppliers reached autonomy "
            f"(median before #{au['ready_at_median']}); "
            f"after that {au['touchless']}/{au['invoices_after_ready']} touchless with {au['touchless_errors']} errors"
        )
        wrong = report["summary"].get("wrong_approval")
        if wrong:
            print("after the wrong approval on #{}: {}".format(wrong["at"], "; ".join(
                f"{k} {100 * (v['accuracy'] or 0):.1f}% ({v['invoice_number_wrong']} invoice numbers wrong)"
                for k, v in wrong.items() if isinstance(v, dict))))  # fmt: skip
        print(f"report: {Path(a.out) / 'report.md'}")
        return 0
    if a.cmd == "generate":
        cases = prepare_cases(Path(a.out) / "cases", a.n, a.seed, a.scanned, a.workers, a.regen)
        print(f"{len(cases)} invoices in {Path(a.out) / 'cases'}")
        return 0
    report = run(a.n, a.seed, a.scanned, a.out, a.workers, a.reader, a.regen, a.di_responses)
    s = report["summary"]
    o, inv = s["overall"], s["invoices"]

    print(
        f"reader {report['config']['reader']}: {report['cases']} invoices, field accuracy {_pct(o['accuracy'])}, "
        f"verified precision {_pct(o['verified_precision'])} (coverage {_pct(o['verified_coverage'])}), "
        f"fully correct invoices {_pct(inv['fully_correct'])}, no silent error {_pct(inv.get('no_silent_error'))}, "
        f"ECE {s['calibration']['ece']}"
    )
    print(f"report: {Path(a.out) / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
