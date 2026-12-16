"""Replay every failing schedule of every entry and count how many replay identically
(same trace, same violation kinds).

Usage::

    python -m bench.determinism [--schedules 50] [--strategy pos]
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

import tanglefuzz as tf

from .evaluate import _checks, load
from .registry import ENTRIES


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bench.determinism", description=__doc__)
    parser.add_argument("--schedules", type=int, default=50)
    parser.add_argument("--strategy", default="pos")
    parser.add_argument("--only", default="")
    args = parser.parse_args(argv)
    total = same = 0
    for entry in ENTRIES:
        if not entry.id.startswith(args.only):
            continue
        try:
            program = load(entry.bug)
        except ImportError as exc:
            print(f"skip {entry.id}: {exc}", file=sys.stderr)
            continue
        report = tf.explore(
            program,
            strategy=args.strategy,
            schedules=args.schedules,
            checks=_checks(entry),
            stop_after=None,
            verify=True,
            block_timeout=entry.block_timeout or 10.0,
        )
        n = len(report.failures)
        ok = sum(f.deterministic is True for f in report.failures)
        total += n
        same += ok
        print(f"{entry.id:28} {ok}/{n} failing schedules replay identically")
    print(f"total: {same}/{total}")
    return 0 if same == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
