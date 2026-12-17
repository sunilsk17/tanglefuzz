# tanglefuzz design

This document describes how tanglefuzz works: what it controls, how it explores
schedules, what it records and what it checks. It is meant for users who want to know
what a report means and for contributors who want to change the code. Feature-level
details and results are in [`docs/features/`](features/); results on real frameworks are
in [FINDINGS.md](FINDINGS.md), [BUGS.md](BUGS.md) and [EVALUATION.md](EVALUATION.md).

## 1. What tanglefuzz is

Multi-agent LLM systems are concurrent programs. Agents read shared state, spend seconds
inside an LLM call, then write back, while sibling agents and parallel tool calls do the
same. The Python agent frameworks run this work concurrently (asyncio tasks, thread
pools, supersteps), and none of them documents an isolation level for user-level shared
state. The resulting bugs (lost updates, stale reads, reordered tool effects, lost or
duplicated tool calls) depend on timing, so ordinary tests and LLM-judged evals rarely
see them, and sometimes the transcript looks correct even when the effects ran out of
order.

tanglefuzz takes control of the order in which agent steps complete, explores that space
with randomized schedulers (PCT, POS), partial-order-reduced and coverage-guided search,
checks every run's history for well-defined anomalies, and turns each failure into a
seeded, one-command replay. It works on stock framework releases through their public
extension points.

The claim is narrow: tanglefuzz controls and systematically explores the interleavings
of agent steps (LLM reply delivery, tool start and commit, shared-state reads and writes,
persistence) in unmodified Python frameworks, and checks each run's history for isolation
and agent-specific anomalies. The anomaly definitions themselves are classical (Adya;
the agent anomalies of arXiv 2606.17182) and are credited as such.

Out of scope: preventing anomalies at runtime (locks, sagas, isolation layers), prompt
injection and model-quality evaluation, data races below the instrumented boundaries
(section 5), and TypeScript frameworks.

## 2. Architecture

### 2.1 Gates and quiescence

Each interesting point in an agent's life is a **gate** (`tf.gate(kind, key)`, or
`tf.gate_sync` in synchronous code): the task that reaches it parks and reports an
`Event` to the controller. The controller waits until the program is **quiescent** (every
controlled task is parked at a gate, blocked or finished), asks the **strategy** which
parked event goes next, and releases exactly that one. Only one controlled task runs at a
time and it yields only at gates, so the sequence of strategy choices fully determines the
run. Outside a run a gate is a no-op, so instrumented code also works normally.

The gate kinds are listed in section 3. An event names its task, its kind, an optional
`key` (the shared object it touches) and free-form detail. Two events *conflict* when they
belong to different tasks, touch the same key and at least one of them writes.

### 2.2 Layers

```
 user program / pytest test    async def program(env: tf.Env) or def program(env)
        |
 framework adapter             scripted model, tool / store / checkpointer / session
        |                      wrappers, runtime patches; public hooks first
 controller                    TangleLoop (asyncio mode) or ThreadController (thread mode),
        |                      quiescence detection, virtual clock, seeded randomness
 strategy                      fifo, random, pct, pos, dfs, dpor, cover
        |
 history                       Jepsen-style ops: reads, writes, tool calls, persistence,
        |                      protocol ops, declared outcomes
 checkers and oracles          Adya DSG, stale reads, A6, effect ledger, protocol oracles,
        |                      outcome serializability, user invariants
 replay, shrink, repro         schedule files, preemption shrinking, single-file repros
```

`tf.explore(program, strategy=..., schedules=...)` drives all of this and returns a
`Report`; `tf.run_schedule` runs one schedule and `tf.replay` re-runs a saved one. The
CLI (`tanglefuzz run | replay | shrink | repro | predict`) and the pytest plugin (the
`tanglefuzz` marker and the `tf_env` fixture) are thin layers over the same calls.

### 2.3 asyncio mode

An `async def` program runs on `TangleLoop`, a `SelectorEventLoop` subclass with
virtual time, deterministic task names and a task factory that tags every task. The
driver (`Controller.drive`) lets the loop run until its ready queue is empty, then:

1. if events are parked, it asks the strategy for one and releases it;
2. otherwise, if a timer is pending, it jumps the virtual clock to the earliest timer;
3. otherwise the run is over. If the main task is not done, that is a `Deadlock`.

`loop.run_in_executor` and `asyncio.to_thread` run the submitted callable on the loop
thread, one at a time, behind a `thread.run` gate, so executor work is scheduled like
any other step. A run that exceeds `max_steps` scheduling decisions, or a task that spins
without ever parking, raises `StepLimitExceeded`.

### 2.4 Thread mode

A plain `def program(env)` runs in thread mode (`ThreadController`). Its threads run one
at a time, CHESS-style: the thread holding the token runs until it reaches a scheduling
point, hands the token back, and the strategy picks who runs next. Scheduling points are
gates and every place a thread would block: a contended lock, `Condition`, `Event` and
`Future` waits, `Thread.join` and `time.sleep` (these park at `sync.block` gates).

For the duration of a run tanglefuzz replaces `threading.Lock`, `RLock` and the internal
lock allocator, so primitives created during the run are controlled. `Thread.start`
registers new threads, and `ThreadPoolExecutor.submit` runs each task on a new
controlled thread (respecting `max_workers` and FIFO start order). Timeouts and sleeps
use virtual time. An event loop started inside a controlled thread (as CrewAI does)
parks in its selector and keeps virtual time, so its `to_thread` workers are controlled
too.

Not controlled: primitives created before the run, C-level blocking calls (for example
`queue.SimpleQueue.get` or socket reads) and threads started by uncontrolled threads. A
controlled thread that blocks in one of those is reported as `BlockedOutsideControl`
after `block_timeout` real seconds, with its stack, instead of hanging the run.

### 2.5 Determinism

While a schedule runs, `random` is seeded, `uuid.uuid4` draws from the seeded RNG, and
`time.time`, `time.time_ns` and `loop.time()` follow the virtual clock. Adapters register
further sources (a framework's own id or time providers) with `register_runtime_patch`.
LLM clients are replaced above HTTP, so no socket is opened.

The determinism check: with `verify=True` (the default) every failing schedule is
replayed and its trace and violation kinds compared with the original. The result says
whether it is deterministic. A replay that no longer matches the recorded choices raises
`ScheduleDiverged` (violation `schedule-diverged`), which signals uncontrolled
nondeterminism, not a bug.

### 2.6 Strategies and search

At each quiescent point the controller passes the enabled events to `Strategy.choose`. A
strategy is reset with a seed before each schedule; the same seed and the same enabled
sets always give the same choices. `tf.make_strategy(name)` builds one by name.

| Strategy | What it does |
|---|---|
| `fifo` | Releases the oldest parked event: the stock asyncio order. The baseline. |
| `random` | Uniform choice among parked events (random walk). |
| `pct` | Probabilistic concurrency testing: random task priorities with `d - 1` change points. The change points are drawn from the longest schedule seen so far, not a fixed bound. |
| `pos` | Partial-order sampling: after each step, re-randomize the priorities only of events that race with the one just executed. The default. |
| `dfs` | Exhaustive depth-first enumeration of interleavings, for small programs. |
| `dpor` | Source-DPOR with sleep sets over step footprints: skips schedules that only reorder independent steps and reports when the space is exhausted. |
| `cover` | Coverage-guided search: keeps schedules that produce a new reads-from pair or a new ordered pair of conflicting events, and mutates them by reversing races. |

A step's footprint is its gate's footprint (reads and writes of its key; gates without a
key touch everything) joined with the reads, writes and tool ops it recorded. Every
`Report` carries coverage (reads-from pairs and races seen). `tf.only_gates(kinds)`
turns every other optional gate kind into a no-op, to measure how gate granularity
affects search. Details: [features/search.md](features/search.md).

**Predict-then-confirm** (`tf.predict`) is a cheaper alternative to exploration: it runs
the program once, builds a happens-before relation over the observed steps, lists
conflicting steps that the relation leaves unordered, and confirms each candidate race by
one targeted replay with the pair reversed
([features/predict.md](features/predict.md)).

**Stress mode** (`tanglefuzz.stress`) is the baseline controlled scheduling is compared
against: a stock event loop (or real threads) where each gate becomes a random real-time
delay. Histories are still recorded and checked, but runs cannot be replayed.

### 2.7 Scripted models

By default no model is called. Each adapter provides a scripted model whose reply is a
deterministic function (a *policy*) of the messages the agent actually sent, so the reply
is recomputed under every interleaving and a different schedule cannot make the scripted
reply inconsistent with the prompt. The scripted model parks at `llm.deliver` before it
returns, which opens the read-generate-write window real agents have. Scripted models are
built on each framework's own model interface (a LangChain chat model, an OpenAI Agents
SDK `Model`, an ADK `BaseLlm`, Agent Framework and mem0 client subclasses).

### 2.8 History

Every controlled step records Jepsen-style operations in a `History`: an `invoke`, then
`ok`, `fail` or `info` (indeterminate, for example a tool cancelled mid-flight), with the
task, the controller's logical time (never wall-clock time), the object key and, for
writes, a unique write id. Because tanglefuzz owns the scheduler and wraps the objects, it
knows the true version order of every key and every read can be traced to the write that
produced it: Adya's dependency graph is built directly, without inference.

Operation families (`Op.f`): `read`, `write` and `write-issue` for shared state; `tool`
for tool calls (start and commit, with the batch and position the model issued them in);
`persist` for what persisted history (a session, a checkpoint, a message list) contains;
`txn` for aborts; `approval`, `budget` and `rpc` for the protocol oracles; and `outcome`
for declared outcomes. Ops may carry `session` and `tenant` tags set by `tf.session(...)`
and `tf.tenant(...)`.

A **transaction** is one agent step. By default each task or thread is one transaction;
`with tf.transaction(name):` names one explicitly, and adapters map framework steps (a
node execution, a tool call, a memory-manager call) onto transactions.

Programs get shared objects from the `Env`: `env.state(name)` returns a recorded
`SharedState`, `env.budget(name, initial)` a recorded `Budget`. `env.invariant(...)` adds
a user invariant and `env.outcome(...)` declares the run's observable outcome.

### 2.9 Checkers and oracles

A checker takes a `History` and returns a list of `Violation`s, each with a `kind` and a
message. The default set (`tf.checkers.DEFAULT_CHECKS`) is serializability, dirty reads,
stale reads, the effect ledger and the safety oracles (approvals, budgets, tenant
isolation, request/response). `ALL_CHECKS` adds the A6 tool-order check (only meaningful
when parallel tool calls are order-dependent) and the session guarantees. Programs and
adapters can add their own checkers with `env.check(...)`; section 4 lists every kind.

The **outcome-serializability oracle** (`outcome_check=True`) asks a different question:
is the run's declared outcome equal to the outcome of *some* serial execution of its units
(top-level tasks, or blocks marked `tf.unit(...)`)? It needs no instrumented state, so it
catches bugs on plain dicts, files or framework internals no adapter wraps
([features/outcome-oracle.md](features/outcome-oracle.md)). The protocol oracles are
described in [features/oracles.md](features/oracles.md).

### 2.10 Replay, shrinking and repros

- A **schedule file** (JSON with the tanglefuzz version, target, strategy and options,
  seed, the list of choices, the violations and the trace) replays a run exactly:
  `tanglefuzz replay run.json`.
- **Shrinking** replays a failing schedule and drops non-FIFO decisions one at a time
  (latest first), keeping a drop whenever the same kinds of violation still occur. The
  result has the fewest *preemptions* (steps that did not release the oldest pending
  event) it could find.
- **Repros**: `tanglefuzz repro <schedule> -o repro.py` writes a single-file script that
  replays the schedule with no LLM calls and no API keys.
- **Reports** show the trace (task, gate kind, key per step) and each named violation.

### 2.11 Adapters

Adapters live in `src/tanglefuzz/adapters/`, import their framework lazily and hook in
through public extension points (middleware, tool wrappers, store, checkpointer and
session wrappers, a scripted model). Where a framework offers no hook, a runtime patch
that is active only while a schedule runs puts the boundary under control. No framework
code is forked.

| Adapter | Main hooks |
|---|---|
| `langgraph` | `ScriptedChatModel`; `tool_gate()` (`ToolNode` `awrap_tool_call`) and `tool_gate_sync()`; `GatedStore`; `gate_checkpointer()`; `race_points()` inside `PregelLoop` for thread mode; `message_protocol()` |
| `openai_agents` | `PolicyModel`; `gate_tool` / `gate_tools` for `FunctionTool`s; `GatedSession`; `Tracked` context proxy; `session_protocol()` |
| `agent_framework` | `ScriptedChatClient`; `tool_middleware()`; workflow message delivery as `route` gates and `State` reads and writes recorded |
| `adk` | `ScriptedLlm`; `tool_callbacks()`; session `State` recorded; `record_persisted()` |
| `crewai` | `Flow.state` proxy recording field reads and writes; thread mode for listeners and `async_execution` tasks |
| `mcp` | Runtime patch on the 2.x JSON-RPC and direct dispatchers: send, deliver and progress `route` gates, tool gates in `ServerRunner`; `cancel_targets` checker |
| `mem0` | Gated vector stores (memory and entity stores), per-call transactions, `ScriptedLlm`, `make_memory()`, `faiss_race_points()` |
| `langmem` | `MemoryStore` (a `GatedStore` that also gates searches), per-call transactions, `scripted_model()` |

[CONTRIBUTING.md](../CONTRIBUTING.md) describes how to add an adapter;
[features/mcp-adapter.md](features/mcp-adapter.md) and
[features/memory-adapter.md](features/memory-adapter.md) document the MCP, mem0 and
LangMem adapters in detail.

## 3. Gate kinds

`tf.GateKind` names the boundary points where a controlled task parks.

| Kind | Value | Where | Why it matters |
|---|---|---|---|
| `LLM_DELIVER` | `llm.deliver` | before a model reply is handed back to the agent | The agent's prompt was built from an earlier snapshot; delaying delivery opens the read-generate-write window. |
| `TOOL_START` | `tool.start` | before a tool body runs | Exposes tool-effect reordering and duplicate execution. |
| `TOOL_COMMIT` | `tool.commit` | after a tool body, before its result is recorded | Exposes lost results and races with cancellation. |
| `STATE_READ` | `state.read` | reads of context objects, graph state, stores, sessions | The reads the checkers reason about. |
| `STATE_WRITE` | `state.write` | writes to the same | The writes the checkers reason about. |
| `PERSIST_WRITE` | `persist.write` | checkpointer `put` / `put_writes`, session appends | Persistence races and recovery order. |
| `ROUTE` | `route` | handoffs, fan-out, message delivery, protocol sends | Which branch or message reaches the next step first. |
| `THREAD` | `thread.run` | executor and `to_thread` work in asyncio mode | Executor work interleaves with the loop's tasks. |
| `BLOCK` | `sync.block` | thread mode: a contended lock, a join, a sleep, a wait | Every point where a thread would block. |
| `CRASH` | `crash` | injected, between persistence steps or during a tool | Fault injection for resume and recovery bugs. |

`state.write`, `persist.write` and `tool.commit` are write kinds for conflict detection.
The first seven kinds are optional: `tf.only_gates(...)` can turn them into no-ops while
still recording the history.

## 4. Anomaly taxonomy

Each anomaly class maps to the violation kinds that report it. The benchmark entries
(`bench/registry.py`) describe their bug in the `anomaly` field in more specific terms
(for example "check-then-insert (duplicate)" or "lost delete (state merge)"); each falls
under one of these classes.

| Class | What goes wrong | Violation kinds | Typical cause |
|---|---|---|---|
| Lost update | Two steps read the same version and both write; one write is lost. Includes check-then-insert duplicates, where a search misses a record another step is about to insert. | `G-single` | Read-modify-write around an LLM call; unlocked shared state or memory stores |
| Read skew | A step sees part of another step's writes. | `G-single`, `invariant` | Multi-key state read across a write |
| Write skew | Two steps each check a condition on state the other writes, then both act. | `G2` | Two agents claim the same resource |
| Write cycle, circular information flow | Writes of two transactions interleave on several keys; or transactions see each other's writes. | `G0`, `G1c` | Uncoordinated multi-key updates |
| Aborted or intermediate read | A step reads a write that was aborted, or a value its writer later overwrote in the same transaction. | `G1a`, `G1b` | Reads of pending buffers or partial state |
| Stale read | A step reads a version older than one committed before it started (real-time order). | `stale-read` | Snapshots taken too early, stale caches |
| Tool-effect reordering (A6) | Tool calls from one model response commit in a different order than the model issued them. | `A6-tool-effect-reordering` | Parallel tool execution with `gather` |
| Duplicate, lost or phantom effect | A tool effect ran twice, ran but is not persisted, or is persisted but never ran. | `duplicate-effect`, `lost-effect`, `phantom-record` | Resume after interrupt, abort or guardrail during parallel calls |
| Message protocol | Persisted messages break provider rules (tool results not adjacent to their calls, calls without outputs). | `protocol-tool-results`, `protocol-orphan-call`, `protocol-orphan-output` | Updates that land between parallel tool results |
| Approval integrity | A decision resolves the wrong call, resolves twice, or a gated call runs without approval or after a rejection. | `approval-mismatch`, `approval-double-resolution`, `approval-missing`, `approval-after-reject` | A shared "current suspended call" slot |
| Budget overdraw | A shared budget goes negative, or a recorded balance does not add up. | `budget-overdraw`, `budget-mismatch` | Check-then-debit by parallel sub-agents |
| Cross-tenant leak | Data written or requested under one tenant is observed under another. | `tenant-leak` | Shared transports, caches or stores |
| Session guarantees | Read-your-writes, monotonic reads, monotonic writes or writes-follow-reads is violated within a session. | `session-read-your-writes`, `session-monotonic-reads`, `session-monotonic-writes`, `session-writes-follow-reads` | Background refreshes, replicated or cached state |
| Request/response | A request gets no response, two responses, a response after its cancel was acknowledged, or a cancel hits the wrong request. | `rpc-missing-response`, `rpc-duplicate-response`, `rpc-unknown-response`, `rpc-response-after-cancel`, `rpc-wrong-cancel`, `cancel-wrong-target` | Cancellation racing completion, id collisions |
| Non-serializable outcome | The declared outcome matches no serial execution of the run's units. | `outcome-not-serializable` (`outcome-unstable` when serial runs are themselves not deterministic) | Any race, including on uninstrumented state |
| Crash and hang | An exception, a deadlock, a livelock or a thread blocked outside control under some schedule. | `crash`, `thread-crash`, `deadlock`, `steplimitexceeded`, `blockedoutsidecontrol` | Shared executor state, unhandled interleavings |
| Ordering and lifecycle | Work happens in an order or at a time the API promises against: a progress report after the response, a callback after the caller saw the failure, a concurrency limit exceeded, a fan-in that mixes two runs or loop iterations. | `invariant` (program-specific) | Unawaited tasks, buffers not reset, orphaned threads |
| User invariant | A program-specific assertion fails ("each ticket claimed at most once"). | `invariant` | Workload-specific |

Bug depth for agents counts ordering constraints between commit events, not preemptions:
a stale read or a tool-effect reordering is usually depth 1, a lost update depth 2.

## 5. Assumptions and limits

- **Instrumented boundaries.** Like other controlled-concurrency testers, tanglefuzz
  assumes that shared state and external effects pass through instrumented boundaries
  (gates, wrapped objects, adapters). Races below them (inside C extensions or
  uninstrumented code) are only visible through user invariants or the outcome oracle.
- **Scheduling granularity.** Code between two gates runs atomically under tanglefuzz.
  A race that needs a switch inside such a region needs an extra gate (for example the
  adapters' `race_points()` helpers) or thread mode.
- **Scripted models.** Bugs that need particular real-model behaviour are found only if
  the policy produces that behaviour. Live-model confirmation is not implemented.
- **Independence model.** `dpor` treats steps as independent based on their gates and
  recorded ops. Unrecorded side effects in a step whose gate has a key can make its
  reduction unsound; [features/search.md](features/search.md) discusses this.

## 6. Glossary

- **Gate**: an instrumented point where a task parks and the controller decides who runs
  next.
- **Quiescence**: every controlled task is parked, blocked or done, so the next choice is
  well defined.
- **Schedule**: the sequence of controller choices; with a seed it fully determines a
  run.
- **Preemption**: a step that did not release the oldest pending event.
- **Depth**: the number of ordering constraints needed to trigger a bug (PCT's measure).
- **DSG**: Adya's direct serialization graph, with ww, wr and rw edges between
  transactions.
- **Twin**: a benchmark program with its bug fixed the way an application would fix it;
  it must never report a violation.
