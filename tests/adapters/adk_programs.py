"""Google ADK programs used by the adapter tests and the known-bug corpus."""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk import Event
from google.adk.agents import LlmAgent, ParallelAgent
from google.adk.runners import InMemoryRunner
from google.adk.tools.tool_context import ToolContext
from google.adk.workflow import START, JoinNode, Workflow

import tanglefuzz as tf
from tanglefuzz.adapters import adk as tadk

PIPELINE = ["create_database", "run_migrations", "go_live"]


async def _run(agent: Any, state: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    runner = InMemoryRunner(agent, app_name="app")
    session = await runner.session_service.create_session(
        app_name="app", user_id="u", state=state or {}
    )
    async for _ in runner.run_async(
        user_id="u", session_id=session.id, new_message=tadk.user("go"), **kwargs
    ):
        pass
    return runner, session.id


async def _think() -> None:
    await tf.gate(tf.GateKind.LLM_DELIVER)


# --- #7661: a dict key removed by a later parallel call comes back -----------------


async def deleted_key_returns(env: tf.Env) -> None:
    """ADK #7661: one parallel call adds ``pear`` to a dict in session state, the other
    removes it. Tools see the last write, but the merged event deep-merges the calls'
    state deltas, which cannot delete a key, so the stored state can disagree."""
    written: list[dict[str, int]] = []

    async def add_pear(tool_context: ToolContext) -> str:
        """Add a pear."""
        fruit = dict(tool_context.state.get("fruit", {}))
        await _think()
        fruit["pear"] = 2
        tool_context.state["fruit"] = fruit
        written.append(fruit)
        return "added"

    async def remove_pear(tool_context: ToolContext) -> str:
        """Remove the pear."""
        await _think()
        fruit = dict(tool_context.state.get("fruit", {}))
        fruit.pop("pear", None)
        tool_context.state["fruit"] = fruit
        written.append(fruit)
        return "removed"

    model = tadk.ScriptedLlm(
        policy=tadk.sequence(tadk.calls(("add_pear", {}), ("remove_pear", {})), "done")
    )
    agent = LlmAgent(
        name="shop", model=model, tools=[add_pear, remove_pear], **tadk.tool_callbacks()
    )
    runner, sid = await _run(agent, {"fruit": {"apple": 1}})
    stored = (await tadk.persisted_state(runner, user_id="u", session_id=sid))["fruit"]
    env.invariant(stored == written[-1], f"tools last wrote {written[-1]}, session stored {stored}")


# --- tool reordering (A6) --------------------------------------------------------


async def tool_reordering(env: tf.Env) -> None:
    """One response's function calls run as concurrent tasks."""
    infra: list[str] = []

    def make(step: str) -> Any:
        async def body() -> str:
            infra.append(step)
            return "ok"

        body.__name__ = step
        body.__doc__ = step
        return body

    model = tadk.ScriptedLlm(policy=tadk.sequence(tadk.calls(*[(s, {}) for s in PIPELINE]), "done"))
    agent = LlmAgent(
        name="ops", model=model, tools=[make(s) for s in PIPELINE], **tadk.tool_callbacks()
    )
    await _run(agent)
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


# --- shared session state: parallel tools and ParallelAgent branches ---------------


async def parallel_tool_counter(env: tf.Env) -> None:
    """Two parallel calls read-modify-write one state key (documented last-writer-wins:
    user-code behaviour, a benchmark twin pair)."""

    async def add_visit(tool_context: ToolContext) -> str:
        """Count a visit."""
        n = tool_context.state.get("visits", 0)
        await _think()
        tool_context.state["visits"] = n + 1
        return "ok"

    model = tadk.ScriptedLlm(
        policy=tadk.sequence(tadk.calls(("add_visit", {}), ("add_visit", {})), "done")
    )
    agent = LlmAgent(name="counter", model=model, tools=[add_visit], **tadk.tool_callbacks())
    runner, sid = await _run(agent)
    stored = (await tadk.persisted_state(runner, user_id="u", session_id=sid)).get("visits")
    env.invariant(stored == 2, f"visits={stored}")


async def parallel_tool_counter_twin(env: tf.Env) -> None:
    """Each call counts under its own key; the total is their sum."""

    async def add_visit(who: str, tool_context: ToolContext) -> str:
        """Count a visit."""
        n = tool_context.state.get(f"visits:{who}", 0)
        await _think()
        tool_context.state[f"visits:{who}"] = n + 1
        return "ok"

    model = tadk.ScriptedLlm(
        policy=tadk.sequence(
            tadk.calls(("add_visit", {"who": "a"}), ("add_visit", {"who": "b"})), "done"
        )
    )
    agent = LlmAgent(name="counter", model=model, tools=[add_visit], **tadk.tool_callbacks())
    runner, sid = await _run(agent)
    state = await tadk.persisted_state(runner, user_id="u", session_id=sid)
    total = state.get("visits:a", 0) + state.get("visits:b", 0)
    env.invariant(total == 2, f"visits={total}")


async def serialized_scalar_writes(env: tf.Env) -> None:
    """Finding (scalar variant of #7661): two parallel calls that update one key under a
    lock, so the live state ends at 2. The merged event applies the calls' deltas in
    call order and re-applies only dict and list values, so when the second call wrote
    first, the stored session keeps 1."""
    lock = asyncio.Lock()
    live: list[int] = []

    async def add_visit(tool_context: ToolContext) -> str:
        """Count a visit."""
        async with lock:
            n = tool_context.state.get("visits", 0)
            await _think()
            tool_context.state["visits"] = n + 1
            live.append(n + 1)
        return "ok"

    model = tadk.ScriptedLlm(
        policy=tadk.sequence(tadk.calls(("add_visit", {}), ("add_visit", {})), "done")
    )
    agent = LlmAgent(name="counter", model=model, tools=[add_visit], **tadk.tool_callbacks())
    runner, sid = await _run(agent)
    stored = (await tadk.persisted_state(runner, user_id="u", session_id=sid)).get("visits")
    env.invariant(stored == live[-1], f"tools last wrote visits={live[-1]}, stored {stored}")


async def parallel_agents_counter(env: tf.Env) -> None:
    """Two ParallelAgent branches each run a tool that increments a shared state key.
    ParallelAgent documents shared, last-writer-wins state: user-code behaviour."""

    async def add_visit(tool_context: ToolContext) -> str:
        """Count a visit."""
        n = tool_context.state.get("visits", 0)
        await _think()
        tool_context.state["visits"] = n + 1
        return "ok"

    def branch(name: str) -> LlmAgent:
        model = tadk.ScriptedLlm(
            policy=tadk.sequence(tadk.calls(("add_visit", {}), prefix=name), "done")
        )
        return LlmAgent(name=name, model=model, tools=[add_visit], **tadk.tool_callbacks())

    root = ParallelAgent(name="fanout", sub_agents=[branch("a"), branch("b")])
    runner, sid = await _run(root)
    stored = (await tadk.persisted_state(runner, user_id="u", session_id=sid)).get("visits")
    env.invariant(stored == 2, f"visits={stored}")


# --- #7958: abort during parallel tool calls ------------------------------------------


async def abort_keeps_finished_call(env: tf.Env) -> None:
    """ADK #7958 (closed 2026-12-15): an abort while parallel calls run must not drop a
    call that already finished, nor its state change."""
    abort = asyncio.Event()
    finished: list[str] = []

    async def create_ticket(tool_context: ToolContext) -> str:
        """Create a ticket."""
        tool_context.state["ticket"] = "T-1"
        finished.append("create_ticket")
        return "T-1"

    async def send_email(tool_context: ToolContext) -> str:
        """Send an email (slow)."""
        await asyncio.sleep(5)
        return "sent"

    async def user_aborts() -> None:
        await tf.gate(tf.GateKind.CRASH, "abort")
        abort.set()

    model = tadk.ScriptedLlm(
        policy=tadk.sequence(tadk.calls(("create_ticket", {}), ("send_email", {})), "done")
    )
    agent = LlmAgent(
        name="desk", model=model, tools=[create_ticket, send_email], **tadk.tool_callbacks()
    )
    runner = InMemoryRunner(agent, app_name="app")
    session = await runner.session_service.create_session(app_name="app", user_id="u")

    async def run() -> None:
        async for _ in runner.run_async(
            user_id="u", session_id=session.id, new_message=tadk.user("go"), abort_signal=abort
        ):
            pass

    await asyncio.gather(run(), user_aborts(), return_exceptions=True)
    stored = await runner.session_service.get_session(
        app_name="app", user_id="u", session_id=session.id
    )
    assert stored is not None
    tadk.record_persisted(stored)
    if finished:
        env.invariant(
            "ticket" in stored.state,
            f"finished create_ticket lost its state change: {stored.state}",
        )


# --- #8011: a Workflow join mixes two loop iterations -----------------------------

JOIN_WANT = [{"b": "b<iter2>", "slow_a": "a<iter2>"}]


async def _run_workflow(wf: Workflow) -> None:
    root: Any = wf  # InMemoryRunner runs a Workflow; its annotation still says agent
    runner = InMemoryRunner(root, app_name="app")
    session = await runner.session_service.create_session(app_name="app", user_id="u")
    async for _ in runner.run_async(
        user_id="u", session_id=session.id, new_message=tadk.user("go")
    ):
        pass


def _loop_nodes() -> tuple[list[int], list[Any], Any, Any, Any]:
    iteration = [0]
    outs: list[Any] = []

    def x() -> str:
        iteration[0] += 1
        return f"iter{iteration[0]}"

    async def slow_a(node_input: str) -> str:
        await _think()
        return f"a<{node_input}>"

    def out(node_input: Any) -> None:
        outs.append(node_input)

    return iteration, outs, x, slow_a, out


async def join_mixes_iterations(env: tf.Env) -> None:
    """ADK #8011 (open): ``x`` fans out to ``slow_a`` and ``b``, both feeding a join.
    ``b`` restarts the loop once. If iteration 1's ``slow_a`` finishes after the
    restart, the join fires with it and iteration 2's ``b``, and iteration 2's
    ``slow_a`` then waits for a ``b`` that never comes."""
    _, outs, x, slow_a, out = _loop_nodes()

    async def b(node_input: str) -> Event:
        await _think()
        route = "retry" if node_input == "iter1" else "go"
        return Event(output=f"b<{node_input}>", route=route)  # type: ignore[call-arg]

    join = JoinNode(name="join")
    edges: list[Any] = [
        (START, x),
        (x, slow_a, join),
        (x, b),
        (b, {"retry": x, "go": join}),
        (join, out),
    ]
    await _run_workflow(Workflow(name="wf", edges=edges))
    env.invariant(outs == JOIN_WANT, f"join delivered {outs}, expected {JOIN_WANT}")


async def join_mixes_iterations_twin(env: tf.Env) -> None:
    """The same loop with the fan-out and the join inside a nested Workflow, so a
    restart cannot overlap a branch of the previous iteration."""
    _, outs, x, slow_a, out = _loop_nodes()

    async def b(node_input: str) -> str:
        await _think()
        return f"b<{node_input}>"

    def decide(node_input: dict[str, str]) -> Event:
        route = "retry" if node_input["b"] == "b<iter1>" else "go"
        return Event(output=node_input, route=route)  # type: ignore[call-arg]

    join = JoinNode(name="join")
    round_ = Workflow(name="round", edges=[(START, (slow_a, b)), ((slow_a, b), join)])
    edges: list[Any] = [
        (START, x),
        (x, round_),
        (round_, decide),
        (decide, {"retry": x, "go": out}),
    ]
    await _run_workflow(Workflow(name="wf", edges=edges))
    env.invariant(outs == JOIN_WANT, f"join delivered {outs}, expected {JOIN_WANT}")
