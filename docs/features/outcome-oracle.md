# Outcome-serializability oracle

Status: built (`src/tanglefuzz/serial.py`, tests in `tests/test_serial.py`, evaluation in
`bench/outcome_eval.py`). It is the sound part of a tiered semantic oracle: tiers 0
and 1/2 (exact equality and declared commutativity). No LLM-judge tier is implemented.

## The question

Is the observable outcome of a concurrent run equal to the outcome of *some* serial
execution of the same program?

The history checkers answer a different question. They judge recorded reads and writes
(Adya DSG cycles, stale reads), tool order and the effect ledger. A bug in state they do
not see (a plain dict, a file, an external API, a framework-internal object no adapter
wraps) is invisible to them. The outcome oracle needs no instrumented state. The program
says what its outcome is, and the oracle compares that outcome with the outcomes of
serial runs.

## API

```python
async def program(env: tf.Env) -> None:
    cart = {"items": 0}  # plain dict, not env.state(...)
    ...
    await asyncio.gather(agent("a"), agent("b"))
    env.outcome(cart)  # or env.observe("cart", cart), several fields


tf.explore(program, checks=(), outcome_check=True)
tf.explore(program, outcome_check=tf.OutcomeOracle(program, fields={"log": "multiset"}))
```

```sh
tanglefuzz run module:program --outcome-check [--shrink]
```

- `env.outcome(value, name="outcome")` and `env.observe(name, value)` record one outcome
  field. The value is deep-copied, and the last value per name wins. With only the
  default name the outcome is the value; with named fields it is a dict of them. Values
  are compared as JSON: mappings, sequences (tuples equal lists), sets (sorted), scalars;
  anything else is compared by `repr`.
- `OutcomeOracle(program, ...)` is a checker (a `History -> list[Violation]` callable),
  so it passes through `explore`, `replay`, `shrink` and the pytest plugin's `checks`
  like any other. `outcome_check=True` builds a default one. The schedule file stores
  `options.outcome_check`, so `tanglefuzz replay`, `shrink` and generated repro scripts
  apply it again without the flag.
- Options: `max_orders` (default 720 = 6!), `fields`, `normalize`, `equivalent`,
  `units` (`auto`, `tasks`, `explicit`), `intra_samples`, `sample_seed`.
- A program that declares no outcome is not checked.
- Stress mode: `tanglefuzz.stress.run_stress(program, seed=..., outcome_check=True)`
  (or an oracle). The stress run gets `env.seed = seed`, so its declared outcome is
  tagged with that seed. After the uncontrolled run is over, the oracle computes the
  serial reference set for that seed *under control* (the usual `Serial` runs, cached),
  and the stress outcome is compared against it. `max_steps` and `block_timeout`
  apply to the serial runs. Tests: `tests/test_stress.py`.

## Design

### Units

A serial execution runs *units* one at a time. By default the units are the top-level
tasks the program spawns: in asyncio mode the tasks created by the program's own task
(`main.1`, `main.2`, ...), and in thread mode the threads it starts. A task or thread
spawned by a unit belongs to that unit, because names are hierarchical (`main.1.3` is in
`main.1`). The program's own task is the *root*.

`async with tf.unit("name"):` (or `with` in thread mode) marks explicit units instead.
This is for frameworks that spawn their own tasks, where the top-level task is the
framework's runner. When a run marks any unit (`units="auto"`), only marked code forms
units, and unmarked code is treated as root (coordination). Outside serial reference
runs, `tf.unit` does nothing.

### The Serial strategy

`Serial(order)` is an ordinary `Strategy`. At every choice point:

1. If the current unit has a pending event, run its oldest event. With `variant`, it
   runs a random one instead (see `intra_samples`).
2. Otherwise the current unit has finished or is blocked. Run the first unit in `order`
   that has a pending event. Units not in `order` follow in order of first appearance.
   The root runs first unless `order` places it.

Gates are the only points of control, so code before a task's first gate runs as soon
as the task is spawned. Serial reference runs would then not be serial: in the lost
update, both agents read the counter before either reaches its LLM gate. In serial runs
only, the oracle therefore installs a task factory that starts every unit task with a
`thread.run` gate. Threads already start with one, and `tf.unit` entry is a gate. Explored
runs are not changed.

A unit that blocks on another unit (it waits on an event, a lock held elsewhere or a
timer) is resumed later. That run is not strictly serial, and it is counted as "had to
resume a blocked unit".

### The serial reference set

For the seed of the run being checked:

1. A discovery run with `Serial(())` finds the units. If any unit was marked, it reruns
   in explicit mode. If the root had gated work pending at the same time as a unit, the
   root becomes a unit too. With explicit units it never does.
2. If `n! <= max_orders`, every permutation is run. Otherwise `max_orders` distinct
   random permutations are run, always including the discovery order, and the violation
   says so ("sampled 720 of 40320 serial orders of 8 units").
3. Each serial run uses the same seed as the checked run, so `env.rng`, `uuid4` and
   `random` match. The discovery order is run twice. If its two outcomes differ, the
   outcome is not a function of the schedule, and the oracle reports `outcome-unstable`
   instead of guessing.
4. Caching: the set is cached per (program, options, seed). The serial runs are wrapped
   to detect whether they consumed seeded randomness. If none did, the set does not
   depend on the seed, and one entry serves every seed. This is what keeps the cost at
   one enumeration per exploration rather than one per schedule.

### The check, and tiers

Each outcome is first put in normal form. Then it must equal (or be `equivalent` to)
one of the serial outcomes. Otherwise the oracle reports:

```
outcome-not-serializable: outcome {"items":1} matches none of 1 serial outcome(s)
(all 2 serial orders of 2 units); closest serial order main.1 -> main.2 differs at
items: 1 vs 2
```

The closest serial outcome is the one with the fewest differing leaf paths. Up to five
differing paths are shown.

- **Tier 0, exact:** JSON equality after the optional `normalize(outcome)`.
- **Tier 1/2, declared commutativity:** `fields={"log": "multiset", "tags": "set",
  "summary": len}` compares the field at a dotted path as a multiset, as a set, or by a
  normal form. `equivalent(a, b)` replaces equality altogether: it gets normalised
  outcomes, and the closest-outcome search still uses the diff.
- **Semantic tier (not built):** an LLM judge for free-text fields would only be an
  opt-in `equivalent=` hook supplied by the user. It would be asked in both argument
  orders and would only ever *widen* equivalence. tanglefuzz makes no model calls, and
  its verdicts would not be sound.

### Replay, shrink, repro

The violation is an ordinary checker result, so `explore(verify=True)` replays failures
and marks them deterministic. `shrink` keeps the violation kind while dropping
preemptions, and the reference set comes from the cache. The `repro` script passes
`outcome_check=True` when the schedule was found with it. `tests/test_serial.py`
covers all three.

## Soundness argument

Claim: if the reference set is *complete* (every serial order was run, the cell says
"all n! serial orders", and no unit had to be resumed), then every
`outcome-not-serializable` report is a real non-serializable outcome. No serial
execution of the units, under the same seed, produces it.

- A serial run under `Serial(order)` with unit-start gates executes the units' code
  segments one at a time in `order`. The start gate keeps a unit's pre-gate code from
  running at spawn. Stickiness keeps another unit from starting while the current one
  has pending work. A unit's own internal concurrency runs in FIFO order (see the
  limitations).
- Every run is a deterministic function of (seed, choices). The double-replay check of
  `explore` and the oracle's own stability check catch programs that are not.
- Membership is decided by exact comparison of normal forms. Declared commutativity
  only merges outcomes the user has stated are equivalent, so it can remove reports but
  never add one.
- Sharing one reference set across seeds is only done when no serial run consumed seeded
  randomness. In that case every serial run is identical under every seed.

The claim does not hold, and a report can be a false positive, when:

- **orders were sampled** (`n! > max_orders`): a missing order may produce the outcome.
  The message says "sampled";
- **units are not independent**: a unit that blocks on another cannot run alone. The
  reference then contains the forced interleavings, which makes the set larger. That
  can hide bugs, but every outcome in it is still one that a valid execution produces.
  The message counts these runs;
- **a unit is internally concurrent**, such as an agent with parallel tool calls in
  child tasks. The serial runs only use the FIFO order inside a unit. `intra_samples=k`
  adds k random intra-unit orders per serial order, and declared commutativity covers
  the rest;
- **the root works concurrently with explicit units**: unmarked code always runs first;
- **outcomes depend on state outside the run** (globals that survive between runs,
  wall-clock time not controlled by tanglefuzz). The stability check catches the case
  where the two discovery runs differ, but not all such cases.

The oracle is incomplete in the other direction too. A non-serializable *execution* whose
outcome happens to equal a serial outcome is not reported. The oracle only judges what
the program declares observable.

## Limitations

- **Cost is n!.** The core entries have 0 to 6 units, and the 6-unit
  `core-noisy-lost-update` needs 720 serial runs (about 3 s once, then cached). Above
  `max_orders` the set is sampled and soundness is lost. Units with disjoint footprints
  commute, so partial-order reduction over serial orders (DPOR-style) would cut
  this. It is not built.
- **Seed-dependent programs pay per seed.** Every framework adapter run draws `uuid4`
  values, so its reference set is recomputed for each explored schedule: up to
  `max_orders` serial runs per schedule.
- **Top-level tasks are the wrong units inside frameworks.** In LangGraph the "main.N"
  tasks are per-superstep node executions created by the runner, not agents. They are
  ordered by supersteps anyway, so most serial orders collapse to one outcome, and
  `tf.unit` marks are needed for meaningful units.
- **Nondeterministic outcomes** (timestamps, ids, model text) must be removed with
  `normalize` or `fields`. Otherwise they are reported as unstable or not serializable.
- **Intended order is not serializability.** A bug whose wrong outcome is the outcome
  of a valid serial order (tools committed in the opposite order, a crash before a
  checkpoint) cannot be found by this oracle. That is by design: the DSG, A6 and ledger
  checkers stay the primary oracles.
- Stress mode is supported (fixed: `run_stress` now passes the seed to `Env` and takes
  `outcome_check`). The serial reference is still computed under control. A stress run
  is sound against it only for what control pins in both: seeded `random`, `env.rng`
  and `uuid4` are seeded the same way, but `time.time()` is real in stress mode.
  Outcomes that depend on wall-clock time must be normalized away, or the report can be
  a false positive. Stress runs cannot be replayed, so such a report
  cannot be checked for stability.

## Results

### Core entries (AgentSCTBench, framework-free)

All 14 core programs declare an outcome (additive `env.outcome` / `env.observe` lines in
`bench/programs/core.py`). The oracle ran as the *only* check: no history checkers and
no invariants. POS, 10 explorations x 50 schedules
(`PYTHONPATH=. python -m bench.outcome_eval --only core- --seeds 10 --schedules 50`,
output in `bench/results/outcome-core.md`):

| entry | units | serial orders | distinct serial outcomes | oracle found | checkers found | twin FP |
|---|---|---|---|---|---|---|
| core-lost-update | 2 | 2/2 | 1 | 10/10 | 10/10 | 0/500 |
| core-read-skew | 2 | 2/2 | 1 | 10/10 | 10/10 | 0/500 |
| core-write-skew | 2 | 2/2 | 2 | 10/10 | 10/10 | 0/500 |
| core-refund-before-cancel | 2 | 2/2 | 2 | 0/10 | 10/10 | 0/500 |
| core-retry-double-charge | 0 | 1/1 | 1 | 0/10 | 10/10 | 0/500 |
| core-handoff-race | 2 | 2/2 | 2 | 10/10 | 10/10 | 0/500 |
| core-resume-duplication | 2 | 2/2 | 2 | 0/10 | 10/10 | 0/500 |
| core-long-plan-overdraw | 2 | 2/2 | 2 | 10/10 | 10/10 | 0/500 |
| core-stale-message-list | 2 | 2/2 | 2 | 10/10 | 10/10 | 0/500 |
| core-noisy-lost-update | 6 | 720/720 | 1 | 10/10 | 10/10 | 0/500 |
| core-approval-revoked | 2 | 2/2 | 2 | 10/10 | 10/10 | 0/500 |
| core-cancel-lost-effect | 3 | 6/6 | 2 | 10/10 | 10/10 | 0/500 |
| core-early-signal-fan-in | 3 | 6/6 | 1 | 10/10 | 10/10 | 0/500 |
| core-duplicate-memory | 2 | 2/2 | 1 | 10/10 | 10/10 | 0/500 |

The oracle alone found **11 of 14** core bugs, with **0 false positives in 7000 twin
schedules**. Every reference set was exhaustive. Only `core-early-signal-fan-in` needed
resumed units, because its join waits on the workers' events. The three misses are
expected:

- `refund-before-cancel`: both tool orders are serial orders. The bug is a violation of
  the *issued* order, which only A6 knows.
- `retry-double-charge`: a single agent with no concurrent units. The duplicate comes
  from its own timeout and retry.
- `resume-duplication`: the crash is modelled as a concurrent unit, and "crash, then
  resume" is itself a serial order.

The history checkers find all 14. This is not a claim that the oracle beats them on
these programs, which were written for the checkers and record all their state. The
point is that the oracle found the 11 serializability bugs **without using any of that
instrumentation**. `tests/test_serial.py::test_default_checkers_do_not_see_the_plain_lost_update`
shows the other side. A lost update on a plain dict, with only an LLM gate, is invisible
to the default checkers and is found by the oracle in the first schedule.

### Framework entries (derived outcome, exploratory)

The framework programs (`tests/adapters/*_programs.py`) were not edited. As an
experiment, `--derive` wraps each one to declare an outcome derived from its recorded
history: the last value per state key (non-JSON values by type name), the committed
tool names as a sorted list, and the persisted record ids. This outcome does use
instrumentation, so the experiment only shows how the oracle behaves on framework task
structure. It does not show what it finds without instrumentation. Settings: 2
explorations x 20 schedules, `max_orders=24` (references are per seed, see above),
POS. Output is in `bench/results/outcome-derived.md`.

| entry | units | serial orders run | distinct serial outcomes | resumed runs | oracle found | checkers found | twin FP | seconds |
|---|---|---|---|---|---|---|---|---|
| lg-toolnode-order | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | 0/40 | 29.3 |
| lg-toolnode-order-sync | 6 | 24/720 | 1 | 23 | 0/2 | 2/2 | no twin | 16.7 |
| lg-toolnode-order-latency | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 12.8 |
| lg-max-concurrency | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 7.4 |
| lg-command-messages | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | no twin | 9.3 |
| lg-parent-commands | 4 | 24/24 | 1 | 0 | 0/2 | 2/2 | no twin | 11.3 |
| lg-store-counter | 12 | 24/479001600 | 1 | 0 | 2/2 | 2/2 | 0/40 | 13.7 |
| lg-hitl-resume | 9 | 24/362880 | 1 | 23 | 2/2 | 2/2 | no twin | 11.9 |
| lg-sync-durability-order | 9 | 24/362880 | 1 | 24 | 0/2 | 2/2 | no twin | 9.3 |
| oa-tool-order | 19 | 24/121645100408832000 | 1 | 0 | 0/2 | 2/2 | 0/40 | 1.0 |
| oa-context-lost-update | 17 | 24/355687428096000 | 1 | 0 | 2/2 | 2/2 | 0/40 | 0.9 |
| oa-timeout-lost-effect | 5 | 24/120 | 1 | 0 | 0/2 | 2/2 | no twin | 0.4 |
| oa-shared-session | 3 | 6/6 | 1 | 0 | 0/2 | 2/2 | no twin | 0.4 |
| maf-tool-order | 3 | 6/6 | 1 | 0 | 0/2 | 2/2 | 0/40 | 0.4 |
| maf-superstep-counter | 4 | 24/24 | 1 | 0 | 2/2 | 2/2 | 0/40 | 4.4 |
| maf-stale-fan-in | 12 | 24/479001600 | 1 | 0 | 0/2 | 2/2 | 0/40 | 6.9 |
| adk-deleted-key | 6 | 24/720 | 1 | 24 | 2/2 | 2/2 | no twin | 7.0 |
| adk-scalar-merge | 6 | 24/720 | 1 | 24 | 0/2 | 2/2 | no twin | 7.5 |
| adk-abort-finished-call | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | no twin | 1.0 |
| adk-tool-order | 6 | 24/720 | 1 | 24 | 0/2 | 2/2 | no twin | 8.3 |
| adk-tool-counter | 6 | 24/720 | 1 | 24 | 2/2 | 2/2 | 0/40 | 13.5 |
| adk-parallel-agents | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | no twin | 1.5 |
| adk-workflow-join-loop | 8 | 24/40320 | 1 | 24 | 0/2 | 2/2 | 0/40 | 40.4 |
| mcp-progress-after-result | 2 | 2/2 | 1 | 2 | 0/2 | 2/2 | 0/40 | 3.0 |
| mcp-cancel-other-id | 3 | 6/6 | 1 | 6 | 0/2 | 2/2 | 0/40 | 0.5 |
| mcp-reused-id-http | 3 | 6/6 | 1 | 6 | 0/2 | 2/2 | 0/40 | 3.3 |
| mcp-tool-counter | 4 | 24/24 | 2 | 24 | 0/2 | 2/2 | 0/40 | 13.6 |
| mcp-tool-counter-client | 4 | 24/24 | 1 | 0 | 2/2 | 2/2 | 0/40 | 9.9 |
| mcp-progress-legacy-client | 3 | 6/6 | 1 | 6 | 0/2 | 2/2 | 0/40 | 7.9 |
| mem0-duplicate-add | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | 0/40 | 2.3 |
| mem0-duplicate-add-threads | 3 | 6/6 | 1 | 0 | 2/2 | 2/2 | no twin | 2.8 |
| mem0-partial-updates | 5 | 24/120 | 1 | 0 | 2/2 | 2/2 | 0/40 | 32.2 |
| mem0-partial-updates-threads | 3 | 6/6 | 1 | 0 | 2/2 | 2/2 | no twin | 6.3 |
| mem0-profile-lost-update | 5 | 24/120 | 2 | 0 | 2/2 | 2/2 | 0/40 | 44.7 |
| mem0-faiss-insert-swap | 3 | 6/6 | 2 | 0 | 2/2 | 2/2 | 0/40 | 9.4 |
| mem0-entity-upsert | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 7.3 |
| mem0-entity-remove | 20 | 24/2432902008176640000 | 1 | 0 | 2/2 | 2/2 | 0/40 | 60.8 |
| langmem-profile-lost-update | 2 | 2/2 | 1 | 0 | 2/2 | 2/2 | 0/40 | 7.5 |
| langmem-cold-start-duplicates | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 7.6 |
| langmem-delete-resurrected | 2 | 2/2 | 2 | 0 | 2/2 | 2/2 | 0/40 | 4.3 |

The oracle found **20 of 40** framework bugs. On the agent frameworks it found 8 of 23:
`lg-store-counter`, `lg-hitl-resume`, `oa-context-lost-update`, `maf-superstep-counter`,
`adk-deleted-key`, `adk-abort-finished-call`, `adk-tool-counter` and
`adk-parallel-agents`. On the memory stores it found all 11 (mem0 and LangMem lost
updates and duplicates change the stored memories, which the derived outcome includes),
and on MCP 1 of 6 (`mcp-tool-counter-client`). It flagged **0 of 960** twin schedules
(24 twins). The three CrewAI entries were skipped because CrewAI needs its own
environment. The misses are mostly tool-order (A6) bugs, whose wrong outcome is a valid
serial order, ordering bugs inside one superstep, and MCP protocol bugs, which change
messages rather than stored state. The same run also covered the 19 core entries with
derived outcomes (12 found) and reached 0 false positives over all 43 twins (1,720
schedules). Two things make these numbers weak:

1. The top-level tasks are framework-internal (per-superstep node and tool tasks, up to
   19 units), so the reference set was *sampled* (24 orders) for most entries.
2. Every reference set has one distinct outcome. Superstep barriers order the units
   anyway, and many runs had to resume blocked units.

A sampled set means a report is not guaranteed sound. The twins show no false positives
at this size, but the twin set is small (24 twins). Treat this as evidence that explicit
`tf.unit` marks (one per agent) are what framework programs need, not as a detection
rate. Cost was 0.4 to 61 s per entry, because `uuid4` use makes references per seed.

## Files

- `src/tanglefuzz/serial.py`: `Serial`, `unit`, `OutcomeOracle`, normal forms and diff.
- `src/tanglefuzz/explore.py`: `Env.outcome` / `Env.observe`, `Env.seed`,
  `explore(outcome_check=)`, `replay(outcome_check=)`, `with_outcome_check`.
- `src/tanglefuzz/cli.py`: `--outcome-check` on `run`, `replay` and `shrink`.
- `src/tanglefuzz/shrink.py`: repro scripts keep the outcome check.
- `src/tanglefuzz/stress.py`: `run_stress(outcome_check=)`.
- `bench/programs/core.py`: `env.outcome` / `env.observe` declarations (additive).
- `bench/outcome_eval.py`, `bench/results/outcome-*.md`: the evaluation.
