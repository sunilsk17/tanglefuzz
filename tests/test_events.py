from __future__ import annotations

import json

import pytest

from tanglefuzz.events import Event, GateKind, History, OpType


@pytest.mark.parametrize(
    ("kind_a", "kind_b", "expected"),
    [
        (GateKind.STATE_READ, GateKind.STATE_READ, False),
        (GateKind.STATE_READ, GateKind.STATE_WRITE, True),
        (GateKind.STATE_WRITE, GateKind.STATE_WRITE, True),
        (GateKind.TOOL_COMMIT, GateKind.STATE_READ, True),
        (GateKind.PERSIST_WRITE, GateKind.STATE_READ, True),
    ],
)
def test_conflicts_on_same_key(kind_a: GateKind, kind_b: GateKind, expected: bool) -> None:
    a = Event(0, "a", kind_a, "k")
    b = Event(1, "b", kind_b, "k")
    assert a.conflicts_with(b) is expected
    assert b.conflicts_with(a) is expected


def test_no_conflict_across_keys_without_key_or_within_a_task() -> None:
    w = Event(0, "a", GateKind.STATE_WRITE, "k")
    assert not w.conflicts_with(Event(1, "b", GateKind.STATE_WRITE, "other"))
    assert not w.conflicts_with(Event(2, "b", GateKind.LLM_DELIVER))
    assert not w.conflicts_with(Event(3, "a", GateKind.STATE_WRITE, "k"))


def test_event_equality_ignores_detail() -> None:
    assert Event(0, "a", GateKind.ROUTE, detail={"x": 1}) == Event(0, "a", GateKind.ROUTE)


def test_history_records_in_order_with_logical_time() -> None:
    h = History()
    h.record("a", OpType.INVOKE, "write", key="x", value=1, write_id="a:1")
    h.record("b", OpType.INVOKE, "read", key="x")
    h.record("a", OpType.OK, "write", key="x", value=1, write_id="a:1")
    assert [op.time for op in h] == [0, 1, 2]
    assert len(h.by_process("a")) == 2
    assert h[2].type is OpType.OK


def test_history_jsonl_round_trips() -> None:
    h = History()
    h.record("a", OpType.INFO, "tool", key="ticket-1", value={"status": "timeout"})
    lines = h.to_jsonl().splitlines()
    assert json.loads(lines[0]) == {
        "index": 0,
        "time": 0,
        "process": "a",
        "type": "info",
        "f": "tool",
        "key": "ticket-1",
        "value": {"status": "timeout"},
    }
