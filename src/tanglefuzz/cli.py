"""Command-line entry point.

tanglefuzz run module:program [--strategy pos] [--schedules 500] [--seed 0] [--out runs/]
tanglefuzz replay runs/failure-0.json [--target module:program]
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from tanglefuzz._version import __version__
from tanglefuzz.checkers import ALL_CHECKS, DEFAULT_CHECKS
from tanglefuzz.explore import explore, load_schedule, replay, resolve_target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tanglefuzz",
        description="Find concurrency bugs in multi-agent AI frameworks.",
    )
    parser.add_argument("--version", action="version", version=f"tanglefuzz {__version__}")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="explore schedules of a program")
    run.add_argument("target", help="module:function, an async function taking an Env")
    run.add_argument("--strategy", default="pos", choices=["fifo", "random", "pct", "pos"])
    run.add_argument("--schedules", type=int, default=100)
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--depth", type=int, default=None, help="PCT depth")
    run.add_argument("--max-steps", type=int, default=10_000)
    run.add_argument("--all-failures", action="store_true", help="do not stop at the first")
    run.add_argument("--check-order", action="store_true", help="also check tool-effect order")
    run.add_argument("--out", type=Path, default=Path("runs"), help="where schedule files go")

    rep = sub.add_parser("replay", help="replay a saved schedule")
    rep.add_argument("schedule", type=Path)
    rep.add_argument("--target", help="override the target stored in the schedule file")
    rep.add_argument("--check-order", action="store_true")
    return parser


def _run(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(Path.cwd()))
    program = resolve_target(args.target)
    options = {}
    if args.strategy == "pct" and args.depth is not None:
        options["depth"] = args.depth
    report = explore(
        program,
        strategy=args.strategy,
        schedules=args.schedules,
        seed=args.seed,
        checks=ALL_CHECKS if args.check_order else DEFAULT_CHECKS,
        max_steps=args.max_steps,
        stop_after=None if args.all_failures else 1,
        **options,
    )
    print(report.summary())
    for i, failure in enumerate(report.failures):
        failure.target = args.target
        path = failure.save(args.out / f"failure-{failure.strategy}-{failure.seed}.json")
        if i == 0:
            print(failure.describe())
        flag = "" if failure.deterministic is not False else "  (NOT deterministic on replay)"
        print(f"saved {path}{flag}")
    return 0 if report.ok else 1


def _replay(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(Path.cwd()))
    data = load_schedule(args.schedule)
    target = args.target or data.get("target")
    if not target:
        print("schedule file has no target; pass --target module:function", file=sys.stderr)
        return 2
    result = replay(
        resolve_target(target),
        data["choices"],
        seed=data.get("seed", 0),
        checks=ALL_CHECKS if args.check_order else DEFAULT_CHECKS,
    )
    print(result.describe())
    return 1 if result.failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return _run(args)
    if args.command == "replay":
        return _replay(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
