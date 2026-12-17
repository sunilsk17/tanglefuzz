# Contributing to tanglefuzz

Thanks for your interest. Bug reports, framework bug repros, new adapters and benchmark
entries are all welcome. For anything larger than a small fix, please open an issue first
so we can agree on the approach.

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```bash
git clone https://github.com/sunilsk17/tanglefuzz
cd tanglefuzz
uv sync            # dev tools plus the pinned framework versions (the `frameworks` group)
```

## Checks

CI runs these on Python 3.11, 3.12 and 3.13; please run them before opening a pull
request:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
```

## The CrewAI environment

CrewAI pins `openai<3` and `mcp<2`, which conflict with the OpenAI Agents SDK and the MCP
adapter, so CrewAI lives in its own dependency group and its own virtual environment:

```bash
export UV_PROJECT_ENVIRONMENT=.venv-crewai
uv sync --no-default-groups --group dev --group crewai
uv run --no-default-groups --group dev --group crewai pytest
```

The CrewAI tests skip in the default environment; CI runs them in a separate job.

## Adding a framework adapter

1. Add `src/tanglefuzz/adapters/<framework>.py`. Import the framework lazily and raise
   `missing_framework(...)` (from `tanglefuzz.adapters`) when it is not installed.
2. Hook in through the framework's public extension points only (middleware, tool
   wrappers, store or checkpointer wrappers, a scripted model). No forked or patched
   framework code.
3. Put the scheduling points behind `tf.gate(...)` and record reads, writes and tool
   effects so the history checkers can see them.
4. Add an extra in `pyproject.toml` with the lowest version you have tested, and a pin
   in the `frameworks` group (or a separate group if it conflicts, as CrewAI does).
5. Add corpus programs in `tests/adapters/<framework>_programs.py` and tests in
   `tests/adapters/test_<framework>.py` that skip when the framework is missing.

## Adding a benchmark entry

AgentSCTBench entries live in `bench/registry.py`. An entry is a program with a known
concurrency bug (`module:function` taking an `Env`), the violation kinds that count as
finding that bug, and, where an application-level fix exists, a fixed twin that must never
report a violation. Add the program (framework-free ones go in `bench/programs/core.py`,
framework ones in `tests/adapters/`), add the `Entry`, name the upstream issue in
`source`, and run:

```bash
uv run pytest tests/test_bench.py
PYTHONPATH=. uv run python -m bench.evaluate --only <entry-id> --seeds 5 --schedules 50
```

See `bench/README.md` for the evaluation options.

## Reporting framework bugs found with tanglefuzz

If a finding lets data cross a session, user, thread or tenant boundary, or bypasses an
approval gate, do not open a public issue: follow [SECURITY.md](SECURITY.md). Otherwise,
one bug per issue, with a single-file repro (`tanglefuzz repro <schedule> -o repro.py`).

## Licence

By contributing you agree that your contributions are licensed under the Apache License
2.0, the licence of this project.
