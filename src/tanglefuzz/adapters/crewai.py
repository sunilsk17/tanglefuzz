"""CrewAI adapter (Flows).

CrewAI runs a Flow on an event loop and its sync methods on worker threads
(``asyncio.to_thread``); listeners of one trigger run concurrently and share
``self.state`` with no locking. Run Flow programs in **thread mode** (write the program
as a plain ``def``): the worker threads and the loop are then under control.

While a schedule runs, ``Flow.state`` returns a proxy that records every read and write
of a state field as ``flow.<field>`` (``flow#2.<field>`` and so on for further Flow
instances in the same run); in thread mode a read is also a scheduling point,
so a read-modify-write such as ``self.state["n"] += 1`` can interleave with a sibling
listener's. Works for dict and Pydantic-model state.

CrewAI needs ``openai<3``, which conflicts with the OpenAI Agents SDK: it has its own
dependency group (``uv sync --no-default-groups --group dev --group crewai``).

During a run the CrewAI event bus drops events: it is observability plumbing with its
own loop thread and executor, so user event handlers do not run under tanglefuzz.
The state of CrewAI's own agent executors (``AgentExecutor`` is a Flow) is not
tracked: one executor's loop thread and its worker threads hand that state to each
other in turn, which a thread-per-transaction history would report as G1c. Flows
also get no auto-created memory (it is LanceDB, driven by native threads).
"""

from __future__ import annotations

import contextlib
import os
import random
from collections.abc import Iterator
from typing import Any

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

from tanglefuzz.adapters import missing_framework

try:
    from crewai.agents.agent_executor import AgentExecutor
    from crewai.events.event_bus import crewai_event_bus
    from crewai.flow.flow import Flow
    from crewai.flow.persistence.base import FlowPersistence
except ImportError as exc:  # pragma: no cover (depends on what is installed)
    raise missing_framework("CrewAI", "crewai", exc) from exc

from tanglefuzz.controller import Clock, current, gate_sync, register_runtime_patch
from tanglefuzz.events import GateKind

_UNTRACKED = frozenset({"id"})


class TrackedState:
    """Records reads and writes of a flow's state fields (dict items or attributes)."""

    def __init__(self, target: Any, prefix: str = "flow") -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_prefix", prefix)

    def _unwrap(self) -> Any:
        """The raw state (CrewAI persistence unwraps state proxies this way)."""
        return object.__getattribute__(self, "_target")

    # recording --------------------------------------------------------------
    def _read(self, name: str, value: Any) -> None:
        if name in _UNTRACKED or name.startswith("_"):
            return
        ctl = current()
        if ctl is not None:
            key = f"{object.__getattribute__(self, '_prefix')}.{name}"
            ctl.read(key, _summary(value))
            gate_sync(GateKind.STATE_READ, key)

    def _write(self, name: str, value: Any) -> None:
        if name in _UNTRACKED or name.startswith("_"):
            return
        ctl = current()
        if ctl is not None:
            ctl.write(f"{object.__getattribute__(self, '_prefix')}.{name}", _summary(value))

    # attribute state (Pydantic models) ---------------------------------------
    def __getattr__(self, name: str) -> Any:
        value = getattr(object.__getattribute__(self, "_target"), name)
        if not callable(value):
            self._read(name, value)
        return value

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(object.__getattribute__(self, "_target"), name, value)
        self._write(name, value)

    # dict state ---------------------------------------------------------------
    def __getitem__(self, key: str) -> Any:
        value = object.__getattribute__(self, "_target")[key]
        self._read(str(key), value)
        return value

    def __setitem__(self, key: str, value: Any) -> None:
        object.__getattribute__(self, "_target")[key] = value
        self._write(str(key), value)

    def __delitem__(self, key: str) -> None:
        del object.__getattribute__(self, "_target")[key]
        self._write(str(key), None)

    def get(self, key: str, default: Any = None) -> Any:
        target = object.__getattribute__(self, "_target")
        value = target.get(key, default) if isinstance(target, dict) else default
        self._read(str(key), value)
        return value

    def __contains__(self, key: object) -> bool:
        return key in object.__getattribute__(self, "_target")

    def __iter__(self) -> Iterator[Any]:
        return iter(object.__getattribute__(self, "_target"))

    def __len__(self) -> int:
        return len(object.__getattribute__(self, "_target"))

    def __repr__(self) -> str:
        return f"TrackedState({object.__getattribute__(self, '_target')!r})"


def _summary(value: Any) -> Any:
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple, dict, set)):
        return f"{type(value).__name__}[{len(value)}]"
    return type(value).__name__


def _subclasses(cls: type) -> list[type]:
    out: list[type] = []
    sub: type
    for sub in cls.__subclasses__():
        out.append(sub)
        out.extend(_subclasses(sub))
    return out


def _gated_save(real: Any) -> Any:
    def save_state(self: Any, flow_uuid: str, method_name: str, state_data: Any) -> Any:
        gate_sync(GateKind.PERSIST_WRITE, f"flow-persist:{flow_uuid}", method=method_name)
        return real(self, flow_uuid, method_name, state_data)

    return save_state


def _prefix_for(flow: Any) -> str:
    """``flow`` for the first Flow instance seen in a run, then ``flow#2``, ``flow#3``:
    concurrent flows (each agent's executor is one) must not share state keys."""
    ctl = current()
    assert ctl is not None
    seen: list[Any] = ctl.meta.setdefault("crewai.flows", [])
    for i, other in enumerate(seen):
        if other is flow:
            return "flow" if i == 0 else f"flow#{i + 1}"
    seen.append(flow)
    return "flow" if len(seen) == 1 else f"flow#{len(seen)}"


def _owner_of_state() -> type:
    for cls in Flow.__mro__:
        if "state" in cls.__dict__:
            found: type = cls
            return found
    raise RuntimeError("no Flow class defines `state`")


@register_runtime_patch
@contextlib.contextmanager
def _tracked_flow_state(rng: random.Random, clock: Clock) -> Iterator[None]:
    owner = _owner_of_state()
    real = owner.__dict__["state"]

    def state(self: Any) -> Any:
        inner = real.__get__(self, type(self))
        if current() is None or isinstance(self, AgentExecutor):
            return inner
        return TrackedState(inner, _prefix_for(self))

    bus = type(crewai_event_bus)
    real_emit, real_flush = bus.emit, bus.flush
    setattr(owner, "state", property(state))  # noqa: B010
    # the event bus is observability plumbing with its own loop thread and executor;
    # events are dropped during a run (user event handlers do not run under tanglefuzz)
    bus.emit = lambda self, source, event: None  # type: ignore[method-assign,assignment]
    bus.flush = lambda self, timeout=30.0: True  # type: ignore[method-assign,assignment]
    # auto-created flow memory opens LanceDB, whose futures complete on native threads
    # tanglefuzz cannot see; flows under test get no implicit memory
    had_skip = "_skip_auto_memory" in Flow.__dict__
    old_skip = Flow.__dict__.get("_skip_auto_memory")
    Flow._skip_auto_memory = True  # type: ignore[attr-defined]
    # persisting a state snapshot is a scheduling point (between snapshot and write)
    saved = [
        (cls, cls.__dict__["save_state"])
        for cls in _subclasses(FlowPersistence)
        if "save_state" in cls.__dict__
    ]
    for cls, real_save in saved:
        setattr(cls, "save_state", _gated_save(real_save))  # noqa: B010
    try:
        yield
    finally:
        setattr(owner, "state", real)  # noqa: B010
        bus.emit, bus.flush = real_emit, real_flush  # type: ignore[method-assign]
        for cls, real_save in saved:
            setattr(cls, "save_state", real_save)  # noqa: B010
        if had_skip:
            Flow._skip_auto_memory = old_skip  # type: ignore[attr-defined]
        else:
            del Flow._skip_auto_memory  # type: ignore[attr-defined]
