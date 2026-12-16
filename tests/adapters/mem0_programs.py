"""mem0 programs. ``async def`` programs use ``AsyncMemory`` (asyncio mode); plain ``def``
programs use the sync ``Memory`` with threads (thread mode)."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import Any

import tanglefuzz as tf
from tanglefuzz.adapters import mem0 as tm

COFFEE = tm.extract_new_facts(("coffee", "Likes coffee"))


async def _all(memory: Any, user: str = "u1") -> list[dict[str, Any]]:
    result = await memory.get_all(filters={"user_id": user})
    rows: list[dict[str, Any]] = result["results"]
    return rows


def _texts(rows: list[dict[str, Any]]) -> list[str]:
    return sorted(str(r["memory"]) for r in rows)


# ---------------------------------------------------------------------------
# mem0 #6515: hash dedup checks a stale snapshot


async def duplicate_add(env: tf.Env) -> None:
    """#6515: two concurrent ``add`` calls extract the same fact. Both search before
    either inserts, so both pass the hash dedup and the fact is stored twice."""
    memory = tm.make_memory(COFFEE)
    await asyncio.gather(
        memory.add("I really like coffee", user_id="u1"),
        memory.add("I really like coffee", user_id="u1"),
    )
    texts = _texts(await _all(memory))
    env.invariant(texts == ["Likes coffee"], f"memories after two identical adds: {texts}")


async def duplicate_add_twin(env: tf.Env) -> None:
    """Twin: the application serializes ``add`` per user id."""
    memory = tm.make_memory(COFFEE)
    locks: dict[str, asyncio.Lock] = {}

    async def add(text: str, user: str) -> None:
        async with locks.setdefault(user, asyncio.Lock()):
            await memory.add(text, user_id=user)

    await asyncio.gather(add("I really like coffee", "u1"), add("I really like coffee", "u1"))
    texts = _texts(await _all(memory))
    env.invariant(texts == ["Likes coffee"], f"memories after two identical adds: {texts}")


def duplicate_add_threads(env: tf.Env) -> None:
    """#6515 with the sync ``Memory`` and two threads (thread mode)."""
    memory = tm.make_memory(COFFEE, sync=True)
    threads = [
        threading.Thread(
            target=memory.add, args=("I really like coffee",), kwargs={"user_id": "u1"}
        )
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    texts = _texts(memory.get_all(filters={"user_id": "u1"})["results"])
    env.invariant(texts == ["Likes coffee"], f"memories after two identical adds: {texts}")


# ---------------------------------------------------------------------------
# mem0 #8254: concurrent partial updates


async def _seeded(memory: Any) -> str:
    """Store one memory ("original") before the concurrent part; returns its id."""
    rows = (await memory.add("original", user_id="u1", infer=False))["results"]
    memory_id: str = rows[0]["id"]
    return memory_id


async def partial_updates(env: tf.Env) -> None:
    """#8254: ``update(id, text=...)`` and ``update(id, metadata=...)`` at once. Each reads
    the whole payload, merges its own change and writes the whole payload back, so the
    later write restores the old text or drops the new metadata."""
    memory = tm.make_memory(COFFEE)
    memory_id = await _seeded(memory)
    await asyncio.gather(
        memory.update(memory_id, text="changed"),
        memory.update(memory_id, metadata={"tag": "kept"}),
    )
    got = await memory.get(memory_id)
    text, tag = got["memory"], (got.get("metadata") or {}).get("tag")
    env.invariant(text == "changed" and tag == "kept", f"text={text!r} tag={tag!r}")


async def partial_updates_twin(env: tf.Env) -> None:
    """Twin: updates of one memory go through one lock."""
    memory = tm.make_memory(COFFEE)
    memory_id = await _seeded(memory)
    lock = asyncio.Lock()

    async def update(**change: Any) -> None:
        async with lock:
            await memory.update(memory_id, **change)

    await asyncio.gather(update(text="changed"), update(metadata={"tag": "kept"}))
    got = await memory.get(memory_id)
    text, tag = got["memory"], (got.get("metadata") or {}).get("tag")
    env.invariant(text == "changed" and tag == "kept", f"text={text!r} tag={tag!r}")


# ---------------------------------------------------------------------------
# Generic: two agents merge complementary facts into one profile memory


async def _remember(memory: Any, fact: str) -> None:
    """Search the profile, let the agent's LLM merge the fact, write the profile back."""
    hits = (await memory.search("Alice profile", filters={"user_id": "u1"}, top_k=1))["results"]
    merged = f"{hits[0]['memory']}; {fact}"  # the scripted merge
    await tf.gate(tf.GateKind.LLM_DELIVER)
    await memory.update(hits[0]["id"], text=merged)


def _facts_kept(text: str) -> bool:
    return "lives in Paris" in text and "works at Acme" in text


async def profile_lost_update(env: tf.Env) -> None:
    """Two agents each add a complementary fact about Alice by rewriting her profile
    memory (search, LLM merge, update). Every serial order keeps both facts."""
    memory = tm.make_memory(COFFEE)
    await memory.add("Alice profile: friend", user_id="u1", infer=False)

    async def agent(name: str, fact: str) -> None:
        with tf.transaction(name):
            await _remember(memory, fact)

    await asyncio.gather(agent("a", "lives in Paris"), agent("b", "works at Acme"))
    texts = _texts(await _all(memory))
    env.invariant(len(texts) == 1 and _facts_kept(texts[0]), f"profile is {texts}")


async def profile_lost_update_twin(env: tf.Env) -> None:
    """Twin: the read-merge-write of one user's memories holds a per-user lock."""
    memory = tm.make_memory(COFFEE)
    await memory.add("Alice profile: friend", user_id="u1", infer=False)
    lock = asyncio.Lock()

    async def agent(name: str, fact: str) -> None:
        async with lock:
            with tf.transaction(name):
                await _remember(memory, fact)

    await asyncio.gather(agent("a", "lives in Paris"), agent("b", "works at Acme"))
    texts = _texts(await _all(memory))
    env.invariant(len(texts) == 1 and _facts_kept(texts[0]), f"profile is {texts}")


# ---------------------------------------------------------------------------
# mem0 #8252: FAISS insert assigns positions without a lock (thread mode)


def _faiss_adds(env: tf.Env, *, lock: threading.Lock | None) -> None:
    memory = tm.make_memory(COFFEE, sync=True)
    tm.faiss_race_points(memory.vector_store)
    texts = ["apples are red", "the sky is blue"]

    def add(text: str) -> None:
        with lock if lock is not None else contextlib.nullcontext():
            memory.add(text, user_id="u1", infer=False)

    threads = [threading.Thread(target=add, args=(t,)) for t in texts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for text in texts:
        hits = memory.search(text, filters={"user_id": "u1"}, top_k=1)["results"]
        found = hits[0]["memory"] if hits else None
        env.invariant(found == text, f"search for {text!r} returned {found!r}")


def faiss_insert_swap(env: tf.Env) -> None:
    """#8252: two threads add a memory each. FAISS ``insert`` adds the vector, then takes
    the position from ``len(index_to_id)``; a second insert in between swaps the ids, and
    a search for one memory returns the other."""
    _faiss_adds(env, lock=None)


def faiss_insert_swap_twin(env: tf.Env) -> None:
    """Twin: the application serializes ``add`` with a lock."""
    _faiss_adds(env, lock=threading.Lock())


def partial_updates_threads(env: tf.Env) -> None:
    """#8254 with the sync ``Memory`` and two threads, with scheduling points inside FAISS.
    Besides the stale merge, FAISS ``update`` is ``delete`` then ``insert`` without a lock:
    the other update can find the memory missing in between and raise."""
    memory = tm.make_memory(COFFEE, sync=True)
    tm.faiss_race_points(memory.vector_store)
    memory_id = memory.add("original", user_id="u1", infer=False)["results"][0]["id"]
    threads = [
        threading.Thread(target=memory.update, args=(memory_id,), kwargs={"text": "changed"}),
        threading.Thread(
            target=memory.update, args=(memory_id,), kwargs={"metadata": {"tag": "kept"}}
        ),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    got = memory.get(memory_id) or {}
    text, tag = got.get("memory"), (got.get("metadata") or {}).get("tag")
    env.invariant(text == "changed" and tag == "kept", f"text={text!r} tag={tag!r}")
