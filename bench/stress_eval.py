"""RQ3: schedule control versus stress testing.

Runs every entry's bug program ``--runs`` times in stress mode (stock asyncio or real
threads, every gate a random real-time delay of up to ``--jitter`` seconds; see
:mod:`tanglefuzz.stress`) and reports the share of runs that show the entry's bug, the
first run that does, and the wall time. Entries that sleep on real time get
``--slow-runs`` runs instead. Compare with the controlled strategies in
``bench/results/all.json``.

Usage::

    python -m bench.stress_eval [--runs 200] [--jitter 0.001] [--timeout 60] [--markdown out.md]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections.abc import Sequence
from typing import Any

from tanglefuzz.stress import run_stress

from .evaluate import _checks, load
from .overhead import REAL_SLEEPS
from .registry import ENTRIES


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bench.stress_eval", description=__doc__)
    parser.add_argument("--runs", type=int, default=200)
    parser.add_argument("--slow-runs", type=int, default=20)
    parser.add_argument("--jitter", type=float, default=0.001)
    parser.add_argument(
        "--timeout", type=float, default=60.0, help="wall-clock limit per run, in seconds"
    )
    parser.add_argument("--only", default="")
    parser.add_argument(
        "--controlled",
        nargs="+",
        default=["bench/results/all.json", "bench/results/crewai.json"],
        help="bench.evaluate --json outputs to compare with",
    )
    parser.add_argument("--json", dest="json_out")
    parser.add_argument("--markdown", dest="md_out")
    parser.add_argument("--merge", nargs="+", metavar="JSON", help="combine --json outputs")
    args = parser.parse_args(argv)
    rows: list[dict[str, Any]] = []
    if args.merge:
        by_entry: dict[str, dict[str, Any]] = {}
        for path in args.merge:
            with open(path) as fh:
                for row in json.load(fh)["rows"]:
                    by_entry[row["entry"]] = row
        order = {e.id: i for i, e in enumerate(ENTRIES)}
        rows = sorted(by_entry.values(), key=lambda r: order.get(r["entry"], len(order)))
    for entry in [] if args.merge else ENTRIES:
        if not entry.id.startswith(args.only):
            continue
        try:
            program = load(entry.bug)
        except ImportError as exc:
            print(f"skip {entry.id}: {exc}", file=sys.stderr)
            continue
        runs = args.slow_runs if entry.id in REAL_SLEEPS else args.runs
        started = time.perf_counter()
        hits: list[int] = []
        for seed in range(runs):
            result = run_stress(
                program,
                seed=seed,
                jitter=args.jitter,
                checks=_checks(entry),
                timeout=args.timeout,
            )
            if {v.kind for v in result.violations} & entry.kinds:
                hits.append(seed)
        seconds = time.perf_counter() - started
        row = {
            "entry": entry.id,
            "runs": runs,
            "hits": len(hits),
            "first": hits[0] + 1 if hits else None,
            "seconds": seconds,
        }
        rows.append(row)
        print(f"{entry.id:28} {len(hits):4}/{runs} first {row['first']} ({seconds:.1f}s)",
              file=sys.stderr)  # fmt: skip

    cells: list[dict[str, Any]] = []
    for path in args.controlled:
        try:
            with open(path) as fh:
                cells += json.load(fh)["cells"]
        except FileNotFoundError:
            pass
    hit = {(c["entry"], c["strategy"]): c["hits"] / c["schedules"] for c in cells}

    def pct(x: float | None) -> str:
        return "-" if x is None else f"{x:.0%}"

    lines = [
        f"Stress mode: up to {args.jitter * 1e3:g} ms of random delay at every gate, "
        f"{args.runs} runs per entry ({args.slow_runs} for entries that sleep on real "
        "time). Controlled columns: per-schedule hit rate from "
        f"{' and '.join(args.controlled)}.",
        "",
        "| entry | stress hit rate | first hit | wall time (s) | FIFO | random | POS |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        e = r["entry"]
        lines.append(
            f"| {e} | {r['hits']}/{r['runs']} ({r['hits'] / r['runs']:.0%}) | "
            f"{r['first'] or '-'} | {r['seconds']:.1f} | {pct(hit.get((e, 'fifo')))} | "
            f"{pct(hit.get((e, 'random')))} | {pct(hit.get((e, 'pos')))} |"
        )
    found = sum(r["hits"] > 0 for r in rows)
    lines += [
        "",
        f"Stress found {found} of {len(rows)} entries at least once; median hit rate "
        f"{statistics.median(r['hits'] / r['runs'] for r in rows):.0%}."
        if rows
        else "",
    ]
    text = "\n".join(lines) + "\n"
    print(text)
    if args.md_out:
        with open(args.md_out, "w") as fh:
            fh.write(text)
    if args.json_out:
        with open(args.json_out, "w") as fh:
            json.dump({"jitter": args.jitter, "rows": rows}, fh, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
