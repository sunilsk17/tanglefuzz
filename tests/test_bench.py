from __future__ import annotations

import importlib.util

import pytest

from bench import evaluate
from bench.registry import ENTRIES, by_id

HAVE_CREWAI = importlib.util.find_spec("crewai") is not None


def test_registry_ids_are_unique_and_targets_resolve() -> None:
    assert len({e.id for e in ENTRIES}) == len(ENTRIES)
    for entry in ENTRIES:
        if entry.framework == "crewai" and not HAVE_CREWAI:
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
