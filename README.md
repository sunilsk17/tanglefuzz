# tanglefuzz

Finds concurrency bugs in multi-agent AI frameworks by exploring how agent steps interleave.

Multi-agent systems are concurrent programs: agents read and write shared state (graph state, context objects, memory stores, files, external APIs) while LLM calls and tool executions overlap. tanglefuzz takes control of the order in which those steps complete, explores many orderings (systematically and with randomized priority scheduling), and checks each run's history for anomalies such as lost updates, stale reads and tool-effect reordering.

**Status:** milestones M1 to M5 are built: the controller (asyncio and thread mode),
history checkers, replay, shrinking, a pytest plugin, adapters for five frameworks, and
the AgentSCTBench benchmark with its evaluation. A second extension added
partial-order-reduced and coverage-guided search, protocol oracles, an
outcome-serializability oracle, and adapters for the MCP Python SDK and mem0 memory
stores (`docs/features/`). See [`docs/STATUS.md`](docs/STATUS.md)
for the checklist, [`docs/FINDINGS.md`](docs/FINDINGS.md) for everything found so far,
[`docs/BUGS.md`](docs/BUGS.md) for reproduced upstream issues and
[`docs/EVALUATION.md`](docs/EVALUATION.md) for the strategy comparison. Nothing has been
reported upstream yet.

## What it does

- **Controls the schedule.** Agent steps (LLM replies, tool start and commit, state
  reads and writes, checkpoint writes) pass through gates. A custom event loop with
  virtual time waits until every task is parked, then a strategy picks which one goes
  next: FIFO (stock asyncio order), random walk, PCT or POS. Synchronous code (thread
  pools, locks, queues, `time.sleep`) runs under the same control in thread mode.
- **Searches smartly.** `dpor` (Source-DPOR with sleep sets over gate footprints) skips
  schedules that only reorder independent steps and reports when the space is exhausted;
  `cover` steers toward new reads-from pairs and races. Every report carries coverage.
- **Checks the history.** Adya-style dependency-graph checks (G0, G1a/b/c, G-single,
  G2), stale reads, tool-effect reordering (A6), and an effect ledger that compares the
  effects tools committed with what was persisted (duplicate and lost effects).
  Protocol oracles check approval integrity, budgets, tenant isolation, exactly-once
  request/response with final cancels, and (opt-in) session guarantees
  (`tf.session`, `tf.tenant`). The outcome oracle (`outcome_check=True`) asks whether a
  run's declared outcome matches some serial execution of its units, which catches
  bugs on uninstrumented state.
- **Replays and shrinks.** Every run is deterministic from its seed (random, `uuid4`,
  `time.time` and the clock are controlled). A failing schedule is saved, replayed twice
  to confirm it, shrunk to its fewest preemptions and turned into a single-file repro.
- **Uses stock frameworks.** Adapters for LangGraph, the OpenAI Agents SDK, Microsoft
  Agent Framework, Google ADK, CrewAI, the MCP Python SDK and mem0 add scripted models and gates through public hooks
  (middleware, tool wrappers, checkpointer and store wrappers), with no forked code.

## Install

```bash
pip install tanglefuzz                    # core: no dependencies
pip install 'tanglefuzz[langgraph]'       # or openai-agents, agent-framework, adk, mcp,
                                          # memory (mem0 + FAISS), crewai
pip install 'tanglefuzz[all]'             # LangGraph, OpenAI Agents, Agent Framework, ADK, MCP
```

CrewAI needs `openai<3` and the OpenAI Agents SDK needs `openai>=3`, so install CrewAI in
its own environment (CrewAI also needs `mcp<2`, and mem0 a different protobuf). Python 3.11 or newer. The package is not on PyPI yet: install from
a checkout with `pip install '.[langgraph]'`.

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

## Benchmark

`bench/` holds AgentSCTBench: 55 programs with known concurrency bugs (19 framework-free
patterns plus LangGraph, OpenAI Agents SDK, Agent Framework, Google ADK, CrewAI, MCP and
mem0 programs), 37 of them with a fixed twin. `python -m bench.evaluate` compares the strategies; see
[`bench/README.md`](bench/README.md).

## Development

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

## Repository layout

- `docs/SCOPE.md`: project scope: positioning, architecture, targets, evaluation, milestones, risks, disclosure policy.
- `src/tanglefuzz/`: the package.
- `src/tanglefuzz/adapters/`: framework adapters.
- `tests/`: tests, including the framework corpus programs in `tests/adapters/`.
- `bench/`: AgentSCTBench and the evaluation scripts.
- `repros/`: stand-alone reproductions on stock frameworks, without tanglefuzz.
- `docs/upstream/`: draft upstream reports (not posted).
- `docs/features/`: design and results of the search strategies, oracles and the MCP and mem0 adapters.
- `docs/research/horizons/`: research directions beyond the current roadmap.
- `docs/STATUS.md`, `docs/FINDINGS.md`, `docs/BUGS.md`, `docs/EVALUATION.md`: progress and results.
- `docs/research/agentic-ai-frontier-directions.md`: the landscape report that led to this project.
- `docs/research/frontier-notes/`: source notes behind that report.
- `docs/research/scope-notes/`: research on framework internals, concurrency-testing methods, prior work and venues, used to write the scope.

## Licence

Apache License 2.0; see [LICENSE](LICENSE). Copyright 2026 Sunil Kumar.
