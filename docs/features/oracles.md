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

**Why session guarantees are opt-in:** read-your-writes and monotonic reads are
consistency levels that many stores give up by design, for example per-superstep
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
| `ctl.request_sent(id)`, `response_received(id)`, `cancel_sent(id)`, `cancel_acked(id)`, `request_cancelled(id)` | `f="rpc"`, `value.event` = `request`, `response`, `cancel`, `cancel-ack`, `cancelled` |

Like `tf.transaction`, the tags are context variables. They follow asyncio tasks
created inside the block, but threads do not inherit them, so in thread mode the
block goes inside the thread.

## Properties

### 1. Session guarantees (`session_guarantees`)

Read-your-writes and monotonic reads come from Terry et al. 1994 and are checked per
session and per key. The version order of a key is the order in which its writes were
recorded. Let `pos(v)` be the index of version `v` in that order, with -1 for the
initial value. For every read in session `s` of version `v` of key `k`:

- `session-read-your-writes`: `pos(v) < pos(w)`, where `w` is the latest earlier write
  of `k` in `s`.
- `session-monotonic-reads`: `pos(v) < pos(u)` for some version `u` of `k` that `s`
  read earlier.

Reads of a version this history never wrote are skipped. At most one violation is
reported per (session, key, guarantee).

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
  balance is negative. The balance rule also applies when no budget was opened.
- `budget-mismatch`: the last recorded balance is not `I - sum(d)`. This is checked only
  when the budget was opened and some balance was recorded.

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

For each request id:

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

- **Per-key sessions:** session guarantees are checked per key only. Terry's
  write-dependency form of monotonic reads across keys is not checked. Writes-follow-reads
  and monotonic writes are not checked.
- **Execution point:** approval checks treat the first `tool` op of a call as its
  execution, so programs must record `tool_start` (or `tool_commit`) for gated calls.
- **Budget balances:** only the last balance must add up, because balances recorded
  earlier may race with debits in flight.
- **Request ids:** ids are global strings. Programs that reuse ids per connection should
  prefix them, as the transport twin does.
- **Thread mode:** threads do not inherit the session and tenant tags (see above).
