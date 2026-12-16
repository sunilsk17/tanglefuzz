from __future__ import annotations

import pytest

pytest.importorskip("crewai")

import tanglefuzz as tf

from . import crew_programs as p


def test_parallel_listeners_lose_an_update() -> None:
    report = tf.explore(p.parallel_listeners, strategy="fifo", schedules=1, block_timeout=5)
    (failure,) = report.failures
    assert {v.kind for v in failure.violations} == {"G-single", "invariant"}
    assert "lost update on 'flow.n'" in str(failure.violations)
    assert failure.deterministic is True
    random = tf.explore(
        p.parallel_listeners, strategy="random", schedules=30, stop_after=None, block_timeout=5
    )
    assert 0 < len(random.failures) < 30


def test_or_and_listeners_fire_once() -> None:
    for strategy in ("random", "pos"):
        report = tf.explore(p.or_and_listeners, strategy=strategy, schedules=20, block_timeout=5)
        assert report.ok, report.summary()


def test_persisted_state_holds_both_listeners() -> None:
    report = tf.explore(p.persisted_listeners, strategy="random", schedules=20, block_timeout=5)
    assert report.ok, report.summary()


def test_async_tasks_on_one_agent_crash() -> None:
    report = tf.explore(p.async_tasks_same_agent, strategy="random", schedules=10, block_timeout=5)
    assert report.failures, report.summary()
    messages = str([v.message for f in report.failures for v in f.violations])
    assert "Executor is already running" in messages


def test_failed_async_task_leaves_sibling_running() -> None:
    (failure,) = tf.explore(p.failed_async_task_leaves_sibling, strategy="fifo").failures
    assert "sibling task B still finished" in str(failure.violations)
    assert failure.deterministic is True
    report = tf.explore(
        p.failed_async_task_leaves_sibling, strategy="pos", schedules=5, stop_after=None
    )
    assert {v.kind for f in report.failures for v in f.violations} == {"invariant"}
