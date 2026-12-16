"""LangMem adapter: long-term agent memory on a LangGraph store
(``pip install 'tanglefuzz[langmem]'``).

LangMem's ``MemoryStoreManager`` (``create_memory_store_manager``) is a read-modify-write
pipeline around an LLM call: ``ainvoke`` searches the store namespace, asks the model
(through trustcall) to insert new memories or JSON-patch existing ones, and ``aput``\\ s the
whole patched documents back. Nothing coordinates concurrent calls on one namespace.

What this module adds:

- :class:`MemoryStore`: wraps a LangGraph ``BaseStore`` (``InMemoryStore`` by default) and
  extends the LangGraph adapter's :class:`~tanglefuzz.adapters.langgraph.GatedStore` to
  searches. Every async ``search``/``get`` parks at ``state.read`` and every
  ``put``/``delete`` at ``state.write`` first. A document is the key
  ``store:<namespace>/<key>``. A search also reads, and a put that creates a key or a
  delete also writes, the namespace key ``store:<namespace>/*``, so a search that misses
  a document another call is about to insert is a predicate read the checkers can see.
- While a schedule runs, each ``MemoryStoreManager.ainvoke`` is the transaction
  ``langmem.manager#<n>`` (unless the program opened one with ``tf.transaction``).
- Scripted model helpers: :func:`instances` reads the existing documents trustcall shows
  the model, :func:`insert`, :func:`patch` and :func:`remove` build its tool calls, and
  :func:`manager_policy` turns a function of (conversation, existing documents) into a
  :class:`~tanglefuzz.adapters.langgraph.ScriptedChatModel` policy. The model parks at
  ``llm.deliver`` between building its reply and returning it.

trustcall and LangMem draw ids from ``uuid.uuid4``, which tanglefuzz seeds per schedule.
"""

from __future__ import annotations

import contextlib
import functools
import random
import re
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from tanglefuzz.adapters import missing_framework

try:
    from langchain_core.messages import AIMessage, BaseMessage
    from langgraph.store.base import BaseStore, GetOp, Item, Op, PutOp, Result, SearchOp
    from langgraph.store.memory import InMemoryStore
    from langmem.knowledge.extraction import MemoryStoreManager
except ImportError as exc:  # pragma: no cover (depends on what is installed)
    raise missing_framework("LangMem", "langmem", exc) from exc

from tanglefuzz import controller as _ctl
from tanglefuzz.adapters.langgraph import GatedStore, ScriptedChatModel
from tanglefuzz.controller import Clock, current, gate, register_runtime_patch, transaction
from tanglefuzz.events import GateKind

# ---------------------------------------------------------------------------
# Store


def doc_key(namespace: Iterable[str], key: str) -> str:
    """The state key of one document."""
    return "store:" + "/".join(namespace) + "/" + key


def namespace_key(namespace: Iterable[str]) -> str:
    """The key that stands for the set of documents in a namespace (or under a prefix)."""
    return "store:" + "/".join(namespace) + "/*"


def _content(value: Any) -> Any:
    if isinstance(value, dict) and "content" in value:
        return value["content"]
    return value


class MemoryStore(GatedStore):
    """A gated, recorded LangGraph store for LangMem (see the module docstring)."""

    def __init__(self, inner: BaseStore | None = None) -> None:
        super().__init__(inner if inner is not None else InMemoryStore())

    def _record(self, op: Op, result: Result) -> None:
        ctl = current()
        if ctl is None:
            return
        if isinstance(op, SearchOp):
            ctl.read(namespace_key(op.namespace_prefix))
            for item in result if isinstance(result, list) else []:
                if isinstance(item, Item):
                    ctl.read(doc_key(item.namespace, item.key), _content(item.value))
        elif isinstance(op, GetOp):
            ctl.read(doc_key(op.namespace, op.key), _content(getattr(result, "value", None)))
        elif isinstance(op, PutOp):
            ctl.write(doc_key(op.namespace, op.key), _content(op.value))

    def _exists(self, op: PutOp) -> bool:
        return self.inner.get(op.namespace, op.key) is not None

    def batch(self, ops: Iterable[Op]) -> list[Result]:
        results: list[Result] = []
        for op in ops:
            created = isinstance(op, PutOp) and (op.value is None or not self._exists(op))
            (result,) = self.inner.batch([op])
            self._record(op, result)
            ctl = current()
            if created and ctl is not None and isinstance(op, PutOp):
                change = "delete" if op.value is None else "insert"
                ctl.write(namespace_key(op.namespace), change)
            results.append(result)
        return results

    async def abatch(self, ops: Iterable[Op]) -> list[Result]:
        results: list[Result] = []
        for op in ops:
            if isinstance(op, SearchOp):
                await gate(GateKind.STATE_READ, namespace_key(op.namespace_prefix), op="search")
            elif isinstance(op, GetOp):
                await gate(GateKind.STATE_READ, doc_key(op.namespace, op.key), op="get")
            elif isinstance(op, PutOp):
                name = "delete" if op.value is None else "put"
                await gate(GateKind.STATE_WRITE, doc_key(op.namespace, op.key), op=name)
            results.extend(self.batch([op]))
        return results


# ---------------------------------------------------------------------------
# Transactions


def _labelled(real: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(real)
    async def ainvoke(self: Any, *args: Any, **kwargs: Any) -> Any:
        ctl = current()
        label = None
        if ctl is not None and _ctl._txn.get() is None:
            counts: dict[str, int] = ctl.meta.setdefault("langmem.calls", {})
            counts["manager"] = counts.get("manager", 0) + 1
            label = f"langmem.manager#{counts['manager']}"
        with transaction(label) if label else contextlib.nullcontext():
            return await real(self, *args, **kwargs)

    return ainvoke


@register_runtime_patch
@contextlib.contextmanager
def _langmem_runtime(rng: random.Random, clock: Clock) -> Iterator[None]:
    real = MemoryStoreManager.__dict__["ainvoke"]
    MemoryStoreManager.ainvoke = _labelled(real)
    try:
        yield
    finally:
        MemoryStoreManager.ainvoke = real


# ---------------------------------------------------------------------------
# Scripted model

_INSTANCE = re.compile(
    r'<instance id=(?P<id>\S+) schema_type="(?P<schema>[^"]+)">\n(?P<body>.*?)\n</instance>',
    re.S,
)
_SESSION = re.compile(r"<session_[^>]*>\n(?P<convo>.*?)\n</session_", re.S)


def instances(messages: list[BaseMessage]) -> list[tuple[str, str, str]]:
    """The existing documents trustcall shows the model: ``(id, schema, body)``."""
    text = "\n".join(str(m.content) for m in messages)
    return [(m["id"], m["schema"], m["body"]) for m in _INSTANCE.finditer(text)]


def conversation(messages: list[BaseMessage]) -> str:
    """The conversation the memory manager was asked about."""
    text = "\n".join(str(m.content) for m in messages)
    match = _SESSION.search(text)
    return match["convo"] if match else ""


ToolCall = tuple[str, dict[str, Any]]


def insert(schema: str, **fields: Any) -> ToolCall:
    """A tool call that inserts a new document of ``schema``."""
    return schema, fields


def patch(doc_id: str, **fields: Any) -> ToolCall:
    """A ``PatchDoc`` call that replaces these top-level fields of document ``doc_id``."""
    patches = [{"op": "replace", "path": f"/{k}", "value": v} for k, v in fields.items()]
    return "PatchDoc", {"json_doc_id": doc_id, "planned_edits": "scripted", "patches": patches}


def remove(doc_id: str) -> ToolCall:
    """A ``RemoveDoc`` call."""
    return "RemoveDoc", {"json_doc_id": doc_id}


Decide = Callable[[str, list[tuple[str, str, str]]], list[ToolCall]]


def manager_policy(decide: Decide) -> Callable[[list[BaseMessage]], AIMessage]:
    """A ``ScriptedChatModel`` policy for a memory manager: ``decide(conversation,
    existing documents)`` returns the tool calls to make."""
    counter = iter(range(1_000_000))

    def policy(messages: list[BaseMessage]) -> AIMessage:
        calls = decide(conversation(messages), instances(messages))
        n = next(counter)
        return AIMessage(
            content="",
            tool_calls=[
                {"name": name, "args": args, "id": f"mem_{n}_{i}", "type": "tool_call"}
                for i, (name, args) in enumerate(calls)
            ],
        )

    return policy


def scripted_model(decide: Decide, agent: str = "memory") -> ScriptedChatModel:
    """A scripted chat model for ``create_memory_store_manager``."""
    return ScriptedChatModel(policy=manager_policy(decide), agent=agent)
