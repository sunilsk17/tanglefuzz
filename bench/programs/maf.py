"""Microsoft Agent Framework twins of the corpus programs in tests/adapters/maf_programs.py."""

from __future__ import annotations

from typing import Any

from agent_framework import Agent, WorkflowBuilder, WorkflowContext, executor, tool

import tanglefuzz as tf
from tanglefuzz.adapters import agent_framework as taf
from tests.adapters.maf_programs import PIPELINE


async def agent_tool_reordering_twin(env: tf.Env) -> None:
    """One order-dependent function call per model response."""
    infra: list[str] = []

    def make(step: str) -> Any:
        async def body() -> str:
            infra.append(step)
            return "ok"

        body.__name__ = step
        return tool(body, name=step, description=step)

    steps = [taf.calls((s, {}), prefix=s) for s in PIPELINE]
    client = taf.ScriptedChatClient(taf.sequence(*steps, "done"))
    agent = Agent(
        client=client, tools=[make(s) for s in PIPELINE], middleware=[taf.tool_middleware()]
    )
    await agent.run("deploy")
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


async def superstep_counter_twin(env: tf.Env) -> None:
    """Each fan-out sibling writes its own state key; a fan-in sums them."""

    @executor(id="start")
    async def start(msg: str, ctx: WorkflowContext[str]) -> None:
        await ctx.send_message(msg)

    def counter(name: str) -> Any:
        @executor(id=name)
        async def body(msg: str, ctx: WorkflowContext[str]) -> None:
            n = ctx.get_state(f"n:{name}", 0)
            await tf.gate(tf.GateKind.ROUTE, f"work:{name}")
            ctx.set_state(f"n:{name}", n + 1)
            await ctx.send_message(name)

        return body

    @executor(id="join")
    async def join(names: list[str], ctx: WorkflowContext[str, int]) -> None:
        await ctx.yield_output(sum(ctx.get_state(f"n:{n}", 0) for n in names))

    a, b = counter("a"), counter("b")
    workflow = (
        WorkflowBuilder(start_executor=start)
        .add_fan_out_edges(start, [a, b])
        .add_fan_in_edges([a, b], join)
        .build()
    )
    outputs = (await workflow.run("go")).get_outputs()
    env.invariant(outputs == [2], f"total {outputs}")


async def stale_fan_in_twin(env: tf.Env) -> None:
    """A fresh workflow per run, so no fan-in buffer carries over."""

    def build() -> Any:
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

        return (
            WorkflowBuilder(start_executor=start)
            .add_fan_out_edges(start, [a, b])
            .add_fan_in_edges([a, b], join)
            .build()
        )

    first = (await build().run("skip-b")).get_outputs()
    second = (await build().run("two")).get_outputs()
    env.invariant(second == [["a:two", "b:two"]], f"run 1 {first}, run 2 {second}")
