"""Event and history model.

An :class:`Event` is what a parked task reports at a gate: the controller picks which
pending event runs next. An :class:`Op` is a Jepsen-style history entry recorded as
runs execute; the checkers work on a :class:`History` of ops.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class GateKind(StrEnum):
    """Boundary points where a controlled task parks (docs/SCOPE.md, section 4.1)."""

    LLM_DELIVER = "llm.deliver"
    TOOL_START = "tool.start"
    TOOL_COMMIT = "tool.commit"
    STATE_READ = "state.read"
    STATE_WRITE = "state.write"
    PERSIST_WRITE = "persist.write"
    ROUTE = "route"
    THREAD = "thread.run"
    BLOCK = "sync.block"  # thread mode: a contended lock, a join, a sleep, a wait
    CRASH = "crash"

    @property
    def is_write(self) -> bool:
        return self in _WRITE_KINDS


_WRITE_KINDS = frozenset({GateKind.STATE_WRITE, GateKind.PERSIST_WRITE, GateKind.TOOL_COMMIT})


@dataclass(frozen=True, slots=True)
class Event:
    """A pending step of one controlled task, waiting at a gate.

    ``id`` is assigned by the controller in creation order and is unique within a run.
    ``task`` is the logical task (agent, branch or tool call) the event belongs to.
    ``key`` names the shared object the step touches, if any.
    """

    id: int
    task: str
    kind: GateKind
    key: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict, compare=False, hash=False)

    def conflicts_with(self, other: Event) -> bool:
        """True if the two events race: same object and at least one writes it.

        Two events of the same task never conflict: program order already fixes them.
        """
        if self.task == other.task or self.key is None or self.key != other.key:
            return False
        return self.kind.is_write or other.kind.is_write


class OpType(StrEnum):
    """Jepsen operation types. ``INFO`` means the outcome is indeterminate."""

    INVOKE = "invoke"
    OK = "ok"
    FAIL = "fail"
    INFO = "info"


@dataclass(frozen=True, slots=True)
class Op:
    """One history entry.

    ``time`` is the controller's logical clock, never wall-clock time. ``write_id`` is
    unique per write so every read can be traced back to the write that produced it.
    ``session`` and ``tenant`` are the optional tags set by :func:`tanglefuzz.session`
    and :func:`tanglefuzz.tenant` while the op was recorded.
    """

    index: int
    time: int
    process: str
    type: OpType
    f: str
    key: str | None = None
    value: Any = None
    write_id: str | None = None
    txn: str | None = None
    session: str | None = None
    tenant: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "index": self.index,
            "time": self.time,
            "process": self.process,
            "type": self.type.value,
            "f": self.f,
        }
        if self.key is not None:
            out["key"] = self.key
        if self.value is not None:
            out["value"] = self.value
        if self.write_id is not None:
            out["write_id"] = self.write_id
        if self.txn is not None:
            out["txn"] = self.txn
        if self.session is not None:
            out["session"] = self.session
        if self.tenant is not None:
            out["tenant"] = self.tenant
        return out


class History:
    """An append-only, ordered list of ops with a logical clock."""

    def __init__(self) -> None:
        self._ops: list[Op] = []

    def __len__(self) -> int:
        return len(self._ops)

    def __iter__(self) -> Iterator[Op]:
        return iter(self._ops)

    def __getitem__(self, index: int) -> Op:
        return self._ops[index]

    def record(
        self,
        process: str,
        type: OpType,
        f: str,
        *,
        key: str | None = None,
        value: Any = None,
        write_id: str | None = None,
        txn: str | None = None,
        session: str | None = None,
        tenant: str | None = None,
    ) -> Op:
        index = len(self._ops)
        op = Op(index, index, process, type, f, key, value, write_id, txn, session, tenant)
        self._ops.append(op)
        return op

    def by_process(self, process: str) -> list[Op]:
        return [op for op in self._ops if op.process == process]

    def to_jsonl(self) -> str:
        return "".join(json.dumps(op.to_dict(), sort_keys=True) + "\n" for op in self._ops)
