"""LangGraph programs used by the adapter tests and the known-bug corpus."""

from __future__ import annotations

import asyncio
import operator
from typing import Annotated, Any

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import Command
from typing_extensions import TypedDict

import tanglefuzz as tf
from tanglefuzz.adapters import langgraph as tlg

PIPELINE = [
    "create_database",
    "run_migrations",
    "seed_reference_data",
    "build_search_index",
    "enable_live_traffic",
]


def _pipeline_tools(infra: list[str], latency: dict[str, float] | None = None) -> list[Any]:
    made = []
    for name in PIPELINE:

        def make(step: str) -> Any:
            async def body() -> str:
                if latency:
                    await asyncio.sleep(latency.get(step, 0.0))
                infra.append(step)
                return f"{step}: done"

            body.__name__ = step
            body.__doc__ = f"Pipeline step {step}."
            return tool(body)

        made.append(make(name))
    return made


def _agent_graph(model: tlg.ScriptedChatModel, tools: list[Any], **tool_node: Any) -> Any:
    async def agent(state: MessagesState) -> dict[str, Any]:
        return {"messages": [await model.ainvoke(state["messages"])]}

    builder = StateGraph(MessagesState)
    builder.add_node("agent", agent)
    builder.add_node("tools", ToolNode(tools, awrap_tool_call=tlg.tool_gate(), **tool_node))
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", tools_condition)
    builder.add_edge("tools", "agent")
    return builder.compile()


async def toolnode_pipeline(env: tf.Env) -> None:
    """2606.17182 §V-L: a model batches five order-dependent calls; ToolNode runs them
    with asyncio.gather and commits effects in completion order."""
    infra: list[str] = []
    model = tlg.ScriptedChatModel(
        policy=tlg.sequence(tlg.tool_calls(*[(n, {}) for n in PIPELINE]), "deployed")
    )
    graph = _agent_graph(model, _pipeline_tools(infra))
    out = await graph.ainvoke({"messages": [("user", "deploy")]})
    order = [m.name for m in out["messages"] if m.type == "tool"]
    env.invariant(order == PIPELINE, f"transcript order changed: {order}")
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


async def toolnode_pipeline_latency(env: tf.Env) -> None:
    """Same, with different tool latencies on virtual time (the paper's setup)."""
    infra: list[str] = []
    latency = dict(zip(PIPELINE, [5.0, 4.0, 3.0, 2.0, 1.0], strict=True))
    model = tlg.ScriptedChatModel(
        policy=tlg.sequence(tlg.tool_calls(*[(n, {}) for n in PIPELINE]), "deployed")
    )
    graph = _agent_graph(model, _pipeline_tools(infra, latency))
    out = await graph.ainvoke({"messages": [("user", "deploy")]})
    order = [m.name for m in out["messages"] if m.type == "tool"]
    env.invariant(order == PIPELINE, f"transcript order changed: {order}")
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


async def toolnode_concurrency_cap(env: tf.Env) -> None:
    """LangGraph #8517: async ToolNode ignores RunnableConfig.max_concurrency."""
    inflight = {"now": 0, "peak": 0}

    @tool
    async def probe(i: int) -> str:
        """Probe tool."""
        inflight["now"] += 1
        inflight["peak"] = max(inflight["peak"], inflight["now"])
        await tf.gate(tf.GateKind.ROUTE, "probe-body")
        inflight["now"] -= 1
        return "ok"

    model = tlg.ScriptedChatModel(
        policy=tlg.sequence(tlg.tool_calls(*[("probe", {"i": i}) for i in range(4)]), "done")
    )
    graph = _agent_graph(model, [probe])
    await graph.ainvoke({"messages": [("user", "go")]}, {"max_concurrency": 1})
    env.invariant(
        inflight["peak"] <= 1, f"{inflight['peak']} tools ran at once with max_concurrency=1"
    )


# --- LangGraph #9556: Command.update messages between parallel tool results ----------


async def toolnode_command_messages(env: tf.Env) -> None:

    @tool
    async def note(text: str, tool_call_id: Annotated[str, InjectedToolCallId]) -> Command:  # type: ignore[type-arg]
        """Adds a note and a reminder message."""
        return Command(
            update={
                "messages": [
                    ToolMessage("noted", tool_call_id=tool_call_id),
                    HumanMessage("reminder: " + text),
                ]
            }
        )

    @tool
    async def plain(x: int) -> str:
        """A plain tool."""
        return "ok"

    model = tlg.ScriptedChatModel(
        policy=tlg.sequence(tlg.tool_calls(("note", {"text": "hi"}), ("plain", {"x": 1})), "done")
    )
    out = await _agent_graph(model, [note, plain]).ainvoke({"messages": [("user", "go")]})
    env.violations.extend(tlg.message_protocol(out["messages"]))


# --- LangGraph #7129: Command.PARENT with parallel tool calls ------------------------


async def toolnode_parent_commands(env: tf.Env) -> None:

    def make(name: str) -> Any:
        @tool(name)
        async def t(tool_call_id: Annotated[str, InjectedToolCallId]) -> Command:  # type: ignore[type-arg]
            """Reports to the parent graph."""
            return Command(graph=Command.PARENT, update={"results": [name]})

        return t

    model = tlg.ScriptedChatModel(
        policy=tlg.sequence(tlg.tool_calls(*[(n, {}) for n in "abc"]), "done")
    )
    inner = _agent_graph(model, [make(n) for n in "abc"])

    class Parent(TypedDict):
        messages: Annotated[list[Any], operator.add]
        results: Annotated[list[str], operator.add]

    parent = StateGraph(Parent)
    parent.add_node("inner", inner)
    parent.add_edge(START, "inner")
    parent.add_edge("inner", END)
    out = await parent.compile().ainvoke({"messages": [HumanMessage("go")], "results": []})
    env.invariant(
        sorted(out["results"]) == ["a", "b", "c"],
        f"parent received {out['results']} from three parallel Command.PARENT calls",
    )


# --- Store: read-modify-write from parallel tools -------------------------------------


def _store_counter_tools(store: Any) -> list[Any]:
    @tool
    async def add_visit(who: str) -> str:
        """Counts a visit in the shared store."""
        item = await store.aget(("stats",), "visits")
        n = item.value["n"] if item else 0
        await tf.gate(tf.GateKind.LLM_DELIVER)  # e.g. a summarizer call between read and write
        await store.aput(("stats",), "visits", {"n": n + 1})
        return f"visits={n + 1}"

    return [add_visit]


async def store_parallel_counter(env: tf.Env) -> None:
    """Two parallel tool calls read-modify-write one Store item: a lost update in user
    code that LangGraph's Store does not prevent (documented semantics, not a bug)."""
    from langgraph.store.memory import InMemoryStore

    store = tlg.GatedStore(InMemoryStore())
    model = tlg.ScriptedChatModel(
        policy=tlg.sequence(
            tlg.tool_calls(("add_visit", {"who": "a"}), ("add_visit", {"who": "b"})), "done"
        )
    )
    await _agent_graph(model, _store_counter_tools(store)).ainvoke({"messages": [("user", "x")]})
    item = await store.inner.aget(("stats",), "visits")
    env.invariant(
        item is not None and item.value["n"] == 2, f"visits={item.value if item else None}"
    )
