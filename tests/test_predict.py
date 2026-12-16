from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import tanglefuzz as tf
from bench.programs import core
from tanglefuzz.cli import main
from tanglefuzz.events import Event, GateKind, History, OpType
from tanglefuzz.explore import ScheduleResult, load_schedule
from tanglefuzz.predict import (
    BENIGN,
    HARMFUL,
    INFEASIBLE,
    Observation,
    happens_before,
    predict,
    predict_races,
)

from .test_core import lost_update_fixed


async def late_lost_update(env: tf.Env) -> None:
    """A lost update that FIFO misses: ``b`` thinks first, so under FIFO ``a`` writes
    before ``b`` reads."""
    state = env.state(initial={"n": 0})

    async def agent(name: str, think_first: bool) -> None:
        if think_first:
            await tf.gate(GateKind.LLM_DELIVER)
        with tf.transaction(name):
            n = await state.get("n")
            await state.set("n", n + 1)

    await asyncio.gather(agent("a", False), agent("b", True))
    env.invariant(state.snapshot()["n"] == 2, f"counter is {state.snapshot()['n']}, want 2")


def _result(trace: list[Event], history: History | None = None) -> ScheduleResult:
    return ScheduleResult("fifo", 0, [e.id for e in trace], trace, history or History(), [])


def _ev(i: int, task: str, kind: GateKind, key: str | None = None) -> Event:
    return Event(i, task, kind, key)


# ---------------------------------------------------------------------------
# the happens-before relation on small hand-made traces


def test_program_order_and_enabled_by() -> None:
    r = GateKind.STATE_READ
    w = GateKind.STATE_WRITE
    trace = [_ev(0, "a", r, "x"), _ev(1, "b", r, "x"), _ev(2, "a", w, "x"), _ev(3, "c", w, "x")]
    # event 3 (task c) first shows up after step 2: whatever step 2 ran woke it
    enabled = [frozenset({0, 1}), frozenset({1, 2}), frozenset({2}), frozenset({3})]
    obs = Observation(_result(trace), enabled, [0, 0, 0, 0])
    hb = happens_before(obs)
    assert hb.ordered(0, 2)  # program order of a
    assert (0, "program-order") in hb.edges[2]
    assert (2, "enabled-by") in hb.edges[3]
    assert hb.ordered(0, 3)  # transitively
    assert hb.concurrent(0, 1)
    assert hb.concurrent(1, 2)
    assert hb.concurrent(1, 3)
    assert not hb.ordered(2, 0)


def test_join_edge_orders_every_finished_child() -> None:
    d = GateKind.LLM_DELIVER
    trace = [_ev(0, "main.1", d), _ev(1, "main.2", d), _ev(2, "main", GateKind.STATE_READ, "x")]
    enabled = [frozenset({0, 1}), frozenset({1}), frozenset({2})]
    finished = [frozenset(), frozenset({"main.1"}), frozenset({"main.1", "main.2"})]
    obs = Observation(_result(trace), enabled, [0, 0, 0], finished)
    hb = happens_before(obs)
    # "enabled by" alone only sees the last child; the join sees both
    assert (1, "enabled-by") in hb.edges[2]
    assert (0, "join") in hb.edges[2]
    assert hb.ordered(0, 2)
    assert hb.ordered(1, 2)


def test_without_step_boundaries_only_program_order_is_used() -> None:
    w = GateKind.STATE_WRITE
    trace = [_ev(0, "a", w, "x"), _ev(1, "b", w, "x"), _ev(2, "a", w, "y")]
    obs = Observation.from_result(_result(trace))
    hb = happens_before(obs)
    assert hb.ordered(0, 2)
    assert hb.concurrent(0, 1)
    assert hb.concurrent(1, 2)
    cands = predict_races(obs, hb)
    assert [(c.i, c.j, c.reason) for c in cands] == [(0, 1, "ww-conflict")]


def test_reasons_follow_the_footprints() -> None:
    history = History()
    history.record("a", OpType.INVOKE, "tool", key="t-1", value={"name": "x"})
    history.record("b", OpType.INVOKE, "tool", key="t-2", value={"name": "y"})
    trace = [
        _ev(0, "a", GateKind.TOOL_START, "tool:x"),
        _ev(1, "b", GateKind.TOOL_START, "tool:y"),
        _ev(2, "a", GateKind.STATE_READ, "k"),
        _ev(3, "b", GateKind.STATE_WRITE, "k"),
        _ev(4, "c", GateKind.LLM_DELIVER),
    ]
    enabled = [frozenset({0, 1, 4}), frozenset({1, 2, 4}), frozenset({2, 3, 4})]
    enabled += [frozenset({3, 4}), frozenset({4})]
    obs = Observation(_result(trace, history), enabled, [0, 1, 2, 2, 2])
    reasons = {(c.i, c.j): c.reason for c in predict_races(obs, dedupe=False)}
    assert reasons[(0, 1)] == "tool-order"
    assert reasons[(2, 3)] == "rw-conflict"
    assert reasons[(0, 4)] == "unkeyed"
    assert (0, 2) not in reasons  # same task


# ---------------------------------------------------------------------------
# predict and confirm on real programs


def test_core_lost_update_race_is_predicted_and_confirmed() -> None:
    report = tf.predict(core.lost_update, seed=0)
    assert report.observed.strategy == "fifo"
    rw = [c for c in report.candidates if c.reason in ("rw-conflict", "ww-conflict")]
    assert rw, report.describe()
    assert report.harmful
    kinds = {k for c in report.harmful for k in c.kinds}
    assert "G-single" in kinds
    # some reversal serialises the two agents: the analysis also sees benign orders
    assert any(c.verdict == BENIGN for c in report.confirmations)
    assert report.counts()["replays"] == len(report.confirmations)


def test_a_race_fifo_misses_is_confirmed_from_the_fifo_run() -> None:
    report = predict(late_lost_update)
    assert not report.observed.failed
    first = report.first_harmful({"G-single", "invariant"})
    assert first == 1, report.describe()
    cand = report.harmful[0].candidate
    assert cand.reason == "rw-conflict"
    assert (cand.first.kind, cand.second.kind) == (GateKind.STATE_WRITE, GateKind.STATE_READ)


def test_the_twin_has_no_confirmed_harmful_race() -> None:
    for twin in (core.lost_update_twin, lost_update_fixed):
        report = predict(twin)
        assert not report.observed.failed
        assert not report.harmful, report.describe()
        assert all(c.verdict in (BENIGN, INFEASIBLE) for c in report.confirmations)


def test_saved_harmful_schedule_replays_the_violation(tmp_path: Path) -> None:
    report = predict(late_lost_update)
    paths = report.save(tmp_path)
    assert paths
    assert paths[0].exists()
    data = load_schedule(paths[0])
    again = tf.replay(late_lost_update, data["choices"], seed=data["seed"])
    assert again.error is None
    assert {v.kind for v in again.violations} == set(report.harmful[0].kinds)
    assert again.signature() == report.harmful[0].result.signature()


async def cancel_after_reply(env: tf.Env) -> None:
    """Under FIFO the user's cancel wins. If the reply is delivered first and the cancel
    lands before the turn is saved, the reply is lost."""
    delivered: list[str] = []
    saved: list[str] = []

    async def user() -> None:
        await tf.gate(GateKind.CRASH, "cancel")
        task.cancel()

    async def turn() -> None:
        await tf.gate(GateKind.LLM_DELIVER)
        delivered.append("reply")
        await tf.gate(GateKind.PERSIST_WRITE, "session")
        saved.append("reply")

    canceller = asyncio.ensure_future(user())
    task = asyncio.ensure_future(turn())
    await asyncio.gather(canceller, task, return_exceptions=True)
    env.invariant(delivered == saved, f"delivered {delivered} but saved {saved}")


def test_a_cancel_is_reversed_by_a_disable_candidate() -> None:
    report = predict(cancel_after_reply)
    assert not report.observed.failed
    disables = [c for c in report.candidates if c.reason == "disable"]
    assert [c.follow for c in disables] == [False, True]
    verdicts = {c.candidate.follow: c.verdict for c in report.confirmations}
    assert verdicts[False] == HARMFUL  # reply delivered, then cancelled before the save
    assert verdicts[True] == BENIGN  # the whole turn ran before the cancel


def test_cli_predict_saves_replayable_schedules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["predict", "bench.programs.core:read_skew", "--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert "confirmed-harmful" in out
    assert "candidate(s)" in out
    saved = sorted(tmp_path.glob("predict-*.json"))
    assert saved
    assert main(["replay", str(saved[0])]) == 1
    assert "G-single" in capsys.readouterr().out


def test_cli_predict_on_a_clean_program(tmp_path: Path) -> None:
    code = main(["predict", "bench.programs.core:lost_update_twin", "--out", str(tmp_path)])
    assert code == 0
    assert not list(tmp_path.glob("predict-*.json"))
