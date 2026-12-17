from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

import tanglefuzz as tf
from tanglefuzz.cli import main
from tanglefuzz.events import GateKind
from tanglefuzz.serial import KIND, UNSTABLE, OutcomeOracle, Serial, clear_cache, diff
from tanglefuzz.shrink import shrink

# --- programs: no instrumented state, only plain Python objects and gates ---------


async def _think() -> None:
    await tf.gate(GateKind.LLM_DELIVER)


async def plain_lost_update(env: tf.Env) -> None:
    """Two agents increment a plain dict entry across an LLM call."""
    cart = {"items": 0}

    async def agent() -> None:
        items = cart["items"]
        await _think()
        cart["items"] = items + 1

    await asyncio.gather(agent(), agent())
    env.outcome(cart)


async def plain_locked(env: tf.Env) -> None:
    cart = {"items": 0}
    lock = asyncio.Lock()

    async def agent() -> None:
        async with lock:
            items = cart["items"]
            await _think()
            cart["items"] = items + 1

    await asyncio.gather(agent(), agent())
    env.outcome(cart)


async def two_step_log(env: tf.Env) -> None:
    """Each agent appends two entries: concurrent runs interleave them, which no serial
    order does; as a multiset the log is the same."""
    log: list[str] = []

    async def agent(name: str) -> None:
        log.append(f"{name}-1")
        await _think()
        log.append(f"{name}-2")

    await asyncio.gather(agent("a"), agent("b"))
    env.observe("log", log)
    env.observe("count", len(log))


async def explicit_units(env: tf.Env) -> None:
    """One task runs two agents' steps; explicit units mark them."""
    cart = {"items": 0}

    async def agent(name: str) -> None:
        async with tf.unit(name):
            items = cart["items"]
            await _think()
            cart["items"] = items + 1

    async def runner() -> None:  # a framework-like runner that spawns the agents
        await asyncio.gather(agent("a"), agent("b"))

    await runner()
    env.outcome(cart["items"])


async def random_choice(env: tf.Env) -> None:
    """The outcome depends on the seed: the reference set must be per seed."""
    pick = env.rng.choice(["x", "y", "z", "w"])
    box: dict[str, Any] = {}

    async def agent() -> None:
        await _think()
        box["pick"] = pick

    await asyncio.gather(agent(), agent())
    env.outcome(box)


def threaded_lost_update(env: tf.Env) -> None:
    cart = {"items": 0}

    def agent() -> None:
        items = cart["items"]
        tf.gate_sync(GateKind.LLM_DELIVER)
        cart["items"] = items + 1

    threads = [threading.Thread(target=agent) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    env.outcome(cart)


async def no_outcome(env: tf.Env) -> None:
    await asyncio.gather(_think(), _think())


# --- tests --------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_cache() -> None:
    clear_cache()


def test_plain_lost_update_is_found_without_history_checkers() -> None:
    report = tf.explore(plain_lost_update, checks=(), outcome_check=True, schedules=30)
    assert not report.ok
    (violation,) = report.failures[0].violations
    assert violation.kind == KIND
    assert '{"items":1}' in violation.message
    assert "all 2 serial orders of 2 units" in violation.message
    assert "items: 1 vs 2" in violation.message
    assert report.failures[0].deterministic


def test_default_checkers_do_not_see_the_plain_lost_update() -> None:
    assert tf.explore(plain_lost_update, schedules=30).ok


def test_locked_program_passes() -> None:
    report = tf.explore(plain_locked, checks=(), outcome_check=True, schedules=30)
    assert report.ok, report.summary()


def test_order_sensitive_log_fails_but_multiset_field_passes() -> None:
    report = tf.explore(two_step_log, checks=(), outcome_check=True, schedules=30, stop_after=None)
    assert not report.ok
    assert "log.<outcome>" not in report.failures[0].violations[0].message
    oracle = OutcomeOracle(two_step_log, fields={"log": "multiset"})
    assert tf.explore(two_step_log, checks=(), outcome_check=oracle, schedules=30).ok
    oracle = OutcomeOracle(two_step_log, fields={"log": "set"})
    assert tf.explore(two_step_log, checks=(), outcome_check=oracle, schedules=30).ok


def test_custom_equivalence() -> None:
    oracle = OutcomeOracle(two_step_log, equivalent=lambda a, b: a["count"] == b["count"])
    assert tf.explore(two_step_log, checks=(), outcome_check=oracle, schedules=30).ok


def test_normalize_and_callable_field() -> None:
    oracle = OutcomeOracle(two_step_log, normalize=lambda o: {"n": o["count"]})
    assert tf.explore(two_step_log, checks=(), outcome_check=oracle, schedules=20).ok
    oracle = OutcomeOracle(two_step_log, fields={"log": len})
    assert tf.explore(two_step_log, checks=(), outcome_check=oracle, schedules=20).ok


def test_cache_is_keyed_by_the_normalize_function_not_its_id() -> None:
    # A freed normalize function's id is often reused by the next one; the cache must
    # not hand the new oracle the reference set built with the old function.
    def constant(n: int) -> Any:
        return lambda outcome: {"n": n}

    for n in range(20):
        oracle = OutcomeOracle(plain_locked, normalize=constant(n))
        assert oracle.reference(0).runs[0].outcome == {"n": n}
        del oracle


def test_explicit_units() -> None:
    oracle = OutcomeOracle(explicit_units)
    ref = oracle.reference(0)
    assert ref.units == ("a", "b")
    assert {r.outcome for r in ref.runs} == {2}
    assert not tf.explore(explicit_units, checks=(), outcome_check=oracle, schedules=30).ok
    # the same agents as top-level tasks (gather runs in the program's own task)
    tasks = OutcomeOracle(explicit_units, units="tasks")
    assert tasks.reference(0).units == ("main.1", "main.2")


def test_reference_is_shared_across_seeds_unless_randomness_is_used() -> None:
    oracle = OutcomeOracle(plain_lost_update)
    assert oracle.reference(0).seed is None
    assert oracle.reference(5) is oracle.reference(0)
    seeded = OutcomeOracle(random_choice)
    assert seeded.reference(0).seed == 0
    assert seeded.reference(1).seed == 1
    assert tf.explore(random_choice, checks=(), outcome_check=seeded, schedules=20).ok


def test_sampling_is_reported() -> None:
    async def five(env: tf.Env) -> None:
        log: list[int] = []

        async def agent(i: int) -> None:
            await _think()
            log.append(i)

        await asyncio.gather(*(agent(i) for i in range(5)))
        env.outcome(log)

    oracle = OutcomeOracle(five, max_orders=10)
    ref = oracle.reference(0)
    assert ref.total_orders == 120
    assert ref.sampled
    assert "sampled 10 of 120 serial orders of 5 units" in ref.coverage()
    assert len(ref.distinct()) == 10


def test_thread_mode() -> None:
    report = tf.explore(threaded_lost_update, checks=(), outcome_check=True, schedules=30)
    assert {v.kind for f in report.failures for v in f.violations} == {KIND}


def test_no_outcome_means_no_check() -> None:
    assert tf.explore(no_outcome, checks=(), outcome_check=True, schedules=5).ok


def test_unstable_outcome_is_reported() -> None:
    counter = iter(range(1000))

    async def leaky(env: tf.Env) -> None:  # state that survives between runs
        await asyncio.gather(_think(), _think())
        env.outcome(next(counter))

    violations = OutcomeOracle(leaky)(tf.run_schedule(leaky, tf.Fifo(), seed=0).history)
    assert [v.kind for v in violations] == [UNSTABLE]


def test_serial_strategy_runs_units_one_at_a_time() -> None:
    async def prog(env: tf.Env) -> None:
        async def agent() -> None:
            for _ in range(3):
                await _think()

        await asyncio.gather(agent(), agent())

    result = tf.run_schedule(prog, Serial(["main.2", "main.1"]), seed=0)
    tasks = [e.task for e in result.trace if e.kind is GateKind.LLM_DELIVER]
    assert tasks == ["main.2"] * 3 + ["main.1"] * 3


def test_replay_and_shrink_keep_the_violation() -> None:
    oracle = OutcomeOracle(plain_lost_update)
    report = tf.explore(
        plain_lost_update, strategy="random", checks=(), outcome_check=oracle, schedules=30
    )
    failure = report.failures[0]
    assert failure.options["outcome_check"] is True
    again = tf.replay(plain_lost_update, failure.choices, seed=failure.seed, checks=(),
                      outcome_check=True)  # fmt: skip
    assert [v.kind for v in again.violations] == [KIND]
    shrunk = shrink(plain_lost_update, failure, checks=(oracle,))
    assert [v.kind for v in shrunk.result.violations] == [KIND]
    assert shrunk.preemptions_after <= shrunk.preemptions_before


def test_diff() -> None:
    assert diff({"a": 1, "b": {"c": 2}}, {"a": 1, "b": {"c": 3}, "d": 0}) == [
        ("b.c", 2, 3),
        ("d", "<absent>", 0),
    ]


def test_cli_outcome_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = "tests.test_serial:plain_lost_update"
    assert main(["run", target, "--schedules", "30", "--out", str(tmp_path)]) == 0
    code = main(
        ["run", target, "--schedules", "30", "--outcome-check", "--shrink", "--out",
         str(tmp_path)]
    )  # fmt: skip
    assert code == 1
    assert KIND in capsys.readouterr().out
    (saved,) = tmp_path.glob("failure-*.json")
    assert main(["replay", str(saved)]) == 1  # the option is stored in the file
    assert KIND in capsys.readouterr().out
    assert main(["shrink", str(saved), "-o", str(tmp_path / "s.json")]) == 1
    repro = tmp_path / "repro.py"
    assert main(["repro", str(saved), "-o", str(repro)]) == 0
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run(
        [sys.executable, str(repro)], cwd=root, capture_output=True, text=True, check=False
    )
    assert done.returncode == 1, done.stderr
    assert KIND in done.stdout
