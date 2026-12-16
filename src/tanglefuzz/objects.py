"""Instrumented shared objects for tests and adapters.

:class:`SharedState` is a key-value register store. Its async methods park at a gate
before each access, so the controller decides who reads and writes first; every access
is recorded in the history for the checkers. The sync methods only record.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from tanglefuzz.controller import current, gate
from tanglefuzz.events import GateKind


class SharedState:
    def __init__(self, name: str = "state", initial: Mapping[str, Any] | None = None) -> None:
        self.name = name
        self._data: dict[str, Any] = dict(initial or {})

    def _key(self, key: str) -> str:
        return f"{self.name}.{key}"

    # gated (async) -----------------------------------------------------------
    async def get(self, key: str, default: Any = None) -> Any:
        await gate(GateKind.STATE_READ, self._key(key))
        return self.peek(key, default)

    async def set(self, key: str, value: Any) -> None:
        await gate(GateKind.STATE_WRITE, self._key(key))
        self.poke(key, value)

    # recorded only (sync) ----------------------------------------------------
    def peek(self, key: str, default: Any = None) -> Any:
        value = self._data.get(key, default)
        controller = current()
        if controller is not None:
            controller.read(self._key(key), value)
        return value

    def poke(self, key: str, value: Any) -> None:
        self._data[key] = value
        controller = current()
        if controller is not None:
            controller.write(self._key(key), value)

    # plain access, never recorded ------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        return dict(self._data)

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)


class Budget:
    """Records a shared numeric budget for :func:`tanglefuzz.checkers.budget_invariant`.

    It holds no balance itself: the application keeps its balance wherever it likes and
    reports what it really spent (:meth:`debit`) and what it stores (:meth:`balance`).
    """

    def __init__(self, name: str, initial: float) -> None:
        self.name = name
        self.initial = initial
        controller = current()
        if controller is not None:
            controller.budget_open(name, initial)

    def debit(self, amount: float) -> None:
        controller = current()
        if controller is not None:
            controller.debit(self.name, amount)

    def balance(self, value: float) -> None:
        controller = current()
        if controller is not None:
            controller.budget_balance(self.name, value)
