from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import Callable
from typing import Any

import pytest

pytest.importorskip("faiss")
# through the adapter, which turns mem0's telemetry off before mem0 is imported
pytest.importorskip("tanglefuzz.adapters.mem0")

import tanglefuzz as tf
from tanglefuzz.adapters import mem0 as tm

from . import mem0_programs as p


def kinds(report: tf.Report) -> set[str]:
    return {v.kind for f in report.failures for v in f.violations}


def test_duplicate_add_6515() -> None:
    (failure,) = tf.explore(p.duplicate_add, strategy="fifo", schedules=1).failures
    assert {v.kind for v in failure.violations} == {"G-single", "invariant"}
    assert "mem0.scope:tanglefuzz:user_id=u1" in str(failure.violations)
    assert failure.deterministic is True
    report = tf.explore(p.duplicate_add, strategy="random", schedules=20, stop_after=None)
    assert 0 < len(report.failures) < 20


def test_duplicate_add_sync_threads() -> None:
    report = tf.explore(p.duplicate_add_threads, strategy="pos", schedules=20, block_timeout=5)
    assert kinds(report) == {"G-single", "invariant"}


def test_partial_updates_8254() -> None:
    report = tf.explore(p.partial_updates, strategy="pos", schedules=30)
    assert kinds(report) == {"G-single", "invariant"}
    assert "lost update on 'mem0." in str(report.failures[0].violations)


def test_partial_updates_threads_crash_inside_faiss() -> None:
    report = tf.explore(
        p.partial_updates_threads, strategy="random", schedules=40, stop_after=None, block_timeout=5
    )
    assert {"G-single", "thread-crash", "invariant"} <= kinds(report)
    assert "not found" in str([f.violations for f in report.failures])


def test_profile_lost_update() -> None:
    report = tf.explore(p.profile_lost_update, strategy="pos", schedules=30)
    assert kinds(report) == {"G-single", "invariant"}


def test_faiss_insert_swap_8252() -> None:
    report = tf.explore(p.faiss_insert_swap, strategy="random", schedules=40, block_timeout=5)
    assert kinds(report) == {"invariant"}
    assert "returned" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True


@pytest.mark.parametrize(
    "program",
    [
        p.duplicate_add_twin,
        p.partial_updates_twin,
        p.profile_lost_update_twin,
        p.faiss_insert_swap_twin,
    ],
)
def test_twins_are_clean(program: Callable[[tf.Env], Any]) -> None:
    for strategy in ("random", "pos"):
        report = tf.explore(program, strategy=strategy, schedules=20, block_timeout=5)
        assert report.ok, report.summary()


def test_ids_are_seeded_and_recorded() -> None:
    first = tf.run_schedule(p.duplicate_add, tf.make_strategy("random"), seed=3)
    second = tf.run_schedule(p.duplicate_add, tf.make_strategy("random"), seed=3)
    assert first.signature() == second.signature()
    keys = {op.key for op in first.history if op.f == "write"}
    assert any(k is not None and k.startswith("mem0.") and len(k) == 13 for k in keys)
    gates = {e.kind for e in first.trace}
    assert {tf.GateKind.STATE_READ, tf.GateKind.STATE_WRITE, tf.GateKind.LLM_DELIVER} <= gates


def test_works_outside_tanglefuzz() -> None:
    async def main() -> list[str]:
        memory = tm.make_memory(p.COFFEE)
        await memory.add("I really like coffee", user_id="u1")
        await memory.add("I really like coffee", user_id="u1")
        rows = (await memory.get_all(filters={"user_id": "u1"}))["results"]
        return [r["memory"] for r in rows]

    assert asyncio.run(main()) == ["Likes coffee"]


def test_policy_helpers() -> None:
    prompt = (
        '## Existing Memories\n[{"id": "0", "text": "Likes tea"}]\n\n'
        "## New Messages\nuser: I like coffee\n\n# Output:"
    )
    messages = [{"role": "system", "content": "x"}, {"role": "user", "content": prompt}]
    assert tm.existing_memories(messages) == ["Likes tea"]
    assert tm.new_messages(messages) == "user: I like coffee"
    assert p.COFFEE(messages) == tm.facts("Likes coffee")
    vec = tm.HashEmbedder(8).embed("a b")
    assert len(vec) == 8
    assert abs(sum(v * v for v in vec) - 1) < 1e-9
    with pytest.raises(TypeError):
        tm.faiss_race_points(object())


needs_spacy_model = pytest.mark.skipif(
    importlib.util.find_spec("en_core_web_sm") is None,
    reason="mem0's entity extraction needs spaCy's en_core_web_sm",
)


@needs_spacy_model
def test_entity_upsert_race_6243() -> None:
    (failure,) = tf.explore(p.entity_upsert_race, strategy="fifo", schedules=1).failures
    assert {"G-single", "invariant"} <= {v.kind for v in failure.violations}
    assert "[('Alice', 1), ('Alice', 1)]" in str(failure.violations)
    assert failure.deterministic is True


@needs_spacy_model
def test_entity_remove_race_6243() -> None:
    report = tf.explore(p.entity_remove_race, strategy="random", schedules=20)
    assert "invariant" in kinds(report)
    assert "still linked" in str(report.failures[0].violations)
    assert report.failures[0].deterministic is True


@needs_spacy_model
@pytest.mark.parametrize("program", [p.entity_upsert_race_twin, p.entity_remove_race_twin])
def test_entity_twins_are_clean(program: Callable[[tf.Env], Any]) -> None:
    for strategy in ("random", "pos"):
        report = tf.explore(program, strategy=strategy, schedules=15)
        assert report.ok, report.summary()
