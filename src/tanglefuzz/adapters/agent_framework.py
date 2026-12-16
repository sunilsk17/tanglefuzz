"""Microsoft Agent Framework adapter.

Workflows: while a schedule runs, every message delivery to an executor
(``Executor.execute``) is a ``route`` gate named after the target executor, and the
workflow ``State`` records its reads and writes as ``state:<key>`` (MAF state access is
synchronous, so it records but does not park). Executors that ``await`` between
``get_state`` and ``set_state`` (an agent call, a tool, a send) can then interleave.

Agents: :class:`ScriptedChatClient` replays a policy instead of calling a model and
parks at ``llm.deliver``; :func:`tool_middleware` puts every function call under control
(``tool.start``/``tool.commit``), like the LangGraph and OpenAI adapters.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import random
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from typing import Any

from tanglefuzz.adapters import missing_framework

try:
    from agent_framework import (
        BaseChatClient,
        ChatResponse,
        ChatResponseUpdate,
        Content,
        Executor,
        FunctionInvocationContext,
        FunctionInvocationLayer,
        FunctionMiddleware,
        Message,
    )
    from agent_framework._workflows._state import State
except ImportError as exc:  # pragma: no cover (depends on what is installed)
    raise missing_framework("Microsoft Agent Framework", "agent-framework", exc) from exc

from tanglefuzz.controller import Clock, current, gate, register_runtime_patch
from tanglefuzz.events import GateKind

_MISSING = object()


@register_runtime_patch
@contextlib.contextmanager
def _controlled_workflows(rng: random.Random, clock: Clock) -> Iterator[None]:
    real_execute = Executor.execute
    real_get, real_set, real_delete = State.get, State.set, State.delete

    async def execute(self: Executor, message: Any, *args: Any, **kwargs: Any) -> None:
        await gate(GateKind.ROUTE, f"deliver:{self.id}", executor=self.id)
        await real_execute(self, message, *args, **kwargs)

    def get(self: State, key: str, default: Any = None) -> Any:
        value = real_get(self, key, _MISSING)
        ctl = current()
        if ctl is not None and not key.startswith("_"):
            ctl.read(f"state:{key}", None if value is _MISSING else value)
        return default if value is _MISSING else value

    def set_(self: State, key: str, value: Any) -> None:
        real_set(self, key, value)
        ctl = current()
        if ctl is not None and not key.startswith("_"):
            ctl.write(f"state:{key}", value)

    def delete(self: State, key: str) -> None:
        real_delete(self, key)
        ctl = current()
        if ctl is not None and not key.startswith("_"):
            ctl.write(f"state:{key}", None)

    Executor.execute = execute  # type: ignore[method-assign]
    State.get, State.set, State.delete = get, set_, delete  # type: ignore[method-assign]
    try:
        yield
    finally:
        Executor.execute = real_execute  # type: ignore[method-assign]
        State.get, State.set, State.delete = real_get, real_set, real_delete  # type: ignore[method-assign]


# ---------------------------------------------------------------------------
# Agents

Output = list[Content] | str
Policy = Callable[[list[Message]], Output]


def calls(*items: tuple[str, dict[str, Any]], prefix: str = "call") -> Policy:
    """A policy step that answers with these function calls in one response."""

    def step(messages: list[Message]) -> Output:
        return [
            Content.from_function_call(call_id=f"{prefix}_{i}", name=name, arguments=args)
            for i, (name, args) in enumerate(items)
        ]

    return step


def sequence(*steps: Policy | str) -> Policy:
    """Use the steps in turn, one per model call; the last one repeats."""
    counter = itertools.count()

    def policy(messages: list[Message]) -> Output:
        i = min(next(counter), len(steps) - 1)
        step = steps[i]
        return step if isinstance(step, str) else step(messages)

    return policy


class ScriptedChatClient(FunctionInvocationLayer[Any], BaseChatClient):
    """A chat client that answers from a policy and parks at ``llm.deliver``.
    Works with ``agent.run(...)`` and ``agent.run(..., stream=True)``."""

    def __init__(self, policy: Policy, agent: str = "agent", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.policy = policy
        self.agent = agent
        self.calls = 0

    def _inner_get_response(
        self, *, messages: Sequence[Message], stream: bool = False, **kwargs: Any
    ) -> Any:
        if not stream:
            return self._respond(messages)

        async def updates() -> AsyncIterator[ChatResponseUpdate]:
            response = await self._respond(messages)
            for msg in response.messages:
                yield ChatResponseUpdate(
                    role="assistant",
                    contents=list(msg.contents),
                    response_id=response.response_id,
                    message_id=response.response_id,
                )

        return self._build_response_stream(updates())

    async def _respond(self, messages: Sequence[Message]) -> ChatResponse:
        """Run the policy, queue the function calls' ids, park at ``llm.deliver``;
        shared by the plain and the streamed path."""
        self.calls += 1
        reply = self.policy(list(messages))
        contents = [Content.from_text(reply)] if isinstance(reply, str) else reply
        response_id = f"resp_{self.agent}_{self.calls}"
        ctl = current()
        if ctl is not None:
            # function middleware does not see call ids: queue them by (name, args)
            pending = ctl.meta.setdefault(_CALLS, {})
            index = 0
            for item in contents:
                if item.type == "function_call":
                    key = (item.name, _args_key(item.arguments))
                    pending.setdefault(key, []).append((item.call_id, response_id, index))
                    index += 1
        await gate(GateKind.LLM_DELIVER, None, agent=self.agent)
        return ChatResponse(
            messages=[Message(role="assistant", contents=contents)],
            response_id=response_id,
        )


class ToolGate(FunctionMiddleware):
    """Function middleware that puts each function call under control."""

    async def process(self, context: FunctionInvocationContext, call_next: Any) -> None:
        name = str(context.function.name)
        call_id, batch, index = name, None, None
        ctl = current()
        if ctl is not None:
            queue = ctl.meta.get(_CALLS, {}).get((name, _args_key(context.arguments)))
            if queue:
                call_id, batch, index = queue.pop(0)
            ctl.tool_start(call_id, name, batch=batch, index=index)
        await gate(GateKind.TOOL_START, f"tool:{name}", call_id=call_id)
        try:
            await call_next()
        except BaseException:
            if ctl is not None:
                ctl.tool_commit(call_id, name, ok=False, batch=batch, index=index)
            raise
        if ctl is not None:
            ctl.tool_commit(call_id, name, batch=batch, index=index)


_CALLS = "agent_framework.calls"


def _args_key(arguments: Any) -> str:
    if arguments is None:
        return "{}"
    if isinstance(arguments, str):
        text = arguments
        try:
            arguments = json.loads(text or "{}")
        except ValueError:
            return text
    if hasattr(arguments, "model_dump"):
        arguments = arguments.model_dump()
    return json.dumps(dict(arguments), sort_keys=True, default=str)


def tool_middleware() -> ToolGate:
    return ToolGate()
