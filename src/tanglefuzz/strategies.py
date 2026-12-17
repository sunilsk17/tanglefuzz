"""Scheduling strategies (docs/DESIGN.md, section 2.6).

At each quiescent point the controller passes the currently enabled events to
:meth:`Strategy.choose`, which returns the one to release. A strategy is reset with a
seed before each schedule; the same seed and the same sequence of enabled sets always
produce the same choices.
"""

from __future__ import annotations

import random
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

from tanglefuzz.events import Event, History


class Strategy(ABC):
    """Base class for all strategies."""

    name: str = "strategy"

    def __init__(self) -> None:
        self.rng = random.Random(0)
        self.step = 0

    def reset(self, seed: int) -> None:
        """Start a new schedule."""
        self.rng = random.Random(seed)
        self.step = 0

    def choose(self, enabled: Sequence[Event]) -> Event:
        """Pick the event to release next. ``enabled`` must be non-empty."""
        if not enabled:
            raise ValueError("choose() needs at least one enabled event")
        # Sort by id so the result never depends on the caller's ordering.
        ordered = sorted(enabled, key=lambda e: e.id)
        chosen = self._choose(ordered)
        self.step += 1
        return chosen

    @abstractmethod
    def _choose(self, enabled: list[Event]) -> Event: ...

    def observe(self, steps: int) -> None:
        """Called after each schedule with its number of scheduling steps."""
        return None

    def begin(self) -> None:
        """Called by :func:`~tanglefuzz.explore` before its first schedule."""
        return None

    def attach(self, controller: Any) -> None:
        """Called by the controller of each schedule when it is created, so a strategy
        can look at the history recorded between its choices."""
        return None

    def feedback(self, trace: Sequence[Event], history: History) -> None:
        """Called by :func:`~tanglefuzz.explore` after each schedule with its trace and
        history (coverage-guided strategies learn from it)."""
        return None

    @property
    def exhausted(self) -> bool:
        """True once a systematic strategy has explored its whole search space."""
        return False


class Fifo(Strategy):
    """Always the oldest pending event. Approximates the framework's default order and
    is the target the shrinker minimizes towards."""

    name = "fifo"

    def _choose(self, enabled: list[Event]) -> Event:
        return enabled[0]


class RandomWalk(Strategy):
    """Uniform choice among enabled events."""

    name = "random"

    def _choose(self, enabled: list[Event]) -> Event:
        return self.rng.choice(enabled)


class PCT(Strategy):
    """Probabilistic Concurrency Testing (Burckhardt et al., ASPLOS 2010).

    Each task gets a random priority above ``depth``; the highest-priority task runs.
    ``depth - 1`` change points are drawn from the first ``k`` steps; at the j-th of
    them, the running task's priority drops to j, below every initial priority. ``k`` is
    ``max_steps`` if given, else the longest schedule seen so far (10 before the first),
    as the PCT paper estimates it from a run.
    A bug of depth ``d`` is found with probability at least 1 / (n * k**(d-1)) for n
    tasks and k steps. Tasks appear dynamically, so initial priorities are drawn when a
    task is first seen.
    """

    name = "pct"

    def __init__(self, depth: int = 3, max_steps: int | None = None) -> None:
        super().__init__()
        if depth < 1:
            raise ValueError("depth must be >= 1")
        if max_steps is not None and max_steps < 1:
            raise ValueError("max_steps must be >= 1")
        self.depth = depth
        self.max_steps = max_steps
        self._observed = 0
        self._priority: dict[str, float] = {}
        self._change_points: dict[int, int] = {}

    def reset(self, seed: int) -> None:
        super().reset(seed)
        self._priority = {}
        k = self.max_steps or self._observed or 10
        n_points = min(self.depth - 1, k)
        steps = self.rng.sample(range(k), n_points)
        # The order of the sample is random, so the labels 1..d-1 are assigned at random.
        self._change_points = {step: label for label, step in enumerate(steps, start=1)}

    def observe(self, steps: int) -> None:
        self._observed = max(self._observed, steps)

    def _priority_of(self, task: str) -> float:
        if task not in self._priority:
            # Distinct with probability 1 and always above every change-point label.
            self._priority[task] = self.depth + self.rng.random()
        return self._priority[task]

    def _choose(self, enabled: list[Event]) -> Event:
        chosen = max(enabled, key=lambda e: (self._priority_of(e.task), -e.id))
        label = self._change_points.get(self.step)
        if label is not None:
            self._priority[chosen.task] = float(label)
        return chosen


class POS(Strategy):
    """Partial Order Sampling (Yuan, Yang, Gu, CAV 2018).

    Every pending event gets a random priority and the highest runs. After an event
    runs, only the pending events that race with it get fresh priorities, which
    approximates uniform sampling over partial orders rather than over interleavings.
    """

    name = "pos"

    def __init__(self) -> None:
        super().__init__()
        self._priority: dict[int, float] = {}

    def reset(self, seed: int) -> None:
        super().reset(seed)
        self._priority = {}

    def _priority_of(self, event: Event) -> float:
        if event.id not in self._priority:
            self._priority[event.id] = self.rng.random()
        return self._priority[event.id]

    def _choose(self, enabled: list[Event]) -> Event:
        chosen = max(enabled, key=lambda e: (self._priority_of(e), -e.id))
        self._priority.pop(chosen.id, None)
        for other in enabled:
            if other.id != chosen.id and other.conflicts_with(chosen):
                self._priority[other.id] = self.rng.random()
        return chosen


class ScheduleDiverged(LookupError):
    """A recorded schedule cannot be followed: the program did not reach the same choice
    points. Distinct from a ``KeyError``/``IndexError`` raised by the program itself,
    which is reported as a crash."""


class Replay(Strategy):
    """Re-run a recorded schedule: release events by id in the recorded order.

    Raises :class:`ScheduleDiverged` if a recorded event is not enabled, which means the
    program did not behave the same way under the same schedule.
    """

    name = "replay"

    def __init__(self, choices: Sequence[int]) -> None:
        super().__init__()
        self.choices = list(choices)

    def _choose(self, enabled: list[Event]) -> Event:
        if self.step >= len(self.choices):
            raise ScheduleDiverged(f"schedule has only {len(self.choices)} recorded steps")
        wanted = self.choices[self.step]
        for event in enabled:
            if event.id == wanted:
                return event
        ids = [e.id for e in enabled]
        raise ScheduleDiverged(f"step {self.step}: event {wanted} is not enabled (enabled: {ids})")


class Guided(Strategy):
    """Follow a plan of event ids where it applies and take the oldest event otherwise.
    The shrinker uses it to drop scheduling decisions: a ``None`` entry (or a planned
    event that is not enabled) falls back to FIFO. ``preemptions`` counts the steps
    where the choice was not the oldest enabled event."""

    name = "guided"

    def __init__(self, plan: Sequence[int | None]) -> None:
        super().__init__()
        self.plan = list(plan)
        self.preemptions: list[int] = []

    def reset(self, seed: int) -> None:
        super().reset(seed)
        self.preemptions = []

    def _choose(self, enabled: list[Event]) -> Event:
        chosen = enabled[0]
        if self.step < len(self.plan) and self.plan[self.step] is not None:
            for event in enabled:
                if event.id == self.plan[self.step]:
                    chosen = event
                    break
        if chosen is not enabled[0]:
            self.preemptions.append(self.step)
        return chosen


_STRATEGIES: dict[str, type[Strategy]] = {cls.name: cls for cls in (Fifo, RandomWalk, PCT, POS)}


def make_strategy(name: str, **options: Any) -> Strategy:
    """Build a strategy by name: ``fifo``, ``random``, ``pct``, ``pos``, or one of
    :mod:`tanglefuzz.search`: ``dpor``, ``dfs``, ``cover``."""
    from tanglefuzz.search import STRATEGIES as SEARCH

    known: dict[str, Any] = {**_STRATEGIES, **SEARCH}
    try:
        cls = known[name]
    except KeyError:
        names = ", ".join(sorted(known))
        raise ValueError(f"unknown strategy {name!r}; expected one of: {names}") from None
    strategy: Strategy = cls(**options)
    return strategy
