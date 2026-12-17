"""Stress mode: the baseline that controlled scheduling is compared against.

The program runs on a stock asyncio event loop (or, for a plain ``def`` program, on
real threads) and every gate becomes a random real-time delay instead of a scheduling
point. This is what testing without schedule control looks like when you try hard:
many runs with jittered latencies. Histories are still recorded, so the same checkers
apply, but runs cannot be replayed.
"""

from __future__ import annotations

import asyncio
import inspect
import random
import threading
import time
import traceback
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from tanglefuzz import controller as _ctl
from tanglefuzz.checkers import DEFAULT_CHECKS, Checker, Violation, run_checks
from tanglefuzz.controller import ControllerBase, bind, deterministic_runtime, unbind
from tanglefuzz.events import Event, GateKind
from tanglefuzz.explore import Env, Program, ScheduleResult, target_name, with_outcome_check
from tanglefuzz.strategies import Fifo

if TYPE_CHECKING:
    from tanglefuzz.serial import OutcomeOracle

_real_time = time.time


class StressController(ControllerBase):
    """Records the history; turns each gate into a delay of up to ``jitter`` seconds."""

    def __init__(self, rng: random.Random, jitter: float) -> None:
        super().__init__(Fifo())
        self.rng = rng
        self.jitter = jitter
        self._lock = threading.Lock()

    def _delay(self) -> float:
        with self._lock:
            return self.rng.uniform(0, self.jitter)

    def _new_event(self, kind: GateKind, key: str | None, detail: dict[str, Any]) -> Event:
        with self._lock:
            event = Event(self._next_event, self.task_name(), kind, key, detail)
            self._next_event += 1
            self.trace.append(event)
            return event

    async def gate(self, kind: GateKind, key: str | None = None, **detail: Any) -> None:
        self._new_event(kind, key, detail)
        await asyncio.sleep(self._delay())

    def gate_sync(self, kind: GateKind, key: str | None = None, **detail: Any) -> None:
        self._new_event(kind, key, detail)
        time.sleep(self._delay())

    def controls_current_thread(self) -> bool:
        return True

    def time(self) -> float:
        # deterministic_runtime adds its epoch to this; keep time.time() real
        return _real_time() - _ctl._EPOCH

    def task_name(self) -> str:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        if task is not None:
            return task.get_name()
        return threading.current_thread().name

    def write(
        self,
        key: str,
        value: Any = None,
        *,
        txn: str | None = None,
        write_id: str | None = None,
    ) -> str:
        with self._lock:
            return super().write(key, value, txn=txn, write_id=write_id)

    def write_issued(self, key: str, value: Any = None, *, txn: str | None = None) -> str:
        with self._lock:
            return super().write_issued(key, value, txn=txn)


def run_stress(
    program: Program,
    *,
    seed: int,
    jitter: float = 0.001,
    checks: Iterable[Checker] = DEFAULT_CHECKS,
    outcome_check: bool | OutcomeOracle = False,
    max_steps: int = 10_000,
    block_timeout: float = 10.0,
    timeout: float | None = 30.0,
) -> ScheduleResult:
    """Run ``program`` once without schedule control, with gate delays drawn from
    ``seed``. Thread interleavings and loop timing still vary from run to run.

    Stress runs use real time, so a program that waits for something that never comes
    (a lost response, a deadlock) would hang. An async program is cancelled after
    ``timeout`` seconds of wall-clock time (``None``: no limit) and the run reports a
    ``stress-timeout`` violation; its history up to then is still checked.

    ``outcome_check`` (as for :func:`~tanglefuzz.explore`) compares the outcome the run
    declares with the program's serial outcomes for ``seed``. The serial reference set
    is computed under control (``max_steps`` and ``block_timeout`` apply to those
    runs) after the stress run is over, and cached like in controlled exploration."""
    checks = with_outcome_check(program, checks, outcome_check, max_steps, block_timeout)
    rng = random.Random(seed)
    controller = StressController(rng, jitter)
    violations: list[Violation] = []
    error: str | None = None
    env: Env | None = None
    token = bind(controller)
    previous = _ctl._thread_controller
    _ctl._thread_controller = controller  # gates in worker threads see it too
    try:
        with deterministic_runtime(seed, controller) as program_rng:
            env = Env(controller, program_rng, seed)
            try:
                if inspect.iscoroutinefunction(program):
                    run_env = env
                    expired = False

                    async def bounded() -> None:
                        nonlocal expired
                        limit = asyncio.timeout(timeout)
                        try:
                            async with limit:
                                await program(run_env)
                        finally:
                            expired = limit.expired()

                    try:
                        asyncio.run(bounded())
                    except TimeoutError:
                        if not expired:
                            raise  # the program's own timeout: a crash, below
                        error = f"stress-timeout: not done within {timeout} s of real time"
                        violations.append(Violation("stress-timeout", error))
                else:
                    program(env)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                tb = "".join(traceback.format_exception(exc))
                violations.append(Violation("crash", error, details={"traceback": tb}))
    finally:
        _ctl._thread_controller = previous
        unbind(token)
    assert env is not None
    violations.extend(env.violations)
    violations.extend(run_checks(controller.history, [*checks, *env.checks]))
    options: dict[str, Any] = {}
    if outcome_check is not False and outcome_check is not None:
        options["outcome_check"] = True
    return ScheduleResult(
        strategy="stress",
        seed=seed,
        choices=[],
        trace=controller.trace,
        history=controller.history,
        violations=violations,
        error=error,
        options=options,
        target=target_name(program),
    )
