from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from bench import evaluate
from bench.registry import ENTRIES, by_id

MODULES = {
    "core": "asyncio",
    "langgraph": "langgraph",
    "openai-agents": "agents",
    "agent-framework": "agent_framework",
    "crewai": "crewai",
    "adk": "google.adk",
    "mem0": "mem0",
    "mcp": "mcp.shared.jsonrpc_dispatcher",
    "langmem": "langmem",
}


def installed(framework: str) -> bool:
    return importlib.util.find_spec(MODULES[framework]) is not None


def test_registry_ids_are_unique_and_targets_resolve() -> None:
    assert len({e.id for e in ENTRIES}) == len(ENTRIES)
    for entry in ENTRIES:
        if not installed(entry.framework):
            continue
        assert callable(evaluate.load(entry.bug))
        if entry.twin:
            assert callable(evaluate.load(entry.twin))
        assert entry.kinds
        assert entry.checks in {"default", "all"}


@pytest.mark.parametrize("entry_id", [e.id for e in ENTRIES if e.framework == "core"])
def test_core_bug_found_and_twin_clean(entry_id: str) -> None:
    cell = evaluate.evaluate_cell(by_id(entry_id), "pos", seeds=2, schedules=40)
    assert cell.found == 2
    assert cell.twin_failures == 0


def test_markdown_table() -> None:
    cell = evaluate.evaluate_cell(by_id("core-lost-update"), "fifo", seeds=1, schedules=2)
    text = evaluate.markdown([cell], {"x": "cannot import: y"}, 1, 2)
    assert "| core-lost-update | 100% / 1.0 / 100% | 0% |" in text
    assert "Skipped: x (cannot import: y)" in text


def test_merge_later_runs_win(tmp_path: Path) -> None:
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    evaluate.main(["--only", "core-lost-update", "--seeds", "1", "--schedules", "2",
                   "--strategies", "fifo", "--json", str(first)])  # fmt: skip
    evaluate.main(["--only", "core-write-skew", "--seeds", "1", "--schedules", "2",
                   "--strategies", "fifo", "--json", str(second)])  # fmt: skip
    out = tmp_path / "m.md"
    assert evaluate.main(["--merge", str(first), str(second), "--markdown", str(out)]) == 0
    text = out.read_text()
    assert text.index("core-lost-update") < text.index("core-write-skew")


def test_gate_levels_change_what_is_found() -> None:
    entry = by_id("core-lost-update")
    llm_only = evaluate.evaluate_cell(entry, "random@llm", seeds=2, schedules=20, twins=False)
    assert llm_only.found == 2  # the think step alone interleaves the two agents
    reorder = by_id("core-refund-before-cancel")
    cell = evaluate.evaluate_cell(reorder, "random@llm", seeds=2, schedules=20, twins=False)
    assert cell.found == 0  # no gate between the two tool calls without tool gates


def test_outcome_eval_on_core_lost_update() -> None:
    from bench import outcome_eval

    row = outcome_eval.evaluate_entry(
        by_id("core-lost-update"), seeds=1, schedules=10, strategy="pos"
    )
    assert row is not None
    assert (row.found, row.twin_fp, row.units) == (1, 0, 2)
    assert "Oracle found 1/1 bugs" in outcome_eval.markdown([row], [], 1, 10)


def test_rates_count_the_schedules_that_ran() -> None:
    """dpor stops when it has exhausted the space; the hit rate and twin FP must be over
    the schedules it ran, not the budget."""
    cell = evaluate.evaluate_cell(by_id("core-lost-update"), "dpor", seeds=1, schedules=500)
    assert cell.schedules < 500
    assert cell.twin_schedules < 500
    assert 0 < cell.hits <= cell.schedules


@pytest.mark.parametrize(
    ("argv", "message"),
    [(["--only", "no-such-entry"], "no entry"), (["--strategies", "nope"], "unknown strategy")],
)
def test_evaluate_bad_selection_is_a_usage_error(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        evaluate.main(argv)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err
