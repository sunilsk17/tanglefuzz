from __future__ import annotations

import pytest

pytest.importorskip("langgraph")

import tanglefuzz as tf
from tanglefuzz import checkers

from . import lg_programs as p


def kinds(report: tf.Report) -> set[str]:
    return {v.kind for f in report.failures for v in f.violations}


def test_toolnode_reordering_needs_exploration() -> None:
    """2606.17182 §V-L. Equal latencies: the default order hides the bug; exploration
    finds it at once; the transcript order stays correct (the paper's 33/33)."""
    fifo = tf.explore(p.toolnode_pipeline, strategy="fifo", schedules=3, checks=checkers.ALL_CHECKS)
    assert fifo.ok
    for strategy in ("pos", "pct", "random"):
        report = tf.explore(
            p.toolnode_pipeline, strategy=strategy, schedules=20, checks=checkers.ALL_CHECKS
        )
        assert "A6-tool-effect-reordering" in kinds(report)
        failure = report.failures[0]
        assert failure.deterministic is True
        assert not any("transcript order" in v.message for v in failure.violations)


def test_toolnode_reordering_with_latencies_on_virtual_time() -> None:
    report = tf.explore(
        p.toolnode_pipeline_latency, strategy="fifo", schedules=1, checks=checkers.ALL_CHECKS
    )
    (failure,) = report.failures
    assert "enable_live_traffic', 'build_search_index', 'seed_reference_data'" in str(
        failure.violations
    )


def test_issue_8517_async_toolnode_ignores_max_concurrency() -> None:
    report = tf.explore(p.toolnode_concurrency_cap, strategy="fifo", schedules=1)
    assert "4 tools ran at once with max_concurrency=1" in str(report.failures[0].violations)


def test_issue_9556_command_messages_between_tool_results() -> None:
    report = tf.explore(p.toolnode_command_messages, schedules=3)
    assert kinds(report) == {"protocol-tool-results"}


def test_issue_7129_parent_commands_lose_results() -> None:
    report = tf.explore(p.toolnode_parent_commands, schedules=3)
    assert "parent received ['a']" in str(report.failures[0].violations)


def test_store_lost_update_is_named() -> None:
    report = tf.explore(p.store_parallel_counter, strategy="pos", schedules=50)
    assert {"G-single", "invariant"} <= kinds(report)
    assert report.failures[0].deterministic is True


def test_runs_are_fully_deterministic() -> None:
    a = tf.run_schedule(p.toolnode_pipeline, tf.POS(), seed=3, checks=checkers.ALL_CHECKS)
    b = tf.run_schedule(p.toolnode_pipeline, tf.POS(), seed=3, checks=checkers.ALL_CHECKS)
    assert [str(v) for v in a.violations] == [str(v) for v in b.violations]
    assert [o.value for o in a.history] == [o.value for o in b.history]


def test_sync_toolnode_reordering_in_thread_mode() -> None:
    fifo = tf.explore(p.toolnode_pipeline_sync, strategy="fifo", schedules=2)
    assert fifo.ok, fifo.summary()
    report = tf.explore(
        p.toolnode_pipeline_sync, strategy="pos", schedules=20, checks=checkers.ALL_CHECKS
    )
    assert "A6-tool-effect-reordering" in kinds(report)
    assert report.failures[0].deterministic is True


def test_9676_parallel_node_reruns_after_hitl_resume() -> None:
    """FINDINGS L5: thread mode plus race points on PregelLoop.checkpoint_pending_writes.
    Confirmed without tanglefuzz too (34/3000 runs at a 1 us GIL switch interval)."""
    report = tf.explore(p.hitl_parallel_exit, strategy="fifo", schedules=1)
    (failure,) = report.failures
    found = {v.kind for v in failure.violations}
    assert {"G-single", "invariant"} <= found
    assert "node runs {'a': 2, 'b': 1}" in str(failure.violations)
    assert failure.deterministic is True
    # with durability="async" the pending write is lost too, but the checkpointer
    # already holds it, so nothing re-runs
    report = tf.explore(p.hitl_parallel_async, strategy="pos", schedules=20, stop_after=None)
    assert kinds(report) == {"G-single"}
    # without race points, put_writes is atomic between scheduling points: clean
    assert tf.explore(p.hitl_parallel_exit_no_race_points, strategy="pos", schedules=20).ok


def test_sync_durability_does_not_order_writes() -> None:
    assert tf.explore(p.sync_durability_write_order, strategy="fifo", schedules=3).ok
    report = tf.explore(p.sync_durability_write_order, strategy="pos", schedules=30)
    assert "stored before 1 write(s) of its parent" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True


def test_agent_middleware_without_langchain(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from tanglefuzz.adapters import langgraph as tlg

    pytest.importorskip("langchain.agents.middleware")
    assert hasattr(tlg.agent_middleware(), "awrap_tool_call")
    # tanglefuzz[langgraph] does not install langchain (create_agent lives there)
    monkeypatch.setitem(sys.modules, "langchain.agents.middleware", None)
    with pytest.raises(ImportError, match=r"agent_middleware needs langchain: pip install"):
        tlg.agent_middleware()
