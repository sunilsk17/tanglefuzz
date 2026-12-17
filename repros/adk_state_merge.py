"""Stock Google ADK 2.16.1, no tanglefuzz: two session-state problems with parallel
tool calls. Run: ``uv run python repros/adk_state_merge.py``.

1. Scalar merge order (finding A2, scalar variant of #7661): two parallel calls each
   increment ``visits`` under a lock. The slow first call writes last (visits=2), but
   the merged event applies the calls' state deltas in call order and re-applies only
   dict and list values, so the session stores 1.
2. Abort during parallel calls (#7958, closed upstream 2026-12-15, still present in
   2.16.1): ``create_ticket`` finishes and sets ``state["ticket"]``, then the run is
   aborted while ``send_email`` sleeps. The session stores both calls as aborted and
   drops the ticket's state change, so a retry creates the ticket again.

Exits 1 if the bug reproduces and 0 if it does not (fixed).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.adk.tools.tool_context import ToolContext
from google.genai import types


class TwoCalls(BaseLlm):
    """Answers the first turn with two parallel function calls, then with text."""

    model: str = "scripted"
    calls: list[Any] = []  # noqa: RUF012  (a pydantic field)
    turns: int = 0

    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.turns += 1
        if self.turns == 1:
            parts = [
                types.Part(function_call=types.FunctionCall(id=f"call_{i}", name=n, args=a))
                for i, (n, a) in enumerate(self.calls)
            ]
        else:
            parts = [types.Part(text="done")]
        yield LlmResponse(content=types.Content(role="model", parts=parts))


async def run(agent: LlmAgent, abort: asyncio.Event | None = None) -> dict[str, Any]:
    runner = InMemoryRunner(agent, app_name="app")
    session = await runner.session_service.create_session(app_name="app", user_id="u")
    message = types.Content(role="user", parts=[types.Part(text="go")])

    async def drive() -> None:
        async for _ in runner.run_async(
            user_id="u", session_id=session.id, new_message=message, abort_signal=abort
        ):
            pass

    await drive()
    stored = await runner.session_service.get_session(
        app_name="app", user_id="u", session_id=session.id
    )
    assert stored is not None
    return dict(stored.state)


async def scalar_merge() -> bool:
    lock = asyncio.Lock()

    async def add_visit(slow: bool, tool_context: ToolContext) -> str:
        """Count a visit."""
        if slow:
            await asyncio.sleep(0.05)
        async with lock:
            tool_context.state["visits"] = tool_context.state.get("visits", 0) + 1
        return "ok"

    model = TwoCalls(calls=[("add_visit", {"slow": True}), ("add_visit", {"slow": False})])
    state = await run(LlmAgent(name="counter", model=model, tools=[add_visit]))
    print(f"1. two increments, stored visits={state.get('visits')} (expected 2)")
    return state.get("visits") != 2


async def abort_drops_finished_call() -> bool:
    abort = asyncio.Event()

    async def create_ticket(tool_context: ToolContext) -> str:
        """Create a ticket."""
        tool_context.state["ticket"] = "T-1"
        return "T-1"

    async def send_email(tool_context: ToolContext) -> str:
        """Send an email (slow)."""
        await asyncio.sleep(1)
        return "sent"

    async def abort_soon() -> None:
        await asyncio.sleep(0.3)
        abort.set()

    model = TwoCalls(calls=[("create_ticket", {}), ("send_email", {})])
    agent = LlmAgent(name="desk", model=model, tools=[create_ticket, send_email])
    state, _ = await asyncio.gather(run(agent, abort), abort_soon())
    print(f"2. create_ticket finished before the abort, stored state={state} (expected a ticket)")
    return "ticket" not in state


if __name__ == "__main__":
    found = [asyncio.run(scalar_merge()), asyncio.run(abort_drops_finished_call())]
    raise SystemExit(1 if any(found) else 0)
