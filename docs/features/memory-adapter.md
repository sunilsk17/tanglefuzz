# Memory-store adapter: mem0

Adapter: `src/tanglefuzz/adapters/mem0.py`. Corpus: `tests/adapters/mem0_programs.py`,
tests: `tests/adapters/test_mem0.py`. Benchmark entries: the "Memory stores" section of
`bench/registry.py` (framework `mem0`). Stock repro: `repros/mem0_races.py`.

Versions: mem0ai 2.2.1 (the current PyPI release), faiss-cpu 1.16.1, Python 3.13.
Upstream facts were checked with the GitHub search API on 2026-12-16.

## Install and run

mem0ai 2.2.1 needs `openai>=1.90` and `protobuf<7`, which fit the `frameworks` pins, so
it is in the `frameworks` dependency group (default `uv sync`) and the existing CI `test`
job runs its tests; no separate job is needed. The `memory` extra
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
| Concurrent `update()` of one memory on FAISS raises `ValueError` (`Vector ... not found` from the FAISS store, or `Memory with id ... not found` from `update()`, depending on where the other update lands) | no matching issue found (searched "FAISS update not found concurrent", "faiss thread safe", ...) | `partial_updates_threads`; repro part 2 | yes: FAISS `update` is `delete` then `insert` with no lock; the other update finds the memory missing in between. With stock `AsyncMemory` and `asyncio.gather` this is what usually happens instead of #8254. Not reported (posting is the owner's call). |

Generic program `profile_lost_update`: two agents each add a complementary fact about
Alice by rewriting her profile memory (search, scripted LLM merge, `update`). Every serial
order keeps both facts; concurrent runs keep one (G-single plus invariant). This is the
application-level form of the lost update the issue notes describe for `add()` in older
mem0 versions.

Twins (application-level fix: one lock per user id or per memory around the
read-modify-write): `duplicate_add_twin`, `partial_updates_twin`,
`profile_lost_update_twin`, `faiss_insert_swap_twin`. They never fail.

Benchmark (`--only mem --seeds 5 --schedules 50`; found rate / mean schedules to first
find / per-schedule hit rate):

| entry | fifo | random | pct-d2 | pct-d3 | pos | twin FP |
|---|---|---|---|---|---|---|
| mem0-duplicate-add | 100% / 1.0 / 100% | 100% / 1.4 / 72% | 100% / 3.4 / 18% | 100% / 1.6 / 30% | 100% / 4.2 / 39% | 0% |
| mem0-duplicate-add-threads | 100% / 1.0 / 100% | 100% / 1.6 / 61% | 100% / 4.6 / 15% | 100% / 3.0 / 26% | 100% / 2.4 / 39% | no twin |
| mem0-partial-updates | 100% / 1.0 / 100% | 100% / 2.0 / 57% | 100% / 2.4 / 22% | 100% / 3.8 / 26% | 100% / 3.2 / 38% | 0% |
| mem0-partial-updates-threads | 100% / 1.0 / 100% | 100% / 2.4 / 64% | 100% / 5.8 / 16% | 100% / 5.4 / 26% | 100% / 4.4 / 47% | no twin |
| mem0-profile-lost-update | 100% / 1.0 / 100% | 100% / 1.4 / 85% | 100% / 4.2 / 23% | 100% / 4.4 / 34% | 100% / 2.0 / 36% | 0% |
| mem0-faiss-insert-swap | 0% / - / 0% | 100% / 2.6 / 14% | 100% / 5.2 / 6% | 100% / 9.2 / 9% | 100% / 3.0 / 18% | 0% |

Twin false positives: 0 of 1000 schedules for every strategy. FIFO (stock order) finds
every pipeline race at once; the FAISS swap needs a reordering inside `insert`.

## Limitations

- In asyncio mode every store call runs whole on the loop thread, so races *inside* a
  store (#8252, the FAISS update crash, Qdrant #4892) are only visible in thread mode
  with the sync `Memory` and `faiss_race_points`. Real `AsyncMemory` runs those calls on
  worker threads, so the stock repro shows them with `AsyncMemory` too.
- Scope keys match user/agent/run ids exactly. A search filtered on a subset of the ids
  that a memory carries is not linked to that memory's insert.
- Entity-store races (#6243) are not exercised: without spaCy mem0 extracts no entities,
  so the entity store stays empty. Installing spaCy needs a model download.
- Only FAISS is set up in-process. Qdrant local mode, Milvus (#8253, #8199) and the other
  backends are gated by the same wrappers but have no helper or programs.
- Payload values are recorded as the memory text only; metadata changes are checked by
  invariants, not by the history checkers.
- A memory built before a run is not gated unless passed to `gate_store`, and only the
  public methods listed above open transactions.
- Second store (LangMem / LangGraph `InMemoryStore`, LlamaIndex #23806): not done. The
  LangGraph store is already wrappable with `GatedStore` in the LangGraph adapter; LangMem
  and LlamaIndex are not in the pinned groups.
