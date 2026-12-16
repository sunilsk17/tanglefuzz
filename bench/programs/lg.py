"""LangGraph twins: the corpus programs in tests/adapters/lg_programs.py, fixed the way
an application would fix them."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool

import tanglefuzz as tf
from tanglefuzz.adapters import langgraph as tlg
from tests.adapters.lg_programs import PIPELINE, _agent_graph, _pipeline_tools


async def toolnode_pipeline_twin(env: tf.Env) -> None:
    """The model issues one order-dependent call per turn, so ToolNode never runs two
    at once."""
    infra: list[str] = []
    steps = [tlg.tool_calls((n, {}), prefix=n) for n in PIPELINE]
    model = tlg.ScriptedChatModel(policy=tlg.sequence(*steps, "deployed"))
    graph = _agent_graph(model, _pipeline_tools(infra))
    out = await graph.ainvoke({"messages": [("user", "deploy")]})
    order = [m.name for m in out["messages"] if m.type == "tool"]
    env.invariant(order == PIPELINE, f"transcript order changed: {order}")
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


async def store_parallel_counter_twin(env: tf.Env) -> None:
    """Each parallel call counts under its own Store key; the total is their sum."""
    from langgraph.store.memory import InMemoryStore

    store = tlg.GatedStore(InMemoryStore())

    @tool
    async def add_visit(who: str) -> str:
        """Counts a visit in the shared store."""
        item = await store.aget(("stats", who), "visits")
        n = item.value["n"] if item else 0
        await tf.gate(tf.GateKind.LLM_DELIVER)
        await store.aput(("stats", who), "visits", {"n": n + 1})
        return f"visits={n + 1}"

    model = tlg.ScriptedChatModel(
        policy=tlg.sequence(
            tlg.tool_calls(("add_visit", {"who": "a"}), ("add_visit", {"who": "b"})), "done"
        )
    )
    await _agent_graph(model, [add_visit]).ainvoke({"messages": [("user", "x")]})
    total = 0
    for who in "ab":
        item: Any = await store.inner.aget(("stats", who), "visits")
        total += item.value["n"] if item else 0
    env.invariant(total == 2, f"visits={total}")
