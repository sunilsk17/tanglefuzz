# tanglefuzz

Finds concurrency bugs in multi-agent AI frameworks by exploring how agent steps interleave.

Multi-agent systems are concurrent programs: agents read and write shared state (graph state, context objects, memory stores, files, external APIs) while LLM calls and tool executions overlap. tanglefuzz takes control of the order in which those steps complete, explores many orderings (systematically and with randomized priority scheduling), and checks each run's history for anomalies such as lost updates, stale reads and tool-effect reordering.

**Status:** milestone 0 (scaffold). The event model and the scheduling strategies (FIFO, random walk, PCT, POS) exist and are tested. The controller, framework adapters and checkers come next. See [`docs/SCOPE.md`](docs/SCOPE.md) for the design and plan.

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
- `tests/`: tests, including a small scheduler simulator for strategy tests.
- `docs/research/agentic-ai-frontier-directions.md`: the landscape report that led to this project.
- `docs/research/frontier-notes/`: source notes behind that report.
- `docs/research/scope-notes/`: research on framework internals, concurrency-testing methods, prior work and venues, used to write the scope.
