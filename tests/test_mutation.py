from __future__ import annotations

import ast
import inspect
import textwrap
from pathlib import Path

import pytest

import bench.programs.core as core
from bench import mutation
from bench.registry import by_id
from tanglefuzz import mutate

SAMPLE = textwrap.dedent(
    '''
    """A sample module."""

    from __future__ import annotations

    import asyncio
    from typing import Annotated

    import tanglefuzz as tf


    async def helper(env, seen, ledger):
        if "k" in seen:
            return "dup"
        ledger.append("charge")
        seen.add("k")


    async def program(env):
        state = env.state("s", {"n": 0})
        lock = asyncio.Lock()
        out = asyncio.shield(asyncio.sleep(0))
        channel: Annotated[list, max] = []

        async def agent(name):
            async with lock:
                with tf.transaction(name):
                    n = await state.get(f"n:{name}")
                    await state.set(f"n:{name}", n + 1)

        await agent("a")
        await agent("b")
        for step in ("x", "y"):
            await helper(env, set(), [])
    '''
)


def edits(op: str) -> list[mutate.Mutant]:
    return mutate.mutants(SAMPLE, "sample", "program", [mutate.operator(op)])


def test_scope_follows_module_level_calls() -> None:
    assert mutate.scope(ast.parse(SAMPLE), "program") == ["helper", "program"]


def test_remove_lock_keeps_the_body() -> None:
    (m,) = edits("RemoveLock")
    assert "async with lock" not in m.source
    assert "with tf.transaction(name):" in m.source
    assert m.site.function == "program.agent"
    assert m.site.before.startswith("async with lock:")


def test_remove_lock_and_txn_and_the_control() -> None:
    (both,) = edits("RemoveLockAndTxn")
    assert "async with lock" not in both.source
    assert "transaction" not in both.source
    (control,) = edits("DropTransaction")
    assert control.control
    assert "async with lock" in control.source
    assert "tf.transaction" not in control.source


def test_split_rmw_inserts_a_scheduling_point_after_the_read() -> None:
    sources = [m.source for m in edits("SplitRMW")]
    assert any(
        "n = await state.get(f'n:{name}')\n" in s
        and f"await {mutate.YIELD}()" in s.split("n = await state.get", 1)[1].splitlines()[1]
        for s in sources
    )


def test_alias_state_collapses_a_key_template_everywhere() -> None:
    (m,) = [m for m in edits("AliasState") if "n:" in m.site.before]
    assert "state.get('n:')" in m.source
    assert "state.set('n:', n + 1)" in m.source


def test_parallelize_pairs_and_loops() -> None:
    sources = [m.site.after for m in edits("Parallelize")]
    assert "await _tf_mut_asyncio.gather(agent('a'), agent('b'))" in sources
    assert any("gather(*[helper(env, set(), []) for step in ('x', 'y')])" in s for s in sources)


def test_drop_guard_reorder_shield_reducer() -> None:
    (guard,) = edits("DropGuard")
    assert "'k' in seen" not in guard.source
    (reorder,) = edits("ReorderCommitPersist")
    assert reorder.site.after == "seen.add('k')\nledger.append('charge')"
    (shield,) = edits("DropShield")
    assert "shield" not in shield.source.split("async def program", 1)[1]
    (reducer,) = edits("DropReducer")
    assert "channel: list = []" in reducer.source


def test_mutant_loads_as_a_fresh_module_next_to_the_original() -> None:
    source = Path(inspect.getfile(core)).read_text()
    (m,) = mutate.mutants(source, core.__name__, "lost_update_twin", [mutate.RemoveLock()])
    fn = m.load()
    assert fn is not core.lost_update_twin
    assert fn.__module__.startswith("bench.programs.core__mutant")
    assert fn.__globals__["_think"] is not core._think  # its own globals
    assert "async with lock" not in inspect.getsource(fn)
    m.unload()


FAST = mutation.Config(seeds=1, schedules=20, dpor_schedules=50, outcome=True)


def test_lock_removal_from_lost_update_twin_is_killed() -> None:
    entry = by_id("core-lost-update")
    found, skipped = mutation.twin_mutants(entry, [mutate.RemoveLock()])
    assert skipped is None
    result = mutation.evaluate_mutant(found[0], entry, FAST)
    assert result.status == "killed"
    assert {"serializability", "invariant"} <= result.families


def test_unmutated_twin_and_control_are_not_killed() -> None:
    entry = by_id("core-lost-update")
    assert all(not r.killed for r in mutation.baseline(entry, FAST))
    found, _ = mutation.twin_mutants(entry, [mutate.DropTransaction()])
    assert mutation.evaluate_mutant(found[0], entry, FAST).status == "equivalent"


def test_invalid_mutants() -> None:
    # aliasing f"note{i}" onto "note" reads a key that was never initialized: every
    # schedule raises the same TypeError
    entry = by_id("core-noisy-lost-update")
    found, _ = mutation.twin_mutants(entry, [mutate.AliasState()])
    (bad,) = [m for m in found if "note" in m.site.before]
    result = mutation.evaluate_mutant(bad, entry, FAST)
    assert result.status == "invalid"
    assert "TypeError" in result.reason
    assert not result.killed_by("fifo")

    # a mutant that does not even load
    broken = mutate.Mutant("x", core.__name__, "nope", bad.site, "def f(:\n")
    assert mutation.evaluate_mutant(broken, entry, FAST).status == "invalid"


def test_classify_crash_rules() -> None:
    run = mutation.StrategyRun("pos", schedules=3, failing=3, crashes=["NameError: name 'x'"])
    assert mutation.classify([run])[0] == "invalid"
    # a schedule-dependent crash, or a non-program error, is a kill
    partial = mutation.StrategyRun("pos", schedules=3, failing=2, crashes=["NameError: x"])
    assert mutation.classify([partial])[0] == "killed"
    assertion = mutation.StrategyRun("pos", schedules=3, failing=3, crashes=["AssertionError: "])
    assert mutation.classify([assertion])[0] == "killed"
    assert mutation.classify([mutation.StrategyRun("dpor", 5, exhausted=True)])[0] == "equivalent"
    assert mutation.classify([mutation.StrategyRun("pos", 5)])[0] == "survived"


@pytest.mark.parametrize(
    ("kind", "family"),
    [("G-single", "serializability"), ("A6-tool-effect-reordering", "tool-order"),
     ("budget-overdraw", "protocol"), ("outcome-not-serializable", "outcome"),
     ("thread-crash", "crash"), ("deadlock", "liveness")],
)  # fmt: skip
def test_families(kind: str, family: str) -> None:
    assert mutation.family(kind) == family


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--only", "no-such-entry"], "no twin"),
        (["--operators", "NoSuchOperator"], "unknown operator"),
    ],
)
def test_bad_selection_is_a_usage_error(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        mutation.main(argv)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_a_mutant_that_fails_to_load_leaves_nothing_behind() -> None:
    import linecache
    import sys

    from tanglefuzz.mutate import load_module

    before_modules, before_lines = set(sys.modules), set(linecache.cache)
    with pytest.raises(ZeroDivisionError):
        load_module("x = 1 / 0\n", "bench.programs.core", tag="broken")
    assert set(sys.modules) == before_modules
    assert set(linecache.cache) - before_lines == set()
