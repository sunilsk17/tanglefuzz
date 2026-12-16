# Bugs found or reproduced by tanglefuzz

This page lists only bugs that match an **existing upstream issue** and that tanglefuzz
reproduces on a stock release. New findings stay in [FINDINGS.md](FINDINGS.md) until the
owner approves reporting them (SCOPE section 10); nothing on this page was filed by
this project.

Every entry has a program in the repository, runs with scripted models (no API calls),
and replays deterministically from its schedule file.

| framework | issue | what goes wrong | found by | status on the pinned release | program |
|---|---|---|---|---|---|
| LangGraph | [#9676](https://github.com/langchain-ai/langgraph/issues/9676), root cause [#8115](https://github.com/langchain-ai/langgraph/issues/8115) | After a human-in-the-loop interrupt with parallel nodes and `durability="exit"`, resume runs a finished node again. Worker threads rebuild `PregelLoop.checkpoint_pending_writes` without a lock, so one node's pending write is lost. | thread mode + `race_points()`: `G-single` lost update on `checkpoint_pending_writes`, first FIFO schedule | present in 1.3.3 | `tests/adapters/lg_programs.py::hitl_parallel_exit`, stock stress repro `repros/langgraph_9676_stress.py` (34/2000 runs at a 1 µs switch interval) |
| LangGraph | [#8517](https://github.com/langchain-ai/langgraph/issues/8517) | The async `ToolNode` ignores `RunnableConfig.max_concurrency`: with a limit of 1, four tool bodies run at once. | invariant, every schedule | present in langgraph-prebuilt 1.1.3 | `toolnode_concurrency_cap` |
| LangGraph | [#9556](https://github.com/langchain-ai/langgraph/issues/9556) | Messages from a tool's `Command.update` land between the parallel tool results of one AI message, so the provider rejects the next request. | `protocol-tool-results` checker | present in 1.1.3 | `toolnode_command_messages` |
| LangGraph | [#7129](https://github.com/langchain-ai/langgraph/issues/7129) | Three parallel tool calls return `Command(graph=PARENT, ...)`; the parent receives one update, even with an `operator.add` reducer. | invariant | present in 1.3.3 | `toolnode_parent_commands` |
| OpenAI Agents SDK | [#5327](https://github.com/openai/openai-agents-python/issues/5327) | When a parallel tool's input guardrail trips, a tool call that already finished is dropped from the session: a retry repeats its side effect. **Only under some schedules: 0 of 60 FIFO runs show it.** | effect ledger (`lost-effect`), POS/PCT ~half of schedules | fixed in 0.24.0 (reproduced on 0.20.0 to 0.23.1) | `tests/adapters/oa_programs.py::guardrail_drops_finished_call` |

Also reproduced, not an upstream issue: the tool-effect reordering of arXiv 2606.17182
(section V-L) in LangGraph's `ToolNode` (sync and async), and the same pattern in the
OpenAI Agents SDK and Microsoft Agent Framework (FINDINGS L1, L9, O1, M1).

## Awaiting confirmation

| framework | finding | why it is not listed above |
|---|---|---|
| Agent Framework | Stale fan-in on a reused workflow: a message from run 1 reaches the join in run 2 (FINDINGS M3, `repros/maf_stale_fan_in.py`) | It has the shape SCOPE gives for microsoft/agent-framework#9849, but has not yet been matched against the issue text. |
| Agent Framework | Superstep `State` reads see sibling writes, against the `State.set` docstring (FINDINGS M2) | Possible doc/behaviour mismatch; needs triage before filing. |
| OpenAI Agents SDK | Timeout of a non-streamed run drops a finished call from the session (O4); interleaved turns from two runs on one session (O5) | May be intended or unsupported use. |
