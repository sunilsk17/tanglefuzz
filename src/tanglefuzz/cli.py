"""Command-line entry point.

tanglefuzz run module:program [--strategy pos] [--schedules 500] [--seed 0] [--shrink]
tanglefuzz replay runs/failure-pos-3.json [--target module:program]
tanglefuzz shrink runs/failure-pos-3.json [-o shrunk.json]
tanglefuzz repro runs/failure-pos-3.json -o repro_lost_update.py
tanglefuzz predict module:program [--seed 0] [--max-replays N] [--out runs]

Exit codes: 0 no violation, 1 a violation was found (or replayed), 2 bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from tanglefuzz._version import __version__
from tanglefuzz.checkers import ALL_CHECKS, DEFAULT_CHECKS, Checker
from tanglefuzz.explore import (
    Program,
    ScheduleResult,
    explore,
    load_schedule,
    replay,
    resolve_target,
    with_outcome_check,
)
from tanglefuzz.shrink import result_from_file, shrink, write_repro

_OUTCOME_HELP = "also check the declared outcome against the serial outcomes (env.outcome)"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tanglefuzz",
        description="Find concurrency bugs in multi-agent AI frameworks.",
    )
    parser.add_argument("--version", action="version", version=f"tanglefuzz {__version__}")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="explore schedules of a program")
    run.add_argument(
        "target",
        help="module:function taking an Env (async def: asyncio mode; def: thread mode)",
    )
    run.add_argument(
        "--strategy",
        default="pos",
        choices=["fifo", "random", "pct", "pos", "dpor", "dfs", "cover"],
    )
    run.add_argument("--schedules", type=int, default=100)
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--depth", type=int, default=None, help="PCT depth")
    run.add_argument("--max-steps", type=int, default=10_000)
    run.add_argument("--all-failures", action="store_true", help="do not stop at the first")
    run.add_argument("--check-order", action="store_true", help="also check tool-effect order")
    run.add_argument("--outcome-check", action="store_true", help=_OUTCOME_HELP)
    run.add_argument("--out", type=Path, default=Path("runs"), help="where schedule files go")
    run.add_argument("--shrink", action="store_true", help="shrink each failure before saving")
    run.add_argument("--block-timeout", type=float, default=10.0, help="thread mode only")

    rep = sub.add_parser("replay", help="replay a saved schedule")
    rep.add_argument("schedule", type=Path)
    rep.add_argument("--target", help="override the target stored in the schedule file")
    rep.add_argument("--check-order", action="store_true")
    rep.add_argument("--outcome-check", action="store_true", help=_OUTCOME_HELP)
    rep.add_argument("--block-timeout", type=float, default=10.0, help="thread mode only")

    shr = sub.add_parser("shrink", help="minimise the preemptions of a saved failure")
    shr.add_argument("schedule", type=Path)
    shr.add_argument("-o", "--out", type=Path, help="default: <schedule>.shrunk.json")
    shr.add_argument("--target")
    shr.add_argument("--check-order", action="store_true")
    shr.add_argument("--outcome-check", action="store_true", help=_OUTCOME_HELP)
    shr.add_argument("--max-runs", type=int, default=200)
    shr.add_argument("--block-timeout", type=float, default=10.0, help="thread mode only")

    rpo = sub.add_parser("repro", help="write a single-file replay script for a schedule")
    rpo.add_argument("schedule", type=Path)
    rpo.add_argument("-o", "--out", type=Path, required=True)
    rpo.add_argument("--target")

    prd = sub.add_parser(
        "predict", help="predict races from one FIFO run and confirm each by a replay"
    )
    prd.add_argument("target", help="module:function taking an Env")
    prd.add_argument("--seed", type=int, default=0)
    prd.add_argument("--max-replays", type=int, default=None, help="default: all candidates")
    prd.add_argument("--max-steps", type=int, default=10_000)
    prd.add_argument("--check-order", action="store_true", help="also check tool-effect order")
    prd.add_argument("--outcome-check", action="store_true", help=_OUTCOME_HELP)
    prd.add_argument("--out", type=Path, default=Path("runs"), help="where schedule files go")
    prd.add_argument("--block-timeout", type=float, default=10.0, help="thread mode only")
    return parser


class UsageError(Exception):
    """A problem with the command line's inputs: reported in one line, exit code 2."""


def _target(target: str) -> Program:
    sys.path.insert(0, str(Path.cwd()))
    try:
        return resolve_target(target)
    except (ImportError, AttributeError, ValueError, TypeError) as exc:
        raise UsageError(f"cannot load target {target!r}: {exc}") from exc


def _schedule(path: Path) -> dict[str, Any]:
    try:
        data = load_schedule(path)
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc.strerror or exc}") from exc
    except json.JSONDecodeError as exc:
        raise UsageError(f"{path} is not a schedule file: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("choices"), list):
        raise UsageError(f"{path} is not a schedule file (no 'choices' list)")
    return data


def _save(result: ScheduleResult, path: Path) -> Path:
    try:
        return result.save(path)
    except OSError as exc:
        raise UsageError(f"cannot write {path}: {exc.strerror or exc}") from exc


def _checks(
    args: argparse.Namespace,
    options: dict[str, object] | None = None,
    program: Program | None = None,
) -> tuple[Checker, ...]:
    checks = DEFAULT_CHECKS
    if getattr(args, "check_order", False) or (options or {}).get("checks") == "all":
        checks = ALL_CHECKS
    outcome = getattr(args, "outcome_check", False) or bool((options or {}).get("outcome_check"))
    if program is not None and outcome:
        max_steps = getattr(args, "max_steps", 10_000)
        return with_outcome_check(program, checks, True, max_steps, args.block_timeout)
    return checks


def _run(args: argparse.Namespace) -> int:
    program = _target(args.target)
    options = {}
    if args.strategy == "pct" and args.depth is not None:
        options["depth"] = args.depth
    checks = _checks(args, program=program)
    report = explore(
        program,
        strategy=args.strategy,
        schedules=args.schedules,
        seed=args.seed,
        checks=checks,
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
        if args.outcome_check:
            failure.options["outcome_check"] = True
        if args.shrink:
            try:
                shrunk = shrink(
                    program,
                    failure,
                    checks=checks,
                    max_steps=args.max_steps,
                    block_timeout=args.block_timeout,
                )
            except ValueError as exc:
                print(f"not shrunk: {exc}")
            else:
                print(shrunk.summary())
                failure = shrunk.result
        path = _save(failure, args.out / f"failure-{failure.strategy}-{failure.seed}.json")
        if i == 0:
            print(failure.describe())
        flag = "" if failure.deterministic is not False else "  (NOT deterministic on replay)"
        print(f"saved {path}{flag}")
    return 0 if report.ok else 1


def _replay(args: argparse.Namespace) -> int:
    data = _schedule(args.schedule)
    target = args.target or data.get("target")
    if not target:
        print("schedule file has no target; pass --target module:function", file=sys.stderr)
        return 2
    program = _target(target)
    result = replay(
        program,
        data["choices"],
        seed=data.get("seed", 0),
        checks=_checks(args, data.get("options"), program),
        block_timeout=args.block_timeout,
    )
    print(result.describe())
    return 1 if result.failed else 0


def _shrink(args: argparse.Namespace) -> int:
    data = _schedule(args.schedule)
    failure = result_from_file(data)
    target = args.target or failure.target
    if not target:
        print("schedule file has no target; pass --target module:function", file=sys.stderr)
        return 2
    failure.target = target
    program = _target(target)
    try:
        shrunk = shrink(
            program,
            failure,
            checks=_checks(args, failure.options, program),
            max_runs=args.max_runs,
            block_timeout=args.block_timeout,
        )
    except ValueError as exc:
        raise UsageError(f"cannot shrink {args.schedule}: {exc}") from exc
    out = args.out or args.schedule.with_suffix(".shrunk.json")
    _save(shrunk.result, out)
    print(shrunk.summary())
    print(shrunk.result.describe())
    print(f"saved {out}")
    return 1 if shrunk.result.failed else 0


def _repro(args: argparse.Namespace) -> int:
    failure = result_from_file(_schedule(args.schedule))
    if not (args.target or failure.target):
        raise UsageError("schedule file has no target; pass --target module:function")
    try:
        path = write_repro(failure, args.out, target=args.target)
    except OSError as exc:
        raise UsageError(f"cannot write {args.out}: {exc.strerror or exc}") from exc
    print(f"wrote {path}; run it from the project root: python {path}")
    return 0


def _predict(args: argparse.Namespace) -> int:
    from tanglefuzz.predict import predict

    program = _target(args.target)
    report = predict(
        program,
        seed=args.seed,
        checks=_checks(args, program=program),
        max_replays=args.max_replays,
        max_steps=args.max_steps,
        block_timeout=args.block_timeout,
    )
    for confirmation in report.harmful:
        confirmation.result.target = args.target
        if args.check_order:
            confirmation.result.options["checks"] = "all"
        if args.outcome_check:
            confirmation.result.options["outcome_check"] = True
    try:
        report.save(args.out)
    except OSError as exc:
        raise UsageError(f"cannot write to {args.out}: {exc.strerror or exc}") from exc
    print(report.describe())
    if report.harmful:
        print(f"replay one with: tanglefuzz replay {report.harmful[0].path}")
    return 1 if report.harmful else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    commands = {
        "run": _run,
        "replay": _replay,
        "shrink": _shrink,
        "repro": _repro,
        "predict": _predict,
    }
    if args.command not in commands:
        parser.print_help()
        return 0
    try:
        return commands[args.command](args)
    except UsageError as exc:
        print(f"tanglefuzz {args.command}: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
