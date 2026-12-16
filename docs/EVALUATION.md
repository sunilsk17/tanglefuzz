# Evaluation

Runs from 16 Dec 2026 on one cloud container (Python 3.13, the framework versions
pinned in `pyproject.toml`, CrewAI in its own environment). All runs use scripted
models and virtual time; no API calls. Raw outputs are in `bench/results/`; the
benchmark is described in `bench/README.md`. Research questions follow SCOPE section 6.

## Setup

- **Benchmark:** AgentSCTBench, 30 bug programs (14 framework-free, 8 LangGraph,
  4 OpenAI Agents SDK, 3 Agent Framework, 1 CrewAI) and 22 fixed twins.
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
  ```

## RQ1: does it find real bugs?

Five upstream issues reproduce on stock releases (`docs/BUGS.md`): LangGraph #9676
(root cause #8115), #8517, #9556 and #7129, and OpenAI Agents SDK #5327 (fixed in
0.24.0). #5327 shows up in about half of POS and PCT schedules and in **0 of 60 FIFO
runs**, so an ordinary test run never sees it. #9676/#8115 needs thread mode and a race
point on `PregelLoop.checkpoint_pending_writes`; with them, the first FIFO schedule
re-runs a node, while the stock stress repro needs a 1 µs switch interval and still hits
only 34 of 2,000 runs. Further findings (Agent Framework stale fan-in and superstep
`State` semantics; OpenAI timeout and shared-session behaviour) are in triage in
`docs/FINDINGS.md`.

**Replay.** Every failing schedule of every entry was replayed (`bench.determinism`, POS,
50 schedules per entry): **998 of 998** replayed with the same trace and violation kinds
(981 in the default environment, 17 for CrewAI). The check also caught one
nondeterministic benchmark program while it was being built (a transaction named after
`id(task)`), which was fixed.

## RQ2: which strategy works best?

Full table: `bench/results/all.md`. Summary over all 30 entries:

| strategy | entries found | mean share of explorations that find the bug | mean schedules to first find | twin false positives |
|---|---|---|---|---|
| fifo | 21/30 | 70% | 1.0 | 0 / 22,000 |
| random | 29/30 | 97% | 1.5 | 0 / 22,000 |
| pct-d2 | 30/30 | 99% | 2.9 | 0 / 22,000 |
| pct-d3 | 30/30 | 100% | 2.2 | 0 / 22,000 |
| pos | 30/30 | 100% | 2.2 | 0 / 22,000 |

Observations:

1. **Stock scheduling misses 9 of 30 bugs**: every tool-effect reordering at equal
   latencies (LangGraph sync and async, OpenAI, Agent Framework, core), read skew,
   resume duplication, the early fan-in signal and the long-plan overdraw. This matches 2606.17182's
   report that reordering never appears at equal latencies: FIFO is exactly that case.
2. **Most framework bugs are shallow.** 7 entries fail on every schedule under every
   strategy, including FIFO (e.g. LangGraph #9556 and #7129, the Agent Framework fan-in).
   For 12 of the 16 framework entries every controlled strategy finds the bug within
   two schedules on average; the other four are user-level lost updates (store, run
   context, shared session, CrewAI Flow state) found within 1.4 to 5.5 schedules on average. Once a test controls
   the schedule at all, these need little search.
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
5. **No false positives.** 110,000 twin schedules across the five strategies produced
   no violation of any kind.
6. Random walk has the lowest mean time to first find on shallow bugs, as in other
   controlled-testing studies; POS is the most robust overall (found everything, never
   below 100% of explorations), which is why it is the default.

## PCT ablation: change points from observed schedule length

PCT draws its change points from the first *k* steps. With a fixed *k* = 100 (the
textbook bound, far above the 1 to 63 steps our runs take), most change points fall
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

All well under the SCOPE target of 5x for framework programs.

## Not done yet

- **RQ3** (schedule control versus stress testing with random latency jitter): only the
  anecdotal #9676 comparison above.
- **RQ5** (gate granularity, checker ablations, Elle cross-check).
- **RQ6** (do found bugs survive real LLMs): needs API keys and the owner's go-ahead.
- **RQ7** (task-outcome impact study): stretch goal.
- External validity runs over each framework's own examples and test suites.

## Threats to validity

- The benchmark is ours: small programs written to contain one bug each, and twins
  fixed by the obvious means (a lock, one call per turn, a fresh workflow). Real bugs
  can be deeper. The framework entries mirror upstream issues, but on scripted models.
- 1,000 schedules per cell are enough to rank the strategies on these entries; they do
  not give the probabilistic bounds PCT proves for arbitrary programs.
- Times are from a shared cloud container, single runs of each configuration; ratios
  are more reliable than absolute times.
