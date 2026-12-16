"""OpenAI Agents SDK twins of the corpus programs in tests/adapters/oa_programs.py."""

from __future__ import annotations

import asyncio
from typing import Any

from agents import Agent, RunContextWrapper, Runner, function_tool

import tanglefuzz as tf
from tanglefuzz.adapters import openai_agents as toa
from tests.adapters.oa_programs import PIPELINE, Shared


async def tool_reordering_twin(env: tf.Env) -> None:
    """One order-dependent call per model turn."""
    infra: list[str] = []

    def make(step: str) -> Any:
        async def body() -> str:
            infra.append(step)
            return "ok"

        body.__name__ = step
        return function_tool(body, name_override=step, description_override=step)

    steps = [toa.calls((s, {}), prefix=s) for s in PIPELINE]
    model = toa.PolicyModel(toa.sequence(*steps, "done"))
    agent = Agent(name="ops", model=model, tools=toa.gate_tools(make(s) for s in PIPELINE))
    await Runner.run(agent, "deploy")
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


async def context_lost_update_twin(env: tf.Env) -> None:
    """The parallel calls debit the shared context under a lock."""
    lock = asyncio.Lock()

    @function_tool
    async def spend(ctx: RunContextWrapper[Any], amount: int) -> str:
        """Spend from the shared budget."""
        async with lock:
            left = ctx.context.budget
            await tf.gate(tf.GateKind.ROUTE, "pricing")
            ctx.context.budget = left - amount
        return f"left={left - amount}"

    model = toa.PolicyModel(
        toa.sequence(toa.calls(("spend", {"amount": 10}), ("spend", {"amount": 20})), "done")
    )
    agent = Agent(name="buyer", model=model, tools=toa.gate_tools([spend]))
    shared = toa.Tracked(Shared())
    await Runner.run(agent, "buy", context=shared)
    env.invariant(shared.budget == 70, f"budget is {shared.budget}, want 70")
