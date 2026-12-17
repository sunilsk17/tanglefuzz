# tanglefuzz

Finds concurrency bugs in multi-agent AI frameworks by exploring how agent steps interleave.

Multi-agent systems are concurrent programs: agents read and write shared state (graph
state, context objects, memory stores, files, external APIs) while LLM calls and tool
executions overlap. The resulting bugs depend on timing, so ordinary tests rarely see
them. tanglefuzz takes control of the order in which agent steps complete, explores many
orderings (randomized priority scheduling, partial-order reduction, coverage-guided
search), checks each run's history for anomalies such as lost updates, stale reads and
tool-effect reordering, and turns every failure into a deterministic, one-command replay.
It runs on stock framework releases with scripted models, so it needs no API keys.

## What it found

tanglefuzz reproduces 19 upstream issues on stock releases of LangGraph, the OpenAI
Agents SDK, Microsoft Agent Framework, Google ADK, CrewAI, the MCP Python SDK and mem0,
with scripted models and deterministic replay. Several of them never show up in the
default asyncio order: OpenAI Agents SDK #5327 (a finished tool call dropped from the
session), LangGraph #8039, ADK #7958 and #8011, MCP #3747 and mem0 #8252 appear in none
of the FIFO runs and are found only under controlled schedules. It also found new, not
yet reported problems in Google ADK and mem0.

See [docs/BUGS.md](docs/BUGS.md) for the list with programs and stock repros, and
[docs/FINDINGS.md](docs/FINDINGS.md) for everything else that was tried, including what
turned out to be clean or behaving as designed.

## Install

```bash
pip install tanglefuzz                    # core: no dependencies
pip install 'tanglefuzz[langgraph]'       # or openai-agents, agent-framework, adk, mcp,
                                          # memory (mem0 + FAISS), langmem, crewai
pip install 'tanglefuzz[all]'             # LangGraph, OpenAI Agents, Agent Framework, ADK, MCP
```

CrewAI needs `openai<3` and the OpenAI Agents SDK needs `openai>=3`, so install CrewAI in
its own environment (CrewAI also needs `mcp<2`, and mem0 a different protobuf). Python
3.11 or newer. The package is not on PyPI yet: install from a checkout with
`pip install '.[langgraph]'`.

## Quick start

A program is a function that takes an `Env`:

```python
import asyncio
import tanglefuzz as tf


async def lost_update(env: tf.Env) -> None:
    state = env.state("cart", {"items": 0})

    async def agent(name: str) -> None:
        with tf.transaction(name):
            items = await state.get("items")
            await tf.gate(tf.GateKind.LLM_DELIVER)  # the agent thinks
            await state.set("items", items + 1)

    await asyncio.gather(agent("a"), agent("b"))
    env.invariant(state.snapshot()["items"] == 2, "an item was lost")
```

```bash
uv run tanglefuzz run bench.programs.core:lost_update --schedules 50 --shrink
uv run tanglefuzz replay runs/failure-shrunk-0.json
uv run tanglefuzz repro runs/failure-shrunk-0.json -o repro.py
```

From Python, `tf.explore(program, strategy="pos", schedules=100)` returns a report with
the failing schedules. In pytest, mark a test and take the `tf_env` fixture:

```python
@pytest.mark.tanglefuzz(strategy="pos", schedules=50)
async def test_cart(tf_env): ...
```

A failing test prints the trace, saves the schedule under `.tanglefuzz/` and gives the
replay command.

## Features

- **Schedule control.** Agent steps (LLM replies, tool start and commit, state reads and
  writes, checkpoint writes, message routing) pass through gates. A custom event loop
  with virtual time waits until every task is parked, then a strategy picks which one
  goes next. Synchronous code (thread pools, locks, queues, `time.sleep`) runs under the
  same control in thread mode.
- **Search strategies.** FIFO (the stock asyncio order), random walk, PCT and POS (the
  default); `dpor` (Source-DPOR with sleep sets) skips schedules that only reorder
  independent steps and reports when the space is exhausted; `dfs` enumerates every
  interleaving; `cover` steers toward new reads-from pairs and races. Every report
  carries coverage. See [docs/features/search.md](docs/features/search.md).
- **History checkers.** Adya-style dependency-graph checks (G0, G1a/b/c, G-single, G2),
  stale reads, tool-effect reordering (A6), and an effect ledger that compares the
  effects tools committed with what was persisted (duplicate and lost effects).
- **Protocol oracles.** Approval integrity, budgets, tenant isolation, exactly-once
  request/response with final cancels, and opt-in session guarantees (`tf.session`,
  `tf.tenant`). See [docs/features/oracles.md](docs/features/oracles.md).
- **Outcome oracle.** `outcome_check=True` asks whether a run's declared outcome matches
  some serial execution of its units, which catches bugs on uninstrumented state. See
  [docs/features/outcome-oracle.md](docs/features/outcome-oracle.md).
- **Predict-then-confirm.** `tf.predict` (`tanglefuzz predict`) predicts races from one
  observed run and confirms each with a targeted replay. See
  [docs/features/predict.md](docs/features/predict.md).
- **Mutation analysis.** `tanglefuzz.mutate` injects concurrency faults (removed locks,
  split read-modify-writes, parallelized awaits, ...) into correct programs to measure
  which checkers notice them. See [docs/features/mutation.md](docs/features/mutation.md).
- **Replay and shrinking.** Every run is deterministic from its seed (`random`, `uuid4`,
  `time.time` and the clock are controlled). A failing schedule is saved, replayed to
  confirm it, shrunk to its fewest preemptions and turned into a single-file repro.
- **Adapters for stock frameworks.** LangGraph, the OpenAI Agents SDK, Microsoft Agent
  Framework, Google ADK, CrewAI, the MCP Python SDK, mem0 and LangMem. Adapters add
  scripted models and gates through public hooks (middleware, tool wrappers,
  checkpointer, store and session wrappers), with no forked code. See
  [docs/features/mcp-adapter.md](docs/features/mcp-adapter.md) and
  [docs/features/memory-adapter.md](docs/features/memory-adapter.md).

## Benchmark

`bench/` holds AgentSCTBench: 62 programs with known concurrency bugs (19 framework-free
patterns and 43 programs on LangGraph, the OpenAI Agents SDK, Agent Framework, Google
ADK, CrewAI, MCP, mem0 and LangMem), 44 of them with a fixed twin that must never fail.
`python -m bench.evaluate` compares the strategies; see [bench/README.md](bench/README.md)
and the results in [docs/EVALUATION.md](docs/EVALUATION.md).

## Documentation

- [docs/DESIGN.md](docs/DESIGN.md): architecture, gate kinds and the anomaly taxonomy.
- [docs/BUGS.md](docs/BUGS.md): reproduced upstream issues.
- [docs/FINDINGS.md](docs/FINDINGS.md): everything found or tried, per framework version.
- [docs/EVALUATION.md](docs/EVALUATION.md): strategy comparison, overhead, determinism.
- [docs/features/](docs/features/): search, oracles, outcome oracle, predict, mutation
  analysis, and the MCP and memory-store adapters.
- [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) (including the
  disclosure policy for framework bugs), [CHANGELOG.md](CHANGELOG.md).

## Repository layout

- `src/tanglefuzz/`: the package; `src/tanglefuzz/adapters/`: framework adapters.
- `tests/`: tests, including the framework corpus programs in `tests/adapters/`.
- `bench/`: AgentSCTBench and the evaluation scripts; results in `bench/results/`.
- `repros/`: stand-alone reproductions on stock frameworks, without tanglefuzz.
- `docs/`: design, findings, evaluation and feature notes.

## Development

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

## Licence

Apache License 2.0; see [LICENSE](LICENSE). Copyright 2026 Sunil Kumar.
