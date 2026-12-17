from __future__ import annotations

import importlib.metadata

import pytest

pytest.importorskip("agents")

import tanglefuzz as tf
from tanglefuzz import checkers
from tanglefuzz.adapters import openai_agents as toa

from . import oa_programs as p


def kinds(report: tf.Report) -> set[str]:
    return {v.kind for f in report.failures for v in f.violations}


def sdk_version() -> tuple[int, ...]:
    return tuple(int(x) for x in importlib.metadata.version("openai-agents").split(".")[:3])


def test_parallel_function_tools_reorder_effects() -> None:
    fifo = tf.explore(p.tool_reordering, strategy="fifo", schedules=3, checks=checkers.ALL_CHECKS)
    assert fifo.ok
    report = tf.explore(p.tool_reordering, strategy="pos", schedules=20, checks=checkers.ALL_CHECKS)
    assert {"A6-tool-effect-reordering", "invariant"} <= kinds(report)
    assert report.failures[0].deterministic is True


def test_streamed_run_is_controlled_too() -> None:
    fifo = tf.explore(p.tool_reordering_streamed, strategy="fifo", schedules=3)
    assert fifo.ok, fifo.summary()
    report = tf.explore(p.tool_reordering_streamed, strategy="pos", schedules=20)
    assert "effects ran as" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True


def test_shared_run_context_lost_update() -> None:
    report = tf.explore(p.context_lost_update, strategy="fifo", schedules=1)
    (failure,) = report.failures
    assert {v.kind for v in failure.violations} == {"G-single", "invariant"}
    assert "lost update on 'context.budget'" in str(failure.violations)


def test_guardrail_trip_keeps_finished_sibling_call() -> None:
    """openai-agents-python #5327: fixed in 0.24.0; 0.20.0-0.23.1 drop the finished
    call (lost-effect in about half of the POS/PCT schedules, never under FIFO)."""
    fifo = tf.explore(p.guardrail_drops_finished_call, strategy="fifo", schedules=3)
    assert fifo.ok
    report = tf.explore(
        p.guardrail_drops_finished_call, strategy="pos", schedules=30, stop_after=None
    )
    if sdk_version() >= (0, 24, 0):
        assert report.ok, report.summary()
    else:
        assert kinds(report) == {"lost-effect"}
        assert report.failures[0].deterministic is True


def test_session_protocol() -> None:
    items = [
        {"type": "function_call", "call_id": "a"},
        {"type": "function_call_output", "call_id": "b"},
    ]
    assert [v.kind for v in toa.session_protocol(items)] == [
        "protocol-orphan-call",
        "protocol-orphan-output",
    ]
    paired = [items[0], {"type": "function_call_output", "call_id": "a"}]
    assert toa.session_protocol(paired) == []


def test_hunt_sibling_exception_is_clean() -> None:
    for strategy in ("pos", "pct"):
        report = tf.explore(
            p.sibling_exception_keeps_finished_call, strategy=strategy, schedules=30
        )
        assert report.ok, report.summary()


def test_hunt_timeout_drops_finished_call() -> None:
    """Observed behaviour (FINDINGS O4), not a confirmed bug."""
    report = tf.explore(p.timeout_drops_finished_call, strategy="fifo", schedules=1)
    (failure,) = report.failures
    assert [v.kind for v in failure.violations] == ["lost-effect"]


def test_hunt_two_runs_one_session_interleave() -> None:
    """Observed behaviour (FINDINGS O5): turns interleave; FIFO hits it every time."""
    report = tf.explore(p.two_runs_one_session, strategy="fifo", schedules=1)
    assert "session order ['user', 'user', 'assistant', 'assistant']" in str(
        report.failures[0].violations
    )


class _CustomTraceProvider:
    """A user's own trace provider: only the public ``TraceProvider`` interface."""

    def __init__(self, inner: object) -> None:
        self.inner = inner
        self.disabled = False
        self.seen: list[bool] = []

    def set_disabled(self, disabled: bool) -> None:
        self.disabled = disabled

    def is_disabled(self) -> bool:
        return self.disabled

    def __getattr__(self, name: str) -> object:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.inner, name)


def test_runs_with_a_custom_trace_provider() -> None:
    from agents.tracing import get_trace_provider, set_trace_provider

    default = get_trace_provider()
    custom = _CustomTraceProvider(default)

    async def program(env: tf.Env) -> None:
        custom.seen.append(custom.disabled)

    set_trace_provider(custom)  # type: ignore[arg-type]
    try:
        report = tf.explore(program, strategy="fifo", schedules=1)
    finally:
        set_trace_provider(default)
    assert report.ok, report.failures
    assert custom.seen == [True]  # tracing is off during the schedule
    assert custom.disabled is False  # and restored afterwards
