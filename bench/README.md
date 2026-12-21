# AgentSCTBench

A benchmark of concurrency bugs in multi-agent LLM programs, for comparing schedule
exploration strategies.

Each entry in [`registry.py`](registry.py) has:

- **bug**: a program with a known concurrency bug, as a `module:function` target;
- **kinds**: the violation kinds that count as finding *that* bug (an unrelated
  violation does not count);
- **checks**: `default`, or `all` to add the A6 tool-order check (only for programs
  whose parallel tool calls are order-dependent);
- **twin** (where an application-level fix exists): the same program fixed, which must
  never produce a violation. Twins measure false positives.

| group | entries | twins | programs |
|---|---|---|---|
| core | 19 | 19 | [`programs/core.py`](programs/core.py): framework-free patterns (lost update, read skew, write skew, tool reordering, double charge, handoff race, resume duplication, long-plan overdraw, stale message list, lost update among noise, revoked approval, cancel before save, early fan-in signal, duplicate memory, approval applied to the wrong call, budget overdraw, cross-tenant leak, stale cache refresh, cancel racing completion) |
| LangGraph | 9 | 2 | `tests/adapters/lg_programs.py`; twins in [`programs/lg.py`](programs/lg.py) |
| OpenAI Agents SDK | 4 | 2 | `tests/adapters/oa_programs.py`; twins in [`programs/oa.py`](programs/oa.py) |
| Agent Framework | 3 | 3 | `tests/adapters/maf_programs.py`; twins in [`programs/maf.py`](programs/maf.py) |
| Google ADK | 7 | 2 | `tests/adapters/adk_programs.py` (twins there too) |
| CrewAI | 3 | 1 | `tests/adapters/crew_programs.py`; twin in [`programs/crew.py`](programs/crew.py) |
| MCP Python SDK | 6 | 6 | `tests/adapters/mcp_programs.py` (twins there too) |
| mem0 | 8 | 6 | `tests/adapters/mem0_programs.py` (twins there too) |
| LangMem | 3 | 3 | `tests/adapters/langmem_programs.py` (twins there too) |
| **total** | **62** | **44** | |

Framework entries run against the stock framework releases pinned in `pyproject.toml`;
[docs/FINDINGS.md](../docs/FINDINGS.md) says which upstream issue each one corresponds to.

## Running

```sh
PYTHONPATH=. uv run python -m bench.evaluate --seeds 20 --schedules 50 \
    --json all.json --markdown all.md
```

Options:

- `--only PREFIX` picks entries by id.
- `--strategies` picks strategies: `fifo`, `random`, `pct-d2`, `pct-d3`, `pos`, `dpor`,
  `dpor-local`, `dfs` and `cover`, plus the ablations `pct-d2-k100` and `pct-d3-k100`.
  A strategy name with a gate level, such as `pos@llm`, `pos@tools` or `pos@state`,
  keeps only those gate kinds as scheduling points.
- `--no-twins` skips the twins.
- `--merge A.json B.json` combines earlier `--json` outputs into one table (later files
  win per cell).

The CrewAI entries need the CrewAI environment:

```sh
PYTHONPATH=. UV_PROJECT_ENVIRONMENT=.venv-crewai uv run --no-default-groups \
    --group dev --group crewai python -m bench.evaluate --only crew --json crewai.json
```

Each cell of the output reports, over the explorations: the share that found the bug,
the mean number of schedules until the first find, and the share of all schedules that
show the bug. The exit code is 1 if any twin produced a violation.

Other scripts, each with `--help`:

- `bench.determinism`: replays every failing schedule and checks it replays identically.
- `bench.stress_eval`: the stress-mode baseline.
- `bench.overhead`: the cost of a controlled schedule against a stock run.
- `bench.outcome_eval`: the outcome-serializability oracle on its own.
- `bench.predict_eval`: predict-then-confirm from one observed run.
- `bench.mutation`: concurrency mutation analysis over the fixed twins.
- `bench/crash_8039.py`: crashes a LangGraph run at every saver call and checks the
  resumed state (the #8039 recovery question).

Results from the last run are in [`results/`](results/) and discussed in
[docs/EVALUATION.md](../docs/EVALUATION.md).
