from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

pytest.importorskip("langmem")

import tanglefuzz as tf
from tanglefuzz.adapters import langmem as tlm

from . import langmem_programs as p


def kinds(report: tf.Report) -> set[str]:
    return {v.kind for f in report.failures for v in f.violations}


def test_profile_lost_update_227() -> None:
    (failure,) = tf.explore(p.profile_lost_update, strategy="fifo", schedules=1).failures
    assert {v.kind for v in failure.violations} == {"G-single", "invariant"}
    assert "lost update on 'store:memories/alice/profile'" in str(failure.violations)
    assert failure.deterministic is True


def test_cold_start_duplicates_227() -> None:
    report = tf.explore(p.cold_start_duplicates, strategy="pos", schedules=30)
    assert kinds(report) == {"G-single", "invariant"}
    assert "store:memories/alice/*" in str(report.failures[0].violations)
    assert "Alice lives in Berlin', 'Alice lives in Paris" in str(report.failures[0].violations)


def test_delete_resurrected_217() -> None:
    report = tf.explore(p.deleted_memory_resurrected, strategy="random", schedules=30)
    assert kinds(report) == {"G-single", "invariant"}
    assert "is back" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True


@pytest.mark.parametrize(
    "program",
    [p.profile_lost_update_twin, p.cold_start_duplicates_twin, p.deleted_memory_resurrected_twin],
)
def test_twins_are_clean(program: Callable[[tf.Env], Any]) -> None:
    for strategy in ("random", "pos"):
        report = tf.explore(program, strategy=strategy, schedules=20)
        assert report.ok, report.summary()


def test_gates_and_transactions() -> None:
    result = tf.run_schedule(p.profile_lost_update, tf.make_strategy("fifo"), seed=0)
    ops = {(e.kind, e.detail.get("op")) for e in result.trace}
    assert {
        (tf.GateKind.STATE_READ, "search"),
        (tf.GateKind.STATE_WRITE, "put"),
        (tf.GateKind.LLM_DELIVER, None),
    } <= ops
    txns = {op.txn for op in result.history if op.f in ("read", "write")}
    assert {"langmem.manager#1", "langmem.manager#2", "seed", "check"} <= txns
    again = tf.run_schedule(p.profile_lost_update, tf.make_strategy("fifo"), seed=0)
    assert result.signature() == again.signature()


def test_works_outside_tanglefuzz() -> None:
    async def main() -> list[Any]:
        store = tlm.MemoryStore()
        await store.aput(p.NS, "a", {"kind": "Memory", "content": {"content": "x"}})
        await store.adelete(p.NS, "a")
        store.put(p.NS, "b", {"kind": "Memory", "content": {"content": "y"}})
        return [d.key for d in await store.asearch(p.NS)]

    assert asyncio.run(main()) == ["b"]


def test_policy_helpers() -> None:
    from langchain_core.messages import HumanMessage, SystemMessage

    messages = [
        SystemMessage('<existing>\n<instance id=abc schema_type="Memory">\n{"content": "x"}\n'
                      "</instance>\n</existing>"),
        HumanMessage("instructions <session_1>\nuser: hi\n</session_1>"),
    ]  # fmt: skip
    assert tlm.instances(messages) == [("abc", "Memory", '{"content": "x"}')]
    assert tlm.conversation(messages) == "user: hi"
    assert tlm.patch("abc", content="y")[1]["patches"] == [
        {"op": "replace", "path": "/content", "value": "y"}
    ]
    assert tlm.remove("abc") == ("RemoveDoc", {"json_doc_id": "abc"})
    reply = tlm.manager_policy(lambda convo, existing: [tlm.insert("Memory", content=convo)])
    assert reply(messages).tool_calls[0]["args"] == {"content": "user: hi"}
