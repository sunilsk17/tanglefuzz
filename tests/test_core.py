from __future__ import annotations

import asyncio
import time
import uuid

import pytest

import tanglefuzz as tf
from tanglefuzz import checkers
from tanglefuzz.events import GateKind

# --- toy programs ------------------------------------------------------------


async def lost_update(env: tf.Env) -> None:
    """Two agents read a counter, think (an LLM call), then write back."""
    state = env.state(initial={"n": 0})

    async def agent(name: str) -> None:
        with tf.transaction(name):
            n = await state.get("n")
            await tf.gate(GateKind.LLM_DELIVER)
            await state.set("n", n + 1)

    await asyncio.gather(agent("a"), agent("b"))
    env.invariant(state.snapshot()["n"] == 2, f"counter is {state.snapshot()['n']}, want 2")


async def lost_update_fixed(env: tf.Env) -> None:
    """Same, but the read-modify-write holds a lock."""
    state = env.state(initial={"n": 0})
    lock = asyncio.Lock()

    async def agent(name: str) -> None:
        async with lock:
            with tf.transaction(name):
                n = await state.get("n")
                await tf.gate(GateKind.LLM_DELIVER)
                await state.set("n", n + 1)

    await asyncio.gather(agent("a"), agent("b"))
    env.invariant(state.snapshot()["n"] == 2, "counter lost an update")


async def tool_batch(env: tf.Env) -> None:
    """A model issues three order-dependent tool calls; the framework runs them
    concurrently, like an unbounded asyncio.gather."""
    ctl = tf.current()
    assert ctl is not None
    log: list[str] = []

    async def tool(index: int, name: str) -> None:
        call = f"call_{index}"
        ctl.tool_start(call, name, batch=1, index=index)
        await tf.gate(GateKind.TOOL_COMMIT, f"tool:{name}")
        log.append(name)
        ctl.tool_commit(call, name, batch=1, index=index)

    await asyncio.gather(*(tool(i, n) for i, n in enumerate(["create_db", "migrate", "go_live"])))


async def tool_batch_sequential(env: tf.Env) -> None:
    ctl = tf.current()
    assert ctl is not None
    for index, name in enumerate(["create_db", "migrate", "go_live"]):
        call = f"call_{index}"
        ctl.tool_start(call, name, batch=1, index=index)
        await tf.gate(GateKind.TOOL_COMMIT, f"tool:{name}")
        ctl.tool_commit(call, name, batch=1, index=index)


async def deadlock(env: tf.Env) -> None:
    a, b = asyncio.Lock(), asyncio.Lock()

    async def one(x: asyncio.Lock, y: asyncio.Lock) -> None:
        async with x:
            await tf.gate(GateKind.ROUTE)
            async with y:
                pass

    await asyncio.gather(one(a, b), one(b, a))


async def sleeper(env: tf.Env) -> None:
    loop = asyncio.get_running_loop()
    start = loop.time()
    await asyncio.sleep(3600)
    env.invariant(loop.time() - start == 3600, "virtual clock should jump exactly")


async def uses_threads(env: tf.Env) -> None:
    state = env.state(initial={"n": 0})

    def bump() -> None:
        state.poke("n", state.peek("n") + 1)

    await asyncio.gather(asyncio.to_thread(bump), asyncio.to_thread(bump))
    env.invariant(state.snapshot()["n"] == 2, "lost a thread update")


_calls = {"n": 0}


async def nondeterministic(env: tf.Env) -> None:
    """Behaviour depends on state outside the controller (a module-level counter)."""
    _calls["n"] += 1
    for _ in range(_calls["n"]):
        await tf.gate(GateKind.ROUTE)
    env.invariant(False, "always fails")


# --- tests -------------------------------------------------------------------


@pytest.mark.parametrize("strategy", ["random", "pos", "pct"])
def test_finds_lost_update(strategy: str) -> None:
    report = tf.explore(lost_update, strategy=strategy, schedules=200)
    assert not report.ok
    failure = report.failures[0]
    kinds = {v.kind for v in failure.violations}
    assert "G-single" in kinds
    assert "invariant" in kinds
    assert failure.deterministic is True
    assert "lost update" in next(v.message for v in failure.violations if v.kind == "G-single")


@pytest.mark.parametrize("strategy", ["random", "pos", "pct"])
def test_fixed_twin_is_clean(strategy: str) -> None:
    report = tf.explore(lost_update_fixed, strategy=strategy, schedules=100)
    assert report.ok, report.summary()


def test_fifo_finds_lost_update_deterministically() -> None:
    # Default asyncio order already loses the update: every seed gives the same run.
    report = tf.explore(lost_update, strategy="fifo", schedules=5, stop_after=None)
    assert len(report.failures) == 5
    assert report.distinct_traces == 1


def test_finds_tool_effect_reordering_but_fifo_does_not() -> None:
    checks = (checkers.tool_effect_order,)
    assert tf.explore(tool_batch, strategy="fifo", schedules=3, checks=checks).ok
    report = tf.explore(tool_batch, strategy="pos", schedules=100, checks=checks)
    assert not report.ok
    assert report.failures[0].violations[0].kind == "A6-tool-effect-reordering"


def test_sequential_tools_never_reorder() -> None:
    report = tf.explore(
        tool_batch_sequential, strategy="random", schedules=50, checks=(checkers.tool_effect_order,)
    )
    assert report.ok


def test_exploration_covers_all_orders_of_three_tools() -> None:
    report = tf.explore(tool_batch, strategy="random", schedules=200, checks=(), stop_after=None)
    assert report.distinct_traces == 6


def test_deadlock_is_reported() -> None:
    report = tf.explore(deadlock, strategy="random", schedules=50)
    assert not report.ok
    assert report.failures[0].violations[0].kind == "deadlock"


def test_virtual_time() -> None:
    wall = time.monotonic()
    report = tf.explore(sleeper, schedules=1)
    assert report.ok
    assert time.monotonic() - wall < 5


def test_to_thread_runs_under_control() -> None:
    report = tf.explore(uses_threads, strategy="random", schedules=20)
    assert report.ok  # each sync call runs atomically on the loop thread


def test_replay_reproduces_trace() -> None:
    report = tf.explore(lost_update, strategy="random", schedules=200)
    failure = report.failures[0]
    again = tf.replay(lost_update, failure.choices, seed=failure.seed)
    assert again.signature() == failure.signature()
    assert {v.kind for v in again.violations} == {v.kind for v in failure.violations}


def test_replay_of_wrong_schedule_diverges() -> None:
    result = tf.replay(lost_update, [99])
    assert result.violations[0].kind == "schedule-diverged"


async def raises_key_error(env: tf.Env) -> None:
    await tf.gate(tf.GateKind.LLM_DELIVER)
    table: dict[str, int] = {}
    _ = table["missing"]


def test_program_lookup_error_is_a_crash_not_a_divergence() -> None:
    result = tf.run_schedule(raises_key_error, tf.make_strategy("fifo"), seed=0)
    assert [v.kind for v in result.violations] == ["crash"]
    assert "KeyError" in result.violations[0].message


def test_uncontrolled_randomness_is_flagged() -> None:
    report = tf.explore(nondeterministic, schedules=1)
    assert report.failures[0].deterministic is False


def test_uuid_and_time_are_seeded() -> None:
    seen: list[tuple[str, float]] = []

    async def prog(env: tf.Env) -> None:
        seen.append((str(uuid.uuid4()), time.time()))

    tf.run_schedule(prog, tf.Fifo(), seed=1)
    tf.run_schedule(prog, tf.Fifo(), seed=1)
    tf.run_schedule(prog, tf.Fifo(), seed=2)
    assert seen[0] == seen[1]
    assert seen[0][0] != seen[2][0]


def test_crash_is_a_violation() -> None:
    async def prog(env: tf.Env) -> None:
        raise RuntimeError("dictionary changed size during iteration")

    report = tf.explore(prog, schedules=1)
    assert report.failures[0].violations[0].kind == "crash"


def test_step_limit() -> None:
    async def spin(env: tf.Env) -> None:
        while True:
            await tf.gate(GateKind.ROUTE)

    report = tf.explore(spin, schedules=1, max_steps=50)
    assert report.failures[0].violations[0].kind == "steplimitexceeded"


def test_gate_is_noop_outside_a_run() -> None:
    async def main() -> int:
        await tf.gate(GateKind.ROUTE)
        state = tf.SharedState(initial={"x": 1})
        await state.set("x", 2)
        return int(await state.get("x"))

    assert asyncio.run(main()) == 2


def test_task_names_are_deterministic() -> None:
    names: list[list[str]] = []

    async def prog(env: tf.Env) -> None:
        async def child() -> None:
            await tf.gate(GateKind.ROUTE)

        await asyncio.gather(child(), child())

    for _ in range(2):
        result = tf.run_schedule(prog, tf.Fifo(), seed=0)
        names.append([e.task for e in result.trace])
    assert names[0] == names[1] == ["main.1", "main.2"]


def test_schedule_file_round_trip(tmp_path: object) -> None:
    from pathlib import Path

    from tanglefuzz.explore import load_schedule

    report = tf.explore(lost_update, strategy="random", schedules=200)
    path = report.failures[0].save(Path(str(tmp_path)) / "run.json")
    data = load_schedule(path)
    assert data["choices"] == report.failures[0].choices
    assert data["target"] == "tests.test_core:lost_update"


async def cancelled_while_parked(env: tf.Env) -> None:
    async def blocked() -> None:
        await tf.gate(tf.GateKind.ROUTE, "a")

    async def fails() -> None:
        await tf.gate(tf.GateKind.ROUTE, "b")
        raise ValueError("boom")

    t1, t2 = asyncio.create_task(blocked()), asyncio.create_task(fails())
    try:
        await t2
    finally:
        t1.cancel()


def test_task_cancelled_at_a_gate_is_unscheduled() -> None:
    for seed in range(5):
        result = tf.run_schedule(cancelled_while_parked, tf.make_strategy("pos"), seed=seed)
        assert [v.kind for v in result.violations] == ["crash"]
        assert "ValueError" in result.violations[0].message


async def awaits_cancelled_task(env: tf.Env) -> None:
    child = asyncio.create_task(asyncio.sleep(1))
    await asyncio.sleep(0)
    child.cancel()
    await child  # re-raises CancelledError in main


def test_main_cancelled_is_a_crash_not_an_escape() -> None:
    result = tf.run_schedule(awaits_cancelled_task, tf.Fifo(), seed=0)
    assert [v.kind for v in result.violations] == ["crash"]
    assert "CancelledError" in (result.error or "")


async def _invariant_fails(env: tf.Env) -> None:
    env.invariant(False, "should be seen")


def test_sync_wrapper_returning_coroutine_is_reported() -> None:
    # a lambda around an async program is not a coroutine function: it runs in thread
    # mode, and its coroutine must not be silently dropped
    result = tf.run_schedule(lambda env: _invariant_fails(env), tf.Fifo(), seed=0)
    assert [v.kind for v in result.violations] == ["crash"]
    assert "coroutine" in (result.error or "")
