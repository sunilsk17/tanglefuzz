"""A tiny scheduler simulator for testing strategies without asyncio.

Each task is a fixed list of (kind, key) steps. A task's next step is its enabled
event; the strategy picks which enabled event runs. Event ids are assigned in the order
events become enabled, as the real controller will do.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from tanglefuzz.events import Event, GateKind
from tanglefuzz.strategies import Strategy

Program = Mapping[str, Sequence[tuple[GateKind, str | None]]]


def run(program: Program, strategy: Strategy, seed: int) -> list[Event]:
    strategy.reset(seed)
    position = dict.fromkeys(program, 0)
    next_id = 0
    pending: dict[str, Event] = {}

    def enable(task: str) -> None:
        nonlocal next_id
        steps = program[task]
        if position[task] < len(steps):
            kind, key = steps[position[task]]
            pending[task] = Event(next_id, task, kind, key)
            next_id += 1

    for task in program:
        enable(task)

    trace: list[Event] = []
    while pending:
        chosen = strategy.choose(list(pending.values()))
        assert pending[chosen.task] is chosen
        trace.append(chosen)
        del pending[chosen.task]
        position[chosen.task] += 1
        enable(chosen.task)
    return trace


LOST_UPDATE: Program = {
    "a": [(GateKind.STATE_READ, "x"), (GateKind.STATE_WRITE, "x")],
    "b": [(GateKind.STATE_READ, "x"), (GateKind.STATE_WRITE, "x")],
}


def has_lost_update(trace: Sequence[Event]) -> bool:
    """Both tasks read x before either writes it."""
    for reads, event in enumerate(trace):
        if event.kind is GateKind.STATE_WRITE:
            return reads == 2
    return False
