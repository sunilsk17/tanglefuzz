from __future__ import annotations

import pytest

pytest.importorskip("google.adk")

import tanglefuzz as tf
from tanglefuzz import checkers

from . import adk_programs as p


def kinds(report: tf.Report) -> set[str]:
    return {v.kind for f in report.failures for v in f.violations}


def test_deleted_key_comes_back() -> None:
    report = tf.explore(p.deleted_key_returns, strategy="fifo", schedules=1)
    (failure,) = report.failures
    assert "session stored {'apple': 1, 'pear': 2}" in str(failure.violations)
    assert failure.deterministic is True


def test_tool_reordering() -> None:
    assert tf.explore(p.tool_reordering, strategy="fifo", schedules=3).ok
    report = tf.explore(p.tool_reordering, strategy="pos", schedules=20, checks=checkers.ALL_CHECKS)
    assert {"A6-tool-effect-reordering", "invariant"} <= kinds(report)


@pytest.mark.filterwarnings("ignore:ParallelAgent is deprecated:DeprecationWarning")
def test_shared_state_lost_updates() -> None:
    assert "visits=1" in str(tf.explore(p.parallel_tool_counter, strategy="fifo").failures)
    assert "visits=1" in str(tf.explore(p.parallel_agents_counter, strategy="fifo").failures)
    assert tf.explore(p.parallel_tool_counter_twin, strategy="pos", schedules=20).ok


def test_scalar_merge_order_needs_control() -> None:
    assert tf.explore(p.serialized_scalar_writes, strategy="fifo", schedules=3).ok
    report = tf.explore(p.serialized_scalar_writes, strategy="pos", schedules=30)
    assert "tools last wrote visits=2, stored 1" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True


def test_abort_drops_finished_call() -> None:
    assert tf.explore(p.abort_keeps_finished_call, strategy="fifo", schedules=3).ok
    report = tf.explore(p.abort_keeps_finished_call, strategy="pos", schedules=30)
    assert "finished create_ticket lost its state change" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True


def test_workflow_join_mixes_iterations() -> None:
    assert tf.explore(p.join_mixes_iterations, strategy="fifo", schedules=3).ok
    report = tf.explore(p.join_mixes_iterations, strategy="pos", schedules=30)
    assert "'slow_a': 'a<iter1>'" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True
    assert tf.explore(p.join_mixes_iterations_twin, strategy="pos", schedules=30).ok


async def _two_models_one_turn_each(env: tf.Env) -> None:
    from google.adk.models.llm_request import LlmRequest

    from tanglefuzz.adapters import adk as tadk

    for prefix in ("a", "b"):
        model = tadk.ScriptedLlm(policy=tadk.calls(("t", {}), ("u", {}), prefix=prefix))
        async for _ in model.generate_content_async(LlmRequest()):
            pass
    ctl = tf.current()
    assert ctl is not None
    batches = ctl.meta["adk.batches"]
    env.invariant(batches["a_0"][0] != batches["b_0"][0], f"shared batch id: {batches}")


def test_batches_of_different_models_are_distinct() -> None:
    # two agents' first responses must not count as one batch (false A6 reports)
    assert tf.explore(_two_models_one_turn_each, strategy="fifo", schedules=1).ok
