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


def issue(h: History, key: str, wid: str, *, session: str) -> None:
    h.record("p", OpType.INVOKE, "write-issue", key=key, write_id=wid, txn="p", session=session)


def test_monotonic_writes_violation() -> None:
    h = History()
    issue(h, "pref", "w1", session="s")  # the user sets pref=A, then pref=B
    issue(h, "pref", "w2", session="s")
    rw(h, "write", "pref", "w2", session="s")  # the store installs B first ...
    rw(h, "write", "pref", "w1", session="s")  # ... then A: A wins
    (v,) = checkers.session_guarantees(h)
    assert v.kind == "session-monotonic-writes"
    assert v.ops == (0, 1)


def test_monotonic_writes_clean() -> None:
    h = History()
    issue(h, "pref", "w1", session="s")
    issue(h, "pref", "w2", session="s")
    rw(h, "write", "pref", "w1", session="s")
    rw(h, "write", "pref", "w2", session="s")
    rw(h, "write", "pref", "w3", session="other")  # another session may come later
    rw(h, "write", "other", "w4", session="s")  # other keys are independent
    assert checkers.session_guarantees(h) == []


def test_writes_follow_reads_violation() -> None:
    h = History()
    issue(h, "thread", "w1", session="a")  # session a posts a question
    rw(h, "read", "thread", "w1", session="b")  # b sees it on a fast replica
    issue(h, "thread", "w2", session="b")  # and replies
    rw(h, "write", "thread", "w2", session="b")  # the reply is installed first
    rw(h, "write", "thread", "w1", session="a")
    kinds_found = kinds(checkers.session_guarantees(h))
    assert kinds_found == ["session-writes-follow-reads"]


def test_writes_follow_reads_clean() -> None:
    h = History()
    issue(h, "thread", "w1", session="a")
    rw(h, "write", "thread", "w1", session="a")
    rw(h, "read", "thread", "w1", session="b")
    issue(h, "thread", "w2", session="b")
    rw(h, "write", "thread", "w2", session="b")
    rw(h, "read", "thread", "w2", session="b")
    assert checkers.session_guarantees(h) == []


def test_issue_order_without_issue_ops_is_trivially_monotonic() -> None:
    h = History()
    rw(h, "read", "k", None, session="s")
    rw(h, "write", "k", "w1", session="s")
    rw(h, "write", "k", "w2", session="s")
    assert checkers.session_guarantees(h) == []


async def _async_store(env: tf.Env) -> None:
    """A memory store that installs each write in a background task: the second write
    can land before the first."""
    ctl = env.controller

    async def install(key: str, value: str, wid: str) -> None:
        await tf.gate(tf.GateKind.PERSIST_WRITE, key)
        ctl.write(key, value, write_id=wid)

    with tf.session("user-1"):
        first = asyncio.ensure_future(install("pref", "A", ctl.write_issued("pref", "A")))
        second = asyncio.ensure_future(install("pref", "B", ctl.write_issued("pref", "B")))
    await asyncio.gather(first, second)


def test_write_issued_helper_finds_monotonic_writes() -> None:
    report = tf.explore(_async_store, schedules=20, checks=checkers.PROTOCOL_CHECKS)
    assert not report.ok
    (failure,) = report.failures
    assert kinds(failure.violations) == ["session-monotonic-writes"]
    issued = [op for op in failure.history if op.f == "write-issue"]
    assert [op.session for op in issued] == ["user-1", "user-1"]
    fifo = tf.run_schedule(_async_store, tf.Fifo(), seed=0, checks=checkers.ALL_CHECKS)
    assert fifo.violations == []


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


def test_budget_every_balance_must_add_up() -> None:
    async def program(env: tf.Env) -> None:
        budget = env.budget("usd", 100)
        budget.debit(40)
        budget.balance(100)  # stale: the debit is not reflected yet
        budget.debit(40)
        budget.balance(20)  # the last balance adds up again

    result = tf.run_schedule(program, tf.Fifo(), seed=0)
    (v,) = result.violations
    assert v.kind == "budget-mismatch"
    assert "100 but 100 - 40 debited so far = 60" in v.message


def test_budget_intermediate_negative_balance() -> None:
    async def program(env: tf.Env) -> None:
        budget = env.budget("usd", 100)
        budget.debit(120)
        budget.balance(-20)  # overdrawn in the middle ...
        budget.debit(-30)
        budget.balance(10)  # ... and back above zero at the end

    result = tf.run_schedule(program, tf.Fifo(), seed=0)
    assert kinds(result.violations) == ["budget-overdraw"]


def test_budget_intermediate_balances_clean() -> None:
    async def program(env: tf.Env) -> None:
        budget = env.budget("usd", 100)
        budget.balance(100)
        left = 100.0
        for amount in (10, 20, -5):
            budget.debit(amount)
            left -= amount
            budget.balance(left)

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


def test_request_ids_scoped_by_connection() -> None:
    async def clean(env: tf.Env) -> None:
        ctl = env.controller
        for conn in ("client-a", "client-b"):
            ctl.request_sent("1", conn=conn)  # both clients use JSON-RPC id 1
        ctl.response_received("1", conn="client-b")
        ctl.response_received("1", conn="client-a")
        ctl.request_sent("1")  # unscoped ids keep their own global scope
        ctl.cancel_sent("1")

    assert tf.run_schedule(clean, tf.Fifo(), seed=0).violations == []

    h = History()
    h.record("p", OpType.INVOKE, "rpc", key="1", value={"event": "request", "conn": "a"})
    h.record("p", OpType.INVOKE, "rpc", key="1", value={"event": "request", "conn": "b"})
    h.record("p", OpType.OK, "rpc", key="1", value={"event": "response", "conn": "a"})
    h.record("p", OpType.OK, "rpc", key="1", value={"event": "response", "conn": "a"})
    h.record("p", OpType.OK, "rpc", key="1", value={"event": "response"})  # no conn: unknown
    found = checkers.request_response(h)
    assert kinds(found) == [
        "rpc-duplicate-response",
        "rpc-missing-response",
        "rpc-unknown-response",
    ]
    assert any("1 on b" in v.message for v in found)


def test_tenant_rpc_matching_uses_the_connection() -> None:
    h = History()
    h.record(
        "p", OpType.INVOKE, "rpc", key="1", value={"event": "request", "conn": "a"}, tenant="t1"
    )
    h.record(
        "p", OpType.INVOKE, "rpc", key="1", value={"event": "request", "conn": "b"}, tenant="t2"
    )
    h.record("p", OpType.OK, "rpc", key="1", value={"event": "response", "conn": "b"}, tenant="t2")
    assert checkers.tenant_isolation(h) == []
    h.record("p", OpType.OK, "rpc", key="1", value={"event": "response", "conn": "a"}, tenant="t2")
    assert kinds(checkers.tenant_isolation(h)) == ["tenant-leak"]


# thread mode ------------------------------------------------------------------------------


def _tagged_threads(env: tf.Env) -> None:
    import concurrent.futures
    import threading

    ctl = env.controller

    def worker(key: str) -> None:
        ctl.write(key, 1)
        tf.gate_sync(tf.GateKind.STATE_READ, key)
        ctl.read(key)

    with tf.session("s1"), tf.tenant("acme"), tf.transaction("parent"):
        thread = threading.Thread(target=worker, args=("t",))
        thread.start()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(worker, "p").result()
    thread.join()
    untagged = threading.Thread(target=worker, args=("u",))
    untagged.start()
    untagged.join()


def test_threads_inherit_session_and_tenant_tags() -> None:
    result = tf.run_schedule(_tagged_threads, tf.Fifo(), seed=0, checks=checkers.ALL_CHECKS)
    assert result.error is None, result.error
    by_key = {op.key: op for op in result.history if op.f == "write"}
    for key in ("t", "p"):
        assert (by_key[key].session, by_key[key].tenant) == ("s1", "acme")
        assert by_key[key].txn != "parent"  # transactions are not inherited
        assert by_key[key].txn == by_key[key].process
    assert (by_key["u"].session, by_key["u"].tenant) == (None, None)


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
