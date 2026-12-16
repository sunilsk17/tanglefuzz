# Findings log

Everything tanglefuzz has reproduced or found, with the exact version, the program that shows it and how it was checked. This is a working log, not the public trophy page: nothing here has been reported upstream yet (that needs the owner's approval, see `docs/SCOPE.md` section 10). "Schedule-dependent" means the outcome depends on the interleaving; "deterministic" means it fails under every schedule.

All runs use scripted models (no API calls) and virtual time.

## LangGraph 1.3.3, langgraph-prebuilt 1.1.3, langchain-core 1.9.5, langchain 1.7.0

| # | What | Status | Kind | Program | How it shows up |
|---|---|---|---|---|---|
| L1 | ToolNode tool-effect reordering (arXiv 2606.17182 §V-L) | **Reproduced** | schedule-dependent | `tests/adapters/lg_programs.py::toolnode_pipeline` | Five order-dependent calls in one AI message. Default (FIFO) order: no reordering, as in the paper's equal-latency control. POS, PCT and random find `A6-tool-effect-reordering` on the first schedule (e.g. `enable_live_traffic` before `create_database`). The ToolMessage transcript keeps issuance order in every failing run, so the bug is invisible in the transcript. With latencies 5,4,3,2,1 s on virtual time, FIFO reorders in latency order (`toolnode_pipeline_latency`). |
| L2 | #8517 async ToolNode ignores `RunnableConfig.max_concurrency` | **Reproduced, still present** | deterministic | `toolnode_concurrency_cap` | With `max_concurrency=1` and four tool calls, 4 tool bodies run at once. Also confirmed on plain asyncio with the stock `ToolNode` and no tanglefuzz (peak 4; the issue reported 2). |
| L3 | #9556 `Command.update` messages land between parallel tool results | **Reproduced, still present** | deterministic | `toolnode_command_messages` | `protocol-tool-results`: after an AI message with `call_0, call_1`, the next messages are `call_0, HumanMessage`. Providers reject the next request. |
| L4 | #7129 `Command.PARENT` with parallel tool calls | **Reproduced, still present** | deterministic | `toolnode_parent_commands` | Three parallel calls each return `Command(graph=PARENT, update={"results": [name]})`; the parent receives `['a']` even with an `operator.add` reducer. |
| L5 | #9676 HITL + parallel tools + `durability="exit"`: approval asked twice / tool runs twice | **Not reproduced in async mode** | — | scratch program (HITL `per_call`, two gated tools, gated checkpointer) | 900 schedules across `exit`/`async`/`sync` durability and three strategies: clean. The reported root cause is the `PregelLoop.put_writes` race between `BackgroundExecutor` threads (#8115), which async mode runs atomically. Needs thread mode (M4). |
| L6 | #8115, #8039 persistence races | Not attempted yet | — | — | Thread races in sync mode; need thread mode (M4). |
| L7 | Functional API cache: TOCTOU between `not t.writes` and `await cache.aget` in `amatch_cached_writes` (hypothesis) | **Explored, clean** | — | scratch program (nested cached `@task`s, gated cache) | 600 schedules over FIFO, random, POS, PCT: no crash, no wrong result, no duplicate writes. |
| L8 | Store read-modify-write from parallel tools | Detected as designed | schedule-dependent | `store_parallel_counter` | `G-single` lost update named precisely. LangGraph's Store documents no isolation, so this is user-code behaviour, kept as a demonstration and benchmark twin. |
