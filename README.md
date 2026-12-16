# tanglefuzz

Finds concurrency bugs in multi-agent AI frameworks by exploring how agent steps interleave.

Multi-agent systems are concurrent programs: agents read and write shared state (graph state, context objects, memory stores, files, external APIs) while LLM calls and tool executions overlap. tanglefuzz takes control of the order in which those steps complete, explores many orderings (systematically and with randomized priority scheduling), and checks each run's history for anomalies such as lost updates, stale reads and tool-effect reordering.

**Status:** scoping. Nothing to install yet.

## Repository layout

- `docs/research/agentic-ai-frontier-directions.md`: the landscape report that led to this project.
- `docs/research/frontier-notes/`: source notes behind that report.
- `docs/research/scope-notes/`: research on framework internals, concurrency-testing methods, prior work and venues, used to write the project scope.
