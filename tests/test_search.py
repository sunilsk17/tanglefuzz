from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

import tanglefuzz as tf
from tanglefuzz import checkers
from tanglefuzz.events import Event, GateKind
from tanglefuzz.search import (
    DPOR,
    EVERYTHING,
    Cover,
    Coverage,
    Footprint,
    gate_footprint,
    independent,
    schedule_coverage,
)

from .test_core import deadlock, lost_update, lost_update_fixed, tool_batch


async def two_keys(env: tf.Env) -> None:
    """Two agents each read-modify-write their own key: every order is equivalent."""
    state = env.state(initial={"x": 0, "y": 0})

    async def agent(key: str) -> None:
        with tf.transaction(key):
            value = await state.get(key)
            await state.set(key, value + 1)

    await asyncio.gather(agent("x"), agent("y"))


async def two_readers(env: tf.Env) -> None:
    state = env.state(initial={"x": 0})

    async def agent(name: str) -> None:
        with tf.transaction(name):
            await state.get("x")
            await state.get("x")

    await asyncio.gather(agent("a"), agent("b"))


# --- footprints ------------------------------------------------------------------


def test_footprints() -> None:
    read_x = Event(0, "a", GateKind.STATE_READ, "x")
    read_x2 = Event(1, "b", GateKind.STATE_READ, "x")
    write_x = Event(2, "b", GateKind.STATE_WRITE, "x")
    write_y = Event(3, "b", GateKind.STATE_WRITE, "y")
    llm = Event(4, "b", GateKind.LLM_DELIVER)
    tool_a = Event(5, "a", GateKind.TOOL_START, "tool:cancel")
    tool_b = Event(6, "b", GateKind.TOOL_START, "tool:refund")
    assert independent(read_x, read_x2)  # reads of the same key commute
    assert independent(read_x, write_y)  # different keys commute
    assert not independent(read_x, write_x)
    assert not independent(read_x, llm)  # no key: dependent on everything
    assert not independent(tool_a, tool_b)  # tools share the outside world
    assert independent(tool_a, write_y)
    assert gate_footprint(Event(7, "c", GateKind.CRASH, "process")) == EVERYTHING
    assert Footprint(reads=frozenset({"x"})) | EVERYTHING == EVERYTHING


# --- dpor ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("program", "kind", "checks"),
    [
        (lost_update, "G-single", checkers.DEFAULT_CHECKS),
        (tool_batch, "A6-tool-effect-reordering", checkers.ALL_CHECKS),
        (deadlock, "deadlock", checkers.DEFAULT_CHECKS),
    ],
)
def test_dpor_finds_core_bugs(
    program: Callable[[tf.Env], Awaitable[None]], kind: str, checks: tuple[checkers.Checker, ...]
) -> None:
    report = tf.explore(program, strategy="dpor", schedules=50, checks=checks)
    assert not report.ok
    failure = report.failures[0]
    assert kind in {v.kind for v in failure.violations}
    assert failure.deterministic is True
    again = tf.replay(program, failure.choices, seed=failure.seed, checks=checks)
    assert again.signature() == failure.signature()


def test_dpor_proves_fixed_twin_clean() -> None:
    report = tf.explore(lost_update_fixed, strategy="dpor", schedules=50)
    assert report.ok
    assert report.exhausted
    assert "exhausted after" in report.summary()


def test_dpor_prunes_independent_steps() -> None:
    full = tf.explore(two_keys, strategy="dfs", schedules=100)
    reduced = tf.explore(two_keys, strategy="dpor", schedules=100)
    assert full.exhausted
    assert reduced.exhausted
    assert full.schedules_run == 6  # C(4, 2) interleavings
    assert reduced.schedules_run == 1  # all equivalent
    assert reduced.schedules_run < full.schedules_run


def test_reads_of_one_key_commute() -> None:
    full = tf.explore(two_readers, strategy="dfs", schedules=100)
    reduced = tf.explore(two_readers, strategy="dpor", schedules=100)
    assert full.schedules_run == 6
    assert reduced.schedules_run == 1


def test_dpor_explores_fewer_on_lost_update_and_keeps_every_outcome() -> None:
    def outcomes(name: str) -> tuple[int, set[frozenset[tuple[str, str, str | None]]]]:
        report = tf.explore(lost_update, strategy=name, schedules=1000, stop_after=None)
        assert report.exhausted
        seen: set[frozenset[tuple[str, str, str | None]]] = set()
        for result in report.failures:
            writer = {o.write_id: o.process for o in result.history if o.f == "write"}
            reads = (o for o in result.history if o.f == "read" and o.key is not None)
            seen.add(frozenset((o.process, str(o.key), writer.get(o.write_id)) for o in reads))
        return report.schedules_run, seen

    full_n, full = outcomes("dfs")
    dpor_n, reduced = outcomes("dpor")
    assert dpor_n < full_n
    assert reduced == full


def test_dpor_is_deterministic() -> None:
    first = tf.explore(lost_update, strategy="dpor", schedules=30, stop_after=None)
    second = tf.explore(lost_update, strategy="dpor", schedules=30, stop_after=None)
    assert [f.choices for f in first.failures] == [f.choices for f in second.failures]
    for failure in first.failures:
        again = tf.replay(lost_update, failure.choices, seed=failure.seed)
        assert again.signature() == failure.signature()


def test_dpor_instance_restarts_per_exploration() -> None:
    strategy = DPOR()
    assert tf.explore(two_keys, strategy=strategy, schedules=10).exhausted
    again = tf.explore(two_keys, strategy=strategy, schedules=10)
    assert again.exhausted
    assert again.schedules_run == 1


def test_dpor_budget_bounds_the_search() -> None:
    report = tf.explore(lost_update, strategy="dfs", schedules=3, stop_after=None)
    assert report.schedules_run == 3
    assert not report.exhausted
    assert "exhausted" not in report.summary()


def test_make_strategy_knows_search_strategies() -> None:
    assert isinstance(tf.make_strategy("dpor"), DPOR)
    dfs = tf.make_strategy("dfs")
    assert isinstance(dfs, DPOR)
    assert dfs.name == "dfs"
    assert not dfs.reduce
    assert isinstance(tf.make_strategy("cover", explore_prob=0.5), Cover)


# --- coverage --------------------------------------------------------------------


def test_schedule_coverage_counts() -> None:
    result = tf.run_schedule(lost_update, tf.Fifo(), seed=0)
    cov = schedule_coverage(result.trace, result.history)
    # FIFO: both agents read the initial value.
    assert cov.reads_from == {("main.1", "state.n", "init"), ("main.2", "state.n", "init")}
    # read(a) < write(b), read(b) < write(a), write(a) < write(b)
    assert len(cov.races) == 3
    assert cov.counts() == {"reads_from": 2, "races": 3}


def test_report_coverage_accumulates() -> None:
    report = tf.explore(lost_update, strategy="dfs", schedules=1000, stop_after=None)
    # Each agent can read the initial value or the other's write.
    assert report.coverage.reads_from == {
        ("main.1", "state.n", "init"),
        ("main.2", "state.n", "init"),
        ("main.1", "state.n", "main.2"),
        ("main.2", "state.n", "main.1"),
    }
    assert report.coverage.counts()["races"] == 6  # three conflicting pairs, both orders
    merged = Coverage()
    assert merged.merge(report.coverage) == (4, 6)
    assert merged.merge(report.coverage) == (0, 0)


# --- cover -----------------------------------------------------------------------


def test_cover_finds_lost_update_and_replays() -> None:
    report = tf.explore(lost_update, strategy="cover", schedules=100)
    assert not report.ok
    assert report.failures[0].deterministic is True


def test_cover_is_deterministic_per_seed() -> None:
    def run(seed: int) -> list[list[int]]:
        strategy = Cover()
        tf.explore(lost_update, strategy=strategy, schedules=40, seed=seed, stop_after=None)
        return [s.choices for s in strategy.corpus]

    assert run(3) == run(3)


def test_cover_builds_a_corpus_and_mutates() -> None:
    strategy = Cover(explore_prob=0.0)
    report = tf.explore(lost_update, strategy=strategy, schedules=60, stop_after=None)
    assert strategy.corpus  # schedules with new coverage were saved
    assert report.coverage.counts()["reads_from"] == 4
    with pytest.raises(ValueError, match="explore_prob"):
        Cover(explore_prob=2.0)


async def cancel_races_delivery(env: tf.Env) -> None:
    """A canceller that wins cancels the worker's pending delivery, which then never
    runs; the bug needs the delivery first. dpor must still try that order."""
    effects: list[str] = []
    holder: list[asyncio.Task[None]] = []

    async def worker() -> None:
        await tf.gate(GateKind.LLM_DELIVER)
        effects.append("charged")

    async def canceller() -> None:
        await tf.gate(GateKind.CRASH, "abort")
        holder[0].cancel()

    cancel = asyncio.ensure_future(canceller())  # parks first: dpor tries it first
    holder.append(asyncio.ensure_future(worker()))
    await asyncio.gather(cancel, holder[0], return_exceptions=True)
    env.invariant(not effects, "the worker charged before the abort")


def test_dpor_tries_the_event_a_cancel_disables() -> None:
    full = tf.explore(cancel_races_delivery, strategy="dfs", schedules=100, stop_after=None)
    reduced = tf.explore(cancel_races_delivery, strategy="dpor", schedules=100, stop_after=None)
    assert full.exhausted
    assert reduced.exhausted
    assert full.failures
    assert reduced.failures


async def last_step_cancels(env: tf.Env) -> None:
    """The last step of a run reads ``y`` and then cancels the other agent's pending
    write. Only the order "canceller first" leaves the other agent with no effect, so
    dpor must see that step as dependent on the other agent's read of ``y``."""
    state = env.state(initial={"x": 0, "y": 0})
    tasks: list[asyncio.Task[None]] = []
    effects: list[str] = []

    async def worker() -> None:
        await state.get("y")
        effects.append("read")
        await state.set("x", 1)

    async def canceller() -> None:
        await state.get("y")
        tasks[0].cancel()

    tasks.append(asyncio.ensure_future(worker()))
    tasks.append(asyncio.ensure_future(canceller()))
    await asyncio.gather(*tasks, return_exceptions=True)
    env.invariant(bool(effects), "the worker was cancelled before it did anything")


def test_dpor_sees_a_cancel_in_the_last_step() -> None:
    # Seed 0 tries the worker's read first; the canceller's read then cancels the
    # worker's pending write in the run's last step, which must count as disabling.
    for seed in (0, 1):
        report = tf.explore(
            last_step_cancels, strategy="dpor", schedules=100, seed=seed, stop_after=None
        )
        assert report.exhausted
        assert report.failures, seed


# --- seeding ---------------------------------------------------------------------


def _choices(strategy: str, seed: int, shuffle: bool = True) -> list[list[int]]:
    report = tf.explore(
        lost_update,
        strategy=DPOR(reduce=strategy == "dpor", shuffle=shuffle),
        schedules=100,
        seed=seed,
        stop_after=None,
        verify=False,
    )
    assert report.exhausted
    return [f.choices for f in report.failures]


def test_dpor_seed_is_deterministic_and_permutes_the_order() -> None:
    for name in ("dpor", "dfs"):
        assert _choices(name, 3) == _choices(name, 3)  # same seed, same sequence
        firsts = {tuple(_choices(name, seed)[0]) for seed in range(6)}  # first failures
        assert len(firsts) > 1  # different seeds try events in different orders


def test_dpor_seed_keeps_the_explored_classes() -> None:
    def outcomes(strategy: str, seed: int) -> tuple[int, set[frozenset[tuple[str, str]]]]:
        report = tf.explore(
            lost_update, strategy=strategy, schedules=1000, seed=seed, stop_after=None
        )
        assert report.exhausted
        seen = set()
        for result in report.failures:
            writer = {o.write_id: o.process for o in result.history if o.f == "write"}
            reads = (o for o in result.history if o.f == "read" and o.key is not None)
            seen.add(frozenset((o.process, str(writer.get(o.write_id))) for o in reads))
        return report.schedules_run, seen

    _, full = outcomes("dfs", 0)
    for seed in range(4):
        assert outcomes("dpor", seed)[1] == full


def test_dpor_unshuffled_tries_the_oldest_event_first() -> None:
    first = _choices("dpor", 5, shuffle=False)[0]
    assert first == sorted(first[:2]) + first[2:]
    assert _choices("dpor", 5, shuffle=False) == _choices("dpor", 9, shuffle=False)


# --- local llm steps ---------------------------------------------------------------


async def noisy(env: tf.Env) -> None:
    """Two agents race on one key with a model call in between; a third agent works on
    its own key and also calls the model."""
    state = env.state(initial={"n": 0, "a": 0})

    async def bump(name: str) -> None:
        with tf.transaction(name):
            n = await state.get("n")
            await tf.gate(GateKind.LLM_DELIVER)
            await state.set("n", n + 1)

    async def noise(key: str) -> None:
        with tf.transaction(f"noise-{key}"):
            await tf.gate(GateKind.LLM_DELIVER)
            await state.set(key, 1)

    await asyncio.gather(bump("x"), noise("a"), bump("y"))
    env.invariant(state.snapshot()["n"] == 2, "lost update")


def test_local_llm_reduces_and_keeps_every_outcome() -> None:
    def run(**options: bool) -> tuple[int, set[frozenset[tuple[str, str, str | None]]]]:
        strategy = DPOR(**options)
        report = tf.explore(noisy, strategy=strategy, schedules=5000, stop_after=None)
        assert report.exhausted
        seen: set[frozenset[tuple[str, str, str | None]]] = set()
        for result in report.failures:
            writer = {o.write_id: o.process for o in result.history if o.f == "write"}
            reads = (o for o in result.history if o.f == "read" and o.key is not None)
            seen.add(frozenset((o.process, str(o.key), writer.get(o.write_id)) for o in reads))
        return report.schedules_run, seen

    global_n, global_outcomes = run()
    local_n, local_outcomes = run(local_llm=True)
    dfs_n, dfs_outcomes = run(reduce=False)
    assert local_n < global_n <= dfs_n
    assert local_outcomes == global_outcomes == dfs_outcomes
    assert local_outcomes  # the lost update is still found
    assert tf.make_strategy("dpor", local_llm=True).local_llm  # type: ignore[attr-defined]
