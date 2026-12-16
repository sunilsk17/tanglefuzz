from __future__ import annotations

import pytest

from tanglefuzz.events import Event, GateKind
from tanglefuzz.strategies import PCT, POS, Fifo, RandomWalk, Strategy, make_strategy

from .sim import LOST_UPDATE, has_lost_update, run

ALL = ["fifo", "random", "pct", "pos"]


def hit_rate(strategy: Strategy, seeds: int = 400) -> float:
    hits = sum(has_lost_update(run(LOST_UPDATE, strategy, seed)) for seed in range(seeds))
    return hits / seeds


@pytest.mark.parametrize("name", ALL)
def test_same_seed_same_schedule(name: str) -> None:
    strategy = make_strategy(name)
    first = [e.id for e in run(LOST_UPDATE, strategy, seed=11)]
    second = [e.id for e in run(LOST_UPDATE, strategy, seed=11)]
    assert first == second


@pytest.mark.parametrize("name", ALL)
def test_choice_ignores_input_order(name: str) -> None:
    events = [Event(i, f"t{i}", GateKind.LLM_DELIVER) for i in range(5)]
    strategy = make_strategy(name)
    strategy.reset(3)
    forward = strategy.choose(events)
    strategy.reset(3)
    backward = strategy.choose(list(reversed(events)))
    assert forward == backward


@pytest.mark.parametrize("name", ALL)
def test_every_step_runs_exactly_once(name: str) -> None:
    trace = run(LOST_UPDATE, make_strategy(name), seed=5)
    assert len(trace) == 4
    assert [e.kind for e in trace if e.task == "a"] == [GateKind.STATE_READ, GateKind.STATE_WRITE]


def test_choose_rejects_empty() -> None:
    with pytest.raises(ValueError, match="at least one"):
        RandomWalk().choose([])


def test_fifo_is_seed_independent() -> None:
    # FIFO runs both reads before either write, like stock asyncio, so it always hits
    # this toy race and ignores the seed.
    assert hit_rate(Fifo(), seeds=10) == 1.0


def test_random_walk_finds_lost_update() -> None:
    assert hit_rate(RandomWalk()) > 0.3


def test_pct_depth_one_runs_tasks_sequentially() -> None:
    # No change points: the highest-priority task runs to completion first.
    assert hit_rate(PCT(depth=1, max_steps=4)) == 0


def test_pct_depth_two_finds_lost_update() -> None:
    # The bug needs one change point at step 0 out of 4 possible: about 1/4 of seeds.
    rate = hit_rate(PCT(depth=2, max_steps=4))
    assert 0.1 < rate < 0.45


def test_pct_change_point_lowers_running_task() -> None:
    pct = PCT(depth=2, max_steps=1)
    pct.reset(0)  # the only possible change point is step 0
    a, b = Event(0, "a", GateKind.STATE_READ, "x"), Event(1, "b", GateKind.STATE_READ, "x")
    first = pct.choose([a, b])
    other = b if first is a else a
    nxt = Event(2, first.task, GateKind.STATE_WRITE, "x")
    assert pct.choose([nxt, other]) is other


def test_pct_validates_arguments() -> None:
    with pytest.raises(ValueError, match="depth"):
        PCT(depth=0)
    with pytest.raises(ValueError, match="max_steps"):
        PCT(max_steps=0)


def test_pos_finds_lost_update() -> None:
    assert hit_rate(POS()) > 0.3


def test_pos_rerandomizes_only_racing_events() -> None:
    pos = POS()
    pos.reset(1)
    w = Event(0, "a", GateKind.STATE_WRITE, "x")
    racing = Event(1, "b", GateKind.STATE_READ, "x")
    unrelated = Event(2, "c", GateKind.STATE_READ, "y")
    for e in (w, racing, unrelated):
        pos._priority_of(e)
    pos._priority[w.id] = 2.0  # force w to run first
    before = dict(pos._priority)
    pos.choose([w, racing, unrelated])
    assert w.id not in pos._priority
    assert pos._priority[unrelated.id] == before[unrelated.id]
    assert pos._priority[racing.id] != before[racing.id]


def test_make_strategy_passes_options_and_rejects_unknown() -> None:
    pct = make_strategy("pct", depth=2, max_steps=10)
    assert isinstance(pct, PCT)
    assert (pct.depth, pct.max_steps) == (2, 10)
    with pytest.raises(ValueError, match="unknown strategy"):
        make_strategy("chaos")


def test_shrinker_reduces_preemptions() -> None:
    import tanglefuzz as tf
    from tanglefuzz.shrink import shrink
    from tests.test_core import lost_update

    report = tf.explore(lost_update, strategy="random", schedules=50, seed=5)
    failure = report.failures[0]
    shrunk = shrink(lost_update, failure)
    assert shrunk.preemptions_after <= shrunk.preemptions_before
    assert {v.kind for v in shrunk.result.violations} == {v.kind for v in failure.violations}
    again = tf.replay(lost_update, shrunk.result.choices, seed=shrunk.result.seed)
    assert again.signature() == shrunk.result.signature()


def test_pct_learns_schedule_length() -> None:
    pct = PCT(depth=2)
    pct.reset(0)
    assert all(step < 10 for step in pct._change_points)
    pct.observe(4)
    for seed in range(50):
        pct.reset(seed)
        assert all(step < 4 for step in pct._change_points)
