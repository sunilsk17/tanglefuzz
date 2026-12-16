# Protocol oracles

Five checker families for the agent bug hot spots of 2026. Each is a `Checker`
(`History -> list[Violation]`) in `src/tanglefuzz/checkers.py` with its own violation
kinds. Each one only looks at ops written by its own recording helpers or carrying its
own tags, so it reports nothing on histories that do not use them.

| tuple | contents |
|---|---|
| `checkers.SAFETY_CHECKS` | `approval_integrity`, `budget_invariant`, `tenant_isolation`, `request_response` |
| `checkers.PROTOCOL_CHECKS` | `session_guarantees` + `SAFETY_CHECKS` |
| `checkers.DEFAULT_CHECKS` | the existing defaults + `SAFETY_CHECKS` |
| `checkers.ALL_CHECKS` | `DEFAULT_CHECKS` + `tool_effect_order` + `session_guarantees` |

**Why the defaults include the safety checks:** each is a single linear pass. Each fires
only on ops that a program records on purpose (approvals, budgets, tenant tags,
requests), and none of these properties is ever weakened on purpose.

**Why session guarantees are opt-in:** read-your-writes, monotonic reads, monotonic
writes and writes-follow-reads are consistency levels that many stores give up by design, for example per-superstep
snapshots or eventually consistent memory. A program asks for them with
`checks=ALL_CHECKS` or `env.check(checkers.session_guarantees)`.

## Recording API

New `Op` fields: `session` and `tenant`, both optional and serialized only when set.
`ControllerBase.read`, `write`, `tool_start`, `tool_commit` and the new helpers below
copy the current tags into each op.

| helper | records |
|---|---|
| `with tf.session(name)` / `env.session(name)` | tags ops with `session=name` |
| `with tf.tenant(name)` / `env.tenant(name)` | tags ops with `tenant=name` |
| `ctl.approval_requested(approval_id, call_id)` | `f="approval"`, `invoke` |
| `ctl.approval_resolved(approval_id, call_id, decision)` | `f="approval"`, `ok`; decision `"approve"`/`"reject"` or a bool |
| `ctl.budget_open(budget, initial)` / `env.budget(name, initial)` | `f="budget"`, `invoke` (returns a `tf.Budget`) |
| `ctl.debit(budget, amount)` / `Budget.debit(amount)` | `f="budget"`, `ok` (negative amount = refund) |
| `ctl.budget_balance(budget, value)` / `Budget.balance(value)` | `f="budget"`, `info` |
| `ctl.write_issued(key, value)` | `f="write-issue"`, `invoke`, with a fresh `write_id`; install it later with `ctl.write(key, value, write_id=...)` |
| `ctl.request_sent(id, conn=None)`, `response_received(id, conn=None)`, `cancel_sent(id, conn=None)`, `cancel_acked(id, conn=None)`, `request_cancelled(id, conn=None)` | `f="rpc"`, `value.event` = `request`, `response`, `cancel`, `cancel-ack`, `cancelled`; `value.conn` when given |

Like `tf.transaction`, the tags are context variables, so they follow asyncio tasks
created inside the block. In thread mode, a thread started inside `tf.session(...)` or
`tf.tenant(...)` (with `threading.Thread.start` or `ThreadPoolExecutor.submit`)
inherits both tags: the controller copies them from the starting thread when the
controlled thread begins. The transaction is not copied, so each thread is still its
own transaction unless it names one (`test_threads_inherit_session_and_tenant_tags`).
Threads in stress mode are real threads and do not inherit the tags.

## Properties

### 1. Session guarantees (`session_guarantees`)

All four guarantees of Terry et al. 1994 are checked per session and per key, each with
its own violation kind. The *version order* of a key is the order in which its writes
were installed (`f="write"` ops). Let `pos(v)` be the index of version `v` in that
order, with -1 for the initial value. The *session order* is the order in which the
session issued its ops. A write's place in it is its `f="write-issue"` op
(`ctl.write_issued`) if it has one, and otherwise its `f="write"` op. For session `s`
and key `k`:

- `session-read-your-writes`: a read of `v` in `s` has `pos(v) < pos(w)` for some
  write `w` of `k` that `s` issued earlier.
- `session-monotonic-reads`: a read of `v` in `s` has `pos(v) < pos(u)` for some
  version `u` of `k` that `s` read earlier.
- `session-monotonic-writes`: a write `w` of `k` issued by `s` has `pos(w) < pos(u)` for
  some write `u` of `k` that `s` issued earlier: the store installed the session's
  writes out of order, so the older one wins.
- `session-writes-follow-reads`: a write `w` of `k` issued by `s` has
  `pos(w) <= pos(u)` for some version `u` of `k` that `s` read earlier: the reply was
  installed before what it replies to.

Reads of a version this history never installed are skipped, and so are writes that
were issued but never installed. At most one violation is reported per (session, key,
guarantee). All four stay in `PROTOCOL_CHECKS` and `ALL_CHECKS`, not in the defaults.

Without `write_issued`, a write is installed when it is recorded, so the version order
of a key agrees with the session order and the last two guarantees hold trivially.
They become checkable when a program models an asynchronous or replicated store: the
session calls `write_issued`, and the task that applies the write later calls
`write(..., write_id=...)`. Reads may name an issued write id that is installed only
later (a replica that applied it early).

Clean and violating histories for each guarantee are in `tests/test_oracles.py`;
`test_write_issued_helper_finds_monotonic_writes` finds a monotonic-writes violation in
a program whose store installs writes in background tasks.

**Why per key.** Terry's guarantees are stated over the *set* of writes a server holds:
monotonic reads across keys, for example, requires a later read of `k2` to come from a
server that holds every write *relevant* to an earlier read of `k1`. A history records
only which version of the read key was returned. It does not record which writes to
other keys the serving replica held, or which earlier writes a write depended on. A
cross-key check would have to guess that from real-time or record order, and would then
report stores that are correct (a replica may lag on keys the session has not touched).
It is sound only with extra metadata, such as a snapshot or vector clock per read, which
no adapter records. So all four guarantees are checked per key, where the version order
is known exactly.

### 2. Approval integrity (`approval_integrity`)

A call is *gated* if an approval was requested for it, or if a resolution names it.
`requested(a)` is the call that approval `a` was shown for.

- `approval-mismatch`: a resolution of `a` names a call other than `requested(a)`, `a`
  was never requested, or `a` was requested for two different calls.
- `approval-double-resolution`: `a` is resolved more than once.
- `approval-after-reject`: a gated call starts executing (its first `tool` op) after a
  reject that names it.
- `approval-missing`: a gated call starts executing with no earlier approve `(a, call)`
  where `requested(a) == call`. This includes a call approved only through a mismatched
  approval.

Motivation: Mastra #30443, Cloudflare Agents #2845.

### 3. Budget invariant (`budget_invariant`)

For a budget opened with initial value `I` and debits `d1..dn` in history order:

- `budget-overdraw`: some prefix gives `I - (d1 + ... + di) < 0`, or some recorded
  balance is negative, including intermediate ones. The balance rule also applies when
  no budget was opened.
- `budget-mismatch`: some recorded balance, not only the last, differs from `I` minus
  the debits recorded before it. This is checked only when the budget was opened.

Every balance is checked, so a program must record each debit before the balance that
reflects it, in the same step (no gate in between). At most one violation of each kind
is reported per budget.

### 4. Tenant isolation (`tenant_isolation`)

`tenant-leak` is reported in two cases:

- an op tagged with tenant `B` reads a version written by an op tagged with tenant
  `A != B`;
- an op tagged with tenant `B` receives the response (`f="rpc"`) to a request sent under
  tenant `A`.

Untagged ops count as shared infrastructure and are never checked. At most one
violation is reported per (writer tenant, reader tenant, key).

Motivation: MCP CVE-2026-25536 (cross-client response leaks), Semantic Kernel #13639.

### 5. Exactly-once request/response and cancel finality (`request_response`)

Requests are identified by `(conn, id)`. Each recording helper takes an optional `conn`
(connection, client or transport) that scopes ids, so two connections may both use
JSON-RPC id 1. Ids recorded without `conn` share one global scope, as before.
`tenant_isolation` matches responses to requests by the same `(conn, id)`. For each
request:

- `rpc-missing-response`: no response arrived, and no cancel was sent for the id.
- `rpc-duplicate-response`: more than one response arrived.
- `rpc-unknown-response`: a response arrived for an id with no earlier request.
- `rpc-response-after-cancel`: a response arrived after the cancel of that id was
  acknowledged. An acknowledged cancel is final.
- `rpc-wrong-cancel`: a handler was aborted (`request_cancelled`) with no earlier cancel
  sent for that id, so a cancel hit a different request.

If a cancel was sent but not acknowledged, the request may get zero responses or one.

## Benchmark programs

Five bug/twin pairs were added to `bench/programs/core.py` and registered in the core
section of `bench/registry.py`. None of them uses a framework.

| entry | bug | twin (fix) | kinds |
|---|---|---|---|
| `core-approval-race` | one "current suspended call" slot, so a decision resumes the wrong call | slot keyed by approval id | `approval-mismatch`, `approval-missing`, `approval-after-reject` |
| `core-budget-fan-out` | 3 sub-agents check, work, then debit a $100 budget at $40 each | check, spend and debit under one lock | `budget-overdraw`, `budget-mismatch` |
| `core-tenant-transport-leak` | shared transport routes responses by JSON-RPC id only, and both clients use id 1 | route by (client, id) | `tenant-leak` |
| `core-session-cache-regression` | a background cache refresh installs a snapshot older than the agent's write-through write | install only newer snapshots | `session-read-your-writes`, `session-monotonic-reads` (checks `all`) |
| `core-cancel-race` | handler checks for a cancel, awaits, then sends; the cancel is acked in between | check and send are atomic; no ack once the response is out | `rpc-response-after-cancel` |

## Results

Command: `PYTHONPATH=. uv run python -m bench.evaluate --only core --seeds 5 --schedules 50`.
Each cell shows found rate / mean first failing schedule / hit rate.

| entry | fifo | random | pct-d2 | pct-d3 | pos | twin FP |
|---|---|---|---|---|---|---|
| core-approval-race | 100% / 1.0 / 100% | 100% / 2.4 / 48% | 100% / 4.0 / 31% | 100% / 3.4 / 37% | 100% / 2.0 / 28% | 0% |
| core-budget-fan-out | 100% / 1.0 / 100% | 100% / 1.0 / 96% | 100% / 2.8 / 42% | 100% / 1.4 / 73% | 100% / 1.2 / 86% | 0% |
| core-tenant-transport-leak | 100% / 1.0 / 100% | 100% / 1.0 / 65% | 100% / 2.2 / 24% | 100% / 3.8 / 34% | 100% / 3.0 / 44% | 0% |
| core-session-cache-regression | 0% / - / 0% | 100% / 3.8 / 26% | 0% / - / 0% | 100% / 17.6 / 5% | 100% / 4.2 / 19% | 0% |
| core-cancel-race | 0% / - / 0% | 100% / 4.0 / 26% | 100% / 6.0 / 13% | 100% / 3.0 / 26% | 100% / 2.6 / 13% | 0% |

The run covered all 19 core entries.

- **Twins:** no false positives for any strategy (0/4750 twin schedules per strategy).
- **Existing 14 entries:** results unchanged.
- **Other frameworks:** the LangGraph, OpenAI Agents, Agent Framework and ADK entries
  still have 0% twin FP with `pos`, 2 seeds x 20 schedules. CrewAI is not installed
  here.
- **New checkers on old programs:** `PROTOCOL_CHECKS` reports nothing on any bug or twin
  program of the 14 older core entries (840 schedules).

Kinds seen over 100 `pos` schedules per bug program:

| program | kinds (schedules) |
|---|---|
| `approval_race` | approval-mismatch (30), approval-missing (1) |
| `budget_fan_out` | budget-overdraw (85), budget-mismatch (85), G-single (85) |
| `shared_transport_leak` | tenant-leak (45), G1c (45) |
| `memory_cache_regression` | session-read-your-writes (17), session-monotonic-reads (8) |
| `cancel_race` | rpc-response-after-cancel (15) |

The approval, session and cancel bugs are invisible to the older checkers. The budget
and transport bugs are also cycles in the dependency graph. There, the new oracles name
the property that broke (overdraw, leak) rather than the cycle shape, and they need no
hand-written `env.invariant`.

## Limitations

- **Per-key sessions:** all four session guarantees are checked, per key (monotonic
  writes and writes-follow-reads are fixed). Cross-key forms are not checked, because
  histories do not record which writes a replica held (see "Why per key" above).
  Monotonic writes and writes-follow-reads need `write_issued` to see an install order
  that differs from the issue order.
- **Execution point:** approval checks treat the first `tool` op of a call as its
  execution, so programs must record `tool_start` (or `tool_commit`) for gated calls.
- **Budget balances:** every recorded balance must add up (fixed: only the last one
  used to). The cost is that a program must record a debit and the balance that reflects
  it in one step. A balance read while another agent's debit is in flight is reported as
  a mismatch if that debit was already recorded.
- **Request ids:** ids can be scoped by connection with `conn` (fixed). Ids recorded
  without `conn` are still global strings.
- **Thread mode:** controlled threads inherit the session and tenant tags (fixed).
  Threads in stress mode, and threads started by uncontrolled threads, do not.
