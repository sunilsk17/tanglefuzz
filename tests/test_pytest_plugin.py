from __future__ import annotations

import pytest

import tanglefuzz as tf

RACY = """
import pytest
import tanglefuzz as tf

@pytest.mark.tanglefuzz(strategy="random", schedules=50)
async def test_counter(tf_env):
    import asyncio
    state = tf_env.state("box", {"n": 0})

    async def inc():
        value = await state.get("n")
        await state.set("n", value + 1)

    await asyncio.gather(inc(), inc())
    tf_env.invariant(state.snapshot()["n"] == 2, "lost an increment")
"""

SAFE = """
import pytest

@pytest.mark.tanglefuzz(strategy="pos", schedules=30)
async def test_sequential(tf_env):
    state = tf_env.state("box", {"n": 0})
    for _ in range(2):
        value = await state.get("n")
        await state.set("n", value + 1)
    tf_env.invariant(state.snapshot()["n"] == 2, "lost an increment")

@pytest.mark.tanglefuzz(schedules=5)
def test_thread_mode(tf_env):
    import threading
    box = []
    t = threading.Thread(target=box.append, args=(1,))
    t.start(); t.join()
    tf_env.invariant(box == [1], "thread did not run")
"""


def test_marked_test_fails_with_replay(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_racy=RACY)
    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*G-single*", "*replay: tanglefuzz replay*"])
    saved = list((pytester.path / ".tanglefuzz").glob("*.json"))
    assert len(saved) == 1


def test_marked_tests_pass(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_safe=SAFE)
    result = pytester.runpytest("--tanglefuzz-schedules", "10")
    result.assert_outcomes(passed=2)


def test_state_snapshot_api_exists() -> None:
    assert hasattr(tf.SharedState("x", {}), "snapshot")


OUTCOME = """
import asyncio
import pytest
import tanglefuzz as tf
from tanglefuzz.events import GateKind

@pytest.mark.tanglefuzz(strategy="pos", schedules=30, outcome_check=True, checks="default")
async def test_plain_cart(tf_env):
    cart = {"items": 0}

    async def agent():
        items = cart["items"]
        await tf.gate(GateKind.LLM_DELIVER)
        cart["items"] = items + 1

    await asyncio.gather(agent(), agent())
    tf_env.outcome(cart)
"""


def test_outcome_check_failure_is_shrunk(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_outcome=OUTCOME)
    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*kinds: outcome-not-serializable (shrunk from*"])
    result.stdout.no_fnmatch_line("*could not shrink*")
