"""Outcome serializability: is a concurrent run's outcome the outcome of some serial run?

The history checkers (:mod:`tanglefuzz.checkers`) judge what was *recorded*: reads and
writes of instrumented state, tool calls, persisted records. This module judges what was
*observed*. A program declares its observable outcome with :meth:`Env.outcome
<tanglefuzz.explore.Env.outcome>`; the :class:`OutcomeOracle` runs the same program
(same seed) once per serial order of its concurrent *units*, collects the set of serial
outcomes, and reports ``outcome-not-serializable`` for every explored schedule whose
outcome is not in that set. Plain dicts, files or external services need no
instrumentation: only the outcome has to be declared.

Units are the top-level tasks (or threads) the program spawns; a child task belongs to
its root unit. ``with tf.unit("name"):`` marks explicit units instead (for example one
per agent inside a framework that spawns its own tasks); when a run marks any, only the
marked code forms units.

The tiers (docs/features/outcome-oracle.md):

- Tier 0: exact equality with some serial outcome (after an optional ``normalize``).
- Tier 1/2: declared commutativity of outcome fields: ``fields={"log": "multiset"}``
  compares a field as a multiset (``"set"``: as a set; a callable: its own normal
  form), and ``equivalent(a, b)`` replaces equality altogether.
- A semantic (LLM-judge) tier is *not* implemented. ``equivalent`` is the opt-in hook
  for one; tanglefuzz itself makes no model calls.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import inspect
import itertools
import json
import math
import random
from collections.abc import Callable, Coroutine, Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from tanglefuzz.checkers import Violation
from tanglefuzz.controller import ControllerBase, TangleLoop, current, gate
from tanglefuzz.events import Event, GateKind, History, OpType
from tanglefuzz.strategies import Strategy

if TYPE_CHECKING:
    from tanglefuzz.explore import Env, Program

OUTCOME = "outcome"  # history op ``f`` for a declared outcome field
ROOT = "<root>"  # the unit of the program's own task (and of unmarked code)
KIND = "outcome-not-serializable"
UNSTABLE = "outcome-unstable"

FieldSpec = Literal["set", "multiset"] | Callable[[Any], Any]
Equivalence = Callable[[Any, Any], bool]


# ---------------------------------------------------------------------------
# Declaring outcomes and units


def record_outcome(env: Env, name: str, value: Any) -> None:
    """Record one outcome field in the history (the last value per name wins). The value
    is deep-copied, so later mutation does not change it."""
    with contextlib.suppress(Exception):
        value = copy.deepcopy(value)
    controller = env.controller
    controller.history.record(
        controller.task_name(),
        OpType.OK,
        OUTCOME,
        key=name,
        value={"seed": getattr(env, "seed", 0), "value": value},
    )


def declared_outcome(history: History) -> tuple[int, Any] | None:
    """The (seed, outcome) a run declared, or None. With only the default field the
    outcome is its value; with named fields it is a dict of them."""
    fields: dict[str, Any] = {}
    seed = 0
    for op in history:
        if op.f == OUTCOME and op.key is not None and isinstance(op.value, dict):
            fields[op.key] = op.value.get("value")
            seed = int(op.value.get("seed", 0))
    if not fields:
        return None
    if set(fields) == {OUTCOME}:
        return seed, fields[OUTCOME]
    return seed, fields


class unit:
    """Mark the code in the block (and every task it spawns) as one serial unit.

    Use ``async with tf.unit(name):`` in async code and ``with tf.unit(name):`` in
    thread mode: entering the block is then a scheduling point of serial reference runs,
    so the unit's body starts only when its turn comes. Outside serial reference runs
    it does nothing. Nested units belong to the outermost.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self._entered: list[tuple[Serial, str] | None] = []

    def _register(self) -> ControllerBase | None:
        controller = current()
        strategy = getattr(controller, "strategy", None)
        if controller is None or not isinstance(strategy, Serial):
            self._entered.append(None)
            return None
        task = controller.task_name()
        strategy.enter_unit(task, self.name)
        self._entered.append((strategy, task))
        return controller

    def _unregister(self) -> None:
        entered = self._entered.pop()
        if entered is not None:
            strategy, task = entered
            strategy.exit_unit(task, self.name)

    def __enter__(self) -> None:
        controller = self._register()
        if controller is not None:
            controller.gate_sync(GateKind.THREAD, None, unit=self.name)

    def __exit__(self, *exc: object) -> None:
        self._unregister()

    async def __aenter__(self) -> None:
        controller = self._register()
        if controller is not None:
            await controller.gate(GateKind.THREAD, None, unit=self.name)

    async def __aexit__(self, *exc: object) -> None:
        self._unregister()


# ---------------------------------------------------------------------------
# The serial strategy


class Serial(Strategy):
    """Run the program's units one at a time, in ``order``.

    At every choice point the current unit keeps running (its oldest pending event, or
    a random one with ``variant``) while it has a pending event. When it has none, it
    has finished or blocked, and the first unit in ``order`` with a pending event runs
    next; units not in ``order`` follow in the order they first appeared. The root
    unit (the program's own task) runs first unless ``order`` places it.

    A unit that blocks on another (an event, a lock held elsewhere, a timer) is resumed
    later: such a run is not strictly serial and is counted in ``interleavings``.
    """

    name = "serial"

    def __init__(
        self,
        order: Sequence[str] = (),
        *,
        variant: int | None = None,
        explicit: bool | None = None,
    ) -> None:
        super().__init__()
        self.order = list(order)
        self.variant = variant
        self.explicit = explicit
        self._reset_run()

    def _reset_run(self) -> None:
        self._pick = random.Random(self.variant) if self.variant is not None else None
        self.current: str | None = None
        self.left: set[str] = set()
        self.seen: list[str] = []
        self.interleavings = 0
        self.root_competed = False
        self.explicit_used = False
        self._marked: dict[str, list[str]] = {}

    def reset(self, seed: int) -> None:
        super().reset(seed)
        self._reset_run()

    # explicit units ------------------------------------------------------------
    def enter_unit(self, task: str, name: str) -> None:
        self.explicit_used = True
        self._marked.setdefault(task, []).append(name)

    def exit_unit(self, task: str, name: str) -> None:
        names = self._marked.get(task, [])
        if name in names:
            names.remove(name)
        if not names:
            self._marked.pop(task, None)

    def unit_of(self, task: str) -> str:
        parts = task.split(".")
        if self.explicit is not False:  # the innermost marked ancestor task decides
            for i in range(len(parts), 0, -1):
                names = self._marked.get(".".join(parts[:i]))
                if names:
                    return names[0]
        explicit = self.explicit if self.explicit is not None else self.explicit_used
        if explicit or parts[0] != "main" or len(parts) < 2:
            return ROOT
        return f"main.{parts[1]}"

    # choosing ------------------------------------------------------------------
    def _rank(self, unit_name: str) -> tuple[int, int]:
        if unit_name in self.order:
            return (self.order.index(unit_name), 0)
        if unit_name == ROOT:
            return (-1, 0)
        return (len(self.order), self.seen.index(unit_name))

    def _choose(self, enabled: list[Event]) -> Event:
        by_unit: dict[str, list[Event]] = {}
        for event in enabled:
            by_unit.setdefault(self.unit_of(event.task), []).append(event)
        for name in by_unit:
            if name != ROOT and name not in self.seen:
                self.seen.append(name)
        if ROOT in by_unit and len(by_unit) > 1:
            self.root_competed = True
        if self.current not in by_unit:
            if self.current is not None:
                self.left.add(self.current)
            chosen_unit = min(by_unit, key=self._rank)
            if chosen_unit in self.left and chosen_unit != ROOT:
                self.interleavings += 1
            self.current = chosen_unit
        events = by_unit[self.current]
        if self._pick is not None:
            return self._pick.choice(events)
        return events[0]


# ---------------------------------------------------------------------------
# Normal forms and diffs


def _jsonable(value: Any) -> Any:
    """A JSON-shaped copy: mappings with string keys, sequences as lists, sets as
    sorted lists, anything else JSON cannot hold as its repr."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Mapping):
        return {_key(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, set | frozenset):
        return sorted((_jsonable(v) for v in value), key=_canon)
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return repr(value)


def _key(key: Any) -> str:
    return key if isinstance(key, str) else repr(key)


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _apply_field(value: Any, path: list[str], spec: FieldSpec) -> Any:
    if path:
        if not isinstance(value, dict) or path[0] not in value:
            return value
        return {**value, path[0]: _apply_field(value[path[0]], path[1:], spec)}
    if callable(spec):
        return _jsonable(spec(value))
    items = value if isinstance(value, list) else [value]
    ordered = sorted(items, key=_canon)
    if spec == "set":
        unique: list[Any] = []
        for item in ordered:
            if not unique or _canon(unique[-1]) != _canon(item):
                unique.append(item)
        return unique
    if spec == "multiset":
        return ordered
    raise ValueError(f"unknown field spec {spec!r}; expected 'set', 'multiset' or a callable")


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict) and value:
        out: dict[str, Any] = {}
        for k, v in value.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out
    return {prefix or "<outcome>": value}


_ABSENT = "<absent>"


def diff(a: Any, b: Any) -> list[tuple[str, Any, Any]]:
    """The leaf paths where two normalised outcomes differ, with both values."""
    fa, fb = _flatten(a), _flatten(b)
    out = []
    for path in sorted(set(fa) | set(fb)):
        va, vb = fa.get(path, _ABSENT), fb.get(path, _ABSENT)
        if _canon(va) != _canon(vb):
            out.append((path, va, vb))
    return out


def _short(value: Any, limit: int = 120) -> str:
    text = _canon(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


# ---------------------------------------------------------------------------
# The serial reference set


@dataclass
class SerialOutcome:
    order: tuple[str, ...]
    outcome: Any  # normalised (JSON-shaped)
    interleaved: bool


@dataclass
class SerialOutcomes:
    """The outcomes of the serial runs of one program under one seed."""

    seed: int | None  # None: no serial run used randomness, valid for every seed
    units: tuple[str, ...]
    total_orders: int
    runs: list[SerialOutcome] = field(default_factory=list)
    failed: int = 0  # serial runs that crashed, deadlocked or declared no outcome
    unstable: bool = False  # the same serial order gave two different outcomes
    errors: list[str] = field(default_factory=list)

    @property
    def orders_run(self) -> int:
        return len({r.order for r in self.runs}) + self.failed

    @property
    def sampled(self) -> bool:
        return self.orders_run < self.total_orders

    @property
    def interleaved(self) -> int:
        return sum(r.interleaved for r in self.runs)

    def distinct(self) -> list[SerialOutcome]:
        seen: dict[str, SerialOutcome] = {}
        for r in self.runs:
            seen.setdefault(_canon(r.outcome), r)
        return list(seen.values())

    def coverage(self) -> str:
        n = len(self.units)
        if self.sampled:
            text = f"sampled {self.orders_run} of {self.total_orders} serial orders of {n} units"
        else:
            text = f"all {self.total_orders} serial orders of {n} units"
        if self.interleaved:
            text += f"; {self.interleaved} runs had to resume a blocked unit"
        if self.failed:
            text += f"; {self.failed} serial runs failed"
        return text


_CACHE: dict[Hashable, SerialOutcomes] = {}


def clear_cache() -> None:
    """Forget every cached serial outcome set."""
    _CACHE.clear()


class OutcomeOracle:
    """A checker that compares a run's declared outcome with the outcomes of the
    program's serial runs (computed lazily, once per seed, and cached).

    - ``max_orders``: enumerate every serial order if there are at most this many;
      otherwise run this many distinct random orders (always including the order the
      units first appeared in) and say so in the violation message.
    - ``fields``: per-field commutativity, as dotted paths into the outcome:
      ``"set"``, ``"multiset"`` or a callable normal form.
    - ``normalize``: applied to the whole outcome before anything else.
    - ``equivalent(a, b)``: replaces equality of normalised outcomes.
    - ``units``: ``"auto"`` (explicit ``tf.unit`` marks if the program uses any, else
      top-level tasks), ``"tasks"`` or ``"explicit"``.
    - ``intra_samples``: extra serial runs per order that pick a random event inside
      the running unit, for units that are internally concurrent.
    """

    __name__ = "outcome_serializability"

    def __init__(
        self,
        program: Program,
        *,
        max_orders: int = 720,
        sample_seed: int = 0,
        fields: Mapping[str, FieldSpec] | None = None,
        normalize: Callable[[Any], Any] | None = None,
        equivalent: Equivalence | None = None,
        units: Literal["auto", "tasks", "explicit"] = "auto",
        intra_samples: int = 0,
        max_steps: int = 10_000,
        block_timeout: float = 10.0,
    ) -> None:
        if max_orders < 1:
            raise ValueError("max_orders must be >= 1")
        if units not in ("auto", "tasks", "explicit"):
            raise ValueError(f"units must be 'auto', 'tasks' or 'explicit', not {units!r}")
        self.program = program
        self.max_orders = max_orders
        self.sample_seed = sample_seed
        self.fields = dict(fields or {})
        self.normalize = normalize
        self.equivalent = equivalent
        self.units = units
        self.intra_samples = intra_samples
        self.max_steps = max_steps
        self.block_timeout = block_timeout

    # normal form -------------------------------------------------------------
    def normal_form(self, outcome: Any) -> Any:
        if self.normalize is not None:
            outcome = self.normalize(outcome)
        value = _jsonable(outcome)
        for path, spec in self.fields.items():
            value = _apply_field(value, path.split(".") if path else [], spec)
        return value

    def same(self, a: Any, b: Any) -> bool:
        if self.equivalent is not None:
            return bool(self.equivalent(a, b))
        return _canon(a) == _canon(b)

    # reference set -----------------------------------------------------------
    def _config(self) -> tuple[Hashable, ...]:
        return (
            self.program,
            self.max_orders,
            self.sample_seed,
            self.units,
            self.intra_samples,
            self.max_steps,
            self.block_timeout,
            self.normalize,  # the objects themselves: an id can be reused once they are freed
            tuple(sorted(self.fields.items(), key=lambda item: item[0])),
        )

    def reference(self, seed: int) -> SerialOutcomes:
        """The serial outcome set for ``seed`` (cached per program, seed and options)."""
        config = self._config()
        for key in ((*config, None), (*config, seed)):
            cached = _CACHE.get(key)
            if cached is not None:
                return cached
        ref = self._compute(seed)
        _CACHE[(*config, ref.seed)] = ref
        return ref

    def _run(self, order: Sequence[str], seed: int, **options: Any) -> tuple[Any, Serial, bool]:
        """One serial run: (raw outcome or None on failure, the strategy, used randomness)."""
        from tanglefuzz.explore import run_schedule

        used: list[bool] = []
        program, strategy = _instrument(self.program, used), Serial(order, **options)
        result = run_schedule(
            program,
            strategy,
            seed=seed,
            checks=(),
            max_steps=self.max_steps,
            block_timeout=self.block_timeout,
        )
        declared = declared_outcome(result.history)
        randomness = any(used) or not used  # not used: the program did not finish
        if result.error is not None or declared is None:
            return (result.error or "no outcome declared"), strategy, randomness
        return _Declared(declared[1]), strategy, randomness

    def _compute(self, seed: int) -> SerialOutcomes:
        explicit = {"tasks": False, "explicit": True}.get(self.units)
        first, probe, randomness = self._run((), seed, explicit=explicit)
        if explicit is None:
            explicit = probe.explicit_used
            if explicit:
                first, probe, randomness = self._run((), seed, explicit=True)
        units = list(probe.seen)
        if probe.root_competed and not explicit:
            # the program's own task does gated work while units run: it is a unit too
            # (with explicit units, unmarked code is coordination and always runs first)
            units.insert(0, ROOT)
        total = math.factorial(len(units))
        orders = _orders(units, self.max_orders, random.Random(f"{self.sample_seed}:{seed}"))
        ref = SerialOutcomes(seed, tuple(units), total)
        for order in orders:
            variants: list[int | None] = [None, *range(self.intra_samples)]
            for variant in variants:
                if order == tuple(units) and variant is None:
                    got, strategy = first, probe
                    again, _, used = self._run(order, seed, explicit=explicit)
                    randomness = randomness or used
                    if isinstance(got, _Declared) and isinstance(again, _Declared):
                        a, b = self.normal_form(got.value), self.normal_form(again.value)
                        if _canon(a) != _canon(b):
                            ref.unstable = True
                            ref.errors.append(f"order {list(order)}: {_short(a)} then {_short(b)}")
                else:
                    got, strategy, used = self._run(order, seed, explicit=explicit, variant=variant)
                    randomness = randomness or used
                if not isinstance(got, _Declared):
                    if variant is None:
                        ref.failed += 1
                    ref.errors.append(f"order {list(order)}: {got}")
                    continue
                normal = self.normal_form(got.value)
                ref.runs.append(SerialOutcome(order, normal, strategy.interleavings > 0))
        if not randomness:
            ref.seed = None
        return ref

    # the check ---------------------------------------------------------------
    def __call__(self, history: History) -> list[Violation]:
        declared = declared_outcome(history)
        if declared is None:
            return []
        seed, raw = declared
        ref = self.reference(seed)
        outcome = self.normal_form(raw)
        if ref.unstable:
            return [
                Violation(
                    UNSTABLE,
                    "a serial order gave different outcomes when run twice, so outcomes are "
                    "not a function of the schedule: " + "; ".join(ref.errors[:3]),
                )
            ]
        if not ref.runs:
            return [
                Violation(
                    UNSTABLE,
                    "no serial run produced an outcome: " + "; ".join(ref.errors[:3]),
                )
            ]
        if any(self.same(outcome, r.outcome) for r in ref.runs):
            return []
        distinct = ref.distinct()
        closest = min(distinct, key=lambda r: len(diff(outcome, r.outcome)))
        changes = diff(outcome, closest.outcome)
        shown = "; ".join(f"{p}: {_short(a, 60)} vs {_short(b, 60)}" for p, a, b in changes[:5])
        if len(changes) > 5:
            shown += f"; and {len(changes) - 5} more"
        order = " -> ".join(closest.order) or "(one unit)"
        message = (
            f"outcome {_short(outcome)} matches none of {len(distinct)} serial outcome(s) "
            f"({ref.coverage()}); closest serial order {order} differs at {shown}"
        )
        return [
            Violation(
                KIND,
                message,
                details={
                    "outcome": outcome,
                    "closest": closest.outcome,
                    "closest_order": list(closest.order),
                    "serial_outcomes": [r.outcome for r in distinct],
                    "coverage": ref.coverage(),
                },
            )
        ]


@dataclass
class _Declared:
    value: Any


def _orders(units: list[str], limit: int, rng: random.Random) -> list[tuple[str, ...]]:
    """Every permutation of ``units`` if there are at most ``limit``, else ``limit``
    distinct random ones starting with the identity."""
    if math.factorial(len(units)) <= limit:
        return list(itertools.permutations(units))
    chosen: dict[tuple[str, ...], None] = {tuple(units): None}
    attempts = 0
    while len(chosen) < limit and attempts < limit * 20:
        attempts += 1
        order = list(units)
        rng.shuffle(order)
        chosen[tuple(order)] = None
    return list(chosen)


def _instrument(program: Program, used: list[bool]) -> Program:
    """Wrap ``program`` for a serial run.

    In asyncio mode every task the program's own task spawns starts with a gate, so a
    unit's code before its first gate does not run at spawn time, concurrently with the
    other units (threads already start with one). The wrapper also notes whether the
    run consumed the seeded randomness (``env.rng``, ``uuid4`` or the ``random``
    module): if no serial run did, one reference set serves every seed."""

    def before(env: Env) -> tuple[Any, Any]:
        return env.rng.getstate(), random.getstate()

    def after(env: Env, states: tuple[Any, Any]) -> None:
        used.append((env.rng.getstate(), random.getstate()) != states)

    if inspect.iscoroutinefunction(program):

        async def run_async(env: Env) -> Any:
            _gate_unit_starts(asyncio.get_running_loop())
            states = before(env)
            out = await program(env)
            after(env, states)
            return out

        return run_async

    def run_sync(env: Env) -> Any:
        states = before(env)
        out = program(env)
        after(env, states)
        return out

    return run_sync


def _gate_unit_starts(loop: asyncio.AbstractEventLoop) -> None:
    if not isinstance(loop, TangleLoop):
        return
    original = loop.get_task_factory()

    def factory(
        loop_: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, Any], **kwargs: Any
    ) -> asyncio.Task[Any]:
        parent = asyncio.current_task(loop_)
        if parent is not None and loop.task_name(parent) == "main":
            coro = _started(coro)
        if original is None:
            return asyncio.Task(coro, loop=loop_, **kwargs)
        return original(loop_, coro, **kwargs)  # type: ignore[return-value]

    loop.set_task_factory(factory)  # type: ignore[arg-type]


async def _started(coro: Coroutine[Any, Any, Any]) -> Any:
    try:
        await gate(GateKind.THREAD, None, start="unit")
    except BaseException:
        coro.close()
        raise
    return await coro
