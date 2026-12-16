"""Evaluate the outcome-serializability oracle on AgentSCTBench (docs/features/outcome-oracle.md).

For every entry whose programs declare an outcome (``env.outcome``), runs ``--seeds``
explorations of ``--schedules`` schedules with the oracle as the *only* check (no
DSG, stale-read, tool-order or ledger checkers and no invariants count), and reports:

* found: explorations in which some schedule is ``outcome-not-serializable``;
* checkers: the same for the entry's own checkers (its registry kinds), for comparison;
* twin FP: twin schedules the oracle flags (any violation kind);
* the serial reference: units, serial orders run, distinct serial outcomes, and the
  serial runs that had to resume a blocked unit.

Usage::

    PYTHONPATH=. python -m bench.outcome_eval [--seeds 10] [--schedules 50] \
        [--strategy pos] [--only core-] [--markdown out.md]
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import tanglefuzz as tf
from tanglefuzz.serial import KIND, OutcomeOracle, clear_cache, declared_outcome

from .evaluate import _checks, load
from .registry import ENTRIES, Entry


@dataclass
class Row:
    entry: str
    units: int
    orders: str
    serial_outcomes: int
    resumed: int
    found: int
    checkers_found: int
    explorations: int
    twin_fp: int | None
    twin_schedules: int
    seconds: float


def derived(program: Any) -> Any:
    """``program`` plus a derived outcome, for entries that declare none: the last
    recorded value of every state key, the multiset of committed tool names and the
    persisted record ids. Values JSON cannot hold count by type name only, so object
    identities do not leak into the outcome."""
    import inspect

    def outcome(env: tf.Env) -> dict[str, Any]:
        state: dict[str, Any] = {}
        tools: list[str] = []
        persisted: list[str] = []
        for op in env.history:
            if op.f == "write" and op.key is not None:
                state[op.key] = _plain(op.value)
            elif op.f == "tool" and op.type is tf.OpType.OK and isinstance(op.value, dict):
                tools.append(str(op.value.get("name")))
            elif op.f == "persist" and op.key is not None:
                persisted.append(op.key)
        return {"state": state, "tools": sorted(tools), "persisted": sorted(persisted)}

    if inspect.iscoroutinefunction(program):

        async def run_async(env: tf.Env) -> None:
            await program(env)
            env.outcome(outcome(env))

        return run_async

    def run_sync(env: tf.Env) -> None:
        program(env)
        env.outcome(outcome(env))

    return run_sync


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    return f"<{type(value).__name__}>"


def _declares_outcome(program: Any, timeout: float) -> bool:
    result = tf.run_schedule(program, tf.Fifo(), seed=0, checks=(), block_timeout=timeout)
    return declared_outcome(result.history) is not None


def evaluate_entry(
    entry: Entry,
    *,
    seeds: int,
    schedules: int,
    strategy: str,
    derive: bool = False,
    max_orders: int = 720,
) -> Row | None:
    bug = load(entry.bug)
    timeout = entry.block_timeout or 10.0
    twin = load(entry.twin) if entry.twin else None
    if not _declares_outcome(bug, timeout):
        if not derive:
            return None
        bug = derived(bug)
        twin = derived(twin) if twin is not None else None
    clear_cache()
    started = time.perf_counter()
    oracle = OutcomeOracle(bug, block_timeout=timeout, max_orders=max_orders)
    ref = oracle.reference(0)
    found = checkers_found = 0
    twin_fp = 0
    for s in range(seeds):
        base = s * 100_000

        def run(program: Any, checks: Any, outcome: Any) -> tf.Report:
            return tf.explore(
                program,
                strategy=strategy,
                schedules=schedules,
                seed=base,  # noqa: B023 (used before the loop moves on)
                checks=checks,
                outcome_check=outcome,
                stop_after=None,
                verify=False,
                block_timeout=timeout,
            )

        report = run(bug, (), oracle)
        if any(v.kind == KIND for f in report.failures for v in f.violations):
            found += 1
        report = run(load(entry.bug), _checks(entry), False)
        if any({v.kind for v in f.violations} & entry.kinds for f in report.failures):
            checkers_found += 1
        if twin is not None:
            twin_oracle = OutcomeOracle(twin, block_timeout=timeout, max_orders=max_orders)
            twin_fp += len(run(twin, (), twin_oracle).failures)
    return Row(
        entry=entry.id,
        units=len(ref.units),
        orders=f"{ref.orders_run}/{ref.total_orders}",
        serial_outcomes=len(ref.distinct()),
        resumed=ref.interleaved,
        found=found,
        checkers_found=checkers_found,
        explorations=seeds,
        twin_fp=twin_fp if twin is not None else None,
        twin_schedules=seeds * schedules if twin is not None else 0,
        seconds=time.perf_counter() - started,
    )


def markdown(rows: Sequence[Row], skipped: Sequence[str], seeds: int, schedules: int) -> str:
    lines = [
        f"{seeds} explorations x {schedules} schedules per entry. Oracle only: no history "
        "checkers, no invariants.",
        "",
        "| entry | units | serial orders run | distinct serial outcomes | resumed runs | "
        "oracle found | checkers found | twin FP | seconds |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        fp = "no twin" if r.twin_fp is None else f"{r.twin_fp}/{r.twin_schedules}"
        lines.append(
            f"| {r.entry} | {r.units} | {r.orders} | {r.serial_outcomes} | {r.resumed} | "
            f"{r.found}/{r.explorations} | {r.checkers_found}/{r.explorations} | {fp} | "
            f"{r.seconds:.1f} |"
        )
    found = sum(r.found > 0 for r in rows)
    fps = sum(r.twin_fp or 0 for r in rows)
    fp_d = sum(r.twin_schedules for r in rows)
    lines += [
        "",
        f"Oracle found {found}/{len(rows)} bugs; twin false positives {fps}/{fp_d} schedules.",
    ]
    if skipped:
        lines += ["", "Skipped (no declared outcome or not importable): " + ", ".join(skipped)]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=10)
    parser.add_argument("--schedules", type=int, default=50)
    parser.add_argument("--strategy", default="pos")
    parser.add_argument("--only", default="")
    parser.add_argument("--markdown")
    parser.add_argument("--max-orders", type=int, default=720)
    parser.add_argument(
        "--derive", action="store_true", help="derive an outcome from the history if none"
    )
    args = parser.parse_args(argv)
    rows: list[Row] = []
    skipped: list[str] = []
    for entry in ENTRIES:
        if not entry.id.startswith(args.only):
            continue
        try:
            row = evaluate_entry(
                entry,
                seeds=args.seeds,
                schedules=args.schedules,
                strategy=args.strategy,
                derive=args.derive,
                max_orders=args.max_orders,
            )
        except ImportError:
            row = None
        if row is None:
            skipped.append(entry.id)
            continue
        rows.append(row)
        print(row, flush=True)
    text = markdown(rows, skipped, args.seeds, args.schedules)
    print(text)
    if args.markdown:
        with open(args.markdown, "w") as fh:
            fh.write(text)
    return 1 if any(r.twin_fp for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
