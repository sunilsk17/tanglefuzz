"""Evaluate exploration strategies on AgentSCTBench.

For every entry and strategy, runs ``--seeds`` independent explorations of
``--schedules`` schedules each, and reports:

* found: the share of explorations in which some schedule shows one of the entry's
  violation kinds;
* first: the mean (over explorations that found it) 1-based index of the first such
  schedule;
* hit: the share of all schedules that show it;
* twin FP: the share of the twin's schedules with any violation (should be 0).

Rates are over the schedules that ran: ``dpor`` and ``dfs`` stop early once they have
exhausted the schedule space.

Usage::

    python -m bench.evaluate [--seeds 20] [--schedules 50] [--only lg-] \
        [--json out.json] [--markdown out.md]
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import statistics
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

import tanglefuzz as tf
from tanglefuzz import checkers

from .registry import ENTRIES, Entry

STRATEGIES: dict[str, tuple[str, dict[str, Any]]] = {
    "fifo": ("fifo", {}),
    "random": ("random", {}),
    "pct-d2": ("pct", {"depth": 2}),
    "pct-d3": ("pct", {"depth": 3}),
    "pos": ("pos", {}),
}
# Not run by default: systematic and coverage-guided search (docs/features/search.md).
SEARCH: dict[str, tuple[str, dict[str, Any]]] = {
    "dpor": ("dpor", {}),
    "dpor-local": ("dpor", {"local_llm": True}),
    "dfs": ("dfs", {}),
    "cover": ("cover", {}),
}
# Not run by default: PCT with a fixed step bound instead of the observed one.
ABLATIONS: dict[str, tuple[str, dict[str, Any]]] = {
    "pct-d2-k100": ("pct", {"depth": 2, "max_steps": 100}),
    "pct-d3-k100": ("pct", {"depth": 3, "max_steps": 100}),
}


# Gate-granularity levels for RQ5: a strategy name may end in "@level".
GATE_LEVELS: dict[str, tuple[str, ...]] = {
    "llm": ("llm.deliver",),
    "tools": ("llm.deliver", "tool.start", "tool.commit"),
    "state": ("llm.deliver", "tool.start", "tool.commit", "state.read", "state.write"),
}


@dataclass
class Cell:
    entry: str
    strategy: str
    explorations: int
    found: int
    first: list[int]
    hits: int
    schedules: int
    twin_failures: int | None
    twin_schedules: int
    seconds: float

    @property
    def found_rate(self) -> float:
        return self.found / self.explorations

    @property
    def mean_first(self) -> float | None:
        return statistics.mean(self.first) if self.first else None

    @property
    def hit_rate(self) -> float:
        return self.hits / self.schedules if self.schedules else 0.0

    @property
    def twin_fp(self) -> float | None:
        if self.twin_failures is None:
            return None
        return self.twin_failures / self.twin_schedules if self.twin_schedules else 0.0


def load(target: str) -> Any:
    module, _, name = target.partition(":")
    return getattr(importlib.import_module(module), name)


def _checks(entry: Entry) -> tuple[checkers.Checker, ...]:
    return checkers.ALL_CHECKS if entry.checks == "all" else checkers.DEFAULT_CHECKS


def evaluate_cell(
    entry: Entry, strategy: str, *, seeds: int, schedules: int, twins: bool = True
) -> Cell:
    known, _, level = strategy.partition("@")
    name, options = {**STRATEGIES, **ABLATIONS, **SEARCH}[known]
    kept = GATE_LEVELS[level] if level else None
    bug = load(entry.bug)
    twin = load(entry.twin) if twins and entry.twin else None
    timeout = entry.block_timeout or 10.0

    def run(program: Any, base: int) -> tf.Report:
        with tf.only_gates(kept) if kept is not None else contextlib.nullcontext():
            return explore(program, base)

    def explore(program: Any, base: int) -> tf.Report:
        return tf.explore(
            program,
            strategy=tf.make_strategy(name, **options),
            schedules=schedules,
            seed=base,
            checks=_checks(entry),
            stop_after=None,
            verify=False,
            block_timeout=timeout,
        )

    started = time.perf_counter()
    found = hits = ran = twin_ran = 0
    first: list[int] = []
    twin_failures = 0
    for s in range(seeds):
        base = s * 100_000
        report = run(bug, base)
        ran += report.schedules_run
        matching = sorted(
            f.seed - base for f in report.failures if {v.kind for v in f.violations} & entry.kinds
        )
        hits += len(matching)
        if matching:
            found += 1
            first.append(matching[0] + 1)
        if twin is not None:
            report = run(twin, base)
            twin_ran += report.schedules_run
            twin_failures += len(report.failures)
    return Cell(
        entry=entry.id,
        strategy=strategy,
        explorations=seeds,
        found=found,
        first=first,
        hits=hits,
        schedules=ran,
        twin_failures=twin_failures if twin is not None else None,
        twin_schedules=twin_ran,
        seconds=time.perf_counter() - started,
    )


def _fmt(x: float | None, pattern: str) -> str:
    return "-" if x is None else format(x, pattern)


def markdown(cells: Sequence[Cell], skipped: dict[str, str], seeds: int, schedules: int) -> str:
    strategies = list(dict.fromkeys(c.strategy for c in cells))
    by = {(c.entry, c.strategy): c for c in cells}
    entries = list(dict.fromkeys(c.entry for c in cells))
    lines = [
        f"{seeds} explorations x up to {schedules} schedules per cell. Each cell: found rate / "
        "mean schedules to first find / per-schedule hit rate (over the schedules run).",
        "",
        "| entry | " + " | ".join(strategies) + " | twin FP |",
        "|---|" + "---|" * (len(strategies) + 1),
    ]
    for e in entries:
        row = []
        fps: list[float] = []
        for s in strategies:
            c = by[(e, s)]
            row.append(f"{c.found_rate:.0%} / {_fmt(c.mean_first, '.1f')} / {c.hit_rate:.0%}")
            if c.twin_fp is not None:
                fps.append(c.twin_fp)
        fp = f"{max(fps):.0%}" if fps else "no twin"
        lines.append(f"| {e} | " + " | ".join(row) + f" | {fp} |")
    lines += ["", "| strategy | entries found (any exploration) | mean found rate | "
              "mean first | twin FP |", "|---|---|---|---|---|"]  # fmt: skip
    for s in strategies:
        cs = [c for c in cells if c.strategy == s]
        firsts = [c.mean_first for c in cs if c.mean_first is not None]
        twin = [c for c in cs if c.twin_failures is not None]
        fp_n = sum(c.twin_failures or 0 for c in twin)
        fp_d = sum(c.twin_schedules for c in twin)
        lines.append(
            f"| {s} | {sum(c.found > 0 for c in cs)}/{len(cs)} | "
            f"{statistics.mean(c.found_rate for c in cs):.0%} | "
            f"{_fmt(statistics.mean(firsts) if firsts else None, '.1f')} | "
            f"{fp_n}/{fp_d} |"
        )
    if skipped:
        lines += ["", "Skipped: " + "; ".join(f"{k} ({v})" for k, v in skipped.items())]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bench.evaluate", description=__doc__)
    parser.add_argument("--seeds", type=int, default=20)
    parser.add_argument("--schedules", type=int, default=50)
    parser.add_argument("--strategies", default=",".join(STRATEGIES))
    parser.add_argument("--only", default="", help="run entries whose id starts with this")
    parser.add_argument("--no-twins", action="store_true")
    parser.add_argument("--json", dest="json_out")
    parser.add_argument("--markdown", dest="md_out")
    parser.add_argument(
        "--merge",
        nargs="+",
        metavar="JSON",
        help="combine earlier --json outputs (later files win per cell) instead of running",
    )
    args = parser.parse_args(argv)
    if args.merge:
        return _merge(args.merge, args.md_out, args.json_out)
    strategies = [s for s in args.strategies.split(",") if s]
    known = {**STRATEGIES, **ABLATIONS, **SEARCH}
    for strategy in strategies:
        name, _, level = strategy.partition("@")
        if name not in known or (level and level not in GATE_LEVELS):
            parser.error(f"unknown strategy {strategy!r}; known: {', '.join(known)}")
    if not any(entry.id.startswith(args.only) for entry in ENTRIES):
        parser.error(f"--only {args.only!r} matches no entry")
    cells: list[Cell] = []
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
            print(f"skip {entry.id}: {exc}", file=sys.stderr)
            continue
        for strategy in strategies:
            cell = evaluate_cell(
                entry, strategy, seeds=args.seeds, schedules=args.schedules,
                twins=not args.no_twins,
            )  # fmt: skip
            cells.append(cell)
            print(
                f"{entry.id:28} {strategy:7} found {cell.found}/{cell.explorations} "
                f"first {_fmt(cell.mean_first, '.1f')} hit {cell.hit_rate:.0%} "
                f"twin {_fmt(cell.twin_fp, '.0%')} ({cell.seconds:.1f}s)",
                file=sys.stderr,
            )
    text = markdown(cells, skipped, args.seeds, args.schedules)
    print(text)
    if args.md_out:
        with open(args.md_out, "w") as fh:
            fh.write(text)
    if args.json_out:
        with open(args.json_out, "w") as fh:
            json.dump(
                {
                    "seeds": args.seeds,
                    "schedules": args.schedules,
                    "cells": [asdict(c) for c in cells],
                    "skipped": skipped,
                },
                fh,
                indent=1,
            )
    bad = [c for c in cells if c.twin_failures]
    return 1 if bad else 0


def _merge(paths: Sequence[str], md_out: str | None, json_out: str | None) -> int:
    cells: dict[tuple[str, str], Cell] = {}
    skipped: dict[str, str] = {}
    sizes: set[tuple[int, int]] = set()
    for path in paths:
        with open(path) as fh:
            data = json.load(fh)
        sizes.add((data["seeds"], data["schedules"]))
        skipped.update(data["skipped"])
        for raw in data["cells"]:
            cell = Cell(**raw)
            cells[(cell.entry, cell.strategy)] = cell
    if len(sizes) != 1:
        raise SystemExit(f"cannot merge runs of different sizes: {sorted(sizes)}")
    ((seeds, schedules),) = sizes
    ran = {entry for entry, _ in cells}
    skipped = {k: v for k, v in skipped.items() if k not in ran}
    order = {e.id: i for i, e in enumerate(ENTRIES)}
    ordered = sorted(cells.values(), key=lambda c: (order.get(c.entry, len(order)), c.entry))
    text = markdown(ordered, skipped, seeds, schedules)
    print(text)
    if md_out:
        with open(md_out, "w") as fh:
            fh.write(text)
    if json_out:
        with open(json_out, "w") as fh:
            json.dump(
                {
                    "seeds": seeds,
                    "schedules": schedules,
                    "cells": [asdict(c) for c in ordered],
                    "skipped": skipped,
                },
                fh,
                indent=1,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
