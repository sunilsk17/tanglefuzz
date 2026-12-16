"""LangMem programs: ``MemoryStoreManager`` (``create_memory_store_manager``) on a gated
LangGraph ``InMemoryStore``, with a scripted model. Every serial order of the concurrent
calls satisfies each invariant."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from langmem import create_memory_store_manager
from pydantic import BaseModel

import tanglefuzz as tf
from tanglefuzz.adapters import langmem as tlm

NS = ("memories", "alice")


class Profile(BaseModel):
    """A user profile (LangMem "profile" mode: one document, patched in place)."""

    name: str | None = None
    city: str | None = None
    employer: str | None = None


def _user(text: str) -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": text}]}


async def _turn() -> None:
    """The agent's turn reaching its memory step (a scheduling point)."""
    await tf.gate(tf.GateKind.LLM_DELIVER)


def _lock(locked: bool) -> Any:
    lock = asyncio.Lock()
    return (lambda: lock) if locked else contextlib.nullcontext


# ---------------------------------------------------------------------------
# langmem #227 case 1: concurrent updates of one profile lose an update

PROFILE_FACTS = {"Paris": {"city": "Paris"}, "Acme": {"employer": "Acme"}}


def _profile_decide(convo: str, existing: list[tuple[str, str, str]]) -> list[tlm.ToolCall]:
    fields: dict[str, Any] = {}
    for word, change in PROFILE_FACTS.items():
        if word in convo:
            fields.update(change)
    if existing:
        return [tlm.patch(existing[0][0], **fields)]
    return [tlm.insert("Profile", name="Alice", **fields)]


async def _profile(env: tf.Env, *, locked: bool) -> None:
    store = tlm.MemoryStore()
    with tf.transaction("seed"):
        seed = {"kind": "Profile", "content": Profile(name="Alice").model_dump()}
        await store.aput(NS, "profile", seed)
    manager = create_memory_store_manager(
        tlm.scripted_model(_profile_decide),
        schemas=[Profile],
        enable_inserts=False,
        namespace=NS,
        store=store,
    )
    lock = _lock(locked)

    async def learn(text: str) -> None:
        await _turn()
        async with lock():
            await manager.ainvoke(_user(text))

    await asyncio.gather(learn("I live in Paris"), learn("I work at Acme"))
    with tf.transaction("check"):
        docs = await store.asearch(NS)
    profiles = [d.value["content"] for d in docs]
    env.invariant(
        len(profiles) == 1
        and profiles[0].get("city") == "Paris"
        and profiles[0].get("employer") == "Acme",
        f"profiles after two updates: {profiles}",
    )


async def profile_lost_update(env: tf.Env) -> None:
    """langmem #227 (case 1, profile mode): two ``MemoryStoreManager.ainvoke`` calls each
    patch a different field of the same profile. Each searches, patches its own stale
    copy and puts the whole document back, so the later put erases the other field."""
    await _profile(env, locked=False)


async def profile_lost_update_twin(env: tf.Env) -> None:
    """Twin: the application serializes memory updates per namespace."""
    await _profile(env, locked=True)


# ---------------------------------------------------------------------------
# langmem #227 case 2: cold-start contradictory duplicates (collection mode)


def _home_decide(convo: str, existing: list[tuple[str, str, str]]) -> list[tlm.ToolCall]:
    city = "Paris" if "Paris" in convo else "Berlin"
    fact = f"Alice lives in {city}"
    for doc_id, _, body in existing:
        if "lives in" in body:
            return [tlm.patch(doc_id, content=fact)]
    return [tlm.insert("Memory", content=fact)]


async def _cold_start(env: tf.Env, *, locked: bool) -> None:
    store = tlm.MemoryStore()
    manager = create_memory_store_manager(
        tlm.scripted_model(_home_decide), namespace=NS, store=store
    )
    lock = _lock(locked)

    async def learn(text: str) -> None:
        await _turn()
        async with lock():
            await manager.ainvoke(_user(text))

    await asyncio.gather(learn("I live in Paris"), learn("Actually I moved to Berlin"))
    with tf.transaction("check"):
        docs = await store.asearch(NS)
    homes = sorted(str(d.value["content"]["content"]) for d in docs)
    env.invariant(len(homes) == 1, f"memories about where Alice lives: {homes}")


async def cold_start_duplicates(env: tf.Env) -> None:
    """langmem #227 (case 2, collection mode): with no memory yet, two concurrent calls
    with contradictory facts both find nothing, both insert under fresh uuid4 keys, and a
    search returns both facts. Serially the second call patches the first memory."""
    await _cold_start(env, locked=False)


async def cold_start_duplicates_twin(env: tf.Env) -> None:
    """Twin: the application serializes memory updates per namespace."""
    await _cold_start(env, locked=True)


# ---------------------------------------------------------------------------
# langmem #217, concurrent form: a delete during the model call is undone


def _address_decide(convo: str, existing: list[tuple[str, str, str]]) -> list[tlm.ToolCall]:
    fact = "Alice's home address is 2 Example St"
    if existing:
        return [tlm.patch(existing[0][0], content=fact)]
    return [tlm.insert("Memory", content=fact)]


async def _forget(env: tf.Env, *, locked: bool) -> None:
    store = tlm.MemoryStore()
    old = {"kind": "Memory", "content": {"content": "Alice's home address is 1 Example St"}}
    with tf.transaction("seed"):
        await store.aput(NS, "address", old)
    manager = create_memory_store_manager(
        tlm.scripted_model(_address_decide), namespace=NS, store=store
    )
    lock = _lock(locked)

    async def learn() -> None:
        await _turn()
        async with lock():
            await manager.ainvoke(_user("I moved to 2 Example St"))

    async def forget() -> None:
        await _turn()
        async with lock():
            with tf.transaction("forget"):
                await store.adelete(NS, "address")  # the user asked to forget the address

    await asyncio.gather(learn(), forget())
    with tf.transaction("check"):
        back = await store.aget(NS, "address")
    env.invariant(back is None, f"deleted memory 'address' is back: {back and back.value}")


async def deleted_memory_resurrected(env: tf.Env) -> None:
    """langmem #217 (the concurrent case its suggested fix leaves open): the manager
    searches, calls the model, then puts the patched memory back. A delete that lands
    during the model call is undone by that put."""
    await _forget(env, locked=False)


async def deleted_memory_resurrected_twin(env: tf.Env) -> None:
    """Twin: deletes and manager runs on one namespace hold the same lock."""
    await _forget(env, locked=True)
