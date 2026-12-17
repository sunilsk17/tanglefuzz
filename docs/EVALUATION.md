# Evaluation

Runs from 16 Dec 2026 (ADK, #8039 and CrewAI #7332 entries, RQ3 and RQ5 added later the same day) on one cloud container (Python 3.13, the framework versions
pinned in `pyproject.toml`, CrewAI in its own environment). All runs use scripted
models and virtual time; no API calls. Raw outputs are in `bench/results/`; the
benchmark is described in `bench/README.md`. The research questions are numbered RQ1 to RQ7.

## Setup

- **Benchmark:** AgentSCTBench, 40 bug programs (14 framework-free, 9 LangGraph,
  4 OpenAI Agents SDK, 3 Agent Framework, 7 Google ADK, 3 CrewAI) and 24 fixed twins.
- **Strategies:** `fifo` (stock asyncio order, the baseline), `random` (random walk),
  `pct-d2`, `pct-d3` (PCT, depth 2 and 3) and `pos`.
- **Budget:** per entry and strategy, 20 independent explorations (seeds) of 50
  schedules each: 1,000 schedules per cell, the same for the twin.
- **Detection:** a schedule finds an entry's bug only if it shows one of that entry's
  violation kinds (`bench/registry.py`), not just any violation.
- **Commands:**

  ```sh
  PYTHONPATH=. uv run python -m bench.evaluate --seeds 20 --schedules 50 --json main.json
  # CrewAI entry in .venv-crewai (bench/README.md); then
  PYTHONPATH=. uv run python -m bench.evaluate --merge main.json crewai.json \
      --markdown bench/results/all.md
  PYTHONPATH=. uv run python -m bench.overhead --runs 20
  PYTHONPATH=. uv run python -m bench.determinism
  PYTHONPATH=. uv run python -m bench.stress_eval --json stress.json        # RQ3
  PYTHONPATH=. uv run python -m bench.evaluate --seeds 10 --schedules 50 --no-twins \
      --strategies pos@llm,pos@tools,pos@state,pos --json gates.json        # RQ5
  ```

## RQ1: does it find real bugs?

Twelve upstream issues reproduce on stock releases (`docs/BUGS.md`):

- **LangGraph:** #9676 (root cause #8115), #8039 (ordering only; crash injection found no wrong recovery), #8517, #9556, #7129.
- **OpenAI Agents SDK:** #5327, fixed in 0.24.0.
- **Agent Framework:** #9849.
- **Google ADK:** #7661, #7958 (closed upstream, still present in 2.16.1), and #8011 (Workflow join across loop iterations; open).
- **CrewAI:** #7332 (closed upstream, still present in 1.15.52 and the latest dev build), and #8667 (a failed async task leaves its sibling running; closed as not planned).

Four of them appear in none of the FIFO runs: OpenAI #5327, LangGraph #8039, ADK
#7958 and ADK #8011 (0 of 30 to 60 FIFO runs each, 0 of 1,000 for #8011), so an ordinary test run never sees them. LangGraph
#9676/#8115 needs thread mode and a race point on
`PregelLoop.checkpoint_pending_writes`; with them, the first FIFO schedule re-runs a
node, while the stock stress repro hits 34 of 2,000 runs at a 1 µs switch interval.

One finding is **new**: ADK applies parallel tool calls' state deltas in call order and
re-applies only dict and list values, so two serialized increments can be stored as 1
(FINDINGS A2, confirmed on stock ADK, not reported). Further findings in triage:
Agent Framework superstep `State` semantics, OpenAI timeout and shared-session
behaviour (`docs/FINDINGS.md`).

**Replay.** Every failing schedule of every entry was replayed (`bench.determinism`, POS,
50 schedules per entry): **1,314 of 1,314** replayed with the same trace and violation
kinds (1,219 in the default environment, 95 for CrewAI). While the benchmark was being
built, the check also caught one nondeterministic benchmark program (a transaction
named after `id(task)`), which was fixed.

## RQ2: which strategy works best?

Full table: `bench/results/all.md`. Summary over all 40 entries:

| strategy | entries found | mean share of explorations that find the bug | mean schedules to first find | twin false positives |
|---|---|---|---|---|
| fifo | 26/40 | 65% | 1.0 | 0 / 24,000 |
| random | 39/40 | 98% | 1.6 | 0 / 24,000 |
| pct-d2 | 40/40 | 100% | 2.9 | 0 / 24,000 |
| pct-d3 | 40/40 | 100% | 2.2 | 0 / 24,000 |
| pos | 40/40 | 100% | 2.1 | 0 / 24,000 |

Observations:

1. **Stock scheduling misses 14 of 40 bugs**: every tool-effect reordering at equal
   latencies (LangGraph sync and async, OpenAI, Agent Framework, ADK, core), LangGraph
   #8039, ADK #7958, #8011 and the scalar-merge finding, read skew, resume duplication, the
   early fan-in signal and the long-plan overdraw. This matches 2606.17182's
   report that reordering never appears at equal latencies: FIFO is exactly that case.
2. **Most framework bugs are shallow.** Several entries fail on every schedule under
   every strategy, FIFO included (e.g. LangGraph #9556 and #7129, Agent Framework #9849,
   CrewAI #7332). Of the first 16 framework entries, 12 are found by every controlled
   strategy within two schedules on average, and the other four are user-level lost
   updates found within 1.4 to 5.5. The ADK entries are similar (1.1 to 3.6), except the
   ParallelAgent counter, where PCT-d2 needs 10.5 schedules on average. Once a test
   controls the schedule at all, these need little search.
3. **One entry separates the strategies:** `core-long-plan-overdraw` needs the whole
   12-step plan of one agent to run inside another agent's think step. Random walk never
   finds it in 1,000 schedules; PCT and POS find it in 95 to 100% of explorations,
   after 11 to 13 schedules on average. This is the depth-bounded bug PCT is designed
   for: one change point at the right step.
4. **Noise hurts PCT, not POS.** `core-noisy-lost-update` adds four unrelated agents.
   PCT-d2 finds the lost update in 80% of explorations (17 schedules on average),
   PCT-d3 in 100% (6.5); POS and random find it within two schedules. POS
   re-randomises only events that race with the one it ran, so unrelated agents do not
   dilute it.
5. **No false positives.** 120,000 twin schedules across the five strategies produced
   no violation of any kind. (Building the ADK twin showed why twins must be checked
   against the framework too: a lock around the tool body does not fix the counter,
   because ADK's merge loses the update anyway. That became finding A2, and the twin
   uses per-call keys.)
6. Random walk has the lowest mean time to first find on shallow bugs, as in other
   controlled-testing studies; POS is the most robust overall (found everything, never
   below 100% of explorations), which is why it is the default.

## PCT ablation: change points from observed schedule length

PCT draws its change points from the first *k* steps. With a fixed *k* = 100 (the
textbook bound, far above the 1 to 63 steps these runs take), most change points fall
after the run ends and PCT degenerates to running agents one after another. tanglefuzz
now sets *k* to the longest schedule seen so far in the exploration (10 before the
first), as the PCT paper suggests. On the 14 core entries (`bench/results/pct-ablation.md`):

| strategy | mean share of explorations that find the bug | mean schedules to first find |
|---|---|---|
| pct-d2, observed *k* | 99% | 4.3 |
| pct-d2, *k* = 100 | 64% | 11.4 |
| pct-d3, observed *k* | 100% | 2.9 |
| pct-d3, *k* = 100 | 83% | 11.5 |

## RQ4: what does it cost?

`bench/results/overhead.md`: median wall time of one controlled POS schedule with all
checks, against a stock run of the same program (gates are no-ops outside a run), 20
runs each. Entries whose stock run sleeps on real time are left out, because virtual
time would make the ratio meaningless (the retry, latency and timeout entries).

- Framework entries: 0.6x to 2.1x, median about 1.0x. A framework's own work (graph
  compilation, message conversion) dominates; LangGraph's HITL entry costs 2.1x with 63
  scheduling steps, the sync ToolNode 1.4x. The 0.6x for `oa-shared-session` is the
  stock run trying to export traces, which tanglefuzz disables.
- Framework-free entries: 1.9x to 7.1x on runs of under 0.1 ms, i.e. about 10 µs per
  scheduling step, highest for the 38- and 51-step entries.
- Throughput: about 75 to 500 framework schedules per second on one core.

All well under the 5x overhead target set for framework programs.

## RQ3: does schedule control beat stress testing?

Baseline: stress mode (`tanglefuzz.stress`, `bench/results/stress.md`). The program
runs on the stock asyncio loop (or real threads), and each gate becomes a random delay
of up to 1 ms: many runs with jittered latencies. This baseline is **stronger than plain
stress testing**, because its delays sit at the same agent-step boundaries that
tanglefuzz controls. Without them, equal latencies give the stock order, which is the
FIFO column (26/40). Stress mode gets 200 runs per entry; the three entries that sleep
on real time get 20.

| | entries found | misses | needs to find a bug | replayable |
|---|---|---|---|---|
| stress mode (1 ms jitter at gates) | 37/40 | long-plan overdraw; ADK #7958 and #8011 (0/200 each) | 1 to 140 runs | no |
| POS (controlled) | 40/40 | none | 2.1 schedules on average | yes, every failure |

- Jitter at the right points finds most shallow bugs, often more often per run than
  POS (it keeps the stock order's lost updates, which FIFO hits every time).
- It misses what needs a specific preemption: the long-plan overdraw (0/200) and ADK
  #7958, where the abort must land between one tool's commit and its sibling's
  completion (0/200; POS finds it in about one schedule in three), and ADK #8011, where
  iteration 1's slow branch must finish after the loop restart (0/200; POS 34% of
  schedules). Read skew and the early fan-in
  signal appear in 1 or 2 runs of 200, against 31 to 53% of POS schedules.
- Cost: real sleeps make stress runs as slow as the program (100 to 120 s for 20 runs
  of the retry, latency and timeout entries; virtual time runs them in milliseconds).
- A stress failure is a one-off: it cannot be replayed or shrunk, and a fixed bug
  cannot be shown fixed on the same schedule.

## RQ5: which gates matter?

POS with only some gate kinds kept as scheduling points (`tf.only_gates`; the rest
still record), 10 explorations x 50 schedules (`bench/results/gates.md`):

| gates kept | entries found | lost compared with all gates |
|---|---|---|
| LLM replies only | 25/40 | every tool reordering, read skew, resume and cancel bugs, LangGraph #8517, #9676 and #8039, ADK scalar merge, run-context and CrewAI lost updates |
| + tool start/commit | 32/40 | read skew, resume and cancel bugs, LangGraph #8517, #9676 and #8039, run-context and CrewAI lost updates |
| + state reads/writes | 35/40 | resume duplication, cancel before save, LangGraph #8517 and #8039, run-context lost update |
| all (+ persistence, route) | 40/40 | none |

Each kind of gate is needed by some bug: tool gates for reordering, state gates for
read skew and the race-point bugs, persistence gates for resume and durability-order
bugs, route gates where the interleaving happens inside a tool body. Coarser gating also
makes some programs fail on every schedule (fewer choice points leave the stock
order), so "found" at a coarse level can just be FIFO's answer.

## Extension 2: search, oracles and two new adapters

The benchmark grew to 55 entries (37 with a twin): 5 core protocol-oracle pairs
(approval race, budget overdraw by fan-out, cross-tenant leak, read-your-writes
regression, cancel racing completion), 4 MCP and 6 mem0 entries. 3 explorations x 50
schedules per cell, all strategies (`bench/results/extension2.md`; CrewAI in its own
environment):

| strategy | entries found (52 + 3 CrewAI) | mean schedules to first find | twin false positives |
|---|---|---|---|
| fifo | 34 + 1 | 1.0 | 0/5400 |
| random | 51 + 3 | 1.7 | 0/5400 |
| pct-d3 | 52 + 3 | 2.6 | 0/5400 |
| pos | 52 + 3 | 2.4 | 0/5400 |
| dpor | 52 + 3 | 1.9 | 0/5400 |
| cover | 52 + 3 | 2.4 | 0/5400 |

- **dpor** finds every entry and needs the fewest schedules on average. Its per-schedule
  hit rates are low by design (one schedule per equivalence class) and it is
  deterministic, so its seeds repeat. On independent steps it prunes hard (1 of 6
  schedules for two agents on separate keys, 184 of 1,080 on the fan-in) and it proves
  13 of the 14 older core twins clean outright. LLM and tool steps are treated as
  dependent on everything, so framework programs get little reduction. The merged run
  found a soundness gap: a step that cancels a pending event was not backtracked to, so
  `dpor` pruned the ADK #7958 abort race. Fixed with the disabling rule and a
  regression test (`docs/features/search.md`).
- **cover** matches POS and has higher hit rates on state races (replaying and
  flipping known races).
- **Protocol oracles** name the violated property where the older checkers saw nothing
  (approval, read-your-writes and cancel bugs) or only a generic cycle (budget, tenant).
  They are silent on all older programs and twins (`docs/features/oracles.md`).
- **Outcome oracle alone** finds 11 of the 14 older core bugs with 0 twin false
  positives. The 3 misses are bugs whose wrong outcome is itself a serial outcome
  (tool order, a single-agent retry, a crash before a checkpoint). On framework
  programs with outcomes derived from history and sampled serial sets it finds 8 of 23,
  which is weak; real use needs explicit `tf.unit` marks
  (`docs/features/outcome-oracle.md`).

## Not done yet

- **RQ6** (do found bugs survive real LLMs): not run. Every
  result here comes from scripted models.
- **RQ7** (task-outcome impact study): stretch goal.
- Elle cross-check of the dependency-graph checker; external validity runs over each
  framework's own examples and test suites.

## Threats to validity

- The benchmark was written for this project: small programs written to contain one bug each, and twins
  fixed by the obvious means (a lock, one call per turn, a fresh workflow). Real bugs
  can be deeper. The framework entries mirror upstream issues, but on scripted models.
- 1,000 schedules per cell are enough to rank the strategies on these entries; they do
  not give the probabilistic bounds PCT proves for arbitrary programs.
- Each task or thread is one transaction unless the program names transactions. Where a
  framework hands state between a thread and the workers it waits on, that reads as a
  G1c cycle that is not a real anomaly. This happened once, on CrewAI's agent executor
  state (FINDINGS C4); the twins did not catch it because the cycle was counted as
  part of the #7332 entry. The adapter now leaves that state untracked.
- Times are from a shared cloud container, single runs of each configuration; ratios
  are more reliable than absolute times.
