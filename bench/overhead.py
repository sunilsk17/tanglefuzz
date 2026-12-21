"""RQ4: what does one controlled schedule cost compared with a stock run?

For each entry's bug program, times ``--runs`` stock runs (the program on a plain
``asyncio.run`` or called directly, where every gate is a no-op) against ``--runs``
controlled schedules under POS with all checks, and counts scheduling steps per
schedule. Entries whose stock run sleeps on real time (retries, latencies) are skipped:
under tanglefuzz those sleeps are virtual, which would flatter the ratio.

Usage::

    python -m bench.overhead [--runs 20] [--markdown out.md]
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import random
import statistics
import sys
import time
from collections.abc import Sequence
from typing import Any

import tanglefuzz as tf
from tanglefuzz import checkers
from tanglefuzz.controller import ControllerBase
from tanglefuzz.explore import Env

from .evaluate import load
from .registry import ENTRIES

# Entries whose stock run waits on real time: retries and latencies, a one-second grace
# period, or a 30-second wait for an answer the bug never sends.
REAL_SLEEPS = {
    "core-retry-double-charge",
    "core-approval-race",
    "lg-toolnode-order-latency",
    "oa-timeout-lost-effect",
    "mcp-progress-after-result",
    "mcp-progress-legacy-client",
    "mcp-cancel-other-id",
    "mcp-reused-id-http",
}


class _Recorder(ControllerBase):
    """Records like a run but never schedules: gates are no-ops outside a run."""

    def task_name(self) -> str:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        return task.get_name() if task is not None else "main"


def stock_run(program: Any) -> float:
    env = Env(_Recorder(tf.Fifo()), random.Random(0))
    started = time.perf_counter()
    try:
        if inspect.iscoroutinefunction(program):
            asyncio.run(program(env))
        else:
            program(env)
    except Exception:
        # A bug program may crash on the stock schedule (that can be its bug). The run
        # still counts; ending early only makes the stock time, and so the ratio, smaller.
        pass
    return time.perf_counter() - started


def controlled_run(program: Any, seed: int, block_timeout: float) -> tuple[float, int]:
    started = time.perf_counter()
    result = tf.run_schedule(
        program, tf.POS(), seed=seed, checks=checkers.ALL_CHECKS, block_timeout=block_timeout
    )
    return time.perf_counter() - started, len(result.choices)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bench.overhead", description=__doc__)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--only", default="")
    parser.add_argument("--markdown", dest="md_out")
    args = parser.parse_args(argv)
    rows = []
    for entry in ENTRIES:
        if not entry.id.startswith(args.only) or entry.id in REAL_SLEEPS:
            continue
        try:
            program = load(entry.bug)
        except ImportError as exc:
            print(f"skip {entry.id}: {exc}", file=sys.stderr)
            continue
        stock_run(program)  # warm up imports and caches
        stock = [stock_run(program) for _ in range(args.runs)]
        controlled = [
            controlled_run(program, seed, entry.block_timeout or 10.0) for seed in range(args.runs)
        ]
        s = statistics.median(stock)
        c = statistics.median(t for t, _ in controlled)
        steps = statistics.median(n for _, n in controlled)
        rows.append((entry.id, s * 1e3, c * 1e3, c / s, steps))
        print(f"{entry.id:28} stock {s * 1e3:7.2f} ms  controlled {c * 1e3:7.2f} ms  "
              f"x{c / s:5.1f}  steps {steps:g}", file=sys.stderr)  # fmt: skip
    lines = [
        f"Median of {args.runs} runs each; controlled = one POS schedule with all checks.",
        "",
        "| entry | stock (ms) | controlled (ms) | ratio | steps |",
        "|---|---|---|---|---|",
        *(f"| {e} | {s:.2f} | {c:.2f} | {r:.1f}x | {n:g} |" for e, s, c, r, n in rows),
    ]
    if rows:
        ratios = [r for *_, r, _ in rows]
        lines += [
            "",
            f"Median ratio {statistics.median(ratios):.1f}x "
            f"(range {min(ratios):.1f}x to {max(ratios):.1f}x) over {len(rows)} entries.",
        ]
    text = "\n".join(lines) + "\n"
    print(text)
    if args.md_out:
        with open(args.md_out, "w") as fh:
            fh.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
