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


# --- thread mode (sync graphs) ----------------------------------------------------


def toolnode_pipeline_sync(env: tf.Env) -> None:
    """The ToolNode reordering on a sync graph: ToolNode runs the calls on executor
    threads, which thread mode controls."""
    infra: list[str] = []

    def make(step: str) -> Any:
        def body() -> str:
            infra.append(step)
            return f"{step}: done"

        body.__name__ = step
        body.__doc__ = f"Pipeline step {step}."
        return tool(body)

    model = tlg.ScriptedChatModel(
        policy=tlg.sequence(tlg.tool_calls(*[(n, {}) for n in PIPELINE]), "deployed")
    )

    def agent(state: MessagesState) -> dict[str, Any]:
        return {"messages": [model.invoke(state["messages"])]}

    tools = [make(n) for n in PIPELINE]
    builder = StateGraph(MessagesState)
    builder.add_node("agent", agent)
    builder.add_node("tools", ToolNode(tools, wrap_tool_call=tlg.tool_gate_sync()))
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", tools_condition)
    builder.add_edge("tools", "agent")
    graph: Any = builder.compile()
    out = graph.invoke({"messages": [("user", "deploy")]})
    order = [m.name for m in out["messages"] if m.type == "tool"]
    env.invariant(order == PIPELINE, f"transcript order changed: {order}")
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


class _Approval(TypedDict, total=False):
    done: Annotated[list[str], operator.add]
    answer: str


def _hitl_parallel(env: tf.Env, durability: Any, races: bool) -> None:
    """LangGraph #9676 / #8115: two parallel nodes and a HITL interrupt in one
    superstep, then resume. Worker threads commit their writes through
    ``PregelLoop.put_writes``, which rebuilds ``checkpoint_pending_writes`` without a
    lock; a lost pending write makes the resume run that node again."""
    import contextlib

    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import interrupt

    runs: dict[str, int] = {}

    def node(name: str) -> Any:
        def body(state: _Approval) -> dict[str, Any]:
            runs[name] = runs.get(name, 0) + 1
            return {"done": [name]}

        return body

    def ask(state: _Approval) -> dict[str, Any]:
        return {"answer": interrupt("approve?")}

    builder = StateGraph(_Approval)
    for name in ("a", "b"):
        builder.add_node(name, node(name))
        builder.add_edge(START, name)
        builder.add_edge(name, END)
    builder.add_node("ask", ask)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    graph = builder.compile(checkpointer=tlg.gate_checkpointer(InMemorySaver()))
    config: Any = {"configurable": {"thread_id": "t"}}
    with tlg.race_points() if races else contextlib.nullcontext():
        graph.invoke({}, config, durability=durability)
        out = graph.invoke(Command(resume="yes"), config, durability=durability)
    env.invariant(runs == {"a": 1, "b": 1}, f"node runs {runs}")
    env.invariant(sorted(out.get("done", [])) == ["a", "b"], f"final done {out.get('done')}")


def hitl_parallel_exit(env: tf.Env) -> None:
    _hitl_parallel(env, "exit", races=True)


def hitl_parallel_async(env: tf.Env) -> None:
    _hitl_parallel(env, "async", races=True)


def hitl_parallel_exit_no_race_points(env: tf.Env) -> None:
    _hitl_parallel(env, "exit", races=False)


# --- LangGraph #8039: durability="sync" does not order put_writes before put ---------


class _Done(TypedDict, total=False):
    done: Annotated[list[str], operator.add]


def sync_durability_write_order(env: tf.Env) -> None:
    """#8039: with ``durability="sync"`` the loop waits for the checkpoint ``put`` of
    each step but not for the step's ``put_writes``; both go to the background pool, so
    checkpoint N+1 can be stored before the task writes recorded against checkpoint N."""
    from langgraph.checkpoint.memory import InMemorySaver

    log: list[tuple[str, str, str | None]] = []

    class LoggingSaver(InMemorySaver):
        def put(self, config: Any, checkpoint: Any, metadata: Any, new_versions: Any) -> Any:
            out = super().put(config, checkpoint, metadata, new_versions)
            log.append(("put", checkpoint["id"], config["configurable"].get("checkpoint_id")))
            return out

        def put_writes(self, config: Any, writes: Any, task_id: str, task_path: str = "") -> None:
            super().put_writes(config, writes, task_id, task_path)
            log.append(("writes", config["configurable"]["checkpoint_id"], task_id))

    builder = StateGraph(_Done)
    for name in ("a", "b", "c"):
        builder.add_node(name, (lambda n: lambda state: {"done": [n]})(name))
    builder.add_edge(START, "a")
    builder.add_edge(START, "b")
    builder.add_edge("a", "c")
    builder.add_edge("b", "c")
    builder.add_edge("c", END)
    graph = builder.compile(checkpointer=tlg.gate_checkpointer(LoggingSaver()))
    graph.invoke({}, {"configurable": {"thread_id": "t"}}, durability="sync")
    for i, (kind, checkpoint_id, parent) in enumerate(log):
        if kind == "put" and parent:
            late = sum(1 for k, c, _ in log[i + 1 :] if k == "writes" and c == parent)
            env.invariant(
                late == 0,
                f"checkpoint {checkpoint_id[-6:]} stored before {late} write(s) of its parent",
            )
