"""Protocol oracles: session guarantees, approvals, budgets, tenants, request/response."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import tanglefuzz as tf
from tanglefuzz import checkers
from tanglefuzz.events import History, OpType


def kinds(vs: list[checkers.Violation]) -> list[str]:
    return sorted(v.kind for v in vs)


def rw(
    h: History, f: str, key: str, wid: str | None, *, session: str | None = None, **tags: Any
) -> None:
    h.record("p", OpType.OK, f, key=key, write_id=wid, txn="p", session=session, **tags)


# 1. session guarantees -------------------------------------------------------------


def test_read_your_writes_violation() -> None:
    h = History()
    rw(h, "write", "k", "w1", session="s")
    rw(h, "read", "k", None, session="s")  # the agent's own write is not visible
    (v,) = checkers.session_guarantees(h)
    assert v.kind == "session-read-your-writes"
    assert v.ops == (0, 1)


def test_monotonic_reads_violation() -> None:
    h = History()
    rw(h, "write", "k", "w1")
    rw(h, "write", "k", "w2")
    rw(h, "read", "k", "w2", session="s")
    rw(h, "read", "k", "w1", session="s")
    assert kinds(checkers.session_guarantees(h)) == ["session-monotonic-reads"]


def test_session_guarantees_clean() -> None:
    h = History()
    rw(h, "write", "k", "w1", session="s")
    rw(h, "read", "k", "w1", session="s")
    rw(h, "write", "k", "w2", session="other")
    rw(h, "read", "k", "w2", session="s")
    rw(h, "read", "k", None, session="third")  # another session may lag behind
    rw(h, "read", "k", None)  # untagged ops are never checked
    assert checkers.session_guarantees(h) == []


async def _cache_session(env: tf.Env) -> None:
    ctl = env.controller
    with tf.session("user-1"):
        ctl.write("mem.k", "v1")
        ctl.read("mem.k", None, version=None)  # served from a stale replica


def test_session_context_manager_tags_ops() -> None:
    result = tf.run_schedule(_cache_session, tf.Fifo(), seed=0, checks=checkers.ALL_CHECKS)
    assert {op.session for op in result.history} == {"user-1"}
    assert result.history[0].to_dict()["session"] == "user-1"
    assert kinds(result.violations) == ["session-read-your-writes"]
    # opt-in: not part of the default checks
    assert tf.run_schedule(_cache_session, tf.Fifo(), seed=0).violations == []


# 2. approval integrity -----------------------------------------------------------------


def approval(h: History, aid: str, call: str, decision: str | None = None) -> None:
    if decision is None:
        h.record("p", OpType.INVOKE, "approval", key=aid, value={"call": call})
    else:
        h.record("p", OpType.OK, "approval", key=aid, value={"call": call, "decision": decision})


def run_tool(h: History, call: str) -> None:
    h.record("p", OpType.INVOKE, "tool", key=call, value={"name": call})
    h.record("p", OpType.OK, "tool", key=call, value={"name": call})


def test_approval_violations() -> None:
    h = History()
    approval(h, "a1", "c1")
    approval(h, "a2", "c2")
    approval(h, "a1", "c2", "approve")  # a1 was shown for c1
    run_tool(h, "c2")  # no approval shown for c2 approved it
    approval(h, "a3", "c3")
    approval(h, "a3", "c3", "reject")
    approval(h, "a3", "c3", "approve")  # resolved twice
    run_tool(h, "c3")  # ran after the reject
    run_tool(h, "c1")  # never approved
    assert kinds(checkers.approval_integrity(h)) == [
        "approval-after-reject",
        "approval-double-resolution",
        "approval-mismatch",
        "approval-missing",
        "approval-missing",
    ]


def test_approval_clean() -> None:
    h = History()
    approval(h, "a1", "c1")
    approval(h, "a2", "c2")
    approval(h, "a2", "c2", "reject")
    approval(h, "a1", "c1", "approve")
    run_tool(h, "c1")
    run_tool(h, "ungated")  # calls that never needed an approval are not checked
    assert checkers.approval_integrity(h) == []


async def _approval_program(env: tf.Env) -> None:
    ctl = env.controller
    ctl.approval_requested("a1", "c1")
    ctl.approval_resolved("a1", "c1", True)
    ctl.tool_start("c1", "delete")
    ctl.tool_commit("c1", "delete")


def test_approval_helpers_in_a_program() -> None:
    assert tf.run_schedule(_approval_program, tf.Fifo(), seed=0).violations == []
    loop = tf.TangleLoop()
    try:
        with pytest.raises(ValueError, match="decision"):
            tf.Controller(tf.Fifo(), loop).approval_resolved("a", "c", "maybe")
    finally:
        loop.close()


# 3. budgets ---------------------------------------------------------------------------


async def _budget_program(env: tf.Env, spend: list[float], final: float) -> None:
    budget = env.budget("tokens", 100)
    for amount in spend:
        budget.debit(amount)
    budget.balance(final)


def test_budget_overdraw_and_mismatch() -> None:
    async def program(env: tf.Env) -> None:
        await _budget_program(env, [60, 60], 40)  # lost update hides the overdraw

    result = tf.run_schedule(program, tf.Fifo(), seed=0)
    assert kinds(result.violations) == ["budget-mismatch", "budget-overdraw"]


def test_budget_clean() -> None:
    async def program(env: tf.Env) -> None:
        await _budget_program(env, [60, 30, -10], 20)

    assert tf.run_schedule(program, tf.Fifo(), seed=0).violations == []


def test_negative_balance_without_opened_budget() -> None:
    h = History()
    h.record("p", OpType.INFO, "budget", key="b", value={"balance": -1})
    assert kinds(checkers.budget_invariant(h)) == ["budget-overdraw"]


# 4. tenant isolation -----------------------------------------------------------------


def test_tenant_leak() -> None:
    h = History()
    rw(h, "write", "cache.answer", "w1", tenant="acme")
    rw(h, "read", "cache.answer", "w1", tenant="acme")
    rw(h, "read", "cache.answer", "w1", tenant="globex")
    rw(h, "read", "cache.answer", "w1", tenant="globex")  # reported once
    (v,) = checkers.tenant_isolation(h)
    assert v.kind == "tenant-leak"
    assert v.ops == (0, 2)


def test_tenant_rpc_leak_and_clean() -> None:
    h = History()
    h.record("p", OpType.INVOKE, "rpc", key="1", value={"event": "request"}, tenant="a")
    h.record("p", OpType.OK, "rpc", key="1", value={"event": "response"}, tenant="b")
    assert kinds(checkers.tenant_isolation(h)) == ["tenant-leak"]
    clean = History()
    rw(clean, "write", "cfg", "w1")  # untagged writes are shared
    rw(clean, "read", "cfg", "w1", tenant="a")
    rw(clean, "write", "a.x", "w2", tenant="a")
    rw(clean, "read", "a.x", "w2")  # untagged readers are infrastructure
    assert checkers.tenant_isolation(clean) == []


async def _tenants(env: tf.Env) -> None:
    state = env.state("cache")
    with tf.tenant("acme"):
        await state.set("answer", "acme secret")
    with tf.tenant("globex"):
        await state.get("answer")


def test_tenant_context_manager_is_in_default_checks() -> None:
    result = tf.run_schedule(_tenants, tf.Fifo(), seed=0)
    assert kinds(result.violations) == ["tenant-leak"]


# 5. request / response ------------------------------------------------------------------


def rpc(h: History, event: str, rid: str) -> None:
    h.record("p", OpType.OK, "rpc", key=rid, value={"event": event})


def test_request_response_violations() -> None:
    h = History()
    rpc(h, "request", "1")  # no response, no cancel
    rpc(h, "request", "2")
    rpc(h, "response", "2")
    rpc(h, "response", "2")  # twice
    rpc(h, "response", "9")  # never requested
    rpc(h, "request", "3")
    rpc(h, "cancel", "3")
    rpc(h, "cancel-ack", "3")
    rpc(h, "response", "3")  # after the acknowledged cancel
    rpc(h, "request", "4")
    rpc(h, "cancel", "4")
    rpc(h, "cancelled", "5")  # the cancel hit another request
    assert kinds(checkers.request_response(h)) == [
        "rpc-duplicate-response",
        "rpc-missing-response",
        "rpc-response-after-cancel",
        "rpc-unknown-response",
        "rpc-wrong-cancel",
    ]


async def _rpc_clean(env: tf.Env) -> None:
    ctl = env.controller
    for rid in ("1", "2", "3"):
        ctl.request_sent(rid)
    ctl.response_received("1")
    ctl.cancel_sent("2")
    ctl.response_received("2")  # the response won the race: fine, the cancel is not acked
    ctl.cancel_sent("3")
    ctl.request_cancelled("3")
    ctl.cancel_acked("3")


def test_request_response_clean() -> None:
    assert tf.run_schedule(_rpc_clean, tf.Fifo(), seed=0).violations == []


# integration -----------------------------------------------------------------------------


async def _untagged(env: tf.Env) -> None:
    state = env.state("s", {"x": 0})

    async def agent() -> None:
        x = await state.get("x")
        await state.set("x", x + 1)

    await asyncio.gather(agent(), agent())


def test_protocol_checks_silent_without_tags() -> None:
    report = tf.explore(_untagged, schedules=20, checks=checkers.PROTOCOL_CHECKS)
    assert report.ok
    assert set(checkers.PROTOCOL_CHECKS) <= set(checkers.ALL_CHECKS)
    assert checkers.session_guarantees not in checkers.DEFAULT_CHECKS
