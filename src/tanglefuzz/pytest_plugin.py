"""pytest integration (installed as a ``pytest11`` plugin).

Mark a test and give it a ``tf_env`` argument; it then runs as a tanglefuzz program,
once per explored schedule::

    @pytest.mark.tanglefuzz(strategy="pos", schedules=200)
    async def test_no_lost_update(tf_env):
        state = tf_env.state("cart", {"items": 0})
        ...

The test fails if any schedule violates a check or an invariant (``tf_env.invariant``).
The first failure is shrunk, saved under ``--tanglefuzz-out`` (default ``.tanglefuzz``)
and reported with its trace and the command that replays it. Other fixtures are
resolved once by pytest and passed to every schedule; a saved schedule can be replayed
from the command line when ``tf_env`` is the test's only argument.

Marker options: ``strategy`` (fifo, random, pct, pos, dpor, dfs, cover; default pos),
``schedules`` (default 100), ``seed`` (0), ``checks`` ("default" or "all", which adds
the tool-order and session checks), ``outcome_check`` (True or an ``OutcomeOracle``),
``depth`` (PCT), ``max_steps``, ``block_timeout`` (thread mode), ``shrink`` (default
True). ``--tanglefuzz-schedules`` and ``--tanglefuzz-seed`` override them.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from tanglefuzz.checkers import ALL_CHECKS, DEFAULT_CHECKS, Checker
from tanglefuzz.explore import Env, explore, with_outcome_check
from tanglefuzz.shrink import shrink


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("tanglefuzz")
    group.addoption("--tanglefuzz-schedules", type=int, help="override schedules per test")
    group.addoption("--tanglefuzz-seed", type=int, help="override the first seed")
    group.addoption(
        "--tanglefuzz-out", default=".tanglefuzz", help="where failing schedules are saved"
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "tanglefuzz(strategy='pos', schedules=100, seed=0, checks='default'): run the test "
        "under controlled schedules; it takes a tf_env argument",
    )


@pytest.fixture
def tf_env() -> None:
    """Placeholder: a ``tanglefuzz``-marked test receives each schedule's Env here."""
    return None


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
    marker = pyfuncitem.get_closest_marker("tanglefuzz")
    if marker is None:
        return None
    func = pyfuncitem.obj
    if "tf_env" not in inspect.signature(func).parameters:
        raise pytest.UsageError(f"{pyfuncitem.nodeid}: a tanglefuzz test takes a tf_env argument")
    names = pyfuncitem._fixtureinfo.argnames
    others = {name: pyfuncitem.funcargs[name] for name in names if name != "tf_env"}
    opts: dict[str, Any] = dict(marker.kwargs)
    config = pyfuncitem.config
    schedules = config.getoption("--tanglefuzz-schedules") or int(opts.pop("schedules", 100))
    opts.pop("schedules", None)
    seed = config.getoption("--tanglefuzz-seed")
    seed = int(opts.pop("seed", 0)) if seed is None else seed
    opts.pop("seed", None)
    all_checks = opts.pop("checks", "default") == "all"
    checks: tuple[Checker, ...] = ALL_CHECKS if all_checks else DEFAULT_CHECKS
    do_shrink = bool(opts.pop("shrink", True))
    strategy = str(opts.pop("strategy", "pos"))
    max_steps = int(opts.pop("max_steps", 10_000))
    block_timeout = float(opts.pop("block_timeout", 10.0))

    program: Any
    if inspect.iscoroutinefunction(func):

        async def program(env: Env) -> None:
            await func(tf_env=env, **others)

    else:

        def program(env: Env) -> None:
            func(tf_env=env, **others)

    program.__module__ = func.__module__
    program.__qualname__ = func.__qualname__
    outcome_check = opts.pop("outcome_check", False)
    if outcome_check is not False and outcome_check is not None:
        # one oracle for exploring and shrinking, so the shrinker checks the same kinds
        checks = with_outcome_check(program, checks, outcome_check, max_steps, block_timeout)
        outcome_check = True
    report = explore(
        program,
        strategy=strategy,
        schedules=schedules,
        seed=seed,
        checks=checks,
        max_steps=max_steps,
        block_timeout=block_timeout,
        outcome_check=outcome_check,
        **opts,
    )
    if report.ok:
        return True
    failure = report.failures[0]
    note = ""
    if do_shrink:
        try:
            shrunk = shrink(
                program, failure, checks=checks, max_steps=max_steps, block_timeout=block_timeout
            )
            failure, note = shrunk.result, f" ({shrunk.summary()})"
        except ValueError:
            note = " (could not shrink: the failure does not reproduce under guided replay)"
    if all_checks:
        failure.options["checks"] = "all"
    out = Path(config.getoption("--tanglefuzz-out"))
    name = pyfuncitem.name.replace("/", "_").replace("[", "_").replace("]", "")
    path = failure.save(out / f"{name}-{failure.strategy}-{failure.seed}.json")
    replay_hint = f"tanglefuzz replay {path}" if not others else "(replay needs the fixtures)"
    pytest.fail(
        f"{report.summary()}{note}\n{failure.describe()}\nsaved {path}\nreplay: {replay_hint}",
        pytrace=False,
    )
