"""Stock mem0 2.2.1 with FAISS and spaCy 3.8.21 (``en_core_web_sm`` 3.8.0), no
tanglefuzz: mem0 #6243, the entity store's read-modify-write. No network or API keys: a
scripted LLM and a hash embedder replace the providers; plain ``asyncio.gather`` runs
the calls. FAISS itself has no lock (concurrent deletes can crash inside FAISS), so
each store call is made atomic, and each read is followed by a 20 ms pause (the store's
round trip) to widen the window. Run: ``uv run python repros/mem0_entity_races.py``.
Exits 1 if a race shows (both do on 2.2.1).

1. Upsert: two concurrent ``AsyncMemory.add`` calls store "Alice likes coffee" and
   "Alice works at Acme". Both look the entity "Alice" up before either writes it, so
   Alice is stored twice with one link each (serially: once, linked to both memories).
2. Remove: two concurrent ``delete`` calls of those memories. Each lists the entity,
   strips its own id and writes the rest back; one removal is lost and "Alice" stays
   linked to a deleted memory (serially: the entity is deleted).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from typing import Any

os.environ.setdefault("MEM0_TELEMETRY", "False")

from mem0 import AsyncMemory
from mem0.configs.base import MemoryConfig
from mem0.embeddings.base import EmbeddingBase
from mem0.llms.base import LLMBase

FACTS = {"coffee": "Alice likes coffee", "Acme": "Alice works at Acme"}


class FactLlm(LLMBase):  # type: ignore[misc]
    def generate_response(self, messages: list[dict[str, Any]], **kwargs: Any) -> str:
        new = str(messages[-1]["content"]).split("## New Messages", 1)[-1]
        found = [fact for word, fact in FACTS.items() if word in new]
        return json.dumps({"memory": [{"id": str(i), "text": t} for i, t in enumerate(found)]})


class HashEmbedder(EmbeddingBase):  # type: ignore[misc]
    def embed(self, text: Any, memory_action: Any = None) -> list[float]:
        vector = [0.0] * 16
        for word in re.findall(r"\w+", str(text).lower()):
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 16] += 1.0
        norm = sum(v * v for v in vector) ** 0.5 or 1.0
        return [v / norm for v in vector]


def build() -> Any:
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
    memory = AsyncMemory(config)
    memory.llm, memory.embedding_model = FactLlm(), HashEmbedder()
    lock = threading.RLock()  # FAISS update calls its own delete and insert
    for store in (memory.vector_store, memory.entity_store):
        for name in ("get", "insert", "update", "delete", "search", "search_batch", "list"):
            method = getattr(store, name)

            def atomic(*args: Any, _method: Any = method, _name: str = name, **kw: Any) -> Any:
                with lock:
                    result = _method(*args, **kw)
                if _name in ("get", "search", "search_batch", "list"):
                    time.sleep(0.02)  # the round trip back to the caller
                return result

            setattr(store, name, atomic)
    return memory


def entities(memory: Any) -> list[tuple[str, int]]:
    listed = memory.entity_store.list(filters={"user_id": "u1"}, top_k=100)
    rows = listed[0] if listed and isinstance(listed[0], list) else listed
    return sorted((r.payload["data"], len(r.payload["linked_memory_ids"])) for r in rows)


async def main() -> int:
    says = ["Alice says: I like coffee", "Alice says: I work at Acme"]

    memory = build()
    await asyncio.gather(*(memory.add(text, user_id="u1") for text in says))
    added = entities(memory)
    bad_add = [e for e in added if e[0] == "Alice"] != [("Alice", 2)]
    print(f"#6243 concurrent add: entities {added}{'  <- BUG' if bad_add else ''}")

    memory = build()
    for text in says:
        await memory.add(text, user_id="u1")
    ids = [r["id"] for r in (await memory.get_all(filters={"user_id": "u1"}))["results"]]
    await asyncio.gather(*(memory.delete(i) for i in ids))
    left = entities(memory)
    print(f"#6243 concurrent delete: entities left {left}{'  <- BUG' if left else ''}")
    return 1 if bad_add or left else 0


if __name__ == "__main__":
    logging.disable(logging.WARNING)
    sys.exit(asyncio.run(main()))
