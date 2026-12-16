from __future__ import annotations

import pytest

pytest.importorskip("mcp.shared.jsonrpc_dispatcher")

import tanglefuzz as tf

from . import mcp_programs as p

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def kinds(report: tf.Report) -> set[str]:
    return {v.kind for f in report.failures for v in f.violations}


def test_progress_after_result_needs_control() -> None:
    assert tf.explore(p.progress_after_result, strategy="fifo", schedules=3).ok
    report = tf.explore(p.progress_after_result, strategy="pos", schedules=30)
    assert "invariant" in kinds(report)
    assert report.failures[0].deterministic is True
    assert tf.explore(p.progress_after_result_twin, strategy="pos", schedules=30).ok


def test_cancel_hits_other_id() -> None:
    report = tf.explore(p.cancel_hits_other_id, strategy="fifo", schedules=1)
    (failure,) = report.failures
    assert {"cancel-wrong-target", "invariant"} <= {v.kind for v in failure.violations}
    messages = [v.message for v in failure.violations]
    assert any(m.startswith("cancel for '7' left 7 unanswered") for m in messages)
    assert "server: cancel for mcp:'7' cancelled mcp:7" in messages
    assert failure.deterministic is True
    assert tf.explore(p.cancel_hits_other_id_twin, strategy="pos", schedules=20).ok


def test_cancel_racing_completion_is_fixed_in_2x() -> None:
    for strategy in ("pos", "pct", "random"):
        report = tf.explore(p.cancel_races_completion, strategy=strategy, schedules=30)
        assert report.ok, report.summary()


def test_reused_id_over_http_loses_a_request() -> None:
    report = tf.explore(p.reused_id_over_http, strategy="fifo", schedules=1)
    assert "caller 'first' got []" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True
    assert tf.explore(p.reused_id_over_http_twin, strategy="pos", schedules=20).ok


def test_shared_server_keeps_clients_apart() -> None:
    assert tf.explore(p.shared_server_isolation, strategy="pos", schedules=20).ok
    assert tf.explore(p.shared_http_manager_isolation, strategy="pos", schedules=20).ok


def test_parallel_tool_calls_lose_an_update() -> None:
    report = tf.explore(p.parallel_tool_counter, strategy="fifo", schedules=1)
    assert {"G-single", "invariant"} <= kinds(report)
    assert tf.explore(p.parallel_tool_counter_twin, strategy="pos", schedules=30).ok


def test_gates_record_the_protocol() -> None:
    result = tf.run_schedule(p.parallel_tool_counter_twin, tf.make_strategy("fifo"), seed=0)
    ops = {(e.kind.value, e.detail.get("op")) for e in result.trace}
    assert {("route", "send"), ("route", "deliver"), ("tool.start", None)} <= ops
    assert ("tool.commit", None) in ops
    calls = [o for o in result.history if o.f == "tool"]
    assert len(calls) == 4  # two calls, each start and commit
    assert {e.detail.get("side") for e in result.trace if e.kind.value == "route"} == {
        "client",
        "server",
    }


def test_patches_are_removed_after_a_run() -> None:
    from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher

    before = JSONRPCDispatcher._write
    tf.run_schedule(p.parallel_tool_counter_twin, tf.make_strategy("fifo"), seed=0)
    assert JSONRPCDispatcher._write is before
