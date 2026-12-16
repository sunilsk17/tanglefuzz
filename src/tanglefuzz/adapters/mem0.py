"""mem0 adapter (agent long-term memory, ``pip install 'tanglefuzz[memory]'``).

mem0's ``add()`` is a read-modify-write pipeline around an LLM call: it searches the
vector store for the scope's existing memories, asks the LLM to extract facts, drops
facts whose hash it saw in that search, and inserts the rest. ``update()`` reads a
memory's payload, merges the change and writes the whole payload back. Concurrent calls
can therefore interleave between the read and the write.

What this module does while a schedule runs:

- Every vector store mem0 creates (the memory store and the lazily created entity store)
  is gated and recorded: ``search``/``keyword_search``/``search_batch``/``list``/``get``
  are reads, ``insert``/``update``/``delete`` are writes. A memory is the state key
  ``mem0.<first 8 hex digits of its id>``. A search or list also reads, and an insert or
  delete also writes, the *scope* key ``mem0.scope:<collection>:<user_id=...>`` (exact
  match on user/agent/run ids), so a search that misses a memory another call is about
  to insert is a predicate read the checkers can see (#6515 shows as ``G-single`` on it).
- Each public ``Memory``/``AsyncMemory`` call (``add``, ``update``, ``search``, ...) is
  one transaction ``mem0.<method>#<n>`` unless the program already opened one with
  ``tf.transaction``.
- **asyncio mode** (``AsyncMemory``, ``async def`` programs): ``AsyncMemory`` sends every
  store and LLM call through ``asyncio.to_thread``. For store calls and LLM calls that
  becomes a typed gate (``state.read``/``state.write``/``llm.deliver``) and the call then
  runs on the loop thread; other ``to_thread`` calls (embedder, history DB) keep the
  controlled loop's ``thread.run`` gate. Each store call is therefore atomic: races
  *inside* a store (mem0 #8252, #4892) need thread mode.
- **thread mode** (sync ``Memory``, plain ``def`` programs with threads): the store
  wrappers and :class:`ScriptedLlm` park with ``gate_sync``. :func:`faiss_race_points`
  adds scheduling points inside a FAISS store (#8252).
- Ids are deterministic: mem0 draws memory ids from ``uuid.uuid4``, which the run seeds
  (and :func:`_mem0_runtime` seeds the module references mem0 holds), and ``datetime.now``
  in mem0's ``main`` module follows the virtual clock. Telemetry is off.

:func:`make_memory` builds a ``Memory``/``AsyncMemory`` with no network and no keys: a
:class:`ScriptedLlm`, the deterministic :class:`HashEmbedder`, an in-process FAISS store
and an in-memory SQLite history DB.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import datetime as _dt
import functools
import hashlib
import json
import os
import random
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

os.environ.setdefault("MEM0_TELEMETRY", "False")

from tanglefuzz.adapters import missing_framework

try:
    import mem0.memory.main as mem0_main
    import mem0.memory.telemetry as mem0_telemetry
    import mem0.utils.spacy_models as mem0_spacy
    from mem0 import AsyncMemory, Memory
    from mem0.configs.base import MemoryConfig
    from mem0.embeddings.base import EmbeddingBase
    from mem0.llms.base import LLMBase
    from mem0.utils.factory import EmbedderFactory, LlmFactory, VectorStoreFactory
    from mem0.vector_stores.base import VectorStoreBase
except ImportError as exc:  # pragma: no cover (depends on what is installed)
    raise missing_framework("mem0", "memory", exc) from exc

from tanglefuzz import controller as _ctl
from tanglefuzz.controller import (
    Clock,
    Controller,
    current,
    gate,
    gate_sync,
    register_runtime_patch,
    transaction,
)
from tanglefuzz.events import GateKind

READS = ("search", "keyword_search", "search_batch", "list", "get")
WRITES = ("insert", "update", "delete")
_SCOPE_IDS = ("user_id", "agent_id", "run_id")
_PUBLIC = ("add", "update", "delete", "delete_all", "search", "get", "get_all", "history")
_GATED = "_tanglefuzz_gated"
_ENTITIES_ATTR = "_tanglefuzz_entities"
# during a run: does the public mem0 call in progress extract entities (spaCy)?
_entities_on: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "tanglefuzz_mem0_entities", default=True
)


# ---------------------------------------------------------------------------
# Keys and recording


def memory_key(memory_id: Any) -> str:
    """The state key of a memory: ``mem0.`` and the first 8 hex digits of its id."""
    return f"mem0.{str(memory_id).replace('-', '')[:8]}"


def scope_key(store: Any, ids: dict[str, Any] | None) -> str:
    """The key that stands for the set of memories in one (user, agent, run) scope."""
    collection = getattr(store, "collection_name", "store")
    parts = [f"{k}={ids[k]}" for k in _SCOPE_IDS if ids and ids.get(k)]
    return f"mem0.scope:{collection}:" + (",".join(parts) or "*")


def _data(payload: Any) -> Any:
    return payload.get("data") if isinstance(payload, dict) else None


def _rows(result: Any) -> list[Any]:
    """Flatten a store result (``list`` returns ``[rows]``, ``search_batch`` a row list
    per query) into rows with ``id`` and ``payload``."""
    if not isinstance(result, (list, tuple)):
        return []
    out: list[Any] = []
    for item in result:
        if isinstance(item, (list, tuple)):
            out.extend(item)
        elif item is not None:
            out.append(item)
    return out


_depth = threading.local()


def _op_key(name: str, store: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    if name in ("get", "update", "delete"):
        vid = kwargs.get("vector_id", args[0] if args else None)
        return memory_key(vid)
    if name == "insert":
        ids = kwargs.get("ids", args[2] if len(args) > 2 else None) or []
        return memory_key(ids[0]) if ids else f"mem0.insert:{store.collection_name}"
    filters = kwargs.get("filters")
    return scope_key(store, filters if isinstance(filters, dict) else None)


def _record(name: str, store: Any, real_get: Any, args: tuple[Any, ...], kw: dict[str, Any]) -> Any:
    """Run the store operation and record it (the caller already gated)."""
    ctl = current()
    if name == "delete":
        vid = kw.get("vector_id", args[0] if args else None)
        before = real_get(vid) if ctl is not None else None
        result = getattr(type(store), name)(store, *args, **kw)
        if ctl is not None:
            ctl.write(memory_key(vid), None)
            if before is not None:
                ctl.write(scope_key(store, before.payload or {}), "delete")
        return result
    result = getattr(type(store), name)(store, *args, **kw)
    if ctl is None:
        return result
    if name in ("search", "keyword_search", "search_batch", "list"):
        filters = kw.get("filters")
        ctl.read(scope_key(store, filters if isinstance(filters, dict) else None))
        for row in _rows(result):
            ctl.read(memory_key(row.id), _data(row.payload))
    elif name == "get":
        ctl.read(
            memory_key(kw.get("vector_id", args[0] if args else None)),
            _data(getattr(result, "payload", None)),
        )
    elif name == "insert":
        vectors = kw.get("vectors", args[0] if args else [])
        payloads = kw.get("payloads", args[1] if len(args) > 1 else None) or [{}] * len(vectors)
        ids = kw.get("ids", args[2] if len(args) > 2 else None) or []
        scopes: list[str] = []
        for vid, payload in zip(ids, payloads, strict=False):
            ctl.write(memory_key(vid), _data(payload))
            key = scope_key(store, payload)
            if key not in scopes:
                scopes.append(key)
        for key in scopes:
            ctl.write(key, "insert")
    elif name == "update":
        vid = kw.get("vector_id", args[0] if args else None)
        payload = kw.get("payload", args[2] if len(args) > 2 else None)
        ctl.write(memory_key(vid), _data(payload))
    return result


def _gated_method(store: Any, name: str) -> Callable[..., Any]:
    kind = GateKind.STATE_READ if name in READS else GateKind.STATE_WRITE
    real_get = functools.partial(type(store).get, store)

    def method(*args: Any, **kwargs: Any) -> Any:
        depth = getattr(_depth, "n", 0)
        if depth or current() is None:  # a store calling itself (FAISS update = delete+insert)
            return getattr(type(store), name)(store, *args, **kwargs)
        gate_sync(kind, _op_key(name, store, args, kwargs), op=name)
        _depth.n = depth + 1
        try:
            return _record(name, store, real_get, args, kwargs)
        finally:
            _depth.n = depth

    setattr(method, _GATED, (kind, name, store))
    method.__name__ = name
    return method


def gate_store(store: Any) -> Any:
    """Gate and record a mem0 vector store's reads and writes (in place). Stores mem0
    creates during a run are gated automatically; use this for one built outside."""
    if getattr(store, "_tanglefuzz_store", False):
        return store
    for name in (*READS, *WRITES):
        if callable(getattr(type(store), name, None)):
            setattr(store, name, _gated_method(store, name))
    store._tanglefuzz_store = True
    return store


# ---------------------------------------------------------------------------
# asyncio mode: AsyncMemory's to_thread calls


class _GatedAsyncio:
    """Stands in for ``asyncio`` in ``mem0.memory.main`` during a run: ``to_thread`` of a
    store or LLM call parks at a typed gate, then runs the call on the loop thread (as the
    controlled loop runs every executor call)."""

    def __init__(self, real_to_thread: Callable[..., Any]) -> None:
        self._real_to_thread = real_to_thread

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def to_thread(self, func: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        ctl = current()
        if not isinstance(ctl, Controller):
            return await self._real_to_thread(func, *args, **kwargs)
        tag = getattr(func, _GATED, None)
        owner = getattr(func, "__self__", None)
        if tag is not None:
            kind, name, store = tag
            await gate(kind, _op_key(name, store, args, kwargs), op=name)
        elif isinstance(owner, LLMBase):
            await gate(GateKind.LLM_DELIVER, None, model=type(owner).__name__)
        else:
            return await self._real_to_thread(func, *args, **kwargs)
        return func(*args, **kwargs)


# ---------------------------------------------------------------------------
# Runtime patch


class _SeededUuid:
    """``uuid`` for mem0's modules: ``uuid4`` draws from the run's seeded RNG."""

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng

    def __getattr__(self, name: str) -> Any:
        return getattr(uuid, name)

    def uuid4(self) -> uuid.UUID:
        return uuid.UUID(int=self._rng.getrandbits(128), version=4)


class _VirtualDatetime(_dt.datetime):
    """``datetime`` for mem0's main module: ``now()`` follows the (virtual) ``time.time``."""

    @classmethod
    def now(cls, tz: _dt.tzinfo | None = None) -> _VirtualDatetime:
        return cls.fromtimestamp(time.time(), tz)


def _labelled(real: Callable[..., Any], name: str) -> Callable[..., Any]:
    def label() -> str | None:
        ctl = current()
        if ctl is None or _ctl._txn.get() is not None:
            return None
        counts: dict[str, int] = ctl.meta.setdefault("mem0.calls", {})
        counts[name] = counts.get(name, 0) + 1
        return f"mem0.{name}#{counts[name]}"

    if asyncio.iscoroutinefunction(real):

        @functools.wraps(real)
        async def amethod(self: Any, *args: Any, **kwargs: Any) -> Any:
            txn = label()
            token = _entities_on.set(getattr(self, _ENTITIES_ATTR, True))
            try:
                with transaction(txn) if txn else contextlib.nullcontext():
                    return await real(self, *args, **kwargs)
            finally:
                _entities_on.reset(token)

        return amethod

    @functools.wraps(real)
    def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        txn = label()
        token = _entities_on.set(getattr(self, _ENTITIES_ATTR, True))
        try:
            with transaction(txn) if txn else contextlib.nullcontext():
                return real(self, *args, **kwargs)
        finally:
            _entities_on.reset(token)

    return method


@register_runtime_patch
@contextlib.contextmanager
def _mem0_runtime(rng: random.Random, clock: Clock) -> Iterator[None]:
    saved: list[tuple[Any, str, Any]] = []

    def patch(obj: Any, name: str, value: Any) -> None:
        saved.append((obj, name, obj.__dict__[name] if name in vars(obj) else _MISSING))
        setattr(obj, name, value)

    real_create = VectorStoreFactory.__dict__["create"].__func__

    def create(cls: Any, provider_name: str, config: Any) -> Any:
        store = real_create(cls, provider_name, config)
        return gate_store(store) if current() is not None else store

    patch(VectorStoreFactory, "create", classmethod(create))
    patch(mem0_main, "asyncio", _GatedAsyncio(asyncio.to_thread))
    patch(mem0_main, "uuid", _SeededUuid(rng))
    patch(mem0_main, "datetime", _VirtualDatetime)
    patch(mem0_main, "MEM0_TELEMETRY", False)
    patch(mem0_telemetry, "MEM0_TELEMETRY", False)
    real_nlp = mem0_spacy.get_nlp_full
    # entity extraction (spaCy) only for memories built with make_memory(entities=True)
    patch(mem0_spacy, "get_nlp_full", lambda: real_nlp() if _entities_on.get() else None)
    for cls in (Memory, AsyncMemory):
        for name in _PUBLIC:
            if name in vars(cls):
                patch(cls, name, _labelled(vars(cls)[name], name))
    try:
        yield
    finally:
        for obj, name, old in reversed(saved):
            if old is _MISSING:
                delattr(obj, name)
            else:
                setattr(obj, name, old)


_MISSING = object()


# ---------------------------------------------------------------------------
# Scripted LLM and deterministic embedder

Reply = str | dict[str, Any] | list[str]
Policy = Callable[[list[dict[str, Any]]], Reply]


def facts(*texts: str) -> dict[str, Any]:
    """An extraction reply that adds these facts."""
    return {"memory": [{"id": str(i), "text": t} for i, t in enumerate(texts)]}


def _section(prompt: str, title: str) -> str:
    match = re.search(rf"## {re.escape(title)}\n(.*?)(?:\n\n## |\n\n# Output|\Z)", prompt, re.S)
    return match.group(1).strip() if match else ""


def existing_memories(messages: list[dict[str, Any]]) -> list[str]:
    """The texts of the existing memories shown to the extraction LLM."""
    raw = _section(str(messages[-1].get("content", "")), "Existing Memories")
    try:
        rows = json.loads(raw) if raw else []
    except json.JSONDecodeError:
        return []
    return [str(r.get("text", "")) for r in rows if isinstance(r, dict)]


def new_messages(messages: list[dict[str, Any]]) -> str:
    """The new conversation the extraction LLM is asked about."""
    return _section(str(messages[-1].get("content", "")), "New Messages")


class ScriptedLlm(LLMBase):  # type: ignore[misc]
    """A mem0 LLM that answers from a policy (a function of the messages mem0 sent).
    A ``dict`` reply is sent as JSON; a list of strings means :func:`facts`. Parks at
    ``llm.deliver`` (thread mode here; in asyncio mode at the ``to_thread`` call)."""

    def __init__(self, policy: Policy) -> None:
        super().__init__(None)
        self.policy = policy
        self.calls = 0

    def generate_response(
        self,
        messages: list[dict[str, Any]],
        response_format: Any = None,
        tools: Any = None,
        tool_choice: str = "auto",
        **kwargs: Any,
    ) -> str:
        self.calls += 1
        reply = self.policy(list(messages))
        gate_sync(GateKind.LLM_DELIVER, None, model="scripted")
        if isinstance(reply, list):
            reply = facts(*reply)
        return reply if isinstance(reply, str) else json.dumps(reply)


def extract_new_facts(*canonical: tuple[str, str]) -> Policy:
    """A policy that extracts, for each ``(trigger, fact)`` whose trigger word appears in
    the new messages, ``fact`` (verbatim, so mem0's hash dedup applies)."""

    def policy(messages: list[dict[str, Any]]) -> Reply:
        text = new_messages(messages).lower()
        return facts(*(fact for trigger, fact in canonical if trigger.lower() in text))

    return policy


class HashEmbedder(EmbeddingBase):  # type: ignore[misc]
    """Deterministic bag-of-words embedding: words hashed into ``dims`` buckets."""

    def __init__(self, dims: int = 16) -> None:
        super().__init__(None)
        self.dims = dims

    def embed(self, text: Any, memory_action: Any = None) -> list[float]:
        vector = [0.0] * self.dims
        for word in re.findall(r"\w+", str(text).lower()):
            bucket = int(hashlib.sha256(word.encode()).hexdigest(), 16) % self.dims
            vector[bucket] += 1.0
        norm = sum(v * v for v in vector) ** 0.5 or 1.0
        return [v / norm for v in vector]


# ---------------------------------------------------------------------------
# Building a memory

_TMP = tempfile.TemporaryDirectory(prefix="tanglefuzz-mem0-")


def memory_config(*, collection: str = "tanglefuzz", dims: int = 16) -> Any:
    """A ``MemoryConfig``: FAISS in a fresh temporary directory, SQLite history in
    memory. The LLM and embedder entries are placeholders (see :func:`make_memory`)."""
    return MemoryConfig(
        vector_store={
            "provider": "faiss",
            "config": {
                "collection_name": collection,
                "path": tempfile.mkdtemp(dir=_TMP.name),
                "embedding_model_dims": dims,
            },
        },
        llm={"provider": "openai", "config": {"api_key": "unused"}},
        embedder={"provider": "openai", "config": {"api_key": "unused", "embedding_dims": dims}},
        history_db_path=":memory:",
    )


def make_memory(
    policy: Policy,
    *,
    sync: bool = False,
    dims: int = 16,
    collection: str = "tanglefuzz",
    persist: bool = False,
    entities: bool = False,
) -> Any:
    """An ``AsyncMemory`` (or ``Memory`` with ``sync=True``) that needs no network: a
    :class:`ScriptedLlm` with ``policy``, a :class:`HashEmbedder` and FAISS. With
    ``persist=False`` the FAISS store does not write its files after each change.

    ``entities=True`` keeps mem0's entity store on: memories are linked to the entities
    spaCy's ``en_core_web_sm`` finds in them (mem0 #6243 lives there). With the default
    ``False`` entity extraction is off during schedules, as when spaCy is not
    installed. Outside a schedule mem0 behaves as stock either way."""
    llm, embedder = ScriptedLlm(policy), HashEmbedder(dims)
    real_llm = LlmFactory.__dict__["create"]
    real_embedder = EmbedderFactory.__dict__["create"]
    LlmFactory.create = classmethod(lambda cls, *a, **k: llm)  # type: ignore[assignment]
    EmbedderFactory.create = classmethod(lambda cls, *a, **k: embedder)  # type: ignore[assignment]
    try:
        cls = Memory if sync else AsyncMemory
        memory = cls(memory_config(collection=collection, dims=dims))
    finally:
        LlmFactory.create = real_llm  # type: ignore[method-assign]
        EmbedderFactory.create = real_embedder  # type: ignore[method-assign]
    if not persist:
        memory.vector_store.path = None
    setattr(memory, _ENTITIES_ATTR, entities)
    return memory


# ---------------------------------------------------------------------------
# Race points inside FAISS (thread mode)


class _GatedIndex:
    def __init__(self, native: Any, key: str) -> None:
        self._native = native
        self._key = key

    def __getattr__(self, name: str) -> Any:
        return getattr(self._native, name)

    def add(self, vectors: Any) -> Any:
        result = self._native.add(vectors)
        gate_sync(GateKind.STATE_WRITE, self._key, op="index.add")
        return result

    def search(self, *args: Any, **kwargs: Any) -> Any:
        result = self._native.search(*args, **kwargs)
        gate_sync(GateKind.STATE_READ, self._key, op="index.search")
        return result


def faiss_race_points(store: Any) -> Any:
    """Thread mode: a scheduling point after the native FAISS ``add`` (before ``insert``
    assigns positions to ids) and after the native ``search`` (before ``_parse_output``
    resolves positions), where mem0 #8252 interleaves. Patches the store in place."""
    if not isinstance(store, VectorStoreBase) or not hasattr(store, "index"):
        raise TypeError("faiss_race_points needs a mem0 FAISS store")
    if not isinstance(store.index, _GatedIndex):
        store.index = _GatedIndex(store.index, f"faiss:{store.collection_name}")
    return store
