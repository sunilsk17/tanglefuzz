"""Microsoft Agent Framework programs used by the adapter tests and the corpus."""

from __future__ import annotations

from typing import Any

from agent_framework import Agent, WorkflowBuilder, WorkflowContext, executor, tool

import tanglefuzz as tf
from tanglefuzz.adapters import agent_framework as taf

PIPELINE = ["create_database", "run_migrations", "go_live"]


async def agent_tool_reordering(env: tf.Env) -> None:
    """A6 on MAF: one response's function calls run concurrently."""
    await _reordering(env, streamed=False)


async def agent_tool_reordering_streamed(env: tf.Env) -> None:
    """The same agent run with ``stream=True``, consuming every update."""
    await _reordering(env, streamed=True)


async def _reordering(env: tf.Env, *, streamed: bool) -> None:
    infra: list[str] = []

    def make(step: str) -> Any:
        async def body() -> str:
            infra.append(step)
            return "ok"

        body.__name__ = step
        return tool(body, name=step, description=step)

    client = taf.ScriptedChatClient(taf.sequence(taf.calls(*[(s, {}) for s in PIPELINE]), "done"))
    agent = Agent(
        client=client, tools=[make(s) for s in PIPELINE], middleware=[taf.tool_middleware()]
    )
    if streamed:
        stream = agent.run("deploy", stream=True)
        texts = [update.text async for update in stream]
        final = await stream.get_final_response()
        env.invariant(final.text == "done", f"final text {final.text!r} (updates {texts})")
    else:
        await agent.run("deploy")
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


async def _superstep_counter(env: tf.Env, *, work: bool) -> None:
    @executor(id="start")
    async def start(msg: str, ctx: WorkflowContext[str]) -> None:
        await ctx.send_message(msg)

    def counter(name: str) -> Any:
        @executor(id=name)
        async def body(msg: str, ctx: WorkflowContext[str, int]) -> None:
            n = ctx.get_state("n", 0)
            if work:  # e.g. an agent call between reading and writing state
                await tf.gate(tf.GateKind.ROUTE, f"work:{name}")
            ctx.set_state("n", n + 1)
            await ctx.yield_output(n + 1)

        return body

    a, b = counter("a"), counter("b")
    workflow = WorkflowBuilder(start_executor=start).add_fan_out_edges(start, [a, b]).build()
    outputs = sorted((await workflow.run("go")).get_outputs())
    env.invariant(outputs == [1, 1], f"superstep outputs {outputs}")


async def superstep_sees_sibling_writes(env: tf.Env) -> None:
    """M2: fan-out siblings in one superstep; the State docs say both see the committed
    state of the superstep start, but get() reads the shared pending buffer."""
    await _superstep_counter(env, work=False)


async def superstep_counter_with_await(env: tf.Env) -> None:
    """M2 with an await between get_state and set_state: the outcome depends on the
    schedule (lost update or not)."""
    await _superstep_counter(env, work=True)


async def stale_fan_in_on_reuse(env: tf.Env) -> None:
    """M3 (#9849 shape): a reused workflow's fan-in keeps a message from a run in which
    the other branch sent nothing, and mixes it into the next run."""

    @executor(id="start")
    async def start(msg: str, ctx: WorkflowContext[str]) -> None:
        await ctx.send_message(msg)

    @executor(id="a")
    async def a(msg: str, ctx: WorkflowContext[str]) -> None:
        await ctx.send_message(f"a:{msg}")

    @executor(id="b")
    async def b(msg: str, ctx: WorkflowContext[str]) -> None:
        if msg != "skip-b":
            await ctx.send_message(f"b:{msg}")

    @executor(id="join")
    async def join(msgs: list[str], ctx: WorkflowContext[str, list[str]]) -> None:
        await ctx.yield_output(sorted(msgs))

    workflow = (
        WorkflowBuilder(start_executor=start)
        .add_fan_out_edges(start, [a, b])
        .add_fan_in_edges([a, b], join)
        .build()
    )
    first = (await workflow.run("skip-b")).get_outputs()
    second = (await workflow.run("two")).get_outputs()
    env.invariant(second == [["a:two", "b:two"]], f"run 1 {first}, run 2 {second}")
