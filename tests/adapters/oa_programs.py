"""OpenAI Agents SDK programs used by the adapter tests and the known-bug corpus."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

from agents import (
    Agent,
    RunContextWrapper,
    Runner,
    SQLiteSession,
    ToolGuardrailFunctionOutput,
    ToolInputGuardrailData,
    function_tool,
    tool_input_guardrail,
)
from agents.exceptions import ToolInputGuardrailTripwireTriggered, UserError

import tanglefuzz as tf
from tanglefuzz.adapters import openai_agents as toa

PIPELINE = ["create_database", "run_migrations", "go_live"]


async def tool_reordering(env: tf.Env) -> None:
    await _reordering(env, streamed=False)


async def tool_reordering_streamed(env: tf.Env) -> None:
    """The same program through ``Runner.run_streamed``, consuming every stream event."""
    await _reordering(env, streamed=True)


async def _reordering(env: tf.Env, *, streamed: bool) -> None:
    infra: list[str] = []

    def make(step: str) -> Any:
        async def body() -> str:
            infra.append(step)
            return "ok"

        body.__name__ = step
        return function_tool(body, name_override=step, description_override=step)

    model = toa.PolicyModel(toa.sequence(toa.calls(*[(s, {}) for s in PIPELINE]), "done"))
    agent = Agent(name="ops", model=model, tools=toa.gate_tools(make(s) for s in PIPELINE))
    if streamed:
        result = Runner.run_streamed(agent, "deploy")
        kinds = [event.type async for event in result.stream_events()]
        env.invariant(result.final_output == "done", f"final output {result.final_output!r}")
        env.invariant("run_item_stream_event" in kinds, f"stream events: {sorted(set(kinds))}")
    else:
        await Runner.run(agent, "deploy")
    env.invariant(infra == PIPELINE, f"effects ran as {infra}")


@dataclass
class Shared:
    budget: int = 100


async def context_lost_update(env: tf.Env) -> None:
    """Two parallel tool calls debit a shared run context (RunContextWrapper.context)."""

    @function_tool
    async def spend(ctx: RunContextWrapper[Any], amount: int) -> str:
        """Spend from the shared budget."""
        left = ctx.context.budget
        await tf.gate(tf.GateKind.ROUTE, "pricing")  # e.g. a price lookup
        ctx.context.budget = left - amount
        return f"left={left - amount}"

    model = toa.PolicyModel(
        toa.sequence(toa.calls(("spend", {"amount": 10}), ("spend", {"amount": 20})), "done")
    )
    agent = Agent(name="buyer", model=model, tools=toa.gate_tools([spend]))
    shared = toa.Tracked(Shared())
    await Runner.run(agent, "buy", context=shared)
    env.invariant(shared.budget == 70, f"budget is {shared.budget}, want 70")


async def guardrail_drops_finished_call(env: tf.Env) -> None:
    """openai-agents-python #5327: when one parallel tool's input guardrail trips, a
    sibling call that already finished must still be in the session, or the model
    repeats it (the issue saw a ticket created twice, 10/10)."""
    created: list[str] = []

    @function_tool
    async def create_ticket(title: str) -> str:
        """Create a ticket."""
        created.append(title)
        return "ticket T-1"

    @tool_input_guardrail
    async def block_email(data: ToolInputGuardrailData) -> ToolGuardrailFunctionOutput:
        await tf.gate(tf.GateKind.ROUTE, "guardrail")
        return ToolGuardrailFunctionOutput.raise_exception(output_info="blocked")

    @function_tool(tool_input_guardrails=[block_email])
    async def send_email(to: str) -> str:
        """Send an email."""
        return "sent"

    model = toa.PolicyModel(
        toa.sequence(
            toa.calls(("create_ticket", {"title": "printer"}), ("send_email", {"to": "x"})),
            "done",
        )
    )
    session = toa.GatedSession(SQLiteSession("s"))
    agent = Agent(name="desk", model=model, tools=toa.gate_tools([create_ticket, send_email]))
    with contextlib.suppress(ToolInputGuardrailTripwireTriggered):
        await Runner.run(agent, "file a ticket and email", session=session)
    items = await session.record_persisted()
    env.violations.extend(toa.session_protocol(items))


# --- first hunting pass (docs/FINDINGS.md O3-O5) ---------------------------------


def _ticket_and_email() -> toa.PolicyModel:
    return toa.PolicyModel(
        toa.sequence(
            toa.calls(("create_ticket", {"title": "p"}), ("send_email", {"to": "x"})), "done"
        )
    )


@function_tool
async def _create_ticket(title: str) -> str:
    """Create a ticket."""
    await tf.gate(tf.GateKind.ROUTE, "ticket-api")
    return "T-1"


_create_ticket.name = "create_ticket"


@function_tool(failure_error_function=None)
async def _send_email_raises(to: str) -> str:
    """Send an email."""
    await tf.gate(tf.GateKind.ROUTE, "smtp")
    raise RuntimeError("smtp down")


_send_email_raises.name = "send_email"


@function_tool
async def _send_email_slow(to: str) -> str:
    """Send an email."""
    await asyncio.sleep(10)
    return "sent"


_send_email_slow.name = "send_email"


async def sibling_exception_keeps_finished_call(env: tf.Env) -> None:
    """O3: an ordinary exception in one parallel tool, with the sibling finished."""
    session = toa.GatedSession(SQLiteSession("s"))
    tools = toa.gate_tools([_create_ticket, _send_email_raises])
    agent = Agent(name="desk", model=_ticket_and_email(), tools=tools)
    with contextlib.suppress(UserError):  # the SDK wraps the tool error
        await Runner.run(agent, "go", session=session)
    env.violations.extend(toa.session_protocol(await session.record_persisted()))


async def timeout_drops_finished_call(env: tf.Env) -> None:
    """O4: ``asyncio.wait_for`` around a run cancels it while a slow sibling tool is
    still running; the finished tool's call and output never reach the session."""
    session = toa.GatedSession(SQLiteSession("s"))
    tools = toa.gate_tools([_create_ticket, _send_email_slow])
    agent = Agent(name="desk", model=_ticket_and_email(), tools=tools)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(Runner.run(agent, "go", session=session), timeout=5)
    env.violations.extend(toa.session_protocol(await session.record_persisted()))


async def two_runs_one_session(env: tf.Env) -> None:
    """O5: two concurrent runs on one session; each turn should see the other's."""
    session = toa.GatedSession(SQLiteSession("s"))

    def users_seen(items: list[Any]) -> str:
        return f"seen {sum(1 for i in items if isinstance(i, dict) and i.get('role') == 'user')}"

    async def turn(who: str) -> None:
        agent = Agent(name=who, model=toa.PolicyModel(users_seen, agent=who))
        await Runner.run(agent, f"hi from {who}", session=session)

    await asyncio.gather(turn("a"), turn("b"))
    items = await session.inner.get_items()
    roles = [i.get("role") if isinstance(i, dict) else getattr(i, "role", None) for i in items]
    env.invariant(roles == ["user", "assistant"] * 2, f"session order {roles}")
