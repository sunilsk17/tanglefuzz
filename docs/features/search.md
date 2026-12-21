# Schedule search: `dpor`, `dfs`, `cover` and coverage

Code: `src/tanglefuzz/search.py`. Tests: `tests/test_search.py`.

## Strategies

- **`dpor`**: a stateless depth-first explorer with Source-DPOR backtracking
  (Abdulla et al., POPL 2014) and sleep sets.
  - Each call to `explore` runs one schedule. A schedule replays a prefix of an earlier
    one and branches at the deepest open choice.
  - The explorer stops early when no non-equivalent schedule is left. When that
    happens, `Report.exhausted` is true and `summary()` ends with
    `exhausted after N schedules`.
- **`dfs`**: the same explorer without reduction. It enumerates every interleaving and
  is the baseline for `dpor`.
- **`cover`**: coverage-guided search in the style of RFF (ASPLOS 2024).
  - It starts as POS. A schedule that adds a reads-from pair or an ordered race is saved
    to a corpus, weighted by the new coverage it brought.
  - With probability 0.8, the next schedule mutates a saved one. 75% of the time it
    replays the saved schedule up to one of its races `(i, j)`, then holds back the task
    of step `i` until the task of step `j` has run its conflicting step; this reverses
    the race. Otherwise it replays a random prefix and takes a different event at the
    next step.
  - The rest of the schedule is POS.

Recorded choices are event ids, as for every strategy, so every `dpor`, `dfs` or
`cover` failure replays with `Replay` / `tf.replay`. All three are deterministic for a
given starting seed. Select them with `make_strategy("dpor")`, the CLI's `--strategy`
or `bench.evaluate --strategies`.

## Coverage

`Report.coverage` (`tanglefuzz.Coverage`) records two sets for an exploration:

- reads-from pairs `(reader task, key, writer task | "init")`;
- ordered pairs of conflicting gate events `((task, kind, key), (task, kind, key))`.

`report.coverage.counts()` gives `{"reads_from": n, "races": m}`.

## Strategy hooks

A custom `Strategy` can use four hooks; all default to no-ops:

- `begin()`: `explore` calls it before its first schedule.
- `attach(controller)`: `ControllerBase.__init__` calls it, so a strategy can read the
  history recorded between its choices.
- `feedback(trace, history)`: `explore` calls it after each schedule.
- `exhausted`: a property; `explore` stops when it is true.

## Seeding

`dpor` and `dfs` take the seed of the first schedule of an exploration
(`explore(seed=...)`). They use it for two choices that do not affect soundness:

- the order in which the awake events at a fresh scheduling point are tried. The first
  is run; the rest are tried on backtracking (all of them for `dfs`, those that race
  analysis adds for `dpor`);
- which candidate Source-DPOR adds to a backtrack set when several initials of the
  reversed race are enabled there.

Each node keeps one seeded permutation of its enabled events, and both choices follow
it. Source-DPOR with sleep sets explores at least one schedule of every equivalence
class whatever order it tries events in. So the set of classes reached on exhaustion
is the same for every seed. The seed only decides which schedule comes first, and can
change the number of schedules `dpor` needs a little.

- The same seed always gives the same sequence of schedules
  (`test_dpor_seed_is_deterministic_and_permutes_the_order`).
- `DPOR(shuffle=False)` uses a fixed order instead (oldest event first, smallest
  candidate), the same for every seed.
- A seeded `dfs` still enumerates every interleaving on exhaustion. Under a budget, the
  seed decides which part of the tree it sees.

For 60 random programs and 16 core bug programs, `dpor` with seeds 0, 7 and 42 reached
exactly the outcome set of `dfs`, and exhausted with the same number of schedules for
every seed.

## Footprints and independence

A step is the release of one parked event plus everything that runs until the program
is quiescent again. Its footprint is the union of three parts:

1. **The gate footprint:**
   - `state.read k` reads `k`.
   - `state.write k` and `persist.write k` write `k`.
   - `tool.start` and `tool.commit` write their key and also a shared "tool world".
     Tools with different names do **not** commute, because tools act on one outside
     world and the A6 checker observes their order. Under a name-only rule,
     `refund_before_cancel` would be pruned to a single order.
   - Every other kind, and every gate without a key, touches everything. This covers
     `llm.deliver`, `route`, `thread.run`, `sync.block` and `crash`; a `crash` cancels
     other tasks. With `local_llm=True` (below), an `llm.deliver` gate touches nothing
     by itself.
2. **The recorded footprint:** the reads, writes, tool ops and persistence ops that the
   step actually recorded in the history. Adapters record reads and writes between
   gates, so this part is observed after the step runs, not predicted.
3. **Disabling:** a step that makes another pending event disappear (for example, by
   cancelling it) touches everything, and each event it disables is added to the
   backtrack set at that step. The disabled event never runs, so no later step could
   reveal that race. Without this rule `dpor` would prune "deliver, then abort" on
   `adk-abort-finished-call` and miss the bug
   (`test_dpor_tries_the_event_a_cancel_disables`). Events still pending after a run's
   last step count as disabled by it.

Two steps are independent when neither touches everything and neither writes a key the
other reads or writes. So reads of one key commute, and steps on different keys
commute. Sleep sets use the footprint that was observed when the sleeping event ran in
a sibling branch. Race detection uses the observed footprints of the current run and a
happens-before relation built from two kinds of edges:

- dependence;
- "enabled by": an event that appears after step `k` happens after `k`.

### Soundness check

`dpor` and `dfs` were run to exhaustion on 73 programs:

- 13 `core` programs: lost update, tool batch, read/write skew, handoff, resume, refund,
  approval, fan-in, duplicate memory, stale list, cancel, retry;
- 60 random programs with 2 or 3 agents mixing reads, writes and unkeyed LLM steps over
  three keys.

For every program, `dpor` reached exactly the same set of outcomes as `dfs`. `dpor`
also matches `dfs` on every framework entry of the benchmark, including the ADK abort
race (6 schedules each, 5 failing). An outcome here is the reads-from relation, the
final writer of each key and the set of violation kinds. No run was sleep-set blocked.

### Where the reduction is not sound

The reduction is sound relative to the footprint model above. It is not sound for:

- **Unrecorded Python side effects in a step whose gate has a key.** An example is
  appending to a plain list right after a `state.write` gate. Unkeyed gates are already
  treated as global.
- **`stale_reads` across keys.** This checker compares when a transaction began with
  writes to other keys (real-time order), so its verdict can depend on the order of
  steps on different keys. With ordinary latest-value reads it cannot fire, but adapters
  that record reads of older snapshots could have a stale read pruned.
- **Thread mode.** Most gates there are `thread.run` or `sync.block`, which are global,
  so the reduction is small. Events that are pending but not enabled are handled
  conservatively: if no initial is enabled at a backtrack point, every enabled event is
  added there.
- **A cancel that disables nothing in the explored run.** It is not modelled as a race.

## Model steps as local (`local_llm=True`, opt-in)

`make_strategy("dpor", local_llm=True)` (bench name `dpor-local`) gives an
`llm.deliver` gate an empty gate footprint. The step's footprint is then only what it
recorded (reads, writes, tool and persistence ops) plus the disabling rule. Two model
calls of different agents commute, and a model call commutes with every step whose
recorded effects it does not conflict with.

**This is sound only when the program records every shared effect that runs in a model
step**: the code that runs after the model's reply is delivered and before the task's
next gate. Plain Python state touched there, an `asyncio.Lock` acquired there, or a task
cancelled there without a gate is invisible to the footprint, and `dpor` may prune the
schedule that shows the bug. The default stays global for that reason.

Two core programs show the failure mode. On both, `dpor-local` exhausts quickly and
misses the bug for some seeds:

- `core-session-cache-regression`: the refresher's model step writes the plain `cache`
  list without recording it;
- `core-approval-revoked`: the executor acquires an `asyncio.Lock` after its model
  step, and the lock is not recorded.

On `core-noisy-lost-update`, two agents read, call the model, then write `credits`,
while four agents work on their own keys. The noise agents' steps record only their own
keys and the model steps record nothing, so they commute:

| program | `dpor` | `dpor-local` | `dfs` |
|---|---|---|---|
| `core-noisy-lost-update` | 5000+ | 4 (2 failing) | 5000+ |
| `core-noisy-lost-update` twin | 5000+ | 1 (clean) | 5000+ |

`test_local_llm_reduces_and_keeps_every_outcome` checks a smaller version against
`dfs`: 4 schedules for `dpor-local`, 212 for `dpor` and 560 for `dfs`, with the same
outcome set. On the 60 random programs above, which record all their effects,
`dpor-local` (seeds 0 and 7) reached exactly the `dfs` outcome set every time.

## Search-space sizes

Schedules until exhausted, from `explore(..., stop_after=None)` with seed 0 and a
budget of 5000 schedules (`+` = not exhausted within it). The `dfs` columns do not
depend on the seed. `dpor-local` is sound only for programs that record all shared
effects (see above).

| entry | dpor bug | dpor twin | dpor-local bug | dpor-local twin | dfs bug | dfs twin |
|---|---|---|---|---|---|---|
| core-lost-update | 14 | 1 | 4 | 1 | 20 | 1 |
| core-read-skew | 12 | 1 | 4 | 1 | 35 | 1 |
| core-write-skew | 14 | 1 | 3 | 1 | 70 | 1 |
| core-refund-before-cancel | 2 | 1 | 2 | 1 | 2 | 1 |
| core-retry-double-charge | 1 | 1 | 1 | 1 | 1 | 1 |
| core-handoff-race | 14 | 2 | 4 | 1 | 20 | 2 |
| core-resume-duplication | 2 | 2 | 2 | 2 | 2 | 2 |
| core-long-plan-overdraw | 1625 | 1 | 91 | 1 | 5000+ | 1 |
| core-stale-message-list | 7 | 1 | 4 | 1 | 10 | 1 |
| core-noisy-lost-update | 5000+ | 5000+ | 4 | 1 | 5000+ | 5000+ |
| core-approval-revoked | 6 | 7 | 2 | 2 | 6 | 7 |
| core-cancel-lost-effect | 3 | 3 | 3 | 3 | 3 | 3 |
| core-early-signal-fan-in | 184 | 2 | 5 | 2 | 1080 | 6 |
| core-duplicate-memory | 34 | 1 | 6 | 1 | 70 | 1 |

`dpor` exhausts 13 of these 14 twins in at most 7 schedules each without a violation,
so they are proven clean under the footprint model. The exception is
`noisy-lost-update`, which does not finish in 5000 without `local_llm`. On
`lost-update`, `dpor` needs 14 schedules against 20 for `dfs`; on `two_keys` in the
tests it needs 1 against 6.

## Benchmark

All 19 core entries with twins, 5 explorations of up to 50 schedules per cell:

```sh
PYTHONPATH=. uv run python -m bench.evaluate --only core --seeds 5 --schedules 50 \
    --strategies pos,dpor,dfs,cover,dpor-local
```

Each cell shows: found rate / mean schedules to the first find / per-schedule hit rate
(over the schedules that ran; `dpor`, `dfs` and `dpor-local` stop when the space is
exhausted).

| entry | pos | dpor | dfs | cover | dpor-local | twin FP |
|---|---|---|---|---|---|---|
| core-lost-update | 100% / 1.6 / 46% | 100% / 1.0 / 86% | 100% / 1.0 / 90% | 100% / 1.6 / 66% | 100% / 1.0 / 50% | 0% |
| core-read-skew | 100% / 1.8 / 27% | 100% / 1.6 / 50% | 100% / 1.8 / 37% | 100% / 2.0 / 36% | 100% / 1.6 / 50% | 0% |
| core-write-skew | 100% / 1.4 / 57% | 100% / 1.0 / 86% | 100% / 1.0 / 97% | 100% / 1.4 / 74% | 100% / 1.0 / 33% | 0% |
| core-refund-before-cancel | 100% / 2.0 / 54% | 100% / 1.6 / 50% | 100% / 1.6 / 50% | 100% / 2.0 / 54% | 100% / 1.6 / 50% | 0% |
| core-retry-double-charge | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 0% |
| core-handoff-race | 100% / 1.6 / 46% | 100% / 1.0 / 86% | 100% / 1.0 / 90% | 100% / 1.6 / 67% | 100% / 1.0 / 50% | 0% |
| core-resume-duplication | 100% / 2.0 / 54% | 100% / 1.6 / 50% | 100% / 1.6 / 50% | 100% / 2.0 / 54% | 100% / 1.6 / 50% | 0% |
| core-long-plan-overdraw | 100% / 17.6 / 6% | 100% / 10.4 / 8% | 100% / 18.6 / 6% | 80% / 6.2 / 7% | 100% / 10.4 / 9% | 0% |
| core-stale-message-list | 100% / 1.6 / 36% | 100% / 1.2 / 71% | 100% / 1.2 / 80% | 100% / 2.0 / 62% | 100% / 1.2 / 50% | 0% |
| core-noisy-lost-update | 100% / 2.4 / 48% | 80% / 1.0 / 80% | 80% / 1.0 / 80% | 100% / 2.2 / 59% | 100% / 1.2 / 50% | 0% |
| core-approval-revoked | 100% / 2.8 / 34% | 100% / 1.6 / 67% | 100% / 1.6 / 67% | 100% / 2.4 / 38% | 60% / 1.3 / 30% | 0% |
| core-cancel-lost-effect | 100% / 3.8 / 13% | 100% / 2.0 / 33% | 100% / 2.0 / 33% | 100% / 3.8 / 13% | 100% / 2.0 / 33% | 0% |
| core-early-signal-fan-in | 100% / 2.0 / 50% | 100% / 1.4 / 79% | 100% / 1.6 / 62% | 100% / 1.6 / 51% | 100% / 1.4 / 60% | 0% |
| core-duplicate-memory | 100% / 1.4 / 57% | 100% / 1.0 / 94% | 100% / 1.0 / 97% | 100% / 1.4 / 82% | 100% / 1.0 / 67% | 0% |
| core-approval-race | 100% / 2.0 / 28% | 100% / 2.4 / 60% | 100% / 2.4 / 60% | 100% / 2.0 / 28% | 100% / 2.0 / 40% | 0% |
| core-budget-fan-out | 100% / 1.2 / 86% | 100% / 1.0 / 99% | 100% / 1.0 / 99% | 100% / 1.2 / 90% | 100% / 1.0 / 84% | 0% |
| core-tenant-transport-leak | 100% / 3.0 / 44% | 100% / 1.4 / 80% | 100% / 1.4 / 86% | 100% / 2.2 / 59% | 100% / 1.4 / 50% | 0% |
| core-session-cache-regression | 100% / 4.2 / 19% | 100% / 8.4 / 24% | 100% / 10.6 / 19% | 100% / 6.4 / 16% | 20% / 1.0 / 10% | 0% |
| core-cancel-race | 100% / 2.6 / 13% | 100% / 2.4 / 33% | 100% / 2.4 / 33% | 100% / 2.6 / 13% | 100% / 2.4 / 25% | 0% |

| strategy | entries found (any exploration) | mean found rate | mean first | twin FP |
|---|---|---|---|---|
| pos | 19/19 | 100% | 2.9 | 0/4750 |
| dpor | 19/19 | 99% | 2.3 | 0/695 |
| dfs | 19/19 | 99% | 2.8 | 0/815 |
| cover | 19/19 | 99% | 2.4 | 0/4750 |
| dpor-local | 19/19 | 94% | 1.8 | 0/149 |

The twin FP denominators differ because `dpor`, `dfs` and `dpor-local` stop once a
twin's space is exhausted. The comparison on all 62 entries is in
[EVALUATION.md](../EVALUATION.md).

### What the numbers show

- **`dpor` helps on deep bugs and proofs.** On `long-plan-overdraw` it finds the bug at
  schedule 10.4 on average, against 17.6 for POS and 18.6 for `dfs`. It exhausts that
  space after 1625 schedules, where `dfs` does not finish in 5000. It also proves twins
  clean in a few schedules, which sampling strategies cannot do.
- **`dpor` is no better where steps are all dependent.** On `approval-revoked`,
  `cancel-lost-effect` and the tool entries it explores the same schedules as `dfs`,
  because their steps are unkeyed `llm.deliver` or `crash` gates, or tools.
- **The first branch matters.** `dpor`'s first schedule follows a seeded random order;
  bugs it hides are found by backtracking. So the cost depends on the search order and
  on how deep the bug's race is. On `noisy-lost-update`, 4 of 5 search orders lose the
  update in their first schedule and one misses it in 50. The noise agents' steps do
  not commute with the bumping agents' unkeyed `llm.deliver` gates. `dpor-local`
  removes that problem (4 schedules to exhaust).
- **`dpor-local` is fast where it is sound, and misses where it is not.** It finds
  `noisy-lost-update` in 5 of 5 explorations and proves its twin clean in one schedule.
  It misses `approval-revoked` in 2 of 5 explorations and `session-cache-regression` in
  4 of 5, the two programs with unrecorded effects in model steps.
- **`cover`** finds bugs a little faster than POS on average (2.4 against 2.9 schedules)
  and has higher hit rates on state races, because it replays and flips known races:
  for example 66% against 46% on lost-update. It missed `long-plan-overdraw` in 1 of 5
  explorations, because the corpus pulls schedules towards already-seen prefixes and
  the overdraw needs a long specific run.
- These core programs have small state spaces, so every strategy finds every bug within
  a few schedules. The 62-entry comparison separates the strategies better.

## Limitations

- By default, an unkeyed `llm.deliver` is global, which is the main limit on reduction.
  `local_llm=True` lifts it, but only for programs that record every shared effect of
  their model steps. A per-gate flag from adapters ("this model call is pure") would
  make the choice per call instead of per exploration.
- There is no bound on preemptions or depth beyond `max_steps` and the schedule budget.
  Combining `dpor` with a preemption bound, or using `dpor` to finish a POS prefix,
  would help on deep programs.
- `cover`'s mutations work on event ids from the saved run. If the program takes a
  different path after the prefix, the mutation falls back to POS.
