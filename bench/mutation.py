"""Concurrency mutation analysis: how sensitive are the checkers?

Takes the fixed twins of AgentSCTBench, applies the race-injecting operators of
:mod:`tanglefuzz.mutate` (one edit per mutant), and explores every mutant with the stock
order (``fifo``, one schedule), ``pos`` (``--seeds`` explorations of ``--schedules``)
and ``dpor`` (one exploration of ``--dpor-schedules``; it ignores the seed). The checks
are the entry's (``bench.evaluate``: the default checkers, plus the A6 tool-order check
for entries whose tool calls are order-dependent) and, unless ``--no-outcome``, the
outcome oracle. Each mutant ends up:

* **killed**: some schedule shows a violation (the kinds say which checker family);
* **equivalent**: no violation, and ``dpor`` exhausted the schedule space (relative to
  its independence model, so no schedule in that model can kill it);
* **survived**: no violation within the budget, space not exhausted;
* **invalid**: the mutant does not load, or every schedule crashes with the same
  program error (``NameError``, ``TypeError``...), which is a broken mutant, not a race.

The ``DropTransaction`` operator is a control: it changes only what the checkers see.

Usage::

    python -m bench.mutation [--only core-] [--operators RemoveLock,SplitRMW] \
        [--seeds 3] [--schedules 50] [--dpor-schedules 200] [--jobs 4] \
        [--json bench/results/mutation.json] [--markdown bench/results/mutation.md]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import statistics
import sys
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import tanglefuzz as tf
from tanglefuzz import mutate

from .evaluate import _checks
from .registry import ENTRIES, Entry

PROGRAM_ERRORS = (
    "NameError",
    "UnboundLocalError",
    "TypeError",
    "AttributeError",
    "ImportError",
    "ModuleNotFoundError",
    "SyntaxError",
)

FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("serializability", ("G0", "G1", "G-", "G2", "cycle")),
    ("stale-read", ("stale-read",)),
    ("effect-ledger", ("duplicate-effect", "lost-effect", "phantom-record", "duplicate-record")),
    ("tool-order", ("A6",)),
    ("protocol", ("approval-", "budget-", "tenant-", "rpc-", "session-", "cancel-", "protocol-")),
    ("outcome", ("outcome-",)),
    ("invariant", ("invariant",)),
    ("crash", ("crash", "thread-crash")),
    ("liveness", ("deadlock", "steplimitexceeded", "blockedoutsidecontrol")),
)
FAMILY_NAMES = [name for name, _ in FAMILIES]


def family(kind: str) -> str:
    for name, prefixes in FAMILIES:
        if any(kind.startswith(p) for p in prefixes):
            return name
    return "other"


@dataclass
class StrategyRun:
    strategy: str
    schedules: int = 0
    failing: int = 0
    kinds: dict[str, int] = field(default_factory=dict)
    first: int | None = None  # 1-based index of the first failing schedule
    exhausted: bool = False
    crashes: list[str] = field(default_factory=list)  # distinct crash signatures

    @property
    def killed(self) -> bool:
        return self.failing > 0


@dataclass
class MutantResult:
    id: str
    entry: str
    framework: str
    operator: str
    control: bool
    function: str
    lineno: int
    before: str
    after: str
    status: str = ""  # killed | survived | equivalent | invalid
    reason: str = ""
    runs: list[StrategyRun] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def kinds(self) -> set[str]:
        return {k for r in self.runs for k in r.kinds}

    @property
    def families(self) -> set[str]:
        return {family(k) for k in self.kinds}

    def killed_by(self, strategy: str) -> bool:
        """Did ``strategy`` kill it (an invalid mutant counts as killed by nobody)?"""
        return self.status == "killed" and any(
            r.killed for r in self.runs if r.strategy == strategy
        )


@dataclass
class Config:
    seeds: int = 3
    schedules: int = 50
    dpor_schedules: int = 200
    outcome: bool = True


def _crash_signature(result: tf.ScheduleResult) -> str | None:
    for v in result.violations:
        if v.kind == "crash":
            return v.message
        if v.kind == "thread-crash":  # "uncaught in thread NAME: Type: message"
            return v.message.split(": ", 1)[-1]
    return None


def _run(program: Any, entry: Entry, strategy: str, schedules: int, seed: int, config: Config,
         into: StrategyRun) -> None:  # fmt: skip
    report = tf.explore(
        program,
        strategy=strategy,
        schedules=schedules,
        seed=seed,
        checks=_checks(entry),
        stop_after=None,
        verify=False,
        block_timeout=entry.block_timeout or 10.0,
        outcome_check=config.outcome,
    )
    into.schedules += report.schedules_run
    into.exhausted = into.exhausted or report.exhausted
    for failure in report.failures:
        into.failing += 1
        index = failure.seed - seed + 1
        if into.first is None:
            into.first = index
        for kind in {v.kind for v in failure.violations}:
            into.kinds[kind] = into.kinds.get(kind, 0) + 1
        signature = _crash_signature(failure)
        if signature is not None and signature not in into.crashes:
            into.crashes.append(signature)


def explore_program(program: Any, entry: Entry, config: Config) -> list[StrategyRun]:
    fifo, pos, dpor = StrategyRun("fifo"), StrategyRun("pos"), StrategyRun("dpor")
    _run(program, entry, "fifo", 1, 0, config, fifo)
    for s in range(config.seeds):
        _run(program, entry, "pos", config.schedules, s * 100_000, config, pos)
    _run(program, entry, "dpor", config.dpor_schedules, 0, config, dpor)
    return [fifo, pos, dpor]


def classify(runs: Sequence[StrategyRun]) -> tuple[str, str]:
    total = sum(r.schedules for r in runs)
    failing = sum(r.failing for r in runs)
    crashes = {c for r in runs for c in r.crashes}
    if failing == total and len(crashes) == 1:
        (crash,) = crashes
        if crash.split(":", 1)[0] in PROGRAM_ERRORS:
            return "invalid", f"every schedule raises {crash}"
    if failing:
        return "killed", ""
    if any(r.exhausted for r in runs if r.strategy == "dpor"):
        return "equivalent", "dpor exhausted the schedule space without a violation"
    return "survived", ""


def evaluate_mutant(m: mutate.Mutant, entry: Entry, config: Config) -> MutantResult:
    result = MutantResult(
        id=m.id,
        entry=entry.id,
        framework=entry.framework,
        operator=m.operator,
        control=m.control,
        function=m.site.function,
        lineno=m.site.lineno,
        before=m.site.before,
        after=m.site.after,
    )
    started = time.perf_counter()
    try:
        program = m.load()
    except Exception as exc:
        result.status, result.reason = "invalid", f"does not load: {type(exc).__name__}: {exc}"
        return result
    try:
        result.runs = explore_program(program, entry, config)
    finally:
        m.unload()
        from tanglefuzz.serial import clear_cache

        clear_cache()
    result.status, result.reason = classify(result.runs)
    result.seconds = time.perf_counter() - started
    return result


# ---------------------------------------------------------------------------
# Selecting twins


MODULES = {
    "core": "asyncio",
    "langgraph": "langgraph",
    "openai-agents": "agents",
    "agent-framework": "agent_framework",
    "crewai": "crewai",
    "adk": "google.adk",
    "mem0": "mem0",
    "mcp": "mcp",
}


def twin_mutants(
    entry: Entry, operators: Sequence[mutate.Operator]
) -> tuple[list[mutate.Mutant], str | None]:
    """The mutants of ``entry``'s twin, or a reason it was skipped."""
    assert entry.twin is not None
    if importlib.util.find_spec(MODULES[entry.framework]) is None:
        return [], f"{MODULES[entry.framework]} not installed"
    module, _, function = entry.twin.partition(":")
    spec = importlib.util.find_spec(module)
    assert spec is not None
    assert spec.origin is not None
    source = Path(spec.origin).read_text()
    found = mutate.mutants(source, module, function, operators)
    if not found:
        return [], "no operator applies"
    return found, None


def baseline(entry: Entry, config: Config) -> list[StrategyRun]:
    """The unmutated twin under the same exploration: it must not fail."""
    assert entry.twin is not None
    module, _, function = entry.twin.partition(":")
    spec = importlib.util.find_spec(module)
    assert spec is not None
    assert spec.origin is not None
    loaded = mutate.load_module(Path(spec.origin).read_text(), module, tag="baseline")
    try:
        return explore_program(getattr(loaded, function), entry, config)
    finally:
        sys.modules.pop(loaded.__name__, None)


def _quiet() -> None:
    logging.disable(logging.WARNING)  # mem0 and FAISS log every insert


def _job(args: tuple[str, int, Config, tuple[str, ...]]) -> MutantResult:
    _quiet()
    entry_id, index, config, names = args
    entry = next(e for e in ENTRIES if e.id == entry_id)
    found, _ = twin_mutants(entry, [mutate.operator(n) for n in names])
    return evaluate_mutant(found[index], entry, config)


def _baseline_job(args: tuple[str, Config]) -> tuple[str, list[StrategyRun]]:
    _quiet()
    entry_id, config = args
    entry = next(e for e in ENTRIES if e.id == entry_id)
    return entry_id, baseline(entry, config)


# ---------------------------------------------------------------------------
# Reports


def _pct(n: int, d: int) -> str:
    return f"{n / d:.0%}" if d else "-"


def score(results: Sequence[MutantResult]) -> tuple[int, int, int, int, int]:
    """(killed, survived, equivalent, invalid, total)."""
    c = Counter(r.status for r in results)
    return c["killed"], c["survived"], c["equivalent"], c["invalid"], len(results)


def markdown(data: dict[str, Any], results: Sequence[MutantResult]) -> str:
    cfg = data["config"]
    real = [r for r in results if not r.control]
    control = [r for r in results if r.control]
    lines = [
        "# Concurrency mutation analysis",
        "",
        f"Generated by `python -m bench.mutation` ({data['seconds']:.0f} s). Each mutant: "
        f"FIFO (1 schedule), POS ({cfg['seeds']} x {cfg['schedules']} schedules), dpor "
        f"(up to {cfg['dpor_schedules']} schedules, stops when exhausted); the entry's checkers"
        + (" and the outcome oracle" if cfg["outcome"] else "")
        + ". Design and threats: `docs/features/mutation.md`.",
        "",
        "Statuses: **killed** (some schedule shows a violation), **equivalent** (no "
        "violation and dpor exhausted the schedule space), **survived** (no violation, "
        "space not exhausted), **invalid** (does not load, or every schedule raises the "
        "same program error). Score = killed / (killed + survived); raw score = killed / "
        "(all valid mutants, equivalent ones included).",
        "",
        "## Overview",
        "",
    ]
    k, s, e, i, n = score(real)
    lines += [
        f"- Twins considered: {len(data['twins'])}; with at least one mutant: "
        f"{sum(1 for t in data['twins'].values() if t['mutants'])}.",
        "- Skipped: "
        + (
            "; ".join(f"{tid} ({t['skipped']})" for tid, t in data["twins"].items() if t["skipped"])
            or "none"
        )
        + ".",
        f"- Mutants (excluding the control): {n}: {k} killed, {s} survived, {e} "
        f"equivalent, {i} invalid. Score {_pct(k, k + s)}, raw score {_pct(k, k + s + e)}.",
        f"- Killed already by the stock FIFO schedule (no search needed): "
        f"{sum(1 for r in real if r.killed_by('fifo'))} of {k}; killed only by search "
        f"(POS or dpor, not FIFO): {k - sum(1 for r in real if r.killed_by('fifo'))}.",
        "- Baseline (unmutated twins) failures: "
        + (", ".join(t for t, v in data["twins"].items() if v.get("baseline_failing")) or "none")
        + ".",
        "",
        "## Per operator",
        "",
        "| operator | mutants | killed | survived | equivalent | invalid | score | raw score "
        "| killed by FIFO | killed by POS | killed by dpor |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for op in mutate.OPERATORS:
        rs = [r for r in results if r.operator == op.name]
        k, s, e, i, n = score(rs)
        name = f"{op.name} (control)" if op.control else op.name
        if not rs:
            lines.append(f"| {name} | 0 | - | - | - | - | - | - | - | - | - |")
            continue
        lines.append(
            f"| {name} | {n} | {k} | {s} | {e} | {i} | {_pct(k, k + s)} | {_pct(k, k + s + e)} "
            f"| {sum(r.killed_by('fifo') for r in rs)} | {sum(r.killed_by('pos') for r in rs)} "
            f"| {sum(r.killed_by('dpor') for r in rs)} |"
        )
    lines += [
        "",
        "## Operator x checker family",
        "",
        "Killed mutants in which each checker family reported at least one violation (a "
        "mutant can count in several). *only inv.*: killed mutants whose only violations "
        "are user invariants, i.e. no built-in checker saw them.",
        "",
    ]
    used = [f for f in [*FAMILY_NAMES, "other"] if any(f in r.families for r in results)]
    lines += [
        "| operator | killed | " + " | ".join(used) + " | only inv. |",
        "|---|---|" + "---|" * (len(used) + 1),
    ]
    for op in mutate.OPERATORS:
        rs = [r for r in results if r.operator == op.name and r.status == "killed"]
        if not rs:
            continue
        cells = [str(sum(f in r.families for r in rs)) for f in used]
        only = sum(r.families == {"invariant"} for r in rs)
        name = f"{op.name} (control)" if op.control else op.name
        lines.append(f"| {name} | {len(rs)} | " + " | ".join(cells) + f" | {only} |")
    killed = [r for r in real if r.status == "killed"]
    cells = [str(sum(f in r.families for r in killed)) for f in used]
    only = sum(r.families == {"invariant"} for r in killed)
    lines.append(f"| **all (no control)** | {len(killed)} | " + " | ".join(cells) + f" | {only} |")
    lines += [
        "",
        "## Per twin",
        "",
        "| twin | framework | mutants | killed | survived | equivalent | invalid | score |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for tid, t in data["twins"].items():
        rs = [r for r in real if r.entry == tid]
        if not rs:
            continue
        k, s, e, i, n = score(rs)
        lines.append(
            f"| {tid} | {t['framework']} | {n} | {k} | {s} | {e} | {i} | {_pct(k, k + s)} |"
        )
    by_fw: dict[str, list[MutantResult]] = {}
    for r in real:
        by_fw.setdefault(r.framework, []).append(r)
    lines += ["", "| framework | mutants | killed | survived | equivalent | invalid | score |"]
    lines += ["|---|---|---|---|---|---|---|"]
    for fw, rs in by_fw.items():
        k, s, e, i, n = score(rs)
        lines.append(f"| {fw} | {n} | {k} | {s} | {e} | {i} | {_pct(k, k + s)} |")
    firsts = [
        r2.first for r in killed for r2 in r.runs if r2.strategy == "pos" and r2.first is not None
    ]
    if firsts:
        lines += [
            "",
            f"POS kills {sum(r.killed_by('pos') for r in killed)} of {len(killed)} killed "
            f"mutants; mean schedule of the first kill (first exploration that kills): "
            f"{statistics.mean(firsts):.1f}. dpor kills {sum(r.killed_by('dpor') for r in killed)}"
            f" and exhausts the space for "
            f"{sum(1 for r in real for x in r.runs if x.strategy == 'dpor' and x.exhausted)} "
            f"of {len(real)} mutants.",
            "",
        ]
    if lines[-1]:
        lines.append("")
    lines += ["## Control: DropTransaction", ""]
    if control:
        k, s, e, i, n = score(control)
        lines.append(
            f"{n} mutants that drop only a `tf.transaction` block (the program runs the same "
            f"code): {k} killed, {s} survived, {e} equivalent, {i} invalid. A kill here would "
            "be a false alarm."
        )
        for r in control:
            if r.status == "killed":
                lines.append(f"- {r.id}: {', '.join(sorted(r.kinds))}")
    else:
        lines.append("Not run.")
    lines += ["", "## Mutants not killed", ""]
    lines += ["| mutant | status | where | edit |", "|---|---|---|---|"]
    for r in real:
        if r.status in ("survived", "equivalent"):
            edit = r.after.replace("\n", " / ").replace("|", "\\|")
            if len(edit) > 90:
                edit = edit[:87] + "..."
            lines.append(f"| {r.id} | {r.status} | {r.function}:{r.lineno} | `{edit}` |")
    invalid = [r for r in results if r.status == "invalid"]
    if invalid:
        lines += ["", "## Invalid mutants", ""]
        lines += [f"- {r.id}: {r.reason}" for r in invalid]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Main


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bench.mutation", description=__doc__)
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--schedules", type=int, default=50)
    parser.add_argument("--dpor-schedules", type=int, default=200)
    parser.add_argument("--only", default="", help="twins whose entry id starts with this")
    parser.add_argument("--operators", default=",".join(op.name for op in mutate.OPERATORS))
    parser.add_argument("--no-outcome", action="store_true", help="skip the outcome oracle")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--list", action="store_true", help="list the mutants and exit")
    parser.add_argument("--json", dest="json_out")
    parser.add_argument("--markdown", dest="md_out")
    args = parser.parse_args(argv)
    config = Config(args.seeds, args.schedules, args.dpor_schedules, not args.no_outcome)
    names = tuple(n for n in args.operators.split(",") if n)
    known = {op.name for op in mutate.OPERATORS}
    unknown = [n for n in names if n not in known]
    if unknown:
        parser.error(f"unknown operator(s) {', '.join(unknown)}; known: {', '.join(sorted(known))}")
    operators = [mutate.operator(n) for n in names]

    started = time.perf_counter()
    twins: dict[str, dict[str, Any]] = {}
    jobs: list[tuple[str, int, Config, tuple[str, ...]]] = []
    for entry in ENTRIES:
        if entry.twin is None or not entry.id.startswith(args.only):
            continue
        found, skipped = twin_mutants(entry, operators)
        twins[entry.id] = {
            "framework": entry.framework,
            "twin": entry.twin,
            "mutants": len(found),
            "skipped": skipped,
            "operators": dict(Counter(m.operator for m in found)),
        }
        if args.list:
            for m in found:
                after = m.site.after.replace("\n", " / ")
                print(f"{m.id:45} {m.site.function}:{m.site.lineno}  {after[:80]}")
        jobs.extend((entry.id, k, config, names) for k in range(len(found)))
    if not twins:
        parser.error(f"--only {args.only!r} matches no twin")
    if args.list:
        return 0

    with_mutants = [tid for tid, t in twins.items() if t["mutants"]]
    print(f"{len(jobs)} mutants of {len(with_mutants)} twins", file=sys.stderr)
    results: list[MutantResult] = []
    baselines: dict[str, list[StrategyRun]] = {}
    pool = ProcessPoolExecutor(args.jobs) if args.jobs > 1 else None
    try:
        base_iter = (
            pool.map(_baseline_job, [(t, config) for t in with_mutants])
            if pool
            else map(_baseline_job, [(t, config) for t in with_mutants])
        )
        for tid, runs in base_iter:
            baselines[tid] = runs
            bad = sum(r.failing for r in runs)
            twins[tid]["baseline_failing"] = bad
            twins[tid]["baseline_kinds"] = sorted({k for r in runs for k in r.kinds})
            if bad:
                print(f"baseline {tid}: {bad} failing schedules", file=sys.stderr)
        mapped = pool.map(_job, jobs) if pool else map(_job, jobs)
        for r in mapped:
            results.append(r)
            print(
                f"{r.id:45} {r.status:10} {','.join(sorted(r.families)) or '-':30} "
                f"({r.seconds:.1f}s)",
                file=sys.stderr,
            )
    finally:
        if pool:
            pool.shutdown()
    data: dict[str, Any] = {
        "config": asdict(config),
        "operators": {op.name: op.description for op in mutate.OPERATORS},
        "seconds": time.perf_counter() - started,
        "twins": twins,
        "mutants": [
            {**asdict(r), "kinds": sorted(r.kinds), "families": sorted(r.families)} for r in results
        ],
    }
    text = markdown(data, results)
    print(text)
    if args.md_out:
        Path(args.md_out).write_text(text)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(data, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
