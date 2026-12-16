from __future__ import annotations

import threading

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
