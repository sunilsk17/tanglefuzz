# Evaluation

All results come from runs between 16 and 21 Dec 2026 on one cloud container: 4 cores,
Python 3.13, the framework versions pinned in `pyproject.toml`, and CrewAI in its own
environment. Every run uses scripted models and virtual time, with no API calls. Raw
outputs are in `bench/results/`, and `bench/README.md` describes the benchmark.

The questions:

- **RQ1:** Does tanglefuzz reproduce real bugs, and replay them deterministically?
- **RQ2:** Which scheduling strategy finds bugs fastest?
- **RQ3:** Does schedule control beat stress testing?
- **RQ4:** What does a controlled run cost?
- **RQ5:** Which gate kinds are needed?

## Setup

- **Benchmark:** AgentSCTBench has 62 bug programs:
  - 19 framework-free;
  - 9 LangGraph, 4 OpenAI Agents SDK, 3 Agent Framework, 7 Google ADK and 3 CrewAI;
  - 6 MCP Python SDK, 8 mem0 and 3 LangMem.

  44 of the programs have a fixed twin.
- **Strategies:** `fifo` (stock asyncio order, the baseline), `random` (random walk),
  `pct-d2` and `pct-d3` (PCT with depth 2 and 3), `pos`, `dpor` (Source-DPOR with sleep
  sets) and `cover` (coverage-guided).
- **Budget:** per entry and strategy, 20 independent explorations (seeds) of up to 50
  schedules each. That is 1,000 schedules per cell, and the same for the twin. `dpor`
  stops early when it exhausts the schedule space.
- **Detection:** a schedule finds an entry's bug only if it shows one of that entry's
  violation kinds (`bench/registry.py`), not just any violation.
- **Commands:**

  ```sh
  PYTHONPATH=. uv run python -m bench.evaluate --seeds 20 --schedules 50 --json all.json
  # CrewAI entries in .venv-crewai (bench/README.md) with --json crewai.json; then
  PYTHONPATH=. uv run python -m bench.evaluate --merge all.json crewai.json \
      --markdown bench/results/all.md
  PYTHONPATH=. uv run python -m bench.determinism
  PYTHONPATH=. uv run python -m bench.stress_eval --json stress.json        # RQ3
  PYTHONPATH=. uv run python -m bench.overhead --runs 20                    # RQ4
  PYTHONPATH=. uv run python -m bench.evaluate --seeds 10 --schedules 50 --no-twins \
      --strategies pos@llm,pos@tools,pos@state,pos --json gates.json        # RQ5
  ```

## RQ1: does it find real bugs?

Nineteen upstream issues reproduce on stock releases (`docs/BUGS.md`):

- **LangGraph:**
  - #9676 (root cause #8115);
  - #8039 (only the ordering: crash injection found no wrong recovery);
  - #8517, #9556 and #7129.
- **OpenAI Agents SDK:** #5327, fixed in 0.24.0.
- **Agent Framework:** #9849.
- **Google ADK:**
  - #7661;
  - #7958 (closed upstream, still present in 2.16.1);
  - #8011 (a Workflow join across loop iterations; open).
- **CrewAI:**
  - #7332 (closed upstream, still present in 1.15.52);
  - #8667 (a failed async task leaves its sibling running; closed as not planned).
- **MCP Python SDK:**
  - #3747 (progress callbacks arrive after the result);
  - #3807 (a cancel hits another request);
  - #2655 (reused request ids over Streamable HTTP);
  - #2416 (a cancel racing completion stops the server; reproduced on 1.30.0, fixed in 2.x).
- **mem0:**
  - #6515 (duplicate memories from concurrent adds);
  - #8254 (lost partial updates);
  - #8252 (FAISS inserts swap ids).

Six of them appear in none of the FIFO runs: OpenAI #5327, LangGraph #8039, ADK #7958
and #8011, MCP #3747 and mem0 #8252. An ordinary test run never sees them. LangGraph
#9676/#8115 needs thread mode and a race point on `PregelLoop.checkpoint_pending_writes`.
With them, the first FIFO schedule re-runs a node. The stock stress repro hits 34 of
2,000 runs at a 1 µs switch interval.

Two findings are **new** and not yet reported (`docs/FINDINGS.md`):

- **ADK (A2):** parallel tool calls' state deltas are applied in call order, and only
  dict and list values are re-applied. So two serialized increments can be stored as 1.
- **mem0 (ME4):** concurrent `update()` of one memory on FAISS crashes with a
  `ValueError`.

Both are confirmed on stock releases. More findings are still in triage:

- Agent Framework superstep `State` semantics;
- OpenAI timeout and shared-session behaviour.

**Replay.** Every failing schedule of every entry was replayed (`bench.determinism`, POS,
50 schedules per entry). **1,820 of 1,820** replayed with the same trace and violation
kinds: 1,725 in the default environment and 95 for CrewAI
(`bench/results/determinism.txt`). While the benchmark was being built, this check also
caught one nondeterministic benchmark program: it named a transaction after `id(task)`.
That program was fixed.

## RQ2: which strategy works best?

The full table is in `bench/results/all.md`. Summary over all 62 entries:

| strategy | entries found | mean share of explorations that find the bug | mean schedules to first find | twin false positives |
|---|---|---|---|---|
| fifo | 43/62 | 69% | 1.0 | 0 / 44,000 |
| random | 61/62 | 98% | 1.8 | 0 / 44,000 |
| pct-d2 | 61/62 | 98% | 3.4 | 0 / 44,000 |
| pct-d3 | 62/62 | 100% | 2.9 | 0 / 44,000 |
| pos | 62/62 | 100% | 2.4 | 0 / 44,000 |
| dpor | 62/62 | 97% | 2.1 | 0 / 12,560 |
| cover | 62/62 | 100% | 2.5 | 0 / 44,000 |

Observations:

1. **Stock scheduling misses 19 of 62 bugs:**
   - tool-effect reordering at equal latencies (LangGraph sync and async, OpenAI, Agent
     Framework, ADK);
   - LangGraph #8039, ADK #7958 and #8011, the ADK scalar merge, MCP #3747 (both client
     variants) and mem0 #8252;
   - seven core patterns: read skew, refund before cancel, resume duplication, the
     long-plan overdraw, the early fan-in signal, the session-cache regression and the
     cancel race.

   arXiv 2606.17182 reports that reordering never appears at equal latencies. FIFO is
   exactly that case.
2. **Most framework bugs are shallow.** Many entries fail on every schedule under every
   strategy, FIFO included: LangGraph #9556 and #7129, Agent Framework #9849, CrewAI
   #7332, MCP #3807 and others. Most of the rest are found within one to four schedules.
   Once a test controls the schedule at all, these need little search.
3. **Some entries separate the strategies:**
   - *`core-long-plan-overdraw`* needs one agent's whole 12-step plan to run inside
     another agent's think step. Random walk never finds it in 1,000 schedules. PCT,
     POS and dpor find it in 95 to 100% of explorations, after 11 to 13 schedules on
     average; `cover` finds it in 85%. This is the depth-bounded bug PCT is designed
     for: one change point at the right step.
   - *`core-session-cache-regression`*: PCT-d2 never finds it and PCT-d3 finds it in 85%
     of explorations (14.6 schedules). Random, POS, dpor and cover find it every time.
4. **Noise hurts PCT, not POS.** `core-noisy-lost-update` adds four unrelated agents.
   - PCT-d2 finds the lost update in 80% of explorations (17.2 schedules on average) and
     PCT-d3 in 100% (6.5).
   - POS and random find it within two schedules. POS re-randomises only events that
     race with the one it ran, so unrelated agents do not dilute it.
5. **dpor** finds every entry and, among the strategies that do, needs the fewest
   schedules to the first find on average. On six entries it finds the bug in only 35 to 90% of explorations:
   - When the first schedule misses, its depth-first backtracking stays near the end of
     the run and does not reach the early choice within 50 schedules. Every one of these
     cells ran the full budget; none exhausted the space.
   - Its strength is pruning: it proves small independent programs clean outright
     (`docs/features/search.md`).
6. **cover** matches POS and has higher per-schedule hit rates on state races, because
   it replays and flips known races.
7. **No false positives.** No twin schedule, under any strategy, produced a violation of
   any kind. Building the ADK twin showed why twins must be checked against the
   framework too: a lock around the tool body does not fix the counter, because ADK's
   merge loses the update anyway. That became finding A2, and the twin uses per-call
   keys.
8. **POS is the default.** Random walk has the lowest mean time to first find on shallow
   bugs, as in other controlled-testing studies. POS is the most robust overall: it found
   everything and never dropped below 100% of explorations.

## PCT ablation: change points from observed schedule length

PCT draws its change points from the first *k* steps. With a fixed *k* = 100 (the
textbook bound, far above the 1 to 63 steps these runs take), most change points fall
after the run ends. PCT then degenerates to running agents one after another.

tanglefuzz sets *k* to the longest schedule seen so far in the exploration (10 before
the first), as the PCT paper suggests. Results on the first 14 core entries
(`bench/results/pct-ablation.md`):

| strategy | mean share of explorations that find the bug | mean schedules to first find |
|---|---|---|
| pct-d2, observed *k* | 99% | 4.3 |
| pct-d2, *k* = 100 | 64% | 11.4 |
| pct-d3, observed *k* | 100% | 2.9 |
| pct-d3, *k* = 100 | 83% | 11.5 |

## RQ3: does schedule control beat stress testing?

**The baseline** is stress mode (`tanglefuzz.stress`, `bench/results/stress.md`):

- The program runs on the stock asyncio loop (or real threads), and each gate becomes a
  random delay of up to 1 ms. This gives many runs with jittered latencies.
- The baseline is **stronger than plain stress testing**, because its delays sit at the
  same agent-step boundaries that tanglefuzz controls. Without them, equal latencies
  give the stock order: the FIFO column (43/62).
- Stress mode gets 200 runs per entry. The eight entries that wait on real time get 20.

| | entries found | misses | runs or schedules to find a bug | replayable |
|---|---|---|---|---|
| stress mode (1 ms jitter at gates) | 57/62 | long-plan overdraw, ADK #7958 and #8011, MCP #3747 (both clients) | 1 to 140 runs | no |
| POS (controlled) | 62/62 | none | 2.4 schedules on average | yes, every failure |

- **Shallow bugs:** jitter at the right points finds most of them, often with a higher
  hit rate per run than POS. It keeps the stock order's lost updates, which FIFO hits
  every time.
- **Specific preemptions:** stress mode misses bugs that need one particular preemption:
  - the long-plan overdraw (0/200; POS 7% of schedules);
  - ADK #7958, where the abort must land between one tool's commit and its sibling's
    completion (0/200; POS 34%);
  - ADK #8011, where iteration 1's slow branch must finish after the loop restart
    (0/200; POS 34%);
  - MCP #3747, where a progress callback must run after `call_tool()` returns (0/20 for
    each client; POS 57 to 59%).

  Read skew and the early fan-in signal show up in 2 and 1 runs of 200, against 31% and
  53% of POS schedules.
- **Cost:** real waits make stress runs as slow as the program:
  - 100 to 120 s for 20 runs of the retry, latency and timeout entries;
  - about 600 s for 20 runs of each MCP entry that waits 30 s for an answer the bug never
    sends.

  Virtual time runs these in milliseconds.
- **No replay:** a stress failure is a one-off. It cannot be replayed or shrunk, and a
  fixed bug cannot be shown fixed on the same schedule.

## RQ4: what does it cost?

`bench/results/overhead.md` compares the median wall time of one controlled POS
schedule, with all checks, against a stock run of the same program (gates are no-ops
outside a run). Each is measured over 20 runs.

51 entries are measured. Entries whose stock run waits on real time are left out,
because virtual time would make the ratio meaningless; so are the CrewAI entries, which
need their own environment. A stock run that crashes with its own bug still counts.

| entries | controlled vs stock | notes |
|---|---|---|
| framework-free | 1.8x to 7.3x | Runs of under 0.2 ms, about 10 µs per scheduling step; the 38- and 51-step entries cost the most. |
| agent frameworks | 0.6x to 2.5x, median 1.1x | See below. |
| MCP | 1.2x to 1.3x | |
| memory stores (mem0, LangMem) | 0.3x to 1.0x | Faster under control; see below. |
| all 51 | median 1.1x | |

- **Agent frameworks:** the framework's own work (graph compilation, message conversion)
  dominates. LangGraph's HITL entry costs 2.3x with 63 scheduling steps. The 0.6x for
  `oa-shared-session` is the stock run trying to export traces, which tanglefuzz
  disables.
- **Memory stores:** the controlled run is *faster*. The stock run hands every embedding
  and FAISS call to a worker thread through `asyncio.to_thread` and waits for the
  wake-up, while tanglefuzz runs that work on the loop thread behind a gate.
- **Throughput:** about 30 to 550 framework schedules per second on one core.

The framework programs stay well under the 5x overhead target.

## RQ5: which gates matter?

POS ran with only some gate kinds kept as scheduling points (`tf.only_gates`); the rest
still record. Each cell is 10 explorations × 50 schedules on the 59 entries of the
default environment (`bench/results/gates.md`):

| gates kept | entries found | lost compared with all gates |
|---|---|---|
| LLM replies only | 41/59 | every tool reordering, read skew, resume and cancel bugs, the session-cache regression, refund before cancel, LangGraph #8517, #9676 and #8039, ADK scalar merge, the OpenAI run-context lost update, mem0 threaded partial updates and #8252 |
| + tool start/commit | 48/59 | read skew, resume and cancel bugs, the session-cache regression, LangGraph #8517, #9676 and #8039, the OpenAI run-context lost update, mem0 threaded partial updates and #8252 |
| + state reads/writes | 53/59 | resume duplication, both cancel bugs, LangGraph #8517 and #8039, the OpenAI run-context lost update |
| all (+ persistence, route, thread) | 59/59 | none |

Each kind of gate is needed by some bug:

- **tool gates:** reordering;
- **state gates:** read skew, the race-point bugs and the FAISS id swap;
- **persistence gates:** resume and durability-order bugs;
- **route gates:** where the interleaving happens inside a tool body.

Coarser gating also makes some programs fail on every schedule, because fewer choice
points leave the stock order. So "found" at a coarse level can just be FIFO's answer.

## Search, oracles and analyses

The feature notes in `docs/features/` give the detailed results for:

- **Search** (`search.md`): `dpor`'s soundness fix found by the benchmark. A step that
  cancels a pending event was not backtracked to, so `dpor` pruned the ADK #7958 abort
  race. It is now fixed by the disabling rule and a regression test.
- **Protocol oracles** (`oracles.md`): they name the violated property where the older
  checkers saw nothing (approval, read-your-writes and cancel bugs) or only a generic
  cycle (budget, tenant). They are silent on every twin.
- **Outcome oracle** (`outcome-oracle.md`):
  - *Core entries:* alone, it finds 11 of the 14 core bugs that declare an outcome,
    with 0 false positives in 7,000 twin schedules. The 3 misses are bugs whose wrong
    outcome is itself a serial outcome (tool order, a single-agent retry, a crash before
    a checkpoint).
  - *Framework entries:* with outcomes derived from history and sampled serial sets, it
    finds 20 of 40, including all 11 memory-store bugs, with 0 false positives in 960
    twin schedules.
- **Predict-then-confirm** (`predict.md`): from one FIFO run it confirms 56 of the 59
  default-environment bugs, including 18 of the 19 that FIFO misses, with 1.8 replays
  on average (median 1). On the FIFO misses it needs 2.8 replays against 2.3 POS
  schedules, so its value is the targeted report, not speed. It reports no harmful race
  on any of the 43 twins.
- **Mutation analysis** (`mutation.md`): 100 race-injecting mutants of the fixed twins
  give 46 killed, 3 survived, 50 equivalent and 1 invalid, a mutation score of 94%.

## Not evaluated

- **Real models:** whether the found bugs also show up with real LLMs. Every result here
  comes from scripted models.
- **Task outcomes:** the bugs' effect on task outcomes in end-to-end agent applications.
- **Elle:** a cross-check of the dependency-graph checker against Elle.
- **Upstream suites:** external validity runs over each framework's own examples and
  test suites.

## Threats to validity

- **Benchmark design:** the benchmark was written for this project. Its programs are
  small, written to contain one bug each, and the twins are fixed by the obvious means
  (a lock, one call per turn, a fresh workflow). Real bugs can be deeper. The framework
  entries mirror upstream issues, but on scripted models.
- **Budget:** 1,000 schedules per cell are enough to rank the strategies on these
  entries. They do not give the probabilistic bounds PCT proves for arbitrary programs.
- **Transactions:** each task or thread is one transaction unless the program names
  transactions. Where a framework hands state between a thread and the workers it waits
  on, that reads as a G1c cycle that is not a real anomaly. This happened once, on
  CrewAI's agent executor state (FINDINGS C4). The twins did not catch it, because the
  cycle was counted as part of the #7332 entry. The adapter now leaves that state
  untracked.
- **Timing:** times come from a shared cloud container, with single runs of each
  configuration. Ratios are more reliable than absolute times.
