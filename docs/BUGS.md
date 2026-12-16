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
| LangGraph | [#8039](https://github.com/langchain-ai/langgraph/issues/8039) | With `durability="sync"`, the next checkpoint can be stored before the previous step's task writes: the loop waits for `put` but not for `put_writes`. **0 of 60 FIFO runs show it.** Only the ordering is reproduced: crash injection at every saver call (`bench/crash_8039.py`, 160 schedules) found no wrong recovery. | thread mode, invariant on the saver's write order | present in 1.3.3 | `tests/adapters/lg_programs.py::sync_durability_write_order` |
| LangGraph | [#8517](https://github.com/langchain-ai/langgraph/issues/8517) | The async `ToolNode` ignores `RunnableConfig.max_concurrency`: with a limit of 1, four tool bodies run at once. | invariant, every schedule | present in langgraph-prebuilt 1.1.3 | `toolnode_concurrency_cap` |
| LangGraph | [#9556](https://github.com/langchain-ai/langgraph/issues/9556) | Messages from a tool's `Command.update` land between the parallel tool results of one AI message, so the provider rejects the next request. | `protocol-tool-results` checker | present in 1.1.3 | `toolnode_command_messages` |
| LangGraph | [#7129](https://github.com/langchain-ai/langgraph/issues/7129) | Three parallel tool calls return `Command(graph=PARENT, ...)`; the parent receives one update, even with an `operator.add` reducer. | invariant | present in 1.3.3 | `toolnode_parent_commands` |
| OpenAI Agents SDK | [#5327](https://github.com/openai/openai-agents-python/issues/5327) | When a parallel tool's input guardrail trips, a tool call that already finished is dropped from the session: a retry repeats its side effect. **Only under some schedules: 0 of 60 FIFO runs show it.** | effect ledger (`lost-effect`), POS/PCT ~half of schedules | fixed in 0.24.0 (reproduced on 0.20.0 to 0.23.1) | `tests/adapters/oa_programs.py::guardrail_drops_finished_call` |
| Agent Framework | [#9849](https://github.com/microsoft/agent-framework/issues/9849) | A fresh `run()` on a reused workflow completes a fan-in with a stale message from the previous run: `FanInEdgeRunner._buffer` is cleared only after a delivery or in `restore_state`. Run 2 delivers `['a:skip-b', 'a:two', 'b:two']` to the join. | invariant, every schedule | present in agent-framework-core 1.20.0, 1.27.0 and 1.28.0 | `tests/adapters/maf_programs.py::stale_fan_in_on_reuse`, stock repro `repros/maf_stale_fan_in.py` |
| Google ADK | [#7661](https://github.com/google/adk-python/issues/7661) | After parallel tool calls, a dict state key that a later call removed comes back in the stored session: the calls' state deltas are deep-merged, which cannot delete a key. | invariant (stored vs last write), every schedule | present in google-adk 2.16.1 | `tests/adapters/adk_programs.py::deleted_key_returns`, stock repro `repros/adk_state_merge.py` |
| Google ADK | [#7958](https://github.com/google/adk-python/issues/7958) | Aborting during parallel tool calls records a call that already finished as aborted and drops its state change, so a retry repeats it. **0 of 30 FIFO runs show it.** | invariant + effect ledger, about half of POS/PCT schedules | present in 2.16.1; issue closed upstream 2026-12-15 | `abort_keeps_finished_call`, stock repro `repros/adk_state_merge.py` |
| Google ADK | [#8011](https://github.com/google/adk-python/issues/8011) | A Workflow `JoinNode` in a loop fires with one branch from the previous iteration when the loop restarts while that branch is still running; the next iteration then never reaches the join. **0 of 40 FIFO runs show it.** | invariant on the join output, about a third of random/POS/PCT schedules | present in google-adk 2.16.1; issue and fix PR #8012 open | `tests/adapters/adk_programs.py::join_mixes_iterations`, stock repro `repros/adk_workflow_join_loop.py` |
| CrewAI | [#7332](https://github.com/crewAIInc/crewAI/issues/7332) | Two `async_execution` tasks on the same agent crash with "Executor is already running"; the agent's executor state is shared between the task threads. | crash, every schedule | present in 1.15.52 and 1.15.52.dev20261215; the issue is closed upstream (2026-12-03) | `tests/adapters/crew_programs.py::async_tasks_same_agent` |
| CrewAI | [#8667](https://github.com/crewAIInc/crewAI/issues/8667) | With sync `kickoff()`, when one `async_execution` task fails, `kickoff()` raises but a sibling async task keeps running: its callback fires after the caller has seen the failure. | invariant (callback after the failure), every FIFO schedule | present in 1.15.52; closed upstream as not planned (2026-12-02), fix PR #8668 not merged | `tests/adapters/crew_programs.py::failed_async_task_leaves_sibling`, stock repro `repros/crewai_failed_async_sibling.py` |

Also reproduced, not an upstream issue: the tool-effect reordering of arXiv 2606.17182
(section V-L) in LangGraph's `ToolNode` (sync and async), and the same pattern in the
OpenAI Agents SDK and Microsoft Agent Framework (FINDINGS L1, L9, O1, M1).

## Awaiting confirmation

| framework | finding | why it is not listed above |
|---|---|---|
| Agent Framework | Superstep `State` reads see sibling writes, against the `State.set` docstring (FINDINGS M2) | Possible doc/behaviour mismatch; needs triage before filing. |
| Google ADK | Scalar variant of #7661: parallel calls' state deltas are applied in call order, so serialized increments can be stored as 1 (FINDINGS A2, `repros/adk_state_merge.py`) | New; confirmed on stock ADK. Needs the owner's approval to report. |
| OpenAI Agents SDK | Timeout of a non-streamed run drops a finished call from the session (O4); interleaved turns from two runs on one session (O5) | May be intended or unsupported use. |
