# Memory-store adapters: mem0 and LangMem

Adapter: `src/tanglefuzz/adapters/mem0.py`. Corpus: `tests/adapters/mem0_programs.py`,
tests: `tests/adapters/test_mem0.py`. Benchmark entries: the "Memory stores" section of
`bench/registry.py` (framework `mem0`). Stock repro: `repros/mem0_races.py`.

Versions: mem0ai 2.2.1 (the current PyPI release), faiss-cpu 1.16.1, Python 3.13.
Upstream issue states are as of 2026-12-16.

## Install and run

mem0ai 2.2.1 needs `openai>=1.90` and `protobuf<7`, which fit the `frameworks` pins, so
it is in the `frameworks` dependency group (default `uv sync`). The `memory` extra
(`pip install 'tanglefuzz[memory]'`) installs `mem0ai>=2.2` and `faiss-cpu`. It is declared
as conflicting with the `crewai` extra and group only so that uv keeps CrewAI's own
protobuf 7 resolution; mem0 itself has no conflict with CrewAI. The tests skip when mem0 or
faiss is missing.

```bash
uv run pytest tests/adapters/test_mem0.py
PYTHONPATH=. uv run python -m bench.evaluate --only mem --seeds 5 --schedules 50
uv run python repros/mem0_races.py
```

No network and no API keys: `make_memory(policy)` builds an `AsyncMemory` (or `Memory`
with `sync=True`) with a `ScriptedLlm` (replies from a policy over the prompt mem0 sent;
helpers `facts`, `existing_memories`, `new_messages`, `extract_new_facts`), a
deterministic bag-of-words `HashEmbedder`, FAISS in a temporary directory, and an
in-memory SQLite history DB. It patches `LlmFactory.create`/`EmbedderFactory.create` while
the memory is built, because mem0's config validator rejects custom provider names.
Telemetry is off (`MEM0_TELEMETRY=False` before mem0 is imported, and during every run).

## What mem0 2.x does on `add()`

mem0 2.x replaced the old ADD/UPDATE/DELETE decision step with an additive pipeline
(`_add_to_vector_store`, "V3 phased batch pipeline"): it searches the scope's existing
memories, asks the LLM to extract new facts (the prompt shows the existing memories for
deduplication), drops facts whose MD5 hash it saw in that search, and inserts the rest.
`add()` never updates or deletes, and the `linked_memory_ids` the prompt asks for are
ignored by the OSS code. The races left in `add()` are therefore check-then-insert races
(duplicates). Lost updates come from `update()`, which reads the whole payload, merges
and writes it back, and from applications that rewrite a memory (search, LLM, update).

## Hook points

- **Vector stores.** During a run `VectorStoreFactory.create` gates every store it builds
  (the memory store and the lazily built entity store); `gate_store(store)` does the same
  for a store built outside a run. Reads: `search`, `keyword_search`, `search_batch`,
  `list`, `get`; writes: `insert`, `update`, `delete`. A memory is the key
  `mem0.<first 8 hex digits of its id>`. Searches and lists also read, and inserts and
  deletes also write, a scope key `mem0.scope:<collection>:user_id=...` (exact match on
  user/agent/run ids), which makes the dedup search a predicate read: #6515 shows as
  G-single on that key. Calls a store makes on itself (FAISS `update` is `delete` plus
  `insert`) are recorded once, as the outer call.
- **Transactions.** Each public `Memory`/`AsyncMemory` call (`add`, `update`, `delete`,
  `delete_all`, `search`, `get`, `get_all`, `history`) is the transaction
  `mem0.<method>#<n>`, unless the program already opened one with `tf.transaction`.
- **asyncio mode** (`AsyncMemory`). `AsyncMemory` sends every store, LLM, embedder and
  history-DB call through `asyncio.to_thread`. During a run `mem0.memory.main.asyncio` is
  a proxy whose `to_thread` turns store calls into `state.read`/`state.write` gates and LLM
  calls into `llm.deliver` gates, then runs the call on the loop thread. Other calls keep
  the controlled loop's `thread.run` gate.
- **Thread mode** (sync `Memory` with threads). The store wrappers and `ScriptedLlm` park
  with `gate_sync`. `faiss_race_points(store)` adds scheduling points after the native
  FAISS `add` (before `insert` assigns positions) and after the native `search` (before
  `_parse_output` resolves positions).
- **Determinism.** mem0 draws memory ids from `uuid.uuid4()`; the run's seeded RNG backs
  both the global `uuid.uuid4` and the `uuid` reference in `mem0.memory.main`, and
  `datetime.now` there follows the virtual clock. Failing schedules replay identically
  (`deterministic=True` in every test).

## Results

| Issue | State upstream | Program | Reproduced on 2.2.1 |
|---|---|---|---|
| [#6515](https://github.com/mem0ai/mem0/issues/6515) hash-dedup TOCTOU in `add()` makes duplicates (open, 2026-07-22) | open | `duplicate_add` (async), `duplicate_add_threads` (sync) | yes: two identical adds store "Likes coffee" twice; G-single on the scope key. Also with plain `asyncio.gather` (repro). |
| [#8254](https://github.com/mem0ai/mem0/issues/8254) concurrent partial updates restore stale text / lose metadata (open, 2026-12-08) | open | `partial_updates` (async), `partial_updates_threads` (sync) | yes: G-single lost update on the memory; the text update is undone or the metadata dropped. |
| [#8252](https://github.com/mem0ai/mem0/issues/8252) FAISS concurrent inserts swap ids (open, 2026-12-08) | open | `faiss_insert_swap` (sync, FAISS race points) | yes: a search for one memory returns the other. Thread mode only. |
| Concurrent `update()` of one memory on FAISS raises `ValueError` (`Vector ... not found` from the FAISS store, or `Memory with id ... not found` from `update()`, depending on where the other update lands) | no matching issue found | `partial_updates_threads`; repro part 2 | yes: FAISS `update` is `delete` then `insert` with no lock; the other update finds the memory missing in between. With stock `AsyncMemory` and `asyncio.gather` this is what usually happens instead of #8254. Not yet reported upstream. |

Generic program `profile_lost_update`: two agents each add a complementary fact about
Alice by rewriting her profile memory (search, scripted LLM merge, `update`). Every serial
order keeps both facts; concurrent runs keep one (G-single plus invariant). This is the
application-level form of the lost update the issue notes describe for `add()` in older
mem0 versions.

Twins (application-level fix: one lock per user id or per memory around the
read-modify-write): `duplicate_add_twin`, `partial_updates_twin`,
`profile_lost_update_twin`, `faiss_insert_swap_twin`. They never fail.

## Limitations

- In asyncio mode every store call runs whole on the loop thread, so races *inside* a
  store (#8252, the FAISS update crash, Qdrant #4892) are only visible in thread mode
  with the sync `Memory` and `faiss_race_points`. Real `AsyncMemory` runs those calls on
  worker threads, so the stock repro shows them with `AsyncMemory` too.
- Scope keys match user/agent/run ids exactly. A search filtered on a subset of the ids
  that a memory carries is not linked to that memory's insert.
- Entity-store races (#6243) need `make_memory(..., entities=True)` and spaCy's
  `en_core_web_sm` (see "Entity store" below); the other programs run with entity
  extraction off.
- Only FAISS is set up in-process. Qdrant local mode, Milvus (#8253, #8199) and the other
  backends are gated by the same wrappers but have no helper or programs.
- Payload values are recorded as the memory text only; metadata changes are checked by
  invariants, not by the history checkers.
- A memory built before a run is not gated unless passed to `gate_store`, and only the
  public methods listed above open transactions.

## Entity store (mem0 #6243)

[#6243](https://github.com/mem0ai/mem0/issues/6243) (open, 2026-07-11): `_upsert_entity`
and `_remove_memory_from_entity_store` (sync and async) read an entity row, change its
`linked_memory_ids` and write it back with no lock. mem0 extracts entities with spaCy.
spaCy 3.8.21 installs from PyPI, and `en_core_web_sm` 3.8.0 installs from spaCy's GitHub
release wheel. Both are pinned in the
`frameworks` group; the model is a direct URL, so it is not in the published `memory`
extra (PyPI rejects URL dependencies).

Installing spaCy changes what every mem0 program does, because entity linking then runs
on each add, update, delete and search (`profile_lost_update`, for example, would show
G1c through entity rows instead of G-single). So `make_memory` takes `entities=False` by
default: during a schedule, `mem0.utils.spacy_models.get_nlp_full` returns `None` for
the public calls of such a memory, as it does when spaCy is missing. Outside a schedule
mem0 is stock. The entity programs pass `entities=True`.

| Program | What | Reproduced on 2.2.1 |
|---|---|---|
| `entity_upsert_race`, twin `entity_upsert_race_twin` | two concurrent `add` calls whose memories both name Alice ("Alice likes coffee", "Alice works at Acme") | yes: `[('Alice', 1), ('Alice', 1)]`, two Alice entities instead of one linked to both memories; G-single on the entity scope key (G0 in some schedules) |
| `entity_remove_race`, twin `entity_remove_race_twin` | two concurrent `delete` calls of those memories | yes: `[('Alice', 1)]`, Alice stays linked to a deleted memory; G-single on the entity row |

Twins serialize `add`/`delete` per user id. Stock repro: `repros/mem0_entity_races.py`
(plain `asyncio.gather`; the store calls are made atomic and each read is followed by a
20 ms pause, since FAISS has no lock: unwrapped, two concurrent deletes also crashed
inside FAISS with `'key >= 0 && key < ntotal' failed`, the same unlocked-FAISS problem as
the update crash above). Note that spaCy's tagging decides what is an entity: in
"Alice lives in Paris" `en_core_web_sm` finds only Paris, so the facts were chosen so
that Alice is found in both.

## LangMem on LangGraph's `InMemoryStore`

Adapter: `src/tanglefuzz/adapters/langmem.py`. Corpus: `tests/adapters/langmem_programs.py`,
tests: `tests/adapters/test_langmem.py`, benchmark entries: framework `langmem` in the
"Memory stores" section of `bench/registry.py`. Stock repro: `repros/langmem_races.py`.

Versions: langmem 0.0.30, trustcall 0.0.39, langgraph 1.3.3, langchain-core 1.9.5. Install
with `pip install 'tanglefuzz[langmem]'` (`langmem`, `orjson`, `langgraph`,
`langchain-core`). langmem imports `orjson` without declaring it, so the extra pins it.
LangMem has no conflict with CrewAI.

What `MemoryStoreManager.ainvoke` does: search the namespace, give the documents to the
model through trustcall (insert tools, `PatchDoc` for JSON patches, `RemoveDoc`), apply
the patches to its copies, then `aput` the whole documents (and `adelete` removals).

Hook points:

- `tlm.MemoryStore(inner=InMemoryStore())`: a subclass of the LangGraph adapter's
  `GatedStore` that also gates and records searches. `search`/`get` park at
  `state.read`, `put`/`delete` at `state.write`. A document is
  `store:<namespace>/<key>`; a search also reads, and a put that creates a key or a
  delete also writes, `store:<namespace>/*` (a predicate read, as in the mem0 adapter).
- Each `MemoryStoreManager.ainvoke` is the transaction `langmem.manager#<n>` during a run.
- The model is the LangGraph adapter's `ScriptedChatModel` (parks at `llm.deliver`);
  `tlm.scripted_model(decide)` calls `decide(conversation, existing documents)`, where the
  documents are parsed from trustcall's `<instance id=... schema_type=...>` prompt, and
  `tlm.insert`/`tlm.patch`/`tlm.remove` build the tool calls.
- trustcall and LangMem ids come from `uuid.uuid4`, seeded per schedule; failures replay
  (`deterministic=True`).

| Issue | Program | Reproduced on 0.0.30 |
|---|---|---|
| [langmem#227](https://github.com/langchain-ai/langmem/issues/227) case 1 (open, 2026-12-01): concurrent `ainvoke` lose orthogonal updates | `profile_lost_update` (profile mode, `enable_inserts=False`): one call patches `city`, the other `employer` | yes: `[{'name': 'Alice', 'city': 'Paris', 'employer': None}]`; G-single on `store:memories/alice/profile` |
| langmem#227 case 2: cold-start contradictory duplicates | `cold_start_duplicates` (collection mode): "lives in Paris" / "moved to Berlin" with no memory yet | yes: `['Alice lives in Berlin', 'Alice lives in Paris']`; G-single on the namespace key. Serially the second call patches the first memory. |
| [langmem#217](https://github.com/langchain-ai/langmem/issues/217) (open, 2026-11-15; fix PR #219 open), concurrent form that the issue says its fix leaves open | `deleted_memory_resurrected`: the manager patches a memory while the user deletes it | yes: the deleted key is back with the patched text; G-single on the namespace key |

Twins hold one lock per namespace around manager runs (and the delete). Each task first
passes one `llm.deliver` gate (the agent reaching its memory step), so twins see both
orders. The stock repro shows all three with plain `asyncio.gather` and a scripted model
that sleeps 10 ms.

Limitations:

- Only the async `ainvoke` path is gated. The sync `invoke` runs searches on an executor
  and is recorded but not gated.
- `ReflectionExecutor` and the `manage_memory` tool are not covered by programs.
- Only `InMemoryStore` is set up: no Postgres store, no vector index.
- The scripted model makes one extraction step (`max_steps=1`).

## Benchmark

From the full benchmark run (`bench/results/all.md`, 20 explorations x 50 schedules per
cell; found rate / mean schedules to first find / per-schedule hit rate):

| entry | fifo | random | pct-d2 | pct-d3 | pos | twin FP |
|---|---|---|---|---|---|---|
| mem0-duplicate-add | 100% / 1.0 / 100% | 100% / 1.2 / 73% | 100% / 5.2 / 22% | 100% / 3.5 / 28% | 100% / 3.5 / 33% | 0% |
| mem0-duplicate-add-threads | 100% / 1.0 / 100% | 100% / 1.4 / 64% | 100% / 5.0 / 17% | 100% / 3.7 / 28% | 100% / 3.0 / 33% | no twin |
| mem0-partial-updates | 100% / 1.0 / 100% | 100% / 1.4 / 56% | 100% / 2.8 / 23% | 100% / 3.8 / 28% | 100% / 3.4 / 34% | 0% |
| mem0-partial-updates-threads | 100% / 1.0 / 100% | 100% / 1.6 / 64% | 100% / 6.5 / 15% | 100% / 4.2 / 26% | 100% / 3.2 / 44% | no twin |
| mem0-profile-lost-update | 100% / 1.0 / 100% | 100% / 1.3 / 85% | 100% / 3.0 / 25% | 100% / 3.0 / 37% | 100% / 2.5 / 39% | 0% |
| mem0-faiss-insert-swap | 0% / - / 0% | 100% / 4.5 / 18% | 95% / 12.7 / 7% | 100% / 11.0 / 11% | 100% / 5.8 / 17% | 0% |
| mem0-entity-upsert | 100% / 1.0 / 100% | 100% / 1.4 / 72% | 100% / 2.0 / 41% | 100% / 1.8 / 45% | 100% / 2.2 / 45% | 0% |
| mem0-entity-remove | 100% / 1.0 / 100% | 100% / 2.0 / 57% | 100% / 2.0 / 41% | 100% / 2.7 / 40% | 100% / 3.0 / 36% | 0% |
| langmem-profile-lost-update | 100% / 1.0 / 100% | 100% / 1.0 / 99% | 100% / 1.9 / 64% | 100% / 1.6 / 69% | 100% / 1.6 / 67% | 0% |
| langmem-cold-start-duplicates | 100% / 1.0 / 100% | 100% / 1.0 / 98% | 100% / 1.9 / 62% | 100% / 1.4 / 64% | 100% / 2.1 / 64% | 0% |
| langmem-delete-resurrected | 100% / 1.0 / 100% | 100% / 1.8 / 52% | 100% / 6.8 / 22% | 100% / 4.0 / 21% | 100% / 2.9 / 32% | 0% |

Twins: no false positives under any strategy. FIFO (stock order) finds every pipeline
race at once; the FAISS swap needs a reordering inside `insert`.
