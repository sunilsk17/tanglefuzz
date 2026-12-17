"""LangGraph / LangChain adapter (docs/DESIGN.md, section 2.11).

Public hooks only:

- :class:`ScriptedChatModel`: a chat model whose replies are a deterministic function of
  the messages the agent actually sent; it parks at ``llm.deliver`` before replying.
- :func:`tool_gate`: an ``awrap_tool_call`` wrapper for ``ToolNode`` that records each
  tool call (with its batch and issue position) and parks before the tool body runs.
- :class:`GatedStore`: a ``BaseStore`` wrapper that parks before every get/put and
  records reads and writes for the checkers.
- :func:`message_protocol` and :func:`record_persisted`: checks on the persisted
  message list.

Requires ``langgraph`` and ``langchain-core`` (``pip install tanglefuzz[langgraph]``).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import random
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from typing import Any

from tanglefuzz.adapters import missing_framework

try:
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langgraph.store.base import BaseStore, GetOp, Op, PutOp, Result
    from pydantic import ConfigDict, Field
except ImportError as exc:  # pragma: no cover (depends on what is installed)
    raise missing_framework("LangGraph", "langgraph", exc) from exc

from tanglefuzz.checkers import Violation
from tanglefuzz.controller import Clock, current, gate, gate_sync, register_runtime_patch
from tanglefuzz.events import GateKind

Policy = Callable[[list[BaseMessage]], "BaseMessage | str"]


@register_runtime_patch
@contextlib.contextmanager
def _seeded_langchain_ids(rng: random.Random, loop: Clock) -> Any:
    """langchain-core draws run and message ids from ``uuid_utils.uuid7``; seed them."""
    import langchain_core.utils.uuid as lc_uuid

    real = getattr(lc_uuid, "_uuid_utils_uuid7")  # noqa: B009

    def fake(*args: Any, **kwargs: Any) -> uuid.UUID:
        n = rng.getrandbits(128)
        n = (n & ~(0xF << 76)) | (7 << 76)  # version 7
        n = (n & ~(0x3 << 62)) | (0x2 << 62)  # RFC 4122 variant
        return uuid.UUID(int=n)

    setattr(lc_uuid, "_uuid_utils_uuid7", fake)  # noqa: B010
    try:
        yield
    finally:
        setattr(lc_uuid, "_uuid_utils_uuid7", real)  # noqa: B010


# ---------------------------------------------------------------------------
# Scripted model


def tool_calls(
    *calls: tuple[str, dict[str, Any]], prefix: str = "call", content: str = ""
) -> Callable[[list[BaseMessage]], AIMessage]:
    """A policy step that emits these tool calls in one message. Ids are deterministic:
    ``{prefix}_0``, ``{prefix}_1``, ..."""

    def step(messages: list[BaseMessage]) -> AIMessage:
        return AIMessage(
            content=content,
            tool_calls=[
                {"name": name, "args": args, "id": f"{prefix}_{i}", "type": "tool_call"}
                for i, (name, args) in enumerate(calls)
            ],
        )

    return step


def sequence(*steps: Policy | str) -> Policy:
    """A policy that plays ``steps`` in order, one per model call, then repeats the last
    one. A step is a string reply or a function of the messages."""
    counter = itertools.count()

    def policy(messages: list[BaseMessage]) -> BaseMessage | str:
        i = min(next(counter), len(steps) - 1)
        step = steps[i]
        return step if isinstance(step, str) else step(messages)

    return policy


class ScriptedChatModel(BaseChatModel):
    """A deterministic chat model for exploration.

    The reply is computed from the prompt when the model is called, then the caller parks
    at ``llm.deliver`` until the controller releases it: the window between building the
    prompt and acting on the reply is where stale-read and lost-update bugs live.
    """

    policy: Any = Field(description="Callable[[list[BaseMessage]], BaseMessage | str]")
    agent: str = "agent"
    calls: int = 0
    model_config = ConfigDict(arbitrary_types_allowed=True)

    @property
    def _llm_type(self) -> str:
        return "tanglefuzz-scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedChatModel:
        return self

    def _reply(self, messages: list[BaseMessage]) -> ChatResult:
        self.calls += 1
        reply = self.policy(list(messages))
        message = AIMessage(content=reply) if isinstance(reply, str) else reply
        if not message.id:
            message.id = f"{self.agent}-msg-{self.calls}"
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        result = self._reply(messages)
        gate_sync(GateKind.LLM_DELIVER, None, agent=self.agent)  # thread mode only
        return result

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        result = self._reply(messages)
        await gate(GateKind.LLM_DELIVER, None, agent=self.agent)
        return result


# ---------------------------------------------------------------------------
# Tools


def _messages_of(state: Any) -> list[BaseMessage]:
    if isinstance(state, dict):
        msgs = state.get("messages", [])
    elif isinstance(state, list):
        msgs = state
    else:
        msgs = getattr(state, "messages", [])
    return list(msgs)


def _locate(state: Any, call_id: str) -> tuple[str | None, int | None]:
    """Find which AI message issued ``call_id`` and at which position."""
    for message in reversed(_messages_of(state)):
        if isinstance(message, AIMessage) and message.tool_calls:
            for i, call in enumerate(message.tool_calls):
                if call.get("id") == call_id:
                    return message.id, i
    return None, None


ToolWrapper = Callable[[Any, Callable[[Any], Awaitable[Any]]], Awaitable[Any]]


def tool_gate() -> ToolWrapper:
    """An ``awrap_tool_call`` wrapper for ``ToolNode`` that puts every tool call under
    control: ``ToolNode(tools, awrap_tool_call=tool_gate())``."""

    async def wrapper(request: Any, execute: Callable[[Any], Awaitable[Any]]) -> Any:
        call = request.tool_call
        call_id = str(call.get("id"))
        name = str(call.get("name"))
        batch, index = _locate(request.state, call_id)
        ctl = current()
        if ctl is not None:
            ctl.tool_start(call_id, name, batch=batch, index=index)
        await gate(GateKind.TOOL_START, f"tool:{name}", call_id=call_id)
        try:
            result = await execute(request)
        except asyncio.CancelledError:
            if ctl is not None:
                ctl.tool_commit(call_id, name, ok=None, batch=batch, index=index)
            raise
        except BaseException:
            if ctl is not None:
                ctl.tool_commit(call_id, name, ok=False, batch=batch, index=index)
            raise
        if ctl is not None:
            ctl.tool_commit(call_id, name, batch=batch, index=index)
        return result

    return wrapper


def tool_gate_sync() -> Callable[[Any, Callable[[Any], Any]], Any]:
    """The ``wrap_tool_call`` counterpart of :func:`tool_gate` for sync graphs in thread
    mode: ``ToolNode(tools, wrap_tool_call=tool_gate_sync())``."""

    def wrapper(request: Any, execute: Callable[[Any], Any]) -> Any:
        call = request.tool_call
        call_id = str(call.get("id"))
        name = str(call.get("name"))
        batch, index = _locate(request.state, call_id)
        ctl = current()
        if ctl is not None:
            ctl.tool_start(call_id, name, batch=batch, index=index)
        gate_sync(GateKind.TOOL_START, f"tool:{name}", call_id=call_id)
        try:
            result = execute(request)
        except BaseException:
            if ctl is not None:
                ctl.tool_commit(call_id, name, ok=False, batch=batch, index=index)
            raise
        if ctl is not None:
            ctl.tool_commit(call_id, name, batch=batch, index=index)
        return result

    return wrapper


# ---------------------------------------------------------------------------
# Store


class GatedStore(BaseStore):
    """Wraps another store. Async operations park before each get/put; all operations are
    recorded as reads and writes of ``store:<namespace>/<key>``."""

    def __init__(self, inner: BaseStore) -> None:
        self.inner = inner

    @staticmethod
    def _key(op: GetOp | PutOp) -> str:
        return "store:" + "/".join(op.namespace) + "/" + op.key

    def _record(self, op: Op, result: Result) -> None:
        ctl = current()
        if ctl is None:
            return
        if isinstance(op, GetOp):
            value = getattr(result, "value", None)
            ctl.read(self._key(op), value)
        elif isinstance(op, PutOp):
            ctl.write(self._key(op), op.value)

    def batch(self, ops: Iterable[Op]) -> list[Result]:
        results: list[Result] = []
        for op in ops:
            (result,) = self.inner.batch([op])
            self._record(op, result)
            results.append(result)
        return results

    async def abatch(self, ops: Iterable[Op]) -> list[Result]:
        results: list[Result] = []
        for op in ops:
            if isinstance(op, GetOp):
                await gate(GateKind.STATE_READ, self._key(op))
            elif isinstance(op, PutOp):
                await gate(GateKind.STATE_WRITE, self._key(op))
            (result,) = await self.inner.abatch([op])
            self._record(op, result)
            results.append(result)
        return results


# ---------------------------------------------------------------------------
# Checks on the persisted message list


def message_protocol(messages: Sequence[BaseMessage]) -> list[Violation]:
    """Provider rule: an AI message with tool calls must be followed directly by one tool
    message per call, before any other message (LangGraph #9556 breaks this)."""
    out: list[Violation] = []
    msgs = list(messages)
    for i, message in enumerate(msgs):
        if not (isinstance(message, AIMessage) and message.tool_calls):
            continue
        expected = {c.get("id") for c in message.tool_calls}
        following = msgs[i + 1 : i + 1 + len(expected)]
        got = {m.tool_call_id for m in following if isinstance(m, ToolMessage)}
        if got != expected or len(following) < len(expected):
            intruders = [type(m).__name__ for m in following if not isinstance(m, ToolMessage)]
            out.append(
                Violation(
                    "protocol-tool-results",
                    f"message {i} issued {sorted(map(str, expected))} but the next messages are "
                    f"{[getattr(m, 'tool_call_id', type(m).__name__) for m in following]}"
                    + (f" (intruders: {intruders})" if intruders else ""),
                )
            )
    return out


def record_persisted(messages: Sequence[BaseMessage]) -> None:
    """Tell the effect-ledger checker which tool calls the final state contains."""
    ctl = current()
    if ctl is None:
        return
    ctl.snapshot_taken()
    for message in messages:
        if isinstance(message, ToolMessage):
            ctl.persisted(message.tool_call_id)


# ---------------------------------------------------------------------------
# Checkpointers and create_agent middleware


def gate_checkpointer(saver: Any) -> Any:
    """Make a checkpointer's writes scheduling points: ``aput``/``put`` and
    ``aput_writes``/``put_writes`` park at ``persist.write`` first (the sync ones in thread
    mode). Patches the instance in place and returns it. Persistence races (LangGraph
    #8115, #8039, #9676) live here."""
    for name in ("put", "put_writes", "delete_thread"):
        original_sync = getattr(saver, name, None)
        if original_sync is None:
            continue

        def make_sync(method: Callable[..., Any], label: str) -> Callable[..., Any]:
            def gated(*args: Any, **kwargs: Any) -> Any:
                gate_sync(GateKind.PERSIST_WRITE, f"checkpoint:{label}")
                return method(*args, **kwargs)

            return gated

        setattr(saver, name, make_sync(original_sync, name))
    for name in ("aput", "aput_writes", "adelete_thread"):
        original = getattr(saver, name, None)
        if original is None:
            continue

        def make(method: Callable[..., Awaitable[Any]], label: str) -> Callable[..., Any]:
            async def gated(*args: Any, **kwargs: Any) -> Any:
                await gate(GateKind.PERSIST_WRITE, f"checkpoint:{label}")
                return await method(*args, **kwargs)

            return gated

        setattr(saver, name, make(original, name))
    return saver


@contextlib.contextmanager
def race_points(
    attributes: Iterable[tuple[type, str]] | None = None,
) -> Iterator[None]:
    """Expose races on framework-internal attributes that sync (thread-mode) graphs
    mutate from several worker threads. Each attribute becomes a recorded read (followed
    by a scheduling point) and a recorded write, under the key ``Class.attr``. The
    default is ``PregelLoop.checkpoint_pending_writes``, which ``put_writes`` rebuilds
    from worker threads without a lock (LangGraph #8115). Opt in by wrapping the graph
    calls of a thread-mode program. A read starts a new transaction of the reading
    thread and its later writes belong to it, so a lost update shows as ``G-single``.
    In-place mutation (``.extend``) is not seen as a write."""
    if attributes is None:
        from langgraph.pregel._loop import PregelLoop

        attributes = [(PregelLoop, "checkpoint_pending_writes")]
    installed: list[tuple[type, str, Any]] = []
    epochs: dict[str, int] = {}  # per thread: each read starts a new transaction

    def txn_of(ctl: Any, *, new: bool) -> str:
        name = str(ctl.task_name())
        if new:
            epochs[name] = epochs.get(name, 0) + 1
        return f"{name}#{epochs.get(name, 0)}"

    for cls, attr in attributes:
        key = f"{cls.__name__}.{attr}"

        def getter(obj: Any, attr: str = attr, key: str = key) -> Any:
            try:
                value = obj.__dict__[attr]
            except KeyError:
                raise AttributeError(attr) from None
            ctl = current()
            if ctl is not None:
                size = len(value) if isinstance(value, list) else None
                ctl.read(key, size, txn=txn_of(ctl, new=True))
                gate_sync(GateKind.STATE_READ, key)
            return value

        def setter(obj: Any, value: Any, attr: str = attr, key: str = key) -> None:
            obj.__dict__[attr] = value
            ctl = current()
            if ctl is not None:
                size = len(value) if isinstance(value, list) else None
                ctl.write(key, size, txn=txn_of(ctl, new=False))

        installed.append((cls, attr, cls.__dict__.get(attr, _MISSING)))
        setattr(cls, attr, property(getter, setter))
    try:
        yield
    finally:
        for cls, attr, old in installed:
            if old is _MISSING:
                delattr(cls, attr)
            else:
                setattr(cls, attr, old)


_MISSING = object()


def agent_middleware() -> Any:
    """An ``AgentMiddleware`` for ``langchain.agents.create_agent`` that puts every tool
    call under control, like :func:`tool_gate` does for a ``ToolNode``. Needs
    ``langchain`` (not part of ``tanglefuzz[langgraph]``)."""
    try:
        from langchain.agents.middleware import AgentMiddleware
    except ImportError as exc:
        raise ImportError(
            f"agent_middleware needs langchain: pip install langchain (import failed: {exc})"
        ) from exc

    wrapper = tool_gate()

    class TanglefuzzMiddleware(AgentMiddleware):
        async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
            return await wrapper(request, handler)

    return TanglefuzzMiddleware()
