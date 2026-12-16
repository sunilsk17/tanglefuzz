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
- ``f="approval"``, ``f="budget"``, ``f="rpc"``: protocol ops for the oracles in
  :data:`PROTOCOL_CHECKS` (see the recording helpers on the controller)
- ``session`` / ``tenant`` on any op: tags set by ``tf.session`` / ``tf.tenant``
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


# ---------------------------------------------------------------------------
# Protocol oracles (docs/features/oracles.md). Each one is silent on histories that do
# not use its tags or recording helpers.


def _value(op: Op) -> dict[str, Any]:
    return op.value if isinstance(op.value, dict) else {}


def session_guarantees(history: History) -> list[Violation]:
    """Read-your-writes and monotonic reads per session (Terry et al. 1994), per key.

    The version order of a key is the order in which its writes were recorded. Let
    ``pos(v)`` be the position of version ``v`` in that order (-1 for the initial value).
    For every op tagged with session ``s`` that reads version ``v`` of key ``k``:

    - read-your-writes: ``pos(v) >= pos(w)`` for the latest write ``w`` of ``k`` recorded
      earlier in session ``s``;
    - monotonic reads: ``pos(v) >= pos(u)`` for every version ``u`` of ``k`` read
      earlier in session ``s``.

    Ops without a session tag are never checked. One violation is reported per
    (session, key, guarantee).
    """
    position: dict[str, int] = {}
    counts: dict[str, int] = defaultdict(int)
    for op in history:
        if op.f == "write" and op.key is not None and op.write_id is not None:
            position[op.write_id] = counts[op.key]
            counts[op.key] += 1
    wrote: dict[tuple[str, str], tuple[int, int]] = {}  # (session, key) -> (pos, op index)
    seen: dict[tuple[str, str], tuple[int, int]] = {}
    reported: set[tuple[str, str, str]] = set()
    out: list[Violation] = []

    def report(kind: str, s: str, k: str, message: str, ops: tuple[int, ...]) -> None:
        if (kind, s, k) not in reported:
            reported.add((kind, s, k))
            out.append(Violation(kind, f"session {s}: {message}", ops))

    for op in history:
        if op.session is None or op.key is None:
            continue
        slot = (op.session, op.key)
        if op.f == "write" and op.write_id is not None:
            wrote[slot] = (position[op.write_id], op.index)
        elif op.f == "read":
            if op.write_id is None:
                pos = -1
            elif op.write_id in position:
                pos = position[op.write_id]
            else:
                continue  # a version this history never wrote: nothing to compare
            version = op.write_id or "initial"
            if slot in wrote and pos < wrote[slot][0]:
                report(
                    "session-read-your-writes",
                    op.session,
                    op.key,
                    f"read {op.key!r} version {version}, older than its own earlier write",
                    (wrote[slot][1], op.index),
                )
            if slot in seen and pos < seen[slot][0]:
                report(
                    "session-monotonic-reads",
                    op.session,
                    op.key,
                    f"read {op.key!r} version {version}, older than a version it read before",
                    (seen[slot][1], op.index),
                )
            if slot not in seen or pos > seen[slot][0]:
                seen[slot] = (pos, op.index)
    return out


def approval_integrity(history: History) -> list[Violation]:
    """Every approval resolves exactly the call it was shown for, once, and gated calls
    run only when approved.

    A call is *gated* if some approval was requested for it or some resolution names
    it. With ``requested(a)`` the call approval ``a`` was shown for:

    - ``approval-mismatch``: a resolution of ``a`` names a call other than
      ``requested(a)``, or ``a`` was never requested (or requested for two calls);
    - ``approval-double-resolution``: ``a`` is resolved more than once;
    - ``approval-after-reject``: a gated call starts executing (its first ``tool`` op)
      after a reject resolution naming it;
    - ``approval-missing``: a gated call starts executing with no earlier approve
      resolution ``(a, call)`` where ``requested(a) == call``.
    """
    requested: dict[str, tuple[str, int]] = {}
    resolutions: dict[str, list[Op]] = defaultdict(list)
    approved: set[str] = set()
    rejected: dict[str, int] = {}
    gated = {str(_value(op).get("call")) for op in history if op.f == "approval"}
    started: set[str] = set()
    out: list[Violation] = []
    for op in history:
        if op.f == "approval" and op.key is not None:
            call = str(_value(op).get("call"))
            if op.type is OpType.INVOKE:
                if op.key in requested and requested[op.key][0] != call:
                    out.append(
                        Violation(
                            "approval-mismatch",
                            f"approval {op.key} shown for {requested[op.key][0]} and {call}",
                            (requested[op.key][1], op.index),
                        )
                    )
                requested.setdefault(op.key, (call, op.index))
                continue
            resolutions[op.key].append(op)
            decision = _value(op).get("decision")
            shown = requested.get(op.key)
            if shown is None or shown[0] != call:
                where = f"shown for {shown[0]}" if shown else "never shown"
                out.append(
                    Violation(
                        "approval-mismatch",
                        f"approval {op.key} ({where}) was applied to {call}",
                        (*((shown[1],) if shown else ()), op.index),
                    )
                )
            elif decision == "approve":
                approved.add(call)
            if decision == "reject":
                rejected.setdefault(call, op.index)
        elif op.f == "tool" and op.key is not None and op.key not in started:
            started.add(op.key)
            if op.key not in gated:
                continue
            if op.key in rejected:
                out.append(
                    Violation(
                        "approval-after-reject",
                        f"tool call {op.key} ran after its approval was rejected",
                        (rejected[op.key], op.index),
                    )
                )
            elif op.key not in approved:
                out.append(
                    Violation(
                        "approval-missing",
                        f"tool call {op.key} ran without an approval shown for it",
                        (op.index,),
                    )
                )
    for approval, ops in sorted(resolutions.items()):
        if len(ops) > 1:
            out.append(
                Violation(
                    "approval-double-resolution",
                    f"approval {approval} resolved {len(ops)} times",
                    tuple(o.index for o in ops),
                )
            )
    return out


def budget_invariant(history: History) -> list[Violation]:
    """Shared numeric budgets never go negative, and debits add up.

    For a budget opened with initial value ``I`` and debits ``d1 .. dn`` in history
    order:

    - ``budget-overdraw``: some prefix sum gives ``I - (d1 + .. + di) < 0``, or some
      recorded balance is negative (also without an opened budget);
    - ``budget-mismatch``: the last recorded balance differs from ``I - sum(d)``
      (only checked when the budget was opened and a balance was recorded).
    """
    initial: dict[str, tuple[float, int]] = {}
    spent: dict[str, float] = defaultdict(float)
    final: dict[str, tuple[float, int]] = {}
    overdrawn: set[str] = set()
    out: list[Violation] = []
    for op in history:
        if op.f != "budget" or op.key is None:
            continue
        value = _value(op)
        if op.type is OpType.INVOKE:
            initial[op.key] = (float(value["initial"]), op.index)
        elif op.type is OpType.OK:
            spent[op.key] += float(value["debit"])
            if op.key in initial and op.key not in overdrawn:
                left = initial[op.key][0] - spent[op.key]
                if left < 0:
                    overdrawn.add(op.key)
                    out.append(
                        Violation(
                            "budget-overdraw",
                            f"budget {op.key} debited {spent[op.key]:g} of "
                            f"{initial[op.key][0]:g} ({left:g} left)",
                            (initial[op.key][1], op.index),
                        )
                    )
        else:
            balance = float(value["balance"])
            final[op.key] = (balance, op.index)
            if balance < 0 and op.key not in overdrawn:
                overdrawn.add(op.key)
                out.append(
                    Violation(
                        "budget-overdraw", f"budget {op.key} balance is {balance:g}", (op.index,)
                    )
                )
    for name, (balance, index) in sorted(final.items()):
        if name not in initial:
            continue
        expected = initial[name][0] - spent[name]
        if abs(balance - expected) > 1e-9 * max(1.0, abs(expected)):
            out.append(
                Violation(
                    "budget-mismatch",
                    f"budget {name} ends at {balance:g} but {initial[name][0]:g} - "
                    f"{spent[name]:g} debited = {expected:g}",
                    (initial[name][1], index),
                )
            )
    return out


def tenant_isolation(history: History) -> list[Violation]:
    """Data written under one tenant is never observed under another.

    ``tenant-leak`` is reported when an op tagged with tenant ``B`` reads a version
    written by an op tagged with tenant ``A != B``, or receives the response to a
    request sent under tenant ``A`` (``f="rpc"``). Untagged ops are shared
    infrastructure and never checked. One violation per (writer, reader, key).
    """
    writer: dict[str, Op] = {}
    sent: dict[str, Op] = {}
    reported: set[tuple[str, str, str]] = set()
    out: list[Violation] = []
    for op in history:
        if op.key is None:
            continue
        if op.f == "write" and op.write_id is not None:
            writer[op.write_id] = op
            continue
        if op.f == "rpc" and _value(op).get("event") == "request":
            sent.setdefault(op.key, op)
            continue
        if op.f == "read" and op.write_id is not None:
            source = writer.get(op.write_id)
            what = f"read {op.key!r} written"
        elif op.f == "rpc" and _value(op).get("event") == "response":
            source = sent.get(op.key)
            what = f"received the response to request {op.key!r} sent"
        else:
            continue
        if source is None or source.tenant is None or op.tenant is None:
            continue
        if source.tenant != op.tenant and (source.tenant, op.tenant, op.key) not in reported:
            reported.add((source.tenant, op.tenant, op.key))
            out.append(
                Violation(
                    "tenant-leak",
                    f"tenant {op.tenant} {what} under tenant {source.tenant}",
                    (source.index, op.index),
                )
            )
    return out


def request_response(history: History) -> list[Violation]:
    """Exactly-once request/response with final cancellation (JSON-RPC / MCP style).

    For each request id:

    - ``rpc-missing-response``: no response, and no cancel was sent for it;
    - ``rpc-duplicate-response``: more than one response;
    - ``rpc-unknown-response``: a response for an id with no earlier request;
    - ``rpc-response-after-cancel``: a response delivered after the cancel of that id
      was acknowledged (an acknowledged cancel is final);
    - ``rpc-wrong-cancel``: a handler was aborted (``request_cancelled``) with no
      earlier cancel sent for that id, i.e. a cancel hit a different request.
    """
    requests: dict[str, int] = {}
    responses: dict[str, list[int]] = defaultdict(list)
    cancels: dict[str, int] = {}
    acked: dict[str, int] = {}
    out: list[Violation] = []
    for op in history:
        if op.f != "rpc" or op.key is None:
            continue
        event, rid = _value(op).get("event"), op.key
        if event == "request":
            requests.setdefault(rid, op.index)
        elif event == "response":
            if rid not in requests:
                out.append(
                    Violation(
                        "rpc-unknown-response", f"response for unknown request {rid}", (op.index,)
                    )
                )
                continue
            responses[rid].append(op.index)
            if rid in acked:
                out.append(
                    Violation(
                        "rpc-response-after-cancel",
                        f"response for {rid} delivered after its cancel was acknowledged",
                        (acked[rid], op.index),
                    )
                )
        elif event == "cancel":
            cancels.setdefault(rid, op.index)
        elif event == "cancel-ack":
            acked.setdefault(rid, op.index)
        elif event == "cancelled" and rid not in cancels:
            out.append(
                Violation(
                    "rpc-wrong-cancel",
                    f"request {rid} was aborted but no cancel was sent for it",
                    (op.index,),
                )
            )
    for rid, index in sorted(requests.items()):
        got = responses.get(rid, [])
        if len(got) > 1:
            out.append(
                Violation(
                    "rpc-duplicate-response",
                    f"request {rid} got {len(got)} responses",
                    (index, *got),
                )
            )
        elif not got and rid not in cancels:
            out.append(
                Violation("rpc-missing-response", f"request {rid} got no response", (index,))
            )
    return out


# Cheap, linear, and silent unless a program records approvals, budgets, tenants or
# requests: on by default. Session guarantees are opt-in because many stores weaken
# them on purpose (per-step snapshots, eventually consistent memory).
SAFETY_CHECKS: tuple[Checker, ...] = (
    approval_integrity,
    budget_invariant,
    tenant_isolation,
    request_response,
)
PROTOCOL_CHECKS: tuple[Checker, ...] = (session_guarantees, *SAFETY_CHECKS)


DEFAULT_CHECKS: tuple[Checker, ...] = (
    serializability,
    dirty_reads,
    stale_reads,
    effect_ledger,
    *SAFETY_CHECKS,
)
ALL_CHECKS: tuple[Checker, ...] = (*DEFAULT_CHECKS, tool_effect_order, session_guarantees)


def run_checks(history: History, checks: Iterable[Checker]) -> list[Violation]:
    out: list[Violation] = []
    for check in checks:
        out.extend(check(history))
    return out
