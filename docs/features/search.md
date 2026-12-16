# Smarter schedule search: `dpor`, `dfs`, `cover` and coverage

Code: `src/tanglefuzz/search.py`. Tests: `tests/test_search.py`.

## What was added

- **`dpor`**: a stateless depth-first explorer with Source-DPOR backtracking
  (Abdulla et al., POPL 2014) and sleep sets. Each call to `explore` runs one schedule.
  A schedule replays a prefix of an earlier one and branches at the deepest open choice.
  The explorer stops early when no non-equivalent schedule is left. When that happens,
  `Report.exhausted` is true and `summary()` ends with `exhausted after N schedules`.
- **`dfs`**: the same explorer without reduction. It enumerates every interleaving and
  is the baseline for `dpor`.
- **`cover`**: coverage-guided search in the style of RFF (ASPLOS 2024). It starts as
  POS. A schedule that adds a reads-from pair or an ordered race is saved to a corpus,
  weighted by the new coverage it brought. With probability 0.8, the next schedule
  mutates a saved one, in one of two ways:
  - 75% of the time: replay the saved schedule up to one of its races `(i, j)`, then
    hold back the task of step `i` until the task of step `j` has run its conflicting
    step. This reverses the race.
  - Otherwise: replay a random prefix and take a different event at the next step.

  The rest of the schedule is POS.
- **Coverage**: `Report.coverage` (`tanglefuzz.Coverage`) records two sets for an
  exploration:
  - reads-from pairs `(reader task, key, writer task | "init")`;
  - ordered pairs of conflicting gate events `((task, kind, key), (task, kind, key))`.

  `report.coverage.counts()` gives `{"reads_from": n, "races": m}`.

### Interface changes (all additive)

- `Strategy` gains four no-op hooks:
  - `begin()`: `explore` calls it before its first schedule.
  - `attach(controller)`: `ControllerBase.__init__` calls it, so a strategy can read the
    history recorded between its choices.
  - `feedback(trace, history)`: `explore` calls it after each schedule.
  - `exhausted`: a property; `explore` stops when it is true.
- `make_strategy` also resolves `dpor`, `dfs` and `cover`. The CLI `--strategy`
  choices list them too.
- `bench/evaluate.py` has a `SEARCH` map so that `--strategies` accepts the new names.
  They are not in the default set.

Recorded choices are still event ids. Every `dpor` or `cover` failure therefore
replays with `Replay` / `tf.replay`. `dpor` and `dfs` ignore the seed: they are fully
deterministic. `cover` is deterministic for a given starting seed.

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
     `llm.deliver`, `route`, `thread.run`, `sync.block` and `crash`. A `crash` cancels
     other tasks.
2. **The recorded footprint:** the reads, writes, tool ops and persistence ops that the
   step actually recorded in the history. Adapters record reads and writes between
   gates, so this part is observed after the step runs, not predicted.
3. **Disabling:** a step that made another pending event disappear (for example, by
   cancelling it) touches everything, and each event it disabled is added to the
   backtrack set at that step. The disabled event never runs, so no later step could
   reveal that race; without this rule `dpor` pruned "deliver, then abort" on
   `adk-abort-finished-call` and missed the bug (found by the merged benchmark run and
   fixed; `test_dpor_tries_the_event_a_cancel_disables` covers it).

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

For every program, `dpor` reached exactly the same set of outcomes as `dfs`. After the
disabling fix, `dpor` also matches `dfs` on every framework entry of the benchmark,
including the ADK abort race (6 schedules each, 5 failing). An outcome
here is the reads-from relation, the final writer of each key and the set of violation
kinds. No run was sleep-set blocked.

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

## Search-space sizes (schedules until exhausted)

Run with `explore(..., stop_after=None)` and a budget of 5000 schedules (`+` = not
exhausted within it).

| entry | dpor bug | dpor twin | dfs bug | dfs twin |
|---|---|---|---|---|
| core-lost-update | 14 | 1 | 20 | 1 |
| core-read-skew | 12 | 1 | 35 | 1 |
| core-write-skew | 14 | 1 | 70 | 1 |
| core-refund-before-cancel | 2 | 1 | 2 | 1 |
| core-retry-double-charge | 1 | 1 | 1 | 1 |
| core-handoff-race | 14 | 2 | 20 | 2 |
| core-resume-duplication | 2 | 2 | 2 | 2 |
| core-long-plan-overdraw | 1625 | 1 | 5000+ | 1 |
| core-stale-message-list | 7 | 1 | 10 | 1 |
| core-noisy-lost-update | 5000+ | 5000+ | 5000+ | 5000+ |
| core-approval-revoked | 6 | 7 | 6 | 7 |
| core-cancel-lost-effect | 2 | 3 | 3 | 3 |
| core-early-signal-fan-in | 184 | 2 | 1080 | 6 |
| core-duplicate-memory | 34 | 1 | 70 | 1 |

`dpor` exhausts 13 of the 14 twins in at most 7 schedules each, and the benchmark's 50
schedules per twin saw no violation, so those twins are proven clean under the
footprint model. The exception is `noisy-lost-update`, which does not finish in 5000. On `lost-update`, `dpor` needs 14 schedules
against 20 for `dfs`, and on `two_keys` in the tests it needs 1 against 6.

## Benchmark

Command:

```
PYTHONPATH=. uv run python -m bench.evaluate --only core --seeds 5 --schedules 50 \
    --strategies pos,dpor,dfs,cover --no-twins
```

It was run once with `--no-twins` and once with twins; the bug columns were identical.
Each cell shows: found rate / mean schedules to the first find / per-schedule hit rate.

| entry | pos | dpor | dfs | cover | twin FP |
|---|---|---|---|---|---|
| core-lost-update | 100% / 1.6 / 46% | 100% / 1.0 / 24% | 100% / 1.0 / 36% | 100% / 1.6 / 66% | 0% |
| core-read-skew | 100% / 1.8 / 27% | 100% / 2.0 / 12% | 100% / 2.0 / 26% | 100% / 2.0 / 36% | 0% |
| core-write-skew | 100% / 1.4 / 57% | 100% / 1.0 / 24% | 100% / 1.0 / 98% | 100% / 1.4 / 74% | 0% |
| core-refund-before-cancel | 100% / 2.0 / 54% | 100% / 2.0 / 2% | 100% / 2.0 / 2% | 100% / 2.0 / 54% | 0% |
| core-retry-double-charge | 100% / 1.0 / 100% | 100% / 1.0 / 2% | 100% / 1.0 / 2% | 100% / 1.0 / 100% | 0% |
| core-handoff-race | 100% / 1.6 / 46% | 100% / 1.0 / 24% | 100% / 1.0 / 36% | 100% / 1.6 / 67% | 0% |
| core-resume-duplication | 100% / 2.0 / 54% | 100% / 2.0 / 2% | 100% / 2.0 / 2% | 100% / 2.0 / 54% | 0% |
| core-long-plan-overdraw | 100% / 17.6 / 6% | 100% / 12.0 / 8% | 100% / 43.0 / 6% | 80% / 6.2 / 7% | 0% |
| core-stale-message-list | 100% / 1.6 / 36% | 100% / 1.0 / 10% | 100% / 1.0 / 16% | 100% / 2.0 / 62% | 0% |
| core-noisy-lost-update | 100% / 2.4 / 48% | 100% / 1.0 / 100% | 100% / 1.0 / 100% | 100% / 2.2 / 59% | 0% |
| core-approval-revoked | 100% / 2.8 / 34% | 100% / 1.0 / 8% | 100% / 1.0 / 8% | 100% / 2.4 / 38% | 0% |
| core-cancel-lost-effect | 100% / 3.8 / 13% | 100% / 1.0 / 2% | 100% / 1.0 / 2% | 100% / 3.8 / 13% | 0% |
| core-early-signal-fan-in | 100% / 2.0 / 50% | 100% / 2.0 / 74% | 100% / 4.0 / 54% | 100% / 1.6 / 51% | 0% |
| core-duplicate-memory | 100% / 1.4 / 57% | 100% / 1.0 / 64% | 100% / 1.0 / 98% | 100% / 1.4 / 82% | 0% |

| strategy | entries found | mean found rate | mean first | twin FP |
|---|---|---|---|---|
| pos | 14/14 | 100% | 3.1 | 0/3500 |
| dpor | 14/14 | 100% | 2.1 | 0/3500 |
| dfs | 14/14 | 100% | 4.4 | 0/3500 |
| cover | 14/14 | 99% | 2.2 | 0/3500 |

Twins: zero false positives for every strategy.

### Reading the numbers honestly

- **`dpor` ignores the seed.** Its five explorations are the same run, so its "100%
  found" is one deterministic result, not a rate. The same holds for `dfs`.
- **Per-schedule hit rates for `dpor` and `dfs` are not comparable with the other
  strategies.** These two stop once the space is exhausted, but the harness divides
  hits by all 250 budgeted schedules. A tiny space such as `retry-double-charge`
  (1 schedule) therefore shows 2%. A low hit rate also follows from the design: `dpor`
  runs each equivalence class once instead of resampling the likely ones.
- **Where `dpor` helps:**
  - On `long-plan-overdraw` it finds the bug at schedule 12, against 17.6 on average
    for POS and 43 for `dfs`, and it exhausts that space after 1625 schedules where
    `dfs` does not finish in 5000.
  - It proves 13 of the 14 twins clean in at most 7 schedules each, which sampling
    strategies cannot do.
- **Where `dpor` is no better or worse:**
  - On `approval-revoked`, `cancel-lost-effect` and the tool entries it explores the
    same schedules as `dfs` (no reduction), because their steps are unkeyed
    `llm.deliver`/`crash` gates or tools, which are all dependent.
  - On `noisy-lost-update`, four "noise" agents on separate keys should commute. They
    do not, because the two bumping agents' unkeyed `llm.deliver` gates are global, so
    neither space is exhausted in 5000 schedules. The bug is still found at schedule 1
    because the first (FIFO-like) branch already loses the update.
  - On `read-skew` and `early-signal-fan-in`, `dpor` needs 2 schedules where POS
    sometimes needs 1.
  - Generally, the first `dpor` branch is the oldest-event-first order. Bugs that order
    hides are found by backtracking, so the cost depends on the DFS order and on how
    deep the bug's race is.
- **`cover`** matches POS everywhere and finds bugs slightly faster on average (2.2 vs
  3.1 mean first). Its hit rates are higher on the state-race entries (for example 66%
  vs 46% on lost-update, 74% vs 57% on write-skew), because it replays and flips known
  races. It missed `long-plan-overdraw` in 1 of 5 explorations, where POS found it in
  5/5. The corpus pulls schedules towards already-seen prefixes, and the overdraw needs
  a long specific run.
- These `core` programs have tiny state spaces, so every strategy finds every bug
  within a few schedules. They do not separate the strategies well. The framework
  entries (`--only lg-` and so on) were not run for this report.

## Limitations and next steps

- Treating an unkeyed `llm.deliver` as global is the main thing that limits reduction.
  An adapter that passes a key for the agent's message list (or a "pure LLM call" flag)
  would let `dpor` commute model calls.
- There is no bound on preemptions or depth beyond `max_steps` and the schedule budget.
  Combining `dpor` with a preemption bound, or using `dpor` to finish a POS prefix,
  would help on deep programs.
- `cover`'s mutations work on event ids from the saved run. If the program takes a
  different path after the prefix, the mutation falls back to POS.
