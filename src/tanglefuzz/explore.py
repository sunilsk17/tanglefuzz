"""Exploration: run a program under many schedules, check each history, replay failures.

A *program* is ``async def program(env: Env) -> None`` (asyncio mode) or a plain
``def program(env: Env) -> None`` (thread mode, see :mod:`tanglefuzz.threads`). It builds
whatever it tests (agents, graphs, tools) inside the call, so every schedule starts from
fresh state.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import inspect
import json
import random
import traceback
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tanglefuzz._version import __version__
from tanglefuzz.checkers import DEFAULT_CHECKS, Checker, Violation, run_checks
from tanglefuzz.controller import (
    Clock,
    ControlError,
    Controller,
    ControllerBase,
    TangleLoop,
    bind,
    deterministic_runtime,
    session,
    tenant,
    transaction,
    unbind,
)
from tanglefuzz.events import Event, History
from tanglefuzz.objects import Budget, SharedState
from tanglefuzz.search import Coverage, schedule_coverage
from tanglefuzz.strategies import Replay, ScheduleDiverged, Strategy, make_strategy
from tanglefuzz.threads import ThreadController, controlled_threading

if TYPE_CHECKING:
    from tanglefuzz.serial import OutcomeOracle

Program = Callable[["Env"], Awaitable[Any]] | Callable[["Env"], Any]


class Env:
    """What a program gets: the controller's recording API, a seeded RNG, shared-state
    factories, and a place to register checks and invariants."""

    def __init__(self, controller: ControllerBase, rng: random.Random, seed: int = 0) -> None:
        self.controller = controller
        self.rng = rng
        self.seed = seed
        self.checks: list[Checker] = []
        self.violations: list[Violation] = []

    @property
    def history(self) -> History:
        return self.controller.history

    def state(self, name: str = "state", initial: dict[str, Any] | None = None) -> SharedState:
        return SharedState(name, initial)

    def check(self, *checks: Checker) -> None:
        """Run these checkers on this schedule's history, in addition to the defaults."""
        self.checks.extend(checks)

    def invariant(self, condition: bool, message: str) -> None:
        """Record a user-level property violation if ``condition`` is false."""
        if not condition:
            self.violations.append(Violation("invariant", message))

    def budget(self, name: str, initial: float) -> Budget:
        """Declare a shared numeric budget checked by ``checkers.budget_invariant``."""
        return Budget(name, initial)

    def outcome(self, value: Any, name: str = "outcome") -> None:
        """Declare the run's observable outcome (or the field ``name`` of it) for the
        outcome-serializability oracle (``explore(..., outcome_check=True)``, see
        :mod:`tanglefuzz.serial`). The last value per name wins."""
        from tanglefuzz.serial import record_outcome

        record_outcome(self, name, value)

    def observe(self, name: str, value: Any) -> None:
        """Declare one named field of the run's outcome: ``env.outcome(value, name)``."""
        self.outcome(value, name)

    transaction = staticmethod(transaction)
    session = staticmethod(session)
    tenant = staticmethod(tenant)


@dataclass
class ScheduleResult:
    """The outcome of one schedule."""

    strategy: str
    seed: int
    choices: list[int]
    trace: list[Event]
    history: History
    violations: list[Violation]
    error: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    target: str | None = None
    deterministic: bool | None = None

    @property
    def failed(self) -> bool:
        return bool(self.violations)

    def signature(self) -> list[tuple[Any, ...]]:
        """What must match between a run and its replay."""
        events = [(e.id, e.task, e.kind.value, e.key) for e in self.trace]
        ops = [(o.process, o.type.value, o.f, o.key, o.write_id, o.txn) for o in self.history]
        return [*events, *ops]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tanglefuzz": __version__,
            "target": self.target,
            "strategy": self.strategy,
            "options": self.options,
            "seed": self.seed,
            "choices": self.choices,
            "violations": [v.to_dict() for v in self.violations],
            "error": self.error,
            "deterministic": self.deterministic,
            "trace": [
                {"id": e.id, "task": e.task, "kind": e.kind.value, "key": e.key} for e in self.trace
            ],
        }

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2) + "\n")
        return path

    def describe(self) -> str:
        lines = [f"schedule seed={self.seed} strategy={self.strategy}"]
        for v in self.violations:
            lines.append(f"  {v}")
        lines.append("  trace:")
        for e in self.trace:
            key = f" {e.key}" if e.key else ""
            lines.append(f"    #{e.id:<4} {e.task:<16} {e.kind.value}{key}")
        return "\n".join(lines)


@dataclass
class Report:
    """The outcome of an exploration."""

    strategy: str
    schedules_run: int
    failures: list[ScheduleResult]
    first_failure: int | None = None
    distinct_traces: int = 0
    exhausted: bool = False  # a systematic strategy explored its whole search space
    coverage: Coverage = field(default_factory=Coverage)

    @property
    def ok(self) -> bool:
        return not self.failures

    def summary(self) -> str:
        done = f"; exhausted after {self.schedules_run} schedules" if self.exhausted else ""
        if self.ok:
            return (
                f"{self.strategy}: no violations in {self.schedules_run} schedules "
                f"({self.distinct_traces} distinct){done}"
            )
        kinds = sorted({v.kind for f in self.failures for v in f.violations})
        return (
            f"{self.strategy}: {len(self.failures)} failing schedule(s) in "
            f"{self.schedules_run}; first at #{self.first_failure}; kinds: {', '.join(kinds)}"
            f"{done}"
        )


def target_name(program: Program) -> str | None:
    module = getattr(program, "__module__", None)
    qualname = getattr(program, "__qualname__", None)
    if module and qualname and "<" not in qualname:
        return f"{module}:{qualname}"
    return None


def run_schedule(
    program: Program,
    strategy: Strategy,
    *,
    seed: int,
    checks: Iterable[Checker] = DEFAULT_CHECKS,
    max_steps: int = 10_000,
    block_timeout: float = 10.0,
) -> ScheduleResult:
    """Run ``program`` once under ``strategy`` reset with ``seed``. An ``async`` program
    runs on the controlled event loop; a plain function runs in thread mode
    (:mod:`tanglefuzz.threads`), where ``block_timeout`` bounds how long a thread may
    block outside control."""
    strategy.reset(seed)
    threaded = not inspect.iscoroutinefunction(program)
    loop: TangleLoop | None = None
    controller: ControllerBase
    if threaded:
        controller = ThreadController(strategy, max_steps=max_steps, block_timeout=block_timeout)
        clock: Clock = controller
        token = None
    else:
        loop = TangleLoop()
        controller = clock = Controller(strategy, loop, max_steps=max_steps)
        token = bind(controller)
    error: str | None = None
    violations: list[Violation] = []
    env: Env | None = None
    try:
        with (
            deterministic_runtime(seed, clock) as rng,
            controlled_threading(controller)  # type: ignore[arg-type]
            if threaded
            else contextlib.nullcontext(),
        ):
            env = Env(controller, rng, seed)
            try:
                if isinstance(controller, ThreadController):
                    run_env = env
                    controller.drive(lambda: _run_sync(program, run_env))
                else:
                    assert loop is not None
                    loop.run_until_complete(controller.drive(program(env)))  # type: ignore[arg-type]
            except ControlError as exc:
                error = f"{type(exc).__name__}: {exc}"
                violations.append(Violation(type(exc).__name__.lower(), str(exc)))
            except ScheduleDiverged as exc:
                error = f"ScheduleDiverged: {exc}"
                violations.append(Violation("schedule-diverged", str(exc)))
            except (Exception, asyncio.CancelledError) as exc:
                # CancelledError: the main task was cancelled or awaited a cancelled task
                error = f"{type(exc).__name__}: {exc}"
                tb = "".join(traceback.format_exception(exc))
                violations.append(Violation("crash", error, details={"traceback": tb}))
    finally:
        if token is not None:
            unbind(token)
        if loop is not None:
            loop.close()
    if isinstance(controller, ThreadController):
        for name, thread_exc in controller.thread_errors:
            tb = "".join(traceback.format_exception(thread_exc))
            message = f"uncaught in thread {name}: {type(thread_exc).__name__}: {thread_exc}"
            violations.append(Violation("thread-crash", message, details={"traceback": tb}))
    if env is not None:
        violations.extend(env.violations)
        violations.extend(run_checks(controller.history, [*checks, *env.checks]))
    return ScheduleResult(
        strategy=strategy.name,
        seed=seed,
        choices=[e.id for e in controller.trace],
        trace=controller.trace,
        history=controller.history,
        violations=violations,
        error=error,
        target=target_name(program),
    )


def _run_sync(program: Program, env: Env) -> Any:
    """Run a thread-mode program. A plain function that returns a coroutine (a lambda
    around an async program) would otherwise drop it unrun and pass silently."""
    result = program(env)
    if inspect.iscoroutine(result):
        result.close()
        raise TypeError(
            "program returned a coroutine: pass the async function itself (or an async "
            "wrapper) so it runs on the controlled event loop"
        )
    return result


def replay(
    program: Program,
    choices: Sequence[int],
    *,
    seed: int = 0,
    checks: Iterable[Checker] = DEFAULT_CHECKS,
    max_steps: int = 10_000,
    block_timeout: float = 10.0,
    outcome_check: bool | OutcomeOracle = False,
) -> ScheduleResult:
    """Re-run a recorded schedule exactly. ``outcome_check`` as for :func:`explore`."""
    return run_schedule(
        program,
        Replay(choices),
        seed=seed,
        checks=with_outcome_check(program, checks, outcome_check, max_steps, block_timeout),
        max_steps=max_steps,
        block_timeout=block_timeout,
    )


def explore(
    program: Program,
    *,
    strategy: str | Strategy = "pos",
    schedules: int = 100,
    seed: int = 0,
    checks: Iterable[Checker] = DEFAULT_CHECKS,
    max_steps: int = 10_000,
    block_timeout: float = 10.0,
    stop_after: int | None = 1,
    verify: bool = True,
    outcome_check: bool | OutcomeOracle = False,
    **strategy_options: Any,
) -> Report:
    """Run ``program`` under ``schedules`` schedules (seeds ``seed .. seed+schedules-1``).

    Stops after ``stop_after`` failing schedules (None: run them all). With ``verify``,
    each failure is replayed once and marked deterministic only if the replay matches.
    ``outcome_check=True`` (or an :class:`~tanglefuzz.serial.OutcomeOracle`) adds the
    outcome-serializability oracle to ``checks``.
    """
    strat = (
        strategy if isinstance(strategy, Strategy) else make_strategy(strategy, **strategy_options)
    )
    checks = with_outcome_check(program, checks, outcome_check, max_steps, block_timeout)
    failures: list[ScheduleResult] = []
    first: int | None = None
    traces: set[tuple[int, ...]] = set()
    coverage = Coverage()
    exhausted = False
    run = 0
    strat.begin()
    for i in range(schedules):
        result = run_schedule(
            program,
            strat,
            seed=seed + i,
            checks=checks,
            max_steps=max_steps,
            block_timeout=block_timeout,
        )
        result.options = dict(strategy_options)
        if outcome_check is not False and outcome_check is not None:
            result.options["outcome_check"] = True
        run += 1
        strat.observe(len(result.choices))
        strat.feedback(result.trace, result.history)
        coverage.merge(schedule_coverage(result.trace, result.history))
        exhausted = strat.exhausted
        traces.add(tuple(result.choices))
        if result.failed:
            if verify:
                again = replay(
                    program,
                    result.choices,
                    seed=result.seed,
                    checks=checks,
                    max_steps=max_steps,
                    block_timeout=block_timeout,
                )
                result.deterministic = again.signature() == result.signature() and sorted(
                    v.kind for v in again.violations
                ) == sorted(v.kind for v in result.violations)
            failures.append(result)
            if first is None:
                first = i
            if stop_after is not None and len(failures) >= stop_after:
                break
        if exhausted:
            break
    return Report(strat.name, run, failures, first, len(traces), exhausted, coverage)


def with_outcome_check(
    program: Program,
    checks: Iterable[Checker],
    outcome_check: bool | OutcomeOracle | None,
    max_steps: int = 10_000,
    block_timeout: float = 10.0,
) -> tuple[Checker, ...]:
    """``checks`` plus the outcome oracle: ``outcome_check`` is True (a default
    :class:`~tanglefuzz.serial.OutcomeOracle`), an oracle, or False/None (no oracle)."""
    checks = tuple(checks)
    if outcome_check is False or outcome_check is None:
        return checks
    from tanglefuzz.serial import OutcomeOracle

    if outcome_check is True:
        outcome_check = OutcomeOracle(program, max_steps=max_steps, block_timeout=block_timeout)
    if any(isinstance(c, OutcomeOracle) for c in checks):
        return checks
    return (*checks, outcome_check)


def load_schedule(path: str | Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(Path(path).read_text())
    return data


def resolve_target(target: str) -> Program:
    """Import ``module:function`` (dots allowed in the function part)."""
    module_name, _, attr = target.partition(":")
    if not attr:
        raise ValueError(f"target must look like 'module:function', got {target!r}")
    obj: Any = importlib.import_module(module_name)
    for part in attr.split("."):
        obj = getattr(obj, part)
    if not callable(obj):
        raise TypeError(f"{target} is not callable")
    return obj  # type: ignore[no-any-return]
