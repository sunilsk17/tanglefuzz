"""Evaluate predict-then-confirm on AgentSCTBench (docs/features/predict.md).

For every entry, observes ONE run of the bug program (FIFO, seed 0), predicts its race
candidates and confirms each by a replay with the race reversed. Reports:

* fifo: whether the observed FIFO run itself shows one of the entry's kinds;
* candidates, and the verdicts of the replays (harmful / benign / infeasible);
* first: the number of replays until the first confirmed-harmful one showing one of
  the entry's kinds (the observed run not counted); "-" if none does;
* pos first: POS's mean schedules to the first find, over ``--pos-seeds`` explorations
  of ``--schedules`` schedules (0 seeds: not run);
* twin: the same prediction on the twin; any confirmed-harmful there is a false
  positive (a checker or twin bug).

Usage::

    PYTHONPATH=. python -m bench.predict_eval [--only core-] [--pos-seeds 10] \
        [--markdown bench/results/predict.md] [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import logging
import statistics
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from tanglefuzz.predict import BENIGN, HARMFUL, INFEASIBLE, PredictionReport, predict

from .evaluate import _checks, evaluate_cell, load
from .registry import ENTRIES, Entry


@dataclass
class Row:
    entry: str
    fifo_found: bool
    candidates: int
    replays: int
    harmful: int
    benign: int
    infeasible: int
    first: int | None  # replays to the first harmful with one of the entry's kinds
    harmful_other_kinds: bool  # some harmful replay, but none with the entry's kinds
    pos_first: float | None
    pos_found: str
    twin_candidates: int | None
    twin_harmful: int | None
    twin_infeasible: int | None
    seconds: float


def _report(entry: Entry, target: str) -> PredictionReport:
    return predict(
        load(target),
        seed=0,
        checks=_checks(entry),
        block_timeout=entry.block_timeout or 10.0,
    )


def evaluate_entry(entry: Entry, *, pos_seeds: int, schedules: int, twins: bool) -> Row:
    started = time.perf_counter()
    report = _report(entry, entry.bug)
    counts = report.counts()
    first = report.first_harmful(entry.kinds)
    twin = _report(entry, entry.twin) if twins and entry.twin else None
    seconds = time.perf_counter() - started
    pos_first: float | None = None
    pos_found = "-"
    if pos_seeds:
        cell = evaluate_cell(entry, "pos", seeds=pos_seeds, schedules=schedules, twins=False)
        pos_first = cell.mean_first
        pos_found = f"{cell.found}/{cell.explorations}"
    return Row(
        entry=entry.id,
        fifo_found=bool({v.kind for v in report.observed.violations} & entry.kinds),
        candidates=counts["candidates"],
        replays=counts["replays"],
        harmful=counts[HARMFUL],
        benign=counts[BENIGN],
        infeasible=counts[INFEASIBLE],
        first=first,
        harmful_other_kinds=first is None and counts[HARMFUL] > 0,
        pos_first=pos_first,
        pos_found=pos_found,
        twin_candidates=twin.counts()["candidates"] if twin else None,
        twin_harmful=twin.counts()[HARMFUL] if twin else None,
        twin_infeasible=twin.counts()[INFEASIBLE] if twin else None,
        seconds=seconds,
    )


def _f(x: float | int | None, pattern: str = "") -> str:
    return "-" if x is None else format(x, pattern)


def markdown(rows: Sequence[Row], skipped: dict[str, str], pos_seeds: int, schedules: int) -> str:
    pos = f"POS: {pos_seeds} explorations x {schedules} schedules" if pos_seeds else "POS not run"
    lines = [
        "Predict-then-confirm from one FIFO run (seed 0). "
        f"{pos}. `first` = replays to the first confirmed-harmful run with one of the "
        "entry's kinds (the observed run not counted).",
        "",
        "| entry | fifo | candidates | harmful / benign / infeasible | first | pos first "
        "| twin candidates | twin harmful |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        first = _f(r.first) if not r.harmful_other_kinds else "- (other kinds)"
        twin_h = _f(r.twin_harmful) if r.twin_harmful is not None else "no twin"
        lines.append(
            f"| {r.entry} | {'yes' if r.fifo_found else 'no'} | {r.candidates} "
            f"| {r.harmful} / {r.benign} / {r.infeasible} | {first} "
            f"| {_f(r.pos_first, '.1f')} | {_f(r.twin_candidates)} | {twin_h} |"
        )
    found = [r for r in rows if r.first is not None]
    missed_by_fifo = [r for r in rows if not r.fifo_found]
    rescued = [r for r in missed_by_fifo if r.first is not None]
    twins = [r for r in rows if r.twin_harmful is not None]
    lines += [
        "",
        "| measure | value |",
        "|---|---|",
        f"| entries | {len(rows)} |",
        f"| bug confirmed from the FIFO run alone | {len(found)}/{len(rows)} |",
        f"| ... of the entries FIFO itself misses | {len(rescued)}/{len(missed_by_fifo)} |",
    ]
    if found:
        lines.append(
            f"| mean replays to first find | {statistics.mean(r.first or 0 for r in found):.1f} |"
        )
        median = statistics.median(r.first or 0 for r in found)
        lines.append(f"| median replays to first find | {median:.1f} |")
    if rescued:
        lines.append(
            "| mean replays to first find, FIFO misses | "
            f"{statistics.mean(r.first or 0 for r in rescued):.1f} |"
        )
    both = [r for r in found if r.pos_first is not None]
    if both:
        lines.append(
            "| mean POS schedules to first find, same entries | "
            f"{statistics.mean(r.pos_first or 0.0 for r in both):.1f} |"
        )
    lines += [
        f"| candidates (total) | {sum(r.candidates for r in rows)} |",
        f"| replays: harmful / benign / infeasible | {sum(r.harmful for r in rows)} / "
        f"{sum(r.benign for r in rows)} / {sum(r.infeasible for r in rows)} |",
        f"| twins with a confirmed-harmful race | "
        f"{sum(1 for r in twins if r.twin_harmful)}/{len(twins)} |",
        f"| twin replays (all must be benign or infeasible) | "
        f"{sum(r.twin_candidates or 0 for r in twins)} |",
    ]
    if skipped:
        lines += ["", "Skipped: " + "; ".join(f"{k} ({v})" for k, v in skipped.items())]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bench.predict_eval", description=__doc__)
    parser.add_argument("--only", default="", help="run entries whose id starts with this")
    parser.add_argument("--pos-seeds", type=int, default=10)
    parser.add_argument("--schedules", type=int, default=50)
    parser.add_argument("--no-twins", action="store_true")
    parser.add_argument("--markdown", dest="md_out")
    parser.add_argument("--json", dest="json_out")
    args = parser.parse_args(argv)
    logging.disable(logging.WARNING)
    rows: list[Row] = []
    skipped: dict[str, str] = {}
    for entry in ENTRIES:
        if not entry.id.startswith(args.only):
            continue
        try:
            load(entry.bug)
            if entry.twin:
                load(entry.twin)
        except ImportError as exc:
            skipped[entry.id] = f"cannot import: {exc.name}"
            continue
        row = evaluate_entry(
            entry, pos_seeds=args.pos_seeds, schedules=args.schedules, twins=not args.no_twins
        )
        rows.append(row)
        print(
            f"{row.entry:30} fifo={row.fifo_found!s:5} cand={row.candidates:3} "
            f"H/B/I={row.harmful}/{row.benign}/{row.infeasible} first={_f(row.first)} "
            f"pos={_f(row.pos_first, '.1f')} twinH={_f(row.twin_harmful)} ({row.seconds:.1f}s)",
            file=sys.stderr,
        )
    text = markdown(rows, skipped, args.pos_seeds, args.schedules)
    print(text)
    if args.md_out:
        with open(args.md_out, "w") as fh:
            fh.write(text)
    if args.json_out:
        with open(args.json_out, "w") as fh:
            json.dump({"rows": [asdict(r) for r in rows], "skipped": skipped}, fh, indent=1)
    return 1 if any(r.twin_harmful for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
