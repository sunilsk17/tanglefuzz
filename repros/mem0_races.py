"""Stock mem0 2.2.1 with FAISS, no tanglefuzz: three races. No network or API keys: a
scripted LLM and a hash embedder replace the providers. Run:
``uv run python repros/mem0_races.py``.

1. #6515: two concurrent ``AsyncMemory.add`` calls extract the same fact. Both search
   before either inserts, so both pass the hash dedup and the fact is stored twice.
   Plain ``asyncio.gather`` is enough.
2. #8254: ``update(id, text=...)`` and ``update(id, metadata=...)`` at once with plain
   ``asyncio.gather``. Each update reads the whole payload and writes it back; the
   metadata update usually finishes first and the text update then writes the old
   metadata back, so the result is ``text='changed' tag=None``. On stock FAISS the run
   sometimes raises ``ValueError: Vector ... not found`` (or ``Memory with id ... not
   found``) instead: ``AsyncMemory`` runs store calls on worker threads and FAISS
   ``update`` is ``delete`` then ``insert`` with no lock (not reported upstream as far as
   we found). The second run makes the store's calls atomic (one lock, as in the #8254
   report) and counts for the result; the metadata is lost in most runs, not all.
3. #8252: two threads add a memory each to a sync ``Memory``. FAISS ``insert`` adds the
   vector, then takes positions from ``len(index_to_id)``. Events hold the first insert
   between the two steps while the second runs; the ids end up swapped and a search for
   one memory returns the other.

Prints ``reproduced`` and exits 0 when all three show; otherwise prints how many did and
exits 1 (the opposite convention to the other repros).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import threading
from typing import Any

os.environ.setdefault("MEM0_TELEMETRY", "False")

from mem0 import AsyncMemory, Memory
from mem0.configs.base import MemoryConfig
from mem0.embeddings.base import EmbeddingBase
from mem0.llms.base import LLMBase


class CoffeeLlm(LLMBase):  # type: ignore[misc]
    def generate_response(self, messages: list[dict[str, Any]], **kwargs: Any) -> str:
        return json.dumps({"memory": [{"id": "0", "text": "Likes coffee"}]})


class HashEmbedder(EmbeddingBase):  # type: ignore[misc]
    def embed(self, text: Any, memory_action: Any = None) -> list[float]:
        vector = [0.0] * 16
        for word in re.findall(r"\w+", str(text).lower()):
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 16] += 1.0
        norm = sum(v * v for v in vector) ** 0.5 or 1.0
        return [v / norm for v in vector]


def build(cls: Any) -> Any:
    config = MemoryConfig(
        vector_store={
            "provider": "faiss",
            "config": {
                "collection_name": "repro",
                "path": tempfile.mkdtemp(),
                "embedding_model_dims": 16,
            },
        },
        llm={"provider": "openai", "config": {"api_key": "unused"}},
        embedder={"provider": "openai", "config": {"api_key": "unused", "embedding_dims": 16}},
        history_db_path=":memory:",
    )
    memory = cls(config)
    memory.llm, memory.embedding_model = CoffeeLlm(), HashEmbedder()
    return memory


async def duplicate_add() -> list[str]:
    memory = build(AsyncMemory)
    await asyncio.gather(
        memory.add("I really like coffee", user_id="u1"),
        memory.add("I really like coffee", user_id="u1"),
    )
    rows = (await memory.get_all(filters={"user_id": "u1"}))["results"]
    return [r["memory"] for r in rows]


def make_atomic(store: Any) -> None:
    lock = threading.RLock()  # FAISS update calls its own delete and insert
    for name in ("get", "insert", "update", "delete", "search", "list"):
        method = getattr(store, name)

        def locked(*args: Any, _method: Any = method, **kwargs: Any) -> Any:
            with lock:
                return _method(*args, **kwargs)

        setattr(store, name, locked)


async def partial_updates(*, atomic: bool) -> tuple[str, Any]:
    memory = build(AsyncMemory)
    if atomic:
        make_atomic(memory.vector_store)
    memory_id = (await memory.add("original", user_id="u1", infer=False))["results"][0]["id"]
    await asyncio.gather(
        memory.update(memory_id, text="changed"),
        memory.update(memory_id, metadata={"tag": "kept"}),
    )
    got = await memory.get(memory_id)
    return got["memory"], (got.get("metadata") or {}).get("tag")


def faiss_swap() -> dict[str, str]:
    memory = build(Memory)
    store = memory.vector_store
    native = store.index
    first_added, second_done = threading.Event(), threading.Event()

    class HeldIndex:  # holds the first insert between index.add and the id assignment
        def __getattr__(self, name: str) -> Any:
            return getattr(native, name)

        def add(self, vectors: Any) -> None:
            native.add(vectors)
            if not first_added.is_set():
                first_added.set()
                second_done.wait(5)

    store.index = HeldIndex()

    def second() -> None:
        first_added.wait(5)
        memory.add("the sky is blue", user_id="u1", infer=False)
        second_done.set()

    threads = [
        threading.Thread(target=memory.add, args=("apples are red",), kwargs={"user_id": "u1"}),
        threading.Thread(target=second),
    ]
    threads[0]._kwargs["infer"] = False  # type: ignore[attr-defined]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    store.index = native
    found = {}
    for text in ("apples are red", "the sky is blue"):
        hits = memory.search(text, filters={"user_id": "u1"}, top_k=1)["results"]
        found[text] = hits[0]["memory"]
    return found


def main() -> int:
    bad = 0
    texts = asyncio.run(duplicate_add())
    print(f"#6515 memories after two identical adds: {texts}")
    bad += texts != ["Likes coffee"]
    try:
        text, tag = asyncio.run(partial_updates(atomic=False))
        print(f"#8254 stock FAISS: text={text!r} tag={tag!r}")
    except ValueError as exc:
        print(f"#8254 stock FAISS: concurrent updates raised {exc}")
    text, tag = asyncio.run(partial_updates(atomic=True))
    print(f"#8254 atomic store, after text and metadata updates: text={text!r} tag={tag!r}")
    bad += (text, tag) != ("changed", "kept")
    found = faiss_swap()
    print(f"#8252 search results: {found}")
    bad += any(query != hit for query, hit in found.items())
    print("reproduced" if bad == 3 else f"{bad} of 3 reproduced")
    return 0 if bad == 3 else 1


if __name__ == "__main__":
    raise SystemExit(main())
