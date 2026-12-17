"""Google Agent Development Kit (ADK) adapter.

- :class:`ScriptedLlm` replays a policy instead of calling Gemini and parks at
  ``llm.deliver``.
- :func:`tool_callbacks` gives the ``before_tool_callback`` / ``after_tool_callback`` /
  ``on_tool_error_callback`` that put each tool call under control (``tool.start``,
  ``tool.commit``), with the batch and index of the model response it came from.
- While a schedule runs, session ``State`` records reads and assignments as
  ``adk.state.<key>``. ADK state access is synchronous, so it records but does not park.
- :func:`record_persisted` tells the effect ledger which tool calls the stored session
  holds, and :func:`persisted_state` reads the state the session service stored.
"""

from __future__ import annotations

import contextlib
import itertools
import logging
import random
from collections.abc import AsyncGenerator, Callable, Iterator
from typing import Any

from tanglefuzz.adapters import missing_framework

try:
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_request import LlmRequest
    from google.adk.models.llm_response import LlmResponse
    from google.adk.sessions.state import State
    from google.genai import types
except ImportError as exc:  # pragma: no cover (depends on what is installed)
    raise missing_framework("Google ADK", "adk", exc) from exc

from tanglefuzz.controller import Clock, current, gate, register_runtime_patch
from tanglefuzz.events import GateKind

_BATCHES = "adk.batches"
_RESPONSES = "adk.responses"


@register_runtime_patch
@contextlib.contextmanager
def _recorded_state(rng: random.Random, clock: Clock) -> Iterator[None]:
    real_get, real_set = State.__getitem__, State.__setitem__
    quiet = logging.getLogger("google_adk")
    level = quiet.level

    def getitem(self: State, key: str) -> Any:
        value = real_get(self, key)
        ctl = current()
        if ctl is not None:
            ctl.read(f"adk.state.{key}", value)
        return value

    def setitem(self: State, key: str, value: Any) -> None:
        real_set(self, key, value)
        ctl = current()
        if ctl is not None:
            ctl.write(f"adk.state.{key}", value)

    State.__getitem__ = getitem  # type: ignore[method-assign]
    State.__setitem__ = setitem  # type: ignore[method-assign]
    quiet.setLevel(logging.ERROR)  # "missing token usage metadata" on every turn
    try:
        yield
    finally:
        State.__getitem__ = real_get  # type: ignore[method-assign]
        State.__setitem__ = real_set  # type: ignore[method-assign]
        quiet.setLevel(level)


# ---------------------------------------------------------------------------
# Scripted model

Output = list[types.Part] | str
Policy = Callable[[LlmRequest], Output]


def calls(*items: tuple[str, dict[str, Any]], prefix: str = "call") -> Policy:
    """A policy step that answers with these function calls in one response."""

    def step(request: LlmRequest) -> Output:
        return [
            types.Part(function_call=types.FunctionCall(id=f"{prefix}_{i}", name=n, args=a))
            for i, (n, a) in enumerate(items)
        ]

    return step


def sequence(*steps: Policy | str) -> Policy:
    """Use the steps in turn, one per model call; the last one repeats."""
    counter = itertools.count()

    def policy(request: LlmRequest) -> Output:
        step = steps[min(next(counter), len(steps) - 1)]
        return step if isinstance(step, str) else step(request)

    return policy


class ScriptedLlm(BaseLlm):
    """A model that answers from a policy and parks at ``llm.deliver``."""

    model: str = "scripted"
    policy: Any = None  # Policy; pydantic cannot validate a callable alias
    turns: int = 0

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.turns += 1
        reply = self.policy(llm_request)
        parts = [types.Part(text=reply)] if isinstance(reply, str) else reply
        batch = f"resp_{self.turns}"
        ctl = current()
        if ctl is not None:
            # one id per response in the run: the turn count alone is shared by models
            responses = ctl.meta[_RESPONSES] = ctl.meta.get(_RESPONSES, 0) + 1
            batch = f"resp_{responses}"
            batches = ctl.meta.setdefault(_BATCHES, {})
            index = 0
            for part in parts:
                if part.function_call is not None and part.function_call.id:
                    batches[part.function_call.id] = (batch, index)
                    index += 1
        await gate(GateKind.LLM_DELIVER, None, model=self.model)
        yield LlmResponse(content=types.Content(role="model", parts=parts))


# ---------------------------------------------------------------------------
# Tools


def _call(tool: Any, context: Any) -> tuple[str, str, Any, Any]:
    name = str(getattr(tool, "name", tool))
    call_id = context.function_call_id or name
    ctl = current()
    batch, index = (None, None)
    if ctl is not None:
        batch, index = ctl.meta.get(_BATCHES, {}).get(call_id, (None, None))
    return name, call_id, batch, index


async def _before(tool: Any, args: dict[str, Any], context: Any) -> None:
    name, call_id, batch, index = _call(tool, context)
    ctl = current()
    if ctl is not None:
        ctl.tool_start(call_id, name, batch=batch, index=index)
    await gate(GateKind.TOOL_START, f"tool:{name}", call_id=call_id)


async def _after(tool: Any, args: dict[str, Any], context: Any, response: Any) -> None:
    name, call_id, batch, index = _call(tool, context)
    ctl = current()
    if ctl is not None:
        ctl.tool_commit(call_id, name, batch=batch, index=index)


async def _error(tool: Any, args: dict[str, Any], context: Any, error: Exception) -> None:
    name, call_id, batch, index = _call(tool, context)
    ctl = current()
    if ctl is not None:
        ctl.tool_commit(call_id, name, ok=False, batch=batch, index=index)


def tool_callbacks() -> dict[str, Any]:
    """Keyword arguments for ``LlmAgent(...)`` that put its tool calls under control."""
    return {
        "before_tool_callback": _before,
        "after_tool_callback": _after,
        "on_tool_error_callback": _error,
    }


# ---------------------------------------------------------------------------
# Persistence


def record_persisted(session: Any) -> None:
    """Record, for the effect ledger, every tool call whose response the stored session
    holds."""
    ctl = current()
    if ctl is None:
        return
    ctl.snapshot_taken()
    for event in session.events:
        for part in (event.content.parts or []) if event.content else []:
            response = part.function_response
            if response is not None and response.id:
                ctl.persisted(response.id)


async def persisted_state(runner: Any, *, user_id: str, session_id: str) -> dict[str, Any]:
    """The session state the runner's session service stored."""
    session = await runner.session_service.get_session(
        app_name=runner.app_name, user_id=user_id, session_id=session_id
    )
    return dict(session.state)


def user(text: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text)])
