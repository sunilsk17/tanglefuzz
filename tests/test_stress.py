from __future__ import annotations

import asyncio
import threading
from typing import Any

import tanglefuzz as tf
from tanglefuzz import controller as ctl
from tanglefuzz.stress import run_stress

from .test_threads import thread_lost_update


async def lost_update(env: tf.Env) -> None:
    import asyncio

    state = env.state("s", {"n": 0})

    async def bump(name: str) -> None:
        with tf.transaction(name):
            n = await state.get("n")
            await tf.gate(tf.GateKind.LLM_DELIVER)
            await state.set("n", n + 1)

    await asyncio.gather(bump("a"), bump("b"))
    env.invariant(state.snapshot()["n"] == 2, "lost")


def test_stress_records_history_and_runs_checkers() -> None:
    result = run_stress(lost_update, seed=0, jitter=0.0)
    assert {v.kind for v in result.violations} >= {"G-single", "invariant"}
    assert len(result.trace) == 6
    assert result.choices == []


def test_stress_thread_program_and_cleanup() -> None:
    before = threading.Lock
    result = run_stress(thread_lost_update, seed=1, jitter=0.0005)
    assert result.error is None
    assert ctl.current() is None
    assert threading.Lock is before


async def lost_update_outcome(env: tf.Env) -> None:
    import asyncio

    state = env.state("s", {"n": 0})

    async def bump(name: str) -> None:
        n = await state.get("n")
        await tf.gate(tf.GateKind.LLM_DELIVER)
        await state.set("n", n + 1)

    await asyncio.gather(bump("a"), bump("b"))
    env.outcome(state.snapshot()["n"])


def test_stress_outcome_check_uses_the_serial_reference() -> None:
    # jitter 0: every gate yields once, so both agents read before either writes
    result = run_stress(lost_update_outcome, seed=0, jitter=0.0, checks=(), outcome_check=True)
    assert [v.kind for v in result.violations] == ["outcome-not-serializable"]
    assert result.options == {"outcome_check": True}
    assert ctl.current() is None


def test_stress_outcome_check_clean_and_off_by_default() -> None:
    async def serial(env: tf.Env) -> None:
        state = env.state("s", {"n": 0})
        await state.set("n", await state.get("n") + 1)
        env.outcome(state.snapshot()["n"])

    assert run_stress(serial, seed=3, jitter=0.0, outcome_check=True).violations == []
    plain = run_stress(lost_update_outcome, seed=0, jitter=0.0, checks=())
    assert plain.violations == []


def test_stress_outcome_check_none_means_off() -> None:
    off: Any = None
    result = run_stress(lost_update_outcome, seed=0, jitter=0.0, checks=(), outcome_check=off)
    assert result.violations == []
    assert result.options == {}  # a replay must not turn the oracle on


async def waits_forever(env: tf.Env) -> None:
    await asyncio.Event().wait()


async def raises_its_own_timeout(env: tf.Env) -> None:
    raise TimeoutError("the program's own")


def test_stress_times_out_a_hanging_async_program() -> None:
    result = run_stress(waits_forever, seed=0, timeout=0.2)
    assert [v.kind for v in result.violations] == ["stress-timeout"]


def test_stress_program_timeout_is_a_crash_not_a_stress_timeout() -> None:
    result = run_stress(raises_its_own_timeout, seed=0, timeout=5)
    assert [v.kind for v in result.violations] == ["crash"]
