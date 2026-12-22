# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0] - 2026-12-22

First public version.

### Added

- **Schedule control.** A custom asyncio event loop with virtual time parks every task at
  gates (LLM replies, tool start and commit, state reads and writes, checkpoint writes)
  and lets a strategy pick which task runs next: FIFO, random walk, PCT or POS. Thread
  mode runs synchronous code (thread pools, locks, queues, `time.sleep`) under the same
  control. `random`, `uuid4`, `time.time` and the clock are controlled, so every run is
  deterministic from its seed.
- **Search.** `dpor` (Source-DPOR with sleep sets over gate footprints) skips schedules
  that only reorder independent steps and reports when the space is exhausted; `dfs`
  enumerates every interleaving; `cover` is coverage-guided search over reads-from pairs
  and races. Reports carry coverage.
- **History checkers.** Adya-style dependency-graph checks (G0, G1a/b/c, G-single, G2),
  stale reads, tool-effect reordering (A6) and an effect ledger for duplicate and lost
  effects.
- **Protocol oracles.** Approval integrity, budgets, tenant isolation and exactly-once
  request/response with cancel finality; opt-in session guarantees (`tf.session`,
  `tf.tenant`).
- **Outcome-serializability oracle** (`outcome_check=True`, `--outcome-check`,
  `env.outcome`, `tf.unit`): checks that a run's declared outcome matches some serial
  execution of its units, which catches bugs on uninstrumented state.
- **Predict-then-confirm** (`tf.predict`, `tanglefuzz predict`): predicts races from one
  observed run and confirms each with a targeted replay.
- **Stress mode** (`tanglefuzz.stress`) as a baseline, and gate-granularity selection
  (`tf.only_gates`).
- **Concurrency mutation analysis** (`tanglefuzz.mutate`, `bench/mutation.py`).
- **Replay and shrinking.** Failing schedules are saved, replayed to confirm that they
  are deterministic, shrunk to their fewest preemptions and turned into single-file
  repros. CLI commands: `run`, `replay`, `shrink`, `repro`, `predict`.
- **pytest plugin.** The `tanglefuzz` marker and the `tf_env` fixture; a failing test
  prints the trace and the replay command.
- **Adapters** for stock releases of LangGraph, the OpenAI Agents SDK, Microsoft Agent
  Framework, Google ADK, CrewAI, the MCP Python SDK, mem0 and LangMem, through public
  hooks only.
- **AgentSCTBench**: 62 programs with known concurrency bugs (19 framework-free, the rest
  on the frameworks above), 44 with fixed twins, and the scripts that compare the
  strategies.
- **Stock reproductions** in `repros/`: stand-alone scripts that show the upstream bugs on
  unmodified framework releases, without tanglefuzz.
- **Documentation**: design (`docs/DESIGN.md`), findings and reproduced upstream bugs
  (`docs/FINDINGS.md`, `docs/BUGS.md`), the strategy evaluation (`docs/EVALUATION.md`)
  and feature notes (`docs/features/`).

[0.1.0]: https://github.com/sunilsk17/tanglefuzz/releases/tag/v0.1.0
