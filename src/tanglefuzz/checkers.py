"""History checkers (docs/SCOPE.md, section 4.6).

Every checker takes a :class:`~tanglefuzz.events.History` and returns a list of
:class:`Violation`. Because tanglefuzz records every write with a unique id in the order
it really happened, the version order of each key is known exactly and Adya's direct
serialization graph is built without inference.

History conventions (written by :class:`~tanglefuzz.controller.Controller`):

- ``f="read"``: ``key``, ``write_id`` = version read (None for the initial value)
- ``f="write"``: ``key``, ``write_id`` = new version
- ``f="tool"``: ``key`` = call id; ``invoke`` at start, ``ok``/``fail`` at commit;
  ``value`` holds ``name`` and optionally ``batch`` and ``index`` (issue order)
- ``f="persist"``: ``key`` = call id present in persisted history
- ``f="txn"`` with type ``fail``: the transaction ``txn`` aborted
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from tanglefuzz.events import History, Op, OpType

Checker = Callable[[History], list["Violation"]]


@dataclass(frozen=True)
class Violation:
    """A named property violation found in one history."""

    kind: str
    message: str
    ops: tuple[int, ...] = ()
    details: dict[str, Any] = field(default_factory=dict, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "message": self.message, "ops": list(self.ops)}

    def __str__(self) -> str:
        return f"{self.kind}: {self.message}"


# ---------------------------------------------------------------------------
# Transactions and the dependency graph


@dataclass
class _Txn:
    name: str
    first: int
    reads: list[Op] = field(default_factory=list)
    writes: list[Op] = field(default_factory=list)
    aborted: bool = False


def _transactions(history: History) -> dict[str, _Txn]:
    txns: dict[str, _Txn] = {}
    for op in history:
        if op.txn is None:
            continue
        txn = txns.setdefault(op.txn, _Txn(op.txn, op.index))
        if op.f == "read":
            txn.reads.append(op)
        elif op.f == "write":
            txn.writes.append(op)
        elif op.f == "txn" and op.type is OpType.FAIL:
            txn.aborted = True
    return txns


Edge = tuple[str, str, str, str]  # (from txn, to txn, edge type, key)


def dependency_graph(history: History) -> list[Edge]:
    """Adya's DSG edges: ww (next version), wr (read from), rw (anti-dependency)."""
    txns = _transactions(history)
    writer: dict[str, str] = {}
    order: dict[str, list[str]] = defaultdict(list)  # key -> versions in write order
    for txn in txns.values():
        for op in txn.writes:
            assert op.write_id is not None
            assert op.key is not None
            writer[op.write_id] = txn.name
    for op in history:
        if op.f == "write" and op.txn is not None and op.key is not None:
            assert op.write_id is not None
            order[op.key].append(op.write_id)

    edges: set[Edge] = set()
    for key, versions in order.items():
        for a, b in itertools.pairwise(versions):
            if writer[a] != writer[b]:
                edges.add((writer[a], writer[b], "ww", key))
    for txn in txns.values():
        for op in txn.reads:
            assert op.key is not None
            versions = order.get(op.key, [])
            if op.write_id is not None and op.write_id in writer:
                src = writer[op.write_id]
                if src != txn.name:
                    edges.add((src, txn.name, "wr", op.key))
                position = versions.index(op.write_id) if op.write_id in versions else -1
            else:
                position = -1
            # Adya: the transaction that installed the next version anti-depends on us.
            if position + 1 < len(versions):
                nxt = versions[position + 1]
                if writer[nxt] != txn.name:
                    edges.add((txn.name, writer[nxt], "rw", op.key))
    return sorted(edges)


def _find_cycle(nodes: Iterable[str], edges: list[Edge]) -> list[Edge] | None:
    """Return the edges of one cycle in the graph, or None."""
    adj: dict[str, list[Edge]] = defaultdict(list)
    for e in edges:
        adj[e[0]].append(e)
    color: dict[str, int] = {}
    stack: list[Edge] = []

    def visit(node: str) -> list[Edge] | None:
        color[node] = 1
        for edge in adj[node]:
            nxt = edge[1]
            if color.get(nxt) == 1:
                stack.append(edge)
                start = next(i for i, e in enumerate(stack) if e[0] == nxt)
                return stack[start:]
            if color.get(nxt, 0) == 0:
                stack.append(edge)
                found = visit(nxt)
                if found is not None:
                    return found
                stack.pop()
        color[node] = 2
        return None

    for node in sorted(set(nodes)):
        if color.get(node, 0) == 0:
            found = visit(node)
            if found is not None:
                return found
    return None


def _path_exists(src: str, dst: str, edges: list[Edge]) -> list[Edge] | None:
    adj: dict[str, list[Edge]] = defaultdict(list)
    for e in edges:
        adj[e[0]].append(e)
    frontier: list[tuple[str, list[Edge]]] = [(src, [])]
    seen = {src}
    while frontier:
        node, path = frontier.pop(0)
        if node == dst:
            return path
        for e in adj[node]:
            if e[1] not in seen:
                seen.add(e[1])
                frontier.append((e[1], [*path, e]))
    return None


def _describe(cycle: list[Edge]) -> str:
    return " -> ".join(f"{a} -{t}({k})->" for a, _, t, k in cycle) + f" {cycle[0][0]}"


def serializability(history: History) -> list[Violation]:
    """Report the most specific Adya cycle present: G0, G1c, G-single (including lost
    update), or G2."""
    edges = dependency_graph(history)
    if not edges:
        return []
    nodes = {e[0] for e in edges} | {e[1] for e in edges}
    ww = [e for e in edges if e[2] == "ww"]
    if cycle := _find_cycle(nodes, ww):
        return [Violation("G0", "write cycle: " + _describe(cycle), details={"cycle": cycle})]
    wwr = [e for e in edges if e[2] in ("ww", "wr")]
    if cycle := _find_cycle(nodes, wwr):
        return [
            Violation(
                "G1c", "circular information flow: " + _describe(cycle), details={"cycle": cycle}
            )
        ]
    for rw in (e for e in edges if e[2] == "rw"):
        path = _path_exists(rw[1], rw[0], wwr)
        if path is not None:
            cycle = [rw, *path]
            kind = "G-single"
            label = "read skew"
            # Lost update: both transactions read and then wrote the same key.
            if any(e[2] == "ww" and e[3] == rw[3] for e in path):
                label = "lost update"
            return [
                Violation(
                    kind,
                    f"{label} on {rw[3]!r}: " + _describe(cycle),
                    details={"cycle": cycle, "label": label},
                )
            ]
    if cycle := _find_cycle(nodes, edges):
        return [
            Violation(
                "G2",
                "anti-dependency cycle (write skew): " + _describe(cycle),
                details={"cycle": cycle},
            )
        ]
    return []


def dirty_reads(history: History) -> list[Violation]:
    """G1a (read of an aborted transaction's write) and G1b (read of a value that its
    writer later overwrote within the same transaction)."""
    txns = _transactions(history)
    by_write: dict[str, tuple[_Txn, Op]] = {}
    for txn in txns.values():
        for op in txn.writes:
            assert op.write_id is not None
            by_write[op.write_id] = (txn, op)
    out: list[Violation] = []
    for txn in txns.values():
        for op in txn.reads:
            if op.write_id is None or op.write_id not in by_write:
                continue
            src, wop = by_write[op.write_id]
            if src.name == txn.name:
                continue
            if src.aborted:
                out.append(
                    Violation(
                        "G1a",
                        f"{txn.name} read {op.key!r} written by aborted {src.name}",
                        (wop.index, op.index),
                    )
                )
            final = [w for w in src.writes if w.key == op.key][-1]
            if final.write_id != op.write_id:
                out.append(
                    Violation(
                        "G1b",
                        f"{txn.name} read an intermediate value of {op.key!r} from {src.name}",
                        (wop.index, op.index),
                    )
                )
    return out


def stale_reads(history: History) -> list[Violation]:
    """A transaction read a version older than one written before the transaction
    began (a real-time order violation)."""
    txns = _transactions(history)
    write_index: dict[str, int] = {}
    latest_before: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for op in history:
        if op.f == "write" and op.key is not None and op.write_id is not None:
            write_index[op.write_id] = op.index
            latest_before[op.key].append((op.index, op.write_id))
    out: list[Violation] = []
    for txn in txns.values():
        for op in txn.reads:
            assert op.key is not None
            newer = [
                (i, w)
                for i, w in latest_before.get(op.key, [])
                if i < txn.first and (op.write_id is None or i > write_index.get(op.write_id, -1))
            ]
            if newer:
                i, w = newer[-1]
                out.append(
                    Violation(
                        "stale-read",
                        f"{txn.name} read {op.key!r} version {op.write_id or 'initial'} "
                        f"but {w} was written before it began",
                        (i, op.index),
                    )
                )
    return out


def tool_effect_order(history: History) -> list[Violation]:
    """A6 tool-effect reordering (arXiv 2606.17182): within one batch, tool calls must
    commit in the order the model issued them."""
    commits: dict[Any, list[tuple[int, int, str]]] = defaultdict(list)
    for op in history:
        if op.f == "tool" and op.type is OpType.OK and isinstance(op.value, dict):
            batch, index = op.value.get("batch"), op.value.get("index")
            if batch is not None and index is not None:
                commits[batch].append((op.index, int(index), str(op.key)))
    out: list[Violation] = []
    for batch, items in commits.items():
        issued = [i for _, i, _ in items]
        if issued != sorted(issued):
            order = ", ".join(f"{k}(#{i})" for _, i, k in items)
            out.append(
                Violation(
                    "A6-tool-effect-reordering",
                    f"batch {batch}: effects committed as {order}",
                    tuple(idx for idx, _, _ in items),
                )
            )
    return out


def effect_ledger(history: History) -> list[Violation]:
    """Every executed tool effect appears exactly once in persisted history, and nothing
    is persisted that never executed. Only checked when the run recorded persistence."""
    executed: dict[str, list[int]] = defaultdict(list)
    persisted: dict[str, list[int]] = defaultdict(list)
    snapshot = False
    for op in history:
        if op.f == "tool" and op.type is OpType.OK and op.key is not None:
            executed[op.key].append(op.index)
        elif op.f == "persist":
            snapshot = True
            if op.key is not None:
                persisted[op.key].append(op.index)
    if not snapshot:
        return []
    out: list[Violation] = []
    for call, idx in sorted(executed.items()):
        if len(idx) > 1:
            out.append(
                Violation("duplicate-effect", f"tool call {call} ran {len(idx)} times", tuple(idx))
            )
        if call not in persisted:
            out.append(
                Violation("lost-effect", f"tool call {call} ran but is not persisted", tuple(idx))
            )
    for call, idx in sorted(persisted.items()):
        if len(idx) > 1:
            out.append(
                Violation(
                    "duplicate-record", f"tool call {call} persisted {len(idx)} times", tuple(idx)
                )
            )
        if call not in executed:
            out.append(
                Violation("phantom-record", f"tool call {call} persisted but never ran", tuple(idx))
            )
    return out


DEFAULT_CHECKS: tuple[Checker, ...] = (serializability, dirty_reads, stale_reads, effect_ledger)
ALL_CHECKS: tuple[Checker, ...] = (*DEFAULT_CHECKS, tool_effect_order)


def run_checks(history: History, checks: Iterable[Checker]) -> list[Violation]:
    out: list[Violation] = []
    for check in checks:
        out.extend(check(history))
    return out
