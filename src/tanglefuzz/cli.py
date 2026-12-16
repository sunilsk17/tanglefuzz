"""Command-line entry point.

tanglefuzz run module:program [--strategy pos] [--schedules 500] [--seed 0] [--shrink]
tanglefuzz replay runs/failure-pos-3.json [--target module:program]
tanglefuzz shrink runs/failure-pos-3.json [-o shrunk.json]
tanglefuzz repro runs/failure-pos-3.json -o repro_lost_update.py
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from tanglefuzz._version import __version__
from tanglefuzz.checkers import ALL_CHECKS, DEFAULT_CHECKS, Checker
from tanglefuzz.explore import explore, load_schedule, replay, resolve_target
from tanglefuzz.shrink import result_from_file, shrink, write_repro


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
    run.add_argument("--shrink", action="store_true", help="shrink each failure before saving")
    run.add_argument("--block-timeout", type=float, default=10.0, help="thread mode only")

    rep = sub.add_parser("replay", help="replay a saved schedule")
    rep.add_argument("schedule", type=Path)
    rep.add_argument("--target", help="override the target stored in the schedule file")
    rep.add_argument("--check-order", action="store_true")

    shr = sub.add_parser("shrink", help="minimise the preemptions of a saved failure")
    shr.add_argument("schedule", type=Path)
    shr.add_argument("-o", "--out", type=Path, help="default: <schedule>.shrunk.json")
    shr.add_argument("--target")
    shr.add_argument("--check-order", action="store_true")
    shr.add_argument("--max-runs", type=int, default=200)

    rpo = sub.add_parser("repro", help="write a single-file replay script for a schedule")
    rpo.add_argument("schedule", type=Path)
    rpo.add_argument("-o", "--out", type=Path, required=True)
    rpo.add_argument("--target")
    return parser


def _checks(
    args: argparse.Namespace, options: dict[str, object] | None = None
) -> tuple[Checker, ...]:
    if getattr(args, "check_order", False) or (options or {}).get("checks") == "all":
        return ALL_CHECKS
    return DEFAULT_CHECKS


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
        checks=_checks(args),
        max_steps=args.max_steps,
        stop_after=None if args.all_failures else 1,
        block_timeout=args.block_timeout,
        **options,
    )
    print(report.summary())
    for i, failure in enumerate(report.failures):
        failure.target = args.target
        if args.check_order:
            failure.options["checks"] = "all"
        if args.shrink:
            shrunk = shrink(
                program,
                failure,
                checks=_checks(args),
                max_steps=args.max_steps,
                block_timeout=args.block_timeout,
            )
            print(shrunk.summary())
            failure = shrunk.result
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
        checks=_checks(args, data.get("options")),
    )
    print(result.describe())
    return 1 if result.failed else 0


def _shrink(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(Path.cwd()))
    data = load_schedule(args.schedule)
    failure = result_from_file(data)
    target = args.target or failure.target
    if not target:
        print("schedule file has no target; pass --target module:function", file=sys.stderr)
        return 2
    failure.target = target
    shrunk = shrink(
        resolve_target(target),
        failure,
        checks=_checks(args, failure.options),
        max_runs=args.max_runs,
    )
    out = args.out or args.schedule.with_suffix(".shrunk.json")
    shrunk.result.save(out)
    print(shrunk.summary())
    print(shrunk.result.describe())
    print(f"saved {out}")
    return 1 if shrunk.result.failed else 0


def _repro(args: argparse.Namespace) -> int:
    failure = result_from_file(load_schedule(args.schedule))
    path = write_repro(failure, args.out, target=args.target)
    print(f"wrote {path}; run it from the project root: python {path}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return _run(args)
    if args.command == "replay":
        return _replay(args)
    if args.command == "shrink":
        return _shrink(args)
    if args.command == "repro":
        return _repro(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
