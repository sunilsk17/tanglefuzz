from __future__ import annotations

import pytest

pytest.importorskip("agent_framework")

import tanglefuzz as tf
from tanglefuzz import checkers

from . import maf_programs as p


def kinds(report: tf.Report) -> set[str]:
    return {v.kind for f in report.failures for v in f.violations}


def test_agent_parallel_function_calls_reorder() -> None:
    fifo = tf.explore(p.agent_tool_reordering, strategy="fifo", schedules=3)
    assert fifo.ok, fifo.summary()
    report = tf.explore(
        p.agent_tool_reordering, strategy="pos", schedules=20, checks=checkers.ALL_CHECKS
    )
    assert {"A6-tool-effect-reordering", "invariant"} <= kinds(report)
    assert report.failures[0].deterministic is True


def test_streamed_agent_run_is_controlled_too() -> None:
    fifo = tf.explore(p.agent_tool_reordering_streamed, strategy="fifo", schedules=3)
    assert fifo.ok, fifo.summary()
    report = tf.explore(p.agent_tool_reordering_streamed, strategy="pos", schedules=20)
    assert "effects ran as" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True


def test_superstep_siblings_see_pending_writes() -> None:
    report = tf.explore(p.superstep_sees_sibling_writes, strategy="pos", schedules=10)
    assert len(report.failures) == 1  # stop_after=1; fails on every schedule
    assert "superstep outputs [1, 2]" in str(report.failures[0].violations)


def test_superstep_with_await_is_schedule_dependent() -> None:
    report = tf.explore(
        p.superstep_counter_with_await, strategy="pos", schedules=40, stop_after=None
    )
    messages = str([v.message for f in report.failures for v in f.violations])
    assert "G-single" in kinds(report)
    assert "superstep outputs [1, 2]" in messages
    assert report.schedules_run - len(report.failures) == 0  # [1, 1] still a violation


def test_stale_fan_in_on_reused_workflow() -> None:
    report = tf.explore(p.stale_fan_in_on_reuse, strategy="fifo", schedules=1)
    (failure,) = report.failures
    assert "a:skip-b" in failure.violations[0].message
