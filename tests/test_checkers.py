from __future__ import annotations

from tanglefuzz import checkers
from tanglefuzz.events import History, OpType


def w(h: History, txn: str, key: str, wid: str) -> None:
    h.record(txn, OpType.OK, "write", key=key, write_id=wid, txn=txn)


def r(h: History, txn: str, key: str, wid: str | None) -> None:
    h.record(txn, OpType.OK, "read", key=key, write_id=wid, txn=txn)


def kinds(vs: list[checkers.Violation]) -> list[str]:
    return [v.kind for v in vs]


def test_serial_history_is_clean() -> None:
    h = History()
    r(h, "a", "x", None)
    w(h, "a", "x", "w1")
    r(h, "b", "x", "w1")
    w(h, "b", "x", "w2")
    assert checkers.serializability(h) == []


def test_lost_update_is_g_single() -> None:
    h = History()
    r(h, "a", "x", None)
    r(h, "b", "x", None)
    w(h, "a", "x", "w1")
    w(h, "b", "x", "w2")
    (v,) = checkers.serializability(h)
    assert v.kind == "G-single"
    assert v.details["label"] == "lost update"


def test_write_skew_is_g2() -> None:
    # Each reads both claims, sees none, and claims a different key.
    h = History()
    for t in ("a", "b"):
        r(h, t, "x", None)
        r(h, t, "y", None)
    w(h, "a", "x", "w1")
    w(h, "b", "y", "w2")
    (v,) = checkers.serializability(h)
    assert v.kind == "G2"


def test_g0_write_cycle() -> None:
    h = History()
    w(h, "a", "x", "w1")
    w(h, "b", "x", "w2")
    w(h, "b", "y", "w3")
    w(h, "a", "y", "w4")
    assert kinds(checkers.serializability(h)) == ["G0"]


def test_g1c_information_cycle() -> None:
    h = History()
    w(h, "a", "x", "w1")
    r(h, "b", "x", "w1")
    w(h, "b", "y", "w2")
    r(h, "a", "y", "w2")
    assert kinds(checkers.serializability(h)) == ["G1c"]


def test_g1a_and_g1b() -> None:
    h = History()
    w(h, "a", "x", "w1")
    r(h, "b", "x", "w1")
    w(h, "a", "x", "w2")
    h.record("a", OpType.FAIL, "txn", txn="a")
    assert sorted(kinds(checkers.dirty_reads(h))) == ["G1a", "G1b"]


def test_stale_read() -> None:
    h = History()
    w(h, "a", "x", "w1")
    r(h, "b", "x", None)  # b began after w1 but saw the initial value
    assert kinds(checkers.stale_reads(h)) == ["stale-read"]
    h2 = History()
    r(h2, "b", "x", None)
    w(h2, "a", "x", "w1")
    assert checkers.stale_reads(h2) == []


def tool(h: History, call: str, ok: bool = True, **info: object) -> None:
    h.record("t", OpType.OK if ok else OpType.FAIL, "tool", key=call, value={"name": call, **info})


def test_tool_effect_order() -> None:
    h = History()
    tool(h, "c1", batch=1, index=1)
    tool(h, "c0", batch=1, index=0)
    tool(h, "d0", batch=2, index=0)
    assert kinds(checkers.tool_effect_order(h)) == ["A6-tool-effect-reordering"]


def test_effect_ledger() -> None:
    h = History()
    tool(h, "c1")
    tool(h, "c2")
    tool(h, "c2")
    h.record("t", OpType.OK, "persist", key="c2")
    h.record("t", OpType.OK, "persist", key="c3")
    assert sorted(kinds(checkers.effect_ledger(h))) == [
        "duplicate-effect",
        "lost-effect",
        "phantom-record",
    ]


def test_effect_ledger_skipped_without_persistence() -> None:
    h = History()
    tool(h, "c1")
    assert checkers.effect_ledger(h) == []


def test_ledger_with_empty_snapshot_reports_lost_effect() -> None:
    h = History()
    h.record("a", OpType.INVOKE, "tool", key="c1")
    h.record("a", OpType.OK, "tool", key="c1")
    assert checkers.effect_ledger(h) == []  # nothing inspected: no claim
    h.record("main", OpType.OK, "persist", key=None)
    assert [v.kind for v in checkers.effect_ledger(h)] == ["lost-effect"]


def test_ledger_persisted_failed_or_indeterminate_call_is_not_phantom() -> None:
    # a failed or cancelled call ran (or may have): its persisted result is no phantom
    h = History()
    tool(h, "c1", ok=False)
    h.record("t", OpType.INFO, "tool", key="c2", value={"name": "c2"})
    h.record("t", OpType.OK, "persist", key="c1")
    h.record("t", OpType.OK, "persist", key="c2")
    assert checkers.effect_ledger(h) == []


def test_budget_float_rounding_is_not_an_overdraw() -> None:
    h = History()
    h.record("a", OpType.INVOKE, "budget", key="b", value={"initial": 0.3})
    h.record("a", OpType.OK, "budget", key="b", value={"debit": 0.1})
    h.record("a", OpType.OK, "budget", key="b", value={"debit": 0.2})
    h.record("a", OpType.INFO, "budget", key="b", value={"balance": 0.3 - 0.1 - 0.2})
    assert checkers.budget_invariant(h) == []
    h.record("a", OpType.OK, "budget", key="b", value={"debit": 0.01})
    assert kinds(checkers.budget_invariant(h)) == ["budget-overdraw"]


def test_serializability_handles_long_write_chains() -> None:
    h = History()
    for i in range(5000):
        w(h, f"t{i}", "x", f"w{i}")
    assert checkers.serializability(h) == []
    r(h, "t0", "x", "w4999")  # t0 read the last version: a G1c cycle through 5000 txns
    assert kinds(checkers.serializability(h)) == ["G1c"]
