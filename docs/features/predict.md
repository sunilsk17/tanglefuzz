# Predict-then-confirm: races from one observed run

Status: built. Code: `src/tanglefuzz/predict.py`. Tests: `tests/test_predict.py`.
Evaluation: `bench/predict_eval.py`, results in `bench/results/predict.md`. This is
transplant #1 of `docs/research/horizons/cross-field-transplants.md`.

## Idea

Run the program once (FIFO, seed 0). From that one run, compute which pairs of
conflicting steps could have run in the other order, and confirm each pair by one
targeted replay with the pair reversed. No exploration budget is needed: the cost is one
run per candidate, and each confirmation is a real, replayable schedule.

## API and CLI

```python
report = tf.predict(program, seed=0, checks=tf.checkers.DEFAULT_CHECKS)
print(report.describe())  # candidates and verdicts
report.harmful  # list[Confirmation] with .result (ScheduleResult)
report.save("runs")  # runs/predict-<seed>-<n>.json, one per harmful race
report.first_harmful({"G-single"})  # replays until the first harmful one of these kinds
```

Options: `max_replays` (confirm at most this many candidates), `stop_after` (stop after
that many harmful ones), `strategy` (the observed run; default `fifo`),
`confirm_candidates=False` (predict only). Lower-level pieces: `observe`,
`happens_before`, `predict_races`, `reversal`/`Reverse`, `confirm`.

```sh
tanglefuzz predict bench.programs.core:read_skew [--seed 0] [--max-replays N] [--out runs]
tanglefuzz replay runs/predict-0-0.json
```

`tanglefuzz predict` prints the counts and every verdict, saves each harmful schedule and
exits with 1 if any race was confirmed harmful. The saved files are ordinary schedule
files (event ids), so `replay`, `shrink` and `repro` work on them.

## Predict

`observe` runs the program under a recording wrapper around the strategy. For each
scheduling step `k` it records the ids offered (`enabled[k]`), the history length
(`marks[k]`, so step `k` owns the ops recorded until step `k + 1` is chosen) and, in
asyncio mode, the tasks already finished. A step's footprint is
`gate_footprint(event) | ops_footprint(ops of the step)`, exactly as in `dpor`.

**Happens-before.** Step `i` happens before step `j` if a chain of these edges leads
from `i` to `j`:

| edge | rule |
|---|---|
| program order | consecutive steps of the same task |
| enabled-by | an event first offered at step `k` happens after step `k - 1`. This covers spawns, `asyncio.Event.set`, queue handoffs, futures, lock releases and blocked-to-ready `sync.block` gates in thread mode: whatever woke the task ran in step `k - 1` |
| join (inferred) | asyncio mode: if a task `P` was parked outside any gate while its descendant task `P.n` finished, `P`'s next step happens after the step in which `P.n` finished. `gather`/`await task` wake the parent on the last child only, so "enabled-by" alone sees one child of a join |

Conflicts are **not** HB edges: like WCP and other predictive analyses, the reversal of
a conflict is what is being predicted.

**Candidates.** Pairs `(i, j)`, `i < j`, of steps of different tasks whose footprints
conflict and that HB leaves unordered, plus `disable` pairs. Reasons:

| reason | meaning |
|---|---|
| `tool-order` | both steps act on the tool world |
| `persist-order` | both steps touch persisted history |
| `ww-conflict` / `rw-conflict` | a key both write / one writes, the other reads |
| `disable` | step `i` cancelled or disabled an event `x` that never ran. Two candidates: run `x` then the cancel, or (`follow`) run `x` and as much of its task as possible before the cancel |
| `unkeyed` | one step's gate has no key (`llm.deliver`, `route`, `crash`, `thread.run`); the footprint model makes it conflict with everything |

Candidates with the same (task, kind, key) sites and reason are deduplicated (the
closest pair is kept). They are confirmed in this order: precise conflicts, then
disables, then unkeyed ones; closer pairs first.

### What the analysis does and does not consider

It is in the spirit of WCP/M2 but much simpler:

- No lock semantics (no WCP rule that composes critical sections), no reads-from
  closure, no M2 feasibility check of the reordered trace. A lock shows up only
  through "enabled-by" (the waiter's next gate appears after the release).
- "Enabled-by" charges every wakeup to the step just before it, even a timer or an
  unrelated callback that ran in the same settle. This can order steps that are really
  concurrent, which hides races (missed candidates).
- The inferred join is a heuristic based on task names: a parent that was parked while
  a child finished is assumed to have waited for it.
- Steps that are causally ordered through something the run does not record (an
  ungated future, a value the second step only gets because the first wrote it, a
  barrier between graph super-steps run by a task with no gates) are left unordered.
  These produce candidates that the replay cannot realize: `infeasible`.
- A step's footprint includes every op recorded until the next choice, including ops
  of other tasks woken in the same settle.
- From a `ScheduleResult` loaded from a file (`Observation.from_result`), there are no
  step boundaries: only program order and gate footprints are used.

The relation therefore neither over- nor under-approximates true causality in general.
That is acceptable because no prediction is reported as a bug without a confirming run.

## Confirm

For a candidate `(a, b)` at steps `(i, j)`, `Reverse`:

1. replays the observed choices `0 .. i-1` by event id (same seed, so the prefix is the
   same run; a mismatch means `infeasible`);
2. holds `a`. Until `b` runs, it prefers `b`, then `b`'s HB predecessors from the
   observed run (in observed order), then any other event in FIFO order (a bounded
   number of detours). Events after the prefix are matched by (task, n-th step of that
   task) and checked by kind, because event ids shift once the run differs;
3. once `b` ran, continues FIFO (with `follow`, it first keeps running `b`'s task and
   its subtasks).

Verdicts: `confirmed-harmful` (the reversal happened and the run has violations),
`confirmed-benign` (it happened, no violation) and `infeasible` (the prefix did not
replay, only `a` could run, `b` never appeared, or `b`'s step changed kind). As
specified, harmful means "the reversed run has violations". When the observed run
already fails, a reversal that keeps the failure is also harmful; the evaluation
therefore looks at the entries FIFO misses separately.

## Results

`PYTHONPATH=. uv run python -m bench.predict_eval --pos-seeds 10 --markdown
bench/results/predict.md` (52 entries; the three CrewAI entries need their own
environment and were skipped). Full table in `bench/results/predict.md`.

| measure | value |
|---|---|
| bug confirmed from the FIFO run alone (entry's own kinds) | 49/52 |
| ... of the 18 entries FIFO itself misses | 17/18 |
| mean / median replays to the first find | 1.5 / 1 |
| mean replays to the first find, FIFO misses | 2.0 |
| POS mean schedules to the first find, same entries (10 x 50) | 2.2 |
| replays: harmful / benign / infeasible | 566 / 279 / 216 (1061 candidates) |
| twins with a confirmed-harmful race | 0/36 (256 twin replays) |
| wall time, all entries and twins, prediction and replays | about 11 s |

The entries named in the task:

| entry | FIFO finds it | predict | POS mean first |
|---|---|---|---|
| core-cancel-lost-effect | yes (in this registry FIFO already fails) | no harmful reversal (3 benign): the bug *is* the FIFO order | 4.6 |
| adk-abort-finished-call | no | 2nd replay (the `disable, follow` candidate: deliver, let the tool finish, then abort) | 2.9 |
| mcp-progress-after-result | no | 14th replay: the race is between two unkeyed `llm.deliver` steps, ranked after 13 benign unkeyed pairs | 2.0 |
| mem0-faiss-insert-swap | no | 1st replay | 5.0 |

The three misses:

- `core-long-plan-overdraw`: 7 harmful reversals, but they show `G2`, not the entry's
  `invariant` (the overdraw needs one preemption at a specific depth of a long plan, and
  deduplication keeps only the closest instance of each site pair). The observed FIFO
  run already has `G2`.
- `core-retry-double-charge`: a single task; no candidates. FIFO finds it anyway.
- `core-cancel-lost-effect`: FIFO already shows the bug; every reversal removes it.

**Number of runs.** Predict needs 1 observed run plus a median of 1 replay to its first
find; the mean is 1.5 replays against 2.2 POS schedules on the same entries. The gain is
small on this benchmark because POS already finds most bugs in 1 to 3 schedules. It is
larger on the entries where POS is slow: `core-session-cache-regression` (1 replay vs
5.8), `mem0-faiss-insert-swap` (1 vs 5.0), `adk-parallel-agents` (1 vs 4.1),
`lg-store-counter` (1 vs 4.0). Predict is worse where the harmful race is an unkeyed pair
ranked late: `mcp-progress-after-result` (14 vs 2.0), `core-write-skew` (3 vs 1.4). Its
answer is deterministic: no seeds to average over.

**Precision of the HB model.** 216 of 1061 candidates (20%) could not be realized. Most
are in LangGraph programs (`lg-hitl-resume` 75/108, `lg-sync-durability-order` 50/95):
a super-step barrier is run by a task without gates, so a node of the next super-step
looks concurrent with the tool calls of the previous one. 279 candidates (26%) reversed
without a violation: the races are real but benign, or harmful only together with a
second reversal.

**False positives.** None: no twin has a confirmed-harmful race in 256 replays.

## Limitations and next steps

- Unkeyed gates dominate the candidate count: 883 of the 1061 bug-program candidates
  are `unkeyed` (74 `tool-order`, 65 `rw-conflict`, 35 `ww-conflict`, 4 `disable`). An adapter key for an
  agent's message list, or a "pure LLM call" flag, would remove most of them, as it
  would for `dpor`.
- One reversal per candidate: bugs that need two races reversed together (deep bugs
  such as `core-long-plan-overdraw`'s `invariant`) are found only by luck. Iterating
  prediction on confirmed-benign runs (depth 2) is the obvious extension.
- Recording spawn and await edges in the controller (`Event.detail["parent"]`,
  `["awaits"]`, as the transplant sketch proposes) would replace the name-based join
  heuristic and remove the LangGraph infeasibles. That needs a controller change, which
  this feature avoided.
- No commutativity specification (MCP `readOnlyHint` and so on): two tools never
  commute.
- Thread mode works (the mem0 `-threads` entries are found), but its join edges are not
  recorded; only "enabled-by" orders threads.
