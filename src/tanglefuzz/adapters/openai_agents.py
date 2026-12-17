"""OpenAI Agents SDK adapter (Classic runner; docs/DESIGN.md, section 2.11).

- :class:`PolicyModel`: a ``Model`` whose output is a deterministic function of the input
  items the agent sent; parks at ``llm.deliver`` before returning. Records which batch
  and position every function call came from. Works with ``Runner.run`` and
  ``Runner.run_streamed``.
- :func:`gate_tool` / :func:`gate_tools`: wrap ``FunctionTool``s so each call records
  start and commit and parks before its body runs.
- :class:`GatedSession`: wraps a ``Session`` so writes park at ``persist.write`` and the
  persisted tool calls feed the effect-ledger checker.
- :class:`Tracked`: a proxy for a shared context object that records attribute reads
  and writes.

Requires ``openai-agents``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import json
import random
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from typing import Any

from tanglefuzz.adapters import missing_framework

try:
    from agents.items import ModelResponse
    from agents.memory.session import SessionABC
    from agents.models.interface import Model
    from agents.tool import FunctionTool, Tool
    from agents.usage import Usage
    from openai.types.responses import (
        Response,
        ResponseCompletedEvent,
        ResponseFunctionToolCall,
        ResponseOutputItemDoneEvent,
        ResponseOutputMessage,
        ResponseOutputText,
    )
except ImportError as exc:  # pragma: no cover (depends on what is installed)
    raise missing_framework("the OpenAI Agents SDK", "openai-agents", exc) from exc

from tanglefuzz.controller import Clock, current, gate, register_runtime_patch
from tanglefuzz.events import GateKind


@register_runtime_patch
@contextlib.contextmanager
def _no_trace_export(rng: random.Random, loop: Clock) -> Any:
    """Tracing ids and the background exporter are not under schedule control, and
    exporting needs a network key; switch tracing off for the run."""
    from agents.tracing import get_trace_provider

    provider: Any = get_trace_provider()
    if not hasattr(provider, "_manual_disabled"):  # a user's own TraceProvider
        was_disabled = bool(getattr(provider, "is_disabled", lambda: False)())
        provider.set_disabled(True)
        try:
            yield
        finally:
            provider.set_disabled(was_disabled)
        return
    was = provider._manual_disabled
    provider.set_disabled(True)
    try:
        yield
    finally:
        provider._manual_disabled = was
        provider._refresh_disabled_flag()


Output = list[Any]
Policy = Callable[[list[Any]], "Output | str"]

_BATCHES = "openai_agents.batches"


def message(text: str, item_id: str = "msg") -> ResponseOutputMessage:
    return ResponseOutputMessage(
        id=item_id,
        type="message",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(text=text, type="output_text", annotations=[], logprobs=[])],
    )


def calls(
    *items: tuple[str, dict[str, Any]], prefix: str = "call"
) -> Callable[[list[Any]], Output]:
    """A policy step that emits these function calls in one response."""

    def step(inputs: list[Any]) -> Output:
        return [
            ResponseFunctionToolCall(
                id=f"fc_{prefix}_{i}",
                call_id=f"{prefix}_{i}",
                name=name,
                arguments=json.dumps(args),
                type="function_call",
                status="completed",
            )
            for i, (name, args) in enumerate(items)
        ]

    return step


def sequence(*steps: Policy | str) -> Policy:
    """Play ``steps`` in order, one per model call, then repeat the last one."""
    counter = itertools.count()

    def policy(inputs: list[Any]) -> Output | str:
        step = steps[min(next(counter), len(steps) - 1)]
        return step if isinstance(step, str) else step(inputs)

    return policy


class PolicyModel(Model):
    """A deterministic model for exploration."""

    def __init__(self, policy: Policy, agent: str = "agent") -> None:
        self.policy = policy
        self.agent = agent
        self.calls = 0

    async def _respond(self, input: str | list[Any]) -> tuple[list[Any], str]:
        """Run the policy, record the batch of each function call, park at
        ``llm.deliver``; shared by the plain and the streamed path."""
        self.calls += 1
        items = [{"role": "user", "content": input}] if isinstance(input, str) else list(input)
        reply = self.policy(items)
        output: list[Any]
        if isinstance(reply, str):
            output = [message(reply, f"msg_{self.agent}_{self.calls}")]
        else:
            output = reply
        response_id = f"resp_{self.agent}_{self.calls}"
        ctl = current()
        if ctl is not None:
            batches = ctl.meta.setdefault(_BATCHES, {})
            tool_calls = [o for o in output if getattr(o, "type", "") == "function_call"]
            for i, item in enumerate(tool_calls):
                batches[item.call_id] = (response_id, i)
        await gate(GateKind.LLM_DELIVER, None, agent=self.agent)
        return output, response_id

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[Any],
        model_settings: Any,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: Any,
        *,
        previous_response_id: str | None = None,
        conversation_id: str | None = None,
        prompt: Any = None,
        **kwargs: Any,
    ) -> ModelResponse:
        output, response_id = await self._respond(input)
        return ModelResponse(output=output, usage=Usage(), response_id=response_id)

    async def stream_response(
        self,
        system_instructions: str | None,
        input: str | list[Any],
        model_settings: Any,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: Any,
        *,
        previous_response_id: str | None = None,
        conversation_id: str | None = None,
        prompt: Any = None,
        **kwargs: Any,
    ) -> AsyncIterator[Any]:
        """The streamed form of :meth:`get_response`: one ``output_item.done`` event
        per output item, then ``response.completed`` with the whole response."""
        output, response_id = await self._respond(input)
        seq = itertools.count()
        for index, item in enumerate(output):
            yield ResponseOutputItemDoneEvent(
                type="response.output_item.done",
                item=item,
                output_index=index,
                sequence_number=next(seq),
            )
        response = Response(
            id=response_id,
            created_at=0,
            model="scripted",
            object="response",
            output=output,
            tool_choice="auto",
            tools=[],
            top_p=None,
            parallel_tool_calls=True,
            status="completed",
        )  # no usage: its detail fields differ between openai releases
        yield ResponseCompletedEvent(
            type="response.completed", response=response, sequence_number=next(seq)
        )


def gate_tool(tool: FunctionTool) -> FunctionTool:
    """Return a copy of ``tool`` whose calls are under control."""
    original = tool.on_invoke_tool

    async def invoke(ctx: Any, args: str) -> Any:
        call_id = str(getattr(ctx, "tool_call_id", "?"))
        ctl = current()
        batch, index = (None, None)
        if ctl is not None:
            batch, index = ctl.meta.get(_BATCHES, {}).get(call_id, (None, None))
            ctl.tool_start(call_id, tool.name, batch=batch, index=index)
        await gate(GateKind.TOOL_START, f"tool:{tool.name}", call_id=call_id)
        try:
            result = await original(ctx, args)
        except asyncio.CancelledError:
            if ctl is not None:
                ctl.tool_commit(call_id, tool.name, ok=None, batch=batch, index=index)
            raise
        except BaseException:
            if ctl is not None:
                ctl.tool_commit(call_id, tool.name, ok=False, batch=batch, index=index)
            raise
        if ctl is not None:
            ctl.tool_commit(call_id, tool.name, batch=batch, index=index)
        return result

    return dataclasses.replace(tool, on_invoke_tool=invoke)


def gate_tools(tools: Iterable[FunctionTool]) -> list[Tool]:
    """Gate every function tool (typed for ``Agent(tools=...)``)."""
    return [gate_tool(t) for t in tools]


class GatedSession(SessionABC):
    """Wraps a session: reads park at ``state.read`` and writes at ``persist.write``.
    Nothing is recorded as a read or write; :meth:`record_persisted` feeds the effect
    ledger."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.session_id = getattr(inner, "session_id", "session")
        self.session_settings = getattr(inner, "session_settings", None)

    async def get_items(self, limit: int | None = None) -> list[Any]:
        await gate(GateKind.STATE_READ, f"session:{self.session_id}")
        items: list[Any] = await self.inner.get_items(limit)
        return items

    async def add_items(self, items: list[Any]) -> None:
        await gate(GateKind.PERSIST_WRITE, f"session:{self.session_id}")
        await self.inner.add_items(items)

    async def pop_item(self) -> Any:
        await gate(GateKind.PERSIST_WRITE, f"session:{self.session_id}")
        return await self.inner.pop_item()

    async def clear_session(self) -> None:
        await gate(GateKind.PERSIST_WRITE, f"session:{self.session_id}")
        await self.inner.clear_session()

    async def record_persisted(self) -> list[Any]:
        """Tell the effect-ledger checker which tool calls the session holds (by their
        outputs) and return the items."""
        items: list[Any] = await self.inner.get_items()
        ctl = current()
        if ctl is not None:
            ctl.snapshot_taken()
            for item in items:
                if _field(item, "type") == "function_call_output":
                    ctl.persisted(str(_field(item, "call_id")))
        return items


def _field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def session_protocol(items: Sequence[Any]) -> list[Any]:
    """Every function call in a session has exactly one output, and every output has a
    call (provider rule for the next request)."""
    from tanglefuzz.checkers import Violation

    calls_ = [str(_field(i, "call_id")) for i in items if _field(i, "type") == "function_call"]
    outs = [str(_field(i, "call_id")) for i in items if _field(i, "type") == "function_call_output"]
    out: list[Violation] = []
    for c in sorted(set(calls_) - set(outs)):
        out.append(Violation("protocol-orphan-call", f"session has call {c} without its output"))
    for c in sorted(set(outs) - set(calls_)):
        out.append(Violation("protocol-orphan-output", f"session has output {c} without its call"))
    return out


class Tracked:
    """A proxy that records attribute reads and writes on a shared object as reads and
    writes of ``<name>.<attr>``. Use it for a run context shared by parallel tools."""

    def __init__(self, target: Any, name: str = "context") -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_name", name)

    def __getattr__(self, attr: str) -> Any:
        value = getattr(object.__getattribute__(self, "_target"), attr)
        ctl = current()
        if ctl is not None and not attr.startswith("_"):
            ctl.read(f"{object.__getattribute__(self, '_name')}.{attr}", value)
        return value

    def __setattr__(self, attr: str, value: Any) -> None:
        setattr(object.__getattribute__(self, "_target"), attr, value)
        ctl = current()
        if ctl is not None:
            ctl.write(f"{object.__getattribute__(self, '_name')}.{attr}", value)
